# 用 AI 协助安装 Codex Slim

把下面这段话复制给能操作本机文件的 AI 助手。使用者自己决定是否启动代理。

```text
请帮我安装 https://github.com/ANGEGP1/codex-slim 的 Mac 版。
先读仓库的 INSTALL-AI.md 和 SECURITY.md，检查兼容性。
从官方 Releases 下载同一版的 arm64.dmg 和 .sha256，核对并安装到我的个人应用程序文件夹。
不要覆盖已有安装，不要退出当前 Codex，不要更改代理、证书信任或系统安全设置。
安装后告诉我版本、校验结果，以及我如何自行试运行、停止和卸载。
```

## 给助手的步骤

1. 先用 `uname -m`、`sw_vers -productVersion` 确认原生 arm64 和 macOS 13 或更高版本。若终端处在 Rosetta 下，请先确认硬件架构。只读确认 Codex 桌面版是否已安装，检查 8081 端口是否空闲。当前版本只支持直接联网。如有代理冲突、已安装的 Codex Slim 或正在运行的托管版，说明情况并停止，避免冲突或覆盖。无需查看用户的会话、密钥、环境文件或完整环境变量。
2. 仅从 [本仓库的最新稳定发行版](https://github.com/ANGEGP1/codex-slim/releases/latest) 选择同一个版本的磁盘映像和校验文件。可用 [GitHub 公开接口](https://api.github.com/repos/ANGEGP1/codex-slim/releases/latest) 读取 `tag_name` 和资产列表。版本标签应为 `v主版本.次版本.修订号`，文件名为 `Codex-Slim-版本号-arm64.dmg`（不含开头的 v），校验文件名再加 `.sha256`。缺少任意文件时停止，不从镜像或评论里找替代下载。
3. 使用新的临时文件夹下载，通过 HTTPS 获取发行页的两个资产。保留系统下载安全标记。用 `shasum -a 256` 计算 DMG 摘要，与校验文件中的 64 位十六进制值及发行说明核对，再用 `hdiutil verify` 校验映像。下载中断、文件名或校验值不一致时不要继续。
4. 将 DMG 以只读方式挂到空临时目录。确认其中的 `Codex Slim.app` 是真实目录，标识符是 `local.codex-slim.desktop`，版本等于所选发行版，主程序为 arm64。使用 `codesign --verify --deep --strict` 检查应用。这个检查只验证包的完整性，临时签名没有验证开发者身份。遇到权限或信任提示，请交给使用者决定，不要移除隔离属性、关闭 Gatekeeper、使用管理员权限或添加系统证书。
5. 确认 `/Applications` 和 `~/Applications` 均无同名应用，而且个人应用程序目录没有异常链接。用 Finder 或保留扩展属性的复制方式把应用放入 `~/Applications`，再次核对版本与签名。最后推出本次挂载的映像，只清理本次的临时文件。不要自动接管网络、启动代理或退出正在协助安装的 Codex。
6. 向使用者报告校验结果和应用位置。告知该版本没有 Apple 公证，首次打开可能遇到提示。请使用者保存工作，按 ⌘Q 完全退出 Codex，打开 Codex Slim，选择“试运行”，再点“启动 Codex”。试运行仍会解密目标站点流量，可能看到认证信息和对话。只有选择“开启精简”才会减少符合条件的上传。

## 停止和卸载

先退出 Codex，再从菜单栏退出 Codex Slim。直接重新打开 Codex 即可恢复原连接。将个人应用程序文件夹中的 Codex Slim 移到废纸篓即可卸载。独立版证书和统计会保留在 `~/.local/state/codex-slim/`。不要擅自删除或传出该目录。
