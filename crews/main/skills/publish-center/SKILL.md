---
name: publish-center
description: 媒体草稿、正式或定时发布前，按本次指令选择小贝原生或声浪 GEO（PromptRank）。也可通过发布中心检索、编辑团队成品，预检多账号任务并同步回执。
metadata:
  openclaw:
    emoji: 📤
    requires:
      bins:
        - python3
---

# publish-center — 多平台内容发布中心

## 先选本次发布通道

新建媒体草稿、发布或安排定时任务前，按用户本次原话调用下表中的一个命令。只写稿或检索团队成品不需要选择。已有批次的重试、核实、取消和回执跟随原通道，不重新选。

| 用户本次指令 | 操作 |
|---|---|
| “用小贝原生”“用原来的方式” | `publish-center route --via native` |
| “走声浪 GEO”“用 PromptRank 发布中心” | `publish-center route --via center` |
| 只指定稿件、平台、账号，没说通道 | `publish-center route`；未配置中心时返回原生。收到 `PUBLISH_ROUTE_REQUIRED` 就先问“这次用小贝原生，还是声浪 GEO 发布中心？”，等用户选择后再执行对应命令。 |

选择冲突时先问，不根据账号名、稿件来源或上次选择猜测。无人值守任务应在安排时确定通道，信息不足暂停，不自动选。选择只对本次有效，不能修改环境变量切换。确认通道不等于批准发送；执行前核对具体账号、稿件、草稿或正式发布及时间。

- 返回 `via=native`：交给对应平台原生专家包，使用原生账号、权限和记录方式，不向中心提交稿件或回执。公众号按原说明调用 `wx-mp-publisher`，本次明确选原生时加 `--native`；仅入草稿箱，不算正式发出。不能把中心的账号授权、素材权限或确认 ID 转作原生授权。
- 返回 `via=center`：仅走下文中心流程，不调平台直发工具，不用 `published-track record` 记录同一任务。
- 一个任务只走一个通道。配置错误、权限不足、预检拒绝、超时或结果未知都要停在原通道核实，不能换通道补发。命令只检查本地参数，不验证实际平台可用性，也不发布。

## 声浪 GEO 发布中心

中心身份由受信环境中的**个人 API Key**决定，脚本不接受 `--user`、`--actor`、`--api-key` 等自报身份参数。不要让用户在对话里提供 API Key，也不要把它写进稿件、目标文件或命令历史；缺少配置时告知用户找管理员为该实际操作人配置。

## 配置与出口

管理员在受信运行环境设置：

| 变量 | 用途 |
|------|------|
| `PUBLISH_CENTER_URL` | 发布中心 HTTPS 地址，例如 `https://rank.example.com` |
| `PUBLISH_CENTER_API_KEY` | 当前实际操作人的个人发布密钥 |
| `PUBLISH_CENTER_SPACE_ID` | 可选，默认空间 ID；仍可用 `--space` 临时指定 |
| `PUBLISH_CENTER_STATE_DIR` | 可选，客户端确认与回执目录；默认 `~/.openclaw/publish-center` |
| `PUBLISH_CENTER_TIMEOUT_SECONDS` | 可选，5–120，默认 30 |

多人共用小贝时，必须由可信前端或每人独立运行环境把个人密钥绑定到实际登录人。所有入口共用小贝账号格式但由 AI 自报姓名无法核实到人，不得这样绑定。

只要 `PUBLISH_CENTER_URL` 或 `PUBLISH_CENTER_API_KEY` 有一项非空，就要先明确本次选择；两项齐备且格式有效才能用中心。中心明确拒绝的未验证平台保持未启用，不改走原生通道重发。

## 命令

统一通过 PATH wrapper 调用，不拼接脚本路径。成功时 stdout 为 JSON；失败时退出码非 0，stderr 为 `{"ok":false,"error":{"code":"...","message":"..."}}`。

```bash
publish-center accounts [--space ID]
publish-center upload --space company --file PATH
publish-center search --query "关键词" [--space ID]
publish-center read --version VERSION_ID [--space ID]
publish-center export-article --version VERSION_ID --output /绝对路径/稿.md [--space ID] [--force]
publish-center save --file /绝对路径/稿.md [--previous VERSION_ID] [--space ID]
publish-center prepare --targets /绝对路径/targets.json [--space ID]
publish-center submit --confirmation-id ID
publish-center status --target TARGET_ID [--space ID]
publish-center cancel --target TARGET_ID [--space ID]
publish-center receipts [--confirmation-id ID | --target TARGET_ID | --refresh] [--space ID]
```

