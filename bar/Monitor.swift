import Darwin
import Foundation

// Only reads aggregate counters and health metadata. Called on one serial I/O queue.
struct Health: Decodable {
    var ts: String
    var status: String
    var stale: String?
    var env: String?
    var events_err: Int?
    var action: String?

    var date: Date? {
        let f = ISO8601DateFormatter()
        f.formatOptions = [.withFullDate, .withTime, .withTimeZone, .withColonSeparatorInTime]
        return f.date(from: ts)
    }
}

enum Condition {
    case ready, idle, paused, warning, stopped, loading, inactive, dryRun
    var title: String {
        switch self {
        case .ready: return "运行中"
        case .idle: return "待命"
        case .paused: return "已暂停"
        case .warning: return "需要检查"
        case .stopped: return "未连接"
        case .loading: return "正在检查"
        case .inactive: return "未启动"
        case .dryRun: return "试运行"
        }
    }
}

struct Snapshot {
    var now = Date()
    var usage = UsageSnapshot()
    var health: Health?
    var checkedAt: Date?
    var mode = "未知"
    var connected = false
    var paused = false
    var automatic = false
    var loaded = false
    var threshold: Int64?
    var standalone = false
    var processID: pid_t?
    var dryRun = false
    var retryConnectionAt: Date?
    var routeError: Int?

    static func routeProblem(_ code: Int) -> String? {
        switch code {
        case 70: return "无法确认系统代理路径。请检查当前网络接口的代理类型、地址和端口。"
        case 71: return "自动代理规则（PAC）无法解析或超时。请确认自动代理服务已启动，再重新打开 SlimBar。"
        case 72: return "上游代理需要认证或协议不匹配。当前支持免认证的 HTTP CONNECT 和 SOCKS5。"
        case 73: return "上游代理指回了 SlimBar 的 8081 端口。请勿把 SlimBar 设为系统代理。"
        case 74: return "系统指定的代理无响应或拒绝连接。请确认速云等代理已启动，端口可用。"
        case 75: return "系统选择的直连路径未能连接。请确认网络和系统代理设置。"
        default: return nil
        }
    }

    var canTogglePause: Bool { loaded && connected && !dryRun && (!standalone || processID != nil) }

    var fresh: Bool {
        guard let date = checkedAt else { return false }
        return (-30...180).contains(now.timeIntervalSince(date))
    }

