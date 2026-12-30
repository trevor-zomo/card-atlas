import Foundation
#if os(iOS)
import UIKit
#endif

/// A draft belongs to the window that started picking or photographing the front.
/// A nil target explicitly means no physical copy was selected.
public struct CaptureDraft: Identifiable, Equatable, Sendable {
    public let id = UUID()
    public let target: RescanTarget?
    public let destination: CaptureDestination?
    fileprivate let source: String
    let guided: Bool
    let preparationID: UUID?
    fileprivate let originalBatch: String
    public var batch: String
    public var secondLook: Bool
    public var protectedCards = false
}

extension AppStore {
    // MARK: - Set Lists Kept on the Device

    /// `true` when the lists on the device are the server's, `false` when the server has others,
    /// `nil` when the server does not say (offline, or a server that sends no lists).
    public var guideIsCurrent: Bool? {
        guard connectionStatus.isOnline, !state.guideVersion.isEmpty else { return nil }
        return state.guideVersion == guideInfo?.version
    }

    func loadKeptGuide() async {
        let source = collectionSource
        guard let kept = await guideStore.load(), source == collectionSource,
              isCurrentServer(kept.info.serverURL), kept.guide.version == kept.info.version else { return }
        if let key = state.home?.source.key {
            if let saved = kept.info.libraryKey {
                guard key == saved else { return }
            } else {
                // An older guide can be verified by the version in its library snapshot.
                guard !state.guideVersion.isEmpty, state.guideVersion == kept.info.version else { return }
            }
        }
        let guide = kept.guide
        let matcher = await Task.detached(priority: .userInitiated) { GuideMatcher(guide: guide) }.value
        guard source == collectionSource else { return }
        guideInfo = kept.info
        guideMatcher = matcher
    }

    /// Fetches the set lists and prices from the server and keeps them in place of the ones before.
    public func fetchGuide(notify: Bool = false) async {
        guard let client else {
            if notify { showToast("Connect to the server first") }
            return
        }
        guard !isFetchingGuide else { return }
        let request = UUID()
        guideRequest = request
        defer { if guideRequest == request { guideRequest = nil } }
        do {
            let server = CaptureDestination.endpoint(client.baseURL.absoluteString) ?? ""
            let data = try await client.fetchGuideData()
            guard guideRequest == request else { return }
            let saved = try await guideStore.save(data, serverURL: server, libraryKey: client.libraryKey)
            let guide = saved.guide
            let matcher = await Task.detached(priority: .userInitiated) { GuideMatcher(guide: guide) }.value
            guard guideRequest == request else { return }
            guideInfo = saved.info
            guideMatcher = matcher
            guideNote = ""
            if notify {
                showToast("Set lists saved: \(saved.info.cards.formatted()) cards of \(saved.info.sets) sets")
            }
        } catch APIError.httpError(404, _) {
            guard guideRequest == request else { return }
            guideNote = "This server does not send set lists yet. They come with its next update."
            if notify { showToast(guideNote) }
        } catch {
            guard guideRequest == request else { return }
            guideNote = "The set lists could not be fetched: \(error.localizedDescription)"
            if notify { showToast(guideNote) }
        }
    }

    // MARK: - Captures That Wait for the Server

    static let outOfReachNote = "The server is out of reach. Uploading starts by itself when it is back."

    public var waitingCardCount: Int {
        waitingCaptures.reduce(0) { $0 + $1.cards.count }
    }

    public var captureDestination: CaptureDestination? {
        CaptureDestination(server: serverURLString, state: state)
    }

    public func belongsHere(_ capture: QueuedCapture) -> Bool {
        guard let destination = captureDestination else { return false }
        return capture.destination == destination
    }

    var hasCapturesToSend: Bool {
        waitingCaptures.contains { $0.failure.isEmpty && belongsHere($0) }
    }

    public var canUploadWaitingCaptures: Bool {
        connectionStatus.isOnline && !isUploadingCaptures && waitingCaptures.contains(where: belongsHere)
    }

    public func canAssign(_ capture: QueuedCapture) -> Bool {
        guard connectionStatus.isOnline, let destination = captureDestination,
              !isUploadingCaptures, capture.destination != destination else { return false }
        guard let target = capture.rescanTarget else { return true }
        // A legacy targeted capture must still identify the very same physical copy.
        guard capture.destination == nil, target.library == destination.library,
              let original = card(withId: target.cardID), canPrepareRescan(original) else { return false }
        return RescanTarget(original, library: state.library, step: target.step) == target
    }

    public func assignCapture(_ capture: QueuedCapture, to destination: CaptureDestination) async {
        guard destination == captureDestination, canAssign(capture) else {
            showToast("The destination changed. Check this capture again.")
            return
        }
        do {
            try await uploadQueue.assign(capture, to: destination)
            waitingCaptures = await uploadQueue.captures()
            uploadNote = failedCapturesNote
            if destination == captureDestination { uploadWaitingCaptures() }
        } catch { showToast(error.localizedDescription) }
    }

