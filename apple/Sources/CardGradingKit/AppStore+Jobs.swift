import Foundation

public struct DirectedMacReadTarget: Hashable, Sendable {
    public let source: String
    public let scanID: String
    public let originalID: String

    public init(source: String, scanID: String, originalID: String) {
        self.source = source
        self.scanID = scanID
        self.originalID = originalID
    }
}

public struct DirectedMacReadOutcome: Equatable, Sendable {
    public enum Kind: Equatable, Sendable {
        case running
        case uncertain
        case failed
        case problem
        case manual
        case review
        case superseded
    }

    public let target: DirectedMacReadTarget
    public let kind: Kind
    public let message: String
    public let detail: String
    public let job: JobStatus?

    public var needsReconciliation: Bool {
        kind == .uncertain || kind == .superseded
    }

    public init(
        target: DirectedMacReadTarget,
        kind: Kind,
        message: String,
        detail: String = "",
        job: JobStatus? = nil
    ) {
        self.target = target
        self.kind = kind
        self.message = message
        self.detail = detail
        self.job = job
    }
}

public enum FeederPurpose: Equatable, Sendable {
    case stack, closerLook, guided(RescanTarget)
}

/// The settings the operator actually saw, including the connected library and last scan.
private struct FeederPass: Equatable {
    let purpose: FeederPurpose
    let profile: FeederProfile
    let connection: UUID
    let generation: UUID
    let destination: CaptureDestination
    let scannerKey: String?
    let scannerReceipts: Bool
    let lastScan: JobStatus?
    let feederRevision: String?
    let savedScans: [FailedScan]
    let setAsideScans: [SetAsideScan]
    let batch: String
    let device: String
    let resolution: Int
    let fullArea, flip, singleSided, secondLook: Bool
    let target: RescanTarget?
    let rescanRevision: String?
    let closerLookTargets: [RescanTarget]
    let preparationID: UUID?
    let pilotCards: Int?
}

/// This object lives only while a single confirmation is on screen. It is consumed before
/// the first await, even if the server rejects the pass or the connection drops.
@MainActor
public final class FeederReview {
    fileprivate let pass: FeederPass
    fileprivate var used = false
    fileprivate init(_ pass: FeederPass) { self.pass = pass }

    public static let safetyNote = "Never feed protected, valuable, graded, damaged, thick or coated cards or unknown stock. "
        + "No plastic, sleeves, top loaders, magnetic holders, slabs or thick stacks. Use photos or files. "
        + "Stop immediately for jams, bends, resistance, misfeeds, damage or a wrong count. "
        + "Check saved originals for missing cards. No automatic retry. Confirm every pass."
    nonisolated public static let recoveryAdvice = "Stop. Check jobs and Saved scans in Add cards. "
        + "Check for missing or damaged cards and compare the order with saved originals. "
        + "Do not reload. No automatic retry. Each pass needs fresh confirmation."
    nonisolated public static let pilotProfileSummary =
        "600 dpi · Both sides · JPEG quality 100 · Overscan + paper end"
    nonisolated public static let pilotWarning =
        "Leading corners may still clip. Double-feed detection uses the device default and is not confirmed."
    nonisolated public static let pilotStackSafetyNote =
        "A clean single-card pass does not make a stack safe."
    nonisolated public static let pilotStackNote =
        "\(pilotStackSafetyNote) Confirm each load separately. "
        + "Use photos or files for thick cards, questionable stock or any protected card."

    /// Older servers can give feeder instructions in results shown outside the scan screen.
    /// Keep the original evidence and change only the advice displayed to the operator.
    nonisolated public static func displayAdvice(_ advice: String) -> String {
        displayAdvice(advice, feederFailure: false)
    }

    nonisolated private static func displayAdvice(_ advice: String, feederFailure: Bool) -> String {
        let hint = advice.replacingOccurrences(of: "Move the light to one side or tilt the sleeve away from it.",
            with: "For photos, move the light to one side. Keep sleeves and holders out of the feeder.", options: .caseInsensitive)
            .replacingOccurrences(of: "Scanned pages saved for retry.",
                with: "Look for pages in Saved scans. Use those files only. Do not reload.", options: .caseInsensitive)
        let handling = #"(?i)(?:opposite (?:long |short )?edge|feed this card flat|rescan both sides at 600 dpi)"#
        let retry = #"(?i)\b(re[- ]?feed|reload (the )?feeder|retry the scan(?! from files)|try scanning again|(feed|scan|rescan)\b[^.!?\n]{0,64}\bagain)\b"#
        var capture = false, pause = false
        let sentences = hint.components(separatedBy: .newlines).flatMap { $0.components(separatedBy: ". ") }
        let facts = sentences.compactMap { sentence -> String? in
            if sentence.range(of: handling, options: .regularExpression) != nil {
                capture = true
                return sentence.localizedCaseInsensitiveContains("600 dpi")
                    ? "Look for 600 dpi images with backing around all four edges." : nil
            }
            if sentence.localizedCaseInsensitiveContains("Check the feeder for a jam or double feed and separate the cards") {
                pause = true
                return "Possible jam or double feed."
            }
            if sentence.range(of: retry, options: .regularExpression) != nil
                || (feederFailure && sentence.localizedCaseInsensitiveContains("try again"))
                || sentence.localizedCaseInsensitiveContains("Check the feeder and separate cards") {
                pause = true
                if let suffix = sentence.range(of: #"(?i),? and (press scan feeder|try) again\.?$"#, options: .regularExpression) {
                    return String(sentence[..<suffix.lowerBound]) + "."
                }
                return nil
            }
            return sentence.isEmpty ? nil : sentence.hasSuffix(".") ? sentence : sentence + "."
        }
        guard capture || pause else { return hint }
        let safe = "Check both saved originals for clear edges. Use photos or files for protected, damaged or valuable cards or unknown stock."
        return (facts + [pause ? recoveryAdvice : safe]).joined(separator: " ")
    }

    nonisolated public static func failureAdvice(_ reason: String) -> String {
        let detail = displayAdvice(reason, feederFailure: true)
        if detail.isEmpty { return recoveryAdvice }
        if detail.contains("No automatic retry.") && detail.contains("fresh confirmation") { return detail }
        return "\(detail) \(recoveryAdvice)"
    }

    public var title: String {
        if let count = pass.pilotCards { return "Confirm FF-680W pilot · \(Activity.cards(count))" }
        return pass.target == nil ? "Confirm standard feeder pass" : "Confirm standard rescan · 1 card"
    }
    public var message: String {
        let count = pass.pilotCards ?? (pass.target == nil ? nil : 1)
        let load = count.map { "Exactly \(Activity.cards($0))" } ?? "Only the cards for this pass"
        let profile = pass.profile == .ff680w
            ? [Self.pilotProfileSummary]
            : [
                "\(pass.resolution) dpi",
                pass.singleSided ? "Fronts only" : "Both sides",
                pass.fullArea ? "Full area" : nil,
            ].compactMap { $0 }
        let details = (
            [pass.destination.label, pass.device, pass.batch, pass.target?.cardID].compactMap { $0 }
            + profile
            + [pass.flip ? "Flip fronts" : nil, pass.secondLook ? "Second look" : nil].compactMap { $0 }
        ).joined(separator: " · ")
        let pilotNotice = pass.profile == .ff680w
            ? "\n\(Self.pilotWarning) \(Self.pilotStackSafetyNote)"
            : ""
        return "\(load) \(count == 1 ? "is" : "are") loaded. Every card is flat, inexpensive, undamaged, loose and made of plain, uncoated paper.\n\n\(Self.safetyNote)\n\n\(details)\(pilotNotice)"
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
        addingSavedPilot || restoringScanID != nil || (hasLanes ? jobs.scan?.isRunning == true : isAnyJobRunning)
    }

    public var changingServerWouldInterruptCapture: Bool {
        isScanLaneBusy || isSubmittingFeeder || isCheckingFeeder || isPreparingFolder
    }

    /// The cards are being labelled and scored, or a tool of the Tools view is running: no
    /// other tool can be started until that is done. A scan does not count.
    public var isWorkLaneBusy: Bool {
        startingMacRead || (hasLanes ? jobs.work?.isRunning == true : isAnyJobRunning)
    }

