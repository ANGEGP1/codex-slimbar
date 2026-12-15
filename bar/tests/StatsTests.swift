import Foundation

@main struct TestStats {
    static func main() throws {
        let fm = FileManager.default
        let scratch = URL(fileURLWithPath: fm.currentDirectoryPath)
            .appendingPathComponent("stats-tests-" + UUID().uuidString)
        let archive = scratch.appendingPathComponent("logs/archive")
        let log = scratch.appendingPathComponent("logs/events.jsonl")
        try fm.createDirectory(at: archive, withIntermediateDirectories: true)
        defer { try? fm.removeItem(at: scratch) }
        var cal = Calendar(identifier: .gregorian)
        cal.timeZone = .current
        let start = cal.date(from: DateComponents(year: 2026, month: 12, day: 14))!
        let t = Int(start.timeIntervalSince1970)
        let reader = StatsReader(directory: scratch)
        func load(_ delta: Int = 100) -> UsageSnapshot {
            reader.load(now: start.addingTimeInterval(Double(delta)))
        }
        func line(_ dt: Int, _ event: String, _ meta: String = "") -> String {
            "{\"t\":\(t+dt),\"event\":\"\(event)\"\(meta)}\n"
        }
        func append(_ s: String) throws {
            let h = try FileHandle(forWritingTo: log)
            defer { try? h.close() }
            try h.seekToEnd()
            try h.write(contentsOf: Data(s.utf8))
        }
        let transfer = #","wire_before":1000,"wire_after":257"#
        let good = line(
            2, "ws-rewrite",
            transfer
                + #","wire_ratio":0.1,"frame_len":9000,"full_kept":2,"thumbs":6,"placeholders":8,"ms":74,"tok_before":777,"tok_after":220"#
        )
        let old = line(-1, "rewrite", transfer)
        let bad = line(3, "fallback", transfer)
        precondition(load().readable && load().today.count == 0)
        try fm.createDirectory(at: log, withIntermediateDirectories: false)
        precondition(!load().readable)  // An invalid log is distinct from a missing first log.
        try fm.removeItem(at: log)
        try Data(old.utf8).write(to: log)
        let first = load()
        precondition(first.readable && first.week.count == 0 && first.last?.transport == "HTTP")
        let ignored =
            ["dry-run", "ws-dry-run", "skip", "ws-session-end", "session-end", "backend-error"].map {
                line(5, $0, transfer)
            }.joined() + line(6, "rewrite", #","wire_before":333,"wire_after":333"#)
        try append(good + bad + ignored + "not json\n")
        for _ in 0..<3 {
            let s = load()
            precondition(s.today.before == 1000 && s.today.after == 257 && s.week.count == 1)
            precondition(s.week.tokenCount == 1 && s.week.tokBefore == 777 && s.week.tokAfter == 220)
            precondition(s.last?.date == start.addingTimeInterval(2) && s.last?.transport == "WebSocket")
            precondition(
                s.last?.ms == 74 && s.last?.full == 2 && s.last?.thumbs == 6 && s.last?.placeholders == 8)
            precondition(s.last?.removed == nil)
            precondition(s.lastFailure == start.addingTimeInterval(3) && s.failuresToday == 1)
        }
        let partial = line(7, "rewrite", #","bytes_before":700,"bytes_after":215,"tok_before":250"#)
        try append(String(partial.prefix(22)))
        precondition(load().today.count == 1)
        try append(String(partial.dropFirst(22)))
        let s = load()
        precondition(s.today.count == 2 && s.today.before == 1700 && s.today.tokenCount == 1)
        precondition(s.today.tokBefore == 777 && s.last?.transport == "HTTP")
        try fm.copyItem(at: log, to: archive.appendingPathComponent("events.first.jsonl"))
        precondition(load().today.count == 2 && load().failuresToday == 1)
        try fm.moveItem(at: log, to: archive.appendingPathComponent("events.other.jsonl"))
        precondition(load().readable && load().today.count == 2)
        let legacy = line(8, "ws-rewrite", #","frame_len":500,"wire_ratio":0.6"#)
        try Data(legacy.dropLast().utf8).write(to: log)
        precondition(load().today.after == 672 && load().today.count == 3)
        try append("\n" + line(101, "rewrite", transfer))
        precondition(load().today.count == 3 && load(102).today.count == 4)
        let tomorrow = load(86401)
        precondition(tomorrow.today.count == 0 && tomorrow.week.count == 4 && tomorrow.failuresToday == 0)
        precondition(tomorrow.last?.date == start.addingTimeInterval(101))
        precondition(load(7 * 86400 + 1).week.count == 0)
        let replaced = line(10, "rewrite", transfer) + String(repeating: "ignored\n", count: 18_000)
        try Data(replaced.utf8).write(to: log, options: .atomic)
        precondition(load().today.count == 3)
        try Data(legacy.utf8).write(to: log)
        precondition(load().today.after == 672 && load().today.count == 3)
        try Data(replaced.utf8).write(to: log)
        precondition(load().today.after == 729 && load().today.count == 3)
        try append(line(20, "ws-rewrite", transfer + #","full_kept":7,"removed":12"#))
        let recent = load()
        precondition(recent.last?.full == 7 && recent.last?.removed == 12)
        precondition(recent.last?.thumbs == 0 && recent.last?.placeholders == 0)
        try append(line(21, "rewrite", transfer + #","full_kept":4,"thumbs":9,"removed":0,"placeholder":0"#))
        let thumbOnly = load().last
        precondition(thumbOnly?.removed == 0 && thumbOnly?.thumbs == 9 && thumbOnly?.full == 4)
        let earlierCount = load().today.count
        try append(line(21, "rewrite", #","wire_before":2000,"wire_after":120,"removed":3"#))
        let tied = reader.load(now: start.addingTimeInterval(100), eventsOnly: true)
        precondition(tied.today.count == earlierCount + 1 && tied.last?.before == 2000 && tied.last?.removed == 3)
        try append(line(22, "ws-rewrite", transfer + #","full_kept":3,"thumbs":4,"removed":5,"placeholders":0"#))
        let aged = load().last
        precondition(aged?.full == 3 && aged?.thumbs == 4 && aged?.removed == 5 && aged?.placeholders == 0)
        try append(line(23, "rewrite", transfer + #","placeholder":7"#))
        let historical = load().last
        precondition(historical?.placeholders == 7 && historical?.removed == nil)
        try Data(line(22, "rewrite", transfer).utf8).write(to: log, options: .atomic)
        let rotated = reader.load(now: start.addingTimeInterval(100), eventsOnly: true)
        precondition(rotated.last?.date == start.addingTimeInterval(22) && rotated.today.count == 3)
        try append("\n")
        _ = load()
        let newRows = line(23, "rewrite", transfer) + line(24, "rewrite", transfer)
        try Data(newRows.utf8).write(to: log)
        let regrown = reader.load(now: start.addingTimeInterval(100), eventsOnly: true)
        precondition(regrown == StatsReader(directory: scratch).load(now: start.addingTimeInterval(100)))
        // Legacy and current copies of the same transfer share one count. A
        // richer copy can fill in token coverage without adding its bytes again.
        let sparse = line(25, "rewrite",
            #","transport":"websocket","bytes_before":1000,"bytes_after":257,"full_kept":2,"placeholder":0"#)
        let rich = line(25, "ws-rewrite",
            transfer + #","full_kept":2,"ms":50,"tok_before":2000,"tok_after":200,"placeholders":0,"removed":9"#)
        let reordered = line(25, "ws-rewrite",
            #","removed":9,"tok_after":200,"ms":50,"full_kept":2,"tok_before":2000"# + transfer)
        try append(sparse)
        let partialStats = load()
        try append(rich + reordered + sparse)
        let merged = load()
        precondition(merged.today.count == regrown.today.count + 1 && merged.today.before == partialStats.today.before)
        precondition(merged.today.tokenCount == regrown.today.tokenCount + 1)
        precondition(merged.week.tokBefore == regrown.week.tokBefore + 2000 && merged.last?.removed == 9)
        // Same time, transport and lengths, but different image and token totals.
        let second = line(25, "ws-rewrite",
            transfer + #","full_kept":5,"ms":50,"tok_before":5000,"tok_after":200,"removed":9"#)
        try append(second + second)
        let distinct = reader.load(now: start.addingTimeInterval(100), eventsOnly: true)
        precondition(distinct.today.count == regrown.today.count + 2 && distinct.last?.full == 5)
        precondition(distinct.today.before == regrown.today.before + 2000 && distinct.today.after == regrown.today.after + 514)
        precondition(distinct.today.tokBefore == regrown.today.tokBefore + 7000)
        try fm.copyItem(at: log, to: archive.appendingPathComponent("events.later.jsonl"))
        precondition(load() == distinct)
        print(
            "OK · exact transfer bytes, token coverage, failures, skips, old formats, incomplete lines, rotation, duplicates, truncation, local day and Monday"
        )
    }
}
