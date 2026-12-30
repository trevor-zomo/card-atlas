import Foundation

public struct QuickReviewSummary: Codable, Equatable, Sendable {
    public let version, loadID: String
    public let count, reviewed: Int
    enum CodingKeys: String, CodingKey { case version, count, reviewed, loadID = "load_id" }
}

public enum QuickChoice: String, Decodable, Sendable {
    case clear = "", confirm, later
}

public struct QuickCandidate: Identifiable, Decodable, Sendable {
    public let id, version, year, brand, player, number, ungraded, frontName, printedNumber: String
    public let choice: QuickChoice
    enum CodingKeys: String, CodingKey {
        case id = "card_id", version, year, brand, player, number = "card_number", ungraded, choice
        case frontName = "front_name", printedNumber = "printed_number"
    }
}

public struct QuickScans: Decodable, Sendable {
    /// Fractions of the upright preview, with the origin at the top left.
    public struct Box: Decodable, Sendable {
        public let x, y, width, height: Double
    }
    public struct Face: Decodable, Sendable {
        public let jpeg: Data
        public let box: Box?
    }
    public let front, back: Face
}

public struct QuickSession: Decodable, Sendable {
    public let version, loadID: String
    public let items: [QuickCandidate]
    public let activityID: String?
    public let confirmed: [String]?
    public let priced, later, remaining: Int?

    enum CodingKeys: String, CodingKey {
        case version, items, confirmed, priced, later, remaining, loadID = "load_id", activityID = "activity_id"
    }
    public var marked: [QuickCandidate] { items.filter { $0.choice != .clear } }
    public func next(after index: Int) -> Int? {
        items.indices.first { $0 > index && items[$0].choice == .clear }
            ?? items.firstIndex { $0.choice == .clear }
    }
}

public enum QuickAction: Sendable {
    case open, start(size: Int, loadID: String), mark(String, QuickChoice), discard, finish
}

public struct RepairSuggestion: Decodable, Sendable {
    public struct Move: Identifiable, Decodable, Sendable {
        public var id: String { target.id }
        public let sourceID, reason, year, brand, player, number, ungraded: String
        public let target: RepairScan
        /// Older servers may have only the nested target. If both IDs are present, they must agree.
        public var targetID: String?
        enum CodingKeys: String, CodingKey {
            case sourceID = "source_id", targetID = "target_id", reason, year, brand, player, number, ungraded, target
        }
    }
    public let title, key, reason, missingID, displacedID: String
    public let moves: [Move]
    enum CodingKeys: String, CodingKey {
        case title, key, reason, moves, missingID = "missing_id", displacedID = "displaced_id"
    }
}

public struct GradeDraftSummary: Codable, Equatable, Sendable {
    public let count: Int
}

public struct GradeDecision: Identifiable, Decodable, Sendable {
    public struct Inspection: Decodable, Sendable {
        public static let areas = ["corners", "edges", "surface", "scratches", "creases", "gloss"]
        public let checks: [String: String]
        public let handling: String?
        public let note: String
        public let stale: Bool
    }
    public struct Scenario: Identifiable, Decodable, Sendable {
        public var id: Int { grade }
        public let grade: Int
        public let price, net, gain: Int?
        public let aboveLimit: Bool
        enum CodingKeys: String, CodingKey {
            case grade, price, net, gain, aboveLimit = "above_limit"
        }
    }
    public let id, editVersion, group, reason: String
    public let inFocus, queued: Bool
    public let inspection: Inspection
    public let copies: PhysicalCopies?
    public let raw, gain, breakEven, targetGrade: Int?
    public let cost: Int
    public let ladder: [Scenario]
    enum CodingKeys: String, CodingKey {
        case id = "card_id", editVersion = "edit_version", group, reason, inFocus = "in_focus", queued, inspection
        case copies, raw, cost, gain, breakEven = "break_even", targetGrade = "target_grade", ladder
    }
    public static let groups = ["focus", "ready", "inspect", "rescan", "price", "raw", "hold", "recorded", "all"]
    public static func title(_ key: String) -> String {
        switch key {
        case "focus": "Opportunities"
        case "ready": "Ready to consider"
        case "inspect": "Inspect in hand"
        case "rescan": "Rescan first"
        case "price": "Price needed"
        case "raw": "Keep raw"
        case "hold": "Check details"
        case "recorded": "At PSA or returned"
        default: "All copies"
        }
    }
    public var canAdd: Bool { !queued && group != "hold" && group != "recorded" }

