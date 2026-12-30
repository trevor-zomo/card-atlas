import Foundation

extension Card {
    /// Unchanged cards keep their pre-repair cache keys, including the offline Vision index.
    var imageStamp: String {
        guard let revision = imageRevision, !revision.isEmpty else { return scannedAt }
        return scannedAt + "|" + revision
    }
}

extension AppStore {
    public var collectionSource: String {
        let origin = CaptureDestination.endpoint(serverURLString) ?? ""
        return origin + "|" + (state.home?.source.key ?? state.library)
    }

    public var homeActions: [LibraryHome.Action] {
        state.home?.actions(resuming: resumedIdentityID, queue: state.identityQueue) ?? []
    }

    public var libraryLocation: String {
        let remote = client?.baseURL.host ?? ""
        if let info = state.home?.source {
            let host = (info.label == "Mac" || remote.isEmpty) ? info.host : remote
            return [info.label, host].filter { !$0.isEmpty }.joined(separator: " · ")
        }
        return isRemoteServer ? remote : "This Mac"
    }

    func noteLibraryVisit() {
        let source = collectionSource
        if visitSource != source {
            let legacy = "IdentityReview.\(serverURLString).\(state.library)"
            let key = "cardgrading.review." + source
            if let old = defaults.string(forKey: legacy) {
                if defaults.string(forKey: key) == nil { defaults.set(old, forKey: key) }
                defaults.removeObject(forKey: legacy)
            }
            resumedIdentityID = defaults.string(forKey: key) ?? ""
            visitSource = source
            visitSummary = ""
            if toastUndoID != nil { showToast("Library changed") }
        }
        guard let log = state.recentActivity else { return }
        let key = "cardgrading.visit." + source
        if visitSummaries[key] == nil {
            var message = ""
            if let old = defaults.dictionary(forKey: key) as? [String: Int],
               let cursor = old["cursor"], let additions = old["added"], let changes = old["edits"],
               log.cursor >= cursor, log.added >= additions, log.edits >= changes {
                var work = [String]()
                if log.added > additions { work.append("\(Activity.cards(log.added - additions)) added") }
                let count = log.edits - changes
                if count > 0 { work.append(count == 1 ? "1 change" : "\(count) changes") }
                message = work.isEmpty ? "No changes since your last visit" :
                    "Since your last visit · " + work.joined(separator: " · ")
            }
            visitSummaries[key] = message
        }
        visitSummary = visitSummaries[key] ?? ""
        defaults.set(["cursor": log.cursor, "added": log.added, "edits": log.edits], forKey: key)
    }

    public func rememberIdentity(_ id: String) {
        resumedIdentityID = id
        defaults.set(id, forKey: "cardgrading.review." + collectionSource)
    }

    public func repairs(kind: String?) -> [RepairItem] {
        let later = Set((state.identityQueue?.items ?? []).filter { $0.status == .later }.map(\.cardID))
        return (state.scanRepairs ?? []).filter {
            if kind == "pair" { return $0.kind == "pair" && !later.contains($0.id) }
            if kind == "quality" { return $0.kind != "pair" }
            return true
        }
    }

    @discardableResult
    public func undoChange(_ id: String) async throws -> UndoResult {
        guard let client, connectionStatus.isOnline else { throw URLError(.notConnectedToInternet) }
        let source = collectionSource
        let result = try await client.undoChange(id)
        guard source == collectionSource else { throw CancellationError() }
        await refresh()
        guard source == collectionSource else { throw CancellationError() }
        showToast(result.restored ? "Card and scans restored" : "Change undone")
        return result
    }

    public func decideLoad(_ review: LoadReview, keep: Bool) async throws {
        guard let client, connectionStatus.isOnline else { throw URLError(.notConnectedToInternet) }
        guard jobs.scan?.qualityReview?.id == review.id else {
            throw APIError.httpError(409, "This load has changed. Check the current scans.")
        }
        try await client.decideLoad(review, keep: keep)
        guard isCurrent(client) else { throw CancellationError() }
        await refreshJobs()
    }

    public struct QualityReminder: Equatable, Sendable {
        public let cardID: String
        public let requiredSides: Set<RepairSide>
        fileprivate let scan: RepairScan
        fileprivate let card: Card
        fileprivate let source: String
        fileprivate let clientID: UUID
        fileprivate let imageVersion: Int

        /// Tracks which required supplied faces have loaded live current images for this exact reminder.
        /// Any mismatch with the active reminder immediately drops prior readiness.
        public struct Faces: Equatable, Sendable {
            private var displayed: QualityReminder?
            private var ready = Set<RepairSide>()

