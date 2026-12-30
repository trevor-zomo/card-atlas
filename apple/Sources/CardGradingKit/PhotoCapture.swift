import CoreGraphics
import Foundation
import ImageIO
import UniformTypeIdentifiers
import Vision

enum CardRectangle {
    static func request(live: Bool) -> VNDetectRectanglesRequest {
        let request = VNDetectRectanglesRequest()
        request.minimumAspectRatio = 0.62
        request.maximumAspectRatio = 0.82
        request.minimumSize = live ? 0.22 : 0.20
        request.minimumConfidence = live ? 0.58 : 0.55
        request.maximumObservations = 1
        if !live { request.quadratureTolerance = 25 }
        return request
    }

    static func corners(_ observation: VNRectangleObservation) -> [CGPoint] {
        [observation.topLeft, observation.topRight, observation.bottomRight, observation.bottomLeft]
            .map { CGPoint(x: $0.x, y: 1 - $0.y) }
    }
}

/// A rectangle in upright camera coordinates, origin at the upper left.
/// The overlay and the automatic shutter must agree on which frame is ready.
public struct CardFrameGuide: Sendable, Equatable {
    public enum Hint: Sendable {
        case searching, stepBack, moveCloser, level, holdStill, glare, ready

        public var text: String {
            switch self {
            case .searching: "Show all four corners against a plain background."
            case .stepBack: "Move back a little. Leave space around all four edges."
            case .moveCloser: "Move closer so the card fills more of the frame."
            case .level: "Hold the phone parallel to the card."
            case .holdStill: "Hold steady for a moment."
            case .glare: "Possible glare. Move the light to one side or turn off the torch."
            case .ready: "Ready. Keep all four edges in view."
            }
        }
    }

    public private(set) var hint: Hint = .searching
    public private(set) var corners: [CGPoint] = []
    private var imageSize = CGSize.zero
    private var stableFrames = 0

    public init() {}

    public mutating func observe(_ image: CVPixelBuffer) {
        let request = CardRectangle.request(live: true)
        let handler = VNImageRequestHandler(cvPixelBuffer: image, orientation: .up)
        try? handler.perform([request])
        let size = CGSize(width: CVPixelBufferGetWidth(image), height: CVPixelBufferGetHeight(image))
        observe(request.results?.first.map(CardRectangle.corners), imageSize: size)
        if hint == .ready && LocalCaptureQuality.reflection(in: image, corners: corners) {
            hint = .glare
        }
    }

    public mutating func observe(_ points: [CGPoint]?, imageSize size: CGSize) {
        guard size.width.isFinite, size.height.isFinite, size.width > 0, size.height > 0,
              let points, points.count == 4, points.allSatisfy({ $0.x.isFinite && $0.y.isFinite }) else {
            self = Self()
            return
        }
        let steady = imageSize == size && corners.count == 4 && zip(points, corners).allSatisfy {
            hypot($0.x - $1.x, $0.y - $1.y) < 0.018
        }
        corners = points
        imageSize = size
        let previous = steady ? stableFrames : 0
        stableFrames = 0

        guard points.allSatisfy({ (0.025...0.975).contains($0.x) && (0.025...0.975).contains($0.y) }) else {
            hint = .stepBack
            return
        }
        let lengths = (0..<4).map { i in
            let a = points[i], b = points[(i + 1) % 4]
            return hypot((a.x - b.x) * size.width, (a.y - b.y) * size.height)
        }
        func uneven(_ edge: CGFloat, _ opposite: CGFloat) -> Bool {
            min(edge, opposite) < 0.88 * max(edge, opposite)
        }
        if (lengths.max() ?? 0) < min(size.width, size.height) * 0.65 {
            hint = .moveCloser
        } else if uneven(lengths[0], lengths[2]) || uneven(lengths[1], lengths[3]) {
            hint = .level
        } else {
            stableFrames = min(3, previous + 1)
            hint = stableFrames == 3 ? .ready : .holdStill
        }
    }