    /// A cached planner response may predate a missing scan, a new review or a price edit.
    public func supportsProceeds(for card: Card) -> Bool {
        guard card.id == id, !editVersion.isEmpty, card.editVersion == editVersion,
              ["ready", "raw", "inspect"].contains(group), gain != nil, (0...100_000_000_000).contains(cost),
              card.submissionEligible == true, card.hasSubmissionQuote, !card.aiGradingPaused,
              (card.gradingStatus ?? "").isEmpty, let review = card.gradeReview, review.aiPaused == false,
              !["verify", "rescan", "measure"].contains(review.action), !review.conflict,
              review.frontCorners == 4, review.backCorners == 4, let ceiling = card.priceCeiling,
              (1...10).contains(ceiling), let raw, raw == CardLogic.cents(card.rawQuoteAmount) else { return false }
        return ladder.allSatisfy { row in
            guard (1...10).contains(row.grade) else { return false }
            let current = CardLogic.cents(CardLogic.amount(card.gradeQuotes[row.grade - 1]))
            guard row.price == current, row.aboveLimit || row.grade <= ceiling else { return false }
            if row.aboveLimit { return true }
            guard let price = row.price else { return row.net == nil && row.gain == nil }
            return price > 0 && row.net == price - cost && row.gain == price - cost - raw
        }
    }

    public func aboveLimit(_ row: Scenario, for card: Card) -> Bool {
        row.aboveLimit || row.grade > (card.priceCeiling ?? 10)
    }

    public func matches(_ key: String, card: Card? = nil, ownershipHeld: Bool = false) -> Bool {
        if card?.hasGradingConflict == true || card?.hasPositionConflict == true
            || card?.hasSharedImage == true || ownershipHeld || card?.gradeReview?.action == "verify" {
            return key == "all" || key == "hold"
        }
        return key == "all" || (key == "focus" ? inFocus : key == group)
    }
}

/// Amounts use integer cents. Missing quotes stay nil even if a lower grade is priced.
public struct GradeDraft: Decodable, Sendable {
    public let ids, proposed, changed, blocked: [String]
    public let budget, remaining, gain: Int?
    public let shipping, insurance, total, fees: Int
    public let canQueue: Bool
    enum CodingKeys: String, CodingKey {
        case ids, proposed, changed, blocked, budget, remaining, gain, shipping, insurance, total, fees
        case canQueue = "can_queue"
    }

    public static func cents(_ text: String) -> Int? {
        let value = text.trimmingCharacters(in: .whitespacesAndNewlines).replacingOccurrences(of: ",", with: ".")
        guard value.wholeMatch(of: /(?:[0-9]{1,6}(?:\.[0-9]{0,2})?|\.[0-9]{1,2})/) != nil else { return nil }
        let parts = value.split(separator: ".", omittingEmptySubsequences: false)
        let dollars = Int(parts[0]) ?? 0
        let cents = parts.count == 2 ? Int((parts[1] + "00").prefix(2)) ?? 0 : 0
        return dollars * 100 + cents
    }
}

public struct GradeOutcomes: Decodable, Sendable {
    public struct Comparison: Decodable, Sendable {
        public let cardID, year, player, number, model, actual, date: String
        public let predicted: Int?
        public let difference: Double?
        enum CodingKeys: String, CodingKey {
            case cardID = "card_id", year, player, number, model, actual, date, predicted, difference
        }
    }
    public struct Pattern: Decodable, Sendable, Hashable {
        public let model, direction: String
        public let count: Int
    }
    public let comparisons: [Comparison]
    public let high, low, exact: Int
    public let recurring: [Pattern]
}

