#if PACKAGED
import Cocoa
import CFNetwork

// All proxy settings are scoped to a new Codex process. Never change defaults,
// trust settings, shell profiles, existing applications or the user's .env.
enum DesktopRoute {
    static let codexID = "com.openai.codex"
    static let address = "http://127.0.0.1:8081"
    static let exclusions = "localhost,127.0.0.1,::1"
    static let keys = ["HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
                       "CODEX_CA_CERTIFICATE", "SSL_CERT_FILE", "SSL_CERT_DIR", "NODE_EXTRA_CA_CERTS"]

    static func conflict(home: URL, environment env: [String: String], system: [String: Any]) -> String? {
        let settings = [system] + Array((system["__SCOPED__"] as? [String: [String: Any]] ?? [:]).values)
        let enabled = ["HTTPEnable", "HTTPSEnable", "SOCKSEnable", "ProxyAutoConfigEnable", "ProxyAutoDiscoveryEnable"]
        if settings.contains(where: { group in enabled.contains { (group[$0] as? NSNumber)?.boolValue == true } }) {
            return "检测到系统代理或自动代理（PAC）。Codex SlimBar 会直接联网，无法沿用现有代理。请保持原设置，正常打开 Codex。"
        }
        if env.contains(where: { key, value in
            keys.contains(key.uppercased()) && !value.isEmpty
                && !(key.uppercased() == "NO_PROXY" && value == exclusions)
        }) {
            return "当前环境已有代理或证书配置。为避免覆盖，请继续使用原来的 Codex 启动方式。"
        }

        var root = home.appendingPathComponent(".codex")
        if let path = env["CODEX_HOME"], !path.isEmpty {
            guard path.hasPrefix("/") else { return "无法确认 CODEX_HOME 的位置，请先检查配置。" }
            root = URL(fileURLWithPath: path)
        }
        let file = root.appendingPathComponent(".env")
        let unreadable = "无法安全检查 Codex 的 .env 文件。请确认文件权限和路径。"
        let descriptor = open(file.path, O_RDONLY | O_CLOEXEC | O_NOFOLLOW | O_NONBLOCK)
        guard descriptor >= 0 else { return errno == ENOENT ? nil : unreadable }
        let handle = FileHandle(fileDescriptor: descriptor, closeOnDealloc: true)
        defer { try? handle.close() }
        var info = stat()
        guard fstat(descriptor, &info) == 0, info.st_mode & S_IFMT == S_IFREG,
              info.st_size <= 1_048_576 else { return unreadable }
        if info.st_size == 0 { return nil }
        guard let data = try? handle.read(upToCount: 1_048_577),
              data.count == info.st_size, let text = String(data: data, encoding: .utf8) else { return unreadable }
        let pattern = #"(?im)^\s*(?:export\s+)?["']?(?:"# + keys.joined(separator: "|") + #")["']?\s*="#
        if text.replacingOccurrences(of: "\u{feff}", with: "").range(of: pattern, options: .regularExpression) != nil {
            return "Codex 的 .env 已设置代理或证书。为避免覆盖，请继续使用原配置。Codex SlimBar 没有修改该文件。"
        }
        return nil
    }

    static func environment(directory: URL, pid: pid_t, trial: Bool, listening: () -> Bool) -> [String: String]? {
        struct Marker: Decodable { let pid: pid_t, port: Int, dry_run: Bool }
        let marker = directory.appendingPathComponent("runtime.json")
        let cert = directory.appendingPathComponent("mitmproxy/mitmproxy-ca-cert.pem")
        func regular(_ file: URL, limit: Int64) -> Bool {
            var info = stat()
            return lstat(file.path, &info) == 0 && info.st_mode & S_IFMT == S_IFREG
                && info.st_uid == getuid() && info.st_size > 0 && info.st_size <= limit
        }
        guard pid > 1, regular(marker, limit: 4096),
              let data = try? Data(contentsOf: marker),
              let state = try? JSONDecoder().decode(Marker.self, from: data),
              state.pid == pid, state.port == 8081, state.dry_run == trial,
              regular(cert, limit: 65536), let pem = try? String(contentsOf: cert, encoding: .ascii),
              pem.hasPrefix("-----BEGIN CERTIFICATE-----"), pem.contains("-----END CERTIFICATE-----"),
              !pem.contains("PRIVATE KEY"), listening() else { return nil }
        return ["HTTP_PROXY": address, "HTTPS_PROXY": address, "NO_PROXY": exclusions,
                "CODEX_CA_CERTIFICATE": cert.path]
    }

