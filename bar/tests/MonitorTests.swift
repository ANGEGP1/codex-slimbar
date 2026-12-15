import Foundation

@main struct MonitorTests {
    static func main() throws {
        let fm = FileManager.default
        let d = fm.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? fm.removeItem(at: d) }
        for f in ["state", "logs"] {
            try fm.createDirectory(at: d.appendingPathComponent(f), withIntermediateDirectories: true)
        }
        func write(_ s: String, _ file: String) throws {
            try s.write(to: d.appendingPathComponent(file), atomically: true, encoding: .utf8)
        }
        let plist = d.appendingPathComponent("agent.plist")
        let config = ["EnvironmentVariables": ["SLIM_MODE":"recent", "SLIM_MIN_BYTES":"5000000"]]
        try PropertyListEncoder().encode(config).write(to: plist)
        let m = Monitor(d, launchAgent: plist)
        let local = Monitor(d, standalone: true)
        let notStarted = local.read(probe: { fatalError("An unrelated listener must not count as this proxy") })
        precondition(notStarted.condition == .inactive && !notStarted.canTogglePause)
        let pause = d.appendingPathComponent("PAUSE")
        try write("", "PAUSE")
        let stoppedPaused = local.read(probe: { false })
        precondition(stoppedPaused.condition == .inactive && !stoppedPaused.canTogglePause)
        let pid = ProcessInfo.processInfo.processIdentifier
        func runtime(_ dry: Bool, _ port: Int = 8081) throws {
            try write(#"{"pid":\#(pid),"port":\#(port),"dry_run":\#(dry),"min_bytes":5000000}"#, "runtime.json")
        }
        try write(#"{"pid":\#(pid),"port":8081,"dry_run":false,"min_bytes":5000000,"route":"socks","route_error":74}"#, "runtime.json")
        let unreachable = local.read(probe: { true })
        precondition(unreachable.mode == "系统 SOCKS5 代理" && unreachable.condition == .warning)
        precondition(unreachable.issue?.contains("无响应") == true)
        try write(#"{"pid":\#(pid),"port":8081,"dry_run":false,"min_bytes":5000000,"route":"http"}"#, "runtime.json")
        let usingHTTP = local.read(probe: { true })
        precondition(usingHTTP.mode == "系统 HTTP 代理" && usingHTTP.routeError == nil)
        try runtime(true)
        let trial = local.read(probe: { true })
        precondition(trial.processID == pid && trial.condition == .dryRun && trial.barText == "试运行")
        precondition(trial.paused && !trial.canTogglePause && trial.policyText == nil)
        precondition(trial.issue == "试运行只做估算，原始请求照常发送。")
        try runtime(false)
        let resumed = local.read(probe: { true })
        precondition(resumed.condition == .paused && resumed.canTogglePause && fm.fileExists(atPath: pause.path))
        try fm.removeItem(at: pause)
        let freshLocal = local.read(probe: { true })
        precondition(freshLocal.condition == .idle && freshLocal.nextStatusCheck == nil)
        precondition(freshLocal.healthText == "本地端口可连接" && freshLocal.threshold == 5_000_000)
        precondition(freshLocal.policyText == "满 5 MB · 用户上传和工具返回各限最近 2 组")
        precondition(freshLocal.savingSummary.note == freshLocal.policyText)
        precondition(Snapshot.policyDetails.contains("0–3 条原图 · 4–6 条缩略图 · 7 条起移除"))
        precondition(freshLocal.hasDisplayChange(from: trial) && freshLocal.canTogglePause)
        let start = Date()
        let timeout = local.read(now: start, probe: { false })
        let deadline = start.addingTimeInterval(1)
        precondition(timeout.condition == .stopped && timeout.nextStatusCheck == deadline)
        let pending = local.read(now: start.addingTimeInterval(0.1), updating: timeout, probe: { false })
        precondition(pending.nextStatusCheck == deadline)
        let exhausted = local.read(now: deadline, probe: { false })
        precondition(exhausted.condition == .stopped && exhausted.nextStatusCheck == nil)
        let recovered = local.read(now: deadline, updating: exhausted, probe: { true })
        precondition(recovered.condition == .idle && recovered.nextStatusCheck == nil)
        let again = local.read(now: deadline, probe: { false })
        precondition(again.nextStatusCheck == deadline.addingTimeInterval(1))
        precondition(local.read(now: deadline.addingTimeInterval(1), probe: { true }).condition == .idle)
        try fm.setAttributes([.modificationDate: Date(timeIntervalSince1970: 1)],
                             ofItemAtPath: d.appendingPathComponent("runtime.json").path)
        precondition(local.read(probe: { fatalError("Reused PID") }).condition == .inactive)
        try runtime(false, 9999)
        precondition(local.read(probe: { true }).condition == .inactive)
        try write("{}", "runtime.json")
        precondition(local.read(probe: { true }).condition == .inactive)
        try write(#"{"pid":2147483647,"port":8081,"dry_run":false,"min_bytes":5000000}"#, "runtime.json")
        precondition(local.read(probe: { true }).condition == .inactive)
        try fm.removeItem(at: d.appendingPathComponent("runtime.json"))
        precondition(local.read(probe: { true }).condition == .inactive)
        let h = Health(ts: "2026-12-14T16:20:06+0800", status: "OK")
        guard let t = h.date else { fatalError("invalid health timezone") }
        func read(_ delta: Double = 0) -> Snapshot {
            m.read(now: t.addingTimeInterval(delta), probe: { true })
        }
        try write("upstream 1234", "state/proxy.mode")
        precondition(read().condition == .warning)
        try write(
            #"{"ts":"2026-12-14T16:20:06+0800","status":"OK","port":"UP","pause":false}"#, "state/health.json")
        precondition(read().condition == .idle && read().mode == "上游代理")
        let idle = read()
        precondition(idle.nextStatusCheck == t.addingTimeInterval(181))
        let expired = read(181)
        precondition(expired.condition == .warning && expired.nextStatusCheck == nil)
        precondition(expired.hasDisplayChange(from: idle))
        try write("{", "state/health.json")
        precondition(read(10).condition == .idle)
        let row = #"{"event":"ws-rewrite","t":\#(t.timeIntervalSince1970),"wire_before":10,"wire_after":3}"#
        try write(row + "\n", "logs/events.jsonl")
        precondition(read(10).condition == .ready && read(10).pct == 70)
        try runtime(false)
        let current = local.read(now: t, updating: freshLocal, probe: { fatalError("Unexpected log probe") })
        precondition(current.condition == .ready && current.usage.today.count == 1)
        precondition(current.savingSummary.note == "旧规则")
        try runtime(true)
        let historical = local.read(now: t, probe: { true })
        precondition(historical.usage.today.count == 1 && historical.condition == .dryRun)
        var dryConfig = config
        dryConfig["EnvironmentVariables"]?["SLIM_DRY_RUN"] = "1"
        try PropertyListEncoder().encode(dryConfig).write(to: plist)
        precondition(read(10).condition == .dryRun)
        try PropertyListEncoder().encode(config).write(to: plist)
        var probes = 0
        func event(_ old: Snapshot) -> Snapshot {
            m.read(now: t.addingTimeInterval(10), updating: old, probe: {
                probes += 1
                return true
            })
        }
        let saved = event(idle)
        precondition(saved.hasDisplayChange(from: idle) && saved.condition == .ready)
        try write(row + "\n" + #"{"event":"skip","t":\#(t.timeIntervalSince1970+1)}"# + "\n", "logs/events.jsonl")
        let skip = event(saved)
        precondition(!skip.hasDisplayChange(from: saved) && probes == 0)
        try write(
            row + "\n" + #"{"event":"fallback","t":\#(t.timeIntervalSince1970+1)}"# + "\n", "logs/events.jsonl"
        )
        precondition(read(10).condition == .warning)
        try write("", "PAUSE")
        precondition(read().condition == .paused && !read().automatic)
        try write("healthcheck\n", "state/pause.by")
        precondition(read().automatic && read().canTogglePause)
        let stopped = m.read(now: t, probe: { false })
        precondition(stopped.condition == .stopped && !stopped.canTogglePause)
        let marker = d.appendingPathComponent("PAUSE")
        try removePauseMarker(marker)
        precondition(!fm.fileExists(atPath: marker.path))
        try fm.createDirectory(at: marker, withIntermediateDirectories: false)
        try write("keep", "PAUSE/untouched")
        do { try removePauseMarker(marker); fatalError("Removed PAUSE directory") } catch {}
        precondition(fm.fileExists(atPath: marker.appendingPathComponent("untouched").path))
        try fm.moveItem(at: marker, to: d.appendingPathComponent("preserved"))
        try fm.createSymbolicLink(at: marker, withDestinationURL: plist)
        do { try removePauseMarker(marker); fatalError("Removed PAUSE symlink") } catch {}
        precondition(fm.fileExists(atPath: marker.path) && fm.fileExists(atPath: plist.path))
        try fm.removeItem(at: marker)
        try write(
            #"{"ts":"2026-12-14T16:20:06+0800","status":"DEGRADED","action":"restart-failed"}"#,
            "state/health.json")
        precondition(read().condition == .warning && read().healthText.contains("已降级"))
        precondition(ago(t, t.addingTimeInterval(15)) == "15 秒前")
        precondition(ago(nil, t) == "暂无记录" && volume(1_250_000_000) == "1.25 GB")
        precondition(countText(12600) == "12,600")
        precondition(read().threshold == 5_000_000)
        precondition(compactVolume(409_000_000) == "409 MB")
        precondition(compactVolume(10_000) == "10 KB")
        var snap = Snapshot()
        snap.loaded = true
        snap.connected = true
        snap.now = t
        snap.threshold = 5_000_000
        snap.usage.readable = true
        snap.checkedAt = t
        snap.health = h
        let initial = snap
        snap.now = t.addingTimeInterval(60)
        snap.checkedAt = snap.now
        precondition(!snap.hasDisplayChange(from: initial))
        precondition(snap.healthText != initial.healthText)
        precondition(snap.nextStatusCheck == t.addingTimeInterval(241))
        var recovering = snap
        recovering.usage.lastFailure = t
        recovering.now = t.addingTimeInterval(240)
        recovering.checkedAt = recovering.now
        precondition(recovering.nextStatusCheck == t.addingTimeInterval(301))
        recovering.now = t.addingTimeInterval(301)
        precondition(recovering.condition == .idle && recovering.nextStatusCheck == t.addingTimeInterval(421))
        snap.usage.last = RewriteInfo(date: t.addingTimeInterval(0.04), before: 8_200_000, after: 1_100_000,
            full: 5, thumbs: 3, placeholders: 0, ms: 40, transport: "WebSocket", removed: 13)
        precondition(snap.hasDisplayChange(from: initial))
        precondition(snap.savingSummary.value == "8.2 MB → 1.1 MB")
        precondition(snap.savingSummary.note == "原图 5 张 · 缩略图 3 张 · 移除 13 张")
        let old = snap
        snap.paused = true
        precondition(snap.policyText == nil && snap.savingSummary.note == old.savingSummary.note)
        precondition(snap.hasDisplayChange(from: old))
        snap = old
        snap.connected = false
        precondition(snap.policyText == nil)
        precondition(snap.hasDisplayChange(from: old))
        print("Health, pause, failures, timing and formatting tests passed.")
    }
}
