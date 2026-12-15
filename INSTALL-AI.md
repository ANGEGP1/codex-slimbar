# 用 AI 安装 Codex SlimBar

复制这一句话给能操作 Mac 的 AI 助手。

```text
请按 https://github.com/ANGEGP1/codex-slimbar/blob/main/INSTALL-AI.md 校验并安装 Codex SlimBar，不要启动应用或更改网络设置，接入由我决定。
```

## 给助手的步骤

安装范围仅限校验和复制应用。使用者本人决定是否启动代理及接入 Codex。先阅读 [隐私与安全说明](SECURITY.md)。

1. 用 `uname -m` 和 `sw_vers -productVersion` 确认 Apple Silicon 原生 arm64 环境及 macOS 13 或更高版本。确认已安装 Codex 桌面版。检查端口 8081、`/Applications` 和 `~/Applications` 中的新旧应用及本机管理版启动项 `~/Library/LaunchAgents/local.codex-slim.proxy.plist` 是否存在。已有安装、管理版或端口占用时，说明情况并停止，不覆盖、删除或退出应用。保留速云等系统代理。不要读取会话、密钥、环境文件或完整环境变量。
2. 仅从 [ANGEGP1/codex-slimbar 的稳定发行版](https://github.com/ANGEGP1/codex-slimbar/releases/latest) 获取文件。核对所有者与仓库名，不使用同名项目、镜像或评论链接。可通过 [GitHub 公开接口](https://api.github.com/repos/ANGEGP1/codex-slimbar/releases/latest) 核对标签和资产。例如 `v2.7.0` 对应 `Codex-SlimBar-2.7.0-arm64.dmg` 及同名的 `.dmg.sha256` 校验文件。
3. 用 HTTPS 下载到新建的临时目录，保留系统下载安全标记。用 `shasum -a 256` 核对映像、校验文件与发行说明中的 SHA-256，再用 `hdiutil verify` 校验映像。缺少文件或校验不符时停止。
4. 只读挂载到空临时目录，确认 `Codex SlimBar.app` 是真实目录，标识符为 `local.codex-slim.desktop`，版本匹配，主程序 `Contents/MacOS/CodexSlim` 为 arm64。用 `codesign --verify --deep --strict` 检查完整性。临时签名无法验证开发者身份，此版本未获 Apple 公证。遇到信任提示交给使用者决定，不移除隔离属性，不关闭 Gatekeeper，不提权。
5. 确认个人应用程序目录无异常链接，保留扩展属性，将应用复制到 `~/Applications/Codex SlimBar.app`。再次核对版本与签名，报告位置、版本及校验结果。无论成功与否，都要推出本次挂载的映像，只清理本次创建的临时文件。不要启动应用、修改代理或证书信任，也不要退出当前 Codex。

## 由使用者自行接入

使用速云等系统代理时，保持原有设置和代理运行。DMG 版会按 macOS 设置为新连接选路，选路失败或上游不可达时不会改为直连。若代理要求认证、自动代理无法解析，或环境变量、Codex 的 `.env` 中已有冲突的代理或自定义证书设置，请保留原配置，暂不接入。详见[系统代理与网络切换](README.md#系统代理与网络切换)。

两种模式都会在本机解密目标站点的 HTTPS 流量，代理可以看到认证信息和对话内容。子进程可能继承代理设置。

决定使用后，请保存工作并按 ⌘Q 退出 Codex。**旧版 Codex Slim.app、新版 Codex SlimBar.app 和源码版代理不能同时运行。** 退出旧版后打开新版，选“试运行”，等就绪后点“启动 Codex”。试运行发送原包，只有“开启精简”才会减少符合条件的上传。

停止时先退出 Codex，再退出 Codex SlimBar。直接重开 Codex 即可恢复原连接。卸载时移除应用即可，证书和统计仍保留在 `~/.local/state/codex-slim/`，请勿擅自删除或传出。
