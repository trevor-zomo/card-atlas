import Foundation

public enum FeederPurpose: Equatable, Sendable {
    case stack, closerLook, guided(RescanTarget)
}

/// The settings the operator actually saw, including the connected library and last scan.
private struct FeederPass: Equatable {
    let purpose: FeederPurpose
    let connection: UUID
    let generation: UUID
    let destination: CaptureDestination
    let scannerKey: String?
    let lastScan: Int?
    let batch: String
    let device: String
    let resolution: Int
    let fullArea, flip, singleSided, secondLook: Bool
    let target: RescanTarget?
    let pilotCards: Int?
}

/// This object lives only while a single confirmation is on screen. It is consumed before
/// the first await, even if the server rejects the pass or the connection drops.
@MainActor
public final class FeederReview {
    fileprivate let pass: FeederPass
    fileprivate var used = false
    fileprivate init(_ pass: FeederPass) { self.pass = pass }

    public static let safetyNote = "Never feed valuable or protected cards. Keep sleeves, top loaders, magnetic holders, slabs and all other plastic out of the feeder. Use photos or existing files instead."
    nonisolated public static let recoveryAdvice = "Check jobs and Saved scans in Add cards. Do not reload the feeder. A new pass needs fresh confirmation."

    /// Older servers can give feeder instructions in results shown outside the scan screen.
    /// Keep the original evidence and change only the advice displayed to the operator.
    nonisolated public static func displayAdvice(_ advice: String) -> String {
        if advice.localizedCaseInsensitiveContains("opposite edge first")
            || advice.localizedCaseInsensitiveContains("feed this card flat") {
            return "Capture both sides with all edges visible. Use photos or files for valuable or protected cards."
        }
        if advice.range(of: #"(?i)\b(re[- ]?feed|reload (the )?feeder|(feed|scan|rescan)\b[^.!?\n]{0,64}\bagain)\b"#,
                        options: .regularExpression) != nil {
            return recoveryAdvice
        }
        return advice
    }

    nonisolated public static func failureAdvice(_ reason: String) -> String {
        if reason.localizedCaseInsensitiveContains("card scanner was not found") {
            return "The card scanner was not found. \(recoveryAdvice)"
        }
        let detail = displayAdvice(reason)
        if detail.isEmpty || detail == recoveryAdvice || detail.localizedCaseInsensitiveContains("try again") {
            return recoveryAdvice
        }
        return "\(detail) \(recoveryAdvice)"
    }

    public var title: String {
        if let count = pass.pilotCards { return "Confirm FF-680W pilot · \(Activity.cards(count))" }
        return pass.target == nil ? "Confirm standard feeder pass" : "Confirm standard rescan · 1 card"
    }
    public var message: String {
        let count = pass.pilotCards ?? (pass.target == nil ? nil : 1)
        let load = count.map { "Exactly \(Activity.cards($0))" } ?? "Only the cards for this pass"
        let details = [
            pass.destination.label,
            pass.device,
            pass.batch,
            pass.target?.cardID,
            "\(pass.resolution) dpi",
            pass.singleSided ? "Fronts only" : "Both sides",
            pass.fullArea ? "Full area" : nil,
            pass.flip ? "Flip fronts" : nil,
            pass.secondLook ? "Second look" : nil,
        ].compactMap { $0 }.joined(separator: " · ")
        return "\(load) \(count == 1 ? "is" : "are") loaded. Every card is flat, inexpensive, undamaged, loose and made of plain, uncoated paper.\n\n\(Self.safetyNote)\n\n\(details)"
    }
}

extension AppStore {
    // MARK: - Lane State & Activity Strip

    var isAnyJobRunning: Bool {
        jobs.scan?.isRunning == true || jobs.work?.isRunning == true
    }

    /// Cards are coming in (the feeder, a folder of scans, an upload): nothing else can come in
    /// until that is done. The cards of the last stack being read does not count.
    public var isScanLaneBusy: Bool {
        hasLanes ? jobs.scan?.isRunning == true : isAnyJobRunning
    }

    /// The cards are being labelled and scored, or a tool of the Tools view is running: no
    /// other tool can be started until that is done. A scan does not count.
    public var isWorkLaneBusy: Bool {
        hasLanes ? jobs.work?.isRunning == true : isAnyJobRunning
    }

    public func isBusy(_ lane: JobLane) -> Bool {
        lane == .scan ? isScanLaneBusy : isWorkLaneBusy
    }

    /// Cards can be taken in from a folder, an upload or a saved scan: the server is in reach and
    /// nothing else is coming in.
    public var canTakeCardsIn: Bool {
        connectionStatus.isOnline && !isScanLaneBusy && !isPreparingFolder && !isSubmittingFeeder
    }

    public var needsFeederCheck: Bool {
        !isSubmittingFeeder && pendingFeederChecks.contains(collectionSource)
    }

    public var canFindScanners: Bool {
        canTakeCardsIn && state.scanner && captureDestination != nil && !isLoadingScanners
            && !protectedFolder && !needsFeederCheck && !pollDisconnected
    }

    /// Resolve the one preferred scanner before review. Never let the server choose a different
    /// device between confirmation and pickup, or substitute for a missing explicit selection.
    public var standardScanner: ScannerInfo? {
        guard scannersLoaded, !isLoadingScanners else { return nil }
        if !selectedDevice.isEmpty { return scanners.first { $0.device == selectedDevice } }
        let preferred = scanners.filter { $0.preferred && !$0.device.isEmpty }
        return preferred.count == 1 ? preferred.first : nil
    }

