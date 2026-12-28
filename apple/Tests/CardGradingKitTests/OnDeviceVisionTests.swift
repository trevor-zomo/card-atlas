import CoreGraphics
import Foundation
import ImageIO
import Testing
import UniformTypeIdentifiers
@testable import CardGradingKit

@Suite("OnDeviceVisionEngine")
struct OnDeviceVisionTests {
    // MARK: - Pure OCR Text Parsing Tests

    @Test("Parses classic vintage card lines (year, brand, card number, player)")
    func parseVintageCardText() {
        let lines = [
            "1981 FLEER",
            "#57",
            "NOLAN RYAN",
            "HOUSTON ASTROS",
            "PITCHER",
        ]
        let parsed = OnDeviceVisionEngine.parseCardText(lines: lines)
        #expect(parsed.year == "1981")
        #expect(parsed.brand == "FLEER")
        #expect(parsed.cardNumber == "57")
        #expect(parsed.player == "NOLAN RYAN")
    }

    @Test("Parses multi-word brand, No. prefix, and Jr. suffix player name")
    func parseMultiWordBrandAndSuffix() {
        let lines = [
            "© 1989 UPPER DECK CO.",
            "No. 1",
            "KEN GRIFFEY JR.",
            "SEATTLE MARINERS",
            "OUTFIELD",
            "ROOKIE CARD",
        ]
        let parsed = OnDeviceVisionEngine.parseCardText(lines: lines)
        #expect(parsed.year == "1989")
        #expect(parsed.brand == "UPPER DECK")
        #expect(parsed.cardNumber == "1")
        #expect(parsed.player == "KEN GRIFFEY JR.")
    }

    @Test("Prefers copyright year over career stat rows and parses alphanumeric card numbers")
    func prefersCopyrightYearOverStatTable() {
        let lines = [
            "REGGIE JACKSON",
            "1975  .253  36  104",
            "1977  .286  32  110",
            "© 1984 TOPPS CHEWING GUM, INC.",
            "#228A",
        ]
        let parsed = OnDeviceVisionEngine.parseCardText(lines: lines)
        #expect(parsed.year == "1984")
        #expect(parsed.brand == "TOPPS")
        #expect(parsed.cardNumber == "228A")
        #expect(parsed.player == "REGGIE JACKSON")
    }

    @Test("A draft selection and a word in the biography are not the number or publisher")
    func biographyAndImprint() {
        let biography = ["Drafted: Colts #2-1973", "One of his finest games in 1974"]
        let parsed = OnDeviceVisionEngine.parseCardText(lines: ["53"] + biography + ["© 1976, TOPPS"])
        #expect(parsed.cardNumber == "53")
        #expect(parsed.brand == "TOPPS")
        #expect(parsed.year == "1976")
        #expect(OnDeviceVisionEngine.parseCardText(lines: biography).cardNumber.isEmpty)
        #expect(OnDeviceVisionEngine.parseCardText(lines: ["500", "Vikings #3-1961"]).cardNumber == "500")
        #expect(OnDeviceVisionEngine.parseCardText(lines: ["TOPPS CHROME", "© 2001 TOPPS"]).brand == "TOPPS CHROME")
        #expect(OnDeviceVisionEngine.parseCardText(lines: ["#305.6", "JEFF BAGWELL"]).cardNumber == "305.6")
        #expect(OnDeviceVisionEngine.parseCardText(lines: [".305", "305.6", "#305.67"]).cardNumber.isEmpty)
    }