    static func proxy(resources: URL, home: URL, temp: URL, trial: Bool, input: Pipe) -> Process {
        let process = Process()
        process.executableURL = resources.appendingPathComponent("python/bin/python3.12")
        process.arguments = ["-IB", resources.appendingPathComponent("scripts/standalone.py").path,
                             trial ? "--dry-run" : "--apply"]
        process.environment = ["CODEX_SLIM_DESKTOP": "1", "HOME": home.path,
                               "PATH": "/usr/bin:/bin", "TMPDIR": temp.path]
        process.standardInput = input
        process.standardOutput = FileHandle.nullDevice
        process.standardError = FileHandle.nullDevice
        return process
    }
}

final class PackagedSession {
    private let directory: URL
    private var lock: Int32 = -1
    private var child: Process?
    private var codex: NSRunningApplication?
    private var trial = true
    private var offered = false
    private var launching = false
    private var stopping = false
    private let input = Pipe()

    init(directory: URL) { self.directory = directory }
    deinit { if lock >= 0 { close(lock) } }

    func acquireLock(in temporaryDirectory: URL) -> Bool {
        let path = temporaryDirectory.appendingPathComponent("local.codex-slim.desktop.lock").path
        let fd = open(path, O_RDWR | O_CREAT | O_CLOEXEC | O_NOFOLLOW, 0o600)
        guard fd >= 0 else { return false }
        var info = stat()
        guard fstat(fd, &info) == 0, info.st_mode & S_IFMT == S_IFREG, info.st_uid == getuid(),
              flock(fd, LOCK_EX | LOCK_NB) == 0 else { close(fd); return false }
        lock = fd
        return true
    }

    @discardableResult
    private func ask(_ title: String, _ text: String, _ buttons: [String] = ["知道了"]) -> Int {
        NSApp.activate(ignoringOtherApps: true)
        let alert = NSAlert()
        alert.messageText = title
        alert.informativeText = text
        for button in buttons { alert.addButton(withTitle: button) }
        if let cancel = alert.buttons.first(where: { ["取消", "稍后", "退出"].contains($0.title) }) {
            cancel.keyEquivalent = "\u{1b}"
        }
        return alert.runModal().rawValue - NSApplication.ModalResponse.alertFirstButtonReturn.rawValue
    }

    private func noConflict() -> Bool {
        guard let system = CFNetworkCopySystemProxySettings()?.takeRetainedValue() as? [String: Any] else {
            ask("未能检查系统代理", "为避免绕过现有网络配置，暂不启动。")
            return false
        }
        if let reason = DesktopRoute.conflict(home: FileManager.default.homeDirectoryForCurrentUser,
                                              environment: ProcessInfo.processInfo.environment, system: system) {
            ask("已有网络配置", reason)
            return false
        }
        return true
    }

    func start() -> Bool {
        guard acquireLock(in: FileManager.default.temporaryDirectory) else {
            ask("无法启动第二个 Codex SlimBar", "请查看菜单栏中的 Codex SlimBar，或检查临时目录的访问权限。")
            return false
        }
        let choice = ask("如何使用 Codex SlimBar？", """
        试运行只估算，原图照常发送。开启精简后，请求满 5 MB 才处理。

        用户上传和工具返回各取最近 2 条带图消息，每条不限张数，更早的图片移除。

        每组图片之后有 0–3 条用户消息时发原图，4–6 条发缩略图，7 条起移除。模型看不到移除的图片。

        两种模式都会在本机解密目标站点的 HTTPS 请求，代理可见对话和登录凭据。不会安装系统证书。

        请先正常退出已打开的 Codex。仅从这里启动的 Codex 使用代理，子进程可能继承这些设置。
        """, ["试运行", "开启精简", "退出"])
        guard choice == 0 || choice == 1, noConflict() else { return false }
        trial = choice == 0
        guard !proxyListening() else {
            ask("本地端口 8081 已被占用", "请先确认占用程序的用途。Codex SlimBar 未接入或停止其他代理。")
            return false
        }
        guard let resources = Bundle.main.resourceURL else {
            ask("缺少应用资源", "请重新下载完整的 Codex SlimBar 应用。")
            return false
        }
        let fm = FileManager.default
        let process = DesktopRoute.proxy(resources: resources, home: fm.homeDirectoryForCurrentUser,
                                         temp: fm.temporaryDirectory, trial: trial, input: input)
        process.terminationHandler = { [weak self] _ in
            // TerminateLater runs a modal loop while waiting for the child.
            RunLoop.main.perform(inModes: [.common, .modalPanel]) { self?.childExited() }
        }
        do { try process.run() } catch {
            ask("无法启动内置代理", "请确认应用完整并移至「应用程序」文件夹后重试。")
            return false
        }
        child = process
        DispatchQueue.main.asyncAfter(deadline: .now() + 30) { [weak self] in
            guard let self, !self.offered, !self.stopping, self.child?.isRunning == true else { return }
            self.ask("本地代理启动超时", "请检查 8081 端口和独立目录权限，然后重新打开 Codex SlimBar。")
            NSApp.terminate(nil)
        }
        return true
    }

