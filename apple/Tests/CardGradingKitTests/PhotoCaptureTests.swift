import CoreGraphics
import CoreVideo
import Foundation
import ImageIO
import Testing
import UniformTypeIdentifiers
@testable import CardGradingKit

@Suite("Framing and paired photos")
struct PhotoCaptureTests {
    private let size = CGSize(width: 900, height: 1200)
    private let points = [CGPoint(x: 0.12, y: 0.10), CGPoint(x: 0.88, y: 0.10),
                          CGPoint(x: 0.88, y: 0.90), CGPoint(x: 0.12, y: 0.90)]

    @Test("The shutter waits for three steady frames, releases on motion and resets on rotation")
    func lock() {
        var guide = CardFrameGuide()
        for hint in [CardFrameGuide.Hint.holdStill, .holdStill, .ready, .ready] {
            guide.observe(points, imageSize: size)
            #expect(guide.hint == hint)
        }
        let moved = points.map { CGPoint(x: $0.x - 0.065, y: $0.y) }
        guide.observe(moved, imageSize: size)
        #expect(guide.hint == .holdStill)
        guide.observe(moved, imageSize: size)
        guide.observe(moved, imageSize: CGSize(width: 1200, height: 900))
        #expect(guide.hint == .holdStill)
        guide.observe(nil, imageSize: size)
        #expect(guide.hint == .searching)
        #expect(guide.overlay(in: size, fill: false).isEmpty)
    }

    @Test("Clipping, small cards, tilt, invalid input and letterboxing")
    func guidance() throws {
        var guide = CardFrameGuide()
        var changed = points
        changed[1].x = 0.99
        guide.observe(changed, imageSize: size)
        #expect(guide.hint == .stepBack)
        changed[1].x = 0.65
        guide.observe(changed, imageSize: size)
        #expect(guide.hint == .level)
        changed[1].y = .nan
        guide.observe(changed, imageSize: size)
        #expect(guide.hint == .searching)
        guide.observe(points.map { CGPoint(x: $0.x / 3, y: $0.y / 3) }, imageSize: size)
        #expect(guide.hint == .moveCloser)
        guide.observe(points, imageSize: size)
        let viewport = CGSize(width: 300, height: 600)
        let fit = try #require(guide.overlay(in: viewport, fill: false).first)
        #expect(abs(fit.x - 36) < 0.001 && abs(fit.y - 140) < 0.001)
        let fill = try #require(guide.overlay(in: viewport, fill: true).first)
        #expect(abs(fill.x + 21) < 0.001 && abs(fill.y - 60) < 0.001)
    }

    @Test("Live glare reads the detected card on both camera luma ranges and BGRA")
    func glare() throws {
        for format in [kCVPixelFormatType_420YpCbCr8BiPlanarFullRange,
                       kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange, kCVPixelFormatType_32BGRA] {
            let bgra = format == kCVPixelFormatType_32BGRA
            let white: UInt8 = format == kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange ? 235 : 255
            var image: CVPixelBuffer?
            let status = CVPixelBufferCreate(nil, 400, 560, format, nil, &image)
            try #require(status == kCVReturnSuccess)
            let frame = try #require(image)
            func paint(x: Range<Int>, y: Range<Int>, value: UInt8) throws {
                let locked = CVPixelBufferLockBaseAddress(frame, [])
                try #require(locked == kCVReturnSuccess)
                defer { CVPixelBufferUnlockBaseAddress(frame, []) }
                let base = bgra ? CVPixelBufferGetBaseAddress(frame) : CVPixelBufferGetBaseAddressOfPlane(frame, 0)
                let stride = bgra ? CVPixelBufferGetBytesPerRow(frame) : CVPixelBufferGetBytesPerRowOfPlane(frame, 0)
                let address = try #require(base)
                let bytes = bgra ? 4 : 1
                for row in y {
                    memset(address + row * stride + x.lowerBound * bytes, Int32(value), x.count * bytes)
                }
            }
            try paint(x: 0..<400, y: 0..<560, value: 62)
            try paint(x: 2..<46, y: 90..<440, value: white)
            #expect(!LocalCaptureQuality.reflection(in: frame, corners: points))
            try paint(x: 164..<221, y: 111..<420, value: white)
            #expect(LocalCaptureQuality.reflection(in: frame, corners: points))
            // The reflection can touch small printed letters. Its solid core is still visible.
            try paint(x: 105..<164, y: 251..<254, value: white)
            try paint(x: 221..<295, y: 191..<194, value: white)
            #expect(LocalCaptureQuality.reflection(in: frame, corners: points))
            // Break the white patch into printed rows.
            for line in stride(from: 112, to: 420, by: 14) {
                try paint(x: 164..<221, y: line..<(line + 5), value: 60)
            }
            #expect(!LocalCaptureQuality.reflection(in: frame, corners: points))
            #expect(!LocalCaptureQuality.reflection(in: frame, corners: []))
        }
    }

