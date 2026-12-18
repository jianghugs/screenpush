package com.dsh.screenpush;

import android.content.Context;
import android.hardware.display.DisplayManager;
import android.os.Handler;
import android.os.Looper;
import android.view.Display;
import android.view.SurfaceView;
import android.view.View;

import com.dsh.screenpush.capture.CamPipeline;

/**
 * 摄像头推流（后置/前置）。
 * 采集用自建 CamPipeline（Camera2 → ImageReader(YUV) → CPU 旋转 → MediaCodec），
 * 取景与推流是同一路相机帧；画面方向随手机方向自动纠正（跟随屏幕时会整条管线重建）。
 * 摄像头模式拿不到「内部声音」（AudioPlaybackCapture 需要录屏授权），只能走麦克风。
 */
public class CameraStreamer {
    public interface Listener {
        void onState(String state, String error);
        void onConnected();
        void onBitrate(long bps);
        void onSize(int w, int h, int fps);
        void onAudioState(String text);
        /** 当前画面顺时针旋转角，界面用来转预览 */
        void onRotation(int degrees);
    }

    private static CameraStreamer INSTANCE;

    /** 进程内单例：界面与后台服务共用同一路相机，不会互相抢摄像头 */
    public static synchronized CameraStreamer shared(Context c) {
        if (INSTANCE == null) INSTANCE = new CameraStreamer(c.getApplicationContext());
        return INSTANCE;
    }

    private final Context ctx;
    private static final Listener NOOP = new Listener() {
        @Override public void onState(String state, String error) { }
        @Override public void onConnected() { }
        @Override public void onBitrate(long bps) { }
        @Override public void onSize(int w, int h, int fps) { }
        @Override public void onAudioState(String text) { }
        @Override public void onRotation(int degrees) { }
    };
    private Listener listener = NOOP;
    private final Handler h = new Handler(Looper.getMainLooper());

    private SurfaceView view;
    private CamPipeline pipe;
    private volatile boolean running = false;
    private boolean previewOnly;          // 当前只开预览、没在推流
    private boolean lastPreviewMode;      // 上次启动是不是纯预览（切镜头/重建时沿用）
    private Prefs.Target lastT;
    private int lastW, lastH;
    private boolean followMode;
    private boolean uiForeground = true;  // 界面在前台才跟随屏幕旋转（后台 Launcher 换方向不该改我们的流）
    private int lastAngle = -1;
    private int previewRot;           // 画面旋转角（0/90/180/270），只影响预览摆正
    private DisplayManager dm;
    private DisplayManager.DisplayListener displayListener;
    // 断流自动重连：与屏幕源同一套退避（2/5/10/20/20s，最多 5 次）
    private static final long[] RETRY_DELAYS_MS = {2000L, 5000L, 10000L, 20000L};
    private static final int MAX_RETRIES = 5;
    private int retries = 0;
    private boolean retryScheduled = false;
    private boolean streamWanted = false;   // 用户要的是推流，不是纯预览
    private boolean lastWithPreview = false;
    private int gen = 0;                    // 管线代次：旧管线迟到回调直接丢弃
    private final Runnable retryTask = new Runnable() {
        @Override public void run() {
            retryScheduled = false;
            if (!streamWanted || lastT == null) return;
            listener.onState("准备中", "");
            if (lastPreviewMode) {
                waitAndStart(lastT, lastW, lastH, 50, true);
            } else if (lastWithPreview) {
                waitAndStart(lastT, lastW, lastH, 50, false);
            } else {
                doStart(lastT, lastW, lastH, null, false);
            }
        }
    };

    public CameraStreamer(Context c) {
        this.ctx = c.getApplicationContext();
    }

    public void setListener(Listener l) {
        if (l != null) this.listener = l;
    }

    /** 界面销毁时清掉回调，避免单例长期持有 Activity（匿名 Listener 常是内部类） */
    public void clearListener() {
        this.listener = NOOP;
    }

    /** 界面在前台/后台：只有前台才按屏幕方向重建，后台保持当前画面比例不变 */
    public void setForeground(boolean f) {
        uiForeground = f;
    }

