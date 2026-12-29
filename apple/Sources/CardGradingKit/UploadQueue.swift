import Foundation
import ImageIO
import UniformTypeIdentifiers

// Captures that wait on the phone until the server can take them. A capture is kept here before
// anything is sent, and leaves only when the server's job that took it in has finished without
// failing. Every capture has a name of its own (its id), which the server remembers: one that is
// sent again, because the answer to it was lost, is not added a second time.

/// One photographed card of a waiting capture: the files of its sides, in the capture's folder.
public struct QueuedCard: Codable, Sendable, Equatable {
    public var front: String
    public var back: String?
    public var replacement: Bool?

    public init(front: String, back: String? = nil) {
        self.front = front
        self.back = back
    }
}

/// A verified server and the library it was serving. Keep credentials out of the queue.
public struct CaptureDestination: Codable, Sendable, Equatable {
    let origin: String
    let library: String
    let key: String?

    static func endpoint(_ server: String) -> String? {
        guard let url = APIClient.normalizeURLString(server),
              var parts = URLComponents(url: url, resolvingAgainstBaseURL: false),
              let host = parts.host, !host.isEmpty else { return nil }
        parts.user = nil
        parts.password = nil
        parts.query = nil
        parts.fragment = nil
        parts.host = host.lowercased()
        parts.scheme = parts.scheme?.lowercased()
        if (parts.scheme == "http" && parts.port == 80) || (parts.scheme == "https" && parts.port == 443) {
            parts.port = nil
        }
        while parts.path.hasSuffix("/") { parts.path.removeLast() }
        return parts.string
    }

    init?(server: String, state: AppState) {
        guard let endpoint = Self.endpoint(server), !state.library.isEmpty else { return nil }
        origin = endpoint
        library = state.library
        key = state.home?.source.key
    }

    public var label: String {
        let name = URL(fileURLWithPath: library).lastPathComponent
        return "\(name) · \(origin)"
    }
}

/// A capture that waits to be uploaded: no more cards than the server takes in one upload.
public struct QueuedCapture: Codable, Sendable, Equatable, Identifiable {
    /// The name that the server knows this upload by (`upload_id`).
    public var id: String
    public var batch: String
    public var singleSided: Bool
    public var secondLook: Bool
    public var rescanTarget: RescanTarget?
    /// Older and first-launch captures need an explicit destination before automatic upload.
    public var destination: CaptureDestination?
    /// Set only for sides explicitly chosen by the collector. Older captures omit this flag.
    public var preserveSides: Bool?
    /// Optional for captures saved before protected imports were supported.
    public var protectedCards: Bool?
    public var scanPairing: ScanPairing?
    public var takenAt: Date
    public var cards: [QueuedCard]
    /// How large its photos are together, in bytes.
    public var bytes: Int
    /// Why the last try to upload it failed; "" when none did.
    public var failure: String
    public var triedAt: Date?

    public init(
        id: String,
        batch: String,
        singleSided: Bool,
        secondLook: Bool,
        rescanTarget: RescanTarget? = nil,
        destination: CaptureDestination? = nil,
        preserveSides: Bool? = nil,
        takenAt: Date,
        cards: [QueuedCard],
        bytes: Int,
        failure: String = "",
        triedAt: Date? = nil
    ) {
        self.id = id
        self.batch = batch
        self.singleSided = singleSided
        self.secondLook = secondLook
        self.rescanTarget = rescanTarget
        self.destination = destination
        self.preserveSides = preserveSides
        self.takenAt = takenAt
        self.cards = cards
        self.bytes = bytes
        self.failure = failure
        self.triedAt = triedAt
    }
}

/// Camera JPEGs or the original JPEG, PNG or TIFF pages of a scan folder.
public struct CapturedCard: Sendable {
    public var front: Data { didSet { if scanPairing != nil { replacement = true } } }
    public var back: Data? { didSet { if scanPairing != nil { replacement = true } } }
    public internal(set) var scanPairing: ScanPairing?
    /// Replacing either side in photo review invalidates physical size evidence for the pair.
    var replacement: Bool?

