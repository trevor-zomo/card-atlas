import CardGradingKit
import SwiftUI

struct CardDetailContext: Identifiable, Equatable {
    let id = UUID()
    let initialCardId: String
    let cardIds: [String]
}

enum StageOverlayMode: String, CaseIterable, Identifiable {
    case card
    case centering

    var id: String { rawValue }

    var label: String {
        switch self {
        case .card: "Card"
        case .centering: "Centering"
        }
    }

    var systemImage: String {
        switch self {
        case .card: "rectangle.portrait"
        case .centering: "viewfinder"
        }
    }
}

struct CardDetailView: View {
    @EnvironmentObject private var store: AppStore
    @Environment(\.dismiss) private var dismiss

    @State private var currentId: String
    @State private var cardIds: [String]

    // Inspector UI state
    @State private var activeStageSide: String = "front"
    @State private var stageMode: StageOverlayMode = .card
    @State private var overlaySession = InspectOverlaySession()
    @State private var geometryReloadRevision: UInt64 = 0
    @State private var loupeSide: String = "front"
    @State private var zoomedSide: String?
    @State private var zoomedCorner: CornerPosition?
    @State private var showEditSheet: Bool = false
    @State private var pendingDeletion: (card: Card, source: String)?
    @State private var reviewPage: RescanPage?
    @State private var collectionPage: CollectionPage?
    private var isMeasuring: Bool { store.jobs.work?.kind == "preview" && store.jobs.work?.isRunning == true }
    @State private var saveLabel: String = ""
    @State private var showComparison = false
    @State private var preparingRescan: Card?
    @State private var findingTarget: FindingTarget?
    @State private var expandedGrade = false
    @State private var expandedPrices = false
    @State private var expandedCentering = false
    @State private var savingTriage = false
    @State private var savingGrade = false

    init(initialCardId: String, cardIds: [String]) {
        _currentId = State(initialValue: initialCardId)
        _cardIds = State(initialValue: cardIds.contains(initialCardId) ? cardIds : [initialCardId])
    }

    private var card: Card? {
        store.card(withId: currentId)
    }

    private var currentIndex: Int? {
        cardIds.firstIndex(of: currentId)
    }

    private var canGoPrev: Bool {
        guard let idx = currentIndex else { return false }
        return idx > 0
    }

    private var canGoNext: Bool {
        guard let idx = currentIndex else { return false }
        return idx + 1 < cardIds.count
    }

    private var hasLinkedScans: Bool {
        card?.hasLinkedScans(in: store.state.cards) ?? false
    }

    private var sharedIssue: String? {
        card.flatMap { store.sharedImageIssue(for: $0) } ?? store.sharedImageIssue(for: currentId)
    }

    private var decisionHold: String? {
        card.flatMap { store.decisionHoldReason(for: $0) } ?? store.decisionHoldReason(for: currentId)
    }

    private var geometryKey: [String] {
        [store.collectionSource, currentId, String(store.imageVersions[currentId] ?? 0),
         store.connectionStatus.isOnline ? "online" : "offline", sharedIssue ?? "", decisionHold ?? ""]
            + (card?.inspectOverlayKey(hasLinkedScans: hasLinkedScans) ?? [])
    }

    private var geometryTaskKey: [String] {
        geometryKey + [String(geometryReloadRevision)]
    }

    /// A hold can appear while the overlay or lightbox is open, before the next task runs.
    private var inspectGeometry: CardInspectGeometry? {
        guard decisionHold == nil else { return nil }
        return overlaySession.verifiedOverlay(for: card, currentKey: geometryKey)
    }

    private var overlayNotice: String? {
        guard decisionHold == nil else { return nil }
        return overlaySession.overlayNotice(for: card, currentKey: geometryKey, hasLinkedScans: hasLinkedScans)
    }

    var body: some View {
        NavigationStack { inspector }
        #if os(macOS)
        .frame(minWidth: 780, idealWidth: 980, minHeight: 690, idealHeight: 880)
        #endif
    }

    private var cardContent: some View {
        Group {
            if let card {
                ScrollViewReader { proxy in
                    ScrollView {
                        Group {
                            if let issue = store.activePositionConflictIssue(for: card) {
                                positionContent(card, issue: issue)
                            } else {
                                reviewContent(card, proxy: proxy)
                            }
                        }
                        .frame(maxWidth: 980)
                        .frame(maxWidth: .infinity)
                        .padding(16)
                    }
                    .onChange(of: currentId) { _, _ in proxy.scrollTo("identity", anchor: .top) }
                }
                .background(AppColors.pageBackground)
            } else {
                ContentUnavailableView("Card not found", systemImage: "rectangle.slash")
            }
        }
    }

