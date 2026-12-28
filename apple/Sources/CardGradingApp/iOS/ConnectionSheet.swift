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
    @State private var filledToken: String = ""
    @State private var testing: Bool = false
    @State private var statusBanner: String?
    @State private var statusIsError: Bool = false

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    HStack {
                        Image(systemName: store.connectionStatus.isOnline ? "checkmark.circle.fill" : "wifi.slash")
                            .foregroundStyle(store.connectionStatus.isOnline ? AppColors.good : AppColors.warn)
                        VStack(alignment: .leading, spacing: 2) {
                            Text(store.connectionStatus.isOnline ? "Connected to the server" : "Offline")
                                .font(.heading)
                            Text(store.serverURLString)
                                .font(.note.monospaced())
                                .foregroundStyle(AppColors.muted)
                        }
                        Spacer()
                        Button("Refresh") {
                            Task { await store.refresh() }
                        }
                        .buttonStyle(.tonal)
                        .controlSize(.small)
                    }
                    if let synced = store.lastSyncedAt {
                        Text("Library fetched \(synced.formatted(date: .abbreviated, time: .shortened))")
                            .font(.note)
                            .foregroundStyle(AppColors.muted)
                    }
                } header: {
                    Text("Status")
                }

                Section {
                    if discovery.servers.isEmpty {
                        HStack(spacing: 10) {
                            ProgressView()
                            Text("Looking for the server on the Wi-Fi\u{2026}")
                                .font(.reading)
                                .foregroundStyle(AppColors.muted)
                        }
                    } else {
                        ForEach(discovery.servers) { server in
                            Button {
                                Task { await connect(to: server.url.absoluteString) }
                            } label: {
                                HStack {
                                    VStack(alignment: .leading, spacing: 2) {
                                        Text(server.name)
                                            .font(.item.weight(.semibold))
                                            .foregroundStyle(AppColors.ink)
                                        Text("\(server.url.absoluteString)" + (server.libraryName.isEmpty ? "" : " \u{00b7} \(server.libraryName)"))
                                            .font(.note.monospaced())
                                            .foregroundStyle(AppColors.muted)
                                    }
                                    Spacer()
                                    if store.serverURLString == server.url.absoluteString && store.connectionStatus.isOnline {
                                        Image(systemName: "checkmark.circle.fill")
                                            .foregroundStyle(AppColors.good)
                                    } else {
                                        Text("Connect")
                                            .font(.note.weight(.semibold))
                                            .foregroundStyle(AppColors.accent)
                                    }
                                }
                            }
                        }
                    }
                } header: {
                    HStack {
                        Text("Found on the Wi-Fi")
                        Spacer()
                        Button("Look again") { discovery.start() }
                            .font(.note)
                    }
                } footer: {
                    Text("A server on the home Wi-Fi shows up here by itself. Away from home, connect over Tailscale with the address below.")
                }

                Section("Server address") {
                    TextField(AppStore.defaultNASServerURL, text: $manualURL)
                        .keyboardType(.URL)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                    SecureField("Access token (if the server asks for one)", text: $manualToken)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                    Button {
                        Task { await connectManual() }
                    } label: {
                        HStack {
                            Spacer()
                            if testing { ProgressView().padding(.trailing, 6) }
                            Text(testing ? "Connecting\u{2026}" : "Connect")
                                .fontWeight(.semibold)
                            Spacer()
                        }
                    }
                    .disabled(testing || manualURL.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)

                    if manualURL != AppStore.defaultNASServerURL {
                        Button("Use the NAS (\(AppStore.defaultNASServerURL))") {
                            Task { await connect(to: AppStore.defaultNASServerURL) }
                        }
                        .font(.note)
                    }

                    if let statusBanner {
                        Text(statusBanner)
                            .font(.note)
                            .foregroundStyle(statusIsError ? AppColors.alert : AppColors.good)
                    }
                }

                Section {
                    HStack {
                        Text("Cards kept on this device")
                        Spacer()
                        Text("\(store.keptCards.count.formatted())").foregroundStyle(AppColors.muted)
                    }
                    HStack {
                        Text("Pictures kept on this device")
                        Spacer()
                        Text("\(store.cacheStats.cachedImages.formatted()) (\(store.cacheStats.formattedSize))")
                            .foregroundStyle(AppColors.muted)
                    }

                    if let prog = store.prefetchProgress {
                        VStack(alignment: .leading, spacing: 6) {
                            ProgressView(value: Double(prog.done), total: Double(max(1, prog.total)))
                            HStack {
                                Text("Fetching pictures: \(prog.done.formatted()) of \(prog.total.formatted())")
                                    .font(.note)
                                    .foregroundStyle(AppColors.muted)
                                Spacer()
                                Button("Stop") { store.cancelPrefetch() }
                                    .font(.note)
                            }
                        }
                    } else {
                        Button {
                            store.prefetchOfflineThumbnails()
                        } label: {
                            Label("Fetch a picture of every card", systemImage: "arrow.down.circle")
                        }
                        .disabled(!store.connectionStatus.isOnline || store.keptCards.isEmpty)
                    }

                    Button(role: .destructive) {
                        Task { await store.clearOfflineCache() }
                    } label: {
                        Label("Remove what is kept on this device", systemImage: "trash")
                    }
                } header: {
                    Text("For when the server is out of reach")
                } footer: {
                    Text("The cards, the set lists and the prices are kept on this device every time the library is fetched. Fetch the pictures before leaving the Wi-Fi, so the cards show offline too.")
                }
            }
            .scrollContentBackground(.hidden)
            .background(AppColors.pageBackground)
            .navigationTitle("Server")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .confirmationAction) {
                    Button("Done") { dismiss() }
                }
            }
            .onAppear {
                manualURL = store.serverURLString
                manualToken = store.authToken
                filledToken = manualToken
                discovery.start()
            }
            .onDisappear {
                discovery.stop()
            }
        }
    }

    private func connect(to address: String) async {
        let token = store.token(picking: address, inPlaceOf: manualURL, entered: manualToken)
        if token != manualToken { (manualToken, filledToken) = (token, token) }
        manualURL = address
        await connectManual()
    }

    private func connectManual() async {
        testing = true
        statusBanner = nil
        defer { testing = false }
        // The access token of the server in use stays with that one, whether another was tapped or typed.
        let token = store.token(for: manualURL, entered: manualToken, filled: filledToken)
        if token != manualToken { (manualToken, filledToken) = (token, token) }
        do {
            let ping = try await store.testConnection(urlString: manualURL, token: token)
            guard !ping.authRequired || !token.isEmpty else {
                statusIsError = true
                statusBanner = "Enter the server\u{2019}s access token."
                return
            }
            let ok = await store.connect(to: manualURL, token: token)
            if ok {
                filledToken = token
                statusIsError = false
                statusBanner = "Connected to \(ping.libraryName) (\(ping.cards) cards)"
            } else {
                statusIsError = true
                statusBanner = ping.authRequired ? "Enter the server\u{2019}s access token." : "The server answered, but the library could not be loaded."
            }
        } catch {
            statusIsError = true
            statusBanner = error.localizedDescription
        }
    }
}
#endif
