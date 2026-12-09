# 手机 API 契约（Flutter 原生 App ↔ StockLoc PC 服务）

> 本文是 **客户端与服务端之间唯一的接口契约**。Flutter 工程师与 Python 工程师按本文各写一半，不需要再开会确认字段。
>
> 取代 `docs/手机端方案.md` §3 的接口部分。**客户端的形态变了**（PWA → Flutter 原生 App），所以：
> - 不再需要自签证书与 HTTPS：明文 `http://` 就是主路径，HTTPS 降为可选能力，**不作为前置条件**。
> - 不再受浏览器安全上下文限制：没有 Service Worker / IndexedDB / CORS / `crypto.subtle` 的问题，离线改由 App 自带的 SQLite 承担。
> - 「手机不生成 op」这条不变（见 §4.6）。
> - 合并规则**只有一份**，仍然在 `docs/同步方案.md`（下称《同步》）§5；本文只规定「怎么把这些状态发出去」，不另立规则。
>
> 现状基线：阶段 1（服务骨架 + 配对鉴权 + TLS）已实现，代码在 `stockloc/mobile/`。阶段 2 起的接口尚未实现，本文是它们的规格。**实现落点与现状差异见附录 A**，动手前先看那一节。

---

## 0. 一句话摘要

| 问题 | 结论 |
| --- | --- |
| 传输 | 明文 HTTP，`http://<host>:8760`；`<host>` 可以是 `192.168.1.5`、`stockloc.local`、`box.local`。端口可被占用时自动 +1 |
| HTTPS | 可选，`https://<host>:8761`，同一套路由。**不要求客户端必须支持** |
| 版本 | 路径固定 `/api/...`，版本号走响应体 `api` 字段（当前 `1`）。破坏性变更才开 `/api2/` |
| 编码 | UTF-8 JSON，字段 `snake_case`，时间 `2026-10-30T09:12:03Z` |
| 数量未知 | `qty: null`，**永远不用 0 表示未知** |
| 盒子标识 | 一律 `boxes.uid`：新盒子是 32 位 hex，老库迁移出来的是 `legacy-<id>-<sha1[:8]>`。客户端**原样回传**（可能大小写敏感），**绝不下发自增 `id`** |
| 增量游标 | **HLC 字符串**（`000001761800000123-0000-a1b2c3d4e5f6`），不是自增整数 |
| 客户端合并 | **不做**。服务端发折叠后的当前值，客户端只覆盖行 |
| 写库 | 字段级差异 + `base.hlc` 前置校验；缺前置 412，过期 409，不静默覆盖 |
| 识图 | 全部在 PC 算；App 只上传照片、显示候选、**用户确认后**才写库 |
| 不做 | 用户体系、公网中转、实时推送（见 §10） |

---

## 1. 通用约定

### 1.1 Base URL 与端口

```
http://<host>:8760          ← 主路径
https://<host>:8761         ← 可选（启用 TLS 时）
```

- `<host>` 允许三种形式，服务端 `Host` 白名单必须同时接受：`stockloc.local`（默认域名）、本机主机名（如 `omen.local`）、枚举到的本机 IPv4。**不接受** `evil.example`、纯随机域名、IPv6 字面量。
- 端口冲突时服务端从 `8760` 顺序试到 `8769`，**实际端口由 PC 面板显示**。客户端不要硬编码后再也不改：配对页允许用户手输 `host` 与 `port`，配对成功后把 `base_url` 与 `api` 一起存进 secure storage。
- `base_url` 存在客户端时**必须含 scheme**（`http://` 或 `https://`），不带结尾斜杠。
- 不做 IPv6、不做 mDNS 强制发现（发现是可选的锦上添花，见 §7.6）。

### 1.2 版本

- 路径不带版本前缀：`/api/health`。理由：阶段 1 已固定这套路由，加 `/v1` 等于全量重写且无收益。
- 每个需要版本协商的响应带 `"api": 1`（整数）。客户端读到 `api > 自己支持的` 时提示「电脑上的程序更新了，请更新 App」，**不要尝试解析未知字段**（与《同步》§4.6 的读端保守原则一致）。
- 只增字段不算破坏性变更：客户端必须忽略不认识的字段。

### 1.3 JSON 编码

- 请求与响应都是 `application/json; charset=utf-8`，UTF-8 无 BOM。
- 字段命名 **`snake_case`**（与 Python 端一致，客户端用 `json_serializable` 的 `fieldRename: FieldRename.snake`）。
- `Content-Length` 必填；服务端不读 chunked 请求体。
- 请求体上限：普通 JSON **64 KiB**；`/api/pair` 沿用 16 KiB；`/api/ocr/jobs` 走 multipart，上限 12 MiB（§5.1）。

### 1.4 时间与 HLC

| 用途 | 格式 | 例 |
| --- | --- | --- |
| 墙上时间 | ISO8601 UTC，秒精度，`Z` 结尾，**不带毫秒、不带时区偏移** | `2026-10-30T09:12:03Z` |
| HLC（逻辑时钟） | `{13 位毫秒补零}-{4 位计数器补零}-{12 位设备 id}` | `000001761800000123-0000-a1b2c3d4e5f6` |

- **HLC 一律按字符串比较**。它的字典序等于 `(ms, counter, device)` 序（`ops.py:hlc_tick`）。客户端**禁止**把它 parse 成整数或拆开比较。
- 客户端不生成 HLC，只原样保存与回传。
- 时间只用于显示（「数据截至 10:41」）；**任何合并/冲突判断都只看 HLC**。
- 手机时钟不可信：客户端不要用本地时钟做「谁更新」的判断，也不要把本地时间写进任何写入请求。

### 1.5 数量、空串、缺省

| 值 | 含义 |
| --- | --- |
| `qty: 100` | 数量 100 |
| `qty: null` | **数量未知**（盘过但没数 / 从未数过）。这是合法值，不是"没有这个字段" |
| `qty` 字段缺席 | 只出现在「请求」里，表示"这个字段我不改" |
| `""` | 该文本字段为空（不是 null） |
| 字段缺席 vs `""` | 响应里文本字段**永远出现**，用 `""` 表示空；不用 `null` |

- `qty` 是 JSON number，可能是小数（`REAL` 列）。客户端显示时自己格式化（整数去掉 `.0`），**不要回传格式化后的字符串**。
- `pn: ""` 等价「空格位」（`store.py:set_slot` 里空 pn 走 `clear_slot`）。

### 1.6 分页与游标

统一两个参数：

| 参数 | 说明 |
| --- | --- |
| `limit` | 上限见各接口。服务端必须夹紧，**不报错** |
| `cursor` | **不透明字符串**，客户端只做「原样回传」，禁止解析、拼接、比较大小 |

两种内部实现，客户端不需要知道区别：

1. **偏移游标**：`/api/inventory/search` 用 `o<offset>`（如 `o50`）。数据在翻页期间变化可能导致重复或漏一条 —— 客户端按 `(box_uid,row,col)` upsert 即可幂等。
2. **HLC 游标**：`/api/changes`、`/api/ops` 用上一页最后一条的 `hlc`。语义是**严格大于**（`hlc > cursor`），因为 HLC 全局唯一（同设备计数器递增，跨设备带设备后缀）。

响应里统一给 `has_more`（布尔）与 `cursor`（下一页要传的值；`has_more=false` 时等于当前水位）。

### 1.7 错误体

```json
{"error": {"code": "conflict_stale",
           "message": "这个格位在你离线期间被改过",
           "detail": {"field": "qty", "base_hlc": "…-000000130",
                      "current_hlc": "…-000000145"}}}
```

- `code`：**机器可读**，`snake_case`，客户端按它分支。取值见 §1.9 与各接口。
- `message`：给人看的中文，可以直接显示，但客户端**不要**用文案做判断。
- `detail`：可选，对象。没有时**省略**该键（不是 `null`），客户端按 `detail?["x"]` 取。
- 服务端绝不把异常栈、路径、token、AI key 放进任何字段。

### 1.8 状态码语义

| 码 | 含义 | 客户端动作 |
| --- | --- | --- |
| `200` | 成功 | — |
| `202` | 已受理（识图任务） | 轮询 `GET /api/ocr/jobs/{id}` |
| `204` | 成功无内容（仅 `/api/unpair`） | — |
| `400` | 请求本身不合法（JSON 解析失败、`Content-Length` 不对、路径非法） | 不重试，报 bug |
| `401` | 没有 token / token 错 / 已被吊销 | **清 token、清发件箱、回配对页**（§2.6） |
| `403` | 来源/域名不被允许，或写请求缺 `X-StockLoc-Write`，或独立入口只读 | 不重试。`forbidden_peer` / `forbidden_host` 提示「电脑的防火墙或网络设置拦住了」；`write_header_required` 是客户端 bug |
| `404` | 盒子/格位/料号/任务不存在 | 提示 + 回列表；本地缓存里的这条要删（数据可能已被别的设备删掉） |
| `405` | 方法不允许（含所有 `OPTIONS`） | 报 bug |
| `409` | **状态冲突**：`conflict_stale`（`base` 过期）、`device_limit`（已配 8 台）、`cursor_ahead`（游标比服务端新，说明 App 连到了另一个库）、`name_taken` | 冲突类进「待处理」；`device_limit` 引导去 PC 吊销；`cursor_ahead` 强制重新全量 |
| `410` | `job_gone`：识图任务超过 24h 被清理 | 提示重新拍 |
| `412` | **前置条件缺失**：写请求没有给出该字段的 `base.hlc` | 客户端 bug 或老版本 App；重新 `GET` 格位详情再提交 |
| `413` | 请求体/照片太大 | 提示压缩或降低分辨率 |
| `415` | 媒体类型不支持（非 JPEG/PNG、非 `application/json`） | 提示换格式 |
| `422` | **语义校验失败**：行列越界、数量非法、`confirm` 缺失（仅识图）、`ai_not_configured`、`nothing_to_write` | 显示 `message`，不重试 |
| `429` | `pair_locked` / `rate_limited` / `busy` | 读 `Retry-After`（秒）后重试；`busy` 说明写队列满，**且本条可能已生效**，必须用同一 `intent_id` 重发（§6.5） |
| `500` | 未捕获异常 | 提示 + 上报日志正文（不含 token） |
| `503` | 服务已关闭（`not_running`）/ 写队列超时（`busy`） | 同 `429 busy` |

**409 与 412 的界线（最容易搞混，写死）**：

- 你**没给**前置条件（`base.hlc` 里缺这个字段）→ `412 precondition_required`。
- 你**给了**，但和服务器当前值不一致 → `409 conflict_stale`。

这条界线让客户端能区分「我发错了」和「世界变了」。

### 1.9 错误码总表

| HTTP | `code` | 触发 |
| --- | --- | --- |
| 400 | `bad_request` | JSON 解析失败、字段缺失、`Content-Length` 不对 |
| 400 | `intent_required` | 写请求缺 `intent_id` 或格式不对（8~64 位字母数字与 `._:-`） |
| 401 | `unauthorized` | 无/错/已吊销 token（带 `WWW-Authenticate: Bearer`） |
| 401 | `pair_invalid` / `pair_expired` | 配对码错 / 过期 |
| 403 | `forbidden_peer` / `forbidden_host` | 来源不是私有网段 / `Host` 不在白名单 |
| 403 | `write_header_required` | 缺 `X-StockLoc-Write: 1` |
| 403 | `read_only` | 独立入口未开 `--allow-write` |
| 404 | `not_found` | 盒子/格位/料号/任务不存在 |
| 405 | `method_not_allowed` | 含所有 `OPTIONS` |
| 409 | `conflict_stale` | `base.hlc` 与 `op_clock` 不符 |
| 409 | `device_limit` | 已配对 8 台 |
| 409 | `cursor_ahead` | `since` 比服务端水位新 |
| 409 | `name_taken` | 盒子重名（本期无创建接口，留给将来） |
| 410 | `job_gone` | 任务已清理 |
| 412 | `precondition_required` | 写请求缺该字段的 `base.hlc` |
| 413 | `too_large` | 请求体 / 照片超限 |
| 415 | `unsupported_media` | 非 JPEG/PNG、非 `application/json` |
| 422 | `validation` | 行列越界、`delta` 为 0、字段名不在白名单 |
| 422 | `confirm_required` | 识图写入缺 `confirm`（格位清空不需要，见 §6.4） |
| 422 | `nothing_to_write` | 识图写入没有任何 `write: true` |
| 422 | `ai_not_configured` | `engine=ai` 但 PC 未配 AI（`load_ai_settings`） |
| 429 | `pair_locked` / `rate_limited` / `busy` | 试错锁定 / 限速 / 写队列满 |
| 500 | `internal` | 未捕获异常 |
| 503 | `not_running` / `busy` | 服务已关 / 写队列 3s 超时 |

限速：读 30 req/s/设备，写 5 req/s/设备，识图上传 2 并发/设备。超限 `429` + `Retry-After`。

### 1.10 请求头

| 头 | 何时必须 | 说明 |
| --- | --- | --- |
| `Authorization: Bearer <token>` | 除 `/api/health`、`/api/pair` 外全部 | 见 §2 |
| `X-StockLoc-Write: 1` | 所有 `POST`/`PATCH`/`DELETE`（`/api/pair` 除外） | 见下 |
| `Content-Type: application/json` | 有 JSON 体的请求 | `/api/pair` 严格要求，否则 415 |
| `Accept-Encoding: gzip` | 建议 | `/api/snapshot` 会压缩 |
| `X-StockLoc-Client: stockloc-flutter/1.2.0 (android 34)` | 建议 | 只进日志与审计，服务端不据此分支 |

关于 `X-StockLoc-Write`：对原生 App 它**不是安全边界**（真正的边界是 Bearer token + 私有网段来源 + `Host` 白名单）。保留它是因为服务端阶段 1 已按「写方法必须带这个头」实现（`server.py:_dispatch`，缺失返回 `403 write_header_required`），去掉需要改安全策略；而且它顺手挡住了「有人在电脑浏览器里手滑 POST」和「curl 误写」。客户端一个拦截器统一加，不要漏。

服务端**永不返回任何 `Access-Control-Allow-*`**，`OPTIONS` 一律 `405`。原生客户端不需要 CORS。

---

## 2. 鉴权

### 2.1 配对码 → 长期 token

沿用阶段 1 的已实现流程（`auth.py:AuthStore`）：

