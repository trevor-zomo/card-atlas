import Foundation

// MARK: - Flexible JSON Decoding Helpers

/// Decodes values that may arrive from `cards.csv` / JSON as either a String, Int, Double, or null.
extension KeyedDecodingContainer {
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

// MARK: - Core Library State & Settings Models

public struct AppState: Codable, Sendable, Equatable {
    public var library: String
    public var cards: [Card]
    public var settings: LibrarySettings {
        didSet {
            if settings.fee != oldValue.fee || settings.minGain != oldValue.minGain {
                applyPriceSettings()
            }
        }
    }

    mutating func applyPriceSettings() {
        for i in cards.indices { cards[i].applyPriceSettings(settings) }
    }
    public var sets: [SetInventory]
    public var priceDb: PriceDbStats
    /// The one job of a server from before the lanes (see `jobs`). A newer server still sends it,
    /// for the apps that know of one job only: nothing here goes by it when `jobs` is there.
    public var job: JobStatus?
    public var scanner: Bool
    public var failedScans: [FailedScan]
    public var setAsideScans: [SetAsideScan] = []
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
    public var staleByBatch: [String: Int] = [:]

    public func olderMeasurementCount(batch: String) -> Int {
        batch.isEmpty ? staleMeasurements : staleByBatch[batch, default: 0]
    }

    /// Nil for a snapshot from an older library without a Rescan Center.
    public var rescanCenter: [RescanItem]?
    public var guidedRescans = false
    public var rescanSession: RescanSession?
    public var identityQueue: IdentityQueue?
    public var macReaderOnly: Bool?
    public var home: LibraryHome?
    public var recentActivity: LibraryActivity?
    public var scanRepairs: [RepairItem]?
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
        case setAsideScans = "set_aside_scans"
        case staleMeasurements = "stale_measurements", staleByBatch = "stale_by_batch"
        case rescanCenter = "rescan_center"
        case guidedRescans = "guided_rescans", rescanSession = "rescan_session", identityQueue = "identity_queue"
        case macReaderOnly = "mac_reader_only"
        case home, recentActivity = "activity", scanRepairs = "scan_repairs"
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
        applyPriceSettings()
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        guard try captureSucceeded(decoder) else { throw APIError.decodeError("Unconfirmed library state.") }
        library = (try? c.decode(String.self, forKey: .library)) ?? ""
        cards = (try? c.decode([Card].self, forKey: .cards)) ?? []
        settings = (try? c.decode(LibrarySettings.self, forKey: .settings)) ?? .defaults
        sets = (try? c.decode([SetInventory].self, forKey: .sets)) ?? []
        priceDb = (try? c.decode(PriceDbStats.self, forKey: .priceDb)) ?? .empty
        job = try? c.decodeIfPresent(JobStatus.self, forKey: .job)
        scanner = (try? c.decode(Bool.self, forKey: .scanner)) ?? false
        failedScans = (try? c.decode([FailedScan].self, forKey: .failedScans)) ?? []
        setAsideScans = (try? c.decode([SetAsideScan].self, forKey: .setAsideScans)) ?? []
        defaults = (try? c.decode(ServerDefaults.self, forKey: .defaults)) ?? .defaults
        reader = try? c.decodeIfPresent(ReaderStatus.self, forKey: .reader)
        grader = try? c.decodeIfPresent(GraderStatus.self, forKey: .grader)
        jobs = try c.decodeIfPresent(LaneJobs.self, forKey: .jobs)
        queue = try? c.decodeIfPresent(QueueStatus.self, forKey: .queue)
        totals = try? c.decodeIfPresent(LibraryTotals.self, forKey: .totals)
        submission = try? c.decodeIfPresent(SubmissionTotals.self, forKey: .submission)
        staleMeasurements = c.decodeFlexibleInt(.staleMeasurements) ?? 0
        staleByBatch = try c.decodeIfPresent([String: Int].self, forKey: .staleByBatch) ?? [:]
        rescanCenter = try c.decodeIfPresent([RescanItem].self, forKey: .rescanCenter)
        guidedRescans = c.decodeFlexibleBool(.guidedRescans, default: c.contains(.rescanSession))
        rescanSession = try c.decodeIfPresent(RescanSession.self, forKey: .rescanSession)
        identityQueue = try c.decodeIfPresent(IdentityQueue.self, forKey: .identityQueue)
        macReaderOnly = try c.decodeIfPresent(Bool.self, forKey: .macReaderOnly)
        home = try c.decodeIfPresent(LibraryHome.self, forKey: .home)
        recentActivity = try c.decodeIfPresent(LibraryActivity.self, forKey: .recentActivity)
        scanRepairs = try c.decodeIfPresent([RepairItem].self, forKey: .scanRepairs)
        guideVersion = c.decodeFlexibleString(.guideVersion)
        applyPriceSettings()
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
        fee = c.contains(.fee) ? (c.decodeFlexibleDouble(.fee).flatMap { $0.isFinite ? $0 : nil } ?? -1) : 25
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

// MARK: - Card Model

/// Computed by the server from the measured faces and the optional AI distribution.
public struct GradeReview: Codable, Sendable, Equatable {
    public let level: String
    public let prediction: Int?
    public let ceiling: Int?
    /// An explicitly validated bound on visible wear. Never an estimate or an input to pricing.
    public let evidenceLimit: Int?
    public let withinOne: Double?
    public let limiter: String
    public let warnings: [String]
    public let action: String
    public let advice: String
    public let edgeStatus: String
    public let edgeCeilings: [Int?]
    public let conflict: Bool
    public let frontCorners: Int?
    public let backCorners: Int?
    public let dpi: Double?
    public let explanation: GradeExplanation?
    /// Missing on older servers. A present value must be a JSON boolean to release the hold.
    public let aiPaused: Bool?

