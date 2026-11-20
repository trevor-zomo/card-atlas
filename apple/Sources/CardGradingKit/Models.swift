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

    func decodeFlexibleDoubleDict(_ key: Key) -> [String: Double] {
        if let dict = try? decodeIfPresent([String: Double].self, forKey: key) {
            return dict
        }
        if let intDict = try? decodeIfPresent([String: Int].self, forKey: key) {
            return intDict.mapValues(Double.init)
        }
        if let strDict = try? decodeIfPresent([String: String].self, forKey: key) {
            var out: [String: Double] = [:]
            for (k, v) in strDict {
                if let d = Double(v.trimmingCharacters(in: .whitespacesAndNewlines)) {
                    out[k] = d
                }
            }
            return out
        }
        return [:]
    }
}

// MARK: - Domain Models

public struct AppState: Codable, Sendable, Equatable {
    public var library: String
    public var cards: [Card]
    public var settings: LibrarySettings
    public var sets: [SetInventory]
    public var priceDb: PriceDbStats
    public var job: JobStatus?
    public var scanner: Bool
    public var failedScans: [FailedScan]
    public var defaults: ServerDefaults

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
        case priceDb = "price_db"
        case failedScans = "failed_scans"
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
        defaults: ServerDefaults
    ) {
        self.library = library
        self.cards = cards
        self.settings = settings
        self.sets = sets
        self.priceDb = priceDb
        self.job = job
        self.scanner = scanner
        self.failedScans = failedScans
        self.defaults = defaults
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
    }
}

public struct LibrarySettings: Codable, Sendable, Equatable {
    public var fee: Double
    public var minGain: Double
    public var keepValue: Double
    public var auto: Bool
    public var notify: Bool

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
    }

    public init(fee: Double, minGain: Double, keepValue: Double, auto: Bool, notify: Bool) {
        self.fee = fee
        self.minGain = minGain
        self.keepValue = keepValue
        self.auto = auto
        self.notify = notify
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        fee = (try? c.decode(Double.self, forKey: .fee)) ?? 25.0
        minGain = (try? c.decode(Double.self, forKey: .minGain)) ?? 50.0
        keepValue = (try? c.decode(Double.self, forKey: .keepValue)) ?? 5.0
        auto = (try? c.decode(Bool.self, forKey: .auto)) ?? true
        notify = (try? c.decode(Bool.self, forKey: .notify)) ?? true
    }
}

public struct ServerDefaults: Codable, Sendable, Equatable {
    public var resolution: Int
    public var url: String
    public var model: String

    public static let defaults = ServerDefaults(
        resolution: 300,
        url: "http://localhost:8001",
        model: "card-reader"
    )

