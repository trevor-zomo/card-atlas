import CoreGraphics
import Foundation
import ImageIO
import Testing
import UniformTypeIdentifiers
@testable import CardGradingKit

private actor RestartedMac: UploadTransport {
    private var started = false
    func currentJob() async throws -> JobStatus? {
        guard started else { return nil }
        return JobStatus(number: 1, name: "Different upload", state: "done", message: "different capture saved",
                         log: [], cancellable: false, uploadId: "different-capture")
    }
    func upload(_ capture: QueuedCapture, items: [CardUploadItem]) async throws -> UploadAnswer {
        started = true
        return .started(JobStatus(number: 1, name: "Original upload", state: "running", message: "",
                                  log: [], cancellable: true, uploadId: capture.id))
    }
}

@Suite("UploadIntegrityTests")
struct UploadIntegrityTests {
    @Test func queuedCaptureSurvivesServerRestart() async throws {
        let folder = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: folder) }
        let queue = UploadQueue(directory: folder)
        let original = try await queue.add(batch: "box", cards: [CapturedCard(front: Data([1, 2, 3]))],
                                           singleSided: true, secondLook: false, destination: .sample())
        _ = await UploadQueueRunner.run(queue: queue, transport: RestartedMac(), retryFailed: false, destination: .sample(),
                                        pollEvery: .milliseconds(1))
        let remaining = await queue.captures()
        #expect(remaining.count == original.count)
    }

    private func encodedImage(_ type: UTType = .jpeg, width: Int = 80, frames: Int = 1) throws -> Data {
        let context = try #require(CGContext(data: nil, width: width, height: 120, bitsPerComponent: 8,
                                             bytesPerRow: 0, space: CGColorSpaceCreateDeviceRGB(),
                                             bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue))
        let image = try #require(context.makeImage())
        let encoded = NSMutableData()
        let destination = try #require(CGImageDestinationCreateWithData(
            encoded, type.identifier as CFString, frames, nil))
        for _ in 0..<frames { CGImageDestinationAddImage(destination, image, nil) }
        try #require(CGImageDestinationFinalize(destination))
        return encoded as Data
    }

    @Test("A multi-page TIFF cannot silently contribute its first frame as one side")
    func requireOneTIFFPage() throws {
        let folder = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: folder) }
        try encodedImage().write(to: folder.appendingPathComponent("page_0001.jpg"))
        let duplex = folder.appendingPathComponent("page_0002.tif")
        try encodedImage(.tiff, frames: 2).write(to: duplex)
        #expect(ScanFolder.jpegData(from: duplex) == nil)
        #expect(throws: ScanFolder.ReadError.self) { try ScanFolder.read(folder, singleSided: false) }
        try encodedImage(.tiff).write(to: duplex)
        #expect(try ScanFolder.read(folder, singleSided: false).count == 1)
    }

    @Test func folderChecksEverySideBeforeQueuing() throws {
        let folder = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: folder) }
        let jpeg = try encodedImage()
        try jpeg.write(to: folder.appendingPathComponent("Scan1.jpg"))
        try jpeg.write(to: folder.appendingPathComponent("Scan2.jpg"))
        try Data([1]).write(to: folder.appendingPathComponent("Scan1_a.jpg"))
        let back = folder.appendingPathComponent("Scan1_b.png")
        try Data([2]).write(to: back)
        do {
            _ = try ScanFolder.read(folder, singleSided: false)
            Issue.record("An unreadable back should stop the whole import")
        } catch let error as ScanFolder.ReadError {
            #expect(error.localizedDescription.contains(back.lastPathComponent))
        }
        let fronts = try ScanFolder.read(folder, singleSided: true)
        #expect(fronts.count == 2 && fronts.allSatisfy { $0.back == nil && $0.scanPairing == .fronts })
        let png = try encodedImage(.png)
        try png.write(to: back)
        let cards = try ScanFolder.read(folder, singleSided: false)
        try #require(cards.count == 2)
        #expect(cards.allSatisfy { $0.scanPairing == .named })
        #expect(cards[0].front == jpeg)
        #expect(cards[1].back == nil)
        #expect(cards[0].back == png && cards[0].replacement == nil)
    }

    @Test func folderNeverMakesACardOfTwoFronts() throws {
        let folder = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: folder) }
        let jpeg = try encodedImage()
        for name in ["scan_1_front", "scan_2_back", "scan_3_front", "scan_5_front", "scan_6_back"] {
            try jpeg.write(to: folder.appendingPathComponent(name + ".jpg"))
        }
        #expect { _ = try ScanFolder.read(folder, singleSided: false) } throws: { error in
            ["scan_3_front.jpg", "scan_5_front.jpg", "both names say front"].allSatisfy(error.localizedDescription.contains)
        }
        try jpeg.write(to: folder.appendingPathComponent("scan_4_back.jpg"))
        let cards = try ScanFolder.read(folder, singleSided: false)
        #expect(cards.count == 3 && cards.allSatisfy { $0.back != nil && $0.scanPairing == .alternating })
    }

    @Test("Remote imports reject gaps, duplicate pages and mixed names before dropping the filenames", arguments: [
        ["001.jpg", "003.jpg"],
        ["capture 2.jpg", "capture 3.jpg"],
        ["scan01.jpg", "scan03.jpg"],
        ["page_2_back.jpg", "page_3_front.jpg"],
        ["001_front.jpg", "002.jpg"],
        ["scan_001_back.jpg", "scan_002_back.jpg"],
        ["sheet01.jpg", "sheet02.bmp", "sheet03.jpg"],
        ["page_0001.jpg", "page_0004.jpg"],
        ["page_0001.jpg", "page_0001.tif", "page_0002.jpg", "page_0002.tif"],
        ["page-1.jpg", "page_2.jpg"],
        ["page_0001.tif", "page_0002.tif", "sane.json"],
        ["page_0001.tif", "page_0002.tif", "request.json"],
        ["page_0001.tif", "page_0002.tif", "report.json"],
        ["page_0001.tif", "page_0002.tif", ".page_0003.raw.part"],
        ["image1.jpg", "image2.jpg", ".scanning"],
        ["image1.jpg", "image2.jpg", "acquisition.json"],
        ["page_0001.tif", "page_0002.tif", "page_0003.tif.part"],
        ["scan_1_front.jpg", "scan_4_back.jpg"],
        ["front1.jpg", "back1.jpg", "front2.jpg", "back3.jpg"],
        ["sheet1.jpg", "sheet2.webp", "sheet3.jpg"],
        ["sheet1.jpg", "sheet2_b.jpg"],
    ])
    func ambiguousFolder(names: [String]) throws {
        let folder = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: folder) }
        let jpeg = try encodedImage()
        for name in names { try jpeg.write(to: folder.appendingPathComponent(name)) }
        #expect(throws: ScanFolder.ReadError.self) { try ScanFolder.read(folder, singleSided: false) }
    }

    @Test func aPictureInBothFormsIsOnePicture() throws {
        let folder = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: folder) }
        let sides = try [encodedImage(), encodedImage(width: 90)]
        for (number, side) in zip(1..., sides) {
            try side.write(to: folder.appendingPathComponent("img_\(number).jpg"))
            try encodedImage(.heic).write(to: folder.appendingPathComponent("IMG_\(number).HEIC"))
        }
        let (card, more) = try (#require(ScanFolder.read(folder, singleSided: false).first), ScanFolder.read(folder, singleSided: true))
        #expect([card.front, card.back] == sides && more.map(\.front) == sides)
        // without a copy it is read itself
        try FileManager.default.removeItem(at: folder.appendingPathComponent("img_2.jpg"))
        let read = try ScanFolder.read(folder, singleSided: false)
        #expect(read.count == 1 && read[0].front == sides[0] && read[0].back != nil && read[0].back != sides[1])
        #expect(read[0].replacement == true)
        let copy = try #require(read[0].back)
        let source = try #require(CGImageSourceCreateWithData(copy as CFData, nil))
        #expect(CGImageSourceGetType(source) as String? == UTType.jpeg.identifier)
    }

    @Test func alternatingScansSurviveReviewRelaunchAndChunking() async throws {
        let folder = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: folder) }
        let jpeg = try encodedImage()
        for i in 1...3 { try jpeg.write(to: folder.appendingPathComponent("page\(i).jpg")) }
        var cards = try ScanFolder.read(folder, singleSided: false)
        #expect(cards.count == 2 && cards.allSatisfy { $0.scanPairing == .alternating })
        #expect(cards[1].back == nil)
        cards[0].back = try encodedImage()
        let location = folder.appendingPathComponent("queue")
        let saved = try await UploadQueue(directory: location).add(batch: "A", cards: cards,
                                                                   singleSided: false, secondLook: false)
        let queue = UploadQueue(directory: location)
        let restored = await queue.captures()
        #expect(restored == saved && restored[0].scanPairing == .alternating)
        let items = try #require(await queue.uploadItems(for: restored[0]))
        #expect(items[0].replacement == true && items[1].replacement == nil)
        let pair = CapturedCard(front: jpeg, back: jpeg, scanPairing: .alternating)
        let long = Array(repeating: pair, count: UploadQueue.mostCards)
        let split = try await queue.add(batch: "B", cards: long + [cards[1]], singleSided: false, secondLook: false)
        #expect(split.count == 2 && split.allSatisfy { $0.scanPairing == .splitOdd })
        let even = UploadQueue.parts(of: long + [pair], singleSided: false)
        #expect(even.count == 2 && even.allSatisfy { $0.first?.scanPairing == .alternating })
    }

    @Test("Scanner originals survive review, relaunch and upload without JPEG conversion")
    func scannerOriginals() async throws {
        let folder = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: folder) }
        let tiff = try encodedImage(.tiff), jpeg = try encodedImage()
        try tiff.write(to: folder.appendingPathComponent("page_0001.tif"))
        try jpeg.write(to: folder.appendingPathComponent("page_0002.jpg"))
        let cards = try ScanFolder.read(folder, singleSided: false)
        let first = try #require(cards.first)
        #expect(first.front == tiff && first.back == jpeg && first.replacement == nil)
        let review = try #require(UploadQueue.parts(of: cards, singleSided: false).first?.first)
        #expect(review.front == tiff && review.back == jpeg)
        let location = folder.appendingPathComponent("queue")
        _ = try await UploadQueue(directory: location).add(batch: "Box", cards: cards, singleSided: false,
                                                           secondLook: false, protectedCards: true)
        let queue = UploadQueue(directory: location)
        let saved = try #require(await queue.captures().first)
        #expect(saved.protectedCards == true && saved.cards[0].front.hasSuffix(".tif"))
        let uploaded = try #require(await queue.uploadItems(for: saved)?.first)
        #expect(uploaded.front == tiff.base64EncodedString() && uploaded.back == jpeg.base64EncodedString())
        #expect(uploaded.replacement == nil)
    }

    @Test("Scanner pages never shrink to fit an upload")
    func oversizedScannerPair() async throws {
        let folder = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: folder) }
        var page = try encodedImage()
        page.append(Data(repeating: 0, count: 17_250_000))
        let card = CapturedCard(front: page, back: page, scanPairing: .alternating)
        #expect(UploadQueue.parts(of: [card], singleSided: false).isEmpty)
        let queue = UploadQueue(directory: folder.appendingPathComponent("queue"))
        do {
            _ = try await queue.add(batch: "Box", cards: [card], singleSided: false, secondLook: false)
            Issue.record("Scanner originals should never be silently reduced")
        } catch UploadQueueError.scanTooLarge {}
        #expect(await queue.captures().isEmpty)
        try page.write(to: folder.appendingPathComponent("page_0001.jpg"))
        try page.write(to: folder.appendingPathComponent("page_0002.jpg"))
        do {
            _ = try ScanFolder.read(folder, singleSided: false)
            Issue.record("A large pair entered review")
        } catch UploadQueueError.scanTooLarge {}
        #expect(try ScanFolder.read(folder, singleSided: true).count == 2)
    }

    @Test func oversizedValidJPEGIsReducedOnlyForSending() async throws {
        let encoded = try encodedImage()
        // Padding after the JPEG end marker avoids allocating a huge bitmap on CI.
        var bytes = encoded
        bytes.append(Data(repeating: 0, count: 35_000_000))
        let folder = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: folder) }
        let queue = UploadQueue(directory: folder)
        let saved = try await queue.add(batch: "box", cards: [CapturedCard(front: bytes, back: encoded)],
                                        singleSided: false, secondLook: false)
        let items = await queue.uploadItems(for: saved[0])
        let sent = try #require(items?.first)
        let front = try #require(Data(base64Encoded: sent.front))
        let backString = try #require(sent.back)
        let back = try #require(Data(base64Encoded: backString))
        #expect(UploadQueue.requestBytes(of: front) + UploadQueue.requestBytes(of: back) < UploadQueue.mostRequestBytes)
        #expect(CGImageSourceCreateWithData(front as CFData, nil) != nil)
        #expect(await queue.photo(of: saved[0].id, file: saved[0].cards[0].front) == bytes)
    }

    @Test func oversizedInvalidOriginalSurvives() async throws {
        let folder = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: folder) }
        let queue = UploadQueue(directory: folder)
        let bytes = Data(repeating: 1, count: 35_000_000)
        let kept = try await queue.add(batch: "box", cards: [CapturedCard(front: bytes)],
                                       singleSided: true, secondLook: false)
        #expect(await queue.uploadItems(for: kept[0]) == nil)
        #expect(await queue.photo(of: kept[0].id, file: kept[0].cards[0].front) == bytes)
    }

    @Test func singleOversizedCaptureIsNotSentInOneRequest() {
        let huge = CapturedCard(front: Data(repeating: 5, count: 21_000_000),
                                back: Data(repeating: 3, count: 21_000_000))
        let parts = UploadQueue.parts(of: [huge], singleSided: false)
        let size = parts.first?.reduce(0) { $0 + UploadQueue.requestBytes(of: $1.front) + UploadQueue.requestBytes(of: $1.back) } ?? 0
        #expect(parts.isEmpty)
        #expect(size <= UploadQueue.mostRequestBytes)
    }
}