    enum CodingKeys: String, CodingKey {
        case level, prediction, ceiling, limiter, warnings, action, advice, conflict, dpi, explanation
        case aiPaused = "ai_paused"
        case evidenceLimit = "evidence_limit"
        case withinOne = "within_one"
        case edgeStatus = "edge_status"
        case edgeCeilings = "edge_ceilings"
        case frontCorners = "front_corners"
        case backCorners = "back_corners"
    }

    public init(from decoder: Decoder) throws {
        // A malformed optional explanation must never discard the hold or a pair dispute.
        let c = try? decoder.container(keyedBy: CodingKeys.self)
        aiPaused = c?.contains(.aiPaused) == false ? nil : ((try? c?.decode(Bool.self, forKey: .aiPaused)) ?? true)
        action = (try? c?.decode(String.self, forKey: .action)) ?? "inspect"
        level = (try? c?.decode(String.self, forKey: .level)) ?? "unrated"
        prediction = try? c?.decode(Int.self, forKey: .prediction)
        ceiling = try? c?.decode(Int.self, forKey: .ceiling)
        let evidence = try? c?.decode(Int.self, forKey: .evidenceLimit)
        if let evidence, (1...9).contains(evidence), evidence == ceiling,
           (try? c?.decode(Bool.self, forKey: .aiPaused)) == true,
           (try? c?.decode(Bool.self, forKey: .conflict)) == false,
           let step = try? c?.decode(String.self, forKey: .action), ["rescan", "inspect", "optional"].contains(step) {
            evidenceLimit = evidence
        } else {
            evidenceLimit = nil
        }
        withinOne = try? c?.decode(Double.self, forKey: .withinOne)
        limiter = (try? c?.decode(String.self, forKey: .limiter)) ?? ""
        warnings = (try? c?.decode([String].self, forKey: .warnings)) ?? []
        advice = (try? c?.decode(String.self, forKey: .advice)) ?? ""
        edgeStatus = (try? c?.decode(String.self, forKey: .edgeStatus)) ?? "pending"
        edgeCeilings = (try? c?.decode([Int?].self, forKey: .edgeCeilings)) ?? []
        conflict = (try? c?.decode(Bool.self, forKey: .conflict)) ?? false
        frontCorners = try? c?.decode(Int.self, forKey: .frontCorners)
        backCorners = try? c?.decode(Int.self, forKey: .backCorners)
        dpi = try? c?.decode(Double.self, forKey: .dpi)
        explanation = try? c?.decode(GradeExplanation.self, forKey: .explanation)
    }
}

public struct Card: Codable, Sendable, Equatable, Identifiable {
    public var id: String { cardId }

