import CoreGraphics
import Foundation
import ImageIO
import Vision

// MARK: - Compatibility Typealias

/// Alias aligning `SetInventory` with callers referencing `SetProgress`.
public typealias SetProgress = SetInventory

// MARK: - Public Data Models

public enum OwnershipStatus: Sendable, Equatable {
    case owned(count: Int, bestCardId: String)
    case missingFromSet(setName: String, cardNumber: String)
    case notInLibrary
}

public struct OfflineCardMatch: Identifiable, Sendable, Equatable {
    public var id: String { card.cardId }
    public var card: Card
    public var score: Double
    public var visualDistance: Float?
    public var matchReason: String

    public init(
        card: Card,
        score: Double,
        visualDistance: Float? = nil,
        matchReason: String
    ) {
        self.card = card
        self.score = score
        self.visualDistance = visualDistance
        self.matchReason = matchReason
    }
}

public struct OnDeviceCardScanResult: Sendable, Equatable {
    public var recognizedLines: [String]
    public var extractedPlayer: String
    public var extractedYear: String
    public var extractedCardNumber: String
    public var extractedBrand: String
    /// Four detected card corners `[topLeft, topRight, bottomRight, bottomLeft]` in UI-oriented normalized `0...1` coordinates.
    public var detectedQuadNormalized: [CGPoint]?
    public var estimatedCenteringLR: String?
    public var estimatedCenteringTB: String?
    public var matches: [OfflineCardMatch]
    public var ownershipStatus: OwnershipStatus
    public var processingMs: Int
    /// The text as it was read, piece by piece with its place: what the card is found in the set lists by.
    public var lines: [ReadLine]
    /// How much the photo looks like the owner's own cards of each set that they have cards of
    /// (by the set's id, see `GuideSet.id`), from 0 to 1.
    public var setLikeness: [String: Double]

    public init(
        recognizedLines: [String] = [],
        extractedPlayer: String = "",
        extractedYear: String = "",
        extractedCardNumber: String = "",
        extractedBrand: String = "",
        detectedQuadNormalized: [CGPoint]? = nil,
        estimatedCenteringLR: String? = nil,
        estimatedCenteringTB: String? = nil,
        matches: [OfflineCardMatch] = [],
        ownershipStatus: OwnershipStatus = .notInLibrary,
        processingMs: Int = 0,
        lines: [ReadLine] = [],
        setLikeness: [String: Double] = [:]
    ) {
        self.lines = lines
        self.setLikeness = setLikeness
        self.recognizedLines = recognizedLines
        self.extractedPlayer = extractedPlayer
        self.extractedYear = extractedYear
        self.extractedCardNumber = extractedCardNumber
        self.extractedBrand = extractedBrand
        self.detectedQuadNormalized = detectedQuadNormalized
        self.estimatedCenteringLR = estimatedCenteringLR
        self.estimatedCenteringTB = estimatedCenteringTB
        self.matches = matches
        self.ownershipStatus = ownershipStatus
        self.processingMs = processingMs
    }
}

public struct OnDeviceIndexStats: Sendable, Equatable {
    public var indexedCount: Int
    public var totalCachedCount: Int
    public var isIndexing: Bool

    public static let empty = OnDeviceIndexStats(
        indexedCount: 0,
        totalCachedCount: 0,
        isIndexing: false
    )

    public init(indexedCount: Int, totalCachedCount: Int, isIndexing: Bool) {
        self.indexedCount = indexedCount
        self.totalCachedCount = totalCachedCount
        self.isIndexing = isIndexing
    }
}

/// One piece of text that was read on a photo, and where it stands: the box is in parts of the
/// photo's width and height, from its top left corner.
public struct ReadLine: Codable, Sendable, Equatable {
    public var text: String
    public var x: Double
    public var y: Double
    public var width: Double
    public var height: Double

    public init(_ text: String, x: Double = 0, y: Double = 0, width: Double = 0, height: Double = 0) {
        self.text = text
        self.x = x
        self.y = y
        self.width = width
        self.height = height
    }
}

public enum OnDeviceVisionError: Error, LocalizedError, Sendable {
    case invalidImageData
    case featurePrintUnavailable

    public var errorDescription: String? {
        switch self {
        case .invalidImageData:
            return "Could not decode image data for Vision analysis."
        case .featurePrintUnavailable:
            return "Apple Vision did not return a FeaturePrint observation."
        }
    }
}

// MARK: - On-Device Neural Engine Vision Engine

/// A thread of its own for whatever reads text with Vision.
///
/// Vision waits there for work that needs one of the few threads which Swift shares among all tasks. Called on those
/// themselves, it stops the app for good as soon as every one of them waits like that.
@globalActor
public actor VisionActor {
    public static let shared = VisionActor()
    private let thread = DispatchSerialQueue(label: "CardAtlas.Vision", qos: .userInitiated)
    public nonisolated var unownedExecutor: UnownedSerialExecutor { thread.asUnownedSerialExecutor() }
}

