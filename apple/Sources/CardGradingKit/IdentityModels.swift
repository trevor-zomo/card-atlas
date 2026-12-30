import Foundation

public struct IdentityQueue: Codable, Sendable, Equatable {
    public let items: [IdentityItem]
    public let confirmed: Int
    public internal(set) var localReader: Bool?
    public internal(set) var externalReader: Bool?
    public internal(set) var macReaderOnly: Bool?

    // Older servers advertised neither reader. Keep their existing library reader choice.
    public var allowsExternalReader: Bool {
        macReaderOnly != true && (externalReader ?? (localReader == nil))
    }

    enum CodingKeys: String, CodingKey {
        case items, confirmed, localReader = "local_reader", externalReader = "external_reader"
        case macReaderOnly = "mac_reader_only"
    }
}

extension IdentityQueue {
    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        items = try c.decode([IdentityItem].self, forKey: .items)
        confirmed = try c.decode(Int.self, forKey: .confirmed)
        localReader = c.contains(.localReader) ? (try? c.decode(Bool.self, forKey: .localReader)) == true : nil
        externalReader = c.contains(.externalReader) ? (try? c.decode(Bool.self, forKey: .externalReader)) == true : nil
        macReaderOnly = try? c.decode(Bool.self, forKey: .macReaderOnly)
        if c.contains(.macReaderOnly), macReaderOnly == nil { externalReader = false }
    }
}

public struct IdentityItem: Codable, Sendable, Equatable, Identifiable {
    public enum Status: String, Codable, Sendable { case waiting, suggested, review, later }
    public var id: String { cardID }
    public let cardID, version: String
    public let status: Status
    public let read, canRead: Bool
    public let checkPair: Bool?
    public internal(set) var canReadLocal: Bool?
    public internal(set) var sharedImage: Bool?
    public internal(set) var pageDispute: Bool?

    public var imageHoldMessage: String? {
        if pageDispute == true {
            return "An original image may belong to more than one pair. Compare both sides and check the original files."
        }
        return sharedImage == true
            ? "These scans share a file. Check both cards and restore separate images before editing."
            : nil
    }
    enum CodingKeys: String, CodingKey {
        case cardID = "card_id", canRead = "can_read", checkPair = "check_pair", version, status, read
        case canReadLocal = "can_read_local", sharedImage = "shared_image", pageDispute = "page_dispute"
    }

    /// The queue can advertise a Mac read even when the detail view omits that flag.
    public func matchesDetail(_ detail: IdentityItem?) -> Bool {
        guard var detail else { return false }
        detail.canReadLocal = canReadLocal
        return self == detail
    }

    public func canEdit(_ detail: IdentityItem?) -> Bool {
        sharedImage != true && matchesDetail(detail)
    }
}

extension IdentityItem {
    private enum Ownership: String, CodingKey { case faces = "shared_faces" }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        cardID = try c.decode(String.self, forKey: .cardID)
        version = try c.decode(String.self, forKey: .version)
        status = try c.decode(Status.self, forKey: .status)
        read = try c.decode(Bool.self, forKey: .read)
        canRead = try c.decode(Bool.self, forKey: .canRead)
        checkPair = try c.decodeIfPresent(Bool.self, forKey: .checkPair)
        // Earlier servers omit this flag. A malformed ownership claim must stay on hold.
        let faces = try decoder.container(keyedBy: Ownership.self)
        pageDispute = c.contains(.pageDispute) && (try? c.decode(Bool.self, forKey: .pageDispute)) != false ? true : nil
        if pageDispute == true ||
            (faces.contains(.faces) && (try? faces.decode(String.self, forKey: .faces))?.isEmpty != true) {
            sharedImage = true
        } else {
            sharedImage = c.contains(.sharedImage) ? (try? c.decode(Bool.self, forKey: .sharedImage)) != false : nil
        }
        canReadLocal = c.contains(.canReadLocal) ? (try? c.decode(Bool.self, forKey: .canReadLocal)) == true : nil
    }
}

/// The exact saved queue rows shown when the operator chooses the library Mac.
public struct MacIdentityRead: Equatable, Sendable {
    struct Target: Equatable, Sendable {
        let cardID, version: String
    }
    let clientID: UUID
    let snapshot: Int
    let scope, batch: String
    let targets: [Target]
    let more: Bool
    public let single: Bool
    struct Rescan: Equatable, Sendable {
        let originalID: String
        let step: String?
    }
    var rescan: Rescan? = nil

    public var label: String {
        if rescan != nil { return "Read rescan on Mac" }
        let count = more ? "first 500" : String(targets.count)
        return single ? "Read & price this card on Mac" : "Read & price \(count) unread on Mac"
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
    public let sharedFaces: String?
    public var imageHoldMessage: String? {
        guard let fallback = item.imageHoldMessage else { return nil }
        return warning.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ? fallback : warning
    }
    public let facts: [String]
    public let frontRotation, backRotation: Int

    enum CodingKeys: String, CodingKey {
        case fields, candidates, quick, clue, size, source, warning, facts
        case boxHint = "box_hint", frontRotation = "front_rotation", backRotation = "back_rotation"
        case sharedFaces = "shared_faces"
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
        sharedFaces = try c.decodeIfPresent(String.self, forKey: .sharedFaces)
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
    public let cardID: String?
    public let confirmed: Bool
    public let price, priceNote: String
    public let activityID: String?
    enum CodingKeys: String, CodingKey { case cardID = "card_id", confirmed, price, priceNote = "price_note", activityID = "activity_id" }
}
