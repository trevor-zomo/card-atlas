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

    public static func plainText(_ cards: [Self]) -> String {
        cards.map { "#\(GuideSet.numberKey($0.cardNumber).uppercased())  \(CardLogic.nice($0.player))" }.joined(separator: "\n")
    }

    public static func csv(_ cards: [Self]) -> String {
        func cell(_ field: String) -> String { "\"\(field.replacingOccurrences(of: "\"", with: "\"\""))\"" }
        let rows = cards.map { "\(cell($0.cardNumber)),\(cell($0.player))" }
        return (["card_number,player"] + rows).joined(separator: "\n") + "\n"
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
        let label = CardLogic.nice(brand)
            .replacing(#/\b(Nba|Nhl|Nfl|Mlb|Usfl|Ud|Sp|Spx\d+)\b/#) { $0.1.uppercased() }
            .replacing(#/\bSpx\b/#, with: "SPx")
            .replacing(#/\bSkybox\b/#, with: "SkyBox")
            .replacing("Be A Player", with: "Be a Player")
        return "\(year) \(label)".trimmingCharacters(in: .whitespaces)
    }

    public enum Order: String, CaseIterable, Sendable {
        case owned = "Most owned"
        case progress = "Most complete"
        case year = "Year"
        case value = "Highest value"
    }

    /// Keep Home's top sets and the Sets tab in the same order. Extra copies do not increase progress.
    public static func browse(_ sets: [Self], search: String = "", order: Order = .owned) -> [Self] {
        let words = search.split(whereSeparator: \.isWhitespace).map { GuideSet.makerKey(String($0)) }.filter { !$0.isEmpty }
        let matches = sets.filter { set in
            let key = GuideSet.makerKey(set.year + set.brand)
            return words.allSatisfy { key.contains($0) }
        }
        return matches.sorted { a, b in
            switch order {
            case .year, .owned: break
            case .value:
                if a.value != b.value { return a.value > b.value }
            case .progress:
                if (a.cardsCount == nil) != (b.cardsCount == nil) { return a.cardsCount != nil }
                if a.completionFraction != b.completionFraction { return a.completionFraction > b.completionFraction }
            }
            if order != .year && a.have != b.have { return a.have > b.have }
            return a.displayTitle.localizedStandardCompare(b.displayTitle) == .orderedAscending
        }
    }

    public func missingCards(matching search: String) -> [MissingCard] {
        let words = search.lowercased().split(whereSeparator: \.isWhitespace).filter { $0 != "#" }
        guard !words.isEmpty else { return missing }
        return missing.filter { card in
            words.allSatisfy { word in
                if word.first == "#" {
                    return GuideSet.numberKey(String(word)) == GuideSet.numberKey(card.cardNumber)
                }
                return (card.cardNumber + " " + card.player).lowercased().contains(word)
            }
        }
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
