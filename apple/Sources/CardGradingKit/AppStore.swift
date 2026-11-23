import Foundation
import ImageIO
import SwiftUI
import UniformTypeIdentifiers

public enum AppTab: String, CaseIterable, Identifiable, Sendable {
    case home
    case scan
    case cards
    case sets
    case tools

    public var id: String { rawValue }

    public var title: String {
        switch self {
        case .home: "Discover"
        case .scan: "Scan"
        case .cards: "Cards"
        case .sets: "Sets"
        case .tools: "Tools"
        }
    }

    public var systemImage: String {
        switch self {
        case .home: "sparkles"
        case .scan: "scanner"
        case .cards: "rectangle.grid.2x2"
        case .sets: "books.vertical"
        case .tools: "wrench.and.screwdriver"
        }
    }
}

public enum ConnectionStatus: Equatable, Sendable {
    case connecting
    case online
    case offline(String)

    public var isOnline: Bool {
        if case .online = self { return true }
        return false
    }
}

@MainActor
public final class AppStore: ObservableObject {
    // MARK: - Server & Offline State

    @Published public var serverURLString: String {
        didSet { defaults.set(serverURLString, forKey: Keys.serverURL) }
    }
    @Published public var authToken: String {
        didSet { defaults.set(authToken, forKey: Keys.authToken) }
    }
    @Published public private(set) var connectionStatus: ConnectionStatus = .connecting
    @Published public private(set) var lastSyncedAt: Date?
    @Published public private(set) var cacheStats: CacheStats = .empty
    @Published public private(set) var prefetchProgress: (done: Int, total: Int)?

    // MARK: - Core Library Data

    @Published public internal(set) var state: AppState = .empty
    @Published public private(set) var scanners: [ScannerInfo] = []
    @Published public private(set) var scannersLoaded: Bool = false
    @Published public private(set) var isLoadingScanners: Bool = false
    @Published public private(set) var isCheckingReader: Bool = false
    @Published public private(set) var job: JobStatus?
    @Published public var dismissedJobNumber: Int = 0
    @Published public private(set) var pollDisconnected: Bool = false
    @Published public var imageVersions: [String: Int] = [:]

    // MARK: - Navigation & Filters

    @Published public var selectedTab: AppTab = .home
    @Published public var searchText: String = ""
    @Published public var selectedCardBatch: String = ""
    @Published public var selectedFilter: CardFilter = .all
    @Published public var selectedSort: CardSort = .scan
    @Published public var activeSetFilter: ActiveSetFilter?
    @Published public var toolsBatch: String = ""

    // MARK: - Persisted Scan / Tools Inputs

    @Published public var scanBatch: String {
        didSet { defaults.set(scanBatch, forKey: Keys.scanBatch) }
    }
    @Published public var scanResolution: Int {
        didSet { defaults.set(scanResolution, forKey: Keys.scanResolution) }
    }
    @Published public var selectedDevice: String {
        didSet { defaults.set(selectedDevice, forKey: Keys.selectedDevice) }
    }
    @Published public var scanFullArea: Bool = false
    @Published public var scanFlip: Bool = false
    @Published public var scanSecondLook: Bool = false
    @Published public var scanSingleSided: Bool = false
    @Published public var importFolder: String {
        didSet { defaults.set(importFolder, forKey: Keys.importFolder) }
    }
    @Published public var backupFolder: String {
        didSet { defaults.set(backupFolder, forKey: Keys.backupFolder) }
    }

    // MARK: - On-Device Vision State

    @Published public private(set) var visionIndexStats: OnDeviceIndexStats = .empty
    @Published public private(set) var isIndexingVision: Bool = false
    @Published public private(set) var visionIndexProgress: (done: Int, total: Int)?

    // MARK: - Set Lists Kept on the Device

    /// What is known of the set lists and prices that the device keeps; `nil` when it keeps none.
    @Published public private(set) var guideInfo: GuideInfo?
    /// Finds a photographed card in those lists; `nil` when the device keeps none.
    @Published public private(set) var guideMatcher: GuideMatcher?
    @Published public private(set) var isFetchingGuide: Bool = false
    /// Why the lists could not be fetched; "" when nothing is wrong.
    @Published public private(set) var guideNote: String = ""
    /// The set that the owner is looking through at a table (see `GuideSet.id`); "" for none.
    @Published public var lookingThroughSet: String {
        didSet { defaults.set(lookingThroughSet, forKey: Keys.lookingThroughSet) }
    }

