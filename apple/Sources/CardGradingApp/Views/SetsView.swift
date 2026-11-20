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
                            Label("No Sets Tracked Yet", systemImage: "books.vertical")
                        } description: {
                            Text("Once cards are scanned and identified, your vintage sets appear here with completion rings, want lists, and extra copies.")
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
            summaryPill(title: "Sets", value: "\(store.state.sets.count)", tint: AppColors.accent)
            summaryPill(title: "Unique Cards", value: totalUniqueCards.formatted(), tint: .primary)
            summaryPill(title: "Est. Set Value", value: CollectorStyle.compactMoney(totalSetsValue), tint: AppColors.gold)
        }
    }

    private func summaryPill(title: String, value: String, tint: Color) -> some View {
        VStack(alignment: .leading, spacing: 3) {
            Text(title)
                .font(.caption2.weight(.medium))
                .foregroundStyle(.secondary)
            Text(value)
                .font(.system(.headline, design: .rounded).weight(.bold).monospacedDigit())
                .foregroundStyle(tint)
                .lineLimit(1)
                .minimumScaleFactor(0.8)
        }
        .padding(12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(AppColors.panelBackground, in: RoundedRectangle(cornerRadius: 14, style: .continuous))
        .overlay {
            RoundedRectangle(cornerRadius: 14, style: .continuous)
                .strokeBorder(AppColors.hairline, lineWidth: 0.75)
        }
    }

    private func setCard(_ set: SetInventory) -> some View {
        let name = set.displayTitle
        let extra = set.extraCopiesCount
        let pct = set.have > 0 ? max(1, Int(floor(set.completionFraction * 100))) : 0

        return SectionCard {
            HStack(alignment: .center, spacing: 14) {
                if set.cardsCount != nil {
                    ZStack {
                        ProgressRing(progress: set.completionFraction, lineWidth: 5, tint: AppColors.accent)
                            .frame(width: 52, height: 52)
                        Text("\(pct)%")
                            .font(.system(.caption, design: .rounded).weight(.bold).monospacedDigit())
                            .foregroundStyle(.primary)
                    }
                } else {
                    ZStack {
                        Circle()
                            .fill(AppColors.accent.opacity(0.14))
                            .frame(width: 52, height: 52)
                        Image(systemName: "books.vertical.fill")
                            .font(.body)
                            .foregroundStyle(AppColors.accent)
                    }
                }

                VStack(alignment: .leading, spacing: 4) {
                    HStack(alignment: .firstTextBaseline) {
                        Text(name)
                            .font(.headline)
                            .lineLimit(1)
                        Spacer(minLength: 8)
                        if set.value > 0 {
                            Text(CardLogic.formatMoney(set.value))
                                .font(.system(.subheadline, design: .rounded).weight(.bold).monospacedDigit())
                                .foregroundStyle(AppColors.accent)
                        }
                    }

                    if let total = set.cardsCount {
                        ProgressView(value: set.completionFraction)
                            .tint(AppColors.accent)

                        let summary = [
                            "\(set.have) of \(total) cards",
                            "\(set.missing.count) missing",
                            extra > 0 ? "\(extra) extra" : nil,
                            !set.unknown.isEmpty ? "\(set.unknown.count) unindexed #" : nil,
                        ].compactMap { $0 }.joined(separator: " \u{00b7} ")
                        Text(summary)
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    } else {
                        Text("\(set.have) unique \u{00b7} \(set.copies) total"
                             + (extra > 0 ? " (\(extra) extra)" : "")
                             + " \u{00b7} No checklist imported yet")
                            .font(.caption)
                            .foregroundStyle(.secondary)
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
                    .buttonStyle(.borderedProminent)
                    .tint(AppColors.accent)
                    .controlSize(.small)
                }

                Button {
                    store.showCards(
                        filter: .all,
                        setFilter: ActiveSetFilter(year: set.year, brand: set.brand, name: name)
                    )
                } label: {
                    Label("Browse Cards", systemImage: "rectangle.grid.2x2")
                }
                .buttonStyle(.bordered)
                .controlSize(.small)

                if !set.unknown.isEmpty {
                    Button("Check \(set.unknown.count) Unknown #") {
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
                    .buttonStyle(.bordered)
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
                    .buttonStyle(.bordered)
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
                            .foregroundStyle(.secondary)
                        TextField("Filter missing cards...", text: $search)
                            .textFieldStyle(.plain)
                    }
                    .padding(.horizontal, 12)
                    .padding(.vertical, 8)
                    .background(AppColors.panelBackground, in: RoundedRectangle(cornerRadius: 10, style: .continuous))
                    .overlay {
                        RoundedRectangle(cornerRadius: 10, style: .continuous)
                            .strokeBorder(AppColors.hairline, lineWidth: 0.75)
                    }
                    .padding(12)
                }

                List {
                    if filtered.isEmpty {
                        Text(set.missing.isEmpty ? "Complete set! Zero missing cards." : "No missing card matches.")
                            .foregroundStyle(.secondary)
                    } else {
                        ForEach(filtered) { card in
                            HStack(spacing: 10) {
                                Text("#\(card.cardNumber)")
                                    .font(.system(.subheadline, design: .rounded).weight(.bold).monospacedDigit())
                                    .foregroundStyle(AppColors.accent)
                                    .frame(width: 60, alignment: .leading)
                                Text(card.player)
                                    .font(.subheadline)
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