1. 用户在 PC 上打开「设置 → 手机访问…」，服务启动并生成 **6 位一次性配对码**，TTL 180 秒。
2. App 首屏：输入地址（或扫码）+ 6 位码 + 设备名。
3. `POST /api/pair` → 拿到 `token`（43 字符，`secrets.token_urlsafe(32)`）——**只返回这一次**。
4. App 立刻写入 secure storage，然后进主界面。

### 2.2 `POST /api/pair`（公开）

```json
{"code": "402913", "device_name": "Pixel 8", "platform": "Android 14"}
```

- `code`：6 位 ASCII 数字。客户端先把用户输入里的非数字剔掉再校验长度。
- `device_name`：≤ 64 字符，服务端会折叠空白；空则记为「未命名设备」。
- `platform`：≤ 64 字符，建议 `"<系统> <版本>"`。

`200`：

```json
{"token": "8Xk…43字符",
 "token_id": "3f9a1c2e",
 "server": {"name": "库位管家 StockLoc", "api": 1, "app_version": "1.4.0"},
 "device": {"name": "Pixel 8"}}
```

- 一次性：成功即失效，同一个码再提交 → `401 pair_invalid`。
- 失败限速：同一来源 IP 连续错 5 次 → `429 pair_locked`（锁 5 分钟）。
- 已配 8 台 → `409 device_limit`（`auth.py:MAX_DEVICES`）。
- 非 `application/json` → `415 unsupported_media`。

**token 没有过期时间**，只有「有效 / 已吊销」两态。理由见 §2.5。

### 2.3 token 存哪（Flutter）

用 **`flutter_secure_storage`**，一个 key 存一个 JSON：

```dart
await const FlutterSecureStorage(
  aOptions: AndroidOptions(encryptedSharedPreferences: true),
).write(key: 'stockloc.session', value: jsonEncode({
  'base_url': 'http://192.168.1.5:8760',
  'token': '…',
  'token_id': '3f9a1c2e',
  'server_name': '库位管家 StockLoc',
  'api': 1,
  'device_name': 'Pixel 8',
  'paired_at': '2026-10-30T09:12:03Z',
}));
```

- **不要**用 `shared_preferences`：Android 上是明文的 XML，任何备份/root 都能读；iOS 上是 NSUserDefaults 明文 plist。
- **不要**把 token 放进 URL、日志、崩溃上报、Widget 树里的 `Text`。
- `flutter_secure_storage` 底层：Android Keystore 加密的 SharedPreferences，iOS Keychain。iOS 上 Keychain 项**可能**在卸载重装后残留 —— 这正好，用户重装不用重新配对；但要在首屏做一次 `GET /api/meta` 探活，别假设残留的 token 一定还有效。

### 2.4 多设备

- 最多 8 台，每台一个 `token_id`，权限完全相同（能读能写，没有角色）。
- 同一个 token 可以被并发使用（服务端无会话状态）。**多设备同时改同一格会冲突，这是预期行为**（§6.4）。
- PC 面板按 `token_id` 吊销。

### 2.5 刷新与吊销：没有 refresh token

明确不做 token 轮换/刷新：

- 配对成本只有 6 位数字，token 只在本机私有网段可用，轮换带来的状态机与实现成本远超收益。
- 吊销：PC 面板点「吊销」，该 token **立即** 401。
- App 自吊销：`POST /api/unpair`（带 token 与写头）→ `204`，服务端把该设备置 `revoked`。

### 2.6 客户端对 401 的处理（必须照做）

```
收到 401（任何接口）
  → 立即停止所有重试与上传
  → 删除 secure storage 里的 session
  → 清空本地 outbox / outbox_photos（这些改动已无权限提交，
     留着只会在下次配对后把旧修改灌进新会话）
  → 保留 boxes/cells/parts 缓存（只读数据无害，回配对后立刻可看）
  → 跳配对页，文案：「这台设备已与电脑断开，可能已在电脑上被吊销。请重新配对。」
```

### 2.7 备用客户端校验（可选，不实现）

如果 PC 端不在同一网段（比如手机连了蜂窝），请求会直接超时而不是 401 —— 这是网络问题不是鉴权问题，不要弹「需要重新配对」。见 §7.4 的判定顺序。

---

## 3. 只读接口（阶段 2）

权限标记：`公开` / `T`（需 token）。本阶段**没有**写接口。

### 3.1 `GET /api/health`（公开）

不需要 token。**不含任何库存数据**（不许出现 `pn`、`box`、`name`、格位、数量）。

```json
{"ok": true,
 "app": "库位管家 StockLoc",
 "app_version": "1.4.0",
 "api": 1,
 "schema": 3,
 "tls": false,
 "needs_pair": false,
 "paired": 2,
 "server_time": "2026-10-30T09:12:03Z"}
```

- `needs_pair`：当前**没有任何有效设备**时为 `true`（`auth.configured` 的反面）。用于 App 首屏判断「这台电脑还没准备好配对」。
- `tls`：本次连接是否 TLS。**按连接实际判断**（`isinstance(self.connection, ssl.SSLSocket)`），不要写死。
- 客户端用途：连接探活（2s 超时）、区分「PC 不在」与「token 失效」。

> 阶段 1 的实现叫 `/api/ping`。**保留 `/api/ping` 作为别名**指向同一 handler，新客户端只用 `/api/health`。

### 3.2 `GET /api/meta`（T）

替代旧的 `/api/me`（`/api/me` 保留，返回它的子集）。

```json
{"api": 1,
 "schema": 3,
 "app_version": "1.4.0",
 "server_time": "2026-10-30T09:12:03Z",
 "device": {"token_id": "3f9a1c2e", "name": "Pixel 8", "platform": "Android 14"},
 "server": {"name": "库位管家 StockLoc", "device_id": "a1b2c3d4e5f6", "db_uuid": "9f8e…"},
 "cursor": "000001761800000231-0000-a1b2c3d4e5f6",
 "limits": {"search_limit_max": 200, "changes_limit_max": 2000,
            "photo_bytes_max": 12582912, "job_seconds_max": 300},
 "features": {"write": true, "ocr": false, "weld": true}}
```

- `server.device_id`：PC 的 12 位设备 id（`ops.new_device_id()`）。只用于诊断与「这台电脑是哪台」的显示，**客户端不存在申请 device_id 的概念**。
- `cursor`：服务端当前水位。客户端拿它和本地 `synced_cursor` 比较，判断要不要拉增量。
- `features`：能力开关。`ocr=false` 时 App 隐藏拍照入口并说明「这台电脑没配识图」，不要等 `422` 再报错。
- 客户端用途：每次启动 + 每次回前台调一次，做鉴权探活与能力发现。

### 3.3 `GET /api/inventory/search`（T）

参数：

| 参数 | 必填 | 说明 |
| --- | --- | --- |
| `q` | 否 | 关键词。空 = 全部格位（等价桌面清空搜索框） |
| `limit` | 否 | 默认 `50`，上限 `200` |
| `cursor` | 否 | 上一页返回的 `cursor` |

`q` 的语义**必须和桌面一致**（`ui/inventory_page.py:_keyword_slots`，**照抄，不要自己理解**）：

1. 先做规范化：`Ω` / `ω` → `R`，然后 `strip()`。
2. 若匹配 `^\d{1,3}-\d{1,3}$`（如 `1-7`）→ 视为**格位号**：在**所有盒子**里取 `label == q` 的格位（`label` 由服务端用 `store.cell_label(row,col,cols,blocks)` 算，客户端不重算）。
3. 否则 → `Store.search(q)`：对 `slots.pn`、`parts.name`、`boxes.name`、`slots.note` 做 `LIKE '%q%'`（SQLite 默认：**只有 ASCII 不区分大小写**），**并且**加上「`category_text(parts.name)` 里包含 q（小写后比较）」的格位。
4. 排序：`boxes.name COLLATE NOCASE` → `row` → `col`。

响应 `200`：

```json
{"api": 1, "cursor": "o50", "has_more": true, "total_estimate": 137,
 "items": [
   {"pn": "10K",
    "name": "贴片电阻", "name_major": "电阻", "name_minor": "贴片电阻",
    "name_text": "电阻 › 贴片电阻",
    "qty": 100, "unit": "个",
    "spec": "0805", "voltage": "50V", "lcsc": "C25804", "note": "",
    "box_uid": "7d1e8c0b4a5f4e6d9a1b2c3d4e5f6a7b",
    "box_name": "贴片元件盒 · 56格",
    "row": 0, "col": 6, "label": "1-7", "cell_number": 7}
 ]}
```

字段与桌面表格列**一一对应**（`inventory_page.py:_cell_texts`）：

| JSON 字段 | 表格列 | 说明 |
| --- | --- | --- |
| `pn` | 料号 | 原样的内部料号；显示用 `bom.display_pn` 的格式化版本由**客户端**做（与桌面一致，见 §7.7） |
| `name` | 名称 | `parts.name` 原值 |
| `name_major` / `name_minor` | （名称列的大类/小类） | `categories.split_category(name)` |
| `name_text` | 名称（显示值） | `categories.category_text(name)`，即 `"大类 › 小类"`；用于离线按类别搜索 |
| `qty` | 数量 | `number` 或 `null`（未知）。**未知不要显示 0，显示 `—`** |
| `unit` | 单位 | `""` 表示未填 |
| `spec` | 封装 | `slots.spec` |
| `voltage` | 耐压 | `slots.voltage` |
| `lcsc` | 立创编号 | `parts.lcsc` |
| `box_name` | 盒子 | 盒子名 |
| `label` | 格位 | 服务端算好的编号（`"1-7"` / `"12"`） |
| `cell_number` | 序号 | `row*cols+col+1`（`Slot.number`），**与 `label` 不是一回事** |
| `note` | 备注 | `slots.note` |

- `box_uid` 不在表格里，但客户端点行要跳转，必须给。
- `total_estimate`：过滤后的总条数（服务端可以只在第一页算，后续页给同一个值，标记为 estimate）。
- 只有 `pn` 非空的格位会出现（`store.py:search` 的 `WHERE s.pn <> ''`）。空格位不参与搜索。

### 3.4 `GET /api/boxes`（T）

```json
{"api": 1, "cursor": "o0", "has_more": false,
 "boxes": [
   {"uid": "7d1e…", "name": "贴片元件盒 · 56格",
    "rows": 7, "cols": 8, "blocks": 2, "block_width": 4,
    "cell_w": 25.0, "cell_h": 22.0,
    "note": "工作台左侧", "storage_type": "编带",
    "filled": 50, "empty": 6, "cells": 56,
    "has_photo": true,
    "box_rev": "000001761800000231-0000-a1b2c3d4e5f6",
    "thumb_url": "/api/boxes/7d1e…/thumb.png"}
 ]}
```

- 排序：`name COLLATE NOCASE`（与桌面盒子下拉一致）。
- `storage_type`：盒子存储方式，取值 `散料` / `编带` / `飞达`，旧盒子默认 `散料`。
- `filled`：`pn` 非空的格位数；`empty = cells - filled`。
- `block_width`：分区宽度（`blocks>1` 时 `cols // blocks`），客户端画分区竖线用；不想用就只用 `blocks`。
- `has_photo`：`boxes.photo` 非空**且**文件存在。为 `false` 时 `photo_url` 给 `null`，客户端走「只有格子图」的降级（与桌面 `SlotGrid._physical_grid_rect` 同款）。
- `box_rev`：这个盒子的**状态版本**（= 盒子自身与它所有格位在 `op_clock` 里的最大 `hlc`）。缩略图缓存键用它，见 §3.7。
- 不做分页（盒子数量是个位数到几十）；`limit`/`cursor` 保留给将来，客户端不传即可。

### 3.5 `GET /api/boxes/{uid}`（T）

只给**元信息**，不给格位数据（那是 `/grid`）。

```json
{"api": 1,
 "box": {"uid": "7d1e…", "name": "贴片元件盒 · 56格",
         "rows": 7, "cols": 8, "blocks": 2, "block_width": 4,
         "cell_w": 25.0, "cell_h": 22.0, "note": "工作台左侧",
         "storage_type": "编带",
         "rect": [0.0, 0.0, 1.0, 1.0],
         "quad": null,
         "has_photo": true,
         "photo_url": "/api/boxes/7d1e…/photo",
         "photo_etag": "\"a93f-2f1b\"",
         "filled": 50, "empty": 6, "cells": 56,
         "box_rev": "000001761800000231-0000-a1b2c3d4e5f6"}}
```

- `rect`：照片上网格区域，**数组** `[x0,y0,x1,y1]`，归一化到 0–1（`Box.rect_values()` 已做排序与夹紧）。服务端负责解析 `boxes.rect` 里的字符串，客户端永远不见 `"0,0,1,1"` 这种逗号串。
- `quad`：四角透视网格，`[[x,y],[x,y],[x,y],[x,y]]` 或 `null`（`Box.quad_values()`）。非 `null` 时客户端必须按四边形画格（`geometry.cell_quad` 的投影），**不要**当矩形用。
- `photo_etag`：照片文件内容的强校验值（`size-mtime` 派生）。客户端用它做 `If-None-Match`。
- 盒子不存在 → `404 not_found`。

### 3.6 `GET /api/boxes/{uid}/grid`（T）

一次拿全该盒所有格位，供库位图绘制。

```json
{"api": 1,
 "box_uid": "7d1e…",
 "rows": 7, "cols": 8, "blocks": 2,
 "box_rev": "000001761800000231-0000-a1b2c3d4e5f6",
 "cells": [
   {"row": 0, "col": 0, "label": "1-1", "cell_number": 1,
    "has": true, "pn": "10K", "qty": 100, "unit": "个", "note": ""},
   {"row": 0, "col": 1, "label": "1-2", "cell_number": 2,
    "has": false, "pn": "", "qty": null, "unit": "", "note": ""}
 ]}
```

- **返回全部 `rows*cols` 格**（含空的），客户端不需要自己补空格子。56 格约 3.5 KB。
- `has`：`pn != ""`。这是给客户端省判断的冗余布尔；以 `pn` 为准，两者不一致时说明服务端有 bug。
- `label` 服务端算好（`cell_label` 的「区-序号」规则两端各写一份必然漂移，禁止客户端重算）。
- 可选参数 `?filled=1` 只返回有料的格（客户端渲染前需自己按 `rows*cols` 初始化成空）。默认不用。

### 3.7 `GET /api/boxes/{uid}/thumb.png`（T）

格子图缩略图，复用 `box_thumb.render_box_thumb`（**不用 `box_thumb.thumb_png`**，原因见下）。

