import Cocoa
import PDFKit

// Compile with Stats.swift, Monitor.swift and Panel.swift. No windows, files, or proxy probes.
@main @MainActor struct PanelTests {

    // Compare the actual cell drawn at its assigned width with a wide reference
    // on a transparent surface. No screen capture or stored images.
    static func ink(_ field: NSTextField, scale: Int, extra: Int) -> [UInt8] {
        let w = Int(ceil(field.bounds.width)) + extra
        let h = Int(ceil(field.bounds.height))
        let bitmap = NSBitmapImageRep(
            bitmapDataPlanes: nil, pixelsWide: w * scale, pixelsHigh: h * scale,
            bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true, isPlanar: false,
            colorSpaceName: .deviceRGB, bytesPerRow: w * scale * 4, bitsPerPixel: 32)!
        let ctx = NSGraphicsContext(bitmapImageRep: bitmap)!
        let cg = ctx.cgContext
        NSGraphicsContext.saveGraphicsState()
        defer { NSGraphicsContext.restoreGraphicsState() }
        cg.clear(CGRect(x: 0, y: 0, width: w * scale, height: h * scale))
        cg.translateBy(x: 0, y: CGFloat(h * scale))
        cg.scaleBy(x: CGFloat(scale), y: -CGFloat(scale))
        precondition(abs(cg.ctm.a) == CGFloat(scale) && abs(cg.ctm.d) == CGFloat(scale))
        NSGraphicsContext.current = NSGraphicsContext(cgContext: cg, flipped: true)
        let rect = CGRect(x: 0, y: 0, width: w, height: h)
        cg.clip(to: rect)
        field.cell!.draw(withFrame: rect, in: field)
        cg.flush()
        let data = bitmap.bitmapData!
        var pixels = [UInt8]()
        for y in 0..<(h * scale) {
            for x in 0..<(w * scale) {
                let alpha = data[y * bitmap.bytesPerRow + x * 4 + 3]
                if alpha > 0 { pixels.append(alpha) }
            }
        }
        return pixels
    }

    static func printedAll(_ f: NSTextField) -> Bool {
        let text = PDFDocument(data: f.dataWithPDF(inside: f.bounds))?.string ?? ""
        let printed = text.filter { !$0.isWhitespace }
        return !printed.contains("…") && printed.contains(f.stringValue.filter { !$0.isWhitespace })
    }