public struct GradingCenter: Decodable, Sendable {
    public let version, activityID: String
    public let fee, target: Int
    public let items: [GradeDecision]
    public let plan: GradeDraft
    public let outcomes: GradeOutcomes
    enum CodingKeys: String, CodingKey { case version, activityID = "activity_id", fee, target, items, plan, outcomes }
    public func decision(_ id: String) -> GradeDecision? { items.first { $0.id == id } }
}

public enum GradingCenterAction: Sendable {
    case open, inspect(String, checks: [String: String], note: String)
    case costs(budget: Int, shipping: Int, insurance: Int)
    case add(String), remove(String), recheck(String), propose, queue([String])

    public func affectedIDs(proposed: [String]) -> Set<String> {
        switch self {
        case .add(let id), .recheck(let id), .inspect(let id, _, _): [id]
        case .propose: Set(proposed)
        case .queue(let selected): Set(selected)
        case .open, .costs, .remove: []
        }
    }

    /// Recheck the current cards after a draft or confirmation has been shown.
    public func blockedByGradingConflict(in cards: [Card], proposed: [String]) -> Bool {
        let ids = affectedIDs(proposed: proposed)
        guard !ids.isEmpty else { return false }
        return cards.contains { ids.contains($0.cardId) && $0.hasGradingConflict }
    }
}

/// Presentation state for one row in the Grading Center list or draft.
public struct GradingRowPresentation: Equatable, Sendable {
    public let group: String
    public let held: Bool
    public let reason: String
    public let showQuoteSummary: Bool
}

/// Live copy-comparison projection for GradingDecisionView, discarding stale leaders,
/// limits, measured counts and limit reasons whenever a member copy becomes held or changes.
public struct CopyComparisonPresentation: Equatable, Sendable {
    public struct Entry: Equatable, Sendable, Identifiable {
        public let id: String
        public let isCurrent: Bool
        public let isLeader: Bool
        public let ceiling: Int?
        public let subtitle: String
    }

    public let title: String
    public let leaders: [String]
    public let limit: Int?
    public let measuredCount: Int
    public let totalCount: Int
    public let entries: [Entry]
}

extension AppStore {
    public func gradingBlockReason(for action: GradingCenterAction, proposed: [String]) -> String? {
        let ids = action.affectedIDs(proposed: proposed)
        guard !ids.isEmpty else { return nil }
        if state.cards.contains(where: { ids.contains($0.cardId) && $0.hasGradingConflict }) {
            return "Check the original PSA submission before changing this grading plan."
        }
        for id in ids {
            if let issue = sharedImageIssue(for: id) { return issue }
            if hasVerifyHold(for: id) {
                return "Compare both faces in Scan repair before changing this grading plan."
            }
            if let issue = positionConflictIssue(for: id) { return issue }
        }
        return nil
    }

    public func decisionHoldReason(for id: String) -> String? {
        decisionHoldReason(for: id, card: nil)
    }

    public func decisionHoldReason(for card: Card) -> String? {
        decisionHoldReason(for: card.cardId, card: card)
    }

    private func decisionHoldReason(for id: String, card extraCard: Card?) -> String? {
        let current = extraCard ?? card(withId: id)
        if let issue = activePositionConflictIssue(for: id, card: extraCard) { return issue }
        if let issue = activeGradingConflictIssue(for: id, card: extraCard) { return issue }
        if let issue = extraCard.flatMap({ sharedImageIssue(for: $0) }) ?? sharedImageIssue(for: id) { return issue }
        if hasVerifyHold(for: id, card: extraCard) {
            if let current, current.gradeReview?.action == "verify" {
                return current.gradeReviewAdvice
            }
            if let stored = card(withId: id), stored.gradeReview?.action == "verify" {
                return stored.gradeReviewAdvice
            }
            return "Compare both images with the physical card before relying on these measurements."
        }
        return nil
    }

    public func hasDecisionHold(for id: String) -> Bool {
        decisionHoldReason(for: id) != nil
    }

    public func hasDecisionHold(for card: Card) -> Bool {
        decisionHoldReason(for: card) != nil
    }

    /// Evaluates a cached decision against the live library row (including cards moved out of
    /// `keptCards` by a live position conflict) and store-linked ownership/verify/position holds.
    public func matchesDecision(_ item: GradeDecision, group key: String) -> Bool {
        let live = card(withId: item.id)
        return item.matches(key, card: live, ownershipHeld: hasDecisionHold(for: item.id))
    }

