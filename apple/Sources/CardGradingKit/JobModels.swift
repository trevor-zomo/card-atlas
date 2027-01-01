import Foundation
import ImageIO
import UniformTypeIdentifiers

// MARK: - Model Service Status

/// The card reader (the vision model server) as the library's server last saw it.
public struct ReaderStatus: Codable, Sendable, Equatable {
    public var url: String
    public var model: String
    /// `nil` until the server has checked the reader.
    public var reachable: Bool?
    public var detail: String
    public var checkedAt: String

    enum CodingKeys: String, CodingKey {
        case url, model, reachable, detail
        case checkedAt = "checked_at"
    }

    public init(
        url: String = "",
        model: String = "",
        reachable: Bool? = nil,
        detail: String = "",
        checkedAt: String = ""
    ) {
        self.url = url
        self.model = model
        self.reachable = reachable
        self.detail = detail
        self.checkedAt = checkedAt
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        url = c.decodeFlexibleString(.url)
        model = c.decodeFlexibleString(.model)
        reachable = try? c.decodeIfPresent(Bool.self, forKey: .reachable)
        detail = c.decodeFlexibleString(.detail)
        checkedAt = c.decodeFlexibleString(.checkedAt)
    }
}

/// The AI grader (the model server that estimates a PSA grade from the scans) as the library's server last saw it.
public struct GraderStatus: Codable, Sendable, Equatable {
    public var url: String
    public var model: String
    /// `nil` until the server has checked the grader.
    public var reachable: Bool?
    public var detail: String
    public var checkedAt: String
    /// What the grader says of the model that it runs; `nil` when it does not say.
    public var temperature: Double?
    public var epoch: Int?
    /// How far off the model was on the cards it was checked against, in grades (mean absolute error).
    public var bestValMae: Double?

    enum CodingKeys: String, CodingKey {
        case url, model, reachable, detail, temperature, epoch
        case checkedAt = "checked_at"
        case bestValMae = "best_val_mae"
    }

    public init(
        url: String = "",
        model: String = "",
        reachable: Bool? = nil,
        detail: String = "",
        checkedAt: String = "",
        temperature: Double? = nil,
        epoch: Int? = nil,
        bestValMae: Double? = nil
    ) {
        self.url = url
        self.model = model
        self.reachable = reachable
        self.detail = detail
        self.checkedAt = checkedAt
        self.temperature = temperature
        self.epoch = epoch
        self.bestValMae = bestValMae
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        url = c.decodeFlexibleString(.url)
        model = c.decodeFlexibleString(.model)
        reachable = try? c.decodeIfPresent(Bool.self, forKey: .reachable)
        detail = c.decodeFlexibleString(.detail)
        checkedAt = c.decodeFlexibleString(.checkedAt)
        temperature = c.decodeFlexibleDouble(.temperature)
        epoch = c.decodeFlexibleInt(.epoch)
        bestValMae = c.decodeFlexibleDouble(.bestValMae)
    }
}

public struct PingInfo: Codable, Sendable, Equatable {
    public var ok: Bool
    public var app: String
    public var version: Int
    public var libraryName: String
    public var libraryKey: String?
    public var library: String
    public var host: String
    public var cards: Int
    public var scanner: Bool
    public var authRequired: Bool
    public var protectedCards = false
    public var protectedRetries = false
    public var protectedRoutesV1 = false
    public var savedScanRoutesV1 = false
    public var deviceReviewV1 = false
    public var rescanPositionsV1 = false
    public var targetedRescans = false
    public var reviewedRescans = false
    public var guidedRescans = false
    public var feederRoutesV1 = false
    public var feederConfirmation = false
    public var feederReceipts = false
    public var ff680wPilot = false
    public var macReaderOnly = false

    enum CodingKeys: String, CodingKey {
        case ok, app, version, library, host, cards, scanner
        case libraryName = "library_name"
        case libraryKey = "library_key"
        case authRequired = "auth_required"
        case protectedCards = "protected_cards"
        case protectedRetries = "protected_retries"
        case protectedRoutesV1 = "protected_routes_v1"
        case savedScanRoutesV1 = "saved_scan_routes_v1"
        case deviceReviewV1 = "device_review_v1"
        case rescanPositionsV1 = "rescan_positions_v1"
        case targetedRescans = "targeted_rescans"
        case reviewedRescans = "reviewed_rescans"
        case guidedRescans = "guided_rescans"
        case feederRoutesV1 = "feeder_routes_v1"
        case feederConfirmation = "feeder_confirmation"
        case feederReceipts = "feeder_receipts"
        case ff680wPilot = "ff680w_pilot"
        case macReaderOnly = "mac_reader_only"
    }