```
GET /api/boxes/7d1e…/thumb.png?w=320&cells=0,1;2,3&v=000001761800000231-0000-a1b2c3d4e5f6
```

| 参数 | 说明 |
| --- | --- |
| `w` | 目标最大宽度，默认 `320`，夹紧到 `120..960`。高度按格子宽高比自动算 |
| `cells` | 要高亮的格位，`r,c` 用 `;` 分隔。可省略（不画高亮） |
| `v` | 客户端已知的 `box_rev`。**建议必传**，用于决定缓存头 |

响应：`200 image/png`。

```
ETag: "<uid>-<box_rev>-<w>-<marks_hash>"
Cache-Control: private, max-age=31536000, immutable      ← 带 v 且 v == 当前 box_rev
Cache-Control: no-cache                                   ← 没带 v，或 v 已过期
```

- `marks_hash` = 对排序去重后的 `cells` 列表做 sha1 取前 8 位（服务端算，客户端不用管）。
- `idempotency`：同一个 `box_rev` + 同一组参数 → 同一份字节。
- 盒子不存在 → `404`；参数非法 → `422 validation`（不要 400，方便客户端区分）。

#### 缩略图缓存过期：这是本接口唯一的坑，必须按下面做

现状（`box_thumb.py:thumb_png`）的缓存键是：

```python
(box_id, rows, cols, blocks, cell_w, cell_h, marks, max_width, max_height)
```

**不含数据版本**。所以「改完一格，缩略图上还是旧高亮/旧布局」是必然的；桌面只用它做悬停预览，过期几百毫秒无所谓，手机列表拿它当封面就会明显错误。

规定（服务端实现）：

1. **不要调用 `thumb_png`**。它会把结果写进模块级 `_CACHE`，这份缓存是桌面悬停预览共用的（`_CACHE` 满 256 条还会整体 `clear()`）—— 手机流量会把桌面的缓存冲掉，而且你拿到的是旧字节。
2. 直接调 `box_thumb.render_box_thumb(box, marks, max_width=w, max_height=…)` → `QImage` → `QBuffer` 编码 PNG。
3. `api_read` **自己**维护一个 LRU（上限 64 条），键 = `(box_id, box_rev, marks, w, h)`。`box_rev` 变了就是新键，旧键自然淘汰。
4. `box_rev` 的算法（一次查询）：

   ```sql
   SELECT MAX(hlc) FROM op_clock
   WHERE (tbl='boxes' AND key_json LIKE '{"uid":"<uid>"%')
      OR (tbl='slots' AND key_json LIKE '{"box":"<uid>",%')
   ```

   （`encode_key` 用 `sort_keys=True`，所以盒子键以 `{"uid":"…"}` 开头、格位键以 `{"box":"…",` 开头，前缀匹配可靠；uid 是 hex，无需转义。）
   没有记录时给 `""`（新盒子还没写过 op 不可能，但要兜住）。
5. `_send` 目前**无条件下发 `Cache-Control: no-store`**，且追加的自定义头会变成**两个** `Cache-Control`。实现时必须改成「按路由覆盖」而不是追加（见附录 A 第 3 条），否则客户端拿到互相矛盾的两个头。

客户端侧：请求 URL 里带 `v=<box_rev>`，并用「URL 全串」作为本地图片缓存键（`cached_network_image` 或自己用 `path_provider` 缓存到 `cacheDir`）。`box_rev` 一变 URL 就变，旧图自动失效，**不需要**任何过期时间逻辑。

### 3.8 `GET /api/boxes/{uid}/photo`（T）

盒子照片（已经纠正/裁过的那张，`store.photo_path`）。

- `200 image/jpeg`（或 PNG，按实际扩展名给 `Content-Type`）。
- `ETag: "<size>-<mtime_hex>"`，支持 `If-None-Match` → `304`。
- `Cache-Control: private, max-age=86400`（照片不像缩略图那样频繁变；变了 `ETag` 会变）。
- 没有照片 → `404 not_found`（客户端应在 `has_photo=false` 时**根本不请求**）。

### 3.9 `GET /api/slots/{box_uid}/{row}/{col}`（T）

格位详情：当前值 + 料号档案 + 同料号其它位置 + 待入库候选 + 写入前置条件。

```json
{"api": 1,
 "box_uid": "7d1e…", "row": 0, "col": 6, "label": "1-7", "cell_number": 7,
 "box_rev": "000001761800000231-0000-a1b2c3d4e5f6",
 "writable": true,
 "cell": {"pn": "10K", "qty": 100, "note": "", "spec": "0805", "voltage": "50V"},
 "part": {"pn": "10K", "name": "贴片电阻", "name_major": "电阻", "name_minor": "贴片电阻",
          "name_text": "电阻 › 贴片电阻", "unit": "个",
          "spec": "0805", "voltage": "50V", "note": "",
          "lcsc": "C25804", "dielectric": "", "tolerance": "1%", "link": ""},
 "same_pn": [
   {"box_uid": "9b2f…", "box_name": "电阻盒 · 28格", "row": 3, "col": 1,
    "label": "7-2", "qty": 50}
 ],
 "pending": [
   {"pn": "22uF 0805", "base_pn": "22uF", "spec": "0805", "name": "贴片电容",
    "qty": 10, "voltage": "25V", "lcsc": "C45783"}
 ],
 "base": {"hlc": {"pn": "000001761800000120-0000-a1b2c3d4e5f6",
                  "qty": "000001761800000130-0000-a1b2c3d4e5f6",
                  "note": null, "spec": null, "voltage": null,
                  "*": null}}}
```

- `cell`：`null` 表示空格位（`pn` 为空即空，`store.py:slot_state`）。
- `part`：`parts` 表那一行 + 大类/小类派生字段；`null` 表示这个料号还没建档（很常见，格位可以先有 pn）。
- `same_pn`：同料号的其它格位（`Store.locations(pn)` 去掉自己），用于「这个料在其他盒子里还有多少」。**最多 20 条**，超出时给 `"same_pn_truncated": true`。
- `pending`：待入库候选（桌面格位对话框右侧那块）。**整份下发**（通常 0–200 条），客户端本地做搜索；不要为它再开一个接口。
  - `pn` = `pending_parts.pn` 原值（**可能带封装后缀**，如 `"22uF 0805"`）；`base_pn` / `spec` = `bom.split_spec` 的结果。填入格位时用 `base_pn`。
- `base.hlc`：**逐字段**的最新 HLC，直接来自 `op_clock`。`null` = 这个字段从未被写过。
  - 客户端保存整份 `base`，写的时候从中取要改的字段。
  - `"*"` 是整行墓碑（删除）的 HLC，`null` 表示没被删过。
- `writable`：`false` 表示服务是只读模式（独立入口没开 `--allow-write`）。`false` 时客户端隐藏编辑按钮。
- 行列越界 → `422 validation`（不要 404：「越界」和「盒子不存在」要能区分）。

### 3.10 `GET /api/bom/rows`（T）

BOM 原始行（`bom` 表）。字段与桌面一致。

参数：`parent`（可选，只看某个父件）、`limit`（默认 2000，上限 5000）、`cursor`（偏移游标）。

```json
{"api": 1, "cursor": "o0", "has_more": false,
 "parents": ["PCB-CTRL-V1", "PCB-LED-V2"],
 "count": {"rows": 148, "parents": 2},
 "rows": [{"parent": "PCB-CTRL-V1", "child": "10K", "qty": 4.0}]}
```

- `child` 是内部料号（`bom.child`），**可能是 `"10K 0805"` 这种带封装的形式**；显示用 `display_pn` 由客户端做。
- `qty` 是单板用量（`REAL`）。
- **不做 BOM 分析**（缺料/齐套/采购建议）。那需要 `InventoryIndex` + `bom.analyze`，算在 PC，但手机上只用于「挑要扣哪些格」，本期由用户自己勾。见 §10。

### 3.11 `GET /api/pending`（T）

待入库列表（只读）。字段与 `ui/pending_page.py:HEADERS` 对齐。

```json
{"api": 1, "cursor": "o0", "has_more": false, "total": 37,
 "items": [
   {"pn": "22uF 0805",
    "base_pn": "22uF", "spec": "0805",
    "qty": 10,
    "name": "贴片电容", "name_major": "电容", "name_minor": "贴片电容",
    "voltage": "25V", "dielectric": "X5R", "tolerance": "10%",
    "lcsc": "C45783", "link": "", "note": ""}
 ]}
```

- `pn` 是待入库表的键（可能带封装后缀）；`base_pn`+`spec` 是 `bom.split_spec` 拆出来的。
- 其余字段来自 `parts` 表（可能全空 —— 就是这个料还没建档）。
- 排序：`bom.pending_sort_key(display_pn)`（与桌面一致：按料号自然序，不是字母序）。
- 本期**手机不改待入库**（增删改都在 PC）。见 §10。

### 3.12 `GET /api/weld/exports`（T）

焊接页导出的立创「交互式 BOM」HTML 列表。目录固定为 `<数据目录>/exports`，与桌面
`ui/online_page.py` 的 `OnlinePage.export_dir` 是同一处（WebView2 下载落地的目录），
不要另配路径。

```json
{"api": 1, "count": 1,
 "items": [
   {"name": "InteractiveBOM_PCB1_2026-10-30.html",
    "size": 19153993,
    "mtime": "2026-10-30T02:02:20Z",
    "board": "PCB1",
    "url": "/api/weld/exports/InteractiveBOM_PCB1_2026-10-30.html"}
 ],
 "exports": [ ... 与 items 内容相同 ... ]}
```

- 只列 `*.html`（后缀大小写不敏感），目录里的其它文件、同名目录都不出现。
- `name`：文件名（不含路径）。
- `size`：整份文件的字节数。
- `mtime`：文件修改时间，ISO8601 UTC、秒精度、`Z` 结尾（§1.4 的墙上时间格式）。
  例：资源管理器里显示 10:02:20（+08:00）的文件，这里下发 `02:02:20Z`。
- `board`：从文件名解析 `InteractiveBOM_<板名>_<YYYY-MM-DD>.html` 的板名；板名自己可以带下划线
  （`InteractiveBOM_PCB6_3_2026-10-28.html` → `PCB6_3`）；解析不出就是空串。
- `url`：**相对路径**。客户端必须拼上自己连的 origin（`scheme://host:port`）才能下载；
  不做绝对地址，是因为同一台电脑可能同时有 IP 与 mDNS 两个名字。
- `exports`：1.1.2 安卓客户端读的旧键（只用 `name`/`size`），与 `items` 内容相同；
  新实现以 `items` 为准。两键并存只是为了避免旧包失效。
- 排序：`mtime` 倒序；同一秒写入的按 `name` 倒序（顺序稳定）。
- `exports/` 不存在或读不了 → **200 + 空列表**（`items: []`, `count: 0`），不是错误；
  手机端据此显示「电脑上还没有导出」。

错误：无 / 错 / 已吊销 token → `401 unauthorized`（§2.6）。

### 3.13 `GET /api/weld/exports/{name}`（T）

原样返回导出文件的字节。手机拿到 §3.12 的 `url` 拼上 origin 直接 GET 即可。

- `name` 只接受 `^[A-Za-z0-9._-]+\.html$`（后缀大小写不敏感），且 `resolve()` 后必须仍在
  `exports/` 里。含 `/`、`\`、`..`、控制字符、没有 `.html` 后缀、指向目录外的符号链接
  一律 **404 not_found**，不区分「名字不合法」和「文件不存在」（别给探测留信息）。
- 成功：`200`，`Content-Type: text/html; charset=utf-8`，带 `Content-Length`、
  `Content-Disposition: attachment; filename="<name>"`、`Accept-Ranges: bytes`。
  19MB 的文件按 256KiB 分块流式发送，服务端不整份读进内存。
- `Range`（单段）：
  - `bytes=0-1023` → `206`，`Content-Range: bytes 0-1023/<size>`，`Content-Length: 1024`；
  - `bytes=100-` → 从 100 到文件末尾；`bytes=-1024` → 最后 1024 字节；
  - `end` 超过文件末尾 → 夹到最后一个字节；
  - `start >= size`、`end < start`、`bytes=-0` → `416`，`Content-Range: bytes */<size>`，无正文。
  - 多段 `bytes=0-1,5-6`、非 `bytes` 单位、语法解析不了 → 忽略该头，整份 `200`（RFC 7233 允许）。
- 手机弱网中断后用同一个 `Range` 续传即可；文件被删/改名 → 404，重新拉 §3.12 列表。

---

## 4. 增量与离线

### 3.14 板子库与焊接进度（不在局域网接口里）

板子库（`bom_boards`）和焊接进度（`weld_marks`）**不进**局域网只读/写入接口：
它们是「电脑 ↔ 电脑 / 电脑 ↔ 坚果云 ↔ 手机」的同步对象，走 `ops` 线格式
（`tbl=boards` / `tbl=weld`，见 `docs/同步方案.md` §2.1 与 `docs/远程同步方案.md` §4.4）。
手机 `GET /api/changes` / `/api/ops` 会把它们当普通 op 带出来，手机端本地库
（`boards` / `weld_marks`）按同一条规则落库。这样同一份数据不会有两个入口，
也不会出现「局域网拉了一次、云端又拉一次」的两份游标。

### 4.1 目标

App 必须能在「PC 不在」时查本地缓存。所以客户端要有一份**本地状态副本**，并且知道「我这份是哪个时刻的」。两条路：

1. 首次/损坏 → `/api/snapshot` 全量。
2. 平时 → `/api/changes?since=<cursor>` 拉增量。

**不用 `/api/ops` 做同步**（原因见 §4.6）。

### 4.2 游标

- 游标就是 **HLC 字符串**，与 `base.hlc` 里用的是同一种东西。
- 语义：`since` = 「我已经看到的最后一个 HLC」，服务端返回**严格大于**它的状态变更。
- 为什么用 HLC 而不是自增 `seq`：
  - `ops.seq` 是**每设备**独立的（`idx_ops_device_seq UNIQUE(device, seq)`）。一旦有第二台 PC 的 op 进来，两台设备的 `seq=42` 是不同的事件，按 `seq >` 取会漏、会乱。
  - HLC 带设备后缀，全局唯一且字典序 = 因果序（《同步》§5.2 的比较依据就是它）。
  - 写入前置校验用的也是 HLC。**同一个时钟既是游标又是前置条件**，避免「游标比 base 旧」这类经典 bug。
- `since` 为空串或不传 = 从最早开始（客户端别这么干，用 snapshot）。
- `since` 比服务端当前水位还新 → `409 cursor_ahead`（说明 App 连到了另一个库，或 PC 换了 `data/` 目录）。客户端处理：丢弃本地 cursor，走 snapshot。
- 服务端在 `op_clock` 上取 `MAX(hlc)` 得到当前水位。`op_clock` 每个 `(tbl,key,field)` 只保留最大 HLC（`oplog.py:_record_ops` 的 `WHERE excluded.hlc > op_clock.hlc`），所以水位天然单调。

### 4.3 `GET /api/changes?since=<hlc>&limit=`（T）

**这是客户端增量同步的唯一入口。**

```json
{"api": 1,
 "cursor": "000001761800000231-0000-a1b2c3d4e5f6",
 "has_more": false,
 "reset_required": false,
 "boxes":  [{"uid": "7d1e…", "deleted": false,
             "name": "贴片元件盒 · 56格", "rows": 7, "cols": 8, "blocks": 2,
             "block_width": 4, "cell_w": 25.0, "cell_h": 22.0,
             "note": "", "storage_type": "编带",
             "rect": [0,0,1,1], "quad": null,
             "has_photo": true, "box_rev": "…"}],
 "cells":  [{"box_uid": "7d1e…", "row": 0, "col": 0, "deleted": false,
             "cell": {"pn": "10K", "qty": 80, "note": "", "spec": "0805", "voltage": "50V"}}],
 "parts":  [{"pn": "10K", "deleted": false, "name": "贴片电阻", "name_text": "电阻 › 贴片电阻",
             "spec": "0805", "voltage": "", "unit": "个", "note": "",
             "lcsc": "C25804", "dielectric": "", "tolerance": "", "link": ""}],
 "pending":[{"pn": "22uF 0805", "deleted": false, "qty": 10, "base_pn": "22uF", "spec": "0805"}],
 "bom":    [{"parent": "PCB-CTRL-V1", "child": "10K", "deleted": false, "qty": 4.0}],
 "counts": {"boxes": 1, "cells": 1, "parts": 1, "pending": 1, "bom": 1}}
