import Foundation
import Testing
@testable import CardGradingKit

extension CaptureDestination {
    static func sample(_ server: String = "http://mock.local:8765") -> CaptureDestination {
        var state = AppState.empty
        state.library = "/cards"
        return CaptureDestination(server: server, state: state)!
    }
}

/// A Mac that takes uploads in as the server does: one job at a time, and every upload once, by
/// its name. What goes wrong on the way is set by the test.
private actor FakeMac: UploadTransport {
    /// The uploads whose cards are in the library, in the order in which they went in.
    private(set) var added: [String] = []
    private(set) var sent: [String] = []
    /// How many captures were still in the queue each time the Mac was asked for a running job.
    private(set) var waitingWhileRunning: [Int] = []
    private(set) var sentWhileRunning = 0

    private var job: JobStatus?
    private var pollsLeft = 0
    private var endsFailed: String?
    private var number = 0
    private let queue: UploadQueue

    var unreachable = false
    /// The next job fails with this message, and adds nothing.
    var failNext: String?
    /// The next job fails with this message after its cards went into the library.
    var failAfterAdding: String?
    /// The next upload is taken in, and its answer is lost on the way back.
    var loseNextAnswer = false
    /// The next upload is refused, as a request that the server cannot read is.
    var refuseNext: String?

    init(queue: UploadQueue) { self.queue = queue }

    /// What the Mac has seen so far.
    struct Seen: Equatable {
        var added: [String]
        var sent: [String]
        var waitingWhileRunning: [Int]
        var sentWhileRunning: Int
    }

    var seen: Seen {
        Seen(added: added, sent: sent, waitingWhileRunning: waitingWhileRunning, sentWhileRunning: sentWhileRunning)
    }

    func set(unreachable: Bool) { self.unreachable = unreachable }
    func set(failNext: String?) { self.failNext = failNext }
    func set(failAfterAdding: String?) { self.failAfterAdding = failAfterAdding }
    func set(loseNextAnswer: Bool) { self.loseNextAnswer = loseNextAnswer }
    func set(refuseNext: String?) { self.refuseNext = refuseNext }

    /// Another job is running on the Mac (a scan of the feeder, say).
    func startOtherJob(_ name: String, polls: Int) {
        number += 1
        job = JobStatus(number: number, name: name, state: "running", message: "", log: [], cancellable: true)
        pollsLeft = polls
        endsFailed = nil
    }

    func upload(_ capture: QueuedCapture, items: [CardUploadItem]) async throws -> UploadAnswer {
        if unreachable { throw APIError.networkError("The Mac could not be reached.") }
        sent.append(capture.id)
        if let refuseNext {
            self.refuseNext = nil
            throw APIError.httpError(400, refuseNext)
        }
        if let job, job.isRunning {
            if job.uploadId == capture.id { return .started(job) }
            sentWhileRunning += 1
            throw APIError.httpError(409, "'\(job.name)' is still running")
        }
        if added.contains(capture.id) {
            return .alreadyAdded("already added: \(capture.cards.count) cards went into \(capture.batch)")
        }
        #expect(items.count == capture.cards.count)
        number += 1
        endsFailed = failNext ?? failAfterAdding
        if failNext == nil { added.append(capture.id) }
        failNext = nil
        failAfterAdding = nil
        let started = JobStatus(
            number: number, name: "Upload into \(capture.batch)", state: "running", message: "", log: [],
            cancellable: true, uploadId: capture.id
        )
        job = started
        pollsLeft = 2
        if loseNextAnswer {
            loseNextAnswer = false
            throw APIError.networkError("The network connection was lost.")
        }
        return .started(started)
    }

    func currentJob() async throws -> JobStatus? {
        if unreachable { throw APIError.networkError("The Mac could not be reached.") }
        guard var running = job, running.isRunning else { return job }
        waitingWhileRunning.append(await queue.captures().count)
        pollsLeft -= 1
        if pollsLeft <= 0 {
            running.state = endsFailed == nil ? "done" : "failed"
            running.message = endsFailed ?? "cards added"
            endsFailed = nil
            job = running
        }
        return running
    }
}