    func stopUploads() {
        uploadTask?.cancel()
        uploadRetryTask?.cancel()
        uploadTask = nil
        uploadRetryTask = nil
        isUploadingCaptures = false
        uploadingCaptureId = ""
        uploadNote = ""
    }

    /// What is said of the captures that stay because their upload failed; "" when none did.
    var failedCapturesNote: String {
        let held = waitingCaptures.filter { !belongsHere($0) }.count
        if held > 0 {
            return "\(held) \(held == 1 ? "capture needs" : "captures need") a destination. Check the waiting list before uploading."
        }
        let failed = waitingCaptures.filter { !$0.failure.isEmpty }.count
        if failed == 0 { return "" }
        return failed == 1
            ? "1 capture could not be uploaded. It is kept here."
            : "\(failed) captures could not be uploaded. They are kept here."
    }

    public func captureDraft(sessionTarget: RescanTarget? = nil, secondLook: Bool = false) -> CaptureDraft {
        let target = sessionTarget ?? preparedTarget
        return CaptureDraft(target: target, destination: captureDestination, source: collectionSource,
                            guided: sessionTarget != nil, preparationID: sessionTarget == nil ? preparedRescan?.id : nil,
                            originalBatch: scanBatch,
                            batch: target?.batch ?? (scanBatch.isEmpty ? batches.last ?? "box01" : scanBatch),
                            secondLook: target != nil || secondLook)
    }

    /// A guided sheet follows its session step independently of the next pass in Add cards.
    /// Even if a prepared target hasn't changed, a refresh can replace the card under its ID.
    public func captureConflict(_ draft: CaptureDraft) -> String? {
        if draft.protectedCards && (draft.secondLook || draft.target != nil || preparedTarget != nil) {
            return "Protected photos can’t be used for a second look. Cancel the rescan to keep these photos separately."
        }
        guard draft.source == collectionSource, draft.destination == captureDestination else {
            return "The library changed. Return to the original library to save these photos."
        }
        if !draft.guided && draft.target != preparedTarget {
            if let target = draft.target {
                return "The selected copy changed. Prepare the rescan for \(target.cardID) again to save these photos."
            }
            return "A rescan was prepared after you started. Cancel it in Add cards to save these photos separately."
        }
        guard let target = draft.target else { return nil }
        if !draft.guided && draft.preparationID != preparedRescan?.id {
            return "A new rescan was prepared for \(target.cardID). Confirm this copy before saving these photos."
        }
        if !draft.guided && (preparedRescan?.job != nil || isSubmittingFeeder) {
            return "A pass for this copy is already in progress. Check the result before saving these photos."
        }
        guard draft.secondLook, draft.batch == target.batch, draft.destination != nil,
              let card = card(withId: target.cardID), !card.hasPositionConflict, !card.isProtected, !CardLogic.isRescan(card),
              target == RescanTarget(card, library: state.library, step: target.step) else {
            return "The original copy is no longer available for this rescan. Check \(target.cardID) in the library."
        }
        if let issue = sharedImageIssue(for: card) {
            return issue
        }
        if card.gradeReview?.action == "verify" {
            return "Check the scan pair before preparing a second look."
        }
        if card.hasGradingConflict || card.gradingStatus?.isEmpty == false {
            return "Submitted or graded cards can’t have a grading rescan."
        }
        if draft.guided || target.step != nil {
            guard let step = target.step, step == state.rescanSession?.step,
                  state.rescanSession?.current?.cardID == target.cardID, state.rescanSession?.current?.phase == .ready else {
                return "The guided rescan changed. Check the current card before saving these photos."
            }
        }
        return nil
    }

    /// Offer a specific choice to the user. A rescan can be reconfirmed only for
    /// the same physical copy in the same library. Preserve every local option.
    public func updatedCaptureDraft(for draft: CaptureDraft) -> CaptureDraft? {
        guard !draft.guided, draft.target == preparedTarget, captureConflict(draft) != nil,
              draft.target == nil || (draft.source == collectionSource && draft.destination == captureDestination)
        else { return nil }
        var updated = captureDraft(secondLook: draft.secondLook)
        updated.batch = draft.batch
        updated.protectedCards = draft.protectedCards
        return captureConflict(updated) == nil ? updated : nil
    }