```

服务端算法（**照抄，不要发明**）：

1. `SELECT tbl, key_json, field, hlc FROM op_clock WHERE hlc > ?`（`since`）。
2. 按 `(tbl, key_json)` 去重 → 得到「受影响的键」集合（含墓碑 `field='*'`）。
3. 对这些键，**从当前数据表读最终值**下发。不发历史、不发 op、不发 delta。
4. 数据表里已不存在的键 → `deleted: true`（只给键，不给值）。
5. 盒子 `deleted: true` 时，**必须把它名下的格位也放进 `cells[]` 且 `deleted: true`**（否则客户端会留一堆孤儿格位）。格位太多超过 `limit` 时置 `has_more: true`，客户端继续翻。
6. 条数超过 `limit`（默认 500，上限 2000）→ `has_more: true`，`cursor` 给**本页最后一条 op 的 hlc**。客户端立刻再请求一次，直到 `has_more: false`。
7. 彻底没法增量时置 `reset_required: true`（当前只在一个条件下触发：`since` 解析得到的水位早于服务端最初的水位 —— 也就是库里已经没有比它更早的记录了。此时客户端**必须**走 `/api/snapshot`）。

`has_more` 与 `reset_required` 互斥：`reset_required=true` 时其它数组可以为空。

### 4.4 `GET /api/snapshot`（T）

全量状态。冷启动、缓存损坏、`reset_required`、用户手动「重新同步」时用。

- 响应 `200 application/json`，`Accept-Encoding: gzip` 时压缩（`Content-Encoding: gzip`）。**这是唯一会压缩的接口**。
- 一致性：在一个读事务里取（`BEGIN` → 读全表 → `COMMIT`），否则会拿到「盒子已建、格位还没写完」的混合快照。`ReadStore` 的单锁能挡住并发写，但仍要显式事务。

```json
{"api": 1, "schema": 3, "device": "a1b2c3d4e5f6", "db_uuid": "9f8e…",
 "app_version": "1.4.0", "server_time": "2026-10-30T09:12:03Z",
 "cursor": "000001761800000231-0000-a1b2c3d4e5f6",
 "boxes": [ … 同 /api/changes 的 boxes（deleted 恒为 false）… ],
 "cells": [ … 同 /api/changes 的 cells，**只含有料的格位**… ],
 "parts": [ … ], "pending": [ … ], "bom": [ … ],
 "counts": {"boxes": 4, "cells": 213, "parts": 180, "pending": 37, "bom": 148},
 "bytes_hint": 184320}
```

- `cells` **只给 `pn` 非空的格位**：空格位由 `boxes` 的 `rows/cols` 推出来，能省 80% 体积。
- 体积参考：4 个盒子 / 213 个有料格位 / 180 个料号 ≈ 180 KB JSON，gzip 后 ≈ 25 KB。上限保护：超过 8 MB 时服务端**仍然给全量**（本地 SQLite 数据不可能是这个量级），但会记日志。
- 客户端收到后：**清空** `boxes/cells/parts/pending/bom` 五张表 → 全量插入 → `synced_cursor = cursor`。**不要**保留旧的发件箱以外的任何行（残留会造成「幽灵格位」）。
- 不做分页：分页和快照语义冲突（跨页之间数据会变），宁可一次传完。

### 4.5 `GET /api/ops?since=<hlc>&limit=`（T）—— 仅诊断

原始 op 日志，按《同步》§4.2 的线格式逐行给，字段一个不多一个不少：

```json
{"api": 1, "cursor": "000001761800000231-0000-a1b2c3d4e5f6", "has_more": false,
 "ops": [
   {"v": 1, "op_id": "a1b2c3d4e5f6-00000042", "dev": "a1b2c3d4e5f6", "seq": 42,
    "hlc": "000001761800000123-0000-a1b2c3d4e5f6", "ts": "2026-10-30T09:12:03Z",
    "batch": "9f2c…", "action": "编辑格位", "tbl": "slots",
    "key": {"box": "7d1e…", "row": 0, "col": 3},
    "field": "qty", "kind": "set", "old": 100, "new": 80}
 ]}
```

- `since` 是 HLC，严格大于；排序 `hlc` 升序。
- `limit` 默认 200，上限 1000。
- `old` / `new` 是**裸 JSON 值**（不是字符串化的 JSON）；`MISSING` 编码成 `""`（与 `ops.encode_value` 一致，客户端不要把它当空字符串字段值）。
- **客户端不用它做同步，也永远不 `POST` op**（§4.6）。它的用途：App 的「诊断」页面、把某次改动截图发给别人看、以及服务端自己的排查。

### 4.6 为什么 App 不生成 op、不合并

（沿用 `docs/手机端方案.md` §3.6 的结论，理由在这里重申，因为 Flutter 端很可能有人想「顺手实现一下合并」）

1. `op_id` / `seq` 必须全局唯一，`idx_ops_device_seq` 是唯一索引；App 自造 `seq` 要么撞号要么留洞。
2. `hlc` 必须「本设备单调」；让手机持 PC 的 `device_id` 就等于两台机器共用一个 id，《同步》§5.7 明确要拒绝。
3. 合并规则只能有一份实现。App 若能产 op，就必然要复刻《同步》§5.3.1 的 `qty` 折叠，两份实现早晚不一致。

所以：**op 的身份由 PC 在写入时刻盖章**，App 提交的是「字段差异意图」，PC 把它翻译成 op。代价是「离线修改的 HLC 是回网时刻而不是编辑时刻」—— 这正是必须做 `base` 校验、冲突要 409 而不能静默覆盖的原因。

### 4.7 客户端本地库（SQLite）

表结构建议见 §7.5。合并规则**照抄《同步》§5，但客户端只执行其中一行**：

> **客户端不做字段级合并。`/api/changes` 返回什么就覆盖什么。**

`/api/changes` 已经由 PC 折叠过（`qty` 的 delta 叠加、字段 LWW、墓碑）—— 见《同步》§5.3.1，融合在 `Store` 的当前值里。客户端看到的是「状态」，不是「历史」。客户端唯一要实现的「合并」是：

```
收到 cells[i]：
  deleted == true  → DELETE FROM cells WHERE box_uid=? AND row=? AND col=?
  deleted == false → INSERT OR REPLACE INTO cells(...) VALUES (...)
```

没有第二种情况。**不许**在客户端做 `qty = local + delta`、不许比较 HLC、不许保留「pending 的本地修改」再去 patch 服务端值（发件箱里的未提交修改单独存，见 §7.5）。

### 4.8 同步时序（客户端必须按这个顺序）

```
1. GET /api/meta                      ← 鉴权探活 + 拿服务端 cursor / features
2. 若本地无 synced_cursor（首次/被清）→ GET /api/snapshot → 全量落库
3. 推送发件箱（严格 FIFO，按 created_at，逐条串行）：
     PATCH /api/slots/...  或  POST /api/weld/deduct
       → 200/202：用响应里的 cell 覆盖本地行，标记 done，更新 synced_cursor
       → 409：标记 conflict，**不阻断后续条**，进「待处理」
       → 412：标记 rejected（客户端 bug），保留原文与错误
       → 429/503：**停止推送**，退避后整体重试（同 intent_id）
4. GET /api/changes?since=<synced_cursor>   （循环到 has_more=false）
5. 上传 outbox_photos（串行，最多 2 并发）→ POST /api/ocr/jobs
6. 若有 conflict：顶部黄条「N 条修改冲突」，点进去逐条「用我的覆盖 / 放弃」
```

**顺序不能反**：先拉后推会让「我刚改的值」被旧状态覆盖，UI 会闪一下再变回去。先推后拉，推的响应本身就是最新的。

### 4.9 离线能做什么

| 能做 | 不能做（隐藏入口 + 一句原因） |
| --- | --- |
| 搜索、看盒子列表、看库位图、看格位详情、看料号档案 | AI 识图 / 本地 OCR（算力在 PC） |
| 改单格的数量/备注/料号/规格/耐压（进发件箱） | 建盒 / 删盒 / 改盒子行列（会级联删格位） |
| 清空格位、待入库增删改、入库结果提交（进发件箱） | BOM 导入/清空、打印 |
| 对已缓存格位做焊接扣减（进发件箱） | 拍照后立刻识别（必须等回网 + 用户确认） |
| 拍照存本地（进 `outbox_photos`，回网自动上传） | 撤销变动记录（`/api/stock-log/undo` 要在线，且要让用户看到服务端当前值） |
| 看待入库列表 | — |

---

## 5. 拍照识图（阶段 4）

> 现状（1.1.15+26 起）：Flutter App 改成**手机自己直连视觉模型**（设置 → AI 识图，OpenAI 兼容
> `/chat/completions`），识图结果只写本地库、走发件箱同步，因此下面这组 PC 端 OCR 接口
> **App 不再调用**；保留契约给以后「手机只上传、电脑识图」的模式或网页端用。

全部计算在 PC：`rectify.rectify_photo` → `ocr.recognize_cells`（本地）或 `ai_client.analyze_photo`（AI）→ `geometry.crop_cells`。App 只做三件事：压缩、上传、显示并确认。

### 5.1 `POST /api/ocr/jobs`（T+W，`multipart/form-data`）

一次请求把照片和参数一起发完（**不做** 申请上传位 + 单独 PUT 的两段式；原生客户端的 multipart 已经能带进度与重试，两段式只是给浏览器 `fetch` 没有上传进度用的补偿）。

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `photo` | file | 是 | `image/jpeg` 或 `image/png`。**必须**是 JPEG/PNG；HEIC/GIF → `415` |
| `box_uid` | text | 是 | 目标盒子 |
| `engine` | text | 是 | `local`（系统 OCR）或 `ai` |
| `thinking` | text | 否 | `off`(默认) / `low` / `high`，仅 `engine=ai` 有效 |
| `rectify` | text | 否 | `true`(默认) / `false`。`true` 时先做四角纠正，失败则用原图（不报错） |
| `client_job_id` | text | 否 | 客户端生成的 uuid4，**幂等键**：同 id 重复提交返回同一个 `job_id` |

限制（服务端硬校验）：

- 请求体 ≤ **12 MiB**（`413 too_large`）。
- 图片长边 ≤ **4096 px**、≥ **200 px**（否则 `422 validation`）。
- PIL 必须能打开（`415 unsupported_media` 或 `422 validation`）。
- 解码时按 EXIF 方向转正（`ImageOps.exif_transpose`），然后**丢掉 EXIF**。

`202`：

```json
{"api": 1, "job_id": "j_7f3a…", "status": "queued",
 "created_at": "2026-10-30T09:12:03Z",
 "queue_position": 1}
```

- 服务端并发 1、队列 4（`JobRunner`）。队列满 → `429 busy`（带 `Retry-After: 5`）。
- `engine=ai` 但 PC 没配 AI → `422 ai_not_configured`，**不创建任务**、不发任何外部请求。

### 5.2 `GET /api/ocr/jobs/{id}`（T）

轮询。默认间隔 500 ms，逐次退避到 2 s，总超时 300 s。

```json
{"api": 1,
 "job_id": "j_7f3a…",
 "status": "review",              // queued|rectifying|recognizing|review|cancelled|failed
 "stage": "ai",                   // rectify|ocr|ai|done
 "progress": {"done": 56, "total": 56},
 "box_uid": "7d1e…",
 "engine": "ai", "thinking": "off",
 "geometry": {"rectified": true, "confidence": 0.71, "rotated": false,
              "quad": [[0.02,0.03],[0.97,0.02],[0.98,0.96],[0.01,0.95]]},
 "created_at": "2026-10-30T09:12:03Z",
 "updated_at": "2026-10-30T09:12:41Z",
 "error": null,
 "cells": [
   {"row": 0, "col": 0, "label": "1-1",
    "pn": "10K", "name": "贴片电阻", "spec": "0805", "voltage": "", "note": "",
    "raw": "10K 0805", "confidence": 0.82,
    "existing": {"pn": "10K", "qty": 100},
    "crop_url": "/api/ocr/jobs/j_7f3a…/crops/0/0.jpg"}
 ]}