    public var readingSavedIdentities: Bool {
        startingMacRead || (jobs.work?.isRunning == true && jobs.work?.kind == "identities")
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

    /// Use the current library response, independent of a preference for the next launch.
    public var macReaderOnly: Bool {
        requiresMacReader || state.macReaderOnly == true || state.identityQueue?.macReaderOnly == true
    }

    public func hasUnsavedPairReview(for cardID: String) -> Bool {
        unsavedPairReviews[cardID] != nil
    }

    /// When a guided step is held on a pair check, preserve the specific conflict from the session
    /// message (or saved read warning) alongside the generic hold banner, without showing ready-phase
    /// capture advice while blocked.
    public static func guidedBlockedDetail(for item: RescanSession.Request, scan: Card? = nil, banner: String) -> String? {
        guard item.phase != .ready else { return nil }
        let message = FeederReview.displayAdvice(item.message).trimmingCharacters(in: .whitespacesAndNewlines)
        let warning = scan?.readWarning?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        var parts = [String]()
        if !message.isEmpty && message != banner {
            parts.append(message)
        }
        if !warning.isEmpty && warning != banner && !parts.contains(where: { $0.contains(warning) }) {
            parts.append(warning)
        }
        return parts.isEmpty ? nil : parts.joined(separator: " ")
    }

    func externalServiceAllowed() -> Bool {
        if macReaderOnly {
            showToast("Mac reader only is on. Use Identify cards to read saved pairs and the local guide for prices.")
            return false
        }
        return true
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
                reviewed: progress.done - progress.identified - progress.skipped,
                deviceName: deviceReaderName
            )
        }
        if !isWorkLaneBusy, deviceReadingCardIds.isEmpty, !unsavedPairReviews.isEmpty {
            let ids = unsavedPairReviews.keys.sorted()
            return ActivityRow(
                lane: .work, tone: .warn, systemImage: "exclamationmark.triangle",
                title: "Pair review not saved for \(Activity.cards(ids.count))",
                detail: "Check both scans for \(ids[0]) before grading.",
                log: ids.count > 1 ? ids : [], signature: "pair-review \(ids[0])"
            )
        }
        var waiting = queue(at: now)
        if waiting == nil, unreadCount > 0 {
            // a server that does not say how its cards stand: the unread ones wait for a button
            waiting = QueueStatus(state: .queued, waiting: QueueWaiting(read: unreadCount), cards: unreadCount)
        }
        return Activity.labelAndScoreRow(
            job: jobs.work,
            // Preserve actual jobs and warnings. A mixed-service queue would
            // invite a model retry that this session cannot dispatch.
            queue: macReaderOnly || (!includePaused && waiting?.state == .paused) ? nil : waiting,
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
        case "grade":
            let holds = linkedHolds
            return cards.filter { $0.canBatchAIGrade && !$0.pendingMatch && !holds.decisionHeld($0.id) && !$0.hasAIGrade }.count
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

    private func take(_ lanes: LaneJobs, queue next: QueueStatus?, hasLanes lanesKnown: Bool, fromPoll: Bool = false) {
        jobs = lanes
        finishRescan(lanes.scan)
        queue = next
        queueAskedAt = Date()
        hasLanes = lanesKnown
        if !isAnyJobRunning {
            pollDisconnected = false
        }
        syncDirectedMacReads(with: lanes.work)
        pruneDirectedMacReads()
        let urgent = !fromPoll && pollPause.map { pause in
            scheduledPollPause.map { pause < $0 } ?? false
        } == true
        watchJobs(now: urgent)
    }

    /// How long until the server is asked for its jobs again (seconds); `nil` when there is
    /// nothing to watch. A running job is followed every second; cards that wait, every few
    /// seconds; and a server with lanes is looked at now and then all the same, for what was
    /// started elsewhere (the web page, another device) or by the server itself.
    var pollPause: Double? {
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
        scheduledPollPause = pollPause
        pollTask = Task { [weak self] in
            while !Task.isCancelled {
                guard let pause = self?.pollPause else { break }
                self?.scheduledPollPause = pause
                try? await Task.sleep(for: .seconds(pause))
                if let self, self.pollGeneration == generation {
                    self.scheduledPollPause = nil
                }
                if Task.isCancelled { return }
                await self?.lookAtJobs(fromPoll: true)
            }
            if let self, self.pollGeneration == generation {
                self.pollTask = nil
                self.scheduledPollPause = nil
            }
        }
    }

    /// One look at the jobs: a few lines from the server, not the cards. The cards are fetched
    /// when a job has ended, and every few looks while one runs, so that they fill in as they are read.
    private func lookAtJobs(fromPoll: Bool = false) async {
        guard let client else { return }
        let before = jobs
        let source = collectionSource
        let generation = pollGeneration
        do {
            let snapshot = try await client.fetchJobs()
            let legacy = snapshot == nil ? try await client.fetchJob() : nil
            guard source == collectionSource, generation == pollGeneration, !Task.isCancelled else { return }
            take(snapshot?.jobs ?? Self.lanes(ofOlder: legacy), queue: snapshot?.queue, hasLanes: snapshot != nil,
                 fromPoll: fromPoll)
            pollErrors = 0
            pollDisconnected = false
            pollTicks += 1
            let ended = JobLane.allCases.contains { lane in
                guard let job = jobs[lane], !job.isRunning else { return before[lane]?.isRunning == true }
                // it ended since the last look, or ran from start to end between two looks
                return before[lane]?.isRunning == true || before[lane]?.sameRun(as: job) != true
            }
            let changed = (jobs.revision != nil && jobs.revision != state.jobs?.revision)
                || jobs.feederRevision != state.jobs?.feederRevision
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
    public func cancelJob(in lane: JobLane, matching selected: JobStatus? = nil, signature: String? = nil) async {
        guard let client, let displayed = jobs[lane], displayed.isRunning,
              selected.map({ displayed.sameRun(as: $0) }) ?? true,
              signature == nil || signature == displayed.activitySignature else { return }
        do {
            if lane == .work, displayed.kind == "identities" {
                try await stopIdentityRead(displayed, source: collectionSource)
                return
            }
            let stopping = try await client.cancelJob(lane: lane, displayed: displayed)
            guard isCurrent(client), jobs[lane]?.sameRun(as: displayed) == true,
                  jobs[lane]?.isRunning == true, stopping.sameRun(as: displayed) else { return }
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
            scannerReceipts = info.feederReceipts
            // Blank or padded device names can be trimmed into an automatic selection by a server.
            scanners = res.installed ? res.scanners.filter {
                !$0.device.isEmpty && $0.device == $0.device.trimmingCharacters(in: .whitespacesAndNewlines)
                    && $0.device.rangeOfCharacter(from: .controlCharacters) == nil
            } : []
            scannersLoaded = true
            ff680wPilotAvailable = info.ff680wPilot && !pilotScanners.isEmpty
            // Other Epson models use epsonds too. Never pick a pilot address or
            // silently fall back to Standard when a refresh loses pilot support.
            let candidates = scanners.filter { selectedDevice.isEmpty ? $0.preferred : $0.device == selectedDevice }
            if ff680wPilotAvailable, !candidates.isEmpty, candidates.allSatisfy(\.isFastFoto680) {
                defaultFeederProfile = .ff680w
            }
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
            scannerReceipts = false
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
        guard needsFeederCheck, !isCheckingFeeder, restoringScanID == nil, connectionStatus.isOnline, let client else { return }
        let before = jobs
        isCheckingFeeder = true
        feederCheckComplete = false
        defer { if isCurrent(client) { isCheckingFeeder = false } }
        do {
            let (snapshot, saved) = try await client.fetchFeederStatus(scannerKey: scannerKey)
            guard isCurrent(client), needsFeederCheck, connectionStatus.isOnline,
                  jobs.sameFeeder(as: before) || jobs.sameFeeder(as: snapshot.jobs) else { return }
            take(snapshot.jobs, queue: snapshot.queue, hasLanes: true)
            pollErrors = 0
            pollDisconnected = false
            state.failedScans = saved
            feederCheckComplete = !isScanLaneBusy && (!scannerReceipts || jobs.feederRevision != nil)
                && jobs.feederRevision?.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty != true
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

    public func rescanBlockReason(for card: Card) -> String? {
        let current = self.card(withId: card.cardId)
        if positionConflictIssue(for: card) != nil {
            return "Review feeder positions in Rescan Center before preparing a rescan."
        }
        if let issue = sharedImageIssue(for: card) {
            return issue
        }
        if hasVerifyHold(for: card) || copyReadIssue(for: card.id, card: card) != nil {
            return "Check the scan pair before preparing a rescan."
        }
        if card.isProtected || current?.isProtected == true {
            return "Grading rescans require loose-card images."
        }
        if activeGradingConflictIssue(for: card) != nil
            || linkedMembers(for: card.id, card: card).contains(where: { $0.gradingStatus?.isEmpty == false }) {
            return "Submitted or graded cards can’t have a grading rescan."
        }
        if let current {
            if current.batch != card.batch || current.scannedAt != card.scannedAt
                || current.cardCode != card.cardCode || current.editVersion != card.editVersion
                || CardLogic.isRescan(current) {
                return "Check the card again before rescanning."
            }
        } else if lastSyncedAt != nil {
            return "Check the card again before rescanning."
        }
        if CardLogic.isRescan(card) {
            return "Choose the original card to prepare a rescan."
        }
        return CardLogic.boxNameError(card.batch)
    }

    public func canPrepareRescan(_ card: Card) -> Bool {
        rescanBlockReason(for: card) == nil
    }

    /// Prepare the next capture without touching hardware or changing the usual scan resolution.
    public func prepareRescan(for card: Card, step: String? = nil) {
        if let reason = rescanBlockReason(for: card) {
            showToast(reason)
            return
        }
        scanBatch = card.batch
        preparedRescan = (UUID(), RescanTarget(card, library: state.library, step: step),
                          preparedRescan?.previousSingleSided ?? scanSingleSided, nil)
        scanSingleSided = false
        scanSecondLook = true
        selectedTab = .scan
    }

    /// Never propose the feeder for a known protected, set-aside or valuable copy. A missing
    /// price is not evidence that the card is inexpensive, so the operator must still confirm.
    public func requiresNonFeederCapture(_ card: Card) -> Bool {
        if let current = state.rescanSession?.current, current.cardID == card.cardId,
           current.feederAllowed != true { return true }
        if reviewActionIssue(for: card) != nil { return true }
        let threshold = state.settings.keepValue > 0 ? state.settings.keepValue : LibrarySettings.defaults.keepValue
        return linkedMembers(for: card.id, card: card).contains { member in
            if member.feederHold?.isEmpty == false || member.hasUnconfirmedPrice || member.automaticGradingPaused
                || member.hasSharedImage || member.hasGradingConflict || member.gradingStatus?.isEmpty == false
                || !member.setAside.isEmpty || member.keptApart == "yes" || member.worthGrading
                || CardLogic.triageStatus(of: member) == .submit { return true }
            return [member.value, member.worth, member.priceUngraded, member.priceDearest].compactMap(CardLogic.amount)
                .contains { $0 >= threshold }
        }
    }

    private func feederPass(_ purpose: FeederPurpose) -> FeederPass? {
        guard connectionStatus.isOnline, !isScanLaneBusy, !isPreparingFolder, !isLoadingScanners,
              !protectedFolder, !pollDisconnected, !needsFeederCheck, scannerAvailable,
              let destination = captureDestination, let client else { return nil }
        let target: RescanTarget?
        let batch: String
        let closer = purpose == .closerLook ? closerLookCards : []
        switch purpose {
        case .stack, .closerLook:
            if purpose == .closerLook {
                guard preparedTarget == nil, !closer.isEmpty,
                      !closer.contains(where: requiresNonFeederCapture) else { return nil }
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
            guard let card = card(withId: target.cardID), !CardLogic.isRescan(card), !requiresNonFeederCapture(card),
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
        let revision = secondLook ? state.jobs?.revision : nil
        if secondLook {
            guard let revision, !revision.isEmpty,
                  jobs.revision == nil || jobs.revision == revision else { return nil }
        }
        let count = secondLook ? 1 : pilotCards
        if pilot {
            guard state.scanner, scannersLoaded, ff680wPilotAvailable,
                  pilotScanners.contains(where: { $0.device == pilotDevice }),
                  FeederProfile.pilotCounts.contains(count) else { return nil }
        }
        guard let device = pilot ? pilotDevice : standardScanner?.device else { return nil }
        return FeederPass(purpose: purpose, profile: feederProfile, connection: client.instanceID, generation: feederGeneration,
                          destination: destination, scannerKey: scannerKey, scannerReceipts: scannerReceipts,
                          lastScan: jobs.scan, feederRevision: jobs.feederRevision ?? state.jobs?.feederRevision,
                          savedScans: state.failedScans, setAsideScans: state.setAsideScans,
                          batch: batch, device: device,
                          resolution: pilot || directed ? Self.closerLookResolution : scanResolution,
                          fullArea: !pilot && scanFullArea, flip: scanFlip,
                          singleSided: !pilot && !directed && scanSingleSided,
                          secondLook: secondLook, target: target, rescanRevision: revision,
                          closerLookTargets: closer.map { RescanTarget($0, library: state.library) },
                          preparationID: purpose == .stack ? preparedRescan?.id : nil,
                          pilotCards: pilot ? count : nil)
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
            profile: pass.profile, batch: pass.batch, resolution: pass.resolution, device: pass.device,
            fullArea: pass.fullArea, flip: pass.flip, singleSided: pass.singleSided,
            secondLook: pass.secondLook, target: pass.target, requestID: UUID(), pilotCards: pass.pilotCards,
            scannerKey: pass.scannerKey, requireReceipts: pass.scannerReceipts, lastScan: pass.lastScan,
            feederRevision: pass.feederRevision, rescanRevision: pass.rescanRevision,
            closerIDs: pass.closerLookTargets.map(\.cardID)
        ) {
            // A capability check may have suspended while the operator or another device moved on.
            guard pass == self.feederPass(purpose) else { throw changed }
            try Task.checkCancellation()
            self.feederCheckComplete = false
            self.pendingFeederChecks.insert(source)
        }
        guard isCurrent(client) else { throw CancellationError() }
        guard job.number > (pass.lastScan?.number ?? 0), job.requestID != nil || !job.startedAt.isEmpty,
              connectionStatus.isOnline, !pollDisconnected, feederGeneration == pass.generation else {
            throw APIError.feederStatusUnknown(nil)
        }
        if jobs.scan != pass.lastScan {
            // A concurrent status refresh can already have a newer or even a completed job.
            guard let current = jobs.scan, current.matchesScan(job) else {
                throw APIError.feederStatusUnknown(nil)
            }
            if current.isDone || current.isFailed || job.isRunning { job = current }
        }
        if purpose == .stack, pass.preparationID == preparedRescan?.id {
            submittedScan(job, secondLook: pass.secondLook, target: pass.target)
        } else { started(job, in: .scan) }
        // The running job now keeps the durable check alive until its own terminal reply.
        pendingFeederChecks.remove(source)
    }

    /// The one scan in the session does not change the next stack's resolution or box.
    public func scanSessionCard(_ card: Card, step: String, confirmed review: FeederReview? = nil) async throws {
        let target = RescanTarget(card, library: state.library, step: step)
        try await submitFeeder(review, for: .guided(target))
    }

    /// Stop acknowledges a request. Only a jobs poll should update the card count or finish a read.
    public func stopIdentityRead(_ displayed: JobStatus, source: String) async throws {
        guard source == collectionSource, let client, let current = jobs.work,
              displayed.kind == "identities", displayed.lane == "work", current.isRunning, current.cancellable,
              current.sameRun(as: displayed) else { return }
        do {
            let receipt = try await client.cancelJob(lane: .work, displayed: displayed)
            guard receipt.sameRun(as: displayed) else {
                throw APIError.decodeError("Different job.")
            }
        } catch {
            guard isCurrent(client), jobs.work?.sameRun(as: displayed) == true, jobs.work?.isRunning == true else { return }
            throw APIError.networkError("Couldn’t confirm Stop. Check Jobs.")
        }
    }

    private var macReadSnapshotIsCurrent: Bool {
        if pendingMacResult?.source == collectionSource { return false }
        // A terminal poll can arrive before the snapshot carrying the saved results.
        guard let last = jobs.work, last.kind == "identities", !last.isRunning else { return true }
        let saved = state.jobs?.work ?? state.job
        return saved?.sameRun(as: last) == true && saved?.state == last.state
    }

    public func hasUncertainMacRescanRead(scanID: String, originalID: String) -> Bool {
        let target = DirectedMacReadTarget(source: collectionSource, scanID: scanID, originalID: originalID)
        if let entry = directedMacReads[target], entry.uncertain || entry.superseded {
            return true
        }
        return directedMacReads.values.contains {
            $0.target.source == collectionSource && $0.target.scanID == scanID && ($0.uncertain || $0.superseded)
        }
    }

    // Unknown results stay with their own library, scan and comparison original.
    // A device retry can still deliver a previously unsaved disagreement, never a weaker identity.
    func macReadPending(for id: String) -> Bool {
        readingSavedIdentities || !macReadSnapshotIsCurrent || directedMacReads.values.contains {
            $0.target.source == collectionSource
                && ($0.target.scanID == id || $0.target.originalID == id)
                && ($0.uncertain || $0.superseded || $0.job?.isRunning == true)
        }
    }

    public func pendingReadIssue(for id: String) -> String? {
        if hasUnsavedPairReview(for: id) {
            return "Pair review not saved for \(id). Refresh and check both scans before continuing."
        }
        if macReadPending(for: id) {
            return "Check Jobs and refresh before confirming \(id)."
        }
        if deviceReadingCardIds.contains(id) {
            return "Wait for the on-device read of \(id) to finish."
        }
        return nil
    }

    /// Reads and decisions concern the same physical copy. An unresolved reading on
    /// a linked pass also holds its owner. A look-alike alone never links two copies.
    func copyReadIssue(for id: String, card: Card? = nil, excludingSelf: Bool = false) -> String? {
        if !excludingSelf, let issue = pendingReadIssue(for: id) { return issue }
        for member in linkedMembers(for: id, card: card) where member.cardId != id {
            if let issue = pendingReadIssue(for: member.cardId) { return issue }
        }
        return nil
    }

    func reviewActionIssue(for card: Card) -> String? {
        decisionHoldReason(for: card) ?? copyReadIssue(for: card.id, card: card)
    }

    private static func directedReadSummary(for job: JobStatus, scanID: String) -> (message: String, detail: String) {
        let message = job.message.trimmingCharacters(in: .whitespacesAndNewlines)
        let problem = job.problem.trimmingCharacters(in: .whitespacesAndNewlines)
        let prefix = scanID + " · "
        let logNote = (job.isFailed || job.finishedWithProblem)
            ? (job.log.last(where: { $0.hasPrefix(prefix) })?.trimmingCharacters(in: .whitespacesAndNewlines) ?? "")
            : ""
        let summary: String
        if job.isFailed {
            if message.isEmpty && problem.isEmpty {
                summary = "The Mac read failed. Check Jobs."
            } else if !message.isEmpty && !problem.isEmpty && !message.contains(problem) {
                summary = "\(message) \(problem)"
            } else {
                summary = message.isEmpty ? problem : message
            }
        } else if job.finishedWithProblem {
            if message.isEmpty {
                summary = problem
            } else if message.contains(problem) {
                summary = message
            } else if problem.contains(message) {
                summary = problem
            } else {
                summary = "\(message) \(problem)"
            }
        } else if job.isDone && !job.cardIds.contains(scanID) {
            summary = message.isEmpty ? "No match saved. Check the rescan manually in Matches." : message
        } else {
            summary = message
        }
        let detail = !logNote.isEmpty && !summary.contains(logNote) ? logNote : ""
        return (summary, detail)
    }

    public func directedMacReadOutcome(scanID: String, originalID: String) -> DirectedMacReadOutcome? {
        let target = DirectedMacReadTarget(source: collectionSource, scanID: scanID, originalID: originalID)
        guard let entry = directedMacReads[target] else { return nil }
        return directedMacReadOutcome(for: entry, mismatchedOriginal: false)
    }

    /// Returns the directed Mac read outcome for `(scanID, originalID)`, or surfaces any active
    /// or unresolved blocking read for `scanID` on the current library source under its original
    /// `target` scope so a changed offer can never hide a lockout or admit an outdated terminal result.
    public func visibleDirectedMacReadOutcome(scanID: String, originalID: String?) -> DirectedMacReadOutcome? {
        let currentOriginal = originalID?.isEmpty == true ? nil : originalID
        let exact = currentOriginal.flatMap { directedMacReadOutcome(scanID: scanID, originalID: $0) }
        if let exact, exact.needsReconciliation || exact.kind == .running {
            return exact
        }
        let source = collectionSource
        let candidates = directedMacReads.values
            .filter { $0.target.source == source && $0.target.scanID == scanID && $0.target.originalID != currentOriginal }
            .sorted { lhs, rhs in
                let lhsRank = lhs.uncertain ? 0 : (lhs.superseded ? 1 : 2)
                let rhsRank = rhs.uncertain ? 0 : (rhs.superseded ? 1 : 2)
                if lhsRank != rhsRank { return lhsRank < rhsRank }
                return lhs.target.originalID < rhs.target.originalID
            }
        for entry in candidates {
            if let outcome = directedMacReadOutcome(for: entry, mismatchedOriginal: true) {
                return outcome
            }
        }
        return exact
    }

    private enum TerminalOutcomeCheck {
        case keep
        case settleReview(TrackedMacRescanRead.Review)
        case stale
    }

    private func directedReadMedia(_ card: Card) -> TrackedMacRescanRead.Media {
        .init(card, cacheVersion: imageVersions[card.cardId] ?? 0)
    }

    private static func workJobsAgree(_ polled: JobStatus?, _ current: JobStatus?) -> Bool {
        if let polled {
            return current?.sameRun(as: polled) == true && current?.state == polled.state
        }
        return current == nil
    }

    private func offerVersionConflicts(for entry: TrackedMacRescanRead, expectingNoOffer: Bool) -> Bool {
        guard let offers = state.rescanCenter?.filter({ $0.cardID == entry.target.scanID && $0.kind == .match }) else {
            return false
        }
        for offer in offers where offer.targetID == entry.target.originalID {
            if let liveVersion = offer.localReadVersion,
               expectingNoOffer || liveVersion != entry.version {
                return true
            }
        }
        return false
    }

    private func isProvenRemovedCard(_ cardID: String) -> Bool {
        guard state.rescanCenter != nil, state.identityQueue != nil, state.home != nil,
              let totals = state.totals, totals.cards >= 0 else {
            return false
        }
        let kept = keptCards
        let uniqueKept = Set(kept.map(\.cardId))
        guard uniqueKept.count == kept.count, totals.cards == uniqueKept.count else {
            return false
        }
        if state.cards.contains(where: { $0.cardId == cardID }) { return false }
        if state.rescanCenter?.contains(where: { $0.cardID == cardID || $0.targetID == cardID }) == true { return false }
        if state.rescanSession?.current?.scanID == cardID || state.rescanSession?.current?.cardID == cardID { return false }
        if state.identityQueue?.items.contains(where: { $0.id == cardID }) == true { return false }
        if state.home?.inbox?.items.contains(where: { $0.id == cardID || $0.targetID == cardID }) == true { return false }
        if state.home?.cleanup?.current?.cardID == cardID || state.home?.cleanup?.current?.scan.cardID == cardID {
            return false
        }
        if state.scanRepairs?.contains(where: { $0.id == cardID }) == true { return false }
        return true
    }

    private func canReconcileRemovedScan(_ entry: TrackedMacRescanRead) -> Bool {
        guard connectionStatus.isOnline, !pollDisconnected, macReadSnapshotIsCurrent,
              jobs.work?.isRunning != true,
              let previous = entry.polledTerminalSnapshot, previous < snapshotGeneration,
              isProvenRemovedCard(entry.target.scanID) else {
            return false
        }
        let savedWork = state.jobs?.work ?? state.job
        return savedWork?.isRunning != true
            && Self.workJobsAgree(entry.polledTerminalWork, savedWork)
            && Self.workJobsAgree(entry.polledTerminalWork, jobs.work)
    }

    private func terminalOutcomeState(
        for entry: TrackedMacRescanRead,
        scan: Card,
        original: Card
    ) -> TerminalOutcomeCheck {
        let stamps = entry.version.split(separator: ".", omittingEmptySubsequences: false)
        guard let job = entry.job, !job.isRunning, !entry.uncertain, !entry.superseded,
              stamps.count == 4, stamps.allSatisfy({ !$0.isEmpty }),
              scan.pendingMatch, scan.duplicate.isEmpty, scan.readBy != "hand",
              original.editVersion == String(stamps[2]),
              entry.scanMedia == directedReadMedia(scan),
              entry.originalMedia == directedReadMedia(original) else { return .stale }
        let scanEdit = String(stamps[0])
        let warning = scan.readWarning?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        let wroteScan = !job.isFailed && job.cardIds.contains(entry.target.scanID)
        if !wroteScan {
            guard scan.secondLook == "yes", scan.cardCode.isEmpty, scan.readBy.isEmpty, warning.isEmpty,
                  scan.editVersion == scanEdit,
                  !offerVersionConflicts(for: entry, expectingNoOffer: false) else {
                return .stale
            }
            return .keep
        }
        guard macReadSnapshotIsCurrent else { return .keep }
        if !scan.cardCode.isEmpty && warning.isEmpty {
            return .stale
        }
        let review = TrackedMacRescanRead.Review(
            editVersion: scan.editVersion, warning: warning, readBy: scan.readBy, secondLook: scan.secondLook
        )
        let consumed = scan.editVersion != scanEdit
        guard !offerVersionConflicts(for: entry, expectingNoOffer: consumed) else { return .stale }
        if let saved = entry.review { return saved == review ? .keep : .stale }
        // A real review can change the scan version and retire the waiting offer. Accept
        // that transition only once. Future refreshes must match the saved review exactly.
        if consumed && (scan.editVersion?.isEmpty != false || scan.secondLook != "review" || scan.readBy.isEmpty) {
            return .stale
        }
        return .settleReview(review)
    }

    private func directedMacReadOutcome(for entry: TrackedMacRescanRead, mismatchedOriginal: Bool) -> DirectedMacReadOutcome? {
        let target = entry.target
        guard target.source == collectionSource else { return nil }
        let scan = card(withId: target.scanID)
        if let scan, !scan.pendingMatch || !scan.duplicate.isEmpty || scan.readBy == "hand" {
            return nil
        }
        let scope = target.originalID
        if entry.uncertain {
            let message = mismatchedOriginal
                ? "Couldn’t confirm an earlier Mac read for \(target.scanID) against \(scope). Check Jobs and refresh before trying again."
                : "Couldn’t confirm the Mac read. Check Jobs and refresh before trying again."
            return DirectedMacReadOutcome(target: target, kind: .uncertain, message: message)
        }
        if entry.superseded {
            let message = mismatchedOriginal
                ? "An earlier Mac read for \(target.scanID) against \(scope) is no longer the current job. Check Jobs and refresh."
                : "The Mac read is no longer the current job. Check Jobs and refresh."
            return DirectedMacReadOutcome(target: target, kind: .superseded, message: message)
        }
        guard let job = entry.job else { return nil }
        if job.isRunning {
            let text: String
            if mismatchedOriginal {
                text = job.latestLogLine.isEmpty
                    ? "An earlier Mac read for \(target.scanID) against \(scope) is still running. Check Jobs before confirming the copy."
                    : "\(job.latestLogLine) (started against \(scope))"
            } else {
                text = job.latestLogLine.isEmpty
                    ? "Reading saved images on this Mac. Check Jobs before confirming the copy."
                    : job.latestLogLine
            }
            return DirectedMacReadOutcome(target: target, kind: .running, message: text, job: job)
        }
        if mismatchedOriginal {
            // Never admit an outdated terminal outcome (failed, problem, manual, review)
            // from another original as a result for the current offer.
            if job.isDone && job.cardIds.contains(target.scanID) && !macReadSnapshotIsCurrent {
                return DirectedMacReadOutcome(
                    target: target,
                    kind: .running,
                    message: "Refreshing saved scans from earlier read against \(scope)…",
                    job: job
                )
            }
            return nil
        }
        if job.isDone && !job.finishedWithProblem && job.cardIds.contains(target.scanID) && !macReadSnapshotIsCurrent {
            return DirectedMacReadOutcome(target: target, kind: .running, message: "Refreshing saved scans…", job: job)
        }
        guard let scan, let original = card(withId: target.originalID) else { return nil }
        if case .stale = terminalOutcomeState(for: entry, scan: scan, original: original) {
            return nil
        }
        if job.isFailed {
            let parts = Self.directedReadSummary(for: job, scanID: target.scanID)
            return DirectedMacReadOutcome(target: target, kind: .failed, message: parts.message, detail: parts.detail, job: job)
        }
        if job.finishedWithProblem {
            let parts = Self.directedReadSummary(for: job, scanID: target.scanID)
            return DirectedMacReadOutcome(target: target, kind: .problem, message: parts.message, detail: parts.detail, job: job)
        }
        if job.isDone {
            if !job.cardIds.contains(target.scanID) {
                let parts = Self.directedReadSummary(for: job, scanID: target.scanID)
                return DirectedMacReadOutcome(target: target, kind: .manual, message: parts.message, detail: parts.detail, job: job)
            }
            if scan.cardCode.isEmpty || scan.readWarning?.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty == false {
                let text = job.message.trimmingCharacters(in: .whitespacesAndNewlines)
                return DirectedMacReadOutcome(
                    target: target,
                    kind: .review,
                    message: text.isEmpty ? "Check the rescan in Matches. The reading needs review and no copy was linked." : text,
                    job: job
                )
            }
        }
        return nil
    }

    func syncDirectedMacReads(with workJob: JobStatus?) {
        guard !directedMacReads.isEmpty else { return }
        let source = collectionSource
        for (target, var entry) in directedMacReads {
            guard target.source == source else {
                directedMacReads.removeValue(forKey: target)
                continue
            }
            if let tracked = entry.job, tracked.isRunning {
                if let workJob, workJob.sameRun(as: tracked) {
                    if workJob != tracked {
                        entry.job = workJob
                        directedMacReads[target] = entry
                    }
                } else {
                    entry.job = nil
                    entry.superseded = true
                    if workJob?.isRunning != true && !pollDisconnected && connectionStatus.isOnline {
                        entry.polledTerminalSnapshot = snapshotGeneration
                        entry.polledTerminalWork = workJob
                    } else {
                        entry.polledTerminalSnapshot = nil
                        entry.polledTerminalWork = nil
                    }
                    directedMacReads[target] = entry
                }
                continue
            }
            guard entry.uncertain || entry.superseded else { continue }
            if workJob?.isRunning == true || pollDisconnected || !connectionStatus.isOnline {
                if entry.polledTerminalSnapshot != nil || entry.polledTerminalWork != nil {
                    entry.polledTerminalSnapshot = nil
                    entry.polledTerminalWork = nil
                    directedMacReads[target] = entry
                }
            } else if entry.polledTerminalSnapshot == nil || !Self.workJobsAgree(entry.polledTerminalWork, workJob) {
                entry.polledTerminalSnapshot = snapshotGeneration
                entry.polledTerminalWork = workJob
                directedMacReads[target] = entry
            }
        }
    }

    func pruneDirectedMacReads() {
        guard !directedMacReads.isEmpty else { return }
        let source = collectionSource
        let byID = Dictionary(state.cards.map { ($0.id, $0) }, uniquingKeysWith: { first, _ in first })
        for (target, var entry) in directedMacReads {
            guard target.source == source else {
                directedMacReads.removeValue(forKey: target)
                continue
            }
            guard let scan = byID[target.scanID] else {
                if entry.uncertain || entry.superseded {
                    if canReconcileRemovedScan(entry) {
                        directedMacReads.removeValue(forKey: target)
                    }
                    continue
                }
                guard let job = entry.job, !job.isRunning else { continue }
                let wroteScan = !job.isFailed && job.cardIds.contains(target.scanID)
                if wroteScan && !macReadSnapshotIsCurrent { continue }
                if macReadSnapshotIsCurrent && isProvenRemovedCard(target.scanID) {
                    directedMacReads.removeValue(forKey: target)
                }
                continue
            }
            guard scan.pendingMatch, scan.duplicate.isEmpty, scan.readBy != "hand" else {
                directedMacReads.removeValue(forKey: target)
                continue
            }
            if entry.uncertain || entry.superseded {
                // Keep uncertain/superseded held while the scan is still an unread waiting rescan.
                // If the scan itself already advanced to review/identified on the server,
                // macRescanRead is ineligible anyway and the card's saved state takes over.
                if scan.secondLook != "yes" || !scan.cardCode.isEmpty || !scan.readBy.isEmpty
                    || scan.readWarning?.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty == false {
                    directedMacReads.removeValue(forKey: target)
                }
                continue
            }
            guard let job = entry.job, !job.isRunning else { continue }
            let wroteScan = !job.isFailed && job.cardIds.contains(target.scanID)
            if wroteScan && !macReadSnapshotIsCurrent { continue }
            guard let original = byID[target.originalID] else {
                if macReadSnapshotIsCurrent && isProvenRemovedCard(target.originalID) {
                    directedMacReads.removeValue(forKey: target)
                }
                continue
            }
            switch terminalOutcomeState(for: entry, scan: scan, original: original) {
            case .keep:
                break
            case .settleReview(let review):
                entry.review = review
                directedMacReads[target] = entry
            case .stale:
                directedMacReads.removeValue(forKey: target)
            }
        }
    }

    /// Reconcile an uncertain or superseded directed Mac rescan read directly against `/api/jobs`
    /// and `/api/state` using its exact original target scope. Retry remains blocked until both
    /// succeed and no active job is running; never retargets across sources or originals.
    @discardableResult
    public func reconcileMacRescanRead(target: DirectedMacReadTarget) async -> Bool {
        guard target.source == collectionSource else { return false }
        guard let entry = directedMacReads[target], entry.uncertain || entry.superseded else {
            return !hasUncertainMacRescanRead(scanID: target.scanID, originalID: target.originalID)
        }
        guard let client else {
            showToast("Offline — connect to the server to check Jobs.")
            return false
        }
        let source = target.source
        let polledWork: JobStatus?
        do {
            let snapshot = try await client.fetchJobs()
            let legacy = snapshot == nil ? try await client.fetchJob() : nil
            guard isCurrent(client), source == collectionSource, !Task.isCancelled else { return false }
            let lanes = snapshot?.jobs ?? Self.lanes(ofOlder: legacy)
            polledWork = lanes.work
            take(lanes, queue: snapshot?.queue, hasLanes: snapshot != nil)
            pollErrors = 0
            pollDisconnected = false
        } catch {
            guard isCurrent(client), source == collectionSource else { return false }
            if case APIError.httpError(409, _) = error { await refresh() }
            showToast("Couldn’t check Jobs. Reconnect and refresh before trying again.")
            return false
        }
        let previous = snapshotGeneration
        let request = refreshGeneration + 1
        await refresh()
        guard isCurrent(client), source == collectionSource, !Task.isCancelled, connectionStatus.isOnline,
              refreshGeneration == request, snapshotGeneration != previous, !pollDisconnected,
              macReadSnapshotIsCurrent, polledWork?.isRunning != true, jobs.work?.isRunning != true else {
            return false
        }
        // A lost receipt cannot be recovered by guessing from job kind, order or card IDs.
        // Two consistent observations can release the retry hold, never transfer control.
        guard Self.workJobsAgree(polledWork, jobs.work) else { return false }
        guard let current = directedMacReads[target] else {
            return !hasUncertainMacRescanRead(scanID: target.scanID, originalID: target.originalID)
        }
        guard current.attempt == entry.attempt, current.uncertain || current.superseded else { return false }
        directedMacReads.removeValue(forKey: target)
        return true
    }

    @discardableResult
    public func reconcileMacRescanRead(scanID: String, originalID: String) async -> Bool {
        await reconcileMacRescanRead(
            target: DirectedMacReadTarget(source: collectionSource, scanID: scanID, originalID: originalID)
        )
    }

    /// Guard pending match resolution (both linking and keeping separate) against unsaved pair
    /// reviews, active or unresolved Mac reads, stale snapshots and on-device reads before dispatch.
    public func resolveRescan(_ scan: Card, approval: CopyReview.Approval? = nil,
                              using client: APIClient) async throws -> MatchResult {
        guard isCurrent(client), !Task.isCancelled else { throw CancellationError() }
        guard connectionStatus.isOnline else {
            throw APIError.networkError("Reconnect to the library before saving.")
        }
        if let issue = positionConflictIssue(for: scan) ?? pendingReadIssue(for: scan.id) {
            throw APIError.httpError(409, issue)
        }
        guard card(withId: scan.id) == scan, scan.pendingMatch, scan.duplicate.isEmpty else {
            throw APIError.httpError(409, "Refresh the current match before saving.")
        }
        if let approval {
            guard approval.review.scan == scan else {
                throw APIError.httpError(409, "Check the current match again before saving.")
            }
            try checkCopyReview(approval.review, using: client)
        }
        let source = collectionSource
        let result = try await client.resolveRescan(scan, original: approval?.review.earlier, approval: approval)
        guard isCurrent(client), source == collectionSource, !Task.isCancelled else {
            throw CancellationError()
        }
        return result
    }

    /// A pending rescan lives outside the unread queue. Only the offered position
    /// goes to the reader. The original remains a comparison for the operator.
    public func macRescanRead(scanID: String, originalID: String, guided: Bool = false) -> MacIdentityRead? {
        guard canRunTools, !changingServerWouldInterruptCapture, !pollDisconnected, macReadSnapshotIsCurrent,
              !hasUncertainMacRescanRead(scanID: scanID, originalID: originalID),
              state.identityQueue?.localReader == true, let client, let key = client.libraryKey,
              !key.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty, scanID != originalID,
              let matches = state.rescanCenter?.filter({ $0.cardID == scanID }), matches.count == 1,
              let offer = matches.first, offer.kind == .match, offer.targetID == originalID,
              let version = offer.localReadVersion,
              version.wholeMatch(of: /[a-f0-9]{64}(?:\.[a-f0-9]{64}){3}/) != nil else { return nil }
        let pair = state.cards.filter { $0.cardId == scanID || $0.cardId == originalID }
        guard pair.count == 2, let scan = pair.first(where: { $0.cardId == scanID }),
              let original = pair.first(where: { $0.cardId == originalID }),
              scan.secondLook == "yes", scan.rescanTargetID == originalID, scan.sameAs.isEmpty,
              scan.duplicate.isEmpty, scan.cardCode.isEmpty, scan.readBy.isEmpty,
              scan.readWarning?.isEmpty != false, scan.rescanBlocked?.isEmpty != false,
              !original.cardCode.isEmpty, !CardLogic.isRescan(original), !original.pendingMatch,
              pair.allSatisfy({ card in
                  !card.cardId.contains("..") && card.cardId.wholeMatch(of: /[A-Za-z0-9][A-Za-z0-9_.-]{0,127}/) != nil &&
                  !card.hasPositionConflict && !card.isProtected && !card.hasSharedImage &&
                  canDispatchReaderWork(cardID: card.cardId) &&
                  !card.frontFile.isEmpty && !card.backFile.isEmpty
              }), Set(pair.flatMap { [$0.frontFile, $0.backFile] }).count == 4 else { return nil }
        let stamps = version.split(separator: ".")
        guard scan.editVersion == String(stamps[0]), original.editVersion == String(stamps[2]) else { return nil }
        let session = state.rescanSession
        let inSession = session?.current?.scanID == scanID
        if guided || inSession {
            guard inSession, session?.current?.phase == .identify, session?.current?.cardID == originalID,
                  session?.step.isEmpty == false else { return nil }
        }
        return MacIdentityRead(clientID: client.instanceID, snapshot: snapshotGeneration, scope: "", batch: scan.batch,
                               targets: [.init(cardID: scanID, version: version)], more: false, single: true,
                               rescan: .init(originalID: originalID, step: inSession ? session?.step : nil))
    }

    /// The batch button covers unread cards in the selected box, independent of the review filter.
    /// A detail button can only select that one saved card and sends its own box.
    public func macIdentityRead(batch: String = "", item: IdentityItem? = nil) -> MacIdentityRead? {
        guard let queue = state.identityQueue, queue.localReader == true, item?.canReadLocal != false,
              let client, let key = client.libraryKey, !key.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty,
              canDispatchReaderWork(batch: batch, cardID: item?.id) else { return nil }
        guard macReadSnapshotIsCurrent else { return nil }
        let cards = state.cards
        let byID = Dictionary(grouping: cards.indices, by: { cards[$0].id })
        var seen = Set<String>()
        var targets = [MacIdentityRead.Target]()
        var box = batch
        var more = false
        for row in queue.items {
            if let item, item.id != row.id { continue }
            guard let matches = byID[row.id], let index = matches.first else { continue }
            guard matches.count == 1 else { return nil }
            let card = cards[index]
            guard batch.isEmpty || card.batch == batch else { continue }
            guard seen.insert(row.id).inserted else { return nil }
            guard row.canReadLocal == true, row.status == .waiting, row.canRead, !row.read, row.checkPair != true,
                  row.sharedImage != true, row.pageDispute != true,
                  !card.hasSharedImage, reviewActionIssue(for: card) == nil,
                  !row.version.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty,
                  !row.id.contains(".."), row.id.wholeMatch(of: /[A-Za-z0-9][A-Za-z0-9_.-]{0,127}/) != nil,
                  !card.hasPositionConflict, !CardLogic.isRescan(card), !card.isProtected,
                  card.cardCode.isEmpty, card.readBy.isEmpty, card.priceProduct != "entered by hand",
                  !card.frontFile.isEmpty, !card.backFile.isEmpty, card.frontFile != card.backFile else { continue }
            if let item {
                guard row.matchesDetail(item) else { return nil }
                box = card.batch
            }
            if targets.count == 500 { more = true; continue }
            targets.append(.init(cardID: row.id, version: row.version))
        }
        guard !targets.isEmpty else { return nil }
        return MacIdentityRead(clientID: client.instanceID, snapshot: snapshotGeneration, scope: batch, batch: box,
                               targets: targets, more: more, single: item != nil)
    }

    public func readOnMac(_ plan: MacIdentityRead, batch: String = "", item: IdentityItem? = nil) async throws {
        let current: MacIdentityRead?
        if let rescan = plan.rescan {
            current = batch.isEmpty && item == nil && plan.targets.count == 1
                ? macRescanRead(scanID: plan.targets[0].cardID, originalID: rescan.originalID, guided: rescan.step != nil)
                : nil
        } else {
            current = macIdentityRead(batch: batch, item: item)
        }
        guard canRunTools, !pollDisconnected, let client, plan == current else {
            throw APIError.httpError(409, plan.rescan == nil
                ? "Check Jobs and reload the selected box before reading on the Mac."
                : "Check Jobs and refresh Matches before reading this rescan on the Mac.")
        }
        let source = collectionSource
        let rescanTarget = plan.rescan.map {
            DirectedMacReadTarget(source: source, scanID: plan.targets[0].cardID, originalID: $0.originalID)
        }
        let scanMedia = rescanTarget.flatMap { card(withId: $0.scanID) }.map(directedReadMedia)
        let originalMedia = rescanTarget.flatMap { card(withId: $0.originalID) }.map(directedReadMedia)
        if let rescanTarget, directedMacReads[rescanTarget]?.uncertain != true,
           directedMacReads[rescanTarget]?.superseded != true {
            directedMacReads.removeValue(forKey: rescanTarget)
        }
        let before = jobs.work
        startingMacRead = true
        defer { if isCurrent(client) { startingMacRead = false } }
        do {
            var job = try await client.readOnMac(plan)
            guard isCurrent(client), collectionSource == source else { throw CancellationError() }
            if plan.rescan != nil && job.requestID == before?.requestID {
                throw APIError.decodeError("Old rescan read receipt.")
            }
            guard job.number != before?.number || (job.requestID != nil && job.requestID != before?.requestID) else {
                throw APIError.decodeError("Old job receipt.")
            }
            if jobs.work != before {
                // A poll may have already delivered progress or even the final result.
                guard let current = jobs.work, current.sameRun(as: job) else {
                    throw APIError.decodeError("Different job in progress.")
                }
                if current.isDone || current.isFailed || job.isRunning { job = current }
            }
            if let rescanTarget {
                directedMacReads[rescanTarget] = TrackedMacRescanRead(
                    target: rescanTarget,
                    version: plan.targets[0].version,
                    job: job,
                    uncertain: false,
                    superseded: false,
                    scanMedia: scanMedia,
                    originalMedia: originalMedia
                )
            }
            started(job, in: .work)
            // Supersede any state request that could still publish the old queue or hide Stop.
            if !job.isRunning || fetchingState { await refresh() }
        } catch {
            guard isCurrent(client), collectionSource == source else { throw CancellationError() }
            if error is CancellationError { throw error }
            let definiteClientRejection: Bool
            if case APIError.httpError(let code, _) = error, (400..<500).contains(code) {
                definiteClientRejection = true
            } else {
                definiteClientRejection = false
            }
            if let rescanTarget, !definiteClientRejection {
                // Bind an uncertain outcome to this exact target and source until Jobs reconciliation.
                directedMacReads[rescanTarget] = TrackedMacRescanRead(
                    target: rescanTarget,
                    version: plan.targets[0].version,
                    job: nil,
                    uncertain: true,
                    superseded: false,
                    scanMedia: scanMedia,
                    originalMedia: originalMedia
                )
            }
            // A missing receipt can still mean a running job. Only refresh, never resubmit.
            // If refresh finds an active job, take(...) restarts polling promptly instead of waiting 15s.
            await refresh()
            if case APIError.httpError(let code, let message) = error, (400..<500).contains(code) {
                if code == 401 {
                    throw APIError.httpError(code, plan.rescan == nil
                        ? "Sign in again and reload the list before reading."
                        : "Sign in again and refresh Matches before reading.")
                }
                if code == 404 {
                    throw APIError.httpError(code, plan.rescan == nil
                        ? "Update the library Mac and reload Identification."
                        : "Update the library Mac to read rescans on Mac, then refresh Matches. You can still enter details manually.")
                }
                throw APIError.httpError(code, message)
            }
            throw APIError.networkError(plan.rescan == nil
                ? "Couldn’t confirm the Mac read. Check Jobs and reload the list before trying again."
                : "Couldn’t confirm the Mac read. Check Jobs and refresh before trying again.")
        }
    }

    public func readMissingIdentities(batch: String = "", cardID: String? = nil) async throws {
        guard !macReaderOnly, state.identityQueue?.allowsExternalReader != false else {
            throw APIError.httpError(409, cardID == nil
                ? "The external reader is disabled. Reload Identification."
                : "The external reader is disabled for this session. Refresh and use a local reader or enter details manually.")
        }
        if let cardID, let issue = decisionHoldReason(for: cardID) ?? copyReadIssue(for: cardID) {
            throw APIError.httpError(409, issue)
        }
        guard canDispatchReaderWork(batch: batch, cardID: cardID) else {
            throw APIError.httpError(409, "Check Jobs and finish the pair review before starting the library reader.")
        }
        guard let client, connectionStatus.isOnline else { throw URLError(.notConnectedToInternet) }
        let job = try await client.readMissingIdentities(batch: batch, cardID: cardID)
        guard isCurrent(client) else { throw CancellationError() }
        started(job, in: .work)
    }

    /// Receiving a job number is not confirmation that the feeder picked up the card.
    func submittedScan(_ job: JobStatus, secondLook: Bool, target: RescanTarget?) {
        if secondLook && target == preparedTarget {
            if target != nil {
                preparedRescan?.job = job
                finishRescan(job)
            } else {
                scanSecondLook = false
            }
        }
        started(job, in: .scan)
    }

    private func finishRescan(_ job: JobStatus?) {
        guard let expected = preparedRescan?.job else { return }
        guard let job, job == expected || job.matchesScan(expected) else {
            // A different job cannot establish that this prepared copy was captured.
            preparedRescan?.job = nil
            return
        }
        if job.savedScan != nil || (job.state == "done" && job.step != "stopped") {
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

    public var folderDraft: CaptureDraft {
        var draft = captureDraft(secondLook: scanSecondLook)
        draft.batch = scanBatch
        draft.protectedCards = protectedFolder
        return draft
    }

    func validateFolder(_ draft: CaptureDraft, singleSided: Bool) throws {
        if let message = captureConflict(draft) ?? CardLogic.boxNameError(draft.batch) {
            throw APIError.httpError(412, message)
        }
        guard draft.protectedCards == protectedFolder,
              draft.target == nil || !singleSided,
              draft.guided || (scanBatch == draft.batch && scanSecondLook == draft.secondLook
                               && singleSided == scanSingleSided) else {
            throw APIError.httpError(412, "The folder settings changed. Check the box, sides and protection again.")
        }
    }

    /// The same draft follows a confirmed folder through local file reads, photo review
    /// or server preflight. A guided import never consumes the next stack's settings.
    @discardableResult
    public func startImportFolder(_ path: String, draft: CaptureDraft, singleSided: Bool,
                                  review: PhotoReviewer? = nil) async throws -> Bool {
        guard !isPreparingFolder, !isSubmittingFeeder, restoringScanID == nil else { return false }
        try validateFolder(draft, singleSided: singleSided)
        let batch = draft.batch.trimmingCharacters(in: .whitespacesAndNewlines)
        let folder = path.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !folder.isEmpty else { throw APIError.httpError(412, "Choose a folder of scans first") }
        if !draft.guided { importFolder = folder }
        isPreparingFolder = true
        defer { isPreparingFolder = false }
        let expandedPath = (folder as NSString).expandingTildeInPath
        var isDir: ObjCBool = false
        let local = isRemoteServer && FileManager.default.fileExists(atPath: expandedPath, isDirectory: &isDir) && isDir.boolValue
        let upload = draft.guided ? isRemoteServer || !connectionStatus.isOnline : local
        if draft.guided || upload {
            let cards = try await Task.detached(priority: .userInitiated) {
                try ScanFolder.read(URL(fileURLWithPath: expandedPath), singleSided: singleSided, forUpload: upload)
            }.value
            if draft.guided && (cards.count != 1 || cards.first?.back == nil) {
                throw APIError.httpError(412, "Choose a folder with the front and back of this card only.")
            }
            if upload {
                let kept = try await keepCapture(draft, cards: cards, singleSided: singleSided, review: review)
                if kept {
                    let notice = cards.contains(where: { $0.replacement == true }) ? " " + ScanFolder.copyNotice : ""
                    showToast("Queued \(Activity.cards(cards.count)) for \(batch)." + notice)
                }
                return kept
            }
            try validateFolder(draft, singleSided: singleSided)
        }
        guard let client, connectionStatus.isOnline else { throw URLError(.notConnectedToInternet) }
        let job = try await client.startImportFolder(
            batch: batch, folder: folder, singleSided: singleSided, secondLook: draft.secondLook,
            target: draft.target, protectedCards: draft.protectedCards, destination: draft.destination
        ) {
            guard self.isCurrent(client), self.connectionStatus.isOnline else { throw CancellationError() }
            try self.validateFolder(draft, singleSided: singleSided)
        }
        guard isCurrent(client) else { throw CancellationError() }
        if !draft.guided, draft.preparationID == preparedRescan?.id {
            submittedScan(job, secondLook: draft.secondLook, target: draft.target)
        } else { started(job, in: .scan) }
        return true
    }

    /// Both file actions address a load by name. Reject a stale row even if the remaining page count is unchanged.
    public func canUseSavedScan(_ failed: FailedScan) -> Bool {
        canTakeCardsIn && !isCheckingFeeder && !pollDisconnected && failed.canProcessFiles
            && state.failedScans.filter { $0.name == failed.name } == [failed]
    }

    public func retryFailedScan(_ failed: FailedScan, protectedCards: Bool = false) async {
        guard canUseSavedScan(failed) else {
            showToast(failed.transferWarning ?? "Check the current list of saved scans before processing.")
            return
        }
        guard failed.protectedCards != true || protectedCards else {
            showToast("Choose Protected to keep automatic grading paused for these saved images.")
            return
        }
        guard let client else { return }
        let source = collectionSource
        let batch = failed.batch.isEmpty ? scanBatch : failed.batch
        do {
            let started = try await client.retryFailedScan(
                name: failed.name, batch: batch, protectedCards: protectedCards, revision: failed.revision
            ) {
                guard self.isCurrent(client), self.collectionSource == source, self.canUseSavedScan(failed),
                      !failed.batch.isEmpty || batch == self.scanBatch else {
                    throw APIError.httpError(409, "The saved scans changed. Check the list again.")
                }
            }
            guard isCurrent(client) else { return }
            self.started(started, in: .scan)
        } catch {
            showError(error, from: client)
        }
    }

    public func deleteFailedScan(_ failed: FailedScan) async {
        guard canUseSavedScan(failed), !needsFeederCheck else {
            showToast(failed.transferWarning ?? "Check jobs and saved scans before setting files aside.")
            return
        }
        guard let client else { return }
        let source = collectionSource
        do {
            _ = try await client.deleteFailedScan(name: failed.name, revision: failed.revision) {
                guard self.isCurrent(client), self.collectionSource == source, self.canUseSavedScan(failed),
                      !self.needsFeederCheck else {
                    throw APIError.httpError(409, "The saved scans changed. Check the list again.")
                }
            }
            guard isCurrent(client) else { return }
            showToast("Saved pages moved to originals")
            await refresh()
        } catch {
            showError(error, from: client)
        }
    }

    public func canInspectSavedPilot(_ item: FailedScan) -> Bool {
        item.canCheckPositions && inspectingScanID == nil && canTakeCardsIn && !pollDisconnected
            && !isCheckingFeeder && !isLoadingScanners && !isUploadingCaptures
            && state.failedScans.filter { $0.name == item.name || $0.reviewLoadID == item.reviewLoadID } == [item]
    }

    /// Check files on explicit request. Never convert a report into an import, a job or a feeder acknowledgement.
    public func inspectSavedPilot(_ item: FailedScan, source: String) async -> SavedPilotInspection? {
        guard source == collectionSource, canInspectSavedPilot(item), let client else { return nil }
        let before = jobs
        let check = UUID()
        pilotSelection = (check, nil, source, client.instanceID)
        inspectingScanID = item.reviewLoadID
        do {
            let report = try await client.inspectSavedPilot(item)
            guard isCurrent(client), source == collectionSource else { return nil }
            inspectingScanID = nil
            guard !Task.isCancelled, canInspectSavedPilot(item), jobs.sameFeeder(as: before) else {
                showToast("The saved load or job changed. Check Saved scans and keep the original files together.")
                return nil
            }
            if pilotSelection?.check == check { pilotSelection?.check = report.reviewID }
            return report
        } catch {
            guard isCurrent(client), source == collectionSource else { return nil }
            pilotSelection = nil
            inspectingScanID = nil
            if !Task.isCancelled {
                showToast("Couldn’t verify these positions. Keep the original files and receipt together. Check Saved scans.")
            }
            return nil
        }
    }

    public func endSavedPilotReview(_ report: SavedPilotInspection) {
        if pilotSelection?.check == report.reviewID { pilotSelection = nil }
    }

    private func reviewing(_ report: SavedPilotInspection) -> Bool {
        guard pilotSelection?.check == report.reviewID, pilotSelection?.source == collectionSource,
              pilotSelection?.client == client?.instanceID, !protectedFolder, !needsFeederCheck,
              state.home?.source.key.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty == false,
              let scan = state.failedScans.first(where: { $0.reviewLoadID == report.loadID }),
              scan.protectedCards != true, scan.reviewRequired != true, canInspectSavedPilot(scan) else { return false }
        return report.matches(scan) && report.comparisonStatuses != nil
    }

    public func canCompareSavedPilot(_ report: SavedPilotInspection) -> Bool {
        reviewing(report) && pilotSelection?.comparison == nil
    }

    public func compareSavedPilot(_ report: SavedPilotInspection) async -> SavedPilotComparison? {
        guard canCompareSavedPilot(report), let client else { return nil }
        inspectingScanID = report.loadID
        let result = try? await client.compareSavedPilot(report)
        guard isCurrent(client) else { return nil }
        inspectingScanID = nil
        guard let result, !Task.isCancelled, canCompareSavedPilot(report) else {
            endSavedPilotReview(report)
            return nil
        }
        pilotSelection?.comparison = result.reviewID
        return result
    }

    public func isCurrentComparison(_ result: SavedPilotComparison, for report: SavedPilotInspection) -> Bool {
        pilotSelection?.comparison == result.reviewID && reviewing(report) && result.matches(report)
    }

    public func canAddSavedPairs(_ result: SavedPilotComparison, for report: SavedPilotInspection) -> Bool {
        isCurrentComparison(result, for: report) && result.canAdd
    }

    /// Consume the explicit decision before any suspension. A lost response requires a new comparison.
    public func addSavedPairs(_ result: SavedPilotComparison, for report: SavedPilotInspection) async {
        guard canAddSavedPairs(result, for: report), let client else { return }
        let before = jobs
        pilotSelection = nil
        addingSavedPilot = true
        defer { if isCurrent(client) { addingSavedPilot = false } }
        do {
            let job = try await client.recoverSavedPilot(result)
            guard isCurrent(client), jobs.sameFeeder(as: before) else { return }
            started(job, in: .scan)
        } catch {
            if isCurrent(client) { showToast("Couldn’t confirm the import. Check Jobs and Saved scans before continuing.") }
        }
    }

    public func canRestoreSetAsideScan(_ item: SetAsideScan) -> Bool {
        item.canRestore && canTakeCardsIn && !isCheckingFeeder && !isLoadingScanners && !isUploadingCaptures
            && !pollDisconnected && !state.failedScans.contains { $0.name == item.name }
            && state.setAsideScans.filter { $0.id == item.id } == [item]
    }

    /// Restore only returns original files to Saved scans. Import and protection remain separate decisions.
    public func restoreSetAsideScan(_ item: SetAsideScan, source: String) async {
        guard source == collectionSource else { return }
        guard canRestoreSetAsideScan(item), let client else {
            showToast("Check the current set-aside load and wait for any active import to finish.")
            return
        }
        let before = state.failedScans
        restoringScanID = item.id
        defer { if isCurrent(client) { restoringScanID = nil } }
        do {
            try await client.restoreSetAsideScan(item)
        } catch {
            guard isCurrent(client), source == collectionSource else { return }
            if case APIError.httpError(409, let reason) = error, !reason.isEmpty {
                showToast(reason)
            } else {
                showToast("Couldn’t confirm the restore. Check Saved scans and the retained files in Originals.")
            }
            return
        }
        guard isCurrent(client), source == collectionSource, state.setAsideScans.contains(item) else { return }
        // The retained record does not include the original box or settings. Read them from the queue.
        let queue = try? await client.fetchFailedScans()
        guard isCurrent(client), source == collectionSource, state.setAsideScans.contains(item) else { return }
        guard let queue, queue.allSatisfy(\.validInventory), before == state.failedScans,
              queue.contains(where: { $0.name == item.name && $0.revision == item.revision && $0.pages == item.pages }) else {
            recordRestoredScan(item, queue: nil)
            showToast("The server restored the files. Refresh Saved scans to check the pages.")
            return
        }
        recordRestoredScan(item, queue: queue)
        showToast("Load returned to Saved scans")
    }

    // MARK: - Duplicates & Settings

    public func duplicateBatchIssue(for cards: [Card]) -> String? {
        for card in cards {
            if let issue = positionConflictIssue(for: card) ?? pendingReadIssue(for: card.id) { return issue }
            if !card.sameAs.isEmpty,
               let issue = positionConflictIssue(for: card.sameAs) ?? pendingReadIssue(for: card.sameAs) { return issue }
        }
        return nil
    }

    public func decideDuplicates(_ selection: DuplicateSelection, duplicate: String) async {
        guard duplicate == "copy", let client, connectionStatus.isOnline, selectedFilter == .undecided else {
            showToast("Selection changed. Review the cards and confirm again.")
            return
        }
        let current = filteredCards
        guard selection == DuplicateSelection(cards: current, source: collectionSource,
                                              libraryKey: state.home?.source.key) else {
            showToast("Selection changed. Review the cards and confirm again.")
            return
        }
        if let issue = duplicateBatchIssue(for: current) {
            showToast(issue)
            return
        }
        do {
            let res = try await client.decideDuplicates(selection, duplicate: duplicate)
            guard selection.source == collectionSource else { return }
            showToast("\(Activity.cards(res.changed)) kept separate", undo: res.activityID)
            await refresh()
        } catch {
            guard selection.source == collectionSource else { return }
            if case APIError.httpError(409, _) = error { await refresh() }
            if selection.source == collectionSource { showToast(error.localizedDescription) }
        }
    }

    public func updateSetting(_ key: String, value: Any) async {
        if ["auto", "reader_url", "reader_model", "grader_url"].contains(key), !externalServiceAllowed() { return }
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
        guard externalServiceAllowed() else { return }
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
        guard !macReaderOnly else { return }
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
        guard externalServiceAllowed() else { return }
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
        guard !macReaderOnly else { return }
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
        guard !macReaderOnly else { return }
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

    // A direct grade or library retry must not race an unfinished review request.
    func canDispatchReaderWork(batch: String = "", cardID: String? = nil) -> Bool {
        guard !isReadingOnDevice, !startingMacRead, macReadSnapshotIsCurrent else { return false }
        if let cardID {
            return copyReadIssue(for: cardID) == nil && decisionHoldReason(for: cardID) == nil
                && state.identityQueue?.items.first(where: { $0.id == cardID })?.checkPair != true
        }
        var unresolved = deviceReadingCardIds.union(unsavedPairReviews.keys)
        for entry in directedMacReads.values where entry.target.source == collectionSource
            && (entry.uncertain || entry.superseded || entry.job?.isRunning == true) {
            unresolved.insert(entry.target.scanID)
            unresolved.insert(entry.target.originalID)
        }
        // A partial snapshot cannot establish that an omitted target belongs to a different box.
        return unresolved.allSatisfy { id in
            guard !batch.isEmpty, let box = card(withId: id)?.batch, !box.isEmpty else { return false }
            return box != batch
        }
    }

    // MARK: - Label and Score, and the Tools

    /// Labels and scores the cards that wait, in every box: they are measured, read, checked
    /// against their sets, priced and AI graded. This is what the server does by itself after a
    /// scan, started by hand.
    public func labelAndScoreNow(quiet: Bool = false) async {
        guard !macReaderOnly else {
            if !quiet { showToast("Use Identify cards to choose saved pairs on this Mac.") }
            return
        }
        guard canDispatchReaderWork() else {
            if !quiet { showToast("Finish the on-device pair review before grading.") }
            return
        }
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
        guard externalServiceAllowed() else { return }
        let batch = toolsBatch
        guard requireToolsBox(batch) else { return }
        guard canDispatchReaderWork(batch: batch) else { showToast("Finish the on-device pair review first."); return }
        await startTool("label and score cards") { try await $0.startProcess(redo: redo, batch: batch) }
    }

    public func startIdentify(redo: Bool) async {
        guard externalServiceAllowed() else { return }
        let batch = toolsBatch
        guard requireToolsBox(batch) else { return }
        guard canDispatchReaderWork(batch: batch) else { showToast("Finish the on-device pair review first."); return }
        await startTool("read cards") { try await $0.startIdentify(redo: redo, batch: batch) }
    }

    public func startMeasurementPreview(_ scope: MeasurementScope) async throws -> JobStatus {
        if case .card(let id) = scope {
            if let issue = decisionHoldReason(for: id) ?? copyReadIssue(for: id) {
                throw APIError.httpError(409, issue)
            }
            if card(withId: id)?.isProtected == true {
                throw APIError.httpError(409, "Automatic grading is paused for protected cards.")
            }
        }
        guard canDispatchReaderWork(batch: scope.parameters["batch"] ?? "", cardID: scope.parameters["card_id"]) else {
            throw APIError.httpError(409, "Finish the on-device pair review before measuring.")
        }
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
        guard requireToolsBox(selection) else { return }
        await startTool("look prices up") { try await $0.startPrices(redo: redo, batch: selection) }
    }

    /// Has the AI grader grade the cards of the chosen box (or of all) that it has not graded; with `redo`, all of them.
    public func startAIGrade(redo: Bool) async {
        guard externalServiceAllowed() else { return }
        let batch = toolsBatch
        guard requireToolsBox(batch) else { return }
        guard canDispatchReaderWork(batch: batch) else { showToast("Finish the on-device pair review first."); return }
        let held = Set((state.identityQueue?.items ?? []).filter { $0.checkPair == true }.map(\.id))
        let holds = linkedHolds
        guard state.cards.contains(where: {
            !held.contains($0.id) && (batch.isEmpty || $0.batch == batch)
                && $0.canBatchAIGrade && !$0.pendingMatch && !holds.decisionHeld($0.id)
                && (redo || !$0.hasAIGrade || $0.aiProbMap.isEmpty)
        }) else { return }
        await startTool("AI grade cards") { try await $0.startAIGrade(batch: batch, redo: redo) }
    }

    public func startImportPricesCSV(source: String, year: String, brand: String, sport: String) async {
        if macReaderOnly {
            let text = source.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !text.isEmpty, !text.hasPrefix("//"), URLComponents(string: text)?.scheme == nil else {
                showToast("Choose a local CSV file on this Mac.")
                return
            }
        }
        await startTool("import prices") {
            try await $0.startImportPricesCSV(source: source, year: year, brand: brand, sport: sport)
        }
    }

    public func startFetchPricesAPI(token: String, onlyMissing: Bool) async {
        guard externalServiceAllowed() else { return }
        let batch = toolsBatch
        guard requireToolsBox(batch) else { return }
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
