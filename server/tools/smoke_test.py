#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""fleet-web 只读冒烟：登录 + 页面 200 + 几个关键接口。

用法（在仓库根目录）:
    python server/tools/smoke_test.py --base http://192.168.0.60:8093
    python server/tools/smoke_test.py --base http://192.168.0.60:8093 --user admin --password '***'

不带账号：只跑未登录也能查的项（healthz / login / static / MCP 401 / mcp-rpc 405）。
带账号：登录（表单双提交 CSRF）后把所有页面和 frag 接口都跑一遍。
只读：不提交任何写操作。退出码 0=全过，1=有失败。
"""
import argparse
import http.cookiejar
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8093")
    ap.add_argument("--user", default="")
    ap.add_argument("--password", default="")
    args = ap.parse_args()
    base = args.base.rstrip("/")
    cj = http.cookiejar.CookieJar()
    op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
    fails = []

    def check(cond, label):
        print(("PASS " if cond else "FAIL ") + label)
        if not cond:
            fails.append(label)

    def get(path, data=None, headers=None):
        try:
            r = op.open(urllib.request.Request(base + path, data=data, headers=headers or {}), timeout=30)
            return r.status, r.geturl(), r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            return e.code, e.geturl(), e.read().decode("utf-8", "replace")

    # ---------- 未登录也能查的 ----------
    st, _, body = get("/healthz")
    check(st == 200, "GET /healthz -> %s" % st)
    st, _, body = get("/login")
    check(st == 200 and 'name="lcsrf"' in body, "GET /login 200 + lcsrf")
    st, _, _ = get("/static/app.css")
    check(st == 200, "GET /static/app.css 200")
    st, _, _ = get("/static/app.js")
    check(st == 200, "GET /static/app.js 200")
    st, _, body = get("/api/v1/mcp/devices")
    check(st in (401, 403), "GET /api/v1/mcp/devices 无 token -> %s" % st)
    st, _, _ = get("/mcp-rpc")
    check(st == 405, "GET /mcp-rpc -> 405")
    st, url, _ = get("/")
    check("/login" in url, "GET / 未登录 -> 跳登录 (%s)" % url[len(base):][:40])

    # ---------- 带账号：登录 -> 全页面 ----------
    if args.user:
        st, _, body = get("/login")
        m = re.search(r'name="lcsrf"\s+value="([^"]+)"', body)
        check(bool(m), "login page 有 lcsrf")
        if m:
            data = urllib.parse.urlencode({"username": args.user, "password": args.password,
                                           "lcsrf": m.group(1), "remember": "0"}).encode()
            st, url, body = get("/login", data=data, headers={
                "Content-Type": "application/x-www-form-urlencoded", "Origin": base, "Referer": base + "/login"})
            check(st == 200 and "/login" not in url, "登录成功 -> %s" % url[len(base):][:60])
        for p in ("/", "/devices", "/groups", "/templates", "/dispatch", "/audit", "/users", "/mcp", "/me", "/m", "/dl"):
            st, _, body = get(p)
            check(st == 200, "GET %s -> %s" % (p, st))
        st, _, body = get("/devices")
        m = re.search(r'/device\?id=([0-9a-f]+)', body)
        if m:
            st, _, _ = get("/device?id=" + m.group(1))
            check(st == 200, "GET /device?id=%s -> %s" % (m.group(1), st))
        st, _, body = get("/devices?frag=1&st=online")
        try:
            j = json.loads(body)
        except Exception:
            j = {}
        check(st == 200 and "html" in j, "/devices?frag=1 JSON html")
        st, _, body = get("/devices.csv")
        check(st == 200 and "位置" in body.splitlines()[0] if body else False, "/devices.csv 表头含 位置")
        st, _, body = get("/?frag=1")
        try:
            j = json.loads(body)
        except Exception:
            j = {}
        check(st == 200 and "main" in j and 'class="dash"' in j.get("main", ""), "/?frag=1 JSON main (看板局部刷新)")
        st, _, _ = get("/?g=1&auto=30&watch=all")
        check(st == 200, "GET /?g=1&auto=30&watch=all 200")

    print("----")
    if fails:
        print("FAILED %d item(s):" % len(fails))
        for f in fails:
            print("  - " + f)
        return 1
    print("ALL PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
