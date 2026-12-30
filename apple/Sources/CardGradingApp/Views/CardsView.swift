import CardGradingKit
import SwiftUI

struct CardsView: View {
    @EnvironmentObject private var store: AppStore
    @Binding var selectedDetail: CardDetailContext?

    @State private var visibleLimit: Int = 180
    @State private var storagePage: CollectionPage?
    @State private var pendingBulkDecision: DuplicateSelection?

    private struct QuickChip: Identifiable {
        let filter: CardFilter
        let label: String
        let icon: String?
        let tone: BadgeTone
        var id: String { filter.id }
    }

    private var quickChips: [QuickChip] {
        [
            // (the chosen chip is the surface turned round; one that shows cards to act on is filled with their colour)
            QuickChip(filter: .all, label: "All", icon: nil, tone: .neutral),
            QuickChip(filter: .aside, label: "Set aside", icon: "tray.and.arrow.up", tone: .alert),
            QuickChip(filter: .submitQueue, label: "PSA queue", icon: "checkmark.seal", tone: .neutral),
            QuickChip(filter: .review, label: "Needs a look", icon: "eye", tone: .warn),
            QuickChip(filter: .undecided, label: "Duplicates", icon: "doc.on.doc", tone: .warn),
        ]
    }

    private var secondaryFilters: [CardFilter] {
        let quickSet = Set(quickChips.map(\.filter))
        return CardFilter.allCases.filter { !quickSet.contains($0) }
    }

    var body: some View {
        if store.state.cards.isEmpty {
            ContentUnavailableView {
                Label(store.hasLibrarySnapshot ? "No cards yet" : "Connect to see your cards", systemImage: "rectangle.grid.2x2")
            } description: {
                Text(store.hasLibrarySnapshot ? "Start with a photo or scan. Your cards will appear here after upload."
                     : "You can save new photos on this device while you’re offline.")
            } actions: {
                Button(store.waitingCaptures.isEmpty ? "Add cards" : "Check uploads") { store.selectedTab = .scan }
                    .buttonStyle(.primary)
            }
            .background(AppColors.pageBackground)
        } else {
            library
        }
    }

    private var library: some View {
        let filtered = store.filteredCards
        let totalPool = store.state.cards.filter {
            store.selectedFilter == .rescans ? CardLogic.isRescan($0) : !CardLogic.isRescan($0)
        }.count
        let unit = store.selectedFilter == .rescans
            ? (totalPool == 1 ? "rescan" : "rescans")
            : (totalPool == 1 ? "card" : "cards")
        // The whole library's value is the server's own total. A narrowed view adds up the
        // trusted worth of the cards it shows, withholding totals when a shown card has an
        // untrusted guide quote under a hold.
        let showsWholeLibrary = store.selectedFilter == .all
            && store.selectedCardBatch.isEmpty
            && store.activeSetFilter == nil
            && store.searchText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
        let valueSummary = store.cardsValueSummary(for: filtered, showsWholeLibrary: showsWholeLibrary)
        let viewIds = filtered.map(\.cardId)

        return VStack(spacing: 0) {
            VStack(alignment: .leading, spacing: 10) {
                // Search Bar
                HStack(spacing: 8) {
                    Image(systemName: "magnifyingglass")
                        .font(.item)
                        .foregroundStyle(AppColors.muted)
                    TextField("Player, #number, team, year, location…", text: $store.searchText)
                        .textFieldStyle(.plain)
                        #if os(iOS)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                        #endif
                    if !store.searchText.isEmpty {
                        Button {
                            store.searchText = ""
                        } label: {
                            Image(systemName: "xmark.circle.fill")
                                .foregroundStyle(AppColors.muted)
                        }
                        .buttonStyle(.plain)
                    }
                    if store.state.home?.storage != nil {
                        Menu {
                            Button("Find or move these cards") { storagePage = .storage(.find(ids: viewIds)) }
                                .disabled(filtered.isEmpty || store.selectedFilter == .rescans)
                            Button("Boxes & binders") { storagePage = .storage(.boxes) }
                            Button("Pull list") { storagePage = .storage(.pulls()) }
                        } label: {
                            Image(systemName: "shippingbox").foregroundStyle(AppColors.accent)
                        }
                        .menuStyle(.borderlessButton).fixedSize().accessibilityLabel("Organize cards")
                    }
                }
                .padding(.horizontal, 12)
                .padding(.vertical, 9)
                .panelSurface(cornerRadius: 12)

                // Quick Filter Chips
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 7) {
                        ForEach(quickChips) { chip in
                            let selected = (store.selectedFilter == chip.filter)
                            Button {
                                store.selectedFilter = chip.filter
                            } label: {
                                FilterChip(text: chip.label, systemImage: chip.icon, selected: selected, tone: chip.tone)
                            }
                            .buttonStyle(.plain)
                        }

                        // Secondary filters menu
                        let isSecondarySelected = secondaryFilters.contains(store.selectedFilter)
                        Menu {
                            ForEach(secondaryFilters) { filter in
                                Button {
                                    store.selectedFilter = filter
                                } label: {
                                    if store.selectedFilter == filter {
                                        Label(filter.label, systemImage: "checkmark")
                                    } else {
                                        Text(filter.label)
                                    }
                                }
                            }
                        } label: {
                            FilterChip(
                                text: isSecondarySelected ? store.selectedFilter.label : "More",
                                selected: isSecondarySelected,
                                opensMenu: true
                            )
                        }
                        .buttonStyle(.plain)
                        #if os(macOS)
                        .menuStyle(.button)
                        .menuIndicator(.hidden)
                        .fixedSize()
                        #endif
                    }
                    .padding(.vertical, 1)
                }

                // The box and the order, with how many cards that leaves. On a phone the count has
                // no room beside them and goes underneath, whole
                ViewThatFits(in: .horizontal) {
                    HStack(spacing: 8) {
                        boxAndSortPills
                        Spacer(minLength: 4)
                        countSummary(filtered: filtered.count, pool: totalPool, unit: unit, value: valueSummary)
                    }
                    VStack(alignment: .leading, spacing: 6) {
                        HStack(spacing: 8) {
                            boxAndSortPills
                            Spacer(minLength: 0)
                        }
                        countSummary(filtered: filtered.count, pool: totalPool, unit: unit, value: valueSummary)
                    }
                }

                if let activeSet = store.activeSetFilter {
                    HStack(spacing: 8) {
                        PillBadge(text: activeSet.label, tone: .accent,
                                  systemImage: activeSet.year.isEmpty ? "tray.full" : "books.vertical")
                        Button {
                            store.activeSetFilter = nil
                        } label: {
                            Image(systemName: "xmark.circle.fill")
                                .foregroundStyle(AppColors.muted)
                        }
                        .buttonStyle(.plain)
                        .accessibilityLabel("Clear filter")
                        .help("Clear filter")
                    }
                }

                if store.selectedFilter == .undecided && !filtered.isEmpty {
                    bulkDuplicateBar(filtered: filtered)
                }
            }
            .padding(.horizontal, 16)
            .padding(.vertical, 10)
            .background(AppColors.pageBackground)

