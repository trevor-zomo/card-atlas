import CardGradingKit
import SwiftUI

enum InboxPage: Hashable {
    case history, receipt(String), groups(String = ""), review(load: String = "", group: String = "", preferred: String = "")

    var scope: String {
        switch self {
        case .history: ""
        case .groups(let id), .receipt(let id), .review(let id, _, _): id
        }
    }

    var title: String {
        switch self {
        case .history: "Import history"
        case .receipt: "Import summary"
        case .groups: "Review inbox"
        case .review(let id, let group, _):
            group.isEmpty ? (id.isEmpty ? "Review inbox" : "Review import") : ReviewItem.groupName(group)
        }
    }
}

struct InboxView: View {
    @EnvironmentObject private var store: AppStore
    @Environment(\.dismiss) private var dismiss
    @StateObject private var save = CollectionSave()
    @State private var page: InboxPage
    @State private var presented: CollectionPage?
    @State private var editor: InboxEditor?

    init(initial: InboxPage) { _page = State(initialValue: initial) }

    private var home: LibraryHome? { store.state.home }
    private var load: ImportReceipt? { home?.receipt(page.scope) }

    private var current: ReviewItem? {
        guard case .review(let id, let group, let preferred) = page else { return nil }
        let list = home?.reviewItems(loadID: id, group: group) ?? []
        return list.first(where: { $0.id == preferred }) ?? list.first
    }

    var body: some View {
        let item = current
        VStack(spacing: 0) {
            CollectionHeader(title: page.title, closeTitle: item == nil ? "Done" : "Pause", saving: save.busy,
                             closeAction: close)
            if let home, home.inbox != nil, page.scope.isEmpty || load != nil {
                if let item, let card = store.card(withId: item.id) {
                    let earlier = store.card(withId: item.targetID)
                    let remaining = home.reviewItems(loadID: page.scope, group: group).count
                    InboxCardView(item: item, card: card, earlier: earlier, load: load, remaining: remaining,
                                  save: save, presented: $presented, editor: $editor, showSummary: {
                        page = load.map { .receipt($0.id) } ?? .groups()
                    })
                    .id([item.version, earlier?.editVersion ?? "", page.scope])
                } else {
                    pages(home)
                    CollectionFeedback(save: save)
                }
            } else {
                ContentUnavailableView("Import unavailable", systemImage: "tray",
                                       description: Text("Check the current library and choose an import again."))
                Button("Import history") { page = .history }.buttonStyle(.tonal).padding()
            }
        }
        .background(AppColors.pageBackground)
        .disabled(save.busy)
        .interactiveDismissDisabled(save.busy || needsBookmark)
        .sheet(item: $presented) { $0 }
        .sheet(item: $editor) { step in
            let handoff = CleanupReview(cardID: step.id, backTitle: "Back to review") { message, receipt in
                editor = nil
                save.saved(message, receipt)
            }
            if let kind = step.repairKind {
                ScanRepairView(cardID: step.id, kind: kind, cleanup: handoff)
            } else {
                IdentityReviewView(cardID: step.id, cleanup: handoff)
            }
        }
        .onChange(of: store.collectionSource) { _, _ in editor = nil; presented = nil; dismiss() }
        #if os(macOS)
        .frame(minWidth: 535, idealWidth: 715, minHeight: 555, idealHeight: 826)
        #endif
    }

    private var group: String {
        if case .review(_, let group, _) = page { return group }
        return ""
    }

    private var bookmarkCard: String {
        guard case .review(let load, let group, let preferred) = page,
              !load.isEmpty || !group.isEmpty || !preferred.isEmpty else { return "" }
        return current?.id ?? ""
    }

    private var needsBookmark: Bool {
        guard current != nil, let inbox = home?.inbox, store.connectionStatus.isOnline else { return false }
        return inbox.resume != page.scope || (inbox.resumeGroup ?? "") != group ||
            (inbox.resumeCard ?? "") != bookmarkCard
    }

    private func close() {
        guard needsBookmark, let inbox = home?.inbox else { dismiss(); return }
        let scope = page.scope, filter = group, focus = bookmarkCard
        save.perform(store) { client in
            try await client.pauseReview(loadID: scope, version: inbox.resumeVersion, group: filter, cardID: focus)
            return ("", nil)
        } after: { dismiss() }
    }

