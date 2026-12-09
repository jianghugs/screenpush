package com.dsh.screenpush;

import android.content.Context;
import android.provider.Settings;

import java.io.BufferedReader;
import java.io.InputStreamReader;

/**
 * 设备标识。
 * 首选系统属性 ro.serialno —— 就是 `adb devices` 里显示的那一串（每台机器不同）。
 * 依次回落：反射 SystemProperties → getprop 命令 → Build.getSerial → ANDROID_ID。
 */
public class Dev {
    private static volatile String cachedSerial;

    public static String serial(Context c) {
        String s = cachedSerial;
        if (s != null && !s.isEmpty()) return s;

        // 0) 人工/接口写入的序列号优先（安卓 10+ 普通应用读不到 ro.serialno）
        try {
            if (c != null) {
                String cs = Prefs.serial(c);
                if (!cs.isEmpty()) return cs;
            }
        } catch (Throwable ignored) { }

        s = "";
        try {
            s = sysProp("ro.serialno");
        } catch (Throwable ignored) { }
        if (bad(s)) {
            try {
                s = sysProp("ro.boot.serialno");
            } catch (Throwable ignored) { }
        }
        if (bad(s)) {
            try {
                s = getprop("ro.serialno");
            } catch (Throwable ignored) { }
        }
        if (bad(s)) {
            try {
                s = android.os.Build.getSerial();
            } catch (Throwable ignored) { }
        }
        if (bad(s) && c != null) {
            try {
                s = Settings.Secure.getString(c.getContentResolver(), Settings.Secure.ANDROID_ID);
            } catch (Throwable ignored) { }
        }
        if (bad(s)) s = "unknown";
        cachedSerial = s;
        return s;
    }

    /** 型号，界面上做副标题 */
    public static String model() {
        String m = android.os.Build.MODEL == null ? "" : android.os.Build.MODEL.trim();
        String b = android.os.Build.BRAND == null ? "" : android.os.Build.BRAND.trim();
        if (!b.isEmpty() && !m.toLowerCase().startsWith(b.toLowerCase())) return (b + " " + m).trim();
        return m;
    }

    private static boolean bad(String s) {
        return s == null || s.isEmpty() || "unknown".equalsIgnoreCase(s) || "null".equalsIgnoreCase(s);
    }

    private static String sysProp(String key) throws Exception {
        Class<?> sp = Class.forName("android.os.SystemProperties");
        Object v = sp.getMethod("get", String.class).invoke(null, key);
        return v == null ? "" : v.toString().trim();
    }

    private static String getprop(String key) throws Exception {
        Process p = Runtime.getRuntime().exec(new String[]{"getprop", key});
        BufferedReader r = new BufferedReader(new InputStreamReader(p.getInputStream(), "UTF-8"));
        String line = r.readLine();
        r.close();
        try { p.waitFor(); } catch (Throwable ignored) { }
        return line == null ? "" : line.trim();
    }
}
