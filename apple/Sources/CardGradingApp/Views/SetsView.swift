import CardGradingKit
import SwiftUI

#if os(macOS)
import AppKit
#else
import UIKit
#endif

struct SetsView: View {
    @EnvironmentObject private var store: AppStore
    @State private var missingSet: SetInventory?

    private var totalSetsValue: Double {
        store.state.sets.reduce(0) { $0 + $1.value }
    }

    private var totalUniqueCards: Int {
        store.state.sets.reduce(0) { $0 + $1.have }
    }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                if store.state.sets.isEmpty {
                    SectionCard {
                        ContentUnavailableView {
                            Label(store.hasLibrarySnapshot ? "No sets yet" : "Connect to see your sets", systemImage: "books.vertical")
                        } description: {
                            Text("Once cards are identified, see how complete each set is, which cards are missing and which you have twice.")
                        } actions: {
                            if store.state.cards.isEmpty {
                                Button("Add cards") { store.selectedTab = .scan }
                                    .buttonStyle(.primary)
                            } else {
                                Button("Review cards") { store.showCards(filter: .all) }
                                    .buttonStyle(.tonal)
                            }
                        }
                        .frame(maxWidth: .infinity)
                        .padding(.vertical, 20)
                    }
                } else {
                    setsSummaryStrip

                    ForEach(store.state.sets) { set in
                        setCard(set)
                    }
                }
            }
            .frame(maxWidth: 920)
            .frame(maxWidth: .infinity)
            .padding(16)
        }
        .background(AppColors.pageBackground)
        .refreshable {
            await store.refresh()
        }
        .sheet(item: $missingSet) { set in
            MissingCardsSheet(set: set)
        }
    }

    private var setsSummaryStrip: some View {
        HStack(spacing: 12) {
            summaryPill(title: "Sets", value: "\(store.state.sets.count)")
            summaryPill(title: "Unique Cards", value: totalUniqueCards.formatted())
            summaryPill(title: "Est. Set Value", value: CollectorStyle.compactMoney(totalSetsValue))
        }
    }

    private func summaryPill(title: String, value: String) -> some View {
        VStack(alignment: .leading, spacing: 3) {
            Text(title)
                .font(.fine.weight(.medium))
                .foregroundStyle(AppColors.muted)
                .lineLimit(1)
                .minimumScaleFactor(0.8)
            Text(value)
                .font(.sectionTitle.monospacedDigit())
                .foregroundStyle(AppColors.ink)
                .lineLimit(1)
                .minimumScaleFactor(0.8)
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .panelSurface(cornerRadius: 16)
    }

    private func setCard(_ set: SetInventory) -> some View {
        let name = set.displayTitle
        let extra = set.extraCopiesCount
        let pct = set.have > 0 ? max(1, Int(floor(set.completionFraction * 100))) : 0

        return SectionCard {
            HStack(alignment: .center, spacing: 14) {
                if set.cardsCount != nil {
                    ZStack {
                        ProgressRing(progress: set.completionFraction, lineWidth: 5)
                            .frame(width: 52, height: 52)
                        Text("\(pct)%")
                            .font(.note.weight(.bold).monospacedDigit())
                            .foregroundStyle(AppColors.ink)
                    }
                } else {
                    ZStack {
                        Circle()
                            .fill(AppColors.chipBackground)
                            .frame(width: 52, height: 52)
                        Image(systemName: "books.vertical")
                            .font(.body)
                            .foregroundStyle(AppColors.muted)
                    }
                }

                VStack(alignment: .leading, spacing: 4) {
                    HStack(alignment: .firstTextBaseline) {
                        Text(name)
                            .font(.heading)
                            .lineLimit(1)
                        Spacer(minLength: 8)
                        if set.value > 0 {
                            Text(CardLogic.formatMoney(set.value))
                                .font(.item.weight(.semibold).monospacedDigit())
                                .foregroundStyle(AppColors.ink)
                        }
                    }

                    if let total = set.cardsCount {
                        let summary = [
                            "\(set.have) of \(total) cards",
                            "\(set.missing.count) missing",
                            extra > 0 ? "\(extra) extra" : nil,
                            !set.unknown.isEmpty ? "\(set.unknown.count) unindexed #" : nil,
                        ].compactMap { $0 }.joined(separator: " \u{00b7} ")
                        Text(summary)
                            .font(.note)
                            .foregroundStyle(AppColors.muted)
                    } else {
                        Text("\(set.have) unique \u{00b7} \(set.copies) total"
                             + (extra > 0 ? " (\(extra) extra)" : "")
                             + " \u{00b7} No checklist imported yet")
                            .font(.note)
                            .foregroundStyle(AppColors.muted)
                    }
                }
            }

            FlowLayout(spacing: 8) {
                if set.cardsCount != nil {
                    Button {
                        missingSet = set
                    } label: {
                        Label("Missing (\(set.missing.count))", systemImage: "checklist")
                    }
                    .buttonStyle(.primary)
                    .controlSize(.small)
                }

                Button {
                    store.showCards(
                        filter: .all,
                        setFilter: ActiveSetFilter(year: set.year, brand: set.brand, name: name)
                    )
                } label: {
                    Label("Show the cards", systemImage: "rectangle.grid.2x2")
                }
                .buttonStyle(.tonal)
                .controlSize(.small)

                if !set.unknown.isEmpty {
                    Button("Check \(set.unknown.count) not on the list") {
                        store.showCards(
                            filter: .all,
                            setFilter: ActiveSetFilter(
                                year: set.year,
                                brand: set.brand,
                                name: name,
                                cardIds: Set(set.unknown),
                                label: "\(name) \u{2014} unknown numbers"
                            )
                        )
                    }
                    .buttonStyle(.tonal)
                    .controlSize(.small)
                }

                if !set.doubles.isEmpty {
                    Button("\(set.doubles.count) Extra Copies") {
                        store.showCards(
                            filter: .all,
                            setFilter: ActiveSetFilter(
                                year: set.year,
                                brand: set.brand,
                                name: name,
                                cardNumbers: Set(set.doubles.keys.map { $0.uppercased() }),
                                label: "\(name) \u{2014} extra copies"
                            )
                        )
                    }
                    .buttonStyle(.tonal)
                    .controlSize(.small)
                }
            }
        }
    }
}