    public var scannerAvailable: Bool {
        guard state.scanner, scannersLoaded, !isLoadingScanners, !needsFeederCheck else { return false }
        if feederProfile == .ff680w { return ff680wPilotAvailable && !pilotScanners.isEmpty }
        return standardScanner != nil
    }

    public var canScan: Bool {
        canReviewFeeder(.stack)
    }

    public var pilotScanners: [ScannerInfo] {
        scanners.filter { FeederProfile.acceptsPilotDevice($0.device) }
    }

    public var canImportFolder: Bool {
        canTakeCardsIn && CardLogic.boxNameError(scanBatch) == nil
            && !(protectedFolder && (scanSecondLook || preparedTarget != nil))
    }

    /// A tool of the Tools view can be started: the server is in reach and the work lane is free.
    public var canRunTools: Bool {
        connectionStatus.isOnline && !isWorkLaneBusy && !isReadingOnDevice
    }

    /// What the scanner is doing, or did last; `nil` when there is nothing to say.
    public var scannerRow: ActivityRow? {
        Activity.scannerRow(job: jobs.scan, dismissed: dismissedRows, disconnected: pollDisconnected)
    }

    /// What is becoming of the cards behind the scenes (see `Activity.labelAndScoreRow`), with
    /// the seconds that the server named counted on to `now`.
    public func labelAndScoreRow(at now: Date = Date(), includePaused: Bool = true) -> ActivityRow? {
        if isReadingOnDevice, let progress = deviceReadProgress {
            return Activity.deviceReadingRow(
                done: progress.done,
                total: progress.total,
                identified: progress.identified,
                deviceName: deviceReaderName
            )
        }
        var waiting = queue(at: now)
        if waiting == nil, unreadCount > 0 {
            // a server that does not say how its cards stand: the unread ones wait for a button
            waiting = QueueStatus(state: .queued, waiting: QueueWaiting(read: unreadCount), cards: unreadCount)
        }
        return Activity.labelAndScoreRow(
            job: jobs.work,
            queue: !includePaused && waiting?.state == .paused ? nil : waiting,
            dismissed: dismissedRows,
            disconnected: pollDisconnected,
            canReadOnDevice: canReadOnDevice && unreadCount > 0
        )
    }

    /// The queue with its seconds counted on to `now`, to show a countdown between two looks at the server.
    public func queue(at now: Date) -> QueueStatus? {
        guard var counted = queue, let seconds = counted.retryIn else { return queue }
        counted.retryIn = max(0, seconds - Int(max(0, now.timeIntervalSince(queueAskedAt))))
        return counted
    }

    /// How many cards wait for a step that is done behind the scenes ("measure", "read",
    /// "grade"): of one box, or of all without one. The whole library's count is the server's;
    /// a box's is counted here from its cards, as is everything against a server that does not say.
    public func waitingCount(step: String, batch: String = "") -> Int {
        if batch.isEmpty, let waiting = queue?.waiting {
            switch step {
            case "measure": return waiting.measure
            case "read": return waiting.read
            case "grade": return waiting.grade
            default: return 0
            }
        }
        let cards = batch.isEmpty ? state.cards : state.cards.filter { $0.batch == batch }
        switch step {
        case "measure": return cards.filter { !CardLogic.isRescan($0) && !$0.isProtected && !$0.frontFile.isEmpty && $0.cornersSeen.isEmpty }.count
        case "read": return cards.filter(\.unread).count
        case "grade": return cards.filter { !$0.frontFile.isEmpty && !CardLogic.isRescan($0) && !$0.automaticGradingPaused && !$0.hasAIGrade }.count
        default: return 0
        }
    }

    // MARK: - Watching the Jobs

    /// Which lane a job of a server from before the lanes is shown in: it says no lane itself.
    private static func lane(ofOlder job: JobStatus) -> JobLane {
        let comesIn = ["Scan into ", "Import into ", "Upload into ", "Retry "]
        return comesIn.contains(where: job.name.hasPrefix) ? .scan : .work
    }

    /// The lanes as an older server's one job fills them.
    private static func lanes(ofOlder job: JobStatus?) -> LaneJobs {
        var lanes = LaneJobs()
        if let job { lanes[lane(ofOlder: job)] = job }
        return lanes
    }

    /// Takes the jobs and the waiting cards from a state that was just fetched.
    func takeLanes(of fetched: AppState) {
        if let lanes = fetched.jobs {
            take(lanes, queue: fetched.queue, hasLanes: true)
        } else {
            take(Self.lanes(ofOlder: fetched.job), queue: fetched.queue, hasLanes: false)
        }
    }

    private func take(_ lanes: LaneJobs, queue next: QueueStatus?, hasLanes lanesKnown: Bool) {
        if lanes.scan != jobs.scan {
            feederCheckComplete = false
            // A restart or an intervening job can erase the only visible result of a pass.
            if lanes.scan?.number != jobs.scan?.number { noteInterruptedFeeder() }
        }
        jobs = lanes
        scanJobSource = collectionSource
        finishRescan(lanes.scan)
        queue = next
        queueAskedAt = Date()
        hasLanes = lanesKnown
        if !isAnyJobRunning {
            pollDisconnected = false
        }
        watchJobs()
    }