            Rectangle()
                .fill(AppColors.hairline)
                .frame(height: 1)

            if filtered.isEmpty {
                ContentUnavailableView {
                    Label("No cards match", systemImage: "rectangle.grid.2x2")
                } description: {
                    Text("Clear a filter or change the search.")
                } actions: {
                    Button("Show all cards") { store.showCards(filter: .all) }
                        .buttonStyle(.tonal)
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
                .background(AppColors.pageBackground)
            } else {
                ScrollView {
                    LazyVGrid(
                        columns: [GridItem(.adaptive(minimum: 160), spacing: 14)],
                        spacing: 14
                    ) {
                        ForEach(filtered.prefix(visibleLimit)) { card in
                            Button {
                                selectedDetail = CardDetailContext(initialCardId: card.cardId, cardIds: viewIds)
                            } label: {
                                CardTileView(card: card)
                            }
                            .buttonStyle(.plain)
                        }
                    }
                    .padding(16)

                    if filtered.count > visibleLimit {
                        Button("Show more (\((filtered.count - visibleLimit).formatted()) left)") {
                            visibleLimit += 180
                        }
                        .buttonStyle(.tonal)
                        .padding(.bottom, 24)
                    }
                }
                .background(AppColors.pageBackground)
                .refreshable {
                    await store.refresh()
                }
            }
        }
        .sheet(item: $storagePage) { $0 }
        .onChange(of: store.searchText) { _, _ in visibleLimit = 180; pendingBulkDecision = nil }
        .onChange(of: store.selectedFilter) { _, _ in visibleLimit = 180; pendingBulkDecision = nil }
        .onChange(of: store.selectedCardBatch) { _, _ in visibleLimit = 180; pendingBulkDecision = nil }
        .onChange(of: store.selectedSort) { _, _ in visibleLimit = 180 }
    }

    private func countSummary(filtered: Int, pool: Int, unit: String, value: CollectionValueSummary) -> some View {
        let countText = filtered == pool ? "\(pool.formatted()) \(unit)" : "\(filtered.formatted()) of \(pool.formatted())"
        let valueText: String = switch value {
        case .none: ""
        case .amount(let amount): " \u{00b7} \(CollectorStyle.compactMoney(amount))"
        case .unavailable: " \u{00b7} Value unavailable"
        }
        return Text(countText + valueText)
            .font(.note.monospacedDigit())
            .foregroundStyle(AppColors.muted)
            .lineLimit(1)
            .fixedSize()
    }

    @ViewBuilder
    private var boxAndSortPills: some View {
        // Box pill menu
        Menu {
            Button {
                store.selectedCardBatch = ""
            } label: {
                if store.selectedCardBatch.isEmpty {
                    Label("All boxes", systemImage: "checkmark")
                } else {
                    Text("All boxes")
                }
            }
            Divider()
            ForEach(store.batches, id: \.self) { batch in
                let n = store.state.cards.filter { $0.batch == batch }.count
                Button {
                    store.selectedCardBatch = batch
                } label: {
                    if store.selectedCardBatch == batch {
                        Label("\(batch) (\(n))", systemImage: "checkmark")
                    } else {
                        Text("\(batch) (\(n))")
                    }
                }
            }
        } label: {
            controlPillLabel(
                icon: "shippingbox",
                text: store.selectedCardBatch.isEmpty ? "All boxes" : store.selectedCardBatch,
                active: !store.selectedCardBatch.isEmpty
            )
        }
        .buttonStyle(.plain)
        #if os(macOS)
        .menuStyle(.button)
        .menuIndicator(.hidden)
        .fixedSize()
        #endif

        // Sort pill menu
        Menu {
            ForEach(CardSort.allCases.filter { $0 != .storage || store.state.home?.storage != nil }) { s in
                Button {
                    store.selectedSort = s
                } label: {
                    if store.selectedSort == s {
                        Label(s.label, systemImage: "checkmark")
                    } else {
                        Text(s.label)
                    }
                }
            }
        } label: {
            controlPillLabel(
                icon: "arrow.up.arrow.down",
                text: shortSortLabel(store.selectedSort),
                active: store.selectedSort != .scan
            )
        }
        .buttonStyle(.plain)
        #if os(macOS)
        .menuStyle(.button)
        .menuIndicator(.hidden)
        .fixedSize()
        #endif
    }

    private func controlPillLabel(icon: String, text: String, active: Bool) -> some View {
        // (a menu that narrows or orders the list: plain while it is as it always is, the accent once it is not)
        HStack(spacing: 5) {
            Image(systemName: icon)
                .font(.fine.weight(.semibold))
            Text(text)
                .font(.note.weight(.semibold))
                .lineLimit(1)
            Image(systemName: "chevron.down")
                .font(.fine.weight(.bold))
                .imageScale(.small)
                .opacity(0.55)
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 7)
        .background(active ? AppColors.accentSoft : AppColors.chipBackground, in: Capsule())
        .foregroundStyle(active ? AppColors.accent : AppColors.ink)
        .contentShape(Capsule())
    }

    private func shortSortLabel(_ sort: CardSort) -> String {
        switch sort {
        case .scan: "Scan order"
        case .storage: "Physical order"
        case .newest: "Newest"
        case .value: "Highest value"
        case .gradingGain: "Grading gain"
        case .player: "Player"
        case .year: "Year"
        case .grade: "Top grade"
        case .aiGrade: "AI grade"
        case .centeringBest: "Best centring"
        case .centeringWorst: "Worst centring"
        }
    }

    private func bulkDuplicateBar(filtered: [Card]) -> some View {
        let current = DuplicateSelection(cards: filtered, source: store.collectionSource,
                                         libraryKey: store.state.home?.source.key)
        let readIssue = store.duplicateBatchIssue(for: filtered)
        return FlowLayout(spacing: 8) {
            if let readIssue {
                Label(readIssue, systemImage: "exclamationmark.triangle.fill")
                    .font(.note.weight(.medium))
                Button("Refresh") { Task { await store.refresh() } }
                    .buttonStyle(.tonal)
                    .disabled(!store.connectionStatus.isOnline)
            } else if let proposal = pendingBulkDecision, proposal == current {
                let box = store.selectedCardBatch.isEmpty ? "" : " in \(store.selectedCardBatch)"
                Text("Keep \(Activity.cards(filtered.count))\(box) as separate copies?").font(.note.weight(.medium))
                Button("Confirm") {
                    pendingBulkDecision = nil
                    Task { await store.decideDuplicates(proposal, duplicate: "copy") }
                }.buttonStyle(.primary).disabled(!store.connectionStatus.isOnline)
                Button("Cancel") { pendingBulkDecision = nil }.buttonStyle(.tonal)
            } else if let current {
                Label("\(filtered.count) possible \(filtered.count == 1 ? "duplicate" : "duplicates")",
                      systemImage: "doc.on.doc.fill").font(.note.weight(.medium))
                Button("Keep all separate") { pendingBulkDecision = current }
                    .buttonStyle(.tonal).disabled(!store.connectionStatus.isOnline)
            } else {
                Text("Refresh or update the server to confirm multiple cards.").font(.note)
            }
        }
        .onChange(of: current) { _, _ in pendingBulkDecision = nil }
        .onChange(of: readIssue) { _, issue in if issue != nil { pendingBulkDecision = nil } }
        .onDisappear { pendingBulkDecision = nil }
        .padding(.horizontal, 14)
        .padding(.vertical, 10)
        .background(AppColors.warnSoft, in: RoundedRectangle(cornerRadius: 12, style: .continuous))
    }
}
