# fleet-adb MCP（公网 Streamable HTTP）

其他 AI / DSH 在公网环境中通过 `https://models.jianghugs.shop/mcp-rpc` 读写 fleet-web 设备数据；**不需要本地 Python、adb 或本地配置**。ADB 序列号来自接手机的 Windows 上运行的桥接缓存。

## 给其他 DSH 的配置（整段复制到 `cordis.patch.yml` 顶层数组）

```yaml
- id: mcp-fleet-adb
  name: "@deepseek-ai/dsh-mcp-client"
  config:
    serverName: fleet-adb
    transport: streamable-http
    url: https://models.jianghugs.shop/mcp-rpc
    headers:
      Authorization: "Bearer <MCP_TOKEN>"
    startupTimeoutMs: 30000
    toolCallTimeoutMs: 120000
    failOnStartupError: true
```

管理员登录 fleet-web 的 `/mcp` 页面时，页面上的这份片段已直接填入当前 MCP 令牌，复制即可；重启 DSH 后出现 `mcp__fleet-adb__*` 工具。
页面上的「轮换 MCP 令牌」按钮（`POST /mcp/token/rotate`，token 权限 + 确认页）会生成新 `secrets.token_urlsafe(32)` 并覆盖 `DATA/mcp-token`（0600）：旧令牌立即 401，需复制新配置并重启 DSH。

## 工具

只暴露 5 个业务工具（`list_adb_devices`、`list_fleet_devices`、`match_adb_serials`、`fill_adb_serials`、`set_device_note`）。统一语义：`fleet.device_id` 是 APK Android ID（`apk_device_id`）；`fleet.name` 是设备页「ADB 序列号」字段，只能写 `adb devices` 的 `adb_serial`，不要把 APK serial / androidId 写进名称。只操作 `approved=true` 的 fleet 设备；`name` 最长 32，`note` 最长 120，超长/非法逐项返回原因，不截断。

| 工具 | 说明 |
|---|---|
| `list_adb_devices` | 读公网 MCP 的 ADB 桥接缓存（`source:"cache"`、`age_seconds`、`stale`、`host`、`hosts` 每主机 `age/stale/count`；设备带 `host`/`host_stale`）。每个设备至少保证 `adb_serial`、`apk_device_id`（= fleet `device_id`，APK Android ID）、`state`、`status_ok`、`status_error`（缺失补空字符串）；只读 |
| `list_fleet_devices` | 列 fleet 设备（`device_id` / `name` / `note` / `approved` 至少保证；可 `query` / `only_approved`）。`name` 是 ADB 序列号字段（≤32），`note` 是备注（≤120） |
| `match_adb_serials` | **只读** fleet 视角计划（按 `device_id` 排序）：`not_approved`（未批准，找到匹配 ADB 也带 `adb_serial`）/ `not_in_adb`（已批准但 ADB 缓存/发现里没有匹配 `apk_device_id`）/ `already`（`name == adb_serial`）/ `fill`（`name` 为空/纯空白 或 `name == device_id`）/ `conflict`（其他非空不同值，带 `overwritable:true`；`overwrite=true` 只影响 `after_name` 预测，action 仍是 conflict）。每项含 `device_id`、`adb_serial`、`before_name`、`after_name`（计划预测，非写入）、`action`、`reason`；兼容保留 `apk_device_id`/`current_name`/`model`/`fleet_note`/`fleet_model`/`approved`/`host`/`host_stale`。永不写库；缓存过期时保留 `stale`/提示 |
| `fill_adb_serials` | 把 `adb_serial` 写入 fleet 设备 `name`（设备页「ADB 序列号」，最多 32 字符）。输入 `dry_run`、`overwrite`（默认 false）、可选 `device_ids`（字符串数组，只处理指定 device_id；类型非法返回 `ok:false` + 明确 error）、`allow_stale`（显式放行 stale 主机）。**只写已认证（approved）设备**；默认只写 `fill` 项；`conflict` 仅 `overwrite=true` 才写；`already` / `not_approved` / `not_in_adb` 不写并逐项给 `reason`；`adb_serial` 超过 32 直接失败原因、不截断。**写入完成后重新读取 fleet 设备列表验证**（成功以重新读到的 name 为准，不等于 `adb_serial` 记失败 `verify_failed`，`applied` 不增、`failed` 加）；`dry_run` 只预览不写不验。返回顶层 `ok`、`dry_run`、`counts`（already/fill/conflict/not_approved/not_in_adb）、`applied`、`failed`、`items`（`device_id`、`adb_serial`、`before_name`、`after_name`、`action`、`reason`；兼容 `apk_device_id`/`current_name`/`result`/`error`/`status_ok`/`host`/`host_stale`）。缓存为空或 `stale` 默认拒绝写入（`ok:false`），`allow_stale=true` 显式放行；写节流、审计、`expected_name` 旧值守卫保留 |
| `set_device_note` | 只修改设备备注 `note`（≤120 字符、拒绝控制字符、不截断；空字符串清空）；`device_id` / `note` / `expected_note` 必须为字符串（类型检查）；`expected_note` 是原子旧值守卫（`UPDATE ... WHERE COALESCE(note,'')=?`），不一致返回结构化冲突（`ok:false`、`error:"note changed"`、`before_note`/`after_note`/`current_note` = 当前值），不写库。只操作 approved 设备；返回 `before_note`、`after_note`（并保留 `note`/`changed`/`device_id`）；bump cfg_version + 审计 |