    /** 预览视图（要用 Activity 上下文创建，addView 之后 Surface 才会就绪） */
    public SurfaceView getView(Context activity) {
        if (view == null) {
            view = new SurfaceView(activity);
            try {
                view.getHolder().addCallback(new android.view.SurfaceHolder.Callback() {
                    @Override public void surfaceCreated(android.view.SurfaceHolder hh) { onSurfaceReady(hh); }
                    @Override public void surfaceChanged(android.view.SurfaceHolder hh, int fmt, int w, int h2) {
                        onSurfaceReady(hh);
                    }
                    @Override public void surfaceDestroyed(android.view.SurfaceHolder hh) {
                        onSurfaceGone();
                    }
                });
            } catch (Throwable ignored) { }
        }
        return view;
    }

    /**
     * SurfaceView 换了新 Surface（屏幕旋转、界面重建都会）→ 旧会话的输出面失效、相机停出帧。
     * 这里把新面挂回会话，流不断。
     */
    private void onSurfaceReady(final android.view.SurfaceHolder hh) {
        h.postDelayed(new Runnable() {
            @Override public void run() {
                if (pipe == null || !running || previewOnly) return;
                android.view.Surface s = hh.getSurface();
                if (s == null || !s.isValid()) return;
                android.util.Log.i("DshCam", "surface ready → rebind preview session");
                pipe.setPreviewSurface(s);
                if (Prefs.previewOn(ctx)) pipe.setPreviewEnabled(true);
                else pipe.rebuildSession();
            }
        }, 250);
    }

    /** 界面是否已挂了预览 */
    public boolean hasView() { return view != null; }

    /**
     * 界面切走/销毁时用：只摘掉预览面，推流继续（切后台不停流）；
     * 纯预览没有流可留，直接关相机把硬件让出来。
     */
    public void detachPreview() {
        final CamPipeline p = pipe;
        if (running && p != null && !previewOnly) {
            view = null;
            try { p.setPreviewEnabled(false); } catch (Throwable ignored) { }
        } else {
            stop();
            unwatchDisplay();
            view = null;
        }
    }

    public boolean isRunning() { return running; }

    /** 相机当前是否被我们占用（含纯预览） */
    public boolean isOpen() { return running && pipe != null; }

    /** 是否真的在推流（纯预览时为 false） */
    public boolean streaming() { return running && pipe != null && !previewOnly; }

    public boolean start(final Prefs.Target t, final int w, final int h) {
        return start(t, w, h, true);
    }

    /** 开始推流；withPreview=false 时不挂预览面（用户没点「打开画面」） */
    public boolean start(final Prefs.Target t, final int w, final int h, final boolean withPreview) {
        stop();
        lastT = t;
        lastW = w;
        lastH = h;
        lastWithPreview = withPreview;
        followMode = t.orient == Prefs.ORIENT_FOLLOW;
        if (!withPreview) {
            doStart(t, w, h, null, false);
            return true;
        }
        waitAndStart(t, w, h, 50, false);
        return true;
    }

    /** 只开相机做预览，不推流（用户点「打开画面」且当前没在推流时走这条） */
    public boolean startPreviewOnly(final Prefs.Target t, final int w, final int h) {
        stop();
        lastT = t;
        lastW = w;
        lastH = h;
        lastWithPreview = true;
        followMode = false;
        waitAndStart(t, w, h, 50, true);
        return true;
    }

    /**
     * 推流中打开预览：把当前 SurfaceView 的 Surface 挂回相机会话。
     * 若当前根本没开相机，则改为开一路纯预览。
     */
    public void enablePreview() {
        waitSurfaceThen(0);
    }

    private void waitSurfaceThen(final int tries) {
        SurfaceView v = view;
        android.view.Surface s = null;
        if (v != null && v.getHolder() != null) s = v.getHolder().getSurface();
        if (s != null && s.isValid()) {
            if (pipe != null && running) {
                pipe.setPreviewSurface(s);
                pipe.setPreviewEnabled(true);
            } else if (lastT != null) {
                startPreviewOnly(lastT, lastW, lastH);
            }
            return;
        }
        if (tries >= 50) {
            android.util.Log.w("DshCam", "enablePreview: surface not ready");
            return;
        }
        h.postDelayed(new Runnable() {
            @Override public void run() { waitSurfaceThen(tries + 1); }
        }, 60);
    }

