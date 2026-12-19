# fleet-adb MCP（MCP：list_fleet_devices / fill_adb_serials / set_device_note）

其他 AI / DSH 在公网环境中通过 `https://models.jianghugs.shop/mcp-rpc` 读写 fleet-web 设备数据；**不需要本地 Python、adb 或本地配置**。设备名称（`name`）可在 Web「设备」页手填，也可由调用方通过 `fill_adb_serials` 传入显式的 `device_id → adb_serial` 映射来填写。服务端没有 ADB 缓存、不运行 adb。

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

只暴露 3 个业务工具（`list_fleet_devices`、`fill_adb_serials`、`set_device_note`）。统一语义：`fleet.device_id` 是 APK Android ID（`apk_device_id`）；`fleet.name` 是设备页的设备名（≤32 字符）；`note` 是备注（≤120 字符）；只操作 `approved=true` 的 fleet 设备；超长/非法逐项返回原因，不截断。待认证和已吊销设备仍可列出（含 `approved:false`、最后上报时间），但 `online` 恒为 `false`；在线只指向已认证且仍在其活动窗口的设备。告警、看板和 `only_approved` 只包括已认证设备。

| 工具 | 说明 |
|---|---|
| `list_fleet_devices` | 列 fleet 设备（`device_id` / `name` / `note` / `approved` 至少保证；可 `query` / `only_approved`）。`name` 是设备页手填的设备名（≤32），`note` 是备注（≤120）。只读 |
| `fill_adb_serials` | 按调用方显式传入的 `items`（`[{device_id, adb_serial}]`）和/或 `mapping`（`{"<device_id>": "<adb_serial>"}`）填写设备 `name`（设备页的「ADB 序列号」字段，≤32 字符）。至少给 `items` / `mapping` 之一；`dry_run` 默认 false（只预览不写）；`overwrite` 默认 false（默认不覆盖已有不同名）；`additionalProperties: false`。不读 ADB 缓存、不运行 adb，绝不从 APK serial / Android ID 推断；只写 approved 设备；写后重读 fleet 列表验证 `after_name`；`plan_action` 保留计划类别，`action` 同步更新为最终实际类别（写入后变成 `fill`，冲突/丢失后再验证失败记 `conflict`，读校验失败记 `fill`）；`result` 最终值为 `updated` / `unchanged` / `failed` / `conflict` / `not_approved` / `not_found` / `invalid`（dry_run 为 `would_fill` / `would_overwrite`）；`counts` 按最终 `result` 统计并始终填全上述键，`applied`/`changed` = `updated` 数，`failed` = `failed` 数，均从最终 `items` 计算 |
| `set_device_note` | 只修改设备备注 `note`（≤120 字符、拒绝控制字符、不截断；空字符串清空）；`device_id` / `note` / `expected_note` 必须为字符串（类型检查）；`expected_note` 是原子旧值守卫（`UPDATE ... WHERE COALESCE(note,'')=?`），不一致返回结构化冲突（`ok:false`、`error:"note changed"`、`before_note`/`after_note`/`current_note` = 当前值），不写库。只操作 approved 设备；返回 `before_note`、`after_note`（并保留 `note`/`changed`/`device_id`）；只改备注，不改配置版本、不触发配置待生效，写审计（备注不是下发配置） |

### `fill_adb_serials` 参数与返回

- 输入 schema：`items`（可选数组，每项 `{device_id: string, adb_serial: string}`）、`mapping`（可选对象 `{"<device_id>": "<adb_serial>"}`）、`dry_run`（bool，默认 false）、`overwrite`（bool，默认 false）；`additionalProperties: false`；`items` 与 `mapping` **至少提供一个**（`anyOf` 声明 + 服务端校验）。
- 合并去重：`items` 与 `mapping` 同时给出时合并处理（等价，无优先级）。同一 `device_id` 相同 `adb_serial` 重复出现 → 去重为一条；同一 `device_id` 对应两个不同 `adb_serial`（`items` 内部、`mapping` 内部或两者之间）→ **整次调用拒绝**（`ok:false`，`error:"conflicting adb_serial for device_id ..."`，不写任何设备）。
- `adb_serial` 来源：只取调用方本次显式传入的值；服务端没有 ADB 缓存、不运行 adb，也绝不从 APK serial / Android ID 推断。
- 校验与分类（逐项，按 `device_id` 升序输出）：`device_id` 不合法或 `adb_serial` 非字符串 / 空 / 纯空白 / 超长（>32）/ 含控制字符 → `action:"invalid"` + `reason`，**不截断**；`device_id` 不存在 → `not_found`；未认证 → `not_approved`；`name` 已等于 serial → `already`；`name` 为空、纯空白或等于 `device_id` → `fill`；其他非空不同名 → `conflict`（`overwritable:true`，仅 `overwrite=true` 才写）。
- `dry_run:true`：只返回计划（`result:"would_fill"` / `"would_overwrite"`），不写库、不占写节流额度。
- 实际写入：原子条件 `UPDATE devices SET name=?, cfg_version=cfg_version+1 WHERE device_id=? AND COALESCE(name,'')=? AND approved=1`（计划时的旧名作为守卫），bump `cfg_version`、写审计；写完后重新读取 fleet 列表，以实际 `name` 填每个 item 的 `after_name`，与 `adb_serial` 不一致记 `result:"failed"`、`reason:"verify_failed: ..."`。
- 返回至少：`ok`、`dry_run`、`overwrite`、`changed`、`applied`、`failed`、`counts`（`updated` / `unchanged` / `failed` / `conflict` / `not_approved` / `not_found` / `invalid`，dry_run 另可含 `would_fill` / `would_overwrite`；全部键始终齐全）、`items`（每项至少 `device_id`、`adb_serial`、`before_name`、`after_name`、`plan_action`、`action`、`reason`、`result`，另有 `error`、`overwritable` 等）。旧版返回字段（`ok` / `dry_run` / `overwrite` / `changed` / `applied` / `failed` / `counts` / `items`）保持兼容；`counts` 的旧计划类键不再用于计数，改名或校验失败不再与最终状态矛盾。不再有 `allow_stale` / 缓存字段。
- `ok`：有写入失败 → `ok:false`（`partial_failure` / `all_failed`）；非 dry_run 且没有写入但存在冲突 → `ok:false, error:"conflict"`；非 dry_run 且没有写入但存在非法项 → `ok:false, error:"invalid_items"`；dry_run 始终返回计划（输入类错误除外）。

