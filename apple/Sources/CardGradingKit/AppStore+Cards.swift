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
        CardLogic.closerLookOrder(state.cards, heldCardIDs: sharedImageHeldIDs)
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
            storage: selectedSort == .storage ? state.home?.storage : nil,
            heldCardIDs: sharedImageHeldIDs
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

    private var sharedImageSeedIDs: Set<String> {
        var seeds: Set<String> = []
        for item in state.home?.inbox?.items ?? [] where item.needsSeparateImages {
            seeds.insert(item.id)
        }
        for item in state.identityQueue?.items ?? [] where item.sharedImage == true || item.pageDispute == true {
            seeds.insert(item.id)
        }
        if let step = state.home?.cleanup?.current, step.scan.needsSeparateImages {
            seeds.insert(step.cardID)
            seeds.insert(step.scan.cardID)
        }
        return seeds
    }

    private var sharedImageHeldIDs: Set<String> {
        linkedHolds.sharedImage
    }

    internal var linkedHolds: CardLogic.LinkedCardHolds {
        CardLogic.linkedHolds(in: state.cards, extraSharedIDs: sharedImageSeedIDs)
    }

    public func activePositionConflictIssue(for id: String) -> String? {
        activePositionConflictIssue(for: id, card: nil)
    }

    public func activePositionConflictIssue(for card: Card) -> String? {
        activePositionConflictIssue(for: card.cardId, card: card)
    }

    internal func activePositionConflictIssue(for id: String, card extraCard: Card?) -> String? {
        positionConflictIssue(for: id, card: extraCard)
    }

    public func activePositionConflictTargetID(for card: Card) -> String? {
        positionConflictTargetID(for: card)
    }

    public func activeGradingConflictIssue(for id: String) -> String? {
        activeGradingConflictIssue(for: id, card: nil)
    }

    public func activeGradingConflictIssue(for card: Card) -> String? {
        activeGradingConflictIssue(for: card.cardId, card: card)
    }

    internal func activeGradingConflictIssue(for id: String, card extraCard: Card?) -> String? {
        if let issue = extraCard?.gradingIssue ?? card(withId: id)?.gradingIssue { return issue }
        return linkedMembers(for: id, card: extraCard).compactMap(\.gradingIssue).first
    }

    public func isOwnershipOrPairHeld(for card: Card) -> Bool {
        let holds = linkedHolds
        if isValueOrGradeHeld(card, holds: holds) { return true }
        // A displayed row can carry a link that the current snapshot no longer contains.
        return card.duplicate == "rescan" && holds.ownershipOrPairHeld(card.sameAs)
    }

    public func hasActiveMeasurementHold(for card: Card) -> Bool {
        hasMeasurementHold(for: card)
    }

    public func activeScanLimitReason(for card: Card) -> String {
        scanLimitReason(for: card)
    }

    public func cardReview(for card: Card) -> CardReviewSummary {
        card.review(
            sharedIssue: sharedImageIssue(for: card),
            positionIssue: activePositionConflictIssue(for: card),
            verifyHold: hasVerifyHold(for: card),
            gradingIssue: activeGradingConflictIssue(for: card)
        )
    }

    private func isValueOrGradeHeld(_ card: Card, holds: CardLogic.LinkedCardHolds) -> Bool {
        // The projection already includes the queue flags, position members and all
        // linked scans. Walking the full catalogue again per row stalls the main actor.
        card.cardId.isEmpty || holds.ownershipOrPairHeld(card.cardId)
            || card.hasSharedImage || card.gradeReview?.action == "verify" || card.hasPositionConflict
    }

    /// Validate the quote once per row. A stored personal value can still be useful
    /// when the server total includes a different, unverified guide amount.
    private func checkedValue(_ card: Card, holds: CardLogic.LinkedCardHolds) -> (amount: Double?, held: Bool) {
        func amount(_ text: String) -> Double? {
            guard let value = CardLogic.amount(text), value.isFinite, value >= 0 else { return nil }
            return value
        }
        let personal = amount(card.value)
        if card.hasUnconfirmedPrice {
            // Current snapshots explicitly suppress the disputed quote on the server.
            return (personal, card.priceUnconfirmed != true)
        }
        let worth = amount(card.worth)
        let raw = amount(card.priceUngraded)
        guard isValueOrGradeHeld(card, holds: holds) else { return (worth ?? personal ?? raw, false) }
        if card.hasManualPrices { return (personal ?? raw, false) }
        if let personal, personal > 0 {
            let conflict = (worth ?? 0) > 0
                && (CardLogic.cents(worth) == nil || CardLogic.cents(worth) != CardLogic.cents(personal))
            return (personal, conflict)
        }
        let withheld = (worth ?? 0) > 0 || (raw ?? 0) > 0
            || !card.priceProduct.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
        return (personal, withheld)
    }

    public var libraryValue: Double? {
        if case let .amount(value) = libraryValueSummary { return value }
        return nil
    }

    /// Complete, non-overlapping position plans that every listed member in the current
    /// snapshot agrees on, matching the server's `copy_positions.Inventory` projection.
    private var authoritativePositionReviews: Set<PositionReview> {
        var byID: [String: Card] = [:]
        var duplicateIDs: Set<String> = []
        var plans: Set<PositionReview> = []
        var ownerByMember: [String: PositionReview] = [:]
        var invalidPlans: Set<PositionReview> = []

        for card in state.cards {
            if !card.cardId.isEmpty, byID.updateValue(card, forKey: card.cardId) != nil {
                duplicateIDs.insert(card.cardId)
            }
            if let plan = card.positionReview {
                plans.insert(plan)
                if !plan.members.contains(card.cardId) {
                    invalidPlans.insert(plan)
                }
                for member in plan.members {
                    if let existing = ownerByMember[member], existing != plan {
                        invalidPlans.insert(existing)
                        invalidPlans.insert(plan)
                    } else {
                        ownerByMember[member] = plan
                    }
                }
            }
        }

        guard !plans.isEmpty else { return [] }
        return plans.filter { plan in
            guard plan.complete, !invalidPlans.contains(plan) else { return false }
            let allAgree = plan.members.allSatisfy { id in
                guard !duplicateIDs.contains(id), let row = byID[id] else { return false }
                return row.positionReview == plan && row.positionConflict != false
            }
            guard allAgree else { return false }
            let countedOK = plan.counted.allSatisfy { id in
                guard let row = byID[id] else { return false }
                return row.duplicate != "rescan" && row.secondLook != "yes" && row.secondLook != "review"
            }
            let unassignedOK = plan.unassigned.allSatisfy { id in
                guard let row = byID[id] else { return false }
                return row.duplicate.isEmpty && row.sameAs.isEmpty && row.secondLook == "review"
            }
            return countedOK && unassignedOK
        }
    }

    private func isAuthoritativeUnassignedPositionPass(
        _ card: Card,
        authoritativePlans: Set<PositionReview>
    ) -> Bool {
        guard let plan = card.positionReview,
              authoritativePlans.contains(plan),
              plan.unassigned.contains(card.cardId) else { return false }
        return true
    }

    /// An old cached total may still include a guide quote that is now on hold.
    /// Compare the contributing records in cents without substituting an estimate
    /// for a missing server total. An explicitly priced zero is still a price.
    public var libraryValueSummary: CollectionValueSummary {
        let holds = linkedHolds
        let members = keptCards
        let valued = members.filter { checkedValue($0, holds: holds).amount != nil }.count
        let authoritativePlans = authoritativePositionReviews
        let disputed = !holds.sharedImage.isEmpty || !holds.verify.isEmpty || !holds.positionConflict.isEmpty
            || state.cards.contains { isValueOrGradeHeld($0, holds: holds) }
            || members.contains(where: \.hasUnconfirmedPrice)
        if state.cards.contains(where: {
            $0.hasPositionConflict
                && !isAuthoritativeUnassignedPositionPass($0, authoritativePlans: authoritativePlans)
                && checkedValue($0, holds: holds).held
        }) {
            return .unavailable(valuedCount: valued, held: true)
        }
        guard let totals = state.totals, let total = CardLogic.amount(totals.value),
              let cents = CardLogic.cents(total), cents >= 0 else {
            let held = members.contains { checkedValue($0, holds: holds).held }
            return held || valued > 0 ? .unavailable(valuedCount: valued, held: held) : .none
        }
        // Older servers can send a subset of a clean collection with a library-wide
        // total. A disputed amount always requires the entire counted collection.
        if disputed || totals.cards <= members.count {
            if case .unavailable = checkedAggregate(members, count: totals.cards, total: total, holds: holds) {
                return .unavailable(valuedCount: valued, held: true)
            }
        }
        return cents == 0 && valued == 0 ? .none : .amount(total)
    }

    /// Value summary for CardsView: uses the verified server total for the whole library,
    /// and a locally validated sum for narrowed subsets without leaking untrusted guide values.
    public func cardsValueSummary(for cards: [Card], showsWholeLibrary: Bool) -> CollectionValueSummary {
        if showsWholeLibrary { return libraryValueSummary }
        // Include both snapshots so a stale view cannot drop an old or newly discovered link.
        let holds = CardLogic.linkedHolds(in: state.cards + cards, extraSharedIDs: sharedImageSeedIDs)
        return checkedAggregate(cards, excludingRepeats: true, holds: holds)
    }

    /// Value summary for a single set inventory row, withholding raw server aggregates
    /// whenever a card in the set carries an untrusted guide value.
    public func setValueSummary(for set: SetInventory) -> CollectionValueSummary {
        let key = GuideSet.id(year: set.year, brand: set.brand)
        return setValueSummary(for: set, members: inventoryMembers[key] ?? [], holds: linkedHolds)
    }

    private var inventoryMembers: [String: [Card]] {
        let authoritativePlans = authoritativePositionReviews
        return Dictionary(grouping: state.cards.filter {
            // Completed, authoritative plans distinguish counted copies from unassigned passes.
            // A malformed, incomplete, nil or mismatched plan still needs to hold a disputed quote.
            !GuideSet.numberKey($0.cardNumber).isEmpty &&
                (!CardLogic.isRescan($0)
                    || ($0.hasPositionConflict
                        && !isAuthoritativeUnassignedPositionPass($0, authoritativePlans: authoritativePlans)))
        }) { GuideSet.id(year: $0.year, brand: $0.brand) }
    }

    /// Compare money as whole cents and withhold a cached aggregate if any contributing
    /// record is missing, disputed, repeated or no longer backs the amount shown.
    private func checkedAggregate(
        _ members: [Card], count: Int? = nil, total: Double? = nil,
        excludingRepeats: Bool = false, holds: CardLogic.LinkedCardHolds
    ) -> CollectionValueSummary {
        var sum = 0
        var valued = 0
        var seen: Set<String> = []
        var withheld = false
        for card in members {
            let value = checkedValue(card, holds: holds)
            if value.held { withheld = true }
            // Count a linked repeat only as evidence. Separate copies retain their own IDs.
            if excludingRepeats && CardLogic.isRescan(card) { continue }
            guard !card.cardId.isEmpty, seen.insert(card.cardId).inserted else {
                withheld = true
                continue
            }
            if let quote = value.amount {
                guard let cents = CardLogic.cents(quote), cents >= 0, sum <= Int.max - cents else {
                    withheld = true
                    continue
                }
                sum += cents
                valued += 1
            }
        }
        if let count, count != seen.count { withheld = true }
        if let total, sum != CardLogic.cents(total) { withheld = true }
        if withheld { return .unavailable(valuedCount: valued, held: true) }
        if let total { return total > 0 ? .amount(total) : .none }
        return valued > 0 ? .amount(Double(sum) / 100) : .none
    }

    private func setValueSummary(
        for set: SetInventory, members: [Card], holds: CardLogic.LinkedCardHolds
    ) -> CollectionValueSummary {
        checkedAggregate(members, count: set.copies, total: set.value, excludingRepeats: true, holds: holds)
    }

    /// Aggregate value across sets, withheld if any set includes an untrusted guide value.
    public var setsValueSummary: CollectionValueSummary {
        let holds = linkedHolds
        var sum = 0.0
        var valuedSets = 0
        var totalValuedCards = 0
        var hasHeldSet = false
        let inventory = inventoryMembers
        for set in state.sets {
            let key = GuideSet.id(year: set.year, brand: set.brand)
            switch setValueSummary(for: set, members: inventory[key] ?? [], holds: holds) {
            case .amount(let value):
                sum += value
                valuedSets += 1
            case .unavailable(let valuedCount, _):
                hasHeldSet = true
                totalValuedCards += valuedCount
            case .none:
                break
            }
        }
        if hasHeldSet {
            return .unavailable(valuedCount: totalValuedCards, held: true)
        }
        return valuedSets > 0 ? .amount(abs(sum) < 1e-9 ? 0 : sum) : .none
    }

    /// Browses sets while ranking `.value` strictly by trusted set totals rather than raw held values.
    public func browsedSets(search: String = "", order: SetInventory.Order = .owned) -> [SetInventory] {
        guard order == .value else {
            return SetInventory.browse(state.sets, search: search, order: order)
        }
        let holds = linkedHolds
        let matches = SetInventory.browse(state.sets, search: search, order: .owned)
        let inventory = inventoryMembers
        func rank(_ set: SetInventory) -> (Int, Double) {
            let key = GuideSet.id(year: set.year, brand: set.brand)
            return switch setValueSummary(for: set, members: inventory[key] ?? [], holds: holds) {
            case .amount(let value): (1, value)
            case .none: (0, 0)
            case .unavailable: (-1, 0)
            }
        }
        return matches.map { ($0, rank($0)) }.sorted { left, right in
            let (a, ra) = left, (b, rb) = right
            if ra.0 != rb.0 { return ra.0 > rb.0 }
            if ra.1 != rb.1 { return ra.1 > rb.1 }
            if a.have != b.have { return a.have > b.have }
            return a.displayTitle.localizedStandardCompare(b.displayTitle) == .orderedAscending
        }.map { $0.0 }
    }

    /// Verified value label for an import receipt, withholding raw server value when any card
    /// in that import currently has a withheld guide value.
    public func importValueLabel(for load: ImportReceipt) -> String {
        let ids = Set(load.cardIDs)
        let members = state.cards.filter { ids.contains($0.cardId) }
        guard ids.count == load.cardIDs.count, members.count == ids.count,
              Set(members.map(\.cardId)) == ids, let total = CardLogic.amount(load.value),
              let cents = CardLogic.cents(total), cents >= 0,
              load.added >= 0, load.priced >= 0, load.priced <= load.added else {
            return "Unavailable"
        }
        let holds = linkedHolds
        let authoritativePlans = authoritativePositionReviews
        // Completed, authoritative position plans exclude unassigned passes from load.added
        // and load.value on the server (`load_history.py`); nil, incomplete or mismatched
        // plans still withhold on any disputed quote.
        let checkedMembers = members.filter {
            !isAuthoritativeUnassignedPositionPass($0, authoritativePlans: authoritativePlans)
        }
        let result = checkedAggregate(
            checkedMembers, count: load.added, total: total, excludingRepeats: true, holds: holds
        )
        let valued = checkedMembers.filter {
            !CardLogic.isRescan($0) && checkedValue($0, holds: holds).amount != nil
        }.count
        switch result {
        case .unavailable:
            return "Unavailable"
        case .amount:
            return load.priced > 0 && load.priced <= valued ? load.valueLabel : "Unavailable"
        case .none:
            return load.priced <= valued ? load.valueLabel : "Unavailable"
        }
    }

    /// Active grading opportunities from the inbox, excluding cards whose scans, positions
    /// or PSA history are currently held.
    public func activeOpportunityCards(from ids: [String]) -> [Card] {
        let holds = linkedHolds
        return ids.compactMap { id in
            guard let card = card(withId: id),
                  !CardLogic.isRescan(card),
                  !isValueOrGradeHeld(card, holds: holds),
                  !holds.gradingConflict.contains(card.cardId),
                  !card.hasGradingConflict,
                  !card.hasInvalidMeasurementState,
                  !card.hasUnconfirmedPrice else { return nil }
            return card
        }
    }

    /// Verified match summary for Card Show Mode, withholding untrusted guide prices and
    /// saved centering while held and preserving genuine manual prices.
    public func matchSummary(for card: Card) -> CardMatchSummary {
        CardLogic.matchSummary(
            for: card,
            ownershipHeld: isOwnershipOrPairHeld(for: card),
            measurementHeld: hasActiveMeasurementHold(for: card)
        )
    }

    /// Summary state for the PSA queue strip and macOS menu bar, withholding stale fees
    /// when totals are held without a verified fee-only net and flagging stale counts.
    public var submissionSummary: SubmissionSummaryPresentation {
        let queuedCount = submissionQueueCards.count
        let serverCount = state.submission?.cards
        let held = submissionValuesHeld
        let net = submissionNet
        let s = state.submission
        let fees: Double? = (held && net == nil) ? nil : s.flatMap { CardLogic.amount($0.fees) }
        let rawValue: Double? = held ? nil : s.flatMap { CardLogic.amount($0.rawValue) }
        let gradedValue: Double? = held ? nil : s.flatMap { CardLogic.amount($0.gradedValue) }
        let status: SubmissionSummaryPresentation.Status?
        if held {
            status = net.map(SubmissionSummaryPresentation.Status.heldFeesOnly) ?? .reviewRequired
        } else if queuedCount > 0, let net {
            status = .verifiedNet(net)
        } else {
            status = nil
        }
        let staleServerQueue = held && ((serverCount ?? 0) > 0 || (s.flatMap { CardLogic.amount($0.fees) } ?? 0) != 0)
        return SubmissionSummaryPresentation(
            cardCount: queuedCount,
            isHeld: held,
            fees: fees,
            rawValue: rawValue,
            gradedValue: gradedValue,
            net: net,
            status: status,
            showInMenuBar: queuedCount > 0 || staleServerQueue
        )
    }

    public var libraryCountLabel: String {
        let count = libraryCardCount
        return "\(count.formatted()) \(count == 1 ? "card" : "cards")"
    }

    /// Only count prices that can contribute to collection value. A graded sale is not a raw value.
    public var valuedCardCount: Int {
        let holds = linkedHolds
        return keptCards.filter { checkedValue($0, holds: holds).amount != nil }.count
    }

    public var libraryCardCount: Int {
        state.totals?.cards ?? keptCards.count
    }

    public var submissionCount: Int {
        state.submission?.cards ?? submissionQueueCards.count
    }

    public var submissionValuesHeld: Bool { invalidSubmission(allowFeesOnly: false) }

    private func hasUnresolvedRead(for card: Card, members: [Card], memberIDs: Set<String>) -> Bool {
        if pendingReadIssue(for: card.cardId) != nil { return true }
        if members.contains(where: {
            hasUnsavedPairReview(for: $0.cardId)
                || deviceReadingCardIds.contains($0.cardId)
                || (isReadingOnDevice && ($0.unread || $0.cardCode.isEmpty))
        }) {
            return true
        }
        let source = collectionSource
        return directedMacReads.values.contains { entry in
            entry.target.source == source
                && (memberIDs.contains(entry.target.scanID) || memberIDs.contains(entry.target.originalID))
                && (entry.uncertain || entry.superseded || entry.job?.isRunning == true)
        }
    }

    /// Verify the server's figures against their own rows. A queue of paused manual
    /// prices can still show the confirmed fee, without enabling a grade or export.
    private func invalidSubmission(allowFeesOnly: Bool) -> Bool {
        let queued = submissionQueueCards
        guard let total = state.submission else { return !queued.isEmpty }
        let holds = linkedHolds
        let feesOnly = allowFeesOnly && !queued.isEmpty && queued.allSatisfy {
            $0.submissionEligible == false && $0.hasManualPrices && $0.priceUnconfirmed == false
                && $0.judgedGrade.isEmpty && $0.judgedPrice.isEmpty && $0.gradingGain.isEmpty && !$0.worthGrading
        }
        guard total.cards == queued.count,
              !queued.contains(where: { card in
                  let members = linkedMembers(for: card.cardId, card: card)
                  let memberIDs = Set(([card.cardId] + members.map(\.cardId)).filter { !$0.isEmpty })
                  let hasShared = card.cardId.isEmpty || holds.sharedImage.contains(card.cardId) || card.hasSharedImage
                  let hasPosition = holds.positionConflict.contains(card.cardId) || card.hasPositionConflict
                  let hasGrading = holds.gradingConflict.contains(card.cardId) || card.hasGradingConflict
                  let hasPendingRead = hasUnresolvedRead(for: card, members: members, memberIDs: memberIDs)
                  let hasCheckPair = state.identityQueue?.items.contains {
                      memberIDs.contains($0.id) && $0.checkPair == true
                  } == true
                  let hasVerify = holds.verify.contains(card.cardId) || card.gradeReview?.action == "verify"
                      || hasCheckPair
                  return card.unreliableSubmission || card.submissionEstimateIssue != nil
                      || hasShared || hasPosition || hasGrading || hasPendingRead || (hasVerify && !feesOnly)
              }) else { return true }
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
        guard !invalidSubmission(allowFeesOnly: true) else { return nil }
        return state.submission.flatMap { CardLogic.amount($0.net) }
    }

    public var needsLookCount: Int {
        keptCards.filter(\.needsLook).count
    }

    public var undecidedDuplicatesCount: Int {
        let holds = linkedHolds
        return keptCards.filter { CardLogic.isUndecidedDuplicate($0, holds: holds) }.count
    }

    public var attentionCount: Int {
        let holds = linkedHolds
        return keptCards.filter { $0.needsLook || CardLogic.isUndecidedDuplicate($0, holds: holds) }.count
    }

    public var worthGradingCount: Int {
        let holds = linkedHolds
        return keptCards.filter {
            $0.meetsGradingTarget && !holds.decisionHeld($0.cardId)
                && !$0.hasSharedImage && $0.gradeReview?.action != "verify"
                && !$0.hasPositionConflict && !$0.hasGradingConflict
        }.count
    }

    /// Presentation state for a collection tile, respecting live ownership and pair holds.
    public struct CardTilePresentation: Equatable, Sendable {
        public enum GradePill: Equatable, Sendable {
            case own(String)
            case protected
            case ai(Int, lowConfidence: Bool)
            case scan(Int, lowConfidence: Bool)
        }

        public enum PriceDisplay: Equatable, Sendable {
            case verified(Double)
            case manualOnly(Double)
        }

        public enum Status: Equatable, Sendable {
            case checkPositions
            case checkPSAHistory
            case checkScans
            case triage(TriageStatus)
            case checkIdentity
            case checkEdges
            case checkGrade
            case setAside
            case ownerQuote
            case gradeROI(guideOnly: Bool)
            case duplicate
            case review
            case watchlist
        }

        public let gradePill: GradePill?
        public let price: PriceDisplay?
        public let status: Status?
    }

    public func tilePresentation(for card: Card) -> CardTilePresentation {
        let posHeld = activePositionConflictIssue(for: card) != nil
        let gradingHeld = activeGradingConflictIssue(for: card) != nil
        let sharedOrVerifyHeld = sharedImageIssue(for: card) != nil || card.hasSharedImage || hasVerifyHold(for: card)
        let ownershipHeld = posHeld || sharedOrVerifyHeld

        let gradePill: CardTilePresentation.GradePill?
        if posHeld || gradingHeld || sharedOrVerifyHeld {
            gradePill = nil
        } else if !card.ownGrade.isEmpty {
            gradePill = .own(card.ownGrade)
        } else if card.isProtected {
            gradePill = .protected
        } else if card.aiGradingPaused {
            gradePill = nil
        } else if let grade = card.aiGradeNumber {
            gradePill = .ai(grade, lowConfidence: card.gradeReview?.level == "low")
        } else if let n = Int(card.scanGrade) {
            gradePill = .scan(n, lowConfidence: card.gradeReview?.level == "low")
        } else {
            gradePill = nil
        }

        let price: CardTilePresentation.PriceDisplay?
        if ownershipHeld {
            price = card.manualWorthAmount.map(CardTilePresentation.PriceDisplay.manualOnly)
        } else {
            let worth = card.worthAmount
            price = worth > 0 ? .verified(worth) : nil
        }

        let status: CardTilePresentation.Status?
        if posHeld {
            status = .checkPositions
        } else if gradingHeld {
            status = .checkPSAHistory
        } else if sharedOrVerifyHeld {
            status = .checkScans
        } else if !card.edgeReview.isEmpty || !card.cornerTipReview.isEmpty {
            status = .checkScans
        } else {
            let triage = CardLogic.triageStatus(of: card)
            if triage != .none {
                status = .triage(triage)
            } else if card.hasUnconfirmedPrice {
                status = .checkIdentity
            } else if card.gradeReview?.edgeStatus == "sensitive" {
                status = .checkEdges
            } else if card.gradeReview?.conflict == true {
                status = .checkGrade
            } else if CardLogic.isToSetAside(card) {
                status = .setAside
            } else if card.standaloneOwnerQuote {
                status = .ownerQuote
            } else if card.aiGradingPaused && !card.isProtected {
                status = .checkScans
            } else if card.meetsGradingTarget {
                status = .gradeROI(guideOnly: card.guideScenarioOnly)
            } else if CardLogic.isUndecidedDuplicate(card) {
                status = .duplicate
            } else if card.needsLook {
                status = .review
            } else if !CardLogic.watchedAlert(card).isEmpty {
                status = .watchlist
            } else {
                status = nil
            }
        }

        return CardTilePresentation(gradePill: gradePill, price: price, status: status)
    }

    /// Presentation state for the price-by-grade ladder, withholding guide quotes while held
    /// and stripping verified gains/markers from any shown owner manual prices.
    public struct CardValueLadderPresentation: Equatable, Sendable {
        public let ownershipHeld: Bool
        public let manualOnly: Bool
        public let rows: [LadderRow]
        public let manualOwnerValue: Double?
        public let showVerifiedEstimates: Bool
    }

    public func valueLadderPresentation(for card: Card) -> CardValueLadderPresentation {
        let ownershipHeld = isOwnershipOrPairHeld(for: card)
        let gradingHeld = activeGradingConflictIssue(for: card) != nil
        let manualOnly = card.hasManualPrices && !card.hasUnconfirmedPrice
        let paused = card.aiGradingPaused || ownershipHeld || gradingHeld
        let rows: [LadderRow]
        if card.hasUnconfirmedPrice {
            rows = []
        } else if ownershipHeld {
            rows = manualOnly ? card.ladder.map { LadderRow(grade: $0.grade, price: $0.price) } : []
        } else if gradingHeld {
            rows = card.ladder.map { LadderRow(grade: $0.grade, price: $0.price) }
        } else {
            rows = card.ladder
        }
        let personal = CardLogic.amount(card.value).flatMap { $0.isFinite && $0 > 0 ? $0 : nil }
        return CardValueLadderPresentation(
            ownershipHeld: ownershipHeld,
            manualOnly: manualOnly,
            rows: rows,
            manualOwnerValue: personal,
            showVerifiedEstimates: !paused && !card.hasUnconfirmedPrice
        )
    }

    /// Presentation state for ConditionOverview, suppressing stale tips, centering and border marks
    /// on ownership, pair, position, PSA conflict or invalid-measurement holds while preserving
    /// clean incomplete AI-paused scans.
    public struct ConditionOverviewPresentation: Equatable, Sendable {
        public let held: Bool
        public let paused: Bool
        public let confidence: String
        public let reason: String
        public let showConflictWarning: Bool
        public let centering: String
        public let corners: String
        public let edges: String
    }

    public func conditionPresentation(for card: Card) -> ConditionOverviewPresentation {
        let posIssue = activePositionConflictIssue(for: card)
        let gradingIssue = activeGradingConflictIssue(for: card)
        let sharedIssue = sharedImageIssue(for: card)
        let verifyHold = card.gradeReview?.action == "verify" || hasVerifyHold(for: card)
        let decisionHeld = posIssue != nil || gradingIssue != nil || sharedIssue != nil || card.hasSharedImage || verifyHold
        let measurementsHeld = decisionHeld || hasActiveMeasurementHold(for: card) || card.isProtected || card.hasCutFlag
        let paused = card.aiGradingPaused || measurementsHeld
        let confidence = paused ? "unrated" : (card.gradeReview?.level ?? "unrated")

        let rawReason = activeScanLimitReason(for: card)
        let reason = rawReason.isEmpty
            ? "Measure both scans to check the corners, edges and centering."
            : rawReason

        let centering: String
        if measurementsHeld {
            centering = "Paused"
        } else {
            centering = card.currentCentering?.label ?? (card.hasCompleteFaces ? "Check borders" : "Paused")
        }

        let corners: String
        if measurementsHeld {
            corners = "Paused"
        } else {
            let trimmed = card.cornersSeen.trimmingCharacters(in: .whitespacesAndNewlines)
            if let seen = Int(trimmed), (0...4).contains(seen),
               card.gradeReview?.frontCorners == nil || card.gradeReview?.frontCorners == seen {
                let canSize = !card.hasCutFlag && (card.gradeReview?.explanation == nil || card.gradeReview?.dpi != nil)
                corners = "\(seen)/4 front" + (card.cornerWear.isEmpty || !canSize ? "" : " · \(card.cornerWear) mm max")
            } else {
                corners = "Check tips"
            }
        }

        let edges: String
        if measurementsHeld {
            edges = "Paused"
        } else {
            edges = card.borderShare.map { "\($0) max border marks" } ?? "Check edges"
        }

        let showConflictWarning = !paused
            && card.gradeReview?.conflict == true
            && cardReview(for: card).source == .owner

        return ConditionOverviewPresentation(
            held: decisionHeld,
            paused: paused,
            confidence: confidence,
            reason: reason,
            showConflictWarning: showConflictWarning,
            centering: centering,
            corners: corners,
            edges: edges
        )
    }

    /// Presentation state for one column in CompareCardsSheet, withholding stale grades,
    /// measurements and untrusted guide prices while preserving verified manual prices.
    public struct CompareCardPresentation: Equatable, Sendable {
        public let ownershipHeld: Bool
        public let measurementsAvailable: Bool
        public let ownGrade: String
        public let aiEstimate: String
        public let scanLimit: String
        public let leftRight: String
        public let topBottom: String
        public let cornerWear: String
        public let rawPrice: String
        public let psa8Price: String
        public let psa9Price: String
        public let psa10Price: String
    }

    public func compareCardPresentation(for card: Card) -> CompareCardPresentation {
        let ownershipHeld = isOwnershipOrPairHeld(for: card)
        let gradingHeld = activeGradingConflictIssue(for: card) != nil
        let measurementHeld = hasActiveMeasurementHold(for: card)
        let metricsHeld = measurementHeld || card.isProtected || card.hasCutFlag
        let aiPaused = card.aiGradingPaused || measurementHeld

        let ownGrade = gradingHeld ? "Check history" : ownershipHeld ? "Paused" : card.ownGrade
        let aiEstimate = aiPaused ? "Paused" : card.aiGrade
        let scanLimit = aiPaused ? "" : card.scanGrade

        let axes = metricsHeld ? nil : card.currentCentering
        let canSize = card.gradeReview?.explanation == nil || card.gradeReview?.dpi != nil
        let cornerWear = (!metricsHeld && canSize && card.hasCompleteFaces) ? card.cornerWear : ""

        func comparedPrice(_ value: String) -> String {
            guard !card.hasUnconfirmedPrice else { return "—" }
            let formatted = CardLogic.amount(value).flatMap { $0 > 0 ? CardLogic.formatMoney($0) : nil } ?? "—"
            guard ownershipHeld else { return formatted }
            guard card.hasManualPrices, formatted != "—" else { return "—" }
            return "\(formatted) (manual)"
        }

        return CompareCardPresentation(
            ownershipHeld: ownershipHeld,
            measurementsAvailable: axes != nil,
            ownGrade: ownGrade,
            aiEstimate: aiEstimate,
            scanLimit: scanLimit,
            leftRight: axes?.leftRight ?? "",
            topBottom: axes?.topBottom ?? "",
            cornerWear: cornerWear,
            rawPrice: comparedPrice(card.priceUngraded),
            psa8Price: comparedPrice(card.pricePsa8),
            psa9Price: comparedPrice(card.pricePsa9),
            psa10Price: comparedPrice(card.pricePsa10)
        )
    }

    /// Subtitle for one row in the Import Receipt evidence list, suppressing stale corner,
    /// backing and advice fields whenever the card or a linked rescan is held.
    public func evidenceLabel(for card: Card, in load: ImportReceipt, group: ImportGroup) -> String {
        var parts = [CardLogic.placeText(card), card.copyLabel, card.id]
        let positionHeld = activePositionConflictIssue(for: card) != nil
        let measurementHeld = hasActiveMeasurementHold(for: card)
        if !card.isProtected {
            if measurementHeld {
                let reason = activeScanLimitReason(for: card)
                if !reason.isEmpty { parts.append(reason) }
            } else if card.hasCutFlag {
                parts.append(FeederReview.displayAdvice(card.gradeReviewAdvice))
            } else if let review = card.gradeReview {
                parts.append("Front " + (review.frontCorners.map { "\($0)/4" } ?? "unknown"))
                parts.append("Back " + (review.backCorners.map { "\($0)/4" } ?? "unknown"))
                if let receiptCount = load.coverage?.backing[card.id] {
                    if let liveCount = card.measuredBackingCount {
                        parts.append("\(liveCount)/8 supported")
                    } else if card.backingSites == nil {
                        parts.append("\(receiptCount)/8 supported")
                    }
                }
                if [.backing, .unverified, .inspect, .rescan].contains(group) {
                    parts.append(FeederReview.displayAdvice(card.currentEvidenceNote(review.advice)))
                }
            }
        } else if positionHeld || sharedImageIssue(for: card) != nil || activeGradingConflictIssue(for: card) != nil {
            let reason = activeScanLimitReason(for: card)
            if !reason.isEmpty { parts.append(reason) }
        }
        if group == .copies, !positionHeld, !card.sameAs.isEmpty {
            parts.append("Compare with " + card.sameAs)
        }
        return parts.filter { !$0.isEmpty }.joined(separator: " · ")
    }

    /// Presentation state for one row in SubmissionQueueView, protecting linked holds across
    /// grade, ROI and model-average labels.
    public struct QueueRowPresentation: Equatable, Sendable {
        public enum HoldBadge: Equatable, Sendable {
            case checkPositions
            case checkPSAHistory
            case checkScans
        }

        public enum GradeBadge: Equatable, Sendable {
            case own(String)
            case ai(Int, warn: Bool)
            case scan(String)
        }

        public enum OutcomeBadge: Equatable, Sendable {
            case checkIdentity
            case issue(String)
            case gain(amount: Double, grade: String)
            case feeOnly
        }

        public struct ModelAverage: Equatable, Sendable {
            public let expectedNet: Double
            public let basis: String
        }

        public let holdBadge: HoldBadge?
        public let gradeBadge: GradeBadge?
        public let outcomeBadge: OutcomeBadge?
        public let modelAverage: ModelAverage?
    }

    public func queueRowPresentation(for card: Card, queueHeld: Bool? = nil) -> QueueRowPresentation {
        let posHeld = activePositionConflictIssue(for: card) != nil
        let gradingHeld = activeGradingConflictIssue(for: card) != nil
        let sharedOrVerifyHeld = sharedImageIssue(for: card) != nil || card.hasSharedImage || hasVerifyHold(for: card)
        if posHeld {
            return QueueRowPresentation(holdBadge: .checkPositions, gradeBadge: nil, outcomeBadge: nil, modelAverage: nil)
        }
        if gradingHeld {
            return QueueRowPresentation(holdBadge: .checkPSAHistory, gradeBadge: nil, outcomeBadge: nil, modelAverage: nil)
        }
        if sharedOrVerifyHeld {
            return QueueRowPresentation(holdBadge: .checkScans, gradeBadge: nil, outcomeBadge: nil, modelAverage: nil)
        }

        let issue = card.submissionEstimateIssue
        let gradeBadge: QueueRowPresentation.GradeBadge?
        if !card.ownGrade.isEmpty {
            gradeBadge = .own(card.ownGrade)
        } else if let grade = card.aiGradeNumber {
            gradeBadge = .ai(grade, warn: issue != nil || card.gradeReview?.level == "low")
        } else if let est = CardLogic.scanEstimateLabel(card) {
            gradeBadge = .scan(est.capitalized)
        } else {
            gradeBadge = nil
        }

        let held = queueHeld ?? submissionValuesHeld
        let outcomeBadge: QueueRowPresentation.OutcomeBadge?
        if card.hasUnconfirmedPrice {
            outcomeBadge = .checkIdentity
        } else if let issue {
            outcomeBadge = .issue(issue)
        } else if let gain = card.submissionGainAmount {
            outcomeBadge = .gain(amount: gain, grade: card.judgedGrade)
        } else if !held {
            outcomeBadge = .feeOnly
        } else {
            outcomeBadge = nil
        }

        let modelAverage: QueueRowPresentation.ModelAverage?
        if issue == nil, card.ownGrade.isEmpty, let gain = card.submissionGainAmount,
           let estimate = card.supportedAIValue, estimate.expectedNet != gain,
           let basis = card.modelPriceBasis {
            modelAverage = QueueRowPresentation.ModelAverage(expectedNet: estimate.expectedNet, basis: basis)
        } else {
            modelAverage = nil
        }

        return QueueRowPresentation(
            holdBadge: nil,
            gradeBadge: gradeBadge,
            outcomeBadge: outcomeBadge,
            modelAverage: modelAverage
        )
    }

    public func gradingHistoryKey(for card: Card) -> [String] {
        card.gradingHistoryKey(source: collectionSource, imageVersion: imageVersions[card.cardId] ?? 0,
                               online: connectionStatus.isOnline, ownershipIssue: reviewActionIssue(for: card))
    }

    public func gradingHistoryAccess(_ history: GradingHistory, for card: Card) -> GradingHistory.Access? {
        history.access(for: card, ownershipIssue: reviewActionIssue(for: card))
    }

    /// Never promote another copy based on a stale or disputed leader.
    public func comparableLeaders(_ copies: PhysicalCopies) -> [String] {
        guard !copies.leaders.isEmpty,
              Set(copies.leaders).count == copies.leaders.count,
              Set(copies.leaders).isSubset(of: Set(copies.cardIDs)) else { return [] }
        return copies.leaders.allSatisfy { id in
            guard let card = card(withId: id) else { return false }
            guard !card.aiGradingPaused,
                  !hasDecisionHold(for: card),
                  !CardLogic.isRescan(card),
                  !card.hasInvalidMeasurementState,
                  card.gradeReview?.conflict != true else { return false }
            if let limit = copies.limit, let ceiling = card.gradeReview?.ceiling ?? Int(card.scanGrade) {
                guard ceiling == limit else { return false }
            }
            return true
        } ? copies.leaders : []
    }

    public func canMeasureCard(_ card: Card) -> Bool {
        !card.isProtected && !card.frontFile.isEmpty && reviewActionIssue(for: card) == nil
    }

    public func canRequestAIGrade(for card: Card) -> Bool {
        card.canRequestAIGrade && !card.pendingMatch && reviewActionIssue(for: card) == nil
    }

    public func canBatchAIGrade(for card: Card) -> Bool {
        card.canBatchAIGrade && !card.pendingMatch && reviewActionIssue(for: card) == nil
    }

    public func canTransformScan(_ card: Card) -> Bool {
        positionConflictIssue(for: card) == nil && sharedImageIssue(for: card) == nil
            && copyReadIssue(for: card.cardId, card: card) == nil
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
        guard !cards.contains(where: { positionConflictIssue(for: $0) != nil }) else {
            showToast("Review feeder positions in Rescan Center before editing these cards.")
            return false
        }
        return true
    }

    private static let identityFields: Set<String> = [
        "player", "brand", "year", "card_number", "team", "player_position",
    ]

    /// Current warning banner for a card editor, including live linked/scoped holds and pair checks.
    public func cardEditWarning(for cardID: String, displayedCard: Card? = nil) -> String? {
        let live = card(withId: cardID)
        let current = live ?? displayedCard
        if let issue = positionConflictIssue(for: cardID, card: displayedCard) { return issue }
        if let issue = pendingReadIssue(for: cardID) { return issue }
        if let issue = current.flatMap({ sharedImageIssue(for: $0) }) ?? displayedCard.flatMap({ sharedImageIssue(for: $0) }) {
            return issue
        }
        if hasVerifyHold(for: cardID, card: displayedCard) {
            return "Compare both faces before confirming identity changes. Notes, protection, miscut flags and manual prices remain available."
        }
        if let current, current.pendingMatch && current.readBy != "hand" && !current.productConflict,
           let warning = current.readWarning?.trimmingCharacters(in: .whitespacesAndNewlines), !warning.isEmpty {
            return warning
        }
        return nil
    }

    /// Returns a block reason when `changes` would confirm identity, set a personal grade, or
    /// add a card to the PSA queue while held. Individual clearing, notes, marking protected or
    /// possible miscut, manually recording a price, and manual correction of a clean pending pass
    /// remain allowed.
    public func cardEditBlockReason(for cardID: String, changes: [String: String], displayedCard: Card? = nil) -> String? {
        let live = card(withId: cardID)
        guard let current = live ?? displayedCard else {
            return "This card is no longer available. Refresh before editing."
        }
        if let issue = positionConflictIssue(for: cardID, card: displayedCard) {
            let onlyProtect = changes == ["protection": "manual"] && !current.isProtected
            guard onlyProtect, current.editVersion?.isEmpty == false else {
                return issue
            }
            return nil
        }
        let shared = sharedImageIssue(for: current) ?? displayedCard.flatMap { sharedImageIssue(for: $0) }
        let verify = hasVerifyHold(for: cardID, card: displayedCard)
        let identityEdit = changes.keys.contains(where: Self.identityFields.contains)
        let settingOwnGrade = changes["own_grade"]?.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty == false
        let submittingTriage = changes["triage"]?.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() == "submit"

        if identityEdit || settingOwnGrade || submittingTriage, let issue = pendingReadIssue(for: cardID) {
            return issue
        }
        if identityEdit {
            if let shared { return shared }
            if verify { return "Check both scans before confirming the identity." }
            if let item = state.identityQueue?.items.first(where: { $0.cardID == cardID && $0.checkPair == true }) {
                return item.imageHoldMessage ?? "Check both scans in Identify cards before saving these details."
            }
            if current.pendingMatch && current.readBy != "hand" && !current.productConflict,
               let warning = current.readWarning?.trimmingCharacters(in: .whitespacesAndNewlines), !warning.isEmpty {
                return warning
            }
        }
        if settingOwnGrade {
            if let shared { return shared }
            if verify { return "Check the scan pair before setting a grade." }
            if let issue = activeGradingConflictIssue(for: cardID, card: displayedCard) { return issue }
        }
        if submittingTriage {
            if let shared { return shared }
            if verify { return "Check the scan pair before adding to the PSA queue." }
            if let issue = activeGradingConflictIssue(for: cardID, card: displayedCard) { return issue }
            if current.gradingStatus == "submitted" || displayedCard?.gradingStatus == "submitted" {
                return "This card is already recorded as at PSA."
            }
        }
        return nil
    }

    public func triageBlockReason(cards: [Card], status: TriageStatus) -> String? {
        guard !cards.isEmpty else { return "Select at least one card first." }
        for card in cards {
            if let issue = positionConflictIssue(for: card) { return issue }
        }
        guard status == .submit else { return nil }
        for displayed in cards {
            guard let live = card(withId: displayed.cardId) else {
                return "Refresh the library before updating the PSA queue."
            }
            if let issue = cardEditBlockReason(for: displayed.cardId, changes: ["triage": "submit"], displayedCard: displayed) {
                return issue
            }
            if let shown = displayed.editVersion, !shown.isEmpty,
               let current = live.editVersion, !current.isEmpty, shown != current {
                return "This card changed. Review the latest details before adding it to the PSA queue."
            }
        }
        return nil
    }

    /// Current connection identity for views that require live revalidation when a client changes.
    public var currentClientID: UUID? { client?.instanceID }

    /// Exact load-time snapshot binding scan findings evidence to the loaded library, client,
    /// card record, files, stamps, image revision/version and edit version.
    public struct FindingSnapshot: Equatable, Sendable {
        public let cardID: String
        public let side: String
        public let source: String
        public let clientID: UUID
        public let imageVersion: Int
        public let frontFile: String
        public let backFile: String
        public let scannedAt: String
        public let imageRevision: String
        public let imageStamp: String
        public let editVersion: String?
        public let card: Card
    }

    public func findingSnapshot(for cardID: String, side: String) -> FindingSnapshot? {
        guard let client,
              side == "front" || side == "back",
              state.cards.filter({ $0.cardId == cardID }).count == 1,
              let card = card(withId: cardID) else { return nil }
        return FindingSnapshot(
            cardID: card.cardId,
            side: side,
            source: collectionSource,
            clientID: client.instanceID,
            imageVersion: imageVersions[cardID] ?? 0,
            frontFile: card.frontFile,
            backFile: card.backFile,
            scannedAt: card.scannedAt,
            imageRevision: card.imageRevision ?? "",
            imageStamp: card.imageStamp,
            editVersion: card.editVersion,
            card: card
        )
    }

    public func findingSnapshotIsCurrent(_ snapshot: FindingSnapshot) -> Bool {
        guard let current = findingSnapshot(for: snapshot.cardID, side: snapshot.side) else { return false }
        return current == snapshot
    }

    public func findingSaveIssue(for cardID: String) -> String? {
        guard state.cards.filter({ $0.cardId == cardID }).count == 1,
              let current = card(withId: cardID) else {
            return "This card is no longer available. Reload before saving findings."
        }
        if let issue = activePositionConflictIssue(for: current) { return issue }
        if let issue = pendingReadIssue(for: cardID) { return issue }
        if let issue = activeGradingConflictIssue(for: current) { return issue }
        if current.isProtected { return "Automatic grading and scan findings are paused for protected cards." }
        if let issue = sharedImageIssue(for: current) { return issue }
        if hasVerifyHold(for: current) {
            return "Check both faces in Scan repair before saving scan findings."
        }
        return nil
    }

    /// Save a scan finding decision only while the card and its load-time snapshot remain
    /// unchanged and unheld on the current connection.
    public func saveFinding(_ cardId: String, report: ScanEvidence, findingID: String,
                            decision: FindingDecision, snapshot: FindingSnapshot? = nil) async throws -> FindingReviews {
        guard let client, connectionStatus.isOnline else {
            throw APIError.networkError("Connect to the library before saving scan findings.")
        }
        if let snapshot {
            guard snapshot.cardID == cardId, snapshot.side == report.side,
                  snapshot.clientID == client.instanceID, snapshot.source == collectionSource,
                  findingSnapshotIsCurrent(snapshot) else {
                throw APIError.httpError(409, "The scan or card changed. Reload the findings before saving.")
            }
        }
        if let issue = findingSaveIssue(for: cardId) {
            throw APIError.httpError(409, issue)
        }
        guard let expected = snapshot ?? findingSnapshot(for: cardId, side: report.side) else {
            throw APIError.httpError(409, "Reload the card before saving findings.")
        }
        let expectedFile = report.side == "front" ? expected.frontFile : report.side == "back" ? expected.backFile : ""
        guard !expectedFile.isEmpty else {
            throw APIError.httpError(409, "The scan image is unavailable. Reload the findings before saving.")
        }
        let updates = try await client.saveFinding(cardId, report: report, findingID: findingID, decision: decision)
        guard isCurrent(client), expected.source == collectionSource, expected.clientID == client.instanceID else {
            throw CancellationError()
        }
        if let issue = findingSaveIssue(for: cardId) {
            throw APIError.httpError(409, issue)
        }
        guard findingSnapshotIsCurrent(expected) else {
            throw APIError.httpError(409, "The scan changed. Reload the findings.")
        }
        return updates
    }

    /// Binds an Inbox quick identity confirmation to the exact live card, inbox item,
    /// identity queue item, detail payload, library source, client and media versions.
    public struct QuickIdentityConfirmation: Equatable, Sendable {
        /// Exact media identity for the two displayed live scan images.
        public struct MediaBinding: Equatable, Sendable {
            public let cardID: String
            public let source: String
            public let clientID: UUID
            public let frontFile: String
            public let backFile: String
            public let scannedAt: String
            public let imageRevision: String
            public let imageVersion: Int
            public let editVersion: String?
        }

        public let cardID: String
        public let item: IdentityItem
        public let reviewItem: ReviewItem
        public let card: Card
        public let fields: IdentityFields
        public let source: String
        public let clientID: UUID
        public let imageVersion: Int
        public let frontRotation: Int
        public let backRotation: Int

        public var media: MediaBinding {
            MediaBinding(
                cardID: cardID,
                source: source,
                clientID: clientID,
                frontFile: card.frontFile,
                backFile: card.backFile,
                scannedAt: card.scannedAt,
                imageRevision: card.imageRevision ?? "",
                imageVersion: imageVersion,
                editVersion: card.editVersion
            )
        }

        /// Tracks current live-image readiness for both faces of this exact quick confirmation.
        /// Late or cross-snapshot callbacks are ignored; any unavailable face revokes readiness.
        public struct Faces: Equatable, Sendable {
            private var displayed: MediaBinding?
            private var ready = Set<RepairSide>()

            public init() {}

            public mutating func show(_ media: MediaBinding, side: RepairSide, available: Bool) {
                if displayed != media {
                    displayed = media
                    ready.removeAll()
                }
                if available { ready.insert(side) }
                else { ready.remove(side) }
            }

            public mutating func show(_ confirmation: QuickIdentityConfirmation, side: RepairSide, available: Bool) {
                show(confirmation.media, side: side, available: available)
            }

            public mutating func reset() {
                displayed = nil
                ready.removeAll()
            }

            public func canConfirm(_ confirmation: QuickIdentityConfirmation) -> Bool {
                displayed == confirmation.media && ready == Set(RepairSide.allCases)
            }

            public func approval(for confirmation: QuickIdentityConfirmation) -> Approval? {
                guard canConfirm(confirmation) else { return nil }
                return Approval(confirmation: confirmation)
            }
        }

        public struct Approval: Equatable, Sendable {
            public let confirmation: QuickIdentityConfirmation
            fileprivate init(confirmation: QuickIdentityConfirmation) {
                self.confirmation = confirmation
            }
        }
    }

    public func quickMediaBinding(for card: Card) -> QuickIdentityConfirmation.MediaBinding? {
        guard let client, connectionStatus.isOnline,
              state.cards.filter({ $0.cardId == card.cardId }).count == 1,
              self.card(withId: card.cardId) == card else { return nil }
        let front = card.frontFile.trimmingCharacters(in: .whitespacesAndNewlines)
        let back = card.backFile.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !front.isEmpty, !back.isEmpty, front != back,
              front == card.frontFile, back == card.backFile else { return nil }
        return QuickIdentityConfirmation.MediaBinding(
            cardID: card.cardId,
            source: collectionSource,
            clientID: client.instanceID,
            frontFile: card.frontFile,
            backFile: card.backFile,
            scannedAt: card.scannedAt,
            imageRevision: card.imageRevision ?? "",
            imageVersion: imageVersions[card.cardId] ?? 0,
            editVersion: card.editVersion
        )
    }

    public func quickIdentityConfirmation(
        for reviewItem: ReviewItem,
        displayedCard: Card,
        detail: IdentityDetail,
        loadedMedia: QuickIdentityConfirmation.MediaBinding?
    ) -> QuickIdentityConfirmation? {
        // Image generation can change without a card edit. Bind the evidence request
        // to the pair the operator saw before the asynchronous detail load.
        guard let loadedMedia, quickMediaBinding(for: displayedCard) == loadedMedia else { return nil }
        guard reviewItem.kind == "suggested", !reviewItem.needsSeparateImages,
              !reviewItem.version.isEmpty, reviewItem.id == displayedCard.id,
              detail.item.id == reviewItem.id,
              detail.item.sharedImage != true, detail.item.pageDispute != true,
              detail.item.checkPair != true, detail.warning.isEmpty,
              let quick = detail.quick else { return nil }
        guard let inboxItems = state.home?.inbox?.items,
              inboxItems.filter({ $0.id == reviewItem.id }).count == 1,
              inboxItems.first(where: { $0.id == reviewItem.id }) == reviewItem else { return nil }
        guard let queueItems = state.identityQueue?.items,
              queueItems.filter({ $0.id == reviewItem.id }).count == 1,
              let liveIdentity = queueItems.first(where: { $0.id == reviewItem.id }),
              liveIdentity.canEdit(detail.item),
              identityConfirmationIssue(for: detail.item) == nil else { return nil }
        return QuickIdentityConfirmation(
            cardID: displayedCard.cardId,
            item: detail.item,
            reviewItem: reviewItem,
            card: displayedCard,
            fields: quick,
            source: loadedMedia.source,
            clientID: loadedMedia.clientID,
            imageVersion: loadedMedia.imageVersion,
            frontRotation: detail.frontRotation,
            backRotation: detail.backRotation
        )
    }

    /// Recheck the displayed item at dispatch. Only the full comparison
    /// screen can supply an explicit check of a persisted pair warning.
    public func identityConfirmationIssue(for item: IdentityItem, checkedPair: Bool = false) -> String? {
        guard state.cards.filter({ $0.cardId == item.id }).count == 1,
              let card = card(withId: item.id), let items = state.identityQueue?.items,
              items.filter({ $0.id == item.id }).count == 1,
              items.first(where: { $0.id == item.id })?.matchesDetail(item) == true,
              !item.version.isEmpty else {
            return "This reading changed. Reload Identify cards before confirming."
        }
        if let issue = activePositionConflictIssue(for: card) ?? activeGradingConflictIssue(for: card)
            ?? sharedImageIssue(for: card) ?? copyReadIssue(for: item.id, card: card) {
            return issue
        }
        if item.sharedImage == true || item.pageDispute == true {
            return item.imageHoldMessage ?? "Check who owns both images before confirming."
        }
        let linkedVerify = linkedMembers(for: card.cardId, card: card)
            .contains { $0.cardId != card.cardId && $0.gradeReview?.action == "verify" }
        if linkedVerify {
            return "Compare both faces on the linked scan before confirming this identity."
        }
        if (item.checkPair == true || card.gradeReview?.action == "verify")
            && !(item.checkPair == true && checkedPair) {
            return "Compare both faces before confirming this identity."
        }
        return nil
    }

    public func confirmIdentity(_ item: IdentityItem, fields: IdentityFields, using client: APIClient,
                                checkedPair: Bool = false) async throws -> IdentityResult {
        guard isCurrent(client), connectionStatus.isOnline, !Task.isCancelled else { throw CancellationError() }
        if let issue = identityConfirmationIssue(for: item, checkedPair: checkedPair) {
            throw APIError.httpError(409, issue)
        }
        let source = collectionSource, prior = reviewState
        let reply = try await client.decideIdentity(item, decision: .confirm(fields), checkedPair: checkedPair)
        guard isCurrent(client), source == collectionSource, !Task.isCancelled else { throw CancellationError() }
        // Legacy servers omit both receipt identifiers. Never accept a negative result,
        // a different card or a partially populated modern receipt.
        let legacy = reply.cardID == nil && reply.activityID == nil
        guard reply.confirmed, legacy || (reply.cardID == item.id
                && reply.activityID?.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty == false) else {
            throw APIError.decodeError("The library did not confirm this card. Refresh its identity before trying again.")
        }
        guard prior.matches(reviewState, for: [item.id]),
              identityConfirmationIssue(for: item, checkedPair: checkedPair) == nil else {
            throw APIError.httpError(409, "The scans changed while confirming. Refresh to check the saved result.")
        }
        return reply
    }

    public func confirmQuickIdentity(
        _ approval: QuickIdentityConfirmation.Approval,
        using client: APIClient
    ) async throws -> IdentityResult {
        let expected = approval.confirmation
        guard isCurrent(client), connectionStatus.isOnline, !Task.isCancelled else { throw CancellationError() }
        guard client.instanceID == expected.clientID, collectionSource == expected.source else {
            throw APIError.httpError(409, "The library connection changed. Reload and check both images again.")
        }
        guard state.cards.filter({ $0.cardId == expected.cardID }).count == 1,
              let liveCard = card(withId: expected.cardID), liveCard == expected.card,
              (imageVersions[expected.cardID] ?? 0) == expected.imageVersion else {
            throw APIError.httpError(409, "The card or scan changed. Check both images again before confirming.")
        }
        guard let inboxItems = state.home?.inbox?.items,
              inboxItems.filter({ $0.id == expected.cardID }).count == 1,
              inboxItems.first(where: { $0.id == expected.cardID }) == expected.reviewItem else {
            throw APIError.httpError(409, "This inbox item changed. Reload before confirming.")
        }
        if let issue = identityConfirmationIssue(for: expected.item) {
            throw APIError.httpError(409, issue)
        }
        let prior = reviewState
        let reply = try await client.decideIdentity(expected.item, decision: .confirm(expected.fields), checkedPair: false)
        guard isCurrent(client), collectionSource == expected.source, client.instanceID == expected.clientID,
              !Task.isCancelled else {
            throw CancellationError()
        }
        guard reply.confirmed, reply.cardID == expected.cardID,
              reply.activityID?.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty == false else {
            throw APIError.decodeError("The library did not confirm this card. Refresh its identity before trying again.")
        }
        guard prior.matches(reviewState, for: [expected.cardID]),
              identityConfirmationIssue(for: expected.item) == nil else {
            throw APIError.httpError(409, "The images changed while confirming. Refresh the card to verify the result.")
        }
        return reply
    }

    /// Quick Review confirms checklist identities in batches. Check the latest store state
    /// before marking a match or confirming the group so holds arriving on refresh block it.
    public func quickReviewConfirmIssue(for cardID: String) -> String? {
        guard let card = card(withId: cardID) else {
            return "Reload Quick Review to check the latest cards before confirming."
        }
        if let issue = reviewActionIssue(for: card) { return issue }
        if let item = state.identityQueue?.items.first(where: { $0.cardID == cardID && $0.checkPair == true }) {
            return item.imageHoldMessage ?? "Check both faces of \(cardID) in Identify cards before confirming."
        }
        return nil
    }

    public func quickReviewFinishIssue(for session: QuickSession) -> String? {
        for item in session.marked where item.choice == .confirm {
            if let issue = quickReviewConfirmIssue(for: item.id) {
                return issue
            }
        }
        return nil
    }

    public func quickReview(_ action: QuickAction, session: QuickSession? = nil) async throws -> QuickSession {
        guard connectionStatus.isOnline, let client else {
            throw APIError.networkError("Reconnect to the library to continue.")
        }
        let source = collectionSource, prior = reviewState
        let accepting: Set<String>
        switch action {
        case .mark(let id, .confirm):
            if let issue = quickReviewConfirmIssue(for: id) { throw APIError.httpError(409, issue) }
            guard session?.items.filter({ $0.id == id }).count == 1 else {
                throw APIError.httpError(409, "Reload Quick Review to check this suggestion.")
            }
            accepting = [id]
        case .finish:
            guard let session, !session.marked.isEmpty, Set(session.items.map(\.id)).count == session.items.count else {
                throw APIError.decodeError("Reload the group and review at least one suggestion first.")
            }
            if let issue = quickReviewFinishIssue(for: session) { throw APIError.httpError(409, issue) }
            accepting = Set(session.marked.filter { $0.choice == .confirm }.map(\.id))
            let beforeGen = snapshotGeneration
            await refresh()
            guard isCurrent(client), source == collectionSource, !Task.isCancelled else { throw CancellationError() }
            guard connectionStatus.isOnline, snapshotGeneration != beforeGen else {
                throw APIError.networkError("Reconnect and reload Quick Review before confirming.")
            }
            if let issue = quickReviewFinishIssue(for: session) { throw APIError.httpError(409, issue) }
            guard prior.matches(reviewState, for: accepting) else {
                throw APIError.httpError(409, "The scans changed. Check the images again before confirming the group.")
            }
        default:
            accepting = []
        }
        guard !Task.isCancelled else { throw CancellationError() }
        let result = try await client.quickReview(action, session: session)
        guard isCurrent(client), source == collectionSource, !Task.isCancelled else { throw CancellationError() }
        guard prior.matches(reviewState, for: accepting),
              accepting.allSatisfy({ quickReviewConfirmIssue(for: $0) == nil }) else {
            throw APIError.httpError(409, "These scans changed while saving. Refresh Quick Review to check the result.")
        }
        switch action {
        case .finish:
            guard let session, result.loadID == session.loadID, !result.version.isEmpty, result.version != session.version,
                  result.items.isEmpty, result.activityID?.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty == false,
                  let confirmed = result.confirmed, confirmed.count == accepting.count, Set(confirmed) == accepting,
                  result.later == session.marked.count - accepting.count,
                  result.remaining == session.items.count - session.marked.count,
                  let priced = result.priced, (0...accepting.count).contains(priced) else {
                throw APIError.decodeError("The receipt doesn’t match this group. Refresh before reviewing it again.")
            }
        case .mark(let id, .confirm):
            guard let session, result.loadID == session.loadID, !result.version.isEmpty, result.version != session.version,
                  result.items.count == session.items.count,
                  zip(result.items, session.items).allSatisfy({ updated, prior in
                      updated.id == prior.id && updated.version == prior.version
                          && updated.choice == (updated.id == id ? .confirm : prior.choice)
                  }) else {
                throw APIError.decodeError("The group changed. Reload Quick Review to check the saved mark.")
            }
        default: break
        }
        return result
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
        } else {
            if let issue = cardEditBlockReason(for: cardId, changes: changes) {
                showToast(issue)
                return false
            }
            if let version, !version.isEmpty, let current = edit.card.editVersion, !current.isEmpty, version != current {
                showToast("This card changed. Review the latest card details before saving.")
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

    public func rotateCard(_ cardId: String, side: String, degrees: Int, version: String? = nil) async {
        guard let client else { showToast("Offline — connect to the server to edit"); return }
        guard let edit = beginEdit(cardId), canEdit([edit.card]) else { return }
        if let version, version.isEmpty || version != edit.card.editVersion {
            showToast("The scans changed. Check both sides before editing.")
            return
        }
        if let issue = sharedImageIssue(for: edit.card) ?? pendingReadIssue(for: cardId) {
            showToast(issue)
            return
        }
        do {
            let updated = try await client.rotateCard(cardId, side: side, degrees: degrees,
                                                      version: edit.card.editVersion)
            rebindUnsavedPairReview(for: cardId, from: edit.card, to: updated, client: client)
            _ = await finishEdit(updated, for: edit, from: client, message: "Rotated \(side)",
                                 refresh: true, invalidatedSides: [side])
        } catch {
            showError(error, from: client)
        }
    }

    public func swapCard(_ cardId: String, version: String? = nil) async {
        guard let client else { showToast("Offline — connect to the server to edit"); return }
        guard let edit = beginEdit(cardId), canEdit([edit.card]) else { return }
        if let version, version.isEmpty || version != edit.card.editVersion {
            showToast("The scans changed. Check both sides before editing.")
            return
        }
        if let issue = sharedImageIssue(for: edit.card) ?? pendingReadIssue(for: cardId) {
            showToast(issue)
            return
        }
        do {
            let updated = try await client.swapCard(cardId, version: edit.card.editVersion)
            rebindUnsavedPairReview(for: cardId, from: edit.card, to: updated, client: client)
            _ = await finishEdit(updated, for: edit, from: client, message: "Swapped front and back",
                                 refresh: true, invalidatedSides: ["front", "back"])
        } catch {
            showError(error, from: client)
        }
    }

    /// Turning or swapping keeps the same two images. If an unsaved pair review appeared while
    /// a transform was already in flight, carry it onto the transformed image stamp so refresh
    /// cannot silently release the unsettled disagreement.
    private func rebindUnsavedPairReview(for cardId: String, from before: Card, to updated: Card, client: APIClient) {
        guard isCurrent(client), updated.id == cardId,
              let saved = unsavedPairReviews[cardId], saved.imageStamp == before.imageStamp else { return }
        unsavedPairReviews[cardId] = UnsavedPairReview(
            imageStamp: updated.imageStamp,
            frontFile: updated.frontFile,
            backFile: updated.backFile,
            pending: updated.pendingMatch,
            editVersion: updated.editVersion,
            deviceReviewVersion: updated.deviceReviewVersion,
            readBy: saved.readBy
        )
    }

    /// Has the AI grader grade one card now. Returns whether it did.
    @discardableResult
    public func aiGradeCard(_ cardId: String) async -> Bool {
        guard externalServiceAllowed() else { return false }
        guard let client else { showToast("Offline — connect to the server to AI grade a card"); return false }
        guard canDispatchReaderWork(cardID: cardId), let card = card(withId: cardId),
              canRequestAIGrade(for: card), !aiGradingCardIds.contains(cardId) else { return false }
        let source = collectionSource
        let imageVersion = imageVersions[cardId] ?? 0
        aiGradingCardIds.insert(cardId)
        defer { if isCurrent(client) { aiGradingCardIds.remove(cardId) } }
        do {
            let updated = try await client.aiGradeCard(cardId)
            guard isCurrent(client), collectionSource == source, (imageVersions[cardId] ?? 0) == imageVersion,
                  updated.cardId == cardId, canDispatchReaderWork(cardID: cardId),
                  self.card(withId: cardId) == card, canRequestAIGrade(for: card) else { return false }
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
        if let issue = triageBlockReason(cards: cards, status: status) {
            showToast(issue)
            return
        }
        guard let client else {
            showToast("Offline — connect to the server to update triage")
            return
        }
        let ids = cards.map(\.cardId)
        do {
            let result = try await client.setTriage(cardIds: ids, triage: status.rawValue)
            guard isCurrent(client) else { return }
            let idSet = Set(ids)
            if status != .submit || triageBlockReason(cards: cards, status: status) == nil {
                // Publish once. Each write to state rebuilds the scan index for every card.
                var updated = state.cards
                for idx in updated.indices where idSet.contains(updated[idx].cardId) {
                    updated[idx].triage = status.rawValue
                }
                state.cards = updated
            }
            let verb = status == .none ? "Cleared triage on" : "Marked"
            let suffix = status == .none ? "" : " as \(status.label)"
            showToast("\(verb) \(cards.count) card\(cards.count == 1 ? "" : "s")\(suffix)", undo: result.activityID)
            await refresh()
        } catch {
            showError(error, from: client)
        }
    }
}