    static func main() {
        _ = NSApplication.shared
        let panel = SlimPanel()
        let now = Date(timeIntervalSince1970: 1_797_200_000)
        let week = Totals(
            before: 28_554_000_000, after: 5_210_000_000, count: 1_245,
            tokBefore: 18_305_180, tokAfter: 5_305_180, tokenCount: 1_023)
        let last = RewriteInfo(
            date: now.addingTimeInterval(-85), before: 19_550_000,
            after: 4_530_000, full: 2, thumbs: 6, placeholders: 52,
            ms: 2_756, transport: "WebSocket")
        let good = Snapshot(
            now: now,
            usage: UsageSnapshot(
                today: Totals(before: 2_580_000_000, after: 635_000_000, count: 115),
                week: week, last: last, readable: true),
            health: Health(ts: "", status: "OK"), checkedAt: now.addingTimeInterval(-15),
            mode: "上游代理", connected: true, loaded: true, threshold: 5_000_000)
        var idle = good
        idle.usage.today = Totals()
        var paused = good
        paused.paused = true
        var automatic = paused
        automatic.automatic = true
        var stopped = good
        stopped.connected = false
        var inactive = stopped
        inactive.standalone = true
        inactive.threshold = nil
        var trial = good
        trial.standalone = true
        trial.dryRun = true
        trial.processID = 123
        trial.mode = "前台"
        var pausedTrial = trial
        pausedTrial.paused = true
        var pausedInactive = inactive
        pausedInactive.paused = true
        var expired = good
        expired.checkedAt = now.addingTimeInterval(-240)
        var failed = good
        failed.usage.failuresToday = 12
        failed.usage.lastFailure = now.addingTimeInterval(-12)
        var broken = good
        broken.usage = UsageSnapshot()
        var empty = good
        empty.usage = UsageSnapshot(readable: true)
        var wide = good
        wide.usage.today = Totals(before: 999_900_000, after: 8_000, count: 41)
        wide.usage.week.tokenCount = week.count
        var sample = good
        sample.usage.today = Totals(
            before: 456_452_819, after: 47_471_480, count: 26, tokBefore: 16452, tokAfter: 6007, tokenCount: 1)
        sample.usage.week = sample.usage.today
        sample.usage.last = RewriteInfo(
            date: now.addingTimeInterval(-1560), before: 19_550_000, after: 4_530_000, full: 2, thumbs: 6,
            placeholders: 16, ms: 597, transport: "WebSocket")
        var recent = good
        recent.usage.last = RewriteInfo(
            date: now.addingTimeInterval(-85), before: 19_550_000, after: 4_530_000, full: 7, thumbs: 0,
            placeholders: 0, ms: 74, transport: "WebSocket", removed: 12)
        var longValues = good
        longValues.usage.last = RewriteInfo(
            date: now.addingTimeInterval(-86540), before: 556_780_000, after: 6_600_002, full: 10, thumbs: 12,
            placeholders: 13452, ms: 1789, transport: "WebSocket")
        longValues.usage.week.tokBefore = 9_900_000_000
        var recentWide = recent
        recentWide.usage.last = RewriteInfo(
            date: now.addingTimeInterval(-87000), before: 999_900_000, after: 126_400_000,
            full: 14, thumbs: 6, placeholders: 0, ms: 1_456, transport: "HTTP", removed: 2_567)
        var thumbOnly = recent
        thumbOnly.usage.last = RewriteInfo(
            date: now, before: 12_000_000, after: 600_000,
            full: 0, thumbs: 7, placeholders: 0, ms: 223, transport: "WebSocket", removed: 0)
        var many = recent
        many.usage.last = RewriteInfo(
            date: now, before: 99_000_000, after: 60_000_000,
            full: 2_100_000, thumbs: 100_000, placeholders: 0, ms: 480, transport: "HTTP", removed: 900_000)
        var pausedRecent = recentWide
        pausedRecent.paused = true
        var pausedEmpty = empty
        pausedEmpty.paused = true
        let cases: [(Snapshot, String, [String])] = [
            (sample, "运行中", ["409 MB", "89.6%", "原始 456.5 MB", "实发 47.5 MB", "精简 26 次",
                                   "19.6 MB → 4.5 MB", "旧规则"]),
            (recent, "运行中", ["精简 115 次", "原图 7 张 · 缩略图 0 张 · 移除 12 张", "19.6 MB → 4.5 MB"]),
            (recentWide, "运行中", ["999.9 MB → 126.4 MB", "原图 14 张 · 缩略图 6 张 · 移除 2,567 张"]),
            (thumbOnly, "运行中", ["原图 0 张 · 缩略图 7 张 · 移除 0 张"]),
            (many, "运行中", ["原图 2,100,000 张 · 缩略图 100,000 张 · 移除 900,000 张"]),
            (pausedRecent, "已暂停", ["代理仍在转发请求，图片保持原样。", "原图 14 张 · 缩略图 6 张 · 移除 2,567 张"]),
            (pausedEmpty, "已暂停", ["代理仍在转发请求，图片保持原样。", "暂无记录"]),
            (longValues, "运行中", ["556.8 MB → 6.6 MB"]),
            (good, "运行中", ["精简 115 次", "1.95 GB", "19.6 MB → 4.5 MB"]),
            (idle, "待命", ["尚未精简", "0 MB"]),
            (paused, "已暂停", ["代理仍在转发请求，图片保持原样。"]),
            (automatic, "已暂停", ["健康检查已暂停精简，恢复正常后将自动开启。"]),
            (stopped, "未连接", ["本地代理端口未响应。请检查代理是否正在运行。"]),
            (inactive, "未启动", ["请先启动前台代理。"]),
            (trial, "试运行", ["试运行只做估算，原始请求照常发送。"]),
            (pausedTrial, "试运行", ["试运行只做估算，原始请求照常发送。"]),
            (pausedInactive, "未启动", ["请先启动前台代理。"]),
            (expired, "需要检查", ["健康检查已超过 3 分钟未更新。"]),
            (failed, "需要检查", ["上次精简失败，请求已原样发送。"]),
            (broken, "需要检查", ["暂无数据", "统计日志读取不完整，暂时无法确认节省量。"]),
            (empty, "待命", ["尚未精简", "暂无记录", empty.policyText!]),
            (wide, "运行中", ["999.9 MB", ">99.9%"]),
            (Snapshot(), "正在检查", ["暂无数据"]),
        ]
        var errors = Set<String>()
        var rendered = 0
        var checked = Set<String>()
        let canary = NSTextField(labelWithString: "压缩前 456.5 MB")
        canary.frame = NSRect(x: 0, y: 0, width: 45, height: 25)
        canary.lineBreakMode = .byTruncatingTail
        precondition(!printedAll(canary))
        for factor in [1, 2] {
            let a = ink(canary, scale: factor, extra: 0)
            let b = ink(canary, scale: factor, extra: 120)
            precondition(!a.isEmpty && !b.isEmpty && a != b)
        }
        for appearance in [NSAppearance.Name.aqua, .darkAqua] {
            panel.appearance = NSAppearance(named: appearance)
            for large in [false, true] {
                for (snapshot, status, expected) in cases {
                    // Reuse the panel across transitions to catch stale diagnostic rows and warnings.
                    for expanded in [true, false] {
                        panel.expanded = expanded
                        let size = panel.render(snapshot, large: large)
                        panel.layoutSubtreeIfNeeded()
                        rendered += 1
                        let context = "\(status) large=\(large) expanded=\(expanded)"
                        func check(_ valid: Bool, _ reason: @autoclosure () -> String) {
                            if !valid { errors.insert("\(context) \(reason())") }
                        }
                        check(size == panel.bounds.size, "panel size mismatch")
                        let views = panel.subviews.filter { !$0.isHidden }
                        let labels = views.compactMap { $0 as? NSTextField }
                        let text = Set(labels.map(\.stringValue))
                        for word in expected + [status, "今日少传", "Codex SlimBar"] {
                            check(text.contains(word), "missing \(word)")
                        }
                        for word in ["本周少传", "本地代理", "最近检查"] {
                            check(text.contains(word) == expanded, "detail visibility \(word)")
                        }
                        check(!text.contains { $0.contains("占位") || $0.contains("2 轮") }, "obsolete image tier")
                        check(text.contains("旧规则") ==
                            (snapshot.usage.last != nil && snapshot.usage.last?.removed == nil),
                            "wrong historical attribution")
                        check(text.contains { $0.hasPrefix("原图 ") } == (snapshot.usage.last?.removed != nil),
                              "wrong image count visibility")
                        for line in Snapshot.policyDetails {
                            check(text.contains(line) == (expanded && snapshot.policyText != nil), "wrong rule visibility")
                        }
                        check(text.contains(good.policyText!) ==
                            (snapshot.policyText != nil && (expanded || snapshot.usage.last == nil)),
                            "wrong threshold visibility")
                        check(text.contains { $0.hasPrefix("本周省图片 Token") } ==
                            (expanded && snapshot.usage.week.tokenCount > 0), "token visibility")
                        if expanded && snapshot.usage.today.count == 26 {
                            check(text.contains("本周省图片 Token（1/26 次）") && text.contains("约 10,445"), "coverage")
                        }
                        check(!text.contains { $0.contains("最近请求") || $0.contains("秒前") },
                              "small request or ticking relative date")
                        check(text.contains(snapshot.savingSummary.title), "missing last saving time")
                        if !expanded && snapshot.usage.today.count == 26 {
                            check(size.height <= (large ? 288 : 260), "compact size \(size)")
                        }
                        let enabled = snapshot.loaded && snapshot.connected && !snapshot.dryRun
                        check(panel.pause.title == (enabled && snapshot.paused ? "恢复" : "暂停"), "pause title")
                        check(panel.pause.isEnabled == enabled, "pause availability")
                        for (_, _, words) in cases {
                            for warning in words where warning.hasSuffix("。") {
                                check(
                                    text.contains(warning) == expected.contains(warning),
                                    "stale warning \(warning)")
                            }
                        }
                        func name(_ v: NSView) -> String {
                            (v as? NSTextField)?.stringValue ?? (v as? NSButton)?.title
                                ?? String(describing: type(of: v))
                        }
                        for (i, view) in views.enumerated() {
                            let rect = view.frame
                            check(
                                !rect.isEmpty && panel.bounds.contains(rect),
                                "out of bounds \(name(view)) \(rect)")
                            for other in views.dropFirst(i + 1) where rect.intersects(other.frame) {
                                check(false, "overlap \(name(view)) \(rect) and \(name(other)) \(other.frame)")
                            }
                            if let field = view as? NSTextField {
                                let key =
                                    "\(field.stringValue) \(rect.size) \(appearance.rawValue) \(field.alignment.rawValue)"
                                if checked.insert(key).inserted {
                                    autoreleasepool {
                                        check(printedAll(field), "missing printed text: \(field.stringValue)")
                                        if field.maximumNumberOfLines == 1 {
                                            for factor in [1, 2] {
                                                let a = ink(field, scale: factor, extra: 0)
                                                let b = ink(field, scale: factor, extra: 96)
                                                check(
                                                    !a.isEmpty && a == b,
                                                    "ink mismatch \(factor)x \(field.stringValue) \(a.count) vs \(b.count)"
                                                )
                                            }
                                        }
                                    }
                                }
                                let needed =
                                    field.maximumNumberOfLines == 1
                                    ? field.intrinsicContentSize
                                    : field.cell!.cellSize(
                                        forBounds: NSRect(x: 0, y: 0, width: rect.width, height: 2048))
                                check(
                                    needed.width <= rect.width + 0.01 && needed.height <= rect.height + 0.01,
                                    "clipped \(field.stringValue) \(needed) in \(rect.size)")
                            } else if let button = view as? NSButton, !button.title.isEmpty {
                                check(
                                    button.intrinsicContentSize.width <= rect.width + 0.01,
                                    "tight button \(button.title) \(button.intrinsicContentSize) in \(rect.size)"
                                )
                            }
                        }
                    }
                }
            }
        }
        if !errors.isEmpty {
            for error in errors.sorted() { print(error) }
            exit(1)
        }
        print(
            "Panel tests passed for \(rendered) offscreen layouts and \(checked.count) distinct rendered labels."
        )
    }
}
