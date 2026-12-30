import CardGradingKit
import SwiftUI
import UniformTypeIdentifiers

#if os(macOS)
import AppKit

/// A menu command may run without an open Add cards window. Cancel is the default response.
@MainActor
func confirmFeederFromMenu(_ store: AppStore) {
    guard let review = store.reviewFeeder() else { return }
    let alert = NSAlert()
    alert.alertStyle = .warning
    alert.messageText = review.title
    alert.informativeText = review.message
    alert.addButton(withTitle: "Cancel")
    alert.addButton(withTitle: "I confirm, scan once").keyEquivalent = ""
    guard alert.runModal() == .alertSecondButtonReturn else { return }
    Task { await store.startScan(confirmed: review) }
}
#endif

/// The only positive button submits the frozen pass. Cancel and dismissal discard it.
struct FeederButton<Label: View>: View {
    @EnvironmentObject private var store: AppStore
    @State private var review: FeederReview?
    let purpose: FeederPurpose
    let submit: (FeederReview) -> Void
    @ViewBuilder let label: () -> Label

    var body: some View {
        Button { review = store.reviewFeeder(purpose) } label: { label() }
            .disabled(!store.canReviewFeeder(purpose))
            .confirmationDialog(review?.title ?? "Confirm this feeder pass", isPresented: Binding(
                get: { review != nil }, set: { if !$0 { review = nil } }
            ), titleVisibility: .visible, presenting: review) { pass in
                Button("I confirm, scan once", role: .destructive) { submit(pass) }
                Button("Cancel", role: .cancel) {}
            } message: { pass in
                Text(pass.message)
            }
    }
}

/// Discovery contacts hardware only when the operator presses the button. Both Add cards
/// and guided rescans use the same device and capability checks.
struct ScannerSelection: View {
    @EnvironmentObject private var store: AppStore

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            Picker("Feeder profile", selection: $store.feederProfile) {
                Text("Standard").tag(FeederProfile.standard)
                Text("FF-680W pilot").tag(FeederProfile.ff680w)
            }
            .pickerStyle(.segmented)
            .disabled(store.isLoadingScanners || store.isSubmittingFeeder)
            HStack {
                Text(store.isLoadingScanners ? "Checking scanners…" :
                    store.scannersLoaded ? "Scanner selection" : "Find scanners connected to \(store.serverName).")
                Spacer()
                Button(store.scannersLoaded ? "Find again" : "Find scanners") {
                    Task { await store.loadScanners(notify: true) }
                }
                .buttonStyle(.tonal)
                .controlSize(.small)
                .disabled(!store.canFindScanners)
            }
            if !store.scannerNotice.isEmpty {
                Text(store.scannerNotice).foregroundStyle(AppColors.warn)
            } else if store.scannersLoaded && !store.isLoadingScanners {
                if store.feederProfile == .ff680w {
                    pilotScanner
                } else if store.scanners.isEmpty {
                    Text("No scanner found. Check the USB or network connection.").foregroundStyle(AppColors.muted)
                } else {
                    standardScanner
                }
            }
        }
        .font(.note)
        .fixedSize(horizontal: false, vertical: true)
    }

    @ViewBuilder private var standardScanner: some View {
        let preferred = store.scanners.filter(\.preferred)
        let missing = !store.selectedDevice.isEmpty && !store.scanners.contains { $0.device == store.selectedDevice }
        Picker("Scanner", selection: $store.selectedDevice) {
            Text(preferred.count == 1 ? "Default · \(preferred[0].label)" : "Choose a scanner…").tag("")
            if missing { Text("Unavailable · \(store.selectedDevice)").tag(store.selectedDevice) }
            ForEach(store.scanners) { scanner in
                Text("\(scanner.label) · \(scanner.device)").tag(scanner.device)
            }
        }.pickerStyle(.menu)
        if missing {
            Text("The selected scanner is missing. Choose a listed device.").foregroundStyle(AppColors.warn)
        }
    }

    @ViewBuilder private var pilotScanner: some View {
        if store.pilotScanners.isEmpty {
            Text("No compatible Epson device found. Check the USB or network connection.")
        } else if !store.ff680wPilotAvailable {
            Text("Pilot support could not be verified on this server. This pass is blocked.")
                .foregroundStyle(AppColors.warn)
        } else {
            Picker("Pilot scanner", selection: $store.pilotDevice) {
                Text("Choose a device…").tag("")
                ForEach(store.pilotScanners) { scanner in
                    Text("\(scanner.label) · \(scanner.device)").tag(scanner.device)
                }
            }.pickerStyle(.menu)
        }
    }
}

/// Both summaries include every saved load, even if an interrupted one falls below the preview.
struct SavedLoadSummary: View {
    let scans: [FailedScan]

    var body: some View {
        Text(scans.count == 1 ? "1 saved load" : "\(scans.count) saved loads").font(.item.bold())
        if scans.count > 1 {
            Text(FailedScan.pageSummary(for: scans)).font(.note)
        }
        ForEach(scans.prefix(3)) { item in
            Text("\(item.name) · \(item.pageSummary)").font(.note)
        }
        if scans.count > 3 {
            Text("See all saved files in Add cards → Saved scans.").font(.note)
        }
        let held = scans.first(where: { $0.reviewRequired == true }) ?? scans.first(where: { !$0.canProcessFiles })
        if let warning = held?.transferWarning {
            Text(warning).font(.note).foregroundStyle(AppColors.warn)
        }
    }
}

struct FeederCheckPanel: View {
    @EnvironmentObject private var store: AppStore