/// Offline Apple Vision + Neural Engine card matcher and OCR engine for iOS and macOS.
public actor OnDeviceVisionEngine {
    private let thread = DispatchSerialQueue(label: "CardAtlas.VisionEngine", qos: .userInitiated)
    /// Not one of the threads that all tasks share, for the reason that ``VisionActor`` gives.
    public nonisolated var unownedExecutor: UnownedSerialExecutor { thread.asUnownedSerialExecutor() }

    private struct ArchivedRecord: Codable {
        var frontFile: String
        var observationData: Data
    }

    private struct DiskArchive: Codable {
        var version: Int
        var records: [String: ArchivedRecord]
    }

    private struct LoadedEntry {
        var frontFile: String
        var observation: VNFeaturePrintObservation
        var archivedData: Data
    }

    private static let archiveVersion = 1
    private static let thumbnailWidths: [Int?] = [360, 900, nil, 120]

    private let storageURL: URL
    private var entries: [String: LoadedEntry] = [:]
    private var source: ScanSource?

    func selectSource(_ current: ScanSource) {
        source = current
    }

    private func indexedIDs(for cards: [Card]) -> Set<String> {
        Set(cards.compactMap { card in
            guard !CardLogic.isRescan(card) else { return nil }
            if let source, entries[card.cardId]?.frontFile != source.key(card.frontFile, stamp: card.imageStamp) {
                return nil
            }
            return card.cardId
        })
    }
    private var loadedFromDisk: Bool = false
    private var isIndexingNow: Bool = false

    public init(storageURL: URL? = nil) {
        if let storageURL {
            self.storageURL = storageURL
        } else {
            let appSupport = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask).first
                ?? FileManager.default.temporaryDirectory
            self.storageURL = appSupport
                .appendingPathComponent("CardGrading/OfflineCache", isDirectory: true)
                .appendingPathComponent("featureprints.bin")
        }
    }

    // MARK: - FeaturePrint Indexing & Persistence

    /// Computes a Neural Engine `VNFeaturePrintObservation` directly from encoded image bytes (JPEG/PNG/HEIC/TIFF).
    public nonisolated func computeFeaturePrint(from imageData: Data) throws -> VNFeaturePrintObservation {
        guard let cgImage = Self.decodeUprightCGImage(from: imageData) else {
            throw OnDeviceVisionError.invalidImageData
        }
        return try Self.computeFeaturePrint(from: cgImage)
    }

    /// Computes a `VNFeaturePrintObservation` from a `CGImage`.
    private nonisolated static func computeFeaturePrint(from cgImage: CGImage) throws -> VNFeaturePrintObservation {
        let request = VNGenerateImageFeaturePrintRequest()
        let handler = VNImageRequestHandler(cgImage: cgImage, orientation: .up, options: [:])
        try handler.perform([request])
        guard let observation = request.results?.first as? VNFeaturePrintObservation else {
            throw OnDeviceVisionError.featurePrintUnavailable
        }
        return observation
    }

    /// The text on a photo of a card, piece by piece, with where each piece stands.
    public nonisolated static func readText(from imageData: Data) -> [ReadLine] {
        guard let cgImage = decodeUprightCGImage(from: imageData) else { return [] }
        return readText(in: cgImage)
    }

    /// The text on an upright image, piece by piece. Names and card numbers are read as they are
    /// printed: nothing is corrected towards a word of the language.
    public nonisolated static func readText(in cgImage: CGImage) -> [ReadLine] {
        let request = VNRecognizeTextRequest()
        request.recognitionLevel = .accurate
        request.usesLanguageCorrection = false
        request.recognitionLanguages = ["en-US"]
        try? VNImageRequestHandler(cgImage: cgImage, orientation: .up, options: [:]).perform([request])
        return readLines(from: request.results ?? [])
    }

    private nonisolated static func readLines(from observations: [VNRecognizedTextObservation]) -> [ReadLine] {
        observations.compactMap { observation in
            guard let text = observation.topCandidates(1).first?.string.trimmingCharacters(in: .whitespacesAndNewlines),
                  !text.isEmpty else {
                return nil
            }
            let box = observation.boundingBox
            return ReadLine(
                text,
                x: Double(box.minX),
                y: Double(1.0 - box.maxY),
                width: Double(box.width),
                height: Double(box.height)
            )
        }
    }

    /// How far two prints are apart, on the scale of the newer prints (about 0 to 2); `nil` when
    /// they cannot be compared.
    public nonisolated static func printDistance(
        _ print: VNFeaturePrintObservation,
        _ other: VNFeaturePrintObservation
    ) -> Float? {
        var distance: Float = 0
        do {
            try print.computeDistance(&distance, to: other)
        } catch {
            return nil
        }
        // the older prints measure on a scale of about 0 to 30
        if print.requestRevision == VNGenerateImageFeaturePrintRequestRevision1
            && other.requestRevision == VNGenerateImageFeaturePrintRequestRevision1 {
            return distance / 18.0
        }
        return distance
    }

    /// Indexes a single card's image bytes directly into the persistent FeaturePrint store.
    public func indexImageData(_ imageData: Data, for cardId: String, frontFile: String = "") throws {
        loadFromDiskIfNeeded()
        let observation = try computeFeaturePrint(from: imageData)
        let archived = try NSKeyedArchiver.archivedData(
            withRootObject: observation,
            requiringSecureCoding: true
        )
        entries[cardId] = LoadedEntry(
            frontFile: frontFile,
            observation: observation,
            archivedData: archived
        )
        saveToDisk()
    }

    /// Removes all stored FeaturePrints from memory and disk.
    public func clearIndex() {
        entries.removeAll()
        loadedFromDisk = true
        try? FileManager.default.removeItem(at: storageURL)
    }

    /// Reports how many cached library thumbnails currently have indexed Neural Engine FeaturePrints.
    public func stats(for cards: [Card], cache: OfflineCache) async -> OnDeviceIndexStats {
        loadFromDiskIfNeeded()
        let source = self.source
        let eligible = cards.filter { !CardLogic.isRescan($0) && !$0.frontFile.isEmpty }
        var totalCached = 0
        var indexed = 0

        for card in eligible {
            let path = source?.key(card.frontFile, stamp: card.imageStamp) ?? card.frontFile
            let hasCached = await Self.cachedThumbnailData(path: path, cache: cache) != nil
            if hasCached {
                totalCached += 1
            }
            if let entry = entries[card.cardId],
               (source == nil && entry.frontFile.isEmpty) || entry.frontFile == path {
                indexed += 1
            }
        }
        return OnDeviceIndexStats(
            indexedCount: indexed,
            totalCachedCount: totalCached,
            isIndexing: isIndexingNow
        )
    }

    /// Builds and persists Neural Engine FeaturePrints for all cached card thumbnails in `OfflineCache`.
    public func indexThumbnails(
        for cards: [Card],
        cache: OfflineCache,
        progress: (@Sendable (Int, Int) -> Void)? = nil
    ) async -> OnDeviceIndexStats {
        loadFromDiskIfNeeded()
        isIndexingNow = true
        defer { isIndexingNow = false }

        let eligible = cards.filter { !CardLogic.isRescan($0) && !$0.frontFile.isEmpty }
        let source = self.source
        var cachedCards: [(Card, String, Data)] = []
        cachedCards.reserveCapacity(eligible.count)

        for card in eligible {
            let path = source?.key(card.frontFile, stamp: card.imageStamp) ?? card.frontFile
            if let data = await Self.cachedThumbnailData(path: path, cache: cache) {
                cachedCards.append((card, path, data))
            }
        }

        let total = cachedCards.count
        progress?(0, total)

        var done = 0
        var dirtyCount = 0

        for (card, path, imageData) in cachedCards {
            if Task.isCancelled || source != self.source { break }

            let alreadyCurrent: Bool = {
                guard let existing = entries[card.cardId] else { return false }
                return existing.frontFile == path
            }()

            if !alreadyCurrent {
                if let observation = try? computeFeaturePrint(from: imageData),
                   let archived = try? NSKeyedArchiver.archivedData(
                       withRootObject: observation,
                       requiringSecureCoding: true
                   ) {
                    entries[card.cardId] = LoadedEntry(
                        frontFile: path,
                        observation: observation,
                        archivedData: archived
                    )
                    dirtyCount += 1
                }
            }

            done += 1
            progress?(done, total)

            if dirtyCount > 0 && dirtyCount % 25 == 0 {
                saveToDisk()
            }
        }

        if !eligible.isEmpty && !Task.isCancelled && source == self.source {
            let validIds = Set(eligible.map(\.cardId))
            let beforeCount = entries.count
            entries = entries.filter { validIds.contains($0.key) }
            if entries.count != beforeCount {
                dirtyCount += 1
            }
        }

        if dirtyCount > 0 {
            saveToDisk()
        }

        let indexedCount = eligible.filter { card in
            guard let entry = entries[card.cardId] else { return false }
            let path = source?.key(card.frontFile, stamp: card.imageStamp) ?? card.frontFile
            return (source == nil && entry.frontFile.isEmpty) || entry.frontFile == path
        }.count

        return OnDeviceIndexStats(
            indexedCount: indexedCount,
            totalCachedCount: total,
            isIndexing: false
        )
    }

    // MARK: - On-Device Card Image Analysis

    /// Runs on-device rectangle detection, accurate Vision OCR, Neural Engine FeaturePrint matching,
    /// border-centering estimation, and ownership/want-list resolution completely offline.
    public func analyzeCardImage(
        _ imageData: Data,
        cards: [Card],
        sets: [SetProgress]
    ) async -> OnDeviceCardScanResult {
        loadFromDiskIfNeeded()
        let clock = ContinuousClock()
        let start = clock.now

        guard let cgImage = Self.decodeUprightCGImage(from: imageData) else {
            return OnDeviceCardScanResult(
                ownershipStatus: .notInLibrary,
                processingMs: Self.elapsedMilliseconds(since: start, clock: clock)
            )
        }

        // 1. Detect trading card quadrilateral (standard 2.5x3.5 -> aspect ~0.714)
        let rectRequest = CardRectangle.request(live: false)

        // 2. Accurate OCR with language correction disabled for proper names & card numbers
        let textRequest = VNRecognizeTextRequest()
        textRequest.recognitionLevel = .accurate
        textRequest.usesLanguageCorrection = false
        textRequest.recognitionLanguages = ["en-US"]

        let fullHandler = VNImageRequestHandler(cgImage: cgImage, orientation: .up, options: [:])
        try? fullHandler.perform([rectRequest, textRequest])

        let rectObservation = rectRequest.results?.first
        let detectedQuad = rectObservation.map(CardRectangle.corners)

        let lines = Self.readLines(from: textRequest.results ?? [])
        let recognizedLines: [String] = lines.map(\.text)

        let parsed = Self.parseCardText(lines: recognizedLines)

        // Crop to detected card bounding box when available so background clutter doesn't dilute FeaturePrint.
        // Also compare the full image in case the input is already a cropped card (where VNDetectRectangles
        // can lock onto the inner picture frame inside the border) and take the tighter visual distance.
        let croppedCardImage = Self.cropCardImage(cgImage, visionBoundingBox: rectObservation?.boundingBox)
        let cardImage = croppedCardImage ?? cgImage

        // 3. Compute FeaturePrint and compare against indexed library prints
        var visualDistances: [String: Float] = [:]
        var queryPrints: [VNFeaturePrintObservation] = []
        if let fullPrint = try? Self.computeFeaturePrint(from: cgImage) {
            queryPrints.append(fullPrint)
        }
        if let croppedCardImage,
           croppedCardImage.width < cgImage.width || croppedCardImage.height < cgImage.height,
           let cropPrint = try? Self.computeFeaturePrint(from: croppedCardImage) {
            queryPrints.append(cropPrint)
        }
        if !queryPrints.isEmpty {
            let validIds = indexedIDs(for: cards)
            for (cardId, entry) in entries where validIds.contains(cardId) {
                var bestDist: Float?
                for queryPrint in queryPrints {
                    guard let distance = Self.printDistance(queryPrint, entry.observation) else { continue }
                    if bestDist == nil || distance < bestDist! {
                        bestDist = distance
                    }
                }
                if let bestDist {
                    visualDistances[cardId] = bestDist
                }
            }
        }

        // 4. Lightweight on-device border centering preview (prefer full image when already card-proportioned)
        let aspect = Double(min(cgImage.width, cgImage.height)) / Double(max(1, max(cgImage.width, cgImage.height)))
        let centeringSource = (aspect >= 0.60 && aspect <= 0.82) ? cgImage : cardImage
        let centering = Self.estimateBorderCentering(in: centeringSource) ?? Self.estimateBorderCentering(in: cardImage)

        // 5. Fuse visual + OCR signals and determine ownership / want-list status
        let (matches, ownershipStatus) = Self.matchAgainstLibrary(
            parsed: parsed,
            visualDistances: visualDistances,
            cards: cards,
            sets: sets
        )

        return OnDeviceCardScanResult(
            recognizedLines: recognizedLines,
            extractedPlayer: parsed.player,
            extractedYear: parsed.year,
            extractedCardNumber: parsed.cardNumber,
            extractedBrand: parsed.brand,
            detectedQuadNormalized: detectedQuad,
            estimatedCenteringLR: centering?.lr,
            estimatedCenteringTB: centering?.tb,
            matches: matches,
            ownershipStatus: ownershipStatus,
            processingMs: Self.elapsedMilliseconds(since: start, clock: clock),
            lines: lines,
            setLikeness: Self.setLikeness(visualDistances: visualDistances, cards: cards)
        )
    }

    /// Computes FeaturePrint visual likeness against the owner's indexed cards for an already-upright image.
    public func setLikeness(for cgImage: CGImage, cards: [Card]) -> [String: Double] {
        loadFromDiskIfNeeded()
        guard !entries.isEmpty,
              let queryPrint = try? Self.computeFeaturePrint(from: cgImage) else {
            return [:]
        }
        let validIds = indexedIDs(for: cards)
        var visualDistances: [String: Float] = [:]
        for (cardId, entry) in entries where validIds.contains(cardId) {
            if let distance = Self.printDistance(queryPrint, entry.observation) {
                visualDistances[cardId] = distance
            }
        }
        return Self.setLikeness(visualDistances: visualDistances, cards: cards)
    }

    /// How much a photo looks like the owner's cards of each set, from how far its print is from
    /// the prints of those cards (see `GuideMatcher.likeness`). A card whose set is not known says nothing.
    public nonisolated static func setLikeness(visualDistances: [String: Float], cards: [Card]) -> [String: Double] {
        var distances: [GuideMatcher.PrintDistance] = []
        for card in cards where !CardLogic.isRescan(card) {
            guard let distance = visualDistances[card.cardId] else { continue }
            let year = card.year.trimmingCharacters(in: .whitespaces)
            guard !year.isEmpty, !card.brand.trimmingCharacters(in: .whitespaces).isEmpty else { continue }
            distances.append(GuideMatcher.PrintDistance(
                setId: GuideSet.id(year: year, brand: card.brand), distance: Double(distance)
            ))
        }
        return GuideMatcher.likeness(from: distances)
    }

    // MARK: - Pure Testable OCR Text Parser

    private static let knownBrands: [(pattern: String, canonical: String)] = [
        ("UPPER DECK", "UPPER DECK"),
        ("UPPERDECK", "UPPER DECK"),
        ("PRO SET", "PRO SET"),
        ("PROSET", "PRO SET"),
        ("PRO LINE", "PRO LINE"),
        ("PROLINE", "PRO LINE"),
        ("ACTION PACKED", "ACTION PACKED"),
        ("UD CHOICE", "UD CHOICE"),
        ("WILD CARD", "WILD CARD"),
        ("BE A PLAYER", "BE A PLAYER"),
        ("KELLOGG'S", "KELLOGG'S"),
        ("KELLOGGS", "KELLOGG'S"),
        ("SPX", "SPX"),
        ("SPORTFLICS", "SPORTFLICS"),
        ("STUDIO", "STUDIO"),
        ("FLAIR", "FLAIR"),
        ("PACIFIC", "PACIFIC"),
        ("PLAYOFF", "PLAYOFF"),
        ("NBA HOOPS", "NBA HOOPS"),
        ("NBAHOOPS", "NBA HOOPS"),
        ("PARKHURST", "PARKHURST"),
        ("STAR COMPANY", "STAR"),
        ("STAR CO", "STAR"),
        ("TOPPS CHROME", "TOPPS CHROME"),
        ("TOPPS HERITAGE", "TOPPS HERITAGE"),
        ("TOPPS TRADED", "TOPPS TRADED"),
        ("TOPPS MINI", "TOPPS MINI"),
        ("BOWMAN CHROME", "BOWMAN CHROME"),
        ("STADIUM CLUB", "STADIUM CLUB"),
        ("O-PEE-CHEE", "O-PEE-CHEE"),
        ("O PEE CHEE", "O-PEE-CHEE"),
        ("OPEECHEE", "O-PEE-CHEE"),
        ("OPC", "O-PEE-CHEE"),
        ("PANINI PRIZM", "PRIZM"),
        ("PRIZM", "PRIZM"),
        ("TOPPS", "TOPPS"),
        ("FLEER", "FLEER"),
        ("DONRUSS", "DONRUSS"),
        ("BOWMAN", "BOWMAN"),
        ("PANINI", "PANINI"),
        ("SCORE", "SCORE"),
        ("LEAF", "LEAF"),
        ("SKYBOX", "SKYBOX"),
        ("HOOPS", "NBA HOOPS"),
        ("PINNACLE", "PINNACLE"),
        ("FINEST", "FINEST"),
        ("ULTRA", "ULTRA"),
    ]

    private static let positionTokens: Set<String> = [
        "PITCHER", "CATCHER", "OUTFIELD", "OUTFIELDER", "INFIELD", "INFIELDER",
        "SHORTSTOP", "FIRST BASE", "SECOND BASE", "THIRD BASE", "FIRST BASEMAN",
        "SECOND BASEMAN", "THIRD BASEMAN", "LEFT FIELD", "CENTER FIELD", "RIGHT FIELD",
        "DESIGNATED HITTER", "MANAGER", "COACH", "QUARTERBACK", "RUNNING BACK",
        "WIDE RECEIVER", "TIGHT END", "LINEBACKER", "GUARD", "FORWARD", "CENTER",
        "DEFENSIVE END", "DEFENSIVE TACKLE", "CORNERBACK", "SAFETY", "PUNTER", "TACKLE",
        "OFFENSIVE TACKLE", "OFFENSIVE GUARD", "KICKER", "PLACEKICKER", "FULLBACK",
        "POINT GUARD", "SHOOTING GUARD", "SMALL FORWARD", "POWER FORWARD",
        "LEFT WING", "RIGHT WING", "DEFENSEMAN", "DEFENCEMAN", "GOALTENDER", "GOALIE", "LW", "RW",
        "P", "C", "1B", "2B", "3B", "SS", "OF", "LF", "CF", "RF", "DH", "IF",
        "QB", "RB", "WR", "TE", "PG", "SG", "SF", "PF",
    ]

    private static let teamKeywords = Set(GuideMatcher.otherClubs + [
        "YANKEES", "RED SOX", "DODGERS", "CUBS", "WHITE SOX", "METS", "GIANTS",
        "CARDINALS", "BRAVES", "PHILLIES", "ASTROS", "PIRATES", "REDS", "TIGERS",
        "ORIOLES", "ATHLETICS", "ROYALS", "TWINS", "BREWERS", "ANGELS", "PADRES",
        "MARINERS", "RANGERS", "BLUE JAYS", "EXPOS", "INDIANS", "GUARDIANS",
        "ROCKIES", "MARLINS", "DIAMONDBACKS", "RAYS", "NATIONALS",
    ])

    private static let boilerplateKeywords: Set<String> = [
        "COPYRIGHT", "PRINTED", "CORP", "INC", "LLC", "CO", "COMPANY", "CHEWING",
        "GUM", "MLB", "MLBPA", "NBA", "NFL", "NHL", "ROOKIE CARD", "ALL-STAR",
        "ALL STAR", "ALL STARS", "ALL-STARS", "CHECKLIST", "RECORD BREAKER", "HIGHLIGHTS", "LEAGUE LEADERS",
        "WORLD SERIES", "HALL OF FAME", "CAREER", "TOTALS", "BATTING", "PITCHING",
        "MAJOR LEAGUE", "TRADING CARDS", "SERIES", "EDITION", "OFFICIAL", "LICENSED",
    ]

    private static let nameSuffixes: Set<String> = ["jr", "sr", "ii", "iii", "iv"]

    /// Only compare logos that explicitly name a known publisher. For example,
    /// SP Authentic may correctly carry an Upper Deck copyright.
    static func conflictingPublisher(series: String, lines: [String]) -> Bool {
        guard let publisher = knownBrands.first(where: { series.hasPrefix($0.canonical + " ") })?.canonical else {
            return false
        }
        return lines.contains { line in
            guard !GuideMatcher.years(in: line).isEmpty else { return false }
            let brand = parseCardText(lines: [line]).brand
            return !brand.isEmpty && GuideMatcher.publisherLine(line, maker: brand)
                && !GuideMatcher.hasImprint(publisher, in: GuideMatcher.words(brand))
        }
    }

    /// Parses Vision OCR text lines from a trading card into structured player, year, card number, and brand fields.
    public static func parseCardText(
        lines: [String]
    ) -> (player: String, year: String, cardNumber: String, brand: String) {
        let cleanedLines = lines
            .map { $0.replacingOccurrences(of: "\\s+", with: " ", options: .regularExpression).trimmingCharacters(in: .whitespacesAndNewlines) }
            .filter { !$0.isEmpty }

        guard !cleanedLines.isEmpty else {
            return ("", "", "", "")
        }

        // 1. A publisher imprint outweighs a brand word in a biography
        // (for example, "one of his finest games").
        var detectedBrand = ""
        var brandPriority = 0
        for line in cleanedLines {
            let upper = line.uppercased()
            if let series = GuideMatcher.printedSeries(in: GuideMatcher.words(upper)) {
                detectedBrand = series
                break
            }
            if brandPriority == 3 { continue }
            for (pattern, canonical) in knownBrands {
                if containsWholePhrase(pattern, in: upper) {
                    let imprint = upper.contains("©") || upper.contains("COPYRIGHT") || upper.contains("CHEWING GUM")
                    let title = upper == pattern || (upper.count <= 28 && !extractYears(from: upper).isEmpty)
                    if (pattern == "LEAF" || pattern == "SCORE") && !imprint && !title { continue }
                    if ["STUDIO", "FLAIR", "PACIFIC", "PLAYOFF", "WILD CARD", "BE A PLAYER"].contains(pattern),
                       !imprint && upper != pattern { continue }
                    let priority = imprint ? 3 : title ? 2 : 1
                    if priority > brandPriority && !detectedBrand.hasPrefix(canonical + " ") {
                        detectedBrand = canonical
                        brandPriority = priority
                    }
                    break
                }
            }
        }

        // 2. Year extraction (1950...2030), prioritizing copyright / brand-adjacent lines over stat rows or birthdates
        var bestYear = ""
        var bestYearPriority = -1

        for line in cleanedLines {
            let upper = line.uppercased()
            let years = extractYears(from: upper)
            guard !years.isEmpty else { continue }

            let isImprint = upper.contains("©") || upper.contains("COPYRIGHT") || upper.contains("PRINTED")
            let namesMaker = !detectedBrand.isEmpty && containsWholePhrase(detectedBrand, in: upper)
            let isBioLine = upper.contains("BORN") || upper.contains("HT:") || upper.contains("WT:") || upper.contains("DRAFTED")
            let isStatRow = upper.split(separator: " ").count >= 4
                && upper.range(of: #"\.\d{3}"#, options: .regularExpression) != nil

            let priority: Int
            if GuideMatcher.publisherLine(upper, maker: detectedBrand) {
                priority = 5
            } else if isImprint {
                priority = 4
            } else if namesMaker {
                priority = 3
            } else if !isBioLine && !isStatRow && upper.count <= 24 {
                priority = 2
            } else if !isBioLine && !isStatRow {
                priority = 1
            } else {
                priority = 0
            }

            if priority > bestYearPriority {
                bestYearPriority = priority
                bestYear = years.last ?? years[0]
            }
        }

        // 3. Card number extraction
        var detectedNumber = ""
        var numberPriority = -1

        for line in cleanedLines {
            let upper = line.uppercased()

            // Priority 3: Explicit `#` or `NO.` prefix (e.g. "#57", "NO. 1", "#US175", "#228A")
            if let explicit = markedCardNumber(in: line), !isValidCardYear(explicit), !isBase(explicit) {
                if 3 > numberPriority {
                    numberPriority = 3
                    detectedNumber = explicit
                }
                continue
            }

            // Priority 2: Standalone short card number line (e.g. "57", "260", "12T", "US175")
            if let standalone = extractStandaloneCardNumber(from: upper), !isValidCardYear(standalone), !isBase(standalone) {
                if 2 > numberPriority {
                    numberPriority = 2
                    detectedNumber = standalone
                }
            }
        }

        // 4. Player name extraction
        var bestPlayer = ""
        var bestPlayerScore = 0.0

        for line in cleanedLines {
            let candidate = cleanPlayerCandidate(from: line, detectedBrand: detectedBrand, detectedYear: bestYear)
            let score = scorePlayerCandidate(candidate, rawLine: line)
            if score > bestPlayerScore {
                bestPlayerScore = score
                bestPlayer = candidate
            }
        }

        return (
            player: bestPlayer,
            year: bestYear,
            cardNumber: detectedNumber,
            brand: detectedBrand
        )
    }

    /// The number that a line marks as the card's: "#57", "No. 12", "Card No. 228 of 660". In a sentence the same
    /// mark says something else: "ranked No. 3 in NL", "No. 1 pick of the draft".
    static func markedCardNumber(in line: String) -> String? {
        guard let mark = line.range(of: #"^[^A-Za-z0-9]*(?i:card\s+)?(?:#|(?i:no)\.?)\s*[A-Za-z0-9-]+"#, options: .regularExpression),
              line[mark.upperBound...].range(of: #"\b(?!of\b)[a-z]{2,}|\b(?i:draft|pick|choice|round)\b"#,
                                             options: .regularExpression) == nil else { return nil }
        return extractExplicitCardNumber(from: line.uppercased())
    }

    /// "2B" in the heading "# 2B 3B HR" of a record, and the position "OF-1B", are no card numbers.
    private static func isBase(_ text: String) -> Bool {
        text.range(of: "^([A-Z]{1,2}-?)?[123]B$", options: .regularExpression) != nil
    }

    // MARK: - Pure Testable Library Matcher & Ownership Resolver

    /// Fuses OCR fields and optional Neural Engine FeaturePrint distances against cached library cards & set checklists.
    public static func matchAgainstLibrary(
        parsed: (player: String, year: String, cardNumber: String, brand: String),
        visualDistances: [String: Float],
        cards: [Card],
        sets: [SetProgress]
    ) -> ([OfflineCardMatch], OwnershipStatus) {
        let keptCards = cards.filter { !CardLogic.isRescan($0) }
        let normParsedPlayer = normalizeName(parsed.player)
        let parsedPlayerTokens = nameTokens(from: parsed.player)
        let parsedSurname = surnameToken(from: parsedPlayerTokens)
        let normParsedNumber = normalizeCardNumber(parsed.cardNumber)
        let normParsedBrand = normalizeBrand(parsed.brand)
        let parsedYear = parsed.year.trimmingCharacters(in: .whitespacesAndNewlines)

        let hasOCRIdentity = !normParsedPlayer.isEmpty || !normParsedNumber.isEmpty

        var rankedMatches: [OfflineCardMatch] = []

        for card in keptCards {
            let rawDistance = visualDistances[card.cardId]
            let visualSim: Double? = rawDistance.map { dist in
                max(0.0, min(1.0, 1.0 - Double(dist) / 1.15))
            }

            let cardPlayerNorm = normalizeName(card.player)
            let cardPlayerTokens = nameTokens(from: card.player)
            let cardSurname = surnameToken(from: cardPlayerTokens)
            let cardNumNorm = normalizeCardNumber(card.cardNumber)
            let cardBrandNorm = normalizeBrand(card.brand)
            let cardYear = card.year.trimmingCharacters(in: .whitespacesAndNewlines)

            // Player similarity
            let playerSim: Double
            if !normParsedPlayer.isEmpty && !cardPlayerNorm.isEmpty {
                if normParsedPlayer == cardPlayerNorm {
                    playerSim = 1.0
                } else if parsedPlayerTokens.count >= 2 && cardPlayerTokens.count >= 2
                    && parsedPlayerTokens.first == cardPlayerTokens.first
                    && parsedSurname == cardSurname && !parsedSurname.isEmpty {
                    playerSim = 0.96
                } else if !parsedSurname.isEmpty && parsedSurname == cardSurname && parsedSurname.count >= 3 {
                    playerSim = 0.68
                } else if parsedPlayerTokens.contains(where: { tok in
                    tok.count >= 4 && cardPlayerTokens.contains(tok)
                }) {
                    playerSim = 0.42
                } else {
                    playerSim = 0.0
                }
            } else {
                playerSim = 0.0
            }

            // Card number match
            let numberMatched = !normParsedNumber.isEmpty && !cardNumNorm.isEmpty && normParsedNumber == cardNumNorm
            let numberConflict = !normParsedNumber.isEmpty && !cardNumNorm.isEmpty && !numberMatched

            // Year match
            let yearMatched = !parsedYear.isEmpty && !cardYear.isEmpty && parsedYear == cardYear
            let yearConflict = !parsedYear.isEmpty && !cardYear.isEmpty && !yearMatched

            // Brand match
            let brandSim = brandSimilarity(normParsedBrand, cardBrandNorm)
            let brandConflict = !normParsedBrand.isEmpty && !cardBrandNorm.isEmpty && brandSim == 0

            // Compute OCR score (avoid false matches from year+brand alone without player or card #)
            var ocrScore = 0.0
            if playerSim > 0 || numberMatched {
                var weighted = 0.0
                var totalWeight = 0.0

                if !normParsedPlayer.isEmpty {
                    weighted += 0.46 * playerSim
                    totalWeight += 0.46
                }
                if !normParsedNumber.isEmpty {
                    weighted += 0.30 * (numberMatched ? 1.0 : 0.0)
                    totalWeight += 0.30
                }
                if !parsedYear.isEmpty {
                    weighted += 0.14 * (yearMatched ? 1.0 : 0.0)
                    totalWeight += 0.14
                }
                if !normParsedBrand.isEmpty {
                    weighted += 0.10 * brandSim
                    totalWeight += 0.10
                }

                if totalWeight > 0 {
                    ocrScore = weighted / totalWeight
                    // Slightly temper single-field OCR confidence when only one attribute was read
                    if totalWeight < 0.50 {
                        ocrScore *= 0.84
                    } else if totalWeight < 0.70 {
                        ocrScore *= 0.93
                    }
                }

                if numberConflict { ocrScore -= 0.28 }
                if yearConflict { ocrScore -= 0.22 }
                if brandConflict { ocrScore -= 0.16 }
                ocrScore = max(0.0, min(1.0, ocrScore))
            }

            // Fuse Visual FeaturePrint + OCR
            let finalScore: Double
            if let vSim = visualSim, hasOCRIdentity {
                var fused = 0.56 * vSim + 0.44 * ocrScore
                if vSim >= 0.50 && ocrScore >= 0.50 {
                    fused += 0.08
                }
                if yearConflict && ocrScore < 0.30 {
                    fused -= 0.12
                }
                if numberConflict && playerSim == 0 {
                    fused -= 0.15
                }
                finalScore = max(0.0, min(1.0, fused))
            } else if let vSim = visualSim {
                var adjusted = vSim
                if yearMatched { adjusted += 0.05 }
                if brandSim > 0 { adjusted += 0.04 }
                if yearConflict { adjusted -= 0.15 }
                if brandConflict { adjusted -= 0.10 }
                finalScore = max(0.0, min(1.0, adjusted))
            } else {
                finalScore = ocrScore
            }

            guard finalScore >= 0.38 else { continue }

            let reason = buildMatchReason(
                card: card,
                visualSim: visualSim,
                playerSim: playerSim,
                numberMatched: numberMatched,
                yearMatched: yearMatched,
                brandSim: brandSim
            )

            rankedMatches.append(OfflineCardMatch(
                card: card,
                score: finalScore,
                visualDistance: rawDistance,
                matchReason: reason
            ))
        }

        rankedMatches.sort { lhs, rhs in
            if abs(lhs.score - rhs.score) > 0.0001 {
                return lhs.score > rhs.score
            }
            if let ld = lhs.visualDistance, let rd = rhs.visualDistance, abs(ld - rd) > 0.0001 {
                return ld < rd
            }
            return lhs.card.cardId < rhs.card.cardId
        }

        let topMatches = Array(rankedMatches.prefix(5))

        // 1. Check Owned status
        if let top = topMatches.first, top.score >= 0.58 {
            let matchingCopies = copiesOf(card: top.card, in: keptCards)
            let bestCopy = matchingCopies.max { a, b in
                let gradeA = CardLogic.primaryGrade(of: a) ?? 0
                let gradeB = CardLogic.primaryGrade(of: b) ?? 0
                if gradeA != gradeB { return gradeA < gradeB }
                return a.cardId > b.cardId
            } ?? top.card
            return (topMatches, .owned(count: max(1, matchingCopies.count), bestCardId: bestCopy.cardId))
        }

        // 2. Check Missing-From-Set want lists
        if let missingHit = findMissingSetMatch(
            parsedYear: parsedYear,
            normParsedBrand: normParsedBrand,
            normParsedNumber: normParsedNumber,
            normParsedPlayer: normParsedPlayer,
            parsedPlayerTokens: parsedPlayerTokens,
            parsedSurname: parsedSurname,
            sets: sets
        ) {
            return (topMatches, .missingFromSet(setName: missingHit.setName, cardNumber: missingHit.cardNumber))
        }

        return (topMatches, .notInLibrary)
    }

    // MARK: - Disk Persistence

    private func loadFromDiskIfNeeded() {
        guard !loadedFromDisk else { return }
        loadedFromDisk = true

        guard let data = try? Data(contentsOf: storageURL) else { return }
        let decoder = PropertyListDecoder()
        guard let archive = try? decoder.decode(DiskArchive.self, from: data),
              archive.version == Self.archiveVersion else {
            return
        }

        var loaded: [String: LoadedEntry] = [:]
        loaded.reserveCapacity(archive.records.count)

        for (cardId, record) in archive.records {
            if let obs = try? NSKeyedUnarchiver.unarchivedObject(
                ofClass: VNFeaturePrintObservation.self,
                from: record.observationData
            ) {
                loaded[cardId] = LoadedEntry(
                    frontFile: record.frontFile,
                    observation: obs,
                    archivedData: record.observationData
                )
            }
        }
        entries = loaded
    }

    private func saveToDisk() {
        let records = entries.mapValues { entry in
            ArchivedRecord(frontFile: entry.frontFile, observationData: entry.archivedData)
        }
        let archive = DiskArchive(version: Self.archiveVersion, records: records)
        let encoder = PropertyListEncoder()
        encoder.outputFormat = .binary
        guard let data = try? encoder.encode(archive) else { return }
        try? FileManager.default.createDirectory(
            at: storageURL.deletingLastPathComponent(),
            withIntermediateDirectories: true
        )
        try? data.write(to: storageURL, options: .atomic)
    }

    // MARK: - ImageIO Decoding & Lightweight Centering Preview

    private static func cachedThumbnailData(path: String, cache: OfflineCache) async -> Data? {
        guard !path.isEmpty else { return nil }
        for width in thumbnailWidths {
            if let hit = await cache.cachedImage(relativePath: path, width: width) {
                return hit.data
            }
        }
        return nil
    }

    public nonisolated static func decodeUprightCGImage(from data: Data) -> CGImage? {
        guard let source = CGImageSourceCreateWithData(data as CFData, nil),
              let cgImage = CGImageSourceCreateImageAtIndex(source, 0, nil) else {
            return nil
        }
        let properties = CGImageSourceCopyPropertiesAtIndex(source, 0, nil) as? [CFString: Any]
        let rawOrientation = (properties?[kCGImagePropertyOrientation] as? UInt32) ?? CGImagePropertyOrientation.up.rawValue
        let orientation = CGImagePropertyOrientation(rawValue: rawOrientation) ?? .up
        if orientation == .up {
            return cgImage
        }
        return applyOrientation(orientation, to: cgImage) ?? cgImage
    }

    private nonisolated static func applyOrientation(
        _ orientation: CGImagePropertyOrientation,
        to image: CGImage
    ) -> CGImage? {
        let width = image.width
        let height = image.height
        let swapAxes: Bool = switch orientation {
        case .left, .leftMirrored, .right, .rightMirrored: true
        default: false
        }
        let targetWidth = swapAxes ? height : width
        let targetHeight = swapAxes ? width : height

        guard let colorSpace = image.colorSpace ?? CGColorSpace(name: CGColorSpace.sRGB),
              let ctx = CGContext(
                  data: nil,
                  width: targetWidth,
                  height: targetHeight,
                  bitsPerComponent: 8,
                  bytesPerRow: 0,
                  space: colorSpace,
                  bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue
              ) else {
            return nil
        }

        let w = CGFloat(targetWidth)
        let h = CGFloat(targetHeight)

        switch orientation {
        case .up:
            break
        case .upMirrored:
            ctx.translateBy(x: w, y: 0)
            ctx.scaleBy(x: -1, y: 1)
        case .down:
            ctx.translateBy(x: w, y: h)
            ctx.rotate(by: .pi)
        case .downMirrored:
            ctx.translateBy(x: 0, y: h)
            ctx.scaleBy(x: 1, y: -1)
        case .leftMirrored:
            ctx.translateBy(x: w, y: h)
            ctx.rotate(by: -.pi / 2)
            ctx.scaleBy(x: -1, y: 1)
        case .right:
            ctx.translateBy(x: 0, y: h)
            ctx.rotate(by: -.pi / 2)
        case .rightMirrored:
            ctx.rotate(by: .pi / 2)
            ctx.scaleBy(x: -1, y: 1)
        case .left:
            ctx.translateBy(x: w, y: 0)
            ctx.rotate(by: .pi / 2)
        }

        ctx.draw(image, in: CGRect(x: 0, y: 0, width: CGFloat(width), height: CGFloat(height)))
        return ctx.makeImage()
    }

    private nonisolated static func cropCardImage(_ image: CGImage, visionBoundingBox: CGRect?) -> CGImage? {
        guard let box = visionBoundingBox,
              box.width >= 0.20,
              box.height >= 0.20,
              box.width <= 0.99 || box.height <= 0.99 else {
            return nil
        }
        let imgW = CGFloat(image.width)
        let imgH = CGFloat(image.height)
        let cropRect = CGRect(
            x: max(0, box.minX * imgW),
            y: max(0, (1.0 - box.maxY) * imgH),
            width: min(imgW, box.width * imgW),
            height: min(imgH, box.height * imgH)
        ).integral

        guard cropRect.width >= 40, cropRect.height >= 40 else { return nil }
        return image.cropping(to: cropRect)
    }

    /// Estimates approximate L/R and T/B border centering on a downsampled grayscale buffer of the card.
    private nonisolated static func estimateBorderCentering(in cgImage: CGImage) -> (lr: String, tb: String)? {
        let width = 160
        let height = 224
        var pixels = [UInt8](repeating: 0, count: width * height)

        guard let ctx = CGContext(
            data: &pixels,
            width: width,
            height: height,
            bitsPerComponent: 8,
            bytesPerRow: width,
            space: CGColorSpaceCreateDeviceGray(),
            bitmapInfo: CGImageAlphaInfo.none.rawValue
        ) else {
            return nil
        }

        ctx.interpolationQuality = .medium
        ctx.draw(cgImage, in: CGRect(x: 0, y: 0, width: width, height: height))

        func pixel(_ x: Int, _ y: Int) -> Double {
            Double(pixels[y * width + x])
        }

        func measureHorizontalMargin(fromLeft: Bool) -> Int? {
            let yStart = height / 4
            let yEnd = (height * 3) / 4
            let maxScan = Int(Double(width) * 0.22)
            let edgeStart = fromLeft ? 2 : (width - 5)
            let edgeEnd = fromLeft ? 4 : (width - 3)

            var edgeSum = 0.0
            var edgeCount = 0
            for y in yStart ..< yEnd {
                for x in edgeStart ... edgeEnd {
                    edgeSum += pixel(x, y)
                    edgeCount += 1
                }
            }
            guard edgeCount > 0 else { return nil }
            let borderTone = edgeSum / Double(edgeCount)

            var consecutiveDiff = 0
            for offset in 3 ..< maxScan {
                let x = fromLeft ? offset : (width - 1 - offset)
                var diffSum = 0.0
                for y in yStart ..< yEnd {
                    diffSum += abs(pixel(x, y) - borderTone)
                }
                let meanDiff = diffSum / Double(yEnd - yStart)
                if meanDiff >= 24.0 {
                    consecutiveDiff += 1
                    if consecutiveDiff >= 2 {
                        return offset - 1
                    }
                } else {
                    consecutiveDiff = 0
                }
            }
            return nil
        }

        func measureVerticalMargin(fromTop: Bool) -> Int? {
            let xStart = width / 4
            let xEnd = (width * 3) / 4
            let maxScan = Int(Double(height) * 0.22)
            let edgeStart = fromTop ? 2 : (height - 5)
            let edgeEnd = fromTop ? 4 : (height - 3)

            var edgeSum = 0.0
            var edgeCount = 0
            for y in edgeStart ... edgeEnd {
                for x in xStart ..< xEnd {
                    edgeSum += pixel(x, y)
                    edgeCount += 1
                }
            }
            guard edgeCount > 0 else { return nil }
            let borderTone = edgeSum / Double(edgeCount)

            var consecutiveDiff = 0
            for offset in 3 ..< maxScan {
                let y = fromTop ? offset : (height - 1 - offset)
                var diffSum = 0.0
                for x in xStart ..< xEnd {
                    diffSum += abs(pixel(x, y) - borderTone)
                }
                let meanDiff = diffSum / Double(xEnd - xStart)
                if meanDiff >= 24.0 {
                    consecutiveDiff += 1
                    if consecutiveDiff >= 2 {
                        return offset - 1
                    }
                } else {
                    consecutiveDiff = 0
                }
            }
            return nil
        }

        guard let left = measureHorizontalMargin(fromLeft: true),
              let right = measureHorizontalMargin(fromLeft: false),
              let top = measureVerticalMargin(fromTop: true),
              let bottom = measureVerticalMargin(fromTop: false),
              left + right >= 6,
              top + bottom >= 6 else {
            return nil
        }

        let leftPct = max(15, min(85, Int((Double(left) / Double(left + right) * 100.0).rounded())))
        let topPct = max(15, min(85, Int((Double(top) / Double(top + bottom) * 100.0).rounded())))
        return ("\(leftPct)/\(100 - leftPct)", "\(topPct)/\(100 - topPct)")
    }

    // MARK: - Internal Parsing & Matching Helpers

    private nonisolated static func elapsedMilliseconds(
        since start: ContinuousClock.Instant,
        clock: ContinuousClock
    ) -> Int {
        let elapsed = start.duration(to: clock.now)
        let secondsMs = Double(elapsed.components.seconds) * 1000.0
        let attoMs = Double(elapsed.components.attoseconds) / 1e15
        return max(0, Int((secondsMs + attoMs).rounded()))
    }

    private static func containsWholePhrase(_ phrase: String, in upperText: String) -> Bool {
        let escaped = NSRegularExpression.escapedPattern(for: phrase)
        let pattern = "(?<![A-Z0-9])\(escaped)(?![A-Z0-9])"
        return upperText.range(of: pattern, options: .regularExpression) != nil
    }

    private static func extractYears(from upper: String) -> [String] {
        GuideMatcher.years(in: upper).map(String.init)
    }

    private static func isValidCardYear(_ text: String) -> Bool {
        guard text.count == 4, let year = Int(text) else { return false }
        return GuideMatcher.cardYears.contains(year)
    }

    private static func extractExplicitCardNumber(from upper: String) -> String? {
        // The draft round and year often read as “Drafted: Vikings #3-1961”.
        if upper.contains("DRAFTED") || upper.range(
            of: #"#\s*\d+\s*[-–—]\s*(?:19|20)\d{2}\b"#, options: .regularExpression
        ) != nil { return nil }
        let pattern = #"(?:#|(?<![A-Z])NO\.?)\s*(\d{1,3}\.\d|[A-Z]{0,3}-?\d{1,4}[A-Z]?)(?![A-Z0-9]|\.\d)"#
        guard let regex = try? NSRegularExpression(pattern: pattern) else { return nil }
        let range = NSRange(upper.startIndex ..< upper.endIndex, in: upper)
        guard let match = regex.firstMatch(in: upper, range: range),
              let r = Range(match.range(at: 1), in: upper) else {
            return nil
        }
        return String(upper[r])
    }

    private static func extractStandaloneCardNumber(from upper: String) -> String? {
        guard !upper.trimmingCharacters(in: .whitespaces).hasPrefix(".") else { return nil }
        let trimmed = upper.trimmingCharacters(in: CharacterSet.whitespacesAndNewlines.union(.punctuationCharacters))
        guard !positionTokens.contains(trimmed) else { return nil }
        let pattern = #"^([A-Z]{0,2}-?\d{1,4}[A-Z]?|SPX\d{1,3})$"#
        guard trimmed.range(of: pattern, options: .regularExpression) != nil else {
            return nil
        }
        return trimmed
    }

    private static func cleanPlayerCandidate(from line: String, detectedBrand: String, detectedYear: String) -> String {
        var text = line.trimmingCharacters(in: .whitespacesAndNewlines)
        // Strip leading/trailing symbols
        text = text.trimmingCharacters(in: CharacterSet(charactersIn: "•·|-—_*•"))
        // Remove explicit card numbers like "#57" or "No. 12"
        text = text.replacingOccurrences(
            of: #"(?i)(?:#|(?<![A-Z])NO\.?)\s*[A-Z]{0,3}-?\d{1,4}[A-Z]?"#,
            with: " ",
            options: .regularExpression
        )
        if !detectedYear.isEmpty {
            text = text.replacingOccurrences(
                of: "(?<!\\d)\(NSRegularExpression.escapedPattern(for: detectedYear))(?!\\d)",
                with: " ",
                options: .regularExpression
            )
        }
        if !detectedBrand.isEmpty && !(detectedBrand == "LEAF" && line.uppercased().hasSuffix(" LEAF")) {
            text = text.replacingOccurrences(
                of: "(?i)(?<![A-Z0-9])\(NSRegularExpression.escapedPattern(for: detectedBrand))(?![A-Z0-9])",
                with: " ",
                options: .regularExpression
            )
        }
        text = text.replacingOccurrences(of: "\\s+", with: " ", options: .regularExpression)
            .trimmingCharacters(in: .whitespacesAndNewlines)
        return text
    }

    private static func scorePlayerCandidate(_ candidate: String, rawLine: String) -> Double {
        guard candidate.count >= 4 && candidate.count <= 34 else { return 0 }
        let upper = candidate.uppercased()
        let rawUpper = rawLine.uppercased()

        // Exclude lines with copyright, digits, or bio/stat punctuation
        if rawUpper.contains("©") || rawUpper.contains("®") || rawUpper.contains("TM") {
            return 0
        }
        if candidate.contains(where: \.isNumber) {
            return 0
        }
        if candidate.contains(":") || candidate.contains("/") || candidate.contains("%") {
            return 0
        }
        if positionTokens.contains(upper) {
            return 0
        }
        if teamKeywords.contains(where: { containsWholePhrase($0, in: upper) }) {
            return 0
        }
        if boilerplateKeywords.contains(where: { containsWholePhrase($0, in: upper) }) {
            return 0
        }
        if knownBrands.contains(where: {
            if $0.pattern == "LEAF" && upper.hasSuffix(" LEAF") { return false }
            return containsWholePhrase($0.pattern, in: upper)
        }) {
            return 0
        }

        let words = candidate.split(separator: " ").map(String.init)
        guard !words.isEmpty && words.count <= 4 else { return 0 }

        // Ensure tokens look like alphabetic name parts (allow periods, hyphens, apostrophes)
        let allowed = CharacterSet.letters.union(CharacterSet(charactersIn: ".'-"))
        for word in words {
            if word.unicodeScalars.contains(where: { !allowed.contains($0) }) {
                return 0
            }
        }

        var score = 0.0
        if words.count == 2 {
            score = 1.0
        } else if words.count == 3 {
            let lastLower = words.last?.lowercased().trimmingCharacters(in: CharacterSet(charactersIn: ".")) ?? ""
            score = nameSuffixes.contains(lastLower) ? 1.05 : 0.88
        } else if words.count == 1 && candidate.count >= 5 {
            score = 0.45
        } else {
            score = 0.55
        }

        // Slight preference for clean multi-character first & last names
        let longTokens = words.filter { $0.count >= 3 }.count
        score += Double(longTokens) * 0.05
        return score
    }

    private static func normalizeName(_ name: String) -> String {
        nameTokens(from: name).joined(separator: " ")
    }

    private static func nameTokens(from name: String) -> [String] {
        let folded = name
            .folding(options: [.diacriticInsensitive, .caseInsensitive], locale: .current)
            .lowercased()
        let cleaned = folded.unicodeScalars.map { scalar -> Character in
            CharacterSet.alphanumerics.contains(scalar) ? Character(scalar) : " "
        }
        return String(cleaned)
            .split(separator: " ")
            .map(String.init)
            .filter { !$0.isEmpty }
    }

    private static func surnameToken(from tokens: [String]) -> String {
        guard !tokens.isEmpty else { return "" }
        let nonSuffix = tokens.filter { !nameSuffixes.contains($0) }
        return nonSuffix.last ?? tokens.last ?? ""
    }

    private static func normalizeCardNumber(_ number: String) -> String {
        var s = number.trimmingCharacters(in: .whitespacesAndNewlines).uppercased()
        if s.hasPrefix("#") { s.removeFirst() }
        if s.hasPrefix("NO.") { s = String(s.dropFirst(3)) }
        s = s.trimmingCharacters(in: .whitespacesAndNewlines)
        // Strip leading zeros on pure numeric card numbers ("057" -> "57")
        if s.allSatisfy(\.isNumber), let intVal = Int(s) {
            return String(intVal)
        }
        return s
    }

    private static func normalizeBrand(_ brand: String) -> String {
        brand
            .uppercased()
            .replacingOccurrences(of: "[^A-Z0-9 ]", with: " ", options: .regularExpression)
            .replacingOccurrences(of: "\\s+", with: " ", options: .regularExpression)
            .trimmingCharacters(in: .whitespacesAndNewlines)
    }

    private static func brandSimilarity(_ lhs: String, _ rhs: String) -> Double {
        guard !lhs.isEmpty && !rhs.isEmpty else { return 0 }
        if lhs == rhs { return 1.0 }
        if lhs.contains(rhs) || rhs.contains(lhs) { return 0.78 }
        return 0.0
    }

    private static func buildMatchReason(
        card: Card,
        visualSim: Double?,
        playerSim: Double,
        numberMatched: Bool,
        yearMatched: Bool,
        brandSim: Double
    ) -> String {
        var reasons: [String] = []
        if let vSim = visualSim, vSim >= 0.45 {
            reasons.append(vSim >= 0.78 ? "Strong visual print" : "Visual print")
        }
        if playerSim >= 0.90 {
            reasons.append(card.player.isEmpty ? "Player match" : card.player)
        } else if playerSim >= 0.60 {
            reasons.append("Surname match")
        }
        if numberMatched {
            reasons.append("#\(card.cardNumber)")
        }
        if yearMatched && brandSim > 0 {
            reasons.append("\(card.year) \(card.brand)")
        } else if yearMatched {
            reasons.append(card.year)
        } else if brandSim > 0 {
            reasons.append(card.brand)
        }
        return reasons.isEmpty ? "On-device match" : reasons.joined(separator: " \u{00b7} ")
    }

    private static func copiesOf(card target: Card, in keptCards: [Card]) -> [Card] {
        let targetCode = target.cardCode.trimmingCharacters(in: .whitespacesAndNewlines).uppercased()
        let targetNum = normalizeCardNumber(target.cardNumber)
        let targetBrand = normalizeBrand(target.brand)
        let targetYear = target.year.trimmingCharacters(in: .whitespacesAndNewlines)
        let targetPlayer = normalizeName(target.player)

        return keptCards.filter { other in
            if other.cardId == target.cardId { return true }
            if !target.sameAs.isEmpty && (other.cardId == target.sameAs || other.sameAs == target.sameAs) {
                return true
            }
            if other.sameAs == target.cardId { return true }

            let otherCode = other.cardCode.trimmingCharacters(in: .whitespacesAndNewlines).uppercased()
            if !targetCode.isEmpty && targetCode == otherCode {
                return true
            }

            let otherYear = other.year.trimmingCharacters(in: .whitespacesAndNewlines)
            let otherBrand = normalizeBrand(other.brand)
            let otherNum = normalizeCardNumber(other.cardNumber)

            if !targetYear.isEmpty && !targetBrand.isEmpty && !targetNum.isEmpty {
                return otherYear == targetYear && otherBrand == targetBrand && otherNum == targetNum
            }
            if !targetYear.isEmpty && !targetBrand.isEmpty && !targetPlayer.isEmpty {
                return otherYear == targetYear && otherBrand == targetBrand && normalizeName(other.player) == targetPlayer
            }
            return false
        }
    }

    private static func findMissingSetMatch(
        parsedYear: String,
        normParsedBrand: String,
        normParsedNumber: String,
        normParsedPlayer: String,
        parsedPlayerTokens: [String],
        parsedSurname: String,
        sets: [SetProgress]
    ) -> (setName: String, cardNumber: String)? {
        guard !normParsedNumber.isEmpty || !normParsedPlayer.isEmpty else { return nil }

        for set in sets where !set.missing.isEmpty {
            let setYear = set.year.trimmingCharacters(in: .whitespacesAndNewlines)
            let setBrand = normalizeBrand(set.brand)

            let yearMatches = !parsedYear.isEmpty && parsedYear == setYear
            let yearConflicts = !parsedYear.isEmpty && !setYear.isEmpty && parsedYear != setYear
            let brandScore = brandSimilarity(normParsedBrand, setBrand)
            let brandConflicts = !normParsedBrand.isEmpty && !setBrand.isEmpty && brandScore == 0

            if yearConflicts || brandConflicts { continue }
            let setContextMatched = yearMatches || brandScore > 0

            for missing in set.missing {
                let missingNum = normalizeCardNumber(missing.cardNumber)
                let missingPlayerNorm = normalizeName(missing.player)
                let missingTokens = nameTokens(from: missing.player)
                let missingSurname = surnameToken(from: missingTokens)

                let numMatches = !normParsedNumber.isEmpty && !missingNum.isEmpty && normParsedNumber == missingNum
                let fullPlayerMatches = !normParsedPlayer.isEmpty && !missingPlayerNorm.isEmpty && (
                    normParsedPlayer == missingPlayerNorm
                        || (parsedPlayerTokens.count >= 2 && missingTokens.count >= 2
                            && parsedPlayerTokens.first == missingTokens.first
                            && parsedSurname == missingSurname)
                )
                let surnameMatches = !parsedSurname.isEmpty && parsedSurname.count >= 3 && parsedSurname == missingSurname

                // Match rules:
                // 1) Set year/brand matched AND card number matched (with no contradictory player)
                // 2) Set year/brand matched AND player matched (great for front-only scans without #)
                // 3) Even without set year/brand OCR, exact card number + surname match in want list
                if setContextMatched && numMatches && (normParsedPlayer.isEmpty || fullPlayerMatches || surnameMatches) {
                    return (set.displayTitle, missing.cardNumber)
                }
                if yearMatches && brandScore > 0 && (fullPlayerMatches || (surnameMatches && normParsedNumber.isEmpty)) {
                    return (set.displayTitle, missing.cardNumber)
                }
                if numMatches && (fullPlayerMatches || surnameMatches) {
                    return (set.displayTitle, missing.cardNumber)
                }
            }
        }
        return nil
    }
}
