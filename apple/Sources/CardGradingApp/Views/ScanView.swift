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
    @State private var isDropTargeted: Bool = false
    @State private var confirmingDiscardId: String?
    @State private var isMarkingAside: Bool = false
    @State private var closerLookExpanded: Bool = false
    #if os(iOS)
    @State private var showCaptureSheet: Bool = false
    #endif

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                scanControlCard
                if !store.waitingCaptures.isEmpty {
                    waitingCapturesCard
                }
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
                if store.state.cards.isEmpty {
                    welcomeCard
                }
            }
            .frame(maxWidth: 900)
            .frame(maxWidth: .infinity)
            .padding(16)
        }
        .background(AppColors.pageBackground)
        .refreshable {
            await store.refresh()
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
                    Text("Scan a stack")
                        .font(.title3.weight(.bold))
                    Text("Feed cards sideways, long edge first. Which way up they are and which side is the front is worked out for you.")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
                Spacer(minLength: 8)
                PillBadge(
                    text: "\(store.scanResolution) dpi",
                    tone: store.scanResolution >= 600 ? .gold : .neutral,
                    systemImage: store.scanResolution >= 600 ? "scope" : "dial.medium",
                    compact: true
                )
            }

            // Box Selector cleanly stacked above primary Scan CTA
            VStack(alignment: .leading, spacing: 6) {
                Text("Box the cards go into")
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(.secondary)

                HStack(spacing: 8) {
                    HStack(spacing: 8) {
                        Image(systemName: "shippingbox.fill")
                            .font(.caption)
                            .foregroundStyle(AppColors.accent)
                        TextField("box01", text: $store.scanBatch)
                            .textFieldStyle(.plain)
                            .font(.subheadline.weight(.medium))
                            #if os(iOS)
                            .textInputAutocapitalization(.never)
                            .autocorrectionDisabled()
                            #endif
                    }
                    .padding(.horizontal, 12)
                    .padding(.vertical, 10)
                    .background(AppColors.chipBackground, in: RoundedRectangle(cornerRadius: 11, style: .continuous))
                    .overlay {
                        RoundedRectangle(cornerRadius: 11, style: .continuous)
                            .strokeBorder(AppColors.hairline, lineWidth: 0.75)
                    }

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
                            HStack(spacing: 4) {
                                Text("Boxes")
                                    .font(.caption.weight(.semibold))
                                Image(systemName: "chevron.down")
                                    .font(.caption2.weight(.bold))
                            }
                            .padding(.horizontal, 12)
                            .padding(.vertical, 10)
                            .background(AppColors.chipBackground, in: RoundedRectangle(cornerRadius: 11, style: .continuous))
                            .foregroundStyle(.primary)
                            .overlay {
                                RoundedRectangle(cornerRadius: 11, style: .continuous)
                                    .strokeBorder(AppColors.hairline, lineWidth: 0.75)
                            }
                        }
                        #if os(macOS)
                        .menuStyle(.borderlessButton)
                        .fixedSize()
                        #endif
                        .help("Choose an existing box")
                    }
                }
            }

            // The phone's camera leads on iOS, the feeder on the Mac
            VStack(spacing: 10) {
                #if os(iOS)
                Button {
                    showCaptureSheet = true
                } label: {
                    // works without the server too: what is captured waits on the device until it is in reach
                    Label("Scan with the camera or from Photos", systemImage: "camera.viewfinder")
                        .font(.headline)
                        .frame(maxWidth: .infinity)
                        .padding(.vertical, 12)
                        .padding(.horizontal, 8)
                        .background(AppColors.accentProminent, in: RoundedRectangle(cornerRadius: 13, style: .continuous))
                        .foregroundStyle(AppColors.onAccent)
                }
                .buttonStyle(.plain)

                cardShowButton

                Button {
                    Task { await store.startScan() }
                } label: {
                    HStack(spacing: 8) {
                        Image(systemName: "scanner")
                        Text("Scan the feeder")
                        Spacer(minLength: 0)
                        if let reason = scanBlockedWord {
                            Text(reason)
                                .font(.caption2.weight(.semibold))
                                .foregroundStyle(.secondary)
                        }
                    }
                    .font(.subheadline.weight(.semibold))
                    .padding(.horizontal, 14)
                    .padding(.vertical, 11)
                    .frame(maxWidth: .infinity)
                    .background(AppColors.chipBackground, in: RoundedRectangle(cornerRadius: 13, style: .continuous))
                    .foregroundStyle(store.canScan ? AppColors.accent : Color.secondary)
                    .overlay {
                        RoundedRectangle(cornerRadius: 13, style: .continuous)
                            .strokeBorder(AppColors.hairline, lineWidth: 0.75)
                    }
                }
                .buttonStyle(.plain)
                .disabled(!store.canScan)

                nextStackLine
                #else
                Button {
                    Task { await store.startScan() }
                } label: {
                    Label(store.isScanLaneBusy ? "Scanning\u{2026}" : "Scan feeder", systemImage: "scanner")
                        .font(.headline)
                        .frame(maxWidth: .infinity)
                        .padding(.vertical, 12)
                        .background(
                            store.canScan ? AppColors.accentProminent : AppColors.accentProminent.opacity(0.35),
                            in: RoundedRectangle(cornerRadius: 13, style: .continuous)
                        )
                        .foregroundStyle(AppColors.onAccent)
                }
                .buttonStyle(.plain)
                .disabled(!store.canScan)

                nextStackLine

                cardShowButton
                #endif
            }

            // What the next scan goes by, in a word each
            FlowLayout(spacing: 6) {
                if !store.selectedDevice.isEmpty {
                    PillBadge(text: store.selectedDevice, tone: .neutral, systemImage: "scanner", compact: true)
                } else if store.scannersLoaded {
                    let ready = store.scanners.contains(where: \.preferred)
                    PillBadge(
                        text: ready ? "Card scanner ready" : "Scanner not connected",
                        tone: ready ? .good : .warn,
                        systemImage: ready ? "checkmark.circle.fill" : "exclamationmark.triangle.fill",
                        compact: true
                    )
                }
                if store.connectionStatus.isOnline {
                    PillBadge(
                        text: store.state.settings.auto ? "Labels and scores by itself" : "Automatic labelling off",
                        tone: store.state.settings.auto ? .good : .neutral,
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

            modelServerNotices

            if store.connectionStatus.isOnline && !store.state.scanner {
                NoticeBanner(text: noScannerText, tone: .warn)
            }

            #if os(macOS)
            macDropZone
            #endif

            Divider()

            DisclosureGroup(isExpanded: $optionsExpanded) {
                VStack(alignment: .leading, spacing: 14) {
                    VStack(alignment: .leading, spacing: 6) {
                        Text("Resolution")
                            .font(.caption.weight(.semibold))
                            .foregroundStyle(.secondary)
                        Picker("Resolution", selection: $store.scanResolution) {
                            Text("300 dpi \u{2014} fast").tag(300)
                            Text("600 dpi \u{2014} sharp corners").tag(600)
                        }
                        .pickerStyle(.segmented)
                        .labelsHidden()
                    }

                    HStack(alignment: .bottom, spacing: 8) {
                        VStack(alignment: .leading, spacing: 4) {
                            Text("Scanner")
                                .font(.caption.weight(.semibold))
                                .foregroundStyle(.secondary)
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
                        .buttonStyle(.bordered)
                        .controlSize(.small)
                        .disabled(store.isLoadingScanners || !store.connectionStatus.isOnline || !store.state.scanner)
                    }

                    Divider()

                    VStack(alignment: .leading, spacing: 10) {
                        Text("After a scan")
                            .font(.caption.weight(.semibold))
                            .foregroundStyle(.secondary)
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
                            .font(.caption.weight(.semibold))
                            .foregroundStyle(.secondary)
                        optionToggle("Full scan area", note: "For sleeved or oversized cards.", isOn: $store.scanFullArea)
                        optionToggle("Flip fronts", note: "When the fronts come out upside down.", isOn: $store.scanFlip)
                        optionToggle(
                            "Second look",
                            note: "These cards are in the library already: their new scans are joined to the first ones.",
                            isOn: $store.scanSecondLook
                        )
                        optionToggle("Fronts only", note: "Scan one side of each card.", isOn: $store.scanSingleSided)
                    }

                    Divider()

                    VStack(alignment: .leading, spacing: 8) {
                        Text("Import a folder of scans")
                            .font(.caption.weight(.semibold))
                            .foregroundStyle(.secondary)
                        HStack(spacing: 8) {
                            TextField("~/Pictures/FastFoto", text: $store.importFolder)
                                .textFieldStyle(.roundedBorder)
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
                            .buttonStyle(.bordered)
                            #endif
                        }
                        Text(importFolderNote)
                            .font(.caption2)
                            .foregroundStyle(.secondary)
                            .fixedSize(horizontal: false, vertical: true)
                        Button {
                            Task { await store.startImportFolder() }
                        } label: {
                            Label("Import into \(store.scanBatch.isEmpty ? "box01" : store.scanBatch)", systemImage: "folder.badge.plus")
                                .frame(maxWidth: .infinity)
                        }
                        .buttonStyle(.bordered)
                        .disabled(!store.canTakeCardsIn)
                    }
                }
                .padding(.top, 10)
            } label: {
                HStack(spacing: 8) {
                    Image(systemName: "slider.horizontal.3")
                        .foregroundStyle(AppColors.accent)
                    Text("Scan options and folder import")
                        .font(.subheadline.weight(.semibold))
                        .foregroundStyle(.primary)
                }
            }
        }
    }

    /// A switch with a line under it that says what it does.
    private func optionToggle(_ title: String, note: String, isOn: Binding<Bool>) -> some View {
        Toggle(isOn: isOn) {
            VStack(alignment: .leading, spacing: 2) {
                Text(title)
                    .font(.callout)
                    .foregroundStyle(.primary)
                Text(note)
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
    }

    private var cardShowButton: some View {
        Button {
            showCardShowScanner = true
        } label: {
            // (a second way in, beside the feeder: a tone of the surface, not a colour of its own)
            HStack(spacing: 8) {
                Image(systemName: "viewfinder.circle.fill")
                    .foregroundStyle(AppColors.accent)
                Text("Card Show Mode")
                Spacer(minLength: 0)
                Text(store.guideInfo.map { "\($0.cards.formatted()) cards listed" }
                     ?? (store.visionIndexStats.indexedCount > 0
                         ? "\(store.visionIndexStats.indexedCount) of your cards"
                         : "Works offline"))
                    .font(.caption.weight(.medium))
                    .foregroundStyle(.secondary)
                Image(systemName: "chevron.right")
                    .font(.caption2.weight(.bold))
                    .foregroundStyle(.tertiary)
            }
            .font(.subheadline.weight(.semibold))
            .padding(.horizontal, 14)
            .padding(.vertical, 12)
            .frame(maxWidth: .infinity)
            .background(AppColors.chipBackground, in: RoundedRectangle(cornerRadius: 13, style: .continuous))
            .foregroundStyle(.primary)
        }
        .buttonStyle(.plain)
    }

    /// Why the feeder cannot be started right now, in a word; `nil` when it can.
    private var scanBlockedWord: String? {
        if !store.connectionStatus.isOnline { return "Offline" }
        if !store.state.scanner { return "No scanner" }
        if store.isScanLaneBusy { return "Busy" }
        return nil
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
            text = "The next stack can go in while the last one is still being labelled and scored."
        }
        return Label(text, systemImage: labelling ? "checkmark.circle.fill" : "square.stack.3d.up")
            .font(.caption)
            .foregroundStyle(labelling ? AnyShapeStyle(AppColors.accent) : AnyShapeStyle(.secondary))
            .frame(maxWidth: .infinity, alignment: .leading)
            .fixedSize(horizontal: false, vertical: true)
    }

    /// What to say when the server has no scanner: it may be this Mac, a NAS or another computer.
    private var noScannerText: String {
        #if os(macOS)
        if !store.isRemoteServer {
            return "The scanning software (SANE) was not found on this Mac, so the feeder cannot be started from here. Import a folder of scans instead."
        }
        return "This server has no scanner: its scanning software (SANE) was not found. Scan with the Mac that the scanner is connected to, or import a folder of scans."
        #else
        return "This server has no scanner: its scanning software (SANE) was not found. Scan with the camera, or with the Mac that the scanner is connected to."
        #endif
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
        HStack(spacing: 12) {
            ZStack {
                RoundedRectangle(cornerRadius: 10, style: .continuous)
                    .fill((isDropTargeted ? AppColors.accent : Color.secondary).opacity(0.12))
                    .frame(width: 38, height: 38)
                Image(systemName: isDropTargeted ? "folder.badge.plus" : "arrow.down.doc")
                    .font(.body.weight(.semibold))
                    .foregroundStyle(isDropTargeted ? AppColors.accent : .secondary)
            }
            VStack(alignment: .leading, spacing: 2) {
                Text(isDropTargeted
                     ? "Drop the folder to import it into \(store.scanBatch.isEmpty ? "box01" : store.scanBatch)"
                     : "Drop a folder of scans here")
                    .font(.subheadline.weight(.medium))
                Text("From FastFoto or any other scanner: JPEG, PNG or TIFF.")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }
            Spacer()
            Button("Choose folder\u{2026}") {
                if let folder = pickFolderMac(title: "Import a folder of scans") {
                    Task { await store.startImportFolder(folder) }
                }
            }
            .buttonStyle(.bordered)
            .controlSize(.small)
            .disabled(!store.canTakeCardsIn)
        }
        .padding(12)
        .background(
            RoundedRectangle(cornerRadius: 12, style: .continuous)
                .fill(isDropTargeted ? AppColors.accent.opacity(0.12) : AppColors.chipBackground.opacity(0.6))
        )
        .overlay {
            RoundedRectangle(cornerRadius: 12, style: .continuous)
                .strokeBorder(
                    isDropTargeted ? AppColors.accent : AppColors.hairline,
                    style: StrokeStyle(lineWidth: 1, dash: [6, 4])
                )
        }
        .onDrop(of: [.fileURL], isTargeted: $isDropTargeted) { providers in
            handleFolderDrop(providers)
        }
    }

    private func handleFolderDrop(_ providers: [NSItemProvider]) -> Bool {
        guard let provider = providers.first(where: { $0.hasItemConformingToTypeIdentifier(UTType.fileURL.identifier) }) else {
            return false
        }
        provider.loadItem(forTypeIdentifier: UTType.fileURL.identifier, options: nil) { item, _ in
            let url: URL?
            if let data = item as? Data {
                url = URL(dataRepresentation: data, relativeTo: nil)
            } else if let u = item as? URL {
                url = u
            } else {
                url = nil
            }
            guard let url else { return }
            var isDir: ObjCBool = false
            guard FileManager.default.fileExists(atPath: url.path, isDirectory: &isDir) else { return }
            let folderPath = isDir.boolValue ? url.path : url.deletingLastPathComponent().path
            Task { @MainActor in
                await store.startImportFolder(folderPath)
            }
        }
        return true
    }
    #endif

    // MARK: - Captures That Wait for the Server

    /// The captures that are kept on the device until the server has taken them in.
    private var waitingCapturesCard: some View {
        let captures = store.waitingCaptures
        let cards = store.waitingCardCount
        let failed = captures.filter { !$0.failure.isEmpty }
        let tint = failed.isEmpty ? AppColors.info : AppColors.warn

        return SectionCard(tint: tint, padding: 14, spacing: 10) {
            HStack(alignment: .center, spacing: 10) {
                Image(systemName: store.isUploadingCaptures ? "arrow.up.circle.fill" : "tray.full.fill")
                    .font(.title3)
                    .foregroundStyle(tint)

                VStack(alignment: .leading, spacing: 2) {
                    Text("\(captures.count) \(captures.count == 1 ? "capture" : "captures") waiting to upload")
                        .font(.headline)
                    Text("\(cards) \(cards == 1 ? "card" : "cards") kept on this device until the server has taken \(cards == 1 ? "it" : "them") in.")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }

                Spacer(minLength: 6)

                if store.isUploadingCaptures {
                    ProgressView().controlSize(.small)
                }
            }

            if store.isUploadingCaptures {
                Text("Uploading now, one capture at a time.")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            } else if !store.uploadNote.isEmpty {
                Text(store.uploadNote)
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if let first = failed.first {
                Text("Could not be uploaded: \(first.failure)")
                    .font(.caption)
                    .foregroundStyle(AppColors.alert)
                    .fixedSize(horizontal: false, vertical: true)
            }

            HStack(spacing: 8) {
                Button {
                    store.uploadWaitingCaptures(retryFailed: true)
                } label: {
                    Text("Upload now").frame(maxWidth: .infinity)
                }
                .buttonStyle(.borderedProminent)
                .tint(AppColors.accentProminent)
                .disabled(store.isUploadingCaptures || !store.connectionStatus.isOnline)

                Button {
                    showWaitingCaptures = true
                } label: {
                    Text("Look through").frame(maxWidth: .infinity)
                }
                .buttonStyle(.bordered)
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
                    title: "The card reader does not answer",
                    note: "Cards scanned now are saved, and read once it answers again.",
                    detail: reader.detail,
                    checking: store.isCheckingReader
                ) { await store.checkReader(notify: true) }
            }
            if let grader = store.state.grader, grader.reachable == false {
                modelServerNotice(
                    title: "The AI grader does not answer",
                    note: "Cards scanned now are saved, and AI graded once it answers again.",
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
        check: @escaping () async -> Void
    ) -> some View {
        HStack(alignment: .center, spacing: 10) {
            Image(systemName: "exclamationmark.triangle.fill")
                .font(.subheadline.weight(.semibold))
                .foregroundStyle(AppColors.warn)

            VStack(alignment: .leading, spacing: 2) {
                Text(title)
                    .font(.subheadline.weight(.semibold))
                    .foregroundStyle(.primary)
                Text(note)
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
                if !detail.isEmpty {
                    Text(detail)
                        .font(.caption2)
                        .foregroundStyle(.secondary)
                        .lineLimit(2)
                }
            }

            Spacer(minLength: 6)

            Button(checking ? "Checking\u{2026}" : "Check") {
                Task { await check() }
            }
            .buttonStyle(.bordered)
            .controlSize(.small)
            .disabled(checking)
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 10)
        .background(AppColors.warn.opacity(0.10), in: RoundedRectangle(cornerRadius: 12, style: .continuous))
        .overlay {
            RoundedRectangle(cornerRadius: 12, style: .continuous)
                .strokeBorder(BadgeTone.warn.borderColor, lineWidth: 0.75)
        }
    }

    /// Cards whose condition was measured by rules the server has since replaced.
    private var staleMeasurementsNotice: some View {
        let count = store.state.staleMeasurements

        return SectionCard(tint: AppColors.info, padding: 14, spacing: 8) {
            HStack(alignment: .center, spacing: 10) {
                Image(systemName: "ruler.fill")
                    .font(.title3)
                    .foregroundStyle(AppColors.info)

                VStack(alignment: .leading, spacing: 2) {
                    Text("\(count) \(count == 1 ? "card was" : "cards were") measured by the older rules")
                        .font(.headline)
                    Text("Measuring again applies the current rules to the scans already saved. Nothing is rescanned.")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }

                Spacer(minLength: 6)

                Button("Measure again") {
                    Task { await store.measureAgain() }
                }
                .buttonStyle(.borderedProminent)
                .tint(AppColors.accentProminent)
                .controlSize(.small)
                .disabled(!store.canRunTools)
            }
        }
    }

    // MARK: - Failed Scans Recovery

    private var failedScansCard: some View {
        SectionCard(tint: AppColors.warn) {
            HStack {
                Label("Saved scans to try again", systemImage: "arrow.clockwise.circle.fill")
                    .font(.headline)
                    .foregroundStyle(AppColors.warn)
                Spacer()
                PillBadge(text: "\(store.state.failedScans.count) saved", tone: .warn, compact: true)
            }
            Text("These pages went through the feeder but could not be made into cards. Try them again without feeding them once more.")
                .font(.caption)
                .foregroundStyle(.secondary)

            ForEach(store.state.failedScans) { item in
                Divider()
                HStack(spacing: 10) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text(item.name).font(.subheadline.weight(.semibold))
                        let meta = [
                            "\(item.pages) \(item.pages == 1 ? "page" : "pages")",
                            item.dpi.map { "\($0) dpi" },
                            item.batch.isEmpty ? nil : "box \(item.batch)",
                        ].compactMap { $0 }.joined(separator: " \u{00b7} ")
                        Text(meta).font(.caption).foregroundStyle(.secondary)
                    }
                    Spacer()
                    Button("Retry") {
                        Task { await store.retryFailedScan(item) }
                    }
                    .buttonStyle(.borderedProminent)
                    .tint(AppColors.accentProminent)
                    .controlSize(.small)
                    .disabled(!store.canTakeCardsIn)

                    if confirmingDiscardId == item.id {
                        Button("Confirm", role: .destructive) {
                            confirmingDiscardId = nil
                            Task { await store.deleteFailedScan(item) }
                        }
                        .buttonStyle(.borderedProminent)
                        .tint(AppColors.alert)
                        .controlSize(.small)
                    } else {
                        Button("Discard", role: .destructive) {
                            confirmingDiscardId = item.id
                        }
                        .buttonStyle(.bordered)
                        .controlSize(.small)
                        .disabled(!store.connectionStatus.isOnline)
                    }
                }
            }
        }
    }

    // MARK: - Set Aside Pull Deck

    private var setAsideCard: some View {
        let cards = store.setAsideCards
        let allIds = cards.map(\.cardId)

        return SectionCard(tint: AppColors.alert) {
            HStack {
                HStack(spacing: 8) {
                    Image(systemName: "tray.and.arrow.up.fill")
                        .foregroundStyle(AppColors.alert)
                    Text("Set aside")
                        .font(.headline)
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
                .buttonStyle(.bordered)
                .controlSize(.small)
                .disabled(isMarkingAside || !store.connectionStatus.isOnline)
            }
            Text("Pull these cards from the stack by their place in it, and keep them apart.")
                .font(.caption)
                .foregroundStyle(.secondary)

            ForEach(Array(cards.prefix(60).enumerated()), id: \.element.id) { index, card in
                if index == 0 || CardLogic.loadKey(card) != CardLogic.loadKey(cards[index - 1]) {
                    let size = card.loadSize ?? 0
                    Text("\(card.batch) \u{00b7} \(CardLogic.shortScannedAt(card.scannedAt)) \u{00b7} \(size) \(size == 1 ? "card" : "cards")")
                        .font(.caption.weight(.semibold))
                        .foregroundStyle(.secondary)
                        .padding(.top, 4)
                }
                Divider()
                HStack(spacing: 12) {
                    VStack(spacing: 0) {
                        Text(card.loadPlace.map(String.init) ?? "?")
                            .font(.system(.title3, design: .rounded).weight(.bold).monospacedDigit())
                            .foregroundStyle(AppColors.alert)
                        if let size = card.loadSize {
                            Text("of \(size)")
                                .font(.caption2.monospacedDigit())
                                .foregroundStyle(.secondary)
                        }
                    }
                    .frame(width: 48, height: 54)
                    .background(AppColors.alert.opacity(0.10), in: RoundedRectangle(cornerRadius: 10, style: .continuous))

                    ZStack {
                        AppColors.stageBackground
                        CachedCardImage(
                            relativePath: card.frontFile,
                            width: 120,
                            version: store.imageVersions[card.cardId] ?? 0,
                            contentMode: .fit,
                            darkStage: true
                        )
                        .padding(2)
                    }
                    .frame(width: 44, height: 60)
                    .clipShape(RoundedRectangle(cornerRadius: 6, style: .continuous))

                    VStack(alignment: .leading, spacing: 2) {
                        Button {
                            selectedDetail = CardDetailContext(initialCardId: card.cardId, cardIds: allIds)
                        } label: {
                            // (a phone has room for half a name beside the place, the picture and
                            // the button: it goes on two lines there, whole)
                            Text(CardLogic.displayTitle(card) + (card.cardNumber.isEmpty ? "" : " #\(card.cardNumber)"))
                                .font(.subheadline.weight(.semibold))
                                .foregroundStyle(.primary)
                                .lineLimit(2)
                                .multilineTextAlignment(.leading)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                        .buttonStyle(.plain)

                        Text(card.setAside)
                            .font(.caption)
                            .foregroundStyle(.primary)
                            .lineLimit(4)
                            .fixedSize(horizontal: false, vertical: true)

                        let tail = [
                            [card.year, CardLogic.written(card.brand)].filter { !$0.isEmpty }.joined(separator: " "),
                            (card.loadSize ?? 0) > 1 && card.loadPlace != nil
                                ? "\((card.loadSize ?? 0) - (card.loadPlace ?? 0) + 1) from end"
                                : "",
                        ].filter { !$0.isEmpty }.joined(separator: " \u{00b7} ")
                        if !tail.isEmpty {
                            Text(tail)
                                .font(.caption2)
                                .foregroundStyle(.secondary)
                        }
                    }

                    Spacer(minLength: 4)

                    Button("Pulled") {
                        Task { await store.setKeptApart(cards: [card], value: "yes") }
                    }
                    .buttonStyle(.bordered)
                    .controlSize(.small)
                    .disabled(!store.connectionStatus.isOnline)
                }
            }

            if cards.count > 60 {
                Button("See all \(cards.count) in Cards") {
                    store.showCards(filter: .aside)
                }
                .font(.caption.weight(.semibold))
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

        return SectionCard(tint: AppColors.gold) {
            HStack(spacing: 8) {
                Image(systemName: "scope")
                    .foregroundStyle(AppColors.gold)
                Text("Closer look")
                    .font(.headline)
                PillBadge(text: "\(cards.count)", tone: .gold, compact: true)
                Spacer()
            }
            Text("Pull these cards and feed them once more, turned so the other long edge goes in first. They scan at \(AppStore.closerLookResolution) dpi as a second look\(box.isEmpty ? "" : " into \(box)"); the resolution saved for your stacks stays at \(store.scanResolution) dpi.")
                .font(.caption)
                .foregroundStyle(.secondary)

            Button {
                Task { await store.startCloserLookScan() }
            } label: {
                Label("Scan these at \(AppStore.closerLookResolution) dpi", systemImage: "scanner")
                    .font(.subheadline.weight(.semibold))
                    .frame(maxWidth: .infinity)
                    .padding(.vertical, 4)
            }
            .buttonStyle(.borderedProminent)
            .tint(AppColors.accentProminent)
            .disabled(!canScan)

            ForEach(shown) { card in
                Divider()
                closerLookRow(card, allIds: allIds)
            }

            if cards.count > shown.count {
                Button("Show all \(cards.count)") {
                    closerLookExpanded = true
                }
                .font(.caption.weight(.semibold))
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
                    .font(.system(.title3, design: .rounded).weight(.bold).monospacedDigit())
                    .foregroundStyle(AppColors.gold)
                if let size = card.loadSize {
                    Text("of \(size)")
                        .font(.caption2.monospacedDigit())
                        .foregroundStyle(.secondary)
                }
            }
            .frame(width: 48, height: 54)
            .background(AppColors.gold.opacity(0.10), in: RoundedRectangle(cornerRadius: 10, style: .continuous))

            ZStack {
                AppColors.stageBackground
                CachedCardImage(
                    relativePath: card.frontFile,
                    width: 120,
                    version: store.imageVersions[card.cardId] ?? 0,
                    contentMode: .fit,
                    darkStage: true
                )
                .padding(2)
            }
            .frame(width: 44, height: 60)
            .clipShape(RoundedRectangle(cornerRadius: 6, style: .continuous))

            VStack(alignment: .leading, spacing: 2) {
                Button {
                    selectedDetail = CardDetailContext(initialCardId: card.cardId, cardIds: allIds)
                } label: {
                    Text(CardLogic.displayTitle(card) + (card.cardNumber.isEmpty ? "" : " #\(card.cardNumber)"))
                        .font(.subheadline.weight(.semibold))
                        .foregroundStyle(.primary)
                        .lineLimit(2)
                        .multilineTextAlignment(.leading)
                        .fixedSize(horizontal: false, vertical: true)
                }
                .buttonStyle(.plain)

                Text(card.closerLook)
                    .font(.caption)
                    .foregroundStyle(.primary)
                    .lineLimit(4)
                    .fixedSize(horizontal: false, vertical: true)

                if !whereabouts.isEmpty {
                    Text(whereabouts)
                        .font(.caption2)
                        .foregroundStyle(.secondary)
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
                    Text("Last stack")
                        .font(.headline)
                    Text(info)
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
                Spacer()
                Button(cards.count > 12 ? "See all \(cards.count)" : "Open in Cards") {
                    store.showCards(filter: .all, batch: newest.batch, sort: .newest)
                }
                .buttonStyle(.bordered)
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

    private var welcomeCard: some View {
        SectionCard {
            Label("How scanning works", systemImage: "sparkles")
                .font(.headline)
                .foregroundStyle(AppColors.accent)
            VStack(alignment: .leading, spacing: 8) {
                stepRow("1", "Name the box the cards go into, and load a stack into the feeder (or photograph cards with the phone).")
                stepRow("2", "Press Scan feeder. The cards are in the library as soon as they are through, and the next stack can go in.")
                stepRow("3", "Behind the scenes each card is measured, read, priced and AI graded. Cards worth setting aside are listed here, by their place in the stack.")
            }
        }
    }

    private func stepRow(_ num: String, _ text: String) -> some View {
        HStack(alignment: .top, spacing: 10) {
            Text(num)
                .font(.system(.caption2, design: .rounded).weight(.bold))
                .foregroundStyle(AppColors.accent)
                .frame(width: 22, height: 22)
                .background(AppColors.accent.opacity(0.14), in: Circle())
            Text(text)
                .font(.callout)
                .foregroundStyle(.secondary)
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
