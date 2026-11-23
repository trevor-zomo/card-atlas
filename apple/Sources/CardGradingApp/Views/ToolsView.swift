import CardGradingKit
import SwiftUI

#if os(macOS)
import AppKit
#endif

struct ToolsView: View {
    @EnvironmentObject private var store: AppStore
    #if os(macOS)
    @EnvironmentObject private var server: LocalServerManager
    #endif
    @Binding var showConnectionSheet: Bool

    @State private var identifyRedo: Bool = false
    @State private var assessRedo: Bool = true
    @State private var priceRedo: Bool = false
    @State private var keepValueText: String = "5"
    @State private var feeText: String = "25"
    @State private var minGainText: String = "50"
    @State private var readerURLText: String = ""
    @State private var readerModelText: String = ""
    @State private var priceCSVSource: String = ""
    @State private var priceYear: String = ""
    @State private var priceBrand: String = ""
    @State private var priceSport: String = "baseball"
    @State private var apiToken: String = ""
    @State private var apiOnlyMissing: Bool = true
    @State private var showServerLogs: Bool = false
    #if os(macOS)
    @StateObject private var macDiscovery = BonjourDiscovery()
    @State private var remoteURLDraft: String = ""
    @State private var remoteTokenDraft: String = ""
    @State private var testingRemote: Bool = false
    @State private var remoteStatusBanner: String?
    @State private var remoteStatusIsError: Bool = false
    #endif

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                scopeBar

