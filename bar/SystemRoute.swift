// One request per process. Only an origin is accepted. Never echo request
// URLs, PAC sources, diagnostics from CFNetwork, or credentials.
import Foundation
import CFNetwork
import Darwin

enum RouteError: String, Error {
    case invalidTarget = "invalid_target"
    case noSettings = "no_settings"
    case invalidConfig = "invalid_config"
    case unsupported = "unsupported_proxy"
    case scoped = "ambiguous_scope"
    case wpad = "wpad_unresolved"
    case pacFailed = "pac_failed"
    case pacTimeout = "pac_timeout"
}

struct SystemRoute: Encodable, Equatable {
    let type: String
    var host: String?
    var port: Int?

    typealias Settings = [String: Any]
    typealias Evaluator = (Settings, URL) throws -> [Settings]

    static func origin(_ input: String) throws -> URL {
        guard input.utf8.count <= 1024,
              !input.contains(where: { $0.isWhitespace || $0.isNewline }),
              let parts = URLComponents(string: input),
              let scheme = parts.scheme?.lowercased(), ["http", "https"].contains(scheme),
              parts.user == nil, parts.password == nil, parts.query == nil, parts.fragment == nil,
              parts.percentEncodedPath.isEmpty || parts.percentEncodedPath == "/",
              let host = parts.host, validHost(host) != nil,
              let port = parts.port, (1...65535).contains(port), let url = parts.url
        else { throw RouteError.invalidTarget }
        return url
    }

    private static func validHost(_ value: String) -> String? {
        if value.contains(":") {
            let raw = value.first == "[" && value.last == "]" ? String(value.dropFirst().dropLast()) : value
            var addr = in6_addr()
            return inet_pton(AF_INET6, raw, &addr) == 1 ? raw : nil
        }
        let name = value.hasSuffix(".") ? value.dropLast() : value[...]
        guard !name.isEmpty, name.utf8.count <= 253,
              name.split(separator: ".", omittingEmptySubsequences: false).allSatisfy({ label in
                  (1...63).contains(label.utf8.count) && label.first != "-" && label.last != "-"
                      && label.allSatisfy { $0.isASCII && ($0.isLetter || $0.isNumber || $0 == "-") }
              }) else { return nil }
        return value
    }

    private static func validPort(_ value: Any?) -> Int? {
        guard let number = value as? NSNumber, CFGetTypeID(number) != CFBooleanGetTypeID(),
              let port = number as? Int, (1...65535).contains(port) else { return nil }
        return port
    }

    private static func on(_ key: String, in config: Settings) throws -> Bool {
        guard let flag = config[key] else { return false }
        guard let number = flag as? NSNumber else { throw RouteError.invalidConfig }
        return number.boolValue
    }

    private static func active(_ config: Settings, for scheme: String) throws -> Bool {
        let methods = [scheme.uppercased(), "SOCKS", "ProxyAutoConfig", "ProxyAutoDiscovery"]
        return try methods.contains { try on($0 + "Enable", in: config) }
    }

    private static func candidates(_ url: URL, _ settings: Settings) throws -> [Settings] {
        let values = CFNetworkCopyProxiesForURL(url as CFURL, settings as CFDictionary).takeRetainedValue()
        guard let result = values as? [Settings], !result.isEmpty else { throw RouteError.invalidConfig }
        return result
    }

    private static func ignores(_ target: URL, _ config: Settings) throws -> Bool {
        // Ask CFNetwork to match macOS host patterns and CIDR rules, without
        // contacting a proxy or relying on a hand-written pattern matcher.
        var test: Settings = ["HTTPEnable": 1, "HTTPProxy": "proxy.invalid", "HTTPPort": 80,
                              "HTTPSEnable": 1, "HTTPSProxy": "proxy.invalid", "HTTPSPort": 80]
        for key in ["ExceptionsList", "ExcludeSimpleHostnames"] { test[key] = config[key] }
        let entry = try candidates(target, test)[0]
        return entry[kCFProxyTypeKey as String] as? String == kCFProxyTypeNone as String
    }

    static func resolve(_ url: URL, settings: Settings, pac: Evaluator = PAC.evaluate) throws -> SystemRoute {
        guard let scheme = url.scheme, ["http", "https"].contains(scheme) else { throw RouteError.invalidTarget }
        // CFNetwork can synthesize DIRECT for an enabled proxy lacking a
        // hostname and default port 80 for a missing port. Reject both.
        for method in [scheme.uppercased(), "SOCKS"] where try on(method + "Enable", in: settings) {
            guard let host = settings[method + "Proxy"] as? String, validHost(host) != nil,
                  validPort(settings[method + "Port"]) != nil else { throw RouteError.invalidConfig }
        }
        return try select(candidates(url, settings), for: url, settings: settings, pac: pac)
    }

    static func select(_ entries: [Settings], for url: URL, settings: Settings,
                       pac: Evaluator = PAC.evaluate) throws -> SystemRoute {
        guard let first = entries.first, let scheme = url.scheme else { throw RouteError.invalidConfig }
        let kind = first[kCFProxyTypeKey as String] as? String
        if kind == kCFProxyTypeAutoConfigurationURL as String ||
            kind == kCFProxyTypeAutoConfigurationJavaScript as String {
            // Never advance to an implicit DIRECT fallback on script failure.
            let result = try pac(first, url)
            guard let selected = result.first else { throw RouteError.pacFailed }
            return try decode(selected)
        }
        let route = try decode(first)
        if try on("ProxyAutoConfigEnable", in: settings) { throw RouteError.pacFailed }
        if route.type == "direct" {
            if try ignores(url, settings) { return route }
            // WPAD is usable if macOS returned a concrete PAC URL/script above.
            // Do not guess a discovery hostname or contact a guessed PAC server.
            if try on("ProxyAutoDiscoveryEnable", in: settings) { throw RouteError.wpad }
            if try active(settings, for: scheme) { throw RouteError.invalidConfig }
            if let raw = settings["__SCOPED__"] {
                guard let scopes = raw as? [String: Settings] else { throw RouteError.scoped }
                for scope in scopes.values where try active(scope, for: scheme) {
                    if try !ignores(url, scope) { throw RouteError.scoped }
                }
            }
            if let raw = settings["__SUPPLEMENTAL__"] {
                guard let list = raw as? [Settings] else { throw RouteError.scoped }
                for scope in list where try active(scope, for: scheme) { throw RouteError.scoped }
            }
        }
        return route
    }

