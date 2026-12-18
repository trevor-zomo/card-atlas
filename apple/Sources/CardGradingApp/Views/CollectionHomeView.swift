import CardGradingKit
import SwiftUI

private struct NextWork {
    let title, action, hint, symbol: String
    init(_ task: LibraryHome.Action?, session: RescanSession?, resume: Bool, cleanup: CleanupPass?) {
        if task?.kind == "cleanup", let cleanup {
            title = cleanup.title
            action = cleanup.action
            hint = cleanup.summary
            symbol = "checklist"
            return
        }
        let n = task?.count ?? 0
        func count(_ noun: String, _ plural: String? = nil) -> String {
            "\(n.formatted()) \(n == 1 ? noun : plural ?? noun + "s")"
        }
        switch task?.kind {
        case "session":
            title = session.map { "Rescan \($0.done + 1) of \($0.total)" } ?? "Rescan in progress"
            action = "Resume session"
            hint = session?.current?.message ?? "Pick up where you left off."
            symbol = "viewfinder"
        case "matches":
            title = count("scan match", "scan matches")
            action = "Compare matches"
            hint = "Check the new scan against the original copy."
            symbol = "rectangle.split.2x1"
        case "suggested":
            title = count("suggested identity", "suggested identities")
            action = resume ? "Resume review" : "Review suggestions"
            hint = "Check both sides against the checklist before confirming."
            symbol = "checkmark.circle"
        case "review":
            title = count("uncertain identity", "uncertain identities")
            action = "Check details"
            hint = "Check the name, set and printed number."
            symbol = "magnifyingglass"
        case "pairs":
            title = count("scan conflict")
            action = "Compare scans"
            hint = "Check that both sides belong to the same card."
            symbol = "rectangle.split.2x1"
        case "urgent":
            title = count("urgent rescan")
            action = "Start session"
            hint = "Rescan one card at a time, starting with the missing details."
            symbol = "viewfinder"
        case "waiting":
            title = count("unread card")
            action = "Identify cards"
            hint = "Read the scans or search your checklist."
            symbol = "text.viewfinder"
        case "later":
            title = "\(n.formatted()) saved for later"
            action = "Review later list"
            hint = "Pick up a card you set aside."
            symbol = "clock"
        case "repair":
            title = count("scan to check", "scans to check")
            action = "Check scan quality"
            hint = "Inspect a photo or replace a missing side."
            symbol = "viewfinder"
        case "pull":
            title = count("rescan request")
            action = "Open pull list"
            hint = "Find the cards in box order."
            symbol = "tray"
        default:
            title = "You’re caught up"
            action = "Add cards"
            hint = "Your next scans will appear here."
            symbol = "checkmark.circle"
        }
    }
}

struct RecentCardStrip: View {
    @EnvironmentObject private var store: AppStore
    let cards: [Card]
    let open: (Card) -> Void

    var body: some View {
        LazyVGrid(columns: Array(repeating: GridItem(.flexible(minimum: 0), spacing: 6), count: 6), spacing: 6) {
            ForEach(cards.prefix(6)) { card in
                Button { open(card) } label: {
                    CachedCardImage(relativePath: card.frontFile, width: 240, version: store.imageVersions[card.id] ?? 0)
                        .aspectRatio(5.0 / 7, contentMode: .fit)
                        .background(AppColors.raisedBackground).clipShape(RoundedRectangle(cornerRadius: 5))
                }
                .buttonStyle(.plain)
                .accessibilityLabel(CardLogic.displayTitle(card))
            }
        }
    }
}

