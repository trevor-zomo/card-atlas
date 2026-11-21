import CardGradingKit
import SwiftUI
import UniformTypeIdentifiers

#if os(macOS)
import AppKit
#endif

struct SubmissionQueueView: View {
    @EnvironmentObject private var store: AppStore
    @Environment(\.dismiss) private var dismiss

    enum QueueTab: String, CaseIterable, Identifiable {
        case submit
        case rescan
        var id: String { rawValue }
    }

    @State private var selectedQueue: QueueTab = .submit
    @State private var inspectedDetail: CardDetailContext?
    @State private var isExporting: Bool = false
    @State private var cachedCSV: String = ""
    @State private var exportFailed: Bool = false

    private var submissionCards: [Card] { store.submissionQueueCards }
    private var rescanCards: [Card] { store.rescanQueueCards }
    private var submissionKey: String { submissionCards.map(\.cardId).joined(separator: ",") }

    var body: some View {
        NavigationStack {
            VStack(spacing: 0) {
                Picker("Queue", selection: $selectedQueue) {
                    Text("PSA Submission (\(submissionCards.count))").tag(QueueTab.submit)
                    Text("600 dpi Rescan (\(rescanCards.count))").tag(QueueTab.rescan)
                }
                .pickerStyle(.segmented)
                .padding(.horizontal, 16)
                .padding(.top, 12)
                .padding(.bottom, 10)
                .background(AppColors.pageBackground)

                ScrollView {
                    VStack(alignment: .leading, spacing: 14) {
                        if selectedQueue == .submit {
                            submissionSummaryStrip
                            submissionCardsList
                        } else {
                            rescanHeaderBanner
                            rescanCardsList
                        }
                    }
                    .padding(16)
                }
                .background(AppColors.pageBackground)
            }
            .navigationTitle("Grading Queues")
            #if os(iOS)
            .navigationBarTitleDisplayMode(.inline)
            #endif
            .toolbar {
                ToolbarItemGroup(placement: .automatic) {
                    if selectedQueue == .submit && !submissionCards.isEmpty {
                        exportButton
                    }
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button("Done") { dismiss() }
                        .keyboardShortcut(.escape, modifiers: [])
                }
            }
            .task(id: submissionKey) {
                cachedCSV = ""
                exportFailed = false
                #if os(iOS)
                // The share sheet needs the file in hand before it opens.
                if !submissionCards.isEmpty {
                    await loadCSV(notify: false)
                }
                #endif
            }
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
        let s = store.state.submission
        let net = store.submissionNet

        return SectionCard(tint: AppColors.accent) {
            HStack(alignment: .firstTextBaseline) {
                VStack(alignment: .leading, spacing: 2) {
                    Text("PSA Submission Summary")
                        .font(.headline)
                    Text("Estimated using \(CardLogic.formatMoney(store.state.settings.fee)) fee per card")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
                Spacer()
                if !submissionCards.isEmpty {
                    exportButton
                }
            }

            LazyVGrid(columns: [GridItem(.adaptive(minimum: 120), spacing: 10)], spacing: 10) {
                summaryMetric(
                    label: "Cards",
                    value: "\(store.submissionCount)",
                    tint: .primary
                )
                summaryMetric(
                    label: "Est. Fees",
                    value: moneyText(s?.fees),
                    tint: .secondary
                )
                summaryMetric(
                    label: "Raw Value",
                    value: moneyText(s?.rawValue),
                    tint: .primary
                )
                summaryMetric(
                    label: "Est. Graded",
                    value: moneyText(s?.gradedValue),
                    tint: AppColors.gold
                )
                summaryMetric(
                    label: "Est. Net Profit",
                    value: net.map { CollectorStyle.signedMoney($0) } ?? "\u{2014}",
                    tint: net.map { $0 >= 0 ? AppColors.accent : AppColors.alert } ?? .secondary
                )
            }

            if exportFailed {
                NoticeBanner(
                    text: "The PSA CSV could not be exported. Check the connection to your Mac and try again.",
                    tone: .warn
                )
            }
        }
    }

    private func moneyText(_ money: String?) -> String {
        money.flatMap(CardLogic.amount).map(CardLogic.formatMoney) ?? "\u{2014}"
    }

    private func summaryMetric(label: String, value: String, tint: Color) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(label)
                .font(.caption2.weight(.medium))
                .foregroundStyle(.secondary)
            Text(value)
                .font(.system(.subheadline, design: .rounded).weight(.bold).monospacedDigit())
                .foregroundStyle(tint)
                .lineLimit(1)
                .minimumScaleFactor(0.8)
        }
        .padding(10)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(AppColors.chipBackground, in: RoundedRectangle(cornerRadius: 10, style: .continuous))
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
        .buttonStyle(.borderedProminent)
        .tint(AppColors.accentProminent)
        .controlSize(.small)
        .disabled(isExporting || submissionCards.isEmpty)
        #else
        if cachedCSV.isEmpty {
            // No file from the server yet: fetch it, and say so if that fails.
            Button {
                Task { await loadCSV(notify: true) }
            } label: {
                Label(isExporting ? "Exporting..." : "Export PSA CSV", systemImage: "square.and.arrow.up")
                    .font(.caption.weight(.semibold))
            }
            .buttonStyle(.borderedProminent)
            .tint(AppColors.accentProminent)
            .controlSize(.small)
            .disabled(isExporting || submissionCards.isEmpty)
        } else {
            ShareLink(
                item: CSVSubmissionDocument(csv: cachedCSV),
                preview: SharePreview("psa-submission.csv", image: Image(systemName: "doc.text"))
            ) {
                Label("Export PSA CSV", systemImage: "square.and.arrow.up")
                    .font(.caption.weight(.semibold))
            }
            .buttonStyle(.borderedProminent)
            .tint(AppColors.accentProminent)
            .controlSize(.small)
        }
        #endif
    }

