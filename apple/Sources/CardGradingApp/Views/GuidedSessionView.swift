import CardGradingKit
import SwiftUI

#if os(macOS)
import AppKit
import UniformTypeIdentifiers
#endif

struct SessionLaunch: View {
    @EnvironmentObject private var store: AppStore
    let items: [RescanItem]
    let navigate: (RescanPage) -> Void
    @State private var starting = false
    @State private var error: String?

    var body: some View {
        let urgent = items.filter { $0.priority == 0 }
        SectionCard(padding: 14) {
            if let session = store.state.rescanSession, session.current != nil {
                Text("Guided rescan · \(session.done) of \(session.total) done").font(.heading)
                Button("Resume session") { navigate(.session) }.buttonStyle(.primary)
            } else {
                Text("Guided rescan").font(.heading)
                Text("One card at a time. Your place is saved.").font(.note).foregroundStyle(AppColors.muted)
                FlowLayout(spacing: 8) {
                    if !urgent.isEmpty {
                        Button("Start with \(urgent.count) urgent") { start(urgent) }.buttonStyle(.primary)
                    }
                    if items.count > urgent.count {
                        Button("Start \(Activity.cards(items.count))") { start(items) }
                            .buttonStyle(urgent.isEmpty ? AppButtonStyle.primary : .tonal)
                    }
                    if starting { ProgressView().controlSize(.small) }
                }
                .disabled(starting || !store.connectionStatus.isOnline || store.isScanLaneBusy)
                if store.state.rescanSession != nil {
                    Button("See results") { navigate(.session) }.buttonStyle(.tonal)
                }
            }
            if let error { NoticeBanner(text: error, tone: .alert) }
        }
    }

    private func start(_ entries: [RescanItem]) {
        guard !starting, let client = store.client else { return }
        let eligible = entries.filter { store.card(withId: $0.cardID).map { store.canPrepareRescan($0) } ?? false }
        guard !eligible.isEmpty else {
            error = "Check the selected scans before starting a guided rescan."
            return
        }
        starting = true
        Task {
            defer { starting = false }
            do {
                try await client.changeSession(.start, cardIDs: eligible.map(\.cardID))
                await store.refresh()
                navigate(.session)
            } catch { self.error = error.localizedDescription }
        }
    }
}

struct GuidedSessionView: View {
    @EnvironmentObject private var store: AppStore
    let session: RescanSession
    let open: (Card) -> Void
    let edit: (Card) -> Void
    let navigate: (RescanPage) -> Void
    @State private var busy = false
    @State private var ending = false
    @State private var photoDraft: CaptureDraft?
    #if os(macOS)
    @State private var sessionFolder: FolderSelection?
    #endif
    @State private var error: String?
    @State private var startedJob: JobStatus?
    @StateObject private var reviewer = PhotoCheckController()

