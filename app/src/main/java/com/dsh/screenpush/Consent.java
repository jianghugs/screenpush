package com.dsh.screenpush;

import android.os.Build;

/**
 * 录屏授权（MediaProjection）的版本差异判定。
 *
 * Android 13（API 33）及以下：授权结果可以在进程内缓存复用，
 * 一次授权后再次起流 / 远程 API start 都不必重新弹框。
 *
 * Android 14（API 34）起：系统收紧为「一次会话一次授权」，
 * 复用旧 token 会被直接拒绝（SecurityException）或立刻 onStop 收回。
 *
 * 注意：无论哪个版本，token 都绑定进程，手机重启 / 进程被杀后必然失效，
 * 所以「屏幕源开机自启」在任何版本上都不可能自动完成（摄像头源不受影响）。
 */
public final class Consent {

    private Consent() { }

    /** 当前系统是否允许缓存复用录屏授权（Android 13 及以下为 true） */
    public static boolean reusable() {
        return Build.VERSION.SDK_INT < 34;
    }

    /** 面向用户的说明片段 */
    public static String hint() {
        return reusable()
                ? "Android 13 及以下：授权一次后可复用，远程开播免弹框"
                : "Android 14+：每次开播都需系统确认一次";
    }
}
