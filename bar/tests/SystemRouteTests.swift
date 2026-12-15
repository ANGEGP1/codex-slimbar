// Run with no arguments for deterministic offline checks. Pass --native-pac
// to additionally evaluate synthetic JS using the macOS PAC service. Neither
// mode reads system settings, looks up DNS or connects to a proxy.
import Foundation
import CFNetwork

@main struct SystemRouteTests {
    typealias Settings = SystemRoute.Settings

    static func fails<T>(_ reason: RouteError, _ action: () throws -> T, line: UInt = #line) {
        do { _ = try action(); fatalError("Expected rejection at line \(line)") }
        catch { precondition(error as? RouteError == reason, "Wrong error at line \(line)") }
    }
    static func main() throws {
        let https = try SystemRoute.origin("https://target.example.invalid:443/")
        let http = try SystemRoute.origin("http://target.example.invalid:80/")
        let direct = SystemRoute(type: "direct")
        let web = SystemRoute(type: "http", host: "127.0.0.1", port: 7890)
        let socks = SystemRoute(type: "socks", host: "127.0.0.1", port: 7890)
        let none: Settings = [kCFProxyTypeKey as String: kCFProxyTypeNone]
        let webEntry: Settings = [kCFProxyTypeKey as String:kCFProxyTypeHTTPS, kCFProxyHostNameKey as String:"127.0.0.1",
                                  kCFProxyPortNumberKey as String:7890]
        let pacEntry: Settings = [kCFProxyTypeKey as String:kCFProxyTypeAutoConfigurationURL,
                                  kCFProxyAutoConfigurationURLKey as String:URL(fileURLWithPath: "/synthetic.pac")]
        let secure: Settings = ["HTTPSEnable":1, "HTTPSProxy":"127.0.0.1", "HTTPSPort":7890]
        let sock: Settings = ["SOCKSEnable":1, "SOCKSProxy":"127.0.0.1", "SOCKSPort":7890]
        var mixed = secure.merging(sock) { _, new in new }
        mixed.merge(["HTTPEnable":1, "HTTPProxy":"127.0.0.1", "HTTPPort":7890]) { _, new in new }
        func check(_ config: Settings, _ expected: SystemRoute, _ url: URL = https, line: UInt = #line) throws {
            let actual = try SystemRoute.resolve(url, settings: config) { _,_ in fatalError("Unexpected PAC fetch") }
            precondition(actual == expected, "Wrong route at line \(line)")
        }
        for bad in ["not-an-origin", "ftp://host:80", "https://a:0/", "https://a:65536/", "https://u:p@h:443/",
                    "https://example.invalid:443/secret", "https://h:443/?token=a", "https://h:443/#fragment",
                    "https://not a host:443/", "http://h:80/\n"] {
            fails(.invalidTarget) { try SystemRoute.origin(bad) }
        }
        _ = try SystemRoute.origin("https://[::1]:9443/")
        try check([:], direct)
        try check(secure, web)
        try check(secure, direct, http)
        try check(sock, socks)
        try check(mixed, web, http)
        try check(mixed, web, https)
        var custom = mixed
        custom["HTTPPort"] = 8111
        try check(custom, SystemRoute(type:"http",host:"127.0.0.1",port:8111), http)
        custom["ExceptionsList"] = ["*.example.invalid", "192.0.2.0/24"]
        try check(custom, direct)
        try check(custom, direct, SystemRoute.origin("http://192.0.2.5:8000/"))
        custom["ExcludeSimpleHostnames"] = 1
        try check(custom, direct, SystemRoute.origin("https://printer:443/"))
        try check(custom, web, SystemRoute.origin("https://another.invalid:443/"))
        var v6 = secure
        v6["HTTPSProxy"] = "[::1]"
        try check(v6, SystemRoute(type:"http",host:"::1",port:7890))
        for port in [0, -1, 65536, "7890", true, 0.5] as [Any] {
            var invalid = secure
            invalid["HTTPSPort"] = port
            fails(.invalidConfig) { try SystemRoute.resolve(https, settings:invalid) }
        }
        for bad in [["HTTPSEnable":1], ["SOCKSEnable":true,"SOCKSProxy":"localhost"],
                    ["HTTPSEnable":1,"HTTPSProxy":"user@host","HTTPSPort":8080]] as [Settings] {
            fails(.invalidConfig) { try SystemRoute.resolve(https, settings:bad) }
        }
        fails(.scoped) { try SystemRoute.resolve(https,settings:["__SCOPED__":["en0":secure]]) }
        fails(.scoped) { try SystemRoute.select([none],for:https, settings:["__SCOPED__":"unknown"]) }
        fails(.scoped) { try SystemRoute.select([none],for:https, settings:["__SUPPLEMENTAL__":[sock]]) }
        fails(.unsupported) { try SystemRoute.decode([kCFProxyTypeKey as String:kCFProxyTypeFTP]) }
        fails(.unsupported) { try SystemRoute.decode(webEntry.merging([kCFProxyUsernameKey as String:"ignored"]){_,b in b}) }
        fails(.unsupported) { try SystemRoute.decode([kCFProxyTypeKey as String:kCFProxyTypeSOCKS,
                kCFStreamPropertySOCKSVersion as String:kCFStreamSocketSOCKSVersion4]) }

        // WPAD tests inject the system selection, avoiding any real discovery.
        let wpad: Settings = ["ProxyAutoDiscoveryEnable":1]
        fails(.wpad) { try SystemRoute.select([none],for:https,settings:wpad) }
        let discovered = try SystemRoute.select([pacEntry, none],for:https,settings:wpad) { _,target in
            precondition(target == https)
            return [webEntry, none]
        }
        precondition(discovered == web)
        let pac: Settings = ["ProxyAutoConfigEnable":1, "ProxyAutoConfigURLString":"file:///synthetic.pac"]
        let chosen = try SystemRoute.resolve(https,settings:pac) { entry, _ in
            precondition(entry[kCFProxyAutoConfigurationURLKey as String] is URL)
            return [none, webEntry]
        }
        precondition(chosen == direct)
        fails(.pacFailed) { try SystemRoute.resolve(https,settings:pac) { _,_ in [] } }
        fails(.pacTimeout) { try SystemRoute.resolve(https,settings:pac) { _,_ in throw RouteError.pacTimeout } }
        fails(.pacFailed) { try SystemRoute.select([none],for:https,settings:pac) }

        let js = "function FindProxyForURL(url,host){return host=='target.example.invalid' ? 'PROXY 127.0.0.1:7890; DIRECT' : 'DIRECT';}"
        let script: Settings = ["ProxyAutoConfigEnable":1, "ProxyAutoConfigJavaScript":js]
        let fake = try SystemRoute.resolve(https,settings:script) { entry,_ in
            precondition(entry[kCFProxyAutoConfigurationJavaScriptKey as String] as? String == js)
            return [webEntry]
        }
        precondition(fake == web)
        print("PASS: origin privacy, static HTTP/HTTPS/SOCKS, priority, exceptions, invalid ports, scope, WPAD and PAC selection")
        if CommandLine.arguments.contains("--native-pac") {
            let inlined = try SystemRoute.resolve(https,settings:script)
            precondition(inlined == web)
            let file = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString + ".pac")
            try js.write(to:file,atomically:true,encoding:.utf8)
            defer { try? FileManager.default.removeItem(at:file) }
            let local = try SystemRoute.resolve(https,settings:["ProxyAutoConfigEnable":1,"ProxyAutoConfigURLString":file.absoluteString])
            precondition(local == web)
            let other = try SystemRoute.resolve(SystemRoute.origin("https://other.invalid:443/"), settings:script)
            precondition(other == direct)
            fails(.pacTimeout) {
                try PAC.execute([kCFProxyAutoConfigurationJavaScriptKey as String:js],target:https,timeout:0)
            }
            print("PASS: native offline PAC for synthetic JS, local file, target-dependent DIRECT, and timeout")
        }
    }
}