    public init(
        ok: Bool,
        app: String,
        version: Int,
        libraryName: String,
        library: String,
        host: String,
        cards: Int,
        scanner: Bool,
        authRequired: Bool
    ) {
        self.ok = ok
        self.app = app
        self.version = version
        self.libraryName = libraryName
        self.library = library
        self.host = host
        self.cards = cards
        self.scanner = scanner
        self.authRequired = authRequired
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        ok = (try? c.decode(Bool.self, forKey: .ok)) ?? false
        app = c.decodeFlexibleString(.app)
        version = c.decodeFlexibleInt(.version) ?? 1
        libraryName = c.decodeFlexibleString(.libraryName)
        libraryKey = try c.decodeIfPresent(String.self, forKey: .libraryKey)
        protectedCards = (try? c.decode(Bool.self, forKey: .protectedCards)) ?? false
        deviceReviewV1 = (try? c.decode(Bool.self, forKey: .deviceReviewV1)) ?? false
        rescanPositionsV1 = (try? c.decode(Bool.self, forKey: .rescanPositionsV1)) ?? false
        protectedRetries = (try? c.decode(Bool.self, forKey: .protectedRetries)) ?? false
        protectedRoutesV1 = (try? c.decode(Bool.self, forKey: .protectedRoutesV1)) ?? false
        savedScanRoutesV1 = (try? c.decode(Bool.self, forKey: .savedScanRoutesV1)) ?? false
        targetedRescans = (try? c.decode(Bool.self, forKey: .targetedRescans)) ?? false
        reviewedRescans = (try? c.decode(Bool.self, forKey: .reviewedRescans)) ?? false
        guidedRescans = (try? c.decode(Bool.self, forKey: .guidedRescans)) ?? false
        // A string or number is never an affirmative hardware capability.
        feederRoutesV1 = (try? c.decode(Bool.self, forKey: .feederRoutesV1)) ?? false
        feederConfirmation = (try? c.decode(Bool.self, forKey: .feederConfirmation)) ?? false
        // A malformed answer must never downgrade a server that binds each job to a request.
        if c.contains(.feederReceipts) { feederReceipts = try c.decode(Bool.self, forKey: .feederReceipts) }
        ff680wPilot = (try? c.decode(Bool.self, forKey: .ff680wPilot)) ?? false
        macReaderOnly = (try? c.decode(Bool.self, forKey: .macReaderOnly)) ?? false
        library = c.decodeFlexibleString(.library)
        host = c.decodeFlexibleString(.host)
        cards = c.decodeFlexibleInt(.cards) ?? 0
        scanner = (try? c.decode(Bool.self, forKey: .scanner)) ?? false
        authRequired = (try? c.decode(Bool.self, forKey: .authRequired)) ?? false
    }
}

// MARK: - Jobs, Lanes & Queue Models

public struct JobStatus: Codable, Sendable, Equatable, Identifiable {
    public var id: Int { number }
    public var number: Int
    public var name: String
    public var state: String
    public var message: String
    public var log: [String]
    public var cancellable: Bool
    /// What went wrong in a job that still finished, such as cards left unread; "" otherwise.
    public var problem: String
    /// The name of the upload that this job takes in (see `QueuedCapture.id`); "" for any other job.
    public var uploadId: String
    /// The IDs saved by this import. Older servers omit the field.
    public var cardIds: [String]
    /// A failed feeder job handed its pages and target to Saved scans.
    public var savedScan: String?
    /// Confirmation echoed on the scan lane, including after the job finishes.
    public var requestID: String?
    /// Only a reviewed import from a stopped pilot has an earlier load ID.
    public var recoveryID: String?
    public var runID: String?
    public var qualityReview: LoadReview?

    // What a server with lanes says of the job besides. All of it is empty, false or 0 from a
    // server from before the lanes, and from a snapshot that was kept of one.
    /// "scan" or "work" (see `JobLane`).
    public var lane: String
    /// "scan", "import" or "upload" in the scan lane; "pipeline" (the cards that wait are worked
    /// through) or "tool" (a tool of the Tools view) in the work lane.
    public var kind: String
    /// The server started it by itself, behind the scenes: nobody pressed a button for it.
    public var automatic: Bool
    /// The step that the job is at: "scan" then "crop" in the scan lane; "measure", "read", "price"
    /// or "grade" in the work lane; "" when it does not say.
    public var step: String
    /// How many of that step's cards are done, and how many there are; a total of 0 is not counted.
    public var done: Int
    public var total: Int
    public var startedAt: String
    /// "" while the job runs.
    public var finishedAt: String

    enum CodingKeys: String, CodingKey {
        case number, name, state, message, log, cancellable, problem
        case lane, kind, automatic, step, done, total
        case uploadId = "upload_id"
        case cardIds = "card_ids"
        case savedScan = "saved_scan"
        case requestID = "request_id"
        case recoveryID = "load_id"
        case runID = "run_id"
        case qualityReview = "quality_review"
        case startedAt = "started_at"
        case finishedAt = "finished_at"
    }

    public var isRunning: Bool { state == "running" }
    public var isFailed: Bool { state == "failed" }
    public var isDone: Bool { state == "done" }
    public var isFeederJob: Bool {
        kind == "scan" || kind == "calibration" || (kind.isEmpty && name.hasPrefix("Scan into "))
    }

    /// A server restart can reuse both the job number and the displayed second.
    /// Never downgrade a request-bound job to an older receipt without its ID.
    public func sameRun(as displayed: JobStatus) -> Bool {
        guard lane == displayed.lane, kind == displayed.kind, number > 0, number == displayed.number,
              requestID == displayed.requestID, startedAt == displayed.startedAt else { return false }
        return requestID?.isEmpty != true
    }

    var activitySignature: String {
        let base = "job \(number) \(state)"
        return requestID.map { base + " " + $0 } ?? base
    }