    public var cardId: String
    public var editVersion: String?
    public var deviceReviewVersion: String?
    public var loadID: String?
    public var location: StorageLocation?
    public var imageRevision: String?
    public var activityID: String?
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
    /// Display-only file reuse clue. The suggested physical match stays independent.
    public var sameFilesAs: String?
    public var rescanBlocked: String?
    public var rescanTargetID: String?
    public var positionConflict: Bool?
    public var positionReview: PositionReview?
    public var sharedImage: Bool?
    public var pageDispute: Bool?
    public var sharedFaces: String?
    public var duplicate: String
    public var secondLook: String
    public var copyNumber = 0
    public var copyCount = 0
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
    public var edgeReview = ""
    public var cornerTipReview = ""
    public var scanGrade: String

    // Pricing
    public var priceUngraded: String
    public var pricePsa1: String
    public var pricePsa2: String
    public var pricePsa3: String
    public var pricePsa4: String
    public var pricePsa5: String
    public var pricePsa6: String
    public var pricePsa7: String
    public var pricePsa8: String
    public var pricePsa9: String
    public var pricePsa10: String
    public var priceDearest: String
    public var priceProduct: String
    public var priceNote: String
    public var priceBinding: String?
    // Extra evidence for a guide caption or a numbered publication credit.
    struct PriceAuthority: Codable, Sendable, Equatable {
        let role: String
        let fields: [String]
    }
    var priceAuthority: PriceAuthority?
    public var readWarning: String?
    // Supplied by the enclosing state. Never trust a cached card for the library's current fee.
    var currentFee: Int?
    var currentTarget: Int?
    /// Computed from the complete row before compact summaries omit individual evidence fields.
    public var priceUnconfirmed: Bool?
    public var submissionEligible: Bool?
    public var pricedAt: String

    // User fields
    public var ownGrade: String
    public var value: String
    public var rarity: String
    public var category: String
    public var miscut: String
    public var protection: String
    public var frontOriginal: String
    public var backOriginal: String
    public var isProtected: Bool { !protection.isEmpty }
    public var hasSharedImage: Bool {
        sharedImage == true || pageDispute == true || sharedFaces?.isEmpty == false
    }
    public var sharedImageNotice: String? {
        guard hasSharedImage else { return nil }
        let label = sharedFaces.flatMap { $0.isEmpty ? nil : $0 } ?? cardId
        if pageDispute == true {
            return "\(label) · An original image may belong to more than one pair. Compare both sides and check the original files."
        }
        return "\(label) · Restore separate images before confirming the identity or linking scans."
    }
    public var automaticGradingPaused: Bool { isProtected || hasCutFlag || hasPositionConflict }
    /// A review can pause predictions without changing the rules for handling the physical card.
    public var aiGradingPaused: Bool {
        automaticGradingPaused || hasGradingConflict || hasSharedImage || gradeReview?.action == "verify" || gradeReview?.aiPaused == true ||
            !edgeReview.isEmpty || !cornerTipReview.isEmpty || backingHeld ||
            hasMergedCornerSites || hasContradictoryScanEvidence
    }
    public var hasMergedCornerSites: Bool { mergedCornerSites?.isEmpty == false }
    public var hasUnverifiedCornerSites: Bool { unverifiedCornerSites?.isEmpty == false }
    public var canRequestAIGrade: Bool { !aiGradingPaused && !frontFile.isEmpty }
    public var canBatchAIGrade: Bool { canRequestAIGrade && !CardLogic.isRescan(self) }
    public var hasCutFlag: Bool { miscut == "review" || miscut == "marked" }
    public var keptApart: String
    public var triage: String
    public var specimenID: String?
    public var captureID: String?
    public var gradingStatus: String?
    /// Empty means the server checked the return. Older snapshots omit this field.
    public var gradingConflict: String?

    public var hasGradingConflict: Bool {
        gradingStatus == "conflict" || gradingConflict?.isEmpty == false
    }

    public var gradingIssue: String? {
        guard hasGradingConflict else { return nil }
        let description = gradingConflict?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        return description.isEmpty ? Self.checkSubmission : description
    }

