# Codex Slim

**Apple Silicon Mac · macOS 13+ · Python 3.12 · [MIT](LICENSE)**

A local HTTP and WebSocket proxy that reduces repeated inline image uploads in Codex requests. Includes a native arm64 menu bar app. Independent project, unaffiliated with OpenAI.

当 Codex 把历史图片随新请求一起发送时，Codex Slim 在本机精简外发副本。默认先试运行。它不改写本地会话，不调用其他模型，也不安装系统代理或信任证书。

> **先了解取舍**　代理需要解密目标主机的 HTTPS 流量，可能看到认证信息和对话内容。移除的旧图不会出现在这次模型输入里。需要核对历史截图细节时，请重新附图或提前暂停精简。请先阅读 [隐私与安全说明](SECURITY.md)。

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

## 安装与本地验证

只支持 M 系列 Mac。请使用原生 arm64 终端和 Python 3.12。菜单栏还需要可用的 Xcode 命令行工具。先克隆本仓库，在仓库根目录执行以下命令。

```sh
./scripts/setup.sh
.venv/bin/python -B -m unittest
.venv/bin/python -IB scripts/loopback.py .
```

安装脚本从 Python 包源安装已固定版本的二进制包到项目专用的 `.venv`。回环测试启动临时代理和本地服务，在试运行和实际改写两种模式下验证 HTTP、WebSocket、5 MB 边界以及菜单栏状态文件。无需真实账号、会话或系统证书设置。

## 运行前台代理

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

## 原生菜单栏

```sh
./bar/build.sh
./bar/tests/run.sh
open bar/CodexSlimBar.app
```

应用在本机编译并使用临时签名。可先于代理启动，区分未启动、试运行、待命、已暂停和运行中。按文件变化更新，支持大字显示和暂停。仅统计实际缩小的请求。试运行、失败和小请求不计入节省量。

节省量按应用层正文或消息长度计算，未计 TLS、WebSocket 传输压缩和重试。它无法衡量订阅额度、服务端缓存命中率或运营商计费流量。

## 开发

- `codex_slim.py` 包含图片分组、字节拼接、校验、处理上限和 HTTP 入口。纯函数 `rewrite_body` 接收已解码 JSON，5 MB 门槛由外层入口控制。
- `codex_slim_ws.py` 处理 WebSocket，每个连接单独记账。
- `scripts/standalone.py` 管理独立版环境和菜单栏运行标记。`bar/` 包含 Swift 源码，默认构建独立版。托管构建需要额外的本机服务，公开安装流程不启用它。
- `bin/slim-image` 是独立的可选本地工具。默认代理不会调用它。详情见 [图片与临时导出](SECURITY.md#本地图片与临时导出)。
- `tests/` 只使用合成请求和临时会话。旧版 thumb 与 placeholder 保留兼容测试，前台启动器固定使用 recent。

提交改动前请运行以上测试。反馈问题时请使用合成样例，避免附带任何实际会话、认证信息、原始日志或截图。