### 查账号与团队稿件

- 先 `accounts` 看当前个人在目标空间可用且已绑定的具体账号。同平台多账号是不同 `accountId`，不要按平台名称或账号显示名猜。`liveEnabled:false` 表示尚不能向真实平台执行；模拟账号回执不是真实发布结果。
- `search` 只搜已授权的团队成品；小贝私有对话、底稿、未共享草稿不自动出现在中心。
- `read` 读指定版本。要改写，先 `export-article` 导出 Markdown（frontmatter 含 `title`、`media`），编辑后再 `save`；`--previous` 填原版本 ID。不同平台改写稿分别保存为不同成品版本，从中选择对应账号的版本，不把同一篇正文自动发给所有账号。
- `media` 只填团队素材 ID。需要新增公司图片时，经用户明确选定后，使用 `upload --space company --file PATH` 上传单张 PNG/JPEG/WebP（≤1 MiB），将返回的 `id` 放入成品的 `media`；公众号首图作为封面。不接受 URL、目录、软链接或客户空间，不扫描本机文件。上传不等于发文，仍须预检、确认和提交。

### 预检、确认与提交

`targets.json` 是本次要执行的目标数组，每个元素绑定具体账号和内容：

```json
[
  {
    "accountId": "acc_公司公众号",
    "action": "publish",
    "versionId": "ver_已确认的公众号稿"
  },
  {
    "accountId": "acc_合作方小红书",
    "action": "draft",
    "article": {"title": "改写标题", "body": "改写正文", "media": ["media_id"]},
    "scheduledAt": 1893456000000
  }
]
```

每个目标二选一传 `versionId` 或自带 `article`。不要传任何身份字段。可选 `scheduledAt` 为 UTC 毫秒时间戳、`visibility` 为 `public|private`、`notify` 为布尔值；平台专属参数放 `options`。有 `issues` 的目标先解决，不能删掉问题字段硬提交。

操作顺序固定：

1. 运行 `prepare`，把返回逐目标问题、内容和账号展示给用户核对。
2. 只有用户确认的是本次这些账号、动作和成品时，才用返回的 `confirmationId` 运行 `submit`。`submit` 读取本地保存的原始目标，不需要也不允许重新拼目标。
3. 返回 `batchId` 与逐目标 `targetId`。`submit` 可能只是受理，不能据此说已发布。
4. 用 `status` 或 `receipts --confirmation-id ID` 查看服务端逐账号结果；最终是否发出看每个目标的 `state`、链接和可用性。

确认有时效且绑定原目标、预检版本和当前个人密钥。过期、换账号、改正文或轮换密钥后必须重新 `prepare`。确认文件在客户端状态目录，不要删除或手改。

`submit` 超时、断线或返回不确定时：**用同一个 `--confirmation-id` 重试**，客户端沿用同一幂等键，不会生成新的一批。不要新建目标文件、不要改用 `article` 重发，也不要换旧出口再发。服务端提示 `DUPLICATE`、`CONFLICT`、`CONFIRMATION_REQUIRED` 时先核对已有任务与最新回执。

`cancel` 只对服务端仍可取消的目标有效；已提交执行或结果未知时不能靠取消当撤回，先查状态并按原平台核实。

### 回执同步

- `status --target TARGET_ID` 查询一个目标并更新本地独立回执；`receipts --confirmation-id ID` 对该批每个目标分别查询。
- 回执保存在 `~/.openclaw/publish-center/receipts/`，按空间与 `targetId` 各自一份，同稿同日多账号不会互相覆盖；晚到的状态追加到观测历史，已有工作 ID、链接等不会因后续信息缺失被清掉。
- 通过发布中心提交的目标，以这里的回执为准，**不要再调旧 `published-track record` 写入同一笔**。本地回执是独立记录，旧日常库保持不动。

## 失败处理

- `UNAUTHORIZED` / `FORBIDDEN`：当前个人密钥失效、撤销或没有该空间/动作授权；找管理员处理，不换别人密钥。
- `DUPLICATE`：同号近期已有同稿任务。先查原任务结果；确有新的一轮发布意图时由用户明确决定，不自动改标题、不自动错开时间绕过。
- `CONFIRMATION_REQUIRED` / `PAST_SCHEDULE`：重新预检，不重复提交旧确认。
- `UNAVAILABLE`：结果可能未知。保留回执，用原确认 ID 或状态查询核实，禁止盲重发。
- 平台特殊规则、缺素材、需要人工验证：把中心返回的问题展示给用户；不要用另一个工具补发同一目标。
