package com.dsh.screenpush.capture;

import android.graphics.SurfaceTexture;
import android.opengl.EGL14;
import android.opengl.EGLConfig;
import android.opengl.EGLContext;
import android.opengl.EGLDisplay;
import android.opengl.EGLSurface;
import android.opengl.GLES11Ext;
import android.opengl.GLES20;
import android.util.Log;
import android.view.Surface;

import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.nio.FloatBuffer;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;

/**
 * 屏幕推流的 GL 桥接层（G1）。
 *
 * 结构：
 *   MediaProjection -> VirtualDisplay(固定尺寸正方形) -> SurfaceTexture
 *       -> 本类按 contentRect 裁出真实画面 -> 按比例 fit 到编码器尺寸 -> MediaCodec.inputSurface
 *
 * 好处：VirtualDisplay 全程只创建一次（Android 14+ 不允许二次 createVirtualDisplay，
 * 也不允许对 projection 的 vd 做 resize/setSurface），旋转只重建编码器、换 EGLSurface。
 * 本类只用 EGL14 / SurfaceTexture / GLES2，Android 13 与 14+ 行为一致。
 */
public class GlBridge {

    private static final String TAG = "DshScreen";
    /** EGL_ANDROID_recordable，编码器输入面必须带这个属性 */
    private static final int EGL_RECORDABLE_ANDROID = 0x3142;

    private static final String VS =
            "attribute vec4 aPos;\n" +
            "attribute vec2 aTex;\n" +
            "varying vec2 vTex;\n" +
            "void main() {\n" +
            "  gl_Position = aPos;\n" +
            "  vTex = aTex;\n" +
            "}\n";

    private static final String FS =
            "#extension GL_OES_EGL_image_external : require\n" +
            "precision mediump float;\n" +
            "varying vec2 vTex;\n" +
            "uniform samplerExternalOES uTex;\n" +
            "void main() {\n" +
            "  gl_FragColor = texture2D(uTex, vTex);\n" +
            "}\n";

    private final int containerW, containerH;

    private SurfaceTexture tex;
    private Surface displaySurface;
    private int texId = 0;

    /** 内容区在容器内的归一化范围（SurfaceTexture 纹理坐标，原点左下） */
    private volatile float cU0 = 0f, cV0 = 0f, cU1 = 1f, cV1 = 1f;
    /** 内容宽高比 = contentW / contentH；<=0 表示未知（按编码尺寸处理） */
    private volatile float srcAspect = 0f;

    private volatile Surface encSurface;
    private volatile int encW = 0, encH = 0;
    private volatile boolean encDirty = false;

    private Thread thread;
    private volatile boolean running = false;
    private volatile boolean frameAvailable = false;
    private final Object lock = new Object();

    private EGLDisplay eglDisplay = EGL14.EGL_NO_DISPLAY;
    private EGLContext eglContext = EGL14.EGL_NO_CONTEXT;
    private EGLConfig eglConfig;
    private EGLSurface eglWindow = EGL14.EGL_NO_SURFACE;
    private EGLSurface eglPbuffer = EGL14.EGL_NO_SURFACE;

    private int prog = 0, aPosLoc = 0, aTexLoc = 0, uTexLoc = 0;
    private FloatBuffer vertexBuf;

    private final float[] mtx = new float[16];
    private final float[] vdata = new float[16];

    private volatile String lastError = "";
    private volatile long frames = 0;

    public String getLastError() { return lastError; }
    public long getFrameCount() { return frames; }

    public GlBridge(int containerW, int containerH) {
        this.containerW = Math.max(16, (containerW / 2) * 2);
        this.containerH = Math.max(16, (containerH / 2) * 2);
        vertexBuf = ByteBuffer.allocateDirect(16 * 4).order(ByteOrder.nativeOrder()).asFloatBuffer();
    }

    public int getContainerWidth() { return containerW; }
    public int getContainerHeight() { return containerH; }

    /** 交给 VirtualDisplay 的输出面（固定不变） */
    public Surface getDisplaySurface() { return displaySurface; }