    public func overlay(in size: CGSize, fill: Bool) -> [CGPoint] {
        guard !corners.isEmpty else { return [] }
        let x = size.width / imageSize.width, y = size.height / imageSize.height
        let scale = fill ? max(x, y) : min(x, y)
        return corners.map {
            CGPoint(x: size.width / 2 + ($0.x - 0.5) * scale * imageSize.width,
                    y: size.height / 2 + ($0.y - 0.5) * scale * imageSize.height)
        }
    }
}

/// Bake EXIF rotation into the pixels for consistent review, upload and offline OCR.
/// Creating a fresh image also keeps location metadata out of the saved card.
public enum CardPhoto {
    public static func jpeg(_ data: Data) -> Data? {
        guard let source = CGImageSourceCreateWithData(data as CFData, nil),
              let info = CGImageSourceCopyPropertiesAtIndex(source, 0, nil) as? [CFString: Any],
              let w = info[kCGImagePropertyPixelWidth] as? Int,
              let h = info[kCGImagePropertyPixelHeight] as? Int, min(w, h) >= 24 else { return nil }
        let options: [CFString: Any] = [kCGImageSourceCreateThumbnailFromImageAlways: true,
                                        kCGImageSourceCreateThumbnailWithTransform: true,
                                        kCGImageSourceThumbnailMaxPixelSize: min(max(w, h), 6144)]
        let result = NSMutableData()
        guard let image = CGImageSourceCreateThumbnailAtIndex(source, 0, options as CFDictionary),
              let output = CGImageDestinationCreateWithData(result, UTType.jpeg.identifier as CFString, 1, nil)
        else { return nil }
        CGImageDestinationAddImage(output, image, [kCGImageDestinationLossyCompressionQuality: 0.94] as CFDictionary)
        return CGImageDestinationFinalize(output) ? result as Data : nil
    }

    public static func check(_ data: Data, side: RepairSide) -> [CaptureIssue] {
        LocalCaptureQuality.inspect(data, side: side.rawValue)
    }
}

/// An answer about this selection only. It is never inferred from a preference or an earlier upload.
public enum ImageHandling: Equatable, Sendable {
    case loose, protectedOrUnsure

    public var protects: Bool { self == .protectedOrUnsure }

    /// Use the existing upload contract only after the user answers. A protected
    /// group must be added separately, never linked to a prepared copy.
    public func applying(to draft: CaptureDraft) -> CaptureDraft? {
        guard !protects || (!draft.secondLook && draft.target == nil) else { return nil }
        var selected = draft
        selected.protectedCards = protects
        return selected
    }
}

/// A display projection. Keep the original axis strings in the card and measurement history.
public struct CenteringReadout: Equatable, Sendable {
    public let leftRight, topBottom: String
    public let worst: Int?
    public var label: String { [leftRight, topBottom].filter { !$0.isEmpty }.joined(separator: " · ") }

    fileprivate init?(_ card: Card) {
        leftRight = card.centeringLeftRight
        topBottom = card.centeringTopBottom
        let axes = [leftRight, topBottom].filter { !$0.isEmpty }
        guard !axes.isEmpty else { return nil }
        var widest = 0.0
        for axis in axes {
            let pair = axis.components(separatedBy: "/").compactMap { Double($0.trimmingCharacters(in: .whitespaces)) }
            guard pair.count == 2, let split = CardLogic.parseCenteringSplit(axis),
                  split.0.isFinite, split.1.isFinite else { return nil }
            let sum = pair[0] + pair[1]
            guard abs(sum - 100) < 0.000001 || abs(sum - 1) < 0.000001 else { return nil }
            widest = max(widest, 100 * max(split.0, split.1))
        }
        if card.centeringWorst.isEmpty {
            worst = nil
        } else {
            guard let printed = Int(card.centeringWorst), (50...100).contains(printed),
                  abs(Double(printed) - widest) <= 0.5 else { return nil }
            worst = printed
        }
    }

    public func oriented(halfTurn: Bool) -> (leftRight: String, topBottom: String) {
        func orient(_ s: String) -> String {
            halfTurn ? s.components(separatedBy: "/").reversed().joined(separator: "/") : s
        }
        return (orient(leftRight), orient(topBottom))
    }