    /// Job numbers restart at one whenever the server restarts. A missing request ID on
    /// either side of an upgrade cannot match an ID on the other. Legacy jobs can only
    /// be followed within one live connection, using the original kind and start time.
    func matchesScan(_ previous: JobStatus) -> Bool {
        guard lane == "scan", previous.lane == lane, !kind.isEmpty, kind == previous.kind,
              number > 0, number == previous.number, isRunning || isDone || isFailed,
              !automatic, uploadId.isEmpty else { return false }
        guard recoveryID == previous.recoveryID else { return false }
        if let requestID { return !requestID.isEmpty && requestID == previous.requestID }
        return previous.requestID == nil && !startedAt.isEmpty && startedAt == previous.startedAt
    }

    /// The job is over and did not fail outright, but part of it did.
    public var finishedWithProblem: Bool {
        !isRunning && !isFailed && !problem.isEmpty
    }

    public var latestLogLine: String {
        (log.last ?? "").split(separator: "\n", maxSplits: 1).first.map(String.init) ?? ""
    }

    /// The cards that wait are worked through: "Label and score", or "Measure" when the library does not go on by itself.
    public var isPipeline: Bool { kind == "pipeline" }

    /// How far a running job is: what the server counts (`done` of `total`), else the "X of Y"
    /// of its newest log line, which is all that a server from before the lanes says.
    public var counted: (done: Int, total: Int)? {
        guard isRunning else { return nil }
        if total > 0 { return (min(max(0, done), total), total) }
        guard let match = latestLogLine.firstMatch(of: /(\d+)\s+of\s+(\d+)/),
              let done = Int(match.1),
              let total = Int(match.2),
              total > 0 else {
            return nil
        }
        return (min(max(0, done), total), total)
    }

    /// How far a running job is, from 0 to 1; `nil` when it does not count.
    public var progressFraction: Double? {
        counted.map { Double($0.done) / Double($0.total) }
    }

    public init(
        number: Int,
        name: String,
        state: String,
        message: String,
        log: [String],
        cancellable: Bool,
        problem: String = "",
        uploadId: String = "",
        cardIds: [String] = [],
        lane: String = "",
        kind: String = "",
        automatic: Bool = false,
        step: String = "",
        done: Int = 0,
        total: Int = 0,
        startedAt: String = "",
        finishedAt: String = ""
    ) {
        self.number = number
        self.name = name
        self.state = state
        self.message = message
        self.log = log
        self.cancellable = cancellable
        self.problem = problem
        self.uploadId = uploadId
        self.cardIds = cardIds
        self.lane = lane
        self.kind = kind
        self.automatic = automatic
        self.step = step
        self.done = done
        self.total = total
        self.startedAt = startedAt
        self.finishedAt = finishedAt
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        number = c.decodeFlexibleInt(.number) ?? 0
        name = c.decodeFlexibleString(.name)
        state = c.decodeFlexibleString(.state)
        message = c.decodeFlexibleString(.message)
        log = (try? c.decode([String].self, forKey: .log)) ?? []
        cancellable = (try? c.decode(Bool.self, forKey: .cancellable)) ?? false
        problem = c.decodeFlexibleString(.problem).trimmingCharacters(in: .whitespacesAndNewlines)
        uploadId = c.decodeFlexibleString(.uploadId)
        cardIds = (try? c.decode([String].self, forKey: .cardIds)) ?? []
        savedScan = try c.decodeIfPresent(String.self, forKey: .savedScan)
        if c.contains(.requestID) { requestID = try c.decode(String.self, forKey: .requestID) }
        if c.contains(.recoveryID) { recoveryID = try c.decode(String.self, forKey: .recoveryID) }
        runID = try c.decodeIfPresent(String.self, forKey: .runID)
        qualityReview = try c.decodeIfPresent(LoadReview.self, forKey: .qualityReview)
        lane = c.decodeFlexibleString(.lane)
        kind = c.decodeFlexibleString(.kind)
        automatic = c.decodeFlexibleBool(.automatic, default: false)
        step = c.decodeFlexibleString(.step)
        done = c.decodeFlexibleInt(.done) ?? 0
        total = c.decodeFlexibleInt(.total) ?? 0
        startedAt = (try? c.decode(String.self, forKey: .startedAt)) ?? ""
        finishedAt = c.decodeFlexibleString(.finishedAt)
        if isFeederJob {
            guard try captureSucceeded(decoder) else { throw APIError.decodeError("Unconfirmed scanner job.") }
            if requestID != nil {
                guard try c.decode(Int.self, forKey: .number) > 0, !c.contains(.uploadId),
                      try !c.contains(.automatic) || !c.decode(Bool.self, forKey: .automatic) else {
                    throw APIError.decodeError("Inconsistent scanner receipt.")
                }
            }
        }
    }
}

/// The server does two things at a time, each in a lane of its own. Cards come in through the
/// scan lane (the feeder, a folder of scans, an upload); what is worked out about them afterwards,
/// and every tool of the Tools view, runs in the work lane. So the next stack can go through the
/// scanner while the cards of the last one are still being read.
public enum JobLane: String, CaseIterable, Sendable {
    case scan
    case work
}

/// The job of each lane: the one that is running there, or the last that did.
public struct LaneJobs: Codable, Sendable, Equatable {
    public var revision: String?
    public var feederRevision: String?
    public var scan: JobStatus?
    public var work: JobStatus?

    enum CodingKeys: String, CodingKey {
        case revision, scan, work
        case feederRevision = "feeder_revision"
    }

