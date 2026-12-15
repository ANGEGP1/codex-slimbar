import Cocoa

extension NSColor {
    static let slimAccent = NSColor(name: nil) { appearance in
        appearance.bestMatch(from: [.darkAqua, .aqua]) == .darkAqua
            ? NSColor(srgbRed: 0.37, green: 0.88, blue: 0.76, alpha: 1)
            : NSColor(srgbRed: 0.015, green: 0.445, blue: 0.365, alpha: 1)
    }
}
extension Condition {
    var tint: NSColor {
        switch self {
        case .ready: return .slimAccent
        case .idle, .loading, .inactive: return .secondaryLabelColor
        case .paused, .dryRun: return .systemOrange
        case .stopped, .warning: return .systemRed
        }
    }
    var symbol: String {
        switch self {
        case .ready: return "checkmark.circle.fill"
        case .idle, .loading: return "clock"
        case .inactive: return "stop.circle"
        case .dryRun: return "eye"
        case .paused: return "pause.circle.fill"
        case .warning: return "exclamationmark.triangle.fill"
        case .stopped: return "xmark.circle.fill"
        }
    }
}

private func control(_ name: String, _ title: String, _ description: String) -> NSButton {
    let b = NSButton(title: title, target: nil, action: nil)
    b.bezelStyle = .rounded
    b.image = NSImage(systemSymbolName: name, accessibilityDescription: nil)
    b.imagePosition = title.isEmpty ? .imageOnly : .imageLeading
    b.imageScaling = .scaleProportionallyDown
    b.controlSize = .regular
    b.setAccessibilityLabel(description)
    b.toolTip = description
    return b
}

// Reuse the same controls on each tick. Labels have intrinsic widths and paired
// columns share a right edge, including after changing the preferred text size.
final class SlimPanel: NSView {
    override var isFlipped: Bool { true }
    let detail = control("chevron.right", "详情", "展开详情")
    let pause = control("pause.fill", "暂停", "暂停精简，继续转发原始请求")
    let more = control("ellipsis.circle", "", "更多操作和显示设置")
    var expanded = false
    private let logo = NSImageView()
    private let indicator = NSImageView()
    private var labels = [String: NSTextField]()
    private var dividers = [NSBox]()
    private var dividerIndex = 0
    private var y: CGFloat = 0
    private var width: CGFloat = 368
    private let margin: CGFloat = 17
    private var inside: CGFloat { width - 2 * margin }

    init() {
        super.init(frame: NSRect(x: 0, y: 0, width: 368, height: 345))
        for v in [detail, pause, more, logo, indicator] as [NSView] { addSubview(v) }
        detail.isBordered = false
        detail.alignment = .left
        more.isBordered = false
        logo.image = NSImage(
            systemSymbolName: "arrow.down.right.and.arrow.up.left", accessibilityDescription: nil)
        logo.contentTintColor = .slimAccent
        logo.imageScaling = .scaleProportionallyUpOrDown
        indicator.imageScaling = .scaleProportionallyUpOrDown
    }
    required init?(coder: NSCoder) { fatalError("init(coder:) not supported") }

    private func label(
        _ id: String, _ string: String, _ size: CGFloat, _ weight: NSFont.Weight = .regular,
        color: NSColor = .labelColor, digits: Bool = false
    ) -> NSTextField {
        let field: NSTextField
        if let existing = labels[id] {
            field = existing
        } else {
            field = NSTextField(labelWithString: "")
            // Labels are already measured before layout. Don't ask the cell to
            // elide its last glyphs based on a second, smaller text rectangle.
            field.cell?.usesSingleLineMode = true
            field.lineBreakMode = .byClipping
            field.cell?.truncatesLastVisibleLine = false
            field.maximumNumberOfLines = 1
            addSubview(field)
            labels[id] = field
        }
        field.isHidden = false
        field.stringValue = string
        field.textColor = color
        field.font =
            digits
            ? .monospacedDigitSystemFont(ofSize: size, weight: weight)
            : .systemFont(ofSize: size, weight: weight)
        field.toolTip = nil
        return field
    }
    // AppKit labels draw inside a text container, not across their full frame.
    // On macOS 27 the intrinsic width by itself clips even short strings ("MB").
    // Reserve both insets plus rounding room, independent of the current frame.
    private func textSize(_ field: NSTextField) -> NSSize {
        let ink = field.attributedStringValue.size()
        let cell = field.intrinsicContentSize
        return NSSize(
            width: ceil(max(ink.width, cell.width)) + 14,
            height: ceil(max(ink.height, cell.height)) + 1)
    }

