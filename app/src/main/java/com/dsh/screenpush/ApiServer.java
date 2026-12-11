package com.dsh.screenpush;

import android.content.Context;
import android.content.Intent;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.BufferedInputStream;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.Inet4Address;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.NetworkInterface;
import java.net.ServerSocket;
import java.net.Socket;
import java.net.URLDecoder;
import java.nio.charset.StandardCharsets;
import java.util.Collections;
import java.util.HashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/**
 * 内置 HTTP 接口：无鉴权、局域网可直连，支持远程 start / stop。
 * 纯 socket 实现，不引入第三方依赖；进程存活期间常驻。
 */
public class ApiServer {
    public static final int PORT = 8866;
    public static final String VERSION = "1";

    private static ServerSocket server;
    private static Thread thread;
    private static Context app;
    private static volatile String lastError = "";
    private static final ExecutorService pool = Executors.newFixedThreadPool(8);

    public static synchronized boolean start(Context c) {
        if (server != null && !server.isClosed()) return true;
        app = c.getApplicationContext();
        try {
            server = new ServerSocket();
            server.setReuseAddress(true);
            server.bind(new InetSocketAddress(PORT), 16);
        } catch (IOException e) {
            server = null;
            lastError = e.getClass().getSimpleName() + ": " + e.getMessage();
            return false;
        }
        lastError = "";
        thread = new Thread(ApiServer::loop, "dsh-api");
        thread.setDaemon(true);
        thread.start();
        return true;
    }

    public static boolean isRunning() {
        return server != null && !server.isClosed() && thread != null && thread.isAlive();
    }

    public static String statusLine() {
        return isRunning() ? ("监听 :" + PORT + "  无鉴权") : ("未启动 " + lastError);
    }

    private static void loop() {
        while (true) {
            try {
                Socket s = server.accept();
                pool.execute(() -> handle(s));
            } catch (IOException e) {
                if (server == null || server.isClosed()) return;
                sleep(200);
            }
        }
    }

    // ---------- 请求处理 ----------