    /// How long until the server is asked for its jobs again (seconds); `nil` when there is
    /// nothing to watch. A running job is followed every second; cards that wait, every few
    /// seconds; and a server with lanes is looked at now and then all the same, for what was
    /// started elsewhere (the web page, another device) or by the server itself.
    private var pollPause: Double? {
        if isAnyJobRunning {
            if pollErrors >= 3 { return 3 }
            // the upload queue follows its own job: there is no need to ask twice as often
            return isUploadingCaptures && jobs.work?.isRunning != true ? 3 : 1
        }
        // Retry a disconnected session that has a library to show, also one that was opened offline (nothing is
        // known of the server's lanes then). Switching servers cancels its task.
        if !connectionStatus.isOnline { return lastSyncedAt == nil ? nil : offlinePause }
        guard hasLanes else { return nil }
        switch queue?.state {
        case .running?, .queued?, .waiting?: return 3
        default: return 15
        }
    }

    /// Follows the jobs from here on. With `now` the next look does not wait for the pause that
    /// is running out: a job was just started or stopped.
    func watchJobs(now: Bool = false) {
        if pollTask != nil && !now { return }
        pollTask?.cancel()
        pollGeneration += 1
        let generation = pollGeneration
        pollTask = Task { [weak self] in
            while !Task.isCancelled {
                guard let pause = self?.pollPause else { break }
                try? await Task.sleep(for: .seconds(pause))
                if Task.isCancelled { return }
                await self?.lookAtJobs()
            }
            if let self, self.pollGeneration == generation {
                self.pollTask = nil
            }
        }
    }

    /// One look at the jobs: a few lines from the server, not the cards. The cards are fetched
    /// when a job has ended, and every few looks while one runs, so that they fill in as they are read.
    private func lookAtJobs() async {
        guard let client else { return }
        let before = jobs
        let source = collectionSource
        let generation = pollGeneration
        do {
            let snapshot = try await client.fetchJobs()
            let legacy = snapshot == nil ? try await client.fetchJob() : nil
            guard source == collectionSource, generation == pollGeneration, !Task.isCancelled else { return }
            take(snapshot?.jobs ?? Self.lanes(ofOlder: legacy), queue: snapshot?.queue, hasLanes: snapshot != nil)
            pollErrors = 0
            pollDisconnected = false
            pollTicks += 1
            let ended = JobLane.allCases.contains { lane in
                guard let job = jobs[lane], !job.isRunning else { return before[lane]?.isRunning == true }
                // it ended since the last look, or ran from start to end between two looks
                return before[lane]?.isRunning == true || before[lane]?.number != job.number
            }
            let changed = jobs.revision != nil && jobs.revision != state.jobs?.revision
            if !connectionStatus.isOnline || ended || (isAnyJobRunning ? pollTicks % 5 == 0 : changed) {
                await refresh()
            }
        } catch APIError.httpError(409, _) {
            // The endpoint was remounted. Never consume its jobs as completions for the old library.
            guard source == collectionSource, generation == pollGeneration, !Task.isCancelled else { return }
            await refresh()
        } catch {
            guard source == collectionSource, generation == pollGeneration, !Task.isCancelled else { return }
            pollErrors += 1
            guard pollErrors >= 3 else { return }
            if isAnyJobRunning {
                pollDisconnected = true
                noteInterruptedFeeder()
            } else {
                await refresh()   // update the offline banner and back off between attempts
            }
        }
    }

    /// Asks the server for its jobs and the waiting cards now, without the cards.
    public func refreshJobs() async {
        await lookAtJobs()
    }

    /// Notes a job that the server just started for this app, and follows it.
    private func started(_ job: JobStatus, in lane: JobLane) {
        if lane == .scan {
            feederCheckComplete = false
            scanJobSource = collectionSource
        }
        jobs[JobLane(rawValue: job.lane) ?? lane] = job
        watchJobs(now: true)
    }

    /// Puts a row of the activity strip away. It comes back when it has something else to say:
    /// another job has ended, or more cards wait.
    public func dismiss(_ row: ActivityRow) {
        if dismissedRows.count > 40 {
            dismissedRows.removeAll()   // what they were about is long gone
        }
        dismissedRows.insert(row.signature)
    }

    /// Stops the job that is running in a lane. What it has done so far is kept.
    public func cancelJob(in lane: JobLane) async {
        guard let client else { return }
        do {
            let stopping = try await client.cancelJob(lane: lane)
            guard isCurrent(client) else { return }
            started(stopping, in: lane)
        } catch {
            showError(error, from: client)
        }
    }

    // MARK: - Scanners, Scan, Import & Failed Scans