    private var cardWithToolbar: some View {
        cardContent
            .navigationTitle(card.map(CardLogic.displayTitle) ?? "Card")
            #if os(iOS)
            .navigationBarTitleDisplayMode(.inline)
            #endif
            .toolbar {
                ToolbarItemGroup(placement: .navigation) {
                    Button {
                        step(-1)
                    } label: {
                        Image(systemName: "chevron.left")
                    }
                    .disabled(!canGoPrev)
                    .accessibilityLabel("Previous card")
                    .keyboardShortcut(.leftArrow, modifiers: [])

                    Button {
                        step(1)
                    } label: {
                        Image(systemName: "chevron.right")
                    }
                    .disabled(!canGoNext)
                    .accessibilityLabel("Next card")
                    .keyboardShortcut(.rightArrow, modifiers: [])
                }

                ToolbarItemGroup(placement: .automatic) {
                    if !saveLabel.isEmpty {
                        Text(saveLabel)
                            .font(.note.weight(.medium))
                            .foregroundStyle(AppColors.muted)
                    } else if let idx = currentIndex, cardIds.count > 1 {
                        Text("\(idx + 1) / \(cardIds.count)")
                            .font(.fine.monospacedDigit())
                            .foregroundStyle(AppColors.muted)
                            .lineLimit(1)
                            .fixedSize()
                    }

                    if let card, store.positionConflictIssue(for: card) == nil {
                        Button {
                            showEditSheet = true
                        } label: {
                            Label("Edit details", systemImage: "slider.horizontal.3")
                        }
                        .disabled(!store.connectionStatus.isOnline)

                        Menu {
                            if card.location != nil && !CardLogic.isRescan(card) {
                                Button("Find this card", systemImage: "shippingbox") {
                                    collectionPage = .storage(.card(card.id))
                                }
                            }
                            if store.state.recentActivity != nil {
                                Button("Card history", systemImage: "clock.arrow.circlepath") {
                                    collectionPage = .history(cardID: card.cardId)
                                }
                            }
                            if store.state.scanRepairs != nil && card.canRepairScans {
                                Button("Repair scans", systemImage: "viewfinder") {
                                    collectionPage = .repairs(cardID: card.cardId)
                                }
                            }
                            if store.canTransformScan(card), let version = card.editVersion, !version.isEmpty {
                                if !card.frontFile.isEmpty {
                                    Section("Front") {
                                        Button("Turn the front 90\u{00b0} left") {
                                            rotateScan(card.cardId, version: version, side: "front", degrees: 270)
                                        }
                                        Button("Turn the front 90\u{00b0} right") {
                                            rotateScan(card.cardId, version: version, side: "front", degrees: 90)
                                        }
                                        Button("Turn the front upside down") {
                                            rotateScan(card.cardId, version: version, side: "front", degrees: 180)
                                        }
                                    }
                                }
                                if !card.backFile.isEmpty {
                                    Section("Back") {
                                        Button("Turn the back 90\u{00b0} left") {
                                            rotateScan(card.cardId, version: version, side: "back", degrees: 270)
                                        }
                                        Button("Turn the back 90\u{00b0} right") {
                                            rotateScan(card.cardId, version: version, side: "back", degrees: 90)
                                        }
                                        Button("Turn the back upside down") {
                                            rotateScan(card.cardId, version: version, side: "back", degrees: 180)
                                        }
                                    }
                                }
                                if !card.frontFile.isEmpty && !card.backFile.isEmpty {
                                    Divider()
                                    Button("Swap front and back") {
                                        swapScans(card.cardId, version: version)
                                    }
                                }
                            }
                            Divider()
                            Button {
                                measureCard(card.cardId)
                            } label: {
                                Label(isMeasuring ? "Measuring\u{2026}" : "Preview measurements", systemImage: "ruler")
                            }
                            .disabled(isMeasuring || !store.canMeasureCard(card))

                            if card.readBy != "hand" && store.sharedImageIssue(for: card) == nil
                                && card.gradeReview?.action != "verify" && store.pendingReadIssue(for: card.cardId) == nil {
                                let readingCard = store.deviceReadingCardIds.contains(card.cardId)
                                Button {
                                    Task { _ = await store.readCardOnDevice(card.cardId) }
                                } label: {
                                    Label(
                                        readingCard ? "Reading on \(store.deviceReaderName)\u{2026}" : "Read on this \(store.deviceReaderName)",
                                        systemImage: "text.viewfinder"
                                    )
                                }
                                .disabled(readingCard)
                            }

                            Divider()
                            Button(role: .destructive) {
                                pendingDeletion = (card, store.collectionSource)
                            } label: {
                                Label("Delete the card", systemImage: "trash")
                            }
                        } label: {
                            Label("More", systemImage: "ellipsis.circle")
                        }
                        .disabled(!store.connectionStatus.isOnline)
                    }
                }

                ToolbarItem(placement: .confirmationAction) {
                    Button("Done") { dismiss() }
                        .keyboardShortcut(.escape, modifiers: [])
                }
            }
    }

    private var observedCard: some View {
        cardWithToolbar
            .task(id: geometryTaskKey) {
                await loadGeometry()
            }
            .onChange(of: geometryKey) { _, nextKey in geometryDidChange(nextKey) }
            .onChange(of: store.collectionSource) { _, _ in dismiss() }
            .onChange(of: currentId) { _, _ in resetInspector() }
            .onChange(of: store.state.cards) { _, _ in cardsDidChange() }
    }