    // MARK: - Captures That Wait for the Mac

    /// The captures that are kept on the device until the Mac has taken them in, the oldest first.
    @Published public private(set) var waitingCaptures: [QueuedCapture] = []
    @Published public private(set) var isUploadingCaptures: Bool = false
    /// The capture that is being sent right now.
    @Published public private(set) var uploadingCaptureId: String = ""
    /// Why captures are waiting, in a few words; "" when none are, or they are on their way.
    @Published public private(set) var uploadNote: String = ""

    // MARK: - Toast / Feedback

    @Published public private(set) var toastMessage: String?

    public let cache: OfflineCache
    public let guideStore: OfflineGuideStore
    public let uploadQueue: UploadQueue
    public let visionEngine = OnDeviceVisionEngine()
    private let defaults: UserDefaults
    private var uploadTask: Task<Void, Never>?
    private var uploadRetryTask: Task<Void, Never>?
    private var didBootstrap: Bool = false
    private var lastRefreshAt: Date = .distantPast
    /// How long until the next look whether the Mac can take the waiting captures (seconds).
    private var uploadRetryDelay: Double = AppStore.firstUploadRetry
    private static let firstUploadRetry: Double = 20
    private static let longestUploadRetry: Double = 90
    private var pollTask: Task<Void, Never>?
    private var toastTask: Task<Void, Never>?
    private var prefetchTask: Task<Void, Never>?
    private var visionIndexTask: Task<Void, Never>?
    private var pollErrors: Int = 0
    private var pollTicks: Int = 0

    private enum Keys {
        static let serverURL = "cardgrading.serverURL"
        static let authToken = "cardgrading.authToken"
        static let scanBatch = "cardgrading.scanBatch"
        static let scanResolution = "cardgrading.scanResolution"
        static let selectedDevice = "cardgrading.selectedDevice"
        static let importFolder = "cardgrading.importFolder"
        static let backupFolder = "cardgrading.backupFolder"
        static let lookingThroughSet = "cardgrading.lookingThroughSet"
    }

    public static let defaultNASServerURL = "http://192.168.4.226:8765"

    public init(
        defaultServerURL: String = AppStore.defaultNASServerURL,
        cache: OfflineCache = OfflineCache(),
        guideStore: OfflineGuideStore = OfflineGuideStore(),
        uploadQueue: UploadQueue = UploadQueue(),
        userDefaults: UserDefaults = .standard
    ) {
        self.cache = cache
        self.guideStore = guideStore
        self.uploadQueue = uploadQueue
        self.defaults = userDefaults
        self.lookingThroughSet = userDefaults.string(forKey: Keys.lookingThroughSet) ?? ""
        let storedURL = userDefaults.string(forKey: Keys.serverURL)
        #if os(iOS)
        if let storedURL, storedURL == "http://localhost:8765" || storedURL == "http://127.0.0.1:8765" {
            self.serverURLString = defaultServerURL
        } else {
            self.serverURLString = storedURL ?? defaultServerURL
        }
        #else
        self.serverURLString = storedURL ?? defaultServerURL
        #endif
        self.authToken = userDefaults.string(forKey: Keys.authToken) ?? ""
        self.scanBatch = userDefaults.string(forKey: Keys.scanBatch) ?? ""
        let storedRes = userDefaults.integer(forKey: Keys.scanResolution)
        self.scanResolution = storedRes > 0 ? storedRes : 300
        self.selectedDevice = userDefaults.string(forKey: Keys.selectedDevice) ?? ""
        self.importFolder = userDefaults.string(forKey: Keys.importFolder) ?? ""
        self.backupFolder = userDefaults.string(forKey: Keys.backupFolder) ?? ""
    }

    public var isRemoteServer: Bool {
        guard let host = APIClient.normalizeURLString(serverURLString)?.host?.lowercased() else {
            return false
        }
        return host != "127.0.0.1" && host != "localhost" && host != "::1"
    }

    public var client: APIClient? {
        guard let url = APIClient.normalizeURLString(serverURLString) else { return nil }
        return APIClient(baseURL: url, token: authToken)
    }

    public var isJobRunning: Bool {
        job?.isRunning == true
    }

    public var shouldShowJobBanner: Bool {
        guard let job else { return false }
        return job.isRunning || job.number != dismissedJobNumber
    }

