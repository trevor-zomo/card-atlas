import Foundation

// MARK: - Price Guide, Checklist & Set Inventory Models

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

// MARK: - Upload Payload

public struct CardUploadItem: Encodable, Sendable {
    public var front: String
    public var back: String?

    public var replacement: Bool?

    init(_ card: CapturedCard) {
        self.init(frontJPEG: card.front, backJPEG: card.back)
        replacement = card.replacement
    }

    public init(frontJPEG: Data, backJPEG: Data? = nil) {
        self.front = frontJPEG.base64EncodedString()
        self.back = backJPEG?.base64EncodedString()
    }
}