    public init(front: Data, back: Data? = nil, scanPairing: ScanPairing? = nil) {
        self.front = front
        self.back = back
        self.scanPairing = scanPairing
    }
}

public enum UploadQueueError: LocalizedError, Sendable {
    case nothingToKeep
    case invalidTarget
    case missingBack
    case scanTooLarge
    case couldNotKeep(String)

    public var errorDescription: String? {
        switch self {
        case .nothingToKeep: "There is no photo to keep."
        case .invalidTarget: "Keep just the selected card in its original box, with Second look on."
        case .missingBack: "Include both sides of the card for this session."
        case .scanTooLarge: "A card exceeds the upload size limit. Keep both sides together and import the original files on the library computer."
        case .couldNotKeep(let reason): "The capture could not be saved on this device: \(reason)"
        }
    }
}

/// The waiting captures, kept in a folder that survives quitting the app and that the system
/// does not empty by itself (Application Support, not the caches).
public actor UploadQueue {
    /// What the server takes in one upload: 40 cards, and a request of 50 MB (the photos are sent
    /// as text, which makes them a third larger; some room is left for the rest of the request).
    public static let mostCards = 40
    public static let mostRequestBytes = 46_000_000

    private let folder: URL
    /// The failures that could not be written down, for want of room on the device: they count until the app ends.
    private var unwrittenFailures: [String: (reason: String, triedAt: Date?)] = [:]
    private static let describedIn = "capture.json"
    private static let unfinished = ".partial"

    public init(directory: URL? = nil) {
        if let directory {
            folder = directory
        } else {
            let appSupport = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask).first
                ?? FileManager.default.temporaryDirectory
            folder = appSupport.appendingPathComponent("CardGrading/UploadQueue", isDirectory: true)
        }
    }

    /// How much room a photo takes in an upload: as text, with its place in the request.
    static func requestBytes(of photo: Data?) -> Int {
        requestBytes(count: photo?.count)
    }

    private static func requestBytes(count: Int?) -> Int {
        guard let count else { return 0 }
        guard (0...mostRequestBytes).contains(count) else { return mostRequestBytes + 1 }
        return (count + 2) / 3 * 4 + 16
    }

    static func checkScanSize(front: Int, back: Int?) throws {
        guard requestBytes(count: front) + requestBytes(count: back) + 32 <= mostRequestBytes else {
            throw UploadQueueError.scanTooLarge
        }
    }

    /// The cards of one capture in as many parts as the server needs them in: each no larger than one upload.
    static func parts(of cards: [CapturedCard], singleSided: Bool) -> [[CapturedCard]] {
        var ready: [CapturedCard] = []
        for card in cards {
            let back = singleSided ? nil : card.back
            if requestBytes(of: card.front) + requestBytes(of: back) + 32 <= mostRequestBytes {
                ready.append(card)
                continue
            }
            // Never substitute a reduced JPEG for scanner evidence, including a restored queue.
            guard card.scanPairing == nil else { return [] }
            // Build a smaller camera copy only. A failure leaves the originals on disk.
            guard let front = reducedJPEG(card.front) else { return [] }
            let reducedBack = back.flatMap(reducedJPEG)
            guard back == nil || reducedBack != nil,
                  requestBytes(of: front) + requestBytes(of: reducedBack) + 32 <= mostRequestBytes else { return [] }
            var resized = card
            resized.front = front
            resized.back = reducedBack
            ready.append(resized)
        }
        return storageParts(of: ready, singleSided: singleSided)
    }

    private static func reducedJPEG(_ data: Data) -> Data? {
        guard let source = CGImageSourceCreateWithData(data as CFData, nil) else { return nil }
        for edge in [4096, 3072, 2048] {
            let options: [CFString: Any] = [
                kCGImageSourceCreateThumbnailFromImageAlways: true,
                kCGImageSourceCreateThumbnailWithTransform: true,
                kCGImageSourceThumbnailMaxPixelSize: edge
            ]
            guard let image = CGImageSourceCreateThumbnailAtIndex(source, 0, options as CFDictionary) else { return nil }
            let output = NSMutableData()
            guard let destination = CGImageDestinationCreateWithData(output, UTType.jpeg.identifier as CFString, 1, nil)
            else { return nil }
            CGImageDestinationAddImage(destination, image, [kCGImageDestinationLossyCompressionQuality: 0.92] as CFDictionary)
            if CGImageDestinationFinalize(destination), requestBytes(of: output as Data) < mostRequestBytes / 2 - 64 {
                return output as Data
            }
        }
        return nil
    }

    // Split only between cards. Oversized camera originals can use their own capture.
    private static func storageParts(of cards: [CapturedCard], singleSided: Bool) -> [[CapturedCard]] {
        var parts: [[CapturedCard]] = []
        var part: [CapturedCard] = []
        var size = 0
        for card in cards {
            let needed = requestBytes(of: card.front) + requestBytes(of: singleSided ? nil : card.back) + 32
            if !part.isEmpty, part.count >= mostCards || size + needed > mostRequestBytes {
                parts.append(part)
                part = []
                size = 0
            }
            part.append(card)
            size += needed
        }
        if !part.isEmpty { parts.append(part) }
        if parts.count > 1, cards.first?.scanPairing == .alternating, cards.last?.back == nil {
            for index in parts.indices {
                for item in parts[index].indices { parts[index][item].scanPairing = .splitOdd }
            }
        }
        return parts
    }

    /// The waiting captures, the oldest first.
    public func captures() -> [QueuedCapture] {
        guard let folders = try? FileManager.default.contentsOfDirectory(at: folder, includingPropertiesForKeys: nil) else {
            return []
        }
        // (the times are kept to the fraction of a second: the parts of one capture are told apart by them)
        let decoder = JSONDecoder()
        var found: [QueuedCapture] = []
        for item in folders {
            if item.lastPathComponent.hasSuffix(Self.unfinished) {
                // a capture that was not saved to its end: whoever asked for it was told that it failed
                try? FileManager.default.removeItem(at: item)
                continue
            }
            guard let data = try? Data(contentsOf: item.appendingPathComponent(Self.describedIn)),
                  var capture = try? decoder.decode(QueuedCapture.self, from: data) else {
                continue
            }
            if let failure = unwrittenFailures[capture.id] {
                capture.failure = failure.reason
                capture.triedAt = failure.triedAt
            }
            found.append(capture)
        }
        return found.sorted { a, b in
            a.takenAt != b.takenAt ? a.takenAt < b.takenAt : a.id < b.id
        }
    }

    private static func fileExtension(_ bytes: Data, scan: Bool) -> String {
        guard scan, let source = CGImageSourceCreateWithData(bytes as CFData, nil),
              let type = CGImageSourceGetType(source) as String? else { return "jpg" }
        if type == UTType.tiff.identifier { return "tif" }
        return type == UTType.png.identifier ? "png" : "jpg"
    }

    /// Keeps a capture: its photos, the box that it goes into and how it was taken. A capture
    /// that is larger than one upload is kept as several, each with a name of its own.
    @discardableResult
    public func add(
        batch: String,
        cards: [CapturedCard],
        singleSided: Bool,
        secondLook: Bool,
        rescanTarget: RescanTarget? = nil,
        destination: CaptureDestination? = nil,
        preserveSides: Bool? = nil,
        protectedCards: Bool = false,
        takenAt: Date = Date()
    ) throws -> [QueuedCapture] {
        guard !cards.isEmpty else { throw UploadQueueError.nothingToKeep }
        if protectedCards && secondLook { throw UploadQueueError.invalidTarget }
        let pairing = cards[0].scanPairing
        guard cards.allSatisfy({ $0.scanPairing == pairing }),
              pairing == nil || (singleSided == (pairing == .fronts) && preserveSides != true) else {
            throw UploadQueueError.couldNotKeep("Check the folder layout and try again.")
        }
        if let rescanTarget, !secondLook || cards.count != 1 || batch != rescanTarget.batch {
            throw UploadQueueError.invalidTarget
        }
        if rescanTarget?.step != nil, singleSided || cards.first?.back?.isEmpty != false {
            throw UploadQueueError.missingBack
        }
        if pairing != nil {
            for card in cards {
                try Self.checkScanSize(front: card.front.count, back: singleSided ? nil : card.back?.count)
            }
        }
        var kept: [QueuedCapture] = []
        do {
            try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
            for (position, part) in Self.storageParts(of: cards, singleSided: singleSided).enumerated() {
                let id = UUID().uuidString
                let saving = folder.appendingPathComponent(id + Self.unfinished, isDirectory: true)
                try FileManager.default.createDirectory(at: saving, withIntermediateDirectories: true)
                var files: [QueuedCard] = []
                var bytes = 0
                for (index, card) in part.enumerated() {
                    let front = String(format: "card-%03d-front.", index + 1)
                        + Self.fileExtension(card.front, scan: pairing != nil)
                    try card.front.write(to: saving.appendingPathComponent(front), options: .atomic)
                    bytes += card.front.count
                    var back: String?
                    if !singleSided, let photo = card.back {
                        let name = String(format: "card-%03d-back.", index + 1)
                            + Self.fileExtension(photo, scan: pairing != nil)
                        try photo.write(to: saving.appendingPathComponent(name), options: .atomic)
                        bytes += photo.count
                        back = name
                    }
                    var stored = QueuedCard(front: front, back: back)
                    stored.replacement = card.replacement
                    files.append(stored)
                }
                // the parts of one capture keep their order: each is a moment later than the one before
                var capture = QueuedCapture(
                    id: id, batch: batch, singleSided: singleSided, secondLook: secondLook,
                    rescanTarget: rescanTarget, destination: destination,
                    preserveSides: preserveSides, takenAt: takenAt.addingTimeInterval(Double(position) * 0.001), cards: files, bytes: bytes
                )
                capture.scanPairing = part.first?.scanPairing
                capture.protectedCards = protectedCards ? true : nil
                try write(capture, in: saving)
                // only a capture that is whole gets its name
                try FileManager.default.moveItem(at: saving, to: folder.appendingPathComponent(id, isDirectory: true))
                kept.append(capture)
            }
        } catch {
            // nothing of a capture that could not be kept whole stays behind
            for capture in kept { remove(capture.id) }
            throw UploadQueueError.couldNotKeep(error.localizedDescription)
        }
        return kept
    }

    private func write(_ capture: QueuedCapture, in directory: URL) throws {
        try JSONEncoder().encode(capture).write(to: directory.appendingPathComponent(Self.describedIn), options: .atomic)
    }

    private func directory(of id: String) -> URL {
        folder.appendingPathComponent(id, isDirectory: true)
    }

    /// Keep the original upload ID so that a lost response never becomes a second copy.
    func assign(_ capture: QueuedCapture, to destination: CaptureDestination) throws {
        guard var current = captures().first(where: { $0.id == capture.id }), current == capture else {
            throw UploadQueueError.couldNotKeep("The capture changed. Check the waiting list.")
        }
        if let target = current.rescanTarget,
           current.destination != nil || target.library != destination.library {
            throw UploadQueueError.invalidTarget
        }
        current.destination = destination
        current.failure = ""
        try write(current, in: directory(of: capture.id))
        unwrittenFailures[capture.id] = nil
    }

    public func remove(_ id: String) {
        guard !id.isEmpty, !id.contains("/") else { return }
        try? FileManager.default.removeItem(at: directory(of: id))
        unwrittenFailures[id] = nil
    }

    /// Notes why a try to upload a capture failed ("" when it is to be forgotten).
    public func setFailure(_ id: String, _ reason: String, at date: Date = Date()) {
        guard var capture = captures().first(where: { $0.id == id }) else { return }
        capture.failure = reason
        capture.triedAt = reason.isEmpty ? capture.triedAt : date
        do {
            try write(capture, in: directory(of: id))
            unwrittenFailures[id] = nil
        } catch {
            unwrittenFailures[id] = (capture.failure, capture.triedAt)
        }
    }

    /// A photo of a waiting capture, by the name of its file.
    public func photo(of id: String, file: String) -> Data? {
        guard !file.contains("/") else { return nil }
        return try? Data(contentsOf: directory(of: id).appendingPathComponent(file))
    }

    /// The cards of a capture as they are uploaded; `nil` when a photo of it is no longer there.
    public func uploadItems(for capture: QueuedCapture) -> [CardUploadItem]? {
        var originals: [CapturedCard] = []
        for card in capture.cards {
            guard let front = photo(of: capture.id, file: card.front) else { return nil }
            var back: Data?
            if let file = card.back {
                guard let photo = photo(of: capture.id, file: file) else { return nil }
                back = photo
            }
            var original = CapturedCard(front: front, back: back, scanPairing: capture.scanPairing)
            original.replacement = card.replacement
            originals.append(original)
        }
        let ready = Self.parts(of: originals, singleSided: capture.singleSided)
        guard ready.count == 1, ready[0].count == capture.cards.count else { return nil }
        return ready[0].map(CardUploadItem.init)
    }
}