```

- `status=review` 表示**算完了、等用户确认**，此时库**没有被改动**。
- `cells` 恒为全量（≤ 40×40 = 1600 格，正常 56 格 ≈ 8 KB）。不做增量 chunks：一次性给完比「按 seq 增量取文本流」简单得多，且 800 ms 一次 8 KB 在局域网可接受。
- `existing`：该格当前库里的值（`null` 表示空格），用于 UI 提示「将覆盖」。
- `error`：`null` 或 `{"code": "...", "message": "..."}`，`code` ∈ `ai_error` / `ai_not_configured` / `ocr_unavailable` / `image_unreadable` / `internal`。
- 任务不存在 → `404 not_found`；超过 24h 被清理 → `410 job_gone`。
- 客户端**必须**在 `status=review` 时才显示「写入」按钮。

### 5.3 `GET /api/ocr/jobs/{id}/crops/{row}/{col}.jpg`（T）

单格实图（`geometry.crop_cells` 的产物，长边约 420 px）。

- `200 image/jpeg`，`ETag: "<job_id>-<row>-<col>"`，`Cache-Control: private, max-age=86400, immutable`（job 产物不会变）。
- 越界或未生成 → `404`。job 过期 → `410 job_gone`。

### 5.4 `POST /api/ocr/jobs/{id}/cancel`（T+W）

`200 {"status": "cancelled"}`。幂等（已 `review`/`failed`/`cancelled` 时也返回 200，`status` 给当前值）。

- 内部用 `threading.Event`；AI 流式循环逐 chunk 检查。已发出的 HTTP 请求无法真正中断，但**结果丢弃、不写库**、临时目录删掉。
- UI 必须提示「本次 AI 费用已产生」。

### 5.5 `POST /api/ocr/jobs/{id}/confirm`（T+W+C）—— 唯一写库路径

**这是识图链路里唯一能改库存的接口。** 没有「任务完成自动写入」这条分支，代码里也不许有。

```json
{"confirm": true,
 "keep_qty": true,
 "intent_id": "c1d2…",
 "cells": [
   {"row": 0, "col": 0, "write": true,
    "pn": "10K", "name": "贴片电阻", "spec": "0805", "voltage": "", "note": ""},
   {"row": 0, "col": 1, "write": false}
 ]}
```

- `confirm: true` 必须显式给；缺 → `422 confirm_required`。
- 至少一格 `write: true`；否则 `422 nothing_to_write`。
- `keep_qty`（默认 `true`）：数量沿用库里已有值（照片读不出数量，与桌面语义一致）。`false` 表示把数量也写成 `null`（未知）—— **不推荐**，UI 不要提供这个开关。
- `cells` 里 `write: false` 的格**完全不碰**（用户明确跳过了）。
- 只允许改 `pn`/`name`/`spec`/`voltage`/`note`；`name` 走 `categories.canonical_minor` 归一（与 `ocr.parse_label` 一致），客户端不做类型推断，只能从服务端给的下发候选里选。
- 写库动作与桌面 `map_page._apply_ocr` 同构：`upsert_part`（`name` 非空时）+ `Store.set_slot(...)`，`action = "识图写入"`。

`200`：

```json
{"api": 1, "applied": 12, "skipped": 44,
 "cursor": "000001761800000240-0000-a1b2c3d4e5f6",
 "results": [
   {"row": 0, "col": 0, "status": "written", "op_ids": ["a1b2c3d4e5f6-000000421"],
    "cell": {"pn": "10K", "qty": 100, "note": "", "spec": "0805", "voltage": ""}}
 ]}
```

- 已 `confirm` 过的任务再提交：`intent_id` 相同 → 返回首次结果（`"replayed": true`）；不同 `intent_id` → `409 conflict_stale`（任务已被写过），`detail` 给 `{"already_applied": 12}`。
- `status=review` 之前调用 → `422 validation`（`detail.reason = "job_not_ready"`）。

### 5.6 绝不静默写库（在 API 层的固化）

1. 除 `confirm` 外**没有任何**路径能写格位。
2. 服务端不接受「完成后自动 apply」的任何参数（代码里没有这个分支，评审一眼能看出）。
3. 测试固定一条断言：**创建并跑完 job、不调 `confirm` 时，`ops` 行数不变**。
4. `action` 用「识图写入」，进「变动记录」时能与人工编辑区分。
5. `GET /api/ocr/jobs/{id}` 是**只读**的，POST 它（而不是 `confirm`）要 405。

---

## 6. 写入（阶段 3）

权限标记 `T+W` = 有效 token + `X-StockLoc-Write: 1`。**所有**写请求都是
`Content-Type: application/json`、带幂等键 `intent_id`；改/删格位还要带
`base.hlc` 字段级前置校验。

### 6.1 单写入口与执行顺序

`Store` 是全库唯一写入口。所有写接口都走 `MobileApp.submit_write`
（`app.py`）投递到 Qt 主线程的写队列（`QTimer(50ms)` 串行取出，见
`stockloc/mobile/api_write.py`）。HTTP 线程只做「读请求体 + 校验格式」，
**不碰 Store**；同一 `intent_id` 的幂等判定与写库发生在同一个串行步骤里，
所以并发重试不会写两次。

含义（客户端必须知道）：

- 写入是**串行**的，约 20 次/秒上限。离线回放 50 条 ≈ 2.5 s，**不要并行发**。
- 单条写请求最多等 3 s；超时 → `503 busy`，**本条可能已经生效**。所以重试必须用
  **同一个 `intent_id`**，见 §6.8。
- 广播的是「允许写」这个事实（`/api/meta` 的 `features.write`、
  `/api/slots` 的 `writable` 都是 `true`）。

一次 `PATCH` 的固定顺序：

1. 鉴权（401）→ `X-StockLoc-Write: 1`（403）→ `Content-Type`（415）→ 请求体大小（413）→ JSON（400）。
2. 校验 `set` 白名单/类型、`intent_id`（400）、`action`（≤40 字）。
3. 投递写队列；命中 `intent_id` → 直接回放首次响应（§6.8），不写库。
4. 解析 `box_uid` → 盒子不存在 404；行列越界 422。
5. `base.hlc` 逐字段比对 `op_clock`：缺字段 412，对不上 409。
6. 读当前整行原始值 → `merged = 当前值 + set`（`pn=""` 走删除）。
7. 先写料号档案字段（`name/name_minor/unit/lcsc/link`），再 `Store.set_slot`
   （`pn` 为空时它内部走 `clear_slot`，op 是 `kind='del'`），最后
   `Store.log_stock` 记账。`_record_slot_changes` 逐字段 diff，**只有真正变了的
   字段产生 op**。
8. 记录 `intent_id → 响应体`，返回。

### 6.2 通用约定

| 字段 | 说明 |
| --- | --- |
| `intent_id` | 必填。8~64 位 `[A-Za-z0-9._:-]`，客户端为**每次用户动作**生成一个 uuid4，重试复用同一个。缺失 → `400 intent_required` |
| `base.hlc` | `PATCH` / `DELETE` 必带。`{字段名: 客户端上次读到的 HLC}`，没记录过给 `null`。**要写的每个字段都必须出现这个键**（值可以是 `null`）。缺 → `412`，对不上 → `409` |
| `action` | 可选，≤40 字，进 `ops.action` 与 `stock_log.action`；不填时按接口给默认值（「手机编辑格位」等） |
| 响应 | 一律 `200` + `applied: true` + `replayed: false/true` + `intent_id` + `cursor`（当前 HLC 水位）；回放时 `cursor` 取最新值，其余字段是首次结果 |

`base.hlc` 的键从 `GET /api/slots/{box_uid}/{row}/{col}` 的 `base.hlc` 原样带回
即可（它给了 5 个格位字段 + 整行墓碑 `*`）。

### 6.3 `PATCH /api/slots/{box_uid}/{row}/{col}`（T+W）

单格**字段级**保存。只提交你真正改了的字段。

```json
{"set": {"qty": 80},
 "base": {"hlc": {"qty": "000001761800000130-0000-a1b2c3d4e5f6"}},
 "intent_id": "9f2c4a1e8b7d4c0fa1b2c3d4e5f60718",
 "action": "手机改数量"}
```

`set` 白名单（其它键 → `422 validation`；空对象也 → `422`）：

| 字段 | 写到哪 | 说明 |
| --- | --- | --- |
| `pn` | `slots.pn` | **`""` 等价删格**（与 `Store.set_slot` 语义一致）；此时 `set` 里的档案字段会被 `422` 拒绝 |
| `qty` | `slots.qty` | 数字或 `null`（`null` = 数量未知）；`|qty| ≤ 1e9` |
| `note` / `spec` / `voltage` | 同名列 | **格位级**，不写料号档案 |
| `name` / `name_minor` | `parts.name` | 两者是同一个字段；同时给且不一致 → `422` |
| `name_major` | 只校验 | 大类由小类（`name`）推出，不落库；给了且与推出的值不一致 → `422`（`detail.derived` 给正确值） |
| `unit` / `lcsc` / `link` | 同名料号档案列 | **按 pn 生效**：同一个料号的所有格位都会看到新档案，与桌面「编辑料号档案」一致 |

`200`：

```json
{"api": 1, "applied": true, "replayed": false, "intent_id": "9f2c…",
 "now": "2026-10-31T09:00:28Z",
 "box_uid": "7d1e…", "row": 0, "col": 6, "label": "0-6",
 "cell": {"pn": "10K", "qty": 80, "note": "", "spec": "0805", "voltage": "50V"},
 "part": {"pn": "10K", "name": "贴片电阻", "name_major": "电阻", "name_minor": "贴片电阻",
          "spec": "0805", "voltage": "50V", "unit": "个", "lcsc": "C25804"},
 "batch": "19c5e82ae5fc4f99bf40b02a49b4da2d",
 "box_rev": "000001761800000232-0000-a1b2c3d4e5f6",
 "base": {"hlc": {"pn": null, "qty": "000001761800000145-0000-…", "note": null,
                  "spec": null, "voltage": null,
                  "*": "000001761800000232-0000-…"}},
 "cursor": "000001761800000232-0000-a1b2c3d4e5f6"}
```

- `cell`：写完后的格位（清空后为 `null`）；`part` 是这个 pn 的档案（没有档案为 `null`）。
- `batch`：这次写入在 `stock_log` 里的批次号，**只改备注/规格这类不动料号和数量的字段时是 `""`**
  （与桌面一致：这类修改进 ops，但不进「变动记录」）。撤销时用它，见 §6.7。
- `base.hlc`：写完后的逐字段 HLC，客户端下次直接用它当前置条件。
- `label` 与 `GET /api/boxes/{uid}/grid` 的 `label` 同一套算法。

`409`（`base.hlc` 与 `op_clock` 不符）：

```json
{"error": {"code": "conflict_stale",
           "message": "这个格位在你离线期间被改过",
           "detail": {"field": "qty",
                      "base_hlc": "000001761800000130-0000-a1b2c3d4e5f6",
                      "current_hlc": "000001761800000145-0000-a1b2c3d4e5f6",
                      "current": {"pn": "10K", "qty": 60, "note": "盘过",
                                  "spec": "0805", "voltage": "50V"}}}}
```

- `detail.field` 指出是哪个字段先撞上的；`detail.current` 是整个格位的当前值，直接拿去显示。
- 本阶段**没有** `force: true`（本期不做「用我的覆盖」的历史留痕）：冲突时重新
  `GET` 格位、让用户确认后再用**新的** `intent_id` 提交。
- 本阶段也**没有** `confirm` 字段：清空走 `DELETE`（§6.4）或 `set.pn=""`，都不需要二次确认。

#### 为什么必须字段级提交（不能整格快照）

假设手机离线时读到 `{pn:"10K", qty:100, note:""}`，12 分钟后 PC 上有人把 `note`
改成「盘过，只剩一盘」。手机回来只改了数量，如果按「整格快照」提交
`{pn:"10K", qty:80, note:""}`：

- 服务端 `_record_slot_changes` 会逐字段 diff 出 `note: "盘过" → ""`，
- 这是一条**合法的 op**，于是 PC 的修改被静默吞掉，而且历史记录里看起来像
  「有人手动清了备注」。

字段级提交下，`set` 里没有 `note`，服务端用**事务内读到的当前值**补全，
`note` 不产生 op，PC 的修改保留。这是 `docs/手机端方案.md` §0.1 第 3 条，
也是本节存在的理由。同理，`base.hlc` 只校验你**要写**的字段：别人改了 `note`
不会让「只改数量」的请求变成 `409`。

### 6.4 `DELETE /api/slots/{box_uid}/{row}/{col}`（T+W）

清空格位，语义与桌面「Delete」完全相同（内部 `Store.clear_slot`）。
**要请求体**：

```json
{"base": {"hlc": {"pn": null, "*": "000001761800000232-0000-…"}},
 "intent_id": "b7c3…",
 "action": "手机清空格位"}
```

- 前置字段是 `pn` 与整行墓碑 `*`，两个键都必须出现在 `base.hlc` 里（从 `GET`
  的 `base.hlc` 原样带回即可）：`pn` 挡住「料号已经换了」，`*` 挡住「这格被删过又重建」。
- 空格位再删一次是幂等的成功（`cell: null`），不会报错。
- 返回体与 `PATCH` 相同，`cell` 为 `null`。

### 6.5 待入库（T+W）

#### `POST /api/pending` — 批量新增

```json
{"items": [{"pn": "22uF", "qty": 10, "spec": "0805", "voltage": "25V",
            "name_major": "电容", "name_minor": "贴片电容", "lcsc": "C45783",
            "link": "", "note": ""}],
 "intent_id": "0d1e…"}
```

- `items` 1~200 条；`pn` 必填，其余可选。
- 待入库的键是 `display pn`：`pn` + `spec`（封装，`0201/0402/0603/0805/1206/1210/2512`）
  按桌面入库页的规则拼成 `22uF-0805`（`qty` 为 `null` 时是「数量未知」）。
- 料号档案挂在**拆掉封装后的料号**上（`22uF`），与 `ui/stock_in_page.py` 一致；
  `name`/`name_minor` 给了就写 `parts.name`，`name_major` 只是展示字段，服务端按
  `name` 重新推，不落库。
- 同一条重复提交（不同 `intent_id`）等价于覆盖数量，不会产生两行。

`200`：`{"api":1,"applied":true,"count":1,"items":[{"pn":"22uF-0805","base_pn":"22uF","spec":"0805","qty":10}], …}`

#### `PATCH /api/pending/{pn}` — 改数量 / 改档案字段

路径里的 `{pn}` 是**URL 编码后的 display pn**（`22uF-0805` ⇒ `/api/pending/22uF-0805`）。

```json
{"set": {"qty": 42, "lcsc": "C45783"}, "intent_id": "0d2f…"}
```

- `set` 白名单：`qty` + 档案字段（`name`、`name_minor`、`unit`、`lcsc`、`link`；`name_major` 同上只校验）。
- `qty` 为 `null` 表示「数量未知」；待入库里没有这一项 → `404 not_found`。
- 不能在这里改 `pn`（`422`）：换料号请删了再加。
- `200`：`{"api":1,"applied":true,"item":{…与 GET /api/pending 的单行同形…}}`

#### `DELETE /api/pending/{pn}` — 移出待入库

请求体只需要 `{"intent_id": "…"}`。不存在 → `404`。

### 6.6 `POST /api/stock-in/commit` — 入库结果一次写入（T+W）

把 AI/手工解析出来的行一次写库。**先把所有格位行校验完再动数据**，不会写半截。

```json
{"rows": [
   {"pn": "22uF", "qty": 10, "spec": "0805", "name": "贴片电容",
    "voltage": "25V", "lcsc": "C45783", "link": "", "note": "",
    "action": "pending"},
   {"pn": "1K", "qty": 30, "spec": "0603",
    "action": "slot", "box_uid": "7d1e…", "row": 1, "col": 2}
 ],
 "intent_id": "5a6b…"}