    private static void handle(Socket s) {
        try {
            s.setSoTimeout(8000);
            InputStream in = new BufferedInputStream(s.getInputStream());
            String reqLine = readLine(in);
            if (reqLine == null || reqLine.isEmpty()) { s.close(); return; }
            String[] parts = reqLine.split(" ");
            String method = parts.length > 0 ? parts[0].toUpperCase(Locale.ROOT) : "GET";
            String path = parts.length > 1 ? parts[1] : "/";

            Map<String, String> headers = new HashMap<>();
            String line;
            while ((line = readLine(in)) != null && !line.isEmpty()) {
                int i = line.indexOf(':');
                if (i > 0) headers.put(line.substring(0, i).trim().toLowerCase(Locale.ROOT),
                        line.substring(i + 1).trim());
            }
            int len = 0;
            try { len = Integer.parseInt(headers.getOrDefault("content-length", "0")); } catch (Exception ignored) { }
            byte[] buf = new byte[Math.max(0, Math.min(len, 65536))];
            int got = 0;
            while (got < buf.length) {
                int r = in.read(buf, got, buf.length - got);
                if (r < 0) break;
                got += r;
            }
            String bodyText = new String(buf, 0, got, StandardCharsets.UTF_8);

            String pathOnly = path;
            String query = "";
            int q = path.indexOf('?');
            if (q >= 0) { pathOnly = path.substring(0, q); query = path.substring(q + 1); }
            Map<String, String> qs = parseQuery(query);

            if ("OPTIONS".equals(method)) { respond(s, 204, "application/json", new byte[0]); return; }

            if (pathOnly.equals("/") || pathOnly.equals("/index.html")) {
                String base = "http://" + localIp() + ":" + PORT;
                String html = "<!doctype html><meta charset='utf-8'><title>屏幕推流器 接口</title>"
                        + "<body style='font:15px/1.7 system-ui;background:#12141a;color:#e6e8ee;padding:32px'>"
                        + "<h2 style='color:#3DDC97;margin:0 0 8px'>屏幕推流器 · 内置接口</h2>"
                        + "<p style='color:#9aa3b2'>无鉴权，局域网可直接调用。API " + VERSION + " · 端口 " + PORT + "</p><ul>"
                        + "<li><a style='color:#7fd7ff' href='/doc'>/doc</a> 接口文档</li>"
                        + "<li><a style='color:#7fd7ff' href='/openapi.json'>/openapi.json</a> OpenAPI 3.0</li>"
                        + "<li><a style='color:#7fd7ff' href='/api/v1/status'>/api/v1/status</a> 当前状态</li>"
                        + "</ul><pre style='color:#7c8698'>BASE " + base + "</pre></body>";
                respond(s, 200, "text/html; charset=utf-8", html.getBytes(StandardCharsets.UTF_8));
                return;
            }
            if (pathOnly.equals("/doc")) {
                String md = readAsset("api.md");
                String html = DocRender.toHtml("屏幕推流器 · 接口文档", md,
                        "http://" + localIp() + ":" + PORT);
                respond(s, 200, "text/html; charset=utf-8", html.getBytes(StandardCharsets.UTF_8));
                return;
            }
            if (pathOnly.equals("/openapi.json")) {
                respond(s, 200, "application/json; charset=utf-8",
                        readAsset("openapi.json").getBytes(StandardCharsets.UTF_8));
                return;
            }
            if (pathOnly.equals("/favicon.ico")) { respond(s, 204, "text/plain", new byte[0]); return; }

            if (!pathOnly.startsWith("/api/v1")) {
                json(s, 404, err("not_found", "未知路径，见 /doc"));
                return;
            }

            switch (pathOnly.substring("/api/v1".length())) {
                case "/status":
                    if (!"GET".equals(method)) { json(s, 405, err("method_not_allowed", "用 GET")); return; }
                    json(s, 200, statusJson());
                    return;
                case "/version":
                    json(s, 200, versionJson());
                    return;
                case "/start":
                    if (!"POST".equals(method)) { json(s, 405, err("method_not_allowed", "用 POST")); return; }
                    JSONObject r = startJson(bodyText);
                    String ec = r.optString("error", "");
                    int code = r.optBoolean("ok") ? 200
                            : (("need_projection_consent".equals(ec) || "need_foreground".equals(ec)) ? 409 : 400);
                    json(s, code, r);
                    return;
                case "/stop":
                    if (!"POST".equals(method)) { json(s, 405, err("method_not_allowed", "用 POST")); return; }
                    json(s, 200, stopJson());
                    return;
                case "/fleet":
                    if ("GET".equals(method)) { json(s, 200, fleetJson()); return; }
                    if ("PUT".equals(method) || "POST".equals(method)) {
                        json(s, 200, setFleetJson(bodyText));
                        FleetReporter.kick(app);
                        return;
                    }
                    json(s, 405, err("method_not_allowed", "用 GET/PUT"));
                    return;
                case "/config":
                    if ("GET".equals(method)) { json(s, 200, configJson()); return; }
                    if ("PUT".equals(method) || "POST".equals(method)) { json(s, 200, saveConfigJson(bodyText)); return; }
                    json(s, 405, err("method_not_allowed", "用 GET/PUT"));
                    return;
                case "/targets":
                    if ("GET".equals(method)) { json(s, 200, targetsJson()); return; }
                    if ("POST".equals(method)) { json(s, 200, upsertJson(bodyText)); return; }
                    if ("DELETE".equals(method)) { json(s, 200, deleteJson(qs.get("id"))); return; }
                    json(s, 405, err("method_not_allowed", "用 GET/POST/DELETE"));
                    return;
                default:
                    json(s, 404, err("not_found", "未知接口 " + pathOnly));
            }
        } catch (Throwable t) {
            try { json(s, 500, err("server_error", t.getClass().getSimpleName() + ": " + t.getMessage())); } catch (Throwable ignored) { }
        } finally {
            try { s.close(); } catch (Throwable ignored) { }
        }
    }

    // ---------- 业务 ----------