    // MARK: - Derived Views

    public var keptCards: [Card] {
        state.cards.filter { !CardLogic.isRescan($0) }
    }

    public var submissionQueueCards: [Card] {
        keptCards.filter { CardLogic.triageStatus(of: $0) == .submit }
    }

    /// The cards the server wants scanned once more, most worth the trouble first.
    public var closerLookCards: [Card] {
        CardLogic.closerLookOrder(state.cards)
    }

    public var batches: [String] {
        var seen: Set<String> = []
        var ordered: [String] = []
        for card in state.cards where !card.batch.isEmpty {
            if seen.insert(card.batch).inserted {
                ordered.append(card.batch)
            }
        }
        return ordered
    }

    public var filteredCards: [Card] {
        CardLogic.filterAndSort(
            cards: state.cards,
            search: searchText,
            batch: selectedCardBatch,
            filter: selectedFilter,
            sort: selectedSort,
            activeSet: activeSetFilter
        )
    }

    public var setAsideCards: [Card] {
        state.cards
            .filter(CardLogic.isToSetAside)
            .sorted { a, b in
                if a.scannedAt != b.scannedAt { return a.scannedAt > b.scannedAt }
                return (a.loadPlace ?? 0) < (b.loadPlace ?? 0)
            }
    }

    public var lastLoadCards: [Card] {
        guard let newest = state.cards.max(by: { $0.scannedAt < $1.scannedAt }), !newest.scannedAt.isEmpty else {
            return []
        }
        let key = CardLogic.loadKey(newest)
        return state.cards
            .filter { CardLogic.loadKey($0) == key }
            .sorted { ($0.loadPlace ?? 0) < ($1.loadPlace ?? 0) }
    }

    // The library's totals and the submission's sums are the server's own figures.

    /// The library's value as the server adds it up; `nil` when the server does not say.
    public var libraryValue: Double? {
        state.totals.flatMap { CardLogic.amount($0.value) }
    }

    public var libraryCardCount: Int {
        state.totals?.cards ?? keptCards.count
    }

    public var submissionCount: Int {
        state.submission?.cards ?? submissionQueueCards.count
    }

    /// What the queued submission nets after fees, by the server's sums; `nil` when the server does not say.
    public var submissionNet: Double? {
        state.submission.flatMap { CardLogic.amount($0.net) }
    }

    public var needsLookCount: Int {
        state.cards.filter(\.needsLook).count
    }

    public var undecidedDuplicatesCount: Int {
        state.cards.filter(CardLogic.isUndecidedDuplicate).count
    }

    public var worthGradingCount: Int {
        keptCards.filter(\.worthGrading).count
    }

    public var unreadCount: Int {
        state.cards.filter(\.unread).count
    }

    public var availableRarities: [String] {
        Array(Set(CardLogic.starterRarities + state.cards.map(\.rarity).filter { !$0.isEmpty })).sorted()
    }

    public var availableCategories: [String] {
        Array(Set(CardLogic.starterCategories + state.cards.map(\.category).filter { !$0.isEmpty })).sorted()
    }

    public func card(withId id: String) -> Card? {
        state.cards.first { $0.cardId == id }
    }

    // MARK: - Navigation Helpers

    public func showCards(
        filter: CardFilter,
        search: String = "",
        batch: String = "",
        sort: CardSort? = nil,
        setFilter: ActiveSetFilter? = nil
    ) {
        selectedFilter = filter
        searchText = search
        selectedCardBatch = batch
        if let sort { selectedSort = sort }
        activeSetFilter = setFilter
        selectedTab = .cards
    }

    public func showToast(_ text: String) {
        toastMessage = text
        toastTask?.cancel()
        toastTask = Task {
            try? await Task.sleep(for: .seconds(4.2))
            if !Task.isCancelled {
                toastMessage = nil
            }
        }
    }

    // MARK: - Boot, Refresh & Offline Cache

    public func bootstrap() async {
        if let cached = await cache.loadSnapshot() {
            state = cached.state
            lastSyncedAt = cached.savedAt
            if scanBatch.isEmpty {
                scanBatch = batches.last ?? "box01"
            }
        }
        cacheStats = await cache.stats()
        await loadKeptGuide()
        waitingCaptures = await uploadQueue.captures()
        await refreshVisionIndexStats()
        await refresh()
        didBootstrap = true
        await refreshVisionIndexStats()
        if connectionStatus.isOnline && state.scanner {
            await loadScanners(notify: false)
        }
    }

