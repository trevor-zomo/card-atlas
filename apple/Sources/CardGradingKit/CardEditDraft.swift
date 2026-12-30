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
            if card.hasSharedImage {
                return card.sharedImageNotice ?? "Restore separate images before confirming the identity or linking scans."
            }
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

    /// A legacy row may omit a count. When both sources provide one, they must agree.
    private func validCornerCount(_ value: String, review: Int?, missingImage: Bool) -> Bool {
        let raw = value.trimmingCharacters(in: .whitespacesAndNewlines)
        if let review, !(0...4).contains(review) { return false }
        if raw.isEmpty { return !missingImage || (review ?? 0) == 0 }
        guard let count = Int(raw), (0...4).contains(count), count == 0 || !missingImage else { return false }
        return review == nil || review == count
    }

    internal var measurementAdvice: String {
        if hasInvalidMeasurementState && !isProtected && !hasCutFlag
            && (gradeReview?.aiPaused != true || gradeReview?.action == "measure") {
            return "Check the saved images and measure again before using these readings."
        }
        return gradeReviewAdvice
    }

    /// True when the card's saved scan measurements themselves are missing, conflicting,
    /// or explicitly held for re-measurement (distinct from clean incomplete AI-paused corners).
    internal var hasInvalidMeasurementState: Bool {
        frontFile.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || hasContradictoryScanEvidence
    }

    /// A historic price calculation may lack both images. Actual scan evidence must agree
    /// with the available faces before it can influence estimates, lists or rankings.
    internal var hasContradictoryScanEvidence: Bool {
        let front = frontFile.trimmingCharacters(in: .whitespacesAndNewlines)
        let back = backFile.trimmingCharacters(in: .whitespacesAndNewlines)
        // Legacy list summaries had counts but omitted both paths and the review.
        // Keep their saved labels. A missing front still blocks using them in detail.
        let expectsImages = !front.isEmpty || !back.isEmpty || gradeReview != nil || backingSites?.isEmpty == false
        return (!back.isEmpty && (front.isEmpty || front == back))
            || !validCornerCount(cornersSeen, review: gradeReview?.frontCorners,
                                 missingImage: expectsImages && front.isEmpty)
            || !validCornerCount(backCornersSeen, review: gradeReview?.backCorners,
                                 missingImage: expectsImages && back.isEmpty)
            || gradeReview?.action == "measure"
            || measurementHold?.isEmpty == false
            || backingConflicts?.isEmpty == false
            || repeatedMarginReview?.isEmpty == false
            || backingClearanceReview?.isEmpty == false
            || submissionEvidenceReview?.isEmpty == false
            || hasUnverifiedCornerSites
            || (backingSites?.isEmpty == false && measuredBackingCount == nil)
    }

    /// Keep rescan links distinct from different copies of the same printing. The
    /// optional detail row may be newer than the library snapshot.
    fileprivate static func linkedOwnershipIDs(for id: String, in cards: [Card], extra: Card?) -> [String] {
        guard !id.isEmpty else { return [] }
        var ordered = [id]
        var seen: Set<String> = [id]
        var index = 0
        while index < ordered.count {
            let current = ordered[index]
            index += 1
            func include(_ row: Card) {
                guard row.duplicate == "rescan", !row.cardId.isEmpty, !row.sameAs.isEmpty else { return }
                if row.cardId == current && seen.insert(row.sameAs).inserted {
                    ordered.append(row.sameAs)
                } else if row.sameAs == current && seen.insert(row.cardId).inserted {
                    ordered.append(row.cardId)
                }
            }
            for row in cards where row.duplicate == "rescan" { include(row) }
            if let extra { include(extra) }
        }
        return ordered
    }

    /// Compact scan status summary for copy lists and comparisons, suppressing stale grades
    /// and corner counts whenever this card or a linked rescan peer is held.
    public func scanSummary(
        in cards: [Card],
        sharedIssue: String? = nil,
        positionIssue: String? = nil,
        verifyHold: Bool = false
    ) -> String {
        let ids = Set(Card.linkedOwnershipIDs(for: cardId, in: cards, extra: self))
        let members = [self] + cards.filter { ids.contains($0.cardId) }
        if positionIssue != nil || members.contains(where: \.hasPositionConflict) {
            return "Review feeder positions · grading paused"
        }
        if members.contains(where: \.hasGradingConflict) {
            return "Check PSA history"
        }
        let hasShared = sharedIssue != nil || members.contains(where: \.hasSharedImage)
        let hasVerify = verifyHold || members.contains(where: { $0.gradeReview?.action == "verify" })
        if hasShared || hasVerify {
            let originalPair = members.contains(where: { $0.pageDispute == true })
                || sharedIssue?.contains("original image") == true
            return originalPair ? "Check original pair · grading paused" : "Check both faces · grading paused"
        }
        var facts = [String]()
        if !ownGrade.isEmpty { facts.append("Your grade \(ownGrade)") }
        if aiGradingPaused || hasInvalidMeasurementState {
            facts.append("AI grading paused")
        } else {
            if hasAIGrade { facts.append("AI estimate \(aiGrade)") }
            facts.append(scanGrade.isEmpty ? "No scan limit" : "Scan limit \(scanGrade)")
        }
        if !hasLinkedScans(in: cards) && !isProtected && !hasCutFlag && !hasInvalidMeasurementState {
            let seen = Int(cornersSeen.trimmingCharacters(in: .whitespacesAndNewlines))
            if let seen, gradeReview?.frontCorners == nil || seen == gradeReview?.frontCorners {
                facts.append("\(seen)/4 front corners")
            }
            if let back = gradeReview?.backCorners,
               backCornersSeen.isEmpty || Int(backCornersSeen.trimmingCharacters(in: .whitespacesAndNewlines)) == back {
                facts.append("\(back)/4 back corners")
            }
        }
        return facts.joined(separator: " · ")
    }
}

