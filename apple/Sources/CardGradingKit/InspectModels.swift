import Foundation

// MARK: - AI Grade & Price Ladder Models

/// What sending a card in for grading comes to by the AI grader's likelihoods, as the server works it out (dollars).
public struct AIGradeValue: Codable, Sendable, Equatable {
    /// What the graded card sells for on average over the grades it may get.
    public var expectedValue: Double
    /// That, less the fee and what the card sells for as it is.
    public var expectedNet: Double
    public var rawValue: Double
    public var fee: Double
    /// How likely a grade is in which grading pays (0 to 1).
    public var pProfitable: Double
    public var p8Plus: Double
    public var p9Plus: Double
    /// How much of the likelihood falls on grades that there is a price for.
    public var pCovered: Double
    public var fullyQuoted: Bool?
    /// The model average includes outcomes above the measured ceiling.
    public var aboveLimit = false

    /// A rounded coverage value alone cannot overrule an explicitly unpriced outcome.
    public var profitChance: Double? {
        !aboveLimit && fullyQuoted != false && pCovered == 1 && (0...1).contains(pProfitable) ? pProfitable : nil
    }

    enum CodingKeys: String, CodingKey {
        case fee
        case expectedValue = "expected_value"
        case expectedNet = "expected_net"
        case rawValue = "raw_value"
        case pProfitable = "p_profitable"
        case p8Plus = "p_8_plus"
        case p9Plus = "p_9_plus"
        case pCovered = "p_covered"
        case fullyQuoted = "fully_quoted"
        case aboveLimit = "above_limit"
    }

    public init(
        expectedValue: Double = 0,
        expectedNet: Double = 0,
        rawValue: Double = 0,
        fee: Double = 0,
        pProfitable: Double = 0,
        p8Plus: Double = 0,
        p9Plus: Double = 0,
        pCovered: Double = 0
    ) {
        self.expectedValue = expectedValue
        self.expectedNet = expectedNet
        self.rawValue = rawValue
        self.fee = fee
        self.pProfitable = pProfitable
        self.p8Plus = p8Plus
        self.p9Plus = p9Plus
        self.pCovered = pCovered
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        expectedValue = c.decodeFlexibleDouble(.expectedValue) ?? 0
        expectedNet = c.decodeFlexibleDouble(.expectedNet) ?? 0
        rawValue = c.decodeFlexibleDouble(.rawValue) ?? 0
        fee = c.decodeFlexibleDouble(.fee) ?? 0
        pProfitable = c.decodeFlexibleDouble(.pProfitable) ?? 0
        p8Plus = c.decodeFlexibleDouble(.p8Plus) ?? 0
        p9Plus = c.decodeFlexibleDouble(.p9Plus) ?? 0
        pCovered = c.decodeFlexibleDouble(.pCovered) ?? 0
        fullyQuoted = c.contains(.fullyQuoted) ? ((try? c.decode(Bool.self, forKey: .fullyQuoted)) ?? false) : nil
        aboveLimit = try c.decodeIfPresent(Bool.self, forKey: .aboveLimit) ?? false
        if [CodingKeys.expectedValue, .expectedNet, .rawValue, .fee].contains(where: { c.decodeFlexibleDouble($0) == nil }) {
            fullyQuoted = false
        }
    }
}

/// One row of a card's price ladder, in the order the server sends them.
public struct LadderRow: Codable, Sendable, Equatable, Identifiable {
    /// "raw", or a PSA grade from "6" to "10".
    public var grade: String
    public var price: String
    /// What the grade earns after the fee; "" for the raw row or when there is no price.
    public var net: String
    /// "judged" for the grade the card is judged by, "long" for one grade higher, else "".
    public var mark: String
    /// The scans rule this grade out.
    public var ruledOut: Bool

    public var id: String { grade }
    public var isRaw: Bool { grade.lowercased() == "raw" }
    public var isJudged: Bool { mark == "judged" }
    public var isLong: Bool { mark == "long" }
    public var label: String { isRaw ? "Raw" : "PSA \(grade)" }

    enum CodingKeys: String, CodingKey {
        case grade, price, net, mark
        case ruledOut = "ruled_out"
    }

    public init(grade: String, price: String = "", net: String = "", mark: String = "", ruledOut: Bool = false) {
        self.grade = grade
        self.price = price
        self.net = net
        self.mark = mark
        self.ruledOut = ruledOut
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        grade = c.decodeFlexibleString(.grade)
        price = c.decodeFlexibleString(.price)
        net = c.decodeFlexibleString(.net)
        mark = c.decodeFlexibleString(.mark)
        ruledOut = c.decodeFlexibleBool(.ruledOut, default: false)
    }
}

// MARK: - Triage & Inspection Geometry Models