```

- `rows` 1~500 条；每行 `pn` 必填，`action` 默认 `"pending"`。
- `action:"pending"`：同 `POST /api/pending` 的单条语义（写进待入库 + 补料号档案）。
- `action:"slot"`：直接写格位，**字段级**——`rows[i]` 里没出现的键不覆盖库里现值
  （只给 `pn`+`qty` 不会清掉已有的 `spec`/`voltage`/`note`）。计量单位不写字典；
  `pn` 必须非空。这一支**不做** `base.hlc` 前置校验（行是刚解析出来的），
  写入动作名固定为「手机入库」。
- 写格位那一支要先给 `box_uid/row/col`；盒子不存在 404、越界 422（整批不写）。

`200`：

```json
{"api":1,"applied":true,"now":"2026-10-31T09:00:28Z",
 "counts": {"pending": 1, "slot": 1},
 "results": [
   {"index":0,"action":"pending","pn":"22uF-0805","base_pn":"22uF","spec":"0805","qty":10},
   {"index":1,"action":"slot","pn":"1K","box_uid":"7d1e…","row":1,"col":2,
    "cell":{"pn":"1K","qty":30,"note":"","spec":"0603","voltage":""},
    "batch":"25f2b939…"}
 ],
 "intent_id":"5a6b…","replayed":false,"cursor":"…"}
```

### 6.7 变动记录与撤销（T / T+W）

#### `GET /api/stock-log?limit&cursor`（T）

新的在前，游标是偏移量（`o0`、`o100`…，客户端原样回传）。

| 参数 | 默认 | 上限 |
| --- | --- | --- |
| `limit` | 100 | 500 |

```json
{"api":1,"cursor":"o1","has_more":false,
 "items":[{"id":146,"ts":"2026-10-31 17:00:28","action":"手机编辑格位",
           "batch":"19c5…","box_uid":"7d1e…","box":"温度计","row":0,"col":0,
           "label":"1","pn":"ZMM6V8","name":"稳压二极管",
           "old_qty":99,"new_qty":106,"old_pn":"ZMM6V8",
           "undone":false,"can_undo":true,
           "device":"84b842a0d825","op_id":"84b842a0d825-00000403"}]}
```

- `can_undo`：这条还能撤（本批没撤过、库里有格位快照）。`batch` 为 `""` 的是老日志，撤不了。
- `box_uid` 为 `""` 表示盒子已删；`device` 是老日志的 `""`。

#### `POST /api/stock-log/undo`（T+W）

```json
{"batch_ids": ["19c5e82ae5fc4f99bf40b02a49b4da2d"], "intent_id": "c9d0…"}
```

- `op_ids` 与 `batch_ids` **必须且只能给一个**（各 1~200 条）；`op_ids` 会先在
  `stock_log.op_id` 里换成批次。
- 复用 `Store.undo_stock_batches`：只有格位还是「变动后的样子」才回滚
  （料号、数量都没再动过），撤不动的那几条进 `skipped`；撤销本身也会写一条
  新的变动记录（「撤销「手机编辑格位」」）。
- `200`：`{"api":1,"applied":true,"restored":1,"skipped":0,"batches":["19c5…"], …}`
- 没有可撤的批次 → `404 not_found`。

### 6.8 幂等（`intent_id`）

- 客户端为**每一次用户动作**生成一个 uuid4，重试时**复用同一个**；不要每次请求新建。
- 服务端把「`intent_id` → 首次响应体」追加到 `data/mobile/intents.jsonl`
  （`<数据目录>/mobile/intents.jsonl`），保留 **7 天 / 最多 5000 条**，启动时压实一次。
  **不进 `stock.db`**（不改 `store.py`），进程重启后依然有效。
- 命中时返回首次响应 + `"replayed": true` + **当前** `cursor`（水位可以刷新，
  `cell`/`batch`/`restored` 这些必须是首次的值）。
- 同一 `intent_id` 重发时**请求体内容不会被重新执行**：即使客户端把 `set` 改掉了，
  也只会拿回首次结果（这条保证「超时后重试不会重复扣减」）。
- 什么情况下必须复用同一个 `intent_id`：
  - 请求超时（客户端 10 s 没响应）、`503 busy`；
  - 应用被切后台、系统杀进程后重新发起；
  - 用户手动点「重试」。
- 什么情况下必须用新的：用户改了另一格、或重新确认了一次冲突。

### 6.9 写入接口一览

| 方法 | 路径 | 权限 | 说明 |
| --- | --- | --- | --- |
| PATCH | `/api/slots/{box_uid}/{row}/{col}` | T+W | 单格字段级保存（`set.pn=""` 即清空） |
| DELETE | `/api/slots/{box_uid}/{row}/{col}` | T+W | 清空格位 |
| POST | `/api/pending` | T+W | 批量新增待入库（≤200 条） |
| PATCH | `/api/pending/{pn}` | T+W | 改待入库数量/档案字段 |
| DELETE | `/api/pending/{pn}` | T+W | 移出待入库 |
| POST | `/api/stock-in/commit` | T+W | 入库结果一次写入（≤500 行，pending / slot） |
| POST | `/api/stock-log/undo` | T+W | 按批次或按 op 撤销 |

`POST /api/intents`（通用批量回放）仍然**不做**，见 §10.4；焊接扣减
（`POST /api/weld/deduct`）与识图确认（`/api/ocr/jobs/{id}/confirm`）属于焊接/识图
模块，本期不在这批接口里。

---

## 7. 给 Flutter 端的实现建议

状态管理选型不强制（Provider / Riverpod / Bloc 都行）。下面这些是会影响对接的，请照做。

### 7.1 HTTP 客户端

用 `dio`（拦截器、超时、上传进度都比 `http` 顺手）：

```dart
BaseOptions(
  connectTimeout: const Duration(seconds: 3),
  receiveTimeout: const Duration(seconds: 10),
  sendTimeout:    const Duration(seconds: 30),   // 上传照片要放宽
  headers: {'Accept-Encoding': 'gzip'},
  validateStatus: (s) => s != null && s < 500,   // 4xx 自己处理，别抛异常
)
```

- 拦截器统一加 `Authorization` 和 `X-StockLoc-Write`（写方法）。**不要**在 401 时自动重试；直接走 §2.6。
- 重试策略：
  - `GET`：可重试 2 次（300 ms / 900 ms），仅对连接错误与 5xx。
  - 写：只允许「同 `intent_id`」重试，且 `429`/`503` 时读 `Retry-After`。
  - `401`/`403`/`404`/`409`/`412`/`422`：**永不自动重试**。
- 超时的含义要说清楚：`receiveTimeout` 到期**不代表服务端没执行**（PC 侧写队列可能还在跑）。所以写请求超时后必须走幂等重试。

### 7.2 图片压缩

目标：**上传前 < 1.5 MB，长边 ≤ 2048 px**。

```dart
final out = await FlutterImageCompress.compressWithFile(
  file.path,
  minWidth: 2048, minHeight: 2048,     // 只缩不放
  quality: 85,
  format: CompressFormat.jpeg,
);
```

- 用 `flutter_image_compress`（原生实现，Android/iOS 都有），**不要**用纯 Dart 的 `image` 包做主路径（慢 10 倍、内存高）。
- 压完检查 `bytes.length`：> 1.5 MB 就把 `quality` 降到 70 再压一次；仍 > 3 MB 提示「照片太大，请靠近一点重拍」。
- 压缩顺带**去掉 EXIF/GPS**（原生库默认不保留），但不要依赖它 —— 服务端会再 `exif_transpose` 然后丢 EXIF。
- 服务端上限 12 MiB 是兜底，不是目标值。

### 7.3 断网检测

**不要**依赖 `connectivity_plus` 判断「能不能用」：连着 Wi-Fi ≠ 能到 PC（换了网段、PC 睡眠、防火墙、AP 隔离都会让 Wi-Fi 正常但 PC 不通）。

正确做法：

```
每 1s → 2s → 4s → 8s → 15s → 30s（封顶）轮询 GET /api/health，超时 2s
  200            → online，恢复正常同步
  超时/连接错误  → offline（保持缓存可用）
  401            → 不是离线，是鉴权失效 → §2.6
```

- 切前台（`AppLifecycleState.resumed`）立刻探一次，不等定时器。
- 服务端侧有 `Retry-After` 时优先用它。

### 7.4 「PC 不在同一网络」的降级文案

三态，放在列表页顶部常驻条：

| 状态 | 文案 | 行为 |
| --- | --- | --- |
| 在线 | 不显示（或 3 s 后淡出「已同步 · 10:41」） | 正常 |
| 弱网/超时 | 「正在连接电脑…」 | 继续用缓存，不禁用按钮 |
| 离线 | 「离线 · 数据截至 10:41 · 3 条待同步」 | 可查、可改（进发件箱）；识图入口置灰 |

点开来看详情（一个可折叠的小面板，别做成弹窗）：

```
连不上电脑。请依次确认：
· 手机和电脑连的是同一个 Wi-Fi（不是访客网络）
· 电脑上「设置 → 手机访问…」的开关还开着
· 电脑没有合盖/睡眠
· 换过 Wi-Fi 的话，重新输入电脑显示的地址
上一次成功同步：10:41
```

三条禁忌：

- **不要**提示「请检查网络连接」或「请连接互联网」——用户会去开流量，越开越连不上。
- **不要**在离线时把编辑按钮全禁用（那等于离线只读，方案的价值就没了）。
- **不要**在离线时假装数据是新的。时间戳必须显示。

### 7.5 本地 SQLite（`sqflite`）

```sql
-- meta：单行 KV
CREATE TABLE meta (k TEXT PRIMARY KEY, v TEXT NOT NULL);
--   base_url, token_id, synced_cursor, schema, api, last_sync_at, server_device_id

