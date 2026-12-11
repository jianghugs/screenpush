package com.dsh.screenpush;

import android.app.ActivityManager;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.net.TrafficStats;
import android.os.BatteryManager;
import android.os.Build;
import android.os.Environment;
import android.os.StatFs;
import android.os.SystemClock;

import org.json.JSONObject;

import java.io.BufferedReader;
import java.io.ByteArrayOutputStream;
import java.io.FileReader;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.concurrent.Executors;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.TimeUnit;

/**
 * 集群上报器：注册拿令牌 → 按间隔上报负载 → 收到配置即热生效。
 * 全部走 HTTPS + Bearer 令牌，不申请额外系统权限。
 */
public class FleetReporter {
    /** 未启动 / 未配置 / 注册中 / 待批准 / 已连接 / 上报失败 / 令牌失效 */
    public static volatile String state = "未启动";
    public static volatile long lastMs = 0;
    public static volatile String lastErr = "";
    public static volatile String lastCfg = "";

    private static ScheduledExecutorService ex;
    private static long prevTotal = -1, prevIdle = -1, prevRx = -1, prevTx = -1;

    public static synchronized void start(Context c) {
        if (ex != null) return;
        final Context app = c.getApplicationContext();
        ex = Executors.newSingleThreadScheduledExecutor();
        ex.scheduleWithFixedDelay(new Runnable() {
            @Override public void run() {
                try { tick(app); } catch (Throwable t) { lastErr = brief(t); }
            }
        }, 8, 30, TimeUnit.SECONDS);
    }

    /** 立刻跑一轮（接口/界面点「立即上报」） */
    public static void kick(Context c) {
        start(c);
        final Context app = c.getApplicationContext();
        final ScheduledExecutorService e = ex;
        if (e == null) return;
        e.execute(new Runnable() {
            @Override public void run() {
                try { lastMs = 0; tick(app); } catch (Throwable t) { lastErr = brief(t); }
            }
        });
    }

    public static String statusLine(Context c) {
        String when = lastMs <= 0 ? "尚未上报"
                : (Math.max(0, (System.currentTimeMillis() - lastMs) / 60000) + " 分钟前");
        String s = "集群 " + state + " \u00b7 " + when;
        if (lastErr != null && !lastErr.isEmpty()) s += " \u00b7 " + lastErr;
        return s;
    }

    public static String deviceId(Context c) {
        String s = Dev.serial(c);
        if (s == null) s = "";
        s = s.trim();
        if (s.isEmpty()) {
            try {
                s = android.provider.Settings.Secure.getString(c.getContentResolver(),
                        android.provider.Settings.Secure.ANDROID_ID);
            } catch (Throwable ignored) { }
        }
        if (s == null) s = "";
        s = s.trim();
        if (s.isEmpty()) s = "unknown-device";
        return s;
    }

    // ---------- 主循环 ----------

    private static void tick(Context c) {
        String base = Prefs.fleetUrl(c);
        String key = Prefs.fleetKey(c);
        if (base.isEmpty() || key.isEmpty()) { state = "未配置"; return; }
        if (!base.startsWith("http")) { state = "未配置"; lastErr = "服务器地址需以 http 开头"; return; }

        String tok = Prefs.fleetToken(c);
        if (tok.isEmpty()) {
            tok = register(c, base, key);
            if (tok == null || tok.isEmpty()) return;
        }

        long now = System.currentTimeMillis();
        long gap = "待批准".equals(state) ? 60000L : Math.max(60, Prefs.fleetSec(c)) * 1000L;
        if (lastMs > 0 && now - lastMs < gap) return;

        JSONObject body = metrics(c);
        HttpURLConnection cn = null;
        try {
            cn = open(base + "/api/v1/report", "POST", tok);
            lastRaw = body.toString();
            send(cn, body.toString());
            int code = cn.getResponseCode();
            String txt = read(cn, code >= 400);
            if (code == 200) {
                lastMs = System.currentTimeMillis();
                state = "已连接"; lastErr = "";
                JSONObject o = new JSONObject(txt);
                JSONObject cfg = o.optJSONObject("config");
                if (cfg != null) apply(c, cfg);
            } else if (code == 403) {
                lastMs = System.currentTimeMillis();
                state = "待批准"; lastErr = "等 Web 批准";
            } else if (code == 401) {
                Prefs.setFleetToken(c, "");
                state = "令牌失效"; lastErr = "重新注册";
            } else {
                lastMs = System.currentTimeMillis();
                state = "上报失败"; lastErr = "HTTP " + code + " " + cut(txt);
            }
        } catch (Throwable t) {
            state = "上报异常"; lastErr = brief(t);
            lastMs = System.currentTimeMillis();
        } finally {
            if (cn != null) cn.disconnect();
        }
    }

