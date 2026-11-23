import Foundation

// MARK: - Flexible JSON Decoding Helpers

/// Decodes values that may arrive from `cards.csv` / JSON as either a String, Int, Double, or null.
private extension KeyedDecodingContainer {
    func decodeFlexibleString(_ key: Key, default fallback: String = "") -> String {
        if let str = try? decodeIfPresent(String.self, forKey: key) {
            return str
        }
        if let intVal = try? decodeIfPresent(Int.self, forKey: key) {
            return String(intVal)
        }
        if let dblVal = try? decodeIfPresent(Double.self, forKey: key) {
            if dblVal.rounded() == dblVal {
                return String(Int(dblVal))
            }
            return String(dblVal)
        }
        return fallback
    }

    func decodeFlexibleInt(_ key: Key) -> Int? {
        if let intVal = try? decodeIfPresent(Int.self, forKey: key) {
            return intVal
        }
        if let dblVal = try? decodeIfPresent(Double.self, forKey: key) {
            return Int(dblVal.rounded())
        }
        if let str = try? decodeIfPresent(String.self, forKey: key) {
            let trimmed = str.trimmingCharacters(in: .whitespacesAndNewlines)
            if trimmed.isEmpty { return nil }
            if let intVal = Int(trimmed) { return intVal }
            if let dblVal = Double(trimmed) { return Int(dblVal.rounded()) }
        }
        return nil
    }

    func decodeFlexibleDouble(_ key: Key) -> Double? {
        if let dblVal = try? decodeIfPresent(Double.self, forKey: key) {
            return dblVal
        }
        if let intVal = try? decodeIfPresent(Int.self, forKey: key) {
            return Double(intVal)
        }
        if let str = try? decodeIfPresent(String.self, forKey: key) {
            let trimmed = str.trimmingCharacters(in: .whitespacesAndNewlines)
            if trimmed.isEmpty { return nil }
            return Double(trimmed)
        }
        return nil
    }

    func decodeFlexibleBool(_ key: Key, default fallback: Bool = false) -> Bool {
        if let boolVal = try? decodeIfPresent(Bool.self, forKey: key) {
            return boolVal
        }
        if let intVal = try? decodeIfPresent(Int.self, forKey: key) {
            return intVal != 0
        }
        if let str = try? decodeIfPresent(String.self, forKey: key) {
            switch str.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() {
            case "true", "1", "yes", "y": return true
            case "false", "0", "no", "n": return false
            default: return fallback
            }
        }
        return fallback
    }
}

// MARK: - Domain Models

public struct AppState: Codable, Sendable, Equatable {
    public var library: String
    public var cards: [Card]
    public var settings: LibrarySettings
    public var sets: [SetInventory]
    public var priceDb: PriceDbStats
    /// The one job of a server from before the lanes (see `jobs`). A newer server still sends it,
    /// for the apps that know of one job only: nothing here goes by it when `jobs` is there.
    public var job: JobStatus?
    public var scanner: Bool
    public var failedScans: [FailedScan]
    public var defaults: ServerDefaults

    // What the server works out for the whole library. Each is `nil` (or 0) when the server
    // does not send it, which is how a server that has not been updated yet answers.
    public var reader: ReaderStatus?
    /// The AI grader (the model server that estimates a PSA grade) as the server last saw it.
    public var grader: GraderStatus?
    /// The job of each lane: the one that is running there, or the last that did.
    public var jobs: LaneJobs?
    /// The cards that wait to be measured, read and graded behind the scenes, and what becomes of them.
    public var queue: QueueStatus?
    public var totals: LibraryTotals?
    public var submission: SubmissionTotals?
    public var staleMeasurements: Int
    /// Which set lists and prices the server hands out at /api/guide; "" from a server that has none to hand out.
    public var guideVersion: String

    public static let empty = AppState(
        library: "",
        cards: [],
        settings: .defaults,
        sets: [],
        priceDb: .empty,
        job: nil,
        scanner: false,
        failedScans: [],
        defaults: .defaults
    )

    enum CodingKeys: String, CodingKey {
        case library, cards, settings, sets, job, scanner, defaults
        case reader, grader, jobs, queue, totals, submission
        case priceDb = "price_db"
        case failedScans = "failed_scans"
        case staleMeasurements = "stale_measurements"
        case guideVersion = "guide_version"
    }

