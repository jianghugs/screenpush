package com.dsh.screenpush;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.Service;
import android.content.Intent;
import android.content.pm.ServiceInfo;
import android.os.Build;
import android.os.Handler;
import android.os.IBinder;
import android.os.Looper;

import com.dsh.screenpush.capture.P3Pipeline;

/**
 * P3：自研采集管线（MediaProjection 常驻 + 视频编码器可单独重建）。
 * 旋转不重连、不重授权、不 Broken pipe。
 *
 * 另外承担「常驻待命」职责：App 打开后本服务以前台服务形式常驻，
 * 这样内置 HTTP 接口可以远程 start（后台启动前台服务受限，常驻即可规避）。
 */
public class StreamService extends Service {
    public static final String ACTION_START = "com.dsh.screenpush.START";
    public static final String ACTION_STOP = "com.dsh.screenpush.STOP";
    /** 常驻待命：只保留前台服务与接口，不起流 */
    public static final String ACTION_ARM = "com.dsh.screenpush.ARM";
    /** 开机自启进来自动起摄像头流（摄像头不需要界面与录屏授权） */
    public static final String ACTION_AUTO_CAM = "com.dsh.screenpush.AUTOCAM";

    public static final String EXTRA_URL = "url";
    public static final String EXTRA_RES = "res";
    public static final String EXTRA_BITRATE = "bitrate";
    public static final String EXTRA_FPS = "fps";
    public static final String EXTRA_AUDIO = "audio";
    public static final String EXTRA_ORIENT = "orient";
    public static final String EXTRA_RC = "rc";
    public static final String EXTRA_DATA = "data";
    public static final String EXTRA_SOURCE = "source";

    private static final int NOTIF_ID = 2001;
    private static final String CHANNEL = "screenpush";
    private static final int FG_TYPE_NONE = 0;
    private static final int FG_TYPE_MEDIA_PROJECTION = ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PROJECTION;
    private static final int FG_TYPE_CAMERA = ServiceInfo.FOREGROUND_SERVICE_TYPE_CAMERA;
    private static final int FG_TYPE_SPECIAL_USE = ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE;

    /** 接口层直接调用的实例引用（同进程） */
    public static volatile StreamService INSTANCE;

    private final Handler handler = new Handler(Looper.getMainLooper());
    private P3Pipeline pipeline;
    private AdaptiveController adaptiveCtl;
    private volatile boolean wantRun = false;
    private volatile boolean stopping = false;
    private int retries = 0;
    private String url = "";
    private boolean foregroundStarted = false;

    /** 最近一次起流参数：连接失败/断开后的自动重连复用同一组参数与录屏授权 */
    private int lastRc = 0;
    private Intent lastData;
    private int lastRes = 720, lastBitrate = 8000, lastFps = 30, lastOrient = Prefs.ORIENT_PORTRAIT;
    private String lastAudio = "internal";
    /** 重连退避：第 1..5 次分别等 2s / 5s / 10s / 20s / 20s */
    private static final long[] RETRY_DELAYS_MS = {2000L, 5000L, 10000L, 20000L};
    private static final int MAX_RETRIES = 5;
    private boolean retryScheduled = false;
    private final Runnable retryTask = new Runnable() {
        @Override public void run() {
            retryScheduled = false;
            if (!wantRun) return;
            if (!Consent.reusable() || Status.projData == null) {
                // 退避期间授权被清掉了：走「需重新授权」收尾，不再重试
                scheduleRetryOnMain();
                return;
            }
            startPipeline(lastRc, lastData, lastRes, lastBitrate, lastFps, lastAudio, lastOrient);
        }
    };
    /** reconnect=false 的 800ms 收尾：必须可取消，避免用户在窗口内重新起流后被迟到的 stop 打断 */
    private final Runnable reconnectOffStopTask = new Runnable() {
        @Override public void run() {
            if (wantRun) return;
            stopStreamInternal();
            Status.state = "已断开";
            Status.lastError = "断流自动重连已关闭";
            updateNotification();
        }
    };

    @Override public void onCreate() {
        super.onCreate();
        INSTANCE = this;
        ApiServer.start(this);
        FleetReporter.start(this);
    }

    @Override public IBinder onBind(Intent intent) { return null; }

