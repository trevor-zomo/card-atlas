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

    @State private var keepValueText: String = "5"
    @State private var feeText: String = "25"
    @State private var minGainText: String = "50"
    @State private var readerURLText: String = ""
    @State private var readerModelText: String = ""
    @State private var graderURLText: String = ""
    @State private var priceCSVSource: String = ""
    @State private var priceYear: String = ""
    @State private var priceBrand: String = ""
    @State private var priceSport: String = "baseball"
    @State private var apiToken: String = ""
    @State private var apiOnlyMissing: Bool = true
    @State private var showServerLogs: Bool = false
    @State private var reviewPage: RescanPage?
    private struct PriceScope {
        let batch: String
        let source: String
        var label: String { batch.isEmpty ? "all boxes" : batch }
    }
    @State private var priceScope: PriceScope?
    #if os(macOS)
    @StateObject private var macDiscovery = BonjourDiscovery()
    @State private var remoteURLDraft: String = ""
    @State private var remoteTokenDraft: String = ""
    @State private var remoteTokenFilled: String = ""
    @State private var testingRemote: Bool = false
    @State private var remoteStatusBanner: String?
    @State private var remoteStatusIsError: Bool = false
    #endif

    @State private var collectionPage: CollectionPage?

    private var readerOnly: Bool {
        #if os(macOS)
        server.runningMacReaderOnly || store.state.identityQueue?.macReaderOnly == true
        #else
        store.state.identityQueue?.macReaderOnly == true
        #endif
    }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 24) {
                #if os(macOS)
                if !store.connectionStatus.isOnline { macServerPanel }
                #endif

                group("Label & score", note: "Review scans or run pending steps in the background.") {
                    if let activity = store.state.recentActivity, activity.cursor > 0 || !store.state.cards.isEmpty {
                        SectionCard(padding: 16) {
                            Text("Library history and scans").font(.heading)
                            Text("Undo edits, recover deleted cards or check the two sides of a scan.")
                                .font(.note).foregroundStyle(AppColors.muted)
                            FlowLayout(spacing: 8) {
                                if store.state.home?.inbox != nil {
                                    if store.state.home?.quickReview != nil {
                                        Button("Quick Review", systemImage: "checkmark.rectangle.stack") {
                                            collectionPage = .quick("")
                                        }
                                    }
                                    Button("Review inbox", systemImage: "checklist") { collectionPage = .inbox(.groups()) }
                                    Button("Import history", systemImage: "tray") { collectionPage = .inbox(.history) }
                                    Button("Boxes & binders", systemImage: "shippingbox") { collectionPage = .storage(.boxes) }
                                    Button("Pull list", systemImage: "list.bullet") { collectionPage = .storage(.pulls()) }
                                    if store.state.home?.gradingCenter != nil {
                                        Button("Grading center", systemImage: "checkmark.seal") {
                                            collectionPage = .grading()
                                        }
                                    }
                                }
                                if let pass = store.state.home?.cleanup {
                                    Button(pass.action, systemImage: "checklist") { collectionPage = .cleanup }
                                }
                                Button("Activity", systemImage: "clock.arrow.circlepath") { collectionPage = .history() }
                                if store.state.scanRepairs != nil && !store.state.cards.isEmpty {
                                    Button("Scan repair", systemImage: "viewfinder") { collectionPage = .repairs() }
                                }
                            }.buttonStyle(.tonal)
                        }.sheet(item: $collectionPage) { $0 }
                    }
                    if store.state.identityQueue != nil && !store.state.cards.isEmpty { IdentityReviewLink() }
                    if !store.state.cards.isEmpty { RescanCenterLink(showHistory: true) }
                    if store.state.cards.isEmpty {
                        SectionCard {
                            Text("Add a photo or scan to measure centering and corners. Then come back here to identify, price and grade cards.")
                                .font(.reading).foregroundStyle(AppColors.muted)
                            Button("Add your first card", systemImage: "plus") { store.selectedTab = .scan }
                                .buttonStyle(.primary)
                            if !readerOnly { automaticSteps }
                        }
                    } else {
                        pipelinePanel
                    }
                }

                group("Set up", note: "Choose how cards are identified and graded.") {
                    panelGrid {
                        if readerOnly {
                            SectionCard {
                                panelHeader(title: "Mac reader only", icon: "text.viewfinder")
                                Text("External models and automatic identification are off. For eligible saved pairs, open Identify cards and choose Read & price on Mac.")
                                    .font(.note).foregroundStyle(AppColors.muted)
                            }
                        } else {
                            modelServersPanel
                        }
                        gradingRulesPanel
                    }
                }

                group("Data", note: "Manage the price guide and back up your library.") {
                    panelGrid {
                        priceDataPanel
                        libraryPanel
                    }
                }

                group(deviceGroupTitle, note: "How this device looks, how it reaches the server, and what it keeps for when it cannot.") {
                    panelGrid {
                        appearancePanel
                        #if os(macOS)
                        if store.connectionStatus.isOnline { macServerPanel }
                        #else
                        iosConnectionPanel
                        #endif
                        setListsPanel
                        cardShowIndexPanel
                    }
                }
            }
            .frame(maxWidth: 1120)
            .frame(maxWidth: .infinity)
            .padding(16)
        }
        .background(AppColors.pageBackground)
        .sheet(item: $reviewPage) { RescanCenterView(initial: $0) }
        .confirmationDialog(
            "Replace prices in \(priceScope?.label ?? "this selection")?",
            isPresented: Binding(get: { priceScope != nil }, set: { if !$0 { priceScope = nil } }),
            titleVisibility: .visible, presenting: priceScope
        ) { scope in
            Button("Replace prices", role: .destructive) {
                Task {
                    guard scope.source == store.collectionSource, scope.batch == store.toolsBatch else {
                        store.showToast("The selection changed. Choose a box and try again.")
                        return
                    }
                    await store.startPrices(redo: true, batch: scope.batch)
                }
            }
            Button("Cancel", role: .cancel) {}
        } message: { _ in
            Text("This includes prices you typed in by hand. Cards without a guide match may lose their prices.")
        }
        .onAppear {
            syncSettingFields()
            #if os(macOS)
            remoteURLDraft = server.remoteServerURL
            remoteTokenDraft = server.remoteToken
            remoteTokenFilled = server.remoteToken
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
        .onChange(of: store.state.settings) { _, _ in syncSettingFields() }
    }

    private var deviceGroupTitle: String {
        #if os(macOS)
        "This Mac"
        #else
        "This device"
        #endif
    }

    // MARK: - Layout

    /// A group of panels under a heading that says what they are for.
    private func group<Content: View>(_ title: String, note: String, @ViewBuilder content: () -> Content) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            VStack(alignment: .leading, spacing: 2) {
                Text(title)
                    .font(.sectionTitle)
                Text(note)
                    .font(.item)
                    .foregroundStyle(AppColors.muted)
                    .fixedSize(horizontal: false, vertical: true)
            }
            content()
        }
    }

    private func panelGrid<Content: View>(@ViewBuilder content: () -> Content) -> some View {
        // two side by side in the Mac's window, one under the other on the phone
        LazyVGrid(columns: [GridItem(.adaptive(minimum: 380), spacing: 16, alignment: .top)], spacing: 16) {
            content()
        }
    }

    /// The title of a panel, with a small symbol for what it is about. The symbol is plain: a
    /// colour says how the panel stands (amber: something to see to), never which panel it is.
    private func panelHeader(title: String, icon: String, tone: BadgeTone = .neutral) -> some View {
        HStack(spacing: 10) {
            ZStack {
                RoundedRectangle(cornerRadius: 9, style: .continuous)
                    .fill(tone.soft)
                    .frame(width: 30, height: 30)
                Image(systemName: icon)
                    .font(.item.weight(.semibold))
                    .foregroundStyle(tone.tint)
            }
            Text(title)
                .font(.heading)
        }
    }

    private func fieldLabel(_ text: String) -> some View {
        Text(text)
            .font(.note.weight(.semibold))
            .foregroundStyle(AppColors.muted)
    }

    /// Whether a model server answers, as a dot with a few words.
    private func serverStatus(_ name: String, reachable: Bool?) -> some View {
        let (word, tone): (String, BadgeTone) = switch reachable {
        case true?: ("\(name) ready", .good)
        case false?: ("\(name) offline", .warn)
        case nil: ("\(name) not checked yet", .neutral)
        }
        return HStack(spacing: 6) {
            StatusDot(tone: tone)
            Text(word)
                .font(.note.weight(.medium))
                .foregroundStyle(AppColors.muted)
        }
        .accessibilityElement(children: .combine)
    }

    // MARK: - Label & Score: the Steps That Every Card Goes Through

    /// One step of what is done to a card after it is scanned.
    private struct PipelineStep: Identifiable {
        let id: String
        let number: Int
        let title: String
        let icon: String
        let what: String
        let run: String
        let redo: String
    }

    private static let steps: [PipelineStep] = [
        PipelineStep(
            id: "measure", number: 1, title: "Measure", icon: "ruler",
            what: "Preview centering, corner wear and changes to scan limits before saving.",
            run: "Preview", redo: "Preview every card in this selection"
        ),
        PipelineStep(
            id: "read", number: 2, title: "Read", icon: "text.viewfinder",
            what: "Identify the player, year, maker and card number from the scans.",
            run: "Read", redo: "Read every card again"
        ),
        PipelineStep(
            id: "price", number: 3, title: "Price", icon: "dollarsign.circle",
            what: "Match cards to the checklist and look up raw and graded prices in your guide.",
            run: "Price", redo: "Look up again, replacing prices typed in by hand"
        ),
        PipelineStep(
            id: "grade", number: 4, title: "AI grade", icon: "rosette",
            what: "Estimate the likelihood of each PSA grade using both sides and the corners.",
            run: "AI grade", redo: "Grade eligible cards again"
        ),
    ]

    /// The step that the running job of the work lane is at; `nil` when none runs or it says none.
    private var runningStep: String? {
        guard let job = store.jobs.work, job.isRunning else { return nil }
        if !job.step.isEmpty { return job.step }
        // a tool that names no step, and a server from before jobs named theirs
        for (name, step) in [("Prices", "price"), ("Assess", "measure"), ("Identify", "read"), ("AI grade", "grade")]
        where job.name.hasPrefix(name) {
            return step
        }
        return nil
    }

    /// Why the steps cannot be started right now; `nil` when they can.
    private var toolsBlockedReason: String? {
        if !store.connectionStatus.isOnline {
            return "Offline. Connect to the server to run these."
        }
        if store.toolsBatchMissing {
            return "The selected box is unavailable. Choose another box or select All boxes."
        }
        if store.isReadingOnDevice {
            return "Reading cards on this \(store.deviceReaderName). The steps can be started again when it is done."
        }
        guard store.isWorkLaneBusy else { return nil }
        let running = [store.jobs.work, store.jobs.scan].compactMap { $0 }.first(where: \.isRunning)
        return "\u{201C}\(running?.name ?? "A job")\u{201D} is running. The steps can be started again when it is done."
    }

    private var scopedCards: [Card] {
        store.toolsBatch.isEmpty ? store.state.cards : store.state.cards.filter { $0.batch == store.toolsBatch }
    }

    /// "1,096 done · 149 waiting": how a step stands for the cards of the chosen box.
    private func standing(of step: PipelineStep) -> (text: String, waiting: Int) {
        let cards = scopedCards
        let kept = cards.filter { !CardLogic.isRescan($0) }
        func counted(_ done: Int, _ word: String, waiting: Int) -> (String, Int) {
            let parts = ["\(done.formatted()) \(word)", waiting > 0 ? "\(waiting.formatted()) waiting" : nil].compactMap { $0 }
            return (parts.joined(separator: " \u{00b7} "), waiting)
        }
        switch step.id {
        case "measure":
            return counted(
                kept.filter { !$0.cornersSeen.isEmpty }.count, "measured",
                waiting: store.waitingCount(step: "measure", batch: store.toolsBatch)
            )
        case "read":
            return counted(
                cards.filter { !$0.unread }.count, "read",
                waiting: store.waitingCount(step: "read", batch: store.toolsBatch)
            )
        case "price":
            let known = kept.filter { !$0.year.isEmpty && !$0.brand.isEmpty && !$0.cardNumber.isEmpty }.count
            let priced = kept.filter(CardLogic.hasAnyPrice).count
            return ("\(priced.formatted()) of \(known.formatted()) identified cards have prices", 0)
        default:
            return counted(
                kept.filter(\.hasAIGrade).count, "graded",
                waiting: store.waitingCount(step: "grade", batch: store.toolsBatch)
            )
        }
    }

    private func inSelectedBox(_ operation: @escaping @MainActor () async -> Void) {
        let source = store.collectionSource
        let batch = store.toolsBatch
        Task { @MainActor in
            guard source == store.collectionSource, batch == store.toolsBatch, !store.toolsBatchMissing else {
                store.showToast("The selection changed. Choose a box and try again.")
                return
            }
            await operation()
        }
    }

    private func start(_ step: PipelineStep, redo: Bool) {
        if step.id == "measure" {
            reviewPage = .preview(redo ? .all(batch: store.toolsBatch) : .waiting(batch: store.toolsBatch))
            return
        }
        inSelectedBox {
            switch step.id {
            case "read": await store.startIdentify(redo: redo)
            case "price": await store.startPrices(redo: redo)
            default: await store.startAIGrade(redo: redo)
            }
        }
    }

    private var automaticSteps: some View {
        Toggle(isOn: Binding(
            get: { store.state.settings.auto },
            set: { newValue in Task { await store.updateSetting("auto", value: newValue) } }
        )) {
            VStack(alignment: .leading, spacing: 2) {
                Text("Automatically identify and grade new cards in all boxes")
                    .font(.reading.weight(.medium))
                Text(store.state.settings.auto
                     ? "You can keep scanning while the steps run."
                     : "New cards are still measured. Run the other steps here when you’re ready.")
                    .font(.note)
                    .foregroundStyle(AppColors.muted)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        .tint(AppColors.accentFill)
        .disabled(!store.connectionStatus.isOnline)
    }

    private var pipelinePanel: some View {
        let blocked = toolsBlockedReason
        let waiting = store.queue
        let stale = store.state.olderMeasurementCount(batch: store.toolsBatch)

        return SectionCard(spacing: 14) {
            // which cards, and whether it happens by itself
            ViewThatFits(in: .horizontal) {
                HStack(alignment: .center, spacing: 12) {
                    scopePicker
                    Spacer(minLength: 12)
                    if !readerOnly { runEverything(blocked: blocked != nil).fixedSize() }
                }
                // (on a phone, and with large type, the button goes under the box and may wrap)
                VStack(alignment: .leading, spacing: 10) {
                    scopePicker
                    if !readerOnly { runEverything(blocked: blocked != nil) }
                }
            }

            if !readerOnly { automaticSteps }

            if let blocked {
                Label(blocked, systemImage: store.connectionStatus.isOnline ? "hourglass" : "wifi.slash")
                    .font(.note.weight(.medium))
                    .foregroundStyle(AppColors.warn)
                    .fixedSize(horizontal: false, vertical: true)
            } else if readerOnly {
                Label("Review saved pairs in Identify cards. External models and price downloads are off.", systemImage: "desktopcomputer")
                    .font(.note.weight(.medium))
                    .foregroundStyle(AppColors.muted)
                    .fixedSize(horizontal: false, vertical: true)
            } else if store.toolsBatch.isEmpty, let waiting, waiting.cards > 0 {
                Label(
                    Activity.waitingPhrase(waiting) + (Activity.waitingBreakdown(waiting.waiting).isEmpty
                        ? "." : ": " + Activity.waitingBreakdown(waiting.waiting) + "."),
                    systemImage: "clock"
                )
                .font(.note.weight(.medium))
                .foregroundStyle(AppColors.muted)
                .fixedSize(horizontal: false, vertical: true)
            }

            if stale > 0 {
                VStack(alignment: .leading, spacing: 8) {
                    Label("\(stale.formatted()) \(stale == 1 ? "card has" : "cards have") older measurements.", systemImage: "ruler")
                        .font(.note.weight(.medium))
                        .foregroundStyle(AppColors.muted)
                    Button("Preview changes") { reviewPage = .preview(.stale(batch: store.toolsBatch)) }
                        .buttonStyle(.tonal)
                        .disabled(blocked != nil)
                }
            }

            VStack(spacing: 0) {
                ForEach(Self.steps.filter { !readerOnly || $0.id == "measure" || $0.id == "price" }) { step in
                    Divider()
                    stepRow(step, blocked: blocked != nil)
                        .padding(.vertical, 12)
                }
            }
        }
    }

    private var scopePicker: some View {
        HStack(spacing: 8) {
            Image(systemName: "shippingbox")
                .font(.item)
                .foregroundStyle(AppColors.muted)
            Text("Box")
                .font(.item.weight(.semibold))
            Picker("Box", selection: $store.toolsBatch) {
                Text("All boxes").tag("")
                if store.toolsBatchMissing {
                    Text("\(store.toolsBatch) (unavailable)").tag(store.toolsBatch)
                }
                ForEach(store.batches, id: \.self) { batch in
                    let n = store.state.cards.filter { $0.batch == batch }.count
                    Text("\(batch) (\(n.formatted()))").tag(batch)
                }
            }
            .labelsHidden()
            #if os(macOS)
            .frame(maxWidth: 220)
            .fixedSize()
            #endif
        }
    }

    private func runEverything(blocked: Bool) -> some View {
        HStack(spacing: 6) {
            Button {
                inSelectedBox { await store.startProcess(redo: false) }
            } label: {
                Label("Run all steps", systemImage: "play.fill")
            }
            .buttonStyle(.primary)
            .disabled(blocked)

            moreMenu(blocked: blocked) {
                Button("Run everything, reading every card again") {
                    inSelectedBox { await store.startProcess(redo: true) }
                }
            }
        }
    }

    /// The menu beside a button, for the less usual way of running it.
    private func moreMenu<Items: View>(blocked: Bool, @ViewBuilder items: () -> Items) -> some View {
        Menu {
            items()
        } label: {
            Image(systemName: "ellipsis")
                .font(.item.weight(.semibold))
                .foregroundStyle(AppColors.muted)
                .frame(width: 30, height: 30)
                .background(AppColors.chipBackground, in: Circle())
                .opacity(blocked ? 0.45 : 1)
                .contentShape(Circle())
        }
        .buttonStyle(.plain)
        #if os(macOS)
        .menuStyle(.button)
        .menuIndicator(.hidden)
        #endif
        .fixedSize()
        .disabled(blocked)
        .accessibilityLabel("More ways to run this")
    }

    private func stepRow(_ step: PipelineStep, blocked: Bool) -> some View {
        let runningOnDevice = step.id == "read" && store.isReadingOnDevice
        let running = runningStep == step.id || runningOnDevice
        let stood = standing(of: step)
        let missing = step.id == "grade" && store.connectionStatus.isOnline && store.state.grader == nil

        return ViewThatFits(in: .horizontal) {
            HStack(alignment: .top, spacing: 12) {
                stepWords(step, running: running, runningOnDevice: runningOnDevice, stood: stood, missing: missing)
                Spacer(minLength: 12)
                stepButtons(step, stood: stood, runningOnDevice: runningOnDevice, blocked: blocked || missing)
            }
            VStack(alignment: .leading, spacing: 10) {
                stepWords(step, running: running, runningOnDevice: runningOnDevice, stood: stood, missing: missing)
                stepButtons(step, stood: stood, runningOnDevice: runningOnDevice, blocked: blocked || missing)
                    .padding(.leading, 40)
            }
        }
    }

    private func stepWords(
        _ step: PipelineStep,
        running: Bool,
        runningOnDevice: Bool,
        stood: (text: String, waiting: Int),
        missing: Bool
    ) -> some View {
        HStack(alignment: .top, spacing: 12) {
            ZStack {
                Circle()
                    .fill(running ? AppColors.accentFill : AppColors.chipBackground)
                    .frame(width: 28, height: 28)
                Text("\(step.number)")
                    .font(.item.weight(.bold).monospacedDigit())
                    .foregroundStyle(running ? Color.white : AppColors.muted)
            }
            .accessibilityHidden(true)

            VStack(alignment: .leading, spacing: 4) {
                HStack(spacing: 6) {
                    Image(systemName: step.icon)
                        .font(.item.weight(.semibold))
                        .foregroundStyle(running ? AppColors.accent : AppColors.muted)
                    Text(step.title)
                        .font(.heading)
                }
                Text(step.what)
                    .font(.note)
                    .foregroundStyle(AppColors.muted)
                    .fixedSize(horizontal: false, vertical: true)

                if runningOnDevice, let progress = store.deviceReadProgress {
                    HStack(spacing: 6) {
                        ProgressView().controlSize(.small)
                        Text("Reading \(min(progress.done, progress.total).formatted()) of \(progress.total.formatted()) on \(store.deviceReaderName)")
                            .font(.note.weight(.semibold))
                            .foregroundStyle(AppColors.accent)
                    }
                    if progress.total > 0 {
                        ThinProgressBar(fraction: Double(progress.done) / Double(progress.total))
                            .frame(maxWidth: 320)
                    }
                } else if running, let job = store.jobs.work {
                    HStack(spacing: 6) {
                        ProgressView().controlSize(.small)
                        Text(Activity.stepText(step.id, done: job.done, total: job.total) ?? "Running")
                            .font(.note.weight(.semibold))
                            .foregroundStyle(AppColors.accent)
                    }
                    if let fraction = job.progressFraction {
                        ThinProgressBar(fraction: fraction)
                            .frame(maxWidth: 320)
                    }
                } else if missing {
                    Text("This server has no AI grader yet. It comes with its next update.")
                        .font(.note.weight(.medium))
                        .foregroundStyle(AppColors.muted)
                } else {
                    FlowLayout(spacing: 10, rowSpacing: 4) {
                        Text(stood.text)
                            .font(.note.weight(.semibold).monospacedDigit())
                            .foregroundStyle(stood.waiting > 0 ? AppColors.warn : AppColors.ink)
                        if step.id == "read", store.connectionStatus.isOnline, let reader = store.state.reader {
                            serverStatus("Card reader", reachable: reader.reachable)
                        }
                        if step.id == "grade", store.connectionStatus.isOnline, let grader = store.state.grader {
                            serverStatus("AI grader", reachable: grader.reachable)
                        }
                    }
                }
            }
        }
        .frame(minWidth: 230, alignment: .leading)
    }

    private func stepButtons(
        _ step: PipelineStep,
        stood: (text: String, waiting: Int),
        runningOnDevice: Bool,
        blocked: Bool
    ) -> some View {
        let showDeviceFallback = step.id == "read"
            && store.state.reader?.reachable == false
            && stood.waiting > 0
            && !runningOnDevice

        return HStack(spacing: 6) {
            if runningOnDevice {
                Button("Stop") {
                    store.cancelDeviceRead()
                }
                .buttonStyle(.tonal)
                #if os(iOS)
                .controlSize(.small)
                #endif
            } else {
                if showDeviceFallback {
                    Button("Read on \(store.deviceReaderName)") {
                        store.startDeviceRead(batch: store.toolsBatch)
                    }
                    .buttonStyle(.primary)
                    #if os(iOS)
                    .controlSize(.small)
                    #endif
                    .disabled(blocked || !store.canReadOnDevice)
                }

                Button(step.run) {
                    start(step, redo: false)
                }
                .buttonStyle(.tonal)
                #if os(iOS)
                // (four of them under one another: the small size keeps the steps from reading as a column of buttons)
                .controlSize(.small)
                #endif
                .disabled(blocked || (step.id == "grade" && !scopedCards.contains {
                    store.canBatchAIGrade(for: $0) && (!$0.hasAIGrade || $0.aiProbMap.isEmpty)
                }))

                moreMenu(blocked: blocked || (step.id == "grade" && !scopedCards.contains { store.canBatchAIGrade(for: $0) })) {
                    if step.id == "read" {
                        Button("Read unread cards on this \(store.deviceReaderName)") {
                            store.startDeviceRead(batch: store.toolsBatch)
                        }
                        .disabled(stood.waiting == 0 || !store.canReadOnDevice)
                    }
                    Button(step.redo) {
                        if step.id == "price" {
                            priceScope = PriceScope(batch: store.toolsBatch, source: store.collectionSource)
                        } else {
                            start(step, redo: true)
                        }
                    }
                }
            }
        }
        .fixedSize()
    }

    // MARK: - Model Servers

    /// The card reader and the AI grader: where they are, and whether they answer. Both are the
    /// library's settings on the server, not this device's.
    private var modelServersPanel: some View {
        let settings = store.state.settings
        let reader = store.state.reader
        let grader = store.state.grader
        let readerChanged = readerURLText.trimmingCharacters(in: .whitespaces) != settings.readerURL
            || readerModelText.trimmingCharacters(in: .whitespaces) != settings.readerModel
        let graderChanged = graderURLText.trimmingCharacters(in: .whitespaces) != settings.graderURL

        return SectionCard {
            panelHeader(title: "Model servers", icon: "cpu")

            // the card reader
            VStack(alignment: .leading, spacing: 8) {
                HStack(alignment: .firstTextBaseline) {
                    Text("Card reader")
                        .font(.item.weight(.semibold))
                    Spacer(minLength: 8)
                    serverStatus("Reader", reachable: reader?.reachable)
                }
                Text("Reads player, year, maker and number from the scans.")
                    .font(.note)
                    .foregroundStyle(AppColors.muted)

                fieldLabel("Address")
                TextField(store.state.defaults.readerURL.isEmpty ? "http://localhost:8001" : store.state.defaults.readerURL, text: $readerURLText)
                    .fieldSurface()
                    #if os(iOS)
                    .textInputAutocapitalization(.never)
                    .autocorrectionDisabled()
                    .keyboardType(.URL)
                    #endif
                    .onSubmit { saveReader() }
                fieldLabel("Model name")
                TextField(store.state.defaults.readerModel.isEmpty ? "card-reader" : store.state.defaults.readerModel, text: $readerModelText)
                    .fieldSurface()
                    #if os(iOS)
                    .textInputAutocapitalization(.never)
                    .autocorrectionDisabled()
                    #endif
                    .onSubmit { saveReader() }

                serverFooter(
                    detail: reader?.detail ?? "", checkedAt: reader?.checkedAt ?? "",
                    note: "Several addresses, separated by commas, share the work.",
                    changed: readerChanged, checking: store.isCheckingReader,
                    save: saveReader, check: { Task { await store.checkReader(notify: true) } }
                )

                if reader?.reachable == false && store.unreadCount > 0 && store.connectionStatus.isOnline {
                    let message = HStack(alignment: .top, spacing: 10) {
                        Image(systemName: "text.viewfinder")
                            .font(.item.weight(.semibold))
                            .foregroundStyle(AppColors.accent)
                            .padding(.top, 2)
                        Text("Read \(Activity.cards(store.unreadCount)) on this \(store.deviceReaderName) with Apple Vision while the server is away.")
                            .font(.note)
                            .foregroundStyle(AppColors.ink)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    let fallbackButton = Group {
                        if store.isReadingOnDevice {
                            Button("Stop") { store.cancelDeviceRead() }
                                .buttonStyle(.tonal)
                                .controlSize(.small)
                        } else {
                            Button("Read on \(store.deviceReaderName)") {
                                store.startDeviceRead()
                            }
                            .buttonStyle(.primary)
                            .controlSize(.small)
                            .disabled(!store.canReadOnDevice)
                        }
                    }
                    .fixedSize()

                    ViewThatFits(in: .horizontal) {
                        HStack(alignment: .center, spacing: 10) {
                            message
                            Spacer(minLength: 6)
                            fallbackButton
                        }
                        VStack(alignment: .leading, spacing: 8) {
                            message
                            fallbackButton
                                .padding(.leading, 26)
                        }
                    }
                    .padding(10)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .background(AppColors.accentSoft, in: RoundedRectangle(cornerRadius: 10, style: .continuous))
                }
            }

            Divider()

            // the AI grader
            VStack(alignment: .leading, spacing: 8) {
                HStack(alignment: .firstTextBaseline) {
                    Text("AI grader")
                        .font(.item.weight(.semibold))
                    Spacer(minLength: 8)
                    if grader != nil || !store.connectionStatus.isOnline {
                        serverStatus("Grader", reachable: grader?.reachable)
                    }
                }
                if grader == nil && store.connectionStatus.isOnline {
                    Text("This server has no AI grader yet. It comes with its next update.")
                        .font(.note)
                        .foregroundStyle(AppColors.muted)
                } else {
                    Text("Estimates a PSA grade from 1 to 10 for each card, from its scans.")
                        .font(.note)
                        .foregroundStyle(AppColors.muted)

                    fieldLabel("Address")
                    TextField(store.state.defaults.graderURL.isEmpty ? "http://localhost:8010" : store.state.defaults.graderURL, text: $graderURLText)
                        .fieldSurface()
                        #if os(iOS)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                        .keyboardType(.URL)
                        #endif
                        .onSubmit { saveGrader() }

                    if let grader, grader.reachable == true {
                        let facts = [
                            grader.model.isEmpty ? nil : grader.model,
                            grader.bestValMae.map { "off by \(String(format: "%.2f", $0)) of a grade on average, on cards it was not trained on" },
                            grader.epoch.map { "epoch \($0)" },
                        ].compactMap { $0 }
                        if !facts.isEmpty {
                            Text(facts.joined(separator: " \u{00b7} "))
                                .font(.note)
                                .foregroundStyle(AppColors.ink)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                    }

                    serverFooter(
                        detail: grader?.reachable == true ? "" : (grader?.detail ?? ""), checkedAt: grader?.checkedAt ?? "",
                        note: "",
                        changed: graderChanged, checking: store.isCheckingGrader,
                        save: saveGrader, check: { Task { await store.checkGrader(notify: true) } }
                    )
                }
            }

            Text("Both addresses are saved with the library on the server, for every device.")
                .font(.fine)
                .foregroundStyle(AppColors.muted)
                .fixedSize(horizontal: false, vertical: true)
        }
    }

    /// Under a model server's fields: what it last said, and the buttons that save and check it.
    private func serverFooter(
        detail: String,
        checkedAt: String,
        note: String,
        changed: Bool,
        checking: Bool,
        save: @escaping () -> Void,
        check: @escaping () -> Void
    ) -> some View {
        let checked = CardLogic.shortServerTime(checkedAt)
        let said = detail.isEmpty || detail.hasSuffix(".") ? detail : detail + "."
        let facts = [said, checked.isEmpty ? "" : "Checked \(checked).", note].filter { !$0.isEmpty }

        return HStack(alignment: .center, spacing: 8) {
            if !facts.isEmpty {
                Text(facts.joined(separator: " "))
                    .font(.fine)
                    .foregroundStyle(AppColors.muted)
                    .lineLimit(4)
                    .fixedSize(horizontal: false, vertical: true)
            }
            Spacer(minLength: 4)
            if changed {
                Button("Save", action: save)
                    .buttonStyle(.primary)
                    .controlSize(.small)
                    .disabled(!store.connectionStatus.isOnline)
            }
            Button(checking ? "Checking\u{2026}" : "Check", action: check)
                .buttonStyle(.tonal)
                .controlSize(.small)
                .disabled(checking || !store.connectionStatus.isOnline)
        }
    }

    private func saveReader() {
        Task { await store.saveReader(url: readerURLText, model: readerModelText) }
    }

    private func saveGrader() {
        Task { await store.saveGrader(url: graderURLText) }
    }

    // MARK: - Grading Rules

    private var gradingRulesPanel: some View {
        SectionCard {
            panelHeader(title: "Grading rules", icon: "scalemass")

            Text("A card is worth grading when what it sells for in the grade that its scans allow, less the fee and what it sells for as it is, comes to at least the least gain. One that only pays a grade higher is listed as a long shot.")
                .font(.note)
                .foregroundStyle(AppColors.muted)
                .fixedSize(horizontal: false, vertical: true)

            ruleField(
                "Grading fee per card", note: "What it costs to have one card graded.",
                text: $feeText, key: "fee", saved: store.state.settings.fee
            )
            ruleField(
                "Least gain to send a card in", note: "What grading has to earn after the fee.",
                text: $minGainText, key: "min_gain", saved: store.state.settings.minGain
            )
            ruleField(
                "Set a card aside from", note: "Cards that sell for this much or more are listed to be pulled from the stack.",
                text: $keepValueText, key: "keep_value", saved: store.state.settings.keepValue
            )
        }
    }

    /// One figure of the rules, in dollars: it is saved when it is committed, or with its button.
    private func ruleField(_ label: String, note: String, text: Binding<String>, key: String, saved: Double) -> some View {
        let typed = Double(text.wrappedValue.trimmingCharacters(in: .whitespacesAndNewlines))
        let changed = typed != saved

        return HStack(alignment: .center, spacing: 10) {
            VStack(alignment: .leading, spacing: 2) {
                Text(label)
                    .font(.reading.weight(.medium))
                Text(note)
                    .font(.note)
                    .foregroundStyle(AppColors.muted)
                    .fixedSize(horizontal: false, vertical: true)
            }
            Spacer(minLength: 8)
            if changed {
                Button("Save") { commitRule(key, text.wrappedValue) }
                    .buttonStyle(.primary)
                    .controlSize(.small)
                    .disabled(!store.connectionStatus.isOnline || typed == nil)
            }
            HStack(spacing: 3) {
                Text("$")
                    .font(.reading)
                    .foregroundStyle(AppColors.muted)
                TextField(label, text: text)
                    .multilineTextAlignment(.trailing)
                    .fieldSurface()
                    .frame(width: 84)
                    #if os(iOS)
                    .keyboardType(.decimalPad)
                    #endif
                    .onSubmit { commitRule(key, text.wrappedValue) }
                    .labelsHidden()
            }
        }
    }

    private func commitRule(_ key: String, _ raw: String) {
        guard let number = Double(raw.trimmingCharacters(in: .whitespacesAndNewlines)) else { return }
        Task { await store.updateSetting(key, value: max(0, number)) }
    }

    private func syncSettingFields() {
        let s = store.state.settings
        func plain(_ amount: Double) -> String {
            amount.rounded() == amount ? String(Int(amount)) : String(amount)
        }
        keepValueText = plain(s.keepValue)
        feeText = plain(s.fee)
        minGainText = plain(s.minGain)
        readerURLText = s.readerURL
        readerModelText = s.readerModel
        graderURLText = s.graderURL
    }

    // MARK: - Price Data

    private var priceDataPanel: some View {
        let db = store.state.priceDb
        let source = priceCSVSource.trimmingCharacters(in: .whitespacesAndNewlines)
        let download = readerOnly && URLComponents(string: source)?.scheme != nil
        let blocked = !store.canRunTools

        return SectionCard {
            panelHeader(title: "Price data", icon: "tablecells")

            Text(db.guideRows > 0
                 ? "\(db.guideRows.formatted()) prices of \(db.sets) \(db.sets == 1 ? "set" : "sets") are in the library\u{2019}s price database, \(db.psa8Rows.formatted()) of them with a PSA 8 price."
                 : "The library\u{2019}s price database is empty. Import a price guide to price the cards.")
                .font(.note.weight(.medium))
                .foregroundStyle(AppColors.ink)
                .fixedSize(horizontal: false, vertical: true)
            let facts = [
                db.checklistRows > 0 ? "\(db.checklistRows.formatted()) cards are on the set lists." : "",
                db.lastImport.isEmpty ? "" : "Last import: \(db.lastImport).",
            ].filter { !$0.isEmpty }
            if !facts.isEmpty {
                Text(facts.joined(separator: " "))
                    .font(.note)
                    .foregroundStyle(AppColors.muted)
            }

            DisclosureGroup("Import a price guide (CSV)") {
                VStack(alignment: .leading, spacing: 8) {
                    Text(readerOnly
                         ? "Use a CSV file on the library Mac. Downloads are off in Mac reader mode."
                         : "A CSV from SportsCardsPro or PriceCharting: a file on the server, or an address to download it from.")
                        .font(.note)
                        .foregroundStyle(AppColors.muted)
                        .fixedSize(horizontal: false, vertical: true)
                    fieldLabel(readerOnly ? "Local file path" : "File or address")
                    TextField("~/Downloads/price-guide.csv", text: $priceCSVSource)
                        .fieldSurface()
                        #if os(iOS)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                        #endif

                    HStack(spacing: 8) {
                        VStack(alignment: .leading, spacing: 3) {
                            fieldLabel("Year (optional)")
                            TextField("1975", text: $priceYear).fieldSurface()
                        }
                        VStack(alignment: .leading, spacing: 3) {
                            fieldLabel("Maker (optional)")
                            TextField("Topps Mini", text: $priceBrand).fieldSurface()
                        }
                    }

                    HStack(spacing: 8) {
                        fieldLabel("Sport")
                        Picker("Sport", selection: $priceSport) {
                            Text("Baseball").tag("baseball")
                            Text("Basketball").tag("basketball")
                            Text("Football").tag("football")
                            Text("Hockey").tag("hockey")
                            Text("All sports").tag("all")
                        }
                        .labelsHidden()
                        .fixedSize()
                        Spacer(minLength: 0)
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
                        Text("Import the price guide").frame(maxWidth: .infinity)
                    }
                    .buttonStyle(.tonal)
                    .disabled(blocked || source.isEmpty || download)
                }
                .padding(.top, 8)
            }
            .font(.reading)

            DisclosureGroup("Fetch prices from the PriceCharting API") {
                VStack(alignment: .leading, spacing: 8) {
                    Text("Asks PriceCharting (SportsCardsPro) for the cards of \(store.toolsBatch.isEmpty ? "every box" : store.toolsBatch), one by one. It needs a paid token."
                         + (db.hasToken ? " The server has one set (PRICECHARTING_TOKEN)." : ""))
                        .font(.note)
                        .foregroundStyle(AppColors.muted)
                        .fixedSize(horizontal: false, vertical: true)
                    fieldLabel("API token")
                    SecureField(db.hasToken ? "Leave empty to use the server\u{2019}s" : "Your PriceCharting token", text: $apiToken)
                        .fieldSurface()
                    Toggle("Only cards without prices or without a PSA 8 price", isOn: $apiOnlyMissing)
                        .font(.reading)
                        .tint(AppColors.accentFill)
                    Button {
                        inSelectedBox { await store.startFetchPricesAPI(token: apiToken, onlyMissing: apiOnlyMissing) }
                    } label: {
                        Text("Fetch from the API").frame(maxWidth: .infinity)
                    }
                    .buttonStyle(.tonal)
                    .disabled(blocked || store.toolsBatchMissing || (apiToken.isEmpty && !db.hasToken))
                }
                .padding(.top, 8)
            }
            .font(.reading)
            .disabled(readerOnly)

            if blocked, let reason = toolsBlockedReason {
                Text(reason)
                    .font(.fine)
                    .foregroundStyle(AppColors.muted)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
    }

    // MARK: - Library

    private var libraryPanel: some View {
        SectionCard {
            panelHeader(title: "Library", icon: "externaldrive")

            if !store.state.library.isEmpty {
                VStack(alignment: .leading, spacing: 2) {
                    fieldLabel("Where it is, on the server")
                    Text(store.state.library)
                        .font(.note.monospaced())
                        .foregroundStyle(AppColors.ink)
                        .textSelection(.enabled)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            Text("\(store.libraryCardCount.formatted()) cards in \(store.batches.count) \(store.batches.count == 1 ? "box" : "boxes").")
                .font(.note)
                .foregroundStyle(AppColors.muted)

            Divider()

            Text("Back up")
                .font(.item.weight(.semibold))
            Text("Copies the library (the scans, the catalogue, the price database) to a folder on the server, such as an external drive. Only what has changed is copied.")
                .font(.note)
                .foregroundStyle(AppColors.muted)
                .fixedSize(horizontal: false, vertical: true)

            HStack(spacing: 8) {
                TextField("/Volumes/Backup", text: $store.backupFolder)
                    .fieldSurface()
                    #if os(iOS)
                    .textInputAutocapitalization(.never)
                    .autocorrectionDisabled()
                    #endif
                #if os(macOS)
                if !store.isRemoteServer {
                    Button("Choose\u{2026}") {
                        if let folder = pickFolderMac(title: "Choose where the backup goes") {
                            store.backupFolder = folder
                        }
                    }
                    .buttonStyle(.tonal)
                }
                #endif
            }

            Button {
                Task { await store.startBackup(folder: store.backupFolder) }
            } label: {
                Text("Back up the library").frame(maxWidth: .infinity)
            }
            .buttonStyle(.tonal)
            .disabled(!store.canRunTools || store.backupFolder.trimmingCharacters(in: .whitespaces).isEmpty)
        }
    }

    // MARK: - Set Lists Kept on the Device

    /// The set lists and prices that Card Show Mode names and prices a card by without the server.
    private var setListsPanel: some View {
        let info = store.guideInfo
        let current = store.guideIsCurrent

        return SectionCard {
            HStack {
                panelHeader(title: "Set lists for card shows", icon: "list.bullet.rectangle.portrait")
                Spacer()
                if info != nil, let current {
                    PillBadge(
                        text: current ? "Up to date" : "The server has newer lists",
                        tone: current ? .good : .warn,
                        compact: true
                    )
                }
            }

            if let info {
                Text("\(info.cards.formatted()) cards of \(info.sets) \(info.sets == 1 ? "set" : "sets") are kept on this device, with their prices.")
                    .font(.note.weight(.medium))
                    .foregroundStyle(AppColors.ink)
                    .fixedSize(horizontal: false, vertical: true)
                Text("Fetched \(info.fetchedAt.formatted(date: .abbreviated, time: .shortened)). With them Card Show Mode names and prices a card of these sets when the server is out of reach.")
                    .font(.note)
                    .foregroundStyle(AppColors.muted)
                    .fixedSize(horizontal: false, vertical: true)
            } else {
                Text("No set lists on this device yet.")
                    .font(.note.weight(.medium))
                    .foregroundStyle(AppColors.ink)
                Text("They are fetched from the server when it is in reach: every card of your sets with its number, name and prices. With them Card Show Mode names and prices a card when the server is out of reach.")
                    .font(.note)
                    .foregroundStyle(AppColors.muted)
                    .fixedSize(horizontal: false, vertical: true)
            }

            if !store.guideNote.isEmpty {
                NoticeBanner(text: store.guideNote, tone: .warn)
            }

            Button {
                Task { await store.fetchGuide(notify: true) }
            } label: {
                Text(store.isFetchingGuide ? "Fetching\u{2026}" : (info == nil ? "Fetch the set lists" : "Fetch again"))
                    .frame(maxWidth: .infinity)
            }
            .buttonStyle(.tonal)
            .disabled(store.isFetchingGuide || !store.connectionStatus.isOnline)
        }
    }

    // MARK: - Your Own Cards, Kept on the Device for Card Show Mode

    /// Small pictures of the owner's cards and a print of each to match a photographed card
    /// against, so that Card Show Mode can say "you have this one" without the server.
    private var cardShowIndexPanel: some View {
        let totalKept = store.keptCards.count
        let visionStats = store.visionIndexStats
        let ready = visionStats.indexedCount > 0 && visionStats.indexedCount >= totalKept

        return SectionCard {
            HStack {
                panelHeader(title: "Your cards, offline", icon: "square.stack.3d.up")
                Spacer()
                PillBadge(
                    text: "\(visionStats.indexedCount.formatted()) of \(totalKept.formatted()) ready",
                    tone: ready ? .good : (visionStats.indexedCount > 0 ? .warn : .neutral),
                    compact: true
                )
            }

            Text("Card Show Mode tells you whether you already own a card that you photograph. For that this device keeps a small picture of each of your cards, and a print of each picture to match against.")
                .font(.note)
                .foregroundStyle(AppColors.muted)
                .fixedSize(horizontal: false, vertical: true)

            Text("\(visionStats.totalCachedCount.formatted()) of \(totalKept.formatted()) pictures are on this device, and \(visionStats.indexedCount.formatted()) have a print. All that is kept here of the library takes \(store.cacheStats.formattedSize).")
                .font(.note.weight(.medium))
                .foregroundStyle(AppColors.ink)
                .fixedSize(horizontal: false, vertical: true)

            // first the pictures, from the server ...
            if let prefetch = store.prefetchProgress {
                VStack(alignment: .leading, spacing: 4) {
                    ThinProgressBar(fraction: Double(prefetch.done) / Double(max(1, prefetch.total)))
                    HStack {
                        Text("Fetching pictures: \(prefetch.done.formatted()) of \(prefetch.total.formatted())")
                            .font(.fine.monospacedDigit())
                            .foregroundStyle(AppColors.muted)
                        Spacer()
                        Button("Stop") {
                            store.cancelPrefetch()
                        }
                        .font(.fine.weight(.semibold))
                        .buttonStyle(.plain)
                        .foregroundStyle(AppColors.alert)
                    }
                }
            } else if visionStats.totalCachedCount < totalKept {
                Button {
                    store.prefetchOfflineThumbnails()
                } label: {
                    Label(
                        "1. Fetch \((totalKept - visionStats.totalCachedCount).formatted()) pictures from the server",
                        systemImage: "arrow.down.circle"
                    )
                    .frame(maxWidth: .infinity)
                }
                .buttonStyle(.tonal)
                .disabled(!store.connectionStatus.isOnline)
            }

            // ... then a print of each, made on this device
            if store.isIndexingVision, let progress = store.visionIndexProgress {
                VStack(alignment: .leading, spacing: 4) {
                    ThinProgressBar(fraction: Double(progress.done) / Double(max(1, progress.total)))
                    HStack {
                        Text("Making prints: \(progress.done.formatted()) of \(progress.total.formatted())")
                            .font(.fine.monospacedDigit())
                            .foregroundStyle(AppColors.muted)
                        Spacer()
                        Button("Stop") {
                            store.cancelOfflineVisionIndexing()
                        }
                        .font(.fine.weight(.semibold))
                        .buttonStyle(.plain)
                        .foregroundStyle(AppColors.alert)
                    }
                }
            } else {
                Button {
                    store.indexOfflineVisionPrints()
                } label: {
                    Label(
                        visionStats.totalCachedCount < totalKept ? "2. Make the prints" : "Make the prints",
                        systemImage: "bolt.shield.fill"
                    )
                    .frame(maxWidth: .infinity)
                }
                .buttonStyle(.tonal)
                .disabled(visionStats.totalCachedCount == 0)
            }
        }
    }

    // MARK: - Appearance

    private var appearancePanel: some View {
        SectionCard {
            panelHeader(title: "Appearance", icon: "circle.lefthalf.filled")
            Text("Choose light, dark, or match your \(store.deviceReaderName)\u{2019}s setting.")
                .font(.note)
                .foregroundStyle(AppColors.muted)
                .fixedSize(horizontal: false, vertical: true)

            Picker("Appearance", selection: $store.appearance) {
                ForEach(AppAppearance.allCases) { mode in
                    Text(mode.title).tag(mode)
                }
            }
            .pickerStyle(.segmented)
            .labelsHidden()
        }
    }

    // MARK: - Platform-Specific Connection / Server Panels

    #if os(macOS)
    private var macReaderSetup: some View {
        VStack(alignment: .leading, spacing: 6) {
            Toggle("Mac reader only for local starts", isOn: $server.macReaderOnly)
                .font(.reading)
                .tint(AppColors.accentFill)
                .disabled(server.status == .starting)
            if server.macReaderOnly {
                if server.runningMacReaderOnly {
                    Text(store.connectionStatus.isOnline
                         ? "Mac reader mode confirmed. Wi-Fi sharing and external models are off."
                         : "Reader disconnected. Check the server and library before continuing.")
                } else {
                    Text(server.backendMode == .remote
                         ? "Choose This Mac to set up the library and program, then start the reader. This switch leaves the current connection alone."
                         : "Apply this choice with Start or Restart. Wi-Fi sharing and external models turn off for that server. The current server stays as it is.")
                    Text("Use the current checkout’s .venv/bin/card-grading-app and build its release helper from the checkout folder.")
                    Text("swift build --package-path apple -c release --product CardAtlasReader")
                        .font(.fine.monospaced()).textSelection(.enabled)
                }
                Text("Starting the server leaves saved pairs unread. Choose Identify cards to read and price eligible pairs on this Mac.")
            } else {
                Text(server.runningMacReaderOnly
                     ? "The current server still uses the Mac reader only. A regular local start restores your usual sharing and model settings."
                     : "Select before starting on This Mac to use the local reader without Wi-Fi sharing or external models.")
                    .font(.fine)
            }
            if server.runningMacReaderOnly && !server.confirmedReaderFolder.isEmpty {
                Text("Server library · " + server.confirmedReaderFolder)
                    .font(.fine.monospaced()).textSelection(.enabled).fixedSize(horizontal: false, vertical: true)
                Text("Changes to the folder and program apply to the next start.")
            }
        }
        .font(.note)
        .foregroundStyle(AppColors.muted)
        .fixedSize(horizontal: false, vertical: true)
    }

    private var macServerPanel: some View {
        let isHealthy = store.connectionStatus.isOnline && (server.backendMode == .remote || server.status.isRunning)
        return SectionCard(tone: isHealthy ? nil : .warn) {
            HStack {
                panelHeader(
                    title: "Server",
                    icon: server.backendMode == .remote ? "server.rack" : "desktopcomputer",
                    tone: isHealthy ? .neutral : .warn
                )
                Spacer()
                PillBadge(
                    text: server.backendMode == .remote
                        ? (store.connectionStatus.isOnline ? "Connected" : "Out of reach")
                        : server.statusText,
                    tone: isHealthy && !server.isServerOfOthers ? .good : .warn,
                    compact: true
                )
            }

            macReaderSetup
            fieldLabel("Where the library\u{2019}s server runs")
            Picker("Where the server runs", selection: Binding(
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
            .labelsHidden()
            .disabled(server.changingServerWouldInterruptJobs(store: store))

            if server.backendMode == .remote {
                Text("The library lives on a server that is always on, such as the CardAtlas container on the NAS. It is reached on the home Wi-Fi, and away from home over Tailscale.")
                    .font(.note)
                    .foregroundStyle(AppColors.muted)

                VStack(alignment: .leading, spacing: 3) {
                    fieldLabel("Server address")
                    TextField(AppStore.defaultNASServerURL, text: $remoteURLDraft)
                        .fieldSurface()
                }

                VStack(alignment: .leading, spacing: 3) {
                    fieldLabel("Access token (if the server asks for one)")
                    SecureField("None", text: $remoteTokenDraft)
                        .fieldSurface()
                }

                HStack(spacing: 8) {
                    Button(testingRemote ? "Connecting\u{2026}" : "Connect") {
                        Task { await testAndConnectRemote() }
                    }
                    .buttonStyle(.primary)
                    .disabled(testingRemote || remoteURLDraft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)

                    if let webURL = APIClient.normalizeURLString(store.serverURLString) {
                        Button("Open the web page") {
                            NSWorkspace.shared.open(webURL)
                        }
                        .buttonStyle(.tonal)
                    }
                }

                if let remoteStatusBanner {
                    Text(remoteStatusBanner)
                        .font(.note)
                        .foregroundStyle(remoteStatusIsError ? AppColors.alert : AppColors.good)
                }

                if !macDiscovery.servers.isEmpty {
                    VStack(alignment: .leading, spacing: 6) {
                        HStack {
                            Text("Found on the Wi-Fi")
                                .font(.note.weight(.semibold))
                                .foregroundStyle(AppColors.muted)
                            Spacer()
                            Button("Look again") { macDiscovery.start() }
                                .font(.fine)
                                .buttonStyle(.plain)
                                .foregroundStyle(AppColors.accent)
                        }
                        ForEach(macDiscovery.servers) { found in
                            HStack {
                                VStack(alignment: .leading, spacing: 1) {
                                    Text(found.name).font(.note.weight(.semibold))
                                    Text(found.url.absoluteString)
                                        .font(.fine.monospaced())
                                        .foregroundStyle(AppColors.muted)
                                }
                                Spacer()
                                Button("Use") {
                                    let address = found.url.absoluteString
                                    let token = store.token(picking: address, inPlaceOf: remoteURLDraft, entered: remoteTokenDraft)
                                    if token != remoteTokenDraft { (remoteTokenDraft, remoteTokenFilled) = (token, token) }
                                    remoteURLDraft = address
                                    Task { await testAndConnectRemote() }
                                }
                                .buttonStyle(.tonal)
                                .controlSize(.mini)
                            }
                        }
                    }
                    .padding(12)
                    .background(AppColors.raisedBackground, in: RoundedRectangle(cornerRadius: 12, style: .continuous))
                }
            } else {
                Text("This Mac runs the server itself, with the library in a folder here. Use it when the scanner is connected to this Mac.")
                    .font(.note)
                    .foregroundStyle(AppColors.muted)

                VStack(alignment: .leading, spacing: 3) {
                    fieldLabel("Library folder")
                    HStack(spacing: 8) {
                        TextField("~/Documents/CardLibrary", text: $server.libraryPath)
                            .fieldSurface()
                        Button("Choose\u{2026}") {
                            if let chosen = pickFolderMac(title: "Choose the library folder") {
                                server.libraryPath = chosen
                            }
                        }
                        .buttonStyle(.tonal)
                    }
                    .disabled(server.status == .starting)
                }

                VStack(alignment: .leading, spacing: 3) {
                    fieldLabel("Server program (card-grading-app)")
                    TextField(".venv/bin/card-grading-app", text: $server.executablePath)
                        .fieldSurface()
                        .disabled(server.status == .starting)
                }

                if !server.macReaderOnly {
                    Toggle("Let the iPhone reach it over Wi-Fi", isOn: $server.shareOnLAN)
                        .font(.reading)
                        .tint(AppColors.accentFill)
                }

                VStack(alignment: .leading, spacing: 3) {
                    fieldLabel(server.macReaderOnly ? "Local access token (optional)" : "Access token for other devices (optional)")
                    SecureField(server.macReaderOnly ? "None" : "None: anyone on the Wi-Fi can open the library", text: $server.lanToken)
                        .fieldSurface()
                }

                if server.shareOnLAN && !server.macReaderOnly && !readerOnly && !server.lanURLs.isEmpty {
                    VStack(alignment: .leading, spacing: 6) {
                        Text("Addresses for the iPhone")
                            .font(.note.weight(.semibold))
                            .foregroundStyle(AppColors.muted)
                        ForEach(server.lanURLs, id: \.self) { addr in
                            HStack {
                                Text(addr).font(.note.monospaced()).textSelection(.enabled)
                                Spacer()
                                Button("Copy") {
                                    NSPasteboard.general.clearContents()
                                    NSPasteboard.general.setString(addr, forType: .string)
                                    store.showToast("Copied \(addr)")
                                }
                                .buttonStyle(.tonal)
                                .controlSize(.mini)
                            }
                        }
                    }
                    .padding(12)
                    .background(AppColors.raisedBackground, in: RoundedRectangle(cornerRadius: 12, style: .continuous))
                }

                HStack(spacing: 8) {
                    Button(!server.ownsServer && server.macReaderOnly ? "Start Mac reader server" : "Restart the server") {
                        Task { await server.restart(store: store) }
                    }
                    .buttonStyle(.primary)

                    Button("Stop") {
                        Task { await server.stopIfIdle(store: store) }
                    }
                    .buttonStyle(.tonal)
                    .disabled(!server.ownsServer)
                }
                .disabled(server.changingServerWouldInterruptJobs(store: store))
                if server.macReaderOnly, case .error(let issue) = server.status {
                    Text(issue).font(.note).foregroundStyle(AppColors.warn)
                        .fixedSize(horizontal: false, vertical: true)
                }
                if server.isServerOfOthers {
                    Text("This server was started in a terminal, or by the app before it was ended by force. It does not use the local settings above. Stop it where it was started before starting a server here.")
                        .font(.note)
                        .foregroundStyle(AppColors.warn)
                        .fixedSize(horizontal: false, vertical: true)
                }
                if server.changingServerWouldInterruptJobs(store: store) {
                    Text("Finish or stop the active job before changing the local server.")
                        .font(.note).foregroundStyle(AppColors.muted)
                }

                if !server.logLines.isEmpty {
                    DisclosureGroup("What the server said (\(server.logLines.count) lines)", isExpanded: $showServerLogs) {
                        ScrollView {
                            Text(server.logLines.suffix(40).joined(separator: "\n"))
                                .font(.fine.monospaced())
                                .foregroundStyle(AppColors.muted)
                                .textSelection(.enabled)
                                .frame(maxWidth: .infinity, alignment: .leading)
                        }
                        .frame(maxHeight: 130)
                    }
                    .font(.note)
                }
            }
        }
    }

    private func testAndConnectRemote() async {
        testingRemote = true
        remoteStatusBanner = nil
        defer { testingRemote = false }
        // The access token of the server in use stays with that one, whether another was picked or typed.
        let token = store.token(for: remoteURLDraft, entered: remoteTokenDraft, filled: remoteTokenFilled)
        if token != remoteTokenDraft { (remoteTokenDraft, remoteTokenFilled) = (token, token) }
        do {
            let ping = try await store.testConnection(urlString: remoteURLDraft, token: token)
            guard !ping.authRequired || !token.isEmpty else {
                remoteStatusIsError = true
                remoteStatusBanner = "Enter the server\u{2019}s access token."
                return
            }
            let ok = await server.connectRemote(url: remoteURLDraft, token: token, store: store)
            if ok {
                remoteTokenFilled = token
                remoteStatusIsError = false
                remoteStatusBanner = "Connected to \(ping.libraryName) (\(ping.cards) cards)"
            } else {
                remoteStatusIsError = true
                remoteStatusBanner = ping.authRequired ? "Enter the server\u{2019}s access token." : "The server answered, but the library could not be loaded."
            }
        } catch {
            remoteStatusIsError = true
            remoteStatusBanner = error.localizedDescription
        }
    }
    #else
    private var iosConnectionPanel: some View {
        SectionCard(tone: store.connectionStatus.isOnline ? nil : .warn) {
            HStack {
                panelHeader(title: "Server", icon: "server.rack", tone: store.connectionStatus.isOnline ? .neutral : .warn)
                Spacer()
                PillBadge(
                    text: store.connectionStatus.isOnline ? "Connected" : "Out of reach",
                    tone: store.connectionStatus.isOnline ? .good : .warn,
                    compact: true
                )
            }
            Text(store.serverURLString)
                .font(.note.monospaced())
                .foregroundStyle(AppColors.muted)
            Text(store.offlineCopyUnavailable ? store.offlineCopyAdvice : store.connectionStatus.isOnline
                 ? "The library is read from this server. What was fetched last is kept on this device for when it is out of reach."
                 : "The server is out of reach: this is the library as it was fetched last\(store.lastSyncedAt.map { ", \($0.formatted(date: .abbreviated, time: .shortened))" } ?? "").")
                .font(.note)
                .foregroundStyle(AppColors.muted)
                .fixedSize(horizontal: false, vertical: true)

            Button {
                showConnectionSheet = true
            } label: {
                Label("Change the server or the offline copy", systemImage: "server.rack")
                    .frame(maxWidth: .infinity)
                    .padding(.vertical, 4)
            }
            .buttonStyle(.primary)
        }
    }
    #endif
}