    private static let checkSubmission = "Check the original submission in PSA history. The return is unverified for these scans."
    public var feederHold: String?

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
    public var backCornersSeen = ""
    var frontBacking, backBacking: String?
    public var backingSites: String?
    public var backingReview: String?
    public var backingConflicts: String?
    public var centeringConflict: String?
    var centeringInferred, centeringCropped: String?
    public var mergedCornerSites: String?
    public var unverifiedCornerSites: String?
    public var measurementHold: String?
    var repeatedMarginReview, backingClearanceReview, submissionEvidenceReview: String?
    var feedCutBeforeEdit, captureSource: String?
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
    public var gradeReview: GradeReview?
    public var reviewSummary: CardReviewSummary?

    enum CodingKeys: String, CodingKey {
        case batch, position, dpi, status, note, sides, duplicate, year, brand, player, team, alert
        case value, rarity, category, miscut, triage, unread, worth, ladder, protection
        case frontOriginal = "front_original"
        case backOriginal = "back_original"
        case aiGrade = "ai_grade"
        case specimenID = "specimen_id", captureID = "capture_id", gradingStatus = "grading_status"
        case gradingConflict = "grading_conflict"
        case feederHold = "feeder_hold"
        case gradeReview = "grade_review"
        case reviewSummary = "review_summary"
        case aiExpected = "ai_expected"
        case aiModel = "ai_model"
        case aiProbMap = "ai_prob_map"
        case aiEV = "ai_ev"
        case cardId = "card_id"
        case location, loadID = "load_id"
        case deviceReviewVersion = "device_review_version"
        case editVersion = "edit_version", imageRevision = "image_revision", activityID = "activity_id"
        case frontFile = "front_file"
        case backFile = "back_file"
        case scannedAt = "scanned_at"
        case sameAs = "same_as"
        case sameFilesAs = "same_files_as", rescanBlocked = "rescan_blocked"
        case rescanTargetID = "rescan_target"
        case positionConflict = "position_conflict", positionReview = "position_review"
        case sharedImage = "shared_image", pageDispute = "page_dispute", sharedFaces = "shared_faces"
        case secondLook = "second_look"
        case copyNumber = "copy_number", copyCount = "copy_count"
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
        case edgeReview = "edge_review"
        case cornerTipReview = "corner_tip_review"
        case scanGrade = "scan_grade"
        case priceUngraded = "price_ungraded"
        case pricePsa1 = "price_psa1"
        case pricePsa2 = "price_psa2"
        case pricePsa3 = "price_psa3"
        case pricePsa4 = "price_psa4"
        case pricePsa5 = "price_psa5"
        case pricePsa6 = "price_psa6"
        case pricePsa7 = "price_psa7"
        case pricePsa8 = "price_psa8"
        case pricePsa9 = "price_psa9"
        case pricePsa10 = "price_psa10"
        case priceDearest = "price_dearest"
        case priceProduct = "price_product"
        case priceNote = "price_note"
        case priceBinding = "price_binding", readWarning = "read_warning"
        case priceAuthority = "price_authority"
        case priceUnconfirmed = "price_unconfirmed", submissionEligible = "submission_eligible"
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
        case cornersSeen = "corners_seen", backCornersSeen = "back_corners_seen"
        case frontBacking = "front_backing", backBacking = "back_backing"
        case backingSites = "backing_sites"
        case backingReview = "backing_review"
        case backingConflicts = "backing_conflicts"
        case centeringConflict = "centering_conflict"
        case centeringInferred = "centering_inferred", centeringCropped = "centering_cropped"
        case mergedCornerSites = "merged_corner_sites", unverifiedCornerSites = "corner_sites_unverified"
        case measurementHold = "measurement_hold"
        case repeatedMarginReview = "repeated_margin_review"
        case backingClearanceReview = "backing_clearance_review"
        case submissionEvidenceReview = "submission_evidence_review"
        case feedCutBeforeEdit = "feed_cut_before_edit"
        case captureSource = "capture_source"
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
        pricePsa1: String = "",
        pricePsa2: String = "",
        pricePsa3: String = "",
        pricePsa4: String = "",
        pricePsa5: String = "",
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
        miscut: String = "",
        protection: String = "",
        frontOriginal: String = "",
        backOriginal: String = "",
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
        aiEV: AIGradeValue? = nil,
        priceUnconfirmed: Bool? = nil,
        submissionEligible: Bool? = nil,
        sharedImage: Bool? = nil,
        pageDispute: Bool? = nil,
        sharedFaces: String? = nil
    ) {
        self.priceUnconfirmed = priceUnconfirmed
        self.submissionEligible = submissionEligible
        self.sharedImage = sharedImage
        self.pageDispute = pageDispute
        self.sharedFaces = sharedFaces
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
        self.pricePsa1 = pricePsa1
        self.pricePsa2 = pricePsa2
        self.pricePsa3 = pricePsa3
        self.pricePsa4 = pricePsa4
        self.pricePsa5 = pricePsa5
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
        self.miscut = miscut
        self.protection = protection
        self.frontOriginal = frontOriginal
        self.backOriginal = backOriginal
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
        excludeUnverifiedProjections()
    }