    var body: some View {
        SectionCard(tone: .warn) {
            Text("Check the last feeder pass").font(.heading)
            Text("The scanner may have taken cards. \(FeederReview.recoveryAdvice)").font(.note)
            if store.feederCheckComplete {
                if let job = store.jobs.scan, let row = Activity.scannerRow(job: job) {
                    Text("Job \(job.number) · \(row.title)").font(.note.weight(.medium))
                    if !row.detail.isEmpty { Text(row.detail).font(.note) }
                } else {
                    Text("No scanner job reported.").font(.note)
                }
                SavedLoadSummary(scans: store.state.failedScans)
                Text("Check the library for cards already added.").font(.note)
                Button("I checked jobs and saved scans") { store.acknowledgeFeederCheck() }
                    .buttonStyle(.tonal)
                    .disabled(!store.connectionStatus.isOnline || store.isScanLaneBusy || store.pollDisconnected)
            } else if store.isScanLaneBusy {
                Text("The scanner job is still open. Check its status before continuing.").font(.note)
            }
            Button(store.isCheckingFeeder ? "Checking…" : "Check jobs and saved scans") {
                Task {
                    if !store.connectionStatus.isOnline { await store.refresh() }
                    await store.checkFeederStatus()
                }
            }
            .buttonStyle(.tonal)
            .disabled(store.isCheckingFeeder)
        }
    }
}

private struct SavedPilotReportView: View {
    @EnvironmentObject private var store: AppStore
    let report: SavedPilotInspection
    @State private var comparison: SavedPilotComparison?
    @State private var comparing = false
    @State private var failed = false

    var body: some View {
        VStack(spacing: 0) {
            CollectionHeader(title: comparison == nil ? "FF-680W positions" : "Compare cards")
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 14) {
                    Text(report.name).font(.heading)
                    if let draft = Binding($comparison) {
                        SavedPilotCards(report: report, draft: draft)
                    } else {
                        positionCheck
                    }
                }
                .font(.reading).frame(maxWidth: 680).frame(maxWidth: .infinity).padding(16)
            }
        }
        .background(AppColors.pageBackground)
        .onDisappear { store.endSavedPilotReview(report) }
        #if os(macOS)
        .frame(minWidth: 460, idealWidth: 560, minHeight: 460, idealHeight: 650)
        #endif
    }

    @ViewBuilder private var positionCheck: some View {
        Text("Verified file pairs · \(report.verifiedPositions.count) of \(report.expectedPositions)")
            .font(.item.weight(.semibold))
        Text("\(report.unassigned) unassigned \(report.unassigned == 1 ? "fragment" : "fragments")")
            .font(.note).foregroundStyle(AppColors.muted)
        if let reason = report.recoveryIssue {
            NoticeBanner(text: "Addition blocked. \(FeederReview.displayAdvice(reason)) Keep the cards in order.", tone: .warn)
        } else {
            Text("This check only verifies files and receipts. Keep the cards in order and compare both sides by hand.")
        }
        Text("Keep the original files and receipt together. Don’t feed these cards again.")
            .foregroundStyle(AppColors.warn)
        if comparing {
            ProgressView("Checking saved images…")
        } else if failed {
            NoticeBanner(text: "Couldn’t verify the images. Close this check and review Saved scans.", tone: .warn)
        } else if store.canCompareSavedPilot(report) {
            Button("Compare cards") {
                comparing = true
                Task {
                    comparison = await store.compareSavedPilot(report)
                    failed = comparison == nil
                    comparing = false
                }
            }
            .buttonStyle(.tonal(.accent))
        }
        if let issue = report.issue {
            SectionCard(tone: .warn) {
                Text("Receipt issue").font(.item.bold())
                Text(FeederReview.displayAdvice(issue)).font(.note)
            }
        }
        ForEach(report.positions, id: \.position) { pair in
            SectionCard(padding: 14) {
                FlowLayout(spacing: 8) {
                    Text("Position \(pair.position)").font(.heading)
                    if pair.verified { PillBadge(text: "Verified file pair", tone: .accent) }
                }
                ForEach(pair.pages, id: \.page) { page in
                    VStack(alignment: .leading, spacing: 3) {
                        Text("Page \(page.page) · \(page.status.rawValue.capitalized)")
                            .font(.item.weight(.medium))
                            .foregroundStyle(pair.verified ? AppColors.ink : AppColors.warn)
                        if page.status == .failed || page.status == .blocked,
                           let reason = page.reason, reason != report.issue {
                            Text(FeederReview.displayAdvice(reason)).font(.note).foregroundStyle(AppColors.muted)
                        }
                    }
                }
            }
        }
    }
}

private struct SavedPilotCards: View {
    @EnvironmentObject private var store: AppStore
    @Environment(\.dismiss) private var dismiss
    let report: SavedPilotInspection
    @Binding var draft: SavedPilotComparison
    @State private var adding = false

    private var outside: String {
        let count = report.expectedPositions - report.verifiedPrefix
        return "\(count) \(count == 1 ? "position stays" : "positions stay") outside the library."
    }