## ADB 桥接（接手机的 Windows）

公网 MCP 服务端没有 adb；由 Windows 桥接把 `adb devices` + APK `/api/v1/status`（`serial` 即 fleet device_id）的映射 POST 到 `/api/v1/mcp/adb-sync`。缓存按 `host` 分槽保存在 `settings.adb_cache_hosts`（兼容旧 `settings.adb_cache` 单主机格式），多台 Windows 桥接交替上传互不覆盖；每主机保留自己的 `ts` / `age` / `stale`（TTL 300s），读端聚合所有主机设备。

```powershell
python E:\dsh_works\screenpush\mcp\fleet_adb_mcp.py --watch 15
# 或单次
python E:\dsh_works\screenpush\mcp\fleet_adb_mcp.py --sync
```

桥接读取 `C:\Users\jianghugs\.dsh\fleet-adb-mcp.json`（url / token_file / adb），令牌文件 `~/.dsh/fleet-adb-mcp.token`。缓存过期时公网工具会返回 `stale:true` 提示，不会直接访问 adb；写入默认拒绝 stale（`ok:false`），`allow_stale=true` 可显式放行。

> 无参数启动 `fleet_adb_mcp.py` 是仅本地调试用的 stdio MCP（工具集与公网版相同，但走本地 `_discover()` 直连 adb、不读 ADB 缓存；已不用于 DSH 接入）。DSH 请使用上面的 `POST /mcp-rpc` 配置。

## fleet-web 接口（Bearer `DATA/mcp-token`）

- `POST /mcp-rpc` — Streamable HTTP MCP（JSON-RPC 2.0；无 Bearer 401；GET 405）
- 5 个工具：`list_adb_devices`、`list_fleet_devices`、`match_adb_serials`、`fill_adb_serials`、`set_device_note`
- 鉴权失败 per-IP 限速（15 分钟 20 次后 429 + `Retry-After`）并写审计；401 带 `WWW-Authenticate: Bearer`；JSON-RPC batch 最多 20 条；写工具另有 per-IP 节流
- `GET /api/v1/mcp/ping`、`GET /api/v1/mcp/devices`
- `POST /api/v1/mcp/devices/name` — `{device_id,name,expected_name}`，不匹配 409；返回带 `before_name`/`after_name`（兼容旧字段）
- `POST /api/v1/mcp/devices/note` — `{device_id,note,expected_note?}`，不匹配 409；空字符串清空备注；返回带 `before_note`/`after_note`（成功 / unchanged / 409 均带）
- `POST /api/v1/mcp/adb-sync` — 桥接上传 `{host,devices:[...]}`，最多 200 台；按 host 分槽（`settings.adb_cache_hosts`）
