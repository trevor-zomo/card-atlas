import Foundation

/// The original chosen by the collector, frozen before capture and retained through offline retries.
public struct RescanTarget: Codable, Sendable, Equatable {
    public let cardID: String
    public let batch: String
    public let code: String
    public let stamp: String
    public let library: String

    public init(_ card: Card, library: String) {
        cardID = card.cardId
        batch = card.batch
        code = card.cardCode
        stamp = card.scannedAt
        self.library = library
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

    enum CodingKeys: String, CodingKey {
        case kind, pulled, requested, priority, locations, reason, candidates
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
        let sides = ["front", "back"].compactMap { side -> String? in
            let names = locations.filter { $0.hasPrefix(side + " ") }.map { String($0.dropFirst(side.count + 1)) }
            if names.isEmpty { return nil }
            let allFour = names.count == 4 && names.allSatisfy { $0.hasSuffix(" corner") }
            return side.capitalized + " · " + (allFour ? "all four corners" : names.joined(separator: ", "))
        }
        return sides.isEmpty ? locations.joined(separator: " · ") : sides.joined(separator: " / ")
    }
}

public struct PullResult: Decodable, Sendable {
    public let cardID: String
    public let pulled: Bool
    enum CodingKeys: String, CodingKey { case cardID = "card_id", pulled }
}

public struct MatchResult: Decodable, Sendable {
    public let cardID: String
    public let linked: Bool
    public let runID: String?
    enum CodingKeys: String, CodingKey { case cardID = "card_id", linked, runID = "run_id" }
}

public enum MeasurementScope: Sendable, Hashable {
    case stale, waiting(batch: String), all(batch: String), card(String)

    var parameters: [String: String] {
        switch self {
        case .stale: ["scope": "stale"]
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
    public let oldFront, oldBack, front, back: String
    public let state: Status
    public let locations: [String]

    enum CodingKeys: String, CodingKey {
        case cardID = "card_id", previousReason = "previous_reason", oldFront = "old_front", oldBack = "old_back"
        case batch, player, old, new, reason, level, state, locations, front, back
    }

    public var limits: String {
        let before = old.map(String.init) ?? "—", after = new.map(String.init) ?? "—"
        switch state {
        case .pending: return "Current \(before) · Proposed \(after)"
        case .saved: return "Saved \(after) · Was \(before)"
        case .undone: return "Restored \(before) · Was \(after)"
        case .protected, .dismissed: return "Kept \(before) · Proposed \(after)"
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
