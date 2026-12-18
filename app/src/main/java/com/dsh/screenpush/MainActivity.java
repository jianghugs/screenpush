package com.dsh.screenpush;

import android.Manifest;
import android.app.Activity;
import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.graphics.Typeface;
import android.media.projection.MediaProjectionConfig;
import android.media.projection.MediaProjectionManager;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.view.Gravity;
import android.view.View;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.RadioButton;
import android.widget.RadioGroup;
import android.widget.TextView;

/**
 * 主页。
 * 视频源分三种：屏幕（大圆按钮 + 屏幕推流）、后置/前置（预览窗 + 翻转 + 横条按钮）。
 */
public class MainActivity extends Activity {
    private static final int REQ_PROJECTION = 1001;
    private static final int REQ_AUDIO_PERM = 1002;
    private static final int REQ_NOTIF_PERM = 1003;
    private static final int REQ_CAMERA_PERM = 1004;

    private TextView tvName, tvUrl, tvMeta, btnL1, btnL2, btnL3, tvHint, tvInfo, tvApi, tvDev;
    private LinearLayout midScreen, btn;
    private FrameLayout camBox, camBadge;
    private TextView camBadgeTxt, camBig, camSmall, camStop, camFlip, camEye;
    private LinearLayout camIdle;
    private LinearLayout camBar;
    private RadioGroup segSourceGroup;
    private RadioButton segScreen, segBack, segFront;
    private boolean segChanging;

    private final Handler h = new Handler(Looper.getMainLooper());
    private boolean waitingAudioPerm = false;
    private static final int PENDING_NONE = 0;
    private static final int PENDING_PREVIEW = 1;
    private static final int PENDING_START_CAM = 2;
    private int pendingCameraAction = PENDING_NONE;
    private int pendingAudioAction = PENDING_NONE;
    private CameraStreamer camera;
    private boolean camPreviewAttached = false;
    private boolean camPreviewRebindPending = false;
    private FrameLayout rootWrap;
    private int uiRunState = -1;
    private TextView permEntry;
    private View guideLayer;
    private TextView[] guideState;

    @Override protected void onCreate(Bundle b) {
        super.onCreate(b);
        Prefs.ensureDefault(this);
        Status.source = Prefs.current(this).source;
        Status.serial = Dev.serial(this);
        buildUi();
        armService();
        maybeAutoStart();
    }

