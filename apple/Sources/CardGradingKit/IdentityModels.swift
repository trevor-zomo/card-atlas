import Foundation

public struct IdentityQueue: Codable, Sendable, Equatable {
    public let items: [IdentityItem]
    public let confirmed: Int
}

public struct IdentityItem: Codable, Sendable, Equatable, Identifiable {
    public enum Status: String, Codable, Sendable { case waiting, suggested, review, later }
    public var id: String { cardID }
    public let cardID, version: String
    public let status: Status
    public let read, canRead: Bool
    public let checkPair: Bool?
    enum CodingKeys: String, CodingKey {
        case cardID = "card_id", canRead = "can_read", checkPair = "check_pair", version, status, read
    }
}

public struct IdentityFields: Codable, Sendable, Equatable {
    public var year, brand, number, player: String

    enum CodingKeys: String, CodingKey { case year, brand, number = "card_number", player }

    public init(year: String, brand: String, number: String, player: String) {
        self.year = year
        self.brand = brand
        self.number = number
        self.player = player
    }

    public var setAndNumber: String {
        "\(SetInventory.title(year: year, brand: brand)) #\(number)"
    }

    var payload: [String: String] { ["year": year, "brand": brand, "card_number": number, "player": player] }
}

public struct IdentityCandidate: Decodable, Sendable, Identifiable {
    public let fields: IdentityFields
    public let ungraded: String
    public let reasons: [String]
    public var id: String { [fields.year, fields.brand, fields.number, fields.player].joined(separator: "|") }

    enum CodingKeys: String, CodingKey { case ungraded, reasons }
    public init(from decoder: Decoder) throws {
        fields = try IdentityFields(from: decoder)
        let c = try decoder.container(keyedBy: CodingKeys.self)
        ungraded = c.decodeFlexibleString(.ungraded)
        reasons = try c.decode([String].self, forKey: .reasons)
    }
}

public struct IdentityDetail: Decodable, Sendable {
    public struct BoxHint: Decodable, Sendable {
        public let year, brand: String
        public let count, total: Int
    }

    public let item: IdentityItem
    public let quick, clue: IdentityFields?
    public let fields: IdentityFields
    public let candidates: [IdentityCandidate]
    public let boxHint: BoxHint?
    public let size, source, warning: String
    public let facts: [String]
    public let frontRotation, backRotation: Int

    enum CodingKeys: String, CodingKey {
        case fields, candidates, quick, clue, size, source, warning, facts
        case boxHint = "box_hint", frontRotation = "front_rotation", backRotation = "back_rotation"
    }
    public init(from decoder: Decoder) throws {
        item = try IdentityItem(from: decoder)
        let c = try decoder.container(keyedBy: CodingKeys.self)
        fields = try c.decode(IdentityFields.self, forKey: .fields)
        quick = try c.decodeIfPresent(IdentityFields.self, forKey: .quick)
        clue = try c.decodeIfPresent(IdentityFields.self, forKey: .clue)
        candidates = try c.decode([IdentityCandidate].self, forKey: .candidates)
        boxHint = try c.decodeIfPresent(BoxHint.self, forKey: .boxHint)
        size = c.decodeFlexibleString(.size)
        source = c.decodeFlexibleString(.source)
        warning = c.decodeFlexibleString(.warning)
        facts = try c.decode([String].self, forKey: .facts)
        frontRotation = c.decodeFlexibleInt(.frontRotation) ?? 0
        backRotation = c.decodeFlexibleInt(.backRotation) ?? 0
    }
}

public enum IdentityDecision: Sendable {
    case confirm(IdentityFields)
    case later
    case resume
    case stage(DeviceCardReading)
}

public struct IdentityResult: Decodable, Sendable {
    public let confirmed: Bool
    public let price, priceNote: String
    public let activityID: String?
    enum CodingKeys: String, CodingKey { case confirmed, price, priceNote = "price_note", activityID = "activity_id" }
}