    @Test("Recognizes modern brands (Bowman, Donruss, Panini, Prizm, Score, Leaf)")
    func recognizesKnownBrands() {
        let samples: [(lines: [String], expectedBrand: String, expectedNum: String)] = [
            (["2018 BOWMAN", "#49", "SHOHEI OHTANI"], "BOWMAN", "49"),
            (["1984 DONRUSS", "NO. 248", "DON MATTINGLY"], "DONRUSS", "248"),
            (["2020 PANINI", "#US175", "LUKA DONCIC"], "PANINI", "US175"),
            (["2021 PRIZM", "#88", "ANTHONY EDWARDS"], "PRIZM", "88"),
            (["1990 SCORE", "#697", "BO JACKSON"], "SCORE", "697"),
            (["1990 LEAF", "#300", "FRANK THOMAS"], "LEAF", "300"),
        ]
        for sample in samples {
            let parsed = OnDeviceVisionEngine.parseCardText(lines: sample.lines)
            #expect(parsed.brand == sample.expectedBrand)
            #expect(parsed.cardNumber == sample.expectedNum)
            #expect(!parsed.player.isEmpty)
        }

        let empty = OnDeviceVisionEngine.parseCardText(lines: ["", "   ", "1B", "PITCHER"])
        #expect(empty.player.isEmpty)
        #expect(empty.year.isEmpty)
        #expect(empty.cardNumber.isEmpty)
        #expect(empty.brand.isEmpty)
    }

    @Test("A player surname and game score are not maker imprints")
    func ambiguousBrandWords() {
        let player = OnDeviceVisionEngine.parseCardText(lines: ["RYAN LEAF", "QB", "#1", "FINAL SCORE"])
        #expect(player.player == "RYAN LEAF")
        #expect(player.brand.isEmpty)
        #expect(OnDeviceVisionEngine.parseCardText(lines: ["1998 FLEER ULTRA", "RYAN LEAF"]).brand == "FLEER ULTRA")
        #expect(OnDeviceVisionEngine.parseCardText(lines: ["© 1998 UPPER DECK", "SP AUTHENTIC"]).brand == "SP AUTHENTIC")
    }

    // MARK: - Library Matching & Ownership Tests

    @Test("Matches owned copies, excludes rescans from copy count, and picks best graded copy")
    func ownedCopiesAndBestCardSelection() {
        let ryanCopyA = Card(
            cardId: "box01-0001",
            cardCode: "1981-FLEER-57-RYAN",
            year: "1981",
            brand: "FLEER",
            cardNumber: "57",
            player: "NOLAN RYAN",
            scanGrade: "7"
        )
        let ryanCopyB = Card(
            cardId: "box02-0014",
            cardCode: "1981-FLEER-57-RYAN",
            year: "1981",
            brand: "FLEER",
            cardNumber: "57",
            player: "NOLAN RYAN",
            scanGrade: "9"
        )
        let ryanRescan = Card(
            cardId: "box02-0099",
            sameAs: "box02-0014",
            duplicate: "rescan",
            cardCode: "1981-FLEER-57-RYAN",
            year: "1981",
            brand: "FLEER",
            cardNumber: "57",
            player: "NOLAN RYAN",
            scanGrade: "10"
        )
        let brett = Card(
            cardId: "box01-0002",
            cardCode: "1981-FLEER-20-BRETT",
            year: "1981",
            brand: "FLEER",
            cardNumber: "20",
            player: "GEORGE BRETT",
            scanGrade: "8"
        )

        let parsed = (player: "NOLAN RYAN", year: "1981", cardNumber: "57", brand: "FLEER")
        let (matches, status) = OnDeviceVisionEngine.matchAgainstLibrary(
            parsed: parsed,
            visualDistances: [:],
            cards: [ryanCopyA, ryanCopyB, ryanRescan, brett],
            sets: []
        )

        #expect(!matches.isEmpty)
        #expect(matches.first?.score ?? 0 >= 0.90)
        #expect(status == .owned(count: 2, bestCardId: "box02-0014"))
    }

