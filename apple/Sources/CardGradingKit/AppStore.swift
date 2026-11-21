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

public struct SubmissionSummary: Sendable, Equatable {
    public var count: Int
    public var totalFees: Double
    public var totalRawValue: Double
    public var estimatedGradedValue: Double
    public var estimatedNetGain: Double

    public static let empty = SubmissionSummary(
        count: 0,
        totalFees: 0,
        totalRawValue: 0,
        estimatedGradedValue: 0,
        estimatedNetGain: 0
    )

    public init(
        count: Int,
        totalFees: Double,
        totalRawValue: Double,
        estimatedGradedValue: Double,
        estimatedNetGain: Double
    ) {
        self.count = count
        self.totalFees = totalFees
        self.totalRawValue = totalRawValue
        self.estimatedGradedValue = estimatedGradedValue
        self.estimatedNetGain = estimatedNetGain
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
    @Published public var modelURL: String {
        didSet { defaults.set(modelURL, forKey: Keys.modelURL) }
    }
    @Published public var modelName: String {
        didSet { defaults.set(modelName, forKey: Keys.modelName) }
    }
    @Published public var backupFolder: String {
        didSet { defaults.set(backupFolder, forKey: Keys.backupFolder) }
    }

    // MARK: - AI Engine & On-Device Vision State

    @Published public private(set) var aiStatus: AIStatusResponse?
    @Published public private(set) var isLoadingAIStatus: Bool = false
    @Published public private(set) var visionIndexStats: OnDeviceIndexStats = .empty
    @Published public private(set) var isIndexingVision: Bool = false
    @Published public private(set) var visionIndexProgress: (done: Int, total: Int)?

    // MARK: - Toast / Feedback

    @Published public private(set) var toastMessage: String?

    public let cache: OfflineCache
    public let visionEngine = OnDeviceVisionEngine()
    private let defaults: UserDefaults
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
        static let modelURL = "cardgrading.modelURL"
        static let modelName = "cardgrading.modelName"
        static let backupFolder = "cardgrading.backupFolder"
    }

