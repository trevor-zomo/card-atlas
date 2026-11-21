import CardGradingKit
import SwiftUI

#if os(macOS)
import AppKit
#else
import UIKit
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
    @State private var aiBatchForce: Bool = false
    @State private var embeddingRebuild: Bool = false
    @State private var keepValueText: String = "5"
    @State private var feeText: String = "25"
    @State private var minGainText: String = "50"
    @State private var priceCSVSource: String = ""
    @State private var priceYear: String = ""
    @State private var priceBrand: String = ""
    @State private var priceSport: String = "baseball"
    @State private var apiToken: String = ""
    @State private var apiOnlyMissing: Bool = true
    @State private var showServerLogs: Bool = false

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                scopeBar

                LazyVGrid(columns: [GridItem(.adaptive(minimum: 320), spacing: 16, alignment: .top)], spacing: 16) {
                    aiGradingEnginePanel
                    visualIndexHubPanel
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
        .onAppear { syncThresholdFields() }
        .task(id: "\(store.connectionStatus.isOnline)|\(store.keptCards.count)|\(store.cacheStats.cachedImages)") {
            await store.refreshVisionIndexStats()
            if store.connectionStatus.isOnline {
                await store.refreshAIStatus(notify: false)
            }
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

            Text("Applies to Read, Condition, AI Deep Inspect & PriceCharting API")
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

    // MARK: - AI Grading Engine & Local Apple Silicon MLX Hub

    private var aiGradingEnginePanel: some View {
        let status = store.aiStatus
        let hw = status?.hardware
        let reachableCount = status?.endpoints.filter(\.reachable).count ?? 0
        let inspectedCount = status?.inspectedCount ?? store.keptCards.filter(\.aiInspected).count
        let setupCmd = status?.mlxSetupCommand ?? hw?.recommendedMLX?.setupCommand ?? ""

        return SectionCard(tint: reachableCount > 0 ? AppColors.accent : AppColors.gold) {
            HStack {
                panelHeader(title: "AI Grading Engine", icon: "cpu.fill", tint: AppColors.accent)
                Spacer()
                if inspectedCount > 0 {
                    PillBadge(text: "\(inspectedCount) inspected", tone: .good, compact: true)
                }
                Button {
                    Task { await store.refreshAIStatus(notify: true) }
                } label: {
                    if store.isLoadingAIStatus {
                        ProgressView().controlSize(.mini)
                    } else {
                        Image(systemName: "arrow.clockwise")
                            .font(.caption.weight(.semibold))
                    }
                }
                .buttonStyle(.bordered)
                .controlSize(.mini)
                .disabled(store.isLoadingAIStatus || !store.connectionStatus.isOnline)
                .help("Probe local Apple Silicon MLX, Ollama, LM Studio & vLLM endpoints")
            }

            // Hardware Detection Row
            if let hw, !hw.cpuBrand.isEmpty || hw.ramGB > 0 {
                let ramText = hw.ramGB > 0 ? "\(Int(hw.ramGB.rounded())) GB" : ""
                let hwTitle = [
                    hw.cpuBrand.isEmpty ? hw.arch : hw.cpuBrand,
                    ramText.isEmpty ? nil : ramText,
                ].compactMap { $0 }.joined(separator: " \u{00b7} ")

                HStack(spacing: 10) {
                    ZStack {
                        RoundedRectangle(cornerRadius: 8, style: .continuous)
                            .fill((hw.isAppleSilicon ? AppColors.accent : AppColors.info).opacity(0.14))
                            .frame(width: 32, height: 32)
                        Image(systemName: hw.isAppleSilicon ? "apple.logo" : "desktopcomputer")
                            .font(.caption.weight(.bold))
                            .foregroundStyle(hw.isAppleSilicon ? AppColors.accent : AppColors.info)
                    }
                    VStack(alignment: .leading, spacing: 2) {
                        Text(hwTitle)
                            .font(.caption.weight(.bold))
                            .lineLimit(1)
                        let installed = hw.installedPackages.filter(\.value).map(\.key).sorted()
                        Text(installed.isEmpty
                             ? (hw.isAppleSilicon ? "Apple Silicon ready for MLX VLM" : "\(hw.os) (\(hw.arch))")
                             : "Installed: \(installed.joined(separator: ", "))")
                            .font(.caption2)
                            .foregroundStyle(.secondary)
                            .lineLimit(1)
                    }
                    Spacer(minLength: 0)
                    if hw.isAppleSilicon {
                        PillBadge(text: "Apple Silicon", tone: .good, compact: true)
                    }
                }
                .padding(10)
                .background(AppColors.chipBackground.opacity(0.75), in: RoundedRectangle(cornerRadius: 11, style: .continuous))
                .overlay {
                    RoundedRectangle(cornerRadius: 11, style: .continuous)
                        .strokeBorder(AppColors.hairline, lineWidth: 0.75)
                }
            }

            // Recommended Local MLX VLM Model + 1-Tap Copy Launch Command
            if let rec = hw?.recommendedMLX, !rec.model.isEmpty {
                VStack(alignment: .leading, spacing: 6) {
                    HStack(spacing: 6) {
                        Image(systemName: "sparkles")
                            .font(.caption2.weight(.bold))
                            .foregroundStyle(AppColors.gold)
                        Text("Recommended Local MLX Model")
                            .font(.caption2.weight(.bold))
                            .foregroundStyle(AppColors.gold)
                        Spacer()
                    }
                    Text(rec.label.isEmpty ? rec.model : rec.label)
                        .font(.caption.weight(.semibold))
                        .foregroundStyle(.primary)
                        .lineLimit(1)
                    if !rec.ramNote.isEmpty {
                        Text(rec.ramNote)
                            .font(.caption2)
                            .foregroundStyle(.secondary)
                    }
                    if !setupCmd.isEmpty {
                        VStack(alignment: .leading, spacing: 6) {
                            ScrollView(.horizontal, showsIndicators: false) {
                                Text(setupCmd)
                                    .font(.system(.caption2, design: .monospaced))
                                    .foregroundStyle(.primary.opacity(0.82))
                                    .textSelection(.enabled)
                                    .padding(.horizontal, 9)
                                    .padding(.vertical, 6)
                            }
                            .background(AppColors.chipBackground, in: RoundedRectangle(cornerRadius: 8, style: .continuous))
                            .overlay {
                                RoundedRectangle(cornerRadius: 8, style: .continuous)
                                    .strokeBorder(AppColors.hairline, lineWidth: 0.6)
                            }

                            Button {
                                copyTextToClipboard(setupCmd)
                                store.showToast("Copied MLX launch command")
                            } label: {
                                Label("Copy MLX Launch Command", systemImage: "doc.on.doc")
                                    .font(.caption.weight(.semibold))
                            }
                            .buttonStyle(.bordered)
                            .controlSize(.small)
                        }
                    }
                }
                .padding(10)
                .background(AppColors.gold.opacity(0.08), in: RoundedRectangle(cornerRadius: 11, style: .continuous))
                .overlay {
                    RoundedRectangle(cornerRadius: 11, style: .continuous)
                        .strokeBorder(AppColors.gold.opacity(0.24), lineWidth: 0.75)
                }
            }

            // Live Reachable Local & Cloud Endpoints
            if let status {
                VStack(alignment: .leading, spacing: 6) {
                    HStack {
                        Text("Endpoints & Cloud Providers")
                            .font(.caption.weight(.semibold))
                            .foregroundStyle(.secondary)
                        Spacer()
                        PillBadge(
                            text: reachableCount > 0 ? "\(reachableCount) live" : "Offline CV fallback",
                            tone: reachableCount > 0 ? .good : .neutral,
                            compact: true
                        )
                    }

                    ForEach(status.endpoints) { ep in
                        let isActive = !status.config.url.isEmpty && status.config.url == ep.url
                        HStack(spacing: 8) {
                            Circle()
                                .fill(ep.reachable ? AppColors.accent : Color.secondary.opacity(0.35))
                                .frame(width: 7, height: 7)
                            VStack(alignment: .leading, spacing: 1) {
                                HStack(spacing: 5) {
                                    Text(ep.kind.uppercased())
                                        .font(.system(size: 10, weight: .bold))
                                        .foregroundStyle(ep.reachable ? AppColors.accent : .secondary)
                                    Text(ep.url)
                                        .font(.caption2.monospaced())
                                        .foregroundStyle(.primary)
                                        .lineLimit(1)
                                }
                                if ep.reachable {
                                    let modelText = ep.models.first ?? "ready"
                                    Text("\(modelText) \u{00b7} \(Int(ep.latencyMs.rounded())) ms")
                                        .font(.caption2)
                                        .foregroundStyle(.secondary)
                                        .lineLimit(1)
                                }
                            }
                            Spacer(minLength: 4)
                            if ep.reachable {
                                Button(isActive ? "Active" : "Use") {
                                    var updated = status.config
                                    updated.provider = ep.kind
                                    updated.url = ep.url
                                    if let firstModel = ep.models.first, !firstModel.isEmpty {
                                        updated.model = firstModel
                                        updated.inspectModel = firstModel
                                    }
                                    Task { _ = await store.saveAIConfig(updated) }
                                }
                                .buttonStyle(.bordered)
                                .controlSize(.mini)
                                .disabled(isActive)
                            }
                        }
                        .padding(.horizontal, 9)
                        .padding(.vertical, 6)
                        .background(
                            ep.reachable ? AppColors.accent.opacity(0.08) : AppColors.chipBackground.opacity(0.5),
                            in: RoundedRectangle(cornerRadius: 8, style: .continuous)
                        )
                    }

                    FlowLayout(spacing: 6) {
                        cloudProviderPill("OpenAI", ready: status.cloudProviders.openai)
                        cloudProviderPill("Anthropic", ready: status.cloudProviders.anthropic)
                        cloudProviderPill("Gemini", ready: status.cloudProviders.gemini)
                    }
                    .padding(.top, 2)
                }
            } else if !store.connectionStatus.isOnline {
                Text("Connect to your Mac server to view local MLX hardware, live VLM endpoints, and run batch AI Deep Inspect.")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }

            Divider()

            Button {
                Task { await store.startBatchAIInspect(minScore: 35, limit: 25, force: aiBatchForce) }
            } label: {
                Label("AI Deep Inspect Top Opportunities", systemImage: "sparkles")
                    .font(.subheadline.weight(.semibold))
                    .frame(maxWidth: .infinity)
                    .padding(.vertical, 4)
            }
            .buttonStyle(.borderedProminent)
            .tint(AppColors.accentProminent)
            .disabled(store.isJobRunning || !store.connectionStatus.isOnline)

            Toggle("Re-inspect cards that already have an AI report", isOn: $aiBatchForce)
                .font(.caption)
        }
    }

    private func cloudProviderPill(_ name: String, ready: Bool) -> some View {
        PillBadge(
            text: ready ? "\(name) Ready" : "\(name) Key Unset",
            tone: ready ? .good : .neutral,
            systemImage: ready ? "checkmark.circle.fill" : "key",
            compact: true
        )
    }

    // MARK: - Visual Search Index & Offline Neural Engine Prints Hub

    private var visualIndexHubPanel: some View {
        let totalKept = store.keptCards.count
        let emb = store.aiStatus?.embeddings ?? .empty
        let visionStats = store.visionIndexStats

        return SectionCard(tint: AppColors.info) {
            panelHeader(title: "Visual Search & Card Show Index", icon: "square.stack.3d.up.fill", tint: AppColors.info)

            // 1. Server Visual Embedding Index
            VStack(alignment: .leading, spacing: 8) {
                HStack {
                    Text("Visual Embedding Index")
                        .font(.subheadline.weight(.semibold))
                    Spacer()
                    PillBadge(
                        text: "\(emb.indexed) / \(totalKept) indexed",
                        tone: emb.indexed > 0 && emb.indexed >= totalKept ? .good : (emb.indexed > 0 ? .info : .neutral),
                        compact: true
                    )
                }

                let embDetail: String = {
                    var parts: [String] = []
                    if !emb.backend.isEmpty { parts.append("Backend: \(emb.backend)") }
                    if emb.dim > 0 { parts.append("\(emb.dim)-dim vectors") }
                    return parts.isEmpty
                        ? "Powers instant similar-card retrieval and physical duplicate verification."
                        : parts.joined(separator: " \u{00b7} ") + " \u{00b7} Similar-card search & micro-verification."
                }()
                Text(embDetail)
                    .font(.caption)
                    .foregroundStyle(.secondary)

                Button {
                    Task { await store.startEmbeddingIndex(force: embeddingRebuild) }
                } label: {
                    Label("Build Visual Search Index", systemImage: "magnifyingglass.circle.fill")
                        .frame(maxWidth: .infinity)
                }
                .buttonStyle(.bordered)
                .disabled(store.isJobRunning || !store.connectionStatus.isOnline)

                Toggle("Rebuild all visual embeddings from scratch", isOn: $embeddingRebuild)
                    .font(.caption)
            }

            Divider()

            // 2. On-Device Apple Neural Engine FeaturePrints for Offline Card Shows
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

    private func copyTextToClipboard(_ text: String) {
        #if os(macOS)
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(text, forType: .string)
        #else
        UIPasteboard.general.string = text
        #endif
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

            DisclosureGroup("Model Server") {
                VStack(alignment: .leading, spacing: 8) {
                    Text("Server address").font(.caption).foregroundStyle(.secondary)
                    TextField("http://localhost:8001,http://localhost:8002", text: $store.modelURL)
                        .textFieldStyle(.roundedBorder)
                    Text("Model name").font(.caption).foregroundStyle(.secondary)
                    TextField("card-reader", text: $store.modelName)
                        .textFieldStyle(.roundedBorder)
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
        SectionCard(tint: server.status.isRunning ? AppColors.accent : AppColors.warn) {
            HStack {
                panelHeader(title: "Mac Engine & Wi-Fi", icon: "desktopcomputer", tint: server.status.isRunning ? AppColors.accent : AppColors.warn)
                Spacer()
                PillBadge(text: server.status.description, tone: server.status.isRunning ? .good : .warn, compact: true)
            }

            Text("Runs the local Python/OpenCV/SANE scanning engine and advertises this Mac to your iPhone over Wi-Fi (Bonjour).")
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
    #else
    private var iosConnectionPanel: some View {
        SectionCard(tint: store.connectionStatus.isOnline ? AppColors.accent : AppColors.warn) {
            HStack {
                panelHeader(title: "Mac & Offline Cache", icon: "wifi", tint: store.connectionStatus.isOnline ? AppColors.accent : AppColors.warn)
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
                Label("Manage Mac Connection & Offline Mode", systemImage: "wifi")
                    .frame(maxWidth: .infinity)
                    .padding(.vertical, 4)
            }
            .buttonStyle(.borderedProminent)
            .tint(AppColors.accentProminent)
        }
    }
    #endif
}