    /// Check before sharing anything for review, and again after the user dismisses it.
    /// Cancellation leaves the draft alone. Only a successful queue write consumes a rescan.
    @discardableResult
    public func keepCapture(
        _ draft: CaptureDraft,
        cards: [CapturedCard],
        singleSided: Bool,
        review: PhotoReviewer? = nil
    ) async throws -> Bool {
        let trimmed = draft.batch.trimmingCharacters(in: .whitespacesAndNewlines)
        let fromFolder = cards.first?.scanPairing != nil
        func validate() throws {
            try Task.checkCancellation()
            if fromFolder { return try validateFolder(draft, singleSided: singleSided) }
            if let message = captureConflict(draft) ?? CardLogic.boxNameError(trimmed) {
                throw APIError.httpError(412, message)
            }
        }
        try validate()
        var approved = cards
        if let review {
            guard let checked = await review(cards, draft.secondLook, draft.target) else { return false }
            try validate()
            approved = checked
        }
        let destination = draft.destination
        try await uploadQueue.add(batch: trimmed, cards: approved, singleSided: singleSided,
                                  secondLook: draft.secondLook, rescanTarget: draft.target, destination: destination,
                                  preserveSides: fromFolder ? nil : true, protectedCards: draft.protectedCards)
        if !draft.guided && captureConflict(draft) == nil {
            if draft.secondLook { scanSecondLook = false }
            if scanBatch == draft.originalBatch { scanBatch = trimmed }
        }
        waitingCaptures = await uploadQueue.captures()
        if destination == nil || destination != captureDestination {
            uploadNote = failedCapturesNote
            showToast("Saved on this device. Choose a library in Waiting to upload.")
        } else if connectionStatus.isOnline {
            uploadWaitingCaptures()
        } else {
            uploadNote = Self.outOfReachNote
            showToast("Saved on this device. It uploads when the server is in reach.")
            scheduleUploadRetry()
        }
        return true
    }

    /// Sends the waiting captures, the oldest first and one job at a time. With `retryFailed`
    /// (the owner pressed "Upload Now") the ones that failed before are tried again too.
    public func uploadWaitingCaptures(retryFailed: Bool = false) {
        guard uploadTask == nil, let client, let destination = captureDestination,
              canUploadWaitingCaptures, retryFailed || hasCapturesToSend else { return }
        // cards come in one job at a time: while another runs in that lane (a scan of the feeder,
        // say), its end brings the app back here. The cards of the last stack being read in the
        // other lane hold nothing up
        if isScanLaneBusy, let running = [jobs.scan, jobs.work].compactMap({ $0 }).first(where: \.isRunning),
           !waitingCaptures.contains(where: { $0.id == running.uploadId }) {
            uploadNote = "The server is busy with \u{201C}\(running.name)\u{201D}. Uploading starts when that is done."
            return
        }
        uploadRetryTask?.cancel()
        uploadRetryTask = nil
        isUploadingCaptures = true
        uploadNote = ""
        let queue = uploadQueue
        uploadTask = Task { [weak self] in
            let stop = await UploadQueueRunner.run(
                queue: queue, transport: client, retryFailed: retryFailed, destination: destination
            ) { [weak self] event in
                guard !Task.isCancelled else { return }
                await self?.uploadQueueReported(event)
            }
            guard !Task.isCancelled, self?.captureDestination == destination else { return }
            await self?.uploadsStopped(stop)
        }
    }

    private func uploadQueueReported(_ event: UploadQueueEvent) async {
        switch event {
        case .sending(let capture):
            uploadingCaptureId = capture.id
        case .job(let status):
            jobs.scan = status   // the scanner's row shows the upload's job as it shows any other
        case .added, .failed:
            uploadingCaptureId = ""
            waitingCaptures = await uploadQueue.captures()
        }
    }

    private func uploadsStopped(_ stop: UploadQueueStop) async {
        uploadTask = nil
        isUploadingCaptures = false
        uploadingCaptureId = ""
        waitingCaptures = await uploadQueue.captures()
        switch stop {
        case .finished:
            uploadNote = failedCapturesNote
            await refresh()   // the cards that went in
        case .unreachable(let reason):
            connectionStatus = .offline(reason)
            uploadNote = Self.outOfReachNote
            scheduleUploadRetry()
        case .busy(let what):
            uploadNote = what.isEmpty
                ? "The server is busy. Uploading starts when it is done."
                : "The server is busy (\(what)). Uploading starts when that is done."
            scheduleUploadRetry()
        }
    }

    /// Looks again in a while whether the server can take the waiting captures: a look that finds
    /// it in reach and free sends them (see `refresh`), one that does not asks for the next look.
    /// The looks come further apart while nothing changes, up to a minute and a half.
    func scheduleUploadRetry() {
        guard uploadRetryTask == nil, hasCapturesToSend else { return }
        let seconds = uploadRetryDelay
        uploadRetryDelay = min(seconds * 1.5, Self.longestUploadRetry)
        uploadRetryTask = Task { [weak self] in
            try? await Task.sleep(for: .seconds(seconds))
            guard !Task.isCancelled, let self else { return }
            self.uploadRetryTask = nil
            guard self.uploadTask == nil, self.hasCapturesToSend else { return }
            await self.refresh()
        }
    }

    /// Removes a waiting capture from the device: its cards are not uploaded.
    public func deleteWaitingCapture(_ capture: QueuedCapture) async {
        guard !isUploadingCaptures else {
            showToast("This capture is being uploaded right now")
            return
        }
        await uploadQueue.remove(capture.id)
        waitingCaptures = await uploadQueue.captures()
        if waitingCaptures.isEmpty { uploadNote = "" }
    }