    /**
     * 设置内容区（容器内归一化坐标）与内容宽高比。
     * 由 P3Pipeline 在每次显示尺寸变化时调用。
     */
    public void setContent(float aspect, float u0, float v0, float u1, float v1) {
        this.srcAspect = aspect;
        this.cU0 = u0; this.cV0 = v0; this.cU1 = u1; this.cV1 = v1;
    }

    /** 换编码器输入面（旋转重建编码器时调用）。w/h 是编码尺寸。 */
    public void attachEncoder(Surface s, int w, int h) {
        this.encSurface = s;
        this.encW = w;
        this.encH = h;
        this.encDirty = true;
        synchronized (lock) { lock.notifyAll(); }
    }

    /** 阻塞到 EGL/纹理/输出面就绪 */
    public boolean start() {
        if (running) return true;
        running = true;
        final CountDownLatch ready = new CountDownLatch(1);
        thread = new Thread(new Runnable() {
            @Override public void run() { loop(ready); }
        }, "gl-bridge");
        thread.start();
        try { ready.await(4, TimeUnit.SECONDS); } catch (InterruptedException ignored) { }
        if (displaySurface == null) {
            Log.e(TAG, "[gl] init FAILED " + lastError);
            return false;
        }
        Log.i(TAG, "[gl] ready container=" + containerW + "x" + containerH);
        return true;
    }

    private void loop(CountDownLatch ready) {
        try {
            initEGL();
            makeCurrentPbuffer();
            createTextureAndSurface();
            drawInit();
        } catch (Throwable t) {
            lastError = t.getClass().getSimpleName() + ": " + t.getMessage();
            Log.e(TAG, "[gl] init error " + lastError, t);
            ready.countDown();
            releaseEGL();
            return;
        }
        ready.countDown();

        while (running) {
            try {
                if (encDirty) {
                    encDirty = false;
                    recreateWindow();
                }
                if (eglWindow == EGL14.EGL_NO_SURFACE || !frameAvailable) {
                    waitFrame(200);
                    continue;
                }
                synchronized (lock) { frameAvailable = false; }

                if (!EGL14.eglMakeCurrent(eglDisplay, eglWindow, eglWindow, eglContext)) {
                    // 编码器面可能已失效，等下一次 attachEncoder
                    eglWindow = EGL14.EGL_NO_SURFACE;
                    continue;
                }

                tex.updateTexImage();
                tex.getTransformMatrix(mtx);
                long tsNs = tex.getTimestamp();
                drawFrame();
                android.opengl.EGLExt.eglPresentationTimeANDROID(eglDisplay, eglWindow, tsNs);
                if (!EGL14.eglSwapBuffers(eglDisplay, eglWindow)) {
                    Log.w(TAG, "[gl] eglSwapBuffers failed err=" + EGL14.eglGetError());
                    eglWindow = EGL14.EGL_NO_SURFACE;
                    continue;
                }
                frames++;
                if (frames == 1 || frames % 120 == 0) {
                    Log.i(TAG, "[gl] frames=" + frames + " enc=" + encW + "x" + encH
                            + " content=" + cU0 + "," + cV0 + ".." + cU1 + "," + cV1
                            + " aspect=" + srcAspect);
                }
            } catch (Throwable t) {
                lastError = t.getClass().getSimpleName() + ": " + t.getMessage();
                Log.e(TAG, "[gl] loop error " + lastError, t);
                try { Thread.sleep(200); } catch (InterruptedException ignored) { }
            }
        }
        releaseEGL();
        Log.i(TAG, "[gl] loop exit frames=" + frames);
    }

    private void waitFrame(long ms) {
        synchronized (lock) {
            try { lock.wait(ms); } catch (InterruptedException ignored) { }
        }
    }

