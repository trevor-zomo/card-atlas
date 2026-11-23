import CardGradingKit
import SwiftUI

/// What the server is doing, above every tab: one row for the scanner and one for "Label & score"
/// (the cards that are measured, read, priced and graded behind the scenes). A row shows only
/// when it has something to say, so the strip takes no room while nothing happens.
struct ActivityStripView: View {
    @EnvironmentObject private var store: AppStore
    var horizontalPadding: CGFloat = 16

    var body: some View {
        // (the seconds until the server asks a model server again are counted down between two looks at it)
        TimelineView(.periodic(from: .now, by: store.queue?.retryIn == nil ? 3600 : 1)) { context in
            let rows = [store.scannerRow, store.labelAndScoreRow(at: context.date)].compactMap { $0 }
            if !rows.isEmpty {
                VStack(spacing: 6) {
                    ForEach(rows, id: \.lane) { row in
                        ActivityRowView(row: row)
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
    var tint: Color {
        switch self {
        case .working, .done: AppColors.accent
        case .quiet: .secondary
        case .warn: AppColors.warn
        case .failed: AppColors.alert
        }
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
    let row: ActivityRow

    @State private var logExpanded: Bool = false
    @State private var openedLogOf: String = ""

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            // side by side where there is room; the buttons go under the text where there is not
            // (a narrow phone, or large type)
            ViewThatFits(in: .horizontal) {
                HStack(alignment: .center, spacing: 10) {
                    symbol
                    words
                    Spacer(minLength: 8)
                    buttons
                }
                VStack(alignment: .leading, spacing: 8) {
                    HStack(alignment: .top, spacing: 10) {
                        symbol
                        words
                        Spacer(minLength: 0)
                    }
                    buttons
                        .padding(.leading, 30)
                }
            }

            if let fraction = row.fraction {
                ProgressView(value: fraction)
                    .tint(AppColors.accent)
                    .padding(.leading, 30)
            }

            if !row.log.isEmpty {
                DisclosureGroup("What it said (\(row.log.count) \(row.log.count == 1 ? "line" : "lines"))", isExpanded: $logExpanded) {
                    ScrollView {
                        Text(row.log.suffix(40).joined(separator: "\n"))
                            .font(.system(.caption2, design: .monospaced))
                            .foregroundStyle(.secondary)
                            .textSelection(.enabled)
                            .frame(maxWidth: .infinity, alignment: .leading)
                    }
                    .frame(maxHeight: 140)
                    .padding(.top, 4)
                }
                .font(.caption)
                .foregroundStyle(.secondary)
                .padding(.leading, 30)
            }
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 10)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background {
            RoundedRectangle(cornerRadius: 13, style: .continuous)
                .fill(AppColors.panelBackground)
            if row.tone.isLoud {
                RoundedRectangle(cornerRadius: 13, style: .continuous)
                    .fill(row.tone.tint.opacity(0.09))
            }
        }
        .overlay {
            RoundedRectangle(cornerRadius: 13, style: .continuous)
                .strokeBorder(row.tone.isLoud ? row.tone.tint.opacity(0.30) : AppColors.hairline, lineWidth: 0.75)
        }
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
            Text(row.lane.title.uppercased())
                .font(.caption2.weight(.bold))
                .tracking(0.6)
                .foregroundStyle(row.tone.isLoud ? row.tone.tint : .secondary)
            Text(row.title)
                .font(.subheadline.weight(.semibold))
                .foregroundStyle(.primary)
                .fixedSize(horizontal: false, vertical: true)
            if !row.detail.isEmpty {
                Text(row.detail)
                    .font(.caption)
                    .foregroundStyle(row.tone == .failed ? AnyShapeStyle(AppColors.alert) : AnyShapeStyle(.secondary))
                    .lineLimit(row.tone.isLoud ? 6 : 3)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        .frame(minWidth: 150, alignment: .leading)
    }

    private var buttons: some View {
        HStack(spacing: 6) {
            ForEach(Array(row.actions.enumerated()), id: \.offset) { _, action in
                switch action {
                case .stop:
                    Button("Stop") {
                        Task { await store.cancelJob(in: row.lane) }
                    }
                    .buttonStyle(.bordered)
                case .checkNow:
                    let checking = store.isCheckingReader || store.isCheckingGrader
                    Button(checking ? "Checking\u{2026}" : "Check now") {
                        Task { await store.checkBlockedServers() }
                    }
                    .buttonStyle(.borderedProminent)
                    .tint(AppColors.accentProminent)
                    .disabled(checking || !store.connectionStatus.isOnline)
                case .runNow:
                    Button("Run now") {
                        Task { await store.labelAndScoreNow() }
                    }
                    .buttonStyle(.borderedProminent)
                    .tint(AppColors.accentProminent)
                    .disabled(!store.canRunTools)
                case .dismiss:
                    Button {
                        store.dismiss(row)
                    } label: {
                        Image(systemName: "xmark")
                            .font(.caption.weight(.bold))
                            .foregroundStyle(.secondary)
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