    @Override public int onStartCommand(Intent intent, int flags, int startId) {
        if (intent == null) {
            createChannel();
            if (!startForegroundCompat(startId, FG_TYPE_NONE)) return START_NOT_STICKY;
            return START_STICKY;
        }
        String action = intent.getAction();

        if (ACTION_ARM.equals(action)) {
            createChannel();
            // 待命：还没拿到 MediaProjection consent，不能带 mediaProjection 类型（Android 14+ 会 SecurityException）
            if (!startForegroundCompat(startId, FG_TYPE_NONE)) return START_NOT_STICKY;
            if (!Status.running && "空闲".equals(Status.state)) Status.state = "待命";
            updateNotification();
            return START_STICKY;
        }

        if (ACTION_AUTO_CAM.equals(action)) {
            createChannel();
            if (!startForegroundCompat(startId, FG_TYPE_CAMERA)) return START_NOT_STICKY;
            Prefs.Target t = Prefs.autoStartTarget(this);
            if (t != null && t.isCamera()) startCamHeadless(t);
            updateNotification();
            return START_STICKY;
        }

        if (ACTION_STOP.equals(action)) {
            stopStreamInternal();
            return START_STICKY;
        }

        if (ACTION_START.equals(action)) {
            url = intent.getStringExtra(EXTRA_URL);
            int res = intent.getIntExtra(EXTRA_RES, 720);
            int bitrate = intent.getIntExtra(EXTRA_BITRATE, 8000);
            int fps = intent.getIntExtra(EXTRA_FPS, 30);
            String audio = intent.getStringExtra(EXTRA_AUDIO);
            int orient = intent.getIntExtra(EXTRA_ORIENT, Prefs.ORIENT_PORTRAIT);
            int rc = intent.getIntExtra(EXTRA_RC, 0);
            Intent data = intent.getParcelableExtra(EXTRA_DATA);
            int source = intent.getIntExtra(EXTRA_SOURCE, Prefs.SRC_SCREEN);
            if (audio == null) audio = "internal";

            createChannel();
            // 只有真的拿到录屏授权结果（data != null）才声明 mediaProjection 类型
            int fgType = source != Prefs.SRC_SCREEN ? FG_TYPE_CAMERA
                    : (data != null ? FG_TYPE_MEDIA_PROJECTION : FG_TYPE_NONE);
            if (!startForegroundCompat(startId, fgType)) return START_NOT_STICKY;
            if (source != Prefs.SRC_SCREEN) {
                // 摄像头推流必须在前台由界面驱动（预览与编码共用摄像头），这里只如实报状态
                Status.source = source;
                Status.state = "需在前台";
                Status.lastError = "摄像头源请在 App 界面里点开始推流";
                Status.running = false;
                updateNotification();
                return START_STICKY;
            }
            retries = 0;
            Status.retry = 0;
            startPipeline(rc, data, res, bitrate, fps, audio, orient);
            return START_STICKY;
        }
        return START_STICKY;
    }

    // ---------- 给 HTTP 接口用的入口（可在任意线程调用） ----------

    public void beginStream(final int rc, final Intent data, final String urlIn, final int res,
                            final int bitrate, final int fps, final String audio, final int orient) {
        handler.post(new Runnable() {
            @Override public void run() {
                url = urlIn;
                createChannel();
                if (!startForegroundCompat(0, data != null ? FG_TYPE_MEDIA_PROJECTION : FG_TYPE_NONE)) return;
                retries = 0;
                Status.retry = 0;
                startPipeline(rc, data, res, bitrate, fps, audio, orient);
            }
        });
    }

    public void stopStream() {
        handler.post(new Runnable() {
            @Override public void run() { stopStreamInternal(); }
        });
    }

    // ---------- 内部 ----------

    /** 摄像头源：不需要界面也能推（CamPipeline 只喂编码器，预览 surface 可空） */
    private void startCamHeadless(Prefs.Target t) {
        handler.removeCallbacks(reconnectOffStopTask);
        Status.source = t.source;
        Status.target = t.url;
        Status.state = "准备中";
        Status.lastError = "";
        Status.running = false;

        int shortSide = t.res;
        int longSide = Math.round(shortSide * 16f / 9f);
        int w = (longSide / 8) * 8;
        int h = (shortSide / 8) * 8;

        CameraStreamer cam = CameraStreamer.shared(this);
        cam.setListener(new CameraStreamer.Listener() {
            @Override public void onState(String state, String error) {
                Status.state = state;
                if (error != null && !error.isEmpty()) Status.lastError = error;
                if ("推流中".equals(state)) Status.running = true;
                if ("已停止".equals(state) || "启动异常".equals(state)) Status.running = false;
                updateNotification();
            }
            @Override public void onConnected() {
                Status.running = true;
                Status.startMs = System.currentTimeMillis();
                updateNotification();
            }
            @Override public void onBitrate(long bps) { Status.bitrateKbps = bps / 1024; }
            @Override public void onSize(int cw, int ch, int fps) {
                Status.size = cw + "x" + ch + "@" + fps;
            }
            @Override public void onAudioState(String text) { Status.audioText = text; }
            @Override public void onRotation(int degrees) { }
        });
        cam.startHeadless(t, w, h);
        updateNotification();
    }

