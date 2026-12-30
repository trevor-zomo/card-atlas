import Foundation

/// A scan limit, a prediction and a collector's grade are different kinds of evidence.
public struct CardReviewSummary: Codable, Sendable, Equatable {
    public enum Source: String, Codable, Sendable {
        case owner, ai, scan, none
        public var title: String {
            switch self {
            case .owner: "Your grade"
            case .ai: "AI estimate"
            case .scan: "Scan limit"
            case .none: "No grade yet"
            }
        }
    }
    public struct Interval: Codable, Sendable, Equatable {
        public let low: Int
        public let high: Int
        public let share: Double

        public var label: String {
            let range = low == high ? "Grade \(low)" : "Grades \(low)–\(high)"
            return "\(range) · \(CardLogic.probabilityLabel(share)) of model probability"
        }
    }

    /// All amounts are in cents. A missing quote has no proceeds or gain.
    /// A nil grade allows a raw break-even calculation without pricing a scan limit.
    public struct Comparison: Codable, Sendable, Equatable {
        public let grade, raw, price, net, gain, breakEven: Int?
        public let fee: Int
        public let aboveLimit: Bool

        enum CodingKeys: String, CodingKey {
            case grade, raw, price, net, gain, fee
            case breakEven = "break_even", aboveLimit = "above_limit"
        }
    }

    public var comparison: Comparison?
    public let source: Source
    public let grade: Int?
    public var interval: Interval?
    public let recommendation: String
    public let reason: String
}

/// Derived from saved measurements on the server. The client only chooses where to open each image.
public struct GradeExplanation: Codable, Sendable, Equatable {
    public struct Factor: Codable, Sendable, Equatable, Identifiable {
        public let name: String
        public let limit: Int?
        public let binding: Bool
        public let detail: String
        public let area: String
        public let side: String

        public var id: String { name }
        public var category: FindingCategory { FindingCategory(rawValue: area) ?? .all }
    }

    public let basis: String
    public let support: String
    public let outlook: String
    public let factors: [Factor]
}

public enum GradeAction: Sendable {
    case verify, measure, rescan, inspect
}

/// Saved locations use the first scan's axes. A new observation in the inspector
/// uses the open scan's axes. Neither supplies a point on an uncropped original.
public struct RimReview: Sendable, Equatable {
    public let saved: [String]
    public let current: [String]

    public var isEmpty: Bool { saved.isEmpty && current.isEmpty }
    public var sides: [String] {
        ["front", "back"].filter { side in (saved + current).contains { $0.hasPrefix(side + " ") } }
    }

    public init(card: Card, report: ScanEvidence? = nil) {
        var seen = Set<String>()
        func locations(_ fields: String?...) -> [String] {
            fields.compactMap { $0 }.flatMap { $0.split(separator: "|") }
                .map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
                .filter { !$0.isEmpty && seen.insert($0).inserted }
        }
        saved = locations(card.edgeReview, card.cornerTipReview)
        current = locations(report?.edgeReview, report?.cornerTipReview)
    }
}

/// Two displayed scans, in the first scan's axes. Keep their sites separate from
/// the saved assessment, which can draw on additional linked scans.
public struct PairCorners: Sendable, Equatable {
    public struct Face: Sendable, Equatable {
        public let target, scan, backed, review: Set<CornerPosition>
        public var measured: Set<CornerPosition> { target.union(scan) }
    }
    public let front, back: Face
    public var measured: Int { front.measured.count + back.measured.count }
    public var backed: Int { front.backed.count + back.backed.count }
    public var review: Int { front.review.count + back.review.count }
}

extension CopyReview {
    public var canCompareCorners: Bool {
        !libraryKey.isEmpty && scan.duplicate == "rescan" && scan.sameAs == earlier.id &&
            scan.specimenID == earlier.specimenID && !CardLogic.isRescan(earlier) &&
            earlier.canCompareBacking && scan.canCompareBacking
    }
}

struct CornerSources: Decodable, Sendable {
    struct Page: Decodable, Sendable {
        let measured, backed, review: [String]
        let extraRows: Int
        let digest: String
        enum CodingKeys: String, CodingKey {
            case measured, backed, review, extraRows = "extra_rows", digest = "image_sha256"
        }

