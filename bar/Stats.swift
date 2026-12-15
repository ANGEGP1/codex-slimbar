import Foundation

struct Totals: Equatable {
    var before: Int64 = 0, after: Int64 = 0, count: Int64 = 0
    var tokBefore: Int64 = 0, tokAfter: Int64 = 0, tokenCount: Int64 = 0

    fileprivate mutating func add(_ item: RewriteInfo, _ tokens: (Int64, Int64)?) {
        before += item.before
        after += item.after
        count += 1
        if let tokens {
            tokBefore += tokens.0
            tokAfter += tokens.1
            tokenCount += 1
        }
    }
}

struct RewriteInfo: Equatable {
    let date: Date
    let before: Int64, after: Int64
    let full: Int, thumbs: Int, placeholders: Int, ms: Int
    let transport: String
    // A missing removal count identifies legacy entries. Zero is a real count.
    var removed: Int? = nil
}

struct UsageSnapshot: Equatable {
    var today = Totals(), week = Totals()
    var last: RewriteInfo?
    var lastFailure: Date?
    var failuresToday = 0
    var readable = false
}

/// Reuse on one background queue. No logs, request contents or offsets are written to disk.
final class StatsReader {
    private struct Stamp: Equatable {
        let path: URL
        let inode: UInt64, size: UInt64
        let modified: Date

        init(_ url: URL) throws {
            let attrs = try FileManager.default.attributesOfItem(atPath: url.path)
            guard attrs[.type] as? FileAttributeType == .typeRegular,
                let inode = attrs[.systemFileNumber] as? UInt64,
                let size = attrs[.size] as? UInt64,
                let modified = attrs[.modificationDate] as? Date
            else {
                throw CocoaError(.fileReadUnknown)
            }
            self.path = url
            self.inode = inode
            self.size = size
            self.modified = modified
        }
    }

    private struct Key: Hashable {
        let t: Double
        let event: String
        let before: Int64, after: Int64
    }

    private let live: URL, archive: URL
    private var previous: Stamp?
    private var archives: [Stamp] = []
    private var offset: UInt64 = 0
    private var tail = Data()
    private var seen = Set<Key>()
    private var result = UsageSnapshot()
    private var day = Date.distantPast, monday = Date.distantPast
    private var clock = Date.distantPast, nextEvent = Date.distantFuture

    init(directory: URL) {
        live = directory.appendingPathComponent("logs/events.jsonl")
        archive = directory.appendingPathComponent("logs/archive")
    }

    func load(now: Date = Date(), eventsOnly: Bool = false) -> UsageSnapshot {
        do {
            let fm = FileManager.default
            let current: Stamp?
            do { current = try Stamp(live) }
            catch CocoaError.fileReadNoSuchFile { current = nil }
            var cal = Calendar(identifier: .gregorian)
            cal.timeZone = .current
            cal.firstWeekday = 2
            let today = cal.startOfDay(for: now)
            let start = cal.dateInterval(of: .weekOfYear, for: now)?.start ?? today
            var rebuild =
                !result.readable || today != day || monday != start || now < clock || now >= nextEvent
                || current?.inode != previous?.inode
            clock = now
            // Also catch copy-and-truncate rotations where the inode stays the same.
            if !rebuild, current != previous, let current, let previous {
                if current.size <= previous.size {
                    rebuild = true
                } else if !tail.isEmpty {
                    let h = try FileHandle(forReadingFrom: live)
                    defer { try? h.close() }
                    try h.seek(toOffset: previous.size - UInt64(tail.count))
                    rebuild = try h.read(upToCount: tail.count) != tail
                }
            }
            // An ordinary append needs only the live file. Check archives on
            // rotation, manual refresh, startup, health changes and day rollover.
            var files = archives
            if !eventsOnly || rebuild {
                files = fm.fileExists(atPath: archive.path)
                    ? try fm.contentsOfDirectory(at: archive, includingPropertiesForKeys: nil)
                        .filter { $0.lastPathComponent.hasPrefix("events.") && $0.pathExtension == "jsonl" }
                        .sorted { $0.path < $1.path }.map(Stamp.init) : []
                if files != archives { rebuild = true }
            }
            if !rebuild, current == previous { return result }
            if rebuild {
                result = UsageSnapshot()
                day = today
                monday = start
                nextEvent = .distantFuture
                offset = 0
                tail.removeAll()
                seen.removeAll()
                for file in files { _ = try scan(file, from: 0) }
            }
            if let current { offset = try scan(current, from: offset) }
            previous = current
            archives = files
            // A new installation has no events file until the first log entry.
            result.readable = true
            return result
        } catch {
            // A writer may have rotated the file between stat and open. Retry next tick.
            result = UsageSnapshot()
            return result
        }
    }