    // Earlier server snapshots can contain dollar signs or decimal commas from a local guide.
    // Only normalize unambiguous price strings. Other numeric fields keep their own parsing.
    static func normalizedQuote(_ original: String) -> String {
        guard original.contains("$") || original.contains(",") else { return original }
        var amount = original.trimmingCharacters(in: .whitespacesAndNewlines)
        if amount.hasPrefix("$") { amount.removeFirst() }
        amount = amount.trimmingCharacters(in: .whitespaces)
        if amount.range(of: #"^([0-9]+|[0-9]{1,3}(\.[0-9]{3})+),[0-9]{1,2}$"#, options: .regularExpression) != nil {
            amount = amount.replacingOccurrences(of: ".", with: "").replacingOccurrences(of: ",", with: ".")
        } else if amount.range(of: #"^([0-9]+|[0-9]{1,3}(,[0-9]{3})+)(\.[0-9]{1,2})?$"#, options: .regularExpression) != nil {
            amount = amount.replacingOccurrences(of: ",", with: "")
        } else { return original }
        guard let price = Double(amount), price < 1_000_000_000 else { return original }
        return amount
    }

    /// These fields don't otherwise need to be stored in a card. A missing pair with any
    /// of them is a scan remnant, even when an older server called it eligible.
    private enum ScanTrace: String, CodingKey {
        case capture = "capture_source", checks = "capture_checks", source = "source_digest"
        case originals = "folder_originals", manifest = "manifest_sha256", recovery = "recovery_position"
        case reader = "read_source", limits = "feed_edge_ceilings", merged = "merged_corner_sites"
        case unverifiedCorners = "corner_sites_unverified"
        case measured = "measured_sites", margin = "repeated_margin_review", probabilities = "ai_probs"
        case media = "ai_media_sha256", evidence = "ai_evidence_sha256", limit = "scan_limit"
    }

    mutating func applyPriceSettings(_ settings: LibrarySettings) {
        currentFee = CardLogic.cents(settings.fee) ?? -1
        currentTarget = CardLogic.cents(settings.minGain)
        if setAside.localizedCaseInsensitiveContains("worth grading") && !meetsGradingTarget {
            setAside = "Set aside for inspection. Check the grade and prices."
        }
    }