        func sites(turned: Bool) -> (measured: Set<CornerPosition>, backed: Set<CornerPosition>, review: Set<CornerPosition>)? {
            func aligned(_ codes: [String]) -> Set<CornerPosition> {
                Set(codes.compactMap(CornerPosition.init(rawValue:)).map { turned ? $0.opposite : $0 })
            }
            let seen = aligned(measured), supported = aligned(backed), held = aligned(review)
            guard digest.utf8.count == 64, digest.allSatisfy({ $0.isASCII && $0.isHexDigit && !$0.isUppercase }),
                  seen.count == measured.count, supported.count == backed.count, held.count == review.count,
                  supported.isDisjoint(with: held), supported.union(held).isSubset(of: seen),
                  extraRows >= 0, held.isEmpty || extraRows > 0 else { return nil }
            return (seen, supported, held)
        }
    }
    let version: Int
    let target, scan: [String: Page]

    func aligned(halfTurn: Set<String>) -> PairCorners? {
        func face(_ side: String) -> PairCorners.Face? {
            guard let a = target[side]?.sites(turned: false),
                  let b = scan[side]?.sites(turned: halfTurn.contains(side)) else { return nil }
            let backed = a.backed.union(b.backed)
            return .init(target: a.measured, scan: b.measured, backed: backed,
                         review: a.review.union(b.review).subtracting(backed))
        }
        guard version == 1, target.count == 2, scan.count == 2,
              Set(target.values.map(\.digest) + scan.values.map(\.digest)).count == 4,
              let front = face("front"), let back = face("back") else { return nil }
        return PairCorners(front: front, back: back)
    }
}

/// Saved measurements belong to the physical copy. A paired JPEG belongs to just one pass.
public struct BackingInspection: Equatable, Sendable {
    public struct Original: Equatable, Sendable, Identifiable {
        public let scanID, side: String
        public let extra: Int
        public var id: String { "original/\(scanID)/\(side)" }
    }

    private struct Page: Decodable {
        let paired: Bool
        let dpi, extra: Int
        let issue: String?
    }

    public let primary: String
    public let scanIDs: [String]
    public var passes: Int { scanIDs.count }
    public let supported: Int
    public let held: [String]
    public let originals: [Original]

    public init?(_ card: Card, in cards: [Card]) {
        guard let supported = card.measuredBackingCount, let raw = card.backingReview,
              !raw.isEmpty, raw != "none", card.canInspectBacking else { return nil }
        let held = raw.components(separatedBy: "|")
        guard supported + held.count == 8 else { return nil }
        let scans = cards.filter { $0.firstScanID == card.firstScanID }
        guard scans.count > 1, scans.contains(card),
              scans.contains(where: { $0.id == card.firstScanID && $0.duplicate != "rescan" }),
              scans.allSatisfy({ $0.canInspectBacking && $0.backingReview == raw &&
                  $0.backingSites == card.backingSites && $0.cardCode == card.cardCode &&
                  $0.specimenID == card.specimenID }) else { return nil }
        primary = card.firstScanID
        scanIDs = scans.map(\.id)
        self.supported = supported
        self.held = held
        var pages = [Original]()
        for side in ["front", "back"] where held.contains(where: { $0.hasPrefix(side + " ") }) {
            for scan in scans {
                let original = side == "front" ? scan.frontOriginal : scan.backOriginal
                guard !original.isEmpty, let json = side == "front" ? scan.frontBacking : scan.backBacking,
                      let page = try? JSONDecoder().decode(Page.self, from: Data(json.utf8)),
                      page.paired, page.issue?.isEmpty != false, page.extra > 0,
                      [300, 600].contains(page.dpi), String(page.dpi) == scan.dpi else { continue }
                pages.append(Original(scanID: scan.id, side: side, extra: page.extra))
            }
        }
        originals = pages
    }
}

public extension Card {
    internal var canCompareBacking: Bool {
        !automaticGradingPaused && !hasGradingConflict && !hasSharedImage && !pendingMatch && !incompleteScanPair &&
            status == "ok" && sides == "checked" && rescanBlocked?.isEmpty != false && !disputedEvidence &&
            measuredBackingCount != nil && gradeReview?.action != "verify"
    }

    internal var canInspectBacking: Bool {
        canCompareBacking && gradeReview?.action == "inspect" && gradeReview?.aiPaused == true &&
            gradeReview?.frontCorners == 4 && gradeReview?.backCorners == 4 &&
            cornersSeen == "4" && backCornersSeen == "4"
    }

    func hasLinkedScans(in cards: [Card]) -> Bool {
        duplicate == "rescan" || cards.contains { $0.duplicate == "rescan" && $0.sameAs == id }
    }

    /// A possible duplicate can have a sameAs value but still be a different physical card.
    var firstScanID: String { duplicate == "rescan" && !sameAs.isEmpty ? sameAs : cardId }