    public init(
        library: String,
        cards: [Card],
        settings: LibrarySettings,
        sets: [SetInventory],
        priceDb: PriceDbStats,
        job: JobStatus?,
        scanner: Bool,
        failedScans: [FailedScan],
        defaults: ServerDefaults,
        reader: ReaderStatus? = nil,
        totals: LibraryTotals? = nil,
        submission: SubmissionTotals? = nil,
        staleMeasurements: Int = 0,
        guideVersion: String = "",
        grader: GraderStatus? = nil,
        jobs: LaneJobs? = nil,
        queue: QueueStatus? = nil
    ) {
        self.guideVersion = guideVersion
        self.grader = grader
        self.jobs = jobs
        self.queue = queue
        self.library = library
        self.cards = cards
        self.settings = settings
        self.sets = sets
        self.priceDb = priceDb
        self.job = job
        self.scanner = scanner
        self.failedScans = failedScans
        self.defaults = defaults
        self.reader = reader
        self.totals = totals
        self.submission = submission
        self.staleMeasurements = staleMeasurements
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        library = (try? c.decode(String.self, forKey: .library)) ?? ""
        cards = (try? c.decode([Card].self, forKey: .cards)) ?? []
        settings = (try? c.decode(LibrarySettings.self, forKey: .settings)) ?? .defaults
        sets = (try? c.decode([SetInventory].self, forKey: .sets)) ?? []
        priceDb = (try? c.decode(PriceDbStats.self, forKey: .priceDb)) ?? .empty
        job = try? c.decodeIfPresent(JobStatus.self, forKey: .job)
        scanner = (try? c.decode(Bool.self, forKey: .scanner)) ?? false
        failedScans = (try? c.decode([FailedScan].self, forKey: .failedScans)) ?? []
        defaults = (try? c.decode(ServerDefaults.self, forKey: .defaults)) ?? .defaults
        reader = try? c.decodeIfPresent(ReaderStatus.self, forKey: .reader)
        grader = try? c.decodeIfPresent(GraderStatus.self, forKey: .grader)
        jobs = try? c.decodeIfPresent(LaneJobs.self, forKey: .jobs)
        queue = try? c.decodeIfPresent(QueueStatus.self, forKey: .queue)
        totals = try? c.decodeIfPresent(LibraryTotals.self, forKey: .totals)
        submission = try? c.decodeIfPresent(SubmissionTotals.self, forKey: .submission)
        staleMeasurements = c.decodeFlexibleInt(.staleMeasurements) ?? 0
        guideVersion = c.decodeFlexibleString(.guideVersion)
    }
}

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

/// The library's card count and value, as the server adds them up.
public struct LibraryTotals: Codable, Sendable, Equatable {
    public var cards: Int
    public var value: String

    public init(cards: Int = 0, value: String = "") {
        self.cards = cards
        self.value = value
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        cards = c.decodeFlexibleInt(.cards) ?? 0
        value = c.decodeFlexibleString(.value)
    }
}

/// The server's sums for the cards with triage "submit".
public struct SubmissionTotals: Codable, Sendable, Equatable {
    public var cards: Int
    public var fees: String
    public var rawValue: String
    public var gradedValue: String
    public var net: String

    enum CodingKeys: String, CodingKey {
        case cards, fees, net
        case rawValue = "raw_value"
        case gradedValue = "graded_value"
    }

    public init(
        cards: Int = 0,
        fees: String = "",
        rawValue: String = "",
        gradedValue: String = "",
        net: String = ""
    ) {
        self.cards = cards
        self.fees = fees
        self.rawValue = rawValue
        self.gradedValue = gradedValue
        self.net = net
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        cards = c.decodeFlexibleInt(.cards) ?? 0
        fees = c.decodeFlexibleString(.fees)
        rawValue = c.decodeFlexibleString(.rawValue)
        gradedValue = c.decodeFlexibleString(.gradedValue)
        net = c.decodeFlexibleString(.net)
    }
}

public struct LibrarySettings: Codable, Sendable, Equatable {
    public var fee: Double
    public var minGain: Double
    public var keepValue: Double
    public var auto: Bool
    public var notify: Bool
    /// The card reader's address (one or more, comma separated) and its model name.
    public var readerURL: String
    public var readerModel: String
    /// The AI grader's address; "" from a server that has none.
    public var graderURL: String

    public static let defaults = LibrarySettings(
        fee: 25.0,
        minGain: 50.0,
        keepValue: 5.0,
        auto: true,
        notify: true
    )

    enum CodingKeys: String, CodingKey {
        case fee, auto, notify
        case minGain = "min_gain"
        case keepValue = "keep_value"
        case readerURL = "reader_url"
        case readerModel = "reader_model"
        case graderURL = "grader_url"
    }

    public init(
        fee: Double,
        minGain: Double,
        keepValue: Double,
        auto: Bool,
        notify: Bool,
        readerURL: String = "",
        readerModel: String = "",
        graderURL: String = ""
    ) {
        self.graderURL = graderURL
        self.fee = fee
        self.minGain = minGain
        self.keepValue = keepValue
        self.auto = auto
        self.notify = notify
        self.readerURL = readerURL
        self.readerModel = readerModel
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        fee = (try? c.decode(Double.self, forKey: .fee)) ?? 25.0
        minGain = (try? c.decode(Double.self, forKey: .minGain)) ?? 50.0
        keepValue = (try? c.decode(Double.self, forKey: .keepValue)) ?? 5.0
        auto = (try? c.decode(Bool.self, forKey: .auto)) ?? true
        notify = (try? c.decode(Bool.self, forKey: .notify)) ?? true
        readerURL = c.decodeFlexibleString(.readerURL)
        readerModel = c.decodeFlexibleString(.readerModel)
        graderURL = c.decodeFlexibleString(.graderURL)
    }
}