private struct MissingCardsSheet: View {
    @EnvironmentObject private var store: AppStore
    @Environment(\.dismiss) private var dismiss

    let set: SetInventory
    @State private var search: String = ""

    private var filtered: [MissingCard] {
        let q = search.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        guard !q.isEmpty else { return set.missing }
        return set.missing.filter {
            $0.cardNumber.lowercased().contains(q) || $0.player.lowercased().contains(q)
        }
    }

    private var plainListText: String {
        if set.missing.isEmpty { return "Nothing: the set is complete." }
        return set.missing.map { "#\($0.cardNumber)  \($0.player)" }.joined(separator: "\n")
    }

    private var csvText: String {
        func cell(_ s: String) -> String { "\"\(s.replacingOccurrences(of: "\"", with: "\"\""))\"" }
        return "card_number,player\n" + set.missing.map { "\(cell($0.cardNumber)),\(cell($0.player))" }.joined(separator: "\n") + "\n"
    }

    var body: some View {
        NavigationStack {
            VStack(spacing: 0) {
                if !set.missing.isEmpty {
                    HStack(spacing: 8) {
                        Image(systemName: "magnifyingglass")
                            .foregroundStyle(AppColors.muted)
                        TextField("Filter missing cards...", text: $search)
                    }
                    .fieldSurface()
                    .padding(12)
                }

                List {
                    if filtered.isEmpty {
                        Text(set.missing.isEmpty ? "Complete set! Zero missing cards." : "No missing card matches.")
                            .foregroundStyle(AppColors.muted)
                    } else {
                        ForEach(filtered) { card in
                            HStack(spacing: 10) {
                                Text("#\(card.cardNumber)")
                                    .font(.item.weight(.semibold).monospacedDigit())
                                    .foregroundStyle(AppColors.muted)
                                    .frame(width: 60, alignment: .leading)
                                Text(CardLogic.nice(card.player))
                                    .font(.item)
                            }
                        }
                    }
                }
            }
            .navigationTitle("\(set.displayTitle): \(set.missing.count) missing")
            #if os(iOS)
            .navigationBarTitleDisplayMode(.inline)
            #endif
            .toolbar {
                ToolbarItemGroup(placement: .automatic) {
                    Button("Copy List") {
                        copyText(plainListText)
                        store.showToast("Missing list copied")
                    }

                    #if os(macOS)
                    Button("Save CSV\u{2026}") {
                        saveCSVMac()
                    }
                    #else
                    ShareLink(item: csvText, subject: Text("\(set.displayTitle) Missing Cards")) {
                        Label("Share CSV", systemImage: "square.and.arrow.up")
                    }
                    #endif
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button("Close") { dismiss() }
                        .keyboardShortcut(.escape, modifiers: [])
                }
            }
        }
        #if os(macOS)
        .frame(minWidth: 520, idealWidth: 580, minHeight: 520, idealHeight: 620)
        #endif
    }

    private func copyText(_ text: String) {
        #if os(macOS)
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(text, forType: .string)
        #else
        UIPasteboard.general.string = text
        #endif
    }

    #if os(macOS)
    private func saveCSVMac() {
        let panel = NSSavePanel()
        let slug = "\(set.year)-\(set.brand)".lowercased().replacingOccurrences(of: " ", with: "-")
        panel.nameFieldStringValue = "missing-\(slug).csv"
        panel.allowedContentTypes = [.commaSeparatedText]
        if panel.runModal() == .OK, let url = panel.url {
            try? Data(csvText.utf8).write(to: url)
            store.showToast("Saved \(url.lastPathComponent)")
        }
    }
    #endif
}
