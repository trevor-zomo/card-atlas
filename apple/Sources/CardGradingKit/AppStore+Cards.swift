import Foundation

extension Card {
    /// A cached payout can match the exact grade even when the model no longer
    /// supports it. Preserve owner and legacy grade-only comparisons.
    public var submissionEstimateIssue: String? {
        if hasGradingConflict { return "Check PSA history" }
        let hasModel = aiEV != nil || !aiProbMap.isEmpty || !aiExpected.isEmpty ||
            !aiModel.isEmpty || reviewSummary?.interval != nil
        guard hasModel, ownGrade.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty,
              hasSubmissionQuote, rawQuoteAmount != nil, supportedAIValue == nil else { return nil }
        if modelAboveLimit { return "Check the grade" }
        if let coverage = exactModelCoverage, coverage < 1 { return "Check prices" }
        return "Check estimate"
    }
}

extension AppStore {
    // MARK: - Derived Views, Filtering & Sorting

    public var keptCards: [Card] {
        state.cards.filter { !CardLogic.isRescan($0) }
    }

    /// A connection failure on first launch tells us nothing about the size of the library.
    public var hasLibrarySnapshot: Bool {
        connectionStatus.isOnline || lastSyncedAt != nil || !state.cards.isEmpty
    }

    public var submissionQueueCards: [Card] {
        keptCards.filter { CardLogic.triageStatus(of: $0) == .submit }
    }

    /// The cards the server wants scanned once more, most worth the trouble first.
    public var closerLookCards: [Card] {
        CardLogic.closerLookOrder(state.cards)
    }

    public var batches: [String] {
        var seen: Set<String> = []
        var ordered: [String] = []
        for card in state.cards where !card.batch.isEmpty {
            if seen.insert(card.batch).inserted {
                ordered.append(card.batch)
            }
        }
        return ordered
    }

    public var filteredCards: [Card] {
        CardLogic.filterAndSort(
            cards: state.cards,
            search: searchText,
            batch: selectedCardBatch,
            filter: selectedFilter,
            sort: selectedSort,
            activeSet: activeSetFilter,
            storage: selectedSort == .storage ? state.home?.storage : nil
        )
    }

    /// An edited timestamp can invalidate a recovered position. Only use the load's
    /// date for that card if the receipt still includes it.
    public func stackDate(_ card: Card) -> String {
        if card.stackPosition == nil, let id = card.loadID, !id.isEmpty {
            guard let receipt = state.home?.receipt(id), receipt.cardIDs.contains(card.id) else { return "" }
            return CardLogic.shortScannedAt(receipt.scannedAt)
        }
        return CardLogic.shortScannedAt(card.scannedAt)
    }

    public var setAsideCards: [Card] {
        let cards = state.cards.filter(CardLogic.isToSetAside)
        // One changed row can lose its position and timestamp. Use the same ordering
        // for the whole load, without assigning a physical position to a saved pair.
        var order: [String: (date: String, index: Int)] = [:]
        if cards.contains(where: { $0.stackPosition == nil }) {
            let ids = Set(cards.map(\.id))
            for load in state.home?.loads ?? [] {
                for id in load.cardIDs where ids.contains(id) {
                    order[id] = (load.scannedAt, order.count)
                }
            }
            let missing = cards.filter { order[$0.id] == nil }
            for group in Dictionary(grouping: missing, by: CardLogic.loadKey).values {
                guard let first = group.first, group.contains(where: { $0.stackPosition == nil }) else { continue }
                for (index, card) in group.enumerated() { order[card.id] = (first.scannedAt, index) }
            }
        }
        return cards.sorted { a, b in
            let left = order[a.id] ?? (date: a.scannedAt, index: a.loadPlace ?? 0)
            let right = order[b.id] ?? (date: b.scannedAt, index: b.loadPlace ?? 0)
            return left.date == right.date ? left.index < right.index : left.date > right.date
        }
    }

