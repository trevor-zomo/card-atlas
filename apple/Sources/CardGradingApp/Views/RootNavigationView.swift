import CardGradingKit
import SwiftUI

struct RootNavigationView: View {
    @EnvironmentObject private var store: AppStore
    #if os(macOS)
    @EnvironmentObject private var server: LocalServerManager
    #endif

    @State private var libraryPage: CollectionPage?
    @State private var selectedDetail: CardDetailContext?
    @State private var showSubmissionQueue: Bool = false
    @State private var showConnectionSheet: Bool = false
    @State private var showCardShowScanner: Bool = false
    @State private var showWaitingCaptures: Bool = false

    var body: some View {
        ZStack(alignment: .bottom) {
            #if os(macOS)
            macOSLayout
            #else
            iOSLayout
            #endif

            LibraryToast()
                #if os(iOS)
                .padding(.bottom, 92)
                #else
                .padding(.bottom, 22)
                #endif
        }
        .animation(.easeInOut(duration: 0.2), value: store.toastMessage)
        .tint(AppColors.accent)
        .sheet(item: $libraryPage) { $0 }
        .onChange(of: store.collectionSource) { _, _ in libraryPage = nil }
        .sheet(item: $selectedDetail) { ctx in
            CardDetailView(initialCardId: ctx.initialCardId, cardIds: ctx.cardIds)
                .tint(AppColors.accent)
                .preferredColorScheme(store.appearance.colorScheme)
        }
        .sheet(isPresented: $showSubmissionQueue) {
            SubmissionQueueView()
                .tint(AppColors.accent)
                .preferredColorScheme(store.appearance.colorScheme)
        }
        .sheet(isPresented: $showWaitingCaptures) {
            WaitingCapturesView()
                .tint(AppColors.accent)
                .preferredColorScheme(store.appearance.colorScheme)
        }
        #if os(iOS)
        .sheet(isPresented: $showConnectionSheet) {
            ConnectionSheet()
                .tint(AppColors.accent)
                .preferredColorScheme(store.appearance.colorScheme)
        }
        .fullScreenCover(isPresented: $showCardShowScanner) {
            cardShowScannerModal
        }
        #else
        .sheet(isPresented: $showCardShowScanner) {
            cardShowScannerModal
                .frame(minWidth: 780, idealWidth: 920, minHeight: 680, idealHeight: 820)
        }
        #endif
    }

    private func openAddedCard(_ id: String) {
        selectedDetail = CardDetailContext(initialCardId: id, cardIds: [id])
    }

    private var cardShowScannerModal: some View {
        NavigationStack {
            CardShowScannerView(
                engine: store.visionEngine,
                onSelectOwnedCard: { card in
                    showCardShowScanner = false
                    let ids = store.keptCards.map(\.cardId)
                    selectedDetail = CardDetailContext(
                        initialCardId: card.cardId,
                        cardIds: ids.contains(card.cardId) ? ids : [card.cardId]
                    )
                }
            )
            .navigationTitle("Card Show Mode")
            #if os(iOS)
            .navigationBarTitleDisplayMode(.inline)
            .toolbarColorScheme(.dark, for: .navigationBar)
            .toolbarBackground(.visible, for: .navigationBar)
            .toolbarBackground(Color.black.opacity(0.75), for: .navigationBar)
            #endif
            .toolbar {
                ToolbarItem(placement: .confirmationAction) {
                    Button("Done") {
                        showCardShowScanner = false
                    }
                    .keyboardShortcut(.escape, modifiers: [])
                }
            }
        }
    }

    // MARK: - macOS Sidebar Layout