    private var inspector: some View {
        observedCard
            .overlay(alignment: .bottom) { LibraryToast().padding(.bottom, 12) }
            .sheet(item: $collectionPage, onDismiss: reloadGeometry) { $0 }
            .sheet(isPresented: $showEditSheet) {
                if let card {
                    EditCardDetailsSheet(card: card)
                }
            }
            .sheet(isPresented: $showComparison) {
                if let card { CompareCardsSheet(card: card) }
            }
            .sheet(item: $reviewPage, onDismiss: reloadGeometry) { route in
                RescanCenterView(initial: route) { dismiss() }
            }
            .sheet(item: $findingTarget) { target in
                if let card, card.cardId == target.cardID {
                    ScanFindingsView(card: card, initialSide: target.side, category: target.category)
                }
            }
            .confirmationDialog("Prepare a second scan?", isPresented: Binding(
                get: { preparingRescan != nil }, set: { if !$0 { preparingRescan = nil } }
            ), titleVisibility: .visible, presenting: preparingRescan) { copy in
                Button("Set up in Add cards") {
                    guard !store.isScanLaneBusy else {
                        store.showToast("Wait for the current scan to finish before preparing a rescan.")
                        return
                    }
                    store.prepareRescan(for: copy)
                    if store.preparedRescanID == copy.cardId { dismiss() }
                }
                Button("Cancel", role: .cancel) {}
            } message: { copy in
                Text("Find \(copy.rescanTitle) · \(copy.physicalLocation). Include both sides of this card only. Use photos or files for valuable or protected cards.")
            }
            .sheet(item: Binding(
                get: { zoomedSide.map { ZoomTarget(side: $0) } },
                set: { zoomedSide = $0?.side }
            )) { target in
                if let card {
                    ZoomableImageSheet(
                        relativePath: imagePath(for: target.side, card: card),
                        title: "\(CardLogic.displayTitle(card)) \u{2014} \(target.side.capitalized)",
                        version: store.imageVersions[card.cardId] ?? 0,
                        geometry: target.side == "front" ? inspectGeometry : nil,
                        initialShowOverlay: target.side == "front" && stageMode == .centering
                    )
                }
            }
            .sheet(item: Binding(
                get: { zoomedCorner.map { CornerZoomTarget(corner: $0) } },
                set: { zoomedCorner = $0?.corner }
            )) { target in
                if let card {
                    CornerZoomSheet(
                        cardId: card.cardId,
                        title: "\(CardLogic.displayTitle(card)) \u{2014} \(loupeSide.capitalized) \(target.corner.label)",
                        side: loupeSide,
                        corner: target.corner,
                        version: store.imageVersions[card.cardId] ?? 0
                    )
                }
            }
            .confirmationDialog(
                store.state.recentActivity == nil ? "Delete this card and its scanned images?" :
                    "Delete this card? You can restore it in Activity.",
                isPresented: Binding(get: { pendingDeletion != nil }, set: { if !$0 { pendingDeletion = nil } }),
                titleVisibility: .visible, presenting: pendingDeletion
            ) { choice in
                Button("Delete the card", role: .destructive) {
                    Task { await performDelete(choice.card, source: choice.source) }
                }
                Button("Cancel", role: .cancel) {}
            } message: { choice in
                Text("\(CardLogic.displayTitle(choice.card)) · \(choice.card.cardId)")
            }
    }

    private func geometryDidChange(_ nextKey: [String]) {
        overlaySession.invalidate(for: nextKey)
        guard stageMode == .centering else { return }
        if card?.currentCentering == nil || sharedIssue != nil {
            stageMode = .card
        }
    }

    private func resetInspector() {
        overlaySession.invalidate()
        pendingDeletion = nil
        activeStageSide = "front"
        stageMode = .card
        loupeSide = "front"
        saveLabel = ""
        expandedGrade = false
        expandedPrices = false
        expandedCentering = false
        findingTarget = nil
        preparingRescan = nil
    }

    private func cardsDidChange() {
        if store.card(withId: currentId) == nil {
            dismiss()
        } else if store.positionConflictIssue(for: currentId) != nil {
            pendingDeletion = nil
            preparingRescan = nil
            showEditSheet = false
            showComparison = false
        } else if let target = preparingRescan, !store.canPrepareRescan(target) {
            preparingRescan = nil
        }
    }

    private enum Destination: Hashable { case image, explanation, prices, centering, owner }

    private func reveal(_ destination: Destination, proxy: ScrollViewProxy) {
        switch destination {
        case .explanation: expandedGrade = true
        case .prices: expandedPrices = true
        case .centering: expandedCentering = true
        default: break
        }
        Task { @MainActor in
            await Task.yield()
            proxy.scrollTo(destination, anchor: .top)
        }
    }

    private func imagePath(for side: String, card: Card) -> String {
        switch side {
        case "original front": return "original/\(card.cardId)/front"
        case "original back": return "original/\(card.cardId)/back"
        case "front": return card.frontFile
        default: return card.backFile
        }
    }

    private func inspect(_ category: FindingCategory) {
        let side = card?.rimSide(for: category) ?? (category == .all ? activeStageSide : "front")
        inspect(category, preferred: side)
    }

    private func inspect(_ category: FindingCategory, preferred: String) {
        guard let card, !card.isProtected else { return }
        let side = card.frontFile.isEmpty ? "back" : card.backFile.isEmpty ? "front" : preferred
        findingTarget = FindingTarget(cardID: card.cardId, side: side, category: category)
    }

    private func showCentering(proxy: ScrollViewProxy) {
        if inspectGeometry?.canProjectGuides == true {
            activeStageSide = "front"
            stageMode = .centering
            reveal(.image, proxy: proxy)
        } else { reveal(.centering, proxy: proxy) }
    }

    private func performGradeAction(_ action: GradeAction) {
        guard let card else { return }
        switch action {
        case .verify:
            guard card.canRepairScans else { return }
            collectionPage = .repairs(cardID: card.cardId)
        case .measure: measureCard(card.cardId)
        case .rescan:
            guard store.canPrepareRescan(card) else {
                if let reason = store.rescanBlockReason(for: card) { store.showToast(reason) }
                return
            }
            preparingRescan = card
        case .inspect: inspect(.all)
        }
    }

