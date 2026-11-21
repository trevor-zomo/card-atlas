import CardGradingKit
import SwiftUI

struct CardDetailContext: Identifiable, Equatable {
    let id = UUID()
    let initialCardId: String
    let cardIds: [String]
}

private enum StageOverlayMode: String, CaseIterable, Identifiable {
    case card
    case centering
    case heatmap
    case relief

    var id: String { rawValue }

    var label: String {
        switch self {
        case .card: "Card"
        case .centering: "Centring"
        case .heatmap: "Surface Heatmap"
        case .relief: "Raking Relief"
        }
    }

    var systemImage: String {
        switch self {
        case .card: "rectangle.portrait"
        case .centering: "viewfinder"
        case .heatmap: "flame"
        case .relief: "square.3.layers.3d.top.filled"
        }
    }
}

private struct ZoomDataTarget: Identifiable {
    let id = UUID()
    let title: String
    let data: Data
}

struct CardDetailView: View {
    @EnvironmentObject private var store: AppStore
    @Environment(\.dismiss) private var dismiss

    @State private var currentId: String
    @State private var cardIds: [String]

    // Inspector UI state
    @State private var activeStageSide: String = "front"
    @State private var stageMode: StageOverlayMode = .card
    @State private var inspectGeometry: CardInspectGeometry?
    @State private var loupeSide: String = "front"
    @State private var zoomedSide: String?
    @State private var zoomedDataTarget: ZoomDataTarget?
    @State private var zoomedCorner: CornerPosition?
    @State private var showEditSheet: Bool = false
    @State private var showRakingScanner: Bool = false
    @State private var confirmingDelete: Bool = false
    @State private var isMeasuring: Bool = false
    @State private var saveLabel: String = ""

    // AI Inspection, Heatmap, Relief, Duplicate Fingerprint & Similar Cards state
    @State private var aiInspection: AIInspectionResponse?
    @State private var isRunningAIInspect: Bool = false
    @State private var heatmapFrontData: Data?
    @State private var heatmapBackData: Data?
    @State private var isLoadingHeatmap: Bool = false
    @State private var reliefImageData: Data?
    @State private var isLoadingRelief: Bool = false
    @State private var latestSweep: SurfaceSweepDTO?
    @State private var duplicateVerification: DuplicateVerifyResponse?
    @State private var isVerifyingDuplicate: Bool = false
    @State private var similarMatches: [SimilarCardMatch]?
    @State private var isLoadingSimilar: Bool = false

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

    private var hasSurfaceReliefAvailable: Bool {
        (card?.hasSurfaceRelief ?? false)
            || (aiInspection?.hasSurfaceRelief ?? false)
            || reliefImageData != nil
            || latestSweep != nil
    }

    private var geometryTaskKey: String {
        "\(currentId)|\(store.imageVersions[currentId] ?? 0)|\(card?.centeringWorst ?? "")|\(store.serverURLString)"
    }

    private var aiInspectTaskKey: String {
        "\(currentId)|\(card?.aiInspectedAt ?? "")|\(card?.hasSurfaceRelief ?? false)|\(store.serverURLString)"
    }

