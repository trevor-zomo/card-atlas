import CardGradingKit
import SwiftUI

/// What the server is doing, above every tab: one row for the scanner and one for "Label & score"
/// (the cards that are measured, read, priced and graded behind the scenes). A row shows only
/// when it has something to say, so the strip takes no room while nothing happens.
struct ActivityStripView: View {
    @EnvironmentObject private var store: AppStore
    var horizontalPadding: CGFloat = 16
    var openCard: ((String) -> Void)?

    var body: some View {
        // (the seconds until the server asks a model server again are counted down between two looks at it)
        TimelineView(.periodic(from: .now, by: store.queue?.retryIn == nil ? 3600 : 1)) { context in
            // A paused queue stays in Tools and the menu bar. A running job or failure takes priority here.
            let rows = [store.scannerRow, store.labelAndScoreRow(at: context.date, includePaused: false)]
                .compactMap { $0 }
            let showCheck = store.needsFeederCheck && store.selectedTab != .scan
            if !rows.isEmpty || showCheck {
                VStack(spacing: 8) {
                    if showCheck {
                        Button { store.selectedTab = .scan } label: {
                            Label("Scan status uncertain. Check jobs and saved scans.", systemImage: "exclamationmark.triangle")
                                .frame(maxWidth: .infinity, alignment: .leading)
                        }
                        .buttonStyle(.tonal)
                    }
                    ForEach(rows, id: \.lane) { row in
                        ActivityRowView(row: row, openCard: openCard)
                    }
                }
                .padding(.horizontal, horizontalPadding)
                .padding(.top, 8)
                .padding(.bottom, 4)
                .frame(maxWidth: .infinity)
                .background(AppColors.pageBackground)
            }
        }
    }
}

extension ActivityRow.Tone {
    /// What the row's colour says: at work is the accent, done is green, waiting amber, failed red.
    var badgeTone: BadgeTone {
        switch self {
        case .working: .accent
        case .done: .good
        case .quiet: .neutral
        case .warn: .warn
        case .failed: .alert
        }
    }

    var tint: Color {
        badgeTone.tint
    }

    /// Whether the row is one to notice: its card is tinted, where a quiet one is plain.
    var isLoud: Bool {
        self == .warn || self == .failed
    }
}

extension JobLane {
    /// What the lane is called in the app.
    var title: String {
        switch self {
        case .scan: "Scanner"
        case .work: "Label & score"
        }
    }
}

struct ActivityRowView: View {
    @EnvironmentObject private var store: AppStore
    @Environment(\.horizontalSizeClass) private var sizeClass
    @Environment(\.dynamicTypeSize) private var typeSize
    let row: ActivityRow
    var openCard: ((String) -> Void)?

    @State private var logExpanded: Bool = false
    @State private var openedLogOf: String = ""
    @State private var reviewPage: RescanPage?
    @State private var receipt: ImportReceipt?

    /// On a phone, and with very large type, a row has no room for a wide button beside its
    /// words: "Check now" and "Run now" go under them there. "Stop" and the cross are small
    /// enough to stay where they are.
    private var stacked: Bool {
        sizeClass == .compact || typeSize.isAccessibilitySize
    }

    private var wideActions: [ActivityRow.Action] {
        row.actions.filter { $0 == .checkNow || $0 == .runNow || $0 == .readOnDevice }
    }

    private var smallActions: [ActivityRow.Action] {
        row.actions.filter { $0 == .stop || $0 == .stopDeviceRead || $0 == .dismiss }
    }

    private var sourceName: String {
        guard row.lane == .scan else { return row.lane.title }
        switch store.jobs.scan?.kind {
        case "upload": return "Photo upload"
        case "import": return store.jobs.scan?.recoveryID == nil ? "Folder import" : "Saved scans"
        default: return row.lane.title
        }
    }