private func photo(_ bytes: Int = 64, _ fill: UInt8 = 7) -> Data {
    Data([0xFF, 0xD8]) + Data(repeating: fill, count: bytes) + Data([0xFF, 0xD9])
}

private func emptyFolder() -> URL {
    FileManager.default.temporaryDirectory.appendingPathComponent("queue-\(UUID().uuidString)", isDirectory: true)
}

private func run(_ queue: UploadQueue, _ mac: FakeMac, retryFailed: Bool = false) async -> UploadQueueStop {
    await UploadQueueRunner.run(queue: queue, transport: mac, retryFailed: retryFailed, destination: .sample(), pollEvery: .milliseconds(2))
}

@Suite("UploadQueue")
struct UploadQueueTests {
    @Test("A capture is kept with its photos and what was chosen for it, and survives a restart of the app")
    func survivesARestart() async throws {
        let folder = emptyFolder()
        defer { try? FileManager.default.removeItem(at: folder) }
        let taken = Date(timeIntervalSince1970: 1_795_000_000)

        let first = try await UploadQueue(directory: folder).add(
            batch: "box04",
            cards: [CapturedCard(front: photo(64, 1), back: photo(80, 2)), CapturedCard(front: photo(64, 3))],
            singleSided: false, secondLook: true, preserveSides: true, takenAt: taken
        )
        try await UploadQueue(directory: folder).add(
            batch: "card-show", cards: [CapturedCard(front: photo(32, 4), back: photo(32, 5))],
            singleSided: true, secondLook: false, takenAt: taken.addingTimeInterval(60)
        )
        #expect(first.count == 1)

        // another start of the app: a queue that knows nothing but the folder
        let queue = UploadQueue(directory: folder)
        let kept = await queue.captures()
        #expect(kept.map(\.batch) == ["box04", "card-show"])   // the oldest first
        #expect(kept[0] == first[0] && kept[0].takenAt == taken && kept[0].secondLook && !kept[0].singleSided)
        #expect(kept[0].preserveSides == true && kept[1].preserveSides == nil)
        #expect(kept[0].cards == [
            QueuedCard(front: "card-001-front.jpg", back: "card-001-back.jpg"), QueuedCard(front: "card-002-front.jpg"),
        ])
        #expect(kept[0].bytes == 68 + 84 + 68 && kept[0].failure.isEmpty && kept[0].triedAt == nil)
        let back = await queue.photo(of: kept[0].id, file: "card-001-back.jpg")
        #expect(back == photo(80, 2))
        // fronts only: the back that was photographed is not kept, and not sent
        #expect(kept[1].singleSided && kept[1].cards == [QueuedCard(front: "card-001-front.jpg")])
        let items = try #require(await queue.uploadItems(for: kept[0]))
        #expect(items.count == 2 && items[0].front == photo(64, 1).base64EncodedString())
        #expect(items[0].back == photo(80, 2).base64EncodedString() && items[1].back == nil)
        #expect(kept[0].id != kept[1].id && UUID(uuidString: kept[0].id) != nil)

        // why a try failed is kept too; deleting one leaves the other
        await queue.setFailure(kept[0].id, "No cards were scanned", at: taken.addingTimeInterval(120))
        let failed = await UploadQueue(directory: folder).captures()
        #expect(failed[0].failure == "No cards were scanned" && failed[0].triedAt == taken.addingTimeInterval(120))
        await queue.remove(kept[0].id)
        let left = await UploadQueue(directory: folder).captures()
        let gone = await queue.photo(of: kept[0].id, file: "card-001-front.jpg")
        #expect(left.map(\.batch) == ["card-show"] && gone == nil)

        // nothing to keep is said, and a capture that was not saved to its end is none
        await #expect(throws: UploadQueueError.self) {
            try await queue.add(batch: "box04", cards: [], singleSided: false, secondLook: false)
        }
        try FileManager.default.createDirectory(
            at: folder.appendingPathComponent("\(UUID().uuidString).partial"), withIntermediateDirectories: true
        )
        let after = await queue.captures()
        #expect(after.count == 1)
        #expect(try FileManager.default.contentsOfDirectory(atPath: folder.path).count == 1)
    }

    @Test("A capture that is larger than one upload is kept in parts that the server takes")
    func partsThatTheServerTakes() async throws {
        let small = (1 ... 95).map { _ in CapturedCard(front: photo(8)) }
        #expect(UploadQueue.parts(of: small, singleSided: true).map(\.count) == [40, 40, 15])

        // 13 MB a side is sent as 17 MB of text: one card with its back is 35 MB, and no second fits in 50 MB
        let large = Data(repeating: 1, count: 13_000_000)
        let heavy = [CapturedCard(front: large, back: large), CapturedCard(front: large, back: large),
                     CapturedCard(front: large)]
        #expect(UploadQueue.parts(of: heavy, singleSided: false).map(\.count) == [1, 1, 1])
        #expect(UploadQueue.parts(of: heavy, singleSided: true).map(\.count) == [2, 1])   // without the backs
        #expect(UploadQueue.requestBytes(of: Data(count: 3)) == 4 + 16 && UploadQueue.requestBytes(of: nil) == 0)
        #expect(UploadQueue.mostRequestBytes < 50_000_000 && UploadQueue.mostCards == 40)

        let folder = emptyFolder()
        defer { try? FileManager.default.removeItem(at: folder) }
        let queue = UploadQueue(directory: folder)
        let kept = try await queue.add(batch: "box07", cards: small, singleSided: true, secondLook: false)
        #expect(kept.map(\.cards.count) == [40, 40, 15] && Set(kept.map(\.id)).count == 3)
        let inOrder = await queue.captures()
        #expect(inOrder.map(\.id) == kept.map(\.id))   // in the order in which they were taken
    }

    @Test("A capture leaves the queue only when its job has finished, one upload at a time and the oldest first")
    func removedOnlyAfterAFinishedJob() async throws {
        let folder = emptyFolder()
        defer { try? FileManager.default.removeItem(at: folder) }
        let queue = UploadQueue(directory: folder)
        let now = Date()
        let older = try await queue.add(batch: "box04", cards: [CapturedCard(front: photo())], singleSided: true,
                                        secondLook: false, destination: .sample(), takenAt: now.addingTimeInterval(-300))[0]
        let newer = try await queue.add(batch: "box05", cards: [CapturedCard(front: photo())], singleSided: true,
                                        secondLook: false, destination: .sample(), takenAt: now)[0]
        let mac = FakeMac(queue: queue)

        let stop = await run(queue, mac)
        let left = await queue.captures()
        let seen = await mac.seen
        #expect(stop == .finished && left.isEmpty)
        #expect(seen.added == [older.id, newer.id] && seen.sent == [older.id, newer.id])
        // while the first job ran both were still kept, while the second ran the second was; and
        // nothing was sent while a job was running
        #expect(seen.waitingWhileRunning == [2, 2, 1, 1] && seen.sentWhileRunning == 0)
    }

    @Test("A capture whose job failed stays, with the reason, and is tried again only when asked")
    func keptWhenTheJobFails() async throws {
        let folder = emptyFolder()
        defer { try? FileManager.default.removeItem(at: folder) }
        let queue = UploadQueue(directory: folder)
        let now = Date()
        let first = try await queue.add(batch: "box04", cards: [CapturedCard(front: photo())], singleSided: true,
                                        secondLook: false, destination: .sample(), takenAt: now.addingTimeInterval(-60))[0]
        let second = try await queue.add(batch: "box04", cards: [CapturedCard(front: photo())], singleSided: true,
                                         secondLook: false, destination: .sample(), takenAt: now)[0]
        let mac = FakeMac(queue: queue)
        await mac.set(failNext: "No cards were scanned")

        // the first fails on the Mac; the second goes in all the same
        var stop = await run(queue, mac)
        var kept = await queue.captures()
        var seen = await mac.seen
        #expect(stop == .finished && seen.added == [second.id])
        #expect(kept.map(\.id) == [first.id] && kept[0].failure == "No cards were scanned" && kept[0].triedAt != nil)

        // by itself it is not sent again ...
        stop = await run(queue, mac)
        seen = await mac.seen
        #expect(stop == .finished && seen.sent == [first.id, second.id])
        // ... "Upload Now" sends it again, and this time it goes in
        stop = await run(queue, mac, retryFailed: true)
        kept = await queue.captures()
        seen = await mac.seen
        #expect(stop == .finished && kept.isEmpty && seen.added == [second.id, first.id])

        // a request that the server refuses (a box name that is none) is a failure with its reason too
        let third = try await queue.add(batch: "box 04?", cards: [CapturedCard(front: photo())], singleSided: true,
                                        secondLook: false, destination: .sample())[0]
        await mac.set(refuseNext: "The name of a box is letters, digits, '-' and '_'")
        stop = await run(queue, mac)
        kept = await queue.captures()
        #expect(stop == .finished && kept.map(\.id) == [third.id])
        #expect(kept[0].failure == "The name of a box is letters, digits, '-' and '_'")

        // a capture whose photos are gone cannot be sent, and says so
        try FileManager.default.removeItem(at: folder.appendingPathComponent(third.id).appendingPathComponent("card-001-front.jpg"))
        stop = await run(queue, mac, retryFailed: true)
        kept = await queue.captures()
        #expect(stop == .finished && kept.first?.failure == "Its photos are no longer on this device.")
    }

    @Test("A capture that was refused is not sent again when the device has no room to note that")
    func refusedOnAFullDevice() async throws {
        let folder = emptyFolder()
        let queue = UploadQueue(directory: folder)
        let mac = FakeMac(queue: queue)
        let kept = try await queue.add(batch: "box01", cards: [CapturedCard(front: photo())], singleSided: true,
                                       secondLook: false, destination: .sample())
        let id = try #require(kept.first?.id)
        let capture = folder.appendingPathComponent(id).path
        try FileManager.default.setAttributes([.posixPermissions: 0o500], ofItemAtPath: capture)
        defer {
            try? FileManager.default.setAttributes([.posixPermissions: 0o700], ofItemAtPath: capture)
            try? FileManager.default.removeItem(at: folder)
        }
        for _ in 0 ..< 3 {
            await mac.set(refuseNext: "The photo is damaged.")
            #expect(await run(queue, mac) == .finished)
        }
        #expect(await mac.seen.sent == [id])
        let waiting = try #require(await queue.captures().first)
        #expect(waiting.failure.contains("The photo is damaged.") && waiting.triedAt != nil)
        // (nothing was written: another start of the app tries once more)
        #expect(await UploadQueue(directory: folder).captures().first?.failure == "")
        // "Upload now" tries it again, and it leaves the queue
        try FileManager.default.setAttributes([.posixPermissions: 0o700], ofItemAtPath: capture)
        await mac.set(refuseNext: nil)
        #expect(await run(queue, mac, retryFailed: true) == .finished)
        #expect(await queue.captures().isEmpty)
    }

    @Test("A full capture has the time that it needs over a slow line")
    func slowLine() {
        let seconds = Double(UploadQueue.mostRequestBytes) * 8 / 500_000   // at half a megabit
        #expect(APIClient.sessionConfiguration.timeoutIntervalForResource > seconds)
        #expect(APIClient.sessionConfiguration.timeoutIntervalForRequest == 20)
    }

    @Test("An offline protected capture retains its handling and upload ID across assignment, restart and a lost reply")
    func protectedRetry() async throws {
        let folder = emptyFolder()
        defer { try? FileManager.default.removeItem(at: folder) }
        let original = UploadQueue(directory: folder)
        let waiting = try await original.add(batch: "box04", cards: [CapturedCard(front: photo(), back: photo(75))],
                                             singleSided: false, secondLook: false, protectedCards: true)[0]
        try await original.assign(waiting, to: .sample())
        let queue = UploadQueue(directory: folder)
        let first = try #require(await queue.captures().first)
        #expect(first.id == waiting.id && first.protectedCards == true && first.cards == waiting.cards)
        let mac = FakeMac(queue: queue)
        await mac.set(loseNextAnswer: true)
        _ = await run(queue, mac)
        let retry = try #require(await queue.captures().first)
        #expect(retry.id == first.id && retry.protectedCards == true && retry.cards == first.cards)
        #expect(await run(queue, mac) == .finished)
        let seen = await mac.seen
        #expect(seen.added == [first.id] && seen.sent == [first.id, first.id])
        #expect(await queue.captures().isEmpty)
    }

    @Test("An upload whose answer was lost is sent again under its name, and is not added twice")
    func aRepeatedIdIsNotAddedTwice() async throws {
        let folder = emptyFolder()
        defer { try? FileManager.default.removeItem(at: folder) }
        let queue = UploadQueue(directory: folder)
        let capture = try await queue.add(batch: "box04", cards: [CapturedCard(front: photo())], singleSided: true,
                                          secondLook: false, destination: .sample())[0]
        let mac = FakeMac(queue: queue)

        // the Mac takes the cards in, and the answer does not arrive: the capture stays as it is
        await mac.set(loseNextAnswer: true)
        var stop = await run(queue, mac)
        var kept = await queue.captures()
        var seen = await mac.seen
        #expect(stop == .unreachable("The network connection was lost."))
        #expect(kept.map(\.id) == [capture.id] && kept[0].failure.isEmpty && seen.added == [capture.id])

        // sent again while that job still runs: the answer is the job, which is waited for
        stop = await run(queue, mac)
        kept = await queue.captures()
        seen = await mac.seen
        #expect(stop == .finished && kept.isEmpty)
        #expect(seen.added == [capture.id] && seen.sent == [capture.id, capture.id])

        // sent again after the job is over: the Mac says that it has it, and no job is started
        let again = try await queue.add(batch: "box04", cards: [CapturedCard(front: photo())], singleSided: true,
                                        secondLook: false, destination: .sample())[0]
        await mac.set(loseNextAnswer: true)
        stop = await run(queue, mac)
        #expect(stop == .unreachable("The network connection was lost."))
        _ = try await mac.currentJob()
        _ = try await mac.currentJob()   // the job ends meanwhile
        let jobBefore = try await mac.currentJob()?.number
        stop = await run(queue, mac)
        kept = await queue.captures()
        seen = await mac.seen
        let jobAfter = try await mac.currentJob()?.number
        #expect(stop == .finished && kept.isEmpty && seen.added == [capture.id, again.id])
        #expect(jobAfter == jobBefore)

        // a job that failed after its cards were in: the capture stays with the reason, and the
        // next try finds that the Mac has it already
        let late = try await queue.add(batch: "box04", cards: [CapturedCard(front: photo())], singleSided: true,
                                       secondLook: false, destination: .sample())[0]
        await mac.set(failAfterAdding: "The card reader does not answer")
        stop = await run(queue, mac)
        kept = await queue.captures()
        #expect(stop == .finished && kept.first?.failure == "The card reader does not answer")
        stop = await run(queue, mac, retryFailed: true)
        kept = await queue.captures()
        seen = await mac.seen
        #expect(stop == .finished && kept.isEmpty && seen.added == [capture.id, again.id, late.id])
    }

    @Test("While the Mac is out of reach or busy with another job the captures wait, and nothing is marked as failed")
    func waitsForTheMac() async throws {
        let folder = emptyFolder()
        defer { try? FileManager.default.removeItem(at: folder) }
        let queue = UploadQueue(directory: folder)
        let capture = try await queue.add(batch: "box04", cards: [CapturedCard(front: photo())], singleSided: true,
                                          secondLook: false, destination: .sample())[0]
        let mac = FakeMac(queue: queue)

        await mac.set(unreachable: true)
        var stop = await run(queue, mac)
        var kept = await queue.captures()
        var seen = await mac.seen
        #expect(stop == .unreachable("The Mac could not be reached.") && kept == [capture] && seen.sent.isEmpty)

        // in reach again, and scanning: the capture waits its turn and is not sent into the running job
        await mac.set(unreachable: false)
        await mac.startOtherJob("Scan into box01", polls: 3)
        stop = await run(queue, mac)
        #expect(stop == .busy("Scan into box01"))
        stop = await run(queue, mac)
        kept = await queue.captures()
        seen = await mac.seen
        #expect(stop == .busy("Scan into box01") && kept == [capture] && seen.sent.isEmpty && seen.sentWhileRunning == 0)

        // the scan is over: the next try sends it
        stop = await run(queue, mac)
        kept = await queue.captures()
        seen = await mac.seen
        #expect(stop == .finished && kept.isEmpty && seen.added == [capture.id])
    }
}