    private void initEGL() {
        eglDisplay = EGL14.eglGetDisplay(EGL14.EGL_DEFAULT_DISPLAY);
        if (eglDisplay == EGL14.EGL_NO_DISPLAY) throw new RuntimeException("eglGetDisplay failed");
        int[] ver = new int[2];
        if (!EGL14.eglInitialize(eglDisplay, ver, 0, ver, 1)) throw new RuntimeException("eglInitialize failed");

        int[] attr = {
                EGL14.EGL_RED_SIZE, 8,
                EGL14.EGL_GREEN_SIZE, 8,
                EGL14.EGL_BLUE_SIZE, 8,
                EGL14.EGL_ALPHA_SIZE, 8,
                EGL14.EGL_RENDERABLE_TYPE, EGL14.EGL_OPENGL_ES2_BIT,
                EGL14.EGL_SURFACE_TYPE, EGL14.EGL_WINDOW_BIT | EGL14.EGL_PBUFFER_BIT,
                EGL_RECORDABLE_ANDROID, 1,
                EGL14.EGL_NONE
        };
        EGLConfig[] configs = new EGLConfig[1];
        int[] num = new int[1];
        boolean ok = EGL14.eglChooseConfig(eglDisplay, attr, 0, configs, 0, 1, num, 0);
        if (!ok || num[0] <= 0) {
            // 少数机型不认 recordable 属性，退回普通配置
            int[] attr2 = {
                    EGL14.EGL_RED_SIZE, 8,
                    EGL14.EGL_GREEN_SIZE, 8,
                    EGL14.EGL_BLUE_SIZE, 8,
                    EGL14.EGL_ALPHA_SIZE, 8,
                    EGL14.EGL_RENDERABLE_TYPE, EGL14.EGL_OPENGL_ES2_BIT,
                    EGL14.EGL_SURFACE_TYPE, EGL14.EGL_WINDOW_BIT | EGL14.EGL_PBUFFER_BIT,
                    EGL14.EGL_NONE
            };
            if (!EGL14.eglChooseConfig(eglDisplay, attr2, 0, configs, 0, 1, num, 0) || num[0] <= 0) {
                throw new RuntimeException("eglChooseConfig failed");
            }
            Log.w(TAG, "[gl] recordable config unavailable, fallback");
        }
        eglConfig = configs[0];

        int[] ctxAttr = {EGL14.EGL_CONTEXT_CLIENT_VERSION, 2, EGL14.EGL_NONE};
        eglContext = EGL14.eglCreateContext(eglDisplay, eglConfig, EGL14.EGL_NO_CONTEXT, ctxAttr, 0);
        if (eglContext == EGL14.EGL_NO_CONTEXT) throw new RuntimeException("eglCreateContext failed");

        int[] pb = {EGL14.EGL_WIDTH, 1, EGL14.EGL_HEIGHT, 1, EGL14.EGL_NONE};
        eglPbuffer = EGL14.eglCreatePbufferSurface(eglDisplay, eglConfig, pb, 0);
    }

    private void makeCurrentPbuffer() {
        if (eglPbuffer == EGL14.EGL_NO_SURFACE) return;
        EGL14.eglMakeCurrent(eglDisplay, eglPbuffer, eglPbuffer, eglContext);
    }

    private void createTextureAndSurface() {
        int[] texs = new int[1];
        GLES20.glGenTextures(1, texs, 0);
        texId = texs[0];
        GLES20.glBindTexture(GLES11Ext.GL_TEXTURE_EXTERNAL_OES, texId);
        GLES20.glTexParameteri(GLES11Ext.GL_TEXTURE_EXTERNAL_OES, GLES20.GL_TEXTURE_MIN_FILTER, GLES20.GL_LINEAR);
        GLES20.glTexParameteri(GLES11Ext.GL_TEXTURE_EXTERNAL_OES, GLES20.GL_TEXTURE_MAG_FILTER, GLES20.GL_LINEAR);
        GLES20.glTexParameteri(GLES11Ext.GL_TEXTURE_EXTERNAL_OES, GLES20.GL_TEXTURE_WRAP_S, GLES20.GL_CLAMP_TO_EDGE);
        GLES20.glTexParameteri(GLES11Ext.GL_TEXTURE_EXTERNAL_OES, GLES20.GL_TEXTURE_WRAP_T, GLES20.GL_CLAMP_TO_EDGE);

        tex = new SurfaceTexture(texId);
        tex.setDefaultBufferSize(containerW, containerH);
        tex.setOnFrameAvailableListener(new SurfaceTexture.OnFrameAvailableListener() {
            @Override public void onFrameAvailable(SurfaceTexture st) {
                synchronized (lock) {
                    frameAvailable = true;
                    lock.notifyAll();
                }
            }
        });
        displaySurface = new Surface(tex);
        Log.i(TAG, "[gl] SurfaceTexture ready " + containerW + "x" + containerH);
    }

