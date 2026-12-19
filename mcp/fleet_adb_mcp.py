#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""fleet-adb MCP server (stdio, stdlib only).

Local stdio MCP server exposing the fleet-web device data (three tools:
list_fleet_devices, fill_adb_serials, set_device_note) to any MCP client. It
only talks to the fleet-web REST API (GET /api/v1/mcp/devices, POST
/api/v1/mcp/devices/name, POST /api/v1/mcp/devices/note); it never runs adb and
has no ADB discovery / cache / bridge mode. fill_adb_serials only uses the
explicit device_id -> adb_serial mapping passed by the caller (items and/or
mapping); nothing is inferred from the APK serial / Android ID.

Usage:
  (no args)       stdio MCP server — JSON-RPC on stdin, JSON only on stdout
  -h / --help     print usage
"""
import json
import os
import re
import sys
import urllib.error
import urllib.request

SERVER_NAME = "fleet-adb"
SERVER_VERSION = "1.0.0"
# 以下纯业务函数也被 fleet-web 的 /mcp-rpc 复用，保证 HTTP 与本地 stdio 的校验/计数不漂移。
MCP_PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05", "2024-10-07")
MCP_PROTOCOL_LATEST = MCP_PROTOCOL_VERSIONS[0]
NAME_MAX = 32
PLAN_ACTIONS = ("already", "fill", "conflict", "not_approved", "not_found", "invalid")
RESULT_ACTIONS = ("updated", "unchanged", "failed", "conflict", "not_approved", "not_found", "invalid",
                  "would_fill", "would_overwrite")
CONFIG_PATH = os.environ.get("FLEET_ADB_MCP_CONFIG") or os.path.join(
    os.path.expanduser("~"), ".dsh", "fleet-adb-mcp.json"
)
DEFAULT_URL = "https://models.jianghugs.shop"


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
    return cfg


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


def _tool_list_fleet_devices(args):
    devs = _fleet_devices()
    return _format_fleet_devices(args, devs)


def _format_fleet_devices(args, devices):
    devs = _norm_fleet_rows(devices)
    q = str((args or {}).get("query") or "").strip().lower()
    if q:
        devs = [x for x in devs if any(q in str(x.get(k) or "").lower()
                                    for k in ("device_id", "name", "note", "model"))]
    only = _arg_bool((args or {}).get("only_approved"))
    if only:
        devs = [x for x in devs if x.get("approved")]
    for dev in devs:
        if not dev.get("approved"):
            dev["online"] = False  # 未批准/已吊销绝不显示为在线；保留最后上报供管理界面显示。
    return {"ok": True, "count": len(devs), "devices": devs}


def _mcp_list_fleet_devices(args, devices):
    return _format_fleet_devices(args, devices)


def _empty_counts():
    return {k: 0 for k in RESULT_ACTIONS}


def _count_actions(items):
    counts = _empty_counts()
    for x in items or []:
        k = x.get("result") or ""
        if k:
            counts[k] = counts.get(k, 0) + 1
    return counts


def _fill_input_error(msg, dry_run, overwrite):
    return {"ok": False, "error": msg, "dry_run": dry_run, "overwrite": overwrite,
            "changed": 0, "applied": 0, "failed": 0,
            "counts": _empty_counts(), "items": []}


def _apply_name(device_id, name, expected, ip):
    """fleet-web 写适配器的原子旧值守卫（approved=1 + expected_name）。"""
    if not q("SELECT 1 FROM devices WHERE device_id=? AND approved=1", (device_id,), one=True):
        return 409, {"msg": "device not approved"}
    if expected is not None:
        n = qx("UPDATE devices SET name=?, cfg_version=cfg_version+1 WHERE device_id=? "
               "AND COALESCE(name,'')=? AND approved=1", (name, device_id, expected))
    else:
        n = qx("UPDATE devices SET name=?, cfg_version=cfg_version+1 WHERE device_id=? AND approved=1",
               (name, device_id))
    if not n:
        return 409, {"msg": "name changed"}
    audit("mcp", "MCP 填写 ADB 序列号", target=device_id, detail="%s → %s" % (expected or "(空)", name), ip=ip)
    return 200, {"code": 0, "changed": True, "before_name": expected or "", "after_name": name}


def _http_name(post, device_id, name, expected):
    payload = {"device_id": device_id, "name": name}
    if expected is not None:
        payload["expected_name"] = expected
    try:
        st, obj = post(payload)
        return st, obj if isinstance(obj, dict) else {}
    except Exception as e:
        return 0, {"error": str(e)[:500]}


def _write_device_name(self, payload):
    if not self.mcp_authorized():
        return 401, {"msg": "mcp unauthorized"}
    did, nm = payload.get("device_id"), payload.get("name")
    expected = payload.get("expected_name")
    if not isinstance(did, str) or not isinstance(nm, str):
        return 400, {"msg": "invalid device_id or name: must be strings"}
    did, nm = did.strip(), nm.strip()
    if not re.fullmatch(r"[A-Za-z0-9._:-]{4,64}", did) or not nm or len(nm) > NAME_MAX:
        return 400, {"msg": "invalid device_id or name"}
    if any(ord(ch) < 32 for ch in nm) or (expected is not None and not isinstance(expected, str)):
        return 400, {"msg": "invalid name or expected_name"}
    row = q("SELECT name, approved FROM devices WHERE device_id=?", (did,), one=True)
    if not row:
        return 404, {"msg": "device not found", "before_name": "", "after_name": ""}
    cur = row["name"] or ""
    if not row["approved"]:
        return 409, {"msg": "device not approved", "before_name": cur, "after_name": cur}
    if expected is not None and expected != cur:
        return 409, {"msg": "name changed", "current_name": cur, "before_name": cur, "after_name": cur}
    if nm == cur:
        return 200, {"code": 0, "changed": False, "device_id": did, "name": nm, "before_name": cur, "after_name": cur}
    blocked, wait = _mcp_write_hit(client_ip(self))
    if blocked:
        return 429, {"msg": "too many MCP writes", "before_name": cur, "after_name": cur, "_retry": wait}
    result = _apply_name(did, nm, expected, client_ip(self))
    if result[0] == 409:
        row2 = q("SELECT name, approved FROM devices WHERE device_id=?", (did,), one=True)
        if not row2:
            return 404, {"msg": "device not found", "before_name": "", "after_name": ""}
        cur2 = row2["name"] or ""
        if not row2["approved"]:
            return 409, {"msg": "device not approved", "before_name": cur2, "after_name": cur2}
        return 409, {"msg": "name changed", "current_name": cur2, "before_name": cur2, "after_name": cur2}
    return result[0], {"changed": True, "device_id": did, "name": nm, "before_name": cur, "after_name": nm,
                       "code": 0}


def _set_device_name(self, payload):
    st, obj = _write_device_name(self, payload)
    self.send_json(st, obj, extra=[("Retry-After", str(obj["_retry"]))] if "_retry" in obj else None)
    return st, obj


def _fill_adb_serials(args, fleet, ip, write_device_name, set_device_name, list_devices=None):
    """共享最终状态机；plan_action 保持计划语义，action 与 result 反映最后一次真实写入/验证。"""
    """按调用方显式给的 device_id -> adb_serial 映射填写设备 name。

    不读 ADB 缓存、不调用 adb、不从 APK serial / Android ID 推断。
    先本地按 fleet 列表做只读分类（dry_run 到此为止），非 dry_run 时逐项
    POST /api/v1/mcp/devices/name（带 expected_name 旧值守卫），写后重新
    拉取 _fleet_devices() 验证 after_name。
    """
    args = args if isinstance(args, dict) else {}
    dry_run = _arg_bool(args.get("dry_run"))
    overwrite = _arg_bool(args.get("overwrite"))

    def _err(msg):
        return _fill_input_error(msg, dry_run, overwrite)

    extra = sorted(k for k in args if k not in ("items", "mapping", "dry_run", "overwrite"))
    if extra:
        return _err("unknown argument(s): %s (allowed: items, mapping, dry_run, overwrite)"
                    % ", ".join(extra))
    raw_items = args.get("items")
    raw_mapping = args.get("mapping")
    if raw_items is None and raw_mapping is None:
        return _err("items or mapping is required")
    if raw_items is not None and not isinstance(raw_items, list):
        return _err("invalid items: must be an array of {device_id, adb_serial} objects")
    if raw_mapping is not None and not isinstance(raw_mapping, dict):
        return _err("invalid mapping: must be an object {device_id: adb_serial}")

    raw_pairs = []
    for it in (raw_items or []):
        if not isinstance(it, dict):
            return _err("invalid items: every item must be an object {device_id, adb_serial}")
        if any(k not in ("device_id", "adb_serial") for k in it):
            return _err("invalid items: object may contain only device_id and adb_serial")
        raw_pairs.append((it.get("device_id"), it.get("adb_serial")))
    for k, v in (raw_mapping or {}).items():
        raw_pairs.append((k, v))

    # 合并 / 去重：相同 device_id 相同 adb_serial 只留一条；不同则整次拒绝。
    merged = {}
    bad_items = []
    for did_raw, ser_raw in raw_pairs:
        if not isinstance(did_raw, str) or not did_raw.strip():
            bad_items.append({
                "device_id": (did_raw if isinstance(did_raw, str) else str(did_raw or "")),
                "adb_serial": (ser_raw if isinstance(ser_raw, str) else ""),
                    "before_name": "", "after_name": "", "action": "invalid", "plan_action": "invalid",
                "reason": "invalid device_id", "result": "invalid",
            })
            continue
        did = did_raw.strip()
        if did in merged:
            a = merged[did]
            same = ((a.strip() == ser_raw.strip()) if isinstance(a, str) and isinstance(ser_raw, str)
                    else (a == ser_raw))
            if not same:
                return _err("conflicting adb_serial for device_id %s: the same device_id cannot map "
                            "to two different adb_serial values (dedupe requires identical values)" % did)
            continue
        merged[did] = ser_raw

    by_id = {d.get("device_id"): d for d in fleet}

    results = []
    writable = []
    for did in sorted(merged):
        ser_raw = merged[did]
        it = {
            "device_id": did,
            "adb_serial": ser_raw if isinstance(ser_raw, str) else "",
            "before_name": "", "after_name": "",
            "action": "invalid", "plan_action": "invalid", "reason": "", "result": "invalid",
        }
        results.append(it)
        if not re.fullmatch(r"[A-Za-z0-9._:-]{4,64}", did):
            it["reason"] = "invalid device_id"
            continue
        if not isinstance(ser_raw, str):
            it["reason"] = "invalid adb_serial: must be a string"
            continue
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in ser_raw):
            it["reason"] = "invalid adb_serial: control characters not allowed"
            continue
        nm = ser_raw.strip()
        it["adb_serial"] = nm
        if not nm:
            it["reason"] = "invalid adb_serial: empty"
            continue
        if len(nm) > NAME_MAX:
            it["reason"] = "invalid adb_serial: too long (%d chars, max %d); not truncated" % (len(nm), NAME_MAX)
            continue
        d = by_id.get(did)
        if not d:
            it["action"] = it["plan_action"] = "not_found"
            it["reason"] = "device not found"
            it["result"] = "not_found"
            continue
        cur = str(d.get("name") or "")
        it["before_name"] = cur
        it["after_name"] = cur
        if not d.get("approved"):
            it["action"] = "not_approved"
            it["plan_action"] = "not_approved"
            it["reason"] = "device not approved"
            it["result"] = "not_approved"
            continue
        if cur == nm:
            it["action"] = "already"
            it["plan_action"] = "already"
            it["reason"] = "name already equals adb_serial"
            it["result"] = "unchanged"
            continue
        if cur.strip() == "" or cur.strip() == did:
            it["action"] = "fill"
            it["plan_action"] = "fill"
            it["reason"] = "name is empty" if cur.strip() == "" else "name equals device_id"
            it["after_name"] = nm
            if dry_run:
                it["result"] = "would_fill"
            else:
                it["result"] = "queued"
                writable.append(it)
            continue
        it["action"] = "conflict"
        it["plan_action"] = "conflict"
        it["overwritable"] = True
        it["reason"] = "name differs from adb_serial (pass overwrite=true to replace)"
        if overwrite:
            it["after_name"] = nm
            if dry_run:
                it["result"] = "would_overwrite"
            else:
                it["result"] = "queued"
                writable.append(it)
        else:
            it["result"] = "conflict"

    results.extend(bad_items)
    results.sort(key=lambda z: z.get("device_id") or "")

    def fresh_devices():
        if list_devices is not None:
            return list_devices()
        st, obj = set_device_name
        return obj.get("devices") or []
    return _finish_fill(results, writable, ip, dry_run, overwrite, write_device_name, fresh_devices)

def _tool_fill_adb_serials(args):
    args = args if isinstance(args, dict) else {}
    try:
        fleet = _fleet_devices()
    except Exception as e:
        return _fill_input_error("cannot read fleet devices: %s" % str(e)[:300],
                                 _arg_bool(args.get("dry_run")), _arg_bool(args.get("overwrite")))
    def list_for_verify():
        st, obj = _fleet_request("GET", "/api/v1/mcp/devices")
        if st != 200 or not isinstance(obj, dict) or obj.get("code") != 0:
            raise RuntimeError("cannot re-read fleet devices")
        return obj.get("devices") or []

    return _fill_adb_serials(args, fleet, "", lambda p: _fleet_request(
        "POST", "/api/v1/mcp/devices/name", p, allow_error=True), None, list_for_verify)


def _finish_fill(results, writable, ip, dry_run, overwrite, write_device_name, fresh_devices):
    applied = 0
    failed = 0
    pending_verify = []
    for it in writable:
        did = it["device_id"]
        nm = it["adb_serial"]
        old = it["before_name"]
        try:
            st, obj = _http_name(write_device_name, did, nm, old)
        except Exception as e:
            it["reason"] = it["error"] = str(e)[:500]
            continue
        obj = obj if isinstance(obj, dict) else {}
        if st == 200 and obj.get("code") == 0:
            if obj.get("changed"):
                it["after_name"] = str(obj.get("after_name") if obj.get("after_name") is not None else nm)
                it["result"] = "queued"
                it["action"] = "fill"
                pending_verify.append(it)
            else:
                it["result"] = "unchanged"
                it["after_name"] = str(obj.get("after_name") if obj.get("after_name") is not None else old)
        elif st == 409 and obj.get("msg") == "name changed":
            it["result"] = "conflict"
            it["current_name"] = str(obj.get("current_name") or "")
            it["action"] = "conflict"
            it["after_name"] = str(obj.get("after_name") if obj.get("after_name") is not None
                                    else it["current_name"])
            it["reason"] = ("name changed since plan: expected %r, now %r" % (old, it["current_name"]))
            it["error"] = "name changed since plan"
        else:
            it["result"] = "failed"
            if isinstance(obj, dict) and obj.get("before_name") is not None:
                it["after_name"] = str(obj.get("before_name"))
            it["action"] = "conflict" if it["after_name"] else "fill"
            msg = obj.get("msg") or obj.get("error") or ("fleet API HTTP %d" % st)
            if st == 429:
                msg = "write_rate_limited"
            it["reason"] = it["error"] = str(msg)[:300]
            if it["action"] != "conflict" or it.get("after_name") not in ("", old):
                it["after_name"] = old

    if pending_verify:
        try:
            fresh = {str(d.get("device_id") or ""): d for d in (fresh_devices() or [])}
        except Exception as e:
            fresh = None
            for it in pending_verify:
                it["result"] = "failed"
                it["reason"] = it["error"] = ("verify_failed: cannot re-read fleet devices: %s"
                                               % str(e)[:200])
            pending_verify = []
        if fresh is not None:
            for it in pending_verify:
                did = it["device_id"]
                actual = str((fresh.get(did) or {}).get("name") or "")
                it["after_name"] = actual
                if actual == it["adb_serial"]:
                    it["result"] = "updated"
                    if it["plan_action"] == "conflict":
                        it["overwritten"] = True
                else:
                    it["result"] = "failed"
                    it["action"] = "conflict" if actual else "fill"
                    it["error"] = ("verify_failed: name after write is %r, expected %r"
                                   % (actual, it["adb_serial"]))
                    it["reason"] = it["error"]

    counts = _count_actions(results)
    applied = sum(1 for it in results if it.get("result") == "updated")
    failed = sum(1 for it in results if it.get("result") == "failed")
    out = {"ok": True, "dry_run": dry_run, "overwrite": overwrite,
           "changed": applied, "applied": applied, "failed": failed,
           "counts": counts, "items": results}
    if failed:
        out["ok"] = False
        out["error"] = "partial_failure" if applied else "all_failed"
        out["message"] = "写入失败 %d 台（成功 %d 台）" % (failed, applied)
    elif (not dry_run) and applied == 0 and counts.get("conflict"):
        out["ok"] = False
        out["error"] = "conflict"
        out["message"] = ("没有写入任何设备：%d 台因设备名已是不同值而冲突"
                          "（overwrite=true 可覆盖已有不同值）。" % counts.get("conflict"))
    elif (not dry_run) and applied == 0 and counts.get("invalid"):
        out["ok"] = False
        out["error"] = "invalid_items"
        out["message"] = "没有写入任何设备：%d 项输入非法（见 items[].reason）。" % counts.get("invalid")
    elif dry_run:
        out["message"] = "dry_run：只返回计划，未写入。"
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
        "name": "list_fleet_devices",
        "description": ("List fleet-web devices. Each device has at least device_id, name, note and approved (plus "
                        "model, online, app version). device_id is the APK Android ID (apk_device_id); `name` is the "
                        "device name entered manually on the Web device page (max 32 chars); `note` max 120 chars. "
                        "Only approved devices can have online=true; pending/revoked devices keep last_seen but online=false."),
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
        "name": "fill_adb_serials",
        "description": ("Fill fleet-web device name (the device page's ADB 序列号 field, max 32 chars) from an "
                        "explicit device_id -> adb_serial mapping supplied by the caller: items (array of "
                        "{device_id, adb_serial}) and/or mapping (object {\"<device_id>\": \"<adb_serial>\"}), "
                        "at least one required. Both may be given and are merged; duplicate device_id with the "
                        "same adb_serial is deduplicated, while one device_id mapped to two different "
                        "adb_serial values rejects the whole call (ok:false, no writes). No ADB cache / adb "
                        "call is used; adb_serial is never inferred from the APK serial / Android ID. Only "
                        "approved devices are written. adb_serial must be a non-empty string of at most 32 "
                        "chars without control characters (invalid values fail per item, never truncated). "
                        "Action per item: already / fill (name empty, whitespace-only or == device_id) / "
                        "conflict (other non-empty name; written only with overwrite=true) / not_approved / "
                        "not_found / invalid. dry_run=true returns the plan only; otherwise each writable item "
                        "is POSTed to /api/v1/mcp/devices/name with expected_name and the fleet list is "
                        "re-read to verify after_name. Returns ok, dry_run, overwrite, changed, applied, "
                        "failed, counts (by final result: updated/unchanged/failed/conflict/not_approved/"
                        "not_found/invalid; dry_run: would_fill/would_overwrite; zero-filled), items (device_id, "
                        "adb_serial, before_name, after_name, plan_action, action, reason, result). action is "
                        "updated to reflect the final write/check, while plan_action preserves the planned category; "
                        "counts, applied and failed always match final items."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "items": {
                    "type": "array",
                    "description": "explicit device_id -> adb_serial pairs",
                    "items": {
                        "type": "object",
                        "properties": {
                            "device_id": {"type": "string"},
                            "adb_serial": {"type": "string"},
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
                "dry_run": {"type": "boolean", "default": False},
                "overwrite": {"type": "boolean", "default": False},
            },
            "anyOf": [{"required": ["items"]}, {"required": ["mapping"]}],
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
    "list_fleet_devices": _tool_list_fleet_devices,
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
            "instructions": ("Local stdio MCP server (DSH normally connects to the public POST /mcp-rpc). "
                             "3 tools: list_fleet_devices (device_id = APK Android ID; name = device name entered "
                             "manually on the Web device page, max 32 chars; note max 120 chars); "
                             "fill_adb_serials (writes device name from an explicit device_id -> adb_serial "
                             "mapping you supply via items and/or mapping; approved devices only; dry_run "
                             "previews; overwrite=true replaces a different existing name; no ADB cache on the "
                             "server, adb_serial is never inferred); set_device_note (<=120 chars, "
                             "expected_note old-value guard)."),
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


def _usage():
    return ("usage: fleet_adb_mcp.py              # stdio MCP server (JSON-RPC on stdin/stdout)\n"
            "       fleet_adb_mcp.py --help       # show this help\n"
            "Only 3 tools: list_fleet_devices, fill_adb_serials, set_device_note (fleet-web REST API).\n"
            "fill_adb_serials needs the caller to pass items and/or mapping (device_id -> adb_serial).\n"
            "The old ADB discovery / cache bridge modes (--sync / --watch) were removed.\n")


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
    if len(argv) == 1 and argv[0] in ("-h", "--help"):
        sys.stdout.write(_usage())
        return 0
    sys.stderr.write("fleet_adb_mcp: unknown argument %r\n%s" % (argv[0], _usage()))
    return 2


if __name__ == "__main__":
    sys.exit(main() or 0)