    /// A photo of a waiting capture, to show it.
    public func waitingPhoto(of capture: QueuedCapture, file: String) async -> Data? {
        await uploadQueue.photo(of: capture.id, file: file)
    }

    // MARK: - Image Loading & Offline Prefetch

    func scanSource(for snapshot: AppState) -> ScanSource {
        let key = snapshot.home?.source.key
        return ScanSource(server: serverURLString, library: snapshot.library,
                          libraryKey: key == legacyImageOwner ? nil : key)
    }

    var scanSource: ScanSource { scanSource(for: state) }

    /// A local identifier only. The server still receives the original relative filename.
    public func imageCacheKey(_ path: String) -> String {
        scanSource.key(path, stamp: scanStamps[path] ?? "")
    }

    public func loadImageData(relativePath: String, width: Int?, forceRefresh: Bool = false,
                              requireCurrent: Bool = false) async -> Data? {
        guard !relativePath.isEmpty else { return nil }
        let key = imageCacheKey(relativePath)
        if requireCurrent {
            // Physical-copy decisions must never count a cached face after a failed or stale read.
            guard connectionStatus.isOnline, let client,
                  let data = try? await client.fetchImageData(relativePath: relativePath, width: width).data,
                  !Task.isCancelled, isCurrent(client), key == imageCacheKey(relativePath) else { return nil }
            return data
        }
        let cached = await cache.cachedImage(relativePath: key, width: width)
        guard key == imageCacheKey(relativePath), !Task.isCancelled else { return nil }
        if !forceRefresh, let cached, !connectionStatus.isOnline {
            return cached.data
        }
        // The grid can open immediately. Revalidate comparison and inspection images in
        // case another device rotated or corrected a scan without changing its filename.
        if !forceRefresh, let cached, let width, width < 720 {
            return cached.data
        }
        guard let client else { return cached?.data }
        do {
            let fetched = try await client.fetchImageData(
                relativePath: relativePath,
                width: width,
                etag: forceRefresh ? nil : cached?.etag
            )
            guard key == imageCacheKey(relativePath), !Task.isCancelled else { return nil }
            if let data = fetched.data {
                await cache.saveImage(data, etag: fetched.etag, relativePath: key, width: width)
                return data
            }
            return cached?.data
        } catch {
            return key == imageCacheKey(relativePath) ? cached?.data : nil
        }
    }

    public func cornerCacheKey(cardId: String, side: String, corner: CornerPosition) -> String {
        scanSource.key("corner/\(cardId)/\(side)/\(corner.rawValue)", stamp: card(withId: cardId)?.imageStamp ?? "")
    }

    /// Resolve every cache key before yielding so a switch cannot evict another library's images.
    func invalidateScanImages(_ card: Card, sides: [String], client: APIClient) async -> Bool {
        guard isCurrent(client) else { return false }
        guard !sides.isEmpty else { return true }
        var keys = [String]()
        for side in sides {
            let path = side == "front" ? card.frontFile : card.backFile
            if !path.isEmpty { keys.append(imageCacheKey(path)) }
            keys += CornerPosition.allCases.map { cornerCacheKey(cardId: card.cardId, side: side, corner: $0) }
        }
        for key in keys { await cache.invalidateImage(relativePath: key) }
        guard isCurrent(client) else { return false }
        imageVersions[card.cardId, default: 0] += 1
        return true
    }

    public func loadCornerImageData(
        cardId: String,
        side: String,
        corner: CornerPosition,
        forceRefresh: Bool = false
    ) async -> Data? {
        guard !cardId.isEmpty else { return nil }
        let key = cornerCacheKey(cardId: cardId, side: side, corner: corner)
        let cached = await cache.cachedImage(relativePath: key, width: nil)
        guard key == cornerCacheKey(cardId: cardId, side: side, corner: corner), !Task.isCancelled else { return nil }
        if !forceRefresh, let cached, !connectionStatus.isOnline {
            return cached.data
        }
        guard let client else { return cached?.data }
        do {
            let fetched = try await client.fetchCornerImageData(
                cardId: cardId,
                side: side,
                corner: corner,
                etag: forceRefresh ? nil : cached?.etag
            )
            guard key == cornerCacheKey(cardId: cardId, side: side, corner: corner), !Task.isCancelled else { return nil }
            if let data = fetched.data {
                await cache.saveImage(data, etag: fetched.etag, relativePath: key, width: nil)
                return data
            }
            return cached?.data
        } catch {
            return key == cornerCacheKey(cardId: cardId, side: side, corner: corner) ? cached?.data : nil
        }
    }

