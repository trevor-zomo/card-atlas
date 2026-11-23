import Foundation
import ImageIO
import SwiftUI
import UniformTypeIdentifiers
#if os(iOS)
import UIKit
#endif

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

/// How the app chooses light or dark colours on this device.
public enum AppAppearance: String, CaseIterable, Identifiable, Sendable {
    case system
    case light
    case dark

    public var id: String { rawValue }

    public var title: String {
        switch self {
        case .system: "System"
        case .light: "Light"
        case .dark: "Dark"
        }
    }

    public var colorScheme: ColorScheme? {
        switch self {
        case .system: nil
        case .light: .light
        case .dark: .dark
        }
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
    @Published public private(set) var isCheckingGrader: Bool = false
    /// The cards that the AI grader is grading one by one right now, by their ids.
    @Published public private(set) var aiGradingCardIds: Set<String> = []
    /// Whether this device (iPhone/iPad/Mac) is currently reading unread cards locally via Apple Vision.
    @Published public private(set) var isReadingOnDevice: Bool = false
    /// Live progress of an active on-device fallback reading batch.
    @Published public private(set) var deviceReadProgress: (done: Int, total: Int, identified: Int, skipped: Int)?
    /// Individual cards currently being read on-device from `CardDetailView`.
    @Published public private(set) var deviceReadingCardIds: Set<String> = []

    // MARK: - Jobs: one lane for the scanner, one for everything else

    /// The job of each lane: the one that is running there, or the last that did.
    @Published public private(set) var jobs: LaneJobs = LaneJobs()
    /// The cards that wait to be measured, read and graded behind the scenes; `nil` from a server
    /// that does not say.
    @Published public private(set) var queue: QueueStatus?
    /// When `queue` was asked for: the seconds that it names are counted on from then.
    @Published public private(set) var queueAskedAt: Date = .distantPast
    /// Whether the server runs a scan and the work on the cards side by side. A server from
    /// before the lanes has one job for everything, and that one holds up both.
    @Published public private(set) var hasLanes: Bool = false
    /// The rows of the activity strip that the owner has put away (see `ActivityRow.signature`).
    @Published public private(set) var dismissedRows: Set<String> = []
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
    @Published public var appearance: AppAppearance {
        didSet { defaults.set(appearance.rawValue, forKey: Keys.appearance) }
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

    // MARK: - Captures That Wait for the Server

    /// The captures that are kept on the device until the server has taken them in, the oldest first.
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
    /// The session that the server is asked through; `nil` for one of the app's own (the tests have theirs).
    private let session: URLSession?
    /// The client of the server that the app is set to, kept so that every request goes through
    /// one session and its open connections: the jobs are asked for every second.
    private var keptClient: (server: String, client: APIClient)?
    private var uploadTask: Task<Void, Never>?
    private var uploadRetryTask: Task<Void, Never>?
    private var didBootstrap: Bool = false
    private var lastRefreshAt: Date = .distantPast
    /// How long until the next look whether the server can take the waiting captures (seconds).
    private var uploadRetryDelay: Double = AppStore.firstUploadRetry
    private static let firstUploadRetry: Double = 20
    private static let longestUploadRetry: Double = 90
    private var pollTask: Task<Void, Never>?
    /// Which watch of the jobs is the one that counts: a newer one takes the place of an older.
    private var pollGeneration: Int = 0
    private var toastTask: Task<Void, Never>?
    private var prefetchTask: Task<Void, Never>?
    private var visionIndexTask: Task<Void, Never>?
    private var deviceReadTask: Task<Void, Never>?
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
        static let appearance = "cardgrading.appearance"
    }

    public static let defaultNASServerURL = "http://192.168.4.226:8765"

    public init(
        defaultServerURL: String = AppStore.defaultNASServerURL,
        cache: OfflineCache = OfflineCache(),
        guideStore: OfflineGuideStore = OfflineGuideStore(),
        uploadQueue: UploadQueue = UploadQueue(),
        userDefaults: UserDefaults = .standard,
        session: URLSession? = nil
    ) {
        self.session = session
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
        self.appearance = userDefaults.string(forKey: Keys.appearance).flatMap(AppAppearance.init(rawValue:)) ?? .system
    }

    public var isRemoteServer: Bool {
        guard let host = APIClient.normalizeURLString(serverURLString)?.host?.lowercased() else {
            return false
        }
        return host != "127.0.0.1" && host != "localhost" && host != "::1"
    }

    public var client: APIClient? {
        guard let url = APIClient.normalizeURLString(serverURLString) else { return nil }
        let server = "\(url.absoluteString)|\(authToken)"
        if let keptClient, keptClient.server == server {
            return keptClient.client
        }
        let made = APIClient(baseURL: url, token: authToken, session: session)
        keptClient = (server, made)
        return made
    }

    /// What the server is called in a sentence: "this Mac" when the app runs its own engine
    /// here, else "the server", which may be the NAS, a Mac or anything else that runs it.
    public var serverName: String {
        #if os(macOS)
        return isRemoteServer ? "the server" : "this Mac"
        #else
        return "the server"
        #endif
    }

    private var isAnyJobRunning: Bool {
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
        connectionStatus.isOnline && !isWorkLaneBusy && !isReadingOnDevice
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

    /// The app is in front again: look whether the server is in reach. A look that finds it brings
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
            takeLanes(of: fetched)
            // the server is in reach: bring the set lists up to date, and send what was waiting for it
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
            if notify { showToast("Connect to the server first") }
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
            guideNote = "This server does not send set lists yet. They come with its next update."
            if notify { showToast(guideNote) }
        } catch {
            guideNote = "The set lists could not be fetched: \(error.localizedDescription)"
            if notify { showToast(guideNote) }
        }
    }