    /// The current server returns observed visible widths, 1-decimal corrected ratios and
    /// canonical Python splits. Legacy servers omitted canonical splits and could also use
    /// fractions. Require one convention for both axes and agreement with the saved scan.
    public func checkedOverlay(_ value: CardInspectGeometry?) -> CardInspectGeometry? {
        guard var g = value, g.canProjectGuides,
              let left = CardLogic.parseCenteringSplit(leftRight)?.0,
              let top = CardLogic.parseCenteringSplit(topBottom)?.0 else { return nil }
        if g.observedBorders == true || g.leftRight != nil || g.topBottom != nil {
            guard let lSplit = CardInspectGeometry.canonicalSplit(g.leftRight),
                  let tSplit = CardInspectGeometry.canonicalSplit(g.topBottom) else { return nil }
            func matchesSaved(_ canonical: (Int, Int), _ savedText: String, _ savedShare: Double) -> Bool {
                if let saved = CardInspectGeometry.canonicalSplit(savedText) {
                    return canonical.0 == saved.0 && canonical.1 == saved.1
                }
                return abs(Double(canonical.0) - 100 * savedShare) < 0.000001
            }
            guard matchesSaved(lSplit, leftRight, left), matchesSaved(tSplit, topBottom, top) else { return nil }
            return g
        }
        func agrees(_ pct: Double, _ saved: Double) -> Bool {
            abs(pct - 100 * saved) <= 0.5 && pct.rounded() == (100 * saved).rounded()
        }
        if agrees(g.leftRatio, left), agrees(g.topRatio, top) { return g }
        guard g.leftRatio <= 1, g.topRatio <= 1,
              agrees(g.leftRatio * 100, left), agrees(g.topRatio * 100, top),
              agrees(100 * Double(g.left) / Double(g.left + g.right), left),
              agrees(100 * Double(g.top) / Double(g.top + g.bottom), top) else { return nil }
        g.leftRatio *= 100
        g.topRatio *= 100
        return g
    }

    public func overlayNotice(_ value: CardInspectGeometry) -> String? {
        guard checkedOverlay(value) == nil else { return nil }
        if value.hasValidMeasurements {
            if value.uncertainEdge == true {
                return "Could not determine which edge entered the scanner first. This scan cannot verify the saved centering. Check the original borders in Findings."
            }
            if let cropped = value.normalizedCroppedEdge {
                return "This scan may be clipped on the \(cropped) edge. Saved centering can combine linked scans. Check the original borders in Findings."
            }
            if let inferred = value.normalizedInferredEdge {
                if value.observedBorders == true {
                    return "The \(inferred) border was estimated from the design. The ratio is provisional. Inspect the paper edge in Findings."
                }
                return "A border on this scan was estimated from the design, so border guides are hidden. Inspect the paper edge in Findings."
            }
        }
        return "This scan cannot verify the saved centering. Check the original borders in Findings."
    }
}

extension Card {
    private struct BackingCutFlag: Decodable {
        let cut: Bool?
    }

    private var hasBackingCut: Bool {
        [frontBacking, backBacking].compactMap { $0 }.contains { raw in
            guard !raw.isEmpty,
                  let decoded = try? JSONDecoder().decode(BackingCutFlag.self, from: Data(raw.utf8)) else {
                return false
            }
            return decoded.cut == true
        }
    }

    private var unheldFaces: Bool {
        !aiGradingPaused && !incompleteScanPair && !frontFile.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
            && gradeReview?.action != "measure"
            && gradeReview?.edgeStatus != "sensitive" && gradeReview?.edgeStatus != "incomplete"
            && centeringInferred?.isEmpty != false && centeringCropped?.isEmpty != false
    }

    /// A supplied row or review needs both counts. A missing or malformed
    /// count must not be rescued by a contradictory second source.
    public var hasCompleteFaces: Bool {
        guard unheldFaces else { return false }
        let row = !cornersSeen.isEmpty || !backCornersSeen.isEmpty
        let review = gradeReview != nil
        return (row || review)
            && (!row || (cornersSeen == "4" && backCornersSeen == "4"))
            && (!review || (gradeReview?.frontCorners == 4 && gradeReview?.backCorners == 4))
    }

