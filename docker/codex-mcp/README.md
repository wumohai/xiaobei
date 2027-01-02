# 小贝 Codex 运营扩展

在已部署的独立 OAuth MCP 服务上增量安装。MCP 仍无公网出口，新增工具只经固定 Unix socket 调用主容器的运营适配器，不暴露任意命令、文件路径、模型管理或登录凭据。

## 连接和使用

以下为安装新版之后的步骤，不是对当前运行版本的承诺。现有设备的权限不变；要增加权限，在本人电脑重新登录。

```sh
# 第一次添加时才执行第一条，将示例域名替换为自己的小贝域名
codex mcp add xiaobei --url https://xiaobei.example.com/mcp
codex mcp login xiaobei
```

浏览器核对当前账号、给设备命名、选择最小所需权限。不要批准他人发来的链接。每台设备有效 30 天，可以在 `/codex/devices` 单独撤销。普通成员只见自己的设备。撤销不撤回在途请求，也不解绑已保存的媒体账号。

| 授权范围 | 可在 Codex 里直接说 | 工具（均有 `xiaobei_` 前缀） |
| --- | --- | --- |
| 基础任务（默认） | “查一下我当前账号、设备权限和上一条任务结果。” | `whoami`、`submit`、`list`、`result`、`capabilities`。云端任务与固定环境检查仍要求任务权限。 |
| 个人运营 | “帮我绑定自己的微信，等我扫完再保存。” | `weixin_status`、`weixin_start`、`weixin_poll`、`weixin_save`、`weixin_remove` |
| 个人运营 | “列出我在 company 可以用的账号，查找上周的底稿，先不发布。” | `accounts`、`search`、`read`、`save`、`upload_part`、`upload` |
| 个人运营 | “把两个版本分别给指定账号做预检，先给我看清单。确认后提交，查回执。” | `prepare`、`publish_submit`、`status`、`receipts`、`cancel`、`history` |
| 团队管理（仅管理员） | “检查团队公众号、视频号和小红书登录状态，查最近的作品指标。” | `media_check`、`media_login`、`media_confirm`、`media_posts` |
| 团队管理 | “用指定的公众号别名预览这篇草稿，我确认后再送入草稿箱。” | `draft_prepare`、`draft_submit` |
| 团队管理 | “列出已授权设备，确认后撤销指定设备。” | `devices`、`revoke`；当前设备请在设备页撤销。 |

- 共享媒体登录影响团队，必须得到明确许可。二维码只交发起者本人；需要手机扫码、验证码或平台人工审核时停下，不向聊天索取验证码。个人微信按小贝用户分别保存，与公众号后台、公众号原生草稿、声浪发布账号是不同授权。
- 视频号仅接登录与作品指标。原生公众号只进草稿箱。通过声浪外发以各空间的实际账号、模式、能力和回执为准；人工交接、模拟、排队成功都不算已发表。没有直接调用共享小红书账号外发的后门。
- 预检按账号分别传 `article` 或 `versionId`。必须展示返回的模式、账号、内容、动作、时间及问题，等用户明确同意后只提交原 `previewId`。不支持群发通知。各项持久写入用 `confirmed: true` 和 UUID `requestId`；这是一项客户端确认契约，不是独立的人工签名。未知结果不得换 ID 重发：先查 `history`、`receipts` 和 `status`，必要时人工核对。`operationState` 只指本次工具调用，不代表发布状态。
- 请求体总上限 256 KiB，正文至多 32000 字符；多目标长文优先引用已保存版本。图片最多 1 MiB，分段顺序见工具描述。预览有效 10 分钟，临时图片有效 15 分钟，均只限原用户与设备，重启失效。写操作去重记录保留 7 天，不缓存正文、密钥或二维码。声浪客户端在主容器的用户专属目录另存原始预检内容及回执，按业务留存要求管理，非 7 天自动清理。

## 运维前置条件

这是现有私有发行包的**增量**，不包含原包、用户数据、证书或部署机配置。依赖现有 Node 24、MCP SDK、Zod、Express、主容器的 Python、Pillow、OpenCV、原有微信成员服务及 `~/.openclaw/bin` 中的对应业务命令。不要把真实密钥填入工具参数、仓库、日志或截图。

- 声浪：在主容器 `/root/.openclaw/codex-operations/users/<用户名>.json` 逐人配置 `url`（HTTPS 服务根地址）和 `apiKey`（该用户在目标空间授权的专用密钥）。目录 0700、文件 0600，仅服务账户可读；不回退到共享密钥。停用或复用用户名时移除旧配置、撤销旧密钥并按需处理旧回执。
- 小红书和原生公众号草稿按现有 CLI 约定需配置 `OFB_KEY`。原生草稿还需 `~/.openclaw/wx-mp-publisher/accounts.json` 中的别名和公众号配置。公众号网页扫码不代替草稿凭证。登录之前先查 `capabilities`，`unchecked` 不是已登录。
- `prepare.py <原版 app 目录> <全新输出目录>` 只生成 sidecar。基线须为已部署的双管理员版本，不接受早期单管理员工具包，也不修改原有管理员名单。完整候选在获授权的 Linux 环境使用 `python3 -B stage.py /opt/xiaobei <安装目录之外的全新候选路径>`。脚本先核对发行文件散列，不匹配就停止。只在本机保存受保护的候选；不将运行配置下载到开发机。
- `stage.py` **不执行发布**。经审批后，在无在途任务时先备份原版 app、主/边缘 Compose、路由、启动脚本及一致性 SQLite 快照。按原目录结构审查候选，验证 `bash -n`、两个 Compose 配置、Caddy 配置及 Linux 容器依赖。主容器启动脚本同时监管 bridge；独立创建 `edge/ops-socket`（root:65532，2710，需继承目录组，主容器不增加 CAP_CHOWN），只挂入小贝主容器读写和 MCP 容器只读。不得把新 socket 放进共享 relay 目录。运行时 `ops.sock` 权限 0660，校验对端 UID 65532。
- 仅按候选清单替换文件，保留原配置属主与访问模式、卷及其余文件；候选根目录仅 root 可读，不能当作运行目录整体覆盖。维护窗口内重建受影响服务，不并行运行第二个 Gateway。检查健康状态、旧设备无新增权限、OAuth 登录、工具发现、当前账号和只读查询。真实扫码、投递与发布另行授权。回退恢复旧代码和挂载，保留新增列、设备撤销记录和去重账本，不盲目回滚数据库或重发任务。

## 隔离验证

在仓库根执行，Python 3.11+、Pillow；浏览器测试另需本机 Chrome、带 `node_modules` 的测试目录（Node 24.22、MCP SDK 1.32.1、Zod 4.6.5、Express 5.2.1 和 playwright-core）及匹配的原版 sidecar 源码。

```sh
python -B test/codex-mcp/test_bridge.py -v
python -B test/codex-mcp/run.py <原版源码目录> <测试依赖目录> <node可执行文件>
```

测试用合成身份、内存 SQLite、回环 HTTP 和本地模拟中心，执行真实发布客户端。Windows 用回环传输替代 Linux Unix socket；不证明对端 UID、容器挂载、二维码裁剪、平台登录或外发成功。浏览器测试输出目录见 `LAB` 行。界面改动要查看桌面、360px 手机、撤销确认、普通成员、空态截图；默认权限、主操作首屏可见、长名称、窄屏确认区和实际撤销都有断言。不要用真实账号做截图。