    /// Old servers included the other player's quotes in snapshots and editable price fields.
    /// Keep the matching explanation, product and personal value, never turn a candidate into a hand quote.
    private mutating func excludeUnverifiedProjections() {
        // Old pull notices can repeat a disputed payout. Keep the physical hold itself.
        if !setAside.isEmpty {
            if hasUnconfirmedPrice {
                setAside = "Set aside and confirm the player and printing before relying on prices."
            } else if setAside.localizedCaseInsensitiveContains("worth grading") && submissionGainAmount == nil {
                setAside = "Set aside for inspection. There is no verified submission estimate."
            }
        }
        guard hasUnconfirmedPrice else { return }
        priceUngraded = ""
        pricePsa1 = ""
        pricePsa2 = ""
        pricePsa3 = ""
        pricePsa4 = ""
        pricePsa5 = ""
        pricePsa6 = ""
        pricePsa7 = ""
        pricePsa8 = ""
        pricePsa9 = ""
        pricePsa10 = ""
        priceDearest = ""
        worth = value
        judgedGrade = ""
        judgedPrice = ""
        gradingGain = ""
        worthGrading = false
        longGrade = ""
        longPrice = ""
        longGain = ""
        longShot = false
        // A later pair check may replace the pricing text with a safety warning.
        // Do not carry free-form comparisons from an older quote into this view.
        let pairWarning = "Compare both images with the physical card before relying on these measurements."
        let protectedWarning = "Automatic grading is paused for protected cards."
        let verifying = gradeReview?.action == "verify" && gradeReview?.aiPaused == true
        if !(verifying && gradingNote == pairWarning && gradeReview?.advice == pairWarning) &&
            !(isProtected && gradingNote == protectedWarning) {
            gradingNote = ""
        }
        ladder = []
        aiEV = nil
        reviewSummary = nil
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        cardId = c.decodeFlexibleString(.cardId)
        location = try c.decodeIfPresent(StorageLocation.self, forKey: .location)
        loadID = try c.decodeIfPresent(String.self, forKey: .loadID)
        editVersion = try c.decodeIfPresent(String.self, forKey: .editVersion)
        deviceReviewVersion = try? c.decode(String.self, forKey: .deviceReviewVersion)
        imageRevision = try c.decodeIfPresent(String.self, forKey: .imageRevision)
        activityID = try c.decodeIfPresent(String.self, forKey: .activityID)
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
        rescanTargetID = try? c.decode(String.self, forKey: .rescanTargetID)
        sameFilesAs = try? c.decode(String.self, forKey: .sameFilesAs)
        if c.contains(.rescanBlocked) {
            rescanBlocked = (try? c.decode(String.self, forKey: .rescanBlocked)) ?? "Review the original scans before linking."
        }
        if c.contains(.positionConflict) {
            positionConflict = (try? c.decode(Bool.self, forKey: .positionConflict)) ?? true
        }
        if c.contains(.positionReview) {
            positionReview = (try? c.decode(PositionReview.self, forKey: .positionReview)) ?? .invalid
        }
        // Earlier servers omit these flags. A malformed ownership claim stays on hold.
        let decodedDispute: Bool? = c.contains(.pageDispute)
            ? ((try? c.decode(Bool.self, forKey: .pageDispute)) != false ? true : nil)
            : nil
        let decodedFaces: String?
        let malformedFaces: Bool
        if c.contains(.sharedFaces) {
            if let text = try? c.decode(String.self, forKey: .sharedFaces) {
                let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
                decodedFaces = trimmed.isEmpty ? nil : trimmed
                malformedFaces = false
            } else {
                decodedFaces = nil
                malformedFaces = true
            }
        } else {
            decodedFaces = nil
            malformedFaces = false
        }
        let decodedShared = try? c.decode(Bool.self, forKey: .sharedImage)
        pageDispute = decodedDispute
        sharedFaces = decodedFaces
        if decodedDispute == true || decodedFaces != nil || malformedFaces ||
            (c.contains(.sharedImage) && decodedShared != false) {
            sharedImage = true
        } else {
            sharedImage = decodedShared
        }
        duplicate = c.decodeFlexibleString(.duplicate)
        secondLook = c.decodeFlexibleString(.secondLook)
        copyNumber = c.decodeFlexibleInt(.copyNumber) ?? 0
        copyCount = c.decodeFlexibleInt(.copyCount) ?? 0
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
        edgeReview = c.decodeFlexibleString(.edgeReview)
        cornerTipReview = c.decodeFlexibleString(.cornerTipReview)
        scanGrade = c.decodeFlexibleString(.scanGrade)
        let bound = !c.decodeFlexibleString(.priceBinding).isEmpty
        func quote(_ key: CodingKeys) -> String {
            let original = c.decodeFlexibleString(key)
            return bound ? original : Self.normalizedQuote(original)
        }
        priceUngraded = quote(.priceUngraded)
        pricePsa1 = quote(.pricePsa1)
        pricePsa2 = quote(.pricePsa2)
        pricePsa3 = quote(.pricePsa3)
        pricePsa4 = quote(.pricePsa4)
        pricePsa5 = quote(.pricePsa5)
        pricePsa6 = quote(.pricePsa6)
        pricePsa7 = quote(.pricePsa7)
        pricePsa8 = quote(.pricePsa8)
        pricePsa9 = quote(.pricePsa9)
        pricePsa10 = quote(.pricePsa10)
        priceDearest = quote(.priceDearest)
        priceProduct = c.decodeFlexibleString(.priceProduct)
        priceNote = c.decodeFlexibleString(.priceNote)
        priceBinding = c.contains(.priceBinding) ? ((try? c.decode(String.self, forKey: .priceBinding)) ?? "review") : nil
        readWarning = try? c.decode(String.self, forKey: .readWarning)
        // A malformed signal cannot release a hold. Absence selects the legacy evidence checks.
        priceUnconfirmed = c.contains(.priceUnconfirmed) ? ((try? c.decode(Bool.self, forKey: .priceUnconfirmed)) ?? true) : nil
        submissionEligible = c.contains(.submissionEligible) ? ((try? c.decode(Bool.self, forKey: .submissionEligible)) ?? false) : nil
        if c.contains(.priceAuthority) {
            // A missing or non-string rung is not an intentional blank. Persist the hold on re-encode.
            priceAuthority = try? c.decode(PriceAuthority.self, forKey: .priceAuthority)
            let required: [CodingKeys] = [
                .cardId, .priceBinding, .year, .brand, .cardNumber, .player, .cardCode, .priceProduct, .priceNote,
                .priceDearest, .priceUngraded, .pricePsa1, .pricePsa2, .pricePsa3, .pricePsa4, .pricePsa5,
                .pricePsa6, .pricePsa7, .pricePsa8, .pricePsa9, .pricePsa10,
            ]
            if priceAuthority == nil || priceUnconfirmed != false || (try? c.decode(Bool.self, forKey: .unread)) != false ||
                (priceAuthority?.role == "exact_raw" &&
                    ((try? c.decode(Bool.self, forKey: .submissionEligible)) != false ||
                     (c.contains(.miscut) && (try? c.decode(String.self, forKey: .miscut)) != ""))) ||
                (c.contains(.readWarning) && readWarning == nil) ||
                !required.allSatisfy({ (try? c.decode(String.self, forKey: $0)) != nil }) {
                priceUnconfirmed = true
            }
        }
        pricedAt = c.decodeFlexibleString(.pricedAt)
        ownGrade = c.decodeFlexibleString(.ownGrade)
        value = c.decodeFlexibleString(.value)
        rarity = c.decodeFlexibleString(.rarity)
        category = c.decodeFlexibleString(.category)
        miscut = c.decodeFlexibleString(.miscut)
        protection = c.decodeFlexibleString(.protection)
        frontOriginal = c.decodeFlexibleString(.frontOriginal)
        backOriginal = c.decodeFlexibleString(.backOriginal)
        keptApart = c.decodeFlexibleString(.keptApart)
        triage = c.decodeFlexibleString(.triage)
        specimenID = try? c.decode(String.self, forKey: .specimenID)
        captureID = try? c.decode(String.self, forKey: .captureID)
        gradingStatus = c.contains(.gradingStatus) ? ((try? c.decode(String.self, forKey: .gradingStatus)) ?? "conflict") : nil
        gradingConflict = c.contains(.gradingConflict) ? ((try? c.decode(String.self, forKey: .gradingConflict)) ?? Self.checkSubmission) : nil
        feederHold = try c.decodeIfPresent(String.self, forKey: .feederHold)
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
        backCornersSeen = c.decodeFlexibleString(.backCornersSeen)
        func optionalHold(_ key: CodingKeys, fallback: String = "review") -> String? {
            guard c.contains(key) else { return nil }
            return (try? c.decode(String.self, forKey: key)) ?? fallback
        }
        frontBacking = try? c.decode(String.self, forKey: .frontBacking)
        backBacking = try? c.decode(String.self, forKey: .backBacking)
        backingSites = try? c.decode(String.self, forKey: .backingSites)
        backingReview = try? c.decode(String.self, forKey: .backingReview)
        backingConflicts = optionalHold(.backingConflicts)
        centeringConflict = optionalHold(.centeringConflict)
        centeringInferred = optionalHold(.centeringInferred)
        centeringCropped = optionalHold(.centeringCropped)
        mergedCornerSites = optionalHold(.mergedCornerSites)
        unverifiedCornerSites = optionalHold(.unverifiedCornerSites)
        measurementHold = optionalHold(.measurementHold)
        repeatedMarginReview = optionalHold(.repeatedMarginReview)
        backingClearanceReview = optionalHold(.backingClearanceReview)
        submissionEvidenceReview = optionalHold(.submissionEvidenceReview)
        feedCutBeforeEdit = optionalHold(.feedCutBeforeEdit, fallback: "cut")
        captureSource = try? c.decode(String.self, forKey: .captureSource)
        closerLook = c.decodeFlexibleString(.closerLook)
        ladder = (try? c.decode([LadderRow].self, forKey: .ladder)) ?? []
        aiGrade = c.decodeFlexibleString(.aiGrade)
        gradeReview = try? c.decode(GradeReview.self, forKey: .gradeReview)
        reviewSummary = try? c.decode(CardReviewSummary.self, forKey: .reviewSummary)
        aiExpected = c.decodeFlexibleString(.aiExpected)
        aiModel = c.decodeFlexibleString(.aiModel)
        aiProbMap = (try? c.decode([String: Double].self, forKey: .aiProbMap)) ?? [:]
        aiEV = try? c.decodeIfPresent(AIGradeValue.self, forKey: .aiEV)
        if frontFile.isEmpty, backFile.isEmpty, submissionEligible == true {
            let trace = try decoder.container(keyedBy: ScanTrace.self)
            if trace.allKeys.contains(where: { (try? trace.decodeNil(forKey: $0)) == false &&
                (try? trace.decode(String.self, forKey: $0)) != "" }) {
                submissionEligible = false
            }
        }
        excludeUnverifiedReturn()
        excludeUnverifiedProjections()
    }