    public func gradingRowPresentation(for item: GradeDecision, card: Card? = nil) -> GradingRowPresentation {
        let live = self.card(withId: item.id) ?? card
        let holdReason = live.flatMap { decisionHoldReason(for: $0) } ?? decisionHoldReason(for: item.id)
        let held = holdReason != nil
        let group = held ? "hold" : item.group
        let reason: String
        if let holdReason {
            reason = FeederReview.displayAdvice(holdReason)
        } else if let live, live.editVersion == item.editVersion, item.group == "inspect",
                  live.review.comparison?.aboveLimit == true, let detail = live.gradeReview?.limiter,
                  !detail.isEmpty {
            reason = FeederReview.displayAdvice(live.currentEvidenceNote(detail))
        } else {
            reason = FeederReview.displayAdvice(live?.currentEvidenceNote(item.reason) ?? item.reason)
        }
        return GradingRowPresentation(
            group: group,
            held: held,
            reason: reason,
            showQuoteSummary: !held
        )
    }

    public func copyComparisonPresentation(for copies: PhysicalCopies, currentCard: Card) -> CopyComparisonPresentation {
        var liveMeasured = [String: Int]()
        var entries = [CopyComparisonPresentation.Entry]()
        for id in copies.cardIDs {
            guard let other = card(withId: id) else { continue }
            let otherHeld = hasDecisionHold(for: other)
            var verifiedCeiling: Int?
            if !otherHeld, !other.aiGradingPaused, !CardLogic.isRescan(other),
               !other.hasInvalidMeasurementState, other.gradeReview?.conflict != true {
                let scanCap = Int(other.scanGrade.trimmingCharacters(in: .whitespacesAndNewlines))
                let reviewCap = other.gradeReview?.ceiling
                if let ceiling = reviewCap ?? scanCap, (1...10).contains(ceiling),
                   reviewCap == nil || scanCap == nil || reviewCap == scanCap {
                    liveMeasured[id] = ceiling
                    verifiedCeiling = ceiling
                }
            }
            let limitNote = activeScanLimitReason(for: other)
            let subtitle = [other.location?.title, limitNote.isEmpty ? nil : limitNote]
                .compactMap { $0 }
                .filter { !$0.isEmpty }
                .joined(separator: " · ")
            entries.append(CopyComparisonPresentation.Entry(
                id: id,
                isCurrent: id == currentCard.id,
                isLeader: false,
                ceiling: verifiedCeiling,
                subtitle: subtitle
            ))
        }

        let measuredCount = min(copies.measured, liveMeasured.count)
        let validLeaders: [String]
        let validLimit: Int?
        if let limit = copies.limit, (1...10).contains(limit),
           measuredCount >= 2, !copies.leaders.isEmpty,
           Set(copies.leaders).count == copies.leaders.count,
           Set(copies.leaders).isSubset(of: Set(copies.cardIDs)),
           copies.leaders.allSatisfy({ liveMeasured[$0] == limit }),
           liveMeasured.values.max() == limit,
           Set(liveMeasured.filter { $0.value == limit }.keys) == Set(copies.leaders) {
            validLeaders = copies.leaders
            validLimit = limit
        } else {
            validLeaders = []
            validLimit = nil
        }

        let leaderSet = Set(validLeaders)
        let finalizedEntries = entries.map { entry in
            CopyComparisonPresentation.Entry(
                id: entry.id,
                isCurrent: entry.isCurrent,
                isLeader: leaderSet.contains(entry.id),
                ceiling: entry.ceiling,
                subtitle: entry.subtitle
            )
        }

        let title: String
        if let validLimit, !validLeaders.isEmpty {
            title = validLeaders.count > 1 ? "Tied at \(validLimit)" : "Highest measured limit · \(validLimit)"
        } else {
            title = "Compare copies"
        }

        return CopyComparisonPresentation(
            title: title,
            leaders: validLeaders,
            limit: validLimit,
            measuredCount: measuredCount,
            totalCount: copies.cardIDs.count,
            entries: finalizedEntries
        )
    }
}