                LazyVGrid(columns: [GridItem(.adaptive(minimum: 320), spacing: 16, alignment: .top)], spacing: 16) {
                    setListsPanel
                    cardShowIndexPanel
                    readCardsPanel
                    pricesPanel
                    conditionPanel
                    backupPanel
                    #if os(macOS)
                    macServerPanel
                    #else
                    iosConnectionPanel
                    #endif
                }
            }
            .frame(maxWidth: 1120)
            .frame(maxWidth: .infinity)
            .padding(16)
        }
        .background(AppColors.pageBackground)
        .onAppear {
            syncThresholdFields()
            #if os(macOS)
            remoteURLDraft = server.remoteServerURL
            remoteTokenDraft = server.remoteToken
            if server.backendMode == .remote {
                macDiscovery.start()
            }
            #endif
        }
        #if os(macOS)
        .onDisappear {
            macDiscovery.stop()
        }
        #endif
        .task(id: "\(store.connectionStatus.isOnline)|\(store.keptCards.count)|\(store.cacheStats.cachedImages)") {
            await store.refreshVisionIndexStats()
        }
        .onChange(of: store.state.settings) { _, _ in syncThresholdFields() }
    }

    private var scopeBar: some View {
        SectionCard(padding: 14, spacing: 6) {
            HStack(spacing: 12) {
                Label("Run Tools On", systemImage: "shippingbox.fill")
                    .font(.subheadline.weight(.semibold))
                    .foregroundStyle(.primary)

                Spacer(minLength: 8)

                Picker("Box", selection: $store.toolsBatch) {
                    Text("All Boxes").tag("")
                    ForEach(store.batches, id: \.self) { batch in
                        let n = store.state.cards.filter { $0.batch == batch }.count
                        Text("\(batch) (\(n))").tag(batch)
                    }
                }
                .labelsHidden()
                #if os(macOS)
                .frame(maxWidth: 200)
                #endif
            }

            Text("Applies to Read, Condition & PriceCharting API")
                .font(.caption)
                .foregroundStyle(.secondary)
        }
    }

    private func panelHeader(title: String, icon: String, tint: Color) -> some View {
        HStack(spacing: 9) {
            ZStack {
                RoundedRectangle(cornerRadius: 9, style: .continuous)
                    .fill(tint.opacity(0.14))
                    .frame(width: 30, height: 30)
                Image(systemName: icon)
                    .font(.subheadline.weight(.semibold))
                    .foregroundStyle(tint)
            }
            Text(title)
                .font(.headline)
        }
    }

    // MARK: - Set Lists Kept on the Device

    /// The set lists and prices that Card Show Mode names and prices a card by without the Mac.
    private var setListsPanel: some View {
        let info = store.guideInfo
        let current = store.guideIsCurrent

        return SectionCard(tint: AppColors.gold) {
            HStack {
                panelHeader(title: "Set Lists for Card Shows", icon: "list.bullet.rectangle.portrait.fill", tint: AppColors.gold)
                Spacer()
                if info != nil, let current {
                    PillBadge(
                        text: current ? "Up to date" : "The Mac has newer lists",
                        tone: current ? .good : .warn,
                        compact: true
                    )
                }
            }

            if let info {
                Text("\(info.cards.formatted()) cards of \(info.sets) \(info.sets == 1 ? "set" : "sets") are kept on this device, with their prices.")
                    .font(.caption.weight(.medium))
                    .foregroundStyle(.primary)
                Text("Fetched \(info.fetchedAt.formatted(date: .abbreviated, time: .shortened)). Card Show Mode names and prices a card of these sets without the Mac.")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            } else {
                Text("No set lists on this device yet.")
                    .font(.caption.weight(.medium))
                    .foregroundStyle(.primary)
                Text("They are fetched from the Mac when it is in reach: every card of your sets with its number, name and prices, to name and price a card without the Mac.")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }

            if !store.guideNote.isEmpty {
                NoticeBanner(text: store.guideNote, tone: .warn)
            }

            Button {
                Task { await store.fetchGuide(notify: true) }
            } label: {
                Text(store.isFetchingGuide ? "Fetching\u{2026}" : (info == nil ? "Fetch Set Lists" : "Fetch Again"))
                    .frame(maxWidth: .infinity)
            }
            .buttonStyle(.bordered)
            .disabled(store.isFetchingGuide || !store.connectionStatus.isOnline)
        }
    }

    // MARK: - Offline Neural Engine Prints for Card Show Mode

    private var cardShowIndexPanel: some View {
        let totalKept = store.keptCards.count
        let visionStats = store.visionIndexStats

        return SectionCard(tint: AppColors.info) {
            panelHeader(title: "Card Show Index", icon: "square.stack.3d.up.fill", tint: AppColors.info)

            // On-Device Apple Neural Engine FeaturePrints for Offline Card Shows
            VStack(alignment: .leading, spacing: 8) {
                HStack {
                    Text("Offline Neural Engine Prints")
                        .font(.subheadline.weight(.semibold))
                    Spacer()
                    PillBadge(
                        text: "\(visionStats.indexedCount) / \(visionStats.totalCachedCount) cached",
                        tone: visionStats.indexedCount > 0 && visionStats.indexedCount >= visionStats.totalCachedCount
                            ? .good
                            : (visionStats.indexedCount > 0 ? .gold : .neutral),
                        systemImage: "cpu.fill",
                        compact: true
                    )
                }

                Text("\(visionStats.indexedCount) of \(visionStats.totalCachedCount) cached thumbnails indexed on-device for 100% offline Card Show scanning.")
                    .font(.caption)
                    .foregroundStyle(.secondary)

                if store.isIndexingVision, let prog = store.visionIndexProgress {
                    VStack(alignment: .leading, spacing: 4) {
                        ProgressView(value: Double(prog.done), total: Double(max(1, prog.total)))
                            .tint(AppColors.gold)
                        HStack {
                            Text("Computing Apple Vision FeaturePrints\u{2026} \(prog.done) / \(prog.total)")
                                .font(.caption2.monospacedDigit())
                                .foregroundStyle(.secondary)
                            Spacer()
                            Button("Cancel") {
                                store.cancelOfflineVisionIndexing()
                            }
                            .font(.caption2.weight(.semibold))
                            .buttonStyle(.plain)
                            .foregroundStyle(AppColors.alert)
                        }
                    }
                }

                HStack(spacing: 8) {
                    Button {
                        store.indexOfflineVisionPrints()
                    } label: {
                        Label(
                            store.isIndexingVision ? "Indexing Prints\u{2026}" : "Index for Offline Card Show",
                            systemImage: "bolt.shield.fill"
                        )
                        .font(.subheadline.weight(.semibold))
                        .frame(maxWidth: .infinity)
                        .padding(.vertical, 3)
                    }
                    .buttonStyle(.borderedProminent)
                    .tint(AppColors.gold)
                    .disabled(store.isIndexingVision || visionStats.totalCachedCount == 0)
                }

                if visionStats.totalCachedCount < totalKept && store.connectionStatus.isOnline {
                    if let prefetch = store.prefetchProgress {
                        VStack(alignment: .leading, spacing: 4) {
                            ProgressView(value: Double(prefetch.done), total: Double(max(1, prefetch.total)))
                                .tint(AppColors.accent)
                            Text("Downloading thumbnails \(prefetch.done) / \(prefetch.total)\u{2026}")
                                .font(.caption2.monospacedDigit())
                                .foregroundStyle(.secondary)
                        }
                    } else {
                        Button {
                            store.prefetchOfflineThumbnails()
                        } label: {
                            Label("Download \(totalKept - visionStats.totalCachedCount) Thumbnails for Offline Use", systemImage: "arrow.down.circle")
                                .font(.caption.weight(.medium))
                                .frame(maxWidth: .infinity)
                        }
                        .buttonStyle(.bordered)
                        .controlSize(.small)
                    }
                }
            }
        }
    }

    // MARK: - Read Cards

    private var readCardsPanel: some View {
        let unread = store.unreadCount
        let summary = store.state.cards.isEmpty
            ? "No cards yet."
            : (unread > 0 ? "\(unread) \(unread == 1 ? "card has" : "cards have") not been read yet." : "Every card has been read.")

        return SectionCard {
            HStack {
                panelHeader(title: "Read & Identify", icon: "text.viewfinder", tint: AppColors.accent)
                Spacer()
                if unread > 0 {
                    PillBadge(text: "\(unread) unread", tone: .warn, compact: true)
                }
            }

            Text(summary)
                .font(.caption.weight(.medium))
                .foregroundStyle(.primary)
            Text("The vision model orients each card upright and reads player, year, maker, and card number.")
                .font(.caption)
                .foregroundStyle(.secondary)

            Button {
                Task { await store.startProcess(redo: identifyRedo) }
            } label: {
                Text("Read, Check & Price")
                    .font(.subheadline.weight(.semibold))
                    .frame(maxWidth: .infinity)
                    .padding(.vertical, 4)
            }
            .buttonStyle(.borderedProminent)
            .tint(AppColors.accentProminent)
            .disabled(store.isJobRunning || !store.connectionStatus.isOnline)

            Button {
                Task { await store.startIdentify(redo: identifyRedo) }
            } label: {
                Text("Only Read Cards").frame(maxWidth: .infinity)
            }
            .buttonStyle(.bordered)
            .disabled(store.isJobRunning || !store.connectionStatus.isOnline)

            Toggle("Re-read cards that were read before", isOn: $identifyRedo)
                .font(.callout)

            // The one card reader address: it is the library's setting on the Mac, not this device's.
            DisclosureGroup("Card Reader") {
                VStack(alignment: .leading, spacing: 8) {
                    Text("Reader address").font(.caption).foregroundStyle(.secondary)
                    TextField("http://localhost:8001,http://localhost:8002", text: $readerURLText)
                        .textFieldStyle(.roundedBorder)
                        #if os(iOS)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                        .keyboardType(.URL)
                        #endif
                    Text("Model name").font(.caption).foregroundStyle(.secondary)
                    TextField("card-reader", text: $readerModelText)
                        .textFieldStyle(.roundedBorder)
                        #if os(iOS)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                        #endif
                    HStack(alignment: .center, spacing: 8) {
                        Text("Saved with the library on the Mac. Separate several readers with commas.")
                            .font(.caption2)
                            .foregroundStyle(.secondary)
                        Spacer(minLength: 4)
                        Button(store.isCheckingReader ? "Checking..." : "Save") {
                            Task { await store.saveReader(url: readerURLText, model: readerModelText) }
                        }
                        .buttonStyle(.bordered)
                        .controlSize(.small)
                        .disabled(!store.connectionStatus.isOnline || store.isCheckingReader)
                    }
                }
                .padding(.top, 6)
            }
            .font(.callout)
        }
    }

    // MARK: - Prices & Grading

    private var pricesPanel: some View {
        let known = store.keptCards.filter { !$0.year.isEmpty && !$0.brand.isEmpty && !$0.cardNumber.isEmpty }.count
        let priced = store.keptCards.filter(CardLogic.hasAnyPrice).count
        let db = store.state.priceDb
        let priceInfo = (db.guideRows > 0
            ? "Local SQLite price DB: \(db.guideRows.formatted()) prices across \(db.sets) \(db.sets == 1 ? "set" : "sets") (\(db.psa8Rows.formatted()) with PSA 8)."
            : "Prices come from the library's local price database.")
            + (known > 0 ? " \(priced) of \(known) identified cards have prices." : "")

        return SectionCard {
            panelHeader(title: "Prices & Grading Math", icon: "dollarsign.circle.fill", tint: AppColors.gold)

            Text(priceInfo)
                .font(.caption)
                .foregroundStyle(.secondary)

            thresholdField("Set aside threshold ($)", text: $keepValueText, settingKey: "keep_value")
            thresholdField("PSA grading fee per card ($)", text: $feeText, settingKey: "fee")
            thresholdField("Minimum net grading gain ($)", text: $minGainText, settingKey: "min_gain")

            Button {
                Task { await store.startPrices(redo: priceRedo) }
            } label: {
                Text("Refresh Library Prices").frame(maxWidth: .infinity)
            }
            .buttonStyle(.bordered)
            .disabled(store.isJobRunning || !store.connectionStatus.isOnline)

            Toggle("Overwrite manually entered prices", isOn: $priceRedo)
                .font(.callout)

            DisclosureGroup("SportsCardsPro / PriceCharting CSV & API") {
                VStack(alignment: .leading, spacing: 8) {
                    let dbLine = (db.checklistRows > 0
                        ? "Indexed \(db.checklistRows.formatted()) checklist cards in prices.db."
                        : "No sets indexed in prices.db yet.")
                        + (db.lastImport.isEmpty ? "" : " Last import: \(db.lastImport).")
                        + (db.hasToken ? " PRICECHARTING_TOKEN is set." : "")
                    Text(dbLine).font(.caption).foregroundStyle(.secondary)

                    Text("CSV file path or download URL").font(.caption).foregroundStyle(.secondary)
                    TextField("~/Downloads/price-guide.csv", text: $priceCSVSource)
                        .textFieldStyle(.roundedBorder)

                    HStack(spacing: 8) {
                        VStack(alignment: .leading, spacing: 3) {
                            Text("Year (optional)").font(.caption).foregroundStyle(.secondary)
                            TextField("1975", text: $priceYear).textFieldStyle(.roundedBorder)
                        }
                        VStack(alignment: .leading, spacing: 3) {
                            Text("Maker (optional)").font(.caption).foregroundStyle(.secondary)
                            TextField("Topps Mini", text: $priceBrand).textFieldStyle(.roundedBorder)
                        }
                    }

                    VStack(alignment: .leading, spacing: 3) {
                        Text("Sport").font(.caption).foregroundStyle(.secondary)
                        Picker("Sport", selection: $priceSport) {
                            Text("Baseball").tag("baseball")
                            Text("Basketball").tag("basketball")
                            Text("Football").tag("football")
                            Text("Hockey").tag("hockey")
                            Text("All sports").tag("all")
                        }
                        .labelsHidden()
                    }

                    Button {
                        Task {
                            await store.startImportPricesCSV(
                                source: priceCSVSource,
                                year: priceYear,
                                brand: priceBrand,
                                sport: priceSport
                            )
                        }
                    } label: {
                        Text("Import CSV into SQLite DB").frame(maxWidth: .infinity)
                    }
                    .buttonStyle(.bordered)
                    .disabled(store.isJobRunning || !store.connectionStatus.isOnline)

                    Divider()

                    Text("PriceCharting / SportsCardsPro API token").font(.caption).foregroundStyle(.secondary)
                    SecureField("Uses PRICECHARTING_TOKEN if blank", text: $apiToken)
                        .textFieldStyle(.roundedBorder)
                    Toggle("Only cards missing prices or PSA 8", isOn: $apiOnlyMissing)
                        .font(.callout)
                    Button {
                        Task { await store.startFetchPricesAPI(token: apiToken, onlyMissing: apiOnlyMissing) }
                    } label: {
                        Text("Fetch from PriceCharting API").frame(maxWidth: .infinity)
                    }
                    .buttonStyle(.bordered)
                    .disabled(store.isJobRunning || !store.connectionStatus.isOnline)
                }
                .padding(.top, 6)
            }
            .font(.callout)
        }
    }

    private func thresholdField(_ label: String, text: Binding<String>, settingKey: String) -> some View {
        VStack(alignment: .leading, spacing: 3) {
            Text(label).font(.caption).foregroundStyle(.secondary)
            HStack(spacing: 8) {
                TextField(label, text: text)
                    .textFieldStyle(.roundedBorder)
                    #if os(iOS)
                    .keyboardType(.decimalPad)
                    #endif
                    .onSubmit { commitThreshold(settingKey, text.wrappedValue) }
                Button("Save") { commitThreshold(settingKey, text.wrappedValue) }
                    .buttonStyle(.bordered)
                    .controlSize(.small)
                    .disabled(!store.connectionStatus.isOnline)
            }
        }
    }

    private func commitThreshold(_ key: String, _ raw: String) {
        let num = Double(raw.trimmingCharacters(in: .whitespacesAndNewlines)) ?? 0
        Task { await store.updateSetting(key, value: max(0, num)) }
    }

    private func syncThresholdFields() {
        let s = store.state.settings
        keepValueText = s.keepValue.rounded() == s.keepValue ? String(Int(s.keepValue)) : String(s.keepValue)
        feeText = s.fee.rounded() == s.fee ? String(Int(s.fee)) : String(s.fee)
        minGainText = s.minGain.rounded() == s.minGain ? String(Int(s.minGain)) : String(s.minGain)
        readerURLText = s.readerURL
        readerModelText = s.readerModel
    }

    // MARK: - Condition & Backup

    private var conditionPanel: some View {
        SectionCard {
            panelHeader(title: "Condition & Centring", icon: "ruler.fill", tint: AppColors.info)
            Text("Measures front centring ratios, corner wear, and border marks, computes scan-allowed PSA grades, and flags duplicates.")
                .font(.caption)
                .foregroundStyle(.secondary)
            Toggle("Re-measure cards that were already measured", isOn: $assessRedo)
                .font(.callout)
            Button {
                Task { await store.startAssess(redo: assessRedo) }
            } label: {
                Text("Measure Condition").frame(maxWidth: .infinity)
            }
            .buttonStyle(.bordered)
            .disabled(store.isJobRunning || !store.connectionStatus.isOnline)
        }
    }

    private var backupPanel: some View {
        SectionCard {
            panelHeader(title: "Library Backup", icon: "externaldrive.fill", tint: .secondary)
            Text("Incrementally mirrors your library folder to an external drive or archive directory.")
                .font(.caption)
                .foregroundStyle(.secondary)

            HStack(spacing: 8) {
                TextField("/Volumes/Backup", text: $store.backupFolder)
                    .textFieldStyle(.roundedBorder)
                #if os(macOS)
                Button("Choose\u{2026}") {
                    if let folder = pickFolderMac(title: "Choose Backup Destination") {
                        store.backupFolder = folder
                    }
                }
                .buttonStyle(.bordered)
                #endif
            }

            Button {
                Task { await store.startBackup(folder: store.backupFolder) }
            } label: {
                Text("Back Up Library").frame(maxWidth: .infinity)
            }
            .buttonStyle(.bordered)
            .disabled(store.isJobRunning || !store.connectionStatus.isOnline)

            if !store.state.library.isEmpty {
                Text("Library: \(store.state.library)")
                    .font(.caption2)
                    .foregroundStyle(.secondary)
                    .textSelection(.enabled)
            }
        }
    }

    // MARK: - Platform-Specific Connection / Server Panels

    #if os(macOS)
    private var macServerPanel: some View {
        let isHealthy = server.backendMode == .remote ? store.connectionStatus.isOnline : server.status.isRunning
        return SectionCard(tint: isHealthy ? AppColors.accent : AppColors.warn) {
            HStack {
                panelHeader(
                    title: "Backend Server",
                    icon: server.backendMode == .remote ? "server.rack" : "desktopcomputer",
                    tint: isHealthy ? AppColors.accent : AppColors.warn
                )
                Spacer()
                PillBadge(
                    text: server.backendMode == .remote
                        ? (store.connectionStatus.isOnline ? "NAS Connected" : "NAS Offline")
                        : server.status.description,
                    tone: isHealthy ? .good : .warn,
                    compact: true
                )
            }

            Picker("Backend Mode", selection: Binding(
                get: { server.backendMode },
                set: { newMode in
                    if newMode == .remote {
                        macDiscovery.start()
                    } else {
                        macDiscovery.stop()
                    }
                    Task { await server.switchMode(newMode, store: store) }
                }
            )) {
                ForEach(LocalServerManager.BackendMode.allCases) { mode in
                    Text(mode.title).tag(mode)
                }
            }
            .pickerStyle(.segmented)

            if server.backendMode == .remote {
                Text("Connects to your always-on Card Grading container on the NAS. Works directly on home Wi-Fi and away via Tailscale.")
                    .font(.caption)
                    .foregroundStyle(.secondary)

                VStack(alignment: .leading, spacing: 3) {
                    Text("NAS / Tailscale URL").font(.caption).foregroundStyle(.secondary)
                    TextField(AppStore.defaultNASServerURL, text: $remoteURLDraft)
                        .textFieldStyle(.roundedBorder)
                }

                VStack(alignment: .leading, spacing: 3) {
                    Text("Optional access token").font(.caption).foregroundStyle(.secondary)
                    SecureField("Leave blank if no token is set", text: $remoteTokenDraft)
                        .textFieldStyle(.roundedBorder)
                }

                HStack(spacing: 8) {
                    Button(testingRemote ? "Connecting..." : "Test & Connect") {
                        Task { await testAndConnectRemote() }
                    }
                    .buttonStyle(.borderedProminent)
                    .tint(AppColors.accent)
                    .disabled(testingRemote || remoteURLDraft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)

                    if let webURL = APIClient.normalizeURLString(store.serverURLString) {
                        Button("Open Web UI") {
                            NSWorkspace.shared.open(webURL)
                        }
                        .buttonStyle(.bordered)
                    }
                }

                if let remoteStatusBanner {
                    Text(remoteStatusBanner)
                        .font(.caption)
                        .foregroundStyle(remoteStatusIsError ? AppColors.alert : AppColors.accent)
                }

                if !macDiscovery.servers.isEmpty {
                    VStack(alignment: .leading, spacing: 6) {
                        HStack {
                            Text("Discovered on Wi-Fi (Bonjour)")
                                .font(.caption.weight(.semibold))
                                .foregroundStyle(.secondary)
                            Spacer()
                            Button("Rescan") { macDiscovery.start() }
                                .font(.caption2)
                                .buttonStyle(.plain)
                                .foregroundStyle(AppColors.accent)
                        }
                        ForEach(macDiscovery.servers) { found in
                            HStack {
                                VStack(alignment: .leading, spacing: 1) {
                                    Text(found.name).font(.caption.weight(.semibold))
                                    Text(found.url.absoluteString)
                                        .font(.caption2.monospaced())
                                        .foregroundStyle(.secondary)
                                }
                                Spacer()
                                Button("Use") {
                                    remoteURLDraft = found.url.absoluteString
                                    Task { await testAndConnectRemote() }
                                }
                                .buttonStyle(.bordered)
                                .controlSize(.mini)
                            }
                        }
                    }
                    .padding(10)
                    .background(AppColors.chipBackground, in: RoundedRectangle(cornerRadius: 10, style: .continuous))
                }
            } else {
                Text("Runs the local Python/OpenCV/SANE scanning engine on this Mac (useful for direct USB Epson feeder scanning).")
                    .font(.caption)
                    .foregroundStyle(.secondary)

                VStack(alignment: .leading, spacing: 3) {
                    Text("Card library folder").font(.caption).foregroundStyle(.secondary)
                    HStack(spacing: 8) {
                        TextField("~/Documents/CardLibrary", text: $server.libraryPath)
                            .textFieldStyle(.roundedBorder)
                        Button("Choose\u{2026}") {
                            if let chosen = pickFolderMac(title: "Choose Card Library Folder") {
                                server.libraryPath = chosen
                            }
                        }
                        .buttonStyle(.bordered)
                    }
                }

                VStack(alignment: .leading, spacing: 3) {
                    Text("Backend command (card-grading-app)").font(.caption).foregroundStyle(.secondary)
                    TextField(".venv/bin/card-grading-app", text: $server.executablePath)
                        .textFieldStyle(.roundedBorder)
                }

                Toggle("Share with iPhone on Wi-Fi (Bonjour + LAN)", isOn: $server.shareOnLAN)
                    .font(.callout)

                VStack(alignment: .leading, spacing: 3) {
                    Text("Optional LAN access token").font(.caption).foregroundStyle(.secondary)
                    SecureField("Leave blank for open home Wi-Fi", text: $server.lanToken)
                        .textFieldStyle(.roundedBorder)
                }

                if server.shareOnLAN && !server.lanURLs.isEmpty {
                    VStack(alignment: .leading, spacing: 6) {
                        Text("iPhone Wi-Fi / Tailscale addresses")
                            .font(.caption.weight(.semibold))
                            .foregroundStyle(.secondary)
                        ForEach(server.lanURLs, id: \.self) { addr in
                            HStack {
                                Text(addr).font(.caption.monospaced()).textSelection(.enabled)
                                Spacer()
                                Button("Copy") {
                                    NSPasteboard.general.clearContents()
                                    NSPasteboard.general.setString(addr, forType: .string)
                                    store.showToast("Copied \(addr)")
                                }
                                .buttonStyle(.bordered)
                                .controlSize(.mini)
                            }
                        }
                    }
                    .padding(10)
                    .background(AppColors.chipBackground, in: RoundedRectangle(cornerRadius: 10, style: .continuous))
                }

                HStack(spacing: 8) {
                    Button("Restart Server") {
                        Task { await server.restart(store: store) }
                    }
                    .buttonStyle(.borderedProminent)
                    .tint(AppColors.accent)

                    Button("Stop Server") {
                        server.stop()
                    }
                    .buttonStyle(.bordered)
                    .disabled(!server.status.isRunning)
                }

                if !server.logLines.isEmpty {
                    DisclosureGroup("Server log (\(server.logLines.count) lines)", isExpanded: $showServerLogs) {
                        ScrollView {
                            Text(server.logLines.suffix(40).joined(separator: "\n"))
                                .font(.system(.caption2, design: .monospaced))
                                .foregroundStyle(.secondary)
                                .textSelection(.enabled)
                                .frame(maxWidth: .infinity, alignment: .leading)
                        }
                        .frame(maxHeight: 130)
                    }
                    .font(.caption)
                }
            }
        }
    }

    private func testAndConnectRemote() async {
        testingRemote = true
        remoteStatusBanner = nil
        defer { testingRemote = false }
        do {
            let ping = try await store.testConnection(urlString: remoteURLDraft, token: remoteTokenDraft)
            let ok = await server.connectRemote(url: remoteURLDraft, token: remoteTokenDraft, store: store)
            if ok {
                remoteStatusIsError = false
                remoteStatusBanner = "Connected to \(ping.libraryName) (\(ping.cards) cards)"
            } else {
                remoteStatusIsError = true
                remoteStatusBanner = ping.authRequired ? "Enter the server's access token." : "Could not load library state."
            }
        } catch {
            remoteStatusIsError = true
            remoteStatusBanner = error.localizedDescription
        }
    }
    #else
    private var iosConnectionPanel: some View {
        SectionCard(tint: store.connectionStatus.isOnline ? AppColors.accent : AppColors.warn) {
            HStack {
                panelHeader(title: "Server & Offline Cache", icon: "server.rack", tint: store.connectionStatus.isOnline ? AppColors.accent : AppColors.warn)
                Spacer()
                PillBadge(
                    text: store.connectionStatus.isOnline ? "Connected" : "Offline",
                    tone: store.connectionStatus.isOnline ? .good : .warn,
                    compact: true
                )
            }
            Text(store.serverURLString)
                .font(.caption.monospaced())
                .foregroundStyle(.secondary)
            Text("Cached thumbnails: \(store.cacheStats.cachedImages.formatted()) (\(store.cacheStats.formattedSize))")
                .font(.caption)
                .foregroundStyle(.secondary)

            Button {
                showConnectionSheet = true
            } label: {
                Label("Manage Server Connection & Offline Mode", systemImage: "server.rack")
                    .frame(maxWidth: .infinity)
                    .padding(.vertical, 4)
            }
            .buttonStyle(.borderedProminent)
            .tint(AppColors.accentProminent)
        }
    }
    #endif
}
