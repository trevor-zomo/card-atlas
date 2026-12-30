import Foundation

/// The server owns the queues. Each device only remembers its position and the last counters it saw.
public struct LibraryHome: Codable, Sendable, Equatable {
    public struct Source: Codable, Sendable, Equatable {
        public let key, label, host, name: String
    }
    public struct Box: Codable, Sendable, Equatable, Identifiable {
        public var id: String { batch }
        public let batch: String
        public let identified, total: Int
    }
    public struct Action: Codable, Sendable, Equatable, Identifiable {
        public let kind: String
        public let count: Int
        public var cardID: String
        public var id: String { kind }
        enum CodingKeys: String, CodingKey { case kind, count, cardID = "card_id" }
    }
    public let source: Source
    public let tasks: [Action]
    public let boxes: [Box]
    public let batch: String
    public let recent: [String]
    public var cleanup: CleanupPass?
    public var inbox: ReviewInbox?
    public var loads: [ImportReceipt]?
    public var storage: CollectionStorage?
    public var quickReview: QuickReviewSummary?
    public var gradingCenter: GradeDraftSummary?

    enum CodingKeys: String, CodingKey {
        case source, tasks, boxes, batch, recent, cleanup, inbox, loads, storage
        case quickReview = "quick_review", gradingCenter = "grading_center"
    }

    public func actions(resuming cardID: String?, queue: IdentityQueue?) -> [Action] {
        var result = orderedActions(resuming: cardID, queue: queue)
        guard let cleanup, cleanup.active || cleanup.total > 0 else { return result }
        result.removeAll { ["review", "pairs", "urgent"].contains($0.kind) }
        let leading = result.first.map {
            ["session", "matches"].contains($0.kind) || (!cleanup.active && $0.cardID == cardID)
        } ?? false
        let action = Action(kind: "cleanup", count: cleanup.remaining, cardID: cleanup.current?.cardID ?? "")
        result.insert(action, at: leading ? 1 : 0)
        return result
    }

    private func orderedActions(resuming cardID: String?, queue: IdentityQueue?) -> [Action] {
        guard let cardID, !cardID.isEmpty, let lead = tasks.first, !["matches", "session"].contains(lead.kind),
              let card = queue?.items.first(where: { $0.cardID == cardID }), card.status != .later else { return tasks }
        let kind = card.checkPair == true ? "pairs" : card.status.rawValue
        guard let index = tasks.firstIndex(where: { $0.kind == kind }) else { return tasks }
        var result = tasks
        var current = result.remove(at: index)
        current.cardID = cardID
        result.insert(current, at: 0)
        return result
    }
}

public struct LibraryActivity: Codable, Sendable, Equatable {
    public let cursor, added, edits: Int
    public let items: [LibraryChange]
}

public struct LibraryChange: Codable, Sendable, Equatable, Identifiable {
    public let seq, count: Int
    public let id, kind, created, title, cardID, player, runID, status: String
    public let canUndo: Bool
    enum CodingKeys: String, CodingKey {
        case seq, count, id, kind, created, title, player, status
        case cardID = "card_id", runID = "run_id", canUndo = "can_undo"
    }
}

public struct ChangePage: Decodable, Sendable {
    public let items: [LibraryChange]
    public let more: Bool
}

public struct ChangeDetail: Decodable, Sendable, Identifiable {
    public struct Field: Decodable, Sendable, Identifiable {
        public var id: String { field }
        public let field, label, before, after: String
        enum CodingKeys: String, CodingKey { case field, label, before, after }
        public init(from decoder: Decoder) throws {
            let c = try decoder.container(keyedBy: CodingKeys.self)
            field = try c.decode(String.self, forKey: .field)
            label = try c.decode(String.self, forKey: .label)
            before = c.decodeFlexibleString(.before)
            after = c.decodeFlexibleString(.after)
        }
    }
    public struct Entry: Decodable, Sendable, Identifiable {
        public var id: String { cardID }
        public let cardID: String
        public let changes: [Field]
        enum CodingKeys: String, CodingKey { case changes, cardID = "card_id" }
    }
    public var id: String { event.id }
    public let event: LibraryChange
    public let cards: [Entry]
    enum CodingKeys: String, CodingKey { case cards }
    public init(from decoder: Decoder) throws {
        event = try LibraryChange(from: decoder)
        let c = try decoder.container(keyedBy: CodingKeys.self)
        cards = try c.decode([Entry].self, forKey: .cards)
    }
}

public struct UndoResult: Decodable, Sendable {
    public let id, cardID: String
    public let restored: Bool
    enum CodingKeys: String, CodingKey { case restored, id, cardID = "card_id" }
}

public struct CaptureIssue: Codable, Sendable, Equatable {
    public let code, side, title, advice, cardID: String
    enum CodingKeys: String, CodingKey { case code, side, title, advice, cardID = "card_id" }
}