    public init(resolution: Int, url: String, model: String) {
        self.resolution = resolution
        self.url = url
        self.model = model
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        resolution = c.decodeFlexibleInt(.resolution) ?? 300
        url = (try? c.decode(String.self, forKey: .url)) ?? "http://localhost:8001"
        model = (try? c.decode(String.self, forKey: .model)) ?? "card-reader"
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

    public var isRunning: Bool { state == "running" }
    public var isFailed: Bool { state == "failed" }
    public var isDone: Bool { state == "done" }

    public var latestLogLine: String {
        (log.last ?? "").split(separator: "\n", maxSplits: 1).first.map(String.init) ?? ""
    }

    /// Parses `"X of Y"` progress from the newest job log line when available.
    public var progressFraction: Double? {
        guard isRunning else { return nil }
        let line = latestLogLine
        guard let match = line.firstMatch(of: /(\d+)\s+of\s+(\d+)/),
              let done = Double(match.1),
              let total = Double(match.2),
              total > 0 else {
            return nil
        }
        return min(1.0, max(0.0, done / total))
    }

    public init(number: Int, name: String, state: String, message: String, log: [String], cancellable: Bool) {
        self.number = number
        self.name = name
        self.state = state
        self.message = message
        self.log = log
        self.cancellable = cancellable
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        number = c.decodeFlexibleInt(.number) ?? 0
        name = c.decodeFlexibleString(.name)
        state = c.decodeFlexibleString(.state)
        message = c.decodeFlexibleString(.message)
        log = (try? c.decode([String].self, forKey: .log)) ?? []
        cancellable = (try? c.decode(Bool.self, forKey: .cancellable)) ?? false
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
        let titled = brand.lowercased().split(separator: " ").map { part in
            part.split(separator: "-").map { sub in
                sub.prefix(1).uppercased() + sub.dropFirst()
            }.joined(separator: "-")
        }.joined(separator: " ")
        return "\(year) \(titled)"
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
    public var opportunityScore: Int
    public var opportunityReason: String
    public var scarcityTags: [String]
    public var variationHint: String
    public var upsideGrade: String
    public var upsidePrice: String

    // AI inspection, EV & surface relief fields (optional in legacy snapshots)
    public var evNet: Double?
    public var evExpectedValue: Double?
    public var evLikelyGrade: Int
    public var evProbProfitable: Double
    public var evDownsideRisk: Double
    public var evAction: String
    public var evActionReason: String
    public var gradeProbs: [String: Double]
    public var aiInspected: Bool
    public var aiMode: String
    public var aiDefectsCount: Int
    public var aiSummary: String
    public var aiVariationStatus: String
    public var aiVariationEvidence: String
    public var aiInspectedAt: String
    public var hasSurfaceRelief: Bool

    enum CodingKeys: String, CodingKey {
        case batch, position, dpi, status, note, sides, duplicate, year, brand, player, team, alert
        case value, rarity, category, triage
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
        case opportunityScore = "opportunity_score"
        case opportunityReason = "opportunity_reason"
        case scarcityTags = "scarcity_tags"
        case variationHint = "variation_hint"
        case upsideGrade = "upside_grade"
        case upsidePrice = "upside_price"
        case evNet = "ev_net"
        case evExpectedValue = "ev_expected_value"
        case evLikelyGrade = "ev_likely_grade"
        case evProbProfitable = "ev_prob_profitable"
        case evDownsideRisk = "ev_downside_risk"
        case evAction = "ev_action"
        case evActionReason = "ev_action_reason"
        case gradeProbs = "grade_probs"
        case aiInspected = "ai_inspected"
        case aiMode = "ai_mode"
        case aiDefectsCount = "ai_defects_count"
        case aiSummary = "ai_summary"
        case aiVariationStatus = "ai_variation_status"
        case aiVariationEvidence = "ai_variation_evidence"
        case aiInspectedAt = "ai_inspected_at"
        case hasSurfaceRelief = "has_surface_relief"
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
        opportunityScore: Int = 0,
        opportunityReason: String = "",
        scarcityTags: [String] = [],
        variationHint: String = "",
        upsideGrade: String = "",
        upsidePrice: String = "",
        evNet: Double? = nil,
        evExpectedValue: Double? = nil,
        evLikelyGrade: Int = 0,
        evProbProfitable: Double = 0,
        evDownsideRisk: Double = 0,
        evAction: String = "",
        evActionReason: String = "",
        gradeProbs: [String: Double] = [:],
        aiInspected: Bool = false,
        aiMode: String = "",
        aiDefectsCount: Int = 0,
        aiSummary: String = "",
        aiVariationStatus: String = "",
        aiVariationEvidence: String = "",
        aiInspectedAt: String = "",
        hasSurfaceRelief: Bool = false
    ) {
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
        self.opportunityScore = opportunityScore
        self.opportunityReason = opportunityReason
        self.scarcityTags = scarcityTags
        self.variationHint = variationHint
        self.upsideGrade = upsideGrade
        self.upsidePrice = upsidePrice
        self.evNet = evNet
        self.evExpectedValue = evExpectedValue
        self.evLikelyGrade = evLikelyGrade
        self.evProbProfitable = evProbProfitable
        self.evDownsideRisk = evDownsideRisk
        self.evAction = evAction
        self.evActionReason = evActionReason
        self.gradeProbs = gradeProbs
        self.aiInspected = aiInspected
        self.aiMode = aiMode
        self.aiDefectsCount = aiDefectsCount
        self.aiSummary = aiSummary
        self.aiVariationStatus = aiVariationStatus
        self.aiVariationEvidence = aiVariationEvidence
        self.aiInspectedAt = aiInspectedAt
        self.hasSurfaceRelief = hasSurfaceRelief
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
        opportunityScore = c.decodeFlexibleInt(.opportunityScore) ?? 0
        opportunityReason = c.decodeFlexibleString(.opportunityReason)
        scarcityTags = (try? c.decode([String].self, forKey: .scarcityTags)) ?? []
        variationHint = c.decodeFlexibleString(.variationHint)
        upsideGrade = c.decodeFlexibleString(.upsideGrade)
        upsidePrice = c.decodeFlexibleString(.upsidePrice)
        evNet = c.decodeFlexibleDouble(.evNet)
        evExpectedValue = c.decodeFlexibleDouble(.evExpectedValue)
        evLikelyGrade = c.decodeFlexibleInt(.evLikelyGrade) ?? 0
        evProbProfitable = c.decodeFlexibleDouble(.evProbProfitable) ?? 0
        evDownsideRisk = c.decodeFlexibleDouble(.evDownsideRisk) ?? 0
        evAction = c.decodeFlexibleString(.evAction)
        evActionReason = c.decodeFlexibleString(.evActionReason)
        gradeProbs = c.decodeFlexibleDoubleDict(.gradeProbs)
        aiInspected = c.decodeFlexibleBool(.aiInspected, default: false)
        aiMode = c.decodeFlexibleString(.aiMode)
        aiDefectsCount = c.decodeFlexibleInt(.aiDefectsCount) ?? 0
        aiSummary = c.decodeFlexibleString(.aiSummary)
        aiVariationStatus = c.decodeFlexibleString(.aiVariationStatus)
        aiVariationEvidence = c.decodeFlexibleString(.aiVariationEvidence)
        aiInspectedAt = c.decodeFlexibleString(.aiInspectedAt)
        hasSurfaceRelief = c.decodeFlexibleBool(.hasSurfaceRelief, default: false)
    }
}

// MARK: - Triage & Inspection Models

public enum TriageStatus: String, CaseIterable, Identifiable, Sendable {
    case none = ""
    case evaluate = "evaluate"
    case rescan600 = "rescan_600"
    case submit = "submit"
    case pass = "pass"

    public var id: String { rawValue }

    public var label: String {
        switch self {
        case .none: "None"
        case .evaluate: "Evaluate"
        case .rescan600: "Rescan 600"
        case .submit: "PSA Submit"
        case .pass: "Pass"
        }
    }

    public var shortLabel: String {
        switch self {
        case .none: "None"
        case .evaluate: "Evaluate"
        case .rescan600: "600 dpi"
        case .submit: "Submit"
        case .pass: "Pass"
        }
    }

    public var systemImage: String {
        switch self {
        case .none: "circle.dashed"
        case .evaluate: "magnifyingglass"
        case .rescan600: "viewfinder"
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

// MARK: - AI Deep Inspection, EV, Surface & Visual Search Models

public struct AIDefect: Codable, Sendable, Equatable, Identifiable {
    public var id: String {
        "\(type)|\(side ?? "")|\(region ?? "")|\(severity)|\(summary)"
    }
    public var type: String
    public var side: String?
    public var region: String?
    public var severity: String
    public var summary: String
    public var bbox: [Double]?
    public var confidence: Double?

    public var displayType: String {
        type.replacingOccurrences(of: "_", with: " ").capitalized
    }

    enum CodingKeys: String, CodingKey {
        case type, side, region, severity, summary, bbox, confidence
    }

    public init(
        type: String,
        side: String? = nil,
        region: String? = nil,
        severity: String = "minor",
        summary: String = "",
        bbox: [Double]? = nil,
        confidence: Double? = nil
    ) {
        self.type = type
        self.side = side
        self.region = region
        self.severity = severity
        self.summary = summary
        self.bbox = bbox
        self.confidence = confidence
    }

    public init(from decoder: Decoder) throws {
        if let single = try? decoder.singleValueContainer(),
           let plainText = try? single.decode(String.self) {
            self.type = "other"
            self.side = nil
            self.region = nil
            self.severity = "minor"
            self.summary = plainText
            self.bbox = nil
            self.confidence = nil
            return
        }
        let c = try decoder.container(keyedBy: CodingKeys.self)
        type = c.decodeFlexibleString(.type, default: "other")
        let s = c.decodeFlexibleString(.side)
        side = s.isEmpty ? nil : s
        let r = c.decodeFlexibleString(.region)
        region = r.isEmpty ? nil : r
        severity = c.decodeFlexibleString(.severity, default: "minor")
        summary = c.decodeFlexibleString(.summary)
        bbox = try? c.decodeIfPresent([Double].self, forKey: .bbox)
        confidence = c.decodeFlexibleDouble(.confidence)
    }
}

public struct GradingEVDTO: Codable, Sendable, Equatable {
    public var gradeProbs: [String: Double]
    public var mostLikelyGrade: Int
    public var expectedGradedValue: Double?
    public var rawValue: Double?
    public var gradingFee: Double
    public var expectedNetEv: Double?
    public var probProfitable: Double
    public var downsideRisk: Double
    public var recommendedAction: String
    public var actionReason: String
    public var interpolatedGrades: [String]

    enum CodingKeys: String, CodingKey {
        case gradeProbs = "grade_probs"
        case mostLikelyGrade = "most_likely_grade"
        case expectedGradedValue = "expected_graded_value"
        case rawValue = "raw_value"
        case gradingFee = "grading_fee"
        case expectedNetEv = "expected_net_ev"
        case probProfitable = "prob_profitable"
        case downsideRisk = "downside_risk"
        case recommendedAction = "recommended_action"
        case actionReason = "action_reason"
        case interpolatedGrades = "interpolated_grades"
    }

    public init(
        gradeProbs: [String: Double] = [:],
        mostLikelyGrade: Int = 0,
        expectedGradedValue: Double? = nil,
        rawValue: Double? = nil,
        gradingFee: Double = 0,
        expectedNetEv: Double? = nil,
        probProfitable: Double = 0,
        downsideRisk: Double = 0,
        recommendedAction: String = "",
        actionReason: String = "",
        interpolatedGrades: [String] = []
    ) {
        self.gradeProbs = gradeProbs
        self.mostLikelyGrade = mostLikelyGrade
        self.expectedGradedValue = expectedGradedValue
        self.rawValue = rawValue
        self.gradingFee = gradingFee
        self.expectedNetEv = expectedNetEv
        self.probProfitable = probProfitable
        self.downsideRisk = downsideRisk
        self.recommendedAction = recommendedAction
        self.actionReason = actionReason
        self.interpolatedGrades = interpolatedGrades
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        gradeProbs = c.decodeFlexibleDoubleDict(.gradeProbs)
        mostLikelyGrade = c.decodeFlexibleInt(.mostLikelyGrade) ?? 0
        expectedGradedValue = c.decodeFlexibleDouble(.expectedGradedValue)
        rawValue = c.decodeFlexibleDouble(.rawValue)
        gradingFee = c.decodeFlexibleDouble(.gradingFee) ?? 0
        expectedNetEv = c.decodeFlexibleDouble(.expectedNetEv)
        probProfitable = c.decodeFlexibleDouble(.probProfitable) ?? 0
        downsideRisk = c.decodeFlexibleDouble(.downsideRisk) ?? 0
        recommendedAction = c.decodeFlexibleString(.recommendedAction)
        actionReason = c.decodeFlexibleString(.actionReason)
        interpolatedGrades = (try? c.decode([String].self, forKey: .interpolatedGrades)) ?? []
    }
}

public struct AIInspectionReport: Codable, Sendable, Equatable {
    public var cardId: String
    public var mode: String
    public var provider: String
    public var model: String
    public var inspectedAt: String
    public var cached: Bool
    public var surfaceScore: Double
    public var cornersScore: Double
    public var edgesScore: Double
    public var centeringEyeAppeal: Double
    public var defects: [AIDefect]
    public var gradeProbs: [String: Double]
    public var overallSummary: String
    public var variationStatus: String
    public var variationLabel: String
    public var variationConfidence: Double
    public var variationEvidence: String
    public var fallbackReason: String

    enum CodingKeys: String, CodingKey {
        case mode, provider, model, cached, defects
        case cardId = "card_id"
        case inspectedAt = "inspected_at"
        case surfaceScore = "surface_score"
        case cornersScore = "corners_score"
        case edgesScore = "edges_score"
        case centeringEyeAppeal = "centering_eye_appeal"
        case gradeProbs = "grade_probs"
        case overallSummary = "overall_summary"
        case variationStatus = "variation_status"
        case variationLabel = "variation_label"
        case variationConfidence = "variation_confidence"
        case variationEvidence = "variation_evidence"
        case fallbackReason = "fallback_reason"
    }

    public init(
        cardId: String = "",
        mode: String = "",
        provider: String = "",
        model: String = "",
        inspectedAt: String = "",
        cached: Bool = false,
        surfaceScore: Double = 0,
        cornersScore: Double = 0,
        edgesScore: Double = 0,
        centeringEyeAppeal: Double = 0,
        defects: [AIDefect] = [],
        gradeProbs: [String: Double] = [:],
        overallSummary: String = "",
        variationStatus: String = "not_applicable",
        variationLabel: String = "",
        variationConfidence: Double = 0,
        variationEvidence: String = "",
        fallbackReason: String = ""
    ) {
        self.cardId = cardId
        self.mode = mode
        self.provider = provider
        self.model = model
        self.inspectedAt = inspectedAt
        self.cached = cached
        self.surfaceScore = surfaceScore
        self.cornersScore = cornersScore
        self.edgesScore = edgesScore
        self.centeringEyeAppeal = centeringEyeAppeal
        self.defects = defects
        self.gradeProbs = gradeProbs
        self.overallSummary = overallSummary
        self.variationStatus = variationStatus
        self.variationLabel = variationLabel
        self.variationConfidence = variationConfidence
        self.variationEvidence = variationEvidence
        self.fallbackReason = fallbackReason
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        cardId = c.decodeFlexibleString(.cardId)
        mode = c.decodeFlexibleString(.mode)
        provider = c.decodeFlexibleString(.provider)
        model = c.decodeFlexibleString(.model)
        inspectedAt = c.decodeFlexibleString(.inspectedAt)
        cached = c.decodeFlexibleBool(.cached, default: false)
        surfaceScore = c.decodeFlexibleDouble(.surfaceScore) ?? 0
        cornersScore = c.decodeFlexibleDouble(.cornersScore) ?? 0
        edgesScore = c.decodeFlexibleDouble(.edgesScore) ?? 0
        centeringEyeAppeal = c.decodeFlexibleDouble(.centeringEyeAppeal) ?? 0
        defects = (try? c.decode([AIDefect].self, forKey: .defects)) ?? []
        gradeProbs = c.decodeFlexibleDoubleDict(.gradeProbs)
        overallSummary = c.decodeFlexibleString(.overallSummary)
        variationStatus = c.decodeFlexibleString(.variationStatus, default: "not_applicable")
        variationLabel = c.decodeFlexibleString(.variationLabel)
        variationConfidence = c.decodeFlexibleDouble(.variationConfidence) ?? 0
        variationEvidence = c.decodeFlexibleString(.variationEvidence)
        fallbackReason = c.decodeFlexibleString(.fallbackReason)
    }
}

public struct SurfaceAnalysisDTO: Codable, Sendable, Equatable {
    public var surfaceScore: Double
    public var surfaceGradeCap: Int
    public var creaseScore: Double
    public var stainScore: Double
    public var edgeChipScore: Double
    public var mode: String
    public var defects: [AIDefect]
    public var summary: String

    enum CodingKeys: String, CodingKey {
        case mode, defects, summary
        case surfaceScore = "surface_score"
        case surfaceGradeCap = "surface_grade_cap"
        case creaseScore = "crease_score"
        case stainScore = "stain_score"
        case edgeChipScore = "edge_chip_score"
    }

    public init(
        surfaceScore: Double = 0,
        surfaceGradeCap: Int = 10,
        creaseScore: Double = 0,
        stainScore: Double = 0,
        edgeChipScore: Double = 0,
        mode: String = "",
        defects: [AIDefect] = [],
        summary: String = ""
    ) {
        self.surfaceScore = surfaceScore
        self.surfaceGradeCap = surfaceGradeCap
        self.creaseScore = creaseScore
        self.stainScore = stainScore
        self.edgeChipScore = edgeChipScore
        self.mode = mode
        self.defects = defects
        self.summary = summary
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        surfaceScore = c.decodeFlexibleDouble(.surfaceScore) ?? 0
        surfaceGradeCap = c.decodeFlexibleInt(.surfaceGradeCap) ?? 10
        creaseScore = c.decodeFlexibleDouble(.creaseScore) ?? 0
        stainScore = c.decodeFlexibleDouble(.stainScore) ?? 0
        edgeChipScore = c.decodeFlexibleDouble(.edgeChipScore) ?? 0
        mode = c.decodeFlexibleString(.mode)
        defects = (try? c.decode([AIDefect].self, forKey: .defects)) ?? []
        summary = c.decodeFlexibleString(.summary)
    }
}

public struct SurfaceSweepDTO: Codable, Sendable, Equatable {
    public var frameCount: Int
    public var alignedCount: Int
    public var surfaceScore: Double
    public var glossUniformity: Double
    public var scratchIndex: Double
    public var creaseIndex: Double
    public var defects: [AIDefect]
    public var summary: String

    enum CodingKeys: String, CodingKey {
        case defects, summary
        case frameCount = "frame_count"
        case alignedCount = "aligned_count"
        case surfaceScore = "surface_score"
        case glossUniformity = "gloss_uniformity"
        case scratchIndex = "scratch_index"
        case creaseIndex = "crease_index"
    }

    public init(
        frameCount: Int = 0,
        alignedCount: Int = 0,
        surfaceScore: Double = 0,
        glossUniformity: Double = 0,
        scratchIndex: Double = 0,
        creaseIndex: Double = 0,
        defects: [AIDefect] = [],
        summary: String = ""
    ) {
        self.frameCount = frameCount
        self.alignedCount = alignedCount
        self.surfaceScore = surfaceScore
        self.glossUniformity = glossUniformity
        self.scratchIndex = scratchIndex
        self.creaseIndex = creaseIndex
        self.defects = defects
        self.summary = summary
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        frameCount = c.decodeFlexibleInt(.frameCount) ?? 0
        alignedCount = c.decodeFlexibleInt(.alignedCount) ?? 0
        surfaceScore = c.decodeFlexibleDouble(.surfaceScore) ?? 0
        glossUniformity = c.decodeFlexibleDouble(.glossUniformity) ?? 0
        scratchIndex = c.decodeFlexibleDouble(.scratchIndex) ?? 0
        creaseIndex = c.decodeFlexibleDouble(.creaseIndex) ?? 0
        defects = (try? c.decode([AIDefect].self, forKey: .defects)) ?? []
        summary = c.decodeFlexibleString(.summary)
    }
}

public struct SurfaceSweepResponse: Codable, Sendable, Equatable {
    public var ok: Bool
    public var cardId: String
    public var sweep: SurfaceSweepDTO
    public var reliefURL: String

    enum CodingKeys: String, CodingKey {
        case ok, sweep
        case cardId = "card_id"
        case reliefURL = "relief_url"
    }

    public init(ok: Bool = true, cardId: String = "", sweep: SurfaceSweepDTO = SurfaceSweepDTO(), reliefURL: String = "") {
        self.ok = ok
        self.cardId = cardId
        self.sweep = sweep
        self.reliefURL = reliefURL
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        ok = c.decodeFlexibleBool(.ok, default: true)
        cardId = c.decodeFlexibleString(.cardId)
        sweep = (try? c.decode(SurfaceSweepDTO.self, forKey: .sweep)) ?? SurfaceSweepDTO()
        reliefURL = c.decodeFlexibleString(.reliefURL)
    }
}

public struct AIInspectionResponse: Codable, Sendable, Equatable {
    public var ok: Bool
    public var cardId: String
    public var report: AIInspectionReport?
    public var surface: SurfaceAnalysisDTO?
    public var ev: GradingEVDTO?
    public var hasSurfaceRelief: Bool
    public var surfaceSweep: SurfaceSweepDTO?

    enum CodingKeys: String, CodingKey {
        case ok, report, surface, ev
        case cardId = "card_id"
        case hasSurfaceRelief = "has_surface_relief"
        case surfaceSweep = "surface_sweep"
    }

    public init(
        ok: Bool = true,
        cardId: String = "",
        report: AIInspectionReport? = nil,
        surface: SurfaceAnalysisDTO? = nil,
        ev: GradingEVDTO? = nil,
        hasSurfaceRelief: Bool = false,
        surfaceSweep: SurfaceSweepDTO? = nil
    ) {
        self.ok = ok
        self.cardId = cardId
        self.report = report
        self.surface = surface
        self.ev = ev
        self.hasSurfaceRelief = hasSurfaceRelief
        self.surfaceSweep = surfaceSweep
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        ok = c.decodeFlexibleBool(.ok, default: true)
        cardId = c.decodeFlexibleString(.cardId)
        report = try? c.decodeIfPresent(AIInspectionReport.self, forKey: .report)
        surface = try? c.decodeIfPresent(SurfaceAnalysisDTO.self, forKey: .surface)
        ev = try? c.decodeIfPresent(GradingEVDTO.self, forKey: .ev)
        hasSurfaceRelief = c.decodeFlexibleBool(.hasSurfaceRelief, default: false)
        surfaceSweep = try? c.decodeIfPresent(SurfaceSweepDTO.self, forKey: .surfaceSweep)
    }
}

public struct SimilarCardMatch: Codable, Sendable, Equatable, Identifiable {
    public var id: String { cardId }
    public var cardId: String
    public var similarity: Double
    public var rotated180: Bool
    public var backend: String
    public var player: String
    public var year: String
    public var brand: String
    public var cardNumber: String

    enum CodingKeys: String, CodingKey {
        case similarity, backend, player, year, brand
        case cardId = "card_id"
        case rotated180 = "rotated_180"
        case cardNumber = "card_number"
    }

    public init(
        cardId: String,
        similarity: Double = 0,
        rotated180: Bool = false,
        backend: String = "",
        player: String = "",
        year: String = "",
        brand: String = "",
        cardNumber: String = ""
    ) {
        self.cardId = cardId
        self.similarity = similarity
        self.rotated180 = rotated180
        self.backend = backend
        self.player = player
        self.year = year
        self.brand = brand
        self.cardNumber = cardNumber
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        cardId = c.decodeFlexibleString(.cardId)
        similarity = c.decodeFlexibleDouble(.similarity) ?? 0
        rotated180 = c.decodeFlexibleBool(.rotated180, default: false)
        backend = c.decodeFlexibleString(.backend)
        player = c.decodeFlexibleString(.player)
        year = c.decodeFlexibleString(.year)
        brand = c.decodeFlexibleString(.brand)
        cardNumber = c.decodeFlexibleString(.cardNumber)
    }
}

public struct SimilarCardsResponse: Codable, Sendable, Equatable {
    public var ok: Bool
    public var cardId: String
    public var matches: [SimilarCardMatch]

    enum CodingKeys: String, CodingKey {
        case ok, matches, results
        case cardId = "card_id"
    }

    public init(ok: Bool = true, cardId: String = "", matches: [SimilarCardMatch] = []) {
        self.ok = ok
        self.cardId = cardId
        self.matches = matches
    }

    public init(from decoder: Decoder) throws {
        if let single = try? decoder.singleValueContainer(),
           let direct = try? single.decode([SimilarCardMatch].self) {
            self.ok = true
            self.cardId = ""
            self.matches = direct
            return
        }
        let c = try decoder.container(keyedBy: CodingKeys.self)
        ok = c.decodeFlexibleBool(.ok, default: true)
        cardId = c.decodeFlexibleString(.cardId)
        if let list = try? c.decode([SimilarCardMatch].self, forKey: .matches) {
            matches = list
        } else if let list = try? c.decode([SimilarCardMatch].self, forKey: .results) {
            matches = list
        } else {
            matches = []
        }
    }

    public func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encode(ok, forKey: .ok)
        try c.encode(cardId, forKey: .cardId)
        try c.encode(matches, forKey: .matches)
    }
}

public struct EmbeddingStatsDTO: Codable, Sendable, Equatable {
    public var indexed: Int
    public var dim: Int
    public var backend: String
    public var dbSizeBytes: Int64

    public static let empty = EmbeddingStatsDTO()

    enum CodingKeys: String, CodingKey {
        case indexed, dim, backend, backends, count
        case totalCards = "total_cards"
        case dbSizeBytes = "db_size_bytes"
    }

    public init(indexed: Int = 0, dim: Int = 0, backend: String = "", dbSizeBytes: Int64 = 0) {
        self.indexed = indexed
        self.dim = dim
        self.backend = backend
        self.dbSizeBytes = dbSizeBytes
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        indexed = c.decodeFlexibleInt(.indexed)
            ?? c.decodeFlexibleInt(.totalCards)
            ?? c.decodeFlexibleInt(.count)
            ?? 0
        dim = c.decodeFlexibleInt(.dim) ?? 0
        let directBackend = c.decodeFlexibleString(.backend)
        if !directBackend.isEmpty {
            backend = directBackend
        } else if let map = try? c.decode([String: Int].self, forKey: .backends),
                  let dominant = map.max(by: { $0.value < $1.value })?.key {
            backend = dominant
        } else {
            backend = ""
        }
        if let b = try? c.decodeIfPresent(Int64.self, forKey: .dbSizeBytes) {
            dbSizeBytes = b
        } else {
            dbSizeBytes = Int64(c.decodeFlexibleInt(.dbSizeBytes) ?? 0)
        }
    }

    public func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encode(indexed, forKey: .indexed)
        try c.encode(dim, forKey: .dim)
        try c.encode(backend, forKey: .backend)
        try c.encode(dbSizeBytes, forKey: .dbSizeBytes)
    }
}

public struct PhysicalCardComparison: Codable, Sendable, Equatable {
    public var verdict: String
    public var confidence: Double
    public var visualSimilarity: Double
    public var microMatchScore: Double
    public var inlierMatches: Int
    public var borderAlignmentDiff: Double?
    public var cornerMicroSimilarity: Double?
    public var rotated180: Bool
    public var reason: String

    enum CodingKeys: String, CodingKey {
        case verdict, confidence, reason
        case visualSimilarity = "visual_similarity"
        case microMatchScore = "micro_match_score"
        case inlierMatches = "inlier_matches"
        case borderAlignmentDiff = "border_alignment_diff"
        case cornerMicroSimilarity = "corner_micro_similarity"
        case rotated180 = "rotated_180"
    }

    public init(
        verdict: String = "inconclusive",
        confidence: Double = 0,
        visualSimilarity: Double = 0,
        microMatchScore: Double = 0,
        inlierMatches: Int = 0,
        borderAlignmentDiff: Double? = nil,
        cornerMicroSimilarity: Double? = nil,
        rotated180: Bool = false,
        reason: String = ""
    ) {
        self.verdict = verdict
        self.confidence = confidence
        self.visualSimilarity = visualSimilarity
        self.microMatchScore = microMatchScore
        self.inlierMatches = inlierMatches
        self.borderAlignmentDiff = borderAlignmentDiff
        self.cornerMicroSimilarity = cornerMicroSimilarity
        self.rotated180 = rotated180
        self.reason = reason
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        verdict = c.decodeFlexibleString(.verdict, default: "inconclusive")
        confidence = c.decodeFlexibleDouble(.confidence) ?? 0
        visualSimilarity = c.decodeFlexibleDouble(.visualSimilarity) ?? 0
        microMatchScore = c.decodeFlexibleDouble(.microMatchScore) ?? 0
        inlierMatches = c.decodeFlexibleInt(.inlierMatches) ?? 0
        borderAlignmentDiff = c.decodeFlexibleDouble(.borderAlignmentDiff)
        cornerMicroSimilarity = c.decodeFlexibleDouble(.cornerMicroSimilarity)
        rotated180 = c.decodeFlexibleBool(.rotated180, default: false)
        reason = c.decodeFlexibleString(.reason)
    }
}

public struct DuplicateVerifyResponse: Codable, Sendable, Equatable {
    public var ok: Bool
    public var cardIdA: String
    public var cardIdB: String
    public var comparison: PhysicalCardComparison

    enum CodingKeys: String, CodingKey {
        case ok, comparison
        case cardIdA = "card_id_a"
        case cardIdB = "card_id_b"
    }

    public init(
        ok: Bool = true,
        cardIdA: String = "",
        cardIdB: String = "",
        comparison: PhysicalCardComparison = PhysicalCardComparison()
    ) {
        self.ok = ok
        self.cardIdA = cardIdA
        self.cardIdB = cardIdB
        self.comparison = comparison
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        ok = c.decodeFlexibleBool(.ok, default: true)
        cardIdA = c.decodeFlexibleString(.cardIdA)
        cardIdB = c.decodeFlexibleString(.cardIdB)
        comparison = (try? c.decode(PhysicalCardComparison.self, forKey: .comparison)) ?? PhysicalCardComparison()
    }
}

public struct RecommendedMLXModel: Codable, Sendable, Equatable {
    public var model: String
    public var label: String
    public var ramNote: String
    public var alternatives: [String]
    public var setupCommand: String
    public var supported: Bool

    enum CodingKeys: String, CodingKey {
        case model, label, reason, alternatives, supported
        case ramNote = "ram_note"
        case setupCommand = "setup_command"
    }

    public init(
        model: String = "",
        label: String = "",
        ramNote: String = "",
        alternatives: [String] = [],
        setupCommand: String = "",
        supported: Bool = true
    ) {
        self.model = model
        self.label = label
        self.ramNote = ramNote
        self.alternatives = alternatives
        self.setupCommand = setupCommand
        self.supported = supported
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        model = c.decodeFlexibleString(.model)
        let rawLabel = c.decodeFlexibleString(.label)
        label = rawLabel.isEmpty ? (model.split(separator: "/").last.map(String.init) ?? model) : rawLabel
        let note = c.decodeFlexibleString(.ramNote)
        ramNote = note.isEmpty ? c.decodeFlexibleString(.reason) : note
        alternatives = (try? c.decode([String].self, forKey: .alternatives)) ?? []
        setupCommand = c.decodeFlexibleString(.setupCommand)
        supported = c.decodeFlexibleBool(.supported, default: true)
    }

    public func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encode(model, forKey: .model)
        try c.encode(label, forKey: .label)
        try c.encode(ramNote, forKey: .ramNote)
        try c.encode(alternatives, forKey: .alternatives)
        try c.encode(setupCommand, forKey: .setupCommand)
        try c.encode(supported, forKey: .supported)
    }
}

public struct HardwareInfoDTO: Codable, Sendable, Equatable {
    public var os: String
    public var arch: String
    public var isAppleSilicon: Bool
    public var cpuBrand: String
    public var ramGB: Double
    public var installedPackages: [String: Bool]
    public var recommendedMLX: RecommendedMLXModel?

    public static let empty = HardwareInfoDTO()

    enum CodingKeys: String, CodingKey {
        case os, arch, packages
        case isAppleSilicon = "is_apple_silicon"
        case cpuBrand = "cpu_brand"
        case ramGB = "ram_gb"
        case installedPackages = "installed_packages"
        case recommendedMLX = "recommended_mlx"
        case mlxRecommendation = "mlx_recommendation"
        case recommendedMLXModel = "recommended_mlx_model"
    }

    public init(
        os: String = "",
        arch: String = "",
        isAppleSilicon: Bool = false,
        cpuBrand: String = "",
        ramGB: Double = 0,
        installedPackages: [String: Bool] = [:],
        recommendedMLX: RecommendedMLXModel? = nil
    ) {
        self.os = os
        self.arch = arch
        self.isAppleSilicon = isAppleSilicon
        self.cpuBrand = cpuBrand
        self.ramGB = ramGB
        self.installedPackages = installedPackages
        self.recommendedMLX = recommendedMLX
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        os = c.decodeFlexibleString(.os)
        arch = c.decodeFlexibleString(.arch)
        isAppleSilicon = c.decodeFlexibleBool(.isAppleSilicon, default: false)
        cpuBrand = c.decodeFlexibleString(.cpuBrand)
        ramGB = c.decodeFlexibleDouble(.ramGB) ?? 0

        if let map = try? c.decode([String: Bool].self, forKey: .installedPackages) {
            installedPackages = map
        } else if let list = try? c.decode([String].self, forKey: .installedPackages) {
            installedPackages = Dictionary(uniqueKeysWithValues: list.map { ($0, true) })
        } else if let map = try? c.decode([String: Bool].self, forKey: .packages) {
            installedPackages = map
        } else {
            installedPackages = [:]
        }

        if let rec = try? c.decodeIfPresent(RecommendedMLXModel.self, forKey: .recommendedMLX) {
            recommendedMLX = rec
        } else if let rec = try? c.decodeIfPresent(RecommendedMLXModel.self, forKey: .mlxRecommendation) {
            recommendedMLX = rec
        } else {
            let modelStr = c.decodeFlexibleString(.recommendedMLXModel)
            recommendedMLX = modelStr.isEmpty ? nil : RecommendedMLXModel(model: modelStr)
        }
    }

    public func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encode(os, forKey: .os)
        try c.encode(arch, forKey: .arch)
        try c.encode(isAppleSilicon, forKey: .isAppleSilicon)
        try c.encode(cpuBrand, forKey: .cpuBrand)
        try c.encode(ramGB, forKey: .ramGB)
        try c.encode(installedPackages, forKey: .installedPackages)
        try c.encodeIfPresent(recommendedMLX, forKey: .recommendedMLX)
    }
}

public struct AIEndpointInfo: Codable, Sendable, Equatable, Identifiable {
    public var id: String { url }
    public var url: String
    public var kind: String
    public var reachable: Bool
    public var models: [String]
    public var latencyMs: Double