    private void startPipeline(int rc, Intent data, int res, int bitrate, int fps, String audio, int orient) {
        lastRc = rc; lastData = data; lastRes = res; lastBitrate = bitrate; lastFps = fps;
        lastAudio = audio; lastOrient = orient;
        handler.removeCallbacks(retryTask);
        handler.removeCallbacks(reconnectOffStopTask);
        retryScheduled = false;

        // 先屏蔽旧管线的收尾回调，再停旧管线，避免它的「已停止」盖掉新状态
        stopping = true;
        if (pipeline != null) {
            try { pipeline.stop(); } catch (Throwable ignored) { }
            pipeline = null;
        }
        stopping = false;

        Status.target = url;
        Status.state = "准备中";
        Status.lastError = "";
        Status.running = false;
        Status.size = "";

        wantRun = true;
        pipeline = new P3Pipeline(this, new P3Pipeline.Listener() {
            @Override public void onState(String state, String error) {
                if (stopping) return;
                Status.state = state;
                if (error != null && !error.isEmpty()) Status.lastError = error;
                if ("已停止".equals(state) || "启动异常".equals(state) || "已断开".equals(state)) {
                    Status.running = false;
                    Status.size = "";
                }
                updateNotification();
                if ("连接失败".equals(state)) {
                    if (adaptiveCtl != null) adaptiveCtl.onReconnect();
                    scheduleRetry();
                } else if ("已断开".equals(state)) {
                    scheduleRetry();
                }
            }
            @Override public void onSize(int w, int h, int f) {
                Status.size = w + "x" + h + "@" + f;
            }
            @Override public void onAudioState(String text) {
                Status.audioText = text;
            }
            @Override public void onBitrate(long bps) {
                Status.bitrateKbps = bps / 1024;
            }
            @Override public void onConnected() {
                if (stopping) return;
                Status.running = true;
                Status.startMs = System.currentTimeMillis();
                retries = 0;
                Status.retry = 0;
            }
            @Override public void onDisconnectedNoRetry() {
                if (stopping) return;
                Status.running = false;
            }
        });

        // P2：自适应模式下起播就用慢启动值（设定的 60%），让控制器和编码器从同一个数出发
        Prefs.Target ct0 = Prefs.current(this);
        boolean adaptOn = ct0 != null && ct0.adaptive;
        int bootKbps = adaptOn
                ? AdaptiveController.slowStartKbps(bitrate) : bitrate;

        try {
            pipeline.start(rc, data, url, res, bootKbps, fps, audio, orient);
            startAdaptive(bitrate);
            handler.removeCallbacks(watchdog);
            handler.postDelayed(watchdog, 5000);
        } catch (Throwable t) {
            Status.state = "启动异常";
            Status.lastError = t.getClass().getSimpleName() + ": " + t.getMessage();
            Status.running = false;
            updateNotification();
        }
    }

    private final Runnable watchdog = new Runnable() {
        @Override public void run() {
            if (!wantRun) return;
            // pipeline 暂时不在 running（等待重连）时跳过这一拍，但继续每 5s 重排，不能永久停摆
            if (pipeline != null && pipeline.isRunning() && adaptiveCtl != null) {
                adaptiveCtl.onTick((int) Status.bitrateKbps, Status.retry);
            }
            handler.postDelayed(this, 5000);
        }
    };

    /** 可由任意线程调用：统一切回主线程再做重试状态机 */
    private void scheduleRetry() {
        if (Looper.myLooper() != Looper.getMainLooper()) {
            handler.post(new Runnable() {
                @Override public void run() { scheduleRetryOnMain(); }
            });
            return;
        }
        scheduleRetryOnMain();
    }