/// Presentation state for the 4-corner loupe section. Keeps real corner magnification
/// available while hiding stale measurements whenever ownership or scan measurements are unavailable.
public struct CornerLoupePresentation: Equatable, Sendable {
    public let measurementsAvailable: Bool
    public let subtitle: String
    public let cornersSeenText: String?
    public let cornersComplete: Bool
}

/// Presentation state for front-face metrics shown beside scan comparison images.
public struct ScanMetricsPresentation: Equatable, Sendable {
    public let cardSizeLabel: String?
    public let leftRight: String?
    public let topBottom: String?
    public let cornerWearLabel: String?
    public let borderMarksLabel: String?
    public var centeringAvailable: Bool { leftRight != nil || topBottom != nil }
}

/// Presentation state for the expanded grade review panel, differentiating invalid ownership
/// or unavailable measurements from clean incomplete AI-paused scans with partial evidence.
public struct GradeReviewPresentation: Equatable, Sendable {
    public struct FactorDisplay: Equatable, Sendable, Identifiable {
        public let factor: GradeExplanation.Factor
        public let paused: Bool
        public let detail: String
        public let isBinding: Bool
        public var id: String { factor.id }
    }

    public let paused: Bool
    public let showScores: Bool
    public let showTipCounts: Bool
    public let backingCount: Int?
    public let visibleEvidenceLimit: Int?
    public let advice: String
    public let factors: [FactorDisplay]
}

extension AppStore {
    public func reviewableIdentity(for id: String) -> IdentityItem? {
        guard let card = card(withId: id), card.canRepairScans, sharedImageIssue(for: card) == nil else { return nil }
        return state.identityQueue?.items.first { $0.id == id && $0.sharedImage != true && $0.pageDispute != true }
    }

    private func linkedOwnershipIDs(for id: String, extraCard: Card? = nil) -> [String] {
        Card.linkedOwnershipIDs(for: id, in: state.cards, extra: extraCard)
    }