    private static JSONObject fleetJson() throws Exception {
        JSONObject o = new JSONObject();
        o.put("ok", true);
        o.put("state", FleetReporter.state);
        o.put("lastReportMs", FleetReporter.lastMs);
        o.put("lastReportAgoSec", FleetReporter.lastMs <= 0 ? -1
                : (System.currentTimeMillis() - FleetReporter.lastMs) / 1000);
        o.put("lastError", FleetReporter.lastErr);
        o.put("deviceId", FleetReporter.deviceId(app));
        o.put("url", Prefs.fleetUrl(app));
        o.put("reportSec", Prefs.fleetSec(app));
        o.put("region", Prefs.fleetRegion(app));
        o.put("hasToken", !Prefs.fleetToken(app).isEmpty());
        o.put("config", FleetReporter.lastCfg);
        o.put("cpuErr", FleetReporter.cpuErr);
        o.put("lastMetrics", FleetReporter.lastRaw);
        return o;
    }

    /** 配集群地址/密钥/区域；resetToken=true 时重新注册 */
    private static JSONObject setFleetJson(String bodyText) throws Exception {
        JSONObject b = (bodyText == null || bodyText.trim().isEmpty()) ? new JSONObject() : new JSONObject(bodyText);
        if (b.has("url")) Prefs.setFleetUrl(app, b.optString("url", ""));
        if (b.has("key")) Prefs.setFleetKey(app, b.optString("key", ""));
        if (b.has("region")) Prefs.setFleetRegion(app, b.optString("region", ""));
        if (b.has("reportSec")) Prefs.setFleetSec(app, b.optInt("reportSec", 600));
        if (b.optBoolean("resetToken", false)) Prefs.setFleetToken(app, "");
        JSONObject o = fleetJson();
        o.put("saved", true);
        return o;
    }

    private static JSONObject statusJson() throws Exception {
        JSONObject o = new JSONObject();
        o.put("ok", true);
        o.put("state", Status.state);
        o.put("running", Status.running);
        o.put("url", Status.target);
        o.put("size", Status.size);
        o.put("bitrateKbps", Status.bitrateKbps);
        o.put("uptimeSec", Status.startMs > 0 ? (System.currentTimeMillis() - Status.startMs) / 1000 : 0);
        o.put("retry", Status.retry);
        o.put("lastError", Status.lastError);
        o.put("audio", Status.audioText);
        int src = Prefs.current(app).source;
        o.put("source", src == Prefs.SRC_BACK ? "back" : src == Prefs.SRC_FRONT ? "front" : "screen");
        o.put("serial", Status.serial == null || Status.serial.isEmpty() ? Dev.serial(app) : Status.serial);
        o.put("serialProbe", Dev.probe(app));
        o.put("model", Dev.model());
        o.put("consentCached", Status.projData != null);
        o.put("consentReusable", Consent.reusable());
        o.put("serviceAlive", StreamService.INSTANCE != null);
        o.put("version", BuildConfig.VERSION_NAME);
        o.put("versionCode", BuildConfig.VERSION_CODE);
        o.put("port", PORT);
        return o;
    }

    private static JSONObject versionJson() throws Exception {
        JSONObject o = new JSONObject();
        o.put("ok", true);
        o.put("app", "屏幕推流器");
        o.put("package", app.getPackageName());
        o.put("version", BuildConfig.VERSION_NAME);
        o.put("versionCode", BuildConfig.VERSION_CODE);
        o.put("apiVersion", VERSION);
        o.put("port", PORT);
        o.put("auth", "none");
        return o;
    }