    // MARK: - Submission List

    @ViewBuilder
    private var submissionCardsList: some View {
        let ids = submissionCards.map(\.cardId)
        if submissionCards.isEmpty {
            SectionCard {
                ContentUnavailableView {
                    Label("PSA Queue Is Empty", systemImage: "checkmark.seal")
                } description: {
                    Text("Open any card in Discover or Cards and tap PSA Submit to build your grading submission order.")
                } actions: {
                    Button("Browse Worth Grading") {
                        store.showCards(filter: .worth, sort: .gradingGain)
                        dismiss()
                    }
                    .buttonStyle(.borderedProminent)
                    .tint(AppColors.accent)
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
                    queueCardRow(card: card, allIds: ids, mode: .submit)
                }
            }
        }
    }

    // MARK: - Rescan 600 dpi Queue

    private var rescanHeaderBanner: some View {
        SectionCard(tint: AppColors.warn) {
            HStack(spacing: 12) {
                ZStack {
                    RoundedRectangle(cornerRadius: 12, style: .continuous)
                        .fill(AppColors.warn.opacity(0.14))
                        .frame(width: 42, height: 42)
                    Image(systemName: "scope")
                        .font(.title3)
                        .foregroundStyle(AppColors.warn)
                }
                VStack(alignment: .leading, spacing: 2) {
                    Text("600 dpi Rescan Queue")
                        .font(.headline)
                    Text("High-value cards scanned at 300 dpi that deserve a crisp 600 dpi corner & surface inspection before submitting.")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
                Spacer(minLength: 8)
                if !rescanCards.isEmpty {
                    Button("Set 600 dpi") {
                        store.scanResolution = 600
                        store.scanSecondLook = true
                        store.selectedTab = .scan
                        dismiss()
                    }
                    .buttonStyle(.borderedProminent)
                    .tint(AppColors.warn)
                    .controlSize(.small)
                }
            }
        }
    }

    @ViewBuilder
    private var rescanCardsList: some View {
        let ids = rescanCards.map(\.cardId)
        if rescanCards.isEmpty {
            SectionCard {
                ContentUnavailableView {
                    Label("No 600 dpi Rescans Queued", systemImage: "scope")
                } description: {
                    Text("Flag promising 300 dpi cards with Rescan 600 inside the Card Inspector to collect them here.")
                }
                .frame(maxWidth: .infinity)
                .padding(.vertical, 20)
            }
        } else {
            SectionCard(padding: 12, spacing: 0) {
                ForEach(Array(rescanCards.enumerated()), id: \.element.id) { index, card in
                    if index > 0 {
                        Divider().padding(.vertical, 8)
                    }
                    queueCardRow(card: card, allIds: ids, mode: .rescan)
                }
            }
        }
    }

    // MARK: - Shared Card Row

    private func queueCardRow(card: Card, allIds: [String], mode: QueueTab) -> some View {
        let netGain = card.gradingGainAmount

        return HStack(spacing: 12) {
            Button {
                inspectedDetail = CardDetailContext(initialCardId: card.cardId, cardIds: allIds)
            } label: {
                HStack(spacing: 12) {
                    ZStack {
                        AppColors.stageBackground
                        CachedCardImage(
                            relativePath: card.frontFile,
                            width: 140,
                            version: store.imageVersions[card.cardId] ?? 0,
                            contentMode: .fit,
                            darkStage: true
                        )
                        .padding(3)
                    }
                    .frame(width: 48, height: 66)
                    .clipShape(RoundedRectangle(cornerRadius: 8, style: .continuous))
                    .overlay {
                        RoundedRectangle(cornerRadius: 8, style: .continuous)
                            .strokeBorder(AppColors.stageBorder, lineWidth: 0.75)
                    }

                    VStack(alignment: .leading, spacing: 4) {
                        Text(CardLogic.displayTitle(card))
                            .font(.subheadline.weight(.semibold))
                            .foregroundStyle(.primary)
                            .lineLimit(1)

                        Text(CardLogic.displaySubtitle(card))
                            .font(.caption)
                            .foregroundStyle(.secondary)
                            .lineLimit(1)

                        HStack(spacing: 6) {
                            if !card.ownGrade.isEmpty {
                                PillBadge(text: "PSA \(card.ownGrade)", tone: .good, compact: true)
                            } else if let est = CardLogic.scanEstimateLabel(card) {
                                PillBadge(text: est.capitalized, tone: .info, compact: true)
                            } else {
                                PillBadge(text: CardLogic.notMeasuredLabel, tone: .neutral, compact: true)
                            }

                            if mode == .submit {
                                if let g = netGain {
                                    PillBadge(
                                        text: "\(CollectorStyle.signedMoney(g, compact: true)) net",
                                        tone: g >= 0 ? .good : .alert,
                                        compact: true
                                    )
                                }
                            } else {
                                if !card.dpi.isEmpty {
                                    PillBadge(text: "\(card.dpi) dpi", tone: .warn, compact: true)
                                }
                                if !card.batch.isEmpty {
                                    PillBadge(text: card.batch, tone: .neutral, compact: true)
                                }
                            }
                        }
                    }

                    Spacer(minLength: 4)
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)

            if mode == .rescan {
                Button {
                    Task { await store.setTriage(cards: [card], status: .submit) }
                } label: {
                    Text("PSA")
                        .font(.caption.weight(.semibold))
                }
                .buttonStyle(.bordered)
                .tint(AppColors.accent)
                .controlSize(.small)
                .disabled(!store.connectionStatus.isOnline)
                .help("Move to PSA Submission Queue")
            }

            Button {
                Task { await store.setTriage(cards: [card], status: .none) }
            } label: {
                Image(systemName: "xmark.circle.fill")
                    .font(.body)
                    .foregroundStyle(.secondary)
            }
            .buttonStyle(.plain)
            .disabled(!store.connectionStatus.isOnline)
            .help("Remove from queue")
        }
    }

    // MARK: - CSV Export Helpers

    /// Fetches the CSV the server writes. When that fails the export is off and the screen says so.
    private func loadCSV(notify: Bool) async {
        isExporting = true
        defer { isExporting = false }
        if let csv = await store.exportSubmissionCSV(notify: notify), !csv.isEmpty {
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
        guard !cachedCSV.isEmpty else { return }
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