// MARK: - Uploading

/// What the server answers to an upload.
public enum UploadAnswer: Sendable, Equatable {
    /// A job was started that takes the cards in (or is still running, for an upload that was sent before).
    case started(JobStatus)
    /// The cards of this upload are in the library already: nothing was started.
    case alreadyAdded(String)
}

/// How the queue reaches the server. The app's is `APIClient`; the tests have their own.
public protocol UploadTransport: Sendable {
    func upload(_ capture: QueuedCapture, items: [CardUploadItem]) async throws -> UploadAnswer
    /// The job that the server is running, or ran last, in the lane that cards come in through
    /// (the feeder, a folder of scans, an upload); `nil` when it has run none there. What the
    /// server does with the cards afterwards runs in another lane and is not this job: an upload
    /// does not wait for the cards of the last one to be read.
    func currentJob() async throws -> JobStatus?
}

/// Why uploading stopped.
public enum UploadQueueStop: Sendable, Equatable {
    /// Every capture that could be sent was sent.
    case finished
    /// The server did not answer: what is left waits until it does.
    case unreachable(String)
    /// The server is taking other cards in (a scan of the feeder, say): what is left waits until that is done.
    case busy(String)
}

public enum UploadQueueEvent: Sendable, Equatable {
    case sending(QueuedCapture)
    case job(JobStatus)
    case added(QueuedCapture, String)
    case failed(QueuedCapture, String)
}

