import Foundation

/// The original chosen by the collector, frozen before capture and retained through offline retries.
public struct RescanTarget: Codable, Sendable, Equatable, Identifiable {
    public var id: String { step ?? cardID }
    public let cardID: String
    public let batch: String
    public let code: String
    public let stamp: String
    public let library: String
    /// Omitted on an ordinary second look and on captures queued by older versions.
    public let step: String?

    public init(_ card: Card, library: String, step: String? = nil) {
        cardID = card.cardId
        batch = card.batch
        code = card.cardCode
        stamp = card.scannedAt
        self.library = library
        self.step = step
    }
}

public struct RescanItem: Codable, Sendable, Equatable, Identifiable {
    public enum Kind: String, Codable, Sendable { case capture, match }
    public var id: String { cardID }
    public let cardID: String
    public let kind: Kind
    public var pulled: Bool
    public let requested: Bool
    public let priority: Int
    public let locations: [String]
    public let reason: String
    public let targetID: String
    public let candidates: [String]
    public var facts: [String]?

    enum CodingKeys: String, CodingKey {
        case kind, pulled, requested, priority, locations, reason, candidates, facts
        case cardID = "card_id", targetID = "target_id"
    }

    public var group: String {
        switch priority {
        case 0: "Rescan first"
        case 1: "Check the cut"
        case 2: "Check the evidence"
        case 3: "High priority"
        case 4: "Next scans"
        case 5: "When convenient"
        default: "Check match"
        }
    }

    public var locationSummary: String {
        Self.locationSummary(locations)
    }

    public static func locationSummary(_ locations: [String]) -> String {
        let sides = ["front", "back"].compactMap { side -> String? in
            let names = locations.filter { $0.hasPrefix(side + " ") }.map { String($0.dropFirst(side.count + 1)) }
            if names.isEmpty { return nil }
            let allFour = names.count == 4 && names.allSatisfy { $0.hasSuffix(" corner") }
            return side.capitalized + " · " + (allFour ? "all four corners" : names.joined(separator: ", "))
        }
        return sides.isEmpty ? locations.joined(separator: " · ") : sides.joined(separator: " / ")
    }
}

public enum RescanAction: String, Sendable { case start, accept, skip, aside, retry, end, close }

/// A snapshot can be displayed offline. Actions must carry the version the collector saw.
public struct RescanSession: Codable, Sendable, Equatable {
    public struct Request: Codable, Sendable, Equatable {
        public enum Phase: String, Codable, Sendable {
            case ready, changed, multiple, identify, compare, separate, result
        }
        public let cardID: String
        public let phase: Phase
        public let reason, message, oldFront, oldBack: String
        public let locations: [String]
        public let old, new: Int?
        public let front, back, level, state, scanID, runID: String?
        public let missing: [String]?
        public let ok: Bool?
        public let feederAllowed: Bool?
        public let backed: Int?
        public let jpegReview: [String]?

        enum CodingKeys: String, CodingKey {
            case cardID = "card_id", oldFront = "old_front", oldBack = "old_back"
            case scanID = "scan_id", runID = "run_id"
            case phase, reason, message, locations, old, new, front, back, level, state, missing, ok
            case feederAllowed = "feeder_allowed"
            case backed, jpegReview = "jpeg_review"
        }
    }

    public struct Outcome: Codable, Sendable, Equatable, Identifiable {
        public var id: String { cardID }
        public let cardID, action: String
        public let scanID: String?
        public let old, new: Int?
        enum CodingKeys: String, CodingKey { case cardID = "card_id", scanID = "scan_id", action, old, new }
    }
    public let step, version: String
    public let total, done, accepted, skipped, aside, retries: Int
    public let current: Request?
    public let outcomes: [Outcome]
}

public struct PullResult: Decodable, Sendable {
    public let cardID: String
    public let pulled: Bool
    enum CodingKeys: String, CodingKey { case cardID = "card_id", pulled }
}

public struct MatchResult: Decodable, Sendable {
    public let cardID: String
    public let linked: Bool
    public let runID, activityID: String?
    public let checkPair: Bool?
    public var separateMessage: String {
        checkPair == true ? "Kept separate. Check that both faces belong to this card before grading." :
            "Kept as a separate card."
    }
    enum CodingKeys: String, CodingKey {
        case cardID = "card_id", linked, runID = "run_id", activityID = "activity_id", checkPair = "check_pair"
    }
}