    private var busyJob: JobStatus? {
        [store.jobs.scan, store.jobs.work].compactMap { $0 }.first { $0.isRunning }
    }
    private var canSave: Bool {
        store.connectionStatus.isOnline && !busy && busyJob == nil && !store.isReadingOnDevice
    }
    private var waiting: QueuedCapture? {
        store.waitingCaptures.first { store.belongsHere($0) && $0.rescanTarget?.step == session.step }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            ProgressView(value: Double(session.done), total: Double(max(session.total, 1))) {
                Text(session.current == nil ? "Session results" : "Card \(session.done + 1) of \(session.total)")
                    .font(.heading)
            }.tint(AppColors.accent)
            Text("\(session.accepted) accepted · \(session.aside) set aside · \(session.skipped) skipped")
                .font(.note).foregroundStyle(AppColors.muted)
            if let error { NoticeBanner(text: error, tone: .alert) }
            if store.needsFeederCheck { FeederCheckPanel() }
            if let review = store.jobs.scan?.qualityReview {
                Text("The load is paused before adding.").font(.reading)
                LoadReviewButton(review: review, guided: true).id(review.id)
            } else if let job = busyJob {
                HStack {
                    ProgressView().controlSize(.small)
                    Text(FeederReview.displayAdvice(job.latestLogLine.isEmpty ? job.name : job.latestLogLine)).font(.note)
                    if job.cancellable {
                        Spacer()
                        Button("Stop") { Task { await store.cancelJob(in: job.lane == "scan" ? .scan : .work, matching: job) } }
                            .buttonStyle(.tonal)
                    }
                }
            } else if let startedJob,
                      let job = [store.jobs.scan, store.jobs.work].compactMap({ $0 }).first(where: { $0.sameRun(as: startedJob) }),
                      job.isFailed || job.finishedWithProblem {
                let reason = job.problem.isEmpty ? job.message : job.problem
                NoticeBanner(text: job.isFeederJob ? FeederReview.failureAdvice(reason) : reason, tone: .alert)
            }
            if let item = session.current { request(item) }
            else { summary }
        }
        .photoChecks(reviewer)
        #if os(macOS)
        .onChange(of: session.step) { sessionFolder = nil }
        .onChange(of: store.collectionSource) { sessionFolder = nil }
        .onChange(of: store.protectedFolder) { sessionFolder = nil }
        #endif
        .sheet(item: $photoDraft) { draft in
            #if os(iOS)
            CardCaptureSheet(draft: draft)
            #else
            SessionPhotoPair(draft: draft)
            #endif
        }
        .confirmationDialog("End this session?", isPresented: $ending, titleVisibility: .visible) {
            Button("End session") { decide(.end) }
            Button("Keep going", role: .cancel) {}
        } message: {
            Text("Cards you haven’t reached stay in the pull list. Use Done to pause instead.")
        }
    }

    private func request(_ item: RescanSession.Request) -> some View {
        let original = store.card(withId: item.cardID)
        let scan = item.scanID.flatMap { store.card(withId: $0) }
        let ownershipIssue = store.sharedImageIssue(for: item.cardID) ?? item.scanID.flatMap { store.sharedImageIssue(for: $0) }
        let readIssue = item.scanID.flatMap { store.pendingReadIssue(for: $0) } ?? store.pendingReadIssue(for: item.cardID)
        let blocked = ownershipIssue != nil || readIssue != nil
            || original?.gradeReview?.action == "verify" || scan?.gradeReview?.action == "verify"
        let macOutcome = scan.flatMap { store.directedMacReadOutcome(scanID: $0.cardId, originalID: item.cardID) }
        return VStack(alignment: .leading, spacing: 12) {
            SectionCard(padding: 16) {
                if let original {
                    HStack(alignment: .center, spacing: 14) {
                        RescanThumb(card: original, open: open)
                        VStack(alignment: .leading, spacing: 5) {
                            Text(original.rescanTitle).font(.heading)
                            let set = SetInventory.title(year: original.year, brand: original.brand)
                            if !set.isEmpty { Text(set).font(.item) }
                            Text(original.physicalLocation).font(.note).foregroundStyle(AppColors.muted)
                        }
                    }
                } else { Text(item.cardID).font(.heading) }
                Text(FeederReview.displayAdvice(item.reason)).font(.reading)
                if !item.locations.isEmpty {
                    Text(RescanItem.locationSummary(item.locations)).font(.item.weight(.medium)).foregroundStyle(AppColors.accent)
                }
                HStack(alignment: .top) {
                    coverage("Saved", item.old, item.oldFront, item.oldBack)
                    if item.phase == .result { coverage("Combined", item.new, item.front, item.back) }
                }
            }
            SectionCard(padding: 16) {
                Text(phaseTitle(item)).font(.heading)
                if blocked {
                    let banner = ownershipIssue ?? readIssue ?? "Check the scan pair before continuing this rescan."
                    NoticeBanner(text: banner, tone: .warn)
                    if let conflict = AppStore.guidedBlockedDetail(for: item, scan: scan, banner: banner) {
                        Text(conflict).font(.reading)
                    }
                } else if item.phase == .ready && (item.feederAllowed != true || original.map(store.requiresNonFeederCapture) == true) {
                    if let reason = original?.feederHold, !reason.isEmpty {
                        Text(reason).font(.reading).foregroundStyle(AppColors.warn)
                    }
                    Text("Keep this card out of the feeder. Use photos or existing files to check both sides.")
                        .font(.reading).foregroundStyle(AppColors.warn)
                } else if item.phase == .ready {
                    Text("Include both sides. Use photos or files for valuable, damaged or coated cards. Import protected photos separately from rescans.")
                        .font(.reading)
                } else {
                    Text(FeederReview.displayAdvice(item.message)).font(.reading)
                }
                if item.phase == .result, let count = item.backed, (0...8).contains(count) {
                    Text("\(count) of 8 corners have confirmed 0.5 mm backing across these scans.").font(.reading)
                }
                if item.ok == false, let missing = item.missing, !missing.isEmpty {
                    Text("Still unconfirmed · " + RescanItem.locationSummary(missing)).font(.note).foregroundStyle(AppColors.muted)
                }
                if let review = item.jpegReview, !review.isEmpty {
                    Text("Check the original Epson JPEG before another pass · " + RescanItem.locationSummary(review))
                        .font(.note).foregroundStyle(AppColors.warn)
                }
                if let macOutcome {
                    if macOutcome.kind == .running {
                        if busyJob == nil {
                            HStack(spacing: 8) {
                                ProgressView().controlSize(.small)
                                Text(macOutcome.message).font(.note).foregroundStyle(AppColors.muted)
                            }
                        }
                    } else {
                        VStack(alignment: .leading, spacing: 8) {
                            NoticeBanner(text: macOutcome.message, tone: macOutcome.kind == .failed ? .alert : .warn)
                            if !macOutcome.detail.isEmpty {
                                Text(macOutcome.detail).font(.note).foregroundStyle(AppColors.muted)
                            }
                            if macOutcome.needsReconciliation {
                                Button("Check Jobs & refresh") {
                                    perform {
                                        _ = await store.reconcileMacRescanRead(
                                            scanID: macOutcome.target.scanID,
                                            originalID: macOutcome.target.originalID
                                        )
                                    }
                                }
                                .buttonStyle(.tonal)
                                .disabled(busy || store.isReadingOnDevice)
                            }
                        }
                    }
                }
                if let scan, store.hasUnsavedPairReview(for: scan.cardId) {
                    VStack(alignment: .leading, spacing: 8) {
                        NoticeBanner(text: "Pair review not saved for \(scan.cardId). Refresh and check both scans before continuing.", tone: .warn)
                        Button("Refresh") {
                            perform { await store.refresh() }
                        }
                        .buttonStyle(.tonal)
                        .disabled(busy || store.isReadingOnDevice)
                        Button("Retry review from saved images") {
                            perform { await store.retryPairReview(scan.cardId) }
                        }
                        .buttonStyle(.tonal)
                        .disabled(busy || store.isReadingOnDevice || store.isWorkLaneBusy)
                    }
                }
                if let waiting {
                    NoticeBanner(text: waiting.failure.isEmpty ? "Both photos are saved on this device and waiting to upload."
                        : waiting.failure, tone: waiting.failure.isEmpty ? .neutral : .warn)
                } else if !blocked, item.phase == .ready, let original {
                    if store.connectionStatus.isOnline && store.state.scanner && !store.protectedFolder
                        && !store.needsFeederCheck && !store.requiresNonFeederCapture(original) {
                        ScannerSelection()
                    }
                    #if os(macOS)
                    if store.isRemoteServer || !store.connectionStatus.isOnline {
                        Text(ScanFolder.copyNotice).font(.note).foregroundStyle(AppColors.muted)
                    }
                    #endif
                    capture(original)
                    #if os(macOS)
                    if store.protectedFolder {
                        Text("Protected images can’t be used for a rescan. Add them separately. For a loose folder, finish protected folder mode in Add cards first.")
                            .font(.note).foregroundStyle(AppColors.warn)
                    } else if let folder = sessionFolder,
                              folder.draft.target == RescanTarget(original, library: store.state.library, step: session.step) {
                        checkFolder(folder)
                    }
                    #endif
                }
                FlowLayout(spacing: 8) {
                    if !blocked, item.phase == .identify, let scan {
                        if let read = store.macRescanRead(scanID: scan.cardId, originalID: item.cardID, guided: true) {
                            Button(read.label) {
                                startedJob = nil
                                perform {
                                    do {
                                        try await store.readOnMac(read)
                                    } catch {
                                        if !store.hasUncertainMacRescanRead(scanID: scan.cardId, originalID: item.cardID) {
                                            throw error
                                        }
                                    }
                                }
                            }.buttonStyle(.tonal).disabled(!canSave)
                            .accessibilityHint("Reads this saved pair. You confirm the physical copy separately.")
                        }
                        Button("Read on \(store.deviceReaderName)") {
                            perform {
                                if !(await store.readCardOnDevice(scan.cardId)), !store.hasUnsavedPairReview(for: scan.cardId) {
                                    error = store.toastMessage ?? "Check the saved scans or enter the card details."
                                }
                            }
                        }.buttonStyle(.primary).disabled(!canSave)
                        if !store.macReaderOnly && store.state.identityQueue?.allowsExternalReader != false {
                            Button(store.state.identityQueue?.localReader == true ? "Use external model" : "Use library reader") {
                                perform {
                                    try await store.readMissingIdentities(cardID: scan.cardId)
                                    startedJob = store.jobs.work
                                }
                            }.buttonStyle(.tonal).disabled(!canSave)
                        }
                        Button("Enter details") { edit(scan) }.buttonStyle(.tonal).disabled(!canSave)
                    }
                    if !blocked, item.ok == true {
                        Button("Accept & continue") { decide(.accept) }.buttonStyle(.primary).disabled(!canSave)
                    }
                    if let scan {
                        Button("Compare scans") { navigate(.pair(scan.cardId)) }
                            .buttonStyle(item.phase == .compare ? AppButtonStyle.primary : .tonal)
                    }
                    if item.phase == .multiple {
                        Button("Check matches") { navigate(.matches) }.buttonStyle(.primary)
                    }
                    if !blocked, item.phase == .separate || (item.phase == .result && item.ok == false && item.jpegReview?.isEmpty != false) {
                        Button("Choose another capture") { decide(.retry) }
                            .buttonStyle(item.ok == false ? AppButtonStyle.primary : .tonal).disabled(!canSave)
                    }
                    if busy { ProgressView().controlSize(.small) }
                }
            }
            FlowLayout(spacing: 8) {
                Button("Skip") { decide(.skip) }
                Button("Set aside") { decide(.aside) }
                Button("End session") { ending = true }
            }.buttonStyle(.tonal).disabled(!canSave || waiting?.failure.isEmpty == true)
            Text(item.phase == .changed ? "The replacement card stays untouched. Done saves your place." :
                 "Set aside marks this card as pulled. Done saves your place across devices.")
                .font(.note).foregroundStyle(AppColors.muted)
        }
    }

    private func capture(_ card: Card) -> some View {
        let target = RescanTarget(card, library: store.state.library, step: session.step)
        return FlowLayout(spacing: 8) {
            if store.scannerAvailable && !store.requiresNonFeederCapture(card) && !store.protectedFolder {
                FeederButton(purpose: .guided(target)) { pass in
                    perform {
                        try await store.scanSessionCard(card, step: session.step, confirmed: pass)
                        startedJob = store.jobs.scan
                    }
                } label: {
                    Text(store.feederProfile == .ff680w ? "Review one-card FF-680W pilot…" : "Review 600 dpi feeder pass…")
                }.buttonStyle(.tonal).disabled(!canSave)
            }
            #if os(iOS)
            Button("Camera or Photos") { photoDraft = store.captureDraft(sessionTarget: target) }
                .buttonStyle(.primary)
            #else
            Button("Choose photos") {
                sessionFolder = nil
                photoDraft = store.captureDraft(sessionTarget: target)
            }.buttonStyle(.primary)
            Button("Choose folder…") {
                let draft = store.captureDraft(sessionTarget: target)
                if let path = pickFolderMac(title: "Select the front and back of \(card.rescanTitle)") {
                    sessionFolder = FolderSelection(path: path, draft: draft)
                }
            }.buttonStyle(.tonal).disabled(store.protectedFolder)
            #endif
        }.disabled(busy || store.isScanLaneBusy || store.isPreparingFolder || store.isSubmittingFeeder)
    }

    #if os(macOS)
    private func checkFolder(_ folder: FolderSelection) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            Text(folder.path).font(.note)
            ImageHandlingPicker(selection: Binding(
                get: { sessionFolder?.handling },
                set: { if folder.id == sessionFolder?.id { sessionFolder?.handling = $0 } }
            ), secondLook: true)
            HStack {
                Button("Import rescan") {
                    guard let selected = sessionFolder, selected.id == folder.id, let handling = selected.handling,
                          let draft = selected.approved(protectedFolder: store.protectedFolder) else { return }
                    sessionFolder?.handling = nil
                    perform {
                        let kept = try await store.startImportFolder(selected.path, draft: draft, singleSided: false) { cards, second, target in
                            await reviewer.review(cards, store: store, handling: handling, secondLook: second, target: target)
                        }
                        if kept { sessionFolder = nil; startedJob = store.jobs.scan }
                    }
                }
                .buttonStyle(.primary)
                .disabled(folder.approved(protectedFolder: store.protectedFolder) == nil)
                Button("Cancel folder") { sessionFolder = nil }.buttonStyle(.tonal)
            }
        }
        .disabled(busy || store.isScanLaneBusy || store.isPreparingFolder || store.isSubmittingFeeder)
    }
    #endif

    private func coverage(_ label: String, _ limit: Int?, _ front: String?, _ back: String?) -> some View {
        func count(_ value: String?) -> String { if let value, !value.isEmpty { return value + "/4" }; return "—" }
        return VStack(alignment: .leading, spacing: 4) {
            Text(label).font(.note).foregroundStyle(AppColors.muted)
            Text(limit.map { "Scan limit \($0)" } ?? "No limit measured").font(.item.weight(.semibold))
            Text("Front \(count(front)) · Back \(count(back))").font(.note)
        }.frame(maxWidth: .infinity, alignment: .leading)
            .padding(11).background(AppColors.raisedBackground, in: RoundedRectangle(cornerRadius: 12))
    }

    private func phaseTitle(_ item: RescanSession.Request) -> String {
        switch item.phase {
        case .ready: "Capture this card only"
        case .identify: "Check the new scan"
        case .compare: "Confirm the copy"
        case .changed: "Original changed"
        case .separate: "Scans kept separate"
        case .multiple: "More than one card arrived"
        case .result: item.ok == true ? "Requested areas visible" : "Keep the saved measurements"
        }
    }

    private var summary: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text("\(session.retries) retries · \(session.total - session.done) unreviewed").font(.note)
            FlowLayout(spacing: 8) {
                Button("Back to pull list") { decide(.close) }.buttonStyle(.primary).disabled(!canSave)
                Button("Measurement history") { navigate(.history) }.buttonStyle(.tonal)
            }
            ForEach(session.outcomes) { outcome in
                HStack {
                    let card = store.card(withId: outcome.cardID)
                    VStack(alignment: .leading) {
                        Text(card?.rescanTitle ?? outcome.cardID).font(.item.weight(.semibold))
                        Text(outcome.cardID).font(.note).foregroundStyle(AppColors.muted)
                    }
                    Spacer()
                    VStack(alignment: .trailing) {
                        Text(outcome.action == "accept" ? "Accepted" : outcome.action == "aside" ? "Set aside" : "Skipped")
                        if outcome.action == "accept", let old = outcome.old, let new = outcome.new {
                            Text("Limit \(old) → \(new)").font(.note)
                        }
                    }
                }
            }
        }
    }

    private func perform(_ action: @escaping @MainActor () async throws -> Void) {
        guard !busy else { return }
        error = nil
        busy = true
        Task {
            defer { busy = false }
            do { try await action() }
            catch is CancellationError { return }
            catch { self.error = error.localizedDescription }
        }
    }

    private func decide(_ action: RescanAction) {
        guard canSave, let client = store.client else { return }
        perform {
            try await client.changeSession(action, version: session.version)
            await store.refresh()
            if action == .close { navigate(.pull) }
        }
    }
}