    private func positionContent(_ card: Card, issue: String) -> some View {
        let targetID = store.activePositionConflictTargetID(for: card) ?? card.id
        let plan = card.positionReview ?? store.card(withId: targetID)?.positionReview
        return VStack(alignment: .leading, spacing: 14) {
            cardHeaderStrip(card).id("identity")
            NoticeBanner(text: issue, tone: .warn)
            Text("Grading and edits are paused. Review this group in Tools › Rescan Center › Matches.")
                .font(.reading)
            if let plan, plan.complete {
                if plan.members.contains(card.id) {
                    Text(plan.counted.contains(card.id) ? "Counted separately · \(card.id)" :
                            "Unassigned · \(card.id) is excluded from totals").font(.heading)
                }
                Button("Review feeder positions") { reviewPage = .pair(targetID) }.buttonStyle(.primary)
            }
            CatalogPair(card: card, height: 290)
            FlowLayout(spacing: 8) {
                if card.isProtected {
                    Label("Protected", systemImage: "shield").font(.item)
                } else {
                    Button("Mark protected") { saveField("protection", "manual", version: card.editVersion) }
                        .disabled(!store.connectionStatus.isOnline || savingGrade || card.editVersion?.isEmpty != false)
                }
                if !card.frontOriginal.isEmpty { Button("Original front") { zoomedSide = "original front" } }
                if !card.backOriginal.isEmpty { Button("Original back") { zoomedSide = "original back" } }
                if store.state.recentActivity != nil {
                    Button("Card history") { collectionPage = .history(cardID: card.id) }
                }
            }.buttonStyle(.tonal)
            metadataFooter(card)
        }
    }

    private func reviewContent(_ card: Card, proxy: ScrollViewProxy) -> some View {
        let holdReason = store.decisionHoldReason(for: card)
        let bannerIssue = store.sharedImageIssue(for: card)
            ?? store.activeGradingConflictIssue(for: card)
            ?? (store.hasVerifyHold(for: card) && card.gradeReview?.action != "verify" ? holdReason : nil)
        return VStack(alignment: .leading, spacing: 14) {
            cardHeaderStrip(card).id("identity")
            copyActions(card)
            if let bannerIssue {
                NoticeBanner(text: FeederReview.displayAdvice(bannerIssue), tone: .warn)
            }
            #if os(macOS)
            HStack(alignment: .top, spacing: 14) {
                VStack(spacing: 14) {
                    imageStage(card)
                    triageAndActionsBar(card)
                }.frame(maxWidth: .infinity)
                VStack(spacing: 14) {
                    overview(card, proxy: proxy)
                    ownGrade(card)
                }.frame(maxWidth: .infinity)
            }
            #else
            imageStage(card)
            overview(card, proxy: proxy)
            triageAndActionsBar(card)
            ownGrade(card)
            #endif
            noticesAndWorkflowBanners(card)
            if !card.isProtected && (!card.frontFile.isEmpty || !card.backFile.isEmpty) {
                CardCornerLoupeSectionView(card: card, loupeSide: $loupeSide, onZoomCorner: {
                    if card.frontFile.isEmpty { loupeSide = "back" }
                    zoomedCorner = $0
                })
            }
            SectionCard(padding: 16, spacing: 14) {
                if !card.isProtected {
                    DisclosureGroup("Grade evidence and confidence", isExpanded: $expandedGrade) {
                        if let review = card.gradeReview {
                            CardGradeReviewSection(card: card, review: review, isMeasuring: isMeasuring, inspect: { factor in
                                if factor.area == "centering" {
                                    showCentering(proxy: proxy)
                                } else {
                                    inspect(factor.category, preferred: factor.side.isEmpty ? activeStageSide : factor.side)
                                }
                            }, perform: performGradeAction)
                        }
                        if !card.aiGradingPaused && holdReason == nil && (!store.macReaderOnly || card.hasAIGrade) {
                            CardAIGradeSectionView(card: card)
                        }
                    }.id(Destination.explanation)
                    Divider()
                }
                DisclosureGroup("All prices and grading fees", isExpanded: $expandedPrices) {
                    CardValueLadderSectionView(card: card)
                    Button("Edit prices") { showEditSheet = true }
                        .buttonStyle(.tonal).disabled(!store.connectionStatus.isOnline)
                }.id(Destination.prices)
                if !card.isProtected {
                    Divider()
                    DisclosureGroup("Centering measurements", isExpanded: $expandedCentering) {
                        if card.hasCutFlag {
                            Text("Centering is paused because the visible frame may include another card.").font(.note)
                        } else if let holdReason {
                            Text(FeederReview.displayAdvice(holdReason)).font(.note).foregroundStyle(AppColors.muted)
                        } else {
                            CardCenteringSectionView(card: card, inspectGeometry: inspectGeometry, isMeasuring: isMeasuring,
                                                     onMeasure: { measureCard(card.cardId) })
                        }
                    }.id(Destination.centering)
                }
            }
            .font(.item.weight(.medium))
            metadataFooter(card)
        }
    }

    private func ownGrade(_ card: Card) -> some View {
        CardQuickGradeSectionView(card: card) { saveField("own_grade", $0, version: card.editVersion) }
            .id(Destination.owner)
            .disabled(savingGrade)
    }

    private func imageStage(_ card: Card) -> some View {
        Group {
            if card.frontFile.isEmpty && card.backFile.isEmpty {
                ContentUnavailableView("No scan available", systemImage: "photo")
                    .frame(minHeight: 150)
            } else {
                CardImageStageView(card: card, inspectGeometry: inspectGeometry, overlayNotice: overlayNotice,
                                   activeStageSide: $activeStageSide,
                                   stageMode: $stageMode, onZoomSide: { zoomedSide = $0 }, onFindings: { inspect(.all) })
            }
        }.id(Destination.image)
    }

