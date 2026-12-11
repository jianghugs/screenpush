#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""手机集群看板 · 登录与权限服务（仅标准库）"""
import base64, hashlib, hmac, html, json, os, re, secrets, sqlite3, sys, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse, quote

ROOT = os.path.dirname(os.path.abspath(__file__))
TPL = os.path.join(ROOT, "templates")
DATA = os.environ.get("DATA_DIR", "/data")
DB = os.path.join(DATA, "fleet.db")
PORT = int(os.environ.get("PORT", "8093"))
COOKIE = "__Host-fleet"
LOCK_FAILS = 5
LOCK_WINDOW = 300
LOCK_SECS = 900
TTL_REMEMBER = 7 * 86400
TTL_NORMAL = 12 * 3600
ROLES = {"admin": "管理员", "operator": "运维", "viewer": "只读"}
PERM = {
    "admin": {"view", "dispatch", "approve", "users", "audit", "token"},
    "operator": {"view", "dispatch", "approve", "audit"},
    "viewer": {"view"},
}

# ---------- 工具 ----------
def now():
    return int(time.time())

def q(sql, args=(), one=False):
    con = sqlite3.connect(DB, timeout=15)
    con.row_factory = sqlite3.Row
    try:
        cur = con.execute(sql, args)
        rows = cur.fetchall()
        con.commit()
        return (rows[0] if rows else None) if one else rows
    finally:
        con.close()