    public func prefetchOfflineThumbnails() {
        guard let client else {
            showToast("Connect to the server first")
            return
        }
        prefetchTask?.cancel()
        let paths = keptCards.map(\.frontFile).filter { !$0.isEmpty }.map { ($0, imageCacheKey($0)) }
        guard !paths.isEmpty else {
            showToast("No card images to download")
            return
        }
        prefetchProgress = (0, paths.count)
        prefetchTask = Task {
            var done = 0
            for (path, key) in paths {
                if Task.isCancelled || key != imageCacheKey(path) { break }
                if await cache.cachedImage(relativePath: key, width: 360) == nil {
                    if let res = try? await client.fetchImageData(relativePath: path, width: 360),
                       let data = res.data, !Task.isCancelled, key == imageCacheKey(path) {
                        await cache.saveImage(data, etag: res.etag, relativePath: key, width: 360)
                    }
                }
                guard !Task.isCancelled, isCurrent(client) else { return }
                done += 1
                if done == paths.count || done % 10 == 0 {
                    prefetchProgress = (done, paths.count)
                }
            }
            guard !Task.isCancelled, isCurrent(client) else { return }
            cacheStats = await cache.stats()
            await refreshVisionIndexStats()
            guard !Task.isCancelled, isCurrent(client) else { return }
            prefetchProgress = nil
            if done == paths.count {
                showToast("Saved \(done) card thumbnails for offline browsing")
            }
        }
    }

    public func cancelPrefetch() {
        prefetchTask?.cancel()
        prefetchTask = nil
        prefetchProgress = nil
    }

    public func clearOfflineCache() async {
        let receipt = defaults.string(forKey: cache.receiptKey)
        let cleared = await cache.clearAll()
        cacheStats = await cache.stats()
        if cleared, cacheStats.snapshotDate == nil, receipt == defaults.string(forKey: cache.receiptKey) {
            defaults.removeObject(forKey: cache.receiptKey)
            offlineCopyUnavailable = false
        }
        await refreshVisionIndexStats()
        showToast(cleared ? "Offline cache cleared" : "Couldn’t clear the offline copy. Check device storage.")
    }

    // MARK: - On-Device Fallback Card Reader (Apple Vision + GuideMatcher)

    /// Short human name for this device when used as an on-device fallback card reader.
    public var deviceReaderName: String {
        #if os(iOS)
        UIDevice.current.userInterfaceIdiom == .pad ? "iPad" : "iPhone"
        #else
        "Mac"
        #endif
    }

    /// Whether this device can start an on-device Apple Vision fallback read right now.
    public var canReadOnDevice: Bool {
        connectionStatus.isOnline && !isWorkLaneBusy && !isReadingOnDevice && deviceReadingCardIds.isEmpty
    }

    /// Reads unread cards directly on this iPhone, iPad, or Mac using Apple Vision OCR + cached set
    /// checklists, saving each identified card back to the server so work can continue when the
    /// remote VLM card reader is unavailable. Send disputed faces to review and leave empty reads for the server.
    public func startDeviceRead(batch: String? = nil) {
        guard requireToolsBox(batch ?? "") else { return }
        beginReading(batch: batch, staging: false)
    }

    /// The identification workspace stages suggestions, even when only a title or
    /// part of the number was legible. Check the version seen when the read started.
    public func stageDeviceIdentities(batch: String = "", cardID: String? = nil) {
        beginReading(batch: batch, staging: true, cardID: cardID)
    }

