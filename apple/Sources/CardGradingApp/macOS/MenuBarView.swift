#if os(macOS)
import AppKit
import CardGradingKit
import SwiftUI

struct MenuBarView: View {
    @EnvironmentObject private var store: AppStore
    @EnvironmentObject private var server: LocalServerManager
    @Environment(\.openWindow) private var openWindow

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack {
                VStack(alignment: .leading, spacing: 2) {
                    Text("CardAtlas")
                        .font(.heading)
                    Text(librarySubtitle)
                        .font(.note.weight(.medium).monospacedDigit())
                        .foregroundStyle(AppColors.muted)
                }
                Spacer()
                StatusDot(tone: store.connectionStatus.isOnline ? .good : .warn, size: 9)
                    .help(server.status.description)
            }

            Divider()

            HStack {
                if server.backendMode == .remote {
                    Label("Server on the network", systemImage: "server.rack")
                        .font(.note)
                        .foregroundStyle(AppColors.muted)
                    Spacer()
                    if store.connectionStatus.isOnline {
                        Label("Connected", systemImage: "checkmark.circle.fill")
                            .font(.fine.weight(.semibold))
                            .foregroundStyle(AppColors.good)
                    }
                } else {
                    Label(
                        store.state.scanner ? "Scanner software installed" : "No scanning software on this Mac",
                        systemImage: store.state.scanner ? "scanner" : "exclamationmark.triangle"
                    )
                    .font(.note)
                    .foregroundStyle(AppColors.muted)
                    Spacer()
                    if server.bonjourPublished {
                        Label("iPhone can connect", systemImage: "wifi")
                            .font(.fine.weight(.semibold))
                            .foregroundStyle(AppColors.good)
                    }
                }
            }

            if !store.setAsideCards.isEmpty {
                Button {
                    store.showCards(filter: .aside)
                    activateApp()
                } label: {
                    HStack {
                        Label("\(store.setAsideCards.count) to set aside", systemImage: "tray.and.arrow.up.fill")
                        Spacer()
                        Image(systemName: "chevron.right")
                            .font(.note)
                    }
                }
                .buttonStyle(.primary(.alert))
            }

            let queue = store.submissionSummary
            if queue.showInMenuBar {
                Button {
                    store.showCards(filter: .submitQueue)
                    activateApp()
                } label: {
                    HStack(spacing: 6) {
                        Label(
                            queue.cardCount > 0 ? "\(queue.cardCount) to send to PSA" : "PSA queue",
                            systemImage: "checkmark.seal"
                        )
                        .lineLimit(1)
                        Spacer(minLength: 4)
                        switch queue.status {
                        case .verifiedNet(let net):
                            Text(CollectorStyle.signedMoney(net, compact: true))
                                .font(.fine.weight(.bold).monospacedDigit())
                                .foregroundStyle(net > 0.005 ? AppColors.good : (net < -0.005 ? AppColors.alert : AppColors.ink))
                                .lineLimit(1)
                        case .heldFeesOnly(let net):
                            Text("Fees only \u{00b7} \(CollectorStyle.signedMoney(net, compact: true))")
                                .font(.fine.weight(.bold).monospacedDigit())
                                .foregroundStyle(net < -0.005 ? AppColors.alert : AppColors.warn)
                                .lineLimit(1)
                                .minimumScaleFactor(0.85)
                        case .reviewRequired:
                            Text("Review queue")
                                .font(.fine.weight(.bold))
                                .foregroundStyle(AppColors.warn)
                                .lineLimit(1)
                        case nil:
                            EmptyView()
                        }
                    }
                }
                .buttonStyle(.tonal)
            }

            // what the scanner and the work on the cards are doing: the rows of the window's strip, in short
            ForEach([store.scannerRow, store.labelAndScoreRow()].compactMap { $0 }, id: \.lane) { row in
                if row.tone == .working || row.tone.isLoud {
                    activityRow(row)
                }
            }

