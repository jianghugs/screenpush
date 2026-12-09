package com.dsh.screenpush;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.os.Build;

/**
 * 开机自启。
 * 摄像头源：可以全自动起流（相机权限是常规授权，重启依然有效）。
 * 屏幕源：系统录屏授权（MediaProjection token）不可持久，只能把服务拉起来待命，
 *        界面里点一下授权才能起流 —— 这是 Android 的硬限制，任何 App 都绕不过。
 */
public class BootReceiver extends BroadcastReceiver {
    @Override public void onReceive(Context c, Intent intent) {
        String a = intent == null ? null : intent.getAction();
        if (a == null) return;
        boolean boot = Intent.ACTION_BOOT_COMPLETED.equals(a)
                || "android.intent.action.QUICKBOOT_POWERON".equals(a)
                || "android.intent.action.LOCKED_BOOT_COMPLETED".equals(a);
        if (!boot) return;

        try {
            ApiServer.start(c);
            Intent svc = new Intent(c, StreamService.class);
            svc.setAction(StreamService.ACTION_ARM);
            if (Build.VERSION.SDK_INT >= 26) c.startForegroundService(svc); else c.startService(svc);
        } catch (Throwable ignored) { }

        Prefs.Target t = Prefs.autoStartTarget(c);
        if (t == null) return;

        // 后台起摄像头有两道系统闸：①Android 10+ 禁止后台启动 Activity；
        // ②没有可见窗口时相机会被策略禁用（CAMERA_DISABLED）。
        // 有「显示在其他应用上层」权限时系统允许后台启动 Activity，两个问题一起解决。
        boolean overlay = Build.VERSION.SDK_INT < 23
                || android.provider.Settings.canDrawOverlays(c);
        if (overlay) {
            try {
                Intent ui = new Intent(c, MainActivity.class);
                ui.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_CLEAR_TOP);
                ui.putExtra("autoStart", true);
                c.startActivity(ui);
            } catch (Throwable ignored) { }
            return;
        }
        // 没权限就退化为静默拉起服务（接口可用，界面里点一下即起流）
        try {
            Intent auto = new Intent(c, StreamService.class);
            auto.setAction(StreamService.ACTION_AUTO_CAM);
            if (Build.VERSION.SDK_INT >= 26) c.startForegroundService(auto); else c.startService(auto);
        } catch (Throwable ignored) { }
    }
}
