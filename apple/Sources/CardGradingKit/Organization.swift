import Foundation

/// The server ranks the next decision for each copy. Keep its order and never widen
/// a missing import to the whole library when a bookmark or receipt goes stale.
public struct ReviewInbox: Codable, Sendable, Equatable {
    public let items: [ReviewItem]
    public let identified: Int
    public let opportunities: [String]
    public let resume, resumeVersion: String
    public var resumeCard, resumeGroup: String?
    enum CodingKeys: String, CodingKey {
        case items, identified, opportunities, resume, resumeVersion = "resume_version"
        case resumeCard = "resume_card", resumeGroup = "resume_group"
    }
}

public struct ReviewItem: Codable, Sendable, Equatable, Identifiable {
    public let cardID, kind, reason, targetID, version: String
    public let later: Bool
    public let sharedImage: Bool?
    public let pageDispute: Bool?
    public let sharedFaces: String?
    public var needsSeparateImages: Bool {
        sharedImage == true || pageDispute == true || sharedFaces?.isEmpty == false
    }
    public var id: String { cardID }
    public var group: String { later ? "later" : kind }
    enum CodingKeys: String, CodingKey {
        case cardID = "card_id", targetID = "target_id", kind, reason, later, version
        case sharedImage = "shared_image", pageDispute = "page_dispute", sharedFaces = "shared_faces"
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        cardID = try c.decode(String.self, forKey: .cardID)
        targetID = try c.decode(String.self, forKey: .targetID)
        version = try c.decode(String.self, forKey: .version)
        kind = try c.decode(String.self, forKey: .kind)
        reason = try c.decode(String.self, forKey: .reason)
        later = try c.decode(Bool.self, forKey: .later)
        pageDispute = c.contains(.pageDispute) && (try? c.decode(Bool.self, forKey: .pageDispute)) != false ? true : nil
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
        sharedFaces = decodedFaces
        let sharedFlag = try? c.decode(Bool.self, forKey: .sharedImage)
        if pageDispute == true || decodedFaces != nil || malformedFaces ||
            (c.contains(.sharedImage) && sharedFlag != false) {
            sharedImage = true
        } else {
            sharedImage = sharedFlag
        }
    }

    public var title: String {
        switch kind {
        case "pair": "Check scan pair"
        case "match": "Match rescan"
        case "quality": "Check scan quality"
        case "identity": "Check identity"
        case "duplicate": "Compare copies"
        case "rescan": "Rescan this copy"
        case "suggested": "Confirm suggestion"
        case "waiting": "Identify card"
        case "missing": "Add missing side"
        default: "Review card"
        }
    }

    public static func groupName(_ group: String) -> String {
        switch group {
        case "pair": "Scan conflicts"
        case "match": "Rescan matches"
        case "quality": "Scan quality"
        case "identity": "Uncertain identities"
        case "duplicate": "Possible duplicates"
        case "rescan": "Urgent rescans"
        case "suggested": "Suggested identities"
        case "waiting": "Unread cards"
        case "missing": "Missing sides"
        case "later": "Saved for later"
        default: "Review inbox"
        }
    }
}

public enum ImportGroup: String, CaseIterable, Sendable {
    case incomplete = "Incomplete coverage"
    case unknown = "Unknown coverage"
    case backing = "Incomplete backing"
    case unverified = "Backing unknown"
    case inspect = "Check originals"
    case rescan = "Rescan needed"
    case copies = "Possible duplicates"
    case protected = "Protected"
    case artifacts = "Scan artifacts"
}

public struct ImportCoverage: Codable, Sendable, Equatable {
    public let incomplete, unknown, unverified, inspect, rescan, copies, protected, artifacts: [String]
    public let backing: [String: Int]
    public let reviewed: Int
}

