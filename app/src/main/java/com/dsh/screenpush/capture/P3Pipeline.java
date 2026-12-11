package com.dsh.screenpush.capture;

import android.content.Context;
import android.content.Intent;
import android.hardware.display.DisplayManager;
import android.media.projection.MediaProjection;
import android.media.projection.MediaProjectionManager;
import android.os.Handler;
import android.os.Looper;
import android.os.SystemClock;
import android.util.DisplayMetrics;
import android.util.Log;
import android.view.Display;
import android.view.WindowManager;

import com.dsh.screenpush.Consent;
import com.dsh.screenpush.Status;

/**
 * P3 采集管线：自己持有 MediaProjection（全程不 stop），视频/音频编码器可单独重建。
 * 旋转时只重建视频编码器 + 复用同一个 projection/RTMP 会话，因此：
 *   - 不会再弹授权框（token 一直是活的）
 *   - 不会 Broken pipe（RTMP 连接不动）
 *   - 字幕端（funasr 拉 /cam）不会断源
 */
public class P3Pipeline {

    public static final int MODE_INTERNAL = AacEncoder.MODE_INTERNAL;
    public static final int MODE_MIC = AacEncoder.MODE_MIC;

    public interface Listener {
        void onState(String state, String error);
        void onSize(int w, int h, int fps);
        void onAudioState(String text);
        void onBitrate(long bps);
        void onConnected();
        void onDisconnectedNoRetry();
    }

    private static final int ORIENT_PORTRAIT = 0;
    private static final int ORIENT_LANDSCAPE = 1;
    private static final int ORIENT_FOLLOW = 2;

    private final Context ctx;
    private final Listener listener;
    private final Handler handler = new Handler(Looper.getMainLooper());

    private MediaProjection projection;
    private H264Encoder video;
    private AacEncoder audio;
    private RtmpPublisher publisher;
    /**
     * 全管线唯一的 VirtualDisplay。Android 14+ 起同一 MediaProjection 只允许
     * createVirtualDisplay 一次，且它的 resize()/setSurface() 在 14+ 上是空实现（内部 NPE），
     * 因此 G1 方案：vd 尺寸恒定为一个正方形容器，实际画面由 GlBridge 裁剪+缩放后送编码器。
     */
    private android.hardware.display.VirtualDisplay vd;
    /** 把 SurfaceTexture 画面裁成真实内容并 fit 到编码器尺寸 */
    private GlBridge gl;

    private String url;
    private int res;
    private int bitrateKbps;
    /** P2 自适应时的当前码率（会随网络升档/降档） */
    private volatile int currentKbps = 8000;
    private int fps;
    private int audioMode;
    private int orient;
    private int dpi = 480;

    private volatile boolean running = false;
    private volatile boolean rotating = false;
    /** 主动 stop() 造成的 onStop 回调，不是「授权被系统收回」 */
    private volatile boolean selfStopping = false;
    private long lastRotateMs = 0;
    private long timeBaseNanos = 0;
    private DisplayManager dm;
    private DisplayManager.DisplayListener displayListener;
    private int curW, curH;
    /** 正方形容器边长，首次 start 时锁定，整个会话不变 */
    private int containerSize = 0;
    /** 容器配套密度：容器比屏幕窄时按比例调低，逼系统把镜像内容等比缩进容器 */
    private int containerDpi = 0;

    public P3Pipeline(Context c, Listener l) {
        this.ctx = c.getApplicationContext();
        this.listener = l;
    }

    /** 录屏授权 token 一次性：用掉或失效后立刻清空，避免下一次误用无效 token */
    private static void clearToken() {
        Status.projData = null;
        Status.projRc = 0;
    }

