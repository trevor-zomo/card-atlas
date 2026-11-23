import CardGradingKit
import SwiftUI

struct CardsView: View {
    @EnvironmentObject private var store: AppStore
    @Binding var selectedDetail: CardDetailContext?

    @State private var visibleLimit: Int = 180
    @State private var pendingBulkDecision: String?

    private struct QuickChip: Identifiable {
        let filter: CardFilter
        let label: String
        let icon: String?
        let tone: BadgeTone
        var id: String { filter.id }
    }

    private var quickChips: [QuickChip] {
        [
            QuickChip(filter: .all, label: "All", icon: nil, tone: .good),
            QuickChip(filter: .aside, label: "Set aside", icon: "tray.and.arrow.up", tone: .alert),
            QuickChip(filter: .submitQueue, label: "PSA queue", icon: "checkmark.seal", tone: .good),
            QuickChip(filter: .review, label: "Needs a look", icon: "eye", tone: .warn),
            QuickChip(filter: .undecided, label: "Duplicates", icon: "doc.on.doc", tone: .warn),
        ]
    }

    private var secondaryFilters: [CardFilter] {
        let quickSet = Set(quickChips.map(\.filter))
        return CardFilter.allCases.filter { !quickSet.contains($0) }
    }

    var body: some View {
        let filtered = store.filteredCards
        let totalPool = store.state.cards.filter {
            store.selectedFilter == .rescans ? CardLogic.isRescan($0) : !CardLogic.isRescan($0)
        }.count
        let unit = store.selectedFilter == .rescans
            ? (totalPool == 1 ? "rescan" : "rescans")
            : (totalPool == 1 ? "card" : "cards")
        // The whole library's value is the server's own total. A narrowed view adds up the server's
        // worth of the cards it shows, which is the only place such a sum can be made.
        let showsWholeLibrary = store.selectedFilter == .all
            && store.selectedCardBatch.isEmpty
            && store.activeSetFilter == nil
            && store.searchText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
        let filteredValue = showsWholeLibrary
            ? (store.libraryValue ?? 0)
            : filtered.reduce(0) { $0 + $1.worthAmount }
        let viewIds = filtered.map(\.cardId)

        VStack(spacing: 0) {
            VStack(alignment: .leading, spacing: 10) {
                // Search Bar
                HStack(spacing: 8) {
                    Image(systemName: "magnifyingglass")
                        .font(.subheadline)
                        .foregroundStyle(.secondary)
                    TextField("Search player, #number, team, year, maker...", text: $store.searchText)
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
                                .foregroundStyle(.secondary)
                        }
                        .buttonStyle(.plain)
                    }
                }
                .padding(.horizontal, 12)
                .padding(.vertical, 9)
                .background(AppColors.panelBackground, in: RoundedRectangle(cornerRadius: 12, style: .continuous))
                .overlay {
                    RoundedRectangle(cornerRadius: 12, style: .continuous)
                        .strokeBorder(AppColors.hairline, lineWidth: 0.75)
                }

                // Quick Filter Chips
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 7) {
                        ForEach(quickChips) { chip in
                            let selected = (store.selectedFilter == chip.filter)
                            Button {
                                store.selectedFilter = chip.filter
                            } label: {
                                HStack(spacing: 4) {
                                    if let icon = chip.icon {
                                        Image(systemName: icon)
                                            .font(.caption2.weight(.semibold))
                                    }
                                    Text(chip.label)
                                        .font(.caption.weight(.semibold))
                                }
                                .padding(.horizontal, 11)
                                .padding(.vertical, 6)
                                .background(
                                    selected ? chip.tone.tint : AppColors.panelBackground,
                                    in: Capsule()
                                )
                                .foregroundStyle(selected ? chip.tone.onTint : Color.primary)
                                .overlay {
                                    Capsule()
                                        .strokeBorder(
                                            selected ? chip.tone.tint : AppColors.hairline,
                                            lineWidth: 0.75
                                        )
                                }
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
                            HStack(spacing: 4) {
                                Text(isSecondarySelected ? store.selectedFilter.label : "More")
                                    .font(.caption.weight(.semibold))
                                Image(systemName: "chevron.down")
                                    .font(.system(size: 9, weight: .bold))
                            }
                            .padding(.horizontal, 11)
                            .padding(.vertical, 6)
                            .background(
                                isSecondarySelected ? AppColors.accent : AppColors.panelBackground,
                                in: Capsule()
                            )
                            .foregroundStyle(isSecondarySelected ? AppColors.onAccent : Color.secondary)
                            .overlay {
                                Capsule()
                                    .strokeBorder(
                                        isSecondarySelected ? AppColors.accent : AppColors.hairline,
                                        lineWidth: 0.75
                                    )
                            }
                        }
                        #if os(macOS)
                        .menuStyle(.borderlessButton)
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
                        countSummary(filtered: filtered.count, pool: totalPool, unit: unit, value: filteredValue)
                    }
                    VStack(alignment: .leading, spacing: 6) {
                        HStack(spacing: 8) {
                            boxAndSortPills
                            Spacer(minLength: 0)
                        }
                        countSummary(filtered: filtered.count, pool: totalPool, unit: unit, value: filteredValue)
                    }
                }