    private static JSONObject startJson(String bodyText) throws Exception {
        JSONObject body = (bodyText == null || bodyText.trim().isEmpty()) ? new JSONObject() : new JSONObject(bodyText);

        Prefs.Target t;
        String tid = body.optString("target", "");
        if (!tid.isEmpty()) {
            Prefs.Target hit = null;
            for (Prefs.Target x : Prefs.targets(app)) if (x.id.equals(tid)) { hit = x; break; }
            if (hit == null) return err("target_not_found", "没有 id=" + tid + " 的目标");
            t = hit.copy();
            Prefs.setCurrentId(app, t.id);
        } else {
            t = Prefs.current(app).copy();
        }

        if (body.has("url")) t.url = body.getString("url");
        if (body.has("res")) t.res = body.getInt("res");
        if (body.has("fps")) t.fps = body.getInt("fps");
        if (body.has("bitrate")) t.bitrate = body.getInt("bitrate");
        if (body.has("orient")) t.orient = parseOrient(body.get("orient"));
        if (body.has("audio")) t.audio = parseAudio(body.get("audio"));
        if (body.has("source")) t.source = Prefs.parseSource(body.get("source"));
        if (t.url == null || t.url.isEmpty()) return err("no_url", "缺少推流地址");

        if (t.isCamera()) {
            // 摄像头推流要预览与编码共用一路相机，必须由界面驱动
            JSONObject e = err("need_foreground",
                    "摄像头源需要在手机上打开 App、选好「后置/前置」后点开始推流");
            e.put("hint", "屏幕源可以完全远程 start；摄像头源受相机独占限制，只能前台操作");
            e.put("source", t.sourceText());
            Status.source = t.source;
            return e;
        }

        if (Status.projData == null) {
            // Android 14 起录屏授权结果是一次性的：每次推流会话都必须重新征得用户同意，
            // 不能提前缓存复用，因此屏幕源无法完全远程启动（摄像头源不受此限制）。
            // Android 13 及以下缓存可复用；走到这里说明进程里没有缓存（没授权过，或进程重启过）。
            JSONObject e = err("need_projection_consent",
                    "屏幕源需要在手机上确认一次系统录屏授权：请打开 App 点一次「开始推流」");
            e.put("hint", Consent.reusable()
                    ? "Android 13 及以下：授权一次后，进程存活期间可远程反复 start/stop"
                    : "Android 14+ 系统限制：每次推流会话都要重新授权，无法远程冷启动；摄像头源不需要录屏授权");
            e.put("requiresUserConsent", true);
            e.put("consentReusable", Consent.reusable());
            return e;
        }

        if (body.optBoolean("save", false)) Prefs.upsert(app, t);

        String audioParam = t.audio == Prefs.AUDIO_MIC ? "mic"
                : (t.audio == Prefs.AUDIO_NONE ? "none" : "internal");

        StreamService svc = StreamService.INSTANCE;
        if (svc != null) {
            svc.beginStream(Status.projRc, Status.projData, t.url, t.res, t.bitrate, t.fps, audioParam, t.orient);
        } else {
            Intent i = new Intent(app, StreamService.class);
            i.setAction(StreamService.ACTION_START);
            i.putExtra(StreamService.EXTRA_URL, t.url);
            i.putExtra(StreamService.EXTRA_RES, t.res);
            i.putExtra(StreamService.EXTRA_BITRATE, t.bitrate);
            i.putExtra(StreamService.EXTRA_FPS, t.fps);
            i.putExtra(StreamService.EXTRA_AUDIO, audioParam);
            i.putExtra(StreamService.EXTRA_ORIENT, t.orient);
            i.putExtra(StreamService.EXTRA_RC, Status.projRc);
            i.putExtra(StreamService.EXTRA_DATA, Status.projData);
            app.startForegroundService(i);
        }

        // Android 14+ 的 token 一次性，已交给服务，立刻清掉避免下次误用失效 token；
        // Android 13 及以下保留缓存，供后续远程 start 复用（免再弹框）。
        if (!Consent.reusable()) {
            Status.projData = null;
            Status.projRc = 0;
        }

        JSONObject o = new JSONObject();
        o.put("ok", true);
        o.put("accepted", true);
        o.put("state", "已受理，正在起流");
        o.put("target", t.toJson());
        return o;
    }

    private static JSONObject stopJson() throws Exception {
        StreamService svc = StreamService.INSTANCE;
        if (svc != null) {
            svc.stopStream();
        } else {
            Intent i = new Intent(app, StreamService.class);
            i.setAction(StreamService.ACTION_STOP);
            app.startForegroundService(i);
        }
        JSONObject o = new JSONObject();
        o.put("ok", true);
        o.put("accepted", true);
        o.put("state", "已受理，正在停止");
        return o;
    }

    private static JSONObject configJson() throws Exception {
        JSONObject o = new JSONObject();
        o.put("ok", true);
        o.put("current", Prefs.current(app).toJson());
        return o;
    }

