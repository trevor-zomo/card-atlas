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
                guard !submissionCards.isEmpty else {
                    cachedCSV = ""
                    return
                }
                if let serverCSV = await store.exportSubmissionCSV(), !serverCSV.isEmpty {
                    cachedCSV = serverCSV
                } else {
                    cachedCSV = fallbackSubmissionCSV()
                }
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
        let s = store.submissionSummary
        let netPositive = s.estimatedNetGain >= 0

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
                    value: "\(s.count)",
                    tint: .primary
                )
                summaryMetric(
                    label: "Est. Fees",
                    value: CardLogic.formatMoney(s.totalFees),
                    tint: .secondary
                )
                summaryMetric(
                    label: "Raw Value",
                    value: CardLogic.formatMoney(s.totalRawValue),
                    tint: .primary
                )
                summaryMetric(
                    label: "Est. Graded",
                    value: CardLogic.formatMoney(s.estimatedGradedValue),
                    tint: AppColors.gold
                )
                summaryMetric(
                    label: "Est. Net Profit",
                    value: CollectorStyle.signedMoney(s.estimatedNetGain),
                    tint: netPositive ? AppColors.accent : AppColors.alert
                )
            }
        }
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
        ShareLink(
            item: CSVSubmissionDocument(csv: cachedCSV.isEmpty ? fallbackSubmissionCSV() : cachedCSV),
            preview: SharePreview("psa-submission.csv", image: Image(systemName: "doc.text"))
        ) {
            Label("Export PSA CSV", systemImage: "square.and.arrow.up")
                .font(.caption.weight(.semibold))
        }
        .buttonStyle(.borderedProminent)
        .tint(AppColors.accentProminent)
        .controlSize(.small)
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
                    Button("Browse Top Opportunities") {
                        store.showCards(filter: .opportunities, sort: .opportunity)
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
        let netGain = CardLogic.gain(card, settings: store.state.settings)
        let upsideVal = Double(card.upsidePrice) ?? 0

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
                            }

                            if mode == .submit {
                                if let g = netGain {
                                    PillBadge(
                                        text: "\(CollectorStyle.signedMoney(g, compact: true)) net",
                                        tone: g >= 0 ? .good : .alert,
                                        compact: true
                                    )
                                } else if upsideVal > 0 && !card.upsideGrade.isEmpty {
                                    PillBadge(
                                        text: "PSA \(card.upsideGrade) \(CollectorStyle.compactMoney(upsideVal))",
                                        tone: .gold,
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

    #if os(macOS)
    private func exportCSVMac() async {
        isExporting = true
        defer { isExporting = false }

        let csv = await store.exportSubmissionCSV() ?? (cachedCSV.isEmpty ? fallbackSubmissionCSV() : cachedCSV)
        cachedCSV = csv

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

    private func fallbackSubmissionCSV() -> String {
        func cell(_ raw: String) -> String {
            "\"\(raw.replacingOccurrences(of: "\"", with: "\"\""))\""
        }
        var lines = ["card_id,year,brand,card_number,player,batch,own_grade,scan_grade,judged_grade,judged_price,raw_price,est_net_gain"]
        for card in submissionCards {
            let net = CardLogic.gain(card, settings: store.state.settings).map { String(format: "%.2f", $0) } ?? ""
            let row = [
                card.cardId, card.year, card.brand, card.cardNumber, card.player, card.batch,
                card.ownGrade, card.scanGrade, card.judgedGrade, card.judgedPrice, card.priceUngraded, net,
            ].map(cell).joined(separator: ",")
            lines.append(row)
        }
        return lines.joined(separator: "\n") + "\n"
    }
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