    private void drawInit() {
        prog = buildProgram();
        if (prog == 0) throw new RuntimeException("shader build failed");
        aPosLoc = GLES20.glGetAttribLocation(prog, "aPos");
        aTexLoc = GLES20.glGetAttribLocation(prog, "aTex");
        uTexLoc = GLES20.glGetUniformLocation(prog, "uTex");
        GLES20.glDisable(GLES20.GL_DEPTH_TEST);
        GLES20.glDisable(GLES20.GL_BLEND);
    }

    private void recreateWindow() {
        Surface s = encSurface;
        if (s == null) return;
        if (eglWindow != EGL14.EGL_NO_SURFACE) {
            try { EGL14.eglMakeCurrent(eglDisplay, eglPbuffer, eglPbuffer, eglContext); } catch (Throwable ignored) { }
            try { EGL14.eglDestroySurface(eglDisplay, eglWindow); } catch (Throwable ignored) { }
            eglWindow = EGL14.EGL_NO_SURFACE;
        }
        if (!s.isValid()) {
            Log.w(TAG, "[gl] encoder surface invalid, skip window");
            return;
        }
        int[] attr = {EGL_RECORDABLE_ANDROID, 1, EGL14.EGL_NONE};
        eglWindow = EGL14.eglCreateWindowSurface(eglDisplay, eglConfig, s, attr, 0);
        if (eglWindow == EGL14.EGL_NO_SURFACE) {
            int[] attr2 = {EGL14.EGL_NONE};
            eglWindow = EGL14.eglCreateWindowSurface(eglDisplay, eglConfig, s, attr2, 0);
        }
        if (eglWindow == EGL14.EGL_NO_SURFACE) {
            lastError = "eglCreateWindowSurface failed err=" + EGL14.eglGetError();
            Log.e(TAG, "[gl] " + lastError);
            return;
        }
        Log.i(TAG, "[gl] window surface created for enc=" + encW + "x" + encH);
    }

    private void drawFrame() {
        float srcA = srcAspect > 0f ? srcAspect : (encH > 0 ? (float) encW / (float) encH : 1f);
        float dstA = (encW > 0 && encH > 0) ? (float) encW / (float) encH : 1f;
        float px = 1f, py = 1f;
        if (srcA > dstA) py = dstA / srcA;      // 内容更宽 -> 上下留黑
        else px = srcA / dstA;                  // 内容更高 -> 左右留黑

        // 容器内四个角（纹理坐标经 transform matrix 变换）
        float u0 = cU0, v0 = cV0, u1 = cU1, v1 = cV1;
        setCorner(0, -px, -py, u0, v0);
        setCorner(1, px, -py, u1, v0);
        setCorner(2, -px, py, u0, v1);
        setCorner(3, px, py, u1, v1);
        vertexBuf.position(0);
        vertexBuf.put(vdata, 0, 16);
        GLES20.glViewport(0, 0, Math.max(1, encW), Math.max(1, encH));
        GLES20.glClearColor(0f, 0f, 0f, 1f);
        GLES20.glClear(GLES20.GL_COLOR_BUFFER_BIT);

        GLES20.glUseProgram(prog);
        GLES20.glActiveTexture(GLES20.GL_TEXTURE0);
        GLES20.glBindTexture(GLES11Ext.GL_TEXTURE_EXTERNAL_OES, texId);
        GLES20.glUniform1i(uTexLoc, 0);

        vertexBuf.position(0);
        GLES20.glEnableVertexAttribArray(aPosLoc);
        GLES20.glVertexAttribPointer(aPosLoc, 2, GLES20.GL_FLOAT, false, 16, vertexBuf);
        vertexBuf.position(2);
        GLES20.glEnableVertexAttribArray(aTexLoc);
        GLES20.glVertexAttribPointer(aTexLoc, 2, GLES20.GL_FLOAT, false, 16, vertexBuf);

        GLES20.glDrawArrays(GLES20.GL_TRIANGLE_STRIP, 0, 4);

        GLES20.glDisableVertexAttribArray(aPosLoc);
        GLES20.glDisableVertexAttribArray(aTexLoc);
    }