    @Test("Detects high-priority missing cards from SetProgress want lists (both numbered and front-only)")
    func missingFromSetDetection() {
        let owned = Card(
            cardId: "box01-0001",
            year: "1981",
            brand: "FLEER",
            cardNumber: "57",
            player: "NOLAN RYAN"
        )
        let fleer1981 = SetProgress(
            year: "1981",
            brand: "FLEER",
            cardsCount: 660,
            have: 1,
            copies: 1,
            value: 12.0,
            doubles: [:],
            unknown: [],
            missing: [
                MissingCard(cardNumber: "1", player: "PETE ROSE"),
                MissingCard(cardNumber: "110", player: "CARL YASTRZEMSKI"),
            ]
        )

        // With card number + year + brand
        let (_, statusByNumber) = OnDeviceVisionEngine.matchAgainstLibrary(
            parsed: (player: "PETE ROSE", year: "1981", cardNumber: "1", brand: "FLEER"),
            visualDistances: [:],
            cards: [owned],
            sets: [fleer1981]
        )
        #expect(statusByNumber == .missingFromSet(setName: "1981 Fleer", cardNumber: "1"))

        // Front-only scan without card number
        let (_, statusFrontOnly) = OnDeviceVisionEngine.matchAgainstLibrary(
            parsed: (player: "CARL YASTRZEMSKI", year: "1981", cardNumber: "", brand: "FLEER"),
            visualDistances: [:],
            cards: [owned],
            sets: [fleer1981]
        )
        #expect(statusFrontOnly == .missingFromSet(setName: "1981 Fleer", cardNumber: "110"))

        // Completely unknown card
        let (unknownMatches, unknownStatus) = OnDeviceVisionEngine.matchAgainstLibrary(
            parsed: (player: "MIKE TROUT", year: "2011", cardNumber: "US175", brand: "TOPPS"),
            visualDistances: [:],
            cards: [owned],
            sets: [fleer1981]
        )
        #expect(unknownMatches.isEmpty)
        #expect(unknownStatus == .notInLibrary)
    }

    @Test("Fuses visual FeaturePrint distances with OCR and supports visual-only matches")
    func visualAndOCRFusion() {
        let cardA = Card(
            cardId: "c-a",
            year: "1975",
            brand: "TOPPS",
            cardNumber: "228",
            player: "GEORGE BRETT"
        )
        let cardB = Card(
            cardId: "c-b",
            year: "1975",
            brand: "TOPPS",
            cardNumber: "223",
            player: "ROBIN YOUNT"
        )

        // Visual-only match (empty OCR)
        let (visualMatches, visualStatus) = OnDeviceVisionEngine.matchAgainstLibrary(
            parsed: (player: "", year: "", cardNumber: "", brand: ""),
            visualDistances: ["c-a": 0.16, "c-b": 1.40],
            cards: [cardA, cardB],
            sets: []
        )
        #expect(visualMatches.first?.card.cardId == "c-a")
        #expect(visualMatches.first?.visualDistance == 0.16)
        #expect(visualStatus == .owned(count: 1, bestCardId: "c-a"))

        // Visual + OCR combined agreement beats single-modality match
        let (fusedMatches, _) = OnDeviceVisionEngine.matchAgainstLibrary(
            parsed: (player: "GEORGE BRETT", year: "1975", cardNumber: "228", brand: "TOPPS"),
            visualDistances: ["c-a": 0.20, "c-b": 0.85],
            cards: [cardA, cardB],
            sets: []
        )
        #expect(fusedMatches.first?.card.cardId == "c-a")
        #expect((fusedMatches.first?.score ?? 0) > 0.90)
        #expect(fusedMatches.first?.matchReason.contains("visual") == true || fusedMatches.first?.matchReason.contains("Visual") == true)
    }

    // MARK: - Apple Vision Neural Engine & Persistence End-to-End Test