    public init(scan: JobStatus? = nil, work: JobStatus? = nil) {
        self.scan = scan
        self.work = work
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        guard try captureSucceeded(decoder) else { throw APIError.decodeError("Unconfirmed scanner jobs.") }
        revision = try c.decodeIfPresent(String.self, forKey: .revision)
        if c.contains(.feederRevision) { feederRevision = try c.decode(String.self, forKey: .feederRevision) }
        scan = try? c.decodeIfPresent(JobStatus.self, forKey: .scan)
        work = try? c.decodeIfPresent(JobStatus.self, forKey: .work)
    }

    public subscript(lane: JobLane) -> JobStatus? {
        get { lane == .scan ? scan : work }
        set {
            if lane == .scan { scan = newValue } else { work = newValue }
        }
    }

    func sameFeeder(as other: Self) -> Bool {
        scan == other.scan && revision == other.revision && feederRevision == other.feederRevision
    }
}

/// How many cards wait for each step that is done behind the scenes.
public struct QueueWaiting: Codable, Sendable, Equatable {
    public var measure: Int
    public var read: Int
    public var grade: Int

    public init(measure: Int = 0, read: Int = 0, grade: Int = 0) {
        self.measure = measure
        self.read = read
        self.grade = grade
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        measure = c.decodeFlexibleInt(.measure) ?? 0
        read = c.decodeFlexibleInt(.read) ?? 0
        grade = c.decodeFlexibleInt(.grade) ?? 0
    }
}

/// A step whose cards wait for a model server that does not answer.
public struct QueueBlock: Codable, Sendable, Equatable {
    /// "read" or "grade".
    public var step: String
    public var reason: String

    public init(step: String, reason: String = "") {
        self.step = step
        self.reason = reason
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        step = c.decodeFlexibleString(.step)
        reason = c.decodeFlexibleString(.reason)
    }
}

/// How the cards that wait stand: how many wait for which step, and what becomes of them.
public struct QueueStatus: Codable, Sendable, Equatable {
    public enum State: String, Sendable {
        /// The cards are being worked through now (`step`, `done` of `total`).
        case running
        /// Cards wait and will be worked through shortly.
        case queued
        /// Cards wait for a model server that does not answer (`blocked` says which).
        case waiting
        /// The library does not go on by itself (`auto` is off) and cards wait.
        case paused
        /// No card waits.
        case idle
    }

    /// Whether the library labels and scores new cards by itself (the `auto` setting).
    public var auto: Bool
    /// The state as the server words it; see `state`.
    public var stateName: String
    public var waiting: QueueWaiting
    /// How many cards wait for anything at all.
    public var cards: Int
    /// While they are worked through: "measure", "read", "price" or "grade", with how many of
    /// that step's cards are done. A total of 0 is not counted.
    public var step: String
    public var done: Int
    public var total: Int
    public var blocked: [QueueBlock]
    /// In how many seconds the server asks a model server again by itself; `nil` when it does not.
    public var retryIn: Int?

    /// A word that this app does not know yet counts as nothing waiting.
    public var state: State { State(rawValue: stateName) ?? .idle }

    enum CodingKeys: String, CodingKey {
        case auto, waiting, cards, step, done, total, blocked
        case stateName = "state"
        case retryIn = "retry_in"
    }

    public init(
        auto: Bool = true,
        state: State = .idle,
        waiting: QueueWaiting = QueueWaiting(),
        cards: Int = 0,
        step: String = "",
        done: Int = 0,
        total: Int = 0,
        blocked: [QueueBlock] = [],
        retryIn: Int? = nil
    ) {
        self.auto = auto
        self.stateName = state.rawValue
        self.waiting = waiting
        self.cards = cards
        self.step = step
        self.done = done
        self.total = total
        self.blocked = blocked
        self.retryIn = retryIn
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        auto = c.decodeFlexibleBool(.auto, default: true)
        stateName = c.decodeFlexibleString(.stateName, default: State.idle.rawValue)
        waiting = (try? c.decode(QueueWaiting.self, forKey: .waiting)) ?? QueueWaiting()
        cards = c.decodeFlexibleInt(.cards) ?? 0
        step = c.decodeFlexibleString(.step)
        done = c.decodeFlexibleInt(.done) ?? 0
        total = c.decodeFlexibleInt(.total) ?? 0
        blocked = (try? c.decode([QueueBlock].self, forKey: .blocked)) ?? []
        retryIn = c.decodeFlexibleInt(.retryIn)
    }
}

/// What `/api/jobs` answers: the job of each lane and how the cards that wait stand, without the cards.
public struct JobsSnapshot: Decodable, Sendable, Equatable {
    public var jobs: LaneJobs
    public var queue: QueueStatus?

    enum CodingKeys: String, CodingKey {
        case queue
    }

    public init(jobs: LaneJobs = LaneJobs(), queue: QueueStatus? = nil) {
        self.jobs = jobs
        self.queue = queue
    }

    public init(from decoder: Decoder) throws {
        jobs = try LaneJobs(from: decoder)
        queue = try? decoder.container(keyedBy: CodingKeys.self).decodeIfPresent(QueueStatus.self, forKey: .queue)
    }
}

// MARK: - Scanner & Failed Scan Models

public enum FeederProfile: String, Sendable {
    case standard, ff680w

    public static let pilotCounts = [1, 3, 4, 5, 10]

    public static func acceptsPilotDevice(_ device: String) -> Bool {
        ["epsonds:net:", "epsonds:libusb:"].contains { prefix in
            device.hasPrefix(prefix) && device.count > prefix.count
                && device.rangeOfCharacter(from: .whitespacesAndNewlines.union(.controlCharacters)) == nil
        }
    }
}