public struct ImportReceipt: Codable, Sendable, Equatable, Identifiable {
    public let id, batch, scannedAt, value: String
    public let cardIDs: [String]
    public let firstCardID: String?
    public let coverage: ImportCoverage?
    public let captured, added, removed, linked, matches, identified, measured, graded, priced, aside: Int
    public let waiting: [String: Int]
    enum CodingKeys: String, CodingKey {
        case id, batch, scannedAt = "scanned_at", cardIDs = "card_ids", value, captured, added, removed
        case linked, matches, identified, measured, graded, priced, aside, waiting, coverage, firstCardID = "first_card_id"
    }

    /// Even a stale selection cannot widen to a different import or reorder the feeder positions.
    public func evidenceIDs(_ group: ImportGroup) -> [String] {
        guard let coverage else { return [] }
        let ids: [String]
        switch group {
        case .incomplete: ids = coverage.incomplete
        case .unknown: ids = coverage.unknown
        case .backing:
            return cardIDs.filter { id in coverage.backing[id].map { (0..<8).contains($0) } == true }
        case .unverified: ids = coverage.unverified
        case .inspect: ids = coverage.inspect
        case .rescan: ids = coverage.rescan
        case .copies: ids = coverage.copies
        case .protected: ids = coverage.protected
        case .artifacts: ids = coverage.artifacts
        }
        let selected = Set(ids)
        return cardIDs.filter(selected.contains)
    }

    public var valueLabel: String {
        guard priced > 0, let amount = CardLogic.amount(value) else { return "Unpriced" }
        return CardLogic.formatMoney(amount)
    }

    public func summary(remaining: Int) -> String {
        var parts = ["\(added) added"]
        if linked > 0 { parts.append("\(linked) linked") }
        if matches > 0 { parts.append("\(matches) to match") }
        if removed > 0 { parts.append("\(removed) removed") }
        if added > 0 || remaining > 0 { parts.append(remaining > 0 ? "\(remaining) to review" : "No open checks") }
        if coverage != nil {
            parts += ["\(identified) identified", "\(priced) priced"]
            let notes: [(ImportGroup, String)] = [
                (.incomplete, "with incomplete coverage"), (.inspect, "to inspect"), (.rescan, "with rescan advice")
            ]
            for (group, text) in notes {
                let count = evidenceIDs(group).count
                if count > 0 { parts.append("\(count) \(text)") }
            }
        }
        return parts.joined(separator: " · ")
    }
}

extension LibraryHome {
    public func receipt(_ loadID: String) -> ImportReceipt? {
        loads?.first { $0.id == loadID }
    }

    /// A scan job may have completed after another device started a load in the same box.
    public func receipt(for cardIDs: [String]) -> ImportReceipt? {
        guard !cardIDs.isEmpty else { return nil }
        let ids = Set(cardIDs)
        return loads?.first { ids.isSubset(of: $0.cardIDs) }
    }

    public func reviewItems(loadID: String = "", group: String? = nil) -> [ReviewItem] {
        guard let inbox else { return [] }
        let ids = loadID.isEmpty ? nil : Set(receipt(loadID)?.cardIDs ?? [])
        return inbox.items.filter { item in
            guard ids?.contains(item.cardID) != false else { return false }
            guard let group else { return true }
            return group.isEmpty ? !item.later : item.group == group
        }
    }
}

public struct StorageLocation: Codable, Sendable, Equatable {
    public let box, row, divider, binder, page, slot, title, container: String
    public let custom: Bool
}

/// Only editable fields ever go back to the server. Original import details live on Card.
public struct StorageDestination: Sendable, Equatable {
    public var box, row, divider, binder, page, slot: String
    public var inBinder: Bool

    public init(_ location: StorageLocation? = nil) {
        box = location?.box ?? ""
        row = location?.row ?? ""
        divider = location?.divider ?? ""
        binder = location?.binder ?? ""
        page = location?.page ?? ""
        slot = location?.slot ?? ""
        inBinder = !binder.isEmpty
    }