    @Test("Indexes thumbnails to disk, reloads persisted FeaturePrints, and matches card images via Vision")
    func featurePrintIndexingPersistenceAndAnalysis() async throws {
        let tempDir = FileManager.default.temporaryDirectory.appendingPathComponent(
            "OnDeviceVisionTests-\(UUID().uuidString)",
            isDirectory: true
        )
        defer { try? FileManager.default.removeItem(at: tempDir) }

        let cache = OfflineCache(directory: tempDir.appendingPathComponent("cache", isDirectory: true))
        let indexURL = tempDir.appendingPathComponent("featureprints.bin")

        let cardAData = try makeSyntheticCardPNG(variant: .crimsonStripes)
        let cardBData = try makeSyntheticCardPNG(variant: .emeraldChecker)

        let cardA = Card(
            cardId: "card-a",
            frontFile: "images/box01/card-a_front.jpg",
            year: "1981",
            brand: "FLEER",
            cardNumber: "57",
            player: "NOLAN RYAN",
            priceUngraded: "12.00",
            pricePsa9: "95.00"
        )
        let cardB = Card(
            cardId: "card-b",
            frontFile: "images/box01/card-b_front.jpg",
            year: "1981",
            brand: "FLEER",
            cardNumber: "1",
            player: "PETE ROSE",
            priceUngraded: "10.00",
            pricePsa9: "45.00"
        )
        let cards = [cardA, cardB]

        await cache.saveImage(cardAData, etag: "\"a\"", relativePath: cardA.frontFile, width: 360)
        await cache.saveImage(cardBData, etag: "\"b\"", relativePath: cardB.frontFile, width: 360)

        let engine = OnDeviceVisionEngine(storageURL: indexURL)

        // Direct computeFeaturePrint sanity check + invalid data error
        let fpA = try engine.computeFeaturePrint(from: cardAData)
        let fpB = try engine.computeFeaturePrint(from: cardBData)
        var selfDist: Float = -1
        var crossDist: Float = -1
        try fpA.computeDistance(&selfDist, to: fpA)
        try fpA.computeDistance(&crossDist, to: fpB)
        #expect(selfDist < 0.01)
        #expect(crossDist > selfDist)

        #expect(throws: OnDeviceVisionError.invalidImageData) {
            _ = try engine.computeFeaturePrint(from: Data("not-an-image".utf8))
        }

        // Index cached thumbnails and persist featureprints.bin
        let statsBefore = await engine.stats(for: cards, cache: cache)
        #expect(statsBefore.indexedCount == 0)
        #expect(statsBefore.totalCachedCount == 2)

        let indexedStats = await engine.indexThumbnails(for: cards, cache: cache)
        #expect(indexedStats.indexedCount == 2)
        #expect(indexedStats.totalCachedCount == 2)
        #expect(indexedStats.isIndexing == false)
        #expect(FileManager.default.fileExists(atPath: indexURL.path))

        // Reload in a fresh engine instance to verify NSKeyedArchiver persistence across launches
        let reloadedEngine = OnDeviceVisionEngine(storageURL: indexURL)
        let reloadedStats = await reloadedEngine.stats(for: cards, cache: cache)
        #expect(reloadedStats.indexedCount == 2)
        #expect(reloadedStats.totalCachedCount == 2)

        // End-to-end analyzeCardImage match against persisted index
        let scan = await reloadedEngine.analyzeCardImage(cardAData, cards: cards, sets: [])
        #expect(scan.processingMs >= 0)
        #expect(scan.matches.first?.card.cardId == "card-a")
        #expect((scan.matches.first?.visualDistance ?? 99) < 0.10)
        #expect(scan.ownershipStatus == .owned(count: 1, bestCardId: "card-a"))
        #expect(scan.estimatedCenteringLR != nil)
        #expect(scan.estimatedCenteringTB != nil)

