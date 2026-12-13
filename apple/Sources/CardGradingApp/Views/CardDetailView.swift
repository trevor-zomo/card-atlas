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
                            CardImageStageView(
                                card: card,
                                inspectGeometry: inspectGeometry,
                                activeStageSide: $activeStageSide,
                                stageMode: $stageMode,
                                onZoomSide: { zoomedSide = $0 }
                            )
                            triageAndActionsBar(card)
                            if let review = card.gradeReview {
                                CardGradeReviewSection(review: review)
                            }
                            noticesAndWorkflowBanners(card)
                            CardCornerLoupeSectionView(
                                card: card,
                                loupeSide: $loupeSide,
                                onZoomCorner: { zoomedCorner = $0 }
                            )
                            CardCenteringSectionView(
                                card: card,
                                inspectGeometry: inspectGeometry,
                                isMeasuring: isMeasuring,
                                onMeasure: { measureCard(card.cardId) }
                            )
                            CardAIGradeSectionView(card: card)
                            CardValueLadderSectionView(card: card)
                            CardQuickGradeSectionView(card: card) { newGrade in
                                saveField("own_grade", newGrade)
                            }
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
                                measureCard(card.cardId)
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
                        PillBadge(text: "AI \(grade)", tone: card.gradeReview?.level == "low" ? .warn :
                                    (grade >= 9 ? .good : .accent), compact: true, solid: true)
                    } else if let est = CardLogic.scanEstimateLabel(card) {
                        let n = Int(card.scanGrade) ?? 0
                        PillBadge(text: est.capitalized, tone: card.gradeReview?.level == "low" ? .warn :
                                    (n >= 9 ? .good : .neutral), compact: true)
                    }
                }
            }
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

    private func measureCard(_ cardId: String) {
        isMeasuring = true
        Task {
            await store.measureCard(cardId)
            inspectGeometry = await store.loadInspectGeometry(cardId: cardId)
            isMeasuring = false
        }
    }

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
