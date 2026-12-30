import Foundation

public enum CleanupAction: String, Sendable { case start, skip, revisit, finish }

public struct CleanupPass: Codable, Sendable, Equatable {
    public struct Counts: Codable, Sendable, Equatable {
        public let pair, identity, rescan: Int
    }

    public struct Step: Codable, Sendable, Equatable {
        public enum Kind: String, Codable, Sendable { case pair, identity, rescan }
        public let kind: Kind
        public let cardID, reason: String
        public let clue: IdentityFields?
        public let scan: RepairScan

        enum CodingKeys: String, CodingKey { case kind, cardID = "card_id", reason, clue, scan }

        public var title: String {
            switch kind {
            case .pair: "Check the scan pair"
            case .identity: "Check the identity"
            case .rescan: "Rescan this copy"
            }
        }
    }

    public let version: String
    public let active: Bool
    public let total, remaining, skipped, added: Int
    public let counts: Counts
    public let current: Step?

    public var offList: Int { total - remaining - skipped }

    public var title: String {
        if active && remaining == 0 { return "Cleanup results" }
        let cards = "\(remaining.formatted()) \(remaining == 1 ? "card" : "cards")"
        return cards + (active ? " left in cleanup" : " to check")
    }

    public var action: String {
        if active && remaining == 0 { return "Review results" }
        return active ? "Resume cleanup" : "Guided cleanup"
    }

    public var summary: String {
        if remaining == 0 {
            if skipped > 0 { return "\(skipped) \(skipped == 1 ? "card" : "cards") skipped for now." }
            return active ? "Nothing left in this pass." : "No flagged pairs, uncertain identities or urgent rescans right now."
        }
        func count(_ n: Int, _ one: String, _ many: String) -> String? {
            n == 0 ? nil : "\(n.formatted()) \(n == 1 ? one : many)"
        }
        return [count(counts.pair, "flagged pair", "flagged pairs"),
                count(counts.identity, "uncertain identity", "uncertain identities"),
                count(counts.rescan, "urgent rescan", "urgent rescans")]
            .compactMap { $0 }.joined(separator: " · ")
    }
}

extension AppStore {
    /// A saved response may still be followed by a failed refresh. Preserve the
    /// server result locally so reconnection cannot send the same skip twice.
    public func changeCleanup(_ action: CleanupAction, in pass: CleanupPass) async throws {
        guard let client, connectionStatus.isOnline else { throw URLError(.notConnectedToInternet) }
        let source = collectionSource
        guard pass.version == state.home?.cleanup?.version else { throw CancellationError() }
        let result = try await client.changeCleanup(action, version: pass.version)
        guard source == collectionSource else { throw CancellationError() }
        if state.home?.cleanup?.version == pass.version { state.home?.cleanup = result }
        await refresh()
        guard source == collectionSource else { throw CancellationError() }
    }

    public func startCleanupRescan(_ pass: CleanupPass) async throws {
        guard let client, connectionStatus.isOnline else { throw URLError(.notConnectedToInternet) }
        guard pass.active, pass.version == state.home?.cleanup?.version, let step = pass.current, step.kind == .rescan,
              step.scan.cardID == step.cardID, state.rescanSession?.current == nil else { throw CancellationError() }
        if let issue = decisionHoldReason(for: step.cardID) ?? copyReadIssue(for: step.cardID) {
            throw APIError.httpError(409, issue)
        }
        if step.scan.needsSeparateImages || card(withId: step.cardID)?.isProtected == true {
            throw APIError.httpError(409, "Check the scan pair before starting a rescan.")
        }
        if let card = card(withId: step.cardID), let issue = rescanBlockReason(for: card) {
            throw APIError.httpError(409, issue)
        }
        let source = collectionSource
        _ = try await client.changeSession(.start, cardIDs: [step.cardID], cleanupVersion: pass.version)
        guard source == collectionSource else { throw CancellationError() }
        await refresh()
        guard source == collectionSource else { throw CancellationError() }
    }
}
