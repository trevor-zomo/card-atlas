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

/// A comparison lives only while the collector reviews this exact pair on one connection.
public struct CopyReview: Sendable, Hashable {
    public let scan, earlier: Card
    let clientID: UUID
    let libraryKey: String
    let scanVersion, earlierVersion: Int
    let candidates: [String]
    private let ownershipIssue: String?
    private let source: Source?

    private struct Source: Equatable, Sendable {
        let store: AppStore
        static func == (lhs: Self, rhs: Self) -> Bool { lhs.store === rhs.store }
    }

    init(_ scan: Card, earlier: Card, client: APIClient, scanVersion: Int, earlierVersion: Int,
         candidates: [String], store: AppStore? = nil, ownershipIssue: String? = nil) {
        source = store.map(Source.init)
        self.ownershipIssue = ownershipIssue
        self.scan = scan
        self.earlier = earlier
        clientID = client.instanceID
        libraryKey = client.libraryKey ?? ""
        self.scanVersion = scanVersion
        self.earlierVersion = earlierVersion
        self.candidates = candidates
    }

    @MainActor func recheck(using client: APIClient) throws {
        try source?.store.checkCopyReview(self, using: client)
    }

    // SwiftUI uses the complete comparison for identity. Any changed field drops the loaded faces and attestation.
    public func hash(into hasher: inout Hasher) {
        hasher.combine(clientID)
        hasher.combine(scan.id)
        hasher.combine(scan.editVersion)
        hasher.combine(scanVersion)
        hasher.combine(earlier.id)
        hasher.combine(earlier.editVersion)
        hasher.combine(earlierVersion)
        hasher.combine(ownershipIssue)
    }

    public var linkIssue: String? {
        if let issue = scan.positionIssue ?? earlier.positionIssue { return issue }
        if let ownershipIssue { return ownershipIssue }
        if let block = scan.rescanBlocked, !block.isEmpty { return block }
        if let block = earlier.rescanBlocked, !block.isEmpty { return block }
        guard scan.id != earlier.id, !scan.id.isEmpty, !earlier.id.isEmpty, scan.duplicate.isEmpty,
              !CardLogic.isRescan(earlier),
              scan.pendingMatch ? candidates.contains(earlier.id) : scan.sameAs == earlier.id else {
            return "Check the current original in Rescan Center before linking."
        }
        guard !libraryKey.isEmpty, let edit = scan.editVersion, !edit.isEmpty,
              let prior = earlier.editVersion, !prior.isEmpty else {
            return "Refresh both records on the current library before linking."
        }
        for card in [scan, earlier] {
            let front = card.frontFile.trimmingCharacters(in: .whitespacesAndNewlines)
            let back = card.backFile.trimmingCharacters(in: .whitespacesAndNewlines)
            if front.isEmpty || back.isEmpty || front == back || card.gradeReview?.action == "verify" {
                return "Check both faces of \(card.id) in Scan repair before linking."
            }
        }
        guard !scan.cardCode.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty,
              scan.cardCode == earlier.cardCode else {
            return "Check both identities before linking. You can still keep separate copies."
        }
        return nil
    }

    public struct Approval: Sendable {
        public let review: CopyReview
        fileprivate init(_ review: CopyReview) { self.review = review }
    }

    public struct Faces {
        private var displayed: CopyReview?
        private var ready = Set<String>()

        public init() {}

        public mutating func show(_ pair: CopyReview, cardID: String, side: RepairSide, available: Bool) {
            guard cardID == pair.scan.id || cardID == pair.earlier.id else { return }
            if displayed != pair {
                displayed = pair
                ready.removeAll()
            }
            let key = (cardID == pair.scan.id ? "scan-" : "earlier-") + side.rawValue
            if available { ready.insert(key) }
            else { ready.remove(key) }
        }

        public func canConfirm(_ pair: CopyReview) -> Bool {
            displayed == pair && pair.linkIssue == nil && ready.count == 4
        }

        /// Called by the individual physical-copy confirmation, never by image matching or a bulk action.
        public func confirm(_ pair: CopyReview, physicallyVerified: Bool) -> Approval? {
            guard physicallyVerified && canConfirm(pair) else { return nil }
            return Approval(pair)
        }
    }
}

extension Card {
    public var repeatedFileNotice: String? {
        guard duplicate.isEmpty, let id = sameFilesAs, !id.isEmpty, id != cardId else { return nil }
        let notice = "Both original files also appear on \(id). Matching files cannot identify a physical copy. "
        if !sameAs.isEmpty && id != sameAs {
            return notice + "The design suggests \(sameAs), a different record. Check all three before deciding."
        }
        return notice + "Verify the physical card before linking."
    }
}

extension AppStore {
    public func reviewableIdentity(for id: String) -> IdentityItem? {
        guard let card = card(withId: id), card.canRepairScans, sharedImageIssue(for: id) == nil else { return nil }
        return state.identityQueue?.items.first { $0.id == id && $0.sharedImage != true }
    }

    /// A queue refresh can change ownership without changing either card record.
    public func sharedImageIssue(for id: String) -> String? {
        let item = state.home?.inbox?.items.first { $0.id == id && $0.needsSeparateImages }
        let held = state.identityQueue?.items.first {
            $0.id == id && $0.sharedImage == true
        }
        guard item != nil || held != nil else { return nil }
        if held?.pageDispute == true, let message = held?.imageHoldMessage { return "\(id) · \(message)" }
        let label = item?.sharedFaces.flatMap { $0.isEmpty ? nil : $0 } ?? id
        return "\(label) · Restore separate images before confirming the identity or linking scans."
    }

    public func copyReview(_ scan: Card, earlier: Card) -> CopyReview? {
        guard let client, connectionStatus.isOnline, card(withId: scan.id) == scan,
              card(withId: earlier.id) == earlier else { return nil }
        let match = state.rescanCenter?.first { $0.id == scan.id && $0.kind == .match }
        return CopyReview(scan, earlier: earlier, client: client, scanVersion: imageVersions[scan.id] ?? 0,
                          earlierVersion: imageVersions[earlier.id] ?? 0, candidates: match?.candidates ?? [], store: self,
                          ownershipIssue: sharedImageIssue(for: scan.id) ?? sharedImageIssue(for: earlier.id))
    }

    /// Check again inside the queued write, including face versions and the current match list.
    public func checkCopyReview(_ review: CopyReview, using client: APIClient) throws {
        guard isCurrent(client), copyReview(review.scan, earlier: review.earlier) == review else {
            throw APIError.httpError(409, "These scans changed. Review both cards again before saving.")
        }
    }
}
