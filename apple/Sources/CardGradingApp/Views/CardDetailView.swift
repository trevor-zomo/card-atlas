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
                    ContentUnavailableView("Card not found", systemImage: "rectangle.slash")
                }
            }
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
                            .font(.note.weight(.medium))
                            .foregroundStyle(AppColors.muted)
                    } else if let idx = currentIndex, cardIds.count > 1 {
                        Text("\(idx + 1) / \(cardIds.count)")
                            .font(.fine.monospacedDigit())
                            .foregroundStyle(AppColors.muted)
                            .lineLimit(1)
                            .fixedSize()
                    }

                    if let card {
                        Button {
                            showEditSheet = true
                        } label: {
                            Label("Edit details", systemImage: "slider.horizontal.3")
                        }
                        .disabled(!store.connectionStatus.isOnline)

                        Menu {
                            if !card.frontFile.isEmpty {
                                Section("Front") {
                                    Button("Turn the front 90\u{00b0} left") {
                                        Task { await store.rotateCard(card.cardId, side: "front", degrees: 270) }
                                    }
                                    Button("Turn the front 90\u{00b0} right") {
                                        Task { await store.rotateCard(card.cardId, side: "front", degrees: 90) }
                                    }
                                    Button("Turn the front upside down") {
                                        Task { await store.rotateCard(card.cardId, side: "front", degrees: 180) }
                                    }
                                }
                            }
                            if !card.backFile.isEmpty {
                                Section("Back") {
                                    Button("Turn the back 90\u{00b0} left") {
                                        Task { await store.rotateCard(card.cardId, side: "back", degrees: 270) }
                                    }
                                    Button("Turn the back 90\u{00b0} right") {
                                        Task { await store.rotateCard(card.cardId, side: "back", degrees: 90) }
                                    }
                                    Button("Turn the back upside down") {
                                        Task { await store.rotateCard(card.cardId, side: "back", degrees: 180) }
                                    }
                                }
                            }
                            if !card.frontFile.isEmpty && !card.backFile.isEmpty {
                                Divider()
                                Button("Swap front and back") {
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
                                Label(isMeasuring ? "Measuring\u{2026}" : "Measure again", systemImage: "ruler")
                            }
                            .disabled(isMeasuring)

                            if card.readBy != "hand" {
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
                                confirmingDelete = true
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
                    Button("Delete the card", role: .destructive) {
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
            card.team.isEmpty ? nil : CardLogic.nice(card.team),
            card.playerPosition.isEmpty ? nil : card.playerPosition,
        ].compactMap { $0 }.joined(separator: " \u{00b7} ")

        return HStack(alignment: .top, spacing: 12) {
            VStack(alignment: .leading, spacing: 4) {
                Text(CardLogic.displayTitle(card))
                    .font(.title2.weight(.bold))
                    .foregroundStyle(AppColors.ink)
                if !meta.isEmpty {
                    Text(meta)
                        .font(.item)
                        .foregroundStyle(AppColors.muted)
                }
            }

            Spacer(minLength: 8)

            VStack(alignment: .trailing, spacing: 5) {
                if worth > 0 {
                    Text(CardLogic.formatMoney(worth))
                        .font(.sectionTitle.monospacedDigit())
                        .foregroundStyle(AppColors.ink)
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
                        PillBadge(text: "My PSA \(card.ownGrade)", tone: .gold, compact: true, solid: true)
                    } else if let grade = card.aiGradeNumber {
                        PillBadge(text: "AI \(grade)", tone: grade >= 9 ? .good : .accent, compact: true, solid: true)
                    } else if let est = CardLogic.scanEstimateLabel(card) {
                        let n = Int(card.scanGrade) ?? 0
                        PillBadge(text: est.capitalized, tone: n >= 9 ? .good : .neutral, compact: true)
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
                        Text("Front scan")
                            .font(.note.weight(.semibold))
                            .foregroundStyle(.white.opacity(0.64))
                    }
                    #else
                    Text(hasBack ? "Front and back" : "Front")
                        .font(.note.weight(.semibold))
                        .foregroundStyle(.white.opacity(0.64))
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
                                        .font(.fine.weight(.semibold))
                                    Text(mode.label)
                                        .font(.note.weight(.semibold))
                                        .lineLimit(1)
                                }
                                .padding(.horizontal, 12)
                                .padding(.vertical, 6)
                                // (the chosen one is the stage turned round: light, with dark words)
                                .background(
                                    isSelected ? Color.white.opacity(0.92) : Color.white.opacity(0.09),
                                    in: Capsule()
                                )
                                .foregroundStyle(
                                    isSelected
                                        ? AppColors.stageBackground
                                        : (isDisabled ? Color.white.opacity(0.32) : Color.white.opacity(0.74))
                                )
                                .contentShape(Capsule())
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
                    .font(.fine)
                    .foregroundStyle(.white.opacity(0.5))
                Spacer()
                if !card.dpi.isEmpty {
                    Text("\(card.dpi) dpi")
                        .font(.fine.monospacedDigit().weight(.medium))
                        .foregroundStyle(.white.opacity(0.55))
                }
            }
        }
        .padding(18)
        .background(AppColors.stageBackground, in: RoundedRectangle(cornerRadius: 20, style: .continuous))
        .overlay {
            RoundedRectangle(cornerRadius: 20, style: .continuous)
                .strokeBorder(AppColors.stageBorder, lineWidth: 1)
        }
    }

    @ViewBuilder
    private func centeringMethodBadge(_ geom: CardInspectGeometry) -> some View {
        let methodLabel = geom.methodDisplayLabel ?? "Measured"
        let confSuffix = (geom.confidence > 0 && geom.confidence < 0.995)
            ? " \u{00b7} \(Int((geom.confidence * 100).rounded()))%"
            : ""
        let icon = switch geom.method.lowercased() {
        case "universal_frame": "square.dashed"
        case "reference_aligned": "checkmark.shield"
        default: "ruler"
        }
        // (how the centring was measured, said quietly on the stage)
        Label(methodLabel + confSuffix, systemImage: icon)
            .font(.fine.weight(.semibold).monospacedDigit())
            .lineLimit(1)
            .padding(.horizontal, 10)
            .padding(.vertical, 4)
            .foregroundStyle(.white.opacity(0.88))
            .background(Color.white.opacity(0.12), in: Capsule())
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
            .clipShape(RoundedRectangle(cornerRadius: 5, style: .continuous))
            .shadow(color: .black.opacity(0.55), radius: 14, x: 0, y: 8)
        }
        .frame(maxWidth: .infinity)
        .frame(height: maxHeight)
        .contentShape(Rectangle())
        .onTapGesture {
            if !path.isEmpty { zoomedSide = side }
        }
        .overlay(alignment: .bottomLeading) {
            Text(side.capitalized)
                .font(.fine.weight(.semibold))
                .foregroundStyle(.white.opacity(0.8))
                .padding(.horizontal, 8)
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
                    let tone = CollectorStyle.triageTone(status)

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
                                .font(.item.weight(.semibold))
                            Text(status.shortLabel)
                                .font(.fine.weight(.semibold))
                                .lineLimit(1)
                                .minimumScaleFactor(0.85)
                        }
                        .frame(maxWidth: .infinity)
                        .padding(.vertical, 9)
                        .padding(.horizontal, 4)
                        .background(
                            isSelected ? tone.fill : AppColors.chipBackground,
                            in: RoundedRectangle(cornerRadius: 12, style: .continuous)
                        )
                        .foregroundStyle(isSelected ? tone.onFill : AppColors.ink)
                        .contentShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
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
        let isUnread = card.unread && store.connectionStatus.isOnline
        let hasScanReview = card.status == "needs_review" && !card.note.isEmpty
        let hasPriceNote = !card.priceNote.isEmpty
        let alertText = CardLogic.watchedAlert(card)

        let hasCloserLook = !card.closerLook.isEmpty

        if hasSetAside || hasDup || hasIdentify || isUnread || hasScanReview || hasPriceNote || !alertText.isEmpty || hasCloserLook {
            VStack(alignment: .leading, spacing: 8) {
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
        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 8) {
                Image(systemName: "doc.on.doc.fill")
                    .foregroundStyle(card.duplicate.isEmpty ? AppColors.warn : AppColors.muted)

                if card.duplicate == "rescan" {
                    Text("Rescan of \(card.sameAs) (hidden from library)")
                        .font(.reading)
                    Spacer()
                    Button("Open") { openRelated(card.sameAs) }
                        .buttonStyle(.tonal).controlSize(.small)
                    Button("Undo") { saveField("duplicate", "") }
                        .buttonStyle(.tonal).controlSize(.small)
                        .disabled(!store.connectionStatus.isOnline)
                } else if card.duplicate == "copy" {
                    Text("Another copy of \(card.sameAs)")
                        .font(.reading)
                    Spacer()
                    Button("Open") { openRelated(card.sameAs) }
                        .buttonStyle(.tonal).controlSize(.small)
                    Button("Undo") { saveField("duplicate", "") }
                        .buttonStyle(.tonal).controlSize(.small)
                        .disabled(!store.connectionStatus.isOnline)
                } else {
                    Text("Possible duplicate of \(card.sameAs)")
                        .font(.reading)
                    Spacer()
                    Button("Open") { openRelated(card.sameAs) }
                        .buttonStyle(.tonal).controlSize(.small)
                    Button("Rescan") { saveField("duplicate", "rescan") }
                        .buttonStyle(.tonal).controlSize(.small)
                        .disabled(!store.connectionStatus.isOnline)
                    Button("Copy") { saveField("duplicate", "copy") }
                        .buttonStyle(.tonal).controlSize(.small)
                        .disabled(!store.connectionStatus.isOnline)
                }
            }
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 10)
        .background(
            card.duplicate.isEmpty ? AppColors.warnSoft : AppColors.raisedBackground,
            in: RoundedRectangle(cornerRadius: 12, style: .continuous)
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
                    Text("Corners, up close")
                        .font(.heading)
                    let stats = [
                        card.cornerWear.isEmpty ? nil : "Worst corner \(card.cornerWear) mm",
                        card.borderMarks.isEmpty ? nil : "Border marks \(card.borderMarks) mm",
                    ].compactMap { $0 }.joined(separator: " \u{00b7} ")
                    Text(stats.isEmpty ? "Tap any corner to magnify" : stats)
                        .font(.note)
                        .foregroundStyle(AppColors.muted)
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
                    Picker("Side", selection: $loupeSide) {
                        Text("Front").tag("front")
                        Text("Back").tag("back")
                    }
                    .pickerStyle(.segmented)
                    .labelsHidden()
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
                        .overlay(alignment: cornerLabelAlignment(pos)) {
                            Text(pos.shortLabel)
                                .font(.fine.weight(.bold))
                                .foregroundStyle(.white)
                                .padding(.horizontal, 8)
                                .padding(.vertical, 3)
                                .background(Color.black.opacity(0.66), in: Capsule())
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
            guard let g = Int(card.centringGrade) else { return AppColors.muted }
            return g >= 10 ? AppColors.goodFill : (g >= 9 ? AppColors.goldFill : AppColors.warnFill)
        }()

        return SectionCard {
            HStack(alignment: .center) {
                VStack(alignment: .leading, spacing: 2) {
                    Text("Centring")
                        .font(.heading)
                    Text("Border widths measured on the front scan")
                        .font(.note)
                        .foregroundStyle(AppColors.muted)
                }
                Spacer()
                HStack(spacing: 6) {
                    if let geom = inspectGeometry, geom.measured, let label = geom.methodDisplayLabel, geom.method != "classic" {
                        PillBadge(
                            text: label,
                            tone: .neutral,
                            systemImage: geom.method == "universal_frame" ? "square.dashed" : "checkmark.shield",
                            compact: true
                        )
                    }
                    if let worst = Int(card.centeringWorst), worst >= 50, worst <= 99 {
                        PillBadge(
                            text: "\(worst)/\(100 - worst)",
                            tone: worst <= 55 ? .good : (worst <= 65 ? .neutral : .warn),
                            compact: true
                        )
                    }
                }
            }

            if lrSplit == nil && tbSplit == nil {
                HStack {
                    Text("Centring has not been measured for this card yet.")
                        .font(.reading)
                        .foregroundStyle(AppColors.muted)
                    Spacer()
                    Button("Measure") {
                        isMeasuring = true
                        Task {
                            await store.measureCard(card.cardId)
                            inspectGeometry = await store.loadInspectGeometry(cardId: card.cardId)
                            isMeasuring = false
                        }
                    }
                    .buttonStyle(.tonal)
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
                    .font(.note)
                    .foregroundStyle(AppColors.muted)
                    .padding(.top, 2)
                let notes = [CardLogic.cornersSeenText(card), card.conditionNote.isEmpty ? nil : card.conditionNote]
                    .compactMap { $0 }
                Text(notes.isEmpty ? "Physical border check from front scan" : "Scan notes: \(notes.joined(separator: " \u{00b7} "))")
                    .font(.note)
                    .foregroundStyle(AppColors.muted)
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
                            .foregroundStyle(AppColors.accent)
                        Text("AI grade")
                            .font(.heading)
                    }
                    Text("What the AI grader makes of the scans. An estimate to go by, not a grade from PSA.")
                        .font(.note)
                        .foregroundStyle(AppColors.muted)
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
                .buttonStyle(.tonal)
                .controlSize(.small)
                .disabled(!canGrade || grading)
            }

            if let grade = card.aiGradeNumber {
                let probabilities = card.aiProbabilities

                HStack(alignment: .center, spacing: 14) {
                    Text("\(grade)")
                        .font(.largeTitle.weight(.bold))
                        .monospacedDigit()
                        .foregroundStyle(AppColors.accent)
                        .frame(minWidth: 52)
                        .padding(.vertical, 6)
                        .padding(.horizontal, 8)
                        .background(AppColors.accentSoft, in: RoundedRectangle(cornerRadius: 14, style: .continuous))
                    VStack(alignment: .leading, spacing: 3) {
                        Text("Most likely a PSA \(grade)")
                            .font(.item.weight(.semibold))
                        if let expected = card.aiExpectedGrade {
                            Text("\(String(format: "%.1f", expected)) on average, over the grades it may get")
                                .font(.note)
                                .foregroundStyle(AppColors.muted)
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
                        .font(.note)
                        .foregroundStyle(AppColors.muted)
                        .fixedSize(horizontal: false, vertical: true)
                }

                if !card.aiModel.isEmpty {
                    Text("Graded by \(card.aiModel)")
                        .font(.fine)
                        .foregroundStyle(AppColors.muted)
                }
            } else if noGrader {
                Text("This server has no AI grader yet. It comes with its next update.")
                    .font(.reading)
                    .foregroundStyle(AppColors.muted)
            } else {
                Text(card.frontFile.isEmpty
                     ? "The card has no scan of its front to grade."
                     : "Not graded yet. New cards are graded by themselves after a scan; this one can be graded now.")
                    .font(.reading)
                    .foregroundStyle(AppColors.muted)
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
                    Text("What it sells for, grade by grade")
                        .font(.heading)
                    Text("With what each grade earns after the \(CardLogic.formatMoney(store.state.settings.fee)) fee and the card\u{2019}s price as it is")
                        .font(.note)
                        .foregroundStyle(AppColors.muted)
                }
                Spacer()
            }

            if rows.isEmpty {
                Text("No prices for this card yet. Enter them under Edit details, or run Price in Tools.")
                    .font(.reading)
                    .foregroundStyle(AppColors.muted)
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
                        Label("Sold on eBay", systemImage: "arrow.up.right.square")
                            .font(.note.weight(.medium))
                    }
                    Link(destination: psaURL) {
                        Label("PSA auction prices", systemImage: "chart.line.uptrend.xyaxis")
                            .font(.note.weight(.medium))
                    }
                    Spacer()
                }
                .foregroundStyle(AppColors.accent)
            }

            if !card.priceProduct.isEmpty {
                Text("Source: \(card.priceProduct.replacingOccurrences(of: "price guide: ", with: ""))")
                    .font(.fine)
                    .foregroundStyle(AppColors.muted)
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
        // (the grade that the card is judged at is the accent, the one it only pays in is gold)
        let highlight: BadgeTone? = {
            if row.isJudged { return .accent }
            if row.isLong { return .gold }
            return nil
        }()
        let price = CardLogic.amount(row.price)
        let net = CardLogic.amount(row.net)

        return HStack(spacing: 10) {
            HStack(spacing: 6) {
                Text(row.label)
                    .font(.item.weight(highlight != nil ? .bold : .semibold))
                    .foregroundStyle(row.ruledOut ? AppColors.muted : AppColors.ink)
                    .frame(width: 62, alignment: .leading)

                if row.isJudged {
                    PillBadge(text: "Target", tone: .accent, compact: true)
                } else if row.isLong {
                    PillBadge(text: "Long shot", tone: .gold, compact: true)
                }

                if row.ruledOut {
                    PillBadge(text: "Ruled out", tone: .neutral, compact: true)
                }
            }

            Spacer(minLength: 4)

            Text(price.map(CardLogic.formatMoney) ?? "\u{2014}")
                .font(.item.weight(.semibold).monospacedDigit())
                .foregroundStyle(row.ruledOut ? AppColors.muted : AppColors.ink)

            Group {
                if let net {
                    let isPositive = net >= 0
                    Text(CollectorStyle.signedMoney(net))
                        .font(.note.weight(highlight != nil ? .bold : .semibold).monospacedDigit())
                        .foregroundStyle(isPositive ? AppColors.good : AppColors.alert)
                        .frame(minWidth: 78, alignment: .trailing)
                } else {
                    Text(row.isRaw ? "Raw" : "\u{2014}")
                        .font(.fine.weight(.medium))
                        .foregroundStyle(AppColors.muted)
                        .frame(minWidth: 78, alignment: .trailing)
                }
            }
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 10)
        .background(
            highlight?.soft ?? AppColors.raisedBackground,
            in: RoundedRectangle(cornerRadius: 12, style: .continuous)
        )
        .overlay {
            if let highlight {
                RoundedRectangle(cornerRadius: 12, style: .continuous)
                    .strokeBorder(highlight.ring, lineWidth: 1)
            }
        }
    }

    // MARK: - Quick 1–10 PSA Grade Strip

    private func quickGradeSection(_ card: Card) -> some View {
        SectionCard {
            HStack {
                VStack(alignment: .leading, spacing: 2) {
                    Text("My own grade")
                        .font(.heading)
                    Text("Choose a grade from 1 to 10 to override the AI grade after inspecting in hand.")
                        .font(.note)
                        .foregroundStyle(AppColors.muted)
                }
                Spacer()
                if !card.ownGrade.isEmpty {
                    Button("Clear") {
                        saveField("own_grade", "")
                    }
                    .buttonStyle(.tonal)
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
                            .font(.item.weight(active ? .bold : .semibold).monospacedDigit())
                            .frame(maxWidth: .infinity)
                            .padding(.vertical, 8)
                            .background(
                                active ? AppColors.accentFill : AppColors.chipBackground,
                                in: RoundedRectangle(cornerRadius: 9, style: .continuous)
                            )
                            .foregroundStyle(active ? Color.white : AppColors.ink)
                            .contentShape(RoundedRectangle(cornerRadius: 9, style: .continuous))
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
            .font(.fine)
            .foregroundStyle(AppColors.muted)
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
                        .font(.fine.weight(.semibold).monospacedDigit())
                        .foregroundStyle(isLikeliest ? AppColors.accent : AppColors.muted)
                        .lineLimit(1)
                        .minimumScaleFactor(0.7)
                    RoundedRectangle(cornerRadius: 5, style: .continuous)
                        .fill(isLikeliest
                            ? AppColors.accentFill
                            : (grade >= 9 ? AppColors.goldFill.opacity(0.78) : AppColors.hairlineStrong))
                        .frame(height: max(3, barHeight * share / tallest))
                    Text("\(grade)")
                        .font(.fine.weight(isLikeliest ? .bold : .medium).monospacedDigit())
                        .foregroundStyle(isLikeliest ? AppColors.accent : AppColors.muted)
                }
                .frame(maxWidth: .infinity)
            }
        }
        .frame(height: barHeight + 34, alignment: .bottom)
        .padding(.horizontal, 12)
        .padding(.vertical, 10)
        .background(AppColors.raisedBackground, in: RoundedRectangle(cornerRadius: 12, style: .continuous))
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
            // (the green of what is well, as it is in the dark: the lines are drawn on a scan, on the dark stage)
            let lineColor = Color(hex: 0x40D69D)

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
                    .font(.fine.weight(.bold).monospacedDigit())
                    .foregroundStyle(.white)
                    .padding(.horizontal, 8)
                    .padding(.vertical, 4)
                    .background(Color.black.opacity(0.72), in: Capsule())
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
                    .font(.note.weight(.semibold))
                    .foregroundStyle(AppColors.muted)
                Spacer()
                Text("\(Int(firstPercent.rounded())) / \(Int(secondPercent.rounded()))")
                    .font(.item.weight(.bold).monospacedDigit())
                    .foregroundStyle(AppColors.ink)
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
                        .fill(AppColors.hairlineStrong)
                        .frame(width: 1, height: 14)
                        .offset(x: width * 0.5)

                    // Measured indicator knob
                    Circle()
                        .fill(tint)
                        .frame(width: 16, height: 16)
                        .overlay {
                            Circle().strokeBorder(AppColors.panelBackground, lineWidth: 2)
                        }
                        .offset(x: max(0, min(width - 16, indicatorX - 8)))
                }
                .frame(height: 18)
            }
            .frame(height: 18)

            HStack {
                Text("\(leadingTag) \(Int(firstPercent.rounded()))%")
                    .font(.fine.monospacedDigit())
                    .foregroundStyle(AppColors.muted)
                Spacer()
                Text("\(trailingTag) \(Int(secondPercent.rounded()))%")
                    .font(.fine.monospacedDigit())
                    .foregroundStyle(AppColors.muted)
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
                Section("What the card is") {
                    TextField("Player", text: $player)
                    TextField("Year", text: $year)
                    TextField("Card number", text: $cardNumber)
                    TextField("Maker", text: $brand)
                    TextField("Team", text: $team)
                    TextField("Position", text: $playerPosition)
                    Picker("Scan", selection: $status) {
                        Text("OK").tag("ok")
                        Text("Needs a look").tag("needs_review")
                    }
                }

                Section("Prices ($)") {
                    priceRow("Ungraded", text: $priceUngraded)
                    priceRow("PSA 6", text: $pricePsa6)
                    priceRow("PSA 7", text: $pricePsa7)
                    priceRow("PSA 8", text: $pricePsa8)
                    priceRow("PSA 9", text: $pricePsa9)
                    priceRow("PSA 10", text: $pricePsa10)
                    priceRow("My own value", text: $value)
                }

                Section("Labels and notes") {
                    HStack {
                        TextField("Rarity", text: $rarity)
                        Menu {
                            ForEach(store.availableRarities, id: \.self) { option in
                                Button(option) { rarity = option }
                            }
                        } label: {
                            Image(systemName: "chevron.down.circle")
                                .foregroundStyle(AppColors.muted)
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
                                .foregroundStyle(AppColors.muted)
                        }
                    }

                    TextField("Notes", text: $note, axis: .vertical)
                        .lineLimit(3 ... 6)
                }
            }
            #if os(macOS)
            .formStyle(.grouped)
            #endif
            .navigationTitle("Edit details")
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
