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
        connectionStatus.isOnline && !isScanLaneBusy
    }

    /// The feeder can be started: cards can be taken in, and the server has a scanner.
    public var canScan: Bool {
        canTakeCardsIn && state.scanner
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
        case "measure": return cards.filter { !$0.frontFile.isEmpty && $0.cornersSeen.isEmpty }.count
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
        guard connectionStatus.isOnline, hasLanes else { return nil }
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
        do {
            if let snapshot = try await client.fetchJobs() {
                take(snapshot.jobs, queue: snapshot.queue, hasLanes: true)
            } else {
                take(Self.lanes(ofOlder: try await client.fetchJob()), queue: nil, hasLanes: false)
            }
            pollErrors = 0
            pollDisconnected = false
            pollTicks += 1
            let ended = JobLane.allCases.contains { lane in
                guard let job = jobs[lane], !job.isRunning else { return before[lane]?.isRunning == true }
                // it ended since the last look, or ran from start to end between two looks
                return before[lane]?.isRunning == true || before[lane]?.number != job.number
            }
            if ended || (isAnyJobRunning && pollTicks % 5 == 0) {
                await refresh()
            }
        } catch {
            pollErrors += 1
            guard pollErrors >= 3 else { return }
            if isAnyJobRunning {
                pollDisconnected = true
            } else {
                await refresh()   // says that the server is out of reach, which ends the watch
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
        guard let client, state.scanner else { return }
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
            if notify { showToast(error.localizedDescription) }
        }
    }

    public func startScan() async {
        guard let client else { showToast("Not connected to server"); return }
        let batch = scanBatch.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !batch.isEmpty else { showToast("Enter a box name first"); return }
        let wasSecond = scanSecondLook
        do {
            let started = try await client.startScan(
                batch: batch,
                resolution: scanResolution,
                device: selectedDevice.isEmpty ? nil : selectedDevice,
                fullArea: scanFullArea,
                flip: scanFlip,
                singleSided: scanSingleSided,
                secondLook: wasSecond
            )
            if wasSecond { scanSecondLook = false }
            self.started(started, in: .scan)
        } catch {
            showToast(error.localizedDescription)
        }
    }

    /// The resolution of a closer look. It is asked for that one scan and saved nowhere.
    public static let closerLookResolution = 600

    /// Feeds the closer-look cards through once more at 600 dpi as a second look. The resolution
    /// saved for ordinary scans and the second-look switch stay as they are.
    public func startCloserLookScan() async {
        guard let client else { showToast("Not connected to server"); return }
        let batch = scanBatch.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !batch.isEmpty else { showToast("Enter a box name first"); return }
        do {
            let started = try await client.startScan(
                batch: batch,
                resolution: Self.closerLookResolution,
                device: selectedDevice.isEmpty ? nil : selectedDevice,
                fullArea: scanFullArea,
                flip: scanFlip,
                singleSided: scanSingleSided,
                secondLook: true
            )
            self.started(started, in: .scan)
        } catch {
            showToast(error.localizedDescription)
        }
    }

    public func startImportFolder(_ folderOverride: String? = nil) async {
        guard let client else { showToast("Not connected to server"); return }
        let batch = scanBatch.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !batch.isEmpty else { showToast("Enter a box name first"); return }
        let folder = (folderOverride ?? importFolder).trimmingCharacters(in: .whitespacesAndNewlines)
        guard !folder.isEmpty else { showToast("Choose a folder of scans first"); return }
        importFolder = folder
        let wasSecond = scanSecondLook

        // A server on another computer (the NAS container, say) cannot see a folder of this one:
        // its scans are uploaded instead
        let expandedPath = (folder as NSString).expandingTildeInPath
        var isDir: ObjCBool = false
        if isRemoteServer, FileManager.default.fileExists(atPath: expandedPath, isDirectory: &isDir), isDir.boolValue {
            await uploadLocalScanFolder(
                URL(fileURLWithPath: expandedPath),
                batch: batch,
                singleSided: scanSingleSided,
                secondLook: wasSecond
            )
            if wasSecond { scanSecondLook = false }
            return
        }

        do {
            let started = try await client.startImportFolder(
                batch: batch,
                folder: folder,
                singleSided: scanSingleSided,
                secondLook: wasSecond
            )
            if wasSecond { scanSecondLook = false }
            self.started(started, in: .scan)
        } catch {
            showToast(error.localizedDescription)
        }
    }

    private func uploadLocalScanFolder(
        _ folderURL: URL,
        batch: String,
        singleSided: Bool,
        secondLook: Bool
    ) async {
        let allowedExts: Set<String> = ["jpg", "jpeg", "png", "tif", "tiff", "heic"]
        guard let entries = try? FileManager.default.contentsOfDirectory(
            at: folderURL,
            includingPropertiesForKeys: [.isRegularFileKey],
            options: [.skipsHiddenFiles]
        ) else {
            showToast("Could not read folder \(folderURL.lastPathComponent)")
            return
        }
        let imageURLs = entries
            .filter { allowedExts.contains($0.pathExtension.lowercased()) }
            .sorted { $0.lastPathComponent.localizedStandardCompare($1.lastPathComponent) == .orderedAscending }

        guard !imageURLs.isEmpty else {
            showToast("No JPEG/PNG/TIFF scan images found in \(folderURL.lastPathComponent)")
            return
        }

        let jpegList: [Data] = imageURLs.compactMap { Self.jpegData(from: $0) }
        guard !jpegList.isEmpty else {
            showToast("Could not decode scan images in \(folderURL.lastPathComponent)")
            return
        }

        var cards: [CapturedCard] = []
        if singleSided {
            cards = jpegList.map { CapturedCard(front: $0, back: nil) }
        } else {
            var idx = 0
            while idx < jpegList.count {
                let front = jpegList[idx]
                let back = (idx + 1 < jpegList.count) ? jpegList[idx + 1] : nil
                cards.append(CapturedCard(front: front, back: back))
                idx += 2
            }
        }

        let chunkSize = max(1, min(UploadQueue.mostCards, 20))
        var queued = 0
        for start in stride(from: 0, to: cards.count, by: chunkSize) {
            let end = min(start + chunkSize, cards.count)
            let ok = await keepCapture(
                batch: batch,
                cards: Array(cards[start ..< end]),
                singleSided: singleSided,
                secondLook: secondLook
            )
            if ok { queued += (end - start) }
        }
        if queued > 0 {
            showToast("Uploading \(queued) card\(queued == 1 ? "" : "s") to the server (\(batch))")
        }
    }

    private static func jpegData(from url: URL) -> Data? {
        let ext = url.pathExtension.lowercased()
        if (ext == "jpg" || ext == "jpeg"), let raw = try? Data(contentsOf: url), !raw.isEmpty {
            return raw
        }
        guard let source = CGImageSourceCreateWithURL(url as CFURL, nil),
              let cgImage = CGImageSourceCreateImageAtIndex(source, 0, nil) else {
            return nil
        }
        let out = NSMutableData()
        guard let dest = CGImageDestinationCreateWithData(out, UTType.jpeg.identifier as CFString, 1, nil) else {
            return nil
        }
        CGImageDestinationAddImage(dest, cgImage, [kCGImageDestinationLossyCompressionQuality: 0.92] as CFDictionary)
        guard CGImageDestinationFinalize(dest) else { return nil }
        return out as Data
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

    public func decideDuplicates(cardIds: [String], duplicate: String) async {
        guard let client, !cardIds.isEmpty else { return }
        do {
            let res = try await client.decideDuplicates(cardIds: cardIds, duplicate: duplicate)
            showToast("\(res.changed) card(s) updated")
            await refresh()
        } catch {
            showToast(error.localizedDescription)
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

    public func startAssess(redo: Bool) async {
        let batch = toolsBatch
        await startTool("measure cards") { try await $0.startAssess(batch: batch, redo: redo) }
    }

    /// Measures every card again by the server's current rules, from the scans it already holds.
    public func measureAgain() async {
        await startTool("measure cards") { try await $0.startAssess(batch: "", redo: true) }
    }

    public func startPrices(redo: Bool) async {
        await startTool("look prices up") { try await $0.startPrices(redo: redo) }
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
