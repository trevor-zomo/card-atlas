import CoreGraphics
import CoreVideo
import CryptoKit
import Foundation
import ImageIO

public struct CaptureAdvice: Sendable {
    public let report: CaptureReport
    public let checkedLibrary: Bool
}

/// Local checks for the same selection the user can still replace or keep offline.
/// Computations use bounded thumbnails, never the queued originals.
enum LocalCaptureQuality {
    static func report(_ cards: [CapturedCard], secondLook: Bool) -> CaptureReport {
        var seen = [SHA256.Digest: Int]()
        let entries = cards.enumerated().map { index, card in
            var issues = inspect(card.front, side: "front")
            if card.scanPairing == .alternating && card.back == nil {
                issues.append(CaptureIssue(code: "pair", side: "", title: "Unpaired page",
                    advice: "Check the page order. A missing scan could shift later pairs.", cardID: ""))
            }
            if let back = card.back {
                issues += inspect(back, side: "back")
                if card.front == back {
                    issues.append(CaptureIssue(code: "pair", side: "", title: "Check both sides",
                        advice: "Both photos are the same. Check that one shows the back.", cardID: ""))
                }
            }
            let digest = SHA256.hash(data: card.front)
            if let first = seen[digest], !secondLook {
                issues.append(CaptureIssue(code: "duplicate", side: "", title: "Possible duplicate",
                    advice: "Compare with card \(first) in this selection. Keep both if they are separate copies.", cardID: ""))
            }
            seen[digest] = index + 1
            return CaptureReport.Item(index: index + 1, issues: issues)
        }
        return CaptureReport(items: entries)
    }

    static func inspect(_ data: Data, side: String) -> [CaptureIssue] {
        var result = [CaptureIssue]()
        func warn(_ code: String, _ title: String, _ advice: String) {
            result.append(CaptureIssue(code: code, side: side, title: title, advice: advice, cardID: ""))
        }
        let options: [CFString: Any] = [kCGImageSourceCreateThumbnailFromImageAlways: true,
                                         kCGImageSourceCreateThumbnailWithTransform: true,
                                         kCGImageSourceThumbnailMaxPixelSize: 480]
        guard let src = CGImageSourceCreateWithData(data as CFData, nil),
              let image = CGImageSourceCreateThumbnailAtIndex(src, 0, options as CFDictionary),
              image.width >= 24, image.height >= 24 else {
            warn("missing", "Check this photo", "Choose a clear image of this side before saving.")
            return result
        }
        let w = image.width, h = image.height
        var rgba = [UInt8](repeating: 0, count: w * h * 4)
        rgba.withUnsafeMutableBytes { bytes in
            let context = CGContext(data: bytes.baseAddress, width: w, height: h, bitsPerComponent: 8,
                                    bytesPerRow: w * 4, space: CGColorSpaceCreateDeviceRGB(),
                                    bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)
            context?.draw(image, in: CGRect(x: 0, y: 0, width: w, height: h))
        }
        var pixels = [UInt8](repeating: 0, count: w * h)
        var clipped = [Bool](repeating: false, count: w * h)
        for i in pixels.indices {
            let r = Int(rgba[i*4]), g = Int(rgba[i*4+1]), b = Int(rgba[i*4+2])
            pixels[i] = UInt8((77*r + 150*g + 29*b) >> 8)
            clipped[i] = min(r, g, b) >= 250
        }
        let n = min(w, h)
        let ratio = Double(n) / Double(max(w, h))
        if ratio < 0.615 || ratio > 0.815 {
            warn("edge", "Check the edges", "Keep the whole card visible against a plain background.")
        }
        // The printed center must contain sharp transitions, even if the border is crisp.
        var sum = 0, count = 0
        for y in stride(from: h / 9, to: h - h / 9, by: 2) {
            for x in stride(from: w / 9, to: w - w / 9, by: 2) {
                let i = y * w + x
                let horizontal = Int(pixels[i-1]) + Int(pixels[i+1])
                let vertical = Int(pixels[i-w]) + Int(pixels[i+w])
                let laplacian = horizontal + vertical - 4 * Int(pixels[i])
                sum += laplacian * laplacian
                count += 1
            }
        }
        if n < 170 || sum < count * 55 {
            warn("blur", "Soft detail", "Hold steady and focus on the printed name.")
        }
        if missingCorner(pixels, width: w, height: h) {
            warn("corner", "A corner may be missing", "Show all four corners before taking the picture.")
        }
        let white = clipped
        if highlight(&clipped, pixels, width: w, height: h) || lamp(white, pixels, width: w, height: h) {
            warn("glare", "Possible glare", "Move the light to one side or tilt the sleeve away from it.")
        }
        return result
    }