    var body: some View {
        if !adding && !store.isCurrentComparison(draft, for: report) {
            NoticeBanner(text: "This review is out of date. Close it and check positions again.", tone: .warn)
        } else if let ids = draft.addedIDs {
            NoticeBanner(text: "Already added \(Activity.cards(ids.count)). \(outside)", tone: .accent)
            Text(ids.joined(separator: " · ")).textSelection(.enabled)
        } else {
            Text("Count the cards by hand and check the original order against Import history. Stop if the count differs, a card is protected or you’re unsure. Don’t feed these cards again.")
                .foregroundStyle(AppColors.warn)
            Text("Match both pages by hand. Tap an image to enlarge it, choose the front and turn each side upright.")
            ForEach(draft.positions, id: \.position) { slot in
                SectionCard(padding: 14) {
                    Text("Position \(slot.position) of \(report.expectedPositions)").font(.heading)
                    if slot.status == .pair {
                        HStack(alignment: .top, spacing: 10) {
                            ForEach(slot.pages, id: \.page) { page in
                                pageControls(page, in: slot)
                            }
                        }
                    } else {
                        Text(slot.status == .missing ? "No pages saved. Keep this card separate." :
                            "Incomplete pair. Keep this card separate.").foregroundStyle(AppColors.muted)
                    }
                    Toggle(isOn: Binding(get: { slot.confirmed }, set: { draft.confirm($0, at: slot.position) })) {
                        Text(slot.status == .pair
                             ? "I have this loose card in hand. Both pages match it, the front is correct, both sides are upright and this card has no prior library association."
                             : "I have this loose card in hand and checked it has no prior library association.")
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    .tint(AppColors.accentFill).disabled(!slot.canConfirm)
                }
                .disabled(adding)
            }
            Text("\(draft.positions.filter(\.confirmed).count) of \(report.expectedPositions) checked. \(outside)")
            Button(adding ? "Adding…" : "Add \(Activity.cards(report.verifiedPrefix))") {
                guard !adding, store.canAddSavedPairs(draft, for: report) else { return }
                adding = true
                let confirmed = draft
                Task {
                    await store.addSavedPairs(confirmed, for: report)
                    dismiss()
                }
            }
            .buttonStyle(.primary)
            .disabled(adding || !store.canAddSavedPairs(draft, for: report))
        }
    }

    private func pageControls(_ page: SavedPilotComparison.Page, in slot: SavedPilotComparison.Position) -> some View {
        let front = slot.frontPage == page.page
        let role = slot.frontPage == nil ? "" : (front ? " · Front" : " · Back")
        return VStack(spacing: 8) {
            Text("Page \(page.page)\(role)").font(.item.bold())
            SavedPilotImage(page: page)
            Button(front ? "Front" : "Set front") { draft.setFront(page.page, at: slot.position) }
                .accessibilityLabel("Set page \(page.page) as front")
                .disabled(front)
            Button("90°", systemImage: "rotate.right") { draft.rotate(page.page, at: slot.position) }
                .accessibilityLabel("Rotate page \(page.page) clockwise by 90 degrees")
                .accessibilityValue("\(page.rotation) degrees")
        }
        .buttonStyle(.tonal)
    }
}

private struct SavedPilotImage: View {
    let page: SavedPilotComparison.Page
    @State private var enlarged = false

    private var image: some View {
        Image(decorative: page.image, scale: 1).resizable().scaledToFit()
            .rotationEffect(.degrees(Double(page.rotation)))
    }

    var body: some View {
        Button { enlarged = true } label: {
            Color.clear.aspectRatio(1, contentMode: .fit).overlay { image }
                .background(AppColors.raisedBackground, in: RoundedRectangle(cornerRadius: 8))
        }
        .buttonStyle(.plain)
        .accessibilityLabel("Enlarge page \(page.page)")
        .sheet(isPresented: $enlarged) {
            VStack {
                CollectionHeader(title: "Page \(page.page)")
                Color.clear.aspectRatio(1, contentMode: .fit).overlay { image }
            }
            #if os(macOS)
            .frame(minWidth: 500, idealWidth: 680, minHeight: 580, idealHeight: 760)
            #endif
        }
    }
}

struct ScanView: View {
    @EnvironmentObject private var store: AppStore
    @Binding var selectedDetail: CardDetailContext?
    @Binding var showCardShowScanner: Bool
    @Binding var showWaitingCaptures: Bool