            public init() {}

            public mutating func show(_ reminder: QualityReminder, side: RepairSide, available: Bool) {
                guard reminder.requiredSides.contains(side) else { return }
                if displayed != reminder {
                    displayed = reminder
                    ready.removeAll()
                }
                if available { ready.insert(side) }
                else { ready.remove(side) }
            }

            public mutating func reset() {
                displayed = nil
                ready.removeAll()
            }

            public func canDismiss(_ reminder: QualityReminder) -> Bool {
                displayed == reminder && !reminder.requiredSides.isEmpty && reminder.requiredSides.isSubset(of: ready)
            }

            public func approval(for reminder: QualityReminder) -> Approval? {
                guard canDismiss(reminder) else { return nil }
                return Approval(reminder: reminder)
            }
        }

        public struct Approval: Equatable, Sendable {
            public let reminder: QualityReminder
            fileprivate init(reminder: QualityReminder) { self.reminder = reminder }
        }
    }

    /// Bind a response to every displayed copy, including peers that appeared or
    /// disappeared during the request. Unrelated rows can continue to change.
    struct ReviewState {
        let cards: [Card]
        let versions: [String: Int]

        private func related(to selected: Set<String>) -> Set<String> {
            var ids = selected
            var size: Int
            repeat {
                size = ids.count
                for row in cards {
                    if row.duplicate == "rescan", !row.sameAs.isEmpty,
                       ids.contains(row.id) || ids.contains(row.sameAs) {
                        ids.insert(row.id)
                        ids.insert(row.sameAs)
                    }
                    if row.hasPositionConflict, let plan = row.positionReview,
                       plan.members.contains(where: { ids.contains($0.trimmingCharacters(in: .whitespacesAndNewlines)) }) {
                        ids.insert(row.id)
                    }
                }
            } while ids.count != size
            return ids
        }

        func matches(_ other: ReviewState, for selected: Set<String>) -> Bool {
            if selected.isEmpty { return true }
            let ids = related(to: selected).union(other.related(to: selected))
            let previous = Dictionary(grouping: cards.filter { ids.contains($0.id) }, by: \.id)
            let current = Dictionary(grouping: other.cards.filter { ids.contains($0.id) }, by: \.id)
            return previous == current && selected.allSatisfy { previous[$0]?.count == 1 }
                && ids.allSatisfy { (versions[$0] ?? 0) == (other.versions[$0] ?? 0) }
        }
    }

    var reviewState: ReviewState { ReviewState(cards: state.cards, versions: imageVersions) }

    public func loadRepairDetail(_ id: String, around: String? = nil, using client: APIClient) async throws -> RepairDetail {
        guard isCurrent(client), !Task.isCancelled else { throw CancellationError() }
        let source = collectionSource
        var prior = reviewState
        var data = try await client.repairDetail(id, around: around)
        guard !Task.isCancelled, isCurrent(client), source == collectionSource else { throw CancellationError() }
        guard data.card.id == id else {
            throw APIError.decodeError("The repair preview belongs to a different scan. Refresh the list.")
        }
        if data.card.frontFile == nil {
            // Legacy replies omit paths. Use a fresh card snapshot as their baseline
            // and fetch this read-only preview again if the refresh changed the cards.
            let generation = snapshotGeneration
            await refresh()
            guard isCurrent(client), source == collectionSource, !Task.isCancelled else { throw CancellationError() }
            guard connectionStatus.isOnline, snapshotGeneration != generation else {
                throw APIError.httpError(409, "Reload the library to check the images before repairing this scan.")
            }
            if prior.cards != state.cards || prior.versions != imageVersions {
                prior = reviewState
                data = try await client.repairDetail(id, around: around)
                guard isCurrent(client), source == collectionSource, !Task.isCancelled else { throw CancellationError() }
            }
        }
        let moves = data.suggestion?.moves ?? []
        let scans = [data.card] + data.neighbors + moves.map(\.target)
        let ids = Set(scans.map(\.id)).union(moves.map(\.sourceID).filter { !$0.isEmpty })
        guard data.card.id == id, prior.matches(reviewState, for: ids),
              moves.allSatisfy({ $0.targetID == nil || $0.targetID == $0.target.id }),
              scans.allSatisfy({ scan in
                  guard !scan.version.isEmpty, let card = card(withId: scan.id) else { return false }
                  return scan.path(.front, fallback: card) == card.frontFile
                      && scan.path(.back, fallback: card) == card.backFile
                      && (scan.imageRevision == nil || scan.imageRevision == (card.imageRevision ?? ""))
              }) else {
            throw APIError.httpError(409, "These scans changed while loading. Reload them before reviewing either face.")
        }
        return data
    }

