import Foundation
import ImageIO
import Testing
import UniformTypeIdentifiers
@testable import CardGradingKit

/// A server that answers by what the test says, and remembers what it was asked.
private final class LaneServer: URLProtocol, @unchecked Sendable {
    nonisolated(unsafe) static var handler: ((String, String, [String: Any]) -> (Int, String))?
    private static let lock = NSLock()
    nonisolated(unsafe) private static var asked: [(method: String, path: String, body: [String: Any], library: String?, access: String)] = []
    typealias Reply = @Sendable (Int, String) -> Void
    nonisolated(unsafe) private static var delayed: (path: String, continuation: AsyncStream<Reply>.Continuation)?

    static func delayNext(_ path: String) -> AsyncStream<Reply> {
        AsyncStream { continuation in lock.withLock { delayed = (path, continuation) } }
    }

    static func requests(to path: String) -> [[String: Any]] {
        lock.lock()
        defer { lock.unlock() }
        return asked.filter { $0.path == path }.map(\.body)
    }

    static func destinations(for path: String) -> [String?] {
        lock.withLock { asked.filter { $0.path == path }.map(\.library) }
    }

    static var routes: [String] { lock.withLock { asked.map { "\($0.method) \($0.path)" } } }

    /// The servers that were asked something, each with the access tokens that it got to see.
    static var tokensSeen: [String: Set<String>] {
        lock.withLock { Dictionary(grouping: asked.map { $0.access.components(separatedBy: " ") }, by: { $0[0] })
            .mapValues { Set($0.map { $0.dropFirst().joined(separator: " ") }) } }
    }

    static func forget() {
        lock.lock()
        asked = []
        lock.unlock()
    }

    static func session() -> URLSession {
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [LaneServer.self]
        return URLSession(configuration: config)
    }

    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    override func stopLoading() {}

    override func startLoading() {
        var data = request.httpBody ?? Data()
        if let stream = request.httpBodyStream {
            stream.open()
            var buffer = [UInt8](repeating: 0, count: 4096)
            while stream.hasBytesAvailable {
                let read = stream.read(&buffer, maxLength: buffer.count)
                if read <= 0 { break }
                data.append(buffer, count: read)
            }
            stream.close()
        }
        let body = ((try? JSONSerialization.jsonObject(with: data)) as? [String: Any]) ?? [:]
        let method = request.httpMethod ?? "GET"
        let path = request.url?.path ?? ""
        Self.lock.lock()
        Self.asked.append((method, path, body, request.value(forHTTPHeaderField: "X-Card-Library"),
                           "\(request.url?.host ?? "") \(request.value(forHTTPHeaderField: "Authorization") ?? "")"))
        let pending = path == Self.delayed?.path ? Self.delayed?.continuation : nil
        if pending != nil { Self.delayed = nil }
        Self.lock.unlock()
        if let pending {
            pending.yield { [self] status, answer in respond(status, answer) }
            pending.finish()
            return
        }
        let (status, answer) = Self.handler?(method, path, body) ?? (404, "{\"error\": \"Not found\"}")
        respond(status, answer)
    }

    private func respond(_ status: Int, _ answer: String) {
        if status < 0 {
            client?.urlProtocol(self, didFailWithError: URLError(URLError.Code(rawValue: status)))
            return
        }
        let response = HTTPURLResponse(
            url: request.url!, statusCode: status, httpVersion: nil, headerFields: ["Content-Type": "application/json"]
        )!
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: Data(answer.utf8))
        client?.urlProtocolDidFinishLoading(self)
    }
}

private let guardedPing = """
{"ok":true,"app":"card-grading","scanner":true,"feeder_routes_v1":true,"feeder_confirmation":true,"ff680w_pilot":true,
 "guided_rescans":true,"targeted_rescans":true,"reviewed_rescans":true,"protected_cards":true,"library":"/data/my_cards"}
"""
private let filePing = guardedPing.replacingOccurrences(
    of: "{", with: #"{"protected_routes_v1":true,"saved_scan_routes_v1":true,"library_key":"A","#)
private let scannerList = """
{"installed":true,"scanners":[
  {"device":"epsonds:net:pretend","label":"Epson","preferred":true},
  {"device":"epsonds:libusb:001:002","label":"USB","preferred":false},
  {"device":"other:flatbed","label":"Other","preferred":false}]}
"""

/// A job as the server sends it.
private func job(
    _ number: Int, _ name: String, lane: String, kind: String, state: String = "running", message: String = "",
    problem: String = "", step: String = "", done: Int = 0, total: Int = 0, automatic: Bool = false,
    log: [String] = [], uploadId: String? = nil, recoveryID: String? = nil
) -> String {
    let lines = log.map { "\"\($0)\"" }.joined(separator: ", ")
    return """
    {"number": \(number), "name": "\(name)", "state": "\(state)", "message": "\(message)", "problem": "\(problem)",
     "log": [\(lines)], "cancellable": \(state == "running"), "lane": "\(lane)", "kind": "\(kind)",
     "automatic": \(automatic), "step": "\(step)", "done": \(done), "total": \(total),
     "started_at": "2026-11-22T10:00:00", "finished_at": "\(state == "running" ? "" : "2026-11-22T10:01:30")"
     \(uploadId.map { ", \"upload_id\": \"\($0)\"" } ?? "")\(recoveryID.map { ", \"load_id\": \"\($0)\"" } ?? "")}
    """
}

private func queue(
    _ state: String, measure: Int = 0, read: Int = 0, grade: Int = 0, cards: Int, step: String = "", done: Int = 0,
    total: Int = 0, blocked: [String] = [], retryIn: Int? = nil, auto: Bool = true
) -> String {
    let reasons = ["read": "the card reader does not answer", "grade": "the AI grader does not answer"]
    let held = blocked.map { "{\"step\": \"\($0)\", \"reason\": \"\(reasons[$0] ?? "")\"}" }.joined(separator: ", ")
    return """
    {"auto": \(auto), "state": "\(state)", "waiting": {"measure": \(measure), "read": \(read), "grade": \(grade)},
     "cards": \(cards), "step": "\(step)", "done": \(done), "total": \(total), "blocked": [\(held)],
     "retry_in": \(retryIn.map(String.init) ?? "null")}
    """
}

/// The state of a small library as the server sends it: with the jobs of its lanes, or as an older server does.
private func state(jobs: String?, queue waiting: String?, legacy: String = "null", unread: Bool = true) -> String {
        """
        {"library": "/data/my_cards",
         "cards": [{"card_id": "box03-0001", "batch": "box03", "position": 1, "front_file": "f.jpg", "unread": \(unread), "corners_seen": "4"},
                   {"card_id": "box04-0001", "batch": "box04", "position": 1, "front_file": "g.jpg", "unread": false, "corners_seen": "",
                    "ai_grade": "8", "ai_prob_map": {"8": 1.0}}],
         "settings": {"fee": 25.0, "min_gain": 50.0, "keep_value": 5.0, "auto": true, "notify": false},
         \(jobs.map { "\"jobs\": \($0)," } ?? "") \(waiting.map { "\"queue\": \($0)," } ?? "")
         "job": \(legacy), "scanner": true}
        """
    }

@Suite("Lanes: the scanner does not wait for the cards to be read", .serialized)
struct LanesTests {
    #if os(macOS)
    @Test("A managed engine needs a fixed local port and runs the selected Python installation without bytecode writes")
    @MainActor func localEngineEnvironment() async throws {
        let folder = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        let suite = "LanesTests.\(UUID())"
        let defaults = try #require(UserDefaults(suiteName: suite))
        let manager = LocalServerManager(defaults: defaults)
        defer {
            manager.stop()
            LaneServer.handler = nil
            defaults.removePersistentDomain(forName: suite)
            try? FileManager.default.removeItem(at: folder)
        }
        let store = AppStore(cache: OfflineCache(directory: folder.appendingPathComponent("cache")),
                             guideStore: OfflineGuideStore(directory: folder.appendingPathComponent("guide")),
                             uploadQueue: UploadQueue(directory: folder.appendingPathComponent("queue")),
                             userDefaults: defaults, session: LaneServer.session())
        let executable = folder.appendingPathComponent("fixture-engine")
        let marker = folder.appendingPathComponent("flags")
        try """
        #!/bin/sh
        printf '%s' "$PYTHONNOUSERSITE-$PYTHONDONTWRITEBYTECODE-$PYTHONSAFEPATH-$PYTHONUNBUFFERED" > "$(dirname "$0")/flags"
        exec /bin/sleep 30
        """.write(to: executable, atomically: true, encoding: .utf8)
        try FileManager.default.setAttributes([.posixPermissions: 0o700], ofItemAtPath: executable.path)
        manager.backendMode = .local
        manager.executablePath = executable.path
        manager.libraryPath = folder.appendingPathComponent("empty").path
        manager.shareOnLAN = false
        manager.answerPause = .milliseconds(2)
        let asked = Counter()
        LaneServer.handler = { _, path, _ in
            asked.add()
            if path == "/api/ping", asked.value > 1 {
                return (200, #"{"ok":true,"library":"/data/my_cards"}"#)
            }
            if path == "/api/state" { return (200, state(jobs: #"{"scan":null,"work":null}"#, queue: nil)) }
            return (503, "{}")
        }
        for port in [0, 65536, -1] {
            manager.port = port
            await manager.ensureRunning(store: store)
            #expect(!manager.ownsServer && asked.value == 0)
            guard !manager.ownsServer else { return }
            guard case .error(let message) = manager.status else {
                Issue.record("Expected an actionable port error")
                return
            }
            #expect(message.contains("port"))
        }
        manager.port = 49152
        await manager.ensureRunning(store: store)
        #expect(manager.ownsServer && manager.status == .running(external: false))
        for _ in 0 ..< 200 {
            if let data = try? Data(contentsOf: marker), data.count >= 7 { break }
            try await Task.sleep(for: .milliseconds(5))
        }
        let flags = try String(contentsOf: marker, encoding: .utf8)
        #expect(flags == "1-1-1-1")
        let before = asked.value
        manager.port = 0
        await manager.restart(store: store)
        #expect(manager.ownsServer && manager.status == .running(external: false) && asked.value == before)
    }

    @Test("Simultaneous windows share a local engine and reopening preserves a paused feeder job")
    @MainActor func reopenDuringScan() async throws {
        let folder = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        let suite = "LanesTests.\(UUID())"
        let defaults = try #require(UserDefaults(suiteName: suite))
        let manager = LocalServerManager(defaults: defaults)
        defer {
            manager.stop()
            LaneServer.handler = nil
            defaults.removePersistentDomain(forName: suite)
            try? FileManager.default.removeItem(at: folder)
        }
        // A disposable child stands in for Python. All HTTP calls use LaneServer.
        let executable = folder.appendingPathComponent("fake-engine")
        try "#!/bin/sh\nexec /bin/sleep 30\n".write(to: executable, atomically: true, encoding: .utf8)
        try FileManager.default.setAttributes([.posixPermissions: 0o700], ofItemAtPath: executable.path)
        manager.backendMode = .local
        manager.executablePath = executable.path
        manager.libraryPath = folder.appendingPathComponent("empty").path
        manager.shareOnLAN = false
        let store = AppStore(cache: OfflineCache(directory: folder.appendingPathComponent("cache")),
                             guideStore: OfflineGuideStore(directory: folder.appendingPathComponent("guide")),
                             uploadQueue: UploadQueue(directory: folder.appendingPathComponent("queue")),
                             userDefaults: defaults, session: LaneServer.session())
        let pings = Counter()
        let paused = #"{"number":8,"lane":"scan","kind":"scan","state":"running","step":"review","quality_review":{"token":"original","total":1,"items":[]}}"#
        LaneServer.handler = { _, path, _ in
            switch path {
            case "/api/ping":
                pings.add()
                return pings.value == 1 ? (503, "{}") : (200, #"{"ok":true,"library":"/data/my_cards"}"#)
            case "/api/state":
                return (200, state(jobs: #"{"scan":\#(paused),"work":null}"#, queue: nil))
            default: return (404, "{}")
            }
        }
        async let first: Void = manager.ensureRunning(store: store)
        async let second: Void = manager.ensureRunning(store: store)
        _ = await (first, second)
        #expect(manager.status == .running(external: false))
        #expect(store.jobs.scan?.qualityReview?.token == "original")
        await manager.ensureRunning(store: store)
        await manager.ensureRunning(store: store)
        await manager.restart(store: store)
        await manager.switchMode(.remote, store: store)
        #expect(manager.backendMode == .local && manager.status == .running(external: false))
        #expect(store.jobs.scan?.qualityReview?.token == "original")
        #expect(pings.value == 2)
        #expect(manager.logLines.filter { $0.contains("Started ") }.count == 1)
        store.pollTask?.cancel()

        // The last poll can say idle while the Mac submits or while a second
        // app uses the same engine. A configuration edit must not move this check.
        store.jobs = LaneJobs()
        store.isSubmittingFeeder = true
        #expect(await manager.stopIfIdle(store: store) == false)
        store.isSubmittingFeeder = false
        #expect(manager.ownsServer)
        manager.port += 1
        let read = job(12, "Read on this Mac", lane: "work", kind: "identities")
        let finished = job(12, "Read on this Mac", lane: "work", kind: "identities", state: "done")
        let idle = #"{"scan":null,"work":\#(finished)}"#
        LaneServer.handler = { _, path, _ in path == "/api/jobs" ? (200, idle) : (404, "{}") }
        store.startingMacRead = true
        #expect(await manager.stopIfIdle(store: store) == false)
        let pendingQuit = manager.requestQuit(store: store) { _ in Issue.record("Busy quit returned a deferred result") }
        #expect(pendingQuit == .terminateCancel)
        store.startingMacRead = false
        store.jobs.work = try JSONDecoder().decode(JobStatus.self, from: Data(read.utf8))
        await manager.switchMode(.remote, store: store)
        #expect(manager.backendMode == .local && manager.ownsServer)
        store.jobs.work = try JSONDecoder().decode(JobStatus.self, from: Data(finished.utf8))
        // A Dock quit reaches the same idle check even after a stale UI poll.
        var replies: [Bool] = []
        var pending = LaneServer.delayNext("/api/jobs").makeAsyncIterator()
        let deferred = manager.requestQuit(store: store) { replies.append($0) }
        #expect(deferred == .terminateLater)
        let finish = try #require(await pending.next())
        #expect(manager.requestQuit(store: store) { _ in Issue.record("Duplicate quit callback") } == .terminateLater)
        finish(200, #"{"scan":null,"work":\#(read)}"#)
        for _ in 0..<100 where replies.isEmpty { try await Task.sleep(for: .milliseconds(10)) }
        #expect(replies == [false] && manager.ownsServer)

        var idleProbe = LaneServer.delayNext("/api/jobs").makeAsyncIterator()
        #expect(manager.requestQuit(store: store) { replies.append($0) } == .terminateLater)
        let answer = try #require(await idleProbe.next())
        store.startingMacRead = true
        answer(200, idle)
        for _ in 0..<100 where replies.count < 2 { try await Task.sleep(for: .milliseconds(10)) }
        #expect(replies == [false, false] && manager.ownsServer)
        store.startingMacRead = false
        for work in [read, "{}", "false", finished.replacingOccurrences(of: "done", with: "unknown")] {
            LaneServer.handler = { _, path, _ in
                path == "/api/jobs" ? (200, #"{"scan":null,"work":\#(work)}"#) : (404, "{}")
            }
            #expect(await manager.stopIfIdle(store: store) == false)
            #expect(manager.ownsServer)
        }
        for reply in [#"{"scan":\#(paused)}"#, "{}", #"{"scan":null,"ok":false}"#] {
            LaneServer.handler = { _, path, _ in path == "/api/jobs" ? (200, reply) : (404, "{}") }
            #expect(await manager.stopIfIdle(store: store) == false)
            #expect(manager.ownsServer)
        }
        LaneServer.handler = { _, path, _ in path == "/api/jobs" ? (200, #"{"scan":null}"#) : (404, "{}") }
        #expect(await manager.stopIfIdle(store: store))
        #expect(!manager.ownsServer)
        #expect(manager.requestQuit(store: store) { _ in Issue.record("Deferred quit after stop") } == .terminateNow)
    }

    @Test("A local server that is slow to start is waited for, and one from outside the app is not said to be restarted")
    @MainActor func slowAndForeignServer() async throws {
        let folder = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        let suite = "LanesTests.\(UUID())"
        let defaults = try #require(UserDefaults(suiteName: suite))
        let manager = LocalServerManager(defaults: defaults)
        defer {
            manager.stop()
            LaneServer.handler = nil
            defaults.removePersistentDomain(forName: suite)
            try? FileManager.default.removeItem(at: folder)
        }
        let executable = folder.appendingPathComponent("fake-engine")
        try "#!/bin/sh\nexec /bin/sleep 30\n".write(to: executable, atomically: true, encoding: .utf8)
        try FileManager.default.setAttributes([.posixPermissions: 0o700], ofItemAtPath: executable.path)
        manager.backendMode = .local
        manager.executablePath = executable.path
        manager.libraryPath = folder.appendingPathComponent("empty").path
        manager.shareOnLAN = false
        manager.answerPause = .milliseconds(2)
        let store = AppStore(cache: OfflineCache(directory: folder.appendingPathComponent("cache")),
                             guideStore: OfflineGuideStore(directory: folder.appendingPathComponent("guide")),
                             uploadQueue: UploadQueue(directory: folder.appendingPathComponent("queue")),
                             userDefaults: defaults, session: LaneServer.session())
        func answer(_ ready: @escaping @Sendable () -> Bool) {
            LaneServer.handler = { _, path, _ in
                guard ready() else { return (503, "{}") }
                switch path {
                case "/api/ping": return (200, #"{"ok":true,"library":"/data/my_cards"}"#)
                case "/api/state": return (200, state(jobs: #"{"scan":null,"work":null}"#, queue: nil))
                default: return (200, #"{"scan":null,"work":null}"#)
                }
            }
        }
        let opened = Counter()
        answer { opened.value > 0 }
        await manager.ensureRunning(store: store)
        // the window opens with what this Mac keeps, and nothing is said to have failed
        #expect(manager.status == .starting && manager.ownsServer && !store.connectionStatus.isOnline)
        opened.add()
        for _ in 0 ..< 500 where !store.connectionStatus.isOnline { try await Task.sleep(for: .milliseconds(10)) }
        #expect(manager.status == .running(external: false) && store.connectionStatus.isOnline)
        #expect(store.state.cards.count == 2 && !manager.isServerOfOthers)

        // the same port, answered by a server that this app did not start
        manager.stop()
        #expect(manager.status == .stopped && !manager.ownsServer)
        await manager.ensureRunning(store: store)
        #expect(manager.isServerOfOthers && !manager.ownsServer && manager.statusText == "Started outside the app")
        manager.lanToken = "new"
        store.showToast("")
        await manager.restart(store: store)
        #expect(manager.isServerOfOthers && !manager.ownsServer)
        #expect(store.toastMessage?.hasPrefix("Not restarted") == true)
        #expect(manager.logLines.filter { $0.contains("Started ") }.count == 1)
        store.pollTask?.cancel()
    }
    #endif

    @Test("An app that is opened while the server is away is online again by itself")
    @MainActor func reconnects() async throws {
        let folder = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        let suite = "LanesTests.\(UUID())"
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer {
            LaneServer.handler = nil
            try? FileManager.default.removeItem(at: folder)
            defaults.removePersistentDomain(forName: suite)
        }
        func makeStore() -> AppStore {
            let store = AppStore(defaultServerURL: "http://first.local:8765",
                                 cache: OfflineCache(directory: folder.appendingPathComponent("cache")),
                                 guideStore: OfflineGuideStore(directory: folder.appendingPathComponent("guide")),
                                 uploadQueue: UploadQueue(directory: folder.appendingPathComponent("queue")),
                                 userDefaults: defaults, session: LaneServer.session())
            store.offlinePause = 0.02
            return store
        }
        // with lanes, and from before them: nothing is known of that while the server is away
        for lanes in [#"{"scan":null,"work":null}"#, nil] {
            let there: @Sendable (String, String, [String: Any]) -> (Int, String) = { _, path, _ in
                switch path {
                case "/api/state": return (200, state(jobs: lanes, queue: nil))
                case "/api/jobs": return (lanes == nil ? 404 : 200, lanes ?? "{}")
                case "/api/job": return (200, #"{"job":null}"#)
                default: return (404, "{}")
                }
            }
            LaneServer.handler = there
            let visit = makeStore()
            await visit.bootstrap()
            #expect(visit.connectionStatus.isOnline)
            visit.pollTask?.cancel()

            LaneServer.handler = { _, _, _ in (503, "{}") }
            let store = makeStore()
            await store.bootstrap()
            #expect(!store.connectionStatus.isOnline && store.state.cards.count == 2)
            LaneServer.handler = there
            for _ in 0 ..< 500 where !store.connectionStatus.isOnline { try await Task.sleep(for: .milliseconds(10)) }
            #expect(store.connectionStatus.isOnline)
            store.pollTask?.cancel()
        }
    }

    @Test("An access token goes to the server that it was entered for, and to no other")
    @MainActor func tokenStaysWithItsServer() async throws {
        let folder = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        let suite = "LanesTests.\(UUID())"
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer {
            LaneServer.handler = nil
            try? FileManager.default.removeItem(at: folder)
            defaults.removePersistentDomain(forName: suite)
        }
        func makeStore() -> AppStore {
            AppStore(defaultServerURL: "http://home.local:8765",
                     cache: OfflineCache(directory: folder.appendingPathComponent("cache")),
                     guideStore: OfflineGuideStore(directory: folder.appendingPathComponent("guide")),
                     uploadQueue: UploadQueue(directory: folder.appendingPathComponent("queue")),
                     userDefaults: defaults, session: LaneServer.session())
        }
        LaneServer.handler = { _, path, _ in
            path == "/api/state" ? (200, state(jobs: nil, queue: nil)) : (404, "{}")
        }
        LaneServer.forget()
        let store = makeStore()
        #expect(await store.connect(to: "http://home.local:8765", token: "home-token"))
        #expect(await store.connect(to: "http://other.local:8765"))
        #expect(store.authToken.isEmpty && store.token(for: "HOME.local:8765/") == "home-token")
        #expect(LaneServer.tokensSeen == ["home.local": ["Bearer home-token"], "other.local": [""]])
        // the other server gets a token of its own, and each is remembered for when the app comes back to it
        #expect(await store.connect(to: "http://other.local:8765", token: "other-token"))
        let reopened = makeStore()
        #expect(reopened.authToken == "other-token" && reopened.token(for: "http://third.local") == "")
        #expect(await reopened.connect(to: "http://home.local:8765"))
        #expect(reopened.authToken == "home-token")
        #expect(LaneServer.tokensSeen["home.local"] == ["Bearer home-token"])
        #expect(LaneServer.tokensSeen["other.local"] == ["", "Bearer other-token"])
        // a connect form shows the token in use: with the address of another server, that one's is taken
        let shown = reopened.authToken
        #expect(shown == "home-token")
        #expect(reopened.token(for: "http://other.local:8765", entered: shown, filled: shown) == "other-token")
        #expect(reopened.token(for: "http://third.local", entered: shown, filled: shown) == "")
        #expect(reopened.token(for: "http://home.local:8765/", entered: shown, filled: shown) == "home-token")
        // what was typed counts for the address that was typed with it, an emptied field too
        #expect(reopened.token(for: "http://third.local", entered: "third-token", filled: shown) == "third-token")
        #expect(reopened.token(for: "http://home.local:8765", entered: "", filled: shown) == "")
        // a server that is picked from a list gets its own, not what was typed for the address that was there before
        let home = "http://home.local:8765", other = "http://other.local:8765"
        #expect(reopened.token(picking: other, inPlaceOf: home, entered: "typed") == "other-token")
        #expect(reopened.token(picking: "http://third.local", inPlaceOf: home, entered: "typed") == "typed")
        #expect(reopened.token(picking: other, inPlaceOf: "OTHER.local:8765/", entered: "typed") == "typed")
        // one that was taken out is gone for good
        reopened.authToken = ""
        _ = await reopened.connect(to: "http://other.local:8765")
        #expect(reopened.token(for: "http://home.local:8765") == "")
        for store in [store, reopened] { store.pollTask?.cancel() }
    }

    @Test("Offline photos survive relaunch and a server switch without entering the wrong library")
    @MainActor func captureDestinations() async throws {
        let folder = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        let suite = "LanesTests.\(UUID())"
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer {
            LaneServer.handler = nil
            try? FileManager.default.removeItem(at: folder)
            defaults.removePersistentDomain(forName: suite)
        }
        let first = "http://first.local:8765"
        let second = "http://second.local:8765"
        func makeStore() -> AppStore {
            AppStore(defaultServerURL: first,
                     cache: OfflineCache(directory: folder.appendingPathComponent("cache")),
                     guideStore: OfflineGuideStore(directory: folder.appendingPathComponent("guide")),
                     uploadQueue: UploadQueue(directory: folder.appendingPathComponent("queue")),
                     userDefaults: defaults, session: LaneServer.session())
        }
        func serve(_ key: String, ping: String? = nil) {
            let source = """
            "home":{"source":{"label":"Mac","host":"local","name":"my_cards","key":"\(key)"},
            "tasks":[],"boxes":[],"batch":"box03","recent":[]},"scanner":true
            """
            let response = state(jobs: #"{"scan":null,"work":null}"#, queue: nil)
                .replacingOccurrences(of: #""scanner": true"#, with: source)
            LaneServer.handler = { _, path, body in
                switch path {
                case "/api/state": return (200, response)
                case "/api/jobs": return (200, #"{"scan":null,"work":null}"#)
                case "/api/ping": return (200, #"{"ok":true,"library":"/data/my_cards","library_key":"\#(ping ?? key)"}"#)
                case "/api/triage": return (200, #"{"changed":1}"#)
                case "/api/upload":
                    let id = body["upload_id"] as? String ?? ""
                    return (200, #"{"already_added":true,"upload_id":"\#(id)"}"#)
                default: return (404, "{}")
                }
            }
        }
        func settle(_ store: AppStore) async throws {
            for _ in 0..<200 where store.isUploadingCaptures || store.uploadTask != nil {
                try await Task.sleep(for: .milliseconds(10))
            }
            #expect(!store.isUploadingCaptures)
        }

        LaneServer.forget()
        let original = makeStore()
        serve("A")
        await original.refresh()
        let destination = try #require(original.captureDestination)
        #expect(destination.key == "A")
        #expect(CaptureDestination.endpoint("http://name:secret@FIRST.local:8765/?token=private") == first)
        original.connectionStatus = .offline("Away")
        let photo = CapturedCard(front: Data([1, 2]))
        original.scanBatch = "box03"
        #expect(try await original.keepCapture(original.captureDraft(), cards: [photo], singleSided: true))
        original.stopUploads()
        let pending = try #require(original.waitingCaptures.first)
        #expect(pending.destination == destination)
        let legacy = try await original.uploadQueue.add(batch: "box03", cards: [photo],
                                                       singleSided: true, secondLook: false)[0]
        original.serverURLString = second
        LaneServer.handler = { _, _, _ in (503, "{}") }
        let resumed = makeStore()
        await resumed.bootstrap()
        #expect(resumed.state.cards.isEmpty && resumed.lastSyncedAt == nil)
        #expect(resumed.waitingCaptures.count == 2)
        serve("B")
        await resumed.refresh()
        #expect(resumed.captureDestination?.key == "B" && !resumed.canUploadWaitingCaptures)
        resumed.uploadWaitingCaptures(retryFailed: true)
        try await settle(resumed)
        #expect(LaneServer.requests(to: "/api/upload").isEmpty)
        #expect(resumed.canAssign(pending) && resumed.canAssign(legacy))
        let staleChoice = try #require(resumed.captureDestination)

        // Even if the endpoint and folder name both match, a different mounted library cannot accept it.
        serve("B")
        _ = await resumed.connect(to: first + "/")
        #expect(!resumed.canUploadWaitingCaptures && LaneServer.requests(to: "/api/upload").isEmpty)
        let prior = try #require(resumed.client)
        serve("A")
        await resumed.refresh()
        try await settle(resumed)
        let current = try #require(resumed.client)
        _ = try await prior.setTriage(cardIds: ["box03-0001"], triage: "evaluate")
        _ = try await current.setTriage(cardIds: ["box03-0001"], triage: "pass")
        #expect(LaneServer.destinations(for: "/api/triage") == ["B", "A"])
        #expect(LaneServer.destinations(for: "/api/state").allSatisfy { $0 == nil })
        #expect(LaneServer.destinations(for: "/api/upload") == ["A"])
        let sent = LaneServer.requests(to: "/api/upload")
        #expect(sent.count == 1 && sent.first?["upload_id"] as? String == pending.id)
        #expect(sent.first?["library_key"] as? String == "A")
        #expect(await resumed.uploadQueue.captures().map(\.id) == [legacy.id])
        await resumed.assignCapture(legacy, to: staleChoice)
        #expect(LaneServer.requests(to: "/api/upload").count == 1)
        let held = try #require(resumed.waitingCaptures.first)
        await resumed.assignCapture(held, to: destination)
        try await settle(resumed)
        #expect(LaneServer.requests(to: "/api/upload").last?["upload_id"] as? String == legacy.id)
        #expect(await resumed.uploadQueue.captures().isEmpty)

        serve("A", ping: "B")
        resumed.scanBatch = "box03"
        #expect(try await resumed.keepCapture(resumed.captureDraft(), cards: [photo], singleSided: true))
        try await settle(resumed)
        #expect(LaneServer.requests(to: "/api/upload").count == 2)
        #expect(await resumed.uploadQueue.captures().count == 1)
        #expect(LaneServer.requests(to: "/api/scanners/v1").isEmpty)
        #expect(LaneServer.requests(to: "/api/scan/v1").isEmpty)
        resumed.stopUploads()
    }

    @Test("An upgrade preserves existing downloads and separates a replacement at the same address")
    @MainActor func offlineCacheOwnership() async throws {
        let folder = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        let suite = "CacheOwner.\(UUID())"
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer {
            LaneServer.handler = nil
            try? FileManager.default.removeItem(at: folder)
            defaults.removePersistentDomain(forName: suite)
        }
        let endpoint = "http://cards.local:8765"
        let disk = OfflineCache(directory: folder)
        let lists = OfflineGuideStore(directory: folder.appendingPathComponent("guide"))
        func open() -> AppStore {
            AppStore(defaultServerURL: endpoint, cache: disk, guideStore: lists,
                     uploadQueue: UploadQueue(directory: folder.appendingPathComponent("queue")),
                     userDefaults: defaults, session: LaneServer.session())
        }
        func snapshot(_ key: String) -> String {
            let source = """
            "home":{"source":{"key":"\(key)","label":"Mac","host":"local","name":"my_cards"},
                     "tasks":[],"boxes":[],"batch":"box03","recent":[]},
            "guide_version":"same-version","scanner":false
            """
            return state(jobs: nil, queue: nil).replacingOccurrences(of: #""scanner": true"#, with: source)
        }
        let initial = snapshot("A")
        let library = try JSONDecoder().decode(AppState.self, from: Data(initial.utf8))
        let old = CachedSnapshot(savedAt: Date(), serverURL: endpoint, state: library)
        let encoder = JSONEncoder()
        encoder.dateEncodingStrategy = .iso8601
        try encoder.encode(old).write(to: folder.appendingPathComponent("snapshot.json"))
        let oldKey = ScanSource(server: endpoint, library: library.library).key("f.jpg", stamp: "")
        let jpeg = Data([1, 2, 3])
        await disk.saveImage(jpeg, etag: "1", relativePath: oldKey, width: 360)
        let guide = Data(#"{"sets":[],"version":"same-version"}"#.utf8)
        try await lists.save(guide, serverURL: endpoint)
        LaneServer.handler = { _, _, _ in (503, "{}") }
        let store = open()
        await store.bootstrap()
        #expect(store.guideMatcher != nil)
        #expect(store.imageCacheKey("f.jpg") == oldKey)
        #expect(await store.loadImageData(relativePath: "f.jpg", width: 360) == jpeg)

        try await lists.save(guide, serverURL: endpoint, libraryKey: "A")
        let replacement = snapshot("B")
        LaneServer.handler = { _, path, _ in path == "/api/state" ? (200, replacement) : (503, "{}") }
        await store.refresh()
        #expect(store.guideMatcher == nil && store.imageCacheKey("f.jpg") != oldKey)
        #expect(await store.loadImageData(relativePath: "f.jpg", width: 360) == nil)

        LaneServer.handler = { _, _, _ in (503, "{}") }
        let restarted = open()
        await restarted.bootstrap()
        #expect(restarted.state.home?.source.key == "B" && restarted.guideMatcher == nil)
        #expect(await restarted.loadImageData(relativePath: "f.jpg", width: 360) == nil)
        LaneServer.handler = { _, path, _ in path == "/api/state" ? (200, initial) : (503, "{}") }
        await restarted.refresh()
        await restarted.loadKeptGuide()
        #expect(restarted.guideInfo?.libraryKey == "A" && restarted.guideMatcher != nil)
        #expect(await restarted.loadImageData(relativePath: "f.jpg", width: 360) == jpeg)
    }

    @MainActor
    private func withStore(_ test: @MainActor (AppStore) async throws -> Void) async throws {
        LaneServer.forget()
        let folder = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        let suite = "LanesTests.\(UUID().uuidString)"
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer {
            LaneServer.handler = nil
            try? FileManager.default.removeItem(at: folder)
            defaults.removePersistentDomain(forName: suite)
        }
        let store = AppStore(
            defaultServerURL: "http://lanes.local:8765",
            cache: OfflineCache(directory: folder.appendingPathComponent("cache")),
            guideStore: OfflineGuideStore(directory: folder.appendingPathComponent("guide")),
            uploadQueue: UploadQueue(directory: folder.appendingPathComponent("queue")),
            userDefaults: defaults, session: LaneServer.session()
        )
        defer { store.pollTask?.cancel() }
        try await test(store)
    }

    private let macReadRoute = "/api/identities/local/v1"

    private let macRescanRoute = "/api/rescans/local/v1"

    private func directedLibrary(guided: Bool = false) -> String {
        let parts = ["a", "b", "c", "d"].map { String(repeating: $0, count: 64) }
        let session = guided ? """
        {"step":"one","version":"box-1","total":1,"done":0,"accepted":0,"skipped":0,"aside":0,"retries":0,
         "outcomes":[],"current":{"card_id":"first","scan_id":"repeat","phase":"identify","reason":"",
         "message":"","old_front":"2","old_back":"2","locations":[]}}
        """ : "null"
        return """
        {"library":"cards","home":{"source":{"key":"K","name":"C","host":"M","label":"Mac"},
         "batch":"box","tasks":[],"boxes":[],"recent":[]},"cards":[
         {"card_id":"first","batch":"box","front_file":"1f","back_file":"1b","card_code":"1975-X-1",
          "edit_version":"\(parts[2])","same_as":"another"},
         {"card_id":"repeat","batch":"retakes","front_file":"2f","back_file":"2b","second_look":"yes",
          "rescan_target":"first","edit_version":"\(parts[0])"}],
         "rescan_center":[{"card_id":"repeat","kind":"match","pulled":false,"requested":true,"priority":1,
          "locations":[],"reason":"","target_id":"first","candidates":[],"local_read_version":"\(parts.joined(separator: "."))"}],
         "rescan_session":\(session),"identity_queue":{"local_reader":true,"external_reader":false,"items":[],"confirmed":0},
         "jobs":{"scan":null,"work":null}}
        """
    }

    @MainActor @Test("Only one pending pair goes to the library Mac. Neither reading nor retry links it.")
    func directedMacRead() async throws {
        for guided in [true, false] {
            try await withStore { store in
                let data = directedLibrary(guided: guided)
                store.state = try JSONDecoder().decode(AppState.self, from: Data(data.utf8))
                store.connectionStatus = .online
                #expect(store.macIdentityRead() == nil)
                let offered = try #require(store.state.rescanCenter?.first?.localReadVersion)
                let plan = try #require(store.macRescanRead(scanID: "repeat", originalID: "first", guided: guided))
                #expect(plan.single && plan.label == "Read rescan on Mac")
                #expect(store.macRescanRead(scanID: "repeat", originalID: "another") == nil)
                #expect(store.macRescanRead(scanID: "first", originalID: "repeat") == nil)
                if !guided { #expect(store.macRescanRead(scanID: "repeat", originalID: "first", guided: true) == nil) }
                await #expect(throws: APIError.self) { try await store.readOnMac(plan, batch: "box") }
                #expect(LaneServer.routes.isEmpty)
                let rid = "mac:" + String(repeating: "a", count: 32)
                let reply = job(8, "Read on this Mac", lane: "work", kind: "identities")
                    .replacingOccurrences(of: "{", with: #"{"request_id":"\#(rid)","#)
                LaneServer.handler = { _, _, _ in (200, reply) }
                try await store.readOnMac(plan)
                #expect(store.readingSavedIdentities)
                #expect(store.jobs.work?.requestID == rid)
                await #expect(throws: APIError.self) { try await store.readOnMac(plan) }
                #expect(LaneServer.routes == ["POST \(macRescanRoute)"])
                #expect(LaneServer.destinations(for: macRescanRoute) == ["K"])
                let body = try #require(LaneServer.requests(to: macRescanRoute).first)
                #expect(body.count == 2 && body["batch"] as? String == "retakes")
                #expect(body["targets"] as? [[String: String]] == [["card_id": "repeat", "version": offered]])
                #expect(store.card(withId: "repeat")?.pendingMatch == true)
            }
        }
    }

    @MainActor @Test("Both positions, reader capability, current session and image ownership must still agree")
    func directedMacReadHolds() async throws {
        try await withStore { store in
            let data = directedLibrary(guided: true)
            store.connectionStatus = .online
            store.state = try JSONDecoder().decode(AppState.self, from: Data(data.utf8))
            let plan = try #require(store.macRescanRead(scanID: "repeat", originalID: "first", guided: true))
            let changes = [
                (#""local_reader":true"#, #""local_reader":false"#),
                (#""local_read_version":"a"#, #""local_read_version":"Q"#),
                (#""edit_version":"a"#, #""edit_version":"f"#),
                (#""edit_version":"c"#, #""edit_version":"f"#),
                (#""rescan_target":"first""#, #""rescan_target":"sibling""#),
                (#""second_look":"yes""#, #""second_look":"review""#),
                (#""front_file":"2f""#, #""front_file":"1f""#),
                (#""front_file":"2f""#, #""front_file":"2f","page_dispute":true"#),
                (#""back_file":"1b""#, #""back_file":"1b","shared_image":true"#),
                (#""back_file":"1b""#, #""back_file":"1b","protection":"manual""#),
                (#""back_file":"2b""#, #""back_file":"2b","read_warning":"check""#),
                (#""phase":"identify""#, #""phase":"compare""#),
                (#""scan_id":"repeat""#, #""scan_id":"sibling""#)
            ]
            for (old, replacement) in changes {
                let changed = data.replacingOccurrences(of: old, with: replacement)
                #expect(changed != data)
                store.state = try JSONDecoder().decode(AppState.self, from: Data(changed.utf8))
                #expect(store.macRescanRead(scanID: "repeat", originalID: "first", guided: true) == nil, "\(old)")
                await #expect(throws: APIError.self) { try await store.readOnMac(plan) }
            }
            store.state = try JSONDecoder().decode(AppState.self, from: Data(data.utf8))
            let repeated = try #require(store.state.rescanCenter?.first)
            store.state.rescanCenter?.append(repeated)
            #expect(store.macRescanRead(scanID: "repeat", originalID: "first") == nil)
            #expect(LaneServer.routes.isEmpty)
        }
    }

    @MainActor @Test("An unbound local rescan response refreshes once and cannot restart the read")
    func directedMacReadNeedsReceipt() async throws {
        try await withStore { store in
            let data = directedLibrary()
            store.connectionStatus = .online
            store.state = try JSONDecoder().decode(AppState.self, from: Data(data.utf8))
            let plan = try #require(store.macRescanRead(scanID: "repeat", originalID: "first"))
            let reply = job(8, "Read on this Mac", lane: "work", kind: "identities")
            LaneServer.handler = { _, path, _ in path == "/api/state" ? (200, data) : (200, reply) }
            await #expect(throws: APIError.self) { try await store.readOnMac(plan) }
            await #expect(throws: APIError.self) { try await store.readOnMac(plan) }
            #expect(LaneServer.routes == ["POST \(macRescanRoute)", "GET /api/state"])
            #expect(!store.startingMacRead)
            #expect(store.hasUncertainMacRescanRead(scanID: "repeat", originalID: "first"))
            #expect(store.macRescanRead(scanID: "repeat", originalID: "first") == nil)
        }
    }

    private func directedJob(
        _ number: Int, marker: String, state: String = "running", message: String = "",
        problem: String = "", cardIds: [String] = [], log: [String] = []
    ) -> String {
        let rid = "mac:" + String(repeating: marker, count: 32)
        let ids = cardIds.map { "\"\($0)\"" }.joined(separator: ",")
        return job(number, "Read on this Mac", lane: "work", kind: "identities", state: state,
                   message: message, problem: problem, log: log)
            .replacingOccurrences(of: "{", with: #"{"request_id":"\#(rid)","card_ids":[\#(ids)],"#)
    }

    @MainActor @Test("A missing Mac receipt blocks alternate readers and identification edits on that scan")
    func directedMacReadBlocksAlternativeDispatch() async throws {
        try await withStore { store in
            let data = directedLibrary(guided: true).replacingOccurrences(of: #""external_reader":false"#,
                                                                         with: #""external_reader":true"#)
            store.state = try JSONDecoder().decode(AppState.self, from: Data(data.utf8))
            store.connectionStatus = .online
            store.takeLanes(of: store.state)
            let plan = try #require(store.macRescanRead(scanID: "repeat", originalID: "first", guided: true))
            #expect(store.cardEditBlockReason(for: "repeat", changes: ["player": "Test"]) == nil)
            LaneServer.handler = { _, path, _ in path == "/api/state" ? (200, data) : (URLError.timedOut.rawValue, "") }
            await #expect(throws: APIError.self) { try await store.readOnMac(plan) }
            #expect(store.hasUncertainMacRescanRead(scanID: "repeat", originalID: "first"))
            let routes = LaneServer.routes
            LaneServer.handler = { _, _, _ in (409, "{}") }
            #expect(!store.canDispatchReaderWork(cardID: "repeat"))
            #expect(!store.canDispatchReaderWork(batch: "retakes"))
            #expect(store.canDispatchReaderWork(batch: "elsewhere"))
            await #expect(throws: APIError.self) { try await store.readMissingIdentities(cardID: "repeat") }
            #expect(await store.readCardOnDevice("repeat") == false)
            #expect(store.cardEditBlockReason(for: "repeat", changes: ["player": "Test"]) != nil)
            #expect(store.cardEditWarning(for: "repeat") != nil)
            #expect(store.cardEditBlockReason(for: "repeat", changes: ["notes": "Compare"]) == nil)
            #expect(LaneServer.routes == routes)
            LaneServer.handler = { _, path, _ in
                if path == "/api/jobs" { return (200, #"{"scan":null,"work":null,"queue":null}"#) }
                return (200, data)
            }
            #expect(await store.reconcileMacRescanRead(scanID: "repeat", originalID: "first"))
            #expect(store.canDispatchReaderWork(cardID: "repeat"))
            #expect(store.cardEditBlockReason(for: "repeat", changes: ["player": "Test"]) == nil)
        }
    }

    @MainActor @Test("An unread card requiring pair verification stops before fetching images or posting to a reader")
    func directedMacReadHoldsOrdinaryVerification() async throws {
        try await withStore { store in
            let data = #"""
            {"library":"cards","home":{"source":{"key":"K","name":"C","host":"M","label":"Mac"},
             "batch":"box","tasks":[],"boxes":[],"recent":[]},"cards":[
             {"card_id":"V1","batch":"box","front_file":"v1f","back_file":"v1b","grade_review":{"ai_paused":true,"action":"verify"}}],
             "identity_queue":{"external_reader":true,"items":[],"confirmed":0},"jobs":{"scan":null,"work":null}}
            """#
            store.state = try JSONDecoder().decode(AppState.self, from: Data(data.utf8))
            store.connectionStatus = .online
            store.takeLanes(of: store.state)
            #expect(store.card(withId: "V1")?.pendingMatch == false)
            LaneServer.handler = { _, _, _ in (409, "{}") }
            let routes = LaneServer.routes
            #expect(!store.canDispatchReaderWork(cardID: "V1"))
            await #expect(throws: APIError.self) { try await store.readMissingIdentities(cardID: "V1") }
            #expect(await store.readCardOnDevice("V1") == false)
            #expect(LaneServer.routes == routes)
            store.startDeviceRead(batch: "box")
            #expect(!store.isReadingOnDevice)
            store.cancelDeviceRead()
        }
    }

    @MainActor @Test("An unknown directed read cannot claim another reader's progress, controls or outcome")
    func directedMacReadDoesNotAdoptAnotherJob() async throws {
        try await withStore { store in
            let data = directedLibrary(guided: true)
            store.state = try JSONDecoder().decode(AppState.self, from: Data(data.utf8))
            store.connectionStatus = .online
            store.takeLanes(of: store.state)
            let plan = try #require(store.macRescanRead(scanID: "repeat", originalID: "first", guided: true))
            LaneServer.handler = { _, path, _ in path == "/api/state" ? (200, data) : (URLError.timedOut.rawValue, "") }
            await #expect(throws: APIError.self) { try await store.readOnMac(plan) }
            for phase in ["running", "changed", "appeared", "vanished", "done"] {
                let other = directedJob(20, marker: "a", state: phase == "running" ? phase : "done",
                                        message: "Other card saved.", cardIds: ["other"])
                let changed = directedJob(21, marker: "c", state: "done", cardIds: ["repeat"])
                let polled = phase == "appeared" ? "null" : other
                let shown = phase == "vanished" ? "null" : phase == "changed" ? changed : other
                let snapshot = data.replacingOccurrences(of: #""work":null"#, with: #""work":\#(shown)"#)
                LaneServer.handler = { _, path, _ in
                    if path == "/api/state" { return (200, snapshot) }
                    if path == "/api/jobs" { return (200, #"{"scan":null,"work":\#(polled),"queue":null}"#) }
                    return (404, "{}")
                }
                let reconciled = await store.reconcileMacRescanRead(scanID: "repeat", originalID: "first")
                let outcome = store.directedMacReadOutcome(scanID: "repeat", originalID: "first")
                #expect(outcome?.job == nil)
                #expect(outcome?.message.contains("Other card") != true)
                if phase != "done" {
                    #expect(!reconciled && outcome?.kind == .uncertain)
                } else {
                    #expect(reconciled && outcome == nil)
                }
            }
            #expect(LaneServer.requests(to: macRescanRoute).count == 1)
        }
    }

    @MainActor @Test("A superseded refresh is not a receipt for a directed read")
    func directedMacReadNeedsAppliedRefresh() async throws {
        try await withStore { store in
            let data = directedLibrary(guided: true)
            store.state = try JSONDecoder().decode(AppState.self, from: Data(data.utf8))
            store.connectionStatus = .online
            store.takeLanes(of: store.state)
            let plan = try #require(store.macRescanRead(scanID: "repeat", originalID: "first", guided: true))
            LaneServer.handler = { _, path, _ in path == "/api/state" ? (200, data) : (URLError.timedOut.rawValue, "") }
            await #expect(throws: APIError.self) { try await store.readOnMac(plan) }
            LaneServer.handler = { _, path, _ in
                if path == "/api/jobs" { return (200, #"{"scan":null,"work":null,"queue":null}"#) }
                return (200, data)
            }
            let previous = store.snapshotGeneration
            var earlier = LaneServer.delayNext("/api/state").makeAsyncIterator()
            let reconcile = Task { await store.reconcileMacRescanRead(scanID: "repeat", originalID: "first") }
            let staleReply = try #require(await earlier.next())
            var later = LaneServer.delayNext("/api/state").makeAsyncIterator()
            let refresh = Task { await store.refresh() }
            let freshReply = try #require(await later.next())
            staleReply(200, data)
            #expect(await reconcile.value == false)
            #expect(store.snapshotGeneration == previous)
            #expect(store.hasUncertainMacRescanRead(scanID: "repeat", originalID: "first"))
            freshReply(200, data)
            await refresh.value
            #expect(await store.reconcileMacRescanRead(scanID: "repeat", originalID: "first"))
            #expect(LaneServer.requests(to: macRescanRoute).count == 1)
        }
    }

    @MainActor @Test("Replacing a completed read with a tool cannot make stale cards current")
    func directedMacReadWaitsAcrossReplacement() async throws {
        try await withStore { store in
            let data = directedLibrary(guided: true)
            store.state = try JSONDecoder().decode(AppState.self, from: Data(data.utf8))
            store.connectionStatus = .online
            store.takeLanes(of: store.state)
            let running = directedJob(14, marker: "b")
            LaneServer.handler = { _, path, _ in path == macRescanRoute ? (200, running) : (200, data) }
            let plan = try #require(store.macRescanRead(scanID: "repeat", originalID: "first", guided: true))
            try await store.readOnMac(plan)
            let done = directedJob(14, marker: "b", state: "done", cardIds: ["repeat"])
            let prices = job(15, "Prices", lane: "work", kind: "tool", state: "done")
            for value in [done, prices] {
                let snapshot = data.replacingOccurrences(of: #""work":null"#, with: #""work":\#(value)"#)
                store.takeLanes(of: try JSONDecoder().decode(AppState.self, from: Data(snapshot.utf8)))
                let outcome = store.directedMacReadOutcome(scanID: "repeat", originalID: "first")
                #expect(outcome?.kind == .running && outcome?.message == "Refreshing saved scans…")
                #expect(store.macRescanRead(scanID: "repeat", originalID: "first", guided: true) == nil)
            }
            let newest = data.replacingOccurrences(of: #""work":null"#, with: #""work":\#(prices)"#)
            LaneServer.handler = { _, _, _ in (200, newest) }
            await store.refresh()
            #expect(store.directedMacReadOutcome(scanID: "repeat", originalID: "first")?.kind == .review)
            #expect(LaneServer.requests(to: macRescanRoute).count == 1)
        }
    }

    @MainActor @Test("Uncertain directed reads stay blocked across rebuilds until Jobs reconciles and active jobs poll promptly")
    func directedMacReadUncertainReconciliation() async throws {
        for failure in [(URLError.timedOut.rawValue, ""), (500, #"{"error":"Interrupted"}"#),
                        (200, job(8, "Read on this Mac", lane: "work", kind: "identities"))] {
            try await withStore { store in
                let data = directedLibrary(guided: true)
                store.state = try JSONDecoder().decode(AppState.self, from: Data(data.utf8))
                store.connectionStatus = .online
                store.takeLanes(of: store.state)
                #expect(store.scheduledPollPause == 15)
                let plan = try #require(store.macRescanRead(scanID: "repeat", originalID: "first", guided: true))
                LaneServer.handler = { _, path, _ in path == "/api/state" ? (200, data) : failure }
                await #expect(throws: APIError.self) { try await store.readOnMac(plan) }
                #expect(store.hasUncertainMacRescanRead(scanID: "repeat", originalID: "first"))
                #expect(store.directedMacReadOutcome(scanID: "repeat", originalID: "first")?.kind == .uncertain)
                #expect(store.directedMacReadOutcome(scanID: "repeat", originalID: "first")?.needsReconciliation == true)
                #expect(store.directedMacReadOutcome(scanID: "repeat", originalID: "another") == nil)
                // View rebuilds and plain state refreshes cannot bypass the uncertain hold.
                #expect(store.macRescanRead(scanID: "repeat", originalID: "first") == nil)
                #expect(store.macRescanRead(scanID: "repeat", originalID: "first", guided: true) == nil)
                await store.refresh()
                #expect(store.hasUncertainMacRescanRead(scanID: "repeat", originalID: "first"))
                #expect(store.macRescanRead(scanID: "repeat", originalID: "first", guided: true) == nil)
                await #expect(throws: APIError.self) { try await store.readOnMac(plan) }
                #expect(LaneServer.requests(to: macRescanRoute).count == 1)

                // A refresh that discovers an active job immediately switches polling from 15s to 1s.
                let running = directedJob(9, marker: "b", state: "running")
                let withRunning = data.replacingOccurrences(of: #""work":null"#, with: #""work":\#(running)"#)
                let beforeGen = store.pollGeneration
                LaneServer.handler = { _, path, _ in
                    if path == "/api/state" { return (200, withRunning) }
                    if path == "/api/jobs" { return (200, #"{"scan":null,"work":\#(running),"queue":null}"#) }
                    return (404, "{}")
                }
                await store.refresh()
                #expect(store.jobs.work?.isRunning == true)
                #expect(store.scheduledPollPause == 1)
                #expect(store.pollGeneration > beforeGen)
                // Reconciliation while /api/jobs reports a running job or fails keeps retry blocked.
                #expect(await store.reconcileMacRescanRead(scanID: "repeat", originalID: "first") == false)
                #expect(store.hasUncertainMacRescanRead(scanID: "repeat", originalID: "first"))
                LaneServer.handler = { _, path, _ in
                    path == "/api/jobs" ? (503, "{}") : (200, data)
                }
                #expect(await store.reconcileMacRescanRead(scanID: "repeat", originalID: "first") == false)
                #expect(store.hasUncertainMacRescanRead(scanID: "repeat", originalID: "first"))

                // Once Jobs and state both confirm idle with no running job, explicit retry is unlocked.
                LaneServer.handler = { _, path, _ in
                    if path == "/api/jobs" { return (200, #"{"scan":null,"work":null,"queue":null}"#) }
                    if path == "/api/state" { return (200, data) }
                    return (404, "{}")
                }
                #expect(await store.reconcileMacRescanRead(scanID: "repeat", originalID: "first") == true)
                #expect(!store.hasUncertainMacRescanRead(scanID: "repeat", originalID: "first"))
                #expect(store.directedMacReadOutcome(scanID: "repeat", originalID: "first") == nil)
                #expect(store.macRescanRead(scanID: "repeat", originalID: "first", guided: true) != nil)
            }
        }

        // A lost POST whose catch-block refresh immediately sees the running job switches polling from 15s to 1s.
        try await withStore { store in
            let data = directedLibrary(guided: true)
            let running = directedJob(15, marker: "9", state: "running")
            let withRunning = data.replacingOccurrences(of: #""work":null"#, with: #""work":\#(running)"#)
            store.state = try JSONDecoder().decode(AppState.self, from: Data(data.utf8))
            store.connectionStatus = .online
            store.takeLanes(of: store.state)
            #expect(store.scheduledPollPause == 15)
            let beforeGen = store.pollGeneration
            let plan = try #require(store.macRescanRead(scanID: "repeat", originalID: "first", guided: true))
            LaneServer.handler = { _, path, _ in
                path == "/api/state" ? (200, withRunning) : (URLError.timedOut.rawValue, "")
            }
            await #expect(throws: APIError.self) { try await store.readOnMac(plan) }
            #expect(store.jobs.work?.isRunning == true)
            #expect(store.scheduledPollPause == 1)
            #expect(store.pollGeneration > beforeGen)
            #expect(store.hasUncertainMacRescanRead(scanID: "repeat", originalID: "first"))
            #expect(store.macRescanRead(scanID: "repeat", originalID: "first", guided: true) == nil)
        }
    }

    @MainActor @Test("Targeted Mac job outcomes stay visible for pair and guided views without false linking claims")
    func directedMacReadOutcomes() async throws {
        // Failed, skipped/problem, and manual no-match keep the rescan pending and surface exact text.
        try await withStore { store in
            let data = directedLibrary(guided: true)
            store.state = try JSONDecoder().decode(AppState.self, from: Data(data.utf8))
            store.connectionStatus = .online
            let failed = directedJob(8, marker: "a", state: "failed",
                                     message: "The Mac reader is unavailable. Check the scans manually.")
            let stateFailed = data.replacingOccurrences(of: #""work":null"#, with: #""work":\#(failed)"#)
            LaneServer.handler = { _, path, _ in path == "/api/state" ? (200, stateFailed) : (200, failed) }
            let plan1 = try #require(store.macRescanRead(scanID: "repeat", originalID: "first", guided: true))
            try await store.readOnMac(plan1)
            let failedOut = try #require(store.directedMacReadOutcome(scanID: "repeat", originalID: "first"))
            #expect(failedOut.kind == .failed && failedOut.message.contains("Mac reader is unavailable"))
            #expect(store.directedMacReadOutcome(scanID: "repeat", originalID: "other") == nil)
            #expect(store.card(withId: "repeat")?.pendingMatch == true && store.card(withId: "repeat")?.duplicate.isEmpty == true)

            let running = directedJob(9, marker: "b", state: "running")
            let skipped = directedJob(9, marker: "b", state: "done",
                                      message: "No match saved. Check the rescan manually in Matches.",
                                      problem: "1 skipped. Check the images or refresh Matches.",
                                      log: ["repeat · Could not read both images. Check this card in Matches."])
            let stateSkipped = data.replacingOccurrences(of: #""work":null"#, with: #""work":\#(skipped)"#)
            LaneServer.handler = { _, path, _ in path == macRescanRoute ? (200, running) : (200, stateSkipped) }
            let plan2 = try #require(store.macRescanRead(scanID: "repeat", originalID: "first", guided: true))
            try await store.readOnMac(plan2)
            #expect(store.directedMacReadOutcome(scanID: "repeat", originalID: "first")?.kind == .running)
            LaneServer.handler = { _, path, _ in
                path == "/api/jobs" ? (200, #"{"scan":null,"work":\#(skipped),"queue":null}"#) : (200, stateSkipped)
            }
            await store.refreshJobs()
            let skipOut = try #require(store.directedMacReadOutcome(scanID: "repeat", originalID: "first"))
            #expect(skipOut.kind == .problem)
            #expect(skipOut.message.contains("No match saved") && skipOut.message.contains("1 skipped"))
            #expect(skipOut.detail.contains("Could not read both images"))
            #expect(store.card(withId: "repeat")?.pendingMatch == true)

            let manual = directedJob(10, marker: "c", state: "done",
                                     message: "No match saved. Check the rescan manually in Matches.")
            let stateManual = data.replacingOccurrences(of: #""work":null"#, with: #""work":\#(manual)"#)
            LaneServer.handler = { _, path, _ in path == macRescanRoute ? (200, manual) : (200, stateManual) }
            let plan3 = try #require(store.macRescanRead(scanID: "repeat", originalID: "first", guided: true))
            try await store.readOnMac(plan3)
            let manualOut = try #require(store.directedMacReadOutcome(scanID: "repeat", originalID: "first"))
            #expect(manualOut.kind == .manual && manualOut.message.contains("No match saved"))
            #expect(store.card(withId: "repeat")?.pendingMatch == true)

            // Superseded running job blocks retry until Jobs reconciliation.
            let runSup = directedJob(11, marker: "d", state: "running")
            let unrelated = job(12, "Prices", lane: "work", kind: "tool", state: "done", message: "Done")
            LaneServer.handler = { _, path, _ in path == macRescanRoute ? (200, runSup) : (200, data) }
            let plan4 = try #require(store.macRescanRead(scanID: "repeat", originalID: "first", guided: true))
            try await store.readOnMac(plan4)
            LaneServer.handler = { _, path, _ in
                path == "/api/jobs" ? (200, #"{"scan":null,"work":\#(unrelated),"queue":null}"#) : (200, data)
            }
            await store.refreshJobs()
            let supOut = try #require(store.directedMacReadOutcome(scanID: "repeat", originalID: "first"))
            #expect(supOut.kind == .superseded && supOut.needsReconciliation)
            #expect(store.macRescanRead(scanID: "repeat", originalID: "first", guided: true) == nil)
        }

        // Review conflict preserves warning and pending match; clean identification clears banner without linking.
        try await withStore { store in
            let data = directedLibrary(guided: true)
            store.state = try JSONDecoder().decode(AppState.self, from: Data(data.utf8))
            store.connectionStatus = .online
            let reviewJob = directedJob(13, marker: "e", state: "done",
                                        message: "Check the rescan in Matches. The reading needs review and no copy was linked.",
                                        cardIds: ["repeat"])
            let reviewed = data
                .replacingOccurrences(of: #""second_look":"yes""#,
                                      with: #""second_look":"review","read_by":"Mac","read_warning":"Different names appear on the two faces.""#)
                .replacingOccurrences(of: #""work":null"#, with: #""work":\#(reviewJob)"#)
            LaneServer.handler = { _, path, _ in path == macRescanRoute ? (200, reviewJob) : (200, reviewed) }
            let plan = try #require(store.macRescanRead(scanID: "repeat", originalID: "first", guided: true))
            try await store.readOnMac(plan)
            let revOut = try #require(store.directedMacReadOutcome(scanID: "repeat", originalID: "first"))
            #expect(revOut.kind == .review && revOut.message.contains("no copy was linked"))
            #expect(store.card(withId: "repeat")?.pendingMatch == true)
            #expect(store.card(withId: "repeat")?.readWarning?.contains("Different names") == true)
            #expect(store.macRescanRead(scanID: "repeat", originalID: "first", guided: true) == nil)
        }

        // Clean identification clears the directed job banner once state catches up, keeping copy confirmation explicit.
        try await withStore { store in
            let data = directedLibrary(guided: true)
            store.state = try JSONDecoder().decode(AppState.self, from: Data(data.utf8))
            store.connectionStatus = .online
            let idJob = directedJob(14, marker: "f", state: "done",
                                    message: "Rescan identified. Compare both faces in Matches and confirm the physical copy.",
                                    cardIds: ["repeat"])
            let identified = data
                .replacingOccurrences(of: #""second_look":"yes""#,
                                      with: #""second_look":"review","card_code":"1975-X-1","read_by":"Mac""#)
                .replacingOccurrences(of: #""work":null"#, with: #""work":\#(idJob)"#)
            LaneServer.handler = { _, path, _ in path == macRescanRoute ? (200, idJob) : (200, identified) }
            let plan = try #require(store.macRescanRead(scanID: "repeat", originalID: "first", guided: true))
            try await store.readOnMac(plan)
            #expect(store.directedMacReadOutcome(scanID: "repeat", originalID: "first") == nil)
            #expect(store.card(withId: "repeat")?.pendingMatch == true)
            #expect(store.card(withId: "repeat")?.duplicate.isEmpty == true)
            #expect(store.macRescanRead(scanID: "repeat", originalID: "first", guided: true) == nil)
        }
    }

    @MainActor @Test("An explicit retry saves one device disagreement from the original images only")
    func retryUnsentPairReview() async throws {
        for pending in [false, true] {
            try await withStore { store in
                try prepareRead(store, Self.crossed(), pending: pending, reply: "", status: URLError.timedOut.rawValue)
                #expect(await store.readCardOnDevice("A1") == false)
                #expect(store.hasUnsavedPairReview(for: "A1"))
                let previous = LaneServer.requests(to: Self.readPath).count
                try prepareRead(store, Self.crossed(), pending: pending)
                await store.retryPairReview("A1")
                #expect(!store.hasUnsavedPairReview(for: "A1"))
                await store.retryPairReview("A1")
                #expect(LaneServer.requests(to: Self.readPath).count == previous + 1)
                #expect(LaneServer.requests(to: Self.decidePath).isEmpty)
                #expect(LaneServer.requests(to: "/api/card/A1").isEmpty)
                #expect(!LaneServer.routes.contains(where: { $0.hasPrefix("POST /api/scan") }))
            }
        }
    }

    @MainActor @Test("A lost reply on a pending on-device conflict reconciles only from a matching saved conflict on the same media")
    func pendingDeviceReviewReconciliation() async throws {
        try await withStore { store in
            let warning = "The reader found different names. One may be a team name or print credit."
            let initial = """
            {"library":"/test","cards":[{"card_id":"A1","batch":"one","unread":true,"position":1,
            "second_look":"yes","edit_version":"card-v1","device_review_version":"pair-v1",
            "front_file":"f.jpg","back_file":"b.jpg"}],
            "rescan_center":[{"card_id":"A1","kind":"match","pulled":false,"requested":true,"priority":-1,
            "locations":[],"reason":"Identify this new scan before linking it to an original.",
            "target_id":"orig","candidates":[]}],
            "identity_queue":{"confirmed":0,"items":[]},
            "home":{"source":{"key":"A","label":"Mac","host":"local","name":"test"},
                    "tasks":[],"boxes":[],"batch":"one","recent":[]}}
            """
            let savedConflict = """
            {"library":"/test","cards":[{"card_id":"A1","batch":"one","unread":true,"position":1,
            "second_look":"review","edit_version":"card-v2","device_review_version":"pair-v2",
            "front_file":"f.jpg","back_file":"b.jpg","read_by":"Mac","read_warning":"\(warning)",
            "identify_note":"\(warning)","grade_review":{"level":"low","action":"verify","advice":"Check pair",
            "edge_status":"pending","edge_ceilings":[],"conflict":false,"warnings":[],"limiter":"","ai_paused":true}}],
            "rescan_center":[{"card_id":"A1","kind":"match","pulled":false,"requested":true,"priority":-1,
            "locations":[],"reason":"\(warning)","target_id":"orig","candidates":[]}],
            "identity_queue":{"confirmed":0,"items":[]},
            "home":{"source":{"key":"A","label":"Mac","host":"local","name":"test"},
                    "tasks":[],"boxes":[],"batch":"one","recent":[]}}
            """
            store.state = try JSONDecoder().decode(AppState.self, from: Data(initial.utf8))
            store.connectionStatus = .online
            store.guideMatcher = GuideMatcher(guide: OfflineGuide(version: "test", sets: []))
            store.deviceReader = { _, _, _, _, _, _, _ in Self.crossed() }
            LaneServer.handler = { _, path, _ in
                switch path {
                case "/image/f.jpg", "/image/b.jpg": return (200, "scan")
                case "/api/ping": return (200, Self.reviewPing)
                case Self.readPath: return (URLError.timedOut.rawValue, "")
                case "/api/state": return (200, initial)
                default: return (404, "{}")
                }
            }
            #expect(await store.readCardOnDevice("A1") == false)
            #expect(store.unsavedPairReviews["A1"] != nil && store.hasUnsavedPairReview(for: "A1"))

            // An unsaved disagreement cannot be cleared by a manual identity,
            // a quick confirmation or a grade. Recovery actions stay available.
            let routes = LaneServer.routes
            for changes in [["player": "TEST"], ["own_grade": "8"], ["triage": "submit"]] {
                #expect(store.cardEditBlockReason(for: "A1", changes: changes) != nil)
                #expect(await store.updateCard("A1", changes: changes, version: "card-v1") == false)
            }
            for changes in [["notes": "Check"], ["protection": "manual"], ["own_grade": ""], ["triage": ""]] {
                #expect(store.cardEditBlockReason(for: "A1", changes: changes) == nil)
            }
            #expect(store.quickReviewConfirmIssue(for: "A1") != nil)
            #expect(store.cardEditWarning(for: "A1") != nil)
            #expect(LaneServer.routes == routes)

            // Direct state assignment without a live server refresh must not clear the hold.
            store.state = try JSONDecoder().decode(AppState.self, from: Data(savedConflict.utf8))
            #expect(store.unsavedPairReviews["A1"] != nil)
            store.state = try JSONDecoder().decode(AppState.self, from: Data(initial.utf8))

            // Unproven refreshed states must keep unsavedPairReviews held.
            let unproven: [String] = [
                initial,
                initial.replacingOccurrences(of: #""card_id":"A1","batch""#, with: #""card_id":"A1","read_by":"hand","batch""#),
                savedConflict.replacingOccurrences(of: #""read_warning":"\#(warning)","#, with: ""),
                savedConflict.replacingOccurrences(of: #""second_look":"review""#, with: #""second_look":"review","card_code":"1975-X-1""#),
                savedConflict.replacingOccurrences(of: #""edit_version":"card-v2""#, with: #""edit_version":"card-v1""#),
                savedConflict.replacingOccurrences(of: #""device_review_version":"pair-v2""#, with: #""device_review_version":"pair-v1""#),
                savedConflict.replacingOccurrences(of: #""front_file":"f.jpg""#, with: #""front_file":"other.jpg""#),
                savedConflict.replacingOccurrences(of: #""action":"verify""#, with: #""action":"inspect""#),
                savedConflict.replacingOccurrences(of: #""candidates":[]"#, with: #""candidates":["orig"]"#),
                savedConflict.replacingOccurrences(of: #""candidates":[]"#, with: #""candidates":[],"local_read_version":"\#(String(repeating: "a", count: 64))""#),
                savedConflict.replacingOccurrences(of: #""read_by":"Mac""#, with: #""read_by":"iPhone""#),
                savedConflict.replacingOccurrences(of: #""identify_note":"\#(warning)""#, with: #""identify_note":"Other note""#),
                savedConflict.replacingOccurrences(of: #""reason":"\#(warning)""#, with: #""reason":"Different reason""#)
            ]
            for snapshot in unproven {
                LaneServer.handler = { _, path, _ in path == "/api/state" ? (200, snapshot) : (404, "{}") }
                await store.refresh()
                #expect(store.unsavedPairReviews["A1"] != nil, "Should remain held for unproven state")
            }

            // Failed refresh keeps the hold.
            LaneServer.handler = { _, _, _ in (503, "{}") }
            await store.refresh()
            #expect(store.unsavedPairReviews["A1"] != nil)

            // A retry must refresh before reading. An unknown state or a changed
            // image path with the old stamp cannot be posted as the same pair.
            let sent = LaneServer.requests(to: Self.readPath).count
            await store.retryPairReview("A1")
            let changed = initial.replacingOccurrences(of: "f.jpg", with: "changed.jpg")
            LaneServer.handler = { _, path, _ in path == "/api/state" ? (200, changed) : (404, "{}") }
            await store.retryPairReview("A1")
            #expect(LaneServer.requests(to: Self.readPath).count == sent)
            #expect(LaneServer.requests(to: "/image/changed.jpg").isEmpty)
            #expect(store.hasUnsavedPairReview(for: "A1"))

            // Live refresh returning the real matching saved conflict on the exact same media clears the hold.
            LaneServer.handler = { _, path, _ in path == "/api/state" ? (200, savedConflict) : (404, "{}") }
            await store.retryPairReview("A1")
            #expect(LaneServer.requests(to: Self.readPath).count == sent)
            #expect(store.unsavedPairReviews.isEmpty)
            #expect(!store.hasUnsavedPairReview(for: "A1"))

            // The reconciled server conflict still blocks a subsequent weaker/clean on-device read.
            store.deviceReader = { _, _, _, _, _, _, _ in
                DeviceCardReading(confidence: .sure, year: "1975", brand: "Topps", cardNumber: "320", player: "PETE ROSE")
            }
            let beforePosts = LaneServer.requests(to: Self.readPath).count
            #expect(await store.readCardOnDevice("A1") == false)
            #expect(LaneServer.requests(to: Self.readPath).count == beforePosts)
        }
    }

    @MainActor @Test("Guided blocked steps preserve the specific session disagreement message without leaking ready-phase advice")
    func guidedBlockedShowsSpecificConflict() throws {
        let banner = "Check the scan pair before continuing this rescan."
        let identifyJSON = """
        {"card_id":"first","scan_id":"repeat","phase":"identify","reason":"Missing corner",
         "message":"The reader found different names. One may be a team name or print credit.",
         "old_front":"2","old_back":"2","locations":[]}
        """
        let identify = try JSONDecoder().decode(RescanSession.Request.self, from: Data(identifyJSON.utf8))
        var scan = Card(cardId: "repeat")
        scan.readWarning = "The reader found different names. One may be a team name or print credit."
        let detail = try #require(AppStore.guidedBlockedDetail(for: identify, scan: scan, banner: banner))
        #expect(detail == "The reader found different names. One may be a team name or print credit.")

        let genericJSON = identifyJSON.replacingOccurrences(
            of: "The reader found different names. One may be a team name or print credit.",
            with: "Identify the new scan before comparing it."
        )
        let generic = try JSONDecoder().decode(RescanSession.Request.self, from: Data(genericJSON.utf8))
        let combined = try #require(AppStore.guidedBlockedDetail(for: generic, scan: scan, banner: banner))
        #expect(combined.contains("Identify the new scan") && combined.contains("The reader found different names"))

        let readyJSON = identifyJSON.replacingOccurrences(of: #""phase":"identify""#, with: #""phase":"ready""#)
        let ready = try JSONDecoder().decode(RescanSession.Request.self, from: Data(readyJSON.utf8))
        #expect(AppStore.guidedBlockedDetail(for: ready, scan: scan, banner: banner) == nil)
    }

    @MainActor @Test("Local-only gating blocks external rescan reads and 404 on /api/rescans/local/v1 points to Matches and manual fallback")
    func directedMacReadLocalOnlyAnd404() async throws {
        try await withStore { store in
            let data = directedLibrary(guided: true)
            store.state = try JSONDecoder().decode(AppState.self, from: Data(data.utf8))
            store.connectionStatus = .online
            let plan = try #require(store.macRescanRead(scanID: "repeat", originalID: "first", guided: true))
            LaneServer.handler = { _, path, _ in path == "/api/state" ? (200, data) : (404, "{}") }
            do {
                try await store.readOnMac(plan)
                Issue.record("Expected 404 error")
            } catch APIError.httpError(404, let message) {
                #expect(message.contains("Matches") && message.contains("manually"))
                #expect(!message.contains("Identification"))
            }
            #expect(!store.hasUncertainMacRescanRead(scanID: "repeat", originalID: "first"))

            // Local-only mode blocks external library reads even when identity_queue is absent.
            let readerOnly = data
                .replacingOccurrences(of: #""library":"cards""#, with: #""library":"cards","mac_reader_only":true"#)
                .replacingOccurrences(of: #""external_reader":false"#, with: #""external_reader":false,"mac_reader_only":true"#)
            store.state = try JSONDecoder().decode(AppState.self, from: Data(readerOnly.utf8))
            #expect(store.macReaderOnly)
            #expect(store.macRescanRead(scanID: "repeat", originalID: "first", guided: true) != nil)
            await #expect(throws: APIError.self) { try await store.readMissingIdentities(cardID: "repeat") }
            store.state.identityQueue = nil
            #expect(store.macReaderOnly)
            #expect(store.macRescanRead(scanID: "repeat", originalID: "first", guided: true) == nil)
            await #expect(throws: APIError.self) { try await store.readMissingIdentities(cardID: "repeat") }
            #expect(LaneServer.requests(to: "/api/identities/read").isEmpty)
        }
    }

    private func macLibrary(_ ids: [String] = ["B", "away", "A"], work: String = "null",
                            flags: String = #""local_reader":true,"external_reader":false,"#) -> String {
        let cards = ids.reversed().map {
            #"{"card_id":"\#($0)","batch":"\#($0 == "away" ? "other" : "box")","front_file":"f","back_file":"b"}"#
        }
        let rows = ids.map {
            #"{"card_id":"\#($0)","version":"\#($0)-v1","read":false,"status":"waiting","can_read":true,"can_read_local":true}"#
        }
        return """
        {"library":"cards","home":{"source":{"key":"K","name":"C","host":"M","label":"Mac"},
         "batch":"box","tasks":[],"boxes":[],"recent":[]},"cards":[\(cards.joined(separator: ","))],
         "identity_queue":{\(flags)"items":[\(rows.joined(separator: ","))],"confirmed":0},
         "jobs":{"scan":null,"work":\(work)}}
        """
    }

    #if os(macOS)
    @MainActor @Test("Reader setup and choosing This Mac wait for an explicit start before touching a library")
    func macIdentitySetup() async throws {
        let suite = "MacSetup.\(UUID().uuidString)"
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        let old = AppStore(defaultServerURL: "", userDefaults: defaults, session: LaneServer.session())
        old.serverURLString = "http://example.invalid"
        old.authToken = "previous"
        let setup = LocalServerManager(defaults: defaults, setupMacReader: true)
        let store = AppStore(userDefaults: defaults, session: LaneServer.session(), startDisconnected: true)
        LaneServer.forget()
        #expect(store.client == nil && store.authToken.isEmpty)
        #expect(setup.backendMode == .local && setup.macReaderOnly)
        let reopened = LocalServerManager(defaults: defaults)
        #expect(reopened.backendMode == .local && reopened.macReaderOnly)
        await setup.ensureRunning(store: store)
        #expect(!setup.ownsServer && setup.status == .stopped && store.client == nil)
        setup.backendMode = .remote
        setup.executablePath = "/no/program/selected"
        await setup.switchMode(.local, store: old)
        #expect(!setup.ownsServer && setup.status == .stopped && old.client == nil)
        old.serverURLString = "http://example.invalid"
        setup.port = 0
        await setup.ensureRunning(store: old)
        #expect(old.client == nil && !setup.ownsServer)
        setup.port = 8765
        for unselected in ["", ".", "/", "my_cards", "/missing-" + UUID().uuidString] {
            setup.libraryPath = unselected
            await setup.restart(store: old)
            guard case .error(let reason) = setup.status else {
                Issue.record("Expected a library selection error")
                continue
            }
            #expect(reason.contains("Library folder") && old.client == nil)
        }
        #expect(LaneServer.requests(to: "/api/ping").isEmpty && LaneServer.requests(to: "/api/state").isEmpty)
    }

    @MainActor @Test("Cached and fresh cards must belong to the verified local reader even if its port is reused")
    func macIdentityReaderState() async throws {
        let source = macLibrary(["A"], flags: #""local_reader":true,"external_reader":false,"mac_reader_only":true,"#)
            .replacingOccurrences(of: #""library":"cards""#, with: #""library":"cards","mac_reader_only":true"#)
        let address = "http://127.0.0.1:8765"
        for (folder, key, matches) in [("cards", "K", true), ("other", "K", false), ("cards", "J", false)] {
            try await withStore { store in
                LaneServer.handler = { _, path, _ in path == "/api/state" ? (200, source) : (404, "{}") }
                store.serverURLString = address
                await store.refresh()
                #expect(store.connectionStatus.isOnline && store.state.cards.count == 1)
                store.serverURLString = ""
                let answer = #"{"ok":true,"app":"card-grading","mac_reader_only":true,"library":"\#(folder)","library_key":"\#(key)"}"#
                let ping = try JSONDecoder().decode(PingInfo.self, from: Data(answer.utf8))
                store.openMacReader(at: address, token: "", confirmed: ping)
                LaneServer.handler = { _, _, _ in (503, "{}") }
                await store.refresh()
                #expect(!store.connectionStatus.isOnline)
                #expect(store.state.cards.count == (matches ? 1 : 0))
                #expect((store.lastSyncedAt != nil) == matches)
                LaneServer.handler = { _, path, _ in path == "/api/state" ? (200, source) : (404, "{}") }
                await store.refresh()
                #expect(store.connectionStatus.isOnline == matches)
                #expect(store.state.cards.count == (matches ? 1 : 0))
                let mixed = source.replacingOccurrences(of: #""mac_reader_only":true"#, with: #""mac_reader_only":false"#)
                let contradictory = [
                    source.replacingOccurrences(of: #""external_reader":false"#, with: #""external_reader":true"#),
                    source.replacingOccurrences(of: #""local_reader":true"#, with: #""local_reader":false"#),
                    source.replacingOccurrences(of: #""library":"cards","mac_reader_only":true"#, with: #""library":"cards""#)
                ]
                for broken in contradictory {
                    LaneServer.handler = { _, _, _ in (200, broken) }
                    await store.refresh()
                    #expect(!store.connectionStatus.isOnline)
                    #expect(store.macReaderOnly && store.client?.requiresMacReader == true)
                }
                LaneServer.handler = { _, _, _ in (200, mixed) }
                await store.refresh()
                #expect(!store.connectionStatus.isOnline)
                store.serverURLString = "http://lanes.local:8765"
                await store.refresh()
                #expect(store.connectionStatus.isOnline && !store.macReaderOnly)
            }
        }
    }
    #endif

    @MainActor @Test("Reader-only sessions keep older controls from dispatching external work")
    func macIdentityNoExternalJobs() async throws {
        try await withStore { store in
            store.connectionStatus = .online
            let json = macLibrary(flags: #""local_reader":true,"external_reader":false,"mac_reader_only":true,"#)
            store.state = try JSONDecoder().decode(AppState.self, from: Data(json.utf8))
            #expect(store.macReaderOnly)
            #expect(store.canRunTools && store.macIdentityRead() != nil)
            #expect(store.labelAndScoreRow()?.actions.contains(.runNow) != true)
            await store.checkBlockedServers()
            await store.labelAndScoreNow()
            await store.updateSetting("auto", value: true)
            await store.startAIGrade(redo: true)
            let graded = await store.aiGradeCard("A")
            #expect(!graded)
            await store.startIdentify(redo: true)
            await store.startProcess(redo: true)
            await store.saveReader(url: "https://example.invalid", model: "fixture")
            await store.saveGrader(url: "https://example.invalid")
            await store.checkReader(notify: true)
            await store.checkGrader(notify: true)
            await store.startFetchPricesAPI(token: "", onlyMissing: true)
            for path in ["https://example.invalid/cards.csv", "//example.invalid/guide.csv"] {
                await store.startImportPricesCSV(source: path, year: "", brand: "", sport: "baseball")
            }
            #expect(LaneServer.routes.isEmpty)
            #expect(store.macIdentityRead() != nil)
            store.state = try JSONDecoder().decode(AppState.self, from: Data(macLibrary().utf8))
            #expect(!store.macReaderOnly)
        }
    }

    @MainActor @Test("Only advertised Mac reads are offered, independently of the device and external choices")
    func macIdentityCapabilities() async throws {
        try await withStore { store in
            store.connectionStatus = .online
            for (flags, local, external) in [
                ("", false, true), (#""local_reader":"true","#, false, false),
                (#""local_reader":true,"#, true, false),
                (#""local_reader":true,"external_reader":true,"#, true, true),
                (#""local_reader":true,"external_reader":true,"mac_reader_only":true,"#, true, false)
            ] {
                store.state = try JSONDecoder().decode(AppState.self, from: Data(macLibrary(flags: flags).utf8))
                #expect((store.macIdentityRead() != nil) == local)
                #expect(store.state.identityQueue?.allowsExternalReader == external)
                #expect(try JSONDecoder().decode(AppState.self, from: JSONEncoder().encode(store.state)) == store.state)
                if !external { await #expect(throws: APIError.self) { try await store.readMissingIdentities() } }
            }
            let base = macLibrary(["A"])
            for text in [
                macLibrary(["A", "A"]), base.replacingOccurrences(of: #""key":"K""#, with: #""key":" ""#),
                base.replacingOccurrences(of: "A-v1", with: " "),
                base.replacingOccurrences(of: #""can_read_local":true"#, with: #""can_read_local":1"#),
                base.replacingOccurrences(of: #","can_read_local":true"#, with: ""),
                base.replacingOccurrences(of: "waiting", with: "later"),
                base.replacingOccurrences(of: #""read":false"#, with: #""read":true"#),
                base.replacingOccurrences(of: #""read":false"#, with: #""read":false,"check_pair":true"#),
                base.replacingOccurrences(of: #""back_file":"b""#, with: #""back_file":"f""#),
                base.replacingOccurrences(of: #""back_file":"b""#, with: #""back_file":"b","protection":"held""#)
            ] {
                store.state = try JSONDecoder().decode(AppState.self, from: Data(text.utf8))
                #expect(store.macIdentityRead() == nil)
            }
            #expect(LaneServer.routes.isEmpty)
        }
    }

    @MainActor @Test("Shared scans cannot enter Mac reads or match an earlier editable view")
    func macIdentitySharedScan() async throws {
        try await withStore { store in
            let original = macLibrary(["A"])
            let decoder = JSONDecoder()
            let state = try decoder.decode(AppState.self, from: Data(original.utf8))
            let editable = try #require(state.identityQueue?.items.first)
            store.connectionStatus = .online
            store.state = state
            #expect(store.macIdentityRead(item: editable) != nil)
            for flag in ["true", "null", "0", #""false""#] {
                let text = original.replacingOccurrences(of: #""can_read":true"#,
                    with: #""can_read":true,"shared_image":\#(flag)"#)
                store.state = try decoder.decode(AppState.self, from: Data(text.utf8))
                let held = try #require(store.state.identityQueue?.items.first)
                #expect(!held.matchesDetail(editable))
                #expect(!editable.matchesDetail(held))
                #expect(held.matchesDetail(held))
                #expect(store.macIdentityRead(item: held) == nil)
                #expect(store.macIdentityRead(batch: "box") == nil)
            }
        }
    }

    @MainActor @Test("The Mac receives only the current exact box or single saved selection, once in queue order")
    func macIdentitySelection() async throws {
        for single in [true, false] {
            try await withStore { store in
                let state = macLibrary()
                store.state = try JSONDecoder().decode(AppState.self, from: Data(state.utf8))
                store.connectionStatus = .online
                let first = try #require(store.state.identityQueue?.items.first)
                var detail = first
                detail.canReadLocal = nil
                #expect(first.matchesDetail(detail))
                let item = single ? detail : nil
                let scope = single ? "" : "box"
                let plan = try #require(store.macIdentityRead(batch: scope, item: item))
                detail.canReadLocal = false
                #expect(store.macIdentityRead(item: detail) == nil)
                await #expect(throws: APIError.self) { try await store.readOnMac(plan, batch: "other", item: item) }
                let reordered = single ? [] : [macLibrary(["A", "away", "B"])]
                for changed in reordered + [state.replacingOccurrences(of: "B-v1", with: "B-v2"),
                                             state.replacingOccurrences(of: #""key":"K""#, with: #""key":"new""#)] {
                    store.state = try JSONDecoder().decode(AppState.self, from: Data(changed.utf8))
                    await #expect(throws: APIError.self) { try await store.readOnMac(plan, batch: scope, item: item) }
                }
                store.state = try JSONDecoder().decode(AppState.self, from: Data(state.utf8))
                await #expect(throws: APIError.self) { try await store.readOnMac(plan, batch: scope, item: item) }
                #expect(LaneServer.routes.isEmpty)
                let fresh = try #require(store.macIdentityRead(batch: scope, item: item))
                LaneServer.handler = { _, _, _ in (200, job(8, "Read on this Mac", lane: "work", kind: "identities")) }
                try await store.readOnMac(fresh, batch: scope, item: item)
                #expect(store.jobs.work?.isRunning == true)
                #expect(LaneServer.routes == ["POST \(macReadRoute)"])
                #expect(LaneServer.destinations(for: macReadRoute) == ["K"])
                let body = try #require(LaneServer.requests(to: macReadRoute).first)
                #expect(body.count == 2 && body["batch"] as? String == "box")
                let targets = try #require(body["targets"] as? [[String: String]])
                #expect(targets == (single ? ["B"] : ["B", "A"]).map { ["card_id": $0, "version": $0 + "-v1"] })
            }
        }
    }

    @MainActor @Test("The Mac button caps each explicit selection at 500 eligible saved cards")
    func macIdentityLimit() async throws {
        try await withStore { store in
            let ids = (1...502).map(String.init)
            store.state = try JSONDecoder().decode(AppState.self, from: Data(macLibrary(ids).utf8))
            store.state.cards[501].cardCode = "identified"
            let plan = try #require(store.macIdentityRead())
            #expect(plan.targets.map(\.cardID) == Array(ids[1...500]))
            #expect(plan.more && plan.batch == "" && plan.label.contains("first 500"))
        }
    }

    @MainActor @Test("An uncertain Mac read refreshes cards without retrying, redirecting or using the model")
    func macIdentityUncertain() async throws {
        let valid = job(5, "Mac", lane: "work", kind: "identities")
        for reply in [
            (URLError.timedOut.rawValue, ""), (307, "{}"), (404, "{}"), (409, #"{"error":"Reload"}"#),
            (200, valid.replacingOccurrences(of: "{", with: #"{"ok":false,"#)),
            (200, valid.replacingOccurrences(of: #""number": 5"#, with: #""number": "5""#)),
            (200, valid.replacingOccurrences(of: "{", with: #"{"request_id":"mac:abc","#)),
            (200, valid.replacingOccurrences(of: "{", with: #"{"request_id":"feeder-1","#)),
            (200, valid.replacingOccurrences(of: #""log""#, with: #""missing""#)),
            (200, job(5, "Other", lane: "work", kind: "tool")), (200, job(4, "Old", lane: "work", kind: "identities"))
        ] {
            try await withStore { store in
                let previous = job(4, "Old", lane: "work", kind: "identities", state: "done")
                store.state = try JSONDecoder().decode(AppState.self, from: Data(macLibrary(work: previous).utf8))
                store.takeLanes(of: store.state)
                store.connectionStatus = .online
                let plan = try #require(store.macIdentityRead())
                let updated = macLibrary(["A"])
                LaneServer.handler = { _, path, _ in path == "/api/state" ? (200, updated) : reply }
                await #expect(throws: APIError.self) { try await store.readOnMac(plan) }
                #expect(LaneServer.routes == ["POST \(macReadRoute)", "GET /api/state"])
                #expect(store.state.identityQueue?.items.map(\.id) == ["A"])
                #expect(!store.startingMacRead)
            }
        }
    }

    @MainActor @Test("A Mac read cannot double submit, rewind an overtaking poll or follow a new library")
    func macIdentityConcurrent() async throws {
        for switched in [false, true] {
            try await withStore { store in
                store.state = try JSONDecoder().decode(AppState.self, from: Data(macLibrary().utf8))
                store.connectionStatus = .online
                let plan = try #require(store.macIdentityRead())
                var pending = LaneServer.delayNext(macReadRoute).makeAsyncIterator()
                let read = Task { try await store.readOnMac(plan) }
                let release = try #require(await pending.next())
                #expect(store.isWorkLaneBusy)
                await #expect(throws: APIError.self) { try await store.readOnMac(plan) }
                let done = job(9, "Mac", lane: "work", kind: "identities", state: "done")
                let saved = macLibrary([], work: done)
                LaneServer.handler = { _, _, _ in (200, saved) }
                if switched {
                    store.state = .empty
                } else {
                    store.jobs.work = try JSONDecoder().decode(JobStatus.self, from: Data(done.utf8))
                }
                release(200, job(9, "Mac", lane: "work", kind: "identities"))
                if switched {
                    await #expect(throws: CancellationError.self) { try await read.value }
                    #expect(store.jobs.work == nil && store.state.library.isEmpty)
                    #expect(LaneServer.routes == ["POST \(macReadRoute)"])
                } else {
                    try await read.value
                    #expect(store.jobs.work?.isDone == true && store.state.identityQueue?.items.isEmpty == true)
                    #expect(LaneServer.routes == ["POST \(macReadRoute)", "GET /api/state"])
                }
                #expect(!store.startingMacRead)
            }
        }
    }

    @MainActor @Test("A library response from before the Mac read cannot hide Stop or restore old cards")
    func macIdentityPendingState() async throws {
        try await withStore { store in
            let old = macLibrary()
            store.state = try JSONDecoder().decode(AppState.self, from: Data(old.utf8))
            store.connectionStatus = .online
            var pending = LaneServer.delayNext("/api/state").makeAsyncIterator()
            let stale = Task { await store.refresh() }
            let finish = try #require(await pending.next())
            let plan = try #require(store.macIdentityRead())
            let running = job(5, "Mac", lane: "work", kind: "identities")
            let fresh = macLibrary(["A"], work: running)
            LaneServer.handler = { _, path, _ in (200, path == "/api/state" ? fresh : running) }
            try await store.readOnMac(plan)
            finish(200, old)
            await stale.value
            #expect(store.jobs.work?.cancellable == true && store.isWorkLaneBusy)
            #expect(store.state.identityQueue?.items.map(\.id) == ["A"])
            #expect(LaneServer.routes == ["GET /api/state", "POST \(macReadRoute)", "GET /api/state"])
        }
    }

    private func readJob(_ marker: String, state: String = "running") -> String {
        let id = "mac:" + String(repeating: marker, count: 32)
        return job(1, "Mac", lane: "work", kind: "identities", state: state)
            .replacingOccurrences(of: "{", with: #"{"request_id":"\#(id)","#)
    }

    @MainActor @Test("A different read at the same number has its own Stop, activity and saved results")
    func macIdentityAfterRestart() async throws {
        try await withStore { store in
            let first = readJob("a"), second = readJob("b")
            let initial = macLibrary(work: first)
            store.state = try JSONDecoder().decode(AppState.self, from: Data(initial.utf8))
            store.takeLanes(of: store.state)
            store.connectionStatus = .online
            let old = try #require(store.jobs.work)
            let stale = try #require(store.labelAndScoreRow())
            let replacement = try JSONDecoder().decode(JobStatus.self, from: Data(second.utf8))
            #expect(!old.sameRun(as: replacement))
            store.jobs.work = replacement
            let current = try #require(store.labelAndScoreRow())
            #expect(current.signature != stale.signature)
            await store.cancelJob(in: .work, signature: stale.signature)
            await store.cancelJob(in: .work, matching: old)
            try await store.stopIdentityRead(old, source: store.collectionSource)
            #expect(LaneServer.routes.isEmpty)
            LaneServer.handler = { _, _, _ in (200, first) }
            do {
                try await store.stopIdentityRead(replacement, source: store.collectionSource)
                Issue.record("Accepted another read's Stop receipt")
            } catch APIError.networkError {}
            LaneServer.handler = { _, _, _ in (200, second) }
            await store.cancelJob(in: .work, signature: current.signature)
            let sent = LaneServer.requests(to: "/api/cancel")
            #expect(sent.count == 2 && sent.allSatisfy { ($0["request_id"] as? String) == replacement.requestID })
            let done = readJob("b", state: "done")
            let prior = macLibrary(work: readJob("a", state: "done"))
            store.state = try JSONDecoder().decode(AppState.self, from: Data(prior.utf8))
            store.takeLanes(of: store.state)
            let oldNotice = try #require(store.labelAndScoreRow())
            store.dismiss(oldNotice)
            store.jobs.work = try JSONDecoder().decode(JobStatus.self, from: Data(done.utf8))
            #expect(store.labelAndScoreRow()?.signature != oldNotice.signature)
            #expect(store.labelAndScoreRow() != nil)
            #expect(store.macIdentityRead() == nil)
            store.state = try JSONDecoder().decode(AppState.self, from: Data(macLibrary(["A"], work: done).utf8))
            #expect(store.macIdentityRead()?.targets.map(\.cardID) == ["A"])
        }
    }

    @MainActor @Test("A restarted read may reuse a number but its receipt cannot overtake another request")
    func macIdentityOvertakenRestart() async throws {
        for overtake in [false, true] {
            try await withStore { store in
                let initial = macLibrary(work: readJob("a", state: "done"))
                store.state = try JSONDecoder().decode(AppState.self, from: Data(initial.utf8))
                store.takeLanes(of: store.state)
                store.connectionStatus = .online
                let plan = try #require(store.macIdentityRead())
                var pending = LaneServer.delayNext(macReadRoute).makeAsyncIterator()
                let read = Task { try await store.readOnMac(plan) }
                let release = try #require(await pending.next())
                let later = readJob("c")
                let current = macLibrary(work: later)
                LaneServer.handler = { _, _, _ in (200, current) }
                if overtake { store.jobs.work = try JSONDecoder().decode(JobStatus.self, from: Data(later.utf8)) }
                release(200, readJob("b"))
                if overtake {
                    await #expect(throws: APIError.self) { try await read.value }
                } else {
                    try await read.value
                }
                #expect(store.jobs.work?.requestID == "mac:" + String(repeating: overtake ? "c" : "b", count: 32))
                #expect(LaneServer.requests(to: macReadRoute).count == 1)
            }
        }
    }

    @MainActor @Test("A final identity poll retires the old queue and a delayed Stop cannot undo that poll")
    func macIdentityLateStop() async throws {
        try await withStore { store in
            let running = job(6, "Mac", lane: "work", kind: "identities")
            let done = job(6, "Mac", lane: "work", kind: "identities", state: "done")
            store.state = try JSONDecoder().decode(AppState.self, from: Data(macLibrary(work: running).utf8))
            store.takeLanes(of: store.state)
            store.connectionStatus = .online
            let shown = try #require(store.jobs.work)
            try await store.stopIdentityRead(shown, source: "different")
            var old = shown
            old.number -= 1
            try await store.stopIdentityRead(old, source: store.collectionSource)
            #expect(LaneServer.routes.isEmpty)
            var pending = LaneServer.delayNext("/api/cancel").makeAsyncIterator()
            let stop = Task { await store.cancelJob(in: .work) }
            let confirm = try #require(await pending.next())
            store.jobs.work = try JSONDecoder().decode(JobStatus.self, from: Data(done.utf8))
            #expect(store.macIdentityRead() == nil)
            confirm(200, running)
            await stop.value
            #expect(store.jobs.work?.isDone == true)
            let body = try #require(LaneServer.requests(to: "/api/cancel").first)
            #expect(body["lane"] as? String == "work" && body["number"] as? Int == 6)
            #expect(LaneServer.destinations(for: "/api/cancel") == ["K"])
            store.state = try JSONDecoder().decode(AppState.self, from: Data(macLibrary(["A"], work: done).utf8))
            #expect(store.macIdentityRead()?.targets.map(\.cardID) == ["A"])
        }
    }

    @MainActor
    private func prepareFeeder(_ store: AppStore, ping: String = guardedPing, devices: String = scannerList) async throws {
        let reviewed = #"{"scan":null,"work":null,"revision":"review-v1","feeder_revision":"guard-A"}"#
        store.state = try JSONDecoder().decode(AppState.self, from: Data(state(jobs: reviewed, queue: nil).utf8))
        store.state.cards[0].closerLook = "Check the top corners"
        store.connectionStatus = .online
        store.scanBatch = "box03"
        let jobs = Counter()
        LaneServer.handler = { method, path, _ in
            switch (method, path) {
            case ("GET", "/api/scanners/v1"): return (200, devices)
            case ("GET", "/api/ping"): return (200, ping)
            case ("GET", "/api/jobs"): return (200, reviewed)
            case ("GET", "/api/failed_scans"): return (200, "[]")
            case ("POST", "/api/scan/v1"), ("POST", "/api/scan/ff680w/v1"), ("POST", "/api/import"), ("POST", "/api/import/v1"),
                 ("POST", "/api/failed_scans/retry/v1"), ("POST", "/api/upload"):
                jobs.add()
                return (200, job(41 + jobs.value, "Test", lane: "scan", kind: "scan", state: "done"))
            case ("POST", "/api/rescans/session"): return (200, "{}")
            default: return (404, "{}")
            }
        }
        await store.loadScanners(notify: false)
    }

    @Test("Photos need an answer before saving. A protected offline capture keeps its original choice")
    @MainActor func photoDraftDeclaration() async throws {
        try await withStore { store in
            defer { store.stopUploads() }
            store.connectionStatus = .offline("Test")
            store.scanBatch = "box03"
            let draft = store.captureDraft()
            var photos = PhotoSelection()
            photos.append([Data([1]), Data([2])], frontsOnly: false)
            #expect(photos.approved(for: draft) == nil)
            photos.handling = .loose
            #expect(photos.approved(for: draft)?.protectedCards == false)
            photos.handling = .protectedOrUnsure
            #expect(photos.approved(for: store.captureDraft(secondLook: true)) == nil)
            let copy = Card(cardId: "A", batch: "box03", scannedAt: "first")
            let target = RescanTarget(copy, library: "/cards", step: "A1")
            let rescan = store.captureDraft(sessionTarget: target)
            #expect(photos.approved(for: rescan) == nil)
            let approved = try #require(photos.approved(for: draft))
            #expect(approved.protectedCards && !draft.protectedCards)
            #expect(try await store.keepCapture(approved, cards: photos.cards, singleSided: false))
            photos.handling = .loose
            #expect(photos.approved(for: rescan)?.target == target)
            photos.append([Data([3]), Data([4])], frontsOnly: false)
            photos.handling = .loose
            #expect(photos.approved(for: rescan) == nil)
            let waiting = try #require(await store.uploadQueue.captures().first)
            #expect(waiting.protectedCards == true && waiting.cards.count == 1 && waiting.destination == nil)
            #expect(!waiting.secondLook && waiting.rescanTarget == nil && LaneServer.tokensSeen.isEmpty)
        }
    }

    @Test("Each folder and typed path gets a fresh choice, including after a protected import")
    @MainActor func photoDraftFolderDeclaration() async throws {
        try await withStore { store in
            store.scanBatch = "box03"
            store.protectedFolder = true
            var first = FolderSelection(path: "/first", draft: store.folderDraft)
            #expect(first.approved(protectedFolder: true) == nil)
            first.handling = .protectedOrUnsure
            let checked = try #require(first.approved(protectedFolder: true))
            #expect(checked.protectedCards)
            store.protectedFolder = false
            #expect(first.approved(protectedFolder: store.protectedFolder) == nil)
            for path in ["/first", "/second"] {
                var next = FolderSelection(path: path, draft: first.draft)
                #expect(next.id != first.id && next.approved(protectedFolder: false) == nil)
                next.handling = .loose
                #expect(next.approved(protectedFolder: false)?.protectedCards == false)
                #expect(next.approved(protectedFolder: true) == nil)
            }
            var empty = FolderSelection(path: " ", draft: store.folderDraft)
            empty.handling = .loose
            #expect(empty.approved(protectedFolder: false) == nil)
            first.draft.secondLook = true
            #expect(first.approved(protectedFolder: true) == nil)
            #expect(LaneServer.tokensSeen.isEmpty)
        }
    }

    @Test("A pending front never joins another window’s rescan, even with protection checked")
    @MainActor func photoDraftProtection() async throws {
        try await withStore { store in
            defer { store.stopUploads() }
            store.state = try JSONDecoder().decode(AppState.self, from: Data(state(jobs: nil, queue: nil).utf8))
            store.scanBatch = "box03"
            let other = try #require(store.state.cards.last)
            let pair = CapturedCard(front: Data([1, 2]), back: Data([3, 4]))
            let plain = store.captureDraft()
            var protected = plain
            protected.protectedCards = true
            store.prepareRescan(for: other)
            var conflicting = store.captureDraft()
            conflicting.protectedCards = true
            for draft in [plain, protected, conflicting] {
                #expect(store.captureConflict(draft) != nil)
                do {
                    try await store.keepCapture(draft, cards: [pair], singleSided: false) { _, _, _ in
                        Issue.record("A conflicting selection reached photo review")
                        return nil
                    }
                    Issue.record("A pending photo was allowed to change its destination")
                } catch APIError.httpError(412, let reason) {
                    #expect(reason == store.captureConflict(draft))
                }
            }
            #expect(store.preparedTarget == conflicting.target)
            #expect(await store.uploadQueue.captures().isEmpty)
            #expect(protected.protectedCards && protected.target == nil && protected.batch == "box03")
            store.scanSecondLook = false
            #expect(store.captureConflict(protected) == nil)
            for draft in [plain, protected] {
                do {
                    try await store.keepCapture(draft, cards: [pair], singleSided: false) { photos, second, target in
                        #expect(!second && target == nil)
                        store.prepareRescan(for: other)
                        return photos
                    }
                    Issue.record("A rescan prepared during photo review was accepted")
                } catch APIError.httpError(412, _) {}
                #expect(store.preparedTarget == conflicting.target && store.waitingCaptures.isEmpty)
                store.scanSecondLook = false
            }
            let kept = try await store.keepCapture(protected, cards: [pair], singleSided: false) { photos, second, target in
                #expect(!second && target == nil)
                return photos
            }
            store.stopUploads()
            let saved = try #require(await store.uploadQueue.captures().first)
            #expect(kept && saved.protectedCards == true && !saved.secondLook && saved.rescanTarget == nil)
            #expect(saved.destination == protected.destination && saved.batch == "box03" && store.scanBatch == "box04")
            let files = try #require(saved.cards.first)
            #expect(await store.waitingPhoto(of: saved, file: files.front) == pair.front)
            let back = try #require(files.back)
            #expect(await store.waitingPhoto(of: saved, file: back) == pair.back)
            #expect(LaneServer.tokensSeen.isEmpty)
        }
    }

    @Test("Review cannot reassign a prepared pair, reuse a replaced ID or consume another copy")
    @MainActor func photoDraftCopy() async throws {
        try await withStore { store in
            defer { store.stopUploads() }
            let first = Card(cardId: "A", batch: "Box", scannedAt: "first", cardCode: "same-print")
            let second = Card(cardId: "B", batch: "Box", scannedAt: "second", cardCode: "same-print")
            let pair = CapturedCard(front: Data([1]), back: Data([2]))
            store.state.library = "/cards"
            store.state.cards = [first, second]
            store.prepareRescan(for: first)
            var draft = store.captureDraft()
            let target = try #require(draft.target)
            do {
                try await store.keepCapture(draft, cards: [pair], singleSided: false) { photos, look, selected in
                    #expect(look && selected == target)
                    store.prepareRescan(for: second)
                    return photos
                }
                Issue.record("The newly prepared copy received the old photos")
            } catch APIError.httpError(412, _) {}
            #expect(store.preparedTarget?.cardID == second.cardId && store.captureConflict(draft) != nil)
            #expect(store.updatedCaptureDraft(for: draft) == nil && draft.target == target)
            store.scanSecondLook = false
            #expect(store.captureConflict(draft) != nil)
            store.prepareRescan(for: first)
            #expect(store.captureConflict(draft) != nil)
            let offered = try #require(store.updatedCaptureDraft(for: draft))
            store.prepareRescan(for: first)
            #expect(store.captureConflict(offered) != nil)
            draft = try #require(store.updatedCaptureDraft(for: draft))
            #expect(store.captureConflict(draft) == nil)
            for field in [\Card.scannedAt, \.cardCode, \.batch, \.protection, \.duplicate] {
                store.state.cards[0] = first
                store.state.cards[0][keyPath: field] = field == \Card.duplicate ? "rescan" : "manual"
                #expect(store.captureConflict(draft) != nil)
            }
            store.state.cards = [second]
            #expect(store.captureConflict(draft) != nil)
            store.state.cards = [first, second]
            let cancelled = try await store.keepCapture(draft, cards: [pair], singleSided: false) { _, _, _ in nil }
            #expect(!cancelled && store.preparedTarget == target && store.waitingCaptures.isEmpty)
            let kept = try await store.keepCapture(draft, cards: [pair], singleSided: false) { photos, _, _ in
                var reviewed = photos
                reviewed[0].back = Data([3])
                return reviewed
            }
            store.stopUploads()
            #expect(kept && store.preparedTarget == nil && store.waitingCaptures.count == 1)
            let saved = try #require(store.waitingCaptures.first)
            #expect(saved.rescanTarget == target && saved.secondLook && saved.protectedCards == nil)
            let back = try #require(saved.cards.first?.back)
            #expect(await store.waitingPhoto(of: saved, file: back) == Data([3]))
            #expect(LaneServer.tokensSeen.isEmpty)
        }
    }

    @Test("A library change needs an explicit choice and preserves the box and checked protection")
    @MainActor func photoDraftDestination() async throws {
        try await withStore { store in
            defer { store.stopUploads() }
            store.state.library = "/cards"
            store.scanBatch = "A"
            var draft = store.captureDraft()
            draft.batch = "custom"
            draft.protectedCards = true
            let photo = CapturedCard(front: Data([1]))
            do {
                try await store.keepCapture(draft, cards: [photo], singleSided: true) { photos, _, _ in
                    store.serverURLString = "http://other.test"
                    store.state.library = "/cards"
                    return photos
                }
                Issue.record("The reviewed photo followed a different endpoint")
            } catch APIError.httpError(412, _) {}
            #expect(await store.uploadQueue.captures().isEmpty)
            #expect(store.captureConflict(draft) != nil && store.captureDestination != draft.destination)
            draft = try #require(store.updatedCaptureDraft(for: draft))
            #expect(draft.batch == "custom" && draft.protectedCards && draft.target == nil)
            #expect(store.captureConflict(draft) == nil)
            try await store.keepCapture(draft, cards: [photo], singleSided: true)
            store.stopUploads()
            let saved = try #require(store.waitingCaptures.first)
            #expect(saved.destination?.origin == "http://other.test" && saved.protectedCards == true)
            #expect(LaneServer.tokensSeen.isEmpty)
        }
    }

    @Test("A guided pair stays on its ready step independently of another prepared rescan")
    @MainActor func photoDraftGuided() async throws {
        try await withStore { store in
            defer { store.stopUploads() }
            func session(_ step: String, _ card: String, _ phase: String) throws -> RescanSession {
                let json = """
                {"step":"\(step)","version":"v1","total":2,"done":0,"accepted":0,"aside":0,"skipped":0,"retries":0,
                 "outcomes":[],"current":{"card_id":"\(card)","phase":"\(phase)","reason":"","message":"",
                 "old_front":"","old_back":"","locations":[]}}
                """
                return try JSONDecoder().decode(RescanSession.self, from: Data(json.utf8))
            }
            let a = Card(cardId: "A", batch: "Box", scannedAt: "first")
            let b = Card(cardId: "B", batch: "Box", scannedAt: "second")
            store.state.library = "/cards"
            store.state.cards = [a, b]
            store.state.rescanSession = try session("one", "A", "ready")
            let target = RescanTarget(a, library: store.state.library, step: "one")
            let draft = store.captureDraft(sessionTarget: target)
            store.prepareRescan(for: b)
            #expect(store.captureConflict(draft) == nil)
            for (step, id, phase) in [("two", "A", "ready"), ("one", "B", "ready"), ("one", "A", "compare")] {
                store.state.rescanSession = try session(step, id, phase)
                #expect(store.captureConflict(draft) != nil)
            }
            let pair = CapturedCard(front: Data([1]), back: Data([2]))
            store.state.rescanSession = try session("one", "A", "ready")
            do {
                try await store.keepCapture(draft, cards: [pair], singleSided: false) { photos, look, selected in
                    #expect(look && selected == target)
                    store.state.rescanSession = nil
                    return photos
                }
                Issue.record("A guided rescan followed an expired step")
            } catch APIError.httpError(412, _) {}
            #expect(await store.uploadQueue.captures().isEmpty)
            store.state.rescanSession = try session("one", "A", "ready")
            try await store.keepCapture(draft, cards: [pair], singleSided: false)
            store.stopUploads()
            #expect(store.waitingCaptures.first?.rescanTarget == target)
            #expect(store.preparedTarget?.cardID == "B" && store.scanSecondLook)
            #expect(LaneServer.tokensSeen.isEmpty)
        }
    }

    @Test("Recovered cards and repairs only describe verified positions in the original stack")
    func recoveredStackLabels() throws {
        func scan(_ place: Int, _ total: Int) throws -> RepairScan {
            let row = """
            {"card_id":"B","version":"v","manual":false,"front_name":"","back_name":"","number":"",
             "warning":"","place":\(place),"total":\(total),"front_rotation":0,"back_rotation":0}
            """
            return try JSONDecoder().decode(RepairScan.self, from: Data(row.utf8))
        }
        let second = Card(cardId: "B", loadPlace: 2, loadSize: 10)
        let repair = try scan(2, 10)
        #expect(second.stackPosition?.title == "Card 2 of 10")
        #expect(repair.stackPosition == second.stackPosition)
        #expect(second.stackHint == "9 from end")
        #expect(Card(cardId: "A", loadPlace: 1, loadSize: 1).stackHint == nil)
        #expect(Card(cardId: "B", loadPlace: 2).stackPosition == nil)
        #expect(Card(cardId: "B", loadSize: 2).stackPosition == nil)
        for (place, total) in [(0, 0), (0, 10), (2, 0), (2, 1), (-1, 1)] {
            let unknown = try scan(place, total)
            #expect(unknown.stackPosition == nil)
            let card = Card(cardId: "B", loadPlace: place, loadSize: total)
            #expect(card.stackPosition == nil)
            #expect(card.stackHint == "Stack position unverified")
        }
    }

    @Test("A recovered load keeps receipt order when a position or its timestamp is uncertain")
    @MainActor func recoveredStackOrder() async throws {
        try await withStore { store in
            let fixture = """
            {"library":"/cards","home":{"source":{"key":"A","label":"Mac","host":"mock","name":"cards"},
             "tasks":[],"boxes":[],"batch":"Review","recent":[],"loads":[
             {"id":"pilot","batch":"Review","scanned_at":"2026-12-21","card_ids":["A","B"],"value":"",
              "captured":2,"added":2,"removed":0,"linked":0,"matches":0,"identified":0,
              "measured":0,"graded":0,"priced":0,"aside":2,"waiting":{}}]},
             "cards":[
             {"card_id":"B","batch":"Review","scanned_at":"2026-12-22","load_id":"pilot","set_aside":"Inspect",
              "load_place":"","load_size":""},
             {"card_id":"A","batch":"Review","scanned_at":"2026-12-21","load_id":"pilot","set_aside":"Inspect",
              "load_place":1,"load_size":10}]}
            """
            store.state = try JSONDecoder().decode(AppState.self, from: Data(fixture.utf8))
            #expect(store.lastLoadCards.map(\.id) == ["A", "B"])
            #expect(store.setAsideCards.map(\.id) == ["A", "B"])
            #expect(CardLogic.placeText(store.state.cards[0]).isEmpty)
            #expect(CardLogic.placeText(store.state.cards[1]) == "card 1 of 10")
            #expect(store.state.cards[0].stackPosition == nil)
            #expect(store.state.cards[0].stackHint == "Stack position unverified")
            #expect(store.stackDate(store.state.cards[0]) == "2026-12-21")
            #expect(store.stackDate(store.state.cards[1]) == "2026-12-21")

            // A missing archive may leave every member unverified.
            store.state.cards[1].loadPlace = nil
            store.state.cards[1].loadSize = nil
            #expect(store.setAsideCards.map(\.id) == ["A", "B"])
            #expect(store.setAsideCards.allSatisfy { $0.stackPosition == nil })
            store.state.cards[1].loadPlace = 1
            store.state.cards[1].loadSize = 10

            // Keep catalogue order when the receipt is absent.
            store.state.home = nil
            store.state.cards.reverse()
            #expect(store.stackDate(store.state.cards[1]).isEmpty)
            #expect(store.lastLoadCards.map(\.id) == ["A", "B"])
            #expect(store.setAsideCards.map(\.id) == ["A", "B"])
            store.state.cards[1].scannedAt = store.state.cards[0].scannedAt
            store.state.cards[1].loadPlace = 2
            store.state.cards[1].loadSize = 10
            store.state.cards.reverse()
            #expect(store.setAsideCards.map(\.id) == ["A", "B"])
            #expect(store.lastLoadCards.map(\.id) == ["A", "B"])
            #expect(LaneServer.routes.isEmpty)
        }
    }

    @Test("Startup, reconnection and queue-driven library refresh never discover hardware")
    @MainActor func feederDiscoveryIsExplicit() async throws {
        try await withStore { store in
            let empty = #"{"scan":null,"work":null,"revision":"first-device"}"#
            LaneServer.handler = { _, path, _ in
                switch path {
                case "/api/state": return (200, state(jobs: empty, queue: queue("queued", read: 1, cards: 1)))
                case "/api/jobs": return (200, #"{"scan":null,"work":null,"revision":"other-device"}"#)
                case "/api/ping": return (200, guardedPing)
                case "/api/scanners/v1": return (200, scannerList)
                default: return (404, "{}")
                }
            }
            await store.bootstrap()
            await store.bootstrap()
            #expect(await store.connect(to: "http://second.test"))
            await store.refresh()
            let refreshes = LaneServer.requests(to: "/api/state").count
            await store.refreshJobs()
            #expect(LaneServer.requests(to: "/api/state").count == refreshes + 1)
            #expect(store.canFindScanners && !store.canScan && !store.scannersLoaded && store.canImportFolder)
            #expect(store.reviewFeeder() == nil && LaneServer.requests(to: "/api/ping").isEmpty)
            #expect(LaneServer.requests(to: "/api/scanners/v1").isEmpty)

            store.scanBatch = "box03"
            store.selectedDevice = "other:flatbed"
            await store.loadScanners(notify: true)
            let pass = try #require(store.reviewFeeder())
            #expect(pass.message.contains("other:flatbed") && pass.message.contains("second.test"))
            await store.refreshJobs()
            #expect(store.selectedDevice == "other:flatbed" && store.canScan)
            #expect(LaneServer.requests(to: "/api/scanners/v1").count == 1)
            #expect(LaneServer.requests(to: "/api/ping").count == 1)
            // Another explicit search invalidates the open dialog even if it finds the same device.
            await store.loadScanners(notify: true)
            await store.startScan(confirmed: pass)
            #expect(LaneServer.requests(to: "/api/scan/v1").isEmpty)
            let original = try #require(store.state.cards.first)
            store.prepareRescan(for: original)
            store.selectedDevice = "no-longer-attached"
            await store.loadScanners(notify: false)
            #expect(!store.canScan && store.selectedDevice == "no-longer-attached")
            #expect(store.preparedRescanID == original.cardId && store.scanBatch == original.batch)
            store.selectedDevice = ""
            #expect(store.standardScanner?.device == "epsonds:net:pretend" && store.canScan)
            store.scanners.append(ScannerInfo(device: "other:second", label: "Second", preferred: true))
            #expect(!store.canScan)
            store.selectedDevice = "other:second"
            #expect(store.canScan)
        }
    }

    @Test("Only a supported FF-680W defaults to overscan and it still needs a device and confirmation")
    @MainActor func feederDefaultProfile() async throws {
        let epson = scannerList.replacingOccurrences(of: "Epson", with: "EPSON FF-680W (Wi-Fi)")
        try await withStore { store in
            try await prepareFeeder(store)
            #expect(store.feederProfile == .standard)
            let noDriver = guardedPing.replacingOccurrences(of: #""ff680w_pilot":true"#, with: #""ff680w_pilot":false"#)
            try await prepareFeeder(store, ping: noDriver, devices: epson)
            #expect(store.feederProfile == .standard)
            let mixed = epson.replacingOccurrences(of: #""USB","preferred":false"#, with: #""DS-530","preferred":true"#)
            try await prepareFeeder(store, devices: mixed)
            #expect(store.feederProfile == .standard)
            try await prepareFeeder(store, devices: mixed.replacingOccurrences(of: "DS-530", with: "FF680W"))
            #expect(store.feederProfile == .ff680w && store.pilotDevice.isEmpty && store.reviewFeeder() == nil)
            store.pilotDevice = "epsonds:net:pretend"
            let review = try #require(store.reviewFeeder())
            #expect(review.message.contains("600 dpi") && review.message.contains("Overscan + paper end"))
            #expect(LaneServer.requests(to: "/api/scan/ff680w/v1").isEmpty)
            try await prepareFeeder(store, ping: noDriver, devices: epson)
            #expect(store.feederProfile == .ff680w && !store.canScan)
            store.feederProfile = .standard
            try await prepareFeeder(store, devices: epson)
            #expect(store.feederProfile == .standard)
        }
    }

    @Test("Discovery checks server safeguards and the current library before contacting any scanner")
    @MainActor func feederDiscoveryGuard() async throws {
        try await withStore { store in
            store.state = try JSONDecoder().decode(AppState.self, from: Data(state(jobs: nil, queue: nil).utf8))
            store.connectionStatus = .online
            store.scanBatch = "box03"
            for ping in [guardedPing.replacingOccurrences(of: #""feeder_routes_v1":true,"#, with: ""),
                         #"{"library":"/data/my_cards","ff680w_pilot":true}"#,
                         #"{"library":"/data/my_cards","feeder_confirmation":"true"}"#,
                         #"{"library":"/data/my_cards","feeder_routes_v1":true,"feeder_confirmation":true,"ok":false}"#,
                         #"{"library":"/data/my_cards","feeder_routes_v1":true,"feeder_confirmation":true,"app":"another"}"#,
                         #"{"library":"/data/my_cards","feeder_routes_v1":true,"feeder_confirmation":true,"scanner":false}"#,
                         #"{"library":"/other","feeder_routes_v1":true,"feeder_confirmation":true}"#, "not JSON"] {
                LaneServer.handler = { _, path, _ in path == "/api/ping" ? (200, ping) : (200, scannerList) }
                await store.loadScanners(notify: true)
                #expect(!store.canScan && store.scanners.isEmpty && !store.scannerNotice.isEmpty)
                #expect(store.canImportFolder && !store.needsFeederCheck)
            }
            #expect(LaneServer.requests(to: "/api/scanners/v1").isEmpty)
            var pending = LaneServer.delayNext("/api/ping").makeAsyncIterator()
            let search = Task { await store.loadScanners(notify: true) }
            let answer = try #require(await pending.next())
            #expect(store.isLoadingScanners && !store.canFindScanners)
            #expect(!store.canScan && store.canImportFolder)
            await store.loadScanners(notify: true)
            store.state.library = "/another"
            answer(200, guardedPing)
            await search.value
            #expect(!store.scannersLoaded && store.scanners.isEmpty && !store.isLoadingScanners)
            #expect(LaneServer.requests(to: "/api/scanners/v1").isEmpty)
            store.jobs.scan = JobStatus(number: 1, name: "Scan", state: "running", message: "", log: [], cancellable: false)
            let count = LaneServer.requests(to: "/api/ping").count
            await store.loadScanners(notify: true)
            #expect(LaneServer.requests(to: "/api/ping").count == count)
        }
    }

    @Test("A contradictory status cannot settle a physical pass between polls")
    func contradictoryJobs() throws {
        let result = scanResult("confirmed")
        let idle = #"{"scan":\#(result),"work":null}"#
        let failed = #"{"ok":false,"scan":\#(result),"work":null}"#
        let decoder = JSONDecoder()
        #expect(try decoder.decode(JobsSnapshot.self, from: Data(idle.utf8)).jobs.scan?.isDone == true)
        #expect(throws: Error.self) { try decoder.decode(JobsSnapshot.self, from: Data(failed.utf8)) }
        #expect(throws: Error.self) {
            try decoder.decode(AppState.self, from: Data(state(jobs: failed, queue: nil).utf8))
        }
        for key in [#""ok":false"#, #""error":"failed""#, #""upload_id":"different""#] {
            let bad = result.replacingOccurrences(of: "{", with: "{\(key),")
            #expect(throws: Error.self) { try decoder.decode(JobStatus.self, from: Data(bad.utf8)) }
        }
    }

    private var receiptPing: String {
        guardedPing.replacingOccurrences(of: "{", with: #"{"feeder_receipts":true,"library_key":"key-A","#)
    }

    private func scanResult(_ id: String?, state: String = "done", number: Int = 1) -> String {
        let result = job(number, "Scan into box03", lane: "scan", kind: "scan", state: state, step: "scan")
        guard let id else { return result }
        return result.replacingOccurrences(of: "{", with: #"{"request_id":"\#(id)","#)
    }

    @MainActor
    private func startTrackedRescan(_ store: AppStore, legacy: Bool = false) async throws -> String {
        try await prepareFeeder(store)
        let handler = try #require(LaneServer.handler)
        let server = legacy ? guardedPing : receiptPing
        LaneServer.handler = { method, path, body in
            switch path {
            case "/api/ping": return (200, server)
            case "/api/scan/v1": return (200, scanResult(legacy ? nil : body["request_id"] as? String, state: "running"))
            case "/api/state": return (200, state(jobs: #"{"scan":null,"work":null,"revision":"review-v1"}"#, queue: nil))
            default: return handler(method, path, body)
            }
        }
        await store.loadScanners(notify: false)
        store.prepareRescan(for: try #require(store.state.cards.first))
        let pass = try #require(store.reviewFeeder())
        await store.startScan(confirmed: pass)
        store.pollTask?.cancel()
        #expect(store.isScanLaneBusy && !store.needsFeederCheck && store.preparedTarget != nil)
        #expect(LaneServer.requests(to: "/api/scan/v1").first?["feeder_revision"] as? String == "guard-A")
        return try #require(LaneServer.requests(to: "/api/scan/v1").first?["request_id"] as? String)
    }

    @Test("An accepted running pass remains unresolved after relaunch or switching servers")
    @MainActor func feederRunningRecovery() async throws {
        for relaunch in [true, false] {
            try await withStore { store in
                _ = try await startTrackedRescan(store)
                let endpoint = store.serverURLString
                let returned: AppStore
                if relaunch {
                    returned = AppStore(defaultServerURL: endpoint, cache: store.cache, guideStore: store.guideStore,
                                        uploadQueue: store.uploadQueue, userDefaults: store.defaults, session: LaneServer.session())
                    await returned.bootstrap()
                } else {
                    _ = await store.connect(to: "http://other.invalid:8765")
                    #expect(!store.needsFeederCheck && store.canFindScanners)
                    _ = await store.connect(to: endpoint)
                    returned = store
                }
                defer { returned.pollTask?.cancel() }
                #expect(returned.needsFeederCheck && !returned.canFindScanners && !returned.canScan)
                await returned.checkFeederStatus()
                #expect(returned.feederCheckComplete && returned.needsFeederCheck)
                returned.acknowledgeFeederCheck()
                #expect(returned.canFindScanners && !returned.needsFeederCheck)
                #expect(LaneServer.requests(to: "/api/scan/v1").count == 1)
            }
        }
    }

    @Test("A reused job number cannot acknowledge a different pass or consume its prepared copy")
    @MainActor func feederCompletionIdentity() async throws {
        let earlier = scanResult(nil)
        let reborn = earlier.replacingOccurrences(of: "10:00:00", with: "10:01:00")
        let imported = job(1, "Import into box04", lane: "scan", kind: "import", state: "done")
        for legacy in [false, true] {
            var results: [String?] = [nil, "null", imported, reborn, scanResult("another-confirmation")]
            if !legacy { results.append(earlier) }
            for replacement in results {
                try await withStore { store in
                    let id = try await startTrackedRescan(store, legacy: legacy)
                    let result = replacement ?? scanResult(legacy ? nil : id)
                    let jobs = #"{"scan":\#(result),"work":null,"revision":"review-v1"}"#
                    let snapshot = state(jobs: jobs, queue: nil)
                    store.takeLanes(of: try JSONDecoder().decode(AppState.self, from: Data(snapshot.utf8)))
                    let confirmed = replacement == nil
                    #expect(store.needsFeederCheck == !confirmed)
                    #expect(store.canScan == confirmed)
                    #expect((store.preparedTarget == nil) == confirmed)
                    let reopened = AppStore(defaultServerURL: store.serverURLString, cache: store.cache,
                                            guideStore: store.guideStore, uploadQueue: store.uploadQueue,
                                            userDefaults: store.defaults, session: LaneServer.session())
                    reopened.state = store.state
                    #expect(reopened.needsFeederCheck == !confirmed)
                }
            }
        }
    }

    @Test("Receipts bind the POST to its request, including when a status poll wins the race")
    @MainActor func feederReceiptEcho() async throws {
        for reply in ["missing", "malformed", "failed", "wrong", "wrong poll", "match"] {
            try await withStore { store in
                try await prepareFeeder(store)
                let handler = try #require(LaneServer.handler)
                LaneServer.handler = { method, path, body in
                    path == "/api/ping" ? (200, receiptPing) : handler(method, path, body)
                }
                store.feederProfile = .ff680w
                store.pilotDevice = "epsonds:net:pretend"
                let route = "/api/scan/ff680w/v1"
                let pass = try #require(store.reviewFeeder())
                var post = LaneServer.delayNext(route).makeAsyncIterator()
                let task = Task { await store.startScan(confirmed: pass) }
                let finish = try #require(await post.next())
                let id = try #require(LaneServer.requests(to: route).first?["request_id"] as? String)
                let accepted = scanResult(id, state: "running")
                switch reply {
                case "missing": finish(200, scanResult(nil))
                case "malformed": finish(200, accepted.replacingOccurrences(of: "\"\(id)\"", with: "null"))
                case "failed": finish(200, scanResult(id).replacingOccurrences(of: "{", with: #"{"ok":false,"#))
                case "wrong": finish(200, scanResult("different"))
                default:
                    let done = scanResult(reply == "match" ? id : "different")
                    let snapshot = state(jobs: #"{"scan":\#(done),"work":null}"#, queue: nil)
                    store.takeLanes(of: try JSONDecoder().decode(AppState.self, from: Data(snapshot.utf8)))
                    finish(200, accepted)
                }
                await task.value
                #expect(store.needsFeederCheck == (reply != "match"))
                #expect(store.canScan == (reply == "match"))
                #expect(store.jobs.scan?.isRunning != true)
                #expect(LaneServer.requests(to: route).count == 1 && LaneServer.requests(to: "/api/scan/v1").isEmpty)
                #expect(LaneServer.destinations(for: "/api/jobs") == ["key-A"])
            }
        }
    }

    @Test("A fresh lane check rejects intervening jobs, changed revisions and capability downgrades before posting")
    @MainActor func feederFreshLane() async throws {
        try await withStore { store in
            try await prepareFeeder(store)
            let handler = try #require(LaneServer.handler)
            let server = receiptPing
            LaneServer.handler = { method, path, body in
                path == "/api/ping" ? (200, server) : handler(method, path, body)
            }
            await store.loadScanners(notify: false)
            let changed = #"{"scan":\#(scanResult("another-confirmation")),"revision":"review-v1"}"#
            let idle = #"{"scan":null,"revision":"review-v1","feeder_revision":"guard-A"}"#
            let moved = #"{"scan":null,"revision":"review-v1","feeder_revision":"guard-B"}"#
            let old = server.replacingOccurrences(of: #""feeder_receipts":true,"#, with: "")
            let bad = server.replacingOccurrences(of: #""feeder_receipts":true"#, with: #""feeder_receipts":1"#)
            let revised = #"{"scan":null,"revision":"new"}"#
            let failed = #"{"ok":false,"scan":null}"#
            for (ping, jobs, second) in [(server, changed, false), (server, "{}", false), (server, revised, true),
                                         (old, idle, false), (bad, idle, false), (server, failed, false),
                                         (server, moved, false)] {
                LaneServer.handler = { method, path, body in
                    if path == "/api/ping" { return (200, ping) }
                    if path == "/api/jobs" { return (200, jobs) }
                    return handler(method, path, body)
                }
                store.scanSecondLook = second
                let review = try #require(store.reviewFeeder())
                await store.startScan(confirmed: review)
                #expect(!store.needsFeederCheck && LaneServer.requests(to: "/api/scan/v1").isEmpty)
            }
            #expect(LaneServer.requests(to: "/api/jobs").count == 5)
        }
    }

    @Test("Protected uploads and folders reject failed pings even when a capability flag is set")
    @MainActor func protectedCapturePreflight() async throws {
        try await withStore { store in
            try await prepareFeeder(store)
            let api = try #require(store.client)
            let destination = try #require(store.captureDestination)
            for (field, value) in [(#""ok":true"#, #""ok":false"#), (#""ok":true"#, #""ok":"true""#),
                                   (#""ok":true"#, #""error":"failed""#), (#""app":"card-grading""#, #""app":"other""#),
                                   (#""protected_cards":true"#, #""protected_cards":1"#)] {
                let ping = filePing.replacingOccurrences(of: field, with: value)
                LaneServer.handler = { _, path, _ in path == "/api/ping" ? (200, ping) : (200, "{}") }
                _ = try? await api.uploadCards(batch: "box03", cards: [CardUploadItem(frontJPEG: Data([1]))],
                    protectedCards: true, uploadId: "protected", destination: destination)
                _ = try? await api.startImportFolder(batch: "box03", folder: "/server/scans", singleSided: true,
                    secondLook: false, protectedCards: true, destination: destination)
                #expect(!LaneServer.routes.contains { $0.hasPrefix("POST ") })
            }
        }
    }

    @Test("A delayed acknowledgement cannot overwrite a newer job or revive a completed scan")
    @MainActor func feederLateReceipt() async throws {
        try await withStore { store in
            try await prepareFeeder(store)
            @MainActor func respondAfterPoll(_ number: Int, observed: Int) async throws {
                let pass = try #require(store.reviewFeeder())
                var posted = LaneServer.delayNext("/api/scan/v1").makeAsyncIterator()
                let sending = Task { await store.startScan(confirmed: pass) }
                let finish = try #require(await posted.next())
                let done = job(observed, "Scan into box03", lane: "scan", kind: "scan", state: "done")
                let snapshot = state(jobs: #"{"scan":\#(done),"work":null}"#, queue: nil)
                store.takeLanes(of: try JSONDecoder().decode(AppState.self, from: Data(snapshot.utf8)))
                finish(200, job(number, "Scan into box03", lane: "scan", kind: "scan"))
                await sending.value
                #expect(store.jobs.scan?.number == observed && store.jobs.scan?.isDone == true)
            }
            try await respondAfterPoll(11, observed: 11)
            #expect(store.canScan && !store.needsFeederCheck)
            try await respondAfterPoll(12, observed: 13)
            #expect(store.needsFeederCheck && !store.canScan)
            #expect(LaneServer.requests(to: "/api/scan/v1").count == 2)
        }
    }

    @Test("A disconnect invalidates open reviews and never sends them when the library returns")
    @MainActor func feederReconnect() async throws {
        try await withStore { store in
            try await prepareFeeder(store)
            let review = try #require(store.reviewFeeder())
            let handler = try #require(LaneServer.handler)
            LaneServer.handler = { _, _, _ in (URLError.networkConnectionLost.rawValue, "") }
            await store.refresh()
            #expect(!store.connectionStatus.isOnline && !store.scannersLoaded)
            LaneServer.handler = { method, path, body in
                path == "/api/state" ? (200, state(jobs: nil, queue: nil)) : handler(method, path, body)
            }
            await store.refresh()
            #expect(store.canFindScanners && !store.canScan)
            #expect(LaneServer.requests(to: "/api/scanners/v1").count == 1)
            await store.loadScanners(notify: false)
            await store.startScan(confirmed: review)
            #expect(LaneServer.requests(to: "/api/scan/v1").isEmpty)
            let current = try #require(store.reviewFeeder())
            await store.startScan(confirmed: current)
            #expect(LaneServer.requests(to: "/api/scan/v1").count == 1)
        }
    }

    @Test("Standard, Second look and pilot preflight each require a fresh, strict safeguard")
    @MainActor func feederFreshSafeguard() async throws {
        try await withStore { store in
            try await prepareFeeder(store)
            let legacy = guardedPing.replacingOccurrences(of: #""feeder_confirmation":true,"#, with: "")
            let oldRoutes = guardedPing.replacingOccurrences(of: #""feeder_routes_v1":true,"#, with: "")
            for ping in [legacy, oldRoutes, "not JSON", #"{"feeder_routes_v1":true,"feeder_confirmation":true}"#,
                         guardedPing.replacingOccurrences(of: "/data/my_cards", with: "/different")] +
                ["false", "1", #""true""#, "null"].map({ flag in
                    guardedPing.replacingOccurrences(of: #""feeder_confirmation":true"#, with: #""feeder_confirmation":\#(flag)"#)
                }) {
                LaneServer.handler = { _, _, _ in (200, ping) }
                for profile in [FeederProfile.standard, .ff680w] {
                    store.feederProfile = profile
                    store.pilotDevice = "epsonds:net:pretend"
                    let pass = try #require(store.reviewFeeder())
                    await store.startScan(confirmed: pass)
                    await store.startScan(confirmed: pass)
                    let closer = try #require(store.reviewFeeder(.closerLook))
                    await store.startCloserLookScan(confirmed: closer)
                    #expect(store.canImportFolder && !store.needsFeederCheck)
                }
            }
            #expect(LaneServer.requests(to: "/api/scan/v1").isEmpty)
            #expect(LaneServer.requests(to: "/api/scan/ff680w/v1").isEmpty)
            #expect(LaneServer.requests(to: "/api/scanners/v1").count == 1)
            // The ordinary pass used to skip this suspension entirely.
            store.feederProfile = .standard
            let pass = try #require(store.reviewFeeder())
            var pending = LaneServer.delayNext("/api/ping").makeAsyncIterator()
            let scan = Task { await store.startScan(confirmed: pass) }
            let answer = try #require(await pending.next())
            store.selectedDevice = "other:flatbed"
            answer(200, guardedPing)
            await scan.value
            #expect(!store.isSubmittingFeeder && !store.needsFeederCheck && store.canScan)
            #expect(LaneServer.requests(to: "/api/scan/v1").isEmpty)
        }
    }

    @Test("A discovered source key pins the device even when the state has only a library path")
    @MainActor func feederSourceKey() async throws {
        try await withStore { store in
            try await prepareFeeder(store)
            func serve(_ key: String?) {
                let ping = key.map { value in
                    guardedPing.replacingOccurrences(of: #""ok":true"#, with: #""ok":true,"library_key":"\#(value)""#)
                } ?? guardedPing
                LaneServer.handler = { _, path, _ in
                    switch path {
                    case "/api/ping": return (200, ping)
                    case "/api/scanners/v1": return (200, scannerList)
                    case "/api/scan/v1", "/api/scan/ff680w/v1": return (200, job(41, "Scan", lane: "scan", kind: "scan"))
                    default: return (404, "{}")
                    }
                }
            }
            serve("A")
            await store.loadScanners(notify: false)
            #expect(LaneServer.destinations(for: "/api/scanners/v1") == [nil, "A"])
            for key in ["B", nil] {
                serve(key)
                for profile in [FeederProfile.standard, .ff680w] {
                    store.feederProfile = profile
                    store.pilotDevice = "epsonds:net:pretend"
                    let pass = try #require(store.reviewFeeder())
                    await store.startScan(confirmed: pass)
                    #expect(store.toastMessage?.contains("library changed") == true)
                }
            }
            #expect(LaneServer.requests(to: "/api/scan/v1").isEmpty && LaneServer.requests(to: "/api/scan/ff680w/v1").isEmpty)
            serve("A")
            let pass = try #require(store.reviewFeeder())
            await store.startScan(confirmed: pass)
            #expect(LaneServer.destinations(for: "/api/scan/ff680w/v1") == ["A"])
            #expect(store.isScanLaneBusy && !store.needsFeederCheck)
        }
    }

    @Test("A feeder review is required, bound to the displayed pass and consumed even on failure")
    @MainActor func feederConfirmation() async throws {
        try await withStore { store in
            try await prepareFeeder(store)
            await store.startScan()
            await store.startCloserLookScan()
            let abandoned = try #require(store.reviewFeeder())
            for word in ["flat", "inexpensive", "undamaged", "loose", "plain", "uncoated", "paper", "loaded",
                         "valuable", "protected", "sleeves", "top loaders", "slabs"] {
                #expect(abandoned.message.contains(word))
            }
            store.scanFlip.toggle()
            await store.startScan(confirmed: abandoned)
            store.scanFlip.toggle()
            await store.startScan(confirmed: abandoned)
            let wrongAction = try #require(store.reviewFeeder())
            await store.startCloserLookScan(confirmed: wrongAction)
            #expect(LaneServer.requests(to: "/api/scan/v1").isEmpty)

            let handler = try #require(LaneServer.handler)
            LaneServer.handler = { method, path, body in
                if path == "/api/scan/v1" { return (503, #"{"error":"Press Scan feeder again."}"#) }
                return handler(method, path, body)
            }
            let pass = try #require(store.reviewFeeder())
            await store.startScan(confirmed: pass)
            #expect(store.needsFeederCheck && !store.canScan && store.canImportFolder)
            #expect(store.toastMessage?.contains("Check jobs and Saved scans") == true)
            #expect(store.toastMessage?.contains("Press Scan feeder again") == false)
            await store.startScan(confirmed: pass)
            #expect(LaneServer.requests(to: "/api/scan/v1").count == 1)
            store.acknowledgeFeederCheck()
            #expect(!store.canScan && store.reviewFeeder(.closerLook) == nil)
            await store.checkFeederStatus()
            store.acknowledgeFeederCheck()
            LaneServer.handler = handler
            let closer = try #require(store.reviewFeeder(.closerLook))
            await store.startCloserLookScan(confirmed: closer)
            let posts = LaneServer.requests(to: "/api/scan/v1")
            #expect(posts.count == 2 && LaneServer.requests(to: "/api/scan/ff680w/v1").isEmpty)
            let ids = posts.compactMap { ($0["request_id"] as? String).flatMap(UUID.init(uuidString:)) }
            #expect(Set(ids).count == 2)
            for post in posts {
                #expect(post["loose_confirmed"] as? Bool == true && post["check_before_add"] as? Bool == true)
                #expect(post["pilot_cards"] == nil && post["device"] as? String == "epsonds:net:pretend")
            }
            #expect(posts.first?["resolution"] as? Int == 300 && posts.first?["second_look"] as? Bool == false)
            #expect(posts.last?["resolution"] as? Int == 600 && posts.last?["second_look"] as? Bool == true)
            #expect(posts.first?["closer_ids"] == nil && posts.first?["rescan_revision"] == nil)
            #expect(posts.last?["closer_ids"] as? [String] == ["box03-0001"])
            #expect(posts.last?["rescan_revision"] as? String == "review-v1")
            #expect(store.scanResolution == 300 && !store.scanSecondLook)
        }
    }

    @Test("Ambiguous replies never create phantom jobs or automatically retry either feeder endpoint")
    @MainActor func feederAmbiguousReplies() async throws {
        try await withStore { store in
            try await prepareFeeder(store)
            let replies = [
                (200, "{}"), (200, "not JSON"), (204, ""),
                (200, #"{"number":0,"state":"done","kind":"scan","lane":"scan"}"#),
                (200, #"{"number":"7","state":"running","kind":"scan","lane":"scan"}"#),
                (200, #"{"number":7,"state":"running"}"#),
                (200, #"{"number":7,"state":"done","kind":"scan","lane":"scan","error":"scan again"}"#),
                (200, job(7, "Upload", lane: "scan", kind: "upload")),
                (200, job(7, "Read", lane: "work", kind: "scan")),
                (200, job(7, "Unknown", lane: "scan", kind: "scan", state: "unknown")),
                (409, #"{"error":"Press Scan feeder again."}"#),
                (503, #"{"error":"Try again."}"#),
                (URLError.timedOut.rawValue, ""), (URLError.networkConnectionLost.rawValue, "")
            ]
            for (index, reply) in replies.enumerated() {
                store.feederProfile = index.isMultiple(of: 2) ? .standard : .ff680w
                store.pilotDevice = "epsonds:net:pretend"
                LaneServer.handler = { _, path, _ in
                    switch path {
                    case "/api/ping": return (200, guardedPing)
                    case "/api/scan/v1", "/api/scan/ff680w/v1": return reply
                    case "/api/jobs": return (200, #"{"scan":null,"work":null,"revision":"review-v1","feeder_revision":"guard-A"}"#)
                    case "/api/failed_scans": return (200, "[]")
                    default: return (404, "{}")
                    }
                }
                let pass = try #require(store.reviewFeeder())
                let otherWindow = try #require(store.reviewFeeder())
                await store.startScan(confirmed: pass)
                #expect(store.needsFeederCheck && !store.canScan && !store.canFindScanners)
                #expect(store.canImportFolder && store.jobs.scan == nil && !store.isSubmittingFeeder)
                #expect(store.toastMessage?.contains("Scan status unknown") == true)
                #expect(store.toastMessage?.contains("fresh confirmation") == true)
                #expect(store.toastMessage?.localizedCaseInsensitiveContains("try again") == false)
                await store.startScan(confirmed: pass)
                await store.loadScanners(notify: false)
                await store.refreshJobs()
                #expect(store.needsFeederCheck && !store.feederCheckComplete)
                await store.checkFeederStatus()
                #expect(!store.canScan && store.feederCheckComplete)
                store.acknowledgeFeederCheck()
                #expect(store.canScan)
                await store.startScan(confirmed: otherWindow)
                let sent = LaneServer.requests(to: "/api/scan/v1") + LaneServer.requests(to: "/api/scan/ff680w/v1")
                #expect(sent.count == index + 1)
                #expect(Set(sent.compactMap { $0["request_id"] as? String }).count == sent.count)
            }
            #expect(LaneServer.requests(to: "/api/scanners/v1").count == 1)
            #expect(LaneServer.requests(to: "/api/ping").count == replies.count + 1)
        }
    }

    @Test("An uncertain pass survives refresh and relaunch, requires both reads and stays with its library")
    @MainActor func feederRecovery() async throws {
        try await withStore { store in
            try await prepareFeeder(store)
            let selected = try #require(store.state.cards.first)
            store.prepareRescan(for: selected)
            let pass = try #require(store.reviewFeeder())
            let empty = #"{"scan":null,"work":null}"#
            let running = job(45, "Scan", lane: "scan", kind: "scan")
            let ended = job(45, "Scan", lane: "scan", kind: "scan", state: "failed", message: "Paper jam")
            let saved = #"[{"name":"held-pages","batch":"box03","pages":2}]"#
            func serve(jobs: String, pages: String = "[]") {
                LaneServer.handler = { _, path, _ in
                    switch path {
                    case "/api/ping": return (200, guardedPing)
                    case "/api/scan/v1": return (URLError.networkConnectionLost.rawValue, "")
                    case "/api/state": return (200, state(jobs: empty, queue: nil))
                    case "/api/jobs": return (200, jobs)
                    case "/api/failed_scans": return (200, pages)
                    case "/api/scanners/v1": return (200, scannerList)
                    default: return (404, "{}")
                    }
                }
            }
            serve(jobs: empty)
            await store.startScan(confirmed: pass)
            await store.refresh()
            #expect(store.needsFeederCheck && store.preparedRescanID == selected.cardId)
            #expect(store.canImportFolder && !store.canScan)
            let reopened = AppStore(defaultServerURL: store.serverURLString, cache: store.cache,
                                    guideStore: store.guideStore, uploadQueue: store.uploadQueue,
                                    userDefaults: store.defaults, session: LaneServer.session())
            defer { reopened.pollTask?.cancel() }
            await reopened.bootstrap()
            #expect(reopened.needsFeederCheck && !reopened.scannersLoaded)
            reopened.state.library = "/another"
            #expect(!reopened.needsFeederCheck && reopened.canFindScanners)
            reopened.state.library = store.state.library
            #expect(reopened.needsFeederCheck && !reopened.canFindScanners)
            for (jobs, pages) in [("{}", "[]"), (#"{"scan":42}"#, "[]"), (#"{"scan":{}}"#, "[]"),
                                  (#"{"scan":null,"error":"unavailable"}"#, "[]"),
                                  (empty, "not JSON"), (empty, "[{}]"), (#"{"scan":\#(running)}"#, saved)] {
                serve(jobs: jobs, pages: pages)
                await reopened.checkFeederStatus()
                reopened.acknowledgeFeederCheck()
                #expect(reopened.needsFeederCheck && !reopened.feederCheckComplete && !reopened.canFindScanners)
            }
            #expect(reopened.jobs.scan?.isRunning == true)
            serve(jobs: #"{"scan":\#(ended)}"#, pages: saved)
            await reopened.checkFeederStatus()
            #expect(reopened.jobs.scan?.isFailed == true && reopened.state.failedScans.first?.name == "held-pages")
            #expect(reopened.feederCheckComplete && !reopened.canScan && !reopened.canFindScanners)
            reopened.jobs.feederRevision = "another-app"
            reopened.acknowledgeFeederCheck()
            #expect(reopened.needsFeederCheck && !reopened.feederCheckComplete)
            await reopened.checkFeederStatus()
            #expect(reopened.feederCheckComplete)
            reopened.state.failedScans = []
            reopened.acknowledgeFeederCheck()
            #expect(reopened.needsFeederCheck && !reopened.feederCheckComplete)
            await reopened.checkFeederStatus()
            reopened.acknowledgeFeederCheck()
            #expect(!reopened.needsFeederCheck && !reopened.canScan && reopened.canFindScanners)
            #expect(LaneServer.requests(to: "/api/scanners/v1").count == 1 && LaneServer.requests(to: "/api/scan/v1").count == 1)
        }
    }

    @Test("Interrupted transfers retain assigned page counts and unassigned files without another scan")
    @MainActor func feederTransferFragments() async throws {
        try await withStore { store in
            store.state.library = "/cards"
            store.connectionStatus = .online
            store.pendingFeederChecks.insert(store.collectionSource)
            func serve(_ saved: String) {
                LaneServer.handler = { method, path, _ in
                    guard method == "GET" else { return (403, "{}") }
                    switch path {
                    case "/api/jobs": return (200, #"{"scan":null,"work":null}"#)
                    case "/api/failed_scans": return (200, saved)
                    default: return (404, "{}")
                    }
                }
            }
            for invalid in [
                #"{"name":"empty","pages":0}"#, #"{"name":"empty","pages":0,"unassigned":0}"#,
                #"{"name":"missing","unassigned":1}"#, #"{"name":"extra","pages":1,"incomplete":2}"#,
                #"{"name":"negative","pages":-1,"unassigned":1}"#, #"{"name":"bad","pages":2,"unassigned":-1}"#,
                #"{"name":"bad","pages":0,"unassigned":true}"#, #"{"name":"bad","pages":2,"incomplete":1.5}"#,
                #"{"name":"bad","pages":2,"missing":0}"#, #"{"name":"bad","pages":2,"missing":-1}"#,
                #"{"name":"bad","pages":2,"missing":true}"#, #"{"name":"bad","pages":2,"missing":0.5}"#,
                #"{"name":"bad","pages":2,"review_required":"false"}"#, #"{"name":"bad","pages":2,"review_required":1}"#,
                #"{"name":"bad","pages":2,"revision":"short"}"#, #"{"name":"bad","pages":2,"revision":false}"#
            ] {
                serve("[\(invalid)]")
                await store.checkFeederStatus()
                store.acknowledgeFeederCheck()
                #expect(!store.feederCheckComplete && store.needsFeederCheck)
            }
            let saved = """
            [{"name":"only-fragments","pages":0,"unassigned":2,"incomplete":0},
             {"name":"mixed","pages":3,"incomplete":1,"unassigned":1,"batch":"Box","dpi":600},
             {"name":"partial","pages":1,"incomplete":1},
             {"name":"gap","pages":2,"missing":1},
             {"name":"short","pages":0,"missing":2},
             {"name":"truncated","pages":3,"incomplete":1},
             {"name":"extra","pages":2,"unassigned":1},
             {"name":"old-server","pages":"2"}]
            """
            serve(saved)
            await store.checkFeederStatus()
            #expect(store.needsFeederCheck && store.feederCheckComplete)
            let scans = store.state.failedScans
            try #require(scans.count == 8)
            #expect(scans[0].pageSummary == "0 pages · 2 unassigned fragments")
            #expect(scans[1].pageSummary == "3 pages (1 incomplete) · 1 unassigned fragment")
            #expect(scans[2].pageSummary == "1 page (1 incomplete)")
            #expect(scans[3].pageSummary == "2 pages · 1 missing page")
            #expect(scans[4].pageSummary == "0 pages · 2 missing pages")
            #expect(scans[7].pageSummary == "2 pages" && scans[7].transferWarning?.contains("Update") == true)
            #expect(scans[7].incomplete == nil && scans[7].unassigned == nil && scans[7].missing == nil)
            #expect(scans[7].reviewRequired == nil && scans[7].revision == nil)
            #expect(!scans[7].canProcessFiles)
            #expect(FailedScan.pageSummary(for: scans) == "13 pages (3 incomplete) · 3 missing pages · 4 unassigned fragments")
            let huge = FailedScan(name: "overflow", pages: Int.max)
            #expect(FailedScan.pageSummary(for: [huge, scans[7]]) == "Page counts unavailable")
            for item in scans.dropLast() {
                #expect(!item.canProcessFiles && !store.canUseSavedScan(item))
                #expect(item.duplexHint == nil)
                #expect(item.transferWarning?.contains("Transfer interrupted") == true)
                #expect(item.transferWarning?.contains("Keep the original files") == true)
                #expect(item.transferWarning?.contains("feeder") == false)
                await store.retryFailedScan(item)
                await store.retryFailedScan(item, protectedCards: true)
                await store.deleteFailedScan(item)
            }
            let snapshot = try JSONDecoder().decode(AppState.self, from: JSONEncoder().encode(store.state))
            #expect(snapshot.failedScans == scans)
            #expect(LaneServer.requests(to: "/api/ping").isEmpty)
            #expect(LaneServer.requests(to: "/api/failed_scans/delete/v1").isEmpty)
            #expect(LaneServer.requests(to: "/api/failed_scans/retry/v1").isEmpty)
            #expect(LaneServer.requests(to: "/api/scanners/v1").isEmpty && LaneServer.requests(to: "/api/scan/v1").isEmpty)
            #expect(LaneServer.requests(to: "/api/scan/ff680w/v1").isEmpty)
            store.state.failedScans[3].missing = 2
            store.acknowledgeFeederCheck()
            #expect(!store.feederCheckComplete && store.needsFeederCheck)
        }
    }

    @Test("A receipt that needs review blocks both actions while an intact single page remains usable")
    @MainActor func savedScanReceiptReview() async throws {
        try await withStore { store in
            store.connectionStatus = .online
            let payload = """
            {"library":"/cards","failed_scans":[{"name":"one","pages":1,"review_required":false,
              "revision":"\(String(repeating: "a", count: 64))"},
              {"name":"receipt","pages":2,"review_required":true},
              {"name":"mixed","pages":3,"incomplete":1,"unassigned":2,"missing":1,"review_required":true}]}
            """
            store.state = try JSONDecoder().decode(AppState.self, from: Data(payload.utf8))
            let scans = store.state.failedScans
            try #require(scans.count == 3)
            #expect(store.canUseSavedScan(scans[0]) && scans[0].pageSummary == "1 page")
            #expect(scans[1].pageSummary == "2 pages · Review needed")
            #expect(scans[2].pageSummary == "3 pages (1 incomplete) · 1 missing page · 2 unassigned fragments · Review needed")
            #expect(FailedScan.pageSummary(for: scans).contains("2 loads need receipt review"))
            for item in scans.dropFirst() {
                #expect(!item.canProcessFiles && !store.canUseSavedScan(item))
                #expect(item.transferWarning?.contains("Check the saved pages and receipt") == true)
                await store.retryFailedScan(item)
                await store.retryFailedScan(item, protectedCards: true)
                await store.deleteFailedScan(item)
            }
            let encoded = try JSONEncoder().encode(store.state)
            #expect(try JSONDecoder().decode(AppState.self, from: encoded).failedScans == scans)
            #expect(LaneServer.tokensSeen.isEmpty)
        }
    }

    @Test("A new gap expires a feeder confirmation and stale file actions without sacrificing a complete odd load")
    @MainActor func savedScanGaps() async throws {
        try await withStore { store in
            try await prepareFeeder(store, ping: filePing)
            let complete = FailedScan(name: "saved", pages: 3, batch: "box03", revision: String(repeating: "a", count: 64))
            store.state.failedScans = [complete]
            let review = try #require(store.reviewFeeder())
            #expect(complete.pageSummary == "3 pages" && complete.transferWarning == nil)
            #expect(complete.duplexHint?.contains("1 pair and 1 front without a back") == true)
            #expect(store.canUseSavedScan(complete))
            store.state.failedScans[0].missing = 1
            #expect(!store.canUseSavedScan(complete))
            await store.startScan(confirmed: review)
            await store.retryFailedScan(complete)
            await store.retryFailedScan(complete, protectedCards: true)
            await store.deleteFailedScan(complete)
            #expect(LaneServer.requests(to: "/api/failed_scans/retry/v1").isEmpty)
            #expect(LaneServer.requests(to: "/api/failed_scans/delete/v1").isEmpty)
            store.state.failedScans = [complete]
            await store.startScan(confirmed: review)
            #expect(LaneServer.requests(to: "/api/scan/v1").isEmpty && LaneServer.requests(to: "/api/scan/ff680w/v1").isEmpty)
            await store.retryFailedScan(complete)
            let requests = LaneServer.requests(to: "/api/failed_scans/retry/v1")
            let request = try #require(requests.first)
            #expect(requests.count == 1 && request["name"] as? String == "saved")
            #expect(request["batch"] as? String == "box03" && request["check_before_add"] as? Bool == true)
            #expect(request["revision"] as? String == complete.revision)
            #expect(request["protected"] == nil && request["loose_confirmed"] == nil && request["request_id"] == nil)
        }
    }

    @Test("A server without safe file routes cannot turn Set aside into deletion or import protected images as loose")
    @MainActor func savedScanDowngrade() async throws {
        try await withStore { store in
            let saved = FailedScan(name: "saved", pages: 2, batch: "box03", revision: String(repeating: "a", count: 64))
            store.state = try JSONDecoder().decode(AppState.self, from: Data(state(jobs: nil, queue: nil).utf8))
            store.connectionStatus = .online
            store.scanBatch = "box03"
            let api = try #require(store.client)
            // Both historical servers advertised version 1. The later one supported protected uploads only.
            for flag in ["", #""protected_cards":true,"#, #""protected_cards":true,"protected_retries":true,"#] {
                let ping = """
                {"ok":true,"app":"card-grading","version":1,\(flag)"targeted_rescans":true,"guided_rescans":true,
                 "library_name":"my_cards","library_key":"A","library":"/data/my_cards","host":"mock",
                 "cards":2,"scanner":true,"auth_required":false}
                """
                LaneServer.forget()
                LaneServer.handler = { _, route, _ in
                    switch route {
                    case "/api/state": return (200, state(jobs: nil, queue: nil))
                    case "/api/ping": return (200, ping)
                    case "/api/failed_scans/delete": return (200, #"{"deleted":"saved"}"#)
                    default: return (404, "{}")
                    }
                }
                store.state.failedScans = [saved]
                for profile in [FeederProfile.standard, .ff680w] {
                    store.feederProfile = profile
                    await store.loadScanners(notify: false)
                    #expect(!store.scannerNotice.isEmpty && !store.canScan && !store.ff680wPilotAvailable)
                }
                await store.retryFailedScan(saved)
                await store.retryFailedScan(saved, protectedCards: true)
                await store.deleteFailedScan(saved)
                #expect(store.toastMessage?.contains("Update") == true)
                _ = try? await api.startImportFolder(batch: "box03", folder: "/in", singleSided: false,
                                                    secondLook: false, protectedCards: true)
                for pairing: ScanPairing? in [nil, .named] {
                    _ = try? await api.uploadCards(batch: "box03", cards: [CardUploadItem(frontJPEG: Data([1]))],
                                                  protectedCards: true, uploadId: "protected", scanPairing: pairing)
                }
                #expect(LaneServer.routes == Array(repeating: "GET /api/ping", count: 8))
            }
        }
    }

    @Test("Lost replies and missing file routes never retry against a legacy server")
    @MainActor func savedScanNoFallback() async throws {
        try await withStore { store in
            store.state = try JSONDecoder().decode(AppState.self, from: Data(state(jobs: nil, queue: nil).utf8))
            let api = try #require(store.client)
            let revision = String(repeating: "b", count: 64)
            let ready = filePing.replacingOccurrences(of: "{", with: #"{"protected_retries":true,"#)
            let paths = ["/api/failed_scans/delete/v1", "/api/failed_scans/retry/v1", "/api/import/v1",
                         "/api/upload/v1", "/api/upload/scans/v1"]
            for status in [404, 307, URLError.timedOut.rawValue] {
                LaneServer.forget()
                LaneServer.handler = { _, path, _ in path == "/api/ping" ? (200, ready) : (status, "{}") }
                _ = try? await api.deleteFailedScan(name: "saved", revision: revision)
                _ = try? await api.retryFailedScan(name: "saved", batch: "box03", protectedCards: true, revision: revision)
                _ = try? await api.startImportFolder(batch: "box03", folder: "/in", singleSided: false,
                                                    secondLook: false, protectedCards: true)
                for pairing: ScanPairing? in [nil, .named] {
                    _ = try? await api.uploadCards(batch: "box03", cards: [CardUploadItem(frontJPEG: Data([1]))],
                                                  protectedCards: true, uploadId: "protected", scanPairing: pairing)
                }
                #expect(LaneServer.routes == paths.flatMap { ["GET /api/ping", "POST " + $0] })
                for path in paths {
                    #expect(LaneServer.destinations(for: path) == ["A"])
                    let body = try #require(LaneServer.requests(to: path).first)
                    if path.contains("failed_scans") { #expect(body["revision"] as? String == revision) }
                    if !path.contains("delete") { #expect(body["protected"] as? Bool == true) }
                }
            }
        }
    }

    @Test("Set aside and retry recheck the selected load and library after the ping")
    @MainActor func savedScanPreflight() async throws {
        try await withStore { store in
            store.state = try JSONDecoder().decode(AppState.self, from: Data(state(jobs: nil, queue: nil).utf8))
            store.connectionStatus = .online
            let saved = FailedScan(name: "saved", pages: 2, batch: "box03", revision: String(repeating: "a", count: 64))
            let api = try #require(store.client)
            for revision in [nil, "", "short", String(repeating: "g", count: 64)] {
                _ = try? await api.retryFailedScan(name: "saved", batch: "box03", revision: revision)
                _ = try? await api.deleteFailedScan(name: "saved", revision: revision)
            }
            var marked = saved
            marked.protectedCards = true
            store.state.failedScans = [marked]
            await store.retryFailedScan(marked)
            #expect(LaneServer.routes.isEmpty)
            for retry in [true, false] {
                store.state.failedScans = [saved]
                var ping = LaneServer.delayNext("/api/ping").makeAsyncIterator()
                let action = Task {
                    if retry { await store.retryFailedScan(saved) }
                    else { await store.deleteFailedScan(saved) }
                }
                let reply = try #require(await ping.next())
                store.state.failedScans[0].revision = String(repeating: "b", count: 64)
                reply(200, filePing)
                await action.value
            }
            store.state.failedScans = [saved]
            for ping in [filePing.replacingOccurrences(of: "/data/my_cards", with: "/other"),
                         filePing.replacingOccurrences(of: #""library_key":"A","#, with: ""),
                         filePing.replacingOccurrences(of: #""ok":true"#, with: #""ok":false"#),
                         filePing.replacingOccurrences(of: #""saved_scan_routes_v1":true"#, with: #""saved_scan_routes_v1":1"#)] {
                LaneServer.handler = { _, _, _ in (200, ping) }
                await store.retryFailedScan(saved)
                await store.deleteFailedScan(saved)
            }
            #expect(LaneServer.routes == Array(repeating: "GET /api/ping", count: 10))
        }
    }

    @Test("Set aside requires the same saved pages and never accepts a legacy deletion")
    @MainActor func savedScanRevisions() async throws {
        try await withStore { store in
            let revision = String(repeating: "ab12", count: 16)
            let payload = #"{"library":"/cards","failed_scans":[{"name":"saved","pages":1,"revision":"\#(revision)"}]}"#
            store.state = try JSONDecoder().decode(AppState.self, from: Data(payload.utf8))
            store.connectionStatus = .online
            let selected = try #require(store.state.failedScans.first)
            #expect(selected.revision == revision && store.canUseSavedScan(selected))
            let encoded = try JSONEncoder().encode(selected)
            #expect(try JSONDecoder().decode(FailedScan.self, from: encoded) == selected)
            store.state.failedScans[0].revision = String(repeating: "d", count: 64)
            await store.retryFailedScan(selected)
            await store.retryFailedScan(selected, protectedCards: true)
            await store.deleteFailedScan(selected)
            for blocked in [
                FailedScan(name: "saved", pages: 1, revision: String(repeating: "g", count: 64)),
                FailedScan(name: "saved", pages: 1, missing: 1, revision: revision),
                FailedScan(name: "saved", pages: 1, reviewRequired: true, revision: revision),
                FailedScan(name: "saved", pages: 1, unassigned: 1, revision: revision),
                FailedScan(name: "saved", pages: 2, incomplete: 1, revision: revision)
            ] {
                store.state.failedScans = [blocked]
                #expect(!store.canUseSavedScan(blocked))
                await store.retryFailedScan(blocked)
                await store.deleteFailedScan(blocked)
            }
            #expect(LaneServer.tokensSeen.isEmpty)
            let path = "/api/failed_scans/delete/v1"
            LaneServer.handler = { method, route, _ in
                switch (method, route) {
                case ("GET", "/api/ping"): return (200, filePing.replacingOccurrences(of: "/data/my_cards", with: "/cards"))
                case ("POST", path): return (200, #"{"deleted":"saved"}"#)
                case ("GET", "/api/state"): return (200, #"{"library":"/cards","failed_scans":[]}"#)
                default: return (404, "{}")
                }
            }
            store.state.failedScans = [selected]
            await store.deleteFailedScan(selected)
            #expect(store.toastMessage == "Saved pages moved to originals")
            let legacy = FailedScan(name: "saved", pages: 1)
            store.state.failedScans = [legacy]
            #expect(!store.canUseSavedScan(legacy) && legacy.transferWarning?.contains("refresh") == true)
            await store.deleteFailedScan(legacy)
            await store.retryFailedScan(legacy)
            #expect(store.toastMessage?.contains("Update") == true)
            let requests = LaneServer.requests(to: path)
            try #require(requests.count == 1)
            #expect(requests[0]["revision"] as? String == revision && requests[0]["name"] as? String == "saved")
            #expect(LaneServer.destinations(for: path) == ["A"])
            #expect(LaneServer.routes == ["GET /api/ping", "POST " + path, "GET /api/state"])
        }
    }

    private let retainedID = String(repeating: "a0", count: 16)
    private let retainedRevision = String(repeating: "bc12", count: 16)
    private let restorePath = "/api/failed_scans/restore"
    private var retainedRow: String {
        #"{"name":"saved","id":"\#(retainedID)","revision":"\#(retainedRevision)","pages":3}"#
    }

    private func retainedState(_ rows: [String]) throws -> AppState {
        let payload = """
        {"library":"/cards","home":{"source":{"key":"A","label":"Mac","host":"home","name":"Cards"},
         "tasks":[],"boxes":[],"batch":"Box","recent":[]},"set_aside_scans":[\(rows.joined(separator: ","))]}
        """
        return try JSONDecoder().decode(AppState.self, from: Data(payload.utf8))
    }

    @Test("Retained rows keep strict IDs, receipts and page counts without hiding damaged or legacy records")
    @MainActor func restoreSetAsideRecords() async throws {
        try await withStore { store in
            let old = try JSONDecoder().decode(AppState.self, from: Data(#"{"library":"/cards"}"#.utf8))
            #expect(old.setAsideScans.isEmpty)
            let invalid = [
                #"{"name":"check","review_required":true}"#, "null",
                retainedRow.replacingOccurrences(of: retainedID, with: retainedID.uppercased()),
                retainedRow.replacingOccurrences(of: retainedRevision, with: retainedRevision.uppercased()),
                retainedRow.replacingOccurrences(of: retainedID, with: "short"),
                retainedRow.replacingOccurrences(of: retainedRevision, with: "wrong"),
                retainedRow.replacingOccurrences(of: "saved", with: "../other"),
                retainedRow.replacingOccurrences(of: ":3}", with: ":0}"),
                retainedRow.replacingOccurrences(of: ":3}", with: ":1.5}"),
                retainedRow.replacingOccurrences(of: "}", with: #","review_required":true}"#),
                retainedRow.replacingOccurrences(of: "}", with: #","review_required":"false"}"#)
            ]
            store.state = try retainedState([retainedRow] + invalid)
            store.connectionStatus = .online
            let rows = store.state.setAsideScans
            try #require(rows.count == invalid.count + 1)
            #expect(rows.first?.canRestore == true)
            #expect(!store.canRestoreSetAsideScan(rows[0])) // ambiguous retained ID
            for row in rows.dropFirst() {
                #expect(!row.canRestore)
                await store.restoreSetAsideScan(row, source: store.collectionSource)
            }
            let snapshot = try JSONDecoder().decode(AppState.self, from: JSONEncoder().encode(store.state))
            #expect(snapshot.setAsideScans == rows && LaneServer.routes.isEmpty)
        }
    }

    @Test("Restore is a single library-bound move and a read of Saved scans, never a new job or an upload")
    @MainActor func restoreSetAsideLoad() async throws {
        try await withStore { store in
            store.state = try retainedState([retainedRow, #"{"name":"check","review_required":true}"#])
            store.connectionStatus = .online
            store.protectedFolder = true
            let item = try #require(store.state.setAsideScans.first)
            let source = store.collectionSource
            let active = job(7, "Import", lane: "scan", kind: "import")
            store.jobs.scan = try JSONDecoder().decode(JobStatus.self, from: Data(active.utf8))
            await store.restoreSetAsideScan(item, source: source)
            store.jobs.scan = nil
            await store.restoreSetAsideScan(item, source: "another library")
            store.state.failedScans = [FailedScan(name: "saved", pages: 1)]
            await store.restoreSetAsideScan(item, source: source)
            store.state.failedScans = []
            let changed = retainedRow.replacingOccurrences(of: retainedRevision, with: String(repeating: "0", count: 64))
            store.state = try retainedState([changed])
            await store.restoreSetAsideScan(item, source: source)
            #expect(LaneServer.routes.isEmpty)

            store.state = try retainedState([retainedRow, #"{"name":"check","review_required":true}"#])
            let queue = #"[{"name":"saved","pages":3,"batch":"Box","dpi":600,"revision":"\#(retainedRevision)"}]"#
            LaneServer.handler = { method, path, _ in
                method == "GET" && path == "/api/failed_scans" ? (200, queue) : (400, "{}")
            }
            try #require(store.canRestoreSetAsideScan(item))
            var request = LaneServer.delayNext(restorePath).makeAsyncIterator()
            let move = Task { await store.restoreSetAsideScan(item, source: source) }
            let finish = try #require(await request.next())
            #expect(store.isScanLaneBusy && !store.canRestoreSetAsideScan(item) && !store.canTakeCardsIn)
            await store.restoreSetAsideScan(item, source: source)
            finish(200, #"{"restored":"saved"}"#)
            await move.value
            #expect(LaneServer.routes == ["POST \(restorePath)", "GET /api/failed_scans"])
            #expect(LaneServer.destinations(for: restorePath) == ["A"])
            #expect(LaneServer.destinations(for: "/api/failed_scans") == ["A"])
            let body = try #require(LaneServer.requests(to: restorePath).first as? [String: String])
            #expect(body == ["id": retainedID, "revision": retainedRevision])
            #expect(store.state.setAsideScans.map(\.name) == ["check"])
            #expect(store.state.failedScans == [FailedScan(name: "saved", pages: 3, batch: "Box", dpi: 600, revision: retainedRevision)])
            #expect(!store.isScanLaneBusy && store.jobs.scan == nil && store.protectedFolder)
            #expect(store.toastMessage == "Load returned to Saved scans")
        }
    }

    @Test("A conflict, ambiguous reply or late response cannot claim a restore for the wrong load")
    @MainActor func restoreSetAsideFailures() async throws {
        try await withStore { store in
            store.state = try retainedState([retainedRow])
            store.connectionStatus = .online
            let item = try #require(store.state.setAsideScans.first)
            let source = store.collectionSource
            for (status, reply) in [
                (409, #"{"error":"Check both copies."}"#), (URLError.networkConnectionLost.rawValue, ""),
                (200, "{}"), (200, #"{"restored":"Saved"}"#), (200, #"{"restored":"saved","ok":false}"#),
                (200, #"{"restored":"saved","error":"Check the receipt."}"#)
            ] {
                LaneServer.forget()
                LaneServer.handler = { _, _, _ in (status, reply) }
                await store.restoreSetAsideScan(item, source: source)
                #expect(LaneServer.routes == ["POST \(restorePath)"])
                #expect(store.state.setAsideScans == [item] && store.state.failedScans.isEmpty)
                #expect(store.toastMessage != "Load returned to Saved scans" && !store.isScanLaneBusy)
            }
            LaneServer.forget()
            var request = LaneServer.delayNext(restorePath).makeAsyncIterator()
            let move = Task { await store.restoreSetAsideScan(item, source: source) }
            let finish = try #require(await request.next())
            store.state.home = nil
            finish(200, #"{"restored":"saved"}"#)
            await move.value
            #expect(LaneServer.routes == ["POST \(restorePath)"])
            #expect(store.state.setAsideScans == [item] && store.state.failedScans.isEmpty && !store.isScanLaneBusy)
        }
    }

    @Test("Lost queue reads never invent saved file settings or repeat a confirmed restore")
    @MainActor func restoreSetAsideQueueRead() async throws {
        try await withStore { store in
            store.state = try retainedState([retainedRow])
            store.connectionStatus = .online
            let item = try #require(store.state.setAsideScans.first)
            let current = FailedScan(name: "other", pages: 1, batch: "Box")
            store.state.failedScans = [current]
            let path = restorePath
            LaneServer.handler = { _, route, _ in
                route == path ? (200, #"{"restored":"saved"}"#) : (URLError.networkConnectionLost.rawValue, "")
            }
            await store.restoreSetAsideScan(item, source: store.collectionSource)
            #expect(store.state.failedScans == [current] && store.state.setAsideScans.isEmpty)
            #expect(store.toastMessage?.contains("Refresh Saved scans") == true)
            await store.restoreSetAsideScan(item, source: store.collectionSource)
            #expect(LaneServer.routes == ["POST \(path)", "GET /api/failed_scans"])
        }
    }

    @Test("A retained load change expires an open feeder confirmation")
    @MainActor func restoreSetAsideConfirmation() async throws {
        try await withStore { store in
            try await prepareFeeder(store)
            let review = try #require(store.reviewFeeder())
            store.state.setAsideScans = try retainedState([retainedRow]).setAsideScans
            LaneServer.forget()
            await store.startScan(confirmed: review)
            #expect(LaneServer.routes.isEmpty)
        }
    }

    private let inspectionID = String(repeating: "abc1", count: 8)
    private let inspectPath = "/api/failed_scans/inspect"
    private var interruptedPilot: String {
        #"{"name":"stopped","pages":7,"incomplete":1,"missing":1,"unassigned":1,"review_load_id":"\#(inspectionID)"}"#
    }
    private var inspectedPositions: String {
        """
        {"name":"stopped","load_id":"\(inspectionID)","review_only":true,"expected_positions":4,
         "verified_positions":[1,4],"verified_prefix":1,"unassigned":1,"positions":[
          {"position":1,"pages":[
           {"page":1,"status":"verified","files":["page_0001.jpg","page_0001.tif"],"channel":"front"},
           {"page":2,"status":"verified","files":["page_0002.jpg","page_0002.tif"],"channel":"back"}]},
          {"position":2,"pages":[
           {"page":3,"status":"partial","files":["page_0003.part"],"reason":"Unfinished stream."},
           {"page":4,"status":"missing","files":[],"reason":"No numbered file."}]},
          {"position":3,"pages":[
           {"page":5,"status":"failed","files":["page_0005.jpg","page_0005.tif"],"reason":"File changed."},
           {"page":6,"status":"blocked","files":["page_0006.jpg","page_0006.tif"],"reason":"Other page failed."}]},
          {"position":4,"pages":[
           {"page":7,"status":"verified","files":["page_0007.jpg","page_0007.tif"],"channel":"front"},
           {"page":8,"status":"verified","files":["page_0008.jpg","page_0008.tif"],"channel":"back"}]}]}
        """
    }

    @Test("Only a stopped pilot with a valid review ID offers a position check. It cannot be imported or removed.")
    @MainActor func inspectSavedPilotEligibility() async throws {
        try await withStore { store in
            let payload = #"{"library":"/cards","failed_scans":[\#(interruptedPilot),{"name":"legacy","pages":"3"}]}"#
            let snapshot = try JSONDecoder().decode(AppState.self, from: Data(payload.utf8))
            store.state = try JSONDecoder().decode(AppState.self, from: JSONEncoder().encode(snapshot))
            store.connectionStatus = .online
            try #require(store.state.failedScans.count == 2)
            let selected = store.state.failedScans[0], legacy = store.state.failedScans[1]
            #expect(selected.reviewLoadID == inspectionID && store.canInspectSavedPilot(selected))
            #expect(!legacy.canProcessFiles && !legacy.canCheckPositions)
            #expect(!store.canUseSavedScan(selected))
            await store.retryFailedScan(selected)
            await store.retryFailedScan(selected, protectedCards: true)
            await store.deleteFailedScan(selected)
            let source = store.collectionSource
            let ordinary = FailedScan(name: "ordinary", pages: 2, revision: String(repeating: "a", count: 64))
            for unsupported in [
                legacy, ordinary, FailedScan(name: "old", pages: 1, missing: 1),
                FailedScan(name: "unexpected", pages: 2, reviewLoadID: inspectionID),
                FailedScan(name: "invalid", pages: 2, missing: 1, reviewLoadID: inspectionID.uppercased()),
                FailedScan(name: "invalid", pages: 2, missing: 1, reviewLoadID: "short"),
                FailedScan(name: "../other", pages: 1, reviewRequired: true, reviewLoadID: inspectionID),
                FailedScan(name: "conflict", pages: 1, missing: 1, revision: ordinary.revision, reviewLoadID: inspectionID)
            ] {
                store.state.failedScans = [unsupported]
                #expect(!unsupported.canCheckPositions)
                if unsupported.reviewLoadID != nil { #expect(!unsupported.canProcessFiles) }
                _ = await store.inspectSavedPilot(unsupported, source: source)
            }
            store.state.failedScans = [selected, selected]
            _ = await store.inspectSavedPilot(selected, source: source)
            store.state.failedScans = [selected]
            _ = await store.inspectSavedPilot(selected, source: "other library")
            let active = job(10, "Import", lane: "scan", kind: "import")
            store.jobs.scan = try JSONDecoder().decode(JobStatus.self, from: Data(active.utf8))
            _ = await store.inspectSavedPilot(selected, source: source)
            #expect(LaneServer.routes.isEmpty)
        }
    }

    @Test("The position check preserves gaps and verifies file pairs in place without changing either queue")
    @MainActor func inspectSavedPilotPositions() async throws {
        try await withStore { store in
            let scan = try JSONDecoder().decode(FailedScan.self, from: Data(interruptedPilot.utf8))
            store.state = try retainedState([retainedRow])
            store.state.failedScans = [scan]
            store.connectionStatus = .online
            store.protectedFolder = true
            let before = store.state, source = store.collectionSource
            try #require(store.canInspectSavedPilot(scan))
            var posted = LaneServer.delayNext(inspectPath).makeAsyncIterator()
            let operation = Task { await store.inspectSavedPilot(scan, source: source) }
            let reply = try #require(await posted.next())
            #expect(!store.canInspectSavedPilot(scan) && store.inspectingScanID == inspectionID)
            _ = await store.inspectSavedPilot(scan, source: source)
            reply(200, inspectedPositions)
            let report = try #require(await operation.value)
            #expect(report.verifiedPositions == [1, 4] && report.verifiedPrefix == 1)
            #expect(report.unassigned == 1 && report.positions.map(\.position) == [1, 2, 3, 4])
            let pages = report.positions.flatMap(\.pages)
            #expect(pages.map(\.page) == Array(1...8))
            #expect(pages.map(\.status) == [.verified, .verified, .partial, .missing, .failed, .blocked, .verified, .verified])
            #expect(store.state == before && store.jobs.scan == nil && store.inspectingScanID == nil)
            #expect(LaneServer.routes == ["POST \(inspectPath)"] && LaneServer.destinations(for: inspectPath) == ["A"])
            let body = try #require(LaneServer.requests(to: inspectPath).first as? [String: String])
            #expect(body == ["name": "stopped", "load_id": inspectionID])
        }
    }

    @Test("Receipt issues stay visible and do not imply any verified pages")
    @MainActor func inspectSavedPilotIssue() async throws {
        try await withStore { store in
            let scan = FailedScan(name: "stopped", pages: 2, reviewRequired: true, reviewLoadID: inspectionID)
            store.state.library = "/cards"
            store.state.failedScans = [scan]
            store.connectionStatus = .online
            let answer = """
            {"name":"stopped","load_id":"\(inspectionID)","review_only":true,"expected_positions":1,
             "verified_positions":[],"verified_prefix":0,"unassigned":0,"issue":"No scanner receipt.",
             "positions":[{"position":1,"pages":[
              {"page":1,"status":"blocked","files":["page_0001.jpg","page_0001.tif"],"reason":"No scanner receipt."},
              {"page":2,"status":"blocked","files":["page_0002.jpg","page_0002.tif"],"reason":"No scanner receipt."}]}]}
            """
            LaneServer.handler = { _, _, _ in (200, answer) }
            let report = try #require(await store.inspectSavedPilot(scan, source: store.collectionSource))
            #expect(report.issue == "No scanner receipt." && report.verifiedPositions.isEmpty)
            #expect(report.positions.allSatisfy { !$0.verified })
            #expect(!store.canUseSavedScan(scan) && LaneServer.routes == ["POST \(inspectPath)"])
        }
    }

    @Test("A stale, inconsistent or failed file review cannot present partial success")
    @MainActor func inspectSavedPilotFailures() async throws {
        try await withStore { store in
            let scan = try JSONDecoder().decode(FailedScan.self, from: Data(interruptedPilot.utf8))
            store.state = try retainedState([])
            store.state.failedScans = [scan]
            store.connectionStatus = .online
            let source = store.collectionSource
            var answers = [(409, #"{"error":"Changed"}"#), (URLError.networkConnectionLost.rawValue, ""), (200, "{}")]
            let halfPair = inspectedPositions.replacingOccurrences(of: #""status":"blocked""#, with: #""status":"verified""#)
                .replacingOccurrences(of: #""reason":"Other page failed.""#, with: #""channel":"back""#)
            answers.append((200, halfPair))
            for (key, changed) in [
                ("stopped", "another"), (inspectionID, String(repeating: "d", count: 32)),
                (#""review_only":true"#, #""review_only":false"#), (#""review_only":true"#, #""review_only":1"#),
                (#""expected_positions":4"#, #""expected_positions":5"#), ("[1,4]", "[1,2]"),
                (#""verified_prefix":1"#, #""verified_prefix":2"#), (#""position":2"#, #""position":1"#),
                (#""page":4"#, #""page":3"#), ("page_0001.jpg", "page_0002.jpg"), ("front", "back"),
                ("page_0003.part", "page_0003.jpg"), ("partial", "other"),
                (#""unassigned":1"#, #""unassigned":0"#), (#""name":"stopped""#, #""name":"stopped","ok":false"#),
                (#""name":"stopped""#, #""name":"stopped","issue":"Missing receipt.""#)
            ] {
                let altered = inspectedPositions.replacingOccurrences(of: key, with: changed)
                try #require(altered != inspectedPositions)
                answers.append((200, altered))
            }
            for (status, answer) in answers {
                LaneServer.forget()
                LaneServer.handler = { _, _, _ in (status, answer) }
                let report = await store.inspectSavedPilot(scan, source: source)
                #expect(report == nil && store.inspectingScanID == nil)
                #expect(LaneServer.routes == ["POST \(inspectPath)"])
            }
            for changeSource in [false, true] {
                store.state.failedScans = [scan]
                try #require(store.canInspectSavedPilot(scan))
                var posted = LaneServer.delayNext(inspectPath).makeAsyncIterator()
                let operation = Task { await store.inspectSavedPilot(scan, source: source) }
                let reply = try #require(await posted.next())
                if changeSource { store.state.home = nil }
                else { store.state.failedScans[0].reviewLoadID = String(repeating: "d", count: 32) }
                reply(200, inspectedPositions)
                #expect(await operation.value == nil)
                #expect(store.inspectingScanID == nil)
            }
        }
    }

    private let comparePath = "/api/failed_scans/compare"
    private let recoverPath = "/api/failed_scans/recover"
    private var shortPilot: FailedScan {
        FailedScan(name: "stopped", pages: 4, incomplete: 1, missing: 2, reviewLoadID: inspectionID)
    }
    private var shortInspection: String {
        """
        {"name":"stopped","load_id":"\(inspectionID)","review_only":true,"expected_positions":3,
         "verified_positions":[1],"verified_prefix":1,"unassigned":0,"positions":[
          {"position":1,"pages":[
           {"page":1,"status":"verified","files":["page_0001.jpg","page_0001.tif"],"channel":"front"},
           {"page":2,"status":"verified","files":["page_0002.jpg","page_0002.tif"],"channel":"back"}]},
          {"position":2,"pages":[
           {"page":3,"status":"blocked","files":["page_0003.jpg","page_0003.tif"],"reason":"Stopped."},
           {"page":4,"status":"partial","files":["page_0004.part"],"reason":"Stopped."}]},
          {"position":3,"pages":[
           {"page":5,"status":"missing","files":[],"reason":"Absent."},
           {"page":6,"status":"missing","files":[],"reason":"Absent."}]}]}
        """
    }

    private func comparisonReply() throws -> String {
        let context = try #require(CGContext(data: nil, width: 30, height: 40, bitsPerComponent: 8,
            bytesPerRow: 120, space: CGColorSpaceCreateDeviceRGB(), bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue))
        let data = NSMutableData()
        let dest = try #require(CGImageDestinationCreateWithData(data, UTType.jpeg.identifier as CFString, 1, nil))
        CGImageDestinationAddImage(dest, try #require(context.makeImage()), nil)
        try #require(CGImageDestinationFinalize(dest))
        let jpeg = "data:image/jpeg;base64," + (data as Data).base64EncodedString()
        return """
        {"name":"stopped","load_id":"\(inspectionID)","review_only":true,"expected_positions":3,
         "published":false,"source_revision":"\(retainedRevision)","positions":[
          {"position":1,"status":"pair","pages":[{"page":1,"preview":"\(jpeg)"},{"page":2,"preview":"\(jpeg)"}]},
          {"position":2,"status":"partial","pages":[]},{"position":3,"status":"missing","pages":[]}]}
        """
    }

    @MainActor private func checkShortPilot(_ store: AppStore, reply: String) async throws -> SavedPilotInspection {
        store.state = try retainedState([])
        store.state.failedScans = [shortPilot]
        store.connectionStatus = .online
        LaneServer.handler = { method, path, _ in
            switch (method, path) {
            case ("POST", inspectPath): return (200, shortInspection)
            case ("POST", comparePath): return (200, reply)
            default: return (404, "{}")
            }
        }
        return try #require(await store.inspectSavedPilot(shortPilot, source: store.collectionSource))
    }

    @Test("A recovery conflict preserves the file inventory without offering comparison or an import")
    @MainActor func inspectSavedPilotRecoveryIssue() async throws {
        try await withStore { store in
            store.state = try retainedState([])
            store.state.failedScans = [shortPilot]
            store.connectionStatus = .online
            let before = store.state
            let reason = "These pages overlap an earlier import or recovery. Check the original load and catalogue."
            let answer = shortInspection.replacingOccurrences(of: #""unassigned":0"#,
                with: #""unassigned":0,"recovery_issue":"\#(reason)""#)
            LaneServer.handler = { _, _, _ in (200, answer) }
            let report = try #require(await store.inspectSavedPilot(shortPilot, source: store.collectionSource))
            #expect(report.issue == nil && report.recoveryIssue == reason)
            #expect(report.verifiedPositions == [1] && report.verifiedPrefix == 1 && report.expectedPositions == 3)
            #expect(report.positions.flatMap(\.pages).map(\.status) == [.verified, .verified, .blocked, .partial, .missing, .missing])
            #expect(!store.canCompareSavedPilot(report))
            #expect(await store.compareSavedPilot(report) == nil)
            #expect(store.state == before && store.jobs.scan == nil)
            #expect(LaneServer.routes == ["POST \(inspectPath)"])
            for bad in ["false", "null", #""  ""#] {
                let malformed = answer.replacingOccurrences(of: "\"\(reason)\"", with: bad)
                #expect(throws: Error.self) {
                    _ = try JSONDecoder().decode(SavedPilotInspection.self, from: Data(malformed.utf8))
                }
            }
        }
    }

    @Test("Choose a front explicitly, rotate original pages and account for every position before one import")
    @MainActor func recoverSavedPilotPairs() async throws {
        try await withStore { store in
            let report = try await checkShortPilot(store, reply: comparisonReply())
            try #require(store.canCompareSavedPilot(report))
            var draft = try #require(await store.compareSavedPilot(report))
            #expect(!store.canCompareSavedPilot(report))
            #expect(draft.positions[0].frontPage == nil && draft.positions[0].pages.map(\.rotation) == [0, 0])
            #expect(draft.positions[0].pages.first?.image.width == 30)
            for n in 1...3 { draft.confirm(true, at: n) }
            #expect(!draft.positions[0].confirmed && !draft.canAdd)
            await store.addSavedPairs(draft, for: report)
            #expect(LaneServer.routes == ["POST \(inspectPath)", "POST \(comparePath)"])
            #expect(LaneServer.destinations(for: comparePath) == ["A"])
            let selection = try #require(LaneServer.requests(to: comparePath).first as? [String: String])
            #expect(selection == ["name": "stopped", "load_id": inspectionID])
            draft.setFront(3, at: 1)
            #expect(draft.positions[0].frontPage == nil)
            draft.setFront(1, at: 1)
            draft.confirm(true, at: 1)
            draft.rotate(1, at: 1)
            #expect(!draft.canAdd)
            for _ in 0..<3 { draft.rotate(2, at: 1) }
            draft.confirm(true, at: 1)
            draft.setFront(2, at: 1)
            #expect(!draft.canAdd)
            draft.confirm(true, at: 1)
            for n in 2...3 {
                draft.confirm(false, at: n)
                #expect(!store.canAddSavedPairs(draft, for: report))
                draft.confirm(true, at: n)
            }
            try #require(store.canAddSavedPairs(draft, for: report))
            var pending = LaneServer.delayNext(recoverPath).makeAsyncIterator()
            let operation = Task { await store.addSavedPairs(draft, for: report) }
            let reply = try #require(await pending.next())
            #expect(store.isScanLaneBusy && !store.canAddSavedPairs(draft, for: report))
            await store.addSavedPairs(draft, for: report)
            reply(200, job(61, "Add saved pairs", lane: "scan", kind: "import", recoveryID: inspectionID))
            await operation.value
            #expect(store.jobs.scan?.number == 61 && store.jobs.scan?.kind == "import")
            #expect(store.jobs.scan?.recoveryID == inspectionID)
            #expect(LaneServer.destinations(for: recoverPath) == ["A"])
            let body = try #require(LaneServer.requests(to: recoverPath).first)
            let expected = """
            {"name":"stopped","load_id":"\(inspectionID)","decision":{"version":1,"load_id":"\(inspectionID)",
             "source_revision":"\(retainedRevision)","expected_positions":3,"reconciled":true,"positions":[
              {"position":1,"status":"pair","reconciled":true,"loose_card":true,"no_prior_association":true,
               "identity_matches":true,"front_page":2,"front_rotation":270,"back_rotation":90},
              {"position":2,"status":"partial","reconciled":true,"loose_card":true,"no_prior_association":true},
              {"position":3,"status":"missing","reconciled":true,"loose_card":true,"no_prior_association":true}]},
             "add_pairs":true}
            """
            let wanted = try #require(JSONSerialization.jsonObject(with: Data(expected.utf8)) as? [String: Any])
            #expect(NSDictionary(dictionary: body).isEqual(to: wanted))
            #expect(LaneServer.routes == ["POST \(inspectPath)", "POST \(comparePath)", "POST \(recoverPath)"])
        }
    }

    @Test("Reject failures, gaps, protection, pending checks, mixed responses, unreadable images and wrong ordinals")
    @MainActor func recoverSavedPilotFailures() async throws {
        try await withStore { store in
            let valid = try comparisonReply()
            let published = """
            {"name":"stopped","load_id":"\(inspectionID)","review_only":true,"expected_positions":3,
             "published":true,"card_ids":["box-0001"],"complete_positions":1}
            """
            for (from, to) in [
                ("blocked", "failed"), (#""unassigned":0"#, #""unassigned":1"#),
                (#""page":6,"status":"missing""#, #""page":6,"status":"partial""#)
            ] {
                let altered = shortInspection.replacingOccurrences(of: from, with: to)
                let report = try JSONDecoder().decode(SavedPilotInspection.self, from: Data(altered.utf8))
                #expect(report.comparisonStatuses == nil)
            }
            for condition in 0..<4 {
                let report = try await checkShortPilot(store, reply: valid)
                switch condition {
                case 0: store.protectedFolder = true
                case 1: store.state.failedScans[0].protectedCards = true
                case 2: store.pendingFeederChecks.insert(store.collectionSource)
                default: store.state.home = nil
                }
                #expect(!store.canCompareSavedPilot(report))
                #expect(await store.compareSavedPilot(report) == nil)
                store.protectedFolder = false
                store.pendingFeederChecks = []
            }
            #expect(LaneServer.requests(to: comparePath).isEmpty)
            var replies = [published.replacingOccurrences(of: #""complete_positions":1"#, with: #""complete_positions":2"#)]
            for answer in [valid, published] {
                replies.append(answer.replacingOccurrences(of: #""review_only":true"#,
                    with: #""review_only":true,"recovery_issue":"Already claimed.""#))
            }
            for (from, to) in [
                ("stopped", "wrong"), (inspectionID, retainedID), (retainedRevision, "short"),
                (#""review_only":true"#, #""review_only":false"#), (#""expected_positions":3"#, #""expected_positions":4"#),
                (#""published":false"#, #""published":true"#), (#""published":false"#, #""published":false,"ok":false"#),
                (#""published":false"#, #""published":false,"protected":true"#),
                (#""published":false"#, #""published":false,"unassigned":1"#),
                (#""position":3"#, #""position":2"#), (#""page":1"#, #""page":2"#), ("partial", "missing"),
                ("data:image/jpeg;base64,", "file://"), ("data:image/jpeg;base64,", "data:image/jpeg;base64,!!!!")
            ] {
                try #require(valid.contains(from))
                replies.append(valid.replacingOccurrences(of: from, with: to))
            }
            for reply in replies {
                let report = try await checkShortPilot(store, reply: reply)
                #expect(await store.compareSavedPilot(report) == nil)
                #expect(store.inspectingScanID == nil && !store.canCompareSavedPilot(report))
            }
            let report = try await checkShortPilot(store, reply: published)
            let done = try #require(await store.compareSavedPilot(report))
            #expect(done.addedIDs == ["box-0001"] && !done.canAdd)
            await store.addSavedPairs(done, for: report)
            #expect(LaneServer.requests(to: recoverPath).isEmpty)
        }
    }

    @Test("A dismissed or changed review and a lost acknowledgement cannot submit again")
    @MainActor func recoverSavedPilotStale() async throws {
        try await withStore { store in
            let valid = try comparisonReply()
            let first = try await checkShortPilot(store, reply: valid)
            var pending = LaneServer.delayNext(comparePath).makeAsyncIterator()
            let operation = Task { await store.compareSavedPilot(first) }
            let reply = try #require(await pending.next())
            #expect(await store.compareSavedPilot(first) == nil)
            store.endSavedPilotReview(first)
            reply(200, valid)
            #expect(await operation.value == nil)
            for condition in 0..<9 {
                let report = try await checkShortPilot(store, reply: valid)
                var draft = try #require(await store.compareSavedPilot(report))
                draft.setFront(2, at: 1)
                for position in 1...3 { draft.confirm(true, at: position) }
                try #require(store.canAddSavedPairs(draft, for: report))
                switch condition {
                case 0:
                    store.connectionStatus = .offline("Offline")
                    store.connectionStatus = .online
                case 1:
                    store.state.failedScans = []
                    store.state.failedScans = [shortPilot]
                case 2:
                    store.state.home = nil
                    store.state = try retainedState([])
                    store.state.failedScans = [shortPilot]
                case 3: store.jobs.feederRevision = "changed"
                case 4: LaneServer.handler = { _, _, _ in (URLError.networkConnectionLost.rawValue, "") }
                case 5: LaneServer.handler = { _, _, _ in (200, job(61, "Wrong job", lane: "scan", kind: "scan")) }
                case 6: LaneServer.handler = { _, _, _ in (200, job(61, "Other import", lane: "scan", kind: "import")) }
                case 7:
                    let another = job(61, "Other load", lane: "scan", kind: "import", recoveryID: retainedID)
                    LaneServer.handler = { _, _, _ in (200, another) }
                default:
                    let rejected = #"{"ok":false,"number":61,"lane":"scan","kind":"import","state":"running"}"#
                    LaneServer.handler = { _, _, _ in (200, rejected) }
                }
                await store.addSavedPairs(draft, for: report)
                await store.addSavedPairs(draft, for: report)
                #expect(!store.isScanLaneBusy && !store.canAddSavedPairs(draft, for: report))
                #expect(store.jobs.scan == nil)
                #expect(LaneServer.requests(to: recoverPath).count == max(0, condition - 3))
            }
            #expect(LaneServer.routes.allSatisfy { ["POST \(inspectPath)", "POST \(comparePath)", "POST \(recoverPath)"].contains($0) })
        }
    }

    @Test("Replacing only the review ID invalidates a pending feeder confirmation")
    @MainActor func inspectSavedPilotConfirmation() async throws {
        try await withStore { store in
            try await prepareFeeder(store)
            store.state.failedScans = [try JSONDecoder().decode(FailedScan.self, from: Data(interruptedPilot.utf8))]
            let review = try #require(store.reviewFeeder())
            store.state.failedScans[0].reviewLoadID = String(repeating: "a", count: 32)
            LaneServer.forget()
            await store.startScan(confirmed: review)
            #expect(LaneServer.routes.isEmpty)
        }
    }

    @Test("Losing contact with a running scan only checks status and never implies a hardware retry")
    @MainActor func feederPollDisconnected() async throws {
        try await withStore { store in
            try await prepareFeeder(store)
            let active = job(45, "Scan into box03", lane: "scan", kind: "scan")
            LaneServer.handler = { _, path, _ in
                switch path {
                case "/api/ping": return (200, guardedPing)
                case "/api/scan/v1": return (200, active)
                default: return (URLError.notConnectedToInternet.rawValue, "")
                }
            }
            let pass = try #require(store.reviewFeeder())
            await store.startScan(confirmed: pass)
            for _ in 0..<3 { await store.refreshJobs() }
            let detail = try #require(store.scannerRow?.detail)
            #expect(detail.contains("Checking job status only") && detail.contains("Saved scans"))
            #expect(!detail.contains("trying again") && store.needsFeederCheck && !store.canScan)
            let complete = job(45, "Scan into box03", lane: "scan", kind: "scan", state: "done")
            LaneServer.handler = { _, path, _ in
                switch path {
                case "/api/jobs": return (200, #"{"scan":\#(complete),"work":null}"#)
                case "/api/failed_scans": return (200, "[]")
                default: return (404, "{}")
                }
            }
            await store.checkFeederStatus()
            #expect(!store.pollDisconnected && store.feederCheckComplete && !store.canScan)
            store.acknowledgeFeederCheck()
            #expect(store.canScan && LaneServer.requests(to: "/api/scan/v1").count == 1)
        }
    }

    @Test("The pilot requires a discovered device and separate confirmations, including two passes of ten")
    @MainActor func feederPilot() async throws {
        try await withStore { store in
            try await prepareFeeder(store)
            store.feederProfile = .ff680w
            store.scanSingleSided = true
            store.scanFullArea = true
            store.scanFlip = true
            #expect(store.ff680wPilotAvailable && store.pilotScanners.count == 2)
            #expect(store.nextScanResolution == 600 && store.canTakeCardsIn)
            for device in ["", "other:flatbed", "epsonds:net:missing", "epsonds:libusb:"] {
                store.pilotDevice = device
                #expect(!store.canScan && store.reviewFeeder() == nil)
            }
            store.pilotDevice = "epsonds:net:pretend"
            for count in [-1, 0, 2, 6, 9, 11, 20] {
                store.pilotCards = count
                #expect(!store.canScan)
            }
            let counts = [1, 3, 4, 5, 10, 10]
            for count in counts {
                store.pilotCards = count
                let pass = try #require(store.reviewFeeder())
                #expect(pass.message.contains("Exactly \(Activity.cards(count))"))
                await store.startScan(confirmed: pass)
                await store.startScan(confirmed: pass)
            }
            let posts = LaneServer.requests(to: "/api/scan/ff680w/v1")
            #expect(posts.compactMap { $0["pilot_cards"] as? Int } == counts)
            #expect(Set(posts.compactMap { ($0["request_id"] as? String).flatMap(UUID.init(uuidString:)) }).count == counts.count)
            for post in posts {
                #expect(post["device"] as? String == "epsonds:net:pretend" && post["batch"] as? String == "box03")
                #expect(post["resolution"] as? Int == 600 && post["flip"] as? Bool == true)
                #expect(post["full_area"] as? Bool == false && post["single_sided"] as? Bool == false)
                #expect(post["loose_confirmed"] as? Bool == true && post["check_before_add"] as? Bool == true)
            }
            #expect(LaneServer.requests(to: "/api/scan/v1").isEmpty)
            #expect(store.scanSingleSided && store.scanFullArea && store.scanResolution == 300)
        }
    }

    @Test("Both untargeted Second look actions confirm exactly one card in the pilot")
    @MainActor func feederUntargetedSecondLook() async throws {
        try await withStore { store in
            try await prepareFeeder(store)
            store.feederProfile = .ff680w
            store.pilotDevice = "epsonds:net:pretend"
            store.pilotCards = 10
            let closer = try #require(store.reviewFeeder(.closerLook))
            #expect(closer.message.contains("Exactly 1 card is loaded"))
            await store.startCloserLookScan(confirmed: closer)
            store.scanSecondLook = true
            let stack = try #require(store.reviewFeeder())
            #expect(stack.message.contains("Exactly 1 card is loaded"))
            await store.startScan(confirmed: stack)
            let api = try #require(store.client)
            do {
                _ = try await api.startScan(profile: .ff680w, batch: "box03", resolution: 600, device: store.pilotDevice,
                    fullArea: false, flip: false, singleSided: false, secondLook: true,
                    requestID: UUID(), pilotCards: 3, rescanRevision: "review-v1")
                Issue.record("A multi-card Second look reached the pilot endpoint")
            } catch APIError.httpError(412, _) {}
            let posts = LaneServer.requests(to: "/api/scan/ff680w/v1")
            #expect(posts.count == 2)
            #expect(posts.allSatisfy { $0["pilot_cards"] as? Int == 1 && $0["second_look"] as? Bool == true })
            #expect(posts.allSatisfy { $0["rescan_revision"] as? String == "review-v1" })
            #expect(posts.first?["closer_ids"] as? [String] == ["box03-0001"] && posts.last?["closer_ids"] == nil)
            #expect(store.pilotCards == 10)
        }
    }

    @Test("The client rejects unconfirmed or malformed requests before either feeder endpoint")
    @MainActor func feederWireValidation() async throws {
        try await withStore { store in
            try await prepareFeeder(store)
            let api = try #require(store.client)
            func send(_ profile: FeederProfile, _ device: String?, _ count: Int?, confirmed: Bool = true) async throws {
                _ = try await api.startScan(profile: profile, batch: "box03", resolution: 300, device: device,
                    fullArea: true, flip: true, singleSided: true, secondLook: false,
                    requestID: confirmed ? UUID() : nil, pilotCards: count)
            }
            let valid = "epsonds:libusb:001:002"
            for count in [nil, 1] {
                do {
                    try await send(count == nil ? .standard : .ff680w, valid, count, confirmed: false)
                    Issue.record("A scan was submitted without a confirmed pass")
                } catch APIError.httpError(412, _) {}
            }
            for device in [nil, "", "epsonds:net:", "epsonds:usb:1", "epsonds:net:a b", "epsonds:libusb:1\n"] {
                do {
                    try await send(.ff680w, device, 1)
                    Issue.record("A pilot request used an invalid or automatic device")
                } catch APIError.httpError(412, _) {}
            }
            for device in [nil, "", " ", "automatic\n"] {
                do {
                    try await send(.standard, device, nil)
                    Issue.record("A standard pass omitted its reviewed scanner")
                } catch APIError.httpError(412, _) {}
            }
            for (profile, cards) in [(FeederProfile.ff680w, nil), (.standard, 1)] {
                do {
                    try await send(profile, valid, cards)
                    Issue.record("A card count selected a different endpoint")
                } catch APIError.httpError(412, _) {}
            }
            do {
                try await send(.ff680w, valid, 20)
                Issue.record("A 20-card pass was submitted")
            } catch APIError.httpError(412, _) {}
            #expect(LaneServer.requests(to: "/api/scan/v1").isEmpty && LaneServer.requests(to: "/api/scan/ff680w/v1").isEmpty)
            try await send(.ff680w, valid, 3)
            let body = try #require(LaneServer.requests(to: "/api/scan/ff680w/v1").first)
            #expect(body["resolution"] as? Int == 600 && body["pilot_cards"] as? Int == 3)
            #expect(body["single_sided"] as? Bool == false && body["full_area"] as? Bool == false)
        }
    }

    @Test("A standard physical rescan confirms one duplex pair and cannot switch feeder endpoints")
    @MainActor func feederStandardTarget() async throws {
        try await withStore { store in
            try await prepareFeeder(store)
            store.pilotDevice = "epsonds:net:pretend"
            store.pilotCards = 10
            var card = try #require(store.state.cards.first)
            card.scannedAt = "physical-copy"
            card.cardCode = "the-print"
            store.state.cards[0] = card
            store.prepareRescan(for: card)
            let target = try #require(store.preparedTarget)
            let api = try #require(store.client)
            for (single, second) in [(true, true), (false, false)] {
                do {
                    _ = try await api.startScan(profile: .standard, batch: card.batch, resolution: 600,
                        device: store.pilotDevice, fullArea: false, flip: false, singleSided: single,
                        secondLook: second, target: target, requestID: UUID())
                    Issue.record("A targeted pass omitted its back or Second look")
                } catch APIError.httpError(412, _) {}
            }
            let first = try #require(store.reviewFeeder())
            #expect(first.title.contains("standard rescan") && first.message.contains("Exactly 1 card is loaded"))
            #expect(first.message.contains(card.cardId) && first.message.contains("Both sides"))
            store.scanSecondLook = false
            store.prepareRescan(for: card)
            await store.startScan(confirmed: first)
            let standard = try #require(store.reviewFeeder())
            store.feederProfile = .ff680w
            await store.startScan(confirmed: standard)
            let pilot = try #require(store.reviewFeeder())
            var ping = LaneServer.delayNext("/api/ping").makeAsyncIterator()
            let sending = Task { await store.startScan(confirmed: pilot) }
            let reply = try #require(await ping.next())
            store.feederProfile = .standard
            reply(200, guardedPing)
            await sending.value
            #expect(LaneServer.requests(to: "/api/scan/v1").isEmpty && LaneServer.requests(to: "/api/scan/ff680w/v1").isEmpty)
            #expect(store.preparedTarget == target && !store.needsFeederCheck)
            let confirmed = try #require(store.reviewFeeder())
            await store.startScan(confirmed: confirmed)
            let requests = LaneServer.requests(to: "/api/scan/v1")
            let body = try #require(requests.first)
            #expect(requests.count == 1 && LaneServer.requests(to: "/api/scan/ff680w/v1").isEmpty)
            #expect(body["single_sided"] as? Bool == false && body["second_look"] as? Bool == true)
            #expect(body["rescan_target"] as? String == target.cardID && body["rescan_stamp"] as? String == target.stamp)
            #expect(body["rescan_code"] as? String == target.code && body["device"] as? String == store.pilotDevice)
            #expect(body["pilot_cards"] == nil && body["resolution"] as? Int == 600 && store.pilotCards == 10)
        }
    }

    @Test("Folder confirmation cannot acquire another target before or during preflight")
    @MainActor func photoDraftFolder() async throws {
        try await withStore { store in
            store.state = try JSONDecoder().decode(AppState.self, from: Data(state(jobs: nil, queue: nil).utf8))
            store.connectionStatus = .online
            store.scanBatch = "box03"
            let initial = store.folderDraft
            let first = try #require(store.state.cards.first)
            LaneServer.handler = { _, _, _ in (200, #"{"ok":true,"library":"/other"}"#) }
            do {
                try await store.startImportFolder("/server/folder", draft: initial, singleSided: false)
                Issue.record("An ordinary folder was sent to a replacement library")
            } catch APIError.httpError(412, _) {}
            store.prepareRescan(for: first)
            do {
                try await store.startImportFolder("/server/folder", draft: initial, singleSided: false)
                Issue.record("A prepared rescan superseded an ordinary folder confirmation")
            } catch APIError.httpError(412, _) {}
            let draft = store.folderDraft
            var ping = LaneServer.delayNext("/api/ping").makeAsyncIterator()
            let sending = Task { try await store.startImportFolder("/server/folder", draft: draft, singleSided: false) }
            let reply = try #require(await ping.next())
            store.state.cards[0].scannedAt = "different-copy"
            reply(200, guardedPing)
            do {
                _ = try await sending.value
                Issue.record("A replaced copy received a pending import")
            } catch APIError.httpError(412, _) {}
            #expect(!store.isPreparingFolder && store.preparedTarget == draft.target)
            #expect(LaneServer.requests(to: "/api/import").isEmpty && LaneServer.requests(to: "/api/upload").isEmpty)
            #expect(LaneServer.requests(to: "/api/scanners/v1").isEmpty && LaneServer.requests(to: "/api/scan/v1").isEmpty)
        }
    }

    @Test("A selected protected folder keeps both sides when another window changes settings")
    @MainActor func photoDraftLocalFolder() async throws {
        try await withStore { store in
            let folder = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
            try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
            defer {
                store.stopUploads()
                try? FileManager.default.removeItem(at: folder)
            }
            let page = try #require(Data(base64Encoded:
                "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="))
            let paths = ["Scan1.png", "Scan1_b.png"].map { folder.appendingPathComponent($0) }
            for path in paths { try page.write(to: path) }
            let card = Card(cardId: "A", batch: "Box", scannedAt: "original")
            store.state.library = "/cards"
            store.state.cards = [card]
            store.connectionStatus = .offline("Test")
            store.scanBatch = card.batch
            store.protectedFolder = true
            let draft = store.folderDraft
            store.protectedFolder = false
            do {
                try await store.startImportFolder(folder.path, draft: draft, singleSided: false)
                Issue.record("A checked folder lost protection before confirmation")
            } catch APIError.httpError(412, _) {}
            store.protectedFolder = true
            do {
                try await store.startImportFolder(folder.path, draft: draft, singleSided: false) { photos, second, target in
                    #expect(photos.count == 1 && photos.first?.back != nil && !second && target == nil)
                    store.prepareRescan(for: card)
                    return photos
                }
                Issue.record("A protected folder became a rescan during review")
            } catch APIError.httpError(412, _) {}
            #expect(store.preparedTarget?.cardID == card.cardId && !store.isPreparingFolder)
            #expect(await store.uploadQueue.captures().isEmpty)
            for path in paths { #expect(try Data(contentsOf: path) == page) }
            store.scanSecondLook = false
            #expect(try await store.startImportFolder(folder.path, draft: draft, singleSided: false))
            store.stopUploads()
            let saved = try #require(store.waitingCaptures.first)
            #expect(saved.cards.count == 1 && saved.cards.first?.back != nil && saved.scanPairing == .named)
            #expect(saved.protectedCards == true && !saved.secondLook && saved.rescanTarget == nil)
            #expect(saved.destination == draft.destination && LaneServer.tokensSeen.isEmpty)
        }
    }

    @Test("A stale capability, changed pass, lost device or missing pilot endpoint never falls back")
    @MainActor func feederPilotRefusal() async throws {
        try await withStore { store in
            try await prepareFeeder(store)
            store.feederProfile = .ff680w
            store.pilotDevice = "epsonds:libusb:001:002"
            let first = try #require(store.reviewFeeder())
            var ping = LaneServer.delayNext("/api/ping").makeAsyncIterator()
            let sending = Task { await store.startScan(confirmed: first) }
            let answer = try #require(await ping.next())
            #expect(store.isSubmittingFeeder && !store.canScan && !store.canTakeCardsIn)
            store.pilotCards = 5
            answer(200, guardedPing)
            await sending.value
            #expect(!store.isSubmittingFeeder)
            for flag in ["false", "null", #""true""#, "1"] {
                let value = guardedPing.replacingOccurrences(of: #""ff680w_pilot":true"#, with: #""ff680w_pilot":\#(flag)"#)
                LaneServer.handler = { _, _, _ in (200, value) }
                let review = try #require(store.reviewFeeder())
                await store.startScan(confirmed: review)
            }
            #expect(LaneServer.requests(to: "/api/scan/ff680w/v1").isEmpty)
            LaneServer.handler = { _, path, _ in
                switch path {
                case "/api/ping": return (200, guardedPing)
                case "/api/jobs": return (200, #"{"scan":null,"work":null}"#)
                case "/api/failed_scans": return (200, "[]")
                default: return (404, "{}")
                }
            }
            let failed = try #require(store.reviewFeeder())
            await store.startScan(confirmed: failed)
            await store.startScan(confirmed: failed)
            #expect(LaneServer.requests(to: "/api/scan/ff680w/v1").count == 1)
            #expect(store.needsFeederCheck)
            await store.checkFeederStatus()
            store.acknowledgeFeederCheck()
            await store.loadScanners(notify: false)
            #expect(store.feederProfile == .ff680w && !store.canScan && store.pilotDevice.isEmpty)
            #expect(LaneServer.requests(to: "/api/scan/v1").isEmpty)
        }
    }

    @Test("Prepared and guided passes use one card, both sides and the exact current target")
    @MainActor func feederDirectedPass() async throws {
        try await withStore { store in
            try await prepareFeeder(store)
            store.feederProfile = .ff680w
            store.pilotDevice = "epsonds:libusb:001:002"
            store.pilotCards = 10
            store.scanSingleSided = true
            var card = try #require(store.state.cards.first)
            card.scannedAt = "first-copy"
            card.cardCode = "1975_310"
            store.state.cards[0] = card
            store.prepareRescan(for: card)
            let prepared = try #require(store.reviewFeeder())
            #expect(prepared.message.contains("Exactly 1 card is loaded"))
            #expect(!store.canReviewFeeder(.closerLook))
            await store.startScan(confirmed: prepared)
            #expect(store.preparedTarget == nil && store.scanSingleSided && store.pilotCards == 10)
            store.scanBatch = "box04"
            let session = """
            {"step":"once","version":"v1","total":1,"done":0,"accepted":0,"aside":0,"skipped":0,"retries":0,
             "outcomes":[],"current":{"card_id":"box03-0001","phase":"ready","feeder_allowed":true,"reason":"Corner","message":"Both sides",
             "old_front":"2","old_back":"","locations":[]}}
            """
            store.state.rescanSession = try JSONDecoder().decode(RescanSession.self, from: Data(session.utf8))
            let target = RescanTarget(card, library: store.state.library, step: "once")
            let guided = try #require(store.reviewFeeder(.guided(target)))
            try await store.scanSessionCard(card, step: "once", confirmed: guided)
            #expect(store.scanBatch == "box04" && store.scanSingleSided && !store.scanSecondLook)
            let stale = try #require(store.reviewFeeder(.guided(target)))
            store.state.rescanSession = nil
            do {
                try await store.scanSessionCard(card, step: "once", confirmed: stale)
                Issue.record("An expired guided pass was submitted")
            } catch APIError.httpError(409, _) {}
            let posts = LaneServer.requests(to: "/api/scan/ff680w/v1")
            #expect(posts.count == 2 && LaneServer.requests(to: "/api/scan/v1").isEmpty)
            #expect(posts.first?["rescan_step"] == nil && posts.last?["rescan_step"] as? String == "once")
            for post in posts {
                #expect(post["rescan_revision"] as? String == "review-v1" && post["closer_ids"] == nil)
                #expect(post["pilot_cards"] as? Int == 1 && post["device"] as? String == store.pilotDevice)
                #expect(post["second_look"] as? Bool == true && post["single_sided"] as? Bool == false)
                #expect(post["rescan_target"] as? String == card.cardId && post["batch"] as? String == card.batch)
                #expect(post["rescan_stamp"] as? String == card.scannedAt && post["rescan_code"] as? String == card.cardCode)
            }
        }
    }

    @Test("FF-680W pilot confirmation copy states the exact profile and warnings without altering standard passes or guards")
    @MainActor func feederPilotConfirmationCopy() async throws {
        try await withStore { store in
            try await prepareFeeder(store)
            #expect(FeederProfile.pilotCounts == [1, 3, 4, 5, 10])

            let standard = try #require(store.reviewFeeder())
            #expect(standard.title == "Confirm standard feeder pass")
            #expect(standard.message.contains("300 dpi · Both sides"))
            #expect(!standard.message.contains("JPEG quality 100"))
            #expect(!standard.message.contains("Overscan + paper end"))
            #expect(!standard.message.contains(FeederReview.pilotWarning))
            #expect(!standard.message.contains(FeederReview.pilotStackSafetyNote))

            store.scanFullArea = true
            store.scanSingleSided = true
            let standardOverrides = try #require(store.reviewFeeder())
            #expect(standardOverrides.message.contains("300 dpi · Fronts only · Full area"))
            #expect(!standardOverrides.message.contains("JPEG quality 100"))
            store.scanFullArea = false
            store.scanSingleSided = false

            store.feederProfile = .ff680w
            store.pilotDevice = "epsonds:libusb:001:002"
            store.pilotCards = 1
            let singlePilot = try #require(store.reviewFeeder())
            #expect(singlePilot.title == "Confirm FF-680W pilot · 1 card")
            #expect(singlePilot.message.contains("Exactly 1 card is loaded."))
            #expect(singlePilot.message.contains(FeederReview.pilotProfileSummary))
            #expect(singlePilot.message.contains(FeederReview.pilotWarning))
            #expect(singlePilot.message.contains(FeederReview.pilotStackSafetyNote))
            #expect(singlePilot.message.contains(FeederReview.safetyNote))
            #expect(!singlePilot.message.localizedCaseInsensitiveContains("standard area"))

            store.pilotCards = 5
            store.scanFlip = true
            store.scanFullArea = true
            store.scanSingleSided = true
            let stackPilot = try #require(store.reviewFeeder())
            #expect(stackPilot.title == "Confirm FF-680W pilot · 5 cards")
            #expect(stackPilot.message.contains("Exactly 5 cards are loaded."))
            #expect(stackPilot.message.contains("\(FeederReview.pilotProfileSummary) · Flip fronts"))
            #expect(stackPilot.message.contains(FeederReview.pilotWarning))
            #expect(stackPilot.message.contains(FeederReview.pilotStackSafetyNote))
            #expect(!stackPilot.message.localizedCaseInsensitiveContains("standard area"))
            #expect(!stackPilot.message.contains("Full area"))
            #expect(!stackPilot.message.contains("Fronts only"))

            let closerPilot = try #require(store.reviewFeeder(.closerLook))
            #expect(closerPilot.title == "Confirm FF-680W pilot · 1 card")
            #expect(closerPilot.message.contains("Exactly 1 card is loaded."))
            #expect(closerPilot.message.contains("\(FeederReview.pilotProfileSummary) · Flip fronts · Second look"))
            #expect(closerPilot.message.contains(FeederReview.pilotWarning))
            #expect(closerPilot.message.contains(FeederReview.pilotStackSafetyNote))

            let card = try #require(store.state.cards.first)
            store.prepareRescan(for: card)
            let rescanPilot = try #require(store.reviewFeeder())
            #expect(rescanPilot.title == "Confirm FF-680W pilot · 1 card")
            #expect(rescanPilot.message.contains("Exactly 1 card is loaded."))
            #expect(rescanPilot.message.contains("\(FeederReview.pilotProfileSummary) · Flip fronts · Second look"))
            #expect(rescanPilot.message.contains(FeederReview.pilotWarning))
            #expect(rescanPilot.message.contains(FeederReview.pilotStackSafetyNote))
            #expect(!rescanPilot.message.localizedCaseInsensitiveContains("standard area"))

            #expect(LaneServer.requests(to: "/api/scan/v1").isEmpty && LaneServer.requests(to: "/api/scan/ff680w/v1").isEmpty)
        }
    }

    @Test("Second look can only send the revision and eligible list the collector reviewed")
    @MainActor func feederReviewedSelection() async throws {
        try await withStore { store in
            try await prepareFeeder(store)
            let first = try #require(store.reviewFeeder(.closerLook))
            store.state.jobs?.revision = "new-card"
            await store.startCloserLookScan(confirmed: first)
            store.state.jobs?.revision = nil
            #expect(store.reviewFeeder(.closerLook) == nil)
            store.state.jobs?.revision = "review-v1"
            store.jobs.revision = "still-newer"
            #expect(store.reviewFeeder(.closerLook) == nil)
            store.jobs.revision = "review-v1"
            for flag in ["false", "null", "1", #""true""#] {
                let value = guardedPing.replacingOccurrences(of: #""reviewed_rescans":true"#, with: #""reviewed_rescans":\#(flag)"#)
                LaneServer.handler = { _, _, _ in (200, value) }
                let pass = try #require(store.reviewFeeder(.closerLook))
                await store.startCloserLookScan(confirmed: pass)
            }
            for i in store.state.cards.indices { store.state.cards[i].closerLook = "" }
            #expect(store.reviewFeeder(.closerLook) == nil)
            #expect(LaneServer.requests(to: "/api/scan/v1").isEmpty && LaneServer.requests(to: "/api/scan/ff680w/v1").isEmpty)
        }
    }

    @Test("A closer-look selection is frozen and the server can veto a ready step")
    @MainActor func feederKeptApartAndVeto() async throws {
        try await withStore { store in
            try await prepareFeeder(store)
            store.state.cards[0].closerLook = "Two corners seen"
            let first = try #require(store.reviewFeeder(.closerLook))
            store.state.cards[0].scannedAt = "different-copy"
            await store.startCloserLookScan(confirmed: first)
            store.state.cards[0].keptApart = "yes"
            let aside = store.state.cards[0]
            #expect(aside.setAside.isEmpty && store.requiresNonFeederCapture(aside))
            #expect(!store.canReviewFeeder(.closerLook))
            store.prepareRescan(for: aside)
            #expect(!store.canScan)
            store.scanSecondLook = false
            store.state.cards[0].keptApart = ""
            store.state.cards[0].feederHold = "In-hand inspection flagged creases."
            let inspected = try JSONDecoder().decode(Card.self, from: JSONEncoder().encode(store.state.cards[0]))
            #expect(inspected.feederHold == "In-hand inspection flagged creases.")
            #expect(store.requiresNonFeederCapture(inspected) && !store.canReviewFeeder(.closerLook))
            store.state.cards[0].feederHold = nil
            let original = store.state.cards[0]
            let target = RescanTarget(original, library: store.state.library, step: "once")
            let data = """
            {"step":"once","version":"v1","total":1,"done":0,"accepted":0,"aside":0,"skipped":0,"retries":0,
             "outcomes":[],"current":{"card_id":"box03-0001","phase":"ready","feeder_allowed":false,
             "reason":"Corner","message":"Use photos.","old_front":"2","old_back":"","locations":[]}}
            """
            store.state.rescanSession = try JSONDecoder().decode(RescanSession.self, from: Data(data.utf8))
            #expect(store.requiresNonFeederCapture(original))
            #expect(!store.canReviewFeeder(.guided(target)) && !store.canReviewFeeder(.closerLook))
            #expect(store.captureConflict(store.captureDraft(sessionTarget: target)) == nil)
            #expect(LaneServer.requests(to: "/api/scan/v1").isEmpty && LaneServer.requests(to: "/api/scan/ff680w/v1").isEmpty)
        }
    }

    @Test("Known protected, valuable and replaced originals cannot be fed, even after opening a review")
    @MainActor func feederExcludedOriginals() async throws {
        try await withStore { store in
            try await prepareFeeder(store)
            let original = try #require(store.state.cards.first)
            store.prepareRescan(for: original)
            let pass = try #require(store.reviewFeeder())
            store.state.cards[0].protection = "manual"
            #expect(!store.canScan && store.reviewFeeder() == nil)
            await store.startScan(confirmed: pass)
            store.state.cards[0] = original
            store.state.cards[0].priceUngraded = "25.00"
            #expect(!store.canScan)
            store.state.cards[0] = original
            store.state.cards[0].gradingStatus = "returned"
            #expect(!store.canScan)
            store.state.cards[0] = original
            store.state.cards[0].scannedAt = "different-copy"
            #expect(!store.canScan)
            store.scanSecondLook = false
            store.state.cards[0].closerLook = "Corner"
            store.state.cards[0].setAside = "Worth grading"
            #expect(!store.canReviewFeeder(.closerLook))
            #expect(LaneServer.requests(to: "/api/scan/v1").isEmpty)
        }
    }

    @Test("Saved file retries require explicit server support to protect cards and never silently drop it")
    @MainActor func protectedSavedScan() async throws {
        try await withStore { store in
            try await prepareFeeder(store)
            let saved = FailedScan(name: "saved", pages: 2, batch: "box03", revision: String(repeating: "a", count: 64))
            let path = "/api/failed_scans/retry/v1"
            store.state.failedScans = [saved]
            for value in ["false", "1", "null", #""true""#, "[]", "{}"] {
                let ping = filePing.replacingOccurrences(of: "{", with: #"{"protected_retries":\#(value),"#)
                LaneServer.handler = { _, _, _ in (200, ping) }
                await store.retryFailedScan(saved, protectedCards: true)
            }
            LaneServer.handler = { _, _, _ in (200, filePing) }
            await store.retryFailedScan(saved, protectedCards: true)
            #expect(LaneServer.requests(to: path).isEmpty)
            let ready = filePing.replacingOccurrences(of: "{", with: #"{"protected_retries":true,"#)
            var gap = saved, held = saved, replaced = saved
            gap.missing = 1
            held.reviewRequired = true
            replaced.revision = String(repeating: "b", count: 64)
            for changed in [[], [gap], [held], [replaced]] {
                store.state.failedScans = [saved]
                var ping = LaneServer.delayNext("/api/ping").makeAsyncIterator()
                let pending = Task { await store.retryFailedScan(saved, protectedCards: true) }
                let answer = try #require(await ping.next())
                store.state.failedScans = changed
                answer(200, ready)
                await pending.value
                #expect(LaneServer.requests(to: path).isEmpty)
            }
            store.state.failedScans = [saved]
            LaneServer.handler = { _, route, _ in
                route == "/api/ping" ? (200, ready) : (200, job(6, "Retry", lane: "scan", kind: "import", state: "done"))
            }
            await store.retryFailedScan(saved, protectedCards: true)
            let request = try #require(LaneServer.requests(to: path).first)
            #expect(LaneServer.requests(to: path).count == 1 && request["protected"] as? Bool == true)
            #expect(request["revision"] as? String == saved.revision)
            #expect(LaneServer.destinations(for: path) == ["A"] && request["check_before_add"] as? Bool == true)
            #expect(request["loose_confirmed"] == nil && request["request_id"] == nil)
            #expect(LaneServer.requests(to: "/api/scan/v1").isEmpty && LaneServer.requests(to: "/api/scan/ff680w/v1").isEmpty)
        }
    }

    @Test("Protected folders stay checked across failure and second looks. Imports, uploads and retries never feed")
    @MainActor func feederIndependentIntake() async throws {
        try await withStore { store in
            try await prepareFeeder(store, ping: filePing)
            let pass = try #require(store.reviewFeeder())
            store.protectedFolder = true
            #expect(store.canImportFolder && !store.canScan)
            await store.startScan(confirmed: pass)
            var held = LaneServer.delayNext("/api/import/v1").makeAsyncIterator()
            let draft = store.folderDraft
            let failed = Task { try await store.startImportFolder("/server/folder", draft: draft, singleSided: false) }
            let reply = try #require(await held.next())
            reply(422, #"{"error":"Missing page"}"#)
            do {
                _ = try await failed.value
                Issue.record("A rejected import was accepted")
            } catch APIError.httpError(422, _) {}
            #expect(store.protectedFolder && store.canImportFolder)
            store.scanSecondLook = true
            #expect(!store.canImportFolder && !store.canScan)
            do {
                try await store.startImportFolder(store.importFolder, draft: store.folderDraft, singleSided: false)
                Issue.record("A protected folder was accepted for a second look")
            } catch APIError.httpError(412, _) {}
            #expect(LaneServer.requests(to: "/api/import/v1").count == 1)
            store.scanSecondLook = false
            try await store.startImportFolder(store.importFolder, draft: store.folderDraft, singleSided: false)
            let imports = LaneServer.requests(to: "/api/import/v1")
            #expect(store.protectedFolder && imports.count == 2)
            #expect(imports.allSatisfy { $0["protected"] as? Bool == true && $0["second_look"] as? Bool == false })
            let api = try #require(store.client)
            _ = try await api.uploadCards(batch: "box03", cards: [CardUploadItem(frontJPEG: Data([1]))], uploadId: "photo")
            let saved = FailedScan(name: "saved", pages: 2, batch: "box03", revision: String(repeating: "a", count: 64))
            store.state.failedScans = [saved]
            await store.retryFailedScan(saved)
            #expect(LaneServer.requests(to: "/api/failed_scans/retry/v1").last?["revision"] as? String == saved.revision)
            _ = try await api.changeSession(.retry, version: "v1")
            for path in ["/api/import/v1", "/api/upload", "/api/failed_scans/retry/v1", "/api/rescans/session"] {
                let request = try #require(LaneServer.requests(to: path).last)
                #expect(request["loose_confirmed"] == nil && request["request_id"] == nil && request["pilot_cards"] == nil)
            }
            #expect(LaneServer.requests(to: "/api/scan/v1").isEmpty && LaneServer.requests(to: "/api/scan/ff680w/v1").isEmpty)
        }
    }

    private static let reviewPing = #"{"ok":true,"app":"card-grading","library_key":"A","device_review_v1":true}"#
    private static let reviewSaved = #"{"card_id":"A1","review_only":true,"confirmed":false,"check_pair":true,"activity_id":"saved"}"#
    private static let readPath = "/api/card/A1/device_read"
    private static let decidePath = "/api/identities/decide"

    private static func crossed() -> DeviceCardReading {
        // A partial OCR result can contain two names but no suggestion, identity or special warning.
        var read = DeviceCardReading(cardNumber: "320", identifyNote: "Only part of the card was read.",
                                     readBy: "Mac", frontRotationCW: 90, backRotationCW: 180)
        read.evidence = FaceEvidence(front: "NOLAN RYAN", back: "PETE ROSE", number: "320", warning: read.identifyNote)
        return read
    }

    @MainActor private func prepareRead(_ store: AppStore, _ result: DeviceCardReading,
                                         pending: Bool = false, ping: String = reviewPing,
                                         reply: String = reviewSaved, status: Int = 200) throws {
        let item = #"{"card_id":"A1","version":"draft-v1","can_read":true,"read":false,"status":"waiting","check_pair":false}"#
        let snapshot = """
        {"library":"/test","cards":[{"card_id":"A1","batch":"one","unread":true,"position":1,
        "second_look":"\(pending ? "yes" : "")","edit_version":"card-v1","device_review_version":"pair-v1","front_file":"f.jpg","back_file":"b.jpg"}],
        "identity_queue":{"confirmed":0,"items":[\(pending ? "" : item)]},
        "home":{"source":{"key":"A","label":"Mac","host":"local","name":"test"},
                "tasks":[],"boxes":[],"batch":"one","recent":[]}}
        """
        store.state = try JSONDecoder().decode(AppState.self, from: Data(snapshot.utf8))
        store.connectionStatus = .online
        store.guideMatcher = GuideMatcher(guide: OfflineGuide(version: "test", sets: []))
        store.deviceReader = { _, _, _, _, _, _, _ in result }
        LaneServer.handler = { _, path, _ in
            switch path {
            case "/image/f.jpg", "/image/b.jpg": return (200, "scan")
            case "/api/state": return (200, snapshot)
            case "/api/ping": return (200, ping)
            case Self.readPath: return (status, reply)
            case "/api/repairs/apply":
                return (200, #"{"activity_id":"change","card_ids":["A1"],"manual":[],"needs_read":[]}"#)
            case Self.decidePath: return (200, #"{"confirmed":false,"price":"","price_note":"","activity_id":"saved"}"#)
            default: return (404, "{}")
            }
        }
    }

    @Test("A missing Tools box never switches the next request to every card")
    @MainActor func missingToolsBox() async throws {
        try await withStore { store in
            let full = state(jobs: #"{"scan":null,"work":null}"#, queue: nil)
            let changed = full.replacingOccurrences(of: "box03", with: "box05")
            store.state = try JSONDecoder().decode(AppState.self, from: Data(full.utf8))
            store.connectionStatus = .online
            store.toolsBatch = "box03"
            LaneServer.handler = { _, path, _ in path == "/api/state" ? (200, changed) : (404, "{}") }
            await store.refresh()
            #expect(store.batches.contains("box05") && !store.batches.contains("box03"))
            #expect(store.toolsBatch == "box03")
            await store.startPrices(redo: false)
            await store.startPrices(redo: true, batch: "box03")
            await store.startIdentify(redo: false)
            await store.startProcess(redo: false)
            await store.startAIGrade(redo: false)
            for path in ["/api/prices", "/api/prices/box", "/api/identify", "/api/process", "/api/ai_grade"] {
                #expect(LaneServer.requests(to: path).isEmpty, "\(path)")
            }
            store.toolsBatch = "box05"
            await store.startPrices(redo: false)
            let selected = LaneServer.requests(to: "/api/prices/box")
            #expect(selected.count == 1 && selected.first?["batch"] as? String == "box05")
            #expect(LaneServer.requests(to: "/api/prices").isEmpty)
            store.toolsBatch = ""
            await store.startPrices(redo: false)
            #expect(LaneServer.requests(to: "/api/prices").count == 1)
        }
    }

    @Test("Tools on-device reading leaves pending comparisons for a directed read")
    @MainActor func toolsSkipPendingPasses() async throws {
        for scope in ["", "one"] {
            try await withStore { store in
                try prepareRead(store, Self.crossed(), pending: true)
                store.startDeviceRead(batch: scope)
                await store.deviceReadTask?.value
                #expect(LaneServer.requests(to: Self.readPath).isEmpty)
                #expect(LaneServer.requests(to: Self.decidePath).isEmpty)
                #expect(store.card(withId: "A1")?.pendingMatch == true)
            }
        }
    }

    @Test("Single, bulk and Identify deliver conflicting evidence without adopting, rotating or grading it")
    @MainActor func deviceReviewDelivery() async throws {
        for way in ["single", "bulk", "identify", "pending"] {
            try await withStore { store in
                try prepareRead(store, Self.crossed(), pending: way == "pending")
                if way == "bulk" { store.startDeviceRead(batch: "one") }
                else if way == "identify" { store.stageDeviceIdentities(cardID: "A1") }
                else { #expect(await store.readCardOnDevice("A1") == false) }
                await store.deviceReadTask?.value
                let posted = LaneServer.requests(to: Self.readPath)
                #expect(posted.count == 1, "\(way)")
                #expect(LaneServer.requests(to: Self.decidePath).isEmpty)
                #expect(LaneServer.requests(to: "/api/card/A1/rotate").isEmpty)
                #expect(LaneServer.requests(to: "/api/card/A1").isEmpty)
                #expect(LaneServer.requests(to: "/api/card/A1/ai_grade").isEmpty)
                #expect(store.imageVersions["A1"] == nil)
                guard let body = posted.first else { return }
                #expect(LaneServer.destinations(for: Self.readPath) == ["A"])
                #expect(body["review_only"] as? Bool == true && body["_version"] as? String == "card-v1")
                #expect(body["version"] as? String == (way == "pending" ? nil : "draft-v1"))
                #expect(body["device_review_version"] as? String == (way == "pending" ? "pair-v1" : nil))
                #expect(body["front_rotation"] as? Int == 90 && body["back_rotation"] as? Int == 180)
                #expect(body["player"] == nil && body["action"] == nil && body["checked_pair"] == nil)
                let reading = try #require(body["reading"] as? [String: Any])
                let proof = try #require(reading["evidence"] as? [String: Any])
                #expect(reading["player"] as? String == "" && proof["number"] as? String == "320")
                #expect(proof["front"] as? String == "NOLAN RYAN" && proof["back"] as? String == "PETE ROSE")
                #expect(proof["warning"] as? String == Self.crossed().identifyNote)
                #expect(store.toastMessage?.lowercased().contains("review") == true)
            }
        }
    }

    @Test("A weak or empty retry cannot stage a blank draft or replace a pair warning")
    @MainActor func deviceReviewRetry() async throws {
        try await withStore { store in
            var empty = DeviceCardReading(identifyNote: "Only part of the card was read.")
            empty.evidence = FaceEvidence(warning: empty.identifyNote)
            try prepareRead(store, empty)
            store.stageDeviceIdentities(cardID: "A1")
            await store.deviceReadTask?.value
            #expect(LaneServer.requests(to: Self.decidePath).isEmpty)
            var clean = DeviceCardReading(confidence: .sure, year: "1975", brand: "Topps", cardNumber: "320", player: "PETE ROSE")
            clean.evidence = FaceEvidence(front: "PETE ROSE", back: "PETE ROSE", number: "320", sure: true)
            try prepareRead(store, clean)
            let held = IdentityItem(cardID: "A1", version: "draft-v2", status: .review, read: true, canRead: true, checkPair: true)
            store.state.identityQueue = IdentityQueue(items: [held], confirmed: 0)
            _ = await store.readCardOnDevice("A1")
            store.startDeviceRead()
            await store.deviceReadTask?.value
            store.stageDeviceIdentities(cardID: "A1")
            await store.deviceReadTask?.value
            #expect(LaneServer.requests(to: Self.readPath).isEmpty && LaneServer.requests(to: Self.decidePath).isEmpty)
        }
    }

    @Test("An older, wrong or failed server cannot turn a dispute into an edit or hide it as a weak retry")
    @MainActor func deviceReviewFailure() async throws {
        let wrong = Self.reviewPing.replacingOccurrences(of: "\"A\"", with: "\"B\"")
        let malformed = Self.reviewPing.replacingOccurrences(of: "true}", with: "1}")
        let failed = Self.reviewPing.replacingOccurrences(of: "\"ok\":true", with: "\"ok\":false")
        let missing = Self.reviewPing.replacingOccurrences(of: ",\"device_review_v1\":true", with: "")
        for ping in [wrong, malformed, failed, missing] {
            try await withStore { store in
                try prepareRead(store, Self.crossed(), ping: ping)
                _ = await store.readCardOnDevice("A1")
                #expect(store.toastMessage != nil && store.unsavedPairReviews["A1"] != nil)
                #expect(store.quickReviewConfirmIssue(for: "A1") != nil)
                #expect(store.cardEditBlockReason(for: "A1", changes: ["player": "TEST"]) != nil)
                let row = try #require(store.labelAndScoreRow(includePaused: false))
                #expect(row.tone == .warn && row.detail.contains("A1") && !row.actions.contains(.runNow))
                store.deviceReader = { _, _, _, _, _, _, _ in
                    DeviceCardReading(confidence: .likely, year: "1975", brand: "Topps", cardNumber: "320", player: "PETE ROSE")
                }
                _ = await store.readCardOnDevice("A1")
                #expect(await store.aiGradeCard("A1") == false)
                await store.startAIGrade(redo: true)
                await store.labelAndScoreNow()
                await store.startIdentify(redo: true)
                for path in [Self.readPath, Self.decidePath, "/api/card/A1", "/api/card/A1/rotate",
                             "/api/card/A1/ai_grade", "/api/ai_grade", "/api/process", "/api/identify"] {
                    #expect(LaneServer.requests(to: path).isEmpty, "\(path)")
                }
                try prepareRead(store, Self.crossed())
                #expect(await store.readCardOnDevice("A1") == false)
                #expect(LaneServer.requests(to: Self.readPath).count == 1)
                #expect(store.unsavedPairReviews.isEmpty)
            }
        }
    }

    @Test("Only an explicit hold on this card counts as saved for review")
    @MainActor func deviceReviewReceipts() async throws {
        let saved = Self.reviewSaved
        for (code, body) in [(404, #"{"error":"Update required"}"#), (409, #"{"error":"Stale scans"}"#), (200, "{}"),
                             (200, saved.replacingOccurrences(of: "A1", with: "A2")),
                             (200, saved.replacingOccurrences(of: "saved", with: "")),
                             (200, saved.replacingOccurrences(of: "false", with: "true")),
                             (200, saved.replacingOccurrences(of: "true", with: "false")),
                             (200, saved.replacingOccurrences(of: "{", with: #"{"error":"Failed","#))] {
            try await withStore { store in
                try prepareRead(store, Self.crossed(), reply: body, status: code)
                store.startDeviceRead()
                await store.deviceReadTask?.value
                #expect(store.unsavedPairReviews["A1"] != nil)
                #expect(store.toastMessage?.contains("A1") == true)
                #expect(LaneServer.requests(to: Self.readPath).count == 1)
                #expect(LaneServer.requests(to: Self.decidePath).isEmpty && LaneServer.requests(to: "/api/card/A1").isEmpty)
            }
        }
    }

    @Test("A hand edit, draft change or cancellation during the capability check stops the review write")
    @MainActor func deviceReviewStale() async throws {
        for change in ["hand", "draft", "cancel"] {
            try await withStore { store in
                try prepareRead(store, Self.crossed())
                var wait = LaneServer.delayNext("/api/ping").makeAsyncIterator()
                store.startDeviceRead()
                let answer = try #require(await wait.next())
                #expect(await store.aiGradeCard("A1") == false)
                switch change {
                case "hand": store.state.cards[0].readBy = "hand"
                case "draft": store.state.identityQueue = nil
                default: store.cancelDeviceRead()
                }
                answer(200, Self.reviewPing)
                await store.deviceReadTask?.value
                #expect(LaneServer.requests(to: Self.readPath).isEmpty && LaneServer.requests(to: Self.decidePath).isEmpty)
                #expect(LaneServer.requests(to: "/api/card/A1/ai_grade").isEmpty)
            }
        }
    }

    @Test("Clean one-sided and team results remain eligible. Ambiguous protected printings go to the waiting draft")
    @MainActor func deviceReviewControls() async throws {
        try await withStore { store in
            var result = DeviceCardReading(confidence: .sure, year: "1971", brand: "Topps", cardNumber: "652",
                                           player: "BRAVES TEAM", team: "Braves")
            result.evidence = FaceEvidence(number: "652", warning: "Check the club heading and printed number before linking team cards.",
                                            sure: true)
            let saved = #"{"card_id":"A1","read_by":"Mac","card_code":"1971-TOPPS-652-TEAM","player":"BRAVES TEAM"}"#
            try prepareRead(store, result, reply: saved)
            #expect(await store.readCardOnDevice("A1"))
            result.evidence = FaceEvidence(back: "BRAVES TEAM", number: "652")
            try prepareRead(store, result, reply: saved)
            store.state.cards[0].frontFile = ""
            #expect(await store.readCardOnDevice("A1"))
            #expect(LaneServer.requests(to: Self.readPath).count == 2 && LaneServer.requests(to: "/api/ping").isEmpty)
            result.confidence = .unreadable
            result.evidence = FaceEvidence(front: "Braves Team", back: "BRAVES TEAM", number: "652")
            result.suggestions = [GuideCandidate(setId: "1971", year: "1971", brand: "TOPPS",
                card: GuideCard(number: "652", player: "BRAVES TEAM"), evidence: GuideEvidence(), score: 1, sizeTwin: false)]
            try prepareRead(store, result)
            store.state.cards[0].protection = "manual"
            #expect(await store.readCardOnDevice("A1") == false)
            let draft = try #require(LaneServer.requests(to: Self.decidePath).first)
            #expect(draft["action"] as? String == "stage" && draft["version"] as? String == "draft-v1")
            #expect(LaneServer.requests(to: Self.readPath).count == 2 && draft["checked_pair"] == nil)
        }
    }

    @Test("A missing card, draft or pending image version cannot authorize a review")
    @MainActor func deviceReviewVersions() async throws {
        for missing in ["card", "draft", "pending"] {
            try await withStore { store in
                try prepareRead(store, Self.crossed(), pending: missing == "pending")
                switch missing {
                case "draft": store.state.identityQueue = nil
                case "pending": store.state.cards[0].deviceReviewVersion = nil
                default: store.state.cards[0].editVersion = nil
                }
                #expect(await store.readCardOnDevice("A1") == false)
                #expect(LaneServer.requests(to: Self.readPath).isEmpty && LaneServer.requests(to: Self.decidePath).isEmpty)
                #expect(store.unsavedPairReviews["A1"] != nil)
            }
        }
    }

    @Test("A shared face only offers a new photo for a resolvable original reference")
    func sharedRepairOwnership() throws {
        let base = """
        {"card_id":"A1","version":"v","front_name":"","back_name":"","number":"","warning":"",
         "place":1,"total":1,"front_rotation":0,"back_rotation":0,"manual":false}
        """
        let decoder = JSONDecoder()
        var scan = try decoder.decode(RepairScan.self, from: Data(base.utf8))
        #expect(scan.canReplace(.front) && scan.canReplace(.back))
        let json = base.dropLast() + #","shared_image":true,"shared_faces":"A1 back · B2 front","shared_retake":"back"}"#
        scan = try decoder.decode(RepairScan.self, from: Data(json.utf8))
        #expect(scan.sharedFaces == "A1 back · B2 front")
        #expect(scan.canReplace(.back) && !scan.canReplace(.front))
        scan.sharedRetake = nil
        #expect(!scan.canReplace(.front) && !scan.canReplace(.back))
        for value in ["null", "0", #""false""#, #"false,"shared_faces":"A1 back · B2 front""#] {
            let disputed = base.dropLast() + ",\"shared_image\":\(value),\"shared_retake\":\"front\"}"
            let held = try decoder.decode(RepairScan.self, from: Data(disputed.utf8))
            #expect(held.needsSeparateImages)
            #expect(!held.canReplace(.front) && !held.canReplace(.back))
            let saved = try decoder.decode(RepairScan.self, from: JSONEncoder().encode(held))
            #expect(!saved.canReplace(.front) && !saved.canReplace(.back))
        }
        let single = base.dropLast() + #","shared_image":false}"#
        let free = try decoder.decode(RepairScan.self, from: Data(single.utf8))
        #expect(free.canReplace(.front) && free.canReplace(.back))
    }

    @Test("A replacement back is checked as a pair even when the original had no back")
    @MainActor func deviceReviewRepair() async throws {
        try await withStore { store in
            let card = RepairScan(cardID: "A1", version: "v", frontName: "", backName: "", number: "", warning: "",
                                  frontFile: "f.jpg", backFile: "", imageRevision: nil,
                                  place: 1, total: 1, frontRotation: 0, backRotation: 0, manual: false)
            let change = RepairRequest(card: card, side: .back, source: .replacement(Data([1, 2, 3])))
            let preview = RepairPreview(preview: "reviewed", checks: [.init(cardID: "A1", issues: [])], thumbnail: nil)
            let apply = "/api/repairs/apply"
            try prepareRead(store, Self.crossed(), ping: "{}")
            store.state.cards[0].backFile = ""
            do {
                _ = try await store.repairScans(change, preview: preview, verified: true)
                Issue.record("The repair escaped its pair check")
            } catch APIError.httpError(412, _) {}
            #expect(LaneServer.requests(to: apply).isEmpty)
            try prepareRead(store, Self.crossed())
            store.state.cards[0].backFile = ""
            _ = try await store.repairScans(change, preview: preview, verified: true)
            let body = try #require(LaneServer.requests(to: apply).first)
            let stage = try #require((body["readings"] as? [String: [String: Any]])?["A1"])
            let fields = try #require(stage["reading"] as? [String: Any])
            #expect((fields["evidence"] as? [String: Any])?["back"] as? String == "PETE ROSE")
            var empty = DeviceCardReading(player: "N/A")
            empty.evidence = FaceEvidence(back: "UNKNOWN", warning: "Only part of the card was read.")
            try prepareRead(store, empty)
            _ = try await store.repairScans(change, preview: preview, verified: true)
            let last = try #require(LaneServer.requests(to: apply).last)
            #expect((last["readings"] as? [String: Any])?.isEmpty == true)
            #expect(LaneServer.requests(to: Self.readPath).isEmpty)
        }
    }

    @Test("Only observed contradictions or a missing front with back evidence make a dispute")
    @MainActor func deviceReviewEvidence() async throws {
        let warning = "Different names appear on the two faces. Check the scan pair."
        var result = DeviceCardReading(identifyNote: warning)
        result.evidence = FaceEvidence(front: "NONE.", back: "Not   visible.", warning: warning)
        #expect(!result.hasReviewEvidence && !result.disputesPair)
        result.evidence = FaceEvidence(front: "Pete Rose", back: "PETE ROSE", number: "320", warning: warning)
        #expect(result.hasReviewEvidence && !result.disputesPair)
        result.cardNumber = "420"
        #expect(result.disputesPair)
        result.cardNumber = "#320"
        #expect(!result.disputesPair)
        result.player = "Nolan Ryan"
        #expect(result.disputesPair)
        result.confidence = .sure
        result.year = "1975"
        result.brand = "Topps"
        try await withStore { store in
            try prepareRead(store, result, status: 404)
            let api = try #require(store.client)
            do {
                _ = try await api.submitDeviceRead("A1", reading: result)
                Issue.record("Contradictory fields reached the direct writer")
            } catch APIError.httpError(409, _) {}
            #expect(LaneServer.requests(to: Self.readPath).isEmpty)
            result.player = "PETE ROSE"
            do {
                _ = try await api.submitDeviceRead("A1", reading: result)
                Issue.record("An older server silently dropped face evidence")
            } catch APIError.httpError(404, _) {}
            #expect(LaneServer.requests(to: Self.readPath).count == 1)
            #expect(LaneServer.requests(to: "/api/card/A1/rotate").isEmpty && LaneServer.requests(to: "/api/card/A1").isEmpty)
        }
    }

    @Test("Device reads require every declared face and the same card throughout loading")
    @MainActor func deviceReadFaces() async throws {
        try await withStore { store in
            store.state = try JSONDecoder().decode(AppState.self, from: Data(state(jobs: nil, queue: nil).utf8))
            store.state.cards[0].editVersion = "initial"
            let client = try #require(store.client)
            LaneServer.handler = { _, path, _ in path == "/image/f.jpg" ? (200, "front") : (404, "missing") }
            let frontOnly = store.state.cards[0]
            let one = await store.deviceReadImages(frontOnly, client: client)
            #expect(one?.0 == Data("front".utf8) && one?.1 == nil)
            store.state.cards[0].backFile = "back.jpg"
            let both = store.state.cards[0]
            await store.cache.saveImage(Data("old back".utf8), etag: nil,
                                        relativePath: store.imageCacheKey("back.jpg"), width: 1600)
            let unavailable = await store.deviceReadImages(both, client: client)
            #expect(unavailable == nil)
            var pending = LaneServer.delayNext("/image/back.jpg").makeAsyncIterator()
            let load = Task { await store.deviceReadImages(both, client: client) }
            let reply = try #require(await pending.next())
            store.state.cards[0].editVersion = "replacement"
            reply(200, "new back")
            let changed = await load.value
            #expect(changed == nil)
            #expect(LaneServer.requests(to: "/api/card/box03-0001/device_read").isEmpty)
        }
    }

    // A saved owner comparison with one exact quote and a $25 fee.
    private func priced(_ id: String = "A", sale: Int = 150, held: Bool = false, queued: Bool = true,
                        receipt: Bool = false) -> String {
        """
        {"card_id":"\(id)","edit_version":"v\(sale)","front_file":"f.jpg","back_file":"b.jpg","scan_grade":"9",
         "triage":"\(queued ? "submit" : "")","price_product":"entered by hand","price_unconfirmed":false,
         "price_ungraded":"10","price_psa8":"\(sale)","own_grade":"8","submission_eligible":\(!held),
         "judged_grade":"\(held ? "" : "8")","judged_price":"\(held ? "" : String(sale))",
         "grading_gain":"\(held ? "" : String(sale - 35))","worth_grading":\(!held && sale >= 85)
         \(held ? #","grade_review":{"action":"verify","ai_paused":true}"# : "")
         \(receipt ? #","activity_id":"edit""# : "")}
        """
    }

    private func editState(_ row: String, graded: Int = 11, library: String = "cards") -> String {
        """
        {"library":"\(library)","cards":[\(row)],"submission":{"cards":1,"fees":"25","raw_value":"10",
         "graded_value":"\(graded)","net":"\(graded - 35)"}}
        """
    }

    @MainActor
    private func delayedPriceEdit(_ store: AppStore) async throws -> (Task<Bool, Never>, LaneServer.Reply) {
        var edits = LaneServer.delayNext("/api/card/A").makeAsyncIterator()
        let save = Task { await store.updateCard("A", changes: ["price_psa8": "150"]) }
        return (save, try #require(await edits.next()))
    }

    @Test("The same private cache has one receipt before and after first use")
    func cacheLocation() throws {
        let files = FileManager.default
        let root = files.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? files.removeItem(at: root) }
        let child = root.appendingPathComponent("device")
        let first = OfflineCache(directory: child)
        let alias = root.appendingPathComponent("alias")
        try files.createSymbolicLink(at: alias, withDestinationURL: child)
        #expect(first.receiptKey == OfflineCache(directory: child).receiptKey)
        #expect(first.receiptKey == OfflineCache(directory: alias).receiptKey)
        #expect(first.receiptKey != OfflineCache(directory: root).receiptKey)
    }

    @MainActor @Test("An unsaved price reversal cannot reopen offline with the old gain")
    func failedSnapshotWrite() async throws {
        try await withStore { store in
            let initial = editState(priced(), graded: 150)
            let corrected = editState(priced(sale: 11))
            LaneServer.handler = { _, _, _ in (200, initial) }
            await store.refresh()
            #expect(store.submissionNet == 115)
            let directory = store.cache.featurePrintsURL.deletingLastPathComponent()
            let file = directory.appendingPathComponent("snapshot.json")
            let bytes = try Data(contentsOf: file)
            let manager = FileManager.default
            let mode = try #require(try manager.attributesOfItem(atPath: directory.path)[.posixPermissions] as? Int)
            defer { try? manager.setAttributes([.posixPermissions: mode], ofItemAtPath: directory.path) }
            try manager.setAttributes([.posixPermissions: 0o500], ofItemAtPath: directory.path)
            LaneServer.handler = { _, _, _ in (200, corrected) }
            await store.refresh()
            #expect(store.submissionNet == -24)
            #expect(try Data(contentsOf: file) == bytes)
            #expect(store.offlineCopyUnavailable)
            try manager.setAttributes([.posixPermissions: mode], ofItemAtPath: directory.path)
            LaneServer.handler = { _, _, _ in (503, "{}") }
            let offline = AppStore(defaultServerURL: store.serverURLString, cache: OfflineCache(directory: directory),
                                   guideStore: store.guideStore, uploadQueue: store.uploadQueue,
                                   userDefaults: store.defaults, session: LaneServer.session())
            defer { offline.pollTask?.cancel() }
            await offline.refresh()
            #expect(offline.state.cards.isEmpty && offline.submissionNet == nil)
            #expect(offline.lastSyncedAt == nil && offline.worthGradingCount == 0)
            #expect(offline.offlineCopyUnavailable)
            LaneServer.handler = { _, _, _ in (200, corrected) }
            await offline.refresh()
            #expect(offline.submissionNet == -24)
            #expect(await offline.cache.loadSnapshot()?.state == offline.state)
            #expect(!offline.offlineCopyUnavailable)
            LaneServer.handler = { _, _, _ in (503, "{}") }
            let restored = AppStore(defaultServerURL: store.serverURLString, cache: OfflineCache(directory: directory),
                                    guideStore: store.guideStore, uploadQueue: store.uploadQueue,
                                    userDefaults: store.defaults, session: LaneServer.session())
            defer { restored.pollTask?.cancel() }
            await restored.refresh()
            #expect(restored.submissionNet == -24 && restored.lastSyncedAt != nil)
            #expect(!restored.offlineCopyUnavailable)
        }
    }

    @MainActor @Test("Restoring an earlier cache file cannot undo a confirmed single-card correction")
    func rolledBackSnapshot() async throws {
        try await withStore { store in
            let initial = editState(priced(), graded: 150)
            LaneServer.handler = { _, _, _ in (200, initial) }
            await store.refresh()
            let cache = store.cache
            let file = cache.featurePrintsURL.deletingLastPathComponent().appendingPathComponent("snapshot.json")
            let old = try Data(contentsOf: file)
            let reply = priced(sale: 11, receipt: true)
            LaneServer.handler = { _, path, _ in path == "/api/card/A" ? (200, reply) : (503, "{}") }
            #expect(await store.updateCard("A", changes: ["price_psa8": "11"]))
            #expect(!store.offlineCopyUnavailable && store.worthGradingCount == 0)
            #expect(try Data(contentsOf: file) != old)
            try old.write(to: file, options: .atomic)
            let reopened = AppStore(defaultServerURL: store.serverURLString, cache: cache,
                                    guideStore: store.guideStore, uploadQueue: store.uploadQueue,
                                    userDefaults: store.defaults, session: LaneServer.session())
            defer { reopened.pollTask?.cancel() }
            await reopened.refresh()
            #expect(reopened.state.cards.isEmpty && reopened.offlineCopyUnavailable)
            #expect(reopened.submissionNet == nil && reopened.worthGradingCount == 0)
            #expect(try Data(contentsOf: file) == old)
            await reopened.clearOfflineCache()
            #expect(!reopened.offlineCopyUnavailable && !FileManager.default.fileExists(atPath: file.path))
            #expect(store.defaults.string(forKey: cache.receiptKey) == nil)
        }
    }

    @MainActor @Test("Manual fees on paused scans never enable a grade, export or unverified total")
    func heldManualFeesOnly() async throws {
        try await withStore { store in
            let fees = editState(priced(held: true), graded: 10)
            LaneServer.handler = { _, _, _ in (200, fees) }
            await store.refresh()
            #expect(store.submissionValuesHeld && store.submissionNet == -25)
            #expect(await store.exportSubmissionCSV(notify: false) == nil)
            #expect(store.worthGradingCount == 0)
            let original = store.state
            store.state.cards[0].judgedPrice = "150"
            #expect(store.submissionNet == nil)
            store.state = original
            store.state.cards[0].priceUnconfirmed = true
            #expect(store.submissionNet == nil)
            store.state = original
            store.state.cards[0].sharedImage = true
            #expect(store.submissionNet == nil)
            store.state = original
            store.state.settings.fee = 45
            #expect(store.submissionNet == nil)
        }
    }

    @MainActor @Test("A late edit cannot replace a saved price reversal or an evidence hold with the same version")
    func lateEditAfterRefresh() async throws {
        for held in [false, true] {
            try await withStore { store in
                let initial = editState(priced(sale: 11))
                LaneServer.handler = { _, _, _ in (200, initial) }
                await store.refresh()
                #expect(store.submissionNet == -24)
                let (save, reply) = try await delayedPriceEdit(store)
                // Resetting the quote reproduces the entire initial row. Losing an original
                // instead keeps the accepted edit version but pauses grading.
                let later = held ? editState(priced(held: true), graded: 10) : initial
                LaneServer.handler = { _, _, _ in (200, later) }
                await store.refresh()
                let expected = store.state
                #expect(await store.cache.loadSnapshot()?.state == expected)
                LaneServer.handler = { _, _, _ in (503, "{}") }
                reply(200, priced(receipt: true))
                #expect(await save.value == false)
                #expect(store.state == expected && store.toastUndoID == nil)
                #expect(store.worthGradingCount == 0 && store.submissionNet == (held ? -25 : -24))
                #expect(store.card(withId: "A")?.aiGradingPaused == held)
                let reopened = AppStore(defaultServerURL: store.serverURLString, cache: store.cache,
                                        guideStore: store.guideStore, uploadQueue: store.uploadQueue,
                                        userDefaults: store.defaults, session: LaneServer.session())
                defer { reopened.pollTask?.cancel() }
                await reopened.refresh()
                #expect(reopened.state == expected && reopened.worthGradingCount == 0)
                #expect(reopened.card(withId: "A")?.submissionGainAmount == (held ? nil : -24))
            }
        }
    }

    @MainActor @Test("An ordered quote revocation survives offline even outside the queue")
    func unqueuedEditSnapshot() async throws {
        try await withStore { store in
            let before = #"{"library":"cards","cards":[\#(priced(queued: false))]}"#
            LaneServer.handler = { _, _, _ in (200, before) }
            await store.refresh()
            #expect(store.card(withId: "A")?.submissionGainAmount == 115 && store.worthGradingCount == 1)
            let changed = priced(sale: 11, queued: false, receipt: true)
            LaneServer.handler = { _, path, _ in path == "/api/card/A" ? (200, changed) : (503, "{}") }
            #expect(await store.updateCard("A", changes: ["price_psa8": "11"]))
            #expect(store.card(withId: "A")?.submissionGainAmount == -24 && store.toastUndoID == "edit")
            let saved = try #require(await store.cache.loadSnapshot())
            #expect(saved.state.cards.first?.submissionGainAmount == -24 && saved.state == store.state)
        }
    }

    @MainActor @Test("A newer pending refresh wins even if the edit arrives first, including a revoked raw quote")
    func pendingEditRefresh() async throws {
        try await withStore { store in
            let initial = editState(priced(sale: 11))
            LaneServer.handler = { _, _, _ in (200, initial) }
            await store.refresh()
            let (save, reply) = try await delayedPriceEdit(store)
            var loads = LaneServer.delayNext("/api/state").makeAsyncIterator()
            let load = Task { await store.refresh() }
            let publish = try #require(await loads.next())
            let revoked = priced().replacingOccurrences(of: #""price_unconfirmed":false"#, with: #""price_unconfirmed":true"#)
            let later = #"{"library":"cards","cards":[\#(revoked)]}"#
            LaneServer.handler = { _, _, _ in (503, "{}") }
            reply(200, priced(receipt: true))
            publish(200, later)
            await load.value
            #expect(await save.value == false)
            let row = try #require(store.card(withId: "A"))
            #expect(row.hasUnconfirmedPrice && row.rawQuoteAmount == nil && row.submissionGainAmount == nil)
            #expect(store.submissionValuesHeld && store.worthGradingCount == 0)
            #expect(await store.cache.loadSnapshot()?.state == store.state)
        }
    }

    @MainActor @Test("An earlier delayed refresh cannot undo an accepted edit on a failed recheck")
    func editBeforeOldRefresh() async throws {
        try await withStore { store in
            let initial = editState(priced(sale: 11))
            LaneServer.handler = { _, _, _ in (200, initial) }
            await store.refresh()
            var loads = LaneServer.delayNext("/api/state").makeAsyncIterator()
            let old = Task { await store.refresh() }
            let reply = try #require(await loads.next())
            let accepted = priced(receipt: true)
            LaneServer.handler = { _, path, _ in path == "/api/card/A" ? (200, accepted) : (503, "{}") }
            #expect(await store.updateCard("A", changes: ["price_psa8": "150"]))
            reply(200, initial)
            await old.value
            #expect(store.card(withId: "A")?.submissionGainAmount == 115 && store.worthGradingCount == 1)
            #expect(store.submissionValuesHeld && store.toastUndoID == "edit")
            #expect(await store.cache.loadSnapshot()?.state == store.state)
        }
    }

    @MainActor @Test("A failed unrelated refresh and another card’s accepted edit do not drop a valid save")
    func independentCardEdits() async throws {
        try await withStore { store in
            let initial = editState(priced(sale: 11) + "," + priced("B", queued: false))
            LaneServer.handler = { _, _, _ in (200, initial) }
            await store.refresh()
            let (save, reply) = try await delayedPriceEdit(store)
            let other = priced("B", sale: 11, queued: false, receipt: true)
            LaneServer.handler = { _, path, _ in path == "/api/card/B" ? (200, other) : (503, "{}") }
            #expect(await store.updateCard("B", changes: ["price_psa8": "11"]))
            reply(200, priced(receipt: true))
            #expect(await save.value)
            #expect(store.card(withId: "A")?.submissionGainAmount == 115)
            #expect(store.card(withId: "B")?.submissionGainAmount == -24)
            #expect(store.worthGradingCount == 1 && store.submissionValuesHeld)
            #expect(await store.cache.loadSnapshot()?.state == store.state)
        }
    }

    @MainActor @Test("A fresh version can acknowledge an edit without overriding a same-version grading hold")
    func confirmedEditRecheck() async throws {
        for held in [false, true] {
            try await withStore { store in
                let initial = editState(priced(sale: 11))
                LaneServer.handler = { _, _, _ in (200, initial) }
                await store.refresh()
                let (save, reply) = try await delayedPriceEdit(store)
                await store.refresh()
                let latest = editState(priced(held: held), graded: held ? 10 : 150)
                LaneServer.handler = { _, _, _ in (200, latest) }
                reply(200, priced(receipt: true))
                #expect(await save.value)
                #expect(store.submissionNet == (held ? -25 : 115) && store.worthGradingCount == (held ? 0 : 1))
                #expect(store.card(withId: "A")?.aiGradingPaused == held && store.toastUndoID == nil)
                #expect(await store.cache.loadSnapshot()?.state == store.state)
            }
        }
    }

    @MainActor @Test("A different card, missing version or changed library cannot acknowledge a late save")
    func unconfirmedEditRecheck() async throws {
        for wrong in ["card", "version", "library"] {
            try await withStore { store in
                let initial = editState(priced(sale: 11))
                LaneServer.handler = { _, _, _ in (200, initial) }
                await store.refresh()
                let (save, reply) = try await delayedPriceEdit(store)
                await store.refresh()
                let row = wrong == "version" ? priced().replacingOccurrences(of: "v150", with: "") : priced()
                let latest = editState(row, graded: 150, library: wrong == "library" ? "other" : "cards")
                LaneServer.handler = { _, _, _ in (200, latest) }
                reply(200, wrong == "card" ? priced("B", receipt: true) : row)
                #expect(await save.value == false)
                #expect(store.toastUndoID == nil)
                #expect(await store.cache.loadSnapshot()?.state == store.state)
            }
        }
    }

    @MainActor @Test("A late rotation or set-aside cannot replace a newer scan or evict its cached image")
    func lateScanEdits() async throws {
        for turn in [false, true] {
            try await withStore { store in
                let initial = editState(priced(), graded: 150)
                LaneServer.handler = { _, _, _ in (200, initial) }
                await store.refresh()
                let card = try #require(store.card(withId: "A"))
                var edits = LaneServer.delayNext(turn ? "/api/card/A/rotate" : "/api/card/A").makeAsyncIterator()
                let save = Task {
                    if turn { await store.rotateCard("A", side: "front", degrees: 90) }
                    else { await store.setKeptApart(cards: [card], value: "yes") }
                }
                let reply = try #require(await edits.next())
                let later = editState(priced(held: true), graded: 10)
                    .replacingOccurrences(of: #""front_file":"#, with: #""image_revision":"replacement","front_file":"#)
                LaneServer.handler = { _, _, _ in (200, later) }
                await store.refresh()
                let key = store.imageCacheKey("f.jpg")
                await store.cache.saveImage(Data([4, 2]), etag: nil, relativePath: key, width: 360)
                LaneServer.handler = { _, _, _ in (503, "{}") }
                reply(200, priced(receipt: true))
                await save.value
                #expect(store.card(withId: "A")?.imageRevision == "replacement" && store.worthGradingCount == 0)
                #expect(store.toastUndoID == nil && store.submissionNet == -25)
                #expect(await store.cache.cachedImage(relativePath: key, width: 360)?.data == Data([4, 2]))
            }
        }
    }

    @Test("Canceling a poll during a library refresh keeps the last online snapshot")
    @MainActor func cancelledSnapshotPoll() async throws {
        try await withStore { store in
            let old = state(jobs: #"{"scan":null,"work":null,"revision":"before"}"#, queue: nil)
            store.state = try JSONDecoder().decode(AppState.self, from: Data(old.utf8))
            store.connectionStatus = .online
            LaneServer.handler = { _, path, _ in
                path == "/api/jobs" ? (200, #"{"scan":null,"work":null,"revision":"after"}"#) : (404, "{}")
            }
            var pending = LaneServer.delayNext("/api/state").makeAsyncIterator()
            let poll = Task { await store.refreshJobs() }
            _ = try #require(await pending.next())
            poll.cancel()
            await poll.value
            #expect(store.connectionStatus.isOnline)
            #expect(store.state.jobs?.revision == "before")
            #expect(LaneServer.routes == ["GET /api/jobs", "GET /api/state"])
        }
    }

    @Test("A delayed library response cannot undo a newer refresh or overwrite its offline copy")
    @MainActor func overlappingRefreshes() async throws {
        try await withStore { store in
            LaneServer.handler = { _, _, _ in (200, state(jobs: nil, queue: nil, unread: false)) }
            var held = LaneServer.delayNext("/api/state").makeAsyncIterator()
            let earlier = Task { await store.refresh() }
            let pending = try #require(await held.next())
            await store.refresh()
            #expect(store.unreadCount == 0)
            pending(200, state(jobs: nil, queue: nil, unread: true))
            await earlier.value
            #expect(store.unreadCount == 0)
            let cached = await store.cache.loadSnapshot()
            #expect(cached?.state.cards.first?.unread == false)
        }
    }

    @Test("A reply from the old library cannot change grades, triage, undo or jobs after a switch")
    @MainActor func lateLibraryReplies() async throws {
        try await withStore { store in
            func serve(_ key: String) {
                let source = """
                "home":{"source":{"key":"\(key)","label":"Mac","host":"local","name":"my_cards"},
                         "tasks":[],"boxes":[],"batch":"box03","recent":[]},"scanner":true
                """
                let snapshot = state(jobs: nil, queue: nil).replacingOccurrences(of: #""scanner": true"#, with: source)
                LaneServer.handler = { _, path, _ in
                    switch path {
                    case "/api/state": return (200, snapshot)
                    case "/api/scanners/v1": return (200, scannerList)
                    case "/api/ping":
                        return (200, #"{"feeder_routes_v1":true,"feeder_confirmation":true,"library":"/data/my_cards","library_key":"\#(key)"}"#)
                    default: return (404, "{}")
                    }
                }
            }
            serve("A")
            await store.refresh()
            await store.loadScanners(notify: false)
            let card = try #require(store.state.cards.first)
            var graded = LaneServer.delayNext("/api/card/\(card.cardId)/ai_grade").makeAsyncIterator()
            let grade = Task { await store.aiGradeCard(card.cardId) }
            let finishGrade = try #require(await graded.next())
            var triaged = LaneServer.delayNext("/api/triage").makeAsyncIterator()
            let triage = Task { await store.setTriage(cards: [card], status: .submit) }
            let finishTriage = try #require(await triaged.next())
            store.scanBatch = "box03"
            var scanned = LaneServer.delayNext("/api/scan/v1").makeAsyncIterator()
            let review = try #require(store.reviewFeeder())
            let scan = Task { await store.startScan(confirmed: review) }
            let finishScan = try #require(await scanned.next())
            #expect(LaneServer.destinations(for: "/api/scanners/v1") == ["A"])
            #expect(LaneServer.destinations(for: "/api/scan/v1") == ["A"])

            // The URL, library path and card IDs all match. Only the verified key changes.
            serve("B")
            await store.refresh()
            #expect(store.state.home?.source.key == "B")
            #expect(store.aiGradingCardIds.isEmpty)
            finishGrade(200, #"{"card_id":"box03-0001","batch":"box03","ai_grade":"9","front_file":"old.jpg"}"#)
            #expect(await grade.value == false)
            #expect(store.state.cards.first == card)
            finishTriage(200, #"{"changed":1,"activity_id":"old-undo"}"#)
            await triage.value
            #expect(store.toastUndoID == nil && store.state.cards.first?.triage.isEmpty == true)
            #expect(LaneServer.requests(to: "/api/state").count == 2)
            finishScan(200, job(11, "Scan", lane: "scan", kind: "scan"))
            await scan.value
            #expect(store.jobs.scan == nil)

            // A failed request is also tied to the old connection, even after a round trip.
            var retry = LaneServer.delayNext("/api/triage").makeAsyncIterator()
            let old = Task { await store.setTriage(cards: [card], status: .pass) }
            let finish = try #require(await retry.next())
            serve("A")
            await store.refresh()
            serve("B")
            await store.refresh()
            store.showToast("Connected")
            finish(409, #"{"error":"Edit belongs to a previous connection"}"#)
            await old.value
            #expect(store.toastMessage == "Connected")
        }
    }

    @Test("Idle polling applies an external edit once and skips unchanged snapshots")
    @MainActor func idleLibraryChanges() async throws {
        let folder = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        let suite = "LanesTests.\(UUID().uuidString)"
        let defaults = try #require(UserDefaults(suiteName: suite))
        LaneServer.forget()
        defer {
            LaneServer.handler = nil
            try? FileManager.default.removeItem(at: folder)
            defaults.removePersistentDomain(forName: suite)
        }
        let store = AppStore(defaultServerURL: "http://lanes.local:8765",
                             cache: OfflineCache(directory: folder.appendingPathComponent("cache")),
                             guideStore: OfflineGuideStore(directory: folder.appendingPathComponent("guide")),
                             uploadQueue: UploadQueue(directory: folder.appendingPathComponent("queue")),
                             userDefaults: defaults, session: LaneServer.session())
        func serve(_ version: String, unread: Bool) {
            let lanes = #"{"scan":null,"work":null,"revision":"\#(version)"}"#
            LaneServer.handler = { _, path, _ in
                (200, path == "/api/jobs" ? lanes : state(jobs: lanes, queue: nil, unread: unread))
            }
        }
        serve("first", unread: true)
        await store.refresh()
        await store.refreshJobs()
        #expect(store.unreadCount == 1 && LaneServer.requests(to: "/api/state").count == 1)
        serve("second", unread: false)
        await store.refreshJobs()
        await store.refreshJobs()
        #expect(store.unreadCount == 0 && store.state.jobs?.revision == "second")
        #expect(LaneServer.requests(to: "/api/state").count == 2)
        LaneServer.handler = { _, path, _ in
            path == "/api/jobs" ? (200, #"{"revision":"third"}"#) : (503, #"{"error":"Try again"}"#)
        }
        await store.refreshJobs()
        #expect(!store.connectionStatus.isOnline && store.state.jobs?.revision == "second")
        serve("third", unread: true)
        await store.refreshJobs()
        #expect(store.connectionStatus.isOnline && store.unreadCount == 1)
    }

    @Test("Delete keeps the confirmed version and source when the library changes during confirmation")
    @MainActor func confirmedDeletion() async throws {
        let folder = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        let suite = "LanesTests.\(UUID())"
        let defaults = try #require(UserDefaults(suiteName: suite))
        LaneServer.forget()
        defer {
            LaneServer.handler = nil
            try? FileManager.default.removeItem(at: folder)
            defaults.removePersistentDomain(forName: suite)
        }
        let store = AppStore(defaultServerURL: "http://lanes.local:8765",
                             cache: OfflineCache(directory: folder.appendingPathComponent("cache")),
                             guideStore: OfflineGuideStore(directory: folder.appendingPathComponent("guide")),
                             uploadQueue: UploadQueue(directory: folder.appendingPathComponent("queue")),
                             userDefaults: defaults, session: LaneServer.session())
        let endpoint = "/api/card/A/delete"
        let first = #"{"library":"test","cards":[{"card_id":"A","edit_version":"one"}]}"#
        let second = #"{"library":"test","cards":[{"card_id":"A","edit_version":"two","note":"changed"}]}"#
        LaneServer.handler = { _, _, _ in (200, first) }
        await store.refresh()
        let shown = try #require(store.card(withId: "A"))
        let source = store.collectionSource
        #expect(await !store.deleteCard(shown, source: "wrong"))
        LaneServer.handler = { _, path, _ in path == endpoint ? (409, #"{"error":"Updated"}"#) : (200, second) }
        #expect(await !store.deleteCard(shown, source: source))
        #expect(store.card(withId: "A")?.note == "changed")
        #expect(await !store.deleteCard(shown, source: source))
        #expect(LaneServer.requests(to: endpoint).count == 1)
        let latest = try #require(store.card(withId: "A"))
        LaneServer.handler = { _, path, _ in
            path == endpoint ? (200, #"{"deleted":"A","activity_id":"undo"}"#) : (200, #"{"library":"test","cards":[]}"#)
        }
        #expect(await store.deleteCard(latest, source: source))
        #expect(LaneServer.requests(to: endpoint).compactMap { $0["_version"] as? String } == ["one", "two"])
        #expect(store.toastUndoID == "undo" && store.state.cards.isEmpty)
        #expect(await !store.deleteCard("A"))
        #expect(LaneServer.requests(to: "/api/card/A").isEmpty)
    }

    private let positionPing = #"{"ok":true,"app":"card-grading","library_key":"mac","rescan_positions_v1":true}"#
    private let positionEndpoint = "/api/rescans/reopen"

    /// A was scanned on another pass. The second pass proves C and B are distinct, in that order.
    private func positionState(separated: Bool = false) -> String {
        let plan = #"{"members":["A","B","C"],"counted":["C","B"],"unassigned":["A"]}"#
        let flags = separated ? "" :
            #","rescan_blocked":"C and B occupied different feeder positions.","position_conflict":true,"position_review":\#(plan)"#
        let cards = ["A", "B", "C"].map { id in
            let version = separated ? "new-\(id)" : id
            let held = id == "A" ? "review" : ""
            return #"{"card_id":"\#(id)","front_file":"\#(id).jpg","own_grade":"9","second_look":"\#(held)","edit_version":"\#(version)"\#(flags)}"#
        }
        return """
        {"library":"cards","home":{"source":{"key":"mac","label":"Mac","host":"Office","name":"cards"},
         "tasks":[],"recent":[],"batch":"one","boxes":[]},"cards":[\(cards.joined(separator: ","))]}
        """
    }

    @MainActor @Test("A feeder dispute reported by another scan pauses both copy decisions")
    func indirectFeederHoldPreventsCounting() async throws {
        try await withStore { store in
            let original = directedLibrary()
            let projected = original.replacingOccurrences(
                of: #""card_id":"first","batch":"box""#,
                with: #""card_id":"first","batch":"box","position_conflict":true,"position_review":{"members":["repeat","first"],"counted":["first"],"unassigned":["repeat"]}"#
            )
            store.state = try JSONDecoder().decode(AppState.self, from: Data(projected.utf8))
            store.connectionStatus = .online
            store.takeLanes(of: store.state)
            let client = try #require(store.client)
            let scan = try #require(store.card(withId: "repeat"))
            let earlier = try #require(store.card(withId: "first"))
            #expect(scan.pendingMatch && !scan.hasPositionConflict)
            #expect(store.positionConflictIssue(for: scan) != nil)
            await #expect(throws: APIError.self) { _ = try await store.resolveRescan(scan, using: client) }
            if let pair = store.copyReview(scan, earlier: earlier) {
                #expect(throws: APIError.self) { try store.checkCopyReview(pair, using: client) }
            }
            #expect(LaneServer.routes.isEmpty)
        }
    }

    @MainActor @Test("A delayed menu action cannot turn or swap a more recent version")
    func transformsRequireTheDisplayedVersion() async throws {
        try await withStore { store in
            let data = positionState(separated: true)
            store.state = try JSONDecoder().decode(AppState.self, from: Data(data.utf8))
            store.connectionStatus = .online
            store.takeLanes(of: store.state)
            let current = try #require(store.card(withId: "B")?.editVersion)
            #expect(current == "new-B")
            for version in ["B", ""] {
                await store.rotateCard("B", side: "front", degrees: 90, version: version)
                await store.swapCard("B", version: version)
            }
            #expect(LaneServer.routes.isEmpty)
            // The mock server refuses the edits. Only a current action may reach it.
            LaneServer.handler = { _, _, _ in (409, #"{"error":"Refresh the scans."}"#) }
            await store.rotateCard("B", side: "front", degrees: 90, version: current)
            await store.swapCard("B", version: current)
            for path in ["/api/card/B/rotate", "/api/card/B/swap"] {
                let sent = LaneServer.requests(to: path)
                #expect(sent.count == 1 && sent.first?["_version"] as? String == current)
            }
        }
    }

    @Test("Historical position conflicts preserve feeder order and pause ordinary decisions until separated")
    @MainActor func positionReviewProjection() async throws {
        try await withStore { store in
            let decoder = JSONDecoder()
            let fixture = try decoder.decode(AppState.self, from: Data(positionState().utf8))
            store.state = try decoder.decode(AppState.self, from: JSONEncoder().encode(fixture))
            store.connectionStatus = .online
            let a = store.state.cards[0], b = store.state.cards[1]
            #expect(store.positionGroups.map(\.id) == ["A"])
            #expect(store.keptCards.map(\.id) == ["B", "C"])
            #expect(a.positionIssue == "C and B occupied different feeder positions.")
            #expect(!a.pendingMatch && b.hasPositionConflict && !b.canRequestAIGrade)
            #expect(b.gradeAction(expanded: false) == nil && b.review.grade == nil && CardLogic.primaryGrade(of: b) == nil)
            #expect(store.copyReview(a, earlier: b)?.linkIssue == a.positionIssue)
            #expect(await !store.aiGradeCard(b.id))
            #expect(await !store.deleteCard(a.id))
            #expect(await !store.updateCard(b.id, changes: ["value": "50"]))
            #expect(await !store.updateCard(a.id, changes: ["protection": ""]))
            #expect(await !store.updateCard(a.id, changes: ["protection": "manual", "own_grade": "10"]))
            await store.rotateCard(b.id, side: "front", degrees: 90)
            await store.swapCard(a.id)
            await store.setTriage(cards: [b], status: .submit)
            await store.setKeptApart(cards: [a, b], value: "yes")
            await #expect(throws: APIError.self) { try await store.startMeasurementPreview(.card(b.id)) }
            #expect(LaneServer.routes.isEmpty)

            let protected = positionState().replacingOccurrences(of: #""edit_version":"A""#,
                with: #""edit_version":"revised","protection":"manual""#)
            let reply = try decoder.decode(AppState.self, from: Data(protected.utf8)).cards[0]
            let body = String(decoding: try JSONEncoder().encode(reply), as: UTF8.self)
            LaneServer.handler = { _, path, _ in (200, path == "/api/card/A" ? body : protected) }
            #expect(await store.updateCard(a.id, changes: ["protection": "manual"], version: "A"))
            #expect(store.state.cards[0].isProtected && store.state.cards[0].hasPositionConflict)
            #expect(LaneServer.routes == ["POST /api/card/A", "GET /api/state"])
            #expect(LaneServer.requests(to: "/api/card/A").first?["_version"] as? String == "A")
        }
    }

    @Test("Only a complete current group can authorize a single confirmed separation")
    @MainActor func positionReviewValidation() async throws {
        try await withStore { store in
            let decoder = JSONDecoder()
            store.state = try decoder.decode(AppState.self, from: Data(positionState().utf8))
            let rows = store.state.cards, first = rows[0]
            #expect(store.positionDecision(for: first) == nil)
            store.connectionStatus = .online
            let decision = try #require(store.positionDecision(for: first))
            #expect(decision.plan.counted == ["C", "B"] && decision.plan.unassigned == ["A"])
            await #expect(throws: APIError.self) { try await store.reopenPositions(decision, confirmed: false) }
            for raw in [#""position_conflict":true"#, #""position_review":"malformed""#,
                        #""position_review":{"members":["A","A"],"counted":["A","A"],"unassigned":[]}"#,
                        #""position_review":{"members":["A","B"],"counted":["B"],"unassigned":["A"]}"#] {
                let card = try decoder.decode(Card.self, from: Data(#"{"card_id":"A",\#(raw)}"#.utf8))
                store.state.cards = [card]
                #expect(card.hasPositionConflict && store.positionDecision(for: card) == nil)
            }
            let mutations: [(inout [Card]) -> Void] = [
                { $0.removeLast() }, { $0.append(first) }, { $0[1].positionReview = nil },
                { $0[1].editVersion = " " }, { $0[2].rescanBlocked = nil },
                { $0[1].positionReview = PositionReview(members: ["A","B","C"], counted: ["B","C"], unassigned: ["A"]) }
            ]
            for change in mutations {
                var altered = rows
                change(&altered)
                store.state.cards = altered
                #expect(store.positionDecision(for: first) == nil)
            }
            store.state.cards = rows
            store.imageVersions["C"] = 1
            await #expect(throws: APIError.self) { try await store.reopenPositions(decision, confirmed: true) }
            store.imageVersions.removeAll()
            store.state.library = "replacement"
            store.state.library = "cards"
            await #expect(throws: APIError.self) { try await store.reopenPositions(decision, confirmed: true) }
            #expect(LaneServer.routes.isEmpty)
        }
    }

    @Test("Separation rechecks the current library, group and versions after a fresh capability check")
    @MainActor func positionReviewPreflight() async throws {
        try await withStore { store in
            let snapshot = positionState()
            store.state = try JSONDecoder().decode(AppState.self, from: Data(snapshot.utf8))
            store.connectionStatus = .online
            let decision = try #require(store.positionDecision(for: store.state.cards[1]))
            for ping in [positionPing.replacingOccurrences(of: "mac", with: "other"),
                         positionPing.replacingOccurrences(of: "_v1\":true", with: "_v1\":1")] {
                LaneServer.handler = { _, path, _ in (200, path == "/api/ping" ? ping : snapshot) }
                await #expect(throws: APIError.self) { try await store.reopenPositions(decision, confirmed: true) }
                #expect(!store.reopeningPositions)
            }
            var pending = LaneServer.delayNext("/api/ping").makeAsyncIterator()
            let request = Task { try await store.reopenPositions(decision, confirmed: true) }
            let reply = try #require(await pending.next())
            #expect(store.reopeningPositions)
            await #expect(throws: APIError.self) { try await store.reopenPositions(decision, confirmed: true) }
            store.state.cards[2].editVersion = "changed"
            reply(200, positionPing)
            await #expect(throws: APIError.self) { try await request.value }
            #expect(!store.reopeningPositions && LaneServer.requests(to: positionEndpoint).isEmpty)
            #expect(LaneServer.requests(to: "/api/ping").count == 3)
        }
    }

    @Test("A separation posts exactly one reviewed group and refreshes after success or rejection without undo or retry")
    @MainActor func positionReviewRequest() async throws {
        let receipt = #"{"counted":["C","B"],"unassigned":["A"],"activity_id":"receipt"}"#
        let replies = [(200, receipt), (409, #"{"error":"Changed"}"#), (200, receipt.replacingOccurrences(of: "C", with: "B")),
                       (200, receipt.replacingOccurrences(of: "receipt", with: "")), (-1001, "")]
        for (code, body) in replies {
            try await withStore { store in
                let snapshot = positionState(separated: true)
                store.state = try JSONDecoder().decode(AppState.self, from: Data(positionState().utf8))
                store.connectionStatus = .online
                let decision = try #require(store.positionDecision(for: store.state.cards[2]))
                LaneServer.handler = { _, path, _ in
                    if path == "/api/ping" { return (200, positionPing) }
                    return path == positionEndpoint ? (code, body) : (200, snapshot)
                }
                if code == 200 && body == receipt {
                    let result = try await store.reopenPositions(decision, confirmed: true)
                    #expect(result.activityID == "receipt" && result.counted == ["C", "B"] && result.unassigned == ["A"])
                } else {
                    await #expect(throws: APIError.self) { try await store.reopenPositions(decision, confirmed: true) }
                }
                #expect(store.positionGroups.isEmpty && store.state.cards[0].pendingMatch)
                #expect(!store.reopeningPositions && store.toastUndoID == nil)
                #expect(store.state.cards[2].editVersion == "new-C")
                await #expect(throws: APIError.self) { try await store.reopenPositions(decision, confirmed: true) }
                #expect(LaneServer.routes == ["GET /api/ping", "POST " + positionEndpoint, "GET /api/state"])
                #expect(LaneServer.destinations(for: positionEndpoint) == ["mac"])
                let posted = try #require(LaneServer.requests(to: positionEndpoint).first)
                #expect(posted["card_ids"] as? [String] == ["A", "B", "C"] && posted["library_key"] as? String == "mac")
                #expect(posted["_versions"] as? [String:String] == ["A":"A","B":"B","C":"C"])
                let plan = try #require(posted["position_review"] as? [String: [String]])
                #expect(plan == ["members":["A","B","C"], "counted":["C","B"], "unassigned":["A"]])
            }
        }
    }

    @Test("A duplicate confirmation never follows an equal-count box, changed card, search or library")
    @MainActor func duplicateSelection() async throws {
        let folder = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        let suite = "LanesTests.\(UUID().uuidString)"
        let defaults = try #require(UserDefaults(suiteName: suite))
        LaneServer.forget()
        defer {
            LaneServer.handler = nil
            try? FileManager.default.removeItem(at: folder)
            defaults.removePersistentDomain(forName: suite)
        }
        let store = AppStore(defaultServerURL: "http://lanes.local:8765",
                             cache: OfflineCache(directory: folder.appendingPathComponent("cache")),
                             guideStore: OfflineGuideStore(directory: folder.appendingPathComponent("guide")),
                             uploadQueue: UploadQueue(directory: folder.appendingPathComponent("queue")),
                             userDefaults: defaults, session: LaneServer.session())
        let fixture = """
        {"library":"my_cards","home":{"source":{"key":"mac","label":"Mac","host":"Office","name":"my_cards"},
         "tasks":[],"recent":[],"batch":"one","boxes":[]},
         "cards":[{"card_id":"A","batch":"one","player":"First","same_as":"O","edit_version":"a"},
                  {"card_id":"B","batch":"two","player":"Second","same_as":"O","edit_version":"b"}]}
        """
        let endpoint = "/api/duplicates/confirm"
        LaneServer.handler = { _, path, _ in (200, path == endpoint ? #"{"changed":1}"# : fixture) }
        await store.refresh()
        store.selectedFilter = .undecided
        store.selectedCardBatch = "one"
        let frozen = try #require(DuplicateSelection(cards: store.filteredCards, source: store.collectionSource,
                                                     libraryKey: store.state.home?.source.key))
        await store.decideDuplicates(frozen, duplicate: "rescan")
        #expect(LaneServer.requests(to: endpoint).isEmpty)
        store.selectedCardBatch = "two"
        await store.decideDuplicates(frozen, duplicate: "rescan")
        store.selectedCardBatch = "one"
        store.searchText = "Second"
        await store.decideDuplicates(frozen, duplicate: "copy")
        store.searchText = ""
        store.state.cards[0].editVersion = "new"
        await store.decideDuplicates(frozen, duplicate: "copy")
        store.state.cards[0].editVersion = "a"
        let other = try #require(DuplicateSelection(cards: store.filteredCards, source: "other", libraryKey: "mac"))
        await store.decideDuplicates(other, duplicate: "copy")
        #expect(LaneServer.requests(to: endpoint).isEmpty)
        await store.decideDuplicates(frozen, duplicate: "copy")
        let sent = LaneServer.requests(to: endpoint)
        #expect(sent.count == 1 && sent.first?["library_key"] as? String == "mac")
        #expect(sent.first?["_versions"] as? [String: String] == ["A": "a"])
    }

    @Test("Decodes the jobs of both lanes, the waiting cards, the AI grader and a card's AI grade")
    func decoding() throws {
        let json = """
        {
          "library": "/data/my_cards",
          "cards": [
            {"card_id": "box03-0001", "batch": "box03", "position": 1, "front_file": "images/box03/box03-0001_front.jpg",
             "ai_grade": "8", "ai_expected": "7.60", "ai_model": "convnextv2-psa-ordinal", "ai_probs": "…",
             "ai_prob_map": {"1": 0.0, "2": 0.0, "3": 0.01, "4": 0.02, "5": 0.05, "6": 0.12, "7": 0.25, "8": 0.4, "9": 0.13, "10": 0.02},
             "ai_ev": {"expected_value": 61.5, "expected_net": 24.5, "raw_value": 12.0, "fee": 25.0,
                       "p_profitable": 0.55, "p_8_plus": 0.55, "p_9_plus": 0.15, "p_covered": 0.92}},
            {"card_id": "box03-0002", "batch": "box03", "position": 2, "ai_grade": "", "ai_expected": "",
             "ai_model": "", "ai_prob_map": {}, "ai_ev": null}
          ],
          "settings": {"fee": 25.0, "min_gain": 50.0, "keep_value": 5.0, "auto": true, "notify": false,
                       "reader_url": "http://spark1:8001", "reader_model": "card-reader", "grader_url": "http://spark2:8010"},
          "reader": {"url": "http://spark1:8001", "model": "card-reader", "reachable": false, "detail": "refused", "checked_at": ""},
          "grader": {"url": "http://spark2:8010", "model": "convnextv2-psa-ordinal", "reachable": true,
                     "detail": "convnextv2-psa-ordinal on http://spark2:8010 (cuda, T=1.31, val MAE 0.62)",
                     "checked_at": "2026-11-22T10:00:00", "temperature": 1.31, "epoch": 14, "best_val_mae": 0.62},
          "jobs": {
            "scan": \(job(11, "Scan into box03", lane: "scan", kind: "scan", step: "crop", done: 34, total: 94,
                          log: ["Scanning the feeder at 300 dpi ...", "Cropping 30 of 94 ..."])),
            "work": \(job(10, "Label and score", lane: "work", kind: "pipeline", step: "read", done: 12, total: 166,
                          automatic: true))
          },
          "queue": \(queue("running", read: 154, grade: 166, cards: 166, step: "read", done: 12, total: 166)),
          "job": \(job(11, "Scan into box03", lane: "scan", kind: "scan", step: "crop", done: 34, total: 94)),
          "scanner": true,
          "defaults": {"resolution": 300, "url": "http://localhost:8001", "model": "card-reader",
                       "grader_url": "http://localhost:8010", "grader_model": "convnextv2-psa-ordinal"}
        }
        """
        let state = try JSONDecoder().decode(AppState.self, from: Data(json.utf8))

        let scan = try #require(state.jobs?.scan)
        #expect(scan.lane == "scan" && scan.kind == "scan" && scan.step == "crop" && !scan.automatic)
        #expect(scan.startedAt == "2026-11-22T10:00:00" && scan.finishedAt == "")
        // what the server counts goes before the "30 of 94" of the newest log line
        #expect(scan.counted?.done == 34 && scan.counted?.total == 94)
        #expect(abs((scan.progressFraction ?? 0) - 34.0 / 94.0) < 0.0001)
        let work = try #require(state.jobs?.work)
        #expect(work.isPipeline && work.automatic && work.step == "read" && work.lane == "work")
        #expect(state.jobs?[.scan] == scan && state.jobs?[.work] == work)

        let waiting = try #require(state.queue)
        #expect(waiting.state == .running && waiting.auto && waiting.cards == 166)
        #expect(waiting.waiting == QueueWaiting(measure: 0, read: 154, grade: 166))
        #expect(waiting.step == "read" && waiting.done == 12 && waiting.total == 166)
        #expect(waiting.blocked.isEmpty && waiting.retryIn == nil)

        #expect(state.grader?.reachable == true && state.grader?.bestValMae == 0.62 && state.grader?.epoch == 14)
        #expect(state.grader?.temperature == 1.31 && state.grader?.model == "convnextv2-psa-ordinal")
        #expect(state.settings.graderURL == "http://spark2:8010")
        #expect(state.defaults.graderURL == "http://localhost:8010" && state.defaults.graderModel == "convnextv2-psa-ordinal")
        #expect(state.defaults.readerURL == "http://localhost:8001" && state.defaults.resolution == 300)

        let graded = state.cards[0]
        #expect(graded.hasAIGrade && graded.aiGradeNumber == 8 && graded.aiExpectedGrade == 7.6)
        #expect(graded.aiModel == "convnextv2-psa-ordinal")
        #expect(graded.aiProbabilities.count == 10 && graded.aiProbabilities[7] == 0.4 && graded.aiProbabilities[0] == 0)
        #expect(graded.aiEV?.expectedNet == 24.5 && graded.aiEV?.p9Plus == 0.15 && graded.aiEV?.pCovered == 0.92)
        let ungraded = state.cards[1]
        #expect(!ungraded.hasAIGrade && ungraded.aiGradeNumber == nil && ungraded.aiProbabilities.isEmpty && ungraded.aiEV == nil)

        // the snapshot that is kept for when the server is out of reach holds all of it
        let copy = try JSONDecoder().decode(AppState.self, from: JSONEncoder().encode(state))
        #expect(copy == state)

        // a word for the queue that this app does not know yet, and a queue that waits
        let later = try JSONDecoder().decode(QueueStatus.self, from: Data(queue("thinking", cards: 3).utf8))
        #expect(later.state == .idle && later.stateName == "thinking")
        let held = try JSONDecoder().decode(
            QueueStatus.self, from: Data(queue("waiting", read: 149, cards: 149, blocked: ["read"], retryIn: 40).utf8)
        )
        #expect(held.state == .waiting && held.retryIn == 40)
        #expect(held.blocked == [QueueBlock(step: "read", reason: "the card reader does not answer")])
    }

    @Test("An older server's state and an old snapshot decode without lanes, queue, grader or AI grades")
    func olderServer() throws {
        let json = """
        {"library": "/tmp/my_cards", "cards": [{"card_id": "box01-0001", "batch": "box01", "position": 1}],
         "settings": {"fee": 25.0, "min_gain": 50.0, "keep_value": 5.0, "auto": true, "notify": false},
         "job": {"number": 4, "name": "Identify", "state": "running", "message": "", "log": ["Reading 10 of 40 ..."], "cancellable": true},
         "scanner": true, "defaults": {"resolution": 300}}
        """
        let state = try JSONDecoder().decode(AppState.self, from: Data(json.utf8))
        #expect(state.jobs == nil && state.queue == nil && state.grader == nil)
        #expect(state.settings.graderURL == "" && state.defaults.graderURL == "" && state.defaults.graderModel == "")
        let old = try #require(state.job)
        #expect(old.lane == "" && old.kind == "" && old.step == "" && old.total == 0 && !old.automatic && !old.isPipeline)
        // all that such a server says of its progress is in its log
        #expect(old.counted?.done == 10 && old.counted?.total == 40 && old.progressFraction == 0.25)
        let card = state.cards[0]
        #expect(card.aiGrade == "" && card.aiExpected == "" && card.aiProbMap.isEmpty && card.aiEV == nil && !card.hasAIGrade)

        // /api/jobs: the two lanes and the queue, and nothing of the cards
        let answer = "{\"scan\": null, \"work\": \(job(3, "Prices", lane: "work", kind: "tool")), \"queue\": \(queue("idle", cards: 0))}"
        let snapshot = try JSONDecoder().decode(JobsSnapshot.self, from: Data(answer.utf8))
        #expect(snapshot.jobs.scan == nil && snapshot.jobs.work?.name == "Prices" && snapshot.queue?.state == .idle)
    }

    @Test("The scanner's row: scanning, cropping with a count, done, failed, and put away")
    func scannerRow() {
        #expect(Activity.scannerRow(job: nil) == nil)

        var scan = JobStatus(
            number: 11, name: "Scan into box03", state: "running", message: "",
            log: ["Looking for the card scanner ...", "Scanning the feeder at 300 dpi ..."], cancellable: true,
            lane: "scan", kind: "scan", step: "scan"
        )
        var row = Activity.scannerRow(job: scan)
        #expect(row?.tone == .working && row?.title == "Scanning into box03")
        #expect(row?.detail == "Scanning the feeder at 300 dpi" && row?.fraction == nil && row?.actions == [.stop])

        scan.step = "crop"
        scan.done = 34
        scan.total = 94
        row = Activity.scannerRow(job: scan)
        #expect(row?.title == "Cropping 34 of 94" && row?.detail == "Scan into box03")
        #expect(abs((row?.fraction ?? 0) - 34.0 / 94.0) < 0.0001)
        // the connection is lost: the row says so in place of the job's own line
        #expect(Activity.scannerRow(job: scan, disconnected: true)?.detail.hasPrefix("Lost connection") == true)

        scan.state = "done"
        scan.cancellable = false
        scan.message = "94 cards added to box03; 2 to look at; 1 look like a card that is already in the library"
        row = Activity.scannerRow(job: scan)
        #expect(row?.tone == .done && row?.title == "94 cards added to box03")
        #expect(row?.detail == "2 to look at \u{00b7} 1 look like a card that is already in the library")
        #expect(row?.actions == [.dismiss] && row?.fraction == nil)
        // put away, it is gone until another job has something to say
        #expect(Activity.scannerRow(job: scan, dismissed: [row!.signature]) == nil)
        scan.number = 12
        #expect(Activity.scannerRow(job: scan, dismissed: [row!.signature]) != nil)

        scan.state = "failed"
        scan.message = "The card scanner was not found. Switch it on, check that it is connected by Wi-Fi or USB, and press Scan feeder again."
        row = Activity.scannerRow(job: scan)
        #expect(row?.tone == .failed && row?.title == "Scan into box03 failed")
        #expect(row?.detail.contains("Scan feeder again") == false)
        #expect(row?.detail.contains("Check jobs and Saved scans") == true)
        #expect(row?.log == scan.log && row?.actions == [.dismiss])

        // other ways in say what they are doing by their names
        let upload = JobStatus(number: 13, name: "Upload into card-show", state: "running", message: "", log: [],
                               cancellable: true, lane: "scan", kind: "upload")
        #expect(Activity.scannerRow(job: upload)?.title == "Uploading into card-show")
        let retry = JobStatus(number: 14, name: "Retry box02-20261119-100000", state: "running", message: "", log: [],
                              cancellable: false, lane: "scan", kind: "import")
        #expect(Activity.scannerRow(job: retry)?.title == "Retrying box02-20261119-100000")
        #expect(Activity.scannerRow(job: retry)?.actions.isEmpty == true)
    }

    @Test("The Label & score row: running, waiting for a server, paused, queued, and what ran last")
    func labelAndScoreRow() throws {
        let decoder = JSONDecoder()
        func queued(_ json: String) throws -> QueueStatus { try decoder.decode(QueueStatus.self, from: Data(json.utf8)) }

        #expect(Activity.labelAndScoreRow(job: nil, queue: nil) == nil)
        #expect(Activity.labelAndScoreRow(job: nil, queue: try queued(queue("idle", cards: 0))) == nil)

        // running: the step now, a bar, and how many cards still wait overall
        var work = JobStatus(
            number: 20, name: "Label and score", state: "running", message: "", log: ["Reading 166 cards ..."],
            cancellable: true, lane: "work", kind: "pipeline", automatic: true, step: "read", done: 34, total: 166
        )
        var row = Activity.labelAndScoreRow(
            job: work, queue: try queued(queue("running", read: 132, grade: 166, cards: 166, step: "read", done: 34, total: 166))
        )
        #expect(row?.tone == .working && row?.title == "Reading 34 of 166")
        #expect(row?.detail == "Label and score \u{00b7} 166 cards still to go" && row?.actions == [.stop])
        #expect(abs((row?.fraction ?? 0) - 34.0 / 166.0) < 0.0001)
        work.step = "price"
        work.done = 0
        work.total = 0
        work.log = ["Looking the prices up ..."]
        row = Activity.labelAndScoreRow(job: work, queue: nil)
        #expect(row?.title == "Checking sets and looking up prices" && row?.fraction == nil)
        work.step = "grade"
        work.done = 1200
        work.total = 1245
        #expect(Activity.labelAndScoreRow(job: work, queue: nil)?.title == "AI grading 1,200 of 1,245")
        work.step = "measure"
        #expect(Activity.labelAndScoreRow(job: work, queue: nil)?.title == "Measuring 1,200 of 1,245")

        // a tool of the Tools view runs in the same lane: it is named, and the queue is not its business
        let tool = JobStatus(number: 21, name: "Prices", state: "running", message: "", log: ["Looking the prices up ..."],
                             cancellable: false, lane: "work", kind: "tool")
        row = Activity.labelAndScoreRow(job: tool, queue: try queued(queue("queued", read: 5, cards: 5, retryIn: 3)))
        #expect(row?.title == "Looking the prices up" && row?.detail == "Prices" && row?.actions.isEmpty == true)

        // waiting: the reader does not answer
        let waiting = try queued(queue("waiting", read: 149, cards: 149, blocked: ["read"], retryIn: 40))
        row = Activity.labelAndScoreRow(job: nil, queue: waiting)
        #expect(row?.tone == .warn)
        #expect(row?.title == "149 cards wait for the card reader \u{2014} it does not answer.")
        #expect(row?.detail == "Asking again in 40 s." && row?.actions == [.checkNow, .dismiss])
        // both servers, a longer pause, and what the last run said
        work.state = "done"
        work.message = "149 cards not read, as the card reader does not answer: read them once it does"
        work.problem = "149 cards not read: the card reader does not answer (connection refused)"
        let both = try queued(queue("waiting", read: 149, grade: 160, cards: 160, blocked: ["read", "grade"], retryIn: 240))
        row = Activity.labelAndScoreRow(job: work, queue: both)
        #expect(row?.title == "160 cards wait for the card reader and the AI grader \u{2014} they do not answer.")
        // what the last run said of it is not said again: it is in the row's log
        #expect(row?.detail == "Asking again in 4 min." && row?.log == work.log)
        let one = try queued(queue("waiting", grade: 1, cards: 1, blocked: ["grade"], retryIn: 0))
        row = Activity.labelAndScoreRow(job: nil, queue: one)
        #expect(row?.title == "1 card waits for the AI grader \u{2014} it does not answer." && row?.detail == "Asking again now.")
        // put away, it stays away until more cards wait
        let waitingRow = try #require(Activity.labelAndScoreRow(job: nil, queue: waiting))
        #expect(Activity.labelAndScoreRow(job: nil, queue: waiting, dismissed: [waitingRow.signature]) == nil)
        let more = try queued(queue("waiting", read: 243, cards: 243, blocked: ["read"], retryIn: 40))
        #expect(Activity.labelAndScoreRow(job: nil, queue: more, dismissed: [waitingRow.signature])?.title.hasPrefix("243 cards") == true)

        // paused: the library does not go on by itself
        let paused = try queued(queue("paused", read: 149, cards: 149, auto: false))
        row = Activity.labelAndScoreRow(job: nil, queue: paused)
        #expect(row?.tone == .quiet && row?.title == "149 cards wait to be read. Automatic labelling is off.")
        #expect(row?.detail == "" && row?.actions == [.runNow, .dismiss])
        let mixed = try queued(queue("paused", read: 12, grade: 149, cards: 149, auto: false))
        row = Activity.labelAndScoreRow(job: nil, queue: mixed)
        #expect(row?.title == "149 cards wait to be labelled and scored. Automatic labelling is off.")
        #expect(row?.detail == "12 to read \u{00b7} 149 to AI grade")

        // queued: with a time the server goes on by itself; without one it waits for a button
        row = Activity.labelAndScoreRow(job: nil, queue: try queued(queue("queued", measure: 8, read: 8, grade: 8, cards: 8, retryIn: 4)))
        #expect(row?.tone == .quiet && row?.title == "8 cards queued" && row?.detail == "Label and score starts in 4 s")
        #expect(row?.actions.isEmpty == true)
        row = Activity.labelAndScoreRow(job: nil, queue: try queued(queue("queued", grade: 30, cards: 30)))
        #expect(row?.title == "30 cards wait for an AI grade." && row?.actions == [.runNow, .dismiss])

        // what ran last: a problem is a warning, a clean run one quiet line, a failure red with its log
        let idle = try queued(queue("idle", cards: 0))
        work.problem = "3 cards could not be read"
        work.message = "91 of 94 identified; 3 cards could not be read yet: they are read the next time"
        row = Activity.labelAndScoreRow(job: work, queue: idle)
        #expect(row?.tone == .warn && row?.title == "Label and score finished with a problem")
        #expect(row?.detail == "3 cards could not be read" && row?.actions == [.dismiss])
        work.problem = ""
        work.message = "94 of 94 identified; prices found for 80 of 94; 3 to set aside; 94 AI graded"
        row = Activity.labelAndScoreRow(job: work, queue: idle)
        #expect(row?.tone == .done && row?.title == "Label and score done")
        #expect(row?.detail == "94 of 94 identified \u{00b7} prices found for 80 of 94 \u{00b7} 3 to set aside \u{00b7} 94 AI graded")
        #expect(Activity.labelAndScoreRow(job: work, queue: idle, dismissed: [row!.signature]) == nil)
        // the server looked by itself and found nothing to do: not worth a row
        work.message = "Nothing to do"
        #expect(Activity.labelAndScoreRow(job: work, queue: idle) == nil)
        work.automatic = false
        #expect(Activity.labelAndScoreRow(job: work, queue: idle)?.detail == "Nothing to do")
        work.state = "failed"
        work.message = "PriceDbError: the price database is locked"
        work.log = ["Looking the prices up ...", "Traceback ..."]
        row = Activity.labelAndScoreRow(job: work, queue: paused)
        #expect(row?.tone == .failed && row?.title == "Label and score failed" && row?.log.count == 2)

        #expect(Activity.pause(40) == "40 s" && Activity.pause(89) == "89 s" && Activity.pause(600) == "10 min")
        #expect(Activity.cards(1) == "1 card" && Activity.cards(1245) == "1,245 cards")
        #expect(Activity.plain("Reading 40 cards ...") == "Reading 40 cards")
    }

    @Test("A grade hold survives caching, suppresses stale estimates and leaves personal values and the feeder alone")
    func gradeHold() throws {
        func decoded(_ flag: String, action: String = "inspect") throws -> Card {
            let json = #"""
            {"card_id":"held","front_file":"front.jpg","back_file":"back.jpg","batch":"box",
             "ai_grade":"10","ai_expected":"9.8","ai_prob_map":{"10":1},"scan_grade":"10",
             "price_ungraded":"8.00","value":"11.00","grading_status":"returned",
             "worth_grading":true,"grading_gain":"100","long_shot":true,"long_gain":"300",
             "review_summary":{"source":"ai","grade":10,"recommendation":"Consider grading","reason":"Stale",
               "interval":{"low":9,"high":10,"share":1},
               "comparison":{"grade":10,"fee":2000,"above_limit":false,"gain":9000}},
             "grade_review":{"action":"\#(action)","front_corners":4,"back_corners":2,"prediction":10,
               "advice":"Check both back corners.","explanation":{"factors":false}\#(flag)}}
            """#
            let card = try JSONDecoder().decode(Card.self, from: Data(json.utf8))
            return try JSONDecoder().decode(Card.self, from: JSONEncoder().encode(card))
        }
        let stale = try decoded("")
        #expect(stale.gradeReview?.aiPaused == nil && stale.hasAIGrade && stale.review.grade == 10)
        #expect(stale.review.comparison == nil && stale.gradingGainAmount == nil)
        let supported = #"""
        {"card_id":"complete","front_file":"f.jpg","back_file":"b.jpg","ai_grade":"10","scan_grade":"10",
         "submission_eligible":true,"price_unconfirmed":false,"price_ungraded":"8","price_psa10":"118",
         "judged_grade":"10","judged_price":"118","grading_gain":"90",
         "review_summary":{"source":"ai","grade":10,"recommendation":"Consider grading","reason":"Complete",
           "comparison":{"grade":10,"price":11800,"raw":800,"fee":2000,"above_limit":false,"gain":9000}},
         "grade_review":{"action":"inspect","edge_status":"clear","front_corners":4,"back_corners":4}}
        """#
        let complete = try JSONDecoder().decode(Card.self, from: Data(supported.utf8))
        let ordinary = try JSONDecoder().decode(Card.self, from: JSONEncoder().encode(complete))
        #expect(ordinary.gradeReview?.aiPaused == nil && ordinary.hasAIGrade && ordinary.review.grade == 10)
        #expect(ordinary.review.comparison?.gain == 9000)
        #expect(ordinary.submissionGainAmount == 90)
        let permitted = try decoded(#","ai_paused":false"#)
        #expect(permitted.gradeReview?.aiPaused == false && permitted.canRequestAIGrade)
        let verify = try decoded(#","ai_paused":false"#, action: "verify")
        #expect(verify.aiGradingPaused && !verify.hasAIGrade && verify.review.grade == nil)
        #expect(verify.gradeAction(expanded: false) == .verify)
        for value in ["true", "null", "0", "1", #""false""#, "[]", "{}"] {
            var card = try decoded(#","ai_paused":\#(value)"#)
            #expect(card.gradeReview?.aiPaused == true && card.gradeReview?.backCorners == 2)
            #expect(card.aiGradingPaused && !card.automaticGradingPaused)
            #expect(!card.canRequestAIGrade && !card.canBatchAIGrade && !card.hasAIGrade)
            #expect(card.aiGradeNumber == nil && card.aiExpectedGrade == nil && card.aiProbabilities.isEmpty)
            #expect(card.review.source == .none && card.review.grade == nil && card.review.interval == nil)
            #expect(card.review.comparison == nil && card.review.reason == "Check both back corners.")
            #expect(CardLogic.primaryGrade(of: card) == nil && CardLogic.scanEstimateLabel(card) == nil)
            let eligible = Card(cardId: "other", frontFile: "other.jpg", aiGrade: "7")
            #expect(card.gradingGainAmount == nil && card.longGainAmount == nil)
            for filter in [CardFilter.top, .notAIGraded, .aiGraded, .worth, .longshot] {
                let matches = CardLogic.filterAndSort(cards: [card], search: "", batch: "", filter: filter,
                                                      sort: .scan, activeSet: nil)
                #expect(matches.isEmpty)
            }
            for sort in [CardSort.grade, .aiGrade] {
                let sorted = CardLogic.filterAndSort(cards: [card, eligible], search: "", batch: "", filter: .all,
                                                     sort: sort, activeSet: nil)
                #expect(sorted.first?.cardId == "other")
            }
            card.ownGrade = "6"
            #expect(card.review.source == .owner && card.review.grade == 6 && CardLogic.primaryGrade(of: card) == 6)
            #expect(card.value == "11.00" && card.priceUngraded == "8.00" && card.gradingStatus == "returned")
        }
    }

    @Test("Held copies are excluded from per-box AI work and a late response cannot lift a hold")
    @MainActor func gradeHoldRequests() async throws {
        try await withStore { store in
            let json = #"""
            {"cards":[{"card_id":"a","batch":"box","front_file":"f","grade_review":{"ai_paused":true}},
                      {"card_id":"b","batch":"box","front_file":"f","grade_review":{"action":"verify"}},
                      {"card_id":"c","batch":"box","front_file":"f","grade_review":{"ai_paused":"false"}},
                      {"card_id":"d","batch":"box","front_file":"f","miscut":"marked"},
                      {"card_id":"e","batch":"box","front_file":"f","protection":"detected"},
                      {"card_id":"f","batch":"other","front_file":"f","grade_review":{"ai_paused":false}}]}
            """#
            store.state = try JSONDecoder().decode(AppState.self, from: Data(json.utf8))
            store.connectionStatus = .online
            store.toolsBatch = "box"
            let group = PhysicalCopies(cardIDs: ["a","f"], leaders: ["a","f"], measured: 2, limit: 10)
            #expect(store.comparableLeaders(group).isEmpty)
            #expect(store.waitingCount(step: "grade", batch: "box") == 0)
            #expect(store.waitingCount(step: "grade") == 1)
            #expect(store.waitingCount(step: "measure", batch: "box") == 4)
            for id in ["a", "b", "c", "d", "e", "missing"] {
                #expect(await store.aiGradeCard(id) == false)
                #expect(LaneServer.requests(to: "/api/card/\(id)/ai_grade").isEmpty)
            }
            await store.startAIGrade(redo: false)
            await store.startAIGrade(redo: true)
            #expect(LaneServer.requests(to: "/api/ai_grade").isEmpty)
            var delayed = LaneServer.delayNext("/api/card/f/ai_grade").makeAsyncIterator()
            let request = Task { await store.aiGradeCard("f") }
            let finish = try #require(await delayed.next())
            store.state.cards[5].gradeReview = store.state.cards[0].gradeReview
            finish(200, #"{"card_id":"f","front_file":"f","ai_grade":"10"}"#)
            #expect(await request.value == false)
            #expect(store.state.cards[5].aiGradingPaused && store.aiGradingCardIds.isEmpty)
        }
    }

    @MainActor @Test("A single-card regrade invalidates both directions until the queue and offline snapshot agree")
    func regradeSubmission() async throws {
        func submitted(_ grade: String) throws -> Card {
            let eligible = grade == "8"
            let row: [String: Any] = [
                "card_id": "graded", "batch": "box", "front_file": "f.jpg", "back_file": "b.jpg",
                "price_product": "entered by hand", "price_ungraded": "10", "price_psa8": "150",
                "price_unconfirmed": false, "submission_eligible": eligible, "triage": "submit",
                "scan_grade": "9", "ai_grade": grade, "judged_grade": eligible ? "8" : "",
                "judged_price": eligible ? "150" : "", "grading_gain": eligible ? "115" : ""
            ]
            return try JSONDecoder().decode(Card.self, from: JSONSerialization.data(withJSONObject: row))
        }
        func totals(_ grade: String) -> SubmissionTotals {
            SubmissionTotals(cards: 1, fees: "25", rawValue: "10", gradedValue: grade == "8" ? "150" : "10",
                             net: grade == "8" ? "115" : "-25")
        }
        for (before, after) in [("8", "7"), ("7", "8")] {
            try await withStore { store in
                let replacement = try submitted(after)
                let update = String(decoding: try JSONEncoder().encode(replacement), as: UTF8.self)
                store.state.cards = [try submitted(before)]
                store.state.submission = totals(before)
                #expect(store.submissionNet == (before == "8" ? 115 : -25))
                LaneServer.handler = { method, path, _ in
                    (method == "POST" && path == "/api/card/graded/ai_grade") ? (200, update) : (503, "{}")
                }
                #expect(await store.aiGradeCard("graded"))
                #expect(store.submissionCount == 1 && store.submissionValuesHeld && store.submissionNet == nil)
                #expect(store.state.cards.first?.aiGrade == after && store.state.submission == nil)
                #expect(await store.exportSubmissionCSV(notify: false) == nil)
                #expect(LaneServer.requests(to: "/api/card/graded/ai_grade").count == 1)
                let cache = try #require(await store.cache.loadSnapshot())
                #expect(cache.state.submission == nil && cache.state.cards.first?.aiGrade == after)
                var fresh = cache.state
                fresh.submission = totals(after)
                let snapshot = String(decoding: try JSONEncoder().encode(fresh), as: UTF8.self)
                LaneServer.handler = { _, path, _ in path == "/api/state" ? (200, snapshot) : (503, "{}") }
                await store.refresh()
                #expect(!store.submissionValuesHeld && store.submissionNet == (after == "8" ? 115 : -25))
                let saved = try #require(await store.cache.loadSnapshot())
                #expect(saved.state.submission == fresh.submission && saved.state.cards.first?.aiGrade == after)
            }
        }
    }

    @Test("Cards are filtered and sorted by their AI grade")
    func aiGradeFiltersAndSort() {
        let cards = [
            Card(cardId: "a", aiGrade: "8", aiExpected: "7.60"),
            Card(cardId: "b"),
            Card(cardId: "c", aiGrade: "8", aiExpected: "8.20"),
            Card(cardId: "d", aiGrade: "10", aiExpected: "9.40"),
            Card(cardId: "e", duplicate: "rescan", aiGrade: "9", aiExpected: "9.00"),
            Card(cardId: "f", aiGrade: "9"),
        ]
        func ids(_ filter: CardFilter, _ sort: CardSort = .scan) -> [String] {
            CardLogic.filterAndSort(cards: cards, search: "", batch: "", filter: filter, sort: sort, activeSet: nil)
                .map(\.cardId)
        }
        #expect(ids(.aiGraded) == ["a", "c", "d", "f"])   // a rescan is no card of its own
        #expect(ids(.notAIGraded) == ["b"])
        // by the grade that it expects on average, which tells two 8s apart; a grade without
        // one counts as itself; the cards that it has not graded come last
        #expect(ids(.all, .aiGrade) == ["d", "f", "c", "a", "b"])
        #expect(CardFilter.aiGraded.label == "Has an AI grade" && CardFilter.notAIGraded.label == "Not AI graded")
        #expect(CardSort.aiGrade.label == "AI grade, highest first")
    }

    @Test("The client asks for both lanes, stops a lane, and reaches the AI grader; an older server is asked for its one job")
    func clientEndpoints() async throws {
        defer { LaneServer.handler = nil }
        LaneServer.forget()
        let client = APIClient(baseURL: URL(string: "http://lanes.local:8765")!, session: LaneServer.session())
        let labelling = job(20, "Label and score", lane: "work", kind: "pipeline", step: "read", done: 3, total: 9, automatic: true)

        LaneServer.handler = { method, path, _ in
            switch (method, path) {
            case ("GET", "/api/jobs"):
                return (200, "{\"scan\": null, \"work\": \(labelling), \"queue\": \(queue("running", read: 6, cards: 9, step: "read", done: 3, total: 9))}")
            case ("POST", "/api/cancel"):
                return (200, labelling)
            case ("GET", "/api/grader"):
                return (200, "{\"url\": \"http://spark2:8010\", \"model\": \"convnextv2\", \"reachable\": false, \"detail\": \"timed out\", \"checked_at\": \"\", \"temperature\": null, \"epoch\": null, \"best_val_mae\": null}")
            case ("POST", "/api/prices"), ("POST", "/api/prices/box"):
                return (200, job(22, "Prices", lane: "work", kind: "tool"))
            case ("POST", "/api/ai_grade"):
                return (200, job(21, "AI grade (box03)", lane: "work", kind: "tool"))
            case ("POST", "/api/card/box03-0001/ai_grade"):
                return (200, "{\"card_id\": \"box03-0001\", \"ai_grade\": \"9\", \"ai_expected\": \"8.71\", \"ai_prob_map\": {\"9\": 0.6, \"8\": 0.3, \"10\": 0.1}, \"ai_ev\": null}")
            default:
                return (404, "{\"error\": \"Not found\"}")
            }
        }
        let lanes = try #require(try await client.fetchJobs())
        #expect(lanes.jobs.scan == nil && lanes.jobs.work?.isPipeline == true && lanes.queue?.state == .running)
        // the job that an upload waits for is the scan lane's: the cards being read do not hold it up
        #expect(try await client.currentJob() == nil)

        _ = try await client.cancelJob(lane: .work)
        #expect(LaneServer.requests(to: "/api/cancel").last?["lane"] as? String == "work")
        _ = try await client.cancelJob(lane: .scan)
        #expect(LaneServer.requests(to: "/api/cancel").last?["lane"] as? String == "scan")
        let displayed = try JSONDecoder().decode(JobStatus.self, from: Data(scanResult("my-pass", number: 27).utf8))
        _ = try await client.cancelJob(lane: .scan, displayed: displayed)
        #expect(LaneServer.requests(to: "/api/cancel").last?["request_id"] as? String == "my-pass")
        #expect(LaneServer.requests(to: "/api/cancel").last?["number"] as? Int == 27)

        let grader = try await client.fetchGrader(refresh: true)
        #expect(grader.reachable == false && grader.detail == "timed out" && grader.bestValMae == nil)
        _ = try await client.startPrices(redo: true, batch: "box03")
        #expect(LaneServer.requests(to: "/api/prices/box").last?["batch"] as? String == "box03")
        #expect(LaneServer.requests(to: "/api/prices/box").last?["redo"] as? Bool == true)
        _ = try await client.startPrices(redo: false)
        #expect(LaneServer.requests(to: "/api/prices").last?["redo"] as? Bool == false)
        _ = try await client.startAIGrade(batch: "box03", redo: false)
        #expect(LaneServer.requests(to: "/api/ai_grade").last?["batch"] as? String == "box03")
        #expect(LaneServer.requests(to: "/api/ai_grade").last?["redo"] as? Bool == false)
        _ = try await client.startAIGrade(batch: "", redo: true)
        #expect(LaneServer.requests(to: "/api/ai_grade").last?["batch"] == nil)
        #expect(LaneServer.requests(to: "/api/ai_grade").last?["redo"] as? Bool == true)
        let card = try await client.aiGradeCard("box03-0001")
        #expect(card.aiGradeNumber == 9 && card.aiExpectedGrade == 8.71 && card.aiProbabilities[8] == 0.6)

        // a server from before the lanes does not know /api/jobs: its one job is asked for instead
        LaneServer.handler = { method, path, _ in
            switch (method, path) {
            case ("GET", "/api/job"):
                return (200, "{\"number\": 4, \"name\": \"Identify\", \"state\": \"running\", \"message\": \"\", \"log\": [], \"cancellable\": true}")
            default:
                return (404, "{\"error\": \"Not found\"}")
            }
        }
        #expect(try await client.fetchJobs() == nil)
        #expect(try await client.currentJob()?.name == "Identify")
    }

    @Test("The phone's captures upload while \"Label and score\" runs, and wait only for a scan")
    func uploadsWhileTheCardsAreRead() async throws {
        defer { LaneServer.handler = nil }
        LaneServer.forget()
        let folder = FileManager.default.temporaryDirectory.appendingPathComponent("lanes-\(UUID().uuidString)", isDirectory: true)
        defer { try? FileManager.default.removeItem(at: folder) }
        let waiting = UploadQueue(directory: folder)
        let destination = CaptureDestination.sample("http://lanes.local:8765")
        let capture = try await waiting.add(
            batch: "card-show", cards: [CapturedCard(front: Data([0xFF, 0xD8, 0x01, 0xFF, 0xD9]))], singleSided: true,
            secondLook: false, destination: destination
        )[0]
        let client = APIClient(baseURL: URL(string: "http://lanes.local:8765")!, session: LaneServer.session())

        // the work lane is busy the whole time; the scan lane is free, then takes the upload in
        let labelling = job(20, "Label and score", lane: "work", kind: "pipeline", step: "read", done: 3, total: 9, automatic: true)
        let taking = Counter()
        LaneServer.handler = { method, path, _ in
            switch (method, path) {
            case ("GET", "/api/ping"):
                return (200, #"{"ok":true,"library":"/cards"}"#)
            case ("GET", "/api/jobs"):
                let scan: String
                switch taking.value {
                case 0: scan = "null"
                case 1:
                    taking.add()
                    scan = job(31, "Upload into card-show", lane: "scan", kind: "upload", uploadId: capture.id)
                default:
                    scan = job(31, "Upload into card-show", lane: "scan", kind: "upload", state: "done",
                               message: "1 card added to card-show", uploadId: capture.id)
                }
                return (200, "{\"scan\": \(scan), \"work\": \(labelling), \"queue\": \(queue("running", read: 6, cards: 9))}")
            case ("POST", "/api/upload"):
                taking.add()
                return (200, job(31, "Upload into card-show", lane: "scan", kind: "upload", uploadId: capture.id))
            default:
                return (404, "{\"error\": \"Not found\"}")
            }
        }
        var stop = await UploadQueueRunner.run(queue: waiting, transport: client, retryFailed: false,
                                           destination: destination, pollEvery: .milliseconds(2))
        #expect(stop == .finished)
        #expect(await waiting.captures().isEmpty)
        #expect(LaneServer.requests(to: "/api/upload").count == 1)
        #expect(LaneServer.requests(to: "/api/upload").first?["upload_id"] as? String == capture.id)

        // a scan of the feeder is in the same lane as an upload: that one is waited for
        _ = try await waiting.add(
            batch: "card-show", cards: [CapturedCard(front: Data([0xFF, 0xD8, 0x02, 0xFF, 0xD9]))], singleSided: true,
            secondLook: false, destination: destination
        )
        LaneServer.forget()
        LaneServer.handler = { method, path, _ in
            (method, path) == ("GET", "/api/jobs")
                ? (200, "{\"scan\": \(job(32, "Scan into box03", lane: "scan", kind: "scan", step: "scan")), \"work\": null, \"queue\": \(queue("idle", cards: 0))}")
                : (404, "{\"error\": \"Not found\"}")
        }
        stop = await UploadQueueRunner.run(queue: waiting, transport: client, retryFailed: false,
                                           destination: destination, pollEvery: .milliseconds(2))
        #expect(stop == .busy("Scan into box03"))
        #expect(await waiting.captures().count == 1 && LaneServer.requests(to: "/api/upload").isEmpty)
    }

    @Test("The store: scanning is free while the cards are read, tools are not; an older server's one job holds up both")
    @MainActor
    func lanesInTheStore() async throws {
        defer { LaneServer.handler = nil }
        LaneServer.forget()
        let folder = FileManager.default.temporaryDirectory.appendingPathComponent("lanes-\(UUID().uuidString)", isDirectory: true)
        defer { try? FileManager.default.removeItem(at: folder) }
        let suite = "LanesTests.\(UUID().uuidString)"
        let defaults = UserDefaults(suiteName: suite)!
        defer { defaults.removePersistentDomain(forName: suite) }
        let store = AppStore(
            defaultServerURL: "http://lanes.local:8765",
            cache: OfflineCache(directory: folder.appendingPathComponent("cache")),
            guideStore: OfflineGuideStore(directory: folder.appendingPathComponent("guide")),
            uploadQueue: UploadQueue(directory: folder.appendingPathComponent("queue")),
            userDefaults: defaults,
            session: LaneServer.session()
        )

        // Pausing automation should not pin a banner above the library or cover a failed job.
        store.queue = try JSONDecoder().decode(QueueStatus.self, from: Data(queue("paused", read: 4, cards: 4, auto: false).utf8))
        #expect(store.labelAndScoreRow()?.tone == .quiet)
        #expect(store.labelAndScoreRow(includePaused: false) == nil)
        let failure = job(19, "Price", lane: "work", kind: "price", state: "failed", message: "Try again")
        store.jobs.work = try JSONDecoder().decode(JobStatus.self, from: Data(failure.utf8))
        #expect(store.labelAndScoreRow(includePaused: false)?.tone == .failed)
        store.jobs = LaneJobs()
        store.queue = nil

        let labelling = job(20, "Label and score", lane: "work", kind: "pipeline", step: "read", done: 3, total: 9, automatic: true)
        let reading = queue("running", read: 6, grade: 9, cards: 9, step: "read", done: 3, total: 9)

        // the cards of the last stack are being read: the scanner is free, the tools are not
        LaneServer.handler = { method, path, _ in
            switch (method, path) {
            case ("GET", "/api/state"):
                return (200, state(jobs: "{\"scan\": null, \"work\": \(labelling)}", queue: reading))
            case ("GET", "/api/jobs"):
                return (200, "{\"scan\": null, \"work\": \(labelling), \"queue\": \(reading)}")
            case ("GET", "/api/ping"): return (200, guardedPing)
            case ("GET", "/api/scanners/v1"): return (200, scannerList)
            case ("POST", "/api/scan/v1"):
                return (200, job(21, "Scan into box03", lane: "scan", kind: "scan"))
            case ("POST", "/api/cancel"):
                return (200, labelling)
            default:
                return (404, "{\"error\": \"Not found\"}")
            }
        }
        await store.refresh()
        #expect(store.connectionStatus.isOnline && store.hasLanes)
        #expect(!store.isScanLaneBusy && store.isWorkLaneBusy)
        #expect(!store.canScan && store.canFindScanners && LaneServer.requests(to: "/api/scanners/v1").isEmpty)
        await store.loadScanners(notify: false)
        #expect(store.canScan && store.canTakeCardsIn && !store.canRunTools)
        #expect(store.scannerRow == nil)
        #expect(store.labelAndScoreRow()?.title == "Reading 3 of 9")
        // the whole library's counts are the server's; a box's are counted from its cards
        #expect(store.waitingCount(step: "read") == 6 && store.waitingCount(step: "grade") == 9)
        #expect(store.waitingCount(step: "read", batch: "box03") == 1 && store.waitingCount(step: "read", batch: "box04") == 0)
        #expect(store.waitingCount(step: "measure", batch: "box04") == 1 && store.waitingCount(step: "grade", batch: "box04") == 0)
        #expect(store.waitingCount(step: "grade", batch: "box03") == 1)

        // the next stack goes in meanwhile: both lanes are busy then
        store.scanBatch = "box03"
        let review = try #require(store.reviewFeeder())
        await store.startScan(confirmed: review)
        #expect(store.isScanLaneBusy && store.isWorkLaneBusy && !store.canScan)
        #expect(store.scannerRow?.title == "Scanning into box03")
        #expect(LaneServer.requests(to: "/api/scan/v1").last?["batch"] as? String == "box03")
        // stopping says which lane
        await store.cancelJob(in: .work)
        #expect(LaneServer.requests(to: "/api/cancel").last?["lane"] as? String == "work")

        // cards wait for the reader: the seconds are counted on between two looks at the server
        let held = queue("waiting", read: 6, cards: 6, blocked: ["read"], retryIn: 40)
        LaneServer.handler = { method, path, _ in
            (method, path) == ("GET", "/api/state")
                ? (200, state(jobs: "{\"scan\": null, \"work\": null}", queue: held))
                : (404, "{\"error\": \"Not found\"}")
        }
        await store.refresh()
        #expect(!store.isScanLaneBusy && !store.isWorkLaneBusy && store.canRunTools)
        #expect(store.queue?.retryIn == 40)
        #expect(store.queue(at: store.queueAskedAt.addingTimeInterval(15))?.retryIn == 25)
        #expect(store.queue(at: store.queueAskedAt.addingTimeInterval(90))?.retryIn == 0)
        let row = try #require(store.labelAndScoreRow(at: store.queueAskedAt.addingTimeInterval(15)))
        #expect(row.title == "6 cards wait for the card reader \u{2014} it does not answer." && row.detail == "Asking again in 25 s.")
        store.dismiss(row)
        #expect(store.labelAndScoreRow() == nil)

        // a server from before the lanes: its one job holds up scanning and the tools alike
        LaneServer.handler = { method, path, _ in
            (method, path) == ("GET", "/api/state")
                ? (200, state(jobs: nil, queue: nil, legacy: "{\"number\": 4, \"name\": \"Identify\", \"state\": \"running\", \"message\": \"\", \"log\": [\"Reading 10 of 40 ...\"], \"cancellable\": true}"))
                : (404, "{\"error\": \"Not found\"}")
        }
        await store.refresh()
        #expect(!store.hasLanes && store.isScanLaneBusy && store.isWorkLaneBusy && !store.canScan && !store.canRunTools)
        #expect(store.scannerRow == nil && store.labelAndScoreRow()?.title == "Reading 10 of 40")
        #expect(store.labelAndScoreRow()?.fraction == 0.25)
        // ... and its scan is the scanner's row
        LaneServer.handler = { method, path, _ in
            (method, path) == ("GET", "/api/state")
                ? (200, state(jobs: nil, queue: nil, legacy: "{\"number\": 5, \"name\": \"Scan into box03\", \"state\": \"running\", \"message\": \"\", \"log\": [], \"cancellable\": true}"))
                : (404, "{\"error\": \"Not found\"}")
        }
        await store.refresh()
        #expect(store.scannerRow?.title == "Scanning into box03" && store.isWorkLaneBusy)
        // such a server does not say how its cards stand: the unread ones wait for a button
        LaneServer.handler = { method, path, _ in
            (method, path) == ("GET", "/api/state")
                ? (200, state(jobs: nil, queue: nil))
                : (404, "{\"error\": \"Not found\"}")
        }
        await store.refresh()
        #expect(store.queue == nil && store.waitingCount(step: "read") == 1)
        #expect(store.labelAndScoreRow()?.title == "1 card waits to be read." && store.labelAndScoreRow()?.actions == [.runNow, .dismiss])
    }

    @Test("Ownership holds gate measure, grade, rescan, rotate, swap and cleanup without a queue tile while preserving positive controls")
    @MainActor func ownershipHoldsWithoutQueueTiles() async throws {
        try await withStore { store in
            let snapshot = #"""
            {"library":"/cards",
             "home":{"source":{"key":"lib-a","name":"Cards","host":"mac","label":"Mac"},
                     "tasks":[],"boxes":[],"batch":"box01","recent":[]},
             "cards":[
               {"card_id":"reused","batch":"box01","card_code":"1989-UD-1","player":"KEN GRIFFEY JR",
                "front_file":"f1.jpg","back_file":"b1.jpg","scanned_at":"t1","edit_version":"v1",
                "shared_image":true,"shared_faces":"reused front · other back",
                "grade_review":{"ai_paused":false,"action":"measure"}},
               {"card_id":"disputed","batch":"box01","card_code":"1989-UD-2","player":"RANDY JOHNSON",
                "front_file":"f2.jpg","back_file":"b2.jpg","scanned_at":"t2","edit_version":"v1",
                "page_dispute":true,"shared_faces":"disputed front · other front",
                "grade_review":{"ai_paused":false,"action":"measure"}},
               {"card_id":"orig","batch":"box01","card_code":"1989-UD-3","player":"NOLAN RYAN",
                "front_file":"f3.jpg","back_file":"b3.jpg","scanned_at":"t3","edit_version":"v1",
                "grade_review":{"ai_paused":false,"action":"measure"}},
               {"card_id":"rescan1","batch":"box01","card_code":"1989-UD-3","player":"NOLAN RYAN",
                "front_file":"f4.jpg","back_file":"b4.jpg","scanned_at":"t4","edit_version":"v1",
                "duplicate":"rescan","same_as":"orig",
                "shared_image":true,"shared_faces":"rescan1 back · peer front"},
               {"card_id":"verify_only","batch":"box01","card_code":"1989-UD-4","player":"CAL RIPKEN",
                "front_file":"f5.jpg","back_file":"b5.jpg","scanned_at":"t5","edit_version":"v1",
                "grade_review":{"ai_paused":true,"action":"verify"}},
               {"card_id":"copy1","batch":"box01","card_code":"1989-UD-3","player":"NOLAN RYAN",
                "front_file":"f6.jpg","back_file":"b6.jpg","scanned_at":"t6","edit_version":"v1",
                "duplicate":"copy","same_as":"orig",
                "grade_review":{"ai_paused":false,"action":"rescan"}}
             ]}
            """#
            store.state = try JSONDecoder().decode(AppState.self, from: Data(snapshot.utf8))
            store.connectionStatus = .online

            let reused = try #require(store.card(withId: "reused"))
            let disputed = try #require(store.card(withId: "disputed"))
            let orig = try #require(store.card(withId: "orig"))
            let verifyOnly = try #require(store.card(withId: "verify_only"))
            let copy1 = try #require(store.card(withId: "copy1"))

            // Direct card flags and linked-rescan partner flags surface via sharedImageIssue without any queue tile.
            #expect(store.sharedImageIssue(for: reused)?.contains("reused front · other back") == true)
            #expect(store.sharedImageIssue(for: reused)?.contains("Restore separate images") == true)
            #expect(store.sharedImageIssue(for: disputed)?.contains("original image") == true)
            #expect(store.sharedImageIssue(for: disputed)?.contains("disputed front · other front") == true)
            #expect(store.sharedImageIssue(for: orig)?.contains("rescan1 back · peer front") == true)
            // Unlinked separate copy (duplicate == "copy") and unshared verify card stay distinct.
            #expect(store.sharedImageIssue(for: copy1) == nil)
            #expect(store.sharedImageIssue(for: verifyOnly) == nil)

            // Every disputed/shared/linked card is blocked across measure, grade, own_grade, rescan, rotate, swap, read and grading center.
            for card in [reused, disputed, orig] {
                #expect(!store.canMeasureCard(card))
                #expect(!store.canRequestAIGrade(for: card))
                #expect(!store.canBatchAIGrade(for: card))
                #expect(!store.canTransformScan(card))
                #expect(!store.canPrepareRescan(card))
                #expect(store.requiresNonFeederCapture(card))
                #expect(store.gradeAction(for: card, expanded: false) == .verify)
                #expect(store.gradeAction(for: card, expanded: true) == .verify)
                await #expect(throws: APIError.self) { _ = try await store.startMeasurementPreview(.card(card.cardId)) }
                #expect(await store.aiGradeCard(card.cardId) == false)
                #expect(await store.updateCard(card.cardId, changes: ["own_grade": "9"]) == false)
                await store.rotateCard(card.cardId, side: "front", degrees: 90)
                await store.swapCard(card.cardId)
                #expect(await store.readCardOnDevice(card.cardId) == false)
                await #expect(throws: APIError.self) { try await store.readMissingIdentities(cardID: card.cardId) }
                store.prepareRescan(for: card)
                #expect(store.preparedRescanID == nil)
                #expect(store.gradingBlockReason(for: .add(card.cardId), proposed: []) != nil)
                #expect(store.gradingBlockReason(for: .queue([card.cardId]), proposed: []) != nil)
                #expect(store.gradingBlockReason(for: .remove(card.cardId), proposed: []) == nil)
            }
            #expect(store.comparableLeaders(PhysicalCopies(cardIDs: ["orig", "copy1"], leaders: ["orig"], measured: 2, limit: 9)).isEmpty)
            #expect(store.waitingCount(step: "grade", batch: "box01") == 1)

            // Unshared verify card blocks measure/grade/own_grade/rescan while keeping rotate/swap available.
            #expect(!store.canMeasureCard(verifyOnly) && !store.canRequestAIGrade(for: verifyOnly) && !store.canPrepareRescan(verifyOnly))
            #expect(store.canTransformScan(verifyOnly))
            await #expect(throws: APIError.self) { _ = try await store.startMeasurementPreview(.card(verifyOnly.cardId)) }
            #expect(await store.updateCard(verifyOnly.cardId, changes: ["own_grade": "8"]) == false)
            store.prepareRescan(for: verifyOnly)
            #expect(store.preparedRescanID == nil)
            #expect(LaneServer.routes.isEmpty)

            // Positive controls: clean separate copy remains fully actionable, and manual protection edit stays allowed on held card.
            #expect(store.canMeasureCard(copy1) && store.canRequestAIGrade(for: copy1) && store.canBatchAIGrade(for: copy1))
            #expect(store.canTransformScan(copy1) && store.canPrepareRescan(copy1))
            #expect(store.comparableLeaders(PhysicalCopies(cardIDs: ["orig", "copy1"], leaders: ["copy1"], measured: 2, limit: 9)) == ["copy1"])

            LaneServer.handler = { method, path, _ in
                if method == "POST" && path == "/api/card/reused" {
                    return (200, #"{"card_id":"reused","batch":"box01","protection":"manual","shared_image":true,"edit_version":"v2"}"#)
                }
                return (200, snapshot)
            }
            #expect(await store.updateCard("reused", changes: ["protection": "manual"]))
            #expect(LaneServer.requests(to: "/api/card/reused").count == 1)

            // Stale selection: preparing from a stale clean Card or using a prepared draft after a dispute arrives is blocked.
            LaneServer.forget()
            store.prepareRescan(for: copy1)
            #expect(store.preparedRescanID == "copy1")
            let preparedDraft = store.captureDraft()
            #expect(store.captureConflict(preparedDraft) == nil)
            if let idx = store.state.cards.firstIndex(where: { $0.cardId == "copy1" }) {
                store.state.cards[idx].pageDispute = true
                store.state.cards[idx].sharedImage = true
                store.state.cards[idx].sharedFaces = "copy1 front · z front"
            }
            #expect(store.captureConflict(preparedDraft)?.contains("original image") == true)
            store.scanSecondLook = false
            #expect(!store.canPrepareRescan(copy1))
            store.prepareRescan(for: copy1)
            #expect(store.preparedRescanID == nil)

            // Late ownership hold during in-flight aiGradeCard prevents publishing the stale AI grade.
            if let idx = store.state.cards.firstIndex(where: { $0.cardId == "copy1" }) {
                store.state.cards[idx].pageDispute = nil
                store.state.cards[idx].sharedImage = nil
                store.state.cards[idx].sharedFaces = nil
            }
            var delayed = LaneServer.delayNext("/api/card/copy1/ai_grade").makeAsyncIterator()
            let gradeTask = Task { await store.aiGradeCard("copy1") }
            let finish = try #require(await delayed.next())
            store.state.cards.append(Card(cardId: "copy1_rescan", batch: "box01", sameAs: "copy1", duplicate: "rescan",
                                          sharedImage: true, sharedFaces: "copy1_rescan back · other front"))
            finish(200, #"{"card_id":"copy1","front_file":"f6.jpg","back_file":"b6.jpg","ai_grade":"10"}"#)
            #expect(await gradeTask.value == false)
            #expect(store.card(withId: "copy1")?.aiGrade.isEmpty == true)

            // Scan repair store gate blocks forbidden actions while preserving permitted single-side shared_retake.
            LaneServer.forget()
            let disputedScan = try JSONDecoder().decode(RepairScan.self, from: Data(#"""
            {"card_id":"disputed","version":"v1","front_name":"","back_name":"","number":"","warning":"",
             "front_file":"f2.jpg","back_file":"b2.jpg","place":1,"total":2,"front_rotation":0,"back_rotation":0,
             "manual":true,"shared_image":true,"page_dispute":true,"shared_retake":"back"}
            """#.utf8))
            let blockedRepair = RepairRequest(card: disputedScan, side: .back, source: .replacement(Data([1, 2, 3])))
            let preview = RepairPreview(preview: "tok", checks: [.init(cardID: "disputed", issues: [])], thumbnail: nil)
            await #expect(throws: APIError.self) {
                _ = try await store.repairScans(blockedRepair, preview: preview, verified: true)
            }
            #expect(LaneServer.routes.isEmpty)

            let retakeScan = try JSONDecoder().decode(RepairScan.self, from: Data(#"""
            {"card_id":"reused","version":"v1","front_name":"","back_name":"","number":"","warning":"",
             "front_file":"f1.jpg","back_file":"b1.jpg","place":1,"total":2,"front_rotation":0,"back_rotation":0,
             "manual":true,"shared_image":true,"shared_faces":"reused back · peer front","shared_retake":"back"}
            """#.utf8))
            let permittedRepair = RepairRequest(card: retakeScan, side: .back, source: .replacement(Data([1, 2, 3])))
            let retakePreview = RepairPreview(preview: "tok2", checks: [.init(cardID: "reused", issues: [])], thumbnail: nil)
            LaneServer.handler = { method, path, _ in
                if method == "POST" && path == "/api/repairs/apply" {
                    return (200, #"{"card_ids":["reused"],"manual":["reused"],"needs_read":[],"activity_id":"act1"}"#)
                }
                return (200, snapshot)
            }
            let repairResult = try await store.repairScans(permittedRepair, preview: retakePreview, verified: true)
            #expect(repairResult.cardIDs == ["reused"] && LaneServer.requests(to: "/api/repairs/apply").count == 1)

            // Healthy original whose linked rescan is shared remains repairable when /api/repairs returns a clean RepairScan.
            LaneServer.forget()
            let healthyOrigScan = try JSONDecoder().decode(RepairScan.self, from: Data(#"""
            {"card_id":"orig","version":"v1","front_name":"","back_name":"","number":"","warning":"",
             "front_file":"f3.jpg","back_file":"b3.jpg","place":1,"total":2,"front_rotation":0,"back_rotation":0,
             "manual":true}
            """#.utf8))
            let origRepair = RepairRequest(card: healthyOrigScan, side: .back, source: .replacement(Data([4, 5, 6])))
            let origPreview = RepairPreview(preview: "tok3", checks: [.init(cardID: "orig", issues: [])], thumbnail: nil)
            LaneServer.handler = { method, path, _ in
                if method == "POST" && path == "/api/repairs/apply" {
                    return (200, #"{"card_ids":["orig"],"manual":["orig"],"needs_read":[],"activity_id":"act2"}"#)
                }
                return (200, snapshot)
            }
            let origResult = try await store.repairScans(origRepair, preview: origPreview, verified: true)
            #expect(origResult.cardIDs == ["orig"] && LaneServer.requests(to: "/api/repairs/apply").count == 1)

            // Cleanup rescan refuses to start when the current scan has an ownership dispute.
            LaneServer.forget()
            let cleanup = try JSONDecoder().decode(CleanupPass.self, from: Data(#"""
            {"version":"c1","active":true,"total":1,"remaining":1,"skipped":0,"added":0,
             "counts":{"pair":0,"identity":0,"rescan":1},
             "current":{"kind":"rescan","card_id":"disputed","reason":"Check corners","scan":
               {"card_id":"disputed","version":"v1","front_name":"","back_name":"","number":"","warning":"",
                "front_file":"f2.jpg","back_file":"b2.jpg","place":1,"total":2,"front_rotation":0,"back_rotation":0,
                "manual":true,"page_dispute":true}}}
            """#.utf8))
            store.state.home?.cleanup = cleanup
            await #expect(throws: APIError.self) { try await store.startCleanupRescan(cleanup) }
            #expect(LaneServer.routes.isEmpty)
        }
    }

    @Test("An open measurement decision observes the latest owner and permits individual recovery")
    @MainActor func measurementOwnershipChanges() async throws {
        try await withStore { store in
            try prepareRead(store, Self.crossed())
            let ids = ["A1", "A2"]
            var peer = store.state.cards[0]
            peer.cardId = "A2"
            store.state.cards.append(peer)
            #expect(store.measurementDecisionIssue(.apply, cardIDs: ids) == nil)
            store.state.cards[1].gradeReview = try JSONDecoder().decode(
                GradeReview.self, from: Data(#"{"action":"verify","ai_paused":true}"#.utf8))
            #expect(store.measurementDecisionIssue(.apply, cardIDs: ids) != nil)
            #expect(store.measurementDecisionIssue(.apply, cardIDs: ["A2"]) != nil)
            #expect(store.measurementDecisionIssue(.apply, cardIDs: ["A1"]) == nil)
            store.state.cards[1].gradeReview = nil
            store.state.cards[1].duplicate = "rescan"
            store.state.cards[1].sameAs = "A1"
            store.state.cards[1].sharedImage = true
            #expect(store.measurementDecisionIssue(.apply, cardIDs: ["A1"]) != nil)
            #expect(store.measurementDecisionIssue(.dismiss, cardIDs: ["A1"]) == nil)
            #expect(store.measurementDecisionIssue(.undo, cardIDs: ["A1"]) == nil)
            #expect(store.measurementDecisionIssue(.undo, cardIDs: ids) != nil)
            store.state.cards.removeLast()
            #expect(store.measurementDecisionIssue(.apply, cardIDs: ids) != nil)
            #expect(store.measurementDecisionIssue(.apply, cardIDs: ["A1"]) == nil)
        }
    }

    @Test("A linked hold stops feeder offers, measurements and reads without blocking an unrelated look-alike")
    @MainActor func linkedPassReviewActions() async throws {
        try await withStore { store in
            try prepareRead(store, Self.crossed())
            let owner = store.state.cards[0]
            var peer = Card(cardId: "R", batch: "two", sameAs: owner.id, duplicate: "")
            peer.protection = "sleeve"
            store.state.cards.append(peer)
            #expect(!store.requiresNonFeederCapture(owner))
            peer.duplicate = "rescan"
            store.state.cards = [owner, peer]
            #expect(store.requiresNonFeederCapture(owner))
            #expect(store.canPrepareRescan(owner))
            peer.protection = ""
            peer.gradingStatus = "submitted"
            store.state.cards = [owner, peer]
            #expect(store.requiresNonFeederCapture(owner) && !store.canPrepareRescan(owner))
            peer.gradingStatus = nil
            store.state.cards = [owner, peer]
            #expect(!store.requiresNonFeederCapture(owner))
            #expect(store.canDispatchReaderWork(cardID: owner.id))
            store.deviceReadingCardIds.insert(peer.id)
            #expect(!store.canMeasureCard(owner))
            #expect(!store.canDispatchReaderWork(cardID: owner.id))
            #expect(store.measurementDecisionIssue(.apply, cardIDs: [owner.id]) != nil)
            #expect(store.measurementDecisionIssue(.dismiss, cardIDs: [owner.id]) == nil)
            #expect(store.requiresNonFeederCapture(owner))
            store.deviceReadingCardIds.removeAll()
            peer.gradeReview = try JSONDecoder().decode(GradeReview.self, from: Data(#"{"action":"verify","ai_paused":true}"#.utf8))
            store.state.cards = [owner, peer]
            #expect(!store.canDispatchReaderWork(cardID: owner.id))
            #expect(store.measurementDecisionIssue(.apply, cardIDs: [owner.id]) != nil)
            #expect(store.measurementDecisionIssue(.undo, cardIDs: [owner.id]) == nil)
            #expect(store.requiresNonFeederCapture(owner))
            #expect(!store.canPrepareRescan(owner))
            await #expect(throws: APIError.self) { _ = try await store.startMeasurementPreview(.card(owner.id)) }
            #expect(await store.readCardOnDevice(owner.id) == false)
            peer.gradeReview = nil
            peer.positionConflict = true
            store.state.cards = [owner, peer]
            #expect(store.measurementDecisionIssue(.dismiss, cardIDs: [owner.id]) != nil)
            #expect(!store.canDispatchReaderWork(cardID: owner.id))
            #expect(store.requiresNonFeederCapture(owner))
        }
    }

    @Test("A repair cannot write through an ownership change while loading a face or checking the reader")
    @MainActor func repairOwnershipChanges() async throws {
        try await withStore { store in
            let card = RepairScan(cardID: "A1", version: "v", frontName: "", backName: "", number: "", warning: "",
                                  frontFile: "f.jpg", backFile: "b.jpg", imageRevision: nil,
                                  place: 1, total: 1, frontRotation: 0, backRotation: 0, manual: false)
            let change = RepairRequest(card: card, side: .back, source: .replacement(Data([1, 2, 3])))
            let preview = RepairPreview(preview: "reviewed", checks: [.init(cardID: "A1", issues: [])], thumbnail: nil)
            for step in ["/image/f.jpg", "/api/ping"] {
                LaneServer.forget()
                try prepareRead(store, Self.crossed())
                var pending = LaneServer.delayNext(step).makeAsyncIterator()
                let task = Task { try await store.repairScans(change, preview: preview, verified: true) }
                let reply = try #require(await pending.next())
                store.state.cards[0].pageDispute = true
                reply(200, step == "/api/ping" ? Self.reviewPing : "scan")
                do {
                    _ = try await task.value
                    Issue.record("The repair used an outdated ownership decision during \(step)")
                } catch APIError.httpError(409, _) {}
                #expect(LaneServer.requests(to: "/api/repairs/apply").isEmpty)
            }
        }
    }

    @Test("Held edits block direct identity, own grade and PSA submit while allowing recovery edits, clean pending passes and stale-version checks")
    @MainActor func guardedCardEditsAndTriageHolds() async throws {
        try await withStore { store in
            let snapshot = #"""
            {"library":"/cards",
             "home":{"source":{"key":"lib-a","name":"Cards","host":"mac","label":"Mac"},
                     "tasks":[],"boxes":[],"batch":"box01","recent":[]},
             "cards":[
               {"card_id":"reused","batch":"box01","card_code":"1989-UD-1","player":"KEN GRIFFEY JR",
                "front_file":"f1.jpg","back_file":"b1.jpg","scanned_at":"t1","edit_version":"v1",
                "own_grade":"8","triage":"submit","shared_image":true,"shared_faces":"reused front · other back"},
               {"card_id":"disputed","batch":"box01","card_code":"1989-UD-2","player":"RANDY JOHNSON",
                "front_file":"f2.jpg","back_file":"b2.jpg","scanned_at":"t2","edit_version":"v1",
                "page_dispute":true,"shared_faces":"disputed front · other front"},
               {"card_id":"orig","batch":"box01","card_code":"1989-UD-3","player":"NOLAN RYAN",
                "front_file":"f3.jpg","back_file":"b3.jpg","scanned_at":"t3","edit_version":"v1",
                "own_grade":"9","triage":"submit"},
               {"card_id":"rescan1","batch":"box01","card_code":"1989-UD-3","player":"NOLAN RYAN",
                "front_file":"f4.jpg","back_file":"b4.jpg","scanned_at":"t4","edit_version":"v1",
                "duplicate":"rescan","same_as":"orig","shared_image":true,"shared_faces":"rescan1 back · peer front"},
               {"card_id":"verify_only","batch":"box01","card_code":"1989-UD-4","player":"CAL RIPKEN",
                "front_file":"f5.jpg","back_file":"b5.jpg","scanned_at":"t5","edit_version":"v1",
                "grade_review":{"ai_paused":true,"action":"verify"}},
               {"card_id":"pending_clean","batch":"box01","second_look":"yes",
                "front_file":"f6.jpg","back_file":"b6.jpg","scanned_at":"t6","edit_version":"v1"},
               {"card_id":"pending_warn","batch":"box01","second_look":"review",
                "front_file":"f7.jpg","back_file":"b7.jpg","scanned_at":"t7","edit_version":"v1",
                "read_by":"Mac","read_warning":"Different names appear on the two faces."},
               {"card_id":"clean","batch":"box01","card_code":"1989-UD-5","player":"TONY GWYNN",
                "front_file":"f8.jpg","back_file":"b8.jpg","scanned_at":"t8","edit_version":"v1"}
             ]}
            """#
            store.state = try JSONDecoder().decode(AppState.self, from: Data(snapshot.utf8))
            store.connectionStatus = .online

            let reused = try #require(store.card(withId: "reused"))
            let disputed = try #require(store.card(withId: "disputed"))
            let orig = try #require(store.card(withId: "orig"))
            let verifyOnly = try #require(store.card(withId: "verify_only"))
            let clean = try #require(store.card(withId: "clean"))

            // Negative: direct identity edits, setting own_grade, and PSA submit triage are blocked across all holds.
            for card in [reused, disputed, orig, verifyOnly] {
                #expect(store.cardEditWarning(for: card.cardId, displayedCard: card) != nil)
                #expect(await store.updateCard(card.cardId, changes: ["player": "OTHER"], version: "v1") == false)
                #expect(await store.updateCard(card.cardId, changes: ["team": "MARINERS"], version: "v1") == false)
                #expect(await store.updateCard(card.cardId, changes: ["own_grade": "9"], version: "v1") == false)
                #expect(await store.updateCard(card.cardId, changes: ["triage": "submit"], version: "v1") == false)
                await store.setTriage(cards: [card], status: .submit)
            }
            // Pending pass with a pair read warning blocks direct identity confirmation.
            #expect(await store.updateCard("pending_warn", changes: ["player": "PETE ROSE"], version: "v1") == false)
            #expect(LaneServer.routes.isEmpty)

            // Negative: a stale displayed card or stale editVersion after a refresh is blocked locally without POSTing.
            let staleClean = clean
            if let idx = store.state.cards.firstIndex(where: { $0.cardId == "clean" }) {
                store.state.cards[idx].editVersion = "v2"
            }
            #expect(await store.updateCard("clean", changes: ["note": "stale write"], version: "v1") == false)
            await store.setTriage(cards: [staleClean], status: .submit)
            #expect(LaneServer.routes.isEmpty)

            // Positive: clearing own_grade, notes, protection, miscut, manual price, and leaving PSA queue remain allowed.
            LaneServer.handler = { method, path, _ in
                if method == "POST" && path == "/api/triage" {
                    return (200, #"{"changed":1,"activity_id":"tr1"}"#)
                }
                if method == "POST" && path.hasPrefix("/api/card/") {
                    let cid = String(path.dropFirst("/api/card/".count))
                    return (200, #"{"card_id":"\#(cid)","batch":"box01","edit_version":"v2","activity_id":"ed1"}"#)
                }
                return (200, snapshot)
            }
            #expect(await store.updateCard("reused", changes: ["own_grade": "", "note": "Keep for comparison"], version: "v1"))
            #expect(await store.updateCard("orig", changes: ["price_ungraded": "12.50"], version: "v1"))
            #expect(await store.updateCard("disputed", changes: ["miscut": "review"], version: "v1"))
            #expect(await store.updateCard("verify_only", changes: ["protection": "manual"], version: "v1"))
            await store.setTriage(cards: [reused], status: .none)
            #expect(LaneServer.requests(to: "/api/triage").count == 1)

            // Positive: manual identity correction of a clean pending pass remains allowed.
            #expect(await store.updateCard("pending_clean", changes: ["player": "PETE ROSE", "year": "1975", "brand": "TOPPS", "card_number": "320"], version: "v1"))
            #expect(LaneServer.requests(to: "/api/card/pending_clean").count == 1)
        }
    }

    @MainActor @Test("A loaded quality reminder and a quick identity confirmation expire when ownership changes")
    func guardedReminderAndIdentity() async throws {
        try await withStore { store in
            let snapshot = #"""
            {"library":"/test","cards":[{"card_id":"A1","batch":"one","position":1,"edit_version":"card-v1",
             "device_review_version":"pair-v1","front_file":"f.jpg","back_file":"b.jpg"}],
             "identity_queue":{"confirmed":0,"items":[{"card_id":"A1","version":"draft-v1","can_read":false,
              "read":true,"status":"suggested","check_pair":false}]},
             "home":{"source":{"key":"A","label":"Mac","host":"local","name":"test"},
                     "tasks":[],"boxes":[],"batch":"one","recent":[]}}
            """#
            let repair = #"""
            {"card":{"card_id":"A1","version":"repair-v1","front_name":"","back_name":"","number":"","warning":"",
              "front_file":"f.jpg","back_file":"b.jpg","place":1,"total":1,"front_rotation":0,"back_rotation":0,
              "manual":false},"neighbors":[],"issues":[],"previous":"","next":"","can_dismiss":true}
            """#
            let data = try JSONDecoder().decode(AppState.self, from: Data(snapshot.utf8))
            let detail = try JSONDecoder().decode(RepairDetail.self, from: Data(repair.utf8))
            store.state = data
            store.connectionStatus = .online
            let client = try #require(store.client)
            let review = try #require(store.qualityReminder(for: detail))
            let item = try #require(data.identityQueue?.items.first)
            let fields = IdentityFields(year: "1975", brand: "Topps", number: "320", player: "Pete Rose")
            let dismiss = "/api/repairs/dismiss"
            let decide = "/api/identities/decide"
            let result = #"{"card_ids":["A1"],"manual":[],"needs_read":[],"activity_id":"a","reviewed":true}"#
            LaneServer.handler = { _, path, _ in
                if path == dismiss { return (200, result) }
                if path == decide { return (200, #"{"confirmed":true,"price":"","price_note":""}"#) }
                return (404, "{}")
            }
            for variant in ["position", "page", "linked", "unsaved"] {
                store.state = data
                switch variant {
                case "position": store.state.cards[0].positionConflict = true
                case "page": store.state.cards[0].pageDispute = true
                case "linked":
                    store.state.cards.append(Card(cardId: "A2", batch: "one", sameAs: "A1", duplicate: "rescan",
                                                  sharedImage: true, sharedFaces: "A2 back · other front"))
                default:
                    let card = data.cards[0]
                    store.unsavedPairReviews["A1"] = AppStore.UnsavedPairReview(
                        imageStamp: card.imageStamp, frontFile: card.frontFile, backFile: card.backFile, pending: false,
                        editVersion: card.editVersion, deviceReviewVersion: card.deviceReviewVersion, readBy: "Mac")
                }
                #expect(store.qualityReminder(for: detail) == nil)
                #expect(store.identityConfirmationIssue(for: item) != nil)
                await #expect(throws: APIError.self) { _ = try await store.dismissQualityReminder(review) }
                await #expect(throws: APIError.self) { _ = try await store.confirmIdentity(item, fields: fields, using: client) }
                store.unsavedPairReviews.removeAll()
            }
            let held = snapshot.replacingOccurrences(of: #""position":1"#,
                                                       with: #""position":1,"grade_review":{"action":"verify","ai_paused":true}"#)
            store.state = try JSONDecoder().decode(AppState.self, from: Data(held.utf8))
            #expect(store.identityConfirmationIssue(for: item, checkedPair: true) != nil)
            await #expect(throws: APIError.self) { _ = try await store.confirmIdentity(item, fields: fields, using: client) }
            let checked = held.replacingOccurrences(of: #""check_pair":false"#, with: #""check_pair":true"#)
            store.state = try JSONDecoder().decode(AppState.self, from: Data(checked.utf8))
            let dispute = try #require(store.state.identityQueue?.items.first)
            #expect(store.identityConfirmationIssue(for: dispute) != nil)
            #expect(store.identityConfirmationIssue(for: dispute, checkedPair: true) == nil)
            #expect(store.identityConfirmationIssue(for: item, checkedPair: true) != nil)
            store.state = data
            store.state.cards[0].imageRevision = "new"
            await #expect(throws: APIError.self) { _ = try await store.dismissQualityReminder(review) }
            #expect(LaneServer.requests(to: dismiss).isEmpty && LaneServer.requests(to: decide).isEmpty)
            store.state = data
            var pending = LaneServer.delayNext(dismiss).makeAsyncIterator()
            let attempt = Task { try await store.dismissQualityReminder(review) }
            let reply = try #require(await pending.next())
            store.state.cards[0].positionConflict = true
            reply(200, result)
            await #expect(throws: APIError.self) { _ = try await attempt.value }
            store.state = data
            #expect(try await store.dismissQualityReminder(review).reviewed == true)
            #expect(try await store.confirmIdentity(item, fields: fields, using: client).confirmed)
            #expect(LaneServer.requests(to: dismiss).count == 2 && LaneServer.requests(to: decide).count == 1)

            for receipt in [
                #"{"card_ids":["A1"],"manual":[],"needs_read":[],"activity_id":"event","reviewed":false}"#,
                #"{"card_ids":["B"],"manual":[],"needs_read":[],"activity_id":"event","reviewed":true}"#,
                #"{"card_ids":["A1"],"manual":[],"needs_read":[],"activity_id":" ","reviewed":true}"#,
            ] {
                LaneServer.handler = { _, _, _ in (200, receipt) }
                await #expect(throws: APIError.self) { _ = try await store.dismissQualityReminder(review) }
            }
            for receipt in [
                #"{"confirmed":false,"price":"","price_note":""}"#,
                #"{"confirmed":true,"card_id":"B","activity_id":"event","price":"","price_note":""}"#,
                #"{"confirmed":true,"card_id":"A1","activity_id":" ","price":"","price_note":""}"#,
            ] {
                LaneServer.handler = { _, _, _ in (200, receipt) }
                await #expect(throws: APIError.self) { _ = try await store.confirmIdentity(item, fields: fields, using: client) }
            }
            let ok = #"{"confirmed":true,"card_id":"A1","activity_id":"event","price":"","price_note":""}"#
            for change in ["peer", "cache", "photo", "unrelated"] {
                store.state = data
                store.imageVersions = [:]
                var delay = LaneServer.delayNext(decide).makeAsyncIterator()
                let work = Task { try await store.confirmIdentity(item, fields: fields, using: client) }
                let finish = try #require(await delay.next())
                switch change {
                case "peer":
                    store.state.cards.append(Card(cardId: "R", batch: "two", sameAs: "A1", duplicate: "rescan",
                                                  sharedImage: true, sharedFaces: "R front · B back"))
                case "cache": store.imageVersions["A1"] = 1
                case "photo": store.state.cards[0].imageRevision = "changed"
                default: store.imageVersions["B"] = 1
                }
                finish(200, ok)
                if change == "unrelated" {
                    #expect(try await work.value.confirmed)
                } else {
                    await #expect(throws: APIError.self) { _ = try await work.value }
                }
            }
        }
    }

    @Test("Saving scan findings is blocked on held cards before and during a refresh while clean cards still save")
    @MainActor func guardedScanFindingSaves() async throws {
        try await withStore { store in
            let snapshot = #"""
            {"library":"/cards",
             "home":{"source":{"key":"lib-a","name":"Cards","host":"mac","label":"Mac"},
                     "tasks":[],"boxes":[],"batch":"box01","recent":[]},
             "cards":[
               {"card_id":"clean","batch":"box01","front_file":"f1.jpg","back_file":"b1.jpg","edit_version":"v1"},
               {"card_id":"orig","batch":"box01","front_file":"f2.jpg","back_file":"b2.jpg","edit_version":"v1"},
               {"card_id":"rescan1","batch":"box01","front_file":"f3.jpg","back_file":"b3.jpg","edit_version":"v1",
                "duplicate":"rescan","same_as":"orig","page_dispute":true,"shared_faces":"rescan1 front · other front"},
               {"card_id":"verify_only","batch":"box01","front_file":"f4.jpg","back_file":"b4.jpg","edit_version":"v1",
                "grade_review":{"ai_paused":true,"action":"verify"}},
               {"card_id":"protected","batch":"box01","front_file":"f5.jpg","back_file":"b5.jpg","edit_version":"v1",
                "protection":"manual"}
             ]}
            """#
            store.state = try JSONDecoder().decode(AppState.self, from: Data(snapshot.utf8))
            store.connectionStatus = .online
            let report = try JSONDecoder().decode(ScanEvidence.self, from: Data(#"""
            {"side":"front","width":400,"height":600,"image_sha256":"abc","corners_seen":4,"edges_seen":2,
             "other_limited":false,"centering_limited":false,"revision":"r1","decisions":{},"findings":[]}
            """#.utf8))

            // Negative: linked page dispute, verify hold, protected card and missing card all block before posting.
            for id in ["orig", "verify_only", "protected", "missing"] {
                #expect(store.findingSaveIssue(for: id) != nil)
                await #expect(throws: APIError.self) {
                    _ = try await store.saveFinding(id, report: report, findingID: "f1", decision: .wear)
                }
            }
            #expect(LaneServer.routes.isEmpty)

            // Negative: a hold arriving while saveFinding is in-flight rejects applying the stale reply.
            var delayed = LaneServer.delayNext("/api/card/clean/evidence").makeAsyncIterator()
            let task = Task { try await store.saveFinding("clean", report: report, findingID: "f1", decision: .print) }
            let reply = try #require(await delayed.next())
            store.state.cards.append(Card(cardId: "clean_rescan", batch: "box01", sameAs: "clean", duplicate: "rescan",
                                          sharedImage: true, sharedFaces: "clean_rescan back · other front"))
            reply(200, #"{"revision":"r2","decisions":{"f1":"print"}}"#)
            await #expect(throws: APIError.self) { _ = try await task.value }

            // Positive: once clean again, saving a scan finding succeeds.
            store.state.cards.removeAll { $0.cardId == "clean_rescan" }
            #expect(store.findingSaveIssue(for: "clean") == nil)
            #expect(report.comparisonNote(savedLimit: 9, needsMeasurement: true, savedCorners: 2,
                                          gradingPaused: true) == nil)
            #expect(report.comparisonNote(savedLimit: 9, needsMeasurement: true, savedCorners: 2)?
                .contains("2 of 4") == true)
            for changed in [
                snapshot.replacingOccurrences(of: "f1.jpg", with: "repaired.jpg"),
                snapshot.replacingOccurrences(of: "b1.jpg", with: "other.jpg"),
                snapshot.replacingOccurrences(of: #""front_file":"f1.jpg""#, with: #""front_file":"f1.jpg","image_revision":"v2""#)
            ] {
                var waiting = LaneServer.delayNext("/api/card/clean/evidence").makeAsyncIterator()
                let write = Task {
                    try await store.saveFinding("clean", report: report, findingID: "f1", decision: .print)
                }
                let respond = try #require(await waiting.next())
                LaneServer.handler = { _, path, _ in path == "/api/state" ? (200, changed) : (404, "{}") }
                await store.refresh()
                respond(200, #"{"revision":"r3","decisions":{"f1":"print"}}"#)
                await #expect(throws: APIError.self) { _ = try await write.value }
                store.state = try JSONDecoder().decode(AppState.self, from: Data(snapshot.utf8))
            }
            LaneServer.handler = { _, path, _ in
                path == "/api/card/clean/evidence" ? (200, #"{"revision":"r2","decisions":{"f1":"wear"}}"#) : (404, "{}")
            }
            let saved = try await store.saveFinding("clean", report: report, findingID: "f1", decision: .wear)
            #expect(saved.revision == "r2" && saved.decisions["f1"] == .wear)
        }
    }

    @Test("Shared held cards withhold verified grade, guide value, ladder and PSA queue totals while labeling owner prices as manual only")
    @MainActor func heldCardPresentationAndQueueChecks() async throws {
        try await withStore { store in
            let guideState = #"""
            {"library":"/cards",
             "settings":{"fee":25,"min_gain":50},
             "totals":{"cards":1,"value":"10.00"},
             "submission":{"cards":1,"fees":"25.00","raw_value":"10.00","graded_value":"150.00","net":"115.00"},
             "home":{"source":{"key":"lib-a","name":"Cards","host":"mac","label":"Mac"},
                     "tasks":[],"boxes":[],"batch":"box01","recent":[]},
             "cards":[
               {"card_id":"orig","batch":"box01","card_code":"1989-UD-1-GRIFFEY","year":"1989","brand":"UD",
                "card_number":"1","player":"KEN GRIFFEY JR","front_file":"f1.jpg","back_file":"b1.jpg",
                "status":"ok","sides":"checked","corners_seen":"4","back_corners_seen":"4",
                "backing_sites":"front top-left|front top-right|front bottom-left|front bottom-right|back top-left|back top-right|back bottom-left|back bottom-right",
                "own_grade":"8","ai_grade":"9","scan_grade":"9","triage":"submit",
                "worth":"10.00","price_ungraded":"10.00","price_psa8":"150.00",
                "price_product":"price guide: KEN GRIFFEY JR #1","price_unconfirmed":false,
                "submission_eligible":true,"judged_grade":"8","judged_price":"150.00",
                "grading_gain":"115.00","worth_grading":true,
                "ladder":[{"grade":"raw","price":"10.00","net":"","mark":"","ruled_out":false},
                          {"grade":"8","price":"150.00","net":"115.00","mark":"judged","ruled_out":false}],
                "grade_review":{"ai_paused":false,"action":"inspect","level":"high","front_corners":4,"back_corners":4,"edge_status":"clear"}}
             ]}
            """#
            store.state = try JSONDecoder().decode(AppState.self, from: Data(guideState.utf8))
            store.connectionStatus = .online
            LaneServer.handler = { _, path, _ in path == "/api/submission.csv" ? (200, "csv") : (200, guideState) }

            // Positive baseline: clean queued card presents grade, verified value, ladder and queue net.
            let origClean = try #require(store.card(withId: "orig"))
            #expect(!store.submissionValuesHeld && store.submissionNet == 115 && store.worthGradingCount == 1)
            #expect(await store.exportSubmissionCSV(notify: false) == "csv")
            let cleanTile = store.tilePresentation(for: origClean)
            #expect(cleanTile.gradePill == .own("8") && cleanTile.price == .verified(10) && cleanTile.status == .triage(.submit))
            let cleanLadder = store.valueLadderPresentation(for: origClean)
            #expect(!cleanLadder.ownershipHeld && cleanLadder.showVerifiedEstimates && cleanLadder.rows.count == 2)

            // Linked rescan hold immediately withholds queue totals, CSV export, tile grade/value, review grade, and guide ladder.
            store.state.cards.append(Card(cardId: "rescan1", batch: "box01", sameAs: "orig", duplicate: "rescan",
                                          sharedImage: true, sharedFaces: "rescan1 back · peer front"))
            #expect(store.submissionValuesHeld && store.submissionNet == nil && store.worthGradingCount == 0)
            #expect(store.libraryValue == nil)
            #expect(await store.exportSubmissionCSV(notify: false) == nil)
            let heldTile = store.tilePresentation(for: origClean)
            #expect(heldTile.gradePill == nil && heldTile.price == nil && heldTile.status == .checkScans)
            let heldLadder = store.valueLadderPresentation(for: origClean)
            #expect(heldLadder.ownershipHeld && !heldLadder.manualOnly && heldLadder.rows.isEmpty && !heldLadder.showVerifiedEstimates)
            let heldReview = origClean.review(sharedIssue: store.sharedImageIssue(for: origClean))
            #expect(heldReview.grade == nil && heldReview.source == .none)

            // Unshared gradeReview verify hold also triggers submissionValuesHeld and withholds tile grade/value.
            store.state.cards.removeAll { $0.cardId == "rescan1" }
            store.state.cards[0].gradeReview = try JSONDecoder().decode(
                GradeReview.self, from: Data(#"{"action":"verify","ai_paused":true}"#.utf8))
            let verifyCard = store.state.cards[0]
            #expect(store.submissionValuesHeld && store.submissionNet == nil)
            let verifyTile = store.tilePresentation(for: verifyCard)
            #expect(verifyTile.gradePill == nil && verifyTile.price == nil && verifyTile.status == .checkScans)

            // Owner manual prices on a held card are labeled manual only with verified gains/marks stripped.
            var manual = try JSONDecoder().decode(Card.self, from: Data(#"""
            {"card_id":"manual_held","batch":"box01","front_file":"f2.jpg","back_file":"b2.jpg",
             "own_grade":"9","triage":"submit","shared_image":true,"shared_faces":"manual_held front · other back",
             "value":"18.00","price_ungraded":"12.00","price_psa8":"50.00","price_product":"entered by hand",
             "ladder":[{"grade":"raw","price":"12.00","net":"","mark":"","ruled_out":false},
                       {"grade":"8","price":"50.00","net":"13.00","mark":"judged","ruled_out":true}]}
            """#.utf8))
            store.state.cards = [manual]
            #expect(manual.hasManualPrices && !manual.hasUnconfirmedPrice)
            let manualTile = store.tilePresentation(for: manual)
            #expect(manualTile.gradePill == nil && manualTile.price == .manualOnly(18) && manualTile.status == .checkScans)
            manual.value = ""
            #expect(store.tilePresentation(for: manual).price == .manualOnly(12))
            let manualLadder = store.valueLadderPresentation(for: manual)
            #expect(manualLadder.ownershipHeld && manualLadder.manualOnly && !manualLadder.showVerifiedEstimates)
            #expect(manualLadder.rows == [LadderRow(grade: "raw", price: "12.00"), LadderRow(grade: "8", price: "50.00")])
            #expect(manual.review.grade == nil && manual.review.source == .none && CardLogic.primaryGrade(of: manual) == nil)
        }
    }

    @Test("Quick Review checks latest holds before Mark match and Finish while keeping clear and later accessible")
    @MainActor func quickReviewRespectsLatestHolds() async throws {
        try await withStore { store in
            let initialState = #"""
            {"library":"/cards",
             "home":{"source":{"key":"lib-a","name":"Cards","host":"mac","label":"Mac"},
                     "tasks":[],"boxes":[],"batch":"box01","recent":[]},
             "cards":[
               {"card_id":"A","batch":"box01","front_file":"f1.jpg","back_file":"b1.jpg","edit_version":"v1"},
               {"card_id":"B","batch":"box01","front_file":"f2.jpg","back_file":"b2.jpg","edit_version":"v1",
                "shared_image":true,"shared_faces":"B front · Z back"},
               {"card_id":"C","batch":"box01","front_file":"f3.jpg","back_file":"b3.jpg","edit_version":"v1",
                "grade_review":{"ai_paused":true,"action":"verify"}}
             ]}
            """#
            let sessionJSON = #"""
            {"load_id":"first","version":"g1","items":[
              {"card_id":"A","version":"va","year":"1975","brand":"TOPPS","player":"PETE ROSE",
               "card_number":"320","front_name":"PETE ROSE","printed_number":"320","ungraded":"5.00","choice":"confirm"},
              {"card_id":"B","version":"vb","year":"1975","brand":"TOPPS","player":"NOLAN RYAN",
               "card_number":"500","front_name":"NOLAN RYAN","printed_number":"500","ungraded":"8.00","choice":"confirm"},
              {"card_id":"C","version":"vc","year":"1975","brand":"TOPPS","player":"GEORGE BRETT",
               "card_number":"228","front_name":"GEORGE BRETT","printed_number":"228","ungraded":"9.00","choice":"later"}
            ]}
            """#
            let cleanSessionJSON = #"""
            {"load_id":"first","version":"g2","items":[
              {"card_id":"A","version":"va","year":"1975","brand":"TOPPS","player":"PETE ROSE",
               "card_number":"320","front_name":"PETE ROSE","printed_number":"320","ungraded":"5.00","choice":"confirm"},
              {"card_id":"B","version":"vb","year":"1975","brand":"TOPPS","player":"NOLAN RYAN",
               "card_number":"500","front_name":"NOLAN RYAN","printed_number":"500","ungraded":"8.00","choice":"later"}
            ]}
            """#
            let receiptJSON = #"""
            {"load_id":"first","version":"g3","items":[],"activity_id":"qr1","confirmed":["A"],"priced":1,"later":1,"remaining":0}
            """#
            store.state = try JSONDecoder().decode(AppState.self, from: Data(initialState.utf8))
            store.connectionStatus = .online
            let session = try JSONDecoder().decode(QuickSession.self, from: Data(sessionJSON.utf8))
            let cleanSession = try JSONDecoder().decode(QuickSession.self, from: Data(cleanSessionJSON.utf8))

            // Negative: Mark match and Finish are blocked on shared and verify-held cards with zero POSTs.
            #expect(store.quickReviewConfirmIssue(for: "A") == nil)
            #expect(store.quickReviewConfirmIssue(for: "B") != nil)
            #expect(store.quickReviewConfirmIssue(for: "C") != nil)
            #expect(store.quickReviewFinishIssue(for: session) != nil)
            #expect(store.quickReviewFinishIssue(for: cleanSession) == nil)
            await #expect(throws: APIError.self) { _ = try await store.quickReview(.mark("B", .confirm), session: session) }
            await #expect(throws: APIError.self) { _ = try await store.quickReview(.mark("C", .confirm), session: session) }
            await #expect(throws: APIError.self) { _ = try await store.quickReview(.finish, session: session) }
            #expect(LaneServer.routes.isEmpty)

            // Positive: clearing a held card's mark and marking later remain allowed.
            LaneServer.handler = { _, path, _ in
                path == "/api/quick-review" ? (200, cleanSessionJSON) : (200, initialState)
            }
            _ = try await store.quickReview(.mark("B", .clear), session: session)
            _ = try await store.quickReview(.mark("B", .later), session: session)
            #expect(LaneServer.requests(to: "/api/quick-review").count == 2)

            // Negative: Finish refreshes latest state and blocks if a linked/direct hold arrived on the server.
            LaneServer.forget()
            let lateHoldState = initialState.replacingOccurrences(
                of: #""card_id":"A","batch":"box01""#,
                with: #""card_id":"A","batch":"box01","page_dispute":true,"shared_faces":"A front · X front""#
            )
            LaneServer.handler = { _, path, _ in
                path == "/api/state" ? (200, lateHoldState) : (200, receiptJSON)
            }
            await #expect(throws: APIError.self) { _ = try await store.quickReview(.finish, session: cleanSession) }
            #expect(LaneServer.requests(to: "/api/state").count == 1)
            #expect(LaneServer.requests(to: "/api/quick-review").isEmpty)

            // Positive: once refreshed state is clean again, Finish posts and completes.
            LaneServer.forget()
            store.state = try JSONDecoder().decode(AppState.self, from: Data(initialState.utf8))
            LaneServer.handler = { _, path, _ in
                path == "/api/state" ? (200, initialState) : (200, receiptJSON)
            }
            let finished = try await store.quickReview(.finish, session: cleanSession)
            #expect(finished.confirmed == ["A"] && LaneServer.requests(to: "/api/quick-review").count == 1)

            for bad in [
                receiptJSON.replacingOccurrences(of: "qr1", with: " "),
                receiptJSON.replacingOccurrences(of: #"["A"]"#, with: #"["B"]"#),
                receiptJSON.replacingOccurrences(of: #"["A"]"#, with: #"["A","A"]"#),
                receiptJSON.replacingOccurrences(of: "first", with: "other"),
                receiptJSON.replacingOccurrences(of: #""later":1"#, with: #""later":0"#),
                receiptJSON.replacingOccurrences(of: #""priced":1"#, with: #""priced":2"#),
                cleanSessionJSON,
            ] {
                LaneServer.handler = { _, path, _ in path == "/api/state" ? (200, initialState) : (200, bad) }
                await #expect(throws: APIError.self) { _ = try await store.quickReview(.finish, session: cleanSession) }
            }
            let marked = cleanSessionJSON.replacingOccurrences(of: "g2", with: "g3")
            LaneServer.handler = { _, path, _ in path == "/api/state" ? (200, initialState) : (200, marked) }
            #expect(try await store.quickReview(.mark("A", .confirm), session: cleanSession).version == "g3")
            for action in [QuickAction.finish, .mark("A", .confirm)] {
                store.imageVersions = [:]
                var delayed = LaneServer.delayNext("/api/quick-review").makeAsyncIterator()
                let work = Task { try await store.quickReview(action, session: cleanSession) }
                let finish = try #require(await delayed.next())
                store.imageVersions["A"] = 1
                if case .finish = action { finish(200, receiptJSON) } else { finish(200, marked) }
                await #expect(throws: APIError.self) { _ = try await work.value }
            }
        }
    }

    @MainActor @Test("Pending match resolution guards unsaved pair reviews, unresolved or running Mac reads and on-device reads")
    func resolveRescanGuardsPendingReads() async throws {
        try await withStore { store in
            let data = directedLibrary()
            let matchRoute = "/api/rescans/match"
            store.state = try JSONDecoder().decode(AppState.self, from: Data(data.utf8))
            store.connectionStatus = .online
            store.takeLanes(of: store.state)
            let client = try #require(store.client)
            let scan = try #require(store.card(withId: "repeat"))

            // 1. Unsaved pair review blocks resolveRescan(separate) before any POST.
            store.unsavedPairReviews["repeat"] = AppStore.UnsavedPairReview(
                imageStamp: scan.imageStamp, frontFile: scan.frontFile, backFile: scan.backFile,
                pending: true, editVersion: scan.editVersion, deviceReviewVersion: "pair-v1", readBy: "Mac"
            )
            await #expect(throws: APIError.self) { _ = try await store.resolveRescan(scan, approval: nil, using: client) }
            #expect(LaneServer.requests(to: matchRoute).isEmpty)
            store.unsavedPairReviews.removeAll()

            // 2. Running directed Mac read / readingSavedIdentities blocks resolveRescan.
            let running = directedJob(10, marker: "a", state: "running")
            LaneServer.handler = { _, path, _ in path == macRescanRoute ? (200, running) : (200, data) }
            let plan1 = try #require(store.macRescanRead(scanID: "repeat", originalID: "first"))
            try await store.readOnMac(plan1)
            #expect(store.readingSavedIdentities)
            await #expect(throws: APIError.self) { _ = try await store.resolveRescan(scan, approval: nil, using: client) }
            #expect(LaneServer.requests(to: matchRoute).isEmpty)

            // 3. Superseded directed Mac read blocks resolveRescan until reconciled.
            let unrelated = job(11, "Prices", lane: "work", kind: "tool", state: "done", message: "Done")
            LaneServer.handler = { _, path, _ in
                path == "/api/jobs" ? (200, #"{"scan":null,"work":\#(unrelated),"queue":null}"#) : (200, data)
            }
            await store.refreshJobs()
            #expect(store.directedMacReadOutcome(scanID: "repeat", originalID: "first")?.kind == .superseded)
            await #expect(throws: APIError.self) { _ = try await store.resolveRescan(scan, approval: nil, using: client) }
            #expect(LaneServer.requests(to: matchRoute).isEmpty)
            LaneServer.handler = { _, path, _ in
                path == "/api/jobs" ? (200, #"{"scan":null,"work":null,"queue":null}"#) : (200, data)
            }
            #expect(await store.reconcileMacRescanRead(scanID: "repeat", originalID: "first"))

            // 4. Uncertain (lost reply) directed Mac read blocks resolveRescan.
            let plan2 = try #require(store.macRescanRead(scanID: "repeat", originalID: "first"))
            LaneServer.handler = { _, path, _ in path == "/api/state" ? (200, data) : (URLError.timedOut.rawValue, "") }
            await #expect(throws: APIError.self) { try await store.readOnMac(plan2) }
            #expect(store.hasUncertainMacRescanRead(scanID: "repeat", originalID: "first"))
            await #expect(throws: APIError.self) { _ = try await store.resolveRescan(scan, approval: nil, using: client) }
            #expect(LaneServer.requests(to: matchRoute).isEmpty)
            LaneServer.handler = { _, path, _ in
                path == "/api/jobs" ? (200, #"{"scan":null,"work":null,"queue":null}"#) : (200, data)
            }
            #expect(await store.reconcileMacRescanRead(scanID: "repeat", originalID: "first"))

            // 5. Finished identities poll without refreshed snapshot (!macReadSnapshotIsCurrent) blocks resolveRescan.
            let finishedRead = directedJob(12, marker: "b", state: "done", cardIds: ["repeat"])
            let withFinished = data.replacingOccurrences(of: #""work":null"#, with: #""work":\#(finishedRead)"#)
            store.takeLanes(of: try JSONDecoder().decode(AppState.self, from: Data(withFinished.utf8)))
            await #expect(throws: APIError.self) { _ = try await store.resolveRescan(scan, approval: nil, using: client) }
            #expect(LaneServer.requests(to: matchRoute).isEmpty)
            LaneServer.handler = { _, _, _ in (200, data) }
            await store.refresh()

            // 6. On-device reading and offline state block resolveRescan.
            store.deviceReadingCardIds.insert("repeat")
            await #expect(throws: APIError.self) { _ = try await store.resolveRescan(scan, approval: nil, using: client) }
            store.deviceReadingCardIds.remove("repeat")
            store.connectionStatus = .offline("Offline")
            await #expect(throws: APIError.self) { _ = try await store.resolveRescan(scan, approval: nil, using: client) }
            store.connectionStatus = .online
            #expect(LaneServer.requests(to: matchRoute).isEmpty)

            // Positive 1: Clean pending match can be kept separate.
            let currentClient = try #require(store.client)
            let currentScan = try #require(store.card(withId: "repeat"))
            LaneServer.handler = { _, path, _ in
                path == matchRoute ? (200, #"{"card_id":"repeat","linked":false,"activity_id":"sep-1"}"#) : (200, data)
            }
            let separated = try await store.resolveRescan(currentScan, approval: nil, using: currentClient)
            #expect(!separated.linked && separated.activityID == "sep-1")
            #expect(LaneServer.requests(to: matchRoute).count == 1)
            #expect(LaneServer.requests(to: matchRoute).first?["decision"] as? String == "separate")

            // Positive 2: Pending match with a persisted server pair warning (no unsavedPairReviews) remains separable.
            let persistedWarning = data.replacingOccurrences(
                of: #""second_look":"yes""#,
                with: #""second_look":"review","read_warning":"Different names appear on the two faces.","grade_review":{"action":"verify","ai_paused":true}"#
            )
            store.state = try JSONDecoder().decode(AppState.self, from: Data(persistedWarning.utf8))
            let warnedScan = try #require(store.card(withId: "repeat"))
            LaneServer.handler = { _, path, _ in
                path == matchRoute ? (200, #"{"card_id":"repeat","linked":false,"activity_id":"sep-2","check_pair":true}"#) : (200, persistedWarning)
            }
            let keptWarned = try await store.resolveRescan(warnedScan, approval: nil, using: currentClient)
            #expect(!keptWarned.linked && keptWarned.checkPair == true)
            #expect(LaneServer.requests(to: matchRoute).count == 2)
        }
    }

    @MainActor @Test("Bulk keep-separate rejects the entire batch before any API call when any card has a pending read issue")
    func bulkDuplicatesRejectsPendingReadIssues() async throws {
        try await withStore { store in
            let fixture = #"""
            {"library":"my_cards","home":{"source":{"key":"mac","label":"Mac","host":"Office","name":"my_cards"},
             "tasks":[],"recent":[],"batch":"one","boxes":[]},
             "cards":[
               {"card_id":"O1","batch":"one","player":"Orig One","front_file":"o1f.jpg","back_file":"o1b.jpg","edit_version":"o1"},
               {"card_id":"O2","batch":"one","player":"Orig Two","front_file":"o2f.jpg","back_file":"o2b.jpg","edit_version":"o2"},
               {"card_id":"A","batch":"one","player":"First","same_as":"O1","front_file":"af.jpg","back_file":"ab.jpg","edit_version":"a"},
               {"card_id":"B","batch":"one","player":"Second","same_as":"O2","front_file":"bf.jpg","back_file":"bb.jpg","edit_version":"b"},
               {"card_id":"C","batch":"two","player":"Third","same_as":"O1","front_file":"cf.jpg","back_file":"cb.jpg","edit_version":"c"}
             ],
             "jobs":{"scan":null,"work":null}}
            """#
            let endpoint = "/api/duplicates/confirm"
            LaneServer.handler = { _, path, _ in (200, path == endpoint ? #"{"changed":2}"# : fixture) }
            await store.refresh()
            store.selectedFilter = .undecided
            store.selectedCardBatch = "one"
            let batchSelection = try #require(DuplicateSelection(
                cards: store.filteredCards, source: store.collectionSource, libraryKey: store.state.home?.source.key
            ))
            #expect(store.filteredCards.map(\.id) == ["A", "B"])
            #expect(store.duplicateBatchIssue(for: store.filteredCards) == nil)

            // 1. Unsaved pair review on one card in the batch rejects the entire batch with zero POSTs.
            let cardB = try #require(store.card(withId: "B"))
            store.unsavedPairReviews["B"] = AppStore.UnsavedPairReview(
                imageStamp: cardB.imageStamp, frontFile: cardB.frontFile, backFile: cardB.backFile,
                pending: false, editVersion: cardB.editVersion, deviceReviewVersion: nil, readBy: "Mac"
            )
            #expect(store.duplicateBatchIssue(for: store.filteredCards) != nil)
            await store.decideDuplicates(batchSelection, duplicate: "copy")
            #expect(LaneServer.requests(to: endpoint).isEmpty)
            store.unsavedPairReviews.removeAll()

            // 2. Unsaved pair review on a card's sameAs target rejects the batch with zero POSTs.
            let cardO2 = try #require(store.card(withId: "O2"))
            store.unsavedPairReviews["O2"] = AppStore.UnsavedPairReview(
                imageStamp: cardO2.imageStamp, frontFile: cardO2.frontFile, backFile: cardO2.backFile,
                pending: false, editVersion: cardO2.editVersion, deviceReviewVersion: nil, readBy: "Mac"
            )
            #expect(store.duplicateBatchIssue(for: store.filteredCards) != nil)
            await store.decideDuplicates(batchSelection, duplicate: "copy")
            #expect(LaneServer.requests(to: endpoint).isEmpty)
            store.unsavedPairReviews.removeAll()

            // 3. On-device reading on one card in the batch rejects the entire batch.
            store.deviceReadingCardIds.insert("A")
            #expect(store.duplicateBatchIssue(for: store.filteredCards) != nil)
            await store.decideDuplicates(batchSelection, duplicate: "copy")
            #expect(LaneServer.requests(to: endpoint).isEmpty)
            store.deviceReadingCardIds.remove("A")

            // 4. Running Mac identity read blocks the entire batch.
            let runningRead = job(7, "Read on this Mac", lane: "work", kind: "identities", state: "running")
            let withRunning = fixture.replacingOccurrences(of: #""work":null"#, with: #""work":\#(runningRead)"#)
            store.takeLanes(of: try JSONDecoder().decode(AppState.self, from: Data(withRunning.utf8)))
            #expect(store.duplicateBatchIssue(for: store.filteredCards) != nil)
            await store.decideDuplicates(batchSelection, duplicate: "copy")
            #expect(LaneServer.requests(to: endpoint).isEmpty)

            // 5. Terminal identities read before state snapshot catches up blocks the batch.
            let doneRead = job(7, "Read on this Mac", lane: "work", kind: "identities", state: "done")
            let withDone = fixture.replacingOccurrences(of: #""work":null"#, with: #""work":\#(doneRead)"#)
            store.takeLanes(of: try JSONDecoder().decode(AppState.self, from: Data(withDone.utf8)))
            #expect(store.duplicateBatchIssue(for: store.filteredCards) != nil)
            await store.decideDuplicates(batchSelection, duplicate: "copy")
            #expect(LaneServer.requests(to: endpoint).isEmpty)

            // Positive: After refresh clears the Mac read snapshot and only an unrelated box has an unsaved review, box one posts.
            await store.refresh()
            let cardC = try #require(store.card(withId: "C"))
            store.unsavedPairReviews["C"] = AppStore.UnsavedPairReview(
                imageStamp: cardC.imageStamp, frontFile: cardC.frontFile, backFile: cardC.backFile,
                pending: false, editVersion: cardC.editVersion, deviceReviewVersion: nil, readBy: "Mac"
            )
            #expect(store.duplicateBatchIssue(for: store.filteredCards) == nil)
            await store.decideDuplicates(batchSelection, duplicate: "copy")
            let sent = LaneServer.requests(to: endpoint)
            #expect(sent.count == 1)
            #expect((sent.first?["card_ids"] as? [String]) == ["A", "B"])
        }
    }

    @MainActor @Test("A refresh after a lost turn or swap reply cannot settle a local pair disagreement")
    func refreshedRevisionKeepsUnsettledPair() async throws {
        for pending in [false, true] {
            for swap in [false, true] {
                try await withStore { store in
                    try prepareRead(store, Self.crossed(), pending: pending, reply: "", status: URLError.timedOut.rawValue)
                    #expect(await store.readCardOnDevice("A1") == false)
                    let saved = try #require(store.unsavedPairReviews["A1"])
                    let changed = """
                    {"library":"/test","cards":[{"card_id":"A1","batch":"one","unread":true,"position":1,
                      "edit_version":"card-v2","image_revision":"changed","second_look":"\(pending ? "yes" : "")",
                      "front_file":"\(swap ? "b.jpg" : "f.jpg")","back_file":"\(swap ? "f.jpg" : "b.jpg")"}],
                     "identity_queue":{"confirmed":0,"items":[]},
                     "home":{"source":{"key":"A","label":"Mac","host":"local","name":"test"},
                             "tasks":[],"boxes":[],"batch":"one","recent":[]}}
                    """
                    LaneServer.forget()
                    LaneServer.handler = { _, path, _ in path == "/api/state" ? (200, changed) : (404, "{}") }
                    await store.refresh()
                    let card = try #require(store.card(withId: "A1"))
                    #expect(card.imageRevision == "changed")
                    #expect(store.unsavedPairReviews["A1"] == saved)
                    #expect(!store.canTransformScan(card))
                    #expect(store.quickReviewConfirmIssue(for: card.id) != nil)
                    await store.retryPairReview(card.id)
                    #expect(store.unsavedPairReviews["A1"] == saved)
                    #expect(!LaneServer.routes.contains { $0.hasPrefix("POST ") })
                }
            }
        }
    }

    @MainActor @Test("Rotate and swap cannot silently release unsaved pair reviews while deliberate repair and settled holds remain operable")
    func transformScanPreservesUnsavedPairReviewsAndAllowsLegitimateSettlement() async throws {
        // Part 1: Failed device review blocks rotate/swap and preserves Quick Review, keep separate and grading holds;
        // failed repair keeps the hold while deliberate repair settles it.
        try await withStore { store in
            try prepareRead(store, Self.crossed(), reply: "", status: URLError.timedOut.rawValue)
            #expect(await store.readCardOnDevice("A1") == false)
            #expect(store.hasUnsavedPairReview(for: "A1"))
            let card = try #require(store.card(withId: "A1"))
            #expect(!store.canTransformScan(card))

            LaneServer.forget()
            await store.rotateCard("A1", side: "front", degrees: 90)
            await store.swapCard("A1")
            #expect(LaneServer.requests(to: "/api/card/A1/rotate").isEmpty)
            #expect(LaneServer.requests(to: "/api/card/A1/swap").isEmpty)
            #expect(store.hasUnsavedPairReview(for: "A1"))

            // Quick Review, grading and identity edits remain blocked.
            let quickJSON = #"""
            {"load_id":"first","version":"g1","items":[
              {"card_id":"A1","version":"va","year":"1975","brand":"TOPPS","player":"PETE ROSE",
               "card_number":"320","front_name":"PETE ROSE","printed_number":"320","ungraded":"5.00","choice":"confirm"}
            ]}
            """#
            let session = try JSONDecoder().decode(QuickSession.self, from: Data(quickJSON.utf8))
            #expect(store.quickReviewConfirmIssue(for: "A1") != nil)
            await #expect(throws: APIError.self) { _ = try await store.quickReview(.mark("A1", .confirm), session: session) }
            await #expect(throws: APIError.self) { _ = try await store.quickReview(.finish, session: session) }
            #expect(await store.aiGradeCard("A1") == false)
            #expect(await store.updateCard("A1", changes: ["own_grade": "8"]) == false)
            #expect(await store.updateCard("A1", changes: ["triage": "submit"]) == false)
            await store.setTriage(cards: [card], status: .submit)
            #expect(LaneServer.routes.isEmpty)

            // Direct non-refresh imageRevision mutation cannot silently clear unsavedPairReviews.
            store.state.cards[0].imageRevision = "local-turn"
            #expect(store.hasUnsavedPairReview(for: "A1"))
            store.state.cards[0].imageRevision = nil

            // A failed deliberate repair keeps unsavedPairReviews intact.
            let repairCard = RepairScan(
                cardID: "A1", version: "v", frontName: "", backName: "", number: "", warning: "",
                frontFile: "f.jpg", backFile: "b.jpg", imageRevision: nil,
                place: 1, total: 1, frontRotation: 0, backRotation: 0, manual: false
            )
            let request = RepairRequest(card: repairCard, side: .back, source: .replacement(Data([1, 2, 3])))
            let preview = RepairPreview(preview: "reviewed", checks: [.init(cardID: "A1", issues: [])], thumbnail: nil)
            let cleanRead = DeviceCardReading(confidence: .sure, year: "1975", brand: "Topps", cardNumber: "320", player: "PETE ROSE")
            store.deviceReader = { _, _, _, _, _, _, _ in cleanRead }
            LaneServer.handler = { _, path, _ in
                switch path {
                case "/image/f.jpg": return (200, "front")
                case "/api/repairs/apply": return (500, #"{"error":"Failed"}"#)
                default: return (404, "{}")
                }
            }
            await #expect(throws: APIError.self) { _ = try await store.repairScans(request, preview: preview, verified: true) }
            #expect(store.hasUnsavedPairReview(for: "A1"))

            // A successful deliberate repair that refreshes with a new image_revision legitimately settles the old unsaved pair review.
            let repairedState = #"""
            {"library":"/test","cards":[{"card_id":"A1","batch":"one","unread":true,"position":1,
              "edit_version":"card-v2","image_revision":"repaired-rev","front_file":"f.jpg","back_file":"b.jpg"}],
             "identity_queue":{"confirmed":0,"items":[]},
             "home":{"source":{"key":"A","label":"Mac","host":"local","name":"test"},
                     "tasks":[],"boxes":[],"batch":"one","recent":[]}}
            """#
            let receipt = #"{"activity_id":"rep-1","card_ids":["A1"],"manual":[],"needs_read":[],"image_revisions":{"A1":"repaired-rev"}}"#
            @MainActor func serve(_ reply: String) {
                LaneServer.handler = { _, path, _ in
                    switch path {
                    case "/image/f.jpg": return (200, "front")
                    case "/api/repairs/apply": return (200, reply)
                    case "/api/state": return (200, repairedState)
                    default: return (404, "{}")
                    }
                }
            }
            let oldReceipt = #"{"activity_id":"rep-1","card_ids":["A1"],"manual":[],"needs_read":[]}"#
            let originalState = store.state
            for reply in [oldReceipt, receipt.replacingOccurrences(of: "repaired-rev", with: "other-rev")] {
                serve(reply)
                _ = try await store.repairScans(request, preview: preview, verified: true)
                #expect(store.hasUnsavedPairReview(for: "A1"))
                store.state = originalState
            }
            for reply in [receipt.replacingOccurrences(of: "rep-1", with: ""),
                          receipt.replacingOccurrences(of: "A1", with: "B2")] {
                serve(reply)
                await #expect(throws: APIError.self) {
                    _ = try await store.repairScans(request, preview: preview, verified: true)
                }
                #expect(store.hasUnsavedPairReview(for: "A1"))
                store.state = originalState
            }
            serve(receipt)
            let repaired = try await store.repairScans(request, preview: preview, verified: true)
            #expect(repaired.cardIDs == ["A1"])
            #expect(!store.hasUnsavedPairReview(for: "A1"))
        }

        // Part 2: Settling a failed write via retryPairReview persists the server verify hold and re-enables legitimate rotate/swap.
        try await withStore { store in
            try prepareRead(store, Self.crossed(), reply: "", status: URLError.timedOut.rawValue)
            #expect(await store.readCardOnDevice("A1") == false)
            #expect(store.hasUnsavedPairReview(for: "A1"))

            let persistedVerify = #"""
            {"library":"/test","cards":[{"card_id":"A1","batch":"one","unread":true,"position":1,
              "edit_version":"card-v2","device_review_version":"pair-v2","front_file":"f.jpg","back_file":"b.jpg",
              "grade_review":{"action":"verify","ai_paused":true}}],
             "identity_queue":{"confirmed":0,"items":[{"card_id":"A1","version":"draft-v2","can_read":true,
              "read":true,"status":"review","check_pair":true}]},
             "home":{"source":{"key":"A","label":"Mac","host":"local","name":"test"},
                     "tasks":[],"boxes":[],"batch":"one","recent":[]}}
            """#
            let initialSnapshot = #"""
            {"library":"/test","cards":[{"card_id":"A1","batch":"one","unread":true,"position":1,
              "edit_version":"card-v1","device_review_version":"pair-v1","front_file":"f.jpg","back_file":"b.jpg"}],
             "identity_queue":{"confirmed":0,"items":[{"card_id":"A1","version":"draft-v1","can_read":true,
              "read":false,"status":"waiting","check_pair":false}]},
             "home":{"source":{"key":"A","label":"Mac","host":"local","name":"test"},
                     "tasks":[],"boxes":[],"batch":"one","recent":[]}}
            """#
            let stateCount = Counter()
            LaneServer.handler = { _, path, _ in
                switch path {
                case "/image/f.jpg", "/image/b.jpg": return (200, "scan")
                case "/api/ping": return (200, Self.reviewPing)
                case Self.readPath: return (200, Self.reviewSaved)
                case "/api/state":
                    stateCount.add()
                    return (200, stateCount.value == 1 ? initialSnapshot : persistedVerify)
                default: return (404, "{}")
                }
            }
            await store.retryPairReview("A1")
            #expect(!store.hasUnsavedPairReview(for: "A1"))
            let verifyCard = try #require(store.card(withId: "A1"))
            #expect(verifyCard.gradeReview?.action == "verify")
            #expect(store.canTransformScan(verifyCard))

            let swappedCardJSON = #"""
            {"card_id":"A1","batch":"one","unread":true,"position":1,"edit_version":"card-v3",
             "image_revision":"swapped-rev","front_file":"f.jpg","back_file":"b.jpg",
             "grade_review":{"action":"verify","ai_paused":true},"activity_id":"swap-1"}
            """#
            let swappedState = persistedVerify
                .replacingOccurrences(of: #""edit_version":"card-v2""#, with: #""edit_version":"card-v3","image_revision":"swapped-rev""#)
            LaneServer.handler = { _, path, _ in
                path == "/api/card/A1/swap" ? (200, swappedCardJSON) : (200, swappedState)
            }
            await store.swapCard("A1")
            #expect(LaneServer.requests(to: "/api/card/A1/swap").count == 1)
            #expect(store.card(withId: "A1")?.imageRevision == "swapped-rev")
            #expect(store.card(withId: "A1")?.gradeReview?.action == "verify")
        }

        // Part 3: If an unsaved pair review appears while a rotation is already in flight, rebinding keeps it held.
        try await withStore { store in
            let initial = #"""
            {"library":"/test","cards":[{"card_id":"A1","batch":"one","unread":true,"position":1,
              "edit_version":"card-v1","image_revision":"rev-1","front_file":"f.jpg","back_file":"b.jpg"}],
             "identity_queue":{"confirmed":0,"items":[]},
             "home":{"source":{"key":"A","label":"Mac","host":"local","name":"test"},
                     "tasks":[],"boxes":[],"batch":"one","recent":[]}}
            """#
            let rotatedCard = #"""
            {"card_id":"A1","batch":"one","unread":true,"position":1,"edit_version":"card-v2",
             "image_revision":"rev-2","front_file":"f.jpg","back_file":"b.jpg","activity_id":"rot-1"}
            """#
            let rotatedState = initial
                .replacingOccurrences(of: #""edit_version":"card-v1","image_revision":"rev-1""#,
                                      with: #""edit_version":"card-v2","image_revision":"rev-2""#)
            store.state = try JSONDecoder().decode(AppState.self, from: Data(initial.utf8))
            store.connectionStatus = .online
            var wait = LaneServer.delayNext("/api/card/A1/rotate").makeAsyncIterator()
            let task = Task { await store.rotateCard("A1", side: "front", degrees: 90) }
            let reply = try #require(await wait.next())
            let before = try #require(store.card(withId: "A1"))
            store.unsavedPairReviews["A1"] = AppStore.UnsavedPairReview(
                imageStamp: before.imageStamp, frontFile: before.frontFile, backFile: before.backFile,
                pending: false, editVersion: before.editVersion, deviceReviewVersion: nil, readBy: "Mac"
            )
            LaneServer.handler = { _, path, _ in path == "/api/state" ? (200, rotatedState) : (404, "{}") }
            reply(200, rotatedCard)
            await task.value
            #expect(store.card(withId: "A1")?.imageRevision == "rev-2")
            #expect(store.hasUnsavedPairReview(for: "A1"))
        }
    }

    @MainActor @Test("Offer originalID change keeps unresolved directed Mac reads visible and reconcilable under their original scope without retargeting")
    func directedMacReadOfferChangeVisibilityAndScopedReconciliation() async throws {
        let parts1 = ["a", "b", "c", "d"].map { String(repeating: $0, count: 64) }
        let parts2 = ["a", "b", "e", "f"].map { String(repeating: $0, count: 64) }
        func twoOriginalLibrary(target: String, work: String = "null") -> String {
            let version = (target == "first" ? parts1 : parts2).joined(separator: ".")
            return """
            {"library":"cards","home":{"source":{"key":"K","name":"C","host":"M","label":"Mac"},
             "batch":"box","tasks":[],"boxes":[],"recent":[]},"cards":[
             {"card_id":"first","batch":"box","front_file":"1f","back_file":"1b","card_code":"1975-X-1",
              "edit_version":"\(parts1[2])"},
             {"card_id":"second","batch":"box","front_file":"3f","back_file":"3b","card_code":"1975-X-2",
              "edit_version":"\(parts2[2])"},
             {"card_id":"repeat","batch":"retakes","front_file":"2f","back_file":"2b","second_look":"yes",
              "rescan_target":"\(target)","edit_version":"\(parts1[0])"}],
             "rescan_center":[{"card_id":"repeat","kind":"match","pulled":false,"requested":true,"priority":1,
              "locations":[],"reason":"","target_id":"\(target)","candidates":[],
              "local_read_version":"\(version)"}],
             "identity_queue":{"local_reader":true,"external_reader":false,"items":[],"confirmed":0},
             "jobs":{"scan":null,"work":\(work)}}
            """
        }

        // Case 1: Lost reply (uncertain) on "first", then offer switches to "second" (and nil).
        try await withStore { store in
            let offer1 = twoOriginalLibrary(target: "first")
            let offer2 = twoOriginalLibrary(target: "second")
            store.state = try JSONDecoder().decode(AppState.self, from: Data(offer1.utf8))
            store.connectionStatus = .online
            store.takeLanes(of: store.state)
            let plan1 = try #require(store.macRescanRead(scanID: "repeat", originalID: "first"))
            LaneServer.handler = { _, path, _ in path == "/api/state" ? (200, offer2) : (URLError.timedOut.rawValue, "") }
            await #expect(throws: APIError.self) { try await store.readOnMac(plan1) }
            #expect(LaneServer.requests(to: macRescanRoute).count == 1)

            // Work for "repeat" is blocked under "second", exact lookup stays nil (no silent retargeting),
            // while visibleDirectedMacReadOutcome surfaces the original ("first") target for reconciliation.
            #expect(store.hasUncertainMacRescanRead(scanID: "repeat", originalID: "second"))
            #expect(store.pendingReadIssue(for: "repeat") != nil)
            #expect(store.macRescanRead(scanID: "repeat", originalID: "second") == nil)
            #expect(store.directedMacReadOutcome(scanID: "repeat", originalID: "second") == nil)

            let visibleForSecond = try #require(store.visibleDirectedMacReadOutcome(scanID: "repeat", originalID: "second"))
            #expect(visibleForSecond.kind == .uncertain && visibleForSecond.needsReconciliation)
            #expect(visibleForSecond.target.scanID == "repeat" && visibleForSecond.target.originalID == "first")
            #expect(visibleForSecond.target.source == store.collectionSource)
            #expect(visibleForSecond.message.contains("first"))

            let visibleForNil = try #require(store.visibleDirectedMacReadOutcome(scanID: "repeat", originalID: nil))
            #expect(visibleForNil.target == visibleForSecond.target && visibleForNil.kind == .uncertain)

            // Calling reconcile with the new originalID ("second") or a mismatched source fails closed with zero requests.
            let routesBeforeWrong = LaneServer.routes
            #expect(await store.reconcileMacRescanRead(scanID: "repeat", originalID: "second") == false)
            let wrongSource = DirectedMacReadTarget(source: "http://other:8765|OTHER", scanID: "repeat", originalID: "first")
            #expect(await store.reconcileMacRescanRead(target: wrongSource) == false)
            #expect(LaneServer.routes == routesBeforeWrong)
            #expect(store.hasUncertainMacRescanRead(scanID: "repeat", originalID: "second"))

            // Offline / failing Jobs or state refresh during reconciliation keeps the original hold without extra reads.
            LaneServer.handler = { _, path, _ in path == "/api/jobs" ? (503, "{}") : (200, offer2) }
            #expect(await store.reconcileMacRescanRead(target: visibleForSecond.target) == false)
            #expect(store.hasUncertainMacRescanRead(scanID: "repeat", originalID: "second"))
            LaneServer.handler = { _, path, _ in
                path == "/api/jobs" ? (200, #"{"scan":null,"work":null,"queue":null}"#) : (503, "{}")
            }
            #expect(await store.reconcileMacRescanRead(target: visibleForSecond.target) == false)
            #expect(store.hasUncertainMacRescanRead(scanID: "repeat", originalID: "second"))
            #expect(LaneServer.requests(to: macRescanRoute).count == 1)

            // Once Jobs and state agree idle, reconciling the original target clears the hold without auto-reissuing a read.
            LaneServer.handler = { _, path, _ in
                path == "/api/jobs" ? (200, #"{"scan":null,"work":null,"queue":null}"#) : (200, offer2)
            }
            #expect(await store.reconcileMacRescanRead(target: visibleForSecond.target) == true)
            #expect(LaneServer.requests(to: macRescanRoute).count == 1)
            #expect(!store.hasUncertainMacRescanRead(scanID: "repeat", originalID: "second"))
            #expect(store.pendingReadIssue(for: "repeat") == nil)
            #expect(store.visibleDirectedMacReadOutcome(scanID: "repeat", originalID: "second") == nil)
            #expect(store.macRescanRead(scanID: "repeat", originalID: "second") != nil)
        }

        // Case 2: Superseded read on "first" is never shadowed by a prior terminal failure on "second".
        try await withStore { store in
            let offer2 = twoOriginalLibrary(target: "second")
            store.state = try JSONDecoder().decode(AppState.self, from: Data(offer2.utf8))
            store.connectionStatus = .online
            let failed2 = directedJob(20, marker: "a", state: "failed", message: "Old second failure.")
            let stateFailed2 = twoOriginalLibrary(target: "second", work: failed2)
            LaneServer.handler = { _, path, _ in path == macRescanRoute ? (200, failed2) : (200, stateFailed2) }
            let plan2 = try #require(store.macRescanRead(scanID: "repeat", originalID: "second"))
            try await store.readOnMac(plan2)
            #expect(store.directedMacReadOutcome(scanID: "repeat", originalID: "second")?.kind == .failed)

            // Offer switches to "first" with the same terminal work job in state;
            // outdated terminal failure on "second" must not appear for "first".
            let offer1WithFailed2 = twoOriginalLibrary(target: "first", work: failed2)
            store.state = try JSONDecoder().decode(AppState.self, from: Data(offer1WithFailed2.utf8))
            #expect(store.directedMacReadOutcome(scanID: "repeat", originalID: "first") == nil)
            #expect(store.visibleDirectedMacReadOutcome(scanID: "repeat", originalID: "first") == nil)

            // Start running read on "first", then supersede it and switch offer back to "second".
            let run1 = directedJob(21, marker: "b", state: "running")
            LaneServer.handler = { _, path, _ in path == macRescanRoute ? (200, run1) : (200, offer1WithFailed2) }
            let plan1 = try #require(store.macRescanRead(scanID: "repeat", originalID: "first"))
            try await store.readOnMac(plan1)
            let unrelated = job(22, "Prices", lane: "work", kind: "tool", state: "done", message: "Done")
            let offer2WithUnrelated = twoOriginalLibrary(target: "second", work: unrelated)
            LaneServer.handler = { _, path, _ in
                path == "/api/jobs" ? (200, #"{"scan":null,"work":\#(unrelated),"queue":null}"#) : (200, offer2WithUnrelated)
            }
            await store.refreshJobs()

            let surfaced = try #require(store.visibleDirectedMacReadOutcome(scanID: "repeat", originalID: "second"))
            #expect(surfaced.kind == .superseded && surfaced.needsReconciliation)
            #expect(surfaced.target.originalID == "first")
            #expect(store.directedMacReadOutcome(scanID: "repeat", originalID: "second")?.kind == .failed)
            #expect(await store.reconcileMacRescanRead(scanID: "repeat", originalID: "second") == false)

            LaneServer.handler = { _, path, _ in
                path == "/api/jobs" ? (200, #"{"scan":null,"work":null,"queue":null}"#) : (200, offer2)
            }
            #expect(await store.reconcileMacRescanRead(target: surfaced.target) == true)
            #expect(!store.hasUncertainMacRescanRead(scanID: "repeat", originalID: "second"))
            #expect(LaneServer.requests(to: macRescanRoute).count == 2)
        }
    }

    @MainActor @Test("Unresolved directed Mac reads protect the comparison original while keeping unrelated cards and known stopped jobs operable")
    func directedMacReadProtectsComparisonOriginalWhileUnresolved() async throws {
        let parts = ["a", "b", "c", "d"].map { String(repeating: $0, count: 64) }
        func library(work: String = "null") -> String {
            """
            {"library":"cards","home":{"source":{"key":"K","name":"C","host":"M","label":"Mac"},
             "batch":"box","tasks":[],"boxes":[],"recent":[]},"cards":[
             {"card_id":"first","batch":"box","front_file":"1f","back_file":"1b","card_code":"1975-X-1",
              "edit_version":"\(parts[2])","scanned_at":"2026-12-20T10:00:00Z"},
             {"card_id":"other","batch":"elsewhere","front_file":"3f","back_file":"3b","card_code":"1975-X-2",
              "edit_version":"\(String(repeating: "7", count: 64))","scanned_at":"2026-12-20T10:01:00Z"},
             {"card_id":"repeat","batch":"retakes","front_file":"2f","back_file":"2b","second_look":"yes",
              "rescan_target":"first","edit_version":"\(parts[0])","scanned_at":"2026-12-21T10:00:00Z"}],
             "rescan_center":[{"card_id":"repeat","kind":"match","pulled":false,"requested":true,"priority":1,
              "locations":[],"reason":"","target_id":"first","candidates":[],
              "local_read_version":"\(parts.joined(separator: "."))"}],
             "identity_queue":{"local_reader":true,"external_reader":true,"items":[],"confirmed":0},
             "jobs":{"scan":null,"work":\(work)}}
            """
        }

        try await withStore { store in
            let initial = library()
            store.state = try JSONDecoder().decode(AppState.self, from: Data(initial.utf8))
            store.connectionStatus = .online
            store.takeLanes(of: store.state)

            // Clean control: comparison original and unrelated card are both operable.
            let firstBefore = try #require(store.card(withId: "first"))
            let otherBefore = try #require(store.card(withId: "other"))
            #expect(store.pendingReadIssue(for: "first") == nil)
            #expect(store.canTransformScan(firstBefore))
            #expect(store.pendingReadIssue(for: "other") == nil)
            #expect(store.canTransformScan(otherBefore))

            // 1. Lost reply (uncertain) locks both scan and comparison original, not unrelated cards.
            let plan1 = try #require(store.macRescanRead(scanID: "repeat", originalID: "first"))
            LaneServer.handler = { _, path, _ in path == "/api/state" ? (200, initial) : (URLError.timedOut.rawValue, "") }
            await #expect(throws: APIError.self) { try await store.readOnMac(plan1) }
            #expect(store.hasUncertainMacRescanRead(scanID: "repeat", originalID: "first"))

            let firstDuring = try #require(store.card(withId: "first"))
            let otherDuring = try #require(store.card(withId: "other"))
            #expect(store.pendingReadIssue(for: "first") != nil)
            #expect(!store.canTransformScan(firstDuring))
            #expect(store.cardEditBlockReason(for: "first", changes: ["player": "OTHER"]) != nil)
            #expect(store.cardEditBlockReason(for: "first", changes: ["notes": "Compare"]) == nil)
            #expect(!store.canDispatchReaderWork(cardID: "first"))
            #expect(!store.canDispatchReaderWork(batch: "box"))
            #expect(!store.canDispatchReaderWork(batch: "retakes"))
            #expect(!store.canDispatchReaderWork())
            #expect(store.canDispatchReaderWork(batch: "elsewhere"))
            #expect(store.pendingReadIssue(for: "other") == nil)
            #expect(store.canTransformScan(otherDuring))
            #expect(store.cardEditBlockReason(for: "other", changes: ["player": "OK"]) == nil)
            #expect(store.canDispatchReaderWork(cardID: "other"))

            LaneServer.forget()
            LaneServer.handler = { _, _, _ in (200, initial) }
            await store.rotateCard("first", side: "front", degrees: 90)
            await store.swapCard("first")
            #expect(LaneServer.requests(to: "/api/card/first/rotate").isEmpty)
            #expect(LaneServer.requests(to: "/api/card/first/swap").isEmpty)

            LaneServer.handler = { _, path, _ in
                path == "/api/jobs" ? (200, #"{"scan":null,"work":null,"queue":null}"#) : (200, initial)
            }
            #expect(await store.reconcileMacRescanRead(scanID: "repeat", originalID: "first"))
            #expect(store.pendingReadIssue(for: "first") == nil)
            #expect(store.canTransformScan(firstDuring))

            // 2. Superseded running read also protects the comparison original while keeping unrelated cards open.
            let running = directedJob(30, marker: "a", state: "running")
            let unrelated = job(31, "Prices", lane: "work", kind: "tool", state: "done", message: "Done")
            let withUnrelated = library(work: unrelated)
            LaneServer.handler = { _, path, _ in path == macRescanRoute ? (200, running) : (200, initial) }
            let plan2 = try #require(store.macRescanRead(scanID: "repeat", originalID: "first"))
            try await store.readOnMac(plan2)
            LaneServer.handler = { _, path, _ in
                path == "/api/jobs" ? (200, #"{"scan":null,"work":\#(unrelated),"queue":null}"#) : (200, withUnrelated)
            }
            await store.refreshJobs()
            #expect(store.directedMacReadOutcome(scanID: "repeat", originalID: "first")?.kind == .superseded)
            #expect(store.pendingReadIssue(for: "first") != nil)
            #expect(!store.canTransformScan(firstDuring))
            #expect(store.pendingReadIssue(for: "other") == nil)
            LaneServer.forget()
            await store.rotateCard("first", side: "front", degrees: 90)
            await store.swapCard("first")
            #expect(LaneServer.requests(to: "/api/card/first/rotate").isEmpty)
            #expect(LaneServer.requests(to: "/api/card/first/swap").isEmpty)

            LaneServer.handler = { _, path, _ in
                path == "/api/jobs" ? (200, #"{"scan":null,"work":\#(unrelated),"queue":null}"#) : (200, withUnrelated)
            }
            #expect(await store.reconcileMacRescanRead(scanID: "repeat", originalID: "first"))
            #expect(store.pendingReadIssue(for: "first") == nil)

            // 3. A known stopped job (same run, done, empty card_ids) unlocks both cards without spurious hold.
            let runStop = directedJob(32, marker: "b", state: "running")
            let stopped = directedJob(32, marker: "b", state: "done",
                                      message: "Stopped after 0 of 1. No match saved. Check the rescan manually in Matches.")
            let withStopped = library(work: stopped)
            LaneServer.handler = { _, path, _ in path == macRescanRoute ? (200, runStop) : (200, initial) }
            let plan3 = try #require(store.macRescanRead(scanID: "repeat", originalID: "first"))
            try await store.readOnMac(plan3)
            LaneServer.handler = { _, path, _ in
                path == "/api/jobs" ? (200, #"{"scan":null,"work":\#(stopped),"queue":null}"#) : (200, withStopped)
            }
            await store.refreshJobs()
            let stoppedOut = try #require(store.directedMacReadOutcome(scanID: "repeat", originalID: "first"))
            #expect(stoppedOut.kind == .manual && stoppedOut.message.contains("Stopped after 0 of 1"))
            #expect(store.pendingReadIssue(for: "first") == nil)
            #expect(store.pendingReadIssue(for: "repeat") == nil)
            #expect(store.canTransformScan(firstDuring))
            #expect(store.macRescanRead(scanID: "repeat", originalID: "first") != nil)
        }
    }

    @MainActor @Test("Directed Mac read lockouts survive partial snapshots, clear on completed mutations, and release removed scans with proven terminal reconciliation")
    func directedMacReadSurvivesPartialSnapshotAndReconcilesRemovedScans() async throws {
        let parts = ["a", "b", "c", "d"].map { String(repeating: $0, count: 64) }
        func snapshot(
            includeRepeat: Bool = true,
            includeOffer: Bool = true,
            totalsCards: Int? = nil,
            repeatSecondLook: String = "yes",
            repeatDuplicate: String = "",
            repeatReadBy: String = "",
            work: String = "null"
        ) -> String {
            let repeatCard = includeRepeat ? """
            ,{"card_id":"repeat","batch":"retakes","front_file":"2f","back_file":"2b",
              "second_look":"\(repeatSecondLook)","duplicate":"\(repeatDuplicate)","read_by":"\(repeatReadBy)",
              "rescan_target":"first","edit_version":"\(parts[0])","scanned_at":"2026-12-21T10:00:00Z"}
            """ : ""
            let offer = includeOffer ? """
            {"card_id":"repeat","kind":"match","pulled":false,"requested":true,"priority":1,
             "locations":[],"reason":"","target_id":"first","candidates":[],
             "local_read_version":"\(parts.joined(separator: "."))"}
            """ : ""
            let totals = totalsCards.map { #""totals":{"cards":\#($0),"value":"10.00"},"# } ?? ""
            return """
            {"library":"cards","home":{"source":{"key":"K","name":"C","host":"M","label":"Mac"},
             "batch":"box","tasks":[],"boxes":[],"recent":[]},\(totals)"cards":[
             {"card_id":"first","batch":"box","front_file":"1f","back_file":"1b","card_code":"1975-X-1",
              "edit_version":"\(parts[2])","scanned_at":"2026-12-20T10:00:00Z"}\(repeatCard)],
             "rescan_center":[\(offer)],
             "identity_queue":{"local_reader":true,"external_reader":false,"items":[],"confirmed":0},
             "jobs":{"scan":null,"work":\(work)}}
            """
        }

        // Case 1: Partial snapshots (direct, mismatched totals, still-listed offer, or missing totals) keep lockout;
        // explicit Jobs reconciliation clears even when the scan is absent.
        try await withStore { store in
            let initial = snapshot(totalsCards: 1)
            store.state = try JSONDecoder().decode(AppState.self, from: Data(initial.utf8))
            store.connectionStatus = .online
            store.takeLanes(of: store.state)
            let plan = try #require(store.macRescanRead(scanID: "repeat", originalID: "first"))
            LaneServer.handler = { _, path, _ in path == "/api/state" ? (200, initial) : (URLError.timedOut.rawValue, "") }
            await #expect(throws: APIError.self) { try await store.readOnMac(plan) }
            #expect(store.hasUncertainMacRescanRead(scanID: "repeat", originalID: "first"))

            // Direct partial cards assignment omitting "repeat" must preserve lockout and outcome.
            let first = try #require(store.card(withId: "first"))
            store.state.cards = [first]
            #expect(store.hasUncertainMacRescanRead(scanID: "repeat", originalID: "first"))
            #expect(store.pendingReadIssue(for: "first") != nil)
            #expect(store.directedMacReadOutcome(scanID: "repeat", originalID: "first")?.kind == .uncertain)

            // Partial refresh with mismatched totals or offer still referencing "repeat" or nil totals keeps lockout.
            for partial in [
                snapshot(includeRepeat: false, includeOffer: false, totalsCards: 2),
                snapshot(includeRepeat: false, includeOffer: true, totalsCards: 1),
                snapshot(includeRepeat: false, includeOffer: false, totalsCards: nil),
            ] {
                LaneServer.handler = { _, path, _ in
                    path == "/api/jobs" ? (200, #"{"scan":null,"work":null,"queue":null}"#) : (200, partial)
                }
                await store.refresh()
                await store.refreshJobs()
                #expect(store.hasUncertainMacRescanRead(scanID: "repeat", originalID: "first"))
                #expect(store.pendingReadIssue(for: "first") != nil)
            }

            // Explicit Jobs+State reconciliation unlocks a removed scan even without totals.
            let removedNoTotals = snapshot(includeRepeat: false, includeOffer: false, totalsCards: nil)
            LaneServer.handler = { _, path, _ in
                path == "/api/jobs" ? (200, #"{"scan":null,"work":null,"queue":null}"#) : (200, removedNoTotals)
            }
            #expect(await store.reconcileMacRescanRead(scanID: "repeat", originalID: "first") == true)
            #expect(!store.hasUncertainMacRescanRead(scanID: "repeat", originalID: "first"))
            #expect(store.pendingReadIssue(for: "first") == nil)
        }

        // Case 2: Completed mutations on the scan (linked, kept separate, or hand-edited) clear the lockout.
        for mutation in [
            snapshot(repeatSecondLook: "yes", repeatDuplicate: "rescan", repeatReadBy: ""),
            snapshot(repeatSecondLook: "", repeatDuplicate: "", repeatReadBy: ""),
            snapshot(repeatSecondLook: "yes", repeatDuplicate: "", repeatReadBy: "hand"),
        ] {
            try await withStore { store in
                let initial = snapshot()
                store.state = try JSONDecoder().decode(AppState.self, from: Data(initial.utf8))
                store.connectionStatus = .online
                store.takeLanes(of: store.state)
                let plan = try #require(store.macRescanRead(scanID: "repeat", originalID: "first"))
                LaneServer.handler = { _, path, _ in path == "/api/state" ? (200, initial) : (URLError.timedOut.rawValue, "") }
                await #expect(throws: APIError.self) { try await store.readOnMac(plan) }
                #expect(store.hasUncertainMacRescanRead(scanID: "repeat", originalID: "first"))
                #expect(store.pendingReadIssue(for: "first") != nil)

                store.state = try JSONDecoder().decode(AppState.self, from: Data(mutation.utf8))
                #expect(!store.hasUncertainMacRescanRead(scanID: "repeat", originalID: "first"))
                #expect(store.pendingReadIssue(for: "first") == nil)
            }
        }

        // Case 3: Superseded read whose scan was deleted clears automatically once Jobs+State prove terminal removal,
        // without leaving a permanent lockout on the comparison original.
        try await withStore { store in
            let initial = snapshot(totalsCards: 1)
            store.state = try JSONDecoder().decode(AppState.self, from: Data(initial.utf8))
            store.connectionStatus = .online
            store.takeLanes(of: store.state)
            let running = directedJob(40, marker: "a", state: "running")
            LaneServer.handler = { _, path, _ in path == macRescanRoute ? (200, running) : (200, initial) }
            let plan = try #require(store.macRescanRead(scanID: "repeat", originalID: "first"))
            try await store.readOnMac(plan)

            // While an unrelated job is still running, removing the scan cannot clear the superseded lockout.
            let otherRunning = job(41, "Prices", lane: "work", kind: "tool", state: "running")
            let removedWhileRunning = snapshot(includeRepeat: false, includeOffer: false, totalsCards: 1, work: otherRunning)
            LaneServer.handler = { _, path, _ in
                path == "/api/jobs" ? (200, #"{"scan":null,"work":\#(otherRunning),"queue":null}"#) : (200, removedWhileRunning)
            }
            await store.refreshJobs()
            await store.refresh()
            #expect(store.hasUncertainMacRescanRead(scanID: "repeat", originalID: "first"))
            #expect(store.pendingReadIssue(for: "first") != nil)

            // Once the replacement job finishes and a consistent complete snapshot confirms removal, lockout releases.
            let otherDone = job(41, "Prices", lane: "work", kind: "tool", state: "done", message: "Done")
            let removedTerminal = snapshot(includeRepeat: false, includeOffer: false, totalsCards: 1, work: otherDone)
            LaneServer.handler = { _, path, _ in
                path == "/api/jobs" ? (200, #"{"scan":null,"work":\#(otherDone),"queue":null}"#) : (200, removedTerminal)
            }
            await store.refreshJobs()
            #expect(!store.hasUncertainMacRescanRead(scanID: "repeat", originalID: "first"))
            #expect(store.pendingReadIssue(for: "first") == nil)
        }

        // Case 4: A known terminal job finishing after the scan was removed leaves zero lockout.
        try await withStore { store in
            let initial = snapshot(totalsCards: 1)
            store.state = try JSONDecoder().decode(AppState.self, from: Data(initial.utf8))
            store.connectionStatus = .online
            store.takeLanes(of: store.state)
            let running = directedJob(42, marker: "c", state: "running")
            let done = directedJob(42, marker: "c", state: "done", cardIds: ["repeat"])
            let removedDone = snapshot(includeRepeat: false, includeOffer: false, totalsCards: 1, work: done)
            LaneServer.handler = { _, path, _ in path == macRescanRoute ? (200, running) : (200, initial) }
            let plan = try #require(store.macRescanRead(scanID: "repeat", originalID: "first"))
            try await store.readOnMac(plan)
            LaneServer.handler = { _, path, _ in
                path == "/api/jobs" ? (200, #"{"scan":null,"work":\#(done),"queue":null}"#) : (200, removedDone)
            }
            await store.refreshJobs()
            #expect(!store.hasUncertainMacRescanRead(scanID: "repeat", originalID: "first"))
            #expect(store.pendingReadIssue(for: "first") == nil)
            #expect(store.directedMacReadOutcome(scanID: "repeat", originalID: "first") == nil)
        }
    }

    @MainActor @Test("Terminal directed Mac read outcomes honor TrackedMacRescanRead.version across failed, problem, manual and version-changing review consumption")
    func directedMacReadTerminalOutcomesRespectVersionAndReviewConsumption() async throws {
        let a = String(repeating: "a", count: 64)
        let b = String(repeating: "b", count: 64)
        let c = String(repeating: "c", count: 64)
        let d = String(repeating: "d", count: 64)
        let e = String(repeating: "e", count: 64)
        let f = String(repeating: "f", count: 64)
        let nine = String(repeating: "9", count: 64)

        func versionedLibrary(
            scanEdit: String = a,
            scanSig: String = b,
            origEdit: String = c,
            origSig: String = d,
            scanSecondLook: String = "yes",
            scanReadBy: String = "",
            scanWarning: String? = nil,
            scanImageRev: String? = nil,
            origImageRev: String? = nil,
            includeOfferVersion: Bool = true,
            work: String = "null"
        ) -> String {
            let warn = scanWarning.map { #","read_warning":"\#($0)""# } ?? ""
            let sRev = scanImageRev.map { #","image_revision":"\#($0)""# } ?? ""
            let oRev = origImageRev.map { #","image_revision":"\#($0)""# } ?? ""
            let offerVer = includeOfferVersion
                ? #","local_read_version":"\#([scanEdit, scanSig, origEdit, origSig].joined(separator: "."))""#
                : ""
            return """
            {"library":"cards","home":{"source":{"key":"K","name":"C","host":"M","label":"Mac"},
             "batch":"box","tasks":[],"boxes":[],"recent":[]},"cards":[
             {"card_id":"first","batch":"box","front_file":"1f","back_file":"1b","card_code":"1975-X-1",
              "edit_version":"\(origEdit)","scanned_at":"2026-12-20T10:00:00Z"\(oRev)},
             {"card_id":"repeat","batch":"retakes","front_file":"2f","back_file":"2b","second_look":"\(scanSecondLook)",
              "rescan_target":"first","read_by":"\(scanReadBy)","edit_version":"\(scanEdit)",
              "scanned_at":"2026-12-21T10:00:00Z"\(warn)\(sRev)}],
             "rescan_center":[{"card_id":"repeat","kind":"match","pulled":false,"requested":true,"priority":1,
              "locations":[],"reason":"","target_id":"first","candidates":[]\(offerVer)}],
             "identity_queue":{"local_reader":true,"external_reader":false,"items":[],"confirmed":0},
             "jobs":{"scan":null,"work":\(work)}}
            """
        }

        // 1. Stale .failed, .problem, and .manual outcomes drop when scan editVersion, original editVersion,
        // localReadVersion signature, or scan/original media changes.
        let nonWritingCases: [(DirectedMacReadOutcome.Kind, String)] = [
            (.failed, directedJob(50, marker: "a", state: "failed", message: "Old failure.", problem: "Reader error.")),
            (.problem, directedJob(51, marker: "b", state: "done", message: "No match saved.", problem: "1 skipped.")),
            (.manual, directedJob(52, marker: "c", state: "done", message: "No match saved. Check Matches.")),
        ]
        for (expectedKind, terminalJob) in nonWritingCases {
            let mutations: [(String, String)] = [
                ("scan edit_version", versionedLibrary(scanEdit: f, work: terminalJob)),
                ("original edit_version", versionedLibrary(origEdit: nine, work: terminalJob)),
                ("local_read_version scan signature", versionedLibrary(scanSig: f, work: terminalJob)),
                ("local_read_version original signature", versionedLibrary(origSig: nine, work: terminalJob)),
                ("scan image_revision", versionedLibrary(scanImageRev: "rot-1", work: terminalJob)),
                ("original image_revision", versionedLibrary(origImageRev: "rot-2", work: terminalJob)),
            ]
            for (label, changed) in mutations {
                try await withStore { store in
                    let base = versionedLibrary()
                    let withJob = versionedLibrary(work: terminalJob)
                    store.state = try JSONDecoder().decode(AppState.self, from: Data(base.utf8))
                    store.connectionStatus = .online
                    store.takeLanes(of: store.state)
                    LaneServer.handler = { _, path, _ in path == macRescanRoute ? (200, terminalJob) : (200, withJob) }
                    let plan = try #require(store.macRescanRead(scanID: "repeat", originalID: "first"))
                    try await store.readOnMac(plan)
                    #expect(store.directedMacReadOutcome(scanID: "repeat", originalID: "first")?.kind == expectedKind)

                    store.state = try JSONDecoder().decode(AppState.self, from: Data(changed.utf8))
                    #expect(store.directedMacReadOutcome(scanID: "repeat", originalID: "first") == nil,
                            "\(expectedKind) must drop after \(label) changes")
                    #expect(store.visibleDirectedMacReadOutcome(scanID: "repeat", originalID: "first") == nil,
                            "\(expectedKind) must not remain visible after \(label) changes")
                }
            }
        }

        // 2. Real .review consumption changes scan.editVersion (and removes local_read_version) while keeping .review visible,
        // then drops .review on any subsequent change to scan, original, or media.
        let baseReview = versionedLibrary()
        let reviewJob = directedJob(53, marker: "d", state: "done",
                                    message: "Check the rescan in Matches. The reading needs review and no copy was linked.",
                                    cardIds: ["repeat"])
        let consumedReview = versionedLibrary(
            scanEdit: e,
            scanSecondLook: "review",
            scanReadBy: "Mac",
            scanWarning: "Different names appear on the two faces.",
            includeOfferVersion: false,
            work: reviewJob
        )
        try await withStore { store in
            store.state = try JSONDecoder().decode(AppState.self, from: Data(baseReview.utf8))
            store.connectionStatus = .online
            store.takeLanes(of: store.state)
            LaneServer.handler = { _, path, _ in path == macRescanRoute ? (200, reviewJob) : (200, consumedReview) }
            let plan = try #require(store.macRescanRead(scanID: "repeat", originalID: "first"))
            try await store.readOnMac(plan)

            let revOut = try #require(store.directedMacReadOutcome(scanID: "repeat", originalID: "first"))
            #expect(revOut.kind == .review)
            #expect(store.visibleDirectedMacReadOutcome(scanID: "repeat", originalID: "first")?.kind == .review)
            #expect(store.pendingReadIssue(for: "first") == nil)
            #expect(store.pendingReadIssue(for: "repeat") == nil)

            // Re-applying the exact same settled state keeps .review visible.
            store.state = try JSONDecoder().decode(AppState.self, from: Data(consumedReview.utf8))
            #expect(store.directedMacReadOutcome(scanID: "repeat", originalID: "first")?.kind == .review)
        }

        // Any subsequent scan editVersion change, original editVersion change, or media change drops stale .review.
        for later in [
            versionedLibrary(scanEdit: f, scanSecondLook: "review", scanReadBy: "Mac",
                             scanWarning: "Different names appear on the two faces.", includeOfferVersion: false, work: reviewJob),
            versionedLibrary(scanEdit: e, origEdit: nine, scanSecondLook: "review", scanReadBy: "Mac",
                             scanWarning: "Different names appear on the two faces.", includeOfferVersion: false, work: reviewJob),
            versionedLibrary(scanEdit: e, scanSecondLook: "review", scanReadBy: "Mac",
                             scanWarning: "Different names appear on the two faces.", scanImageRev: "rot-1",
                             includeOfferVersion: false, work: reviewJob),
        ] {
            try await withStore { store in
                store.state = try JSONDecoder().decode(AppState.self, from: Data(baseReview.utf8))
                store.connectionStatus = .online
                store.takeLanes(of: store.state)
                LaneServer.handler = { _, path, _ in path == macRescanRoute ? (200, reviewJob) : (200, consumedReview) }
                let plan = try #require(store.macRescanRead(scanID: "repeat", originalID: "first"))
                try await store.readOnMac(plan)
                #expect(store.directedMacReadOutcome(scanID: "repeat", originalID: "first")?.kind == .review)
                store.state = try JSONDecoder().decode(AppState.self, from: Data(later.utf8))
                #expect(store.directedMacReadOutcome(scanID: "repeat", originalID: "first") == nil)
                #expect(store.visibleDirectedMacReadOutcome(scanID: "repeat", originalID: "first") == nil)
            }
        }

        // 3. A writing job whose first current snapshot shows a changed waiting scan (not review consumption) drops .review.
        try await withStore { store in
            let base = versionedLibrary()
            let reviewJob = directedJob(54, marker: "e", state: "done",
                                        message: "Check the rescan in Matches.", cardIds: ["repeat"])
            let unrelatedWaiting = versionedLibrary(scanEdit: f, scanSecondLook: "yes", scanReadBy: "", work: reviewJob)
            store.state = try JSONDecoder().decode(AppState.self, from: Data(base.utf8))
            store.connectionStatus = .online
            store.takeLanes(of: store.state)
            LaneServer.handler = { _, path, _ in path == macRescanRoute ? (200, reviewJob) : (200, unrelatedWaiting) }
            let plan = try #require(store.macRescanRead(scanID: "repeat", originalID: "first"))
            try await store.readOnMac(plan)
            #expect(store.directedMacReadOutcome(scanID: "repeat", originalID: "first") == nil)
            #expect(store.visibleDirectedMacReadOutcome(scanID: "repeat", originalID: "first") == nil)
        }
    }

    @MainActor @Test("Scan findings bind load-time snapshots across files, stamps, revisions, editVersion, client/source and linked verify/position holds")
    func findingSnapshotAndLinkedHoldsGuardSaveFinding() async throws {
        try await withStore { store in
            let sha = "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
            let fid1 = "0123456789abcdef01234567"
            let fid2 = "fedcba9876543210fedcba98"
            let baseSnapshot = #"""
            {"library":"/cards",
             "home":{"source":{"key":"lib-a","name":"Cards","host":"mac","label":"Mac"},
                     "tasks":[],"boxes":[],"batch":"box01","recent":[]},
             "cards":[
               {"card_id":"clean","batch":"box01","front_file":"f1.jpg","back_file":"b1.jpg",
                "scanned_at":"2026-12-29T10:00:00Z","image_revision":"img-1","edit_version":"ev-1","note":"ok"}
             ]}
            """#
            let evidenceJSON = """
            {"side":"front","width":400,"height":600,"image_sha256":"\(sha)","corners_seen":4,"edges_seen":2,
             "other_limited":false,"centering_limited":false,"revision":"r1","decisions":{},"findings":[
              {"id":"\(fid1)","category":"corners","point":[10,10],"path":[],"title":"Top-left corner",
               "confidence":"high","limited":true,"detail":"Wear","impact":"Limits grade"},
              {"id":"\(fid2)","category":"edges","point":[20,100],"path":[],"title":"Left edge",
               "confidence":"medium","limited":false,"detail":"Marks","impact":"Review only"}
             ]}
            """
            let evidencePath = "/api/card/clean/evidence"
            let baseState = try JSONDecoder().decode(AppState.self, from: Data(baseSnapshot.utf8))
            var report = try JSONDecoder().decode(ScanEvidence.self, from: Data(evidenceJSON.utf8))
            let backReport = try JSONDecoder().decode(
                ScanEvidence.self,
                from: Data(evidenceJSON.replacingOccurrences(of: #""side":"front""#, with: #""side":"back""#).utf8)
            )
            store.state = baseState
            store.connectionStatus = .online
            let loaded = try #require(store.findingSnapshot(for: "clean", side: "front"))
            #expect(store.findingSnapshotIsCurrent(loaded))
            #expect(store.findingSaveIssue(for: "clean") == nil)

            // 1. Pre-POST stale-snapshot mutations reject before any network call.
            let mutations: [(String, @MainActor () throws -> Void)] = [
                ("scannedAt", { store.state.cards[0].scannedAt = "2026-12-29T11:00:00Z" }),
                ("editVersion", { store.state.cards[0].editVersion = "ev-2" }),
                ("oppositeFile", { store.state.cards[0].backFile = "b2.jpg" }),
                ("sameFile", { store.state.cards[0].frontFile = "f2.jpg" }),
                ("imageRevision", { store.state.cards[0].imageRevision = "img-2" }),
                ("imageVersions", { store.imageVersions["clean"] = 1 }),
                ("metadata", { store.state.cards[0].note = "edited" }),
                ("sourceKey", {
                    let other = baseSnapshot.replacingOccurrences(of: #""key":"lib-a""#, with: #""key":"lib-b""#)
                    store.state = try JSONDecoder().decode(AppState.self, from: Data(other.utf8))
                }),
                ("clientChange", {
                    store.authToken = "rotated-token"
                    _ = store.client
                }),
            ]
            for (_, mutate) in mutations {
                store.authToken = ""
                store.imageVersions = [:]
                store.state = baseState
                store.connectionStatus = .online
                let snap = try #require(store.findingSnapshot(for: "clean", side: "front"))
                try mutate()
                #expect(!store.findingSnapshotIsCurrent(snap))
                await #expect(throws: APIError.self) {
                    _ = try await store.saveFinding("clean", report: report, findingID: fid1,
                                                    decision: .wear, snapshot: snap)
                }
            }
            // Side mismatch on load-time snapshot rejects before posting.
            store.authToken = ""
            store.imageVersions = [:]
            store.state = baseState
            store.connectionStatus = .online
            let frontSnap = try #require(store.findingSnapshot(for: "clean", side: "front"))
            await #expect(throws: APIError.self) {
                _ = try await store.saveFinding("clean", report: backReport, findingID: fid1,
                                                decision: .wear, snapshot: frontSnap)
            }
            #expect(LaneServer.requests(to: evidencePath).isEmpty)

            // 2. Linked verify hold and linked position conflict block before posting, while an
            // unrelated possible duplicate does not falsely hold the card.
            let linkedVerifyCard = try JSONDecoder().decode(Card.self, from: Data(#"""
            {"card_id":"rescan_v","batch":"box01","duplicate":"rescan","same_as":"clean",
             "front_file":"rf.jpg","back_file":"rb.jpg","grade_review":{"ai_paused":true,"action":"verify"}}
            """#.utf8))
            store.state.cards.append(linkedVerifyCard)
            #expect(store.findingSaveIssue(for: "clean") != nil)
            await #expect(throws: APIError.self) {
                _ = try await store.saveFinding("clean", report: report, findingID: fid1,
                                                decision: .wear, snapshot: frontSnap)
            }
            store.state = baseState

            let linkedPosCard = try JSONDecoder().decode(Card.self, from: Data(#"""
            {"card_id":"rescan_p","batch":"box01","duplicate":"rescan","same_as":"clean",
             "front_file":"rf.jpg","back_file":"rb.jpg","position_conflict":true}
            """#.utf8))
            var projected = Card(cardId: "remote", batch: "box01")
            projected.positionReview = PositionReview(members: ["clean", "remote"], counted: ["clean"], unassigned: [])
            store.state.cards.append(projected)
            #expect(store.findingSaveIssue(for: "clean") != nil)
            await #expect(throws: APIError.self) {
                _ = try await store.saveFinding("clean", report: report, findingID: fid1,
                                                decision: .wear, snapshot: frontSnap)
            }
            store.state = baseState
            store.state.cards.append(linkedPosCard)
            #expect(store.findingSaveIssue(for: "clean") != nil)
            await #expect(throws: APIError.self) {
                _ = try await store.saveFinding("clean", report: report, findingID: fid1,
                                                decision: .wear, snapshot: frontSnap)
            }
            store.state = baseState

            let possibleDup = try JSONDecoder().decode(Card.self, from: Data(#"""
            {"card_id":"dup_other","batch":"box01","duplicate":"","same_as":"clean",
             "front_file":"df.jpg","back_file":"db.jpg","grade_review":{"ai_paused":true,"action":"verify"}}
            """#.utf8))
            store.state.cards.append(possibleDup)
            #expect(store.findingSaveIssue(for: "clean") == nil)
            store.state = baseState
            #expect(LaneServer.requests(to: evidencePath).isEmpty)

            // 3. In-flight editVersion, scannedAt, imageVersions and linked verify/position changes reject reply.
            let inFlightMutations: [@MainActor () -> Void] = [
                { store.state.cards[0].editVersion = "ev-9" },
                { store.state.cards[0].scannedAt = "2026-12-29T12:00:00Z" },
                { store.imageVersions["clean"] = 2 },
                { store.state.cards.append(linkedVerifyCard) },
                { store.state.cards.append(linkedPosCard) },
            ]
            for mutate in inFlightMutations {
                store.imageVersions = [:]
                store.state = baseState
                let snap = try #require(store.findingSnapshot(for: "clean", side: "front"))
                var delayed = LaneServer.delayNext(evidencePath).makeAsyncIterator()
                let write = Task {
                    try await store.saveFinding("clean", report: report, findingID: fid1,
                                                decision: .print, snapshot: snap)
                }
                let respond = try #require(await delayed.next())
                mutate()
                respond(200, #"{"revision":"r2","decisions":{"\#(fid1)":"print"}}"#)
                await #expect(throws: APIError.self) { _ = try await write.value }
            }

            // 4. Positive: clean load-time snapshot saves sequential opaque 24-hex findings cleanly.
            LaneServer.forget()
            store.imageVersions = [:]
            store.state = baseState
            let cleanSnap = try #require(store.findingSnapshot(for: "clean", side: "front"))
            LaneServer.handler = { _, path, body in
                guard path == evidencePath else { return (404, "{}") }
                if body["finding_id"] as? String == fid1 {
                    return (200, #"{"revision":"r2","decisions":{"\#(fid1)":"wear"}}"#)
                }
                return (200, #"{"revision":"r3","decisions":{"\#(fid1)":"wear","\#(fid2)":"scan"}}"#)
            }
            let first = try await store.saveFinding("clean", report: report, findingID: fid1,
                                                    decision: .wear, snapshot: cleanSnap)
            report.apply(first)
            let second = try await store.saveFinding("clean", report: report, findingID: fid2,
                                                     decision: .scan, snapshot: cleanSnap)
            report.apply(second)
            #expect(report.revision == "r3" && report.decisions[fid1] == .wear && report.decisions[fid2] == .scan)
            #expect(LaneServer.requests(to: evidencePath).count == 2)
        }
    }

    @MainActor @Test("QualityReminder requires all supplied current faces, live media versions and no direct or linked verify/position holds")
    func qualityReminderRequiresCurrentFacesAndLinkedHolds() async throws {
        try await withStore { store in
            let snapshot = #"""
            {"library":"/test",
             "cards":[{"card_id":"A1","batch":"one","position":1,"edit_version":"card-v1",
                       "scanned_at":"2026-12-29T10:00:00Z","front_file":"f.jpg","back_file":"b.jpg"}],
             "home":{"source":{"key":"A","label":"Mac","host":"local","name":"test"},
                     "tasks":[],"boxes":[],"batch":"one","recent":[]}}
            """#
            let repair = #"""
            {"card":{"card_id":"A1","version":"repair-v1","front_name":"","back_name":"","number":"","warning":"",
              "front_file":"f.jpg","back_file":"b.jpg","place":1,"total":1,"front_rotation":0,"back_rotation":0,
              "manual":false},"neighbors":[],"issues":[],"previous":"","next":"","can_dismiss":true}
            """#
            let dismissPath = "/api/repairs/dismiss"
            let dismissReply = #"{"card_ids":["A1"],"manual":[],"needs_read":[],"activity_id":"act1","reviewed":true}"#
            let baseState = try JSONDecoder().decode(AppState.self, from: Data(snapshot.utf8))
            let detail = try JSONDecoder().decode(RepairDetail.self, from: Data(repair.utf8))
            store.state = baseState
            store.connectionStatus = .online

            // The receipt must describe the version on screen before the request started.
            let repairClient = try #require(store.client)
            for wrong in [
                repair.replacingOccurrences(of: "f.jpg", with: "stranger.jpg"),
                repair.replacingOccurrences(of: #""manual":false"#, with: #""manual":false,"image_revision":"other""#),
            ] {
                LaneServer.handler = { _, _, _ in (200, wrong) }
                await #expect(throws: APIError.self) { _ = try await store.loadRepairDetail("A1", using: repairClient) }
            }
            let legacy = repair.replacingOccurrences(of: #""front_file":"f.jpg","back_file":"b.jpg","#, with: "")
            LaneServer.handler = { _, path, _ in path == "/api/state" ? (200, snapshot) : (200, legacy) }
            store.state.cards[0].frontFile = "stale.jpg"
            let currentLegacy = try await store.loadRepairDetail("A1", using: repairClient)
            #expect(currentLegacy.card.frontFile == nil && store.state.cards.first?.frontFile == "f.jpg")
            store.state = baseState
            var linked = Card(cardId: "R", batch: "two", sameAs: "A1", duplicate: "rescan")
            store.state.cards.append(linked)
            var delayed = LaneServer.delayNext("/api/repairs").makeAsyncIterator()
            let request = Task { try await store.loadRepairDetail("A1", using: repairClient) }
            let complete = try #require(await delayed.next())
            linked.positionConflict = true
            store.state.cards[1] = linked
            complete(200, repair)
            await #expect(throws: APIError.self) { _ = try await request.value }
            for change in ["version", "card", "unrelated"] {
                store.state = baseState
                store.imageVersions = [:]
                var pending = LaneServer.delayNext("/api/repairs").makeAsyncIterator()
                let load = Task { try await store.loadRepairDetail("A1", using: repairClient) }
                let reply = try #require(await pending.next())
                if change == "card" { store.state.cards[0].backFile = "new.jpg" }
                if change == "version" { store.imageVersions["A1"] = 1 }
                if change == "unrelated" { store.imageVersions["B1"] = 1 }
                reply(200, repair)
                if change == "unrelated" {
                    let current = try await load.value
                    #expect(store.qualityReminder(for: current) != nil)
                } else {
                    await #expect(throws: APIError.self) { _ = try await load.value }
                }
            }
            store.imageVersions = [:]
            store.state = baseState
            LaneServer.forget()

            // 1. Cached preview fallback is rejected when requireCurrent is true on fetch error.
            let cachedBytes = Data("cached-preview".utf8)
            let freshBytes = Data("fresh-preview".utf8)
            await store.cache.saveImage(cachedBytes, etag: "e1",
                                        relativePath: store.imageCacheKey("f.jpg"), width: 960)
            LaneServer.handler = { _, path, _ in
                if path == "/image/f.jpg" { return (500, "{}") }
                return (404, "{}")
            }
            #expect(await store.loadImageData(relativePath: "f.jpg", width: 960, forceRefresh: true,
                                              requireCurrent: false) == cachedBytes)
            #expect(await store.loadImageData(relativePath: "f.jpg", width: 960, forceRefresh: false,
                                              requireCurrent: true) == nil)
            LaneServer.handler = { _, path, _ in
                if path == "/image/f.jpg" { return (200, "fresh-preview") }
                if path == dismissPath { return (200, dismissReply) }
                return (404, "{}")
            }
            #expect(await store.loadImageData(relativePath: "f.jpg", width: 960, forceRefresh: false,
                                              requireCurrent: true) == freshBytes)

            // 2. Both supplied faces must be currently available before dismissal.
            let reminder = try #require(store.qualityReminder(for: detail))
            #expect(reminder.requiredSides == Set([.front, .back]))
            var faces = AppStore.QualityReminder.Faces()
            #expect(!faces.canDismiss(reminder) && faces.approval(for: reminder) == nil)
            await #expect(throws: APIError.self) {
                _ = try await store.dismissQualityReminder(reminder, faces: faces)
            }
            faces.show(reminder, side: .front, available: true)
            #expect(!faces.canDismiss(reminder) && faces.approval(for: reminder) == nil)
            await #expect(throws: APIError.self) {
                _ = try await store.dismissQualityReminder(reminder, faces: faces)
            }
            faces.show(reminder, side: .back, available: true)
            #expect(faces.canDismiss(reminder))
            let approval = try #require(faces.approval(for: reminder))

            // Availability drop immediately revokes readiness.
            faces.show(reminder, side: .back, available: false)
            #expect(!faces.canDismiss(reminder) && faces.approval(for: reminder) == nil)
            faces.show(reminder, side: .back, available: true)

            // 3. Direct verify, linked verify, linked positionConflict and imageVersions bump all block dismissal.
            let linkedVerify = try JSONDecoder().decode(Card.self, from: Data(#"""
            {"card_id":"A2","batch":"one","duplicate":"rescan","same_as":"A1",
             "front_file":"f2.jpg","back_file":"b2.jpg","grade_review":{"ai_paused":true,"action":"verify"}}
            """#.utf8))
            let linkedPosition = try JSONDecoder().decode(Card.self, from: Data(#"""
            {"card_id":"A3","batch":"one","duplicate":"rescan","same_as":"A1",
             "front_file":"f3.jpg","back_file":"b3.jpg","position_conflict":true}
            """#.utf8))
            let directVerify = try JSONDecoder().decode(
                GradeReview.self, from: Data(#"{"action":"verify","ai_paused":true}"#.utf8)
            )

            store.state.cards[0].gradeReview = directVerify
            #expect(store.qualityReminder(for: detail) == nil)
            await #expect(throws: APIError.self) { _ = try await store.dismissQualityReminder(approval) }
            store.state = baseState

            store.state.cards.append(linkedVerify)
            #expect(store.qualityReminder(for: detail) == nil)
            await #expect(throws: APIError.self) { _ = try await store.dismissQualityReminder(approval) }
            store.state = baseState

            var projected = Card(cardId: "remote", batch: "one")
            projected.positionReview = PositionReview(members: ["A1", "remote"], counted: ["A1"], unassigned: ["remote"])
            store.state.cards.append(projected)
            #expect(store.qualityReminder(for: detail) == nil)
            await #expect(throws: APIError.self) { _ = try await store.dismissQualityReminder(approval) }
            store.state = baseState

            store.state.cards.append(linkedPosition)
            #expect(store.qualityReminder(for: detail) == nil)
            await #expect(throws: APIError.self) { _ = try await store.dismissQualityReminder(approval) }
            store.state = baseState

            store.imageVersions["A1"] = 1
            let bumpedReminder = try #require(store.qualityReminder(for: detail))
            #expect(bumpedReminder != reminder)
            #expect(!faces.canDismiss(bumpedReminder))
            await #expect(throws: APIError.self) { _ = try await store.dismissQualityReminder(approval) }
            store.imageVersions = [:]
            #expect(LaneServer.requests(to: dismissPath).isEmpty)

            // 4. In-flight linked verify hold and imageVersions increment reject reply.
            let inFlightReminderMutations: [@MainActor () -> Void] = [
                { store.state.cards.append(linkedVerify) },
                { store.imageVersions["A1"] = 2 },
            ]
            for mutate in inFlightReminderMutations {
                store.imageVersions = [:]
                store.state = baseState
                var delayed = LaneServer.delayNext(dismissPath).makeAsyncIterator()
                let attempt = Task { try await store.dismissQualityReminder(approval) }
                let reply = try #require(await delayed.next())
                mutate()
                reply(200, dismissReply)
                await #expect(throws: APIError.self) { _ = try await attempt.value }
            }

            // 5. Positive two-sided dismissal succeeds when both live faces are ready.
            LaneServer.forget()
            store.imageVersions = [:]
            store.state = baseState
            #expect(try await store.dismissQualityReminder(approval).reviewed == true)
            #expect(LaneServer.requests(to: dismissPath).count == 1)

            // 6. Single-sided (missing back) requires only the supplied front face; zero supplied faces never dismiss.
            let frontOnlyState = try JSONDecoder().decode(
                AppState.self,
                from: Data(snapshot.replacingOccurrences(of: #""back_file":"b.jpg""#, with: #""back_file":"""#).utf8)
            )
            let frontOnlyDetail = try JSONDecoder().decode(
                RepairDetail.self,
                from: Data(repair.replacingOccurrences(of: #""back_file":"b.jpg""#, with: #""back_file":"""#).utf8)
            )
            store.state = frontOnlyState
            let singleReminder = try #require(store.qualityReminder(for: frontOnlyDetail))
            #expect(singleReminder.requiredSides == Set([.front]))
            var singleFaces = AppStore.QualityReminder.Faces()
            #expect(!singleFaces.canDismiss(singleReminder))
            singleFaces.show(singleReminder, side: .front, available: true)
            #expect(singleFaces.canDismiss(singleReminder))
            #expect(try await store.dismissQualityReminder(singleReminder, faces: singleFaces).reviewed == true)

            let noImagesState = try JSONDecoder().decode(
                AppState.self,
                from: Data(snapshot
                    .replacingOccurrences(of: #""front_file":"f.jpg""#, with: #""front_file":"""#)
                    .replacingOccurrences(of: #""back_file":"b.jpg""#, with: #""back_file":"""#).utf8)
            )
            let noImagesDetail = try JSONDecoder().decode(
                RepairDetail.self,
                from: Data(repair
                    .replacingOccurrences(of: #""front_file":"f.jpg""#, with: #""front_file":"""#)
                    .replacingOccurrences(of: #""back_file":"b.jpg""#, with: #""back_file":"""#).utf8)
            )
            store.state = noImagesState
            #expect(store.qualityReminder(for: noImagesDetail) == nil)
        }
    }

    @MainActor @Test("Inbox quick identity confirmation binds live current pair, card, inbox item, media versions and blocks linked holds and same-ID changes")
    func inboxQuickIdentityConfirmationGuardsLivePairAndSnapshotChanges() async throws {
        try await withStore { store in
            let snapshot = #"""
            {"library":"/test",
             "cards":[{"card_id":"A1","batch":"one","position":1,"edit_version":"ev-1",
                       "device_review_version":"pair-v1","scanned_at":"2026-12-29T10:00:00Z",
                       "image_revision":"img-1","front_file":"f.jpg","back_file":"b.jpg"}],
             "identity_queue":{"confirmed":0,"items":[{"card_id":"A1","version":"draft-v1",
               "can_read":false,"read":true,"status":"suggested","check_pair":false}]},
             "home":{"source":{"key":"A","label":"Mac","host":"local","name":"test"},
                     "tasks":[],"boxes":[],"batch":"one","recent":[],
                     "inbox":{"items":[{"card_id":"A1","target_id":"","version":"inbox-v1",
                       "kind":"suggested","reason":"Checklist match","later":false}],
                       "identified":0,"opportunities":[],"resume":"","resume_version":"r1"}}}
            """#
            let detailJSON = #"""
            {"card_id":"A1","version":"draft-v1","status":"suggested","read":true,"can_read":false,"check_pair":false,
             "fields":{"year":"1975","brand":"Topps","card_number":"320","player":"Pete Rose"},
             "quick":{"year":"1975","brand":"Topps","card_number":"320","player":"Pete Rose"},
             "candidates":[],"size":"standard","source":"Mac","warning":"","facts":[],
             "front_rotation":0,"back_rotation":0}
            """#
            let decidePath = "/api/identities/decide"
            let baseState = try JSONDecoder().decode(AppState.self, from: Data(snapshot.utf8))
            let detail = try JSONDecoder().decode(IdentityDetail.self, from: Data(detailJSON.utf8))
            store.state = baseState
            store.connectionStatus = .online
            let client = try #require(store.client)
            let reviewItem = try #require(store.state.home?.inbox?.items.first)
            let card = try #require(store.card(withId: "A1"))

            // 1. Live pair readiness works regardless of image vs detail load order and revokes on unavailable face.
            let media = try #require(store.quickMediaBinding(for: card))
            var faces = AppStore.QuickIdentityConfirmation.Faces()
            faces.show(media, side: .front, available: true)
            let quick = try #require(store.quickIdentityConfirmation(
                    for: reviewItem, displayedCard: card, detail: detail, loadedMedia: media
                ))
            #expect(quick.media == media)
            #expect(!faces.canConfirm(quick) && faces.approval(for: quick) == nil)
            faces.show(media, side: .back, available: true)
            #expect(faces.canConfirm(quick))
            let approval = try #require(faces.approval(for: quick))
            faces.show(media, side: .front, available: false)
            #expect(!faces.canConfirm(quick) && faces.approval(for: quick) == nil)
            faces.show(media, side: .front, available: true)

            LaneServer.handler = { _, path, _ in
                if path == decidePath { return (200, #"{"confirmed":true,"price":"10.00","price_note":"","activity_id":"id1"}"#) }
                return (500, "{}")
            }

            // 2. Same-ID snapshot changes, inbox/identity version changes, media version bump and client switch all block before POST.
            let snapshotChanges: [@MainActor () throws -> Void] = [
                { store.state.cards[0].editVersion = "ev-2" },
                { store.state.cards[0].scannedAt = "2026-12-29T12:00:00Z" },
                { store.state.cards[0].imageRevision = "img-2" },
                { store.state.cards[0].backFile = "b2.jpg" },
                { store.imageVersions["A1"] = 1 },
                {
                    let changedInbox = snapshot.replacingOccurrences(of: #""version":"inbox-v1""#, with: #""version":"inbox-v2""#)
                    store.state = try JSONDecoder().decode(AppState.self, from: Data(changedInbox.utf8))
                },
                {
                    let changedKind = snapshot.replacingOccurrences(of: #""kind":"suggested""#, with: #""kind":"pair""#)
                    store.state = try JSONDecoder().decode(AppState.self, from: Data(changedKind.utf8))
                },
                {
                    let changedQueue = snapshot.replacingOccurrences(of: #""version":"draft-v1""#, with: #""version":"draft-v2""#)
                    store.state = try JSONDecoder().decode(AppState.self, from: Data(changedQueue.utf8))
                },
                { store.state.home?.inbox = nil },
            ]
            for mutate in snapshotChanges {
                store.imageVersions = [:]
                store.state = baseState
                try mutate()
                #expect(store.quickIdentityConfirmation(
                    for: reviewItem, displayedCard: card, detail: detail, loadedMedia: media
                ) == nil)
                await #expect(throws: APIError.self) {
                    _ = try await store.confirmQuickIdentity(approval, using: client)
                }
            }
            // Client switch throws CancellationError / rejects with zero POSTs.
            store.imageVersions = [:]
            store.state = baseState
            store.authToken = "new-token"
            let newClient = try #require(store.client)
            await #expect(throws: CancellationError.self) {
                _ = try await store.confirmQuickIdentity(approval, using: client)
            }
            await #expect(throws: APIError.self) {
                _ = try await store.confirmQuickIdentity(approval, using: newClient)
            }
            store.authToken = ""
            store.imageVersions = [:]
            store.state = baseState
            let activeClient = try #require(store.client)
            let activeMedia = try #require(store.quickMediaBinding(for: card))
            #expect(store.quickIdentityConfirmation(
                for: reviewItem, displayedCard: card, detail: detail, loadedMedia: nil
            ) == nil)
            let activeQuick = try #require(store.quickIdentityConfirmation(
                    for: reviewItem, displayedCard: card, detail: detail, loadedMedia: activeMedia
                ))
            var activeFaces = AppStore.QuickIdentityConfirmation.Faces()
            activeFaces.show(activeQuick, side: .front, available: true)
            activeFaces.show(activeQuick, side: .back, available: true)
            let activeApproval = try #require(activeFaces.approval(for: activeQuick))

            // 3. Linked verify, linked positionConflict, linked sharedImage and A47 unsaved pair review all block before POST.
            let linkedVerify = try JSONDecoder().decode(Card.self, from: Data(#"""
            {"card_id":"A2","batch":"one","duplicate":"rescan","same_as":"A1",
             "front_file":"f2.jpg","back_file":"b2.jpg","grade_review":{"ai_paused":true,"action":"verify"}}
            """#.utf8))
            let linkedPosition = try JSONDecoder().decode(Card.self, from: Data(#"""
            {"card_id":"A3","batch":"one","duplicate":"rescan","same_as":"A1",
             "front_file":"f3.jpg","back_file":"b3.jpg","position_conflict":true}
            """#.utf8))
            let linkedShared = try JSONDecoder().decode(Card.self, from: Data(#"""
            {"card_id":"A4","batch":"one","duplicate":"rescan","same_as":"A1",
             "front_file":"f4.jpg","back_file":"b4.jpg","shared_image":true,"shared_faces":"A4 front · Z back"}
            """#.utf8))
            var projected = Card(cardId: "remote", batch: "one")
            projected.positionReview = PositionReview(members: ["A1", "remote"], counted: ["A1"], unassigned: ["remote"])
            for linked in [linkedVerify, linkedPosition, linkedShared, projected] {
                store.state = baseState
                store.state.cards.append(linked)
                #expect(store.identityConfirmationIssue(for: detail.item) != nil)
                #expect(store.identityConfirmationIssue(for: detail.item, checkedPair: true) != nil)
                #expect(store.quickIdentityConfirmation(
                    for: reviewItem, displayedCard: card, detail: detail, loadedMedia: activeMedia
                ) == nil)
                await #expect(throws: APIError.self) {
                    _ = try await store.confirmQuickIdentity(activeApproval, using: activeClient)
                }
            }
            // A47 unsaved pair review also blocks quick identity confirmation.
            store.state = baseState
            store.unsavedPairReviews["A1"] = AppStore.UnsavedPairReview(
                imageStamp: card.imageStamp, frontFile: card.frontFile, backFile: card.backFile,
                pending: false, editVersion: card.editVersion, deviceReviewVersion: card.deviceReviewVersion, readBy: "Mac"
            )
            #expect(store.quickIdentityConfirmation(
                    for: reviewItem, displayedCard: card, detail: detail, loadedMedia: activeMedia
                ) == nil)
            await #expect(throws: APIError.self) {
                _ = try await store.confirmQuickIdentity(activeApproval, using: activeClient)
            }
            store.unsavedPairReviews.removeAll()
            #expect(LaneServer.requests(to: decidePath).isEmpty)

            // 4. Unrelated possible duplicate does not falsely hold quick confirm, and fallback offline viewing still works.
            let cachedFallback = Data("offline-front".utf8)
            await store.cache.saveImage(cachedFallback, etag: "e1",
                                        relativePath: store.imageCacheKey("f.jpg"), width: 1080)
            store.connectionStatus = .offline("Offline")
            #expect(await store.loadImageData(relativePath: "f.jpg", width: 1080, requireCurrent: false) == cachedFallback)
            #expect(await store.loadImageData(relativePath: "f.jpg", width: 1080, requireCurrent: true) == nil)
            store.connectionStatus = .online

            let possibleDup = try JSONDecoder().decode(Card.self, from: Data(#"""
            {"card_id":"D1","batch":"one","duplicate":"","same_as":"A1",
             "front_file":"df.jpg","back_file":"db.jpg","grade_review":{"ai_paused":true,"action":"verify"}}
            """#.utf8))
            store.state = baseState
            store.state.cards.append(possibleDup)
            #expect(store.quickIdentityConfirmation(
                    for: reviewItem, displayedCard: card, detail: detail, loadedMedia: activeMedia
                ) == activeQuick)

            // A 200 response alone does not prove this identity was committed.
            for response in [
                #"{"confirmed":true,"price":"10.00","price_note":"","activity_id":"id1"}"#,
                #"{"card_id":"A1","confirmed":false,"price":"10.00","price_note":"","activity_id":"id1"}"#,
                #"{"card_id":"A1","confirmed":true,"price":"10.00","price_note":"","activity_id":" "}"#,
                #"{"card_id":"A1","confirmed":true,"price":"10.00","price_note":""}"#,
                #"{"card_id":"B2","confirmed":true,"price":"10.00","price_note":"","activity_id":"id1"}"#,
            ] {
                LaneServer.forget()
                LaneServer.handler = { _, path, _ in path == decidePath ? (200, response) : (404, "{}") }
                await #expect(throws: APIError.self) {
                    _ = try await store.confirmQuickIdentity(activeApproval, using: activeClient)
                }
                #expect(LaneServer.requests(to: decidePath).count == 1)
            }
            LaneServer.forget()
            var pending = LaneServer.delayNext(decidePath).makeAsyncIterator()
            let sent = Task { try await store.confirmQuickIdentity(activeApproval, using: activeClient) }
            let received = try #require(await pending.next())
            let priorVersion = store.imageVersions["A1"]
            store.imageVersions["A1", default: 0] += 1
            received(200, #"{"card_id":"A1","confirmed":true,"price":"10.00","price_note":"","activity_id":"id1"}"#)
            await #expect(throws: APIError.self) { _ = try await sent.value }
            #expect(LaneServer.requests(to: decidePath).count == 1)
            store.imageVersions["A1"] = priorVersion
            LaneServer.forget()
            LaneServer.handler = { _, path, _ in
                if path == decidePath {
                    return (200, #"{"card_id":"A1","confirmed":true,"price":"10.00","price_note":"","activity_id":"id1"}"#)
                }
                return (404, "{}")
            }
            // 5. A valid quick confirmation dispatches once and succeeds.
            let reply = try await store.confirmQuickIdentity(activeApproval, using: activeClient)
            #expect(reply.confirmed && reply.price == "10.00")
            #expect(LaneServer.requests(to: decidePath).count == 1)
        }
    }
}

/// A count that the mock server's answers go by.
private final class Counter: @unchecked Sendable {
    private let lock = NSLock()
    private var count = 0

    var value: Int {
        lock.lock()
        defer { lock.unlock() }
        return count
    }

    func add() {
        lock.lock()
        count += 1
        lock.unlock()
    }
}