    public var currentCentering: CenteringReadout? {
        hasCompleteFaces ? CenteringReadout(self) : nil
    }

    /// Only approved, complete-face centering can project an overlay onto the front scan.
    public func checkedOverlay(_ value: CardInspectGeometry?) -> CardInspectGeometry? {
        currentCentering?.checkedOverlay(value)
    }

    /// Held linked or clipped cards still need `/inspect` to explain why guides are paused
    /// without re-enabling paused grading or projecting stale/unapproved ratios.
    public func canInspectFrontOverlay(hasLinkedScans: Bool = false) -> Bool {
        guard !frontFile.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return false }
        if currentCentering != nil { return true }
        guard !isProtected, !hasCutFlag, !hasPositionConflict, !hasGradingConflict,
              !pendingMatch, !incompleteScanPair,
              gradeReview?.action != "verify", gradeReview?.action != "measure",
              measurementHold?.isEmpty != false,
              backingConflicts?.isEmpty != false,
              centeringConflict?.isEmpty != false else {
            return false
        }
        let hasLinkedEvidence = hasLinkedScans || duplicate == "rescan" || hasMergedCornerSites || hasUnverifiedCornerSites
        let hasBorderHold = centeringCropped?.isEmpty == false || centeringInferred?.isEmpty == false
            || gradeReview?.edgeStatus == "sensitive" || gradeReview?.edgeStatus == "incomplete"
            || note.localizedCaseInsensitiveContains("cut off") || hasBackingCut
        let hasHeldCentering = (!centeringLeftRight.isEmpty || !centeringTopBottom.isEmpty) && aiGradingPaused
        return hasLinkedEvidence || hasBorderHold || hasHeldCentering
    }

    /// Invalidates cached `/inspect` responses when the card, scan images, or border/hold state changes.
    public func inspectOverlayKey(hasLinkedScans: Bool = false) -> [String] {
        [
            cardId,
            captureID ?? "",
            imageRevision ?? "",
            frontFile,
            backFile,
            currentCentering?.label ?? "",
            canInspectFrontOverlay(hasLinkedScans: hasLinkedScans) ? "inspect" : "skip",
            hasLinkedScans ? "linked" : "",
            note,
            centeringCropped ?? "",
            centeringInferred ?? "",
            mergedCornerSites ?? "",
            unverifiedCornerSites ?? "",
            frontBacking ?? "",
            backBacking ?? "",
            gradeReview?.action ?? "",
            gradeReview?.edgeStatus ?? "",
            gradeReview?.aiPaused.map(String.init) ?? "",
        ]
    }

    /// Reachable explanation for why front centering guides are hidden, including real linked
    /// clipped pairs where `ai_paused` withholds `currentCentering`.
    public func overlayNotice(for value: CardInspectGeometry?, hasLinkedScans: Bool = false) -> String? {
        if let centering = currentCentering {
            guard let value else { return nil }
            return centering.overlayNotice(value)
        }
        guard canInspectFrontOverlay(hasLinkedScans: hasLinkedScans) else { return nil }
        let isLinked = hasLinkedScans || duplicate == "rescan" || hasMergedCornerSites
        let pause = isLinked
            ? "Centering guides are paused while you review linked scans."
            : "Centering guides are paused."
        let next = "Check the paper edges in Findings."
        if let value {
            guard value.hasValidMeasurements else {
                return "This scan cannot verify the borders. \(pause) \(next)"
            }
            if value.uncertainEdge == true {
                return "Could not determine which edge entered the scanner first. \(pause) \(next)"
            }
            if let cropped = value.normalizedCroppedEdge {
                return "This scan may be clipped on the \(cropped) edge. \(pause) \(next)"
            }
            if let inferred = value.normalizedInferredEdge {
                let border = value.observedBorders == true ? "The \(inferred) border" : "A border"
                return "\(border) was estimated from the design. The ratio is provisional. \(pause) \(next)"
            }
        }
        // A saved hold may apply to a different pass. Never assign its edge to the current scan.
        if isLinked { return "\(pause) \(next)" }
        if hasUnverifiedCornerSites {
            return "Some corners could not be verified. \(pause) \(next)"
        }
        if centeringInferred?.isEmpty == false {
            return "The saved ratio uses an estimated border. \(pause) \(next)"
        }
        if centeringCropped?.isEmpty == false {
            return "A saved border may be clipped. \(pause) \(next)"
        }
        return "\(pause) \(next)"
    }

    /// Preserve the earlier saved-copy label for old unheld photos without counts.
    /// Those historical values may never drive gauges, comparison or ranking.
    public var savedMatchCentering: String? {
        if let currentCentering { return currentCentering.label }
        guard unheldFaces, cornersSeen.isEmpty, backCornersSeen.isEmpty,
              gradeReview == nil, backingSites?.isEmpty != false else { return nil }
        return CenteringReadout(self)?.label
    }
}