## ADB 缓存 / 桥接（已移除）

服务端不再有 ADB 缓存或桥接，以下功能已整体移除，不再存在：

- `list_adb_devices`、`match_adb_serials` 两个工具（调用返回 unknown tool）；
- `POST /api/v1/mcp/adb-sync` 桥接上传接口（现在返回 404）；
- `settings.adb_cache` / `settings.adb_cache_hosts` 缓存（代码不再读取或写入；已有数据库里的旧键不会自动清理，可手动 `DELETE FROM settings WHERE k IN ('adb_cache','adb_cache_hosts')`）；
- `fleet_adb_mcp.py --sync` / `--watch` 的 ADB 发现与缓存同步模式（`--sync` / `--watch` 参数已移除，传入会报 unknown argument）。

`fill_adb_serials` 恢复保留（工具名沿用），但不再读取任何 ADB 缓存：`device_id → adb_serial` 映射完全由调用方提供（例如本地知道 `apk_device_id` 与 `adb devices` 序列号对应关系的 AI 把对应关系通过 `items` 或 `mapping` 传入）。设备名称仍可在 Web「设备」页手填。

`mcp/fleet_adb_mcp.py` 现在只保留 stdio MCP（工具集与公网版相同，共 3 个工具；只读 `GET /api/v1/mcp/devices`、写 `POST /api/v1/mcp/devices/name` 与 `POST /api/v1/mcp/devices/note`；不调用 adb）。`fill_adb_serials` 先把 `items` / `mapping` 校验并按 `GET /api/v1/mcp/devices` 分类，`dry_run` 到此为止；非 dry_run 时逐项 `POST /api/v1/mcp/devices/name`（带 `expected_name` 旧值守卫），写后重新拉 `GET /api/v1/mcp/devices` 验证 `after_name`。公网 `/mcp-rpc` 复用这里的纯业务状态机与目录校验适配器，只换数据源；stdio 配置与凭据不参与服务端加载。仅用于本地调试，DSH 接入请使用上面的 `POST /mcp-rpc` 配置。

## `/mcp` 页面文案（与实现一致）

- `set_device_note`：**只改备注，不改配置版本、不触发配置待生效**；并写审计。

## fleet-web 接口（Bearer `DATA/mcp-token`）

- `POST /mcp-rpc` — Streamable HTTP MCP（JSON-RPC 2.0；无 Bearer 401；GET 405）
- 3 个工具：`list_fleet_devices`、`fill_adb_serials`、`set_device_note`
- 鉴权失败 per-IP 限速（15 分钟 20 次后 429 + `Retry-After`）并写审计；401 带 `WWW-Authenticate: Bearer`；JSON-RPC batch 最多 20 条；写工具另有 per-IP 节流
- `GET /api/v1/mcp/ping`、`GET /api/v1/mcp/devices`
- `POST /api/v1/mcp/devices/note` — `{device_id,note,expected_note?}`，不匹配 409；空字符串清空备注；返回带 `before_note`/`after_note`（成功 / unchanged / 409 均带）
- 备注写入不改 `cfg_version` / 配置待生效；`name` 修改仍 bump 版本。当前 MCP 仅 3 个工具；已移除的 ADB 缓存 / 桥接不提供，显式 `fill_adb_serials` 映射及 `items` 为写入依据。
- `POST /api/v1/mcp/devices/name` — `{device_id,name,expected_name?}`，写设备名（≤32 字符，不依赖任何缓存）；不匹配 409；返回带 `before_name`/`after_name`（兼容旧字段）。`fill_adb_serials` 的逐项写入走同一服务端校验逻辑；中间态仅在内部排队，不对外返回 `queued` 或 `pending`，最终 `updated`/`unchanged`/`failed`/`conflict` 与 items 一致
