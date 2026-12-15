import Foundation

struct Totals: Equatable {
    var before: Int64 = 0, after: Int64 = 0, count: Int64 = 0
    var tokBefore: Int64 = 0, tokAfter: Int64 = 0, tokenCount: Int64 = 0

    fileprivate mutating func add(_ item: RewriteInfo?, _ tokens: (Int64, Int64)?) {
        if let item {
            before += item.before
            after += item.after
            count += 1
        }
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

    // Compare parsed values, not JSON field order. Old copies may lack fields
    // that a newer log supplies. A conflicting value means a distinct request.
    private struct Details {
        var full: Int64?, thumbs: Int64?, placeholders: Int64?, removed: Int64?
        var ms: Int64?, tokBefore: Int64?, tokAfter: Int64?

        var tokens: (Int64, Int64)? {
            guard let tokBefore, let tokAfter else { return nil }
            return (tokBefore, tokAfter)
        }

        func merging(_ other: Details) -> Details? {
            var merged = self
            for field in [\Details.full, \.thumbs, \.placeholders, \.removed, \.ms, \.tokBefore, \.tokAfter] {
                guard let value = other[keyPath: field] else { continue }
                if let old = self[keyPath: field], old != value { return nil }
                merged[keyPath: field] = value
            }
            return merged
        }
    }

    private let live: URL, archive: URL
    private var previous: Stamp?
    private var archives: [Stamp] = []
    private var offset: UInt64 = 0
    private var tail = Data()
    private var seen = [Key: [Details]]()
    private var failures = Set<Key>()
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
                failures.removeAll()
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
            if date >= day && failures.insert(Key(t: t, event: event, before: 0, after: 0)).inserted {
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
        let websocket = event == "ws-rewrite" || obj["transport"] as? String == "websocket"
        var details = Details(full: number("full_kept"), thumbs: number("thumbs"),
            placeholders: number("placeholders") ?? number("placeholder"), removed: number("removed"),
            ms: number("ms"), tokBefore: number("tok_before"), tokAfter: number("tok_after"))
        var newTransfer = true
        var newTokens = true
        if date >= monday {
            let key = Key(t: t, event: websocket ? "ws-rewrite" : "rewrite", before: before, after: after)
            if let matches = seen[key] {
                for (index, old) in matches.enumerated() {
                    guard let merged = old.merging(details) else { continue }
                    details = merged
                    seen[key]?[index] = merged
                    newTransfer = false
                    newTokens = old.tokens == nil
                    break
                }
            }
            if newTransfer { seen[key, default: []].append(details) }
        }
        let item = RewriteInfo(
            date: date, before: before, after: after,
            full: Int(details.full ?? 0), thumbs: Int(details.thumbs ?? 0),
            placeholders: Int(details.placeholders ?? 0), ms: Int(details.ms ?? 0),
            transport: websocket ? "WebSocket" : "HTTP", removed: details.removed.map { Int($0) })
        if date >= (result.last?.date ?? .distantPast) { result.last = item }
        guard date >= monday else { return }
        let tokens = newTokens ? details.tokens : nil
        result.week.add(newTransfer ? item : nil, tokens)
        if date >= day { result.today.add(newTransfer ? item : nil, tokens) }
    }
}
