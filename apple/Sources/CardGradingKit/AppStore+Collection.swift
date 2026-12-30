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
        fileprivate let scan: RepairScan
        fileprivate let card: Card
        fileprivate let source: String
        fileprivate let clientID: UUID
    }

    /// A detail that arrived while ownership was disputed must be loaded again.
    /// A later dispute on a linked capture also invalidates an earlier dismissal.
    public func qualityReminder(for detail: RepairDetail) -> QualityReminder? {
        guard detail.canDismiss == true else { return nil }
        return availableReminder(for: detail.card)
    }

    private func availableReminder(for scan: RepairScan) -> QualityReminder? {
        guard let client, connectionStatus.isOnline, !scan.version.isEmpty, !scan.needsSeparateImages,
              let card = card(withId: scan.id), !card.hasPositionConflict,
              sharedImageIssue(for: card) == nil, pendingReadIssue(for: card.id) == nil,
              scan.path(.front, fallback: card) == card.frontFile,
              scan.path(.back, fallback: card) == card.backFile,
              scan.imageRevision == nil || scan.imageRevision == (card.imageRevision ?? "") else { return nil }
        return QualityReminder(scan: scan, card: card, source: collectionSource, clientID: client.instanceID)
    }

    public func dismissQualityReminder(_ review: QualityReminder) async throws -> RepairResult {
        guard let client, !Task.isCancelled, availableReminder(for: review.scan) == review else {
            throw APIError.httpError(409, "Scan ownership or the photos changed. Reload before dismissing the reminder.")
        }
        let result = try await client.dismissQualityReminder(review.scan)
        guard isCurrent(client), collectionSource == review.source, !Task.isCancelled else { throw CancellationError() }
        guard availableReminder(for: review.scan) == review else {
            throw APIError.httpError(409, "The card changed while saving. Refresh to check the quality reminder.")
        }
        return result
    }

    /// Call again when the confirmation is accepted. A refresh can put a card
    /// or a linked scan on hold while a measurement dialog is open.
    public func measurementDecisionIssue(_ action: MeasurementDecision, cardIDs: [String]) -> String? {
        for id in cardIDs {
            let card = card(withId: id)
            if card?.hasPositionConflict == true {
                return "Review feeder positions before changing these measurements."
            }
            // Keeping or undoing an estimate is still possible on an individual held row.
            guard action == .apply || cardIDs.count > 1 else { continue }
            if let issue = sharedImageIssue(for: id) { return issue }
            guard let card else { return "Reload this review to check the card before applying measurements." }
            if card.gradeReview?.action == "verify" {
                return "Compare both faces of \(id) in Scan repair before changing these measurements."
            }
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
        if let held = request.scans.first(where: { card(withId: $0.id)?.hasPositionConflict == true }) {
            throw APIError.httpError(409, "Review the feeder positions for \(held.id) before changing any of these scans.")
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
            return (id: scan.id, card: card, image: imageVersions[scan.id], issue: sharedImageIssue(for: scan.id))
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
            if current?.hasPositionConflict == true {
                throw APIError.httpError(409, "Review the feeder positions for \(review.id) before changing any of these scans.")
            }
            guard review.card == current, review.image == imageVersions[review.id],
                  review.issue == sharedImageIssue(for: review.id) else {
                throw APIError.httpError(409, "The images or their ownership changed. Reload the scans before repairing.")
            }
        }
        let result = try await client.applyRepair(request, preview: preview, verified: verified,
                                                  readings: readings, checkedIDs: checkedIDs)
        guard source == collectionSource else { throw CancellationError() }
        await refresh()
        guard isCurrent(client) else { throw CancellationError() }
        return result
    }
}
