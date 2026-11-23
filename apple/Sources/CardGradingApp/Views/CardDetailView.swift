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

    var id: String { rawValue }

    var label: String {
        switch self {
        case .card: "Card"
        case .centering: "Centring"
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
    @State private var inspectGeometry: CardInspectGeometry?
    @State private var loupeSide: String = "front"
    @State private var zoomedSide: String?
    @State private var zoomedCorner: CornerPosition?
    @State private var showEditSheet: Bool = false
    @State private var confirmingDelete: Bool = false
    @State private var isMeasuring: Bool = false
    @State private var saveLabel: String = ""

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

    private var geometryTaskKey: String {
        "\(currentId)|\(store.imageVersions[currentId] ?? 0)|\(card?.centeringWorst ?? "")|\(store.serverURLString)"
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
                            noticesAndWorkflowBanners(card)
                            cornerLoupeSection(card)
                            centeringGaugesSection(card)
                            aiGradeSection(card)
                            valueLadderSection(card)
                            quickGradeSection(card)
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
            .onChange(of: currentId) { _, _ in
                confirmingDelete = false
                activeStageSide = "front"
                stageMode = .card
                loupeSide = "front"
                saveLabel = ""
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
        let worth = card.worthAmount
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
                    } else {
                        PillBadge(text: CardLogic.notMeasuredLabel, tone: .neutral, compact: true)
                    }
                    if let grade = card.aiGradeNumber {
                        PillBadge(text: "AI \(grade)", tone: .info, systemImage: "rosette", compact: true)
                    }
                }
            }
        }
    }

    // MARK: - Card Showcase Stage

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
                    if hasBack {
                        Picker("Side", selection: $activeStageSide) {
                            Text("Front").tag("front")
                            Text("Back").tag("back")
                        }
                        .pickerStyle(.segmented)
                        .frame(maxWidth: 152)
                        .environment(\.colorScheme, .dark)
                    } else {
                        Text("FRONT SCAN")
                            .font(.caption2.weight(.bold))
                            .tracking(0.8)
                            .foregroundStyle(.white.opacity(0.6))
                    }
                    #else
                    Text(hasBack ? "STUDIO VIEW \u{00b7} FRONT & BACK" : "STUDIO VIEW \u{00b7} FRONT")
                        .font(.caption2.weight(.bold))
                        .tracking(0.8)
                        .foregroundStyle(.white.opacity(0.55))
                    #endif

                    Spacer(minLength: 6)

                    if stageMode == .centering, let geom = inspectGeometry, geom.measured {
                        centeringMethodBadge(geom)
                    }
                }

                // Stage Overlay Mode Picker
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 6) {
                        ForEach(StageOverlayMode.allCases) { mode in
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
        }
    }

    private func stageModeHighlight(_ mode: StageOverlayMode) -> Color {
        switch mode {
        case .card: Color.white
        case .centering: Color(red: 0.35, green: 0.90, blue: 0.69)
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
        let statuses: [TriageStatus] = [.evaluate, .submit, .pass]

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

    // MARK: - Workflow & Review Notices

    @ViewBuilder
    private func noticesAndWorkflowBanners(_ card: Card) -> some View {
        let hasSetAside = !card.setAside.isEmpty
        let hasDup = !card.sameAs.isEmpty
        let hasIdentify = !card.identifyNote.isEmpty
        let hasScanReview = card.status == "needs_review" && !card.note.isEmpty
        let hasPriceNote = !card.priceNote.isEmpty
        let alertText = CardLogic.watchedAlert(card)

        let hasCloserLook = !card.closerLook.isEmpty

        if hasSetAside || hasDup || hasIdentify || hasScanReview || hasPriceNote || !alertText.isEmpty || hasCloserLook {
            VStack(alignment: .leading, spacing: 8) {
                if !alertText.isEmpty {
                    NoticeBanner(text: "Watchlist: \(alertText)", tone: .alert, systemImage: "bell.badge.fill")
                }
                if hasCloserLook {
                    NoticeBanner(text: "Closer look: \(card.closerLook)", tone: .gold, systemImage: "scope")
                }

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

                // How much of the front's corners a scan showed, as the server counted them.
                if let seenText = CardLogic.cornersSeenText(card) {
                    PillBadge(
                        text: seenText,
                        tone: card.cornersSeen == "4" ? .good : .warn,
                        systemImage: card.cornersSeen == "4" ? "checkmark.circle.fill" : "exclamationmark.triangle.fill",
                        compact: true
                    )
                }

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
        // The gauges only show the split; the grade the centring allows is the server's.
        let gaugeTint: Color = {
            guard let g = Int(card.centringGrade) else { return AppColors.info }
            return g >= 10 ? AppColors.accent : (g >= 9 ? AppColors.gold : AppColors.warn)
        }()

        return SectionCard {
            HStack(alignment: .center) {
                VStack(alignment: .leading, spacing: 2) {
                    Text("Centring Gauges")
                        .font(.headline)
                    Text("Border widths measured on the front scan")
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
                            secondPercent: lr.1,
                            tint: gaugeTint
                        )
                    }
                    if let tb = tbSplit {
                        CenteringGaugeBar(
                            axisLabel: "Top / Bottom",
                            leadingTag: "T",
                            trailingTag: "B",
                            firstPercent: tb.0,
                            secondPercent: tb.1,
                            tint: gaugeTint
                        )
                    }
                }
            }

            Divider()
            HStack(alignment: .top, spacing: 8) {
                Image(systemName: "waveform.path.ecg")
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .padding(.top, 2)
                Text("Scan assessment: \(CardLogic.scanAssessmentText(card))")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }
        }
    }

    // MARK: - AI Grade

    /// What the AI grader makes of the card: the grade that it holds most likely, how likely it
    /// holds each grade, and what sending the card in comes to by those likelihoods.
    private func aiGradeSection(_ card: Card) -> some View {
        let grading = store.aiGradingCardIds.contains(card.cardId)
        let noGrader = store.connectionStatus.isOnline && store.state.grader == nil
        let canGrade = store.connectionStatus.isOnline && !noGrader && !card.frontFile.isEmpty

        return SectionCard {
            HStack(alignment: .top, spacing: 10) {
                VStack(alignment: .leading, spacing: 2) {
                    HStack(spacing: 6) {
                        Image(systemName: "rosette")
                            .foregroundStyle(AppColors.info)
                        Text("AI grade")
                            .font(.headline)
                    }
                    Text("What the AI grader makes of the scans. An estimate to go by, not a grade from PSA.")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
                Spacer(minLength: 8)
                if grading {
                    ProgressView()
                        .controlSize(.small)
                }
                Button(grading ? "Grading\u{2026}" : (card.hasAIGrade ? "Grade again" : "Grade this card")) {
                    Task { await store.aiGradeCard(card.cardId) }
                }
                .buttonStyle(.bordered)
                .controlSize(.small)
                .disabled(!canGrade || grading)
            }

            if let grade = card.aiGradeNumber {
                let probabilities = card.aiProbabilities

                HStack(alignment: .center, spacing: 14) {
                    Text("\(grade)")
                        .font(.system(size: 40, weight: .bold, design: .rounded))
                        .monospacedDigit()
                        .foregroundStyle(AppColors.info)
                        .frame(minWidth: 52)
                        .padding(.vertical, 4)
                        .padding(.horizontal, 6)
                        .background(AppColors.info.opacity(0.10), in: RoundedRectangle(cornerRadius: 12, style: .continuous))
                    VStack(alignment: .leading, spacing: 3) {
                        Text("Most likely a PSA \(grade)")
                            .font(.subheadline.weight(.semibold))
                        if let expected = card.aiExpectedGrade {
                            Text("\(String(format: "%.1f", expected)) on average, over the grades it may get")
                                .font(.caption)
                                .foregroundStyle(.secondary)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                        if let value = card.aiEV {
                            FlowLayout(spacing: 6) {
                                PillBadge(text: "\(percent(value.p8Plus)) an 8 or better", tone: .neutral, compact: true)
                                PillBadge(text: "\(percent(value.p9Plus)) a 9 or better", tone: .neutral, compact: true)
                            }
                        }
                    }
                    Spacer(minLength: 0)
                }
                .accessibilityElement(children: .combine)

                if probabilities.count == 10 {
                    AIGradeBars(probabilities: probabilities, likeliest: grade)
                }

                if let value = card.aiEV {
                    NoticeBanner(
                        text: "Sending it in comes to \(CollectorStyle.signedMoney(value.expectedNet)) on average: "
                            + "\(CardLogic.formatMoney(value.expectedValue)) graded, less the \(CardLogic.formatMoney(value.fee)) fee "
                            + "and \(CardLogic.formatMoney(value.rawValue)) as it is. Grading pays in \(percent(value.pProfitable)) of cases."
                            + (value.pCovered < 0.995 ? " A grade without a price of its own is counted at the price of the grade below, or as the card sells for as it is." : ""),
                        tone: value.expectedNet > 0 ? .good : .neutral,
                        systemImage: "function"
                    )
                } else {
                    Text("With prices for graded cards, what sending it in comes to on average is worked out here.")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }

                if !card.aiModel.isEmpty {
                    Text("Graded by \(card.aiModel)")
                        .font(.caption2)
                        .foregroundStyle(.secondary)
                }
            } else if noGrader {
                Text("This server has no AI grader yet. It comes with its next update.")
                    .font(.callout)
                    .foregroundStyle(.secondary)
            } else {
                Text(card.frontFile.isEmpty
                     ? "The card has no scan of its front to grade."
                     : "Not graded yet. New cards are graded by themselves after a scan; this one can be graded now.")
                    .font(.callout)
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
    }

    /// A likelihood from 0 to 1 as a whole percentage.
    private func percent(_ share: Double) -> String {
        "\(Int((share * 100).rounded()))%"
    }

    // MARK: - Value & ROI Ladder

    private func valueLadderSection(_ card: Card) -> some View {
        // Every row, its price, its net and its marks come from the server as they are.
        let rows = card.ladder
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

            if rows.isEmpty {
                Text("No pricing tiers available for this card yet. Edit Details to enter comps or run pricing from Tools.")
                    .font(.callout)
                    .foregroundStyle(.secondary)
            } else {
                VStack(spacing: 6) {
                    ForEach(Array(rows.enumerated()), id: \.offset) { _, row in
                        valueLadderRow(row)
                    }
                }
            }

            gradingVerdict(card)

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

    /// What the server concludes about grading this card, in its own figures.
    @ViewBuilder
    private func gradingVerdict(_ card: Card) -> some View {
        if card.worthGrading, let gain = card.gradingGainAmount {
            NoticeBanner(
                text: "Worth grading: \(CollectorStyle.signedMoney(gain)) after the fee"
                    + (card.judgedGrade.isEmpty ? "" : " at PSA \(card.judgedGrade)"),
                tone: .good
            )
        } else if card.longShot, let gain = card.longGainAmount {
            NoticeBanner(
                text: "Pays only in a top grade: \(CollectorStyle.signedMoney(gain)) after the fee"
                    + (card.longGrade.isEmpty ? "" : " at PSA \(card.longGrade)"),
                tone: .gold
            )
        } else if !card.gradingNote.isEmpty {
            NoticeBanner(text: "Grading: \(card.gradingNote)", tone: .neutral)
        }
    }

    private func valueLadderRow(_ row: LadderRow) -> some View {
        let highlightColor: Color? = {
            if row.isJudged { return AppColors.accent }
            if row.isLong { return AppColors.gold }
            return nil
        }()
        let price = CardLogic.amount(row.price)
        let net = CardLogic.amount(row.net)

        return HStack(spacing: 10) {
            HStack(spacing: 6) {
                Text(row.label)
                    .font(.system(.subheadline, design: .rounded).weight(highlightColor != nil ? .bold : .semibold))
                    .foregroundStyle(row.ruledOut ? .secondary : .primary)
                    .frame(width: 62, alignment: .leading)

                if row.isJudged {
                    PillBadge(text: "Target", tone: .good, compact: true)
                } else if row.isLong {
                    PillBadge(text: "Long shot", tone: .gold, compact: true)
                }

                if row.ruledOut {
                    PillBadge(text: "Ruled out", tone: .neutral, compact: true)
                }
            }

            Spacer(minLength: 4)

            Text(price.map(CardLogic.formatMoney) ?? "\u{2014}")
                .font(.system(.subheadline, design: .rounded).weight(.semibold).monospacedDigit())
                .foregroundStyle(.primary)

            Group {
                if let net {
                    let isPositive = net >= 0
                    Text(CollectorStyle.signedMoney(net))
                        .font(.system(.caption, design: .rounded).weight(highlightColor != nil ? .bold : .semibold).monospacedDigit())
                        .foregroundStyle(isPositive ? AppColors.accent : AppColors.alert)
                        .padding(.horizontal, 8)
                        .padding(.vertical, 3)
                        .background(
                            (isPositive ? AppColors.accent : AppColors.alert).opacity(highlightColor != nil ? 0.16 : 0.10),
                            in: Capsule()
                        )
                        .frame(minWidth: 78, alignment: .trailing)
                } else {
                    Text(row.isRaw ? "Raw" : "\u{2014}")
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

// MARK: - AI Grade Likelihoods

/// How likely the AI grader holds each grade from 1 to 10, as ten bars with the likeliest marked.
private struct AIGradeBars: View {
    let probabilities: [Double]
    let likeliest: Int

    private let barHeight: CGFloat = 76

    var body: some View {
        let tallest = max(probabilities.max() ?? 0, 0.0001)

        HStack(alignment: .bottom, spacing: 5) {
            ForEach(Array(probabilities.enumerated()), id: \.offset) { index, share in
                let grade = index + 1
                let isLikeliest = grade == likeliest
                VStack(spacing: 3) {
                    // (a share too small to read as a bar gets no figure)
                    Text(share >= 0.045 ? "\(Int((share * 100).rounded()))%" : " ")
                        .font(.system(size: 9, weight: .semibold, design: .rounded).monospacedDigit())
                        .foregroundStyle(isLikeliest ? AppColors.info : Color.secondary)
                        .lineLimit(1)
                        .minimumScaleFactor(0.7)
                    RoundedRectangle(cornerRadius: 4, style: .continuous)
                        .fill(isLikeliest ? AppColors.info : AppColors.info.opacity(0.28))
                        .frame(height: max(3, barHeight * share / tallest))
                    Text("\(grade)")
                        .font(.system(.caption2, design: .rounded).weight(isLikeliest ? .bold : .medium).monospacedDigit())
                        .foregroundStyle(isLikeliest ? Color.primary : Color.secondary)
                }
                .frame(maxWidth: .infinity)
            }
        }
        .frame(height: barHeight + 34, alignment: .bottom)
        .padding(.horizontal, 10)
        .padding(.vertical, 8)
        .background(AppColors.chipBackground.opacity(0.65), in: RoundedRectangle(cornerRadius: 11, style: .continuous))
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("How likely each PSA grade is")
        .accessibilityValue(
            probabilities.enumerated()
                .filter { $0.element >= 0.045 }
                .map { "PSA \($0.offset + 1): \(Int(($0.element * 100).rounded())) percent" }
                .joined(separator: ", ")
        )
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
    /// Follows the centring grade the server allows. The bar shows the split and judges nothing.
    let tint: Color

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
            }

            GeometryReader { proxy in
                let width = proxy.size.width
                let trackHeight: CGFloat = 10
                let indicatorX = width * clampedPos

                ZStack(alignment: .leading) {
                    // Full track
                    Capsule()
                        .fill(AppColors.chipBackground)
                        .frame(height: trackHeight)

                    // Center 50/50 hairline
                    Rectangle()
                        .fill(Color.primary.opacity(0.25))
                        .frame(width: 1, height: 14)
                        .offset(x: width * 0.5)

                    // Measured indicator knob
                    Circle()
                        .fill(tint)
                        .frame(width: 16, height: 16)
                        .overlay {
                            Circle().strokeBorder(Color.white, lineWidth: 2)
                        }
                        .shadow(color: tint.opacity(0.45), radius: 4, y: 1)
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