/// Each pick, drop or path edit gets a new declaration, even at a previously used path.
/// Keep the library and rescan intent pinned through edits in this window.
public struct FolderSelection: Identifiable, Sendable {
    public let id = UUID()
    public let path: String
    public var draft: CaptureDraft
    public var handling: ImageHandling?

    public init(path: String, draft: CaptureDraft) {
        self.path = path
        self.draft = draft
    }

    public func approved(protectedFolder: Bool) -> CaptureDraft? {
        guard !path.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty,
              let handling, handling.protects == protectedFolder else { return nil }
        return handling.applying(to: draft)
    }
}

/// Each capture keeps its identity through the asynchronous camera and Photos
/// callbacks. A delayed replacement must never land on a different card.
public struct PhotoSelection: Sendable {
    public struct Pair: Identifiable, Sendable {
        public let id: UUID
        public fileprivate(set) var card: CapturedCard
    }

    public var handling: ImageHandling?
    public private(set) var pairs: [Pair] = [] {
        didSet { handling = nil }
    }
    public var cards: [CapturedCard] { pairs.map(\.card) }
    public var missingBacks: Int { pairs.filter { $0.card.back == nil }.count }
    public var hasBacks: Bool { pairs.contains { $0.card.back != nil } }

    public init() {}

    public func approved(for draft: CaptureDraft) -> CaptureDraft? {
        guard !pairs.isEmpty, draft.target == nil || pairs.count == 1,
              draft.target?.step == nil || missingBacks == 0 else { return nil }
        return handling?.applying(to: draft)
    }

    /// Document scanner pages alternate by position. Library picks are always fronts.
    public mutating func append(_ pages: [Data], frontsOnly: Bool) {
        let step = frontsOnly ? 1 : 2
        for i in stride(from: 0, to: pages.count, by: step) {
            let back = !frontsOnly && i + 1 < pages.count ? pages[i + 1] : nil
            pairs.append(Pair(id: UUID(), card: CapturedCard(front: pages[i], back: back)))
        }
    }

    @discardableResult
    public mutating func accept(_ data: Data, side: RepairSide, id: UUID, new: Bool = false) -> Bool {
        if new {
            guard side == .front, !pairs.contains(where: { $0.id == id }) else { return false }
            pairs.append(Pair(id: id, card: CapturedCard(front: data)))
        } else if let i = pairs.firstIndex(where: { $0.id == id }) {
            switch side {
            case .front: pairs[i].card.front = data
            case .back: pairs[i].card.back = data
            }
        } else {
            return false
        }
        return true
    }

    public mutating func swapFaces(_ id: UUID) {
        guard let i = pairs.firstIndex(where: { $0.id == id }), let back = pairs[i].card.back else { return }
        pairs[i].card.back = pairs[i].card.front
        pairs[i].card.front = back
    }

    public mutating func removeBack(_ id: UUID) {
        guard let i = pairs.firstIndex(where: { $0.id == id }) else { return }
        pairs[i].card.back = nil
    }

    public mutating func remove(_ id: UUID) { pairs.removeAll { $0.id == id } }
}