struct CollectionHomeView: View {
    @EnvironmentObject private var store: AppStore
    let home: LibraryHome
    let showQueue, showScanner: () -> Void
    @State private var page: CollectionPage?
    @State private var starting = false
    @State private var problem: String?

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            source
            if let inbox = home.inbox, !store.state.cards.isEmpty {
                OrganizerHomeView(home: home, inbox: inbox, page: $page, showQueue: showQueue, showScanner: showScanner)
            } else if !store.state.cards.isEmpty {
                LazyVGrid(columns: [GridItem(.adaptive(minimum: 410, maximum: 720), spacing: 16, alignment: .top)],
                          alignment: .leading, spacing: 16) {
                    continuation
                    recent
                }
            } else if let activity = store.state.recentActivity, activity.cursor > 0 {
                if home.cleanup?.active == true {
                    Button("Finish cleanup") { page = .cleanup }.buttonStyle(.tonal(.accent))
                }
                Button("Recover deleted cards", systemImage: "trash") { page = .history(deleted: true) }
                    .buttonStyle(.tonal(.accent))
            }
        }
        .sheet(item: $page) { $0 }
        .onChange(of: store.collectionSource) { _, _ in page = nil; problem = nil }
    }

    private var source: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 10) {
                Image(systemName: "shippingbox").font(.title3).foregroundStyle(AppColors.accent)
                VStack(alignment: .leading, spacing: 2) {
                    Text(home.source.name).font(.item.bold()).foregroundStyle(AppColors.ink)
                    Text(store.connectionStatus.isOnline ? store.libraryLocation : "Saved copy · \(store.libraryLocation)")
                        .font(.note).foregroundStyle(AppColors.muted)
                }
                Spacer()
                Button("Activity", systemImage: "clock.arrow.circlepath") { page = .history() }
                    .buttonStyle(.tonal(.accent))
            }
            if !store.visitSummary.isEmpty {
                Text(store.visitSummary).font(.note).foregroundStyle(AppColors.muted)
            }
        }
    }

    private var continuation: some View {
        let tasks = store.homeActions
        let lead = tasks.first
        let info = NextWork(lead, session: store.state.rescanSession, resume: lead?.cardID == store.resumedIdentityID,
                            cleanup: home.cleanup)
        let card = lead.flatMap { store.card(withId: $0.cardID) }
        let batch = card?.batch ?? home.batch
        return SectionCard(spacing: 15) {
            Text("Continue where you left off").font(.heading)
            HStack(spacing: 14) {
                if let card, !card.frontFile.isEmpty {
                    thumbnail(card).frame(width: 76, height: 106)
                }
                VStack(alignment: .leading, spacing: 6) {
                    Text(info.title).font(.title3.bold()).monospacedDigit()
                    Text(info.hint).font(.reading).foregroundStyle(AppColors.muted)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            Button { start(lead) } label: {
                HStack { Text(info.action); Image(systemName: "arrow.right") }.frame(maxWidth: .infinity)
            }.buttonStyle(.primary).controlSize(.large).disabled(starting)
            if let box = home.boxes.first(where: { $0.batch == batch }), box.total > 0 {
                VStack(spacing: 6) {
                    HStack {
                        Button { store.showCards(filter: .all, batch: batch, sort: .scan) } label: {
                            HStack(spacing: 4) { Text(batch); Image(systemName: "chevron.right").font(.caption) }
                        }.buttonStyle(.plain).foregroundStyle(AppColors.accent)
                        Spacer()
                        Text("\(box.identified) of \(box.total) identified").foregroundStyle(AppColors.muted).monospacedDigit()
                    }.font(.item)
                    ProgressView(value: Double(box.identified), total: Double(box.total))
                        .tint(AppColors.accent).accessibilityLabel("\(batch) identification progress")
                }
            }
            if starting { ProgressView("Starting session…").controlSize(.small) }
            if let problem { NoticeBanner(text: problem, tone: .warn) }
            if tasks.count > 1 {
                VStack(spacing: 0) {
                    ForEach(Array(tasks.dropFirst())) { task in
                        let item = NextWork(task, session: store.state.rescanSession, resume: false, cleanup: home.cleanup)
                        Button { start(task) } label: {
                            HStack(spacing: 9) {
                                Image(systemName: item.symbol).frame(width: 19).foregroundStyle(AppColors.accent)
                                Text(item.title).font(.item.weight(.medium)).foregroundStyle(AppColors.ink)
                                    .multilineTextAlignment(.leading)
                                Spacer(minLength: 2)
                                ViewThatFits(in: .horizontal) {
                                    Text(item.action).font(.note.weight(.medium)).foregroundStyle(AppColors.accent).fixedSize()
                                    EmptyView()
                                }
                                Image(systemName: "chevron.right").font(.note).foregroundStyle(AppColors.muted)
                            }.frame(minHeight: 44).contentShape(Rectangle())
                        }.buttonStyle(.plain).disabled(starting)
                    }
                }
            }
            ViewThatFits(in: .horizontal) {
                HStack { shortcuts }.fixedSize(horizontal: true, vertical: false)
                VStack(alignment: .leading) { shortcuts }
            }.buttonStyle(.tonal).controlSize(.small)
        }
    }

    @ViewBuilder private var shortcuts: some View {
        Button("Identify cards") { page = .identity() }
        Button("Scan repair") { page = .repairs() }
        Button("Rescan Center") { page = .rescan(store.state.rescanSession == nil ? .pull : .session) }
    }

    private func thumbnail(_ card: Card) -> some View {
        CachedCardImage(relativePath: card.frontFile, width: 240, version: store.imageVersions[card.id] ?? 0)
            .aspectRatio(5.0 / 7, contentMode: .fit)
            .background(AppColors.raisedBackground).clipShape(RoundedRectangle(cornerRadius: 5))
    }

    private var recent: some View {
        let entries = store.state.recentActivity?.items ?? []
        let cards = home.recent.compactMap { store.card(withId: $0) }
        return SectionCard(spacing: 14) {
            HStack {
                Text("Recently added").font(.heading)
                Spacer()
                Button("View all") { store.showCards(filter: .all, sort: .newest) }
                    .buttonStyle(.tonal).controlSize(.small)
            }
            if !cards.isEmpty {
                RecentCardStrip(cards: cards) { page = .card($0.id, home.recent) }
            }
            HStack {
                Text("Recent changes").font(.heading)
                Spacer()
                Button("All activity") { page = .history() }.buttonStyle(.tonal).controlSize(.small)
            }
            if entries.isEmpty {
                VStack(spacing: 10) {
                    Image(systemName: "clock.arrow.circlepath").font(.title2).foregroundStyle(AppColors.accent)
                    Text("New edits will appear here. Undo changes and recover deleted cards in Activity.")
                        .font(.reading).foregroundStyle(AppColors.muted).multilineTextAlignment(.center)
                }.padding(20).frame(maxWidth: .infinity).background(AppColors.raisedBackground,
                    in: RoundedRectangle(cornerRadius: 12))
            } else {
                ForEach(entries) { entry in
                    LibraryChangeRow(event: entry) { page = .history(change: entry.id) }
                }
            }
        }
    }

    private func start(_ task: LibraryHome.Action?) {
        problem = nil
        guard let task else { store.selectedTab = .scan; return }
        switch task.kind {
        case "cleanup": page = .cleanup
        case "session": page = .rescan(.session)
        case "matches": page = .rescan(.matches)
        case "pairs": page = .repairs(cardID: task.cardID, kind: "pair")
        case "repair": page = .repairs(cardID: task.cardID, kind: "quality")
        case "urgent":
            guard let client = store.client, store.connectionStatus.isOnline else {
                problem = "Reconnect to start a rescan session."
                return
            }
            let ids = (store.state.rescanCenter ?? []).filter { $0.kind == .capture && $0.priority == 0 }.map(\.cardID)
            guard !starting, !ids.isEmpty else { return }
            starting = true
            Task {
                defer { starting = false }
                do {
                    _ = try await client.changeSession(.start, version: store.state.rescanSession?.version, cardIDs: ids)
                    await store.refresh()
                    page = .rescan(.session)
                } catch { problem = error.localizedDescription }
            }
        case "pull": page = .rescan(.pull)
        case "suggested", "review", "waiting", "later": page = .identity(kind: task.kind, cardID: task.cardID)
        default: store.selectedTab = .scan
        }
    }
}
