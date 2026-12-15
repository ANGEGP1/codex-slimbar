# Codex SlimBar

**[下载 Mac 安装包 · Apple Silicon](https://github.com/ANGEGP1/codex-slimbar/releases/latest)**　·　[让 AI 帮忙安装](#让-ai-帮忙安装)　·　[使用前了解隐私](SECURITY.md)　·　[MIT](LICENSE)

Codex SlimBar 帮你减少长对话里反复上传的旧截图。它在本机处理符合条件的外发请求，菜单栏显示今天少传了多少数据。不会改写 Codex 会话，也不会调用其他模型。

A local HTTP and WebSocket proxy for Codex on Apple Silicon. The DMG includes the menu bar app, Python and dependencies. Independent project, unaffiliated with OpenAI.

**认准 [ANGEGP1/codex-slimbar](https://github.com/ANGEGP1/codex-slimbar)**。请核对仓库所有者和仓库名，同名或近似名称的其他项目与本项目无关。旧版 `Codex Slim.app` 与新版共用端口和本地数据，不能同时运行。

## 让 AI 帮忙安装

复制这一句话给能操作 Mac 的 AI 助手。[安装步骤](INSTALL-AI.md)

```text
请按 https://github.com/ANGEGP1/codex-slimbar/blob/main/INSTALL-AI.md 校验并安装 Codex SlimBar，不要启动应用或更改网络设置，接入由我决定。
```

## 下载与安装

支持 **Apple Silicon（M 系列）Mac、macOS 13 或更高版本**。请先安装 Codex 桌面版。DMG 已内置运行环境，无需终端、Homebrew、Python 或 Xcode。

**正在用速云等系统代理？** 保持原有设置和代理运行。2.7.0 安装包会沿用 macOS 的网络设置。SlimBar 需要本机 8081 端口，若已被其他程序占用，请先确认用途。已使用本机管理版的 Mac 请勿另装 DMG。

1. 从 [本项目 Releases](https://github.com/ANGEGP1/codex-slimbar/releases/latest) 下载 `Codex-SlimBar-2.7.0-arm64.dmg` 和同名的 `.sha256` 文件。核对 SHA-256 后打开映像，把 **Codex SlimBar.app** 拖到“应用程序”，再推出映像。已有安装时请勿自动覆盖。
2. **由你决定是否接入。** 试运行和开启精简都会在本机解密目标站点的 HTTPS 流量，代理能看到认证信息和对话内容。子进程可能继承代理设置。请先读 [隐私与安全说明](SECURITY.md)。
3. 决定使用后，保存工作并按 **⌘Q** 完全退出 Codex，再退出旧版 SlimBar 或源码版前台代理。打开新版 Codex SlimBar。当前版本采用临时签名，未经 Apple 公证。若系统提示无法验证开发者，请核对来源并参阅 [Apple 官方说明](https://support.apple.com/zh-cn/102445)，请勿关闭安全保护。
4. 建议先选 **试运行**，请求会原样发送。要实际减少上传，请选 **开启精简**。等代理就绪后点 **启动 Codex**。之后每次需要精简时都从这里启动 Codex。

菜单栏显示 **待命** 表示代理就绪，尚无有效节省记录。**试运行** 只估算，始终转发原包，不计入节省量，也不改变正式模式的暂停设置。请求较小、历史图片不足、客户端未重发图片或路径不匹配时也可能没有节省。代理就绪只能确认本地监听正常，不能证明当前 Codex 已接入。

**退出和卸载**　先退出 Codex，再从菜单栏退出 Codex SlimBar。直接打开 Codex 可恢复原连接。卸载时将 Codex SlimBar.app 移到废纸篓。证书、统计和暂停状态留在 `~/.local/state/codex-slim/`，确认新旧应用和源码版都不再使用后方可自行清理。不要公开该目录。

### 系统代理与网络切换

**仅限 DMG 版。** 每次新建出站 TCP 连接时，SlimBar 按 macOS 设置选择路径。支持 HTTP 和安全 Web 代理（需支持 CONNECT）、无认证 SOCKS5、可解析的自动代理脚本（PAC）及系统直连。PAC 按协议、主机和端口判断，路径固定为 `/`。只有系统明确指定直连（DIRECT）时才按系统路由连接，已启用的 TUN 仍可接管流量。

选路失败或上游不可达时不会改为直连。若无法确定网络接口的代理设置、自动发现（WPAD）未解析、代理要求认证，或环境变量、Codex 的 `.env` 中已有冲突的代理或自定义证书设置，请保留原配置，暂不接入。切换网络后已有长连接不会自动改道，建议先退出 Codex，再重启 SlimBar 并从中启动 Codex。

SlimBar 不会开关 VPN、改写系统代理或安装系统级证书信任。只有从这里启动的 Codex 和继承其设置的子进程会自动接入。按应用分流的 VPN 可能给 SlimBar 和 Codex 分配不同的出站路径。**SlimBar 不提供 VPN 断线保护。** 如果 VPN 断开后 macOS 明确指定直连，新连接会跟随系统。

## 哪些图片会发出去

开启精简后，单次请求小于 **5 MB（5,000,000 字节）** 时原样发送。达到门槛后，只看这次请求里可见的历史。用户带图消息和工具带图返回各取最近两组，每条带图消息或返回算一组，组内张数不限。更早的组直接移除图片。

对留下的每组图片，分别计算**这组图片之后又有几条用户消息**。纯文字也算一条，工具操作和 AI 的回复不计数。

| 之后的用户消息数 | 发给模型的内容 |
| --- | --- |
| 0–3 条 | 原图 |
| 4–6 条 | 缩略图。转换后没有变小的图片仍发原图 |
| 7 条及以上 | 移除图片，不留文字占位 |

例如，你上传 7 张图，随后只发文字。发第 4 条消息时，这组图转为缩略图。发第 7 条时，整组图片移除。如果期间又上传了两组新图，第一组会提前移除。以上均以请求达到门槛为前提。

缩略图默认使用 WebP，宽度最多 768 像素。超长截图等比缩小至高度不超过 16,383 像素，可能看不清小字。动图、超过 3200 万像素或无法转换的图片在缩略图阶段保留原图。缩略图只缓存在内存里，复用时仍需上传。

代理只改外发副本，原始图片和会话记录保持不变。移除图片时一并移除已确认配对的独立标签，保留正文和调用 ID，删空的数组字段改为空字符串。未知结构、必需的电脑截图和远程链接等保留。校验失败、超过预算或发送字节数没有减少时发送原包。

只处理 `chatgpt.com` 和 `chat.openai.com` 上的 `/backend-api/codex/responses`。HTTP 仅处理 POST，按解压前的正文长度判断。WebSocket 仅处理客户端文本消息，按重组后的长度判断。3 秒处理预算在处理阶段之间检查，无法打断正在执行的编解码。128 MiB 的正文或解压结果、移除图片数据后 16 MiB 的 JSON 结构、4,096 个可识别图片组件是处理上限。超过上限时原样转发。

## 从源码运行（可选）

使用 DMG 的用户可跳过以下步骤。源码版前台代理直接出站，不自动沿用系统代理。它与 DMG 应用共用端口和状态目录，不能同时运行。

### 安装与本地验证

只支持 M 系列 Mac。请使用原生 arm64 终端和 Python 3.12。菜单栏还需要可用的 Xcode 命令行工具。按顺序执行以下命令。

```sh
git clone https://github.com/ANGEGP1/codex-slimbar.git
cd codex-slimbar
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