    /** 预览面是否已挂在会话里且有效 */
    public boolean isPreviewEnabled() { return pipe != null && pipe.isPreviewEnabled(); }

    /** 推流中关闭预览：把预览面从相机会话里摘掉（相机仍在采集喂编码器，流不断） */
    public void disablePreview() {
        if (pipe != null) pipe.setPreviewEnabled(false);
    }

    /** 无界面起流（开机自启走这条路：预览 surface 传 null，只喂编码器） */
    public boolean startHeadless(final Prefs.Target t, final int w, final int h) {
        stop();
        lastT = t;
        lastW = w;
        lastH = h;
        lastWithPreview = false;
        followMode = t.orient == Prefs.ORIENT_FOLLOW;
        doStart(t, w, h, null, false);
        return true;
    }

    /** SurfaceView 的 Surface 没就绪就开会话，相机拿不到帧 */
    private void waitAndStart(final Prefs.Target t, final int w, final int h, final int tries,
                              final boolean previewMode) {
        SurfaceView v = view;
        boolean ok = v != null && v.getHolder() != null && v.getHolder().getSurface() != null
                && v.getHolder().getSurface().isValid();
        android.util.Log.i("DshCam", "wait surface=" + ok + " tries=" + tries
                + " previewMode=" + previewMode);
        if (ok || tries <= 0) {
            doStart(t, w, h, ok ? v.getHolder().getSurface() : null, previewMode);
            return;
        }
        this.h.postDelayed(new Runnable() {
            @Override public void run() { waitAndStart(t, w, h, tries - 1, previewMode); }
        }, 100);
    }

    private void doStart(final Prefs.Target t, final int w, final int h,
                         final android.view.Surface preview, final boolean previewMode) {
        try {
            previewOnly = previewMode;
            lastPreviewMode = previewMode;
            streamWanted = !previewMode;
            final int myGen = ++gen;
            pipe = new CamPipeline(ctx, new CamPipeline.Listener() {
                @Override public void onState(String state, String error) {
                    if (myGen != gen) return;
                    if ("已停止".equals(state)) running = false;
                    if ("推流中".equals(state) || "预览中".equals(state)) running = true;
                    if ("推流中".equals(state)) { retries = 0; Status.retry = 0; }
                    listener.onState(state, error);
                    if (!previewOnly && streamWanted
                            && ("连接失败".equals(state) || "连接断开".equals(state))) {
                        onPipelineLost(myGen, state, error);
                    }
                }
                @Override public void onSize(int cw, int ch, int fps) {
                    if (myGen != gen) return;
                    listener.onSize(cw, ch, fps);
                }
                @Override public void onAudioState(String text) {
                    if (myGen != gen) return;
                    listener.onAudioState(text);
                }
                @Override public void onBitrate(long bps) {
                    if (myGen != gen) return;
                    listener.onBitrate(bps);
                }
                @Override public void onConnected() {
                    if (myGen != gen) return;
                    retries = 0;
                    Status.retry = 0;
                    listener.onConnected();
                }
                @Override public void onRotation(int deg) {
                    if (myGen != gen) return;
                    applyPreviewRotation(deg);
                    listener.onRotation(deg);
                }
            });
            running = true;
            int facing = t.source == Prefs.SRC_FRONT ? 1 : 0;
            if (previewMode) {
                pipe.startPreviewOnly(t.res, facing, preview);
            } else {
                String audio = t.audio == Prefs.AUDIO_NONE ? "none" : "mic";
                pipe.start(t.url, t.res, t.bitrate, t.fps, audio, facing, preview);
            }
            if (!previewMode) {
                watchDisplay();
                this.h.removeCallbacks(angleWatch);
                if (followMode) this.h.postDelayed(angleWatch, 700);
            }
            android.util.Log.i("DshCam", "start url=" + t.url + " " + w + "x" + h
                    + " facing=" + facing + " preview=" + (preview != null)
                    + " previewMode=" + previewMode);
        } catch (Throwable e) {
            android.util.Log.e("DshCam", "start fail", e);
            running = false;
            listener.onState("启动异常", e.getClass().getSimpleName() + ": " + e.getMessage());
        }
    }

