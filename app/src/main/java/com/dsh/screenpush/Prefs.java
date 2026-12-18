package com.dsh.screenpush;

import android.content.Context;
import android.content.SharedPreferences;

import org.json.JSONArray;
import org.json.JSONObject;

import java.util.ArrayList;
import java.util.List;

/** 推流目标模型 + 存取 */
public class Prefs {
    private static final String FILE = "screenpush";
    private static final String K_TARGETS = "targets";
    private static final String K_CURRENT = "current_id";
    private static final String K_SERIAL = "serial";
    private static final String K_GUIDE = "guide_done";
    private static final String K_PREVIEW = "cam_preview_on";

    // ---- 集群上报（models.jianghugs.shop / 自建 fleet 服务）----
    public static final String K_FLEET_URL = "fleet_url";
    public static final String K_FLEET_KEY = "fleet_regkey";
    public static final String K_FLEET_TOKEN = "fleet_token";
    public static final String K_FLEET_SEC = "fleet_sec";
    public static final String K_FLEET_REGION = "fleet_region";
    public static final String K_FLEET_BAT = "fleet_bat_stop";
    public static final String K_FLEET_CPU = "fleet_cpu_limit";
    public static final String K_FLEET_TEMP = "fleet_temp_limit";

    /** 出厂默认集群服务地址与注册密钥（注册后仍需 Web 批准才上报） */
    public static final String FLEET_URL_DEFAULT = "https://models.jianghugs.shop";
    public static final String FLEET_KEY_DEFAULT = "sk-reg-780ebbd2c3c0c913";

    public static final int ORIENT_PORTRAIT = 0;
    public static final int ORIENT_LANDSCAPE = 1;
    public static final int ORIENT_FOLLOW = 2;

    public static final int AUDIO_INTERNAL = 0;
    public static final int AUDIO_MIC = 1;
    public static final int AUDIO_NONE = 2;

    /** 视频源：屏幕 / 后置摄像头 / 前置摄像头 */
    public static final int SRC_SCREEN = 0;
    public static final int SRC_BACK = 1;
    public static final int SRC_FRONT = 2;

    public static class Target {
        public String id = "";
        public String name = "新目标";
        public String url = "rtmp://192.168.0.213:1935/cam";
        public int orient = ORIENT_PORTRAIT;   // 0 竖屏 1 横屏 2 跟随
        public int res = 1080;                 // 短边像素 720/1080
        public int fps = 30;
        public int bitrate = 8000;             // kbps
        public int audio = AUDIO_INTERNAL;     // 0 内部 1 麦克风 2 静音
        public int source = SRC_SCREEN;        // 0 屏幕 1 后置 2 前置
        public boolean autoStart = false;      // 开机自动推流
        public boolean adaptive = false;       // P2 自适应码率

        public boolean isCamera() { return source != SRC_SCREEN; }

        public String sourceText() {
            return source == SRC_BACK ? "后置" : source == SRC_FRONT ? "前置" : "屏幕";
        }

        public String orientText() {
            return orient == ORIENT_LANDSCAPE ? "横屏 16:9" : orient == ORIENT_FOLLOW ? "跟随屏幕" : "竖屏 9:16";
        }

        public String audioText() {
            return audio == AUDIO_MIC ? "麦克风" : audio == AUDIO_NONE ? "静音" : "内部声音";
        }

        public String metaLine() {
            return sourceText() + " · " + res + "p · " + fps + "fps · " + bitrate + "k · H264 · " + audioText();
        }

        public Target copy() {
            Target t = new Target();
            t.id = id; t.name = name; t.url = url; t.orient = orient;
            t.res = res; t.fps = fps; t.bitrate = bitrate; t.audio = audio;
            t.source = source; t.autoStart = autoStart; t.adaptive = adaptive;
            return t;
        }

        public JSONObject toJson() {
            JSONObject o = new JSONObject();
            try {
                o.put("id", id); o.put("name", name); o.put("url", url);
                o.put("orient", orient); o.put("res", res); o.put("fps", fps);
                o.put("bitrate", bitrate); o.put("audio", audio);
                o.put("source", source); o.put("sourceText", sourceText());
                o.put("autoStart", autoStart);
                o.put("adaptive", adaptive);
            } catch (Exception ignored) { }
            return o;
        }