    static func decode(_ entry: Settings) throws -> SystemRoute {
        guard entry[kCFProxyUsernameKey as String] == nil, entry[kCFProxyPasswordKey as String] == nil,
              let kind = entry[kCFProxyTypeKey as String] as? String else { throw RouteError.unsupported }
        let type: String
        if kind == kCFProxyTypeNone as String {
            return SystemRoute(type: "direct")
        } else if kind == kCFProxyTypeHTTP as String || kind == kCFProxyTypeHTTPS as String {
            // kCFProxyTypeHTTPS means a tunnelling HTTP proxy (CONNECT).
            type = "http"
        } else if kind == kCFProxyTypeSOCKS as String {
            if let version = entry[kCFStreamPropertySOCKSVersion as String] as? String,
               version != kCFStreamSocketSOCKSVersion5 as String { throw RouteError.unsupported }
            type = "socks"
        } else { throw RouteError.unsupported }
        guard let value = entry[kCFProxyHostNameKey as String] as? String, let host = validHost(value),
              let port = validPort(entry[kCFProxyPortNumberKey as String]) else { throw RouteError.invalidConfig }
        return SystemRoute(type: type, host: host, port: port)
    }
}

enum PAC {
    typealias Settings = SystemRoute.Settings
    private final class Reply {
        var entries: [Settings]?
        var complete = false
    }

    private static let callback: CFProxyAutoConfigurationResultCallback = { info, list, error in
        let reply = Unmanaged<Reply>.fromOpaque(info).takeUnretainedValue()
        if error == nil { reply.entries = list as? [Settings] }
        reply.complete = true
    }

    static func evaluate(_ entry: Settings, target: URL) throws -> [Settings] {
        try execute(entry, target: target, timeout: 4)
    }

    static func execute(_ entry: Settings, target: URL, timeout: TimeInterval) throws -> [Settings] {
        let deadline = ProcessInfo.processInfo.systemUptime + timeout
        let reply = Reply()
        var context = CFStreamClientContext()
        context.info = Unmanaged.passUnretained(reply).toOpaque()
        let source: CFRunLoopSource
        if let url = entry[kCFProxyAutoConfigurationURLKey as String] as? URL,
           url.user == nil, url.password == nil {
            if url.isFileURL {
                // The URL PAC API rejects file: URLs on some macOS versions.
                guard url.host == nil || url.host == "" || url.host == "localhost",
                      let attrs = try? FileManager.default.attributesOfItem(atPath: url.path),
                      attrs[.type] as? FileAttributeType == .typeRegular,
                      let length = attrs[.size] as? Int, (1...1_048_576).contains(length),
                      let script = try? String(contentsOf: url, encoding: .utf8) else { throw RouteError.pacFailed }
                source = CFNetworkExecuteProxyAutoConfigurationScript(script as CFString, target as CFURL, callback, &context)
            } else {
                guard let scheme = url.scheme, ["http", "https"].contains(scheme), url.host?.isEmpty == false
                else { throw RouteError.pacFailed }
                source = CFNetworkExecuteProxyAutoConfigurationURL(url as CFURL, target as CFURL, callback, &context)
            }
        } else if let js = entry[kCFProxyAutoConfigurationJavaScriptKey as String] as? String,
                  !js.isEmpty, js.utf8.count <= 1_048_576 {
            source = CFNetworkExecuteProxyAutoConfigurationScript(js as CFString, target as CFURL, callback, &context)
        } else { throw RouteError.pacFailed }
        let mode = CFRunLoopMode("local.codex-slim.route.pac" as CFString)
        CFRunLoopAddSource(CFRunLoopGetCurrent(), source, mode)
        defer {
            CFRunLoopSourceInvalidate(source)
            withExtendedLifetime(reply) {}
        }
        while !reply.complete {
            let remaining = deadline - ProcessInfo.processInfo.systemUptime
            guard remaining > 0 else { throw RouteError.pacTimeout }
            switch CFRunLoopRunInMode(mode, remaining, true) {
            case .timedOut: throw RouteError.pacTimeout
            case .handledSource: break
            default: throw RouteError.pacFailed
            }
        }
        guard let entries = reply.entries, !entries.isEmpty else { throw RouteError.pacFailed }
        return entries
    }
}

#if !ROUTE_TESTS
private func query() -> Int32 {
    do {
        guard let input = readLine() else { throw RouteError.invalidTarget }
        let url = try SystemRoute.origin(input)
        guard let settings = CFNetworkCopySystemProxySettings()?.takeRetainedValue() as? SystemRoute.Settings
        else { throw RouteError.noSettings }
        let route = try SystemRoute.resolve(url, settings: settings)
        print(String(decoding: try JSONEncoder().encode(route), as: UTF8.self))
        return 0
    } catch {
        let code = (error as? RouteError)?.rawValue ?? "internal_error"
        print("{\"error\":\"\(code)\"}")
        return 1
    }
}
private let processExit: Never = exit(query())
#endif