    private func pages(_ home: LibraryHome) -> some View {
        let items = home.reviewItems(loadID: page.scope)
        return ScrollView {
            LazyVStack(alignment: .leading, spacing: 16) {
                switch page {
                case .history: history(home)
                case .groups: groups(items)
                case .review(_, let group, _) where !group.isEmpty && !items.isEmpty:
                    SectionCard {
                        Label("This group is clear", systemImage: "checkmark.circle").font(.heading)
                        Text("\(items.count) still to review.").font(.reading)
                        continueBar(items)
                    }
                case .receipt, .review: summary(items)
                }
                if page != .history { QuickReviewLink(home: home, scope: page.scope, page: $presented) }
            }.frame(maxWidth: 720).frame(maxWidth: .infinity).padding(16)
        }.id(page)
    }

    @ViewBuilder private func history(_ home: LibraryHome) -> some View {
        let loads = home.loads ?? []
        if loads.isEmpty {
            ContentUnavailableView("No imports yet", systemImage: "tray",
                                   description: Text("New scans and photos will appear here."))
        }
        ForEach(loads) { receipt in
            Button { page = .receipt(receipt.id) } label: {
                HStack(spacing: 14) {
                    if let id = receipt.cardIDs.first, let card = store.card(withId: id), !card.frontFile.isEmpty {
                        CachedCardImage(relativePath: card.frontFile, width: 140, version: store.imageVersions[id] ?? 0)
                            .frame(width: 46, height: 64).clipShape(RoundedRectangle(cornerRadius: 5))
                    } else {
                        Image(systemName: "tray").foregroundStyle(AppColors.accent).frame(width: 46)
                    }
                    VStack(alignment: .leading, spacing: 5) {
                        Text(receipt.title).font(.item.bold())
                        Text(receipt.summary(remaining: home.reviewItems(loadID: receipt.id).count))
                            .font(.note).foregroundStyle(AppColors.muted)
                    }
                    Spacer(minLength: 0)
                    Image(systemName: "chevron.right").foregroundStyle(AppColors.muted)
                }
                .padding(14).panelSurface().contentShape(Rectangle())
            }.buttonStyle(.plain)
        }
    }

    private func groups(_ items: [ReviewItem]) -> some View {
        let grouped = Dictionary(grouping: items, by: \.group)
        var seen = Set<String>()
        let labels = items.map(\.group).filter { seen.insert($0).inserted }
        return SectionCard {
            Text(reviewTitle(items)).font(.title2.bold())
            Text(load?.title ?? "Each card appears once. Resolving a check can reveal another step for the same copy.")
                .font(.reading).foregroundStyle(AppColors.muted)
            ForEach(labels, id: \.self) { label in
                let count = grouped[label]?.count ?? 0
                OrganizerLink(symbol: symbol(label), title: ReviewItem.groupName(label),
                              subtitle: "\(count) \(count == 1 ? "card" : "cards")") {
                    page = .review(load: page.scope, group: label)
                }
            }
            FlowLayout(spacing: 10) {
                Button(load == nil ? "Import history" : "Import summary") {
                    page = load.map { .receipt($0.id) } ?? .history
                }.buttonStyle(.tonal)
                if let first = items.first { start(first) }
            }
        }
    }

    private func symbol(_ key: String) -> String {
        switch key {
        case "match", "duplicate": "rectangle.split.2x1"
        case "pair", "missing", "quality", "rescan": "viewfinder"
        case "later": "clock"
        default: "person.text.rectangle"
        }
    }

    private func reviewTitle(_ items: [ReviewItem]) -> String {
        let count = items.count
        if count == 0 { return load == nil ? "You’re caught up" : "Review complete" }
        let action = items.allSatisfy(\.later) ? "saved for later" : "to review"
        return "\(count.formatted()) \(count == 1 ? "card" : "cards") \(action)"
    }

    private func start(_ first: ReviewItem) -> some View {
        Button(first.later ? "Revisit saved cards" : "Continue reviewing") {
            page = .review(load: page.scope, group: first.later ? "later" : "")
        }.buttonStyle(.primary)
    }

    @ViewBuilder private func continueBar(_ items: [ReviewItem]) -> some View {
        if let first = items.first {
            FlowLayout(spacing: 10) {
                start(first)
                Button("See list") { page = .groups(page.scope) }.buttonStyle(.tonal)
            }
        }
    }

