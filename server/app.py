#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""手机集群看板 · 登录与权限服务（仅标准库）"""
import atexit, base64, hashlib, hmac, html, http.client, ipaddress, json, os, queue, re, secrets, shutil, socket, sqlite3, sys, threading, time, urllib.error
try:
    import pymysql
    import pymysql.cursors
    from pymysql.err import OperationalError as _MyOperationalError, IntegrityError as _MyIntegrityError
except Exception:  # pragma: no cover - SQLite fallback mode (legacy)
    pymysql = None
    _MyOperationalError = _MyIntegrityError = Exception
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse, quote, urlencode

ROOT = os.path.dirname(os.path.abspath(__file__))
TPL = os.path.join(ROOT, "templates")
VENDOR = os.path.join(ROOT, "vendor")  # 内置纯 Python 库（segno，BSD-3-Clause，见 vendor/segno/LICENSE）
DATA = os.environ.get("DATA_DIR", "/data")
DB = os.path.join(DATA, "fleet.db")
# ---- 数据库后端（MySQL/MariaDB 为主，SQLite 仅作旧数据迁移/回滚备用）----
DB_BACKEND = (os.environ.get("FLEET_DB_BACKEND") or "mysql").strip().lower()
MYSQL_HOST = os.environ.get("FLEET_MYSQL_HOST", "192.168.0.79")
MYSQL_PORT = int(os.environ.get("FLEET_MYSQL_PORT", "3306") or "3306")
MYSQL_DB = os.environ.get("FLEET_MYSQL_DB", "screenpush")
MYSQL_USER = os.environ.get("FLEET_MYSQL_USER", "safone")
MYSQL_PASSWORD = os.environ.get("FLEET_MYSQL_PASSWORD", "")
MYSQL_CHARSET = os.environ.get("FLEET_MYSQL_CHARSET", "utf8mb4")
PORT = int(os.environ.get("PORT", "8093"))
COOKIE = "__Host-fleet"
COOKIE_LOCAL = "fleet"  # 明文 HTTP（局域网直连）用的会话 Cookie 名：__Host- 前缀要求 Secure，http 下浏览器会拒收
LOCK_FAILS = 5
LOCK_WINDOW = 900  # README：15 分钟内连续 5 次失败即锁定 15 分钟
LOCK_SECS = 900
TTL_REMEMBER = 7 * 86400
TTL_NORMAL = 12 * 3600
# 设备 name（显示为「ADB 序列号」）的最大长度：页面 maxlength / REST / MCP 写入统一口径
NAME_MAX = 32
ROLES = {"admin": "管理员", "operator": "运维", "viewer": "只读"}
PERM = {
    "admin": {"view", "dispatch", "approve", "users", "audit", "token"},
    "operator": {"view", "dispatch", "approve", "audit"},
    "viewer": {"view"},
}

# 导航唯一口径：label / href / 需要的权限。nav_html 从这里生成。
NAV_ITEMS = (
    ("负载总览", "/", "view"),
    ("设备", "/devices", "view"),
    ("分组", "/groups", "view"),
    ("模板", "/templates", "view"),
    ("下发", "/dispatch", "dispatch"),
    ("操作日志", "/audit", "audit"),
    ("用户与角色", "/users", "users"),
    ("MCP 接入", "/mcp", "view"),
    ("移动", "/m", "view"),
)


def _strip_flash(path):
    """去掉 URL 里的旧 info/err 提示参数，避免旧提示（尤其旧 err）遮住新提示。"""
    pu = urlparse(path or "")
    if not pu.query:
        return path or "/"
    qsd = parse_qs(pu.query, keep_blank_values=True)
    if not any(k in qsd for k in ("info", "err", "undo", "undo_did", "undo_kinds")):
        return path
    qsd.pop("info", None)
    qsd.pop("err", None)
    qsd.pop("undo", None)
    qsd.pop("undo_did", None)
    qsd.pop("undo_kinds", None)
    flat = [(k, v) for k, vs in qsd.items() for v in vs]
    return (pu.path or "/") + ("?" + urlencode(flat) if flat else "")


def _with_flash(path, key, msg):
    """在 back 路径上设置统一提示参数：先剥离旧 info/err，再写入新 key=msg。"""
    base = _strip_flash(path)
    sep = "&" if "?" in base else "?"
    return base + sep + urlencode({key: msg})


def _drop_query_param(path, key):
    """去掉 URL 查询串里的某个参数（主题切换的 next 不携带一次性 ?secret=）。"""
    pu = urlparse(path or "")
    if not pu.query:
        return path or "/"
    qsd = parse_qs(pu.query, keep_blank_values=True)
    if key not in qsd:
        return path
    qsd.pop(key, None)
    flat = [(k, v) for k, vs in qsd.items() for v in vs]
    return (pu.path or "/") + ("?" + urlencode(flat) if flat else "")


# ---------- 配色主题（右上角切换；Cookie 持久化） ----------
THEME_COOKIE = "fleet_theme"
LOGIN_CSRF_COOKIE = "fleet_lcsrf"
THEMES = [
    {"id": "obsidian", "name": "墨金", "desc": "炭墨 · 琥珀", "dot": "#e2aa5c", "vars": {
        "bg": "#0c0c0d", "panel": "#151517", "panel2": "#101012", "line": "#2b2b31", "line2": "#1f1f24",
        "fg": "#f0ede7", "dim": "#a9a39a", "dim2": "#837e76", "ok": "#6ec28c", "warn": "#dda848",
        "bad": "#e97064", "acc": "#e2aa5c"}},
    {"id": "navy", "name": "深海蓝", "desc": "午夜 · 天青", "dot": "#66b3ff", "vars": {
        "bg": "#07111c", "panel": "#0d1a2c", "panel2": "#091524", "line": "#1c3149", "line2": "#13253a",
        "fg": "#e8eff8", "dim": "#93a8c0", "dim2": "#6d849c", "ok": "#50c57a", "warn": "#dca84e",
        "bad": "#ef6f68", "acc": "#66b3ff"}},
    {"id": "forest", "name": "松石绿", "desc": "墨绿 · 松石", "dot": "#5ed0a4", "vars": {
        "bg": "#07140f", "panel": "#0d2019", "panel2": "#0a1914", "line": "#1b3c30", "line2": "#132b23",
        "fg": "#e8f1eb", "dim": "#8fae9e", "dim2": "#6c8b7d", "ok": "#63c684", "warn": "#d9ab52",
        "bad": "#ee6c66", "acc": "#5ed0a4"}},
    {"id": "plum", "name": "暮光紫", "desc": "紫夜 · 丁香", "dot": "#bba3ff", "vars": {
        "bg": "#0d0a17", "panel": "#171226", "panel2": "#120e1e", "line": "#2f2647", "line2": "#231b37",
        "fg": "#eeeaf8", "dim": "#a9a1c0", "dim2": "#827b99", "ok": "#6cc48f", "warn": "#d9aa5c",
        "bad": "#ee6c74", "acc": "#bba3ff"}},
    {"id": "rose", "name": "玫瑰", "desc": "暗玫 · 蔷薇", "dot": "#f092ae", "vars": {
        "bg": "#130b11", "panel": "#1e131b", "panel2": "#180e15", "line": "#3d2633", "line2": "#2c1b26",
        "fg": "#f3e9ef", "dim": "#b39ba9", "dim2": "#8f7a86", "ok": "#70c08c", "warn": "#d8a557",
        "bad": "#f16f6b", "acc": "#f092ae"}},
    {"id": "aurora", "name": "极光", "desc": "深靛 · 极光青", "dot": "#5ed8c8", "vars": {
        "bg": "#061217", "panel": "#0b1f26", "panel2": "#081920", "line": "#1c3943", "line2": "#132a32",
        "fg": "#e7f2f2", "dim": "#8fa9ab", "dim2": "#71898c", "ok": "#5ec588", "warn": "#dcb25a",
        "bad": "#ef6f6b", "acc": "#5ed8c8"}},
    {"id": "graphite", "name": "石墨", "desc": "石墨 · 银蓝", "dot": "#8fb8dd", "vars": {
        "bg": "#0b0c0e", "panel": "#14161a", "panel2": "#0f1114", "line": "#292e35", "line2": "#1c2025",
        "fg": "#eef1f4", "dim": "#9aa4b0", "dim2": "#76818c", "ok": "#62c38b", "warn": "#d6aa58",
        "bad": "#ec6d69", "acc": "#8fb8dd"}},
    {"id": "sunset", "name": "霞光", "desc": "暮色 · 橙红", "dot": "#f0885f", "vars": {
        "bg": "#120c0a", "panel": "#1d1411", "panel2": "#170f0d", "line": "#3b2820", "line2": "#2b1d17",
        "fg": "#f3ebe6", "dim": "#b39d93", "dim2": "#8e7c75", "ok": "#70c08d", "warn": "#d9aa58",
        "bad": "#f06f66", "acc": "#f0885f"}},
    {"id": "paper", "name": "晨雾", "desc": "暖纸 · 陶土", "dot": "#92592e", "scheme": "light", "vars": {
        "bg": "#f3efe7", "panel": "#fffdf8", "panel2": "#ece5da", "line": "#d8cfc1", "line2": "#e9e2d6",
        "fg": "#28231e", "dim": "#6b6255", "dim2": "#6e655a", "ok": "#2d734d", "warn": "#8c5d15",
        "bad": "#b04238", "acc": "#92592e"}},
    {"id": "mist", "name": "海盐", "desc": "雾蓝 · 海盐", "dot": "#356f88", "scheme": "light", "vars": {
        "bg": "#edf2f4", "panel": "#ffffff", "panel2": "#e2eaee", "line": "#c8d6de", "line2": "#dce6ec",
        "fg": "#1e2a31", "dim": "#5c6b75", "dim2": "#5e6a72", "ok": "#2d7557", "warn": "#8a611e",
        "bad": "#af473d", "acc": "#356f88"}},
]
THEME_BY_ID = {t["id"]: t for t in THEMES}
DEFAULT_THEME = "mist"

THEME_PICKER_CSS = """
.themepick{position:relative;margin-left:2px;font:11.5px var(--mono);color:var(--dim);z-index:50}
.themepick>summary{list-style:none;display:inline-flex;align-items:center;gap:6px;padding:5px 9px;border:1px solid var(--line);border-radius:7px;background:var(--panel2);color:var(--dim);cursor:pointer;white-space:nowrap;transition:border-color .15s,color .15s}
.themepick>summary::-webkit-details-marker{display:none}
.themepick>summary:hover,.themepick[open]>summary{color:var(--fg);border-color:var(--acc)}
.themepick .sw{width:11px;height:11px;border-radius:50%;display:inline-block;flex:0 0 auto;border:1px solid rgba(255,255,255,.2)}
.themepick .tp-menu{position:absolute;right:0;top:calc(100% + 7px);min-width:300px;z-index:200;background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:6px;display:grid;grid-template-columns:1fr 1fr;gap:2px;box-shadow:0 16px 38px rgba(0,0,0,.45)}
.themepick .tp-hd{grid-column:1 / -1;font-size:10px;color:var(--dim2);letter-spacing:.08em;padding:4px 8px 6px}
.themepick .tp-menu a{display:flex;align-items:center;gap:6px;padding:7px 6px;border-radius:7px;color:var(--dim);text-decoration:none;font-size:11.5px;white-space:nowrap}
.themepick .tp-menu a:hover{color:var(--fg);background:var(--panel2)}
.themepick .tp-menu a.on{color:var(--fg);background:color-mix(in srgb,var(--acc) 14%,var(--panel))}
.themepick .tp-menu a i{width:11px;height:11px;border-radius:50%;flex:0 0 auto;border:1px solid rgba(255,255,255,.22)}
.themepick .tp-menu a small{font-size:10px;color:var(--dim2);margin-left:2px}
.themepick .tp-menu a .ck{margin-left:auto;color:var(--acc);font-size:11px}
.themepick.floating{position:fixed;top:14px;right:16px;margin:0;z-index:100}
@media (max-width:820px){.themepick .tp-menu a small{display:none}}
"""

FAVICON_LINK = '<link rel="icon" href="data:image/svg+xml;base64,PHN2ZyB4bWxucz0iaHR0cDovL3d3dy53My5vcmcvMjAwMC9zdmciIHZpZXdCb3g9IjAgMCA2NCA2NCI+PHJlY3Qgd2lkdGg9IjY0IiBoZWlnaHQ9IjY0IiByeD0iMTQiIGZpbGw9IiMwYzBjMGQiLz48cmVjdCB4PSIxMSIgeT0iMTQiIHdpZHRoPSIxNSIgaGVpZ2h0PSIzNiIgcng9IjQiIGZpbGw9IiNlMmFhNWMiLz48cmVjdCB4PSIyOSIgeT0iMjEiIHdpZHRoPSIxNCIgaGVpZ2h0PSIyOSIgcng9IjQiIGZpbGw9IiNhMDdhNGYiLz48cmVjdCB4PSI0NiIgeT0iMjciIHdpZHRoPSI5IiBoZWlnaHQ9IjIzIiByeD0iNCIgZmlsbD0iIzViNTE0NiIvPjwvc3ZnPg==">'

THEME_CHROME_CSS = """
/* ===== 全站视觉层：柔光背景、玻璃顶栏、卡片层次、统一交互（在所有页面样式之后注入，统一覆盖） ===== */
html{scroll-behavior:smooth}
body{
  background-color:var(--bg);
  background-image:
    radial-gradient(1100px 620px at 84% -8%, color-mix(in srgb,var(--acc) 11%, transparent) 0%, transparent 64%),
    radial-gradient(760px 480px at -6% 2%, color-mix(in srgb,var(--acc) 5%, transparent) 0%, transparent 60%),
    linear-gradient(180deg, color-mix(in srgb,var(--fg) 2.2%, transparent), transparent 340px);
  background-attachment:fixed;
  font:13.5px/1.6 -apple-system,"Segoe UI","Microsoft YaHei",sans-serif;
  -webkit-font-smoothing:antialiased;
  text-rendering:optimizeLegibility;
}
::selection{background:color-mix(in srgb,var(--acc) 36%, transparent);color:var(--fg)}
a{transition:color .15s ease,opacity .15s ease}
header{
  backdrop-filter:blur(16px) saturate(130%);
  box-shadow:0 1px 0 color-mix(in srgb,var(--fg) 5%, transparent), 0 18px 36px -32px #000;
}
header h1::before{
  content:"";display:inline-block;width:7px;height:7px;border-radius:50%;background:var(--acc);
  box-shadow:0 0 0 3px color-mix(in srgb,var(--acc) 18%, transparent);
  margin-right:9px;vertical-align:1px;
}
.tabs{background:color-mix(in srgb,var(--bg) 86%, transparent);backdrop-filter:blur(10px);gap:2px}
.tab{border-radius:8px 8px 0 0;transition:color .15s ease,background .15s ease,border-color .15s ease}
.tab:hover{background:color-mix(in srgb,var(--acc) 8%, transparent)}
.tab.on{background:linear-gradient(180deg,transparent 30%,color-mix(in srgb,var(--acc) 11%, transparent))}
.card{
  border-radius:12px;
  box-shadow:inset 0 1px 0 color-mix(in srgb,var(--fg) 4%, transparent), 0 20px 46px -38px #000;
}
.card>h2{background:linear-gradient(180deg,color-mix(in srgb,var(--fg) 3.2%, transparent),transparent)}
.kpi{
  border-radius:12px;
  box-shadow:inset 0 1px 0 color-mix(in srgb,var(--fg) 4%, transparent), 0 16px 36px -32px #000;
}
.chip{
  border-radius:8px;
  background:linear-gradient(180deg,color-mix(in srgb,var(--fg) 3%, transparent),transparent),var(--panel2);
}
.pill{border-radius:999px;padding:3px 9px}
input[type=text],input[type=password],select,textarea{transition:border-color .15s ease,box-shadow .15s ease,background-color .15s ease}
input[type=text]:hover,input[type=password]:hover,select:hover,textarea:hover{border-color:color-mix(in srgb,var(--acc) 32%, var(--line))}
button{
  box-shadow:inset 0 1px 0 color-mix(in srgb,var(--fg) 6%, transparent);
  transition:background .15s ease,border-color .15s ease,color .15s ease,box-shadow .15s ease;
}
button.primary{
  background:linear-gradient(180deg,color-mix(in srgb,var(--acc) 34%, var(--bg)),color-mix(in srgb,var(--acc) 23%, var(--bg)));
  color:color-mix(in srgb,var(--fg) 88%, var(--acc) 12%);
  box-shadow:inset 0 1px 0 color-mix(in srgb,var(--fg) 10%, transparent), 0 8px 20px -14px var(--acc);
}
button.primary:hover{background:linear-gradient(180deg,color-mix(in srgb,var(--acc) 42%, var(--bg)),color-mix(in srgb,var(--acc) 30%, var(--bg)))}
tr,td,th,input,select,button,.tab,.card,.kpi,.chip,.pill,.themepick>summary{transition:background-color .15s ease,border-color .15s ease,color .15s ease,box-shadow .15s ease}
tbody tr:hover td{background:color-mix(in srgb,var(--acc) 13%, var(--bg))}
:focus-visible{outline:2px solid color-mix(in srgb,var(--acc) 70%, transparent);outline-offset:2px}
::-webkit-scrollbar{width:10px;height:10px}
::-webkit-scrollbar-track{background:transparent}
::-webkit-scrollbar-thumb{background:color-mix(in srgb,var(--dim2) 35%, var(--bg));border:2px solid var(--bg);border-radius:99px}
::-webkit-scrollbar-thumb:hover{background:color-mix(in srgb,var(--dim2) 55%, var(--bg))}
main{animation:spf-in .28s cubic-bezier(.22,.8,.32,1) both}
@keyframes spf-in{from{opacity:0}to{opacity:1}}
@media (prefers-reduced-motion: reduce){*,*::before,*::after{animation:none!important;transition:none!important;scroll-behavior:auto!important}}
input[type=checkbox],input[type=radio]{accent-color:var(--acc)}
::placeholder{color:color-mix(in srgb,var(--dim2) 80%, transparent);opacity:1}
select option{background:var(--panel);color:var(--fg)}
@media (prefers-reduced-motion: no-preference){
  @keyframes spf-breathe{0%,100%{opacity:.72;transform:scale(1)}50%{opacity:1;transform:scale(1.12)}}
  @keyframes spf-pulse{0%,100%{box-shadow:0 0 0 0 color-mix(in srgb,var(--ok) 34%,transparent)}50%{box-shadow:0 0 0 4px transparent}}
  @keyframes spf-rise{from{opacity:0;transform:translateY(6px)}to{opacity:1;transform:none}}
  @keyframes spf-bar{from{width:0}}
  @keyframes spf-shine{from{left:-55%}to{left:125%}}
  @keyframes spf-edge{from{background-position:180% 0}to{background-position:-80% 0}}
  @keyframes spf-glow{0%,100%{box-shadow:inset 0 1px 0 color-mix(in srgb,var(--fg) 10%,transparent),0 8px 20px -14px var(--acc)}50%{box-shadow:inset 0 1px 0 color-mix(in srgb,var(--fg) 12%,transparent),0 8px 24px -12px var(--acc),0 0 22px -10px color-mix(in srgb,var(--acc) 75%,transparent)}}
  @keyframes spf-row{from{opacity:0;transform:translateY(4px)}to{opacity:1;transform:none}}
  header h1::before{animation:spf-breathe 4.2s ease-in-out infinite}
  .st.on .dot,.dot.ok{animation:spf-pulse 2.2s ease-out infinite}
  .kpis>.kpi{animation:spf-rise .42s cubic-bezier(.22,1,.36,1) both}
  .kpis>.kpi:nth-child(2){animation-delay:.04s}
  .kpis>.kpi:nth-child(3){animation-delay:.08s}
  .kpis>.kpi:nth-child(4){animation-delay:.12s}
  .kpis>.kpi:nth-child(5){animation-delay:.16s}
  .bar i{animation:spf-bar .7s cubic-bezier(.22,1,.36,1) both}
  .ac,.gcard,.tcard{transition:transform .16s ease,box-shadow .16s ease,border-color .16s ease,background-color .16s ease}
  .ac:hover,.gcard:hover,.tcard:hover{transform:translateY(-2px);box-shadow:0 10px 24px -18px color-mix(in srgb,var(--acc) 45%,transparent)}
  button{transition:background .15s ease,border-color .15s ease,color .15s ease,box-shadow .15s ease,transform .12s ease}
  button:hover{transform:translateY(-1px)}
  button:active{transform:translateY(1px) scale(.985)}
  button.primary{position:relative;overflow:hidden}
  button.primary{animation:spf-glow 3.2s ease-in-out infinite}
  button.primary::after{content:"";position:absolute;top:0;bottom:0;left:-55%;width:36%;pointer-events:none;transform:skewX(-18deg);background:linear-gradient(90deg,transparent,color-mix(in srgb,var(--fg) 16%,transparent),transparent);opacity:0}
  button.primary:hover::after{opacity:1;animation:spf-shine .7s ease}
  .kpi,.ac,.gcard,.tcard{position:relative}
  .kpi::after,.ac::after,.gcard::after,.tcard::after{content:"";position:absolute;inset:0;padding:1px;border-radius:inherit;pointer-events:none;background:linear-gradient(110deg,transparent 35%,color-mix(in srgb,var(--acc) 58%,transparent) 48%,transparent 61%) 180% 0/220% 100% no-repeat;-webkit-mask:linear-gradient(#000 0 0) content-box,linear-gradient(#000 0 0);-webkit-mask-composite:xor;mask-composite:exclude;opacity:.34;animation:spf-edge 5.5s linear infinite}
  .ac:hover::after,.gcard:hover::after,.tcard:hover::after{opacity:.8}
  /* 只有前 8 行放入场动画：其余行必须默认可见（v1 把整表都挂在 opacity:0 上，动画没跑完就是一片空白） */
  table tbody tr:nth-child(-n+8){animation:spf-row .3s cubic-bezier(.22,1,.36,1) both}
  table tbody tr:nth-child(1){animation-delay:.03s}
  table tbody tr:nth-child(2){animation-delay:.065s}
  table tbody tr:nth-child(3){animation-delay:.1s}
  table tbody tr:nth-child(4){animation-delay:.135s}
  table tbody tr:nth-child(5){animation-delay:.17s}
  table tbody tr:nth-child(6){animation-delay:.205s}
  table tbody tr:nth-child(7){animation-delay:.24s}
  table tbody tr:nth-child(8){animation-delay:.275s}
}
"""


def theme_id_from_cookie(header):
    for part in (header or "").split(";"):
        k, sep, v = part.strip().partition("=")
        if sep and k.strip() == THEME_COOKIE:
            v = v.strip()
            if v in THEME_BY_ID:
                return v
    return DEFAULT_THEME

def theme_picker_html(tid, path):
    cur = THEME_BY_ID.get(tid) or THEME_BY_ID[DEFAULT_THEME]
    nxt = _drop_query_param(path or "/", "secret")
    if not nxt.startswith("/") or nxt.startswith("//"):
        nxt = "/"
    links = []
    seen_light = False
    for t in THEMES:
        if t.get("scheme") == "light" and not seen_light:
            links.append('<div class="tp-hd">浅色主题</div>')
            seen_light = True
        on = t["id"] == cur["id"]
        href = "/theme?t=%s&next=%s" % (t["id"], quote(nxt, safe=""))
        sw = "background:linear-gradient(135deg,%s 0 55%%,%s 55%% 100%%)" % (t["dot"], t["vars"]["panel"])
        links.append(
            '<a class="%s" href="%s"><i style="%s"></i>%s<small>%s</small>%s</a>' % (
                "on" if on else "", html.escape(href), sw, html.escape(t["name"]),
                html.escape(t["desc"]), '<span class="ck">✓</span>' if on else ""))
    swc = "background:linear-gradient(135deg,%s 0 55%%,%s 55%% 100%%)" % (cur["dot"], cur["vars"]["panel"])
    return ('<details class="themepick" title="切换界面配色"><summary aria-label="切换界面配色">'
            '<span class="sw" style="%s"></span>配色</summary>'
            '<div class="tp-menu"><div class="tp-hd">深色主题</div>%s</div></details>'
            % (swc, "".join(links)))

def theme_apply(body, tid, path):
    if not isinstance(body, str) or "<html" not in body:
        return body
    path = _drop_query_param(path or "/", "secret")
    cur = THEME_BY_ID.get(tid) or THEME_BY_ID[DEFAULT_THEME]
    css = (":root{" + ";".join("--%s:%s" % (k, v) for k, v in cur["vars"].items())
           + ";color-scheme:" + (cur.get("scheme") or "dark") + "}")
    _meta = '<meta name="theme-color" content="%s">' % cur["vars"].get("bg", "#0c0c0d")
    style = (FAVICON_LINK + _meta + '<style id="theme-def">' + css + THEME_PICKER_CSS + THEME_CHROME_CSS + "</style>")
    if "</head>" in body:
        body = body.replace("</head>", style + "</head>", 1)
    picker = theme_picker_html(cur["id"], path)
    if "</header>" in body:
        return body.replace("</header>", picker + "</header>", 1)
    # 登录 / 拒绝页没有 header：右上角浮动
    m = re.search(r"<body([^>]*)>", body, flags=re.I)
    if m:
        return body[:m.end()] + picker.replace('class="themepick"', 'class="themepick floating"', 1) + body[m.end():]
    return body

# ---------- 工具 ----------
_SCRYPT_SEM = threading.BoundedSemaphore(4)  # 限制并发的 scrypt 计算（每个约 32MB，防止匿名并发打 OOM）

_ONCE_SECRETS = {}
_ONCE_LOCK = threading.Lock()
_DL_FAILS = {}
_DL_LOCK = threading.Lock()
_REG_FAILS = {}
_REG_LOCK = threading.Lock()
_REPORT_BAD = {}          # /api/v1/report 无效令牌计数：ip -> [次数, 窗口截止]
_REPORT_BAD_LOCK = threading.Lock()
_CONFIG_BAD = {}          # /api/v1/config 无效令牌计数：同款 per-IP 限速，独立计数桶
_CONFIG_BAD_LOCK = threading.Lock()
_MCP_BAD = {}             # MCP 接口（/api/v1/mcp/* 与 /mcp-rpc）无效令牌计数：独立桶，不影响 report/config
_MCP_BAD_LOCK = threading.Lock()
_MCP_WRITE = {}           # /mcp-rpc 写工具 per-IP 简单节流：ip -> [次数, 窗口截止]
_MCP_WRITE_LOCK = threading.Lock()
_MCP_WRITE_MAX = 60
_MCP_WRITE_WIN = 60
_BAD_TOKEN_MAX = 20
_BAD_TOKEN_WIN = 900
_LOGIN_FAILS = {}         # 登录接口 per-IP 总失败计数：ip -> [次数, 窗口截止]
_LOGIN_FAILS_LOCK = threading.Lock()
_LOGIN_FAILS_MAX = 30
_LOGIN_FAILS_WIN = 900    # 15 分钟窗口
_FAKE_HASH = None         # 用户不存在时用的假 scrypt hash（惰性生成，消除时序枚举）
_FAKE_HASH_LOCK = threading.Lock()
_ATTEMPT_PRUNE_LAST = [0]
_ATTEMPT_PRUNE_LOCK = threading.Lock()
_APK_SHA_CACHE = {}       # push.apk 的 SHA-256 缓存：fp -> [(mtime_ns, size), hex]
_APK_SHA_LOCK = threading.Lock()
_HIST_PURGE_LAST = [0]
_HIST_PURGE_LOCK = threading.Lock()
_TREND_CACHE = {}         # 只缓存聚合后的 48 桶序列（小对象），不存原始 24h rows
_TREND_CACHE_LOCK = threading.Lock()
_TREND_CACHE_TTL = 45
_TREND_CACHE_MAX = 8
_LAST_BACKUP = [0]
_BACKUP_LOCK = threading.Lock()   # _LAST_BACKUP 的判断/占位/成功时间都在这把锁内
_BACKUP_BUSY = [False]
_BACKUP_PUBLISH_LOCK = threading.RLock()
_BACKUP_PRUNE_LOCK = _BACKUP_PUBLISH_LOCK
_MAINT_STARTED = {"on": False}
_MAINT_TLOCK = threading.Lock()
_MAINT_STATE = {"last": 0, "ticks": 0}
MAINT_TICK = 60                      # 维护线程轮询间隔（秒）；只做到期判断
HISTORY_KEEP_DAYS = 7                # device_history 保留期（由维护线程检查）
AUDIT_KEEP_DAYS = 180

def _once_put(kind, username, role_label, pwd):
    """一次性密码展示 token：只把随机 token 放 URL，密码短暂留在服务端内存。"""
    tok = secrets.token_urlsafe(18)
    t = now()
    with _ONCE_LOCK:
        for k, v in list(_ONCE_SECRETS.items()):
            if v[4] <= t:
                _ONCE_SECRETS.pop(k, None)
        _ONCE_SECRETS[tok] = (kind, username, role_label, pwd, t + 300)
    return tok

def _once_take(tok):
    with _ONCE_LOCK:
        return _ONCE_SECRETS.pop(tok, None)

def _dl_rate(ip, bad=False, reset=False):
    """APK 下载码失败限速：同一 IP 15 分钟内最多 20 次失败。返回 True 表示已封顶。"""
    t = now()
    with _DL_LOCK:
        if reset:
            _DL_FAILS.pop(ip, None)
            return False
        rec = _DL_FAILS.get(ip)
        if rec and rec[1] > t:
            if bad:
                rec[0] += 1
            return rec[0] >= 20
        if bad:
            _DL_FAILS[ip] = [1, t + 900]
            return False
        if len(_DL_FAILS) > 2000:
            for k in [k for k, v in _DL_FAILS.items() if v[1] <= t]:
                _DL_FAILS.pop(k, None)
        return False

def _reg_rate(ip, bad=False, reset=False):
    """设备注册接口限速：同一 IP 15 分钟内最多 20 次注册密钥错误（防止拿错密钥刷）。"""
    t = now()
    with _REG_LOCK:
        if reset:
            _REG_FAILS.pop(ip, None)
            return False
        rec = _REG_FAILS.get(ip)
        if rec and rec[1] > t:
            if bad:
                rec[0] += 1
            return rec[0] >= 20
        if bad:
            _REG_FAILS[ip] = [1, t + 900]
            if len(_REG_FAILS) > 2000:
                for k in [k for k, v in _REG_FAILS.items() if v[1] <= t]:
                    _REG_FAILS.pop(k, None)
            return False
        return False

def _bad_token_hit(store, lock, ip):
    """无效设备令牌计数（/api/v1/report 与 /api/v1/config 共用）：返回 (是否已超阈值, 距窗口结束秒数)。"""
    t = now()
    with lock:
        rec = store.get(ip)
        if not rec or rec[1] <= t:
            rec = [0, t + _BAD_TOKEN_WIN]
            store[ip] = rec
            if len(store) > 2000:
                for k in [k for k, v in store.items() if v[1] <= t]:
                    store.pop(k, None)
        rec[0] += 1
        return rec[0] > _BAD_TOKEN_MAX, max(1, rec[1] - t)

def _report_bad_hit(ip):
    return _bad_token_hit(_REPORT_BAD, _REPORT_BAD_LOCK, ip)

def _config_bad_hit(ip):
    return _bad_token_hit(_CONFIG_BAD, _CONFIG_BAD_LOCK, ip)

def _mcp_bad_hit(ip):
    """MCP 鉴权失败记录（独立计数桶）；返回 (是否已超阈值, 距窗口结束秒数)。"""
    return _bad_token_hit(_MCP_BAD, _MCP_BAD_LOCK, ip)

def _mcp_write_hit(ip):
    """写工具 per-IP 简单节流：60 秒窗口内最多 60 次写调用；返回 (是否已超限, 距窗口结束秒数)。"""
    t = now()
    with _MCP_WRITE_LOCK:
        rec = _MCP_WRITE.get(ip)
        if not rec or rec[1] <= t:
            rec = [0, t + _MCP_WRITE_WIN]
            _MCP_WRITE[ip] = rec
            if len(_MCP_WRITE) > 2000:
                for k in [k for k, v in _MCP_WRITE.items() if v[1] <= t]:
                    _MCP_WRITE.pop(k, None)
        rec[0] += 1
        return rec[0] > _MCP_WRITE_MAX, max(1, rec[1] - t)

def _login_fail_hit(ip, bad=False, reset=False):
    """登录接口 per-IP 失败限速（30 次失败 / 15 分钟），在 DB 写入 / audit / scrypt 之前调用。
    返回 (是否已超限, 距窗口结束秒数)。bad=True 时「计数 +1」与「是否超限」在同一把锁内完成，
    并发失败请求不会都看到旧计数而同时放行；bad=False 只读检查、不建空桶，也不计数。
    成功登录不计入这个桶（只统计失败），也不清它（只清 DB 里该 ip+username 的失败行）。"""
    t = now()
    with _LOGIN_FAILS_LOCK:
        if reset:
            _LOGIN_FAILS.pop(ip, None)
            return False, 0
        rec = _LOGIN_FAILS.get(ip)
        if not rec or rec[1] <= t:
            if not bad:
                return False, 0
            rec = [0, t + _LOGIN_FAILS_WIN]
            _LOGIN_FAILS[ip] = rec
            if len(_LOGIN_FAILS) > 2000:
                for k in [k for k, v in _LOGIN_FAILS.items() if v[1] <= t]:
                    _LOGIN_FAILS.pop(k, None)
        if bad:
            rec[0] += 1
            return rec[0] > _LOGIN_FAILS_MAX, max(1, rec[1] - t)
        return rec[0] >= _LOGIN_FAILS_MAX, max(1, rec[1] - t)

def _prune_attempts_if_due():
    """attempts 表清理：不依赖登录成功，最多每 10 分钟清一次 24 小时前的行。"""
    t = now()
    if t - _ATTEMPT_PRUNE_LAST[0] < 600:
        return
    with _ATTEMPT_PRUNE_LOCK:
        t = now()
        if t - _ATTEMPT_PRUNE_LAST[0] < 600:
            return
        _ATTEMPT_PRUNE_LAST[0] = t
        try:
            q("DELETE FROM attempts WHERE ts<?", (t - 86400,))
        except Exception:
            pass

def apk_sha256(fp):
    """push.apk 的 SHA-256，按 (mtime_ns, size) 缓存，避免每次刷新重算几十 MB。"""
    try:
        st = os.stat(fp)
        key = (st.st_mtime_ns, st.st_size)
    except Exception:
        return None
    with _APK_SHA_LOCK:
        hit = _APK_SHA_CACHE.get(fp)
        if hit and hit[0] == key:
            return hit[1]
    h = hashlib.sha256()
    with open(fp, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    hexd = h.hexdigest()
    with _APK_SHA_LOCK:
        _APK_SHA_CACHE[fp] = (key, hexd)
    return hexd

def _remove_bootstrap_file_if_for(username):
    """初始管理员成功改密后删除 bootstrap-admin.txt（只删属于该用户的那份）。"""
    p = os.path.join(DATA, "bootstrap-admin.txt")
    try:
        with open(p, "rb") as fh:
            raw = fh.read(4096)
    except Exception:
        return
    try:
        head = ""
        for enc in ("utf-8", "gbk"):
            try:
                head = raw.decode(enc)
                break
            except Exception:
                continue
        first = head.splitlines()[0] if head else ""
        admin_name = first.split("：", 1)[-1].strip() if "：" in first else first.strip()
        if username and admin_name == str(username).strip():
            os.remove(p)
    except Exception:
        pass

def _purge_history_if_due():
    """兼容旧调用名：只转交 _purge_history(tnow)；后台维护线程调用它，上报路径不再触发。"""
    return _purge_history(None)


def _purge_history(tnow=None, force=False):
    """设备指标历史清理：保留 HISTORY_KEEP_DAYS 天。后台维护线程每 MAINT_TICK 检查一次、超过 1 小时才清；
    上报请求路径不再触发删除。返回删除行数（未到期返回 0）。"""
    t = now() if tnow is None else int(tnow)
    with _HIST_PURGE_LOCK:
        if (not force) and t - _HIST_PURGE_LAST[0] < 3600:
            return 0
        _HIST_PURGE_LAST[0] = t
    try:
        return int(qx("DELETE FROM device_history WHERE ts<?", (t - HISTORY_KEEP_DAYS * 86400,)) or 0)
    except Exception:
        return 0


def _maintenance_once():
    """每分钟一次的轻维护（与请求无关）：过期会话 / 设备指标历史 / 过期告警静默行。返回是否执行了指标历史清理。"""
    t = now()
    _MAINT_STATE["last"] = t
    _MAINT_STATE["ticks"] = int(_MAINT_STATE.get("ticks") or 0) + 1
    did_hist = False
    try:
        did_hist = bool(_purge_history(t))
    except Exception:
        pass
    try:
        qx("DELETE FROM sessions WHERE expires_at<?", (t,))
    except Exception:
        pass
    try:
        qx("DELETE FROM alert_ack WHERE until<=?", (t,))
    except Exception:
        pass
    return did_hist


def _maint_loop():
    # 启动后稍等再跑；daemon 线程，异常不退出
    try:
        time.sleep(5)
    except Exception:
        pass
    while True:
        try:
            _maintenance_once()
        except Exception as e:
            try:
                print("[fleet] maintenance tick failed: %s" % e, flush=True)
            except Exception:
                pass
        # 每日备份：同样由维护线程到点触发（不再只在有审计写入时顺手判断），失败下分钟重试
        try:
            _maybe_backup_async()
        except Exception:
            pass
        try:
            time.sleep(MAINT_TICK)
        except Exception:
            time.sleep(MAINT_TICK)


def start_maintenance_thread():
    """启动后台维护线程（幂等）。"""
    with _MAINT_TLOCK:
        if _MAINT_STARTED.get("on"):
            return False
        _MAINT_STARTED["on"] = True
    try:
        threading.Thread(target=_maint_loop, name="fleet-maint", daemon=True).start()
        return True
    except Exception as e:
        with _MAINT_TLOCK:
            _MAINT_STARTED["on"] = False
        try:
            print("[fleet] maintenance thread start failed: %s" % e, flush=True)
        except Exception:
            pass
        return False


def now():
    return int(time.time())

ONLINE_WIN_DEFAULT = 1800

def _is_live(last_seen, online_win, tnow=None):
    """已认证设备的活动窗口；调用方必须排除未批准/已吊销（_device_online）。"""
    if not last_seen:
        return False
    try:
        w = int(online_win) if online_win is not None else 0
    except Exception:
        w = 0
    if w <= 0:
        w = ONLINE_WIN_DEFAULT
    if tnow is None:
        tnow = now()
    return (tnow - last_seen) < w


def _device_online(approved, last_seen, online_win, tnow=None):
    """在线唯一口径：批准状态 + 活动窗口；待认证/已吊销的最后上报不是在线。"""
    return bool(approved) and _is_live(last_seen, online_win, tnow)


def _revoke_runtime(did):
    """批准被清除时清掉可能触发告警的运行态，保留设备名/备注/配置版本。"""
    qx("UPDATE devices SET cpu=NULL, mem=NULL, disk=NULL, temp=NULL, battery=NULL, rx=NULL, "
       "tx=NULL, uptime_s=NULL, bitrate_kbps=NULL WHERE device_id=? AND approved=0", (did,))
    qx("DELETE FROM alert_ack WHERE device_id=?", (did,))


def _heartbeat_tx(did, fields, hb_values, ack_aliases, report_t):
    """设备上报：指标/心跳字段与回执在同一事务；若已被吊销，不把指标写回为已认证活动。"""
    if len(hb_values) != fields.count("?"):
        return "invalid"
    vals_tail = tuple(hb_values) + (did,)
    ack = None
    try:
        vals = []
        for raw in ack_aliases:
            if raw is None or isinstance(raw, bool):
                vals.append(None)
                continue
            if isinstance(raw, str):
                if not re.fullmatch(r"[0-9]+", raw.strip()) or len(raw.strip()) > 10:
                    vals = None
                    break
                raw = int(raw.strip())
            if not isinstance(raw, (int, float)):
                vals = None
                break
            val = int(raw)
            if (isinstance(raw, float) and (raw != val or not (0 <= raw <= 10 ** 9))) or val < 0 or val > 10 ** 9:
                vals = None
                break
            vals.append(val)
        if vals:
            ack = vals[0] if vals[0] is not None else vals[1]
    except (ValueError, OverflowError, TypeError):
        ack = None
    try:
        con = _db_raw_connect()
        try:
            con.execute("BEGIN IMMEDIATE")
            row = con.execute("SELECT approved, COALESCE(cfg_version,0), COALESCE(cfg_applied_version,0) "
                              "FROM devices WHERE device_id=? AND approved=1", (did,)).fetchone()
            if not row:
                con.rollback()
                return "revoked"
            n, cur_ver, applied = row
            update_ack = bool(ack is not None and ack > 0 and ack <= cur_ver and ack > applied)
            if update_ack:
                vals_tail = tuple(vals_tail)
                n = con.execute(
                    "UPDATE devices SET " + fields + ", mon_paused=0, cfg_applied_version=MAX(COALESCE(cfg_applied_version,0),?), "
                    "cfg_acked_at=MAX(COALESCE(cfg_acked_at,0),?) WHERE device_id=? AND approved=1 "
                    "AND COALESCE(cfg_version,0)>=?",
                    tuple(hb_values) + (ack, int(report_t), did, ack)).rowcount
            else:
                n = con.execute("UPDATE devices SET " + fields + ", mon_paused=0 WHERE device_id=? AND approved=1", vals_tail).rowcount
            con.commit()
            return "ok" if (n == 1 and update_ack) else "rejected"
        except Exception:
            con.rollback()
            raise
        finally:
            con.close()
    except Exception:
        return "revoked"


def cfg_pending_sql(alias="d"):
    """配置待生效统一口径（设备页筛选/计数/CSV/详情/确认/下发回执通用）。
    1) 新协议：设备上报回传 cfg_applied_version（已拿到并应用的 cfg_version）→
       仅当设备当前版本 > 已应用版本时才算待生效（回执按版本号比较；同秒/心跳先后不误判；备注/心跳不会 bump 版本）。
       cfg_acked_at 记录回执到达时间，仅用于展示/审计，不参与待生效判定（避免已追平的版本被时间比较误报）。
    2) 旧 APK（cfg_applied_version 永远 0）：保守判定 —— 只有最后一次心跳严格早于配置变更时间
       （last_seen < cfg_changed_at）才确定尚未领取；last_seen >= cfg_changed_at（含同秒、随后上报）不标待生效，
       因为该 APK 不回报版本，无法区分是否已应用。"""
    a = (alias + ".") if alias else ""
    return ("((COALESCE({a}cfg_applied_version,0)>0 AND COALESCE({a}cfg_version,0)>COALESCE({a}cfg_applied_version,0)) "
            "OR (COALESCE({a}cfg_applied_version,0)=0 AND COALESCE({a}cfg_changed_at,0)>0 "
            "AND COALESCE({a}last_seen,0)<COALESCE({a}cfg_changed_at,0)))").format(a=a)


def _cfg_pending_row(row):
    """行级同一口径（设备详情 / 下发后统计）。row 需含 cfg_* 与 last_seen；approved 由调用方判断。"""
    try:
        keys = set(row.keys())
    except Exception:
        keys = set()
    def g(k):
        try:
            return int(row[k] or 0) if k in keys else 0
        except Exception:
            return 0
    ver, appv, ack, chg, seen = g("cfg_version"), g("cfg_applied_version"), g("cfg_acked_at"), g("cfg_changed_at"), g("last_seen")
    if appv > 0:
        # 新协议：以版本号为准；回执时间只在版本数相同的情况下辅助（服务端先回 v+1 后 cfg_version 又变更而同号比较不适用）
        return ver > appv
    return chg > 0 and seen < chg


# ---------- APK 版本库（多版本上传 / 切换 / 兼容旧 push.apk） ----------
# 目录：DATA/dl/versions/push-v<版本>.apk + DATA/dl/versions.json；DATA/dl/push.apk 始终是当前版本的
# 硬链接（失败时退回拷贝），旧下载链接 / 旧脚本照常工作；settings.dl_apk_current 指向当前版本文件名。
DL_DIR = os.path.join(DATA, "dl")
APK_DIR = os.path.join(DL_DIR, "versions")
APK_META_FILE = os.path.join(DL_DIR, "versions.json")
APK_COMPAT_FILE = os.path.join(DL_DIR, "push.apk")
APK_VER_FILE = os.path.join(DL_DIR, "push.apk.version")
APK_MAX_BYTES = 256 * 1024 * 1024
APK_VERSION_RE = re.compile(r"^[0-9A-Za-z][0-9A-Za-z._-]{0,19}$")
_APK_META_LOCK = threading.Lock()


def _apk_legacy_ver():
    try:
        with open(APK_VER_FILE, encoding="utf-8") as fh:
            raw = fh.read().strip()
    except Exception:
        return ""
    if not raw:
        return ""
    first = raw.split()[0]
    if first[:1] in ("v", "V"):
        first = first[1:]
    return first


def _apk_legacy_code():
    try:
        with open(APK_VER_FILE, encoding="utf-8") as fh:
            raw = fh.read().strip()
    except Exception:
        return 0
    m = re.search(r"\((\d+)\)", raw)
    try:
        return int(m.group(1)) if m else 0
    except Exception:
        return 0


def _apk_clean_version(raw):
    """版本号白名单：去掉前导 v，只允许 1–20 位 [0-9A-Za-z._-]；非法返回 ""。"""
    v = str(raw or "").strip()
    if v[:1] in ("v", "V"):
        v = v[1:]
    if not v or len(v) > 20 or ".." in v or v.endswith(".") or not APK_VERSION_RE.match(v):
        return ""
    return v


def _apk_meta_read():
    """读 versions.json → [entry, ...]（只接受安全文件名；坏文件按空列表处理）。"""
    try:
        with open(APK_META_FILE, encoding="utf-8") as fh:
            obj = json.load(fh)
    except Exception:
        return []
    raw = obj.get("versions") if isinstance(obj, dict) else obj
    out = []
    if not isinstance(raw, list):
        return []
    for it in raw:
        if not isinstance(it, dict):
            continue
        fn = os.path.basename(str(it.get("file") or "").strip())
        v = str(it.get("version") or "").strip()
        if not fn or not fn.endswith(".apk") or not v:
            continue
        try:
            sz = int(it.get("size") or 0)
        except Exception:
            sz = 0
        try:
            vc = int(it.get("ver_code") or 0)
        except Exception:
            vc = 0
        try:
            ut = int(it.get("uploaded_at") or 0)
        except Exception:
            ut = 0
        out.append({
            "version": v, "file": fn, "size": max(0, sz), "sha256": str(it.get("sha256") or ""),
            "uploaded_by": str(it.get("uploaded_by") or ""), "uploaded_at": ut,
            "notes": str(it.get("notes") or ""), "ver_code": vc,
        })
    return out


def _apk_meta_write(items):
    os.makedirs(DL_DIR, exist_ok=True)
    tmp = APK_META_FILE + ".tmp-" + secrets.token_hex(6)
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({"versions": items}, fh, ensure_ascii=False, indent=1)
            fh.flush()
            os.fsync(fh.fileno())
        # 校验临时文件可解析且条目数一致后再发布，避免写半截的 JSON 覆盖好元数据
        with open(tmp, encoding="utf-8") as chk:
            _chk = json.load(chk)
        if not isinstance(_chk, dict) or not isinstance(_chk.get("versions"), list) \
                or len(_chk["versions"]) != len(items):
            raise ValueError("versions.json verify failed")
        os.replace(tmp, APK_META_FILE)
    finally:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except Exception:
            pass


def _apk_meta_restore(raw_bytes):
    """把 versions.json 原样写回（临时文件 + 校验后 os.replace）；失败返回 False。"""
    if raw_bytes is None:
        # 原先没有 versions.json：删除临时/半截元数据文件
        try:
            if os.path.exists(APK_META_FILE):
                os.remove(APK_META_FILE)
            return True
        except Exception:
            return False
    tmp = APK_META_FILE + ".restore-" + secrets.token_hex(6)
    try:
        with open(tmp, "wb") as fh:
            fh.write(raw_bytes)
            fh.flush()
            os.fsync(fh.fileno())
        with open(tmp, "rb") as chk:
            if chk.read() != raw_bytes:
                raise ValueError("versions.json restore verify failed")
        os.replace(tmp, APK_META_FILE)
        return True
    except Exception:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except Exception:
            pass
        return False


def _apk_delete_old_version(file_name):
    """删除一个已登记在 versions.json 的旧 APK 版本（文件 + 元数据），失败可回滚。

    调用方须已持有 _APK_META_LOCK，并完成「存在 / 非当前」校验。
    返回 (status, entry)：status ∈ ("deleted", "missing", "failed")；"failed" 时 APK 文件与
    versions.json 必须恢复原状（或保持原状），绝不报告已删除。

    步骤：
      1. 把原 versions.json 读入内存并做同目录备份（保留旧元数据字节）；
      2. 把旧 APK 改名为同目录 .del-* 备份（不直接删除，失败可 rename 放回）；
      3. 写新元数据（_apk_meta_write：临时文件 + fsync + 校验后 os.replace）；
      4. 元数据成功后删除 APK 备份；删除备份失败只留下不可见垃圾，不影响一致性。
    任一步失败：删除/回滚新元数据并用原字节恢复 versions.json，再把 APK 备份放回原处。"""
    items = _apk_meta_read()
    e = next((x for x in items if x["file"] == file_name), None)
    if not e:
        return "missing", None
    fp = os.path.join(APK_DIR, e["file"])
    new_items = [x for x in items if x["file"] != e["file"]]

    def _fail():
        return "failed", e

    # 1. 旧元数据字节（可能不存在：测试/迁移态）；同时做同目录备份
    raw_old = None
    try:
        if os.path.isfile(APK_META_FILE):
            with open(APK_META_FILE, "rb") as fh:
                raw_old = fh.read()
    except Exception:
        raw_old = None
    meta_backup = None
    if raw_old is not None:
        try:
            meta_backup = APK_META_FILE + ".del-" + secrets.token_hex(6)
            with open(meta_backup, "wb") as fh:
                fh.write(raw_old)
                fh.flush()
                os.fsync(fh.fileno())
        except Exception:
            meta_backup = None

    # 2. 旧 APK 改名备份（文件不存在则跳过：只删幽灵元数据）
    bak = None
    if os.path.isfile(fp):
        try:
            os.makedirs(APK_DIR, exist_ok=True)
            bak = fp + ".del-" + secrets.token_hex(6)
            os.replace(fp, bak)
        except Exception:
            # 改名失败：原文件未动，清理元数据备份
            if meta_backup:
                try:
                    os.remove(meta_backup)
                except Exception:
                    pass
            return _fail()

    # 3. 发布新元数据
    try:
        _apk_meta_write(new_items)
    except Exception:
        # 4. 回滚：APK 备份放回原处；versions.json 原字节恢复
        if bak:
            try:
                if os.path.exists(bak):
                    os.replace(bak, fp)
            except Exception:
                pass
        _apk_meta_restore(raw_old)
        if meta_backup:
            try:
                os.remove(meta_backup)
            except Exception:
                pass
        return _fail()

    # 5. 成功后清理 APK 备份与元数据备份
    if bak:
        try:
            os.remove(bak)
        except Exception:
            pass
    if meta_backup:
        try:
            os.remove(meta_backup)
        except Exception:
            pass
    return "deleted", e


def _apk_current_entry():
    """当前版本元数据：settings.dl_apk_current（文件名，兼容直接写版本号）→ versions.json 里的 entry。"""
    try:
        cur = (db_setting("dl_apk_current", "") or "").strip()
    except Exception:
        cur = ""
    items = _apk_meta_read()
    if not items:
        return None
    if cur:
        for it in items:
            if it["file"] == cur or it["version"] == cur:
                return it
        return None
    # 设置缺失（例如旧库恢复）时回退到最近上传的版本，避免界面显示「未上传」
    try:
        return sorted(items, key=lambda x: (x.get("uploaded_at") or 0), reverse=True)[0]
    except Exception:
        return items[0]


def _apk_current_file():
    """当前应对外提供的 APK 文件路径：优先版本库当前版本，其次兼容入口 DATA/dl/push.apk。"""
    e = _apk_current_entry()
    if e:
        fp = os.path.join(APK_DIR, e["file"])
        if os.path.isfile(fp):
            return fp, e
    if os.path.isfile(APK_COMPAT_FILE):
        return APK_COMPAT_FILE, None
    return None, None


def _apk_current_info():
    """当前版本的展示信息（版本 / 大小 / sha256 / 上传人 / 时间 / 备注）；无 APK 返回 None。"""
    fp, e = _apk_current_file()
    if not fp:
        return None
    st = None
    try:
        st = os.stat(fp)
        size = int(st.st_size)
    except Exception:
        size = 0
    if e:
        return {
            "version": e["version"], "file": e["file"], "size": size,
            "sha256": e.get("sha256") or apk_sha256(fp) or "",
            "uploaded_by": e.get("uploaded_by") or "", "uploaded_at": e.get("uploaded_at") or 0,
            "notes": e.get("notes") or "", "ver_code": int(e.get("ver_code") or 0),
            "is_legacy": False, "exists": True,
        }
    return {
        "version": _apk_legacy_ver(), "file": "push.apk", "size": size,
        "sha256": apk_sha256(fp) or "", "uploaded_by": "",
        "uploaded_at": int(getattr(st, "st_mtime", 0) or 0),
        "notes": "", "ver_code": _apk_legacy_code(), "is_legacy": True, "exists": True,
    }


def _apk_sync_compat(entry):
    """把版本库里的当前版本同步到兼容入口 DATA/dl/push.apk（硬链接→拷贝）并写 push.apk.version。"""
    try:
        src = os.path.join(APK_DIR, entry["file"])
        if not os.path.isfile(src):
            return False
        os.makedirs(DL_DIR, exist_ok=True)
        tmp = APK_COMPAT_FILE + ".tmp-" + secrets.token_hex(6)
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
            try:
                os.link(src, tmp)  # 同一文件系统：硬链接零拷贝，旧入口指向同一 inode
            except OSError:
                shutil.copyfile(src, tmp)
            os.replace(tmp, APK_COMPAT_FILE)
        finally:
            try:
                if os.path.exists(tmp):
                    os.remove(tmp)
            except Exception:
                pass
    except Exception:
        return False
    try:
        txt = str(entry.get("version") or "")
        code = int(entry.get("ver_code") or 0)
        if code > 0:
            txt = "%s (%d)" % (txt, code)
        vt = APK_VER_FILE + ".tmp-" + secrets.token_hex(6)
        with open(vt, "w", encoding="utf-8") as fh:
            fh.write(txt + "\n")
        os.replace(vt, APK_VER_FILE)
    except Exception:
        pass
    return True


def apk_migrate_legacy():
    """一次性迁移：旧部署只有 DATA/dl/push.apk（+ .version）时，登记为版本库里的第一个版本。"""
    if os.path.exists(APK_META_FILE) or not os.path.isfile(APK_COMPAT_FILE):
        return False
    with _APK_META_LOCK:
        if os.path.exists(APK_META_FILE) or not os.path.isfile(APK_COMPAT_FILE):
            return False
        try:
            ver = _apk_clean_version(_apk_legacy_ver()) or "legacy"
            os.makedirs(APK_DIR, exist_ok=True)
            fn = "push-v%s.apk" % ver
            dest = os.path.join(APK_DIR, fn)
            if not os.path.exists(dest):
                try:
                    os.link(APK_COMPAT_FILE, dest)
                except OSError:
                    shutil.copyfile(APK_COMPAT_FILE, dest)
            st = os.stat(dest)
            entry = {"version": ver, "file": fn, "size": int(st.st_size), "sha256": apk_sha256(dest) or "",
                     "uploaded_by": "（旧版迁移）", "uploaded_at": int(st.st_mtime),
                     "notes": "由旧的 push.apk 自动迁移", "ver_code": int(_apk_legacy_code() or 0)}
            _apk_meta_write([entry])
            db_set_setting("dl_apk_current", fn)
            _apk_sync_compat(entry)
            return True
        except Exception:
            return False


def latest_apk_ver():
    """当前 APK 版本号：版本库当前版本优先，其次旧 DATA/dl/push.apk.version 首段；缺失返回 ""。"""
    try:
        e = _apk_current_entry()
        if e and e.get("version"):
            return str(e["version"])
    except Exception:
        pass
    return _apk_legacy_ver()


def latest_apk_code():
    """当前 APK versionCode：版本库当前版本的 ver_code，其次旧 push.apk.version 的 "(20)"；缺失返回 0。"""
    try:
        e = _apk_current_entry()
        if e:
            try:
                return int(e.get("ver_code") or 0)
            except Exception:
                return 0
    except Exception:
        pass
    return _apk_legacy_code()


def qr_svg(text, module_px=3, border=4, label="二维码"):
    """本地生成 SVG 二维码（内置 vendored segno，不访问任何外部服务）；失败/未装库返回 ""。"""
    if not text:
        return ""
    try:
        if VENDOR not in sys.path:
            sys.path.insert(0, VENDOR)
        import segno
        qr = segno.make_qr(str(text), error="m")
        mat = [list(r) for r in qr.matrix]
    except Exception:
        return ""
    if not mat:
        return ""
    n = len(mat) + int(border) * 2
    parts = []
    for y, row in enumerate(mat):
        for x, v in enumerate(row):
            if v:
                parts.append("M%d %dh1v1h-1z" % (x + border, y + border))
    if not parts:
        return ""
    px = n * int(module_px)
    return ('<svg class="qr" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 %d %d" width="%d" height="%d" '
            'role="img" aria-label="%s" shape-rendering="crispEdges">'
            '<rect width="%d" height="%d" fill="#ffffff"/>'
            '<path d="%s" fill="#000000"/></svg>'
            % (n, n, px, px, html.escape(str(label), quote=True), n, n, "".join(parts)))


# ---------- /devices/apk/upload 专用：流式 multipart/form-data 解析（只服务这一个路由） ----------
class ApkUploadError(Exception):
    def __init__(self, code, msg):
        Exception.__init__(self, msg)
        self.code = int(code)
        self.msg = str(msg)


_MP_MAX_FIELD = 8192
_MP_MAX_HEAD = 16384


def _mp_header_parse(raw):
    headers = {}
    for line in raw.split(b"\r\n"):
        if not line:
            continue
        k, sep, v = line.partition(b":")
        if not sep:
            continue
        headers[k.strip().lower().decode("latin-1", "replace")] = v.strip().decode("latin-1", "replace")
    return headers


def _mp_disposition(val):
    name, filename = "", None
    for seg in (val or "").split(";"):
        seg = seg.strip()
        if "=" not in seg:
            continue
        k, v = seg.split("=", 1)
        k, v = k.strip().lower(), v.strip()
        if len(v) >= 2 and v[0] == '"' and v[-1] == '"':
            v = v[1:-1].replace('\\"', '"')
        if k == "name":
            name = v
        elif k == "filename":
            filename = v
    return name, filename


def _multipart_read_apk(rfile, length, boundary, max_file, tmp_dir):
    """流式解析 multipart/form-data：文件部分边收边写临时文件（不整包进内存），
    普通字段（csrf/version/ver_code/notes）收集成 {name: [value]}。返回 {fields, apk}。
    出错抛 ApkUploadError；临时文件会在出错时清理。"""
    length = int(length)
    if length <= 0:
        raise ApkUploadError(400, "multipart 请求体为空")
    delim = b"--" + boundary.encode("ascii")
    nl_delim = b"\r\n" + delim
    buf = bytearray()
    remaining = [length]

    def fill(need):
        while len(buf) < need and remaining[0] > 0:
            try:
                chunk = rfile.read(min(65536, remaining[0]))
            except Exception:
                raise ApkUploadError(400, "读取上传数据失败")
            if not chunk:
                remaining[0] = 0
                break
            remaining[0] -= len(chunk)
            buf.extend(chunk)

    def find_take(needle, cap, what):
        while True:
            i = buf.find(needle)
            if i >= 0:
                out = bytes(buf[:i])
                del buf[:i + len(needle)]
                return out
            if len(buf) > cap:
                raise ApkUploadError(400, what + "过大")
            if remaining[0] <= 0:
                raise ApkUploadError(400, "multipart 请求体不完整")
            fill(len(buf) + 1)

    # 首个 boundary（容忍 preamble）
    fill(len(delim) + 2)
    while True:
        i = buf.find(delim)
        if i >= 0:
            del buf[:i + len(delim)]
            break
        if len(buf) > 4096 + len(delim):
            raise ApkUploadError(400, "multipart 格式错误")
        if remaining[0] <= 0:
            raise ApkUploadError(400, "multipart 请求体不完整")
        fill(len(buf) + 1)

    fields = {}
    apk = None
    try:
        while True:
            fill(2)
            if len(buf) < 2:
                raise ApkUploadError(400, "multipart 请求体不完整")
            if buf[:2] == b"--":
                break
            if buf[:2] != b"\r\n":
                raise ApkUploadError(400, "multipart 格式错误")
            del buf[:2]
            hdr = find_take(b"\r\n\r\n", _MP_MAX_HEAD, "multipart 头")
            headers = _mp_header_parse(hdr)
            name, filename = _mp_disposition(headers.get("content-disposition", ""))
            if not name:
                raise ApkUploadError(400, "multipart 缺少字段名")
            if filename is not None or name == "apk":
                if apk is not None:
                    raise ApkUploadError(400, "一次只能上传一个 APK 文件")
                os.makedirs(tmp_dir, exist_ok=True)
                tmp = os.path.join(tmp_dir, ".upload-%s.part" % secrets.token_hex(8))
                fh = open(tmp, "wb")
                h = hashlib.sha256()
                size = 0
                head = b""
                keep = len(nl_delim) - 1
                try:
                    while True:
                        i = buf.find(nl_delim)
                        if i >= 0:
                            part = bytes(buf[:i])
                            del buf[:i + len(nl_delim)]
                            if part:
                                fh.write(part)
                                h.update(part)
                                size += len(part)
                                if len(head) < 4:
                                    head = (head + part)[:4]
                                if size > max_file:
                                    raise ApkUploadError(413, "APK 文件过大（上限 256MB）")
                            break
                        if len(buf) > keep:
                            part = bytes(buf[:-keep])
                            del buf[:-keep]
                            fh.write(part)
                            h.update(part)
                            size += len(part)
                            if len(head) < 4:
                                head = (head + part)[:4]
                            if size > max_file:
                                raise ApkUploadError(413, "APK 文件过大（上限 256MB）")
                        if remaining[0] <= 0:
                            raise ApkUploadError(400, "multipart 请求体不完整")
                        fill(len(buf) + 1)
                    fh.close()
                except Exception:
                    try:
                        fh.close()
                    except Exception:
                        pass
                    try:
                        os.remove(tmp)
                    except Exception:
                        pass
                    raise
                apk = {"tmp": tmp, "size": size, "sha256": h.hexdigest(), "head": head}
            else:
                data = find_take(nl_delim, _MP_MAX_FIELD, "表单字段")
                if len(data) > _MP_MAX_FIELD:
                    raise ApkUploadError(400, "表单字段过大")
                fields.setdefault(name, []).append(data.decode("utf-8", "replace"))
    except Exception:
        if apk and apk.get("tmp"):
            try:
                os.remove(apk["tmp"])
            except Exception:
                pass
        raise
    # 把结尾剩余的 body 读干净（通常只有最后的 CRLF），避免 keep-alive 下一请求错位
    while remaining[0] > 0:
        try:
            chunk = rfile.read(min(65536, remaining[0]))
        except Exception:
            break
        if not chunk:
            break
        remaining[0] -= len(chunk)
    return {"fields": fields, "apk": apk}

def mcp_token_file():
    return os.path.join(DATA, "mcp-token")

def ensure_mcp_token():
    """MCP 管理接口的本地令牌：缺失时自动生成，保存在 DATA/mcp-token (0600)。"""
    fp = mcp_token_file()
    try:
        os.makedirs(DATA, exist_ok=True)
        if os.path.exists(fp):
            with open(fp, encoding="utf-8") as fh:
                cur = fh.read().strip()
            if cur:
                return cur
        tok = secrets.token_urlsafe(32)
        with open(fp, "w", encoding="utf-8") as fh:
            fh.write(tok + "\n")
        try:
            os.chmod(fp, 0o600)
        except Exception:
            pass
        return tok
    except Exception:
        return ""

def current_mcp_token():
    try:
        with open(mcp_token_file(), encoding="utf-8") as fh:
            return fh.read().strip()
    except Exception:
        return ""

def _arg_bool(v, default=False):
    if v is None:
        return default
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return bool(v)
    s = str(v).strip().lower()
    if s in ("1", "true", "yes", "on"):
        return True
    if s in ("0", "false", "no", "off", ""):
        return False
    return default


# 公网 Streamable HTTP MCP（/mcp-rpc）的工具定义：与 stdio 版同名同参，数据源是 fleet DB。
MCP_PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05", "2024-10-07")
MCP_PROTOCOL_LATEST = MCP_PROTOCOL_VERSIONS[0]  # 客户端版本不在白名单时回服务端最高支持版本
MCP_RPC_BATCH_MAX = 20                         # JSON-RPC batch 数组上限

MCP_FILL_ACTIONS = ("already", "fill", "conflict", "not_approved", "not_found", "invalid")


def _mcp_empty_counts():
    return {k: 0 for k in MCP_FILL_ACTIONS}


def _mcp_count_actions(items):
    counts = _mcp_empty_counts()
    for x in items or []:
        k = x.get("result") or ""
        if k:
            counts[k] = counts.get(k, 0) + 1
    return counts


def _mcp_merge_config(bridge):
    """只加载声明过的 MCP 纯业务函数；不将 stdio 配置、凭证或工具注册表并入服务端。"""
    bridge_candidates = (
        os.path.join(os.path.dirname(ROOT), "mcp", "fleet_adb_mcp.py"),
        os.path.join(ROOT, "mcp", "fleet_adb_mcp.py"),
    )
    bridge_path = next((p for p in bridge_candidates if os.path.isfile(p)), None)
    if bridge_path is None:
        return None
    import importlib.util
    spec = importlib.util.spec_from_file_location("_fleet_mcp_business", bridge_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    for name in ("_fill_adb_serials", "_mcp_list_fleet_devices"):
        globals()[name] = getattr(mod, name)
    for name in ("_write_device_name", "_set_device_name"):
        globals()[name] = getattr(mod, name)
    return mod


_MCP_BUSINESS = _mcp_merge_config(True)


def _mcp_protocol_pick(v):
    """只接受白名单内的协议版本字符串；非字符串/未知版本一律回服务端最高支持版本。"""
    if isinstance(v, str) and v in MCP_PROTOCOL_VERSIONS:
        return v
    return MCP_PROTOCOL_LATEST


# 只暴露 3 个业务工具：看 fleet 设备列表、按调用方给的映射填设备名、改备注。
MCP_RPC_TOOLS = [
    {
        "name": "list_fleet_devices",
        "description": ("List fleet-web devices. Each device has at least device_id, name, note and approved "
                        "(plus model, online, app version). device_id is the APK Android ID (apk_device_id); "
                        "`name` is the device name entered manually on the Web device page (max 32 chars); "
                        "`note` max 120 chars. Supports query (case-insensitive substring over "
                        "device_id/name/note/model) and only_approved. Pending/revoked devices never count as online."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "optional case-insensitive substring filter"},
                "only_approved": {"type": "boolean", "description": "only approved devices; only those devices can be online"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "fill_adb_serials",
        "description": ("Fill fleet-web device name (the device page's ADB 序列号 field, max 32 chars) from an "
                        "explicit device_id -> adb_serial mapping supplied by the caller: items (array of "
                        "{device_id, adb_serial}) and/or mapping (object {\"<device_id>\": \"<adb_serial>\"}), "
                        "at least one required. Both may be given and are merged; duplicate device_id with the "
                        "same adb_serial is deduplicated, while one device_id mapped to two different "
                        "adb_serial values rejects the whole call (ok:false, no writes). The server has NO ADB "
                        "cache and never runs adb; adb_serial is never inferred from the APK serial / Android "
                        "ID. Only approved devices are written (unapproved -> not_approved, unknown "
                        "device_id -> not_found). adb_serial must be a non-empty string of at most 32 chars "
                        "without control characters; longer/invalid values fail per item (action invalid, "
                        "reason) and are never truncated. Action per item: already (name == adb_serial) / "
                        "fill (name empty, whitespace-only, or == device_id) / conflict (any other non-empty "
                        "different name; written only with overwrite=true) / not_approved / not_found / "
                        "invalid. dry_run=true returns the plan only (no writes). Writes use an atomic guard "
                        "(UPDATE devices SET name=?, cfg_version=cfg_version+1 WHERE device_id=? AND "
                        "COALESCE(name,'')=? AND approved=1), write an audit row, then re-read the fleet list "
                        "and report the actual name in after_name (mismatch -> result failed, reason "
                        "verify_failed). Items are sorted by device_id and deduplicated. Returns ok, dry_run, "
                        "overwrite, changed, applied, failed, counts (final results: updated/unchanged/failed/"
                        "conflict/not_approved/not_found/invalid; dry_run: would_fill/would_overwrite; all keys "
                        "always present), items (device_id, adb_serial, before_name, after_name, plan_action, "
                        "action (plan category), reason, result). counts and applied/failed always match final items."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "items": {
                    "type": "array",
                    "description": "explicit device_id -> adb_serial pairs",
                    "items": {
                        "type": "object",
                        "properties": {
                            "device_id": {"type": "string", "description": "fleet device_id (APK Android ID)"},
                            "adb_serial": {"type": "string", "description": "ADB serial to write into name (<=32 chars)"},
                        },
                        "required": ["device_id", "adb_serial"],
                        "additionalProperties": False,
                    },
                },
                "mapping": {
                    "type": "object",
                    "description": "explicit object mapping {\"<device_id>\": \"<adb_serial>\"}",
                    "additionalProperties": {"type": "string"},
                },
                "dry_run": {"type": "boolean", "default": False,
                            "description": "return the plan without writing"},
                "overwrite": {"type": "boolean", "default": False,
                              "description": "also replace an existing different non-empty name (conflict items)"},
            },
            "anyOf": [{"required": ["items"]}, {"required": ["mapping"]}],
            "additionalProperties": False,
        },
    },
    {
        "name": "set_device_note",
        "description": ("Set a fleet device's 备注 (note) field only. Max 120 chars (not truncated), control "
                        "characters rejected; empty string clears it. device_id / note / expected_note must be "
                        "strings (non-string types are rejected). Only approved devices are modified. Returns "
                        "before_note and after_note (plus device_id, note, changed). Optional expected_note is "
                        "an atomic old-value guard (UPDATE ... WHERE COALESCE(note,'')=?); mismatch returns "
                        "ok:false, error \"note changed\", before_note/after_note/current_note = current note. "
                        "Writes audit only: changes note, does NOT bump cfg_version and does NOT trigger pending config."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "device_id": {"type": "string", "description": "fleet device_id (APK Android ID)"},
                "note": {"type": "string", "description": "new note (<=120 chars, empty clears)"},
                "expected_note": {"type": "string", "description": "optional guard: only write if current note equals this"},
            },
            "required": ["device_id", "note"],
            "additionalProperties": False,
        },
    },
]


def fint(form, key, default=0):
    try:
        return int((form.get(key) or ["0"])[0] or 0)
    except Exception:
        return default

def ct_eq(a, b):
    """常量时间比较；转成 bytes，避免非 ASCII 输入让 compare_digest 抛 TypeError。"""
    try:
        return hmac.compare_digest(str(a).encode("utf-8"), str(b).encode("utf-8"))
    except Exception:
        return False

# ---------- 数据库访问层（MySQL/MariaDB 主用；兼容层尽量少改调用点） ----------
# 调用面：全文件大量使用 sqlite3 风格 `con.execute(sql, args)`、`?` 占位符、row["col"] / row[0] / row.keys()、
# `BEGIN IMMEDIATE` / `BEGIN DEFERRED` / `INSERT OR IGNORE` / `ON CONFLICT ... DO UPDATE` / `sqlite3.OperationalError` 等。
# 这里用一层 _Conn（包 PyMySQL 连接）把上述 SQLite 方言在执行前翻译成 MariaDB 兼容 SQL，并保持原有事务语义：
#   * `BEGIN IMMEDIATE` → `START TRANSACTION`（InnoDB 行锁；对写冲突靠 innodb_lock_wait_timeout 等待／唯一索引防并发）
#   * `BEGIN DEFERRED` → `START TRANSACTION`
#   * `ROLLBACK` / `commit()` → 原生
#   * 参数占位符 `?` → `%s`（字符串字面量内的 ? 不替换；逐条扫描并跳过引号内文本）
#   * 仅支持 MySQL 缺的 sqlite3 扩展语法（见 _translate_sql）
# 行对象 _Row：同时支持 row["col"]、row[int]、row.keys()、`"col" in row`（与 sqlite3.Row 行为兼容）。
# 连接池仍保留 LIFO 复用（换库=换 MYSQL_DB 时旧代连接归还即关）。
_DB_POOL_MAX = 16
_DB_POOL = queue.LifoQueue(maxsize=_DB_POOL_MAX)
_DB_POOL_LOCK = threading.Lock()
_DB_POOL_DB = [None]
_DB_POOL_GEN = [0]


class _Row:
    """兼容 sqlite3.Row 的小行对象：列名访问 + 整数下标 + keys() + `in` 判断（按列名）。"""
    __slots__ = ("_cols", "_vals")

    def __init__(self, cols, vals):
        self._cols = cols
        self._vals = vals

    def keys(self):
        return list(self._cols)

    def __getitem__(self, k):
        if isinstance(k, str):
            return self._vals[self._cols.index(k)]
        return self._vals[k]

    def __contains__(self, k):
        return k in self._cols

    def __len__(self):
        return len(self._vals)

    def __iter__(self):
        return iter(self._vals)

    def get(self, k, default=None):
        try:
            return self[k]
        except Exception:
            return default

    def items(self):
        return list(zip(self._cols, self._vals))

    def __repr__(self):
        return "Row(%r)" % (dict(zip(self._cols, self._vals)),)


class _CursorWrap:
    """PyMySQL cursor 结果包装：fetchone/fetchall 返回 _Row；保留数学 rowcount/lastrowid/description。"""
    __slots__ = ("_cur", "_cols", "_rows")

    def __init__(self, cur):
        self._cur = cur
        self._cols = [d[0] for d in (cur.description or [])]
        self._rows = None

    @property
    def rowcount(self):
        return self._cur.rowcount

    @property
    def lastrowid(self):
        return self._cur.lastrowid

    @property
    def description(self):
        return self._cur.description

    def _mk(self, tup):
        return _Row(self._cols, tuple(tup))

    def fetchone(self):
        if self._rows is not None:
            return self._rows.pop(0) if self._rows else None
        r = self._cur.fetchone()
        return None if r is None else self._mk(r)

    def fetchall(self):
        if self._rows is not None:
            out, self._rows = self._rows, []
            return out
        return [self._mk(r) for r in self._cur.fetchall()]

    def __iter__(self):
        if self._rows is None:
            self._rows = [self._mk(r) for r in self._cur.fetchall()]
        return iter(self._rows)

    def close(self):
        try:
            self._cur.close()
        except Exception:
            pass


def _translate_sql(sql):
    """SQLite 方言 / 占位符 → MariaDB 可执行 SQL。保持原有调用代码里的 SQL 文本不动。"""
    s = sql
    # SQLite 里 ESCAPE '\\'（SQL 文本是单个反斜杠）在 MySQL 会被当成转义引号 → 先改成双反斜杠字面量（必须在 ? 扫描前）
    s = s.replace("ESCAPE '\\'", "ESCAPE '\\\\'")
    # 占位符 ? → %s：逐字符扫描，跳过单/双引号字符串和反引号标识符（不处理注释内 ? 的概率极低）
    if "?" in s:
        out = []
        i = 0
        n = len(s)
        q = None
        while i < n:
            ch = s[i]
            if q is not None:
                out.append(ch)
                # SQL 字符串里的转义：MySQL 默认反斜杠转义（'）、标准 SQL 双写（''）
                if ch == "\\" and i + 1 < n:
                    out.append(s[i + 1]); i += 2; continue
                if ch == q:
                    if i + 1 < n and s[i + 1] == q:  # 双写引号仍属字符串内
                        out.append(s[i + 1]); i += 2; continue
                    q = None
                i += 1
                continue
            if ch in ("'", '"', "`"):
                q = ch; out.append(ch); i += 1; continue
            if ch == "?":
                out.append("%s")
            else:
                out.append(ch)
            i += 1
        s = "".join(out)
    up = s.upper()
    # 事务起始
    if up.startswith("BEGIN IMMEDIATE") or up.startswith("BEGIN DEFERRED") or up.startswith("BEGIN EXCLUSIVE"):
        return "START TRANSACTION"
    # SQLite PRAGMA：MySQL 无对应，直接忽略（连接级设置已在连接时处理）
    if up.startswith("PRAGMA") or up.startswith("VACUUM"):
        return "SELECT 1"
    # 旧式 INSERT OR IGNORE / OR REPLACE
    if "INSERT OR IGNORE" in up:
        s = re.sub(r"INSERT\s+OR\s+IGNORE", "INSERT IGNORE", s, flags=re.I)
    if "INSERT OR REPLACE" in up:
        s = re.sub(r"INSERT\s+OR\s+REPLACE", "REPLACE", s, flags=re.I)
    # ON CONFLICT(k) DO UPDATE SET ... excluded.x → ON DUPLICATE KEY UPDATE ... VALUES(x)
    if "ON CONFLICT" in up:
        s = _rewrite_on_conflict(s)
    # SQLite 函数/方言
    s = re.sub(r"CAST\(\s*strftime\(\s*'%s'\s*,\s*'now'\s*\)\s+AS\s+INTEGER\s*\)", "UNIX_TIMESTAMP()", s, flags=re.I)
    s = re.sub(r"CAST\(\s*strftime\(\s*'%s'\s*,\s*'now'\s*\)\s+AS\s+SIGNED\s*\)", "UNIX_TIMESTAMP()", s, flags=re.I)
    s = re.sub(r"\bAS\s+INTEGER\b", "AS SIGNED", s, flags=re.I)
    # SQLite 里 ESCAPE '\'（SQL 文本是单个反斜杠）在 MySQL 会被当成转义引号 → 改成双反斜杠字面量
    # SQLite `result IS ?`（MySQL 不支持 IS ?，语义等于 NULL-safe 相等）：改 <=> ?
    s = re.sub(r"\bIS\s+\?", "<=> ?", s, flags=re.I)
    # 占位符已在上方 ? → %s 转换过：这里补一条 %s 版，否则 MySQL 收到 "result IS %s" 直接语法错误（/audit 500）
    s = re.sub(r"\bIS\s+%s\b", "<=> %s", s, flags=re.I)
    # SQLite 的 INDEXED BY / NOT INDEXED（优化器提示）
    s = re.sub(r"\s+NOT\s+INDEXED\b", "", s, flags=re.I)
    s = re.sub(r"\s+INDEXED\s+BY\s+\w+\b", "", s, flags=re.I)
    # SQLite `date(ts,'unixepoch','localtime')` → 用 FROM_UNIXTIME 的日期
    s = re.sub(r"date\(\s*([\w.]+)\s*,\s*'unixepoch'\s*,\s*'localtime'\s*\)", r"DATE_FORMAT(FROM_UNIXTIME(\1), '%Y-%m-%d')", s, flags=re.I)
    s = _rewrite_scalar_maxmin(s)
    return s


def _rewrite_scalar_maxmin(s):
    """SQLite 的 MAX(a,b)/MIN(a,b) 是标量函数；MySQL 同名是聚合函数（两参数非法）→ GREATEST/LEAST。
    仅当括号内存在顶层逗号时改写；单参数聚合 MAX(x) 保持不变。"""
    out = []
    i = 0
    n = len(s)
    low = s.lower()
    while i < n:
        m = None
        for name, repl in (("max(", "GREATEST("), ("min(", "LEAST(")):
            if low.startswith(name, i):
                m = (name, repl)
                break
        if not m or (i > 0 and (low[i-1].isalnum() or low[i-1] in "_")):
            out.append(s[i]); i += 1; continue
        # 找到匹配右括号（i+3 指向开括号之后的第一个内容字符）
        depth = 0
        j = i + 4
        start_inner = i + 4
        has_comma = False
        while j < n:
            c = s[j]
            if c == "(":
                depth += 1
            elif c == ")":
                if depth == 0:
                    break
                depth -= 1
            elif c == "," and depth == 0:
                has_comma = True
            j += 1
        if not has_comma:
            out.append(s[i])
            i += 1
            continue
        inner = _rewrite_scalar_maxmin(s[start_inner:j])
        out.append(m[1] + inner + ")")
        i = j + 1
    return "".join(out)


def _rewrite_on_conflict(s):
    """把 INSERT ... ON CONFLICT(cols) DO UPDATE SET ... excluded.col 转为 MySQL ON DUPLICATE KEY UPDATE。
    仅用于本 app 内部 6 条已知形态；也保守处理 excluded.<col> → VALUES(<col>)。"""
    m = re.search(r"\bON\s+CONFLICT\s*(\([^)]*\))?\s*DO\s+UPDATE\s+SET\s+", s, flags=re.I)
    if not m:
        return s
    head = s[:m.start()]
    tail = s[m.end():]
    # excluded.col → VALUES(col)
    tail = re.sub(r"\bexcluded\.([A-Za-z_]\w*)", r"VALUES(\1)", tail, flags=re.I)
    # DO UPDATE SET 末尾的 WHERE 约束（如有）→ MySQL 不支持在 ON DUPLICATE KEY UPDATE 后跟 WHERE；
    # 本 app 的 6 条不含 WHERE。若出现则原样保留供人工审查。
    return head + "ON DUPLICATE KEY UPDATE " + tail


def _db_is_mysql():
    return DB_BACKEND != "sqlite" and pymysql is not None and bool(MYSQL_PASSWORD)


_DEVICE_COLS = ("device_id", "approved", "cfg_version", "cfg_changed_at", "cfg_acked_at",
                "group_id", "token_hash", "state", "last_seen", "name", "note", "pos")


def _qualify_devices_cols(where_sql):
    """把 WHERE 子句里裸的 devices 列名限定为 t.<col>（跳过表别名/子查询里已带前缀的列名与字符串字面量）。"""
    def repl(m):
        col = m.group(1)
        pre = m.group(0)[:m.start(1) - m.start(0)]
        # 已有前缀（如 s.device_id / d.device_id）不处理
        if pre.endswith("."):
            return m.group(0)
        return "t." + col
    return re.sub(r"\b(" + "|".join(_DEVICE_COLS) + r")\b", repl, where_sql)


def _fmt_percent(sql):
    """SQL 交给 PyMySQL 参数化执行时，把字面量 % 转义为 %%（保留 %s 占位符）。"""
    s = re.sub(r"%(?!s\b)", "%%", sql)
    return s


class _Conn:
    """兼容 sqlite3.Connection 常用调用面的 PyMySQL 包装（row_factory 赋值被忽略/兼容）。"""
    __slots__ = ("_c", "row_factory", "_gen", "_closed")

    def __init__(self, c, gen=0):
        self._c = c
        self.row_factory = _Row
        self._gen = gen
        self._closed = False

    def _mkerr(self, e):
        msg = str(e)
        code = getattr(e, "args", [None])[0] if getattr(e, "args", None) else None
        if code in (1062, 1169, 1557) or "Duplicate entry" in msg or "UNIQUE constraint" in msg:
            return sqlite3.IntegrityError(msg)
        if _MyOperationalError is not None and isinstance(e, _MyOperationalError):
            return sqlite3.OperationalError(msg)
        return None

    def _bump_after(self, sql, args):
        """模拟 SQLite 触发器 trg_devices_cfg_changed / trg_devices_cfg_ack_v2。

        原库触发器在 devices.cfg_version 变化时：
          1) 把同行的 cfg_changed_at 设为当前 unix 秒；
          2) 若旧回执 cfg_acked_at>0 且早于新 cfg_changed_at，则把 cfg_acked_at 清零。
        本函数用同一条 UPDATE 的 WHERE 做自 JOIN 更新（列名限定到 t 表，避免歧义）。
        只处理 UPDATE devices 且 SET 涉及 cfg_version 的语句。
        """
        if not _db_is_mysql():
            return
        if not re.match(r"\s*UPDATE\s+devices\b", sql, re.I):
            return
        # 只看 SET 子句（WHERE 里的 COALESCE(cfg_version,0)>=? 不是版本变更）
        set_part = re.split(r"\bWHERE\b", sql, maxsplit=1, flags=re.I)[0]
        if not re.search(r"\bcfg_version\s*=\s*cfg_version\s*\+\s*1\b", set_part, re.I) and            not re.search(r"(?<![A-Za-z0-9_])cfg_version\s*=", set_part, re.I):
            return
        if re.search(r"\bcfg_changed_at\s*=", sql, re.I):
            return
        m = re.search(r"\bWHERE\b(.*)$", sql, re.I | re.S)
        where = (" WHERE " + m.group(1)) if m else ""
        # 限定 WHERE 里本表列到 t（其余子查询别名/表名不受影响）
        where = _qualify_devices_cols(where)
        ts = int(time.time())
        stmt = ("UPDATE devices t JOIN devices s ON s.device_id=t.device_id "
                "SET t.cfg_changed_at=%s, "
                "t.cfg_acked_at=IF(t.cfg_acked_at>0 AND t.cfg_acked_at<%s,0,t.cfg_acked_at)"
                % (ts, ts)) + where
        # 原 UPDATE 的 args 包含 SET 字段值，WHERE 片段只取尾部对应个数的参数
        sargs = args if isinstance(args, (tuple, list)) else (args,)
        nph = where.count("%s") if "%s" in where else where.count("?")
        tail_args = tuple(sargs[-nph:]) if nph and len(sargs) >= nph else tuple(sargs)
        self._run_one(_translate_sql(stmt), tail_args)

    def _run_one(self, s, args):
        """执行单条 SQL；参数化优先，args 为空或不匹配时按字面量安全转义执行。"""
        cur = self._c.cursor()
        a = () if args is None else args
        if not isinstance(a, (tuple, list)):
            a = (a,)
        if a:
            try:
                cur.execute(_fmt_percent(s), tuple(a))
                return cur
            except (TypeError, ValueError, IndexError) as _e:
                # 参数个数与 %s/% 占位不符：多为 SQL 已由调用方内联（% 格式化 / f-string）
                try:
                    cur.close()
                except Exception:
                    pass
                cur = self._c.cursor()
        # 无参数（或参数不可用）：不传 args 时 PyMySQL 不做 % 格式化，直接执行原串（保留单个 %）
        cur.execute(s)
        return cur

    def execute(self, sql, args=()):
        s = _translate_sql(sql)
        try:
            cur = self._run_one(s, args)
            if _db_is_mysql() and s.lstrip()[:6].upper() == "UPDATE":
                self._bump_after(s, args)
            return _CursorWrap(cur)
        except Exception as e:
            err = self._mkerr(e)
            if err is not None:
                raise err from None
            raise

    def executemany(self, sql, seq):
        s = _translate_sql(sql)
        items = list(seq)
        cur = self._c.cursor()
        try:
            cur.executemany(s, items)
        except Exception as e:
            err = self._mkerr(e)
            if err is not None:
                raise err from None
            raise
        return _CursorWrap(cur)

    def execscript(self, sql):
        return self._c.executescript(sql) if hasattr(self._c, "executescript") else None

    def commit(self):
        try:
            self._c.commit()
        except Exception:
            pass

    def rollback(self):
        try:
            self._c.rollback()
        except Exception:
            pass

    def close(self):
        if not self._closed:
            self._closed = True
            try:
                self._c.close()
            except Exception:
                pass

    def executescript(self, sql):
        """把 sqlite 多语句脚本在 MySQL 上逐句执行（仅用于 init_db 的兼容路径，保留给旧测试）。"""
        self._run_script(sql)

    def _run_script(self, sql):
        # split on ; outside strings (简单实现，够 init_db 用)
        stmts = []
        buf = []
        q = None
        i = 0
        while i < len(sql):
            ch = sql[i]
            if q:
                buf.append(ch)
                if ch == "\\" and q != "`" and i + 1 < len(sql):
                    buf.append(sql[i + 1]); i += 2; continue
                if ch == q:
                    q = None
                i += 1
                continue
            if ch in ("'", '"', "`"):
                q = ch; buf.append(ch); i += 1; continue
            if ch == ";":
                stmts.append("".join(buf)); buf = []
            else:
                buf.append(ch)
            i += 1
        if "".join(buf).strip():
            stmts.append("".join(buf))
        for st in stmts:
            st = st.strip()
            if not st:
                continue
            self.execute(st)

    def cursor(self):
        return _CursorWrap(self._c.cursor())


def _db_raw_connect():
    """新建一条真实 PyMySQL 连接（autocommit=False，延迟提交=事务语义）；SQLite 后端则用 sqlite3 原实现。"""
    if _db_is_mysql():
        c = pymysql.connect(host=MYSQL_HOST, port=MYSQL_PORT, user=MYSQL_USER, password=MYSQL_PASSWORD,
                            database=MYSQL_DB, charset=MYSQL_CHARSET, autocommit=False,
                            client_flag=pymysql.constants.CLIENT.FOUND_ROWS,
                            connect_timeout=10, read_timeout=60, write_timeout=60)
        return _Conn(c, 0)
    return sqlite3.connect(DB, timeout=15, check_same_thread=False)


class _PoolConn:
    """连接池借出的连接包装：记住借出时的 generation。"""
    __slots__ = ("con", "gen")

    def __init__(self, con, gen):
        self.con = con
        self.gen = gen

    def __getattr__(self, name):
        return getattr(self.con, name)


def _db_new_conn(gen):
    con = _db_raw_connect()
    try:
        if not _db_is_mysql():
            con.row_factory = sqlite3.Row
            con.execute("PRAGMA synchronous=NORMAL")
            con.execute("PRAGMA busy_timeout=5000")
        else:
            # 连接级锁等待上限（秒）：与 SQLite busy_timeout 对齐
            try:
                con._c.autocommit(True)  # 正常读走自动提交
            except Exception:
                pass
    except Exception:
        try:
            con.close()
        except Exception:
            pass
        raise
    return _PoolConn(con, gen)


def _db_pool_drain():
    while True:
        try:
            con = _DB_POOL.get_nowait()
        except queue.Empty:
            break
        try:
            con.close()
        except Exception:
            pass


def _db_get_conn():
    with _DB_POOL_LOCK:
        if _DB_POOL_DB[0] != (MYSQL_DB, MYSQL_HOST, MYSQL_PORT) and _db_is_mysql():
            _db_pool_drain()
            _DB_POOL_DB[0] = (MYSQL_DB, MYSQL_HOST, MYSQL_PORT)
            _DB_POOL_GEN[0] += 1
        elif _DB_POOL_DB[0] is None:
            _DB_POOL_DB[0] = (MYSQL_DB, MYSQL_HOST, MYSQL_PORT)
        gen = _DB_POOL_GEN[0]
    while True:
        try:
            con = _DB_POOL.get_nowait()
        except queue.Empty:
            return _db_new_conn(gen)
        if getattr(con, "gen", None) == gen:
            return con
        try:
            con.close()
        except Exception:
            pass


def _db_put_conn(con):
    with _DB_POOL_LOCK:
        stale = (getattr(con, "gen", None) != _DB_POOL_GEN[0])
    if stale:
        try:
            con.close()
        except Exception:
            pass
        return
    try:
        _DB_POOL.put_nowait(con)
    except queue.Full:
        try:
            con.close()
        except Exception:
            pass


def _db_discard_conn(con):
    try:
        con.rollback()
    except Exception:
        pass
    try:
        con.close()
    except Exception:
        pass


atexit.register(_db_pool_drain)


def q(sql, args=(), one=False):
    con = _db_get_conn()
    ok = False
    try:
        cur = con.execute(sql, args)
        rows = cur.fetchall()
        con.commit()
        ok = True
        return (rows[0] if rows else None) if one else rows
    finally:
        if ok:
            _db_put_conn(con)
        else:
            _db_discard_conn(con)


def qx(sql, args=()):
    """执行写语句并返回受影响行数（sqlite3 rowcount 语义），用于「目标是否存在」判定。"""
    con = _db_get_conn()
    ok = False
    try:
        cur = con.execute(sql, args)
        n = cur.rowcount
        con.commit()
        ok = True
        return n
    finally:
        if ok:
            _db_put_conn(con)
        else:
            _db_discard_conn(con)


def scrypt_hash(pw: str) -> str:
    with _SCRYPT_SEM:
        salt = secrets.token_bytes(16)
        dk = hashlib.scrypt(pw.encode(), salt=salt, n=2 ** 15, r=8, p=1, dklen=32, maxmem=256 * 1024 * 1024)
        return "scrypt$32768$8$1$%s$%s" % (base64.b64encode(salt).decode(), base64.b64encode(dk).decode())

def scrypt_verify(pw: str, stored: str) -> bool:
    try:
        with _SCRYPT_SEM:
            algo, n, r, p, salt_b64, hash_b64 = stored.split("$")
            if algo != "scrypt":
                return False
            dk = hashlib.scrypt(pw.encode(), salt=base64.b64decode(salt_b64), n=int(n), r=int(r), p=int(p), dklen=32, maxmem=256 * 1024 * 1024)
            return hmac.compare_digest(dk, base64.b64decode(hash_b64))
    except Exception:
        return False

def _get_fake_hash():
    """用户不存在 / 停用时也跑一次同成本 scrypt（随机假 hash，不对应任何账号），消除时序枚举。"""
    global _FAKE_HASH
    if _FAKE_HASH is None:
        with _FAKE_HASH_LOCK:
            if _FAKE_HASH is None:
                _FAKE_HASH = scrypt_hash(secrets.token_urlsafe(24))
    return _FAKE_HASH

def sid_hash(sid: str) -> str:
    return hashlib.sha256(sid.encode()).hexdigest()

def strong_pw(n=14):
    alpha = "abcdefghijkmnopqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    return "".join(secrets.choice(alpha) for _ in range(n))

def _harden_db_files():
    """历史 SQLite 文件收紧到 0600（MySQL 后端下无意义，保留空函数兼容调用）。"""
    if _db_is_mysql():
        return
    for sfx in ("", "-wal", "-shm"):
        p = DB + sfx
        try:
            if os.path.exists(p):
                os.chmod(p, 0o600)
        except Exception:
            pass


# ---- MySQL 表结构（InnoDB / utf8mb4）----
# 与 SQLite 原 schema 对应：TEXT 主键 → VARCHAR(64/128)；AUTOINCREMENT → AUTO_INCREMENT；
# 时间列均为 bigint 秒（应用侧 epoch 秒）；不建同表 UPDATE 触发器（MariaDB 1442 禁止）：
# cfg_changed_at / cfg_acked_at 由应用代码在 bump/ack 时一并维护（见 _bump_cfg 等）。
_MYSQL_DDL = (
    """CREATE TABLE IF NOT EXISTS users(
      id INT PRIMARY KEY AUTO_INCREMENT,
      username VARCHAR(128) NOT NULL UNIQUE,
      pass_hash TEXT NOT NULL,
      role VARCHAR(32) NOT NULL DEFAULT 'viewer',
      active TINYINT NOT NULL DEFAULT 1,
      must_change TINYINT NOT NULL DEFAULT 0,
      created_at BIGINT NOT NULL,
      last_login_at BIGINT NULL
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci""",
    """CREATE TABLE IF NOT EXISTS sessions(
      sid_hash VARCHAR(64) PRIMARY KEY,
      uid INT NOT NULL,
      ip VARCHAR(64), ua TEXT,
      created_at BIGINT NOT NULL,
      last_seen BIGINT NOT NULL,
      expires_at BIGINT NOT NULL,
      csrf TEXT NOT NULL
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci""",
    """CREATE TABLE IF NOT EXISTS attempts(
      id INT PRIMARY KEY AUTO_INCREMENT,
      ts BIGINT NOT NULL, ip VARCHAR(64), username VARCHAR(128), ok TINYINT NOT NULL
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci""",
    """CREATE TABLE IF NOT EXISTS audit(
      id INT PRIMARY KEY AUTO_INCREMENT,
      ts BIGINT NOT NULL, actor VARCHAR(512), action VARCHAR(128), target VARCHAR(512),
      detail TEXT, result VARCHAR(64), ip VARCHAR(64)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci""",
    """CREATE TABLE IF NOT EXISTS devices(
      device_id VARCHAR(128) PRIMARY KEY,
      model VARCHAR(255), region VARCHAR(255), android VARCHAR(64),
      cpu INT, mem INT, disk INT, temp INT, battery INT,
      rx BIGINT, tx BIGINT, uptime_s BIGINT, state VARCHAR(64),
      token_hash VARCHAR(128), last_seen BIGINT, created_at BIGINT,
      approved TINYINT NOT NULL DEFAULT 0, cfg_version INT NOT NULL DEFAULT 0,
      last_ip VARCHAR(64), group_id INT NOT NULL DEFAULT 0,
      pos INT NOT NULL DEFAULT 0,
      name VARCHAR(512) NOT NULL DEFAULT '', note TEXT NOT NULL DEFAULT '',
      bitrate_kbps INT, app_ver VARCHAR(64) NOT NULL DEFAULT '', app_ver_code INT NOT NULL DEFAULT 0,
      reconnect TINYINT NULL, adaptive TINYINT NULL, online_win INT NULL,
      cfg_changed_at BIGINT NOT NULL DEFAULT 0,
      cfg_applied_version INT NOT NULL DEFAULT 0, cfg_acked_at BIGINT NOT NULL DEFAULT 0,
      mon_paused TINYINT NOT NULL DEFAULT 0
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci""",
    """CREATE TABLE IF NOT EXISTS settings(
      k VARCHAR(128) PRIMARY KEY, v TEXT
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci""",
    """CREATE TABLE IF NOT EXISTS device_cfg(
      device_id VARCHAR(128) PRIMARY KEY, json TEXT, version INT NOT NULL DEFAULT 1, updated_at BIGINT
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci""",
    """CREATE TABLE IF NOT EXISTS groups(
      id INT PRIMARY KEY AUTO_INCREMENT, name VARCHAR(128) NOT NULL UNIQUE, note VARCHAR(512) DEFAULT '',
      template_id INT NOT NULL DEFAULT 0, sort INT NOT NULL DEFAULT 0, created_at BIGINT NOT NULL
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci""",
    """CREATE TABLE IF NOT EXISTS templates(
      id INT PRIMARY KEY AUTO_INCREMENT, name VARCHAR(128) NOT NULL UNIQUE, json TEXT NOT NULL, updated_at BIGINT NOT NULL
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci""",
    """CREATE TABLE IF NOT EXISTS device_history(
      id INT PRIMARY KEY AUTO_INCREMENT,
      device_id VARCHAR(128) NOT NULL, ts BIGINT NOT NULL,
      cpu INT, mem INT, disk INT, temp INT, battery INT, rx BIGINT, tx BIGINT
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci""",
    """CREATE TABLE IF NOT EXISTS config_history(
      id INT PRIMARY KEY AUTO_INCREMENT,
      kind VARCHAR(32) NOT NULL,
      ref_id VARCHAR(64) NOT NULL DEFAULT '',
      name VARCHAR(128) NOT NULL DEFAULT '',
      json TEXT NOT NULL,
      actor VARCHAR(128) NOT NULL DEFAULT '',
      ts BIGINT NOT NULL
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci""",
    """CREATE TABLE IF NOT EXISTS alert_ack(
      device_id VARCHAR(128) NOT NULL,
      kind VARCHAR(64) NOT NULL,
      acked_by VARCHAR(128) NOT NULL DEFAULT '',
      until BIGINT NOT NULL DEFAULT 0,
      PRIMARY KEY(device_id, kind)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci""",
    """CREATE TABLE IF NOT EXISTS alert_sent(
      device_id VARCHAR(128) NOT NULL,
      kind VARCHAR(64) NOT NULL,
      sent_at BIGINT NOT NULL DEFAULT 0,
      status VARCHAR(32) NOT NULL DEFAULT 'ok',
      next_attempt_at BIGINT NOT NULL DEFAULT 0,
      lease_until BIGINT NOT NULL DEFAULT 0,
      attempts INT NOT NULL DEFAULT 0,
      last_ok_at BIGINT NOT NULL DEFAULT 0,
      last_err VARCHAR(512) NOT NULL DEFAULT '',
      updated_at BIGINT NOT NULL DEFAULT 0,
      lease_id VARCHAR(128) NOT NULL DEFAULT '',
      PRIMARY KEY(device_id, kind)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci""",
)

_MYSQL_INDEXES = (
    "CREATE INDEX idx_audit_ts ON audit(ts)",
    "CREATE INDEX idx_audit_target ON audit(target(191))",
    "CREATE INDEX idx_audit_actor ON audit(actor(191))",
    "CREATE INDEX idx_audit_action_ts ON audit(action, ts, result)",
    "CREATE INDEX idx_audit_actor_ts ON audit(actor(191), ts, result)",
    "CREATE INDEX idx_audit_result_ts ON audit(result, ts)",
    "CREATE INDEX idx_attempts_ts ON attempts(ts)",
    "CREATE INDEX idx_attempts_ip_u ON attempts(ip, username, ts)",
    "CREATE INDEX idx_sessions_uid ON sessions(uid)",
    "CREATE INDEX idx_sessions_exp ON sessions(expires_at)",
    "CREATE INDEX idx_devices_approved_group ON devices(approved, group_id)",
    "CREATE INDEX idx_devices_approved_last_seen ON devices(approved, last_seen)",
    "CREATE INDEX idx_devices_group ON devices(group_id)",
    "CREATE INDEX idx_hist_dev_ts ON device_history(device_id, ts)",
    "CREATE INDEX idx_hist_ts ON device_history(ts)",
    "CREATE INDEX idx_config_history_kind_ref_ts ON config_history(kind, ref_id, ts)",
    "CREATE INDEX idx_alert_ack_until ON alert_ack(until)",
    "CREATE INDEX idx_alert_sent_next ON alert_sent(next_attempt_at)",
)


def _mysql_has_column(con, table, col):
    r = con.execute("SELECT COUNT(*) c FROM information_schema.columns WHERE table_schema=DATABASE() "
                    "AND table_name=? AND column_name=?", (table, col))
    return int(r.fetchone()[0] or 0) > 0


def _mysql_init_db_schema(con):
    """在 MariaDB 上执行建表 + 索引（幂等）。索引已存在错误 1061 忽略。"""
    for ddl in _MYSQL_DDL:
        con.execute(ddl)
    for ddl in _MYSQL_INDEXES:
        try:
            con.execute(ddl)
        except Exception as e:
            msg = str(e)
            if "Duplicate key name" not in msg and "1061" not in msg and "already exists" not in msg:
                raise
    con.commit()


def init_db():
    """初始化数据库：MySQL 后端建表/补齐列；SQLite 后端保留旧路径（迁移与回滚用）。"""
    os.makedirs(DATA, exist_ok=True)
    _db_pool_drain()
    if os.path.exists(DB) and not _db_is_mysql():
        backup_db()
    con = _db_raw_connect()
    try:
        if _db_is_mysql():
            _mysql_init_db_schema(con)
            if not _mysql_has_column(con, "devices", "pos"):
                # 位置列（2026-12-21 新增）：位置序号，0=未设置
                con.execute("ALTER TABLE devices ADD COLUMN pos INT NOT NULL DEFAULT 0")
                con.commit()
            if not _mysql_has_column(con, "devices", "mon_paused"):
                # 暂停监控列：暂停离线告警（恢复上报自动清 0）
                con.execute("ALTER TABLE devices ADD COLUMN mon_paused TINYINT NOT NULL DEFAULT 0")
                con.commit()
            # settings 默认值 + 初始管理员（与原 SQLite 逻辑一致）
            if not con.execute("SELECT 1 FROM settings WHERE k='register_key'").fetchone():
                con.execute("INSERT INTO settings(k,v) VALUES(?,?)",
                            ("register_key", "sk-reg-" + secrets.token_hex(8)))
            if not con.execute("SELECT 1 FROM settings WHERE k='dl_key'").fetchone():
                con.execute("INSERT INTO settings(k,v) VALUES(?,?)", ("dl_key", secrets.token_hex(8)))
            if not con.execute("SELECT 1 FROM settings WHERE k='device_base'").fetchone():
                con.execute("INSERT INTO settings(k,v) VALUES(?,?)", ("device_base", ""))
            con.commit()
            row = con.execute("SELECT COUNT(*) c FROM users").fetchone()
            if int(row[0]) == 0:
                pw = os.environ.get("ADMIN_PASSWORD") or strong_pw()
                user = os.environ.get("ADMIN_USER", "admin")
                con.execute("INSERT INTO users(username,pass_hash,role,active,must_change,created_at) VALUES(?,?,?,?,?,?)",
                            (user, scrypt_hash(pw), "admin", 1, 1, now()))
                con.commit()
                path = os.path.join(DATA, "bootstrap-admin.txt")
                with open(path, "w", encoding="utf-8") as f:
                    f.write("初始管理员：%s\n初始密码：%s\n（首次登录后请立即修改，本文件可删除）\n" % (user, pw))
                os.chmod(path, 0o600)
                print("[bootstrap] 初始管理员 %s 已创建，初始密码见 %s（本日志不打印明文）" % (user, path), flush=True)
            return
        # ---- SQLite 旧路径（仅 FLEET_DB_BACKEND=sqlite 回滚模式）----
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
        CREATE INDEX IF NOT EXISTS idx_audit_target ON audit(target);
        CREATE INDEX IF NOT EXISTS idx_audit_actor ON audit(actor);
        CREATE INDEX IF NOT EXISTS idx_audit_action_ts ON audit(action, ts, result);
        CREATE INDEX IF NOT EXISTS idx_audit_actor_ts ON audit(actor, ts, result);
        CREATE INDEX IF NOT EXISTS idx_audit_result_ts ON audit(result, ts);
        CREATE INDEX IF NOT EXISTS idx_attempts_ts ON attempts(ts DESC);
        CREATE INDEX IF NOT EXISTS idx_attempts_ip_u ON attempts(ip, username, ts DESC);
        CREATE INDEX IF NOT EXISTS idx_sessions_uid ON sessions(uid);
        CREATE INDEX IF NOT EXISTS idx_sessions_exp ON sessions(expires_at);
        """)
        con.commit()
        for ddl in (
            "ALTER TABLE devices ADD COLUMN approved INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE devices ADD COLUMN cfg_version INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE devices ADD COLUMN last_ip TEXT",
            "ALTER TABLE devices ADD COLUMN group_id INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE devices ADD COLUMN pos INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE devices ADD COLUMN name TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE devices ADD COLUMN note TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE devices ADD COLUMN bitrate_kbps INTEGER",
            "ALTER TABLE devices ADD COLUMN app_ver TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE devices ADD COLUMN app_ver_code INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE devices ADD COLUMN reconnect INTEGER",
            "ALTER TABLE devices ADD COLUMN adaptive INTEGER",
            "ALTER TABLE devices ADD COLUMN online_win INTEGER",
            "ALTER TABLE devices ADD COLUMN cfg_changed_at INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE devices ADD COLUMN cfg_applied_version INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE devices ADD COLUMN cfg_acked_at INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE devices ADD COLUMN mon_paused INTEGER NOT NULL DEFAULT 0",
        ):
            try:
                con.execute(ddl)
            except sqlite3.OperationalError as e:
                if "duplicate column" not in str(e).lower():
                    raise
        con.executescript("""
        CREATE TABLE IF NOT EXISTS settings(k TEXT PRIMARY KEY, v TEXT);
        CREATE TABLE IF NOT EXISTS device_cfg(device_id TEXT PRIMARY KEY, json TEXT, version INTEGER NOT NULL DEFAULT 1, updated_at INTEGER);
        CREATE TABLE IF NOT EXISTS groups(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT UNIQUE NOT NULL, note TEXT DEFAULT '', template_id INTEGER NOT NULL DEFAULT 0, sort INTEGER NOT NULL DEFAULT 0, created_at INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS templates(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT UNIQUE NOT NULL, json TEXT NOT NULL, updated_at INTEGER NOT NULL);
        CREATE INDEX IF NOT EXISTS idx_devices_approved_group ON devices(approved, group_id);
        CREATE INDEX IF NOT EXISTS idx_devices_approved_last_seen ON devices(approved, last_seen DESC);
        CREATE INDEX IF NOT EXISTS idx_devices_group ON devices(group_id);
        CREATE TABLE IF NOT EXISTS device_history(
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          device_id TEXT NOT NULL, ts INTEGER NOT NULL,
          cpu INTEGER, mem INTEGER, disk INTEGER, temp INTEGER, battery INTEGER, rx INTEGER, tx INTEGER
        );
        CREATE INDEX IF NOT EXISTS idx_hist_dev_ts ON device_history(device_id, ts);
        CREATE INDEX IF NOT EXISTS idx_hist_ts ON device_history(ts);
        CREATE TABLE IF NOT EXISTS config_history(
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          kind TEXT NOT NULL,
          ref_id TEXT NOT NULL DEFAULT '',
          name TEXT NOT NULL DEFAULT '',
          json TEXT NOT NULL,
          actor TEXT NOT NULL DEFAULT '',
          ts INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_config_history_kind_ref_ts ON config_history(kind, ref_id, ts DESC);
        CREATE TABLE IF NOT EXISTS alert_ack(
          device_id TEXT NOT NULL,
          kind TEXT NOT NULL,
          acked_by TEXT NOT NULL DEFAULT '',
          until INTEGER NOT NULL DEFAULT 0,
          PRIMARY KEY(device_id, kind)
        );
        CREATE INDEX IF NOT EXISTS idx_alert_ack_until ON alert_ack(until);
        CREATE TABLE IF NOT EXISTS alert_sent(
          device_id TEXT NOT NULL,
          kind TEXT NOT NULL,
          sent_at INTEGER NOT NULL DEFAULT 0,
          PRIMARY KEY(device_id, kind)
        );
        CREATE TRIGGER IF NOT EXISTS trg_devices_cfg_changed
        AFTER UPDATE OF cfg_version ON devices
        WHEN NEW.cfg_version IS NOT OLD.cfg_version
        BEGIN
          UPDATE devices SET cfg_changed_at = CAST(strftime('%s','now') AS INTEGER)
          WHERE device_id = NEW.device_id;
        END;
        """)
        try:
            con.execute("CREATE INDEX IF NOT EXISTS idx_alert_sent_next ON alert_sent(next_attempt_at)")
        except Exception:
            pass
        for ddl in (
            "ALTER TABLE alert_sent ADD COLUMN status TEXT NOT NULL DEFAULT 'ok'",
            "ALTER TABLE alert_sent ADD COLUMN next_attempt_at INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE alert_sent ADD COLUMN lease_until INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE alert_sent ADD COLUMN attempts INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE alert_sent ADD COLUMN last_ok_at INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE alert_sent ADD COLUMN last_err TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE alert_sent ADD COLUMN updated_at INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE alert_sent ADD COLUMN lease_id TEXT NOT NULL DEFAULT ''",
        ):
            try:
                con.execute(ddl)
                con.commit()
            except sqlite3.OperationalError as e:
                if "duplicate column" not in str(e).lower():
                    raise
        try:
            con.execute("UPDATE alert_sent SET status='ok', next_attempt_at=COALESCE(sent_at,0)+?, "
                        "updated_at=COALESCE(sent_at,0) WHERE COALESCE(updated_at,0)=0", (ALERT_COOLDOWN,))
            con.commit()
        except Exception:
            pass
        try:
            con.execute("CREATE TRIGGER IF NOT EXISTS trg_devices_cfg_ack_v2 AFTER UPDATE OF cfg_version ON devices "
                        "WHEN NEW.cfg_version IS NOT OLD.cfg_version BEGIN "
                        "UPDATE devices SET cfg_acked_at=0 WHERE device_id=NEW.device_id AND cfg_acked_at>0 AND cfg_acked_at < NEW.cfg_changed_at; END")
            con.commit()
        except Exception:
            pass
        if not con.execute("SELECT 1 FROM settings WHERE k='register_key'").fetchone():
            con.execute("INSERT INTO settings(k,v) VALUES(?,?)", ("register_key", "sk-reg-" + secrets.token_hex(8)))
        if not con.execute("SELECT 1 FROM settings WHERE k='dl_key'").fetchone():
            con.execute("INSERT INTO settings(k,v) VALUES(?,?)", ("dl_key", secrets.token_hex(8)))
            con.commit()
        if not con.execute("SELECT 1 FROM settings WHERE k='device_base'").fetchone():
            con.execute("INSERT INTO settings(k,v) VALUES(?,?)", ("device_base", ""))
            con.commit()
        row = con.execute("SELECT COUNT(*) c FROM users").fetchone()
        if int(row[0]) == 0:
            pw = os.environ.get("ADMIN_PASSWORD") or strong_pw()
            user = os.environ.get("ADMIN_USER", "admin")
            con.execute("INSERT INTO users(username,pass_hash,role,active,must_change,created_at) VALUES(?,?,?,?,?,?)",
                        (user, scrypt_hash(pw), "admin", 1, 1, now()))
            con.commit()
            path = os.path.join(DATA, "bootstrap-admin.txt")
            with open(path, "w", encoding="utf-8") as f:
                f.write("初始管理员：%s\n初始密码：%s\n（首次登录后请立即修改，本文件可删除）\n" % (user, pw))
            os.chmod(path, 0o600)
        con.commit()
    finally:
        try:
            con.close()
        except Exception:
            pass
    _harden_db_files()


_last_purge = [0]


def _cut_text(v, n):
    s = "" if v is None else str(v)
    return s if len(s) <= n else s[:n]


def audit(actor, action, target="", detail="", result="成功", ip=""):
    if action == "修改告警 Webhook":
        detail = _redact_webhook_detail(detail)
    # actor/target/detail 等落库前截断，防止异常输入把审计表撑爆
    # detail 上限 4096：批量/下发明细要能放下「name（device_id）」格式的前 20 台设备
    q("INSERT INTO audit(ts,actor,action,target,detail,result,ip) VALUES(?,?,?,?,?,?,?)",
      (now(), _cut_text(actor, 512), _cut_text(action, 64), _cut_text(target, 512),
       _cut_text(detail, 4096), _cut_text(result, 32), _cut_text(ip, 64)))
    # 新增审计行后清空统计缓存：否则同一自然日内新增行时，当前页 rows 可能已出现新日期而
    # 缓存里的 day_cnt 没有该键（旧版这里会 KeyError → 500），且总数/按日统计会滞后 15 秒
    try:
        with _AUDIT_STAT_LOCK:
            _AUDIT_STAT_CACHE.clear()
    except Exception:
        pass
    # 审计日志「保留 180 天」、设备指标历史保留 7 天、过期会话清理、每日备份：每进程每小时顺手清一次
    try:
        t = now()
        if t - _last_purge[0] > 3600:
            _last_purge[0] = t
            q("DELETE FROM audit WHERE ts<?", (t - 180 * 86400,))
            q("DELETE FROM device_history WHERE ts<?", (t - 7 * 86400,))
            q("DELETE FROM sessions WHERE expires_at<?", (t,))
            # 每日备份：24h 内没有成功备份过就补一份（放后台线程，绝不阻塞当前请求；失败只记日志）
            _maybe_backup_async()
    except Exception:
        pass

# ---------- 设置读写（模块级：看板 / MCP / 后台线程共用） ----------
def db_setting(key, default=""):
    try:
        r = q("SELECT v FROM settings WHERE k=?", (key,), one=True)
    except Exception:
        return default
    return r["v"] if r and r["v"] is not None else default

def db_set_setting(key, val):
    qx("INSERT INTO settings(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (key, val))


# ---------- 生效配置 / 生效阈值（模块级，看板、MCP、告警 Webhook 共用同一套口径） ----------
def _base_cfg_dict():
    try:
        v = json.loads(db_setting("device_base") or "{}")
        return v if isinstance(v, dict) else {}
    except Exception:
        return {}

def _base_full():
    cfg = {"rtmp": "", "width": 1080, "height": 2400, "fps": 30, "bitrate_kbps": 4000,
           "codec": "h264", "gop": 2, "audio_rate": 44100, "audio_kbps": 128,
           "auto_start": True, "reconnect": True, "screen_off": True,
           "report_sec": 600, "cpu_limit": 70, "temp_limit": 45, "battery_stop": 20}
    cfg.update({k: v for k, v in _base_cfg_dict().items() if v not in ("", None)})
    return cfg

def _cfg_of_template(tid):
    row = q("SELECT json FROM templates WHERE id=?", (tid,), one=True)
    if not row:
        return {}
    try:
        j = json.loads(row["json"])
        return j if isinstance(j, dict) else {}
    except Exception:
        return {}

def _group_of(did):
    return q("SELECT g.id, g.name, g.template_id FROM devices d LEFT JOIN groups g ON g.id=d.group_id "
             "WHERE d.device_id=?", (did,), one=True)

def cfg_for_did(did):
    """单台设备生效配置（全局默认 → 分组模板 → 单设备覆盖；与看板「生效阈值」同优先级）。"""
    cfg = _base_full()
    if did:
        g = _group_of(did)
        if g and g["template_id"]:
            t = _cfg_of_template(g["template_id"])
            if t:
                cfg.update({k: v for k, v in t.items() if v not in ("", None)})
    row = q("SELECT json FROM device_cfg WHERE device_id=?", (did,), one=True)
    if row and row["json"]:
        try:
            ov = json.loads(row["json"])
            if isinstance(ov, dict):
                cfg.update({k: v for k, v in ov.items() if v not in ("", None)})
        except Exception:
            pass
    if did and isinstance(cfg.get("rtmp"), str):
        d = q("SELECT name FROM devices WHERE device_id=?", (did,), one=True)
        nm = ((d["name"] if d else "") or "").strip()
        target = nm or str(did)
        cfg["rtmp"] = cfg["rtmp"].replace("{device_id}", target).replace("{name}", target)
    return cfg

def _eff_limits(dids):
    """批量取每台设备的生效告警阈值（cpu_limit / temp_limit / battery_stop）与来源，逻辑对齐 cfg_for。"""
    out = {}
    dids = [d for d in (dids or []) if d]
    if not dids:
        return out
    base = _base_full()
    rows_l = []
    for i in range(0, len(dids), 300):
        chunk = dids[i:i + 300]
        try:
            rows_l += q("SELECT d.device_id did, coalesce(g.template_id,0) tid, t.json tjson, dc.json djson "
                        "FROM devices d LEFT JOIN groups g ON g.id=d.group_id "
                        "LEFT JOIN templates t ON t.id=g.template_id "
                        "LEFT JOIN device_cfg dc ON dc.device_id=d.device_id "
                        "WHERE d.device_id IN (%s)" % ",".join("?" for _ in chunk), tuple(chunk))
        except Exception:
            pass
    tcache = {}
    for rr in rows_l:
        cfg = dict(base)
        src = {"cpu_limit": "全局默认", "temp_limit": "全局默认", "battery_stop": "全局默认"}
        tid = rr["tid"] or 0
        if tid:
            if tid not in tcache:
                tcache[tid] = _cfg_of_template(tid)
            tj = tcache[tid]
            if tj:
                cfg.update({k: v for k, v in tj.items() if v not in ("", None)})
                for k in src:
                    if k in tj and tj[k] not in ("", None):
                        src[k] = "分组模板"
        try:
            dj = json.loads(rr["djson"]) if rr["djson"] else {}
            if not isinstance(dj, dict):
                dj = {}
        except Exception:
            dj = {}
        if dj:
            cfg.update({k: v for k, v in dj.items() if v not in ("", None)})
            for k in src:
                if k in dj and dj[k] not in ("", None):
                    src[k] = "单设备覆盖"
        lim = {}
        for k, dv in (("cpu_limit", 70), ("temp_limit", 45), ("battery_stop", 20)):
            try:
                lim[k] = int(float(cfg.get(k, dv)))
            except Exception:
                lim[k] = dv
        lim["src_cpu_limit"] = src["cpu_limit"]
        lim["src_temp_limit"] = src["temp_limit"]
        lim["src_battery_stop"] = src["battery_stop"]
        out[rr["did"]] = lim
    return out


# ---------- 告警「需关注」统一口径：看板 / Webhook（及内部告警扫描）共用 ----------
ALERT_KINDS = ("cpu", "temp", "battery", "offline")
ALERT_KIND_NAMES = {"cpu": "高负载", "temp": "过热", "battery": "低电量", "offline": "离线"}
ALERT_ACK_TTL = {"ack": 1800, "1h": 3600, "24h": 86400}   # 确认=30 分钟内不再提醒；静默 1h / 24h
ALERT_COOLDOWN = 1800            # 同一 device_id+kind 的 Webhook 冷却（30 分钟）
ALERT_WEBHOOK_INTERVAL = 60      # 后台线程扫描间隔（秒）；1–5 分钟
ALERT_WEBHOOK_TIMEOUT = 2       # 单条 HTTP POST 上限（秒）
ALERT_WEBHOOK_FAIL_COOLDOWN = 600  # 失败的持久化退避（10 分钟）；成功 30 分钟
ALERT_WEBHOOK_WORKERS = 4       # 每轮单条并发上限
ALERT_WATCH_ALL_MAX = 500

def _webhook_public_url(url):
    """仅 scheme://host[:port]；路径、凭据、query、fragment 永不进入审计或受限页面。"""
    try:
        pu = urlparse(str(url or ""))
        scheme = str(pu.scheme or "").strip().lower()
        host = str(pu.hostname or "").strip().lower()
        if scheme not in ("http", "https") or not host:
            return "(无效地址)"
        port = int(pu.port) if str(pu.port or "").split(".")[0].isdigit() else None
        if ":" in host and not host.startswith("["):
            host = "[%s]" % host
        return scheme + "://" + host + ((":%d" % port) if port is not None else "")
    except Exception:
        return "(无效地址)"

_WH_PUBLIC_RE = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://[^\s<>\"']+")
def _redact_webhook_detail(text):
    """兼容旧审计记录：每条 URL 只保留 scheme+host，保留其余中文/时间说明和箭头。"""
    def scrub(m):
        raw = m.group(0)
        tail = ""
        while raw and raw[-1] in ".,:;!?)]}":
            tail = raw[-1] + tail
            raw = raw[:-1]
        return _webhook_public_url(raw) + tail
    return _WH_PUBLIC_RE.sub(scrub, str(text or ""))

def _alert_ack_map(tnow=None):
    """{(device_id, kind): until}，只含尚未到期的确认/静默（until > now）。"""
    tnow = now() if tnow is None else tnow
    out = {}
    try:
        for r in q("SELECT device_id, kind, until FROM alert_ack WHERE until>?", (tnow,)):
            out[(r["device_id"], r["kind"])] = int(r["until"] or 0)
    except Exception:
        pass
    return out

_LAN_NETS = tuple(ipaddress.IPv4Network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))

def _lan_ipv4_ok(ip):
    try:
        a = ipaddress.IPv4Address(str(ip or "").strip())
    except Exception:
        return False
    return any(a in net for net in _LAN_NETS)

def _push_fleet_sync(dids, actor="fleet"):
    """下发/模板应用提交后：后台守护线程向内网设备的 8866 /api/v1/fleet/sync 主动推送同步通知。
    立即返回不阻塞请求；仅连 RFC1918 私网地址，单请求超时 1.2s，总预算 ~5s；
    旧版 APK 返回 404 / 不可达一律静默忽略并回退下次心跳。"""
    _ids = sorted(set(str(d or "").strip() for d in (dids or []) if str(d or "").strip()))
    if not _ids:
        return
    def _worker():
        t0 = time.time()
        ips = set()
        try:
            for i in range(0, len(_ids), 300):
                ch = _ids[i:i + 300]
                for r in q("SELECT last_ip FROM devices WHERE approved=1 AND device_id IN (%s)" % ",".join("?" * len(ch)), tuple(ch)):
                    ip = str(r["last_ip"] or "").strip()
                    if _lan_ipv4_ok(ip):
                        ips.add(ip)
        except Exception:
            pass
        ok_n, fail_n = 0, 0
        if ips:
            import concurrent.futures
            def _one(ip):
                if time.time() - t0 > 4.5:
                    return 0
                conn = None
                try:
                    conn = http.client.HTTPConnection(ip, 8866, timeout=1.2)
                    conn.request("POST", "/api/v1/fleet/sync", body=b"{}",
                                 headers={"Content-Type": "application/json", "Accept": "application/json"})
                    resp = conn.getresponse()
                    resp.read()
                    return 1 if resp.status == 200 else 0
                except Exception:
                    return 0
                finally:
                    if conn is not None:
                        try:
                            conn.close()
                        except Exception:
                            pass
            ex = concurrent.futures.ThreadPoolExecutor(max_workers=16)
            try:
                futs = [ex.submit(_one, ip) for ip in sorted(ips)]
                for f in futs:
                    try:
                        if f.result(timeout=max(0.05, 5.0 - (time.time() - t0))):
                            ok_n += 1
                        else:
                            fail_n += 1
                    except Exception:
                        fail_n += 1
            finally:
                ex.shutdown(wait=False)
        try:
            print("[fleet-push] targets=%d ok=%d fallback=%d elapsed=%.2fs" % (len(ips), ok_n, fail_n, time.time() - t0), flush=True)
        except Exception:
            pass
    try:
        threading.Thread(target=_worker, name="fleet-sync-push", daemon=True).start()
    except Exception:
        pass


def _alert_scan(tnow=None, include_acked=False, group_id=0):
    """总览「需关注」的唯一口径：已认证设备里，在线按各自生效阈值判高负载/过热/低电量；
    离线单列「离线」。include_acked=False 时排除仍处于确认/静默期（alert_ack.until>now）的
    device_id+kind，到期自动恢复。group_id>0 时只看该分组（看板分组范围与原来一致）。
    item 里的 row 仅看板渲染用，MCP 输出不要带它。"""
    tnow = now() if tnow is None else tnow
    rows = q("SELECT d.*, g.name gname, g.id gid FROM devices d LEFT JOIN groups g ON g.id=d.group_id "
             "WHERE d.approved=1 ORDER BY d.last_seen DESC, d.device_id")
    if group_id:
        rows = [r for r in rows if (r["gid"] or 0) == group_id]
    lims = _eff_limits([r["device_id"] for r in rows])
    ackmap = _alert_ack_map(tnow)
    items = []
    n_acked = 0
    for r in rows:
        did = r["device_id"]
        lr = lims.get(did) or {"cpu_limit": 70, "temp_limit": 45, "battery_stop": 20,
                               "src_cpu_limit": "全局默认", "src_temp_limit": "全局默认",
                               "src_battery_stop": "全局默认"}
        reasons = []
        live = _device_online(r["approved"], r["last_seen"], r["online_win"], tnow)
        if live:
            if r["cpu"] is not None and r["cpu"] >= lr["cpu_limit"]:
                reasons.append({"kind": "cpu", "severity": "warn", "value": r["cpu"], "threshold": lr["cpu_limit"],
                                "label": "高负载 ≥%d%%" % lr["cpu_limit"],
                                "tip": "CPU %s%% ≥ 生效阈值 %d%%（%s）" % (r["cpu"], lr["cpu_limit"], lr["src_cpu_limit"])})
            if r["temp"] is not None and r["temp"] >= lr["temp_limit"]:
                reasons.append({"kind": "temp", "severity": "bad", "value": r["temp"], "threshold": lr["temp_limit"],
                                "label": "过热 ≥%d°C" % lr["temp_limit"],
                                "tip": "温度 %s°C ≥ 生效阈值 %d°C（%s）" % (r["temp"], lr["temp_limit"], lr["src_temp_limit"])})
            if r["battery"] is not None and r["battery"] < lr["battery_stop"]:
                reasons.append({"kind": "battery", "severity": "warn", "value": r["battery"], "threshold": lr["battery_stop"],
                                "label": "低电量 <%d%%" % lr["battery_stop"],
                                "tip": "电量 %s%% < 生效阈值 %d%%（%s）" % (r["battery"], lr["battery_stop"], lr["src_battery_stop"])})
        else:
            if "mon_paused" in r.keys() and int(r["mon_paused"] or 0):
                continue  # 已暂停监控的离线设备不进需关注 / 不推 Webhook（恢复上报自动恢复）
            reasons.append({"kind": "offline", "severity": "off", "value": None, "threshold": None,
                            "label": "离线", "tip": "近 2×上报间隔（默认 30 分钟）无心跳"})
        if not reasons:
            continue
        vis = []
        for x in reasons:
            _until = ackmap.get((did, x["kind"])) or 0
            if _until:
                n_acked += 1
                if not include_acked:
                    continue
            y = dict(x)
            y["acked"] = bool(_until)
            y["acked_until"] = int(_until)
            vis.append(y)
        if not vis:
            continue
        items.append({
            "device_id": did,
            "name": (r["name"] or "").strip(),
            "group": (r["gname"] or "").strip(),
            "group_id": int(r["gid"] or 0),
            "online": bool(live),
            "last_seen": int(r["last_seen"] or 0),
            "cpu": r["cpu"], "temp": r["temp"], "battery": r["battery"],
            "reasons": vis,
            "row": r,
        })
    items.sort(key=lambda it: (0 if it["online"] else 1, -len(it["reasons"]),
                               -(it["cpu"] or 0), -(it["last_seen"] or 0)))
    return {"items": items, "acked_count": n_acked}


# ---------- 告警 Webhook ----------
_WEBHOOK_DNS_LOCK = threading.Lock()
_WEBHOOK_DNS_CACHE = {}
_WEBHOOK_DNS_TTL = 30


def _webhook_url_invalid():
    return "告警 Webhook 地址不合法：仅接受公网 http:// 或 https:// 地址（不允许凭据或本机/内网目标）"


def _webhook_host_is_public(host, port, schemes):
    """解析当前目标后只允许公网地址；直接给 IP 时不查询 DNS。失败不缓存。"""
    h = str(host or "").lower()
    if h.endswith("."):
        h = h[:-1]
    if not h:
        return False
    try:
        ip = ipaddress.ip_address(h)
        ips = [ip]
    except ValueError:
        if not h.isascii():
            try:
                ips = [ipaddress.ip_address(a) for a in socket.getaddrinfo(h, port, type=socket.SOCK_STREAM)]
            except (OSError, ValueError):
                return False
        else:
            ips = []
    def allowed(addr):
        mapped = getattr(addr, "ipv4_mapped", None) if getattr(addr, "version", 0) == 6 else None
        for target in (addr, mapped):
            if target is not None and (
                    not target.is_global or target.is_private or target.is_loopback or target.is_link_local
                    or target.is_multicast or target.is_unspecified or target.is_reserved):
                return False
        return True
    if ips:
        return all(allowed(a) for a in ips)
    key = (h, port)
    now_mono = time.monotonic()
    with _WEBHOOK_DNS_LOCK:
        cached = _WEBHOOK_DNS_CACHE.get(key)
    if cached and cached[0] > now_mono:
        return cached[1]
    try:
        ips = [ipaddress.ip_address(a) for a in dict.fromkeys(
            item[4][0] for item in socket.getaddrinfo(h, port, type=socket.SOCK_STREAM))]
    except (OSError, ValueError):
        return False
    ok = bool(ips) and all(allowed(a) for a in ips)
    if ok:
        with _WEBHOOK_DNS_LOCK:
            if len(_WEBHOOK_DNS_CACHE) >= 128:
                _WEBHOOK_DNS_CACHE.clear()
            _WEBHOOK_DNS_CACHE[key] = (now_mono + _WEBHOOK_DNS_TTL, True)
    return ok


def _webhook_connect_target(url):
    """返回 (解析协议, 主机头, 端口, 路径, [(地址族, IP), ...])；直连时只使用这里选出的地址。"""
    pu = urlparse(str(url or ""))
    scheme = (pu.scheme or "").lower()
    if scheme not in ("http", "https") or not pu.hostname:
        return None
    host = pu.hostname.lower()
    port = pu.port or (443 if scheme == "https" else 80)
    if not _webhook_host_is_public(host, port, (scheme,)):
        return None
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        addrs = list(dict.fromkeys((item[0], item[4][0].split("%")[0]) for item in infos))
        if not addrs or not _webhook_host_is_public(host, port, (scheme,)):
            return None
    else:
        addrs = [((socket.AF_INET6 if ip.version == 6 else socket.AF_INET), str(ip))]
    for family, addr in addrs:
        if family not in (socket.AF_INET, socket.AF_INET6):
            return None
        if not _webhook_host_is_public(addr, port, (scheme,)):
            return None
    # 路径/查询串保留原始大小写：钉钉加签的 sign 是 base64，大小写敏感（整串 lower() 会把签名弄坏）
    return scheme, host, port, (pu.path or "/") + (("?" + pu.query) if pu.query else ""), addrs


def _webhook_url_valid(url):
    """空串=关闭；保存/测试/重启读取/后台发送共用。仅公网 DNS 目标，拒绝凭据、控制字符和模糊 IP 写法。"""
    u = (url or "").strip()
    if not u:
        return ""
    if len(u) > 500 or any((ord(ch) < 33 or ord(ch) == 127) for ch in u):
        return None
    try:
        pu = urlparse(u)
    except Exception:
        return None
    if pu.scheme not in ("http", "https") or not pu.hostname:
        return None
    if pu.username or pu.password:
        return None
    if "\\" in u or "@" in pu.netloc or any(c.isspace() for c in u):
        return None
    try:
        port = pu.port or (443 if pu.scheme == "https" else 80)
    except ValueError:
        return None
    # 模糊/不符合 RFC 的数字主机名（2130706433、0x7f000001 等）不作为本地例外放行。
    if any(ord(c) > 127 for c in pu.hostname) or "。" in pu.hostname:
        return None
    try:
        ips = [ipaddress.ip_address(pu.hostname)]
    except ValueError:
        if not re.fullmatch(r"[a-z0-9.-]+", pu.hostname):
            return None
        try:
            if all(c in "0123456789." for c in pu.hostname):
                return None
        except Exception:
            return None
    if not _webhook_host_is_public(pu.hostname, port, (pu.scheme,)):
        return None
    return u

def _alert_webhook_text(it, rs, tnow):
    nm = it["name"] or it["device_id"]
    return ("【手机集群告警】%s（%s）%s：%s · %s"
            % (nm, it["device_id"], ALERT_KIND_NAMES.get(rs["kind"], rs["kind"]),
               rs["label"], rs["tip"])
            ) + " · " + time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(tnow))

def _alert_webhook_body(url, payload, text):
    """企业微信 / 钉钉群机器人用 {"msgtype":"text","text":{"content": ...}}；
    其他地址发通用 JSON（type/device_id/name/kind/value/threshold/message/time 等，另附 text 纯文本字段）。"""
    try:
        host = (urlparse(url).hostname or "").lower()
    except Exception:
        host = ""
    if host == "qyapi.weixin.qq.com" or host.endswith("dingtalk.com") or "oapi.dingtalk" in host:
        return {"msgtype": "text", "text": {"content": text}}
    return payload

def _dingtalk_sign(url, secret):
    """钉钉自定义机器人「加签」：URL 追加 timestamp(ms) 与 sign=urlencode(Base64(HMAC-SHA256(secret, ts+"\n"+secret)))。"""
    try:
        ts = str(int(time.time() * 1000))
        sig = base64.b64encode(hmac.new(secret.encode("utf-8"), (ts + "\n" + secret).encode("utf-8"),
                                        hashlib.sha256).digest()).decode("ascii")
        return url + ("&" if "?" in url else "?") + "timestamp=" + ts + "&sign=" + quote(sig, safe="")
    except Exception:
        return url


def _alert_webhook_post(url, body, timeout=5, secret=""):
    """固定已校验 IP 直连（不走环境代理、不自动重定向）；返回 (ok, err)，异常不回显目标或凭据。"""
    conn = None
    try:
        checked = _webhook_url_valid(url)
        if not checked:
            return False, "目标地址不在允许范围"
        if secret:
            # 只有钉钉机器人用「加签」（其他地址带 secret 也照常发送，不拼签名参数）
            _h = (urlparse(checked).hostname or "").lower()
            if _h.endswith("dingtalk.com") or "dingtalk" in _h:
                checked = _dingtalk_sign(checked, secret)
        pu = urlparse(checked)
        host = pu.hostname
        port = pu.port or (443 if pu.scheme == "https" else 80)
        # connect 时使用重新解析得到、已检查的 IP，避免把另一次 DNS 查询留给 HTTP 库。
        target = _webhook_connect_target(checked)
        if not target:
            return False, "目标地址不在允许范围"
        scheme, host, port, path, addrs = target
        ip, connect_ip = addrs[0]
        conn_cls = http.client.HTTPSConnection if scheme == "https" else http.client.HTTPConnection
        conn = conn_cls(host, port, timeout=timeout)
        conn._create_connection = lambda _target, timeout=None, source_address=None: socket.create_connection(
            (connect_ip, port), timeout=timeout, source_address=source_address)
        host_header = host if ip != socket.AF_INET6 else "[" + host + "]"
        payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
        conn.request("POST", path, body=payload, headers={
            "Host": host_header + (":%d" % port if port != (443 if scheme == "https" else 80) else ""),
            "Content-Type": "application/json; charset=utf-8", "User-Agent": "fleet-web-alert/1.0"})
        resp = conn.getresponse()
        st = int(resp.status or 0)
        if 300 <= st < 400:
            return False, "不支持自动重定向"
        if not (200 <= st < 300):
            return False, "http %s" % st
        raw = resp.read(8192)
        if raw.lstrip()[:1] == b"{":
            try:
                j = json.loads(raw.decode("utf-8", "replace"))
            except Exception:
                j = None
            if isinstance(j, dict):
                code = j.get("errcode")
                if code not in (None, 0, "0"):
                    # 企业微信 / 钉钉机器人 HTTP 200 但业务失败：只留 code + 清洗后的短 errmsg。
                    msg = re.sub(r"[A-Za-z][A-Za-z0-9+.-]*://[^\s<>\"']+", "(url)", str(j.get("errmsg") or ""))
                    msg = re.sub(r"[\x00-\x1f\x7f]+", " ", msg)[:80]
                    return False, ("errcode %s: %s" % (str(code)[:16], msg)).strip(": ")
                if j.get("errmsg") not in (None, "") and j.get("success") is False:
                    return False, "api rejected"
        return True, ""
    except (OSError, TimeoutError, socket.timeout, http.client.HTTPException):
        return False, "网络请求失败"
    except Exception:
        return False, "HTTP 请求失败"
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


# 告警 Webhook 状态机（alert_sent 一行一个 (device_id, kind)）：
#   status='sending' + lease_until：已被某次 scan 原子认领、正在投递；其它并发/重复 scan 直接跳过。
#   status='ok'  + next_attempt_at=成功时刻+30 分钟；status='fail' + next_attempt_at=失败时刻+10 分钟。
#   崩溃留下的 sending 行：租约过期后可被重新认领（attempts 自增，不会永久占坑）。
ALERT_WEBHOOK_LEASE = 20


def _alert_real_now(tnow):
    """实际当前时间（清理/落账用）；测试传入的模拟 tnow<=0 时沿用它，避免和真实 epoch 混算。"""
    if tnow is None:
        return int(time.time())
    try:
        tn = int(tnow)
    except Exception:
        return int(time.time())
    if tn <= 0:
        return tn
    return max(int(time.time()), tn)


def _alert_claim(key, tstamp):
    """原子认领并颁发随机 fencing token；到期但仍在 sending 的租约也可换代。返回新 lease_id 或 None。"""
    did, kind = key
    t = int(tstamp)
    lease_id = secrets.token_hex(16)
    try:
        nr = qx("UPDATE alert_sent SET status='sending', lease_until=?, next_attempt_at=?, "
                "attempts=COALESCE(attempts,0)+1, lease_id=?, updated_at=? WHERE device_id=? AND kind=? "
                "AND COALESCE(next_attempt_at,0)<=? AND (COALESCE(status,'ok')<>'sending' OR COALESCE(lease_until,0)<=?)",
                (t + ALERT_WEBHOOK_LEASE, t + ALERT_WEBHOOK_LEASE, lease_id, t, did, kind, t, t))
        return lease_id if nr == 1 else None
    except Exception:
        return False


def _alert_finish(key, lease_id, tstamp, ok, err=""):
    """只有仍持有未过期租约的 attempt 才结算；返回是否实际写入。

    2026-12-21 修复：旧判断 `t + LEASE > real_now` 写反了 —— 生产 tnow=now 时永远成立 →
    每次都 `pass` 不结算 → alert_sent 永远停在 sending → 每 60 秒重新 claim 并重发同一批告警。
    现在只要求有 lease_id（fencing token），租约是否仍有效交给 SQL 的 lease_until>? 守卫。"""
    did, kind = key
    if not lease_id:
        return False
    try:
        real_t = int(time.time())
        guard = " WHERE device_id=? AND kind=? AND status='sending' AND lease_id=? AND lease_until>?"
        params = (did, kind, lease_id, real_t)
        if ok:
            return qx("UPDATE alert_sent SET status='ok', sent_at=?, last_ok_at=?, next_attempt_at=?, lease_until=0, "
                      "last_err='', updated_at=?" + guard,
                      (real_t, real_t, real_t + ALERT_COOLDOWN, real_t) + params) == 1
        return qx("UPDATE alert_sent SET status='fail', next_attempt_at=?, lease_until=0, "
                  "last_err=?, updated_at=?" + guard,
                  (real_t + ALERT_WEBHOOK_FAIL_COOLDOWN, str(err or "")[:160], real_t) + params) == 1
    except Exception:
        return False


ALERT_WEBHOOK_DIGEST_MAX = 10   # 合并消息里最多逐条列 10 条告警，多余写「…另 N 条」


def _alert_digest_text(pairs, tnow):
    """把一轮扫描里所有新告警合成**一条**文本消息。"""
    lines = ["【手机集群告警】%d 条 · %s" % (len(pairs), time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(tnow)))]
    for idx, (it, rs) in enumerate(pairs[:ALERT_WEBHOOK_DIGEST_MAX], 1):
        lines.append("%d. %s（%s）%s：%s · %s" % (
            idx, it["name"] or it["device_id"], it["device_id"],
            ALERT_KIND_NAMES.get(rs["kind"], rs["kind"]), rs["label"], rs["tip"]))
    if len(pairs) > ALERT_WEBHOOK_DIGEST_MAX:
        lines.append("…另 %d 条，详见负载总览「需关注」" % (len(pairs) - ALERT_WEBHOOK_DIGEST_MAX))
    return "\n".join(lines)


def _alert_digest_payload(pairs, text, tnow):
    """通用 JSON 接收方：一条 digest 带本轮全部告警明细（企业微信 / 钉钉只用 text）。"""
    alerts = []
    for it, rs in pairs:
        alerts.append({
            "device_id": it["device_id"], "name": it["name"], "group": it["group"],
            "kind": rs["kind"], "kind_name": ALERT_KIND_NAMES.get(rs["kind"], rs["kind"]),
            "severity": rs["severity"], "label": rs["label"], "value": rs["value"],
            "threshold": rs["threshold"], "online": it["online"],
            "message": _alert_webhook_text(it, rs, tnow),
        })
    return {"type": "fleet_alert_digest", "count": len(alerts), "alerts": alerts,
            "message": text, "text": text, "time": int(tnow),
            "time_text": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(tnow))}


def alert_webhook_scan(tnow=None):
    """扫描一次「需关注」，把本轮到期的新告警**合并成一条** POST；返回成功发送的告警条数。

    - 只有 settings.alert_webhook_enabled == '1'（看板勾选「启用告警推送」，**默认关**）且 URL 合法才发送；
    - 去重持久化在 alert_sent（原子 claim → 成功冷却 30 分钟 / 失败冷却 10 分钟）；并发/重复/重启安全；
    - 一轮只发一条消息：先 claim 本轮全部到期 key，再合成一个 digest 发一次；成功逐个记 ok，失败整批记 fail。
    """
    tnow = now() if tnow is None else tnow
    if (db_setting("alert_webhook_enabled") or "0").strip() != "1":
        return 0
    url = _webhook_url_valid(db_setting("alert_webhook") or "")
    if not url:
        return 0
    _wh_secret = (db_setting("alert_webhook_secret") or "").strip()
    scan = _alert_scan(tnow=tnow)
    if not scan["items"]:
        return 0
    stamp = int(tnow)
    pairs = []
    for it in scan["items"]:
        for rs in it["reasons"]:
            pairs.append(((it["device_id"], rs["kind"]), it, rs))
    if not pairs:
        return 0
    claimed = []
    for key, it, rs in pairs:
        # 新 key 先插入占位（active 状态、冷却未到期），随后用带条件的原子 UPDATE 抢成 sending
        try:
            row = q("SELECT 1 AS x FROM alert_sent WHERE device_id=? AND kind=?", key, one=True)
            if row is None:
                # 占位：next_attempt_at=stamp（本轮已到期），status 临时 fail 使不处于 sending；随后 _alert_claim 原子抢成 sending。
                # 若在 INSERT 与 claim 之间另一 scan 抢到，则本 scan 的 claim 条件不满足而跳过（只发一次）。
                qx("INSERT OR IGNORE INTO alert_sent(device_id, kind, sent_at, status, next_attempt_at, lease_until, attempts, updated_at) "
                   "VALUES(?,?,0,'fail',?,0,0,?)", (key[0], key[1], stamp, stamp))
        except Exception:
            pass
        lease_id = _alert_claim(key, stamp)
        if lease_id:
            claimed.append((key, it, rs, lease_id))
    if not claimed:
        return 0
    rows = [(it, rs) for (_k, it, rs, _lid) in claimed]
    text = _alert_digest_text(rows, tnow)
    payload = _alert_digest_payload(rows, text, tnow)
    ok, err = _alert_webhook_post(url, _alert_webhook_body(url, payload, text),
                                  timeout=ALERT_WEBHOOK_TIMEOUT, secret=_wh_secret)
    n = 0
    for key, it, rs, lease_id in claimed:
        if not _alert_finish(key, lease_id, stamp, ok, err):
            continue  # 过期/已被重新认领：迟到结果不能改新 attempt 的冷却或审计。
        if ok:
            n += 1
            try:
                audit("system", "告警 Webhook", target=it["device_id"],
                      detail="%s · %s（合并推送共 %d 条）" % (rs["label"], rs["tip"], len(claimed)))
            except Exception:
                pass
    if not ok:
        try:
            print("[fleet] alert webhook failed: %d 条合并消息 %s（冷却 %d 秒）" %
                  (len(claimed), (err or "HTTP 请求失败")[:80], ALERT_WEBHOOK_FAIL_COOLDOWN), flush=True)
        except Exception:
            pass
    try:
        # 清理用实际当前时间，而不是本轮 tnow
        qx("DELETE FROM alert_sent WHERE COALESCE(next_attempt_at, sent_at)<? "
           "AND (COALESCE(status,'ok')<>'sending' OR COALESCE(lease_until,0)<=?)",
           (_alert_real_now(tnow) - 7 * 86400, _alert_real_now(tnow)))
    except Exception:
        pass
    return n


_ALERT_WEBHOOK_THREAD = {"started": False}
_ALERT_WEBHOOK_TLOCK = threading.Lock()

def _alert_webhook_loop():
    # 启动后稍等再扫，避免和启动阶段抢 DB / 备份；之后每 ALERT_WEBHOOK_INTERVAL 秒扫一次
    try:
        time.sleep(10)
    except Exception:
        pass
    while True:
        try:
            alert_webhook_scan()
            # 顺手清掉已到期的确认/静默行（查询本身按 until>now 过滤，清掉只是防止表无限增长）
            qx("DELETE FROM alert_ack WHERE until<=?", (now(),))
        except Exception as e:
            try:
                print("[fleet] alert webhook scan failed: %s" % e, flush=True)
            except Exception:
                pass
        time.sleep(ALERT_WEBHOOK_INTERVAL)

def start_alert_webhook_thread():
    """服务启动时调用一次：后台守护线程，不阻塞主线程。"""
    with _ALERT_WEBHOOK_TLOCK:
        if _ALERT_WEBHOOK_THREAD["started"]:
            return False
        _ALERT_WEBHOOK_THREAD["started"] = True
    try:
        threading.Thread(target=_alert_webhook_loop, name="fleet-alert-webhook", daemon=True).start()
        return True
    except Exception as e:
        with _ALERT_WEBHOOK_TLOCK:
            _ALERT_WEBHOOK_THREAD["started"] = False
        try:
            print("[fleet] alert webhook thread start failed: %s" % e, flush=True)
        except Exception:
            pass
        return False


def days_ago_ts(d):
    return now() - d * 86400

# ---------- 配置历史（模板 / 全局默认快照） ----------
CFG_HISTORY_KEEP = 50
_CFG_MISSING = object()
_CFG_DIFF_KEYS = ("rtmp", "width", "height", "fps", "bitrate_kbps", "codec", "gop",
                  "audio_rate", "audio_kbps", "orient", "orientation", "auto_start",
                  "reconnect", "screen_off", "report_sec", "cpu_limit", "temp_limit", "battery_stop")

def _cfg_json_obj(text):
    try:
        o = json.loads(text or "{}")
        return o if isinstance(o, dict) else {}
    except Exception:
        return {}

# ---------- 设备详情「编辑单设备覆盖」：JSON 校验（键白名单与 form_cfg 一致） ----------
OVERRIDE_MAX_BYTES = 16384
OVERRIDE_INT_RANGES = {"width": (64, 4096), "height": (64, 4096), "fps": (1, 60),
                       "bitrate_kbps": (100, 50000), "gop": (1, 60), "report_sec": (30, 86400),
                       "cpu_limit": (1, 100), "temp_limit": (20, 100), "battery_stop": (0, 100)}
OVERRIDE_BOOL_KEYS = ("auto_start", "reconnect", "screen_off")
OVERRIDE_KEYS = ("rtmp", "width", "height", "fps", "bitrate_kbps", "codec", "gop",
                 "auto_start", "reconnect", "screen_off", "report_sec",
                 "cpu_limit", "temp_limit", "battery_stop")

def parse_override_json(text):
    """解析并校验单设备覆盖 JSON。返回 (obj, err)：err 非空表示拒绝；obj 仅含白名单键。"""
    if text is None:
        text = ""
    if not isinstance(text, str):
        text = str(text)
    if len(text.encode("utf-8", "replace")) > OVERRIDE_MAX_BYTES:
        return None, "JSON 过大（上限 16KB）"
    if not text.strip():
        return None, "JSON 不能为空；如需清除覆盖请用「清除单设备覆盖」"

    def _bad_const(_x):
        raise ValueError("bad json constant")

    try:
        obj = json.loads(text, parse_constant=_bad_const)
    except Exception:
        return None, "不是合法 JSON：请检查引号、逗号与括号"
    if not isinstance(obj, dict):
        return None, "必须是 JSON 对象（{...}）"
    if not obj:
        return None, "JSON 不能为空对象；如需清除覆盖请用「清除单设备覆盖」"
    out = {}
    for k, v in obj.items():
        if not isinstance(k, str) or k not in OVERRIDE_KEYS:
            return None, "不支持的字段：%s（允许：%s）" % (str(k)[:40], "、".join(OVERRIDE_KEYS))
        if k == "rtmp":
            if not isinstance(v, str):
                return None, "rtmp 必须是字符串"
            v2 = v.strip()
            if len(v2) > 512:
                return None, "rtmp 最长 512 个字符"
            if any(ord(ch) < 32 or ord(ch) == 127 for ch in v2):
                return None, "rtmp 不能包含控制字符"
            if not v2:
                return None, "rtmp 不能为空字符串（不需要覆盖时请删除该键）"
            out[k] = v2
            continue
        if k == "codec":
            if not isinstance(v, str) or v.strip().lower() not in ("h264", "h265"):
                return None, "codec 只能是 h264 或 h265"
            out[k] = v.strip().lower()
            continue
        if k in OVERRIDE_BOOL_KEYS:
            if not isinstance(v, bool):
                return None, "%s 必须是 true / false" % k
            out[k] = v
            continue
        lo, hi = OVERRIDE_INT_RANGES[k]
        if isinstance(v, bool) or not isinstance(v, int):
            return None, "%s 必须是整数（%d–%d）" % (k, lo, hi)
        if v < lo or v > hi:
            return None, "%s 超出范围（%d–%d）" % (k, lo, hi)
        out[k] = int(v)
    return out, ""

def _cfg_json_clean(obj):
    """用于比较两份配置是否等价（与 _cfg_diff 同一规范 _cfg_norm_dict）：空串 / None 不算设置，键序无关。"""
    return json.dumps(_cfg_norm_dict(obj), ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)

def _cfg_norm_dict(obj):
    """配置归一（展示 / 确认 / 回滚 / 去重 / diff 共用同一规范）：
    - 只保留 dict；值为 None 或空串 '' 视为「未设置」删除（等同缺省键）；
    - 值按 JSON 语义原样比较（不过度做类型转换，避免 True 与 1 混同）；键序无关。"""
    if not isinstance(obj, dict):
        return {}
    return {str(k): v for k, v in obj.items() if v not in ("", None)}


def _cfg_diff(snap, cur):
    """字段级差异（归一后）：snap = 历史快照 dict，cur = 当前配置 dict；返回 [(key, 快照值, 当前值)]（缺键用 _CFG_MISSING）。
    归一规则与 _cfg_json_clean / 回滚「无需回滚」判定完全一致：空键、null/空串、键序都不产生差异。"""
    a = _cfg_norm_dict(snap)
    b = _cfg_norm_dict(cur)
    ks = [k for k in _CFG_DIFF_KEYS if k in a or k in b]
    ks += sorted(k for k in (set(a) | set(b)) if k not in ks)
    out = []
    for k in ks:
        va = a[k] if k in a else _CFG_MISSING
        vb = b[k] if k in b else _CFG_MISSING
        if va != vb:
            out.append((k, va, vb))
    return out

def _cfg_fmt(v, maxlen=120):
    if v is _CFG_MISSING:
        return "（未设置）"
    if isinstance(v, bool):
        return "开" if v else "关"
    if v is None:
        return "（空）"
    s = str(v)
    if s == "":
        return "（空）"
    return s if len(s) <= maxlen else (s[:maxlen] + "…")

def config_history_add(kind, ref_id, name, json_text, actor, ts=None, con=None, keep=None):
    """写入一条配置快照（kind: template / global），同一 kind+ref 只保留最近 keep 条（默认 CFG_HISTORY_KEEP）。

    con 非空：在调用方已开启的事务（BEGIN IMMEDIATE）里插入并裁剪，由调用方提交/回滚；
    插入或裁剪失败直接抛出（事务回滚），不会留下「插入成功但裁剪失败」的半成品。
    con 为空：独立连接单事务完成插入 + 裁剪。"""
    kind = str(kind or "").strip()[:32]
    ref_id = str(ref_id or "").strip()[:64]
    if kind not in ("template", "global") or not isinstance(json_text, str):
        return 0
    try:
        ts = int(ts) if ts is not None else now()
    except Exception:
        ts = now()
    keep_n = CFG_HISTORY_KEEP if keep is None else int(keep)
    if keep_n < 0:
        keep_n = 0
    ins = ("INSERT INTO config_history(kind,ref_id,name,json,actor,ts) VALUES(?,?,?,?,?,?)",
           (kind, ref_id, _cut_text(name, 64), json_text, _cut_text(actor, 64), ts))
    # 裁剪按 id 稳定：保留最近 keep_n 条（ts 新优先，同 ts 取 id 大者），其余删除。
    if _db_is_mysql():
        # MariaDB 不支持 IN 子查询里带 LIMIT：套一层派生表再 NOT IN
        cut = ("DELETE FROM config_history WHERE kind=? AND ref_id=? AND id NOT IN ("
               "SELECT id FROM (SELECT id FROM config_history WHERE kind=? AND ref_id=? "
               "ORDER BY ts DESC, id DESC LIMIT ?) AS keep_t)",
               (kind, ref_id, kind, ref_id, keep_n))
    else:
        cut = ("DELETE FROM config_history WHERE kind=? AND ref_id=? AND id NOT IN ("
               "SELECT id FROM config_history WHERE kind=? AND ref_id=? ORDER BY ts DESC, id DESC LIMIT ?)",
               (kind, ref_id, kind, ref_id, keep_n))
    if con is not None:
        con.execute(*ins)
        con.execute(*cut)
        return 1
    # 独立调用：尽力写入，不因历史失败影响主操作（与原行为一致）。
    own = _db_raw_connect()
    try:
        own.execute("PRAGMA busy_timeout=5000")
        own.execute("PRAGMA synchronous=NORMAL")
        own.execute("BEGIN IMMEDIATE")
        own.execute(*ins)
        own.execute(*cut)
        own.commit()
        return 1
    except Exception:
        try:
            own.execute("ROLLBACK")
        except Exception:
            pass
        return 0
    finally:
        try:
            own.close()
        except Exception:
            pass

def config_history_label(row, current_name=""):
    """历史快照名优先；仅旧库无名时回退当前模板名 / ref_id，不回写旧行。"""
    name = str(row["name"] or "").strip()
    if name:
        return name
    return str(current_name or "").strip() or str(row["ref_id"] or "") or "（未记录名称）"

# 操作日志页的聚合统计（总数 / 按日分组 / 24h 统计 / 动作候选 / 操作人候选）短 TTL 缓存：
# 200k 行 × 180 天时同一筛选每 15 秒内只算一次；key 含全部筛选参数与本地自然日，避免筛选串用 / 跨日复用。
_AUDIT_STAT_CACHE = {}
_AUDIT_STAT_LOCK = threading.Lock()
_AUDIT_STAT_TTL = 15

def _audit_stat_cached(key, compute):
    t = now()
    with _AUDIT_STAT_LOCK:
        hit = _AUDIT_STAT_CACHE.get(key)
        if hit and hit[0] > t:
            return hit[1]
    val = compute()
    with _AUDIT_STAT_LOCK:
        if len(_AUDIT_STAT_CACHE) > 64:
            for k in [k for k, v in _AUDIT_STAT_CACHE.items() if v[0] <= t]:
                _AUDIT_STAT_CACHE.pop(k, None)
            if len(_AUDIT_STAT_CACHE) > 128:
                _AUDIT_STAT_CACHE.clear()
        _AUDIT_STAT_CACHE[key] = (t + _AUDIT_STAT_TTL, val)
    return val

# ---------- 模板 ----------
_cache = {}
def tpl(name, repl):
    if name not in _cache:
        with open(os.path.join(TPL, name), encoding="utf-8") as f:
            _cache[name] = f.read()
    out = _cache[name]
    # 单次扫描替换：避免用户输入里刚好含 {{OTHER_KEY}} 被二次替换成 raw HTML
    return re.sub(r"\{\{([A-Za-z0-9_]+)\}\}", lambda m: repl.get(m.group(1), m.group(0)), out)

def page_login(msg="", locked="", username="", lcsrf="", brand="models.jianghugs.shop"):
    return tpl("login.html", {"ERROR": ('<div class="err"><span>⚠</span><span>%s</span></div>' % html.escape(msg)) if msg else "",
                              "LOCKED": locked, "USERNAME": html.escape(username),
                              "LCSRF": html.escape(lcsrf),
                              "BRAND": html.escape(brand or "models.jianghugs.shop")})

USERMENU = ('<div class="umenu"><span class="un"><b>%s</b></span><span>%s</span>'
            '<a href="/me">改密</a>%s'
            '<form class="logoutf" method="post" action="/logout">'
            '<input type="hidden" name="csrf" value="%s">'
            '<button type="submit" class="out">登出</button></form></div>')

# ---------- 请求处理 ----------
# 全局脚本 /static/app.js（templates/app.js）：未保存保护 / 设备行自动保存 / 草稿 / 设备页筛选 AJAX。
# 页面不再有内联 <script>，CSP 用 script-src 'self' 放行同源外部脚本。
_CSP_SCRIPT_SRC = "script-src 'self'"
_INLINE_SCRIPT_RE = re.compile(r"<script\b([^>]*)>(.*?)</script\s*>", re.I | re.S)


def _inline_script_csp_src(body):
    """为页面内非 src 的可执行 <script> 块计算 CSP sha256 白名单（application/json 等数据块跳过）。"""
    hashes = []
    if not isinstance(body, str) or "<script" not in body.lower():
        return ""
    for attrs, content in _INLINE_SCRIPT_RE.findall(body):
        al = attrs.lower()
        if "src=" in al:
            continue
        mt = re.search(r"\btype\s*=\s*(['\"]?)([a-z0-9/+.-]+)\1", al)
        if mt and mt.group(2) not in ("text/javascript", "application/javascript", "module"):
            continue
        h = base64.b64encode(hashlib.sha256(content.encode("utf-8")).digest()).decode("ascii")
        tok = "'sha256-%s'" % h
        if tok not in hashes:
            hashes.append(tok)
    return (" " + " ".join(hashes)) if hashes else ""


class H(BaseHTTPRequestHandler):
    server_version = "fleet"
    sys_version = ""
    protocol_version = "HTTP/1.1"
    timeout = 20

    def log_message(self, fmt, *args):
        # 日志只留 path，不写完整 query：下载码 ?k= / 一次性密码 ?secret= 不能落盘
        try:
            target = urlparse(getattr(self, "path", "") or "").path or ""
            if target == "/healthz" or target.startswith("/static/"):
                return
            msg = fmt % args
            msg = re.sub(r'([^\s"?]*)\?[^\s"]*', r'\1', msg)
            try:
                who = client_ip(self)
            except Exception:
                who = (self.client_address[0] if self.client_address else "")
            sys.stderr.write("%s - %s\n" % (who, msg))
        except Exception:
            pass

    # ---- 基础 ----
    def _referer_theme_path(self):
        """POST 渲染 HTML（确认页 / 错误页）时给主题切换用的「下一跳」：同源 Referer 的 path+query，否则 ""。"""
        ref = (self.headers.get("Referer") or "").strip()
        if not ref:
            return ""
        try:
            ru = urlparse(ref)
            host = (self.headers.get("Host") or "").strip().lower()
            hn = (urlparse("//" + host).hostname or "") if host else ""
            if ru.scheme not in ("http", "https") or not hn or (ru.hostname or "").lower() != hn.lower():
                return ""
            pth = (ru.path or "/") + (("?" + ru.query) if ru.query else "")
            if (not pth.startswith("/") or pth.startswith("//") or len(pth) > 300 or "\\" in pth
                    or not re.fullmatch(r"/[A-Za-z0-9_\-.~!$&'()*+,;=:@%/?]*", pth)):
                return ""
            return pth
        except Exception:
            return ""

    def _send(self, code, body, ctype="text/html; charset=utf-8", extra=None):
        if isinstance(body, str) and ctype.startswith("text/html"):
            # POST 渲染的 HTML（确认页 / 错误页）不能把 POST-only 的 self.path 当 next（GET 会 404）：
            # 确认页用 spec 的 back，其它 POST 页面用同源 Referer 的 path，最后兜底 "/"
            if self.command in ("GET", "HEAD"):
                tp_raw = self.path
            else:
                tp_raw = getattr(self, "_theme_next", "") or self._referer_theme_path() or "/"
            # next 只取 path+query（安全过滤在 theme_apply 内）；禁止指回 /theme 自身
            try:
                _tu = urlparse(tp_raw or "/")
                tpath = (_tu.path or "/") + (("?" + _tu.query) if _tu.query else "")
                if tpath.split("?", 1)[0] in ("/theme", "/theme/"):
                    tpath = "/"
                if not tpath.startswith("/") or tpath.startswith("//"):
                    tpath = "/"
            except Exception:
                tpath = "/"
            if "<html" in body.lower() and 'id="theme-def"' not in body:
                body = theme_apply(body, theme_id_from_cookie(self.headers.get("Cookie")), tpath)
        data = body.encode("utf-8") if isinstance(body, str) else body
        extra = list(extra or [])
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        if not any(k.lower() == "cache-control" for k, _ in extra):
            self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Robots-Tag", "noindex, nofollow")
        self.send_header("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
        _csp_ss = (_CSP_SCRIPT_SRC + _inline_script_csp_src(body)) if (isinstance(body, str) and ctype.startswith("text/html")) else _CSP_SCRIPT_SRC
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
                         + _csp_ss + "; form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
        for k, v in extra:
            self.send_header(k, v)
        if self.command == "POST" and urlparse(self.path or "").path.rstrip("/") == "/login":
            # 所有回给登录 POST 的响应只留一枚登录 CSRF Set-Cookie：失败页面为新 token，其余清旧。
            if not any(k.lower() == "set-cookie" and str(v).lstrip().startswith(LOGIN_CSRF_COOKIE + "=") for k, v in extra):
                for k, v in self._login_csrf_clear:
                    self.send_header(k, v)
        self.end_headers()
        self._resp_sent = True
        if self.command != "HEAD":
            try:
                self.wfile.write(data)
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                self.close_connection = True


    def send_apk(self, u):
        # 多版本：优先版本库里的当前版本；老部署/兼容入口 DATA/dl/push.apk 仍兜底
        fp, _apk_entry = _apk_current_file()
        if not fp:
            return self._send(404, "push.apk 还没上传", "text/plain; charset=utf-8")
        k = (parse_qs(u.query).get("k") or [""])[0]
        need = self.setting("dl_key") or ""
        logged = self.current()
        ip = client_ip(self)
        if not logged and not (k and need and ct_eq(k, need)):
            if _dl_rate(ip):
                return self._send(429, "下载码尝试次数过多，请 15 分钟后再试", "text/plain; charset=utf-8")
            _dl_rate(ip, bad=True)
            body = ('<!doctype html><meta charset="utf-8"><title>需要下载码</title>'
                    '<body style="background:#080a0c;color:#e6edf3;font:14px/1.7 system-ui;padding:28px">'
                    '<h3>需要下载码</h3><p>请在链接末尾带上 <code>?k=下载码</code>，下载码见看板「设备」页。</p></body>')
            return self._send(403, body)
        _dl_rate(ip, reset=True)
        _via = "login" if logged else "key"
        _ver_label = (_apk_entry or {}).get("version") or _apk_legacy_ver() or ""
        print("[fleet] apk download ip=%s via=%s version=%s" % (ip, _via, _ver_label or "?"), flush=True)
        # 鉴权通过后才解析 Range / If-*；尺寸与 mtime 一律取自已打开 fd 的 os.fstat（避免 TOCTOU）
        try:
            fh = open(fp, "rb")
        except Exception:
            return self._send(404, "push.apk 还没上传", "text/plain; charset=utf-8")
        try:
            st = os.fstat(fh.fileno())
            size = int(st.st_size)
            etag = '"%x-%x"' % (st.st_mtime_ns, size)
            base_extra = [("Accept-Ranges", "bytes"), ("ETag", etag),
                          ("Cache-Control", "private, no-cache"),
                          ("Content-Disposition", 'attachment; filename="push.apk"'),
                          ("X-Content-Type-Options", "nosniff"), ("Referrer-Policy", "no-referrer")]
            inm = self.headers.get("If-None-Match") or ""
            for _tag in inm.split(","):
                _t = _tag.strip()
                if _t and (_t == "*" or _t == etag or _t == ("W/" + etag)):
                    self.send_response(304)
                    for hk, hv in base_extra:
                        if hk != "Content-Disposition" and hk != "Cache-Control":
                            self.send_header(hk, hv)
                    self.send_header("Cache-Control", "private, no-cache")
                    self.end_headers()
                    self._resp_sent = True
                    return
            start, end = 0, max(0, size - 1)
            partial = False
            rh = (self.headers.get("Range") or "").strip()
            ir = (self.headers.get("If-Range") or "").strip()
            if rh and (not ir or ir == etag):
                spec = None
                # 只支持单段 Range：bytes=a-b / bytes=a- / bytes=-n；多段或非法按 RFC 忽略 → 200 全量
                if rh.lower().startswith("bytes=") and "," not in rh:
                    _sp = rh[6:].strip()
                    _a, _sep, _b = _sp.partition("-")
                    _a, _b = _a.strip(), _b.strip()
                    # 数字长度上限 18 位：避免 int() 超过 4300 位抛 ValueError → 500；超长视为非法 Range 忽略
                    if (_sep and (_a == "" or (_a.isdigit() and len(_a) <= 18))
                            and (_b == "" or (_b.isdigit() and len(_b) <= 18))
                            and not (_a == "" and _b == "")):
                        if _a == "":
                            _n = int(_b)
                            if _n > 0 and size > 0:
                                spec = (max(0, size - _n), size - 1)
                        else:
                            _s = int(_a)
                            _e = int(_b) if _b else size - 1
                            if _b and _s > _e:
                                _e = None  # 首尾倒置 = 非法 Range，按 RFC 忽略 → 200 全量
                            if _e is not None:
                                if _s >= size:
                                    spec = "unsat"  # 起点越界 = 不可满足 → 416
                                else:
                                    spec = (_s, min(_e, size - 1))
                if spec == "unsat":
                    self.send_response(416)
                    self.send_header("Content-Range", "bytes */%d" % size)
                    self.send_header("Content-Length", "0")
                    for hk, hv in base_extra:
                        if hk not in ("Content-Disposition", "Cache-Control"):
                            self.send_header(hk, hv)
                    self.send_header("Cache-Control", "private, no-cache")
                    self.end_headers()
                    self._resp_sent = True
                    return
                if isinstance(spec, tuple):
                    start, end = spec
                    partial = True
            length = (end - start + 1) if size > 0 else 0
            if partial:
                self.send_response(206)
                self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, size))
            else:
                self.send_response(200)
            self.send_header("Content-Type", "application/vnd.android.package-archive")
            self.send_header("Content-Length", str(length))
            for hk, hv in base_extra:
                self.send_header(hk, hv)
            self.end_headers()
            self._resp_sent = True
            # 下载成功写审计：不记录下载码明文，只记版本 / 方式 / 来源 IP / UA
            if self.command == "GET" and (not partial or start == 0):
                try:
                    _ua = re.sub(r"[\x00-\x1f\x7f]+", " ", str(self.headers.get("User-Agent") or ""))[:120]
                    _det = "版本 %s · 文件 %s · %.1f MB · 方式 %s" % (
                        ("v" + _ver_label) if _ver_label else "未知",
                        os.path.basename(fp), size / 1048576.0, _via)
                    if _ua:
                        _det += " · UA " + _ua
                    audit(logged["username"] if logged else "下载码", "下载 APK",
                          target=("v" + _ver_label) if _ver_label else "", detail=_det, ip=ip)
                except Exception:
                    pass
            if self.command == "HEAD" or length <= 0:
                return
            fh.seek(start)
            left = length
            try:
                while left > 0:
                    chunk = fh.read(min(262144, left))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                self.close_connection = True
        finally:
            try:
                fh.close()
            except Exception:
                pass

    def redirect(self, loc, extra=None):
        # 登录 POST 的 303（包括成功）也要清除旧登录令牌，和 _send 的错误页保持同一语义。
        if self.command == "POST" and urlparse(self.path or "").path.rstrip("/") == "/login":
            extra = list(extra or []) + self._login_csrf_clear
        # 防 CRLF 响应头注入 / 非 latin-1 头崩溃：非法 Location 退化成 /
        if not isinstance(loc, str) or any(c in loc for c in "\r\n") or "\\" in loc:
            loc = "/"
        if not loc.startswith("/") or loc.startswith("//"):
            loc = "/"
        try:
            loc.encode("latin-1")
        except Exception:
            loc = "/"
        self.send_response(303)
        self.send_header("Location", loc)
        self.send_header("Content-Length", "0")
        for k, v in (extra or []):
            self.send_header(k, v)
        self.end_headers()
        self._resp_sent = True

    # ---- 会话 ----
    def is_https(self):
        # 只有来自受信代理（_is_trusted_proxy：本机回环或 TRUSTED_PROXIES）的请求才采信转发头；
        # 局域网/公网直连 8093 的一律按 HTTP 处理，避免任意客户端用 X-Forwarded-Proto 伪造 https。
        peer = self.client_address[0] if self.client_address else ""
        if peer.startswith("::ffff:"):
            peer = peer[7:]
        if not _is_trusted_proxy(peer):
            return False
        # 反代（Cloudflare/Caddy）会带 X-Forwarded-Proto
        proto = (self.headers.get("X-Forwarded-Proto") or "").split(",")[0].strip().lower()
        if proto:
            return proto == "https"
        return bool(self.headers.get("CF-Connecting-IP"))

    def public_origin(self):
        """公网原点：settings.public_url（校验通过才用）优先，否则用校验过的 Host 头，异常时兜底默认域名。"""
        pub = (self.setting("public_url") or "").strip().rstrip("/")
        if re.fullmatch(r"https?://[A-Za-z0-9.\-:\[\]]{1,255}(/[A-Za-z0-9._~/\-]*)?", pub):
            return pub
        host = (self.headers.get("Host") or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9.\-:\[\]]{1,255}", host):
            host = "models.jianghugs.shop"
        return ("https://" if self.is_https() else "http://") + host

    def cookie_set(self, sid, ttl):
        # HTTPS 下用 __Host- 前缀 + Secure；HTTP 下必须退回普通 Cookie，否则浏览器拒收导致登录后又跳回 /login
        if self.is_https():
            return [("Set-Cookie", "%s=%s; Path=/; Max-Age=%d; Secure; HttpOnly; SameSite=Lax" % (COOKIE, sid, ttl))]
        return [("Set-Cookie", "%s=%s; Path=/; Max-Age=%d; HttpOnly; SameSite=Lax" % (COOKIE_LOCAL, sid, ttl))]

    def cookie_clear(self):
        return [("Set-Cookie", "%s=; Path=/; Max-Age=0; Secure; HttpOnly; SameSite=Lax" % COOKIE),
                ("Set-Cookie", "%s=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax" % COOKIE_LOCAL)]

    def cookie_sid(self):
        raw = self.headers.get("Cookie") or ""
        for part in raw.split(";"):
            k, _, v = part.strip().partition("=")
            if k in (COOKIE, COOKIE_LOCAL):
                return v
        return ""

    def login_csrf_cookie(self):
        raw = self.headers.get("Cookie") or ""
        for part in raw.split(";"):
            k, _, v = part.strip().partition("=")
            if k == LOGIN_CSRF_COOKIE:
                return v
        return ""

    def send_login(self, code=200, msg="", locked="", username="", retry_after=None):
        """每次渲染登录页都生成新 token 并覆盖 cookie，POST 的各退出路径也须替换或清除它。
        部分浏览器隐私模式会给同站表单发 Origin: null 且不带 Referer，靠这个 token 仍可验证来源。"""
        tok = secrets.token_urlsafe(24)
        ck = "%s=%s; Path=/; Max-Age=3600; HttpOnly; SameSite=Lax" % (LOGIN_CSRF_COOKIE, tok)
        if self.is_https():
            ck += "; Secure"
        extra = [("Set-Cookie", ck)]
        if retry_after is not None:
            try:
                extra.append(("Retry-After", str(max(1, int(retry_after)))))
            except Exception:
                pass
        try:
            _brand = urlparse(self.public_origin()).hostname or "models.jianghugs.shop"
        except Exception:
            _brand = "models.jianghugs.shop"
        return self._send(code, page_login(msg, locked, username, lcsrf=tok, brand=_brand),
                          "text/html; charset=utf-8", extra)

    def login_csrf_clear(self):
        ck = "%s=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax" % LOGIN_CSRF_COOKIE
        if self.is_https():
            ck += "; Secure"
        return [("Set-Cookie", ck)]

    def session(self):
        sid = self.cookie_sid()
        if not sid:
            return None
        row = q("SELECT s.*, u.username, u.role, u.active, u.must_change FROM sessions s "
                "JOIN users u ON u.id=s.uid WHERE s.sid_hash=? AND s.expires_at>?",
                (sid_hash(sid), now()), one=True)
        if not row or not row["active"]:
            return None
        # last_seen 写入按 60 秒节流：条件 UPDATE 只在超过 60s 未更新时才写
        t = now()
        if t - (row["last_seen"] or 0) >= 60:
            q("UPDATE sessions SET last_seen=? WHERE sid_hash=? AND last_seen<?", (t, row["sid_hash"], t - 59))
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
        return bool(tok) and ct_eq(tok, u["csrf"])

    # ---- 破坏性操作：服务端确认页（CSP script-src 'none'，无 JS confirm） ----
    # path -> 该操作要求的最小权限（与各 handler 内的权限判断一致；无权限仍交回原 handler 返回 403）
    _CONFIRM_PATHS = {
        "/devices/delete": "token",
        "/devices/reject": "approve",
        "/devices/revoke": "token",
        "/devices/bulk-revoke": "token",
        "/devices/batch-approve": "approve",
        "/devices/bulk-group": "approve",
        "/devices/rotate-dlkey": "approve",
        "/devices/clear-cfg": "dispatch",
        "/devices/bulk-clear-cfg": "dispatch",
        "/devices/bulk-delete": "token",
        "/devices/purge-revoked": "approve",
        "/register-key": "token",
        "/groups/delete": "dispatch",
        "/groups/apply": "dispatch",
        "/groups/save": "dispatch",
        "/templates/delete": "dispatch",
        "/templates/default": "dispatch",
        "/dispatch/apply": "dispatch",
        "/config-history/rollback": "dispatch",
        "/users/resetpw": "users",
        "/users/toggle": "users",
        "/users/role": "users",
        "/sessions/kick": "users",
        "/mcp/token/rotate": "token",
        "/devices/apk/switch": "token",
        "/devices/apk/delete": "token",
    }

    def _safe_back(self, raw, allow=("/groups", "/"), default="/groups"):
        """校验 POST 表单里的 back：只接受站内 ASCII 路径（可带 query），且路径在 allow 前缀内。"""
        raw = (raw or "").strip()
        if (not raw or len(raw) > 300 or "\\" in raw or "\r" in raw or "\n" in raw
                or not raw.startswith("/") or raw.startswith("//")
                or not re.fullmatch(r"/[A-Za-z0-9_\-.~!$&'()*+,;=:@%/?]*", raw)):
            return default
        pth = urlparse(raw).path or "/"
        if not any(pth == pre or pth.startswith(pre + "/") for pre in allow):
            return default
        return raw

    def _dev_brief(self, ids, limit=20, total=None, names=None):
        """批量/下发审计用：前 limit 个设备，固定格式「显示名（APK 设备号）」+ 共 N 台。
        每条都带「（device_id）」：设备详情页「最近操作」的 _ev_b 按这个格式精确回溯批量/下发事件。
        names=（可选）删除前抓到的 {device_id: name} 快照：设备行已删掉时仍能写回显示名。"""
        ids = [str(x) for x in (ids or []) if x]
        if not ids:
            return "共 0 台"
        nm = dict(names) if names is not None else {}
        if names is None:
            for i in range(0, len(ids), 300):
                ch = ids[i:i + 300]
                for r in q("SELECT device_id, name FROM devices WHERE device_id IN (%s)" % ",".join("?" * len(ch)),
                           tuple(ch)):
                    nm[r["device_id"]] = (r["name"] or "").strip()
        parts = []
        for d in ids[:limit]:
            n = nm.get(d) or "未填 ADB 序列号"
            parts.append("%s（%s）" % (n, d))
        return "、".join(parts) + " · 共 %d 台" % (len(ids) if total is None else int(total))

    # ---- 设备页批量操作目标解析（手勾 ids / 全选筛选结果 select_all=1 共用） ----
    def _dev_filter_form(self, form):
        """批量表单携带的当前筛选参数（h_q/h_fgroup/h_st/h_fver/h_fcfg/h_alert）→ (q, fgroup, st, fver, fcfg, alert)。"""
        def _g(name):
            v = (form.get(name) or [""])[0]
            return ("" if v is None else str(v)).strip()
        al = _g("h_alert").lower()
        if al not in ("hot", "temp", "low", "offline", "any"):
            al = ""
        return (_g("h_q")[:64], _g("h_fgroup"), _g("h_st"), _g("h_fver"), _g("h_fcfg"), al)

    @staticmethod
    def _alert_filter_ok(it, alert):
        """告警筛选统一语义（与 _alert_scan 唯一来源）：hot/temp/low 只保留在线且该 kind 的未确认项；
        offline 只保留离线未确认项；any 全部未确认项。"""
        rs = it.get("reasons") or []
        if not rs:
            return False
        if alert == "any":
            return True
        if alert == "offline":
            return any(r.get("kind") == "offline" for r in rs)
        want = {"hot": "cpu", "temp": "temp", "low": "battery"}.get(alert or "")
        if not want:
            return False
        return bool(it.get("online")) and any(r.get("kind") == want for r in rs)

    def _alert_filter_ids(self, alert, tnow=None):
        """基于 _alert_scan(tnow) 的未确认项，按统一语义返回设备 id 列表；alert 为空返回 None。"""
        if alert not in ("hot", "temp", "low", "offline", "any"):
            return None
        return [it["device_id"] for it in _alert_scan(tnow=tnow)["items"] if self._alert_filter_ok(it, alert)]

    def _devices_where(self, kw, fgroup, st, fver, fcfg, include_state=True, alert=None, tnow=None):
        """设备页已认证设备筛选唯一口径：page_devices / 批量全选筛选结果 / 确认页 / CSV 共用同一段 SQL。
        参数归一化与 page_devices 一致；返回 (wsql, args)。
        include_state=False 时忽略 st / fcfg / alert（供 page_devices 的 cnt_all / cnt_on 统计口径用）。
        alert: hot|temp|low|offline|any 采用 _alert_scan 同一来源（未确认项）。"""
        kw = (kw or "").strip()[:64]
        try:
            fgroup = int(fgroup or 0)
        except Exception:
            fgroup = 0
        if fgroup < -1:
            fgroup = 0
        if fgroup > 0:
            try:
                if not q("SELECT 1 FROM groups WHERE id=?", (fgroup,), one=True):
                    fgroup = 0
            except Exception:
                pass
        st = (st or "").strip().lower()
        if st not in ("online", "offline"):
            st = ""
        fver = (fver or "").strip().lower()
        if fver not in ("old", "latest"):
            fver = ""
        latest_apk = latest_apk_ver()
        if not latest_apk:
            fver = ""
        fcfg = (fcfg or "").strip().lower()
        if fcfg != "pending":
            fcfg = ""
        where = ["d.approved=1"]
        args = []
        if kw:
            like = "%" + kw.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            where.append("(coalesce(d.name,'') LIKE ? ESCAPE '\\' OR d.device_id LIKE ? ESCAPE '\\' "
                         "OR coalesce(d.note,'') LIKE ? ESCAPE '\\' OR coalesce(d.model,'') LIKE ? ESCAPE '\\' "
                         "OR coalesce(d.app_ver,'') LIKE ? ESCAPE '\\' "
                         "OR (COALESCE(d.pos,0)<>0 AND CAST(d.pos AS CHAR) LIKE ? ESCAPE '\\'))")
            args += [like, like, like, like, like, like]
        if fver and latest_apk:
            if fver == "latest":
                where.append("coalesce(d.app_ver,'')=?")
                args.append(latest_apk)
            else:
                where.append("(coalesce(d.app_ver,'')='' OR coalesce(d.app_ver,'')<>?)")
                args.append(latest_apk)
        if fgroup > 0:
            where.append("d.group_id=?")
            args.append(fgroup)
        elif fgroup == -1:
            where.append("(d.group_id=0 OR d.group_id NOT IN (SELECT id FROM groups))")
        if include_state:
            cut = now()
            if st == "online":
                where.append("(d.last_seen IS NOT NULL AND d.last_seen > ? - COALESCE(CASE WHEN d.online_win>0 THEN d.online_win END,1800))")
                args.append(cut)
            elif st == "offline":
                where.append("(d.last_seen IS NULL OR d.last_seen <= ? - COALESCE(CASE WHEN d.online_win>0 THEN d.online_win END,1800))")
                args.append(cut)
            if fcfg == "pending":
                where.append(cfg_pending_sql("d"))
            if alert in ("hot", "temp", "low", "offline", "any"):
                _cut = now() if tnow is None else tnow
                _aids = self._alert_filter_ids(alert, _cut)
                if _aids:
                    where.append("d.device_id IN (" + ",".join("?" for _ in _aids) + ")")
                    args += _aids
                else:
                    where.append("0")
        return " AND ".join(where), args

    def _devices_bulk_ids(self, form, max_n=20000):
        """批量操作目标设备 id：手勾 ids（去重保序）+ select_all=1 时按 h_* 当前筛选展开全部已认证设备。
        返回 (ids, selall)。不做 approved 过滤：由各调用按自身语义筛选（备注 / 清覆盖只看已认证）。"""
        ids, seen = [], set()
        for x in (form.get("ids") or []):
            x = str(x or "").strip()
            if x and len(x) <= 128 and x not in seen:
                seen.add(x)
                ids.append(x)
                if len(ids) >= max_n:
                    break
        selall = (form.get("select_all") or [""])[0] == "1"
        if selall:
            kw, fg, st, fver, fcfg, al = self._dev_filter_form(form)
            wsql, wargs = self._devices_where(kw, fg, st, fver, fcfg, alert=al)
            for r in q("SELECT d.device_id FROM devices d WHERE " + wsql + " ORDER BY d.device_id", tuple(wargs)):
                if r["device_id"] not in seen:
                    seen.add(r["device_id"])
                    ids.append(r["device_id"])
                    if len(ids) >= max_n:
                        break
        return ids, selall

    def _devices_approved_subset(self, ids):
        """从 ids 里筛出仍存在的已认证设备（保序；300 一批查询）。"""
        out, seen = [], set()
        for i in range(0, len(ids), 300):
            ch = ids[i:i + 300]
            got = {r["device_id"] for r in q(
                "SELECT device_id FROM devices WHERE approved=1 AND device_id IN (%s)"
                % ",".join("?" * len(ch)), tuple(ch))}
            for d in ch:
                if d in got and d not in seen:
                    seen.add(d)
                    out.append(d)
        return out

    def _devices_existing_subset(self, ids):
        """从 ids 里筛出仍存在的设备（已认证 / 待认证都算；保序；300 一批查询）。"""
        out, seen = [], set()
        for i in range(0, len(ids), 300):
            ch = ids[i:i + 300]
            got = {r["device_id"] for r in q(
                "SELECT device_id FROM devices WHERE device_id IN (%s)"
                % ",".join("?" * len(ch)), tuple(ch))}
            for d in ch:
                if d in got and d not in seen:
                    seen.add(d)
                    out.append(d)
        return out

    def _devices_back(self, form):
        """批量 POST 的返回地址：只接受设备页 / 详情页 / 移动页的站内路径。"""
        back = (form.get("back") or [""])[0]
        if not (back == "/devices" or back.startswith("/devices?") or back == "/device"
                or back.startswith("/device?") or back == "/m" or back.startswith("/m?")) \
                or len(back) > 300 or "\r" in back or "\n" in back:
            back = "/devices"
        return back

    def _confirm_back(self, form, default, allow):
        """取消链接的返回地址：只接受站内路径（优先 form.back，其次同源 Referer，最后默认页）。"""
        def _ok(raw):
            raw = (raw or "").strip()
            if not raw or len(raw) > 500:
                return None
            if any(c in raw for c in "\r\n\\") or not raw.startswith("/") or raw.startswith("//"):
                return None
            pu = urlparse(raw)
            if pu.scheme or pu.netloc:
                return None
            path = pu.path or "/"
            if not any(path == pre or path.startswith(pre + "/") for pre in allow):
                return None
            if not re.fullmatch(r"/[A-Za-z0-9_.\-/~]*", path):
                return None
            return raw

        v = _ok((form.get("back") or [""])[0])
        if v:
            return v
        ref = (self.headers.get("Referer") or "").strip()
        if ref:
            try:
                ru = urlparse(ref)
                host = (self.headers.get("Host") or "").strip().lower()
                hn = (urlparse("//" + host).hostname or "") if host else ""
                if ru.scheme in ("http", "https") and hn and (ru.hostname or "").lower() == hn.lower():
                    v = _ok((ru.path or "") + (("?" + ru.query) if ru.query else ""))
                    if v:
                        return v
            except Exception:
                pass
        return default

    def _maybe_confirm(self, p, form, usr):
        """高风险 POST 未带 confirm=1：只渲染服务端确认页（写库前），返回 True；
        已带 confirm=1 / 目标不存在 / 无权限 / 不需要确认：返回 False，交回原 handler。"""
        if p not in self._CONFIRM_PATHS:
            return False
        if (form.get("confirm") or [""])[0] == "1":
            return False
        # 计算影响说明时若抛异常不吞掉：让 do_POST 兜底 500，绝不在未确认的情况下去执行原操作
        spec = self._confirm_spec(p, form, usr)
        if not spec:
            return False
        self._confirm_render(p, form, usr, spec)
        return True

    def _confirm_render(self, p, form, usr, spec):
        fields = []
        for k, vals in form.items():
            if k == "confirm":
                continue
            for v in vals:
                fields.append('<input type="hidden" name="%s" value="%s">'
                              % (html.escape(str(k), quote=True), html.escape(str(v if v is not None else ""), quote=True)))
        # 确认页需要强制带上的目标状态（如 /users/toggle 的 want_active）：表单没带就补 hidden
        for k, v in (spec.get("extra_fields") or {}).items():
            if k in form:
                continue
            fields.append('<input type="hidden" name="%s" value="%s">'
                          % (html.escape(str(k), quote=True), html.escape(str(v), quote=True)))
        fields.append('<input type="hidden" name="confirm" value="1">')
        impacts = "".join(
            '<div class="cf-row"><div class="cf-k">%s</div><div class="cf-v">%s</div></div>'
            % (html.escape(str(k)), html.escape(str(v))) for k, v in spec.get("impacts", []))
        body = tpl("confirm.html", {
            "TITLE": html.escape(spec.get("title", "确认操作")),
            "USERMENU": self.umenu(usr),
            "NAV": self.nav_html(usr["role"], spec.get("nav", "")),
            "LEAD": html.escape(spec.get("lead", "")),
            "ACTION": html.escape(spec.get("action", "执行该操作")),
            "IMPACTS": impacts,
            "WARN": html.escape(spec.get("warn", "提交后立即生效，通常不可恢复，请确认无误。")),
            "FIELDS": "".join(fields),
            "ACTION_URL": html.escape(p, quote=True),
            "CANCEL_URL": html.escape(spec.get("back", "/"), quote=True),
            "CONFIRM_LABEL": html.escape(spec.get("confirm_label", "确认执行")),
        })
        # 确认页上的配色链接不能指回 POST-only 的 p（GET 会 404）：改用取消/返回地址（站内 GET 页）
        self._theme_next = spec.get("back") or "/"
        try:
            return self._send(200, body)
        finally:
            self._theme_next = ""

    def _group_tpl_spec(self, gid, tid, form):
        """分组默认模板变更的确认说明（/groups/apply 与合并保存的 /groups/save 共用）。
        返回 None 表示模板未变（跳过删覆盖、不弹确认）或目标不存在。"""
        g = q("SELECT * FROM groups WHERE id=?", (gid,), one=True)
        if not g:
            return None
        cur = int(g["template_id"] or 0)
        t = q("SELECT name FROM templates WHERE id=?", (tid,), one=True) if tid else None
        eff = tid if t else 0
        if eff == cur:
            return None  # 模板未变：不删组内单设备覆盖，也不需要确认
        n = q("SELECT COUNT(*) c FROM devices WHERE group_id=? AND approved=1", (gid,), one=True)["c"]
        ncfg = q("SELECT COUNT(*) c FROM device_cfg WHERE device_id IN "
                 "(SELECT device_id FROM devices WHERE group_id=?)", (gid,), one=True)["c"]
        if tid and not t:
            tline = "指定模板不存在 → 将清除分组默认模板，回退全局默认"
        elif t:
            tline = "设为模板「%s」" % t["name"]
        else:
            tline = "清除分组默认模板，回退全局默认"
        return {
            "title": "确认应用分组默认模板",
            "action": "应用分组默认模板",
            "lead": "应用分组默认模板会同时删除组内所有单设备配置覆盖（覆盖优先级更高，不清会盖住组模板），此删除不可恢复。",
            "impacts": [
                ("目标分组", "「%s」（#%d，%d 台设备）" % (g["name"], gid, n)),
                ("默认模板", tline),
                ("将清除", "组内单设备配置覆盖 %d 条（不可恢复）" % ncfg),
                ("生效方式", "组内 %d 台已认证设备下次心跳生效" % n),
            ],
            "back": self._confirm_back(form, "/groups", ("/groups", "/")),
            "nav": "/groups",
            "confirm_label": "确认应用（并清除覆盖）",
        }

    def _confirm_spec(self, p, form, usr):
        """按路径计算影响说明。返回 None 表示不弹确认页（目标不存在 / 无权限 / 原逻辑会直接报错）。"""
        need = self._CONFIRM_PATHS.get(p)
        if need not in PERM.get(usr["role"], set()):
            return None
        did = ((form.get("device_id") or [""])[0] or "").strip()
        if p == "/devices/delete":
            d = q("SELECT device_id, name, approved FROM devices WHERE device_id=?", (did,), one=True)
            if not d:
                return None  # 交回原 handler 报「设备不存在」
            cn = q("SELECT COUNT(*) c FROM device_cfg WHERE device_id=?", (did,), one=True)["c"]
            hn = q("SELECT COUNT(*) c FROM device_history WHERE device_id=?", (did,), one=True)["c"]
            return {
                "title": "确认删除设备",
                "action": "删除设备",
                "lead": "删除后设备记录及其配置、历史数据都会从数据库中移除，无法恢复。",
                "impacts": [
        ("目标设备", "%s（APK 设备号 %s）" % (((d["name"] or "").strip() or "未填 ADB 序列号"), did)),
                    ("当前状态", "已认证" if d["approved"] else "待认证"),
                    ("将永久删除", "设备记录 1 条、单设备配置覆盖 %d 条、历史指标 %d 行；设备令牌同时失效" % (cn, hn)),
                    ("关联影响", "设备会从所属分组中移除（分组本身不删除）"),
                ],
                "back": self._confirm_back(form, "/devices", ("/devices", "/device")),
                "nav": "/devices",
                "confirm_label": "确认删除设备",
            }
        if p == "/devices/reject":
            d = q("SELECT device_id, name, approved FROM devices WHERE device_id=?", (did,), one=True)
            if not d or d["approved"]:
                return None  # 不存在 / 已认证：原 handler 会报错
            cn = q("SELECT COUNT(*) c FROM device_cfg WHERE device_id=?", (did,), one=True)["c"]
            hn = q("SELECT COUNT(*) c FROM device_history WHERE device_id=?", (did,), one=True)["c"]
            return {
                "title": "确认拒绝设备",
                "action": "拒绝并删除设备",
                "lead": "拒绝待认证设备会把它的记录从数据库中删除；设备重新注册后会再次出现在待认证列表。",
                "impacts": [
        ("目标设备", "%s（APK 设备号 %s）" % (((d["name"] or "").strip() or "未填 ADB 序列号"), did)),
                    ("当前状态", "待认证"),
                    ("将永久删除", "设备记录 1 条、单设备配置覆盖 %d 条、历史指标 %d 行" % (cn, hn)),
                ],
                "back": self._confirm_back(form, "/devices", ("/devices", "/device", "/m")),
                "nav": "/m" if self._confirm_back(form, "/devices", ("/devices", "/device", "/m")) == "/m" else "/devices",
                "confirm_label": "确认拒绝并删除",
            }
        if p == "/devices/revoke":
            d = q("SELECT device_id, name, approved, state FROM devices WHERE device_id=?", (did,), one=True)
            if not d:
                return None
            stx = "已认证" if d["approved"] else ("已吊销 · 待认证" if (d["state"] or "") == "revoked" else "待认证")
            return {
                "title": "确认吊销设备令牌",
                "action": "吊销设备令牌",
                "lead": "吊销会清空设备令牌并把它退回「待认证」；该设备需重新注册后再由管理员批准，才能恢复上报。",
                "impacts": [
        ("目标设备", "%s（APK 设备号 %s）" % (((d["name"] or "").strip() or "未填 ADB 序列号"), did)),
                    ("当前状态", stx),
                    ("将执行", "立即清空该设备的令牌，并把它退回「待认证」"),
                    ("影响", "设备后续上报请求会被拒绝；需重新注册后再批准。单设备配置覆盖与历史数据保留"),
                ],
                "back": self._confirm_back(form, "/devices", ("/devices", "/device")),
                "nav": "/devices",
                "confirm_label": "确认吊销令牌",
            }
        if p == "/devices/bulk-revoke":
            ids, _selall = self._devices_bulk_ids(form)
            if not ids:
                return None  # 原 handler 提示「请先勾选」
            valid = self._devices_approved_subset(ids)
            if not valid:
                return None  # 原 handler 提示「未找到可吊销的已认证设备」
            shown = self._dev_brief(valid, 15)
            return {
                "title": "确认批量吊销设备令牌",
                "action": "批量吊销设备令牌",
                "lead": "批量吊销会清空选中已认证设备的令牌并把它们退回「待认证」；这些设备需重新注册后再逐台批准。",
                "impacts": [
                    ("目标数量", "已认证设备 %d 台（勾选 / 筛选命中 %d 个；未认证 / 不存在 / 已吊销的会被忽略）" % (len(valid), len(ids))),
                    ("设备清单", shown),
                    ("将执行", "清空这 %d 台设备的令牌，并把它们退回「待认证」" % len(valid)),
                    ("影响", "这些设备后续上报请求会被拒绝，需重新注册后再批准；单设备配置覆盖与历史数据保留"),
                ],
                "back": self._confirm_back(form, "/devices", ("/devices", "/device")),
                "nav": "/devices",
                "confirm_label": "确认批量吊销",
            }
        if p == "/devices/rotate-dlkey":
            return {
                "title": "确认更换 APK 下载码",
                "action": "更换 APK 下载码",
                "lead": "更换后旧下载码立即作废，使用旧下载码的安装包下载链接会失效。",
                "impacts": [
                    ("目标", "APK 下载码（/push.apk?k= 后附的下载码）"),
                    ("将执行", "立即生成新的随机下载码并保存"),
                    ("影响", "所有旧下载链接立即失效（返回需要下载码）；已登录管理后台的会话不受影响"),
                ],
                "back": self._confirm_back(form, "/devices", ("/devices", "/device")),
                "nav": "/devices",
                "confirm_label": "确认更换下载码",
            }
        if p == "/devices/batch-approve":
            gid = fint(form, "group_id")
            if gid > 0 and not q("SELECT 1 FROM groups WHERE id=?", (gid,), one=True):
                return None  # 原 handler 报「目标分组不存在」
            _bw = "approved=0 AND coalesce(state,'')<>'revoked' AND token_hash IS NOT NULL"
            rows = q("SELECT device_id FROM devices WHERE " + _bw + " ORDER BY device_id")
            if not rows:
                return None  # 原 handler 提示「没有可批量批准的待认证设备」
            gname = "未分组"
            if gid > 0:
                _g = q("SELECT name FROM groups WHERE id=?", (gid,), one=True)
                gname = _g["name"] if _g else "未分组"
            _keep_grp = gid <= 0
            return {
                "title": "确认批量批准设备",
                "action": "批量批准全部待认证设备",
                "lead": ("一次性批准当前全部待认证设备，并把它们归入所选分组；已吊销设备不参与（需重新注册后逐台批准）。"
                         if not _keep_grp else
                         "一次性批准当前全部待认证设备，未选择具体分组，设备各自保留原分组；已吊销设备不参与（需重新注册后逐台批准）。"),
                "impacts": [
                    ("目标数量", "%d 台待认证设备将被批准" % len(rows)),
                    ("设备清单", self._dev_brief([r["device_id"] for r in rows], 20)),
                    ("归入分组", ("「%s」" % gname) if not _keep_grp else "保持原分组（未选择具体分组）"),
                    ("生效方式", "批准后设备下次心跳即可取到生效配置"),
                ],
                "back": self._confirm_back(form, "/devices", ("/devices", "/device")),
                "nav": "/devices",
                "confirm_label": "确认批量批准",
            }
        if p == "/devices/bulk-group":
            gid = fint(form, "group_id")
            g = q("SELECT name FROM groups WHERE id=?", (gid,), one=True) if gid > 0 else None
            if not g:
                return None  # 原 handler 报「请先选择目标分组 / 目标分组不存在」
            ids, _selall = self._devices_bulk_ids(form)
            if not ids:
                return None  # 原 handler 提示「请先勾选」
            valid = self._devices_approved_subset(ids)
            if not valid:
                return None  # 原 handler 提示「未找到可修改分组的已认证设备」
            moving = q("SELECT COUNT(*) c FROM devices WHERE approved=1 AND group_id<>? AND device_id IN (%s)"
                       % ",".join("?" * len(valid)), tuple([gid] + valid), one=True)["c"]
            return {
                "title": "确认批量修改设备分组",
                "action": "批量修改设备分组",
                "lead": "这些设备的分组会立即改成目标分组；分组只影响它们用哪套分组模板，设备与单设备覆盖都保留。",
                "impacts": [
                    ("目标设备", self._dev_brief(valid, 15)),
                    ("设为分组", "「%s」（#%d）" % (g["name"], gid)),
                    ("实际变更", "%d 台；其中 %d 台原本不在该分组，另有 %d 台已在该分组不变"
                     % (len(valid), int(moving or 0), len(valid) - int(moving or 0))),
                    ("生效方式", "这些设备下次心跳按新分组模板 / 全局默认生效"),
                ],
                "back": self._confirm_back(form, "/devices", ("/devices", "/device")),
                "nav": "/devices",
                "confirm_label": "确认修改分组",
            }
        if p == "/devices/clear-cfg":
            did2 = (((form.get("id") or form.get("device_id") or [""])[0]) or "").strip()[:128]
            if not did2:
                return None
            d = q("SELECT name, approved FROM devices WHERE device_id=?", (did2,), one=True)
            if not d:
                return None  # 原 handler 返回 404
            if not d["approved"]:
                return None  # 未认证/已吊销不提供确认页，原 handler 直接拒绝并写审计
            orow = q("SELECT json FROM device_cfg WHERE device_id=?", (did2,), one=True)
            if orow is None:
                return None  # 没有单设备覆盖：原 handler 直接提示「没有单设备覆盖」
            try:
                ov = json.loads(orow["json"] or "{}")
                fields = [k for k, v in ov.items() if v not in ("", None)] if isinstance(ov, dict) else []
            except Exception:
                fields = []
            fallback = "全局默认"
            g = self.group_of(did2)
            if g and g["template_id"]:
                trow = q("SELECT name FROM templates WHERE id=?", (g["template_id"],), one=True)
                if trow:
                    fallback = "分组模板「%s」" % (trow["name"] or ("#" + str(g["template_id"])))
            flist = "、".join(fields[:30]) + ((" … 等 %d 个" % len(fields)) if len(fields) > 30 else "")
            return {
                "title": "确认清除单设备覆盖",
                "action": "清除单设备覆盖",
                "lead": "清除后该设备不再有独立配置覆盖，会回退到分组模板或全局默认。",
                "impacts": [
        ("目标设备", "%s（APK 设备号 %s）" % (((d["name"] or "").strip() or "未填 ADB 序列号"), did2)),
                    ("将删除", "单设备配置覆盖 %d 个字段%s" % (len(fields), ("：" + flist) if flist else "")),
                    ("回退到", fallback),
                    ("生效方式", "设备下次心跳生效"),
                ],
                "back": self._confirm_back(form, "/device?id=" + quote(did2, safe=""), ("/device", "/devices")),
                "nav": "/devices",
                "confirm_label": "确认清除覆盖",
            }
        if p == "/devices/bulk-clear-cfg":
            ids, _selall = self._devices_bulk_ids(form)
            if not ids:
                return None  # 原 handler 提示「请先勾选 / 全选」
            valid = self._devices_approved_subset(ids)
            if not valid:
                return None  # 原 handler 提示「未找到可清除覆盖的已认证设备」
            has_cfg = []
            for i in range(0, len(valid), 300):
                ch = valid[i:i + 300]
                got = {r["device_id"] for r in q(
                    "SELECT device_id FROM device_cfg WHERE device_id IN (%s)"
                    % ",".join("?" * len(ch)), tuple(ch))}
                has_cfg += [d for d in ch if d in got]
            if not has_cfg:
                return None  # 原 handler 提示「都没有单设备覆盖」
            return {
                "title": "确认批量清除单设备覆盖",
                "action": "批量清除单设备覆盖",
                "lead": "清除后这些设备不再有独立配置覆盖，会回退到各自的分组模板或全局默认；此删除不可恢复。",
                "impacts": [
                    ("目标数量", "已认证设备 %d 台（勾选 / 筛选命中 %d 个；不存在 / 未认证 / 无覆盖的会跳过）" % (len(has_cfg), len(ids))),
                    ("设备清单", self._dev_brief(has_cfg, 20)),
                    ("将删除", "单设备配置覆盖 %d 条（不可恢复）" % len(has_cfg)),
                    ("生效方式", "这些设备 cfg_version+1，下次心跳生效"),
                ],
                "back": self._confirm_back(form, "/devices", ("/devices", "/device")),
                "nav": "/devices",
                "confirm_label": "确认批量清除覆盖",
            }
        if p == "/devices/bulk-delete":
            ids, selall = self._devices_bulk_ids(form)
            if not ids:
                return None  # 原 handler 提示「请先勾选 / 全选」
            existing = self._devices_existing_subset(ids)
            if not existing:
                return None  # 原 handler 提示「设备不存在」
            ncfg = nhist = 0
            for i in range(0, len(existing), 300):
                ch = existing[i:i + 300]
                ph = ",".join("?" * len(ch))
                ncfg += q("SELECT COUNT(*) c FROM device_cfg WHERE device_id IN (%s)" % ph, tuple(ch), one=True)["c"]
                nhist += q("SELECT COUNT(*) c FROM device_history WHERE device_id IN (%s)" % ph, tuple(ch), one=True)["c"]
            return {
                "title": "确认批量删除设备",
                "action": "批量删除设备",
                "lead": "删除后这些设备记录及其单设备配置、历史数据都会从数据库中移除，无法恢复；设备令牌同时失效。",
                "impacts": [
                    ("目标数量", "设备 %d 台%s（不存在 / 已删除的会被忽略）"
                     % (len(existing), " · 含全选筛选结果展开" if selall else "")),
                    ("设备清单", self._dev_brief(existing, 20)),
                    ("将永久删除", "设备记录 %d 条、单设备配置覆盖 %d 条、历史指标 %d 行（不可恢复）"
                     % (len(existing), int(ncfg or 0), int(nhist or 0))),
                    ("关联影响", "设备会从所属分组中移除（分组本身不删除）；已认证 / 待认证设备都会被删除"),
                ],
                "back": self._confirm_back(form, "/devices", ("/devices", "/device")),
                "nav": "/devices",
                "confirm_label": "确认批量删除设备",
            }
        if p == "/register-key":
            return {
                "title": "确认更换注册密钥",
                "action": "更换注册密钥",
                "lead": "更换后旧注册密钥立即失效，尚未注册的设备需要用新密钥重新配置。",
                "impacts": [
                    ("目标", "设备注册密钥"),
                    ("将执行", "立即生成新的随机注册密钥并保存"),
                    ("影响", "使用旧注册密钥的注册请求会被拒绝；已认证设备的上报 / 下发不受影响"),
                ],
                "back": self._confirm_back(form, "/devices", ("/devices", "/")),
                "nav": "/devices",
                "confirm_label": "确认更换注册密钥",
            }
        if p == "/groups/delete":
            gid = fint(form, "id")
            g = q("SELECT name, template_id FROM groups WHERE id=?", (gid,), one=True)
            if not g:
                return None
            n = q("SELECT COUNT(*) c FROM devices WHERE group_id=?", (gid,), one=True)["c"]
            tline = ""
            if g["template_id"]:
                tr = q("SELECT name FROM templates WHERE id=?", (g["template_id"],), one=True)
                tline = "；分组默认模板绑定（%s）同时解除" % (tr["name"] if tr else ("#" + str(g["template_id"])))
            return {
                "title": "确认删除分组",
                "action": "删除分组",
                "lead": "删除分组不会删除设备；组内设备会变为「未分组」，之后按全局默认生效。",
                "impacts": [
                    ("目标分组", "「%s」（#%d）" % (g["name"], gid)),
                    ("影响设备", "%d 台设备将变为未分组（设备与单设备覆盖保留）" % n),
                    ("将删除", "分组记录本身%s" % tline),
                    ("生效方式", "相关设备下次心跳生效"),
                ],
                "back": self._confirm_back(form, "/groups", ("/groups",)),
                "nav": "/groups",
                "confirm_label": "确认删除分组",
            }
        if p == "/groups/apply":
            return self._group_tpl_spec(fint(form, "group_id"), fint(form, "template_id"), form)
        if p == "/groups/save":
            gid = fint(form, "id")
            if gid <= 0 or "template_id" not in form:
                return None  # 新建分组 / 只改名称备注：不弹确认
            return self._group_tpl_spec(gid, fint(form, "template_id"), form)
        if p == "/templates/delete":
            tid = fint(form, "id")
            t = q("SELECT name FROM templates WHERE id=?", (tid,), one=True)
            if not t:
                return None
            grows = q("SELECT id, name FROM groups WHERE template_id=?", (tid,))
            dev_n = 0
            if grows:
                gids = [int(r["id"]) for r in grows]
                dev_n = q("SELECT COUNT(*) c FROM devices WHERE approved=1 AND group_id IN (%s)" % ",".join("?" * len(gids)),
                          tuple(gids), one=True)["c"]
            if grows:
                gnames = "、".join(r["name"] for r in grows[:10]) + (" … 等" if len(grows) > 10 else "")
                gline = "%d 个分组将解除绑定并回退全局默认：%s" % (len(grows), gnames)
            else:
                gline = "当前没有分组绑定该模板"
            return {
                "title": "确认删除模板",
                "action": "删除模板",
                "lead": "删除模板后不可恢复；绑定它的分组会回退到全局默认。",
                "impacts": [
                    ("目标模板", "「%s」（#%d）" % (t["name"], tid)),
                    ("将删除", "模板记录及其配置内容"),
                    ("分组影响", gline),
                    ("影响设备", ("绑定分组的 %d 台设备下次心跳按全局默认生效" % dev_n) if dev_n else "无设备需要更新"),
                ],
                "back": self._confirm_back(form, "/templates", ("/templates",)),
                "nav": "/templates",
                "confirm_label": "确认删除模板",
            }
        if p == "/devices/purge-revoked":
            n = q("SELECT COUNT(*) c FROM devices WHERE approved=0 AND "
                  "(coalesce(state,'')='revoked' OR token_hash IS NULL)", one=True)["c"]
            if not n:
                return None  # 原 handler 提示「没有可清理的已吊销设备」
            return {
                "title": "确认清理已吊销设备",
                "action": "清理已吊销设备",
                "lead": "清理会永久删除所有已吊销（无法再批准）的待认证设备记录，以及它们的配置覆盖与历史指标；不可恢复。",
                "impacts": [
                    ("目标数量", "%d 台已吊销的待认证设备" % n),
                    ("将删除", "设备记录、单设备配置覆盖与历史指标"),
                    ("不受影响", "已认证设备与正常待认证设备"),
                ],
                "back": self._confirm_back(form, "/devices", ("/devices",)),
                "nav": "/devices",
                "confirm_label": "确认清理已吊销",
            }
        if p == "/templates/default":
            if self._cfg_num_error(form):
                return None  # 数字字段不合法：交回 handler 报错，不弹确认页
            cfg = self.form_cfg(form)
            cnt = q("SELECT COUNT(*) c FROM devices WHERE approved=1", one=True)["c"]
            return {
                "title": "确认覆盖全局默认",
                "action": "保存全局默认配置",
                "lead": "全局默认是所有设备 / 分组的兜底配置；保存后会覆盖现有全局默认，影响所有没有在分组模板或单设备覆盖里单独设置的设备。",
                "impacts": [
                    ("目标", "全局默认（影响全部未覆盖设备）"),
                    ("推流地址", cfg.get("rtmp") or "（未设置）"),
                    ("画面参数", "%s×%s · %s kbps · %s fps · 上报 %s 秒" % (
                        cfg.get("width"), cfg.get("height"), cfg.get("bitrate_kbps"), cfg.get("fps"), cfg.get("report_sec"))),
                    ("影响范围", "全部已认证设备 %d 台下次心跳生效；分组模板 / 单设备覆盖里已单独设置的字段不受影响" % cnt),
                ],
                "back": self._confirm_back(form, "/templates", ("/templates", "/")),
                "nav": "/templates",
                "confirm_label": "确认覆盖全局默认",
            }
        if p == "/config-history/rollback":
            try:
                hid = int((form.get("history_id") or ["0"])[0] or 0)
            except Exception:
                hid = 0
            kind = (form.get("kind") or [""])[0].strip().lower()
            if kind not in ("template", "global") or hid <= 0:
                return None  # 参数不合法：交回 handler 报错
            ref = ((form.get("ref") or [""])[0].strip()[:64]) if kind == "template" else ""
            h = q("SELECT * FROM config_history WHERE id=? AND kind=? AND ref_id=?", (hid, kind, ref), one=True)
            if not h:
                return None
            if kind == "template":
                try:
                    tid = int(ref)
                except Exception:
                    tid = 0
                t = q("SELECT name, json FROM templates WHERE id=?", (tid,), one=True)
                if not t:
                    return None  # 模板已删除：交回 handler 报错
                target_line = "模板「%s」（#%d）" % (t["name"], tid)
                cur_json = t["json"] or "{}"
                n = q("SELECT COUNT(*) c FROM devices WHERE group_id IN "
                      "(SELECT id FROM groups WHERE template_id=?)", (tid,), one=True)["c"]
            else:
                target_line = "全局默认（兜底配置）"
                cur_json = self.setting("device_base") or "{}"
                n = q("SELECT COUNT(*) c FROM devices WHERE approved=1", one=True)["c"]
            hs = _cfg_norm_dict(_cfg_json_obj(h["json"]))
            ds = _cfg_diff(hs, _cfg_json_obj(cur_json))
            hname = config_history_label(h, t["name"] if kind == "template" else "")
            parts = []
            for k, va, vb in ds[:12]:
                parts.append("%s：%s → %s" % (k, _cfg_fmt(va, 60), _cfg_fmt(vb, 60)))
            dline = "；".join(parts) if parts else "与当前配置一致（无字段差异）"
            if len(ds) > 12:
                dline += " … 等共 %d 个字段" % len(ds)
            _ts = int(h["ts"] or 0)
            stxt = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(_ts)) if _ts else "—"
            hback = "/config-history?" + urlencode([("kind", kind)] + ([("id", ref)] if kind == "template" else []))
            return {
                "title": "确认回滚配置到历史版本",
                "action": "回滚到该历史版本",
                "lead": "回滚会把当前配置整体覆盖为该历史快照的 JSON（字段级恢复，含被删掉的字段）；"
                        "回滚前会先把当前配置记一条历史快照，回滚后也会再记一条，仍可再回滚回来。",
                "impacts": [
                    ("目标", target_line),
                    ("回滚到", "历史 #%d · 快照名「%s」· %s · 操作人 %s" % (hid, hname, stxt, h["actor"] or "—")),
                    ("字段差异（快照 → 当前）", dline),
                    ("影响", "%d 台设备 cfg_version+1，下次心跳生效" % n),
                ],
                "back": self._confirm_back(form, hback, ("/config-history", "/templates", "/")),
                "nav": "/templates",
                "confirm_label": "确认回滚到本版",
            }
        if p == "/dispatch/apply":
            gids, _seen = [], set()
            for x in (form.get("group_ids") or []):
                sx = str(x or "").strip()
                if sx.isdigit() and int(sx) > 0 and int(sx) not in _seen:
                    _seen.add(int(sx))
                    gids.append(int(sx))
            tid = fint(form, "template_id")
            t = q("SELECT name FROM templates WHERE id=?", (tid,), one=True)
            if not t:
                return None  # 原 handler 报「请先选择一个模板」
            selall = (form.get("select_all") or [""])[0] == "1"
            # 设备集合：手勾 device_ids +「全选筛选结果」按提交时带的筛选值展开（与 do_dispatch_apply 同一口径）
            dord, dseen = [], set()
            for x in (form.get("device_ids") or []):
                sx = str(x or "").strip()
                if sx and sx not in dseen:
                    dseen.add(sx)
                    dord.append(sx)
            if selall:
                _ws, _fa, _k, _f, _s = self._dispatch_where(
                    (form.get("h_q") or [""])[0], (form.get("h_fgroup") or ["0"])[0], (form.get("h_st") or [""])[0])
                for r in q("SELECT d.device_id FROM devices d WHERE " + _ws + " ORDER BY d.device_id", tuple(_fa)):
                    if r["device_id"] not in dseen:
                        dseen.add(r["device_id"])
                        dord.append(r["device_id"])
            vd = []
            for _i in range(0, len(dord), 300):
                _ch = dord[_i:_i + 300]
                vd += [r["device_id"] for r in q(
                    "SELECT device_id FROM devices WHERE approved=1 AND device_id IN (%s)"
                    % ",".join("?" * len(_ch)), tuple(_ch))]
            gmap = {}
            if gids:
                ph = ",".join("?" for _ in gids)
                gmap = {int(r["id"]): r["name"] for r in
                        q("SELECT id, name FROM groups WHERE id IN (" + ph + ")", tuple(gids))}
            if not gmap and not vd:
                return None  # 原 handler 报「勾选的分组/设备都不存在」/「请勾选至少一个」
            bkv = []
            _hq = (form.get("h_q") or [""])[0].strip()[:64]
            if _hq:
                bkv.append(("q", _hq))
            _hfg = (form.get("h_fgroup") or ["0"])[0].strip()
            if _hfg and _hfg.lstrip("-").isdigit() and int(_hfg) != 0:
                bkv.append(("fgroup", str(int(_hfg))))
            _hst = (form.get("h_st") or [""])[0].strip()
            if _hst in ("online", "offline"):
                bkv.append(("st", _hst))
            _hpg = (form.get("h_page") or [""])[0].strip()
            if _hpg.isdigit() and int(_hpg) > 1:
                bkv.append(("page", str(int(_hpg))))
            dback = "/dispatch" + ("?" + urlencode(bkv) if bkv else "")
            impacts = [("使用模板", "「%s」（#%d）" % (t["name"], tid))]
            lead = ""
            if gmap:
                ph = ",".join("?" for _ in gids)
                cmap = {}
                for r in q("SELECT group_id, COUNT(*) c FROM devices WHERE approved=1 AND group_id IN (" + ph + ") "
                           "GROUP BY group_id", tuple(gids)):
                    cmap[int(r["group_id"])] = int(r["c"] or 0)
                glines, gdev = [], 0
                for gid in gids:
                    if gid in gmap:
                        c = cmap.get(gid, 0)
                        gdev += c
                        glines.append("「%s」（#%d，%d 台已认证设备）" % (gmap[gid], gid, c))
                # 将清除的覆盖：仅组内已认证设备、且不是本次显式选中的设备（最终集合「显式设备优先」）
                clear_total = 0
                for gid in gids:
                    if gid not in gmap:
                        continue
                    if vd:
                        phd = ",".join("?" for _ in vd)
                        ncfg_g = q("SELECT COUNT(*) c FROM device_cfg WHERE device_id IN ("
                                   "SELECT d.device_id FROM devices d WHERE d.approved=1 AND d.group_id=? AND d.device_id NOT IN ("
                                   + phd + "))", tuple([gid] + vd), one=True)["c"]
                    else:
                        ncfg_g = q("SELECT COUNT(*) c FROM device_cfg WHERE device_id IN ("
                                   "SELECT d.device_id FROM devices d WHERE d.approved=1 AND d.group_id=?)", (gid,), one=True)["c"]
                    clear_total += int(ncfg_g or 0)
                glist = "、".join(glines[:8]) + ((" … 等共 %d 个分组" % len(glines)) if len(glines) > 8 else "")
                impacts += [("目标分组", glist),
                            ("将清除", "组内已认证设备的单设备配置覆盖 %d 条（不可恢复；本次显式选中的设备除外）" % clear_total),
                            ("生效方式", "分组内已认证设备共 %d 台%s，下次心跳生效" % (gdev, "（另有 %d 台显式选中设备保留并写入覆盖）" % len(vd) if vd else ""))]
                lead = ("把模板设为所选分组的默认模板，会清除组内已认证设备的单设备配置覆盖（覆盖优先级更高，不清会盖住组模板），不可恢复；"
                        "同一次显式选中的设备优先，不被分组清空，而是写入本次模板的单设备覆盖（即使模板不含它原覆盖的字段，也会整体替换为该模板）。")
            if vd:
                _ph2 = ",".join("?" for _ in vd)
                ncov = q("SELECT COUNT(*) c FROM device_cfg WHERE device_id IN (" + _ph2 + ")", tuple(vd), one=True)["c"]
                drop = len(dord) - len(vd)
                impacts.append(("目标设备", self._dev_brief(vd, 10)
                                + ("；含「全选筛选结果」按提交时筛选展开" if selall else "")
                                + (("；另有 %d 个勾选 id 未认证 / 不存在，会被忽略" % drop) if drop else "")))
                impacts.append(("将写入 / 覆盖", "单设备配置覆盖 %d 条：为这 %d 台已认证设备写入覆盖，其中 %d 台已有覆盖会被新模板覆盖"
                                % (len(vd), len(vd), int(ncov or 0))))
                if gmap:
                    impacts.append(("同时下发设备", "%d 台设备下次心跳生效（单设备覆盖优先级高于分组模板）" % len(vd)))
                else:
                    impacts.append(("生效方式", "这 %d 台设备下次心跳生效" % len(vd)))
                if not gmap:
                    lead = ("只为选中的已认证设备写入单设备配置覆盖（优先级最高：会覆盖这些设备已有的单设备覆盖，也会盖住分组模板），不可恢复。")
            return {
                "title": "确认一键下发模板" if gmap else "确认下发模板到设备",
                "action": ("下发模板到分组" if gmap else "为设备写入单设备覆盖")
                          + ("（并含设备）" if (gmap and vd) else ""),
                "lead": lead,
                "impacts": impacts,
                "back": self._confirm_back(form, dback, ("/dispatch",)),
                "nav": "/dispatch",
                "confirm_label": ("确认下发（并清除覆盖）" if gmap else "确认写入单设备覆盖"),
            }
        if p in ("/users/resetpw", "/users/toggle", "/users/role"):
            uid = fint(form, "id")
            row = q("SELECT username, role, active FROM users WHERE id=?", (uid,), one=True)
            if not row:
                return None
            if row["username"] == usr["username"] or uid == usr["uid"]:
                return None  # 原 handler 会拒绝（不能操作自己）
            if p == "/users/resetpw":
                return {
                    "title": "确认重置密码",
                    "action": "重置用户密码",
                    "lead": "重置密码会生成新的随机密码（只在结果页显示一次），并让该用户下次登录必须改密。",
                    "impacts": [
                        ("目标用户", "%s（ID %d）" % (row["username"], uid)),
                        ("将执行", "生成新的随机密码并覆盖原密码；标记下次登录必须改密"),
                        ("会话影响", "该用户的全部会话立即失效（已登录的地方会被立刻登出）"),
                    ],
                    "back": self._confirm_back(form, "/users", ("/users",)),
                    "nav": "/users",
                    "confirm_label": "确认重置密码",
                }
            if p == "/users/role":
                role = (form.get("role") or ["viewer"])[0]
                if role not in ROLES or role == row["role"]:
                    return None  # 非法角色 / 角色未变：原 handler 会报错或无事发生
                if row["role"] == "admin" and role != "admin":
                    others = q("SELECT COUNT(*) c FROM users WHERE role='admin' AND active=1 AND id!=?",
                               (uid,), one=True)["c"]
                    if others < 1:
                        return None  # 原 handler 报「不能降级最后一个启用的管理员」
                return {
                    "title": "确认修改用户角色",
                    "action": "修改用户角色",
                    "lead": "角色变更立即生效；该用户已登录的会话会立刻按新角色判定权限。",
                    "impacts": [
                        ("目标用户", "%s（ID %d）" % (row["username"], uid)),
                        ("角色变更", "%s → %s" % (ROLES.get(row["role"], row["role"]), ROLES.get(role, role))),
                        ("权限变化", "查看 / 下发 / 批准 / 审计 / 用户管理等权限按新角色生效"),
                    ],
                    "back": self._confirm_back(form, "/users", ("/users",)),
                    "nav": "/users",
                    "confirm_label": "确认修改角色",
                }
            # /users/toggle：want_active = 目标状态（0 停用 / 1 启用）
            want_raw = (form.get("want_active") or [""])[0].strip()
            want = 0 if row["active"] else 1
            if want_raw in ("0", "1"):
                want = int(want_raw)
            if want == 1 or not row["active"]:
                return None  # 启用（inactive → active）直接执行，不弹红色确认页
            if row["active"] and row["role"] == "admin":
                others = q("SELECT COUNT(*) c FROM users WHERE role='admin' AND active=1 AND id!=?",
                           (uid,), one=True)["c"]
                if others < 1:
                    return None  # 原 handler 报「不能停用最后一个启用的管理员」
            return {
                "title": "确认停用用户",
                "action": "停用用户",
                "lead": "停用后该账号立即无法登录，已登录的会话会被踢下线。",
                "impacts": [
                    ("目标用户", "%s（角色 %s，ID %d）" % (row["username"], ROLES.get(row["role"], row["role"]), uid)),
                    ("将执行", "停用该账号，该用户将立即无法登录"),
                    ("会话影响", "该用户的全部会话立即失效（已登录的会被立刻登出）"),
                ],
                "back": self._confirm_back(form, "/users", ("/users",)),
                "nav": "/users",
                "confirm_label": "确认停用",
                "extra_fields": {"want_active": "0"},
            }
        if p == "/sessions/kick":
            sh = (form.get("sid") or [""])[0].strip()
            if not re.fullmatch(r"[0-9a-f]{64}", sh):
                return None  # 原 handler 会提示「会话不存在或已过期」
            row = q("SELECT s.sid_hash, s.ip, s.ua, s.expires_at, s.last_seen, u.username, u.role "
                    "FROM sessions s JOIN users u ON u.id=s.uid WHERE s.sid_hash=?", (sh,), one=True)
            if not row or int(row["expires_at"] or 0) <= now():
                return None
            if row["sid_hash"] == usr["sid_hash"]:
                return None  # 原 handler 禁止踢当前会话
            _ua = (str(row["ua"] or "") or "—")[:120]
            return {
                "title": "确认踢下线",
                "action": "踢出该登录会话",
                "lead": "踢下线会立即删除该会话记录；对应浏览器 / 客户端持有的登录 Cookie 立即失效，需要重新登录。",
                "impacts": [
                    ("目标账号", "%s（角色 %s）" % (row["username"], ROLES.get(row["role"], row["role"]))),
                    ("来源 IP", str(row["ip"] or "—")),
                    ("客户端 UA", _ua),
                    ("会话到期", time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(int(row["expires_at"] or 0)))),
                ],
                "back": self._confirm_back(form, "/users", ("/users",)),
                "nav": "/users",
                "confirm_label": "确认踢下线",
            }
        if p == "/mcp/token/rotate":
            return {
                "title": "确认轮换 MCP 令牌",
                "action": "轮换 MCP 令牌",
                "lead": "轮换后会生成新的随机令牌并覆盖 DATA/mcp-token，旧令牌立即失效（401）。",
                "impacts": [
                    ("目标", "MCP 令牌（DATA/mcp-token，0600）"),
                    ("将执行", "生成新的 secrets.token_urlsafe(32) 令牌并覆盖旧文件"),
                    ("影响", "所有使用旧令牌的外部 DSH / AI 接入立即 401，需把 /mcp 页上的新配置重新复制到目标 DSH 并重启"),
                ],
                "back": self._confirm_back(form, "/mcp", ("/mcp",)),
                "nav": "/mcp",
                "confirm_label": "确认轮换令牌",
            }
        if p == "/devices/apk/switch":
            fn = (form.get("file") or [""])[0].strip()
            items = _apk_meta_read()
            e = next((x for x in items if x["file"] == fn), None)
            if not e:
                return None  # 版本不存在：交回原 handler 报错
            cur = _apk_current_entry()
            if cur and cur["file"] == e["file"]:
                return None  # 已是当前版本：原 handler 直接提示
            if not os.path.isfile(os.path.join(APK_DIR, e["file"])):
                return None  # 文件缺失：原 handler 报错
            _ut = (" · 上传于 " + time.strftime("%Y-%m-%d %H:%M", time.localtime(e["uploaded_at"]))) if e.get("uploaded_at") else ""
            return {
                "title": "确认切换 APK 当前版本",
                "action": "设为当前版本",
                "lead": "切换后 /push.apk 与已发出的下载链接会立即改为返回这个版本；旧版本仍保留，可随时切回。",
                "impacts": [
                    ("当前版本", ("v" + cur["version"] + "（" + cur["file"] + "）") if cur else "（无）"),
                    ("切换到", "v%s（%s，%.1f MB%s）" % (e["version"], e["file"], e.get("size", 0) / 1048576.0, _ut)),
                    ("将执行", "settings.dl_apk_current 改为 %s，并同步兼容入口 DATA/dl/push.apk" % e["file"]),
                    ("影响", "设备之后从 /push.apk 下载到 v%s；已装旧版的设备可升级" % e["version"]),
                ],
                "back": self._confirm_back(form, "/devices", ("/devices", "/")),
                "nav": "/devices",
                "confirm_label": "确认设为当前版本",
            }
        if p == "/devices/apk/delete":
            fn = (form.get("file") or [""])[0].strip()
            items = _apk_meta_read()
            e = next((x for x in items if x["file"] == fn), None)
            if not e:
                return None
            cur = _apk_current_entry()
            if cur and cur["file"] == e["file"]:
                return None  # 当前版本不能删：原 handler 报错
            return {
                "title": "确认删除 APK 旧版本",
                "action": "删除该 APK 版本",
                "lead": "删除后该版本文件会从版本库移除，无法再切回；当前版本不受影响。",
                "impacts": [
                    ("目标版本", "v%s（%s）" % (e["version"], e["file"])),
                    ("大小", "%.1f MB" % (e.get("size", 0) / 1048576.0)),
                    ("将删除", "DATA/dl/versions/%s 与 versions.json 里的对应记录" % e["file"]),
                    ("不受影响", "当前版本 /push.apk 下载与其它版本"),
                ],
                "back": self._confirm_back(form, "/devices", ("/devices", "/")),
                "nav": "/devices",
                "confirm_label": "确认删除该版本",
            }
        return None

    # ---- 路由 ----
    def _fail_500(self):
        """未捕获异常兜底：响应已开始就只能断开；否则尽量回 500（/api/* 用 JSON）。"""
        if getattr(self, "_resp_sent", False):
            self.close_connection = True
            return
        try:
            self.close_connection = True
            p = urlparse(getattr(self, "path", "") or "").path or ""
            if p.startswith("/api/v1/"):
                self._send(500, json.dumps({"code": 500, "msg": "internal error"}, ensure_ascii=False),
                           "application/json; charset=utf-8")
            else:
                self._send(500, "500 internal server error", "text/plain; charset=utf-8",
                           self._login_csrf_clear() if p.rstrip("/") == "/login" else None)
        except Exception:
            pass

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        # keep-alive 连接复用同一个 handler 实例：每个请求入口都要清掉上一请求的「已发响应」标记
        self._resp_sent = False
        try:
            return self._do_GET()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            self.close_connection = True
        except Exception:
            try:
                import traceback
                traceback.print_exc()
            except Exception:
                pass
            self._fail_500()

    def _do_GET(self):
        u = urlparse(self.path)
        p = u.path.rstrip("/") or "/"
        if p == "/healthz":
            try:
                row = q("SELECT 1 AS ok", one=True)
                if not row or row["ok"] != 1:
                    raise RuntimeError("db check failed")
            except Exception:
                return self._send(503, "db unavailable", "text/plain; charset=utf-8")
            return self._send(200, "ok", "text/plain; charset=utf-8")
        if p == "/theme":
            qs = parse_qs(u.query)
            tid = (qs.get("t") or [DEFAULT_THEME])[0].strip()
            if tid not in THEME_BY_ID:
                tid = DEFAULT_THEME
            nxt = (qs.get("next") or ["/"])[0].strip()
            # 只接受站内 ASCII 路径：拒绝 //host、反斜杠、控制字符、超长和非 ASCII
            if (not nxt.startswith("/") or nxt.startswith("//") or len(nxt) > 300
                    or "\\" in nxt
                    or not re.fullmatch(r"/[A-Za-z0-9_\-.~!$&'()*+,;=:@%/?]*", nxt)):
                nxt = "/"
            ck = "%s=%s; Path=/; Max-Age=31536000; SameSite=Lax" % (THEME_COOKIE, tid)
            if self.is_https():
                ck += "; Secure"
            return self.redirect(nxt, [("Set-Cookie", ck)])
        if p == "/login":
            return self.send_login()
        if p == "/api/v1/config":
            return self.api_config()
        if p == "/api/v1/mcp/ping":
            return self.mcp_ping()
        if p == "/api/v1/mcp/devices":
            return self.mcp_devices()
        if p == "/mcp-rpc":
            # Streamable HTTP MCP 只接受 POST；GET 开 SSE 流本服务不支持 → 405 JSON（客户端只 POST 即可）
            return self.send_json(405, {"code": 405, "msg": "method not allowed; use POST /mcp-rpc"},
                                  extra=[("Allow", "POST")])
        if p.startswith("/api/v1/"):
            return self.send_json(404, {"code": 404, "msg": "not found"})
        if p == "/push.apk":
            return self.send_apk(u)
        if p == "/static/app.css":
            return self.send_static(os.path.join(TPL, "app.css"), "text/css; charset=utf-8")
        if p == "/static/app.js":
            return self.send_static(os.path.join(TPL, "app.js"), "application/javascript; charset=utf-8")
        if p == "/groups":
            return self.page_groups()
        if p == "/templates":
            return self.page_templates()
        if p == "/config-history":
            return self.page_config_history()
        if p == "/devices":
            return self.page_devices()
        if p == "/m":
            return self.page_mobile()
        if p == "/dl":
            return self.page_dl(u)
        if p == "/devices.csv":
            return self.export_devices(u)
        if p == "/device":
            return self.page_device_detail()
        if p == "/dispatch":
            return self.page_dispatch()
        if p == "/":
            return self.page_dashboard()
        if p == "/audit":
            return self.page_audit(u)
        if p == "/audit.csv":
            return self.export_audit(u)
        if p == "/users":
            return self.page_users()
        if p == "/me":
            return self.page_me()
        if p == "/mcp":
            return self.page_mcp()
        if p == "/logout":
            # 登出只接受带 CSRF 的 POST；旧的 GET 链接不再改变会话
            return self.redirect("/")
        return self._send(404, "not found", "text/plain; charset=utf-8")

    def do_POST(self):
        self._resp_sent = False
        self._login_csrf_clear = []
        try:
            return self._do_POST()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            self.close_connection = True
        except Exception:
            try:
                import traceback
                traceback.print_exc()
            except Exception:
                pass
            self._fail_500()

    def _not_allowed(self):
        self._resp_sent = False
        p = urlparse(self.path).path.rstrip("/") or "/"
        if p.startswith("/api/v1/") or p == "/mcp-rpc":
            return self.send_json(405, {"code": 405, "msg": "method not allowed"}, extra=[("Allow", "POST")])
        return self._send(405, "method not allowed", "text/plain; charset=utf-8")

    def do_PUT(self):
        self._not_allowed()

    def do_DELETE(self):
        self._not_allowed()

    def do_PATCH(self):
        self._not_allowed()

    def do_OPTIONS(self):
        self._not_allowed()

    def send_static(self, fp, ctype="text/css; charset=utf-8"):
        """/static/*：按 (mtime_ns, size) 生成 ETag，支持 If-None-Match → 304；安全头沿用 _send。"""
        try:
            st = os.stat(fp)
            with open(fp, encoding="utf-8") as fh:
                body = fh.read()
        except Exception:
            return self._send(404, "not found", "text/plain; charset=utf-8")
        etag = '"%x-%x"' % (st.st_mtime_ns, st.st_size)
        inm = self.headers.get("If-None-Match") or ""
        for tag in inm.split(","):
            t = tag.strip()
            if not t:
                continue
            if t == "*" or t == etag or t == ("W/" + etag) or t.replace("W/", "", 1) == etag:
                self.send_response(304)
                self.send_header("ETag", etag)
                self.send_header("Cache-Control", "public, max-age=0, must-revalidate")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                self._resp_sent = True
                return
        return self._send(200, body, ctype,
                          extra=[("ETag", etag), ("Cache-Control", "public, max-age=0, must-revalidate")])

    def _do_POST(self):
        p = urlparse(self.path).path.rstrip("/") or "/"
        if p == "/login":
            # 从 POST 入口就撤销旧 cookie；成功、错误及未发出响应的异常路径都不能保留旧令牌。
            self._login_csrf_clear = self.login_csrf_clear()
        # 请求走私防护：带 Transfer-Encoding 或重复 / 多值 Content-Length 直接拒绝并断连
        _cl_all = self.headers.get_all("Content-Length") or []
        if (self.headers.get("Transfer-Encoding") is not None or len(_cl_all) > 1
                or (len(_cl_all) == 1 and "," in (_cl_all[0] or ""))):
            self.close_connection = True
            if p.startswith("/api/v1/"):
                return self.send_json(400, {"code": 400, "msg": "bad request framing"})
            return self._send(400, "bad request framing", "text/plain; charset=utf-8")
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except Exception:
            self.close_connection = True
            if p.startswith("/api/v1/"):
                return self.send_json(400, {"code": 400, "msg": "bad Content-Length"})
            return self._send(400, "bad Content-Length", "text/plain; charset=utf-8")
        if p == "/devices/apk/upload":
            # 只有这一个路由放开大 body（≤256MB），走专用流式 multipart 解析；全局 256KB 限制/其他路由不变
            return self.do_apk_upload(length)
        if length < 0 or length > 262144:
            self.close_connection = True
            if p.startswith("/api/v1/"):
                return self.send_json(413, {"code": 413, "msg": "request body too large"})
            return self._send(413, "request body too large", "text/plain; charset=utf-8")
        raw = self.rfile.read(length).decode("utf-8", "replace")
        form = parse_qs(raw, keep_blank_values=True)
        if p == "/mcp-rpc":
            # 公网 Streamable HTTP MCP（JSON-RPC 2.0）：Bearer 鉴权，不走 CSRF（非浏览器表单接口）
            return self.mcp_rpc(raw)
        if p.startswith("/api/v1/"):
            return self.api_post(p, raw)
        if p in ("/devices/clear-cfg", "/devices/bulk-clear-cfg", "/device/override"):
            usr = self.current()
            if not usr:
                return self.redirect("/login")
            if usr["must_change"]:
                return self.redirect("/me")
            if not self.check_csrf(usr, form):
                return self._send(400, "CSRF token invalid", "text/plain; charset=utf-8")
            if self._maybe_confirm(p, form, usr):
                return
            if p == "/devices/clear-cfg":
                return self.do_device_clear_cfg(form, usr)
            if p == "/devices/bulk-clear-cfg":
                return self.do_device_bulk_clear_cfg(form, usr)
            return self.do_device_override(form, usr)
        if p in ("/devices/approve", "/devices/reject", "/devices/revoke", "/devices/delete", "/devices/group", "/devices/batch-approve", "/devices/bulk-group", "/devices/bulk-revoke", "/devices/bulk-note", "/devices/bulk-pos", "/devices/bulk-delete", "/devices/rotate-dlkey", "/devices/purge-revoked"):
            usr = self.current()
            if not usr:
                return self.redirect("/login")
            if usr["must_change"]:
                return self.redirect("/me")
            if not self.check_csrf(usr, form):
                return self._send(400, "CSRF token invalid", "text/plain; charset=utf-8")
            if self._maybe_confirm(p, form, usr):
                return
            return self.do_devices(p, form, usr)
        if p == "/login":
            return self.do_login(form)
        u = self.current()
        if not u:
            return self.redirect("/login")
        if u["must_change"] and p not in ("/me/password", "/logout"):
            return self.redirect("/me")
        if not self.check_csrf(u, form):
            audit(u["username"], "CSRF 校验失败", detail=p, result="失败", ip=client_ip(self))
            return self._send(400, "CSRF token invalid", "text/plain; charset=utf-8")
        # 高风险操作未带 confirm=1：先渲染服务端确认页（写库前）；带 confirm=1 后走原 handler
        if self._maybe_confirm(p, form, u):
            return
        if p == "/logout":
            audit(u["username"], "登出", ip=client_ip(self))
            q("DELETE FROM sessions WHERE sid_hash=?", (u["sid_hash"],))
            return self.redirect("/login", self.cookie_clear())
        if p.startswith("/users/"):
            return self.do_users(p, form, u)
        if p == "/sessions/kick":
            return self.do_session_kick(form, u)
        if p == "/mcp/token/rotate":
            return self.do_mcp_token_rotate(form, u)
        if p == "/alerts/webhook":
            return self.do_alert_webhook(form, u)
        if p == "/alerts/webhook/test":
            return self.do_alert_webhook_test(form, u)
        if p == "/alerts/ack":
            return self.do_alerts_ack(form, u)
        if p == "/alerts/monpause":
            return self.do_alerts_monpause(form, u)
        if p == "/dispatch/apply":
            return self.do_dispatch_apply(form, u)
        if p in ("/groups/save", "/groups/delete", "/groups/apply", "/groups/move"):
            return self.do_groups(p, form, u)
        if p in ("/templates/save", "/templates/delete", "/templates/default", "/templates/duplicate"):
            return self.do_templates(p, form, u)
        if p == "/config-history/rollback":
            return self.do_config_history_rollback(form, u)
        if p == "/devices/apk/switch":
            return self.do_apk_switch(form, u)
        if p == "/devices/apk/delete":
            return self.do_apk_delete(form, u)
        if p == "/register-key":
            return self.do_regkey(form, u)
        if p == "/me/password":
            return self.do_password(form, u)
        return self._send(404, "not found", "text/plain; charset=utf-8")

    # ---- 登录 ----
    def same_origin(self):
        """浏览器 POST 的 Origin/Referer host 必须和本站 Host 一致；无这两个头的命令行客户端放行。
        比较 hostname 而不是 netloc，兼容默认端口、IPv6 Host 和受信代理的 X-Forwarded-Host。"""
        def _host_only(v):
            v = (v or "").strip().lower()
            if not v or v == "null":
                return ""
            try:
                u = urlparse(v if "://" in v else ("//" + v))
                if "://" in v and u.scheme not in ("http", "https"):
                    return ""
                return (u.hostname or "").rstrip(".")
            except Exception:
                return ""

        host = _host_only(self.headers.get("Host") or "")
        if not host:
            return True
        allowed = {host}
        peer = self.client_address[0] if self.client_address else ""
        if peer.startswith("::ffff:"):
            peer = peer[7:]
        if _is_trusted_proxy(peer):
            for v in (self.headers.get_all("X-Forwarded-Host") or []):
                h = _host_only(v.split(",")[0])
                if h:
                    allowed.add(h)
        seen = False
        for hname in ("Origin", "Referer"):
            for v in (self.headers.get_all(hname) or []):
                v = (v or "").strip()
                if not v:
                    continue
                seen = True
                if v.lower() == "null":
                    continue
                if _host_only(v) in allowed:
                    return True
        if not seen:
            return True
        print("[fleet] same_origin reject host=%r origin=%r referer=%r xfh=%r" % (
            self.headers.get("Host"), self.headers.get("Origin"),
            (self.headers.get("Referer") or "").split("?", 1)[0], self.headers.get("X-Forwarded-Host")), flush=True)
        return False

    def do_login(self, form):
        # 以下各次渲染都会生成新 token；成功则清除旧 cookie，异常时 _do_POST 入口记下的清理仍会发出。
        try:
            ltok = (form.get("lcsrf") or [""])[0]
            lck = self.login_csrf_cookie()
            token_ok = bool(ltok and lck) and ct_eq(ltok, lck)
            if not token_ok:
                return self.send_login(403, "来源校验失败，请刷新页面后重试")
        except Exception:
            self._login_csrf_clear = self.login_csrf_clear()
            raise
        ip = client_ip(self)
        username = (form.get("username") or [""])[0].strip()
        password = (form.get("password") or [""])[0]
        remember = (form.get("remember") or [""])[0] == "1"
        # 服务端长度上限：超长直接 400，不参与 scrypt / 写库（登录页已有 maxlength，这里兜底）
        if len(username) > 64 or len(password) > 128:
            return self.send_login(400, "账号或密码过长")
        # per-IP 登录失败限速：这里只读检查（不计数、成功登录不进桶）；真正失败时才在下面加一
        _blocked, _retry = _login_fail_hit(ip)
        if _blocked:
            return self.send_login(429, "尝试次数过多，请稍后再试", retry_after=_retry)
        fails = q("SELECT COUNT(*) c, MAX(ts) t FROM attempts WHERE ok=0 AND ts>? AND ip=? AND username=?",
                  (now() - LOCK_WINDOW, ip, username), one=True)
        if fails and fails["c"] >= LOCK_FAILS and fails["t"] and fails["t"] + LOCK_SECS > now():
            _login_fail_hit(ip, bad=True)
            left = fails["t"] + LOCK_SECS - now()
            audit(username or "(空)", "登录", detail="账号/IP 已锁定", result="拒绝", ip=ip)
            return self.send_login(429, "尝试次数过多，请稍后再试", locked="%d:%02d" % (left // 60, left % 60),
                                   username=username, retry_after=left)
        row = q("SELECT * FROM users WHERE username=?", (username,), one=True)
        # 用户不存在 / 停用时也跑一次同成本 scrypt（假 hash），消除时序枚举
        stored = row["pass_hash"] if row else _get_fake_hash()
        pw_ok = scrypt_verify(password, stored)
        ok = bool(row) and bool(row["active"]) and pw_ok
        q("INSERT INTO attempts(ts,ip,username,ok) VALUES(?,?,?,?)", (now(), ip, username, 1 if ok else 0))
        _prune_attempts_if_due()
        if not ok:
            # 只有失败才计入 per-IP 失败桶（30 次 / 15 分钟）；与是否超限在同一把锁内完成
            _login_fail_hit(ip, bad=True)
            audit(username or "(空)", "登录", detail="密码错误或账号停用", result="失败", ip=ip)
            time.sleep(0.35)
            return self.send_login(401, "账号或密码错误", username=username)
        # 成功登录：只清该 (ip, username) 的 DB 失败行；不清 _LOGIN_FAILS 的 IP 总桶
        # （否则只要猜中一次，就能把之前针对该 IP 的累计失败全部洗白；成功也不往桶里加数）
        q("DELETE FROM attempts WHERE ok=0 AND ip=? AND username=?", (ip, username))
        sid = secrets.token_urlsafe(32)
        ttl = TTL_REMEMBER if remember else TTL_NORMAL
        csrf = secrets.token_urlsafe(24)
        q("INSERT INTO sessions(sid_hash,uid,ip,ua,created_at,last_seen,expires_at,csrf) VALUES(?,?,?,?,?,?,?,?)",
          (sid_hash(sid), row["id"], ip, (self.headers.get("User-Agent") or "")[:200], now(), now(), now() + ttl, csrf))
        q("UPDATE users SET last_login_at=? WHERE id=?", (now(), row["id"]))
        audit(row["username"], "登录", detail="角色 %s · %s" % (ROLES.get(row["role"], row["role"]), "记住 7 天" if remember else "会话 12 小时"),
              ip=ip)
        return self.redirect("/", self.cookie_set(sid, ttl))

    # ---- 页面 ----
    def umenu(self, u):
        links = ""
        return USERMENU % (html.escape(u["username"]), ROLES.get(u["role"], u["role"]), links, html.escape(u["csrf"]))



    def page_audit(self, url):
        u = self.require("audit")
        if not u:
            return
        qs = parse_qs(url.query)
        act = (qs.get("action") or [""])[0][:80]
        who = (qs.get("actor") or [""])[0][:80]
        kw = (qs.get("q") or [""])[0].strip()[:80]
        resf = (qs.get("res") or [""])[0].strip().lower()
        if resf not in ("ok", "fail"):
            resf = ""
        span = (qs.get("days") or ["7"])[0]
        try:
            span_d = int(span)
        except Exception:
            span_d = 7
        # 限制 1..180 天：超大 days 会让 days_ago_ts 溢出（OverflowError）或全表扫描 → 500
        if span_d < 1 or span_d > 180:
            span_d = 7
        try:
            auto = int((qs.get("auto") or ["0"])[0] or 0)
        except Exception:
            auto = 0
        if auto not in (30, 60, 120):
            auto = 0
        where, args = ["ts>=?"], [days_ago_ts(span_d)]
        if act:
            where.append("action=?"); args.append(act)
        if who:
            where.append("actor=?"); args.append(who)
        if resf == "ok":
            where.append("result='成功'")
        elif resf == "fail":
            where.append("result NOT IN ('成功','跳过')")
        if kw:
            like = "%" + kw.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            where.append("(actor LIKE ? ESCAPE '\\' OR action LIKE ? ESCAPE '\\' OR target LIKE ? ESCAPE '\\' "
                         "OR detail LIKE ? ESCAPE '\\' OR ip LIKE ? ESCAPE '\\')")
            args.extend([like] * 5)
        wsql = " AND ".join(where)
        now_t = now()
        _stat_key = (span_d, act, who, resf, kw, time.strftime("%Y-%m-%d", time.localtime(now_t)))
        # 关键词搜索（5 列 LIKE）通常命中大部分行：SQLite 走 ts 索引回表随机读 200k 行约 1.5s/条，
        # 反而比整表顺序扫描（约 80ms/条）慢 20 倍，故关键词筛选且跨度 ≥7 天时用 NOT INDEXED 全表扫描。
        # 结果筛选 fail（result NOT IN）默认规划器同样会选 ts 索引回表；强制走 (result, ts) 覆盖索引。
        # NOT INDEXED 只用于可寻址的普通列 COUNT / 聚合；不能在其上引用 ts / result / actor / action。
        # 其余（含带 q、days>=7）仍交给规划器使用索引，日期分桶用短时间范围/覆盖索引。
        _full_scan = bool(kw and span_d >= 7)
        if _full_scan:
            _scan = "audit NOT INDEXED"
        elif resf == "fail" and not (act or who or kw):
            _scan = "audit INDEXED BY idx_audit_result_ts"
        else:
            _scan = "audit"

        def _audit_stats():
            # 必须用页面入口取的 now_t 而非重新 now()：缓存 key 按 now_t 的本地自然日分组，
            # 若计算时重新取时可能跨日，导致同一 key 下的「今日 / 近 24 小时 / 7 天」落在不同日。
            _snapshot = now_t
            _d1 = now_t - 86400
            # 单遍只读快照：行/日/今日/成功/失败/去重数取同一版本。NOT INDEXED 绑定只接触 COUNT(*)，
            # ts/result/去重及列表等辅助查询均用有索引的真实表；日期桶用普通列表达式覆盖索引。
            _stat_con = _db_raw_connect()
            try:
                _stat_con.execute("PRAGMA query_only=ON")
                _stat_con.execute("BEGIN DEFERRED")
                _total = _stat_con.execute(
                    "SELECT COUNT(*) c FROM " + _scan + " WHERE " + wsql, tuple(args)).fetchone()[0]
                _dr = _stat_con.execute(
                    "SELECT date(ts,'unixepoch','localtime') d, COUNT(*) c FROM audit INDEXED BY idx_audit_ts "
                    "WHERE " + wsql + " AND ts>=? GROUP BY d", tuple(args) + (_d1 - 6 * 86400,)).fetchall()
                _day_cnt = {r[0]: r[1] for r in _dr}
                _tcnt = {r[0]: r[1] for r in _stat_con.execute(
                    "SELECT date(ts,'unixepoch','localtime') d, COUNT(*) c FROM audit INDEXED BY idx_audit_ts "
                    "WHERE " + wsql + " AND ts>=? GROUP BY d", tuple(args) + (_d1,))}
                _today = _day_cnt.get(time.strftime("%Y-%m-%d", time.localtime(_d1)))
                if _today is None:  # 跨日之间的极小边界：重新取一个一致快照内的今日数。
                    _today = _stat_con.execute("SELECT COUNT(*) c FROM audit INDEXED BY idx_audit_ts WHERE " + wsql + " AND ts>=?",
                                               tuple(args) + (_d1,)).fetchone()[0]
                # 每读一个审计页都可能命中上次快照不存在的失败键，不能因 NOT IN 排除键而误报 0。
                # 从按时间排序的今日结果集切完备区间（以非成功结果边界）再按索引精确计数，
                # 避免把整日的在线高流量都搬进 Python。
                _outcomes = []
                _low = _d1
                _last = None
                _fails = 0
                _pending = False
                for _row in _stat_con.execute(
                        "SELECT ts, result FROM audit INDEXED BY idx_audit_ts WHERE " + wsql
                        + " AND ts>=? ORDER BY ts", tuple(args) + (_d1,)):
                    outcome = _row[1]
                    if outcome != _last:
                        if _pending:
                            _fails += _stat_con.execute(
                                "SELECT COUNT(*) c FROM audit INDEXED BY idx_audit_result_ts WHERE "
                                + wsql + " AND ts>=? AND ts<? AND result IS ?", tuple(args) + (_low, _row[0], _last)).fetchone()[0]
                        _pending = outcome is not None and outcome not in ("成功", "跳过")
                        _last, _low = outcome, _row[0]
                if _pending:
                    _fails += _stat_con.execute(
                        "SELECT COUNT(*) c FROM audit INDEXED BY idx_audit_result_ts WHERE "
                        + wsql + " AND ts>=? AND result IS ?", tuple(args) + (_low, _last)).fetchone()[0]
                _actor_idx, _action_idx = "idx_audit_ts", "idx_audit_ts"
                if who:
                    _nactors = 1 if _total else 0
                    _actor_idx = "idx_audit_actor_ts"
                elif act:
                    _actor_idx = "idx_audit_action_ts"
                if act:
                    _nactions = 1 if _total else 0
                    _action_idx = "idx_audit_action_ts"
                elif who:
                    _action_idx = "idx_audit_actor_ts"
                if not who:
                    _nactors = _stat_con.execute(
                        "SELECT COUNT(DISTINCT actor) c FROM audit INDEXED BY " + _actor_idx + " WHERE " + wsql,
                        tuple(args)).fetchone()[0]
                if not act:
                    _nactions = _stat_con.execute(
                        "SELECT COUNT(DISTINCT action) c FROM audit INDEXED BY " + _action_idx + " WHERE " + wsql,
                        tuple(args)).fetchone()[0]
                if resf == "ok":
                    _ok = _total
                elif resf == "fail":
                    _ok = 0
                else:
                    _res_idx = ("idx_audit_action_ts" if act else "idx_audit_actor_ts" if who
                                else "idx_audit_result_ts" if not _full_scan else "idx_audit_ts")
                    _ok = _stat_con.execute(
                        "SELECT COUNT(*) c FROM audit INDEXED BY " + _res_idx + " WHERE " + wsql + " AND result='成功'",
                        tuple(args)).fetchone()[0]
                _actions = [r[0] for r in _stat_con.execute(
                    "SELECT DISTINCT action FROM audit INDEXED BY idx_audit_action_ts "
                    "WHERE ts>=? AND action IS NOT NULL AND action<>'' ORDER BY action", (_snapshot - span_d * 86400,))]
                _actors = [r[0] for r in _stat_con.execute(
                    "SELECT DISTINCT actor FROM audit INDEXED BY idx_audit_actor_ts "
                    "WHERE ts>=? AND actor IS NOT NULL AND actor<>'' ORDER BY actor", (_snapshot - span_d * 86400,))]
            finally:
                _stat_con.close()
            _agg = {"a": _nactors, "k": _nactions, "s": _ok}
            _lt0 = time.localtime(_snapshot)
            _day0 = int(time.mktime((_lt0.tm_year, _lt0.tm_mon, _lt0.tm_mday, 0, 0, 0, 0, 0, -1)))
            return {"total": _total, "day_cnt": _day_cnt, "today": _today, "fails": _fails,
                    "agg": _agg, "day0": _day0, "tcnt": _tcnt, "actions": _actions, "actors": _actors}

        _stats = _audit_stat_cached(_stat_key, _audit_stats)
        total = _stats["total"]
        try:
            page = int((qs.get("page") or ["1"])[0])
        except Exception:
            page = 1
        per = 50
        pages = max(1, (total + per - 1) // per)
        page = max(1, min(page, pages))
        # 当前页行查询走规划器默认（实际选 idx_audit_ts，ts 倒序有 LIMIT 提前停，关键词筛选也只要 ~1ms），
        # 绝不能复用统计用的 _scan：NOT INDEXED 会让每页全表扫描 + 临时排序（200k 行约 50ms/页），
        # res=fail 等筛选也交回规划器按成本选索引（实测同样走 idx_audit_ts，无临时全表排序）。
        rows = q("SELECT * FROM audit WHERE %s ORDER BY ts DESC, id DESC LIMIT ? OFFSET ?" % wsql,
                 tuple(args) + (per, (page - 1) * per))

        today_d = time.strftime("%Y-%m-%d", time.localtime(now_t))
        yday_d = time.strftime("%Y-%m-%d", time.localtime(now_t - 86400))
        SPAN_LABELS = {1: "近 24 小时", 7: "近 7 天", 30: "近 30 天", 90: "近 90 天", 180: "近 180 天"}
        span_lbl = SPAN_LABELS.get(span_d, "近 %d 天" % span_d)
        DOW = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")

        def furl(actor=None, action=None, days=None, res_new=None, qnew=None, anew=None, pg=None):
            # 生成保留筛选条件的 /audit 链接；actor/action/res_new 传 "" 表示去掉该筛选，days 传值表示换时间范围
            p = {"days": span_d if days is None else int(days)}
            a2 = who if actor is None else actor
            c2 = act if action is None else action
            r2 = resf if res_new is None else res_new
            q2 = kw if qnew is None else qnew
            a3 = auto if anew is None else anew
            if a2:
                p["actor"] = a2
            if c2:
                p["action"] = c2
            if r2:
                p["res"] = r2
            if q2:
                p["q"] = q2
            if a3:
                p["auto"] = str(a3)
            if pg and pg > 1:
                p["page"] = pg
            return "/audit?" + urlencode(p)

        def acls(a):
            # 动作强调色：破坏/拒绝类=neg，建立类=pos，其余走默认强调色
            if any(k in a for k in ("删除", "拒绝", "吊销", "停用", "重置", "失败")):
                return " neg"
            if any(k in a for k in ("创建", "新建", "批准", "启用", "注册")):
                return " pos"
            return ""

        # ---- 行：按自然日分组 + 时间线（时间列竖线 + 圆点，失败红、非成功琥珀）----
        # 日头「N 条」用 SQL 统计当前筛选下该自然日的真实总数（跨页不重复为本页截断数）
        day_cnt = _stats["day_cnt"]
        cells = []
        last_day = ""
        for r in rows:
            lt = time.localtime(r["ts"])
            dk = time.strftime("%Y-%m-%d", lt)
            if dk != last_day:
                last_day = dk
                tag = ""
                if dk == today_d:
                    tag = '<span class="tl-tag">今天</span>'
                elif dk == yday_d:
                    tag = '<span class="tl-tag">昨天</span>'
                cells.append('<tr class="tl-day"><td colspan="7"><div class="tl-dayin">'
                             '<span class="tl-date">%s %s</span>%s<span class="tl-cnt">%d 条</span>'
                             '</div></td></tr>' % (dk, DOW[lt.tm_wday], tag, day_cnt.get(dk, 0)))
            res = str(r["result"] or "")
            rcls = "ok" if res == "成功" else ("bad" if res in ("失败", "拒绝") else "warn")
            actor = str(r["actor"] or "")
            action = str(r["action"] or "")
            target = str(r["target"] or "")
            detail = str(r["detail"] or "")
            if action in ("修改告警 Webhook", "测试告警 Webhook"):
                detail = _redact_webhook_detail(detail)
            ip = str(r["ip"] or "")
            # 操作人胶囊：device* 视作设备/系统来源；其余点开即按该操作人筛选
            if actor.startswith("device"):
                whoh = '<span class="who who-sys" title="设备 / 系统来源">%s</span>' % html.escape(actor)
            elif actor and actor != "(空)":
                whoh = ('<a class="who" href="%s" title="只看操作人 %s">%s</a>'
                        % (html.escape(furl(actor=actor)), html.escape(actor), html.escape(actor)))
            else:
                whoh = '<span class="who who-none">%s</span>' % html.escape(actor or "(空)")
            if action:
                acth = ('<a class="act%s" href="%s" title="只看动作 %s">%s</a>'
                        % (acls(action), html.escape(furl(action=action)), html.escape(action), html.escape(action)))
            else:
                acth = '<span class="act">—</span>'
            tgt = ('<span class="tgt" title="%s">%s</span>' % (html.escape(target), html.escape(target))
                   if target else '<span class="nil">—</span>')
            det = ('<span class="dt" title="%s">%s</span>'
                   % (html.escape(detail if len(detail) <= 240 else detail[:240] + "…"),
                      html.escape(detail if len(detail) <= 4000 else detail[:4000] + "…"))
                   if detail else '<span class="nil">—</span>')
            iph = ('<span class="ip" title="%s">%s</span>' % (html.escape(ip), html.escape(ip))
                   if ip else '<span class="nil">—</span>')
            cells.append(
                '<tr class="tl-row r-%s"><td class="c-time">%s</td><td>%s</td><td>%s</td><td>%s</td>'
                '<td>%s</td><td>%s</td><td class="c-res"><span class="pill %s">%s</span></td></tr>'
                % (rcls, time.strftime("%H:%M:%S", lt), whoh, acth, tgt, det, iph, rcls,
                   html.escape(res or "—")))
        if not cells:
            conds = []
            if who:
                conds.append("操作人 = %s" % html.escape(who))
            if act:
                conds.append("动作 = %s" % html.escape(act))
            if resf:
                conds.append("结果 = %s" % ("成功" if resf == "ok" else "失败 / 拒绝（不含跳过）"))
            if kw:
                conds.append("关键词 = %s" % html.escape(kw))
            conds.append("时间 = %s" % span_lbl)
            cells.append(
                '<tr class="tl-empty"><td colspan="7"><div class="empty">'
                '<div class="et">没有符合条件的操作日志</div>'
                '<div class="es">当前筛选：%s。<br>可以放宽时间范围、清空操作人/动作/结果，或者直接查看全部记录。</div>'
                '<div class="ea"><a class="ebtn" href="%s">清除筛选，查看全部记录</a></div>'
                '</div></td></tr>' % (" · ".join(conds), html.escape(furl(actor="", action="", res_new="", qnew="", days=7))))

        # ---- 统计：近 24 小时（today/fails）与 7 天趋势都按当前筛选 wsql（含 actor/action/res/时间范围）口径 ----
        today = _stats["today"]
        fails = _stats["fails"]
        agg = _stats["agg"]
        stat_actors = agg["a"] or 0
        stat_actions = agg["k"] or 0
        ok_cnt = agg["s"] or 0
        if total:
            okrate = "%.1f%%" % (100.0 * ok_cnt / total)
            okbar = int(round(100.0 * ok_cnt / total))
        else:
            okrate, okbar = "—", 0
        fail_cls = "bad" if fails else "ok"

        # ---- 近 7 天（含今天）每日操作量小柱图 ----
        day0 = _stats["day0"]
        days7 = [time.strftime("%Y-%m-%d", time.localtime(day0 - i * 86400)) for i in range(6, -1, -1)]
        tcnt = _stats["tcnt"]
        mx = max([tcnt.get(d7, 0) for d7 in days7] + [1])
        sb, sl = [], []
        for d7 in days7:
            c7 = tcnt.get(d7, 0)
            hh = max(3, int(round(100.0 * c7 / mx))) if c7 else 2
            sb.append('<span class="sp%s" title="%s · %d 条"><i style="height:%d%%"></i></span>'
                      % (" today" if d7 == today_d else "", d7, c7, hh))
            sl.append('<span%s>%s</span>' % (' class="t"' if d7 == today_d else "", d7[5:]))
        spark_bars, spark_labs = "".join(sb), "".join(sl)

        # ---- 筛选控件：动作 / 结果 / 时间范围 / 操作人候选 ----
        # 动作候选与 actors 同一时间口径（都按当前 days 跨度）
        actions = list(_stats["actions"])
        if act and act not in actions:
            actions.append(act)
            actions.sort()
        aopts = ['<option value="">全部动作</option>']
        for a in actions:
            aopts.append('<option value="%s"%s>%s</option>'
                         % (html.escape(a), " selected" if a == act else "", html.escape(a)))
        res_opts = ['<option value="">全部结果</option>',
                    '<option value="ok"%s>成功</option>' % (" selected" if resf == "ok" else ""),
                    '<option value="fail"%s>失败 / 拒绝（不含跳过）</option>' % (" selected" if resf == "fail" else "")]
        dl = [(1, "近 24 小时"), (7, "近 7 天"), (30, "近 30 天"), (90, "近 90 天"), (180, "近 180 天")]
        if span_d not in [d9 for d9, _ in dl]:
            dl.append((span_d, "近 %d 天" % span_d))
            dl.sort(key=lambda x: x[0])
        dopts = "".join('<option value="%d"%s>%s</option>' % (d9, " selected" if d9 == span_d else "", lbl)
                        for d9, lbl in dl)
        actors = list(_stats["actors"])
        actor_list = "".join('<option value="%s"></option>' % html.escape(a) for a in actors[:500])

        # ---- 活跃筛选回显（每个胶囊带 × 直达"去掉这一项"的链接；其余筛选项保留）----
        af = []
        if who:
            af.append('<span class="afc">操作人 <b>%s</b><a class="afx" href="%s" title="移除操作人筛选" aria-label="移除操作人筛选">×</a></span>'
                      % (html.escape(who), html.escape(furl(actor=""))))
        if act:
            af.append('<span class="afc">动作 <b>%s</b><a class="afx" href="%s" title="移除动作筛选" aria-label="移除动作筛选">×</a></span>'
                      % (html.escape(act), html.escape(furl(action=""))))
        if resf:
            af.append('<span class="afc">结果 <b>%s</b><a class="afx" href="%s" title="移除结果筛选" aria-label="移除结果筛选">×</a></span>'
                      % ("成功" if resf == "ok" else "失败 / 拒绝（不含跳过）", html.escape(furl(res_new=""))))
        if kw:
            af.append('<span class="afc">关键词 <b>%s</b><a class="afx" href="%s" title="移除关键词筛选" aria-label="移除关键词筛选">×</a></span>'
                      % (html.escape(kw), html.escape(furl(qnew=""))))
        if not who and not act and not resf and not kw and span_d == 7:
            af.append('<span class="af-none">未设置筛选 · 显示近 7 天全部记录</span>')
        else:
            if span_d != 7:
                af.append('<span class="afc">范围 <b>%s</b><a class="afx" href="%s" title="恢复默认近 7 天" aria-label="恢复默认时间范围">×</a></span>'
                          % (span_lbl, html.escape(furl(days=7))))
            else:
                af.append('<span class="afc afc-free">范围 <b>%s</b></span>' % span_lbl)
            if who or act or resf or kw:
                af.append('<a class="af-clear" href="%s">清除操作人 / 动作 / 结果 / 关键词筛选</a>'
                          % html.escape(furl(actor="", action="", res_new="", qnew="")))
        active_filters = "".join(af)
        reset_link = ('<a class="freset" href="%s" title="清空操作人 / 动作 / 结果 / 关键词，保留时间范围">重置</a>'
                      % html.escape(furl(actor="", action="", res_new="", qnew=""))) if (who or act or resf or kw) else ""

        # ---- 导出 CSV：与页面同一套筛选（actor/action/days/res），不分页 ----
        p_csv = {"days": span_d}
        if who:
            p_csv["actor"] = who
        if act:
            p_csv["action"] = act
        if resf:
            p_csv["res"] = resf
        if kw:
            p_csv["q"] = kw
        csv_link = ('<a class="fexp" href="/audit.csv?%s" title="按当前筛选导出 CSV（不分页，最多 5000 条，UTF-8 带 BOM）">导出当前筛选 CSV</a>'
                    % html.escape(urlencode(p_csv)))
        _auto_links = []
        for _av, _al in ((0, "关"), (30, "30s"), (60, "60s"), (120, "2m")):
            if _av == auto:
                _auto_links.append('<span class="on">%s</span>' % _al)
            else:
                _auto_links.append('<a href="%s">%s</a>' % (
                    html.escape(furl(anew=str(_av) if _av else "", pg=page)), _al))
        auto_html = '<span class="auto-links">自动刷新：%s</span>' % " · ".join(_auto_links)
        auto_meta = ('<meta http-equiv="refresh" content="%d; url=%s">' % (auto, html.escape(_strip_flash(self.path)))) if auto else ""

        # ---- 分页：首页 / 上一页 / 当前±2 / 下一页 / 尾页，全部保留 actor/action/days/res ----
        def plink(pn, label):
            p2 = {"page": pn, "days": span_d}
            if who:
                p2["actor"] = who
            if act:
                p2["action"] = act
            if resf:
                p2["res"] = resf
            if kw:
                p2["q"] = kw
            if auto:
                p2["auto"] = str(auto)
            return '<a class="tab" href="/audit?%s">%s</a>' % (html.escape(urlencode(p2)), label)

        pgr = []
        if pages > 1:
            if page > 1:
                pgr.append(plink(1, "« 首页"))
                pgr.append(plink(page - 1, "← 上一页"))
            else:
                pgr.append('<span class="tab off" aria-disabled="true">« 首页</span>')
                pgr.append('<span class="tab off" aria-disabled="true">← 上一页</span>')
            for pn in range(max(1, page - 2), min(pages, page + 2) + 1):
                pgr.append('<span class="tab on" aria-current="page">%d</span>' % pn
                           if pn == page else plink(pn, str(pn)))
            if page < pages:
                pgr.append(plink(page + 1, "下一页 →"))
                pgr.append(plink(pages, "尾页 »"))
            else:
                pgr.append('<span class="tab off" aria-disabled="true">下一页 →</span>')
                pgr.append('<span class="tab off" aria-disabled="true">尾页 »</span>')
        if total:
            pginfo = "第 %d / %d 页 · 第 %d–%d 条 · 共 %d 条 · 每页 %d" % (
                page, pages, (page - 1) * per + 1, min(total, page * per), total, per)
        else:
            pginfo = "第 1 / 1 页 · 共 0 条 · 每页 %d" % per
        pager = '<nav class="pager" aria-label="操作日志分页"><span class="pginfo">%s</span>%s</nav>' % (
            pginfo, " ".join(pgr))

        nav = self.nav_html(u["role"], "/audit")
        body = tpl("audit.html", {
            "USERMENU": self.umenu(u), "NAV": nav,
            "STAT_TODAY": str(today), "STAT_TODAY_OK": str(max(0, today - fails)),
            "STAT_FAIL": str(fails), "FAIL_CLS": fail_cls,
            "STAT_TOTAL": str(total), "STAT_ACTORS": str(stat_actors), "STAT_ACTIONS": str(stat_actions),
            "STAT_OKRATE": okrate, "STAT_OKBAR": str(okbar),
            "SPARK_BARS": spark_bars, "SPARK_LABS": spark_labs,
            "SPAN_LABEL": span_lbl, "ACTIVE_FILTERS": active_filters, "RESET_LINK": reset_link,
            "F_ACTOR": html.escape(who), "F_ACTOR_LIST": actor_list,
            "F_Q": html.escape(kw),
            "F_ACTION_OPTS": "".join(aopts), "F_DAY_OPTS": dopts, "F_RES_OPTS": "".join(res_opts),
            "CSV_LINK": csv_link,
            "AUTO_META": auto_meta, "AUTO_HTML": auto_html, "AUTO": (str(auto) if auto else ""),
            "AUDIT_ROWS": "".join(cells), "PAGER": pager,
        })
        return self._send(200, body)

    # ===== 操作日志导出 /audit.csv（GET；需 audit 权限）=====
    # 与 page_audit 相同的 actor/action/days/res 筛选，不分页，按 ts DESC, id DESC 取最新最多 5000 条。
    # CSV：UTF-8 BOM；表头 时间,操作人,动作,对象,内容,结果,IP；时间本地时间 %Y-%m-%d %H:%M:%S。
    # 以 = + - @ 开头的单元格前置单引号（防表格公式注入）；含逗号/换行/引号由 csv 模块转义。

    def page_users(self):
        u = self.require("users")
        if not u:
            return
        rows = q("SELECT * FROM users ORDER BY id")
        csrf = u["csrf"]
        trs = []
        for r in rows:
            uname = str(r["username"] or "")
            is_self = (uname == u["username"])
            role = r["role"] if r["role"] in ROLES else "viewer"
            opts = "".join('<option value="%s"%s>%s</option>' % (k, " selected" if r["role"] == k else "", ROLES[k])
                           for k in ("viewer", "operator", "admin") if k in ROLES)
            if is_self:
                # 当前登录账号不能改自己的角色：select 禁用，不渲染保存按钮
                role_cell = ('<select class="rolesel r-%s" name="role" aria-label="%s 的角色" disabled>%s</select>'
                             '<span class="dim" title="不能修改当前登录账号自己的角色">当前账号不可改角色</span>'
                             % (role, html.escape(uname), opts))
            else:
                role_cell = (
                    '<form class="rform" method="post" action="/users/role">'
                    '<input type="hidden" name="csrf" value="%s"><input type="hidden" name="id" value="%d">'
                    '<select class="rolesel r-%s" name="role" aria-label="%s 的角色">%s</select>'
                    '<button class="mini" title="保存角色变更">保存</button></form>'
                    % (html.escape(csrf), r["id"], role, html.escape(uname), opts))
            st = ('<span class="pill ok"><i class="dot ok"></i>启用</span>' if r["active"]
                  else '<span class="pill off"><i class="dot off"></i>停用</span>')
            tags = ""
            if is_self:
                tags += '<span class="utag utag-me">当前登录</span>'
            if r["must_change"]:
                tags += '<span class="utag utag-warn" title="首次登录或密码重置后需改密">待改密</span>'
            if is_self:
                # 与 resetpw 一致：当前登录账号行不渲染可提交的按钮/表单，只给纯文本说明
                tgl_form = '<span class="dim" title="不能停用当前登录的账号">当前账号不可停用</span>'
            elif r["active"]:
                tgl_form = (
                    '<form method="post" action="/users/toggle">'
                    '<input type="hidden" name="csrf" value="%s"><input type="hidden" name="id" value="%d">'
                    '<input type="hidden" name="want_active" value="0">'
                    '<button class="mini bad" aria-label="停用账号：%s" '
                    'title="停用后该账号会被立即登出">停用</button></form>'
                    % (html.escape(csrf), r["id"], html.escape(uname)))
            else:
                tgl_form = (
                    '<form method="post" action="/users/toggle">'
                    '<input type="hidden" name="csrf" value="%s"><input type="hidden" name="id" value="%d">'
                    '<input type="hidden" name="want_active" value="1">'
                    '<button class="mini primary" aria-label="启用账号：%s" '
                    'title="恢复该账号登录">启用</button></form>'
                    % (html.escape(csrf), r["id"], html.escape(uname)))
            if is_self:
                reset_html = ('<span class="dim" title="不能重置当前登录账号自己的密码，请到「改密」页修改">'
                              '当前账号请用「改密」</span>')
            else:
                reset_html = (
                    '<form method="post" action="/users/resetpw">'
                    '<input type="hidden" name="csrf" value="%s"><input type="hidden" name="id" value="%d">'
                    '<button class="mini" aria-label="重置密码：%s" '
                    'title="生成新的随机密码，并立即踢掉该账号的全部会话">重置密码</button></form>'
                    % (html.escape(csrf), r["id"], html.escape(uname))
                )
            last = time.strftime("%Y-%m-%d %H:%M", time.localtime(r["last_login_at"])) if r["last_login_at"] else ""
            trs.append(
                '<tr class="urow%s%s">'
                '<td class="num idc">%d</td>'
                '<td class="nm"><span class="uname" title="%s">%s</span>%s</td>'
                '<td>%s</td>'
                '<td>%s</td>'
                '<td class="num dim">%s</td>'
                '<td class="num dim">%s</td>'
                '<td class="ops"><div class="opsin">'
                '%s'
                '%s'
                '</div></td></tr>'
                % ((" self" if is_self else ""), ("" if r["active"] else " inactive"),
                   r["id"], html.escape(uname), html.escape(uname), tags,
                   role_cell,
                   st,
                   time.strftime("%Y-%m-%d", time.localtime(r["created_at"])),
                   last if last else "从未登录",
                   reset_html,
                   tgl_form))
        if not trs:
            trs.append('<tr><td class="uempty" colspan="7">暂无账号</td></tr>')
        n_total = len(rows)
        n_on = sum(1 for r in rows if r["active"])
        n_off = n_total - n_on
        n_admin = sum(1 for r in rows if r["role"] == "admin")

        # ---- 角色 × 权限矩阵：直接读 PERM（和路由守卫同源，不会写漂）----
        PERM_DEFS = (("view", "查看页面与数据"), ("dispatch", "下发配置"), ("approve", "批准 / 拒绝设备"),
                   ("audit", "查看操作日志"), ("users", "用户与角色管理"),
                   ("token", "注册密钥 / 吊销 / 删除设备"))
        prows = []
        for pk, pl in PERM_DEFS:
            pcs = []
            for rk in ("admin", "operator", "viewer"):
                if pk in PERM.get(rk, set()):
                    pcs.append('<td class="pc yes" title="%s 可用">✓</td>' % ROLES.get(rk, rk))
                else:
                    pcs.append('<td class="pc no" title="%s 不可用">—</td>' % ROLES.get(rk, rk))
            prows.append('<tr><td class="pl"><b>%s</b><span class="pk">%s</span></td>%s</tr>'
                         % (pl, pk, "".join(pcs)))
        perm_rows = "".join(prows)

        _qs = parse_qs(urlparse(self.path).query)
        info = (_qs.get("info") or [""])[0]
        err = (_qs.get("err") or [""])[0]
        if err:
            banner = '<div class="note err" role="alert">%s</div>' % html.escape(err)
        elif info:
            banner = '<div class="note">%s</div>' % html.escape(info)
        else:
            banner = ""
        _sec = (_qs.get("secret") or [""])[0]
        if _sec:
            _item = _once_take(_sec)
            if _item and _item[4] >= now():
                _kind, _un, _rl, _pw = _item[:4]
                if _kind == "create":
                    _msg = "已创建用户 %s（%s）。初始密码：%s（仅此次显示，首次登录需改密；请立即复制，刷新后不再显示）" % (_un, _rl or "—", _pw)
                else:
                    _msg = "已重置 %s 的密码：%s（仅此次显示，首次登录需改密；请立即复制，刷新后不再显示）" % (_un, _pw)
                banner += ('<div class="note" style="border-color:color-mix(in srgb,var(--acc) 48%%,var(--line));'
                           'background:color-mix(in srgb,var(--acc) 10%%,var(--panel2))">%s</div>' % html.escape(_msg))
            else:
                banner += '<div class="note">一次性密码已显示过或已过期，请重新创建用户或再次重置密码。</div>'
        # ---- 登录会话：sessions 表未过期会话 join users（当前会话打标、不可踢；踢下线走确认页 + 删行） ----
        srows = q("SELECT s.sid_hash, s.ip, s.ua, s.created_at, s.last_seen, s.expires_at, "
                  "u.username, u.role FROM sessions s JOIN users u ON u.id=s.uid "
                  "WHERE s.expires_at>? ORDER BY s.last_seen DESC, s.created_at DESC", (now(),))
        s_trs = []
        for sr in srows:
            is_cur = (sr["sid_hash"] == u["sid_hash"])
            _role = sr["role"] if sr["role"] in ROLES else "viewer"
            _ua = str(sr["ua"] or "").strip()
            _ua_disp = (_ua[:60] + ("…" if len(_ua) > 60 else "")) if _ua else "—"
            _ls = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(int(sr["last_seen"] or 0)))
            _ex = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(int(sr["expires_at"] or 0)))
            if is_cur:
                act = '<span class="utag utag-me" title="当前登录会话不可踢出，请用右上角退出登录">当前会话</span>'
            else:
                act = ('<form method="post" action="/sessions/kick">'
                       '<input type="hidden" name="csrf" value="%s">'
                       '<input type="hidden" name="sid" value="%s">'
                       '<input type="hidden" name="back" value="/users">'
                       '<button class="mini bad" type="submit" aria-label="踢下线：%s">踢下线</button></form>'
                       % (html.escape(csrf), html.escape(sr["sid_hash"]), html.escape(str(sr["username"]))))
            s_trs.append(
                '<tr class="urow%s">'
                '<td class="nm"><span class="uname">%s</span>%s</td>'
                '<td><span class="rolepill r-%s">%s</span></td>'
                '<td class="mono dim">%s</td>'
                '<td class="sua" title="%s">%s</td>'
                '<td class="num dim" title="%s">%s</td>'
                '<td class="num dim" title="%s">%s</td>'
                '<td class="ops"><div class="opsin">%s</div></td></tr>'
                % ((" self" if is_cur else ""),
                   html.escape(str(sr["username"])),
                   ('<span class="utag utag-me">当前登录</span>' if is_cur else ""),
                   _role, html.escape(ROLES.get(_role, _role)),
                   html.escape(str(sr["ip"] or "—")),
                   html.escape(_ua), html.escape(_ua_disp),
                   html.escape(_ls), html.escape(_ls),
                   html.escape(_ex), html.escape(_ex),
                   act))
        if not s_trs:
            s_trs.append('<tr><td class="uempty" colspan="7">当前没有未过期的登录会话</td></tr>')
        sessions_html = (
            '<div class="card">'
            '<h2>登录会话<span class="r">未过期会话 %d 个 · 按最近活跃排序 · 当前会话不可踢</span></h2>'
            '<div class="tw" role="region" tabindex="0" aria-label="登录会话表格，可横向滚动">'
            '<table class="utbl stbl"><caption class="sr">登录会话</caption>'
            '<thead><tr><th scope="col">账号</th><th scope="col">角色</th><th scope="col">IP</th>'
            '<th scope="col">客户端 UA</th><th scope="col">最近活跃</th><th scope="col">到期</th>'
            '<th scope="col">操作</th></tr></thead>'
            '<tbody>%s</tbody></table></div>'
            '<div class="tf">踢下线会立即删除该会话记录，对应浏览器 / 客户端的登录 Cookie 立即失效；'
            '当前登录会话请在右上角「退出登录」。所有踢下线操作写入操作日志。</div>'
            '</div>' % (len(srows), "".join(s_trs))
        )
        body = tpl("users.html", {
            "USERMENU": self.umenu(u),
            "NAV": self.nav_html(u["role"], "/users"),
            "BANNER": banner,
            "ROWS": "".join(trs),
            "SESSIONS_CARD": sessions_html,
            "CSRF": csrf,
            # 新建账号默认最小权限（viewer 排第一并显式 selected）；保存仍在服务端校验 role ∈ ROLES
            "ROLEOPTS": "".join('<option value="%s"%s>%s</option>'
                                % (k, " selected" if k == "viewer" else "", ROLES[k])
                                for k in ("viewer", "operator", "admin") if k in ROLES),
            "U_TOTAL": str(n_total), "U_ON": str(n_on), "U_OFF": str(n_off), "U_ADMIN": str(n_admin),
            "PERM_ROWS": perm_rows,
        })
        return self._send(200, body)

    # ===== do_users：路由 / 字段 / audit 逻辑与生效版完全一致，只修 Location 未 URL 编码的 bug =====
    # 现网 do_users 把中文直接拼进 redirect("/users?info=中文")，http.server 用 latin-1 编码响应头会
    # 抛 UnicodeEncodeError → 建号 / 改角色 / 重置密码 / 停用启用全都 500。这里统一套 quote()（和其它
    # 页面 /groups /templates /dispatch 的写法一致），提示文案原样保留；page_users 用 parse_qs 读回。

    def setting(self, key, default=""):
        return db_setting(key, default)

    def set_setting(self, key, val):
        return db_set_setting(key, val)

    def base_cfg(self):
        return _base_cfg_dict()


    def device_auth(self):
        h = self.headers.get("Authorization") or ""
        if not h.lower().startswith("bearer "):
            return None
        tok = h[7:].strip()
        if not tok:
            return None
        return q("SELECT * FROM devices WHERE token_hash=?", (sid_hash(tok),), one=True)

    def send_json(self, code, obj, extra=None):
        return self._send(code, json.dumps(obj, ensure_ascii=False), "application/json; charset=utf-8", extra)

    def mcp_authorized(self):
        tok = current_mcp_token()
        if not tok:
            self.send_json(503, {"code": 503, "msg": "mcp token not configured"})
            return False
        auth = (self.headers.get("Authorization") or "").strip()
        if not auth.startswith("Bearer ") or not ct_eq(auth[7:].strip(), tok):
            ip = client_ip(self)
            blocked, retry = _mcp_bad_hit(ip)
            if blocked:
                # 与 /api/v1/report 同款：超阈值直接 429 + Retry-After，不再写审计
                self.send_json(429, {"code": 429, "msg": "too many bad token attempts"},
                               extra=[("Retry-After", str(retry)),
                                      ("WWW-Authenticate", 'Bearer realm="fleet-mcp"')])
                return False
            audit("mcp", "MCP 鉴权", detail="令牌无效", result="拒绝", ip=ip)
            self.send_json(401, {"code": 401, "msg": "mcp unauthorized"},
                           extra=[("WWW-Authenticate", 'Bearer realm="fleet-mcp"')])
            return False
        return True

    def mcp_ping(self):
        if not self.mcp_authorized():
            return
        return self.send_json(200, {"code": 0, "ok": True, "name": "fleet-adb", "version": "1.0"})

    def _fleet_device_rows(self):
        rows = q("SELECT device_id,name,note,model,approved,state,last_seen,online_win,app_ver,app_ver_code "
                 "FROM devices ORDER BY approved DESC, last_seen DESC")
        out = []
        for r in rows:
            out.append({
                "device_id": r["device_id"],
                "name": r["name"] or "",
                "note": r["note"] or "",
                "model": r["model"] or "",
                "approved": bool(r["approved"]),
                "state": r["state"] or "",
                "online": _device_online(r["approved"], r["last_seen"], r["online_win"]),
                "last_seen": r["last_seen"] or 0,
                "app_ver": r["app_ver"] or "",
                "app_ver_code": r["app_ver_code"] or 0,
            })
        return out

    def mcp_devices(self):
        if not self.mcp_authorized():
            return
        return self.send_json(200, {"code": 0, "devices": self._fleet_device_rows()},
                              extra=[("Cache-Control", "no-store")])

    # ---- 公网 Streamable HTTP MCP（/mcp-rpc）：工具在服务端实现 ----

    def mcp_tool_list_fleet_devices(self, args):
        return _mcp_list_fleet_devices(args, self._fleet_device_rows())

    def mcp_tool_fill_adb_serials(self, args):
        owner = self
        return _fill_adb_serials(args, self._fleet_device_rows(), client_ip(self),
                                 lambda payload: _MCP_BUSINESS._write_device_name(owner, payload),
                                 lambda payload: _MCP_BUSINESS._set_device_name(owner, payload),
                                 lambda: self._fleet_device_rows())

    def mcp_tool_set_device_note(self, args):
        args = args if isinstance(args, dict) else {}
        did_raw = args.get("device_id")
        note_raw = args.get("note")
        if not isinstance(did_raw, str):
            return {"ok": False, "error": "invalid device_id: must be a string",
                    "before_note": "", "after_note": ""}
        if not isinstance(note_raw, str):
            return {"ok": False, "error": "invalid note: must be a string",
                    "before_note": "", "after_note": ""}
        did = did_raw.strip()
        note = note_raw.strip()
        if not re.fullmatch(r"[A-Za-z0-9._:-]{4,64}", did):
            return {"ok": False, "error": "invalid device_id",
                    "before_note": "", "after_note": ""}
        if len(note) > 120 or any(ord(ch) < 32 for ch in note):
            return {"ok": False, "error": "invalid note: max 120 chars, no control characters",
                    "before_note": "", "after_note": ""}
        exp_present = "expected_note" in args
        expected = ""
        if exp_present:
            ev = args.get("expected_note")
            if not isinstance(ev, str):
                return {"ok": False, "error": "invalid expected_note: must be a string",
                        "before_note": "", "after_note": ""}
            expected = ev
        row = q("SELECT note, approved FROM devices WHERE device_id=?", (did,), one=True)
        if not row:
            return {"ok": False, "error": "device not found", "before_note": "", "after_note": ""}
        cur = row["note"] or ""
        if not row["approved"]:
            return {"ok": False, "error": "device not approved",
                    "before_note": cur, "after_note": cur}
        if exp_present and expected != cur:
            return {"ok": False, "error": "note changed", "current_note": cur,
                    "before_note": cur, "after_note": cur}
        if cur == note:
            return {"ok": True, "changed": False, "device_id": did, "note": note,
                    "before_note": cur, "after_note": cur}
        wblocked, wretry = _mcp_write_hit(client_ip(self))
        if wblocked:
            return {"ok": False, "error": "write_rate_limited", "retry_after": wretry,
                    "before_note": cur, "after_note": cur}
        # 原子 expected 守卫：把旧值条件放进同一条 UPDATE 的 WHERE；不传 expected 时保持普通 set 语义
        if exp_present:
            nr = qx("UPDATE devices SET note=? "
                    "WHERE device_id=? AND COALESCE(note,'')=? AND approved=1", (note, did, expected))
        else:
            nr = qx("UPDATE devices SET note=? "
                    "WHERE device_id=? AND approved=1", (note, did))
        if not nr:
            row2 = q("SELECT note, approved FROM devices WHERE device_id=?", (did,), one=True)
            if not row2:
                return {"ok": False, "error": "device not found",
                        "before_note": "", "after_note": ""}
            cur2 = row2["note"] or ""
            if not row2["approved"]:
                return {"ok": False, "error": "device not approved",
                        "before_note": cur2, "after_note": cur2}
            return {"ok": False, "error": "note changed", "current_note": cur2,
                    "before_note": cur2, "after_note": cur2}
        audit("mcp", "MCP 修改备注", target=did,
              detail="%s → %s" % (cur or "(空)", note or "(空)"), ip=client_ip(self))
        return {"ok": True, "changed": True, "device_id": did, "note": note,
                "before_note": cur, "after_note": note}

    # ---- 内部只读辅助（get_device / get_audit / list_alerts）：已不再作为 /mcp-rpc 工具暴露（按新规格只暴露 3 个业务工具），保留函数供内部/兼容调用 ----
    def mcp_rpc(self, raw):
        """POST /mcp-rpc：无状态 Streamable HTTP MCP（JSON-RPC 2.0，application/json 响应）。"""
        if not self.mcp_authorized():
            return
        try:
            body = json.loads(raw or "")
        except Exception:
            return self.send_json(400, {"jsonrpc": "2.0", "id": None,
                                        "error": {"code": -32700, "message": "parse error"}})
        if isinstance(body, list):
            if not body:
                return self.send_json(400, {"jsonrpc": "2.0", "id": None,
                                            "error": {"code": -32600, "message": "invalid request"}})
            if len(body) > MCP_RPC_BATCH_MAX:
                return self.send_json(400, {
                    "jsonrpc": "2.0", "id": None,
                    "error": {"code": -32600,
                              "message": "batch too large (max %d)" % MCP_RPC_BATCH_MAX}})
            outs = []
            for m in body:
                r = self._mcp_rpc_one(m)
                if r is not None:
                    outs.append(r)
            if not outs:
                return self._send(202, "", "application/json; charset=utf-8")
            return self.send_json(200, outs)
        if not isinstance(body, dict):
            return self.send_json(400, {"jsonrpc": "2.0", "id": None,
                                        "error": {"code": -32600, "message": "invalid request"}})
        r = self._mcp_rpc_one(body)
        if r is None:
            return self._send(202, "", "application/json; charset=utf-8")
        return self.send_json(200, r)

    def _mcp_rpc_one(self, msg):
        """处理一条 JSON-RPC 消息；通知（无 id / notifications/*）返回 None，HTTP 层回 202 空响应。"""
        if not isinstance(msg, dict):
            return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "invalid request"}}
        mid = msg.get("id")
        is_notif = ("id" not in msg) or (mid is None)
        method = msg.get("method")
        params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
        if not isinstance(method, str) or not method:
            if is_notif:
                return None
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32600, "message": "invalid request"}}

        def ok(result):
            return None if is_notif else {"jsonrpc": "2.0", "id": mid, "result": result}

        if method == "initialize":
            return ok({
                # 只回显白名单内的协议版本；未知/非字符串一律回服务端最高支持版本
                "protocolVersion": _mcp_protocol_pick(params.get("protocolVersion")),
                "capabilities": {"tools": {"listChanged": False}, "resources": {}, "prompts": {}},
                "serverInfo": {"name": "fleet-adb", "version": "1.0.0"},
                "instructions": ("fleet-adb MCP（公网 Streamable HTTP）：只有 3 个工具：list_fleet_devices 看 fleet 设备"
                                 "（device_id 是 APK Android ID；name 是 Web 设备页手填的设备名，最长 32 字符；note 是备注，"
                                 "最长 120 字符）；fill_adb_serials 按调用方显式提供的 device_id → adb_serial 映射"
                                 "（items 和/或 mapping，至少给一个）填写设备 name（只写 approved 设备；dry_run 只预览；"
                                 "overwrite=true 才覆盖已有不同名；映射由调用方提供，服务端没有 ADB 缓存、不运行 adb，"
                                 "绝不从 APK serial/Android ID 推断）；set_device_note 改备注（≤120 字符，空串清空，"
                                 "expected_note 旧值守卫）。"),
            })
        if method.startswith("notifications/"):
            return None
        if method == "ping":
            return ok({})
        if method == "tools/list":
            return ok({"tools": MCP_RPC_TOOLS})
        if method == "tools/call":
            name = params.get("name")
            args = params.get("arguments")
            if not isinstance(args, dict):
                args = {}
            fn = {
                "list_fleet_devices": self.mcp_tool_list_fleet_devices,
                "fill_adb_serials": self.mcp_tool_fill_adb_serials,
                "set_device_note": self.mcp_tool_set_device_note,
            }.get(name)
            if fn is None:
                if is_notif:
                    return None
                return {"jsonrpc": "2.0", "id": mid,
                        "error": {"code": -32602, "message": "unknown tool: %s" % name}}
            try:
                data = fn(args)
                text = json.dumps(data, ensure_ascii=False, indent=2)
                result = {"content": [{"type": "text", "text": text}], "isError": False}
            except Exception as e:
                result = {"content": [{"type": "text", "text": str(e) or e.__class__.__name__}],
                          "isError": True}
            return ok(result)
        if method == "resources/list":
            return ok({"resources": []})
        if method == "resources/templates/list":
            return ok({"resourceTemplates": []})
        if method == "prompts/list":
            return ok({"prompts": []})
        if is_notif:
            return None
        return {"jsonrpc": "2.0", "id": mid,
                "error": {"code": -32601, "message": "method not found: %s" % method}}

    def api_post(self, p, raw):
        try:
            data = json.loads(raw or "{}")
            if not isinstance(data, dict):
                raise ValueError
        except Exception:
            return self.send_json(400, {"code": 400, "msg": "invalid json"})
        ip = client_ip(self)

        def _num(v, lo, hi):
            # 设备上报的值不可信：强转 + 夹到合理范围，避免脏字符串进入页面/CSV
            if v is None or isinstance(v, bool):
                return None
            try:
                n = int(round(float(v)))
            except Exception:
                return None
            return max(lo, min(hi, n))

        def _txt(v, maxlen):
            if v is None:
                return None
            s = str(v).strip()[:maxlen]
            return s or None

        def _opt_bool(v):
            if v is None:
                return None
            if isinstance(v, bool):
                return 1 if v else 0
            s = str(v).strip().lower()
            if s in ("1", "true", "yes", "on"):
                return 1
            if s in ("0", "false", "no", "off"):
                return 0
            return None

        if p == "/api/v1/mcp/devices/name":
            return _MCP_BUSINESS._set_device_name(self, data)
        if p == "/api/v1/mcp/devices/note":
            if not self.mcp_authorized():
                return
            did_raw = data.get("device_id")
            note_raw = data.get("note")
            if not isinstance(did_raw, str):
                return self.send_json(400, {"code": 400, "msg": "invalid device_id: must be a string"})
            if not isinstance(note_raw, str):
                return self.send_json(400, {"code": 400, "msg": "invalid note: must be a string"})
            did = did_raw.strip()
            note = note_raw.strip()
            if not did or not re.fullmatch(r"[A-Za-z0-9._:-]{4,64}", did):
                return self.send_json(400, {"code": 400, "msg": "invalid device_id"})
            if len(note) > 120 or any(ord(ch) < 32 for ch in note):
                return self.send_json(400, {"code": 400, "msg": "invalid note: max 120 chars, no control characters"})
            exp_present = "expected_note" in data
            expected = ""
            if exp_present:
                ev = data.get("expected_note")
                if not isinstance(ev, str):
                    return self.send_json(400, {"code": 400, "msg": "invalid expected_note: must be a string"})
                expected = ev
            row = q("SELECT note, approved FROM devices WHERE device_id=?", (did,), one=True)
            if not row:
                return self.send_json(404, {"code": 404, "msg": "device not found",
                                            "before_note": "", "after_note": ""})
            cur = row["note"] or ""
            if not row["approved"]:
                return self.send_json(409, {"code": 409, "msg": "device not approved",
                                            "before_note": cur, "after_note": cur})
            if exp_present and expected != cur:
                return self.send_json(409, {"code": 409, "msg": "note changed", "current_note": cur,
                                            "before_note": cur, "after_note": cur})
            if cur == note:
                return self.send_json(200, {"code": 0, "changed": False, "device_id": did, "note": note,
                                            "before_note": cur, "after_note": cur})
            wblocked, wretry = _mcp_write_hit(ip)
            if wblocked:
                return self.send_json(429, {"code": 429, "msg": "too many MCP writes",
                                            "before_note": cur, "after_note": cur},
                                      extra=[("Retry-After", str(wretry))])
            if exp_present:
                nr = qx("UPDATE devices SET note=? "
                        "WHERE device_id=? AND COALESCE(note,'')=? AND approved=1", (note, did, expected))
            else:
                nr = qx("UPDATE devices SET note=? "
                        "WHERE device_id=? AND approved=1", (note, did))
            if not nr:
                row2 = q("SELECT note, approved FROM devices WHERE device_id=?", (did,), one=True)
                if not row2:
                    return self.send_json(404, {"code": 404, "msg": "device not found",
                                                "before_note": "", "after_note": ""})
                cur2 = row2["note"] or ""
                if not row2["approved"]:
                    return self.send_json(409, {"code": 409, "msg": "device not approved",
                                                "before_note": cur2, "after_note": cur2})
                return self.send_json(409, {"code": 409, "msg": "note changed",
                                            "current_note": cur2,
                                            "before_note": cur2, "after_note": cur2})
            audit("mcp", "MCP 修改备注", target=did,
                  detail="%s → %s" % (cur or "(空)", note or "(空)"), ip=ip)
            return self.send_json(200, {"code": 0, "changed": True, "device_id": did, "note": note,
                                        "before_note": cur, "after_note": note})
        if p == "/api/v1/register":
            if _reg_rate(ip):
                return self.send_json(429, {"code": 429, "msg": "too many register attempts"},
                                      extra=[("Retry-After", "900")])
            key = (self.headers.get("X-Register-Key") or "").strip()
            sk = self.setting("register_key")
            if not key or not sk or not ct_eq(key, sk):
                _reg_rate(ip, bad=True)
                audit("device", "设备注册", detail="注册密钥错误", result="拒绝", ip=ip)
                return self.send_json(401, {"code": 401, "msg": "register key invalid"})
            _reg_rate(ip, reset=True)
            did = str(data.get("device_id") or "").strip()
            if not did:
                return self.send_json(400, {"code": 400, "msg": "device_id required"})
            if not re.fullmatch(r"[A-Za-z0-9._:-]{4,64}", did):
                return self.send_json(400, {"code": 400, "msg": "device_id must match [A-Za-z0-9._:-]{4,64}"})
            model_v, android_v = _txt(data.get("model"), 64), _txt(data.get("android"), 64)
            tok = secrets.token_urlsafe(24)
            row = q("SELECT device_id, approved FROM devices WHERE device_id=?", (did,), one=True)
            was_approved = bool(row and row["approved"])
            if row:
                _revoke_runtime(did)
                if was_approved:
                    # 已认证设备用注册密钥重新注册：不能直接换走令牌，退回待认证由管理员重新批准
                    q("UPDATE devices SET model=?, android=?, token_hash=?, last_ip=?, approved=0, state='pending', last_seen=? WHERE device_id=?",
                      (model_v, android_v, sid_hash(tok), ip, now(), did))
                else:
                    # 重新注册后清掉「已吊销」标记（state='pending'），管理员才能重新批准
                    q("UPDATE devices SET model=?, android=?, token_hash=?, last_ip=?, state='pending', last_seen=? WHERE device_id=?",
                      (model_v, android_v, sid_hash(tok), ip, now(), did))
                approved = False
            else:
                q("INSERT INTO devices(device_id,model,android,token_hash,state,approved,last_seen,created_at,last_ip) "
                  "VALUES(?,?,?,?,?,0,?,?,?)",
                  (did, model_v, android_v, sid_hash(tok), "pending", now(), now(), ip))
                approved = False
            audit("device:" + did, "设备注册", target=did,
                  detail="机型 %s · 来源 %s%s" % (model_v or "?", ip, " · 原已认证，需重新批准" if was_approved else ""), ip=ip)
            return self.send_json(200, {"code": 0, "approved": approved, "token": tok,
                                        "msg": "ok" if approved else "waiting_approval"})
        if p == "/api/v1/report":
            dev = self.device_auth()
            if not dev:
                blocked, retry = _report_bad_hit(ip)
                if blocked:
                    # 超阈值直接 429，不写 audit，避免无效令牌刷审计
                    return self.send_json(429, {"code": 429, "msg": "too many bad token attempts"},
                                          extra=[("Retry-After", str(retry))])
                audit("device", "上报", detail="令牌无效", result="拒绝", ip=ip)
                return self.send_json(401, {"code": 401, "msg": "bad token"})
            if not dev["approved"]:
                return self.send_json(403, {"code": 403, "msg": "pending_approval"})
            model_v, android_v = _txt(data.get("model"), 64), _txt(data.get("android"), 64)
            cpu_v, mem_v = _num(data.get("cpu"), 0, 100), _num(data.get("mem"), 0, 100)
            disk_v, temp_v = _num(data.get("disk"), 0, 100), _num(data.get("temp"), -30, 120)
            bat_v = _num(data.get("battery"), 0, 100)
            rx_v, tx_v = _num(data.get("rx"), 0, 10 ** 15), _num(data.get("tx"), 0, 10 ** 15)
            up_v = _num(data.get("uptime_s"), 0, 10 ** 12)
            br_v = _num(data.get("bitrate_kbps"), 0, 1000000)
            state_v = _txt(data.get("state"), 24) or "running"
            region_v = _txt(data.get("region"), 48)
            ver_v = _txt(data.get("ver"), 24)
            ver_code_v = _num(data.get("ver_code"), 0, 100000000) or 0
            rec_v = _opt_bool(data.get("reconnect"))
            ada_v = _opt_bool(data.get("adaptive"))
            # 配置回执（可选）：新版 APK 在上报里回传已应用到本机的 cfg_version；旧 APK 不发则保持原值
            ack_ver = _num(data.get("cfg_version"), 0, 10 ** 9)
            if ack_ver is None:
                ack_ver = _num(data.get("applied_version"), 0, 10 ** 9)
            _report_t = now()
            # per-device 在线窗口：按该设备生效的 report_sec 算 win = max(1800, report_sec*2 + 300) 写回 devices.online_win
            _cfg = self.cfg_for(dev["device_id"])
            try:
                _rsec = int(float(_cfg.get("report_sec")))
            except Exception:
                _rsec = 0
            _owin = max(1800, _rsec * 2 + 300) if _rsec > 0 else 1800
            _rep_ver = int(dev["cfg_version"] or 0)
            fields = ("model=?,android=?,cpu=?,mem=?,disk=?,temp=?,battery=?,rx=?,tx=?,uptime_s=?,"
                      "state=?,region=?,last_seen=?,last_ip=?,bitrate_kbps=?,app_ver=?,app_ver_code=?,"
                      "reconnect=?,adaptive=?,online_win=?")
            hb_values = (model_v, android_v, cpu_v, mem_v, disk_v, temp_v, bat_v, rx_v, tx_v, up_v,
                         state_v, region_v, _report_t, ip, br_v,
                         ver_v or "", ver_code_v, rec_v, ada_v, _owin)
            # These columns are NOT NULL in existing databases; optional/missing report input must not write NULL.
            hb_values = (model_v or "", android_v or "", cpu_v, mem_v, disk_v, temp_v, bat_v, rx_v, tx_v, up_v,
                         state_v or "", region_v or "", _report_t, ip or "", br_v,
                         ver_v or "", ver_code_v, rec_v or 0, ada_v or 0, _owin)
            hb_state = _heartbeat_tx(dev["device_id"], fields,
                                     hb_values, (data.get("cfg_version"), data.get("applied_version")), _report_t)
            if hb_state == "revoked":
                return self.send_json(403, {"code": 403, "msg": "pending_approval"})
            ack_ok = hb_state == "ok"
            # 指标历史（仅供设备详情页绘制近 24h 趋势）；每次上报记一条，保留 7 天
            try:
                q("INSERT INTO device_history(device_id,ts,cpu,mem,disk,temp,battery,rx,tx) VALUES(?,?,?,?,?,?,?,?,?)",
                  (dev["device_id"], _report_t, cpu_v, mem_v, disk_v, temp_v, bat_v, rx_v, tx_v))
            except Exception:
                pass
            # 响应里带回 cfg_version（当前版本号）供新版 APK 在“已成功应用 config”后于下一次上报回传；
            # 旧 APK 忽略该字段，继续走服务端保守判定。
            return self.send_json(200, {"code": 0, "ts": _report_t, "cfg_version": _rep_ver,
                                        "config": _cfg, "cfg_ack_accepted": ack_ok})
        return self.send_json(404, {"code": 404, "msg": "not found"})

    def api_config(self):
        ip = client_ip(self)
        dev = self.device_auth()
        if not dev:
            # 与 /api/v1/report 同款 per-IP 无效令牌限速：超阈值 429 + Retry-After，且只在前若干次写 audit
            blocked, retry = _config_bad_hit(ip)
            if blocked:
                return self.send_json(429, {"code": 429, "msg": "too many bad token attempts"},
                                      extra=[("Retry-After", str(retry))])
            audit("device", "拉取配置", detail="令牌无效", result="拒绝", ip=ip)
            return self.send_json(401, {"code": 401, "msg": "bad token"})
        if not dev["approved"]:
            return self.send_json(403, {"code": 403, "msg": "pending_approval"})
        return self.send_json(200, {"code": 0, "approved": True, "config": self.cfg_for(dev["device_id"])})

    # ---- P2：设备页 / 下发页 ----


    def nav_html(self, role, active):
        perms = PERM.get(role, set())
        out = []
        for label, href, need in NAV_ITEMS:
            if need not in perms:
                continue
            cls = "tab on" if href == active else "tab"
            out.append('<a class="%s" href="%s">%s</a>' % (cls, href, label))
        return "".join(out)



    def do_regkey(self, form, u):
        if "token" not in PERM.get(u["role"], set()):
            return self._send(403, "forbidden", "text/plain; charset=utf-8")
        new = "sk-reg-" + secrets.token_hex(8)
        self.set_setting("register_key", new)
        audit(u["username"], "更换注册密钥", detail="新密钥后旧密钥立即失效", ip=client_ip(self))
        return self.redirect("/devices?info=" + quote("已更换注册密钥，旧密钥立即失效"))

# ===== P3：手动分组 / 分组默认模板 / 模板库（类体内后定义覆盖上方同名实现）=====
    def group_list(self):
        # cnt 只统计已批准（approved=1）设备：与看板/设备页的「已认证设备」口径一致
        return q("SELECT g.*, (SELECT COUNT(*) FROM devices d WHERE d.group_id=g.id AND d.approved=1) cnt "
                 "FROM groups g ORDER BY g.sort, g.id")

    def group_of(self, did):
        return _group_of(did)

    def template_list(self):
        return q("SELECT * FROM templates ORDER BY id")

    def template_opts(self, sel=0, tlist=None):
        sel = int(sel or 0)
        out = ['<option value="0"%s>（不指定 · 沿用全局默认）</option>' % (" selected" if not sel else "")]
        for t in (self.template_list() if tlist is None else tlist):
            out.append('<option value="%d"%s>%s</option>' % (t["id"], " selected" if sel == t["id"] else "", html.escape(t["name"])))
        return "".join(out)

    def cfg_of_template(self, tid):
        return _cfg_of_template(tid)

    def base_full(self):
        return _base_full()

    def cfg_for(self, did):
        return cfg_for_did(did)

    def eff_limits(self, dids):
        return _eff_limits(dids)

    _CFG_NUM_FIELDS = ("width", "height", "fps", "bitrate_kbps", "report_sec",
                       "cpu_limit", "temp_limit", "battery_stop", "gop")

    def _cfg_num_error(self, form):
        """数字字段非空时必须是 1–8 位纯数字整数；返回第一个不合法的字段名（空串 = 全部合法）。
        防止 form_cfg.num 把乱填的非数字静默当默认值写进模板 / 全局默认 JSON。"""
        for k in self._CFG_NUM_FIELDS:
            raw = str((form.get(k) or [""])[0]).strip()
            if raw and not re.fullmatch(r"[0-9]{1,8}", raw):
                return k
        return ""

    def form_cfg(self, form):
        def num(k, d, lo=None, hi=None):
            try:
                v = int((form.get(k) or [str(d)])[0])
            except Exception:
                v = d
            if lo is not None:
                v = max(lo, v)
            if hi is not None:
                v = min(hi, v)
            return v

        def tri(k):
            # 三态布尔：'0'/'false'/'off' → False；'1'/'on'/'true' → True；
            # 缺失或空串（未勾选的 checkbox / 继承）→ False。模板保存另由 form_cfg_tpl 处理「空 = 跳过」。
            if k not in form:
                return False
            s = str((form.get(k) or [""])[0]).strip().lower()
            return s not in ("", "0", "false", "off", "no")

        rtmp = (form.get("rtmp") or [""])[0].strip()[:512].replace("\r", "").replace("\n", "")
        codec = str((form.get("codec") or ["h264"])[0]).strip().lower()
        if codec not in ("h264", "h265"):
            codec = "h264"
        return {"rtmp": rtmp, "width": num("width", 1080, 64, 4096),
                "height": num("height", 2400, 64, 4096), "fps": num("fps", 30, 1, 60),
                "bitrate_kbps": num("bitrate_kbps", 4000, 100, 50000),
                "codec": codec, "gop": num("gop", 2, 1, 60),
                "auto_start": tri("auto_start"), "reconnect": tri("reconnect"),
                "screen_off": tri("screen_off"), "report_sec": num("report_sec", 600, 30, 86400),
                "cpu_limit": num("cpu_limit", 70, 1, 100), "temp_limit": num("temp_limit", 45, 20, 100),
                "battery_stop": num("battery_stop", 20, 0, 100)}

    def form_cfg_tpl(self, form):
        """模板保存专用：留空的字段不落库（运行时回退全局默认），让「留空继承」文案属实。
        布尔三态：''（或字段缺失）= 继承跳过不写；'1'/'on' = 开；'0'/'off' = 关。"""
        cfg = self.form_cfg(form)
        for k in ("width", "height", "fps", "bitrate_kbps", "gop", "report_sec",
                  "cpu_limit", "temp_limit", "battery_stop"):
            if not (form.get(k) or [""])[0].strip():
                cfg.pop(k, None)
        if not (form.get("rtmp") or [""])[0].strip():
            cfg.pop("rtmp", None)
        if not (form.get("codec") or [""])[0].strip():
            cfg.pop("codec", None)
        for k in ("auto_start", "reconnect", "screen_off"):
            raw = str((form.get(k) or [""])[0]).strip().lower()
            if k not in form or raw == "":
                cfg.pop(k, None)
            elif raw in ("0", "false", "off", "no"):
                cfg[k] = False
            elif raw in ("1", "true", "on", "yes"):
                cfg[k] = True
            else:
                cfg.pop(k, None)
        return cfg

    def pct(self, v):
        try:
            n = float(v)
        except Exception:
            n = None
        if n is None or n != n:
            return '<span class="dim">—</span>'
        n = max(0.0, min(100.0, n))
        cls = "bad" if n >= 80 else ("warn" if n >= 60 else "")
        iv = int(round(n))
        return '<span class="bar %s"><i style="width:%d%%"></i></span> <span class="mono">%d%%</span>' % (cls, iv, iv)

    def page_dashboard(self):
        u = self.require("view")
        if not u:
            return
        tnow = now()
        qp = parse_qs(urlparse(self.path).query, keep_blank_values=True)
        try:
            gid = int((qp.get("g") or ["0"])[0] or 0)
        except Exception:
            gid = 0
        if gid < 0:
            gid = 0
        watch_all = (qp.get("watch") or [""])[0].strip().lower() == "all"
        try:
            auto = int((qp.get("auto") or ["0"])[0])
        except Exception:
            auto = 0
        if auto not in (30, 60, 120):
            auto = 0
        def _live(r):
            return _device_online((r["approved"] if "approved" in r.keys() else 1), r["last_seen"], r["online_win"], tnow)

        def _txt(r, k):
            try:
                return str(r[k] or "")
            except Exception:
                return ""

        def _esc(v):
            return html.escape(str(v if v is not None else ""))

        def _age(ts):
            if not ts:
                return "—"
            d = tnow - ts
            if d < 0:
                d = 0
            if d < 60:
                return "刚刚"
            if d < 3600:
                return "%d 分钟前" % (d // 60)
            if d < 86400:
                return "%d 小时前" % (d // 3600)
            return "%d 天前" % (d // 86400)

        glist = self.group_list()
        if gid and gid not in set(int(g["id"]) for g in glist):
            gid = 0  # 分组已删除 / 非法 ?g=：回退「全部分组」，避免显示全部分组却 0 台设备
        allrows = q("SELECT d.*, g.name gname, g.id gid FROM devices d LEFT JOIN groups g ON g.id=d.group_id "
                    "WHERE d.approved=1 ORDER BY d.last_seen DESC, d.device_id")
        devs = [r for r in allrows if (r["gid"] or 0) == gid] if gid else list(allrows)
        # 每台设备生效告警阈值（与 cfg_for 同优先级：全局默认 → 分组模板 → 单设备覆盖）。
        # 只算当前范围 devs（不是 allrows）。
        limits = self.eff_limits([r["device_id"] for r in devs])

        def _lim(did):
            return limits.get(did) or {"cpu_limit": 70, "temp_limit": 45, "battery_stop": 20,
                                       "src_cpu_limit": "全局默认", "src_temp_limit": "全局默认",
                                       "src_battery_stop": "全局默认"}

        def _url(**over):
            """看板内链接只带 g / auto / watch 三个参数（06 设备表格已移除，q/st/sort/page 不再用）。"""
            d = {"g": gid, "auto": auto, "watch": ("all" if watch_all else "")}
            d.update(over)
            out = []
            for k in ("g", "auto", "watch"):
                v = d.get(k)
                if k == "g":
                    try:
                        v = int(v)
                    except Exception:
                        v = 0
                    if not v:
                        continue
                elif k == "auto":
                    try:
                        v = int(v or 0)
                    except Exception:
                        v = 0
                    if v <= 0:
                        continue
                else:
                    v = str(v or "")
                    if not v:
                        continue
                out.append((k, v))
            return ("/?" + urlencode(out)) if out else "/"

        # ===== 统计口径：当前范围内全部已批准设备 devs，不受 q/st 影响 =====
        on = [r for r in devs if _live(r)]
        scope_total = len(devs)
        scope_on = len(on)

        def _cls_cpu_d(v, th):
            if v is None:
                return "none"
            return "bad" if v >= th else ("warn" if v >= max(0, th - 10) else "ok")

        def _cls_tmp_d(v, th):
            if v is None:
                return "none"
            return "bad" if v >= th else ("warn" if v >= th - 5 else "ok")

        def _cls_bat_d(v, th):
            if v is None:
                return "none"
            return "warn" if v < th else "ok"

        def _vals(rows, key):
            return [r[key] for r in rows if r[key] is not None]

        def _avg(rows, key):
            vs = _vals(rows, key)
            return (sum(vs) / float(len(vs))) if vs else None

        def _cls_pct(v):
            if v is None:
                return "none"
            return "bad" if v >= 80 else ("warn" if v >= 60 else "ok")

        def _cls_tmp(v):
            if v is None:
                return "none"
            return "bad" if v >= 45 else ("warn" if v >= 40 else "ok")

        def _numtxt(v):
            return "—" if v is None else str(int(round(v)))

        hot = sum(1 for r in on if r["cpu"] is not None and r["cpu"] >= _lim(r["device_id"])["cpu_limit"])
        hot_t = sum(1 for r in on if r["temp"] is not None and r["temp"] >= _lim(r["device_id"])["temp_limit"])
        low = sum(1 for r in on if r["battery"] is not None and r["battery"] < _lim(r["device_id"])["battery_stop"])
        # 待认证是全库口径（不受当前 ?g= 分组范围影响）；其中包含已吊销（需设备重新注册后再批准）的设备
        pend = q("SELECT COUNT(*) c FROM devices WHERE approved=0", one=True)["c"]
        pend_revoked = q("SELECT COUNT(*) c FROM devices WHERE approved=0 AND (state='revoked' OR token_hash IS NULL)",
                         one=True)["c"]

        # ---------- 1. 状态总览：环形仪表（内联 SVG） ----------
        _C = 2 * 3.141592653589793 * 40.0  # r=40 → 周长约 251.3

        def _ring(pv, cls, big, small, name, sub, tip=""):
            p = 0.0 if pv is None else max(0.0, min(100.0, float(pv)))
            dash = "%.1f %.1f" % (_C * p / 100.0, _C)
            cl = cls if pv is not None else "none"
            t = (' title="%s"' % _esc(tip)) if tip else ""
            fg = ""
            if pv is not None and p > 0:
                fg = ('<circle cx="50" cy="50" r="40" class="g-fg %s" stroke-dasharray="%s" transform="rotate(-90 50 50)"></circle>'
                      % (cl, dash))
            return ('<div class="gauge"%s><div class="g-wrap">'
                    '<svg viewBox="0 0 100 100" class="g-svg" aria-hidden="true">'
                    '<circle cx="50" cy="50" r="46" class="g-tick"></circle>'
                    '<circle cx="50" cy="50" r="40" class="g-bg"></circle>'
                    '%s'
                    '</svg><div class="g-val"><span class="g-num"><b>%s</b><small>%s</small></span></div></div>'
                    '<div class="g-name">%s</div><div class="g-sub">%s</div></div>'
                    % (t, fg, _esc(big), _esc(small), _esc(name), _esc(sub)))

        _tip_on = "在线 = 近 2×上报间隔（默认 30 分钟）内有心跳"
        _tip_pct = "在线设备均值 · 满刻度 100% · ≥60% 偏高，≥80% 告警"
        _tip_tmp = "在线设备均值 · 满刻度 60°C · ≥40°C 偏高，≥45°C 告警"
        if scope_total:
            rate = scope_on * 100.0 / scope_total
            rate_cls = "ok" if rate >= 90 else ("warn" if rate >= 60 else "bad")
            g_online = _ring(rate, rate_cls, str(int(round(rate))), "%", "在线率",
                             "在线 %d / %d 台" % (scope_on, scope_total), _tip_on)
        else:
            g_online = _ring(None, "none", "—", "", "在线率", "暂无设备", _tip_on)

        cpu_avg = _avg(on, "cpu")
        mem_avg = _avg(on, "mem")
        temp_avg = _avg(on, "temp")
        g_cpu = _ring(cpu_avg, _cls_pct(cpu_avg), _numtxt(cpu_avg), ("%" if cpu_avg is not None else ""),
                      "平均 CPU", ("在线均值" if cpu_avg is not None else "暂无在线样本"), _tip_pct)
        g_mem = _ring(mem_avg, _cls_pct(mem_avg), _numtxt(mem_avg), ("%" if mem_avg is not None else ""),
                      "平均内存", ("在线均值" if mem_avg is not None else "暂无在线样本"), _tip_pct)
        temp_fill = None if temp_avg is None else max(0.0, min(100.0, temp_avg * 100.0 / 60.0))
        g_temp = _ring(temp_fill, _cls_tmp(temp_avg), _numtxt(temp_avg), ("°C" if temp_avg is not None else ""),
                       "平均温度", ("在线均值" if temp_avg is not None else "暂无在线样本"), _tip_tmp)

        def _acard(label, val, sub, cls, href, tip=""):
            c = "zero" if not val else cls
            tt = label + " · " + sub + ((" · " + tip) if tip else "")
            return ('<a class="ac %s" href="%s" title="%s">'
                    '<span class="ac-top"><i class="ac-dot"></i><span class="ac-k">%s</span><span class="ac-go">查看 →</span></span>'
                    '<b class="ac-v">%d</b><span class="ac-s">%s</span></a>'
                    % (c, _esc(href), _esc(tt), _esc(label), int(val), _esc(sub)))

        def _thr_txt(key, unit, op):
            vs = sorted(set(_lim(r["device_id"])[key] for r in (on or devs)))
            if not vs:
                return "生效阈值"
            if len(vs) == 1:
                return "生效阈值 %s%d%s" % (op, vs[0], unit)
            return "生效阈值 %s" % ("/".join("%s%d%s" % (op, v, unit) for v in vs[:3]) + ("…" if len(vs) > 3 else ""))

        _thr_tip = "阈值按每台设备生效配置：全局默认 → 分组模板 → 单设备覆盖（各设备可不同）"
        alert_cards = "".join([
            _acard("高负载", hot, "在线 · " + _thr_txt("cpu_limit", "%", "≥"), "warn", "#alerts", _thr_tip),
            _acard("过热", hot_t, "在线 · " + _thr_txt("temp_limit", "°C", "≥"), "bad", "#alerts", _thr_tip),
            _acard("低电量", low, "在线 · " + _thr_txt("battery_stop", "%", "<"), "warn", "#alerts", _thr_tip),
            _acard("待认证", pend,
                   ("全库 · 含已吊销 %d 台（需重新注册）" % pend_revoked) if pend_revoked else "全库 · 等待管理员批准",
                   "acc", "/devices"),
        ])

        # ---------- 2. 负载分布：分档直方图 ----------
        def _dist(title, key, edges, labels, clss):
            cnts = [0 for _ in labels]
            na = 0
            for r in devs:
                v = r[key]
                if v is None:
                    na += 1
                    continue
                idx = len(labels) - 1
                for i, e in enumerate(edges):
                    if e is not None and v < e:
                        idx = i
                        break
                cnts[idx] += 1
            n = sum(cnts)
            mx = max(cnts) if (cnts and max(cnts) > 0) else 1
            hs = "已上报 %d 台" % n
            if na:
                hs += " · 无数据 %d 台" % na
            out = ['<div class="dist"><div class="dist-h"><b>%s</b><span>%s</span></div>' % (_esc(title), _esc(hs))]
            if n == 0:
                out.append('<div class="dist-empty">当前范围暂无上报样本</div>')
            else:
                for i in range(len(labels) - 1, -1, -1):
                    w = cnts[i] * 100.0 / mx
                    out.append('<div class="drow"><span class="dl">%s</span>'
                               '<div class="dtr"><i class="%s" style="width:%.1f%%"></i></div>'
                               '<span class="dc%s">%d</span></div>'
                               % (_esc(labels[i]), clss[i], w, "" if cnts[i] else " zero", cnts[i]))
            out.append("</div>")
            return "".join(out)

        _edge_pct = (30, 60, 80, None)
        _lab_pct = ("<30%", "30–60%", "60–80%", "≥80%")
        _cls4 = ("ok", "acc", "warn", "bad")
        _edge_tmp = (35, 40, 45, None)
        _lab_tmp = ("<35°C", "35–40°C", "40–45°C", "≥45°C")
        dist_cpu = _dist("CPU", "cpu", _edge_pct, _lab_pct, _cls4)
        dist_mem = _dist("内存", "mem", _edge_pct, _lab_pct, _cls4)
        _tvals_all = [r["temp"] for r in devs if r["temp"] is not None]
        if _tvals_all and max(_tvals_all) < 40:
            dist_tmp = ('<div class="dist dist-calm"><div class="dist-h"><b>温度</b><span>最高 %d°C</span></div>'
                        '<p class="dist-ok">✓ 当前设备温度均低于 40°C，无偏高或过热设备</p></div>' % int(max(_tvals_all)))
        else:
            dist_tmp = _dist("温度", "temp", _edge_tmp, _lab_tmp, _cls4)

        off_n = scope_total - scope_on
        on_ratio = (scope_on * 100.0 / scope_total) if scope_total else 0.0
        if scope_total:
            dist_online = ('<div class="dist" title="在线 = 近 2×上报间隔（默认 30 分钟）内有心跳">'
                           '<div class="dist-h"><b>在线 / 离线</b><span>在线 %d · 离线 %d</span></div>'
                           '<div class="ostack"><i class="ok" style="width:%.1f%%"></i>'
                           '<i class="off" style="width:%.1f%%"></i></div>'
                           '<div class="oleg"><span><i class="dot ok"></i>在线 <b>%d</b> <em>%.0f%%</em></span>'
                           '<span><i class="dot off"></i>离线 <b>%d</b> <em>%.0f%%</em></span></div></div>'
                           % (scope_on, off_n, on_ratio, 100.0 - on_ratio,
                              scope_on, on_ratio, off_n, 100.0 - on_ratio))
        else:
            dist_online = ('<div class="dist"><div class="dist-h"><b>在线 / 离线</b><span>—</span></div>'
                           '<div class="dist-empty">当前范围暂无设备</div></div>')

        # ---------- B. 近 24 小时集群趋势（device_history · 30 分钟 × 48 桶） ----------
        # 范围 = 当前分组筛选后的 devs；每桶先按设备取均值，再在设备间等权平均，避免上报多的设备拉偏。
        # 缓存只存聚合后的 48 桶序列（每指标 ≤48 个点的小对象），不再缓存原始 24h rows（可能上百 MB）。
        TR_N = 48
        TR_STEP = 1800
        # 窗口按 30 分钟桶对齐（缓存 key 含窗口起点）：同一窗口内命中缓存，跨桶自动失效
        # 48 个对齐桶 = [tr_t0, tr_t0 + 48*TR_STEP)：最后一个桶是当前半桶（只含 ts<=tnow 的样本），
        # 其余 47 个是完整桶。旧写法取 对齐点-48*step，当前半桶的桶号会算成 48 被 MIN(...,47) 夹进
        # 第 47 桶，和上一个完整桶混在一起（off-by-one）。现在桶 0..47 一一对应，桶数与「30 分钟 × 48 桶」一致。
        tr_t0 = (tnow // TR_STEP) * TR_STEP - (TR_N - 1) * TR_STEP
        tr_ids = [r["device_id"] for r in devs]
        tr_series = {}
        tr_n = 0
        if tr_ids:
            _ids_key = hashlib.sha256("\n".join(sorted(tr_ids)).encode("utf-8")).hexdigest()[:24]
            _tkey = (tr_t0, _ids_key)
            _tt = time.time()
            with _TREND_CACHE_LOCK:
                _hit = _TREND_CACHE.get(_tkey)
            if _hit and _tt - _hit[0] < _TREND_CACHE_TTL:
                tr_n, tr_series = _hit[1], _hit[2]
            else:
                # SQL 聚合：每 (设备, 桶) 先 AVG；随后 Python 在设备间等权平均（与原展示口径一致）
                _acc = {}  # mk -> {bi: [设备均值之和, 设备数]}
                _nraw = 0
                for _i0 in range(0, len(tr_ids), 300):
                    _chunk = tr_ids[_i0:_i0 + 300]
                    _ph = ",".join("?" for _ in _chunk)
                    try:
                        _rows = q(
                            "SELECT MIN(MAX(CAST((ts - ?) / 1800 AS INTEGER), 0), 47) AS bi, device_id, "
                            "COUNT(*) AS n, AVG(cpu) AS cpu, AVG(mem) AS mem, AVG(temp) AS temp, "
                            "AVG(battery) AS battery FROM device_history "
                            "WHERE ts>=? AND ts<=? AND device_id IN (%s) "
                            "GROUP BY bi, device_id" % _ph,
                            [tr_t0, tr_t0, tnow] + _chunk)
                    except Exception:
                        _rows = []
                    for h in _rows:
                        try:
                            _nraw += int(h["n"] or 0)
                        except Exception:
                            pass
                        try:
                            _bi = int(h["bi"])
                        except Exception:
                            continue
                        for mk in ("cpu", "mem", "temp", "battery"):
                            hv = h[mk]
                            if hv is None:
                                continue
                            try:
                                fv = float(hv)
                            except Exception:
                                continue
                            if fv != fv or fv in (float("inf"), float("-inf")):
                                continue
                            _bd = _acc.setdefault(mk, {}).setdefault(_bi, [0.0, 0])
                            _bd[0] += fv
                            _bd[1] += 1
                _series = {}
                for mk in ("cpu", "mem", "temp", "battery"):
                    _out = []
                    for _bi in sorted(_acc.get(mk) or {}):
                        _s, _c = _acc[mk][_bi]
                        if _c:
                            _out.append((_bi, _s / float(_c)))
                    _series[mk] = _out
                with _TREND_CACHE_LOCK:
                    _ct = time.time()
                    for k in [k for k, v in _TREND_CACHE.items() if _ct - v[0] >= _TREND_CACHE_TTL]:
                        _TREND_CACHE.pop(k, None)
                    while len(_TREND_CACHE) >= _TREND_CACHE_MAX and _TREND_CACHE:
                        _oldk = min(_TREND_CACHE, key=lambda k: _TREND_CACHE[k][0])
                        _TREND_CACHE.pop(_oldk, None)
                    if len(_TREND_CACHE) < _TREND_CACHE_MAX:
                        _TREND_CACHE[_tkey] = (_tt, _nraw, _series)
                tr_n, tr_series = _nraw, _series

        def _tr_series(mk):
            return tr_series.get(mk) or []

        def _tr_num(v):
            r_ = round(float(v), 1)
            if abs(r_ - round(r_)) < 0.05:
                return str(int(round(r_)))
            return "%.1f" % r_

        def _tr_svg(pts, color_cls, yhi, aria):
            # pts: [(bucket_index, value)]；x 固定铺满 48 桶窗口，缺桶留白；颜色走 CSS 变量
            W, H, PX, PY = 240.0, 62.0, 4.0, 7.0
            n = len(pts)
            if n == 0:
                return ""

            def _x(bi):
                return PX + (float(bi) / float(TR_N - 1)) * (W - 2.0 * PX)

            def _y(v):
                v = max(0.0, min(yhi, float(v)))
                if yhi <= 0:
                    return H / 2.0
                return PY + (1.0 - v / yhi) * (H - 2.0 * PY)

            coords = [(_x(bi), _y(v)) for bi, v in pts]
            out = ['<svg class="tsp %s" viewBox="0 0 240 62" preserveAspectRatio="none" '
                   'role="img" aria-label="%s">' % (color_cls, _esc(aria))]
            out.append('<line class="tsp-axis" x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" '
                       'vector-effect="non-scaling-stroke"/>' % (PX, H - PY, W - PX, H - PY))
            if n >= 2:
                line = " ".join("%.1f,%.1f" % pt for pt in coords)
                area = line + " %.1f,%.1f %.1f,%.1f" % (coords[-1][0], H - PY, coords[0][0], H - PY)
                out.append('<polygon class="tsp-area" points="%s"/>' % area)
                out.append('<polyline class="tsp-line" points="%s" '
                           'vector-effect="non-scaling-stroke"/>' % line)
            lx, ly = coords[-1]
            if n == 1:
                out.append('<circle class="tsp-ring" cx="%.1f" cy="%.1f" r="4.5"/>' % (lx, ly))
            out.append('<circle class="tsp-dot" cx="%.1f" cy="%.1f" r="2.2"/>' % (lx, ly))
            out.append('</svg>')
            return "".join(out)

        def _tr_card(label, en, mk, unit, cls, yhi):
            pts = _tr_series(mk)
            if not pts:
                return ('<div class="tr-card empty"><div class="tr-top"><span class="tr-k">%s</span>'
                        '<span class="tr-e">%s</span></div><div class="tr-v nil">—</div>'
                        '<div class="tr-empty">近 24h 暂无该指标有效样本</div></div>'
                        % (_esc(label), _esc(en)))
            vs = [v for _, v in pts]
            latest = vs[-1]
            avg = sum(vs) / float(len(vs))
            lo, hi = min(vs), max(vs)
            return ('<div class="tr-card"><div class="tr-top"><span class="tr-k">%s</span>'
                    '<span class="tr-e">%s · 30min</span></div>'
                    '<div class="tr-v"><b>%s</b><small>%s</small></div>%s'
                    '<div class="tr-stats">24h 均值 <span class="mono">%s%s</span> · 范围 '
                    '<span class="mono">%s~%s%s</span> · 有效桶 <b>%d</b>/%d</div>'
                    '<div class="tr-empty-note" title="最新值 = 最近一个含样本的 30 分钟桶的集群均值；'
                    '每桶先按设备取均值，再在设备间等权平均">最新桶均值 · 设备等权</div></div>'
                    % (_esc(label), _esc(en), _esc(_tr_num(latest)), _esc(unit),
                       _tr_svg(pts, cls, yhi, "%s 近 24 小时集群均值趋势" % label),
                       _esc(_tr_num(avg)), _esc(unit), _esc(_tr_num(lo)), _esc(_tr_num(hi)), _esc(unit),
                       len(pts), TR_N))

        tr_cards = [
            _tr_card("平均 CPU", "cpu", "cpu", "%", "acc", 100.0),
            _tr_card("平均内存", "mem", "mem", "%", "acc", 100.0),
            _tr_card("平均温度", "temp", "temp", "°C", "warn", 60.0),
            _tr_card("平均电量", "battery", "battery", "%", "ok", 100.0),
        ]
        tr_any = any(_tr_series(m) for m in ("cpu", "mem", "temp", "battery"))
        tr_valid_b = len(set(bi for m in ("cpu", "mem", "temp", "battery") for bi, _v in _tr_series(m)))
        if not devs:
            trend_meta = ('<div class="tr-meta"><span>近 24h · 30 分钟 × %d 桶</span><span class="sep">·</span>'
                          '<span>当前范围暂无设备</span></div>' % TR_N)
            trend_cards = ('<div class="tr-overall"><b>当前范围内暂无设备</b>'
                           '<span>数据积累中：设备按各自「上报间隔」（report_sec，默认 600 秒）上报；趋势图每 30 分钟聚合一个桶，近 24h 曲线会逐步补全。</span></div>')
        elif not tr_any:
            trend_meta = ('<div class="tr-meta"><span>近 24h · 30 分钟 × %d 桶</span><span class="sep">·</span>'
                          '<span>当前范围 <b>%d</b> 台 · 近 24h 样本 <b>%d</b> 条</span>'
                          '<span class="sep">·</span><span class="tr-cal">口径：每桶先按设备取均值，再在设备间等权平均；历史保留 7 天</span></div>'
                          % (TR_N, len(devs), tr_n))
            trend_cards = ('<div class="tr-overall"><b>数据积累中</b>'
                           '<span>数据积累中：设备按各自「上报间隔」（report_sec，默认 600 秒）上报；趋势图每 30 分钟聚合一个桶，近 24h 曲线会逐步补全。</span></div>')
        else:
            trend_meta = ('<div class="tr-meta"><span>近 24h · 30 分钟 × %d 桶</span><span class="sep">·</span>'
                          '<span>当前范围 <b>%d</b> 台 · 样本 <b>%d</b> 条 · 有效桶 <b>%d</b>/%d</span>'
                          '<span class="sep">·</span><span class="tr-cal">口径：每桶先按设备取均值，再在设备间等权平均（避免上报多的设备拉偏）；历史保留 7 天</span></div>'
                          % (TR_N, len(devs), tr_n, tr_valid_b, TR_N))
            trend_cards = "".join(tr_cards)

        # ---------- 3. 分组概览 ----------
        # 分组计数 / 分组设备表一次算好（原先是每个分组 × 每张卡片重复遍历 allrows）
        by_gid = {}
        for r in allrows:
            by_gid.setdefault(int(r["gid"] or 0), []).append(r)
        gcnt = Counter(int(r["gid"] or 0) for r in allrows)

        def _gcard(g):
            grows = by_gid.get(int(g["id"]), [])
            n = len(grows)
            gon = [r for r in grows if _live(r)]
            n_on = len(gon)
            a_cpu = _avg(gon, "cpu")
            a_tmp = _avg(gon, "temp")
            tvs = _vals(gon, "temp")
            m_tmp = max(tvs) if tvs else None
            grate = (n_on * 100.0 / n) if n else 0.0
            r_cls = ("ok" if grate >= 90 else ("warn" if grate >= 60 else "bad")) if n else ""
            gname_ = _esc(g["name"])
            _gtpl_tmap = getattr(self, '_dash_tmap_cache', None)
            if _gtpl_tmap is None:
                _gtpl_tmap = {int(t['id']): str(t['name'] or '') for t in self.template_list()}
                self._dash_tmap_cache = _gtpl_tmap
            _plan_nm = _gtpl_tmap.get(int(g['template_id'] or 0), '')
            _plan_txt = '默认方案：%s' % (_plan_nm if _plan_nm else '全局默认（未绑定方案）')
            return ('<a class="gcard%s" href="%s" title="切换到 %s">'
                    '<div class="gc-h"><b title="%s">%s</b><span class="gc-n">%d 台</span></div>'
                    '<div class="gc-track"><i class="%s" style="width:%.1f%%"></i></div>'
                    '<div class="gc-plan">%s</div>'
                    '<div class="gc-kv"><span>在线</span><b>%d / %d</b><em>%s</em></div>'
                    '<div class="gc-cells">'
                    '<div class="gc-cell"><span>平均 CPU</span><b class="%s">%s</b></div>'
                    '<div class="gc-cell"><span>平均温度</span><b class="%s">%s</b></div>'
                    '<div class="gc-cell"><span>最高温</span><b class="%s">%s</b></div>'
                    '</div></a>'
                    % (" on" if gid == g["id"] else "", _esc(_url(g=g["id"])), gname_,
                       gname_, gname_, n, r_cls, grate, _esc(_plan_txt), n_on, n,
                       ("%d%%" % int(round(grate))) if n else "—",
                       _cls_pct(a_cpu), ("—" if a_cpu is None else "%d%%" % int(round(a_cpu))),
                       _cls_tmp(a_tmp), ("—" if a_tmp is None else "%d°C" % int(round(a_tmp))),
                       _cls_tmp(m_tmp), ("—" if m_tmp is None else "%d°C" % int(round(m_tmp)))))

        group_cards = "".join(_gcard(g) for g in glist)
        if not group_cards:
            group_cards = ('<div class="empty-box"><b>还没有分组</b>'
                           '<span>可在「设备」页手动指定分组，之后这里会按分组展示在线率与均值。</span></div>')
        ungrouped = gcnt.get(0, 0)
        group_note = ('<div class="g-note"><i class="dot off"></i>另有 %d 台已认证设备尚未分组，'
                      '仅在「全部」范围内显示（可在「设备」页指定分组）。</div>'
                      % ungrouped) if ungrouped else ""

# ---------- 4. 需关注告警清单（与 Webhook 共用 _alert_scan 口径） ----------
        _scan = _alert_scan(tnow=tnow, group_id=gid)
        watch = _scan["items"]
        n_acked = _scan["acked_count"]
        watch_total = len(watch)
        _can_approve = "approve" in PERM.get(u["role"], set())
        def _is_stale_w(it):
            if it['online']:
                return False
            ls = int(it.get('last_seen') or 0)
            return (not ls) or (ls <= tnow - 86400)
        recent_watch = [it for it in watch if not _is_stale_w(it)]
        stale_watch = [it for it in watch if _is_stale_w(it)]
        watch_shown = recent_watch[:ALERT_WATCH_ALL_MAX] if watch_all else recent_watch[:10]
        n_sev = sum(1 for it in watch if any(x["severity"] == "bad" for x in it["reasons"]))
        n_live_iss = sum(1 for it in watch if it["online"])
        n_rem = n_live_iss - n_sev
        n_off = sum(1 for it in watch if not it["online"])
        wrows = []
        _ack_csrf = _esc(u["csrf"])
        _ack_back = _esc(_strip_flash(self.path)[:300])
        for it in watch_shown:
            r = it["row"]
            _lr = _lim(_txt(r, "device_id"))
            rs = [(x["label"], x["severity"], x["tip"]) for x in it["reasons"]]
            nm = (r["name"] or "").strip()
            did = _txt(r, "device_id")
            href = "/device?id=" + quote(did, safe="")
            if nm:
                name_html = ('<a class="wt-nm" href="%s" title="%s">%s</a>'
                             % (_esc(href), _esc(did), _esc(nm)))
            else:
                name_html = ('<a class="wt-nm mono" href="%s" title="%s">%s</a>'
                             % (_esc(href), _esc(did), _esc(did)))
            dev_html = ('<span class="wt-dev">%s</span>' % _esc(did)) if nm else ""
            gpill = ('<span class="pill">%s</span>' % _esc(r["gname"])) if r["gname"] else '<span class="pill off">未分组</span>'
            badges = "".join('<span class="pill %s" title="%s">%s</span>' % (c, _esc(tip), _esc(lab))
                             for lab, c, tip in rs)
            if _live(r):
                mets = []
                if r["cpu"] is not None:
                    _v = r["cpu"]
                    mets.append('<span class="wt-mv %s" title="CPU %s%% · 生效上限 %s%%"><em>CPU</em><b>%s%%</b>'
                                '<span class="wt-mk"><i style="width:%d%%"></i></span><small>上限 %s%%</small></span>'
                                % (_cls_cpu_d(_v, _lr["cpu_limit"]), _esc(_v), _esc(_lr["cpu_limit"]),
                                   _esc(_v), max(0, min(100, int(_v))), _esc(_lr["cpu_limit"])))
                if r["temp"] is not None:
                    _v = r["temp"]
                    mets.append('<span class="wt-mv %s" title="温度 %s°C · 生效上限 %s°C"><em>温度</em><b>%s°C</b>'
                                '<span class="wt-mk"><i style="width:%d%%"></i></span><small>上限 %s°C</small></span>'
                                % (_cls_tmp_d(_v, _lr["temp_limit"]), _esc(_v), _esc(_lr["temp_limit"]),
                                   _esc(_v), max(0, min(100, int(_v * 100.0 / 60.0))), _esc(_lr["temp_limit"])))
                if r["battery"] is not None:
                    _v = r["battery"]
                    mets.append('<span class="wt-mv %s" title="电量 %s%% · 低于 %s%% 停推"><em>电量</em><b>%s%%</b>'
                                '<span class="wt-mk"><i style="width:%d%%"></i></span><small>阈值 %s%%</small></span>'
                                % (_cls_bat_d(_v, _lr["battery_stop"]), _esc(_v), _esc(_lr["battery_stop"]),
                                   _esc(_v), max(0, min(100, int(_v))), _esc(_lr["battery_stop"])))
                if not mets:
                    mets.append('<span class="wt-mv none"><em>指标</em><b>—</b></span>')
                met_html = "".join(mets)
            else:
                age_ = _age(r["last_seen"]) if r["last_seen"] else "从未上报"
                met_html = '<span class="wt-mv none"><em>最后上报</em><b>%s</b></span>' % _esc(age_)
            if any(x[1] == "bad" for x in rs):
                s = "s-bad"; _ico = "⚠"
            elif any(x[1] == "warn" for x in rs):
                s = "s-warn"; _ico = "!"
            else:
                s = "s-off"; _ico = "–"
            _kinds = ",".join(x["kind"] for x in it["reasons"])
            ack_form = ('<form class="wt-ackf" method="post" action="/alerts/ack">'
                        '<input type="hidden" name="csrf" value="%s">'
                        '<input type="hidden" name="device_id" value="%s">'
                        '<input type="hidden" name="kinds" value="%s">'
                        '<input type="hidden" name="back" value="%s">'
                        '<button class="mini" type="submit" name="mode" value="ack" '
                        'title="确认已读：30 分钟内不再提示这条告警">确认</button>'
                        '<button class="mini" type="submit" name="mode" value="1h" '
                        'title="静默 1 小时：本设备这些告警 1 小时内不再显示 / 不推送">静默 1h</button>'
                        '<button class="mini" type="submit" name="mode" value="24h" '
                        'title="静默 24 小时：本设备这些告警 24 小时内不再显示 / 不推送">静默 24h</button>'
                        '</form>' % (_ack_csrf, _esc(did), _esc(_kinds), _ack_back))
            _age_t = _age(r["last_seen"]) if (r["last_seen"] and _live(r)) else ""   # 离线的「最后上报」已写在指标行，右侧不再重复
            wrows.append('<div class="wt-card %s">'
                         '<span class="wt-bar" aria-hidden="true"></span>'
                         '<span class="wt-ico" aria-hidden="true">%s</span>'
                         '<div class="wt-main"><div class="wt-line1">%s%s%s%s</div>'
                         '<div class="wt-line2">%s</div></div>'
                         '<div class="wt-side">%s%s</div></div>'
                         % (s, _ico, name_html, dev_html, gpill, badges, met_html,
                            ('<span class="wt-time">%s</span>' % _esc(_age_t)) if _age_t else "",
                            ack_form if _can_approve else ""))

        # ---------- 已确认 / 静默中明细（可展开 + 可提前解除） ----------
        _ack_rows = []
        try:
            _ack_rows = q("SELECT a.device_id, a.kind, a.acked_by, a.until, d.name, d.group_id AS agid "
                          "FROM alert_ack a JOIN devices d ON d.device_id=a.device_id "
                          "WHERE a.until>? AND d.approved=1 ORDER BY a.until ASC", (tnow,))
            if gid:
                _ack_rows = [x for x in _ack_rows if (x["agid"] or 0) == gid]
        except Exception:
            _ack_rows = []
        _ack_items = []
        for a in _ack_rows[:80]:
            _an = (a["name"] or "").strip() or a["device_id"]
            _ack_items.append(
                '<div class="wt-ackrow"><b>%s</b><span>%s</span><span>%s</span><span>至 %s</span>'
                '<form method="post" action="/alerts/ack">'
                '<input type="hidden" name="csrf" value="%s"><input type="hidden" name="device_id" value="%s">'
                '<input type="hidden" name="kinds" value="%s"><input type="hidden" name="mode" value="unack">'
                '<input type="hidden" name="back" value="%s">'
                '<button class="mini" type="submit" title="立刻解除这条告警的确认 / 静默">解除</button></form></div>'
                % (_esc(_an), _esc(ALERT_KIND_NAMES.get(a["kind"], a["kind"])), _esc(str(a["acked_by"] or "")),
                   time.strftime("%m-%d %H:%M", time.localtime(a["until"])),
                   _ack_csrf, _esc(a["device_id"]), _esc(a["kind"]), _ack_back))
        if _ack_items:
            _acked_block = ('<details class="wt-ackd" id="acked-list"><summary>已确认 / 静默中 %d 条'
                            '（到期自动恢复 · 可提前解除）</summary><div class="wt-acklist">%s</div></details>'
                            % (len(_ack_rows), "".join(_ack_items)))
        else:
            _acked_block = ""

        # ---------- 刚做的确认/静默 → 撤销条（?undo=1&undo_did=..&undo_kinds=..） ----------
        undo_bar = ""
        _undo_did = (qp.get("undo_did") or [""])[0].strip()
        _undo_kinds = (qp.get("undo_kinds") or [""])[0].strip()
        if (qp.get("undo") or [""])[0] == "1" and _undo_did and _undo_kinds:
            undo_bar = ('<div class="undo-bar" id="undobar" role="status">'
                        '<span>已应用：%s · %s</span>'
                        '<form method="post" action="/alerts/ack">'
                        '<input type="hidden" name="csrf" value="%s"><input type="hidden" name="device_id" value="%s">'
                        '<input type="hidden" name="kinds" value="%s"><input type="hidden" name="mode" value="unack">'
                        '<input type="hidden" name="back" value="%s">'
                        '<button class="mini primary" type="submit">撤销</button></form>'
                        '<span class="undo-note">撤销可立刻恢复告警；提示几秒后自动消失</span></div>'
                        % (_esc(_undo_did), _esc("、".join(ALERT_KIND_NAMES.get(k, k) for k in _undo_kinds.split(",") if k)),
                           _ack_csrf, _esc(_undo_did), _esc(_undo_kinds), _ack_back))

        # ---------- 近 24h 告警动作统计（确认 / 静默 / 推送） ----------
        _hist_txt = ""
        try:
            _h24 = q("SELECT action, COUNT(*) c FROM audit WHERE ts>=? AND action IN "
                     "('确认告警','静默告警 1 小时','静默告警 24 小时','告警 Webhook') GROUP BY action",
                     (tnow - 86400,))
            _hc = {r["action"]: int(r["c"]) for r in (_h24 or [])}
            if sum(_hc.values()):
                _hist_txt = " · 近24h：确认 %d · 静默 %d · 推送 %d" % (
                    _hc.get("确认告警", 0), _hc.get("静默告警 1 小时", 0) + _hc.get("静默告警 24 小时", 0),
                    _hc.get("告警 Webhook", 0))
        except Exception:
            _hist_txt = ""

        # 近24h新离线 / 实时告警（WATCH_RECENT，同时兼容 WATCH_LIST）
        _ok_ico = ('<span class="wt-ck" aria-hidden="true">'
                   '<svg viewBox="0 0 24 24" width="22" height="22"><circle cx="12" cy="12" r="10" fill="none" stroke="currentColor" stroke-width="1.6"></circle>'
                   '<path d="M7.5 12.4l3.1 3.1 6-6.4" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"></path></svg></span>')
        watch_sum = ""
        if not devs:
            watch_html = ('<div class="empty-box"><b>当前范围内还没有已认证设备</b>'
                          '<span>设备完成认证后会出现在这里，告警与离线情况将自动汇总。</span></div>')
            watch_info = "0 条"
        elif not recent_watch:
            watch_html = ('<div class="wt-ok">%s<div><b>近 24 小时暂无新离线或实时负载告警</b>'
                          '<span>%s</span></div></div>'
                          % (_ok_ico, ('离线超 24 小时的设备见下方胶囊列表。' if stale_watch else
                                        ('另有 %d 条告警已确认 / 静默中，到期后自动恢复。' % n_acked if n_acked else '没有超过设备生效阈值的高负载、过热、低电量或离线设备。'))))
            watch_info = "近24h无未处理告警"
            if _acked_block:
                watch_html += _acked_block
        else:
            watch_html = "".join(wrows)
            if len(recent_watch) > len(watch_shown):
                _more_link = '<a href="%s#alerts">查看其余 %d 条 →</a>' % (
                    html.escape(_url(watch='all')), len(recent_watch) - len(watch_shown))
                if watch_all:
                    watch_html += ('<div class="wt-more" id="watch-all">共 %d 条，已显示前 %d 条（上限 %d）%s</div>'
                                   % (len(recent_watch), len(watch_shown), ALERT_WATCH_ALL_MAX,
                                      ("，其余 %d 条未逐条列出" % (len(recent_watch) - len(watch_shown)) if len(recent_watch) > len(watch_shown) else "。")
                                      + '<a href="%s#alerts">返回前 10 条</a>' % html.escape(_url(watch=''))))
                else:
                    watch_html += ('<div class="wt-more">共 %d 条，仅显示前 10 条 <span class="sep">·</span> %s</div>' % (len(recent_watch), _more_link))
            elif watch_all:
                watch_html += '<div class="wt-more" id="watch-all">已显示全部 %d 条 · <a href="%s#alerts">返回前 10 条</a></div>' % (
                    len(recent_watch), html.escape(_url(watch='')))
            if _acked_block:
                watch_html += _acked_block
            watch_info = "按设备生效阈值判定 · 与告警推送同源"
            watch_info += _hist_txt
        if watch:
            watch_sum = ('<div class="watch-sum">'
                         '<span class="ws"><b>%d</b> 条未处理</span>' % watch_total
                         + '<span class="ws bad%s"><i></i>严重 <b>%d</b></span>' % (" zero" if not n_sev else "", n_sev)
                         + '<span class="ws warn%s"><i></i>提醒 <b>%d</b></span>' % (" zero" if not n_rem else "", n_rem)
                         + '<span class="ws%s"><i></i>离线 <b>%d</b></span>' % (" zero" if not n_off else "", n_off)
                         + (('<span class="ws">已静默 <b>%d</b></span>' % n_acked) if n_acked else "")
                         + '</div>')

        # 离线超 24h：紧凑胶囊列表（静默 1h/24h + 暂停监控）
        _sp_items = []
        for _it in stale_watch[:ALERT_WATCH_ALL_MAX]:
            _sr = _it['row']
            _sdid = _txt(_sr, 'device_id')
            _snm = (_sr['name'] or '').strip()
            _sls = int(_sr['last_seen'] or 0)
            _soff = max(0, tnow - _sls) if _sls else 0
            _sdur = ('离线 %d 天' % (_soff // 86400)) if _soff >= 86400 else (('从未上报') if not _sls else ('离线 %d 小时' % (_soff // 3600)))
            _shref = '/device?id=' + quote(_sdid, safe='')
            _sname = ('<a class="wt-sp-nm" href="%s" title="%s">%s</a>' % (_esc(_shref), _esc(_sdid), _esc(_snm))) if _snm else ('<a class="wt-sp-nm mono" href="%s" title="%s">%s</a>' % (_esc(_shref), _esc(_sdid), _esc(_sdid)))
            _sgp = _esc(_sr['gname']) if _sr['gname'] else '未分组'
            _sage = _esc(_age(_sls)) if _sls else '从未上报'
            _sops = ''
            if _can_approve:
                _mute_f = ('<form class="wt-ackf" method="post" action="/alerts/ack">'
                           '<input type="hidden" name="csrf" value="%s"><input type="hidden" name="device_id" value="%s">'
                           '<input type="hidden" name="kinds" value="offline"><input type="hidden" name="back" value="%s">'
                           '<button class="mini" type="submit" name="mode" value="1h" title="静默 24h 内继续告警：先静默 1 小时">静默 1h</button>'
                           '<button class="mini" type="submit" name="mode" value="24h" title="静默 24 小时">静默 24h</button></form>'
                           % (_ack_csrf, _esc(_sdid), _ack_back))
                _pause_f = ('<form class="wt-ackf mp-f" method="post" action="/alerts/monpause">'
                            '<input type="hidden" name="csrf" value="%s"><input type="hidden" name="device_id" value="%s">'
                            '<input type="hidden" name="mode" value="pause"><input type="hidden" name="back" value="%s">'
                            '<button class="mini mp-btn" type="submit" title="暂停离线告警：不再出现在需关注与推送中，设备恢复上报自动恢复">暂停监控</button></form>'
                            % (_ack_csrf, _esc(_sdid), _ack_back))
                _sops = '<div class="wt-sp-ops">%s%s</div>' % (_mute_f, _pause_f)
            _sp_items.append('<div class="wt-spill" data-did="%s">'
                             '<div class="wt-sp-top">%s<span class="pill off">%s</span></div>'
                             '<div class="wt-sp-sub">%s · 最后上报 %s</div>%s</div>'
                             % (_esc(_sdid), _sname, _esc(_sdur), _sgp, _sage, _sops))
        stale_html = ('<div class="wt-stale-list">%s</div>' % ''.join(_sp_items)) if _sp_items else \
            '<div class="wt-sp-empty dim">当前没有离线超过 24 小时的设备</div>'

        # 已暂停监控设备提示条（可一键全部恢复 / 展开单台恢复）
        _paused_rows = []
        try:
            for _pr in q('SELECT d.device_id, d.name, d.approved, d.last_seen, d.online_win, d.group_id FROM devices d '
                         'WHERE d.approved=1 AND COALESCE(d.mon_paused,0)=1 ORDER BY d.device_id'):
                if gid and int(_pr['group_id'] or 0) != gid:
                    continue
                if not _live(_pr):
                    _paused_rows.append(_pr)
        except Exception:
            _paused_rows = []
        mon_paused_bar = ""
        if _paused_rows:
            _mp_detail = ''
            if _can_approve:
                _mp_rows_html = []
                for _pr in _paused_rows[:80]:
                    _pnm = (_pr['name'] or '').strip() or _pr['device_id']
                    _mp_rows_html.append(
                        '<div class="mp-row"><span class="mp-nm">%s</span><span class="dim">%s</span>'
                        '<form class="wt-ackf" method="post" action="/alerts/monpause">'
                        '<input type="hidden" name="csrf" value="%s"><input type="hidden" name="device_id" value="%s">'
                        '<input type="hidden" name="mode" value="resume"><input type="hidden" name="back" value="%s">'
                        '<button class="mini" type="submit">恢复</button></form></div>'
                        % (_esc(_pnm), _esc(_pr['device_id']), _ack_csrf, _esc(_pr['device_id']), _ack_back))
                _mp_detail = ('<details class="mp-list"><summary>查看暂停明细 / 单台恢复（%d）</summary>%s</details>'
                              % (len(_paused_rows), ''.join(_mp_rows_html)))
            _mp_resume_all = ''
            if _can_approve:
                _mp_resume_all = ('<form class="wt-ackf mp-all-f" method="post" action="/alerts/monpause">'
                                  '<input type="hidden" name="csrf" value="%s"><input type="hidden" name="mode" value="resume_all">'
                                  '<input type="hidden" name="gid" value="%d"><input type="hidden" name="back" value="%s">'
                                  '<button class="mini" type="submit">全部恢复监控</button></form>'
                                  % (_ack_csrf, gid, _ack_back))
            mon_paused_bar = ('<div class="mon-paused-bar" role="status">'
                              '<span class="mp-tip">已暂停监控 <b>%d</b> 台（设备恢复上报会自动恢复告警监控）</span>%s%s</div>'
                              % (len(_paused_rows), _mp_resume_all, _mp_detail))

        if not devs:
            state_badge = '<span class="pg-state none"><i></i>等待设备上报</span>'
        elif not watch:
            state_badge = '<span class="pg-state ok"><i></i>运行平稳</span>'
        elif n_sev:
            state_badge = '<span class="pg-state bad"><i></i>%d 台告警中</span>' % n_sev
        elif n_live_iss:
            state_badge = '<span class="pg-state warn"><i></i>%d 台需关注</span>' % n_live_iss
        else:
            state_badge = '<span class="pg-state warn"><i></i>%d 台离线</span>' % n_off

        # 分组 tabs
        chips = ['<a class="tab%s" href="%s"><span>全部</span><b>%d</b></a>'
                 % (" on" if not gid else "", html.escape(_url(g=0)), len(allrows))]
        for g in glist:
            n = gcnt.get(int(g["id"]), 0)
            chips.append('<a class="tab%s" href="%s" title="切换到 %s"><span>%s</span><b>%d</b></a>' % (
                " on" if gid == g["id"] else "", html.escape(_url(g=g["id"])),
                html.escape(g["name"]), html.escape(g["name"]), n))
        chips.append('<a class="tab%s" href="/devices"><span>待认证</span><b>%d</b></a>'
                     % (" pend-hot" if pend else "", pend))

        gsel = None
        for g in glist:
            if g["id"] == gid:
                gsel = g
        scope_name = html.escape(gsel["name"]) if gsel else "全部分组"
        _ok = (qp.get("ok") or [""])[0] == "1"
        _finfo = (qp.get("info") or [""])[0].strip()[:200]
        _ferr = (qp.get("err") or [""])[0].strip()[:200]
        banner = ""
        if _ok:
            banner += '<span class="chip ok" role="status">✓ 密码已修改</span>'
        if _ferr:
            banner += '<span class="chip bad" role="alert">⚠ %s</span>' % html.escape(_ferr)
        elif _finfo:
            banner += '<span class="chip ok" role="status">✓ %s</span>' % html.escape(_finfo)
        if not allrows:
            banner += '<span class="chip warn">预览模式 · 等待设备上报</span>'

        _auto_links = []
        for _av, _al in ((0, "关"), (30, "30s"), (60, "60s"), (120, "2m")):
            if _av == auto:
                _auto_links.append('<span class="on">%s</span>' % _al)
            else:
                _auto_links.append('<a href="%s">%s</a>' % (html.escape(_url(auto=_av)), _al))
        auto_html = '<span class="auto-links">自动刷新：%s</span>' % " · ".join(_auto_links)
        auto_meta = ""  # 自动刷新改为 app.js 的 fetch 局部刷新（?frag=1）；不再用 meta refresh 整页重载
        caliber_title = ("环形仪表与分布图按当前分组内全部已认证设备统计；"
                         "平均值只统计近 2×上报间隔（默认 30 分钟）内有心跳（在线）且该指标有上报的设备。分布分档：CPU / 内存 60% 起偏高、80% 起很高；"
                         "温度 40°C 起偏高、45°C 起很高（直方图仅示意分布，不是告警阈值）。"
                         "告警（高负载 / 过热 / 低电量）与「需关注」按每台设备生效阈值 cpu_limit / temp_limit / battery_stop 判定，"
                         "优先级：全局默认 → 分组模板 → 单设备覆盖。在线 = 近 2×上报间隔（默认 30 分钟）内有心跳。")

        _dperms = PERM.get(u["role"], set())

        # ---------- 告警 Webhook 设置（看板小表单；仅 token 权限 = 管理员可改；空 = 关闭） ----------
        wh_url = (self.setting("alert_webhook") or "").strip()
        wh_ok = bool(_webhook_url_valid(wh_url))
        _wh_en = (self.setting("alert_webhook_enabled") or "0").strip() == "1"
        if "token" not in _dperms:
            wh_url = ""
        if wh_url and not wh_ok:
            wh_state = '<span class="qi warn"><i></i>已保存的 Webhook 目标当前不可用；后台不会发送</span>'
        elif wh_ok and _wh_en:
            wh_state = ('<span class="qi"><i></i>告警 Webhook 已启用%s</span>'
                        % ("（钉钉加签）" if (self.setting("alert_webhook_secret") or "").strip() else ""))
        elif wh_ok:
            wh_state = '<span class="qi off"><i></i>告警 Webhook 已配置，但「启用告警推送」未勾选（默认关闭，不发送）</span>'
        else:
            wh_state = '<span class="qi off"><i></i>未配置告警 Webhook：告警只在本页「需关注」显示，不会推送</span>'
        if "token" in _dperms:
            _wh_sec = (self.setting("alert_webhook_secret") or "").strip()
            _sec_ph = ("已设置加签密钥（留空保持不变）" if _wh_sec else "钉钉机器人加签 SEC…（可选）")
            wh_form = (
                '<form class="wt-whf" method="post" action="/alerts/webhook">'
                '<input type="hidden" name="csrf" value="%s">'
                '<label for="aw-url">告警 Webhook</label>'
                '<input id="aw-url" type="text" name="url" value="%s" maxlength="500" '
                'placeholder="https://example.com/hook（留空=关闭）" spellcheck="false" autocomplete="off">'
                '<label for="aw-sec">加签密钥</label>'
                '<input id="aw-sec" type="password" name="secret" value="" maxlength="200" '
                'placeholder="%s" spellcheck="false" autocomplete="off">'
                '%s'
                '<label class="wh-en" title="默认关闭；勾选并保存后才会按「需关注」推送（一轮合并成一条）">'
                '<input type="checkbox" name="enabled" value="1"%s> 启用告警推送</label>'
                '<button class="mini primary" type="submit">保存</button>'
                '<button class="mini" type="submit" formaction="/alerts/webhook/test" '
                'title="用上面的地址（未保存也行）立即发送一条测试消息">发送测试</button>'
                '</form>'
                % (html.escape(u["csrf"]), html.escape(wh_url, quote=True), html.escape(_sec_ph),
                   ('<label class="wh-clr"><input type="checkbox" name="clearsecret" value="1"> 清除加签</label>'
                    if _wh_sec else ""), (" checked" if _wh_en else ""))
            )
            wh_hint = ('<span class="wt-whh">告警推送<b>默认关闭</b>：勾选「启用告警推送」并保存后才发送。后台每 60 秒按「需关注」'
                       '同口径扫描，一轮的新告警<b>合并成一条消息</b>只发一次；同一设备+类型 30 分钟冷却；已确认 / 静默的告警不推送。'
                       '企业微信 / 钉钉群机器人地址自动改用 text 消息格式；其他地址发 digest JSON（type=fleet_alert_digest / count / alerts / text / time）。</span>')
        else:
            wh_form = ""
            wh_hint = '<span class="wt-whh">仅管理员（token 权限）可修改。</span>'
        if "token" in _dperms and wh_url and not wh_ok:
            wh_form = wh_form.replace(' value="' + html.escape(wh_url, quote=True) + '"',
                                      ' value="" placeholder="重新填写公网 http(s) 地址（原地址已隐藏）"', 1)
        if wh_form:
            alert_webhook_box = ('<div class="wt-wh">%s<details class="wt-whd"><summary>设置告警推送</summary>%s%s</details></div>'
                                 % (wh_state, wh_form, wh_hint))
        else:
            alert_webhook_box = '<div class="wt-wh">%s%s</div>' % (wh_state, wh_hint)

        body = tpl("dashboard.html", {
            "USERMENU": self.umenu(u), "NAV": self.nav_html(u["role"], "/"), "BANNER": banner,
            "AUTO_META": auto_meta, "AUTO_HTML": auto_html,
            "C_TOTAL": str(scope_total), "C_ON": str(scope_on), "C_HOT": str(hot), "C_TEMP": str(hot_t),
            "C_LOW": str(low), "C_PEND": str(pend),
            "C_PEND_LABEL": ("（全库 · 含已吊销 %d）" % pend_revoked) if pend_revoked else "（全库）",
            "C_PEND_TITLE": ("全库待认证设备数，不受当前分组范围影响"
                             + ("；其中已吊销 %d 台，需设备重新注册后再批准" % pend_revoked if pend_revoked else "")),
            "SCOPE_NAME": scope_name,
            "STATE_BADGE": state_badge, "CALIBER_TITLE": html.escape(caliber_title),
            "G_ONLINE": g_online, "G_CPU": g_cpu, "G_MEM": g_mem, "G_TEMP": g_temp,
            "ALERT_CARDS": alert_cards,
            "TREND_META": trend_meta, "TREND_CARDS": trend_cards,
            "DIST_CPU": dist_cpu, "DIST_MEM": dist_mem, "DIST_TEMP": dist_tmp, "DIST_ONLINE": dist_online,
            "GROUP_CARDS": group_cards, "GROUP_NOTE": group_note,
            "WATCH_TITLE": ("全部告警（仅已认证设备）" if watch_all else "需关注（仅已认证设备）"),
            "WATCH_INFO": watch_info, "WATCH_SUM": watch_sum, "WATCH_LIST": watch_html,
            "WATCH_RECENT": watch_html, "WATCH_RECENT_COUNT": str(len(recent_watch)),
            "WATCH_STALE": stale_html, "WATCH_STALE_COUNT": str(len(stale_watch)),
            "MON_PAUSED_COUNT": str(len(_paused_rows)), "MON_PAUSED_BAR": mon_paused_bar,
            "UNDO_BAR": undo_bar,
            "ALERT_WEBHOOK_BOX": alert_webhook_box,
            "G_CHIPS": "".join(chips),
        })
        if (qp.get("frag") or [""])[0] == "1":
            # 看板局部刷新（自动刷新 / 分组切换 / 告警确认后）：只回 <main class="dash"> 这一段
            _fi = body.find('<main class="dash"')
            _fj = body.rfind("</main>")
            if _fi >= 0 and _fj > _fi:
                return self.send_json(200, {"main": body[_fi:_fj + 7]})
        return self._send(200, body)

    def page_devices(self):
        u = self.require("view")
        if not u:
            return
        qs = parse_qs(urlparse(self.path).query)
        kw = (qs.get("q") or [""])[0].strip()[:64]
        try:
            fgroup = int((qs.get("fgroup") or ["0"])[0] or 0)
        except Exception:
            fgroup = 0
        if fgroup < -1:
            fgroup = 0
        # 分组列表提前取一次：fgroup 不在分组里（如 ?fgroup=999）时归 0，避免 chips / CSV 留非法值
        glist = self.group_list()
        _gids = {int(g["id"]) for g in glist}
        if fgroup > 0 and fgroup not in _gids:
            fgroup = 0
        # 当前生效方案映射：单设备非空覆盖 → 分组模板 → 全局默认（行展示与 ftpl 筛选共用）
        _tlist_all = self.template_list()
        _tpl_names = {int(t['id']): str(t['name'] or '') for t in _tlist_all}
        _tpl_clean = {}
        for _t in _tlist_all:
            try:
                _tj = json.loads(_t['json'] or '{}')
            except Exception:
                _tj = {}
            _tpl_clean[int(_t['id'])] = _cfg_json_clean(_tj if isinstance(_tj, dict) else {})
        _gtpl_map = {int(g['id']): int(g['template_id'] or 0) for g in glist}
        _ov_map = {}
        try:
            for _orow in q("SELECT device_id, json FROM device_cfg WHERE json IS NOT NULL AND json<>''"):
                try:
                    _oj = json.loads(_orow['json'] or '{}')
                except Exception:
                    _oj = {}
                if isinstance(_oj, dict) and _cfg_norm_dict(_oj):
                    _ov_map[_orow['device_id']] = _cfg_json_clean(_oj)
        except Exception:
            _ov_map = {}

        def _plan_of(did, group_id):
            gtid = _gtpl_map.get(int(group_id or 0), 0)
            gj = _ov_map.get(did)
            if gj is not None:
                _mtid = 0
                for _tid2, _cj in _tpl_clean.items():
                    if _cj == gj:
                        _mtid = _tid2
                        break
                return ((_tpl_names.get(_mtid) or '自定义配置') if _mtid else '自定义配置', '单设备覆盖', _mtid, True)
            if gtid and gtid in _tpl_names:
                return (_tpl_names[gtid], '分组默认', gtid, False)
            return ('全局默认', '全局默认', 0, False)

        ftpl = (qs.get('ftpl') or [''])[0].strip()[:32]
        if not (ftpl in ('', 'custom', 'global') or (ftpl.isdigit() and int(ftpl) > 0 and int(ftpl) in _tpl_names)):
            ftpl = ''
        _ftpl_dids = None
        if ftpl:
            _ftpl_dids = []
            for _dr in q('SELECT device_id, group_id FROM devices WHERE approved=1'):
                _bid, _src, _mtid, _isov = _plan_of(_dr['device_id'], _dr['group_id'])
                if ftpl == 'custom' and _isov:
                    _ftpl_dids.append(_dr['device_id'])
                elif ftpl == 'global' and (not _isov) and _mtid == 0:
                    _ftpl_dids.append(_dr['device_id'])
                elif ftpl.isdigit() and (not _isov) and _mtid == int(ftpl):
                    _ftpl_dids.append(_dr['device_id'])
        st = (qs.get("st") or [""])[0]
        if st not in ("online", "offline"):
            st = ""
        SORT_KEYS = ("group", "pos", "device", "name", "note", "model", "cpu", "mem", "disk",
                     "temp", "battery", "state", "last_seen")
        sort = (qs.get("sort") or ["group"])[0].strip().lower()
        if sort not in SORT_KEYS:
            sort = "group"
        dr = (qs.get("dir") or [""])[0].strip().lower()
        if dr not in ("asc", "desc"):
            dr = "desc" if sort == "last_seen" else "asc"
        fver = (qs.get("fver") or [""])[0].strip().lower()
        if fver not in ("old", "latest"):
            fver = ""
        latest_apk = latest_apk_ver()
        if not latest_apk:
            fver = ""
        # 配置待生效筛选：cfg_changed_at>0 且设备最后一次上报早于该时间（尚未拿到新配置）
        fcfg = (qs.get("fcfg") or [""])[0].strip().lower()
        if fcfg != "pending":
            fcfg = ""
        try:
            auto = int((qs.get("auto") or ["0"])[0] or 0)
        except Exception:
            auto = 0
        if auto not in (30, 60, 120):
            auto = 0
        alert = (qs.get("alert") or [""])[0].strip().lower()
        if alert not in ("hot", "temp", "low", "offline", "any"):
            alert = ""
        D = "DESC" if dr == "desc" else "ASC"
        per = 50
        cut = now()
        csrf = u["csrf"]
        _perms = PERM.get(u["role"], set())
        _can_approve = "approve" in _perms
        _can_token = "token" in _perms
        _can_dispatch = "dispatch" in _perms
        _ro = "" if _can_approve else " disabled"
        backv = html.escape(_strip_flash(self.path[:300]))

        # 导出 CSV：保留当前筛选 / 排序（参数与 page_devices 的 q/fgroup/st/sort/dir 完全一致）
        csv_pairs = [("q", kw), ("fgroup", str(fgroup) if fgroup else ""), ("st", st), ("fver", fver),
                     ("fcfg", fcfg), ("alert", alert), ("ftpl", ftpl),
                     ("sort", sort), ("dir", dr)]
        csv_url = "/devices.csv" + ("?" + urlencode([(k, v) for k, v in csv_pairs if v])
                                    if any(v for _, v in csv_pairs) else "")

        def durl(page_no=1, **over):
            kv = {"q": kw, "fgroup": (str(fgroup) if fgroup else ""), "st": st, "fver": fver,
                  "fcfg": fcfg, "alert": alert, "ftpl": ftpl,
                  "sort": sort, "dir": dr, "auto": (str(auto) if auto else "")}
            kv.update(over)
            kvs = [(k, v) for k, v in kv.items() if v != ""]
            if page_no and page_no > 1:
                kvs.append(("page", str(page_no)))
            return "/devices" + ("?" + urlencode(kvs) if kvs else "")

        def ago(ts):
            if not ts:
                return "—", ""
            d = now() - ts
            if d < 0:
                d = 0
            if d < 60:
                s = "刚刚" if d < 10 else "%d 秒前" % d
            elif d < 3600:
                s = "%d 分钟前" % (d // 60)
            elif d < 86400:
                s = "%d 小时前" % (d // 3600)
            else:
                s = "%d 天前" % (d // 86400)
            return html.escape(s), html.escape(time.strftime("%Y-%m-%d %H:%M", time.localtime(ts)))

        ICO_EMPTY = ('<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" '
                     'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false">'
                     '<path d="M3 13l2.5-7.5A2 2 0 0 1 7.4 4h9.2a2 2 0 0 1 1.9 1.5L21 13v6a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1z"/>'
                     '<path d="M3 13h5l1.5 2.5h5L16 13h5"/></svg>')
        ICO_REV = ('<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" '
                   'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false">'
                   '<path d="M12 3.5L22 20H2z"/><path d="M12 9.5v4.5"/>'
                   '<circle cx="12" cy="17" r=".7" fill="currentColor" stroke="none"/></svg>')

        # ---- 已认证设备：筛选（关键词 / 分组 / 在线状态），参数含义与下发页一致 ----
        # 筛选 SQL 唯一口径在 _devices_where（批量「全选筛选结果」与确认页展开共用同一段）
        bw, base_a = self._devices_where(kw, fgroup, "", fver, "", include_state=False)
        base_w = [bw]
        sc = q("SELECT COUNT(*) c, COALESCE(SUM(CASE WHEN d.last_seen IS NOT NULL AND d.last_seen > ? - COALESCE(CASE WHEN d.online_win>0 THEN d.online_win END,1800) THEN 1 ELSE 0 END),0) on_c, "
               "COALESCE(SUM(CASE WHEN " + cfg_pending_sql("d") + " THEN 1 ELSE 0 END),0) pending_c "
               "FROM devices d WHERE " + bw, tuple([cut] + base_a), one=True)
        cnt_all = sc["c"] if sc else 0
        cnt_on = sc["on_c"] if sc else 0
        cnt_off = cnt_all - cnt_on
        # 「配置待生效」N 与 q/fgroup/fver 同范围（忽略 st）；共用当前范围内 SQL 条件
        cnt_cfg_pending = sc["pending_c"] if sc else 0
        # 告警筛选（alert=hot|temp|low|offline|any）统一由 _devices_where → _alert_filter_ids → _alert_scan 唯一来源：
        # hot/temp/low 只保留在线对应 kind 且未确认（ack/mute 期内 _alert_scan 不返回）；offline 只保留离线未确认；any 全部未确认项。
        wsql, a = self._devices_where(kw, fgroup, st, fver, fcfg, alert=alert, tnow=cut)
        a = list(a)
        if _ftpl_dids is not None:
            if _ftpl_dids:
                wsql += " AND d.device_id IN (%s)" % ",".join("?" * len(_ftpl_dids))
                a = a + list(_ftpl_dids)
            else:
                wsql += " AND 1=0"
        total = q("SELECT COUNT(*) c FROM devices d WHERE " + wsql, tuple(a), one=True)["c"]
        pages = max(1, (total + per - 1) // per)
        try:
            page = int((qs.get("page") or ["1"])[0] or 1)
        except Exception:
            page = 1
        if page < 1:
            page = 1
        if page > pages:
            page = pages

        # ---- 排序（白名单 → ORDER BY 片段；绝不用用户输入拼接） ----
        if sort == "group":
            # 未分组（g.id IS NULL）固定排最后，与看板一致（无论 asc/desc）
            order = "(g.id IS NULL) ASC, g.sort %s, g.id %s, d.name %s, d.device_id %s" % (D, D, D, D)
        elif sort == "device":
            order = "d.device_id %s" % D
        elif sort == "name":
            order = ("(CASE WHEN TRIM(COALESCE(d.name,''))='' THEN d.device_id ELSE d.name END) %s, d.device_id %s"
                     % (D, D))
        elif sort == "pos":
            order = "(COALESCE(d.pos,0)=0) ASC, d.pos %s, d.device_id %s" % (D, D)
        elif sort == "note":
            order = "COALESCE(d.note,'') %s, d.device_id %s" % (D, D)
        elif sort == "model":
            order = "COALESCE(d.model,'') %s, d.device_id %s" % (D, D)
        elif sort == "state":
            order = ("(CASE WHEN d.last_seen IS NOT NULL AND d.last_seen>%d - COALESCE(CASE WHEN d.online_win>0 THEN d.online_win END,1800) THEN 0 ELSE 1 END) %s, "
                     "d.last_seen %s, d.device_id %s" % (cut, D, D, D))
        elif sort == "last_seen":
            order = "(d.last_seen IS NULL) ASC, d.last_seen %s, d.device_id %s" % (D, D)
        else:
            col = {"cpu": "d.cpu", "mem": "d.mem", "disk": "d.disk", "temp": "d.temp",
                   "battery": "d.battery"}[sort]
            order = "(%s IS NULL) ASC, %s %s, d.device_id %s" % (col, col, D, D)
        rows = q("SELECT d.*, g.name gname FROM devices d LEFT JOIN groups g ON g.id=d.group_id "
                 "WHERE " + wsql + " ORDER BY " + order + " LIMIT ? OFFSET ?",
                 tuple(a) + (per, (page - 1) * per))
        _lims = self.eff_limits([r["device_id"] for r in rows])

        # ---- 分组下拉（复用前面已取的 glist，避免逐行查库） ----
        def gopts_for(sel):
            sel = int(sel or 0)
            out = ['<option value="0"%s>（未分组）</option>' % (" selected" if not sel else "")]
            for g in glist:
                out.append('<option value="%d"%s>%s</option>'
                           % (g["id"], " selected" if sel == g["id"] else "", html.escape(g["name"])))
            return "".join(out)

        # ---- 待认证（不参与已认证的筛选/分页，全部列出） ----
        pend = []
        # 上限 200：避免待认证积压（尤其已吊销不清理）时一次渲染过多；多出部分给出提示
        prows = q("SELECT d.* FROM devices d WHERE d.approved=0 "
                  "ORDER BY COALESCE(d.last_seen, d.created_at, 0) DESC, d.device_id LIMIT 201")
        _pend_more = len(prows) > 200
        if _pend_more:
            prows = prows[:200]
        for i, r in enumerate(prows):
            did = html.escape(r["device_id"])
            pfid = "pf%d" % i
            # 已吊销 = state='revoked' 或令牌已被清空：这类设备不能再批准，需设备重新注册后再批准
            revoked = (r["state"] or "") == "revoked" or r["token_hash"] is None
            age_s, age_t = ago(r["last_seen"])
            _pend_state = ('最后上报 %s · 非在线' % age_s) if r["last_seen"] else "未曾上报"
            nm_v = html.escape((r["name"] or "").strip())
            nt_v = html.escape((r["note"] or "").strip())
            mm_v = html.escape(str(r["model"] or "")) or "—"
            os_v = html.escape(str(r["android"] or "")) or "—"
            ip_v = html.escape(str(r["last_ip"] or "")) or "—"
            if _can_approve:
                if revoked:
                    _appr = ('<span class="dim" title="已吊销的设备不能直接批准，请让设备重新注册后再批准">'
                             '已吊销 · 需重新注册</span>')
                else:
                    _appr = (
                        '<form id="' + pfid + '" method="post" action="/devices/approve">'
                        '<input type="hidden" name="csrf" value="' + csrf + '">'
                        '<input type="hidden" name="device_id" value="' + did + '">'
                        '<input type="hidden" name="back" value="' + backv + '">'
                        '<input type="hidden" name="old_name" value="' + nm_v + '">'
                        '<input type="hidden" name="old_note" value="' + nt_v + '">'
                '<button class="mini primary" title="批准该设备，并保存上方 ADB 序列号 / 分组 / 备注">批准</button></form>'
                    )
                p_ops = (
                    _appr +
                    '<form method="post" action="/devices/reject">'
                    '<input type="hidden" name="csrf" value="' + csrf + '">'
                    '<input type="hidden" name="device_id" value="' + did + '">'
                    '<input type="hidden" name="back" value="' + backv + '">'
                    '<button class="mini bad" title="拒绝并从设备列表删除；设备重新注册后会再次出现在待认证">拒绝 / 删除</button></form>'
                )
            else:
                p_ops = '<span class="dim">只读角色</span>'
            # 已吊销行的 pfN 表单不会渲染：输入必须 disabled，避免“能编辑却提交不到”
            _ro_r = "" if (_can_approve and not revoked) else " disabled"
            # 待认证也可被「批量删除」勾选（仅 token 权限）：用 form="bulkf" 挂到已认证区的批量表单
            if _can_token:
                _pck = ('<input type="checkbox" name="ids" value="' + did
                        + '" form="bulkf" aria-label="选择待认证设备 ' + did + '">')
            else:
                _pck = '<span class="dim">—</span>'
            pend.append(
                '<tr' + (' class="isrev"' if revoked else '') + '>'
                '<td class="ck">' + _pck + '</td>'
                '<td class="c-dev"><div class="pid">' + did + '</div>'
                + ('<span class="revpill">' + ICO_REV + '已吊销 · 需重新注册</span>' if revoked else '')
                + '</td>'
                '<td><input form="' + pfid + '" type="text" name="name" value="' + nm_v
                + '" placeholder="ADB 序列号" maxlength="32" class="in" aria-label="ADB 序列号（' + did + '）"' + _ro_r + '></td>'
                '<td><select form="' + pfid + '" name="group_id" class="in" aria-label="分组（' + did + '）"' + _ro_r + '>'
                + gopts_for(r["group_id"] or 0) + '</select></td>'
                '<td><input form="' + pfid + '" type="text" name="note" value="' + nt_v
                + '" placeholder="备注" maxlength="120" class="in" aria-label="备注（' + did + '）"' + _ro_r + '></td>'
                '<td class="c-env"><div class="mm" title="' + mm_v + '">' + mm_v + '</div>'
                '<div class="sub" title="' + os_v + '">' + os_v + '</div></td>'
                '<td class="mono ipc">' + ip_v + '</td>'
                '<td class="num" title="' + age_t + '">' + _pend_state + '</td>'
                '<td class="ops"><div class="opsrow">'
                + p_ops + '</div></td></tr>'
            )
        if not pend:
            pend.append('<tr><td colspan="9" class="emptycell"><div class="empty">' + ICO_EMPTY
                        + '<div><b>没有待认证设备</b><span>新设备装好 APK 注册后会出现在这里；已吊销设备需先让设备重新注册，之后再批准。</span></div>'
                        + '</div></td></tr>')
        elif _pend_more:
            pend.append('<tr><td colspan="9" class="emptycell"><div class="dim">待认证设备超过 200 台，'
                        '仅显示最近 200 台；请先拒绝 / 清理已吊销或不再使用的设备。</div></td></tr>')

        # ---- 已认证：行内编辑（name / group_id / note 用 HTML5 form 属性挂到操作列的保存表单上，无 JS） ----
        act = []
        for i, r in enumerate(rows):
            did = html.escape(r["device_id"])
            nm = (r["name"] or "").strip()
            nt = (r["note"] or "").strip()
            fid = "dg%d" % i
            live = _device_online(r["approved"], r["last_seen"], r["online_win"])
            _lr = _lims.get(r["device_id"]) or {"temp_limit": 45, "battery_stop": 20}
            age_s, age_t = ago(r["last_seen"])
            mm_v = html.escape(str(r["model"] or ""))
            mm_h = mm_v if mm_v else '<span class="dim2">—</span>'
            av = str(r["app_ver"] or "").strip()
            apk_h = ("APK " + html.escape(av)) if av else "APK 未知"
            apk_t = apk_h
            if r["app_ver_code"]:
                apk_t += " (%d)" % r["app_ver_code"]
            if r["reconnect"] is not None:
                _rt = "重连" + ("开" if r["reconnect"] else "关")
                apk_h += " · " + _rt
                apk_t += " · " + _rt
            if r["adaptive"] is not None:
                apk_t += " · 运行自适应" + ("开" if r["adaptive"] else "关")
            tv = r["temp"]
            if tv is None:
                t_h = '<span class="dim">—</span>'
            else:
                # 与看板同一套生效阈值（全局默认 → 分组模板 → 单设备覆盖）
                tc = ("v bad" if tv >= _lr["temp_limit"]
                      else ("v warn" if tv >= _lr["temp_limit"] - 5 else "v"))
                t_h = '<span class="%s">%s°C</span>' % (tc, tv)
            bv = r["battery"]
            if bv is None:
                b_h = '<span class="dim">—</span>'
            else:
                bc = "v warn" if bv < _lr["battery_stop"] else "v"
                b_h = '<span class="%s">%s%%</span>' % (bc, bv)
            st_h = ('<span class="st on"><i class="dot"></i>在线</span>' if live
                    else '<span class="st off"><i class="dot"></i>离线</span>')
            if _can_approve or _can_token:
                ck_h = ('<input type="checkbox" name="ids" value="' + did
                        + '" form="bulkf" aria-label="选择设备 ' + did + '">')
            else:
                ck_h = '<span class="dim">—</span>'
            if _can_approve:
                a_ops = (
                    '<form id="' + fid + '" method="post" action="/devices/group">'
                    '<input type="hidden" name="csrf" value="' + csrf + '">'
                    '<input type="hidden" name="device_id" value="' + did + '">'
                    '<input type="hidden" name="back" value="' + backv + '">'
                    '<input type="hidden" name="old_name" value="' + html.escape(nm) + '">'
                    '<input type="hidden" name="old_note" value="' + html.escape(nt) + '">'
                    '<input type="hidden" name="old_pos" value="' + str(int(r["pos"] or 0)) + '">'
                '<button class="mini" title="保存 ADB 序列号 / 分组 / 位置 / 备注">保存</button></form>'
                )
            else:
                a_ops = ""
            if _can_token:
                a_ops += (
                    '<form method="post" action="/devices/revoke">'
                    '<input type="hidden" name="csrf" value="' + csrf + '">'
                    '<input type="hidden" name="device_id" value="' + did + '">'
                    '<input type="hidden" name="back" value="' + backv + '">'
                    '<button class="mini bad" title="清空令牌并退回待认证">吊销</button></form>'
                    '<form method="post" action="/devices/delete">'
                    '<input type="hidden" name="csrf" value="' + csrf + '">'
                    '<input type="hidden" name="device_id" value="' + did + '">'
                    '<input type="hidden" name="back" value="' + backv + '">'
                    '<button class="mini bad" title="永久删除设备记录、单设备配置与历史数据（不可恢复）">删除</button></form>'
                )
            if not a_ops:
                a_ops = '<span class="dim">只读角色</span>'
            _btxt, _bsrc, _mtid, _isov = _plan_of(r['device_id'], r['group_id'])
            _cfg_cls = 'tpl-badge own' if _isov else 'tpl-badge'
            _raw_did = str(r['device_id'] or '')
            _short_id = (_raw_did[:10] + '…') if len(_raw_did) > 10 else _raw_did
            _sub_txt = ((nm + ' · ') if nm else '') + _short_id
            _nt_cls = 'in in-note has-note' if nt else 'in in-note'
            _old_pill = '<span class="old-pill">旧版</span>' if ((not av) or (latest_apk and av != latest_apk)) else ''
            _tr_cls = '<tr>' if live else '<tr class="is-off">'
            act.append(
                _tr_cls
                + '<td class="ck">' + ck_h + '</td>'
                + '<td class="c-dev">'
                + '<input form="' + fid + '" type="text" name="name" value="' + html.escape(nm)
                + '" placeholder="ADB 序列号" maxlength="32" class="in in-nm" aria-label="ADB 序列号（' + did + '）"' + _ro + '>'
                + '<span class="did" title="APK 设备号">' + did
                + ' <a class="dtl" href="/device?id=' + html.escape(quote(r["device_id"], safe=""))
                + '" title="查看该设备详情">详情</a></span></td>'
                + '<td><select form="' + fid + '" name="group_id" class="in in-grp" aria-label="分组（' + did + '）"' + _ro + '>'
                + gopts_for(r["group_id"] or 0) + '</select></td>'
                + '<td><input form="' + fid + '" type="text" name="pos" value="' + (str(int(r["pos"] or 0)) if int(r["pos"] or 0) else "")
                + '" inputmode="numeric" pattern="[0-9]*" maxlength="5" placeholder="—" class="in in-pos" aria-label="位置（' + did + '）"' + _ro + '></td>'
                + '<td class="c-note"><input form="' + fid + '" type="text" name="note" value="' + html.escape(nt)
                + '" placeholder="添加备注" maxlength="120" class="' + _nt_cls + '" aria-label="备注（' + did + '）"' + _ro + '>'
                + '<span class="nid-sub" title="' + html.escape(_sub_txt, quote=True) + '">' + html.escape(_sub_txt) + '</span></td>'
                + '<td class="c-model" title="' + html.escape(apk_t, quote=True) + '"><span class="mm" title="' + mm_v + '">' + mm_h
                + '</span><span class="sub">' + apk_h + '</span>' + _old_pill + '</td>'
                + '<td class="c-cfg"><span class="' + _cfg_cls + '">' + html.escape(_btxt) + '</span><span class="src-sub">' + _bsrc + '</span></td>'
                + '<td class="num c-met"><div class="mt">' + self.pct(r["cpu"]) + '</div></td>'
                + '<td class="num c-met"><div class="mt">' + self.pct(r["mem"]) + '</div></td>'
                + '<td class="num c-met"><div class="mt">' + self.pct(r["disk"]) + '</div></td>'
                + '<td class="num c-temp">' + t_h + '</td>'
                + '<td class="num c-bat">' + b_h + '</td>'
                + '<td class="c-state">' + st_h + '</td>'
                + '<td class="num dim" title="' + age_t + '">' + age_s + '</td>'
                + '<td class="ops"><div class="opsrow">'
                + a_ops + '</div></td></tr>'
            )
        if not act:
            if kw or fgroup or st or fver or fcfg or alert or ftpl:
                act.append('<tr><td colspan="15" class="emptycell"><div class="empty">' + ICO_EMPTY
                           + '<div><b>没有符合条件的已认证设备</b><span>当前筛选没有命中任何设备。'
                           + '<a href="/devices">清除筛选</a></span></div></div></td></tr>')
            else:
                act.append('<tr><td colspan="15" class="emptycell"><div class="empty">' + ICO_EMPTY
                           + '<div><b>还没有已认证设备</b><span>安装 APK 并接入后，设备会先出现在「待认证」，批准后显示在这里。</span></div></div></td></tr>')

        # ---- 表头：首列「ADB 序列号 / APK 设备号」双排序（name、device）；其余列照旧，aria-sort 保持 ----
        def th_link(key, label):
            on = (sort == key)
            if on:
                nd = "desc" if dr == "asc" else "asc"
                arrow = '<span class="ar" aria-hidden="true">%s</span>' % ("▲" if dr == "asc" else "▼")
            else:
                nd = "desc" if key == "last_seen" else "asc"
                arrow = ""
            return ('<a class="srt%s" href="%s" title="按「%s」排序">%s%s</a>'
                    % (" on" if on else "", html.escape(durl(1, sort=key, dir=nd)), label, label, arrow))

        first_on = sort in ("name", "device")
        first_aria = ("ascending" if dr == "asc" else "descending") if first_on else "none"
        ths = ['<th class="ck" scope="col"><input type="checkbox" id="dev-ck-all" aria-label="全选本页"></th>',
               '<th class="c-dev%s" scope="col" aria-sort="%s"><span class="thduo">%s'
               '<span class="sep" aria-hidden="true">/</span>%s</span></th>'
                % (" on" if first_on else "", first_aria, th_link("name", "ADB 序列号"), th_link("device", "APK 设备号"))]
        HEADCOLS = [("group", "分组", "c-group"), ("pos", "位置", "c-pos"), ("note", "备注", "c-note"), ("model", "机型", "c-model"),
                    ("cpu", "CPU", "num c-met"), ("mem", "内存", "num c-met"), ("disk", "存储", "num c-met"),
                    ("temp", "温度", "num c-temp"), ("battery", "电量", "num c-bat"),
                    ("state", "状态", "c-state"), ("last_seen", "上次上报", "num c-last")]
        for key, label, cls in HEADCOLS:
            on = (sort == key)
            aria = ("ascending" if dr == "asc" else "descending") if on else "none"
            ths.append('<th class="%s%s" scope="col" aria-sort="%s">%s</th>'
                       % (cls, " on" if on else "", aria, th_link(key, label)))
        ths.append('<th class="ops" scope="col">操作</th>')
        ths.insert(6, '<th class="c-cfg" scope="col">当前方案</th>')
        active_head = "".join(ths)

        # ---- 页码条：首页 / 上一页 / 当前±2 / 下一页 / 尾页，全部保留 q/fgroup/st/sort/dir ----
        plinks = []
        if pages > 1:
            if page > 1:
                plinks.append('<a href="%s" title="第一页">« 首页</a>' % html.escape(durl(1)))
                plinks.append('<a href="%s" title="上一页">‹ 上一页</a>' % html.escape(durl(page - 1)))
            else:
                plinks.append('<span class="off" aria-disabled="true">« 首页</span>')
                plinks.append('<span class="off" aria-disabled="true">‹ 上一页</span>')
            for pn in range(max(1, page - 2), min(pages, page + 2) + 1):
                if pn == page:
                    plinks.append('<span class="on" aria-current="page">%d</span>' % pn)
                else:
                    plinks.append('<a href="%s" aria-label="第 %d 页">%d</a>' % (html.escape(durl(pn)), pn, pn))
            if page < pages:
                plinks.append('<a href="%s" title="下一页">下一页 ›</a>' % html.escape(durl(page + 1)))
                plinks.append('<a href="%s" title="最后一页">尾页 »</a>' % html.escape(durl(pages)))
            else:
                plinks.append('<span class="off" aria-disabled="true">下一页 ›</span>')
                plinks.append('<span class="off" aria-disabled="true">尾页 »</span>')
        pager = ('<nav class="pager" aria-label="分页"><span class="pginfo">第 <b>%d</b> / %d 页 · 共 <b>%d</b> 台 · 每页 %d</span>'
                 '<span class="pg">%s</span></nav>'
                 % (page, pages, total, per, "".join(plinks)))

        # ---- 筛选控件 + 当前筛选摘要（可移除 chip） ----
        fopts = ['<option value="0"%s>全部分组</option>' % (" selected" if fgroup == 0 else ""),
                 '<option value="-1"%s>未分组</option>' % (" selected" if fgroup == -1 else "")]
        fgname = None
        for g in glist:
            fopts.append('<option value="%d"%s>%s</option>'
                         % (g["id"], " selected" if fgroup == g["id"] else "", html.escape(g["name"])))
            if fgroup == g["id"]:
                fgname = g["name"]
        st_opts = ('<option value=""%s>全部状态（%d）</option>' % (" selected" if not st else "", cnt_all)
                   + '<option value="online"%s>在线（%d）</option>' % (" selected" if st == "online" else "", cnt_on)
                   + '<option value="offline"%s>离线（%d）</option>' % (" selected" if st == "offline" else "", cnt_off))
        fver_opts = '<option value=""%s>全部 APK</option>' % (" selected" if not fver else "")
        if latest_apk:
            fver_opts += ('<option value="old"%s>旧版 APK</option>' % (" selected" if fver == "old" else "")
                          + '<option value="latest"%s>最新 %s</option>'
                          % (" selected" if fver == "latest" else "", html.escape(latest_apk)))
        fcfg_opts = ('<option value=""%s>全部配置</option>' % (" selected" if not fcfg else "")
                     + '<option value="pending"%s>配置待生效（%d）</option>'
                     % (" selected" if fcfg == "pending" else "", cnt_cfg_pending))
        cfg_pending_link = (
            '<a class="fchip%s" href="%s" title="配置已变更、设备尚未按新配置上报（点击按待生效筛选）">配置待生效 %d</a>'
            % (" on" if fcfg == "pending" else "",
               html.escape(durl(1, fcfg=("" if fcfg == "pending" else "pending"))), cnt_cfg_pending))
        ftpl_opts = ''.join([
            '<option value=""%s>全部方案</option>' % (' selected' if not ftpl else ''),
            '<option value="global"%s>全局默认（未绑定方案）</option>' % (' selected' if ftpl == 'global' else ''),
            '<option value="custom"%s>单设备自定义覆盖</option>' % (' selected' if ftpl == 'custom' else ''),
        ] + ['<option value="%d"%s>%s</option>' % (int(t['id']), ' selected' if ftpl == str(int(t['id'])) else '', html.escape(str(t['name'] or ''))) for t in _tlist_all])
        # Alert filter dropdown + removable chip; links inherit q/fgroup/st/fver/fcfg/auto.
        _alabels = [("", "全部告警"), ("hot", "高负载"), ("temp", "过热"), ("low", "低电量"),
                    ("offline", "离线告警"), ("any", "任一告警")]
        alert_opts = "".join('<option value="%s"%s>%s</option>' % (v, " selected" if alert == v else "", lab)
                             for v, lab in _alabels)
        fchips = []
        if alert:
            _alab = dict(_alabels)[alert]
            fchips.append('<a class="fchip" href="%s" title="移除告警筛选">%s<span class="x" aria-hidden="true">×</span></a>'
                          % (html.escape(durl(1, alert="")), html.escape(_alab)))
        if kw:
            fchips.append('<a class="fchip" href="%s" title="移除关键词筛选">关键词「%s」<span class="x" aria-hidden="true">×</span></a>'
                          % (html.escape(durl(1, q="")), html.escape(kw)))
        if fgroup == -1:
            fchips.append('<a class="fchip" href="%s" title="移除分组筛选">分组：未分组<span class="x" aria-hidden="true">×</span></a>'
                          % html.escape(durl(1, fgroup="")))
        elif fgroup > 0:
            fchips.append('<a class="fchip" href="%s" title="移除分组筛选">分组：%s<span class="x" aria-hidden="true">×</span></a>'
                          % (html.escape(durl(1, fgroup="")), html.escape(fgname or ("#%d" % fgroup))))
        if st:
            fchips.append('<a class="fchip" href="%s" title="移除状态筛选">%s<span class="x" aria-hidden="true">×</span></a>'
                          % (html.escape(durl(1, st="")), "在线" if st == "online" else "离线"))
        if fver:
            fchips.append('<a class="fchip" href="%s" title="移除 APK 版本筛选">%s<span class="x" aria-hidden="true">×</span></a>'
                          % (html.escape(durl(1, fver="")),
                             ("最新 APK " + html.escape(latest_apk)) if fver == "latest" else "旧版 APK"))
        if fcfg == "pending":
            fchips.append('<a class="fchip" href="%s" title="移除配置待生效筛选">配置待生效<span class="x" aria-hidden="true">×</span></a>'
                          % html.escape(durl(1, fcfg="")))
        if ftpl:
            _ftpl_lab = {'global': '全局默认（未绑定方案）', 'custom': '单设备自定义覆盖'}.get(ftpl)
            if _ftpl_lab is None and ftpl.isdigit():
                _ftpl_lab = _tpl_names.get(int(ftpl), ftpl)
            fchips.append('<a class="fchip" href="%s" title="移除当前方案筛选">方案：%s<span class="x" aria-hidden="true">×</span></a>'
                          % (html.escape(durl(1, ftpl="")), html.escape(_ftpl_lab or ftpl)))
        if fchips:
            fchips.append('<a class="fchip clr" href="/devices" title="清除全部筛选">清除全部</a>')
            fchips_html = "".join(fchips)
        else:
            fchips_html = '<span class="fchip all">全部已认证设备</span>'
        _auto_links = []
        for _av, _al in ((0, "关"), (30, "30s"), (60, "60s"), (120, "2m")):
            if _av == auto:
                _auto_links.append('<span class="on">%s</span>' % _al)
            else:
                _auto_links.append('<a href="%s">%s</a>' % (
                    html.escape(durl(1, auto=(str(_av) if _av else ""))), _al))
        auto_html = '<span class="auto-links">自动刷新：%s</span>' % " · ".join(_auto_links)
        auto_meta = ('<meta http-equiv="refresh" content="%d; url=%s">' % (auto, html.escape(_strip_flash(self.path)))) if auto else ""

        # ---- 批量操作条：勾选本页复选框（form="bulkf"）+「全选筛选结果」（select_all=1）----
        # 表单带当前筛选参数 h_*，服务端 select_all=1 时按筛选条件展开所有命中的已认证设备（跨页）
        bulkbar = ""
        if (total > 0 or len(prows) > 0) and (_can_approve or _can_token or _can_dispatch):
            # 第一项是禁用占位：不选具体分组时服务端会拒绝，绝不默认把设备移出分组
            bopts = ['<option value="" disabled selected>（选择目标分组）</option>']
            for g in glist:
                bopts.append('<option value="%d">%s</option>' % (g["id"], html.escape(g["name"])))
            _hf = [("h_q", kw), ("h_fgroup", str(fgroup)), ("h_st", st), ("h_fver", fver), ("h_fcfg", fcfg),
                   ("h_sort", sort), ("h_dir", dr), ("h_page", str(page)), ("h_auto", str(auto)),
                   ("h_alert", alert)]
            _hf_html = "".join('<input type="hidden" name="%s" value="%s">'
                               % (k, html.escape(str(v), quote=True)) for k, v in _hf)
            _bb_btns = ""
            if _can_approve:
                _bb_btns += '<button class="mini primary" title="把勾选的设备设为该分组">批量设分组</button>'
                _bb_btns += ('<button class="mini" formaction="/devices/bulk-note" '
                             'title="把勾选 / 全选筛选结果命中的已认证设备备注统一改为左侧内容（留空 = 清空备注）">批量改备注</button>')
                _bb_btns += ('<button class="mini" formaction="/devices/bulk-pos" '
                             'title="把勾选 / 全选筛选结果命中的已认证设备的位置统一改为左侧数字（留空 = 清 0）">批量改位置</button>')
            if _can_dispatch:
                _bb_btns += ('<button class="mini bad" formaction="/devices/bulk-clear-cfg" '
                             'title="清除勾选 / 全选筛选结果命中的已认证设备的单设备覆盖（会先出确认页）">批量清除覆盖</button>')
            if _can_token:
                _bb_btns += ('<button class="mini bad" formaction="/devices/bulk-revoke" '
                             'title="吊销勾选设备的令牌并退回待认证，需重新批准">批量吊销</button>')
                _bb_btns += ('<button class="mini bad" formaction="/devices/bulk-delete" '
                             'title="永久删除勾选 / 全选筛选结果命中的设备及其配置、历史（会先出确认页，不可恢复）">批量删除</button>')
            _sel_hint = '已选本页 <b>%d</b> 台（勾选复选框）/ 全选筛选结果 <b>%d</b> 台' % (len(rows), total)
            bulkbar = ('<div class="bulkbar">'
                       '<form id="bulkf" method="post" action="/devices/bulk-group">'
                       '<input type="hidden" name="csrf" value="' + csrf + '">'
                       '<input type="hidden" name="back" value="' + backv + '">'
                       + _hf_html +
                       '<label for="bulk-group">批量设置分组</label>'
                       '<select id="bulk-group" name="group_id">' + "".join(bopts) + '</select>'
                       '<label for="bulk-note">批量备注</label>'
                       '<input id="bulk-note" type="text" name="note" maxlength="120" placeholder="备注（≤120 字，留空=清空）" aria-label="批量备注">'
                       '<label for="bulk-pos">批量位置</label>'
                       '<input id="bulk-pos" type="text" name="bulk_pos" inputmode="numeric" pattern="[0-9]*" maxlength="5" placeholder="0-99999" aria-label="批量位置" style="width:78px">'
                       + _bb_btns +
                       '<label class="bcksel" for="bulk-selall"><input id="bulk-selall" type="checkbox" name="select_all" value="1">'
                       '<span>全选筛选结果 <b>' + str(total) + '</b> 台</span></label>'
                       '<span class="bhint">' + _sel_hint + '</span>'
                       '</form></div>')
        batchbar = ""
        if _can_approve:
            # 默认项 = 不覆盖分组（保留各设备原分组）；要统一归组才选具体分组（与 /devices/batch-approve 语义一致）
            _bgopts = ['<option value="0" selected>（不选 = 保持原分组）</option>']
            for g in glist:
                _bgopts.append('<option value="%d">%s</option>' % (g["id"], html.escape(g["name"])))
            batchbar = ('<div class="batch"><form method="post" action="/devices/batch-approve">'
                        '<input type="hidden" name="csrf" value="' + csrf + '">'
                        '<input type="hidden" name="back" value="' + backv + '">'
                        '<label for="batch-group">批量批准全部待认证并归入</label>'
                        '<select id="batch-group" name="group_id">' + "".join(_bgopts) + '</select>'
                        '<button class="mini primary">批准全部</button>'
                        '<button class="mini bad" formaction="/devices/purge-revoked" '
                        'title="删除所有已吊销的待认证设备记录及其配置、历史（不可恢复）">清理已吊销</button>'
                        '</form></div>')

        # ---- 顶部提示：批量分组等操作后的反馈（?info= 成功 / ?err= 失败） ----
        info = (qs.get("info") or [""])[0].strip()[:200]
        err = (qs.get("err") or [""])[0].strip()[:200]
        if err:
            banner_html = ('<div class="dvnote err" role="alert"><span aria-hidden="true">⚠</span><span>%s</span></div>'
                           % html.escape(err))
        elif info:
            banner_html = ('<div class="dvnote" role="status"><span aria-hidden="true">✓</span><span>%s</span></div>'
                           % html.escape(info))
        else:
            banner_html = ""

        tot = q("SELECT COUNT(*) t, COALESCE(SUM(CASE WHEN approved=1 THEN 1 ELSE 0 END),0) a, "
                "COALESCE(SUM(CASE WHEN approved=0 THEN 1 ELSE 0 END),0) p FROM devices", one=True)
        # 注册密钥 / 下载码只给有设备管理权限的角色看（只读角色不能拿去抢设备）
        _can_secret = bool(PERM.get(u["role"], set()) & {"approve", "token"})
        _regkey = html.escape(self.setting("register_key")) if _can_secret else "（仅运维 / 管理员可见）"
        _dlkey = html.escape(self.setting("dl_key") or "") if _can_secret else "—"
        if _can_secret:
            # public_url（校验）优先，否则校验过的 Host 头；异常 Host 回退默认域名（统一在 public_origin）
            _origin = self.public_origin()
            _dlurl = html.escape(_origin + "/push.apk?k=" + (self.setting("dl_key") or ""))
        else:
            _dlurl = "—"
        # ---- APK 多版本：当前版本信息 / 版本列表 / 上传表单 / 版本分布 / 二维码 ----
        try:
            _apkinfo = _apk_current_info()
        except Exception:
            _apkinfo = None
        if _apkinfo:
            _dlinfo = "当前 v%s · %.1f MB · SHA-256 %s" % (
                (_apkinfo.get("version") or "未知"), (_apkinfo.get("size") or 0) / 1048576.0,
                _apkinfo.get("sha256") or "—")
            if _apkinfo.get("ver_code"):
                _dlinfo += " · versionCode %d" % int(_apkinfo["ver_code"])
            if _apkinfo.get("uploaded_at"):
                _dlinfo += " · 上传于 " + time.strftime("%Y-%m-%d %H:%M", time.localtime(_apkinfo["uploaded_at"]))
                if _apkinfo.get("uploaded_by"):
                    _dlinfo += " · " + _apkinfo["uploaded_by"]
            if _apkinfo.get("notes"):
                _dlinfo += " · 备注：" + _apkinfo["notes"]
        else:
            _dlinfo = "安装包尚未上传"
        _apk_items = _apk_meta_read()
        _cur_file = (_apkinfo or {}).get("file") or ""
        _apkverts = []
        if _apk_items:
            _sorted_apk = sorted(_apk_items, key=lambda x: (x.get("uploaded_at") or 0, x.get("version") or ""), reverse=True)
            for _e in _sorted_apk:
                _is_cur = _e["file"] == _cur_file
                _ut = time.strftime("%Y-%m-%d %H:%M", time.localtime(_e["uploaded_at"])) if _e.get("uploaded_at") else "—"
                _meta = "%.1f MB · %s" % ((_e.get("size") or 0) / 1048576.0, _ut)
                if _e.get("uploaded_by"):
                    _meta += " · " + _e["uploaded_by"]
                if _e.get("ver_code"):
                    _meta += " · code %d" % int(_e["ver_code"])
                _ops = ""
                if _is_cur:
                    _ops = '<span class="pill ok">当前</span>'
                elif _can_token:
                    _ops = (
                        '<form method="post" action="/devices/apk/switch">'
                        '<input type="hidden" name="csrf" value="' + csrf + '">'
                        '<input type="hidden" name="file" value="' + html.escape(_e["file"], quote=True) + '">'
                        '<input type="hidden" name="back" value="' + backv + '">'
                        '<button class="mini" title="切换后 /push.apk 返回该版本（会先出确认页）">设为当前</button></form>'
                        '<form method="post" action="/devices/apk/delete">'
                        '<input type="hidden" name="csrf" value="' + csrf + '">'
                        '<input type="hidden" name="file" value="' + html.escape(_e["file"], quote=True) + '">'
                        '<input type="hidden" name="back" value="' + backv + '">'
                        '<button class="mini bad" title="从版本库删除该旧版本（会先出确认页）">删除</button></form>'
                    )
                _apkverts.append(
                    '<div class="apkvrow' + (' cur' if _is_cur else '') + '">'
                    '<div class="apkvmain"><span class="apkvver">v' + html.escape(_e["version"]) + '</span>'
                    + ('<span class="pill ok">当前</span>' if _is_cur else '<span class="pill warn">旧版</span>')
                    + '<span class="apkvmeta">' + html.escape(_meta) + '</span>'
                    + ('<span class="apkvnote" title="' + html.escape(_e.get("notes") or "", quote=True) + '">'
                       + html.escape(_e.get("notes") or "") + '</span>' if _e.get("notes") else "")
                    + '</div><div class="apkvops">' + _ops + '</div></div>')
        elif _apkinfo:
            # 兼容态：只有旧的 DATA/dl/push.apk（尚未迁移出多版本元数据）
            _apkverts.append(
                '<div class="apkvrow cur"><div class="apkvmain"><span class="apkvver">v'
                + html.escape(_apkinfo.get("version") or "未知") + '</span><span class="pill ok">当前</span>'
                + '<span class="apkvmeta">%.1f MB · 旧 push.apk（兼容入口）</span></div>'
                '<div class="apkvops"></div></div>' % ((_apkinfo.get("size") or 0) / 1048576.0))
        if _apkverts:
            _apkvers = ('<div class="apkvers"><div class="apkvhd">版本列表 <span>共 %d 个版本 · 旧版本保留可切回</span></div>%s</div>'
                        % (len(_apkverts), "".join(_apkverts)))
        else:
            _apkvers = '<div class="apkvers"><div class="apkvhd">版本列表</div><div class="hint">还没有上传任何 APK 版本。</div></div>'
        _apkup = ""
        if _can_token:
            _apkup = (
                '<form class="apkup" method="post" action="/devices/apk/upload" enctype="multipart/form-data">'
                '<div class="apkvhd">上传新版本 <span>仅管理员（token 权限）</span></div>'
                '<input type="hidden" name="csrf" value="' + csrf + '">'
                '<div class="field"><label for="apkv">新版本号</label>'
                '<input id="apkv" type="text" name="version" maxlength="20" required placeholder="例如 4.5" '
                'pattern="[vV]?[0-9A-Za-z][0-9A-Za-z._-]{0,19}" autocomplete="off"></div>'
                '<div class="field"><label for="apkf">APK 文件（≤256MB，ZIP 头校验）</label>'
                '<input id="apkf" type="file" name="apk" accept=".apk,application/vnd.android.package-archive" required></div>'
                '<div class="field"><label for="apkc">versionCode（可选，用于「可升级」提示）</label>'
                '<input id="apkc" type="text" name="ver_code" inputmode="numeric" pattern="[0-9]{1,9}" maxlength="9" placeholder="例如 21"></div>'
                '<div class="field"><label for="apkn">备注（可选）</label>'
                '<input id="apkn" type="text" name="notes" maxlength="200" placeholder="更新说明"></div>'
                '<button class="mini primary wide" type="submit">上传新版本</button>'
                '<div class="hint">上传后自动设为当前版本（写 versions.json + 同步 push.apk 兼容入口），并写审计。</div></form>')
        _qrs = []
        try:
            _qorigin = self.public_origin()
            _q1 = qr_svg(_qorigin + "/m", 3, 4, "移动快捷页 /m 二维码")
            if _q1:
                _qrs.append('<figure class="qrfig">' + _q1 + '<figcaption>移动快捷页<br><code>/m</code></figcaption></figure>')
            if _can_secret:
                _q2 = qr_svg(_qorigin + "/push.apk?k=" + (self.setting("dl_key") or ""), 3, 4, "APK 下载链接二维码")
                if _q2:
                    _qrs.append('<figure class="qrfig">' + _q2 + '<figcaption>APK 下载链接<br>含下载码</figcaption></figure>')
        except Exception:
            _qrs = []
        _apkqr = ('<div class="qrbox">' + "".join(_qrs) + '</div>') if _qrs else ""
        # ---- APK 版本分布（已认证设备按 app_ver GROUP BY：数量 / 占比 / 旧版合计）----
        try:
            _vdrows = q("SELECT TRIM(COALESCE(app_ver,'')) v, COUNT(*) c FROM devices WHERE approved=1 "
                        "GROUP BY TRIM(COALESCE(app_ver,'')) ORDER BY c DESC, v ASC")
            _vdtot = sum(int(r["c"] or 0) for r in _vdrows)
        except Exception:
            _vdrows, _vdtot = [], 0
        if _vdtot:
            _vlatest = latest_apk_ver()
            _vold = sum(int(r["c"] or 0) for r in _vdrows if (not _vlatest) or ((r["v"] or "").strip() != _vlatest))
            _vdd = []
            for r in _vdrows:
                _vv = (r["v"] or "").strip()
                _cc = int(r["c"] or 0)
                _pct = _cc * 100.0 / _vdtot
                _is_cur = bool(_vlatest and _vv == _vlatest)
                if _vv:
                    _href = ("/devices?q=" + quote(_vv, safe="")) if _is_cur else (
                        "/devices?fver=old" if _vlatest else "/devices?q=" + quote(_vv, safe=""))
                else:
                    _href = "/devices?fver=old" if _vlatest else "/devices"
                _lab = ("v" + html.escape(_vv)) if _vv else '<span class="dim">未知</span>'
                _badge = (' <span class="pill ok">当前</span>' if _is_cur
                          else (' <span class="pill warn">旧版</span>' if _vlatest else ""))
                _vdd.append(
                    '<a class="vdrow" href="' + html.escape(_href, quote=True) + '" title="查看这些设备">'
                    '<span class="vdv">' + _lab + _badge + '</span>'
                    '<span class="vdbar" aria-hidden="true"><i style="width:%.0f%%"></i></span>'
                    '<span class="vdn">%d 台</span><span class="vdp">%.0f%%</span></a>' % (_pct, _cc, _pct))
            if _vlatest:
                _vdfoot = ('<div class="vdfoot">旧版合计 <b>%d</b> 台（%.0f%%） · '
                           '<a href="/devices?fver=old">筛选旧版设备 →</a> · 当前最新 v%s</div>'
                           % (_vold, _vold * 100.0 / _vdtot, html.escape(_vlatest)))
            else:
                _vdfoot = '<div class="vdfoot">尚未上传 APK 版本，无法判定新旧（均按「未知」统计）。</div>'
            _apkdist = '<div class="vdlist">' + "".join(_vdd) + '</div>' + _vdfoot
        else:
            _apkdist = '<div class="hint">还没有已认证设备，暂无版本分布。</div>'
        _dlrotate = ""
        if "approve" in PERM.get(u["role"], set()):
            _dlrotate = ('<form method="post" action="/devices/rotate-dlkey" style="margin:8px 0 4px">'
                         '<input type="hidden" name="csrf" value="' + csrf + '">'
                         '<input type="hidden" name="back" value="' + backv + '">'
                         '<button class="mini bad wide">更换下载码</button></form>')
        _regkey_rot = ""
        if _can_token:
            _regkey_rot = ('<form method="post" action="/register-key">'
                           '<input type="hidden" name="csrf" value="' + csrf + '">'
                           '<button class="mini bad wide">更换注册密钥</button></form>')
        _repl = {
            "USERMENU": self.umenu(u), "NAV": self.nav_html(u["role"], "/devices"),
            "STAT_TOTAL": str(tot["t"]), "STAT_PEND": str(tot["p"]), "STAT_ACTIVE": str(tot["a"]),
            "STAT_MATCH": str(total),
            "PENDING": "".join(pend), "ACTIVE": "".join(act),
            "ACTIVE_HEAD": active_head, "PAGER": pager,
            "FQ": html.escape(kw), "FGROUP_OPTS": "".join(fopts), "ST_OPTS": st_opts,
            "FVER_OPTS": fver_opts, "FCFG_OPTS": fcfg_opts, "ALERT_OPTS": alert_opts, "CFG_PENDING_LINK": cfg_pending_link,
            "FTPL_OPTS": ftpl_opts, "PEND_OPEN": (" open" if int(tot["p"] or 0) > 0 else ""),
            "FCHIPS": fchips_html, "SORT": sort, "DIR": dr, "F_ALERT": html.escape(alert),
            "BULKBAR": bulkbar, "BATCHBAR": batchbar, "REGKEY_ROT": _regkey_rot,
            "CSV_URL": html.escape(csv_url), "BANNER": banner_html,
            "AUTO_META": auto_meta, "AUTO_HTML": auto_html, "AUTO": (str(auto) if auto else ""),
            "DLROTATE": _dlrotate,
            "REGKEY": _regkey,
            "DLKEY": _dlkey,
            "DLURL": _dlurl,
            "DLINFO": html.escape(_dlinfo),
            "APKVERS": _apkvers,
            "APKUP": _apkup,
            "APKQR": _apkqr,
            "APKDIST": _apkdist,
        }
        # 结果区（fbar/表格/分页）单独渲染：AJAX 筛选（?frag=1）只回这一块，避免整页刷新
        _repl["RESULTS"] = tpl("devices_results.html", _repl)
        if (qs.get("frag") or [""])[0] == "1":
            return self.send_json(200, {
                "html": _repl["RESULTS"],
                "opts": {"fgroup": _repl["FGROUP_OPTS"], "st": _repl["ST_OPTS"],
                         "fver": _repl["FVER_OPTS"], "alert": _repl["ALERT_OPTS"],
                         "fcfg": _repl["FCFG_OPTS"], "ftpl": _repl["FTPL_OPTS"]},
                "q": kw, "sort": sort, "dir": dr,
            })
        body = tpl("devices.html", _repl)
        return self._send(200, body)

    # ---- 移动快捷页 / 下载页 / APK 多版本管理（P 新功能，不动已有路由语义） ----
    def page_mobile(self):
        """GET /m：移动友好快捷页（登录 + view 即可）：待认证设备卡片 + 需关注告警前 10 条 + 快捷入口。"""
        u = self.require("view")
        if not u:
            return
        csrf = u["csrf"]
        _esc = html.escape
        _perms = PERM.get(u["role"], set())
        _can_approve = "approve" in _perms
        _can_dispatch = "dispatch" in _perms
        glist = self.group_list()

        def _gopts_for(sel):
            sel = int(sel or 0)
            out = ['<option value="0"%s>（未分组 / 保持）</option>' % (" selected" if not sel else "")]
            for g in glist:
                out.append('<option value="%d"%s>%s</option>'
                           % (g["id"], " selected" if sel == g["id"] else "", _esc(str(g["name"] or ""))))
            return "".join(out)

        # 待认证设备（最多 20 张卡）
        prows = q("SELECT d.* FROM devices d WHERE d.approved=0 "
                  "ORDER BY COALESCE(d.last_seen, d.created_at, 0) DESC, d.device_id LIMIT 21")
        _more = len(prows) > 20
        if _more:
            prows = prows[:20]
        pcards = []
        for r in prows:
            did_raw = str(r["device_id"] or "")
            did = _esc(did_raw)
            nm = (r["name"] or "").strip()
            nt = (r["note"] or "").strip()
            revoked = (r["state"] or "") == "revoked" or r["token_hash"] is None
            title = _esc(nm) if nm else did
            _rej = ""
            if _can_approve:
                _rej = ('<form method="post" action="/devices/reject" class="mform">'
                        '<input type="hidden" name="csrf" value="' + csrf + '">'
                        '<input type="hidden" name="device_id" value="' + did + '">'
                        '<input type="hidden" name="back" value="/m">'
                        '<button class="mbtn bad" type="submit" title="拒绝并删除该待认证设备（会先出确认页）">拒绝</button></form>')
            if revoked:
                _badge = '<span class="mpill warn">已吊销</span>'
                _ops = ('<div class="mops">' + (_rej if _can_approve else '<span class="mdim">只读角色</span>')
                        + '<span class="mdim">已吊销 · 需设备重新注册后再批准</span></div>')
            elif _can_approve:
                _badge = '<span class="mpill warn">待认证</span>'
                _ops = (
                    '<div class="mops"><form method="post" action="/devices/approve" class="mform appf">'
                    '<input type="hidden" name="csrf" value="' + csrf + '">'
                    '<input type="hidden" name="device_id" value="' + did + '">'
                    '<input type="hidden" name="back" value="/m">'
                    '<input type="hidden" name="old_name" value="' + _esc(nm) + '">'
                    '<input type="hidden" name="old_note" value="' + _esc(nt) + '">'
                    '<label class="mgsel"><span>分组</span><select name="group_id" aria-label="批准后归入分组">'
                    + _gopts_for(r["group_id"] or 0) + '</select></label>'
                    '<button class="mbtn primary" type="submit" title="批准该设备（保存现有 ADB 名称 / 备注 / 分组）">批准</button>'
                    '</form>' + _rej + '</div>')
            else:
                _badge = '<span class="mpill warn">待认证</span>'
                _ops = '<div class="mops"><span class="mdim">只读角色（需要批准权限）</span></div>'
            pcards.append(
                '<article class="mcard-item">'
                '<div class="mihead"><b class="miname">' + title + '</b>' + _badge + '</div>'
                '<dl class="mmeta">'
                '<div><dt>设备号</dt><dd class="mono">' + did + '</dd></div>'
                '<div><dt>机型</dt><dd>' + (_esc(str(r["model"] or "")) or "—") + '</dd></div>'
                '<div><dt>ADB 名称</dt><dd>' + (_esc(nm) if nm else '<span class="mdim">未填</span>') + '</dd></div>'
                '<div><dt>备注</dt><dd>' + (_esc(nt) if nt else '<span class="mdim">—</span>') + '</dd></div>'
                '</dl>' + _ops + '</article>')
        if not pcards:
            pend_html = '<div class="mempty">没有待认证设备。新设备装好 APK 注册后会出现在这里。</div>'
        else:
            pend_html = "".join(pcards)
        _pend_more = ('<span class="mdim">共超过 20 台，仅显示最近 20 台 · <a href="/devices#pending">去设备页查看全部 →</a></span>') if _more else ""

        # 需关注告警（与看板 / Webhook / MCP 同口径），前 10 条
        try:
            _scan = _alert_scan(tnow=now())
            _watch = _scan["items"]
        except Exception:
            _watch = []
        _watch_total = len(_watch)
        _m_sev = sum(1 for it in _watch if any(x["severity"] == "bad" for x in it["reasons"]))
        _m_warn = sum(1 for it in _watch if it["online"] and not any(x["severity"] == "bad" for x in it["reasons"]))
        _m_off = sum(1 for it in _watch if not it["online"])
        alert_sum = ('<span><b>%d</b> 条</span>'
                     '<span class="bad"><i></i>严重 <b>%d</b></span>'
                     '<span class="warn"><i></i>提醒 <b>%d</b></span>'
                     '<span><i></i>离线 <b>%d</b></span>'
                     % (_watch_total, _m_sev, _m_warn, _m_off)) if _watch_total else ""
        acards = []
        for it in _watch[:10]:
            r = it["row"]
            did_raw = str(it["device_id"] or "")
            href = "/device?id=" + quote(did_raw, safe="")
            nm = (it.get("name") or "").strip()
            title = _esc(nm) if nm else _esc(did_raw)
            _sev_cls = ("bad" if any(x["severity"] == "bad" for x in it["reasons"])
                        else ("warn" if any(x["severity"] == "warn" for x in it["reasons"]) else "off"))
            _reasons = []
            for x in it["reasons"]:
                k = x.get("kind")
                if k == "cpu" and r["cpu"] is not None:
                    val = "CPU %s%%" % r["cpu"]
                elif k == "temp" and r["temp"] is not None:
                    val = "温度 %s°C" % r["temp"]
                elif k == "battery" and r["battery"] is not None:
                    val = "电量 %s%%" % r["battery"]
                else:
                    val = ""
                _sc = "bad" if x["severity"] == "bad" else ("warn" if x["severity"] == "warn" else "off")
                _reasons.append('<span class="mreason %s">%s%s</span>' % (
                    _sc, _esc(str(x.get("label") or "")), (" · " + _esc(val)) if val else ""))
            _st = ('<span class="mpill ok">在线</span>' if it.get("online")
                   else '<span class="mpill off">离线</span>')
            acards.append(
                '<article class="mcard-item ac-' + _sev_cls + '">'
                '<div class="mihead"><a class="miname" href="' + _esc(href, quote=True) + '">' + title + '</a>'
                + _st + '</div>'
                '<div class="mreasonrow">' + "".join(_reasons) + '</div>'
                '<div class="mameta"><span class="mdim">' + _esc(did_raw) + '</span>'
                + ('<span class="mpill">' + _esc(str(it.get("group") or "")) + '</span>' if it.get("group") else '')
                + '<a class="mdetail" href="' + _esc(href, quote=True) + '">查看详情 →</a></div>'
                '</article>')
        if not acards:
            alerts_html = '<div class="mempty">当前没有需关注告警。</div>'
        else:
            alerts_html = "".join(acards)
            if _watch_total > 10:
                alerts_html += ('<div class="mempty">共 %d 条，仅显示前 10 条 · <a href="/">去总览查看全部 →</a></div>' % _watch_total)

        # 顶部快捷入口：看板 / 设备 / 下发（有权限时）/ APK 下载（/dl 下载码入口）
        _top = ['<a class="mnavbtn" href="/">看板</a>', '<a class="mnavbtn" href="/devices">设备</a>']
        if _can_dispatch:
            _top.append('<a class="mnavbtn" href="/dispatch">下发</a>')
        _top.append('<a class="mnavbtn" href="/dl">APK 下载</a>')

        qs = parse_qs(urlparse(self.path).query)
        info = (qs.get("info") or [""])[0].strip()[:200]
        err = (qs.get("err") or [""])[0].strip()[:200]
        if err:
            flash = '<div class="mflash err" role="alert">⚠ %s</div>' % _esc(err)
        elif info:
            flash = '<div class="mflash" role="status">✓ %s</div>' % _esc(info)
        else:
            flash = ""
        body = tpl("mobile.html", {
            "USER": _esc(u["username"]), "ROLE": _esc(ROLES.get(u["role"], u["role"])),
            "CSRF": _esc(csrf),
            "TOPNAV": "".join(_top),
            "FLASH": flash,
            "PEND_N": str(len(prows)), "PENDING": pend_html, "PEND_MORE": _pend_more,
            "ALERT_N": str(_watch_total), "ALERT_SUM": alert_sum, "ALERTS": alerts_html,
        })
        return self._send(200, body)

    def page_dl(self, u):
        """GET /dl：凭下载码进入的 APK 下载页（手机友好；不要求登录，已登录且有权限直接给链接）。"""
        qs = parse_qs(urlparse(self.path).query)
        k = (qs.get("k") or [""])[0].strip()[:128]
        need = self.setting("dl_key") or ""
        ip = client_ip(self)
        usr = self.current()
        perms = PERM.get(usr["role"], set()) if usr else set()
        can_secret = bool(perms & {"approve", "token"})
        ok = False
        err = ""
        if usr and can_secret:
            ok = True
        elif k:
            if need and ct_eq(k, need):
                ok = True
                try:
                    _dl_rate(ip, reset=True)
                except Exception:
                    pass
            else:
                if _dl_rate(ip):
                    return self._send(429, "下载码尝试次数过多，请 15 分钟后再试", "text/plain; charset=utf-8")
                _dl_rate(ip, bad=True)
                err = "下载码不正确，请核对后重试"
        elif usr:
            err = "当前账号没有查看下载码的权限，请向管理员索取下载码"
        info = _apk_current_info()
        if info:
            _itxt = "当前版本 v%s · %.1f MB" % ((info.get("version") or "未知"), (info.get("size") or 0) / 1048576.0)
            if info.get("notes"):
                _itxt += " · " + info["notes"]
        else:
            _itxt = "安装包尚未上传"
        if ok and info:
            _k = need if can_secret else k
            dlbtn = ('<a class="dlbig" href="/push.apk?k=%s">下载 APK（v%s · %.1f MB）</a>'
                     % (quote(_k, safe=""), html.escape(info.get("version") or "未知"), (info.get("size") or 0) / 1048576.0))
            dlnote = "链接已带下载码，点一下即可下载；更换下载码后旧链接立即失效。"
        elif ok and not info:
            dlbtn = '<div class="dlmiss">安装包尚未上传，请联系管理员。</div>'
            dlnote = ""
        else:
            dlbtn = ('<form class="dlform" method="get" action="/dl">'
                     '<label for="dlk">下载码</label>'
                     '<input id="dlk" type="text" name="k" maxlength="64" autocomplete="off" placeholder="输入管理员给的下载码" required>'
                     '<button class="dlbig" type="submit">打开下载</button></form>')
            dlnote = "下载码见看板「设备」页（运维 / 管理员可见）。"
        flash = ('<div class="dlflash err" role="alert">⚠ %s</div>' % html.escape(err)) if err else ""
        body = tpl("dl.html", {
            "FLASH": flash, "DLINFO": html.escape(_itxt), "DLBTN": dlbtn, "DLNOTE": html.escape(dlnote),
            "BACKM": '<a class="dlback" href="/m">← 移动快捷页</a>' if usr else '<a class="dlback" href="/">← 看板</a>',
        })
        return self._send(200, body)

    def do_apk_upload(self, length):
        """POST /devices/apk/upload：仅 token 权限；专用流式 multipart 解析 + 256MB 上限 + ZIP 头校验。"""
        ip = client_ip(self)
        u = self.current()
        if not u:
            self.close_connection = True
            return self.redirect("/login")
        if u["must_change"]:
            self.close_connection = True
            return self.redirect("/me")
        if "token" not in PERM.get(u["role"], set()):
            self.close_connection = True
            return self._send(403, "forbidden：上传 APK 需要管理员（token）权限", "text/plain; charset=utf-8")
        if length <= 0:
            self.close_connection = True
            return self._send(400, "multipart 请求体为空", "text/plain; charset=utf-8")
        if length > APK_MAX_BYTES + 1048576:
            self.close_connection = True
            return self._send(413, "APK 文件过大（上限 256MB）", "text/plain; charset=utf-8")
        ctype = self.headers.get("Content-Type") or ""
        m = re.match(r"(?i)^\s*multipart/form-data\s*;\s*boundary=(?:\"([^\"]{1,70})\"|([^\s;]{1,70}))", ctype)
        boundary = (m.group(1) or m.group(2)) if m else ""
        if not boundary or any(ord(ch) < 33 or ord(ch) > 126 for ch in boundary):
            self.close_connection = True
            return self._send(400, "需要 multipart/form-data 上传（带 boundary）", "text/plain; charset=utf-8")
        try:
            got = _multipart_read_apk(self.rfile, length, boundary, APK_MAX_BYTES, APK_DIR)
        except ApkUploadError as e:
            self.close_connection = True
            return self._send(e.code if e.code in (400, 413) else 400, e.msg, "text/plain; charset=utf-8")
        fields = got.get("fields") or {}
        apk = got.get("apk")

        def _drop_tmp():
            if apk and apk.get("tmp"):
                try:
                    os.remove(apk["tmp"])
                except Exception:
                    pass

        if not self.check_csrf(u, fields):
            _drop_tmp()
            audit(u["username"], "CSRF 校验失败", detail="/devices/apk/upload", result="失败", ip=ip)
            return self._send(400, "CSRF token invalid", "text/plain; charset=utf-8")
        if not apk:
            return self.redirect(_with_flash("/devices", "err", "未收到 APK 文件（multipart 字段 apk）"))
        if (apk.get("size") or 0) <= 0:
            _drop_tmp()
            return self.redirect(_with_flash("/devices", "err", "APK 文件为空，未上传"))
        version = _apk_clean_version((fields.get("version") or [""])[0])
        if not version:
            _drop_tmp()
            return self.redirect(_with_flash("/devices", "err", "版本号不合法：只允许 1–20 位字母/数字/点/下划线/短横线（如 4.5）"))
        vc_raw = str((fields.get("ver_code") or [""])[0]).strip()
        if vc_raw and not re.fullmatch(r"[0-9]{1,9}", vc_raw):
            _drop_tmp()
            return self.redirect(_with_flash("/devices", "err", "versionCode 只能是 1–9 位数字（可留空）"))
        ver_code = int(vc_raw) if vc_raw else 0
        notes = str((fields.get("notes") or [""])[0] or "").strip()
        if len(notes) > 200 or any(ord(ch) < 32 for ch in notes):
            _drop_tmp()
            return self.redirect(_with_flash("/devices", "err", "备注最长 200 个字符，且不能含控制字符"))
        if (apk.get("head") or b"")[:4] != b"PK\x03\x04":
            _drop_tmp()
            return self.redirect(_with_flash("/devices", "err", "不是有效的 APK（ZIP）文件：缺少 PK\\x03\\x04 文件头，未上传"))
        fname = "push-v%s.apk" % version
        dest = os.path.join(APK_DIR, fname)
        with _APK_META_LOCK:
            items = _apk_meta_read()
            if any((it.get("file") == fname or it.get("version") == version) for it in items):
                _drop_tmp()
                return self.redirect(_with_flash("/devices", "err", "版本 v%s 已存在，请换一个版本号（旧版本可在版本列表里删除）" % version))
            if os.path.exists(dest):
                _drop_tmp()
                return self.redirect(_with_flash("/devices", "err", "目标文件 push-v%s.apk 已存在，请换一个版本号" % version))
            _up_bak = None
            if os.path.isfile(dest):
                try:
                    _up_bak = dest + ".old-" + secrets.token_hex(6)
                    os.replace(dest, _up_bak)
                except Exception:
                    _up_bak = None
            try:
                os.makedirs(APK_DIR, exist_ok=True)
                os.replace(apk["tmp"], dest)
            except Exception:
                _drop_tmp()
                if _up_bak:
                    try:
                        os.replace(_up_bak, dest)
                    except Exception:
                        pass
                return self.redirect(_with_flash("/devices", "err", "保存 APK 文件失败，请重试"))
            entry = {"version": version, "file": fname, "size": int(apk["size"]), "sha256": apk["sha256"],
                     "uploaded_by": u["username"], "uploaded_at": now(), "notes": notes, "ver_code": int(ver_code)}
            items.append(entry)
            try:
                _apk_meta_write(items)
            except Exception:
                try:
                    os.remove(dest)
                except Exception:
                    pass
                if _up_bak:
                    try:
                        os.replace(_up_bak, dest)
                    except Exception:
                        pass
                return self.redirect(_with_flash("/devices", "err", "写入版本元数据失败，未保存"))
            if _up_bak:
                try:
                    os.remove(_up_bak)
                except Exception:
                    pass
            db_set_setting("dl_apk_current", fname)
            _apk_sync_compat(entry)
        detail = "push-v%s.apk · %.1f MB · SHA-256 %s" % (version, apk["size"] / 1048576.0, apk["sha256"])
        if ver_code:
            detail += " · versionCode %d" % ver_code
        if notes:
            detail += " · 备注 " + notes
        audit(u["username"], "上传 APK 版本", target="v%s" % version, detail=detail, ip=ip)
        return self.redirect(_with_flash("/devices", "info", "已上传 APK v%s（%.1f MB），并设为当前版本" % (version, apk["size"] / 1048576.0)))

    def do_apk_switch(self, form, u):
        """POST /devices/apk/switch（token + CSRF + 确认页）：把已有版本设为当前 /push.apk 版本。"""
        if "token" not in PERM.get(u["role"], set()):
            return self._send(403, "forbidden", "text/plain; charset=utf-8")
        ip = client_ip(self)
        fn = os.path.basename((form.get("file") or [""])[0].strip() or "")
        with _APK_META_LOCK:
            items = _apk_meta_read()
            e = next((x for x in items if x["file"] == fn), None)
            if not e:
                return self.redirect(_with_flash("/devices", "err", "版本不存在（可能已被删除），未切换"))
            if not os.path.isfile(os.path.join(APK_DIR, e["file"])):
                return self.redirect(_with_flash("/devices", "err", "版本文件缺失：%s，未切换" % e["file"]))
            cur = _apk_current_entry()
            if cur and cur["file"] == e["file"]:
                return self.redirect(_with_flash("/devices", "info", "v%s 已经是当前版本" % e["version"]))
            db_set_setting("dl_apk_current", e["file"])
            _apk_sync_compat(e)
        audit(u["username"], "切换 APK 当前版本", target="v%s" % e["version"],
              detail="%s → %s（%.1f MB）" % ((("v" + cur["version"]) if cur else "（无）"), e["file"],
                                           (e.get("size") or 0) / 1048576.0), ip=ip)
        return self.redirect(_with_flash("/devices", "info", "已把 v%s 设为当前 APK 版本（/push.apk 立即返回该版本）" % e["version"]))

    def do_apk_delete(self, form, u):
        """POST /devices/apk/delete（token + CSRF + 确认页）：删除旧版本；当前版本不可删。"""
        if "token" not in PERM.get(u["role"], set()):
            return self._send(403, "forbidden", "text/plain; charset=utf-8")
        ip = client_ip(self)
        fn = os.path.basename((form.get("file") or [""])[0].strip() or "")
        with _APK_META_LOCK:
            items = _apk_meta_read()
            e = next((x for x in items if x["file"] == fn), None)
            if not e:
                return self.redirect(_with_flash("/devices", "err", "版本不存在（可能已被删除），未删除"))
            cur = _apk_current_entry()
            if cur and cur["file"] == e["file"]:
                return self.redirect(_with_flash("/devices", "err", "当前版本不能删除，请先把别的版本设为当前"))
            status, e = _apk_delete_old_version(e["file"])
            if status == "missing":
                return self.redirect(_with_flash("/devices", "err", "版本不存在（可能已被删除），未删除"))
            if status != "deleted":
                return self.redirect(_with_flash("/devices", "err", "删除版本失败（写入版本元数据或文件失败），已回滚，未删除"))
        audit(u["username"], "删除 APK 旧版本", target="v%s" % e["version"],
              detail="删除 push-v%s.apk（%.1f MB）" % (e["version"], (e.get("size") or 0) / 1048576.0), ip=ip)
        return self.redirect(_with_flash("/devices", "info", "已删除旧版本 v%s" % e["version"]))

    def _dispatch_where(self, kw, fgroup, st):
        """下发页设备筛选唯一口径：page_dispatch 与 do_dispatch_apply（全选筛选结果）共用同一 helper。"""
        kw = (kw or "").strip()[:64]
        try:
            fgroup = int(fgroup or 0)
        except Exception:
            fgroup = 0
        if fgroup < -1:
            fgroup = 0
        st = (st or "").strip().lower()
        if st not in ("online", "offline"):
            st = ""
        where = ["d.approved=1"]
        args = []
        if kw:
            like = "%" + kw.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            where.append("(coalesce(d.name,'') LIKE ? ESCAPE '\\' OR d.device_id LIKE ? ESCAPE '\\' "
                         "OR coalesce(d.note,'') LIKE ? ESCAPE '\\' OR coalesce(d.model,'') LIKE ? ESCAPE '\\' "
                         "OR coalesce(d.app_ver,'') LIKE ? ESCAPE '\\')")
            args += [like, like, like, like, like]
        if fgroup > 0:
            where.append("d.group_id=?")
            args.append(fgroup)
        elif fgroup == -1:
            where.append("(d.group_id=0 OR d.group_id NOT IN (SELECT id FROM groups))")
        cutoff = now()
        if st == "online":
            where.append("(d.last_seen IS NOT NULL AND d.last_seen > ? - COALESCE(CASE WHEN d.online_win>0 THEN d.online_win END,1800))")
            args.append(cutoff)
        elif st == "offline":
            where.append("(d.last_seen IS NULL OR d.last_seen <= ? - COALESCE(CASE WHEN d.online_win>0 THEN d.online_win END,1800))")
            args.append(cutoff)
        return " AND ".join(where), args, kw, fgroup, st

    def page_dispatch(self):
        u = self.require("dispatch")
        if not u:
            return
        qs = parse_qs(urlparse(self.path).query)
        wsql, fargs, kw, fgroup, st = self._dispatch_where(
            (qs.get("q") or [""])[0], (qs.get("fgroup") or ["0"])[0], (qs.get("st") or [""])[0])
        try:
            page = int((qs.get("page") or ["1"])[0] or 1)
        except Exception:
            page = 1
        if page < 1:
            page = 1
        trow = q("SELECT COUNT(*) c FROM devices d WHERE " + wsql, tuple(fargs), one=True)
        total = trow["c"] if trow else 0
        pages = max(1, (total + 49) // 50)
        if page > pages:
            page = pages
        drows = q("SELECT d.device_id, d.name, d.note, d.model, d.last_seen, d.online_win, g.name AS gname FROM devices d "
                  "LEFT JOIN groups g ON g.id=d.group_id WHERE " + wsql +
                  " ORDER BY (g.id IS NULL) ASC, g.sort, g.id, d.name, d.device_id LIMIT 50 OFFSET ?",
                  tuple(fargs) + ((page - 1) * 50,))
        tpls = self.template_list()
        if tpls:
            tplopts = '<option value="" disabled selected>请选择模板…</option>' + "".join(
                '<option value="%d">%s</option>' % (t["id"], html.escape(t["name"])) for t in tpls)
        else:
            tplopts = '<option value="" disabled selected>（还没有模板，先去「模板」页新建）</option>'
        glist = self.group_list()
        gchecks = []
        for g in glist:
            gchecks.append('<label class="pick"><input type="checkbox" name="group_ids" value="%d" form="apply">'
                           '<span class="pick-nm">%s</span><span class="pick-n">%d 台已认证</span></label>'
                           % (g["id"], html.escape(g["name"]), g["cnt"]))
        if not gchecks:
            gchecks.append('<div class="dw-inline-empty">还没有分组 —— <a href="/groups">去「分组」页新建</a></div>')
        fopts = ['<option value="0"%s>全部分组</option>' % (" selected" if fgroup == 0 else ""),
                 '<option value="-1"%s>未分组</option>' % (" selected" if fgroup == -1 else "")]
        fgname = None
        for g in glist:
            fopts.append('<option value="%d"%s>%s</option>'
                         % (g["id"], " selected" if fgroup == g["id"] else "", html.escape(g["name"])))
            if fgroup == g["id"]:
                fgname = g["name"]
        st_opts = ('<option value=""%s>全部状态</option>' % (" selected" if not st else "")
                   + '<option value="online"%s>在线</option>' % (" selected" if st == "online" else "")
                   + '<option value="offline"%s>离线</option>' % (" selected" if st == "offline" else ""))
        fparts = []
        if kw:
            fparts.append("关键词「%s」" % kw)
        if fgroup == -1:
            fparts.append("未分组")
        elif fgroup > 0:
            fparts.append("分组「%s」" % (fgname if fgname else ("#%d" % fgroup)))
        if st:
            fparts.append("在线" if st == "online" else "离线")
        fsum = " · ".join(fparts) if fparts else "全部已认证设备"
        dtrs = []
        for d in drows:
            did = html.escape(d["device_id"])
            nm = (d["name"] or "").strip()
            if nm:
                devcell = '<b title="%s">%s</b><div class="dim mono dsub">%s</div>' % (
                    html.escape(nm), html.escape(nm), did)
            else:
                devcell = '<b class="mono">%s</b>' % did
            note = str(d["note"] or "").strip()
            if note:
                notecell = '<span title="%s">%s</span>' % (html.escape(note), html.escape(note))
            else:
                notecell = '<span class="dim">—</span>'
            if d["gname"]:
                gcell = '<span title="%s">%s</span>' % (html.escape(d["gname"]), html.escape(d["gname"]))
            else:
                gcell = '<span class="dim">未分组</span>'
            live = _device_online(d["approved"] if "approved" in d.keys() else 1, d["last_seen"], d["online_win"])
            if d["last_seen"]:
                sec = max(0, now() - d["last_seen"])
                if sec < 60:
                    age = "刚刚"
                elif sec < 3600:
                    age = "%d 分钟前" % (sec // 60)
                elif sec < 86400:
                    age = "%d 小时前" % (sec // 3600)
                else:
                    age = "%d 天前" % (sec // 86400)
            else:
                age = "—"
            model = str(d["model"] or "—")
            dtrs.append('<tr><td class="ck"><input type="checkbox" name="device_ids" value="%s" form="apply" '
                        'aria-label="选择设备 %s"></td>'
                        '<td class="nm">%s</td><td class="dnote">%s</td><td class="dgrp">%s</td>'
                        '<td class="dmodel mono" title="%s">%s</td>'
                        '<td><span class="pill %s">%s</span></td>'
                        '<td class="num dim dage">%s</td></tr>'
                        % (did, did, devcell, notecell, gcell,
                           html.escape(model), html.escape(model),
                           "ok" if live else "off", "在线" if live else "离线", age))
        if not dtrs:
            if kw or fgroup or st:
                dtrs.append('<tr class="dw-emptyrow"><td colspan="7"><div class="dw-empty">'
                            '<b>没有符合条件的已认证设备</b>'
                            '<span>试试放宽关键词 / 分组 / 状态，或 <a href="/dispatch">清除全部筛选</a></span>'
                            '</div></td></tr>')
            else:
                dtrs.append('<tr class="dw-emptyrow"><td colspan="7"><div class="dw-empty">'
                            '<b>还没有已认证设备</b>'
                            '<span>先到「设备」页批准设备，再回来下发。</span>'
                            '</div></td></tr>')

        def _page_url(pno):
            kv = []
            if kw:
                kv.append(("q", kw))
            if fgroup:
                kv.append(("fgroup", str(fgroup)))
            if st:
                kv.append(("st", st))
            if pno > 1:
                kv.append(("page", str(pno)))
            return "/dispatch" + ("?" + urlencode(kv) if kv else "")

        pager = ""
        if pages > 1:
            plinks = []
            if page > 1:
                plinks.append('<a class="tab" href="%s">← 上一页</a>' % html.escape(_page_url(page - 1)))
            show = list(range(1, pages + 1))
            if pages > 12:
                show = sorted(set([1, pages] + [x for x in range(page - 3, page + 4) if 1 <= x <= pages]))
            prev = 0
            for pno in show:
                if pno - prev > 1:
                    plinks.append('<span class="dim">…</span>')
                if pno == page:
                    plinks.append('<span class="tab on">%d</span>' % pno)
                else:
                    plinks.append('<a class="tab" href="%s">%d</a>' % (html.escape(_page_url(pno)), pno))
                prev = pno
            if page < pages:
                plinks.append('<a class="tab" href="%s">下一页 →</a>' % html.escape(_page_url(page + 1)))
            pager = '<div class="pager dw-pager"><span class="dim">第 %d / %d 页（每页 50 台）</span>%s</div>' % (
                page, pages, "".join(plinks))
        trows = []
        _base_d = self.base_full()
        _inh_labels = {"rtmp": "推流地址", "width": "宽", "height": "高", "bitrate_kbps": "码率", "fps": "帧率"}
        for t in tpls:
            try:
                j = json.loads(t["json"] or "{}")
            except Exception:
                j = {}
            if not isinstance(j, dict):
                j = {}

            def _own(k, _j=j):
                return _j.get(k) not in (None, "")

            def _val(k, _j=j):
                v = _j.get(k) if _own(k) else _base_d.get(k)
                if isinstance(v, bool):
                    v = "开" if v else "关"
                return "未设置" if v in (None, "") else str(v)

            _inh = [_inh_labels[k] for k in ("rtmp", "width", "height", "bitrate_kbps", "fps") if not _own(k)]
            _inh_h = (' <span class="dim" title="模板未设置的字段沿用全局默认">（继承全局默认：%s）</span>'
                      % "、".join(_inh)) if _inh else ""
            trows.append('<tr><td class="nm">%s</td><td class="mono dim" style="font-size:11.5px">%s</td>'
                         '<td class="num dim">%s×%s · %s kbps · %s fps%s</td></tr>'
                         % (html.escape(t["name"]), html.escape(_val("rtmp")),
                            html.escape(_val("width")), html.escape(_val("height")),
                            html.escape(_val("bitrate_kbps")), html.escape(_val("fps")), _inh_h))
        if not trows:
            trows.append('<tr><td colspan="3" class="dim" style="padding:14px">还没有模板</td></tr>')
        info = (qs.get("info") or [""])[0].strip()[:200]
        err = (qs.get("err") or [""])[0].strip()[:200]
        if err:
            banner = ('<div class="dw-banner err" role="alert"><span aria-hidden="true">⚠</span><span>%s</span></div>'
                      % html.escape(err))
        elif info:
            banner = ('<div class="dw-banner" role="status"><span aria-hidden="true">✓</span><span>%s</span></div>'
                      % html.escape(info))
        else:
            banner = ""
        tplwarn = "" if tpls else (
            '<div class="dw-empty dw-empty-inline"><b>还没有模板</b>'
            '<span>先到 <a href="/templates">「模板」页</a> 新建模板，再回来下发。</span></div>')
        _uc_map = {}
        try:
            for _gr in q('SELECT name, template_id FROM groups WHERE template_id<>0 ORDER BY sort, id'):
                _k = int(_gr['template_id'] or 0)
                if _k:
                    _uc_map.setdefault(_k, []).append(str(_gr['name'] or ''))
        except Exception:
            _uc_map = {}
        _tcards = []
        for t in tpls:
            _tid_i = int(t['id'])
            try:
                _tj = json.loads(t['json'] or '{}')
            except Exception:
                _tj = {}
            if not isinstance(_tj, dict):
                _tj = {}
            def _cv(k, _j=_tj):
                v = _j.get(k)
                if v in (None, ''):
                    v = _base_d.get(k)
                return '' if v is None else str(v)
            _rt = _cv('rtmp') or '继承全局默认（未设置推流地址）'
            _res = '%s×%s' % (_cv('width') or '—', _cv('height') or '—')
            _br = _cv('bitrate_kbps') or '—'
            _fps = _cv('fps') or '—'
            _gs = '、'.join(x for x in _uc_map.get(_tid_i, []) if x) or '未绑定分组'
            _q = lambda v: html.escape(str(v or ''), quote=True)
            _tcards.append(
                '<label class="dtc-card"><input type="radio" class="dtc-radio" name="template_id" form="apply" value="%d" required '
                'data-name="%s" data-rtmp="%s" data-res="%s" data-br="%s" data-fps="%s" data-groups="%s">'
                '<span class="dtc-body"><span class="dtc-title">%s</span><span class="dtc-rtmp">%s</span>'
                '<span class="dtc-params">%s · %s kbps · %s fps</span><span class="dtc-groups">绑定分组：%s</span></span></label>'
                % (_tid_i, _q(t['name']), _q(_rt), _q(_res), _q(_br), _q(_fps), _q(_gs),
                   _q(t['name']), _q(_rt), _q(_res), _q(_br), _q(_fps), _q(_gs)))
        tpl_cards = ''.join(_tcards)
        dcount = q("SELECT COUNT(*) c FROM devices WHERE approved=1", one=True)["c"]
        body = tpl("dispatch.html", {"USERMENU": self.umenu(u), "NAV": self.nav_html(u["role"], "/dispatch"),
                                     "CSRF": u["csrf"], "BANNER": banner,
                                     "TCOUNT": str(len(tpls)), "DCOUNT": str(dcount), "TOTAL": str(total),
                                     "TPLOPTS": tplopts, "TPLWARN": tplwarn, "TPL_CARDS": tpl_cards,
                                     "GCHECKS": "".join(gchecks), "TPLROWS": "".join(trows),
                                     "DROWS": "".join(dtrs), "PAGER": pager,
                                     "FQ": html.escape(kw), "FGROUP_OPTS": "".join(fopts), "ST_OPTS": st_opts,
                                     "FSUM": html.escape(fsum),
                                     "HQ": html.escape(kw), "HFGROUP": str(fgroup), "HST": html.escape(st),
                                     "HPAGE": str(page)})
        return self._send(200, body)

    def page_groups(self):
        u = self.require("view")
        if not u:
            return
        csrf = u["csrf"]
        glist = self.group_list()
        grouped = sum(int(g["cnt"] or 0) for g in glist)
        try:
            ungrouped = q("SELECT COUNT(*) c FROM devices WHERE approved=1 AND group_id NOT IN (SELECT id FROM groups)", one=True)["c"]
        except Exception:
            ungrouped = 0
        can_dispatch = "dispatch" in PERM.get(u["role"], set())
        dis = "" if can_dispatch else " disabled"
        rows = []
        total = len(glist)
        tlist = self.template_list()  # 只查一次，循环内复用（原先每张卡片 template_opts 都重查一遍）
        for gi, g in enumerate(glist):
            gid = int(g["id"])
            cnt = int(g["cnt"] or 0)
            gname = html.escape(str(g["name"]))
            gnote = html.escape(str(g["note"] or ""))
            sel = self.template_opts(g["template_id"] or 0, tlist)
            up_cls = "mini off" if gi == 0 else "mini"
            dn_cls = "mini off" if gi == total - 1 else "mini"
            up_off = ' disabled aria-disabled="true"' if gi == 0 else ""
            dn_off = ' disabled aria-disabled="true"' if gi == total - 1 else ""
            up_dis = up_off or dis
            dn_dis = dn_off or dis
            rows.append(
                f'<article class="gcard" id="grp-{gid}">'
                '<form class="gc-form" method="post" action="/groups/save">'
                f'<input type="hidden" name="csrf" value="{csrf}">'
                f'<input type="hidden" name="id" value="{gid}">'
                '<div class="gc-head">'
                f'<span class="gc-no" title="分组 ID">#{gid}</span>'
                f'<div class="f"><label for="gn-{gid}">分组名</label>'
                f'<input id="gn-{gid}" type="text" name="name" value="{gname}" maxlength="32" autocomplete="off"{dis}></div>'
                f'<div class="f"><label for="gt-{gid}">备注</label>'
                f'<input id="gt-{gid}" type="text" name="note" value="{gnote}" maxlength="80" placeholder="可选" autocomplete="off"{dis}></div>'
                f'<span class="gc-cnt{" zero" if not cnt else ""}" title="组内已认证设备数"><b>{cnt}</b><span>台已认证</span></span>'
                '</div>'
                '<div class="gc-ops">'
                f'<div class="f gc-tpl"><label for="gtpl-{gid}">默认模板</label>'
                f'<select id="gtpl-{gid}" name="template_id"{dis}>{sel}</select></div>'
                f'<button class="mini primary"{dis}>保存</button>'
                '<span class="gc-hint">一次保存名称 / 备注 / 默认模板；<b>模板有变更时会先确认并清除组内全部单设备覆盖</b>（与下发页一致），模板未变则不清。</span>'
                '</div></form>'
                '<div class="gc-foot">'
                '<div class="gc-acts">'
                '<form class="gc-mv" method="post" action="/groups/move">'
                f'<input type="hidden" name="csrf" value="{csrf}">'
                f'<input type="hidden" name="id" value="{gid}">'
                '<input type="hidden" name="dir" value="up">'
                f'<button class="{up_cls}" type="submit" title="上移" aria-label="上移分组：{gname}"{up_dis}>▲</button>'
                '</form>'
                '<form class="gc-mv" method="post" action="/groups/move">'
                f'<input type="hidden" name="csrf" value="{csrf}">'
                f'<input type="hidden" name="id" value="{gid}">'
                '<input type="hidden" name="dir" value="down">'
                f'<button class="{dn_cls}" type="submit" title="下移" aria-label="下移分组：{gname}"{dn_dis}>▼</button>'
                '</form>'
                '<form class="gc-del" method="post" action="/groups/delete">'
                f'<input type="hidden" name="csrf" value="{csrf}">'
                f'<input type="hidden" name="id" value="{gid}">'
                f'<button class="mini bad" title="删除分组：组内设备变为未分组，不删设备" aria-label="删除分组：{gname}"{dis}>删除</button>'
                '</form>'
                '<div class="gc-links">'
                f'<a href="/devices?fgroup={gid}" title="在设备页只看这个分组的设备">查看设备 →</a>'
                f'<a href="/?g={gid}" title="在概览页只看这个分组">看板 →</a>'
                '</div>'
                '</div>'
                '</div></article>'
            )
        if not rows:
            rows.append(
                '<div class="empty">'
                '<div class="em-ico"><svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
                'stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round">'
                '<path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/>'
                '<path d="M22 21v-2a4 4 0 0 0-3-3.87"/><path d="M16 3.13a4 4 0 0 1 0 7.75"/></svg></div>'
                '<div class="em-b">还没有分组</div>'
                '<p>分组把设备按区域 / 班组归类：给组指定一套默认模板，组内设备心跳时就会按模板下发。'
                '先建一个组，再到「设备」页把设备归进来。</p>'
                '<p class="dim2">没分组也没关系——所有设备会沿用「模板」页的全局默认（兜底）。</p>'
                + ('<p class="em-act"><a class="btnlink" href="#newgroup">去新建第一个分组 →</a></p>'
                   if can_dispatch else '<p class="em-act dim">只读角色：不能新建分组</p>')
                + '</div>'
            )
        _pq = parse_qs(urlparse(self.path).query)
        info = (_pq.get("info") or [""])[0].strip()[:200]
        err = (_pq.get("err") or [""])[0].strip()[:200]
        if err:
            banner = '<div class="flash err" role="alert">⚠ %s</div>' % html.escape(err)
        elif info:
            banner = '<div class="flash">✓ %s</div>' % html.escape(info)
        else:
            banner = ""
        if not can_dispatch:
            banner += '<div class="flash ro">只读角色：可查看分组，不能修改。</div>'
        newgroup_html = ""
        if can_dispatch:
            newgroup_html = (
                '<div class="card" id="newgroup"><h2>新建分组</h2><div class="pad">'
                '<form method="post" action="/groups/save">'
                '<input type="hidden" name="csrf" value="' + csrf + '"><input type="hidden" name="id" value="0">'
                '<div class="f" style="margin-bottom:10px"><label for="ng-name">分组名</label>'
                '<input id="ng-name" type="text" name="name" placeholder="例如：华东仓 / 货架区 / 门口" maxlength="32" autocomplete="off"></div>'
                '<div class="f" style="margin-bottom:10px"><label for="ng-note">备注</label>'
                '<input id="ng-note" type="text" name="note" placeholder="可选" maxlength="80" autocomplete="off"></div>'
                '<button class="primary full">创建分组</button>'
                '</form>'
                '<div class="hint" style="margin-top:8px">分组名唯一，最多 32 字；创建后到左侧列表里给它设置默认模板。</div>'
                '</div></div>'
            )
        body = tpl("groups.html", {
            "USERMENU": self.umenu(u), "NAV": self.nav_html(u["role"], "/groups"),
            "BANNER": banner, "ROWS": "".join(rows),
            "NEWGROUP": newgroup_html,
            "GCOUNT": str(len(glist)), "DEV_GROUPED": str(grouped), "DEV_UNGROUPED": str(ungrouped),
        })
        return self._send(200, body)

    def page_templates(self):
        u = self.require("view")
        if not u:
            return
        csrf = u["csrf"]
        tlist = self.template_list()
        rows = []
        n_rtmp = 0
        can_dispatch = "dispatch" in PERM.get(u["role"], set())
        dis = "" if can_dispatch else " disabled"
        base_d = self.base_full()

        # 模板 -> 使用它的分组名（按分组排序展示）
        use_map = {}
        try:
            for gr in q("SELECT id, name, template_id FROM groups WHERE template_id<>0 ORDER BY sort, id"):
                try:
                    k = int(gr["template_id"] or 0)
                except Exception:
                    k = 0
                if k:
                    use_map.setdefault(k, []).append(str(gr["name"]))
        except Exception:
            use_map = {}

        def esc(v):
            return html.escape(str(v if v is not None else ""))

        def _jb(v):
            # 与 cfg_for 的「空串 / None 不算覆盖」一致；兼容旧模板里的 true/false、1/0、"0"/"false"
            if isinstance(v, str):
                return v.strip().lower() not in ("", "0", "false", "off", "no")
            return bool(v)

        _base_rtmp = str(base_d.get("rtmp") or "")
        _ph_rtmp = ("继承：" + _base_rtmp) if _base_rtmp else "继承：全局默认（未设置）"

        def _ph(k):
            """输入框 placeholder：继承：<全局默认值>（只是提示，不会写进模板 JSON）。"""
            bv = base_d.get(k)
            if isinstance(bv, bool):
                bv = "开" if bv else "关"
            return ("继承：%s" % bv) if bv not in (None, "") else "继承：全局默认（未设置）"

        def sw3(name, label, cur, dis=""):
            """三态开关：''=继承（回退全局默认）/ '1'=开 / '0'=关。"""
            dflt = _jb(base_d.get(name))
            opts = [("", "继承（全局默认：%s）" % ("开" if dflt else "关")),
                    ("1", "开"), ("0", "关")]
            oh = "".join('<option value="%s"%s>%s</option>'
                         % (v, " selected" if cur == v else "", html.escape(lab)) for v, lab in opts)
            return ('<label class="tri"><span class="tri-t">%s</span>'
                    '<select name="%s" aria-label="%s"%s>%s</select></label>'
                    % (html.escape(label), name, html.escape(label), dis, oh))

        _codec_base = "H.265" if (base_d.get("codec") or "h264") == "h265" else "H.264"

        for t in tlist:
            try:
                j = json.loads(t["json"] or "{}")
            except Exception:
                j = {}
            if not isinstance(j, dict):
                j = {}
            tid = int(t["id"])
            tname = html.escape(str(t["name"]))

            def jval(k):
                # 只回填模板 JSON 的显式值；缺失保持空，由 placeholder 说明「继承：全局默认 ...」
                v = j.get(k)
                return "" if v in (None, "") else v

            def eff(k):
                # 生效值（缺失回退 base_full），只用于顶部 badges 展示
                v = j.get(k)
                return base_d.get(k) if v in (None, "") else v

            def inh(k):
                if k in j and j.get(k) not in (None, ""):
                    return ""
                dv = base_d.get(k)
                if isinstance(dv, bool):
                    dv = "开" if dv else "关"
                return ('<span class="inh" title="模板未保存该字段，沿用全局默认（%s）">继承·全局默认</span>'
                        % esc(dv if dv not in (None, "") else "未设置"))

            def tri(k):
                # 布尔三态当前值：''=继承 / '1'=开 / '0'=关
                if k not in j or j.get(k) in (None, ""):
                    return ""
                return "1" if _jb(j.get(k)) else "0"

            t_rtmp = str(j.get("rtmp") or "")
            t_codec_raw = j.get("codec") if j.get("codec") in ("h264", "h265") else ""
            _codec_eff = t_codec_raw or (base_d.get("codec") or "h264")
            t_auto = _jb(eff("auto_start"))
            t_recon = _jb(eff("reconnect"))
            t_scre = _jb(eff("screen_off"))
            _t_auto_cur, _t_recon_cur = tri("auto_start"), tri("reconnect")
            flds = {}
            for _k in ("width", "height", "fps", "bitrate_kbps", "report_sec", "cpu_limit",
                       "temp_limit", "battery_stop", "gop"):
                flds[_k] = (esc(jval(_k)), html.escape(_ph(_k)))
            if t_rtmp:
                n_rtmp += 1

            # 被哪些分组使用
            bound_names = use_map.get(tid) or []
            if bound_names:
                use_html = ('<div class="tc-use"><span class="tc-use-n">被 %d 个分组使用</span>%s</div>'
                            % (len(bound_names), "".join(
                                '<span class="tc-use-g">%s</span>' % html.escape(n) for n in bound_names)))
            else:
                use_html = '<div class="tc-use none">未被分组使用</div>'

            # 顶部摘要 badges（只读，来自当前保存的配置；编辑区里的值才是要提交的）
            bds = [
                '<span class="bd hi">' + esc(eff("width")) + "×" + esc(eff("height")) + "</span>" + inh("width") + inh("height"),
                '<span class="bd">' + esc(eff("bitrate_kbps")) + " kbps</span>" + inh("bitrate_kbps"),
                '<span class="bd">' + esc(eff("fps")) + " fps</span>" + inh("fps"),
                '<span class="bd acc">' + ("H.265（未生效）" if _codec_eff == "h265" else "H.264") + "</span>" + inh("codec"),
                '<span class="bd">上报 ' + esc(eff("report_sec")) + "s</span>" + inh("report_sec"),
                '<span class="bd">GOP ' + esc(eff("gop")) + "</span>" + inh("gop"),
                '<span class="bd mut">CPU 告警 ≥' + esc(eff("cpu_limit")) + "%</span>" + inh("cpu_limit"),
                '<span class="bd mut">温度告警 ≥' + esc(eff("temp_limit")) + "°C</span>" + inh("temp_limit"),
                '<span class="bd mut">低电停推 <' + esc(eff("battery_stop")) + "%</span>" + inh("battery_stop"),
            ]
            if t_rtmp:
                bds.append('<span class="bd uri" title="' + esc(t_rtmp) + '">' + esc(t_rtmp) + "</span>")
            else:
                bds.append('<span class="bd mut">推流 · 继承全局默认</span>' + inh("rtmp"))
            bds.append(('<span class="bd ok">自动起流</span>' if t_auto else '<span class="bd off">自动起流 关</span>') + inh("auto_start"))
            bds.append(('<span class="bd ok">断流重连</span>' if t_recon else '<span class="bd off">断流重连 关</span>') + inh("reconnect"))
            bds.append(('<span class="bd mut">息屏推流（记录）</span>' if t_scre else '<span class="bd off">息屏推流 关</span>') + inh("screen_off"))

            # 更新时间
            ts = t["updated_at"] or 0
            age_html = ""
            if ts:
                dsec = max(0, now() - ts)
                if dsec < 60:
                    age_html = '<span class="tc-age">刚刚更新</span>'
                elif dsec < 3600:
                    age_html = '<span class="tc-age">%d 分钟前更新</span>' % (dsec // 60)
                elif dsec < 86400:
                    age_html = '<span class="tc-age">%d 小时前更新</span>' % (dsec // 3600)
                else:
                    age_html = '<span class="tc-age">%d 天前更新</span>' % (dsec // 86400)

            copts = ('<option value=""' + (" selected" if not t_codec_raw else "") + ">继承（全局默认：" + _codec_base + "）</option>"
                     + '<option value="h264"' + (" selected" if t_codec_raw == "h264" else "") + ">H.264</option>"
                     + '<option value="h265"' + (" selected" if t_codec_raw == "h265" else "") + ' disabled>H.265（APK 暂不支持）</option>')
            _scre_hidden = ""
            if "screen_off" in j and j.get("screen_off") not in (None, ""):
                _scre_hidden = ('<input type="hidden" name="screen_off" value="%s">'
                                % ("1" if _jb(j.get("screen_off")) else "0"))
            acts = (
                '<div class="tc-acts">'
                f'<a class="hlink" href="/config-history?kind=template&amp;id={tid}" '
                'title="查看该模板的历史版本、字段差异，并可回滚到旧版本">历史</a>'
            )
            if can_dispatch:
                acts += (
                    '<form class="tc-dup" method="post" action="/templates/duplicate">'
                    f'<input type="hidden" name="csrf" value="{csrf}">'
                    f'<input type="hidden" name="id" value="{tid}">'
                    '<button class="mini" title="复制一份此模板：新模板不绑定任何分组">另存副本</button>'
                    '</form>'
                    '<form class="tc-del" method="post" action="/templates/delete">'
                    f'<input type="hidden" name="csrf" value="{csrf}">'
                    f'<input type="hidden" name="id" value="{tid}">'
                    '<button class="mini bad" title="删除模板：绑定它的分组回退全局默认">删除</button>'
                    '</form>'
                )
            acts += '</div>'
            save_btn = '<button class="primary">保存修改</button>' if can_dispatch else '<span class="hint">只读角色：仅可查看模板</span>'

            rows.append(
                f'<article class="tcard" id="tpl-{tid}">'
                '<div class="tc-head">'
                f'<span class="tc-no" title="模板 ID">#{tid}</span>'
                f'<label class="tc-nmlb" for="tn-{tid}">模板名</label>'
                f'<input class="tc-nm" id="tn-{tid}" type="text" name="name" value="{tname}" form="tf-{tid}" '
                f'maxlength="32" autocomplete="off"{dis}>'
                + age_html +
                acts +
                '</div>'
                + use_html +
                '<div class="tc-badges">' + "".join(bds) + '</div>'
                f'<details class="tc-editfold"><summary class="tc-edit-sum">编辑参数</summary><form class="tc-form" id="tf-{tid}" method="post" action="/templates/save">'
                f'<input type="hidden" name="csrf" value="{csrf}">'
                f'<input type="hidden" name="id" value="{tid}">'
                + _scre_hidden +
                '<div class="fgrid">'
                f'<div class="f g12"><label for="tr-{tid}">推流地址 '
                '<span class="lbh">支持 {device_id} / {name} 占位（优先替换成 ADB 序列号）· 留空沿用全局默认</span></label>'
                f'<input id="tr-{tid}" type="text" name="rtmp" value="{esc(t_rtmp)}" placeholder="{html.escape(_ph_rtmp)}" '
                f'autocomplete="off"{dis}></div>'
                f'<div class="f g2"><label for="tw-{tid}">宽</label>'
                f'<input id="tw-{tid}" type="text" name="width" value="{flds["width"][0]}" placeholder="{flds["width"][1]}" inputmode="numeric" pattern="[0-9]*" maxlength="8" autocomplete="off"{dis}>{inh("width")}</div>'
                f'<div class="f g2"><label for="th-{tid}">高</label>'
                f'<input id="th-{tid}" type="text" name="height" value="{flds["height"][0]}" placeholder="{flds["height"][1]}" inputmode="numeric" pattern="[0-9]*" maxlength="8" autocomplete="off"{dis}>{inh("height")}</div>'
                f'<div class="f g2"><label for="tfps-{tid}">帧率 fps</label>'
                f'<input id="tfps-{tid}" type="text" name="fps" value="{flds["fps"][0]}" placeholder="{flds["fps"][1]}" inputmode="numeric" pattern="[0-9]*" maxlength="8" autocomplete="off"{dis}>{inh("fps")}</div>'
                f'<div class="f g3"><label for="tbr-{tid}">码率 kbps</label>'
                f'<input id="tbr-{tid}" type="text" name="bitrate_kbps" value="{flds["bitrate_kbps"][0]}" placeholder="{flds["bitrate_kbps"][1]}" inputmode="numeric" pattern="[0-9]*" maxlength="8" autocomplete="off"{dis}>{inh("bitrate_kbps")}</div>'
                f'<div class="f g3"><label for="trep-{tid}">上报间隔 秒</label>'
                f'<input id="trep-{tid}" type="text" name="report_sec" value="{flds["report_sec"][0]}" placeholder="{flds["report_sec"][1]}" inputmode="numeric" pattern="[0-9]*" maxlength="8" autocomplete="off"{dis}>{inh("report_sec")}</div>'
                f'<div class="f g2"><label for="tcpu-{tid}">CPU 上限 %</label>'
                f'<input id="tcpu-{tid}" type="text" name="cpu_limit" value="{flds["cpu_limit"][0]}" placeholder="{flds["cpu_limit"][1]}" inputmode="numeric" pattern="[0-9]*" maxlength="8" autocomplete="off"{dis}>{inh("cpu_limit")}</div>'
                f'<div class="f g2"><label for="ttemp-{tid}">温度上限 °C</label>'
                f'<input id="ttemp-{tid}" type="text" name="temp_limit" value="{flds["temp_limit"][0]}" placeholder="{flds["temp_limit"][1]}" inputmode="numeric" pattern="[0-9]*" maxlength="8" autocomplete="off"{dis}>{inh("temp_limit")}</div>'
                f'<div class="f g2"><label for="tbat-{tid}">低电量停推 %</label>'
                f'<input id="tbat-{tid}" type="text" name="battery_stop" value="{flds["battery_stop"][0]}" placeholder="{flds["battery_stop"][1]}" inputmode="numeric" pattern="[0-9]*" maxlength="8" autocomplete="off"{dis}>{inh("battery_stop")}</div>'
                f'<div class="f g3"><label for="tcodec-{tid}">编码</label>'
                f'<select id="tcodec-{tid}" name="codec"{dis}>{copts}</select></div>'
                f'<div class="f g3"><label for="tgop-{tid}">关键帧间隔</label>'
                f'<input id="tgop-{tid}" type="text" name="gop" value="{flds["gop"][0]}" placeholder="{flds["gop"][1]}" inputmode="numeric" pattern="[0-9]*" maxlength="8" autocomplete="off"{dis}>{inh("gop")}</div>'
                '<fieldset class="f g12 swset"><legend class="flb">开关</legend><div class="swrow">'
                + sw3("auto_start", "开播自动起流", _t_auto_cur, dis)
                + sw3("reconnect", "断流自动重连", _t_recon_cur, dis)
                + '<label class="sw" title="APK 尚未读取该字段，仅保存记录（disabled 控件不提交，值由 hidden 记录）"><input type="checkbox" name="screen_off"'
                + (" checked" if t_scre else "") + ' disabled><span class="sw-t">息屏继续推流（APK 暂不支持）</span></label>' +
                '</div></fieldset>'
                '</div>'
                '<div class="tc-foot"><span class="hint">保存后，绑定此模板的分组设备下次心跳生效。</span>'
                + save_btn + '</div>'
                '</form></details></article>'
            )
        if not rows:
            rows.append(
                '<div class="empty">'
                '<div class="em-ico"><svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
                'stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round">'
                '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M3 9h18"/><path d="M8 14h8"/>'
                '<path d="M8 17h5"/></svg></div>'
                '<div class="em-b">还没有模板</div>'
                '<p>模板是一套推流地址 + 画质 + 负载保护参数。建好后到「分组」页把它设为某个分组的默认模板，'
                '组内设备下次心跳即按模板下发。</p>'
                '<p class="dim2">不建也能用：没绑模板的分组，设备沿用右侧「全局默认（兜底）」。</p>'
                + ('<p class="em-act"><a class="btnlink" href="#newtpl">去右侧新建第一个模板 →</a></p>'
                   if can_dispatch else '<p class="em-act dim">只读角色：不能新建模板</p>')
                + '</div>'
            )
        try:
            bound = q("SELECT COUNT(*) c FROM groups WHERE template_id<>0", one=True)["c"]
        except Exception:
            bound = 0
        d = base_d
        defsum = "%s×%s · %s kbps · %s fps" % (
            d.get("width"), d.get("height"), d.get("bitrate_kbps"), d.get("fps"))
        _pq = parse_qs(urlparse(self.path).query)
        info = (_pq.get("info") or [""])[0].strip()[:200]
        err = (_pq.get("err") or [""])[0].strip()[:200]
        if err:
            banner = '<div class="flash err" role="alert">⚠ %s</div>' % html.escape(err)
        elif info:
            banner = '<div class="flash">✓ %s</div>' % html.escape(info)
        else:
            banner = ""
        if not can_dispatch:
            banner += '<div class="flash ro">只读角色：可查看模板，不能修改。</div>'
        _gopts_tpl = ''.join('<option value="%d">%s（%d 台）</option>' % (int(g['id']), esc(g['name']), int(g['cnt'] or 0)) for g in self.group_list())
        _diff_keys = ['rtmp', 'width', 'height', 'fps', 'bitrate_kbps', 'codec', 'gop', 'report_sec',
                      'cpu_limit', 'temp_limit', 'battery_stop', 'auto_start', 'reconnect', 'screen_off']
        def _only_known(d0):
            return {k: d0[k] for k in _diff_keys if isinstance(d0, dict) and d0.get(k) is not None}
        _diff_arr = [{'id': 0, 'name': '全局默认（兜底）', 'groups': [], 'cfg': _only_known(base_d), 'eff': _only_known(base_d)}]
        for _t in tlist:
            try:
                _jj = json.loads(_t['json'] or '{}')
            except Exception:
                _jj = {}
            if not isinstance(_jj, dict):
                _jj = {}
            _eff_d = dict(base_d)
            _eff_d.update({k: v for k, v in _jj.items() if v not in (None, '')})
            _diff_arr.append({'id': int(_t['id']), 'name': str(_t['name'] or ''),
                              'groups': list(use_map.get(int(_t['id'])) or []),
                              'cfg': _only_known(_jj), 'eff': _only_known(_eff_d)})
        _diff_json = json.dumps(_diff_arr, ensure_ascii=False).replace('<', '\\u003c').replace('>', '\\u003e').replace('&', '\\u0026')
        body = tpl("templates.html", {
            "GROUP_OPTS": _gopts_tpl, "DIS": dis, "TPL_DIFF_JSON": _diff_json,
            "USERMENU": self.umenu(u), "NAV": self.nav_html(u["role"], "/templates"),
            "CSRF": csrf, "BANNER": banner, "ROWS": "".join(rows),
            "NEWTPL_HIDE": "" if can_dispatch else " hidden",
            "GDEF_HIDE": "" if can_dispatch else " hidden",
            "TCOUNT": str(len(tlist)), "BOUND": str(bound), "RTMPCNT": str(n_rtmp),
            "DEFSUM": html.escape(defsum),
            "D_RTMP": html.escape(str(d.get("rtmp") or "")), "D_W": str(d.get("width")),
            "D_H": str(d.get("height")), "D_FPS": str(d.get("fps")), "D_BR": str(d.get("bitrate_kbps")),
            "D_REPORT": str(d.get("report_sec")), "D_CPU": str(d.get("cpu_limit")),
            "D_TEMP": str(d.get("temp_limit")), "D_BAT": str(d.get("battery_stop")),
            "D_GOP": str(d.get("gop")),
            "D_C_H264": " selected" if (d.get("codec") or "h264") == "h264" else "",
            "D_C_H265": " selected" if d.get("codec") == "h265" else "",
            "D_AUTO": " checked" if d.get("auto_start") else "",
            "D_RECONN": " checked" if d.get("reconnect") else "",
            "D_SCROFF": " checked" if d.get("screen_off") else "",
            "D_SCROFF_HIDDEN": ('<input type="hidden" name="screen_off" value="1">' if d.get("screen_off") else ""),
            "D_CODEC_NAME": _codec_base,
            "NAUTO": sw3("auto_start", "开播自动起流", ""),
            "NRECONN": sw3("reconnect", "断流自动重连", ""),
            "NPH_RTMP": html.escape(_ph_rtmp),
            "NPH_W": html.escape(_ph("width")), "NPH_H": html.escape(_ph("height")),
            "NPH_FPS": html.escape(_ph("fps")), "NPH_BR": html.escape(_ph("bitrate_kbps")),
            "NPH_REPORT": html.escape(_ph("report_sec")), "NPH_CPU": html.escape(_ph("cpu_limit")),
            "NPH_TEMP": html.escape(_ph("temp_limit")), "NPH_BAT": html.escape(_ph("battery_stop")),
            "NPH_GOP": html.escape(_ph("gop")),
        })
        return self._send(200, body)

    def page_config_history(self):
        """GET /config-history?kind=template&id=<tid> 或 kind=global：版本快照 + 字段差异 + 回滚入口。"""
        u = self.require("view")
        if not u:
            return
        qs = parse_qs(urlparse(self.path).query)
        kind = (qs.get("kind") or ["template"])[0].strip().lower()
        if kind not in ("template", "global"):
            kind = "template"
        can_rollback = "dispatch" in PERM.get(u["role"], set())
        csrf = u["csrf"]
        info = (qs.get("info") or [""])[0].strip()[:200]
        err = (qs.get("err") or [""])[0].strip()[:200]
        if err:
            banner = '<div class="flash err" role="alert">⚠ %s</div>' % html.escape(err)
        elif info:
            banner = '<div class="flash">✓ %s</div>' % html.escape(info)
        else:
            banner = ""
        if not can_rollback:
            banner += '<div class="flash ro">只读角色：可查看配置历史，不能回滚。</div>'

        def esc(v):
            return html.escape(str(v if v is not None else ""))

        ref = ""
        cur_name = ""
        t = None
        cur_ts = 0
        if kind == "template":
            try:
                tid = int((qs.get("id") or ["0"])[0] or 0)
            except Exception:
                tid = 0
            t = q("SELECT id, name, json, updated_at FROM templates WHERE id=?", (tid,), one=True) if tid > 0 else None
            ref = str(tid)
            if tid > 0:
                hist = q("SELECT * FROM config_history WHERE kind='template' AND ref_id=? "
                         "ORDER BY ts DESC, id DESC LIMIT 200", (ref,))
            else:
                hist = []
        else:
            hist = q("SELECT * FROM config_history WHERE kind='global' AND ref_id='' "
                     "ORDER BY ts DESC, id DESC LIMIT 200")
        cur_name = str(t["name"] or "") if t else ""
        cur_json = (t["json"] if t else self.setting("device_base")) or "{}"
        if kind == "template":
            cur_ts = int(t["updated_at"] or 0) if t else 0
            # 以各历史行自身的名称与 ref_id 为锚点；不回退到当前模板名，也不因模板改名/删除丢弃快照。
            snap_name = config_history_label(hist[0], cur_name) if hist else ""
            if tid <= 0:
                head_title = "配置历史 · 无有效模板引用"
                kind_label = "无有效模板引用"
            elif snap_name:
                head_title = "配置历史 · 历史「%s」" % snap_name
                kind_label = "模板 #%d（ref_id %s）" % (tid, ref)
            else:
                head_title = "配置历史 · 模板 #%d" % tid
                kind_label = "模板 #%d（ref_id %s）" % (tid, ref)
            if t:
                cur_state = "当前模板仍存在；快照名称保留各次保存时的历史名称"
            elif hist:
                cur_state = "当前模板不存在或已删除；仅保留历史快照，不可回滚或对比当前配置"
            else:
                cur_state = "当前模板不存在或已删除；没有与 #%d 关联的历史快照" % tid
            back_url = ("/templates#tpl-%d" % tid) if t else "/templates"
        else:
            head_title = "配置历史 · 全局默认"
            kind_label = "全局默认"
            cur_state = "当前全局默认配置"
            back_url = "/templates"
            _g = q("SELECT MAX(ts) AS ts FROM config_history WHERE kind='global'", one=True)
            cur_ts = int((_g["ts"] if _g else None) or 0)
        cur_obj = _cfg_json_obj(cur_json)

        def _summ(o):
            parts = []
            parts.append("rtmp=" + (str(o.get("rtmp")) if o.get("rtmp") not in (None, "") else "（继承/空）"))
            if "width" in o or "height" in o:
                parts.append("%s×%s" % (o.get("width", "继承"), o.get("height", "继承")))
            for k, lab in (("bitrate_kbps", "kbps"), ("fps", "fps"), ("gop", "gop"), ("codec", "codec"),
                           ("report_sec", "上报s"), ("audio_rate", "audio_rate"),
                           ("audio_kbps", "audio_kbps"), ("orient", "orient")):
                if k in o:
                    parts.append("%s=%s" % (lab, o.get(k)))
            for k, lab in (("auto_start", "自动起流"), ("reconnect", "重连"), ("screen_off", "息屏")):
                if k in o:
                    parts.append(lab + ("开" if o.get(k) else "关"))
            return " · ".join(parts) if parts else "（空配置）"

        hrows = []
        for h in hist:
            snap_name = config_history_label(h, cur_name if kind == "template" else "")
            hs = _cfg_norm_dict(_cfg_json_obj(h["json"]))
            ds = _cfg_diff(hs, cur_obj) if (kind == "global" or t) else []
            hts = int(h["ts"] or 0)
            tstr = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(hts)) if hts else "—"
            if kind == "template" and not t:
                dhtml = '<span class="dim">目标模板已删除或不存在，无法对比当前配置</span>'
            elif ds:
                dhtml = "".join(
                    '<div class="df"><span class="dk">%s</span><span class="do">%s</span>'
                    '<span class="ar" aria-hidden="true">→</span><span class="dn">%s</span></div>'
                    % (html.escape(k), html.escape(_cfg_fmt(a, 80)), html.escape(_cfg_fmt(b, 80)))
                    for k, a, b in ds[:40])
                if len(ds) > 40:
                    dhtml += '<div class="dim">… 等共 %d 个字段不同</div>' % len(ds)
                dhtml = '<div class="diffs">' + dhtml + '</div>'
            else:
                dhtml = '<span class="same">与当前配置一致</span>'
            if kind == "template" and not t:
                op = '<span class="dim">目标模板已删除或不存在，不可回滚</span>'
            elif not can_rollback:
                op = '<span class="dim">只读角色</span>'
            elif not ds:
                op = '<span class="dim">当前即此版</span>'
            else:
                _bk = "/config-history?" + urlencode([("kind", kind)] + ([("id", ref)] if kind == "template" else []))
                op = ('<form class="rb" method="post" action="/config-history/rollback">'
                      '<input type="hidden" name="csrf" value="%s">'
                      '<input type="hidden" name="history_id" value="%d">'
                      '<input type="hidden" name="kind" value="%s">'
                      '<input type="hidden" name="ref" value="%s">'
                      '<input type="hidden" name="back" value="%s">'
                      '<button class="mini primary" title="把当前配置整体恢复为该快照的 JSON（需二次确认）">回滚到本版</button>'
                      '</form>' % (csrf, int(h["id"]), esc(kind), esc(ref), html.escape(_bk)))
            hrows.append(
                '<tr><td class="mono">#%d</td><td class="snapname">%s</td><td class="mono">%s</td><td class="mono">%s</td><td>%s</td><td class="summ">%s</td>'
                '<td>%s</td><td class="opc">%s</td></tr>'
                % (int(h["id"]), esc(snap_name), esc(h["ref_id"] or ""), html.escape(tstr), esc(h["actor"] or "—"),
                   esc(_summ(hs)), dhtml, op))
        if not hrows:
            hrows.append('<tr><td colspan="8" class="emptycell">还没有历史快照：保存模板 / 全局默认（或执行一次回滚）后，'
                         '这里会记录每次修改前后的配置，可逐字段对比并一键回滚。</td></tr>')
        cur_ts_s = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(cur_ts)) if cur_ts else "—"
        try:
            cur_pretty = json.dumps(cur_obj, ensure_ascii=False, indent=2, sort_keys=True)
        except Exception:
            cur_pretty = cur_json
        body = tpl("config_history.html", {
            "TITLE": html.escape(head_title + " · 手机集群"),
            "USERMENU": self.umenu(u),
            "NAV": self.nav_html(u["role"], "/templates"),
            "BANNER": banner,
            "HEAD_TITLE": html.escape(head_title),
            "KIND_LABEL": html.escape(kind_label),
            "CUR_NAME": html.escape(cur_name),
            "CUR_LABEL": html.escape("当前配置摘要" if t or kind == "global" else "当前配置状态"),
            "CUR_STATE": html.escape(cur_state),
            "CUR_SUMMARY": html.escape(_summ(cur_obj)),
            "CUR_TS": html.escape(cur_ts_s),
            "CUR_JSON": html.escape(cur_pretty) if t or kind == "global" else "",
            "CUR_JSON_HIDE": "" if t or kind == "global" else " hidden",
            "COUNT": str(len(hist)),
            "ROWS": "".join(hrows),
            "BACK_URL": html.escape(back_url),
        })
        return self._send(200, body)

    def do_config_history_rollback(self, form, u):
        """POST /config-history/rollback：确认页仅展示；在写锁内重读目标并校验快照，再原子回滚。"""
        if "dispatch" not in PERM.get(u["role"], set()):
            return self._send(403, "forbidden", "text/plain; charset=utf-8")
        ip = client_ip(self)
        try:
            hid = int((form.get("history_id") or ["0"])[0] or 0)
        except Exception:
            hid = 0
        kind = (form.get("kind") or [""])[0].strip().lower()
        ref = (form.get("ref") or [""])[0].strip()[:64]
        if kind not in ("template", "global"):
            return self.redirect("/templates?err=" + quote("无效的历史类型"))
        ref = ref if kind == "template" else ""
        hback = "/config-history?" + urlencode([("kind", kind)] + ([("id", ref)] if kind == "template" else []))
        back = self._confirm_back(form, hback, ("/config-history", "/templates", "/"))
        if kind == "template":
            try:
                tid = int(ref)
            except Exception:
                tid = 0
        con = _db_raw_connect()
        con.row_factory = sqlite3.Row
        err = None
        try:
            con.execute("PRAGMA busy_timeout=5000")
            con.execute("PRAGMA synchronous=NORMAL")
            con.execute("BEGIN IMMEDIATE")
            # 确认页到提交之间，快照可能被保存/回滚裁剪，模板也可能被删改；写锁内重读并验证，不能用旧页数据。
            h = con.execute("SELECT * FROM config_history WHERE id=? AND kind=? AND ref_id=?",
                            (hid, kind, ref)).fetchone()
            t = None
            if kind == "template":
                t = con.execute("SELECT id, name, json FROM templates WHERE id=?", (tid,)).fetchone() if tid > 0 else None
            if not h:
                err = "历史快照 #%d 不存在（可能已被删除或裁剪），未执行回滚" % hid
            elif kind == "template" and not t:
                err = "模板 #%d 不存在（可能已被删除），无法回滚；历史快照 #%d 仍保留" % (tid, hid)
            else:
                try:
                    hraw = json.loads(h["json"] or "{}")
                except Exception:
                    hraw = None
                if not isinstance(hraw, dict):
                    err = "历史快照 #%d 内容不是合法 JSON 对象，未执行回滚" % hid
            if err:
                con.execute("ROLLBACK")
            else:
                hobj = _cfg_norm_dict(hraw)
                hjs = json.dumps(hobj, ensure_ascii=False)
                _hts = int(h["ts"] or 0)
                _htxt = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(_hts)) if _hts else "—"
                if kind == "template":
                    old_js = t["json"] or "{}"
                    tname = str(t["name"] or ("#" + str(tid)))
                    if _cfg_json_clean(_cfg_json_obj(old_js)) == _cfg_json_clean(hobj):
                        con.execute("ROLLBACK")
                        return self.redirect(_with_flash(back, "info", "模板「%s」当前已是该版本配置，无需回滚" % tname))
                    con.execute("UPDATE templates SET json=?, updated_at=? WHERE id=?", (hjs, now(), tid))
                    con.execute("UPDATE devices SET cfg_version=cfg_version+1 WHERE approved=1 AND group_id IN "
                                "(SELECT id FROM groups WHERE template_id=?)", (tid,))
                    # 历史写锁内记回滚前后两份配置；任一条插入/裁剪失败则连同模板与版本一起回滚。
                    config_history_add("template", str(tid), tname, old_js, u["username"], con=con)
                    config_history_add("template", str(tid), tname, hjs, u["username"], con=con)
                    n = con.execute("SELECT COUNT(*) FROM devices WHERE approved=1 AND group_id IN "
                                    "(SELECT id FROM groups WHERE template_id=?)", (tid,)).fetchone()[0]
                else:
                    cur_js = con.execute("SELECT v FROM settings WHERE k='device_base'").fetchone()
                    cur_js = (cur_js["v"] if cur_js else "") or "{}"
                    if _cfg_json_clean(_cfg_json_obj(cur_js)) == _cfg_json_clean(hobj):
                        con.execute("ROLLBACK")
                        return self.redirect(_with_flash(back, "info", "全局默认当前已是该版本配置，无需回滚"))
                    con.execute("INSERT INTO settings(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                                ("device_base", hjs))
                    con.execute("UPDATE devices SET cfg_version=cfg_version+1 WHERE approved=1")
                    config_history_add("global", "", "全局默认", cur_js, u["username"], con=con)
                    config_history_add("global", "", "全局默认", hjs, u["username"], con=con)
                    n = con.execute("SELECT COUNT(*) FROM devices WHERE approved=1").fetchone()[0]
                con.commit()
        except Exception:
            try:
                con.execute("ROLLBACK")
            except Exception:
                pass
            raise
        finally:
            try:
                con.close()
            except Exception:
                pass
        if err:
            return self.redirect(_with_flash(back, "err", err))
        if kind == "template":
            audit(u["username"], "回滚模板配置", target=tname,
                  detail="回滚到历史 #%d（%s · %s）· %d 台设备 cfg_version+1 · 下次心跳生效"
                  % (hid, _htxt, h["actor"] or "—", n), ip=ip)
            return self.redirect(_with_flash(back, "info",
                                             "已回滚模板「%s」到历史 #%d，%d 台相关设备下次心跳生效" % (tname, hid, n)))
        audit(u["username"], "回滚全局默认", target="全局默认",
              detail="回滚到历史 #%d（%s · %s）· 全部已认证设备 %d 台 cfg_version+1 · 下次心跳生效"
              % (hid, _htxt, h["actor"] or "—", n), ip=ip)
        return self.redirect(_with_flash(back, "info",
                                         "已回滚全局默认到历史 #%d，%d 台设备下次心跳生效" % (hid, n)))

    def do_groups(self, p, form, u):
        if "dispatch" not in PERM.get(u["role"], set()):
            return self._send(403, "forbidden", "text/plain; charset=utf-8")
        ip = client_ip(self)
        if p == "/groups/save":
            gid = fint(form, "id")
            name = (form.get("name") or [""])[0].strip()[:32]
            note = (form.get("note") or [""])[0].strip()[:80]
            if not name:
                return self.redirect("/groups?err=" + quote("分组名不能为空"))
            # 合并保存：卡片同一表单同时提交 name / note / template_id。
            # 只有 template_id 相对当前值真的变了才清组内单设备覆盖（且已在确认页确认过）；模板未变不清。
            # 事务边界：重读当前 template_id、重算 clear_ov、重名预检都在 BEGIN IMMEDIATE 的写锁里完成，
            # 并发保存不会按过期 cur 判断（丢模板修改 / 白清覆盖）；重名由唯一索引 + 事务内预检双保险。
            con = _db_raw_connect()
            con.row_factory = sqlite3.Row
            cleared = 0
            tname = ""
            is_new = gid == 0
            tpl_in = False
            clear_ov = False
            try:
                con.execute("PRAGMA busy_timeout=5000")
                con.execute("PRAGMA synchronous=NORMAL")
                con.execute("BEGIN IMMEDIATE")
                dup = con.execute("SELECT id FROM groups WHERE name=? AND id!=?", (name, gid)).fetchone()
                if dup:
                    con.execute("ROLLBACK")
                    return self.redirect("/groups?err=" + quote("分组名已存在：" + name))
                if is_new:
                    _ms = con.execute("SELECT COALESCE(MAX(sort),0)+10 FROM groups").fetchone()[0]
                    con.execute("INSERT INTO groups(name,note,template_id,sort,created_at) VALUES(?,?,0,?,?)",
                                (name, note, _ms, now()))
                    con.commit()
                else:
                    g = con.execute("SELECT id, name, template_id FROM groups WHERE id=?", (gid,)).fetchone()
                    if not g:
                        con.execute("ROLLBACK")
                        return self.redirect("/groups?err=" + quote("分组不存在（可能已被删除）"))
                    cur = int(g["template_id"] or 0)
                    tpl_in = "template_id" in form
                    tid = fint(form, "template_id") if tpl_in else cur
                    t = con.execute("SELECT name FROM templates WHERE id=?", (tid,)).fetchone() if tid else None
                    if tid and not t:
                        tid = 0  # 模板不存在：不写脏 template_id，按「清除模板」处理
                    tname = (t["name"] or "") if t else ""
                    clear_ov = tpl_in and tid != cur
                    # 按目标模板直接写 template_id（未变时写回同值 = 不变）；只有真的变了才清组内覆盖
                    con.execute("UPDATE groups SET name=?, note=?, template_id=? WHERE id=?",
                                (name, note, tid, gid))
                    if clear_ov:
                        cleared = con.execute(
                            "DELETE FROM device_cfg WHERE device_id IN (SELECT device_id FROM devices WHERE group_id=?)",
                            (gid,)).rowcount or 0
                        con.execute("UPDATE devices SET cfg_version=cfg_version+1 WHERE group_id=?", (gid,))
                    con.commit()
            except sqlite3.IntegrityError:
                try:
                    con.execute("ROLLBACK")
                except Exception:
                    pass
                return self.redirect("/groups?err=" + quote("分组名已存在：" + name))
            except Exception:
                try:
                    con.execute("ROLLBACK")
                except Exception:
                    pass
                raise
            finally:
                try:
                    con.close()
                except Exception:
                    pass
            if is_new:
                audit(u["username"], "新建分组", target=name, detail=note, ip=ip)
                return self.redirect("/groups?info=" + quote("已保存分组：" + name))
            audit(u["username"], "修改分组", target=name, detail=note, ip=ip)
            if clear_ov:
                audit(u["username"], "设置分组默认模板", target=name,
                      detail=(("模板 %s · 清除 %d 条单设备覆盖" % (tname, cleared)) if tname
                              else ("清除模板 · 回退全局默认 · 清除 %d 条单设备覆盖" % cleared)), ip=ip)
                msg = (("已保存分组「%s」：默认模板设为 %s，已清除组内 %d 条单设备覆盖" % (name, tname, cleared)) if tname
                       else ("已保存分组「%s」：已清除默认模板，回退全局默认（已清除 %d 条单设备覆盖）" % (name, cleared)))
                return self.redirect("/groups?info=" + quote(msg))
            if tpl_in:
                return self.redirect("/groups?info=" + quote("已保存分组：%s（默认模板未变，未清除单设备覆盖）" % name))
            return self.redirect("/groups?info=" + quote("已保存分组：" + name))
        if p == "/groups/apply":
            # back：允许 /groups 与概览页（/ 可带 ?g=&q=&st=&sort=&dir= 等筛选），成功/失败都带回原页
            back = self._safe_back((form.get("back") or [""])[0], ("/groups", "/"), "/groups")
            gid = fint(form, "group_id")
            tid = fint(form, "template_id")
            # 读取/比较/清覆盖全部放进 BEGIN IMMEDIATE：并发改模板后不会按过期 cur 判断（该清的没清 / 不该清的清了）
            con = _db_raw_connect()
            con.row_factory = sqlite3.Row
            cleared = 0
            n = 0
            tname = ""
            gname = ""
            unchanged = False
            try:
                con.execute("PRAGMA busy_timeout=5000")
                con.execute("PRAGMA synchronous=NORMAL")
                con.execute("BEGIN IMMEDIATE")
                g = con.execute("SELECT id, name, template_id FROM groups WHERE id=?", (gid,)).fetchone()
                if not g:
                    con.execute("ROLLBACK")
                    return self.redirect(_with_flash(back, "err", "分组不存在"))
                gname = g["name"] or ""
                t = con.execute("SELECT name FROM templates WHERE id=?", (tid,)).fetchone() if tid else None
                if tid and not t:
                    tid = 0  # 模板不存在：不写脏 template_id，按「清除模板」处理
                tname = (t["name"] or "") if t else ""
                cur = int(g["template_id"] or 0)
                if tid == cur:
                    # 模板未变：跳过 DELETE，避免白白清掉组内单设备覆盖
                    n = con.execute("SELECT COUNT(*) FROM devices WHERE group_id=? AND approved=1", (gid,)).fetchone()[0]
                    unchanged = True
                    con.commit()
                else:
                    # 与下发页「应用分组默认模板」语义一致：设默认模板 + 清掉组内单设备覆盖（否则覆盖优先级更高，设备拿不到组模板）
                    con.execute("UPDATE groups SET template_id=? WHERE id=?", (tid, gid))
                    cleared = con.execute(
                        "DELETE FROM device_cfg WHERE device_id IN (SELECT device_id FROM devices WHERE group_id=?)",
                        (gid,)).rowcount
                    con.execute("UPDATE devices SET cfg_version=cfg_version+1 WHERE group_id=?", (gid,))
                    n = con.execute("SELECT COUNT(*) FROM devices WHERE group_id=? AND approved=1", (gid,)).fetchone()[0]
                    con.commit()
            except Exception:
                try:
                    con.execute("ROLLBACK")
                except Exception:
                    pass
                raise
            finally:
                try:
                    con.close()
                except Exception:
                    pass
            if not unchanged and gid > 0:
                try:
                    _gd = [r['device_id'] for r in q('SELECT device_id FROM devices WHERE group_id=? AND approved=1', (gid,))]
                    _push_fleet_sync(_gd, u['username'])
                except Exception:
                    pass
            if unchanged:
                audit(u["username"], "设置分组默认模板", target=gname,
                      detail="模板未变，未清除单设备覆盖（%d 台已认证设备）" % n, ip=ip)
                msg = "「%s」的默认模板未变（%s），未清除单设备覆盖" % (gname, (tname or "沿用全局默认"))
                return self.redirect(_with_flash(back, "info", msg))
            audit(u["username"], "设置分组默认模板", target=gname,
                  detail=(("模板 %s · %d 台设备下次心跳生效 · 清除 %d 条单设备覆盖" % (tname, n, cleared)) if tname
                          else ("清除模板 · 回退全局默认 · 清除 %d 条单设备覆盖" % cleared)), ip=ip)
            msg = (("已把「%s」的默认模板设为 %s，%d 台设备下次心跳内生效（已清除 %d 条单设备覆盖）"
                    % (gname, tname, n, cleared)) if tname
                   else ("已清除「%s」的默认模板，回退全局默认（已清除 %d 条单设备覆盖）" % (gname, cleared)))
            return self.redirect(_with_flash(back, "info", msg))
        if p == "/groups/delete":
            gid = fint(form, "id")
            g = q("SELECT name FROM groups WHERE id=?", (gid,), one=True)
            if not g:
                return self.redirect("/groups?err=" + quote("分组不存在"))
            # 单连接单事务：设备转未分组 + 删除分组要么全成、要么全不成，避免半写状态
            con = _db_raw_connect()
            try:
                con.execute("PRAGMA busy_timeout=5000")
                con.execute("PRAGMA synchronous=NORMAL")
                con.execute("BEGIN IMMEDIATE")
                n = con.execute("SELECT COUNT(*) FROM devices WHERE group_id=?", (gid,)).fetchone()[0]
                con.execute("UPDATE devices SET group_id=0, cfg_version=cfg_version+1 WHERE group_id=?", (gid,))
                con.execute("DELETE FROM groups WHERE id=?", (gid,))
                con.commit()
            except Exception:
                try:
                    con.execute("ROLLBACK")
                except Exception:
                    pass
                raise
            finally:
                try:
                    con.close()
                except Exception:
                    pass
            audit(u["username"], "删除分组", target=g["name"], detail="%d 台设备变为未分组" % n, ip=ip)
            return self.redirect("/groups?info=" + quote("已删除分组 %s（%d 台设备转为未分组）" % (g["name"], n)))
        if p == "/groups/move":
            direction = (form.get("dir") or [""])[0].strip()
            if direction not in ("up", "down"):
                return self.redirect("/groups?err=" + quote("无效的排序方向"))
            try:
                gid = fint(form, "id")
            except Exception:
                gid = 0
            g = q("SELECT name FROM groups WHERE id=?", (gid,), one=True)
            if not g:
                return self.redirect("/groups?err=" + quote("分组不存在"))
            ids = [int(r["id"]) for r in q("SELECT id FROM groups ORDER BY sort, id")]
            if gid not in ids:
                return self.redirect("/groups?err=" + quote("分组不存在"))
            i = ids.index(gid)
            j = i - 1 if direction == "up" else i + 1
            word = "上移" if direction == "up" else "下移"
            if not (0 <= j < len(ids)):
                return self.redirect("/groups?err=" + quote("已在%s，无需%s" % ("首位" if direction == "up" else "末尾", word)))
            ids[i], ids[j] = ids[j], ids[i]
            # 单连接单事务 + executemany：一次提交全部新顺序，失败整体回滚
            con = _db_raw_connect()
            try:
                con.execute("PRAGMA busy_timeout=5000")
                con.execute("PRAGMA synchronous=NORMAL")
                con.execute("BEGIN IMMEDIATE")
                con.executemany("UPDATE groups SET sort=? WHERE id=?",
                                [((k + 1) * 10, gx) for k, gx in enumerate(ids)])
                con.commit()
            except Exception:
                try:
                    con.execute("ROLLBACK")
                except Exception:
                    pass
                raise
            finally:
                try:
                    con.close()
                except Exception:
                    pass
            audit(u["username"], "调整分组顺序", target=g["name"], detail=word, ip=ip)
            return self.redirect("/groups?info=" + quote("已%s分组：%s" % (word, g["name"])))
        return self._send(404, "not found", "text/plain; charset=utf-8")

    def do_templates(self, p, form, u):
        if "dispatch" not in PERM.get(u["role"], set()):
            return self._send(403, "forbidden", "text/plain; charset=utf-8")
        ip = client_ip(self)
        if p == "/templates/default":
            _badk = self._cfg_num_error(form)
            if _badk:
                return self.redirect("/templates?err=" + quote("数字字段不合法：%s 需为 1–8 位非负整数" % _badk))
            cfg = self.form_cfg(form)
            new_js = json.dumps(cfg, ensure_ascii=False)
            old_base_js = self.setting("device_base") or ""
            # 单连接单事务：写全局默认 + 全部已认证设备 cfg_version+1 一次提交
            con = _db_raw_connect()
            try:
                con.execute("PRAGMA busy_timeout=5000")
                con.execute("PRAGMA synchronous=NORMAL")
                con.execute("BEGIN IMMEDIATE")
                con.execute("INSERT INTO settings(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                            ("device_base", new_js))
                con.execute("UPDATE devices SET cfg_version=cfg_version+1 WHERE approved=1")
                # 配置历史：旧 json 与新版不同时记旧快照 + 新快照（kind=global，ref_id 空）；与保存同事务
                if old_base_js and _cfg_json_clean(_cfg_json_obj(old_base_js)) != _cfg_json_clean(cfg):
                    config_history_add("global", "", "全局默认", old_base_js, u["username"], con=con)
                if not old_base_js or _cfg_json_clean(_cfg_json_obj(old_base_js)) != _cfg_json_clean(cfg):
                    config_history_add("global", "", "全局默认", new_js, u["username"], con=con)
                con.commit()
            except Exception:
                try:
                    con.execute("ROLLBACK")
                except Exception:
                    pass
                raise
            finally:
                try:
                    con.close()
                except Exception:
                    pass
            audit(u["username"], "修改全局默认", detail="%s · %dfps · %dkbps" % (cfg["rtmp"] or "(空)", cfg["fps"], cfg["bitrate_kbps"]), ip=ip)
            return self.redirect("/templates?info=" + quote("已保存全局默认，用全局默认的设备下次心跳生效"))
        if p == "/templates/save":
            tid = fint(form, "id")
            name = (form.get("name") or [""])[0].strip()[:32]
            if not name:
                return self.redirect("/templates?err=" + quote("模板名不能为空"))
            _badk = self._cfg_num_error(form)
            if _badk:
                return self.redirect("/templates?err=" + quote("数字字段不合法：%s 需为 1–8 位非负整数" % _badk))
            cfg = self.form_cfg_tpl(form)
            _show = dict(self.base_full())
            _show.update(cfg)
            js = json.dumps(cfg, ensure_ascii=False)
            # 单连接单事务：模板改动 + 已认证设备 bump + 配置历史写入（含裁剪）一起提交/回滚。
            # 历史 name 记操作时的模板名：旧快照记旧名（旧名缺失回退新名），新快照记新名。
            con = _db_raw_connect()
            con.row_factory = sqlite3.Row
            try:
                con.execute("PRAGMA busy_timeout=5000")
                con.execute("PRAGMA synchronous=NORMAL")
                con.execute("BEGIN IMMEDIATE")
                if con.execute("SELECT id FROM templates WHERE name=? AND id!=?", (name, tid)).fetchone():
                    con.execute("ROLLBACK")
                    return self.redirect("/templates?err=" + quote("模板名已存在：" + name))
                if tid:
                    old_tpl = con.execute("SELECT name, json FROM templates WHERE id=?", (tid,)).fetchone()
                    if not old_tpl:
                        con.execute("ROLLBACK")
                        return self.redirect("/templates?err=" + quote("模板不存在（可能已被删除）"))
                    con.execute("UPDATE templates SET name=?, json=?, updated_at=? WHERE id=?", (name, js, now(), tid))
                    # 只 bump 绑定到该模板的分组里已认证设备；待认证/已吊销不 bump。
                    con.execute("UPDATE devices SET cfg_version=cfg_version+1 WHERE approved=1 AND group_id IN "
                                "(SELECT id FROM groups WHERE template_id=?)", (tid,))
                    old_js = old_tpl["json"] or "{}"
                    old_name = str(old_tpl["name"] or "").strip() or name
                    if _cfg_json_clean(_cfg_json_obj(old_js)) != _cfg_json_clean(cfg):
                        config_history_add("template", str(tid), old_name, old_js, u["username"], con=con)
                        config_history_add("template", str(tid), name, js, u["username"], con=con)
                    con.commit()
                    _audit_act, _audit_target = "修改模板", name
                else:
                    cur = con.execute("INSERT INTO templates(name,json,updated_at) VALUES(?,?,?)",
                                      (name, js, now()))
                    nid = int(cur.lastrowid or 0)
                    if nid:
                        config_history_add("template", str(nid), name, js, u["username"], con=con)
                    con.commit()
                    _audit_act, _audit_target = "新建模板", name
            except sqlite3.IntegrityError:
                try:
                    con.execute("ROLLBACK")
                except Exception:
                    pass
                return self.redirect("/templates?err=" + quote("模板名已存在：" + name))
            except Exception:
                try:
                    con.execute("ROLLBACK")
                except Exception:
                    pass
                raise
            finally:
                try:
                    con.close()
                except Exception:
                    pass
            audit(u["username"], _audit_act, target=_audit_target,
                  detail="%s×%s · %dkbps · %dfps" % (_show["width"], _show["height"], _show["bitrate_kbps"], _show["fps"]), ip=ip)
            return self.redirect("/templates?info=" + quote("已保存模板：" + name))
        if p == "/templates/delete":
            tid = fint(form, "id")
            t = q("SELECT name FROM templates WHERE id=?", (tid,), one=True)
            # 单连接单事务：解绑分组 + bump 组内已认证设备（approved=1）+ 删除模板，要么全成、要么全不成
            con = _db_raw_connect()
            con.row_factory = sqlite3.Row
            try:
                con.execute("PRAGMA busy_timeout=5000")
                con.execute("PRAGMA synchronous=NORMAL")
                con.execute("BEGIN IMMEDIATE")
                t = con.execute("SELECT name FROM templates WHERE id=?", (tid,)).fetchone()
                if not t:
                    con.execute("ROLLBACK")
                    return self.redirect("/templates?err=" + quote("模板不存在"))
                gids = [int(r[0]) for r in con.execute("SELECT id FROM groups WHERE template_id=?", (tid,))]
                n = len(gids)
                con.execute("UPDATE groups SET template_id=0 WHERE template_id=?", (tid,))
                if gids:
                    con.execute("UPDATE devices SET cfg_version=cfg_version+1 WHERE approved=1 AND group_id IN (%s)"
                                % ",".join("?" * len(gids)), gids)
                con.execute("DELETE FROM templates WHERE id=?", (tid,))
                con.commit()
            except Exception:
                try:
                    con.execute("ROLLBACK")
                except Exception:
                    pass
                raise
            finally:
                try:
                    con.close()
                except Exception:
                    pass
            audit(u["username"], "删除模板", target=t["name"], detail="%d 个分组回退全局默认" % n, ip=ip)
            return self.redirect("/templates?info=" + quote("已删除模板 %s" % t["name"]))
        if p == "/templates/duplicate":
            try:
                tid = fint(form, "id")
            except Exception:
                tid = 0
            # 单事务：读源模板快照 → 查重名 → 插入副本 → 写配置历史；源/历史缺失或失败则副本不落库。
            con = _db_raw_connect()
            con.row_factory = sqlite3.Row
            cand = ""
            src = ""
            try:
                con.execute("PRAGMA busy_timeout=5000")
                con.execute("PRAGMA synchronous=NORMAL")
                con.execute("BEGIN IMMEDIATE")
                t = con.execute("SELECT name, json FROM templates WHERE id=?", (tid,)).fetchone()
                if not t:
                    con.execute("ROLLBACK")
                    return self.redirect("/templates?err=" + quote("模板不存在"))
                src = str(t["name"] or "").strip() or "模板"
                suffix = " 副本"
                base = src[:max(1, 32 - len(suffix))].rstrip() or "模板"[:1]
                src_json = t["json"] or "{}"
                cand = (base + suffix)[:32]
                k = 2
                while con.execute("SELECT 1 FROM templates WHERE name=?", (cand,)).fetchone() and k < 10000:
                    tail = " " + str(k)
                    room = max(1, 32 - len(suffix) - len(tail))
                    cand = (base[:room].rstrip() + suffix + tail)[:32]
                    k += 1
                cur = con.execute("INSERT INTO templates(name,json,updated_at) VALUES(?,?,?)",
                                  (cand, src_json, now()))
                nid = int(cur.lastrowid or 0)
                if nid:
                    config_history_add("template", str(nid), cand, src_json, u["username"], con=con)
                con.commit()
            except Exception:
                try:
                    con.execute("ROLLBACK")
                except Exception:
                    pass
                raise
            finally:
                try:
                    con.close()
                except Exception:
                    pass
            audit(u["username"], "复制模板", target=cand, detail="来自 " + src, ip=ip)
            return self.redirect("/templates?info=" + quote("已复制模板：" + cand))
        return self._send(404, "not found", "text/plain; charset=utf-8")

    def do_devices(self, p, form, u):
        perm = "approve" if p in ("/devices/approve", "/devices/reject", "/devices/batch-approve",
                                  "/devices/group", "/devices/bulk-group", "/devices/rotate-dlkey",
                                  "/devices/purge-revoked", "/devices/bulk-note", "/devices/bulk-pos") else "token"
        if perm not in PERM.get(u["role"], set()):
            return self._send(403, "forbidden", "text/plain; charset=utf-8")
        ip = client_ip(self)
        did = (form.get("device_id") or [""])[0]
        nm = (form.get("name") or [""])[0].strip()
        note = (form.get("note") or [""])[0].strip()
        try:
            gid = fint(form, "group_id")
        except Exception:
            gid = 0
        if gid < 0:
            # 负数不是合法分组 id：统一归一为 0（未分组 / 不选分组），绝不把它写进 devices.group_id
            # （与 /devices/bulk-group 只接受 >0、否则拒绝 的校验同口径）
            gid = 0
        gname = (q("SELECT name FROM groups WHERE id=?", (gid,), one=True) or {"name": "未分组"})["name"] if gid else "未分组"
        back = (form.get("back") or [""])[0]
        if not (back == "/devices" or back.startswith("/devices?") or back == "/device"
                or back.startswith("/device?") or back == "/m" or back.startswith("/m?")) or len(back) > 300 or "\r" in back or "\n" in back:
            back = "/devices"
        pos_in = None
        if p in ("/devices/approve", "/devices/group") and "pos" in form:
            _pos_raw = (form.get("pos") or [""])[0].strip()
            if _pos_raw != "" and (not _pos_raw.isdigit() or len(_pos_raw) > 5):
                return self.redirect(_with_flash(back, "err", "位置只能填数字（0-99999），未保存"))
            pos_in = int(_pos_raw) if _pos_raw != "" else 0
        # 与 MCP / REST 同口径：超长或含控制字符直接报错，不再静默截断（避免用户以为已经保存）
        if p in ("/devices/approve", "/devices/group"):
            if "name" in form and (len(nm) > NAME_MAX or any(ord(ch) < 32 for ch in nm)):
                return self.redirect(_with_flash(back, "err", "ADB 序列号最长 %d 个字符，且不能含控制字符，未保存" % NAME_MAX))
            if "note" in form and (len(note) > 120 or any(ord(ch) < 32 for ch in note)):
                return self.redirect(_with_flash(back, "err", "备注最长 120 个字符，且不能含控制字符，未保存"))
        if p == "/devices/approve":
            old = q("SELECT name, note, group_id, state, token_hash FROM devices WHERE device_id=?", (did,), one=True)
            if not old:
                return self.redirect(_with_flash(back, "err", "设备不存在（可能已被拒绝或删除），未批准"))
            # 已吊销（state='revoked' 或令牌已被清空）的设备不能直接批准：必须先由设备重新注册
            if (old["state"] or "") == "revoked" or old["token_hash"] is None:
                return self.redirect(_with_flash(back, "err", "该设备已吊销，请让设备重新注册后再批准"))
            if "group_id" in form:
                if gid > 0 and not q("SELECT 1 FROM groups WHERE id=?", (gid,), one=True):
                    return self.redirect(_with_flash(back, "err", "目标分组不存在，请重新选择"))
            else:
                # 表单没带 group_id：保留原分组（不把分组归 0）；原分组若已删除则按未分组
                gid = int(old["group_id"] or 0)
                if gid > 0 and not q("SELECT 1 FROM groups WHERE id=?", (gid,), one=True):
                    gid = 0
            if gid:
                _gg = q("SELECT name FROM groups WHERE id=?", (gid,), one=True)
                gname = _gg["name"] if _gg else "未分组"
            else:
                gname = "未分组"
            # 只在表单实际提供了字段时才更新：缺 name/note/group 的老表单不会清空原值
            new_nm = nm if "name" in form else ((old["name"] or "").strip())
            new_note = note if "note" in form else ((old["note"] or "").strip())
            # 旧值守卫（防覆盖他人刚保存的修改）：表单带 old_name/old_note 时按页面看到的值比对；
            # 老表单缺隐藏字段时以当前读到的库值为准（保守处理，不阻断、不把未提交字段清空）
            exp_nm = (form.get("old_name") or [""])[0] if "old_name" in form else (old["name"] or "")
            exp_note = (form.get("old_note") or [""])[0] if "old_note" in form else (old["note"] or "")
            n = qx("UPDATE devices SET approved=1, state='approved', name=?, note=?, group_id=?, "
                   "cfg_version=cfg_version+1 "
                   "WHERE device_id=? AND approved=0 AND COALESCE(state,'')<>'revoked' AND token_hash IS NOT NULL "
                   "AND COALESCE(name,'')=? AND COALESCE(note,'')=?",
                   (new_nm, new_note, gid, did, exp_nm, exp_note))
            if not n:
                nowrow = q("SELECT approved, state, token_hash FROM devices WHERE device_id=?", (did,), one=True)
                if not nowrow:
                    return self.redirect(_with_flash(back, "err", "设备不存在（可能已被拒绝或删除），未批准"))
                if (nowrow["state"] or "") == "revoked" or nowrow["token_hash"] is None:
                    return self.redirect(_with_flash(back, "err", "该设备已吊销，请让设备重新注册后再批准"))
                if nowrow["approved"]:
                    return self.redirect(_with_flash(back, "err", "该设备已被处理（可能已批准），请刷新"))
                return self.redirect(_with_flash(back, "err", "设备信息已被他人修改，请刷新后重试"))
            nm, note = new_nm, new_note
            audit(u["username"], "批准设备", target=did,
                  detail="分组 %s%s%s" % (gname, (" · ADB 序列号 " + nm) if nm else "", (" · 备注 " + note) if note else ""),
                  ip=ip)
            return self.redirect(_with_flash(back, "info", "已批准设备 %s，分组「%s」" % (nm or did, gname)))
        if p == "/devices/batch-approve":
            if gid > 0 and not q("SELECT 1 FROM groups WHERE id=?", (gid,), one=True):
                return self.redirect(_with_flash(back, "err", "目标分组不存在，请重新选择"))
            # 只有选定具体分组（group_id>0）才覆盖分组；group_id 缺省 / 0 / 负数 → 保留每台设备各自的原分组
            # （例如吊销后重新注册的设备本来还在分组里，不能被批量批准清成未分组）
            _over_grp = gid > 0
            # 已吊销（state='revoked' 或 token_hash IS NULL）的设备不参与批量批准：需设备重新注册后逐台批准
            _bw = "approved=0 AND coalesce(state,'')<>'revoked' AND token_hash IS NOT NULL"
            n = q("SELECT COUNT(*) c FROM devices WHERE " + _bw, one=True)["c"]
            if not n:
                return self.redirect(_with_flash(back, "info", "没有可批量批准的待认证设备（已吊销设备需重新注册后再批准）"))
            _bids = [r["device_id"] for r in q("SELECT device_id FROM devices WHERE " + _bw + " ORDER BY device_id LIMIT 20")]
            if _over_grp:
                nr = qx("UPDATE devices SET approved=1, state='approved', group_id=?, cfg_version=cfg_version+1 WHERE " + _bw, (gid,))
            else:
                nr = qx("UPDATE devices SET approved=1, state='approved', cfg_version=cfg_version+1 WHERE " + _bw)
            if not nr:
                return self.redirect(_with_flash(back, "err", "没有可批量批准的待认证设备（可能已被处理）"))
            if _over_grp:
                _b_detail = "统一归入分组 %s · %s" % (gname, self._dev_brief(_bids, 20, nr))
                _b_msg = "已批准 %d 台待认证设备，归入分组「%s」" % (nr, gname)
            else:
                _b_detail = "保留原分组（未选择具体分组） · %s" % self._dev_brief(_bids, 20, nr)
                _b_msg = "已批准 %d 台待认证设备（保留各自原分组）" % nr
            audit(u["username"], "批量批准设备", target="%d 台待认证" % nr,
                  detail=_b_detail, ip=ip)
            return self.redirect(_with_flash(back, "info", _b_msg))
        if p == "/devices/group":
            old = q("SELECT name, note, group_id, pos FROM devices WHERE device_id=?", (did,), one=True)
            if not old:
                return self.redirect(_with_flash(back, "err", "设备不存在（可能已被删除），未保存"))
            oldnm_raw = ((old["name"] if old else "") or "")
            oldnote_raw = ((old["note"] if old else "") or "")
            oldnm = oldnm_raw.strip()
            oldnote = oldnote_raw.strip()
            oldgid = int(old["group_id"] or 0)
            oldpos = int(old["pos"] or 0)
            if "group_id" not in form:
                # 表单缺 group_id（老页面 / 字段被裁掉）：保留库中原分组，绝不静默移出分组（与 /devices/approve 一致）
                gid = oldgid
                if gid > 0 and not q("SELECT 1 FROM groups WHERE id=?", (gid,), one=True):
                    gid = 0
                gname = (q("SELECT name FROM groups WHERE id=?", (gid,), one=True) or {"name": "未分组"})["name"] if gid else "未分组"
            elif gid > 0 and not q("SELECT 1 FROM groups WHERE id=?", (gid,), one=True):
                return self.redirect(_with_flash(back, "err", "目标分组不存在，请重新选择"))
            # 老页面缺字段时保留库中原值，绝不用空串覆盖
            new_nm = nm if "name" in form else oldnm
            new_note = note if "note" in form else oldnote
            new_pos = pos_in if pos_in is not None else oldpos
            # 兼容旧页面/测试里把 old_name、old_note 留空的情况：空旧值只在数据库当前值也为空时匹配；
            # 若库中已是非空值，空 old_name 不覆盖原值、old_note 空时按当前备注值处理（防假冲突/假变更）。
            if "old_name" in form:
                _on = (form.get("old_name") or [""])[0].strip()
                exp_nm = _on if (_on or not oldnm) else oldnm
            else:
                exp_nm = oldnm_raw
            if "old_note" in form:
                _ot = (form.get("old_note") or [""])[0].strip()
                exp_note = _ot if (_ot or not oldnote) else oldnote
            else:
                exp_note = oldnote_raw
            if "old_pos" in form:
                try:
                    exp_pos = int((form.get("old_pos") or ["0"])[0] or 0)
                except Exception:
                    exp_pos = oldpos
            else:
                exp_pos = oldpos
            if new_nm == oldnm and new_note == oldnote and gid == oldgid and new_pos == oldpos:
                return self.redirect(_with_flash(back, "info", "没有修改（ADB 序列号 / 分组 / 备注 / 位置均未变化）"))
            # 旧值为空的兼容请求按“不改名称/备注”处理，只改备注时不推进配置版本；
            # 只有真实名称/分组变化才 bump cfg_version。
            oldnm_cmp = oldnm if ("old_name" not in form or (form.get("old_name") or [""])[0].strip()) else new_nm
            oldnote_cmp = oldnote if ("old_note" not in form or (form.get("old_note") or [""])[0].strip()) else new_note
            _cfg_changed = oldnm_cmp != new_nm or oldgid != gid
            _bump = ", cfg_version=cfg_version+1" if _cfg_changed else ""
            n = qx("UPDATE devices SET group_id=?, name=?, note=?, pos=?" + _bump +
                   " WHERE device_id=? AND COALESCE(name,'')=? AND COALESCE(note,'')=? AND COALESCE(pos,0)=?",
                   (gid, new_nm, new_note, new_pos, did, exp_nm, exp_note, exp_pos))
            if not n:
                still = q("SELECT 1 FROM devices WHERE device_id=?", (did,), one=True)
                if not still:
                    return self.redirect(_with_flash(back, "err", "设备不存在（可能已被删除），未保存"))
                return self.redirect(_with_flash(back, "err", "设备信息已被他人修改，请刷新后重试"))
            extra = "" if oldnm == new_nm else (" · ADB 序列号 %s→%s" % (oldnm or "(空)", new_nm or "(空)"))
            nextra = "" if oldnote == new_note else (" · 备注 %s→%s" % (oldnote or "(空)", new_note or "(空)"))
            pextra = "" if oldpos == new_pos else (" · 位置 %s→%s" % (oldpos or "(空)", new_pos or "(空)"))
            gextra = ""
            if oldgid != gid:
                oldgname = "未分组"
                if oldgid:
                    _og = q("SELECT name FROM groups WHERE id=?", (oldgid,), one=True)
                    if _og:
                        oldgname = _og["name"]
                gextra = " · 分组 %s→%s" % (oldgname, gname)
            audit(u["username"], "调整设备分组", target=did, detail="→ %s%s%s%s%s" % (gname, gextra, extra, nextra, pextra), ip=ip)
            return self.redirect(_with_flash(back, "info", "已保存设备信息"))
        if p == "/devices/bulk-group":
            # 批量修改已认证设备分组：ids=多个 device_id（复选），group_id=目标分组（0=未分组）
            if gid <= 0:
                # 空/非法 group_id 一律拒绝：不能默认把勾选的设备移出分组
                return self.redirect(_with_flash(back, "err", "请先选择目标分组（不能默认把设备移出分组）"))
            if not q("SELECT 1 FROM groups WHERE id=?", (gid,), one=True):
                return self.redirect(_with_flash(back, "err", "目标分组不存在，请重新选择"))
            ids, selall = self._devices_bulk_ids(form)
            if not ids:
                return self.redirect(_with_flash(back, "err", "请先勾选要修改分组的设备（本页设备前的复选框）或勾选「全选筛选结果」"))
            valid = self._devices_approved_subset(ids)
            if not valid:
                return self.redirect(_with_flash(back, "err", "未找到可修改分组的已认证设备（可能已被吊销或删除）"))
            for i in range(0, len(valid), 300):
                ch = valid[i:i + 300]
                q("UPDATE devices SET group_id=?, cfg_version=cfg_version+1 WHERE approved=1 AND device_id IN ("
                  + ",".join("?" for _ in ch) + ")", tuple([gid] + ch))
            audit(u["username"], "批量修改设备分组", target="%d 台设备" % len(valid),
                  detail="%d 台 → %s · %s%s" % (len(valid), gname, self._dev_brief(valid),
                                               " · 含全选筛选结果展开" if selall else ""), ip=ip)
            return self.redirect(_with_flash(back, "info", "已把 %d 台设备设为分组「%s」" % (len(valid), gname)))
        if p == "/devices/bulk-revoke":
            # 批量吊销已认证设备：清令牌并退回「待认证」，需要重新批准或删除
            ids, selall = self._devices_bulk_ids(form)
            if not ids:
                return self.redirect(_with_flash(back, "err", "请先勾选要吊销的设备（本页设备前的复选框）或勾选「全选筛选结果」"))
            valid = self._devices_approved_subset(ids)
            if not valid:
                return self.redirect(_with_flash(back, "err", "未找到可吊销的已认证设备（可能已被吊销或删除）"))
            for i in range(0, len(valid), 300):
                ch = valid[i:i + 300]
                q("UPDATE devices SET token_hash=NULL, approved=0, state='revoked' WHERE approved=1 AND device_id IN ("
                  + ",".join("?" for _ in ch) + ")", tuple(ch))
            audit(u["username"], "批量吊销设备令牌", target="%d 台设备" % len(valid),
                  detail="已退回待认证，需重新注册后再批准 · %s%s" % (self._dev_brief(valid),
                                                              " · 含全选筛选结果展开" if selall else ""), ip=ip)
            return self.redirect(_with_flash(back, "info", "已吊销 %d 台设备的令牌（需重新注册后再批准）" % len(valid)))
        if p == "/devices/rotate-dlkey":
            self.set_setting("dl_key", secrets.token_hex(8))
            audit(u["username"], "更换下载码", detail="旧下载链接立即失效", ip=ip)
            return self.redirect("/devices?info=" + quote("已更换下载码，旧下载链接立即失效"))
        if p == "/devices/reject":
            # 单连接 BEGIN IMMEDIATE：cfg / history / devices 的删除要么全成、要么全不成
            con = _db_raw_connect()
            try:
                con.execute("PRAGMA busy_timeout=5000")
                con.execute("PRAGMA synchronous=NORMAL")
                con.execute("BEGIN IMMEDIATE")
                row = con.execute("SELECT approved FROM devices WHERE device_id=?", (did,)).fetchone()
                if not row:
                    con.execute("ROLLBACK")
                    return self.redirect(_with_flash(back, "err", "设备不存在（可能已被删除），未拒绝"))
                if row[0]:
                    con.execute("ROLLBACK")
                    audit(u["username"], "拒绝设备", target=did, detail="已认证设备不能直接拒绝，需先吊销或删除", result="拒绝", ip=ip)
                    return self.redirect(_with_flash(back, "err", "已认证设备不能直接拒绝，请使用「吊销」或「删除」"))
                con.execute("DELETE FROM device_cfg WHERE device_id=?", (did,))
                con.execute("DELETE FROM device_history WHERE device_id=?", (did,))
                n = con.execute("DELETE FROM devices WHERE device_id=?", (did,)).rowcount
                if not n:
                    con.execute("ROLLBACK")
                    return self.redirect(_with_flash(back, "err", "设备不存在（可能已被删除），未拒绝"))
                con.commit()
            except Exception:
                try:
                    con.execute("ROLLBACK")
                except Exception:
                    pass
                raise
            finally:
                try:
                    con.close()
                except Exception:
                    pass
            audit(u["username"], "拒绝设备", target=did, ip=ip)
            return self.redirect(_with_flash(back, "info", "已拒绝并删除设备：%s" % did))
        if p == "/devices/revoke":
            # 吊销 = 清令牌并退回「待认证」：重新批准才算重新认证；也可删除
            n = qx("UPDATE devices SET token_hash=NULL, approved=0, state='revoked' WHERE device_id=?", (did,))
            if not n:
                return self.redirect(_with_flash(back, "err", "设备不存在（可能已被删除），未吊销"))
            audit(u["username"], "吊销设备令牌", target=did, detail="已退回待认证，需重新批准或删除", ip=ip)
            return self.redirect(_with_flash(back, "info", "已吊销设备 %s 的令牌（已退回待认证，需重新批准）" % did))
        if p == "/devices/delete":
            con = _db_raw_connect()
            try:
                con.execute("PRAGMA busy_timeout=5000")
                con.execute("PRAGMA synchronous=NORMAL")
                con.execute("BEGIN IMMEDIATE")
                row = con.execute("SELECT name FROM devices WHERE device_id=?", (did,)).fetchone()
                if not row:
                    con.execute("ROLLBACK")
                    return self.redirect(_with_flash(back, "err", "设备不存在（可能已被删除），未删除"))
                nm_old = row[0] or ""
                con.execute("DELETE FROM device_cfg WHERE device_id=?", (did,))
                con.execute("DELETE FROM device_history WHERE device_id=?", (did,))
                n = con.execute("DELETE FROM devices WHERE device_id=?", (did,)).rowcount
                if not n:
                    con.execute("ROLLBACK")
                    return self.redirect(_with_flash(back, "err", "设备不存在（可能已被删除），未删除"))
                con.commit()
            except Exception:
                try:
                    con.execute("ROLLBACK")
                except Exception:
                    pass
                raise
            finally:
                try:
                    con.close()
                except Exception:
                    pass
            audit(u["username"], "删除设备", target=did,
                  detail=("ADB 序列号 " + nm_old) if nm_old else "删除设备记录", ip=ip)
            # 从详情页删除后原详情地址已 404，统一回到设备列表；列表页删除仍回原 back。
            if back == "/device" or back.startswith("/device?"):
                back = "/devices"
            return self.redirect(_with_flash(back, "info", "已删除设备：%s" % did))
        if p == "/devices/bulk-note":
            # 批量改备注：作用于勾选 + 全选筛选结果命中的已认证设备（权限与保存设备信息一致 = approve）
            if "note" not in form:
                return self.redirect(_with_flash(back, "err", "缺少备注内容，未保存"))
            note_v = note  # 已在顶部 strip()
            if len(note_v) > 120 or any(ord(ch) < 32 for ch in note_v):
                return self.redirect(_with_flash(back, "err", "备注最长 120 个字符，且不能含控制字符，未保存"))
            ids, selall = self._devices_bulk_ids(form)
            if not ids:
                return self.redirect(_with_flash(back, "err", "请先勾选要改备注的设备（或勾选「全选筛选结果」）"))
            valid = self._devices_approved_subset(ids)
            if not valid:
                return self.redirect(_with_flash(back, "err", "未找到可改备注的已认证设备（可能已被吊销或删除）"))
            con = _db_raw_connect()
            try:
                con.execute("PRAGMA busy_timeout=5000")
                con.execute("PRAGMA synchronous=NORMAL")
                con.execute("BEGIN IMMEDIATE")
                for i in range(0, len(valid), 300):
                    ch = valid[i:i + 300]
                    con.execute(
                        "UPDATE devices SET note=? WHERE approved=1 AND device_id IN (%s)"
                        % ",".join("?" * len(ch)), tuple([note_v] + ch))
                con.commit()
            except Exception:
                try:
                    con.execute("ROLLBACK")
                except Exception:
                    pass
                raise
            finally:
                try:
                    con.close()
                except Exception:
                    pass
            audit(u["username"], "批量修改设备备注", target="%d 台设备" % len(valid),
                  detail="备注 → %s · %s%s" % (note_v if note_v else "（清空）", self._dev_brief(valid, 20),
                                              " · 含全选筛选结果展开" if selall else ""), ip=ip)
            return self.redirect(_with_flash(back, "info", "已修改 %d 台设备的备注" % len(valid)))
        if p == "/devices/bulk-pos":
            # 批量改位置（0-99999 整数；留空 = 清 0）：权限与保存设备信息一致 = approve
            raw_pos = (form.get("bulk_pos") or [""])[0].strip()
            if raw_pos == "":
                pos_v = 0
            elif (not raw_pos.isdigit()) or len(raw_pos) > 5:
                return self.redirect(_with_flash(back, "err", "位置只能填数字（0-99999），未保存"))
            else:
                pos_v = int(raw_pos)
            ids, selall = self._devices_bulk_ids(form)
            if not ids:
                return self.redirect(_with_flash(back, "err", "请先勾选要改位置的设备（或勾选「全选筛选结果」）"))
            valid = self._devices_approved_subset(ids)
            if not valid:
                return self.redirect(_with_flash(back, "err", "未找到可改位置的已认证设备（可能已被吊销或删除）"))
            con = _db_raw_connect()
            try:
                con.execute("PRAGMA busy_timeout=5000")
                con.execute("PRAGMA synchronous=NORMAL")
                con.execute("BEGIN IMMEDIATE")
                for i in range(0, len(valid), 300):
                    ch = valid[i:i + 300]
                    con.execute(
                        "UPDATE devices SET pos=? WHERE approved=1 AND device_id IN (%s)"
                        % ",".join("?" * len(ch)), tuple([pos_v] + ch))
                con.commit()
            except Exception:
                try:
                    con.execute("ROLLBACK")
                except Exception:
                    pass
                raise
            finally:
                try:
                    con.close()
                except Exception:
                    pass
            audit(u["username"], "批量修改设备位置", target="%d 台设备" % len(valid),
                  detail="位置 → %d · %s%s" % (pos_v, self._dev_brief(valid, 20),
                                             " · 含全选筛选结果展开" if selall else ""), ip=ip)
            return self.redirect(_with_flash(back, "info", "已修改 %d 台设备的位置" % len(valid)))
        if p == "/devices/bulk-delete":
            # 批量删除设备：token 权限 + 服务端确认页；设备 / 单设备覆盖 / 历史指标同一事务，分批 300
            ids, selall = self._devices_bulk_ids(form)
            if not ids:
                return self.redirect(_with_flash(back, "err", "请先勾选要删除的设备（或勾选「全选筛选结果」）"))
            con = _db_raw_connect()
            deleted, ncfg, nhist = [], 0, 0
            del_names = {}
            try:
                con.execute("PRAGMA busy_timeout=5000")
                con.execute("PRAGMA synchronous=NORMAL")
                con.execute("BEGIN IMMEDIATE")
                for i in range(0, len(ids), 300):
                    ch = ids[i:i + 300]
                    rows_ = list(con.execute(
                        "SELECT device_id, name FROM devices WHERE device_id IN (%s)" % ",".join("?" * len(ch)),
                        tuple(ch)))
                    got = {r[0]: (r[1] or "") for r in rows_}
                    exists = [d for d in ch if d in got]
                    if not exists:
                        continue
                    for d in exists:
                        del_names[d] = got.get(d) or ""
                    ph = ",".join("?" * len(exists))
                    ncfg += con.execute("DELETE FROM device_cfg WHERE device_id IN (%s)" % ph, tuple(exists)).rowcount or 0
                    nhist += con.execute("DELETE FROM device_history WHERE device_id IN (%s)" % ph, tuple(exists)).rowcount or 0
                    con.execute("DELETE FROM devices WHERE device_id IN (%s)" % ph, tuple(exists))
                    deleted.extend(exists)
                if not deleted:
                    con.execute("ROLLBACK")
                    return self.redirect(_with_flash(back, "err", "选中的设备不存在（可能已被删除），未删除"))
                con.commit()
            except Exception:
                try:
                    con.execute("ROLLBACK")
                except Exception:
                    pass
                raise
            finally:
                try:
                    con.close()
                except Exception:
                    pass
            audit(u["username"], "批量删除设备", target="%d 台设备" % len(deleted),
                  detail="永久删除设备记录 %d 条、单设备配置覆盖 %d 条、历史指标 %d 行（不可恢复） · %s%s"
                         % (len(deleted), int(ncfg or 0), int(nhist or 0), self._dev_brief(deleted, 20, names=del_names),
                            " · 含全选筛选结果展开" if selall else ""), ip=ip)
            return self.redirect(_with_flash("/devices", "info", "已删除 %d 台设备" % len(deleted)))
        if p == "/devices/purge-revoked":
            # 清理已吊销（state='revoked' 或 token_hash IS NULL）的待认证设备：cfg / history / devices 同事务
            con = _db_raw_connect()
            try:
                con.execute("PRAGMA busy_timeout=5000")
                con.execute("PRAGMA synchronous=NORMAL")
                con.execute("BEGIN IMMEDIATE")
                ids = [r[0] for r in con.execute(
                    "SELECT device_id FROM devices WHERE approved=0 AND "
                    "(coalesce(state,'')='revoked' OR token_hash IS NULL) ORDER BY device_id")]
                for i in range(0, len(ids), 300):
                    ch = ids[i:i + 300]
                    ph = ",".join("?" * len(ch))
                    con.execute("DELETE FROM device_cfg WHERE device_id IN (%s)" % ph, tuple(ch))
                    con.execute("DELETE FROM device_history WHERE device_id IN (%s)" % ph, tuple(ch))
                    con.execute("DELETE FROM devices WHERE device_id IN (%s)" % ph, tuple(ch))
                con.commit()
            except Exception:
                try:
                    con.execute("ROLLBACK")
                except Exception:
                    pass
                raise
            finally:
                try:
                    con.close()
                except Exception:
                    pass
            if not ids:
                return self.redirect(_with_flash(back, "err", "没有可清理的已吊销设备"))
            audit(u["username"], "清理已吊销设备", target="%d 台" % len(ids),
                  detail=self._dev_brief(ids), ip=ip)
            return self.redirect(_with_flash(back, "info", "已清理 %d 台已吊销设备" % len(ids)))
        return self._send(404, "not found", "text/plain; charset=utf-8")

    def do_dispatch_apply(self, form, u):
        if "dispatch" not in PERM.get(u["role"], set()):
            return self._send(403, "forbidden", "text/plain; charset=utf-8")
        ip = client_ip(self)
        hq = (form.get("h_q") or [""])[0].strip()[:64]
        try:
            hfg = int((form.get("h_fgroup") or ["0"])[0] or 0)
        except Exception:
            hfg = 0
        if hfg < -1:
            hfg = 0
        hst = (form.get("h_st") or [""])[0]
        if hst not in ("online", "offline"):
            hst = ""
        hpg = (form.get("h_page") or [""])[0].strip()
        _hpage = int(hpg) if hpg.isdigit() and int(hpg) > 1 else 0

        def _dback(kind, msg):
            # 保留下发页当前筛选（q / fgroup / st / page），失败提示统一走 err
            kv = []
            if hq:
                kv.append(("q", hq))
            if hfg:
                kv.append(("fgroup", str(hfg)))
            if hst:
                kv.append(("st", hst))
            if _hpage:
                kv.append(("page", str(_hpage)))
            kv.append((kind, msg))
            return self.redirect("/dispatch?" + urlencode(kv))

        tid = fint(form, "template_id")
        t = q("SELECT * FROM templates WHERE id=?", (tid,), one=True)
        if not t:
            return _dback("err", "请先选择一个模板（可在「模板」页新建）")
        js = t["json"] or "{}"
        try:
            _tj = json.loads(js)
            if not isinstance(_tj, dict):
                _tj = {}
        except Exception:
            _tj = {}
        # 写单设备覆盖前清洗：空串 / None 不落库，模板 rtmp 留空时才能回退到分组模板 / 全局默认
        js = json.dumps({k: v for k, v in _tj.items() if v not in ("", None)}, ensure_ascii=False)
        # 分组 id 去重
        gids = []
        _seen_g = set()
        for x in (form.get("group_ids") or []):
            if str(x).isdigit() and int(x) > 0:
                _g = int(x)
                if _g not in _seen_g:
                    _seen_g.add(_g)
                    gids.append(_g)
        # 设备 id 去重（手勾 + 全选筛选结果合并后同一个 id 只写一次）
        dids = []
        _seen_d = set()
        for x in (form.get("device_ids") or []):
            _d = str(x or "").strip()
            if _d and _d not in _seen_d:
                _seen_d.add(_d)
                dids.append(_d)
        # 「全选筛选结果」：按 GET /dispatch 同一套筛选 SQL 展开为全部已批准设备 id，与手勾 device_ids 去重合并
        selall = (form.get("select_all") or [""])[0] == "1"
        if selall:
            wsql, fargs, _k, _f, _s = self._dispatch_where(hq, hfg, hst)
            for r in q("SELECT d.device_id FROM devices d WHERE " + wsql + " ORDER BY d.device_id", tuple(fargs)):
                if r["device_id"] not in _seen_d:
                    _seen_d.add(r["device_id"])
                    dids.append(r["device_id"])
        if not gids and not dids:
            return _dback("err", "请勾选至少一个分组或设备（或勾选「全选筛选结果」）")

        def _chunks(lst, n=300):
            return [lst[i:i + n] for i in range(0, len(lst), n)]

        # 单连接单事务（BEGIN IMMEDIATE）：分组 / 设备的所有写入一次提交，任何异常整体 ROLLBACK
        con = _db_raw_connect()
        con.row_factory = sqlite3.Row
        cleared = 0
        try:
            con.execute("PRAGMA busy_timeout=5000")
            con.execute("PRAGMA synchronous=NORMAL")
            con.execute("BEGIN IMMEDIATE")
            vgids, gnames = [], []
            if gids:
                gmap = {}
                for _ch in _chunks(gids):
                    for r in con.execute("SELECT id, name FROM groups WHERE id IN (%s)" % ",".join("?" * len(_ch)),
                                         tuple(_ch)):
                        gmap[r["id"]] = r["name"]
                for gid in gids:
                    if gid in gmap:
                        vgids.append(gid)
                        gnames.append(gmap[gid])
            # 必须先解析显式设备（approved=1 且存在），组清空时排除它们：最终集合「显式设备优先」——
            # 同一次勾了分组 G 和设备 D（D∈G）且模板不含 D 独有字段时，D 原覆盖不被 G 清掉，而是整体替换为本次模板/覆盖。
            vdids, dnames = [], []
            if dids:
                dmap = {}
                for _ch in _chunks(dids):
                    for r in con.execute("SELECT device_id, name FROM devices WHERE approved=1 AND device_id IN (%s)"
                                         % ",".join("?" * len(_ch)), tuple(_ch)):
                        dmap[r["device_id"]] = r["name"]
                # 只接受已批准（approved=1）且存在的设备；未批准 / 不存在的 id 忽略
                for did in dids:
                    if did in dmap:
                        vdids.append(did)
                        dnames.append(dmap[did] or did)
            _skip_dids = set(vdids)
            if vgids:
                # 按分组：设为该组默认模板，并清掉组内已认证设备的单设备覆盖（排除本次显式选中的设备）；待认证/已吊销的覆盖不动
                con.executemany("UPDATE groups SET template_id=? WHERE id=?", [(tid, g) for g in vgids])
                for g in vgids:
                    rows_in = con.execute(
                        "SELECT device_id FROM devices WHERE group_id=? AND approved=1", (g,)).fetchall()
                    _clr_ids = [r["device_id"] for r in rows_in if r["device_id"] not in _skip_dids]
                    for _i in range(0, len(_clr_ids), 300):
                        _cch = _clr_ids[_i:_i + 300]
                        cleared += con.execute(
                            "DELETE FROM device_cfg WHERE device_id IN (%s)" % ",".join("?" for _ in _cch),
                            tuple(_cch)).rowcount or 0
                    # 组内已认证设备 bump；显式设备若在本组，由下方设备覆盖路径 bump 一次（不重复）
                    if vdids:
                        con.execute("UPDATE devices SET cfg_version=cfg_version+1 WHERE group_id=? AND approved=1 AND device_id NOT IN (%s)"
                                    % ",".join("?" for _ in vdids), tuple([g] + sorted(vdids)))
                    else:
                        con.execute("UPDATE devices SET cfg_version=cfg_version+1 WHERE group_id=? AND approved=1", (g,))
            if vdids:
                # 按设备：写单设备覆盖（优先级高于分组模板），批量 executemany
                _nowts = now()
                con.executemany(
                    "INSERT INTO device_cfg(device_id,json,version,updated_at) VALUES(?,?,1,?) "
                    "ON CONFLICT(device_id) DO UPDATE SET json=excluded.json, version=device_cfg.version+1, "
                    "updated_at=excluded.updated_at",
                    [(d, js, _nowts) for d in vdids])
                con.executemany("UPDATE devices SET cfg_version=cfg_version+1 WHERE device_id=?",
                                [(d,) for d in vdids])
            if not gnames and not dnames:
                con.execute("ROLLBACK")
                return _dback("err", "勾选的分组/设备都不存在")
            con.commit()
        except Exception:
            try:
                con.execute("ROLLBACK")
            except Exception:
                pass
            raise
        finally:
            try:
                con.close()
            except Exception:
                pass
        # 本次目标设备（分组内已认证设备 ∪ 手勾/全选已认证设备，去重）→ 统计待生效 / 其中离线
        # 口径与设备页一致：待生效 = _cfg_pending_row（新协议按 cfg_applied_version 回执，旧 APK 保守按 last_seen < cfg_changed_at）
        _tgt, _tgt_seen = [], set()
        for _d in vdids:
            if _d not in _tgt_seen:
                _tgt_seen.add(_d)
                _tgt.append(_d)
        for _ch in _chunks(vgids):
            for _r in q("SELECT device_id FROM devices WHERE approved=1 AND group_id IN (%s)"
                        % ",".join("?" * len(_ch)), tuple(_ch)):
                if _r["device_id"] not in _tgt_seen:
                    _tgt_seen.add(_r["device_id"])
                    _tgt.append(_r["device_id"])
        try:
            _push_fleet_sync(_tgt, u['username'])
        except Exception:
            pass
        _tnow_d = now()
        _cnt_pend, _cnt_pend_off = 0, 0
        for _i in range(0, len(_tgt), 300):
            _ch = _tgt[_i:_i + 300]
            for _r in q("SELECT device_id, approved, last_seen, online_win, cfg_changed_at, cfg_version, cfg_applied_version, cfg_acked_at FROM devices "
                        "WHERE device_id IN (%s)" % ",".join("?" * len(_ch)), tuple(_ch)):
                if _cfg_pending_row(_r):
                    _cnt_pend += 1
                    if not _device_online(_r["approved"] if "approved" in _r.keys() else 1, _r["last_seen"], _r["online_win"], _tnow_d):
                        _cnt_pend_off += 1
        _cnt_line = "已下发 %d 台：待生效 %d（其中离线 %d）" % (len(_tgt), _cnt_pend, _cnt_pend_off)
        parts = []   # 页面提示（保持简短，会进重定向 URL）
        _aparts = []  # 审计 detail：设备统一「显示名（device_id）」格式，设备详情「最近操作」按 （device_id） 回溯
        if gnames:
            gdev = 0
            for _ch in _chunks(vgids):
                gdev += q("SELECT COUNT(*) c FROM devices WHERE approved=1 AND group_id IN (%s)" % ",".join("?" * len(_ch)),
                          tuple(_ch), one=True)["c"]
            parts.append("分组 %s（%d 台已认证）" % ("、".join(gnames), gdev))
            parts.append("清除 %d 条单设备覆盖%s" % (cleared, "（显式选中的设备除外）" if vdids else ""))
            _aparts.append("分组 %s（%d 台已认证）" % ("、".join(gnames), gdev))
            _aparts.append("清除 %d 条单设备覆盖" % cleared)
            # 组内已认证设备也写进 detail（前 20 台）：组内每台设备在详情页「最近操作」才能回溯到这次一键下发
            _gdids = []
            for _ch in _chunks(vgids):
                _gdids.extend(r["device_id"] for r in q(
                    "SELECT device_id FROM devices WHERE approved=1 AND group_id IN (%s) "
                    "ORDER BY device_id LIMIT 20" % ",".join("?" * len(_ch)), tuple(_ch)))
            _gdids = _gdids[:20]
            if _gdids:
                _aparts.append("组内设备 %s" % self._dev_brief(_gdids, 20, gdev))
        if dnames:
            if len(dnames) > 12:
                parts.append("设备 %d 台（%s 等）" % (len(dnames), "、".join(dnames[:5])))
            else:
                parts.append("设备 %s" % "、".join(dnames))
            # 审计 detail 用 name（device_id）格式（前 20 台），不再只有显示名（ADB 序列号）导致回溯不到 device_id
            _aparts.append("设备 %s" % self._dev_brief(vdids, 20))
        audit(u["username"], "一键下发模板", target=t["name"],
              detail="模板 %s · %s%s · %s · 内网已尝试主动推送，其余下次心跳生效" % (
                  t["name"], _cnt_line, " + ".join(_aparts),
                  "（含全选筛选结果展开）" if selall else ""), ip=ip)
        msg = ("已下发模板「%s」：%s。下次心跳内生效；%s；设备页可按待生效筛选（同选分组与设备时，显式选中的设备优先：保留并写入本次覆盖，不被分组清空）"
               % (t["name"], " + ".join(parts), _cnt_line))
        return _dback("info", msg)

    def page_me(self):
        u = self.require("view")
        if not u:
            return
        banner = ('<div class="err"><span>⚠</span><span>当前为初始密码，请立即修改。</span></div>'
                  if u["must_change"] else "")
        body = tpl("me.html", {"USERMENU": self.umenu(u), "NAV": self.nav_html(u["role"], "/me"),
                               "CSRF": u["csrf"], "BANNER": banner,
                               "ROLE": ROLES.get(u["role"], u["role"])})
        return self._send(200, body)

    def page_mcp(self):
        u = self.require("view")
        if not u:
            return
        # 与 users.html 权限矩阵同源：显示令牌需要「token」权限（注册密钥 / 吊销令牌），不是「users」
        can_token = "token" in PERM.get(u["role"], set())
        tok_cur = current_mcp_token() if can_token else ""
        tok_for_yaml = tok_cur or "<MCP_TOKEN>"
        mcp_url = self.public_origin() + "/mcp-rpc"
        yaml_http = (r'''- id: mcp-fleet-adb
  name: "@deepseek-ai/dsh-mcp-client"
  config:
    serverName: fleet-adb
    transport: streamable-http
    url: %s
    headers:
      Authorization: "Bearer %s"
    startupTimeoutMs: 30000
    toolCallTimeoutMs: 120000
    failOnStartupError: true
''' % (mcp_url, tok_for_yaml))
        # 管理员可见但令牌为空：明确红色告警，不静默保留 <MCP_TOKEN> 还声称已包含令牌
        token_warn = ""
        if can_token and not tok_cur:
            token_warn = ('<div class="err" role="alert"><span aria-hidden="true">⚠</span>'
                          '<span>MCP 令牌为空（DATA/mcp-token 缺失或不可读）：下方仍是占位符 '
                          '<code>&lt;MCP_TOKEN&gt;</code>，不能直接使用；请检查数据目录权限后重启服务重新生成令牌。</span></div>')
        _qs = parse_qs(urlparse(self.path).query)
        _info = (_qs.get("info") or [""])[0].strip()[:200]
        _err = (_qs.get("err") or [""])[0].strip()[:200]
        banner = ""
        if _err:
            banner = '<div class="note err" role="alert">%s</div>' % html.escape(_err)
        elif _info:
            banner = '<div class="note">%s</div>' % html.escape(_info)
        rotate_html = ""
        if can_token:
            rotate_html = (
                '<form class="mcp-rotate" method="post" action="/mcp/token/rotate">'
                '<input type="hidden" name="csrf" value="%s">'
                '<button class="mini bad" type="submit" title="生成新令牌并覆盖 DATA/mcp-token，旧令牌立即失效">'
                '轮换 MCP 令牌</button>'
                '<span class="hint">轮换后旧令牌立即 401；请复制下方新配置（含新令牌）并重启目标 DSH。'
                '按钮会先进入确认页。</span></form>' % html.escape(u["csrf"]))
        body = tpl("mcp.html", {
            "TITLE": "MCP 接入 · 手机集群",
            "USERMENU": self.umenu(u),
            "NAV": self.nav_html(u["role"], "/mcp"),
            "BANNER": banner,
            "TOKEN_WARN": token_warn,
            "ROTATE_FORM": rotate_html,
            "MCP_URL": html.escape(mcp_url),
            "YAML_HTTP": html.escape(yaml_http),
        })
        return self._send(200, body)

    # ---- 用户管理 ----
    def do_users(self, p, form, u):
        if "users" not in PERM.get(u["role"], set()):
            return self._send(403, "forbidden", "text/plain; charset=utf-8")
        ip = client_ip(self)
        if p == "/users/create":
            name = (form.get("username") or [""])[0].strip()
            role = (form.get("role") or ["viewer"])[0]
            pw_in = (form.get("password") or [""])[0]
            if role not in ROLES:
                role = "viewer"
            if not re.fullmatch(r"[A-Za-z0-9_.-]{2,32}", name or ""):
                return self.redirect("/users?err=" + quote("账号需 2–32 位字母数字_ . -"))
            if q("SELECT 1 FROM users WHERE username=?", (name,), one=True):
                return self.redirect("/users?err=" + quote("账号已存在：" + name))
            if pw_in:
                # 手填初始密码：与「改密」同一套规则（8–128 位，不能与用户名相同）；留空则自动生成
                if not (8 <= len(pw_in) <= 128):
                    return self.redirect("/users?err=" + quote("初始密码需 8–128 位（留空自动生成）"))
                if pw_in.strip().lower() == name.strip().lower():
                    return self.redirect("/users?err=" + quote("初始密码不能与用户名相同"))
                pw = pw_in
            else:
                pw = strong_pw(12)
            q("INSERT INTO users(username,pass_hash,role,active,must_change,created_at) VALUES(?,?,?,1,1,?)",
              (name, scrypt_hash(pw), role, now()))
            audit(u["username"], "创建用户", target=name, detail="角色 %s" % ROLES[role], ip=ip)
            return self.redirect("/users?secret=" + quote(_once_put("create", name, ROLES[role], pw)))
        if p == "/users/role":
            uid = fint(form, "id")
            role = (form.get("role") or ["viewer"])[0]
            row = q("SELECT username, role, active FROM users WHERE id=?", (uid,), one=True)
            if not row or role not in ROLES:
                return self.redirect("/users?err=" + quote("参数错误"))
            if uid == u["uid"] or row["username"] == u["username"]:
                # 管理员不能改自己的角色：否则可能把自己降级后把最后一个管理员锁死
                audit(u["username"], "修改角色", target=row["username"], detail="拒绝：不能修改当前登录账号自己的角色",
                      result="拒绝", ip=ip)
                return self.redirect("/users?err=" + quote("不能修改当前登录账号自己的角色"))
            # 最后启用管理员保护：与 /users/toggle 同款单连接 BEGIN IMMEDIATE 事务。
            # 事务内重读角色 / 重算 active admins，再条件 UPDATE（WHERE role=旧角色）防 TOCTOU。
            target = row["username"]
            con = _db_raw_connect()
            try:
                con.execute("PRAGMA busy_timeout=5000")
                con.execute("PRAGMA synchronous=NORMAL")
                con.execute("BEGIN IMMEDIATE")
                r2 = con.execute("SELECT username, role FROM users WHERE id=?", (uid,)).fetchone()
                if not r2:
                    con.execute("ROLLBACK")
                    return self.redirect("/users?err=" + quote("参数错误"))
                target, old_role = r2[0], r2[1]
                if old_role == role:
                    # 角色未变：不写库、不写审计
                    con.execute("ROLLBACK")
                    return self.redirect("/users?info=" + quote("%s 的角色已经是 %s，未做修改" % (target, ROLES[role])))
                if old_role == "admin" and role != "admin":
                    others = con.execute("SELECT COUNT(*) FROM users WHERE role='admin' AND active=1 AND id!=?",
                                         (uid,)).fetchone()[0]
                    if others < 1:
                        con.execute("ROLLBACK")
                        return self.redirect("/users?err=" + quote("不能降级最后一个启用的管理员"))
                n = con.execute("UPDATE users SET role=? WHERE id=? AND role=?", (role, uid, old_role)).rowcount
                if not n:
                    con.execute("ROLLBACK")
                    return self.redirect("/users?err=" + quote("角色已变更（可能已被其他操作修改），请刷新页面后重试"))
                con.commit()
            except Exception:
                try:
                    con.execute("ROLLBACK")
                except Exception:
                    pass
                raise
            finally:
                try:
                    con.close()
                except Exception:
                    pass
            audit(u["username"], "修改角色", target=target, detail="→ %s" % ROLES[role], ip=ip)
            return self.redirect("/users?info=" + quote("已更新 %s 的角色为 %s" % (target, ROLES[role])))
        if p == "/users/resetpw":
            uid = fint(form, "id")
            row = q("SELECT username FROM users WHERE id=?", (uid,), one=True)
            if not row:
                return self.redirect("/users?err=" + quote("用户不存在"))
            if uid == u["uid"] or row["username"] == u["username"]:
                # 不能重置自己：会删掉当前会话 + 一次性密码在已失效页面上，管理员会把自己锁死
                audit(u["username"], "重置密码", target=row["username"], detail="拒绝：不能重置当前登录账号自己", result="拒绝", ip=ip)
                return self.redirect("/users?err=" + quote("不能重置当前登录账号自己的密码，请到「改密」页修改"))
            pw = strong_pw(12)
            _ph = scrypt_hash(pw)
            # 改密 + 踢掉该用户全部会话：同一事务（单连接 BEGIN IMMEDIATE）
            con = _db_raw_connect()
            try:
                con.execute("PRAGMA busy_timeout=5000")
                con.execute("PRAGMA synchronous=NORMAL")
                con.execute("BEGIN IMMEDIATE")
                con.execute("UPDATE users SET pass_hash=?, must_change=1 WHERE id=?", (_ph, uid))
                con.execute("DELETE FROM sessions WHERE uid=?", (uid,))
                con.commit()
            except Exception:
                try:
                    con.execute("ROLLBACK")
                except Exception:
                    pass
                raise
            finally:
                try:
                    con.close()
                except Exception:
                    pass
            audit(u["username"], "重置密码", target=row["username"], detail="该用户所有会话已失效", ip=ip)
            return self.redirect("/users?secret=" + quote(_once_put("reset", row["username"], "", pw)))
        if p == "/users/toggle":
            uid = fint(form, "id")
            row = q("SELECT username, role, active FROM users WHERE id=?", (uid,), one=True)
            if not row:
                return self.redirect("/users?err=" + quote("用户不存在"))
            if row["username"] == u["username"] or uid == u["uid"]:
                audit(u["username"], "停用用户", target=row["username"], detail="拒绝：不能停用当前登录账号自己",
                      result="拒绝", ip=ip)
                return self.redirect("/users?err=" + quote("不能停用自己"))
            # want_active：确认页 hidden 带来的目标状态（1 启用 / 0 停用）；缺失时按当前状态取反
            want_raw = (form.get("want_active") or [""])[0].strip()
            con = _db_raw_connect()
            try:
                con.execute("PRAGMA busy_timeout=5000")
                con.execute("PRAGMA synchronous=NORMAL")
                con.execute("BEGIN IMMEDIATE")
                r2 = con.execute("SELECT username, role, active FROM users WHERE id=?", (uid,)).fetchone()
                if not r2:
                    con.execute("ROLLBACK")
                    return self.redirect("/users?err=" + quote("用户不存在"))
                cur = 1 if r2[2] else 0
                want = 0 if cur else 1
                if want_raw in ("0", "1"):
                    want = int(want_raw)
                if want == cur:
                    # 双击 / 并发：目标状态已是当前状态 → 不翻转，直接报错
                    con.execute("ROLLBACK")
                    return self.redirect("/users?err=" + quote("账号状态已变更（可能已被其他操作修改），请刷新页面后重试"))
                if want == 0 and r2[1] == "admin":
                    others = con.execute("SELECT COUNT(*) FROM users WHERE role='admin' AND active=1 AND id!=?",
                                         (uid,)).fetchone()[0]
                    if others < 1:
                        con.execute("ROLLBACK")
                        return self.redirect("/users?err=" + quote("不能停用最后一个启用的管理员"))
                # 条件更新：只有当前 active 仍等于读到的值才生效；rowcount=0 说明已被并发改过
                n = con.execute("UPDATE users SET active=? WHERE id=? AND active=?", (want, uid, cur)).rowcount
                if not n:
                    con.execute("ROLLBACK")
                    return self.redirect("/users?err=" + quote("账号状态已变更（可能已被其他操作修改），请刷新页面后重试"))
                if want == 0:
                    con.execute("DELETE FROM sessions WHERE uid=?", (uid,))
                con.commit()
            except Exception:
                try:
                    con.execute("ROLLBACK")
                except Exception:
                    pass
                raise
            finally:
                try:
                    con.close()
                except Exception:
                    pass
            audit(u["username"], "启用用户" if want else "停用用户", target=row["username"], ip=ip)
            return self.redirect("/users?info=" + quote("已%s %s" % ("启用" if want else "停用", row["username"])))
        return self._send(404, "not found", "text/plain; charset=utf-8")

    # ---- 登录会话管理（/users 页「登录会话」区块） ----
    def do_session_kick(self, form, u):
        if "users" not in PERM.get(u["role"], set()):
            return self._send(403, "forbidden", "text/plain; charset=utf-8")
        ip = client_ip(self)
        sh = (form.get("sid") or [""])[0].strip()
        if not re.fullmatch(r"[0-9a-f]{64}", sh):
            return self.redirect("/users?err=" + quote("会话不存在或已过期"))
        if sh == u["sid_hash"]:
            return self.redirect("/users?err=" + quote("不能踢出当前登录会话，请用「退出登录」"))
        row = q("SELECT s.sid_hash, s.ip, s.expires_at, u.username FROM sessions s JOIN users u ON u.id=s.uid "
                "WHERE s.sid_hash=?", (sh,), one=True)
        if not row or int(row["expires_at"] or 0) <= now():
            return self.redirect("/users?err=" + quote("会话不存在或已过期"))
        n = qx("DELETE FROM sessions WHERE sid_hash=?", (sh,))
        if not n:
            return self.redirect("/users?err=" + quote("会话不存在或已过期"))
        # 会话行已删：下次请求 session() 查不到 → cookie 立即失效（不改会话安全逻辑）
        audit(u["username"], "踢下线", target=row["username"],
              detail="IP %s · 会话到期 %s" % (row["ip"] or "—",
                                            time.strftime("%Y-%m-%d %H:%M", time.localtime(int(row["expires_at"] or 0)))),
              ip=ip)
        return self.redirect("/users?info=" + quote("已将 %s 踢下线（该会话立即失效）" % row["username"]))

    # ---- MCP 令牌轮换 ----
    def do_mcp_token_rotate(self, form, u):
        if "token" not in PERM.get(u["role"], set()):
            return self._send(403, "forbidden", "text/plain; charset=utf-8")
        ip = client_ip(self)
        new = secrets.token_urlsafe(32)
        fp = mcp_token_file()
        tmp = fp + ".tmp-%d" % os.getpid()
        try:
            os.makedirs(DATA, exist_ok=True)
            with open(tmp, "w", encoding="utf-8") as fh:
                fh.write(new + "\n")
            try:
                os.chmod(tmp, 0o600)
            except Exception:
                pass
            os.replace(tmp, fp)
            try:
                os.chmod(fp, 0o600)
            except Exception:
                pass
        except Exception:
            try:
                if os.path.exists(tmp):
                    os.remove(tmp)
            except Exception:
                pass
            return self.redirect("/mcp?err=" + quote("轮换 MCP 令牌失败：无法写入令牌文件"))
        # current_mcp_token() 每次读文件：旧令牌立即 401，新令牌立即 200
        audit(u["username"], "轮换 MCP 令牌", target="mcp-token", detail="旧令牌立即失效", ip=ip)
        return self.redirect("/mcp?info=" + quote("MCP 令牌已轮换：旧令牌立即失效，请复制下方新配置并重启 DSH"))

    # ---- 告警 Webhook 设置 / 测试 / 告警确认与静默 ----
    def do_alert_webhook(self, form, u):
        if "token" not in PERM.get(u["role"], set()):
            return self._send(403, "forbidden", "text/plain; charset=utf-8")
        ip = client_ip(self)
        raw = (form.get("url") or [""])[0]
        url = _webhook_url_valid(raw)
        if url is None:
            return self.redirect("/?err=" + quote(_webhook_url_invalid() + "；留空=关闭"))
        old = self.setting("alert_webhook") or ""
        raw_sec = (form.get("secret") or [""])[0].strip()
        if raw_sec and (len(raw_sec) > 200 or any(ord(ch) < 32 for ch in raw_sec)):
            return self.redirect("/?err=" + quote("加签密钥格式不正确（不能含控制字符，最长 200 字符）"))
        want_en = bool(form.get("enabled"))
        if want_en and not url:
            return self.redirect("/?err=" + quote("要启用告警推送，请先填写有效的 Webhook 地址"))
        db_set_setting("alert_webhook", url)
        db_set_setting("alert_webhook_enabled", "1" if want_en else "0")
        _secnote = " · 推送" + ("开启" if want_en else "关闭")
        if raw_sec:
            db_set_setting("alert_webhook_secret", raw_sec)
            _secnote = " · 加签密钥已设置"
        elif form.get("clearsecret"):
            db_set_setting("alert_webhook_secret", "")
            _secnote = " · 加签密钥已清除"
        audit(u["username"], "修改告警 Webhook", target="alert_webhook",
              detail="%s → %s%s" % ((_webhook_public_url(old) if old else "(未配置)"),
                                   (_webhook_public_url(url) if url else "(关闭)"), _secnote), ip=ip)
        return self.redirect("/?info=" + quote(("告警 Webhook 已保存，" + ("推送已开启" if want_en else "推送关闭（默认）")) if url else "告警 Webhook 已关闭"))

    def do_alert_webhook_test(self, form, u):
        if "token" not in PERM.get(u["role"], set()):
            return self._send(403, "forbidden", "text/plain; charset=utf-8")
        ip = client_ip(self)
        url = _webhook_url_valid((form.get("url") or [""])[0])
        if url is None:
            return self.redirect("/?err=" + quote(_webhook_url_invalid()))
        if not url:
            url = _webhook_url_valid(self.setting("alert_webhook") or "") or ""
        if not url:
            return self.redirect("/?err=" + quote(
                "请先填写并保存公网告警 Webhook 地址" if self.setting("alert_webhook") else "请先填写并保存告警 Webhook 地址"))
        ts = now()
        text = "【手机集群】告警 Webhook 测试消息 · " + time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts))
        payload = {"type": "fleet_alert_test", "message": text, "text": text,
                   "time": ts, "time_text": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts))}
        _ts = (form.get("secret") or [""])[0].strip() or (self.setting("alert_webhook_secret") or "").strip()
        ok, err = _alert_webhook_post(url, _alert_webhook_body(url, payload, text), timeout=ALERT_WEBHOOK_TIMEOUT,
                                      secret=_ts)
        _http_fail = re.match(r"http ([45]\d\d)$", err or "")
        if _http_fail:
            err = "HTTP " + _http_fail.group(1)
        audit(u["username"], "测试告警 Webhook", target="alert_webhook",
              detail=("成功" if ok else ("失败：" + err)), result=("成功" if ok else "失败"), ip=ip)
        if ok:
            return self.redirect("/?info=" + quote("告警 Webhook 测试消息已发送"))
        return self.redirect("/?err=" + quote("告警 Webhook 测试发送失败：" + err))

    def do_alerts_ack(self, form, u):
        """看板「需关注」的确认已读 / 静默 1h / 静默 24h：需要 approve 权限（operator/admin）；
        只写 alert_ack.until（到期自动恢复），非破坏性，不需要确认页。"""
        if "approve" not in PERM.get(u["role"], set()):
            return self._send(403, "forbidden", "text/plain; charset=utf-8")
        ip = client_ip(self)
        did = (form.get("device_id") or [""])[0].strip()
        mode = (form.get("mode") or [""])[0].strip().lower()
        back = self._safe_back((form.get("back") or [""])[0], allow=("/",), default="/")
        if mode not in ALERT_ACK_TTL and mode != "unack":
            return self.redirect(_with_flash(back, "err", "未知的确认方式"))
        kinds = []
        for k in (form.get("kinds") or [""])[0].split(","):
            k = k.strip().lower()
            if k in ALERT_KINDS and k not in kinds:
                kinds.append(k)
        if not did or not kinds:
            return self.redirect(_with_flash(back, "err", "参数缺失：缺少设备或告警类型"))
        d = q("SELECT device_id, name FROM devices WHERE device_id=? AND approved=1", (did,), one=True)
        if not d:
            return self.redirect(_with_flash(back, "err", "设备不存在或未认证"))
        if mode == "unack":
            # 解除确认 / 静默（撤销条 / 「已静默明细」的「解除」按钮）：删除 alert_ack 行，告警立刻回到「需关注」
            for k in kinds:
                qx("DELETE FROM alert_ack WHERE device_id=? AND kind=?", (did, k))
            audit(u["username"], "解除告警确认 / 静默", target=did,
                  detail="%s · %s" % ((d["name"] or "").strip() or did,
                                      "、".join(ALERT_KIND_NAMES.get(k, k) for k in kinds)), ip=ip)
            return self.redirect(_with_flash(back, "info", "已解除 %d 条告警的确认 / 静默" % len(kinds)))
        until = now() + ALERT_ACK_TTL[mode]
        for k in kinds:
            qx("INSERT INTO alert_ack(device_id, kind, acked_by, until) VALUES(?,?,?,?) "
               "ON CONFLICT(device_id,kind) DO UPDATE SET acked_by=excluded.acked_by, until=excluded.until",
               (did, k, u["username"], until))
        action = {"ack": "确认告警", "1h": "静默告警 1 小时", "24h": "静默告警 24 小时"}[mode]
        audit(u["username"], action, target=did,
              detail="%s · %s · 至 %s" % ((d["name"] or "").strip() or did,
                                          "、".join(ALERT_KIND_NAMES.get(k, k) for k in kinds),
                                          time.strftime("%Y-%m-%d %H:%M", time.localtime(until))), ip=ip)
        if mode == "ack":
            msg = "已确认 %d 条告警（30 分钟内不再提醒）" % len(kinds)
        else:
            msg = "已静默 %d 条告警（%s）" % (len(kinds), "1 小时" if mode == "1h" else "24 小时")
        # 带 undo 参数：页面顶部会出一条「撤销」条（app.js 几秒后自动淡出）
        return self.redirect(_with_flash(back, "info", msg) + "&" + urlencode(
            {"undo": "1", "undo_did": did, "undo_kinds": ",".join(kinds)}))

    def do_alerts_monpause(self, form, u):
        """暂停 / 恢复离线设备的告警监控：需要 approve 权限；暂停只影响离线告警（不进需关注、不推送），
        设备恢复上报（心跳）时 mon_paused 自动清 0。支持 pause / resume / resume_all。"""
        if "approve" not in PERM.get(u["role"], set()):
            return self._send(403, "forbidden", "text/plain; charset=utf-8")
        ip = client_ip(self)
        mode = (form.get("mode") or [""])[0].strip().lower()
        did = (form.get("device_id") or [""])[0].strip()
        back = self._safe_back((form.get("back") or [""])[0], allow=("/",), default="/")
        if mode not in ("pause", "resume", "resume_all"):
            return self.redirect(_with_flash(back, "err", "未知的暂停监控操作"))
        if mode == "resume_all":
            gid = fint(form, "gid")
            if gid > 0:
                n = q("UPDATE devices SET mon_paused=0 WHERE approved=1 AND mon_paused=1 AND group_id=?", (gid,))
            else:
                n = q("UPDATE devices SET mon_paused=0 WHERE approved=1 AND mon_paused=1")
            audit(u["username"], "恢复离线告警监控", target="%d 台" % (int(n or 0)),
                  detail="一键恢复当前范围暂停监控设备", ip=ip)
            return self.redirect(_with_flash(back, "info", "已恢复 %d 台设备的告警监控" % int(n or 0)))
        if not did:
            return self.redirect(_with_flash(back, "err", "参数缺失：缺少设备 ID"))
        d = q("SELECT device_id, name FROM devices WHERE device_id=? AND approved=1", (did,), one=True)
        if not d:
            return self.redirect(_with_flash(back, "err", "设备不存在或未认证"))
        val = 1 if mode == "pause" else 0
        q("UPDATE devices SET mon_paused=? WHERE device_id=? AND approved=1", (val, did))
        act = "暂停离线告警监控" if mode == "pause" else "恢复离线告警监控"
        audit(u["username"], act, target=did,
              detail=((d["name"] or "").strip() or did) + (" · 暂停期间离线不再提醒，恢复上报自动恢复" if mode == "pause" else " · 已恢复告警监控"), ip=ip)
        msg = ("已暂停该设备离线监控（恢复上报后自动恢复）" if mode == "pause" else "已恢复该设备告警监控")
        return self.redirect(_with_flash(back, "info", msg))

    def do_password(self, form, u):
        old = (form.get("old") or [""])[0]
        new = (form.get("new") or [""])[0]
        new2 = (form.get("new2") or [""])[0]
        row = q("SELECT * FROM users WHERE id=?", (u["uid"],), one=True)
        if not scrypt_verify(old, row["pass_hash"]):
            audit(u["username"], "修改密码", result="失败", detail="原密码错误", ip=client_ip(self))
            return self._send(400, tpl("me.html", {"USERMENU": self.umenu(u), "NAV": self.nav_html(u["role"], "/me"),
                                                   "CSRF": u["csrf"], "BANNER": '<div class="err"><span>⚠</span><span>原密码不正确</span></div>',
                                                   "ROLE": ROLES.get(u["role"], u["role"])}))
        uname = str(row["username"] or "").strip()
        pw_err = ""
        if not (8 <= len(new) <= 128) or new != new2:
            pw_err = "新密码需 8–128 位且两次输入一致"
        elif new == old:
            pw_err = "新密码不能与原密码相同"
        elif uname and new.strip().lower() == uname.lower():
            pw_err = "新密码不能与用户名相同"
        if pw_err:
            return self._send(400, tpl("me.html", {"USERMENU": self.umenu(u), "NAV": self.nav_html(u["role"], "/me"),
                                                   "CSRF": u["csrf"], "BANNER": '<div class="err"><span>⚠</span><span>%s</span></div>' % html.escape(pw_err),
                                                   "ROLE": ROLES.get(u["role"], u["role"])}))
        q("UPDATE users SET pass_hash=?, must_change=0 WHERE id=?", (scrypt_hash(new), u["uid"]))
        # 其他设备会话全部失效；当前会话轮换 sid（新 cookie）而不是原地保留旧 token
        srow = q("SELECT expires_at FROM sessions WHERE sid_hash=?", (u["sid_hash"],), one=True)
        extra = None
        if srow:
            new_sid = secrets.token_urlsafe(32)
            q("UPDATE sessions SET sid_hash=?, last_seen=? WHERE sid_hash=?",
              (sid_hash(new_sid), now(), u["sid_hash"]))
            q("DELETE FROM sessions WHERE uid=? AND sid_hash!=?", (u["uid"], sid_hash(new_sid)))
            extra = self.cookie_set(new_sid, max(60, int(srow["expires_at"]) - now()))
        else:
            q("DELETE FROM sessions WHERE uid=?", (u["uid"],))
            extra = self.cookie_clear()
        _remove_bootstrap_file_if_for(uname)
        audit(u["username"], "修改密码", detail="其他设备会话已失效，当前会话已轮换", ip=client_ip(self))
        return self.redirect("/?ok=1", extra)

    def _dd_404(self, did="", msg="没有找到这台设备"):
        did = (did or "").strip()[:128]
        extra = ""
        if did:
            extra = '<p class="nf-id">请求的 APK 设备号：<code>%s</code></p>' % html.escape(did)
        body = (
            '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            '<title>设备不存在 · 手机集群</title><link rel="stylesheet" href="/static/app.css">'
            '<style>'
            '.nf{max-width:620px;margin:9vh auto;padding:0 22px}'
            '.nf .card{padding:24px 24px 22px}'
            '.nf .k{font:600 11px var(--mono);letter-spacing:.14em;color:var(--dim2)}'
            '.nf h2{font-size:18px;margin:6px 0 8px;font-weight:600;color:var(--fg)}'
            '.nf p{color:var(--dim);font-size:12.5px;line-height:1.8;margin:0 0 8px}'
            '.nf code{font-family:var(--mono);color:var(--fg);background:var(--panel2);'
            'border:1px solid var(--line2);border-radius:5px;padding:1px 6px;overflow-wrap:anywhere}'
            '.nf .act{margin-top:14px;display:flex;gap:8px;flex-wrap:wrap}'
            '.nf .btn{display:inline-flex;align-items:center;height:32px;padding:0 13px;'
            'border:1px solid var(--line);border-radius:7px;background:var(--panel2);color:var(--fg);'
            'font-size:12px;text-decoration:none}'
            '.nf .btn:hover{border-color:color-mix(in srgb,var(--acc) 51%,var(--bg));'
            'background:color-mix(in srgb,var(--acc) 16%,var(--bg))}'
            '.nf .btn.p{background:color-mix(in srgb,var(--acc) 22%,var(--bg));'
            'border-color:color-mix(in srgb,var(--acc) 40%,var(--bg))}'
            '</style></head><body><main class="nf"><div class="card">'
            '<div class="k">404 · NOT FOUND</div><h2>设备不存在</h2>'
            '<p>' + html.escape(msg) + '</p>' + extra +
            '<div class="act"><a class="btn p" href="/devices">← 返回设备列表</a>'
            '<a class="btn" href="/">负载总览</a></div>'
            '</div></main></body></html>'
        )
        return self._send(404, body)


    def page_device_detail(self):
        u = self.require("view")
        if not u:
            return
        qs = parse_qs(urlparse(self.path).query)
        did = (qs.get("id") or [""])[0].strip()[:128]
        if not did:
            return self._dd_404("", "缺少 APK 设备号参数 id。请从设备列表进入，或在地址后补上 ?id=<device_id>。")
        row = q("SELECT d.*, g.id AS gid, g.name AS gname, g.template_id AS gtid "
                "FROM devices d LEFT JOIN groups g ON g.id=d.group_id WHERE d.device_id=?",
                (did,), one=True)
        if not row:
            return self._dd_404(did)
        tnow = now()
        info = (qs.get("info") or [""])[0].strip()[:200]
        err = (qs.get("err") or [""])[0].strip()[:200]
        if err:
            flash = ('<div class="flash err" role="alert">⚠ %s</div>' % html.escape(err))
        elif info:
            flash = ('<div class="flash" role="status">✓ %s</div>' % html.escape(info))
        else:
            flash = ""
        try:
            auto = int((qs.get("auto") or ["0"])[0] or 0)
        except Exception:
            auto = 0
        if auto not in (30, 60, 120):
            auto = 0

        def esc(v):
            return html.escape(str(v if v is not None else ""))

        def _int(v):
            try:
                if isinstance(v, bool):
                    return int(v)
                return int(float(v))
            except Exception:
                return None

        def _ago(ts):
            if not ts:
                return "—"
            d = tnow - ts
            if d < 0:
                d = 0
            if d < 60:
                return "刚刚"
            if d < 3600:
                return "%d 分钟前" % (d // 60)
            if d < 86400:
                return "%d 小时前" % (d // 3600)
            return "%d 天前" % (d // 86400)

        def _abs(ts, fmt="%Y-%m-%d %H:%M:%S"):
            return time.strftime(fmt, time.localtime(ts)) if ts else ""

        def _uptime(s):
            if s is None:
                return "—"
            if s < 0:
                s = 0
            d, r = divmod(s, 86400)
            h, r = divmod(r, 3600)
            m = r // 60
            if d:
                return "%d 天 %d 时 %d 分" % (d, h, m)
            if h:
                return "%d 时 %d 分" % (h, m)
            if m:
                return "%d 分" % m
            return "%d 秒" % s

        def _bytes(n):
            try:
                n = float(n)
            except Exception:
                return None
            if n < 0:
                n = 0.0
            if n < 1024:
                return "%d B" % int(n)
            for unit in ("KB", "MB", "GB", "TB"):
                n /= 1024.0
                if n < 1024 or unit == "TB":
                    return "%.1f %s" % (n, unit)
            return None

        def _show(v, mono=False):
            if v is None or str(v).strip() == "":
                return '<span class="nil">—</span>'
            return ('<span class="mono">%s</span>' % esc(v)) if mono else esc(v)

        def _truthy(v):
            if isinstance(v, str):
                return v.strip().lower() not in ("", "0", "false", "off", "no")
            return bool(v)

        # ---------- 设备身份 ----------
        device_id = str(row["device_id"] or "")
        name = str(row["name"] or "").strip()
        disp = name or device_id
        approved = bool(row["approved"])
        last_seen = _int(row["last_seen"]) or 0
        created = _int(row["created_at"]) or 0
        live = _device_online(approved, last_seen, row["online_win"], tnow)
        status_pill = ('<span class="st on"><i class="dot"></i>在线</span>' if live
                       else '<span class="st off"><i class="dot"></i>离线</span>')
        auth_badge = ('<span class="pill ok">已认证</span>' if approved
                      else '<span class="pill warn">待认证</span>')
        # 配置待生效：与设备页 / CSV 同一口径（新协议按 cfg_applied_version 回执；旧 APK 保守按 last_seen < cfg_changed_at）
        cfg_changed_at = _int(row["cfg_changed_at"]) or 0
        cfg_pending = bool(approved and _cfg_pending_row(row))
        if not approved:
            cfg_pill = ""
            cfg_state_txt = "—"
        elif cfg_pending:
            _cct = esc(_abs(cfg_changed_at, "%Y-%m-%d %H:%M:%S"))
            cfg_pill = ('<a class="pill warn" href="/devices?fcfg=pending" '
                        'title="配置已于 %s 变更，设备尚未按新配置上报（点击看全部待生效设备）">配置待生效</a>' % _cct)
            cfg_state_txt = ('<a class="lnk" href="/devices?fcfg=pending" title="配置已于 %s 变更，设备尚未按新配置上报">配置待生效</a>'
                             % _cct)
        else:
            _cct_t = (" · 变更于 " + esc(_abs(cfg_changed_at, "%Y-%m-%d %H:%M"))) if cfg_changed_at else ""
            cfg_pill = '<span class="pill ok" title="设备已按最新配置上报">配置已生效</span>'
            cfg_state_txt = '<span class="mono">配置已生效</span><span class="rel">%s</span>' % _cct_t
        qdid = quote(device_id, safe="")
        url_devices = "/devices?q=" + qdid
        url_dispatch = "/dispatch?q=" + qdid
        url_dash = "/?q=" + qdid
        can_dispatch = "dispatch" in PERM.get(u["role"], set())
        dispatch_link = ('<a class="btnlink" href="%s">去下发页</a>' % esc(url_dispatch)) if can_dispatch else ""
        _auto_links = []
        for _av, _al in ((0, "关"), (30, "30s"), (60, "60s"), (120, "2m")):
            if _av == auto:
                _auto_links.append('<span class="on">%s</span>' % _al)
            else:
                _p = {"id": device_id}
                if _av:
                    _p["auto"] = str(_av)
                _auto_links.append('<a href="%s">%s</a>' % (
                    html.escape("/device?" + urlencode(_p)), _al))
        auto_html = '<span class="auto-links">自动刷新：%s</span>' % " · ".join(_auto_links)
        auto_meta = ('<meta http-equiv="refresh" content="%d; url=%s">' % (auto, html.escape(_strip_flash(self.path)))) if auto else ""

        gid = _int(row["gid"]) or 0
        gname = str(row["gname"] or "").strip()
        gtid = _int(row["gtid"]) or 0
        if gid > 0:
            group_html = '<a class="lnk" href="/devices?fgroup=%d">%s</a>' % (
                gid, esc(gname or ("分组 #%d" % gid)))
        else:
            group_html = ('<a class="lnk mut" href="/devices?fgroup=-1" '
                          'title="查看未分组设备">未分组</a>')

        # ---------- 编辑设备信息（详情页内联；仅 approve 权限可见，POST 到现有 /devices/group） ----------
        edit_html = ""
        if "approve" in PERM.get(u["role"], set()):
            gopts = ['<option value="0"%s>未分组</option>' % (" selected" if gid == 0 else "")]
            for gg in q("SELECT id, name FROM groups ORDER BY sort, id"):
                ogid = _int(gg["id"]) or 0
                gopts.append('<option value="%d"%s>%s</option>' % (
                    ogid, " selected" if ogid == gid else "", esc(gg["name"])))
            back_edit = "/device?id=" + qdid + (("&auto=%d" % auto) if auto else "")
            edit_html = (
                '<details class="editbox">'
                '<summary><span class="eb-ico" aria-hidden="true">✎</span>编辑设备信息'
                '<span class="eb-hint">分组 / 位置 / ADB 序列号 / 备注 · 保存后回到本页</span></summary>'
                '<form class="editform" method="post" action="/devices/group">'
                '<input type="hidden" name="csrf" value="' + esc(u["csrf"]) + '">'
                '<input type="hidden" name="device_id" value="' + esc(device_id) + '">'
                '<input type="hidden" name="back" value="' + esc(back_edit) + '">'
                '<input type="hidden" name="old_name" value="' + esc(name) + '">'
                '<input type="hidden" name="old_note" value="' + esc(row["note"] or "") + '">'
                '<input type="hidden" name="old_pos" value="' + str(int(row["pos"] or 0)) + '">'
                '<div class="field"><label for="ed-g">分组</label><select id="ed-g" name="group_id">'
                + "".join(gopts) + '</select></div>'
                '<div class="field"><label for="ed-pos">位置</label><input id="ed-pos" type="text" name="pos" value="'
                + (str(int(row["pos"] or 0)) if int(row["pos"] or 0) else "")
                + '" inputmode="numeric" pattern="[0-9]*" maxlength="5" placeholder="数字，可留空"></div>'
                '<div class="field"><label for="ed-n">ADB 序列号</label><input id="ed-n" type="text" name="name" value="'
                + esc(name) + '" maxlength="32" placeholder="ADB 序列号"></div>'
                '<div class="field note"><label for="ed-note">备注</label><input id="ed-note" type="text" name="note" value="'
                + esc(row["note"] or "") + '" maxlength="120" placeholder="可留空"></div>'
                '<button class="primary save" type="submit">保存</button>'
                '</form></details>'
            )

        # ---------- 删除设备（仅 token 权限；POST /devices/delete 会先到服务端确认页） ----------
        delete_html = ""
        if "token" in PERM.get(u["role"], set()):
            del_back = "/device?id=" + qdid + (("&auto=%d" % auto) if auto else "")
            delete_html = (
                '<form method="post" action="/devices/delete">'
                '<input type="hidden" name="csrf" value="' + esc(u["csrf"]) + '">'
                '<input type="hidden" name="device_id" value="' + esc(device_id) + '">'
                '<input type="hidden" name="back" value="' + esc(del_back) + '">'
                '<button type="submit" class="btnlink del" title="永久删除设备记录、单设备配置与历史数据（不可恢复）">删除设备</button></form>'
            )

        # ---------- 三层配置原始数据（来源判断只看原始 json，不看替换后的 rtmp） ----------
        base = self.base_full() or {}
        tplcfg = self.cfg_of_template(gtid) if gtid else {}
        if not isinstance(tplcfg, dict):
            tplcfg = {}
        tname = ""
        if gtid:
            trow = q("SELECT name FROM templates WHERE id=?", (gtid,), one=True)
            if trow:
                tname = str(trow["name"] or "").strip()
        orow = q("SELECT json, version, updated_at FROM device_cfg WHERE device_id=?",
                 (device_id,), one=True)
        ovcfg = {}
        ov_ver = 0
        ov_upd = 0
        if orow is not None:
            try:
                _j = json.loads(orow["json"] or "{}")
                if isinstance(_j, dict):
                    ovcfg = _j
            except Exception:
                ovcfg = {}
            ov_ver = _int(orow["version"]) or 0
            ov_upd = _int(orow["updated_at"]) or 0
        eff = self.cfg_for(device_id) or {}

        def _has(d, k):
            # 与 cfg_for 的模板合并一致：空串 / None 不算覆盖
            return k in d and d[k] not in ("", None)

        def _src(keys):
            if isinstance(keys, str):
                keys = (keys,)
            ov_hits = [k for k in keys if _has(ovcfg, k)]
            if len(ov_hits) == len(keys):
                return "ov"
            if ov_hits:
                return "mix"  # 复合字段只有一部分来自单设备覆盖
            tpl_hits = [k for k in keys if _has(tplcfg, k)]
            if len(tpl_hits) == len(keys):
                return "grp"
            if tpl_hits:
                return "mix"
            return "base"

        def _badge(keys):
            s = _src(keys)
            if s == "ov":
                return '<span class="sb ov">单设备覆盖</span>'
            if s == "mix":
                return '<span class="sb grp" title="该字段由多层配置拼接生效">混合来源</span>'
            if s == "grp":
                return '<span class="sb grp">分组模板「%s」</span>' % esc(tname or ("#%d" % gtid))
            return '<span class="sb base">全局默认</span>'

        # ---------- 当前生效配置表 ----------
        def _nil():
            return '<span class="nil">—</span>'

        def _unit(v, unit):
            if v is None or v == "":
                return _nil()
            return '<span class="mono">%s</span><span class="unit">%s</span>' % (esc(v), esc(unit))

        def _bool(v):
            if v is None or v == "":
                return _nil()
            if _truthy(v):
                return '<span class="bool on">开启</span>'
            return '<span class="bool off">关闭</span>'

        def _codec(v):
            if v is None or v == "":
                return _nil()
            cvs = str(v).strip().lower()
            if cvs == "h264":
                return '<span class="mono">H.264</span>'
            if cvs == "h265":
                return '<span class="mono">H.265</span>'
            return '<span class="mono">%s</span>' % esc(v)

        crow = []

        def add_field(label, code, val_html, src_keys, note=""):
            crow.append(
                '<tr><td class="cf-f"><span class="cf-l">%s</span><span class="cf-c">%s</span></td>'
                '<td class="cf-v">%s%s</td><td class="cf-s">%s</td></tr>'
                % (esc(label), esc(code), val_html,
                   ('<div class="cf-note">%s</div>' % note) if note else "",
                   _badge(src_keys)))

        rtmp_eff = eff.get("rtmp")
        if _has(ovcfg, "rtmp"):
            rtmp_raw = ovcfg.get("rtmp")
        elif _has(tplcfg, "rtmp"):
            rtmp_raw = tplcfg.get("rtmp")
        else:
            rtmp_raw = base.get("rtmp")
        rtmp_note = ""
        if isinstance(rtmp_raw, str) and ("{device_id}" in rtmp_raw or "{name}" in rtmp_raw):
            # cfg_for 一定把 {device_id} / {name} 替换为「ADB 序列号 or APK 设备号」，不存在保留原样的分支
            rtmp_note = "占位符已按 ADB 序列号替换；未填 ADB 序列号时替换为 APK 设备号（与 cfg_for 一致）"
        if rtmp_eff in (None, ""):
            rtmp_val = '<span class="nil">—（未设置推流地址）</span>'
        else:
            rtmp_val = '<span class="cf-rtmp">%s</span>' % esc(rtmp_eff)
        add_field("推流地址", "rtmp", rtmp_val, "rtmp", rtmp_note)

        w, h = eff.get("width"), eff.get("height")
        if w in (None, "") and h in (None, ""):
            res_val = _nil()
        else:
            res_val = '<span class="mono">%s × %s</span>' % (
                esc(w if w not in (None, "") else "—"),
                esc(h if h not in (None, "") else "—"))
        add_field("分辨率", "width × height", res_val, ("width", "height"))
        add_field("帧率", "fps", _unit(eff.get("fps"), "fps"), "fps")
        add_field("码率", "bitrate_kbps", _unit(eff.get("bitrate_kbps"), "kbps"), "bitrate_kbps")
        _codec_v = str(eff.get("codec") or "").strip().lower()
        add_field("编码", "codec", _codec(eff.get("codec")), "codec",
                  note=("APK 暂不支持 H.265" if _codec_v == "h265" else ""))
        add_field("关键帧间隔", "gop", _unit(eff.get("gop"), "帧"), "gop")
        add_field("音频采样率", "audio_rate", _unit(eff.get("audio_rate"), "Hz"), "audio_rate",
                  note="APK 4.4 不读取该字段（仅保存记录）")
        add_field("音频码率", "audio_kbps", _unit(eff.get("audio_kbps"), "kbps"), "audio_kbps",
                  note="APK 4.4 不读取该字段（仅保存记录）")
        add_field("上报间隔", "report_sec", _unit(eff.get("report_sec"), "秒"), "report_sec")
        add_field("CPU 上限", "cpu_limit", _unit(eff.get("cpu_limit"), "%"), "cpu_limit")
        add_field("温度上限", "temp_limit", _unit(eff.get("temp_limit"), "°C"), "temp_limit")
        add_field("低电停推", "battery_stop", _unit(eff.get("battery_stop"), "%"), "battery_stop")
        add_field("自动开始", "auto_start", _bool(eff.get("auto_start")), "auto_start")
        add_field("断线重连", "reconnect", _bool(eff.get("reconnect")), "reconnect")
        add_field("息屏推流", "screen_off", _bool(eff.get("screen_off")), "screen_off",
                  note="APK 暂未读取，仅保存记录")
        cfg_rows = "".join(crow)

        # ---------- 实时指标 ----------
        def _mbar(pct, cls):
            try:
                p = int(round(float(pct)))
            except Exception:
                p = 0
            p = max(0, min(100, p))
            return '<span class="bar %s"><i style="width:%d%%"></i></span>' % (cls, p)

        cpu_limit = _int(eff.get("cpu_limit"))
        if cpu_limit is None:
            cpu_limit = 70
        temp_limit = _int(eff.get("temp_limit"))
        if temp_limit is None:
            temp_limit = 45
        bat_stop = _int(eff.get("battery_stop"))
        if bat_stop is None:
            bat_stop = 20

        def _met(label, en, raw, unit, sub, mode):
            v = _int(raw)
            if v is None:
                return ('<div class="met none"><div class="met-h"><span class="met-k">%s</span>'
                        '<span class="met-e">%s</span></div><div class="met-v">—</div>'
                        '<span class="bar"><i style="width:0"></i></span>'
                        '<div class="met-s">暂无上报</div></div>' % (esc(label), esc(en)))
            if mode == "cpu":
                cls = "bad" if v >= cpu_limit else ("warn" if v >= max(0, cpu_limit - 10) else "ok")
                p = v
            elif mode == "pct":
                cls = "bad" if v >= 80 else ("warn" if v >= 60 else "ok")
                p = v
            elif mode == "tmp":
                cls = "bad" if v >= temp_limit else ("warn" if v >= temp_limit - 5 else "ok")
                p = v * 100.0 / max(60.0, float(temp_limit))
            else:
                cls = "bad" if v < bat_stop else ("warn" if v < bat_stop + 10 else "ok")
                p = v
            return ('<div class="met"><div class="met-h"><span class="met-k">%s</span>'
                    '<span class="met-e">%s</span></div>'
                    '<div class="met-v"><b>%s</b><small>%s</small></div>'
                    '%s<div class="met-s">%s</div></div>'
                    % (esc(label), esc(en), esc(v), esc(unit), _mbar(p, cls), sub))

        metrics = "".join([
            _met("CPU", "cpu", row["cpu"], "%", "上限 %d%%（超限告警）" % cpu_limit, "cpu"),
            _met("内存", "mem", row["mem"], "%", "告警 ≥80% · 偏高 ≥60%", "pct"),
            _met("存储", "disk", row["disk"], "%", "告警 ≥80% · 偏高 ≥60%", "pct"),
            _met("温度", "temp", row["temp"], "°C", "上限 %d°C" % temp_limit, "tmp"),
            _met("电量", "battery", row["battery"], "%", "低电 < %d%% 停推" % bat_stop, "bat"),
        ])

        # ---------- 设备信息 ----------
        created_at = esc(_abs(created, "%Y-%m-%d %H:%M")) if created else '<span class="nil">—</span>'
        created_rel = esc(_ago(created)) if created else ""
        if last_seen:
            last_seen_rel = esc(_ago(last_seen))
            last_seen_abs = esc(_abs(last_seen))
        else:
            last_seen_rel = '<span class="nil">—</span>'
            last_seen_abs = "从未上报"
        up_v = _int(row["uptime_s"])
        uptime_html = esc(_uptime(up_v))
        state_raw = str(row["state"] or "").strip()
        state_txt = ('<span class="mono">%s</span>' % esc(state_raw)) if state_raw else _nil()

        rx = _int(row["rx"])
        tx = _int(row["tx"])
        if rx is None and tx is None:
            traffic_html = _nil()
        else:
            parts = ['<span class="mono">rx %s</span>' % ("—" if rx is None else "{:,}".format(rx)),
                     '<span class="mono">tx %s</span>' % ("—" if tx is None else "{:,}".format(tx))]
            human_bits = []
            if rx is not None:
                hb = _bytes(rx)
                if hb:
                    human_bits.append("rx " + hb)
            if tx is not None:
                hb = _bytes(tx)
                if hb:
                    human_bits.append("tx " + hb)
            traffic_html = " / ".join(parts)
            if human_bits:
                traffic_html += ('<span class="rel">按字节估算：%s（APK 每次上报是自上次以来的增量）</span>'
                                 % esc(" / ".join(human_bits)))

        # ---------- 配置层级快照 ----------
        def _kv(k, v_html):
            return ('<div class="ly-kv"><span class="ly-k">%s</span><span class="ly-v">%s</span></div>'
                    % (esc(k), v_html))

        def _cfg_summary(c):
            rtmp_s = c.get("rtmp")
            line1 = (('<span class="mono">%s</span>' % esc(rtmp_s)) if rtmp_s not in (None, "")
                     else '<span class="nil">推流地址未设置</span>')

            def _x(k):
                return esc(c.get(k) if c.get(k) not in (None, "") else "—")

            line2 = ('<span class="mono">%s×%s · %sfps · %skbps · %s</span>'
                     % (_x("width"), _x("height"), _x("fps"), _x("bitrate_kbps"), _x("codec")))
            line3 = ('<span class="mono">上报 %ss · CPU 告警≥%s%% · 温度告警≥%s°C · 低电停推<%s%%</span>'
                     % (_x("report_sec"), _x("cpu_limit"), _x("temp_limit"), _x("battery_stop")))
            return _kv("rtmp", line1) + _kv("画面", line2) + _kv("保护", line3)

        layer_base = (
            '<div class="layer base">'
            '<div class="ly-top"><span class="ly-idx">1</span><span class="ly-t">全局默认</span>'
            '<span class="ly-tag">兜底</span></div>'
            '<div class="ly-body">%s'
            '<div class="ly-foot">%s<a href="/templates">模板页</a><span class="dot-sep">·</span>全局设置</div>'
            '</div></div>' % (_cfg_summary(base), ('<a href="/dispatch">下发页</a><span class="dot-sep">·</span>' if can_dispatch else ""))
        )

        n_tpl = sum(1 for k, v in tplcfg.items() if v not in ("", None))
        if gid > 0:
            g_link = '<a class="lnk" href="/devices?fgroup=%d">%s</a>' % (
                gid, esc(gname or ("分组 #%d" % gid)))
        else:
            g_link = '<span class="nil">未分组</span>'
        if gtid and tname and n_tpl:
            g_body = (_kv("分组", g_link)
                      + _kv("模板", '<a class="lnk" href="/templates#tpl-%d">%s</a>' % (gtid, esc(tname)))
                      + _cfg_summary(tplcfg)
                      + ('<div class="ly-foot"><a href="/templates#tpl-%d">查看模板</a>'
                         '<span class="dot-sep">·</span>非空 %d 字段</div>' % (gtid, n_tpl)))
            g_tag = "已绑定 · %d 字段" % n_tpl
        elif gtid and tname:
            g_body = (_kv("分组", g_link)
                      + _kv("模板", '<a class="lnk" href="/templates#tpl-%d">%s</a>' % (gtid, esc(tname)))
                      + '<div class="ly-empty">模板内容为空，回退全局默认。</div>')
            g_tag = "模板为空"
        elif gtid:
            g_body = (_kv("分组", g_link)
                      + '<div class="ly-empty">分组指向的模板 #%d 已不存在，回退全局默认。</div>' % gtid)
            g_tag = "模板缺失"
        elif gid > 0:
            g_body = (_kv("分组", g_link)
                      + '<div class="ly-empty">该分组未绑定默认模板，回退全局默认。</div>')
            g_tag = "未绑定模板"
        else:
            g_body = (_kv("分组", g_link)
                      + '<div class="ly-empty">设备没有分组，直接沿用全局默认。</div>')
            g_tag = "未分组"
        layer_group = (
            '<div class="layer">'
            '<div class="ly-top"><span class="ly-idx">2</span><span class="ly-t">分组模板</span>'
            '<span class="ly-tag">%s</span></div>'
            '<div class="ly-body">%s</div></div>' % (esc(g_tag), g_body)
        )

        LABELS = {"rtmp": "推流地址", "width": "宽", "height": "高", "fps": "帧率",
                  "bitrate_kbps": "码率", "codec": "编码", "gop": "GOP",
                  "report_sec": "上报间隔", "cpu_limit": "CPU 上限", "temp_limit": "温度上限",
                  "battery_stop": "低电停推", "auto_start": "自动开始", "reconnect": "断线重连",
                  "screen_off": "息屏推流", "audio_rate": "音频采样", "audio_kbps": "音频码率"}
        ov_fields = [k for k, v in ovcfg.items() if v not in ("", None)]
        has_ov = bool(ov_fields)  # device_cfg 行存在但内容为空时不算“有覆盖”
        if has_ov:
            f_txt = "、".join(LABELS.get(k, str(k)) for k in ov_fields) if ov_fields else "（空覆盖）"
            upd_txt = ("%s（%s）" % (_abs(ov_upd, "%Y-%m-%d %H:%M"), _ago(ov_upd))) if ov_upd else ""
            o_body = (_kv("状态", '<span class="bool on">有单设备覆盖</span>')
                      + _kv("涉及字段", esc("%d 个" % len(ov_fields)))
                      + _kv("覆盖内容", esc(f_txt))
                      + (_kv("更新于", esc(upd_txt)) if upd_txt else "")
                      + _kv("版本", esc("v%d" % ov_ver)))
            if can_dispatch:
                o_body += (
                    '<form class="ly-clear" method="post" action="/devices/clear-cfg">'
                    '<input type="hidden" name="csrf" value="%s">'
                    '<input type="hidden" name="id" value="%s">'
                    '<button class="mini bad" title="删除该设备的独立配置，回退到分组模板或全局默认">'
                    '清除单设备覆盖</button></form>'
                    % (esc(u["csrf"]), esc(device_id)))
                o_body += '<div class="ly-foot">清除后 cfg_version+1，设备下次心跳生效</div>'
            else:
                o_body += '<div class="ly-foot">当前角色无 dispatch 权限，不能清除覆盖</div>'
            o_tag = "有 · %d 字段" % len(ov_fields)
            o_cls = "layer ov"
        else:
            if can_dispatch:
                o_body = ('<div class="ly-empty">该设备没有单设备覆盖，完全沿用分组模板 / 全局默认。</div>'
                          '<div class="ly-foot">如需给单台设备定专属参数，可在<a href="/dispatch">下发页</a>'
                          '勾选这台设备后应用模板。</div>')
            else:
                o_body = ('<div class="ly-empty">该设备没有单设备覆盖，完全沿用分组模板 / 全局默认。</div>'
                          '<div class="ly-foot">当前角色无 dispatch 权限，不能给设备下发专属参数。</div>')
            o_tag = "无"
            o_cls = "layer"
        layer_override = (
            '<div class="%s">'
            '<div class="ly-top"><span class="ly-idx">3</span><span class="ly-t">单设备覆盖</span>'
            '<span class="ly-tag">%s</span></div>'
            '<div class="ly-body">%s</div></div>' % (o_cls, esc(o_tag), o_body)
        )

        # ---------- 编辑单设备覆盖（详情页折叠表单；dispatch 权限；POST /device/override） ----------
        override_edit_html = ""
        if can_dispatch:
            if orow is not None:
                _ov_raw = orow["json"] or ""
                try:
                    _ovj = json.loads(_ov_raw)
                    _ovtext = json.dumps(_ovj, ensure_ascii=False, indent=2) if isinstance(_ovj, dict) else _ov_raw
                except Exception:
                    _ovtext = _ov_raw
                _ovstate = "当前覆盖 v%d" % ov_ver
            else:
                _ovtext = ""
                _ovstate = "当前无覆盖（保存后创建）"
            _ov_placeholder = '例如：{"rtmp": "rtmp://host/live/{device_id}", "fps": 25, "auto_start": true}'
            _ov_back = "/device?id=" + qdid + (("&auto=%d" % auto) if auto else "")
            override_edit_html = (
                '<details class="editbox ovbox">'
                '<summary><span class="eb-ico" aria-hidden="true">✎</span>编辑单设备覆盖'
                '<span class="eb-hint">整份覆盖 JSON · ≤16KB · 保存后回到本页</span></summary>'
                '<form class="ovform" method="post" action="/device/override">'
                '<input type="hidden" name="csrf" value="' + esc(u["csrf"]) + '">'
                '<input type="hidden" name="device_id" value="' + esc(device_id) + '">'
                '<input type="hidden" name="back" value="' + esc(_ov_back) + '">'
                '<label for="ov-json">单设备覆盖 JSON（' + esc(_ovstate) + '）</label>'
                '<textarea id="ov-json" name="json" spellcheck="false" rows="10" placeholder="'
                + esc(_ov_placeholder) + '">' + esc(_ovtext) + '</textarea>'
                '<div class="ovhint">可用字段（键白名单）：' + esc("、".join(OVERRIDE_KEYS)) + '<br>'
                '数值范围：width / height 64–4096 · fps 1–60 · bitrate_kbps 100–50000 · gop 1–60 · '
                'report_sec 30–86400 · cpu_limit 1–100 · temp_limit 20–100 · battery_stop 0–100；'
                'codec 仅 h264 / h265；auto_start / reconnect / screen_off 为 true / false；rtmp 为字符串（≤512）。'
                '<div class="ov-cap" role="note"><b>字段能力提示</b>：以上是保存与校验范围，不代表 APK 全部读取。'
                '<br><code>codec=h265</code>、<code>screen_off</code>：APK 当前不读取，仅保存记录（未生效）。'
                '<br>其余字段仍按心跳下发规则生效；仅保存的记录不会使该能力在 APK 中生效。</div>'
                '留空或 {} 不会保存（要删除覆盖请用上方「清除单设备覆盖」）。保存会以整份 JSON 覆盖原单设备覆盖'
                '（version+1、cfg_version+1），设备下次心跳生效。</div>'
                '<button class="primary save" type="submit">保存单设备覆盖</button>'
                '</form></details>'
            )

        # ---------- 最近操作 / 事件（仅 audit 权限可查询 / 渲染；无权限只给提示） ----------
        can_audit = "audit" in PERM.get(u["role"], set())
        events_html = ""
        events_r = ""
        if can_audit:
            # 批量 / 下发 / 清理等审计 detail 里设备统一写成「显示名（device_id）」（_dev_brief），
            # 这里按同样的「（device_id）」格式精确匹配：既命中带 ADB 序列号的明细，也不会把
            # device_id 只是子串的另一台设备的事件串进来（旧写法 %device_id% 会误命中）。
            _like_did = ("%（" + device_id.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "）%")
            _batch_actions = ("批量批准设备", "批量修改设备分组", "批量吊销设备令牌", "清理已吊销设备", "一键下发模板",
                              "批量修改设备备注", "批量清除单设备覆盖", "批量删除设备")
            # 拆两条查询，避免 200k audit 行全表扫描：
            #   1) target=? OR actor=?：走 idx_audit_target / idx_audit_actor，按 ts/id 倒序取 15；
            #   2) 批量 / 下发类 action + 近 7 天时间窗 + detail LIKE：走 (action, ts) 复合索引。
            # 合并去重后按 ts/id 倒序取前 15（与拆前语义一致，只是批量明细回溯限定 7 天）。
            _ev_a = q("SELECT id, ts, actor, action, detail, result FROM audit "
                      "WHERE target=? OR actor=? ORDER BY ts DESC, id DESC LIMIT 15",
                      (device_id, "device:" + device_id))
            _ev_b = q("SELECT id, ts, actor, action, detail, result FROM audit "
                      "WHERE action IN (" + ",".join("?" * len(_batch_actions)) +
                      ") AND ts>=? AND detail LIKE ? ESCAPE '\\' ORDER BY ts DESC, id DESC LIMIT 15",
                      _batch_actions + (now() - 7 * 86400, _like_did))
            _ev_seen = set()
            evs = []
            for e in list(_ev_a) + list(_ev_b):
                _eid = e["id"]
                if _eid in _ev_seen:
                    continue
                _ev_seen.add(_eid)
                evs.append(e)
            evs.sort(key=lambda e: (e["ts"] or 0, e["id"] or 0), reverse=True)
            evs = evs[:15]
            ev_rows = []
            for e in evs:
                ets = _int(e["ts"]) or 0
                lt = time.localtime(ets) if ets else time.localtime(tnow)
                e_show = time.strftime("%m-%d %H:%M:%S", lt) if ets else "—"
                e_abs = time.strftime("%Y-%m-%d %H:%M:%S", lt) if ets else ""
                actor = str(e["actor"] or "")
                action = str(e["action"] or "")
                detail = str(e["detail"] or "")
                result = str(e["result"] or "")
                rcls = "ok" if result == "成功" else ("bad" if result in ("失败", "拒绝") else "warn")
                if actor.startswith("device"):
                    who = '<span class="who sys" title="设备 / 系统来源">%s</span>' % esc(actor)
                else:
                    who = '<span class="who">%s</span>' % esc(actor or "(空)")
                det_h = ('<span class="ev-dt" title="%s">%s</span>'
                         % (esc(detail[:240]),
                            esc(detail[:4000] + ("…" if len(detail) > 4000 else "")))
                         if detail else '<span class="nil">—</span>')
                res_h = ('<span class="pill %s">%s</span>' % (rcls, esc(result))) if result \
                    else '<span class="nil">—</span>'
                ev_rows.append(
                    '<tr><td class="ev-t" title="%s">%s</td><td>%s</td><td>%s</td>'
                    '<td>%s</td><td>%s</td></tr>'
                    % (esc(e_abs), esc(e_show), who,
                       '<span class="ev-act">%s</span>' % esc(action or "—"), det_h, res_h))
            if not ev_rows:
                ev_rows.append(
                    '<tr class="ev-empty"><td colspan="5">该设备暂无相关操作 / 事件记录。'
                    '仅显示审计 target 为该设备、或近 7 天批量 / 下发事件明细中提到该设备号的记录（最近 15 条）。</td></tr>')
            events_html = ('<div class="wrapx"><table class="evt">'
                           '<caption class="sr">该设备最近操作与事件</caption>'
                           '<thead><tr><th scope="col">时间</th><th scope="col">操作人</th>'
                           '<th scope="col">动作</th><th scope="col">内容</th><th scope="col">结果</th></tr></thead>'
                           '<tbody>%s</tbody></table></div>' % "".join(ev_rows))
            _tl_url = "/audit?" + urlencode([("q", device_id), ("days", "30")])
            events_r = ('<span class="r">audit 最近 15 条 · target 为该设备 / 近 7 天批量或下发明细提到该设备'
                        ' · <a class="lnk" href="%s" title="在操作日志页按该设备号搜索近 30 天记录">查看完整时间线 →</a></span>'
                        % html.escape(_tl_url, quote=True))
        else:
            events_html = ('<div class="ev-deny" role="note">当前角色没有「操作日志」权限（audit），'
                           '无法查看该设备的操作 / 事件记录。</div>')

        # ---------- 当前码率（devices.bitrate_kbps，来自最近一次 /api/v1/report） ----------
        def _hnum(v):
            # 严格校验：只有能转成有限 float 的值才算有效；None / bool / NaN / inf / 脏字符串 → None
            if v is None or isinstance(v, bool):
                return None
            try:
                f = float(v)
            except Exception:
                return None
            if f != f or f in (float("inf"), float("-inf")):
                return None
            return f

        def _nf(v):
            r = round(float(v), 1)
            if abs(r - round(r)) < 0.05:
                return str(int(round(r)))
            return "%.1f" % r

        br_raw = row["bitrate_kbps"] if "bitrate_kbps" in row.keys() else None
        br_v = _hnum(br_raw)
        if br_v is None:
            bitrate_html = (
                '<div class="brline"><span class="met-k">当前码率</span>'
                '<span class="met-e">bitrate_kbps</span>'
                '<span class="br-v nil">—</span>'
                '<span class="br-note">最近一次上报未携带码率（旧版 APK 或未上报）</span></div>')
        else:
            bitrate_html = (
                '<div class="brline"><span class="met-k">当前码率</span>'
                '<span class="met-e">bitrate_kbps</span>'
                '<span class="br-v"><b>%s</b><small>kbps</small></span>'
                '<span class="br-note">最近一次上报的实时编码码率</span></div>'
                % esc(_nf(br_v)))

        # ---------- 近 24 小时趋势（device_history） ----------
        try:
            _hist = q(
                "SELECT ts, cpu, mem, disk, temp, battery, rx, tx FROM device_history "
                "WHERE device_id=? AND ts>=? ORDER BY ts DESC, id DESC LIMIT 500",
                (device_id, tnow - 86400))
            hist_rows = list(_hist)[::-1]
        except Exception:
            hist_rows = []

        n_hist = len(hist_rows)
        if n_hist:
            _t0 = _int(hist_rows[0]["ts"]) or 0
            _t1 = _int(hist_rows[-1]["ts"]) or 0
            _trunc = ('<span class="dot-sep">·</span>'
                      '<span class="tr-cal" style="color:var(--warn)">已达取样上限 500 条：仅显示最近 500 条，'
                      '覆盖区间以上述最早/最新为准</span>') if n_hist >= 500 else ""
            trend_meta = (
                '<div class="tr-meta">'
                '<span>近 24h 上报 / 样本 <b>%d</b> 条</span><span class="dot-sep">·</span>'
                '<span>最早 <span class="mono" title="%s">%s</span>（%s）</span>'
                '<span class="dot-sep">·</span>'
                '<span>最新 <span class="mono" title="%s">%s</span>（%s）</span>'
                '<span class="dot-sep">·</span>'
                '<span class="tr-cal">口径：每次 /api/v1/report 记 1 条，'
                '窗口 24h、最多 500 条，历史保留 7 天</span>%s'
                '</div>'
                % (n_hist,
                   esc(_abs(_t0)), esc(_abs(_t0, "%m-%d %H:%M")), esc(_ago(_t0)),
                   esc(_abs(_t1)), esc(_abs(_t1, "%m-%d %H:%M")), esc(_ago(_t1)), _trunc))
        else:
            trend_meta = (
                '<div class="tr-meta"><span>近 24h 上报 / 样本 <b>0</b> 条</span>'
                '<span class="dot-sep">·</span><span class="tr-cal">口径：每次 /api/v1/report 记 1 条，'
                '窗口 24h、最多 500 条，历史保留 7 天</span></div>')

        def _spark_svg(vals, color, ylo, yhi, ref, aria):
            # vals: [(ts, float), ...] 已按时间升序、只含通过 _hnum 的有效数值
            # 所有写进 SVG 属性的数字都由本函数用 %.1f 格式化；color 仅取内部常量
            W, H, PX, PY = 240.0, 62.0, 5.0, 7.0
            n = len(vals)
            ta, tb = vals[0][0], vals[-1][0]
            span = float(tb - ta)

            def _x(i, t):
                if n <= 1:
                    return W / 2.0
                if span <= 0:
                    return PX + (float(i) / float(n - 1)) * (W - 2.0 * PX)
                return PX + (float(t - ta) / span) * (W - 2.0 * PX)

            def _y(v):
                v = max(ylo, min(yhi, float(v)))
                if yhi <= ylo:
                    return H / 2.0
                return PY + (1.0 - (v - ylo) / (yhi - ylo)) * (H - 2.0 * PY)

            pts = [(_x(i, t), _y(v)) for i, (t, v) in enumerate(vals)]
            out = ['<svg class="spark" viewBox="0 0 240 62" preserveAspectRatio="none" '
                   'role="img" aria-label="%s">' % esc(aria)]
            ry = _y(ref)
            out.append('<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="var(--line2)" '
                       'stroke-width="1" stroke-dasharray="4 4" vector-effect="non-scaling-stroke"/>'
                       % (0.0, ry, W, ry))
            if n >= 2:
                line = " ".join("%.1f,%.1f" % pt for pt in pts)
                area = line + " %.1f,%.1f %.1f,%.1f" % (pts[-1][0], H - PY, pts[0][0], H - PY)
                out.append('<polygon points="%s" fill="%s" opacity="0.12"/>' % (area, color))
                out.append('<polyline points="%s" fill="none" stroke="%s" stroke-width="1.6" '
                           'stroke-linecap="round" stroke-linejoin="round" '
                           'vector-effect="non-scaling-stroke"/>' % (line, color))
            lx, ly = pts[-1]
            out.append('<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="%s" '
                       'stroke-width="2" vector-effect="non-scaling-stroke"/>'
                       % (lx, max(0.0, ly - 5.0), lx, min(H, ly + 5.0), color))
            out.append('</svg>')
            return "".join(out)

        def _trend_card(label, en, key, unit, color, ylo, yhi, ref, kind):
            series = []
            for r in hist_rows:
                fv = _hnum(r[key])
                if fv is None:
                    continue
                series.append((_int(r["ts"]) or 0, fv))
            if not series:
                return ('<div class="tr-card empty"><div class="tr-top">'
                        '<span class="tr-k">%s</span><span class="tr-e">%s</span></div>'
                        '<div class="tr-v nil">—</div>'
                        '<div class="tr-empty">暂无历史样本（APK 下次上报后开始记录）</div></div>'
                        % (esc(label), esc(en)))
            vs = [v for _, v in series]
            cur = vs[-1]
            avg = sum(vs) / float(len(vs))
            lo, hi = min(vs), max(vs)
            if kind == "cpu":
                st = "bad" if cur >= cpu_limit else ("warn" if cur >= max(0, cpu_limit - 10) else "ok")
            elif kind == "pct":
                st = "bad" if cur >= 80 else ("warn" if cur >= 60 else "ok")
            elif kind == "tmp":
                st = "bad" if cur >= temp_limit else ("warn" if cur >= temp_limit - 5 else "ok")
            else:
                st = "bad" if cur < bat_stop else ("warn" if cur < bat_stop + 10 else "ok")
            return (
                '<div class="tr-card"><div class="tr-top"><span class="tr-k">%s</span>'
                '<span class="tr-e">%s</span></div>'
                '<div class="tr-v"><b class="%s">%s</b><small>%s</small></div>'
                '%s'
                '<div class="tr-stats">平均 <span class="mono">%s%s</span> · 范围 '
                '<span class="mono">%s~%s%s</span> · 有效 %d 条 · 参考线 %s%s</div></div>'
                % (esc(label), esc(en), st, esc(_nf(cur)), esc(unit),
                   _spark_svg(series, color, ylo, yhi, ref, "%s 近 24 小时趋势" % label),
                   esc(_nf(avg)), esc(unit),
                   esc(_nf(lo)), esc(_nf(hi)), esc(unit),
                   len(vs), esc(_nf(ref)), esc(unit)))

        if hist_rows:
            trend_body = '<div class="trend">' + "".join([
                _trend_card("CPU", "cpu", "cpu", "%", "var(--acc)",
                            0.0, 100.0, float(cpu_limit), "cpu"),
                _trend_card("内存", "mem", "mem", "%", "var(--acc)",
                            0.0, 100.0, 80.0, "pct"),
                _trend_card("温度", "temp", "temp", "°C", "var(--warn)",
                            0.0, max(60.0, float(temp_limit)), float(temp_limit), "tmp"),
                _trend_card("电量", "battery", "battery", "%", "var(--ok)",
                            0.0, 100.0, float(bat_stop), "bat"),
            ]) + '</div>'
        else:
            trend_body = (
                '<div class="tr-overall"><b>近 24 小时暂无历史样本</b>'
                '<span>历史数据随本次上线刚开始记录：APK 每次调用 /api/v1/report 上报后会写入一条，'
                '保留 7 天。等设备下次上报后刷新本页即可看到趋势图。</span></div>')

        _av = str(row["app_ver"] or "").strip()
        _latest_apk = latest_apk_ver()
        _latest_code = latest_apk_code()
        if _av:
            _avs = "v" + _av + ((" (%d)" % row["app_ver_code"]) if row["app_ver_code"] else "")
            if _latest_apk and _latest_code and row["app_ver_code"] and row["app_ver_code"] < _latest_code:
                _avs += " · 可升级到 v" + _latest_apk
            apk_ver_html = esc(_avs)
        else:
            apk_ver_html = '<span class="nil">未知（旧 APK 未上报）</span>'
        _bh = []
        if row["reconnect"] is not None:
            _bh.append("断流重连" + ("开" if row["reconnect"] else "关"))
        _ad_run = "未上报" if row["adaptive"] is None else ("开" if row["adaptive"] else "关")
        _ad_txt = "运行自适应" + _ad_run
        _bh.append(_ad_txt)
        _bhs = " · ".join(_bh)

        body = tpl("device_detail.html", {
            "TITLE": esc("%s · 设备详情 · 手机集群" % disp),
            "CFG_VERSION": esc(str(_int(row["cfg_version"]) or 0)),
            "USERMENU": self.umenu(u),
            "NAV": self.nav_html(u["role"], "/devices"),
            "FLASH": flash,
            "AUTO_META": auto_meta, "AUTO_HTML": auto_html,
            "DELETE_HTML": delete_html,
            "URL_DEVICES": esc(url_devices),
            "DISPATCH_LINK": dispatch_link,
            "URL_DASH": esc(url_dash),
            "HERO_NAME": esc(name) if name else '<span class="nil">未填 ADB 序列号</span>',
            "ADB_SERIAL": _show(name),
            "APK_DEV_ID": _show(device_id, mono=True),
            "DEV_ID": esc(device_id),
            "STATUS_PILL": status_pill,
            "AUTH_BADGE": auth_badge,
            "CFG_PILL": cfg_pill, "CFG_STATE_TXT": cfg_state_txt,
            "METRICS": metrics,
            "BITRATE_HTML": bitrate_html,
            "TREND_META": trend_meta,
            "TREND_BODY": trend_body,
            "GROUP_HTML": group_html,
            "EDIT_HTML": edit_html,
            "MODEL": _show(row["model"]),
            "ANDROID": _show(row["android"]),
            "APK_VER": apk_ver_html,
            "APK_BEHAVIOR": _show(_bhs),
            "REGION": _show(row["region"]),
            "LAST_IP": _show(row["last_ip"], mono=True),
            "STATE_TXT": state_txt,
            "CREATED_AT": created_at,
            "CREATED_REL": created_rel,
            "LAST_SEEN_REL": last_seen_rel,
            "LAST_SEEN_ABS": last_seen_abs,
            "UPTIME": uptime_html,
            "TRAFFIC_HTML": traffic_html,
            "POS": _show((str(int(row["pos"] or 0)) if int(row["pos"] or 0) else "")),
            "NOTE": _show(row["note"]),
            "CFG_ROWS": cfg_rows,
            "LAYER_BASE": layer_base,
            "LAYER_GROUP": layer_group,
            "LAYER_OVERRIDE": layer_override,
            "OVERRIDE_EDIT": override_edit_html,
            "EVENTS_R": events_r,
            "EVENTS": events_html,
            "GENERATED_AT": esc(time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(tnow))),
        })
        return self._send(200, body)

    def do_device_clear_cfg(self, form, u):
        # POST /devices/clear-cfg（字段 csrf, id）—— 登录 + CSRF 由 do_POST 统一校验后进来
        if "dispatch" not in PERM.get(u["role"], set()):
            return self._send(403, "forbidden", "text/plain; charset=utf-8")
        did = (((form.get("id") or form.get("device_id") or [""])[0]) or "").strip()[:128]
        ip = client_ip(self)
        if not did:
            return self._send(404, "设备不存在", "text/plain; charset=utf-8")
        drow = q("SELECT name, approved FROM devices WHERE device_id=?", (did,), one=True)
        if not drow:
            return self._send(404, "设备不存在", "text/plain; charset=utf-8")
        target = did  # 审计 target 统一用 APK 设备号，详情页按 target=device_id 精确匹配
        back = "/device?id=" + quote(did, safe="")
        if not drow["approved"]:
            audit(u["username"], "清除单设备覆盖", target=target, detail="设备未认证或已被吊销，不能清除配置覆盖", result="拒绝", ip=ip)
            return self.redirect(_with_flash(back, "err", "设备未认证或已被吊销，不能清除配置覆盖（未改动 cfg_version）"))
        orow = q("SELECT json, version FROM device_cfg WHERE device_id=?", (did,), one=True)
        if orow is None:
            audit(u["username"], "清除单设备覆盖", target=target,
                  detail="没有单设备覆盖（无需清除）", result="跳过", ip=ip)
            return self.redirect(_with_flash(back, "info", "没有单设备覆盖"))
        try:
            ov = json.loads(orow["json"] or "{}")
            fields = [k for k, v in ov.items() if v not in ("", None)] if isinstance(ov, dict) else []
        except Exception:
            fields = []
        # 单连接单事务：删除覆盖 + cfg_version+1 要么全成、要么全不成
        con = _db_raw_connect()
        try:
            con.execute("PRAGMA busy_timeout=5000")
            con.execute("PRAGMA synchronous=NORMAL")
            con.execute("BEGIN IMMEDIATE")
            con.execute("DELETE FROM device_cfg WHERE device_id=?", (did,))
            con.execute("UPDATE devices SET cfg_version=cfg_version+1 WHERE device_id=?", (did,))
            con.commit()
        except Exception:
            try:
                con.execute("ROLLBACK")
            except Exception:
                pass
            raise
        finally:
            try:
                con.close()
            except Exception:
                pass
        fallback = "全局默认"
        g = self.group_of(did)
        if g and g["template_id"]:
            trow = q("SELECT name FROM templates WHERE id=?", (g["template_id"],), one=True)
            if trow:
                fallback = "分组模板「%s」" % (trow["name"] or ("#" + str(g["template_id"])))
        detail = "删除单设备覆盖（%d 个字段）→ 回退%s，cfg_version+1，下次心跳生效" % (len(fields), fallback)
        audit(u["username"], "清除单设备覆盖", target=target, detail=detail, ip=ip)
        msg = "已清除单设备覆盖，回退%s，设备下次心跳生效" % fallback
        return self.redirect(_with_flash(back, "info", msg))

    def do_device_bulk_clear_cfg(self, form, u):
        # POST /devices/bulk-clear-cfg（字段 csrf, ids[], select_all, h_*）—— 权限同单台 clear-cfg = dispatch
        if "dispatch" not in PERM.get(u["role"], set()):
            return self._send(403, "forbidden", "text/plain; charset=utf-8")
        ip = client_ip(self)
        back = self._devices_back(form)
        ids, selall = self._devices_bulk_ids(form)
        if not ids:
            return self.redirect(_with_flash(back, "err", "请先勾选要清除覆盖的设备（或勾选「全选筛选结果」）"))
        valid = self._devices_approved_subset(ids)
        if not valid:
            return self.redirect(_with_flash(back, "err", "未找到可清除覆盖的已认证设备（可能已被吊销或删除）"))
        has_cfg = []
        for i in range(0, len(valid), 300):
            ch = valid[i:i + 300]
            got = {r["device_id"] for r in q(
                "SELECT device_id FROM device_cfg WHERE device_id IN (%s)" % ",".join("?" * len(ch)), tuple(ch))}
            has_cfg += [d for d in ch if d in got]
        if not has_cfg:
            return self.redirect(_with_flash(back, "err", "选中的已认证设备都没有单设备覆盖，无需清除"))
        # 事务内重新校验：只删除 approved=1 且仍有覆盖的设备，并只 bump 实际删除成功的那批；未批准 / 已吊销一律跳过并写审计
        con = _db_raw_connect()
        con.row_factory = sqlite3.Row
        deleted = 0
        done_ids = []
        err_msg = None
        try:
            con.execute("PRAGMA busy_timeout=5000")
            con.execute("PRAGMA synchronous=NORMAL")
            con.execute("BEGIN IMMEDIATE")
            for i in range(0, len(ids), 300):
                ch = ids[i:i + 300]
                ph = ",".join("?" for _ in ch)
                got = {r["device_id"] for r in con.execute(
                    "SELECT d.device_id FROM devices d JOIN device_cfg c ON c.device_id=d.device_id "
                    "WHERE d.approved=1 AND d.device_id IN (%s)" % ph, tuple(ch))}
                hit = [d for d in ch if d in got]
                if not hit:
                    continue
                ph2 = ",".join("?" for _ in hit)
                deleted += con.execute("DELETE FROM device_cfg WHERE device_id IN (%s)" % ph2, tuple(hit)).rowcount or 0
                con.execute("UPDATE devices SET cfg_version=cfg_version+1 WHERE approved=1 AND device_id IN (%s)" % ph2, tuple(hit))
                done_ids += hit
            if deleted <= 0:
                con.execute("ROLLBACK")
                err_msg = "没有可清除的可操作覆盖（设备未认证 / 已吊销 / 覆盖已被清除），未改动配置版本"
            else:
                con.commit()
        except Exception:
            try:
                con.execute("ROLLBACK")
            except Exception:
                pass
            raise
        finally:
            try:
                con.close()
            except Exception:
                pass
        _done_set = set(done_ids)
        skipped = [d for d in ids if d not in _done_set]
        if err_msg:
            audit(u["username"], "批量清除单设备覆盖", target="%d 个勾选" % len(ids), detail=err_msg, result="跳过", ip=ip)
            return self.redirect(_with_flash(back, "err", err_msg))
        audit(u["username"], "批量清除单设备覆盖", target="%d 台设备" % len(done_ids),
              detail="删除单设备覆盖 %d 条（涉及 %d 台已认证设备），回退各自分组模板 / 全局默认，cfg_version+1，下次心跳生效 · %s%s%s"
                     % (deleted, len(done_ids), self._dev_brief(done_ids, 20),
                        (" · 跳过 %d 个未认证 / 已吊销 / 无覆盖的勾选" % len(skipped)) if skipped else "",
                        " · 含全选筛选结果展开" if selall else ""), ip=ip)
        return self.redirect(_with_flash(back, "info", "已清除 %d 台设备的单设备覆盖（%d 条）%s"
                                         % (len(done_ids), deleted, ("；跳过 %d 个未认证 / 已吊销 / 无覆盖" % len(skipped)) if skipped else "")))

    def do_device_override(self, form, u):
        # POST /device/override（字段 csrf, device_id, json）—— 详情页「编辑单设备覆盖」，权限同 clear-cfg = dispatch
        if "dispatch" not in PERM.get(u["role"], set()):
            return self._send(403, "forbidden", "text/plain; charset=utf-8")
        did = (((form.get("device_id") or form.get("id") or [""])[0]) or "").strip()[:128]
        ip = client_ip(self)
        if not did:
            return self._send(404, "设备不存在", "text/plain; charset=utf-8")
        drow = q("SELECT name, approved FROM devices WHERE device_id=?", (did,), one=True)
        if not drow:
            return self._send(404, "设备不存在", "text/plain; charset=utf-8")
        back = self._safe_back((form.get("back") or [""])[0], ("/device", "/devices"),
                               "/device?id=" + quote(did, safe=""))
        if not drow["approved"]:
            audit(u["username"], "保存单设备覆盖", target=did, detail="设备未认证或已被吊销，拒绝保存覆盖", result="拒绝", ip=ip)
            return self.redirect(_with_flash(back, "err", "设备未认证或已被吊销，不能编辑单设备覆盖（未改动 cfg_version）"))
        text = (form.get("json") or form.get("override") or [""])[0]
        obj, err = parse_override_json(text)
        if err:
            return self.redirect(_with_flash(back, "err", err + "，未保存"))
        js = json.dumps(obj, ensure_ascii=False)
        ts = now()
        con = _db_raw_connect()
        con.row_factory = sqlite3.Row
        ver = 1
        err_msg = None
        try:
            con.execute("PRAGMA busy_timeout=5000")
            con.execute("PRAGMA synchronous=NORMAL")
            con.execute("BEGIN IMMEDIATE")
            dtx = con.execute("SELECT approved FROM devices WHERE device_id=?", (did,)).fetchone()
            if not dtx:
                con.execute("ROLLBACK")
                err_msg = "设备已不存在，未保存覆盖"
            elif not dtx["approved"]:
                con.execute("ROLLBACK")
                err_msg = "设备未认证或已被吊销，不能编辑单设备覆盖（未改动 cfg_version）"
            else:
                con.execute(
                    "INSERT INTO device_cfg(device_id,json,version,updated_at) VALUES(?,?,1,?) "
                    "ON CONFLICT(device_id) DO UPDATE SET json=excluded.json, version=device_cfg.version+1, "
                    "updated_at=excluded.updated_at", (did, js, ts))
                con.execute("UPDATE devices SET cfg_version=cfg_version+1 WHERE device_id=? AND approved=1", (did,))
                row = con.execute("SELECT version FROM device_cfg WHERE device_id=?", (did,)).fetchone()
                ver = int(row[0] or 0) if row else 1
                con.commit()
        except Exception:
            try:
                con.execute("ROLLBACK")
            except Exception:
                pass
            raise
        finally:
            try:
                con.close()
            except Exception:
                pass
        if err_msg:
            audit(u["username"], "保存单设备覆盖", target=did, detail=err_msg, result="拒绝", ip=ip)
            return self.redirect(_with_flash(back, "err", err_msg))
        saved_note = ""
        if obj.get("codec") == "h265" or "screen_off" in obj:
            saved_note = "；codec=h265 / screen_off 为 APK 当前不读取、仅保存记录（未生效）的字段"
        audit(u["username"], "保存单设备覆盖", target=did,
              detail="保存 %d 个字段（%s）· 覆盖 v%d，cfg_version+1，下次心跳生效%s"
                     % (len(obj), "、".join(obj.keys()), ver, saved_note), ip=ip)
        return self.redirect(_with_flash(back, "info",
                                         "已保存单设备覆盖（%d 个字段，v%d），设备下次心跳生效%s" % (len(obj), ver, saved_note)))


    def export_devices(self, _u=None):
        # GET /devices.csv?q=&fgroup=&st=&sort=&dir=  导出当前筛选结果（与 page_devices 同一套过滤/排序，不分页，最多 5000 条）
        # _u 仅为兼容 do_GET 里 `self.export_devices(u)`（那儿的 u 是 urlparse 结果）而保留，可传可不传
        u = self.require("view")
        if not u:
            return
        import csv
        import io
        qs = parse_qs(urlparse(self.path).query)
        kw = (qs.get("q") or [""])[0].strip()[:64]
        try:
            fgroup = int((qs.get("fgroup") or ["0"])[0] or 0)
        except Exception:
            fgroup = 0
        if fgroup < -1:
            fgroup = 0
        # 与 page_devices 同一口径：不存在的分组 id 归 0（不在 CSV 里留下非法筛选）
        try:
            _gids = {int(r["id"]) for r in q("SELECT id FROM groups")}
        except Exception:
            _gids = set()
        if fgroup > 0 and fgroup not in _gids:
            fgroup = 0
        st = (qs.get("st") or [""])[0]
        if st not in ("online", "offline"):
            st = ""
        fver = (qs.get("fver") or [""])[0].strip().lower()
        if fver not in ("old", "latest"):
            fver = ""
        latest_apk = latest_apk_ver()
        if not latest_apk:
            fver = ""
        fcfg = (qs.get("fcfg") or [""])[0].strip().lower()
        if fcfg != "pending":
            fcfg = ""
        SORT_KEYS = ("group", "pos", "device", "name", "note", "model", "cpu", "mem", "disk",
                     "temp", "battery", "state", "last_seen")
        sort = (qs.get("sort") or ["group"])[0].strip().lower()
        if sort not in SORT_KEYS:
            sort = "group"
        dr = (qs.get("dir") or [""])[0].strip().lower()
        if dr not in ("asc", "desc"):
            dr = "desc" if sort == "last_seen" else "asc"
        D = "DESC" if dr == "desc" else "ASC"
        cut = now()
        # 与 page_devices 完全同口径：同一 _devices_where（q/fgroup/st/fver/fcfg/alert）＋ _alert_scan 唯一告警来源
        alert = (qs.get("alert") or [""])[0].strip().lower()
        if alert not in ("hot", "temp", "low", "offline", "any"):
            alert = ""
        wsql, a = self._devices_where(kw, fgroup, st, fver, fcfg, alert=alert, tnow=cut)
        if sort == "group":
            # 未分组固定排最后，与 page_devices / 看板一致
            order = "(g.id IS NULL) ASC, g.sort %s, g.id %s, d.name %s, d.device_id %s" % (D, D, D, D)
        elif sort == "device":
            order = "d.device_id %s" % D
        elif sort == "name":
            order = ("(CASE WHEN TRIM(COALESCE(d.name,''))='' THEN d.device_id ELSE d.name END) %s, d.device_id %s"
                     % (D, D))
        elif sort == "pos":
            order = "(COALESCE(d.pos,0)=0) ASC, d.pos %s, d.device_id %s" % (D, D)
        elif sort == "note":
            order = "COALESCE(d.note,'') %s, d.device_id %s" % (D, D)
        elif sort == "model":
            order = "COALESCE(d.model,'') %s, d.device_id %s" % (D, D)
        elif sort == "state":
            order = ("(CASE WHEN d.last_seen IS NOT NULL AND d.last_seen>%d - COALESCE(CASE WHEN d.online_win>0 THEN d.online_win END,1800) THEN 0 ELSE 1 END) %s, "
                     "d.last_seen %s, d.device_id %s" % (cut, D, D, D))
        elif sort == "last_seen":
            order = "(d.last_seen IS NULL) ASC, d.last_seen %s, d.device_id %s" % (D, D)
        else:
            col = {"cpu": "d.cpu", "mem": "d.mem", "disk": "d.disk", "temp": "d.temp",
                   "battery": "d.battery"}[sort]
            order = "(%s IS NULL) ASC, %s %s, d.device_id %s" % (col, col, D, D)
        rows = q("SELECT d.*, g.name gname FROM devices d LEFT JOIN groups g ON g.id=d.group_id "
                 "WHERE " + wsql + " ORDER BY " + order + " LIMIT 5001", tuple(a))
        truncated = len(rows) > 5000
        if truncated:
            rows = rows[:5000]

        def cell(v):
            # CSV 公式注入防护：= + - @（以及制表符/回车）开头的单元格前加单引号
            s = "" if v is None else str(v)
            if s[:1] in ("=", "+", "-", "@", "\t", "\r"):
                s = "'" + s
            return s

        buf = io.StringIO()
        wr = csv.writer(buf, lineterminator="\r\n")
        wr.writerow(["APK 设备号", "ADB 序列号", "分组", "位置", "备注", "机型", "系统/安卓",
                     "APK版本", "APK versionCode", "断流重连", "自适应",
                     "CPU%", "内存%", "存储%", "温度℃", "电量%", "状态",
                     "上次上报", "最后IP", "本间隔rx", "本间隔tx", "开机时长s", "配置状态"])
        for r in rows:
            live = _device_online(r["approved"], r["last_seen"], r["online_win"])
            last_seen = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(r["last_seen"])) if r["last_seen"] else ""
            wr.writerow([cell(x) for x in (
                r["device_id"], (r["name"] or "").strip(), r["gname"] or "未分组",
                ("" if not int(r["pos"] or 0) else int(r["pos"] or 0)), (r["note"] or "").strip(),
                r["model"] or "", r["android"] or "",
                r["app_ver"] or "",
                ("" if not r["app_ver_code"] else r["app_ver_code"]),
                ("" if r["reconnect"] is None else ("开" if r["reconnect"] else "关")),
                ("" if r["adaptive"] is None else ("开" if r["adaptive"] else "关")),
                "" if r["cpu"] is None else r["cpu"],
                "" if r["mem"] is None else r["mem"],
                "" if r["disk"] is None else r["disk"],
                "" if r["temp"] is None else r["temp"],
                "" if r["battery"] is None else r["battery"],
                "在线" if live else "离线", last_seen, r["last_ip"] or "",
                "" if r["rx"] is None else r["rx"],
                "" if r["tx"] is None else r["tx"],
                "" if r["uptime_s"] is None else r["uptime_s"],
                ("待生效" if _cfg_pending_row(r) else "已生效"),
            )])
        if truncated:
            # 截断提示单独一行（单列，以 # 开头，不会被当成 21 列的设备行）
            wr.writerow(["# 导出已截断：仅包含前 5000 条设备，请缩小筛选条件（搜索 / 分组 / 状态 / APK 版本）后重试"])
        fn = time.strftime("devices_%Y%m%d_%H%M.csv", time.localtime())
        body = "\ufeff" + buf.getvalue()
        extra = [("Content-Disposition", 'attachment; filename="%s"' % fn)]
        if truncated:
            extra.append(("X-Fleet-Truncated", "1"))
        return self._send(200, body, "text/csv; charset=utf-8",
                          extra=extra)


    def export_audit(self, url):
        u = self.require("audit")
        if not u:
            return
        import csv
        import io
        qs = parse_qs(url.query)
        act = (qs.get("action") or [""])[0]
        who = (qs.get("actor") or [""])[0]
        kw = (qs.get("q") or [""])[0].strip()[:80]
        resf = (qs.get("res") or [""])[0].strip().lower()
        if resf not in ("ok", "fail"):
            resf = ""
        span = (qs.get("days") or ["7"])[0]
        try:
            span_d = int(span)
        except Exception:
            span_d = 7
        # 限制 1..180 天：超大 days 会让 days_ago_ts 溢出（OverflowError）或全表扫描 → 500
        if span_d < 1 or span_d > 180:
            span_d = 7
        where, args = ["ts>=?"], [days_ago_ts(span_d)]
        if act:
            where.append("action=?"); args.append(act)
        if who:
            where.append("actor=?"); args.append(who)
        if resf == "ok":
            where.append("result='成功'")
        elif resf == "fail":
            where.append("result NOT IN ('成功','跳过')")
        if kw:
            like = "%" + kw.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            where.append("(actor LIKE ? ESCAPE '\\' OR action LIKE ? ESCAPE '\\' OR target LIKE ? ESCAPE '\\' "
                         "OR detail LIKE ? ESCAPE '\\' OR ip LIKE ? ESCAPE '\\')")
            args.extend([like] * 5)
        wsql = " AND ".join(where)
        rows = q("SELECT * FROM audit WHERE %s ORDER BY ts DESC, id DESC LIMIT 5001" % wsql, tuple(args))
        truncated = len(rows) > 5000
        if truncated:
            rows = rows[:5000]

        def safe(v):
            s = "" if v is None else str(v)
            if s[:1] in ("=", "+", "-", "@", "\t", "\r"):
                s = "'" + s
            return s

        buf = io.StringIO()
        w = csv.writer(buf, lineterminator="\r\n")
        w.writerow(["时间", "操作人", "动作", "对象", "内容", "结果", "IP"])
        for r in rows:
            w.writerow([
                time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(r["ts"] or 0)),
                safe(r["actor"]), safe(r["action"]), safe(r["target"]),
                safe(r["detail"]), safe(r["result"]), safe(r["ip"]),
            ])
        if truncated:
            # 截断提示单独一行（单列，以 # 开头，不会被当成 7 列的审计行）
            w.writerow(["# 导出已截断：仅包含前 5000 条审计记录，请缩短时间范围或添加筛选条件后重试"])
        body = "\ufeff" + buf.getvalue()
        fn = "audit_%s.csv" % time.strftime("%Y%m%d_%H%M", time.localtime(now()))
        extra = [("Content-Disposition", 'attachment; filename="%s"' % fn)]
        if truncated:
            extra.append(("X-Fleet-Truncated", "1"))
        return self._send(200, body, "text/csv; charset=utf-8",
                          extra=extra)


def _is_trusted_proxy(peer):
    """只有来自受信代理（docker-compose 的 TRUSTED_PROXIES）的请求才采信转发头。"""
    if not peer:
        return False
    if peer in ("127.0.0.1", "::1"):
        return True
    raw = os.environ.get("TRUSTED_PROXIES") or ""
    if not raw:
        return False
    try:
        ip = ipaddress.ip_address(peer)
    except ValueError:
        return False
    for item in raw.split(","):
        item = item.strip()
        if not item:
            continue
        try:
            if "/" in item:
                if ip in ipaddress.ip_network(item, strict=False):
                    return True
            elif ip == ipaddress.ip_address(item):
                return True
        except ValueError:
            continue
    return False

def client_ip(handler):
    peer = handler.client_address[0] if handler.client_address else ""
    if peer.startswith("::ffff:"):
        peer = peer[7:]
    if _is_trusted_proxy(peer):
        h = handler.headers
        fwd = (h.get("CF-Connecting-IP") or (h.get("X-Forwarded-For") or "").split(",")[0].strip() or "").strip()
        if fwd:
            return fwd[:64]
    return peer

def _prune_backup_files(bdir, name, keep):
    """配合发布锁删除超过保留数的旧成品，刚发布的名字/硬链接永不删除。"""
    with _BACKUP_PUBLISH_LOCK:
        current_path = os.path.realpath(os.path.join(bdir, name))
        current_st = os.stat(current_path, follow_symlinks=False)
        folder_st = os.stat(bdir, follow_symlinks=False)
        cur = []
        for ent in os.scandir(bdir):
            if not ent.is_file(follow_symlinks=False) or not re.fullmatch(r"fleet-\d{8}-\d{6}(?:-[0-9A-Za-z._-]+)?\.(?:db|sql)", ent.name):
                continue
            if ent.name == name:
                continue  # exact current published leaf must never be unlinked by concurrent cleanup
            st = ent.stat(follow_symlinks=False)
            cur.append((st.st_mtime_ns, ent.name))
        cur.sort(key=lambda e: (e[0], e[1]), reverse=True)
        for _, old_name in cur[max(0, keep - 1):]:
            path = os.path.join(bdir, old_name)
            if os.path.realpath(path) == current_path:
                continue
            try:
                # os.remove 在 Windows 偶发目录刷新时 STILL_ACTIVE(128) 即使已删除，也可能抛 FileNotFoundError。
                # 本锁内我们是唯一发布者；重新确认目标已不存在，已删除的旧件不算清理失败。
                os.remove(path)
            except FileNotFoundError:
                if os.path.lexists(path):
                    raise
        if os.stat(bdir, follow_symlinks=False) != folder_st or os.stat(current_path, follow_symlinks=False) != current_st:
            raise OSError("backup directory replaced during cleanup")
    return True


_MYSQL_DUMP_TABLES = ("users", "sessions", "attempts", "audit", "devices", "settings", "device_cfg",
                      "groups", "templates", "device_history", "config_history", "alert_ack", "alert_sent")


def _mysql_escape(v):
    """把值转成 SQL 字面量（只用于服务端逻辑备份文件，不面向不可信输入拼接语句）。"""
    if v is None:
        return "NULL"
    if isinstance(v, bool):
        return "1" if v else "0"
    if isinstance(v, (int, float)):
        return repr(v)
    if isinstance(v, (bytes, bytearray)):
        v = bytes(v).decode("utf-8", "replace")
    s = str(v)
    s = (s.replace("\\", "\\\\").replace("'", "\\'").replace("\n", "\\n")
         .replace("\r", "\\r").replace("\0", "\\0").replace("\x1a", "\\Z"))
    return "'" + s + "'"


def _mysql_logical_dump(dst_path):
    """用当前连接读全库、写出一条可恢复的 SQL 文件（不依赖 mysqldump 二进制）。"""
    con = _db_raw_connect()
    lines = ["-- screenpush MariaDB logical backup", "-- server: %s:%s db: %s" % (MYSQL_HOST, MYSQL_PORT, MYSQL_DB),
             "SET NAMES utf8mb4;", "SET FOREIGN_KEY_CHECKS=0;"]
    try:
        for t in _MYSQL_DUMP_TABLES:
            lines.append("DELETE FROM `%s`;" % t)
            cur = con.execute("SELECT * FROM `%s`" % t)
            rows = cur.fetchall()
            cols = cur._cols if hasattr(cur, "_cols") else cur.description
            if rows:
                col_sql = ",".join("`%s`" % c for c in cols)
                lines.append("INSERT INTO `%s`(%s) VALUES" % (t, col_sql))
                for i, row in enumerate(rows):
                    vals = ",".join(_mysql_escape(row[c]) for c in cols)
                    lines.append("(%s)%s" % (vals, ";" if i == len(rows) - 1 else ","))
    finally:
        try:
            con.close()
        except Exception:
            pass
    lines.append("SET FOREIGN_KEY_CHECKS=1;")
    with open(dst_path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("\n".join(lines) + "\n")


def backup_db(keep=3, *, trigger="manual"):
    """SQLite backup API → 唯一临时文件 → 原子发布（永不覆盖）。失败/清理异常返回 False 且不改成功时间。

    keep 包含刚发布文件；按真实修改时间挑选，最后 unpublished 临时文件必被保护，不误删新成功备份。
    清理先在新发布文件之外取消链接超龄备份，失败则返回 False（自动尝试仍会重试；手动成功不被标记成自动成功）。
    """
    bdir = os.path.join(DATA, "backups")
    tmp = dst = None
    mysql_mode = _db_is_mysql()
    try:
        os.makedirs(bdir, exist_ok=True)
        try:
            os.chmod(bdir, 0o700)
        except Exception:
            pass
        for _ in range(8):
            # 同秒/同进程可并行多次：临时名和成品的随机后缀都不复用，甚至不会覆盖退休的同秒文件。
            suffix = "%06d-%d-%s" % (int(time.time() * 1_000_000) % 1000000, os.getpid(), secrets.token_hex(4))
            name = "fleet-%s-%s.%s" % (time.strftime("%Y%m%d-%H%M%S", time.localtime()), suffix, "sql" if mysql_mode else "db")
            dst = os.path.join(bdir, name)
            tmp = os.path.join(bdir, ".%s-%s.tmp" % (name, secrets.token_hex(4)))
            if not os.path.lexists(dst) and not os.path.lexists(tmp):
                break
        else:
            return False
        if mysql_mode:
            _mysql_logical_dump(tmp)
            tmp_src = None
        else:
            src = _db_raw_connect()
            try:
                bck = sqlite3.connect(tmp)
                try:
                    src.backup(bck)
                finally:
                    bck.close()
            finally:
                src.close()
        try:
            if os.path.exists(tmp):
                os.chmod(tmp, 0o600)
        except Exception:
            pass
        if os.path.lexists(dst):
            raise FileExistsError("backup name already exists")
        with _BACKUP_PUBLISH_LOCK:
            os.rename(tmp, dst)  # 不覆盖：目标避免存在；不保留不确定半成品为 *.db。
            tmp = None
            # 发布、校验及因并发 backup API 留下的临时 WAL 清理必须串行，否则另一轮可能删掉仍在用的 WAL。
            if not mysql_mode:
                for sfx in ("-wal", "-shm"):
                    try:
                        os.unlink(dst + sfx)
                    except FileNotFoundError:
                        pass
                    except OSError:
                        raise OSError("backup sidecar cleanup failed:" + sfx)
        now_t = time.time()
        try:
            # 并发发布时唯一后完成的文件在最前；本轮只有 _BACKUP_PUBLISH_LOCK 内的 utime 改写排序。
            try:
                os.utime(dst, (now_t, now_t))
            except OSError:
                pass  # 部分 Windows 文件系统在并发打开下可能拒改时间，名称随机且新发布文件必保护。
        except Exception:
            pass
        try:
            published = os.stat(dst, follow_symlinks=False)
            if not os.path.isfile(dst) or os.path.islink(dst):
                raise OSError("published backup missing")
            entries = []
            for ent in os.scandir(bdir):
                if not ent.is_file(follow_symlinks=False) or not (ent.name.startswith("fleet-") and ent.name.endswith(".db")):
                    continue
                # 旧版的 fleet-YYYYMMDD-HHMMSS[-PID].db 也纳入真实 mtime 清理；刚发布者始终保留。
                st = ent.stat(follow_symlinks=False)
                entries.append((ent.name != name, st.st_mtime_ns, ent.name))
            # 原件已被别人移走也保全当前发布；清理期间通过同锁保护当前文件路径。
            if keep < 1:
                raise OSError("invalid backup keep")
            _prune_backup_files(bdir, name, keep)
        except Exception as e:
            if dst and os.path.exists(dst):
                # 清理异常是已发布文件的问题：backups 下不会留下没有对应 *.db 的私有 WAL/SHM。
                for sfx in ("-wal", "-shm"):
                    try:
                        os.unlink(dst + sfx)
                    except FileNotFoundError:
                        pass
                    except OSError:
                        pass
            try:
                print("[fleet] db backup prune failed: %s" % e, flush=True)
            except Exception:
                pass
            return False
        if trigger == "auto":
            with _BACKUP_LOCK:
                _LAST_BACKUP[0] = max(_LAST_BACKUP[0], now_t)
        print("[fleet] db backup -> %s" % name, flush=True)
        return True
    except Exception as e:
        try:
            # 原因可能包含文件系统路径，只输出通用类别，避免泄露凭据/绝对目录到日志。
            print("[fleet] db backup skipped (%s)" % e.__class__.__name__, flush=True)
        except Exception:
            pass
        return False
    finally:
        if tmp:
            try:
                os.unlink(tmp)
            except FileNotFoundError:
                pass
            except Exception:
                pass


def _maybe_backup_async():
    """每日备份触发：判断/占位在 _BACKUP_LOCK 内原子完成，实际 sqlite backup 放后台线程。
    仅在 backup_db(trigger="auto") 真成功才更新 last_success；失败释放 busy，不写成功时间，
    下次维护 tick 会重试。手动备份成功不占自动每日额度，启动基线备份也不阻止每日自动备份。"""
    t = time.time()
    with _BACKUP_LOCK:
        if _BACKUP_BUSY[0] or (_LAST_BACKUP[0] > 0 and t - _LAST_BACKUP[0] < 86400):
            return False
        _BACKUP_BUSY[0] = True

    def _run():
        try:
            backup_db(trigger="auto")
        except Exception as e:
            try:
                print("[fleet] db backup thread failed (%s)" % e.__class__.__name__, flush=True)
            except Exception:
                pass
        finally:
            with _BACKUP_LOCK:
                _BACKUP_BUSY[0] = False

    try:
        threading.Thread(target=_run, name="fleet-backup", daemon=True).start()
        return True
    except Exception as e:
        with _BACKUP_LOCK:
            _BACKUP_BUSY[0] = False
            _LAST_BACKUP[0] = 0
        try:
            print("[fleet] db backup thread start failed (%s)" % e.__class__.__name__, flush=True)
        except Exception:
            pass
        return False

class FleetHTTPServer(ThreadingHTTPServer):
    request_queue_size = 128
    daemon_threads = True
    allow_reuse_address = True
    max_workers = 64  # 并发处理线程上限：拿不到许可直接 503 并关连接，避免无限开线程

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._sem = threading.BoundedSemaphore(self.max_workers)

    def process_request(self, request, client_address):
        if not self._sem.acquire(blocking=False):
            try:
                try:
                    request.sendall(b"HTTP/1.1 503 Service Unavailable\r\n"
                                    b"Content-Length: 0\r\nRetry-After: 2\r\nConnection: close\r\n\r\n")
                except Exception:
                    pass
                try:
                    self.shutdown_request(request)
                except Exception:
                    pass
            finally:
                pass
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self._sem.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            return super().process_request_thread(request, client_address)
        finally:
            self._sem.release()

def main():
    os.umask(0o077)  # 新建文件（DB / WAL / 备份 / 初始密码文件）默认仅属主可读写
    init_db()
    ensure_mcp_token()
    try:
        apk_migrate_legacy()  # 旧部署只有 DATA/dl/push.apk 时登记为版本库第一个版本（保留兼容入口）
    except Exception:
        pass
    # init_db 已在任何 ALTER 之前尝试迁移备份；这里始终补基线，不靠成功时间猜测是否已有备份。
    backup_db()
    q("DELETE FROM sessions WHERE expires_at<?", (now(),))
    start_alert_webhook_thread()  # 告警 Webhook 后台线程（daemon；未配置 webhook 时每轮直接返回）
    start_maintenance_thread()    # 后台维护线程：过期会话/设备指标历史 7 天/告警静默行到期清理/每日备份检查（不依赖请求）
    srv = FleetHTTPServer(("0.0.0.0", PORT), H)
    print("[fleet] listening on :%d  db=%s" % (PORT, DB), flush=True)
    srv.serve_forever()

# 给 MCP 业务模块注入宿主全局（q/qx/audit/client_ip/_mcp_write_hit）
_MCP_BUSINESS.q = q
_MCP_BUSINESS.qx = qx
_MCP_BUSINESS.audit = audit
_MCP_BUSINESS.client_ip = client_ip
_MCP_BUSINESS._mcp_write_hit = _mcp_write_hit

if __name__ == "__main__":
    main()