    private static String register(Context c, String base, String key) {
        JSONObject b = new JSONObject();
        try {
            b.put("device_id", deviceId(c));
            b.put("model", Build.MANUFACTURER + " " + Build.MODEL);
            b.put("android", "Android " + Build.VERSION.RELEASE + " (SDK " + Build.VERSION.SDK_INT + ")");
            b.put("region", Prefs.fleetRegion(c));
        } catch (Exception ignored) { }
        HttpURLConnection cn = null;
        try {
            cn = open(base + "/api/v1/register", "POST", null);
            cn.setRequestProperty("X-Register-Key", key);
            send(cn, b.toString());
            int code = cn.getResponseCode();
            String txt = read(cn, code >= 400);
            if (code != 200) {
                state = "注册失败"; lastErr = "HTTP " + code + " " + cut(txt);
                lastMs = System.currentTimeMillis();
                return null;
            }
            JSONObject o = new JSONObject(txt);
            String tok = o.optString("token", "");
            if (!tok.isEmpty()) Prefs.setFleetToken(c, tok);
            boolean ok = o.optBoolean("approved", false);
            state = ok ? "已连接" : "待批准";
            lastErr = ok ? "" : "等 Web 批准";
            lastMs = 0;
            return tok;
        } catch (Throwable t) {
            state = "注册异常"; lastErr = brief(t);
            lastMs = System.currentTimeMillis();
            return null;
        } finally {
            if (cn != null) cn.disconnect();
        }
    }

    // ---------- 采集 ----------

    private static JSONObject metrics(Context c) {
        JSONObject o = new JSONObject();
        try {
            o.put("device_id", deviceId(c));
            o.put("model", Build.MANUFACTURER + " " + Build.MODEL);
            o.put("android", "Android " + Build.VERSION.RELEASE + " (SDK " + Build.VERSION.SDK_INT + ")");
            o.put("region", Prefs.fleetRegion(c));
            o.put("cpu", cpuPct());
            o.put("app_cpu", appCpuPct());
            o.put("mem", memPct(c));
            o.put("disk", diskPct());
            int[] bt = battery(c);
            o.put("battery", bt[0]);
            o.put("temp", (int) Math.round(bt[1] / 10.0));
            long rx = TrafficStats.getTotalRxBytes();
            long tx = TrafficStats.getTotalTxBytes();
            long drx = prevRx < 0 ? 0 : Math.max(0, rx - prevRx);
            long dtx = prevTx < 0 ? 0 : Math.max(0, tx - prevTx);
            prevRx = rx; prevTx = tx;
            o.put("rx", drx);
            o.put("tx", dtx);
            o.put("uptime_s", SystemClock.elapsedRealtime() / 1000);
            o.put("state", Status.running ? "running" : "idle");
            o.put("bitrate_kbps", Status.bitrateKbps);
        } catch (Exception ignored) { }
        return o;
    }

    static volatile String cpuErr = "";
    public static volatile String lastRaw = "";


    /** 诊断：探测各 CPU 数据源在本机是否可读 */
    static String probe() {
        StringBuilder b = new StringBuilder();
        b.append("loadavg=");
        try (BufferedReader r = new BufferedReader(new FileReader("/proc/loadavg"))) { b.append(r.readLine()); }
        catch (Throwable t) { b.append("ERR:").append(t.getClass().getSimpleName()); }
        b.append(";self=");
        try (BufferedReader r = new BufferedReader(new FileReader("/proc/self/stat"))) {
            String l = r.readLine(); b.append(l == null ? "null" : l.substring(0, Math.min(60, l.length())));
        } catch (Throwable t) { b.append("ERR:").append(t.getClass().getSimpleName()); }
        b.append(";freq=");
        try (BufferedReader r = new BufferedReader(new FileReader("/sys/devices/system/cpu/cpu0/cpufreq/scaling_cur_freq"))) {
            b.append(r.readLine());
        } catch (Throwable t) { b.append("ERR:").append(t.getClass().getSimpleName()); }
        b.append(";cpuinfo=");
        try (BufferedReader r = new BufferedReader(new FileReader("/proc/cpuinfo"))) { b.append(r.readLine()); }
        catch (Throwable t) { b.append("ERR:").append(t.getClass().getSimpleName()); }
        return b.toString();
    }

