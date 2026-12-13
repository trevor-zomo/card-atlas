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
                                           singleSided: true, secondLook: false)
        _ = await UploadQueueRunner.run(queue: queue, transport: RestartedMac(), retryFailed: false,
                                        pollEvery: .milliseconds(1))
        let remaining = await queue.captures()
        #expect(remaining.count == original.count)
    }

    @Test func oversizedValidJPEGIsReducedOnlyForSending() async throws {
        let context = try #require(CGContext(data: nil, width: 80, height: 120, bitsPerComponent: 8,
                                             bytesPerRow: 0, space: CGColorSpaceCreateDeviceRGB(),
                                             bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue))
        let image = try #require(context.makeImage())
        let encoded = NSMutableData()
        let destination = try #require(CGImageDestinationCreateWithData(
            encoded, UTType.jpeg.identifier as CFString, 1, nil))
        CGImageDestinationAddImage(destination, image, nil)
        try #require(CGImageDestinationFinalize(destination))
        // Padding after the JPEG end marker avoids allocating a huge bitmap on CI.
        var bytes = encoded as Data
        bytes.append(Data(repeating: 0, count: 35_000_000))
        let folder = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: folder) }
        let queue = UploadQueue(directory: folder)
        let saved = try await queue.add(batch: "box", cards: [CapturedCard(front: bytes, back: encoded as Data)],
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
