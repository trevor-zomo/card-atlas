#if os(iOS)
import CardGradingKit
import SwiftUI

/// Connects iOS to the NAS container (or Mac) library via zero-config Bonjour Wi-Fi discovery or manual LAN/Tailscale URL,
/// and manages the offline card-show cache.
struct ConnectionSheet: View {
    @EnvironmentObject private var store: AppStore
    @StateObject private var discovery = BonjourDiscovery()
    @Environment(\.dismiss) private var dismiss

    @State private var manualURL: String = ""
    @State private var manualToken: String = ""
    @State private var testing: Bool = false
    @State private var statusBanner: String?
    @State private var statusIsError: Bool = false

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    HStack {
                        Image(systemName: store.connectionStatus.isOnline ? "checkmark.circle.fill" : "wifi.slash")
                            .foregroundStyle(store.connectionStatus.isOnline ? AppColors.accent : AppColors.warn)
                        VStack(alignment: .leading, spacing: 2) {
                            Text(store.connectionStatus.isOnline ? "Connected to Server" : "Offline Mode")
                                .font(.headline)
                            Text(store.serverURLString)
                                .font(.caption.monospaced())
                                .foregroundStyle(.secondary)
                        }
                        Spacer()
                        Button("Sync") {
                            Task { await store.refresh() }
                        }
                        .buttonStyle(.bordered)
                        .controlSize(.small)
                    }
                    if let synced = store.lastSyncedAt {
                        Text("Last synced \(synced.formatted(date: .abbreviated, time: .shortened))")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }
                } header: {
                    Text("Status")
                }

                Section {
                    if discovery.servers.isEmpty {
                        HStack(spacing: 10) {
                            ProgressView()
                            Text("Searching local Wi-Fi for your NAS or Mac...")
                                .font(.callout)
                                .foregroundStyle(.secondary)
                        }
                    } else {
                        ForEach(discovery.servers) { server in
                            Button {
                                manualURL = server.url.absoluteString
                                Task { await connectManual() }
                            } label: {
                                HStack {
                                    VStack(alignment: .leading, spacing: 2) {
                                        Text(server.name)
                                            .font(.subheadline.weight(.semibold))
                                            .foregroundStyle(.primary)
                                        Text("\(server.url.absoluteString)" + (server.libraryName.isEmpty ? "" : " \u{00b7} \(server.libraryName)"))
                                            .font(.caption.monospaced())
                                            .foregroundStyle(.secondary)
                                    }
                                    Spacer()
                                    if store.serverURLString == server.url.absoluteString && store.connectionStatus.isOnline {
                                        Image(systemName: "checkmark.circle.fill")
                                            .foregroundStyle(AppColors.accent)
                                    } else {
                                        Text("Connect")
                                            .font(.caption.weight(.semibold))
                                            .foregroundStyle(AppColors.accent)
                                    }
                                }
                            }
                        }
                    }
                } header: {
                    HStack {
                        Text("Discovered on Wi-Fi (Bonjour)")
                        Spacer()
                        Button("Rescan") { discovery.start() }
                            .font(.caption)
                    }
                } footer: {
                    Text("Your NAS container advertises automatically on home Wi-Fi. Away from home, connect over Tailscale using the address below.")
                }

                Section("NAS / Tailscale Address") {
                    TextField(AppStore.defaultNASServerURL, text: $manualURL)
                        .keyboardType(.URL)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                    SecureField("Access token (optional)", text: $manualToken)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                    Button {
                        Task { await connectManual() }
                    } label: {
                        HStack {
                            Spacer()
                            if testing { ProgressView().padding(.trailing, 6) }
                            Text(testing ? "Connecting..." : "Test & Connect")
                                .fontWeight(.semibold)
                            Spacer()
                        }
                    }
                    .disabled(testing || manualURL.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)

                    if manualURL != AppStore.defaultNASServerURL {
                        Button("Use NAS Default (\(AppStore.defaultNASServerURL))") {
                            manualURL = AppStore.defaultNASServerURL
                            Task { await connectManual() }
                        }
                        .font(.caption)
                    }

                    if let statusBanner {
                        Text(statusBanner)
                            .font(.caption)
                            .foregroundStyle(statusIsError ? AppColors.alert : AppColors.accent)
                    }
                }

                Section {
                    HStack {
                        Text("Cached cards")
                        Spacer()
                        Text("\(store.keptCards.count.formatted())").foregroundStyle(.secondary)
                    }
                    HStack {
                        Text("Saved thumbnails")
                        Spacer()
                        Text("\(store.cacheStats.cachedImages.formatted()) (\(store.cacheStats.formattedSize))")
                            .foregroundStyle(.secondary)
                    }

                    if let prog = store.prefetchProgress {
                        VStack(alignment: .leading, spacing: 6) {
                            ProgressView(value: Double(prog.done), total: Double(max(1, prog.total)))
                            HStack {
                                Text("Downloading \(prog.done) of \(prog.total) thumbnails...")
                                    .font(.caption)
                                    .foregroundStyle(.secondary)
                                Spacer()
                                Button("Cancel") { store.cancelPrefetch() }
                                    .font(.caption)
                            }
                        }
                    } else {
                        Button {
                            store.prefetchOfflineThumbnails()
                        } label: {
                            Label("Download All Thumbnails for Card Show", systemImage: "arrow.down.circle")
                        }
                        .disabled(!store.connectionStatus.isOnline || store.keptCards.isEmpty)
                    }

                    Button(role: .destructive) {
                        Task { await store.clearOfflineCache() }
                    } label: {
                        Label("Clear Offline Cache", systemImage: "trash")
                    }
                } header: {
                    Text("Offline Card-Show Mode")
                } footer: {
                    Text("Your catalogue, set checklists, want lists, and prices are cached automatically on every sync. Download thumbnails before leaving Wi-Fi so card photos show offline too.")
                }
            }
            .scrollContentBackground(.hidden)
            .background(AppColors.pageBackground)
            .navigationTitle("Server Connection")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .confirmationAction) {
                    Button("Done") { dismiss() }
                }
            }
            .onAppear {
                manualURL = store.serverURLString
                manualToken = store.authToken
                discovery.start()
            }
            .onDisappear {
                discovery.stop()
            }
        }
    }

    private func connectManual() async {
        testing = true
        statusBanner = nil
        defer { testing = false }
        do {
            let ping = try await store.testConnection(urlString: manualURL, token: manualToken)
            let ok = await store.connect(to: manualURL, token: manualToken)
            if ok {
                statusIsError = false
                statusBanner = "Connected to \(ping.libraryName) (\(ping.cards) cards)"
            } else {
                statusIsError = true
                statusBanner = ping.authRequired ? "Enter the Mac's access token." : "Could not load library state."
            }
        } catch {
            statusIsError = true
            statusBanner = error.localizedDescription
        }
    }
}
#endif