        // Graceful handling of corrupt image data in analyzeCardImage
        let badScan = await reloadedEngine.analyzeCardImage(Data([0x00, 0x01, 0x02]), cards: cards, sets: [])
        #expect(badScan.matches.isEmpty)
        #expect(badScan.ownershipStatus == .notInLibrary)
    }

    @Test("The offline index ignores a different library or a replaced scan with the same filename")
    func scopedVisionIndex() async throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: dir) }
        let cache = OfflineCache(directory: dir)
        let image = try makeSyntheticCardPNG(variant: .emeraldChecker)
        let card = Card(cardId: "card-a", frontFile: "images/a.jpg", scannedAt: "first")
        let source = ScanSource(server: "local", library: "A")
        let path = source.key(card.frontFile, stamp: card.scannedAt)
        await cache.saveImage(image, etag: nil, relativePath: path, width: 360)
        let indexURL = dir.appendingPathComponent("prints.bin")
        let engine = OnDeviceVisionEngine(storageURL: indexURL)
        await engine.selectSource(source)
        let indexed = await engine.indexThumbnails(for: [card], cache: cache)
        #expect(indexed.indexedCount == 1)
        let reopened = OnDeviceVisionEngine(storageURL: indexURL)
        await reopened.selectSource(ScanSource(server: "local", library: "B"))
        let elsewhere = await reopened.stats(for: [card], cache: cache)
        #expect(elsewhere.indexedCount == 0 && elsewhere.totalCachedCount == 0)
        await reopened.selectSource(source)
        var replacement = card
        replacement.scannedAt = "second"
        let replaced = await reopened.stats(for: [replacement], cache: cache)
        #expect(replaced.indexedCount == 0 && replaced.totalCachedCount == 0)
        let original = await reopened.stats(for: [card], cache: cache)
        #expect(original.indexedCount == 1 && original.totalCachedCount == 1)
    }

    // MARK: - Synthetic Card Graphic Generator (CoreGraphics + ImageIO)

    private enum SyntheticVariant {
        case crimsonStripes
        case emeraldChecker
    }

    private func makeSyntheticCardPNG(variant: SyntheticVariant) throws -> Data {
        let width = 250
        let height = 350
        let colorSpace = CGColorSpaceCreateDeviceRGB()
        guard let ctx = CGContext(
            data: nil,
            width: width,
            height: height,
            bitsPerComponent: 8,
            bytesPerRow: width * 4,
            space: colorSpace,
            bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue
        ) else {
            throw OnDeviceVisionError.invalidImageData
        }

        // Crisp white vintage border around inner artwork (enables border centering test too)
        ctx.setFillColor(red: 0.96, green: 0.95, blue: 0.92, alpha: 1.0)
        ctx.fill(CGRect(x: 0, y: 0, width: width, height: height))

        let innerRect = CGRect(x: 24, y: 30, width: width - 48, height: height - 60)

        switch variant {
        case .crimsonStripes:
            ctx.setFillColor(red: 0.14, green: 0.19, blue: 0.36, alpha: 1.0)
            ctx.fill(innerRect)
            ctx.setFillColor(red: 0.85, green: 0.18, blue: 0.22, alpha: 1.0)
            for i in stride(from: 0, to: Int(innerRect.height), by: 28) {
                ctx.fill(CGRect(x: innerRect.minX + 10, y: innerRect.minY + CGFloat(i), width: innerRect.width - 20, height: 14))
            }
            ctx.setFillColor(red: 0.96, green: 0.78, blue: 0.24, alpha: 1.0)
            ctx.fillEllipse(in: CGRect(x: 85, y: 120, width: 80, height: 80))

        case .emeraldChecker:
            ctx.setFillColor(red: 0.08, green: 0.34, blue: 0.24, alpha: 1.0)
            ctx.fill(innerRect)
            ctx.setFillColor(red: 0.92, green: 0.74, blue: 0.28, alpha: 1.0)
            let tile: CGFloat = 24
            for row in 0 ..< 10 {
                for col in 0 ..< 8 where (row + col).isMultiple(of: 2) {
                    ctx.fill(CGRect(
                        x: innerRect.minX + CGFloat(col) * tile + 6,
                        y: innerRect.minY + CGFloat(row) * tile + 12,
                        width: tile - 4,
                        height: tile - 4
                    ))
                }
            }
        }

        guard let cgImage = ctx.makeImage() else {
            throw OnDeviceVisionError.invalidImageData
        }
        let mutableData = NSMutableData()
        guard let dest = CGImageDestinationCreateWithData(
            mutableData,
            UTType.png.identifier as CFString,
            1,
            nil
        ) else {
            throw OnDeviceVisionError.invalidImageData
        }
        CGImageDestinationAddImage(dest, cgImage, nil)
        guard CGImageDestinationFinalize(dest) else {
            throw OnDeviceVisionError.invalidImageData
        }
        return mutableData as Data
    }
}