    private func place(_ field: NSTextField, _ x: CGFloat, _ row: CGFloat, right: Bool = false) {
        field.alignment = right ? .right : .left
        let size = textSize(field)
        field.frame = NSRect(
            x: right ? x - size.width : x,
            y: y + floor((row - size.height) / 2), width: size.width, height: size.height)
    }

    // Use the actual text height for warnings, long image counts and rules.
    private func note(_ id: String, _ text: String, _ font: CGFloat, color: NSColor = .secondaryLabelColor) {
        let field = label(id, text, font, color: color)
        field.cell?.usesSingleLineMode = false
        field.lineBreakMode = .byWordWrapping
        field.maximumNumberOfLines = 0
        let bounds = NSRect(x: 0, y: 0, width: inside, height: 2048)
        let h = ceil(field.cell!.cellSize(forBounds: bounds).height) + 2
        field.frame = NSRect(x: margin, y: y, width: inside, height: h)
        y += h
    }

    private func pair(
        _ id: String, _ left: String, _ right: String, size: CGFloat, height: CGFloat,
        secondary: Bool = false
    ) {
        let a = label(id + "-left", left, size, color: secondary ? .secondaryLabelColor : .labelColor)
        let b = label(
            id + "-right", right, size, secondary ? .regular : .medium,
            color: secondary ? .secondaryLabelColor : .labelColor, digits: true)
        let aSize = textSize(a)
        let bSize = textSize(b)
        let h = max(height, aSize.height, bSize.height)
        if aSize.width + bSize.width + 6 > inside {
            // Preserve both strings for unusual counts and large font settings.
            place(a, margin, aSize.height + 3)
            y += aSize.height + 3
            place(b, width - margin, bSize.height + 5, right: true)
            y += bSize.height + 5
        } else {
            place(a, margin, h)
            place(b, width - margin, h, right: true)
            y += h
        }
    }
    private func divider() {
        if dividerIndex == dividers.count {
            let line = NSBox()
            line.boxType = .separator
            addSubview(line)
            dividers.append(line)
        }
        let d = dividers[dividerIndex]
        d.isHidden = false
        d.frame = NSRect(x: margin, y: y, width: inside, height: 1)
        dividerIndex += 1
        y += 1
    }