    @ViewBuilder private var addedCardsButton: some View {
        if row.lane == .scan, let review = store.jobs.scan?.qualityReview {
            LoadReviewButton(review: review).id(review.id)
        } else if row.lane == .work, let job = store.jobs.work, job.isDone, let id = job.runID {
            Button("Review results") { reviewPage = .run(id) }
                .buttonStyle(.tonal).controlSize(.small).fixedSize()
                .sheet(item: $reviewPage) { RescanCenterView(initial: $0) }
        } else if row.lane == .scan, let job = store.jobs.scan, job.isDone, !job.cardIds.isEmpty {
            let load = store.state.home?.receipt(for: job.cardIds)
            Button(load != nil ? "Review import" : job.cardIds.count == 1 ? "View card" : "View added cards") {
                if let load { receipt = load }
                else { Task { await store.showAddedCards(job.cardIds, openSingle: openCard) } }
            }
            .sheet(item: $receipt) { InboxView(initial: .receipt($0.id)) }
            .buttonStyle(.tonal)
            .controlSize(.small)
            .fixedSize()
        }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            if row.tone == .done {
                // what went well is said in a line or two, and takes no more room than that
                HStack(alignment: .center, spacing: 10) {
                    symbol
                    let title = Text(row.title).font(.item.weight(.semibold)).foregroundStyle(AppColors.ink)
                    let detail = Text(row.detail.isEmpty ? "" : "   " + row.detail).font(.note).foregroundStyle(AppColors.muted)
                    Text("\(title)\(detail)")
                        .lineLimit(typeSize.isAccessibilitySize ? 8 : (stacked ? 3 : 2))
                        .fixedSize(horizontal: false, vertical: true)
                        .accessibilityLabel("\(sourceName). \(row.title). \(row.detail)")
                    Spacer(minLength: 4)
                    if !stacked { addedCardsButton }
                    buttons(row.actions)
                }
            } else {
                HStack(alignment: stacked ? .top : .center, spacing: 10) {
                    symbol
                        .padding(.top, stacked ? 14 : 0)
                    VStack(alignment: .leading, spacing: 8) {
                        words
                        if stacked && !wideActions.isEmpty {
                            buttons(wideActions)
                        }
                    }
                    Spacer(minLength: 4)
                    buttons(stacked ? smallActions : row.actions)
                }
            }

            if stacked || row.tone != .done { addedCardsButton }
            if let fraction = row.fraction {
                ThinProgressBar(fraction: fraction)
                    .padding(.leading, 30)
            }

            if !row.log.isEmpty {
                DisclosureGroup("What it said (\(row.log.count) \(row.log.count == 1 ? "line" : "lines"))", isExpanded: $logExpanded) {
                    ScrollView {
                        Text(row.log.suffix(40).joined(separator: "\n"))
                            .font(.fine.monospaced())
                            .foregroundStyle(AppColors.muted)
                            .textSelection(.enabled)
                            .frame(maxWidth: .infinity, alignment: .leading)
                    }
                    .frame(maxHeight: 140)
                    .padding(.top, 4)
                }
                .font(.note)
                .foregroundStyle(AppColors.muted)
                .padding(.leading, 30)
            }
        }
        .padding(.horizontal, 14)
        .padding(.vertical, row.tone == .done ? 9 : 12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .panelSurface(cornerRadius: 16, tone: row.tone.isLoud ? row.tone.badgeTone : nil)
        .accessibilityElement(children: .contain)
        .onAppear { openLogOfFailure() }
        .onChange(of: row.signature) { _, _ in openLogOfFailure() }
    }

    /// A job that failed shows what it said without being asked, once.
    private func openLogOfFailure() {
        guard row.tone == .failed, openedLogOf != row.signature else { return }
        openedLogOf = row.signature
        logExpanded = true
    }

    @ViewBuilder
    private var symbol: some View {
        Group {
            if row.tone == .working {
                ProgressView()
                    .controlSize(.small)
            } else {
                Image(systemName: row.systemImage)
                    .font(.body.weight(.semibold))
                    .foregroundStyle(row.tone.tint)
            }
        }
        .frame(width: 20)
        .accessibilityHidden(true)
    }

    private var words: some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(sourceName)
                .font(.fine.weight(.semibold))
                .foregroundStyle(AppColors.muted)
                .lineLimit(1)
            Text(row.title)
                .font(.item.weight(.semibold))
                .foregroundStyle(AppColors.ink)
                // A split view measures its minimum with a very narrow column. An unbounded
                // title there can push the sidebar and the entire activity strip offscreen.
                .lineLimit(typeSize.isAccessibilitySize ? 8 : 4)
                .fixedSize(horizontal: false, vertical: true)
            if !row.detail.isEmpty {
                Text(row.detail)
                    .font(.note)
                    .foregroundStyle(row.tone == .failed ? AnyShapeStyle(AppColors.alert) : AnyShapeStyle(AppColors.muted))
                    .lineLimit(row.tone.isLoud ? 6 : 3)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
    }

    private func buttons(_ actions: [ActivityRow.Action]) -> some View {
        HStack(spacing: 6) {
            ForEach(Array(actions.enumerated()), id: \.offset) { _, action in
                switch action {
                case .stop:
                    Button("Stop") {
                        Task { await store.cancelJob(in: row.lane, signature: row.signature) }
                    }
                    .buttonStyle(.tonal)
                case .checkNow:
                    let checking = store.isCheckingReader || store.isCheckingGrader
                    Button(checking ? "Checking\u{2026}" : "Check now") {
                        Task { await store.checkBlockedServers() }
                    }
                    .buttonStyle(.primary)
                    .disabled(checking || !store.connectionStatus.isOnline)
                case .runNow:
                    Button("Run now") {
                        Task { await store.labelAndScoreNow() }
                    }
                    .buttonStyle(.primary)
                    .disabled(!store.canRunTools)
                case .readOnDevice:
                    Button("Read on \(store.deviceReaderName)") {
                        store.startDeviceRead()
                    }
                    .buttonStyle(.tonal)
                    .disabled(!store.canReadOnDevice)
                case .stopDeviceRead:
                    Button("Stop") {
                        store.cancelDeviceRead()
                    }
                    .buttonStyle(.tonal)
                case .dismiss:
                    Button {
                        store.dismiss(row)
                    } label: {
                        Image(systemName: "xmark")
                            .font(.note.weight(.bold))
                            .foregroundStyle(AppColors.muted)
                            .frame(width: 26, height: 26)
                            .background(AppColors.chipBackground, in: Circle())
                    }
                    .buttonStyle(.plain)
                    .help("Put this away")
                    .accessibilityLabel("Dismiss")
                }
            }
        }
        .controlSize(.small)
        .fixedSize()
    }
}
