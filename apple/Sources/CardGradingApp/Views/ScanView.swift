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
                if store.unreadCount > 0 && !store.isJobRunning {
                    unreadCardsNotice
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
                    Text("Scan a Stack")
                        .font(.title3.weight(.bold))
                    Text("Feed cards sideways, long edge first. Orientation and face direction are detected automatically.")
                        .font(.caption)
                        .foregroundStyle(.secondary)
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
                Text("DESTINATION BOX")
                    .font(.caption2.weight(.bold))
                    .tracking(0.8)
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

            // Platform-first Scan CTAs: iPhone Camera & Offline Card Show lead on iOS; Mac Feeder leads on macOS
            VStack(spacing: 10) {
                #if os(iOS)
                Button {
                    showCaptureSheet = true
                } label: {
                    // works without the Mac too: what is captured waits on the device until it is in reach
                    Label("Scan with iPhone Camera or Photos", systemImage: "camera.viewfinder")
                        .font(.headline)
                        .frame(maxWidth: .infinity)
                        .padding(.vertical, 12)
                        .background(AppColors.accent, in: RoundedRectangle(cornerRadius: 13, style: .continuous))
                        .foregroundStyle(AppColors.onAccent)
                }
                .buttonStyle(.plain)

                Button {
                    showCardShowScanner = true
                } label: {
                    HStack(spacing: 8) {
                        Image(systemName: "viewfinder.circle.fill")
                        Text("Card Show Mode")
                        Spacer(minLength: 0)
                        PillBadge(
                            text: store.guideInfo.map { "\($0.cards.formatted()) cards listed" }
                                ?? (store.visionIndexStats.indexedCount > 0
                                    ? "\(store.visionIndexStats.indexedCount) offline"
                                    : "100% Offline"),
                            tone: .gold,
                            compact: true
                        )
                    }
                    .font(.subheadline.weight(.semibold))
                    .padding(.horizontal, 14)
                    .padding(.vertical, 11)
                    .frame(maxWidth: .infinity)
                    .background(AppColors.gold.opacity(0.13), in: RoundedRectangle(cornerRadius: 13, style: .continuous))
                    .foregroundStyle(AppColors.gold)
                    .overlay {
                        RoundedRectangle(cornerRadius: 13, style: .continuous)
                            .strokeBorder(AppColors.gold.opacity(0.32), lineWidth: 0.75)
                    }
                }
                .buttonStyle(.plain)

                Button {
                    Task { await store.startScan() }
                } label: {
                    HStack(spacing: 8) {
                        Image(systemName: "scanner")
                        Text("Trigger Mac Feeder Scanner")
                        Spacer(minLength: 0)
                        if !store.connectionStatus.isOnline || !store.state.scanner {
                            Text(store.connectionStatus.isOnline ? "No USB" : "Offline")
                                .font(.caption2.weight(.semibold))
                                .foregroundStyle(.secondary)
                        }
                    }
                    .font(.subheadline.weight(.semibold))
                    .padding(.horizontal, 14)
                    .padding(.vertical, 11)
                    .frame(maxWidth: .infinity)
                    .background(AppColors.chipBackground, in: RoundedRectangle(cornerRadius: 13, style: .continuous))
                    .foregroundStyle(
                        (store.isJobRunning || !store.state.scanner || !store.connectionStatus.isOnline)
                            ? Color.secondary
                            : AppColors.accent
                    )
                    .overlay {
                        RoundedRectangle(cornerRadius: 13, style: .continuous)
                            .strokeBorder(AppColors.hairline, lineWidth: 0.75)
                    }
                }
                .buttonStyle(.plain)
                .disabled(store.isJobRunning || !store.state.scanner || !store.connectionStatus.isOnline)
                #else
                Button {
                    Task { await store.startScan() }
                } label: {
                    Label("Scan Feeder", systemImage: "scanner")
                        .font(.headline)
                        .frame(maxWidth: .infinity)
                        .padding(.vertical, 12)
                        .background(
                            (store.isJobRunning || !store.state.scanner || !store.connectionStatus.isOnline)
                                ? AppColors.accent.opacity(0.35)
                                : AppColors.accent,
                            in: RoundedRectangle(cornerRadius: 13, style: .continuous)
                        )
                        .foregroundStyle(AppColors.onAccent)
                }
                .buttonStyle(.plain)
                .disabled(store.isJobRunning || !store.state.scanner || !store.connectionStatus.isOnline)

                Button {
                    showCardShowScanner = true
                } label: {
                    HStack(spacing: 8) {
                        Image(systemName: "viewfinder.circle.fill")
                        Text("Card Show Mode (100% Offline)")
                        Spacer(minLength: 0)
                        PillBadge(
                            text: store.visionIndexStats.indexedCount > 0
                                ? "\(store.visionIndexStats.indexedCount) prints"
                                : "Neural Engine",
                            tone: .gold,
                            compact: true
                        )
                    }
                    .font(.subheadline.weight(.semibold))
                    .padding(.horizontal, 14)
                    .padding(.vertical, 11)
                    .frame(maxWidth: .infinity)
                    .background(AppColors.gold.opacity(0.13), in: RoundedRectangle(cornerRadius: 13, style: .continuous))
                    .foregroundStyle(AppColors.gold)
                    .overlay {
                        RoundedRectangle(cornerRadius: 13, style: .continuous)
                            .strokeBorder(AppColors.gold.opacity(0.32), lineWidth: 0.75)
                    }
                }
                .buttonStyle(.plain)
                #endif
            }

            // Concise active-mode status pills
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
                if store.state.settings.auto {
                    PillBadge(text: "Auto-read & price", tone: .good, systemImage: "sparkles", compact: true)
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

            readerStatusRow

            if store.connectionStatus.isOnline && !store.state.scanner {
                NoticeBanner(
                    text: "The scanner CLI (scanimage) was not found on the Mac. Import a folder of scans below instead.",
                    tone: .warn
                )
            }

            #if os(macOS)
            macDropZone
            #endif

            Divider()

            // Compact Scan Options & Folder Import disclosure
            DisclosureGroup(isExpanded: $optionsExpanded) {
                VStack(alignment: .leading, spacing: 12) {
                    VStack(alignment: .leading, spacing: 6) {
                        Text("Resolution")
                            .font(.caption.weight(.semibold))
                            .foregroundStyle(.secondary)
                        Picker("Resolution", selection: $store.scanResolution) {
                            Text("300 dpi \u{2014} Fast Stack").tag(300)
                            Text("600 dpi \u{2014} Sharp Corners").tag(600)
                        }
                        .pickerStyle(.segmented)
                    }

                    HStack(alignment: .bottom, spacing: 8) {
                        VStack(alignment: .leading, spacing: 4) {
                            Text("Scanner Device")
                                .font(.caption.weight(.semibold))
                                .foregroundStyle(.secondary)
                            Picker("Scanner", selection: $store.selectedDevice) {
                                Text("Auto (first Epson card scanner)").tag("")
                                ForEach(store.scanners) { scanner in
                                    Text(scanner.label + (scanner.preferred ? " (card scanner)" : ""))
                                        .tag(scanner.device)
                                }
                            }
                            .labelsHidden()
                        }
                        Button(store.isLoadingScanners ? "Checking..." : "Refresh") {
                            Task { await store.loadScanners(notify: true) }
                        }
                        .buttonStyle(.bordered)
                        .controlSize(.small)
                        .disabled(store.isLoadingScanners || !store.connectionStatus.isOnline)
                    }

                    Divider()

                    VStack(alignment: .leading, spacing: 8) {
                        Toggle("Auto-read, price & flag cards to set aside after scan", isOn: Binding(
                            get: { store.state.settings.auto },
                            set: { newValue in Task { await store.updateSetting("auto", value: newValue) } }
                        ))
                        .disabled(!store.connectionStatus.isOnline)

                        Toggle("Mac notification when cards should be set aside", isOn: Binding(
                            get: { store.state.settings.notify },
                            set: { newValue in Task { await store.updateSetting("notify", value: newValue) } }
                        ))
                        .disabled(!store.connectionStatus.isOnline)

                        Toggle("Full scan area (sleeved or oversized cards)", isOn: $store.scanFullArea)
                        Toggle("Flip fronts (if fronts scan upside down)", isOn: $store.scanFlip)
                        Toggle("Second look (rescanning cards already in library)", isOn: $store.scanSecondLook)
                        Toggle("Fronts only (single-sided scan)", isOn: $store.scanSingleSided)
                    }
                    .font(.callout)

                    Divider()

                    VStack(alignment: .leading, spacing: 8) {
                        Text("Import Folder of Scans")
                            .font(.caption.weight(.semibold))
                            .foregroundStyle(.secondary)
                        HStack(spacing: 8) {
                            TextField("~/Pictures/FastFoto", text: $store.importFolder)
                                .textFieldStyle(.roundedBorder)
                            #if os(macOS)
                            Button("Choose\u{2026}") {
                                if let chosen = pickFolderMac(title: "Choose Folder of Card Scans") {
                                    store.importFolder = chosen
                                }
                            }
                            .buttonStyle(.bordered)
                            #endif
                        }
                        Button {
                            Task { await store.startImportFolder() }
                        } label: {
                            Label("Import Folder into \(store.scanBatch.isEmpty ? "box01" : store.scanBatch)", systemImage: "folder.badge.plus")
                                .frame(maxWidth: .infinity)
                        }
                        .buttonStyle(.bordered)
                        .disabled(store.isJobRunning || !store.connectionStatus.isOnline)
                    }
                }
                .padding(.top, 10)
            } label: {
                HStack(spacing: 8) {
                    Image(systemName: "slider.horizontal.3")
                        .foregroundStyle(AppColors.accent)
                    Text("Scan Options & Folder Import")
                        .font(.subheadline.weight(.semibold))
                        .foregroundStyle(.primary)
                }
            }
        }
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
                     ? "Drop folder to import into \(store.scanBatch.isEmpty ? "box01" : store.scanBatch)"
                     : "Drag & drop a FastFoto or scan folder")
                    .font(.subheadline.weight(.medium))
                Text("Or choose an existing folder of JPEG/TIFF card scans.")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }
            Spacer()
            Button("Choose Folder\u{2026}") {
                if let folder = pickFolderMac(title: "Import Folder of Scans") {
                    Task { await store.startImportFolder(folder) }
                }
            }
            .buttonStyle(.bordered)
            .controlSize(.small)
            .disabled(store.isJobRunning || !store.connectionStatus.isOnline)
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

    // MARK: - Captures That Wait for the Mac

    /// The captures that are kept on the device until the Mac has taken them in.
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
                    Text("\(cards) \(cards == 1 ? "card" : "cards") kept on this device until the Mac has taken \(cards == 1 ? "it" : "them") in.")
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
                    Text("Upload Now").frame(maxWidth: .infinity)
                }
                .buttonStyle(.borderedProminent)
                .tint(AppColors.accentProminent)
                .disabled(store.isUploadingCaptures || !store.connectionStatus.isOnline)

                Button {
                    showWaitingCaptures = true
                } label: {
                    Text("Look Through").frame(maxWidth: .infinity)
                }
                .buttonStyle(.bordered)
            }
            .controlSize(.small)
        }
    }

    // MARK: - Card Reader & Unread Cards

    /// What the server last saw of the card reader, so a reader that is down shows before a stack goes in.
    @ViewBuilder
    private var readerStatusRow: some View {
        if store.connectionStatus.isOnline, let reader = store.state.reader {
            let look: (title: String, tone: BadgeTone, icon: String) = switch reader.reachable {
            case true?: ("Card reader is answering", .good, "checkmark.circle.fill")
            case false?: ("Card reader is not answering", .alert, "exclamationmark.octagon.fill")
            case nil: ("Card reader not checked yet", .neutral, "questionmark.circle")
            }
            let checked = CardLogic.shortServerTime(reader.checkedAt)
            let facts = [
                reader.detail,
                reader.reachable == false ? "Cards scanned now are saved but stay unread until it answers." : "",
                [
                    [reader.model, reader.url].filter { !$0.isEmpty }.joined(separator: " at "),
                    checked.isEmpty ? "" : "checked \(checked)",
                ].filter { !$0.isEmpty }.joined(separator: " \u{00b7} "),
            ].filter { !$0.isEmpty }

            HStack(alignment: .center, spacing: 10) {
                Image(systemName: look.icon)
                    .font(.subheadline.weight(.semibold))
                    .foregroundStyle(look.tone == .neutral ? Color.secondary : look.tone.tint)

                VStack(alignment: .leading, spacing: 2) {
                    Text(look.title)
                        .font(.subheadline.weight(.semibold))
                        .foregroundStyle(.primary)
                    ForEach(Array(facts.enumerated()), id: \.offset) { _, fact in
                        Text(fact)
                            .font(.caption)
                            .foregroundStyle(.secondary)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                }

                Spacer(minLength: 6)

                Button(store.isCheckingReader ? "Checking..." : "Check Again") {
                    Task { await store.checkReader(notify: false) }
                }
                .buttonStyle(.bordered)
                .controlSize(.small)
                .disabled(store.isCheckingReader)
            }
            .padding(.horizontal, 12)
            .padding(.vertical, 10)
            .background(
                look.tone == .neutral ? AppColors.chipBackground : look.tone.tint.opacity(0.10),
                in: RoundedRectangle(cornerRadius: 12, style: .continuous)
            )
            .overlay {
                RoundedRectangle(cornerRadius: 12, style: .continuous)
                    .strokeBorder(look.tone.borderColor, lineWidth: 0.75)
            }
        }
    }

    /// Cards that were scanned but never read, with the one button that reads them.
    private var unreadCardsNotice: some View {
        let count = store.unreadCount

        return SectionCard(tint: AppColors.warn, padding: 14, spacing: 8) {
            HStack(alignment: .center, spacing: 10) {
                Image(systemName: "text.viewfinder")
                    .font(.title3)
                    .foregroundStyle(AppColors.warn)

                VStack(alignment: .leading, spacing: 2) {
                    Text("\(count) \(count == 1 ? "card" : "cards") not read yet")
                        .font(.headline)
                    Text("Scanned and saved, but without a name, a number or a price so far.")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }

                Spacer(minLength: 6)

                Button("Read Them Now") {
                    Task { await store.readUnreadCards() }
                }
                .buttonStyle(.borderedProminent)
                .tint(AppColors.accentProminent)
                .controlSize(.small)
                .disabled(!store.connectionStatus.isOnline)
            }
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

                Button("Measure Again") {
                    Task { await store.measureAgain() }
                }
                .buttonStyle(.borderedProminent)
                .tint(AppColors.accentProminent)
                .controlSize(.small)
                .disabled(store.isJobRunning || !store.connectionStatus.isOnline)
            }
        }
    }

    // MARK: - Failed Scans Recovery

    private var failedScansCard: some View {
        SectionCard(tint: AppColors.warn) {
            HStack {
                Label("Saved Scans Waiting to Retry", systemImage: "arrow.clockwise.circle.fill")
                    .font(.headline)
                    .foregroundStyle(AppColors.warn)
                Spacer()
                PillBadge(text: "\(store.state.failedScans.count) saved", tone: .warn, compact: true)
            }
            Text("These pages were captured earlier but could not finish processing. Retry them without refeeding.")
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
                    .disabled(store.isJobRunning || !store.connectionStatus.isOnline)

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
                    Text("Set Aside (Pull List)")
                        .font(.headline)
                    PillBadge(text: "\(cards.count)", tone: .alert, compact: true)
                }
                Spacer()
                Button(isMarkingAside ? "Saving..." : "Mark All Pulled") {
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
            Text("Pull these cards from the stack using their position number and sleeve them apart.")
                .font(.caption)
                .foregroundStyle(.secondary)

            ForEach(Array(cards.prefix(60).enumerated()), id: \.element.id) { index, card in
                if index == 0 || CardLogic.loadKey(card) != CardLogic.loadKey(cards[index - 1]) {
                    let size = card.loadSize ?? 0
                    Text("\(card.batch) \u{00b7} \(CardLogic.shortScannedAt(card.scannedAt)) \u{00b7} \(size) \(size == 1 ? "card" : "cards")")
                        .font(.caption2.weight(.bold))
                        .foregroundStyle(.secondary)
                        .textCase(.uppercase)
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
                            Text(CardLogic.displayTitle(card) + (card.cardNumber.isEmpty ? "" : " #\(card.cardNumber)"))
                                .font(.subheadline.weight(.semibold))
                                .foregroundStyle(.primary)
                                .lineLimit(1)
                        }
                        .buttonStyle(.plain)

                        Text(card.setAside)
                            .font(.caption)
                            .foregroundStyle(.primary)
                            .lineLimit(2)

                        let tail = [
                            [card.year, card.brand].filter { !$0.isEmpty }.joined(separator: " "),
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
        let canScan = !store.isJobRunning && store.state.scanner && store.connectionStatus.isOnline

        return SectionCard(tint: AppColors.gold) {
            HStack(spacing: 8) {
                Image(systemName: "scope")
                    .foregroundStyle(AppColors.gold)
                Text("Closer Look")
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
                Label("Scan These at \(AppStore.closerLookResolution) dpi", systemImage: "scanner")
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
                Button("Show All \(cards.count)") {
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
                        .lineLimit(1)
                }
                .buttonStyle(.plain)

                Text(card.closerLook)
                    .font(.caption)
                    .foregroundStyle(.primary)
                    .lineLimit(3)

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
                    Text("Last Scanned Stack")
                        .font(.headline)
                    Text(info)
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
                Spacer()
                Button(cards.count > 12 ? "See All (\(cards.count))" : "Open in Cards") {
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
            Label("How Scanning Works", systemImage: "sparkles")
                .font(.headline)
                .foregroundStyle(AppColors.accent)
            VStack(alignment: .leading, spacing: 8) {
                stepRow("1", "Load a stack into the feeder (or capture with your iPhone) and choose a box name.")
                stepRow("2", "Tap Scan Feeder. Both sides are cropped, identified, centring-measured, and priced automatically.")
                stepRow("3", "Pull high-value cards from the Set Aside list, then inspect corners and queue PSA submissions.")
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