    var body: some View {
        NavigationStack {
            Group {
                if let card {
                    ScrollView {
                        VStack(alignment: .leading, spacing: 16) {
                            cardHeaderStrip(card)
                            showcaseStage(card)
                            triageAndActionsBar(card)
                            evAndGradeOddsSection(card)
                            aiDeepInspectSection(card)
                            scarcityAndHintsSection(card)
                            noticesAndWorkflowBanners(card)
                            cornerLoupeSection(card)
                            centeringGaugesSection(card)
                            valueLadderSection(card)
                            quickGradeSection(card)
                            similarCardsSection(card)
                            metadataFooter(card)
                        }
                        .frame(maxWidth: 920)
                        .frame(maxWidth: .infinity)
                        .padding(16)
                    }
                    .background(AppColors.pageBackground)
                } else {
                    ContentUnavailableView("Card Not Found", systemImage: "rectangle.slash")
                }
            }
            .navigationTitle(card.map(CardLogic.displayTitle) ?? "Card Inspector")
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
                    .keyboardShortcut(.leftArrow, modifiers: [])

                    Button {
                        step(1)
                    } label: {
                        Image(systemName: "chevron.right")
                    }
                    .disabled(!canGoNext)
                    .keyboardShortcut(.rightArrow, modifiers: [])
                }

                ToolbarItemGroup(placement: .automatic) {
                    if !saveLabel.isEmpty {
                        Text(saveLabel)
                            .font(.caption.weight(.medium))
                            .foregroundStyle(.secondary)
                    } else if let idx = currentIndex, cardIds.count > 1 {
                        Text("\(idx + 1) / \(cardIds.count)")
                            .font(.caption.monospacedDigit())
                            .foregroundStyle(.secondary)
                    }

                    if let card {
                        Button {
                            showEditSheet = true
                        } label: {
                            Label("Edit Details", systemImage: "slider.horizontal.3")
                        }
                        .disabled(!store.connectionStatus.isOnline)

                        Menu {
                            if !card.frontFile.isEmpty {
                                Section("Rotate Front") {
                                    Button("Rotate Front 90\u{00b0} Left") {
                                        Task { await store.rotateCard(card.cardId, side: "front", degrees: 270) }
                                    }
                                    Button("Rotate Front 90\u{00b0} Right") {
                                        Task { await store.rotateCard(card.cardId, side: "front", degrees: 90) }
                                    }
                                    Button("Rotate Front 180\u{00b0}") {
                                        Task { await store.rotateCard(card.cardId, side: "front", degrees: 180) }
                                    }
                                }
                            }
                            if !card.backFile.isEmpty {
                                Section("Rotate Back") {
                                    Button("Rotate Back 90\u{00b0} Left") {
                                        Task { await store.rotateCard(card.cardId, side: "back", degrees: 270) }
                                    }
                                    Button("Rotate Back 90\u{00b0} Right") {
                                        Task { await store.rotateCard(card.cardId, side: "back", degrees: 90) }
                                    }
                                    Button("Rotate Back 180\u{00b0}") {
                                        Task { await store.rotateCard(card.cardId, side: "back", degrees: 180) }
                                    }
                                }
                            }
                            if !card.frontFile.isEmpty && !card.backFile.isEmpty {
                                Divider()
                                Button("Swap Front & Back") {
                                    Task { await store.swapCard(card.cardId) }
                                }
                            }
                            Divider()
                            Button {
                                isMeasuring = true
                                Task {
                                    await store.measureCard(card.cardId)
                                    inspectGeometry = await store.loadInspectGeometry(cardId: card.cardId)
                                    isMeasuring = false
                                }
                            } label: {
                                Label(isMeasuring ? "Measuring..." : "Re-measure Condition", systemImage: "ruler")
                            }
                            .disabled(isMeasuring)

                            Divider()
                            Button(role: .destructive) {
                                confirmingDelete = true
                            } label: {
                                Label("Delete Card", systemImage: "trash")
                            }
                        } label: {
                            Label("More Actions", systemImage: "ellipsis.circle")
                        }
                        .disabled(!store.connectionStatus.isOnline)
                    }
                }

                ToolbarItem(placement: .confirmationAction) {
                    Button("Done") { dismiss() }
                        .keyboardShortcut(.escape, modifiers: [])
                }
            }
            .task(id: geometryTaskKey) {
                inspectGeometry = await store.loadInspectGeometry(cardId: currentId)
            }
            .task(id: aiInspectTaskKey) {
                let loaded = await store.loadAIInspection(cardId: currentId)
                if !Task.isCancelled {
                    aiInspection = loaded
                    if let sweep = loaded?.surfaceSweep {
                        latestSweep = sweep
                    }
                }
            }
            .task(id: "\(currentId)|\(stageMode.rawValue)|\(store.imageVersions[currentId] ?? 0)") {
                await loadStageArtifactsIfNeeded()
            }
            .onChange(of: currentId) { _, _ in
                confirmingDelete = false
                activeStageSide = "front"
                stageMode = .card
                loupeSide = "front"
                saveLabel = ""
                aiInspection = nil
                heatmapFrontData = nil
                heatmapBackData = nil
                reliefImageData = nil
                latestSweep = nil
                duplicateVerification = nil
                similarMatches = nil
            }
            .onChange(of: store.state.cards) { _, _ in
                if store.card(withId: currentId) == nil {
                    dismiss()
                }
            }
            .sheet(isPresented: $showEditSheet) {
                if let card {
                    EditCardDetailsSheet(card: card)
                }
            }
            .sheet(isPresented: $showRakingScanner) {
                if let card {
                    let storeRef = store
                    let cardId = card.cardId
                    RakingLightScannerView(card: card) { frames in
                        let (response, reliefBytes) = try await storeRef.submitSurfaceSweep(
                            cardId: cardId,
                            frames: frames
                        )
                        let defectStrings = response.sweep.defects.map { defect in
                            defect.summary.isEmpty ? defect.displayType : defect.summary
                        }
                        await MainActor.run {
                            latestSweep = response.sweep
                            if let reliefBytes {
                                reliefImageData = reliefBytes
                            }
                            stageMode = .relief
                        }
                        return RakingLightSweepOutcome(
                            surfaceScore: response.sweep.surfaceScore,
                            glossUniformity: response.sweep.glossUniformity,
                            scratchIndex: response.sweep.scratchIndex,
                            creaseIndex: response.sweep.creaseIndex,
                            summary: response.sweep.summary,
                            defects: defectStrings,
                            reliefImageData: reliefBytes
                        )
                    }
                }
            }
            .sheet(item: Binding(
                get: { zoomedSide.map { ZoomTarget(side: $0) } },
                set: { zoomedSide = $0?.side }
            )) { target in
                if let card {
                    ZoomableImageSheet(
                        relativePath: target.side == "front" ? card.frontFile : card.backFile,
                        title: "\(CardLogic.displayTitle(card)) \u{2014} \(target.side.capitalized)",
                        version: store.imageVersions[card.cardId] ?? 0,
                        geometry: target.side == "front" ? inspectGeometry : nil,
                        initialShowOverlay: target.side == "front" && stageMode == .centering
                    )
                }
            }
            .sheet(item: $zoomedDataTarget) { target in
                ZoomableDataImageSheet(title: target.title, data: target.data)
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
                "Delete this card and its scanned images?",
                isPresented: $confirmingDelete,
                titleVisibility: .visible
            ) {
                if let card {
                    Button("Delete Card", role: .destructive) {
                        Task { await performDelete(card.cardId) }
                    }
                }
                Button("Cancel", role: .cancel) {}
            }
        }
        #if os(macOS)
        .frame(minWidth: 780, idealWidth: 920, minHeight: 720, idealHeight: 880)
        #endif
    }

    // MARK: - Header Strip

    private func cardHeaderStrip(_ card: Card) -> some View {
        let triage = CardLogic.triageStatus(of: card)
        let worth = CardLogic.worth(card)
        let meta = [
            CardLogic.displaySubtitle(card),
            card.team.isEmpty ? nil : card.team,
            card.playerPosition.isEmpty ? nil : card.playerPosition,
        ].compactMap { $0 }.joined(separator: " \u{00b7} ")

        return HStack(alignment: .top, spacing: 12) {
            VStack(alignment: .leading, spacing: 4) {
                Text(CardLogic.displayTitle(card))
                    .font(.title2.weight(.bold))
                    .foregroundStyle(.primary)
                if !meta.isEmpty {
                    Text(meta)
                        .font(.subheadline)
                        .foregroundStyle(.secondary)
                }
            }

            Spacer(minLength: 8)

            VStack(alignment: .trailing, spacing: 5) {
                if worth > 0 {
                    Text(CardLogic.formatMoney(worth))
                        .font(.system(.title3, design: .rounded).weight(.bold).monospacedDigit())
                        .foregroundStyle(.primary)
                }
                HStack(spacing: 6) {
                    if triage != .none {
                        PillBadge(
                            text: triage.shortLabel,
                            tone: CollectorStyle.triageTone(triage),
                            systemImage: triage.systemImage,
                            compact: true
                        )
                    }
                    if !card.ownGrade.isEmpty {
                        PillBadge(text: "PSA \(card.ownGrade)", tone: .good, compact: true)
                    } else if let est = CardLogic.scanEstimateLabel(card) {
                        let n = Int(card.scanGrade) ?? 0
                        PillBadge(text: est.capitalized, tone: n >= 9 ? .good : .neutral, compact: true)
                    }
                }
            }
        }
    }

    // MARK: - Card Showcase Stage

    private var availableStageModes: [StageOverlayMode] {
        if hasSurfaceReliefAvailable {
            return [.card, .centering, .heatmap, .relief]
        }
        return [.card, .centering, .heatmap]
    }

    private func showcaseStage(_ card: Card) -> some View {
        let hasBack = !card.backFile.isEmpty
        let hasMeasuredGeometry = inspectGeometry?.measured == true
            && (inspectGeometry?.width ?? 0) > 0
            && (inspectGeometry?.height ?? 0) > 0

        return VStack(spacing: 12) {
            // Stage top control strip: Mode Picker + Method Badge + iOS Side Switch
            VStack(alignment: .leading, spacing: 8) {
                HStack(spacing: 10) {
                    #if os(iOS)
                    if hasBack && stageMode != .relief {
                        Picker("Side", selection: $activeStageSide) {
                            Text("Front").tag("front")
                            Text("Back").tag("back")
                        }
                        .pickerStyle(.segmented)
                        .frame(maxWidth: 152)
                        .environment(\.colorScheme, .dark)
                    } else {
                        Text(stageMode == .relief ? "PHOTOMETRIC RELIEF" : "FRONT SCAN")
                            .font(.caption2.weight(.bold))
                            .tracking(0.8)
                            .foregroundStyle(.white.opacity(0.6))
                    }
                    #else
                    Text(stageMode == .relief
                         ? "STUDIO VIEW \u{00b7} PHOTOMETRIC RELIEF"
                         : (hasBack ? "STUDIO VIEW \u{00b7} FRONT & BACK" : "STUDIO VIEW \u{00b7} FRONT"))
                        .font(.caption2.weight(.bold))
                        .tracking(0.8)
                        .foregroundStyle(.white.opacity(0.55))
                    #endif

                    Spacer(minLength: 6)

                    if stageMode == .centering, let geom = inspectGeometry, geom.measured {
                        centeringMethodBadge(geom)
                    } else if stageMode == .heatmap {
                        FloatingGradePill(text: "Surface Anomaly Map", tone: .warn, systemImage: "flame.fill")
                    } else if stageMode == .relief {
                        FloatingGradePill(text: "Raking-Light Relief", tone: .gold, systemImage: "rays")
                    }
                }

                // Stage Overlay Mode Picker
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 6) {
                        ForEach(availableStageModes) { mode in
                            let isSelected = (stageMode == mode)
                            let isDisabled = (mode == .centering && !hasMeasuredGeometry)
                            Button {
                                withAnimation(.easeInOut(duration: 0.2)) {
                                    stageMode = mode
                                }
                            } label: {
                                HStack(spacing: 5) {
                                    Image(systemName: mode.systemImage)
                                        .font(.caption2.weight(.semibold))
                                    Text(mode.label)
                                        .font(.caption.weight(.semibold))
                                        .lineLimit(1)
                                }
                                .padding(.horizontal, 10)
                                .padding(.vertical, 6)
                                .background(
                                    isSelected
                                        ? stageModeTint(mode).opacity(0.26)
                                        : Color.white.opacity(0.08),
                                    in: Capsule()
                                )
                                .foregroundStyle(
                                    isSelected
                                        ? stageModeHighlight(mode)
                                        : (isDisabled ? Color.white.opacity(0.32) : Color.white.opacity(0.82))
                                )
                                .overlay {
                                    Capsule()
                                        .strokeBorder(
                                            isSelected
                                                ? stageModeTint(mode).opacity(0.65)
                                                : Color.white.opacity(0.12),
                                            lineWidth: 0.75
                                        )
                                }
                            }
                            .buttonStyle(.plain)
                            .disabled(isDisabled)
                            .help(isDisabled ? "Centring border geometry not measured yet" : "Switch stage view to \(mode.label)")
                        }
                    }
                }
            }

            // Stage artwork presentation
            if stageMode == .relief {
                stageBinaryImagePanel(
                    title: "\(CardLogic.displayTitle(card)) \u{2014} Raking-Light Surface Relief",
                    badgeLabel: "RAKING RELIEF",
                    data: reliefImageData,
                    isLoading: isLoadingRelief,
                    emptyIcon: "rays",
                    emptyMessage: "No raking-light relief map loaded yet.",
                    maxHeight: 390
                )
            } else if stageMode == .heatmap {
                #if os(macOS)
                HStack(alignment: .center, spacing: 16) {
                    stageBinaryImagePanel(
                        title: "\(CardLogic.displayTitle(card)) \u{2014} Front Surface Heatmap",
                        badgeLabel: "FRONT HEATMAP",
                        data: heatmapFrontData,
                        isLoading: isLoadingHeatmap && heatmapFrontData == nil,
                        emptyIcon: "flame",
                        emptyMessage: store.connectionStatus.isOnline
                            ? "Heatmap unavailable for front scan."
                            : "Connect to your Mac to generate surface heatmaps.",
                        maxHeight: 380
                    )
                    if hasBack {
                        stageBinaryImagePanel(
                            title: "\(CardLogic.displayTitle(card)) \u{2014} Back Surface Heatmap",
                            badgeLabel: "BACK HEATMAP",
                            data: heatmapBackData,
                            isLoading: isLoadingHeatmap && heatmapBackData == nil,
                            emptyIcon: "flame",
                            emptyMessage: "Heatmap unavailable for back scan.",
                            maxHeight: 380
                        )
                    }
                }
                #else
                let shownSide = hasBack ? activeStageSide : "front"
                let shownData = shownSide == "front" ? heatmapFrontData : heatmapBackData
                stageBinaryImagePanel(
                    title: "\(CardLogic.displayTitle(card)) \u{2014} \(shownSide.capitalized) Surface Heatmap",
                    badgeLabel: "\(shownSide.uppercased()) HEATMAP",
                    data: shownData,
                    isLoading: isLoadingHeatmap && shownData == nil,
                    emptyIcon: "flame",
                    emptyMessage: store.connectionStatus.isOnline
                        ? "Surface heatmap unavailable."
                        : "Connect to your Mac to generate surface heatmaps.",
                    maxHeight: 390
                )
                #endif
            } else {
                #if os(macOS)
                HStack(alignment: .center, spacing: 16) {
                    stageImagePanel(
                        card: card,
                        side: "front",
                        path: card.frontFile,
                        geometry: stageMode == .centering ? inspectGeometry : nil,
                        maxHeight: 380
                    )
                    if hasBack {
                        stageImagePanel(
                            card: card,
                            side: "back",
                            path: card.backFile,
                            geometry: nil,
                            maxHeight: 380
                        )
                    }
                }
                #else
                let shownSide = hasBack ? activeStageSide : "front"
                let shownPath = shownSide == "front" ? card.frontFile : card.backFile
                stageImagePanel(
                    card: card,
                    side: shownSide,
                    path: shownPath,
                    geometry: (shownSide == "front" && stageMode == .centering) ? inspectGeometry : nil,
                    maxHeight: 390
                )
                #endif
            }

            HStack {
                Label("Tap card to zoom full resolution", systemImage: "plus.magnifyingglass")
                    .font(.caption2)
                    .foregroundStyle(.white.opacity(0.5))
                Spacer()
                if !card.dpi.isEmpty {
                    Text("\(card.dpi) dpi")
                        .font(.caption2.monospacedDigit().weight(.medium))
                        .foregroundStyle(.white.opacity(0.55))
                }
            }
        }
        .padding(16)
        .background(
            LinearGradient(
                colors: [AppColors.stageBackground, Color(red: 0.06, green: 0.07, blue: 0.09)],
                startPoint: .top,
                endPoint: .bottom
            ),
            in: RoundedRectangle(cornerRadius: 20, style: .continuous)
        )
        .overlay {
            RoundedRectangle(cornerRadius: 20, style: .continuous)
                .strokeBorder(AppColors.stageBorder, lineWidth: 1)
        }
        .shadow(color: Color.black.opacity(0.18), radius: 16, x: 0, y: 6)
    }

    private func stageModeTint(_ mode: StageOverlayMode) -> Color {
        switch mode {
        case .card: Color.white
        case .centering: Color(red: 0.243, green: 0.812, blue: 0.604)
        case .heatmap: Color(red: 0.949, green: 0.616, blue: 0.220)
        case .relief: Color(red: 0.910, green: 0.698, blue: 0.306)
        }
    }

    private func stageModeHighlight(_ mode: StageOverlayMode) -> Color {
        switch mode {
        case .card: Color.white
        case .centering: Color(red: 0.35, green: 0.90, blue: 0.69)
        case .heatmap: Color(red: 0.98, green: 0.72, blue: 0.35)
        case .relief: Color(red: 0.96, green: 0.78, blue: 0.40)
        }
    }

    @ViewBuilder
    private func centeringMethodBadge(_ geom: CardInspectGeometry) -> some View {
        let methodLabel = geom.methodDisplayLabel ?? "Measured"
        let confSuffix = (geom.confidence > 0 && geom.confidence < 0.995)
            ? " \u{00b7} \(Int((geom.confidence * 100).rounded()))%"
            : ""
        let tone: BadgeTone = switch geom.method.lowercased() {
        case "universal_frame": .gold
        case "reference_aligned": .good
        default: .info
        }
        let icon = switch geom.method.lowercased() {
        case "universal_frame": "square.dashed"
        case "reference_aligned": "checkmark.shield"
        default: "ruler"
        }
        FloatingGradePill(text: methodLabel + confSuffix, tone: tone, systemImage: icon)
    }

    private func stageBinaryImagePanel(
        title: String,
        badgeLabel: String,
        data: Data?,
        isLoading: Bool,
        emptyIcon: String,
        emptyMessage: String,
        maxHeight: CGFloat
    ) -> some View {
        ZStack {
            if let data, let img = PlatformImage(data: data) {
                Group {
                    #if os(macOS)
                    Image(nsImage: img)
                        .resizable()
                        .aspectRatio(contentMode: .fit)
                    #else
                    Image(uiImage: img)
                        .resizable()
                        .aspectRatio(contentMode: .fit)
                    #endif
                }
                .clipShape(RoundedRectangle(cornerRadius: 8, style: .continuous))
                .shadow(color: .black.opacity(0.65), radius: 14, x: 0, y: 8)
            } else if isLoading {
                VStack(spacing: 8) {
                    ProgressView()
                        .controlSize(.regular)
                        .tint(.white.opacity(0.85))
                    Text("Loading \(badgeLabel.lowercased())\u{2026}")
                        .font(.caption)
                        .foregroundStyle(.white.opacity(0.65))
                }
            } else {
                VStack(spacing: 8) {
                    Image(systemName: emptyIcon)
                        .font(.title2)
                        .foregroundStyle(.white.opacity(0.4))
                    Text(emptyMessage)
                        .font(.caption)
                        .foregroundStyle(.white.opacity(0.62))
                        .multilineTextAlignment(.center)
                        .padding(.horizontal, 16)
                }
            }
        }
        .frame(maxWidth: .infinity)
        .frame(height: maxHeight)
        .contentShape(Rectangle())
        .onTapGesture {
            if let data {
                zoomedDataTarget = ZoomDataTarget(title: title, data: data)
            }
        }
        .overlay(alignment: .bottomLeading) {
            Text(badgeLabel)
                .font(.system(size: 9, weight: .bold))
                .tracking(0.8)
                .foregroundStyle(.white.opacity(0.75))
                .padding(.horizontal, 7)
                .padding(.vertical, 3)
                .background(Color.black.opacity(0.58), in: Capsule())
                .padding(6)
        }
    }

    private func loadStageArtifactsIfNeeded() async {
        guard let card else { return }
        switch stageMode {
        case .heatmap:
            isLoadingHeatmap = true
            defer { isLoadingHeatmap = false }
            let version = store.imageVersions[card.cardId] ?? 0
            if heatmapFrontData == nil || version > 0 {
                let data = await store.loadHeatmap(cardId: card.cardId, side: "front", forceRefresh: version > 0)
                if !Task.isCancelled { heatmapFrontData = data }
            }
            if !card.backFile.isEmpty && (heatmapBackData == nil || version > 0) {
                let backData = await store.loadHeatmap(cardId: card.cardId, side: "back", forceRefresh: version > 0)
                if !Task.isCancelled { heatmapBackData = backData }
            }
        case .relief:
            guard reliefImageData == nil else { return }
            isLoadingRelief = true
            defer { isLoadingRelief = false }
            let data = await store.loadSurfaceRelief(cardId: card.cardId)
            if !Task.isCancelled { reliefImageData = data }
        case .card, .centering:
            break
        }
    }

    private func stageImagePanel(
        card: Card,
        side: String,
        path: String,
        geometry: CardInspectGeometry?,
        maxHeight: CGFloat
    ) -> some View {
        let ratio: CGFloat? = {
            guard let g = geometry, g.measured, g.width > 0, g.height > 0 else { return nil }
            return CGFloat(g.width) / CGFloat(g.height)
        }()

        return ZStack {
            Group {
                if let ratio, let g = geometry, g.measured {
                    CachedCardImage(
                        relativePath: path,
                        width: 960,
                        version: store.imageVersions[card.cardId] ?? 0,
                        contentMode: .fit,
                        darkStage: true
                    )
                    .aspectRatio(ratio, contentMode: .fit)
                    .overlay {
                        CenteringOverlayShape(geometry: g)
                    }
                } else {
                    CachedCardImage(
                        relativePath: path,
                        width: 960,
                        version: store.imageVersions[card.cardId] ?? 0,
                        contentMode: .fit,
                        darkStage: true
                    )
                }
            }
            .clipShape(RoundedRectangle(cornerRadius: 8, style: .continuous))
            .shadow(color: .black.opacity(0.65), radius: 14, x: 0, y: 8)
        }
        .frame(maxWidth: .infinity)
        .frame(height: maxHeight)
        .contentShape(Rectangle())
        .onTapGesture {
            if !path.isEmpty { zoomedSide = side }
        }
        .overlay(alignment: .bottomLeading) {
            Text(side.uppercased())
                .font(.system(size: 9, weight: .bold))
                .tracking(0.8)
                .foregroundStyle(.white.opacity(0.75))
                .padding(.horizontal, 7)
                .padding(.vertical, 3)
                .background(Color.black.opacity(0.52), in: Capsule())
                .padding(6)
        }
    }

    // MARK: - One-Tap Triage Bar

    private func triageAndActionsBar(_ card: Card) -> some View {
        let currentTriage = CardLogic.triageStatus(of: card)
        let statuses: [TriageStatus] = [.evaluate, .rescan600, .submit, .pass]

        return SectionCard(padding: 12, spacing: 8) {
            HStack(spacing: 8) {
                ForEach(Array(statuses.enumerated()), id: \.offset) { _, status in
                    let isSelected = (currentTriage == status)
                    let color = CollectorStyle.triageColor(status)
                    let onColor = CollectorStyle.triageOnColor(status)

                    Button {
                        let next: TriageStatus = isSelected ? .none : status
                        saveLabel = "Saving..."
                        Task {
                            await store.setTriage(cards: [card], status: next)
                            saveLabel = next == .none ? "Cleared" : next.shortLabel
                        }
                    } label: {
                        VStack(spacing: 4) {
                            Image(systemName: status.systemImage)
                                .font(.subheadline.weight(.semibold))
                            Text(status.shortLabel)
                                .font(.caption2.weight(.semibold))
                                .lineLimit(1)
                                .minimumScaleFactor(0.85)
                        }
                        .frame(maxWidth: .infinity)
                        .padding(.vertical, 9)
                        .padding(.horizontal, 4)
                        .background(
                            isSelected ? color : color.opacity(0.11),
                            in: RoundedRectangle(cornerRadius: 12, style: .continuous)
                        )
                        .foregroundStyle(isSelected ? onColor : (status == .pass ? Color.primary : color))
                        .overlay {
                            RoundedRectangle(cornerRadius: 12, style: .continuous)
                                .strokeBorder(isSelected ? color : color.opacity(0.24), lineWidth: 0.75)
                        }
                    }
                    .buttonStyle(.plain)
                    .disabled(!store.connectionStatus.isOnline)
                }
            }
        }
    }

    // MARK: - Probabilistic Grade Odds & Expected Value (EV) Card

    @ViewBuilder
    private func evAndGradeOddsSection(_ card: Card) -> some View {
        let ev = aiInspection?.ev
        let probs: [String: Double] = {
            if let p = ev?.gradeProbs, !p.isEmpty { return p }
            if let p = aiInspection?.report?.gradeProbs, !p.isEmpty { return p }
            return card.gradeProbs
        }()
        let netEv = ev?.expectedNetEv ?? card.evNet
        let expVal = ev?.expectedGradedValue ?? card.evExpectedValue
        let likelyGrade = (ev?.mostLikelyGrade ?? 0) > 0 ? (ev?.mostLikelyGrade ?? 0) : card.evLikelyGrade
        let probProfit = ev?.probProfitable ?? card.evProbProfitable
        let downsideRisk = ev?.downsideRisk ?? card.evDownsideRisk
        let actionCode = (ev?.recommendedAction.isEmpty == false) ? (ev?.recommendedAction ?? "") : card.evAction
        let actionReason = (ev?.actionReason.isEmpty == false) ? (ev?.actionReason ?? "") : card.evActionReason

        let hasAnyEVData = !probs.isEmpty || netEv != nil || expVal != nil || !actionCode.isEmpty

        if hasAnyEVData {
            let evPositive = (netEv ?? 0) > 0.005
            let actionBadge = evActionPresentation(actionCode)

            SectionCard(tint: evPositive ? AppColors.accent : nil) {
                HStack(alignment: .center, spacing: 8) {
                    VStack(alignment: .leading, spacing: 2) {
                        Label("Grade Odds & Expected Value", systemImage: "chart.bar.xaxis")
                            .font(.headline)
                        Text("Calibrated PSA 6\u{2013}10 probability distribution & fee-adjusted EV")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }
                    Spacer(minLength: 6)
                    if let actionBadge {
                        PillBadge(
                            text: actionBadge.label,
                            tone: actionBadge.tone,
                            systemImage: actionBadge.icon,
                            compact: true,
                            solid: actionCode == "submit_now"
                        )
                    }
                }

                // Core EV Metric Strip — roomy 2-tier layout on iOS, 3-column on macOS
                #if os(iOS)
                VStack(spacing: 8) {
                    evMetricTile(
                        title: "Expected Net EV (after fee & raw)",
                        value: netEv.map { CollectorStyle.signedMoney($0) } ?? "\u{2014}",
                        subtitle: expVal.map { "Expected graded value \(CollectorStyle.compactMoney($0))" } ?? "No price comps yet",
                        valueColor: netEv == nil
                            ? .secondary
                            : ((netEv ?? 0) > 0.005 ? AppColors.accent : .secondary),
                        highlight: (netEv ?? 0) >= store.state.settings.minGain
                    )
                    HStack(spacing: 8) {
                        evMetricTile(
                            title: "Profitable Odds",
                            value: netEv == nil ? "\u{2014}" : "\(Int((probProfit * 100).rounded()))%",
                            subtitle: downsideRisk > 0.005
                                ? "\(Int((downsideRisk * 100).rounded()))% downside"
                                : "Beats raw sale",
                            valueColor: probProfit >= 0.65
                                ? AppColors.accent
                                : (probProfit >= 0.40 ? AppColors.gold : .secondary),
                            highlight: false
                        )

                        evMetricTile(
                            title: "Most Likely",
                            value: likelyGrade > 0 ? "PSA \(likelyGrade)" : "\u{2014}",
                            subtitle: probs[String(likelyGrade)].map { "\(Int(($0 * 100).rounded()))% probability" } ?? "Distribution",
                            valueColor: likelyGrade >= 9 ? AppColors.accent : (likelyGrade >= 8 ? AppColors.gold : .primary),
                            highlight: false
                        )
                    }
                }
                #else
                HStack(spacing: 8) {
                    evMetricTile(
                        title: "Expected Net EV",
                        value: netEv.map { CollectorStyle.signedMoney($0) } ?? "\u{2014}",
                        subtitle: expVal.map { "Est. \(CollectorStyle.compactMoney($0))" } ?? "No price comps",
                        valueColor: netEv == nil
                            ? .secondary
                            : ((netEv ?? 0) > 0.005 ? AppColors.accent : .secondary),
                        highlight: (netEv ?? 0) >= store.state.settings.minGain
                    )

                    evMetricTile(
                        title: "Profitable Odds",
                        value: netEv == nil ? "\u{2014}" : "\(Int((probProfit * 100).rounded()))%",
                        subtitle: downsideRisk > 0.005
                            ? "\(Int((downsideRisk * 100).rounded()))% downside risk"
                            : "After fee & raw",
                        valueColor: probProfit >= 0.65
                            ? AppColors.accent
                            : (probProfit >= 0.40 ? AppColors.gold : .secondary),
                        highlight: false
                    )

                    evMetricTile(
                        title: "Most Likely",
                        value: likelyGrade > 0 ? "PSA \(likelyGrade)" : "\u{2014}",
                        subtitle: probs[String(likelyGrade)].map { "\(Int(($0 * 100).rounded()))% chance" } ?? "Distribution",
                        valueColor: likelyGrade >= 9 ? AppColors.accent : (likelyGrade >= 8 ? AppColors.gold : .primary),
                        highlight: false
                    )
                }
                #endif

                // Horizontal Probability Bar Strip (PSA 6 · 7 · 8 · 9 · 10)
                if !probs.isEmpty {
                    gradeProbabilityStrip(probs: probs, likelyGrade: likelyGrade)
                }

                if !actionReason.isEmpty {
                    HStack(alignment: .top, spacing: 7) {
                        Image(systemName: "lightbulb.min")
                            .font(.caption)
                            .foregroundStyle(actionBadge?.tone.tint ?? .secondary)
                            .padding(.top, 1)
                        Text(actionReason)
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }
                }
            }
        }
    }

    private func evMetricTile(
        title: String,
        value: String,
        subtitle: String,
        valueColor: Color,
        highlight: Bool
    ) -> some View {
        VStack(alignment: .leading, spacing: 3) {
            Text(title)
                .font(.caption2.weight(.medium))
                .foregroundStyle(.secondary)
                .lineLimit(1)
            Text(value)
                .font(.system(.title3, design: .rounded).weight(.bold).monospacedDigit())
                .foregroundStyle(valueColor)
                .lineLimit(1)
                .minimumScaleFactor(0.75)
            Text(subtitle)
                .font(.system(size: 10, weight: .medium))
                .foregroundStyle(.secondary)
                .lineLimit(1)
        }
        .padding(.horizontal, 10)
        .padding(.vertical, 9)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(
            highlight ? AppColors.accent.opacity(0.11) : AppColors.chipBackground.opacity(0.75),
            in: RoundedRectangle(cornerRadius: 11, style: .continuous)
        )
        .overlay {
            RoundedRectangle(cornerRadius: 11, style: .continuous)
                .strokeBorder(highlight ? AppColors.accent.opacity(0.32) : AppColors.hairline, lineWidth: 0.75)
        }
    }

    private func gradeProbabilityStrip(probs: [String: Double], likelyGrade: Int) -> some View {
        let grades = [6, 7, 8, 9, 10]
        let weights: [(Int, Double)] = grades.map { g in (g, max(0, probs[String(g)] ?? 0)) }
        let total = max(0.0001, weights.reduce(0) { $0 + $1.1 })

        return VStack(spacing: 8) {
            GeometryReader { geo in
                HStack(spacing: 2) {
                    ForEach(weights, id: \.0) { grade, p in
                        if p > 0.001 {
                            RoundedRectangle(cornerRadius: 4, style: .continuous)
                                .fill(gradeBarColor(grade))
                                .frame(width: max(4, (geo.size.width - 8) * CGFloat(p / total)))
                        }
                    }
                }
            }
            .frame(height: 10)

            HStack(spacing: 5) {
                ForEach(weights, id: \.0) { grade, p in
                    let pct = Int((p * 100.0).rounded())
                    let isTop = (grade == likelyGrade) && pct > 0
                    VStack(spacing: 2) {
                        HStack(spacing: 3) {
                            Circle()
                                .fill(gradeBarColor(grade))
                                .frame(width: 5.5, height: 5.5)
                            Text("\(grade)")
                                .font(.system(size: 11, weight: isTop ? .bold : .semibold, design: .rounded))
                                .foregroundStyle(isTop ? .primary : .secondary)
                        }
                        Text("\(pct)%")
                            .font(.system(.caption, design: .rounded).weight(isTop ? .bold : .semibold).monospacedDigit())
                            .foregroundStyle(isTop ? gradeBarColor(grade) : .primary)
                            .lineLimit(1)
                            .minimumScaleFactor(0.8)
                    }
                    .frame(maxWidth: .infinity)
                    .padding(.vertical, 6)
                    .background(
                        isTop ? gradeBarColor(grade).opacity(0.13) : AppColors.chipBackground.opacity(0.55),
                        in: RoundedRectangle(cornerRadius: 9, style: .continuous)
                    )
                    .overlay {
                        if isTop {
                            RoundedRectangle(cornerRadius: 9, style: .continuous)
                                .strokeBorder(gradeBarColor(grade).opacity(0.35), lineWidth: 0.75)
                        }
                    }
                }
            }
        }
    }

    private func gradeBarColor(_ grade: Int) -> Color {
        switch grade {
        case 10: AppColors.accent
        case 9: Color(red: 0.25, green: 0.72, blue: 0.56)
        case 8: AppColors.gold
        case 7: AppColors.warn
        default: Color.secondary.opacity(0.75)
        }
    }

    private func evActionPresentation(_ code: String) -> (label: String, tone: BadgeTone, icon: String)? {
        switch code.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() {
        case "submit_now": return ("Submit Now", .good, "checkmark.seal.fill")
        case "ai_inspect_first": return ("AI Inspect First", .gold, "sparkles")
        case "rescan_600": return ("Rescan 600 dpi", .warn, "scope")
        case "inspect_in_hand": return ("Inspect In Hand", .info, "hand.raised.fill")
        case "sell_raw": return ("Sell Raw", .neutral, "dollarsign.circle")
        case "hold_pc": return ("Hold PC", .neutral, "archivebox")
        case "": return nil
        default: return (code.replacingOccurrences(of: "_", with: " ").capitalized, .neutral, "sparkles")
        }
    }

    // MARK: - AI Deep Inspect & Variation Verification Card

    private func aiDeepInspectSection(_ card: Card) -> some View {
        let report = aiInspection?.report
        let surface = aiInspection?.surface
        let activeSweep = latestSweep ?? aiInspection?.surfaceSweep
        let isInspected = (report != nil) || card.aiInspected
        let mode = report?.mode ?? card.aiMode
        let summaryText = (report?.overallSummary.isEmpty == false) ? (report?.overallSummary ?? "") : card.aiSummary
        let varStatus = (report?.variationStatus.isEmpty == false && report?.variationStatus != "not_applicable")
            ? (report?.variationStatus ?? "")
            : card.aiVariationStatus
        let varEvidence = (report?.variationEvidence.isEmpty == false)
            ? (report?.variationEvidence ?? "")
            : card.aiVariationEvidence
        let varLabel = report?.variationLabel ?? ""
        let varConfidence = report?.variationConfidence ?? 0
        let defects: [AIDefect] = {
            if let rDefects = report?.defects, !rDefects.isEmpty { return rDefects }
            if let sDefects = surface?.defects, !sDefects.isEmpty { return sDefects }
            return []
        }()

        let cardTint: Color? = {
            if varStatus == "confirmed_error" { return AppColors.gold }
            if mode == "vlm" { return AppColors.accent }
            return nil
        }()

        return SectionCard(tint: cardTint) {
            HStack(alignment: .center, spacing: 8) {
                VStack(alignment: .leading, spacing: 2) {
                    Label("AI Deep Inspect & Surface Lab", systemImage: "cpu.fill")
                        .font(.headline)
                    if let report, !report.model.isEmpty {
                        Text("\(report.provider.replacingOccurrences(of: "_", with: " ")) \u{00b7} \(report.model)")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                            .lineLimit(1)
                    } else {
                        Text("Multi-crop VLM defect grading, variation verification & photometric sweep")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }
                }
                Spacer(minLength: 6)
                if isInspected {
                    PillBadge(
                        text: mode == "vlm" ? "VLM Verified" : "Offline CV",
                        tone: mode == "vlm" ? .good : .info,
                        systemImage: mode == "vlm" ? "sparkles" : "waveform.path.ecg",
                        compact: true
                    )
                }
            }

            // Variation Verification Banner (Confirmed Error / Corrected Standard / Inconclusive)
            if varStatus == "confirmed_error" || varStatus == "corrected_standard" || varStatus == "inconclusive" {
                variationVerificationBanner(
                    status: varStatus,
                    label: varLabel,
                    confidence: varConfidence,
                    evidence: varEvidence
                )
            }

            // 4 Sub-Score Meters when inspected (2x2 on iOS for breathing room, 4-across on macOS)
            if let report {
                #if os(iOS)
                LazyVGrid(columns: [GridItem(.flexible(), spacing: 8), GridItem(.flexible(), spacing: 8)], spacing: 8) {
                    subScoreTile(title: "Surface", score: report.surfaceScore)
                    subScoreTile(title: "Corners", score: report.cornersScore)
                    subScoreTile(title: "Edges", score: report.edgesScore)
                    subScoreTile(title: "Eye Appeal", score: report.centeringEyeAppeal)
                }
                #else
                HStack(spacing: 8) {
                    subScoreTile(title: "Surface", score: report.surfaceScore)
                    subScoreTile(title: "Corners", score: report.cornersScore)
                    subScoreTile(title: "Edges", score: report.edgesScore)
                    subScoreTile(title: "Eye Appeal", score: report.centeringEyeAppeal)
                }
                #endif
            } else if let surface {
                HStack(spacing: 8) {
                    subScoreTile(title: "Surface CV", score: surface.surfaceScore)
                    evMetricTile(
                        title: "Surface Cap",
                        value: "PSA \(surface.surfaceGradeCap)",
                        subtitle: surface.mode.capitalized,
                        valueColor: surface.surfaceGradeCap >= 9 ? AppColors.accent : AppColors.warn,
                        highlight: false
                    )
                }
            }

            // Grader Verdict Summary
            if !summaryText.isEmpty {
                VStack(alignment: .leading, spacing: 4) {
                    Text("GRADER VERDICT")
                        .font(.caption2.weight(.bold))
                        .tracking(0.7)
                        .foregroundStyle(.secondary)
                    Text(summaryText)
                        .font(.callout)
                        .foregroundStyle(.primary)
                }
                .padding(11)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(AppColors.chipBackground.opacity(0.65), in: RoundedRectangle(cornerRadius: 11, style: .continuous))
            }

            if let fallback = report?.fallbackReason, !fallback.isEmpty, report?.mode == "offline_cv" {
                HStack(alignment: .top, spacing: 6) {
                    Image(systemName: "info.circle")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                        .padding(.top, 1)
                    Text("Offline CV pre-scan used: \(fallback)")
                        .font(.caption2)
                        .foregroundStyle(.secondary)
                }
            }

            // Defect Callouts with Severity Pills
            if !defects.isEmpty {
                VStack(alignment: .leading, spacing: 7) {
                    HStack {
                        Text("Detected Defects (\(defects.count))")
                            .font(.caption.weight(.bold))
                            .foregroundStyle(.secondary)
                        Spacer()
                        Button("View Surface Heatmap") {
                            withAnimation(.easeInOut(duration: 0.2)) {
                                stageMode = .heatmap
                            }
                        }
                        .font(.caption2.weight(.semibold))
                        .foregroundStyle(AppColors.accent)
                        .buttonStyle(.plain)
                    }

                    ForEach(defects) { defect in
                        defectCalloutRow(defect)
                    }
                }
            } else if isInspected {
                NoticeBanner(
                    text: "No major surface, corner, or edge defects flagged during AI inspection.",
                    tone: .good,
                    systemImage: "checkmark.seal.fill"
                )
            }

            // Photometric Raking-Light Sweep Telemetry (when completed)
            if let sweep = activeSweep {
                HStack(spacing: 10) {
                    ZStack {
                        RoundedRectangle(cornerRadius: 9, style: .continuous)
                            .fill(AppColors.gold.opacity(0.16))
                            .frame(width: 34, height: 34)
                        Image(systemName: "rays")
                            .font(.subheadline.weight(.semibold))
                            .foregroundStyle(AppColors.gold)
                    }
                    VStack(alignment: .leading, spacing: 2) {
                        Text("Raking-Light Relief \u{00b7} Surface \(String(format: "%.1f", sweep.surfaceScore))/10")
                            .font(.caption.weight(.bold))
                        Text("Gloss \(Int((sweep.glossUniformity * 100).rounded()))% \u{00b7} Scratch \(Int((sweep.scratchIndex * 100).rounded()))% \u{00b7} Crease \(Int((sweep.creaseIndex * 100).rounded()))%")
                            .font(.caption2.monospacedDigit())
                            .foregroundStyle(.secondary)
                    }
                    Spacer()
                    Button("View Relief") {
                        withAnimation(.easeInOut(duration: 0.2)) {
                            stageMode = .relief
                        }
                    }
                    .buttonStyle(.bordered)
                    .controlSize(.small)
                }
                .padding(10)
                .background(AppColors.gold.opacity(0.08), in: RoundedRectangle(cornerRadius: 11, style: .continuous))
                .overlay {
                    RoundedRectangle(cornerRadius: 11, style: .continuous)
                        .strokeBorder(AppColors.gold.opacity(0.24), lineWidth: 0.75)
                }
            }

            // Primary Action Buttons: Run AI Deep Inspect + Raking-Light Surface Scan
            HStack(spacing: 10) {
                Button {
                    isRunningAIInspect = true
                    let shouldForce = isInspected
                    Task {
                        let res = await store.runAIDeepInspect(cardId: card.cardId, force: shouldForce)
                        if let res {
                            aiInspection = res
                            if let sweep = res.surfaceSweep {
                                latestSweep = sweep
                            }
                        }
                        isRunningAIInspect = false
                    }
                } label: {
                    HStack(spacing: 6) {
                        if isRunningAIInspect {
                            ProgressView()
                                .controlSize(.small)
                                .tint(AppColors.onAccent)
                            Text("Inspecting\u{2026}")
                        } else {
                            Image(systemName: isInspected ? "arrow.clockwise.circle.fill" : "sparkles")
                            Text(isInspected ? "Re-Inspect" : "Run AI Deep Inspect")
                                .lineLimit(1)
                                .minimumScaleFactor(0.85)
                        }
                    }
                    .font(.subheadline.weight(.semibold))
                    .frame(maxWidth: .infinity)
                    .padding(.vertical, 10)
                    .background(
                        (isRunningAIInspect || !store.connectionStatus.isOnline)
                            ? AppColors.accent.opacity(0.40)
                            : AppColors.accent,
                        in: RoundedRectangle(cornerRadius: 11, style: .continuous)
                    )
                    .foregroundStyle(AppColors.onAccent)
                }
                .buttonStyle(.plain)
                .disabled(isRunningAIInspect || !store.connectionStatus.isOnline)

                Button {
                    showRakingScanner = true
                } label: {
                    HStack(spacing: 6) {
                        Image(systemName: "rays")
                        Text("Raking-Light Scan")
                            .lineLimit(1)
                            .minimumScaleFactor(0.85)
                    }
                    .font(.subheadline.weight(.semibold))
                    .frame(maxWidth: .infinity)
                    .padding(.vertical, 10)
                    .background(AppColors.gold.opacity(0.14), in: RoundedRectangle(cornerRadius: 11, style: .continuous))
                    .foregroundStyle(AppColors.gold)
                    .overlay {
                        RoundedRectangle(cornerRadius: 11, style: .continuous)
                            .strokeBorder(AppColors.gold.opacity(0.32), lineWidth: 0.75)
                    }
                }
                .buttonStyle(.plain)
                .disabled(!store.connectionStatus.isOnline)
            }
        }
    }

    private func variationVerificationBanner(
        status: String,
        label: String,
        confidence: Double,
        evidence: String
    ) -> some View {
        let meta: (title: String, tone: BadgeTone, icon: String) = switch status {
        case "confirmed_error":
            ("Confirmed Error", .gold, "star.circle.fill")
        case "corrected_standard":
            ("Corrected Standard", .info, "checkmark.circle.fill")
        default:
            ("Variation Inconclusive", .warn, "questionmark.circle.fill")
        }

        return HStack(alignment: .top, spacing: 10) {
            ZStack {
                RoundedRectangle(cornerRadius: 9, style: .continuous)
                    .fill(meta.tone.tint.opacity(0.18))
                    .frame(width: 34, height: 34)
                Image(systemName: meta.icon)
                    .font(.body.weight(.semibold))
                    .foregroundStyle(meta.tone.tint)
            }
            VStack(alignment: .leading, spacing: 4) {
                HStack(spacing: 6) {
                    Text(meta.title)
                        .font(.subheadline.weight(.bold))
                        .foregroundStyle(meta.tone.foreground)
                    if !label.isEmpty {
                        PillBadge(text: label, tone: meta.tone, compact: true)
                    }
                    if confidence > 0 {
                        Text("\(Int((confidence * 100).rounded()))% conf.")
                            .font(.caption2.monospacedDigit().weight(.semibold))
                            .foregroundStyle(.secondary)
                    }
                }
                if !evidence.isEmpty {
                    Text(evidence)
                        .font(.callout)
                        .foregroundStyle(.primary)
                }
            }
        }
        .padding(12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(meta.tone.tint.opacity(0.11), in: RoundedRectangle(cornerRadius: 12, style: .continuous))
        .overlay {
            RoundedRectangle(cornerRadius: 12, style: .continuous)
                .strokeBorder(meta.tone.tint.opacity(0.35), lineWidth: 1)
        }
    }

    private func subScoreTile(title: String, score: Double) -> some View {
        let clamped = max(0, min(10, score))
        let color: Color = clamped >= 8.8 ? AppColors.accent : (clamped >= 7.5 ? AppColors.gold : (clamped >= 6.0 ? AppColors.warn : AppColors.alert))

        return VStack(alignment: .leading, spacing: 5) {
            Text(title)
                .font(.caption2.weight(.medium))
                .foregroundStyle(.secondary)
                .lineLimit(1)
            Text(String(format: "%.1f", clamped))
                .font(.system(.headline, design: .rounded).weight(.bold).monospacedDigit())
                .foregroundStyle(color)
            GeometryReader { geo in
                ZStack(alignment: .leading) {
                    Capsule().fill(AppColors.hairline)
                    Capsule()
                        .fill(color)
                        .frame(width: geo.size.width * CGFloat(clamped / 10.0))
                }
            }
            .frame(height: 5)
        }
        .padding(9)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(AppColors.chipBackground.opacity(0.75), in: RoundedRectangle(cornerRadius: 10, style: .continuous))
        .overlay {
            RoundedRectangle(cornerRadius: 10, style: .continuous)
                .strokeBorder(AppColors.hairline, lineWidth: 0.75)
        }
    }

    private func defectCalloutRow(_ defect: AIDefect) -> some View {
        let sevLower = defect.severity.lowercased()
        let tone: BadgeTone = switch sevLower {
        case "major", "high", "severe": .alert
        case "moderate", "medium": .warn
        default: .info
        }
        let location = [defect.side, defect.region]
            .compactMap { ($0?.isEmpty == false) ? $0 : nil }
            .joined(separator: " \u{00b7} ")

        return HStack(alignment: .top, spacing: 8) {
            PillBadge(text: defect.severity.capitalized, tone: tone, compact: true)
            VStack(alignment: .leading, spacing: 2) {
                HStack(spacing: 6) {
                    Text(defect.displayType)
                        .font(.caption.weight(.bold))
                        .foregroundStyle(.primary)
                    if !location.isEmpty {
                        Text(location)
                            .font(.caption2.weight(.medium))
                            .foregroundStyle(.secondary)
                    }
                }
                if !defect.summary.isEmpty {
                    Text(defect.summary)
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
            }
            Spacer(minLength: 0)
        }
        .padding(.horizontal, 10)
        .padding(.vertical, 8)
        .background(tone.background.opacity(0.45), in: RoundedRectangle(cornerRadius: 10, style: .continuous))
        .overlay {
            RoundedRectangle(cornerRadius: 10, style: .continuous)
                .strokeBorder(tone.borderColor, lineWidth: 0.5)
        }
    }

    // MARK: - Scarcity Tags & Variation Hint Card

    @ViewBuilder
    private func scarcityAndHintsSection(_ card: Card) -> some View {
        let alertText = CardLogic.watchedAlert(card)
        let hasContent = !card.scarcityTags.isEmpty
            || !card.variationHint.isEmpty
            || !card.opportunityReason.isEmpty
            || !alertText.isEmpty

        if hasContent {
            SectionCard(tint: AppColors.gold) {
                HStack(alignment: .center) {
                    Label("Collector Signals & Scarcity", systemImage: "sparkles")
                        .font(.subheadline.weight(.bold))
                        .foregroundStyle(AppColors.gold)
                    Spacer()
                    if card.opportunityScore > 0 {
                        PillBadge(
                            text: "Score \(card.opportunityScore)",
                            tone: .gold,
                            systemImage: "star.fill",
                            compact: true
                        )
                    }
                }

                if !card.scarcityTags.isEmpty {
                    FlowLayout(spacing: 6) {
                        ForEach(card.scarcityTags, id: \.self) { tag in
                            PillBadge(text: tag, tone: .gold, systemImage: "sparkle")
                        }
                    }
                }

                if !card.opportunityReason.isEmpty {
                    Text(card.opportunityReason)
                        .font(.callout)
                        .foregroundStyle(.primary)
                }

                if !card.variationHint.isEmpty {
                    HStack(alignment: .top, spacing: 10) {
                        ZStack {
                            RoundedRectangle(cornerRadius: 9, style: .continuous)
                                .fill(AppColors.gold.opacity(0.18))
                                .frame(width: 32, height: 32)
                            Image(systemName: "sparkle.magnifyingglass")
                                .font(.subheadline.weight(.semibold))
                                .foregroundStyle(AppColors.gold)
                        }
                        VStack(alignment: .leading, spacing: 3) {
                            Text("VARIATION / PRINT CHECK")
                                .font(.caption2.weight(.bold))
                                .tracking(0.7)
                                .foregroundStyle(AppColors.gold)
                            Text(card.variationHint)
                                .font(.callout.weight(.medium))
                                .foregroundStyle(.primary)
                        }
                    }
                    .padding(12)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .background(AppColors.gold.opacity(0.09), in: RoundedRectangle(cornerRadius: 12, style: .continuous))
                    .overlay {
                        RoundedRectangle(cornerRadius: 12, style: .continuous)
                            .strokeBorder(AppColors.gold.opacity(0.28), lineWidth: 0.75)
                    }
                }

                if !alertText.isEmpty {
                    NoticeBanner(text: "Watchlist: \(alertText)", tone: .alert, systemImage: "bell.badge.fill")
                }
            }
        }
    }

    // MARK: - Workflow & Review Notices

    @ViewBuilder
    private func noticesAndWorkflowBanners(_ card: Card) -> some View {
        let hasSetAside = !card.setAside.isEmpty
        let hasDup = !card.sameAs.isEmpty
        let hasIdentify = !card.identifyNote.isEmpty
        let hasScanReview = card.status == "needs_review" && !card.note.isEmpty
        let hasPriceNote = !card.priceNote.isEmpty

        if hasSetAside || hasDup || hasIdentify || hasScanReview || hasPriceNote {
            VStack(alignment: .leading, spacing: 8) {
                if hasSetAside {
                    let place = CardLogic.placeText(card)
                    let prefix = card.keptApart == "yes" ? "Kept apart: " : "Set aside\(place.isEmpty ? "" : " (\(place))"): "
                    HStack(spacing: 10) {
                        Image(systemName: card.keptApart == "yes" ? "checkmark.circle.fill" : "tray.and.arrow.up.fill")
                            .foregroundStyle(card.keptApart == "yes" ? AppColors.accent : AppColors.alert)
                        Text(prefix + card.setAside)
                            .font(.callout)
                        Spacer()
                        Button(card.keptApart == "yes" ? "Undo" : "Mark Pulled") {
                            Task { await store.setKeptApart(cards: [card], value: card.keptApart == "yes" ? "" : "yes") }
                        }
                        .buttonStyle(.bordered)
                        .controlSize(.small)
                        .disabled(!store.connectionStatus.isOnline)
                    }
                    .padding(12)
                    .background(
                        (card.keptApart == "yes" ? AppColors.accent : AppColors.alert).opacity(0.10),
                        in: RoundedRectangle(cornerRadius: 12, style: .continuous)
                    )
                    .overlay {
                        RoundedRectangle(cornerRadius: 12, style: .continuous)
                            .strokeBorder((card.keptApart == "yes" ? AppColors.accent : AppColors.alert).opacity(0.24), lineWidth: 0.75)
                    }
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
        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 8) {
                Image(systemName: "doc.on.doc.fill")
                    .foregroundStyle(card.duplicate.isEmpty ? AppColors.warn : .secondary)

                if card.duplicate == "rescan" {
                    Text("Rescan of \(card.sameAs) (hidden from library)")
                        .font(.callout)
                    Spacer()
                    Button("Open") { openRelated(card.sameAs) }
                        .buttonStyle(.bordered).controlSize(.small)
                    Button("Undo") { saveField("duplicate", "") }
                        .buttonStyle(.bordered).controlSize(.small)
                        .disabled(!store.connectionStatus.isOnline)
                } else if card.duplicate == "copy" {
                    Text("Another copy of \(card.sameAs)")
                        .font(.callout)
                    Spacer()
                    Button("Open") { openRelated(card.sameAs) }
                        .buttonStyle(.bordered).controlSize(.small)
                    Button("Undo") { saveField("duplicate", "") }
                        .buttonStyle(.bordered).controlSize(.small)
                        .disabled(!store.connectionStatus.isOnline)
                } else {
                    Text("Possible duplicate of \(card.sameAs)")
                        .font(.callout)
                    Spacer()
                    Button("Open") { openRelated(card.sameAs) }
                        .buttonStyle(.bordered).controlSize(.small)
                    Button("Rescan") { saveField("duplicate", "rescan") }
                        .buttonStyle(.bordered).controlSize(.small)
                        .disabled(!store.connectionStatus.isOnline)
                    Button("Copy") { saveField("duplicate", "copy") }
                        .buttonStyle(.bordered).controlSize(.small)
                        .disabled(!store.connectionStatus.isOnline)
                }
            }

            // Physical Card Micro-Fingerprint Verification
            Divider()

            if let verification = duplicateVerification {
                let comp = verification.comparison
                let verdictMeta: (label: String, tone: BadgeTone, icon: String) = switch comp.verdict.lowercased() {
                case "same_physical_card":
                    ("Same Physical Card (Rescan)", .warn, "exclamationmark.triangle.fill")
                case "different_copy":
                    ("2nd Physical Copy", .good, "checkmark.seal.fill")
                case "different_card":
                    ("Different Card", .info, "rectangle.on.rectangle.slash")
                default:
                    ("Inconclusive", .neutral, "questionmark.circle")
                }

                VStack(alignment: .leading, spacing: 7) {
                    HStack(spacing: 8) {
                        PillBadge(
                            text: verdictMeta.label,
                            tone: verdictMeta.tone,
                            systemImage: verdictMeta.icon,
                            compact: true,
                            solid: comp.verdict == "different_copy"
                        )
                        Spacer()
                        Button("Re-Check") {
                            Task { await runDuplicateVerification(card) }
                        }
                        .font(.caption2.weight(.semibold))
                        .buttonStyle(.plain)
                        .foregroundStyle(AppColors.accent)
                        .disabled(isVerifyingDuplicate || !store.connectionStatus.isOnline)
                    }

                    FlowLayout(spacing: 6) {
                        PillBadge(
                            text: "Micro-Match \(Int((comp.microMatchScore * 100).rounded()))%",
                            tone: comp.microMatchScore >= 0.78 ? .warn : .good,
                            compact: true
                        )
                        PillBadge(
                            text: "Visual \(Int((comp.visualSimilarity * 100).rounded()))%",
                            tone: .neutral,
                            compact: true
                        )
                        PillBadge(
                            text: "\(Int((comp.confidence * 100).rounded()))% conf.",
                            tone: .info,
                            compact: true
                        )
                        if comp.inlierMatches > 0 {
                            PillBadge(
                                text: "\(comp.inlierMatches) ORB inliers",
                                tone: .neutral,
                                compact: true
                            )
                        }
                    }

                    if !comp.reason.isEmpty {
                        Text(comp.reason)
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }
                }
            } else {
                HStack(spacing: 8) {
                    Button {
                        Task { await runDuplicateVerification(card) }
                    } label: {
                        HStack(spacing: 6) {
                            if isVerifyingDuplicate {
                                ProgressView().controlSize(.mini)
                                Text("Comparing corner & border micro-fingerprints\u{2026}")
                            } else {
                                Image(systemName: "touchid")
                                Text("Verify Same Physical Card vs. 2nd Copy")
                            }
                        }
                        .font(.caption.weight(.semibold))
                    }
                    .buttonStyle(.bordered)
                    .controlSize(.small)
                    .disabled(isVerifyingDuplicate || !store.connectionStatus.isOnline)
                    Spacer()
                }
            }
        }
        .padding(12)
        .background(
            (card.duplicate.isEmpty ? AppColors.warn : Color.secondary).opacity(0.10),
            in: RoundedRectangle(cornerRadius: 12, style: .continuous)
        )
        .overlay {
            RoundedRectangle(cornerRadius: 12, style: .continuous)
                .strokeBorder((card.duplicate.isEmpty ? AppColors.warn : Color.secondary).opacity(0.22), lineWidth: 0.75)
        }
    }

    private func runDuplicateVerification(_ card: Card) async {
        isVerifyingDuplicate = true
        defer { isVerifyingDuplicate = false }
        duplicateVerification = await store.verifyPhysicalDuplicate(
            cardId: card.cardId,
            otherCardId: card.sameAs.isEmpty ? nil : card.sameAs
        )
    }

    // MARK: - 4-Corner Loupe Grid

    private func cornerLoupeSection(_ card: Card) -> some View {
        let hasBack = !card.backFile.isEmpty
        let effectiveSide = (loupeSide == "back" && hasBack) ? "back" : "front"
        let corners: [CornerPosition] = [.tl, .tr, .bl, .br]
        let version = store.imageVersions[card.cardId] ?? 0

        return SectionCard {
            HStack(alignment: .center, spacing: 10) {
                VStack(alignment: .leading, spacing: 2) {
                    Text("4-Corner Loupe")
                        .font(.headline)
                    let stats = [
                        card.cornerWear.isEmpty ? nil : "Worst corner \(card.cornerWear) mm",
                        card.borderMarks.isEmpty ? nil : "Border marks \(card.borderMarks) mm",
                    ].compactMap { $0 }.joined(separator: " \u{00b7} ")
                    Text(stats.isEmpty ? "Tap any corner to magnify" : stats)
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }

                Spacer()

                if hasBack {
                    Picker("Loupe Side", selection: $loupeSide) {
                        Text("Front").tag("front")
                        Text("Back").tag("back")
                    }
                    .pickerStyle(.segmented)
                    .frame(width: 140)
                }
            }

            LazyVGrid(
                columns: [
                    GridItem(.flexible(), spacing: 10),
                    GridItem(.flexible(), spacing: 10),
                ],
                spacing: 10
            ) {
                ForEach(Array(corners.enumerated()), id: \.offset) { _, pos in
                    Button {
                        zoomedCorner = pos
                    } label: {
                        ZStack {
                            AppColors.stageBackground
                            CachedCornerImage(
                                cardId: card.cardId,
                                side: effectiveSide,
                                corner: pos,
                                version: version,
                                contentMode: .fill
                            )
                        }
                        .aspectRatio(1.0, contentMode: .fit)
                        .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
                        .overlay {
                            RoundedRectangle(cornerRadius: 12, style: .continuous)
                                .strokeBorder(AppColors.stageBorder, lineWidth: 1)
                        }
                        .overlay(alignment: cornerLabelAlignment(pos)) {
                            Text(pos.shortLabel)
                                .font(.system(size: 10, weight: .bold, design: .rounded))
                                .foregroundStyle(.white)
                                .padding(.horizontal, 7)
                                .padding(.vertical, 3)
                                .background(Color.black.opacity(0.68), in: Capsule())
                                .overlay {
                                    Capsule().strokeBorder(Color.white.opacity(0.18), lineWidth: 0.5)
                                }
                                .padding(8)
                        }
                    }
                    .buttonStyle(.plain)
                    .help("Magnify \(pos.label)")
                }
            }
        }
    }

    private func cornerLabelAlignment(_ pos: CornerPosition) -> Alignment {
        switch pos {
        case .tl: .topLeading
        case .tr: .topTrailing
        case .bl: .bottomLeading
        case .br: .bottomTrailing
        }
    }

    // MARK: - Visual Centring Gauges

    private func centeringGaugesSection(_ card: Card) -> some View {
        let lrSplit: (Double, Double)? = {
            if let s = CardLogic.parseCenteringSplit(card.centeringLeftRight) {
                return (s.0 * 100.0, s.1 * 100.0)
            }
            if let g = inspectGeometry, g.measured {
                let first = g.leftRatio <= 1.0 ? g.leftRatio * 100.0 : g.leftRatio
                return (first, max(0, 100.0 - first))
            }
            return nil
        }()
        let tbSplit: (Double, Double)? = {
            if let s = CardLogic.parseCenteringSplit(card.centeringTopBottom) {
                return (s.0 * 100.0, s.1 * 100.0)
            }
            if let g = inspectGeometry, g.measured {
                let first = g.topRatio <= 1.0 ? g.topRatio * 100.0 : g.topRatio
                return (first, max(0, 100.0 - first))
            }
            return nil
        }()

        return SectionCard {
            HStack(alignment: .center) {
                VStack(alignment: .leading, spacing: 2) {
                    Text("Centring Gauges")
                        .font(.headline)
                    Text("PSA 10 front standard: 60/40 or better")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
                Spacer()
                HStack(spacing: 6) {
                    if let geom = inspectGeometry, geom.measured, let label = geom.methodDisplayLabel, geom.method != "classic" {
                        PillBadge(
                            text: label,
                            tone: geom.method == "universal_frame" ? .gold : .good,
                            systemImage: geom.method == "universal_frame" ? "square.dashed" : "checkmark.shield",
                            compact: true
                        )
                    }
                    if !card.centringGrade.isEmpty {
                        let g = Int(card.centringGrade) ?? 0
                        PillBadge(
                            text: "Allows PSA \(card.centringGrade)",
                            tone: g >= 10 ? .good : (g >= 9 ? .gold : .warn),
                            compact: true
                        )
                    }
                }
            }

            if lrSplit == nil && tbSplit == nil {
                HStack {
                    Text("Centring has not been measured for this card yet.")
                        .font(.callout)
                        .foregroundStyle(.secondary)
                    Spacer()
                    Button("Measure") {
                        isMeasuring = true
                        Task {
                            await store.measureCard(card.cardId)
                            inspectGeometry = await store.loadInspectGeometry(cardId: card.cardId)
                            isMeasuring = false
                        }
                    }
                    .buttonStyle(.bordered)
                    .controlSize(.small)
                    .disabled(isMeasuring || !store.connectionStatus.isOnline)
                }
            } else {
                VStack(spacing: 14) {
                    if let lr = lrSplit {
                        CenteringGaugeBar(
                            axisLabel: "Left / Right",
                            leadingTag: "L",
                            trailingTag: "R",
                            firstPercent: lr.0,
                            secondPercent: lr.1
                        )
                    }
                    if let tb = tbSplit {
                        CenteringGaugeBar(
                            axisLabel: "Top / Bottom",
                            leadingTag: "T",
                            trailingTag: "B",
                            firstPercent: tb.0,
                            secondPercent: tb.1
                        )
                    }
                }
            }

            if !card.scanGrade.isEmpty || !card.conditionNote.isEmpty {
                Divider()
                let limits = CardLogic.scanLimitsText(card)
                HStack(alignment: .top, spacing: 8) {
                    Image(systemName: "waveform.path.ecg")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                        .padding(.top, 2)
                    Text("Scan assessment: \(limits)")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
            }
        }
    }

    // MARK: - Value & ROI Ladder

    private func valueLadderSection(_ card: Card) -> some View {
        let steps = CardLogic.valueLadder(for: card, settings: store.state.settings)
        let query = [card.year, card.brand, card.cardNumber.isEmpty ? nil : "#\(card.cardNumber)", card.player]
            .compactMap { ($0?.isEmpty == false) ? $0 : nil }
            .joined(separator: " ")

        return SectionCard {
            HStack(alignment: .firstTextBaseline) {
                VStack(alignment: .leading, spacing: 2) {
                    Text("Value & ROI Ladder")
                        .font(.headline)
                    Text("Net profit after raw value + \(CardLogic.formatMoney(store.state.settings.fee)) grading fee")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
                Spacer()
            }

            if steps.isEmpty {
                Text("No pricing tiers available for this card yet. Edit Details to enter comps or run pricing from Tools.")
                    .font(.callout)
                    .foregroundStyle(.secondary)
            } else {
                VStack(spacing: 6) {
                    ForEach(steps, id: \.id) { step in
                        valueLadderRow(step)
                    }
                }
            }

            if !query.isEmpty,
               let encoded = query.addingPercentEncoding(withAllowedCharacters: .urlQueryAllowed),
               let ebayURL = URL(string: "https://www.ebay.com/sch/i.html?LH_Sold=1&LH_Complete=1&_nkw=\(encoded)"),
               let psaURL = URL(string: "https://www.psacard.com/auctionprices/search?q=\(encoded)") {
                Divider()
                HStack(spacing: 14) {
                    Link(destination: ebayURL) {
                        Label("eBay Sold Comps", systemImage: "arrow.up.right.square")
                            .font(.caption.weight(.medium))
                    }
                    Link(destination: psaURL) {
                        Label("PSA Auction Prices", systemImage: "chart.line.uptrend.xyaxis")
                            .font(.caption.weight(.medium))
                    }
                    Spacer()
                }
                .foregroundStyle(AppColors.accent)
            }

            if !card.priceProduct.isEmpty {
                Text("Source: \(card.priceProduct.replacingOccurrences(of: "price guide: ", with: ""))")
                    .font(.caption2)
                    .foregroundStyle(.secondary)
            }
        }
    }

    private func valueLadderRow(_ step: ValueLadderStep) -> some View {
        let highlightColor: Color? = {
            if step.isJudgedTarget { return AppColors.accent }
            if step.isUpsideTarget { return AppColors.gold }
            return nil
        }()

        return HStack(spacing: 10) {
            HStack(spacing: 6) {
                Text(step.label)
                    .font(.system(.subheadline, design: .rounded).weight(highlightColor != nil ? .bold : .semibold))
                    .foregroundStyle(step.isAchievableByScan || step.grade == nil ? .primary : .secondary)
                    .frame(width: 62, alignment: .leading)

                if step.isJudgedTarget {
                    PillBadge(text: "Target", tone: .good, compact: true)
                } else if step.isUpsideTarget {
                    PillBadge(text: "Upside", tone: .gold, compact: true)
                }

                if step.grade != nil && !step.isAchievableByScan {
                    PillBadge(text: "Scan cap", tone: .neutral, compact: true)
                }
            }

            Spacer(minLength: 4)

            Text(CardLogic.formatMoney(step.price))
                .font(.system(.subheadline, design: .rounded).weight(.semibold).monospacedDigit())
                .foregroundStyle(.primary)

            Group {
                if let net = step.netGain {
                    let isStrong = net >= store.state.settings.minGain
                    let isPositive = net >= 0
                    Text(CollectorStyle.signedMoney(net))
                        .font(.system(.caption, design: .rounded).weight(isStrong ? .bold : .semibold).monospacedDigit())
                        .foregroundStyle(isPositive ? AppColors.accent : AppColors.alert)
                        .padding(.horizontal, 8)
                        .padding(.vertical, 3)
                        .background(
                            (isPositive ? AppColors.accent : AppColors.alert).opacity(isStrong ? 0.16 : 0.10),
                            in: Capsule()
                        )
                        .frame(minWidth: 78, alignment: .trailing)
                } else {
                    Text("Raw")
                        .font(.caption2.weight(.medium))
                        .foregroundStyle(.secondary)
                        .frame(minWidth: 78, alignment: .trailing)
                }
            }
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 9)
        .background(
            highlightColor?.opacity(0.09) ?? AppColors.chipBackground.opacity(0.65),
            in: RoundedRectangle(cornerRadius: 11, style: .continuous)
        )
        .overlay {
            if let highlightColor {
                RoundedRectangle(cornerRadius: 11, style: .continuous)
                    .strokeBorder(highlightColor.opacity(0.28), lineWidth: 0.75)
            }
        }
    }

    // MARK: - Quick 1–10 PSA Grade Strip

    private func quickGradeSection(_ card: Card) -> some View {
        SectionCard {
            HStack {
                VStack(alignment: .leading, spacing: 2) {
                    Text("My PSA Estimate")
                        .font(.headline)
                    Text("Tap a grade 1\u{2013}10 to override the scan estimate for ROI math")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
                Spacer()
                if !card.ownGrade.isEmpty {
                    Button("Clear") {
                        saveField("own_grade", "")
                    }
                    .buttonStyle(.bordered)
                    .controlSize(.mini)
                    .disabled(!store.connectionStatus.isOnline)
                }
            }

            HStack(spacing: 5) {
                ForEach(1 ... 10, id: \.self) { g in
                    let str = String(g)
                    let active = card.ownGrade == str
                    Button {
                        saveField("own_grade", active ? "" : str)
                    } label: {
                        Text(str)
                            .font(.system(.subheadline, design: .rounded).weight(active ? .bold : .semibold).monospacedDigit())
                            .frame(maxWidth: .infinity)
                            .padding(.vertical, 8)
                            .background(
                                active ? AppColors.accent : AppColors.chipBackground,
                                in: RoundedRectangle(cornerRadius: 9, style: .continuous)
                            )
                            .foregroundStyle(active ? AppColors.onAccent : Color.primary)
                    }
                    .buttonStyle(.plain)
                    .disabled(!store.connectionStatus.isOnline)
                }
            }
        }
    }

    // MARK: - Visually Similar Cards Strip

    private func similarCardsSection(_ card: Card) -> some View {
        SectionCard {
            HStack(alignment: .center, spacing: 8) {
                VStack(alignment: .leading, spacing: 2) {
                    Label("Visually Similar Cards", systemImage: "square.grid.3x1.below.line.grid.1x2")
                        .font(.headline)
                    Text("Embedding nearest neighbors across your library (handles 180\u{00b0} flips)")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
                Spacer(minLength: 6)
                Button {
                    Task { await fetchSimilarCards(card) }
                } label: {
                    if isLoadingSimilar {
                        HStack(spacing: 5) {
                            ProgressView().controlSize(.mini)
                            Text("Searching\u{2026}")
                        }
                        .font(.caption.weight(.semibold))
                    } else {
                        Label(similarMatches == nil ? "Find Similar" : "Refresh", systemImage: "sparkle.magnifyingglass")
                            .font(.caption.weight(.semibold))
                    }
                }
                .buttonStyle(.bordered)
                .controlSize(.small)
                .disabled(isLoadingSimilar || !store.connectionStatus.isOnline)
            }

            if let matches = similarMatches {
                if matches.isEmpty {
                    Text("No visually indexed neighbors found yet. Build the Visual Search Index in Tools to enable instant similarity lookup.")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                } else {
                    ScrollView(.horizontal, showsIndicators: false) {
                        HStack(spacing: 10) {
                            ForEach(matches) { match in
                                similarCardTile(match)
                            }
                        }
                        .padding(.vertical, 2)
                    }
                }
            }
        }
    }

    private func similarCardTile(_ match: SimilarCardMatch) -> some View {
        let localCard = store.card(withId: match.cardId)
        let title = !match.player.isEmpty
            ? match.player
            : (localCard.map(CardLogic.displayTitle) ?? match.cardId)
        let subtitle: String = {
            let parts = [
                match.year.isEmpty ? localCard?.year : match.year,
                match.brand.isEmpty ? localCard?.brand : match.brand,
                (match.cardNumber.isEmpty ? localCard?.cardNumber : match.cardNumber).flatMap { $0.isEmpty ? nil : "#\($0)" },
            ].compactMap { ($0?.isEmpty == false) ? $0 : nil }
            return parts.isEmpty ? match.cardId : parts.joined(separator: " ")
        }()
        let simPct = Int((max(0, min(1, match.similarity)) * 100.0).rounded())

        return Button {
            openRelated(match.cardId)
        } label: {
            VStack(alignment: .leading, spacing: 6) {
                ZStack {
                    AppColors.stageBackground
                    if let frontFile = localCard?.frontFile, !frontFile.isEmpty {
                        CachedCardImage(
                            relativePath: frontFile,
                            width: 180,
                            version: store.imageVersions[match.cardId] ?? 0,
                            contentMode: .fit,
                            darkStage: true
                        )
                        .padding(5)
                    } else {
                        Image(systemName: "rectangle.portrait")
                            .font(.title3)
                            .foregroundStyle(.white.opacity(0.35))
                    }
                }
                .frame(width: 108, height: 140)
                .clipShape(RoundedRectangle(cornerRadius: 10, style: .continuous))
                .overlay(alignment: .topTrailing) {
                    FloatingGradePill(
                        text: "\(simPct)%",
                        tone: simPct >= 88 ? .good : (simPct >= 75 ? .gold : .info)
                    )
                    .padding(5)
                }
                .overlay(alignment: .bottomLeading) {
                    if match.rotated180 {
                        Text("180\u{00b0}")
                            .font(.system(size: 9, weight: .bold))
                            .foregroundStyle(.white)
                            .padding(.horizontal, 5)
                            .padding(.vertical, 2)
                            .background(Color.black.opacity(0.72), in: Capsule())
                            .padding(5)
                    }
                }

                VStack(alignment: .leading, spacing: 1) {
                    Text(title)
                        .font(.caption.weight(.semibold))
                        .foregroundStyle(.primary)
                        .lineLimit(1)
                    Text(subtitle)
                        .font(.caption2)
                        .foregroundStyle(.secondary)
                        .lineLimit(1)
                }
                .frame(width: 108, alignment: .leading)
            }
            .padding(6)
            .background(AppColors.chipBackground.opacity(0.55), in: RoundedRectangle(cornerRadius: 12, style: .continuous))
            .overlay {
                RoundedRectangle(cornerRadius: 12, style: .continuous)
                    .strokeBorder(AppColors.hairline, lineWidth: 0.75)
            }
        }
        .buttonStyle(.plain)
    }

    private func fetchSimilarCards(_ card: Card) async {
        isLoadingSimilar = true
        defer { isLoadingSimilar = false }
        similarMatches = await store.loadSimilarCards(cardId: card.cardId, topK: 6)
    }

    // MARK: - Metadata Footer

    private func metadataFooter(_ card: Card) -> some View {
        let copies = card.cardCode.isEmpty ? 0 : store.keptCards.filter { $0.cardCode == card.cardCode }.count
        let parts = [
            card.cardId,
            card.cardCode.isEmpty ? nil : card.cardCode,
            card.batch.isEmpty ? nil : card.batch,
            copies > 1 ? "\(copies) copies" : nil,
            card.cardSize.isEmpty || card.cardSize == "standard" ? nil : "\(card.cardSize) size",
            card.scannedAt.isEmpty ? nil : "scanned \(CardLogic.shortScannedAt(card.scannedAt))",
            card.dpi.isEmpty ? nil : "\(card.dpi) dpi",
            card.readBy.isEmpty ? nil : "read by \(card.readBy)",
        ].compactMap { $0 }

        return Text(parts.joined(separator: " \u{00b7} "))
            .font(.caption2)
            .foregroundStyle(.secondary)
            .textSelection(.enabled)
            .padding(.horizontal, 4)
    }

    // MARK: - Actions

    private func saveField(_ field: String, _ newValue: String) {
        let id = currentId
        saveLabel = "Saving..."
        Task {
            let ok = await store.updateCard(id, changes: [field: newValue])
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

    private func performDelete(_ id: String) async {
        let idx = currentIndex ?? 0
        let remaining = cardIds.filter { $0 != id }
        let ok = await store.deleteCard(id)
        guard ok else {
            confirmingDelete = false
            return
        }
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

// MARK: - Centring Border Overlay View

private struct CenteringOverlayShape: View {
    let geometry: CardInspectGeometry

    var body: some View {
        GeometryReader { proxy in
            let w = proxy.size.width
            let h = proxy.size.height
            let imgW = CGFloat(max(1, geometry.width))
            let imgH = CGFloat(max(1, geometry.height))

            let x1 = max(0, min(w, CGFloat(geometry.left) / imgW * w))
            let x2 = max(x1, min(w, CGFloat(geometry.width - geometry.right) / imgW * w))
            let y1 = max(0, min(h, CGFloat(geometry.top) / imgH * h))
            let y2 = max(y1, min(h, CGFloat(geometry.height - geometry.bottom) / imgH * h))

            let rect = CGRect(x: x1, y: y1, width: max(1, x2 - x1), height: max(1, y2 - y1))
            let lineColor = Color(red: 0.28, green: 0.90, blue: 0.67)

            ZStack {
                // Full-width & full-height subtle guide axes
                Path { path in
                    path.move(to: CGPoint(x: x1, y: 0))
                    path.addLine(to: CGPoint(x: x1, y: h))
                    path.move(to: CGPoint(x: x2, y: 0))
                    path.addLine(to: CGPoint(x: x2, y: h))
                    path.move(to: CGPoint(x: 0, y: y1))
                    path.addLine(to: CGPoint(x: w, y: y1))
                    path.move(to: CGPoint(x: 0, y: y2))
                    path.addLine(to: CGPoint(x: w, y: y2))
                }
                .stroke(lineColor.opacity(0.45), style: StrokeStyle(lineWidth: 1, dash: [4, 3]))

                // Inner artwork rectangle
                Rectangle()
                    .path(in: rect)
                    .stroke(lineColor, lineWidth: 1.75)

                // L/R and T/B ratio badge at top-center
                let lRaw = geometry.leftRatio <= 1.0 ? geometry.leftRatio * 100.0 : geometry.leftRatio
                let tRaw = geometry.topRatio <= 1.0 ? geometry.topRatio * 100.0 : geometry.topRatio
                let lPct = Int(lRaw.rounded())
                let rPct = max(0, 100 - lPct)
                let tPct = Int(tRaw.rounded())
                let bPct = max(0, 100 - tPct)

                Text("L/R \(lPct)/\(rPct)  \u{00b7}  T/B \(tPct)/\(bPct)")
                    .font(.system(size: 10, weight: .bold, design: .rounded).monospacedDigit())
                    .foregroundStyle(.white)
                    .padding(.horizontal, 8)
                    .padding(.vertical, 4)
                    .background(Color.black.opacity(0.76), in: Capsule())
                    .overlay {
                        Capsule().strokeBorder(lineColor.opacity(0.65), lineWidth: 0.75)
                    }
                    .position(x: w / 2, y: max(16, min(h - 16, y1 + 18)))
            }
        }
        .allowsHitTesting(false)
    }
}

// MARK: - Visual Centring Gauge Bar

private struct CenteringGaugeBar: View {
    let axisLabel: String
    let leadingTag: String
    let trailingTag: String
    let firstPercent: Double
    let secondPercent: Double

    private var worstPercent: Double {
        max(firstPercent, secondPercent)
    }

    private var statusInfo: (label: String, color: Color) {
        if worstPercent <= 60.5 {
            return ("PSA 10 Target", AppColors.accent)
        }
        if worstPercent <= 65.5 {
            return ("PSA 9 Range", AppColors.gold)
        }
        if worstPercent <= 70.5 {
            return ("PSA 8 Range", AppColors.warn)
        }
        return ("Off-Center", AppColors.alert)
    }

    var body: some View {
        let clampedPos = min(0.95, max(0.05, firstPercent / 100.0))

        VStack(alignment: .leading, spacing: 6) {
            HStack(alignment: .firstTextBaseline) {
                Text(axisLabel)
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(.secondary)
                Spacer()
                Text("\(Int(firstPercent.rounded())) / \(Int(secondPercent.rounded()))")
                    .font(.system(.subheadline, design: .rounded).weight(.bold).monospacedDigit())
                    .foregroundStyle(.primary)
                Text(statusInfo.label)
                    .font(.caption2.weight(.semibold))
                    .foregroundStyle(statusInfo.color)
                    .padding(.horizontal, 7)
                    .padding(.vertical, 2)
                    .background(statusInfo.color.opacity(0.13), in: Capsule())
            }

            GeometryReader { proxy in
                let width = proxy.size.width
                let trackHeight: CGFloat = 10
                let psa10Start = width * 0.40
                let psa10Width = width * 0.20
                let indicatorX = width * clampedPos

                ZStack(alignment: .leading) {
                    // Full track
                    Capsule()
                        .fill(AppColors.chipBackground)
                        .frame(height: trackHeight)

                    // Shaded PSA 10 window (40% - 60%)
                    RoundedRectangle(cornerRadius: 4, style: .continuous)
                        .fill(AppColors.accent.opacity(0.24))
                        .frame(width: psa10Width, height: trackHeight)
                        .offset(x: psa10Start)

                    // 40% & 60% target markers
                    Rectangle()
                        .fill(AppColors.accent.opacity(0.65))
                        .frame(width: 1.2, height: 14)
                        .offset(x: psa10Start)
                    Rectangle()
                        .fill(AppColors.accent.opacity(0.65))
                        .frame(width: 1.2, height: 14)
                        .offset(x: psa10Start + psa10Width)

                    // Center 50/50 hairline
                    Rectangle()
                        .fill(Color.primary.opacity(0.25))
                        .frame(width: 1, height: 14)
                        .offset(x: width * 0.5)

                    // Measured indicator knob
                    Circle()
                        .fill(statusInfo.color)
                        .frame(width: 16, height: 16)
                        .overlay {
                            Circle().strokeBorder(Color.white, lineWidth: 2)
                        }
                        .shadow(color: statusInfo.color.opacity(0.45), radius: 4, y: 1)
                        .offset(x: max(0, min(width - 16, indicatorX - 8)))
                }
                .frame(height: 18)
            }
            .frame(height: 18)

            HStack {
                Text("\(leadingTag) \(Int(firstPercent.rounded()))%")
                    .font(.caption2.monospacedDigit())
                    .foregroundStyle(.secondary)
                Spacer()
                Text("60/40 PSA 10 Zone")
                    .font(.system(size: 10, weight: .medium))
                    .foregroundStyle(AppColors.accent.opacity(0.85))
                Spacer()
                Text("\(trailingTag) \(Int(secondPercent.rounded()))%")
                    .font(.caption2.monospacedDigit())
                    .foregroundStyle(.secondary)
            }
        }
    }
}

// MARK: - Edit Details Sheet

private struct EditCardDetailsSheet: View {
    @EnvironmentObject private var store: AppStore
    @Environment(\.dismiss) private var dismiss

    let card: Card

    @State private var player: String
    @State private var year: String
    @State private var cardNumber: String
    @State private var brand: String
    @State private var team: String
    @State private var playerPosition: String
    @State private var status: String
    @State private var note: String
    @State private var priceUngraded: String
    @State private var pricePsa6: String
    @State private var pricePsa7: String
    @State private var pricePsa8: String
    @State private var pricePsa9: String
    @State private var pricePsa10: String
    @State private var value: String
    @State private var rarity: String
    @State private var category: String
    @State private var isSaving: Bool = false

    init(card: Card) {
        self.card = card
        _player = State(initialValue: card.player)
        _year = State(initialValue: card.year)
        _cardNumber = State(initialValue: card.cardNumber)
        _brand = State(initialValue: card.brand)
        _team = State(initialValue: card.team)
        _playerPosition = State(initialValue: card.playerPosition)
        _status = State(initialValue: card.status.isEmpty ? "ok" : card.status)
        _note = State(initialValue: card.note)
        _priceUngraded = State(initialValue: card.priceUngraded)
        _pricePsa6 = State(initialValue: card.pricePsa6)
        _pricePsa7 = State(initialValue: card.pricePsa7)
        _pricePsa8 = State(initialValue: card.pricePsa8)
        _pricePsa9 = State(initialValue: card.pricePsa9)
        _pricePsa10 = State(initialValue: card.pricePsa10)
        _value = State(initialValue: card.value)
        _rarity = State(initialValue: card.rarity)
        _category = State(initialValue: card.category)
    }

    var body: some View {
        NavigationStack {
            Form {
                Section("Card Identity") {
                    TextField("Player", text: $player)
                    TextField("Year", text: $year)
                    TextField("Card Number", text: $cardNumber)
                    TextField("Maker / Brand", text: $brand)
                    TextField("Team", text: $team)
                    TextField("Position", text: $playerPosition)
                    Picker("Scan Status", selection: $status) {
                        Text("OK").tag("ok")
                        Text("Needs a look").tag("needs_review")
                    }
                }

                Section("Market Pricing ($)") {
                    priceRow("Raw / Ungraded", text: $priceUngraded)
                    priceRow("PSA 6", text: $pricePsa6)
                    priceRow("PSA 7", text: $pricePsa7)
                    priceRow("PSA 8", text: $pricePsa8)
                    priceRow("PSA 9", text: $pricePsa9)
                    priceRow("PSA 10", text: $pricePsa10)
                    priceRow("My Value", text: $value)
                }

                Section("Classification & Notes") {
                    HStack {
                        TextField("Rarity", text: $rarity)
                        Menu {
                            ForEach(store.availableRarities, id: \.self) { option in
                                Button(option) { rarity = option }
                            }
                        } label: {
                            Image(systemName: "chevron.down.circle")
                                .foregroundStyle(.secondary)
                        }
                    }

                    HStack {
                        TextField("Category", text: $category)
                        Menu {
                            ForEach(store.availableCategories, id: \.self) { option in
                                Button(option) { category = option }
                            }
                        } label: {
                            Image(systemName: "chevron.down.circle")
                                .foregroundStyle(.secondary)
                        }
                    }

                    TextField("Notes", text: $note, axis: .vertical)
                        .lineLimit(3 ... 6)
                }
            }
            #if os(macOS)
            .formStyle(.grouped)
            #endif
            .navigationTitle("Edit Card Details")
            #if os(iOS)
            .navigationBarTitleDisplayMode(.inline)
            #endif
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel") { dismiss() }
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button(isSaving ? "Saving..." : "Save") {
                        Task { await saveChanges() }
                    }
                    .disabled(isSaving || !store.connectionStatus.isOnline)
                }
            }
        }
        #if os(macOS)
        .frame(minWidth: 500, idealWidth: 560, minHeight: 560, idealHeight: 680)
        #endif
    }

    private func priceRow(_ label: String, text: Binding<String>) -> some View {
        HStack {
            Text(label)
            Spacer()
            TextField("0.00", text: text)
                .multilineTextAlignment(.trailing)
                #if os(iOS)
                .keyboardType(.decimalPad)
                #endif
                .frame(maxWidth: 140)
        }
    }

    private func saveChanges() async {
        var diff: [String: String] = [:]
        let pairs: [(String, String, String)] = [
            ("player", player, card.player),
            ("year", year, card.year),
            ("card_number", cardNumber, card.cardNumber),
            ("brand", brand, card.brand),
            ("team", team, card.team),
            ("player_position", playerPosition, card.playerPosition),
            ("status", status, card.status),
            ("note", note, card.note),
            ("price_ungraded", priceUngraded, card.priceUngraded),
            ("price_psa6", pricePsa6, card.pricePsa6),
            ("price_psa7", pricePsa7, card.pricePsa7),
            ("price_psa8", pricePsa8, card.pricePsa8),
            ("price_psa9", pricePsa9, card.pricePsa9),
            ("price_psa10", pricePsa10, card.pricePsa10),
            ("value", value, card.value),
            ("rarity", rarity, card.rarity),
            ("category", category, card.category),
        ]
        for (key, edited, orig) in pairs {
            let trimmed = edited.trimmingCharacters(in: .whitespacesAndNewlines)
            if trimmed != orig {
                diff[key] = trimmed
            }
        }
        guard !diff.isEmpty else {
            dismiss()
            return
        }
        isSaving = true
        let ok = await store.updateCard(card.cardId, changes: diff)
        isSaving = false
        if ok {
            store.showToast("Card details saved")
            dismiss()
        }
    }
}

// MARK: - Full-Resolution Lightbox & Corner Zoom Sheets

private struct ZoomTarget: Identifiable {
    let side: String
    var id: String { side }
}

private struct CornerZoomTarget: Identifiable {
    let corner: CornerPosition
    var id: String { corner.shortLabel }
}

private struct ZoomableImageSheet: View {
    @Environment(\.dismiss) private var dismiss
    let relativePath: String
    let title: String
    let version: Int
    let geometry: CardInspectGeometry?
    let initialShowOverlay: Bool

    @State private var scale: CGFloat = 1.0
    @State private var baseScale: CGFloat = 1.0
    @State private var showOverlay: Bool

    init(
        relativePath: String,
        title: String,
        version: Int,
        geometry: CardInspectGeometry?,
        initialShowOverlay: Bool
    ) {
        self.relativePath = relativePath
        self.title = title
        self.version = version
        self.geometry = geometry
        self.initialShowOverlay = initialShowOverlay
        _showOverlay = State(initialValue: initialShowOverlay)
    }

    var body: some View {
        let hasGeom = geometry?.measured == true && (geometry?.width ?? 0) > 0 && (geometry?.height ?? 0) > 0

        NavigationStack {
            ScrollView([.horizontal, .vertical]) {
                Group {
                    if showOverlay, let g = geometry, hasGeom {
                        CachedCardImage(
                            relativePath: relativePath,
                            width: nil,
                            version: version,
                            contentMode: .fit,
                            darkStage: true
                        )
                        .aspectRatio(CGFloat(g.width) / CGFloat(g.height), contentMode: .fit)
                        .overlay { CenteringOverlayShape(geometry: g) }
                    } else {
                        CachedCardImage(
                            relativePath: relativePath,
                            width: nil,
                            version: version,
                            contentMode: .fit,
                            darkStage: true
                        )
                    }
                }
                .scaleEffect(scale)
                .gesture(
                    MagnifyGesture()
                        .onChanged { value in
                            scale = max(1.0, min(6.0, baseScale * value.magnification))
                        }
                        .onEnded { _ in
                            baseScale = scale
                        }
                )
                .onTapGesture(count: 2) {
                    withAnimation(.spring(duration: 0.25)) {
                        scale = scale > 1.2 ? 1.0 : 2.5
                        baseScale = scale
                    }
                }
                .padding(24)
            }
            .background(AppColors.stageBackground)
            .navigationTitle(title)
            #if os(iOS)
            .navigationBarTitleDisplayMode(.inline)
            #endif
            .toolbar {
                ToolbarItemGroup(placement: .automatic) {
                    if hasGeom {
                        Button {
                            showOverlay.toggle()
                        } label: {
                            Image(systemName: showOverlay ? "viewfinder.circle.fill" : "viewfinder.circle")
                        }
                        .help("Toggle Centring Lines")
                    }
                    Button("100%") { withAnimation { scale = 1.0; baseScale = 1.0 } }
                    Button("200%") { withAnimation { scale = 2.0; baseScale = 2.0 } }
                    Button("400%") { withAnimation { scale = 4.0; baseScale = 4.0 } }
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button("Close") { dismiss() }
                        .keyboardShortcut(.escape, modifiers: [])
                }
            }
        }
        #if os(macOS)
        .frame(minWidth: 780, idealWidth: 960, minHeight: 740, idealHeight: 900)
        #endif
    }
}

private struct CornerZoomSheet: View {
    @Environment(\.dismiss) private var dismiss

    let cardId: String
    let title: String
    let side: String
    let corner: CornerPosition
    let version: Int

    @State private var scale: CGFloat = 1.0
    @State private var baseScale: CGFloat = 1.0

    var body: some View {
        NavigationStack {
            ScrollView([.horizontal, .vertical]) {
                CachedCornerImage(
                    cardId: cardId,
                    side: side,
                    corner: corner,
                    version: version,
                    contentMode: .fit
                )
                .frame(minWidth: 320, minHeight: 320)
                .scaleEffect(scale)
                .gesture(
                    MagnifyGesture()
                        .onChanged { value in
                            scale = max(1.0, min(5.0, baseScale * value.magnification))
                        }
                        .onEnded { _ in
                            baseScale = scale
                        }
                )
                .onTapGesture(count: 2) {
                    withAnimation(.spring(duration: 0.25)) {
                        scale = scale > 1.2 ? 1.0 : 2.5
                        baseScale = scale
                    }
                }
                .padding(24)
            }
            .background(AppColors.stageBackground)
            .navigationTitle(title)
            #if os(iOS)
            .navigationBarTitleDisplayMode(.inline)
            #endif
            .toolbar {
                ToolbarItem(placement: .confirmationAction) {
                    Button("Close") { dismiss() }
                        .keyboardShortcut(.escape, modifiers: [])
                }
            }
        }
        #if os(macOS)
        .frame(minWidth: 540, idealWidth: 640, minHeight: 540, idealHeight: 640)
        #endif
    }
}

private struct ZoomableDataImageSheet: View {
    @Environment(\.dismiss) private var dismiss

    let title: String
    let data: Data

    @State private var scale: CGFloat = 1.0
    @State private var baseScale: CGFloat = 1.0

    var body: some View {
        NavigationStack {
            ScrollView([.horizontal, .vertical]) {
                Group {
                    if let img = PlatformImage(data: data) {
                        #if os(macOS)
                        Image(nsImage: img)
                            .resizable()
                            .aspectRatio(contentMode: .fit)
                        #else
                        Image(uiImage: img)
                            .resizable()
                            .aspectRatio(contentMode: .fit)
                        #endif
                    } else {
                        ContentUnavailableView("Image Unavailable", systemImage: "photo")
                    }
                }
                .scaleEffect(scale)
                .gesture(
                    MagnifyGesture()
                        .onChanged { value in
                            scale = max(1.0, min(6.0, baseScale * value.magnification))
                        }
                        .onEnded { _ in
                            baseScale = scale
                        }
                )
                .onTapGesture(count: 2) {
                    withAnimation(.spring(duration: 0.25)) {
                        scale = scale > 1.2 ? 1.0 : 2.5
                        baseScale = scale
                    }
                }
                .padding(24)
            }
            .background(AppColors.stageBackground)
            .navigationTitle(title)
            #if os(iOS)
            .navigationBarTitleDisplayMode(.inline)
            #endif
            .toolbar {
                ToolbarItemGroup(placement: .automatic) {
                    Button("100%") { withAnimation { scale = 1.0; baseScale = 1.0 } }
                    Button("200%") { withAnimation { scale = 2.0; baseScale = 2.0 } }
                    Button("400%") { withAnimation { scale = 4.0; baseScale = 4.0 } }
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button("Close") { dismiss() }
                        .keyboardShortcut(.escape, modifiers: [])
                }
            }
        }
        #if os(macOS)
        .frame(minWidth: 780, idealWidth: 960, minHeight: 740, idealHeight: 900)
        #endif
    }
}