    /// The operator explicitly chose Find scanners. A library refresh never calls this.
    public func loadScanners(notify: Bool) async {
        guard canFindScanners, let client else { return }
        let generation = UUID()
        feederGeneration = generation
        let profile = feederProfile
        scannerNotice = ""
        isLoadingScanners = true
        defer {
            if isCurrent(client), generation == feederGeneration { isLoadingScanners = false }
        }
        do {
            let (res, info) = try await client.discoverScanners(pilot: profile == .ff680w) {
                guard self.isCurrent(client), generation == self.feederGeneration,
                      self.feederProfile == profile, self.canTakeCardsIn, self.state.scanner,
                      !self.pollDisconnected, !self.protectedFolder, !self.needsFeederCheck else {
                    throw CancellationError()
                }
            }
            guard isCurrent(client), generation == feederGeneration else { return }
            scannerKey = info.libraryKey
            // Blank or padded device names can be trimmed into an automatic selection by a server.
            scanners = res.installed ? res.scanners.filter {
                !$0.device.isEmpty && $0.device == $0.device.trimmingCharacters(in: .whitespacesAndNewlines)
                    && $0.device.rangeOfCharacter(from: .controlCharacters) == nil
            } : []
            scannersLoaded = true
            ff680wPilotAvailable = info.ff680wPilot && !pilotScanners.isEmpty
            if !pilotScanners.contains(where: { $0.device == pilotDevice }) { pilotDevice = "" }
            if notify {
                showToast(scanners.isEmpty
                    ? "No scanners detected"
                    : "Found \(scanners.count) scanner\(scanners.count == 1 ? "" : "s")")
            }
        } catch {
            guard isCurrent(client), generation == feederGeneration else { return }
            scanners = []
            scannersLoaded = true
            scannerKey = nil
            ff680wPilotAvailable = false
            pilotDevice = ""
            scannerNotice = error is CancellationError ? "Scanner search cancelled." : FeederReview.displayAdvice(error.localizedDescription)
            if notify { showToast(scannerNotice) }
        }
    }

    func noteInterruptedFeeder() {
        guard let job = jobs.scan, job.isRunning, job.isFeederJob, let scanJobSource else { return }
        if !pendingFeederChecks.contains(scanJobSource) { pendingFeederChecks.insert(scanJobSource) }
        feederCheckComplete = false
    }

    /// Recovery is read-only. A refresh or a successful reconnect must never replay the pass
    /// or silently acknowledge the results on the operator's behalf.
    public func checkFeederStatus() async {
        guard needsFeederCheck, !isCheckingFeeder, connectionStatus.isOnline, let client else { return }
        let before = jobs.scan
        isCheckingFeeder = true
        feederCheckComplete = false
        defer { if isCurrent(client) { isCheckingFeeder = false } }
        do {
            let (snapshot, saved) = try await client.fetchFeederStatus(scannerKey: scannerKey)
            guard isCurrent(client), needsFeederCheck, connectionStatus.isOnline,
                  jobs.scan == before || jobs.scan == snapshot.jobs.scan else { return }
            take(snapshot.jobs, queue: snapshot.queue, hasLanes: true)
            pollErrors = 0
            pollDisconnected = false
            state.failedScans = saved
            feederCheckComplete = !isScanLaneBusy
        } catch {
            guard isCurrent(client) else { return }
            showToast("Could not check jobs and Saved scans. Reconnect before another feeder pass.")
        }
    }

    public func acknowledgeFeederCheck() {
        guard needsFeederCheck, feederCheckComplete, !isCheckingFeeder,
              connectionStatus.isOnline, !isScanLaneBusy, !pollDisconnected else { return }
        pendingFeederChecks.remove(collectionSource)
        feederCheckComplete = false
        feederGeneration = UUID()
    }

    /// Prepare the next capture without touching hardware or changing the usual scan resolution.
    public func prepareRescan(for card: Card, step: String? = nil) {
        guard !card.isProtected else { showToast("Grading rescans require loose-card images."); return }
        guard CardLogic.boxNameError(card.batch) == nil, !CardLogic.isRescan(card) else { return }
        scanBatch = card.batch
        preparedRescan = (RescanTarget(card, library: state.library, step: step),
                          preparedRescan?.previousSingleSided ?? scanSingleSided, nil)
        scanSingleSided = false
        scanSecondLook = true
        selectedTab = .scan
    }

    /// Never propose the feeder for a known protected, set-aside or valuable copy. A missing
    /// price is not evidence that the card is inexpensive, so the operator must still confirm.
    public func requiresNonFeederCapture(_ card: Card) -> Bool {
        if card.automaticGradingPaused || card.gradingStatus?.isEmpty == false || !card.setAside.isEmpty
            || card.worthGrading || CardLogic.triageStatus(of: card) == .submit { return true }
        let threshold = state.settings.keepValue > 0 ? state.settings.keepValue : LibrarySettings.defaults.keepValue
        return [card.value, card.worth, card.priceUngraded, card.priceDearest].compactMap(CardLogic.amount)
            .contains { $0 >= threshold }
    }