    /// A box can contain several imports. Resolve a joined rescan to the card in the collection.
    public func showAddedCards(_ ids: [String], openSingle: ((String) -> Void)? = nil) async {
        let source = collectionSource
        let added = Set(ids)
        if !added.isSubset(of: Set(state.cards.map(\.cardId))) { await refresh() }
        guard source == collectionSource else { return }
        let matches = state.cards.filter { added.contains($0.cardId) }
        let targets = Set(matches.map { CardLogic.isRescan($0) && !$0.sameAs.isEmpty ? $0.sameAs : $0.cardId })
        let visible = targets.intersection(keptCards.map(\.cardId))
        guard !visible.isEmpty else {
            showToast("These cards are no longer in the library.")
            return
        }
        if let openSingle, visible.count == 1, let id = visible.first {
            openSingle(id)
            return
        }
        showCards(filter: .all, sort: .scan,
                  setFilter: ActiveSetFilter(year: "", brand: "", name: "Recently added", cardIds: visible))
    }

    public var lastLoadCards: [Card] {
        if let receipt = state.home?.loads?.first(where: { !$0.cardIDs.isEmpty }) {
            let cards = Dictionary(uniqueKeysWithValues: state.cards.map { ($0.id, $0) })
            return receipt.cardIDs.compactMap { cards[$0] }
        }
        guard let newest = state.cards.max(by: { $0.scannedAt < $1.scannedAt }), !newest.scannedAt.isEmpty else {
            return []
        }
        let key = CardLogic.loadKey(newest)
        let cards = state.cards.filter { CardLogic.loadKey($0) == key }
        guard cards.allSatisfy({ $0.stackPosition != nil }) else { return cards }
        return cards.sorted { ($0.loadPlace ?? 0) < ($1.loadPlace ?? 0) }
    }

    // The library's totals and the submission's sums are the server's own figures.

    /// The server sums unpriced cards as zero. Only show zero when a price was actually supplied.
    public var libraryValue: Double? {
        guard !keptCards.contains(where: { $0.priceUnconfirmed != true && $0.hasUnconfirmedPrice }),
              let value = state.totals.flatMap({ CardLogic.amount($0.value) }) else { return nil }
        return value == 0 && valuedCardCount == 0 ? nil : value
    }

    public var libraryCountLabel: String {
        let count = libraryCardCount
        return "\(count.formatted()) \(count == 1 ? "card" : "cards")"
    }

    /// Only count prices that can contribute to collection value. A graded sale is not a raw value.
    public var valuedCardCount: Int {
        keptCards.filter { card in
            [card.worth, card.value, card.priceUngraded].contains { CardLogic.amount($0) != nil }
        }.count
    }

    public var libraryCardCount: Int {
        state.totals?.cards ?? keptCards.count
    }

    public var submissionCount: Int {
        state.submission?.cards ?? submissionQueueCards.count
    }

    /// Verify a current aggregate against its own rows. Never substitute a locally calculated net.
    public var submissionValuesHeld: Bool {
        let queued = submissionQueueCards
        guard let total = state.submission else { return !queued.isEmpty }
        guard total.cards == queued.count,
              !queued.contains(where: { $0.unreliableSubmission || $0.submissionEstimateIssue != nil }) else { return true }
        func cents(_ text: String) -> Int? { CardLogic.cents(CardLogic.amount(text)) }
        guard let fee = CardLogic.cents(state.settings.fee), fee >= 0, let fees = cents(total.fees),
              Double(fees) == Double(fee) * Double(queued.count), let net = cents(total.net),
              let raw = cents(total.rawValue), let graded = cents(total.gradedValue),
              net == graded - raw - fees else { return true }
        // Older summaries did not include every grade or the eligibility decision.
        guard !queued.isEmpty, queued.allSatisfy({ $0.submissionEligible != nil && $0.priceUnconfirmed != nil })
        else { return false }
        var expectedRaw = 0, expectedGraded = 0
        for card in queued {
            // A held row contributes the same raw value to each side. Its fee still counts.
            let base = CardLogic.cents(card.rawQuoteAmount) ?? 0
            expectedRaw += base
            if base > 0, card.hasSubmissionQuote {
                guard let sale = cents(card.judgedPrice) else { return true }
                expectedGraded += sale
            } else {
                expectedGraded += base
            }
        }
        return raw != expectedRaw || graded != expectedGraded
    }

    /// What the queued submission nets after fees, by the server's sums; `nil` when the server does not say.
    public var submissionNet: Double? {
        guard !submissionValuesHeld else { return nil }
        return state.submission.flatMap { CardLogic.amount($0.net) }
    }