    enum CodingKeys: String, CodingKey {
        case url, kind, reachable, models
        case latencyMs = "latency_ms"
    }

    public init(
        url: String = "",
        kind: String = "",
        reachable: Bool = false,
        models: [String] = [],
        latencyMs: Double = 0
    ) {
        self.url = url
        self.kind = kind
        self.reachable = reachable
        self.models = models
        self.latencyMs = latencyMs
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        url = c.decodeFlexibleString(.url)
        kind = c.decodeFlexibleString(.kind)
        reachable = c.decodeFlexibleBool(.reachable, default: false)
        models = (try? c.decode([String].self, forKey: .models)) ?? []
        latencyMs = c.decodeFlexibleDouble(.latencyMs) ?? 0
    }
}

public struct CloudProvidersStatus: Codable, Sendable, Equatable {
    public var openai: Bool
    public var anthropic: Bool
    public var gemini: Bool

    public static let empty = CloudProvidersStatus()

    public init(openai: Bool = false, anthropic: Bool = false, gemini: Bool = false) {
        self.openai = openai
        self.anthropic = anthropic
        self.gemini = gemini
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        openai = c.decodeFlexibleBool(.openai, default: false)
        anthropic = c.decodeFlexibleBool(.anthropic, default: false)
        gemini = c.decodeFlexibleBool(.gemini, default: false)
    }
}

public struct AIConfigDTO: Codable, Sendable, Equatable {
    public var provider: String
    public var url: String
    public var model: String
    public var inspectModel: String
    public var autoInspectMinScore: Double
    public var embeddingBackend: String
    public var apiKeyEnv: String