    private func sharedOwnershipStatus(for id: String, card extraCard: Card? = nil) -> (held: Bool, pageDispute: Bool, faces: String?, detailMessage: String?) {
        let ids = linkedOwnershipIDs(for: id, extraCard: extraCard)
        guard !ids.isEmpty else { return (false, false, nil, nil) }
        let inboxItems = state.home?.inbox?.items ?? []
        let identityItems = state.identityQueue?.items ?? []
        let cleanupStep = state.home?.cleanup?.current
        var held = false
        var pageDispute = false
        var faces: String?
        var directPageMessage: String?

        func acceptFaces(_ candidate: String?) {
            guard faces == nil, let trimmed = candidate?.trimmingCharacters(in: .whitespacesAndNewlines), !trimmed.isEmpty else { return }
            faces = trimmed
        }

        for memberID in ids {
            let cards = [extraCard?.cardId == memberID ? extraCard : nil, card(withId: memberID)].compactMap { $0 }
            for row in cards where row.hasSharedImage {
                held = true
                if row.pageDispute == true { pageDispute = true }
                acceptFaces(row.sharedFaces)
            }
            if let item = inboxItems.first(where: { $0.id == memberID && $0.needsSeparateImages }) {
                held = true
                if item.pageDispute == true { pageDispute = true }
                acceptFaces(item.sharedFaces)
            }
            if let identity = identityItems.first(where: { $0.id == memberID && ($0.sharedImage == true || $0.pageDispute == true) }) {
                held = true
                if identity.pageDispute == true {
                    pageDispute = true
                    if memberID == id, directPageMessage == nil { directPageMessage = identity.imageHoldMessage }
                }
            }
            if let cleanupStep,
               (cleanupStep.cardID == memberID || cleanupStep.scan.cardID == memberID),
               cleanupStep.scan.needsSeparateImages {
                held = true
                if cleanupStep.scan.pageDispute == true { pageDispute = true }
                acceptFaces(cleanupStep.scan.sharedFaces)
            }
        }
        return (held, pageDispute, faces, directPageMessage)
    }

    public func sharedFaces(for id: String, card extraCard: Card? = nil) -> String? {
        sharedOwnershipStatus(for: id, card: extraCard).faces
    }

    /// A queue refresh, card flag or linked partner can change ownership without changing this card record.
    public func sharedImageIssue(for id: String) -> String? {
        sharedImageIssue(for: id, card: nil)
    }

    public func sharedImageIssue(for card: Card) -> String? {
        sharedImageIssue(for: card.cardId, card: card)
    }

    private func sharedImageIssue(for id: String, card extraCard: Card?) -> String? {
        let status = sharedOwnershipStatus(for: id, card: extraCard)
        guard status.held else { return nil }
        let label = status.faces ?? id
        if status.pageDispute {
            if status.faces == nil, let message = status.detailMessage { return "\(id) · \(message)" }
            return "\(label) · An original image may belong to more than one pair. Compare both sides and check the original files."
        }
        return "\(label) · Restore separate images before confirming the identity or linking scans."
    }

    internal func linkedMembers(for id: String, card extraCard: Card? = nil) -> [Card] {
        let ids = linkedOwnershipIDs(for: id, extraCard: extraCard)
        var members = [Card]()
        for memberID in ids {
            if let extraCard, extraCard.cardId == memberID {
                members.append(extraCard)
            }
            if let stored = card(withId: memberID), stored != extraCard {
                members.append(stored)
            }
        }
        return members
    }

    public func positionConflictIssue(for id: String) -> String? {
        positionConflictIssue(for: id, card: nil)
    }

    public func positionConflictIssue(for card: Card) -> String? {
        positionConflictIssue(for: card.cardId, card: card)
    }

    /// A conflict may be reported only on a different member after the server
    /// removes a disputed rescan link from the displayed inventory.
    private func positionConflictSource(for id: String, card extraCard: Card?) -> Card? {
        let members = linkedMembers(for: id, card: extraCard)
        if let direct = members.first(where: \.hasPositionConflict) { return direct }
        let memberIDs = Set([id] + members.map(\.cardId))
        return state.cards.first { row in
            row.hasPositionConflict && row.positionReview?.members.contains {
                memberIDs.contains($0) || memberIDs.contains($0.trimmingCharacters(in: .whitespacesAndNewlines))
            } == true
        }
    }

    internal func positionConflictIssue(for id: String, card extraCard: Card?) -> String? {
        positionConflictSource(for: id, card: extraCard)?.positionIssue
    }

    public func positionConflictTargetID(for card: Card) -> String? {
        positionConflictSource(for: card.cardId, card: card)?.cardId
    }

    public func hasVerifyHold(for id: String) -> Bool {
        hasVerifyHold(for: id, card: nil)
    }

    public func hasVerifyHold(for card: Card) -> Bool {
        hasVerifyHold(for: card.cardId, card: card)
    }

