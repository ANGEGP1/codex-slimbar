import Cocoa

// Standalone builds share only the foreground launcher's isolated state directory.
#if MANAGED
let managed = true
let base = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent(".codex-slim")
#else
let managed = false
let base = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent(".local/state/codex-slim")
#endif

func codexIsOpen() -> Bool {
    !NSRunningApplication.runningApplications(withBundleIdentifier: "com.openai.codex").isEmpty
}

final class AppDelegate: NSObject, NSApplicationDelegate {
    #if PACKAGED
    private let session = PackagedSession(directory: base)

    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        session.shouldQuit()
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        if item != nil && !popup.isShown && sender.modalWindow == nil { showPanel() }
        return false
    }

    @objc private func launchCodex() {
        popup.performClose(nil)
        session.openCodex()
    }

    @objc private func switchMode() {
        popup.performClose(nil)
        session.changeMode()
    }
    #endif

    private let io = DispatchQueue(label: "local.codex-slim.bar.read", qos: .utility)
    private let monitor = Monitor(base, standalone: !managed)
    private let panel = SlimPanel()
    private let popup = NSPopover()
    private var item: NSStatusItem!
    private var latest = Snapshot()
    private var reading = false
    private var pending: ChangeWatcher.Change?
    private var expiry: Timer?
    private lazy var changes = ChangeWatcher(directory: base, standalone: !managed) { [weak self] in
        self?.refresh($0)
    }
    private var lastCondition: Condition?
    private var revision = 0
    private var hidden = false
    private var large: Bool { UserDefaults.standard.bool(forKey: "largeText") }

    func applicationDidFinishLaunching(_ notification: Notification) {
        #if PACKAGED
        guard session.start() else {
            NSApp.terminate(nil)
            return
        }
        #endif
        guard !managed || codexIsOpen() else {
            NSApp.terminate(nil)
            return
        }
        UserDefaults.standard.register(defaults: ["showAmount": true])
        item = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        guard let b = item.button else {
            NSApp.terminate(nil)
            return
        }
        b.font = .monospacedDigitSystemFont(ofSize: 13, weight: .semibold)
        b.target = self
        b.action = #selector(showPanel)
        b.sendAction(on: [.leftMouseUp, .rightMouseUp])
        let controller = NSViewController()
        controller.view = panel
        popup.contentViewController = controller
        popup.behavior = .transient
        popup.animates = false
        panel.detail.target = self
        panel.detail.action = #selector(toggleDetails)
        panel.pause.target = self
        panel.pause.action = #selector(changePause)
        panel.more.target = self
        panel.more.action = #selector(showOptions(_:))
        changes.start()
        NSWorkspace.shared.notificationCenter.addObserver(
            self, selector: #selector(appExited(_:)), name: NSWorkspace.didTerminateApplicationNotification, object: nil)
        NSWorkspace.shared.notificationCenter.addObserver(
            self, selector: #selector(clockChanged(_:)), name: NSWorkspace.didWakeNotification, object: nil)
        NotificationCenter.default.addObserver(
            self, selector: #selector(clockChanged(_:)), name: .NSCalendarDayChanged, object: nil)
        updateStatus()
        refresh()
    }

    @objc private func appExited(_ notification: Notification) {
        guard managed, let app = notification.userInfo?[NSWorkspace.applicationUserInfoKey] as? NSRunningApplication,
              app.bundleIdentifier == "com.openai.codex", !codexIsOpen() else { return }
        NSApp.terminate(nil)
    }

    @objc private func clockChanged(_ notification: Notification) { refresh() }

    private func scheduleExpiry() {
        let next = latest.nextStatusCheck
        guard expiry?.fireDate != next else { return }
        expiry?.invalidate()
        expiry = nil
        guard let next else { return }
        let timer = Timer(fire: next, interval: 0, repeats: false) { [weak self] _ in
            self?.expiry = nil
            self?.refresh()
        }
        expiry = timer
        RunLoop.main.add(timer, forMode: .common)
    }

    private func refresh(_ change: ChangeWatcher.Change = .all) {
        guard !hidden else { return }
        guard !reading else {
            if pending != .all { pending = change }
            return
        }
        reading = true
        let expectedRevision = revision
        let reader = monitor
        let previous = change == .events ? latest : nil
        io.async { [weak self] in
            let result = reader.read(updating: previous)
            DispatchQueue.main.async {
                guard let self, !self.hidden else { return }
                self.reading = false
                let pending = self.pending
                self.pending = nil
                if self.revision == expectedRevision {
                    #if PACKAGED
                    let next = self.session.accept(result)
                    #else
                    let next = result
                    #endif
                    let changed = next.hasDisplayChange(from: self.latest)
                    let detailsChanged = self.popup.isShown && self.panel.expanded
                        && next.healthText != self.latest.healthText
                    self.latest = next
                    self.changes.observeProcess(next.processID)
                    self.scheduleExpiry()
                    if changed { self.updateStatus() }
                    if self.popup.isShown && (changed || detailsChanged) { self.render() }
                }
                // A second write during a read must never be lost.
                if self.revision != expectedRevision { self.refresh() }
                else if let pending { self.refresh(pending) }
            }
        }
    }

    private func updateStatus() {
        guard let b = item.button else { return }
        let s = latest
        let c = s.condition
        if b.title != s.barText || lastCondition != c {
            lastCondition = c
            b.title = s.barText
            let color: NSColor = c == .ready ? .systemGreen : c.tint
            let config = NSImage.SymbolConfiguration(pointSize: 9, weight: .medium)
                .applying(.init(paletteColors: [color]))
            let symbol = c == .ready ? "circle.fill" : c.symbol
            b.image = NSImage(systemSymbolName: symbol, accessibilityDescription: nil)?
                .withSymbolConfiguration(config)
            b.imagePosition = .imageLeading
        }
        var tip = "Codex SlimBar · " + c.title
        if s.hasData { tip += "\n今日少传 " + compactVolume(s.usage.today.before - s.usage.today.after) }
        if s.loaded {
            let last = s.savingSummary
            tip += "\n" + last.title + "  " + last.value
            if let note = last.note { tip += "\n" + note }
        }
        if let note = s.issue { tip += "\n" + note }
        b.toolTip = tip
        b.setAccessibilityLabel(tip)
    }

    private func render() {
        // Keep the published snapshot intact for the next state comparison.
        var visible = latest
        visible.now = Date()
        let size = panel.render(visible, large: large)
        if popup.contentSize != size { popup.contentSize = size }
    }

    @objc private func showPanel() {
        guard let b = item.button else { return }
        if NSApp.currentEvent?.type == .rightMouseUp
            || NSApp.currentEvent?.modifierFlags.contains(.control) == true
        {
            popup.performClose(nil)
            showOptions(b)
            return
        }
        if popup.isShown {
            popup.performClose(nil)
            return
        }
        render()
        popup.show(relativeTo: b.bounds, of: b, preferredEdge: .minY)
        popup.contentViewController?.view.window?.makeKey()
        refresh()
    }

    @objc private func toggleDetails() {
        panel.expanded.toggle()
        render()
    }

    @objc private func showOptions(_ source: NSButton) {
        let menu = NSMenu()
        func option(_ title: String, _ action: Selector, checked: Bool = false) {
            let row = menu.addItem(withTitle: title, action: action, keyEquivalent: "")
            row.target = self
            row.state = checked ? .on : .off
        }
        let amount = UserDefaults.standard.bool(forKey: "showAmount")
        #if PACKAGED
        option("启动 Codex", #selector(launchCodex))
        option("切换模式…", #selector(switchMode))
        menu.addItem(.separator())
        #endif
        option("显示今日节省比例", #selector(usePercent), checked: !amount)
        option("显示今日节省流量", #selector(useAmount), checked: amount)
        option("放大面板文字", #selector(changeSize), checked: large)
        menu.addItem(.separator())
        #if PACKAGED
        option("退出 Codex SlimBar", #selector(hideBar))
        #else
        if managed {
            option("重启代理…", #selector(restartProxy))
            option("隐藏至下次启动 Codex", #selector(hideBar))
        } else {
            option("退出菜单栏", #selector(hideBar))
        }
        #endif
        menu.popUp(
            positioning: nil, at: NSPoint(x: 0, y: source.isFlipped ? source.bounds.height : 0), in: source)
    }

    @objc private func useAmount() { setAmount(true) }
    @objc private func usePercent() { setAmount(false) }
    private func setAmount(_ amount: Bool) {
        UserDefaults.standard.set(amount, forKey: "showAmount")
        updateStatus()
    }
    @objc private func changeSize() {
        UserDefaults.standard.set(!large, forKey: "largeText")
        render()
    }

    private func message(_ title: String, _ text: String) {
        popup.performClose(nil)
        let a = NSAlert()
        a.messageText = title
        a.informativeText = text
        a.addButton(withTitle: "知道了")
        a.runModal()
    }

    @objc private func changePause() {
        #if PACKAGED
        guard session.owns(latest) else { refresh(); return }
        #endif
        guard latest.canTogglePause else { return }
        let file = base.appendingPathComponent("PAUSE")
        // Do not invert a change made after the last observed state.
        guard FileManager.default.fileExists(atPath: file.path) == latest.paused else {
            refresh()
            return
        }
        do {
            if latest.paused {
                try removePauseMarker(file)
            } else {
                try Data().write(to: file, options: .withoutOverwriting)
            }
            revision += 1
            latest.paused.toggle()
            latest.automatic = false
            updateStatus()
            render()
            refresh()
        } catch {
            message("未能更改精简状态", error.localizedDescription)
            refresh()
        }
    }

    @objc private func restartProxy() {
        guard managed else { return }
        popup.performClose(nil)
        let a = NSAlert()
        a.messageText = "要重启本地代理吗？"
        a.informativeText = "正在发送的请求可能中断。建议等当前任务结束后再重启。"
        a.addButton(withTitle: "取消")
        a.addButton(withTitle: "重启代理")
        guard a.runModal() == .alertSecondButtonReturn else { return }
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/bin/launchctl")
        p.arguments = ["kickstart", "-k", "gui/\(getuid())/local.codex-slim.proxy"]
        p.terminationHandler = { [weak self] proc in
            let status = proc.terminationStatus
            DispatchQueue.main.async {
                if status != 0 { self?.message("代理重启失败", "launchctl 返回 \(status)，请检查代理服务。") }
                self?.refresh()
            }
        }
        do { try p.run() } catch { message("代理重启失败", error.localizedDescription) }
    }

    // A managed launcher may reopen a terminated app, so just hide its item.
    @objc private func hideBar() {
        if !managed { NSApp.terminate(nil); return }
        popup.performClose(nil)
        changes.stop()
        expiry?.invalidate()
        expiry = nil
        hidden = true
        item.isVisible = false
    }
}

let app = NSApplication.shared
app.setActivationPolicy(.accessory)
let delegate = AppDelegate()
app.delegate = delegate
app.run()
