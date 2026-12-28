import Foundation

/// Keep the original server version and the in-progress form together, even during a library refresh.
public struct CardEditDraft {
    public private(set) var card: Card
    public var values: Card

    public init(_ card: Card) {
        self.card = card
        values = card
        if values.status.isEmpty { values.status = "ok" }
    }

    public struct Edit: Identifiable {
        public let id, label, draft: String
        public let path: WritableKeyPath<Card, String>

        public func display(_ text: String) -> String {
            if text.isEmpty { return "—" }
            if id.hasPrefix("price_") || id == "value", let amount = Double(text) { return CardLogic.formatMoney(amount) }
            if ["player", "team", "brand"].contains(id) { return CardLogic.nice(text) }
            return text
        }
    }

    // Always compute the patch relative to the card that populated the form. Retrying
    // with a newer version must never write over fields the collector didn't touch.
    public var edits: [Edit] {
        let fields: [(String, String, WritableKeyPath<Card, String>)] = [
            ("player", "Player", \.player),
            ("year", "Year", \.year),
            ("card_number", "Card number", \.cardNumber),
            ("brand", "Maker", \.brand),
            ("team", "Team", \.team),
            ("player_position", "Position", \.playerPosition),
            ("status", "Scan", \.status),
            ("note", "Notes", \.note),
            ("price_ungraded", "Ungraded", \.priceUngraded),
            ("price_psa1", "PSA 1", \.pricePsa1),
            ("price_psa2", "PSA 2", \.pricePsa2),
            ("price_psa3", "PSA 3", \.pricePsa3),
            ("price_psa4", "PSA 4", \.pricePsa4),
            ("price_psa5", "PSA 5", \.pricePsa5),
            ("price_psa6", "PSA 6", \.pricePsa6),
            ("price_psa7", "PSA 7", \.pricePsa7),
            ("price_psa8", "PSA 8", \.pricePsa8),
            ("price_psa9", "PSA 9", \.pricePsa9),
            ("price_psa10", "PSA 10", \.pricePsa10),
            ("value", "My own value", \.value),
            ("rarity", "Rarity", \.rarity),
            ("category", "Category", \.category),
            ("miscut", "Physical cut", \.miscut),
            ("protection", "Image protection", \.protection),
        ]
        return fields.compactMap { key, label, path in
            let trimmed = values[keyPath: path].trimmingCharacters(in: .whitespacesAndNewlines)
            let original = key == "status" && card.status.isEmpty ? "ok" : card[keyPath: path]
            return trimmed == original ? nil : Edit(id: key, label: label, draft: trimmed, path: path)
        }
    }

    private func isIdentity(_ key: String) -> Bool {
        ["player", "brand", "year", "card_number"].contains(key)
    }

    public var needsPairReview: Bool {
        edits.contains { isIdentity($0.id) || $0.id == "team" || $0.id == "player_position" }
    }

    public func identity(over fields: IdentityFields) -> IdentityFields? {
        let changes = edits.filter { isIdentity($0.id) }
        guard !changes.isEmpty else { return nil }
        let diff = Dictionary(uniqueKeysWithValues: changes.map { ($0.id, $0.draft) })
        return IdentityFields(year: diff["year"] ?? fields.year, brand: diff["brand"] ?? fields.brand,
                              number: diff["card_number"] ?? fields.number, player: diff["player"] ?? fields.player)
    }

    /// A confirmed identity may update prices. Only carry over fields the collector actually touched.
    /// Return true when a carried field also changed on the server and needs comparison.
    public mutating func confirmed(_ latest: Card) -> Bool {
        guard latest.id == card.id else { return false }
        let remaining = edits.filter { !isIdentity($0.id) }
        var next = CardEditDraft(latest)
        var conflict = false
        for edit in remaining {
            let saved = latest[keyPath: edit.path]
            if saved != card[keyPath: edit.path] && saved != edit.draft { conflict = true }
            next.values[keyPath: edit.path] = edit.draft
        }
        self = next
        return conflict
    }
}

/// A duplicate decision covers exactly the copies the collector saw at the first tap.
public struct DuplicateSelection: Equatable, Sendable {
    let source, libraryKey: String
    let versions: [String: String]

    public init?(cards: [Card], source: String, libraryKey: String?) {
        guard let libraryKey, !libraryKey.isEmpty, !cards.isEmpty else { return nil }
        var versions: [String: String] = [:]
        for card in cards {
            guard CardLogic.isUndecidedDuplicate(card), let version = card.editVersion, !version.isEmpty,
                  versions[card.cardId] == nil else { return nil }
            versions[card.cardId] = version
        }
        self.versions = versions
        self.source = source
        self.libraryKey = libraryKey
    }
}
