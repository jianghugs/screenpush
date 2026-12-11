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

    /** 接口层直接调用的实例引用（同进程） */
    public static volatile StreamService INSTANCE;

    private final Handler handler = new Handler(Looper.getMainLooper());
    private P3Pipeline pipeline;
    private AdaptiveController adaptiveCtl;
    private volatile boolean wantRun = false;
    private volatile boolean stopping = false;
    private int retries = 0;
    private String url = "";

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
            startForegroundCompat();
            return START_STICKY;
        }
        String action = intent.getAction();

        if (ACTION_ARM.equals(action)) {
            createChannel();
            startForegroundCompat();
            if (!Status.running && "空闲".equals(Status.state)) Status.state = "待命";
            updateNotification();
            return START_STICKY;
        }

        if (ACTION_AUTO_CAM.equals(action)) {
            createChannel();
            startForegroundCompat();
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
            startForegroundCompat();
            if (source != Prefs.SRC_SCREEN) {
                // 摄像头推流必须在前台由界面驱动（预览与编码共用摄像头），这里只如实报状态
                Status.source = source;
                Status.state = "需在前台";
                Status.lastError = "摄像头源请在 App 界面里点开始推流";
                Status.running = false;
                updateNotification();
                return START_STICKY;
            }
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
                startForegroundCompat();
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
        stopping = false;
        Status.target = url;
        Status.state = "准备中";
        Status.lastError = "";
        Status.running = false;

        if (pipeline != null) {
            try { pipeline.stop(); } catch (Throwable ignored) { }
            pipeline = null;
        }

        wantRun = true;
        pipeline = new P3Pipeline(this, new P3Pipeline.Listener() {
            @Override public void onState(String state, String error) {
                if (stopping) return;
                Status.state = state;
                if (error != null && !error.isEmpty()) Status.lastError = error;
                if ("已停止".equals(state) || "启动异常".equals(state)) {
                    Status.running = false;
                    Status.size = "";
                }
                updateNotification();
                if ("连接失败".equals(state)) {
                    if (adaptiveCtl != null) adaptiveCtl.onReconnect();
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
                ? Math.max(AdaptiveController.MIN_KBPS, bitrate * 60 / 100) : bitrate;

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
            if (pipeline == null || !pipeline.isRunning()) return;
            if (adaptiveCtl != null) adaptiveCtl.onTick((int) Status.bitrateKbps, Status.retry);
            handler.postDelayed(this, 5000);
        }
    };

    private void scheduleRetry() {
        if (!wantRun) return;
        if (retries >= 5) {
            Status.state = "已放弃重连";
            handler.postDelayed(new Runnable() {
                @Override public void run() { stopStreamInternal(); }
            }, 1500);
            return;
        }
        retries++;
        Status.retry = retries;
    }

    /** 停流但保留常驻服务（接口随时可再次 start） */
    /** P2：按目标配置决定是否启用自适应（起跑 60%，上限 16000） */
    private void startAdaptive(int baseKbps) {
        adaptiveCtl = null;
        Status.adaptive = false;
        Status.adaptKbps = 0;
        Prefs.Target ct = Prefs.current(this);
        if (ct == null || !ct.adaptive) return;
        adaptiveCtl = new AdaptiveController(baseKbps, AdaptiveController.MAX_KBPS,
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
                ? (Status.state + "  " + url)
                : ("待命中 · 接口 :" + ApiServer.PORT);
        return new Notification.Builder(this, CHANNEL)
                .setContentTitle("屏幕推流")
                .setContentText(text)
                .setSmallIcon(android.R.drawable.stat_sys_upload)
                .setOngoing(true)
                .build();
    }

    private void startForegroundCompat() {
        Notification n = buildNotification();
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            // 摄像头在后台被系统禁用的根因：前台服务类型里没有 camera。
            // 按当前视频源选类型；拿不到该类授权时逐级退化，保证服务本身能起来。
            boolean cam = false;
            try {
                Prefs.Target t = Prefs.current(this);
                cam = t != null && t.isCamera();
            } catch (Throwable ignored) { }
            try {
                startForeground(NOTIF_ID, n, cam
                        ? ServiceInfo.FOREGROUND_SERVICE_TYPE_CAMERA
                        : ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PROJECTION);
                return;
            } catch (Throwable ignored) { }
            try {
                startForeground(NOTIF_ID, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PROJECTION);
                return;
            } catch (Throwable ignored) { }
        }
        try { startForeground(NOTIF_ID, n); } catch (Throwable ignored) { }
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
        Status.running = false;
        if ("推流中".equals(Status.state) || "已断开".equals(Status.state) || "待命".equals(Status.state)) {
            Status.state = "已停止";
        }
        if (INSTANCE == this) INSTANCE = null;
        super.onDestroy();
    }
}