    public var needsLookCount: Int {
        keptCards.filter(\.needsLook).count
    }

    public var undecidedDuplicatesCount: Int {
        keptCards.filter(CardLogic.isUndecidedDuplicate).count
    }

    public var attentionCount: Int {
        keptCards.filter { $0.needsLook || CardLogic.isUndecidedDuplicate($0) }.count
    }

    public var worthGradingCount: Int {
        keptCards.filter { $0.meetsGradingTarget }.count
    }

    /// Never promote another copy based on a stale or disputed leader.
    public func comparableLeaders(_ copies: PhysicalCopies) -> [String] {
        copies.leaders.allSatisfy { id in
            guard let card = card(withId: id) else { return false }
            return !card.aiGradingPaused && sharedImageIssue(for: card) == nil
        } ? copies.leaders : []
    }

    public func canMeasureCard(_ card: Card) -> Bool {
        !card.hasPositionConflict && !card.isProtected && !card.frontFile.isEmpty
            && sharedImageIssue(for: card) == nil && card.gradeReview?.action != "verify"
    }

    public func canRequestAIGrade(for card: Card) -> Bool {
        card.canRequestAIGrade && !card.pendingMatch && sharedImageIssue(for: card) == nil
    }

    public func canBatchAIGrade(for card: Card) -> Bool {
        card.canBatchAIGrade && !card.pendingMatch && sharedImageIssue(for: card) == nil
    }

    public func canTransformScan(_ card: Card) -> Bool {
        !card.hasPositionConflict && sharedImageIssue(for: card) == nil
    }

    public var unreadCount: Int {
        keptCards.filter(\.unread).count
    }

    public var availableRarities: [String] {
        Array(Set(CardLogic.starterRarities + state.cards.map(\.rarity).filter { !$0.isEmpty })).sorted()
    }

    public var availableCategories: [String] {
        Array(Set(CardLogic.starterCategories + state.cards.map(\.category).filter { !$0.isEmpty })).sorted()
    }

    public func card(withId id: String) -> Card? {
        state.cards.first { $0.cardId == id }
    }

    // MARK: - Card Inspection & Export

    public func loadInspectGeometry(cardId: String) async -> CardInspectGeometry? {
        guard !cardId.isEmpty, let client else { return nil }
        do {
            let result = try await client.fetchInspectGeometry(cardId)
            return isCurrent(client) ? result : nil
        } catch {
            return nil
        }
    }

    /// The submission CSV as the server writes it; `nil` when it could not be fetched.
    /// There is no CSV made on the device to fall back on: a failed export is said.
    public func exportSubmissionCSV(notify: Bool = true) async -> String? {
        guard !submissionValuesHeld else {
            if notify { showToast("Refresh the queue and verify the grades, prices and fee before exporting.") }
            return nil
        }
        let queued = submissionQueueCards
        guard let client else {
            if notify { showToast("Offline — connect to the server to export the CSV") }
            return nil
        }
        do {
            let csv = try await client.fetchSubmissionCSV()
            return isCurrent(client) && !submissionValuesHeld && queued == submissionQueueCards ? csv : nil
        } catch {
            if notify && isCurrent(client) { showToast("Could not export the PSA CSV: \(error.localizedDescription)") }
            return nil
        }
    }

    // MARK: - Card Mutations

    private static let refreshFields: Set<String> = [
        "year", "brand", "card_number", "player", "duplicate", "miscut", "protection",
        "own_grade", "value", "price_ungraded",
        "price_psa1", "price_psa2", "price_psa3", "price_psa4", "price_psa5",
        "price_psa6", "price_psa7", "price_psa8", "price_psa9", "price_psa10",
        "triage",
    ]