    private func overview(_ card: Card, proxy: ScrollViewProxy) -> some View {
        VStack(spacing: 14) {
            CardReviewOverview(card: card, explain: { reveal(.explanation, proxy: proxy) },
                               showPrices: { reveal(.prices, proxy: proxy) },
                               setCut: { saveField("miscut", $0, version: card.editVersion) }, savingCut: savingGrade)
            if !card.isProtected {
                ConditionOverview(card: card, isMeasuring: isMeasuring, perform: performGradeAction,
                    explain: { reveal(.explanation, proxy: proxy) }, centering: { showCentering(proxy: proxy) },
                    inspect: inspect, ownGrade: { reveal(.owner, proxy: proxy) })
            } else {
                SectionCard(padding: 16, spacing: 10) {
                    Label("Automatic grading paused", systemImage: "shield").font(.item.weight(.semibold))
                    Text("Plastic can hide wear or add glare. You can still identify the card and check its prices.")
                        .font(.note).foregroundStyle(AppColors.muted).fixedSize(horizontal: false, vertical: true)
                    FlowLayout(spacing: 8) {
                        if let item = store.reviewableIdentity(for: card.id) {
                            Button("Review identity") {
                                guard store.reviewableIdentity(for: card.id) == item else { return }
                                collectionPage = .identity(kind: item.status == .later ? "later" : nil, cardID: card.id)
                            }
                            .disabled(!store.connectionStatus.isOnline)
                        }
                        if !card.frontOriginal.isEmpty {
                            Button("Original front") { zoomedSide = "original front" }
                        }
                        if !card.backOriginal.isEmpty {
                            Button("Original back") { zoomedSide = "original back" }
                        }
                        if store.gradeAction(for: card, expanded: false) == .verify {
                            Button("Verify both faces") { performGradeAction(.verify) }
                        }
                        Button("Edit protection") { showEditSheet = true }
                            .disabled(!store.connectionStatus.isOnline)
                    }.buttonStyle(.tonal)
                }
            }
        }
    }

    // MARK: - Header Strip

    @ViewBuilder private func copyActions(_ card: Card) -> some View {
        let linked = store.state.cards.last { $0.duplicate == "rescan" && $0.sameAs == card.cardId }
        if card.pendingMatch || card.duplicate == "rescan" || card.copyCount > 1 || linked != nil {
            FlowLayout(spacing: 8) {
                if card.pendingMatch {
                    Button("Check match") { reviewPage = .pair(card.cardId) }.buttonStyle(.primary)
                } else if card.duplicate == "rescan" {
                    Button("Compare rescans") { reviewPage = .pair(card.cardId) }.buttonStyle(.tonal)
                } else {
                    if card.copyCount > 1 {
                        Button("Compare \(card.copyCount) copies") { reviewPage = .copies(card.cardId) }.buttonStyle(.tonal)
                    }
                    if let linked {
                        Button("Compare rescans") { reviewPage = .pair(linked.cardId) }.buttonStyle(.tonal)
                    }
                }
            }
        }
    }

    private func cardHeaderStrip(_ card: Card) -> some View {
        let triage = CardLogic.triageStatus(of: card)
        let meta = [
            CardLogic.displaySubtitle(card),
            card.team.isEmpty ? nil : CardLogic.nice(card.team),
            card.playerPosition.isEmpty ? nil : card.playerPosition,
            card.batch.isEmpty ? nil : card.batch,
            card.copyLabel.isEmpty ? nil : card.copyLabel,
            CardLogic.placeText(card).isEmpty ? nil : CardLogic.placeText(card)
        ].compactMap { $0 }.joined(separator: " \u{00b7} ")

        return HStack(alignment: .top, spacing: 12) {
            VStack(alignment: .leading, spacing: 4) {
                Text(card.player.isEmpty ? "Unidentified card" : CardLogic.displayTitle(card))
                    .font(.title2.weight(.bold))
                    .foregroundStyle(AppColors.ink)
                if !meta.isEmpty {
                    Text(meta)
                        .font(.item)
                        .foregroundStyle(AppColors.muted)
                }
            }

            Spacer(minLength: 8)

            if triage != .none {
                PillBadge(text: triage == .submit ? "PSA queue" : triage.shortLabel,
                          tone: .accent, systemImage: triage.systemImage, compact: true)
            }
        }
    }

    // MARK: - One-Tap Triage Bar

