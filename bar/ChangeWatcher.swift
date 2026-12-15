import Foundation
import Darwin

/// Event-driven only. Observe parent directories too: atomically replacing
/// a log or health file invalidates the descriptor for its old inode.
final class ChangeWatcher {
    enum Change { case events, all }
    private struct Stamp: Equatable {
        let inode: UInt64
        let size: UInt64
        let modified: Date
        init?(_ path: String) {
            guard let attr = try? FileManager.default.attributesOfItem(atPath: path),
                  let id = attr[.systemFileNumber] as? UInt64,
                  let length = attr[.size] as? UInt64,
                  let date = attr[.modificationDate] as? Date else { return nil }
            inode = id
            size = length
            modified = date
        }
    }
    private let directory: URL
    private let archive: URL
    private let files: [String: Change]
    private let directories: [String]
    private let onChange: (Change) -> Void
    private var sources = [String: DispatchSourceFileSystemObject]()
    private var stamps = [String: Stamp]()
    private var archivedEvents = [String: Stamp]()
    private var pending: DispatchWorkItem?
    private var running = false
    private var process: DispatchSourceProcess?
    private var processID: pid_t?

    init(directory: URL, standalone: Bool = false, onChange: @escaping (Change) -> Void) {
        self.directory = directory
        archive = directory.appendingPathComponent("logs/archive")
        self.onChange = onChange
        let state = standalone ? ["runtime.json"] : ["state/health.json", "state/proxy.mode", "state/pause.by"]
        var watched: [String: Change] = [directory.appendingPathComponent("logs/events.jsonl").path: .events]
        for file in state + ["PAUSE"] {
            watched[directory.appendingPathComponent(file).path] = .all
        }
        files = watched
        directories = (standalone ? ["", "logs", "logs/archive"] : ["", "logs", "logs/archive", "state"]).map {
            directory.appendingPathComponent($0).path
        }
    }

    func start() {
        guard !running else { return }
        running = true
        rescan(notify: false)
    }

    // An abruptly terminated launcher cannot remove runtime.json.
    func observeProcess(_ pid: pid_t?) {
        guard running, pid != processID else { return }
        process?.cancel()
        process = nil
        processID = pid
        guard let pid, pid > 1 else { return }
        let source = DispatchSource.makeProcessSource(identifier: pid, eventMask: .exit, queue: .main)
        source.setEventHandler { [weak self] in
            guard let self, self.running, self.processID == pid else { return }
            self.onChange(.all)
        }
        source.setRegistrationHandler { [weak self] in
            // Close the race between the background probe and registration.
            guard let self, self.running, self.processID == pid, kill(pid, 0) != 0 else { return }
            self.onChange(.all)
        }
        process = source
        source.resume()
    }

    private func listen(_ path: String) {
        let fd = open(path, O_EVTONLY | O_CLOEXEC)
        guard fd >= 0 else { return }
        let source = DispatchSource.makeFileSystemObjectSource(
            fileDescriptor: fd, eventMask: [.write, .extend, .delete, .rename, .revoke], queue: .main)
        source.setEventHandler { [weak self] in self?.schedule() }
        source.setCancelHandler { close(fd) }
        sources[path] = source
        source.resume()
    }

    private func schedule() {
        guard running, pending == nil else { return }
        // Coalesce truncate/write and rename/create notifications. Do not keep
        // pushing back the delivery time while the file is being written.
        let task = DispatchWorkItem { [weak self] in
            guard let self, self.running else { return }
            self.pending = nil
            self.rescan(notify: true)
        }
        pending = task
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.08, execute: task)
    }

    private func rescan(notify: Bool) {
        var change: Change?
        var paths = directories + files.keys
        // A first launch of the menu can precede creation of the state tree.
        // Watch its nearest existing ancestor only until the tree appears.
        if !FileManager.default.fileExists(atPath: directory.path) {
            var parent = directory.deletingLastPathComponent()
            while parent.path != "/" && !FileManager.default.fileExists(atPath: parent.path) {
                parent.deleteLastPathComponent()
            }
            paths.append(parent.path)
        }
        for path in stamps.keys.filter({ !paths.contains($0) }) {
            sources.removeValue(forKey: path)?.cancel()
            stamps.removeValue(forKey: path)
        }
        for path in paths {
            let previous = stamps[path]
            let current = Stamp(path)
            if current?.inode != previous?.inode {
                sources.removeValue(forKey: path)?.cancel()
            }
            if current != nil && sources[path] == nil { listen(path) }
            if let kind = files[path], previous != current, change != .all {
                change = kind
            }
            // Restored and rotated archives can appear without a write to the
            // live log. Only inspect the archive list on directory changes.
            if path == archive.path, previous != current {
                var entries = [String: Stamp]()
                if let names = try? FileManager.default.contentsOfDirectory(atPath: path) {
                    for name in names where name.hasPrefix("events.") && name.hasSuffix(".jsonl") {
                        entries[name] = Stamp(archive.appendingPathComponent(name).path)
                    }
                }
                if entries != archivedEvents { change = .all }
                archivedEvents = entries
            }
            stamps[path] = current
        }
        if notify, let change { onChange(change) }
    }

    func stop() {
        process?.cancel()
        process = nil
        processID = nil
        running = false
        pending?.cancel()
        pending = nil
        for source in sources.values { source.cancel() }
        sources.removeAll()
        stamps.removeAll()
        archivedEvents.removeAll()
    }

    deinit { stop() }
}