    @discardableResult
    func render(_ s: Snapshot, large: Bool) -> NSSize {
        width = large ? 398 : 348
        let base: CGFloat = large ? 16 : 14
        let sub = base - 1
        y = 12
        labels.values.forEach { $0.isHidden = true }
        dividers.forEach { $0.isHidden = true }
        dividerIndex = 0
        logo.frame = NSRect(x: margin, y: y + 3, width: 19, height: 19)
        place(label("name", "Codex SlimBar", base + 2, .semibold), margin + 24, 25)
        let status = label("status", s.condition.title, sub, .medium, color: s.condition.tint)
        place(status, width - margin, 25, right: true)
        indicator.image = NSImage(systemSymbolName: s.condition.symbol, accessibilityDescription: nil)
        indicator.contentTintColor = s.condition.tint
        indicator.frame = NSRect(x: status.frame.minX - 16, y: y + 5, width: 15, height: 15)
        y += 25
        if let issue = s.issue {
            y += 7
            note("issue", issue, sub, color: .labelColor)
        }
        y += 12
        let u = s.usage
        let t = u.today
        let w = u.week
        let recorded = s.hasData && t.count > 0
        let count = s.hasData ? (recorded ? "精简 " + countText(t.count) + " 次" : "尚未精简") : "暂无数据"
        pair("counts", "今日少传", count, size: sub, height: base + 6, secondary: true)
        let number = s.hasData ? compactVolume(t.before - t.after) : "—"
        // Put the amount and its unit on one baseline, without separate cells.
        let figure = label("saved", number, base + 19, .semibold, digits: true)
        if let space = number.firstIndex(of: " ") {
            let styled = NSMutableAttributedString(attributedString: figure.attributedStringValue)
            styled.addAttribute(
                .font, value: NSFont.systemFont(ofSize: base + 5, weight: .medium),
                range: NSRange(space..., in: number))
            figure.attributedStringValue = styled
        }
        let rate = label(
            "rate", recorded ? s.rateText : "—", base + 6, .semibold,
            color: recorded ? .slimAccent : .secondaryLabelColor, digits: true)
        let tall = max(base + 27, textSize(figure).height)
        place(figure, margin, tall)
        if textSize(figure).width + textSize(rate).width + 6 > inside {
            y += tall
            place(rate, width - margin, base + 15, right: true)
            y += base + 15
        } else {
            place(rate, width - margin, tall, right: true)
            y += tall
        }
        rate.toolTip = "只计算已精简请求的上传量降幅"
        if recorded {
            pair("traffic", "原始 " + compactVolume(t.before), "实发 " + compactVolume(t.after),
                size: sub, height: base + 6, secondary: true)
        }
        y += 11
        divider()
        y += 8
        let latest = s.savingSummary
        pair("live", latest.title, latest.value, size: base, height: base + 11)
        if let hint = latest.note {
            y += 2
            note("summary", hint, sub)
        }
        y += 9
        divider()
        if expanded {
            y += 7
            let row = sub + 12
            if let policy = s.policyText {
                if policy != latest.note { note("rule", policy, sub, color: .labelColor) }
                for (i, line) in Snapshot.policyDetails.enumerated() {
                    y += 2
                    note("rule-\(i)", line, sub)
                }
                y += 5
            }
            pair("week", "本周少传", s.hasData ? compactVolume(w.before - w.after) : "—", size: sub, height: row)
            if w.tokenCount > 0 {
                let saved = countText(max(0, w.tokBefore - w.tokAfter))
                let coverage = w.tokenCount < w.count ? "（\(w.tokenCount)/\(w.count) 次）" : ""
                pair("tokens", "本周省图片 Token" + coverage, "约 " + saved, size: sub, height: row)
            }
            if u.failuresToday > 0 {
                pair("fallback", "今日精简失败", "\(u.failuresToday) 次", size: sub, height: row)
            }
            let route = s.condition == .inactive ? "未启动" : (s.connected ? "8081 · " + s.mode : "8081 未响应")
            pair("route", "本地代理", route, size: sub, height: row)
            pair("health", "最近检查", s.healthText, size: sub, height: row)
            y += 7
            divider()
        }
        y += 6
        detail.image = NSImage(
            systemSymbolName: expanded ? "chevron.down" : "chevron.right", accessibilityDescription: nil)
        detail.toolTip = expanded ? "收起详情" : "展开详情"
        detail.setAccessibilityLabel(detail.toolTip)
        detail.frame = NSRect(x: margin - 4, y: y, width: 90, height: 32)
        detail.font = .systemFont(ofSize: sub)
        more.frame = NSRect(x: width - margin - 26, y: y, width: 30, height: 32)
        let resume = s.paused && s.canTogglePause
        pause.title = resume ? "恢复" : "暂停"
        pause.image = NSImage(
            systemSymbolName: resume ? "play.fill" : "pause.fill", accessibilityDescription: nil)
        pause.isEnabled = s.canTogglePause
        pause.toolTip = s.canTogglePause
            ? (resume ? "恢复精简" : "暂停精简，继续转发原始请求")
            : (s.dryRun ? "试运行不改写请求" : "代理未连接，暂时无法更改精简状态")
        pause.setAccessibilityLabel(pause.toolTip)
        pause.font = .systemFont(ofSize: sub)
        pause.frame = NSRect(
            x: more.frame.minX - (large ? 99 : 94), y: y, width: large ? 93 : 88, height: 32)
        y += 39
        let size = NSSize(width: width, height: y)
        if frame.size != size { setFrameSize(size) }
        return size
    }
}