public enum TriageStatus: String, CaseIterable, Identifiable, Sendable {
    case none = ""
    case evaluate = "evaluate"
    case submit = "submit"
    case pass = "pass"

    public var id: String { rawValue }

    public var label: String {
        switch self {
        case .none: "None"
        case .evaluate: "Evaluate"
        case .submit: "PSA Submit"
        case .pass: "Pass"
        }
    }

    public var shortLabel: String {
        switch self {
        case .none: "None"
        case .evaluate: "Evaluate"
        case .submit: "Submit"
        case .pass: "Pass"
        }
    }

    public var systemImage: String {
        switch self {
        case .none: "circle.dashed"
        case .evaluate: "magnifyingglass"
        case .submit: "checkmark.seal.fill"
        case .pass: "xmark.circle"
        }
    }
}

public enum CornerPosition: String, CaseIterable, Identifiable, Sendable {
    case tl
    case tr
    case bl
    case br

    public var id: String { rawValue }

    public var opposite: CornerPosition {
        switch self {
        case .tl: .br
        case .tr: .bl
        case .bl: .tr
        case .br: .tl
        }
    }

    public var label: String {
        switch self {
        case .tl: "Top Left"
        case .tr: "Top Right"
        case .bl: "Bottom Left"
        case .br: "Bottom Right"
        }
    }

    public var shortLabel: String {
        switch self {
        case .tl: "TL"
        case .tr: "TR"
        case .bl: "BL"
        case .br: "BR"
        }
    }
}

public struct CardInspectGeometry: Codable, Sendable, Equatable {
    public var measured: Bool
    public var width: Int
    public var height: Int
    public var left: Int
    public var right: Int
    public var top: Int
    public var bottom: Int
    public var leftRatio: Double
    public var topRatio: Double
    public var observedBorders: Bool?
    public var leftRight: String?
    public var topBottom: String?
    public var framed: Bool?
    public var feedEdge: String?
    public var uncertainEdge: Bool?
    public var inferredEdge: String?
    public var croppedEdge: String?
    private var alignment: Alignment?
    public var method: String
    public var confidence: Double

    static let borderEdges: Set<String> = ["left", "right", "top", "bottom"]

    public static func canonicalSplit(_ text: String?) -> (Int, Int)? {
        guard let text, !text.isEmpty else { return nil }
        let parts = text.split(separator: "/", omittingEmptySubsequences: false)
        guard parts.count == 2 else { return nil }
        let aStr = parts[0], bStr = parts[1]
        guard !aStr.isEmpty, !bStr.isEmpty,
              aStr.allSatisfy({ $0 >= "0" && $0 <= "9" }),
              bStr.allSatisfy({ $0 >= "0" && $0 <= "9" }),
              let a = Int(aStr), let b = Int(bStr),
              String(a) == aStr, String(b) == bStr,
              (0...100).contains(a), (0...100).contains(b), a + b == 100 else {
            return nil
        }
        return (a, b)
    }

    public var displayLeftRight: String {
        if let split = Self.canonicalSplit(leftRight) {
            return "\(split.0)/\(split.1)"
        }
        guard leftRatio.isFinite, (0...100).contains(leftRatio) else { return "" }
        let first = Int(leftRatio.rounded(.toNearestOrEven))
        return "\(first)/\(100 - first)"
    }

    public var displayTopBottom: String {
        if let split = Self.canonicalSplit(topBottom) {
            return "\(split.0)/\(split.1)"
        }
        guard topRatio.isFinite, (0...100).contains(topRatio) else { return "" }
        let first = Int(topRatio.rounded(.toNearestOrEven))
        return "\(first)/\(100 - first)"
    }

    var normalizedInferredEdge: String? {
        inferredEdge.flatMap { $0.isEmpty ? nil : $0 }
    }

    var normalizedCroppedEdge: String? {
        croppedEdge.flatMap { $0.isEmpty ? nil : $0 }
    }

    var normalizedFeedEdge: String? {
        feedEdge.flatMap { $0.isEmpty ? nil : $0 }
    }

    /// Legacy servers filled an inferred edge with a design-estimated border width.
    /// Never project fabricated border widths onto the scan.
    public var hasFabricatedBorders: Bool {
        observedBorders != true && normalizedInferredEdge != nil
    }

