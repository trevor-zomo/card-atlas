#if os(macOS)
import AppKit
import Darwin
import Foundation

/// Capture the settings for one start. Later edits apply to the next child.
struct LocalServerLaunch: Equatable {
    let program: String
    let library: URL
    let port: Int
    let token: String
    let shareOnLAN: Bool
    let modelURLs: String
    let macReaderOnly: Bool

    var shared: Bool { shareOnLAN && !macReaderOnly }
    var host: String { shared ? "0.0.0.0" : "127.0.0.1" }
    var address: String { "http://127.0.0.1:\(port)" }
    var portIssue: String? {
        // The CLI can print an ephemeral port. The app must be able to reach
        // this particular child again to check its jobs before a stop or quit.
        (1...65535).contains(port) ? nil : "Choose a local server port from 1 to 65535."
    }
    var arguments: [String] {
        var args = ["--library", library.path, "--port", String(port), "--host", host, "--no_browser"]
        if macReaderOnly {
            // Omitting either URL would select a default model. The server flag
            // also suppresses saved endpoints without rewriting the library.
            args += ["--mac-reader-only", "--url", "", "--grader-url", ""]
        } else if !modelURLs.isEmpty {
            args += ["--url", modelURLs]
        }
        if !token.isEmpty { args += ["--token", token] }
        return args
    }

    func tokenIssue(in environment: [String: String]) -> String? {
        // The Python CLI defaults to this environment value when --token is
        // absent. Public ping would succeed but this manager could never
        // confirm the jobs are idle before Stop, Restart, or Quit.
        guard token.isEmpty, let inherited = environment["CARD_GRADING_APP_TOKEN"],
              !inherited.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return nil }
        return "The server requires an access token. Enter one under This Mac in Tools before starting."
    }

    /// Run the selected installation even when the app was opened from a
    /// development shell. Keep HOME and the scanner configuration unchanged
    /// so all processes of this account still share the same feeder lock.
    func childEnvironment(from parent: [String: String]) -> [String: String] {
        var env = parent
        for key in ["PYTHONHOME", "PYTHONPATH", "PYTHONUSERBASE", "PYTHONEXECUTABLE",
                    "PYTHONPYCACHEPREFIX", "__PYVENV_LAUNCHER__", "CARD_GRADING_APP_TOKEN"] {
            env.removeValue(forKey: key)
        }
        // tokenIssue checks inherited credentials before filtering. An
        // explicit token is supplied only via the launch arguments.
        for key in ["PYTHONNOUSERSITE", "PYTHONSAFEPATH", "PYTHONDONTWRITEBYTECODE", "PYTHONUNBUFFERED"] {
            env[key] = "1"
        }
        let search = ["/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin", parent["PATH"] ?? ""]
        env["PATH"] = search.filter { !$0.isEmpty }.joined(separator: ":")
        return env
    }

    /// Match the release product path used by reader_pipe.installed(). A
    /// successful check is only a prerequisite. The server must confirm the mode.
    func readerSetupIssue(executable: (String) -> Bool) -> String? {
        guard macReaderOnly else { return nil }
        let suffix = "/.venv/bin/card-grading-app"
        guard program.hasPrefix("/"), program.hasSuffix(suffix), executable(program) else {
            return "Choose the current checkout’s .venv/bin/card-grading-app in Server program."
        }
        guard executable(program.dropLast(suffix.count) + "/apple/.build/release/CardAtlasReader") else {
            return "Build the CardAtlasReader release product in the same checkout, then start again."
        }
        return nil
    }

    enum Action: Equatable { case wait, start, attach(PingInfo), occupied }

    @MainActor
    func action(intentional: Bool, probe: () async throws -> PingInfo) async -> Action {
        if macReaderOnly && !intentional { return .wait }
        do {
            let ping = try await probe()
            // Even an apparently compatible server belongs to someone else.
            if macReaderOnly { return .occupied }
            return ping.ok ? .attach(ping) : .start
        } catch is LocalConnectionRefused {
            return .start
        } catch {
            return macReaderOnly ? .occupied : .start
        }
    }

    func accepts(_ ping: PingInfo) -> Bool {
        guard ping.ok else { return false }
        guard macReaderOnly else { return true }
        // Foundation drops /private from /private/tmp and /private/var.
        // Match Python's Path.resolve() on the selected directory. Never
        // follow a path supplied by a listener to establish this match.
        guard ping.macReaderOnly, ping.app == "card-grading",
              let key = ping.libraryKey, !key.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty,
              let resolved = Darwin.realpath(library.path, nil) else { return false }
        defer { free(resolved) }
        return String(validatingCString: resolved) == ping.library
    }
}

