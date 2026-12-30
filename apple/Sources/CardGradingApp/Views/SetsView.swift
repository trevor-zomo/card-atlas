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
    @State private var showsGuide = false
    @State private var query = ""
    @State private var order = SetInventory.Order.owned

    private var totalUniqueCards: Int {
        store.state.sets.reduce(0) { $0 + $1.have }
    }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                Button { showsGuide = true } label: {
                    Label("Browse checklists and prices", systemImage: "books.vertical")
                        .frame(maxWidth: .infinity)
                }
                .buttonStyle(.tonal)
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

                    searchAndSort
                    let matches = store.browsedSets(search: query, order: order)
                    if matches.isEmpty {
                        ContentUnavailableView {
                            Label("No matching sets", systemImage: "magnifyingglass")
                        } description: {
                            Text("Try a different year or maker.")
                        } actions: {
                            Button("Clear search") { query = "" }.buttonStyle(.tonal)
                        }
                    } else {
                        LazyVStack(spacing: 14) {
                            ForEach(matches) { set in setCard(set) }
                        }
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
        .sheet(isPresented: $showsGuide) { ChecklistSheet() }
    }

    private var searchAndSort: some View {
        ViewThatFits(in: .horizontal) {
            HStack(spacing: 12) {
                setSearch.frame(minWidth: 160)
                setOrder.fixedSize()
            }
            VStack(alignment: .leading) {
                setSearch
                setOrder
            }
        }
    }

    private var setSearch: some View {
        HStack(spacing: 8) {
            Image(systemName: "magnifyingglass").foregroundStyle(AppColors.muted)
            TextField("Year or maker", text: $query)
            if !query.isEmpty {
                Button { query = "" } label: { Image(systemName: "xmark.circle.fill") }
                    .buttonStyle(.plain).accessibilityLabel("Clear search")
            }
        }.fieldSurface()
    }

    private var setOrder: some View {
        Picker("Sort sets by", selection: $order) {
            ForEach(SetInventory.Order.allCases, id: \.self) { Text($0.rawValue).tag($0) }
        }.labelsHidden().pickerStyle(.menu)
    }

    private var setsSummaryStrip: some View {
        let valueText: String = switch store.setsValueSummary {
        case .amount(let total): CollectorStyle.compactMoney(total)
        case .none: "\u{2014}"
        case .unavailable: "Unavailable"
        }
        return HStack(spacing: 12) {
            summaryPill(title: "Sets", value: "\(store.state.sets.count)")
            summaryPill(title: "Unique cards", value: totalUniqueCards.formatted())
            summaryPill(title: "Est. value", value: valueText)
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
                            .fixedSize(horizontal: false, vertical: true)
                        Spacer(minLength: 8)
                        switch store.setValueSummary(for: set) {
                        case .amount(let amount):
                            Text(CardLogic.formatMoney(amount))
                                .font(.item.weight(.semibold).monospacedDigit())
                                .foregroundStyle(AppColors.ink)
                        case .unavailable:
                            Text("Value unavailable")
                                .font(.note.weight(.medium))
                                .foregroundStyle(AppColors.muted)
                        case .none:
                            EmptyView()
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
                if !set.missing.isEmpty {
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
                    Label("View cards", systemImage: "rectangle.grid.2x2")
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
                    Button("Duplicates") {
                        store.showCards(
                            filter: .all,
                            setFilter: ActiveSetFilter(
                                year: set.year,
                                brand: set.brand,
                                name: name,
                                cardNumbers: Set(set.doubles.keys),
                                label: "\(name) \u{2014} duplicates"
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

private struct ChecklistSheet: View {
    @EnvironmentObject private var store: AppStore
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        NavigationStack {
            VStack(spacing: 0) {
                if let guide = store.guideMatcher?.guide, !guide.sets.isEmpty {
                    if !store.connectionStatus.isOnline || store.guideIsCurrent == false {
                        Text(store.isFetchingGuide ? "Updating saved prices…" : "Showing the saved guide")
                            .font(.note).foregroundStyle(AppColors.muted)
                    }
                    ChecklistResults(guide: guide, selected: nil).id(guide.version)
                } else if store.isFetchingGuide {
                    ProgressView("Loading checklists…")
                } else {
                    ContentUnavailableView {
                        Label("No checklists available", systemImage: "books.vertical")
                    } description: {
                        Text(store.guideNote.isEmpty
                             ? (store.connectionStatus.isOnline ? "This library has no checklists yet." : "Connect to download the guide.")
                             : store.guideNote)
                    } actions: {
                        Button("Try again") { Task { await store.fetchGuide(notify: true) } }
                            .buttonStyle(.tonal)
                    }
                }
            }
            .navigationTitle("Checklists and prices")
            #if os(iOS)
            .navigationBarTitleDisplayMode(.inline)
            #endif
            .toolbar {
                ToolbarItem(placement: .confirmationAction) { Button("Done") { dismiss() } }
            }
        }
        .task {
            if store.connectionStatus.isOnline, store.guideMatcher == nil || store.guideIsCurrent == false {
                await store.fetchGuide()
            }
        }
        #if os(macOS)
        .frame(minWidth: 500, idealWidth: 640, minHeight: 480, idealHeight: 650)
        #endif
    }
}

private struct ChecklistResults: View {
    let guide: OfflineGuide
    let selected: String?
    @State private var query = ""
    @State private var grade = 0
    @State private var results: OfflineGuide.Results?

    var body: some View {
        VStack(spacing: 0) {
            HStack {
                Image(systemName: "magnifyingglass").foregroundStyle(AppColors.muted)
                TextField(selected == nil ? "Player, #number, year or sport" : "Player or #number", text: $query)
                if !query.isEmpty {
                    Button { query = "" } label: { Image(systemName: "xmark.circle.fill") }
                        .buttonStyle(.plain).accessibilityLabel("Clear search")
                }
            }
            .fieldSurface()
            .padding(12)
            switch results {
            case .index(let sets):
                summary(sets, index: true)
                List(sets) { set in
                    NavigationLink {
                        ChecklistResults(guide: guide, selected: set.id)
                            .navigationTitle(set.checklistTitle)
                    } label: {
                        HStack {
                            Text(set.checklistTitle).font(.item.weight(.medium))
                            Spacer()
                            Text("\(set.cards.count) cards").foregroundStyle(AppColors.muted).font(.note)
                        }
                        .padding(.vertical, 5)
                    }
                }
            case .cards(let sets) where sets.isEmpty:
                ContentUnavailableView.search(text: query)
            case .cards(let sets):
                summary(sets, index: false)
                List {
                    ForEach(sets) { set in
                        Section {
                            ForEach(set.cards, id: \.number) { card in
                                HStack(alignment: .firstTextBaseline) {
                                    Text("#\(card.number)  \(CardLogic.nice(card.player))").font(.item)
                                    Spacer()
                                    VStack(alignment: .trailing, spacing: 2) {
                                        Text(price(card)).font(.item.weight(.semibold).monospacedDigit())
                                        if grade == 0, !card.ungraded.isEmpty, !card.askCondition.isEmpty {
                                            Text("\(card.askCondition) ask").font(.note).foregroundStyle(AppColors.muted)
                                                .accessibilityLabel("Sportlots asking price, \(card.askCondition)")
                                        }
                                    }
                                    .fixedSize(horizontal: true, vertical: false)
                                }
                                .padding(.vertical, 5)
                            }
                        } header: {
                            if selected == nil { Text(set.checklistTitle).textCase(nil) }
                        }
                    }
                }
                .id(query)
            case nil:
                ProgressView().frame(maxHeight: .infinity)
            }
        }
        .task(id: query) {
            let text = query
            let matches = await Task.detached(priority: .userInitiated) { [guide, selected] in
                guide.browse(text, inSet: selected)
            }.value
            if !Task.isCancelled { results = matches }
        }
    }

    private func summary(_ sets: [GuideSet], index: Bool) -> some View {
        let count = sets.reduce(0) { $0 + $1.cards.count }
        let cards = "\(count.formatted()) " + (count == 1 ? "card" : "cards")
        let title = "\(sets.count) " + (sets.count == 1 ? "set" : "sets")
        return HStack {
            Text(index ? "\(title) · \(cards)" : "\(cards) · USD")
                .font(.note.monospacedDigit()).foregroundStyle(AppColors.muted)
            Spacer()
            if !index {
                Picker("Guide price", selection: $grade) {
                    Text("Raw").tag(0)
                    ForEach(1...10, id: \.self) { Text("PSA \($0)").tag($0) }
                }
                .labelsHidden().pickerStyle(.menu).fixedSize()
            }
        }
        .padding(.horizontal, 16).padding(.bottom, 8)
    }

    private func price(_ card: GuideCard) -> String {
        let value = card.price(at: grade)
        return CardLogic.amount(value).map(CardLogic.formatMoney) ?? "—"
    }
}

private struct MissingCardsSheet: View {
    @EnvironmentObject private var store: AppStore
    @Environment(\.dismiss) private var dismiss

    let set: SetInventory
    @State private var search: String = ""

    var body: some View {
        let filtered = set.missingCards(matching: search)
        let isFiltered = filtered.count < set.missing.count
        let csvText = MissingCard.csv(filtered)
        NavigationStack {
            VStack(spacing: 0) {
                if !set.missing.isEmpty {
                    HStack(spacing: 8) {
                        Image(systemName: "magnifyingglass")
                            .foregroundStyle(AppColors.muted)
                        TextField("Player or #number", text: $search)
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
                                Text("#\(GuideSet.numberKey(card.cardNumber).uppercased())")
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
            .navigationTitle(isFiltered ? "\(filtered.count) of \(set.missing.count) missing" : "\(set.displayTitle) · \(set.missing.count) missing")
            #if os(iOS)
            .navigationBarTitleDisplayMode(.inline)
            #endif
            .toolbar {
                ToolbarItemGroup(placement: .automatic) {
                    Button(!isFiltered ? "Copy list" : "Copy matches") {
                        copyText(MissingCard.plainText(filtered))
                        store.showToast("Copied \(filtered.count) missing cards")
                    }.disabled(filtered.isEmpty)

                    #if os(macOS)
                    Button(!isFiltered ? "Save CSV…" : "Save matches…") {
                        saveCSVMac(csvText)
                    }.disabled(filtered.isEmpty)
                    #else
                    ShareLink(item: csvText, subject: Text("\(set.displayTitle) Missing Cards")) {
                        Label(!isFiltered ? "Share CSV" : "Share matches", systemImage: "square.and.arrow.up")
                    }.disabled(filtered.isEmpty)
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
    private func saveCSVMac(_ csvText: String) {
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