    private func triageAndActionsBar(_ card: Card) -> some View {
        let currentTriage = CardLogic.triageStatus(of: card)
        let statuses: [TriageStatus] = [.evaluate, .submit, .pass]
        let submitIssue = store.triageBlockReason(cards: [card], status: .submit)

        return SectionCard(padding: 12, spacing: 8) {
            Text("Grading decision").font(.heading)
            HStack(spacing: 8) {
                ForEach(Array(statuses.enumerated()), id: \.offset) { _, status in
                    let isSelected = (currentTriage == status)
                    let next: TriageStatus = isSelected ? .none : status
                    let blocked = next == .submit && submitIssue != nil
                    Button {
                        savingTriage = true
                        saveLabel = "Saving…"
                        Task {
                            await store.setTriage(cards: [card], status: next)
                            savingTriage = false
                            if currentId == card.cardId {
                                saveLabel = store.card(withId: card.cardId)?.triage == next.rawValue ? "Saved" : "Not saved"
                            }
                        }
                    } label: {
                        VStack(spacing: 4) {
                            Image(systemName: status.systemImage)
                                .font(.item.weight(.semibold))
                            Text(status == .submit ? "PSA queue" : status.shortLabel)
                                .font(.fine.weight(.semibold))
                                .lineLimit(1)
                                .minimumScaleFactor(0.85)
                        }
                        .frame(maxWidth: .infinity)
                        .padding(.vertical, 9)
                        .padding(.horizontal, 4)
                        .background(
                            isSelected ? AppColors.accentFill : AppColors.chipBackground,
                            in: RoundedRectangle(cornerRadius: 12, style: .continuous)
                        )
                        .foregroundStyle(isSelected ? Color.white : AppColors.ink)
                        .contentShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
                    }
                    .buttonStyle(.plain)
                    .accessibilityAddTraits(isSelected ? .isSelected : [])
                    .disabled(!store.connectionStatus.isOnline || savingTriage || blocked)
                }
            }
            if let submitIssue {
                Text(currentTriage == .submit
                     ? "This card is on hold. Tap PSA queue to remove it before exporting."
                     : submitIssue)
                    .font(.note)
                    .foregroundStyle(AppColors.warn)
                    .fixedSize(horizontal: false, vertical: true)
            }
            HStack(spacing: 8) {
                Button { showComparison = true } label: { Text("Compare cards").frame(maxWidth: .infinity) }
                    .disabled(store.state.cards.count < 2)
                Button { preparingRescan = card } label: { Text("Prepare rescan").frame(maxWidth: .infinity) }
                    .disabled(!store.canPrepareRescan(card) || store.isScanLaneBusy)
            }
            .buttonStyle(.tonal).controlSize(.small)
            if store.state.home?.gradingCenter != nil, !card.isProtected, !CardLogic.isRescan(card),
               !store.isOwnershipOrPairHeld(for: card) {
                OrganizerLink(symbol: "checkmark.seal", title: "Grading center",
                              subtitle: "Inspect this copy and compare grades after costs") {
                    collectionPage = .grading(card.id)
                }
            }
            if let location = card.location, !CardLogic.isRescan(card) {
                OrganizerLink(symbol: "shippingbox", title: "Find this card", subtitle: location.title) {
                    collectionPage = .storage(.card(card.id))
                }
            }
            if store.state.recentActivity != nil {
                HStack(spacing: 8) {
                    Button { collectionPage = .history(cardID: card.cardId) } label: {
                        Text("Card history").frame(maxWidth: .infinity)
                    }
                    if store.state.scanRepairs != nil && card.canRepairScans {
                        Button { collectionPage = .repairs(cardID: card.cardId) } label: {
                            Text("Repair scans").frame(maxWidth: .infinity)
                        }
                    }
                }.buttonStyle(.tonal).controlSize(.small)
            }
            Text("The PSA queue is a shortlist. Adding a card here doesn’t submit it to PSA.")
                .font(.note).foregroundStyle(AppColors.muted)
                .fixedSize(horizontal: false, vertical: true)
        }
    }

    // MARK: - Workflow & Review Notices

