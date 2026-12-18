#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""fleet-adb MCP server (stdio, stdlib only).

Local stdio MCP server exposing the fleet-web device data (two tools:
list_fleet_devices, set_device_note) to any MCP client. It only talks to the
fleet-web REST API (GET /api/v1/mcp/devices, POST /api/v1/mcp/devices/note);
it never runs adb and has no ADB discovery / cache / bridge mode.

Usage:
  (no args)       stdio MCP server — JSON-RPC on stdin, JSON only on stdout
  -h / --help     print usage
"""
import json
import os
import sys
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
    q = str((args or {}).get("query") or "").strip().lower()
    if q:
        devs = [x for x in devs if any(q in str(x.get(k) or "").lower()
                                    for k in ("device_id", "name", "note", "model"))]
    only = _arg_bool((args or {}).get("only_approved"))
    if only:
        devs = [x for x in devs if x.get("approved")]
    return {"ok": True, "count": len(devs), "devices": devs}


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
                        "device name entered manually on the Web device page (max 32 chars); `note` max 120 chars."),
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
                             "2 tools: list_fleet_devices (device_id = APK Android ID; name = device name entered "
                             "manually on the Web device page, max 32 chars; note max 120 chars) and "
                             "set_device_note (<=120 chars, expected_note old-value guard)."),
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
            "Only 2 tools: list_fleet_devices, set_device_note (fleet-web REST API).\n"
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