            if store.needsFeederCheck {
                Text(FeederReview.recoveryAdvice)
                    .font(.note)
                    .foregroundStyle(AppColors.warn)
                    .fixedSize(horizontal: false, vertical: true)
            }
            HStack(spacing: 8) {
                Button {
                    if store.canScan { confirmFeederFromMenu(store) }
                    else {
                        store.selectedTab = .scan
                        activateApp()
                    }
                } label: {
                    Label(store.canScan ? "Review scan…" : "Add cards", systemImage: "scanner")
                        .frame(maxWidth: .infinity)
                }
                .buttonStyle(.primary)

                Button {
                    activateApp()
                } label: {
                    Text("Open the app")
                        .frame(maxWidth: .infinity)
                }
                .buttonStyle(.tonal)
            }
            // (two buttons share the width of the menu: at the small size both have room for their words)
            .controlSize(.small)

            if server.backendMode == .remote {
                Divider()
                HStack {
                    VStack(alignment: .leading, spacing: 1) {
                        Text("Server address")
                            .font(.fine)
                            .foregroundStyle(AppColors.muted)
                        Text(store.serverURLString)
                            .font(.note.monospaced())
                    }
                    Spacer()
                    Button("Copy") {
                        NSPasteboard.general.clearContents()
                        NSPasteboard.general.setString(store.serverURLString, forType: .string)
                    }
                    .buttonStyle(.tonal)
                    .controlSize(.small)
                }
            } else if server.bonjourPublished, !server.runningMacReaderOnly, let firstLAN = server.lanURLs.first {
                Divider()
                HStack {
                    VStack(alignment: .leading, spacing: 1) {
                        Text("Address for the iPhone")
                            .font(.fine)
                            .foregroundStyle(AppColors.muted)
                        Text(firstLAN)
                            .font(.note.monospaced())
                    }
                    Spacer()
                    Button("Copy") {
                        NSPasteboard.general.clearContents()
                        NSPasteboard.general.setString(firstLAN, forType: .string)
                    }
                    .buttonStyle(.tonal)
                    .controlSize(.small)
                }
            }

            Divider()

            HStack {
                Button("Refresh") { Task { await store.refresh() } }
                    .buttonStyle(.tonal)
                    .controlSize(.small)
                Spacer()
                Button("Quit") {
                    NSApplication.shared.terminate(nil)
                }
                .disabled(server.changingServerWouldInterruptJobs(store: store))
                .buttonStyle(.tonal)
                .controlSize(.small)
            }
        }
        .padding(14)
        .frame(width: 280)
    }

    private func activityRow(_ row: ActivityRow) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            HStack(spacing: 6) {
                if row.tone == .working {
                    ProgressView().controlSize(.small)
                } else {
                    Image(systemName: row.systemImage)
                        .font(.note)
                        .foregroundStyle(row.tone.tint)
                }
                VStack(alignment: .leading, spacing: 1) {
                    Text(row.lane.title)
                        .font(.fine.weight(.semibold))
                        .foregroundStyle(AppColors.muted)
                    Text(row.title)
                        .font(.note.weight(.semibold))
                        .lineLimit(2)
                        .fixedSize(horizontal: false, vertical: true)
                }
                Spacer(minLength: 4)
                if row.actions.contains(.stop) {
                    Button("Stop") { Task { await store.cancelJob(in: row.lane, signature: row.signature) } }
                        .buttonStyle(.tonal)
                        .controlSize(.mini)
                }
            }
            if let fraction = row.fraction {
                ThinProgressBar(fraction: fraction)
            } else if !row.detail.isEmpty {
                Text(row.detail)
                    .font(.fine)
                    .foregroundStyle(AppColors.muted)
                    .lineLimit(2)
            }
        }
        .padding(.horizontal, 10)
        .padding(.vertical, 8)
        .background(
            row.tone.isLoud ? row.tone.badgeTone.soft : AppColors.chipBackground,
            in: RoundedRectangle(cornerRadius: 11, style: .continuous)
        )
    }

    private var librarySubtitle: String {
        switch store.libraryValueSummary {
        case .none:
            store.libraryCountLabel
        case .amount(let total):
            "\(store.libraryCountLabel) \u{00b7} \(CardLogic.formatMoney(total))"
        case .unavailable:
            "\(store.libraryCountLabel) \u{00b7} Value unavailable"
        }
    }

    private func activateApp() {
        openWindow(id: "main")
        NSApplication.shared.activate(ignoringOtherApps: true)
    }
}
#endif