/// What the server answers to an upload, as the client reads it.
@Suite("Upload answers", .serialized)
struct UploadAnswerTests {
    private final class Answers: URLProtocol, @unchecked Sendable {
        nonisolated(unsafe) static var answer: (status: Int, body: String) = (200, "{}")
        nonisolated(unsafe) static var lastBody: [String: Any] = [:]
        nonisolated(unsafe) static var lastPath = ""

        override class func canInit(with request: URLRequest) -> Bool { true }
        override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
        override func stopLoading() {}

        override func startLoading() {
            if request.url?.path == "/api/ping" {
                let response = HTTPURLResponse(url: request.url!, statusCode: 200, httpVersion: nil, headerFields: nil)!
                client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
                client?.urlProtocol(self, didLoad: Data(#"{"ok":true,"library":"/cards"}"#.utf8))
                client?.urlProtocolDidFinishLoading(self)
                return
            }
            Self.lastPath = request.url?.path ?? ""
            if let stream = request.httpBodyStream {
                stream.open()
                var data = Data()
                var buffer = [UInt8](repeating: 0, count: 4096)
                while stream.hasBytesAvailable {
                    let read = stream.read(&buffer, maxLength: buffer.count)
                    if read <= 0 { break }
                    data.append(buffer, count: read)
                }
                stream.close()
                Self.lastBody = (try? JSONSerialization.jsonObject(with: data) as? [String: Any]) ?? [:]
            }
            let response = HTTPURLResponse(
                url: request.url!, statusCode: Self.answer.status, httpVersion: nil,
                headerFields: ["Content-Type": "application/json"]
            )!
            client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
            client?.urlProtocol(self, didLoad: Data(Self.answer.body.utf8))
            client?.urlProtocolDidFinishLoading(self)
        }
    }

    private func client() -> APIClient {
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [Answers.self]
        return APIClient(baseURL: URL(string: "http://mock.local:8765")!, session: URLSession(configuration: config))
    }

    @Test("The upload names itself, and the answer is a job, \"already added\" or a refusal")
    func answers() async throws {
        let capture = QueuedCapture(
            id: "3F2504E0-4F89-11D3-9A0C-0305E82C3301", batch: "box04", singleSided: true, secondLook: true,
            destination: .sample(), takenAt: Date(), cards: [QueuedCard(front: "card-001-front.jpg")], bytes: 4
        )
        let items = [CardUploadItem(frontJPEG: Data([0xFF, 0xD8, 0xFF, 0xD9]))]

        Answers.answer = (200, """
        {"number": 7, "name": "Upload into box04", "state": "running", "message": "", "problem": "", "log": [],
         "cancellable": true, "upload_id": "3F2504E0-4F89-11D3-9A0C-0305E82C3301"}
        """)
        guard case .started(let job) = try await client().upload(capture, items: items) else {
            Issue.record("a job was expected")
            return
        }
        #expect(job.number == 7 && job.isRunning && job.uploadId == capture.id)
        // what is sent: the upload's name, its box and how it was taken; nothing of what the phone made of the card
        #expect(Answers.lastBody["upload_id"] as? String == capture.id && Answers.lastBody["batch"] as? String == "box04")
        #expect(Answers.lastBody["single_sided"] as? Bool == true && Answers.lastBody["second_look"] as? Bool == true)
        #expect(Answers.lastBody["check_before_add"] as? Bool == true)
        #expect(Set(Answers.lastBody.keys) == ["batch", "cards", "single_sided", "second_look", "upload_id", "check_before_add"])
        var chosen = capture
        chosen.preserveSides = true
        _ = try await client().upload(chosen, items: items)
        #expect(Answers.lastBody["preserve_sides"] as? Bool == true)
        let sent = try #require(Answers.lastBody["cards"] as? [[String: Any]])
        #expect(sent.count == 1 && Set(sent[0].keys) == ["front"] && Answers.lastPath == "/api/upload")
        var folder = capture
        folder.scanPairing = .fronts
        _ = try await client().upload(folder, items: items)
        #expect(Answers.lastPath == "/api/upload/scans" && Answers.lastBody["scan_pairing"] as? String == "fronts")

        Answers.answer = (200, """
        {"already_added": true, "upload_id": "3F2504E0-4F89-11D3-9A0C-0305E82C3301", "batch": "box04", "cards": 1,
         "added_at": "2026-11-21T10:15:00", "message": "already added: 1 card went into box04 at 2026-11-21T10:15:00"}
        """)
        #expect(try await client().upload(capture, items: items)
                == .alreadyAdded("already added: 1 card went into box04 at 2026-11-21T10:15:00"))

        // A legacy receipt can omit the box and count. Explicit contradictions must
        // keep the original queued even when the server echoes the right upload ID.
        Answers.answer = (200, #"{"already_added":true,"upload_id":"\#(capture.id)"}"#)
        #expect(try await client().upload(capture, items: items) == .alreadyAdded("already added"))
        for invalidReceipt in [
            #"{"already_added":true}"#,
            #"{"already_added":true,"upload_id":"different-capture"}"#,
            #"{"already_added":true,"upload_id":"\#(capture.id)","ok":false}"#,
            #"{"already_added":true,"upload_id":"\#(capture.id)","error":"failed"}"#,
            #"{"already_added":true,"upload_id":"\#(capture.id)","batch":"box03"}"#,
            #"{"already_added":true,"upload_id":"\#(capture.id)","cards":2}"#
        ] {
            Answers.answer = (200, invalidReceipt)
            await #expect(throws: APIError.self) { try await client().upload(capture, items: items) }
        }

        // a server from before uploads had names answers with a job that names none
        Answers.answer = (200, "{\"number\": 8, \"name\": \"Upload into box04\", \"state\": \"running\", \"log\": []}")
        guard case .started(let unnamed) = try await client().upload(capture, items: items) else {
            Issue.record("a job was expected")
            return
        }
        #expect(unnamed.number == 8 && unnamed.uploadId.isEmpty)

        Answers.answer = (409, "{\"error\": \"'Scan into box01' is still running\"}")
        await #expect(throws: APIError.self) { try await client().upload(capture, items: items) }
        do {
            _ = try await client().upload(capture, items: items)
        } catch APIError.httpError(let status, let message) {
            #expect(status == 409 && message == "'Scan into box01' is still running")
        }

        // an answer that is neither is not taken for a job
        Answers.answer = (200, "{}")
        await #expect(throws: APIError.self) { try await client().upload(capture, items: items) }

        // the set lists come as the server sends them; a server without them answers 404
        Answers.answer = (200, "{\"version\": \"abc\", \"sets\": []}")
        #expect(try await client().fetchGuideData() == Data("{\"version\": \"abc\", \"sets\": []}".utf8))
        Answers.answer = (404, "{\"error\": \"Not found\"}")
        do {
            _ = try await client().fetchGuideData()
            Issue.record("a server without set lists answers 404")
        } catch APIError.httpError(let status, _) {
            #expect(status == 404)
        }
    }
}