public struct ScannerInfo: Codable, Sendable, Equatable, Identifiable {
    public var id: String { device }
    public var device: String
    public var label: String
    public var preferred: Bool

    var isFastFoto680: Bool {
        preferred && FeederProfile.acceptsPilotDevice(device)
            && label.range(of: #"\bFF[- ]?680W\b"#, options: [.regularExpression, .caseInsensitive]) != nil
    }

    public init(device: String, label: String, preferred: Bool) {
        self.device = device
        self.label = label
        self.preferred = preferred
    }
}

public struct ScannersResponse: Codable, Sendable, Equatable {
    public var installed: Bool
    public var scanners: [ScannerInfo]

    public init(installed: Bool, scanners: [ScannerInfo]) {
        self.installed = installed
        self.scanners = scanners
    }
}

private func validSavedKey(_ value: String?, length: Int) -> Bool {
    guard let value, value.utf8.count == length else { return false }
    return value.allSatisfy { $0.isASCII && $0.isHexDigit && !$0.isUppercase }
}

private func validSavedName(_ name: String) -> Bool {
    !name.isEmpty && name == name.trimmingCharacters(in: .whitespacesAndNewlines)
        && !name.hasPrefix(".") && !name.contains("/") && !name.contains("\\")
        && name.rangeOfCharacter(from: .controlCharacters) == nil
}

/// A retained load is separate from the import queue. Damaged receipts have only a display name.
public struct SetAsideScan: Codable, Sendable, Equatable {
    public let name: String
    public let id, revision: String?
    public let pages: Int?
    public let reviewRequired: Bool

    enum CodingKeys: String, CodingKey {
        case name, id, revision, pages
        case reviewRequired = "review_required"
    }

    public init(from decoder: Decoder) throws {
        // Keep malformed rows visible for review without losing the other retained loads.
        let c = try? decoder.container(keyedBy: CodingKeys.self)
        name = (try? c?.decode(String.self, forKey: .name)) ?? ""
        id = try? c?.decode(String.self, forKey: .id)
        revision = try? c?.decode(String.self, forKey: .revision)
        pages = try? c?.decode(Int.self, forKey: .pages)
        reviewRequired = c?.contains(.reviewRequired) == true
            ? (try? c?.decode(Bool.self, forKey: .reviewRequired)) ?? true : false
    }

    public var canRestore: Bool {
        !reviewRequired && (pages ?? 0) > 0 && validSavedName(name)
            && validSavedKey(id, length: 32) && validSavedKey(revision, length: 64)
    }
}

public struct FailedScan: Codable, Sendable, Equatable, Identifiable {
    public var id: String { name }
    public var name: String
    /// Assigned page numbers include incomplete transfers. Fragments without
    /// a page number are separate files and must never increase this count.
    public var pages: Int
    public var incomplete: Int?
    public var unassigned: Int?
    /// A gap in the numbering or a confirmed shortfall. An odd page count alone is not a gap.
    public var missing: Int?
    /// Some receipt or page assignment errors cannot be reduced to a page count.
    public var reviewRequired: Bool?
    public var protectedCards: Bool?
    /// Authorizes a read-only position check for a stopped pilot. Never a file action.
    public var reviewLoadID: String?
    /// New servers bind both file actions to this exact snapshot and retain set-aside originals.
    public var revision: String?
    public var batch: String
    public var dpi: Int?

    enum CodingKeys: String, CodingKey {
        case name, pages, incomplete, unassigned, missing, batch, dpi, revision
        case reviewRequired = "review_required"
        case reviewLoadID = "review_load_id", protectedCards = "protected"
    }

    public init(name: String, pages: Int, batch: String = "", dpi: Int? = nil,
                incomplete: Int? = nil, unassigned: Int? = nil, missing: Int? = nil, reviewRequired: Bool? = nil,
                revision: String? = nil, reviewLoadID: String? = nil) {
        self.name = name
        self.pages = pages
        self.incomplete = incomplete
        self.unassigned = unassigned
        self.missing = missing
        self.reviewRequired = reviewRequired
        self.reviewLoadID = reviewLoadID
        self.revision = revision
        self.batch = batch
        self.dpi = dpi
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        name = c.contains(.reviewLoadID) ? (try? c.decode(String.self, forKey: .name)) ?? "" : c.decodeFlexibleString(.name)
        if let text = try? c.decode(String.self, forKey: .pages), let count = Int(text.trimmingCharacters(in: .whitespacesAndNewlines)) {
            pages = count
        } else {
            pages = try c.decode(Int.self, forKey: .pages)
        }
        incomplete = try c.decodeIfPresent(Int.self, forKey: .incomplete)
        unassigned = try c.decodeIfPresent(Int.self, forKey: .unassigned)
        missing = try c.decodeIfPresent(Int.self, forKey: .missing)
        reviewRequired = try c.decodeIfPresent(Bool.self, forKey: .reviewRequired)
        protectedCards = c.contains(.protectedCards) ? (try? c.decode(Bool.self, forKey: .protectedCards)) ?? true : nil
        // A malformed review identifier must never downgrade to a legacy, actionable load.
        reviewLoadID = c.contains(.reviewLoadID) ? (try? c.decode(String.self, forKey: .reviewLoadID)) ?? "" : nil
        revision = c.contains(.revision) ? try c.decode(String.self, forKey: .revision) : nil
        batch = c.decodeFlexibleString(.batch)
        dpi = c.decodeFlexibleInt(.dpi)
    }