    // MARK: - Captures That Wait for the Server

    private static let outOfReachNote = "The server is out of reach. Uploading starts by itself when it is back."

    public var waitingCardCount: Int {
        waitingCaptures.reduce(0) { $0 + $1.cards.count }
    }

    /// Captures that are to be sent as soon as the server can take them: those that did not fail.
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

    /// Keeps a capture on the device and uploads it as soon as the server can take it: at once
    /// when it is in reach and no other cards are coming in. Returns whether the capture was kept.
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
            showToast("Saved on this device. It uploads when the server is in reach.")
            scheduleUploadRetry()
        }
        return true
    }

    /// Sends the waiting captures, the oldest first and one job at a time. With `retryFailed`
    /// (the owner pressed "Upload Now") the ones that failed before are tried again too.
    public func uploadWaitingCaptures(retryFailed: Bool = false) {
        guard uploadTask == nil, let client else { return }
        guard retryFailed ? !waitingCaptures.isEmpty : hasCapturesToSend else { return }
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
            if notify { showToast("Offline — connect to the server to export the CSV") }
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
            showToast("Connect to the server first")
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
    private func takeLanes(of fetched: AppState) {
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

    // MARK: - Card Edits

    private static let refreshFields: Set<String> = [
        "year", "brand", "card_number", "player", "duplicate",
        "own_grade", "value", "price_ungraded", "price_psa6", "price_psa7", "price_psa8", "price_psa9", "price_psa10",
        "triage",
    ]

    public func updateCard(_ cardId: String, changes: [String: String]) async -> Bool {
        guard let client else { showToast("Offline — connect to the server to edit"); return false }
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
        guard let client else { showToast("Offline — connect to the server to edit"); return }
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
        guard let client else { showToast("Offline — connect to the server to edit"); return }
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
        guard let client else { showToast("Offline — connect to the server to measure"); return }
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
        guard let client else { showToast("Offline — connect to the server to delete"); return false }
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
            showToast("Offline — connect to the server to update triage")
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

    // MARK: - Settings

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

    // MARK: - On-Device Fallback Card Reader (Apple Vision + GuideMatcher)

    /// Reads unread cards directly on this iPhone, iPad, or Mac using Apple Vision OCR + cached set
    /// checklists, saving each identified card back to the server so work can continue when the
    /// remote VLM card reader is unavailable. Cards that cannot be read cleanly are left unread for
    /// the server's VLM reader.
    public func startDeviceRead(batch: String? = nil) {
        guard let client else {
            showToast("Offline \u{2014} connect to the server to read cards on \(deviceReaderName)")
            return
        }
        guard !isReadingOnDevice else { return }
        guard !isWorkLaneBusy else {
            showToast("Wait for the current server job to finish first")
            return
        }

        let scope = (batch ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        let targets = state.cards.filter { $0.unread && (scope.isEmpty || $0.batch == scope) }
        guard !targets.isEmpty else {
            showToast("No unread cards to read")
            return
        }

        let deviceName = deviceReaderName
        isReadingOnDevice = true
        deviceReadProgress = (0, targets.count, 0, 0)

        deviceReadTask?.cancel()
        deviceReadTask = Task { [weak self] in
            guard let self else { return }
            defer {
                self.isReadingOnDevice = false
                self.deviceReadProgress = nil
                self.deviceReadTask = nil
            }

            if self.guideMatcher == nil {
                await self.fetchGuide(notify: false)
            }

            let matcher = self.guideMatcher
            let engine = self.visionEngine
            let cardsSnapshot = self.keptCards
            let ownedSets = Self.ownedSetIds(from: cardsSnapshot)

            var done = 0
            var identified = 0
            var skipped = 0

            for card in targets {
                if Task.isCancelled { break }
                let frontData = await self.fetchScanBytesForReading(card.frontFile, client: client)
                let backData = await self.fetchScanBytesForReading(card.backFile, client: client)
                if Task.isCancelled { break }

                let reading = await Task.detached(priority: .userInitiated) {
                    await OnDeviceCardReader.readCard(
                        frontData: frontData,
                        backData: backData,
                        matcher: matcher,
                        visionEngine: engine,
                        cards: cardsSnapshot,
                        ownedSets: ownedSets,
                        deviceName: deviceName
                    )
                }.value

                if Task.isCancelled { break }

                if reading.isIdentifiable {
                    do {
                        let updated = try await client.submitDeviceRead(card.cardId, reading: reading)
                        await self.invalidateRotatedImages(card: updated, reading: reading)
                        self.replaceCard(updated)
                        identified += 1
                    } catch {
                        skipped += 1
                    }
                } else {
                    skipped += 1
                }

                done += 1
                self.deviceReadProgress = (done, targets.count, identified, skipped)
            }

            let wasCancelled = Task.isCancelled
            await self.refresh()

            if wasCancelled {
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

    /// Reads one card directly on this iPhone, iPad, or Mac and saves the result to the server.
    @discardableResult
    public func readCardOnDevice(_ cardId: String) async -> Bool {
        guard let client else {
            showToast("Offline \u{2014} connect to the server to read a card")
            return false
        }
        guard let card = card(withId: cardId) else { return false }
        guard !deviceReadingCardIds.contains(cardId) else { return false }
        if card.readBy == "hand" {
            showToast("This card was edited by hand \u{2014} edit details to change it")
            return false
        }

        deviceReadingCardIds.insert(cardId)
        defer { deviceReadingCardIds.remove(cardId) }

        if guideMatcher == nil {
            await fetchGuide(notify: false)
        }

        let deviceName = deviceReaderName
        let matcher = guideMatcher
        let engine = visionEngine
        let cardsSnapshot = keptCards
        let ownedSets = Self.ownedSetIds(from: cardsSnapshot)

        let frontData = await fetchScanBytesForReading(card.frontFile, client: client)
        let backData = await fetchScanBytesForReading(card.backFile, client: client)

        let reading = await Task.detached(priority: .userInitiated) {
            await OnDeviceCardReader.readCard(
                frontData: frontData,
                backData: backData,
                matcher: matcher,
                visionEngine: engine,
                cards: cardsSnapshot,
                ownedSets: ownedSets,
                deviceName: deviceName
            )
        }.value

        guard reading.isIdentifiable else {
            showToast("Could not read this card on \(deviceName)")
            return false
        }

        do {
            let updated = try await client.submitDeviceRead(cardId, reading: reading)
            await invalidateRotatedImages(card: updated, reading: reading)
            replaceCard(updated)
            await refresh()
            let label = [updated.year, updated.brand, updated.cardNumber.isEmpty ? "" : "#\(updated.cardNumber)", updated.player]
                .filter { !$0.isEmpty }
                .joined(separator: " ")
            showToast("Read on \(deviceName): \(label)")
            return true
        } catch {
            showToast(error.localizedDescription)
            return false
        }
    }

    private func fetchScanBytesForReading(_ relativePath: String, client: APIClient) async -> Data? {
        guard !relativePath.isEmpty else { return nil }
        if let fetched = try? await client.fetchImageData(relativePath: relativePath, width: 1600).data,
           !fetched.isEmpty {
            return fetched
        }
        for width: Int? in [1600, 900, nil, 360] {
            if let hit = await cache.cachedImage(relativePath: relativePath, width: width), !hit.data.isEmpty {
                return hit.data
            }
        }
        return nil
    }

    private func invalidateRotatedImages(card: Card, reading: DeviceCardReading) async {
        var sides: [String] = []
        if reading.frontRotationCW != 0 {
            if !card.frontFile.isEmpty { await cache.invalidateImage(relativePath: card.frontFile) }
            sides.append("front")
        }
        if reading.backRotationCW != 0 {
            if !card.backFile.isEmpty { await cache.invalidateImage(relativePath: card.backFile) }
            sides.append("back")
        }
        if !sides.isEmpty {
            await invalidateCornerImages(cardId: card.cardId, sides: sides)
            imageVersions[card.cardId, default: 0] += 1
        }
    }

    private static func ownedSetIds(from cards: [Card]) -> Set<String> {
        Set(cards.compactMap { card in
            let year = card.year.trimmingCharacters(in: .whitespaces)
            let brand = card.brand.trimmingCharacters(in: .whitespaces)
            return (!year.isEmpty && !brand.isEmpty) ? GuideSet.id(year: year, brand: brand) : nil
        })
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

    /// Has the AI grader grade one card now. Returns whether it did.
    @discardableResult
    public func aiGradeCard(_ cardId: String) async -> Bool {
        guard let client else { showToast("Offline — connect to the server to AI grade a card"); return false }
        guard !aiGradingCardIds.contains(cardId) else { return false }
        aiGradingCardIds.insert(cardId)
        defer { aiGradingCardIds.remove(cardId) }
        do {
            replaceCard(try await client.aiGradeCard(cardId))
            return true
        } catch APIError.httpError(404, _) {
            showToast("This server has no AI grader yet. It comes with its next update.")
        } catch {
            showToast(error.localizedDescription)
        }
        return false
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