    /// A near-corner edge warning belongs to Edges, even though the text also names a corner.
    func rimSide(for category: FindingCategory) -> String? {
        let field = category == .edges ? edgeReview : category == .corners ? cornerTipReview : ""
        let sites = field.split(separator: "|")
        let sides = ["front", "back"].filter { side in sites.contains { $0.hasPrefix(side + " ") } }
        return sides.count == 1 ? sides[0] : nil
    }

    func hasImage(on side: String) -> Bool {
        if side == "front" { return !frontFile.isEmpty }
        if side == "back" { return !backFile.isEmpty }
        return !frontFile.isEmpty || !backFile.isEmpty
    }

    func originals(for side: String, in cards: [Card]) -> [Card] {
        cards.filter { scan in
            scan.firstScanID == firstScanID && !scan.isProtected && !scan.hasSharedImage && scan.gradeReview?.action != "verify" &&
                (side == "front" && !scan.frontOriginal.isEmpty || side == "back" && !scan.backOriginal.isEmpty)
        }
    }

    /// Repair accepts originals only. A position decision can change counting,
    /// but cannot turn a pending or linked scan into the original.
    var canRepairScans: Bool {
        !hasPositionConflict && duplicate != "rescan" && secondLook != "yes" && secondLook != "review"
            && !CardLogic.isRescan(self)
    }

    /// The overview and expanded explanation should always agree on the next useful step.
    func gradeAction(expanded: Bool) -> GradeAction? {
        if hasGradingConflict || hasPositionConflict { return nil }
        let action = gradeReview?.action
        if hasSharedImage || action == "verify" { return canRepairScans ? .verify : nil }
        if isProtected { return nil }
        if hasCutFlag { return expanded ? .inspect : nil }
        if !frontFile.isEmpty && (action == "measure" || (action == nil && scanGrade.isEmpty && conditionNote.isEmpty)) {
            return .measure
        }
        if action == "rescan" || (expanded && action == "optional") {
            if !CardLogic.isRescan(self) && CardLogic.boxNameError(batch) == nil { return .rescan }
        }
        return expanded && (!frontFile.isEmpty || !backFile.isEmpty) ? .inspect : nil
    }

    /// Older snapshots can still show the original source. Never infer a probability or a price.
    var review: CardReviewSummary {
        review(sharedIssue: nil)
    }

    private static func isValidServerDate(_ text: String) -> Bool {
        guard text.range(of: #"\A[1-9][0-9]{3}-[0-9]{2}-[0-9]{2}\z"#, options: .regularExpression) != nil else {
            return false
        }
        let format = Date.ISO8601FormatStyle().year().month().day()
        guard let day = try? format.parse(text), format.format(day) == text else { return false }
        return true
    }