    public void start(int resultCode, Intent data, String url, int res, int bitrateKbps,
                      int fps, String audioModeStr, int orient) {
        this.url = url;
        this.res = res;
        this.vd = null;
        this.containerSize = 0;
        this.bitrateKbps = bitrateKbps;
        this.currentKbps = bitrateKbps;
        this.fps = fps;
        this.orient = orient;
        this.audioMode = "mic".equals(audioModeStr) ? MODE_MIC
                : ("none".equals(audioModeStr) ? -1 : MODE_INTERNAL);

        MediaProjectionManager mpm = (MediaProjectionManager) ctx.getSystemService(Context.MEDIA_PROJECTION_SERVICE);
        try {
            projection = mpm.getMediaProjection(resultCode, data);
        } catch (SecurityException se) {
            // 同一个授权结果被第二次使用：Android 14+ 直接抛 SecurityException
            clearToken();
            fail("录屏授权已失效，请重新点一次「开始推流」完成系统授权");
            return;
        } catch (IllegalStateException ise) {
            clearToken();
            fail("录屏授权状态异常，请重新点一次「开始推流」完成系统授权");
            return;
        }
        if (projection == null) {
            clearToken();
            fail("录屏授权无效（projection=null），请重新点一次「开始推流」");
            return;
        }
        // Android 14+ 要求先注册回调，否则 createVirtualDisplay 直接抛异常
        selfStopping = false;
        projection.registerCallback(new MediaProjection.Callback() {
            @Override public void onStop() {
                if (selfStopping) {
                    // 我们自己调 stop() 触发的回调，属于正常停止，不是授权失效
                    if (!Consent.reusable()) clearToken();
                    return;
                }
                // Android 14+ 每次推流会话都必须重新授权，旧 token 会被系统收回
                clearToken();
                fail("录屏授权被系统收回（Android 14+ 每次推流都需重新授权）");
            }
        }, handler);

        int[] sz = computeSize();
        dpi = sz[2];
        curW = sz[0];
        curH = sz[1];
        int container = sz[3];
        int cdpi = sz.length > 4 ? sz[4] : dpi;
        Log.i("DshScreen", "[start] size=" + curW + "x" + curH + " dpi=" + dpi
                + " res=" + res + " orient=" + orient + " fps=" + fps
                + " container=" + container + " cdpi=" + cdpi);
        timeBaseNanos = SystemClock.elapsedRealtimeNanos();

        // G1：一边定死后不再改动的正方形容器 + GL 裁剪
        gl = new GlBridge(container, container);
        if (!gl.start()) {
            fail("画面桥接初始化失败：" + gl.getLastError());
            return;
        }
        try {
            vd = projection.createVirtualDisplay("dsh-cap", container, container, cdpi,
                    DisplayManager.VIRTUAL_DISPLAY_FLAG_AUTO_MIRROR
                            | DisplayManager.VIRTUAL_DISPLAY_FLAG_PUBLIC,
                    gl.getDisplaySurface(), null, null);
        } catch (Throwable t) {
            fail("虚拟屏幕创建失败：" + t.getClass().getSimpleName() + ": " + t.getMessage());
            return;
        }
        if (vd == null) {
            fail("虚拟屏幕创建失败（vd=null）");
            return;
        }
        Log.i("DshScreen", "[start] virtual display created id=" + vd.getDisplay().getDisplayId()
                + " " + container + "x" + container);
        applyGlContent();

        publisher = new RtmpPublisher(new RtmpPublisher.Listener() {
            @Override public void onStarted(String u) {
                listener.onState("连接中", "");
            }
            @Override public void onConnected() {
                listener.onConnected();
                listener.onState("推流中", "");
                if (video != null) video.requestKeyFrame();
            }
            @Override public void onFailed(String reason) {
                listener.onState("连接失败", reason == null ? "" : reason);
                // 一次性收尾：交给上层决定是否重试
                handler.postDelayed(new Runnable() {
                    @Override public void run() {
                        if (running) stop();
                    }
                }, 1500);
            }
            @Override public void onDisconnected() {
                listener.onState("已断开", "");
            }
            @Override public void onBitrate(long bps) {
                listener.onBitrate(bps);
            }
        });
        publisher.prepare(curW, curH, fps, 44100, true);

        running = true;
        if (!startVideo()) return;
        startAudio();
        publisher.connect(url);
        registerDisplayWatch();
    }

    private boolean startVideo() {
        video = new H264Encoder(curW, curH, fps, currentKbps * 1024, dpi,
                new H264Encoder.Callback() {
                    @Override public void onVideoFormat(byte[] sps, byte[] pps) {
                        if (publisher != null) publisher.onVideoFormat(sps, pps, curW, curH);
                    }
                    @Override public void onVideoFrame(byte[] data, long ptsUs, boolean keyFrame) {
                        long pts = (SystemClock.elapsedRealtimeNanos() - timeBaseNanos) / 1000;
                        if (publisher != null) publisher.sendVideo(data, pts, keyFrame);
                    }
                    @Override public void onVideoError(String msg) {
                        listener.onState("视频采集异常", msg);
                    }
                });
        if (!video.start()) {
            String why = video.getLastError();
            Log.w("DshScreen", "[cap] startVideo failed " + curW + "x" + curH + " -> " + why);
            fail("视频采集启动失败" + (why == null || why.isEmpty() ? "" : "：" + why));
            return false;
        }
        if (gl != null) gl.attachEncoder(video.getEncoderInputSurface(), curW, curH);
        listener.onSize(curW, curH, fps);
        return true;
    }

