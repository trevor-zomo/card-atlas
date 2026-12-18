import CardGradingKit
import SwiftUI
import UniformTypeIdentifiers

#if os(macOS)
import AppKit
#endif

struct ScanView: View {
    @EnvironmentObject private var store: AppStore
    @Binding var selectedDetail: CardDetailContext?
    @Binding var showCardShowScanner: Bool
    @Binding var showWaitingCaptures: Bool

    @State private var optionsExpanded: Bool = false
    @StateObject private var reviewer = PhotoCheckController()
    #if os(macOS)
    @State private var isDropTargeted = false
    @State private var chosenFolder: URL?
    @State private var dropError: String?
    #endif
    @State private var confirmingDiscardId: String?
    @State private var isMarkingAside: Bool = false
    @State private var closerLookExpanded: Bool = false
    @State private var reviewPage: RescanPage?
    #if os(iOS)
    @State private var showCaptureSheet: Bool = false
    #endif

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                if !store.waitingCaptures.isEmpty { waitingCapturesCard }
                scanControlCard
                if store.state.rescanCenter?.isEmpty == false || store.state.rescanSession != nil { RescanCenterLink() }
                if store.state.staleMeasurements > 0 {
                    staleMeasurementsNotice
                }
                if !store.state.failedScans.isEmpty {
                    failedScansCard
                }
                if !store.setAsideCards.isEmpty {
                    setAsideCard
                }
                if !store.closerLookCards.isEmpty {
                    closerLookCard
                }
                if !store.lastLoadCards.isEmpty {
                    lastLoadCard
                }
            }
            .frame(maxWidth: 900)
            .frame(maxWidth: .infinity)
            .padding(16)
        }
        .background(AppColors.pageBackground)
        .photoChecks(reviewer)
        .sheet(item: $reviewPage) { RescanCenterView(initial: $0) }
        .onAppear {
            // A first-time user can save a photo even while the initial connection is pending.
            if store.scanBatch.isEmpty { store.scanBatch = store.batches.last ?? "box01" }
        }
        .refreshable {
            await store.refresh()
            await store.loadScanners(notify: false)
        }
        #if os(iOS)
        .sheet(isPresented: $showCaptureSheet) {
            CardCaptureSheet()
                .tint(AppColors.accent)
        }
        #endif
    }

    // MARK: - Main Scan Card

    private var scanControlCard: some View {
        SectionCard(spacing: 14) {
            HStack(alignment: .top) {
                VStack(alignment: .leading, spacing: 3) {
                    Text(store.hasLibrarySnapshot && store.state.cards.isEmpty && store.waitingCaptures.isEmpty
                         ? "Add your first card" : "Add cards")
                        .font(.sectionTitle)
                    Text("Use a box to keep related cards together. You can use the suggested name, choose an existing box or enter a new one.")
                        .font(.note)
                        .foregroundStyle(AppColors.muted)
                        .fixedSize(horizontal: false, vertical: true)
                }
                Spacer(minLength: 8)
                if store.connectionStatus.isOnline && store.scannerAvailable {
                    PillBadge(
                        text: "\(store.nextScanResolution) dpi",
                        tone: .neutral,
                        systemImage: store.nextScanResolution >= 600 ? "scope" : "dial.medium"
                    )
                }
            }

            // Every source uses the same destination.
            VStack(alignment: .leading, spacing: 6) {
                Text("Box name")
                    .font(.note.weight(.semibold))
                    .foregroundStyle(AppColors.muted)

                HStack(spacing: 8) {
                    HStack(spacing: 8) {
                        Image(systemName: "shippingbox")
                            .font(.item)
                            .foregroundStyle(AppColors.muted)
                        TextField("box01", text: $store.scanBatch)
                            .font(.item.weight(.medium))
                            #if os(iOS)
                            .textInputAutocapitalization(.never)
                            .autocorrectionDisabled()
                            #endif
                    }
                    .fieldSurface()

                    if !store.batches.isEmpty {
                        Menu {
                            ForEach(store.batches, id: \.self) { existing in
                                Button {
                                    store.scanBatch = existing
                                } label: {
                                    if store.scanBatch == existing {
                                        Label(existing, systemImage: "checkmark")
                                    } else {
                                        Text(existing)
                                    }
                                }
                            }
                        } label: {
                            HStack(spacing: 5) {
                                Text("Boxes")
                                    .font(.item.weight(.semibold))
                                Image(systemName: "chevron.down")
                                    .font(.fine.weight(.bold))
                                    .imageScale(.small)
                                    .opacity(0.55)
                            }
                            .padding(.horizontal, 13)
                            #if os(macOS)
                            .padding(.vertical, 7)
                            #else
                            .padding(.vertical, 10)
                            #endif
                            .background(AppColors.chipBackground, in: RoundedRectangle(cornerRadius: 11, style: .continuous))
                            .foregroundStyle(AppColors.ink)
                            .contentShape(RoundedRectangle(cornerRadius: 11, style: .continuous))
                        }
                        .buttonStyle(.plain)
                        #if os(macOS)
                        .menuStyle(.button)
                        .menuIndicator(.hidden)
                        .fixedSize()
                        #endif
                        .help("Choose an existing box")
                    }
                }
            }

            BoxNameHelp(name: $store.scanBatch)

            if let id = store.preparedRescanID {
                HStack {
                    let selected = store.card(withId: id)
                    let name = [selected.map(CardLogic.displayTitle) ?? "", selected?.copyLabel ?? "", id]
                        .filter { !$0.isEmpty }.joined(separator: " · ")
                    Text("Rescan \(name). Include both sides of this card only. Feed the opposite long edge first if using a scanner.")
                        .font(.note).fixedSize(horizontal: false, vertical: true)
                    Spacer()
                    Button("Cancel") { store.scanSecondLook = false }.buttonStyle(.tonal)
                }
                .padding(12)
                .background(AppColors.accentSoft, in: RoundedRectangle(cornerRadius: 12))
            }

            #if os(iOS)
            Button {
                showCaptureSheet = true
            } label: {
                Label("Camera or Photos", systemImage: "camera.viewfinder")
                    .frame(maxWidth: .infinity)
            }
            .buttonStyle(.primary)
            .controlSize(.large)
            cardShowButton
            #else
            if !store.connectionStatus.isOnline || !store.scannerAvailable {
                cardShowButton
            }
            #endif

            if store.connectionStatus.isOnline && store.scannerAvailable {
                Button {
                    Task { await store.startScan() }
                } label: {
                    Label(store.isScanLaneBusy ? "Scanning…" : "Scan feeder", systemImage: "scanner")
                        .frame(maxWidth: .infinity)
                }
                #if os(iOS)
                .buttonStyle(.tonal)
                #else
                .buttonStyle(.primary)
                #endif
                .controlSize(.large)
                .disabled(!store.canScan || store.isLoadingScanners)

                nextStackLine
                #if os(macOS)
                cardShowButton
                #endif
            }

            #if os(macOS)
            if store.connectionStatus.isOnline { macDropZone }
            #endif

            if store.connectionStatus.isOnline && store.state.scanner && !store.scannerAvailable {
                HStack {
                    Text(store.isLoadingScanners ? "Checking for a scanner…" :
                        (store.scanners.isEmpty ? "No scanner found. Connect the feeder and try again."
                            : "Select a scanner in Scan options below."))
                        .font(.note)
                        .foregroundStyle(AppColors.muted)
                    Spacer()
                    Button(store.isLoadingScanners ? "Looking…" : "Find scanner") {
                        Task { await store.loadScanners(notify: true) }
                    }
                    .buttonStyle(.tonal)
                    .controlSize(.small)
                    .disabled(store.isLoadingScanners)
                }
            }

            // What the next scan goes by, in a word each
            FlowLayout(spacing: 6) {
                if store.connectionStatus.isOnline && store.scannerAvailable && !store.selectedDevice.isEmpty {
                    PillBadge(text: store.selectedDevice, tone: .neutral, systemImage: "scanner", compact: true)
                } else if store.connectionStatus.isOnline && store.scannersLoaded && store.scannerAvailable {
                    PillBadge(text: "Card scanner ready", tone: .good, systemImage: "checkmark.circle.fill", compact: true)
                }
                if store.connectionStatus.isOnline {
                    PillBadge(
                        text: store.state.settings.auto ? "Automatic identification and grading on" : "Automatic identification and grading off",
                        tone: .neutral,
                        systemImage: store.state.settings.auto ? "sparkles" : "pause.circle",
                        compact: true
                    )
                    if store.state.reader?.reachable == true {
                        PillBadge(text: "Card reader ready", tone: .good, systemImage: "text.viewfinder", compact: true)
                    }
                    if store.state.grader?.reachable == true {
                        PillBadge(text: "AI grader ready", tone: .good, systemImage: "rosette", compact: true)
                    }
                }
                if store.scanSecondLook {
                    PillBadge(text: "Second look", tone: .warn, systemImage: "arrow.triangle.2.circlepath", compact: true)
                }
                if store.scanFullArea {
                    PillBadge(text: "Full scan area", tone: .neutral, compact: true)
                }
                if store.scanSingleSided {
                    PillBadge(text: "Fronts only", tone: .neutral, compact: true)
                }
                if store.scanFlip {
                    PillBadge(text: "Flip fronts", tone: .neutral, compact: true)
                }
            }

            if store.state.settings.auto { modelServerNotices }

            Divider()

            DisclosureGroup(isExpanded: $optionsExpanded) {
                VStack(alignment: .leading, spacing: 14) {
                    VStack(alignment: .leading, spacing: 6) {
                        Text("Resolution")
                            .font(.note.weight(.semibold))
                            .foregroundStyle(AppColors.muted)
                        if store.preparedRescanID != nil {
                            Text("600 dpi for this scan. Your usual resolution is \(store.scanResolution) dpi.")
                                .font(.note)
                        } else {
                            Picker("Resolution", selection: $store.scanResolution) {
                                Text("300 dpi \u{2014} fast").tag(300)
                                Text("600 dpi \u{2014} sharp corners").tag(600)
                            }
                            .pickerStyle(.segmented)
                            .labelsHidden()
                        }
                    }

                    HStack(alignment: .bottom, spacing: 8) {
                        VStack(alignment: .leading, spacing: 4) {
                            Text("Scanner")
                                .font(.note.weight(.semibold))
                                .foregroundStyle(AppColors.muted)
                            Picker("Scanner", selection: $store.selectedDevice) {
                                Text("The card scanner (found by itself)").tag("")
                                ForEach(store.scanners) { scanner in
                                    Text(scanner.label + (scanner.preferred ? " (card scanner)" : ""))
                                        .tag(scanner.device)
                                }
                            }
                            .labelsHidden()
                        }
                        Spacer(minLength: 0)
                        Button(store.isLoadingScanners ? "Looking\u{2026}" : "Look again") {
                            Task { await store.loadScanners(notify: true) }
                        }
                        .buttonStyle(.tonal)
                        .controlSize(.small)
                        .disabled(store.isLoadingScanners || !store.connectionStatus.isOnline || !store.state.scanner)
                    }

                    Divider()

                    VStack(alignment: .leading, spacing: 10) {
                        Text("After a scan")
                            .font(.note.weight(.semibold))
                            .foregroundStyle(AppColors.muted)
                        optionToggle(
                            "Label and score new cards automatically",
                            note: "New cards are measured, read, priced and AI graded behind the scenes, and the ones to set aside are listed. Off, they are only measured until you run it from Tools.",
                            isOn: Binding(
                                get: { store.state.settings.auto },
                                set: { newValue in Task { await store.updateSetting("auto", value: newValue) } }
                            )
                        )
                        .disabled(!store.connectionStatus.isOnline)
                        optionToggle(
                            "Notify when cards should be set aside",
                            note: "A notification on the Mac that runs the server. A server on a NAS shows none.",
                            isOn: Binding(
                                get: { store.state.settings.notify },
                                set: { newValue in Task { await store.updateSetting("notify", value: newValue) } }
                            )
                        )
                        .disabled(!store.connectionStatus.isOnline)
                    }

                    Divider()

                    VStack(alignment: .leading, spacing: 10) {
                        Text("This scan")
                            .font(.note.weight(.semibold))
                            .foregroundStyle(AppColors.muted)
                        optionToggle("Full scan area", note: "For sleeved or oversized cards.", isOn: $store.scanFullArea)
                        optionToggle("Flip fronts", note: "When the fronts come out upside down.", isOn: $store.scanFlip)
                        optionToggle(
                            "Second look",
                            note: "Match these scans to existing cards. Check uncertain matches in Rescan Center.",
                            isOn: $store.scanSecondLook
                        )
                        optionToggle("Fronts only", note: "Scan one side of each card.", isOn: $store.scanSingleSided)
                            .disabled(store.preparedRescanID != nil)
                    }

                    Divider()

                    VStack(alignment: .leading, spacing: 8) {
                        Text("Import a folder of scans")
                            .font(.note.weight(.semibold))
                            .foregroundStyle(AppColors.muted)
                        HStack(spacing: 8) {
                            TextField("~/Pictures/FastFoto", text: $store.importFolder)
                                .fieldSurface()
                                #if os(iOS)
                                .textInputAutocapitalization(.never)
                                .autocorrectionDisabled()
                                #endif
                            #if os(macOS)
                            Button("Choose\u{2026}") {
                                if let chosen = pickFolderMac(title: "Choose a folder of card scans") {
                                    store.importFolder = chosen
                                }
                            }
                            .buttonStyle(.tonal)
                            #endif
                        }
                        Text(importFolderNote)
                            .font(.fine)
                            .foregroundStyle(AppColors.muted)
                            .fixedSize(horizontal: false, vertical: true)
                        Button {
                            Task { await importFolder() }
                        } label: {
                            Label("Import into \(store.scanBatch.isEmpty ? "box01" : store.scanBatch)", systemImage: "folder.badge.plus")
                                .frame(maxWidth: .infinity)
                        }
                        .buttonStyle(.tonal)
                        .disabled(!store.canTakeCardsIn || CardLogic.boxNameError(store.scanBatch) != nil)
                    }
                }
                .padding(.top, 10)
            } label: {
                HStack(spacing: 8) {
                    Image(systemName: "slider.horizontal.3")
                        .foregroundStyle(AppColors.muted)
                    Text("Scan options and folder import")
                        .font(.item.weight(.semibold))
                        .foregroundStyle(AppColors.ink)
                }
            }
        }
    }

    private func importFolder(_ path: String? = nil) async {
        await store.startImportFolder(path) { cards, second, target in
            await reviewer.review(cards, store: store, secondLook: second, target: target)
        }
    }

    /// A switch with a line under it that says what it does.
    private func optionToggle(_ title: String, note: String, isOn: Binding<Bool>) -> some View {
        Toggle(isOn: isOn) {
            VStack(alignment: .leading, spacing: 2) {
                Text(title)
                    .font(.reading)
                    .foregroundStyle(AppColors.ink)
                Text(note)
                    .font(.note)
                    .foregroundStyle(AppColors.muted)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        // (a switch that is on is filled, under a white knob or tick: the accent as a fill)
        .tint(AppColors.accentFill)
    }

    private var cardShowButton: some View {
        Button {
            showCardShowScanner = true
        } label: {
            #if os(macOS)
            Label("Add from a card photo", systemImage: "photo.badge.plus")
                .frame(maxWidth: .infinity)
            #else
            Label("Check a card in Card Show Mode", systemImage: "viewfinder")
                .frame(maxWidth: .infinity)
            #endif
        }
        #if os(macOS)
        .buttonStyle(store.connectionStatus.isOnline && store.scannerAvailable ? AppButtonStyle.tonal : AppButtonStyle.primary)
        .help("Choose a photo in Card Show Mode, check the result and select Add to Library.")
        #else
        .buttonStyle(.tonal)
        #endif
        .disabled(CardLogic.boxNameError(store.scanBatch) != nil)
    }

    /// Scanning does not wait for the cards of the last stack: this says so, right under the button.
    private var nextStackLine: some View {
        let labelling = store.connectionStatus.isOnline && !store.isScanLaneBusy
            && (store.isWorkLaneBusy || store.queue?.state == .queued || store.queue?.state == .running)
        let text: String
        if store.isScanLaneBusy {
            text = "Load the next stack as soon as the feeder is empty. Its cards are labelled and scored behind the scenes."
        } else if labelling {
            text = "The last stack is still being labelled and scored. The next one can go in now."
        } else {
            text = "Feed cards sideways, long edge first. The scanner checks which side is the front."
        }
        return Label(text, systemImage: labelling ? "checkmark.circle.fill" : "square.stack.3d.up")
            .font(.note)
            .foregroundStyle(labelling ? AnyShapeStyle(AppColors.good) : AnyShapeStyle(AppColors.muted))
            .frame(maxWidth: .infinity, alignment: .leading)
            .fixedSize(horizontal: false, vertical: true)
    }

    /// Where the folder to import is looked for.
    private var importFolderNote: String {
        #if os(macOS)
        return store.isRemoteServer
            ? "A folder on this Mac is uploaded to the server. Any other path is looked for on the server."
            : "A folder on this Mac."
        #else
        return "A folder on the server, by its path there."
        #endif
    }

    #if os(macOS)
    private var macDropZone: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 12) {
                Image(systemName: "folder.badge.plus")
                    .font(.title2)
                    .foregroundStyle(AppColors.accent)
                VStack(alignment: .leading, spacing: 2) {
                    Text(chosenFolder?.lastPathComponent ?? "Drop a folder of scans here")
                        .font(.item.weight(.medium))
                        .lineLimit(1)
                        .truncationMode(.middle)
                    Text(chosenFolder?.path ?? "FastFoto or other scans in JPEG, PNG or TIFF.")
                        .font(.note)
                        .foregroundStyle(AppColors.muted)
                        .lineLimit(2)
                        .truncationMode(.middle)
                }
                Spacer()
                Button(chosenFolder == nil ? "Choose folder…" : "Change…") {
                    if let path = pickFolderMac(title: "Choose a folder of card scans") {
                        selectFolder([URL(fileURLWithPath: path)])
                    }
                }
                .buttonStyle(.tonal)
                .controlSize(.small)
            }
            if store.isPreparingFolder { ProgressView("Preparing scans…").controlSize(.small) }
            if let dropError {
                Text(dropError).font(.note).foregroundStyle(AppColors.alert)
            }
            if let folder = chosenFolder {
                Picker("Files", selection: $store.scanSingleSided) {
                    Text("Front then back").tag(false)
                    Text("Fronts only").tag(true)
                }
                .pickerStyle(.segmented)
                Text(store.scanSingleSided
                    ? "Each image starts a card. FastFoto backs and enhanced copies are skipped."
                    : "FastFoto backs are matched by name. Other scans are paired in filename order, front then back.")
                    .font(.note)
                    .foregroundStyle(AppColors.muted)
                HStack {
                    Button(store.scanSecondLook ? "Import as second looks" : "Import into \(store.scanBatch)") {
                        guard ScanFolder.droppedFolder(folder) != nil else {
                            dropError = "This folder isn’t available. Choose it again."
                            return
                        }
                        chosenFolder = nil
                        Task { await importFolder(folder.path) }
                    }
                    .buttonStyle(.primary)
                    .disabled(!store.canTakeCardsIn || CardLogic.boxNameError(store.scanBatch) != nil)
                    Button("Cancel") { chosenFolder = nil; dropError = nil }
                        .buttonStyle(.tonal)
                }
            }
        }
        .padding(12)
        .background(isDropTargeted ? AppColors.accentSoft : Color.clear, in: RoundedRectangle(cornerRadius: 13))
        .overlay {
            RoundedRectangle(cornerRadius: 13)
                .strokeBorder(isDropTargeted ? AppColors.accent : AppColors.hairlineStrong,
                              style: StrokeStyle(lineWidth: 1, dash: [5, 4]))
        }
        .dropDestination(for: URL.self) { urls, _ in
            selectFolder(urls)
            return chosenFolder != nil
        } isTargeted: { isDropTargeted = $0 }
    }

    private func selectFolder(_ urls: [URL]) {
        guard urls.count == 1, let url = urls.first, let folder = ScanFolder.droppedFolder(url) else {
            chosenFolder = nil
            dropError = "Drop one folder here. For a single image, choose Add from a card photo."
            return
        }
        chosenFolder = folder
        dropError = nil
    }
    #endif

    // MARK: - Captures That Wait for the Server

    /// The captures that are kept on the device until the server has taken them in.
    private var waitingCapturesCard: some View {
        let captures = store.waitingCaptures
        let cards = store.waitingCardCount
        let failed = captures.filter { !$0.failure.isEmpty }
        let tint = failed.isEmpty ? AppColors.accent : AppColors.warn

        return SectionCard(tone: failed.isEmpty ? nil : .warn, spacing: 10) {
            HStack(alignment: .center, spacing: 10) {
                Image(systemName: store.isUploadingCaptures ? "arrow.up.circle.fill" : "tray.full.fill")
                    .font(.title3)
                    .foregroundStyle(tint)

                VStack(alignment: .leading, spacing: 2) {
                    Text("\(captures.count) \(captures.count == 1 ? "capture" : "captures") waiting to upload")
                        .font(.heading)
                    Text("\(cards) \(cards == 1 ? "card" : "cards") kept on this device until the server has taken \(cards == 1 ? "it" : "them") in.")
                        .font(.note)
                        .foregroundStyle(AppColors.muted)
                }

                Spacer(minLength: 6)

                if store.isUploadingCaptures {
                    ProgressView().controlSize(.small)
                }
            }

            if store.isUploadingCaptures {
                Text("Uploading now, one capture at a time.")
                    .font(.note)
                    .foregroundStyle(AppColors.muted)
            } else if !store.uploadNote.isEmpty {
                Text(store.uploadNote)
                    .font(.note)
                    .foregroundStyle(AppColors.muted)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if let first = failed.first {
                Text("Could not be uploaded: \(first.failure)")
                    .font(.note)
                    .foregroundStyle(AppColors.alert)
                    .fixedSize(horizontal: false, vertical: true)
            }

            HStack(spacing: 8) {
                Button {
                    store.uploadWaitingCaptures(retryFailed: true)
                } label: {
                    Text("Upload now").frame(maxWidth: .infinity)
                }
                .buttonStyle(.primary)
                .disabled(store.isUploadingCaptures || !store.connectionStatus.isOnline)

                Button {
                    showWaitingCaptures = true
                } label: {
                    Text("Look through").frame(maxWidth: .infinity)
                }
                .buttonStyle(.tonal)
            }
            .controlSize(.small)
        }
    }

    // MARK: - Card Reader & Stale Measurements

    /// A card reader or AI grader that does not answer is said before a stack goes in: the cards
    /// are scanned and saved all the same, and labelled once it answers again. One that answers
    /// is a pill among the others.
    @ViewBuilder
    private var modelServerNotices: some View {
        if store.connectionStatus.isOnline {
            if let reader = store.state.reader, reader.reachable == false {
                modelServerNotice(
                    title: "Card reader offline",
                    note: store.unreadCount > 0
                        ? "Your cards are saved. You can identify them on this \(store.deviceReaderName) with Apple Vision."
                        : "You can still add cards and edit their details in Cards.",
                    detail: reader.detail,
                    checking: store.isCheckingReader,
                    fallbackTitle: store.unreadCount > 0 ? (store.isReadingOnDevice ? "Reading\u{2026}" : "Read on \(store.deviceReaderName)") : nil,
                    fallbackDisabled: !store.canReadOnDevice,
                    fallback: { store.startDeviceRead() }
                ) { await store.checkReader(notify: true) }
            }
            if let grader = store.state.grader, grader.reachable == false {
                modelServerNotice(
                    title: "AI grader offline",
                    note: "You can still save and measure cards. Run grading later in Tools.",
                    detail: grader.detail,
                    checking: store.isCheckingGrader
                ) { await store.checkGrader(notify: true) }
            }
        }
    }

    private func modelServerNotice(
        title: String,
        note: String,
        detail: String,
        checking: Bool,
        fallbackTitle: String? = nil,
        fallbackDisabled: Bool = false,
        fallback: (() -> Void)? = nil,
        check: @escaping () async -> Void
    ) -> some View {
        let message = HStack(alignment: .top, spacing: 10) {
            Image(systemName: "exclamationmark.triangle.fill")
                .font(.item.weight(.semibold))
                .foregroundStyle(AppColors.warn)
                .padding(.top, 2)

            VStack(alignment: .leading, spacing: 2) {
                Text(title)
                    .font(.item.weight(.semibold))
                    .foregroundStyle(AppColors.ink)
                Text(note)
                    .font(.note)
                    .foregroundStyle(AppColors.muted)
                    .fixedSize(horizontal: false, vertical: true)
                if !detail.isEmpty {
                    DisclosureGroup("Connection details") {
                        Text(detail)
                            .font(.fine)
                            .foregroundStyle(AppColors.muted)
                            .textSelection(.enabled)
                    }
                    .font(.fine)
                }
            }
        }

        let actionButtons = HStack(spacing: 6) {
            if let fallbackTitle, let fallback {
                Button(fallbackTitle, action: fallback)
                    .buttonStyle(.primary)
                    .controlSize(.small)
                    .disabled(fallbackDisabled)
            }

            Button(checking ? "Checking\u{2026}" : "Check") {
                Task { await check() }
            }
            .buttonStyle(.tonal)
            .controlSize(.small)
            .disabled(checking)
        }
        .fixedSize()

        return ViewThatFits(in: .horizontal) {
            HStack(alignment: .center, spacing: 10) {
                message
                Spacer(minLength: 6)
                actionButtons
            }
            VStack(alignment: .leading, spacing: 10) {
                message
                actionButtons
                    .padding(.leading, 26)
            }
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 11)
        .background(AppColors.warnSoft, in: RoundedRectangle(cornerRadius: 12, style: .continuous))
    }

    /// Cards whose condition was measured by rules the server has since replaced.
    private var staleMeasurementsNotice: some View {
        let count = store.state.staleMeasurements

        return SectionCard(spacing: 8) {
            HStack(alignment: .center, spacing: 10) {
                Image(systemName: "ruler.fill")
                    .font(.title3)
                    .foregroundStyle(AppColors.accent)

                VStack(alignment: .leading, spacing: 2) {
                    Text("\(count) \(count == 1 ? "card was" : "cards were") measured by the older rules")
                        .font(.heading)
                    Text("Preview changes to these older scans. You decide what to save.")
                        .font(.note)
                        .foregroundStyle(AppColors.muted)
                }

                Spacer(minLength: 6)

                Button("Preview") { reviewPage = .preview(.stale) }
                .buttonStyle(.primary)
                .controlSize(.small)
                .disabled(!store.canRunTools)
            }
        }
    }

    // MARK: - Failed Scans Recovery

    private var failedScansCard: some View {
        SectionCard(tone: .warn) {
            HStack {
                HStack(spacing: 8) {
                    Image(systemName: "arrow.clockwise.circle.fill")
                        .foregroundStyle(AppColors.warn)
                    Text("Saved scans to try again")
                        .font(.heading)
                }
                Spacer()
                PillBadge(text: "\(store.state.failedScans.count) saved", tone: .warn, compact: true)
            }
            Text("These pages went through the feeder but could not be made into cards. Try them again without feeding them once more.")
                .font(.note)
                .foregroundStyle(AppColors.muted)

            ForEach(store.state.failedScans) { item in
                Divider()
                HStack(spacing: 10) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text(item.name).font(.item.weight(.semibold))
                        let meta = [
                            "\(item.pages) \(item.pages == 1 ? "page" : "pages")",
                            item.dpi.map { "\($0) dpi" },
                            item.batch.isEmpty ? nil : "box \(item.batch)",
                        ].compactMap { $0 }.joined(separator: " \u{00b7} ")
                        Text(meta).font(.note).foregroundStyle(AppColors.muted)
                    }
                    Spacer()
                    Button("Retry") {
                        Task { await store.retryFailedScan(item) }
                    }
                    .buttonStyle(.primary)
                    .controlSize(.small)
                    .disabled(!store.canTakeCardsIn)

                    if confirmingDiscardId == item.id {
                        Button("Confirm", role: .destructive) {
                            confirmingDiscardId = nil
                            Task { await store.deleteFailedScan(item) }
                        }
                        .buttonStyle(.primary(.alert))
                        .controlSize(.small)
                        .disabled(!store.canTakeCardsIn)
                    } else {
                        Button("Discard", role: .destructive) {
                            confirmingDiscardId = item.id
                        }
                        .buttonStyle(.tonal)
                        .controlSize(.small)
                        .disabled(!store.canTakeCardsIn)
                    }
                }
            }
        }
    }

    // MARK: - Set Aside Pull Deck

    private var setAsideCard: some View {
        let cards = store.setAsideCards
        let allIds = cards.map(\.cardId)

        return SectionCard(tone: .alert) {
            HStack {
                HStack(spacing: 8) {
                    Image(systemName: "tray.and.arrow.up.fill")
                        .foregroundStyle(AppColors.alert)
                    Text("Set aside")
                        .font(.heading)
                    PillBadge(text: "\(cards.count)", tone: .alert, compact: true)
                }
                Spacer()
                Button(isMarkingAside ? "Saving\u{2026}" : "Mark all pulled") {
                    isMarkingAside = true
                    Task {
                        await store.setKeptApart(cards: cards, value: "yes")
                        isMarkingAside = false
                    }
                }
                .buttonStyle(.tonal)
                .controlSize(.small)
                .disabled(isMarkingAside || !store.connectionStatus.isOnline)
            }
            Text("Pull these cards from the stack by their place in it, and keep them apart.")
                .font(.note)
                .foregroundStyle(AppColors.muted)

            ForEach(Array(cards.prefix(60).enumerated()), id: \.element.id) { index, card in
                if index == 0 || CardLogic.loadKey(card) != CardLogic.loadKey(cards[index - 1]) {
                    let size = card.loadSize ?? 0
                    Text("\(card.batch) \u{00b7} \(CardLogic.shortScannedAt(card.scannedAt)) \u{00b7} \(size) \(size == 1 ? "card" : "cards")")
                        .font(.note.weight(.semibold))
                        .foregroundStyle(AppColors.muted)
                        .padding(.top, 6)
                }
                Divider()
                HStack(spacing: 12) {
                    VStack(spacing: 0) {
                        Text(card.loadPlace.map(String.init) ?? "?")
                            .font(.title2.weight(.bold).monospacedDigit())
                            .foregroundStyle(AppColors.alert)
                        if let size = card.loadSize {
                            Text("of \(size)")
                                .font(.fine.monospacedDigit())
                                .foregroundStyle(AppColors.muted)
                        }
                    }
                    .frame(width: 48)

                    ZStack {
                        AppColors.raisedBackground
                        CachedCardImage(
                            relativePath: card.frontFile,
                            width: 120,
                            version: store.imageVersions[card.cardId] ?? 0,
                            contentMode: .fit
                        )
                        .padding(3)
                    }
                    .frame(width: 44, height: 60)
                    .clipShape(RoundedRectangle(cornerRadius: 7, style: .continuous))

                    VStack(alignment: .leading, spacing: 2) {
                        Button {
                            selectedDetail = CardDetailContext(initialCardId: card.cardId, cardIds: allIds)
                        } label: {
                            // (a phone has room for half a name beside the place, the picture and
                            // the button: it goes on two lines there, whole)
                            Text(CardLogic.displayTitle(card) + (card.cardNumber.isEmpty ? "" : " #\(card.cardNumber)"))
                                .font(.item.weight(.semibold))
                                .foregroundStyle(AppColors.ink)
                                .lineLimit(2)
                                .multilineTextAlignment(.leading)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                        .buttonStyle(.plain)

                        Text(card.setAside)
                            .font(.note)
                            .foregroundStyle(AppColors.ink)
                            .lineLimit(4)
                            .fixedSize(horizontal: false, vertical: true)

                        let tail = [
                            [card.year, CardLogic.nice(card.brand)].filter { !$0.isEmpty }.joined(separator: " "),
                            (card.loadSize ?? 0) > 1 && card.loadPlace != nil
                                ? "\((card.loadSize ?? 0) - (card.loadPlace ?? 0) + 1) from end"
                                : "",
                        ].filter { !$0.isEmpty }.joined(separator: " \u{00b7} ")
                        if !tail.isEmpty {
                            Text(tail)
                                .font(.fine)
                                .foregroundStyle(AppColors.muted)
                        }
                    }

                    Spacer(minLength: 4)

                    Button("Pulled") {
                        Task { await store.setKeptApart(cards: [card], value: "yes") }
                    }
                    .buttonStyle(.tonal)
                    .controlSize(.small)
                    .disabled(!store.connectionStatus.isOnline)
                }
            }

            if cards.count > 60 {
                Button("See all \(cards.count) in Cards") {
                    store.showCards(filter: .aside)
                }
                .buttonStyle(.plain)
                .font(.note.weight(.semibold))
                .foregroundStyle(AppColors.accent)
            }
        }
    }

    // MARK: - Closer Look

    /// How many closer-look cards show before "Show All".
    private static let closerLookPreview = 30

    /// The cards the server wants scanned once more, with the one scan that does it.
    private var closerLookCard: some View {
        let cards = store.closerLookCards
        let allIds = cards.map(\.cardId)
        let shown = closerLookExpanded ? cards : Array(cards.prefix(Self.closerLookPreview))
        let box = store.scanBatch.trimmingCharacters(in: .whitespacesAndNewlines)
        let canScan = store.canScan

        return SectionCard {
            HStack(spacing: 8) {
                Image(systemName: "scope")
                    .foregroundStyle(AppColors.warn)
                Text("Closer look")
                    .font(.heading)
                PillBadge(text: "\(cards.count)", tone: .warn, compact: true)
                Spacer()
            }
            Text("Pull these cards and feed them once more, turned so the other long edge goes in first. They scan at \(AppStore.closerLookResolution) dpi as a second look\(box.isEmpty ? "" : " into \(box)"); the resolution saved for your stacks stays at \(store.scanResolution) dpi.")
                .font(.note)
                .foregroundStyle(AppColors.muted)

            Button {
                Task { await store.startCloserLookScan() }
            } label: {
                Label("Scan these at \(AppStore.closerLookResolution) dpi", systemImage: "scanner")
                    .frame(maxWidth: .infinity)
            }
            .buttonStyle(.primary)
            .disabled(!canScan)

            ForEach(shown) { card in
                Divider()
                closerLookRow(card, allIds: allIds)
            }

            if cards.count > shown.count {
                Button("Show all \(cards.count)") {
                    closerLookExpanded = true
                }
                .buttonStyle(.plain)
                .font(.note.weight(.semibold))
                .foregroundStyle(AppColors.accent)
            }
        }
    }

    private func closerLookRow(_ card: Card, allIds: [String]) -> some View {
        // Where the card is: its box, and its place in the stack it was scanned with.
        let whereabouts = [
            card.batch.isEmpty ? nil : card.batch,
            card.scannedAt.isEmpty ? nil : "stack of \(CardLogic.shortScannedAt(card.scannedAt))",
            (card.loadSize ?? 0) > 1 && card.loadPlace != nil
                ? "\((card.loadSize ?? 0) - (card.loadPlace ?? 0) + 1) from end"
                : nil,
        ].compactMap { $0 }.joined(separator: " \u{00b7} ")

        return HStack(spacing: 12) {
            VStack(spacing: 0) {
                Text(card.loadPlace.map(String.init) ?? "?")
                    .font(.title2.weight(.bold).monospacedDigit())
                    .foregroundStyle(AppColors.warn)
                if let size = card.loadSize {
                    Text("of \(size)")
                        .font(.fine.monospacedDigit())
                        .foregroundStyle(AppColors.muted)
                }
            }
            .frame(width: 48)

            ZStack {
                AppColors.raisedBackground
                CachedCardImage(
                    relativePath: card.frontFile,
                    width: 120,
                    version: store.imageVersions[card.cardId] ?? 0,
                    contentMode: .fit
                )
                .padding(3)
            }
            .frame(width: 44, height: 60)
            .clipShape(RoundedRectangle(cornerRadius: 7, style: .continuous))

            VStack(alignment: .leading, spacing: 2) {
                Button {
                    selectedDetail = CardDetailContext(initialCardId: card.cardId, cardIds: allIds)
                } label: {
                    Text(CardLogic.displayTitle(card) + (card.cardNumber.isEmpty ? "" : " #\(card.cardNumber)"))
                        .font(.item.weight(.semibold))
                        .foregroundStyle(AppColors.ink)
                        .lineLimit(2)
                        .multilineTextAlignment(.leading)
                        .fixedSize(horizontal: false, vertical: true)
                }
                .buttonStyle(.plain)

                Text(card.closerLook)
                    .font(.note)
                    .foregroundStyle(AppColors.ink)
                    .lineLimit(4)
                    .fixedSize(horizontal: false, vertical: true)

                if !whereabouts.isEmpty {
                    Text(whereabouts)
                        .font(.fine)
                        .foregroundStyle(AppColors.muted)
                }

                #if os(iOS)
                // A phone is too narrow for the gain beside the text.
                closerLookGain(card)
                #endif
            }

            Spacer(minLength: 4)

            #if os(macOS)
            closerLookGain(card)
            #endif
        }
    }

    /// The gain the list is ordered by: the grading gain, else the gain one grade higher.
    @ViewBuilder
    private func closerLookGain(_ card: Card) -> some View {
        if let gain = card.gradingGainAmount {
            PillBadge(
                text: "\(CollectorStyle.signedMoney(gain, compact: true)) net",
                tone: gain >= 0 ? .good : .alert,
                compact: true
            )
        } else if let longGain = card.longGainAmount {
            PillBadge(
                text: "\(CollectorStyle.signedMoney(longGain, compact: true)) a grade up",
                tone: .gold,
                compact: true
            )
        }
    }

    // MARK: - Last Stack

    private var lastLoadCard: some View {
        let cards = store.lastLoadCards
        let newest = cards.first!
        let ids = cards.map(\.cardId)
        let unread = cards.filter(\.unread).count
        let look = cards.filter(\.needsLook).count
        let info = [
            newest.batch,
            "\(cards.count) \(cards.count == 1 ? "card" : "cards")",
            CardLogic.shortScannedAt(newest.scannedAt),
            unread > 0 ? "\(unread) unread" : "\(cards.filter { !$0.cardCode.isEmpty }.count) identified",
            look > 0 ? "\(look) to review" : nil,
        ].compactMap { $0 }.joined(separator: " \u{00b7} ")

        return SectionCard {
            HStack {
                VStack(alignment: .leading, spacing: 2) {
                    Text("Recently added")
                        .font(.heading)
                    Text(info)
                        .font(.note)
                        .foregroundStyle(AppColors.muted)
                }
                Spacer()
                Button(cards.count > 12 ? "See all \(cards.count)" : "Open in Cards") {
                    Task { await store.showAddedCards(ids) }
                }
                .buttonStyle(.tonal)
                .controlSize(.small)
            }

            LazyVGrid(columns: [GridItem(.adaptive(minimum: 120), spacing: 10)], spacing: 10) {
                ForEach(cards.prefix(12)) { card in
                    Button {
                        selectedDetail = CardDetailContext(initialCardId: card.cardId, cardIds: ids)
                    } label: {
                        CardTileView(card: card, compact: true)
                    }
                    .buttonStyle(.plain)
                }
            }
        }
    }

}

/// Keep the correction beside the field on both the intake screen and the iOS capture sheet.
struct BoxNameHelp: View {
    @Binding var name: String

    var body: some View {
        if let error = CardLogic.boxNameError(name) {
            let suggestion = CardLogic.suggestedBoxName(name)
            VStack(alignment: .leading, spacing: 6) {
                Text(error).font(.note).foregroundStyle(AppColors.alert)
                Button("Use \(suggestion)") { name = suggestion }
                    .lineLimit(1)
                    .buttonStyle(.tonal)
                    .controlSize(.small)
            }
        }
    }
}

#if os(macOS)
@MainActor
func pickFolderMac(title: String) -> String? {
    let panel = NSOpenPanel()
    panel.title = title
    panel.canChooseDirectories = true
    panel.canChooseFiles = false
    panel.allowsMultipleSelection = false
    return panel.runModal() == .OK ? panel.url?.path : nil
}
#endif