public struct ServerDefaults: Codable, Sendable, Equatable {
    public var resolution: Int
    // What the server was started with: the addresses and model names that stand until the
    // library's settings name others. "" from a server that does not say.
    public var readerURL: String
    public var readerModel: String
    public var graderURL: String
    public var graderModel: String

    public static let defaults = ServerDefaults(resolution: 300)

    enum CodingKeys: String, CodingKey {
        case resolution
        case readerURL = "url"
        case readerModel = "model"
        case graderURL = "grader_url"
        case graderModel = "grader_model"
    }

    public init(
        resolution: Int,
        readerURL: String = "",
        readerModel: String = "",
        graderURL: String = "",
        graderModel: String = ""
    ) {
        self.resolution = resolution
        self.readerURL = readerURL
        self.readerModel = readerModel
        self.graderURL = graderURL
        self.graderModel = graderModel
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        resolution = c.decodeFlexibleInt(.resolution) ?? 300
        readerURL = c.decodeFlexibleString(.readerURL)
        readerModel = c.decodeFlexibleString(.readerModel)
        graderURL = c.decodeFlexibleString(.graderURL)
        graderModel = c.decodeFlexibleString(.graderModel)
    }
}

public struct PriceDbStats: Codable, Sendable, Equatable {
    public var sets: Int
    public var guideRows: Int
    public var checklistRows: Int
    public var psa8Rows: Int
    public var hasToken: Bool
    public var lastImport: String

    public static let empty = PriceDbStats(
        sets: 0,
        guideRows: 0,
        checklistRows: 0,
        psa8Rows: 0,
        hasToken: false,
        lastImport: ""
    )

    enum CodingKeys: String, CodingKey {
        case sets
        case guideRows = "guide_rows"
        case checklistRows = "checklist_rows"
        case psa8Rows = "psa8_rows"
        case hasToken = "has_token"
        case lastImport = "last_import"
    }

    public init(sets: Int, guideRows: Int, checklistRows: Int, psa8Rows: Int, hasToken: Bool, lastImport: String) {
        self.sets = sets
        self.guideRows = guideRows
        self.checklistRows = checklistRows
        self.psa8Rows = psa8Rows
        self.hasToken = hasToken
        self.lastImport = lastImport
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        sets = c.decodeFlexibleInt(.sets) ?? 0
        guideRows = c.decodeFlexibleInt(.guideRows) ?? 0
        checklistRows = c.decodeFlexibleInt(.checklistRows) ?? 0
        psa8Rows = c.decodeFlexibleInt(.psa8Rows) ?? 0
        hasToken = (try? c.decode(Bool.self, forKey: .hasToken)) ?? false
        lastImport = c.decodeFlexibleString(.lastImport)
    }
}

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
        case startedAt = "started_at"
        case finishedAt = "finished_at"
    }

    public var isRunning: Bool { state == "running" }
    public var isFailed: Bool { state == "failed" }
    public var isDone: Bool { state == "done" }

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
        lane = c.decodeFlexibleString(.lane)
        kind = c.decodeFlexibleString(.kind)
        automatic = c.decodeFlexibleBool(.automatic, default: false)
        step = c.decodeFlexibleString(.step)
        done = c.decodeFlexibleInt(.done) ?? 0
        total = c.decodeFlexibleInt(.total) ?? 0
        startedAt = c.decodeFlexibleString(.startedAt)
        finishedAt = c.decodeFlexibleString(.finishedAt)
    }
}