    private static JSONObject saveConfigJson(String bodyText) throws Exception {
        if (bodyText == null || bodyText.trim().isEmpty()) return err("empty_body", "请求体为空");
        JSONObject b = new JSONObject(bodyText);
        Prefs.Target t = Prefs.current(app).copy();
        if (b.has("name")) t.name = b.getString("name");
        if (b.has("url")) t.url = b.getString("url");
        if (b.has("res")) t.res = b.getInt("res");
        if (b.has("fps")) t.fps = b.getInt("fps");
        if (b.has("bitrate")) t.bitrate = b.getInt("bitrate");
        if (b.has("orient")) t.orient = parseOrient(b.get("orient"));
        if (b.has("audio")) t.audio = parseAudio(b.get("audio"));
        if (b.has("source")) t.source = Prefs.parseSource(b.get("source"));
        if (b.has("autoStart")) t.autoStart = b.getBoolean("autoStart");
        if (b.has("serial")) Prefs.setSerial(app, b.optString("serial", ""));
        Prefs.upsert(app, t);
        JSONObject o = new JSONObject();
        o.put("ok", true);
        o.put("current", t.toJson());
        return o;
    }

    private static JSONObject targetsJson() throws Exception {
        JSONArray arr = new JSONArray();
        for (Prefs.Target t : Prefs.targets(app)) arr.put(t.toJson());
        JSONObject o = new JSONObject();
        o.put("ok", true);
        o.put("currentId", Prefs.currentId(app));
        o.put("items", arr);
        return o;
    }

    private static JSONObject upsertJson(String bodyText) throws Exception {
        if (bodyText == null || bodyText.trim().isEmpty()) return err("empty_body", "请求体为空");
        JSONObject b = new JSONObject(bodyText);
        String id = b.optString("id", "");
        Prefs.Target t = new Prefs.Target();
        if (!id.isEmpty()) t.id = id;

        Prefs.Target old = null;
        if (!id.isEmpty()) {
            for (Prefs.Target x : Prefs.targets(app)) if (x.id.equals(id)) { old = x; break; }
        }
        t.name = b.has("name") ? b.getString("name") : (old != null ? old.name : "新目标");
        t.url = b.has("url") ? b.getString("url") : (old != null ? old.url : "");
        t.res = b.has("res") ? b.getInt("res") : (old != null ? old.res : 1080);
        t.fps = b.has("fps") ? b.getInt("fps") : (old != null ? old.fps : 30);
        t.bitrate = b.has("bitrate") ? b.getInt("bitrate") : (old != null ? old.bitrate : 8000);
        t.orient = b.has("orient") ? parseOrient(b.get("orient")) : (old != null ? old.orient : Prefs.ORIENT_PORTRAIT);
        t.audio = b.has("audio") ? parseAudio(b.get("audio")) : (old != null ? old.audio : Prefs.AUDIO_INTERNAL);
        t.source = b.has("source") ? Prefs.parseSource(b.get("source")) : (old != null ? old.source : Prefs.SRC_SCREEN);
        t.autoStart = b.has("autoStart") ? b.getBoolean("autoStart") : (old != null && old.autoStart);
        t.adaptive = b.has("adaptive") ? b.getBoolean("adaptive") : (old != null && old.adaptive);
        if (t.url == null || t.url.isEmpty()) return err("no_url", "缺少 url");

        Prefs.upsert(app, t);
        JSONObject o = new JSONObject();
        o.put("ok", true);
        o.put("target", t.toJson());
        return o;
    }

    private static JSONObject deleteJson(String id) throws Exception {
        if (id == null || id.isEmpty()) return err("no_id", "缺少 ?id=");
        Prefs.remove(app, URLDecoder.decode(id, "UTF-8"));
        JSONObject o = new JSONObject();
        o.put("ok", true);
        return o;
    }

    // ---------- 工具 ----------

    private static int parseOrient(Object v) {
        if (v instanceof Number) return ((Number) v).intValue();
        String s = String.valueOf(v).toLowerCase(Locale.ROOT);
        if (s.startsWith("land")) return Prefs.ORIENT_LANDSCAPE;
        if (s.startsWith("follow") || s.startsWith("auto")) return Prefs.ORIENT_FOLLOW;
        return Prefs.ORIENT_PORTRAIT;
    }

    private static int parseAudio(Object v) {
        if (v instanceof Number) return ((Number) v).intValue();
        String s = String.valueOf(v).toLowerCase(Locale.ROOT);
        if (s.startsWith("mic")) return Prefs.AUDIO_MIC;
        if (s.startsWith("none") || s.startsWith("off") || s.startsWith("mute")) return Prefs.AUDIO_NONE;
        return Prefs.AUDIO_INTERNAL;
    }

