// From bar/: xcrun swiftc -target arm64-apple-macosx13.0 -D PACKAGED Packaged.swift Monitor.swift Stats.swift tests/PackagedTests.swift -o "$TMPDIR/packaged-tests"
// Uses only synthetic files, a disposable child and mock port checks. Never starts Codex.
import Foundation

@main struct PackagedTests {
    static func main() throws {
        let fm = FileManager.default
        let root = fm.temporaryDirectory.appendingPathComponent("Codex SlimBar " + UUID().uuidString)
        defer { try? fm.removeItem(at: root) }
        for path in [".codex", "other", "mitmproxy", "python/bin"] {
            try fm.createDirectory(at: root.appendingPathComponent(path), withIntermediateDirectories: true)
        }
        var first: PackagedSession? = PackagedSession(directory: root)
        let second = PackagedSession(directory: root)
        precondition(first!.acquireLock(in: root) && !second.acquireLock(in: root))
        first = nil
        precondition(second.acquireLock(in: root))
        func write(_ value: String, _ name: String) throws {
            try Data(value.utf8).write(to: root.appendingPathComponent(name), options: .atomic)
        }
        func conflict(_ env: [String: String] = [:], _ system: [String: Any] = [:]) -> String? {
            DesktopRoute.conflict(home: root, environment: env, system: system)
        }
        precondition(conflict() == nil)
        for key in ["http_proxy", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "CODEX_CA_CERTIFICATE", "SSL_CERT_FILE"] {
            let issue = conflict([key: "example.invalid"])
            precondition(issue != nil && issue?.contains("example.invalid") == false)
        }
        precondition(conflict(["NO_PROXY": DesktopRoute.exclusions]) == nil)
        precondition(conflict([:], ["HTTPEnable": 0]) == nil)
        precondition(conflict([:], ["ProxyAutoConfigEnable": 1]) != nil)
        precondition(conflict([:], ["__SCOPED__": ["en0": ["SOCKSEnable": 1]]]) != nil)
        for value in ["", "# HTTPS_PROXY=http://proxy\nNAME=TEST", "SOME_OTHER_PROXY=off"] {
            try write(value, ".codex/.env")
            precondition(conflict() == nil)
        }
        for value in ["  export https_proxy = 'test'", "\u{feff}CODEX_CA_CERTIFICATE=test", "OTHER=1\n'http_proxy'=test"] {
            try write(value, ".codex/.env")
            precondition(conflict() != nil)
            let original = try Data(contentsOf: root.appendingPathComponent(".codex/.env"))
            precondition(original == Data(value.utf8))
        }
        let custom = root.appendingPathComponent("other")
        precondition(conflict(["CODEX_HOME": custom.path]) == nil)
        try fm.createSymbolicLink(at: custom.appendingPathComponent(".env"),
                                  withDestinationURL: root.appendingPathComponent("not-a-config"))
        precondition(conflict(["CODEX_HOME": custom.path]) != nil)

        func route(_ pid: pid_t = 42, _ trial: Bool = true, _ listening: Bool = true) -> [String: String]? {
            DesktopRoute.environment(directory: root, pid: pid, trial: trial) { listening }
        }
        precondition(route() == nil)
        try write(#"{"pid":42,"port":8081,"dry_run":true}"#, "runtime.json")
        precondition(route() == nil)
        let ca = "mitmproxy/mitmproxy-ca-cert.pem"
        let pem = "-----BEGIN CERTIFICATE-----\nexample\n-----END CERTIFICATE-----"
        try write(pem + "\n-----BEGIN PRIVATE KEY-----", ca)
        precondition(route() == nil)
        try write(pem, ca)
        precondition(route(43) == nil && route(42, false) == nil && route(42, true, false) == nil)
        precondition(route() == ["HTTP_PROXY": "http://127.0.0.1:8081", "HTTPS_PROXY": "http://127.0.0.1:8081",
                                 "NO_PROXY": "localhost,127.0.0.1,::1", "CODEX_CA_CERTIFICATE": root.appendingPathComponent(ca).path])
        try write(#"{"pid":42,"port":8888,"dry_run":true}"#, "runtime.json")
        precondition(route() == nil)
        try write("{}", "runtime.json")
        precondition(route() == nil)

        // A shell fixture stands in for the bundled interpreter, including a path with spaces.
        let binary = "python/bin/python3.12"
        try write("""
        #!/bin/sh
        test "$1" = "-IB" && test "$2" = "$HOME/scripts/standalone.py" &&
        test "$CODEX_SLIM_DESKTOP" = "1" || exit 1
        if read -r line; then exit 2; fi
        exit 0
        """, binary)
        try fm.setAttributes([.posixPermissions: 0o700], ofItemAtPath: root.appendingPathComponent(binary).path)
        for trial in [true, false] {
            let pipe = Pipe()
            let process = DesktopRoute.proxy(resources: root, home: root, temp: root, trial: trial, input: pipe)
            precondition(process.arguments?.last == (trial ? "--dry-run" : "--apply"))
            precondition(process.environment?.count == 4 && process.environment?["HTTP_PROXY"] == nil)
            try process.run()
            try pipe.fileHandleForWriting.close()
            process.waitUntilExit()
            precondition(process.terminationStatus == 0)
        }
        print("Packaged tests passed for exclusive launch, inherited settings, .env, PAC, proxy identity, CA, launch flags and stdin EOF.")
    }
}