    /// Preserves a server-verified submitted or returned PSA record when no conflict or hold is active.
    private var verifiedPSARecordSummary: CardReviewSummary? {
        guard !hasGradingConflict,
              gradingConflict == "",
              let specimen = specimenID?.trimmingCharacters(in: .whitespacesAndNewlines), !specimen.isEmpty,
              let capture = captureID?.trimmingCharacters(in: .whitespacesAndNewlines), !capture.isEmpty,
              let summary = reviewSummary else { return nil }
        let front = frontFile.trimmingCharacters(in: .whitespacesAndNewlines)
        let back = backFile.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !front.isEmpty, !back.isEmpty, front != back else { return nil }

        let validRecord: Bool
        switch gradingStatus {
        case "returned":
            guard summary.recommendation.range(of: #"\APSA (?:10|[1-9]|[1-8]\.5)\z"#, options: .regularExpression) != nil,
                  let match = summary.reason.wholeMatch(of: #/Certificate ([0-9]{7,10})(?:, checked on ([1-9][0-9]{3}-[0-9]{2}-[0-9]{2}))?\./#)
            else { return nil }
            let cert = String(match.1)
            guard cert.contains(where: { $0 != "0" }) else { return nil }
            if let checked = match.2 {
                guard Self.isValidServerDate(String(checked)) else { return nil }
            }
            validRecord = true
        case "submitted":
            guard summary.recommendation == "At PSA",
                  let match = summary.reason.wholeMatch(of: #/Sent on ([1-9][0-9]{3}-[0-9]{2}-[0-9]{2})\. Record the returned grade in Card history\./#)
            else { return nil }
            guard Self.isValidServerDate(String(match.1)) else { return nil }
            validRecord = true
        default:
            validRecord = false
        }
        guard validRecord else { return nil }

        let owner = Int(ownGrade)
        let measurementsPaused = isProtected || hasCutFlag || aiGradingPaused || hasInvalidMeasurementState
        let model = measurementsPaused ? nil : Int(aiGrade)
        let limit = measurementsPaused ? nil : Int(scanGrade)
        let source: CardReviewSummary.Source = owner != nil ? .owner : model != nil ? .ai : limit != nil ? .scan : .none
        let grade = owner ?? model ?? limit
        var interval: CardReviewSummary.Interval?
        if source == .ai, let range = summary.interval,
           let share = modelShare({ range.low <= $0 && $0 <= range.high }) {
            interval = .init(low: range.low, high: range.high, share: share)
        }
        return CardReviewSummary(
            comparison: nil,
            source: source,
            grade: grade,
            interval: interval,
            recommendation: summary.recommendation,
            reason: summary.reason
        )
    }

    /// A related scan may supply a hold even when this card predates the shared-image fields.
    func review(
        sharedIssue: String?,
        positionIssue: String? = nil,
        verifyHold: Bool = false,
        gradingIssue: String? = nil
    ) -> CardReviewSummary {
        if let issue = positionIssue ?? self.positionIssue {
            return CardReviewSummary(source: .none, grade: nil, interval: nil,
                                     recommendation: "Grading paused", reason: issue)
        }
        if let issue = gradingIssue ?? self.gradingIssue {
            return CardReviewSummary(source: .none, grade: nil, interval: nil,
                                     recommendation: "Check PSA history", reason: issue)
        }
        let owner = Int(ownGrade)
        if sharedIssue != nil || hasSharedImage || verifyHold || gradeReview?.action == "verify" {
            let originalPair = pageDispute == true || sharedIssue?.contains("original image") == true
            let reason = sharedIssue ?? sharedImageNotice
                ?? (verifyHold && gradeReview?.action != "verify"
                    ? "Compare both images with the physical card before relying on these measurements."
                    : "Confirm that both images show this card.")
            return CardReviewSummary(source: .none, grade: nil, interval: nil,
                                     recommendation: originalPair ? "Check original pair" : "Check both faces",
                                     reason: reason)
        }
        if let verifiedPSA = verifiedPSARecordSummary {
            return verifiedPSA
        }
        if isProtected {
            return CardReviewSummary(source: owner == nil ? .none : .owner, grade: owner, interval: nil,
                                     recommendation: "Identification and prices",
                                     reason: "Use images of the loose card for automatic grading.")
        }
        if hasCutFlag {
            return CardReviewSummary(source: owner == nil ? .none : .owner, grade: owner, interval: nil,
                                     recommendation: miscut == "review" ? "Check for a miscut" : "Marked as a miscut",
                                     reason: "Inspect both faces for a strip of a neighboring design.")
        }
        if hasUnconfirmedPrice || (productConflict && priceProduct != "entered by hand") {
            let grade = owner ?? aiGradeNumber
            return CardReviewSummary(source: owner != nil ? .owner : grade != nil ? .ai : .none, grade: grade,
                                     interval: nil, recommendation: "Check identity",
                                     reason: "Confirm the player, card number and printing before using this guide quote.")
        }
        if standaloneOwnerQuote {
            let summary = reviewSummary
            let matched = summary?.source == .owner && summary?.grade == owner && summary?.comparison?.grade == owner
            let comparison = matched && submissionGainAmount != nil ? summary?.comparison : nil
            return CardReviewSummary(comparison: comparison, source: .owner, grade: owner, interval: nil,
                                     recommendation: rawQuoteAmount == nil ? "Raw quote needed" : "Owner comparison",
                                     reason: rawQuoteAmount == nil ? "Only the fee counts until you add a raw price." :
                                        "Uses your grade and your hand-entered prices. No scans were assessed.")
        }
        if aiGradingPaused {
            return CardReviewSummary(source: owner == nil ? .none : .owner, grade: owner, interval: nil,
                                     recommendation: "AI grading paused", reason: gradeReviewAdvice)
        }
        // A cached AI comparison must not stand in for a newly saved personal grade.
        let model = Int(aiGrade), limit = Int(scanGrade)
        if submissionEligible != nil || !frontFile.isEmpty || !backFile.isEmpty || gradeReview != nil ||
            (incompleteScanPair && !guideScenarioOnly &&
             (reviewSummary?.comparison != nil || !gradingGain.isEmpty || !judgedPrice.isEmpty)) {
            let source: CardReviewSummary.Source = owner != nil ? .owner : model != nil ? .ai : limit != nil ? .scan : .none
            if pendingPriceEvidence {
                return CardReviewSummary(source: source, grade: owner ?? model ?? limit, interval: nil,
                                         recommendation: "Review the scan",
                                         reason: "Check the corners and edges before relying on a submission estimate.")
            }
            if selectedPriceGrade == nil {
                return CardReviewSummary(source: source, grade: limit, interval: nil, recommendation: "Grade needed",
                                         reason: "A scan limit alone cannot select a submission grade.")
            }
            if !hasSubmissionQuote || rawQuoteAmount == nil || !comparisonAgrees {
                return CardReviewSummary(source: source, grade: owner ?? model, interval: nil,
                                         recommendation: "Check the grade and quotes",
                                         reason: "A gain needs an eligible grade, its exact price and a separate raw quote.")
            }
        }
        if var summary = reviewSummary {
            if let range = summary.interval,
               let share = modelShare({ range.low <= $0 && $0 <= range.high }) {
                summary.interval = .init(low: range.low, high: range.high, share: share)
            }
            if guideScenarioOnly, summary.comparison?.gain != nil {
                return CardReviewSummary(comparison: summary.comparison, source: summary.source, grade: summary.grade,
                                         interval: summary.interval, recommendation: "Hypothetical guide comparison",
                                         reason: "Select a grade before using this card in submission estimates.")
            }
            let selected = owner ?? model
            if selected == nil || (summary.grade == selected && summary.source == (owner != nil ? .owner : .ai) &&
                                    (summary.comparison?.grade == nil || summary.comparison?.grade == selected)) {
                if productConflict {
                    return CardReviewSummary(comparison: summary.comparison, source: summary.source, grade: selected,
                                             interval: summary.interval, recommendation: "Check identity",
                                             reason: "Confirm the sport and series before deciding whether to grade.")
                }
                if owner == nil, model != nil, !supportedAdvice {
                    return CardReviewSummary(comparison: summary.comparison, source: summary.source, grade: selected,
                                             interval: summary.interval,
                                             recommendation: modelAboveLimit ? "Check the grade" : "Check graded prices",
                                             reason: modelAboveLimit ? "The model includes grades above the scan limit." :
                                                "Verify the fee and exact prices for all possible grades before deciding.")
                }
                if summary.recommendation == "Consider grading", let target = currentTarget {
                    let gain = owner == nil ? supportedAIValue?.expectedNet : submissionGainAmount
                    if (CardLogic.cents(gain) ?? 0) < max(1, target) {
                        return CardReviewSummary(comparison: summary.comparison, source: summary.source, grade: selected,
                                                 interval: summary.interval, recommendation: "Review your target",
                                                 reason: "Check the current fee and minimum gain before grading.")
                    }
                }
                return summary
            }
        }
        return CardReviewSummary(
            source: owner != nil ? .owner : model != nil ? .ai : limit != nil ? .scan : .none,
            grade: owner ?? model ?? limit, interval: nil, recommendation: "Review before grading",
            reason: "Check the scans and available prices before deciding."
        )
    }

    /// Compare cents, never a rounded headline, and use only the selected grade's own quote.
    private func matchesQuote(_ quote: CardReviewSummary.Comparison, at grade: Int) -> Bool {
        guard (1...10).contains(grade), quote.grade == grade, !quote.aboveLimit, quote.fee >= 0,
              currentFee == nil || currentFee == quote.fee,
              let raw = rawQuoteAmount, let price = CardLogic.amount(gradeQuotes[grade - 1]), price.isFinite, price > 0,
              let rawCents = quote.raw, Double(rawCents) == (raw * 100).rounded(),
              let cents = quote.price, Double(cents) == (price * 100).rounded() else { return false }
        if let amount = quote.breakEven, Double(amount) != Double(rawCents) + Double(quote.fee) { return false }
        if let net = quote.net, Double(net) != Double(cents) - Double(quote.fee) { return false }
        if let gain = quote.gain, Double(gain) != Double(cents) - Double(quote.fee) - Double(rawCents) { return false }
        return true
    }

    internal var comparisonAgrees: Bool {
        guard let grade = selectedPriceGrade, let quote = reviewSummary?.comparison, quote.grade == grade else { return true }
        guard matchesQuote(quote, at: grade), let gain = quote.gain else { return false }
        return gradingGain.isEmpty || CardLogic.amount(gradingGain).map { ($0 * 100).rounded() == Double(gain) } == true
    }

    /// Keep an explicitly chosen personal scenario separate from a submitted grade and its totals.
    var personalGradeScenario: CardReviewSummary.Comparison? {
        guard (gradingStatus ?? "").isEmpty, !hasGradingConflict, !hasSharedImage, !hasSubmissionQuote, !hasUnconfirmedPrice,
              !automaticGradingPaused, !disputedEvidence,
              !CardLogic.isRescan(self), gradeReview?.action != "verify", !frontFile.isEmpty,
              !backFile.isEmpty, !incompleteScanPair,
              let owner = Int(ownGrade), (1...10).contains(owner), owner <= (priceCeiling ?? 10),
              let summary = reviewSummary, summary.source == .owner, summary.grade == owner,
              let quote = summary.comparison, matchesQuote(quote, at: owner) else { return nil }
        for (count, reviewed) in [(cornersSeen, gradeReview?.frontCorners), (backCornersSeen, gradeReview?.backCorners)] {
            if let reviewed, !count.isEmpty, Int(count) != reviewed { return nil }
        }
        if quote.gain != nil { return quote }
        // A paused card may retain only a hypothetical gain on the exact ladder rung.
        // Require an independently matching amount and never infer missing proceeds.
        let rows = ladder.filter { Int($0.grade) == owner }
        guard rows.count == 1, let row = rows.first, !row.ruledOut,
              let price = quote.price, let raw = quote.raw,
              let sale = CardLogic.amount(row.price), (sale * 100).rounded() == Double(price),
              let amount = CardLogic.amount(row.net), let gain = Int(exactly: (amount * 100).rounded()),
              Double(gain) == Double(price) - Double(quote.fee) - Double(raw) else { return nil }
        return .init(grade: owner, raw: raw, price: price, net: nil, gain: gain,
                     breakEven: quote.breakEven, fee: quote.fee, aboveLimit: false)
    }

    /// The server's supported sites can be fewer than the tips measured in the cropped images.
    /// Unknown evidence must stay distinct from a confirmed count of zero.
    var measuredBackingCount: Int? {
        guard !isProtected, !hasSharedImage, gradeReview?.action != "verify", let backingSites, !backingSites.isEmpty else { return nil }
        let sites = backingSites == "none" ? [] : backingSites.components(separatedBy: "|")
        let extra = backingReview ?? ""
        let uncertain = extra.isEmpty || extra == "none" ? [] : extra.components(separatedBy: "|")
        let all = sites + uncertain
        guard Set(all).count == all.count, all.allSatisfy({ Self.cornerSites.contains($0) }) else { return nil }
        if let review = gradeReview, let front = review.frontCorners, let back = review.backCorners {
            let frontCount = sites.filter { $0.hasPrefix("front ") }.count
            guard frontCount <= front, sites.count - frontCount <= back else { return nil }
        }
        return sites.count
    }

    private static let cornerSites = Set(["front", "back"].flatMap { side in
        ["top-left", "top-right", "bottom-left", "bottom-right"].map { side + " " + $0 }
    })

    private var disputedEvidence: Bool {
        [backingConflicts, centeringConflict, measurementHold,
         repeatedMarginReview, backingClearanceReview, submissionEvidenceReview].contains { ($0 ?? "") != "" }
    }

    internal var backingHeld: Bool {
        disputedEvidence || ((backingSites?.isEmpty == false || backingReview?.isEmpty == false) && measuredBackingCount != 8)
    }

    /// Only the expanded evidence review may use this value. Keep all predictions and gains paused.
    var visibleEvidenceLimit: Int? {
        guard !hasGradingConflict, !hasSharedImage, gradeReview?.action != "verify",
              let review = gradeReview, review.aiPaused == true, review.prediction == nil,
              let bound = review.evidenceLimit, bound == Int(scanGrade),
              !automaticGradingPaused, edgeReview.isEmpty, cornerTipReview.isEmpty,
              !disputedEvidence,
              !frontFile.isEmpty, !backFile.isEmpty, frontFile != backFile,
              let dpi = review.dpi, dpi.isFinite, dpi > 0,
              let front = review.frontCorners, (0...4).contains(front),
              let back = review.backCorners, (0...4).contains(back), front + back > 0,
              let supported = measuredBackingCount, supported <= front + back else { return nil }
        return bound
    }

    /// An older summary can repeat the split independently of the saved axis fields.
    /// Preserve warnings, operator notes and the original summary in the snapshot.
    func currentEvidenceNote(_ note: String) -> String {
        guard note.contains("/"), currentCentering == nil,
              note.localizedCaseInsensitiveContains("centring") || note.localizedCaseInsensitiveContains("centering")
        else { return note }
        return note.replacing(#/\b([0-9]+(?:\.[0-9]+)?)\s*/\s*([0-9]+(?:\.[0-9]+)?)\b/#) { match in
            guard let first = Double(match.1), let second = Double(match.2) else { return String(match.0) }
            let sum = first + second
            return abs(sum - 100) < 0.000001 || abs(sum - 1) < 0.000001 ? "an unverified split" : String(match.0)
        }
    }

    var gradeReviewAdvice: String {
        if let positionIssue { return positionIssue }
        if let gradingIssue { return gradingIssue }
        if let sharedImageNotice { return sharedImageNotice }
        if let advice = gradeReview?.advice, !advice.isEmpty { return currentEvidenceNote(advice) }
        return "Review both images and check the saved measurements."
    }

    var scanLimitReason: String {
        if aiGradingPaused { return FeederReview.displayAdvice(gradeReviewAdvice) }
        return currentEvidenceNote(gradeReview?.limiter ?? conditionNote)
    }

    var borderShare: String? {
        guard let fraction = Double(borderMarks), (0...1).contains(fraction) else { return nil }
        return fraction.formatted(.percent.precision(.fractionLength(0)))
    }

    func matchesComparison(_ query: String) -> Bool {
        let text = [player, year, brand, cardNumber, cardId, location?.title ?? ""].joined(separator: " ").lowercased()
        return query.lowercased().split(whereSeparator: \.isWhitespace).allSatisfy { term in
            if term.hasPrefix("#") { return cardNumber.lowercased().drop(while: { $0 == "#" }) == term.dropFirst() }
            return text.contains(term)
        }
    }

    func comparisonRank(to original: Card) -> Int {
        if cardId == original.sameAs || sameAs == original.cardId { return 0 }
        if !cardCode.isEmpty && cardCode == original.cardCode { return 1 }
        return batch == original.batch ? 2 : 3
    }
}

public extension LadderRow {
    /// A lower-priced fallback is a quote for its own grade, never the grade shown on the card.
    func source(for card: Card) -> CardReviewSummary.Source? {
        guard !card.hasUnconfirmedPrice, !card.aiGradingPaused,
              let number = Int(grade), number == card.review.grade else { return nil }
        return card.review.source
    }

    /// A guide ladder describes hypothetical outcomes. Exclude grades beyond the scan limit.
    func scenarioGain(for card: Card) -> Double? {
        guard !isRaw, card.submissionEligible != false || card.selectedPriceGrade == nil,
              !card.hasUnconfirmedPrice, !card.pendingPriceEvidence, !aboveLimit(for: card),
              card.rawQuoteAmount != nil, let grade = Int(grade), (1...10).contains(grade),
              let exact = CardLogic.amount(card.gradeQuotes[grade - 1]), exact.isFinite, exact > 0,
              CardLogic.amount(price) == exact, let amount = CardLogic.amount(net), amount.isFinite else { return nil }
        if let fee = card.currentFee ?? card.reviewSummary?.comparison?.fee {
            guard fee >= 0, let raw = CardLogic.cents(card.rawQuoteAmount), let sale = CardLogic.cents(exact),
                  CardLogic.cents(amount) == sale - fee - raw else { return nil }
        }
        return amount
    }

    func aboveLimit(for card: Card) -> Bool {
        guard !card.aiGradingPaused else { return false }
        guard let number = Int(grade), let limit = card.priceCeiling, limit > 0 else { return ruledOut }
        return ruledOut || number > limit
    }
}

public enum FindingDecision: String, Codable, Sendable, CaseIterable {
    case unreviewed = ""
    case confirmed, clear, print, scan, wear, scratch, crease

    public var label: String {
        switch self {
        case .unreviewed: "Unreviewed"
        case .confirmed: "Confirmed"
        case .clear: "No damage"
        case .print: "Printed detail"
        case .scan: "Scanner artifact"
        case .wear: "Visible wear"
        case .scratch: "Scratch"
        case .crease: "Crease"
        }
    }

    public var dismissed: Bool { self == .clear || self == .print || self == .scan }
}

public enum FindingCategory: String, Codable, Sendable, CaseIterable {
    case all, corners, edges, surface
}

public struct ScanFinding: Decodable, Sendable, Equatable, Identifiable {
    public let id: String
    public let category: FindingCategory
    public let title: String
    public let detail: String
    public let impact: String
    public let confidence: String?
    public let limited: Bool
    public let point: CGPoint
    public let path: [CGPoint]

    /// Fit the entire trace at normal zoom. Leave a narrow margin beyond the stock at a corner.
    public func crop(in scan: CGSize, viewport: CGSize, zoomed: Bool) -> CGRect {
        guard scan.width > 0, scan.height > 0, viewport.width > 0, viewport.height > 0 else { return .zero }
        let bounds = path.reduce(CGRect(origin: point, size: .zero)) { $0.union(CGRect(origin: $1, size: .zero)) }
        let aspect = viewport.width / viewport.height
        let span = max(35, min(scan.width, scan.height) * 0.16, 1.24 * bounds.width, 1.24 * bounds.height * aspect)
        let width = span / (zoomed ? 2.5 : 1)
        let height = width / aspect
        func origin(_ center: CGFloat, _ length: CGFloat, _ maximum: CGFloat) -> CGFloat {
            if length > maximum { return (maximum - length) / 2 }
            return max(-0.08 * length, min(center - length / 2, maximum - 0.92 * length))
        }
        return CGRect(x: origin(point.x, width, scan.width), y: origin(point.y, height, scan.height),
                      width: width, height: height)
    }
}

public struct FindingReviews: Decodable, Sendable, Equatable {
    public let revision: String
    public let decisions: [String: FindingDecision]
}

public struct ScanEvidence: Decodable, Sendable, Equatable {
    public let side: String
    public let width: Int
    public let height: Int
    public let imageSHA256: String
    public let ceiling: Int?
    public let cornersSeen: Int
    public let edgesSeen: Int
    public let otherLimited: Bool
    public let centeringLimited: Bool
    public let edgeReview: String?
    public let cornerTipReview: String?
    public let findings: [ScanFinding]
    public private(set) var revision: String
    public private(set) var decisions: [String: FindingDecision]

    enum CodingKeys: String, CodingKey {
        case side, width, height, ceiling, findings, revision, decisions
        case imageSHA256 = "image_sha256"
        case cornersSeen = "corners_seen"
        case edgesSeen = "edges_seen"
        case otherLimited = "other_limited"
        case centeringLimited = "centering_limited"
        case edgeReview = "edge_review"
        case cornerTipReview = "corner_tip_review"
    }

    public var size: CGSize { CGSize(width: width, height: height) }

    public mutating func apply(_ updates: FindingReviews) {
        revision = updates.revision
        decisions = updates.decisions
    }

    public func visible(_ category: FindingCategory) -> [ScanFinding] {
        findings.filter { category == .all || $0.category == category }
    }

    /// The saved limit can predate these checks or combine several captures of the same card.
    public func comparisonNote(savedLimit: Int?, needsMeasurement: Bool, savedCorners: Int? = nil,
                               gradingPaused: Bool = false) -> String? {
        var notes: [String] = []
        if !gradingPaused, let savedCorners, cornersSeen != savedCorners {
            notes.append("This scan shows \(cornersSeen) of 4 \(side) corners. The saved result used \(savedCorners) of 4.")
        }
        if !gradingPaused && (edgeReview ?? "").isEmpty && (cornerTipReview ?? "").isEmpty && ceiling != savedLimit {
            notes.append(ceiling.map { "This capture supports up to \($0)." } ?? "This capture alone gives no limit.")
            notes.append(savedLimit.map { "The saved limit is \($0)." } ?? "There is no saved limit.")
        }
        guard !notes.isEmpty else { return nil }
        notes.append(needsMeasurement
            ? "Use Measure scans on the card screen to refresh the saved result."
            : "Saved measurements can include other scans of this card.")
        return notes.joined(separator: " ")
    }

    /// Numbered controls sit near each finding. The guide always ends at the source pixel.
    public func pins(for items: [ScanFinding], in display: CGSize) -> [CGPoint] {
        guard width > 0, height > 0, display.width >= 32, display.height >= 32 else { return [] }
        var placed: [CGPoint] = []
        for item in items {
            let x = item.point.x * display.width / size.width
            let y = item.point.y * display.height / size.height
            var location = CGPoint(x: x, y: y)
            search: for radius in stride(from: CGFloat.zero, through: max(display.width, display.height), by: 36) {
                let count = max(1, Int(ceil(2 * .pi * radius / 26)))
                for i in 0..<count {
                    let angle = CGFloat(i) * 2 * .pi / CGFloat(count)
                    let u = max(17, min(display.width - 17, x + radius * cos(angle)))
                    let v = max(17, min(display.height - 17, y + radius * sin(angle)))
                    if placed.allSatisfy({ hypot($0.x - u, $0.y - v) >= 35 }) {
                        location = CGPoint(x: u, y: v)
                        break search
                    }
                }
            }
            placed.append(location)
        }
        return placed
    }
}