    /// The app is in front again: look whether the Mac is in reach. A look that finds it brings
    /// the set lists up to date and sends the captures that were waiting (see `refresh`).
    public func cameToFront() async {
        guard didBootstrap, Date().timeIntervalSince(lastRefreshAt) > 5 else { return }
        await refresh()
    }

    public func connect(to urlString: String, token: String? = nil) async -> Bool {
        serverURLString = urlString
        if let token { authToken = token }
        await refresh()
        if connectionStatus.isOnline && state.scanner {
            await loadScanners(notify: false)
        }
        return connectionStatus.isOnline
    }

    public func testConnection(urlString: String, token: String = "") async throws -> PingInfo {
        guard let url = APIClient.normalizeURLString(urlString) else {
            throw APIError.invalidURL(urlString)
        }
        return try await APIClient(baseURL: url, token: token).ping()
    }

    public func refresh() async {
        guard let client else {
            connectionStatus = .offline("Invalid server address")
            return
        }
        lastRefreshAt = Date()
        do {
            let fetched = try await client.fetchState()
            state = fetched
            connectionStatus = .online
            pollErrors = 0
            pollDisconnected = false
            lastSyncedAt = Date()

            if scanBatch.isEmpty {
                scanBatch = batches.last ?? "box01"
            }
            if !batches.contains(selectedCardBatch) {
                selectedCardBatch = ""
            }
            if !batches.contains(toolsBatch) {
                toolsBatch = ""
            }

            await cache.saveSnapshot(fetched, serverURL: serverURLString)
            cacheStats = await cache.stats()
            updateJob(fetched.job)
            // the Mac is in reach: bring the set lists up to date, and send what was waiting for it
            if !fetched.guideVersion.isEmpty, fetched.guideVersion != guideInfo?.version, !isFetchingGuide {
                Task { await fetchGuide() }
            }
            uploadRetryDelay = Self.firstUploadRetry
            uploadNote = failedCapturesNote
            uploadWaitingCaptures()
        } catch {
            let msg = error.localizedDescription
            connectionStatus = .offline(msg)
            if state.cards.isEmpty, let cached = await cache.loadSnapshot() {
                state = cached.state
                lastSyncedAt = cached.savedAt
            }
            if hasCapturesToSend {
                uploadNote = Self.outOfReachNote
                scheduleUploadRetry()
            }
        }
    }

    // MARK: - Set Lists Kept on the Device

    /// `true` when the lists on the device are the server's, `false` when the server has others,
    /// `nil` when the server does not say (offline, or a server that sends no lists).
    public var guideIsCurrent: Bool? {
        guard connectionStatus.isOnline, !state.guideVersion.isEmpty else { return nil }
        return state.guideVersion == guideInfo?.version
    }

    private func loadKeptGuide() async {
        guard let kept = await guideStore.load() else { return }
        guideInfo = kept.info
        let guide = kept.guide
        guideMatcher = await Task.detached(priority: .userInitiated) { GuideMatcher(guide: guide) }.value
    }

    /// Fetches the set lists and prices from the server and keeps them in place of the ones before.
    public func fetchGuide(notify: Bool = false) async {
        guard let client else {
            if notify { showToast("Connect to your Mac first") }
            return
        }
        guard !isFetchingGuide else { return }
        isFetchingGuide = true
        defer { isFetchingGuide = false }
        do {
            let data = try await client.fetchGuideData()
            let saved = try await guideStore.save(data, serverURL: serverURLString)
            guideInfo = saved.info
            let guide = saved.guide
            guideMatcher = await Task.detached(priority: .userInitiated) { GuideMatcher(guide: guide) }.value
            guideNote = ""
            if notify {
                showToast("Set lists saved: \(saved.info.cards.formatted()) cards of \(saved.info.sets) sets")
            }
        } catch APIError.httpError(404, _) {
            guideNote = "The server on this Mac does not send set lists yet. They come with its next update."
            if notify { showToast(guideNote) }
        } catch {
            guideNote = "The set lists could not be fetched: \(error.localizedDescription)"
            if notify { showToast(guideNote) }
        }
    }

    // MARK: - Captures That Wait for the Mac

    private static let outOfReachNote = "The Mac is out of reach. Uploading starts by itself when it is back."