    /** 整机负载近似：各核心当前频率 / 最高频率 的均值（/proc/stat 在 MIUI 上被拒） */
    private static int cpuPct() {
        long sum = 0, mx = 0; int n = 0;
        int cores = Runtime.getRuntime().availableProcessors();
        for (int i = 0; i < cores; i++) {
            long cur = readNum("/sys/devices/system/cpu/cpu" + i + "/cpufreq/scaling_cur_freq");
            long max = readNum("/sys/devices/system/cpu/cpu" + i + "/cpufreq/cpuinfo_max_freq");
            if (cur > 0 && max > 0) { sum += cur; mx += max; n++; }
        }
        if (n == 0 || mx <= 0) return 0;
        return (int) Math.max(0, Math.min(100, Math.round(100.0 * sum / mx)));
    }

    private static long readNum(String path) {
        try (BufferedReader r = new BufferedReader(new FileReader(path))) {
            String l = r.readLine();
            return l == null ? -1 : Long.parseLong(l.trim());
        } catch (Throwable t) { return -1; }
    }

    /** 自身进程 CPU 占用（单核归一，多线程可 >100） */
    private static long prevCpuTicks = -1, prevCpuMs = -1;

    private static int appCpuPct() {
        try {
            String[] p = new String[64];
            try (BufferedReader r = new BufferedReader(new FileReader("/proc/self/stat"))) {
                String l = r.readLine();
                if (l == null) return 0;
                p = l.trim().split("\\s+");
            }
            if (p.length < 15) return 0;
            long ticks = Long.parseLong(p[13]) + Long.parseLong(p[14]);
            long ms = System.currentTimeMillis();
            if (prevCpuTicks < 0) { prevCpuTicks = ticks; prevCpuMs = ms; return 0; }
            long dt = ticks - prevCpuTicks, dm = ms - prevCpuMs;
            prevCpuTicks = ticks; prevCpuMs = ms;
            if (dt <= 0 || dm <= 0) return 0;
            return (int) Math.round(100.0 * dt * 10.0 / dm); // 100Hz
        } catch (Throwable t) { return 0; }
    }

    private static long[] cpuSnap() {
        try (BufferedReader r = new BufferedReader(new FileReader("/proc/stat"))) {
            String line = r.readLine();
            if (line == null) return null;
            String[] p = line.trim().split("\\s+");
            long total = 0;
            for (int i = 1; i < p.length && i <= 8; i++) total += Long.parseLong(p[i]);
            long idle = Long.parseLong(p[4]) + (p.length > 5 ? Long.parseLong(p[5]) : 0);
            return new long[]{total, idle};
        } catch (Throwable t) {
            cpuErr = t.getClass().getSimpleName() + ": " + t.getMessage();
            return null;
        }
    }

    private static int memPct(Context c) {
        try {
            ActivityManager am = (ActivityManager) c.getSystemService(Context.ACTIVITY_SERVICE);
            ActivityManager.MemoryInfo mi = new ActivityManager.MemoryInfo();
            am.getMemoryInfo(mi);
            if (mi.totalMem <= 0) return 0;
            return (int) Math.round(100.0 * (mi.totalMem - mi.availMem) / mi.totalMem);
        } catch (Throwable t) {
            return 0;
        }
    }

    private static int diskPct() {
        try {
            StatFs f = new StatFs(Environment.getDataDirectory().getPath());
            long total = f.getBlockCountLong() * f.getBlockSizeLong();
            long avail = f.getAvailableBlocksLong() * f.getBlockSizeLong();
            if (total <= 0) return 0;
            return (int) Math.round(100.0 * (total - avail) / total);
        } catch (Throwable t) {
            return 0;
        }
    }

    /** {电量百分比, 温度(0.1 度)} */
    private static int[] battery(Context c) {
        int lvl = -1, temp = 0;
        try {
            Intent i = c.registerReceiver(null, new IntentFilter(Intent.ACTION_BATTERY_CHANGED));
            if (i != null) {
                int l = i.getIntExtra(BatteryManager.EXTRA_LEVEL, -1);
                int s = i.getIntExtra(BatteryManager.EXTRA_SCALE, 100);
                if (l >= 0 && s > 0) lvl = l * 100 / s;
                temp = i.getIntExtra(BatteryManager.EXTRA_TEMPERATURE, 0);
            }
        } catch (Throwable ignored) { }
        if (lvl < 0) lvl = 0;
        return new int[]{lvl, temp};
    }

    // ---------- 下发配置热生效 ----------