    /// Check only the detected card, never a bright lamp or table outside it. Sample a small,
    /// upright grid from the camera buffer without encoding a preview or retaining the frame.
    /// Unsupported formats still get full checks when the user takes the photo.
    static func reflection(in image: CVPixelBuffer, corners: [CGPoint]) -> Bool {
        let format = CVPixelBufferGetPixelFormatType(image)
        let bgra = format == kCVPixelFormatType_32BGRA
        let video = format == kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange
        guard bgra || video || format == kCVPixelFormatType_420YpCbCr8BiPlanarFullRange,
              corners.count == 4, corners.allSatisfy({ (0...1).contains($0.x) && (0...1).contains($0.y) }),
              CVPixelBufferLockBaseAddress(image, .readOnly) == kCVReturnSuccess else { return false }
        defer { CVPixelBufferUnlockBaseAddress(image, .readOnly) }
        // 8-bit camera luma maps white to 235 in video range and 255 in full range.
        let base = bgra ? CVPixelBufferGetBaseAddress(image) : CVPixelBufferGetBaseAddressOfPlane(image, 0)
        let stride = bgra ? CVPixelBufferGetBytesPerRow(image) : CVPixelBufferGetBytesPerRowOfPlane(image, 0)
        guard let bytes = base?.assumingMemoryBound(to: UInt8.self) else { return false }
        let width = CGFloat(CVPixelBufferGetWidth(image) - 1), height = CGFloat(CVPixelBufferGetHeight(image) - 1)
        let p = corners.map { CGPoint(x: $0.x * width, y: $0.y * height) }
        let landscape = abs(p[1].x - p[0].x) > abs(p[3].y - p[0].y)
        let (w, h) = landscape ? (176, 128) : (128, 176)
        var brightCount = 0
        var pixels = [UInt8](repeating: 0, count: w * h)
        var clipped = [Bool](repeating: false, count: w * h)
        for y in 0..<h {
            let v = (CGFloat(y) + 0.5) / CGFloat(h)
            let left = CGPoint(x: p[0].x + (p[3].x - p[0].x) * v, y: p[0].y + (p[3].y - p[0].y) * v)
            let right = CGPoint(x: p[1].x + (p[2].x - p[1].x) * v, y: p[1].y + (p[2].y - p[1].y) * v)
            for x in 0..<w {
                let u = (CGFloat(x) + 0.5) / CGFloat(w)
                let col = Int(left.x + (right.x - left.x) * u)
                let row = Int(left.y + (right.y - left.y) * u)
                let i = y * w + x
                if bgra {
                    let b = bytes + row * stride + col * 4
                    let red = 77 * Int(b[2])
                    let green = 150 * Int(b[1])
                    let blue = 29 * Int(b[0])
                    pixels[i] = UInt8((red + green + blue) >> 8)
                    clipped[i] = min(b[0], b[1], b[2]) >= 252
                } else {
                    let y = bytes[row * stride + col]
                    pixels[i] = video ? UInt8(clamping: (Int(y) - 16) * 255 / 219) : y
                    clipped[i] = y >= (video ? 232 : 252)
                }
                if clipped[i] { brightCount += 1 }
            }
        }
        guard brightCount * 1000 >= 15 * w * h else { return false }
        // White lettering can touch a reflection. If the combined shape is irregular,
        // remove one-pixel bridges and try the same highlight test on its solid interior.
        let solid = clipped
        if highlight(&clipped, pixels, width: w, height: h, live: true) { return true }
        for y in 1..<(h - 1) {
            for x in 1..<(w - 1) {
                let i = y * w + x
                clipped[i] = solid[i] && solid[i-1] && solid[i+1] && solid[i-w] && solid[i+w]
            }
        }
        return highlight(&clipped, pixels, width: w, height: h, live: true)
    }