public struct CaptureReport: Codable, Sendable, Equatable {
    public struct Item: Codable, Sendable, Equatable, Identifiable {
        public var id: Int { index }
        public let index: Int
        public let issues: [CaptureIssue]
    }
    public let items: [Item]
    public var flagged: [Item] { items.filter { !$0.issues.isEmpty } }
}

public struct LoadReview: Codable, Sendable, Equatable, Identifiable {
    public var id: String { token }
    public let token: String
    public let total: Int
    public let items: [CaptureReport.Item]
}

public struct RepairItem: Codable, Sendable, Equatable, Identifiable {
    public var id: String { cardID }
    public let cardID, kind, reason: String
    enum CodingKeys: String, CodingKey { case kind, reason, cardID = "card_id" }
}

/// Only a verified pair of coordinates can locate a physical card in the original stack.
/// A recovery may have saved fewer pairs than the scanner was asked to read.
public struct StackPosition: Equatable, Sendable {
    public static let unverified = "Stack position unverified"
    public let place, total: Int

    init?(_ place: Int?, of total: Int?) {
        guard let place, let total, place > 0, place <= total else { return nil }
        self.place = place
        self.total = total
    }

    public var title: String { "Card \(place) of \(total)" }
}

extension Card {
    public var stackPosition: StackPosition? { StackPosition(loadPlace, of: loadSize) }

    public var stackHint: String? {
        guard let position = stackPosition else { return StackPosition.unverified }
        return position.total > 1 ? "\(position.total - position.place + 1) from end" : nil
    }
}

public struct RepairScan: Codable, Sendable, Identifiable, Equatable {
    public var id: String { cardID }
    public let cardID, version, frontName, backName, number, warning: String
    public let frontFile, backFile, imageRevision: String?
    /// Only the repair's own versioned destination can vouch for stored protection.
    /// Older servers omit this field. A library display warning is insufficient.
    public var protectedCards: Bool?

    public var sharedImage: Bool?
    public var pageDispute: Bool?
    public var sharedFaces: String?
    public var sharedRetake: String?

    public var needsSeparateImages: Bool {
        sharedImage == true || pageDispute == true || sharedFaces?.isEmpty == false
    }

    public func canReplace(_ side: RepairSide) -> Bool {
        !needsSeparateImages || (sharedImage == true && pageDispute != true && sharedRetake == side.rawValue)
    }

    /// An explicit empty path means this face is missing. Only earlier servers omit the paths.
    public func path(_ side: RepairSide, fallback: Card?) -> String {
        if side == .front { return frontFile ?? fallback?.frontFile ?? "" }
        return backFile ?? fallback?.backFile ?? ""
    }

    public let place, total, frontRotation, backRotation: Int
    public var stackPosition: StackPosition? { StackPosition(place, of: total) }
    public let manual: Bool
    enum CodingKeys: String, CodingKey {
        case cardID = "card_id", version, number, manual, warning, place, total
        case protectedCards = "protected"
        case sharedImage = "shared_image", pageDispute = "page_dispute"
        case sharedFaces = "shared_faces", sharedRetake = "shared_retake"
        case frontName = "front_name", backName = "back_name"
        case frontFile = "front_file", backFile = "back_file", imageRevision = "image_revision"
        case frontRotation = "front_rotation", backRotation = "back_rotation"
    }
}

extension RepairScan {
    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        cardID = try c.decode(String.self, forKey: .cardID)
        version = try c.decode(String.self, forKey: .version)
        frontName = try c.decode(String.self, forKey: .frontName)
        backName = try c.decode(String.self, forKey: .backName)
        number = try c.decode(String.self, forKey: .number)
        warning = try c.decode(String.self, forKey: .warning)
        frontFile = try c.decodeIfPresent(String.self, forKey: .frontFile)
        backFile = try c.decodeIfPresent(String.self, forKey: .backFile)
        imageRevision = try c.decodeIfPresent(String.self, forKey: .imageRevision)
        protectedCards = try c.decodeIfPresent(Bool.self, forKey: .protectedCards)
        place = try c.decode(Int.self, forKey: .place)
        total = try c.decode(Int.self, forKey: .total)
        frontRotation = try c.decode(Int.self, forKey: .frontRotation)
        backRotation = try c.decode(Int.self, forKey: .backRotation)
        manual = try c.decode(Bool.self, forKey: .manual)
        // A missing field is valid on earlier servers. A malformed flag or an
        // ownership conflict must never unlock either replacement button.
        let flag = try? c.decode(Bool.self, forKey: .sharedImage)
        let dispute = c.contains(.pageDispute) && (try? c.decode(Bool.self, forKey: .pageDispute)) != false ? true : nil
        let decodedFaces: String?
        let malformedFaces: Bool
        if c.contains(.sharedFaces) {
            if let text = try? c.decode(String.self, forKey: .sharedFaces) {
                let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
                decodedFaces = trimmed.isEmpty ? nil : trimmed
                malformedFaces = false
            } else {
                decodedFaces = nil
                malformedFaces = true
            }
        } else {
            decodedFaces = nil
            malformedFaces = false
        }
        pageDispute = dispute
        sharedFaces = decodedFaces
        sharedImage = dispute == true || decodedFaces != nil || malformedFaces || (c.contains(.sharedImage) && flag == nil) ? true : flag
        sharedRetake = flag == true && dispute != true && !malformedFaces ? try? c.decode(String.self, forKey: .sharedRetake) : nil
    }
}

