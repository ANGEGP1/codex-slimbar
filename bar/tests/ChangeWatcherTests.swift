import Foundation

@main @MainActor struct ChangeWatcherTests {
    static func main() throws {
        precondition(Thread.isMainThread)
        let fm = FileManager.default
        let base = fm.temporaryDirectory.appendingPathComponent("slim-watch-" + UUID().uuidString)
        let logs = base.appendingPathComponent("logs")
        let state = base.appendingPathComponent("state")
        let events = logs.appendingPathComponent("events.jsonl")
        let frames = logs.appendingPathComponent("ws-frames.jsonl")
        let health = state.appendingPathComponent("health.json")
        let pause = base.appendingPathComponent("PAUSE")
        try fm.createDirectory(at: logs, withIntermediateDirectories: true)
        try fm.createDirectory(at: state, withIntermediateDirectories: true)
        defer { try? fm.removeItem(at: base) }

        var changes = 0
        var last: ChangeWatcher.Change?
        let watcher = ChangeWatcher(directory: base) { change in
            precondition(Thread.isMainThread, "Change callback must be delivered on the main thread")
            last = change
            changes += 1
        }
        func run(_ seconds: TimeInterval) {
            RunLoop.main.run(until: Date().addingTimeInterval(seconds))
        }
        func expectChange(_ label: String, _ action: () throws -> Void) rethrows {
            let prior = changes
            try action()
            let deadline = Date().addingTimeInterval(1)
            while changes == prior && Date() < deadline { run(0.01) }
            precondition(changes > prior, "No update after " + label)
            // File and parent-directory events for the same write may be coalesced.
            run(0.18)
        }
        func expectQuiet(_ label: String, _ action: () throws -> Void) rethrows {
            let prior = changes
            try action()
            run(0.50)
            precondition(changes == prior, "Unexpected update after " + label)
        }
        func append(_ data: Data, to url: URL) throws {
            let handle = try FileHandle(forWritingTo: url)
            defer { try? handle.close() }
            try handle.seekToEnd()
            try handle.write(contentsOf: data)
        }
        func row(_ t: Int) -> Data {
            Data("{\"event\":\"ws-rewrite\",\"t\":\(t),\"wire_before\":7000000,\"wire_after\":1500000,\"full_kept\":4,\"removed\":9}\n".utf8)
        }

        watcher.start()
        run(0.25)
        try expectQuiet("unrelated files created") {
            try Data("{}\n".utf8).write(to: frames)
            try Data().write(to: state.appendingPathComponent("other"))
            try Data().write(to: base.appendingPathComponent("other"))
        }
        try expectChange("first events file") { try row(1).write(to: events) }
        try expectChange("append") { try append(row(2), to: events) }
        try expectChange("atomic replacement") { try row(3).write(to: events, options: .atomic) }
        try expectChange("append to replaced file") { try append(row(4), to: events) }
        try expectChange("delete events file") { try fm.removeItem(at: events) }
        try expectChange("recreate events file") { try row(5).write(to: events) }
        try expectChange("append to recreated file") { try append(row(6), to: events) }
        precondition(last == .events)
        let archive = logs.appendingPathComponent("archive")
        let historical = archive.appendingPathComponent("events.past.jsonl")
        try expectChange("first restored archive") {
            try fm.createDirectory(at: archive, withIntermediateDirectories: true)
            try row(1).write(to: historical)
        }
        precondition(last == .all)
        try expectQuiet("unrelated archive") {
            try row(1).write(to: archive.appendingPathComponent("ws-frames.past.jsonl"))
        }
        try expectChange("replace archive") { try row(2).write(to: historical, options: .atomic) }
        precondition(last == .all)
        try expectChange("delete archive") { try fm.removeItem(at: historical) }
        precondition(last == .all)
        try expectChange("create health file") { try Data(#"{"status":"OK"}"#.utf8).write(to: health) }
        precondition(last == .all)
        try expectChange("replace health file") {
            try Data(#"{"status":"FAIL"}"#.utf8).write(to: health, options: .atomic)
        }
        try expectChange("log append and pause in one interval") {
            try append(row(7), to: events)
            try Data().write(to: pause)
        }
        precondition(last == .all)
        try expectChange("resume") { try fm.removeItem(at: pause) }
        try expectQuiet("WebSocket traffic and unrelated atomic write") {
            try append(Data("{}\n".utf8), to: frames)
            try Data("new".utf8).write(to: state.appendingPathComponent("other"), options: .atomic)
        }
        watcher.stop()
        try expectQuiet("stop") {
            try append(row(7), to: events)
            try fm.removeItem(at: health)
            try Data().write(to: pause)
        }
        // The menu may precede the standalone launcher, including on first use.
        let missing = base.appendingPathComponent("missing/state/codex-slim")
        let marker = missing.appendingPathComponent("runtime.json")
        let standalone = ChangeWatcher(directory: missing, standalone: true) { change in
            precondition(Thread.isMainThread)
            last = change
            changes += 1
        }
        standalone.start()
        run(0.15)
        precondition(!fm.fileExists(atPath: missing.path))
        try expectChange("initial standalone launch") {
            try fm.createDirectory(at: missing, withIntermediateDirectories: true)
            try Data("{}".utf8).write(to: marker, options: .atomic)
        }
        precondition(last == .all)
        try expectChange("standalone mode change") {
            try Data("{}".utf8).write(to: marker, options: .atomic)
        }
        let child = Process()
        child.executableURL = URL(fileURLWithPath: "/bin/sleep")
        child.arguments = ["0.25"]
        try child.run()
        expectChange("launcher exit without marker cleanup") {
            standalone.observeProcess(child.processIdentifier)
        }
        child.waitUntilExit()
        precondition(last == .all)
        standalone.observeProcess(nil)
        try expectChange("standalone shutdown") { try fm.removeItem(at: marker) }
        standalone.stop()
        print("Change watcher tests passed for filtering, append, replacement, recreation, pause and stop.")
    }
}