    private func feederPass(_ purpose: FeederPurpose) -> FeederPass? {
        guard connectionStatus.isOnline, !isScanLaneBusy, !isPreparingFolder, !isLoadingScanners,
              !protectedFolder, !pollDisconnected, !needsFeederCheck, scannerAvailable,
              let destination = captureDestination, let client else { return nil }
        let target: RescanTarget?
        let batch: String
        switch purpose {
        case .stack, .closerLook:
            if purpose == .closerLook {
                guard preparedTarget == nil, !closerLookCards.contains(where: requiresNonFeederCapture) else { return nil }
            }
            target = preparedTarget
            batch = scanBatch.trimmingCharacters(in: .whitespacesAndNewlines)
        case .guided(let selected):
            guard selected.step != nil else { return nil }
            target = selected
            batch = selected.batch
        }
        guard CardLogic.boxNameError(batch) == nil else { return nil }
        if let target {
            guard let card = card(withId: target.cardID), !requiresNonFeederCapture(card),
                  target == RescanTarget(card, library: state.library, step: target.step),
                  target.batch == batch else { return nil }
            if let step = target.step {
                guard step == state.rescanSession?.step, state.rescanSession?.current?.cardID == target.cardID,
                      state.rescanSession?.current?.phase == .ready else { return nil }
            }
        }
        let pilot = feederProfile == .ff680w
        let directed = target != nil || purpose == .closerLook
        let secondLook = directed || scanSecondLook
        let count = secondLook ? 1 : pilotCards
        if pilot {
            guard state.scanner, scannersLoaded, ff680wPilotAvailable,
                  pilotScanners.contains(where: { $0.device == pilotDevice }),
                  FeederProfile.pilotCounts.contains(count) else { return nil }
        }
        guard let device = pilot ? pilotDevice : standardScanner?.device else { return nil }
        return FeederPass(purpose: purpose, connection: client.instanceID, generation: feederGeneration,
                          destination: destination, scannerKey: scannerKey, lastScan: jobs.scan?.number,
                          batch: batch, device: device,
                          resolution: pilot || directed ? Self.closerLookResolution : scanResolution,
                          fullArea: !pilot && scanFullArea, flip: scanFlip,
                          singleSided: !pilot && !directed && scanSingleSided,
                          secondLook: secondLook, target: target, pilotCards: pilot ? count : nil)
    }

    public func canReviewFeeder(_ purpose: FeederPurpose) -> Bool {
        !isSubmittingFeeder && feederPass(purpose) != nil
    }

    public func reviewFeeder(_ purpose: FeederPurpose = .stack) -> FeederReview? {
        guard !isSubmittingFeeder, let pass = feederPass(purpose) else { return nil }
        return FeederReview(pass)
    }

    private func submitFeeder(_ review: FeederReview?, for purpose: FeederPurpose) async throws {
        if needsFeederCheck {
            review?.used = true
            throw APIError.feederStatusUnknown(nil)
        }
        guard let review, !review.used else {
            throw APIError.httpError(412, "Confirm the cards loaded for this pass first.")
        }
        review.used = true
        let pass = review.pass
        let changed = APIError.httpError(409, "The scanner, library or selection changed. Check the cards and confirm again.")
        guard !isSubmittingFeeder, let client, pass == feederPass(purpose) else { throw changed }
        let source = collectionSource
        isSubmittingFeeder = true
        defer {
            // Expire other open dialogs, including when the result of this request was lost.
            if feederGeneration == pass.generation { feederGeneration = UUID() }
            isSubmittingFeeder = false
        }
        var job = try await client.startScan(
            batch: pass.batch, resolution: pass.resolution, device: pass.device,
            fullArea: pass.fullArea, flip: pass.flip, singleSided: pass.singleSided,
            secondLook: pass.secondLook, target: pass.target, requestID: UUID(), pilotCards: pass.pilotCards,
            scannerKey: pass.scannerKey
        ) {
            // A capability check may have suspended while the operator or another device moved on.
            guard pass == self.feederPass(purpose) else { throw changed }
            try Task.checkCancellation()
            self.feederCheckComplete = false
            self.pendingFeederChecks.insert(source)
        }
        guard isCurrent(client) else { throw CancellationError() }
        guard job.number > (pass.lastScan ?? 0), connectionStatus.isOnline, !pollDisconnected else {
            throw APIError.feederStatusUnknown(nil)
        }
        if jobs.scan?.number != pass.lastScan {
            // A concurrent status refresh can already have a newer or even a completed job.
            guard let current = jobs.scan, current.number == job.number, current.kind == "scan" else {
                throw APIError.feederStatusUnknown(nil)
            }
            if current.isDone || current.isFailed || job.isRunning { job = current }
        }
        pendingFeederChecks.remove(source)
        if purpose == .stack { submittedScan(job, secondLook: pass.secondLook, target: pass.target) }
        else { started(job, in: .scan) }
    }

    /// The one scan in the session does not change the next stack's resolution or box.
    public func scanSessionCard(_ card: Card, step: String, confirmed review: FeederReview? = nil) async throws {
        let target = RescanTarget(card, library: state.library, step: step)
        try await submitFeeder(review, for: .guided(target))
    }

    public func readMissingIdentities(batch: String = "", cardID: String? = nil) async throws {
        guard let client, connectionStatus.isOnline else { throw URLError(.notConnectedToInternet) }
        let job = try await client.readMissingIdentities(batch: batch, cardID: cardID)
        guard isCurrent(client) else { throw CancellationError() }
        started(job, in: .work)
    }