    private static String readAsset(String name) {
        try (InputStream is = app.getAssets().open(name)) {
            ByteArrayOutputStream bo = new ByteArrayOutputStream();
            byte[] b = new byte[8192];
            int n;
            while ((n = is.read(b)) > 0) bo.write(b, 0, n);
            return new String(bo.toByteArray(), StandardCharsets.UTF_8);
        } catch (Throwable t) {
            return "# 文档缺失\n\nassets/" + name + " 读取失败：" + t;
        }
    }

    private static Map<String, String> parseQuery(String q) {
        Map<String, String> m = new HashMap<>();
        if (q == null || q.isEmpty()) return m;
        for (String kv : q.split("&")) {
            int i = kv.indexOf('=');
            try {
                if (i > 0) m.put(URLDecoder.decode(kv.substring(0, i), "UTF-8"),
                        URLDecoder.decode(kv.substring(i + 1), "UTF-8"));
                else if (!kv.isEmpty()) m.put(URLDecoder.decode(kv, "UTF-8"), "");
            } catch (Exception ignored) { }
        }
        return m;
    }

    private static String readLine(InputStream in) throws IOException {
        ByteArrayOutputStream bo = new ByteArrayOutputStream();
        int c = -1;
        while ((c = in.read()) != -1) {
            if (c == '\n') break;
            if (c != '\r') bo.write(c);
            if (bo.size() > 16384) break;
        }
        if (c == -1 && bo.size() == 0) return null;
        return new String(bo.toByteArray(), StandardCharsets.UTF_8);
    }

    private static JSONObject err(String code, String msg) {
        JSONObject o = new JSONObject();
        try {
            o.put("ok", false);
            o.put("error", code);
            o.put("message", msg);
        } catch (Exception ignored) { }
        return o;
    }

    private static void json(Socket s, int code, JSONObject o) {
        respond(s, code, "application/json; charset=utf-8", o.toString().getBytes(StandardCharsets.UTF_8));
    }

    private static void respond(Socket s, int code, String type, byte[] body) {
        try {
            OutputStream out = s.getOutputStream();
            String head = "HTTP/1.1 " + code + " " + reason(code) + "\r\n"
                    + "Content-Type: " + type + "\r\n"
                    + "Content-Length: " + body.length + "\r\n"
                    + "Access-Control-Allow-Origin: *\r\n"
                    + "Access-Control-Allow-Methods: GET,POST,PUT,DELETE,OPTIONS\r\n"
                    + "Access-Control-Allow-Headers: Content-Type\r\n"
                    + "Connection: close\r\n\r\n";
            out.write(head.getBytes(StandardCharsets.UTF_8));
            out.write(body);
            out.flush();
        } catch (Throwable ignored) { }
    }

    private static String reason(int code) {
        switch (code) {
            case 200: return "OK";
            case 204: return "No Content";
            case 400: return "Bad Request";
            case 404: return "Not Found";
            case 405: return "Method Not Allowed";
            case 409: return "Conflict";
            case 500: return "Internal Server Error";
            default: return "OK";
        }
    }

    private static void sleep(long ms) {
        try { Thread.sleep(ms); } catch (InterruptedException ignored) { }
    }

    /** 局域网 IPv4，用于文档展示 */
    public static String localIp() {
        try {
            for (NetworkInterface ni : Collections.list(NetworkInterface.getNetworkInterfaces())) {
                if (!ni.isUp() || ni.isLoopback()) continue;
                String name = ni.getName() == null ? "" : ni.getName();
                if (name.startsWith("rmnet") || name.startsWith("dummy") || name.startsWith("tun")) continue;
                for (InetAddress a : Collections.list(ni.getInetAddresses())) {
                    if (a instanceof Inet4Address && !a.isLoopbackAddress()) {
                        String ip = a.getHostAddress();
                        if (ip != null && !ip.startsWith("169.254")) return ip;
                    }
                }
            }
        } catch (Throwable ignored) { }
        return "127.0.0.1";
    }

    /** 供状态接口复用 */
    static List<Prefs.Target> allTargets() { return Prefs.targets(app); }
}