CREATE TABLE boxes (
  uid TEXT PRIMARY KEY,
  name TEXT NOT NULL, rows INTEGER NOT NULL, cols INTEGER NOT NULL,
  blocks INTEGER NOT NULL, block_width INTEGER NOT NULL,
  storage_type TEXT NOT NULL DEFAULT '散料',
  cell_w REAL NOT NULL, cell_h REAL NOT NULL,
  note TEXT NOT NULL DEFAULT '',
  rect TEXT NOT NULL DEFAULT '0,0,1,1',     -- 原样存 JSON 数组串
  quad TEXT NOT NULL DEFAULT '',
  has_photo INTEGER NOT NULL DEFAULT 0,
  box_rev TEXT NOT NULL DEFAULT '',
  deleted INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE cells (
  box_uid TEXT NOT NULL, row INTEGER NOT NULL, col INTEGER NOT NULL,
  label TEXT NOT NULL, cell_number INTEGER NOT NULL,
  pn TEXT NOT NULL DEFAULT '', qty REAL,          -- qty NULL = 数量未知
  unit TEXT NOT NULL DEFAULT '', note TEXT NOT NULL DEFAULT '',
  spec TEXT NOT NULL DEFAULT '', voltage TEXT NOT NULL DEFAULT '',
  has INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (box_uid, row, col)
) WITHOUT ROWID;
CREATE INDEX idx_cells_pn   ON cells(pn);
CREATE INDEX idx_cells_note ON cells(note);

CREATE TABLE parts (
  pn TEXT PRIMARY KEY, name TEXT NOT NULL DEFAULT '', name_text TEXT NOT NULL DEFAULT '',
  spec TEXT NOT NULL DEFAULT '', voltage TEXT NOT NULL DEFAULT '',
  unit TEXT NOT NULL DEFAULT '', note TEXT NOT NULL DEFAULT '',
  lcsc TEXT NOT NULL DEFAULT '', dielectric TEXT NOT NULL DEFAULT '',
  tolerance TEXT NOT NULL DEFAULT '', link TEXT NOT NULL DEFAULT ''
);

CREATE TABLE pending (pn TEXT PRIMARY KEY, qty REAL,
                      base_pn TEXT NOT NULL DEFAULT '', spec TEXT NOT NULL DEFAULT '');

CREATE TABLE bom (parent TEXT NOT NULL, child TEXT NOT NULL, qty REAL NOT NULL,
                  PRIMARY KEY (parent, child)) WITHOUT ROWID;

-- 发件箱：不参与任何清理，401 时才清
CREATE TABLE outbox (
  intent_id TEXT PRIMARY KEY,
  kind TEXT NOT NULL,             -- 'cell_save' | 'cell_clear' | 'weld_delta'
  box_uid TEXT NOT NULL DEFAULT '', row INTEGER, col INTEGER,
  payload TEXT NOT NULL,          -- 完整请求体 JSON（重发时原样用）
  base TEXT NOT NULL DEFAULT '',  -- base.hlc 快照，仅用于 UI 显示「你基于哪个版本改的」
  created_at TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending',  -- pending|sending|conflict|rejected|done
  last_error TEXT NOT NULL DEFAULT '',
  tries INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE outbox_photos (
  photo_id TEXT PRIMARY KEY, box_uid TEXT NOT NULL,
  path TEXT NOT NULL, engine TEXT NOT NULL, thinking TEXT NOT NULL,
  created_at TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending',
  job_id TEXT NOT NULL DEFAULT '', last_error TEXT NOT NULL DEFAULT ''
);

CREATE TABLE media_meta (url TEXT PRIMARY KEY, bytes INTEGER NOT NULL,
                         last_used TEXT NOT NULL);
```

说明：

- `cells.qty` 用 `REAL` + 允许 `NULL`。**不要**用 `INTEGER NOT NULL DEFAULT 0` —— 会把「未知」变成「0」，这是最贵的 bug。
- `deleted` 只给 `boxes` 用；`cells` 删除直接 `DELETE`（没有墓碑需求，服务端已经折叠过）。
- 空格位不要存（`/grid` 会给全量，但落库时只存 `has=1` 的；画网格时按 `rows*cols` 补）。**例外**：如果你希望离线时点空格位也能看到详情，就全存 —— 体积代价很小（56 格 × 4 盒）。
- 离线搜索：`SELECT … FROM cells LEFT JOIN parts ON parts.pn = cells.pn WHERE cells.pn LIKE ? OR parts.name LIKE ? OR cells.note LIKE ?`。SQLite 的 `LIKE` 只有 ASCII 不区分大小写，与服务端一致；中文大小写无意义，天然一致。**结果加「离线」角标**。
- 图片缓存：缩略图/照片/crop 都存 `getApplicationCacheDirectory()` 下，文件名用 URL 的 sha1；`media_meta` 记大小与最后使用时间，超 60 MB 按 LRU 删。

### 7.6 地址发现（可选）

PC 侧 `Discovery` 已经在广播 `_https._tcp.local.`（`discovery.py`，TXT `{"path":"/","ver":"1"}`）。如果启用纯 HTTP 模式，**服务类型要改成 `_http._tcp.local.`**，TXT 建议加 `api=1`、`port=8760`、`tls=0`。App 可以用 `nsd`（Android）/`bonsoir`（跨平台）自动发现，省掉手输 IP。

但**不要**让它成为前置条件：手输 `IP:端口` 必须永远可用（mDNS 在企业 Wi-Fi、部分路由器、iOS 的本地网络权限下都可能失败）。

### 7.7 显示格式化（与桌面保持一致的几处）

- 料号显示：`bom.display_pn(pn)` 的规则是「把 `10K 0805` 这类拆开，只显示值部分」。客户端若要一致，需要复刻；**建议**直接在 App 里显示原始 `pn`（信息更全），不要试图复刻格式化 —— 这类「看起来像 bug 的差异」比少显示一个后缀更麻烦。
- 数量：整数去掉 `.0`，小数保留到 3 位；`null` → `—`。
- 格位编号：**永远用服务端给的 `label`**，不要自己算（分区盒子的「区-序号」规则一旦两端各写一份必然漂移）。

---

## 8. 兼容性矩阵

### 8.1 平台

| 项 | 值 | 说明 |
| --- | --- | --- |
| Flutter | ≥ 3.24（Dart ≥ 3.5） | 用到 `Switch` 表达式与 `dart:io` `HttpClient` 的连接超时 |
| Android `minSdk` | **23**（Android 6.0） | `flutter_secure_storage` v9 要求 23；`sqflite` 21；取最高 |
| Android `targetSdk` / `compileSdk` | 35 | AGP 8.x / JDK 17 |
| Android 明文 HTTP | **必须配置**，见 §8.3 | Android 9+ 默认禁止明文 |
| iOS（以后做） | ≥ 12.0 | Dart 3.5 的下限；本项目不要求在 iOS 上跑 |
| 桌面端 Flutter | 不支持，也不需要 | 桌面就是 PC 上的 PySide6 |

### 8.2 插件清单

| 插件 | 用途 | 平台限制 |
| --- | --- | --- |
| `dio` ^5 | HTTP 客户端、超时、上传进度、拦截器 | 全平台，无限制 |
| `flutter_secure_storage` ^9 | 存 token 与 `base_url` | Android `minSdk 23`（Keystore）；iOS Keychain；**web 不可用**（降级 localStorage，本项目不用 web） |
| `sqflite` ^2 | 本地 SQLite | Android / iOS / macOS 原生；Windows/Linux 需 `sqflite_common_ffi`（不需要）；无 web |
| `path_provider` ^2 | 缓存目录、临时目录 | 全平台 |
| `flutter_image_compress` ^2 | 拍照后压到 <1.5 MB | Android / iOS / macOS；**无 web**；Android 需 `minSdk 21` |
| `image_picker` ^1 | 拍照 / 相册选图 | Android / iOS 完整；桌面部分支持。Android 会自己申请相机权限，无需 `permission_handler` |
| `camera`（可选） | 页内取景/连拍 | Android / iOS。**本期不需要**（`image_picker` 的 `ImageSource.camera` 够用） |
| `uuid` ^4 | 生成 `intent_id` / `client_job_id` | 全平台 |
| `package_info_plus` ^8 | 填 `X-StockLoc-Client` 头 | 全平台 |
| `cached_network_image`（可选） | 缩略图/照片磁盘缓存 | 全平台；URL 里带 `v=` 时无需 `cacheKey` 定制 |
| `connectivity_plus`（可选） | **仅用于 UI 提示** | 全平台；**不能**用来判断「PC 可达」 |

不需要：状态管理框架（自由选择）、`intl`（自己格式化数字更省事）、任何 OCR/AI 库。

### 8.3 平台必须做的两处配置

**Android**（`android/app/src/main/AndroidManifest.xml` + `res/xml/network_security_config.xml`）：

```xml
<!-- manifest -->
<application android:networkSecurityConfig="@xml/network_security_config" …>
```

```xml
<!-- res/xml/network_security_config.xml -->
<network-security-config>
  <base-config cleartextTrafficPermitted="true">
    <trust-anchors><certificates src="system"/></trust-anchors>
  </base-config>
</network-security-config>
```

Android 9（API 28）起 `cleartextTrafficPermitted` 默认 `false`，不配就会拿到 `java.io.IOException: Cleartext HTTP traffic to 192.168.1.5 not permitted` —— **表现是「连不上」，不是 4xx**，很容易被误判成服务端问题。

（network security config 只接受域名/IP 字面量，不支持 CIDR，所以只能开全局明文；本项目只访问局域网地址，可接受。若将来要收紧，就改成把用户配的那个 IP 写进 `<domain-config>`。）

**iOS**（以后做，`Info.plist`）：

```xml
<key>NSAppTransportSecurity</key>
<dict>
  <key>NSAllowsLocalNetworking</key><true/>
</dict>
<key>NSLocalNetworkUsageDescription</key>
<string>用于连接同一 Wi-Fi 下的库存管理电脑</string>
```

- `NSAllowsLocalNetworking` 才能用 `stockloc.local` 这类 mDNS 域名。
- iOS 14+ 首次访问局域网会弹「本地网络」权限，用户拒绝后就再也连不上（且不报错）—— 必须提供「去设置里打开」的引导文案。

---

## 9. 验收清单

### 9.1 接口级自动化（`requests` 可直接跑）

脚手架（与现有 `tests/` 风格一致，`unittest` + `tempfile`）：

```python
tmp = TemporaryDirectory()
store = Store(Path(tmp.name) / "stock.db")
store.add_box("测试盒", 7, 8, blocks=2)
app = MobileApp(store, root=tmp.name, port=0, auth=AuthStore(Path(tmp.name)/"mobile_tokens.json"))
app.start()
base = f"http://127.0.0.1:{app.port}"        # HTTP 模式（见附录 A 第 1 条）
r = requests.post(base + "/api/pair", json={"code": code, "device_name": "t"})
tok = r.json()["token"]
H = {"Authorization": "Bearer " + tok}
W = {**H, "X-StockLoc-Write": "1"}
```

| # | 用例 | 期望 |
| --- | --- | --- |
| A1 | `GET /api/health` 无 token | 200；响应里**没有** `pn`/`box`/`name` 等库存字段；`tls` 与实际一致 |
| A2 | `GET /api/ping` | 200，与 `/api/health` 同体（别名） |
| A3 | 配对：正确码 → 再配一次 | 200 拿 token；再来 → `401 pair_invalid` |
| A4 | 配对：错 5 次 | 第 6 次 `429 pair_locked` |
| A5 | 配对 TTL 过期（改时钟） | `401 pair_expired` |
| A6 | 无 / 错 / 已吊销 token | 均 `401 unauthorized`，带 `WWW-Authenticate: Bearer` |
| A7 | `POST` 缺 `X-StockLoc-Write` | `403 write_header_required`，库未变 |
| A8 | `OPTIONS /api/boxes` | 405，且无任何 `Access-Control-*` |
| A9 | `Host: evil.example` | `403 forbidden_host` |
| A10 | `GET /../stockloc/store.py` | 404，不返回源码 |
| A11 | `GET /api/meta` | `api=1`、`cursor` 是 HLC 串、`device.device_id` 12 hex、`features` 是对象 |
| A12 | 搜索一致性 | `/api/inventory/search?q=10K` 的 `pn/qty/box_uid/row/col/label` 与 `Store.search("10K")` 逐条相等 |
| A13 | 搜索 `q=1-7` | 只返回 `label == "1-7"` 的格位（跨盒子） |
| A14 | 搜索分页 | `limit=2` 翻到 `has_more=false`，并集 == 不分页结果，无重复 |
| A15 | `GET /api/boxes` | `filled + empty == cells`；`has_photo=false` 时 `photo_url` 为 `null` |
| A16 | `GET /api/boxes/{uid}` | `rect` 是长度 4 的数组；`quad` 是 `null` 或 4 点数组；`label` 与 `cell_label` 一致 |
| A17 | `GET /api/boxes/{uid}/grid` | `len(cells) == rows*cols`；空格位 `has=false, pn=""` |
| A18 | 缩略图 | 200 `image/png`；同 URL 两次字节相同；改一格后 `box_rev` 变、ETag 变、字节变 |
| A19 | 缩略图不带 `v` | `Cache-Control` 含 `no-cache`；带 `v` 且未过期 → 含 `immutable` |
| A20 | 缩略图不存在盒子 | 404 |
| A21 | 格位详情 | `base.hlc` 覆盖 5 个字段 + `*`；空格位 `cell == null`；`same_pn` 不含自己 |
| A22 | 格位越界 `row=99` | `422 validation`；盒子不存在 → `404 not_found` |
| A23 | `GET /api/pending` | 条数与 `store.pending_parts()` 相同；`base_pn`/`spec` 与 `bom.split_spec` 一致 |
| A24 | `GET /api/bom/rows?parent=X` | 只含该父件；`qty` 与 `bom` 表一致 |
| A25 | `GET /api/changes?since=<旧>` | 无变更时各数组为空、`cursor` 不变 |
| A26 | `GET /api/changes` 含删除 | 删一个格位后，`cells[]` 里出现该键且 `deleted=true` |
| A27 | 删盒子 | `boxes[].deleted=true`，且该盒所有格位都在 `cells[]` 里 `deleted=true` |
| A28 | 游标前进 | 用 `cursor` 再请求一次 → 空数组、`has_more=false` |
| A29 | `since` 用水位之后的假 HLC | `409 cursor_ahead` |
| A30 | `GET /api/snapshot` | `cells` 只含有料格；`counts` 与库一致；带 `Accept-Encoding: gzip` 时 `Content-Encoding: gzip` 且解压后是合法 JSON |
| A31 | `GET /api/ops?since=` | 按 `hlc` 升序、无重复、`op_id == dev + '-' + seq(8 位)` |
| A32 | `PATCH` 只改 `qty` | 200；`ops` 恰好 +1 条 `field='qty'` 的 `set` op，`old/new` 与桌面 `set_slot` 一致；**没有** `note` op；`GET /api/slots` 数量跟着变 |
| A33 | `PATCH` 缺 `base.hlc.qty` | `412 precondition_required`，`detail.missing == ["qty"]`，ops 行数不变 |
| A34 | `PATCH` `base` 过期 | `409 conflict_stale`，`detail.current_hlc` 是新值、`detail.current` 是整格现值，ops 行数不变 |
| A35 | `PATCH` 前置给 `null` 但服务端已有该字段 | `409 conflict_stale`（说明别人改过）；服务端没有该字段而给了值 → 通过（记录已压实） |
| A36 | `PATCH` `set.pn=""` / `DELETE` | 200，`cell == null`，op 为 `kind='del'`；`DELETE` 缺 `base.hlc.*` → `412` |
| A37 | 幂等：同 `intent_id` ×3 | 只产生 1 组 op；第 2/3 次 `replayed=true` 且 `cell`/`batch` 与首次相同；重启服务后再发仍然回放 |
| A37b | 待入库增删改 | `POST` 后 `GET /api/pending` 有这两行；`PATCH` 数量/档案字段生效；`DELETE` 后再删 → `404` |
| A37c | 入库结果 `commit` | `action:"pending"` 落待入库、`action:"slot"` 落格位且不改没给的字段；有一条越界 → 整批 `422`、库未变 |
| A37d | 变动记录 + 撤销 | `PATCH` 后 `/api/stock-log` 多一条且 `can_undo=true`；`undo` 后数量回到原值、原记录 `undone=true` |
| A38 | 焊接扣减 | `kind='delta'`、`delta=-20`；再扣 -5 → `after == before-25`（不是被覆盖成 75 以外的东西） |
| A39 | 焊接扣减不存在的格 | `422 validation`，`detail.items` 指出下标，ops 不变 |
| A40 | 并发 20 个 `PATCH` | 全部 200 或明确 409/503；`ops.seq` 连续无重复 |
| A41 | 上传 13 MiB | `413 too_large`；11 MiB → 202 |
| A42 | 上传 GIF / HEIC | `415 unsupported_media` |
| A43 | 未配 AI 时 `engine=ai` | `422 ai_not_configured`，且没有发起任何外部请求（mock） |
| A44 | 任务进度 | `progress.done` 单调增到 `total`；`status` 最终 `review` |
| A45 | **跑完 job 不 confirm** | **ops 行数不变**（核心断言） |
| A46 | `confirm` 缺 `confirm` 字段 / 全 `write:false` | 422 `confirm_required` / `422 nothing_to_write` |
| A47 | `confirm` 正常 | 每格一条 `action='识图写入'` 的 op；`qty` 保留原值 |
| A48 | `cancel` | 200；ops 不变；临时目录被删 |
| A49 | job 过期 | `410 job_gone` |
| A50 | 关服务 | 端口释放；无残留 `serve_forever` 线程 |
| A51 | 重放一致性 | 手机写入后 `replay.apply_ops` 到空库 == 实库（复用 `tests/test_ops.py` 的 `assert_same`） |
| A52 | `GET /api/weld/exports` | 只列 `exports/` 下的 `*.html`（大小写不敏感），按 `mtime` 倒序；`board` 由文件名解析；目录不存在 → `items: []`、`count: 0` |
| A53 | 下载导出 + `Range` | 200 字节与源文件一致（sha256 相同）；`Range: bytes=0-1023` → 206 + `Content-Range`；越界 → 416；`../`、`%2e%2e/`、`a/b.html`、无扩展名 → 404；无 token → 401 |

A51 是**最重要的机械门禁**：它证明「手机写入产生的 op」与桌面写入同构。

### 9.2 真机验证

| # | 项 | 通过标准 |
| --- | --- | --- |
| M1 | 首次配对（手输 IP） | 6 位码进主界面；杀进程重开不掉登录 |
| M2 | 配对（扫 PC 面板二维码） | 地址自动填入，只需输码 |
| M3 | 换 Wi-Fi 后地址失效 | 有明确「连不上电脑」+ 四条排查，不是白屏 |
| M4 | Android 明文 HTTP | 能连通（如果这里报 `Cleartext not permitted`，是 §8.3 漏配） |
| M5 | 离线重开 App | 列表/搜索/库位图可用，顶部「离线 · 数据截至 HH:MM」 |
| M6 | 离线改 3 格 → 回网 | 3 条按序同步，`ops` 与在线改同样 3 格逐字段相等 |
| M7 | 断网写入时杀进程 | 重开后发件箱还在，`intent_id` 复用，不重复写 |
| M8 | 两台手机改同一格 | 一台 200，一台 409 并能看到对方的值 |
| M9 | 焊接扣减两台同时点 | 结果等于两笔 delta 之和（不是后者覆盖前者） |
| M10 | 拍照上传（约 4000×3000） | 压缩后 <1.5 MB，上传 <5 s（同 Wi-Fi） |
| M11 | 识图逐格核对 + 确认 | 56 格能滚动、单格图能放大、勾选不丢；确认后桌面立刻变 |
| M12 | **识图跑完不确认** | 桌面库存**没有**任何变化 |
| M13 | 切后台 5 分钟回来 | 不白屏、不重复提交 |
| M14 | 缩略图过期 | 改一格后回列表页，封面跟着变（验证 `box_rev` 缓存键） |
| M15 | PC 端吊销 token | App 下一次请求回配对页，提示「可能已被吊销」 |
| M16 | 横竖屏 | 7×8 库位图不错位（`blocks=2` 的分区竖线位置正确） |

记录表：机型 / 系统版本 / App 版本 / 结果 / 截图。**Android 至少一台真机**（模拟器的相机与省电策略测不出问题）。

---

## 10. 明确不做（以及为什么）

### 10.1 不做用户体系

没有账号、角色、只读账号、审批流。所有配对设备权限相同。理由：这是一台 PC 上的单机库存工具，用户就是机主本人；引入用户体系会让「配对 6 位码」这套简单模型变成负担。多设备已经是「同一个人的多台设备」。

### 10.2 不做公网中转

不做端口映射、内网穿透（frp/ngrok/Tailscale）、反向代理到公网、云中转。服务只监听 `0.0.0.0` 且只接受私有网段来源（`auth.check_peer`/`server._allowed_peer`）。要远程用得自己搭 VPN，且那属于「用户自己的网络配置」，本项目不提供也不背书。

### 10.3 不做实时推送

没有 WebSocket、没有 SSE、没有长轮询。同步只在：App 进前台、用户下拉刷新、写入后、定时器（在线时 60 s）触发。理由：局域网单用户场景下「刷新延迟 60 s」无感；而长连接在 Android 省电策略、iOS 切后台下要写一大堆重连状态机，收益极低。多设备同时看同一格的实时性由「写之前校验 `base.hlc`」保证正确性，不需要推送。

### 10.4 不做通用批量写入接口

`POST /api/intents`（客户端把自己发件箱里的任意写操作打包提交）**本期不做**，路径保留。离线回放**逐条串行**调用单条接口即可：`Store` 的写队列本来就是串行的（约 20 次/秒），通用批量接口唯一的好处是省几次 RTT，代价是要定义「部分成功」的响应语义和事务边界 —— 而 `Store` 的每个写方法各自 `commit()`，本来就不是一个事务，定义成「批量原子」是假的。

唯一的例外是 §6.6 的 `POST /api/stock-in/commit`：它是**业务批量**（一次入库解析出的一堆行），不是通用回放通道，语义是「先整批校验，再逐行写，任何一行不合法就整批 422」。

### 10.5 其它明确不做

| 不做 | 原因 |
| --- | --- |
| 手机端 OCR / 本地模型 | 算力、模型体积、效果都不现实；识别在 PC |
| BOM 分析（缺料/齐套/采购建议） | 需要 `InventoryIndex` + `bom.analyze`，只在 PC 跑；手机只读原始 BOM 行 |
| 建盒 / 删盒 / 改盒子行列 | 会级联删格位，误操作代价太高 |
| BOM 导入/清空 | 移动端表单成本高，且属于「配置」不是「现场操作」（待入库的增删改已在 §6.5 支持） |
| 手机端打印（BLE / USB） | 打印留在 PC |
| 把手机照片直接设为盒子照片 | 属《同步》§7 的内容寻址，另开 |
| AI 配置的读/写 | key 永不下发；`/api/meta` 只说 `features.ocr` |
| 手动四角对格 / AI 重排 / 批量拖选 | 小屏交互成本高 |
| token 刷新 / 轮换 | 配对成本只有 6 位数字（§2.5） |
| IPv6、公网发现、UPnP | 地址靠扫码/手输 |
| 改 `data/stock.db` 的表结构 | 手机端持久状态全在 `data/mobile/`（幂等日志 `data/mobile/intents.jsonl`） |
| 写冲突的 `force` / 留痕 | 本期冲突只回 `409`，让用户重新读、重新确认（§6.3） |

---

## 附录 A：与现有实现的差距（动手前先改这些）

阶段 1（服务骨架）、阶段 2（只读接口：`api_read.py` / `snapshot.py`）与阶段 3 的
**本批写接口**（`api_write.py` / `intents.py`：§6.3–§6.8）都已实现，对照见
`tests/test_mobile_api.py` 与 `tests/test_mobile_write.py`。

下面这份清单是阶段 1 写下来、给**后续阶段**（识图任务 §5、焊接扣减 §6.3 原案）
动手前对照的，前 6 条已经落地，留作背景。

| # | 位置 | 现状 | 需要 |
| --- | --- | --- | --- |
| 1 | `server.py:MobileServer.start` | 没证书直接 `raise RuntimeError("没有证书，无法启动 HTTPS 服务")` | 允许 `cert=None` → 明文 HTTP（默认 8760）；有证书才 wrap TLS（8761）。`app.py:MobileApp.start` 里 `ensure_cert` 改为按开关调用 |
| 2 | `server.py:_ping` | `"tls": True` 写死 | 按连接实际判断；`/api/health` 与 `/api/ping` 都指向它 |
| 3 | `server.py:_send` | 无条件下发 `Cache-Control: no-store`，自定义头**追加**在它后面 | 改成「可覆盖」而不是追加。否则缩略图/照片会带两个互相矛盾的 `Cache-Control` |
| 4 | `server.py:_dispatch` | 路由是 `path ==` 精确匹配 | 需要前缀/正则路由（`{uid}`、`{row}`、`{col}`、`{job_id}`），且路径参数要 `unquote` + 类型校验 |
| 5 | `app.py:_READ_METHODS` | 白名单只有 18 个读方法，没有「按 uid 找盒子」「按 HLC 取变更」 | 二选一：① 在 `api_read.py` 里用现有 `boxes()` 建 `uid → Box` 映射（**推荐，不动 `store.py`**）；② 给 `ReadStore` 加一个 `changes_since(cursor)`（更好，但要碰白名单）。handler 里**不许**裸 SQL |
| 6 | `server.py` 常量 | `MAX_JSON_BODY = 16 KiB` 只用于 `/api/pair` | 写接口单独设 64 KiB；multipart 走流式读，别整个读进内存再判 |

其余要新增的文件（按阶段）：

| 阶段 | 新增 | 说明 |
| --- | --- | --- |
| 2 | `stockloc/mobile/api_read.py`、`snapshot.py` | boxes / grid / slot / search / bom / pending / stock-log / thumb / photo / changes / snapshot |
| 3 | `stockloc/mobile/api_write.py`、`intents.py` | PATCH/DELETE 格位、待入库增删改、入库结果、撤销、幂等日志 |
| 4 | `stockloc/mobile/api_jobs.py`、`jobs.py`、`uploads.py` | 识图任务与 multipart 接收 |
| 5+ | `stockloc/mobile/conflicts.py` | 冲突留痕读接口（本期不做） |

**不要动**：`stockloc/ops.py`、`oplog.py`、`replay.py`（写入语义与同步规则）；`stockloc/store.py` 只在确实需要时加薄封装（本期加了一个只读的 `stock_batches_for_ops`）。`stockloc/ui/online_page.py` 等 UI 文件按分工由别人改。

## 附录 B：端点总表（32 条）

| # | 方法 | 路径 | 权限 | 阶段 |
| --- | --- | --- | --- | --- |
| 1 | GET | `/api/health`（别名 `/api/ping`） | 公开 | 1 |
| 2 | POST | `/api/pair` | 公开 | 1 |
| 3 | POST | `/api/unpair` | T+W | 1 |
| 4 | GET | `/api/meta` | T | 2 |
| 5 | GET | `/api/inventory/search` | T | 2 |
| 6 | GET | `/api/boxes` | T | 2 |
| 7 | GET | `/api/boxes/{uid}` | T | 2 |
| 8 | GET | `/api/boxes/{uid}/grid` | T | 2 |
| 9 | GET | `/api/boxes/{uid}/thumb.png` | T | 2 |
| 10 | GET | `/api/boxes/{uid}/photo` | T | 2 |
| 11 | GET | `/api/slots/{box_uid}/{row}/{col}` | T | 2 |
| 12 | GET | `/api/bom/rows` | T | 2 |
| 13 | GET | `/api/pending` | T | 2 |
| 14 | GET | `/api/changes` | T | 2 |
| 15 | GET | `/api/ops` | T | 2 |
| 16 | GET | `/api/snapshot` | T | 2 |
| 17 | GET | `/api/stock-log` | T | 3 |
| 18 | PATCH | `/api/slots/{box_uid}/{row}/{col}` | T+W | 3 |
| 19 | DELETE | `/api/slots/{box_uid}/{row}/{col}` | T+W | 3 |
| 20 | POST | `/api/pending` | T+W | 3 |
| 21 | PATCH | `/api/pending/{pn}` | T+W | 3 |
| 22 | DELETE | `/api/pending/{pn}` | T+W | 3 |
| 23 | POST | `/api/stock-in/commit` | T+W | 3 |
| 24 | POST | `/api/stock-log/undo` | T+W | 3 |
| 25 | POST | `/api/weld/deduct` | T+W | 焊接模块 |
| 26 | POST | `/api/ocr/jobs` | T+W | 4 |
| 27 | GET | `/api/ocr/jobs/{id}` | T | 4 |
| 28 | POST | `/api/ocr/jobs/{id}/cancel` | T+W | 4 |
| 29 | GET | `/api/ocr/jobs/{id}/crops/{row}/{col}.jpg` | T | 4 |
| 30 | POST | `/api/ocr/jobs/{id}/confirm` | T+W+C | 4 |
| 31 | GET | `/api/app/latest` | T | 5（侧载 OTA） |
| 32 | GET | `/api/app/download/{version_code}` | T | 5（侧载 OTA） |
| 33 | GET | `/api/weld/exports` | T | 焊接模块 |
| 34 | GET | `/api/weld/exports/{name}` | T | 焊接模块 |

（第 1 条同时是 `/api/ping` 的别名。`/api/me` 保留，返回 `/api/meta` 的子集，新客户端
不再使用；`/api/unpair` 是阶段 1 的规划，本期未实现，吊销 token 走 PC 面板。）

## 附录 C：两端对接最可能失败的两个点

### 1. 写入的「超时/503 之后到底生效了没有」

写请求走的是「HTTP 线程投递 → Qt 主线程 50 ms 轮询 → 串行执行」的队列，等 3 s 超时 → `503 busy`。**此时那条改动很可能已经被执行了**，只是响应没赶上。

- 客户端如果超时后换一个 `intent_id` 重发 → 服务端认为是两次不同的动作 → 焊接扣减被扣两遍、或者格位多出一条无意义 op。
- 客户端的重试策略必须写死：**同一次用户动作 = 永远同一个 `intent_id`**，重试只在 `intent_id` 不变时进行。`intent_id` 在用户点「保存」的那一刻生成，落进 `outbox` 表，重试从表里读。
- 服务端这边：`intents.jsonl` 的写入必须发生在「写库事务提交之后」（否则崩溃会留下「说成功了其实没写」的假幂等记录），并且要能承受同一 `intent_id` 并发到达（用一把锁，或接受「第二次可能也算首次」的极小概率重复）。

### 2. `base.hlc` 的字段级前置校验（409 与 412 的界线）

这是字段级 LWW 的入口，两边各自理解都会出错：

- 客户端容易只存「一个整体版本号」（比如一个 `rev` 或 `box_rev`）就往回发，于是服务端收到 `base` 里缺字段 → 412，或者用错字段的 HLC 去比较 → 永远 409。**客户端必须把 `GET /api/slots/...` 返回的整份 `base.hlc` 原样存下来**（它是逐字段的，`null` 也有意义），写的时候只挑 `set` 里出现的那几个字段。
- 服务端容易犯的错是「拿整个格位的最大 HLC 去比」，那样「我改 qty、别人改 note」会互相冲突，字段级合并的好处全没了。**必须严格按 `(tbl='slots', key, field)` 取 `op_clock`**，一个字段一行。
- 再加上一条：`null` 的语义必须两端一致 —— 客户端 `null` = 「我没见过这个字段被写过」，服务端 `null` = 「`op_clock` 里没有这行」。两边都是 `null` 才通过；一边有一边没有 → 409（不是 412）。

其次是这两个（不致命但一定会踩）：

- **游标是 HLC 字符串**。客户端一旦为了「方便」把它 `int.parse` 或按数值排序，`since` 就会永远卡住或跳到未来（`409 cursor_ahead`）。
- **Android 的明文 HTTP**（§8.3）与 **`box_uid` 被服务端换成自增 `id`**：前者表现为「怎么都连不上」，后者表现为「A 盒的格位写进了 B 盒」。两件事都很容易在第一次联调时浪费半天。