    // A stopped health checker emits no file notifications. Schedule only
    // the next transition, with a one-second margin for inclusive cutoffs.
    var nextStatusCheck: Date? {
        var deadline = retryConnectionAt
        if fresh, let checkedAt { deadline = min(deadline ?? .distantFuture, checkedAt.addingTimeInterval(181)) }
        if let failure = usage.lastFailure, failure > (usage.last?.date ?? .distantPast),
            (0...300).contains(now.timeIntervalSince(failure)) {
            deadline = min(deadline ?? .distantFuture, failure.addingTimeInterval(301))
        }
        return deadline
    }
    var issue: String? {
        if !loaded { return nil }
        if standalone && processID == nil { return "请先启动前台代理。" }
        if !connected { return "本地代理端口未响应。请检查代理是否正在运行。" }
        if let routeError, let reason = Self.routeProblem(routeError) { return reason }
        if dryRun { return "试运行只做估算，原始请求照常发送。" }
        if paused { return automatic ? "健康检查已暂停精简，恢复正常后将自动开启。" : "代理仍在转发请求，图片保持原样。" }
        if !standalone {
            guard let h = health, fresh else {
                return checkedAt == nil ? "暂时读不到健康检查结果。" : "健康检查已超过 3 分钟未更新。"
            }
            if !["OK", "RECOVERED"].contains(h.status) {
                if h.stale == "silent" { return "代理近期没有活动，请检查连接。" }
                if h.action?.hasPrefix("env") == true { return "Codex 代理环境配置需要检查。" }
                if h.action == "restart-failed" { return "代理自动重启失败，请检查连接。" }
                return "代理检查未通过，请查看详情。"
            }
        }
        if !usage.readable { return "统计日志读取不完整，暂时无法确认节省量。" }
        if let f = usage.lastFailure, f > (usage.last?.date ?? .distantPast),
            (0...300).contains(now.timeIntervalSince(f))
        {
            return "上次精简失败，请求已原样发送。"
        }
        return nil
    }
    var condition: Condition {
        if !loaded { return .loading }
        if standalone && processID == nil { return .inactive }
        if !connected { return .stopped }
        if routeError != nil { return .warning }
        if dryRun { return .dryRun }
        if paused { return .paused }
        if issue != nil { return .warning }
        if usage.today.count > 0 { return .ready }
        return .idle
    }
    var hasData: Bool { loaded && usage.readable }
    var pct: Double {
        let t = usage.today
        return t.before == 0 ? 0 : 100 * Double(t.before - t.after) / Double(t.before)
    }
    var rateText: String {
        if pct >= 99.95 && pct < 100 { return ">99.9%" }
        if pct > 0 && pct < 0.05 { return "<0.1%" }
        return String(format: "%.1f%%", pct)
    }
    var barText: String {
        switch condition {
        case .ready:
            let d = usage.today
            if d.count == 0 { return "运行中" }
            let amount = UserDefaults.standard.bool(forKey: "showAmount")
            let value = amount ? compactVolume(d.before - d.after)
                : (pct >= 99.5 || pct < 0.5 ? rateText : String(format: "%.0f%%", pct))
            return "今日省 " + value
        case .warning: return "需检查"
        case .loading: return "检查中"
        default: return condition.title
        }
    }
    var policyText: String? {
        guard connected, !paused, !dryRun, let threshold else { return nil }
        return "满 " + compactVolume(threshold) + " · 用户上传和工具返回各限最近 2 组"
    }
    static let policyDetails = [
        "每条带图消息算一组，组内不限张数",
        "更早的组移除，其余按后续用户消息数处理",
        "0–3 条原图 · 4–6 条缩略图 · 7 条起移除",
    ]
    var savingSummary: (title: String, value: String, note: String?) {
        guard let last = usage.last else {
            return ("上次精简", loaded ? "暂无记录" : "读取中", policyText)
        }
        let df = DateFormatter()
        df.locale = Locale(identifier: "zh_CN")
        df.dateFormat = Calendar.current.isDate(last.date, inSameDayAs: now) ? "HH:mm" : "M/d HH:mm"
        let note = last.removed.map { removed in
            "原图 \(countText(Int64(last.full))) 张 · 缩略图 \(countText(Int64(last.thumbs))) 张 · 移除 \(countText(Int64(removed))) 张"
        }
        return ("上次精简 · " + df.string(from: last.date),
                compactVolume(last.before) + " → " + compactVolume(last.after), note ?? "旧规则")
    }

    func hasDisplayChange(from previous: Snapshot) -> Bool {
        // Ignore healthcheck timestamp churn and log events that saved no bytes.
        // The latest timestamp remains available when the panel is opened.
        usage != previous.usage || condition != previous.condition || issue != previous.issue
            || threshold != previous.threshold || mode != previous.mode || dryRun != previous.dryRun
            || paused != previous.paused || automatic != previous.automatic
            || !Calendar.current.isDate(now, inSameDayAs: previous.now)
    }

    var healthText: String {
        if standalone && processID == nil { return "前台代理未运行" }
        if standalone { return connected ? "本地端口可连接" : "本地端口未响应" }
        guard let h = health, let date = checkedAt else { return "暂无记录" }
        let name = ["OK": "正常", "RECOVERED": "已恢复", "FAIL": "未通过", "DEGRADED": "已降级"][h.status] ?? "未知"
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "zh_CN")
        formatter.dateFormat = "HH:mm"
        return formatter.string(from: date) + " · " + (fresh ? name : "已过期")
    }
}

func volume(_ bytes: Int64) -> String {
    let b = Double(bytes)
    if bytes >= 1_000_000_000 { return String(format: "%.2f GB", b / 1e9) }
    if bytes >= 1_000_000 { return String(format: "%.1f MB", b / 1e6) }
    if bytes >= 1000 { return String(format: "%.1f KB", b / 1e3) }
    return bytes == 0 ? "0 MB" : "\(bytes) B"
}

