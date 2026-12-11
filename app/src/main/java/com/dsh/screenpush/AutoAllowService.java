package com.dsh.screenpush;

import android.accessibilityservice.AccessibilityService;
import android.accessibilityservice.GestureDescription;
import android.content.Context;
import android.graphics.Path;
import android.graphics.Rect;
import android.os.Build;
import android.provider.Settings;
import android.view.accessibility.AccessibilityEvent;
import android.view.accessibility.AccessibilityNodeInfo;
import android.view.accessibility.AccessibilityWindowInfo;

import java.util.ArrayList;
import java.util.List;

/** 无障碍服务：USB 调试授权弹窗出现时自动点「允许」。 */
public class AutoAllowService extends AccessibilityService {

    public static volatile int clicks = 0;
    public static volatile long lastMs = 0L;
    public static volatile String lastInfo = "";
    private static volatile boolean connected = false;

    private long lastTryMs = 0L;

    private static final String[] ALLOW = {"允许", "确定", "同意", "确认", "始终允许", "allow", "ok"};
    private static final String[] DENY_TEXT = {"撤销", "撤消", "停用", "删除", "重置", "拒绝", "取消授权", "revoke", "deny", "cancel", "disable"};
    private static final String[] NEED_TEXT = {"指纹", "rsa", "允许 usb 调试", "allow usb debugging", "always allow"};
    private static final String[] BLOCK = {"撤销", "撤消", "取消", "拒绝", "停用", "deny", "cancel", "revoke"};

    public static boolean isConnected() { return connected; }

    public static boolean enabled(Context c) {
        try {
            if (connected) return true;
            String s = Settings.Secure.getString(c.getContentResolver(),
                    Settings.Secure.ENABLED_ACCESSIBILITY_SERVICES);
            if (s == null) return false;
            String a = c.getPackageName() + "/" + AutoAllowService.class.getName();
            String b = c.getPackageName() + "/.AutoAllowService";
            return s.contains(a) || s.contains(b);
        } catch (Throwable t) {
            return connected;
        }
    }

    @Override protected void onServiceConnected() {
        super.onServiceConnected();
        connected = true;
        android.util.Log.i("DshAcc", "无障碍服务已连接");
    }

    @Override public boolean onUnbind(android.content.Intent intent) {
        connected = false;
        return super.onUnbind(intent);
    }

    @Override public void onInterrupt() { connected = false; }

    @Override public void onAccessibilityEvent(AccessibilityEvent ev) {
        if (ev == null) return;
        int type = ev.getEventType();
        if (type != AccessibilityEvent.TYPE_WINDOW_STATE_CHANGED
                && type != AccessibilityEvent.TYPE_WINDOW_CONTENT_CHANGED) return;
        long now = System.currentTimeMillis();
        if (now - lastTryMs < 350) return;
        lastTryMs = now;

        List<AccessibilityNodeInfo> roots = new ArrayList<>();
        try {
            AccessibilityNodeInfo r = getRootInActiveWindow();
            if (r != null) roots.add(r);
        } catch (Throwable ignored) { }
        try {
            List<AccessibilityWindowInfo> ws = getWindows();
            if (ws != null) {
                for (int i = 0; i < ws.size(); i++) {
                    AccessibilityWindowInfo w = ws.get(i);
                    if (w == null) continue;
                    AccessibilityNodeInfo r = w.getRoot();
                    if (r != null) roots.add(r);
                }
            }
        } catch (Throwable ignored) { }
        for (int i = 0; i < roots.size(); i++) {
            if (tryRoot(roots.get(i))) return;
        }
    }

    private boolean tryRoot(AccessibilityNodeInfo root) {
        StringBuilder sb = new StringBuilder();
        List<AccessibilityNodeInfo> nodes = new ArrayList<AccessibilityNodeInfo>();
        collect(root, sb, nodes, 0);
        String all = sb.toString();
        String low = all.toLowerCase();
        if (!low.contains("usb")) return false;
        if (!(all.contains("调试") || low.contains("debug"))) return false;
        for (int i = 0; i < DENY_TEXT.length; i++) {
            String d = DENY_TEXT[i];
            if (all.contains(d) || low.contains(d)) return false;
        }
        boolean sign = false;
        for (int i = 0; i < NEED_TEXT.length; i++) {
            String d = NEED_TEXT[i];
            if (all.contains(d) || low.contains(d)) { sign = true; break; }
        }
        if (!sign) return false;
        for (int i = 0; i < nodes.size(); i++) {
            AccessibilityNodeInfo n = nodes.get(i);
            String s = "";
            CharSequence t = n.getText();
            if (t != null) s = t.toString().trim();
            if (s.isEmpty()) {
                CharSequence d = n.getContentDescription();
                if (d != null) s = d.toString().trim();
            }
            if (s.isEmpty() || !isAllow(s)) continue;
            if (click(n)) { mark(all); return true; }
        }
        return false;
    }

    private boolean isAllow(String s) {
        String low = s.toLowerCase();
        for (int i = 0; i < BLOCK.length; i++) {
            if (low.contains(BLOCK[i])) return false;
        }
        for (int i = 0; i < ALLOW.length; i++) {
            if (low.equals(ALLOW[i])) return true;
            if (s.length() <= 6 && low.contains(ALLOW[i])) return true;
        }
        return false;
    }

    private boolean click(AccessibilityNodeInfo n) {
        AccessibilityNodeInfo cur = n;
        for (int i = 0; i < 5 && cur != null; i++) {
            if (cur.isClickable() && cur.performAction(AccessibilityNodeInfo.ACTION_CLICK)) return true;
            AccessibilityNodeInfo p = cur.getParent();
            if (p == null) break;
            cur = p;
        }
        Rect r = new Rect();
        n.getBoundsInScreen(r);
        return tap(r.centerX(), r.centerY());
    }

    private boolean tap(int x, int y) {
        if (Build.VERSION.SDK_INT < 24) return false;
        try {
            Path p = new Path();
            p.moveTo(x, y);
            GestureDescription.StrokeDescription sd =
                    new GestureDescription.StrokeDescription(p, 0, 60);
            GestureDescription gd = new GestureDescription.Builder().addStroke(sd).build();
            return dispatchGesture(gd, null, null);
        } catch (Throwable t) {
            return false;
        }
    }

    private void mark(String all) {
        clicks++;
        lastMs = System.currentTimeMillis();
        lastInfo = all.length() > 80 ? all.substring(0, 80) : all;
        android.util.Log.i("DshAcc", "已自动点允许: " + lastInfo);
    }

    private void collect(AccessibilityNodeInfo n, StringBuilder sb,
                         List<AccessibilityNodeInfo> out, int depth) {
        if (n == null || depth > 20 || out.size() > 500) return;
        out.add(n);
        CharSequence t = n.getText();
        if (t != null) sb.append(t).append(' ');
        CharSequence d = n.getContentDescription();
        if (d != null) sb.append(d).append(' ');
        int cnt = n.getChildCount();
        for (int i = 0; i < cnt; i++) {
            AccessibilityNodeInfo c = n.getChild(i);
            if (c != null) collect(c, sb, out, depth + 1);
        }
    }
}