    var validInventory: Bool {
        if let missing, missing <= 0 { return false }
        if reviewLoadID != nil && !validSavedKey(reviewLoadID, length: 32) { return false }
        if let revision, revision.utf8.count != 64 || !revision.allSatisfy({ $0.isASCII && $0.isHexDigit }) {
            return false
        }
        return !name.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
            && pages >= 0 && (0...pages).contains(incomplete ?? 0)
            && (unassigned ?? 0) >= 0
            && (pages > 0 || (unassigned ?? 0) > 0 || missing != nil || reviewRequired == true)
    }

    static func validSelection(name: String, revision: String?) -> Bool {
        validSavedName(name) && validSavedKey(revision, length: 64)
    }

    private var completeTransfer: Bool {
        validInventory && pages > 0 && (incomplete ?? 0) == 0 && (unassigned ?? 0) == 0
            && missing == nil && reviewRequired != true && reviewLoadID == nil
    }

    public var canProcessFiles: Bool {
        completeTransfer && Self.validSelection(name: name, revision: revision)
    }

    public var canCheckPositions: Bool {
        validInventory && reviewLoadID != nil && revision == nil && validSavedName(name)
            && ((incomplete ?? 0) > 0 || (unassigned ?? 0) > 0 || missing != nil || reviewRequired == true)
    }

    public var pageSummary: String { Self.pageSummary(for: [self]) }

    public static func pageSummary(for loads: [Self]) -> String {
        func total(_ count: (Self) -> Int) -> Int? {
            var sum = 0
            for load in loads {
                let (next, overflow) = sum.addingReportingOverflow(count(load))
                guard !overflow else { return nil }
                sum = next
            }
            return sum
        }
        guard loads.allSatisfy(\.validInventory), let pages = total(\.pages),
              let incomplete = total({ $0.incomplete ?? 0 }), let missing = total({ $0.missing ?? 0 }),
              let unassigned = total({ $0.unassigned ?? 0 }) else { return "Page counts unavailable" }
        var summary = "\(pages) \(pages == 1 ? "page" : "pages")"
        if incomplete > 0 { summary += " (\(incomplete) incomplete)" }
        if missing > 0 { summary += " · \(missing) missing \(missing == 1 ? "page" : "pages")" }
        if unassigned > 0 {
            summary += " · \(unassigned) unassigned \(unassigned == 1 ? "fragment" : "fragments")"
        }
        let review = loads.filter { $0.reviewRequired == true }.count
        if review > 0 {
            summary += loads.count == 1 ? " · Review needed" : " · \(review) \(review == 1 ? "load needs" : "loads need") receipt review"
        }
        return summary
    }

    /// A saved load can also be fronts only. Its original settings determine the pairing.
    public var duplexHint: String? {
        guard canProcessFiles, !pages.isMultiple(of: 2) else { return nil }
        let pairs = pages / 2
        let paired = pairs == 0 ? "" : "\(pairs) \(pairs == 1 ? "pair" : "pairs") and "
        return "For a two-sided load, check \(paired)1 front without a back."
    }

    public var transferWarning: String? {
        guard !canProcessFiles else { return nil }
        if completeTransfer {
            return "Update CardAtlas on the library computer and refresh Saved scans before processing or setting aside these files."
        }
        if reviewRequired == true {
            return "Check the saved pages and receipt. Keep the original files together. Don’t feed these cards again."
        }
        let reason = validInventory ? "Transfer interrupted." : "The saved load couldn’t be verified."
        return "\(reason) Keep the original files and receipt together. Check the card order against Import history. Don’t feed these cards again."
    }
}

/// File integrity in scanner transport order. The channel names are never used as physical card sides.
public struct SavedPilotInspection: Decodable, Sendable, Equatable, Identifiable {
    public struct Page: Decodable, Sendable, Equatable {
        public enum Status: String, Decodable, Sendable { case verified, partial, missing, failed, blocked }
        public let page: Int
        public let status: Status
        public let reason: String?
        let files: [String]
        let channel: String?

        fileprivate func matches(_ number: Int) -> Bool {
            guard page == number else { return false }
            let stem = String(format: "page_%04d", number)
            let originals: Set = [stem + ".jpg", stem + ".tif"]
            let parts: Set = [stem + ".part", stem + ".tif.part"]
            let found = Set(files)
            guard found.count == files.count, found.isSubset(of: originals.union(parts)) else { return false }
            if status == .verified {
                return found == originals && reason == nil && channel == (number.isMultiple(of: 2) ? "back" : "front")
            }
            guard channel == nil, let reason, !reason.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
                return false
            }
            switch status {
            case .missing: return found.isEmpty
            case .partial: return !found.isDisjoint(with: parts)
            case .failed: return !found.isEmpty && found.isSubset(of: originals)
            case .blocked: return found == originals
            case .verified: return false
            }
        }
    }

    public struct Position: Decodable, Sendable, Equatable {
        public let position: Int
        public let pages: [Page]
        public var verified: Bool { pages.allSatisfy { $0.status == .verified } }
    }