/// Manages the CardAtlas backend connection on macOS: defaults to the always-on NAS container,
/// with an optional local Python `card-grading-app` engine mode for direct USB scanner use.
@MainActor
public final class LocalServerManager: NSObject, ObservableObject {
    public enum BackendMode: String, CaseIterable, Identifiable, Sendable {
        case remote
        case local

        public var id: String { rawValue }

        public var title: String {
            switch self {
            case .remote: "A server on the network"
            case .local: "This Mac"
            }
        }
    }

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
            case .starting: "Connecting..."
            case .running(let ext): ext ? "Connected" : "Running on this Mac"
            case .error(let msg): "Error: \(msg)"
            }
        }
    }

    @Published public private(set) var status: Status = .stopped
    @Published public private(set) var logLines: [String] = []
    @Published public private(set) var lanURLs: [String] = []
    @Published public private(set) var bonjourPublished: Bool = false

    @Published public var backendMode: BackendMode {
        didSet { defaults.set(backendMode.rawValue, forKey: Keys.backendMode) }
    }
    @Published public var remoteServerURL: String {
        didSet { defaults.set(remoteServerURL, forKey: Keys.remoteServerURL) }
    }
    @Published public var remoteToken: String {
        didSet { defaults.set(remoteToken, forKey: Keys.remoteToken) }
    }

    @Published public var libraryPath: String {
        didSet { defaults.set(libraryPath, forKey: Keys.libraryPath) }
    }
    @Published public var executablePath: String {
        didSet { defaults.set(executablePath, forKey: Keys.executablePath) }
    }
    @Published public var port: Int {
        didSet { defaults.set(port, forKey: Keys.port) }
    }
    @Published public var shareOnLAN: Bool {
        didSet { defaults.set(shareOnLAN, forKey: Keys.shareOnLAN) }
    }
    @Published public var macReaderOnly: Bool {
        didSet { defaults.set(macReaderOnly, forKey: Keys.macReaderOnly) }
    }
    @Published public private(set) var runningMacReaderOnly = false
    @Published public private(set) var confirmedReaderFolder = ""
    @Published public var modelURLs: String {
        didSet { defaults.set(modelURLs, forKey: Keys.modelURLs) }
    }
    @Published public var lanToken: String {
        didSet { defaults.set(lanToken, forKey: Keys.lanToken) }
    }

    private let defaults: UserDefaults
    private var startup: (id: UUID, task: Task<Void, Never>)?
    private var process: Process?
    private var ownedClient: APIClient?
    private weak var readerStore: AppStore?
    private var outputPipe: Pipe?
    /// How often a server that was just started is asked whether it is there.
    var answerPause: Duration = .milliseconds(200)
    private var netService: NetService?
    private var decidingQuit = false

    private enum Keys {
        static let backendMode = "cardgrading.mac.backendMode"
        static let remoteServerURL = "cardgrading.mac.remoteServerURL"
        static let remoteToken = "cardgrading.mac.remoteToken"
        static let libraryPath = "cardgrading.mac.libraryPath"
        static let executablePath = "cardgrading.mac.executablePath"
        static let port = "cardgrading.mac.port"
        static let shareOnLAN = "cardgrading.mac.shareOnLAN"
        static let macReaderOnly = "cardgrading.mac.macReaderOnly"
        static let modelURLs = "cardgrading.mac.modelURLs"
        static let lanToken = "cardgrading.mac.lanToken"
    }

    public init(defaults: UserDefaults = .standard, setupMacReader: Bool = false) {
        self.defaults = defaults
        let repoRoot = Self.discoverRepoRoot()

        let savedMode = defaults.string(forKey: Keys.backendMode).flatMap(BackendMode.init(rawValue:))
        self.backendMode = setupMacReader ? .local : (savedMode ?? .remote)
        self.remoteServerURL = defaults.string(forKey: Keys.remoteServerURL) ?? AppStore.defaultNASServerURL
        self.remoteToken = defaults.string(forKey: Keys.remoteToken) ?? ""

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
        self.macReaderOnly = setupMacReader || defaults.bool(forKey: Keys.macReaderOnly)
        self.modelURLs = defaults.string(forKey: Keys.modelURLs)
            ?? "http://192.168.4.59:8001"
        self.lanToken = defaults.string(forKey: Keys.lanToken) ?? ""
        super.init()

        if setupMacReader {
            // Keep the next window launch in explicit-start mode, even if the
            // previous preference would auto-start this folder with models.
            defaults.set(true, forKey: Keys.macReaderOnly)
            defaults.set(BackendMode.local.rawValue, forKey: Keys.backendMode)
        }

        self.lanURLs = Self.detectLANURLs(port: self.port)
    }

    /// Whether the app has a server of its own running here, which it can stop.
    public var ownsServer: Bool { process?.isRunning == true }

    /// Whether the server on this Mac was started elsewhere: in a terminal, or by the app before it was ended by
    /// force. The app cannot stop it, and it does not run with the folder, the token and the Wi-Fi setting chosen here.
    public var isServerOfOthers: Bool { backendMode == .local && status == .running(external: true) }

    /// What the server is doing, in a word or two.
    public var statusText: String {
        if backendMode == .local, macReaderOnly, case .error = status { return "Check setup" }
        return isServerOfOthers ? "Started outside the app" : status.description
    }

    public var localURLString: String {
        "http://127.0.0.1:\(port)"
    }

    private var localLaunch: LocalServerLaunch {
        LocalServerLaunch(
            program: (executablePath as NSString).expandingTildeInPath,
            library: URL(fileURLWithPath: (libraryPath as NSString).expandingTildeInPath, isDirectory: true),
            port: port, token: lanToken.trimmingCharacters(in: .whitespacesAndNewlines),
            shareOnLAN: shareOnLAN, modelURLs: modelURLs.trimmingCharacters(in: .whitespacesAndNewlines),
            macReaderOnly: macReaderOnly
        )
    }

    private static func isProgram(_ path: String) -> Bool {
        var directory: ObjCBool = false
        return FileManager.default.fileExists(atPath: path, isDirectory: &directory) && !directory.boolValue
            && FileManager.default.isExecutableFile(atPath: path)
    }

    private func setupIssue(for plan: LocalServerLaunch) -> String? {
        if let issue = plan.portIssue { return issue }
        if plan.macReaderOnly {
            // URL(fileURLWithPath:) would silently turn an empty or relative
            // entry into a folder in the app's working directory.
            let selected = (libraryPath as NSString).expandingTildeInPath
            var directory: ObjCBool = false
            guard selected.hasPrefix("/"), plan.library.standardizedFileURL.path != "/",
                  FileManager.default.fileExists(atPath: selected, isDirectory: &directory), directory.boolValue else {
                return "Choose an existing Library folder on this Mac before starting the reader."
            }
        }
        return plan.readerSetupIssue(executable: Self.isProgram)
    }

    // MARK: - Lifecycle

    /// Windows come and go while the menu bar can still be scanning. Share a launch
    /// (including the port probe) and never terminate an owned process on window open.
    public func ensureRunning(store: AppStore) async {
        await ensureRunning(store: store, intentional: false)
    }

    private func ensureRunning(store: AppStore, intentional: Bool) async {
        if let startup { await startup.task.value; return }
        if backendMode == .local, process?.isRunning == true { return }
        let id = UUID()
        let mode = backendMode
        let plan = localLaunch
        let task = Task {
            guard mode == self.backendMode, mode != .local || plan == self.localLaunch else { return }
            await self.connectOrLaunch(store: store, intentional: intentional)
        }
        startup = (id, task)
        await task.value
        if startup?.id == id { startup = nil }
    }

    private func connectOrLaunch(store: AppStore, intentional: Bool) async {
        guard !Task.isCancelled else { return }
        lanURLs = Self.detectLANURLs(port: port)

        if backendMode == .remote {
            let target = remoteServerURL.trimmingCharacters(in: .whitespacesAndNewlines)
            let effectiveURL = target.isEmpty ? AppStore.defaultNASServerURL : target
            store.serverURLString = effectiveURL
            store.authToken = remoteToken
            status = .starting
            let ping = try? await store.client?.ping()
            guard !Task.isCancelled else { return }
            if let ping, ping.ok {
                status = .running(external: true)
                appendLog("Connected to NAS backend at \(effectiveURL) (\(ping.libraryName))")
            } else {
                status = .error("NAS backend unreachable at \(effectiveURL)")
                appendLog("Could not reach remote backend at \(effectiveURL)")
            }
            return
        }

        let plan = localLaunch
        if plan.macReaderOnly {
            // The app can refresh independently of this launch, even if
            // preflight fails. Disconnect a saved URL before validating it.
            if !intentional && isServerOfOthers { return }
            if !store.serverURLString.isEmpty { store.serverURLString = "" }
        }
        if let issue = plan.portIssue {
            status = .error(issue)
            appendLog(issue)
            return
        }
        guard let url = URL(string: plan.address) else { return }
        if plan.macReaderOnly {
            if intentional {
                if let issue = setupIssue(for: plan) {
                    status = .error(issue)
                    appendLog(issue)
                    return
                }
                status = .starting
            }
        } else {
            store.serverURLString = plan.address
            store.authToken = lanToken
        }
        let action = await plan.action(intentional: intentional) {
            if plan.macReaderOnly {
                return try await store.engineControlClient(at: url, token: "").localEnginePing()
            }
            return try await store.engineControlClient(at: url, token: plan.token).ping()
        }
        guard !Task.isCancelled, process?.isRunning != true, backendMode == .local else { return }
        guard plan == localLaunch else {
            status = .error("The local settings changed. Start the server again.")
            return
        }
        switch action {
        case .wait: return
        case .occupied:
            let message = "Could not confirm port \(plan.port) is free. Check the existing service before starting."
            status = .error(message)
            appendLog(message)
        case .attach(let ping):
            runningMacReaderOnly = ping.macReaderOnly
            confirmedReaderFolder = ping.macReaderOnly ? ping.library : ""
            status = .running(external: true)
            appendLog("Attached to existing CardAtlas server at \(plan.address) (\(ping.libraryName))")
            if plan.shared && !ping.macReaderOnly { publishBonjour(libraryName: ping.libraryName) }
        case .start:
            await launch(plan, store: store)
        }
    }

    public func connectRemote(url: String, token: String, store: AppStore) async -> Bool {
        guard await stopIfIdle(store: store) else { return false }
        backendMode = .remote
        remoteServerURL = url.trimmingCharacters(in: .whitespacesAndNewlines)
        remoteToken = token
        await ensureRunning(store: store)
        await store.refresh()
        return store.connectionStatus.isOnline
    }

    public func switchMode(_ mode: BackendMode, store: AppStore) async {
        if mode != backendMode {
            guard await stopIfIdle(store: store) else { return }
        }
        backendMode = mode
        if mode == .local && macReaderOnly {
            // The local folder and executable are editable only after switching
            // modes. Let the operator select them before the first launch.
            await ensureRunning(store: store)
            return
        }
        await ensureRunning(store: store, intentional: true)
        await store.refresh()
    }

    private func launch(_ plan: LocalServerLaunch, store: AppStore) async {
        guard !Task.isCancelled, process?.isRunning != true else { return }
        let env = ProcessInfo.processInfo.environment
        if let issue = plan.tokenIssue(in: env) {
            status = .error(issue)
            appendLog(issue)
            return
        }
        lanURLs = Self.detectLANURLs(port: port)
        status = .starting

        let resolvedExec = plan.macReaderOnly ? plan.program : resolveExecutable()
        guard let resolvedExec else {
            let msg = "Could not find 'card-grading-app'. Set its path in Tools, under This Mac."
            status = .error(msg)
            appendLog(msg)
            return
        }

        try? FileManager.default.createDirectory(at: plan.library, withIntermediateDirectories: true)

        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: resolvedExec)
        proc.arguments = plan.arguments

        proc.environment = plan.childEnvironment(from: env)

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
                guard let self, self.process === terminated else { return }
                self.outputPipe?.fileHandleForReading.readabilityHandler = nil
                self.outputPipe = nil
                self.process = nil
                self.detachReader()
                self.ownedClient = nil
                self.stopBonjour()
                if terminated.terminationStatus != 0 && self.status != .stopped {
                    self.status = .error(plan.macReaderOnly
                        ? "Mac reader server exited. Check the current checkout and release build in the server log."
                        : "Server exited (code \(terminated.terminationStatus))")
                } else {
                    self.status = .stopped
                }
            }
        }

        do {
            try proc.run()
            process = proc
            // Keep the port and token used to launch this particular child.
            // The user may already have edited the values for its successor.
            // A reader-only start must verify the listener before sharing a token.
            ownedClient = URL(string: plan.address).map {
                store.engineControlClient(at: $0, token: plan.macReaderOnly ? "" : plan.token)
            }
            appendLog("Started \(resolvedExec) on \(plan.host):\(plan.port)")
        } catch {
            status = .error(error.localizedDescription)
            appendLog("Failed to launch server: \(error.localizedDescription)")
            return
        }

        // Wait up to 6 seconds for /api/ping to respond. The first start after an update or a restart of the Mac can
        // take longer: the app opens with the library that it keeps, and the server is waited for behind the scenes.
        if !plan.macReaderOnly {
            store.serverURLString = plan.address
            store.authToken = plan.token
        }
        guard let client = ownedClient else { return }
        for _ in 0 ..< 30 {
            if await hasOpened(proc, plan: plan, client: client, store: store) { return }
            try? await Task.sleep(for: answerPause)
        }
        appendLog("The server has not answered yet")
        Task { [weak self, port, pause = answerPause * 5] in
            for look in 1... {
                try? await Task.sleep(for: pause)
                guard let self, await !self.hasOpened(proc, plan: plan, client: client, store: store) else { return }
                if look == 120 { self.status = .error("Server did not respond on port \(port)") }
            }
        }
    }

    /// Asks the server that was just started whether it is there. False when it runs and has not answered yet.
    private func hasOpened(_ proc: Process, plan: LocalServerLaunch, client: APIClient, store: AppStore) async -> Bool {
        guard process === proc, proc.isRunning else { return true }
        let ping = try? await (plan.macReaderOnly ? client.localEnginePing() : client.ping())
        guard !Task.isCancelled, process === proc, proc.isRunning else { return true }
        guard let ping else { return false }
        guard plan.accepts(ping) else {
            guard plan.macReaderOnly else { return false }
            status = .error("The server did not confirm Mac reader mode and the selected library. Check the server log.")
            return true
        }
        if plan.macReaderOnly {
            ownedClient = store.engineControlClient(at: client.baseURL, token: plan.token, reader: ping)
            readerStore = store
            store.openMacReader(at: plan.address, token: plan.token, confirmed: ping)
        }
        runningMacReaderOnly = ping.macReaderOnly
        confirmedReaderFolder = ping.macReaderOnly ? ping.library : ""
        status = .running(external: false)
        if plan.shared && !ping.macReaderOnly { publishBonjour(libraryName: ping.libraryName) }
        await store.refresh()
        return true
    }

    private func detachReader() {
        if let readerStore, readerStore.serverURLString == ownedClient?.baseURL.absoluteString {
            readerStore.serverURLString = ""
        }
        readerStore = nil
        runningMacReaderOnly = false
        confirmedReaderFolder = ""
    }

    public func changingServerWouldInterruptJobs(store: AppStore) -> Bool {
        store.changingServerWouldInterruptCapture || store.startingMacRead || (ownsServer && store.isWorkLaneBusy)
    }

    /// AppKit asks before ordinary Dock, shortcut or system quits. By
    /// willTerminate it is already too late to check a remote job submission.
    public func requestQuit(store: AppStore, reply: @escaping @MainActor (Bool) -> Void) -> NSApplication.TerminateReply {
        if decidingQuit { return .terminateLater }
        if changingServerWouldInterruptJobs(store: store) {
            store.showToast("Finish or stop the active job before quitting.")
            return .terminateCancel
        }
        if !ownsServer {
            stop()
            return .terminateNow
        }
        decidingQuit = true
        Task {
            let approved = await stopIfIdle(store: store)
            decidingQuit = false
            reply(approved)
        }
        return .terminateLater
    }

    @discardableResult
    public func stopIfIdle(store: AppStore) async -> Bool {
        guard !changingServerWouldInterruptJobs(store: store) else {
            store.showToast("Finish or stop the active job before changing the server.")
            return false
        }
        if let owned = process, owned.isRunning {
            guard let ownedClient, await ownedClient.confirmsIdleEngine(requireWork: runningMacReaderOnly),
                  process === owned, !changingServerWouldInterruptJobs(store: store) else {
                store.showToast("Could not confirm both jobs are idle. Check Jobs before changing the server.")
                return false
            }
        }
        stop()
        return true
    }

    public func restart(store: AppStore) async {
        let mode = backendMode, plan = localLaunch
        if mode == .local, let issue = setupIssue(for: plan) {
            if !ownsServer && !status.isRunning { status = .error(issue) }
            store.showToast(issue)
            appendLog(issue)
            return
        }
        let previous = process
        guard await stopIfIdle(store: store) else { return }
        if let previous {
            // Let the old listener release the port before probing it.
            for _ in 0 ..< 60 where previous.isRunning {
                try? await Task.sleep(for: .milliseconds(50))
            }
        }
        guard !Task.isCancelled, mode == backendMode, plan == localLaunch else { return }
        await ensureRunning(store: store, intentional: true)
        if isServerOfOthers {
            store.showToast("Not restarted. This server was started outside the app: stop it there first.")
        }
    }

    func stop() {
        startup?.task.cancel()
        startup = nil
        stopBonjour()
        outputPipe?.fileHandleForReading.readabilityHandler = nil
        outputPipe = nil
        detachReader()
        ownedClient = nil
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
