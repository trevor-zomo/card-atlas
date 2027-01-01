import Foundation
import SwiftUI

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
        case .scan: "Add cards"
        case .cards: "Cards"
        case .sets: "Sets"
        case .tools: "Tools"
        }
    }

    public var systemImage: String {
        switch self {
        case .home: "sparkles"
        case .scan: "plus.rectangle.on.rectangle"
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
        didSet {
            let server = CaptureDestination.endpoint(serverURLString), last = CaptureDestination.endpoint(oldValue)
            if server != last {
                verifiedReader = nil
                // each server gets the access token that was entered for it, and never that of another
                if let last { keptTokens[last] = authToken.isEmpty ? nil : authToken }
                authToken = server.flatMap { keptTokens[$0] } ?? ""
                leaveServer()
            }
            defaults.set(serverURLString, forKey: Keys.serverURL)
        }
    }
    @Published public var authToken: String {
        didSet {
            if oldValue != authToken, keptClient != nil {
                refreshGeneration += 1
                resetLibraryWork()
            }
            defaults.set(authToken, forKey: Keys.authToken)
        }
    }
    @Published public internal(set) var connectionStatus: ConnectionStatus = .connecting {
        didSet { if !connectionStatus.isOnline { pilotSelection = nil } }
    }
    @Published public private(set) var lastSyncedAt: Date?
    @Published public internal(set) var offlineCopyUnavailable = false

    public var offlineCopyAdvice: String {
        "Check device storage and refresh while connected before relying on the offline copy."
    }
    @Published public internal(set) var cacheStats: CacheStats = .empty
    @Published public internal(set) var prefetchProgress: (done: Int, total: Int)?

    // MARK: - Core Library Data

    @Published public internal(set) var state: AppState = .empty {
        didSet {
            if state.failedScans != oldValue.failedScans || state.setAsideScans != oldValue.setAsideScans {
                if feederCheckComplete { feederCheckComplete = false }
                pilotSelection = nil
            }
            if state.library != oldValue.library || state.home?.source.key != oldValue.home?.source.key {
                if preparedRescanID != nil { scanSecondLook = false }
                if !oldValue.library.isEmpty { selectedDevice = "" }
                resetLibraryWork()
            } else if oldValue.scanner && !state.scanner {
                resetScanners()
            }
            // A new scan can reuse a filename after deletion or a library change.
            var stamps = [String: String]()
            stamps.reserveCapacity(state.cards.count * 2)
            for card in state.cards {
                if !card.frontFile.isEmpty { stamps[card.frontFile] = card.imageStamp }
                if !card.backFile.isEmpty { stamps[card.backFile] = card.imageStamp }
            }
            scanStamps = stamps
            if let pending = pendingMacResult {
                let saved = state.jobs?.work ?? state.job
                if pending.source != collectionSource || pending.snapshot != snapshotGeneration
                    || (saved?.sameRun(as: pending.job) == true && saved?.state == pending.job.state) {
                    pendingMacResult = nil
                }
            }
            if !unsavedPairReviews.isEmpty, !restoringSnapshot {
                reconcileUnsavedPairReviews(fromRefresh: reconcilingFromRefresh)
            }
            if !directedMacReads.isEmpty, !restoringSnapshot {
                pruneDirectedMacReads()
            }
        }
    }
    private(set) var legacyImageOwner: String?
    private(set) var scanStamps: [String: String] = [:]
    @Published public internal(set) var scanners: [ScannerInfo] = []
    @Published public internal(set) var scannersLoaded: Bool = false
    @Published public internal(set) var isLoadingScanners: Bool = false
    @Published public internal(set) var ff680wPilotAvailable = false
    @Published public internal(set) var scannerNotice = ""
    var scannerKey: String?
    var scannerReceipts = false
    var feederGeneration = UUID()
    @Published public internal(set) var isSubmittingFeeder = false
    @Published public internal(set) var reopeningPositions = false
    // Keep an interrupted pass tied to its original library across reconnects and relaunches.
    // No request body, credential or reusable consent is stored.
    @Published var pendingFeederChecks: Set<String> {
        didSet {
            if pendingFeederChecks != oldValue { pilotSelection = nil }
            saveFeederChecks()
        }
    }

    /// A running physical job already blocks this window. On a cold start its outcome
    /// is unknown, so keep its library on disk until a matching terminal result arrives.
    private func saveFeederChecks() {
        var unresolved = pendingFeederChecks
        if let source = scanJobSource, let job = jobs.scan, job.isRunning && job.isFeederJob {
            unresolved.insert(source)
        }
        defaults.set(Array(unresolved), forKey: Keys.pendingFeederChecks)
    }

    @Published public internal(set) var isCheckingFeeder = false
    @Published public internal(set) var restoringScanID: String?
    @Published public internal(set) var inspectingScanID: String?
    /// One open position check and at most one matching comparison. Never cached across sessions.
    @Published var pilotSelection: (check: UUID, comparison: UUID?, source: String, client: UUID)?
    @Published var addingSavedPilot = false
    @Published public internal(set) var feederCheckComplete = false
    @Published public internal(set) var isPreparingFolder = false
    @Published public internal(set) var isCheckingReader: Bool = false
    @Published public internal(set) var isCheckingGrader: Bool = false
    /// The cards that the AI grader is grading one by one right now, by their ids.
    @Published public internal(set) var aiGradingCardIds: Set<String> = []
    /// Whether this device (iPhone/iPad/Mac) is currently reading unread cards locally via Apple Vision.
    @Published public internal(set) var isReadingOnDevice: Bool = false
    /// Live progress of an active on-device fallback reading batch.
    @Published public internal(set) var deviceReadProgress: (done: Int, total: Int, identified: Int, skipped: Int)?
    /// Individual cards currently being read on-device from `CardDetailView`.
    @Published public internal(set) var deviceReadingCardIds: Set<String> = []

    // MARK: - Jobs: one lane for the scanner, one for everything else

    struct TrackedMacRescanRead: Equatable, Sendable {
        let target: DirectedMacReadTarget
        let version: String
        var job: JobStatus?
        let uncertain: Bool
        var superseded: Bool
        // Retrying the same version is a different request. An older refresh must never
        // clear the hold for a later attempt, even when neither reply made it back.
        let attempt = UUID()

        struct Media: Equatable, Sendable {
            let front: String
            let back: String
            let stamp: String
            let cacheVersion: Int

            init(_ card: Card, cacheVersion: Int) {
                front = card.frontFile
                back = card.backFile
                stamp = card.imageStamp
                self.cacheVersion = cacheVersion
            }
        }

        struct Review: Equatable, Sendable {
            let editVersion: String?
            let warning: String
            let readBy: String
            let secondLook: String
        }

        var scanMedia: Media?
        var originalMedia: Media?
        var review: Review?
        var polledTerminalSnapshot: Int?
        var polledTerminalWork: JobStatus?
    }

    struct UnsavedPairReview: Equatable, Sendable {
        let imageStamp: String
        let frontFile: String
        let backFile: String
        let pending: Bool
        let editVersion: String?
        let deviceReviewVersion: String?
        let readBy: String
    }

    @Published var startingMacRead = false
    @Published var directedMacReads: [DirectedMacReadTarget: TrackedMacRescanRead] = [:]

    // A poll may finish a read before the matching card snapshot is applied.
    // Replacing the job in the work lane does not refresh the cards.
    private(set) var pendingMacResult: (source: String, snapshot: Int, job: JobStatus)?

    /// The job of each lane: the one that is running there, or the last that did.
    @Published public internal(set) var jobs: LaneJobs = LaneJobs() {
        didSet {
            if let work = jobs.work, work.kind == "identities", !work.isRunning {
                let saved = state.jobs?.work ?? state.job
                pendingMacResult = (saved?.sameRun(as: work) == true && saved?.state == work.state)
                    ? nil : (collectionSource, snapshotGeneration, work)
            }
            // Refreshes, uploads and cancellations can all replace the last visible job.
            guard !oldValue.sameFeeder(as: jobs) || scanJobSource != collectionSource else { return }
            pilotSelection = nil
            feederCheckComplete = false
            if let old = oldValue.scan, old.isRunning, old.isFeederJob, let source = scanJobSource,
               source != collectionSource || jobs.scan?.matchesScan(old) != true {
                pendingFeederChecks.insert(source)
            }
            scanJobSource = collectionSource
            saveFeederChecks()
        }
    }
    /// The endpoint can be remounted before its last running job disappears from the UI.
    private(set) var scanJobSource: String?
    /// The cards that wait to be measured, read and graded behind the scenes; `nil` from a server
    /// that does not say.
    @Published public internal(set) var queue: QueueStatus?
    /// When `queue` was asked for: the seconds that it names are counted on from then.
    @Published public internal(set) var queueAskedAt: Date = .distantPast
    /// Whether the server runs a scan and the work on the cards side by side. A server from
    /// before the lanes has one job for everything, and that one holds up both.
    @Published public internal(set) var hasLanes: Bool = false
    /// The rows of the activity strip that the owner has put away (see `ActivityRow.signature`).
    @Published public internal(set) var dismissedRows: Set<String> = []
    @Published public internal(set) var pollDisconnected: Bool = false {
        didSet { if pollDisconnected { pilotSelection = nil } }
    }
    @Published public var imageVersions: [String: Int] = [:]

    // MARK: - Navigation & Filters

    @Published public var selectedTab: AppTab = .home
    @Published public var searchText: String = ""
    @Published public var selectedCardBatch: String = ""
    @Published public var selectedFilter: CardFilter = .all
    @Published public var selectedSort: CardSort = .scan
    @Published public var activeSetFilter: ActiveSetFilter?
    @Published public var toolsBatch: String = ""

    /// The empty selection explicitly means all boxes. Retain an absent
    /// selection on refresh so it can never turn into a library-wide action.
    public var toolsBatchMissing: Bool { !toolsBatch.isEmpty && !batches.contains(toolsBatch) }

    func requireToolsBox(_ batch: String) -> Bool {
        guard batch.isEmpty || (!batch.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
                                 && batches.contains(batch)) else {
            showToast("That box is no longer available. Choose another box or select All boxes.")
            return false
        }
        return true
    }

    // MARK: - Persisted Scan / Tools Inputs

    @Published public var scanBatch: String {
        didSet {
            if preparedRescanID != nil && scanBatch != oldValue { scanSecondLook = false }
            if CardLogic.boxNameError(scanBatch) == nil {
                defaults.set(scanBatch.trimmingCharacters(in: .whitespacesAndNewlines), forKey: Keys.scanBatch)
            }
        }
    }
    @Published public var scanResolution: Int {
        didSet { defaults.set(scanResolution, forKey: Keys.scanResolution) }
    }
    @Published public var selectedDevice: String {
        didSet { defaults.set(selectedDevice, forKey: Keys.selectedDevice) }
    }
    // Discovery can suggest a profile for this library. Only the operator's choice persists.
    @Published private var chosenFeederProfile: FeederProfile?
    @Published var defaultFeederProfile: FeederProfile = .standard
    public var feederProfile: FeederProfile {
        get { chosenFeederProfile ?? defaultFeederProfile }
        set {
            chosenFeederProfile = newValue
            defaults.set(newValue.rawValue, forKey: Keys.feederProfile)
        }
    }
    @Published public var pilotDevice = ""
    @Published public var pilotCards = 1
    @Published public var protectedFolder: Bool {
        didSet {
            if protectedFolder != oldValue { pilotSelection = nil }
            defaults.set(protectedFolder, forKey: Keys.protectedFolder)
        }
    }
    @Published public var scanFullArea: Bool = false
    @Published public var scanFlip: Bool = false
    @Published public var scanSecondLook: Bool = false {
        didSet {
            if !scanSecondLook, let rescan = preparedRescan {
                preparedRescan = nil
                scanSingleSided = rescan.previousSingleSided
            }
        }
    }
    /// Reselecting even the same physical copy starts a new preparation.
    @Published var preparedRescan: (id: UUID, target: RescanTarget, previousSingleSided: Bool, job: JobStatus?)?
    public var preparedRescanID: String? { preparedRescan?.target.cardID }
    public var preparedTarget: RescanTarget? { preparedRescan?.target }
    public var nextScanResolution: Int {
        preparedRescanID == nil && feederProfile == .standard ? scanResolution : Self.closerLookResolution
    }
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

    @Published public internal(set) var visionIndexStats: OnDeviceIndexStats = .empty
    @Published public internal(set) var isIndexingVision: Bool = false
    @Published public internal(set) var visionIndexProgress: (done: Int, total: Int)?

    // MARK: - Set Lists Kept on the Device

    /// What is known of the set lists and prices that the device keeps; `nil` when it keeps none.
    @Published public internal(set) var guideInfo: GuideInfo?
    /// Finds a photographed card in those lists; `nil` when the device keeps none.
    @Published public internal(set) var guideMatcher: GuideMatcher?
    @Published var guideRequest: UUID?
    public var isFetchingGuide: Bool { guideRequest != nil }
    /// Why the lists could not be fetched; "" when nothing is wrong.
    @Published public internal(set) var guideNote: String = ""
    /// The set that the owner is looking through at a table (see `GuideSet.id`); "" for none.
    @Published public var lookingThroughSet: String {
        didSet { defaults.set(lookingThroughSet, forKey: Keys.lookingThroughSet) }
    }

    // MARK: - Captures That Wait for the Server

    /// The captures that are kept on the device until the server has taken them in, the oldest first.
    @Published public internal(set) var waitingCaptures: [QueuedCapture] = []
    @Published public internal(set) var isUploadingCaptures: Bool = false
    /// The capture that is being sent right now.
    @Published public internal(set) var uploadingCaptureId: String = ""
    /// Why captures are waiting, in a few words; "" when none are, or they are on their way.
    @Published public internal(set) var uploadNote: String = ""

    // MARK: - Toast / Feedback

    @Published public private(set) var toastMessage: String?
    @Published public private(set) var toastUndoID: String?
    @Published public internal(set) var visitSummary = ""
    @Published public internal(set) var resumedIdentityID = ""
    var visitSource = ""
    var visitSummaries = [String: String]()

    public let cache: OfflineCache
    public let guideStore: OfflineGuideStore
    public let uploadQueue: UploadQueue
    public let visionEngine: OnDeviceVisionEngine
    let defaults: UserDefaults
    /// The session that the server is asked through; `nil` for one of the app's own (the tests have theirs).
    private let session: URLSession?

    #if os(macOS)
    func engineControlClient(at url: URL, token: String, reader: PingInfo? = nil) -> APIClient {
        APIClient(baseURL: url, token: token, session: session, libraryKey: reader?.libraryKey,
                  library: reader?.library, requiresMacReader: reader != nil)
    }
    #endif
    /// The client of the server that the app is set to, kept so that every request goes through
    /// one session and its open connections: the jobs are asked for every second.
    private var keptClient: (server: String, client: APIClient)?
    private var verifiedReader: (library: String, key: String)?
    var requiresMacReader: Bool { verifiedReader != nil }
    var uploadTask: Task<Void, Never>?
    var uploadRetryTask: Task<Void, Never>?
    private var didBootstrap: Bool = false
    private var bootTask: Task<Void, Never>?
    private var lastRefreshAt: Date = .distantPast
    private(set) var refreshGeneration = 0 {
        didSet { finishStateRequest() }
    }
    private(set) var snapshotGeneration = 0
    private(set) var fetchingState = false
    private var waitingEdits = [CheckedContinuation<Void, Never>]()
    /// How long until the next look whether the server can take the waiting captures (seconds).
    var uploadRetryDelay: Double = AppStore.firstUploadRetry
    static let firstUploadRetry: Double = 20
    static let longestUploadRetry: Double = 90
    var pollTask: Task<Void, Never>?
    /// Which watch of the jobs is the one that counts: a newer one takes the place of an older.
    var pollGeneration: Int = 0
    /// Pause duration of the active poll task's current sleep, or `nil` while not sleeping.
    var scheduledPollPause: Double?
    private var restoringSnapshot = false
    private var reconcilingFromRefresh = false
    private var toastTask: Task<Void, Never>?
    var prefetchTask: Task<Void, Never>?
    var visionIndexTask: Task<Void, Never>?
    var deviceReadTask: Task<Void, Never>?
    var deviceReader = OnDeviceCardReader.readCard
    // Only for this connection and these exact scans. No OCR or images are kept here.
    @Published var unsavedPairReviews: [String: UnsavedPairReview] = [:]
    var pollErrors: Int = 0
    var pollTicks: Int = 0
    /// How long an app that is offline waits before it looks for the server again (seconds).
    var offlinePause: Double = 30

    private enum Keys {
        static let serverURL = "cardgrading.serverURL"
        static let authToken = "cardgrading.authToken"
        static let keptTokens = "cardgrading.keptTokens"
        static let scanBatch = "cardgrading.scanBatch"
        static let scanResolution = "cardgrading.scanResolution"
        static let selectedDevice = "cardgrading.selectedDevice"
        static let feederProfile = "cardgrading.feederProfile"
        static let pendingFeederChecks = "cardgrading.pendingFeederChecks"
        static let protectedFolder = "cardgrading.protectedFolder"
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
        session: URLSession? = nil,
        startDisconnected: Bool = false
    ) {
        self.session = session
        self.cache = cache
        self.visionEngine = OnDeviceVisionEngine(storageURL: cache.featurePrintsURL)
        self.guideStore = guideStore
        self.uploadQueue = uploadQueue
        self.defaults = userDefaults
        self.lookingThroughSet = userDefaults.string(forKey: Keys.lookingThroughSet) ?? ""
        let storedURL = userDefaults.string(forKey: Keys.serverURL)
        #if os(iOS)
        if startDisconnected {
            self.serverURLString = ""
        } else if let storedURL, storedURL == "http://localhost:8765" || storedURL == "http://127.0.0.1:8765" {
            self.serverURLString = defaultServerURL
        } else {
            self.serverURLString = storedURL ?? defaultServerURL
        }
        #else
        self.serverURLString = startDisconnected ? "" : (storedURL ?? defaultServerURL)
        #endif
        self.authToken = startDisconnected ? "" : (userDefaults.string(forKey: Keys.authToken) ?? "")
        let storedBox = userDefaults.string(forKey: Keys.scanBatch) ?? ""
        self.scanBatch = CardLogic.boxNameError(storedBox) == nil ? storedBox : ""
        let storedRes = userDefaults.integer(forKey: Keys.scanResolution)
        self.scanResolution = storedRes > 0 ? storedRes : 300
        self.selectedDevice = userDefaults.string(forKey: Keys.selectedDevice) ?? ""
        self.chosenFeederProfile = FeederProfile(rawValue: userDefaults.string(forKey: Keys.feederProfile) ?? "")
        self.pendingFeederChecks = Set(userDefaults.stringArray(forKey: Keys.pendingFeederChecks) ?? [])
        self.protectedFolder = userDefaults.bool(forKey: Keys.protectedFolder)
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
        let key = verifiedReader?.key ?? state.home?.source.key
        let library = verifiedReader?.library ?? (state.library.isEmpty ? nil : state.library)
        if let keptClient, keptClient.server == server, keptClient.client.libraryKey == key,
           keptClient.client.library == library, keptClient.client.requiresMacReader == requiresMacReader {
            return keptClient.client
        }
        let made = APIClient(baseURL: url, token: authToken, session: session, libraryKey: key, library: library,
                             requiresMacReader: requiresMacReader)
        keptClient = (server, made)
        return made
    }

    /// Compare on the main actor after an await. Even switching away and back
    /// to the same URL and card IDs invalidates the earlier responses.
    public func isCurrent(_ client: APIClient) -> Bool {
        keptClient?.client.instanceID == client.instanceID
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

    // MARK: - Navigation & Feedback Helpers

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

    func showError(_ error: Error, from client: APIClient) {
        if isCurrent(client) { showToast(error.localizedDescription) }
    }

    public func showToast(_ text: String, undo id: String? = nil) {
        toastUndoID = id
        toastMessage = text
        toastTask?.cancel()
        toastTask = Task {
            try? await Task.sleep(for: .seconds(id == nil ? 4.2 : 9))
            if !Task.isCancelled {
                toastMessage = nil
                toastUndoID = nil
            }
        }
    }

    // MARK: - Boot, Connection & Core Refresh

    /// The access tokens of the servers that the app was set to before, by their address.
    private var keptTokens: [String: String] {
        get { defaults.dictionary(forKey: Keys.keptTokens) as? [String: String] ?? [:] }
        set { defaults.set(newValue, forKey: Keys.keptTokens) }
    }

    /// The access token that was entered for a server; "" when the app has none for it.
    public func token(for server: String) -> String {
        guard let endpoint = CaptureDestination.endpoint(server) else { return "" }
        return isCurrentServer(server) ? authToken : keptTokens[endpoint] ?? ""
    }

    /// The access token to try an address with: what was entered or, while the field still holds what the app
    /// filled in itself, the token of that very server.
    public func token(for server: String, entered: String, filled: String) -> String {
        entered == filled ? token(for: server) : entered
    }

    /// The access token to try a server with that was picked from a list, while a form shows another address and what was
    /// entered for that one: the token that is kept for the picked server or, when there is none, what was entered.
    public func token(picking server: String, inPlaceOf shown: String, entered: String) -> String {
        let kept = token(for: server)
        let isShown = CaptureDestination.endpoint(server) == CaptureDestination.endpoint(shown)
        return isShown || kept.isEmpty ? entered : kept
    }

    private func resetScanners() {
        feederGeneration = UUID()
        scannerKey = nil
        scannerReceipts = false
        scannerNotice = ""
        scanners = []
        scannersLoaded = false
        isLoadingScanners = false
        ff680wPilotAvailable = false
        pilotDevice = ""
    }

    private func resetLibraryWork() {
        noteInterruptedFeeder()
        defaultFeederProfile = .standard
        preparedRescan?.job = nil
        keptClient = nil
        aiGradingCardIds = []
        startingMacRead = false
        directedMacReads = [:]
        deviceReadingCardIds = []
        unsavedPairReviews = [:]
        imageVersions = [:]
        resetScanners()
        isCheckingFeeder = false
        restoringScanID = nil
        inspectingScanID = nil
        pilotSelection = nil
        addingSavedPilot = false
        feederCheckComplete = false
        isCheckingReader = false
        isCheckingGrader = false
        cancelPrefetch()
        cancelDeviceRead()
        deviceReadTask = nil
        isReadingOnDevice = false
        deviceReadProgress = nil
        cancelOfflineVisionIndexing()
        stopUploads()
        visionIndexStats = .empty
        guideRequest = nil
        guideInfo = nil
        guideMatcher = nil
        guideNote = ""
    }

    /// An unreachable replacement server must never inherit another library's cards or jobs.
    private func leaveServer() {
        refreshGeneration += 1
        pollTask?.cancel()
        pollTask = nil
        pollGeneration += 1
        scheduledPollPause = nil
        if state.library.isEmpty && state.home == nil { resetLibraryWork() }
        scanSecondLook = false
        lastSyncedAt = nil
        offlineCopyUnavailable = false
        connectionStatus = .connecting
        state = .empty
        jobs = LaneJobs()
        queue = nil
        selectedDevice = ""
        visitSummary = ""
        resumedIdentityID = ""
        activeSetFilter = nil
        selectedCardBatch = ""
        toolsBatch = ""
    }

    func isCurrentServer(_ server: String) -> Bool {
        guard let endpoint = CaptureDestination.endpoint(server) else { return false }
        return endpoint == CaptureDestination.endpoint(serverURLString)
    }

    #if os(macOS)
    /// A new local launch can serve an entirely different library at the same address.
    func openMacReader(at address: String, token: String, confirmed ping: PingInfo) {
        guard let key = ping.libraryKey, !key.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty,
              ping.ok, ping.macReaderOnly, !ping.library.isEmpty else { return }
        if isCurrentServer(address) { leaveServer() }
        serverURLString = address
        authToken = token
        verifiedReader = (ping.library, key)
    }
    #endif

    private func acceptsReaderState(_ candidate: AppState) -> Bool {
        let identity = candidate.identityQueue
        guard requiresMacReader || candidate.macReaderOnly == true || identity?.macReaderOnly == true else { return true }
        guard candidate.macReaderOnly == true, identity?.macReaderOnly == true, identity?.localReader == true,
              identity?.externalReader == false, !candidate.library.isEmpty, let key = candidate.home?.source.key,
              !key.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return false }
        guard let verifiedReader else { return true }
        return candidate.library == verifiedReader.library && key == verifiedReader.key
    }

    public func bootstrap() async {
        if let bootTask { await bootTask.value; return }
        if didBootstrap { await refresh(); return }
        let task = Task { await self.loadInitialLibrary() }
        bootTask = task
        await task.value
        bootTask = nil
    }

    // The Mac engine can refresh before bootstrap. Whichever arrives first records the
    // owner of any pre-upgrade cache, even when launching against a different server.
    private func restoreSnapshot() async {
        guard lastSyncedAt == nil else { return }
        let generation = refreshGeneration
        let cached = await cache.loadSnapshot()
        guard generation == refreshGeneration, lastSyncedAt == nil else { return }
        // A failed atomic write can leave yesterday's valid but withdrawn grades
        // and prices on disk. Legacy snapshots had neither part of this receipt.
        guard cached?.receipt == defaults.string(forKey: cache.receiptKey) else {
            offlineCopyUnavailable = true
            if legacyImageOwner == nil { legacyImageOwner = "" }
            return
        }
        if legacyImageOwner == nil {
            legacyImageOwner = cached?.legacyImageOwner ?? cached?.state.home?.source.key ?? ""
        }
        guard let cached, isCurrentServer(cached.serverURL), acceptsReaderState(cached.state) else { return }
        offlineCopyUnavailable = false
        snapshotGeneration += 1
        restoringSnapshot = true
        state = cached.state
        restoringSnapshot = false
        lastSyncedAt = cached.savedAt
        if scanBatch.isEmpty { scanBatch = batches.last ?? "box01" }
    }

    private func loadInitialLibrary() async {
        await restoreSnapshot()
        cacheStats = await cache.stats()
        await loadKeptGuide()
        waitingCaptures = await uploadQueue.captures()
        await refreshVisionIndexStats()
        await refresh()
        if scanBatch.isEmpty { scanBatch = batches.last ?? "box01" }
        didBootstrap = true
        await refreshVisionIndexStats()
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
        return connectionStatus.isOnline
    }

    public func testConnection(urlString: String, token: String = "") async throws -> PingInfo {
        guard let url = APIClient.normalizeURLString(urlString) else {
            throw APIError.invalidURL(urlString)
        }
        return try await APIClient(baseURL: url, token: token).ping()
    }

    // The user can restore a card to the exact version seen before an edit, and
    // missing originals can pause a card without changing its edit version.
    struct PendingEdit {
        let card: Card
        fileprivate let snapshot: Int
        fileprivate let request: Int
    }

    func beginEdit(_ id: String) -> PendingEdit? {
        card(withId: id).map { PendingEdit(card: $0, snapshot: snapshotGeneration, request: refreshGeneration) }
    }

    private func finishStateRequest() {
        fetchingState = false
        for waiter in waitingEdits { waiter.resume() }
        waitingEdits.removeAll()
    }

    func canPublish(_ edit: PendingEdit, from client: APIClient) async -> Bool {
        // Give a newer request the chance to publish before a receipt can cancel
        // it. An unsuccessful refresh alone does not invalidate an accepted edit.
        while isCurrent(client), fetchingState, refreshGeneration > edit.request {
            await withCheckedContinuation { waitingEdits.append($0) }
        }
        return isCurrent(client) && snapshotGeneration == edit.snapshot && card(withId: edit.card.id) == edit.card
    }

    public func refresh() async {
        // A manual refresh, an edit and the job watcher can overlap. Only the latest request
        // may update the displayed library, its cached copy or the connection banner.
        refreshGeneration += 1
        let generation = refreshGeneration
        fetchingState = true
        defer { if generation == refreshGeneration { finishStateRequest() } }
        if legacyImageOwner == nil {
            await restoreSnapshot()
            guard generation == refreshGeneration else { return }
        }
        guard let client else {
            connectionStatus = .offline("Invalid server address")
            return
        }
        lastRefreshAt = Date()
        do {
            let fetched = try await client.fetchState()
            guard generation == refreshGeneration, !Task.isCancelled else { return }
            guard acceptsReaderState(fetched) else {
                throw APIError.decodeError("The local reader's library or mode changed. Verify the local server in Tools.")
            }
            await visionEngine.selectSource(scanSource(for: fetched))
            guard generation == refreshGeneration else { return }
            if fetched.macReaderOnly == true, let key = fetched.home?.source.key {
                verifiedReader = (fetched.library, key)
            }
            snapshotGeneration += 1
            reconcilingFromRefresh = true
            state = fetched
            reconcilingFromRefresh = false
            noteLibraryVisit()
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
            await saveCurrentSnapshot()
            let stats = await cache.stats()
            guard generation == refreshGeneration else { return }
            cacheStats = stats
            takeLanes(of: fetched)
            // the server is in reach: bring the set lists up to date, and send what was waiting for it
            if !fetched.guideVersion.isEmpty, fetched.guideVersion != guideInfo?.version, !isFetchingGuide {
                Task { await fetchGuide() }
            }
            uploadRetryDelay = Self.firstUploadRetry
            uploadNote = failedCapturesNote
            uploadWaitingCaptures()
        } catch {
            // A new job can cancel a poll while it waits for the full snapshot.
            // Canceling that read says nothing about the library's reachability.
            guard generation == refreshGeneration, !Task.isCancelled else { return }
            let msg = error.localizedDescription
            connectionStatus = .offline(msg)
            noteInterruptedFeeder()
            resetScanners()
            feederCheckComplete = false
            await restoreSnapshot()
            guard generation == refreshGeneration else { return }
            watchJobs()   // looks again until the server is back
            if hasCapturesToSend {
                uploadNote = Self.outOfReachNote
                scheduleUploadRetry()
            }
        }
    }

    /// Update only file recovery. A normal refresh can also launch unrelated waiting uploads.
    func recordRestoredScan(_ item: SetAsideScan, queue: [FailedScan]?) {
        refreshGeneration += 1
        var updated = state
        updated.setAsideScans.removeAll { $0 == item }
        if let queue { updated.failedScans = queue }
        state = updated
    }

    private func saveCurrentSnapshot() async {
        // Record the intended state outside the snapshot before replacing it.
        // A later save owns the warning even if completions arrive out of order.
        let receipt = UUID().uuidString
        defaults.set(receipt, forKey: cache.receiptKey)
        let saved = await cache.saveSnapshot(state, serverURL: CaptureDestination.endpoint(serverURLString) ?? "",
                                             legacyImageOwner: legacyImageOwner ?? "", receipt: receipt)
        guard defaults.string(forKey: cache.receiptKey) == receipt else { return }
        offlineCopyUnavailable = !saved
    }

    /// An unqueued card can also lose a quote without changing the collection value.
    func saveEditedSnapshot(from client: APIClient, refresh: Bool) async {
        let generation = refreshGeneration
        await saveCurrentSnapshot()
        guard refresh, generation == refreshGeneration, isCurrent(client) else { return }
        await self.refresh()
    }

    /// Publish the row and invalidate affected server sums together, even if the next refresh fails.
    @discardableResult
    func replaceCard(_ updated: Card) -> Bool {
        guard let idx = state.cards.firstIndex(where: { $0.cardId == updated.cardId }) else { return false }
        var updated = updated
        updated.applyPriceSettings(state.settings)
        let previous = state.cards[idx]
        refreshGeneration += 1
        let queued = previous != updated && [previous, updated].contains {
            !CardLogic.isRescan($0) && CardLogic.triageStatus(of: $0) == .submit
        }
        let revalued = previous.worthAmount != updated.worthAmount ||
            previous.hasUnconfirmedPrice != updated.hasUnconfirmedPrice ||
            CardLogic.isRescan(previous) != CardLogic.isRescan(updated)
        var next = state
        next.cards[idx] = updated
        if queued { next.submission = nil }
        if revalued { next.totals = nil }
        state = next
        return queued || revalued
    }

    private func reconcileUnsavedPairReviews(fromRefresh: Bool) {
        let byID = Dictionary(state.cards.map { ($0.id, $0) }, uniquingKeysWith: { first, _ in first })
        let checkedInQueue = Set((state.identityQueue?.items ?? []).filter { $0.checkPair == true }.map(\.id))
        for (id, saved) in unsavedPairReviews {
            // A device may lose the reply to a turn or swap. A different revision,
            // missing row or local state update does not prove a pair was repaired.
            guard fromRefresh, let card = byID[id], card.imageStamp == saved.imageStamp,
                  card.frontFile == saved.frontFile, card.backFile == saved.backFile,
                  !saved.frontFile.isEmpty || !saved.backFile.isEmpty else { continue }
            if !saved.pending {
                if checkedInQueue.contains(id) && card.cardCode.isEmpty {
                    unsavedPairReviews[id] = nil
                }
                continue
            }
            // Pending second_look='review' conflicts never appear in identity_queue.
            // Reconcile only from a live refreshed server state proving a matching saved conflict
            // on the exact same media (or after keeping separate when it moves into identity_queue).
            if !card.pendingMatch && checkedInQueue.contains(id) && card.cardCode.isEmpty {
                unsavedPairReviews[id] = nil
            } else if reconcilesPendingPairReview(card, saved: saved) {
                unsavedPairReviews[id] = nil
            }
        }
    }

    private func reconcilesPendingPairReview(_ card: Card, saved: UnsavedPairReview) -> Bool {
        guard saved.pending,
              let oldEdit = saved.editVersion, !oldEdit.isEmpty,
              let oldReview = saved.deviceReviewVersion, !oldReview.isEmpty else {
            return false
        }
        guard card.imageStamp == saved.imageStamp,
              !saved.frontFile.isEmpty, !saved.backFile.isEmpty, saved.frontFile != saved.backFile,
              card.frontFile == saved.frontFile, card.backFile == saved.backFile else {
            return false
        }
        guard card.secondLook == "review",
              card.duplicate.isEmpty, card.sameAs.isEmpty, card.cardCode.isEmpty,
              !card.hasPositionConflict else {
            return false
        }
        guard let newEdit = card.editVersion, !newEdit.isEmpty, newEdit != oldEdit,
              let newReview = card.deviceReviewVersion, !newReview.isEmpty, newReview != oldReview else {
            return false
        }
        let warning = card.readWarning?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        let note = card.identifyNote.trimmingCharacters(in: .whitespacesAndNewlines)
        let reader = card.readBy.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !warning.isEmpty, note == warning, !reader.isEmpty, reader != "hand" else {
            return false
        }
        if !saved.readBy.isEmpty, reader != saved.readBy {
            return false
        }
        let gradingHeld = (card.isProtected || card.hasCutFlag)
            ? card.aiGradingPaused
            : (card.gradeReview?.action == "verify" && card.gradeReview?.aiPaused == true)
        guard gradingHeld else { return false }
        guard let matches = state.rescanCenter?.filter({ $0.cardID == card.id && $0.kind == .match }),
              matches.count == 1, let match = matches.first,
              match.candidates.isEmpty, match.localReadVersion == nil,
              match.reason.trimmingCharacters(in: .whitespacesAndNewlines) == warning else {
            return false
        }
        return true
    }
}