public enum UploadQueueRunner {
    /// Uploads the waiting captures, the oldest first and one at a time: the next is sent only
    /// when the job of the one before has finished.
    ///
    /// A capture leaves the queue when its job finished without failing, or when the server says
    /// that it has its cards already. One whose job failed stays, with the reason; it is tried
    /// again only with `retryFailed` (the owner pressed "Upload Now"). When the server does not
    /// answer, or is taking other cards in, the rest waits: nothing is marked as failed for that.
    public static func run(
        queue: UploadQueue,
        transport: any UploadTransport,
        retryFailed: Bool,
        destination: CaptureDestination,
        pollEvery: Duration = .seconds(1),
        report: @Sendable (UploadQueueEvent) async -> Void = { _ in }
    ) async -> UploadQueueStop {
        for capture in await queue.captures() {
            if Task.isCancelled { return .finished }
            guard capture.destination == destination else { continue }
            if !capture.failure.isEmpty && !retryFailed { continue }

            // the server takes cards in one job at a time: while another is running in that lane,
            // this one waits its turn
            let current: JobStatus?
            do {
                current = try await transport.currentJob()
            } catch {
                return .unreachable(error.localizedDescription)
            }
            if let current, current.isRunning, current.uploadId != capture.id {
                return .busy(current.name)
            }

            guard let items = await queue.uploadItems(for: capture) else {
                let reason: String
                if capture.scanPairing != nil {
                    reason = "Scan files are unavailable or too large to send unchanged. Keep the originals and import them on the library computer."
                } else {
                    reason = capture.bytes * 4 / 3 > UploadQueue.mostRequestBytes
                        ? "Retake the card at a smaller size. The original is still queued."
                        : "Its photos are no longer on this device."
                }
                await queue.setFailure(capture.id, reason)
                await report(.failed(capture, reason))
                continue
            }
            await report(.sending(capture))
            // (sent a second time only when the server went on to another job before it said how
            // this one ended: the server then answers by the capture's name)
            var tries = 0
            sending: while tries < 2 {
                if Task.isCancelled { return .finished }
                tries += 1
                let answer: UploadAnswer
                do {
                    answer = try await transport.upload(capture, items: items)
                } catch let error as APIError {
                    switch error {
                    case .networkError(let reason):
                        return .unreachable(reason)
                    case .httpError(404, _) where capture.scanPairing != nil:
                        let reason = "Update the server to import scan folders, then retry. The scans are saved here."
                        await queue.setFailure(capture.id, reason)
                        await report(.failed(capture, reason))
                        break sending
                    case .httpError(409, let reason):
                        return .busy(reason)
                    case .httpError(401, let reason), .httpError(403, let reason):
                        return .unreachable(reason)
                    default:
                        let reason = error.localizedDescription
                        await queue.setFailure(capture.id, reason)
                        await report(.failed(capture, reason))
                        break sending
                    }
                } catch {
                    return .unreachable(error.localizedDescription)
                }

                switch answer {
                case .alreadyAdded(let message):
                    await queue.remove(capture.id)
                    await report(.added(capture, message))
                    break sending
                case .started(let started):
                    guard started.uploadId == capture.id else {
                        let reason = "The server did not confirm this upload ID. Check the library before retrying."
                        await queue.setFailure(capture.id, reason)
                        await report(.failed(capture, reason))
                        break sending
                    }
                    await report(.job(started))
                    switch await waitForJob(started, transport: transport, pollEvery: pollEvery, report: report) {
                    case .ended(let finished):
                        if finished.state != "done" || finished.uploadId != capture.id {
                            let reason = finished.message.isEmpty ? "The upload failed on the server." : finished.message
                            await queue.setFailure(capture.id, reason)
                            await report(.failed(capture, reason))
                        } else {
                            await queue.remove(capture.id)
                            await report(.added(capture, finished.message))
                        }
                        break sending
                    case .lost:
                        // The server went out of reach while it worked: the capture stays as it is.
                        // Sent again later, the server says whether its cards went in.
                        return .unreachable("The server stopped answering while it took the cards in.")
                    case .replaced:
                        if tries >= 2 {
                            // the server keeps taking other cards in: this capture waits until it is quiet
                            return .busy("")
                        }
                        continue sending
                    }
                }
            }
        }
        return .finished
    }

    private enum JobEnd {
        case ended(JobStatus)
        /// The server stopped answering.
        case lost
        /// The server is on another job, and did not say how this one ended.
        case replaced
    }

    /// Waits until the server's job has ended, and says how.
    private static func waitForJob(
        _ started: JobStatus,
        transport: any UploadTransport,
        pollEvery: Duration,
        report: @Sendable (UploadQueueEvent) async -> Void
    ) async -> JobEnd {
        if !started.isRunning { return .ended(started) }
        var misses = 0
        while !Task.isCancelled {
            try? await Task.sleep(for: pollEvery)
            do {
                guard let latest = try await transport.currentJob(), latest.number == started.number,
                      latest.uploadId == started.uploadId else {
                    return .replaced
                }
                misses = 0
                await report(.job(latest))
                if !latest.isRunning { return .ended(latest) }
            } catch {
                misses += 1
                if misses >= 5 { return .lost }
            }
        }
        return .lost
    }
}