    @ViewBuilder
    private func noticesAndWorkflowBanners(_ card: Card) -> some View {
        let hasSetAside = !card.setAside.isEmpty
        let hasDup = !card.sameAs.isEmpty
        let hasIdentify = !card.identifyNote.isEmpty
        let hasUnsavedPair = store.hasUnsavedPairReview(for: card.cardId)
        let macOutcome = card.pendingMatch
            ? store.visibleDirectedMacReadOutcome(scanID: card.cardId, originalID: card.rescanTargetID)
            : nil
        let macBlocking = macOutcome.map { $0.needsReconciliation || $0.kind == .running } == true
        let cardPendingRead = store.pendingReadIssue(for: card.cardId)
        let pendingRead = (hasUnsavedPair || macBlocking) ? nil : cardPendingRead
        let isUnread = card.unread && store.connectionStatus.isOnline && store.sharedImageIssue(for: card) == nil
            && card.gradeReview?.action != "verify" && cardPendingRead == nil
        let hasScanReview = card.status == "needs_review" && !card.note.isEmpty
        let hasPriceNote = !card.priceNote.isEmpty
        let alertText = CardLogic.watchedAlert(card)

        let hasCloserLook = !card.closerLook.isEmpty

        if hasUnsavedPair || macOutcome != nil || pendingRead != nil || hasSetAside || hasDup || hasIdentify
            || isUnread || hasScanReview || hasPriceNote || !alertText.isEmpty || hasCloserLook {
            VStack(alignment: .leading, spacing: 8) {
                if let macOutcome {
                    if macOutcome.kind == .running {
                        HStack(spacing: 8) {
                            ProgressView().controlSize(.small)
                            Text(macOutcome.message).font(.note).foregroundStyle(AppColors.muted)
                            if let job = macOutcome.job, job.isRunning && job.cancellable {
                                Spacer()
                                Button("Stop") {
                                    Task { await store.cancelJob(in: .work, matching: job) }
                                }.buttonStyle(.tonal)
                            }
                        }
                    } else {
                        VStack(alignment: .leading, spacing: 8) {
                            NoticeBanner(text: macOutcome.message, tone: macOutcome.kind == .failed ? .alert : .warn)
                            if !macOutcome.detail.isEmpty {
                                Text(macOutcome.detail).font(.note).foregroundStyle(AppColors.muted)
                            }
                            if macOutcome.needsReconciliation {
                                Button("Check Jobs & refresh") {
                                    Task { _ = await store.reconcileMacRescanRead(target: macOutcome.target) }
                                }
                                .buttonStyle(.tonal)
                                .disabled(store.isReadingOnDevice)
                            }
                        }
                    }
                }
                if hasUnsavedPair {
                    VStack(alignment: .leading, spacing: 8) {
                        NoticeBanner(text: "Pair review not saved for \(card.cardId). Refresh and check both scans before continuing.", tone: .warn)
                        FlowLayout(spacing: 8) {
                            Button("Refresh") { Task { await store.refresh() } }
                                .buttonStyle(.tonal)
                                .disabled(!store.connectionStatus.isOnline || store.deviceReadingCardIds.contains(card.cardId))
                            Button("Retry review from saved images") {
                                Task { await store.retryPairReview(card.cardId) }
                            }
                            .buttonStyle(.tonal)
                            .disabled(!store.connectionStatus.isOnline || store.isReadingOnDevice
                                      || store.isWorkLaneBusy || store.deviceReadingCardIds.contains(card.cardId))
                        }
                    }
                } else if let pendingRead {
                    NoticeBanner(text: pendingRead, tone: .warn)
                }
                if isUnread {
                    let readingCard = store.deviceReadingCardIds.contains(card.cardId)
                    HStack(spacing: 10) {
                        Image(systemName: "text.viewfinder")
                            .foregroundStyle(AppColors.accent)
                        Text("Not read yet.")
                            .font(.reading)
                        Spacer()
                        Button(readingCard ? "Reading\u{2026}" : "Read on \(store.deviceReaderName)") {
                            Task { _ = await store.readCardOnDevice(card.cardId) }
                        }
                        .buttonStyle(.tonal)
                        .controlSize(.small)
                        .disabled(readingCard)
                    }
                    .padding(.horizontal, 14)
                    .padding(.vertical, 10)
                    .background(AppColors.accentSoft, in: RoundedRectangle(cornerRadius: 12, style: .continuous))
                }
                if !alertText.isEmpty {
                    NoticeBanner(text: "Watchlist: \(alertText)", tone: .alert, systemImage: "bell.badge.fill")
                }
                if hasCloserLook {
                    NoticeBanner(text: "Closer look: \(card.closerLook)", tone: .warn, systemImage: "scope")
                }

                if hasSetAside {
                    let place = CardLogic.placeText(card)
                    let prefix = card.keptApart == "yes" ? "Kept apart: " : "Set aside\(place.isEmpty ? "" : " (\(place))"): "
                    HStack(spacing: 10) {
                        Image(systemName: card.keptApart == "yes" ? "checkmark.circle.fill" : "tray.and.arrow.up.fill")
                            .foregroundStyle(card.keptApart == "yes" ? AppColors.good : AppColors.alert)
                        Text(prefix + card.setAside)
                            .font(.reading)
                        Spacer()
                        Button(card.keptApart == "yes" ? "Undo" : "Mark pulled") {
                            Task { await store.setKeptApart(cards: [card], value: card.keptApart == "yes" ? "" : "yes") }
                        }
                        .buttonStyle(.tonal)
                        .controlSize(.small)
                        .disabled(!store.connectionStatus.isOnline)
                    }
                    .padding(.horizontal, 14)
                    .padding(.vertical, 10)
                    .background(
                        card.keptApart == "yes" ? AppColors.goodSoft : AppColors.alertSoft,
                        in: RoundedRectangle(cornerRadius: 12, style: .continuous)
                    )
                }

                if hasDup {
                    duplicateNotice(card)
                }

                if hasIdentify {
                    NoticeBanner(text: "Reading: \(card.identifyNote)", tone: .warn)
                }
                if hasScanReview {
                    NoticeBanner(text: "Scan note: \(card.note)", tone: .warn)
                }
                if hasPriceNote {
                    NoticeBanner(text: "Pricing: \(card.priceNote)", tone: .neutral)
                }
            }
        }
    }

    private func duplicateNotice(_ card: Card) -> some View {
        DuplicateNotice(card: card, open: { openRelated(card.sameAs) },
                        review: { reviewPage = .pair(card.id) })
            .id([store.collectionSource, card.id])
    }

    // MARK: - Metadata Footer

    private func metadataFooter(_ card: Card) -> some View {
        let copies = card.cardCode.isEmpty ? 0 : store.keptCards.filter { $0.cardCode == card.cardCode }.count
        let date = store.stackDate(card)
        let parts = [
            card.cardId,
            card.cardCode.isEmpty ? nil : card.cardCode,
            card.batch.isEmpty ? nil : card.batch,
            copies > 1 ? "\(copies) copies" : nil,
            card.cardSize.isEmpty || card.cardSize == "standard" ? nil : "\(card.cardSize) size",
            date.isEmpty ? nil : "scanned \(date)",
            card.dpi.isEmpty ? nil : "\(card.dpi) dpi",
            card.readBy.isEmpty ? nil : "read by \(card.readBy)",
        ].compactMap { $0 }

        return Text(parts.joined(separator: " \u{00b7} "))
            .font(.fine)
            .foregroundStyle(AppColors.muted)
            .textSelection(.enabled)
            .padding(.horizontal, 4)
    }

    // MARK: - Actions

    private func measureCard(_ cardId: String) {
        guard !isMeasuring, let current = card, current.cardId == cardId, store.canMeasureCard(current) else { return }
        if current.pendingMatch { reviewPage = .pair(cardId); return }
        reviewPage = .preview(.card(cardId))
    }

    private func loadGeometry() async {
        let key = geometryKey
        let canInspect = decisionHold == nil
            && card?.canInspectFrontOverlay(hasLinkedScans: hasLinkedScans) == true
            && store.connectionStatus.isOnline
        if (card?.currentCentering == nil || decisionHold != nil) && stageMode == .centering {
            stageMode = .card
        }
        guard let request = overlaySession.beginLoad(cardID: currentId, key: key, canInspect: canInspect) else {
            if stageMode == .centering { stageMode = .card }
            return
        }
        let geometry = await store.loadInspectGeometry(cardId: request.cardID)
        guard !Task.isCancelled else { return }
        if case .unavailable = overlaySession.finish(request, geometry: geometry, currentKey: geometryKey, card: card),
           stageMode == .centering {
            stageMode = .card
        }
    }

