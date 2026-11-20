import Foundation

public let cardGradingBonjourType = "_cardgrading._tcp."
public let cardGradingBonjourDomain = "local."

public struct DiscoveredServer: Identifiable, Equatable, Sendable {
    public var id: String { "\(name)|\(url.absoluteString)" }
    public var name: String
    public var hostName: String
    public var port: Int
    public var libraryName: String
    public var url: URL

    public init(name: String, hostName: String, port: Int, libraryName: String, url: URL) {
        self.name = name
        self.hostName = hostName
        self.port = port
        self.libraryName = libraryName
        self.url = url
    }
}

/// Discovers Mac Card Grading servers advertised over Bonjour (`_cardgrading._tcp.`) on local Wi-Fi.
@MainActor
public final class BonjourDiscovery: NSObject, ObservableObject {
    @Published public private(set) var servers: [DiscoveredServer] = []
    @Published public private(set) var isSearching: Bool = false

    private var browser: NetServiceBrowser?
    private var resolving: [NetService] = []

    public override init() {
        super.init()
    }

    public func start() {
        stop()
        let b = NetServiceBrowser()
        b.delegate = self
        browser = b
        isSearching = true
        b.searchForServices(ofType: cardGradingBonjourType, inDomain: cardGradingBonjourDomain)
    }

    public func stop() {
        browser?.stop()
        browser = nil
        for svc in resolving { svc.stop() }
        resolving.removeAll()
        isSearching = false
    }

    private func upsertResolved(_ service: NetService) {
        guard let rawHost = service.hostName, !rawHost.isEmpty, service.port > 0 else { return }
        let host = rawHost.hasSuffix(".") ? String(rawHost.dropLast()) : rawHost
        guard let url = URL(string: "http://\(host):\(service.port)") else { return }

        var libraryName = ""
        if let txtData = service.txtRecordData() {
            let dict = NetService.dictionary(fromTXTRecord: txtData)
            if let data = dict["library"], let decoded = String(data: data, encoding: .utf8) {
                libraryName = decoded
            }
        }
        let item = DiscoveredServer(
            name: service.name,
            hostName: host,
            port: service.port,
            libraryName: libraryName,
            url: url
        )
        if let idx = servers.firstIndex(where: { $0.name == item.name }) {
            servers[idx] = item
        } else {
            servers.append(item)
            servers.sort { $0.name.localizedCaseInsensitiveCompare($1.name) == .orderedAscending }
        }
    }
}

extension BonjourDiscovery: @preconcurrency NetServiceBrowserDelegate, @preconcurrency NetServiceDelegate {
    public func netServiceBrowser(_ browser: NetServiceBrowser, didFind service: NetService, moreComing: Bool) {
        service.delegate = self
        resolving.append(service)
        service.resolve(withTimeout: 8.0)
    }

    public func netServiceBrowser(_ browser: NetServiceBrowser, didRemove service: NetService, moreComing: Bool) {
        servers.removeAll { $0.name == service.name }
        resolving.removeAll { $0 === service }
    }

    public func netServiceBrowser(_ browser: NetServiceBrowser, didNotSearch errorDict: [String: NSNumber]) {
        isSearching = false
    }

    public func netServiceDidResolveAddress(_ sender: NetService) {
        upsertResolved(sender)
    }
}
