import CardGradingKit
import SwiftUI
import UniformTypeIdentifiers

#if os(macOS)
import AppKit
#endif

struct SubmissionQueueView: View {
    @EnvironmentObject private var store: AppStore
    @Environment(\.dismiss) private var dismiss

    @State private var historyPage: CollectionPage?
    @State private var inspectedDetail: CardDetailContext?
    @State private var isExporting: Bool = false
    @State private var cachedCSV: String = ""
    @State private var exportFailed: Bool = false

    private var submissionCards: [Card] { store.submissionQueueCards }
    @State private var exportedCards: [Card] = []

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 14) {
                    submissionSummaryStrip
                    submissionCardsList
                    let submitted = store.keptCards.filter { $0.gradingStatus == "submitted" }
                    let disputed = store.keptCards.filter {
                        store.activeGradingConflictIssue(for: $0) != nil && $0.gradingStatus != "submitted"
                    }
                    if !disputed.isEmpty {
                        SectionCard {
                            Text("Check PSA history").font(.headline)
                            ForEach(disputed) { card in
                                Button {
                                    historyPage = .history(cardID: card.cardId)
                                } label: {
                                    Text(card.rescanTitle + " · " + card.cardId)
                                }.buttonStyle(.tonal)
                            }
                        }
                    }
                    if !submitted.isEmpty {
                        SectionCard {
                            Text("At PSA").font(.headline)
                            ForEach(submitted) { card in
                                Button {
                                    historyPage = .history(cardID: card.cardId)
                                } label: {
                                    VStack(alignment: .leading) {
                                        Text(CardLogic.displayTitle(card)).font(.item.weight(.semibold))
                                        Text(CardLogic.displaySubtitle(card) + " · " + card.cardId).font(.note)
                                        if store.activeGradingConflictIssue(for: card) != nil {
                                            Text("Check PSA history").font(.note).foregroundStyle(AppColors.warn)
                                        }
                                    }
                                    Spacer()
                                    Image(systemName: "chevron.right")
                                }.buttonStyle(.tonal)
                            }
                        }
                    }
                }
                .padding(16)
            }
            .background(AppColors.pageBackground)
            .navigationTitle("To send to PSA")
            #if os(iOS)
            .navigationBarTitleDisplayMode(.inline)
            #endif
            .toolbar {
                ToolbarItemGroup(placement: .automatic) {
                    if !submissionCards.isEmpty && !store.submissionValuesHeld {
                        exportButton
                    }
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button("Done") { dismiss() }
                        .keyboardShortcut(.escape, modifiers: [])
                }
            }
            .task(id: store.submissionValuesHeld ? [] : submissionCards) {
                cachedCSV = ""
                exportFailed = false
                #if os(iOS)
                // The share sheet needs the file in hand before it opens.
                if !submissionCards.isEmpty && !store.submissionValuesHeld {
                    await loadCSV(notify: false)
                }
                #endif
            }
            .sheet(item: $historyPage) { $0 }
            .sheet(item: $inspectedDetail) { ctx in
                CardDetailView(initialCardId: ctx.initialCardId, cardIds: ctx.cardIds)
            }
        }
        #if os(macOS)
        .frame(minWidth: 700, idealWidth: 800, minHeight: 580, idealHeight: 700)
        #endif
    }

    // MARK: - Financial Summary Strip

    private var submissionSummaryStrip: some View {
        // Every figure here is the server's own sum for the cards marked to submit.
        let summary = store.submissionSummary
        let held = summary.isHeld
        let net = summary.net

        return SectionCard {
            HStack(alignment: .firstTextBaseline) {
                VStack(alignment: .leading, spacing: 2) {
                    Text("Totals at selected grades")
                        .font(.heading)
                    Text(store.state.settings.fee >= 0
                        ? "At a fee of \(CardLogic.formatMoney(store.state.settings.fee)) a card"
                        : "Fee unavailable")
                        .font(.note)
                        .foregroundStyle(AppColors.muted)
                }
                Spacer()
                if !submissionCards.isEmpty && !held {
                    exportButton
                }
            }

            LazyVGrid(columns: [GridItem(.adaptive(minimum: 120), spacing: 10)], spacing: 10) {
                summaryMetric(
                    label: "Cards",
                    value: "\(summary.cardCount)",
                    tint: .primary
                )
                summaryMetric(
                    label: "Fees",
                    value: summary.fees.map(CardLogic.formatMoney) ?? "\u{2014}",
                    tint: AppColors.muted
                )
                summaryMetric(
                    label: "As they are",
                    value: summary.rawValue.map(CardLogic.formatMoney) ?? "\u{2014}",
                    tint: .primary
                )
                summaryMetric(
                    label: "Graded",
                    value: summary.gradedValue.map(CardLogic.formatMoney) ?? "\u{2014}",
                    tint: .primary
                )
                summaryMetric(
                    label: held && net != nil ? "Fees only" : "Net vs. raw",
                    value: net.map { CollectorStyle.signedMoney($0) } ?? "\u{2014}",
                    // (green is money earned, red money lost; nothing either way is plain)
                    tint: net.map { $0 > 0.005 ? AppColors.good : ($0 < -0.005 ? AppColors.alert : AppColors.ink) } ?? AppColors.muted
                )
            }

            if held {
                NoticeBanner(
                    text: net == nil
                        ? "Refresh the queue and check the grades, prices and fee. Totals and CSV export are paused."
                        : "Only fees are shown. Check the scans before using grades or exporting the queue.",
                    tone: .warn
                )
            } else if submissionCards.contains(where: { $0.submissionGainAmount == nil }) {
                NoticeBanner(
                    text: "Cards without a supported grade or the required prices count only toward fees.",
                    tone: .neutral
                )
            }

            if exportFailed && !held {
                NoticeBanner(
                    text: "The PSA CSV could not be exported. Check the connection to the server and try again.",
                    tone: .warn
                )
            }
        }
    }

    private func summaryMetric(label: String, value: String, tint: Color) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(label)
                .font(.fine.weight(.semibold))
                .foregroundStyle(AppColors.muted)
            Text(value)
                .font(.item.weight(.bold).monospacedDigit())
                .foregroundStyle(tint)
                .lineLimit(1)
                .minimumScaleFactor(0.8)
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 10)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(AppColors.raisedBackground, in: RoundedRectangle(cornerRadius: 12, style: .continuous))
    }

    // MARK: - Export CSV Action

    @ViewBuilder
    private var exportButton: some View {
        #if os(macOS)
        Button {
            Task { await exportCSVMac() }
        } label: {
            Label(isExporting ? "Exporting..." : "Export PSA CSV", systemImage: "square.and.arrow.up")
        }
        .buttonStyle(.primary)
        .controlSize(.small)
        .disabled(isExporting || submissionCards.isEmpty)
        #else
        if cachedCSV.isEmpty || exportedCards != submissionCards {
            // No file from the server yet: fetch it, and say so if that fails.
            Button {
                Task { await loadCSV(notify: true) }
            } label: {
                Label(isExporting ? "Exporting..." : "Export PSA CSV", systemImage: "square.and.arrow.up")
                    .font(.note.weight(.semibold))
            }
            .buttonStyle(.primary)
            .controlSize(.small)
            .disabled(isExporting || submissionCards.isEmpty)
        } else {
            ShareLink(
                item: CSVSubmissionDocument(csv: cachedCSV),
                preview: SharePreview("psa-submission.csv", image: Image(systemName: "doc.text"))
            ) {
                Label("Export PSA CSV", systemImage: "square.and.arrow.up")
                    .font(.note.weight(.semibold))
            }
            .buttonStyle(.primary)
            .controlSize(.small)
        }
        #endif
    }

    // MARK: - Submission List

    @ViewBuilder
    private var submissionCardsList: some View {
        let ids = submissionCards.map(\.cardId)
        let held = store.submissionValuesHeld
        if submissionCards.isEmpty {
            SectionCard {
                ContentUnavailableView {
                    Label("Nothing to send to PSA yet", systemImage: "checkmark.seal")
                } description: {
                    Text("Open a card and choose Submit to put it on the list of cards to send in.")
                } actions: {
                    Button("Show the cards worth grading") {
                        store.showCards(filter: .worth, sort: .gradingGain)
                        dismiss()
                    }
                    .buttonStyle(.primary)
                }
                .frame(maxWidth: .infinity)
                .padding(.vertical, 20)
            }
        } else {
            SectionCard(padding: 12, spacing: 0) {
                ForEach(Array(submissionCards.enumerated()), id: \.element.id) { index, card in
                    if index > 0 {
                        Divider().padding(.vertical, 8)
                    }
                    queueCardRow(card: card, allIds: ids, held: held)
                }
            }
        }
    }

    // MARK: - Card Row

    private func queueCardRow(card: Card, allIds: [String], held: Bool) -> some View {
        let presentation = store.queueRowPresentation(for: card, queueHeld: held)

        return HStack(spacing: 12) {
            Button {
                inspectedDetail = CardDetailContext(initialCardId: card.cardId, cardIds: allIds)
            } label: {
                HStack(spacing: 12) {
                    ZStack {
                        AppColors.raisedBackground
                        CachedCardImage(
                            relativePath: card.frontFile,
                            width: 140,
                            version: store.imageVersions[card.cardId] ?? 0,
                            contentMode: .fit
                        )
                        .padding(3)
                    }
                    .frame(width: 48, height: 66)
                    .clipShape(RoundedRectangle(cornerRadius: 8, style: .continuous))

                    VStack(alignment: .leading, spacing: 4) {
                        Text(CardLogic.displayTitle(card))
                            .font(.item.weight(.semibold))
                            .foregroundStyle(AppColors.ink)
                            .lineLimit(1)

                        Text(CardLogic.displaySubtitle(card))
                            .font(.note)
                            .foregroundStyle(AppColors.muted)
                            .lineLimit(1)

                        HStack(spacing: 6) {
                            if let holdBadge = presentation.holdBadge {
                                let label: String = switch holdBadge {
                                case .checkPositions: "Check positions"
                                case .checkPSAHistory: "Check PSA history"
                                case .checkScans: "Check scans"
                                }
                                PillBadge(text: label, tone: .warn, compact: true)
                            } else {
                                switch presentation.gradeBadge {
                                case .own(let own):
                                    PillBadge(text: "My grade \(own)", tone: .gold, compact: true)
                                case .ai(let grade, let warn):
                                    PillBadge(
                                        text: "AI \(grade)",
                                        tone: warn ? .warn : (grade >= 9 ? .good : .accent),
                                        compact: true
                                    )
                                case .scan(let label):
                                    PillBadge(text: label, tone: .neutral, compact: true)
                                case nil:
                                    EmptyView()
                                }

                                switch presentation.outcomeBadge {
                                case .checkIdentity:
                                    PillBadge(text: "Check identity", tone: .warn, compact: true)
                                case .issue(let text):
                                    PillBadge(text: text, tone: .warn, compact: true)
                                case .gain(let amount, let grade):
                                    PillBadge(
                                        text: "\(CollectorStyle.signedMoney(amount, compact: true)) at PSA \(grade)",
                                        tone: amount >= 0 ? .good : .alert,
                                        compact: true
                                    )
                                case .feeOnly:
                                    PillBadge(text: "Fee only", tone: .neutral, compact: true)
                                case nil:
                                    EmptyView()
                                }
                            }
                        }
                        if let modelAverage = presentation.modelAverage {
                            Text("Model average \(CollectorStyle.signedMoney(modelAverage.expectedNet)) after the fee vs. \(modelAverage.basis).")
                                .font(.fine)
                                .foregroundStyle(AppColors.muted)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                    }

                    Spacer(minLength: 4)
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)

            Button {
                Task { await store.setTriage(cards: [card], status: .none) }
            } label: {
                Image(systemName: "xmark.circle.fill")
                    .font(.body)
                    .foregroundStyle(AppColors.muted)
            }
            .buttonStyle(.plain)
            .disabled(card.hasPositionConflict || !store.connectionStatus.isOnline)
            .help("Remove from queue")
        }
    }

    // MARK: - CSV Export Helpers

    /// Fetches the CSV the server writes. When that fails the export is off and the screen says so.
    private func loadCSV(notify: Bool) async {
        isExporting = true
        defer { isExporting = false }
        let cards = submissionCards
        let csv = await store.exportSubmissionCSV(notify: notify)
        guard !Task.isCancelled, cards == submissionCards, !store.submissionValuesHeld else { return }
        if let csv, !csv.isEmpty {
            exportedCards = cards
            cachedCSV = csv
            exportFailed = false
        } else {
            cachedCSV = ""
            exportFailed = true
        }
    }

    #if os(macOS)
    private func exportCSVMac() async {
        await loadCSV(notify: true)
        guard !cachedCSV.isEmpty, exportedCards == submissionCards, !store.submissionValuesHeld else { return }
        let csv = cachedCSV

        let panel = NSSavePanel()
        panel.title = "Export PSA Submission CSV"
        panel.nameFieldStringValue = "psa-submission.csv"
        panel.allowedContentTypes = [.commaSeparatedText]
        if panel.runModal() == .OK, let url = panel.url {
            do {
                try Data(csv.utf8).write(to: url)
                store.showToast("Saved \(url.lastPathComponent)")
            } catch {
                store.showToast("Could not save CSV: \(error.localizedDescription)")
            }
        }
    }
    #endif
}

#if os(iOS)
private struct CSVSubmissionDocument: Transferable, Sendable {
    let csv: String

    static var transferRepresentation: some TransferRepresentation {
        DataRepresentation(exportedContentType: .commaSeparatedText) { doc in
            Data(doc.csv.utf8)
        }
    }
}
#endif