    /// Background instead of the corner between two margins that match, as the server looks for it.
    private static func missingCorner(_ pixels: [UInt8], width w: Int, height h: Int) -> Bool {
        let n = min(w, h)
        guard n >= 100 else { return false }
        // The margins are read beyond the reach of a large missing piece.
        let depth = n * 15 / 1000 ..< n * 40 / 1000, along = n * 23 / 100 ..< n * 28 / 100
        for (x, y, dx, dy) in [(0, 0, 1, 1), (w-1, 0, -1, 1), (0, h-1, 1, -1), (w-1, h-1, -1, -1)] {
            func values(_ columns: Range<Int>, _ rows: Range<Int>) -> [Double] {
                rows.flatMap { row in columns.map { Double(pixels[(y + row * dy) * w + x + $0 * dx]) } }
            }
            func spread(_ values: [Double]) -> (mean: Double, deviation: Double) {
                let mean = values.reduce(0, +) / Double(values.count)
                return (mean, (values.reduce(0) { $0 + ($1 - mean) * ($1 - mean) } / Double(values.count)).squareRoot())
            }
            let tip = spread(values(depth, depth)), margins = spread(values(along, depth) + values(depth, along))
            if tip.deviation < 18, margins.deviation < 16, abs(tip.mean - margins.mean) > 62 { return true }
        }
        return false
    }

    /// A light reflected in a sleeve can be almost a solid rectangle along its
    /// long axis even when it covers very little of the upright bounding box.
    private static func isDiagonalStreak(_ component: [Int], width: Int) -> Bool {
        var sx = 0.0, sy = 0.0, xx = 0.0, yy = 0.0, xy = 0.0
        for i in component {
            let x = Double(i % width), y = Double(i / width)
            sx += x
            sy += y
            xx += x * x
            yy += y * y
            xy += x * y
        }
        let count = Double(component.count)
        // Project onto the principal axes of the bright pixels.
        let angle = 0.5 * atan2(2 * (xy - sx * sy / count), xx - yy - (sx * sx - sy * sy) / count)
        let c = cos(angle), s = sin(angle)
        var x0 = Double.infinity, x1 = -Double.infinity, y0 = Double.infinity, y1 = -Double.infinity
        for i in component {
            let x = Double(i % width), y = Double(i / width)
            let u = c * x + s * y, v = c * y - s * x
            x0 = min(x0, u)
            x1 = max(x1, u)
            y0 = min(y0, v)
            y1 = max(y1, v)
        }
        let length = x1 - x0 + 1, breadth = y1 - y0 + 1
        return length >= 2 * breadth && count >= 0.70 * length * breadth
    }

    /// Everything that hangs together with one white pixel. It is taken out of the picture.
    private static func takeArea(_ start: Int, from bright: inout [Bool], width w: Int, height h: Int) -> [Int] {
        var area = [start], next = 0
        bright[start] = false
        while next < area.count {
            let x = area[next] % w, y = area[next] / w
            next += 1
            for row in max(0, y-1)...min(y+1, h-1) {
                for col in max(0, x-1)...min(x+1, w-1) where bright[row*w + col] {
                    bright[row*w + col] = false
                    area.append(row*w + col)
                }
            }
        }
        return area
    }

    /// The brightness going outwards from a white area, in rings of a hundredth of the card.
    /// This share of each ring is darker, in percent.
    private static func around(_ area: [Int], _ p: [UInt8], share: Int, start: Int = 0,
                               width w: Int, height h: Int) -> [Int] {
        var seen = [Bool](repeating: false, count: w * h)
        for i in area { seen[i] = true }
        let step = max(2, (min(w, h) + 48) / 96)
        var edge = area, values = [UInt8](), rings = [Int]()
        for distance in 1...(start + 7 * step) {
            var further = [Int]()
            for i in edge {
                let x = i % w, y = i / w
                for row in max(0, y-1)...min(y+1, h-1) {
                    for col in max(0, x-1)...min(x+1, w-1) where !seen[row*w + col] {
                        seen[row*w + col] = true
                        further.append(row*w + col)
                    }
                }
            }
            edge = further
            guard distance > start else { continue }
            for i in further { values.append(p[i]) }
            if (distance - start) % step == 0, !values.isEmpty {
                rings.append(Int(values.sorted()[values.count * share / 100]))
                values.removeAll(keepingCapacity: true)
            }
        }
        return rings
    }