    internal func hasVerifyHold(for id: String, card extraCard: Card?) -> Bool {
        if extraCard?.gradeReview?.action == "verify" { return true }
        return linkedMembers(for: id, card: extraCard).contains { $0.gradeReview?.action == "verify" }
    }

    /// True when the card or a linked rescan has an ownership, pair, position or PSA return hold.
    /// Distinct from clean incomplete AI-paused scans with valid ownership.
    public func hasMeasurementHold(for card: Card) -> Bool {
        positionConflictIssue(for: card) != nil
            || activeGradingConflictIssue(for: card) != nil
            || sharedImageIssue(for: card) != nil
            || card.hasSharedImage
            || hasVerifyHold(for: card)
            || card.hasInvalidMeasurementState
    }

    public func scanLimitReason(for card: Card) -> String {
        if let issue = positionConflictIssue(for: card) {
            return FeederReview.displayAdvice(issue)
        }
        if let issue = activeGradingConflictIssue(for: card) {
            return FeederReview.displayAdvice(issue)
        }
        if let issue = sharedImageIssue(for: card) {
            return FeederReview.displayAdvice(issue)
        }
        if hasVerifyHold(for: card) {
            if card.gradeReview?.action == "verify" {
                return FeederReview.displayAdvice(card.gradeReviewAdvice)
            }
            if let stored = self.card(withId: card.cardId), stored.gradeReview?.action == "verify" {
                return FeederReview.displayAdvice(stored.gradeReviewAdvice)
            }
            return "Compare both images with the physical card before relying on these measurements."
        }
        return card.hasInvalidMeasurementState ? FeederReview.displayAdvice(card.measurementAdvice) : card.scanLimitReason
    }

    public func scanSummary(for card: Card) -> String {
        card.scanSummary(
            in: state.cards,
            sharedIssue: sharedImageIssue(for: card),
            positionIssue: positionConflictIssue(for: card),
            verifyHold: hasVerifyHold(for: card)
        )
    }

    public func cornerLoupePresentation(for card: Card) -> CornerLoupePresentation {
        let held = hasMeasurementHold(for: card) || card.isProtected || card.hasCutFlag
        guard !held else {
            return CornerLoupePresentation(
                measurementsAvailable: false,
                subtitle: "Tap any corner to magnify",
                cornersSeenText: nil,
                cornersComplete: false
            )
        }
        let canSize = card.gradeReview?.explanation == nil || card.gradeReview?.dpi != nil
        let stats = [
            (!canSize || card.cornerWear.isEmpty) ? nil : "Worst corner \(card.cornerWear) mm",
            card.borderShare.map { "Border marks \($0)" },
        ].compactMap { $0 }.joined(separator: " \u{00b7} ")
        let seenCount = Int(card.cornersSeen.trimmingCharacters(in: .whitespacesAndNewlines))
        let reviewedFront = card.gradeReview?.frontCorners
        let countMatches = seenCount != nil && (reviewedFront == nil || seenCount == reviewedFront)
        let seenText = countMatches ? CardLogic.cornersSeenText(card) : nil
        return CornerLoupePresentation(
            measurementsAvailable: true,
            subtitle: stats.isEmpty ? "Tap any corner to magnify" : stats,
            cornersSeenText: seenText,
            cornersComplete: countMatches && seenCount == 4
        )
    }

    public func scanMetrics(for card: Card, turned: Bool = false) -> ScanMetricsPresentation {
        let held = hasMeasurementHold(for: card) || card.isProtected || card.hasCutFlag
        let size = card.cardSize.isEmpty ? nil : "\(CardLogic.nice(card.cardSize)) size"
        guard !held else {
            return ScanMetricsPresentation(
                cardSizeLabel: size,
                leftRight: nil,
                topBottom: nil,
                cornerWearLabel: nil,
                borderMarksLabel: nil
            )
        }
        let axes = card.currentCentering?.oriented(halfTurn: turned)
        let lr = axes.flatMap { $0.leftRight.isEmpty ? nil : $0.leftRight }
        let tb = axes.flatMap { $0.topBottom.isEmpty ? nil : $0.topBottom }
        let showWear = card.hasCompleteFaces
        let wear = showWear && !card.cornerWear.isEmpty ? "Corner wear \(card.cornerWear) mm" : nil
        let marks = showWear ? card.borderShare.map { "Border marks \($0)" } : nil
        return ScanMetricsPresentation(
            cardSizeLabel: size,
            leftRight: lr,
            topBottom: tb,
            cornerWearLabel: wear,
            borderMarksLabel: marks
        )
    }