    var hasValidData: Bool {
        guard width > 0, height > 0,
              left >= 0, right >= 0, top >= 0, bottom >= 0,
              left > 0 || right > 0, top > 0 || bottom > 0,
              paperWidth > right, paperHeight > bottom,
              paperWidth - right > left, paperHeight - bottom > top,
              leftRatio.isFinite, topRatio.isFinite,
              (0...100).contains(leftRatio), (0...100).contains(topRatio),
              observedBorders != false else {
            return false
        }
        for edge in [normalizedInferredEdge, normalizedCroppedEdge, normalizedFeedEdge].compactMap({ $0 }) {
            guard Self.borderEdges.contains(edge) else { return false }
        }
        if normalizedInferredEdge != nil && normalizedCroppedEdge != nil { return false }
        if uncertainEdge == true && (normalizedFeedEdge != nil || normalizedInferredEdge != nil || normalizedCroppedEdge != nil) {
            return false
        }
        if let feed = normalizedFeedEdge {
            if let inferred = normalizedInferredEdge, inferred != feed { return false }
            if let cropped = normalizedCroppedEdge, cropped != feed { return false }
        }
        let hasSplit = leftRight != nil || topBottom != nil
        if observedBorders == true || hasSplit {
            guard let lSplit = Self.canonicalSplit(leftRight),
                  let tSplit = Self.canonicalSplit(topBottom),
                  abs(leftRatio - Double(lSplit.0)) <= 0.5,
                  abs(topRatio - Double(tSplit.0)) <= 0.5 else {
                return false
            }
            if observedBorders == true {
                if let inferred = normalizedInferredEdge {
                    guard framed == true, normalizedFeedEdge == inferred else { return false }
                }
                if let cropped = normalizedCroppedEdge {
                    guard framed != true, normalizedFeedEdge == cropped else { return false }
                }
                if normalizedFeedEdge != nil && normalizedInferredEdge == nil && normalizedCroppedEdge == nil {
                    guard framed == true else { return false }
                }
                if framed != true {
                    let exactLeft = 100.0 * Double(left) / Double(left + right)
                    let exactTop = 100.0 * Double(top) / Double(top + bottom)
                    guard abs((leftRatio * 10).rounded() - leftRatio * 10) < 1e-6,
                          abs((topRatio * 10).rounded() - topRatio * 10) < 1e-6,
                          abs(leftRatio - exactLeft) <= 0.050001,
                          abs(topRatio - exactTop) <= 0.050001,
                          Int(exactLeft.rounded(.toNearestOrEven)) == lSplit.0,
                          Int(exactTop.rounded(.toNearestOrEven)) == tSplit.0 else {
                        return false
                    }
                } else {
                    guard abs((leftRatio * 10).rounded() - leftRatio * 10) < 1e-6,
                          abs((topRatio * 10).rounded() - topRatio * 10) < 1e-6 else {
                        return false
                    }
                }
            }
        }
        return true
    }

    var hasValidMeasurements: Bool {
        measured && hasValidData
    }

    /// Only verified, unclipped, uninferred, unambiguous borders may be projected as approved guides.
    /// An intact framed card may carry a resolved feed edge without any clipping or inference.
    public var canProjectGuides: Bool {
        hasValidMeasurements
            && !hasFabricatedBorders
            && normalizedInferredEdge == nil
            && normalizedCroppedEdge == nil
            && uncertainEdge != true
            && (normalizedFeedEdge == nil || framed == true)
    }

    public var methodDisplayLabel: String? {
        switch method.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() {
        case "universal_frame": return "Universal Frame"
        case "reference_aligned": return "Reference Aligned"
        case "classic": return "Classic Border"
        case "": return nil
        default: return method.replacingOccurrences(of: "_", with: " ").capitalized
        }
    }

    enum CodingKeys: String, CodingKey {
        case measured, width, height, left, right, top, bottom, method, confidence
        case leftRatio = "left_ratio"
        case topRatio = "top_ratio"
        case observedBorders = "observed_borders"
        case leftRight = "left_right"
        case topBottom = "top_bottom"
        case framed
        case feedEdge = "feed_edge"
        case uncertainEdge = "uncertain_edge"
        case inferredEdge = "inferred_edge"
        case croppedEdge = "cropped_edge"
        case alignment
    }

    /// Border widths refer to the straightened paper. The preview shows the original pixels.
    private struct Alignment: Codable, Sendable, Equatable {
        let width, height: Int
        let matrix: [Double]

        func source(_ x: Double, _ y: Double) -> CGPoint {
            CGPoint(x: matrix[0] * x + matrix[2] * y + matrix[4],
                    y: matrix[1] * x + matrix[3] * y + matrix[5])
        }

        func valid(forWidth w: Int, height h: Int) -> Bool {
            guard w > 0, h > 0, width > 0, height > 0, matrix.count == 6, matrix.allSatisfy(\.isFinite),
                  abs(matrix[0] - matrix[3]) < 1e-6, abs(matrix[1] + matrix[2]) < 1e-6,
                  abs(hypot(matrix[0], matrix[1]) - 1) < 1e-6 else { return false }
            // Only rotations/translations of a recorded paper rectangle are supported.
            // At most one source pixel of rounding at the outside boundary.
            for x in [0.0, Double(width)] {
                for y in [0.0, Double(height)] {
                    let pt = source(x, y)
                    guard pt.x >= -1, pt.x <= CGFloat(w) + 1, pt.y >= -1, pt.y <= CGFloat(h) + 1 else { return false }
                }
            }
            return true
        }
    }