def scrypt_hash(pw: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(pw.encode(), salt=salt, n=2 ** 15, r=8, p=1, dklen=32, maxmem=256 * 1024 * 1024)
    return "scrypt$32768$8$1$%s$%s" % (base64.b64encode(salt).decode(), base64.b64encode(dk).decode())

def scrypt_verify(pw: str, stored: str) -> bool:
    try:
        algo, n, r, p, salt_b64, hash_b64 = stored.split("$")
        if algo != "scrypt":
            return False
        dk = hashlib.scrypt(pw.encode(), salt=base64.b64decode(salt_b64), n=int(n), r=int(r), p=int(p), dklen=32, maxmem=256 * 1024 * 1024)
        return hmac.compare_digest(dk, base64.b64decode(hash_b64))
    except Exception:
        return False

def sid_hash(sid: str) -> str:
    return hashlib.sha256(sid.encode()).hexdigest()

def strong_pw(n=14):
    alpha = "abcdefghijkmnopqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    return "".join(secrets.choice(alpha) for _ in range(n))

def init_db():
    os.makedirs(DATA, exist_ok=True)
    con = sqlite3.connect(DB, timeout=15)
    con.executescript("""
    PRAGMA journal_mode=WAL;
    CREATE TABLE IF NOT EXISTS users(
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      username TEXT UNIQUE NOT NULL,
      pass_hash TEXT NOT NULL,
      role TEXT NOT NULL DEFAULT 'viewer',
      active INTEGER NOT NULL DEFAULT 1,
      must_change INTEGER NOT NULL DEFAULT 0,
      created_at INTEGER NOT NULL,
      last_login_at INTEGER
    );
    CREATE TABLE IF NOT EXISTS sessions(
      sid_hash TEXT PRIMARY KEY,
      uid INTEGER NOT NULL,
      ip TEXT, ua TEXT,
      created_at INTEGER NOT NULL,
      last_seen INTEGER NOT NULL,
      expires_at INTEGER NOT NULL,
      csrf TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS attempts(
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      ts INTEGER NOT NULL, ip TEXT, username TEXT, ok INTEGER NOT NULL
    );
    CREATE TABLE IF NOT EXISTS audit(
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      ts INTEGER NOT NULL, actor TEXT, action TEXT, target TEXT,
      detail TEXT, result TEXT, ip TEXT
    );
    CREATE TABLE IF NOT EXISTS devices(
      device_id TEXT PRIMARY KEY,
      model TEXT, region TEXT, android TEXT,
      cpu INTEGER, mem INTEGER, disk INTEGER, temp INTEGER, battery INTEGER,
      rx INTEGER, tx INTEGER, uptime_s INTEGER, state TEXT,
      token_hash TEXT, last_seen INTEGER, created_at INTEGER
    );
    CREATE INDEX IF NOT EXISTS idx_audit_ts ON audit(ts DESC);
    CREATE INDEX IF NOT EXISTS idx_attempts_ts ON attempts(ts DESC);
    """)
    con.commit()
    # ---- P2：设备上报 / 下发 ----
    for ddl in (
        "ALTER TABLE devices ADD COLUMN approved INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE devices ADD COLUMN cfg_version INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE devices ADD COLUMN last_ip TEXT",
        "ALTER TABLE devices ADD COLUMN group_id INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE devices ADD COLUMN name TEXT NOT NULL DEFAULT ''",
    ):
        try:
            con.execute(ddl)
        except sqlite3.OperationalError:
            pass
    con.executescript("""
    CREATE TABLE IF NOT EXISTS settings(k TEXT PRIMARY KEY, v TEXT);
    CREATE TABLE IF NOT EXISTS device_cfg(device_id TEXT PRIMARY KEY, json TEXT, version INTEGER NOT NULL DEFAULT 1, updated_at INTEGER);
    CREATE TABLE IF NOT EXISTS groups(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT UNIQUE NOT NULL, note TEXT DEFAULT '', template_id INTEGER NOT NULL DEFAULT 0, sort INTEGER NOT NULL DEFAULT 0, created_at INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS templates(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT UNIQUE NOT NULL, json TEXT NOT NULL, updated_at INTEGER NOT NULL);
    """)
    con.commit()
    if not con.execute("SELECT 1 FROM settings WHERE k='register_key'").fetchone():
        con.execute("INSERT INTO settings(k,v) VALUES(?,?)", ("register_key", "sk-reg-" + secrets.token_hex(8)))
    if not con.execute("SELECT 1 FROM settings WHERE k='dl_key'").fetchone():
        con.execute("INSERT INTO settings(k,v) VALUES(?,?)", ("dl_key", secrets.token_hex(3)))
        con.commit()
    if not con.execute("SELECT 1 FROM settings WHERE k='device_base'").fetchone():
        con.execute("INSERT INTO settings(k,v) VALUES(?,?)", ("device_base", ""))
        con.commit()
    row = con.execute("SELECT COUNT(*) c FROM users").fetchone()
    if row[0] == 0:
        pw = os.environ.get("ADMIN_PASSWORD") or strong_pw()
        user = os.environ.get("ADMIN_USER", "admin")
        con.execute("INSERT INTO users(username,pass_hash,role,active,must_change,created_at) VALUES(?,?,?,?,?,?)",
                    (user, scrypt_hash(pw), "admin", 1, 1, now()))
        con.commit()
        path = os.path.join(DATA, "bootstrap-admin.txt")
        with open(path, "w") as f:
            f.write("初始管理员：%s\n初始密码：%s\n（首次登录后请立即修改，本文件可删除）\n" % (user, pw))
        os.chmod(path, 0o600)
        print("[bootstrap] admin=%s password=%s (also in %s)" % (user, pw, path), flush=True)
    con.close()

def audit(actor, action, target="", detail="", result="成功", ip=""):
    q("INSERT INTO audit(ts,actor,action,target,detail,result,ip) VALUES(?,?,?,?,?,?,?)",
      (now(), actor, action, target, detail, result, ip))

def days_ago_ts(d):
    return now() - d * 86400

# ---------- 模板 ----------
_cache = {}
def tpl(name, repl):
    if name not in _cache:
        with open(os.path.join(TPL, name), encoding="utf-8") as f:
            _cache[name] = f.read()
    out = _cache[name]
    for k, v in repl.items():
        out = out.replace("{{%s}}" % k, v)
    return out

def page_login(msg="", locked="", username=""):
    return tpl("login.html", {"ERROR": ('<div class="err"><span>⚠</span><span>%s</span></div>' % html.escape(msg)) if msg else "",
                              "LOCKED": locked, "USERNAME": html.escape(username)})

USERMENU = ('<div class="umenu"><span class="un"><b>%s</b></span><span>%s</span>'
            '<a href="/me">改密</a>%s<a class="out" href="/logout">登出</a></div>')

def nav_for(role):
    items = ['<a class="tab" href="/">负载总览</a>', '<a class="tab" href="/devices">设备</a>', '<a class="tab" href="/groups">分组</a>', '<a class="tab" href="/templates">模板</a>']
    if "dispatch" in PERM.get(role, set()):
        items.append('<a class="tab" href="/dispatch">下发</a>')
    items.append('<a class="tab" href="/audit">操作日志</a>')
    if "users" in PERM.get(role, set()):
        items.append('<a class="tab" href="/users">用户与角色</a>')
    return items


# ---------- 请求处理 ----------
class H(BaseHTTPRequestHandler):
    server_version = "fleet"
    sys_version = ""
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        sys.stderr.write("%s - %s\n" % (client_ip(self), fmt % args))

    # ---- 基础 ----
    def _send(self, code, body, ctype="text/html; charset=utf-8", extra=None):
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Robots-Tag", "noindex, nofollow")
        self.send_header("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; script-src 'none'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
        for k, v in (extra or []):
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)


    def send_apk(self, u):
        fp = os.path.join(DATA, "dl", "push.apk")
        if not os.path.isfile(fp):
            return self._send(404, "push.apk 还没上传", "text/plain; charset=utf-8")
        k = (parse_qs(u.query).get("k") or [""])[0]
        need = self.setting("dl_key") or ""
        logged = self.current()
        if not logged and not (k and need and hmac.compare_digest(k, need)):
            body = ('<!doctype html><meta charset="utf-8"><title>需要下载码</title>'
                    '<body style="background:#080a0c;color:#e6edf3;font:14px/1.7 system-ui;padding:28px">'
                    '<h3>需要下载码</h3><p>请在链接末尾带上 <code>?k=下载码</code>，下载码见看板「设备」页。</p></body>')
            return self._send(403, body)
        size = os.path.getsize(fp)
        _ip = (self.headers.get("CF-Connecting-IP") or (self.headers.get("X-Forwarded-For") or "").split(",")[0].strip()
               or self.client_address[0])
        print("[fleet] apk download ip=%s via=%s" % (_ip, "login" if logged else "key"), flush=True)
        self.send_response(200)
        self.send_header("Content-Type", "application/vnd.android.package-archive")
        self.send_header("Content-Length", str(size))
        self.send_header("Content-Disposition", 'attachment; filename="push.apk"')
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        if self.command == "HEAD":
            return
        with open(fp, "rb") as f:
            while True:
                chunk = f.read(262144)
                if not chunk:
                    break
                self.wfile.write(chunk)

    def redirect(self, loc, extra=None):
        self.send_response(303)
        self.send_header("Location", loc)
        self.send_header("Content-Length", "0")
        for k, v in (extra or []):
            self.send_header(k, v)
        self.end_headers()

    # ---- 会话 ----
    def cookie_sid(self):
        raw = self.headers.get("Cookie") or ""
        for part in raw.split(";"):
            k, _, v = part.strip().partition("=")
            if k == COOKIE:
                return v
        return ""

    def session(self):
        sid = self.cookie_sid()
        if not sid:
            return None
        row = q("SELECT s.*, u.username, u.role, u.active, u.must_change FROM sessions s "
                "JOIN users u ON u.id=s.uid WHERE s.sid_hash=? AND s.expires_at>?",
                (sid_hash(sid), now()), one=True)
        if not row or not row["active"]:
            return None
        q("UPDATE sessions SET last_seen=? WHERE sid_hash=?", (now(), sid_hash(sid)))
        return row

    def current(self):
        s = self.session()
        if not s:
            return None
        return {"sid_hash": s["sid_hash"], "uid": s["uid"], "username": s["username"],
                "role": s["role"], "csrf": s["csrf"], "must_change": s["must_change"]}

    def require(self, perm="view"):
        u = self.current()
        if not u:
            self.redirect("/login")
            return None
        if perm not in PERM.get(u["role"], set()):
            self._send(403, tpl("deny.html", {"USER": html.escape(u["username"]), "ROLE": ROLES.get(u["role"], u["role"])}))
            return None
        if u["must_change"] and not (self.path.startswith("/me") or self.path.startswith("/logout")):
            self.redirect("/me")
            return None
        return u

    def check_csrf(self, u, form):
        tok = (form.get("csrf") or [""])[0]
        return bool(tok) and hmac.compare_digest(tok, u["csrf"])

    # ---- 路由 ----
    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        u = urlparse(self.path)
        p = u.path.rstrip("/") or "/"
        if p == "/healthz":
            return self._send(200, "ok", "text/plain; charset=utf-8")
        if p == "/login":
            if self.current():
                return self.redirect("/")
            return self._send(200, page_login())
        if p == "/api/v1/config":
            return self.api_config()
        if p == "/push.apk":
            return self.send_apk(u)
        if p == "/static/app.css":
            try:
                with open(os.path.join(TPL, "app.css"), encoding="utf-8") as f:
                    return self._send(200, f.read(), "text/css; charset=utf-8")
            except Exception:
                return self._send(404, "not found", "text/plain; charset=utf-8")
        if p == "/groups":
            return self.page_groups()
        if p == "/templates":
            return self.page_templates()
        if p == "/devices":
            return self.page_devices()
        if p == "/dispatch":
            return self.page_dispatch()
        if p == "/":
            return self.page_dashboard()
        if p == "/audit":
            return self.page_audit(u)
        if p == "/users":
            return self.page_users()
        if p == "/me":
            return self.page_me()
        if p == "/logout":
            sid = self.cookie_sid()
            if sid:
                row = self.session()
                if row:
                    audit(row["username"], "登出", ip=client_ip(self))
                q("DELETE FROM sessions WHERE sid_hash=?", (sid_hash(sid),))
            return self.redirect("/login", [("Set-Cookie", "%s=; Path=/; Max-Age=0; Secure; HttpOnly; SameSite=Lax" % COOKIE)])
        return self._send(404, "not found", "text/plain; charset=utf-8")

    def do_POST(self):
        p = urlparse(self.path).path.rstrip("/") or "/"
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(min(length, 262144)).decode("utf-8", "replace")
        form = parse_qs(raw, keep_blank_values=True)
        if p.startswith("/api/v1/"):
            return self.api_post(p, raw)
        if p in ("/devices/approve", "/devices/reject", "/devices/revoke", "/devices/group", "/devices/batch-approve"):
            usr = self.current()
            if not usr:
                return self.redirect("/login")
            if not self.check_csrf(usr, form):
                return self._send(400, "CSRF token invalid", "text/plain; charset=utf-8")
            return self.do_devices(p, form, usr)
        if p == "/login":
            return self.do_login(form)
        u = self.current()
        if not u:
            return self.redirect("/login")
        if not self.check_csrf(u, form):
            audit(u["username"], "CSRF 校验失败", detail=p, result="失败", ip=client_ip(self))
            return self._send(400, "CSRF token invalid", "text/plain; charset=utf-8")
        if p == "/logout":
            audit(u["username"], "登出", ip=client_ip(self))
            q("DELETE FROM sessions WHERE sid_hash=?", (u["sid_hash"],))
            return self.redirect("/login", [("Set-Cookie", "%s=; Path=/; Max-Age=0; Secure; HttpOnly; SameSite=Lax" % COOKIE)])
        if p.startswith("/users/"):
            return self.do_users(p, form, u)
        if p == "/dispatch":
            return self.do_dispatch(form, u)
        if p == "/dispatch/apply":
            return self.do_dispatch_apply(form, u)
        if p in ("/groups/save", "/groups/delete", "/groups/apply"):
            return self.do_groups(p, form, u)
        if p in ("/templates/save", "/templates/delete"):
            return self.do_templates(p, form, u)
        if p == "/register-key":
            return self.do_regkey(form, u)
        if p == "/me/password":
            return self.do_password(form, u)
        return self._send(404, "not found", "text/plain; charset=utf-8")

    # ---- 登录 ----
    def do_login(self, form):
        ip = client_ip(self)
        username = (form.get("username") or [""])[0].strip()
        password = (form.get("password") or [""])[0]
        remember = (form.get("remember") or [""])[0] == "1"
        fails = q("SELECT COUNT(*) c, MAX(ts) t FROM attempts WHERE ok=0 AND ts>? AND (ip=? OR username=?)",
                  (now() - LOCK_WINDOW, ip, username), one=True)
        if fails and fails["c"] >= LOCK_FAILS and fails["t"] and fails["t"] + LOCK_SECS > now():
            left = fails["t"] + LOCK_SECS - now()
            audit(username or "(空)", "登录", detail="账号/IP 已锁定", result="拒绝", ip=ip)
            return self._send(429, page_login("尝试次数过多，请稍后再试", locked="%d:%02d" % (left // 60, left % 60), username=username))
        row = q("SELECT * FROM users WHERE username=?", (username,), one=True)
        ok = bool(row) and row["active"] and scrypt_verify(password, row["pass_hash"])
        q("INSERT INTO attempts(ts,ip,username,ok) VALUES(?,?,?,?)", (now(), ip, username, 1 if ok else 0))
        if not ok:
            audit(username or "(空)", "登录", detail="密码错误或账号停用", result="失败", ip=ip)
            time.sleep(0.35)
            return self._send(401, page_login("账号或密码错误", username=username))
        sid = secrets.token_urlsafe(32)
        ttl = TTL_REMEMBER if remember else TTL_NORMAL
        csrf = secrets.token_urlsafe(24)
        q("INSERT INTO sessions(sid_hash,uid,ip,ua,created_at,last_seen,expires_at,csrf) VALUES(?,?,?,?,?,?,?,?)",
          (sid_hash(sid), row["id"], ip, (self.headers.get("User-Agent") or "")[:200], now(), now(), now() + ttl, csrf))
        q("UPDATE users SET last_login_at=? WHERE id=?", (now(), row["id"]))
        q("DELETE FROM attempts WHERE ts<?", (now() - 86400,))
        audit(row["username"], "登录", detail="角色 %s · %s" % (ROLES.get(row["role"], row["role"]), "记住 7 天" if remember else "会话 12 小时"),
              ip=ip)
        return self.redirect("/", [("Set-Cookie", "%s=%s; Path=/; Max-Age=%d; Secure; HttpOnly; SameSite=Lax" % (COOKIE, sid, ttl))])

    # ---- 页面 ----
    def umenu(self, u):
        links = ""
        return USERMENU % (html.escape(u["username"]), ROLES.get(u["role"], u["role"]), links)

    def page_dashboard(self):
        u = self.require("view")
        if not u:
            return
        devs = q("SELECT * FROM devices WHERE approved=1 ORDER BY last_seen DESC LIMIT 60")
        if devs:
            rows = []
            for r in devs:
                def pctbar(v):
                    if v is None:
                        return "—"
                    cls = "bad" if v >= 80 else ("warn" if v >= 60 else "")
                    return '<span class="bar %s"><i style="width:%s%%"></i></span>%s%%' % (cls, v, v)
                age = ("%d 分钟前" % ((now() - r["last_seen"]) // 60)) if r["last_seen"] else "—"
                live = bool(r["last_seen"]) and now() - r["last_seen"] < 1800
                rows.append('<tr><td class="nm">%s</td><td class="dim">%s</td><td class="num">%s</td><td class="num">%s</td>'
                            '<td class="num">%s</td><td class="num">%s</td><td class="num">%s</td><td class="num">%s</td>'
                            '<td class="num">%s</td><td class="num">%s</td><td><span class="pill %s">%s</span></td></tr>'
                            % (html.escape(r["device_id"]), html.escape(str(r["region"] or "")),
                               pctbar(r["cpu"]), pctbar(r["mem"]), pctbar(r["disk"]),
                               ("%s°C" % r["temp"]) if r["temp"] is not None else "—",
                               ("%s%%" % r["battery"]) if r["battery"] is not None else "—",
                               r["rx"] if r["rx"] is not None else "—",
                               r["tx"] if r["tx"] is not None else "—",
                               r["uptime_s"] if r["uptime_s"] is not None else "—",
                               "ok" if live else "off", "在线" if live else "离线"))
            devrows = "".join(rows)
            banner = ""
        else:
            devrows = "".join([
                '<tr><td class="nm">K40-示例</td><td class="dim">华东</td><td class="num">38%</td><td class="num">64%</td>'
                '<td class="num">71%</td><td class="num">39°C</td><td class="num">86%</td><td class="num">3.8M</td>'
                '<td class="num">120K</td><td class="num">12d 4h</td><td><span class="pill ok">在线</span></td></tr>',
                '<tr><td class="nm">N12-示例</td><td class="dim">华南</td><td class="num">72%</td><td class="num">83%</td>'
                '<td class="num">92%</td><td class="num">46°C</td><td class="num">41%</td><td class="num">—</td>'
                '<td class="num">—</td><td class="num">0d 0h</td><td><span class="pill bad">离线</span></td></tr>',
                '<tr><td class="nm">Mix4-示例</td><td class="dim">西南</td><td class="num">44%</td><td class="num">61%</td>'
                '<td class="num">66%</td><td class="num">42°C</td><td class="num">23%</td><td class="num">1.6M</td>'
                '<td class="num">48K</td><td class="num">2d 2h</td><td><span class="pill warn">在线</span></td></tr>',
            ])
            banner = '<span class="chip warn">预览模式 · 等待设备上报</span>'
        on = [r for r in devs if r["last_seen"] and now() - r["last_seen"] < 1800]

        def avg(key):
            vs = [r[key] for r in on if r[key] is not None]
            return str(round(sum(vs) / len(vs))) if vs else "—"
        hot = sum(1 for r in on if (r["cpu"] or 0) >= 70)
        hot_t = sum(1 for r in on if (r["temp"] or 0) >= 45)
        low = sum(1 for r in on if r["battery"] is not None and r["battery"] < 25)
        cfg = self.cfg_for("")
        body = tpl("dashboard.html", {"USERMENU": self.umenu(u), "NAV": self.nav_html(u["role"], "/"),
                                      "DEVCOUNT": str(len(devs)), "BANNER": banner, "DEVROWS": devrows,
                                      "C_TOTAL": str(len(devs)), "C_ON": str(len(on)), "C_HOT": str(hot),
                                      "C_TEMP": str(hot_t), "C_LOW": str(low),
                                      "K_CPU": avg("cpu"), "K_MEM": avg("mem"), "K_TEMP": avg("temp"),
                                      "V_RTMP": html.escape(str(cfg.get("rtmp") or "（未设置）")),
                                      "V_SIZE": "%s×%s · %s kbps · %s fps" % (cfg.get("width"), cfg.get("height"), cfg.get("bitrate_kbps"), cfg.get("fps")),
                                      "V_LIMITS": "CPU %s%% / %s°C" % (cfg.get("cpu_limit"), cfg.get("temp_limit")),
                                      "V_BATREP": "电量 %s%% / 每 %s 秒" % (cfg.get("battery_stop"), cfg.get("report_sec"))})
        return self._send(200, body)


    def page_audit(self, url):
        u = self.require("audit")
        if not u:
            return
        qs = parse_qs(url.query)
        act = (qs.get("action") or [""])[0]
        who = (qs.get("actor") or [""])[0]
        span = (qs.get("days") or ["7"])[0]
        try:
            span_d = int(span)
        except Exception:
            span_d = 7
        where, args = ["ts>=?"], [days_ago_ts(span_d)]
        if act:
            where.append("action=?"); args.append(act)
        if who:
            where.append("actor=?"); args.append(who)
        rows = q("SELECT * FROM audit WHERE %s ORDER BY ts DESC LIMIT 300" % " AND ".join(where), tuple(args))
        cells = []
        for r in rows:
            ts = time.strftime("%m-%d %H:%M", time.localtime(r["ts"]))
            res = r["result"] or ""
            cls = "ok" if res == "成功" else ("bad" if res in ("失败", "拒绝") else "warn")
            cells.append('<tr><td class="num dim">%s</td><td>%s</td><td class="act" style="color:#8cc4ff">%s</td>'
                         '<td class="num">%s</td><td class="dim">%s</td><td><span class="pill %s">%s</span></td></tr>'
                         % (ts, html.escape(str(r["actor"] or "")), html.escape(str(r["action"] or "")),
                            html.escape(str(r["target"] or "")), html.escape(str(r["detail"] or "")), cls, html.escape(res)))
        if not cells:
            cells.append('<tr><td colspan="6" style="color:#5a6472;padding:18px">暂无日志</td></tr>')
        today = q("SELECT COUNT(*) c FROM audit WHERE ts>=?", (days_ago_ts(1),), one=True)["c"]
        fails = q("SELECT COUNT(*) c FROM audit WHERE ts>=? AND result!='成功'", (days_ago_ts(1),), one=True)["c"]
        nav = "".join(nav_for(u["role"])).replace('<a class="tab" href="/audit">操作日志</a>',
                                                  '<a class="tab on" href="/audit">操作日志</a>')
        body = tpl("audit.html", {"USERMENU": self.umenu(u), "NAV": nav, "AUDIT_ROWS": "".join(cells),
                                  "STAT_TODAY": str(today), "STAT_FAIL": str(fails), "STAT_TOTAL": str(len(rows)),
                                  "F_ACTOR": html.escape(who), "F_DAYS": str(span_d)})
        return self._send(200, body)

    def page_users(self):
        u = self.require("users")
        if not u:
            return
        rows = q("SELECT * FROM users ORDER BY id")
        trs = []
        for r in rows:
            opts = "".join('<option value="%s"%s>%s</option>' % (k, " selected" if r["role"] == k else "", v)
                           for k, v in ROLES.items())
            trs.append(
                '<tr><td class="num">%d</td><td class="nm">%s</td>'
                '<td><form method="post" action="/users/role" style="display:flex;gap:6px">'
                '<input type="hidden" name="csrf" value="%s"><input type="hidden" name="id" value="%d">'
                '<select name="role">%s</select><button class="mini">保存</button></form></td>'
                '<td>%s</td><td class="num dim">%s</td><td class="num dim">%s</td><td style="display:flex;gap:6px">'
                '<form method="post" action="/users/resetpw"><input type="hidden" name="csrf" value="%s">'
                '<input type="hidden" name="id" value="%d"><button class="mini">重置密码</button></form>'
                '<form method="post" action="/users/toggle"><input type="hidden" name="csrf" value="%s">'
                '<input type="hidden" name="id" value="%d"><button class="mini %s">%s</button></form></td></tr>'
                % (r["id"], html.escape(r["username"]), u["csrf"], r["id"], opts,
                   '<span class="pill ok">启用</span>' if r["active"] else '<span class="pill off">停用</span>',
                   time.strftime("%Y-%m-%d", time.localtime(r["created_at"])),
                   time.strftime("%Y-%m-%d %H:%M", time.localtime(r["last_login_at"])) if r["last_login_at"] else "—",
                   u["csrf"], r["id"], u["csrf"], r["id"], "bad" if r["active"] else "", "停用" if r["active"] else "启用"))
        info = (parse_qs(urlparse(self.path).query).get("info") or [""])[0]
        banner = ('<div class="note" style="color:#7ee787;border:1px solid #1c232b;padding:8px 10px;border-radius:7px;margin-bottom:10px">%s</div>'
                  % html.escape(info)) if info else ""
        body = tpl("users.html", {"USERMENU": self.umenu(u), "NAV": "".join(nav_for(u["role"])
                    ).replace('<a class="tab" href="/users">用户与角色</a>',
                              '<a class="tab on" href="/users">用户与角色</a>'),
                    "ROWS": "".join(trs), "CSRF": u["csrf"], "BANNER": banner,
                    "ROLEOPTS": "".join('<option value="%s">%s</option>' % (k, v) for k, v in ROLES.items())})
        return self._send(200, body)

    # ---- P2：设备 API ----
    def setting(self, key, default=""):
        r = q("SELECT v FROM settings WHERE k=?", (key,), one=True)
        return r["v"] if r and r["v"] is not None else default

    def set_setting(self, key, val):
        q("INSERT INTO settings(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (key, val))

    def base_cfg(self):
        try:
            return json.loads(self.setting("device_base") or "{}")
        except Exception:
            return {}

    def cfg_for(self, did):
        cfg = {"rtmp": "", "width": 1080, "height": 2400, "fps": 30, "bitrate_kbps": 4000,
               "codec": "h264", "gop": 2, "audio_rate": 44100, "audio_kbps": 128,
               "auto_start": True, "reconnect": True, "screen_off": True,
               "report_sec": 600, "cpu_limit": 70, "temp_limit": 45, "battery_stop": 20}
        cfg.update({k: v for k, v in self.base_cfg().items() if v not in ("", None)})
        row = q("SELECT json FROM device_cfg WHERE device_id=?", (did,), one=True)
        if row and row["json"]:
            try:
                cfg.update(json.loads(row["json"]))
            except Exception:
                pass
        return cfg

    def device_auth(self):
        h = self.headers.get("Authorization") or ""
        if not h.lower().startswith("bearer "):
            return None
        tok = h[7:].strip()
        if not tok:
            return None
        return q("SELECT * FROM devices WHERE token_hash=?", (sid_hash(tok),), one=True)

    def send_json(self, code, obj):
        return self._send(code, json.dumps(obj, ensure_ascii=False), "application/json; charset=utf-8")

    def api_post(self, p, raw):
        try:
            data = json.loads(raw or "{}")
            if not isinstance(data, dict):
                raise ValueError
        except Exception:
            return self.send_json(400, {"code": 400, "msg": "invalid json"})
        ip = client_ip(self)
        if p == "/api/v1/register":
            key = (self.headers.get("X-Register-Key") or "").strip()
            sk = self.setting("register_key")
            if not key or not sk or not hmac.compare_digest(key, sk):
                audit("device", "设备注册", detail="注册密钥错误", result="拒绝", ip=ip)
                return self.send_json(401, {"code": 401, "msg": "register key invalid"})
            did = str(data.get("device_id") or "").strip()[:64]
            if not did:
                return self.send_json(400, {"code": 400, "msg": "device_id required"})
            tok = secrets.token_urlsafe(24)
            row = q("SELECT device_id, approved FROM devices WHERE device_id=?", (did,), one=True)
            if row:
                q("UPDATE devices SET model=?, android=?, token_hash=?, last_ip=? WHERE device_id=?",
                  (data.get("model"), data.get("android"), sid_hash(tok), ip, did))
                approved = bool(row["approved"])
            else:
                q("INSERT INTO devices(device_id,model,android,token_hash,state,approved,last_seen,created_at,last_ip) "
                  "VALUES(?,?,?,?,?,0,?,?,?)",
                  (did, data.get("model"), data.get("android"), sid_hash(tok), "pending", now(), now(), ip))
                approved = False
            audit("device:" + did, "设备注册", target=did, detail="机型 %s · 来源 %s" % (data.get("model") or "?", ip), ip=ip)
            return self.send_json(200, {"code": 0, "approved": approved, "token": tok,
                                        "msg": "ok" if approved else "waiting_approval"})
        if p == "/api/v1/report":
            dev = self.device_auth()
            if not dev:
                audit("device", "上报", detail="令牌无效", result="拒绝", ip=ip)
                return self.send_json(401, {"code": 401, "msg": "bad token"})
            if not dev["approved"]:
                return self.send_json(403, {"code": 403, "msg": "pending_approval"})
            q("UPDATE devices SET model=?,android=?,cpu=?,mem=?,disk=?,temp=?,battery=?,rx=?,tx=?,uptime_s=?,state=?,region=?,last_seen=?,last_ip=?,cfg_version=? WHERE device_id=?",
              (data.get("model"), data.get("android"), data.get("cpu"), data.get("mem"), data.get("disk"),
               data.get("temp"), data.get("battery"), data.get("rx"), data.get("tx"), data.get("uptime_s"),
               data.get("state") or "running", data.get("region"), now(), ip,
               int(dev["cfg_version"] or 0), dev["device_id"]))
            return self.send_json(200, {"code": 0, "ts": now(), "config": self.cfg_for(dev["device_id"])})
        return self.send_json(404, {"code": 404, "msg": "not found"})

    def api_config(self):
        dev = self.device_auth()
        if not dev:
            return self.send_json(401, {"code": 401, "msg": "bad token"})
        return self.send_json(200, {"code": 0, "approved": bool(dev["approved"]), "config": self.cfg_for(dev["device_id"])})

    # ---- P2：设备页 / 下发页 ----
    def page_devices(self):
        u = self.require("view")
        if not u:
            return
        rows = q("SELECT * FROM devices ORDER BY approved DESC, last_seen DESC")
        pend, act = [], []
        for r in rows:
            st = "ok" if (r["approved"] and r["last_seen"] and now() - r["last_seen"] < 1800) else (
                "warn" if r["approved"] else "off")
            age = ("%d 分钟前" % ((now() - r["last_seen"]) // 60)) if r["last_seen"] else "—"
            if not r["approved"]:
                pend.append('<tr><td class="nm">%s</td><td class="dim">%s</td><td class="dim">%s</td><td class="dim">%s</td>'
                            '<td class="dim">%s</td><td style="display:flex;gap:6px">'
                            '<form method="post" action="/devices/approve"><input type="hidden" name="csrf" value="%s">'
                            '<input type="hidden" name="device_id" value="%s"><button class="mini primary">批准</button></form>'
                            '<form method="post" action="/devices/reject"><input type="hidden" name="csrf" value="%s">'
                            '<input type="hidden" name="device_id" value="%s"><button class="mini bad">拒绝</button></form></td></tr>'
                            % (html.escape(r["device_id"]), html.escape(str(r["model"] or "")), html.escape(str(r["android"] or "")),
                               html.escape(str(r["last_ip"] or "")), html.escape(age), u["csrf"], html.escape(r["device_id"]),
                               u["csrf"], html.escape(r["device_id"])))
            else:
                def bar(v):
                    return '<span class="bar"><i style="width:%s%%"></i></span>%s%%' % (v, v) if v is not None else "—"
                act.append('<tr><td class="nm">%s</td><td class="dim">%s</td><td class="num">%s</td><td class="num">%s</td>'
                           '<td class="num">%s</td><td class="num">%s</td><td class="num">%s</td><td class="dim">%s</td>'
                           '<td class="dim">%s</td>'
                           '<td><form method="post" action="/devices/revoke"><input type="hidden" name="csrf" value="%s">'
                           '<input type="hidden" name="device_id" value="%s"><button class="mini bad">吊销</button></form></td></tr>'
                           % (html.escape(r["device_id"]), html.escape(str(r["region"] or "")),
                              bar(r["cpu"]), bar(r["mem"]),
                              ("%s°C" % r["temp"]) if r["temp"] is not None else "—",
                              ("%s%%" % r["battery"]) if r["battery"] is not None else "—",
                              ("%s" % r["uptime_s"]) if r["uptime_s"] is not None else "—",
                              html.escape(age), '<span class="pill %s">%s</span>' % (st, "在线" if st == "ok" else "离线"),
                              u["csrf"], html.escape(r["device_id"])))
        if not pend:
            pend.append('<tr><td colspan="6" class="dim" style="padding:16px">没有待认证设备</td></tr>')
        if not act:
            act.append('<tr><td colspan="10" class="dim" style="padding:16px">还没有设备上报（APK 接入后自动出现）</td></tr>')
        body = tpl("devices.html", {"USERMENU": self.umenu(u), "NAV": self.nav_html(u["role"], "/devices"),
                                    "PENDING": "".join(pend), "ACTIVE": "".join(act),
                                    "CSRF": u["csrf"], "REGKEY": html.escape(self.setting("register_key")),
                                    "STAT_TOTAL": str(len(rows)), "STAT_PEND": str(sum(1 for r in rows if not r["approved"]))})
        return self._send(200, body)

    def page_dispatch(self):
        u = self.require("dispatch")
        if not u:
            return
        c = self.cfg_for("")
        info = (parse_qs(urlparse(self.path).query).get("info") or [""])[0]
        banner = ('<div class="note" style="color:#7ee787;border:1px solid #1c232b;padding:8px 10px;'
                  'border-radius:7px;margin-bottom:10px">%s</div>' % html.escape(info)) if info else ""
        body = tpl("dispatch.html", {"USERMENU": self.umenu(u), "NAV": self.nav_html(u["role"], "/dispatch"),
                                     "CSRF": u["csrf"], "BANNER": banner,
                                     "V_RTMP": html.escape(str(c.get("rtmp") or "")),
                                     "V_W": str(c.get("width")), "V_H": str(c.get("height")), "V_FPS": str(c.get("fps")),
                                     "V_BR": str(c.get("bitrate_kbps")), "V_GOP": str(c.get("gop")),
                                     "V_REPORT": str(c.get("report_sec")), "V_CPU": str(c.get("cpu_limit")),
                                     "V_TEMP": str(c.get("temp_limit")), "V_BAT": str(c.get("battery_stop")),
                                     "V_AUTO": "checked" if c.get("auto_start") else "",
                                     "V_RECONN": "checked" if c.get("reconnect") else "",
                                     "V_SCROFF": "checked" if c.get("screen_off") else "",
                                     "REGKEY": html.escape(self.setting("register_key"))})
        return self._send(200, body)

    def nav_html(self, role, active):
        out = []
        for label, href in (("负载总览", "/"), ("设备", "/devices"), ("分组", "/groups"), ("模板", "/templates"), ("下发", "/dispatch"), ("操作日志", "/audit")):
            if href == "/users" and "users" not in PERM.get(role, set()):
                continue
            cls = "tab on" if href == active else "tab"
            out.append('<a class="%s" href="%s">%s</a>' % (cls, href, label))
        if "users" in PERM.get(role, set()):
            out.append('<a class="%s" href="/users">用户</a>' % ("tab on" if active == "/users" else "tab"))
        return "".join(out)

    def do_devices(self, p, form, u):
        perm = "approve" if p in ("/devices/approve", "/devices/reject") else "token"
        if perm not in PERM.get(u["role"], set()):
            return self._send(403, "forbidden", "text/plain; charset=utf-8")
        did = (form.get("device_id") or [""])[0]
        ip = client_ip(self)
        if p == "/devices/approve":
            q("UPDATE devices SET approved=1, state='approved' WHERE device_id=?", (did,))
            audit(u["username"], "批准设备", target=did, ip=ip)
            return self.redirect("/devices")
        if p == "/devices/reject":
            q("DELETE FROM devices WHERE device_id=?", (did,))
            audit(u["username"], "拒绝设备", target=did, ip=ip)
            return self.redirect("/devices")
        if p == "/devices/revoke":
            q("UPDATE devices SET token_hash=NULL WHERE device_id=?", (did,))
            audit(u["username"], "吊销设备令牌", target=did, detail="设备需重新注册", ip=ip)
            return self.redirect("/devices")
        return self._send(404, "not found", "text/plain; charset=utf-8")

    def do_dispatch(self, form, u):
        if "dispatch" not in PERM.get(u["role"], set()):
            return self._send(403, "forbidden", "text/plain; charset=utf-8")
        def num(k, d):
            try:
                return int((form.get(k) or [str(d)])[0])
            except Exception:
                return d
        cfg = {"rtmp": (form.get("rtmp") or [""])[0].strip(), "width": num("width", 1080),
               "height": num("height", 2400), "fps": num("fps", 30), "bitrate_kbps": num("bitrate_kbps", 4000),
               "codec": (form.get("codec") or ["h264"])[0], "gop": num("gop", 2),
               "auto_start": bool(form.get("auto_start")), "reconnect": bool(form.get("reconnect")),
               "screen_off": bool(form.get("screen_off")), "report_sec": num("report_sec", 600),
               "cpu_limit": num("cpu_limit", 70), "temp_limit": num("temp_limit", 45),
               "battery_stop": num("battery_stop", 20)}
        self.set_setting("device_base", json.dumps(cfg, ensure_ascii=False))
        n = q("UPDATE devices SET cfg_version=cfg_version+1")  # 触发设备下次心跳取到新配置
        cnt = q("SELECT COUNT(*) c FROM devices WHERE approved=1", one=True)["c"]
        audit(u["username"], "下发配置", target="全部设备", detail="%s · %dfps · %dkbps · 上报 %ds" %
              (cfg["rtmp"] or "(空)", cfg["fps"], cfg["bitrate_kbps"], cfg["report_sec"]), ip=client_ip(self))
        msg = "已保存并下发，%d 台设备将在下次心跳（≤%d 秒）内取到" % (cnt, cfg["report_sec"])
        return self.redirect("/dispatch?info=" + quote(msg))

    def do_regkey(self, form, u):
        if "token" not in PERM.get(u["role"], set()):
            return self._send(403, "forbidden", "text/plain; charset=utf-8")
        new = "sk-reg-" + secrets.token_hex(8)
        self.set_setting("register_key", new)
        audit(u["username"], "更换注册密钥", detail="新密钥后旧密钥立即失效", ip=client_ip(self))
        return self.redirect("/devices")

# ===== P3：手动分组 / 分组默认模板 / 模板库（类体内后定义覆盖上方同名实现）=====
    def group_list(self):
        return q("SELECT g.*, (SELECT COUNT(*) FROM devices d WHERE d.group_id=g.id) cnt "
                 "FROM groups g ORDER BY g.sort, g.id")

    def group_of(self, did):
        return q("SELECT g.id, g.name, g.template_id FROM devices d LEFT JOIN groups g ON g.id=d.group_id "
                 "WHERE d.device_id=?", (did,), one=True)

    def group_opts(self, sel=0, all_label=None):
        sel = int(sel or 0)
        out = []
        if all_label is None:
            out.append('<option value="0"%s>（未分组）</option>' % (" selected" if not sel else ""))
        else:
            out.append('<option value="0"%s>%s</option>' % (" selected" if not sel else "", all_label))
        for g in self.group_list():
            out.append('<option value="%d"%s>%s</option>' % (g["id"], " selected" if sel == g["id"] else "", html.escape(g["name"])))
        return "".join(out)

    def template_list(self):
        return q("SELECT * FROM templates ORDER BY id")

    def template_opts(self, sel=0):
        sel = int(sel or 0)
        out = ['<option value="0"%s>（不指定 · 沿用全局默认）</option>' % (" selected" if not sel else "")]
        for t in self.template_list():
            out.append('<option value="%d"%s>%s</option>' % (t["id"], " selected" if sel == t["id"] else "", html.escape(t["name"])))
        return "".join(out)

    def cfg_of_template(self, tid):
        row = q("SELECT json FROM templates WHERE id=?", (tid,), one=True)
        if not row:
            return {}
        try:
            j = json.loads(row["json"])
            return j if isinstance(j, dict) else {}
        except Exception:
            return {}

    def base_full(self):
        cfg = {"rtmp": "", "width": 1080, "height": 2400, "fps": 30, "bitrate_kbps": 4000,
               "codec": "h264", "gop": 2, "audio_rate": 44100, "audio_kbps": 128,
               "auto_start": True, "reconnect": True, "screen_off": True,
               "report_sec": 600, "cpu_limit": 70, "temp_limit": 45, "battery_stop": 20}
        cfg.update({k: v for k, v in self.base_cfg().items() if v not in ("", None)})
        return cfg

    def cfg_for(self, did):
        cfg = self.base_full()
        if did:
            g = self.group_of(did)
            if g and g["template_id"]:
                t = self.cfg_of_template(g["template_id"])
                if t:
                    cfg.update({k: v for k, v in t.items() if v not in ("", None)})
        row = q("SELECT json FROM device_cfg WHERE device_id=?", (did,), one=True)
        if row and row["json"]:
            try:
                cfg.update(json.loads(row["json"]))
            except Exception:
                pass
        return cfg

    def form_cfg(self, form):
        def num(k, d):
            try:
                return int((form.get(k) or [str(d)])[0])
            except Exception:
                return d
        return {"rtmp": (form.get("rtmp") or [""])[0].strip(), "width": num("width", 1080),
                "height": num("height", 2400), "fps": num("fps", 30), "bitrate_kbps": num("bitrate_kbps", 4000),
                "codec": (form.get("codec") or ["h264"])[0], "gop": num("gop", 2),
                "auto_start": bool(form.get("auto_start")), "reconnect": bool(form.get("reconnect")),
                "screen_off": bool(form.get("screen_off")), "report_sec": num("report_sec", 600),
                "cpu_limit": num("cpu_limit", 70), "temp_limit": num("temp_limit", 45),
                "battery_stop": num("battery_stop", 20)}

    def pct(self, v):
        if v is None:
            return '<span class="dim">—</span>'
        cls = "bad" if v >= 80 else ("warn" if v >= 60 else "")
        return '<span class="bar %s"><i style="width:%s%%"></i></span> <span class="mono">%s%%</span>' % (cls, v, v)

    def page_dashboard(self):
        u = self.require("view")
        if not u:
            return
        try:
            gid = int((parse_qs(urlparse(self.path).query).get("g") or ["0"])[0])
        except Exception:
            gid = 0
        glist = self.group_list()
        allrows = q("SELECT d.*, g.name gname, g.id gid FROM devices d LEFT JOIN groups g ON g.id=d.group_id "
                    "WHERE d.approved=1 ORDER BY d.last_seen DESC")
        devs = [r for r in allrows if (r["gid"] or 0) == gid] if gid else list(allrows)
        rows = []
        for r in devs[:300]:
            age = ("%d 分钟前" % ((now() - r["last_seen"]) // 60)) if r["last_seen"] else "—"
            live = bool(r["last_seen"]) and now() - r["last_seen"] < 1800
            grp = ('<span class="pill">%s</span>' % html.escape(r["gname"])) if r["gname"] else '<span class="pill off">未分组</span>'
            temp = ("%s°C" % r["temp"]) if r["temp"] is not None else "—"
            bat = ("%s%%" % r["battery"]) if r["battery"] is not None else "—"
            nm = (r["name"] or "").strip()
            dl = html.escape(nm) if nm else html.escape(r["device_id"])
            if nm:
                dl += '<br><span class="dim mono" style="font-size:11px">' + html.escape(r["device_id"]) + '</span>'
            rows.append('<tr><td class="nm">' + dl + '</td><td>' + grp +
                        '</td><td class="dim">' + html.escape(str(r["model"] or "")) + '</td>' +
                        '<td class="num">' + self.pct(r["cpu"]) + '</td>' +
                        '<td class="num">' + self.pct(r["mem"]) + '</td>' +
                        '<td class="num">' + self.pct(r["disk"]) + '</td>' +
                        '<td class="num">' + temp + '</td><td class="num">' + bat + '</td>' +
                        '<td><span class="pill ' + ("ok" if live else "off") + '">' + ("在线" if live else "离线") + '</span></td>' +
                        '<td class="num dim">' + age + '</td></tr>')
        devrows = "".join(rows)
        if not devrows:
            devrows = '<tr><td colspan="10" class="dim" style="padding:16px">还没有已批准设备上报（APK 接入后自动出现）</td></tr>'
        on = [r for r in devs if r["last_seen"] and now() - r["last_seen"] < 1800]

        def avg(key):
            vs = [r[key] for r in on if r[key] is not None]
            return str(round(sum(vs) / len(vs))) if vs else "—"
        hot = sum(1 for r in on if (r["cpu"] or 0) >= 70)
        hot_t = sum(1 for r in on if (r["temp"] or 0) >= 45)
        low = sum(1 for r in on if r["battery"] is not None and r["battery"] < 25)
        pend = q("SELECT COUNT(*) c FROM devices WHERE approved=0", one=True)["c"]
        chips = ['<a class="tab%s" href="/">全部 %d</a>' % (" on" if not gid else "", len(allrows))]
        for g in glist:
            n = sum(1 for r in allrows if (r["gid"] or 0) == g["id"])
            chips.append('<a class="tab%s" href="/?g=%d">%s %d</a>' % (" on" if gid == g["id"] else "", g["id"], html.escape(g["name"]), n))
        chips.append('<a class="tab" href="/devices">待认证 %d</a>' % pend)
        gsel = None
        for g in glist:
            if g["id"] == gid:
                gsel = g
        cfg = self.base_full()
        if gsel and gsel["template_id"]:
            t = self.cfg_of_template(gsel["template_id"])
            if t:
                cfg.update({k: v for k, v in t.items() if v not in ("", None)})
        gname = html.escape(gsel["name"]) if gsel else "全部分组（全局默认）"
        banner = "" if allrows else '<span class="chip warn">预览模式 · 等待设备上报</span>'
        body = tpl("dashboard.html", {"USERMENU": self.umenu(u), "NAV": self.nav_html(u["role"], "/"),
                                      "DEVCOUNT": str(len(devs)), "BANNER": banner, "DEVROWS": devrows,
                                      "C_TOTAL": str(len(devs)), "C_ON": str(len(on)), "C_HOT": str(hot),
                                      "C_TEMP": str(hot_t), "C_LOW": str(low), "C_PEND": str(pend),
                                      "K_CPU": avg("cpu"), "K_MEM": avg("mem"), "K_TEMP": avg("temp"),
                                      "G_CHIPS": "".join(chips), "CSRF": u["csrf"], "G_NAME": gname,
                                      "G_OPTS": self.group_opts(gid, all_label="（选择分组）"),
                                      "T_OPTS": self.template_opts(gsel["template_id"] if gsel else 0),
                                      "V_RTMP": html.escape(str(cfg.get("rtmp") or "（未设置）")),
                                      "V_SIZE": "%s×%s · %s kbps · %s fps" % (cfg.get("width"), cfg.get("height"), cfg.get("bitrate_kbps"), cfg.get("fps")),
                                      "V_LIMITS": "CPU %s%% / %s°C" % (cfg.get("cpu_limit"), cfg.get("temp_limit")),
                                      "V_BATREP": "电量 %s%% 停推 / 每 %s 秒上报" % (cfg.get("battery_stop"), cfg.get("report_sec"))})
        return self._send(200, body)

    def page_devices(self):
        u = self.require("view")
        if not u:
            return
        rows = q("SELECT d.*, g.name gname FROM devices d LEFT JOIN groups g ON g.id=d.group_id "
                 "ORDER BY d.approved DESC, d.last_seen DESC")
        pend, act = [], []
        for r in rows:
            gopts = self.group_opts(r["group_id"] or 0)
            age = ("%d 分钟前" % ((now() - r["last_seen"]) // 60)) if r["last_seen"] else "—"
            live = bool(r["approved"]) and bool(r["last_seen"]) and now() - r["last_seen"] < 1800
            did = html.escape(r["device_id"])
            csrf = u["csrf"]
            if not r["approved"]:
                pend.append('<tr><td class="nm mono">' + did + '</td>'
                            '<td><form method="post" action="/devices/approve" style="display:flex;gap:6px">'
                            '<input type="hidden" name="csrf" value="' + csrf + '">'
                            '<input type="hidden" name="device_id" value="' + did + '">'
                            '<input type="text" name="name" value="" placeholder="名称/序列号" style="width:128px">'
                            '<select name="group_id" style="min-width:118px">' + gopts + '</select>'
                            '<button class="mini primary">批准</button></form></td>'
                            '<td class="dim">' + html.escape(str(r["model"] or "")) + '</td>'
                            '<td class="dim">' + html.escape(str(r["android"] or "")) + '</td>'
                            '<td class="dim mono">' + html.escape(str(r["last_ip"] or "")) + '</td>'
                            '<td class="dim num">' + age + '</td>'
                            '<td><form method="post" action="/devices/reject"><input type="hidden" name="csrf" value="' + csrf + '">'
                            '<input type="hidden" name="device_id" value="' + did + '">'
                            '<button class="mini bad">拒绝</button></form></td></tr>')
            else:
                nm = (r["name"] or "").strip()
                label = html.escape(nm) if nm else did
                sub = "" if not nm else ('<br><span class="dim mono" style="font-size:11px">' + did + '</span>')
                act.append('<tr><td class="nm">' + label + sub + '</td>'
                           '<td><form method="post" action="/devices/group" style="display:flex;gap:6px">'
                           '<input type="hidden" name="csrf" value="' + csrf + '">'
                           '<input type="hidden" name="device_id" value="' + did + '">'
                           '<input type="text" name="name" value="' + html.escape(nm) + '" placeholder="名称/序列号" style="width:128px">'
                           '<select name="group_id" style="min-width:118px">' + gopts + '</select>'
                           '<button class="mini">保存</button></form></td>'
                           '<td class="dim">' + html.escape(str(r["model"] or "")) + '</td>'
                           '<td class="num">' + self.pct(r["cpu"]) + '</td>'
                           '<td class="num">' + self.pct(r["mem"]) + '</td>'
                           '<td class="num">' + self.pct(r["disk"]) + '</td>'
                           '<td class="num">' + (("%s°C" % r["temp"]) if r["temp"] is not None else "—") + '</td>'
                           '<td class="num">' + (("%s%%" % r["battery"]) if r["battery"] is not None else "—") + '</td>'
                           '<td><span class="pill ' + ("ok" if live else "off") + '">' + ("在线" if live else "离线") + '</span></td>'
                           '<td class="num dim">' + age + '</td>'
                           '<td><form method="post" action="/devices/revoke"><input type="hidden" name="csrf" value="' + csrf + '">'
                           '<input type="hidden" name="device_id" value="' + did + '">'
                           '<button class="mini bad">吊销</button></form></td></tr>')
        if not pend:
            pend.append('<tr><td colspan="6" class="dim" style="padding:16px">没有待认证设备</td></tr>')
        if not act:
            act.append('<tr><td colspan="10" class="dim" style="padding:16px">还没有设备上报（APK 接入后自动出现）</td></tr>')
        body = tpl("devices.html", {"USERMENU": self.umenu(u), "NAV": self.nav_html(u["role"], "/devices"),
                                    "PENDING": "".join(pend), "ACTIVE": "".join(act),
                                    "CSRF": u["csrf"], "REGKEY": html.escape(self.setting("register_key")),
                                    "GROUPOPTS": self.group_opts(0),
                                    "DLKEY": html.escape(self.setting("dl_key") or ""),
                                    "DLURL": "https://" + html.escape(self.headers.get("Host") or "models.jianghugs.shop")
                                             + "/push.apk?k=" + html.escape(self.setting("dl_key") or ""),
                                    "STAT_TOTAL": str(len(rows)), "STAT_PEND": str(sum(1 for r in rows if not r["approved"]))})
        return self._send(200, body)

    def page_dispatch(self):
        u = self.require("dispatch")
        if not u:
            return
        c = self.base_full()
        tplopts = "".join('<option value="%d">%s</option>' % (t["id"], html.escape(t["name"]))
                          for t in self.template_list())
        if not tplopts:
            tplopts = '<option value="0">（还没有模板，先去「模板」页新建）</option>'
        grpopts = self.group_opts(0, all_label="全部已批准设备（逐台覆盖）")
        info = (parse_qs(urlparse(self.path).query).get("info") or [""])[0]
        banner = ('<div class="note" style="color:#7ee787;border:1px solid #1c232b;padding:8px 10px;'
                  'border-radius:7px;margin-bottom:10px">%s</div>' % html.escape(info)) if info else ""
        body = tpl("dispatch.html", {"USERMENU": self.umenu(u), "NAV": self.nav_html(u["role"], "/dispatch"),
                                     "CSRF": u["csrf"], "BANNER": banner,
                                     "V_RTMP": html.escape(str(c.get("rtmp") or "")),
                                     "V_W": str(c.get("width")), "V_H": str(c.get("height")), "V_FPS": str(c.get("fps")),
                                     "V_BR": str(c.get("bitrate_kbps")), "V_GOP": str(c.get("gop")),
                                     "V_REPORT": str(c.get("report_sec")), "V_CPU": str(c.get("cpu_limit")),
                                     "V_TEMP": str(c.get("temp_limit")), "V_BAT": str(c.get("battery_stop")),
                                     "V_AUTO": "checked" if c.get("auto_start") else "",
                                     "V_RECONN": "checked" if c.get("reconnect") else "",
                                     "V_SCROFF": "checked" if c.get("screen_off") else "",
                                     "REGKEY": html.escape(self.setting("register_key")),
                                     "TPLOPTS": tplopts, "GOPTS": grpopts})
        return self._send(200, body)

    def page_groups(self):
        u = self.require("view")
        if not u:
            return
        csrf = u["csrf"]
        trs = []
        for g in self.group_list():
            trs.append('<tr><td><form method="post" action="/groups/save" style="display:flex;gap:6px">'
                       '<input type="hidden" name="csrf" value="' + csrf + '"><input type="hidden" name="id" value="' + str(g["id"]) + '">'
                       '<input type="text" name="name" value="' + html.escape(g["name"]) + '" style="min-width:130px">'
                       '<input type="text" name="note" value="' + html.escape(str(g["note"] or "")) + '" placeholder="备注" style="min-width:110px">'
                       '<button class="mini">保存</button></form></td>'
                       '<td class="num">' + str(g["cnt"]) + '</td>'
                       '<td><form method="post" action="/groups/apply" style="display:flex;gap:6px">'
                       '<input type="hidden" name="csrf" value="' + csrf + '"><input type="hidden" name="group_id" value="' + str(g["id"]) + '">'
                       '<select name="template_id" style="min-width:190px">' + self.template_opts(g["template_id"] or 0) + '</select>'
                       '<button class="mini primary">应用</button></form></td>'
                       '<td><form method="post" action="/groups/delete"><input type="hidden" name="csrf" value="' + csrf + '">'
                       '<input type="hidden" name="id" value="' + str(g["id"]) + '">'
                       '<button class="mini bad">删除</button></form></td></tr>')
        if not trs:
            trs.append('<tr><td colspan="4" class="dim" style="padding:16px">还没有分组，先在右侧新建一个</td></tr>')
        body = tpl("groups.html", {"USERMENU": self.umenu(u), "NAV": self.nav_html(u["role"], "/groups"),
                                   "ROWS": "".join(trs), "CSRF": csrf, "GCOUNT": str(len(self.group_list())),
                                   "T_OPTS_NEW": self.template_opts(0)})
        return self._send(200, body)

    def page_templates(self):
        u = self.require("view")
        if not u:
            return
        csrf = u["csrf"]
        trs = []
        for t in self.template_list():
            try:
                j = json.loads(t["json"])
            except Exception:
                j = {}
            summary = "%s×%s · %s kbps · %s fps · 上报 %ss" % (j.get("width"), j.get("height"), j.get("bitrate_kbps"),
                                                            j.get("fps"), j.get("report_sec"))
            trs.append('<tr><td><form method="post" action="/templates/save" style="display:flex;gap:6px;flex-wrap:wrap">'
                       '<input type="hidden" name="csrf" value="' + csrf + '"><input type="hidden" name="id" value="' + str(t["id"]) + '">'
                       '<input type="text" name="name" value="' + html.escape(t["name"]) + '" style="min-width:120px">'
                       '<input type="text" name="rtmp" value="' + html.escape(str(j.get("rtmp") or "")) + '" style="min-width:230px" placeholder="推流地址">'
                       '<input type="text" name="width" value="' + str(j.get("width") or 1080) + '" style="width:64px">'
                       '<input type="text" name="height" value="' + str(j.get("height") or 2400) + '" style="width:64px">'
                       '<input type="text" name="fps" value="' + str(j.get("fps") or 30) + '" style="width:52px">'
                       '<input type="text" name="bitrate_kbps" value="' + str(j.get("bitrate_kbps") or 4000) + '" style="width:66px">'
                       '<input type="text" name="report_sec" value="' + str(j.get("report_sec") or 600) + '" style="width:60px">'
                       '<input type="text" name="cpu_limit" value="' + str(j.get("cpu_limit") or 70) + '" style="width:52px">'
                       '<input type="text" name="temp_limit" value="' + str(j.get("temp_limit") or 45) + '" style="width:52px">'
                       '<input type="text" name="battery_stop" value="' + str(j.get("battery_stop") or 20) + '" style="width:52px">'
                       '<button class="mini">保存</button></form></td>'
                       '<td class="dim mono">' + html.escape(summary) + '</td>'
                       '<td><form method="post" action="/templates/delete"><input type="hidden" name="csrf" value="' + csrf + '">'
                       '<input type="hidden" name="id" value="' + str(t["id"]) + '"><button class="mini bad">删除</button></form></td></tr>')
        if not trs:
            trs.append('<tr><td colspan="3" class="dim" style="padding:16px">还没有模板，用右下角表单新建（留空项沿用全局默认）</td></tr>')
        d = self.base_full()
        body = tpl("templates.html", {"USERMENU": self.umenu(u), "NAV": self.nav_html(u["role"], "/templates"),
                                      "ROWS": "".join(trs), "CSRF": csrf, "TCOUNT": str(len(self.template_list())),
                                      "D_RTMP": html.escape(str(d.get("rtmp") or "")), "D_W": str(d.get("width")),
                                      "D_H": str(d.get("height")), "D_FPS": str(d.get("fps")), "D_BR": str(d.get("bitrate_kbps")),
                                      "D_REPORT": str(d.get("report_sec")), "D_CPU": str(d.get("cpu_limit")),
                                      "D_TEMP": str(d.get("temp_limit")), "D_BAT": str(d.get("battery_stop"))})
        return self._send(200, body)

    def do_groups(self, p, form, u):
        if "dispatch" not in PERM.get(u["role"], set()):
            return self._send(403, "forbidden", "text/plain; charset=utf-8")
        ip = client_ip(self)
        if p == "/groups/save":
            gid = int((form.get("id") or ["0"])[0] or 0)
            name = (form.get("name") or [""])[0].strip()[:32]
            note = (form.get("note") or [""])[0].strip()[:80]
            if not name:
                return self.redirect("/groups?info=分组名不能为空")
            dup = q("SELECT id FROM groups WHERE name=? AND id!=?", (name, gid), one=True)
            if dup:
                return self.redirect("/groups?info=分组名已存在：" + quote(name))
            if gid:
                q("UPDATE groups SET name=?, note=? WHERE id=?", (name, note, gid))
                audit(u["username"], "修改分组", target=name, detail=note, ip=ip)
            else:
                q("INSERT INTO groups(name,note,template_id,sort,created_at) VALUES(?,?,0,0,?)", (name, note, now()))
                audit(u["username"], "新建分组", target=name, detail=note, ip=ip)
            return self.redirect("/groups?info=" + quote("已保存分组：" + name))
        if p == "/groups/apply":
            gid = int((form.get("group_id") or ["0"])[0] or 0)
            tid = int((form.get("template_id") or ["0"])[0] or 0)
            g = q("SELECT * FROM groups WHERE id=?", (gid,), one=True)
            if not g:
                return self.redirect("/groups?info=分组不存在")
            t = q("SELECT name FROM templates WHERE id=?", (tid,), one=True) if tid else None
            q("UPDATE groups SET template_id=? WHERE id=?", (tid, gid))
            q("UPDATE devices SET cfg_version=cfg_version+1 WHERE group_id=?", (gid,))
            n = q("SELECT COUNT(*) c FROM devices WHERE group_id=?", (gid,), one=True)["c"]
            audit(u["username"], "设置分组默认模板", target=g["name"],
                  detail=("模板 %s · %d 台设备下次心跳生效" % (t["name"], n)) if t else "清除模板 · 回退全局默认", ip=ip)
            msg = ("已把「%s」的默认模板设为 %s，%d 台设备下次心跳内生效" % (g["name"], t["name"], n)) if t                 else ("已清除「%s」的默认模板，回退全局默认" % g["name"])
            return self.redirect("/groups?info=" + quote(msg))
        if p == "/groups/delete":
            gid = int((form.get("id") or ["0"])[0] or 0)
            g = q("SELECT name FROM groups WHERE id=?", (gid,), one=True)
            if not g:
                return self.redirect("/groups?info=分组不存在")
            n = q("SELECT COUNT(*) c FROM devices WHERE group_id=?", (gid,), one=True)["c"]
            q("UPDATE devices SET group_id=0 WHERE group_id=?", (gid,))
            q("DELETE FROM groups WHERE id=?", (gid,))
            audit(u["username"], "删除分组", target=g["name"], detail="%d 台设备变为未分组" % n, ip=ip)
            return self.redirect("/groups?info=" + quote("已删除分组 %s（%d 台设备转为未分组）" % (g["name"], n)))
        return self._send(404, "not found", "text/plain; charset=utf-8")

    def do_templates(self, p, form, u):
        if "dispatch" not in PERM.get(u["role"], set()):
            return self._send(403, "forbidden", "text/plain; charset=utf-8")
        ip = client_ip(self)
        if p == "/templates/save":
            tid = int((form.get("id") or ["0"])[0] or 0)
            name = (form.get("name") or [""])[0].strip()[:32]
            if not name:
                return self.redirect("/templates?info=模板名不能为空")
            cfg = self.form_cfg(form)
            js = json.dumps(cfg, ensure_ascii=False)
            dup = q("SELECT id FROM templates WHERE name=? AND id!=?", (name, tid), one=True)
            if dup:
                return self.redirect("/templates?info=" + quote("模板名已存在：" + name))
            if tid:
                q("UPDATE templates SET name=?, json=?, updated_at=? WHERE id=?", (name, js, now(), tid))
                audit(u["username"], "修改模板", target=name,
                      detail="%s×%s · %dkbps · %dfps" % (cfg["width"], cfg["height"], cfg["bitrate_kbps"], cfg["fps"]), ip=ip)
            else:
                q("INSERT INTO templates(name,json,updated_at) VALUES(?,?,?)", (name, js, now()))
                audit(u["username"], "新建模板", target=name,
                      detail="%s×%s · %dkbps · %dfps" % (cfg["width"], cfg["height"], cfg["bitrate_kbps"], cfg["fps"]), ip=ip)
            q("UPDATE devices SET cfg_version=cfg_version+1 WHERE group_id IN (SELECT id FROM groups WHERE template_id=?)", (tid or 0,))
            return self.redirect("/templates?info=" + quote("已保存模板：" + name))
        if p == "/templates/delete":
            tid = int((form.get("id") or ["0"])[0] or 0)
            t = q("SELECT name FROM templates WHERE id=?", (tid,), one=True)
            if not t:
                return self.redirect("/templates?info=模板不存在")
            n = q("SELECT COUNT(*) c FROM groups WHERE template_id=?", (tid,), one=True)["c"]
            q("UPDATE groups SET template_id=0 WHERE template_id=?", (tid,))
            q("DELETE FROM templates WHERE id=?", (tid,))
            audit(u["username"], "删除模板", target=t["name"], detail="%d 个分组回退全局默认" % n, ip=ip)
            return self.redirect("/templates?info=" + quote("已删除模板 %s" % t["name"]))
        return self._send(404, "not found", "text/plain; charset=utf-8")

    def do_devices(self, p, form, u):
        perm = "approve" if p in ("/devices/approve", "/devices/reject", "/devices/batch-approve") else "token"
        if p == "/devices/group":
            perm = "approve"
        if perm not in PERM.get(u["role"], set()):
            return self._send(403, "forbidden", "text/plain; charset=utf-8")
        ip = client_ip(self)
        did = (form.get("device_id") or [""])[0]
        nm = (form.get("name") or [""])[0].strip()[:32]
        gid = int((form.get("group_id") or ["0"])[0] or 0)
        gname = (q("SELECT name FROM groups WHERE id=?", (gid,), one=True) or {"name": "未分组"})["name"] if gid else "未分组"
        if p == "/devices/approve":
            q("UPDATE devices SET approved=1, state='approved', group_id=?, name=? WHERE device_id=?", (gid, nm, did))
            audit(u["username"], "批准设备", target=did,
                  detail="分组 %s%s" % (gname, (" · 名称 " + nm) if nm else ""), ip=ip)
            return self.redirect("/devices")
        if p == "/devices/batch-approve":
            n = q("SELECT COUNT(*) c FROM devices WHERE approved=0", one=True)["c"]
            q("UPDATE devices SET approved=1, state='approved', group_id=? WHERE approved=0", (gid,))
            audit(u["username"], "批量批准设备", target="%d 台待认证" % n, detail="统一归入分组 %s" % gname, ip=ip)
            return self.redirect("/devices")
        if p == "/devices/group":
            old = q("SELECT name FROM devices WHERE device_id=?", (did,), one=True)
            oldnm = (old["name"] if old else "") or ""
            q("UPDATE devices SET group_id=?, name=? WHERE device_id=?", (gid, nm, did))
            extra = "" if oldnm == nm else (" · 名称 %s→%s" % (oldnm or "(空)", nm or "(空)"))
            audit(u["username"], "调整设备分组", target=did, detail="→ %s%s" % (gname, extra), ip=ip)
            return self.redirect("/devices")
        if p == "/devices/reject":
            q("DELETE FROM devices WHERE device_id=?", (did,))
            audit(u["username"], "拒绝设备", target=did, ip=ip)
            return self.redirect("/devices")
        if p == "/devices/revoke":
            q("UPDATE devices SET token_hash=NULL WHERE device_id=?", (did,))
            audit(u["username"], "吊销设备令牌", target=did, detail="设备需重新注册", ip=ip)
            return self.redirect("/devices")
        return self._send(404, "not found", "text/plain; charset=utf-8")

    def do_dispatch(self, form, u):
        if "dispatch" not in PERM.get(u["role"], set()):
            return self._send(403, "forbidden", "text/plain; charset=utf-8")
        cfg = self.form_cfg(form)
        scope = (form.get("scope") or ["all"])[0]
        gid = int((form.get("group_id") or ["0"])[0] or 0)
        ip = client_ip(self)
        self.set_setting("device_base", json.dumps(cfg, ensure_ascii=False))
        tname = (form.get("tplname") or [""])[0].strip()[:32]
        if tname:
            if q("SELECT 1 FROM templates WHERE name=?", (tname,), one=True):
                q("UPDATE templates SET json=?, updated_at=? WHERE name=?", (json.dumps(cfg, ensure_ascii=False), now(), tname))
            else:
                q("INSERT INTO templates(name,json,updated_at) VALUES(?,?,?)", (tname, json.dumps(cfg, ensure_ascii=False), now()))
            audit(u["username"], "保存模板", target=tname, detail="来自下发页", ip=ip)
        if scope == "group" and gid:
            g = q("SELECT name FROM groups WHERE id=?", (gid,), one=True)
            q("UPDATE groups SET template_id=0 WHERE id=?", (gid,))
            q("UPDATE devices SET cfg_version=cfg_version+1 WHERE group_id=?", (gid,))
            n = q("SELECT COUNT(*) c FROM devices WHERE group_id=?", (gid,), one=True)["c"]
            audit(u["username"], "下发配置", target="分组 %s" % (g["name"] if g else gid),
                  detail="%s · %dfps · %dkbps · 上报 %ds" % (cfg["rtmp"] or "(空)", cfg["fps"], cfg["bitrate_kbps"], cfg["report_sec"]), ip=ip)
            msg = "已下发到分组「%s」的 %d 台设备（清除该分组模板覆盖），下次心跳生效" % ((g["name"] if g else gid), n)
            return self.redirect("/dispatch?info=" + quote(msg))
        q("UPDATE devices SET cfg_version=cfg_version+1")
        cnt = q("SELECT COUNT(*) c FROM devices WHERE approved=1", one=True)["c"]
        audit(u["username"], "下发配置", target="全部设备（全局默认）",
              detail="%s · %dfps · %dkbps · 上报 %ds" % (cfg["rtmp"] or "(空)", cfg["fps"], cfg["bitrate_kbps"], cfg["report_sec"]), ip=ip)
        msg = "已保存全局默认并下发，%d 台设备将在下次心跳（≤%d 秒）内取到" % (cnt, cfg["report_sec"])
        return self.redirect("/dispatch?info=" + quote(msg))

    def do_dispatch_apply(self, form, u):
        if "dispatch" not in PERM.get(u["role"], set()):
            return self._send(403, "forbidden", "text/plain; charset=utf-8")
        ip = client_ip(self)
        gid = int((form.get("group_id") or ["0"])[0] or 0)
        tid = int((form.get("template_id") or ["0"])[0] or 0)
        t = q("SELECT * FROM templates WHERE id=?", (tid,), one=True)
        if not t:
            return self.redirect("/dispatch?info=" + quote("请先选择一个模板（可在「模板」页新建）"))
        js = t["json"] or "{}"
        if gid:
            g = q("SELECT name FROM groups WHERE id=?", (gid,), one=True)
            if not g:
                return self.redirect("/dispatch?info=" + quote("分组不存在"))
            q("UPDATE groups SET template_id=? WHERE id=?", (tid, gid))
            q("DELETE FROM device_cfg WHERE device_id IN (SELECT device_id FROM devices WHERE group_id=?)", (gid,))
            q("UPDATE devices SET cfg_version=cfg_version+1 WHERE group_id=?", (gid,))
            n = q("SELECT COUNT(*) c FROM devices WHERE group_id=?", (gid,), one=True)["c"]
            audit(u["username"], "一键下发模板", target="分组 %s" % g["name"],
                  detail="模板 %s · %d 台设备 · 设为该组默认" % (t["name"], n), ip=ip)
            msg = "已把模板「%s」设为分组「%s」的默认模板，%d 台设备下次心跳内生效" % (t["name"], g["name"], n)
            return self.redirect("/dispatch?info=" + quote(msg))
        ids = [r["device_id"] for r in q("SELECT device_id FROM devices WHERE approved=1")]
        for did in ids:
            q("INSERT INTO device_cfg(device_id,json,version,updated_at) VALUES(?,?,1,?) "
              "ON CONFLICT(device_id) DO UPDATE SET json=excluded.json, version=device_cfg.version+1, "
              "updated_at=excluded.updated_at", (did, js, now()))
        q("UPDATE devices SET cfg_version=cfg_version+1 WHERE approved=1")
        audit(u["username"], "一键下发模板", target="全部已批准设备",
              detail="模板 %s · %d 台设备 · 逐台覆盖" % (t["name"], len(ids)), ip=ip)
        msg = "已把模板「%s」逐台下发到 %d 台已批准设备，下次心跳内生效" % (t["name"], len(ids))
        return self.redirect("/dispatch?info=" + quote(msg))

    def page_me(self):
        u = self.require("view")
        if not u:
            return
        banner = ('<div class="err"><span>⚠</span><span>当前为初始密码，请立即修改。</span></div>'
                  if u["must_change"] else "")
        body = tpl("me.html", {"USERMENU": self.umenu(u), "NAV": "".join(nav_for(u["role"])),
                               "CSRF": u["csrf"], "BANNER": banner,
                               "ROLE": ROLES.get(u["role"], u["role"])})
        return self._send(200, body)

    # ---- 用户管理 ----
    def do_users(self, p, form, u):
        if "users" not in PERM.get(u["role"], set()):
            return self._send(403, "forbidden", "text/plain; charset=utf-8")
        ip = client_ip(self)
        if p == "/users/create":
            name = (form.get("username") or [""])[0].strip()
            role = (form.get("role") or ["viewer"])[0]
            pw = (form.get("password") or [""])[0] or strong_pw(12)
            if role not in ROLES:
                role = "viewer"
            if not re.fullmatch(r"[A-Za-z0-9_.-]{2,32}", name or ""):
                return self.redirect("/users?info=" + "账号需 2–32 位字母数字_ . -")
            if q("SELECT 1 FROM users WHERE username=?", (name,), one=True):
                return self.redirect("/users?info=" + "账号已存在：" + name)
            q("INSERT INTO users(username,pass_hash,role,active,must_change,created_at) VALUES(?,?,?,1,1,?)",
              (name, scrypt_hash(pw), role, now()))
            audit(u["username"], "创建用户", target=name, detail="角色 %s" % ROLES[role], ip=ip)
            return self.redirect("/users?info=" + "已创建 %s（%s），初始密码：%s（首次登录需改密）" % (name, ROLES[role], pw))
        if p == "/users/role":
            uid = int((form.get("id") or ["0"])[0] or 0)
            role = (form.get("role") or ["viewer"])[0]
            row = q("SELECT username FROM users WHERE id=?", (uid,), one=True)
            if not row or role not in ROLES:
                return self.redirect("/users?info=参数错误")
            q("UPDATE users SET role=? WHERE id=?", (role, uid))
            audit(u["username"], "修改角色", target=row["username"], detail="→ %s" % ROLES[role], ip=ip)
            return self.redirect("/users?info=已更新 %s 的角色为 %s" % (row["username"], ROLES[role]))
        if p == "/users/resetpw":
            uid = int((form.get("id") or ["0"])[0] or 0)
            row = q("SELECT username FROM users WHERE id=?", (uid,), one=True)
            if not row:
                return self.redirect("/users?info=用户不存在")
            pw = strong_pw(12)
            q("UPDATE users SET pass_hash=?, must_change=1 WHERE id=?", (scrypt_hash(pw), uid))
            q("DELETE FROM sessions WHERE uid=?", (uid,))
            audit(u["username"], "重置密码", target=row["username"], detail="该用户所有会话已失效", ip=ip)
            return self.redirect("/users?info=" + "已重置 %s 的密码：%s" % (row["username"], pw))
        if p == "/users/toggle":
            uid = int((form.get("id") or ["0"])[0] or 0)
            row = q("SELECT username, active FROM users WHERE id=?", (uid,), one=True)
            if not row:
                return self.redirect("/users?info=用户不存在")
            if row["username"] == u["username"]:
                return self.redirect("/users?info=不能停用自己")
            new = 0 if row["active"] else 1
            q("UPDATE users SET active=? WHERE id=?", (new, uid))
            if not new:
                q("DELETE FROM sessions WHERE uid=?", (uid,))
            audit(u["username"], "启用用户" if new else "停用用户", target=row["username"], ip=ip)
            return self.redirect("/users?info=已%s %s" % ("启用" if new else "停用", row["username"]))
        return self._send(404, "not found", "text/plain; charset=utf-8")

    def do_password(self, form, u):
        old = (form.get("old") or [""])[0]
        new = (form.get("new") or [""])[0]
        new2 = (form.get("new2") or [""])[0]
        row = q("SELECT * FROM users WHERE id=?", (u["uid"],), one=True)
        if not scrypt_verify(old, row["pass_hash"]):
            audit(u["username"], "修改密码", result="失败", detail="原密码错误", ip=client_ip(self))
            return self._send(400, tpl("me.html", {"USERMENU": self.umenu(u), "NAV": "".join(nav_for(u["role"])),
                                                   "CSRF": u["csrf"], "BANNER": '<div class="err"><span>⚠</span><span>原密码不正确</span></div>',
                                                   "ROLE": ROLES.get(u["role"], u["role"])}))
        if len(new) < 8 or new != new2:
            return self._send(400, tpl("me.html", {"USERMENU": self.umenu(u), "NAV": "".join(nav_for(u["role"])),
                                                   "CSRF": u["csrf"], "BANNER": '<div class="err"><span>⚠</span><span>新密码至少 8 位且两次输入一致</span></div>',
                                                   "ROLE": ROLES.get(u["role"], u["role"])}))
        q("UPDATE users SET pass_hash=?, must_change=0 WHERE id=?", (scrypt_hash(new), u["uid"]))
        q("DELETE FROM sessions WHERE uid=? AND sid_hash!=?", (u["uid"], u["sid_hash"]))
        audit(u["username"], "修改密码", detail="其他设备会话已失效", ip=client_ip(self))
        return self.redirect("/?ok=1")

def client_ip(handler):
    h = handler.headers
    return (h.get("CF-Connecting-IP") or (h.get("X-Forwarded-For") or "").split(",")[0].strip()
            or (handler.client_address[0] if handler.client_address else ""))

def main():
    init_db()
    q("DELETE FROM sessions WHERE expires_at<?", (now(),))
    srv = ThreadingHTTPServer(("0.0.0.0", PORT), H)
    srv.daemon_threads = True
    print("[fleet] listening on :%d  db=%s" % (PORT, DB), flush=True)
    srv.serve_forever()

if __name__ == "__main__":
    main()
