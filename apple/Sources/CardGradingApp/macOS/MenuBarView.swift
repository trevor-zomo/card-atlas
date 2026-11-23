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
                    Label("NAS Container Backend", systemImage: "server.rack")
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
                        store.state.scanner ? "Scanner support active" : "scanimage not found",
                        systemImage: store.state.scanner ? "scanner" : "exclamationmark.triangle"
                    )
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    Spacer()
                    if server.bonjourPublished {
                        Label("Wi-Fi On", systemImage: "wifi")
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
                        Label("PSA Queue: \(store.submissionCount)", systemImage: "checkmark.seal.fill")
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

            if let job = store.job, job.isRunning {
                VStack(alignment: .leading, spacing: 4) {
                    HStack {
                        ProgressView().controlSize(.small)
                        Text(job.name).font(.caption.weight(.semibold))
                        Spacer()
                        if job.cancellable {
                            Button("Stop") { Task { await store.cancelJob() } }
                                .controlSize(.mini)
                        }
                    }
                    Text(job.latestLogLine)
                        .font(.caption2)
                        .foregroundStyle(.secondary)
                        .lineLimit(1)
                }
                .padding(8)
                .background(AppColors.chipBackground, in: RoundedRectangle(cornerRadius: 8))
            }

            HStack(spacing: 8) {
                Button {
                    Task { await store.startScan() }
                } label: {
                    Label("Scan Feeder", systemImage: "scanner")
                        .frame(maxWidth: .infinity)
                }
                .buttonStyle(.borderedProminent)
                .tint(AppColors.accent)
                .disabled(store.isJobRunning || !store.state.scanner || !store.connectionStatus.isOnline)

                Button {
                    activateApp()
                } label: {
                    Text("Open App")
                        .frame(maxWidth: .infinity)
                }
                .buttonStyle(.bordered)
            }

            if server.backendMode == .remote {
                Divider()
                HStack {
                    VStack(alignment: .leading, spacing: 1) {
                        Text("NAS Backend Address")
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
                        Text("iPhone Wi-Fi Address")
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

    private func activateApp() {
        openWindow(id: "main")
        NSApplication.shared.activate(ignoringOtherApps: true)
    }
}
#endif