    private func summary(_ items: [ReviewItem]) -> some View {
        SectionCard(spacing: 16) {
            Label(reviewTitle(items), systemImage: items.isEmpty ? "checkmark.circle" : "checklist")
                .font(.title2.bold())
            if let load {
                Text(load.title).font(.reading).foregroundStyle(AppColors.muted)
                if !load.cardIDs.isEmpty {
                    RecentCardStrip(cards: load.cardIDs.prefix(6).compactMap { store.card(withId: $0) }) {
                        presented = .card($0.id, load.cardIDs)
                    }
                }
                ImportProgress(load: load, items: items)
                continueBar(items)
                FlowLayout(spacing: 10) {
                    Button("All imports") { page = .history }
                    if load.added > 0 || load.linked > 0 {
                        Button("View cards") {
                            Task { await store.showAddedCards(load.cardIDs); dismiss() }
                        }
                    }
                    if load.aside > 0 {
                        Button("Set aside") { presented = .storage(.pulls(reason: "aside", load: load.id)) }
                    }
                    if load.removed > 0 {
                        Button("Recover cards") { presented = .history(deleted: true) }
                    }
                }.buttonStyle(.tonal)
            } else {
                Text(items.isEmpty ? "There are no scan, identity or copy checks left." :
                        "Your other checks are complete. Revisit saved cards whenever you’re ready.")
                    .font(.reading).foregroundStyle(AppColors.muted)
                continueBar(items)
                Button("Import history") { page = .history }.buttonStyle(.tonal)
            }
        }
    }
}

struct ImportProgress: View {
    @EnvironmentObject private var store: AppStore
    let load: ImportReceipt
    let items: [ReviewItem]

    private var explanation: String {
        var notes = ["\(load.captured) captured", "\(load.priced) priced"]
        if load.linked > 0 { notes.append(load.linked == 1 ? "1 linked rescan" : "\(load.linked) linked rescans") }
        if load.matches > 0 { notes.append("\(load.matches) to match") }
        if load.removed > 0 { notes.append("\(load.removed) removed") }
        let later = items.filter(\.later).count
        if later > 0 { notes.append("\(later) saved for later") }
        return notes.joined(separator: " · ")
    }

    private var waiting: String {
        [("measure", "measure"), ("read", "read"), ("grade", "grade")].compactMap { key, title in
            let count = load.waiting[key] ?? 0
            return count == 0 ? nil : "\(count) to \(title)"
        }.joined(separator: " · ")
    }

    private var status: String {
        if waiting.isEmpty { return "Processing complete" }
        switch store.queue?.state {
        case .paused: return "Automatic processing paused"
        case .waiting: return "Waiting for a model"
        default: return "Processing this import"
        }
    }

    var body: some View {
        LazyVGrid(columns: [GridItem(.adaptive(minimum: 110), alignment: .leading)], spacing: 12) {
            metric("Cards added", String(load.added))
            metric("Value added", load.valueLabel)
            metric("To set aside", String(load.aside))
            metric("Open checks", String(items.count))
        }
        Text(explanation).font(.note).foregroundStyle(AppColors.muted)
        if load.added > 0 {
            VStack(alignment: .leading, spacing: 9) {
                Text(status).font(.item.bold())
                stage("Measured", load.measured)
                stage("Identified", load.identified)
                stage("Priced", load.priced)
                stage("AI graded", load.graded)
                if !waiting.isEmpty {
                    Text("Still waiting · \(waiting)").font(.note).foregroundStyle(AppColors.muted)
                }
            }
        }
    }

    private func metric(_ title: String, _ amount: String) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(amount).font(.title3.bold()).monospacedDigit().lineLimit(1).minimumScaleFactor(0.7)
            Text(title).font(.note).foregroundStyle(AppColors.muted)
        }
    }

    private func stage(_ name: String, _ count: Int) -> some View {
        HStack(spacing: 10) {
            Text(name).font(.note).frame(minWidth: 80, alignment: .leading)
            ThinProgressBar(fraction: Double(count) / Double(max(load.added, 1)))
                .accessibilityLabel(name)
            Text("\(count) / \(load.added)").font(.note).monospacedDigit().foregroundStyle(AppColors.muted)
        }
    }
}