    /** 起常驻前台服务（接口随之可用；远程 start 也依赖它） */
    private void armService() {
        try {
            ApiServer.start(this);
            Intent i = new Intent(this, StreamService.class);
            i.setAction(StreamService.ACTION_ARM);
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                startForegroundService(i);
            } else {
                startService(i);
            }
        } catch (Throwable t) {
            // 后台启动前台服务可能被系统拒绝，忽略：用户手动点开始推流仍可用
        }
    }

    /** 从开机自启进来：摄像头源直接起流；屏幕源只提示点一下授权 */
    private void maybeAutoStart() {
        Intent it = getIntent();
        android.util.Log.i("DshAuto", "maybeAutoStart intent=" + it
                + " extra=" + (it != null && it.getBooleanExtra("autoStart", false)));
        if (it == null || !it.getBooleanExtra("autoStart", false)) return;
        it.removeExtra("autoStart");  // 消费掉，免得回前台重复触发
        // 尊重「开机自启」开关：没开的目标不自动推
        Prefs.Target t = Prefs.autoStartTarget(this);
        if (t == null) return;
        if (t.isCamera() && hasCameraPerm()) {
            h.postDelayed(new Runnable() {
                @Override public void run() { startCameraStream(); }
            }, 900);
        } else if (!t.isCamera()) {
            tvHint.setText("开机自启已就绪：点一下圆按钮完成录屏授权即开始推流");
        }
    }

    @Override protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        android.util.Log.i("DshAuto", "onNewIntent " + intent);
        setIntent(intent);
        // 界面已在栈里（开机自启时很常见）也要能自动起流
        h.post(new Runnable() {
            @Override public void run() { maybeAutoStart(); }
        });
    }

    @Override protected void onResume() {
        super.onResume();
        CameraStreamer.shared(this).setForeground(true);
        refreshTarget();
        applySourceUi();
        refreshGuide();
        uiRunState = -1;   // 回前台强制重刷按钮外观
        h.post(tick);
    }

    @Override protected void onPause() {
        super.onPause();
        CameraStreamer.shared(this).setForeground(false);
        h.removeCallbacks(tick);
    }

    @Override protected void onDestroy() {
        // 退出界面不停流：把预览面摘掉就好，推流由相机单例在背后继续跑
        try {
            CameraStreamer cs = CameraStreamer.shared(this);
            cs.detachPreview();
            cs.clearListener();   // 别让单例长期持有 Activity 的 Listener
        } catch (Throwable ignored) { }
        camera = null;
        camPreviewAttached = false;
        super.onDestroy();
    }

    private void buildUi() {
        setContentView(R.layout.activity_main);

        rootWrap = (FrameLayout) findViewById(R.id.rootWrap);
        LinearLayout cardTarget = (LinearLayout) findViewById(R.id.cardTarget);
        tvName = (TextView) findViewById(R.id.tvName);
        tvUrl = (TextView) findViewById(R.id.tvUrl);
        tvMeta = (TextView) findViewById(R.id.tvMeta);
        TextView addBtn = (TextView) findViewById(R.id.addBtn);
        TextView switchBtn = (TextView) findViewById(R.id.switchBtn);

        segSourceGroup = (RadioGroup) findViewById(R.id.segSource);
        segScreen = (RadioButton) findViewById(R.id.segScreen);
        segBack = (RadioButton) findViewById(R.id.segBack);
        segFront = (RadioButton) findViewById(R.id.segFront);

        FrameLayout midWrapV = (FrameLayout) findViewById(R.id.midWrap);
        midScreen = (LinearLayout) findViewById(R.id.midScreen);
        btn = (LinearLayout) findViewById(R.id.btn);
        btnL1 = (TextView) findViewById(R.id.btnL1);
        btnL2 = (TextView) findViewById(R.id.btnL2);
        btnL3 = (TextView) findViewById(R.id.btnL3);
        camBox = (FrameLayout) findViewById(R.id.camBox);
        camIdle = (LinearLayout) findViewById(R.id.camIdle);
        camBig = (TextView) findViewById(R.id.camBig);
        camSmall = (TextView) findViewById(R.id.camSmall);
        camBadge = (FrameLayout) findViewById(R.id.camBadge);
        camBadgeTxt = (TextView) findViewById(R.id.camBadgeTxt);
        camBar = (LinearLayout) findViewById(R.id.camBar);
        camFlip = (TextView) findViewById(R.id.camFlip);
        camStop = (TextView) findViewById(R.id.camStop);
        camEye = (TextView) findViewById(R.id.camEye);
        tvHint = (TextView) findViewById(R.id.tvHint);
        tvInfo = (TextView) findViewById(R.id.tvInfo);
        tvApi = (TextView) findViewById(R.id.tvApi);
        tvDev = (TextView) findViewById(R.id.tvDev);
        TextView devModel = (TextView) findViewById(R.id.devModel);
        TextView devCopy = (TextView) findViewById(R.id.devCopy);
        TextView ver = (TextView) findViewById(R.id.ver);
        permEntry = (TextView) findViewById(R.id.permEntry);

        if (getResources().getConfiguration().orientation
                != android.content.res.Configuration.ORIENTATION_LANDSCAPE) {
            int midH = (int) Math.min(Ui.dp(this, 400),
                    getResources().getDisplayMetrics().heightPixels * 0.42);
            midWrapV.getLayoutParams().height = midH;
        }

        tvDev.setText(Dev.serial(this));
        devModel.setText("  \u00b7  " + Dev.model());
        ver.setText("\u5c4f\u5e55\u63a8\u6d41\u5668 v" + BuildConfig.VERSION_NAME);

        segSourceGroup.setOnCheckedChangeListener(new RadioGroup.OnCheckedChangeListener() {
            @Override public void onCheckedChanged(RadioGroup group, int checkedId) {
                if (segChanging) return;
                onSourcePicked(checkedId == R.id.segScreen ? Prefs.SRC_SCREEN
                        : checkedId == R.id.segFront ? Prefs.SRC_FRONT : Prefs.SRC_BACK);
            }
        });

        cardTarget.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) {
                startActivity(new Intent(MainActivity.this, TargetsActivity.class));
            }
        });
        addBtn.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) {
                startActivity(new Intent(MainActivity.this, EditActivity.class));
            }
        });
        switchBtn.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) {
                startActivity(new Intent(MainActivity.this, TargetsActivity.class));
            }
        });

        btn.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) {
                if (Status.running) {
                    Intent i = new Intent(MainActivity.this, StreamService.class);
                    i.setAction(StreamService.ACTION_STOP);
                    startService(i);
                } else {
                    requestStart();
                }
            }
        });

        camFlip.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) { onFlipClick(); }
        });
        camEye.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) { togglePreview(); }
        });
        camStop.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) {
                if (camRunning()) stopCameraStream(); else startCameraStream();
            }
        });
        tvApi.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) {
                startActivity(new Intent(MainActivity.this, ApiDocActivity.class));
            }
        });
        devCopy.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) { copySerial(); }
        });
        permEntry.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) { showGuide(); }
        });

        refreshTarget();
        applySourceUi();
        maybeShowGuide();
    }

    /** 分段控件当前选中项（0 屏幕 / 1 后置 / 2 前置） */
    private int segIndex() {
        if (segSourceGroup == null) return Prefs.current(this).source;
        int id = segSourceGroup.getCheckedRadioButtonId();
        if (id == R.id.segScreen) return Prefs.SRC_SCREEN;
        if (id == R.id.segFront) return Prefs.SRC_FRONT;
        return Prefs.SRC_BACK;
    }

    /** 同步分段控件到指定项；notify=false 时不触发 onSourcePicked 回调 */
    private void setSegIndex(int index, boolean notify) {
        if (segSourceGroup == null) return;
        int id = index == Prefs.SRC_SCREEN ? R.id.segScreen
                : index == Prefs.SRC_FRONT ? R.id.segFront : R.id.segBack;
        if (segSourceGroup.getCheckedRadioButtonId() == id) return;
        segChanging = !notify;
        segSourceGroup.check(id);
        segChanging = false;
    }

    /** manifest 声明了 configChanges，旋转不会重建 Activity；这里手动重挂新布局 */
    @Override
    public void onConfigurationChanged(android.content.res.Configuration newConfig) {
        super.onConfigurationChanged(newConfig);
        camPreviewAttached = false;
        guideLayer = null;
        buildUi();
    }

    private void maybeShowGuide() {
        if (Prefs.guideDone(this)) return;
        showGuide();
    }

    /** 五项权限：全绿才能锁屏后台推流 + 开机自启 */
    private void showGuide() {
        if (rootWrap == null || guideLayer != null) return;
        final Context c = this;
        FrameLayout layer = new FrameLayout(c);
        layer.setBackgroundColor(0xF2000000);
        layer.setClickable(true);

        LinearLayout card = Ui.col(c);
        card.setBackground(Ui.round(0xFF14171C, Ui.dp(c, 16)));
        int pad = Ui.dp(c, 18);
        card.setPadding(pad, pad, pad, pad);

        TextView title = Ui.tv(c, "开工准备", 17f, Ui.TXT);
        title.setTypeface(Typeface.DEFAULT_BOLD);
        card.addView(title);

        TextView sub = Ui.tv(c, "把下面几项打开，锁屏、切后台、重启后才能继续自动推流。现在跳过也行，主页底部「权限状态 ›」随时能回来开。", 12f, Ui.SUB);
        sub.setLineSpacing(0, 1.25f);
        LinearLayout.LayoutParams lpSub = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT);
        lpSub.topMargin = Ui.dp(c, 6);
        card.addView(sub, lpSub);

        guideState = new TextView[7];
        String[] names = {"相机权限", "通知权限", "显示在其他应用上层", "自启动 / 后台运行", "电池优化白名单", "自动同意调试授权", "录音权限"};
        for (int i = 0; i < names.length; i++) {
            final int idx = i;
            LinearLayout row = Ui.row(c);
            row.setPadding(0, Ui.dp(c, 11), 0, Ui.dp(c, 11));
            row.setClickable(true);
            TextView name = Ui.tv(c, names[i], 14f, Ui.TXT);
            row.addView(name, new LinearLayout.LayoutParams(
                    0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f));
            TextView st = Ui.tv(c, "", 12f, Ui.DIM);
            guideState[i] = st;
            row.addView(st);
            row.setOnClickListener(new View.OnClickListener() {
                @Override public void onClick(View v) { openGuideTarget(idx); }
            });
            LinearLayout.LayoutParams lpRow = new LinearLayout.LayoutParams(
                    LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT);
            lpRow.topMargin = Ui.dp(c, 2);
            card.addView(row, lpRow);
        }

        TextView done = Ui.tv(c, "我知道了", 14f, Ui.TXT);
        done.setGravity(Gravity.CENTER);
        done.setBackground(Ui.round(0xFF2A3038, Ui.dp(c, 12)));
        done.setPadding(0, Ui.dp(c, 12), 0, Ui.dp(c, 12));
        done.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) { closeGuide(); }
        });
        LinearLayout.LayoutParams lpDone = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT);
        lpDone.topMargin = Ui.dp(c, 14);
        card.addView(done, lpDone);

        FrameLayout.LayoutParams lpCard = new FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.MATCH_PARENT, FrameLayout.LayoutParams.WRAP_CONTENT);
        lpCard.gravity = Gravity.CENTER;
        lpCard.leftMargin = Ui.dp(c, 22);
        lpCard.rightMargin = Ui.dp(c, 22);
        layer.addView(card, lpCard);
        rootWrap.addView(layer, new FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.MATCH_PARENT, FrameLayout.LayoutParams.MATCH_PARENT));
        guideLayer = layer;
        refreshGuide();
    }

    private void refreshGuide() {
        if (guideState == null) return;
        boolean cam = hasCameraPerm();
        boolean notif = Build.VERSION.SDK_INT < 33
                || checkSelfPermission("android.permission.POST_NOTIFICATIONS") == PackageManager.PERMISSION_GRANTED;
        boolean overlay = Build.VERSION.SDK_INT < 23 || android.provider.Settings.canDrawOverlays(this);
        boolean battery = batteryIgnored();
        boolean acc = AutoAllowService.enabled(this);
        boolean rec = hasAudioPerm();
        boolean[] ready = {cam, notif, overlay, false, battery, acc, rec};
        String[] txt = {cam ? "已开启" : "未开启", notif ? "已开启" : "未开启",
                overlay ? "已开启" : "未开启", "去打开", battery ? "已忽略" : "未忽略",
                acc ? "已开启" : "去打开", rec ? "已开启" : "未开启"};
        for (int i = 0; i < guideState.length; i++) {
            if (guideState[i] == null) continue;
            guideState[i].setText(txt[i]);
            guideState[i].setTextColor(ready[i] ? Ui.GREEN : Ui.DIM);
        }
    }

    private void openGuideTarget(int idx) {
        try {
            switch (idx) {
                case 0:
                    if (!hasCameraPerm()) {
                        pendingCameraAction = PENDING_NONE;
                        requestPermissions(new String[]{Manifest.permission.CAMERA}, REQ_CAMERA_PERM);
                    } else {
                        refreshGuide();
                    }
                    return;
                case 1:
                    if (Build.VERSION.SDK_INT >= 33 && checkSelfPermission(
                            "android.permission.POST_NOTIFICATIONS") != PackageManager.PERMISSION_GRANTED) {
                        requestPermissions(new String[]{"android.permission.POST_NOTIFICATIONS"}, REQ_NOTIF_PERM);
                    } else {
                        refreshGuide();
                    }
                    return;
                case 2:
                    startActivity(new Intent(android.provider.Settings.ACTION_MANAGE_OVERLAY_PERMISSION,
                            android.net.Uri.parse("package:" + getPackageName())));
                    return;
                case 3:
                    startActivity(new Intent(android.provider.Settings.ACTION_APPLICATION_DETAILS_SETTINGS,
                            android.net.Uri.parse("package:" + getPackageName())));
                    return;
                case 5:
                    startActivity(new Intent(android.provider.Settings.ACTION_ACCESSIBILITY_SETTINGS));
                    tvHint.setText("找到「屏幕推流器」并把开关打开");
                    return;
                case 6:
                    if (!hasAudioPerm()) {
                        waitingAudioPerm = false;
                        pendingAudioAction = PENDING_NONE;
                        requestPermissions(new String[]{Manifest.permission.RECORD_AUDIO}, REQ_AUDIO_PERM);
                    } else {
                        refreshGuide();
                    }
                    return;
                default:
                    startActivity(new Intent(android.provider.Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS,
                            android.net.Uri.parse("package:" + getPackageName())));
            }
        } catch (Throwable t) {
            tvHint.setText("打不开设置页：" + t.getMessage());
        }
    }

    private boolean batteryIgnored() {
        try {
            android.os.PowerManager pm = (android.os.PowerManager) getSystemService(POWER_SERVICE);
            return pm != null && pm.isIgnoringBatteryOptimizations(getPackageName());
        } catch (Throwable t) {
            return false;
        }
    }

    private void closeGuide() {
        Prefs.setGuideDone(this);
        if (rootWrap != null && guideLayer != null) rootWrap.removeView(guideLayer);
        guideLayer = null;
    }

    private void copySerial() {
        try {
            android.content.ClipboardManager cm = (android.content.ClipboardManager)
                    getSystemService(CLIPBOARD_SERVICE);
            cm.setPrimaryClip(android.content.ClipData.newPlainText("serial", Dev.serial(this)));
            tvHint.setText("设备号已复制");
        } catch (Throwable ignored) { }
    }

    private void refreshTarget() {
        Prefs.Target t = Prefs.current(this);
        tvName.setText(t.name);
        tvUrl.setText(t.url);
        tvMeta.setText(t.metaLine());
        setSegIndex(t.source, false);
    }

    /** 按视频源切换主页形态 */
    private void applySourceUi() {
        Prefs.Target t = Prefs.current(this);
        boolean cam = t.isCamera();
        midScreen.setVisibility(cam ? View.GONE : View.VISIBLE);
        camBox.setVisibility(cam ? View.VISIBLE : View.GONE);
        if (cam) {
            boolean want = Prefs.previewOn(this);
            // 实时读单例：开机自启/服务路径起的摄像头流不会经过本 Activity 的 camera 字段
            CameraStreamer cs = CameraStreamer.shared(this);
            boolean live = cs.streaming();
            boolean open = cs.isOpen();
            boolean showing = want && open;
            camEye.setVisibility(View.VISIBLE);
            camEye.setText(showing ? "关闭画面" : "打开画面");
            if (showing) {
                attachPreview();
                if (camIdle != null) camIdle.setVisibility(View.GONE);
            } else {
                if (camIdle != null) camIdle.setVisibility(View.VISIBLE);
                if (camBig != null) camBig.setText(live ? "画面已关闭" : "相机未打开");
                if (camSmall != null) camSmall.setText("点左上角「打开画面」才出图");
            }
            tvHint.setText(live ? "推流中 · 再点一次停止"
                    : (showing ? "预览中（未推流）" : "后置/前置：点下面按钮开始推流"));
        } else {
            tvHint.setText(Status.running ? "点一下停止" : "推流中再点一次即停止");
        }
        updateApiLine();
    }

    private void attachPreview() {
        if (camPreviewAttached) return;
        CameraStreamer cs = CameraStreamer.shared(this);
        camera = cs;
        try {
            android.view.View v = cs.getView(this);
            if (v.getParent() instanceof FrameLayout) ((FrameLayout) v.getParent()).removeView(v);
            camBox.addView(v, 0, new FrameLayout.LayoutParams(
                    FrameLayout.LayoutParams.MATCH_PARENT, FrameLayout.LayoutParams.MATCH_PARENT));
            camPreviewAttached = true;
            if (camIdle != null) camIdle.setVisibility(View.GONE);
            // 界面重建后 SurfaceView 是新 Surface，推流中的话要把预览面重新挂回相机会话
            schedulePreviewRebind();
        } catch (Throwable ignored) { }
    }

    private void schedulePreviewRebind() {
        if (camPreviewRebindPending) return;
        camPreviewRebindPending = true;
        h.postDelayed(new Runnable() {
            @Override public void run() {
                camPreviewRebindPending = false;
                CameraStreamer cs = CameraStreamer.shared(MainActivity.this);
                camera = cs;
                if (!cs.streaming() || !Prefs.previewOn(MainActivity.this)) return;
                if (cs.isPreviewEnabled()) return;   // 已经挂着有效预览面，不用重建会话
                cs.enablePreview();
            }
        }, 400);
    }

    /**
     * 「打开画面 / 关闭画面」：真的开/关相机预览通道。
     * 未推流时是硬件级开/关相机；推流中是增删相机会话里的预览输出面（流不断）。
     */
    private void togglePreview() {
        Prefs.Target t = Prefs.current(this);
        if (!t.isCamera()) return;
        if (!hasCameraPerm()) {
            pendingCameraAction = PENDING_PREVIEW;
            requestPermissions(new String[]{Manifest.permission.CAMERA}, REQ_CAMERA_PERM);
            return;
        }
        CameraStreamer cs = CameraStreamer.shared(this);
        // 以「真实是否在出画面」为准，而不是只看偏好位（相机可能已被系统收回或刚启动）
        boolean showing = cs.isOpen() && Prefs.previewOn(this);
        boolean want = !showing;
        Prefs.setPreviewOn(this, want);
        boolean live = cs.streaming();

        if (want) {
            camera = cs;
            cs.setListener(camListener);
            boolean wasAttached = camPreviewAttached;
            attachPreview();                     // 未挂载时会挂载并自动 rebind
            if (camIdle != null) camIdle.setVisibility(View.GONE);
            camEye.setText("关闭画面");
            if (live && wasAttached) {
                cs.enablePreview();              // 预览框早就在，只是被关掉了 → 直接挂回
            } else if (!live && !cs.isOpen()) {
                int[] sz = cameraSize(t);        // 未推流：真开相机做纯预览
                tvHint.setText("正在打开相机…");
                cs.startPreviewOnly(t, sz[0], sz[1]);
            }
        } else {
            if (live) {
                cs.disablePreview();             // 推流中：摘掉预览面，流继续
            } else {
                cs.stop();                       // 未推流：真关相机
            }
            if (camIdle != null) camIdle.setVisibility(View.VISIBLE);
            if (camBig != null) camBig.setText(live ? "画面已关闭" : "相机未打开");
            if (camSmall != null) camSmall.setText("点左上角「打开画面」才出图");
            camEye.setText("打开画面");
            tvHint.setText(live ? "推流中 · 再点一次停止" : "后置/前置：点下面按钮开始推流");
        }
    }

    private void onSourcePicked(int index) {
        Prefs.Target t = Prefs.current(this);
        if (t.source == index) return;
        if (Status.running || camRunning()) {
            tvHint.setText("先停止推流再切换视频源");
            setSegIndex(t.source, false);
            return;
        }
        t.source = index;
        Prefs.upsert(this, t);
        Status.source = index;
        if (CameraStreamer.shared(this).isOpen()) {
            CameraStreamer.shared(this).detachPreview();
            camPreviewAttached = false;
        }
        if (camIdle != null) camIdle.setVisibility(View.VISIBLE);
        applySourceUi();
    }

    // ---------------- 摄像头 ----------------

    private boolean camRunning() {
        try { return CameraStreamer.shared(this).streaming(); } catch (Throwable t) { return false; }
    }

    private boolean hasCameraPerm() {
        return checkSelfPermission(Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED;
    }

    private void startCameraStream() {
        if (!hasCameraPerm()) {
            pendingCameraAction = PENDING_START_CAM;
            requestPermissions(new String[]{Manifest.permission.CAMERA}, REQ_CAMERA_PERM);
            return;
        }
        Prefs.Target t = Prefs.current(this);
        if (!t.isCamera()) return;
        // 摄像头源的音频只能是麦克风（内部声音需要录屏授权），没录音权限先申请
        if (t.audio != Prefs.AUDIO_NONE && !hasAudioPerm()) {
            pendingAudioAction = PENDING_START_CAM;
            requestPermissions(new String[]{Manifest.permission.RECORD_AUDIO}, REQ_AUDIO_PERM);
            return;
        }
        camera = CameraStreamer.shared(this);
        camera.setListener(camListener);
        boolean want = Prefs.previewOn(this);
        if (want) {
            attachPreview();
            if (camIdle != null) camIdle.setVisibility(View.GONE);
        } else {
            if (camIdle != null) camIdle.setVisibility(View.VISIBLE);
            if (camBig != null) camBig.setText("画面已关闭");
            if (camSmall != null) camSmall.setText("点左上角「打开画面」才出图");
        }
        camEye.setText(want ? "关闭画面" : "打开画面");

        int[] sz = cameraSize(t);
        Status.target = t.url;
        Status.source = t.source;
        tvHint.setText("正在打开摄像头…");
        camera.start(t, sz[0], sz[1], want);
    }

    private int[] cameraSize(Prefs.Target t) {
        int shortSide = t.res;
        int longSide = Math.round(shortSide * 16f / 9f);
        int w, h;
        if (t.orient == Prefs.ORIENT_LANDSCAPE) { w = longSide; h = shortSide; }
        else { w = shortSide; h = longSide; }
        w = (w / 8) * 8;
        h = (h / 8) * 8;
        return new int[]{w, h};
    }

    private void stopCameraStream() {
        Prefs.Target t = Prefs.current(this);
        boolean keepPreview = Prefs.previewOn(this) && t.isCamera();
        CameraStreamer cs = CameraStreamer.shared(this);
        camera = cs;
        cs.stop();
        Status.running = false;
        Status.state = "已停止";
        Status.bitrateKbps = 0;
        Status.startMs = 0;
        Status.audioText = "-";
        Status.size = "";
        camStop.setText("开始推流");
        camStop.setBackground(Ui.round(Ui.GREEN, Ui.dp(this, 13)));
        camBadgeTxt.setText("");
        if (keepPreview) {
            // 推流停但画面还开着：相机切回纯预览（真的还开着相机）
            int[] sz = cameraSize(t);
            tvHint.setText("预览中（未推流）");
            if (camIdle != null) camIdle.setVisibility(View.GONE);
            cs.startPreviewOnly(t, sz[0], sz[1]);
        } else {
            if (camIdle != null) camIdle.setVisibility(View.VISIBLE);
            if (camBig != null) camBig.setText("相机未打开");
            if (camSmall != null) camSmall.setText("点左上角「打开画面」才出图");
            camEye.setText("打开画面");
        }
    }

    private void onFlipClick() {
        CameraStreamer cs = CameraStreamer.shared(this);
        if (!cs.isOpen() && !cs.streaming()) {
            // 未开始时翻转＝直接切目标里的前后置
            Prefs.Target t = Prefs.current(this);
            t.source = t.source == Prefs.SRC_FRONT ? Prefs.SRC_BACK : Prefs.SRC_FRONT;
            Prefs.upsert(this, t);
            Status.source = t.source;
            setSegIndex(t.source, false);
            refreshTarget();
            return;
        }
        camera = cs;
        cs.switchCamera();
        Prefs.Target t = Prefs.current(this);
        t.source = t.source == Prefs.SRC_FRONT ? Prefs.SRC_BACK : Prefs.SRC_FRONT;
        Prefs.upsert(this, t);
        Status.source = t.source;
        setSegIndex(t.source, false);
        refreshTarget();
    }

    private final CameraStreamer.Listener camListener = new CameraStreamer.Listener() {
        @Override public void onState(String state, String error) {
            Status.state = state;
            if (error != null && !error.isEmpty()) Status.lastError = error;
            boolean live = "推流中".equals(state);
            if (live) tvHint.setText("推流中 · 再点一次停止");
            else if ("预览中".equals(state)) tvHint.setText("预览中（未推流）· 点下面按钮开始推流");
            camStop.setText(live ? "停止推流" : "开始推流");
            camStop.setBackground(Ui.round(live ? Ui.RED : Ui.GREEN, Ui.dp(MainActivity.this, 13)));
            if (!live && ("连接失败".equals(state) || "启动异常".equals(state) || "已断开".equals(state))) {
                tvHint.setText(state + (Status.lastError.isEmpty() ? "" : "：" + Status.lastError));
            }
        }
        @Override public void onConnected() {
            Status.running = true;
            Status.startMs = System.currentTimeMillis();
        }
        @Override public void onBitrate(long bps) { Status.bitrateKbps = bps / 1024; }
        @Override public void onSize(int w, int h, int fps) { Status.size = w + "x" + h + "@" + fps; }
        @Override public void onAudioState(String text) { Status.audioText = text; }
        @Override public void onRotation(int degrees) { }
    };

    private void updateApiLine() {
        if (tvApi == null) return;
        String api = ApiServer.isRunning()
                ? ("内置接口  " + ApiServer.localIp() + ":" + ApiServer.PORT + "  ·  文档 ›")
                : ("内置接口未启动  ·  文档 ›");
        tvApi.setText(api + "\n" + FleetReporter.statusLine(this) + "\n" + accLine());
    }

    /** 自动同意调试授权（无障碍）的状态行 */
    private String accLine() {
        if (AutoAllowService.enabled(this)) {
            int n = AutoAllowService.clicks;
            return "自动同意调试授权：已开" + (n > 0 ? " \u00b7 已代点 " + n + " 次" : "");
        }
        return "自动同意调试授权：未开 \u00b7 底部「权限状态」里开启";
    }

    private long lastApiLineMs = 0;

    private final Runnable tick = new Runnable() {
        @Override public void run() {
            // 每秒一帧；接口地址（网卡枚举）与集群状态行每 2 秒刷一次就够
            long nowMs = System.currentTimeMillis();
            if (nowMs - lastApiLineMs >= 2000) {
                lastApiLineMs = nowMs;
                updateApiLine();
            }
            boolean cam = Prefs.current(MainActivity.this).isCamera();
            boolean live = Status.running || camRunning();
            if (cam) {
                if (camRunning() && Status.size != null) {
                    st(camBadgeTxt, Status.size.replace("@", " \u00b7 ") + " \u00b7 " + Status.bitrateKbps + "K");
                }
                if (live) {
                    long sec = Status.startMs > 0 ? (System.currentTimeMillis() - Status.startMs) / 1000 : 0;
                    String dur = String.format("%02d:%02d:%02d", sec / 3600, (sec % 3600) / 60, sec % 60);
                    st(tvInfo, "\u753b\u9762 " + Status.size + "  \u00b7  " + dur + "  \u00b7  \u97f3\u9891 " + Status.audioText);
                } else if (!Status.lastError.isEmpty()) {
                    st(tvInfo, Status.lastError);
                } else {
                    st(tvInfo, "");
                }
                h.postDelayed(this, 1000);
                return;
            }
            if (Status.running) {
                long sec = Status.startMs > 0 ? (System.currentTimeMillis() - Status.startMs) / 1000 : 0;
                String dur = String.format("%02d:%02d:%02d", sec / 3600, (sec % 3600) / 60, sec % 60);
                if (uiRunState != 1) {
                    uiRunState = 1;
                    btnL2.setTextSize(30f);
                    btnL2.setTypeface(null, Typeface.BOLD);
                    st(tvHint, "\u70b9\u4e00\u4e0b\u505c\u6b62");
                }
                // 颜色与文案每帧都设：回前台时跳变分支不一定会跑
                btn.setBackground(Ui.circle(Ui.RED));
                st(btnL1, "\u63a8\u6d41\u4e2d");
                st(btnL2, dur);
                st(btnL3, (Status.adaptive ? ("自适应 " + ((Status.adaptKbps + 500) / 1000) + "M \u00b7 ") : "")
                        + Status.bitrateKbps + " kbps \u00b7 " + Status.size.replaceAll(".*@", "") + "fps");
                st(tvInfo, "\u753b\u9762 " + Status.size + "  \u00b7  \u97f3\u9891 " + Status.audioText
                        + "\n\u91cd\u8fde " + Status.retry + " \u6b21" + (Status.lastError == null
                        || Status.lastError.isEmpty() ? "" : "  \u00b7  " + Status.lastError));
            } else {
                if (uiRunState != 0) {
                    uiRunState = 0;
                    btnL2.setTextSize(13f);
                    btnL2.setTypeface(null, Typeface.NORMAL);
                    st(btnL2, "\u70b9\u4e00\u4e0b\u5373\u53ef");
                    st(btnL3, "");
                    st(tvHint, Consent.reusable()
                            ? "推流中再点一次即停止（屏幕源授权可复用）"
                            : "推流中再点一次即停止（屏幕源每次需系统确认）");
                }
                btn.setBackground(Ui.circle(Ui.GREEN));
                st(btnL1, "\u5f00\u59cb\u63a8\u6d41");
                String info = "";
                if ("\u5df2\u505c\u6b62".equals(Status.state) || "\u5df2\u65ad\u5f00".equals(Status.state)
                        || "\u8fde\u63a5\u5931\u8d25".equals(Status.state) || "\u5df2\u653e\u5f03\u91cd\u8fde".equals(Status.state)
                        || "\u542f\u52a8\u5f02\u5e38".equals(Status.state) || Status.state.contains("\u5931\u8d25")) {
                    info = Status.state + (Status.lastError == null || Status.lastError.isEmpty()
                            ? "" : "\uff1a" + Status.lastError);
                }
                st(tvInfo, info);
            }
            h.postDelayed(this, 1000);
        }
    };

    /** \u53ea\u6709\u5185\u5bb9\u771f\u53d8\u4e86\u624d\u5199 UI\uff0c\u907f\u514d tick \u6bcf 500ms \u65e0\u6761\u4ef6\u91cd\u7ed8 */
    private static void st(TextView tv, String s) {
        if (tv == null) return;
        CharSequence cur = tv.getText();
        if (cur == null || !cur.toString().equals(s)) tv.setText(s);
    }

    // ---------------- 屏幕源 ----------------

    private boolean hasAudioPerm() {
        return checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED;
    }

    private void requestStart() {
        Prefs.Target t = Prefs.current(this);
        if (t.audio != Prefs.AUDIO_NONE && !hasAudioPerm()) {
            waitingAudioPerm = true;
            requestPermissions(new String[]{Manifest.permission.RECORD_AUDIO}, REQ_AUDIO_PERM);
            return;
        }
        // 录屏授权能否复用按系统版本分叉（见 Consent）：
        // Android 13 及以下：token 可在进程内复用，有缓存就直接起流，不弹系统框；
        // Android 14 起：一次会话一次授权，复用旧 token 会被拒或立刻 onStop，必须重新征得同意。
        if (Consent.reusable() && Status.projData != null) {
            startStream(Status.projRc, Status.projData);
            return;
        }
        if (!Consent.reusable()) {
            Status.projData = null;
            Status.projRc = 0;
        }
        askNotificationThenProjection();
    }

    private void askNotificationThenProjection() {
        if (Build.VERSION.SDK_INT >= 33
                && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(new String[]{Manifest.permission.POST_NOTIFICATIONS}, REQ_NOTIF_PERM);
            return;
        }
        requestProjection();
    }

    private void requestProjection() {
        MediaProjectionManager mpm = (MediaProjectionManager) getSystemService(MEDIA_PROJECTION_SERVICE);
        Intent it;
        if (Build.VERSION.SDK_INT >= 34) {
            // Android 14+ 的系统确认框会让人选「单个应用 / 整个屏幕」，
            // 选成单个应用就只录到那一个 App，这里强制整屏。
            it = mpm.createScreenCaptureIntent(MediaProjectionConfig.createConfigForDefaultDisplay());
        } else {
            it = mpm.createScreenCaptureIntent();
        }
        startActivityForResult(it, REQ_PROJECTION);
    }

    @Override public void onRequestPermissionsResult(int req, String[] perms, int[] res) {
        if (req == REQ_AUDIO_PERM) {
            if (waitingAudioPerm) {
                waitingAudioPerm = false;
                if (res.length > 0 && res[0] == PackageManager.PERMISSION_GRANTED) {
                    askNotificationThenProjection();
                } else {
                    tvInfo.setText("没有录音权限，内部声音采集不了：请到系统设置里允许录音，或把音频改成「静音」");
                }
                return;
            }
            if (pendingAudioAction == PENDING_START_CAM) {
                pendingAudioAction = PENDING_NONE;
                if (res.length > 0 && res[0] == PackageManager.PERMISSION_GRANTED) {
                    startCameraStream();
                } else {
                    tvHint.setText("没有录音权限，麦克风音频用不了：请到系统设置里允许录音，或把音频改成「静音」");
                }
                return;
            }
            refreshGuide();
            return;
        }
        if (req == REQ_NOTIF_PERM) {
            requestProjection();
            return;
        }
        if (req == REQ_CAMERA_PERM) {
            int action = pendingCameraAction;
            pendingCameraAction = PENDING_NONE;
            if (res.length > 0 && res[0] == PackageManager.PERMISSION_GRANTED) {
                if (action == PENDING_PREVIEW) {
                    togglePreview();
                } else if (action == PENDING_START_CAM) {
                    startCameraStream();
                } else {
                    applySourceUi();
                    refreshGuide();
                }
            } else {
                tvHint.setText("没有相机权限，摄像头推流用不了");
            }
        }
    }

    @Override protected void onActivityResult(int req, int resultCode, Intent data) {
        super.onActivityResult(req, resultCode, data);
        if (req != REQ_PROJECTION) return;
        if (resultCode != RESULT_OK || data == null) {
            tvInfo.setText("没有拿到录屏授权，推流没启动");
            return;
        }
        Status.projRc = resultCode;
        Status.projData = data;
        startStream(resultCode, data);
    }

    private void startStream(int resultCode, Intent data) {
        Prefs.Target t = Prefs.current(this);
        Intent i = new Intent(this, StreamService.class);
        i.setAction(StreamService.ACTION_START);
        i.putExtra(StreamService.EXTRA_URL, t.url);
        i.putExtra(StreamService.EXTRA_RES, t.res);
        i.putExtra(StreamService.EXTRA_BITRATE, t.bitrate);
        i.putExtra(StreamService.EXTRA_FPS, t.fps);
        i.putExtra(StreamService.EXTRA_AUDIO, t.audio == Prefs.AUDIO_MIC ? "mic"
                : t.audio == Prefs.AUDIO_NONE ? "none" : "internal");
        i.putExtra(StreamService.EXTRA_ORIENT, t.orient);
        i.putExtra(StreamService.EXTRA_RC, resultCode);
        i.putExtra(StreamService.EXTRA_DATA, data);
        i.putExtra(StreamService.EXTRA_SOURCE, t.source);
        if (Build.VERSION.SDK_INT >= 26) startForegroundService(i); else startService(i);

        // Android 14+ 的 token 一次性，已交给 Service，立刻从进程里清掉避免下次误用失效 token；
        // Android 13 及以下保留缓存，供远程 API start 复用（不必再弹框）。
        if (!Consent.reusable()) {
            Status.projData = null;
            Status.projRc = 0;
        }

        // 关键体验：点一下启动后立刻退到后台，让被推的内容露出来
        moveTaskToBack(true);
    }
}