    public func importSessionFolder(_ path: String, target: RescanTarget, review: PhotoReviewer? = nil) async throws {
        guard !protectedFolder else {
            throw APIError.httpError(412, "Import protected cards separately from second looks.")
        }
        guard !isPreparingFolder else { return }
        isPreparingFolder = true
        defer { isPreparingFolder = false }
        let folder = URL(fileURLWithPath: path)
        let source = collectionSource
        let images = try await Task.detached(priority: .userInitiated) {
            try ScanFolder.read(folder, singleSided: false)
        }.value
        guard images.count == 1, images.first?.back != nil else {
            throw APIError.httpError(412, "Choose a folder with the front and back of this card only.")
        }
        guard source == collectionSource, target.library == state.library, target.step == state.rescanSession?.step else {
            throw APIError.httpError(412, "The session changed. Check the selected copy before importing.")
        }
        if isRemoteServer || !connectionStatus.isOnline {
            var approved = images
            if let review {
                guard let checked = await review(images, true, target) else { return }
                approved = checked
            }
            guard source == collectionSource, target.library == state.library, target.step == state.rescanSession?.step else {
                throw APIError.httpError(412, "The session changed. Check the selected card.")
            }
            let kept = await keepCapture(batch: target.batch, cards: approved, singleSided: false,
                                         secondLook: true, preserveSides: false, sessionTarget: target)
            if !kept { throw APIError.httpError(412, toastMessage ?? "The capture could not be saved.") }
        } else {
            guard let client else { throw URLError(.notConnectedToInternet) }
            let job = try await client.startImportFolder(batch: target.batch, folder: path,
                singleSided: false, secondLook: true, target: target)
            guard isCurrent(client) else { throw CancellationError() }
            started(job, in: .scan)
        }
    }

    /// Receiving a job number is not confirmation that the feeder picked up the card.
    func submittedScan(_ job: JobStatus, secondLook: Bool, target: RescanTarget?) {
        if secondLook && target == preparedTarget {
            if target != nil {
                preparedRescan?.job = job.number
                finishRescan(job)
            } else {
                scanSecondLook = false
            }
        }
        started(job, in: .scan)
    }

    private func finishRescan(_ job: JobStatus?) {
        guard let number = preparedRescan?.job, let job, job.number >= number else { return }
        if job.number != number || job.savedScan != nil || (job.state == "done" && job.step != "stopped") {
            scanSecondLook = false
        } else if !job.isRunning {
            preparedRescan?.job = nil
            showToast("The scan failed. \(FeederReview.recoveryAdvice)")
        }
    }

    public func startScan(confirmed review: FeederReview? = nil) async {
        guard let client else { showToast("Not connected to server"); return }
        do { try await submitFeeder(review, for: .stack) }
        catch { showError(error, from: client) }
    }

    /// The resolution of a closer look. It is asked for that one scan and saved nowhere.
    public static let closerLookResolution = 600

    /// The normal resolution and second-look switch stay as they are.
    public func startCloserLookScan(confirmed review: FeederReview? = nil) async {
        guard let client else { showToast("Not connected to server"); return }
        do { try await submitFeeder(review, for: .closerLook) }
        catch { showError(error, from: client) }
    }

    public func startImportFolder(_ folderOverride: String? = nil, protectedCards: Bool = false,
                                  review: PhotoReviewer? = nil) async {
        guard !isPreparingFolder, !isSubmittingFeeder else { return }
        let protectedCards = protectedCards || protectedFolder
        guard !(protectedCards && (scanSecondLook || preparedTarget != nil)) else {
            showToast("Import protected cards separately from second looks.")
            return
        }
        guard let client else { showToast("Not connected to server"); return }
        let batch = scanBatch.trimmingCharacters(in: .whitespacesAndNewlines)
        if let error = CardLogic.boxNameError(batch) { showToast(error); return }
        let folder = (folderOverride ?? importFolder).trimmingCharacters(in: .whitespacesAndNewlines)
        guard !folder.isEmpty else { showToast("Choose a folder of scans first"); return }
        importFolder = folder
        let wasSecond = scanSecondLook
        let target = preparedTarget

        // A server on another computer (the NAS container, say) cannot see a folder of this one:
        // its scans are uploaded instead
        let expandedPath = (folder as NSString).expandingTildeInPath
        var isDir: ObjCBool = false
        if isRemoteServer, FileManager.default.fileExists(atPath: expandedPath, isDirectory: &isDir), isDir.boolValue {
            await uploadLocalScanFolder(
                URL(fileURLWithPath: expandedPath),
                batch: batch,
                singleSided: target == nil && scanSingleSided,
                secondLook: wasSecond, target: target, protectedCards: protectedCards, review: review
            )
            return
        }

        do {
            let started = try await client.startImportFolder(
                batch: batch,
                folder: folder,
                singleSided: target == nil && scanSingleSided,
                secondLook: wasSecond, target: target, protectedCards: protectedCards
            )
            guard isCurrent(client) else { return }
            submittedScan(started, secondLook: wasSecond, target: target)
        } catch {
            showError(error, from: client)
        }
    }

    private func uploadLocalScanFolder(
        _ folderURL: URL,
        batch: String,
        singleSided: Bool,
        secondLook: Bool,
        target: RescanTarget?,
        protectedCards: Bool,
        review: PhotoReviewer?
    ) async {
        let source = collectionSource
        isPreparingFolder = true
        defer { isPreparingFolder = false }
        let cards: [CapturedCard]
        do {
            cards = try await Task.detached(priority: .userInitiated) {
                try ScanFolder.read(folderURL, singleSided: singleSided)
            }.value
        } catch {
            showToast(error.localizedDescription)
            return
        }
        var approved = cards
        if let review {
            guard let checked = await review(cards, secondLook, target) else { return }
            approved = checked
        }
        guard preparedTarget == target, source == collectionSource, protectedCards || !protectedFolder else {
            showToast("The library or selected card changed. Choose the folder again.")
            return
        }
        if await keepCapture(batch: batch, cards: approved, singleSided: singleSided, secondLook: secondLook,
                             preserveSides: false, protectedCards: protectedCards) {
            showToast("Queued \(cards.count) card\(cards.count == 1 ? "" : "s") for \(batch).")
        }
    }