    public static let defaults = AIConfigDTO()

    enum CodingKeys: String, CodingKey {
        case provider, url, model
        case inspectModel = "inspect_model"
        case autoInspectMinScore = "auto_inspect_min_score"
        case embeddingBackend = "embedding_backend"
        case apiKeyEnv = "api_key_env"
    }

    public init(
        provider: String = "auto",
        url: String = "http://127.0.0.1:8080",
        model: String = "",
        inspectModel: String = "",
        autoInspectMinScore: Double = 0,
        embeddingBackend: String = "auto",
        apiKeyEnv: String = ""
    ) {
        self.provider = provider
        self.url = url
        self.model = model
        self.inspectModel = inspectModel
        self.autoInspectMinScore = autoInspectMinScore
        self.embeddingBackend = embeddingBackend
        self.apiKeyEnv = apiKeyEnv
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        provider = c.decodeFlexibleString(.provider, default: "auto")
        url = c.decodeFlexibleString(.url)
        model = c.decodeFlexibleString(.model)
        inspectModel = c.decodeFlexibleString(.inspectModel)
        autoInspectMinScore = c.decodeFlexibleDouble(.autoInspectMinScore) ?? 0
        embeddingBackend = c.decodeFlexibleString(.embeddingBackend, default: "auto")
        apiKeyEnv = c.decodeFlexibleString(.apiKeyEnv)
    }
}

public struct AIStatusResponse: Codable, Sendable, Equatable {
    public var ok: Bool
    public var hardware: HardwareInfoDTO
    public var mlxSetupCommand: String
    public var endpoints: [AIEndpointInfo]
    public var cloudProviders: CloudProvidersStatus
    public var config: AIConfigDTO
    public var embeddings: EmbeddingStatsDTO
    public var inspectedCount: Int