    #if os(macOS)
    private var macOSLayout: some View {
        NavigationSplitView {
            List(selection: Binding(
                get: { store.selectedTab },
                set: { if let t = $0 { store.selectedTab = t } }
            )) {
                Section("Library") {
                    ForEach(AppTab.allCases) { tab in
                        let selected = store.selectedTab == tab
                        let secondary = selected ? Color.white : AppColors.muted
                        HStack(spacing: 8) {
                            Image(systemName: tab.systemImage)
                                .foregroundStyle(secondary)
                                .frame(width: 20)
                            Text(tab.title)
                                .fontWeight(selected ? .semibold : .regular)
                                .foregroundStyle(selected ? Color.white : AppColors.ink)
                            Spacer()
                            let count = badgeCount(for: tab)
                            if count > 0 {
                                Text(count.formatted()).font(.fine.monospacedDigit()).foregroundStyle(secondary)
                            }
                        }
                        .contentShape(Rectangle())
                        .listRowBackground(
                            RoundedRectangle(cornerRadius: 9, style: .continuous)
                                .fill(selected ? AppColors.accentFill : Color.clear)
                                .padding(.horizontal, 10)
                        )
                        .tag(tab)
                    }
                }

                Section("Grading") {
                    Button {
                        showCardShowScanner = true
                    } label: {
                        HStack(spacing: 8) {
                            Image(systemName: "viewfinder")
                                .foregroundStyle(AppColors.accent)
                                .frame(width: 20)
                            Text("Card Show Mode")
                            Spacer()
                            if store.visionIndexStats.indexedCount > 0 {
                                Text("\(store.visionIndexStats.indexedCount)")
                                    .font(.fine.monospacedDigit())
                                    .foregroundStyle(AppColors.muted)
                            }
                        }
                    }
                    .buttonStyle(.plain)

                    Button {
                        showSubmissionQueue = true
                    } label: {
                        let queue = store.submissionSummary
                        HStack(spacing: 8) {
                            Image(systemName: "checkmark.seal")
                                .foregroundStyle(AppColors.accent)
                                .frame(width: 20)
                            Text("To send to PSA")
                            Spacer()
                            Text("\(queue.cardCount)")
                                .font(.fine.monospacedDigit().weight(queue.cardCount > 0 ? .semibold : .regular))
                                .foregroundStyle(queue.cardCount > 0 ? AppColors.accent : (queue.status == .reviewRequired ? AppColors.warn : AppColors.muted))
                        }
                    }
                    .buttonStyle(.plain)
                }

                let attention = attentionLinks
                if let home = store.state.home, let inbox = home.inbox {
                    Section("Organize") {
                        organizerButton("Review inbox", "checklist", .inbox(.groups()), count: inbox.items.count)
                        organizerButton("Import history", "tray.and.arrow.down", .inbox(.history))
                        if let storage = home.storage {
                            organizerButton("Boxes & binders", "shippingbox", .storage(.boxes))
                            organizerButton("Pull list", "list.bullet", .storage(.pulls()),
                                            count: storage.pulls.filter { $0.state == "waiting" }.count)
                        }
                    }
                } else if !attention.isEmpty {
                    Section("To look at") {
                        ForEach(attention, id: \.filter) { item in
                            attentionButton(count: item.count, label: item.label, color: item.color) {
                                store.showCards(filter: item.filter)
                            }
                        }
                    }
                }
            }
            .listStyle(.sidebar)
            .foregroundStyle(AppColors.ink)
            .safeAreaInset(edge: .bottom) {
                VStack(alignment: .leading, spacing: 4) {
                    Divider()
                    HStack(spacing: 6) {
                        StatusDot(tone: store.connectionStatus.isOnline ? .good : .warn)
                        Text(store.connectionStatus.isOnline
                            ? store.libraryCountLabel
                                + (store.libraryValue.map { " \u{00b7} \(CollectorStyle.compactMoney($0))" } ?? "")
                            : server.status.description)
                            .font(.note.weight(.medium).monospacedDigit())
                            .lineLimit(1)
                    }
                    if server.backendMode == .remote {
                        Label("Server on the network", systemImage: "server.rack")
                            .font(.fine.weight(.medium))
                            .foregroundStyle(AppColors.muted)
                    } else if server.bonjourPublished {
                        Label("iPhone can connect", systemImage: "wifi")
                            .font(.fine.weight(.medium))
                            .foregroundStyle(AppColors.muted)
                    }
                }
                .padding(.horizontal, 14)
                .padding(.vertical, 10)
            }
            .navigationSplitViewColumnWidth(min: 215, ideal: 240, max: 290)
        } detail: {
            VStack(spacing: 0) {
                if !store.connectionStatus.isOnline || store.offlineCopyUnavailable {
                    offlineBanner
                }
                ActivityStripView(horizontalPadding: 16, openCard: openAddedCard)
                activeTabView
            }
            .navigationTitle(store.selectedTab.title)
            .toolbar {
                ToolbarItemGroup(placement: .primaryAction) {
                    if !store.setAsideCards.isEmpty {
                        Button {
                            store.showCards(filter: .aside)
                        } label: {
                            PillBadge(
                                text: "\(store.setAsideCards.count) to set aside",
                                tone: .alert,
                                systemImage: "tray.and.arrow.up.fill"
                            )
                        }
                        .buttonStyle(.plain)
                    }

                    Button {
                        showSubmissionQueue = true
                    } label: {
                        let queue = store.submissionSummary
                        PillBadge(
                            text: queue.cardCount > 0
                                ? "PSA queue (\(queue.cardCount))"
                                : (queue.status == .reviewRequired ? "Review PSA queue" : "PSA queue"),
                            tone: queue.cardCount > 0 ? .accent : (queue.status == .reviewRequired ? .warn : .neutral),
                            systemImage: "checkmark.seal"
                        )
                    }
                    .buttonStyle(.plain)

                    Button {
                        Task { await store.refresh() }
                    } label: {
                        Label("Refresh", systemImage: "arrow.clockwise")
                    }
                    .keyboardShortcut("r", modifiers: .command)
                }
            }
        }
    }