    public let name, loadID: String
    public var id: String { loadID }
    let reviewID = UUID()
    public let expectedPositions, verifiedPrefix, unassigned: Int
    public let verifiedPositions: [Int]
    public let positions: [Position]
    public let issue: String?
    /// A verified file pair may already belong to a different import.
    public let recoveryIssue: String?

    enum CodingKeys: String, CodingKey {
        case name, positions, unassigned, issue, revision, protectedCards = "protected"
        case recoveryIssue = "recovery_issue"
        case loadID = "load_id", reviewOnly = "review_only", expectedPositions = "expected_positions"
        case verifiedPositions = "verified_positions", verifiedPrefix = "verified_prefix"
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        guard try captureSucceeded(decoder), try c.decode(Bool.self, forKey: .reviewOnly), !c.contains(.revision),
              try !c.contains(.protectedCards) || !c.decode(Bool.self, forKey: .protectedCards) else {
            throw APIError.decodeError("Expected a read-only file check.")
        }
        name = try c.decode(String.self, forKey: .name)
        loadID = try c.decode(String.self, forKey: .loadID)
        expectedPositions = try c.decode(Int.self, forKey: .expectedPositions)
        verifiedPositions = try c.decode([Int].self, forKey: .verifiedPositions)
        verifiedPrefix = try c.decode(Int.self, forKey: .verifiedPrefix)
        unassigned = try c.decode(Int.self, forKey: .unassigned)
        positions = try c.decode([Position].self, forKey: .positions)
        issue = try c.decodeIfPresent(String.self, forKey: .issue)
        if c.contains(.recoveryIssue) {
            let reason = try c.decode(String.self, forKey: .recoveryIssue)
            guard !reason.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
                throw APIError.decodeError("Check the recovery history for this load.")
            }
            recoveryIssue = reason
        } else {
            recoveryIssue = nil
        }
    }

    /// Missing or corrupt channels must not shift later positions or turn half a pair into a verified pair.
    func matches(_ scan: FailedScan) -> Bool {
        guard scan.canCheckPositions, loadID == scan.reviewLoadID, name.utf8.elementsEqual(scan.name.utf8),
              FeederProfile.pilotCounts.contains(expectedPositions), positions.count == expectedPositions,
              (0...1).contains(unassigned), unassigned == (scan.unassigned ?? 0) else { return false }
        for (index, pair) in positions.enumerated() {
            guard pair.position == index + 1, pair.pages.count == 2,
                  pair.pages[0].matches(2 * index + 1), pair.pages[1].matches(2 * index + 2),
                  pair.verified || !pair.pages.contains(where: { $0.status == .verified }) else { return false }
        }
        if let issue, !verifiedPositions.isEmpty || issue.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            return false
        }
        let pages = positions.flatMap(\.pages)
        let missing = pages.filter { $0.status == .missing }.count
        let incomplete = scan.incomplete ?? 0
        return verifiedPositions == positions.filter(\.verified).map(\.position)
            && verifiedPrefix == positions.prefix(while: \.verified).count
            && missing == (scan.missing ?? 0) && pages.count - missing == scan.pages
            && pages.filter { $0.status == .partial }.count <= incomplete
            && incomplete <= scan.pages - 2 * verifiedPositions.count
    }
}

extension SavedPilotInspection {
    /// A stopped transfer may leave one unfinished position. A later file after a gap,
    /// or two complete channels without usable receipts, needs separate investigation.
    var comparisonStatuses: [SavedPilotComparison.Status]? {
        guard FeederProfile.pilotCounts.contains(expectedPositions), positions.count == expectedPositions,
              issue == nil, recoveryIssue == nil, unassigned == 0, verifiedPrefix > 0, verifiedPrefix < expectedPositions,
              verifiedPositions == Array(1...verifiedPrefix) else { return nil }
        var result = Array(repeating: SavedPilotComparison.Status.pair, count: verifiedPrefix)
        for (index, slot) in positions.dropFirst(verifiedPrefix).enumerated() {
            let pages = slot.pages.map(\.status)
            if pages.allSatisfy({ $0 == .missing }) {
                result.append(.missing)
            } else {
                guard index == 0, !pages.contains(.failed), !pages.contains(.verified),
                      pages.contains(.partial) || pages.contains(.missing) else { return nil }
                result.append(.partial)
            }
        }
        return result
    }
}

/// A single comparison, kept in memory. The transport order never selects the front.
public struct SavedPilotComparison: Decodable, Sendable {
    public enum Status: String, Decodable, Sendable { case pair, partial, missing }

    public struct Page: Decodable, Sendable {
        public let page: Int
        public let image: CGImage
        public fileprivate(set) var rotation = 0
        enum CodingKeys: String, CodingKey { case page, preview }

        public init(from decoder: Decoder) throws {
            let c = try decoder.container(keyedBy: CodingKeys.self)
            page = try c.decode(Int.self, forKey: .page)
            let preview = try c.decode(String.self, forKey: .preview)
            let prefix = "data:image/jpeg;base64,"
            guard preview.hasPrefix(prefix), let bytes = Data(base64Encoded: String(preview.dropFirst(prefix.count))),
                  let source = CGImageSourceCreateWithData(bytes as CFData, nil),
                  CGImageSourceGetType(source) as String? == UTType.jpeg.identifier,
                  CGImageSourceGetCount(source) == 1,
                  let image = CGImageSourceCreateImageAtIndex(source, 0, nil),
                  CGImageSourceGetStatusAtIndex(source, 0) == .statusComplete else {
                throw APIError.decodeError("A saved page could not be displayed.")
            }
            self.image = image
        }
    }