    /** 推流连接失败/断开：按屏幕源同一套退避重连；reconnect=false 时直接收掉相机。 */
    private void onPipelineLost(final int g, final String state, final String error) {
        if (g != gen || previewOnly || !streamWanted || retryScheduled) return;
        if (!Status.reconnect) {
            retries = 0;
            Status.retry = 0;
            Status.running = false;
            streamWanted = false;
            haltPipelineForRetry();
            listener.onState("已断开", "断流自动重连已关闭");
            return;
        }
        if (retries >= MAX_RETRIES) {
            final int n = retries;
            Status.running = false;
            streamWanted = false;
            haltPipelineForRetry();
            listener.onState("已放弃重连", "自动重连 " + n + " 次仍失败");
            return;
        }
        retries++;
        Status.retry = retries;
        Status.running = false;
        retryScheduled = true;
        haltPipelineForRetry();
        long delay = RETRY_DELAYS_MS[Math.min(retries - 1, RETRY_DELAYS_MS.length - 1)];
        android.util.Log.i("DshCam", "publisher lost (" + state + "), retry #" + retries + " in " + delay + "ms");
        h.postDelayed(retryTask, delay);
    }

    /** 丢掉当前管线但保留重连状态；gen++ 让旧管线的迟到回调全部失效。 */
    private void haltPipelineForRetry() {
        gen++;
        running = false;
        h.removeCallbacks(angleWatch);
        CamPipeline p = pipe;
        pipe = null;
        if (p != null) {
            try { p.stop(); } catch (Throwable ignored) { }
        }
    }

    /** 预览框是竖的，而相机出的是横向帧，按当前旋转角把预览转正并放大到铺满 */
    private void applyPreviewRotation(final int deg) {
        // 注意：这是「画面旋转角」，和「屏幕显示角度」不是一个东西，不能写进 lastAngle，
        // 否则两者互相覆盖，屏幕方向一变就检测不到。
        previewRot = deg;
        final SurfaceView v = view;
        if (v == null) return;
        h.post(new Runnable() {
            @Override public void run() {
                v.setRotation(deg);
                if (deg % 180 == 90) {
                    View parent = (View) v.getParent();
                    if (parent != null && v.getWidth() > 0 && v.getHeight() > 0) {
                        float scale = Math.max(parent.getHeight() / (float) v.getWidth(),
                                parent.getWidth() / (float) v.getHeight());
                        if (scale < 1f) scale = 1f;
                        v.setScaleX(scale);
                        v.setScaleY(scale);
                        return;
                    }
                }
                v.setScaleX(1f);
                v.setScaleY(1f);
            }
        });
    }

    // ---------- 跟随屏幕：方向一变就重建管线（相机输出方向由 sensor 与显示方向共同决定） ----------

    /**
     * 轮询兜底：MIUI 上 DisplayManager 的回调偶尔不来（或晚到），只靠它就检测不到转屏。
     * 700ms 轮一次，角度变了就重建。
     */
    private final Runnable angleWatch = new Runnable() {
        @Override public void run() {
            if (!followMode) return;
            if (!running || pipe == null || previewOnly) return;
            if (uiForeground) {
                int now = currentDisplayAngle();
                if (now != lastAngle) {
                    lastAngle = now;
                    android.util.Log.i("DshCam", "angle poll " + now + "° → restart");
                    h.post(new Runnable() {
                        @Override public void run() { restart(); }
                    });
                }
            }
            h.postDelayed(this, 700);
        }
    };

    /**
     * 预览的 Surface 没了（切后台、界面销毁）→ 会话里还挂着失效的输出面，相机会停出帧。
     * 把预览面摘掉重建会话，编码器只收 ImageReader 的帧，推流不断。
     */
    private void onSurfaceGone() {
        h.postDelayed(new Runnable() {
            @Override public void run() {
                if (pipe == null || !running || previewOnly) return;
                android.util.Log.i("DshCam", "surface destroyed → detach preview, rebuild session");
                pipe.setPreviewSurface(null);
                pipe.rebuildSession();
            }
        }, 250);
    }