    /// A POST returns one row, which cannot supersede a full library received while saving.
    private func finishEdit(_ updated: Card, for edit: PendingEdit, from client: APIClient,
                            message: String, refresh: Bool = false, invalidatedSides: [String] = []) async -> Bool {
        guard isCurrent(client) else { return false }
        guard updated.id == edit.card.id else {
            showToast("The server returned a different card. Refresh and check this edit.")
            return false
        }
        var current = await canPublish(edit, from: client)
        if current, !invalidatedSides.isEmpty {
            // Cache keys come from the current scan. Never evict its replacement.
            guard await invalidateScanImages(updated, sides: invalidatedSides, client: client) else { return false }
            current = await canPublish(edit, from: client)
        }
        guard current else {
            // The refresh may have reached the server before the save. A matching
            // catalogue version can confirm the edit, never its prices or media.
            guard isCurrent(client) else { return false }
            let previous = snapshotGeneration
            await self.refresh()
            guard isCurrent(client) else { return false }
            if snapshotGeneration != previous, connectionStatus.isOnline,
               let version = updated.editVersion, !version.isEmpty,
               card(withId: updated.id)?.editVersion == version { return true }
            showToast("Couldn’t confirm this save. Review the latest card details.")
            return false
        }
        let totalsChanged = replaceCard(updated)
        if let id = updated.activityID { showToast(message, undo: edit.card.hasPositionConflict ? nil : id) }
        await saveEditedSnapshot(from: client, refresh: totalsChanged || updated.activityID != nil || refresh)
        return isCurrent(client)
    }

    /// Check the displayed selection and the current library, including a refresh during confirmation.
    private func canEdit(_ cards: [Card]) -> Bool {
        guard !cards.isEmpty else { return false }
        let ids = Set(cards.map(\.id))
        guard !cards.contains(where: \.hasPositionConflict),
              !state.cards.contains(where: { ids.contains($0.id) && $0.hasPositionConflict }) else {
            showToast("Review feeder positions in Rescan Center before editing these cards.")
            return false
        }
        return true
    }

    public func updateCard(_ cardId: String, changes: [String: String], version: String? = nil) async -> Bool {
        guard let client else { showToast("Offline — connect to the server to edit"); return false }
        guard let edit = beginEdit(cardId) else { return false }
        if edit.card.hasPositionConflict {
            guard changes == ["protection": "manual"], !edit.card.isProtected, connectionStatus.isOnline,
                  edit.card.editVersion?.isEmpty == false, version == nil || version == edit.card.editVersion else {
                showToast("Review feeder positions in Rescan Center before editing this card.")
                return false
            }
        }
        if changes["own_grade"] != nil {
            if let issue = sharedImageIssue(for: edit.card) {
                showToast(issue)
                return false
            }
            if edit.card.gradeReview?.action == "verify" {
                showToast("Check the scan pair before setting a grade.")
                return false
            }
        }
        do {
            let updated = try await client.updateCard(cardId, changes: changes,
                                                      version: version ?? edit.card.editVersion)
            return await finishEdit(updated, for: edit, from: client, message: "Card saved",
                                    refresh: changes.keys.contains(where: Self.refreshFields.contains))
        } catch {
            guard isCurrent(client) else { return false }
            if case let APIError.httpError(status, _) = error, status == 409 || status == 422 {
                await refresh()
                guard isCurrent(client) else { return false }
            }
            showToast(error.localizedDescription)
            return false
        }
    }

    public func rotateCard(_ cardId: String, side: String, degrees: Int) async {
        guard let client else { showToast("Offline — connect to the server to edit"); return }
        guard let edit = beginEdit(cardId), canEdit([edit.card]) else { return }
        if let issue = sharedImageIssue(for: edit.card) {
            showToast(issue)
            return
        }
        do {
            let updated = try await client.rotateCard(cardId, side: side, degrees: degrees,
                                                      version: edit.card.editVersion)
            _ = await finishEdit(updated, for: edit, from: client, message: "Rotated \(side)",
                                 refresh: true, invalidatedSides: [side])
        } catch {
            showError(error, from: client)
        }
    }

    public func swapCard(_ cardId: String) async {
        guard let client else { showToast("Offline — connect to the server to edit"); return }
        guard let edit = beginEdit(cardId), canEdit([edit.card]) else { return }
        if let issue = sharedImageIssue(for: edit.card) {
            showToast(issue)
            return
        }
        do {
            let updated = try await client.swapCard(cardId, version: edit.card.editVersion)
            _ = await finishEdit(updated, for: edit, from: client, message: "Swapped front and back",
                                 refresh: true, invalidatedSides: ["front", "back"])
        } catch {
            showError(error, from: client)
        }
    }