    /// A detail that arrived while ownership or linked pair/position checks were held must be loaded again.
    /// A later dispute on a linked capture or image/version change also invalidates an earlier dismissal.
    public func qualityReminder(for detail: RepairDetail) -> QualityReminder? {
        guard detail.canDismiss == true else { return nil }
        return availableReminder(for: detail.card)
    }

    private func availableReminder(for scan: RepairScan) -> QualityReminder? {
        guard let client, connectionStatus.isOnline, !scan.version.isEmpty, !scan.needsSeparateImages,
              state.cards.filter({ $0.cardId == scan.id }).count == 1,
              let card = card(withId: scan.id),
              reviewActionIssue(for: card) == nil else { return nil }
        let frontPath = scan.path(.front, fallback: card)
        let backPath = scan.path(.back, fallback: card)
        guard frontPath == card.frontFile, backPath == card.backFile,
              scan.imageRevision == nil || scan.imageRevision == (card.imageRevision ?? "") else { return nil }
        let front = frontPath.trimmingCharacters(in: .whitespacesAndNewlines)
        let back = backPath.trimmingCharacters(in: .whitespacesAndNewlines)
        guard front.isEmpty == frontPath.isEmpty, back.isEmpty == backPath.isEmpty,
              front.isEmpty || front != back else { return nil }
        var required = Set<RepairSide>()
        if !front.isEmpty { required.insert(.front) }
        if !back.isEmpty { required.insert(.back) }
        guard !required.isEmpty else { return nil }
        return QualityReminder(
            cardID: card.id,
            requiredSides: required,
            scan: scan,
            card: card,
            source: collectionSource,
            clientID: client.instanceID,
            imageVersion: imageVersions[card.id] ?? 0
        )
    }

    public func dismissQualityReminder(_ approval: QualityReminder.Approval) async throws -> RepairResult {
        try await dismissQualityReminder(approval.reminder)
    }

    public func dismissQualityReminder(_ review: QualityReminder, faces: QualityReminder.Faces) async throws -> RepairResult {
        guard let approval = faces.approval(for: review) else {
            throw APIError.httpError(409, "Wait for all current scan photos to load before dismissing the quality reminder.")
        }
        return try await dismissQualityReminder(approval)
    }