    private func organizerButton(_ label: String, _ symbol: String, _ page: CollectionPage,
                                 count: Int? = nil) -> some View {
        Button { libraryPage = page } label: {
            HStack(spacing: 8) {
                Image(systemName: symbol).foregroundStyle(AppColors.accent).frame(width: 20)
                Text(label)
                Spacer()
                if let count {
                    Text(count.formatted()).font(.fine.monospacedDigit()).foregroundStyle(AppColors.muted)
                }
            }.contentShape(Rectangle())
        }.buttonStyle(.plain)
    }

    private typealias AttentionLink = (filter: CardFilter, count: Int, label: String, color: Color)

    private var attentionLinks: [AttentionLink] {
        let links: [AttentionLink] = [
            (.aside, store.setAsideCards.count, "Set aside", AppColors.alert),
            (.review, store.needsLookCount, "Needs a look", AppColors.warn),
            (.undecided, store.undecidedDuplicatesCount, "Possible duplicates", AppColors.warn),
            (.worth, store.worthGradingCount, "Worth grading", AppColors.good),
            (.unread, store.unreadCount, "Not read yet", AppColors.muted)
        ]
        return links.filter { $0.count > 0 }
    }

    private func attentionButton(count: Int, label: String, color: Color, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            HStack(spacing: 8) {
                Circle().fill(color).frame(width: 8, height: 8)
                    .frame(width: 20)
                Text(label)
                Spacer()
                Text("\(count)")
                    .font(.fine.monospacedDigit())
                    .foregroundStyle(AppColors.muted)
            }
        }
        .buttonStyle(.plain)
    }
    #endif

    // MARK: - iOS TabView Layout

    #if os(iOS)
    private var iOSLayout: some View {
        TabView(selection: $store.selectedTab) {
            iosTabWrap(.home) {
                HomeView(
                    showSubmissionQueue: $showSubmissionQueue,
                    showCardShowScanner: $showCardShowScanner
                )
            }
            .tabItem { Label(AppTab.home.title, systemImage: AppTab.home.systemImage) }
            .tag(AppTab.home)

            iosTabWrap(.scan) {
                ScanView(
                    selectedDetail: $selectedDetail,
                    showCardShowScanner: $showCardShowScanner,
                    showWaitingCaptures: $showWaitingCaptures
                )
            }
            .tabItem { Label(AppTab.scan.title, systemImage: AppTab.scan.systemImage) }
            .badge(badgeCount(for: .scan))
            .tag(AppTab.scan)

            iosTabWrap(.cards) {
                CardsView(selectedDetail: $selectedDetail)
            }
            .tabItem { Label(AppTab.cards.title, systemImage: AppTab.cards.systemImage) }
            .tag(AppTab.cards)

            iosTabWrap(.sets) {
                SetsView()
            }
            .tabItem { Label(AppTab.sets.title, systemImage: AppTab.sets.systemImage) }
            .tag(AppTab.sets)

            iosTabWrap(.tools) {
                ToolsView(showConnectionSheet: $showConnectionSheet)
            }
            .tabItem { Label(AppTab.tools.title, systemImage: AppTab.tools.systemImage) }
            .tag(AppTab.tools)
        }
        .tint(AppColors.accent)
    }

    private func iosTabWrap<Content: View>(_ tab: AppTab, @ViewBuilder content: () -> Content) -> some View {
        NavigationStack {
            VStack(spacing: 0) {
                if !store.connectionStatus.isOnline || store.offlineCopyUnavailable {
                    offlineBanner
                }
                ActivityStripView(horizontalPadding: 12, openCard: openAddedCard)
                content()
            }
            .navigationTitle(tab.title)
            .navigationBarTitleDisplayMode(tab == .home ? .large : .inline)
            .toolbar {
                ToolbarItem(placement: .topBarLeading) {
                    Button {
                        showConnectionSheet = true
                    } label: {
                        HStack(spacing: 5) {
                            StatusDot(tone: store.connectionStatus.isOnline ? .good : .warn)
                            Text(store.connectionStatus.isOnline ? "Connected" : "Offline")
                                .font(.item.weight(.semibold))
                                .foregroundStyle(.primary)
                        }
                        .padding(.horizontal, 2)
                    }
                    .tint(.primary)
                    .accessibilityLabel(store.connectionStatus.isOnline ? "Connected to the server" : "Offline")
                }
                ToolbarItemGroup(placement: .topBarTrailing) {
                    let queue = store.submissionSummary
                    Button {
                        showSubmissionQueue = true
                    } label: {
                        HStack(spacing: 4) {
                            Image(systemName: queue.cardCount > 0 ? "checkmark.seal.fill" : "checkmark.seal")
                            if queue.cardCount > 0 {
                                Text("\(queue.cardCount)")
                                    .font(.fine.weight(.bold).monospacedDigit())
                            }
                        }
                        .foregroundStyle(queue.cardCount > 0 ? AppColors.accent : (queue.status == .reviewRequired ? AppColors.warn : .primary))
                    }
                    .tint(queue.cardCount > 0 ? AppColors.accent : (queue.status == .reviewRequired ? AppColors.warn : .primary))
                    .accessibilityLabel("PSA submission queue")

                    Button {
                        Task { await store.refresh() }
                    } label: {
                        Image(systemName: "arrow.clockwise")
                            .foregroundStyle(.primary)
                    }
                    .tint(.primary)
                    .accessibilityLabel("Refresh the library")
                }
            }
        }
    }
    #endif

    // MARK: - Shared Content

    @ViewBuilder
    private var activeTabView: some View {
        switch store.selectedTab {
        case .home:
            HomeView(
                showSubmissionQueue: $showSubmissionQueue,
                showCardShowScanner: $showCardShowScanner
            )
        case .scan:
            ScanView(
                selectedDetail: $selectedDetail,
                showCardShowScanner: $showCardShowScanner,
                showWaitingCaptures: $showWaitingCaptures
            )
        case .cards:
            CardsView(selectedDetail: $selectedDetail)
        case .sets:
            SetsView()
        case .tools:
            ToolsView(showConnectionSheet: $showConnectionSheet)
        }
    }

    private var offlineBanner: some View {
        HStack(spacing: 8) {
            Image(systemName: store.offlineCopyUnavailable ? "exclamationmark.triangle" : "wifi.slash")
                .foregroundStyle(AppColors.warn)
            VStack(alignment: .leading, spacing: 1) {
                if store.offlineCopyUnavailable {
                    Text(store.connectionStatus.isOnline ? "Offline copy unavailable" : "Offline · Saved copy unavailable")
                        .font(.note.weight(.semibold))
                    Text(store.offlineCopyAdvice).font(.fine).fixedSize(horizontal: false, vertical: true)
                } else {
                    Text(store.connectionStatus == .connecting ? "Connecting to your library…"
                        : (store.lastSyncedAt == nil ? "Connect to load your library" : "Offline · Showing your saved library"))
                        .font(.note.weight(.semibold))
                }
                if let synced = store.lastSyncedAt, !store.offlineCopyUnavailable {
                    Text("Fetched \(synced.formatted(date: .abbreviated, time: .shortened))")
                        .font(.fine)
                        .foregroundStyle(AppColors.muted)
                }
                if !store.waitingCaptures.isEmpty {
                    let captures = store.waitingCaptures.count
                    let cards = store.waitingCardCount
                    Button {
                        showWaitingCaptures = true
                    } label: {
                        Text("\(captures) \(captures == 1 ? "capture" : "captures") (\(cards) \(cards == 1 ? "card" : "cards")) waiting to upload")
                            .font(.fine.weight(.semibold))
                            .foregroundStyle(AppColors.warn)
                    }
                    .buttonStyle(.plain)
                }
            }
            Spacer()
            #if os(iOS)
            Button("Connect") { showConnectionSheet = true }
                .buttonStyle(.tonal)
                .controlSize(.mini)
            #else
            Button("Server settings") { store.selectedTab = .tools }
                .buttonStyle(.tonal)
                .controlSize(.mini)
            Button("Retry") { Task { await server.ensureRunning(store: store); await store.refresh() } }
                .buttonStyle(.tonal)
                .controlSize(.mini)
            #endif
        }
        .padding(.horizontal, 16)
        .padding(.vertical, 8)
        .background(AppColors.warnSoft)
        .background(AppColors.pageBackground)
    }

    private func badgeCount(for tab: AppTab) -> Int {
        switch tab {
        case .home: 0
        case .scan: store.waitingCardCount + store.state.failedScans.count
        case .cards: store.libraryCardCount
        case .sets: 0
        case .tools: 0
        }
    }
}