    /// Has the AI grader grade one card now. Returns whether it did.
    @discardableResult
    public func aiGradeCard(_ cardId: String) async -> Bool {
        guard externalServiceAllowed() else { return false }
        guard let client else { showToast("Offline — connect to the server to AI grade a card"); return false }
        guard canDispatchReaderWork(cardID: cardId), let card = card(withId: cardId),
              canRequestAIGrade(for: card), !aiGradingCardIds.contains(cardId) else { return false }
        aiGradingCardIds.insert(cardId)
        defer { if isCurrent(client) { aiGradingCardIds.remove(cardId) } }
        do {
            let updated = try await client.aiGradeCard(cardId)
            guard isCurrent(client), updated.cardId == cardId, canDispatchReaderWork(cardID: cardId),
                  self.card(withId: cardId) == card, sharedImageIssue(for: card) == nil else { return false }
            let totalsChanged = replaceCard(updated)
            await saveEditedSnapshot(from: client, refresh: totalsChanged)
            return isCurrent(client) && updated.hasAIGrade
        } catch APIError.httpError(404, _) {
            guard isCurrent(client) else { return false }
            showToast("This server has no AI grader yet. It comes with its next update.")
        } catch {
            showError(error, from: client)
        }
        return false
    }

    public func deleteCard(_ cardId: String) async -> Bool {
        guard let card = card(withId: cardId) else { return false }
        return await deleteCard(card, source: collectionSource)
    }

    /// A refresh while a dialog is open must never authorize deletion of a newer edit.
    public func deleteCard(_ confirmed: Card, source: String) async -> Bool {
        guard let client else { showToast("Offline — connect to the server to delete"); return false }
        guard canEdit([confirmed]) else { return false }
        guard source == collectionSource, let current = card(withId: confirmed.cardId),
              current.editVersion == confirmed.editVersion,
              confirmed.editVersion != nil || current == confirmed else {
            showToast("This card changed. Review it before deleting.")
            return false
        }
        do {
            let receipt = try await client.deleteCard(confirmed.cardId, version: confirmed.editVersion)
            guard isCurrent(client) else { return false }
            showToast("Deleted \(confirmed.cardId)", undo: receipt.activityID)
            await refresh()
            return isCurrent(client)
        } catch {
            guard isCurrent(client) else { return false }
            if case APIError.httpError(409, _) = error {
                await refresh()
                if isCurrent(client) { showToast("This card changed. Review it before deleting.") }
            } else {
                showToast(error.localizedDescription)
            }
            return false
        }
    }

    public func setKeptApart(cards: [Card], value: String) async {
        guard let client, canEdit(cards) else { return }
        do {
            if cards.count == 1 {
                guard let edit = beginEdit(cards[0].id) else { return }
                let updated = try await client.updateCard(cards[0].cardId, changes: ["kept_apart": value],
                                                          version: cards[0].editVersion)
                _ = await finishEdit(updated, for: edit, from: client, message: "Set-aside list updated")
            } else {
                _ = try await client.setKeptApart(cardIds: cards.map(\.cardId), keptApart: value)
                guard isCurrent(client) else { return }
                await refresh()
            }
        } catch {
            showError(error, from: client)
        }
    }

    public func setTriage(cards: [Card], status: TriageStatus) async {
        guard canEdit(cards) else { return }
        guard let client else {
            showToast("Offline — connect to the server to update triage")
            return
        }
        let ids = cards.map(\.cardId)
        do {
            let result = try await client.setTriage(cardIds: ids, triage: status.rawValue)
            guard isCurrent(client) else { return }
            let idSet = Set(ids)
            // Publish once. Each write to state rebuilds the scan index for every card.
            var updated = state.cards
            for idx in updated.indices where idSet.contains(updated[idx].cardId) {
                updated[idx].triage = status.rawValue
            }
            state.cards = updated
            let verb = status == .none ? "Cleared triage on" : "Marked"
            let suffix = status == .none ? "" : " as \(status.label)"
            showToast("\(verb) \(cards.count) card\(cards.count == 1 ? "" : "s")\(suffix)", undo: result.activityID)
            await refresh()
        } catch {
            showError(error, from: client)
        }
    }
}