                if let activeSet = store.activeSetFilter {
                    HStack(spacing: 8) {
                        PillBadge(text: "Set: \(activeSet.label)", tone: .good, systemImage: "books.vertical")
                        Button {
                            store.activeSetFilter = nil
                        } label: {
                            Image(systemName: "xmark.circle.fill")
                                .foregroundStyle(.secondary)
                        }
                        .buttonStyle(.plain)
                        .help("Clear set filter")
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
                .frame(height: 0.75)

            if filtered.isEmpty {
                ContentUnavailableView {
                    Label(store.state.cards.isEmpty ? "No cards yet" : "No cards match", systemImage: "rectangle.grid.2x2")
                } description: {
                    Text(store.state.cards.isEmpty
                        ? "Scan a stack to start the library."
                        : "Clear a filter or change the search.")
                } actions: {
                    if store.state.cards.isEmpty {
                        Button("Go to Scan") { store.selectedTab = .scan }
                            .buttonStyle(.borderedProminent)
                            .tint(AppColors.accentProminent)
                    } else {
                        Button("Show all cards") { store.showCards(filter: .all) }
                            .buttonStyle(.bordered)
                    }
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
                .background(AppColors.pageBackground)
            } else {
                ScrollView {
                    LazyVGrid(
                        columns: [GridItem(.adaptive(minimum: 158), spacing: 14)],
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
                        .buttonStyle(.bordered)
                        .padding(.bottom, 24)
                    }
                }
                .background(AppColors.pageBackground)
                .refreshable {
                    await store.refresh()
                }
            }
        }
        .onChange(of: store.searchText) { _, _ in visibleLimit = 180 }
        .onChange(of: store.selectedFilter) { _, _ in visibleLimit = 180; pendingBulkDecision = nil }
        .onChange(of: store.selectedCardBatch) { _, _ in visibleLimit = 180 }
        .onChange(of: store.selectedSort) { _, _ in visibleLimit = 180 }
    }

    private func countSummary(filtered: Int, pool: Int, unit: String, value: Double) -> some View {
        Text((filtered == pool ? "\(pool.formatted()) \(unit)" : "\(filtered.formatted()) of \(pool.formatted())")
             + (value > 0 ? " \u{00b7} \(CollectorStyle.compactMoney(value))" : ""))
            .font(.system(.caption, design: .rounded).weight(.medium).monospacedDigit())
            .foregroundStyle(.secondary)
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
        #if os(macOS)
        .menuStyle(.borderlessButton)
        .fixedSize()
        #endif

        // Sort pill menu
        Menu {
            ForEach(CardSort.allCases) { s in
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
        #if os(macOS)
        .menuStyle(.borderlessButton)
        .fixedSize()
        #endif
    }

    private func controlPillLabel(icon: String, text: String, active: Bool) -> some View {
        HStack(spacing: 5) {
            Image(systemName: icon)
                .font(.caption2.weight(.semibold))
            Text(text)
                .font(.caption.weight(.medium))
                .lineLimit(1)
            Image(systemName: "chevron.down")
                .font(.system(size: 8, weight: .bold))
                .opacity(0.6)
        }
        .padding(.horizontal, 10)
        .padding(.vertical, 6)
        .background(active ? AppColors.accent.opacity(0.14) : AppColors.chipBackground, in: Capsule())
        .foregroundStyle(active ? AppColors.accent : Color.primary)
        .overlay {
            Capsule().strokeBorder(active ? AppColors.accent.opacity(0.26) : AppColors.hairline, lineWidth: 0.5)
        }
    }

    private func shortSortLabel(_ sort: CardSort) -> String {
        switch sort {
        case .scan: "Scan order"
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
        HStack(spacing: 8) {
            Image(systemName: "doc.on.doc.fill")
                .foregroundStyle(AppColors.warn)
            if let decision = pendingBulkDecision {
                let desc = decision == "rescan" ? "rescans (hidden)" : "other copies"
                Text("Mark \(filtered.count) card(s) as \(desc)?")
                    .font(.caption.weight(.medium))
                Spacer()
                Button("Confirm") {
                    let ids = filtered.map(\.cardId)
                    pendingBulkDecision = nil
                    Task { await store.decideDuplicates(cardIds: ids, duplicate: decision) }
                }
                .buttonStyle(.borderedProminent)
                .tint(AppColors.accentProminent)
                .controlSize(.small)
                Button("Cancel") { pendingBulkDecision = nil }
                    .buttonStyle(.bordered)
                    .controlSize(.small)
            } else {
                Text("\(filtered.count) possible duplicate(s):")
                    .font(.caption.weight(.medium))
                Spacer()
                Button("All rescans") { pendingBulkDecision = "rescan" }
                    .buttonStyle(.bordered)
                    .controlSize(.small)
                    .disabled(!store.connectionStatus.isOnline)
                Button("All copies") { pendingBulkDecision = "copy" }
                    .buttonStyle(.bordered)
                    .controlSize(.small)
                    .disabled(!store.connectionStatus.isOnline)
            }
        }
        .padding(11)
        .background(AppColors.warn.opacity(0.10), in: RoundedRectangle(cornerRadius: 12, style: .continuous))
        .overlay {
            RoundedRectangle(cornerRadius: 12, style: .continuous)
                .strokeBorder(AppColors.warn.opacity(0.24), lineWidth: 0.75)
        }
    }
}
