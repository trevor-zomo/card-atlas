import CardGradingKit
import SwiftUI

struct RootNavigationView: View {
    @EnvironmentObject private var store: AppStore
    #if os(macOS)
    @EnvironmentObject private var server: LocalServerManager
    #endif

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

            if let toast = store.toastMessage {
                Text(toast)
                    .font(.reading.weight(.semibold))
                    .foregroundStyle(AppColors.pageBackground)
                    .padding(.horizontal, 16)
                    .padding(.vertical, 10)
                    .background(AppColors.ink, in: RoundedRectangle(cornerRadius: 12, style: .continuous))
                    .shadow(color: .black.opacity(0.22), radius: 18, y: 8)
                    #if os(iOS)
                    .padding(.bottom, 92)
                    #else
                    .padding(.bottom, 22)
                    #endif
                    .transition(.move(edge: .bottom).combined(with: .opacity))
            }
        }
        .animation(.easeInOut(duration: 0.2), value: store.toastMessage)
        .tint(AppColors.accent)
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
                },
                onUploadNewCard: { front, back in
                    // the capture is kept on the device first, and goes to the server when it can take it
                    let trimmed = store.scanBatch.trimmingCharacters(in: .whitespacesAndNewlines)
                    return await store.keepCapture(
                        batch: trimmed.isEmpty ? "card-show" : trimmed,
                        cards: [CapturedCard(front: front, back: back)],
                        singleSided: back == nil,
                        secondLook: false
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
                        Label(tab.title, systemImage: tab.systemImage)
                            .tag(tab)
                            .badge(badgeCount(for: tab))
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
                        HStack(spacing: 8) {
                            Image(systemName: "checkmark.seal")
                                .foregroundStyle(AppColors.accent)
                                .frame(width: 20)
                            Text("To send to PSA")
                            Spacer()
                            Text("\(store.submissionCount)")
                                .font(.fine.monospacedDigit().weight(store.submissionCount > 0 ? .semibold : .regular))
                                .foregroundStyle(store.submissionCount > 0 ? AppColors.accent : AppColors.muted)
                        }
                    }
                    .buttonStyle(.plain)
                }

                Section("To look at") {
                    if !store.setAsideCards.isEmpty {
                        attentionButton(
                            count: store.setAsideCards.count,
                            label: "Set aside",
                            color: AppColors.alert
                        ) { store.selectedTab = .scan }
                    }
                    if store.needsLookCount > 0 {
                        attentionButton(
                            count: store.needsLookCount,
                            label: "Needs a look",
                            color: AppColors.warn
                        ) { store.showCards(filter: .review) }
                    }
                    if store.undecidedDuplicatesCount > 0 {
                        attentionButton(
                            count: store.undecidedDuplicatesCount,
                            label: "Possible duplicates",
                            color: AppColors.warn
                        ) { store.showCards(filter: .undecided) }
                    }
                    if store.worthGradingCount > 0 {
                        attentionButton(
                            count: store.worthGradingCount,
                            label: "Worth grading",
                            color: AppColors.good
                        ) { store.showCards(filter: .worth) }
                    }
                    if store.unreadCount > 0 {
                        attentionButton(
                            count: store.unreadCount,
                            label: "Not read yet",
                            color: AppColors.muted
                        ) { store.showCards(filter: .unread) }
                    }
                }
            }
            .listStyle(.sidebar)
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
                if !store.connectionStatus.isOnline {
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
                            store.selectedTab = .scan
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
                        PillBadge(
                            text: store.submissionCount > 0
                                ? "PSA queue (\(store.submissionCount))"
                                : "PSA queue",
                            tone: store.submissionCount > 0 ? .accent : .neutral,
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
            .badge(store.setAsideCards.count)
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
                if !store.connectionStatus.isOnline {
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
                    Button {
                        showSubmissionQueue = true
                    } label: {
                        HStack(spacing: 4) {
                            Image(systemName: store.submissionCount > 0 ? "checkmark.seal.fill" : "checkmark.seal")
                            if store.submissionCount > 0 {
                                Text("\(store.submissionCount)")
                                    .font(.fine.weight(.bold).monospacedDigit())
                            }
                        }
                        .foregroundStyle(store.submissionCount > 0 ? AppColors.accent : .primary)
                    }
                    .tint(store.submissionCount > 0 ? AppColors.accent : .primary)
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
            Image(systemName: "wifi.slash")
                .foregroundStyle(AppColors.warn)
            VStack(alignment: .leading, spacing: 1) {
                Text(store.connectionStatus == .connecting ? "Connecting to your library…"
                    : (store.lastSyncedAt == nil ? "Connect to load your library" : "Offline · Showing your saved library"))
                    .font(.note.weight(.semibold))
                if let synced = store.lastSyncedAt {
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
        case .scan: store.setAsideCards.count
        case .cards: store.attentionCount
        case .sets: 0
        case .tools: 0
        }
    }
}
