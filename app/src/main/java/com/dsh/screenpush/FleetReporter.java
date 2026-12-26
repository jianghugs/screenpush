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
import java.util.concurrent.atomic.AtomicBoolean;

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
    /** 本次采样读数：只有上报 200 成功后才 commit 到 prevRx/prevTx，失败不丢这一段增量 */
    private static long pendingRx = -1, pendingTx = -1;
    /** 下一次允许上报的时间点（毫秒）：成功按 report_sec 调度，失败按类型快速重试 */
    private static volatile long nextTryAt = 0;
    /** 防并发重入：已有 requestSync 投递的同步任务在排队或执行中时，合并后续触发 */
    private static final AtomicBoolean syncPending = new AtomicBoolean(false);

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
                try { nextTryAt = 0; tick(app); } catch (Throwable t) { lastErr = brief(t); }
            }
        });
    }

    /**
     * 非阻塞投递一次「立即上报 + 拉取并应用最新 config」（复用 tick 的 /api/v1/report + apply 路径）。
     * 投递到 FleetReporter 单线程执行器，调用方（如 HTTP 线程）不等待网络往返。
     * 返回 true 表示新投递了任务；返回 false 表示已有同步任务在排队/执行中，本次合并复用。
     */
    public static boolean requestSync(Context c) {
        start(c);
        final Context app = c.getApplicationContext();
        final ScheduledExecutorService e = ex;
        if (e == null) throw new IllegalStateException("FleetReporter executor unavailable");
        if (!syncPending.compareAndSet(false, true)) return false;
        try {
            e.execute(new Runnable() {
                @Override public void run() {
                    try {
                        nextTryAt = 0;
                        tick(app);
                    } catch (Throwable t) {
                        lastErr = brief(t);
                    } finally {
                        syncPending.set(false);
                    }
                }
            });
            return true;
        } catch (Throwable t) {
            syncPending.set(false);
            throw t;
        }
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
        // 去掉尾部斜杠，避免拼出 //api/v1/...
        while (base.endsWith("/")) base = base.substring(0, base.length() - 1);
        if (base.isEmpty() || key.isEmpty()) { state = "未配置"; return; }
        if (!base.regionMatches(true, 0, "http://", 0, 7)
                && !base.regionMatches(true, 0, "https://", 0, 8)) {
            state = "未配置"; lastErr = "服务器地址需以 http:// 或 https:// 开头"; return;
        }

        long now = System.currentTimeMillis();
        if (now < nextTryAt) return;

        String tok = Prefs.fleetToken(c);
        if (tok.isEmpty()) {
            tok = register(c, base, key);
            if (tok == null || tok.isEmpty()) return;
        }

        JSONObject body = metrics(c);
        HttpURLConnection cn = null;
        try {
            cn = open(base + "/api/v1/report", "POST", tok);
            lastRaw = body.toString();
            send(cn, body.toString());
            int code = cn.getResponseCode();
            String txt = read(cn, code >= 400);
            if (code == 200) {
                long okAt = System.currentTimeMillis();
                lastMs = okAt;
                commitPendingMetrics();
                state = "已连接"; lastErr = "";
                JSONObject o = new JSONObject(txt);
                JSONObject cfg = o.optJSONObject("config");
                if (cfg != null) apply(c, cfg);
                // apply() 里可能刚更新了 report_sec，这里按最新值排下一次
                nextTryAt = okAt + Math.max(60, Prefs.fleetSec(c)) * 1000L;
            } else if (code == 403) {
                // 403 = 已注册但还没被 Web 批准（或已被移出批准列表）：保留 token 等批准，不重新注册
                state = "待批准"; lastErr = "等 Web 批准";
                nextTryAt = System.currentTimeMillis() + 60000L;
            } else if (code == 401) {
                // 401 不能立刻清 token 再自动 register：服务端把已批准设备重新注册会降级为 pending。
                // 保留 token，明确告诉用户需要重新授权；只有显式 resetToken 才会清掉重注册。
                state = "令牌失效，需重新授权";
                lastErr = "令牌被服务端拒绝，请重新授权（resetToken）";
                nextTryAt = System.currentTimeMillis() + 3600000L;
            } else {
                state = "上报失败"; lastErr = "HTTP " + code + " " + cut(txt);
                nextTryAt = System.currentTimeMillis() + 30000L;
            }
        } catch (Throwable t) {
            state = "上报异常"; lastErr = brief(t);
            nextTryAt = System.currentTimeMillis() + 30000L;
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
                nextTryAt = System.currentTimeMillis() + 60000L;
                return null;
            }
            JSONObject o = new JSONObject(txt);
            String tok = o.optString("token", "");
            if (!tok.isEmpty()) Prefs.setFleetToken(c, tok);
            boolean ok = o.optBoolean("approved", false);
            state = ok ? "已连接" : "待批准";
            lastErr = ok ? "" : "等 Web 批准";
            lastMs = 0;
            nextTryAt = 0;
            return tok;
        } catch (Throwable t) {
            state = "注册异常"; lastErr = brief(t);
            nextTryAt = System.currentTimeMillis() + 60000L;
            return null;
        } finally {
            if (cn != null) cn.disconnect();
        }
    }

    /** 上报 200 成功后才把本次采样读数固化为基准，失败时下一次成功上报会合并多段流量增量 */
    private static void commitPendingMetrics() {
        if (pendingRx >= 0) prevRx = pendingRx;
        if (pendingTx >= 0) prevTx = pendingTx;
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
            pendingRx = rx; pendingTx = tx;
            o.put("rx", drx);
            o.put("tx", dtx);
            o.put("uptime_s", SystemClock.elapsedRealtime() / 1000);
            o.put("state", Status.running ? "running" : "idle");
            o.put("bitrate_kbps", Status.bitrateKbps);
            o.put("ver", BuildConfig.VERSION_NAME);
            o.put("ver_code", BuildConfig.VERSION_CODE);
            o.put("reconnect", Status.reconnect);
            o.put("adaptive", Status.adaptive);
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
            if (!rtmp.isEmpty()) {
                String did = deviceId(c);
                n.url = rtmp.replace("{device_id}", did).replace("{name}", did);
            }
            int w = cfg.optInt("width", 0), h = cfg.optInt("height", 0);
            if (w > 0 && h > 0) {
                n.res = Math.min(w, h) >= 1080 ? 1080 : 720;
                // 用户选了「跟随屏幕」时保留 FOLLOW，不被服务端宽高推断覆盖
                if (n.orient != Prefs.ORIENT_FOLLOW) {
                    n.orient = h > w ? Prefs.ORIENT_PORTRAIT : Prefs.ORIENT_LANDSCAPE;
                }
            }
            int fps = cfg.optInt("fps", 0);
            if (fps > 0) n.fps = fps;
            int br = cfg.optInt("bitrate_kbps", 0);
            if (br > 0) n.bitrate = br;
            if (cfg.has("auto_start")) n.autoStart = cfg.optBoolean("auto_start", n.autoStart);
            int gop = cfg.optInt("gop", 0);
            if (gop > 0) Status.gop = Math.max(1, Math.min(60, gop));
            if (cfg.has("reconnect")) Status.reconnect = cfg.optBoolean("reconnect", true);

            int rs = cfg.optInt("report_sec", 0);
            if (rs > 0) Prefs.setFleetSec(c, rs);
            if (cfg.has("cpu_limit")) Prefs.setFleetInt(c, Prefs.K_FLEET_CPU, cfg.optInt("cpu_limit", 70));
            if (cfg.has("temp_limit")) Prefs.setFleetInt(c, Prefs.K_FLEET_TEMP, cfg.optInt("temp_limit", 45));
            if (cfg.has("battery_stop")) Prefs.setFleetInt(c, Prefs.K_FLEET_BAT, cfg.optInt("battery_stop", 20));

            boolean changed = !n.url.equals(t.url) || n.res != t.res || n.fps != t.fps
                    || n.bitrate != t.bitrate || n.orient != t.orient || n.autoStart != t.autoStart;
            if (changed) {
                Prefs.upsert(c, n);
                if (Status.running && n.source == Prefs.SRC_SCREEN) {
                    boolean canHotStart = StreamService.INSTANCE != null
                            && Status.projData != null && Consent.reusable();
                    if (canHotStart) {
                        StreamService.INSTANCE.beginStream(Status.projRc, Status.projData, n.url,
                                n.res, n.bitrate, n.fps, audioStr(n.audio), n.orient);
                    } else {
                        // Android 14+ 起流后录屏 token 已被系统回收/清空，无法热重启；
                        // 配置已落盘，但不能假装已生效，给出明确提示等用户重新授权起流。
                        Status.lastError = "配置已保存，需重新开始推流授权后生效";
                    }
                }
            }

            int bat = battery(c)[0];
            int stop = Prefs.fleetBatStop(c);
            if (stop > 0 && bat > 0 && bat <= stop && Status.running) {
                // 上报线程是后台线程：直接走进程内实例停流；实例不在才用显式 ACTION_STOP
                StreamService svc = StreamService.INSTANCE;
                if (svc != null) {
                    svc.stopStream();
                } else {
                    try {
                        Intent i = new Intent(c, StreamService.class);
                        i.setAction(StreamService.ACTION_STOP);
                        if (Build.VERSION.SDK_INT >= 26) c.startForegroundService(i); else c.startService(i);
                    } catch (Throwable ignored) { }
                }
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