    private static void apply(Context c, JSONObject cfg) {
        try {
            lastCfg = cfg.toString();
            Prefs.Target t = Prefs.current(c);
            Prefs.Target n = t.copy();

            String rtmp = cfg.optString("rtmp", "");
            if (!rtmp.isEmpty()) n.url = rtmp.replace("{device_id}", deviceId(c));
            int w = cfg.optInt("width", 0), h = cfg.optInt("height", 0);
            if (w > 0 && h > 0) {
                n.res = Math.min(w, h) >= 1080 ? 1080 : 720;
                n.orient = h > w ? Prefs.ORIENT_PORTRAIT : Prefs.ORIENT_LANDSCAPE;
            }
            int fps = cfg.optInt("fps", 0);
            if (fps > 0) n.fps = fps;
            int br = cfg.optInt("bitrate_kbps", 0);
            if (br > 0) n.bitrate = br;
            if (cfg.has("auto_start")) n.autoStart = cfg.optBoolean("auto_start", n.autoStart);

            int rs = cfg.optInt("report_sec", 0);
            if (rs > 0) Prefs.setFleetSec(c, rs);
            if (cfg.has("cpu_limit")) Prefs.setFleetInt(c, Prefs.K_FLEET_CPU, cfg.optInt("cpu_limit", 70));
            if (cfg.has("temp_limit")) Prefs.setFleetInt(c, Prefs.K_FLEET_TEMP, cfg.optInt("temp_limit", 45));
            if (cfg.has("battery_stop")) Prefs.setFleetInt(c, Prefs.K_FLEET_BAT, cfg.optInt("battery_stop", 20));

            boolean changed = !n.url.equals(t.url) || n.res != t.res || n.fps != t.fps
                    || n.bitrate != t.bitrate || n.orient != t.orient || n.autoStart != t.autoStart;
            if (changed) {
                Prefs.upsert(c, n);
                if (Status.running && n.source == Prefs.SRC_SCREEN
                        && Status.projData != null && StreamService.INSTANCE != null) {
                    StreamService.INSTANCE.beginStream(Status.projRc, Status.projData, n.url,
                            n.res, n.bitrate, n.fps, audioStr(n.audio), n.orient);
                }
            }

            int bat = battery(c)[0];
            int stop = Prefs.fleetBatStop(c);
            if (stop > 0 && bat > 0 && bat <= stop && Status.running) {
                Intent i = new Intent(c, StreamService.class);
                i.setAction(StreamService.ACTION_STOP);
                c.startService(i);
            }
        } catch (Throwable t) {
            lastErr = brief(t);
        }
    }

    private static String audioStr(int a) {
        return a == Prefs.AUDIO_MIC ? "mic" : a == Prefs.AUDIO_NONE ? "none" : "internal";
    }

    // ---------- HTTP ----------

    private static HttpURLConnection open(String url, String method, String token) throws Exception {
        HttpURLConnection cn = (HttpURLConnection) new URL(url).openConnection();
        cn.setConnectTimeout(8000);
        cn.setReadTimeout(15000);
        cn.setRequestMethod(method);
        cn.setRequestProperty("Content-Type", "application/json; charset=utf-8");
        cn.setRequestProperty("User-Agent", "ScreenPush/" + BuildConfig.VERSION_NAME);
        if (token != null && !token.isEmpty()) cn.setRequestProperty("Authorization", "Bearer " + token);
        cn.setDoInput(true);
        if (!"GET".equals(method)) cn.setDoOutput(true);
        return cn;
    }

    private static void send(HttpURLConnection cn, String body) throws Exception {
        byte[] b = body.getBytes(StandardCharsets.UTF_8);
        cn.setFixedLengthStreamingMode(b.length);
        OutputStream os = cn.getOutputStream();
        os.write(b);
        os.flush();
        os.close();
    }

    private static String read(HttpURLConnection cn, boolean err) throws Exception {
        InputStream is = err ? cn.getErrorStream() : cn.getInputStream();
        if (is == null) return "";
        ByteArrayOutputStream bo = new ByteArrayOutputStream();
        byte[] buf = new byte[4096];
        int n;
        while ((n = is.read(buf)) > 0) bo.write(buf, 0, n);
        is.close();
        return new String(bo.toByteArray(), StandardCharsets.UTF_8);
    }

    private static String cut(String s) {
        if (s == null) return "";
        s = s.replace('\n', ' ').trim();
        return s.length() > 90 ? s.substring(0, 90) : s;
    }

    private static String brief(Throwable t) {
        String m = t.getClass().getSimpleName();
        if (t.getMessage() != null) m += ": " + t.getMessage();
        return cut(m);
    }
}
