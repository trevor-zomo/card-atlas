#if os(macOS)
import AppKit
import CardGradingKit
import Darwin
import Foundation

/// Launches and manages the local Python `card-grading-app` engine on macOS and advertises it via Bonjour (`_cardgrading._tcp.`).
@MainActor
public final class LocalServerManager: NSObject, ObservableObject {
    public enum Status: Equatable {
        case stopped
        case starting
        case running(external: Bool)
        case error(String)

        public var isRunning: Bool {
            if case .running = self { return true }
            return false
        }

        public var description: String {
            switch self {
            case .stopped: "Stopped"
            case .starting: "Starting server..."
            case .running(let ext): ext ? "Connected to running server" : "Running"
            case .error(let msg): "Error: \(msg)"
            }
        }
    }

    @Published public private(set) var status: Status = .stopped
    @Published public private(set) var logLines: [String] = []
    @Published public private(set) var lanURLs: [String] = []
    @Published public private(set) var bonjourPublished: Bool = false

    @Published public var libraryPath: String {
        didSet { UserDefaults.standard.set(libraryPath, forKey: Keys.libraryPath) }
    }
    @Published public var executablePath: String {
        didSet { UserDefaults.standard.set(executablePath, forKey: Keys.executablePath) }
    }
    @Published public var port: Int {
        didSet { UserDefaults.standard.set(port, forKey: Keys.port) }
    }
    @Published public var shareOnLAN: Bool {
        didSet { UserDefaults.standard.set(shareOnLAN, forKey: Keys.shareOnLAN) }
    }
    @Published public var modelURLs: String {
        didSet { UserDefaults.standard.set(modelURLs, forKey: Keys.modelURLs) }
    }
    @Published public var lanToken: String {
        didSet { UserDefaults.standard.set(lanToken, forKey: Keys.lanToken) }
    }

    private var process: Process?
    private var outputPipe: Pipe?
    private var netService: NetService?
    private var terminationObserver: NSObjectProtocol?

    private enum Keys {
        static let libraryPath = "cardgrading.mac.libraryPath"
        static let executablePath = "cardgrading.mac.executablePath"
        static let port = "cardgrading.mac.port"
        static let shareOnLAN = "cardgrading.mac.shareOnLAN"
        static let modelURLs = "cardgrading.mac.modelURLs"
        static let lanToken = "cardgrading.mac.lanToken"
    }

    public override init() {
        let defaults = UserDefaults.standard
        let repoRoot = Self.discoverRepoRoot()

        self.libraryPath = defaults.string(forKey: Keys.libraryPath)
            ?? Self.defaultLibraryPath(repoRoot: repoRoot)
        self.executablePath = defaults.string(forKey: Keys.executablePath)
            ?? Self.defaultExecutablePath(repoRoot: repoRoot)
        let savedPort = defaults.integer(forKey: Keys.port)
        self.port = savedPort > 0 ? savedPort : 8765
        if defaults.object(forKey: Keys.shareOnLAN) == nil {
            self.shareOnLAN = true
        } else {
            self.shareOnLAN = defaults.bool(forKey: Keys.shareOnLAN)
        }
        self.modelURLs = defaults.string(forKey: Keys.modelURLs)
            ?? "http://localhost:8001,http://localhost:8002"
        self.lanToken = defaults.string(forKey: Keys.lanToken) ?? ""
        super.init()

        self.lanURLs = Self.detectLANURLs(port: self.port)
        self.terminationObserver = NotificationCenter.default.addObserver(
            forName: NSApplication.willTerminateNotification,
            object: nil,
            queue: .main
        ) { [weak self] _ in
            MainActor.assumeIsolated {
                self?.stop()
            }
        }
    }

    public var localURLString: String {
        "http://127.0.0.1:\(port)"
    }

    // MARK: - Lifecycle

    public func ensureRunning(store: AppStore) async {
        lanURLs = Self.detectLANURLs(port: port)
        store.serverURLString = localURLString
        store.authToken = lanToken

        // If a server is already responding on this port (e.g., started from terminal), attach cleanly
        if process == nil, let ping = try? await APIClient(baseURL: URL(string: localURLString)!, token: lanToken).ping(), ping.ok {
            status = .running(external: true)
            appendLog("Attached to existing Card Grading server at \(localURLString) (\(ping.libraryName))")
            if shareOnLAN {
                publishBonjour(libraryName: ping.libraryName)
            }
            return
        }

        await start(store: store)
    }