        public static Target fromJson(JSONObject o) {
            Target t = new Target();
            t.id = o.optString("id", "");
            t.name = o.optString("name", "目标");
            t.url = o.optString("url", "rtmp://192.168.0.213:1935/cam");
            t.orient = o.optInt("orient", ORIENT_PORTRAIT);
            t.res = o.optInt("res", 1080);
            t.fps = o.optInt("fps", 30);
            t.bitrate = o.optInt("bitrate", 8000);
            t.audio = o.optInt("audio", AUDIO_INTERNAL);
            t.source = parseSource(o.opt("source"));
            t.autoStart = o.optBoolean("autoStart", false);
            t.adaptive = o.optBoolean("adaptive", false);
            if (t.id == null || t.id.isEmpty()) t.id = String.valueOf(System.currentTimeMillis());
            return t;
        }
    }

    /** 兼容 "screen"/"back"/"front" 与 0/1/2 两种写法 */
    public static int parseSource(Object v) {
        if (v instanceof Number) {
            int n = ((Number) v).intValue();
            return (n == SRC_BACK || n == SRC_FRONT) ? n : SRC_SCREEN;
        }
        if (v == null) return SRC_SCREEN;
        String s = v.toString().trim().toLowerCase();
        if ("back".equals(s) || "rear".equals(s) || "后置".equals(s)) return SRC_BACK;
        if ("front".equals(s) || "前置".equals(s)) return SRC_FRONT;
        return SRC_SCREEN;
    }

    static SharedPreferences sp(Context c) {
        return c.getSharedPreferences(FILE, Context.MODE_PRIVATE);
    }

    /** 设备号：优先用人工/接口写入的自定义值（安卓 10+ 普通应用读不到 ro.serialno） */
    // ---- 集群上报配置 ----
    public static String fleetUrl(Context c) {
        String s = sp(c).getString(K_FLEET_URL, FLEET_URL_DEFAULT);
        return s == null ? FLEET_URL_DEFAULT : s.trim();
    }

    public static void setFleetUrl(Context c, String s) {
        sp(c).edit().putString(K_FLEET_URL, s == null ? "" : s.trim()).apply();
    }

    public static String fleetKey(Context c) {
        String s = sp(c).getString(K_FLEET_KEY, FLEET_KEY_DEFAULT);
        return s == null ? FLEET_KEY_DEFAULT : s.trim();
    }

    public static void setFleetKey(Context c, String s) {
        sp(c).edit().putString(K_FLEET_KEY, s == null ? "" : s.trim()).apply();
    }

    public static String fleetToken(Context c) {
        String s = sp(c).getString(K_FLEET_TOKEN, "");
        return s == null ? "" : s.trim();
    }

    public static void setFleetToken(Context c, String s) {
        sp(c).edit().putString(K_FLEET_TOKEN, s == null ? "" : s.trim()).apply();
    }

    public static int fleetSec(Context c) {
        return sp(c).getInt(K_FLEET_SEC, 600);
    }

    public static void setFleetSec(Context c, int v) {
        if (v > 0) sp(c).edit().putInt(K_FLEET_SEC, v).apply();
    }

    public static String fleetRegion(Context c) {
        String s = sp(c).getString(K_FLEET_REGION, "");
        return s == null ? "" : s.trim();
    }

    public static void setFleetRegion(Context c, String s) {
        sp(c).edit().putString(K_FLEET_REGION, s == null ? "" : s.trim()).apply();
    }

    public static int fleetBatStop(Context c) {
        return sp(c).getInt(K_FLEET_BAT, 20);
    }

    public static void setFleetInt(Context c, String k, int v) {
        sp(c).edit().putInt(k, v).apply();
    }

    public static String serial(Context c) {
        String s = sp(c).getString(K_SERIAL, "");
        return s == null ? "" : s.trim();
    }

    /** 首启「开工准备」引导是否已关闭 */
    public static boolean guideDone(Context c) {
        return sp(c).getBoolean(K_GUIDE, false);
    }

    public static void setGuideDone(Context c) {
        sp(c).edit().putBoolean(K_GUIDE, true).apply();
    }

    /** 摄像头画面是否显示（用户手动开关，默认关：进 App 不打开相机） */
    public static boolean previewOn(Context c) {
        return sp(c).getBoolean(K_PREVIEW, false);
    }

    public static void setPreviewOn(Context c, boolean on) {
        sp(c).edit().putBoolean(K_PREVIEW, on).apply();
    }