    /// A large white area that no printed edge ends: the light falls evenly until the print shows again.
    private static func lamp(_ white: [Bool], _ p: [UInt8], width w: Int, height h: Int) -> Bool {
        guard min(w, h) >= 100 else { return false }
        // White lines and letters that touch the light are no part of it. What counts is the middle
        // of white squares. Here is the size of the largest one that ends at each pixel.
        let reach = min(w, h) / 64
        var size = [Int](repeating: 0, count: w * h), solid = [Bool](repeating: false, count: w * h)
        for y in 1..<h {
            for i in (y*w + 1)..<(y*w + w) where white[i] {
                size[i] = 1 + min(size[i-1], size[i-w], size[i-w-1])
                if size[i] > 2 * reach { solid[i - reach*w - reach] = true }
            }
        }
        for start in solid.indices where solid[start] {
            let area = takeArea(start, from: &solid, width: w, height: h)
            guard area.count * 25 >= w * h else { continue }
            // A light as wide as the card has white margins beside it. The darker third is the print.
            let rings = around(area, p, share: 30, start: reach, width: w, height: h)
            if rings.count > 3, rings[0] >= 200, rings[0] - rings[rings.count - 1] >= 25,
               zip(rings, rings.dropFirst()).allSatisfy({ $1 <= $0 + 5 }) { return true }
        }
        return false
    }

    /// Test entire highlights. A white patch inside a printed statistics table or jersey
    /// can look solid locally while the larger shape contains text, holes and dark outlines.
    private static func highlight(_ bright: inout [Bool], _ p: [UInt8], width w: Int, height h: Int,
                                  live: Bool = false) -> Bool {
        guard min(w, h) >= 100 else { return false }
        let contrast: UInt8 = live ? 230 : 206
        for start in bright.indices where bright[start] {
            let component = takeArea(start, from: &bright, width: w, height: h)
            guard component.count * 1000 >= 15 * w * h else { continue }
            var x0 = w, y0 = h, x1 = 0, y1 = 0
            for position in component {
                let x = position % w, y = position / w
                x0 = min(x0, x); x1 = max(x1, x)
                y0 = min(y0, y); y1 = max(y1, y)
            }
            guard x0 > w/28, w-x1 > w/28, y0 > h/28, h-y1 > h/28,
                  component.count * 100 >= 70 * (x1-x0+1) * (y1-y0+1) ||
                    isDiagonalStreak(component, width: w) else { continue }
            var left = [Int](repeating: w, count: h), right = [Int](repeating: 0, count: h)
            for index in component {
                let y = index/w, x = index%w
                left[y] = min(left[y], x)
                right[y] = max(right[y], x)
            }
            let offset = max(2, min(w, h)/72)
            var area = 0, dark = 0
            for y in y0...y1 {
                area += right[y] - left[y] + 1
                if p[y*w + left[y] - offset] < contrast { dark += 1 }
                if p[y*w + right[y] + offset] < contrast { dark += 1 }
            }
            guard component.count * 100 >= 93 * area else { continue }
            let samples = 2 * (y1 - y0 + 1)
            // Past the dark line around a white panel the card is just as bright again.
            if dark * 2 > samples, live || !around(component, p, share: 50, width: w, height: h)
                .dropFirst(2).prefix(4).contains(where: { $0 >= 225 }) { return true }
            // A thin reflection can cross a white uniform. In the lower-resolution preview,
            // require a solid elongated shape before accepting a third of the outline as contrast.
            if live && dark * 3 > samples && isDiagonalStreak(component, width: w) { return true }
        }
        return false
    }
}

public typealias PhotoReviewer = @MainActor ([CapturedCard], Bool, RescanTarget?) async -> [CapturedCard]?

extension AppStore {
    public func captureAdvice(_ cards: [CapturedCard], secondLook: Bool, target: RescanTarget?) async -> CaptureAdvice {
        if let client, connectionStatus.isOnline, state.scanRepairs != nil {
            let parts = await Task.detached(priority: .userInitiated) {
                UploadQueue.parts(of: cards, singleSided: false)
            }.value
            do {
                var entries = [CaptureReport.Item]()
                for part in parts {
                    try Task.checkCancellation()
                    let report = try await client.checkPhotos(part, secondLook: secondLook, target: target)
                    guard report.items.map(\.index) == Array(1...part.count) else { throw URLError(.badServerResponse) }
                    let offset = entries.count
                    entries += report.items.map { CaptureReport.Item(index: $0.index + offset, issues: $0.issues) }
                }
                if entries.count == cards.count {
                    return CaptureAdvice(report: CaptureReport(items: entries), checkedLibrary: true)
                }
            } catch { /* If the connection drops, the device can still inspect and queue the photos. */ }
        }
        let report = await Task.detached(priority: .userInitiated) {
            LocalCaptureQuality.report(cards, secondLook: secondLook)
        }.value
        return CaptureAdvice(report: report, checkedLibrary: false)
    }
}
