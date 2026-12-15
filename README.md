# Codex Slim

**[下载 Mac 安装包 · Apple Silicon](https://github.com/ANGEGP1/codex-slim/releases/latest)**　·　[让 AI 帮忙安装](#让-ai-帮忙安装)　·　[使用前了解隐私](SECURITY.md)　·　[MIT](LICENSE)

Codex Slim 帮你减少长对话里反复上传的旧截图。它在本机处理符合条件的外发请求，菜单栏显示今天少传了多少数据。不会改写 Codex 会话，也不会调用其他模型。

A local HTTP and WebSocket proxy for Codex on Apple Silicon. The DMG includes the menu bar app, Python and dependencies. Independent project, unaffiliated with OpenAI.

## 让 AI 帮忙安装

把这段话发给能操作 Mac 的 AI 助手即可。[查看完整安装步骤](INSTALL-AI.md)

```text
请按 https://github.com/ANGEGP1/codex-slim/blob/main/INSTALL-AI.md 帮我安装 Codex Slim。
检查兼容性，从官方 Releases 下载并校验 DMG，安装到我的个人应用程序文件夹。
不要覆盖已有安装、修改系统代理或证书信任，也不要退出当前 Codex。装好后告诉我怎么试运行。
```

## 下载与安装

适用于配备 **M 系列芯片** 的 Mac，最低系统版本 macOS 13。需要先装好 Codex 桌面版。DMG 已内置运行环境，无需终端、Homebrew、Python 或 Xcode。

> **使用前请确认**　两种模式都需要在本机解密目标站点的 HTTPS 流量，代理能看到认证信息和对话内容。Codex 启动的子进程可能继承代理设置。请先阅读 [隐私与安全说明](SECURITY.md)。已有代理、PAC 或自定义证书配置的用户请保留原设置。当前安装包只支持直接联网。

1. 打开 [Releases 下载页](https://github.com/ANGEGP1/codex-slim/releases/latest)，在 **Assets** 下下载文件名以 `arm64.dmg` 结尾的文件。双击打开，把 **Codex Slim** 拖到 **Applications（应用程序）**，然后推出磁盘映像。
2. 保存工作，在已打开的 Codex 里按 **⌘Q** 完全退出。到“应用程序”打开 Codex Slim。当前版本使用临时签名，尚未经过 Apple 公证。若 macOS 提示无法验证开发者，请先核对来源和下载页的 SHA-256，再参阅 [Apple 官方说明](https://support.apple.com/zh-cn/102445)。请勿关闭系统安全保护。
3. 首次建议选 **试运行**，原始图片仍照常发送。要实际减少上传，请选 **开启精简**。等到提示就绪，点击 **启动 Codex**。日后每次需要精简时，都从这里打开 Codex。
4. 点菜单栏图标查看状态。**待命** 表示代理就绪，尚无有效节省记录。**试运行** 不会计入节省量。开启精简后，在包含多次历史截图的对话中正常工作，符合以下规则且请求确实变小时，“今日少传”会更新。

**暂时看不到效果？** 小请求、仅两组图片、未知格式、没有重发原图或服务路径不匹配都可能没有节省。代理就绪只能确认本地监听正常，不能证明当前 Codex 版本已使用它。端口 8081 被占用时，请勿重复启动。不要为了接入而关闭证书校验。

**切换、退出与卸载**　先退出 Codex，再从菜单栏退出 Codex Slim。重新打开 Codex Slim 即可切换模式。直接从“应用程序”打开 Codex 可恢复原连接。卸载时把 Codex Slim 移到废纸篓即可。独立目录 `~/.local/state/codex-slim/` 中的证书、统计和暂停状态会保留，确认不再使用任何独立版后可自行移除。不要公开该目录。

## 哪些图片会发出去

假设一个请求里有 70 次工具截图，每次 1 张，另有两次用户上传，分别为 7 张和 1 张。达到门槛并通过校验后，用户的 8 张原图和最近 2 张工具截图都会保留，其余 68 张工具截图会从外发副本中移除。

| 场景 | 行为 |
| --- | --- |
| 单个请求小于 5,000,000 字节 | 原样转发，不分析图片 |
| 达到门槛 | 用户带图消息和工具带图返回各留最近两组，纯文字不占组数，每组不限张数 |
| 更早的可识别内嵌图 | 移除图片和已确认配对的独立标签，不加缩略图、占位或编号。保留消息、正文和调用 ID，删空的数组字段变为空字符串 |
| 未知或有歧义的结构 | 保留未知组件。必需的电脑截图、远程链接等不参与计组 |
| 处理失败、超过预算或发送字节数没减少 | 发送原包 |

只处理 `chatgpt.com` 和 `chat.openai.com` 上的 `/backend-api/codex/responses`。HTTP 仅处理 POST，按解压前的正文长度判断。WebSocket 仅处理客户端文本消息，按重组后的长度判断。3 秒处理预算在处理阶段之间检查，无法打断正在执行的编解码。128 MiB 的正文或解压结果、移除图片数据后 16 MiB 的 JSON 结构、4,096 个可识别图片组件是处理上限。超过上限时原样转发。

## 从源码运行（可选）

使用 DMG 的用户可跳过以下步骤。切勿同时启动前台代理和 DMG 应用，两者共用端口和独立状态目录。

### 安装与本地验证

只支持 M 系列 Mac。请使用原生 arm64 终端和 Python 3.12。菜单栏还需要可用的 Xcode 命令行工具。按顺序执行以下命令。

```sh
git clone https://github.com/ANGEGP1/codex-slim.git
cd codex-slim
./scripts/setup.sh
.venv/bin/python -B -m unittest
.venv/bin/python -IB scripts/loopback.py .
```

安装脚本从 Python 包源安装已固定版本的二进制包到项目专用的 `.venv`。回环测试启动临时代理和本地服务，在试运行和实际改写两种模式下验证 HTTP、WebSocket、5 MB 边界以及菜单栏状态文件。无需真实账号、会话或系统证书设置。

### 运行前台代理

```sh
./scripts/run-local.sh
```

代理只在本机 `127.0.0.1:8081` 监听，直接出站。默认试运行会记录预期结果，原始请求照常发送。首次运行会在独立目录 `~/.local/state/codex-slim/mitmproxy/` 生成本地 CA。不要公开目录中的私钥。

**客户端需要单独接入。** 仅启动代理不会改变任何客户端的网络路径。只给有权调试的目标进程配置 `http://127.0.0.1:8081`，并将该目录里的公有证书 `mitmproxy-ca-cert.pem` 指定为专用 CA。不要关闭证书验证。如果客户端版本不支持单独配置，请停留在回环测试阶段。

例如，可在另一终端用下列一次性命令测试支持这些环境变量的 Codex CLI。请在可信的本机环境中运行，留意它启动的子进程也可能继承这些设置。

```sh
HTTPS_PROXY=http://127.0.0.1:8081 \
HTTP_PROXY=http://127.0.0.1:8081 \
CODEX_CA_CERTIFICATE="$HOME/.local/state/codex-slim/mitmproxy/mitmproxy-ca-cert.pem" \
codex
```

检查 `~/.local/state/codex-slim/logs/events.jsonl` 中的 `dry-run` 或 `ws-dry-run` 记录。若没有符合条件的请求，可能没有这些记录。确认后先退出接入的客户端，用 Ctrl-C 停止试运行，再执行以下命令并重新接入客户端。

```sh
./scripts/run-local.sh --apply
```

- **暂停**　用菜单栏按钮或创建 `~/.local/state/codex-slim/PAUSE` 文件。移走该文件即可恢复。暂停时网络连接仍经过代理。
- **退出**　先退出接入的客户端，按 Ctrl-C 停止代理。再次正常启动客户端即可。上述命令不会写入 shell 配置。关闭菜单栏不会停止代理。
- **排查**　端口占用时先确认监听进程的用途。客户端使用不同服务域名、其他协议或未重发历史原图时，代理可能不会精简任何内容。

### 前台代理配套菜单栏

```sh
./bar/build.sh
./bar/tests/run.sh
open bar/CodexSlimBar.app
```

应用在本机编译并使用临时签名。可先于代理启动，区分未启动、试运行、待命、已暂停和运行中。按文件变化更新，支持大字显示和暂停。仅统计实际缩小的请求。试运行、失败和小请求不计入节省量。

节省量按应用层正文或消息长度计算，未计 TLS、WebSocket 传输压缩和重试。它无法衡量订阅额度、服务端缓存命中率或运营商计费流量。

### 从源码构建 DMG

在仓库根目录执行 `./packaging/build.sh`。原生 Python 3.12 需带 pip。脚本验证固定版本的 Python 运行时及各依赖包的 SHA-256，编译菜单栏，运行打包测试及回环测试，最后将磁盘映像和校验文件写入 `dist/`。构建期间不会启动真实 Codex。

## 开发

- `codex_slim.py` 包含图片分组、字节拼接、校验、处理上限和 HTTP 入口。纯函数 `rewrite_body` 接收已解码 JSON，5 MB 门槛由外层入口控制。
- `codex_slim_ws.py` 处理 WebSocket，每个连接单独记账。
- `scripts/standalone.py` 管理独立版环境和菜单栏运行标记。`bar/` 包含 Swift 源码，默认构建独立版。托管构建需要额外的本机服务，公开安装流程不启用它。
- `bin/slim-image` 是独立的可选本地工具。默认代理不会调用它。详情见 [图片与临时导出](SECURITY.md#本地图片与临时导出)。
- `tests/` 只使用合成请求和临时会话。旧版 thumb 与 placeholder 保留兼容测试，前台启动器固定使用 recent。

提交改动前请运行以上测试。反馈问题时请使用合成样例，避免附带任何实际会话、认证信息、原始日志或截图。

维护者发布时，先更新 `packaging/VERSION`，再以 `Release macOS vX.Y.Z` 开头的提交消息推送到主分支。仅在两个系统的测试和独立打包检查都成功后，发布任务才会将本次生成的 DMG 与 SHA-256 上传到 GitHub Releases。普通提交和外部拉取请求不会发布。