    public var paperWidth: Int { alignment?.width ?? width }
    public var paperHeight: Int { alignment?.height ?? height }

    public func sourcePoint(x: Int, y: Int) -> CGPoint {
        alignment?.source(Double(x), Double(y)) ?? CGPoint(x: x, y: y)
    }

    private enum GuardKeys: String, CodingKey {
        case protection, miscut
        case printFrame = "print_frame"
    }

    private struct PrintFrameGuard: Decodable {
        var conflict: Bool?

        enum CodingKeys: String, CodingKey { case conflict }

        init(from decoder: Decoder) throws {
            let c = try decoder.container(keyedBy: CodingKeys.self)
            if c.contains(.conflict) {
                conflict = try c.decode(Bool.self, forKey: .conflict)
            }
        }
    }

    public init(
        measured: Bool = false,
        width: Int = 0,
        height: Int = 0,
        left: Int = 0,
        right: Int = 0,
        top: Int = 0,
        bottom: Int = 0,
        leftRatio: Double = 0,
        topRatio: Double = 0,
        observedBorders: Bool? = nil,
        leftRight: String? = nil,
        topBottom: String? = nil,
        framed: Bool? = nil,
        feedEdge: String? = nil,
        uncertainEdge: Bool? = nil,
        inferredEdge: String? = nil,
        croppedEdge: String? = nil,
        method: String = "",
        confidence: Double = 1.0
    ) {
        self.measured = measured
        self.width = width
        self.height = height
        self.left = left
        self.right = right
        self.top = top
        self.bottom = bottom
        self.leftRatio = leftRatio
        self.topRatio = topRatio
        self.observedBorders = observedBorders
        self.leftRight = leftRight
        self.topBottom = topBottom
        self.framed = framed
        self.feedEdge = feedEdge
        self.uncertainEdge = uncertainEdge
        self.inferredEdge = inferredEdge
        self.croppedEdge = croppedEdge
        self.method = method
        self.confidence = confidence
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        let g = try decoder.container(keyedBy: GuardKeys.self)
        let lr = c.decodeFlexibleDouble(.leftRatio), tb = c.decodeFlexibleDouble(.topRatio)
        var valid = true
        func pixels(_ key: CodingKeys) -> Int {
            guard let value = c.decodeFlexibleDouble(key), let n = Int(exactly: value) else {
                valid = false
                return 0
            }
            return n
        }
        func strictBool(_ key: CodingKeys) -> Bool? {
            guard c.contains(key) else { return nil }
            if let flag = try? c.decode(Bool.self, forKey: key) { return flag }
            valid = false
            return nil
        }
        func strictString(_ key: CodingKeys) -> String? {
            guard c.contains(key) else { return nil }
            if let text = try? c.decode(String.self, forKey: key) { return text }
            valid = false
            return nil
        }
        width = pixels(.width)
        height = pixels(.height)
        left = pixels(.left)
        right = pixels(.right)
        top = pixels(.top)
        bottom = pixels(.bottom)
        observedBorders = strictBool(.observedBorders)
        leftRight = strictString(.leftRight)
        topBottom = strictString(.topBottom)
        framed = strictBool(.framed)
        feedEdge = strictString(.feedEdge)
        uncertainEdge = strictBool(.uncertainEdge)
        inferredEdge = strictString(.inferredEdge)
        croppedEdge = strictString(.croppedEdge)
        if c.contains(.alignment) {
            if let map = try? c.decode(Alignment.self, forKey: .alignment),
               map.valid(forWidth: width, height: height) {
                alignment = map
            } else {
                valid = false
            }
        }
        let disputedFrame: Bool = if g.contains(.printFrame) {
            if let frame = try? g.decode(PrintFrameGuard.self, forKey: .printFrame) {
                frame.conflict == true
            } else {
                true
            }
        } else {
            false
        }
        let blocked = disputedFrame
            || (g.contains(.protection) && (try? g.decode(String.self, forKey: .protection)) != "")
            || (g.contains(.miscut) && (try? g.decode(String.self, forKey: .miscut)) != "")
        let rawMeasured = (try? c.decode(Bool.self, forKey: .measured)) ?? false
        leftRatio = lr ?? 0
        topRatio = tb ?? 0
        method = c.decodeFlexibleString(.method)
        confidence = c.decodeFlexibleDouble(.confidence) ?? 1.0
        measured = false
        measured = rawMeasured && valid && !blocked
            && lr?.isFinite == true && tb?.isFinite == true
            && hasValidData
    }
}