    private void setCorner(int i, float x, float y, float s, float t) {
        float ts = mtx[0] * s + mtx[4] * t + mtx[12];
        float tt = mtx[1] * s + mtx[5] * t + mtx[13];
        vdata[i * 4] = x;
        vdata[i * 4 + 1] = y;
        vdata[i * 4 + 2] = ts;
        vdata[i * 4 + 3] = tt;
    }

    private int buildProgram() {
        int vs = compile(GLES20.GL_VERTEX_SHADER, VS);
        int fs = compile(GLES20.GL_FRAGMENT_SHADER, FS);
        if (vs == 0 || fs == 0) return 0;
        int p = GLES20.glCreateProgram();
        GLES20.glAttachShader(p, vs);
        GLES20.glAttachShader(p, fs);
        GLES20.glLinkProgram(p);
        int[] ok = new int[1];
        GLES20.glGetProgramiv(p, GLES20.GL_LINK_STATUS, ok, 0);
        if (ok[0] != 1) {
            lastError = "link failed: " + GLES20.glGetProgramInfoLog(p);
            Log.e(TAG, "[gl] " + lastError);
            GLES20.glDeleteProgram(p);
            return 0;
        }
        GLES20.glDeleteShader(vs);
        GLES20.glDeleteShader(fs);
        return p;
    }

    private int compile(int type, String src) {
        int s = GLES20.glCreateShader(type);
        GLES20.glShaderSource(s, src);
        GLES20.glCompileShader(s);
        int[] ok = new int[1];
        GLES20.glGetShaderiv(s, GLES20.GL_COMPILE_STATUS, ok, 0);
        if (ok[0] != 1) {
            lastError = "compile failed: " + GLES20.glGetShaderInfoLog(s);
            Log.e(TAG, "[gl] " + lastError);
            GLES20.glDeleteShader(s);
            return 0;
        }
        return s;
    }

    /** 释放（可从任意线程调用） */
    public void release() {
        running = false;
        synchronized (lock) { lock.notifyAll(); }
        Thread t = thread;
        thread = null;
        if (t != null && t != Thread.currentThread()) {
            try { t.join(1200); } catch (InterruptedException ignored) { }
        }
        Log.i(TAG, "[gl] released frames=" + frames);
    }

    private void releaseEGL() {
        try {
            if (tex != null) tex.release();
        } catch (Throwable ignored) { }
        tex = null;
        try {
            if (displaySurface != null) displaySurface.release();
        } catch (Throwable ignored) { }
        displaySurface = null;

        try { EGL14.eglMakeCurrent(eglDisplay, EGL14.EGL_NO_SURFACE, EGL14.EGL_NO_SURFACE, EGL14.EGL_NO_CONTEXT); } catch (Throwable ignored) { }
        if (eglWindow != EGL14.EGL_NO_SURFACE) {
            try { EGL14.eglDestroySurface(eglDisplay, eglWindow); } catch (Throwable ignored) { }
            eglWindow = EGL14.EGL_NO_SURFACE;
        }
        if (eglPbuffer != EGL14.EGL_NO_SURFACE) {
            try { EGL14.eglDestroySurface(eglDisplay, eglPbuffer); } catch (Throwable ignored) { }
            eglPbuffer = EGL14.EGL_NO_SURFACE;
        }
        if (eglContext != EGL14.EGL_NO_CONTEXT) {
            try { EGL14.eglDestroyContext(eglDisplay, eglContext); } catch (Throwable ignored) { }
            eglContext = EGL14.EGL_NO_CONTEXT;
        }
        if (eglDisplay != EGL14.EGL_NO_DISPLAY) {
            try { EGL14.eglTerminate(eglDisplay); } catch (Throwable ignored) { }
            eglDisplay = EGL14.EGL_NO_DISPLAY;
        }
        if (prog != 0) {
            try { GLES20.glDeleteProgram(prog); } catch (Throwable ignored) { }
            prog = 0;
        }
    }
}
