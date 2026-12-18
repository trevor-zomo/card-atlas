import Foundation
import ImageIO
import UniformTypeIdentifiers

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
        connectionStatus.isOnline && !isScanLaneBusy && !isPreparingFolder
    }

    /// SANE being installed does not imply a feeder was found. A non-Epson scanner must be selected.
    public var scannerAvailable: Bool {
        state.scanner && ((!scannersLoaded && !isLoadingScanners)
            || scanners.contains { $0.preferred || $0.device == selectedDevice })
    }

    public var canScan: Bool {
        canTakeCardsIn && scannerAvailable && CardLogic.boxNameError(scanBatch) == nil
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
    public func labelAndScoreRow(at now: Date = Date()) -> ActivityRow? {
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
            queue: waiting,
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
        case "measure": return cards.filter { !CardLogic.isRescan($0) && !$0.frontFile.isEmpty && $0.cornersSeen.isEmpty }.count
        case "read": return cards.filter(\.unread).count
        case "grade": return cards.filter { !$0.frontFile.isEmpty && !CardLogic.isRescan($0) && !$0.hasAIGrade }.count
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
        jobs = lanes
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
        guard hasLanes else { return nil }
        // Retry a disconnected, previously synced session. Switching servers cancels its task.
        if !connectionStatus.isOnline { return lastSyncedAt == nil ? nil : 30 }
        switch queue?.state {
        case .running?, .queued?, .waiting?: return 3
        default: return 15
        }
    }

    /// Follows the jobs from here on. With `now` the next look does not wait for the pause that
    /// is running out: a job was just started or stopped.
    private func watchJobs(now: Bool = false) {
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
        } catch {
            guard source == collectionSource, generation == pollGeneration, !Task.isCancelled else { return }
            pollErrors += 1
            guard pollErrors >= 3 else { return }
            if isAnyJobRunning {
                pollDisconnected = true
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
    public func cancelJob(in lane: JobLane) async {
        guard let client else { return }
        do {
            let stopping = try await client.cancelJob(lane: lane)
            jobs[JobLane(rawValue: stopping.lane) ?? lane] = stopping
            watchJobs(now: true)
        } catch {
            showToast(error.localizedDescription)
        }
    }

    // MARK: - Scanners, Scan, Import & Failed Scans

    public func loadScanners(notify: Bool) async {
        guard let client, state.scanner, !isLoadingScanners else { return }
        isLoadingScanners = true
        defer { isLoadingScanners = false }
        do {
            let res = try await client.fetchScanners()
            scanners = res.scanners
            scannersLoaded = true
            if !selectedDevice.isEmpty && !scanners.contains(where: { $0.device == selectedDevice }) {
                selectedDevice = ""
            }
            if notify {
                showToast(scanners.isEmpty
                    ? "No scanners detected"
                    : "Found \(scanners.count) scanner\(scanners.count == 1 ? "" : "s")")
            }
        } catch {
            scanners = []
            scannersLoaded = true
            if notify { showToast(error.localizedDescription) }
        }
    }

    /// Prepare the next capture without touching hardware or changing the usual scan resolution.
    public func prepareRescan(for card: Card, step: String? = nil) {
        guard CardLogic.boxNameError(card.batch) == nil, !CardLogic.isRescan(card) else { return }
        scanBatch = card.batch
        preparedRescan = (RescanTarget(card, library: state.library, step: step),
                          preparedRescan?.previousSingleSided ?? scanSingleSided, nil)
        scanSingleSided = false
        scanSecondLook = true
        selectedTab = .scan
    }

    /// The one scan in the session does not change the next stack's resolution or box.
    public func scanSessionCard(_ card: Card, step: String) async throws {
        guard let client, connectionStatus.isOnline else { throw URLError(.notConnectedToInternet) }
        guard !isScanLaneBusy, state.rescanSession?.step == step,
              state.rescanSession?.current?.cardID == card.cardId,
              state.rescanSession?.current?.phase == .ready else {
            throw APIError.httpError(409, "Refresh the session to check the current card.")
        }
        let job = try await client.startScan(
            batch: card.batch, resolution: Self.closerLookResolution, device: selectedDevice,
            fullArea: scanFullArea, flip: scanFlip, singleSided: false, secondLook: true,
            target: RescanTarget(card, library: state.library, step: step)
        )
        started(job, in: .scan)
    }

    public func readMissingIdentities(batch: String = "", cardID: String? = nil) async throws {
        guard let client, connectionStatus.isOnline else { throw URLError(.notConnectedToInternet) }
        let job = try await client.readMissingIdentities(batch: batch, cardID: cardID)
        started(job, in: .work)
    }

    public func importSessionFolder(_ path: String, target: RescanTarget, review: PhotoReviewer? = nil) async throws {
        guard !isPreparingFolder else { return }
        isPreparingFolder = true
        defer { isPreparingFolder = false }
        let folder = URL(fileURLWithPath: path)
        let images = try await Task.detached(priority: .userInitiated) {
            try ScanFolder.read(folder, singleSided: false)
        }.value
        guard images.count == 1, images.first?.back != nil else {
            throw APIError.httpError(412, "Choose a folder with the front and back of this card only.")
        }
        guard target.library == state.library, target.step == state.rescanSession?.step else {
            throw APIError.httpError(412, "The session changed. Check the selected copy before importing.")
        }
        if isRemoteServer || !connectionStatus.isOnline {
            var approved = images
            if let review {
                guard let checked = await review(images, true, target) else { return }
                approved = checked
            }
            guard target.library == state.library, target.step == state.rescanSession?.step else {
                throw APIError.httpError(412, "The session changed. Check the selected card.")
            }
            let kept = await keepCapture(batch: target.batch, cards: approved, singleSided: false,
                                         secondLook: true, preserveSides: false, sessionTarget: target)
            if !kept { throw APIError.httpError(412, toastMessage ?? "The capture could not be saved.") }
        } else {
            guard let client else { throw URLError(.notConnectedToInternet) }
            let job = try await client.startImportFolder(batch: target.batch, folder: path,
                singleSided: false, secondLook: true, target: target)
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
            showToast("The scan failed. The same card is ready to retry.")
        }
    }

    public func startScan() async {
        guard let client else { showToast("Not connected to server"); return }
        let batch = scanBatch.trimmingCharacters(in: .whitespacesAndNewlines)
        if let error = CardLogic.boxNameError(batch) { showToast(error); return }
        let wasSecond = scanSecondLook
        let target = preparedTarget
        do {
            let started = try await client.startScan(
                batch: batch,
                resolution: nextScanResolution,
                device: selectedDevice.isEmpty ? nil : selectedDevice,
                fullArea: scanFullArea,
                flip: scanFlip,
                singleSided: target == nil && scanSingleSided,
                secondLook: wasSecond, target: target
            )
            guard self.client?.baseURL == client.baseURL else { return }
            submittedScan(started, secondLook: wasSecond, target: target)
        } catch {
            showToast(error.localizedDescription)
        }
    }

    /// The resolution of a closer look. It is asked for that one scan and saved nowhere.
    public static let closerLookResolution = 600

    /// Feeds the closer-look cards through once more at 600 dpi as a second look. The resolution
    /// saved for ordinary scans and the second-look switch stay as they are.
    public func startCloserLookScan() async {
        if preparedTarget != nil { await startScan(); return }
        guard let client else { showToast("Not connected to server"); return }
        let batch = scanBatch.trimmingCharacters(in: .whitespacesAndNewlines)
        if let error = CardLogic.boxNameError(batch) { showToast(error); return }
        do {
            let started = try await client.startScan(
                batch: batch,
                resolution: Self.closerLookResolution,
                device: selectedDevice.isEmpty ? nil : selectedDevice,
                fullArea: scanFullArea,
                flip: scanFlip,
                singleSided: false,
                secondLook: true
            )
            self.started(started, in: .scan)
        } catch {
            showToast(error.localizedDescription)
        }
    }

    public func startImportFolder(_ folderOverride: String? = nil, review: PhotoReviewer? = nil) async {
        guard !isPreparingFolder else { return }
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
                secondLook: wasSecond, target: target, review: review
            )
            return
        }

        do {
            let started = try await client.startImportFolder(
                batch: batch,
                folder: folder,
                singleSided: target == nil && scanSingleSided,
                secondLook: wasSecond, target: target
            )
            guard self.client?.baseURL == client.baseURL else { return }
            submittedScan(started, secondLook: wasSecond, target: target)
        } catch {
            showToast(error.localizedDescription)
        }
    }

    private func uploadLocalScanFolder(
        _ folderURL: URL,
        batch: String,
        singleSided: Bool,
        secondLook: Bool,
        target: RescanTarget?,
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
        guard preparedTarget == target, source == collectionSource else {
            showToast("The library or selected card changed. Choose the folder again.")
            return
        }
        if await keepCapture(batch: batch, cards: approved, singleSided: singleSided, secondLook: secondLook,
                             preserveSides: false) {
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
            self.started(started, in: .scan)
        } catch {
            showToast(error.localizedDescription)
        }
    }

    public func deleteFailedScan(_ failed: FailedScan) async {
        guard let client else { return }
        do {
            _ = try await client.deleteFailedScan(name: failed.name)
            showToast("Saved scan discarded")
            await refresh()
        } catch {
            showToast(error.localizedDescription)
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
            await refresh()
        } catch {
            showToast(error.localizedDescription)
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
            await refresh()
        } catch {
            showToast(error.localizedDescription)
            return
        }
        await checkReader(notify: true)
    }

    /// Has the server check its card reader now and takes its answer as the reader's state.
    public func checkReader(notify: Bool) async {
        guard let client else {
            if notify { showToast("Offline — connect to the server to check the card reader") }
            return
        }
        isCheckingReader = true
        defer { isCheckingReader = false }
        do {
            let reader = try await client.fetchReader(refresh: true)
            state.reader = reader
            if notify {
                switch reader.reachable {
                case true?: showToast("The card reader is answering")
                case false?: showToast("The card reader is not answering")
                case nil: showToast("The card reader has not been checked yet")
                }
            }
        } catch {
            showToast("Could not check the card reader: \(error.localizedDescription)")
        }
    }

    /// Saves the AI grader's address, which lives in the server's settings like the reader's,
    /// then has the server ask the grader at its new address.
    public func saveGrader(url: String) async {
        guard let client else { showToast("Offline — connect to the server to change settings"); return }
        do {
            _ = try await client.updateSettings(["grader_url": url.trimmingCharacters(in: .whitespacesAndNewlines)])
            await refresh()
        } catch {
            showToast(error.localizedDescription)
            return
        }
        await checkGrader(notify: true)
    }

    /// Has the server ask its AI grader now and takes its answer as the grader's state.
    public func checkGrader(notify: Bool) async {
        guard let client else {
            if notify { showToast("Offline — connect to the server to check the AI grader") }
            return
        }
        isCheckingGrader = true
        defer { isCheckingGrader = false }
        do {
            let grader = try await client.fetchGrader(refresh: true)
            state.grader = grader
            if notify {
                switch grader.reachable {
                case true?: showToast("The AI grader is answering")
                case false?: showToast("The AI grader is not answering")
                case nil: showToast("The AI grader has not been checked yet")
                }
            }
        } catch APIError.httpError(404, _) {
            if notify { showToast("This server has no AI grader yet. It comes with its next update.") }
        } catch {
            showToast("Could not check the AI grader: \(error.localizedDescription)")
        }
    }

    /// The model servers that the waiting cards are held up by are asked now. When they answer
    /// again the cards are labelled and scored at once: the server would otherwise wait until
    /// it is time for its own next try.
    public func checkBlockedServers() async {
        guard client != nil else { showToast("Offline — connect to the server first"); return }
        let blocked = Set(queue?.blocked.map(\.step) ?? [])
        if blocked.contains("read") || blocked.isEmpty {
            await checkReader(notify: false)
        }
        if blocked.contains("grade") {
            await checkGrader(notify: false)
        }
        await refreshJobs()
        guard let queue, !isWorkLaneBusy else { return }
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
            started(try await client.startProcessUnread(), in: .work)
        } catch APIError.httpError(409, let message) {
            // the server got there first, or a tool is running: what waits is taken along after it
            if !quiet { showToast(message) }
            await refreshJobs()
        } catch {
            showToast(error.localizedDescription)
        }
    }

    /// Starts a tool of the Tools view, which runs in the work lane.
    private func startTool(_ what: String, _ start: (APIClient) async throws -> JobStatus) async {
        guard let client else { showToast("Offline — connect to the server to \(what)"); return }
        do {
            started(try await start(client), in: .work)
        } catch {
            showToast(error.localizedDescription)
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
        started(job, in: .work)
        return job
    }

    public func setPulled(_ pulled: Bool, card: Card) async throws {
        guard let client else { throw APIError.networkError("Connect to the library to save the pull list.") }
        let result = try await client.setPulled(pulled, card: card)
        guard self.client?.baseURL == client.baseURL,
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

/// A folder drop never implies permission to take other files from a photo’s parent folder.
public enum ScanFolder {
    public static func droppedFolder(_ url: URL) -> URL? {
        guard url.isFileURL,
              let values = try? url.resourceValues(forKeys: [.isDirectoryKey, .isPackageKey, .isSymbolicLinkKey]),
              values.isDirectory == true, values.isPackage != true, values.isSymbolicLink != true else { return nil }
        return url
    }

    struct ReadError: LocalizedError {
        let errorDescription: String?
        init(_ message: String) { errorDescription = message }
    }

    static func read(_ folderURL: URL, singleSided: Bool) throws -> [CapturedCard] {
        let allowedExts: Set<String> = ["jpg", "jpeg", "png", "tif", "tiff", "heic"]
        guard let entries = try? FileManager.default.contentsOfDirectory(
            at: folderURL,
            includingPropertiesForKeys: [.isRegularFileKey],
            options: [.skipsHiddenFiles]
        ) else {
            throw ReadError("Couldn’t open \(folderURL.lastPathComponent). Choose the folder again.")
        }
        let imageURLs = entries.filter { url in
            guard allowedExts.contains(url.pathExtension.lowercased()),
                  let values = try? url.resourceValues(forKeys: [.isRegularFileKey, .isSymbolicLinkKey]) else { return false }
            return values.isRegularFile == true && values.isSymbolicLink != true
        }
        guard !imageURLs.isEmpty else {
            throw ReadError("No JPEG, PNG, TIFF or HEIC images in \(folderURL.lastPathComponent).")
        }

        // Pair by filename before decoding. Skipping a bad page would attach every subsequent
        // back to the wrong front. Queue the whole selection atomically; UploadQueue splits it.
        let pairs = ScanFolder.pairs(in: imageURLs, singleSided: singleSided)
        var cards: [CapturedCard] = []
        for pair in pairs {
            guard let front = Self.jpegData(from: pair.front) else {
                throw ReadError("Couldn’t read \(pair.front.lastPathComponent). No cards were added.")
            }
            var back: Data?
            if let url = pair.back {
                guard let data = Self.jpegData(from: url) else {
                    throw ReadError("Couldn’t read \(url.lastPathComponent). No cards were added.")
                }
                back = data
            }
            cards.append(CapturedCard(front: front, back: back))
        }
        return cards
    }

    /// The upload queue stores JPEGs. Preserve scan resolution and orientation when converting.
    public static func jpegData(from url: URL) -> Data? {
        guard let source = CGImageSourceCreateWithURL(url as CFURL, nil),
              let cgImage = CGImageSourceCreateImageAtIndex(source, 0, nil),
              CGImageSourceGetStatusAtIndex(source, 0) == .statusComplete else {
            return nil
        }
        if CGImageSourceGetType(source) as String? == UTType.jpeg.identifier {
            return try? Data(contentsOf: url)
        }
        let out = NSMutableData()
        guard let dest = CGImageDestinationCreateWithData(out, UTType.jpeg.identifier as CFString, 1, nil) else {
            return nil
        }
        var options: [CFString: Any] = [kCGImageDestinationLossyCompressionQuality: 0.92]
        if let props = CGImageSourceCopyPropertiesAtIndex(source, 0, nil) as? [CFString: Any] {
            for key in [kCGImagePropertyOrientation, kCGImagePropertyDPIWidth, kCGImagePropertyDPIHeight] {
                options[key] = props[key]
            }
        }
        CGImageDestinationAddImage(dest, cgImage, options as CFDictionary)
        guard CGImageDestinationFinalize(dest) else { return nil }
        return out as Data
    }

    /// Match capture.pair_scans on the server, including FastFoto's enhanced copies and missing backs.
    static func pairs(in urls: [URL], singleSided: Bool) -> [(front: URL, back: URL?)] {
        let sorted = urls.sorted { $0.lastPathComponent.localizedStandardCompare($1.lastPathComponent) == .orderedAscending }
        func stem(_ url: URL) -> String { url.deletingPathExtension().lastPathComponent }
        let byName = Dictionary(grouping: sorted, by: stem)
        let copies = Set(byName.keys.filter { name in
            (name.hasSuffix("_a") || name.hasSuffix("_b")) && byName[String(name.dropLast(2))] != nil
        })
        if !copies.isEmpty {
            return sorted.filter { !copies.contains(stem($0)) }.map { front in
                let backs = byName[stem(front) + "_b"] ?? []
                let matching = backs.first { $0.pathExtension.lowercased() == front.pathExtension.lowercased() }
                return (front, singleSided ? nil : (matching ?? backs.first))
            }
        }
        return stride(from: 0, to: sorted.count, by: singleSided ? 1 : 2).map { index in
            (sorted[index], !singleSided && index + 1 < sorted.count ? sorted[index + 1] : nil)
        }
    }
}