    public func retryFailedScan(_ failed: FailedScan) async {
        guard let client else { return }
        let batch = failed.batch.isEmpty ? scanBatch : failed.batch
        do {
            let started = try await client.retryFailedScan(
                name: failed.name,
                batch: batch
            )
            guard isCurrent(client) else { return }
            self.started(started, in: .scan)
        } catch {
            showError(error, from: client)
        }
    }

    public func deleteFailedScan(_ failed: FailedScan) async {
        guard let client else { return }
        do {
            _ = try await client.deleteFailedScan(name: failed.name)
            guard isCurrent(client) else { return }
            showToast("Saved scan discarded")
            await refresh()
        } catch {
            showError(error, from: client)
        }
    }

    // MARK: - Duplicates & Settings

    public func decideDuplicates(_ selection: DuplicateSelection, duplicate: String) async {
        guard let client, connectionStatus.isOnline, selectedFilter == .undecided,
              selection == DuplicateSelection(cards: filteredCards, source: collectionSource,
                                              libraryKey: state.home?.source.key) else {
            showToast("Selection changed. Review the cards and confirm again.")
            return
        }
        do {
            let res = try await client.decideDuplicates(selection, duplicate: duplicate)
            guard selection.source == collectionSource else { return }
            if let count = res.toConfirm, count > 0 { showToast("\(count) to confirm in Rescan Center") }
            else { showToast("\(Activity.cards(res.changed)) updated") }
            await refresh()
        } catch {
            guard selection.source == collectionSource else { return }
            if case APIError.httpError(409, _) = error { await refresh() }
            if selection.source == collectionSource { showToast(error.localizedDescription) }
        }
    }

    public func updateSetting(_ key: String, value: Any) async {
        guard let client else { showToast("Offline — connect to the server to change settings"); return }
        do {
            _ = try await client.updateSettings([key: value])
            guard isCurrent(client) else { return }
            await refresh()
        } catch {
            showError(error, from: client)
        }
    }

    // MARK: - Model Servers: the Card Reader and the AI Grader

    /// Saves the one card reader address and model name, which live in the server's settings,
    /// then has the server check the reader at its new address.
    public func saveReader(url: String, model: String) async {
        guard let client else { showToast("Offline — connect to the server to change settings"); return }
        do {
            _ = try await client.updateSettings([
                "reader_url": url.trimmingCharacters(in: .whitespacesAndNewlines),
                "reader_model": model.trimmingCharacters(in: .whitespacesAndNewlines),
            ])
            guard isCurrent(client) else { return }
            await refresh()
        } catch {
            showError(error, from: client)
            return
        }
        if isCurrent(client) { await checkReader(notify: true) }
    }

    /// Has the server check its card reader now and takes its answer as the reader's state.
    public func checkReader(notify: Bool) async {
        guard let client else {
            if notify { showToast("Offline — connect to the server to check the card reader") }
            return
        }
        isCheckingReader = true
        defer { if isCurrent(client) { isCheckingReader = false } }
        do {
            let reader = try await client.fetchReader(refresh: true)
            guard isCurrent(client) else { return }
            state.reader = reader
            if notify {
                switch reader.reachable {
                case true?: showToast("The card reader is answering")
                case false?: showToast("The card reader is not answering")
                case nil: showToast("The card reader has not been checked yet")
                }
            }
        } catch {
            guard isCurrent(client) else { return }
            showToast("Could not check the card reader: \(error.localizedDescription)")
        }
    }

    /// Saves the AI grader's address, which lives in the server's settings like the reader's,
    /// then has the server ask the grader at its new address.
    public func saveGrader(url: String) async {
        guard let client else { showToast("Offline — connect to the server to change settings"); return }
        do {
            _ = try await client.updateSettings(["grader_url": url.trimmingCharacters(in: .whitespacesAndNewlines)])
            guard isCurrent(client) else { return }
            await refresh()
        } catch {
            showError(error, from: client)
            return
        }
        if isCurrent(client) { await checkGrader(notify: true) }
    }

    /// Has the server ask its AI grader now and takes its answer as the grader's state.
    public func checkGrader(notify: Bool) async {
        guard let client else {
            if notify { showToast("Offline — connect to the server to check the AI grader") }
            return
        }
        isCheckingGrader = true
        defer { if isCurrent(client) { isCheckingGrader = false } }
        do {
            let grader = try await client.fetchGrader(refresh: true)
            guard isCurrent(client) else { return }
            state.grader = grader
            if notify {
                switch grader.reachable {
                case true?: showToast("The AI grader is answering")
                case false?: showToast("The AI grader is not answering")
                case nil: showToast("The AI grader has not been checked yet")
                }
            }
        } catch APIError.httpError(404, _) {
            if notify && isCurrent(client) { showToast("This server has no AI grader yet. It comes with its next update.") }
        } catch {
            guard isCurrent(client) else { return }
            showToast("Could not check the AI grader: \(error.localizedDescription)")
        }
    }

