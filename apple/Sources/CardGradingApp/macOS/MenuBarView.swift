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
                    Text("Card Grading")
                        .font(.headline)
                    Text("\(store.libraryCardCount.formatted()) cards"
                         + (store.libraryValue.map { " \u{00b7} \(CardLogic.formatMoney($0))" } ?? ""))
                        .font(.system(.caption, design: .rounded).weight(.medium).monospacedDigit())
                        .foregroundStyle(.secondary)
                }
                Spacer()
                Circle()
                    .fill(store.connectionStatus.isOnline ? AppColors.accent : AppColors.warn)
                    .frame(width: 9, height: 9)
                    .help(server.status.description)
            }

            Divider()

            HStack {
                if server.backendMode == .remote {
                    Label("Server on the network", systemImage: "server.rack")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                    Spacer()
                    if store.connectionStatus.isOnline {
                        Label("Connected", systemImage: "checkmark.circle.fill")
                            .font(.caption2.weight(.semibold))
                            .foregroundStyle(AppColors.accent)
                    }
                } else {
                    Label(
                        store.state.scanner ? "This Mac can scan" : "No scanning software on this Mac",
                        systemImage: store.state.scanner ? "scanner" : "exclamationmark.triangle"
                    )
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    Spacer()
                    if server.bonjourPublished {
                        Label("iPhone can connect", systemImage: "wifi")
                            .font(.caption2.weight(.semibold))
                            .foregroundStyle(AppColors.accent)
                    }
                }
            }

            if !store.setAsideCards.isEmpty {
                Button {
                    store.selectedTab = .scan
                    activateApp()
                } label: {
                    HStack {
                        Label("\(store.setAsideCards.count) to set aside", systemImage: "tray.and.arrow.up.fill")
                        Spacer()
                        Image(systemName: "chevron.right")
                            .font(.caption)
                    }
                }
                .buttonStyle(.borderedProminent)
                .tint(AppColors.alert)
            }

            if store.submissionCount > 0 {
                Button {
                    store.showCards(filter: .submitQueue)
                    activateApp()
                } label: {
                    HStack {
                        Label("\(store.submissionCount) to send to PSA", systemImage: "checkmark.seal.fill")
                            .font(.caption.weight(.semibold))
                        Spacer()
                        if let net = store.submissionNet {
                            Text(CollectorStyle.signedMoney(net, compact: true))
                                .font(.system(.caption2, design: .rounded).weight(.bold).monospacedDigit())
                                .foregroundStyle(AppColors.accent)
                        }
                    }
                    .padding(.horizontal, 10)
                    .padding(.vertical, 7)
                    .background(AppColors.accent.opacity(0.12), in: RoundedRectangle(cornerRadius: 8, style: .continuous))
                }
                .buttonStyle(.plain)
            }

            // what the scanner and the work on the cards are doing: the rows of the window's strip, in short
            ForEach([store.scannerRow, store.labelAndScoreRow()].compactMap { $0 }, id: \.lane) { row in
                if row.tone == .working || row.tone.isLoud {
                    activityRow(row)
                }
            }

            HStack(spacing: 8) {
                Button {
                    Task { await store.startScan() }
                } label: {
                    Label("Scan feeder", systemImage: "scanner")
                        .frame(maxWidth: .infinity)
                }
                .buttonStyle(.borderedProminent)
                .tint(AppColors.accent)
                .disabled(!store.canScan)

                Button {
                    activateApp()
                } label: {
                    Text("Open the app")
                        .frame(maxWidth: .infinity)
                }
                .buttonStyle(.bordered)
            }

            if server.backendMode == .remote {
                Divider()
                HStack {
                    VStack(alignment: .leading, spacing: 1) {
                        Text("Server address")
                            .font(.caption2)
                            .foregroundStyle(.secondary)
                        Text(store.serverURLString)
                            .font(.caption.monospaced())
                    }
                    Spacer()
                    Button("Copy") {
                        NSPasteboard.general.clearContents()
                        NSPasteboard.general.setString(store.serverURLString, forType: .string)
                    }
                    .controlSize(.small)
                }
            } else if let firstLAN = server.lanURLs.first, server.shareOnLAN {
                Divider()
                HStack {
                    VStack(alignment: .leading, spacing: 1) {
                        Text("Address for the iPhone")
                            .font(.caption2)
                            .foregroundStyle(.secondary)
                        Text(firstLAN)
                            .font(.caption.monospaced())
                    }
                    Spacer()
                    Button("Copy") {
                        NSPasteboard.general.clearContents()
                        NSPasteboard.general.setString(firstLAN, forType: .string)
                    }
                    .controlSize(.small)
                }
            }

            Divider()

            HStack {
                Button("Refresh") { Task { await store.refresh() } }
                    .controlSize(.small)
                Spacer()
                Button("Quit") {
                    server.stop()
                    NSApplication.shared.terminate(nil)
                }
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
                        .font(.caption)
                        .foregroundStyle(row.tone.tint)
                }
                VStack(alignment: .leading, spacing: 1) {
                    Text(row.lane.title.uppercased())
                        .font(.system(size: 9, weight: .bold))
                        .tracking(0.5)
                        .foregroundStyle(.secondary)
                    Text(row.title)
                        .font(.caption.weight(.semibold))
                        .lineLimit(2)
                        .fixedSize(horizontal: false, vertical: true)
                }
                Spacer(minLength: 4)
                if row.actions.contains(.stop) {
                    Button("Stop") { Task { await store.cancelJob(in: row.lane) } }
                        .controlSize(.mini)
                }
            }
            if let fraction = row.fraction {
                ProgressView(value: fraction)
                    .tint(AppColors.accent)
            } else if !row.detail.isEmpty {
                Text(row.detail)
                    .font(.caption2)
                    .foregroundStyle(.secondary)
                    .lineLimit(2)
            }
        }
        .padding(8)
        .background(
            row.tone.isLoud ? row.tone.tint.opacity(0.10) : AppColors.chipBackground,
            in: RoundedRectangle(cornerRadius: 8)
        )
    }

    private func activateApp() {
        openWindow(id: "main")
        NSApplication.shared.activate(ignoringOtherApps: true)
    }
}
#endif
