#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""fleet-adb MCP server (stdio, stdlib only) + Windows ADB cache bridge CLI.

Bridges the Windows-sided ADB devices and fleet-web's device name ("ADB 序列号")
field. Each ADB device's APK local status API is read through `adb forward`; the
status JSON's `serial` field is the fleet device_id (APK Android ID), while the
ADB serial is the value we write into the fleet device's name field.

CLI modes (public Streamable HTTP MCP reads the ADB cache uploaded here):
  (no args)       stdio MCP server — JSON-RPC on stdin, JSON only on stdout
  --sync          run _discover() once and POST the snapshot to
                  /api/v1/mcp/adb-sync (prints a token-free JSON summary)
  --watch [N]     repeat --sync every N seconds (default 15); logs to stderr only
"""
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request

SERVER_NAME = "fleet-adb"
SERVER_VERSION = "1.0.0"
MCP_PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05", "2024-10-07")
MCP_PROTOCOL_LATEST = MCP_PROTOCOL_VERSIONS[0]
CONFIG_PATH = os.environ.get("FLEET_ADB_MCP_CONFIG") or os.path.join(
    os.path.expanduser("~"), ".dsh", "fleet-adb-mcp.json"
)
DEFAULT_URL = "https://models.jianghugs.shop"
APK_STATUS_PORT = 8866


def _arg_bool(v, default=False):
    """与 HTTP 端 /api/v1/mcp 的 _arg_bool 同口径：'false'/'0'/'no'/'off' 是 False，不靠 bool('false')。"""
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


def _mcp_protocol_pick(v):
    """只接受白名单内的协议版本字符串；非字符串/未知版本一律回服务端最高支持版本。"""
    if isinstance(v, str) and v in MCP_PROTOCOL_VERSIONS:
        return v
    return MCP_PROTOCOL_LATEST


def _load_config():
    cfg = {}
    try:
        with open(CONFIG_PATH, encoding="utf-8") as fh:
            v = json.load(fh)
            if isinstance(v, dict):
                cfg = v
    except Exception:
        pass
    cfg["url"] = (os.environ.get("FLEET_URL") or cfg.get("url") or DEFAULT_URL).rstrip("/")
    tok = os.environ.get("FLEET_MCP_TOKEN") or cfg.get("token") or ""
    if not tok and cfg.get("token_file"):
        try:
            with open(os.path.expanduser(str(cfg["token_file"])), encoding="utf-8") as fh:
                tok = fh.read().strip()
        except Exception:
            pass
    tf = os.environ.get("FLEET_MCP_TOKEN_FILE")
    if not tok and tf:
        try:
            with open(os.path.expanduser(tf), encoding="utf-8") as fh:
                tok = fh.read().strip()
        except Exception:
            pass
    cfg["token"] = tok
    cfg["adb"] = (os.environ.get("ADB_PATH") or cfg.get("adb") or shutil.which("adb")
                  or r"E:\platform-tools\adb.exe")
    return cfg


def _adb_run(adb, args, timeout=10):
    cmd = [adb] + list(args)
    kw = {}
    if os.name == "nt":
        kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=timeout, **kw)


def _parse_adb_devices(text):
    out = []
    for line in (text or "").splitlines():
        line = line.strip()
        if not line or line.startswith("List of devices") or line.startswith("*"):
            continue
        parts = line.split()
        if len(parts) < 2:
            continue
        serial, state = parts[0], parts[1]
        detail = " ".join(parts[2:])
        m = re.search(r"model:([^\s]+)", detail)
        out.append({
            "adb_serial": serial,
            "state": state,
            "adb_model": m.group(1) if m else "",
            "transport": detail,
        })
    return out


def _query_apk_status(adb, serial, timeout=6):
    port = ""
    forward_ok = False
    try:
        p = _adb_run(adb, ["-s", serial, "forward", "tcp:0", "tcp:%d" % APK_STATUS_PORT], timeout=8)
        if p.returncode != 0:
            raise RuntimeError((p.stderr or p.stdout or "adb forward failed").strip()[:200])
        # returncode==0 即 adb forward 已成功（可能已分配端口）：无论能否解析出端口，finally 都要清理
        forward_ok = True
        out = (p.stdout or "").strip()
        lines = [ln.strip() for ln in out.splitlines() if ln.strip()]
        m = re.search(r"(\d{1,5})", lines[-1] if lines else "")
        if not m:
            m = re.search(r"(\d{1,5})", out)
        port = m.group(1) if m else ""
        if not port:
            raise RuntimeError("adb forward returned no port")
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        url = "http://127.0.0.1:%s/api/v1/status" % port
        with opener.open(url, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
        if not isinstance(data, dict):
            raise RuntimeError("bad APK status JSON")
        apk_device_id = str(data.get("serial") or data.get("deviceId") or "").strip()
        if not apk_device_id:
            raise RuntimeError("APK status has no serial/deviceId")
        return {
            "apk_device_id": apk_device_id,
            "apk_model": str(data.get("model") or ""),
            "apk_state": str(data.get("state") or ""),
            "apk_running": bool(data.get("running")),
            "apk_version": str(data.get("version") or ""),
            "apk_version_code": data.get("versionCode") or 0,
        }
    finally:
        if forward_ok:
            try:
                if port:
                    _adb_run(adb, ["-s", serial, "forward", "--remove", "tcp:%s" % port], timeout=5)
                else:
                    # 端口号解析失败但 forward 确实成功：按设备清掉残留转发（只影响该设备）
                    _adb_run(adb, ["-s", serial, "forward", "--remove-all"], timeout=5)
            except Exception:
                pass


def _discover():
    cfg = _load_config()
    adb = cfg["adb"]
    if not adb or (not os.path.isfile(adb) and not shutil.which(adb)):
        raise RuntimeError("adb not found (set ADB_PATH or adb in config)")
    p = _adb_run(adb, ["devices", "-l"], timeout=10)
    if p.returncode != 0:
        raise RuntimeError((p.stderr or p.stdout or "adb devices failed").strip()[:400])
    devs = _parse_adb_devices(p.stdout)
    out = []
    for d in devs:
        item = dict(d)
        item.setdefault("apk_device_id", "")
        item.setdefault("status_error", "")
        if d.get("state") == "device":
            try:
                item.update(_query_apk_status(adb, d["adb_serial"]))
                item["status_ok"] = True
                item["status_error"] = ""
            except Exception as e:
                item["status_ok"] = False
                item["status_error"] = str(e)[:300]
        else:
            item["status_ok"] = False
            item["status_error"] = "adb state is %s" % d.get("state")
        out.append(item)
    return cfg, out


def _fleet_request(method, path, payload=None, timeout=20, allow_error=False):
    cfg = _load_config()
    token = cfg.get("token") or ""
    if not token:
        raise RuntimeError("FLEET_MCP_TOKEN missing; configure %s" % CONFIG_PATH)
    url = cfg["url"] + path
    data = None
    headers = {
        "Authorization": "Bearer " + token,
        "Accept": "application/json",
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                      "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
    }
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "replace")
            return resp.status, (json.loads(raw) if raw else {})
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            obj = json.loads(raw)
        except Exception:
            obj = {"code": e.code, "msg": raw[:300]}
        if allow_error:
            return e.code, obj
        raise RuntimeError("fleet API HTTP %d: %s" % (e.code, json.dumps(obj, ensure_ascii=False)))


def _fleet_devices():
    st, obj = _fleet_request("GET", "/api/v1/mcp/devices")
    return _norm_fleet_rows(obj.get("devices") or [])


NAME_MAX = 32
PLAN_ACTIONS = ("already", "fill", "conflict", "not_approved", "not_in_adb")


def _norm_adb_rows(devs):
    out = []
    for d in devs or []:
        if not isinstance(d, dict):
            continue
        x = dict(d)
        x["adb_serial"] = str(x.get("adb_serial") or "")
        x["apk_device_id"] = str(x.get("apk_device_id") or "")
        x["state"] = str(x.get("state") or "")
        x["status_ok"] = bool(x.get("status_ok"))
        x["status_error"] = str(x.get("status_error") or "")
        out.append(x)
    return out


def _norm_fleet_rows(devs):
    out = []
    for d in devs or []:
        if not isinstance(d, dict):
            continue
        x = dict(d)
        x["device_id"] = str(x.get("device_id") or "")
        x["name"] = str(x.get("name") or "")
        x["note"] = str(x.get("note") or "")
        x["approved"] = bool(x.get("approved"))
        out.append(x)
    return out


def _empty_counts():
    return {k: 0 for k in PLAN_ACTIONS}


def _count_actions(items):
    counts = _empty_counts()
    for x in items:
        k = x.get("action") or ""
        if k:
            counts[k] = counts.get(k, 0) + 1
    return counts


def _parse_device_ids(args):
    """可选 device_ids：None（未指定）/ list[str]；类型非法抛 ValueError（调用方返回 ok:false）。"""
    if "device_ids" not in args or args.get("device_ids") is None:
        return None
    v = args.get("device_ids")
    if not isinstance(v, list):
        raise ValueError("invalid device_ids: must be an array of device_id strings")
    out = []
    for x in v:
        if not isinstance(x, str) or not x.strip():
            raise ValueError("invalid device_ids: every item must be a non-empty string")
        out.append(x.strip())
    return out


def _match_plan(overwrite=False):
    """fleet 视角只读计划（按 fleet device_id 排序）：
    not_approved（未批准；匹配到 ADB 也带 adb_serial）/ not_in_adb（已批准但没有匹配的 ADB）/
    already（name==adb_serial）/ fill（空/纯空白/name==device_id）/ conflict（其他非空不同值，带 overwritable）。"""
    _cfg, adb_devs = _discover()
    fleet = _fleet_devices()
    by_apk = {}
    for d in adb_devs or []:
        if not d.get("status_ok"):
            continue
        did = str(d.get("apk_device_id") or "").strip()
        if not did or did in by_apk:
            continue
        by_apk[did] = d
    items = []
    for f in sorted(fleet, key=lambda x: x.get("device_id") or ""):
        did = str(f.get("device_id") or "")
        cur = str(f.get("name") or "")
        approved = bool(f.get("approved"))
        m = by_apk.get(did)
        serial = str((m or {}).get("adb_serial") or "")
        it = {
            "device_id": did,
            "adb_serial": serial,
            "apk_device_id": did,
            "before_name": cur,
            "current_name": cur,
            "after_name": cur,
            "action": "not_in_adb",
            "reason": "",
            "approved": approved,
            "fleet_note": str(f.get("note") or ""),
            "fleet_model": str(f.get("model") or ""),
            "model": str((m or {}).get("apk_model") or (m or {}).get("adb_model") or ""),
            "apk_version": str((m or {}).get("apk_version") or ""),
            "status_ok": bool(m is not None and m.get("status_ok")),
            "status_error": str((m or {}).get("status_error") or ""),
            "host": "",
            "host_stale": False,
        }
        if not approved:
            it["action"] = "not_approved"
            it["reason"] = "fleet device is not approved; only approved devices can be filled"
            if serial:
                it["reason"] += " (matched adb_serial: %s)" % serial
        elif m is None:
            it["action"] = "not_in_adb"
            it["reason"] = ("approved fleet device has no matching ADB device: no ADB device reports "
                            "apk_device_id equal to this device_id")
        elif cur == serial:
            it["action"] = "already"
            it["reason"] = "name already equals adb_serial"
        elif cur.strip() == "" or cur == did:
            it["action"] = "fill"
            it["reason"] = ("name is empty; fill with adb_serial" if cur.strip() == ""
                            else "name equals device_id placeholder; fill with adb_serial")
            it["after_name"] = serial
        else:
            it["action"] = "conflict"
            it["overwritable"] = True
            it["reason"] = "name is a different non-empty value; overwrite=true required to replace"
            if overwrite:
                it["reason"] += " (overwrite=true requested)"
                it["after_name"] = serial
        if serial and len(serial) > NAME_MAX:
            it["reason"] += ("; adb_serial is %d chars (max %d), fill will reject it (not truncated)"
                             % (len(serial), NAME_MAX))
        it["message"] = it["reason"]
        items.append(it)
    return items


def _tool_list_adb_devices(_args):
    _cfg, devs = _discover()
    return {"ok": True, "adb_path": _cfg.get("adb"), "devices": _norm_adb_rows(devs)}


def _tool_list_fleet_devices(args):
    devs = _fleet_devices()
    q = str((args or {}).get("query") or "").strip().lower()
    if q:
        devs = [x for x in devs if any(q in str(x.get(k) or "").lower()
                                    for k in ("device_id", "name", "note", "model"))]
    only = _arg_bool((args or {}).get("only_approved"))
    if only:
        devs = [x for x in devs if x.get("approved")]
    return {"ok": True, "count": len(devs), "devices": devs}


def _tool_match_adb_serials(args):
    overwrite = _arg_bool((args or {}).get("overwrite"))
    items = _match_plan(overwrite=overwrite)
    return {"ok": True, "overwrite": overwrite, "counts": _count_actions(items), "items": items}


def _tool_fill_adb_serials(args):
    args = args if isinstance(args, dict) else {}
    overwrite = _arg_bool(args.get("overwrite"))
    dry_run = _arg_bool(args.get("dry_run"))
    try:
        device_ids = _parse_device_ids(args)
    except ValueError as e:
        return {"ok": False, "error": str(e), "dry_run": dry_run, "overwrite": overwrite,
                "changed": 0, "applied": 0, "failed": 0,
                "counts": _empty_counts(), "items": []}
    items = _match_plan(overwrite=overwrite)
    if device_ids is not None:
        wanted = set(device_ids)
        items = [x for x in items if x.get("device_id") in wanted]
    results = []
    pending_verify = []
    changed = 0
    applied = 0
    failed = 0
    for x in items:
        action = x.get("action")
        if action == "conflict" and not overwrite:
            y = dict(x)
            y["result"] = "conflict"
            results.append(y)
            continue
        if action not in ("fill", "conflict"):
            y = dict(x)
            y["result"] = "unchanged" if action == "already" else action
            results.append(y)
            continue
        nm = str(x.get("adb_serial") or "")
        if (not nm) or len(nm) > NAME_MAX or any(ord(ch) < 32 for ch in nm):
            y = dict(x)
            y["result"] = "error"
            y["error"] = ("adb_serial too long: %d chars (max %d); skipped, not truncated"
                          % (len(nm), NAME_MAX))
            y["reason"] = y["error"]
            y["after_name"] = x.get("before_name") or ""
            if not dry_run:
                failed += 1
            results.append(y)
            continue
        if dry_run:
            y = dict(x)
            y["result"] = "would_fill"
            y["after_name"] = nm
            results.append(y)
            continue
        did = x["device_id"]
        old = x.get("before_name") or ""
        try:
            st, obj = _fleet_request("POST", "/api/v1/mcp/devices/name", {
                "device_id": did, "name": nm, "expected_name": old,
            }, allow_error=True)
        except Exception as e:
            y = dict(x)
            y["result"] = "error"
            y["error"] = str(e)[:500]
            y["reason"] = y["error"]
            results.append(y)
            failed += 1
            continue
        obj = obj if isinstance(obj, dict) else {}
        y = dict(x)
        y["response"] = obj
        if st == 200 and obj.get("code") == 0:
            if obj.get("changed"):
                y["result"] = "updated"
                y["after_name"] = obj.get("after_name") or nm
                pending_verify.append(y)
            else:
                y["result"] = "unchanged"
                y["after_name"] = obj.get("after_name") or old
            results.append(y)
            continue
        if st == 409 and obj.get("msg") == "name changed":
            y["result"] = "conflict"
            y["current_name"] = obj.get("current_name") or ""
            y["message"] = ("name changed since plan; expected %r, now %r"
                            % (old, y["current_name"]))
            y["error"] = "name changed since plan"
            y["reason"] = y["message"]
        else:
            y["result"] = "error"
            y["error"] = str(obj.get("msg") or ("fleet API HTTP %d" % st))[:500]
            y["reason"] = y["error"]
            failed += 1
        y["after_name"] = old
        results.append(y)
    # 写入完成后重新读取 fleet 设备列表验证：以重新读到的 name 为准
    if pending_verify:
        fresh = {str(f.get("device_id") or ""): f for f in _fleet_devices()}
        for y in pending_verify:
            did = y["device_id"]
            actual = str((fresh.get(did) or {}).get("name") or "")
            y["after_name"] = actual
            if actual == y["adb_serial"]:
                y["result"] = "updated"
                changed += 1
                applied += 1
            else:
                y["result"] = "error"
                y["error"] = ("verify_failed: name after write is %r, expected %r"
                              % (actual, y["adb_serial"]))
                y["reason"] = y["error"]
                failed += 1
    conflict_count = sum(1 for z in results
                         if z.get("action") == "conflict" or z.get("result") == "conflict")
    ok = True
    out = {"ok": ok, "dry_run": dry_run, "overwrite": overwrite, "changed": changed,
           "applied": applied, "failed": failed, "counts": _count_actions(results),
           "items": results}
    if failed:
        out["ok"] = False
        out["error"] = "partial_failure" if applied else "all_failed"
        out["message"] = "写入失败 %d 台（成功 %d 台）" % (failed, applied)
    elif (not dry_run) and changed == 0 and conflict_count:
        out["ok"] = False
        out["error"] = "conflict"
        out["message"] = ("没有写入任何设备：%d 台因设备 ADB 序列号已存在不同值而冲突"
                          "（overwrite=true 可覆盖已有不同 ADB 序列号）。" % conflict_count)
    return out


def _tool_set_device_note(args):
    args = args if isinstance(args, dict) else {}
    did = args.get("device_id")
    note = args.get("note")
    if not isinstance(did, str):
        return {"ok": False, "error": "invalid device_id: must be a string",
                "before_note": "", "after_note": ""}
    if not isinstance(note, str):
        return {"ok": False, "error": "invalid note: must be a string",
                "before_note": "", "after_note": ""}
    payload = {"device_id": did.strip(), "note": note.strip()}
    if len(payload["note"]) > 120 or any(ord(ch) < 32 for ch in payload["note"]):
        return {"ok": False, "error": "invalid note: max 120 chars, no control characters",
                "before_note": "", "after_note": ""}
    if "expected_note" in args:
        ev = args.get("expected_note")
        if not isinstance(ev, str):
            return {"ok": False, "error": "invalid expected_note: must be a string",
                    "before_note": "", "after_note": ""}
        payload["expected_note"] = ev
    try:
        st, obj = _fleet_request("POST", "/api/v1/mcp/devices/note", payload, allow_error=True)
    except Exception as e:
        return {"ok": False, "error": str(e)[:500], "before_note": "", "after_note": ""}
    out = dict(obj) if isinstance(obj, dict) else {}
    out_ok = (st == 200 and out.get("code") == 0)
    cur = out.get("current_note")
    if cur is None:
        cur = out.get("before_note")
    if cur is None:
        cur = (out.get("note") or "") if out_ok else ""
    out.setdefault("before_note", cur)
    out.setdefault("after_note", (out.get("note") or cur) if out_ok else cur)
    if out_ok:
        out["ok"] = True
    else:
        out["ok"] = False
        if st == 429:
            out["error"] = "write_rate_limited"
        else:
            out["error"] = str(out.get("msg") or out.get("error")
                               or ("fleet API HTTP %d" % st))[:300]
    return out


TOOLS = [
    {
        "name": "list_adb_devices",
        "description": ("List ADB-connected Android devices and, for each online device, read the ScreenPush APK local "
                        "status API through adb forward to obtain the APK device_id (fleet device_id), model and APK "
                        "state. Every device includes at least adb_serial, apk_device_id, state, status_ok and "
                        "status_error (empty strings when missing). Read-only."),
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "list_fleet_devices",
        "description": ("List fleet-web devices. Each device has at least device_id, name, note and approved (plus "
                        "model, online, app version). device_id is the APK Android ID (apk_device_id); `name` is the "
                        "device page's ADB 序列号 field and must hold the `adb devices` serial (max 32 chars), never "
                        "an APK serial / Android ID. `note` max 120 chars."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "optional case-insensitive substring filter"},
                "only_approved": {"type": "boolean", "description": "only approved devices"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "match_adb_serials",
        "description": ("Build a read-only match plan from the fleet side (sorted by device_id): matches fleet "
                        "device_id against the APK device_id reported by attached ADB devices. Actions: not_approved "
                        "(fleet device not approved; never filled, adb_serial included when matched) / not_in_adb "
                        "(approved but no ADB device reports this apk_device_id) / already (name == adb_serial) / "
                        "fill (name empty, whitespace-only, or name == device_id) / conflict (any other non-empty "
                        "different name; has overwritable:true; overwrite=true only changes the predicted "
                        "after_name, the action stays conflict). Each item has device_id, adb_serial, before_name, "
                        "after_name (plan prediction, not a write), action, reason. Never writes."),
        "inputSchema": {
            "type": "object",
            "properties": {"overwrite": {"type": "boolean", "default": False,
                                         "description": "plan overwrite of conflict items (predicts after_name; match never writes)"}},
            "additionalProperties": False,
        },
    },
    {
        "name": "fill_adb_serials",
        "description": ("Fill fleet-web device name (the ADB 序列号 column, max 32 chars) with the matched ADB serial "
                        "(adb devices serial). Only approved fleet devices are filled; actions not_approved / "
                        "not_in_adb / already are never written. By default only fills `fill` items (empty, "
                        "whitespace-only, or name == device_id); conflict items are written only with overwrite=true. "
                        "adb_serial longer than 32 chars fails per item without truncation. dry_run=true plans "
                        "without writing or verifying. Optional device_ids limits the plan to those fleet device "
                        "ids (must be an array of strings). After writing, the fleet device list is re-read and "
                        "verified; an item whose stored name != adb_serial is a failure (reason verify_failed, "
                        "applied not incremented). Returns ok, dry_run, counts (already/fill/conflict/not_approved/"
                        "not_in_adb), applied, failed, items (device_id, adb_serial, before_name, after_name, "
                        "action, reason). allow_stale is accepted for compatibility; stdio reads live adb."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "dry_run": {"type": "boolean", "default": False},
                "overwrite": {"type": "boolean", "default": False},
                "device_ids": {"type": "array", "items": {"type": "string"},
                               "description": "optional: only process these fleet device_id values"},
                "allow_stale": {"type": "boolean", "default": False,
                                "description": "accepted for compatibility; stdio reads live adb (no cache staleness)"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "set_device_note",
        "description": ("Set a fleet device's 备注 (note) field only. Max 120 chars (not truncated), control "
                        "characters rejected; empty string clears it. device_id / note / expected_note must be "
                        "strings; expected_note is an optional atomic old-value guard (mismatch returns ok:false, "
                        "error \"note changed\", before_note/after_note = current note). Only approved devices are "
                        "modified. Returns before_note and after_note (plus device_id, note, changed)."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "device_id": {"type": "string"},
                "note": {"type": "string"},
                "expected_note": {"type": "string"},
            },
            "required": ["device_id", "note"],
            "additionalProperties": False,
        },
    },
]

TOOL_FUNCS = {
    "list_adb_devices": _tool_list_adb_devices,
    "list_fleet_devices": _tool_list_fleet_devices,
    "match_adb_serials": _tool_match_adb_serials,
    "fill_adb_serials": _tool_fill_adb_serials,
    "set_device_note": _tool_set_device_note,
}


def _write(obj):
    sys.stdout.buffer.write((json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8"))
    sys.stdout.buffer.flush()


def _reply(mid, result=None, error=None):
    msg = {"jsonrpc": "2.0"}
    if mid is not None:
        msg["id"] = mid
    if error is not None:
        msg["error"] = error
    else:
        msg["result"] = result
    _write(msg)


def _handle(msg):
    mid = msg.get("id")
    method = msg.get("method")
    params = msg.get("params") or {}
    if not isinstance(params, dict):
        params = {}
    if method == "initialize":
        _reply(mid, {
            "protocolVersion": _mcp_protocol_pick(params.get("protocolVersion")),
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            "instructions": ("Stdio debug server (not used for DSH; DSH connects to the public POST /mcp-rpc). "
                             "5 tools: list_adb_devices, list_fleet_devices (device_id = APK Android ID; name = "
                             "ADB 序列号 field), match_adb_serials (read-only fleet-side plan: already / fill / "
                             "conflict / not_approved / not_in_adb), fill_adb_serials (only approved devices; by "
                             "default fills only fill items; conflict needs overwrite=true; re-reads to verify) "
                             "and set_device_note (<=120 chars, expected_note old-value guard)."),
        })
        return
    if method in ("notifications/initialized", "notifications/cancelled"):
        return
    if method == "ping":
        _reply(mid, {})
        return
    if method == "tools/list":
        _reply(mid, {"tools": TOOLS})
        return
    if method == "tools/call":
        name = params.get("name")
        args = params.get("arguments") or {}
        if not isinstance(args, dict):
            args = {}
        fn = TOOL_FUNCS.get(name)
        if fn is None:
            _reply(mid, error={"code": -32602, "message": "unknown tool: %s" % name})
            return
        try:
            data = fn(args)
            text = json.dumps(data, ensure_ascii=False, indent=2)
            _reply(mid, {"content": [{"type": "text", "text": text}], "isError": False})
        except Exception as e:
            text = str(e) or e.__class__.__name__
            _reply(mid, {"content": [{"type": "text", "text": text}], "isError": True})
        return
    if method == "resources/list":
        _reply(mid, {"resources": []})
        return
    if method == "prompts/list":
        _reply(mid, {"prompts": []})
        return
    if mid is not None:
        _reply(mid, error={"code": -32601, "message": "method not found: %s" % method})


# ---------- ADB 缓存桥接（公网 Streamable HTTP MCP 读这份缓存） ----------

def _sync_payload(devs):
    """_discover() 的条目 → /api/v1/mcp/adb-sync 的白名单字段（服务端还会再校验/裁剪）。"""
    out = []
    for d in devs or []:
        out.append({
            "adb_serial": str(d.get("adb_serial") or ""),
            "apk_device_id": str(d.get("apk_device_id") or ""),
            "state": str(d.get("state") or ""),
            "apk_state": str(d.get("apk_state") or ""),
            "apk_version": str(d.get("apk_version") or ""),
            "apk_running": bool(d.get("apk_running")),
            "adb_model": str(d.get("adb_model") or ""),
            "apk_model": str(d.get("apk_model") or ""),
            "status_ok": bool(d.get("status_ok")),
            "status_error": str(d.get("status_error") or "")[:300],
        })
    return {"host": socket.gethostname(), "devices": out}


def _sync_once():
    """一次 _discover() + POST /api/v1/mcp/adb-sync；返回去掉令牌的摘要。"""
    cfg, devs = _discover()
    payload = _sync_payload(devs)
    st, obj = _fleet_request("POST", "/api/v1/mcp/adb-sync", payload)
    if not isinstance(obj, dict):
        obj = {}
    return {
        "ok": obj.get("code") == 0,
        "host": payload["host"],
        "devices": len(payload["devices"]),
        "status_ok": sum(1 for d in payload["devices"] if d["status_ok"]),
        "count": obj.get("count"),
        "ts": obj.get("ts"),
        "server": cfg.get("url") or "",
    }


def _cmd_sync():
    """--sync：同步一次，stdout 只打印一行不含令牌的 JSON 摘要；失败写 stderr 并返回 1。"""
    try:
        summary = _sync_once()
    except Exception as e:
        print("[fleet-adb-mcp] sync failed: %s" % (str(e) or e.__class__.__name__),
              file=sys.stderr, flush=True)
        return 1
    print(json.dumps(summary, ensure_ascii=False, separators=(",", ":")), flush=True)
    return 0 if summary.get("ok") else 1


def _cmd_watch(interval):
    """--watch N：每 N 秒同步一次；日志只写 stderr，单次失败继续，Ctrl-C 退出。"""
    if interval < 1:
        interval = 1
    try:
        while True:
            try:
                summary = _sync_once()
                print("[fleet-adb-mcp] synced %s" % json.dumps(summary, ensure_ascii=False,
                                                              separators=(",", ":")),
                      file=sys.stderr, flush=True)
            except Exception as e:
                print("[fleet-adb-mcp] sync error: %s" % (str(e) or e.__class__.__name__),
                      file=sys.stderr, flush=True)
            time.sleep(interval)
    except KeyboardInterrupt:
        print("[fleet-adb-mcp] watch stopped", file=sys.stderr, flush=True)
        return 0


def _usage():
    return ("usage: fleet_adb_mcp.py                # stdio MCP server (JSON-RPC on stdin/stdout)\n"
            "       fleet_adb_mcp.py --sync         # discover ADB once and POST /api/v1/mcp/adb-sync\n"
            "       fleet_adb_mcp.py --watch [N]    # repeat --sync every N seconds (default 15)\n")


def _stdio_main():
    for raw in sys.stdin.buffer:
        try:
            line = raw.decode("utf-8", "replace").strip()
            if not line:
                continue
            msg = json.loads(line)
            if not isinstance(msg, dict):
                continue
            _handle(msg)
        except Exception as e:
            # Never write non-JSON to stdout; log to stderr only.
            try:
                print("[fleet-adb-mcp] %s" % e, file=sys.stderr, flush=True)
            except Exception:
                pass
    return 0


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        return _stdio_main()
    mode = None
    interval = 15.0
    i = 0
    while i < len(argv):
        a = argv[i]
        if a in ("-h", "--help"):
            sys.stdout.write(_usage())
            return 0
        if a == "--sync":
            if mode:
                sys.stderr.write("fleet_adb_mcp: choose only one of --sync / --watch\n")
                return 2
            mode = "sync"
        elif a == "--watch" or a.startswith("--watch="):
            if mode:
                sys.stderr.write("fleet_adb_mcp: choose only one of --sync / --watch\n")
                return 2
            mode = "watch"
            val = None
            if a.startswith("--watch="):
                val = a.split("=", 1)[1]
            elif i + 1 < len(argv) and not argv[i + 1].startswith("-"):
                i += 1
                val = argv[i]
            if val is not None:
                try:
                    interval = float(val)
                except Exception:
                    sys.stderr.write("fleet_adb_mcp: --watch needs a numeric interval in seconds\n")
                    return 2
                if interval <= 0 or interval != interval:
                    sys.stderr.write("fleet_adb_mcp: --watch interval must be > 0 seconds\n")
                    return 2
        else:
            sys.stderr.write("fleet_adb_mcp: unknown argument %r\n%s" % (a, _usage()))
            return 2
        i += 1
    if mode == "sync":
        return _cmd_sync()
    return _cmd_watch(interval)


if __name__ == "__main__":
    sys.exit(main() or 0)