    @Test("The back always belongs to the accepted front even after reordering or removing another pair")
    func acceptingFaces() {
        var draft = PhotoSelection()
        let id = UUID(), removed = UUID()
        let front = Data([1]), back = Data([2]), better = Data([3])
        let orphan = draft.accept(back, side: .back, id: id, new: true)
        #expect(!orphan)
        let first = draft.accept(better, side: .front, id: removed, new: true)
        #expect(first)
        let second = draft.accept(front, side: .front, id: id, new: true)
        #expect(second)
        let duplicate = draft.accept(better, side: .front, id: id, new: true)
        #expect(!duplicate)
        #expect(draft.missingBacks == 2 && !draft.hasBacks)
        draft.remove(removed)
        let late = draft.accept(back, side: .back, id: removed)
        #expect(!late)
        let paired = draft.accept(back, side: .back, id: id)
        #expect(paired)
        #expect(draft.missingBacks == 0 && draft.hasBacks)
        let replaced = draft.accept(better, side: .front, id: id)
        #expect(replaced)
        #expect(draft.cards.first?.front == better && draft.cards.first?.back == back)
        draft.swapFaces(id)
        #expect(draft.cards.first?.front == back && draft.cards.first?.back == better)
        draft.removeBack(id)
        #expect(draft.cards.first?.front == back && !draft.hasBacks && draft.missingBacks == 1)
    }

    @Test("A new pair never fills in the missing last back of an earlier document scan")
    func batch() {
        var draft = PhotoSelection()
        let pages = (0..<7).map { Data([UInt8($0)]) }
        draft.append(Array(pages.prefix(3)), frontsOnly: false)
        draft.append(Array(pages[3...4]), frontsOnly: false)
        draft.append(Array(pages.suffix(2)), frontsOnly: true)
        #expect(draft.cards.map(\.front) == [pages[0], pages[2], pages[3], pages[5], pages[6]])
        #expect(draft.cards.map(\.back) == [pages[1], nil, pages[4], nil, nil])
        #expect(draft.missingBacks == 3)
    }

    @Test("Normalize rotation once and do not carry phone location into the queue")
    func orientation() throws {
        let context = try #require(CGContext(data: nil, width: 420, height: 300, bitsPerComponent: 8,
            bytesPerRow: 1680, space: CGColorSpaceCreateDeviceRGB(), bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue))
        context.setFillColor(gray: 0.6, alpha: 1)
        context.fill(CGRect(x: 0, y: 0, width: 420, height: 300))
        let data = NSMutableData()
        let dest = try #require(CGImageDestinationCreateWithData(data, UTType.jpeg.identifier as CFString, 1, nil))
        let props: [CFString: Any] = [kCGImagePropertyOrientation: 6,
            kCGImagePropertyGPSDictionary: [kCGImagePropertyGPSLatitude: 10, kCGImagePropertyGPSLatitudeRef: "N"]]
        CGImageDestinationAddImage(dest, try #require(context.makeImage()), props as CFDictionary)
        #expect(CGImageDestinationFinalize(dest))
        let original = try #require(CGImageSourceCreateWithData(data, nil))
        let before = try #require(CGImageSourceCopyPropertiesAtIndex(original, 0, nil) as? [CFString: Any])
        #expect(before[kCGImagePropertyGPSDictionary] != nil)
        let bytes = try #require(CardPhoto.jpeg(data as Data))
        let src = try #require(CGImageSourceCreateWithData(bytes as CFData, nil))
        let after = try #require(CGImageSourceCopyPropertiesAtIndex(src, 0, nil) as? [CFString: Any])
        #expect(after[kCGImagePropertyPixelWidth] as? Int == 300)
        #expect(after[kCGImagePropertyPixelHeight] as? Int == 420)
        #expect(after[kCGImagePropertyGPSDictionary] == nil)
        #expect(CardPhoto.check(bytes, side: .back).map(\.side) == ["back"])
        #expect(CardPhoto.jpeg(Data()) == nil)
    }
}