    public var fields: [String: String] {
        ["box": inBinder ? "" : box, "row": inBinder ? "" : row, "divider": inBinder ? "" : divider,
         "binder": inBinder ? binder : "", "page": inBinder ? page : "", "slot": slot]
            .mapValues { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
    }

    public func issue(count: Int) -> String? {
        let values = fields
        if values[inBinder ? "binder" : "box"]?.isEmpty != false {
            return inBinder ? "Enter a binder name." : "Enter a box name."
        }
        if values.values.contains(where: { $0.count > 60 }) { return "Keep each name within 60 characters." }
        for field in ["page", "slot"] {
            guard let text = values[field], !text.isEmpty else { continue }
            guard text.count <= 7, text.utf8.allSatisfy({ (48...57).contains($0) }), let n = Int(text), n > 0,
                  field == "page" || n + count - 1 <= 9_999_999 else {
                return "Use a number from 1 to 9,999,999 for each \(field)."
            }
        }
        return nil
    }
}

public struct StorageContainer: Codable, Sendable, Equatable, Identifiable {
    public let id, name, kind: String
    public let cardIDs: [String]
    public var title: String { kind == "binder" ? "Binder \(name)" : name }
    enum CodingKeys: String, CodingKey { case id, name, kind, cardIDs = "card_ids" }
}

public enum PullAction: String, Sendable { case add, remove, pull, `return`, reset }

public struct PullEntry: Codable, Sendable, Equatable, Identifiable {
    public let cardID, state, version: String
    public let kinds: [String]
    public var id: String { cardID }
    public var reasons: String {
        kinds.isEmpty ? "Ready to return" : kinds.map(Self.reason).joined(separator: " · ")
    }
    enum CodingKeys: String, CodingKey { case cardID = "card_id", state, version, kinds }

    public static func reason(_ kind: String) -> String {
        switch kind {
        case "personal": "My picks"
        case "review": "Review"
        case "aside": "Set aside"
        case "rescan": "Rescan"
        case "submit": "PSA queue"
        default: "All reasons"
        }
    }

    public static func status(_ state: String) -> String {
        switch state {
        case "waiting": "To pull"
        case "pulled": "Pulled"
        case "returned": "Returned"
        default: "All statuses"
        }
    }
}

public struct PhysicalCopies: Codable, Sendable, Equatable {
    public let cardIDs, leaders: [String]
    public let measured: Int
    public let limit: Int?
    enum CodingKeys: String, CodingKey { case cardIDs = "card_ids", measured, leaders, limit }
}

public struct CollectionStorage: Codable, Sendable, Equatable {
    public let containers: [StorageContainer]
    public let pulls: [PullEntry]
    public let copies: [PhysicalCopies]

    /// Preserve the server's natural order, even for numbered rows, alphanumeric
    /// dividers and equal slot numbers. Never use this order to infer scan pairs.
    public var orderedIDs: [String] { containers.flatMap(\.cardIDs) }

    public func neighbors(of card: Card) -> (previous: String?, next: String?) {
        guard let ids = containers.first(where: { $0.id == card.location?.container })?.cardIDs,
              let index = ids.firstIndex(of: card.id) else { return (nil, nil) }
        return (index > 0 ? ids[index - 1] : nil, index + 1 < ids.count ? ids[index + 1] : nil)
    }

    public func list(container: String = "", reason: String = "", state: String = "",
                     within: Set<String>? = nil) -> [PullEntry] {
        let ids = container.isEmpty ? nil : Set(containers.first { $0.id == container }?.cardIDs ?? [])
        return pulls.filter { entry in
            (reason.isEmpty || entry.kinds.contains(reason)) && (state.isEmpty || entry.state == state) &&
            ids?.contains(entry.cardID) != false && within?.contains(entry.cardID) != false
        }
    }
}

public struct OrganizationResult: Decodable, Sendable {
    public var activityID: String?
    enum CodingKeys: String, CodingKey { case activityID = "activity_id" }
}