    /// Read only the bytes present at stat time. Revisit an unterminated line on the next append.
    private func scan(_ file: Stamp, from start: UInt64) throws -> UInt64 {
        let handle = try FileHandle(forReadingFrom: file.path)
        defer { try? handle.close() }
        try handle.seek(toOffset: start)
        var remaining = file.size - start
        var pending = Data()
        while remaining > 0 {
            guard let chunk = try handle.read(upToCount: Int(min(remaining, 128 * 1024))),
                !chunk.isEmpty
            else { throw CocoaError(.fileReadUnknown) }
            remaining -= UInt64(chunk.count)
            pending.append(chunk)
            while let end = pending.firstIndex(of: 10) {
                ingest(pending[..<end])
                pending = pending[pending.index(after: end)...]
            }
        }
        if file.path == live {
            // Keep a fingerprint across short appends and unfinished lines.
            let n = min(file.size, 128)
            try handle.seek(toOffset: file.size - n)
            tail = n == 0 ? Data() : (try handle.read(upToCount: Int(n)) ?? Data())
            if tail.count != n { throw CocoaError(.fileReadUnknown) }
        }
        if !pending.isEmpty { ingest(pending) }
        return file.size - UInt64(pending.count)
    }

    private func ingest(_ line: Data) {
        guard let obj = (try? JSONSerialization.jsonObject(with: line)) as? [String: Any],
            let event = obj["event"] as? String, let t = obj["t"] as? Double,
            t.isFinite, t > 0
        else { return }
        let date = Date(timeIntervalSince1970: t)
        if date > clock {
            nextEvent = min(date, nextEvent)
            return
        }
        let rewrite = event == "rewrite" || event == "ws-rewrite"
        if [
            "fallback", "rewrite-fail", "decode-fail", "encode-fail", "verify-fail",
            "ws-verify-fail", "parse-error",
        ].contains(event) || (rewrite && obj["json_ok"] as? Bool == false) {
            if date > (result.lastFailure ?? .distantPast) { result.lastFailure = date }
            if date >= day && seen.insert(Key(t: t, event: event, before: 0, after: 0)).inserted {
                result.failuresToday += 1
            }
            return
        }
        guard rewrite, date >= monday || date >= (result.last?.date ?? .distantPast) else { return }
        // Prefer precise transfer lengths. Early WebSocket logs only retained a rounded ratio.
        func number(_ key: String) -> Int64? {
            guard let value = obj[key] as? Int64, (0...1_000_000_000_000).contains(value) else { return nil }
            return value
        }
        guard let before = number("wire_before") ?? number("frame_len") ?? number("bytes_before"),
            before > 0
        else { return }
        var after = number("wire_after") ?? number("bytes_after")
        if after == nil, let ratio = obj["wire_ratio"] as? Double, (0...1).contains(ratio) {
            after = Int64((Double(before) * (1 - ratio)).rounded())
        }
        guard let after, after < before else { return }
        let item = RewriteInfo(
            date: date, before: before, after: after,
            full: Int(number("full_kept") ?? 0), thumbs: Int(number("thumbs") ?? 0),
            placeholders: Int(number("placeholders") ?? number("placeholder") ?? 0), ms: Int(number("ms") ?? 0),
            transport: event == "ws-rewrite" || obj["transport"] as? String == "websocket"
                ? "WebSocket" : "HTTP",
            removed: number("removed").map { Int($0) })
        if date >= (result.last?.date ?? .distantPast) { result.last = item }
        guard date >= monday, seen.insert(Key(t: t, event: event, before: before, after: after)).inserted
        else { return }
        var tokens: (Int64, Int64)?
        if let tb = number("tok_before"), let ta = number("tok_after") { tokens = (tb, ta) }
        result.week.add(item, tokens)
        if date >= day { result.today.add(item, tokens) }
    }
}