    public var waitingCardCount: Int {
        waitingCaptures.reduce(0) { $0 + $1.cards.count }
    }

    /// Captures that are to be sent as soon as the Mac can take them: those that did not fail.
    private var hasCapturesToSend: Bool {
        waitingCaptures.contains { $0.failure.isEmpty }
    }

    /// What is said of the captures that stay because their upload failed; "" when none did.
    private var failedCapturesNote: String {
        let failed = waitingCaptures.filter { !$0.failure.isEmpty }.count
        if failed == 0 { return "" }
        return failed == 1
            ? "1 capture could not be uploaded. It is kept here."
            : "\(failed) captures could not be uploaded. They are kept here."
    }

    /// Keeps a capture on the device and uploads it as soon as the Mac can take it: at once when
    /// it is in reach and idle. Returns whether the capture was kept.
    public func keepCapture(
        batch: String,
        cards: [CapturedCard],
        singleSided: Bool,
        secondLook: Bool
    ) async -> Bool {
        let trimmed = batch.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { showToast("Enter a box name first"); return false }
        do {
            try await uploadQueue.add(batch: trimmed, cards: cards, singleSided: singleSided, secondLook: secondLook)
        } catch {
            showToast(error.localizedDescription)
            return false
        }
        scanBatch = trimmed
        waitingCaptures = await uploadQueue.captures()
        if connectionStatus.isOnline {
            uploadWaitingCaptures()
        } else {
            uploadNote = Self.outOfReachNote
            showToast("Saved on this device. It uploads when the Mac is in reach.")
            scheduleUploadRetry()
        }
        return true
    }

    /// Sends the waiting captures, the oldest first and one job at a time. With `retryFailed`
    /// (the owner pressed "Upload Now") the ones that failed before are tried again too.
    public func uploadWaitingCaptures(retryFailed: Bool = false) {
        guard uploadTask == nil, let client else { return }
        guard retryFailed ? !waitingCaptures.isEmpty : hasCapturesToSend else { return }
        // the server runs one job at a time: while it runs another, its end brings the app back here
        if let running = job, running.isRunning, !waitingCaptures.contains(where: { $0.id == running.uploadId }) {
            uploadNote = "The Mac is busy with \u{201C}\(running.name)\u{201D}. Uploading starts when that is done."
            return
        }
        uploadRetryTask?.cancel()
        uploadRetryTask = nil
        isUploadingCaptures = true
        uploadNote = ""
        let queue = uploadQueue
        uploadTask = Task { [weak self] in
            let stop = await UploadQueueRunner.run(
                queue: queue, transport: client, retryFailed: retryFailed
            ) { [weak self] event in
                await self?.uploadQueueReported(event)
            }
            await self?.uploadsStopped(stop)
        }
    }

    private func uploadQueueReported(_ event: UploadQueueEvent) async {
        switch event {
        case .sending(let capture):
            uploadingCaptureId = capture.id
        case .job(let status):
            job = status   // the banner shows the upload's job as it shows any other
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
                ? "The Mac is busy. Uploading starts when it is done."
                : "The Mac is busy (\(what)). Uploading starts when that is done."
            scheduleUploadRetry()
        }
    }