    public static void setSerial(Context c, String s) {
        sp(c).edit().putString(K_SERIAL, s == null ? "" : s.trim()).apply();
    }

    public static synchronized List<Target> targets(Context c) {
        List<Target> out = new ArrayList<>();
        String raw = sp(c).getString(K_TARGETS, "");
        if (raw == null || raw.isEmpty()) return out;
        try {
            JSONArray arr = new JSONArray(raw);
            for (int i = 0; i < arr.length(); i++) {
                JSONObject o = arr.optJSONObject(i);
                if (o != null) out.add(Target.fromJson(o));
            }
        } catch (Exception ignored) { }
        return out;
    }

    public static synchronized void saveTargets(Context c, List<Target> list) {
        JSONArray arr = new JSONArray();
        // 全局唯一化：无论如何写入，最多只保留一个 autoStart（先出现的保留）
        boolean seenAuto = false;
        for (Target t : list) {
            if (t.autoStart) {
                if (seenAuto) t.autoStart = false;
                else seenAuto = true;
            }
            arr.put(t.toJson());
        }
        sp(c).edit().putString(K_TARGETS, arr.toString()).apply();
    }

    /** 首次启动塞一个默认目标 */
    public static synchronized void ensureDefault(Context c) {
        if (!targets(c).isEmpty()) return;
        Target a = new Target();
        a.id = "t1";
        a.name = "PC1080";
        a.url = "rtmp://192.168.0.213:1935/cam";
        a.orient = ORIENT_PORTRAIT;
        a.res = 1080; a.fps = 30; a.bitrate = 8000; a.audio = AUDIO_INTERNAL;
        a.source = SRC_SCREEN;
        List<Target> l = new ArrayList<>();
        l.add(a);
        saveTargets(c, l);
        setCurrentId(c, a.id);
    }

    public static String currentId(Context c) {
        return sp(c).getString(K_CURRENT, "");
    }

    public static void setCurrentId(Context c, String id) {
        sp(c).edit().putString(K_CURRENT, id).apply();
    }

    public static synchronized Target current(Context c) {
        ensureDefault(c);
        List<Target> l = targets(c);
        String cid = currentId(c);
        for (Target t : l) if (t.id.equals(cid)) return t;
        if (!l.isEmpty()) {
            setCurrentId(c, l.get(0).id);
            return l.get(0);
        }
        return new Target();
    }

    /** 新增或按 id 覆盖 */
    public static synchronized void upsert(Context c, Target t) {
        List<Target> l = targets(c);
        if (t.id == null || t.id.isEmpty()) t.id = String.valueOf(System.currentTimeMillis());
        boolean hit = false;
        for (int i = 0; i < l.size(); i++) {
            if (l.get(i).id.equals(t.id)) { l.set(i, t); hit = true; break; }
        }
        if (!hit) l.add(t);
        // 打开 autoStart 时，其它目标的 autoStart 一律关掉（全局唯一）
        if (t.autoStart) {
            for (Target x : l) if (!x.id.equals(t.id)) x.autoStart = false;
        }
        saveTargets(c, l);
        if (currentId(c) == null || currentId(c).isEmpty()) setCurrentId(c, t.id);
    }

    /** 把指定目标设为/取消「开机自启」；设为 on 时其它目标自动关闭（全局唯一） */
    public static synchronized void setAutoStart(Context c, String id, boolean on) {
        if (id == null || id.isEmpty()) return;
        List<Target> l = targets(c);
        boolean hit = false;
        for (Target t : l) if (t.id.equals(id)) { t.autoStart = on; hit = true; }
        if (!hit) return;
        if (on) {
            for (Target t : l) if (!t.id.equals(id)) t.autoStart = false;
        }
        saveTargets(c, l);
    }

    public static synchronized void remove(Context c, String id) {
        List<Target> l = targets(c);
        for (int i = 0; i < l.size(); i++) {
            if (l.get(i).id.equals(id)) { l.remove(i); break; }
        }
        saveTargets(c, l);
        if (id.equals(currentId(c))) {
            setCurrentId(c, l.isEmpty() ? "" : l.get(0).id);
        }
    }

    /** 开机要自动推流的目标（最多一个：第一个开了自启的） */
    public static synchronized Target autoStartTarget(Context c) {
        for (Target t : targets(c)) if (t.autoStart) return t;
        return null;
    }
}