    private void startAudio() {
        if (audioMode < 0) {
            listener.onAudioState("静音");
            return;
        }
        audio = new AacEncoder(projection, audioMode, 44100, true, 128 * 1024,
                new AacEncoder.Callback() {
                    @Override public void onAudioFrame(byte[] data, long ptsUs) {
                        long pts = (SystemClock.elapsedRealtimeNanos() - timeBaseNanos) / 1000;
                        if (publisher != null) publisher.sendAudio(data, pts);
                    }
                    @Override public void onAudioError(String msg) {
                        listener.onAudioState("音频异常：" + msg);
                    }
                });
        boolean ok = audio.start();
        listener.onAudioState(audioMode == MODE_INTERNAL
                ? (ok ? "内部声音(已启动)" : "内部声音(失败)")
                : (ok ? "麦克风(已启动)" : "麦克风(失败)"));
    }

    private void registerDisplayWatch() {
        if (orient != ORIENT_FOLLOW) return;
        try {
            dm = (DisplayManager) ctx.getSystemService(Context.DISPLAY_SERVICE);
            displayListener = new DisplayManager.DisplayListener() {
                @Override public void onDisplayAdded(int id) { }
                @Override public void onDisplayRemoved(int id) { }
                @Override public void onDisplayChanged(int id) {
                    Log.i("DshScreen", "[rot] onDisplayChanged id=" + id + " default=" + Display.DEFAULT_DISPLAY);
                    if (id != Display.DEFAULT_DISPLAY) return;
                    onMaybeRotated();
                }
            };
            dm.registerDisplayListener(displayListener, handler);
            Log.i("DshScreen", "[rot] display listener registered");
        } catch (Throwable t) {
            Log.w("DshScreen", "[rot] register display listener failed", t);
        }
    }

    private void onMaybeRotated() {
        if (!running || rotating) return;
        long now = System.currentTimeMillis();
        if (now - lastRotateMs < 700) return;
        int[] sz = computeSize();
        Log.i("DshScreen", "[rot] displayChanged cur=" + curW + "x" + curH
                + " new=" + sz[0] + "x" + sz[1] + " dpi=" + sz[2]);
        if (sz[0] == curW && sz[1] == curH) return;      // 180° 翻转不动
        lastRotateMs = now;
        rotating = true;
        listener.onState("切换方向中", "");
        // 等系统把新的显示尺寸布局稳定下来再重建编码器
        handler.postDelayed(new Runnable() {
            @Override public void run() { rebuildVideo(); }
        }, 600);
    }

    /** P2 自适应：只换视频编码器码率，RTMP 连接、音频、虚拟屏、GlBridge 全部不动 */
    public void retune(int kbps) {
        if (!running || kbps < 500) return;
        if (Math.abs(kbps - currentKbps) < 150) return;
        Log.i("DshScreen", "[adapt] pipeline retune " + currentKbps + " -> " + kbps);
        currentKbps = kbps;
        handler.post(new Runnable() {
            @Override public void run() { rebuildVideo(); }
        });
    }

    /** 只重建视频编码器：projection / VirtualDisplay / RTMP 连接都保持不动 */
    private void rebuildVideo() {
        if (!running) { rotating = false; return; }
        try {
            int[] sz = computeSize();
            int nw = sz[0], nh = sz[1], ndpi = sz[2], ncontainer = sz[3];
            Log.i("DshScreen", "[rot] rebuild begin old=" + curW + "x" + curH
                    + " new=" + nw + "x" + nh + " dpi=" + ndpi + " container=" + ncontainer);
            if (gl == null) { rotating = false; fail("画面桥接已释放，请重新开始推流"); return; }
            if (ncontainer != gl.getContainerWidth()) {
                // 容器尺寸只在 res/设备分辨率变化时才变，rotate 不该触发
                Log.w("DshScreen", "[rot] container changed " + gl.getContainerWidth() + " -> " + ncontainer
                        + " (无法重建 vd，画面按新容器裁剪)");
            }
            if (video != null) { video.release(); video = null; }
            curW = nw;
            curH = nh;
            dpi = ndpi;
            applyGlContent();
            if (!startVideo()) {
                rotating = false;
                fail("方向切换失败，请重新开始推流");
                return;
            }
            if (video != null) video.requestKeyFrame();
            listener.onState("推流中", "");
        } catch (Throwable t) {
            Log.e("DshScreen", "[rot] rebuild crash", t);
            listener.onState("切换失败", t.getClass().getSimpleName() + ": " + t.getMessage());
        } finally {
            rotating = false;
        }
    }