#if os(macOS)
private struct SessionPhotoPair: View {
    @EnvironmentObject private var store: AppStore
    @Environment(\.dismiss) private var dismiss
    let draft: CaptureDraft
    @State private var front: Data?
    @StateObject private var reviewer = PhotoCheckController()
    @State private var back: Data?
    @State private var handling: ImageHandling?
    @State private var saving = false
    @State private var error: String?

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            Text("Photos for \(draft.target?.cardID ?? "this card")").font(.heading)
            HStack(spacing: 12) { choose("Front", $front); choose("Back", $back) }
            if front != nil && back != nil {
                ImageHandlingPicker(selection: $handling, secondLook: true).disabled(saving)
            }
            if let message = store.captureConflict(draft) ?? error { NoticeBanner(text: message, tone: .alert) }
            HStack {
                Button("Cancel") { dismiss() }.buttonStyle(.tonal).keyboardShortcut(.cancelAction).disabled(saving)
                Spacer()
                Button("Save both photos") {
                    guard let front, let back, !saving, let handling,
                          let draft = handling.applying(to: draft) else { return }
                    saving = true
                    error = nil
                    Task {
                        defer { saving = false }
                        let cards = [CapturedCard(front: front, back: back)]
                        do {
                            let kept = try await store.keepCapture(draft, cards: cards, singleSided: false) { photos, second, target in
                                await reviewer.review(photos, store: store, handling: handling, secondLook: second, target: target)
                            }
                            if kept { dismiss() }
                        } catch { self.error = error.localizedDescription }
                    }
                }.buttonStyle(.primary)
                    .disabled(front == nil || back == nil || handling?.applying(to: draft) == nil
                              || saving || store.captureConflict(draft) != nil)
            }
        }.padding(20).frame(width: 520).photoChecks(reviewer).interactiveDismissDisabled(saving)
    }

    private func choose(_ side: String, _ photo: Binding<Data?>) -> some View {
        Button {
            let panel = NSOpenPanel()
            panel.title = "Select the \(side.lowercased()) of \(draft.target?.cardID ?? "this card")"
            panel.allowedContentTypes = [.jpeg, .png, .heic, .tiff]
            if panel.runModal() == .OK, let url = panel.url {
                guard let data = ScanFolder.jpegData(from: url) else { error = "Choose a readable image."; return }
                handling = nil
                photo.wrappedValue = data
                error = nil
            }
        } label: {
            VStack {
                if let data = photo.wrappedValue, let image = NSImage(data: data) {
                    Image(nsImage: image).resizable().scaledToFit()
                } else { Image(systemName: "photo.badge.plus").font(.title) }
                Text(side)
            }.frame(maxWidth: .infinity).frame(height: 245).padding(12)
                .background(AppColors.raisedBackground, in: RoundedRectangle(cornerRadius: 12))
        }.buttonStyle(.plain).disabled(saving)
    }
}
#endif