    public func start(store: AppStore) async {
        stop()
        lanURLs = Self.detectLANURLs(port: port)
        status = .starting

        let resolvedExec = resolveExecutable()
        guard let resolvedExec else {
            let msg = "Could not find 'card-grading-app'. Set its path in Tools → Mac Server."
            status = .error(msg)
            appendLog(msg)
            return
        }

        let libURL = URL(fileURLWithPath: (libraryPath as NSString).expandingTildeInPath)
        try? FileManager.default.createDirectory(at: libURL, withIntermediateDirectories: true)

        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: resolvedExec)
        var args = [
            "--library", libURL.path,
            "--port", String(port),
            "--host", shareOnLAN ? "0.0.0.0" : "127.0.0.1",
            "--no_browser",
        ]
        let trimmedURLs = modelURLs.trimmingCharacters(in: .whitespacesAndNewlines)
        if !trimmedURLs.isEmpty {
            args += ["--url", trimmedURLs]
        }
        let trimmedToken = lanToken.trimmingCharacters(in: .whitespacesAndNewlines)
        if !trimmedToken.isEmpty {
            args += ["--token", trimmedToken]
        }
        proc.arguments = args

        // Ensure Homebrew / SANE scanimage is on PATH when launched as a double-clicked .app
        var env = ProcessInfo.processInfo.environment
        let extraPaths = ["/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin"]
        let currentPath = env["PATH"] ?? ""
        let combinedPath = (extraPaths + [currentPath]).filter { !$0.isEmpty }.joined(separator: ":")
        env["PATH"] = combinedPath
        env["PYTHONUNBUFFERED"] = "1"
        proc.environment = env

        let pipe = Pipe()
        proc.standardOutput = pipe
        proc.standardError = pipe
        outputPipe = pipe

        pipe.fileHandleForReading.readabilityHandler = { [weak self] handle in
            let data = handle.availableData
            guard !data.isEmpty, let chunk = String(data: data, encoding: .utf8) else { return }
            Task { @MainActor [weak self] in
                for line in chunk.split(whereSeparator: \.isNewline) {
                    self?.appendLog(String(line))
                }
            }
        }

        proc.terminationHandler = { [weak self] terminated in
            Task { @MainActor [weak self] in
                guard let self else { return }
                self.outputPipe?.fileHandleForReading.readabilityHandler = nil
                self.outputPipe = nil
                if self.process === terminated {
                    self.process = nil
                    self.stopBonjour()
                    if terminated.terminationStatus != 0 && self.status != .stopped {
                        self.status = .error("Server exited (code \(terminated.terminationStatus))")
                    } else if self.status != .stopped {
                        self.status = .stopped
                    }
                }
            }
        }

        do {
            try proc.run()
            process = proc
            appendLog("Started \(resolvedExec) on \(shareOnLAN ? "0.0.0.0" : "127.0.0.1"):\(port)")
        } catch {
            status = .error(error.localizedDescription)
            appendLog("Failed to launch server: \(error.localizedDescription)")
            return
        }