    public init(
        defaultServerURL: String = "http://127.0.0.1:8765",
        cache: OfflineCache = OfflineCache(),
        userDefaults: UserDefaults = .standard
    ) {
        self.cache = cache
        self.defaults = userDefaults
        self.serverURLString = userDefaults.string(forKey: Keys.serverURL) ?? defaultServerURL
        self.authToken = userDefaults.string(forKey: Keys.authToken) ?? ""
        self.scanBatch = userDefaults.string(forKey: Keys.scanBatch) ?? ""
        let storedRes = userDefaults.integer(forKey: Keys.scanResolution)
        self.scanResolution = storedRes > 0 ? storedRes : 300
        self.selectedDevice = userDefaults.string(forKey: Keys.selectedDevice) ?? ""
        self.importFolder = userDefaults.string(forKey: Keys.importFolder) ?? ""
        self.modelURL = userDefaults.string(forKey: Keys.modelURL) ?? ""
        self.modelName = userDefaults.string(forKey: Keys.modelName) ?? ""
        self.backupFolder = userDefaults.string(forKey: Keys.backupFolder) ?? ""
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

    private static let rareFindTags: Set<String> = [
        "High Series SP",
        "Rookie",
        "Hall of Fame",
        "All-Time Icon",
        "Variation / Error",
    ]

    public var topOpportunities: [Card] {
        keptCards
            .filter { $0.opportunityScore >= 30 }
            .sorted { a, b in
                if a.opportunityScore != b.opportunityScore {
                    return a.opportunityScore > b.opportunityScore
                }
                return CardLogic.worth(a) > CardLogic.worth(b)
            }
    }

    public var submissionQueueCards: [Card] {
        keptCards.filter { CardLogic.triageStatus(of: $0) == .submit }
    }

    public var rescanQueueCards: [Card] {
        keptCards.filter { CardLogic.triageStatus(of: $0) == .rescan600 }
    }

    public var rareFindsCards: [Card] {
        keptCards
            .filter { card in
                card.scarcityTags.contains(where: Self.rareFindTags.contains)
            }
            .sorted { a, b in
                if a.opportunityScore != b.opportunityScore {
                    return a.opportunityScore > b.opportunityScore
                }
                return CardLogic.worth(a) > CardLogic.worth(b)
            }
    }

    public var submissionSummary: SubmissionSummary {
        let queued = submissionQueueCards
        guard !queued.isEmpty else { return .empty }
        let totalFees = Double(queued.count) * state.settings.fee
        let totalRawValue = queued.reduce(0.0) { $0 + CardLogic.worth($1) }
        let estimatedGradedValue = queued.reduce(0.0) { $0 + Self.estimatedGradedPrice(for: $1) }
        let estimatedNetGain = estimatedGradedValue - totalRawValue - totalFees
        return SubmissionSummary(
            count: queued.count,
            totalFees: totalFees,
            totalRawValue: totalRawValue,
            estimatedGradedValue: estimatedGradedValue,
            estimatedNetGain: estimatedNetGain
        )
    }

    private static func estimatedGradedPrice(for card: Card) -> Double {
        if let p = Double(card.judgedPrice), p > 0 { return p }
        if let p = Double(card.upsidePrice), p > 0 { return p }
        if let p = Double(card.longPrice), p > 0 { return p }
        if let best = CardLogic.bestPricedGrade(card) {
            switch best {
            case 10: if let p = Double(card.pricePsa10), p > 0 { return p }
            case 9: if let p = Double(card.pricePsa9), p > 0 { return p }
            case 8: if let p = Double(card.pricePsa8), p > 0 { return p }
            case 7: if let p = Double(card.pricePsa7), p > 0 { return p }
            case 6: if let p = Double(card.pricePsa6), p > 0 { return p }
            default: break
            }
        }
        return 0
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
            activeSet: activeSetFilter,
            settings: state.settings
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

    public var totalLibraryValue: Double {
        keptCards.reduce(0) { $0 + CardLogic.worth($1) }
    }

    public var needsLookCount: Int {
        state.cards.filter(CardLogic.needsLook).count
    }

    public var undecidedDuplicatesCount: Int {
        state.cards.filter(CardLogic.isUndecidedDuplicate).count
    }

    public var worthGradingCount: Int {
        keptCards.filter { CardLogic.isWorthGrading($0, settings: state.settings) }.count
    }

    public var unreadCount: Int {
        state.cards.filter(CardLogic.isUnread).count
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
        await refreshVisionIndexStats()
        await refresh()
        await refreshVisionIndexStats()
        if connectionStatus.isOnline && state.scanner {
            await loadScanners(notify: false)
        }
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
            if modelURL.isEmpty {
                modelURL = fetched.defaults.url
            }
            if modelName.isEmpty {
                modelName = fetched.defaults.model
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
        } catch {
            let msg = error.localizedDescription
            connectionStatus = .offline(msg)
            if state.cards.isEmpty, let cached = await cache.loadSnapshot() {
                state = cached.state
                lastSyncedAt = cached.savedAt
            }
        }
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

    public func exportSubmissionCSV() async -> String? {
        guard let client else {
            showToast("Offline — connect to your Mac to export CSV")
            return nil
        }
        do {
            return try await client.fetchSubmissionCSV()
        } catch {
            showToast(error.localizedDescription)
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
                secondLook: wasSecond,
                url: modelURL.isEmpty ? state.defaults.url : modelURL,
                model: modelName.isEmpty ? state.defaults.model : modelName
            )
            if wasSecond { scanSecondLook = false }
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
        do {
            let started = try await client.startImportFolder(
                batch: batch,
                folder: folder,
                singleSided: scanSingleSided,
                secondLook: wasSecond,
                url: modelURL.isEmpty ? state.defaults.url : modelURL,
                model: modelName.isEmpty ? state.defaults.model : modelName
            )
            if wasSecond { scanSecondLook = false }
            updateJob(started)
        } catch {
            showToast(error.localizedDescription)
        }
    }

    public func uploadCapturedCards(
        batch: String,
        items: [CardUploadItem],
        singleSided: Bool,
        secondLook: Bool
    ) async -> Bool {
        guard let client else { showToast("Connect to your Mac first"); return false }
        let trimmed = batch.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { showToast("Enter a box name first"); return false }
        do {
            let started = try await client.uploadCards(
                batch: trimmed,
                cards: items,
                singleSided: singleSided,
                secondLook: secondLook,
                url: modelURL.isEmpty ? state.defaults.url : modelURL,
                model: modelName.isEmpty ? state.defaults.model : modelName
            )
            scanBatch = trimmed
            updateJob(started)
            return true
        } catch {
            showToast(error.localizedDescription)
            return false
        }
    }

    public func retryFailedScan(_ failed: FailedScan) async {
        guard let client else { return }
        let batch = failed.batch.isEmpty ? scanBatch : failed.batch
        do {
            let started = try await client.retryFailedScan(
                name: failed.name,
                batch: batch,
                url: modelURL.isEmpty ? state.defaults.url : modelURL,
                model: modelName.isEmpty ? state.defaults.model : modelName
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
            await cache.invalidateImage(relativePath: Self.heatmapCacheKey(cardId: cardId, side: side))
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
            await cache.invalidateImage(relativePath: Self.heatmapCacheKey(cardId: cardId, side: "front"))
            await cache.invalidateImage(relativePath: Self.heatmapCacheKey(cardId: cardId, side: "back"))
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

    public func startProcess(redo: Bool) async {
        guard let client else { return }
        do {
            updateJob(try await client.startProcess(
                url: modelURL.isEmpty ? state.defaults.url : modelURL,
                model: modelName.isEmpty ? state.defaults.model : modelName,
                redo: redo,
                batch: toolsBatch
            ))
        } catch {
            showToast(error.localizedDescription)
        }
    }

    public func startIdentify(redo: Bool) async {
        guard let client else { return }
        do {
            updateJob(try await client.startIdentify(
                url: modelURL.isEmpty ? state.defaults.url : modelURL,
                model: modelName.isEmpty ? state.defaults.model : modelName,
                redo: redo,
                batch: toolsBatch
            ))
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

    // MARK: - AI Deep Inspection, Heatmaps, Surface Sweep & Visual Search

    private static func heatmapCacheKey(cardId: String, side: String) -> String {
        "heatmap/\(cardId)/\(side)"
    }

    private static func reliefCacheKey(cardId: String) -> String {
        "relief/\(cardId)"
    }

    public func loadAIInspection(cardId: String) async -> AIInspectionResponse? {
        guard !cardId.isEmpty, let client, connectionStatus.isOnline else { return nil }
        do {
            return try await client.fetchAIInspection(cardId)
        } catch {
            return nil
        }
    }

    public func runAIDeepInspect(cardId: String, force: Bool = false) async -> AIInspectionResponse? {
        guard !cardId.isEmpty else { return nil }
        guard let client, connectionStatus.isOnline else {
            showToast("Offline — connect to your Mac for AI Deep Inspect")
            return nil
        }
        do {
            let response = try await client.runAIInspection(cardId, force: force)
            await refresh()
            if let mode = response.report?.mode {
                showToast(mode == "vlm" ? "AI Deep Inspect complete" : "Surface pre-scan complete (offline CV)")
            }
            return response
        } catch {
            showToast(error.localizedDescription)
            return nil
        }
    }

    public func loadHeatmap(cardId: String, side: String, forceRefresh: Bool = false) async -> Data? {
        guard !cardId.isEmpty else { return nil }
        let key = Self.heatmapCacheKey(cardId: cardId, side: side)
        let cached = await cache.cachedImage(relativePath: key, width: nil)
        if !forceRefresh, let cached, !connectionStatus.isOnline {
            return cached.data
        }
        guard let client else { return cached?.data }
        do {
            let fetched = try await client.fetchHeatmapImageData(
                cardId: cardId,
                side: side,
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

    public func loadSurfaceRelief(cardId: String, forceRefresh: Bool = false) async -> Data? {
        guard !cardId.isEmpty else { return nil }
        let key = Self.reliefCacheKey(cardId: cardId)
        let cached = await cache.cachedImage(relativePath: key, width: nil)
        if !forceRefresh, let cached, !connectionStatus.isOnline {
            return cached.data
        }
        guard let client else { return cached?.data }
        do {
            let fetched = try await client.fetchSurfaceReliefImageData(
                cardId: cardId,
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

    public func submitSurfaceSweep(
        cardId: String,
        frames: [Data]
    ) async throws -> (response: SurfaceSweepResponse, reliefImageData: Data?) {
        guard let client, connectionStatus.isOnline else {
            throw APIError.networkError("Connect to your Mac server to analyze raking-light surface frames.")
        }
        let response = try await client.submitSurfaceSweep(cardId: cardId, frames: frames)
        let reliefKey = Self.reliefCacheKey(cardId: cardId)
        await cache.invalidateImage(relativePath: reliefKey)
        let reliefData = await loadSurfaceRelief(cardId: cardId, forceRefresh: true)
        if let idx = state.cards.firstIndex(where: { $0.cardId == cardId }) {
            state.cards[idx].hasSurfaceRelief = true
        }
        await refresh()
        showToast("Raking-light surface sweep saved")
        return (response, reliefData)
    }

    public func verifyPhysicalDuplicate(
        cardId: String,
        otherCardId: String? = nil
    ) async -> DuplicateVerifyResponse? {
        guard !cardId.isEmpty else { return nil }
        guard let client, connectionStatus.isOnline else {
            showToast("Offline — connect to your Mac to verify physical copy")
            return nil
        }
        do {
            return try await client.verifyPhysicalDuplicate(cardId: cardId, otherCardId: otherCardId)
        } catch {
            showToast(error.localizedDescription)
            return nil
        }
    }

    public func loadSimilarCards(cardId: String, topK: Int = 6) async -> [SimilarCardMatch] {
        guard !cardId.isEmpty, let client, connectionStatus.isOnline else { return [] }
        do {
            return try await client.fetchSimilarCards(cardId, topK: topK)
        } catch {
            showToast(error.localizedDescription)
            return []
        }
    }

    public func refreshAIStatus(notify: Bool = false) async {
        guard let client, connectionStatus.isOnline else { return }
        isLoadingAIStatus = true
        defer { isLoadingAIStatus = false }
        do {
            aiStatus = try await client.fetchAIStatus()
            if notify {
                showToast("AI engine status refreshed")
            }
        } catch {
            if notify {
                showToast(error.localizedDescription)
            }
        }
    }

    public func saveAIConfig(_ config: AIConfigDTO) async -> Bool {
        guard let client, connectionStatus.isOnline else {
            showToast("Offline — connect to your Mac to save AI settings")
            return false
        }
        do {
            let saved = try await client.saveAIConfig(config)
            if var current = aiStatus {
                current.config = saved
                aiStatus = current
            }
            if !saved.url.isEmpty {
                modelURL = saved.url
            }
            if !saved.model.isEmpty {
                modelName = saved.model
            }
            showToast("AI engine configuration saved")
            return true
        } catch {
            showToast(error.localizedDescription)
            return false
        }
    }

    public func startBatchAIInspect(minScore: Int = 35, limit: Int = 25, force: Bool = false) async {
        guard let client, connectionStatus.isOnline else {
            showToast("Offline — connect to your Mac to batch inspect")
            return
        }
        do {
            updateJob(try await client.startBatchAIInspect(
                minScore: minScore,
                limit: limit,
                force: force,
                box: toolsBatch
            ))
        } catch {
            showToast(error.localizedDescription)
        }
    }

    public func startEmbeddingIndex(force: Bool = false) async {
        guard let client, connectionStatus.isOnline else {
            showToast("Offline — connect to your Mac to build visual index")
            return
        }
        do {
            updateJob(try await client.startEmbeddingIndex(force: force, sync: false))
        } catch {
            showToast(error.localizedDescription)
        }
    }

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