public enum MeasurementScope: Sendable, Hashable {
    case stale(batch: String), waiting(batch: String), all(batch: String), card(String)

    public static var stale: Self { .stale(batch: "") }

    var parameters: [String: String] {
        switch self {
        case .stale(let batch): batch.isEmpty ? ["scope": "stale"] : ["scope": "stale", "batch": batch]
        case .waiting(let batch): ["scope": "waiting", "batch": batch]
        case .all(let batch): ["scope": "all", "batch": batch]
        case .card(let id): ["scope": "card", "card_id": id]
        }
    }
}

public enum MeasurementDecision: String, Sendable { case apply, dismiss, undo }

public struct MeasurementChange: Decodable, Sendable, Identifiable {
    public enum Status: String, Decodable, Sendable, CaseIterable {
        case pending, saved, protected, dismissed, undone

        public var title: String {
            switch self {
            case .pending: "To review"
            case .saved: "Saved"
            case .protected: "Protected"
            case .dismissed: "Kept"
            case .undone: "Undone"
            }
        }
    }

    public var id: String { cardID }
    public let cardID, batch, player: String
    public let old, new: Int?
    public let reason, previousReason, level: String
    public let previousLevel: String?
    public let oldFront, oldBack, front, back: String
    public let state: Status
    public let locations: [String]

    enum CodingKeys: String, CodingKey {
        case cardID = "card_id", previousReason = "previous_reason", previousLevel = "previous_level"
        case oldFront = "old_front", oldBack = "old_back"
        case batch, player, old, new, reason, level, state, locations, front, back
    }

    public var limits: String {
        if let old, old == new { return "Scan limit unchanged · \(old)" }
        let before = old.map(String.init) ?? "—", after = new.map(String.init) ?? "—"
        switch state {
        case .pending: return "Current \(before) · Proposed \(after)"
        case .saved: return "Saved \(after) · Was \(before)"
        case .undone: return "Restored \(before) · Was \(after)"
        case .protected, .dismissed: return "Kept \(before) · Proposed \(after)"
        }
    }

    /// Use the measurements from the decision. The card may have changed since then.
    public var result: (reason: String, facts: String, label: String, more: [String]) {
        func coverage(_ front: String, _ back: String, _ level: String?) -> String {
            var parts = ["Front " + (front.isEmpty ? "—" : front + "/4"),
                         "Back " + (back.isEmpty ? "—" : back + "/4")]
            if let level, !level.isEmpty {
                parts.append(level == "unrated" ? "Unrated" : "\(CardLogic.nice(level)) confidence")
            }
            return parts.joined(separator: " · ")
        }
        func change(_ from: String, _ to: String) -> String {
            from != to && !to.isEmpty ? (from.isEmpty ? "—" : from) + " → " + to : to
        }
        let previous = coverage(oldFront, oldBack, previousLevel)
        let proposal = coverage(front, back, level)
        switch state {
        case .pending, .saved:
            let updated = coverage(change(oldFront, front), change(oldBack, back), level)
            return (reason, updated, "Previous finding", old == nil ? [] : [previousReason, previous].filter { !$0.isEmpty })
        case .protected:
            return (reason, previous, "Compare measurements",
                    [previousReason, "Proposed · " + proposal].filter { !$0.isEmpty })
        case .dismissed, .undone:
            return (previousReason, previous, "Discarded measurement", [reason, proposal].filter { !$0.isEmpty })
        }
    }
}

public struct MeasurementRun: Decodable, Sendable, Identifiable {
    public let id, label, created: String
    public let total, unchanged, pending, saved, protected, dismissed, undone: Int
    public let changes: [MeasurementChange]?

    public var summary: String {
        let counts = [(pending, "to review"), (saved, "saved"), (protected, "protected"),
                      (dismissed, "kept"), (undone, "undone"), (unchanged, "unchanged")]
        let labels = counts.filter { $0.0 > 0 }.map { "\($0.0) \($0.1)" }
        return labels.isEmpty ? "No cards in this selection" : labels.joined(separator: " · ")
    }
}

extension Card {
    public var copyLabel: String {
        copyCount > 1 && copyNumber > 0 ? "Copy \(copyNumber) of \(copyCount)" : ""
    }

    public var pendingMatch: Bool { secondLook == "yes" || secondLook == "review" }
}