    public struct Position: Decodable, Sendable {
        public let position: Int
        public let status: Status
        public fileprivate(set) var pages: [Page]
        public fileprivate(set) var frontPage: Int?
        public fileprivate(set) var confirmed = false
        public var canConfirm: Bool { status != .pair || frontPage != nil }
        // Never accept review choices from a response.
        enum CodingKeys: String, CodingKey { case position, status, pages }
    }

    let reviewID = UUID()
    let name, loadID: String
    let expectedPositions: Int
    let sourceRevision: String?
    public let addedIDs: [String]?
    public private(set) var positions: [Position]
    public var canAdd: Bool { sourceRevision != nil && !positions.isEmpty && positions.allSatisfy(\.confirmed) }

    enum CodingKeys: String, CodingKey {
        case name, positions, published, issue, revision, unassigned
        case recoveryIssue = "recovery_issue"
        case protectedCards = "protected", reviewRequired = "review_required"
        case loadID = "load_id", reviewOnly = "review_only", expectedPositions = "expected_positions"
        case sourceRevision = "source_revision", addedIDs = "card_ids", completePositions = "complete_positions"
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        let invalid = APIError.decodeError("Check the current saved load and receipt.")
        guard try captureSucceeded(decoder), try c.decode(Bool.self, forKey: .reviewOnly),
              !c.contains(.issue), !c.contains(.recoveryIssue), !c.contains(.revision),
              try !c.contains(.unassigned) || c.decode(Int.self, forKey: .unassigned) == 0,
              try !c.contains(.reviewRequired) || !c.decode(Bool.self, forKey: .reviewRequired),
              try !c.contains(.protectedCards) || !c.decode(Bool.self, forKey: .protectedCards) else { throw invalid }
        name = try c.decode(String.self, forKey: .name)
        loadID = try c.decode(String.self, forKey: .loadID)
        expectedPositions = try c.decode(Int.self, forKey: .expectedPositions)
        if try c.decode(Bool.self, forKey: .published) {
            let ids = try c.decode([String].self, forKey: .addedIDs)
            guard !c.contains(.positions), !c.contains(.sourceRevision),
                  try c.decode(Int.self, forKey: .completePositions) == ids.count,
                  !ids.isEmpty, Set(ids).count == ids.count, ids.allSatisfy(validSavedName) else { throw invalid }
            addedIDs = ids
            sourceRevision = nil
            positions = []
        } else {
            let revision = try c.decode(String.self, forKey: .sourceRevision)
            guard validSavedKey(revision, length: 64), !c.contains(.addedIDs), !c.contains(.completePositions) else {
                throw invalid
            }
            sourceRevision = revision
            addedIDs = nil
            positions = try c.decode([Position].self, forKey: .positions)
        }
    }

    func matches(_ report: SavedPilotInspection) -> Bool {
        guard name.utf8.elementsEqual(report.name.utf8), loadID == report.loadID,
              expectedPositions == report.expectedPositions, let statuses = report.comparisonStatuses else { return false }
        if let addedIDs { return addedIDs.count == report.verifiedPrefix }
        guard positions.map(\.status) == statuses else { return false }
        return positions.enumerated().allSatisfy { index, slot in
            slot.position == index + 1 && slot.pages.map(\.page) == (slot.status == .pair ? [2 * index + 1, 2 * index + 2] : [])
        }
    }

    public mutating func setFront(_ page: Int, at position: Int) {
        guard let i = positions.firstIndex(where: { $0.position == position }),
              positions[i].pages.contains(where: { $0.page == page }) else { return }
        positions[i].frontPage = page
        positions[i].confirmed = false
    }

    public mutating func rotate(_ page: Int, at position: Int) {
        guard let i = positions.firstIndex(where: { $0.position == position }),
              let j = positions[i].pages.firstIndex(where: { $0.page == page }) else { return }
        positions[i].pages[j].rotation = (positions[i].pages[j].rotation + 90) % 360
        positions[i].confirmed = false
    }

    public mutating func confirm(_ confirmed: Bool, at position: Int) {
        guard let i = positions.firstIndex(where: { $0.position == position }), positions[i].canConfirm else { return }
        positions[i].confirmed = confirmed
    }

    func recoveryBody() throws -> Data {
        let invalid = APIError.decodeError("Compare every position before adding cards.")
        guard canAdd, let sourceRevision else { throw invalid }
        let entries = try positions.map { slot -> [String: Any] in
            var item: [String: Any] = ["position": slot.position, "status": slot.status.rawValue,
                                       "reconciled": true, "loose_card": true, "no_prior_association": true]
            if slot.status == .pair {
                guard let front = slot.pages.first(where: { $0.page == slot.frontPage }),
                      let back = slot.pages.first(where: { $0.page != slot.frontPage }) else { throw invalid }
                item["identity_matches"] = true
                item["front_page"] = front.page
                item["front_rotation"] = front.rotation
                item["back_rotation"] = back.rotation
            }
            return item
        }
        let decision: [String: Any] = ["version": 1, "load_id": loadID, "source_revision": sourceRevision,
                                       "expected_positions": expectedPositions, "reconciled": true, "positions": entries]
        return try JSONSerialization.data(withJSONObject: ["name": name, "load_id": loadID,
                                                           "decision": decision, "add_pairs": true])
    }
}