        // Wait up to 6 seconds for /api/ping to respond
        store.serverURLString = localURLString
        store.authToken = trimmedToken
        let client = APIClient(baseURL: URL(string: localURLString)!, token: trimmedToken)
        for _ in 0 ..< 30 {
            if let ping = try? await client.ping(), ping.ok {
                status = .running(external: false)
                if shareOnLAN {
                    publishBonjour(libraryName: ping.libraryName)
                }
                await store.refresh()
                return
            }
            if process?.isRunning == false {
                break
            }
            try? await Task.sleep(for: .milliseconds(200))
        }
        if case .starting = status {
            status = .error("Server did not respond on port \(port)")
        }
    }

    public func restart(store: AppStore) async {
        await start(store: store)
    }

    public func stop() {
        stopBonjour()
        outputPipe?.fileHandleForReading.readabilityHandler = nil
        outputPipe = nil
        if let proc = process {
            process = nil
            if proc.isRunning {
                proc.terminate()
            }
        }
        status = .stopped
    }

    // MARK: - Bonjour Advertising

    private func publishBonjour(libraryName: String) {
        stopBonjour()
        let hostName = Host.current().localizedName ?? ProcessInfo.processInfo.hostName
        let serviceName = libraryName.isEmpty ? hostName : "\(hostName) — \(libraryName)"
        let service = NetService(
            domain: cardGradingBonjourDomain,
            type: cardGradingBonjourType,
            name: serviceName,
            port: Int32(port)
        )
        service.delegate = self
        let txt: [String: Data] = [
            "library": Data(libraryName.utf8),
            "version": Data("1".utf8),
        ]
        service.setTXTRecord(NetService.data(fromTXTRecord: txt))
        service.publish()
        netService = service
    }

    private func stopBonjour() {
        netService?.stop()
        netService = nil
        bonjourPublished = false
    }

    private func appendLog(_ line: String) {
        logLines.append(line)
        if logLines.count > 120 {
            logLines.removeFirst(logLines.count - 120)
        }
    }

    // MARK: - Path & Network Discovery

    private func resolveExecutable() -> String? {
        let fm = FileManager.default
        let expanded = (executablePath as NSString).expandingTildeInPath
        if !expanded.isEmpty && fm.isExecutableFile(atPath: expanded) {
            return expanded
        }
        let repo = Self.discoverRepoRoot()
        let candidates = [
            repo.map { ($0 as NSString).appendingPathComponent(".venv/bin/card-grading-app") },
            "/opt/homebrew/bin/card-grading-app",
            "/usr/local/bin/card-grading-app",
        ].compactMap { $0 }
        return candidates.first { fm.isExecutableFile(atPath: $0) }
    }

    private static func discoverRepoRoot() -> String? {
        let fm = FileManager.default
        if let configured = Bundle.main.object(forInfoDictionaryKey: "CardGradingRepoPath") as? String,
           fm.fileExists(atPath: (configured as NSString).appendingPathComponent("pyproject.toml")) {
            return configured
        }
        var current = URL(fileURLWithPath: FileManager.default.currentDirectoryPath)
        for _ in 0 ..< 5 {
            if fm.fileExists(atPath: current.appendingPathComponent("pyproject.toml").path) {
                return current.path
            }
            current.deleteLastPathComponent()
        }
        var bundleParent = Bundle.main.bundleURL.deletingLastPathComponent()
        for _ in 0 ..< 5 {
            if fm.fileExists(atPath: bundleParent.appendingPathComponent("pyproject.toml").path) {
                return bundleParent.path
            }
            bundleParent.deleteLastPathComponent()
        }
        return nil
    }

    private static func defaultLibraryPath(repoRoot: String?) -> String {
        let fm = FileManager.default
        if let repoRoot {
            let repoLib = (repoRoot as NSString).appendingPathComponent("my_cards")
            if fm.fileExists(atPath: repoLib) {
                return repoLib
            }
        }
        let docs = fm.urls(for: .documentDirectory, in: .userDomainMask).first
            ?? URL(fileURLWithPath: NSHomeDirectory())
        return docs.appendingPathComponent("CardLibrary").path
    }

    private static func defaultExecutablePath(repoRoot: String?) -> String {
        if let repoRoot {
            let venv = (repoRoot as NSString).appendingPathComponent(".venv/bin/card-grading-app")
            if FileManager.default.isExecutableFile(atPath: venv) {
                return venv
            }
        }
        return "/opt/homebrew/bin/card-grading-app"
    }

    public static func detectLANURLs(port: Int) -> [String] {
        var addresses: [String] = []
        var ifaddr: UnsafeMutablePointer<ifaddrs>?
        guard getifaddrs(&ifaddr) == 0, let firstAddr = ifaddr else { return [] }
        defer { freeifaddrs(ifaddr) }

        var ptr: UnsafeMutablePointer<ifaddrs>? = firstAddr
        while let current = ptr {
            let interface = current.pointee
            let flags = Int32(interface.ifa_flags)
            let isUp = (flags & IFF_UP) != 0 && (flags & IFF_RUNNING) != 0 && (flags & IFF_LOOPBACK) == 0
            if isUp, let addr = interface.ifa_addr, addr.pointee.sa_family == UInt8(AF_INET) {
                let name = String(cString: interface.ifa_name)
                if name.hasPrefix("en") || name.hasPrefix("utun") {
                    var hostname = [CChar](repeating: 0, count: Int(NI_MAXHOST))
                    if getnameinfo(addr, socklen_t(addr.pointee.sa_len), &hostname, socklen_t(hostname.count),
                                   nil, 0, NI_NUMERICHOST) == 0 {
                        let bytes = hostname.prefix { $0 != 0 }.map { UInt8(bitPattern: $0) }
                        let ip = String(decoding: bytes, as: UTF8.self)
                        if !ip.hasPrefix("169.254.") {
                            addresses.append("http://\(ip):\(port)")
                        }
                    }
                }
            }
            ptr = interface.ifa_next
        }
        return Array(NSOrderedSet(array: addresses)) as? [String] ?? addresses
    }
}

extension LocalServerManager: @preconcurrency NetServiceDelegate {
    public func netServiceDidPublish(_ sender: NetService) {
        bonjourPublished = true
        appendLog("Bonjour advertised '\(sender.name)' on \(cardGradingBonjourType)")
    }

    public func netService(_ sender: NetService, didNotPublish errorDict: [String: NSNumber]) {
        bonjourPublished = false
        appendLog("Bonjour publish warning: \(errorDict)")
    }
}
#endif
