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
    var inferredEdge: String?
    public var method: String
    public var confidence: Double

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
        case inferredEdge = "inferred_edge"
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
        self.method = method
        self.confidence = confidence
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        let lr = c.decodeFlexibleDouble(.leftRatio), tb = c.decodeFlexibleDouble(.topRatio)
        var valid = true
        func pixels(_ key: CodingKeys) -> Int {
            guard let value = c.decodeFlexibleDouble(key), let n = Int(exactly: value) else {
                valid = false
                return 0
            }
            return n
        }
        width = pixels(.width)
        height = pixels(.height)
        left = pixels(.left)
        right = pixels(.right)
        top = pixels(.top)
        bottom = pixels(.bottom)
        inferredEdge = try? c.decode(String.self, forKey: .inferredEdge)
        measured = c.decodeFlexibleBool(.measured, default: false) && valid
            && lr?.isFinite == true && tb?.isFinite == true && (!c.contains(.inferredEdge) || inferredEdge != nil)
        leftRatio = lr ?? 0
        topRatio = tb ?? 0
        method = c.decodeFlexibleString(.method)
        confidence = c.decodeFlexibleDouble(.confidence) ?? 1.0
    }
}