    @State private var optionsExpanded: Bool = false
    @State private var collectionPage: CollectionPage?
    @StateObject private var reviewer = PhotoCheckController()
    @State private var enteredFolder: FolderSelection?
    @State private var importingFolder = false
    #if os(macOS)
    @State private var isDropTargeted = false
    @State private var chosenFolder: FolderSelection?
    @State private var dropError: String?
    #endif
    @State private var confirmingDiscard: (scan: FailedScan, source: String)?
    @State private var inspection: SavedPilotInspection?
    @State private var isMarkingAside: Bool = false
    @State private var closerLookExpanded: Bool = false
    @State private var asideExpanded = false
    private static let stackPreview = 6
    #if os(iOS)
    @State private var photoDraft: CaptureDraft?
    #endif

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                if store.needsFeederCheck { FeederCheckPanel() }
                if !store.state.failedScans.isEmpty { failedScansCard }
                if !store.state.setAsideScans.isEmpty { retainedScansCard }
                if !store.waitingCaptures.isEmpty { waitingCapturesCard }
                scanControlCard
                let recent = store.lastLoadCards
                if let newest = recent.first { lastLoadCard(recent, newest: newest) }
                if store.state.rescanCenter?.isEmpty == false || store.state.rescanSession != nil { RescanCenterLink() }
                let aside = store.setAsideCards
                if !aside.isEmpty { setAsideCard(aside) }
                let closer = store.closerLookCards
                if !closer.isEmpty { closerLookCard(closer) }
            }
            .frame(maxWidth: 900)
            .frame(maxWidth: .infinity)
            .padding(16)
        }
        .background(AppColors.pageBackground)
        .photoChecks(reviewer)
        .onChange(of: store.protectedFolder) {
            // Another selection or window may invalidate, but never supply, an answer here.
            if enteredFolder?.handling?.protects != store.protectedFolder { enteredFolder?.handling = nil }
            #if os(macOS)
            if chosenFolder?.handling?.protects != store.protectedFolder { chosenFolder?.handling = nil }
            #endif
        }
        .onChange(of: store.state.failedScans) {
            confirmingDiscard = nil
            inspection = nil
        }
        .onChange(of: store.collectionSource) {
            confirmingDiscard = nil
            inspection = nil
        }
        .onChange(of: store.connectionStatus.isOnline) { if !store.connectionStatus.isOnline { inspection = nil } }
        .onChange(of: store.pollDisconnected) { if store.pollDisconnected { inspection = nil } }
        .onChange(of: store.isScanLaneBusy) { if store.isScanLaneBusy { inspection = nil } }
        .sheet(item: $inspection) { SavedPilotReportView(report: $0) }
        .sheet(item: $collectionPage) { $0 }
        .onAppear {
            // A first-time user can save a photo even while the initial connection is pending.
            if store.scanBatch.isEmpty { store.scanBatch = store.batches.last ?? "box01" }
        }
        .refreshable { await store.refresh() }
        #if os(iOS)
        .sheet(item: $photoDraft) { draft in
            CardCaptureSheet(draft: draft)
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
                let selected = store.card(withId: id)
                let blockedReason = selected.flatMap { store.rescanBlockReason(for: $0) }
                HStack {
                    if let blockedReason {
                        Text(blockedReason)
                            .font(.note).foregroundStyle(AppColors.warn).fixedSize(horizontal: false, vertical: true)
                    } else {
                        let name = [selected.map(CardLogic.displayTitle) ?? "", selected?.copyLabel ?? "", id]
                            .filter { !$0.isEmpty }.joined(separator: " · ")
                        Text("Rescan \(name). Include both sides of this card only. Use photos or files for valuable cards.")
                            .font(.note).fixedSize(horizontal: false, vertical: true)
                    }
                    Spacer()
                    Button("Cancel") { store.scanSecondLook = false }.buttonStyle(.tonal)
                }
                .padding(12)
                .background(blockedReason == nil ? AppColors.accentSoft : AppColors.warnSoft, in: RoundedRectangle(cornerRadius: 12))
            }

            #if os(iOS)
            Button {
                photoDraft = store.captureDraft(secondLook: store.scanSecondLook)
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

            if store.connectionStatus.isOnline && store.state.scanner {
                feederOptions
            }
            if store.connectionStatus.isOnline && store.scannerAvailable {
                FeederButton(purpose: .stack) { pass in
                    Task { await store.startScan(confirmed: pass) }
                } label: {
                    Label(store.isScanLaneBusy ? "Scanning…" : "Review feeder pass…", systemImage: "scanner")
                        .frame(maxWidth: .infinity)
                }
                #if os(iOS)
                .buttonStyle(.tonal)
                #else
                .buttonStyle(.primary)
                #endif
                .controlSize(.large)
                #if os(macOS)
                cardShowButton
                #endif
            }

            #if os(macOS)
            if store.connectionStatus.isOnline { macDropZone }
            #endif

            // What the next scan goes by, in a word each
            FlowLayout(spacing: 6) {
                if store.feederProfile == .ff680w {
                    if store.connectionStatus.isOnline && !store.pilotDevice.isEmpty {
                        PillBadge(text: store.pilotDevice, tone: .neutral, systemImage: "scanner", compact: true)
                    }
                } else if store.connectionStatus.isOnline && store.scannerAvailable, let device = store.standardScanner?.device {
                    PillBadge(text: device, tone: .neutral, systemImage: "scanner", compact: true)
                }
                if store.connectionStatus.isOnline && store.macReaderOnly {
                    PillBadge(text: "Mac reader only", tone: .neutral, systemImage: "desktopcomputer", compact: true)
                } else if store.connectionStatus.isOnline {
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
                if store.feederProfile == .standard && store.scanFullArea {
                    PillBadge(text: "Full scan area", tone: .neutral, compact: true)
                }
                if store.feederProfile == .standard && store.scanSingleSided {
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
                    if store.feederProfile == .standard {
                        standardOptions
                        Divider()
                    }

                    VStack(alignment: .leading, spacing: 10) {
                        Text("After a scan")
                            .font(.note.weight(.semibold))
                            .foregroundStyle(AppColors.muted)
                        if !store.macReaderOnly {
                            optionToggle(
                                "Label and score new cards automatically",
                                note: "New cards are measured, read, priced and AI graded behind the scenes, and the ones to set aside are listed. Off, they are only measured until you run it from Tools.",
                                isOn: Binding(
                                    get: { store.state.settings.auto },
                                    set: { newValue in Task { await store.updateSetting("auto", value: newValue) } }
                                )
                            )
                            .disabled(!store.connectionStatus.isOnline)
                        } else {
                            Text("Mac reader only. Eligible cards are measured after import. Choose Identify cards in Tools to read saved pairs and check prices.")
                                .font(.note)
                                .foregroundStyle(AppColors.muted)
                                .fixedSize(horizontal: false, vertical: true)
                        }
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
                        if store.feederProfile == .standard {
                            optionToggle("Full scan area", note: "For oversized paper cards. Use saved images for protected cards.", isOn: $store.scanFullArea)
                        }
                        optionToggle("Flip fronts", note: "When the fronts come out upside down.", isOn: $store.scanFlip)
                        optionToggle(
                            "Second look",
                            note: "Match these scans to existing cards. Check uncertain matches in Rescan Center.",
                            isOn: folderSetting($store.scanSecondLook, option: \.secondLook)
                        )
                        .disabled(store.protectedFolder && !store.scanSecondLook)
                        optionToggle(store.feederProfile == .ff680w ? "Folder imports · fronts only" : "Fronts only",
                                     note: store.feederProfile == .ff680w ? "Pilot passes always scan both sides." : "Use one side of each card.",
                                     isOn: $store.scanSingleSided)
                            .disabled(store.preparedRescanID != nil)
                    }

                    Divider()

                    VStack(alignment: .leading, spacing: 8) {
                        Text("Import a folder of scans")
                            .font(.note.weight(.semibold))
                            .foregroundStyle(AppColors.muted)
                        HStack(spacing: 8) {
                            TextField("~/Pictures/FastFoto", text: Binding(
                                get: { enteredFolder?.path ?? store.importFolder },
                                set: { path in
                                    guard !folderBusy else { return }
                                    let draft = enteredFolder.flatMap { $0.path.isEmpty ? nil : $0.draft } ?? store.folderDraft
                                    enteredFolder = FolderSelection(path: path, draft: draft)
                                }
                            ))
                                .fieldSurface()
                                #if os(iOS)
                                .textInputAutocapitalization(.never)
                                .autocorrectionDisabled()
                                #endif
                            #if os(macOS)
                            Button("Choose\u{2026}") {
                                let draft = store.folderDraft
                                if let chosen = pickFolderMac(title: "Choose a folder of card scans") {
                                    enteredFolder = FolderSelection(path: chosen, draft: draft)
                                }
                            }
                            .buttonStyle(.tonal)
                            #endif
                        }
                        .disabled(folderBusy)
                        Text(importFolderNote)
                            .font(.fine)
                            .foregroundStyle(AppColors.muted)
                            .fixedSize(horizontal: false, vertical: true)
                        folderHandling($enteredFolder, path: enteredFolder?.path ?? store.importFolder)
                        Button {
                            importFolder($enteredFolder)
                        } label: {
                            Label(importTitle, systemImage: "folder.badge.plus")
                                .frame(maxWidth: .infinity)
                        }
                        .buttonStyle(.tonal)
                        .disabled(!canImport(enteredFolder))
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

    // Only a switch operated in this window may change a pending selection.
    // A conflicting shared setting from another window fails validation on import.
    private func folderSetting(_ setting: Binding<Bool>, option: WritableKeyPath<CaptureDraft, Bool>) -> Binding<Bool> {
        Binding(get: { setting.wrappedValue }, set: { value in
            setting.wrappedValue = value
            enteredFolder?.draft[keyPath: option] = value
            #if os(macOS)
            chosenFolder?.draft[keyPath: option] = value
            #endif
        })
    }

    private var folderBusy: Bool {
        importingFolder || store.isPreparingFolder || store.isSubmittingFeeder
    }

    @ViewBuilder private func folderHandling(_ selected: Binding<FolderSelection?>, path: String) -> some View {
        let blank = path.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
        if !blank {
            ImageHandlingPicker(selection: Binding(
                get: {
                    let answer = selected.wrappedValue?.handling
                    return answer?.protects == store.protectedFolder ? answer : nil
                },
                set: { answer in
                    guard let answer, !folderBusy else { return }
                    // Bind even a remembered path to a new local draft on the first explicit choice.
                    var group = selected.wrappedValue ?? FolderSelection(path: path, draft: store.folderDraft)
                    guard group.path == path else { return }
                    group.handling = answer
                    selected.wrappedValue = group
                    store.protectedFolder = answer.protects
                }
            ), group: true, secondLook: store.scanSecondLook || store.preparedTarget != nil)
            .disabled(folderBusy)
        }
        if store.protectedFolder {
            Text("Protected folder mode keeps the feeder off until you turn it off. Check each new folder separately.")
                .font(.note).foregroundStyle(AppColors.warn)
            Button("Finish protected folder mode") { store.protectedFolder = false }
                .buttonStyle(.tonal).disabled(folderBusy)
        }
    }

    private func canImport(_ selected: FolderSelection?) -> Bool {
        !folderBusy && store.canImportFolder && selected?.approved(protectedFolder: store.protectedFolder) != nil
    }

    private var importTitle: String {
        if let target = store.preparedTarget { return "Import rescan for \(target.cardID)" }
        return store.scanSecondLook ? "Import as second looks" : "Import into \(store.scanBatch)"
    }

    private func importFolder(_ selection: Binding<FolderSelection?>) {
        guard let selected = selection.wrappedValue, canImport(selected), let handling = selected.handling,
              var draft = selected.approved(protectedFolder: store.protectedFolder) else { return }
        if draft.target == nil { draft.batch = store.scanBatch }
        if let problem = store.captureConflict(draft) {
            store.showToast("\(problem) Choose the folder again if needed.")
            return
        }
        let singleSided = store.scanSingleSided
        // The folder contents can change between attempts, even at the same path.
        // Only the frozen declaration travels with this attempt.
        selection.wrappedValue?.handling = nil
        importingFolder = true
        Task { [draft] in
            defer { importingFolder = false }
            do {
                let kept = try await store.startImportFolder(selected.path, draft: draft, singleSided: singleSided) { cards, second, target in
                    await reviewer.review(cards, store: store, handling: handling, secondLook: second, target: target)
                }
                if kept, selection.wrappedValue?.id == selected.id { selection.wrappedValue = nil }
            } catch { store.showToast(error.localizedDescription) }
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
        .help("Choose a photo in Card Show Mode, check the result and select loose or protected before Add to Library.")
        #else
        .buttonStyle(.tonal)
        #endif
        .disabled(CardLogic.boxNameError(store.scanBatch) != nil)
    }

    private var feederOptions: some View {
        VStack(alignment: .leading, spacing: 8) {
            if store.protectedFolder {
                Text("Protected folder selected. The feeder is off. Review this setting in Scan options and folder import.")
                    .foregroundStyle(AppColors.warn)
            } else if let id = store.preparedRescanID,
                      store.card(withId: id).map(store.requiresNonFeederCapture) != false {
                Text("Keep this card out of the feeder. Use photos or existing files.")
                    .foregroundStyle(AppColors.warn)
            } else {
                if !store.needsFeederCheck {
                    ScannerSelection()
                    if store.feederProfile == .ff680w { pilotOptions }
                }
                Text("Only loose, flat, undamaged, inexpensive cards on plain, uncoated paper. \(FeederReview.safetyNote)")
                    .foregroundStyle(AppColors.muted)
            }
        }
        .font(.note)
        .fixedSize(horizontal: false, vertical: true)
    }

    @ViewBuilder private var pilotOptions: some View {
        Text(FeederReview.pilotProfileSummary).fontWeight(.medium)
        Text(FeederReview.pilotWarning)
            .foregroundStyle(AppColors.warn)
        if store.ff680wPilotAvailable {
            if store.preparedTarget != nil || store.scanSecondLook {
                Text("One card only for this rescan.")
            } else {
                Picker("Cards in this pass", selection: $store.pilotCards) {
                    ForEach(FeederProfile.pilotCounts, id: \.self) { count in
                        Text(Activity.cards(count)).tag(count)
                    }
                }.pickerStyle(.menu)
                Text(FeederReview.pilotStackNote)
                    .foregroundStyle(AppColors.muted)
            }
        }
    }

    @ViewBuilder private var standardOptions: some View {
        VStack(alignment: .leading, spacing: 6) {
            Text("Resolution").font(.note.weight(.semibold)).foregroundStyle(AppColors.muted)
            if store.preparedRescanID != nil {
                Text("600 dpi for this scan. Your usual resolution is \(store.scanResolution) dpi.").font(.note)
            } else {
                Picker("Resolution", selection: $store.scanResolution) {
                    Text("300 dpi — fast").tag(300)
                    Text("600 dpi — sharp corners").tag(600)
                }.pickerStyle(.segmented).labelsHidden()
            }
        }
    }

    /// Where the folder to import is looked for.
    private var importFolderNote: String {
        #if os(macOS)
        return store.isRemoteServer
            ? "A folder on this Mac is uploaded to the server. Other paths are checked on the server. " + ScanFolder.copyNotice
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
                    Text(chosenFolder.map { URL(fileURLWithPath: $0.path).lastPathComponent } ?? "Drop a folder of scans here")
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
                    let draft = store.folderDraft
                    if let path = pickFolderMac(title: "Choose a folder of card scans") {
                        selectFolder([URL(fileURLWithPath: path)], draft: draft)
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
                if store.isRemoteServer {
                    Text(ScanFolder.copyNotice).font(.note).foregroundStyle(AppColors.muted)
                }
                folderHandling($chosenFolder, path: folder.path)
                Picker("Files", selection: $store.scanSingleSided) {
                    Text("Front then back").tag(false)
                    Text("Fronts only").tag(true)
                }
                .pickerStyle(.segmented)
                .disabled(store.preparedTarget != nil)
                Text(store.scanSingleSided
                    ? "Each image starts a card. FastFoto backs and enhanced copies are skipped."
                    : "FastFoto backs are matched by name. Other scans are paired in filename order, front then back.")
                    .font(.note)
                    .foregroundStyle(AppColors.muted)
                HStack {
                    Button(importTitle) {
                        guard chosenFolder?.id == folder.id,
                              ScanFolder.droppedFolder(URL(fileURLWithPath: folder.path)) != nil else {
                            dropError = "This folder isn’t available. Choose it again."
                            return
                        }
                        importFolder($chosenFolder)
                    }
                    .buttonStyle(.primary)
                    .disabled(!canImport(folder))
                    Button("Cancel") { chosenFolder = nil; dropError = nil }
                        .buttonStyle(.tonal)
                }
            }
        }
        .disabled(folderBusy)
        .padding(12)
        .background(isDropTargeted ? AppColors.accentSoft : Color.clear, in: RoundedRectangle(cornerRadius: 13))
        .overlay {
            RoundedRectangle(cornerRadius: 13)
                .strokeBorder(isDropTargeted ? AppColors.accent : AppColors.hairlineStrong,
                              style: StrokeStyle(lineWidth: 1, dash: [5, 4]))
        }
        .dropDestination(for: URL.self) { urls, _ in
            guard !folderBusy else { return false }
            selectFolder(urls, draft: store.folderDraft)
            return chosenFolder != nil
        } isTargeted: { isDropTargeted = $0 }
    }

    private func selectFolder(_ urls: [URL], draft: CaptureDraft) {
        guard urls.count == 1, let url = urls.first, let folder = ScanFolder.droppedFolder(url) else {
            chosenFolder = nil
            dropError = "Drop one folder here. For a single image, choose Add from a card photo."
            return
        }
        chosenFolder = FolderSelection(path: folder.path, draft: draft)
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
                .disabled(!store.canUploadWaitingCaptures)

                Button {
                    showWaitingCaptures = true
                } label: {
                    Text("Check uploads").frame(maxWidth: .infinity)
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
        if store.connectionStatus.isOnline && !store.macReaderOnly {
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

    // MARK: - Failed Scans Recovery

    private var failedScansCard: some View {
        SectionCard(tone: .warn) {
            HStack {
                HStack(spacing: 8) {
                    Image(systemName: "arrow.clockwise.circle.fill")
                        .foregroundStyle(AppColors.warn)
                    Text("Saved scans")
                        .font(.heading)
                }
                Spacer()
                PillBadge(text: "\(store.state.failedScans.count) saved", tone: .warn, compact: true)
            }
            Text("Check which cards are already in the library. Keep sleeves and holders out of the feeder. Use photos or existing files for protected cards.")
                .font(.note).foregroundStyle(AppColors.muted)
            if store.state.failedScans.contains(where: \.canProcessFiles) {
                Text("Processing saved files never starts the feeder. Choose Protected to pause automatic grading.")
                    .font(.note).foregroundStyle(AppColors.muted)
            }

            ForEach(store.state.failedScans) { item in
                let source = store.collectionSource
                Divider()
                VStack(alignment: .leading, spacing: 4) {
                    Text(item.name).font(.item.weight(.semibold))
                    let meta = [
                        item.pageSummary,
                        item.dpi.map { "\($0) dpi" },
                        item.batch.isEmpty ? nil : "box \(item.batch)",
                    ].compactMap { $0 }.joined(separator: " \u{00b7} ")
                    Text(meta).font(.note).foregroundStyle(AppColors.muted)
                    if let warning = item.transferWarning {
                        Text(warning).font(.note).foregroundStyle(AppColors.warn)
                    } else if let hint = item.duplexHint {
                        Text(hint).font(.note)
                    }
                }
                .fixedSize(horizontal: false, vertical: true)
                if item.canCheckPositions {
                    Button(store.inspectingScanID == item.reviewLoadID ? "Checking positions…" : "Check positions") {
                        Task {
                            guard let report = await store.inspectSavedPilot(item, source: source),
                                  source == store.collectionSource, store.canInspectSavedPilot(item) else { return }
                            inspection = report
                        }
                    }
                    .buttonStyle(.tonal)
                    .controlSize(.small)
                    .disabled(!store.canInspectSavedPilot(item))
                    .accessibilityLabel("Check positions for \(item.name)")
                } else if item.canProcessFiles {
                    FlowLayout(spacing: 10) {
                        Menu("Process files…") {
                            Button("Protected · pause grading") {
                                Task {
                                    guard source == store.collectionSource, store.state.failedScans.contains(item) else { return }
                                    await store.retryFailedScan(item, protectedCards: true)
                                }
                            }
                            Button("Loose cards") {
                                Task {
                                    guard source == store.collectionSource, store.state.failedScans.contains(item) else { return }
                                    await store.retryFailedScan(item)
                                }
                            }
                            .disabled(item.protectedCards == true)
                        }
                        Button("Set aside") {
                            confirmingDiscard = (item, source)
                        }
                        .buttonStyle(.tonal)
                        .disabled(store.needsFeederCheck)
                    }
                    .controlSize(.small)
                    .disabled(!store.canUseSavedScan(item))
                }
            }
        }
        .confirmationDialog("Set saved pages aside?", isPresented: Binding(
            get: { confirmingDiscard != nil }, set: { if !$0 { confirmingDiscard = nil } }
        ), titleVisibility: .visible, presenting: confirmingDiscard) { selection in
            Button("Set aside") {
                Task {
                    guard selection.source == store.collectionSource else { return }
                    await store.deleteFailedScan(selection.scan)
                }
            }
            Button("Keep files", role: .cancel) {}
        } message: { selection in
            Text("Move \(selection.scan.name) · \(selection.scan.pageSummary) out of Saved scans. All files will be kept together in Originals.")
        }
    }

    private var retainedScansCard: some View {
        let scans = store.state.setAsideScans
        let source = store.collectionSource
        return SectionCard {
            DisclosureGroup {
                VStack(alignment: .leading, spacing: 10) {
                    Text("These pages are in Originals. Restore returns them to Saved scans for review. It never starts an import or the feeder.")
                        .font(.note).foregroundStyle(AppColors.muted)
                    ForEach(Array(scans.enumerated()), id: \.offset) { _, item in
                        Divider()
                        Text(item.name.isEmpty ? "Set-aside load" : item.name).font(.item.weight(.semibold))
                        if item.canRestore, let pages = item.pages {
                            Text("\(pages) \(pages == 1 ? "page" : "pages")").font(.note).foregroundStyle(AppColors.muted)
                            if store.state.failedScans.contains(where: { $0.name == item.name }) {
                                Text("This name is already in Saved scans. Check both copies.").font(.note).foregroundStyle(AppColors.warn)
                            } else {
                                Button(store.restoringScanID == item.id ? "Restoring…" : "Restore") {
                                    Task { await store.restoreSetAsideScan(item, source: source) }
                                }
                                .buttonStyle(.tonal)
                                .controlSize(.small)
                                .disabled(!store.canRestoreSetAsideScan(item))
                                .accessibilityLabel("Restore \(item.name) to Saved scans")
                            }
                        } else {
                            Text("Check the retained pages and receipt in Originals.").font(.note).foregroundStyle(AppColors.warn)
                        }
                    }
                }
                .fixedSize(horizontal: false, vertical: true)
            } label: {
                Label("Set aside · \(scans.count) \(scans.count == 1 ? "load" : "loads")", systemImage: "archivebox")
                    .font(.heading).foregroundStyle(AppColors.ink)
            }
        }
    }

    // MARK: - Set Aside Pull Deck

    private func setAsideCard(_ cards: [Card]) -> some View {
        SectionCard {
            DisclosureGroup(isExpanded: $asideExpanded) {
                if asideExpanded { pullList(cards) }
            } label: {
                Label("Set aside · \(cards.count.formatted())", systemImage: "tray.and.arrow.up")
                    .font(.heading).foregroundStyle(AppColors.ink)
            }
        }
    }

    private func stackNumber(_ card: Card, color: Color) -> some View {
        let position = card.stackPosition
        return VStack(spacing: 0) {
            Text(position.map { String($0.place) } ?? "?")
                .font(.title2.weight(.bold).monospacedDigit())
                .foregroundStyle(color)
            if let position {
                Text("of \(position.total)")
                    .font(.fine.monospacedDigit())
                    .foregroundStyle(AppColors.muted)
            }
        }
        .frame(width: 48)
    }

    private func pullList(_ cards: [Card]) -> some View {
        let allIds = cards.map(\.cardId)
        let shown = Array(cards.prefix(Self.stackPreview))
        return VStack(alignment: .leading, spacing: 10) {
            Text("Pull these cards from the stack. Count from the first card through the scanner.")
                .font(.note)
                .foregroundStyle(AppColors.muted)
            ForEach(Array(shown.enumerated()), id: \.element.id) { index, card in
                if index == 0 || CardLogic.loadKey(card) != CardLogic.loadKey(cards[index - 1]) {
                    let size = card.stackPosition.map { "Original load of " + Activity.cards($0.total) } ?? ""
                    let parts = [card.batch, store.stackDate(card), size]
                    Text(parts.filter { !$0.isEmpty }.joined(separator: " · "))
                        .font(.note.weight(.semibold))
                        .foregroundStyle(AppColors.muted)
                        .padding(.top, 6)
                }
                Divider()
                HStack(spacing: 12) {
                    stackNumber(card, color: AppColors.alert)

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
                            card.stackHint ?? "",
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
                    .disabled(card.hasPositionConflict || !store.connectionStatus.isOnline)
                }
            }

            if cards.count > shown.count {
                Button("View all \(cards.count) cards") { store.showCards(filter: .aside) }
                    .buttonStyle(.tonal)
            }
            if shown.count > 1 {
                Button(isMarkingAside ? "Saving…" : "Mark \(shown.count) cards as pulled") {
                    isMarkingAside = true
                    Task {
                        await store.setKeptApart(cards: shown, value: "yes")
                        isMarkingAside = false
                    }
                }
                .buttonStyle(.tonal)
                .disabled(isMarkingAside || !store.connectionStatus.isOnline || shown.contains(where: \.hasPositionConflict))
            }
        }
        .padding(.top, 10)
    }

    // MARK: - Closer Look

    private func closerLookCard(_ cards: [Card]) -> some View {
        SectionCard {
            DisclosureGroup(isExpanded: $closerLookExpanded) {
                if closerLookExpanded { closerList(cards) }
            } label: {
                Label("Closer look · \(cards.count.formatted())", systemImage: "scope")
                    .font(.heading).foregroundStyle(AppColors.ink)
            }
        }
    }

    private func closerList(_ cards: [Card]) -> some View {
        let allIds = cards.map(\.cardId)
        let box = store.scanBatch.trimmingCharacters(in: .whitespacesAndNewlines)
        return VStack(alignment: .leading, spacing: 10) {
            Text("Capture both sides\(box.isEmpty ? "" : " for \(box)"). Use photos or existing files for valuable, protected, damaged or coated cards.")
                .font(.note)
                .foregroundStyle(AppColors.muted)

            if store.preparedTarget != nil {
                Text("Finish or cancel your prepared rescan first.").font(.note).foregroundStyle(AppColors.muted)
            } else if cards.contains(where: store.requiresNonFeederCapture) {
                Text("This list includes cards to keep out of the feeder. Import protected images separately from second looks.")
                    .font(.note).foregroundStyle(AppColors.muted)
            } else if store.scannerAvailable && !store.protectedFolder {
                FeederButton(purpose: .closerLook) { pass in
                    Task { await store.startCloserLookScan(confirmed: pass) }
                } label: {
                    Label("Review \(AppStore.closerLookResolution) dpi feeder pass…", systemImage: "scanner")
                        .frame(maxWidth: .infinity)
                }
                .buttonStyle(.tonal)
            }

            ForEach(cards.prefix(Self.stackPreview)) { card in
                Divider()
                closerLookRow(card, allIds: allIds)
            }
            if cards.count > Self.stackPreview {
                Button("View all \(cards.count) cards") { store.showCards(filter: .closerLook) }
                    .buttonStyle(.tonal)
            }
        }
        .padding(.top, 10)
    }

    private func closerLookRow(_ card: Card, allIds: [String]) -> some View {
        // Where the card is: its box, and its place in the stack it was scanned with.
        let date = store.stackDate(card)
        let whereabouts = [
            card.batch.isEmpty ? nil : card.batch,
            date.isEmpty ? nil : "stack of \(date)",
            card.stackHint,
        ].compactMap { $0 }.joined(separator: " \u{00b7} ")

        return HStack(spacing: 12) {
            stackNumber(card, color: AppColors.warn)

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

    /// Label a supported comparison with the specific grade it assumes.
    @ViewBuilder
    private func closerLookGain(_ card: Card) -> some View {
        if let issue = card.submissionEstimateIssue {
            PillBadge(text: issue, tone: .warn, compact: true)
        } else if let gain = card.submissionGainAmount {
            PillBadge(
                text: "\(CollectorStyle.signedMoney(gain, compact: true)) at PSA \(card.judgedGrade)",
                tone: gain >= 0 ? .good : .alert,
                compact: true
            )
        } else if !card.guideScenarioOnly, let longGain = card.longGainAmount {
            PillBadge(
                text: "\(CollectorStyle.signedMoney(longGain, compact: true)) a grade up",
                tone: .gold,
                compact: true
            )
        }
    }

    // MARK: - Last Stack

    private func lastLoadCard(_ cards: [Card], newest: Card) -> some View {
        let ids = cards.map(\.cardId)
        let receipt = store.state.home?.receipt(for: ids)
        let checks = receipt.flatMap { store.state.home?.reviewItems(loadID: $0.id) } ?? []
        let unread = cards.filter(\.unread).count
        let look = cards.filter(\.needsLook).count
        let date = store.stackDate(newest)
        let info = [
            newest.batch,
            "\(cards.count) \(cards.count == 1 ? "card" : "cards")",
            date.isEmpty ? nil : date,
            unread > 0 ? "\(unread) unread" : "\(cards.filter { !$0.cardCode.isEmpty }.count) identified",
            look > 0 ? "\(look) to review" : nil,
        ].compactMap { $0 }.joined(separator: " \u{00b7} ")

        return SectionCard {
            HStack {
                VStack(alignment: .leading, spacing: 2) {
                    Text("Recently added")
                        .font(.heading)
                    Text(receipt?.title ?? info)
                        .font(.note)
                        .foregroundStyle(AppColors.muted)
                }
                Spacer()
                Button(receipt == nil ? "View all" : "All imports") {
                    if receipt != nil { collectionPage = .inbox(.history) }
                    else { Task { await store.showAddedCards(ids) } }
                }
                .buttonStyle(.tonal)
                .controlSize(.small)
            }

            RecentCardStrip(cards: cards) { card in
                selectedDetail = CardDetailContext(initialCardId: card.cardId, cardIds: ids)
            }
            if let receipt {
                OrganizerLink(symbol: "checklist", title: "Review import",
                              subtitle: receipt.summary(remaining: checks.count)) {
                    collectionPage = .inbox(.receipt(receipt.id))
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