    enum CodingKeys: String, CodingKey {
        case ok, hardware, endpoints, config, embeddings
        case mlxSetupCommand = "mlx_setup_command"
        case setupCommand = "setup_command"
        case cloudProviders = "cloud_providers"
        case inspectedCount = "inspected_count"
    }

    public init(
        ok: Bool = true,
        hardware: HardwareInfoDTO = .empty,
        mlxSetupCommand: String = "",
        endpoints: [AIEndpointInfo] = [],
        cloudProviders: CloudProvidersStatus = .empty,
        config: AIConfigDTO = .defaults,
        embeddings: EmbeddingStatsDTO = .empty,
        inspectedCount: Int = 0
    ) {
        self.ok = ok
        self.hardware = hardware
        self.mlxSetupCommand = mlxSetupCommand
        self.endpoints = endpoints
        self.cloudProviders = cloudProviders
        self.config = config
        self.embeddings = embeddings
        self.inspectedCount = inspectedCount
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        ok = c.decodeFlexibleBool(.ok, default: true)
        let hw = (try? c.decode(HardwareInfoDTO.self, forKey: .hardware)) ?? .empty
        hardware = hw
        let cmdPrimary = c.decodeFlexibleString(.mlxSetupCommand)
        let cmdAlt = c.decodeFlexibleString(.setupCommand)
        if !cmdPrimary.isEmpty {
            mlxSetupCommand = cmdPrimary
        } else if !cmdAlt.isEmpty {
            mlxSetupCommand = cmdAlt
        } else {
            mlxSetupCommand = hw.recommendedMLX?.setupCommand ?? ""
        }
        endpoints = (try? c.decode([AIEndpointInfo].self, forKey: .endpoints)) ?? []
        cloudProviders = (try? c.decode(CloudProvidersStatus.self, forKey: .cloudProviders)) ?? .empty
        config = (try? c.decode(AIConfigDTO.self, forKey: .config)) ?? .defaults
        embeddings = (try? c.decode(EmbeddingStatsDTO.self, forKey: .embeddings)) ?? .empty
        inspectedCount = c.decodeFlexibleInt(.inspectedCount) ?? 0
    }

    public func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encode(ok, forKey: .ok)
        try c.encode(hardware, forKey: .hardware)
        try c.encode(mlxSetupCommand, forKey: .mlxSetupCommand)
        try c.encode(endpoints, forKey: .endpoints)
        try c.encode(cloudProviders, forKey: .cloudProviders)
        try c.encode(config, forKey: .config)
        try c.encode(embeddings, forKey: .embeddings)
        try c.encode(inspectedCount, forKey: .inspectedCount)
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