public struct RepairDetail: Decodable, Sendable {
    public let card: RepairScan
    public let neighbors: [RepairScan]
    public let issues: [CaptureIssue]
    public let previous, next: String
    public let canDismiss: Bool?
    public let suggestion: RepairSuggestion?
    enum CodingKeys: String, CodingKey {
        case card, neighbors, issues, previous, next, suggestion, canDismiss = "can_dismiss"
    }
}

public enum RepairSide: String, CaseIterable, Sendable { case front, back }

public struct RepairRequest: Sendable {
    public enum Source: Sendable {
        case replacement(Data)
        case exchange(RepairScan)
        case suggested(RepairSuggestion, photo: Data?)
    }
    public let card: RepairScan
    public let side: RepairSide
    public let source: Source

    public init(card: RepairScan, side: RepairSide, source: Source) {
        self.card = card
        self.side = side
        self.source = source
    }

    public var scans: [RepairScan] {
        switch source {
        case .exchange(let other): [card, other]
        case .replacement: [card]
        case .suggested(let plan, _): plan.moves.map(\.target)
        }
    }

    public var replacement: Data? {
        switch source {
        case .replacement(let bytes), .suggested(_, .some(let bytes)): bytes
        default: nil
        }
    }

    public var suggestion: RepairSuggestion? {
        if case .suggested(let plan, _) = source { return plan }
        return nil
    }

    /// Reused images and disputed originals only permit an explicitly authorized single-side replacement.
    public var isPermitted: Bool {
        switch source {
        case .replacement:
            return card.canReplace(side)
        case .exchange(let other):
            return !card.needsSeparateImages && !other.needsSeparateImages
        case .suggested(let plan, _):
            return !card.needsSeparateImages && !plan.moves.isEmpty
                && plan.moves.allSatisfy { !$0.target.needsSeparateImages }
        }
    }

    /// A shift may be opened on a different card from the one receiving the new back.
    /// Reject ambiguous or incomplete plans rather than falling back to the focused card.
    public var photoDestination: RepairScan? {
        guard let replacement, !replacement.isEmpty else { return nil }
        guard let plan = suggestion else { return card }
        let ids = Set(plan.moves.map(\.id))
        let missing = plan.moves.filter { $0.sourceID.isEmpty }
        guard side == .back, !plan.missingID.isEmpty, !plan.key.isEmpty,
              plan.moves.first(where: { $0.id == card.id })?.target == card,
              !ids.contains(""), ids.count == plan.moves.count, ids.count > 1,
              missing.count == 1, missing.first?.id == plan.missingID,
              plan.moves.allSatisfy({ ($0.targetID ?? $0.id) == $0.id && !$0.target.version.isEmpty })
        else { return nil }
        // Every moved back must belong to this single chain ending at the new photo.
        var chain: Set<String> = [plan.missingID]
        var current = plan.missingID
        while let previous = plan.moves.first(where: { $0.sourceID == current }) {
            guard chain.insert(previous.id).inserted else { return nil }
            current = previous.id
        }
        return chain == ids ? missing.first?.target : nil
    }

    public func acceptsPhoto(_ handling: ImageHandling?) -> Bool {
        guard let handling, let destination = photoDestination,
              !destination.id.isEmpty, !destination.version.isEmpty else { return false }
        return !handling.protects || destination.protectedCards == true
    }

    /// The preview and on-device reads must use the identical proposed pairs.
    public func original(for scan: RepairScan, side face: RepairSide) -> RepairScan? {
        guard face == side else { return scan }
        switch source {
        case .exchange(let other): return scan.id == card.id ? other : card
        case .replacement: return nil
        case .suggested(let plan, _):
            guard let id = plan.moves.first(where: { $0.id == scan.id })?.sourceID, !id.isEmpty else { return nil }
            return plan.moves.first { $0.id == id }?.target
        }
    }
}

public struct RepairPreview: Decodable, Sendable {
    public struct Check: Decodable, Sendable, Identifiable {
        public var id: String { cardID }
        public let cardID: String
        public let issues: [CaptureIssue]
        enum CodingKeys: String, CodingKey { case issues, cardID = "card_id" }
    }
    public let preview: String
    public let checks: [Check]
    public let thumbnail: Data?
}

public struct RepairResult: Decodable, Sendable {
    public let cardIDs, manual, needsRead: [String]
    public let imageRevisions: [String: String]?
    public let activityID: String
    public let reviewed: Bool?
    public let quotes: [String: String]?
    enum CodingKeys: String, CodingKey {
        case manual, reviewed, quotes, cardIDs = "card_ids", needsRead = "needs_read", activityID = "activity_id"
        case imageRevisions = "image_revisions"
    }
}