    private void scheduleRetryOnMain() {
        if (!wantRun || retryScheduled) return;

        // 服务端模板关了「断流自动重连」：不再重试，收掉当前管线，保留明确状态。
        if (!Status.reconnect) {
            retries = 0;
            Status.retry = 0;
            Status.running = false;
            Status.state = "已断开";
            Status.lastError = "断流自动重连已关闭";
            wantRun = false;
            handler.removeCallbacks(watchdog);
            handler.removeCallbacks(retryTask);
            handler.removeCallbacks(reconnectOffStopTask);
            updateNotification();
            handler.postDelayed(reconnectOffStopTask, 800);
            return;
        }

        // 录屏授权 token 不可复用（Android 14+ 每次会话都要重新授权；或进程内 token 已清空）：
        // 重试必然失败，不要盲目重连——给出明确状态让用户回 App 重新点开始推流。
        if (!Consent.reusable() || Status.projData == null) {
            retries = 0;
            Status.retry = 0;
            Status.running = false;
            Status.state = "需重新授权";
            Status.lastError = "录屏授权不可复用，请打开 App 重新点「开始推流」";
            Status.adaptive = false;
            Status.adaptKbps = 0;
            adaptiveCtl = null;
            wantRun = false;
            handler.removeCallbacks(watchdog);
            stopping = true;
            if (pipeline != null) {
                try { pipeline.stop(); } catch (Throwable ignored) { }
                pipeline = null;
            }
            updateNotification();
            handler.postDelayed(new Runnable() {
                @Override public void run() { stopping = false; }
            }, 800);
            return;
        }

        if (retries >= MAX_RETRIES) {
            Status.state = "已放弃重连";
            Status.lastError = "自动重连 " + retries + " 次仍失败";
            wantRun = false;
            updateNotification();
            handler.postDelayed(new Runnable() {
                @Override public void run() { stopStreamInternal(); }
            }, 1500);
            return;
        }
        retries++;
        Status.retry = retries;
        long delay = RETRY_DELAYS_MS[Math.min(retries - 1, RETRY_DELAYS_MS.length - 1)];
        retryScheduled = true;
        handler.postDelayed(retryTask, delay);
    }

    /** 停流但保留常驻服务（接口随时可再次 start） */
    /** P2：按目标配置决定是否启用自适应（起跑 60%，上限 = 目标码率，不超过 MAX_KBPS） */
    private void startAdaptive(int baseKbps) {
        adaptiveCtl = null;
        Status.adaptive = false;
        Status.adaptKbps = 0;
        Prefs.Target ct = Prefs.current(this);
        if (ct == null || !ct.adaptive) return;
        adaptiveCtl = new AdaptiveController(baseKbps,
                Math.max(500, Math.min(baseKbps, AdaptiveController.MAX_KBPS)),
                new AdaptiveController.Sink() {
                    @Override public void retune(int kbps) {
                        Status.adaptKbps = kbps;
                        if (pipeline != null) pipeline.retune(kbps);
                    }
                });
        Status.adaptive = true;
        Status.adaptKbps = adaptiveCtl.current();
    }

    private void stopStreamInternal() {
        adaptiveCtl = null;
        Status.adaptive = false;
        Status.adaptKbps = 0;
        try { CameraStreamer.shared(this).stop(); } catch (Throwable ignored) { }
        wantRun = false;
        stopping = true;
        handler.removeCallbacks(watchdog);
        handler.removeCallbacks(retryTask);
        handler.removeCallbacks(reconnectOffStopTask);
        retryScheduled = false;
        retries = 0;
        if (pipeline != null) {
            try { pipeline.stop(); } catch (Throwable ignored) { }
            pipeline = null;
        }
        Status.running = false;
        Status.state = "已停止";
        Status.bitrateKbps = 0;
        Status.startMs = 0;
        Status.retry = 0;
        Status.lastError = "";
        Status.size = "";
        Status.audioText = "-";
        updateNotification();
        // 停止瞬间可能还有排队的码率回调把数值写回来，等一下再清一次
        handler.postDelayed(new Runnable() {
            @Override public void run() {
                if (!Status.running) {
                    Status.bitrateKbps = 0;
                    Status.size = "";
                    Status.audioText = "-";
                }
            }
        }, 500);
        handler.postDelayed(new Runnable() {
            @Override public void run() { stopping = false; }
        }, 800);
    }

    private void createChannel() {
        NotificationManager nm = (NotificationManager) getSystemService(NOTIFICATION_SERVICE);
        if (nm.getNotificationChannel(CHANNEL) == null) {
            NotificationChannel ch = new NotificationChannel(CHANNEL, "屏幕推流", NotificationManager.IMPORTANCE_LOW);
            ch.setShowBadge(false);
            nm.createNotificationChannel(ch);
        }
    }