    public func gradeReviewPresentation(for card: Card, review: GradeReview) -> GradeReviewPresentation {
        let posIssue = positionConflictIssue(for: card)
        let gradingIssue = activeGradingConflictIssue(for: card)
        let sharedIssue = sharedImageIssue(for: card)
        let verifyHold = review.action == "verify" || hasVerifyHold(for: card)
        let ownershipHeld = posIssue != nil || gradingIssue != nil || sharedIssue != nil || card.hasSharedImage || verifyHold
        let measurementsUnavailable = ownershipHeld
            || card.isProtected
            || card.hasCutFlag
            || review.action == "measure"
            || card.hasInvalidMeasurementState

        let paused = card.aiGradingPaused || measurementsUnavailable
        let verifyAdvice = (review.action == "verify" || card.gradeReview?.action == "verify")
            ? card.gradeReviewAdvice
            : "Compare both images with the physical card before relying on these measurements."
        let rawAdvice = posIssue ?? gradingIssue ?? sharedIssue ?? (verifyHold ? verifyAdvice : card.measurementAdvice)
        let advice = FeederReview.displayAdvice(rawAdvice)

        let visibleLimit = measurementsUnavailable ? nil : card.visibleEvidenceLimit
        let backingCount = (paused && !measurementsUnavailable) ? card.measuredBackingCount : nil

        let factors: [GradeReviewPresentation.FactorDisplay]
        if measurementsUnavailable {
            factors = []
        } else if let why = review.explanation {
            factors = why.factors.map { factor in
                let centeringHeld = factor.area == "centering" && card.currentCentering == nil
                let factorPaused = paused || centeringHeld
                let detail = centeringHeld
                    ? "Check both faces and the saved border measurements before using a split."
                    : card.currentEvidenceNote(factor.detail)
                return GradeReviewPresentation.FactorDisplay(
                    factor: factor,
                    paused: factorPaused,
                    detail: detail,
                    isBinding: !factorPaused && factor.binding
                )
            }
        } else {
            factors = []
        }

        return GradeReviewPresentation(
            paused: paused,
            showScores: !paused,
            showTipCounts: !measurementsUnavailable,
            backingCount: backingCount,
            visibleEvidenceLimit: visibleLimit,
            advice: advice,
            factors: factors
        )
    }

    public func gradeAction(for card: Card, expanded: Bool) -> GradeAction? {
        if activeGradingConflictIssue(for: card) != nil
            || positionConflictIssue(for: card) != nil { return nil }
        if sharedImageIssue(for: card) != nil || hasVerifyHold(for: card) {
            return card.canRepairScans ? .verify : nil
        }
        return card.gradeAction(expanded: expanded)
    }

    public func copyReview(_ scan: Card, earlier: Card) -> CopyReview? {
        guard let client, connectionStatus.isOnline, card(withId: scan.id) == scan,
              card(withId: earlier.id) == earlier,
              pendingReadIssue(for: scan.id) == nil, pendingReadIssue(for: earlier.id) == nil else { return nil }
        let match = state.rescanCenter?.first { $0.id == scan.id && $0.kind == .match }
        return CopyReview(scan, earlier: earlier, client: client, scanVersion: imageVersions[scan.id] ?? 0,
                          earlierVersion: imageVersions[earlier.id] ?? 0, candidates: match?.candidates ?? [], store: self,
                          ownershipIssue: decisionHoldReason(for: scan) ?? decisionHoldReason(for: earlier))
    }

    /// Check again inside the queued write, including face versions and the current match list.
    public func checkCopyReview(_ review: CopyReview, using client: APIClient) throws {
        if let issue = positionConflictIssue(for: review.scan) ?? positionConflictIssue(for: review.earlier) {
            throw APIError.httpError(409, issue)
        }
        guard isCurrent(client), copyReview(review.scan, earlier: review.earlier) == review else {
            throw APIError.httpError(409, "These scans changed. Review both cards again before saving.")
        }
    }
}