    /**
     * 按当前显示尺寸算出「内容在正方形容器里的位置」，交给 GlBridge 做裁剪。
     * 系统把屏幕内容按 fit-center 铺进容器，所以内容区总是居中、保持屏幕宽高比。
     */
    private void applyGlContent() {
        if (gl == null) return;
        WindowManager wm = (WindowManager) ctx.getSystemService(Context.WINDOW_SERVICE);
        Display d = wm.getDefaultDisplay();
        DisplayMetrics m = new DisplayMetrics();
        d.getRealMetrics(m);
        float sw = Math.max(1, m.widthPixels);
        float sh = Math.max(1, m.heightPixels);
        float cw = gl.getContainerWidth();
        float ch = gl.getContainerHeight();
        float boxW = Math.min(cw, ch * (sw / sh));
        float boxH = Math.min(ch, cw * (sh / sw));
        float u0 = (cw - boxW) / 2f / cw, u1 = 1f - u0;
        float v0 = (ch - boxH) / 2f / ch, v1 = 1f - v0;
        gl.setContent(sw / sh, u0, v0, u1, v1);
        Log.i("DshScreen", "[gl] content disp=" + (int) sw + "x" + (int) sh
                + " box=" + (int) boxW + "x" + (int) boxH
                + " uv=" + u0 + "," + v0 + ".." + u1 + "," + v1);
    }

    private int[] computeSize() {
        WindowManager wm = (WindowManager) ctx.getSystemService(Context.WINDOW_SERVICE);
        Display d = wm.getDefaultDisplay();
        DisplayMetrics metrics = new DisplayMetrics();
        d.getRealMetrics(metrics);
        int sw = metrics.widthPixels, sh = metrics.heightPixels;
        boolean screenLandscape = sw > sh;
        int capShort = Math.min(sw, sh);
        int capLong = Math.max(sw, sh);
        double scale = (res <= 0 || res >= capShort) ? 1.0 : (double) res / (double) capShort;
        int shortPx = (int) Math.round(capShort * scale);
        int longPx = (int) Math.round(capLong * scale);
        boolean wantLandscape = orient == ORIENT_LANDSCAPE || (orient == ORIENT_FOLLOW && screenLandscape);
        int w = wantLandscape ? longPx : shortPx;
        int h = wantLandscape ? shortPx : longPx;
        w = (w / 8) * 8;
        h = (h / 8) * 8;
        if (w < 16) w = 16;
        if (h < 16) h = 16;
        // 正方形容器边长 = 内容长边（与屏幕方向无关，保证 vd 尺寸全程不变）
        // 关键：只在首次计算时锁定，之后旋转/改分辨率都不许变 —— vd 已按它创建好，
        // 变了会让 GL 的裁剪换算与真实容器错位。
        if (containerSize <= 0) {
            containerSize = (longPx / 8) * 8;
            if (containerSize < 16) containerSize = 16;
            // 关键修复：容器边长 = 长边*scale，若密度仍沿用原屏密度，系统按 1:1 渲染
            // 再居中裁进方形容器，取样窗口就会切掉四周（每边 (1-scale)/2）。
            // 密度同比缩放后，镜像内容被等比缩进容器，取样窗口恰好框住整屏。
            containerDpi = (int) Math.round(metrics.densityDpi * (double) containerSize / (double) capLong);
            if (containerDpi < 72) containerDpi = 72;
        }
        return new int[]{w, h, metrics.densityDpi, containerSize, containerDpi};
    }

    private void fail(String msg) {
        listener.onState("启动异常", msg);
        stop(true);
    }

    public void stop() {
        stop(false);
    }

    /** @param quiet true=失败路径收尾，保留"启动异常"状态不被"已停止"覆盖 */
    private void stop(boolean quiet) {
        if (!running && publisher == null && projection == null) return;
        Log.i("DshScreen", "[stop] pipeline stop, size=" + curW + "x" + curH);
        running = false;
        rotating = false;
        selfStopping = true;
        unregisterDisplayWatch();
        if (publisher != null) {
            try { publisher.disconnect(); } catch (Throwable ignored) { }
            publisher = null;
        }
        if (video != null) { try { video.release(); } catch (Throwable ignored) { } video = null; }
        if (vd != null) { try { vd.release(); } catch (Throwable ignored) { } vd = null; }
        if (gl != null) { try { gl.release(); } catch (Throwable ignored) { } gl = null; }
        containerSize = 0;
        if (audio != null) { try { audio.release(); } catch (Throwable ignored) { } audio = null; }
        if (projection != null) {
            try { projection.stop(); } catch (Throwable ignored) { }
            projection = null;
        }
        try { if (!quiet) listener.onState("已停止", ""); } catch (Throwable ignored) { }
    }

    private void unregisterDisplayWatch() {
        if (dm != null && displayListener != null) {
            try { dm.unregisterDisplayListener(displayListener); } catch (Throwable ignored) { }
        }
        displayListener = null;
        dm = null;
    }

    public boolean isRunning() { return running; }
}
