import CoreGraphics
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

    private static func inspect(_ data: Data, side: String) -> [CaptureIssue] {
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
        if highlight(&clipped, pixels, width: w, height: h) {
            warn("glare", "Possible glare", "Move the light to one side or tilt the sleeve away from it.")
        }
        return result
    }

    private static func missingCorner(_ pixels: [UInt8], width w: Int, height h: Int) -> Bool {
        let n = min(w, h)
        guard n >= 100 else { return false }
        for (x, y, dx, dy) in [(0, 0, 1, 1), (w-1, 0, -1, 1), (0, h-1, 1, -1), (w-1, h-1, -1, -1)] {
            func patch(_ ox: Int, _ oy: Int) -> (Int, Int) {
                var low = 255, high = 0
                for j in 0 ..< n / 45 {
                    for i in 0 ..< n / 45 {
                        let value = Int(pixels[(y + (oy + j) * dy) * w + x + (ox + i) * dx])
                        low = min(low, value)
                        high = max(high, value)
                    }
                }
                return (low, high)
            }
            let tip = patch(n/60, n/60), a = patch(n/10, n/60), b = patch(n/60, n/10)
            let low = min(a.0, b.0), high = max(a.1, b.1)
            if high - low < 32, tip.1 - tip.0 < 36, low - tip.1 > 58 || tip.0 - high > 58 { return true }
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

    /// Test entire highlights. A white patch inside a printed statistics table or jersey
    /// can look solid locally while the larger shape contains text, holes and dark outlines.
    private static func highlight(_ bright: inout [Bool], _ p: [UInt8], width w: Int, height h: Int) -> Bool {
        guard min(w, h) >= 100 else { return false }
        var component = [Int]()
        for start in bright.indices where bright[start] {
            component.removeAll(keepingCapacity: true)
            component.append(start)
            bright[start] = false
            var x0 = w, y0 = h, x1 = 0, y1 = 0, next = 0
            while next < component.count {
                let position = component[next]
                next += 1
                let x = position % w, y = position / w
                x0 = min(x0, x); x1 = max(x1, x)
                y0 = min(y0, y); y1 = max(y1, y)
                for row in max(0, y-1)...min(y+1, h-1) {
                    for col in max(0, x-1)...min(x+1, w-1) {
                        let i = row*w + col
                        if bright[i] { bright[i] = false; component.append(i) }
                    }
                }
            }
            guard component.count * 1000 >= 15 * w * h,
                  x0 > w/28, w-x1 > w/28, y0 > h/28, h-y1 > h/28,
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
                if p[y*w + left[y] - offset] < 206 { dark += 1 }
                if p[y*w + right[y] + offset] < 206 { dark += 1 }
            }
            if component.count * 100 >= 93 * area, dark > y1 - y0 + 1 { return true }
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