    /// A legacy server could project the original PSA grade onto a different card after repair.
    /// The server checks images and identity. A matching title alone cannot clear a conflict.
    private mutating func excludeUnverifiedReturn() {
        let returned = gradingStatus == "returned"
        let submittedCopy = specimenID?.isEmpty == false && captureID?.isEmpty == false
        let title = location?.title ?? ""
        let namedStorage = title.hasPrefix("PSA ") && [location?.box, location?.binder].compactMap { $0 }.contains {
            !$0.isEmpty && (title == $0 || title.hasPrefix($0 + " · "))
        }
        let hasLabel = (title.hasPrefix("PSA ") && !namedStorage && title.prefixMatch(of: #/PSA (?:10|[1-9](?:[.]5)?)(?: · |$)/#) != nil) ||
            reviewSummary?.recommendation.hasPrefix("PSA ") == true || reviewSummary?.reason.hasPrefix("Certificate ") == true
        if !(["", "returned", "submitted", "conflict"].contains(gradingStatus ?? "")) ||
            (hasLabel && (!returned || !submittedCopy)) ||
            (returned && (hasLabel || specimenID != nil || captureID != nil) &&
                (!submittedCopy || gradingConflict == nil)) {
            if gradingConflict?.isEmpty != false { gradingConflict = Self.checkSubmission }
        }
        guard let issue = gradingIssue else { return }
        // Keep storage fields editable. A server-generated title can include an unrelated grade.
        if let place = location {
            let details = [place.box, place.row, place.divider, place.binder, place.page, place.slot]
            let state = gradingStatus == "submitted" ? "At PSA · Check PSA history" : "Check PSA history"
            let title = ([state] + details.filter { !$0.isEmpty }).joined(separator: " · ")
            location = .init(box: place.box, row: place.row, divider: place.divider, binder: place.binder,
                             page: place.page, slot: place.slot, title: title, container: place.container, custom: place.custom)
        }
        submissionEligible = false
        reviewSummary = nil
        gradingNote = issue
        judgedPrice = ""
        judgedGrade = ""
        gradingGain = ""
        longGain = ""
        longGrade = ""
        longPrice = ""
        longShot = false
        worthGrading = false
        closerLook = ""
        aiEV = nil
        if !setAside.isEmpty {
            let reasons = setAside.components(separatedBy: "; ").filter {
                !$0.localizedCaseInsensitiveContains("worth grading") &&
                    !$0.hasPrefix("Check the physical card. The quote of ")
            }
            setAside = reasons.isEmpty ? "Set aside and check the original PSA submission." : reasons.joined(separator: "; ")
        }
        for index in ladder.indices {
            ladder[index].mark = ""
            ladder[index].net = ""
        }
    }
}