    private func beginReading(batch: String?, staging: Bool, cardID: String? = nil) {
        guard let client else {
            showToast("Offline \u{2014} connect to the server to read cards on \(deviceReaderName)")
            return
        }
        guard !isReadingOnDevice, deviceReadingCardIds.isEmpty else { return }
        guard !isWorkLaneBusy else {
            showToast("Wait for the current server job to finish first")
            return
        }

        let scope = (batch ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        let items = Dictionary((state.identityQueue?.items ?? []).map { ($0.id, $0) }, uniquingKeysWith: { first, _ in first })
        let targets = state.cards.filter { card in
            let item = items[card.id]
            guard !card.hasPositionConflict, !CardLogic.isRescan(card),
                  card.gradeReview?.action != "verify", !macReadPending(for: card.id),
                  sharedImageIssue(for: card) == nil, card.readBy != "hand",
                  scope.isEmpty || card.batch == scope, Self.canRead(item, staging: staging) else {
                return false
            }
            return staging ? (cardID.map { $0 == card.id } ?? (item?.status == .waiting)) : card.unread
        }
        guard !targets.isEmpty else {
            showToast(cardID == nil ? "No unread cards to read" : "Check the existing decision in Identify cards.")
            return
        }

        let deviceName = deviceReaderName
        isReadingOnDevice = true
        deviceReadProgress = (0, targets.count, 0, 0)

        deviceReadTask?.cancel()
        deviceReadTask = Task { [weak self] in
            guard let self, self.isCurrent(client) else { return }
            defer {
                if self.isCurrent(client) {
                    self.isReadingOnDevice = false
                    self.deviceReadProgress = nil
                    self.deviceReadTask = nil
                }
            }

            if self.guideMatcher == nil {
                await self.fetchGuide(notify: false)
            }

            guard self.isCurrent(client) else { return }
            let matcher = self.guideMatcher
            let engine = self.visionEngine, read = self.deviceReader
            let cardsSnapshot = self.keptCards
            let ownedSets = Self.ownedSetIds(from: cardsSnapshot)

            var done = 0
            var identified = 0
            var reviewed = 0
            var skipped = 0
            var lastError: String?

            for card in targets {
                if Task.isCancelled || !self.isCurrent(client) { break }
                guard let (frontData, backData) = await self.deviceReadImages(card, client: client) else {
                    if Task.isCancelled || !self.isCurrent(client) { break }
                    skipped += 1
                    done += 1
                    self.deviceReadProgress = (done, targets.count, identified, skipped)
                    lastError = "One or more scans changed or could not be loaded."
                    continue
                }

                let reading = await Task.detached(priority: .userInitiated) {
                    await read(frontData, backData, matcher, engine, cardsSnapshot, ownedSets, deviceName)
                }.value

                if Task.isCancelled || !self.isCurrent(client) { break }

                do {
                    let outcome = try await self.saveReading(reading, for: card, item: items[card.id],
                                                            staging: staging, client: client)
                    switch outcome {
                    case .identified: identified += 1
                    case .review: reviewed += 1
                    case .unreadable: skipped += 1
                    }
                } catch {
                    skipped += 1
                    lastError = "\(card.id) · \(error.localizedDescription)"
                }

                guard self.isCurrent(client) else { return }
                done += 1
                self.deviceReadProgress = (done, targets.count, identified, skipped)
            }

            guard self.isCurrent(client) else { return }
            let wasCancelled = Task.isCancelled
            await self.refresh()
            guard self.isCurrent(client) else { return }

            if staging || reviewed > 0 || lastError != nil {
                let saved = !staging ? "\(identified) identified. " : ""
                let note = lastError.map { " \($0)" } ?? ""
                self.showToast("\(wasCancelled ? "Stopped. " : "")\(saved)\(reviewed) saved for review. \(skipped) skipped.\(note)")
            } else if wasCancelled {
                self.showToast("Stopped after reading \(identified) of \(done) cards on \(deviceName)")
            } else if identified == targets.count {
                self.showToast("Read \(Activity.cards(identified)) on \(deviceName)")
            } else if identified > 0 {
                self.showToast("Read \(identified) of \(targets.count) cards on \(deviceName) (\(skipped) left for the server)")
            } else {
                self.showToast("Could not read \(Activity.cards(targets.count)) on \(deviceName) \u{2014} left for the server")
            }
        }
    }

    /// Stops an active on-device fallback reading batch. Cards already read stay saved on the server.
    public func cancelDeviceRead() {
        deviceReadTask?.cancel()
    }

    /// The server may have saved the warning before the reply was lost.
    /// Check first. A retry reads stored pixels only and cannot deliver a weaker match.
    public func retryPairReview(_ id: String) async {
        guard let saved = unsavedPairReviews[id], let client, !isReadingOnDevice,
              !deviceReadingCardIds.contains(id), !isWorkLaneBusy else { return }
        let source = collectionSource
        let previous = snapshotGeneration
        let request = refreshGeneration + 1
        await refresh()
        guard isCurrent(client), source == collectionSource, !Task.isCancelled,
              refreshGeneration == request, snapshotGeneration != previous, connectionStatus.isOnline,
              unsavedPairReviews[id] == saved, !isWorkLaneBusy else { return }
        guard let card = card(withId: id), card.imageStamp == saved.imageStamp,
              card.frontFile == saved.frontFile, card.backFile == saved.backFile,
              card.editVersion == saved.editVersion, card.deviceReviewVersion == saved.deviceReviewVersion,
              card.pendingMatch == saved.pending, card.cardCode.isEmpty else {
            showToast("The pair changed. Check both scans before continuing.")
            return
        }
        _ = await readCardOnDevice(id)
    }

    /// Reads one card directly on this iPhone, iPad, or Mac and saves the result to the server.
    @discardableResult
    public func readCardOnDevice(_ cardId: String) async -> Bool {
        guard let client else {
            showToast("Offline \u{2014} connect to the server to read a card")
            return false
        }
        guard let card = card(withId: cardId), !card.hasPositionConflict else { return false }
        if let issue = sharedImageIssue(for: card) {
            showToast(issue)
            return false
        }
        guard !isReadingOnDevice, !deviceReadingCardIds.contains(cardId) else { return false }
        let item = state.identityQueue?.items.first { $0.id == cardId }
        if card.readBy == "hand" {
            showToast("This card was edited by hand \u{2014} edit details to change it")
            return false
        }
        if macReadPending(for: cardId) {
            showToast("Check Jobs and refresh before starting another read.")
            return false
        }
        if card.gradeReview?.action == "verify"
            || (card.pendingMatch && card.readWarning?.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty == false) {
            showToast("Check both scans before reading this card again.")
            return false
        }

        guard Self.canRead(item, staging: false) else {
            showToast("Check the existing decision in Identify cards.")
            return false
        }
        deviceReadingCardIds.insert(cardId)
        defer { if isCurrent(client) { deviceReadingCardIds.remove(cardId) } }

        if guideMatcher == nil {
            await fetchGuide(notify: false)
        }

        guard isCurrent(client) else { return false }
        let deviceName = deviceReaderName
        let matcher = guideMatcher
        let engine = visionEngine, read = deviceReader
        let cardsSnapshot = keptCards
        let ownedSets = Self.ownedSetIds(from: cardsSnapshot)

        guard let (frontData, backData) = await deviceReadImages(card, client: client) else {
            if isCurrent(client) { showToast("A scan changed or could not be loaded. Check both sides before reading.") }
            return false
        }

        let reading = await Task.detached(priority: .userInitiated) {
            await read(frontData, backData, matcher, engine, cardsSnapshot, ownedSets, deviceName)
        }.value

        guard isCurrent(client), !Task.isCancelled else { return false }
        do {
            let result = try await saveReading(reading, for: card, item: item, staging: false, client: client)
            guard isCurrent(client) else { return false }
            if case .unreadable = result {
                showToast("Could not read this card on \(deviceName)")
                return false
            }
            await refresh()
            guard isCurrent(client) else { return false }
            guard case .identified(let updated) = result else {
                showToast(card.pendingMatch ? "Review both scans in Matches." : "Review both scans in Identify cards.")
                return false
            }
            let label = [updated.year, updated.brand, updated.cardNumber.isEmpty ? "" : "#\(updated.cardNumber)", updated.player]
                .filter { !$0.isEmpty }
                .joined(separator: " ")
            showToast("Read on \(deviceName): \(label)")
            return true
        } catch {
            // A conflict response may itself have created a server-side review draft.
            if isCurrent(client), !Task.isCancelled { await refresh() }
            showError(error, from: client)
            return false
        }
    }

    private static func canRead(_ item: IdentityItem?, staging: Bool) -> Bool {
        guard let item else { return !staging }
        return item.canRead && item.checkPair != true && item.status != .later
            && (staging || (item.status == .waiting && !item.read))
    }

    private enum ReadOutcome { case identified(Card), review, unreadable }

    /// Capture both versions before OCR. A refresh can change a draft without
    /// changing the catalogue row. A dispute must go to review before testing
    /// whether the reader supplied enough fields for a catalogue identity.
    private func saveReading(_ reading: DeviceCardReading, for card: Card, item: IdentityItem?,
                             staging: Bool, client: APIClient) async throws -> ReadOutcome {
        @MainActor func checkSnapshot() throws {
            guard isCurrent(client), !Task.isCancelled else { throw CancellationError() }
            guard self.card(withId: card.id) == card, !macReadPending(for: card.id),
                  card.gradeReview?.action != "verify", sharedImageIssue(for: card) == nil,
                  state.identityQueue?.items.first(where: { $0.id == card.id }) == item else {
                throw APIError.httpError(409, "This card changed during reading. Refresh and check both scans.")
            }
        }
        try checkSnapshot()
        if reading.disputesPair(on: card) {
            guard card.cardCode.isEmpty, item?.read != true else {
                throw APIError.httpError(409, "The scans disagree. Check both sides before changing the saved identity.")
            }
            // A rejected or interrupted request must not permit a subsequent
            // weaker reading to fall through to a direct identity or grade.
            unsavedPairReviews[card.id] = UnsavedPairReview(
                imageStamp: card.imageStamp,
                frontFile: card.frontFile,
                backFile: card.backFile,
                pending: card.pendingMatch,
                editVersion: card.editVersion,
                deviceReviewVersion: card.deviceReviewVersion,
                readBy: reading.readBy.trimmingCharacters(in: .whitespacesAndNewlines)
            )
            try await client.submitDeviceReview(card, item: item, reading: reading, validate: checkSnapshot)
            guard isCurrent(client) else { throw CancellationError() }
            unsavedPairReviews[card.id] = nil
            return .review
        }
        guard unsavedPairReviews[card.id] == nil else {
            throw APIError.httpError(409, "A previous pair review was not saved. Check both scans before continuing.")
        }
        guard reading.hasReviewEvidence else { return .unreadable }
        if staging || (!reading.isIdentifiable && !reading.suggestions.isEmpty && item != nil) {
            guard let item, !item.version.isEmpty, card.cardCode.isEmpty else {
                throw APIError.httpError(409, "Refresh before saving these suggestions.")
            }
            let result = try await client.decideIdentity(item, decision: .stage(reading))
            guard !result.confirmed, result.activityID?.isEmpty == false else {
                throw APIError.decodeError("The library did not acknowledge this review. Refresh and check the card.")
            }
            return .review
        }
        guard reading.isIdentifiable else { return .unreadable }
        let updated = try await client.submitDeviceRead(card.id, reading: reading, version: card.editVersion)
        guard updated.id == card.id, !updated.cardCode.isEmpty, updated.readBy != "hand" else {
            throw APIError.httpError(409, "The library did not confirm an identity. Refresh and review this card.")
        }
        try checkSnapshot()
        guard await invalidateRotatedImages(updated, reading, client) else { throw CancellationError() }
        try checkSnapshot()
        replaceCard(updated)
        return .identified(updated)
    }

    /// One-sided cards are legitimate. A missing response for one side of a known pair is not.
    func deviceReadImages(_ card: Card, client: APIClient) async -> (Data?, Data?)? {
        guard isCurrent(client), card == self.card(withId: card.cardId), !Task.isCancelled,
              !macReadPending(for: card.id), card.gradeReview?.action != "verify" else { return nil }
        let front = await fetchScanBytesForReading(card.frontFile, client: client)
        let back = await fetchScanBytesForReading(card.backFile, client: client)
        guard isCurrent(client), card == self.card(withId: card.cardId), !Task.isCancelled,
              !macReadPending(for: card.id), card.frontFile.isEmpty || front != nil, card.backFile.isEmpty || back != nil,
              front != nil || back != nil else { return nil }
        return (front, back)
    }

    private func fetchScanBytesForReading(_ relativePath: String, client: APIClient) async -> Data? {
        guard isCurrent(client), !relativePath.isEmpty else { return nil }
        let key = imageCacheKey(relativePath)
        do {
            guard let fetched = try await client.fetchImageData(relativePath: relativePath, width: 1600).data,
                  !fetched.isEmpty, key == imageCacheKey(relativePath) else { return nil }
            return fetched
        } catch is URLError {
            // A connection failure can use this scan's cached copy. An explicit HTTP refusal cannot.
        } catch {
            return nil
        }
        for width: Int? in [1600, 900, nil, 360] {
            if let hit = await cache.cachedImage(relativePath: key, width: width),
               !hit.data.isEmpty, key == imageCacheKey(relativePath) {
                return hit.data
            }
        }
        return nil
    }

    private func invalidateRotatedImages(_ card: Card, _ reading: DeviceCardReading, _ client: APIClient) async -> Bool {
        var sides = [String]()
        if reading.frontRotationCW != 0 { sides.append("front") }
        if reading.backRotationCW != 0 { sides.append("back") }
        return await invalidateScanImages(card, sides: sides, client: client)
    }

    static func ownedSetIds(from cards: [Card]) -> Set<String> {
        Set(cards.compactMap { card in
            let year = card.year.trimmingCharacters(in: .whitespaces)
            let brand = card.brand.trimmingCharacters(in: .whitespaces)
            return (!year.isEmpty && !brand.isEmpty) ? GuideSet.id(year: year, brand: brand) : nil
        })
    }

    // MARK: - On-Device Vision Index (Card Show Mode)

    public func refreshVisionIndexStats() async {
        let source = scanSource
        await visionEngine.selectSource(source)
        guard source == scanSource, !Task.isCancelled else { return }
        let stats = await visionEngine.stats(for: keptCards, cache: cache)
        guard source == scanSource, !Task.isCancelled else { return }
        visionIndexStats = stats
    }

    public func indexOfflineVisionPrints() {
        visionIndexTask?.cancel()
        let cardsSnapshot = keptCards
        let cacheRef = cache
        let engineRef = visionEngine
        let source = scanSource

        isIndexingVision = true
        visionIndexProgress = (0, max(1, visionIndexStats.totalCachedCount))

        let onProgress: @Sendable (Int, Int) -> Void = { [weak self] done, total in
            guard let store = self else { return }
            Task { @MainActor in
                guard store.isIndexingVision, store.scanSource == source else { return }
                store.visionIndexProgress = (done, total)
            }
        }

        visionIndexTask = Task { [weak self] in
            guard !Task.isCancelled else { return }
            await engineRef.selectSource(source)
            let stats = await engineRef.indexThumbnails(
                for: cardsSnapshot, cache: cacheRef, progress: onProgress
            )
            guard let self, !Task.isCancelled, self.scanSource == source else { return }
            self.visionIndexStats = stats
            self.isIndexingVision = false
            self.visionIndexProgress = nil
            if stats.totalCachedCount == 0 {
                self.showToast("Download offline thumbnails first to index Card Show prints")
            } else {
                self.showToast("Indexed \(stats.indexedCount) offline Neural Engine card prints")
            }
        }
    }

    public func cancelOfflineVisionIndexing() {
        visionIndexTask?.cancel()
        visionIndexTask = nil
        isIndexingVision = false
        visionIndexProgress = nil
    }
}
