# fleet-adb MCP（MCP：list_fleet_devices / set_device_note）

其他 AI / DSH 在公网环境中通过 `https://models.jianghugs.shop/mcp-rpc` 读写 fleet-web 设备数据；**不需要本地 Python、adb 或本地配置**。设备名称（`name`）在 Web「设备」页手填；ADB 缓存 / 桥接 / 自动匹配填名功能已移除。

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

只暴露 2 个业务工具（`list_fleet_devices`、`set_device_note`）。统一语义：`fleet.device_id` 是 APK Android ID（`apk_device_id`）；`fleet.name` 是设备页手填的设备名（≤32 字符）；`note` 是备注（≤120 字符）；只操作 `approved=true` 的 fleet 设备；超长/非法逐项返回原因，不截断。

| 工具 | 说明 |
|---|---|
| `list_fleet_devices` | 列 fleet 设备（`device_id` / `name` / `note` / `approved` 至少保证；可 `query` / `only_approved`）。`name` 是设备页手填的设备名（≤32），`note` 是备注（≤120）。只读 |
| `set_device_note` | 只修改设备备注 `note`（≤120 字符、拒绝控制字符、不截断；空字符串清空）；`device_id` / `note` / `expected_note` 必须为字符串（类型检查）；`expected_note` 是原子旧值守卫（`UPDATE ... WHERE COALESCE(note,'')=?`），不一致返回结构化冲突（`ok:false`、`error:"note changed"`、`before_note`/`after_note`/`current_note` = 当前值），不写库。只操作 approved 设备；返回 `before_note`、`after_note`（并保留 `note`/`changed`/`device_id`）；bump cfg_version + 审计 |

## ADB 缓存 / 桥接（已移除）

以下功能已整体移除，不再存在：

- `list_adb_devices`、`match_adb_serials`、`fill_adb_serials` 三个工具；
- `POST /api/v1/mcp/adb-sync` 桥接上传接口（现在返回 404）；
- `settings.adb_cache` / `settings.adb_cache_hosts` 缓存（代码不再读取或写入；已有数据库里的旧键不会自动清理，可手动 `DELETE FROM settings WHERE k IN ('adb_cache','adb_cache_hosts')`）；
- `fleet_adb_mcp.py --sync` / `--watch` 的 ADB 发现与缓存同步模式（`--sync` / `--watch` 参数已移除，传入会报 unknown argument）。

设备名称请在 Web「设备」页手填。

`mcp/fleet_adb_mcp.py` 现在只保留 stdio MCP（工具集与公网版相同，共 2 个工具；只读 `GET /api/v1/mcp/devices`、写 `POST /api/v1/mcp/devices/note`；不再调用 adb）。仅用于本地调试，DSH 接入请使用上面的 `POST /mcp-rpc` 配置。

## fleet-web 接口（Bearer `DATA/mcp-token`）

- `POST /mcp-rpc` — Streamable HTTP MCP（JSON-RPC 2.0；无 Bearer 401；GET 405）
- 2 个工具：`list_fleet_devices`、`set_device_note`
- 鉴权失败 per-IP 限速（15 分钟 20 次后 429 + `Retry-After`）并写审计；401 带 `WWW-Authenticate: Bearer`；JSON-RPC batch 最多 20 条；写工具另有 per-IP 节流
- `GET /api/v1/mcp/ping`、`GET /api/v1/mcp/devices`
- `POST /api/v1/mcp/devices/note` — `{device_id,note,expected_note?}`，不匹配 409；空字符串清空备注；返回带 `before_note`/`after_note`（成功 / unchanged / 409 均带）
- `POST /api/v1/mcp/devices/name` — 普通 REST 兼容保留（`{device_id,name,expected_name}`，手动改设备名，不依赖任何缓存）；不匹配 409；返回带 `before_name`/`after_name`（兼容旧字段）。不再用于 ADB 自动填名