    private void watchDisplay() {
        if (!followMode) {
            unwatchDisplay();
            lastAngle = currentDisplayAngle();
            return;
        }
        if (dm == null) dm = (DisplayManager) ctx.getSystemService(Context.DISPLAY_SERVICE);
        if (dm == null || displayListener != null) return;
        lastAngle = currentDisplayAngle();
        displayListener = new DisplayManager.DisplayListener() {
            @Override public void onDisplayAdded(int displayId) { }
            @Override public void onDisplayRemoved(int displayId) { }
            @Override public void onDisplayChanged(int displayId) {
                if (displayId != Display.DEFAULT_DISPLAY) return;
                int now = currentDisplayAngle();
                if (now == lastAngle) return;
                lastAngle = now;
                if (!running || lastT == null) return;
                if (!uiForeground) {
                    android.util.Log.i("DshCam", "display rotated to " + now + "° but UI in background, ignore");
                    return;
                }
                android.util.Log.i("DshCam", "display rotated to " + now + "°, restarting pipeline");
                restart();
            }
        };
        dm.registerDisplayListener(displayListener, h);
    }

    private void unwatchDisplay() {
        if (dm != null && displayListener != null) {
            try { dm.unregisterDisplayListener(displayListener); } catch (Throwable ignored) { }
        }
        displayListener = null;
    }

    private int currentDisplayAngle() {
        try {
            DisplayManager m = (DisplayManager) ctx.getSystemService(Context.DISPLAY_SERVICE);
            Display d = m == null ? null : m.getDisplay(Display.DEFAULT_DISPLAY);
            return d == null ? 0 : ((d.getRotation() & 3) * 90);
        } catch (Throwable t) {
            return 0;
        }
    }

    private void restart() {
        final Prefs.Target t = lastT;
        final int w = lastW, ht = lastH;
        if (t == null) return;
        final int facing = t.source == Prefs.SRC_FRONT ? 1 : 0;
        final CamPipeline p = pipe;
        if (running && p != null && !previewOnly) {
            // 推流中：只换视频编码器，RTMP 连接不断 → 服务端看不到新的 publish
            SurfaceView v = view;
            if (v != null && v.getHolder() != null) {
                android.view.Surface s = v.getHolder().getSurface();
                if (s != null && s.isValid()) p.setPreviewSurface(s);
            }
            listener.onState("方向变化", "");
            p.switchGeometry(t.res, facing);
            // 兜底：管线若是被销毁了（重建失败），退回原来的整体重开
            h.postDelayed(new Runnable() {
                @Override public void run() {
                    if (!running || pipe == null) {
                        android.util.Log.i("DshCam", "geometry switch lost pipeline → full restart");
                        stop();
                        h.postDelayed(new Runnable() {
                            @Override public void run() { waitAndStart(t, w, ht, 30, false); }
                        }, 350);
                    }
                }
            }, 1200);
            return;
        }
        // 纯预览：没有 RTMP 连接可断，整条重开成本低
        final boolean wasPreviewMode = lastPreviewMode;
        stop();
        listener.onState("方向变化", "");
        h.postDelayed(new Runnable() {
            @Override public void run() { waitAndStart(t, w, ht, 30, wasPreviewMode); }
        }, 350);
    }

    /** 中途切前/后置：整体重开（编码器与相机会话一起重建） */
    public void switchCamera() {
        if (lastT == null) return;
        lastT.source = lastT.source == Prefs.SRC_FRONT ? Prefs.SRC_BACK : Prefs.SRC_FRONT;
        final boolean wasPreviewMode = lastPreviewMode;
        stop();
        listener.onState("切换镜头", "");
        final Prefs.Target t = lastT;
        h.postDelayed(new Runnable() {
            @Override public void run() { waitAndStart(t, lastW, lastH, 50, wasPreviewMode); }
        }, 400);
    }

    public void stop() {
        gen++;
        running = false;
        previewOnly = false;
        streamWanted = false;
        retryScheduled = false;
        retries = 0;
        Status.retry = 0;
        h.removeCallbacks(angleWatch);
        h.removeCallbacks(retryTask);
        if (pipe != null) {
            try { pipe.stop(); } catch (Throwable ignored) { }
            pipe = null;
        }
    }

    public void release() {
        stop();
        unwatchDisplay();
        view = null;
    }
}
