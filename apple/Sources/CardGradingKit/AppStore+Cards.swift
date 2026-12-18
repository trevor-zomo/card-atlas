import Foundation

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
            activeSet: activeSetFilter
        )
    }

    public var setAsideCards: [Card] {
        state.cards
            .filter(CardLogic.isToSetAside)
            .sorted { a, b in
                if a.scannedAt != b.scannedAt { return a.scannedAt > b.scannedAt }
                return (a.loadPlace ?? 0) < (b.loadPlace ?? 0)
            }
    }

    /// A box can contain several imports. Resolve a joined rescan to the card in the collection.
    public func showAddedCards(_ ids: [String], openSingle: ((String) -> Void)? = nil) async {
        let added = Set(ids)
        if !added.isSubset(of: Set(state.cards.map(\.cardId))) { await refresh() }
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
        guard let newest = state.cards.max(by: { $0.scannedAt < $1.scannedAt }), !newest.scannedAt.isEmpty else {
            return []
        }
        let key = CardLogic.loadKey(newest)
        return state.cards
            .filter { CardLogic.loadKey($0) == key }
            .sorted { ($0.loadPlace ?? 0) < ($1.loadPlace ?? 0) }
    }

    // The library's totals and the submission's sums are the server's own figures.

    /// The server sums unpriced cards as zero. Only show zero when a price was actually supplied.
    public var libraryValue: Double? {
        guard let value = state.totals.flatMap({ CardLogic.amount($0.value) }) else { return nil }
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

    /// What the queued submission nets after fees, by the server's sums; `nil` when the server does not say.
    public var submissionNet: Double? {
        state.submission.flatMap { CardLogic.amount($0.net) }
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
        keptCards.filter(\.worthGrading).count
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
            return try await client.fetchInspectGeometry(cardId)
        } catch {
            return nil
        }
    }

    /// The submission CSV as the server writes it; `nil` when it could not be fetched.
    /// There is no CSV made on the device to fall back on: a failed export is said.
    public func exportSubmissionCSV(notify: Bool = true) async -> String? {
        guard let client else {
            if notify { showToast("Offline — connect to the server to export the CSV") }
            return nil
        }
        do {
            return try await client.fetchSubmissionCSV()
        } catch {
            if notify { showToast("Could not export the PSA CSV: \(error.localizedDescription)") }
            return nil
        }
    }

    // MARK: - Card Mutations

    private static let refreshFields: Set<String> = [
        "year", "brand", "card_number", "player", "duplicate",
        "own_grade", "value", "price_ungraded", "price_psa6", "price_psa7", "price_psa8", "price_psa9", "price_psa10",
        "triage",
    ]

    public func updateCard(_ cardId: String, changes: [String: String], version: String? = nil) async -> Bool {
        guard let client else { showToast("Offline — connect to the server to edit"); return false }
        let source = collectionSource
        do {
            let updated = try await client.updateCard(cardId, changes: changes,
                                                      version: version ?? card(withId: cardId)?.editVersion)
            guard source == collectionSource else { return false }
            replaceCard(updated)
            if let id = updated.activityID { showToast("Card saved", undo: id) }
            if updated.activityID != nil || changes.keys.contains(where: Self.refreshFields.contains) {
                await refresh()
            }
            return true
        } catch {
            guard source == collectionSource else { return false }
            if case let APIError.httpError(status, _) = error, status == 409 || status == 422 {
                await refresh()
                guard source == collectionSource else { return false }
            }
            showToast(error.localizedDescription)
            return false
        }
    }

    public func rotateCard(_ cardId: String, side: String, degrees: Int) async {
        guard let client else { showToast("Offline — connect to the server to edit"); return }
        do {
            let updated = try await client.rotateCard(cardId, side: side, degrees: degrees,
                                                      version: card(withId: cardId)?.editVersion)
            let path = side == "front" ? updated.frontFile : updated.backFile
            if !path.isEmpty { await cache.invalidateImage(relativePath: imageCacheKey(path)) }
            await invalidateCornerImages(cardId: cardId, sides: [side])
            imageVersions[cardId, default: 0] += 1
            replaceCard(updated)
            if let id = updated.activityID { showToast("Rotated \(side)", undo: id) }
            await refresh()
        } catch {
            showToast(error.localizedDescription)
        }
    }

    public func swapCard(_ cardId: String) async {
        guard let client else { showToast("Offline — connect to the server to edit"); return }
        do {
            let updated = try await client.swapCard(cardId, version: card(withId: cardId)?.editVersion)
            if !updated.frontFile.isEmpty { await cache.invalidateImage(relativePath: imageCacheKey(updated.frontFile)) }
            if !updated.backFile.isEmpty { await cache.invalidateImage(relativePath: imageCacheKey(updated.backFile)) }
            await invalidateCornerImages(cardId: cardId, sides: ["front", "back"])
            imageVersions[cardId, default: 0] += 1
            if let id = updated.activityID { showToast("Swapped front and back", undo: id) }
            await refresh()
        } catch {
            showToast(error.localizedDescription)
        }
    }

    /// Has the AI grader grade one card now. Returns whether it did.
    @discardableResult
    public func aiGradeCard(_ cardId: String) async -> Bool {
        guard let client else { showToast("Offline — connect to the server to AI grade a card"); return false }
        guard !aiGradingCardIds.contains(cardId) else { return false }
        aiGradingCardIds.insert(cardId)
        defer { aiGradingCardIds.remove(cardId) }
        do {
            replaceCard(try await client.aiGradeCard(cardId))
            return true
        } catch APIError.httpError(404, _) {
            showToast("This server has no AI grader yet. It comes with its next update.")
        } catch {
            showToast(error.localizedDescription)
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
        guard source == collectionSource, let current = card(withId: confirmed.cardId),
              current.editVersion == confirmed.editVersion,
              confirmed.editVersion != nil || current == confirmed else {
            showToast("This card changed. Review it before deleting.")
            return false
        }
        do {
            let receipt = try await client.deleteCard(confirmed.cardId, version: confirmed.editVersion)
            guard source == collectionSource else { return false }
            showToast("Deleted \(confirmed.cardId)", undo: receipt.activityID)
            await refresh()
            return source == collectionSource
        } catch {
            guard source == collectionSource else { return false }
            if case APIError.httpError(409, _) = error {
                await refresh()
                if source == collectionSource { showToast("This card changed. Review it before deleting.") }
            } else {
                showToast(error.localizedDescription)
            }
            return false
        }
    }

    public func setKeptApart(cards: [Card], value: String) async {
        guard let client, !cards.isEmpty else { return }
        do {
            if cards.count == 1 {
                let updated = try await client.updateCard(cards[0].cardId, changes: ["kept_apart": value],
                                                          version: cards[0].editVersion)
                replaceCard(updated)
                if let id = updated.activityID {
                    showToast("Set-aside list updated", undo: id)
                    await refresh()
                }
            } else {
                _ = try await client.setKeptApart(cardIds: cards.map(\.cardId), keptApart: value)
                await refresh()
            }
        } catch {
            showToast(error.localizedDescription)
        }
    }

    public func setTriage(cards: [Card], status: TriageStatus) async {
        guard !cards.isEmpty else { return }
        guard let client else {
            showToast("Offline — connect to the server to update triage")
            return
        }
        let ids = cards.map(\.cardId)
        do {
            let result = try await client.setTriage(cardIds: ids, triage: status.rawValue)
            let idSet = Set(ids)
            for idx in state.cards.indices where idSet.contains(state.cards[idx].cardId) {
                state.cards[idx].triage = status.rawValue
            }
            let verb = status == .none ? "Cleared triage on" : "Marked"
            let suffix = status == .none ? "" : " as \(status.label)"
            showToast("\(verb) \(cards.count) card\(cards.count == 1 ? "" : "s")\(suffix)", undo: result.activityID)
            await refresh()
        } catch {
            showToast(error.localizedDescription)
        }
    }
}