    /// The model servers that the waiting cards are held up by are asked now. When they answer
    /// again the cards are labelled and scored at once: the server would otherwise wait until
    /// it is time for its own next try.
    public func checkBlockedServers() async {
        guard let client else { showToast("Offline — connect to the server first"); return }
        let blocked = Set(queue?.blocked.map(\.step) ?? [])
        if blocked.contains("read") || blocked.isEmpty {
            await checkReader(notify: false)
        }
        if blocked.contains("grade"), isCurrent(client) {
            await checkGrader(notify: false)
        }
        guard isCurrent(client) else { return }
        await refreshJobs()
        guard isCurrent(client), let queue, !isWorkLaneBusy else { return }
        switch queue.state {
        case .waiting:
            let name = Activity.blockedServers(queue)
            showToast("\(name.prefix(1).uppercased() + name.dropFirst()) still \(queue.blocked.count > 1 ? "do" : "does") not answer")
        case .queued, .paused:
            await labelAndScoreNow(quiet: true)
        case .running, .idle:
            break
        }
    }

    // MARK: - Label and Score, and the Tools

    /// Labels and scores the cards that wait, in every box: they are measured, read, checked
    /// against their sets, priced and AI graded. This is what the server does by itself after a
    /// scan, started by hand.
    public func labelAndScoreNow(quiet: Bool = false) async {
        guard let client else { showToast("Offline — connect to the server to label and score cards"); return }
        do {
            let job = try await client.startProcessUnread()
            guard isCurrent(client) else { return }
            started(job, in: .work)
        } catch APIError.httpError(409, let message) {
            guard isCurrent(client) else { return }
            // the server got there first, or a tool is running: what waits is taken along after it
            if !quiet { showToast(message) }
            await refreshJobs()
        } catch {
            showError(error, from: client)
        }
    }

    /// Starts a tool of the Tools view, which runs in the work lane.
    private func startTool(_ what: String, _ start: (APIClient) async throws -> JobStatus) async {
        guard let client else { showToast("Offline — connect to the server to \(what)"); return }
        do {
            let job = try await start(client)
            guard isCurrent(client) else { return }
            started(job, in: .work)
        } catch {
            showError(error, from: client)
        }
    }

    /// Labels and scores the cards of the chosen box (or of all): with `redo`, cards that were read before too.
    public func startProcess(redo: Bool) async {
        let batch = toolsBatch
        await startTool("label and score cards") { try await $0.startProcess(redo: redo, batch: batch) }
    }

    public func startIdentify(redo: Bool) async {
        let batch = toolsBatch
        await startTool("read cards") { try await $0.startIdentify(redo: redo, batch: batch) }
    }

    public func startMeasurementPreview(_ scope: MeasurementScope) async throws -> JobStatus {
        guard let client else { throw APIError.networkError("Connect to the library to preview scans.") }
        let job = try await client.previewMeasurements(scope)
        guard isCurrent(client) else { throw CancellationError() }
        started(job, in: .work)
        return job
    }

    public func setPulled(_ pulled: Bool, card: Card) async throws {
        guard let client else { throw APIError.networkError("Connect to the library to save the pull list.") }
        if let storage = state.home?.storage {
            guard let entry = storage.pulls.first(where: { $0.id == card.id }),
                  (entry.state == "pulled") != pulled else {
                throw APIError.httpError(409, "Check the current pull list before saving.")
            }
            let change = try await client.changePull(pulled ? .pull : .return, card: card, entry: entry)
            guard isCurrent(client) else { return }
            await refresh()
            if isCurrent(client) {
                showToast(connectionStatus.isOnline ? (pulled ? "Marked as pulled." : "Returned to storage.") :
                            "Saved. Reconnect to see your updated list.", undo: change.activityID)
            }
            return
        }
        let result = try await client.setPulled(pulled, card: card)
        guard isCurrent(client),
              self.card(withId: result.cardID)?.scannedAt == card.scannedAt,
              let index = state.rescanCenter?.firstIndex(where: { $0.cardID == result.cardID })
        else { return }
        state.rescanCenter?[index].pulled = result.pulled
    }

    public func startPrices(redo: Bool, batch: String? = nil) async {
        let selection = batch ?? toolsBatch
        await startTool("look prices up") { try await $0.startPrices(redo: redo, batch: selection) }
    }

    /// Has the AI grader grade the cards of the chosen box (or of all) that it has not graded; with `redo`, all of them.
    public func startAIGrade(redo: Bool) async {
        let batch = toolsBatch
        await startTool("AI grade cards") { try await $0.startAIGrade(batch: batch, redo: redo) }
    }

    public func startImportPricesCSV(source: String, year: String, brand: String, sport: String) async {
        await startTool("import prices") {
            try await $0.startImportPricesCSV(source: source, year: year, brand: brand, sport: sport)
        }
    }

    public func startFetchPricesAPI(token: String, onlyMissing: Bool) async {
        let batch = toolsBatch
        await startTool("fetch prices") {
            try await $0.startFetchPricesAPI(token: token, onlyMissing: onlyMissing, batch: batch)
        }
    }

    public func startBackup(folder: String) async {
        backupFolder = folder.trimmingCharacters(in: .whitespacesAndNewlines)
        let destination = backupFolder
        await startTool("back the library up") { try await $0.startBackup(folder: destination) }
    }
}