    func owns(_ value: Snapshot) -> Bool {
        guard let child, child.isRunning, !stopping else { return false }
        return value.processID == child.processIdentifier && value.dryRun == trial
    }

    func accept(_ value: Snapshot) -> Snapshot {
        // Do not display or offer control of a separately launched proxy.
        guard owns(value) else { return Snapshot() }
        if value.connected && !offered {
            offered = true
            DispatchQueue.main.async { [weak self] in
                guard let self, !self.stopping, self.child?.isRunning == true else { return }
                let title = value.paused ? "代理已就绪，精简已暂停" : (self.trial ? "试运行已就绪" : "精简已开启")
                let answer = self.ask(title, "请先退出已打开的 Codex，再从这里启动。稍后也可点菜单栏图标，选择「更多」中的「启动 Codex」。",
                                      ["启动 Codex", "稍后"])
                if answer == 0 { self.openCodex() }
            }
        }
        return value
    }

    func openCodex() {
        guard !launching, !stopping, noConflict() else { return }
        let workspace = NSWorkspace.shared
        let id = DesktopRoute.codexID
        guard let url = workspace.urlForApplication(withBundleIdentifier: id),
              Bundle(url: url)?.bundleIdentifier == id else {
            ask("未找到 Codex", "请先安装官方 Codex 桌面应用，然后从菜单栏再次选择「启动 Codex」。")
            return
        }
        guard offered, let child, child.isRunning,
              let env = DesktopRoute.environment(directory: directory, pid: child.processIdentifier,
                                                 trial: trial, listening: proxyListening),
              child.isRunning else {
            ask("本地代理尚未就绪", "未能确认本次代理和公有证书。请稍后重试，或重新打开 Codex SlimBar。")
            return
        }
        guard NSRunningApplication.runningApplications(withBundleIdentifier: id).isEmpty else {
            ask("请先退出 Codex", "请保存工作，按 ⌘Q 正常退出 Codex，再从菜单栏选择「启动 Codex」。")
            return
        }
        let config = NSWorkspace.OpenConfiguration()
        config.createsNewApplicationInstance = false
        config.environment = env
        launching = true
        workspace.openApplication(at: url, configuration: config) { [weak self] app, _ in
            DispatchQueue.main.async {
                guard let self else { return }
                self.launching = false
                guard let app, app.bundleIdentifier == id else {
                    self.ask("Codex 启动失败", "请确认 Codex 可正常打开，然后退出并从菜单栏重试。")
                    return
                }
                self.codex = app
            }
        }
    }

    func changeMode() {
        if ask("切换模式需要重新打开", "先正常退出 Codex，再退出并重新打开 Codex SlimBar，选择需要的模式。", ["取消", "退出 Codex SlimBar"]) == 1 {
            NSApp.terminate(nil)
        }
    }

    private func childExited() {
        child = nil
        if stopping { NSApp.reply(toApplicationShouldTerminate: true); return }
        if launching || codex?.isTerminated == false {
            ask("本地代理已停止", "Codex 可能无法连接。请保存工作，按 ⌘Q 退出 Codex，再从「应用程序」正常打开以恢复原连接。")
        } else {
            ask("本地代理意外退出", "请检查 8081 端口是否被占用，以及 ~/.local/state/codex-slim 目录的访问权限，然后重新打开 Codex SlimBar。")
        }
        NSApp.terminate(nil)
    }

    func shouldQuit() -> NSApplication.TerminateReply {
        guard let child, child.isRunning else { return .terminateNow }
        if launching {
            ask("Codex 正在启动", "请等待启动完成再退出。")
            return .terminateCancel
        }
        if codex?.isTerminated == false && ask("Codex 仍在使用代理", "现在退出会中断连接。建议先按 ⌘Q 正常退出 Codex。若继续退出，请重新打开 Codex 以恢复连接。", ["取消", "仍然退出"]) != 1 {
            return .terminateCancel
        }
        stopping = true
        child.terminate()
        // Bound shutdown only for a hung process still parented by this app.
        DispatchQueue.main.asyncAfter(deadline: .now() + 4) {
            var info = proc_bsdinfo()
            let size = Int32(MemoryLayout<proc_bsdinfo>.size)
            let pid = child.processIdentifier
            if child.isRunning, pid > 1, proc_pidinfo(pid, PROC_PIDTBSDINFO, 0, &info, size) == size,
               info.pbi_ppid == getpid() { kill(pid, SIGKILL) }
        }
        return .terminateLater
    }
}
#endif