    private func reloadGeometry() {
        overlaySession.invalidate(for: geometryKey)
        if (sharedIssue != nil
            || card?.currentCentering == nil
            || card?.canInspectFrontOverlay(hasLinkedScans: hasLinkedScans) != true
            || !store.connectionStatus.isOnline),
           stageMode == .centering {
            stageMode = .card
        }
        geometryReloadRevision &+= 1
    }

    private func rotateScan(_ cardId: String, version: String, side: String, degrees: Int) {
        guard let current = card, current.cardId == cardId, current.editVersion == version,
              store.canTransformScan(current) else { return }
        let source = store.collectionSource
        if side == "front" {
            overlaySession.invalidate(for: geometryKey)
            if stageMode == .centering { stageMode = .card }
        }
        Task {
            guard source == store.collectionSource else { return }
            await store.rotateCard(cardId, side: side, degrees: degrees, version: version)
            if side == "front" && currentId == cardId { reloadGeometry() }
        }
    }

    private func swapScans(_ cardId: String, version: String) {
        guard let current = card, current.cardId == cardId, current.editVersion == version,
              store.canTransformScan(current) else { return }
        let source = store.collectionSource
        overlaySession.invalidate(for: geometryKey)
        if stageMode == .centering { stageMode = .card }
        Task {
            guard source == store.collectionSource else { return }
            await store.swapCard(cardId, version: version)
            if currentId == cardId { reloadGeometry() }
        }
    }

    private func saveField(_ field: String, _ newValue: String, version: String? = nil) {
        guard !savingGrade else { return }
        let displayed = card
        let effectiveVersion = version ?? displayed?.editVersion
        let changes = [field: newValue]
        if let issue = store.cardEditBlockReason(for: currentId, changes: changes, displayedCard: displayed) {
            store.showToast(issue)
            saveLabel = "Not saved"
            return
        }
        savingGrade = true
        let id = currentId
        saveLabel = "Saving…"
        Task {
            let ok = await store.updateCard(id, changes: changes, version: effectiveVersion)
            savingGrade = false
            if currentId == id {
                saveLabel = ok ? "Saved" : "Not saved"
            }
        }
    }

    private func step(_ delta: Int) {
        guard let idx = currentIndex else { return }
        let target = idx + delta
        guard cardIds.indices.contains(target) else { return }
        currentId = cardIds[target]
    }

    private func openRelated(_ relatedId: String) {
        if !cardIds.contains(relatedId) {
            cardIds.append(relatedId)
        }
        currentId = relatedId
    }

    private func performDelete(_ confirmed: Card, source: String) async {
        let id = confirmed.cardId
        guard id == currentId else { return }
        let idx = currentIndex ?? 0
        let remaining = cardIds.filter { $0 != id }
        guard await store.deleteCard(confirmed, source: source), source == store.collectionSource else { return }
        cardIds = remaining
        if remaining.indices.contains(idx) {
            currentId = remaining[idx]
        } else if let last = remaining.last {
            currentId = last
        } else {
            dismiss()
        }
    }
}

private struct DuplicateNotice: View {
    @EnvironmentObject private var store: AppStore
    @StateObject private var save = CollectionSave()
    let card: Card
    let open, review: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            FlowLayout(spacing: 8) {
                Label(title, systemImage: "doc.on.doc.fill").font(.reading)
                    .foregroundStyle(card.duplicate.isEmpty ? AppColors.warn : AppColors.ink)
                Button("Open earlier card", action: open).buttonStyle(.tonal).controlSize(.small)
                if card.pendingMatch {
                    Button("Check match", action: review).buttonStyle(.primary)
                } else if save.receipt == nil, card.duplicate == "copy" || card.duplicate == "rescan" {
                    Button("Undo decision", action: undo)
                        .buttonStyle(.tonal).controlSize(.small)
                        .disabled(!store.connectionStatus.isOnline || save.busy || card.editVersion?.isEmpty != false)
                }
            }
            if CardLogic.isUndecidedDuplicate(card), store.positionConflictIssue(for: card) == nil,
               store.positionConflictIssue(for: card.sameAs) == nil {
                if let earlier = store.card(withId: card.sameAs) {
                    InboxComparison(earlier: earlier, scan: card) { approval in
                        save.decideCopy(card, earlier: earlier, in: store, approval: approval)
                    }.disabled(save.busy)
                    Button("Separate copy") {
                        save.decideCopy(card, earlier: earlier, in: store, approval: nil)
                    }.buttonStyle(.tonal)
                        .disabled(save.busy || !store.connectionStatus.isOnline
                                  || store.pendingReadIssue(for: card.id) != nil
                                  || store.pendingReadIssue(for: earlier.id) != nil)
                } else {
                    Text("Reload the earlier card before deciding.").font(.reading)
                }
            }
            CollectionFeedback(save: save)
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 10)
        .background(
            card.duplicate.isEmpty ? AppColors.warnSoft : AppColors.raisedBackground,
            in: RoundedRectangle(cornerRadius: 12, style: .continuous)
        )
    }

    private var title: String {
        switch card.duplicate {
        case "rescan": "Rescan of \(card.sameAs) (hidden from library)"
        case "copy": "Another copy of \(card.sameAs)"
        default: "Possible duplicate of \(card.sameAs)"
        }
    }

    private func undo() {
        save.perform(store) { client in
            guard store.isCurrent(client), store.card(withId: card.id) == card,
                  let version = card.editVersion, !version.isEmpty else {
                throw APIError.httpError(409, "Refresh this card before undoing its copy decision.")
            }
            _ = try await client.updateCard(card.id, changes: ["duplicate": ""], version: version)
            return ("Copy decision undone.", nil)
        }
    }
}