// MARK: - Lanes & the Cards That Wait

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
    public var scan: JobStatus?
    public var work: JobStatus?

    public init(scan: JobStatus? = nil, work: JobStatus? = nil) {
        self.scan = scan
        self.work = work
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        scan = try? c.decodeIfPresent(JobStatus.self, forKey: .scan)
        work = try? c.decodeIfPresent(JobStatus.self, forKey: .work)
    }

    public subscript(lane: JobLane) -> JobStatus? {
        get { lane == .scan ? scan : work }
        set {
            if lane == .scan { scan = newValue } else { work = newValue }
        }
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

public struct ScannerInfo: Codable, Sendable, Equatable, Identifiable {
    public var id: String { device }
    public var device: String
    public var label: String
    public var preferred: Bool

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

public struct FailedScan: Codable, Sendable, Equatable, Identifiable {
    public var id: String { name }
    public var name: String
    public var pages: Int
    public var batch: String
    public var dpi: Int?

    public init(name: String, pages: Int, batch: String = "", dpi: Int? = nil) {
        self.name = name
        self.pages = pages
        self.batch = batch
        self.dpi = dpi
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        name = c.decodeFlexibleString(.name)
        pages = c.decodeFlexibleInt(.pages) ?? 0
        batch = c.decodeFlexibleString(.batch)
        dpi = c.decodeFlexibleInt(.dpi)
    }
}

public struct PingInfo: Codable, Sendable, Equatable {
    public var ok: Bool
    public var app: String
    public var version: Int
    public var libraryName: String
    public var library: String
    public var host: String
    public var cards: Int
    public var scanner: Bool
    public var authRequired: Bool

    enum CodingKeys: String, CodingKey {
        case ok, app, version, library, host, cards, scanner
        case libraryName = "library_name"
        case authRequired = "auth_required"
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
        library = c.decodeFlexibleString(.library)
        host = c.decodeFlexibleString(.host)
        cards = c.decodeFlexibleInt(.cards) ?? 0
        scanner = (try? c.decode(Bool.self, forKey: .scanner)) ?? false
        authRequired = (try? c.decode(Bool.self, forKey: .authRequired)) ?? false
    }
}

public struct MissingCard: Codable, Sendable, Equatable, Identifiable {
    public var id: String { "\(cardNumber)-\(player)" }
    public var cardNumber: String
    public var player: String

    enum CodingKeys: String, CodingKey {
        case player
        case cardNumber = "card_number"
    }

    public init(cardNumber: String, player: String) {
        self.cardNumber = cardNumber
        self.player = player
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        cardNumber = c.decodeFlexibleString(.cardNumber)
        player = c.decodeFlexibleString(.player)
    }
}

public struct SetInventory: Codable, Sendable, Equatable, Identifiable {
    public var id: String { "\(year)|\(brand.uppercased())" }
    public var year: String
    public var brand: String
    public var cardsCount: Int?
    public var have: Int
    public var copies: Int
    public var value: Double
    public var doubles: [String: Int]
    public var unknown: [String]
    public var missing: [MissingCard]

    public var displayTitle: String {
        SetInventory.title(year: year, brand: brand)
    }

    /// A set as it is named: its year and its maker ("1975 Topps Mini").
    public static func title(year: String, brand: String) -> String {
        let titled = brand.lowercased().split(separator: " ").map { part in
            part.split(separator: "-").map { sub in
                sub.prefix(1).uppercased() + sub.dropFirst()
            }.joined(separator: "-")
        }.joined(separator: " ")
        return "\(year) \(titled)".trimmingCharacters(in: .whitespaces)
    }

    public var extraCopiesCount: Int {
        doubles.values.reduce(0) { $0 + max(0, $1 - 1) }
    }

    public var completionFraction: Double {
        guard let total = cardsCount, total > 0 else { return 0 }
        return min(1.0, Double(have) / Double(total))
    }

    enum CodingKeys: String, CodingKey {
        case year, brand, have, copies, value, doubles, unknown, missing
        case cardsCount = "cards"
    }

    public init(
        year: String,
        brand: String,
        cardsCount: Int?,
        have: Int,
        copies: Int,
        value: Double,
        doubles: [String: Int],
        unknown: [String],
        missing: [MissingCard]
    ) {
        self.year = year
        self.brand = brand
        self.cardsCount = cardsCount
        self.have = have
        self.copies = copies
        self.value = value
        self.doubles = doubles
        self.unknown = unknown
        self.missing = missing
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        year = c.decodeFlexibleString(.year)
        brand = c.decodeFlexibleString(.brand)
        cardsCount = c.decodeFlexibleInt(.cardsCount)
        have = c.decodeFlexibleInt(.have) ?? 0
        copies = c.decodeFlexibleInt(.copies) ?? 0
        value = (try? c.decode(Double.self, forKey: .value)) ?? 0.0
        doubles = (try? c.decode([String: Int].self, forKey: .doubles)) ?? [:]
        unknown = (try? c.decode([String].self, forKey: .unknown)) ?? []
        missing = (try? c.decode([MissingCard].self, forKey: .missing)) ?? []
    }
}

public struct Card: Codable, Sendable, Equatable, Identifiable {
    public var id: String { cardId }

    public var cardId: String
    public var batch: String
    public var position: Int
    public var frontFile: String
    public var backFile: String
    public var dpi: String
    public var status: String
    public var note: String
    public var scannedAt: String
    public var sides: String
    public var sameAs: String
    public var duplicate: String
    public var secondLook: String
    public var cardSize: String

    // Identity
    public var cardCode: String
    public var year: String
    public var brand: String
    public var cardNumber: String
    public var player: String
    public var team: String
    public var playerPosition: String
    public var identifyNote: String
    public var readBy: String
    public var alert: String

    // Condition & centring
    public var centeringLeftRight: String
    public var centeringTopBottom: String
    public var centeringWorst: String
    public var conditionGrade: String
    public var conditionNote: String
    public var cornerWear: String
    public var borderMarks: String
    public var scanGrade: String

    // Pricing
    public var priceUngraded: String
    public var pricePsa6: String
    public var pricePsa7: String
    public var pricePsa8: String
    public var pricePsa9: String
    public var pricePsa10: String
    public var priceDearest: String
    public var priceProduct: String
    public var priceNote: String
    public var pricedAt: String

    // User fields
    public var ownGrade: String
    public var value: String
    public var rarity: String
    public var category: String
    public var keptApart: String
    public var triage: String

    // Computed server fields
    public var judgedGrade: String
    public var judgedPrice: String
    public var centringGrade: String
    public var longGrade: String
    public var longPrice: String
    public var setAside: String
    public var loadPlace: Int?
    public var loadSize: Int?

    // What the server says about reading and grading the card. Money is a string with two
    // decimals, "" when there is none. All of it is empty or false from a server that does
    // not send it yet.
    public var unread: Bool
    public var needsLook: Bool
    public var worth: String
    public var gradingGain: String
    public var worthGrading: Bool
    public var longGain: String
    public var longShot: Bool
    public var gradingNote: String
    public var cornersSeen: String
    public var closerLook: String
    public var ladder: [LadderRow]

    // What the AI grader makes of the card, from its scans. All of it is empty from a server
    // without an AI grader, and for a card that it has not graded.
    /// The PSA grade that it holds most likely, "1" to "10"; "" when the card is not graded.
    public var aiGrade: String
    /// The grade that it expects on average, to two decimals ("7.60").
    public var aiExpected: String
    public var aiModel: String
    /// How likely it holds each grade, by the grade ("1" to "10"); empty when the card is not graded.
    public var aiProbMap: [String: Double]
    /// What sending the card in comes to by those likelihoods; `nil` without prices for graded cards.
    public var aiEV: AIGradeValue?

    enum CodingKeys: String, CodingKey {
        case batch, position, dpi, status, note, sides, duplicate, year, brand, player, team, alert
        case value, rarity, category, triage, unread, worth, ladder
        case aiGrade = "ai_grade"
        case aiExpected = "ai_expected"
        case aiModel = "ai_model"
        case aiProbMap = "ai_prob_map"
        case aiEV = "ai_ev"
        case cardId = "card_id"
        case frontFile = "front_file"
        case backFile = "back_file"
        case scannedAt = "scanned_at"
        case sameAs = "same_as"
        case secondLook = "second_look"
        case cardSize = "card_size"
        case cardCode = "card_code"
        case cardNumber = "card_number"
        case playerPosition = "player_position"
        case identifyNote = "identify_note"
        case readBy = "read_by"
        case centeringLeftRight = "centering_left_right"
        case centeringTopBottom = "centering_top_bottom"
        case centeringWorst = "centering_worst"
        case conditionGrade = "condition_grade"
        case conditionNote = "condition_note"
        case cornerWear = "corner_wear"
        case borderMarks = "border_marks"
        case scanGrade = "scan_grade"
        case priceUngraded = "price_ungraded"
        case pricePsa6 = "price_psa6"
        case pricePsa7 = "price_psa7"
        case pricePsa8 = "price_psa8"
        case pricePsa9 = "price_psa9"
        case pricePsa10 = "price_psa10"
        case priceDearest = "price_dearest"
        case priceProduct = "price_product"
        case priceNote = "price_note"
        case pricedAt = "priced_at"
        case ownGrade = "own_grade"
        case keptApart = "kept_apart"
        case judgedGrade = "judged_grade"
        case judgedPrice = "judged_price"
        case centringGrade = "centring_grade"
        case longGrade = "long_grade"
        case longPrice = "long_price"
        case setAside = "set_aside"
        case loadPlace = "load_place"
        case loadSize = "load_size"
        case needsLook = "needs_look"
        case gradingGain = "grading_gain"
        case worthGrading = "worth_grading"
        case longGain = "long_gain"
        case longShot = "long_shot"
        case gradingNote = "grading_note"
        case cornersSeen = "corners_seen"
        case closerLook = "closer_look"
    }

    public init(
        cardId: String,
        batch: String = "",
        position: Int = 0,
        frontFile: String = "",
        backFile: String = "",
        dpi: String = "",
        status: String = "ok",
        note: String = "",
        scannedAt: String = "",
        sides: String = "",
        sameAs: String = "",
        duplicate: String = "",
        secondLook: String = "",
        cardSize: String = "",
        cardCode: String = "",
        year: String = "",
        brand: String = "",
        cardNumber: String = "",
        player: String = "",
        team: String = "",
        playerPosition: String = "",
        identifyNote: String = "",
        readBy: String = "",
        alert: String = "",
        centeringLeftRight: String = "",
        centeringTopBottom: String = "",
        centeringWorst: String = "",
        conditionGrade: String = "",
        conditionNote: String = "",
        cornerWear: String = "",
        borderMarks: String = "",
        scanGrade: String = "",
        priceUngraded: String = "",
        pricePsa6: String = "",
        pricePsa7: String = "",
        pricePsa8: String = "",
        pricePsa9: String = "",
        pricePsa10: String = "",
        priceDearest: String = "",
        priceProduct: String = "",
        priceNote: String = "",
        pricedAt: String = "",
        ownGrade: String = "",
        value: String = "",
        rarity: String = "",
        category: String = "",
        keptApart: String = "",
        triage: String = "",
        judgedGrade: String = "",
        judgedPrice: String = "",
        centringGrade: String = "",
        longGrade: String = "",
        longPrice: String = "",
        setAside: String = "",
        loadPlace: Int? = nil,
        loadSize: Int? = nil,
        unread: Bool = false,
        needsLook: Bool = false,
        worth: String = "",
        gradingGain: String = "",
        worthGrading: Bool = false,
        longGain: String = "",
        longShot: Bool = false,
        gradingNote: String = "",
        cornersSeen: String = "",
        closerLook: String = "",
        ladder: [LadderRow] = [],
        aiGrade: String = "",
        aiExpected: String = "",
        aiModel: String = "",
        aiProbMap: [String: Double] = [:],
        aiEV: AIGradeValue? = nil
    ) {
        self.aiGrade = aiGrade
        self.aiExpected = aiExpected
        self.aiModel = aiModel
        self.aiProbMap = aiProbMap
        self.aiEV = aiEV
        self.cardId = cardId
        self.batch = batch
        self.position = position
        self.frontFile = frontFile
        self.backFile = backFile
        self.dpi = dpi
        self.status = status
        self.note = note
        self.scannedAt = scannedAt
        self.sides = sides
        self.sameAs = sameAs
        self.duplicate = duplicate
        self.secondLook = secondLook
        self.cardSize = cardSize
        self.cardCode = cardCode
        self.year = year
        self.brand = brand
        self.cardNumber = cardNumber
        self.player = player
        self.team = team
        self.playerPosition = playerPosition
        self.identifyNote = identifyNote
        self.readBy = readBy
        self.alert = alert
        self.centeringLeftRight = centeringLeftRight
        self.centeringTopBottom = centeringTopBottom
        self.centeringWorst = centeringWorst
        self.conditionGrade = conditionGrade
        self.conditionNote = conditionNote
        self.cornerWear = cornerWear
        self.borderMarks = borderMarks
        self.scanGrade = scanGrade
        self.priceUngraded = priceUngraded
        self.pricePsa6 = pricePsa6
        self.pricePsa7 = pricePsa7
        self.pricePsa8 = pricePsa8
        self.pricePsa9 = pricePsa9
        self.pricePsa10 = pricePsa10
        self.priceDearest = priceDearest
        self.priceProduct = priceProduct
        self.priceNote = priceNote
        self.pricedAt = pricedAt
        self.ownGrade = ownGrade
        self.value = value
        self.rarity = rarity
        self.category = category
        self.keptApart = keptApart
        self.triage = triage
        self.judgedGrade = judgedGrade
        self.judgedPrice = judgedPrice
        self.centringGrade = centringGrade
        self.longGrade = longGrade
        self.longPrice = longPrice
        self.setAside = setAside
        self.loadPlace = loadPlace
        self.loadSize = loadSize
        self.unread = unread
        self.needsLook = needsLook
        self.worth = worth
        self.gradingGain = gradingGain
        self.worthGrading = worthGrading
        self.longGain = longGain
        self.longShot = longShot
        self.gradingNote = gradingNote
        self.cornersSeen = cornersSeen
        self.closerLook = closerLook
        self.ladder = ladder
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        cardId = c.decodeFlexibleString(.cardId)
        batch = c.decodeFlexibleString(.batch)
        position = c.decodeFlexibleInt(.position) ?? 0
        frontFile = c.decodeFlexibleString(.frontFile)
        backFile = c.decodeFlexibleString(.backFile)
        dpi = c.decodeFlexibleString(.dpi)
        status = c.decodeFlexibleString(.status, default: "ok")
        note = c.decodeFlexibleString(.note)
        scannedAt = c.decodeFlexibleString(.scannedAt)
        sides = c.decodeFlexibleString(.sides)
        sameAs = c.decodeFlexibleString(.sameAs)
        duplicate = c.decodeFlexibleString(.duplicate)
        secondLook = c.decodeFlexibleString(.secondLook)
        cardSize = c.decodeFlexibleString(.cardSize)
        cardCode = c.decodeFlexibleString(.cardCode)
        year = c.decodeFlexibleString(.year)
        brand = c.decodeFlexibleString(.brand)
        cardNumber = c.decodeFlexibleString(.cardNumber)
        player = c.decodeFlexibleString(.player)
        team = c.decodeFlexibleString(.team)
        playerPosition = c.decodeFlexibleString(.playerPosition)
        identifyNote = c.decodeFlexibleString(.identifyNote)
        readBy = c.decodeFlexibleString(.readBy)
        alert = c.decodeFlexibleString(.alert)
        centeringLeftRight = c.decodeFlexibleString(.centeringLeftRight)
        centeringTopBottom = c.decodeFlexibleString(.centeringTopBottom)
        centeringWorst = c.decodeFlexibleString(.centeringWorst)
        conditionGrade = c.decodeFlexibleString(.conditionGrade)
        conditionNote = c.decodeFlexibleString(.conditionNote)
        cornerWear = c.decodeFlexibleString(.cornerWear)
        borderMarks = c.decodeFlexibleString(.borderMarks)
        scanGrade = c.decodeFlexibleString(.scanGrade)
        priceUngraded = c.decodeFlexibleString(.priceUngraded)
        pricePsa6 = c.decodeFlexibleString(.pricePsa6)
        pricePsa7 = c.decodeFlexibleString(.pricePsa7)
        pricePsa8 = c.decodeFlexibleString(.pricePsa8)
        pricePsa9 = c.decodeFlexibleString(.pricePsa9)
        pricePsa10 = c.decodeFlexibleString(.pricePsa10)
        priceDearest = c.decodeFlexibleString(.priceDearest)
        priceProduct = c.decodeFlexibleString(.priceProduct)
        priceNote = c.decodeFlexibleString(.priceNote)
        pricedAt = c.decodeFlexibleString(.pricedAt)
        ownGrade = c.decodeFlexibleString(.ownGrade)
        value = c.decodeFlexibleString(.value)
        rarity = c.decodeFlexibleString(.rarity)
        category = c.decodeFlexibleString(.category)
        keptApart = c.decodeFlexibleString(.keptApart)
        triage = c.decodeFlexibleString(.triage)
        judgedGrade = c.decodeFlexibleString(.judgedGrade)
        judgedPrice = c.decodeFlexibleString(.judgedPrice)
        centringGrade = c.decodeFlexibleString(.centringGrade)
        longGrade = c.decodeFlexibleString(.longGrade)
        longPrice = c.decodeFlexibleString(.longPrice)
        setAside = c.decodeFlexibleString(.setAside)
        loadPlace = c.decodeFlexibleInt(.loadPlace)
        loadSize = c.decodeFlexibleInt(.loadSize)
        unread = c.decodeFlexibleBool(.unread, default: false)
        needsLook = c.decodeFlexibleBool(.needsLook, default: false)
        worth = c.decodeFlexibleString(.worth)
        gradingGain = c.decodeFlexibleString(.gradingGain)
        worthGrading = c.decodeFlexibleBool(.worthGrading, default: false)
        longGain = c.decodeFlexibleString(.longGain)
        longShot = c.decodeFlexibleBool(.longShot, default: false)
        gradingNote = c.decodeFlexibleString(.gradingNote)
        cornersSeen = c.decodeFlexibleString(.cornersSeen)
        closerLook = c.decodeFlexibleString(.closerLook)
        ladder = (try? c.decode([LadderRow].self, forKey: .ladder)) ?? []
        aiGrade = c.decodeFlexibleString(.aiGrade)
        aiExpected = c.decodeFlexibleString(.aiExpected)
        aiModel = c.decodeFlexibleString(.aiModel)
        aiProbMap = (try? c.decode([String: Double].self, forKey: .aiProbMap)) ?? [:]
        aiEV = try? c.decodeIfPresent(AIGradeValue.self, forKey: .aiEV)
    }
}

/// What sending a card in for grading comes to by the AI grader's likelihoods, as the server works it out (dollars).
public struct AIGradeValue: Codable, Sendable, Equatable {
    /// What the graded card sells for on average over the grades it may get.
    public var expectedValue: Double
    /// That, less the fee and what the card sells for as it is.
    public var expectedNet: Double
    public var rawValue: Double
    public var fee: Double
    /// How likely a grade is in which grading pays (0 to 1).
    public var pProfitable: Double
    public var p8Plus: Double
    public var p9Plus: Double
    /// How much of the likelihood falls on grades that there is a price for.
    public var pCovered: Double

    enum CodingKeys: String, CodingKey {
        case fee
        case expectedValue = "expected_value"
        case expectedNet = "expected_net"
        case rawValue = "raw_value"
        case pProfitable = "p_profitable"
        case p8Plus = "p_8_plus"
        case p9Plus = "p_9_plus"
        case pCovered = "p_covered"
    }

    public init(
        expectedValue: Double = 0,
        expectedNet: Double = 0,
        rawValue: Double = 0,
        fee: Double = 0,
        pProfitable: Double = 0,
        p8Plus: Double = 0,
        p9Plus: Double = 0,
        pCovered: Double = 0
    ) {
        self.expectedValue = expectedValue
        self.expectedNet = expectedNet
        self.rawValue = rawValue
        self.fee = fee
        self.pProfitable = pProfitable
        self.p8Plus = p8Plus
        self.p9Plus = p9Plus
        self.pCovered = pCovered
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        expectedValue = c.decodeFlexibleDouble(.expectedValue) ?? 0
        expectedNet = c.decodeFlexibleDouble(.expectedNet) ?? 0
        rawValue = c.decodeFlexibleDouble(.rawValue) ?? 0
        fee = c.decodeFlexibleDouble(.fee) ?? 0
        pProfitable = c.decodeFlexibleDouble(.pProfitable) ?? 0
        p8Plus = c.decodeFlexibleDouble(.p8Plus) ?? 0
        p9Plus = c.decodeFlexibleDouble(.p9Plus) ?? 0
        pCovered = c.decodeFlexibleDouble(.pCovered) ?? 0
    }
}

/// One row of a card's price ladder, in the order the server sends them.
public struct LadderRow: Codable, Sendable, Equatable, Identifiable {
    /// "raw", or a PSA grade from "6" to "10".
    public var grade: String
    public var price: String
    /// What the grade earns after the fee; "" for the raw row or when there is no price.
    public var net: String
    /// "judged" for the grade the card is judged by, "long" for one grade higher, else "".
    public var mark: String
    /// The scans rule this grade out.
    public var ruledOut: Bool

    public var id: String { grade }
    public var isRaw: Bool { grade.lowercased() == "raw" }
    public var isJudged: Bool { mark == "judged" }
    public var isLong: Bool { mark == "long" }
    public var label: String { isRaw ? "Raw" : "PSA \(grade)" }

    enum CodingKeys: String, CodingKey {
        case grade, price, net, mark
        case ruledOut = "ruled_out"
    }

    public init(grade: String, price: String = "", net: String = "", mark: String = "", ruledOut: Bool = false) {
        self.grade = grade
        self.price = price
        self.net = net
        self.mark = mark
        self.ruledOut = ruledOut
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        grade = c.decodeFlexibleString(.grade)
        price = c.decodeFlexibleString(.price)
        net = c.decodeFlexibleString(.net)
        mark = c.decodeFlexibleString(.mark)
        ruledOut = c.decodeFlexibleBool(.ruledOut, default: false)
    }
}

// MARK: - Triage & Inspection Models

public enum TriageStatus: String, CaseIterable, Identifiable, Sendable {
    case none = ""
    case evaluate = "evaluate"
    case submit = "submit"
    case pass = "pass"

    public var id: String { rawValue }

    public var label: String {
        switch self {
        case .none: "None"
        case .evaluate: "Evaluate"
        case .submit: "PSA Submit"
        case .pass: "Pass"
        }
    }

    public var shortLabel: String {
        switch self {
        case .none: "None"
        case .evaluate: "Evaluate"
        case .submit: "Submit"
        case .pass: "Pass"
        }
    }

    public var systemImage: String {
        switch self {
        case .none: "circle.dashed"
        case .evaluate: "magnifyingglass"
        case .submit: "checkmark.seal.fill"
        case .pass: "xmark.circle"
        }
    }
}

public enum CornerPosition: String, CaseIterable, Identifiable, Sendable {
    case tl
    case tr
    case bl
    case br

    public var id: String { rawValue }

    public var label: String {
        switch self {
        case .tl: "Top Left"
        case .tr: "Top Right"
        case .bl: "Bottom Left"
        case .br: "Bottom Right"
        }
    }

    public var shortLabel: String {
        switch self {
        case .tl: "TL"
        case .tr: "TR"
        case .bl: "BL"
        case .br: "BR"
        }
    }
}

public struct CardInspectGeometry: Codable, Sendable, Equatable {
    public var measured: Bool
    public var width: Int
    public var height: Int
    public var left: Int
    public var right: Int
    public var top: Int
    public var bottom: Int
    public var leftRatio: Double
    public var topRatio: Double
    public var method: String
    public var confidence: Double

    public var methodDisplayLabel: String? {
        switch method.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() {
        case "universal_frame": return "Universal Frame"
        case "reference_aligned": return "Reference Aligned"
        case "classic": return "Classic Border"
        case "": return nil
        default: return method.replacingOccurrences(of: "_", with: " ").capitalized
        }
    }

    enum CodingKeys: String, CodingKey {
        case measured, width, height, left, right, top, bottom, method, confidence
        case leftRatio = "left_ratio"
        case topRatio = "top_ratio"
    }

    public init(
        measured: Bool = false,
        width: Int = 0,
        height: Int = 0,
        left: Int = 0,
        right: Int = 0,
        top: Int = 0,
        bottom: Int = 0,
        leftRatio: Double = 0,
        topRatio: Double = 0,
        method: String = "",
        confidence: Double = 1.0
    ) {
        self.measured = measured
        self.width = width
        self.height = height
        self.left = left
        self.right = right
        self.top = top
        self.bottom = bottom
        self.leftRatio = leftRatio
        self.topRatio = topRatio
        self.method = method
        self.confidence = confidence
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        measured = c.decodeFlexibleBool(.measured, default: false)
        width = c.decodeFlexibleInt(.width) ?? 0
        height = c.decodeFlexibleInt(.height) ?? 0
        left = c.decodeFlexibleInt(.left) ?? 0
        right = c.decodeFlexibleInt(.right) ?? 0
        top = c.decodeFlexibleInt(.top) ?? 0
        bottom = c.decodeFlexibleInt(.bottom) ?? 0
        leftRatio = c.decodeFlexibleDouble(.leftRatio) ?? 0
        topRatio = c.decodeFlexibleDouble(.topRatio) ?? 0
        method = c.decodeFlexibleString(.method)
        confidence = c.decodeFlexibleDouble(.confidence) ?? 1.0
    }
}

// MARK: - Upload Payload

public struct CardUploadItem: Encodable, Sendable {
    public var front: String
    public var back: String?

    public init(frontJPEG: Data, backJPEG: Data? = nil) {
        self.front = frontJPEG.base64EncodedString()
        self.back = backJPEG?.base64EncodedString()
    }
}