    public func dismissQualityReminder(_ review: QualityReminder) async throws -> RepairResult {
        guard let client, !Task.isCancelled, isCurrent(client),
              client.instanceID == review.clientID, collectionSource == review.source,
              availableReminder(for: review.scan) == review else {
            throw APIError.httpError(409, "Scan ownership or the photos changed. Reload before dismissing the reminder.")
        }
        let prior = reviewState
        let result = try await client.dismissQualityReminder(review.scan)
        guard isCurrent(client), client.instanceID == review.clientID,
              collectionSource == review.source, !Task.isCancelled else { throw CancellationError() }
        guard result.reviewed == true, result.cardIDs == [review.cardID],
              !result.activityID.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
            throw APIError.decodeError("The library did not confirm this reminder. Refresh the card before trying again.")
        }
        guard prior.matches(reviewState, for: [review.cardID]), availableReminder(for: review.scan) == review else {
            throw APIError.httpError(409, "The card changed while saving. Refresh to check the quality reminder.")
        }
        return result
    }

    /// Call again when the confirmation is accepted. A refresh can put a card
    /// or a linked scan on hold while a measurement dialog is open.
    public func measurementDecisionIssue(_ action: MeasurementDecision, cardIDs: [String]) -> String? {
        for id in cardIDs {
            if positionConflictIssue(for: id) != nil {
                return "Review feeder positions before changing these measurements."
            }
            // Keeping or undoing an estimate is still possible on an individual held row.
            guard action == .apply || cardIDs.count > 1 else { continue }
            guard let card = card(withId: id) else { return "Reload this review to check the card before applying measurements." }
            if let issue = reviewActionIssue(for: card) { return issue }
        }
        return nil
    }

    /// Use the new bytes and the exact, unmodified opposite face. Never train or confirm a match here.
    public func repairScans(_ request: RepairRequest, preview: RepairPreview, verified: Bool,
                            checkedIDs: Set<String> = []) async throws -> RepairResult {
        guard let client, connectionStatus.isOnline else { throw URLError(.notConnectedToInternet) }
        guard request.isPermitted else {
            throw APIError.httpError(409, "Restore separate images before changing these scans.")
        }
        if let held = request.scans.first(where: { activePositionConflictIssue(for: $0.id) != nil }) {
            throw APIError.httpError(409, activePositionConflictIssue(for: held.id)
                ?? "Review the feeder positions for \(held.id) before changing any of these scans.")
        }
        guard verified, request.suggestion == nil || Set(request.scans.map(\.id)) == checkedIDs else {
            throw APIError.decodeError("Check the physical cards first.")
        }
        // The repair endpoint can specifically authorize a replacement of a
        // shared side. Keep that exception bound to the reviewed scan, including
        // any ownership warning inherited from a linked pass.
        let reviewed = try request.scans.map { scan in
            let card = card(withId: scan.id)
            if card?.pageDispute == true || (card?.hasSharedImage == true && !scan.needsSeparateImages) {
                throw APIError.httpError(409, "Reload the images for \(scan.id) before changing these scans.")
            }
            return (id: scan.id, card: card, image: imageVersions[scan.id],
                    issue: sharedImageIssue(for: scan.id), pair: unsavedPairReviews[scan.id])
        }
        let source = collectionSource
        let matcher = guideMatcher, engine = visionEngine, cards = keptCards, device = deviceReaderName
        let sets = Self.ownedSetIds(from: cards), read = deviceReader
        var readings = [String: DeviceCardReading]()
        var checkPair = false
        for scan in request.scans where !scan.manual {
            func data(for side: RepairSide) async throws -> Data? {
                if let original = request.original(for: scan, side: side) {
                    let path = original.path(side, fallback: card(withId: original.id))
                    guard !path.isEmpty else { return nil }
                    let bytes = try await client.fetchImageData(relativePath: path, width: 1600).data
                    guard let bytes, !bytes.isEmpty else { throw URLError(.cannotDecodeContentData) }
                    return bytes
                }
                if let bytes = request.replacement { return bytes }
                throw URLError(.resourceUnavailable)
            }
            try Task.checkCancellation()
            guard source == collectionSource else { throw CancellationError() }
            let front = try await data(for: .front), back = try await data(for: .back)
            let reading = await Task.detached(priority: .userInitiated) {
                await read(front, back, matcher, engine, cards, sets, device)
            }.value
            // A local read without any text leaves the library reader a chance to try.
            if reading.hasReviewEvidence {
                readings[scan.id] = reading
                if front != nil && back != nil && reading.disputesPair { checkPair = true }
            }
        }
        try Task.checkCancellation()
        guard source == collectionSource, isCurrent(client) else { throw CancellationError() }
        if checkPair {
            try await client.requireDeviceReview()
        }
        try Task.checkCancellation()
        guard source == collectionSource, isCurrent(client) else { throw CancellationError() }
        for review in reviewed {
            let current = card(withId: review.id)
            if let issue = activePositionConflictIssue(for: review.id) {
                throw APIError.httpError(409, issue)
            }
            guard review.card == current, review.image == imageVersions[review.id],
                  review.pair == unsavedPairReviews[review.id],
                  review.issue == sharedImageIssue(for: review.id) else {
                throw APIError.httpError(409, "The images or their ownership changed. Reload the scans before repairing.")
            }
        }
        let result = try await client.applyRepair(request, preview: preview, verified: verified,
                                                  readings: readings, checkedIDs: checkedIDs)
        guard source == collectionSource, isCurrent(client) else { throw CancellationError() }
        let expected = Set(reviewed.map(\.id))
        guard !result.activityID.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty,
              result.cardIDs.count == expected.count, Set(result.cardIDs) == expected else {
            throw APIError.decodeError("The repair could not be confirmed. Refresh and check the scans before trying again.")
        }
        let previous = snapshotGeneration, requestNumber = refreshGeneration + 1
        await refresh()
        guard isCurrent(client), source == collectionSource else { throw CancellationError() }

        // Only this confirmed repair can retire an unsaved disagreement. Legacy replies
        // and later turns cannot identify which revision was actually saved.
        if let revisions = result.imageRevisions, Set(revisions.keys) == expected,
           refreshGeneration == requestNumber, snapshotGeneration != previous,
           connectionStatus.isOnline, !Task.isCancelled {
            for review in reviewed {
                guard let saved = review.pair, unsavedPairReviews[review.id] == saved,
                      let before = review.card, let current = card(withId: review.id),
                      let revision = revisions[review.id], !revision.isEmpty,
                      before.scannedAt == current.scannedAt, before.imageRevision != revision,
                      current.imageRevision == revision, current.imageStamp != saved.imageStamp else { continue }
                unsavedPairReviews[review.id] = nil
            }
        }
        return result
    }
}