    /// Looks again in a while whether the Mac can take the waiting captures: a look that finds it
    /// in reach and idle sends them (see `refresh`), one that does not asks for the next look.
    /// The looks come further apart while nothing changes, up to a minute and a half.
    private func scheduleUploadRetry() {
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
        guard capture.id != uploadingCaptureId else {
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

    // MARK: - Image Loading & Offline Prefetch

    public func loadImageData(relativePath: String, width: Int?, forceRefresh: Bool = false) async -> Data? {
        guard !relativePath.isEmpty else { return nil }
        let cached = await cache.cachedImage(relativePath: relativePath, width: width)
        if !forceRefresh, let cached, !connectionStatus.isOnline {
            return cached.data
        }
        if !forceRefresh, let cached, width != nil {
            // Fast path: return cached thumbnail immediately, then silently revalidate ETag only if needed.
            return cached.data
        }
        guard let client else { return cached?.data }
        do {
            let fetched = try await client.fetchImageData(
                relativePath: relativePath,
                width: width,
                etag: forceRefresh ? nil : cached?.etag
            )
            if let data = fetched.data {
                await cache.saveImage(data, etag: fetched.etag, relativePath: relativePath, width: width)
                return data
            }
            return cached?.data
        } catch {
            return cached?.data
        }
    }

    private static func cornerCacheKey(cardId: String, side: String, corner: CornerPosition) -> String {
        "corner/\(cardId)/\(side)/\(corner.rawValue)"
    }

    private func invalidateCornerImages(cardId: String, sides: [String]) async {
        for side in sides {
            for corner in CornerPosition.allCases {
                let key = Self.cornerCacheKey(cardId: cardId, side: side, corner: corner)
                await cache.invalidateImage(relativePath: key)
            }
        }
    }

    public func loadCornerImageData(
        cardId: String,
        side: String,
        corner: CornerPosition,
        forceRefresh: Bool = false
    ) async -> Data? {
        guard !cardId.isEmpty else { return nil }
        let key = Self.cornerCacheKey(cardId: cardId, side: side, corner: corner)
        let cached = await cache.cachedImage(relativePath: key, width: nil)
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
            if let data = fetched.data {
                await cache.saveImage(data, etag: fetched.etag, relativePath: key, width: nil)
                return data
            }
            return cached?.data
        } catch {
            return cached?.data
        }
    }

    public func loadInspectGeometry(cardId: String) async -> CardInspectGeometry? {
        guard !cardId.isEmpty, let client else { return nil }
        do {
            return try await client.fetchInspectGeometry(cardId)
        } catch {
            return nil
        }
    }

    /// The submission CSV as the server writes it; `nil` when it could not be fetched.
    /// There is no CSV made on the device to fall back on: a failed export is said.
    public func exportSubmissionCSV(notify: Bool = true) async -> String? {
        guard let client else {
            if notify { showToast("Offline — connect to your Mac to export CSV") }
            return nil
        }
        do {
            return try await client.fetchSubmissionCSV()
        } catch {
            if notify { showToast("Could not export the PSA CSV: \(error.localizedDescription)") }
            return nil
        }
    }

    public func prefetchOfflineThumbnails() {
        guard let client else {
            showToast("Connect to your Mac first")
            return
        }
        prefetchTask?.cancel()
        let paths = keptCards.map(\.frontFile).filter { !$0.isEmpty }
        guard !paths.isEmpty else {
            showToast("No card images to download")
            return
        }
        prefetchProgress = (0, paths.count)
        prefetchTask = Task {
            var done = 0
            for path in paths {
                if Task.isCancelled { break }
                if await cache.cachedImage(relativePath: path, width: 360) == nil {
                    if let res = try? await client.fetchImageData(relativePath: path, width: 360),
                       let data = res.data {
                        await cache.saveImage(data, etag: res.etag, relativePath: path, width: 360)
                    }
                }
                done += 1
                if done == paths.count || done % 10 == 0 {
                    prefetchProgress = (done, paths.count)
                }
            }
            cacheStats = await cache.stats()
            await refreshVisionIndexStats()
            let finished = !Task.isCancelled
            prefetchProgress = nil
            if finished {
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
        await cache.clearAll()
        cacheStats = await cache.stats()
        await refreshVisionIndexStats()
        showToast("Offline cache cleared")
    }

    // MARK: - Job Polling

    public func updateJob(_ next: JobStatus?) {
        job = next
        pollTask?.cancel()
        pollTask = nil

        guard let next, next.isRunning else {
            pollDisconnected = false
            pollErrors = 0
            return
        }

        pollTask = Task {
            while !Task.isCancelled {
                try? await Task.sleep(for: .seconds(1))
                if Task.isCancelled { break }
                guard let client else { break }
                do {
                    let latest = try await client.fetchJob()
                    pollErrors = 0
                    pollDisconnected = false
                    pollTicks += 1
                    if let latest, latest.isRunning {
                        job = latest
                        if pollTicks % 5 == 0 {
                            await refresh()
                        }
                    } else {
                        await refresh()
                        break
                    }
                } catch {
                    pollErrors += 1
                    if pollErrors >= 3 {
                        pollDisconnected = true
                    }
                }
            }
        }
    }

    public func dismissJob() {
        if let job { dismissedJobNumber = job.number }
    }

    public func cancelJob() async {
        guard let client else { return }
        do {
            updateJob(try await client.cancelJob())
        } catch {
            showToast(error.localizedDescription)
        }
    }

    // MARK: - Scan / Import / Upload / Failed Scans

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
            updateJob(started)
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
            updateJob(started)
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

        // When talking to a remote backend (e.g. NAS container), upload scans from a local Mac folder via /api/upload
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
            updateJob(started)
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
            showToast("Uploading \(queued) card\(queued == 1 ? "" : "s") to NAS (\(batch))")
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
            updateJob(started)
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

    // MARK: - Card Edits

    private static let refreshFields: Set<String> = [
        "year", "brand", "card_number", "player", "duplicate",
        "value", "price_ungraded", "price_psa6", "price_psa7", "price_psa8", "price_psa9", "price_psa10",
        "triage",
    ]

    public func updateCard(_ cardId: String, changes: [String: String]) async -> Bool {
        guard let client else { showToast("Offline — connect to your Mac to edit"); return false }
        do {
            let updated = try await client.updateCard(cardId, changes: changes)
            replaceCard(updated)
            if changes.keys.contains(where: Self.refreshFields.contains) {
                await refresh()
            }
            return true
        } catch {
            showToast(error.localizedDescription)
            return false
        }
    }

    public func rotateCard(_ cardId: String, side: String, degrees: Int) async {
        guard let client else { showToast("Offline — connect to your Mac to edit"); return }
        do {
            let updated = try await client.rotateCard(cardId, side: side, degrees: degrees)
            let path = side == "front" ? updated.frontFile : updated.backFile
            if !path.isEmpty { await cache.invalidateImage(relativePath: path) }
            await invalidateCornerImages(cardId: cardId, sides: [side])
            imageVersions[cardId, default: 0] += 1
            replaceCard(updated)
            if CardLogic.isRescan(updated) || state.cards.contains(where: { $0.sameAs == cardId && CardLogic.isRescan($0) }) {
                await refresh()
            }
        } catch {
            showToast(error.localizedDescription)
        }
    }

    public func swapCard(_ cardId: String) async {
        guard let client else { showToast("Offline — connect to your Mac to edit"); return }
        do {
            let updated = try await client.swapCard(cardId)
            if !updated.frontFile.isEmpty { await cache.invalidateImage(relativePath: updated.frontFile) }
            if !updated.backFile.isEmpty { await cache.invalidateImage(relativePath: updated.backFile) }
            await invalidateCornerImages(cardId: cardId, sides: ["front", "back"])
            imageVersions[cardId, default: 0] += 1
            await refresh()
        } catch {
            showToast(error.localizedDescription)
        }
    }

    public func measureCard(_ cardId: String) async {
        guard let client else { showToast("Offline — connect to your Mac to measure"); return }
        do {
            let updated = try await client.measureCard(cardId)
            replaceCard(updated)
            if CardLogic.isRescan(updated) || state.cards.contains(where: { $0.sameAs == cardId && CardLogic.isRescan($0) }) {
                await refresh()
            }
            showToast("Condition re-measured")
        } catch {
            showToast(error.localizedDescription)
        }
    }

    public func deleteCard(_ cardId: String) async -> Bool {
        guard let client else { showToast("Offline — connect to your Mac to delete"); return false }
        do {
            _ = try await client.deleteCard(cardId)
            showToast("Deleted \(cardId)")
            await refresh()
            return true
        } catch {
            showToast(error.localizedDescription)
            return false
        }
    }

    public func setKeptApart(cards: [Card], value: String) async {
        guard let client, !cards.isEmpty else { return }
        do {
            if cards.count == 1 {
                let updated = try await client.updateCard(cards[0].cardId, changes: ["kept_apart": value])
                replaceCard(updated)
            } else {
                _ = try await client.setKeptApart(cardIds: cards.map(\.cardId), keptApart: value)
                await refresh()
            }
        } catch {
            showToast(error.localizedDescription)
        }
    }

    public func setTriage(cards: [Card], status: TriageStatus) async {
        guard !cards.isEmpty else { return }
        guard let client else {
            showToast("Offline — connect to your Mac to update triage")
            return
        }
        let ids = cards.map(\.cardId)
        do {
            _ = try await client.setTriage(cardIds: ids, triage: status.rawValue)
            let idSet = Set(ids)
            for idx in state.cards.indices where idSet.contains(state.cards[idx].cardId) {
                state.cards[idx].triage = status.rawValue
            }
            let verb = status == .none ? "Cleared triage on" : "Marked"
            let suffix = status == .none ? "" : " as \(status.label)"
            showToast("\(verb) \(cards.count) card\(cards.count == 1 ? "" : "s")\(suffix)")
            await refresh()
        } catch {
            showToast(error.localizedDescription)
        }
    }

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

    // MARK: - Settings & Tool Jobs

    public func updateSetting(_ key: String, value: Any) async {
        guard let client else { showToast("Offline — connect to your Mac to change settings"); return }
        do {
            _ = try await client.updateSettings([key: value])
            await refresh()
        } catch {
            showToast(error.localizedDescription)
        }
    }

    // MARK: - Card Reader

    /// Saves the one card reader address and model name, which live in the server's settings,
    /// then has the server check the reader at its new address.
    public func saveReader(url: String, model: String) async {
        guard let client else { showToast("Offline — connect to your Mac to change settings"); return }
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
            if notify { showToast("Offline — connect to your Mac to check the card reader") }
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

    /// Reads, checks and prices the cards that have not been read yet, in every box.
    public func readUnreadCards() async {
        guard let client else { showToast("Offline — connect to your Mac to read cards"); return }
        do {
            updateJob(try await client.startProcessUnread())
        } catch {
            showToast(error.localizedDescription)
        }
    }

    public func startProcess(redo: Bool) async {
        guard let client else { return }
        do {
            updateJob(try await client.startProcess(redo: redo, batch: toolsBatch))
        } catch {
            showToast(error.localizedDescription)
        }
    }

    public func startIdentify(redo: Bool) async {
        guard let client else { return }
        do {
            updateJob(try await client.startIdentify(redo: redo, batch: toolsBatch))
        } catch {
            showToast(error.localizedDescription)
        }
    }

    public func startAssess(redo: Bool) async {
        guard let client else { return }
        do {
            updateJob(try await client.startAssess(batch: toolsBatch, redo: redo))
        } catch {
            showToast(error.localizedDescription)
        }
    }

    /// Measures every card again by the server's current rules, from the scans it already holds.
    public func measureAgain() async {
        guard let client else { showToast("Offline — connect to your Mac to measure"); return }
        do {
            updateJob(try await client.startAssess(batch: "", redo: true))
        } catch {
            showToast(error.localizedDescription)
        }
    }

    public func startPrices(redo: Bool) async {
        guard let client else { return }
        do {
            updateJob(try await client.startPrices(redo: redo))
        } catch {
            showToast(error.localizedDescription)
        }
    }

    public func startImportPricesCSV(source: String, year: String, brand: String, sport: String) async {
        guard let client else { return }
        do {
            updateJob(try await client.startImportPricesCSV(source: source, year: year, brand: brand, sport: sport))
        } catch {
            showToast(error.localizedDescription)
        }
    }

    public func startFetchPricesAPI(token: String, onlyMissing: Bool) async {
        guard let client else { return }
        do {
            updateJob(try await client.startFetchPricesAPI(token: token, onlyMissing: onlyMissing, batch: toolsBatch))
        } catch {
            showToast(error.localizedDescription)
        }
    }

    public func startBackup(folder: String) async {
        guard let client else { return }
        backupFolder = folder.trimmingCharacters(in: .whitespacesAndNewlines)
        do {
            updateJob(try await client.startBackup(folder: backupFolder))
        } catch {
            showToast(error.localizedDescription)
        }
    }

    // MARK: - On-Device Vision Index (Card Show Mode)

    public func refreshVisionIndexStats() async {
        visionIndexStats = await visionEngine.stats(for: keptCards, cache: cache)
    }

    public func indexOfflineVisionPrints() {
        visionIndexTask?.cancel()
        let cardsSnapshot = keptCards
        let cacheRef = cache
        let engineRef = visionEngine

        isIndexingVision = true
        visionIndexProgress = (0, max(1, visionIndexStats.totalCachedCount))

        let onProgress: @Sendable (Int, Int) -> Void = { [weak self] done, total in
            guard let store = self else { return }
            Task { @MainActor in
                store.visionIndexProgress = (done, total)
            }
        }

        visionIndexTask = Task { [weak self] in
            let stats = await engineRef.indexThumbnails(
                for: cardsSnapshot, cache: cacheRef, progress: onProgress
            )
            guard let self, !Task.isCancelled else { return }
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

    private func replaceCard(_ updated: Card) {
        if let idx = state.cards.firstIndex(where: { $0.cardId == updated.cardId }) {
            state.cards[idx] = updated
        }
    }
}
