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
                    .font(.callout.weight(.medium))
                    .foregroundStyle(.white)
                    .padding(.horizontal, 16)
                    .padding(.vertical, 10)
                    .background(Color.black.opacity(0.88), in: Capsule())
                    .overlay {
                        Capsule().strokeBorder(Color.white.opacity(0.16), lineWidth: 0.5)
                    }
                    .shadow(color: .black.opacity(0.28), radius: 12, y: 4)
                    #if os(iOS)
                    .padding(.bottom, 92)
                    #else
                    .padding(.bottom, 22)
                    #endif
                    .transition(.move(edge: .bottom).combined(with: .opacity))
            }
        }
        .animation(.easeInOut(duration: 0.2), value: store.toastMessage)
        .sheet(item: $selectedDetail) { ctx in
            CardDetailView(initialCardId: ctx.initialCardId, cardIds: ctx.cardIds)
                .tint(AppColors.accent)
        }
        .sheet(isPresented: $showSubmissionQueue) {
            SubmissionQueueView()
                .tint(AppColors.accent)
        }
        .sheet(isPresented: $showWaitingCaptures) {
            WaitingCapturesView()
                .tint(AppColors.accent)
        }
        #if os(iOS)
        .sheet(isPresented: $showConnectionSheet) {
            ConnectionSheet()
                .tint(AppColors.accent)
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
                    // the capture is kept on the device first, and goes to the Mac when it can take it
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

                Section("Grading Queues") {
                    Button {
                        showCardShowScanner = true
                    } label: {
                        HStack(spacing: 8) {
                            Image(systemName: "viewfinder.circle.fill")
                                .font(.caption)
                                .foregroundStyle(AppColors.gold)
                            Text("Card Show Mode")
                                .font(.callout)
                            Spacer()
                            if store.visionIndexStats.indexedCount > 0 {
                                Text("\(store.visionIndexStats.indexedCount)")
                                    .font(.caption2.monospacedDigit().weight(.bold))
                                    .foregroundStyle(AppColors.gold)
                                    .padding(.horizontal, 6)
                                    .padding(.vertical, 2)
                                    .background(AppColors.gold.opacity(0.14), in: Capsule())
                            }
                        }
                    }
                    .buttonStyle(.plain)

                    Button {
                        showSubmissionQueue = true
                    } label: {
                        HStack(spacing: 8) {
                            Image(systemName: "checkmark.seal.fill")
                                .font(.caption)
                                .foregroundStyle(AppColors.accent)
                            Text("PSA Submission")
                                .font(.callout)
                            Spacer()
                            if store.submissionCount > 0 {
                                Text("\(store.submissionCount)")
                                    .font(.caption2.monospacedDigit().weight(.bold))
                                    .foregroundStyle(AppColors.accent)
                                    .padding(.horizontal, 6)
                                    .padding(.vertical, 2)
                                    .background(AppColors.accent.opacity(0.14), in: Capsule())
                            } else {
                                Text("0")
                                    .font(.caption.monospacedDigit())
                                    .foregroundStyle(.secondary)
                            }
                        }
                    }
                    .buttonStyle(.plain)
                }

                Section("Needs Attention") {
                    if !store.setAsideCards.isEmpty {
                        attentionButton(
                            count: store.setAsideCards.count,
                            label: "Set Aside (Pull)",
                            color: AppColors.alert
                        ) { store.selectedTab = .scan }
                    }
                    if store.needsLookCount > 0 {
                        attentionButton(
                            count: store.needsLookCount,
                            label: "Needs a Look",
                            color: AppColors.warn
                        ) { store.showCards(filter: .review) }
                    }
                    if store.undecidedDuplicatesCount > 0 {
                        attentionButton(
                            count: store.undecidedDuplicatesCount,
                            label: "Possible Duplicates",
                            color: AppColors.warn
                        ) { store.showCards(filter: .undecided) }
                    }
                    if store.worthGradingCount > 0 {
                        attentionButton(
                            count: store.worthGradingCount,
                            label: "Worth Grading",
                            color: AppColors.accent
                        ) { store.showCards(filter: .worth) }
                    }
                    if store.unreadCount > 0 {
                        attentionButton(
                            count: store.unreadCount,
                            label: "Unread Cards",
                            color: .secondary
                        ) { store.showCards(filter: .unread) }
                    }
                }
            }
            .listStyle(.sidebar)
            .safeAreaInset(edge: .bottom) {
                VStack(alignment: .leading, spacing: 4) {
                    Divider()
                    HStack(spacing: 6) {
                        Circle()
                            .fill(store.connectionStatus.isOnline ? AppColors.accent : AppColors.warn)
                            .frame(width: 8, height: 8)
                        Text(store.connectionStatus.isOnline
                            ? "\(store.libraryCardCount.formatted()) cards"
                                + (store.libraryValue.map { " \u{00b7} \(CollectorStyle.compactMoney($0))" } ?? "")
                            : server.status.description)
                            .font(.system(.caption, design: .rounded).weight(.medium).monospacedDigit())
                            .lineLimit(1)
                    }
                    if server.backendMode == .remote {
                        Label("NAS Backend", systemImage: "server.rack")
                            .font(.caption2.weight(.medium))
                            .foregroundStyle(store.connectionStatus.isOnline ? AppColors.accent : .secondary)
                    } else if server.bonjourPublished {
                        Label("iPhone Wi-Fi Ready", systemImage: "wifi")
                            .font(.caption2.weight(.medium))
                            .foregroundStyle(AppColors.accent)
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
                if store.shouldShowJobBanner {
                    JobBannerView()
                        .padding(.horizontal, 16)
                        .padding(.top, 12)
                        .padding(.bottom, 4)
                        .background(AppColors.pageBackground)
                }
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
                                text: "\(store.setAsideCards.count) Set Aside",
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
                                ? "PSA Queue (\(store.submissionCount))"
                                : "PSA Queue",
                            tone: store.submissionCount > 0 ? .good : .neutral,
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
                Circle().fill(color).frame(width: 7, height: 7)
                Text(label).font(.callout)
                Spacer()
                Text("\(count)")
                    .font(.caption.monospacedDigit().weight(.semibold))
                    .foregroundStyle(.secondary)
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
                if store.shouldShowJobBanner {
                    JobBannerView()
                        .padding(.horizontal, 12)
                        .padding(.vertical, 6)
                        .background(AppColors.pageBackground)
                }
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
                            Circle()
                                .fill(store.connectionStatus.isOnline ? AppColors.accent : AppColors.warn)
                                .frame(width: 7, height: 7)
                            Text(store.connectionStatus.isOnline ? "NAS" : "Offline")
                                .font(.subheadline.weight(.semibold))
                                .foregroundStyle(.primary)
                        }
                        .padding(.horizontal, 2)
                    }
                    .tint(.primary)
                    .accessibilityLabel(store.connectionStatus.isOnline ? "Connected to Server" : "Offline mode")
                }
                ToolbarItemGroup(placement: .topBarTrailing) {
                    Button {
                        showSubmissionQueue = true
                    } label: {
                        HStack(spacing: 4) {
                            Image(systemName: store.submissionCount > 0 ? "checkmark.seal.fill" : "checkmark.seal")
                            if store.submissionCount > 0 {
                                Text("\(store.submissionCount)")
                                    .font(.caption2.weight(.bold).monospacedDigit())
                            }
                        }
                        .foregroundStyle(store.submissionCount > 0 ? AppColors.accent : .primary)
                    }
                    .tint(store.submissionCount > 0 ? AppColors.accent : .primary)
                    .accessibilityLabel("PSA Submission Queue")

                    Button {
                        Task { await store.refresh() }
                    } label: {
                        Image(systemName: "arrow.clockwise")
                            .foregroundStyle(.primary)
                    }
                    .tint(.primary)
                    .accessibilityLabel("Refresh Library")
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
                Text("Offline \u{2014} viewing cached library")
                    .font(.caption.weight(.semibold))
                if let synced = store.lastSyncedAt {
                    Text("Last synced \(synced.formatted(date: .abbreviated, time: .shortened))")
                        .font(.caption2)
                        .foregroundStyle(.secondary)
                }
                if !store.waitingCaptures.isEmpty {
                    let captures = store.waitingCaptures.count
                    let cards = store.waitingCardCount
                    Button {
                        showWaitingCaptures = true
                    } label: {
                        Text("\(captures) \(captures == 1 ? "capture" : "captures") (\(cards) \(cards == 1 ? "card" : "cards")) waiting to upload")
                            .font(.caption2.weight(.semibold))
                            .foregroundStyle(AppColors.warn)
                    }
                    .buttonStyle(.plain)
                }
            }
            Spacer()
            #if os(iOS)
            Button("Connect") { showConnectionSheet = true }
                .buttonStyle(.bordered)
                .controlSize(.mini)
            #else
            Button("Retry") { Task { await server.ensureRunning(store: store); await store.refresh() } }
                .buttonStyle(.bordered)
                .controlSize(.mini)
            #endif
        }
        .padding(.horizontal, 16)
        .padding(.vertical, 8)
        .background(AppColors.warn.opacity(0.12))
    }

    private func badgeCount(for tab: AppTab) -> Int {
        switch tab {
        case .home: 0
        case .scan: store.setAsideCards.count
        case .cards: store.needsLookCount + store.undecidedDuplicatesCount
        case .sets: 0
        case .tools: 0
        }
    }
}