    private Notification buildNotification() {
        String text = Status.running || "推流中".equals(Status.state)
                ? (Status.state + "  " + maskUrlHost(url))
                : ("待命中 · 接口 :" + ApiServer.PORT);
        return new Notification.Builder(this, CHANNEL)
                .setContentTitle("屏幕推流")
                .setContentText(text)
                .setSmallIcon(android.R.drawable.stat_sys_upload)
                .setOngoing(true)
                .build();
    }

    /** 通知栏/锁屏不暴露完整 RTMP URL（可能含密钥或私密路径），只留脱敏 host */
    static String maskUrlHost(String u) {
        if (u == null || u.isEmpty()) return "推流中";
        try {
            int i = u.indexOf("://");
            String scheme = i > 0 ? u.substring(0, i + 3) : "";
            String rest = i > 0 ? u.substring(i + 3) : u;
            int slash = rest.indexOf('/');
            String host = slash >= 0 ? rest.substring(0, slash) : rest;
            int at = host.lastIndexOf('@');
            if (at >= 0) host = host.substring(at + 1);
            return scheme + host + (slash >= 0 ? "/…" : "");
        } catch (Throwable t) {
            return "推流中";
        }
    }

    /**
     * 按需要的类型启动前台服务：
     * Android 14/15：待命/未授权时用 specialUse（不能用 mediaProjection，否则没有 consent 直接 SecurityException），
     * 已拿到录屏授权才用 mediaProjection，摄像头源用 camera；失败逐级降级到 specialUse。
     * 全部失败不静默吞掉：写明确状态并 stopSelf，避免系统 5 秒后报 ANR/崩溃。
     */
    private boolean startForegroundCompat(int startId, int wantedType) {
        Notification n = buildNotification();
        Throwable lastErr = null;
        if (Build.VERSION.SDK_INT >= 34) {
            int[] types;
            if (wantedType == FG_TYPE_MEDIA_PROJECTION) {
                types = new int[]{FG_TYPE_MEDIA_PROJECTION, FG_TYPE_SPECIAL_USE};
            } else if (wantedType == FG_TYPE_CAMERA) {
                types = new int[]{FG_TYPE_CAMERA, FG_TYPE_SPECIAL_USE};
            } else {
                types = new int[]{FG_TYPE_SPECIAL_USE};
            }
            for (int t : types) {
                try {
                    startForeground(NOTIF_ID, n, t);
                    foregroundStarted = true;
                    return true;
                } catch (Throwable e) {
                    lastErr = e;
                }
            }
        } else {
            try {
                if (wantedType == FG_TYPE_NONE) startForeground(NOTIF_ID, n);
                else startForeground(NOTIF_ID, n, wantedType);
                foregroundStarted = true;
                return true;
            } catch (Throwable e) {
                lastErr = e;
                try {
                    startForeground(NOTIF_ID, n);
                    foregroundStarted = true;
                    return true;
                } catch (Throwable e2) {
                    lastErr = e2;
                }
            }
        }
        foregroundStarted = false;
        Status.state = "前台服务启动失败";
        Status.running = false;
        Status.lastError = "startForeground 被系统拒绝"
                + (lastErr == null ? "" : "：" + lastErr.getClass().getSimpleName() + ": " + lastErr.getMessage());
        android.util.Log.e("DshSvc", Status.lastError, lastErr);
        updateNotification();
        try {
            if (startId > 0) stopSelfResult(startId); else stopSelf();
        } catch (Throwable ignored) { }
        return false;
    }

    private void updateNotification() {
        try {
            NotificationManager nm = (NotificationManager) getSystemService(NOTIFICATION_SERVICE);
            nm.notify(NOTIF_ID, buildNotification());
        } catch (Throwable ignored) { }
    }

    @Override public void onDestroy() {
        wantRun = false;
        handler.removeCallbacksAndMessages(null);
        if (pipeline != null) {
            try { pipeline.stop(); } catch (Throwable ignored) { }
            pipeline = null;
        }
        // 服务销毁后别让摄像头还开着（相机单例可能被界面/开机自启路径拉起来）
        try { CameraStreamer.shared(this).stop(); } catch (Throwable ignored) { }
        Status.running = false;
        if ("推流中".equals(Status.state) || "已断开".equals(Status.state) || "待命".equals(Status.state)) {
            Status.state = "已停止";
        }
        if (INSTANCE == this) INSTANCE = null;
        super.onDestroy();
    }
}