func compactVolume(_ bytes: Int64) -> String {
    volume(bytes).replacingOccurrences(of: #"\.0+ "#, with: " ", options: .regularExpression)
}

func countText(_ n: Int64) -> String {
    n.formatted(.number.locale(Locale(identifier: "en_US")))
}

func ago(_ date: Date?, _ now: Date) -> String {
    guard let d = date else { return "暂无记录" }
    let secs = max(0, Int(now.timeIntervalSince(d)))
    if secs < 5 { return "刚刚" }
    if secs < 60 { return "\(secs) 秒前" }
    if secs < 3600 { return "\(secs / 60) 分钟前" }
    let df = DateFormatter()
    df.locale = Locale(identifier: "zh_CN")
    let cal = Calendar.current
    if cal.isDate(d, inSameDayAs: now) {
        df.dateFormat = "今天 HH:mm"
    } else if let y = cal.date(byAdding: .day, value: -1, to: now), cal.isDate(d, inSameDayAs: y) {
        df.dateFormat = "昨天 HH:mm"
    } else {
        df.dateFormat = "M 月 d 日 HH:mm"
    }
    return df.string(from: d)
}

// Bound the loopback probe even if a listener has stopped accepting connections.
func proxyListening() -> Bool {
    let fd = socket(AF_INET, SOCK_STREAM, 0)
    guard fd >= 0 else { return false }
    defer { close(fd) }
    guard fcntl(fd, F_SETFL, O_NONBLOCK) != -1 else { return false }
    var a = sockaddr_in()
    a.sin_len = UInt8(MemoryLayout<sockaddr_in>.size)
    a.sin_family = sa_family_t(AF_INET)
    a.sin_port = UInt16(8081).bigEndian
    a.sin_addr.s_addr = inet_addr("127.0.0.1")
    let rc = withUnsafePointer(to: &a) { pointer in
        pointer.withMemoryRebound(to: sockaddr.self, capacity: 1) {
            connect(fd, $0, socklen_t(MemoryLayout<sockaddr_in>.size))
        }
    }
    if rc == 0 { return true }
    guard errno == EINPROGRESS else { return false }
    var event = pollfd(fd: fd, events: Int16(POLLOUT), revents: 0)
    guard poll(&event, 1, 200) > 0 else { return false }
    var error: Int32 = 0
    var len = socklen_t(MemoryLayout.size(ofValue: error))
    return getsockopt(fd, SOL_SOCKET, SO_ERROR, &error, &len) == 0 && error == 0
}

// A user-created folder named PAUSE must never be recursively deleted.
func removePauseMarker(_ file: URL) throws {
    var info = stat()
    guard lstat(file.path, &info) == 0 else {
        throw NSError(domain: NSPOSIXErrorDomain, code: Int(errno))
    }
    guard info.st_mode & S_IFMT == S_IFREG, info.st_uid == getuid() else {
        throw NSError(domain: NSPOSIXErrorDomain, code: Int(EPERM),
                      userInfo: [NSLocalizedDescriptionKey: "请检查 PAUSE 标记。只能移除当前用户的普通文件。"])
    }
    guard unlink(file.path) == 0 else {
        throw NSError(domain: NSPOSIXErrorDomain, code: Int(errno))
    }
}

final class Monitor {
    private struct Runtime: Decodable {
        let pid: pid_t
        let port: Int
        let dry_run: Bool
        let min_bytes: Int64
        let route: String?
        let route_error: Int?

        // A crashed launcher may leave a marker on disk. Ignore zombies and
        // processes started after that marker, even if the PID was reused.
        func isRunning(at modified: Date) -> Bool {
            guard pid > 1, port == 8081, min_bytes > 0 else { return false }
            var info = proc_bsdinfo()
            let size = Int32(MemoryLayout<proc_bsdinfo>.size)
            return proc_pidinfo(pid, PROC_PIDTBSDINFO, 0, &info, size) == size
                && info.pbi_status != SZOMB && info.pbi_uid == getuid()
                && Double(info.pbi_start_tvsec) <= modified.timeIntervalSince1970
        }
    }
    let directory: URL
    private let stats: StatsReader
    private let launchAgent: URL
    private var earlier: Health?
    private let standalone: Bool
    private var retry: (pid: pid_t, date: Date)?
    init(_ directory: URL, launchAgent: URL? = nil, standalone: Bool = false) {
        self.standalone = standalone
        self.directory = directory
        self.stats = StatsReader(directory: directory)
        self.launchAgent = launchAgent ?? directory.deletingLastPathComponent()
            .appendingPathComponent("Library/LaunchAgents/local.codex-slim.proxy.plist")
    }

    func read(now: Date = Date(), updating previous: Snapshot? = nil, probe: () -> Bool = proxyListening) -> Snapshot {
        // Reuse a healthy connection on log appends, but never cache a failed probe.
        if var snapshot = previous, snapshot.loaded, snapshot.connected {
            snapshot.now = now
            snapshot.usage = stats.load(now: now, eventsOnly: true)
            return snapshot
        }
        func text(_ file: String) -> String? {
            try? String(contentsOf: directory.appendingPathComponent(file), encoding: .utf8)
        }
        var snapshot = Snapshot()
        snapshot.now = now
        snapshot.paused = FileManager.default.fileExists(
            atPath: directory.appendingPathComponent("PAUSE").path)
        if standalone {
            snapshot.standalone = true
            snapshot.mode = "前台"
            // A listener on 8081 by itself isn't evidence of a running launcher.
            let marker = directory.appendingPathComponent("runtime.json")
            if let attrs = try? FileManager.default.attributesOfItem(atPath: marker.path),
               attrs[.type] as? FileAttributeType == .typeRegular,
               let size = attrs[.size] as? UInt64, size <= 4096,
               let modified = attrs[.modificationDate] as? Date,
               let data = try? Data(contentsOf: marker),
               let runtime = try? JSONDecoder().decode(Runtime.self, from: data),
               runtime.isRunning(at: modified) {
                snapshot.processID = runtime.pid
                snapshot.dryRun = runtime.dry_run
                switch runtime.route {
                case "http": snapshot.mode = "系统 HTTP 代理"
                case "socks": snapshot.mode = "系统 SOCKS5 代理"
                case "direct": snapshot.mode = "系统直连"
                default: break
                }
                if let code = runtime.route_error, Snapshot.routeProblem(code) != nil {
                    snapshot.routeError = code
                }
                snapshot.threshold = runtime.min_bytes
                snapshot.connected = probe()
                // The marker can arrive just before the first successful probe.
                // Keep a single deadline per outage even across intervening reads.
                if snapshot.connected {
                    retry = nil
                } else {
                    if retry?.pid != runtime.pid { retry = (runtime.pid, now.addingTimeInterval(1)) }
                    if let retry, retry.date > now { snapshot.retryConnectionAt = retry.date }
                }
            } else {
                retry = nil
            }
            snapshot.usage = stats.load(now: now)
            snapshot.loaded = true
            return snapshot
        }
        snapshot.connected = probe()
        snapshot.automatic =
            snapshot.paused
            && text("state/pause.by")?.trimmingCharacters(in: .whitespacesAndNewlines) == "healthcheck"
        if let mode = text("state/proxy.mode")?.split(whereSeparator: { $0.isWhitespace }).first {
            if mode == "upstream" { snapshot.mode = "上游代理" }
            if mode == "direct" { snapshot.mode = "直连" }
        }
        // healthcheck.sh rewrites this file in place. Keep the last good timestamp during a partial write.
        if let data = try? Data(contentsOf: directory.appendingPathComponent("state/health.json")),
            let h = try? JSONDecoder().decode(Health.self, from: data), h.date != nil
        {
            earlier = h
        }
        snapshot.health = earlier
        snapshot.checkedAt = earlier?.date
        snapshot.usage = stats.load(now: now)
        struct Agent: Decodable { let EnvironmentVariables: [String: String] }
        if let data = try? Data(contentsOf: launchAgent),
           let env = try? PropertyListDecoder().decode(Agent.self, from: data).EnvironmentVariables {
            snapshot.dryRun = env["SLIM_DRY_RUN"] == "1"
            if env["SLIM_MODE"] == "recent", let n = Int64(env["SLIM_MIN_BYTES"] ?? ""), n > 0 {
                snapshot.threshold = n
            }
        }
        snapshot.loaded = true
        return snapshot
    }
}
