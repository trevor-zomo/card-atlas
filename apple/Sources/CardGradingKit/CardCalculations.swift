#if canImport(CryptoKit)
import CryptoKit
#endif
import Foundation

public enum CardFilter: String, CaseIterable, Identifiable, Sendable {
    case all = ""
    case submitQueue = "submit_queue"
    case aside = "aside"
    case closerLook = "closer"
    case kept = "kept"
    case review = "review"
    case unread = "unread"
    case unidentified = "unidentified"
    case top = "top"
    case worth = "worth"
    case longshot = "longshot"
    case alert = "alert"
    case undecided = "undecided"
    case priced = "priced"
    case novalue = "novalue"
    case graded = "graded"
    case ungraded = "ungraded"
    case aiGraded = "ai_graded"
    case notAIGraded = "not_ai_graded"
    case protected = "protected"
    case lowConfidence = "low_confidence"
    case edgeChanges = "edge_changes"
    case gradeConflict = "grade_conflict"
    case rescanAdvised = "rescan_advised"
    case rescans = "rescans"

    public var id: String { rawValue }

    public var label: String {
        switch self {
        case .all: "All cards"
        case .submitQueue: "PSA Submit Queue"
        case .aside: "To set aside"
        case .closerLook: "Closer look"
        case .kept: "Kept apart"
        case .review: "Needs a look"
        case .unread: "Not read yet"
        case .unidentified: "Not identified"
        case .top: "PSA 9 or 10"
        case .worth: "Worth grading"
        case .longshot: "Pays only in a top grade"
        case .alert: "On the watchlist"
        case .undecided: "Possible duplicates"
        case .priced: "Has prices"
        case .novalue: "No value of my own"
        case .graded: "Has a grade of my own"
        case .ungraded: "No grade of my own"
        case .aiGraded: "Has an AI grade"
        case .notAIGraded: "Not AI graded"
        case .protected: "Protected cards"
        case .lowConfidence: "Low confidence"
        case .edgeChanges: "Feed edge changes grade"
        case .gradeConflict: "AI above scan ceiling"
        case .rescanAdvised: "Rescan recommended"
        case .rescans: "Rescans (hidden elsewhere)"
        }
    }
}

public enum CardSort: String, CaseIterable, Identifiable, Sendable {
    case scan = "scan"
    case storage = "storage"
    case newest = "newest"
    case value = "value"
    case gradingGain = "psa10"
    case player = "player"
    case year = "year"
    case grade = "grade"
    case aiGrade = "ai_grade"
    case centeringBest = "centering_best"
    case centeringWorst = "centering"

    public var id: String { rawValue }

    public var label: String {
        switch self {
        case .scan: "Scan order"
        case .storage: "Physical order"
        case .newest: "Newest stack first"
        case .value: "Value, highest first"
        case .gradingGain: "Gain from grading, highest first"
        case .player: "Player"
        case .year: "Year"
        case .grade: "Grade, highest first"
        case .aiGrade: "AI grade, highest first"
        case .centeringBest: "Centring, best first"
        case .centeringWorst: "Centring, worst first"
        }
    }
}

public struct ActiveSetFilter: Equatable, Sendable {
    public var year: String
    public var brand: String
    public var name: String
    public var cardIds: Set<String>?
    public var cardNumbers: Set<String>?
    public var label: String

    public init(
        year: String,
        brand: String,
        name: String,
        cardIds: Set<String>? = nil,
        cardNumbers: Set<String>? = nil,
        label: String? = nil
    ) {
        self.year = year
        self.brand = brand
        self.name = name
        self.cardIds = cardIds
        self.cardNumbers = cardNumbers.map { Set($0.map { GuideSet.numberKey($0).uppercased() }) }
        self.label = label ?? name
    }

    public func matches(_ card: Card) -> Bool {
        if let ids = cardIds {
            return ids.contains(card.cardId)
        }
        let number = GuideSet.numberKey(card.cardNumber)
        guard !number.isEmpty,
              GuideSet.id(year: card.year, brand: card.brand) == GuideSet.id(year: year, brand: brand) else {
            return false
        }
        if let numbers = cardNumbers {
            return numbers.contains(number.uppercased())
        }
        return true
    }
}

public enum CollectionValueSummary: Equatable, Sendable {
    case none
    case amount(Double)
    case unavailable(valuedCount: Int, held: Bool)
}

public struct CardMatchSummary: Equatable, Sendable {
    public let rawPrice: Double?
    public let psa9Price: Double?
    public let manualOnly: Bool
    public let ownershipHeld: Bool
    public let centeringText: String?
    public let centeringVerified: Bool
}

public struct SubmissionSummaryPresentation: Equatable, Sendable {
    public enum Status: Equatable, Sendable {
        case verifiedNet(Double)
        case heldFeesOnly(Double)
        case reviewRequired
    }

    public let cardCount: Int
    public let isHeld: Bool
    public let fees: Double?
    public let rawValue: Double?
    public let gradedValue: Double?
    public let net: Double?
    public let status: Status?
    public let showInMenuBar: Bool
}

public enum CardLogic {
    public static func probabilityLabel(_ share: Double) -> String {
        guard (0...1).contains(share) else { return "Unknown" }
        let text = String(format: "%.2f", locale: Locale(identifier: "en_US_POSIX"), share * 100)
        if share < 1 && text == "100.00" { return ">99.99%" }
        if share > 0 && text == "0.00" { return "<0.01%" }
        return text.replacingOccurrences(of: #"\.?0{1,2}$"#, with: "", options: .regularExpression) + "%"
    }

    /// A box becomes part of a file name and the card ID used by the server.
    public static func boxNameError(_ input: String) -> String? {
        let name = input.trimmingCharacters(in: .whitespacesAndNewlines)
        if name.isEmpty { return "Enter a box name to keep these cards together." }
        if name.count > 120 { return "Use at most 120 characters for the box name." }
        if name.contains("..") { return "Use single dots in the box name." }
        if name.range(of: #"^[a-zA-Z0-9][a-zA-Z0-9_.-]*$"#, options: .regularExpression) == nil {
            return "Start with a letter or number. Use only A–Z, 0–9, dots, dashes and underscores."
        }
        return nil
    }

    public static func suggestedBoxName(_ input: String) -> String {
        let cleaned = input.trimmingCharacters(in: .whitespacesAndNewlines)
            .replacingOccurrences(of: #"^[^0-9a-zA-Z]+"#, with: "", options: .regularExpression)
            .replacingOccurrences(of: #"[^0-9a-zA-Z_.-]+"#, with: "-", options: .regularExpression)
            .replacingOccurrences(of: #"\.{2,}"#, with: ".", options: .regularExpression)
        return cleaned.isEmpty ? "box01" : String(cleaned.prefix(120))
    }

    public static let wellKnownReason = "well-known player: check what this card sells for"
    public static let starterRarities = ["Common", "Uncommon", "Rare", "Very rare", "One of a kind"]
    public static let starterCategories = ["Keep", "Sell", "Send for grading", "Rookie card", "Error card", "Duplicate"]

    public static func formatMoney(_ amount: Double) -> String {
        let formatter = NumberFormatter()
        formatter.numberStyle = .currency
        formatter.currencyCode = "USD"
        formatter.currencySymbol = "$"
        formatter.minimumFractionDigits = 2
        formatter.maximumFractionDigits = 2
        return formatter.string(from: NSNumber(value: amount)) ?? String(format: "$%.2f", amount)
    }

    public static func isRescan(_ card: Card) -> Bool {
        if card.positionReview != nil { return card.positionUnassigned }
        return card.duplicate == "rescan" || card.secondLook == "yes" || card.secondLook == "review"
    }

    public static func isUndecidedDuplicate(_ card: Card) -> Bool {
        !card.hasPositionConflict && !card.sameAs.isEmpty && card.duplicate.isEmpty && !card.pendingMatch
    }

    static func isUndecidedDuplicate(_ card: Card, holds: LinkedCardHolds) -> Bool {
        isUndecidedDuplicate(card) && !holds.positionConflict.contains(card.id)
            && !holds.positionConflict.contains(card.sameAs)
    }

    /// Reads a money string from the server ("12.00"); `nil` when it is empty.
    public static func amount(_ money: String) -> Double? {
        Double(Card.normalizedQuote(money).trimmingCharacters(in: .whitespacesAndNewlines))
    }

    static func cents(_ amount: Double?) -> Int? {
        guard let amount, amount.isFinite, abs(amount) < 1_000_000_000 else { return nil }
        let cents = (amount * 100).rounded()
        return cents / 100 == amount ? Int(exactly: cents) : nil
    }

    public static func bestPricedGrade(_ card: Card) -> Int? {
        guard !card.hasUnconfirmedPrice else { return nil }
        return card.gradeQuotes.lastIndex { (Double($0) ?? 0) > 0 }.map { $0 + 1 }
    }

    public static func triageStatus(of card: Card) -> TriageStatus {
        TriageStatus(rawValue: card.triage.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()) ?? .none
    }

    public static func parseCenteringSplit(_ text: String) -> (Double, Double)? {
        let parts = text
            .split(separator: "/", omittingEmptySubsequences: false)
            .map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
        guard parts.count == 2,
              let first = Double(parts[0]),
              let second = Double(parts[1]),
              first >= 0,
              second >= 0 else {
            return nil
        }
        let total = first + second
        guard total > 0 else { return nil }
        if first <= 1.0 && second <= 1.0 && abs(total - 1.0) < 0.05 {
            return (first, second)
        }
        return (first / total, second / total)
    }

    public static func hasAnyPrice(_ card: Card) -> Bool {
        bestPricedGrade(card) != nil || card.rawQuoteAmount != nil
    }

    public static func isToSetAside(_ card: Card) -> Bool {
        !card.setAside.isEmpty && card.keptApart != "yes" && !isRescan(card)
    }

    public static func watchedAlert(_ card: Card) -> String {
        card.alert
            .components(separatedBy: "; ")
            .filter { !$0.isEmpty && ($0 != wellKnownReason || card.priceProduct.isEmpty) }
            .joined(separator: "; ")
    }

    public static func placeText(_ card: Card) -> String {
        guard let place = card.loadPlace, let size = card.loadSize else { return "" }
        return "card \(place) of \(size)"
    }

    public static func loadKey(_ card: Card) -> String {
        "\(card.batch)|\(card.loadID.flatMap { $0.isEmpty ? nil : $0 } ?? card.scannedAt)"
    }

    /// The card's single headline PSA grade (1 to 10): owner override first, then AI grade, then scan fallback.
    public static func primaryGrade(of card: Card) -> Int? {
        guard !card.hasGradingConflict, !card.hasPositionConflict,
              !card.hasSharedImage, card.gradeReview?.action != "verify" else { return nil }
        if let own = Int(card.ownGrade.trimmingCharacters(in: .whitespacesAndNewlines)), (1 ... 10).contains(own) {
            return own
        }
        guard !card.aiGradingPaused else { return nil }
        if let ai = card.aiGradeNumber, (1 ... 10).contains(ai) {
            return ai
        }
        if let scan = Int(card.scanGrade.trimmingCharacters(in: .whitespacesAndNewlines)), (1 ... 10).contains(scan) {
            return scan
        }
        return nil
    }

    public static func scanEstimateLabel(_ card: Card) -> String? {
        guard !card.aiGradingPaused, let n = Int(card.scanGrade) else { return nil }
        return "ceiling \(n)"
    }

    public static func allowsGradeText(_ grade: String) -> String {
        (Int(grade) ?? 0) >= 10 ? "a 10" : "a PSA \(grade)"
    }

    /// What stands where a card's scan grade would, when the server gave it none.
    public static let notMeasuredLabel = "Not measured"

    /// "3 of 4 corners seen": how much of the front's corners a scan showed. `nil` when the card was not measured.
    public static func cornersSeenText(_ card: Card) -> String? {
        guard let seen = Int(card.cornersSeen.trimmingCharacters(in: .whitespacesAndNewlines)) else { return nil }
        return "\(seen) of 4 corners seen"
    }

    private static func scanLimits(_ card: Card) -> [String] {
        var parts: [String] = []
        if let cg = Int(card.centringGrade), cg < 10, let cw = Int(card.centeringWorst) {
            parts.append("centring \(cw)/\(100 - cw)")
        }
        if !card.conditionNote.isEmpty {
            parts.append(card.conditionNote)
        }
        return parts
    }

    public static func scanLimitsText(_ card: Card) -> String {
        let parts = scanLimits(card)
        return parts.isEmpty ? "nothing found on the scan" : parts.joined(separator: "; ")
    }

    /// What the scans say of the card's condition. A card without a scan grade was not measured:
    /// it says so, with how many corners were seen, instead of passing for a card with nothing found.
    public static func scanAssessmentText(_ card: Card) -> String {
        guard card.scanGrade.isEmpty else { return scanLimitsText(card) }
        let parts = [notMeasuredLabel.lowercased(), cornersSeenText(card)].compactMap { $0 } + scanLimits(card)
        return parts.joined(separator: "; ")
    }

    /// A name as it is written. The catalogue keeps players, makers and teams in capitals
    /// ("JERRY MUMPHREY", "1981 FLEER"), and they are shown as "Jerry Mumphrey", "1981 Fleer"
    /// wherever a card is listed or titled. It is only for showing: what is stored, searched and
    /// edited stays as it is. The web page's `nice()` (in `app_static/index.html`) does the same.
    public static func nice(_ text: String) -> String {
        // every word begins with a capital: after a space, and after - / . ( & '
        var written = ""
        var startsWord = true
        for character in text.lowercased() {
            written += startsWord && character.isLetter ? character.uppercased() : String(character)
            startsWord = character.isWhitespace || "-/.(&'".contains(character)
        }
        return written
            .replacing(#/\bMc(\p{Ll})/#) { "Mc" + $0.1.uppercased() }
            // (the s of "John's" is not the start of a word, the S of "O'Sullivan" is)
            .replacing(#/'S\b/#, with: "'s")
            .replacing(#/\b(Ii|Iii|Iv|Mvp|Rbi|Era|Tcg|Psa|Usa)\b/#) { $0.1.uppercased() }
    }

    public static func displayTitle(_ card: Card) -> String {
        card.player.isEmpty ? card.cardId : nice(card.player)
    }

    public static func displaySubtitle(_ card: Card) -> String {
        let parts = [
            card.year.isEmpty ? nil : card.year,
            card.brand.isEmpty ? nil : nice(card.brand),
            card.cardNumber.isEmpty ? nil : "#\(card.cardNumber)",
        ].compactMap { $0 }
        return parts.isEmpty ? card.cardId : parts.joined(separator: " ")
    }

    public static func shortScannedAt(_ scannedAt: String) -> String {
        guard scannedAt.count >= 16 else { return scannedAt }
        return String(scannedAt.prefix(16)).replacingOccurrences(of: "T", with: " ")
    }

    /// The server's closer-look list in the order to work through it: the highest grading gain
    /// first, with the long gain standing in where a card has no grading gain.
    public static func closerLookOrder(_ cards: [Card], heldCardIDs: Set<String> = []) -> [Card] {
        let holds = linkedHolds(in: cards, extraSharedIDs: heldCardIDs)
        func gain(_ card: Card) -> Double {
            if holds.decisionHeld(card.cardId) || card.hasGradingConflict
                || card.hasPositionConflict || card.hasSharedImage || card.gradeReview?.action == "verify" {
                return -.infinity
            }
            return card.gradingGainAmount ?? card.longGainAmount ?? -.infinity
        }
        return cards
            .filter { !$0.closerLook.isEmpty && !isRescan($0) }
            .enumerated()
            .sorted { a, b in
                let ga = gain(a.element), gb = gain(b.element)
                return ga != gb ? ga > gb : a.offset < b.offset
            }
            .map(\.element)
    }

    /// Reads a time the server wrote. Without a zone it is the server's own clock, which is
    /// this Mac's or one beside it.
    public static func parseServerTime(_ text: String) -> Date? {
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return nil }
        let iso = ISO8601DateFormatter()
        iso.formatOptions = [.withInternetDateTime]
        if let date = iso.date(from: trimmed) { return date }
        iso.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        if let date = iso.date(from: trimmed) { return date }

        let plain = DateFormatter()
        plain.locale = Locale(identifier: "en_US_POSIX")
        plain.timeZone = .current
        for format in ["yyyy-MM-dd'T'HH:mm:ss.SSSSSS", "yyyy-MM-dd'T'HH:mm:ss", "yyyy-MM-dd'T'HH:mm"] {
            plain.dateFormat = format
            if let date = plain.date(from: trimmed) { return date }
        }
        return nil
    }

    /// A server time for display: the time of day when it is today's, else the date with it.
    public static func shortServerTime(_ text: String, now: Date = Date()) -> String {
        guard let date = parseServerTime(text) else { return shortScannedAt(text) }
        let formatter = DateFormatter()
        formatter.dateStyle = Calendar.current.isDate(date, inSameDayAs: now) ? .none : .short
        formatter.timeStyle = .short
        return formatter.string(from: date)
    }

    internal struct LinkedCardHolds: Equatable, Sendable {
        let sharedImage: Set<String>
        let verify: Set<String>
        let positionConflict: Set<String>
        let gradingConflict: Set<String>

        /// Holds that invalidate guide valuation, grades, ROI and measurements.
        /// Excludes `gradingConflict`, which preserves raw collection value.
        func ownershipOrPairHeld(_ id: String) -> Bool {
            sharedImage.contains(id) || verify.contains(id) || positionConflict.contains(id)
        }

        /// Holds that invalidate grades, ROI, measurements and grading decisions.
        func decisionHeld(_ id: String) -> Bool {
            ownershipOrPairHeld(id) || gradingConflict.contains(id)
        }
    }

    /// Typed dispute IDs propagated strictly across confirmed rescan links (`duplicate == "rescan"` + `sameAs`)
    /// and projected `positionReview.members`. Healthy linked rescans and separate copies are never seeded.
    static func linkedHolds(in cards: [Card], extraSharedIDs: Set<String> = []) -> LinkedCardHolds {
        var neighbors: [String: [String]] = [:]
        var sharedSeeds = extraSharedIDs
        var verifySeeds: Set<String> = []
        var positionSeeds: Set<String> = []
        var gradingSeeds: Set<String> = []

        for card in cards {
            if card.duplicate == "rescan", !card.cardId.isEmpty, !card.sameAs.isEmpty {
                neighbors[card.cardId, default: []].append(card.sameAs)
                neighbors[card.sameAs, default: []].append(card.cardId)
            }
            if card.hasSharedImage, !card.cardId.isEmpty {
                sharedSeeds.insert(card.cardId)
            }
            if card.gradeReview?.action == "verify", !card.cardId.isEmpty {
                verifySeeds.insert(card.cardId)
            }
            if card.hasPositionConflict {
                if !card.cardId.isEmpty {
                    positionSeeds.insert(card.cardId)
                }
                for member in card.positionReview?.members ?? [] {
                    // Preserve exact IDs as well as the server's canonical spelling.
                    if !member.isEmpty { positionSeeds.insert(member) }
                    let trimmed = member.trimmingCharacters(in: .whitespacesAndNewlines)
                    if !trimmed.isEmpty {
                        positionSeeds.insert(trimmed)
                    }
                }
            }
            if card.hasGradingConflict, !card.cardId.isEmpty {
                gradingSeeds.insert(card.cardId)
            }
        }

        func propagate(_ seeds: Set<String>) -> Set<String> {
            var held: Set<String> = []
            var queue: [String] = []
            func enqueue(_ id: String) {
                guard !id.isEmpty, held.insert(id).inserted else { return }
                queue.append(id)
            }
            for id in seeds {
                enqueue(id)
            }
            var index = 0
            while index < queue.count {
                let current = queue[index]
                index += 1
                for next in neighbors[current] ?? [] {
                    enqueue(next)
                }
            }
            return held
        }

        return LinkedCardHolds(
            sharedImage: propagate(sharedSeeds),
            verify: propagate(verifySeeds),
            positionConflict: propagate(positionSeeds),
            gradingConflict: propagate(gradingSeeds)
        )
    }

    /// Card IDs whose images or face pairing are held directly or via a linked rescan in `cards`.
    static func linkedSharedHoldIDs(in cards: [Card], extraHeldIDs: Set<String> = []) -> Set<String> {
        linkedHolds(in: cards, extraSharedIDs: extraHeldIDs).sharedImage
    }

    /// Trusted display and sort value for a card under live ownership, pair and position holds.
    /// Preserves genuine owner/manual values while withholding untrusted guide quotes.
    public static func effectiveWorth(_ card: Card, ownershipHeld: Bool = false) -> Double {
        let held = ownershipHeld || card.hasSharedImage
            || card.gradeReview?.action == "verify" || card.hasPositionConflict
        if held {
            return card.manualWorthAmount ?? 0
        }
        return card.worthAmount
    }

    /// Verified match summary for Card Show Mode, withholding untrusted guide prices and
    /// saved centering while held and preserving genuine manual prices.
    public static func matchSummary(
        for card: Card,
        ownershipHeld: Bool = false,
        measurementHeld: Bool = false
    ) -> CardMatchSummary {
        let held = ownershipHeld || card.hasSharedImage
            || card.gradeReview?.action == "verify" || card.hasPositionConflict
        let manualOnly = card.hasManualPrices && !card.hasUnconfirmedPrice
        let allowQuotes = !card.hasUnconfirmedPrice && (!held || manualOnly)
        let rawPrice = allowQuotes ? card.rawQuoteAmount : nil
        let psa9Price: Double? = allowQuotes
            ? amount(card.pricePsa9).flatMap { cents($0) != nil && $0 > 0 ? $0 : nil }
            : nil
        let scanHeld = held || measurementHeld || card.hasGradingConflict || card.hasInvalidMeasurementState
        let centeringText = scanHeld ? nil : card.savedMatchCentering
        let centeringVerified = !scanHeld && card.hasCompleteFaces
        return CardMatchSummary(
            rawPrice: rawPrice,
            psa9Price: psa9Price,
            manualOnly: held && manualOnly,
            ownershipHeld: held,
            centeringText: centeringText,
            centeringVerified: centeringVerified
        )
    }

    public static func filterAndSort(
        cards: [Card],
        search: String,
        batch: String,
        filter: CardFilter,
        sort: CardSort,
        activeSet: ActiveSetFilter?,
        storage: CollectionStorage? = nil,
        heldCardIDs: Set<String> = []
    ) -> [Card] {
        let holds = linkedHolds(in: cards, extraSharedIDs: heldCardIDs)
        func isValueHeld(_ card: Card) -> Bool {
            holds.ownershipOrPairHeld(card.cardId) || card.hasSharedImage
                || card.gradeReview?.action == "verify" || card.hasPositionConflict
        }
        func isGradeHeld(_ card: Card) -> Bool {
            isValueHeld(card) || holds.gradingConflict.contains(card.cardId) || card.hasGradingConflict
        }

        let words = search
            .lowercased()
            .split(whereSeparator: { $0.isWhitespace })
            .filter { $0 != "#" }
            .map(String.init)

        var result = cards.filter { card in
            if filter != .rescans && isRescan(card) { return false }
            if !batch.isEmpty && card.batch != batch { return false }
            if let setFilter = activeSet, !setFilter.matches(card) { return false }
            let valueHeld = isValueHeld(card)
            let gradeHeld = isGradeHeld(card)

            let matchesFilter: Bool = switch filter {
            case .all: true
            case .submitQueue: triageStatus(of: card) == .submit
            case .aside: isToSetAside(card)
            case .closerLook: !card.closerLook.isEmpty
            case .kept: card.keptApart == "yes"
            case .review: card.needsLook
            case .unread: card.unread
            case .unidentified: card.cardCode.isEmpty
            case .top: !gradeHeld && (primaryGrade(of: card) ?? 0) >= 9
            case .worth: !gradeHeld && card.meetsGradingTarget
            case .longshot: !gradeHeld && card.meetsHigherTarget
            case .alert: !watchedAlert(card).isEmpty
            case .undecided: isUndecidedDuplicate(card, holds: holds)
            case .priced: (!valueHeld || (card.hasManualPrices && !card.hasUnconfirmedPrice)) && hasAnyPrice(card)
            case .novalue: card.value.isEmpty
            case .graded: !card.ownGrade.isEmpty
            case .ungraded: card.ownGrade.isEmpty
            case .aiGraded: !gradeHeld && card.hasAIGrade
            case .notAIGraded: !gradeHeld && !card.aiGradingPaused && !card.hasAIGrade
            case .protected: card.isProtected
            case .lowConfidence: !gradeHeld && card.gradeReview?.level == "low"
            case .edgeChanges: !gradeHeld && card.gradeReview?.edgeStatus == "sensitive"
            case .gradeConflict: !gradeHeld && card.gradeReview?.conflict == true
            case .rescanAdvised: !gradeHeld && card.gradeReview?.action == "rescan"
            case .rescans: isRescan(card)
            }
            guard matchesFilter else { return false }

            if words.isEmpty { return true }
            let haystack = [
                card.cardId, card.cardCode, card.cardNumber, card.player,
                card.playerPosition, card.team, card.brand, card.year,
                card.category, card.rarity, card.note, card.location?.title ?? "",
            ].map { $0.lowercased() }
            return words.allSatisfy { word in
                if word.hasPrefix("#") {
                    let number = card.cardNumber.lowercased()
                    return (number.hasPrefix("#") ? number.dropFirst() : number[...]) == word.dropFirst()
                }
                return haystack.contains { $0.contains(word) }
            }
        }

        switch sort {
        case .scan:
            break
        case .storage:
            if let storage {
                let order = Dictionary(storage.orderedIDs.enumerated().map { ($1, $0) }, uniquingKeysWith: min)
                result.sort { order[$0.id, default: .max] < order[$1.id, default: .max] }
            }
        case .newest:
            result.sort { a, b in
                if a.scannedAt != b.scannedAt { return a.scannedAt > b.scannedAt }
                return a.position < b.position
            }
        case .value:
            result.sort {
                effectiveWorth($0, ownershipHeld: isValueHeld($0)) > effectiveWorth($1, ownershipHeld: isValueHeld($1))
            }
        case .gradingGain:
            // The server says which cards are worth grading and what each earns: this only orders them.
            func tier(_ c: Card) -> Int {
                if isGradeHeld(c) || c.aiGradingPaused { return 0 }
                if c.meetsGradingTarget { return 3 }
                if c.meetsHigherTarget { return 2 }
                if c.gradingGainAmount != nil || c.longGainAmount != nil { return 1 }
                return 0
            }
            func score(_ c: Card) -> Double {
                if isGradeHeld(c) || (c.aiGradingPaused && !c.standaloneOwnerQuote) { return -1e9 }
                if c.meetsGradingTarget { return c.gradingGainAmount ?? -1e9 }
                if c.meetsHigherTarget { return c.longGainAmount ?? -1e9 }
                return c.gradingGainAmount ?? c.longGainAmount ?? -1e9
            }
            result.sort { a, b in
                let ta = tier(a), tb = tier(b)
                if ta != tb { return ta > tb }
                return score(a) > score(b)
            }
        case .player:
            result.sort { a, b in
                if a.player.isEmpty && b.player.isEmpty { return false }
                if a.player.isEmpty { return false }
                if b.player.isEmpty { return true }
                return a.player.localizedCaseInsensitiveCompare(b.player) == .orderedAscending
            }
        case .year:
            result.sort { ($0.year.isEmpty ? "9999" : $0.year) < ($1.year.isEmpty ? "9999" : $1.year) }
        case .grade:
            func rank(_ c: Card) -> (Int, Int, Double) {
                if isGradeHeld(c) {
                    return (-1, 0, -1)
                }
                if let own = Int(c.ownGrade.trimmingCharacters(in: .whitespacesAndNewlines)), (1 ... 10).contains(own) {
                    return (own, 3, Double(own))
                }
                guard !c.aiGradingPaused else { return (-1, 0, -1) }
                if let ai = c.aiGradeNumber, (1 ... 10).contains(ai) {
                    return (ai, 2, c.aiExpectedGrade ?? Double(ai))
                }
                if let scan = Int(c.scanGrade.trimmingCharacters(in: .whitespacesAndNewlines)), (1 ... 10).contains(scan) {
                    return (scan, 1, Double(scan))
                }
                return (-1, 0, -1)
            }
            result.sort { rank($0) > rank($1) }
        case .aiGrade:
            // by the grade that the AI grader expects on average, which tells two cards of the
            // same most likely grade apart; cards that it has not graded come last
            func expected(_ c: Card) -> Double {
                if isGradeHeld(c) || c.aiGradingPaused { return -1 }
                return c.aiExpectedGrade ?? c.aiGradeNumber.map(Double.init) ?? -1
            }
            result.sort { expected($0) > expected($1) }
        case .centeringBest, .centeringWorst:
            // Validate each card once. Withheld and unmeasured cards sort last in both directions.
            result = result.map { ($0, isGradeHeld($0) ? nil : $0.currentCentering?.worst) }.sorted { a, b in
                guard let first = a.1 else { return false }
                guard let second = b.1 else { return true }
                return sort == .centeringBest ? first < second : first > second
            }.map(\.0)
        }

        return result
    }
}

public extension Card {
    /// The owner's own value, else the ungraded price, as the server gives it; 0 when there is none.
    var worthAmount: Double {
        if hasSharedImage || gradeReview?.action == "verify" || hasPositionConflict {
            return manualWorthAmount ?? 0
        }
        return CardLogic.amount(hasUnconfirmedPrice ? value : worth) ?? 0
    }

    /// Hand-entered owner ladder prices, distinct from guide quotes and server-bound listings.
    var hasManualPrices: Bool {
        priceProduct == "entered by hand" && priceAuthority == nil && (priceBinding ?? "").isEmpty
    }

    /// Owner-entered value or hand-entered raw quote only; excludes guide and API prices.
    var manualWorthAmount: Double? {
        if let personal = CardLogic.amount(value), personal.isFinite, personal > 0 { return personal }
        if hasManualPrices, !hasUnconfirmedPrice, let raw = CardLogic.amount(priceUngraded), raw.isFinite, raw > 0 { return raw }
        return nil
    }

    internal var productConflict: Bool {
        [identifyNote, priceNote, readWarning ?? ""].contains {
            $0.localizedCaseInsensitiveContains("Check the sport and series before choosing the set")
        }
    }

    private var boundPriceFields: [String] {
        [year, brand, cardNumber, player, cardCode, priceProduct, priceNote, priceDearest, priceUngraded] + gradeQuotes
    }

    /// Match the server's compact ASCII JSON array, including untouched source labels.
    /// A digest detects a stale copy, but the printed code must also agree with the actual identity.
    private func matchesPriceBinding(_ binding: String) -> Bool {
        #if canImport(CryptoKit)
        let fields = boundPriceFields
        let encoder = JSONEncoder()
        encoder.outputFormatting = .withoutEscapingSlashes
        guard binding.utf8.count == 64, let json = try? encoder.encode(fields) else { return false }
        var bytes = Data()
        for unit in String(decoding: json, as: UTF8.self).utf16 {
            if unit < 127 { bytes.append(UInt8(unit)) }
            else { bytes.append(contentsOf: String(format: "\\u%04x", unit).utf8) }
        }
        return SHA256.hash(data: bytes).map { String(format: "%02x", $0) }.joined() == binding
        #else
        return false
        #endif
    }

    private var matchesPrintedCode: Bool {
        func words(_ text: String) -> [String] {
            let folded = text.folding(options: [.diacriticInsensitive], locale: Locale(identifier: "en_US_POSIX"))
            return folded.uppercased().replacingOccurrences(of: ".", with: "")
                .replacingOccurrences(of: "’", with: "'")
                .split { !$0.isASCII || !($0.isLetter || $0.isNumber || $0 == "'") }.map(String.init)
        }
        let printedMaker = priceAuthority?.role == "exact_raw"
            ? brand.replacingOccurrences(of: "[‘ʼ]", with: "'", options: .regularExpression) : brand
        let maker = words(printedMaker).joined()
        let code = cardCode.uppercased()
        let prefix = "\(year)-\(maker)-\(cardNumber.uppercased())-"
        guard code.hasPrefix(prefix), !maker.isEmpty else { return false }
        let name = player.prefix { !"([".contains($0) }
        return [player, String(name)].contains { text in
            let surname = words(text).reversed().first { word in
                !["JR", "SR", "II", "III", "IV"].contains(word) && word.contains(where: \.isLetter)
            }
            let ending = code.dropFirst(prefix.count).filter { $0 != "'" && $0 != "’" }
            return surname.map { ending == $0.filter(\.isLetter) } == true
        }
    }

    /// Free-form list credits are optional. An explicit publication or adapter category must match the set.
    private func matchesPriceSource(_ source: String, adapter: Bool = false) -> Bool {
        let separator = #"(?:^|; )PSA [0-9/]+: |(?:^| · )(?:ungraded|PSA [0-9]+)(?:, PSA [0-9]+)* \("#
        let parts = source.replacingOccurrences(of: #", [0-9]{4}-[0-9]{2}-[0-9]{2}\z"#, with: "", options: .regularExpression)
            .replacingOccurrences(of: separator, with: "\n", options: [.caseInsensitive, .regularExpression])
        let sports: Set<String> = ["baseball", "football", "basketball", "hockey", "soccer",
                                   "racing", "golf", "wrestling", "ufc", "mma"]
        func categories(_ text: String) -> Set<String> {
            sports.intersection(text.split { !$0.isASCII || (!$0.isLetter && !$0.isNumber) }.map(String.init))
        }
        let printed = categories(brand.lowercased())
        return parts.split(separator: "\n").allSatisfy { part in
            let label = part.replacingOccurrences(of: #", [0-9]{4}-[0-9]{2}-[0-9]{2}\)\z"#, with: "", options: .regularExpression)
                .trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
            if !adapter {
                let money = #"\A[+-]?(?:(?:(?:us|ca|au)?\$|usd|cad|aud|eur|gbp|€|£)\s*[+-]?\s*[0-9][0-9.,]*|[0-9]*[.,][0-9]+|[0-9][0-9.,]*\s*(?:usd|cad|aud|eur|gbp))\z"#
                if label.range(of: money, options: .regularExpression) != nil { return false }
            }
            let stated = categories(label)
            return stated.isEmpty || (stated.count == 1 && (printed.isEmpty ? ["baseball"] : printed) == stated)
        }
    }

    /// The last two fields must reproduce the complete publication credit, including a real calendar date.
    private func matchesRawCredit(source: String, date: String) -> Bool {
        let issue = #"\A(?:[A-Z]+ )?(?:price guide|issue) #[1-9][0-9]{0,5}(?: revised)?\z"#
        guard submissionEligible == false, miscut.isEmpty, !cardId.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty,
              priceNote.isEmpty, priceDearest.isEmpty, gradeQuotes.allSatisfy(\.isEmpty),
              player.range(of: #"\A[A-Z][A-Z.'-]*(?: [A-Z][A-Z.'-]*)*\z"#, options: .regularExpression) != nil,
              player.range(of: #"[^A-Z]'|'(?![A-Z])"#, options: .regularExpression) == nil,
              source.utf8.allSatisfy({ $0 < 128 }),
              source.range(of: issue, options: [.caseInsensitive, .regularExpression]) != nil,
              date.range(of: #"\A[1-9][0-9]{3}-[0-9]{2}-[0-9]{2}\z"#, options: .regularExpression) != nil else { return false }
        guard matchesPriceSource(source) else { return false }
        let format = Date.ISO8601FormatStyle().year().month().day()
        guard let day = try? format.parse(date), day <= Date(), format.format(day) == date else { return false }
        let product = "price guide: \(player) #\(cardNumber) (\(source), \(date))"
        return product.utf8.elementsEqual(priceProduct.utf8)
    }

    /// Only the server can verify a current checklist, competing printings and the set's price distribution.
    /// Keep the whole decision attached to its original card, including rungs deliberately left blank.
    private func matchesCaption(_ proof: PriceAuthority, binding: String) -> Bool {
        // The canonical code keeps maker apostrophes and drops them from the surname.
        if cardCode.contains("'") || cardCode.contains("’") {
            let maker = #"\A[\p{L}0-9 .&-]*\p{L}['‘’ʼ]\p{L}[\p{L}0-9 .&-]*\z"#
            let code = #"\A[0-9]{4}(?:-[0-9]{2})?-[A-Z0-9]*[A-Z]'[A-Z][A-Z0-9]*-[0-9]+-[A-Z]+\z"#
            guard proof.role == "exact_raw", brand.range(of: maker, options: .regularExpression) != nil,
                  cardCode.range(of: code, options: .regularExpression) != nil else { return false }
        }
        let fields = ["caption-v1", proof.role, cardId, binding] + boundPriceFields
        guard priceUnconfirmed == false, !unread, (readWarning ?? "").isEmpty,
              !cardId.isEmpty, !binding.isEmpty, !player.isEmpty, !year.isEmpty, matchesPrintedCode,
              cardCode == cardCode.uppercased(),
              fields.count + (proof.role == "exact_raw" ? 2 : 0) == proof.fields.count,
              zip(fields, proof.fields).allSatisfy({ $0.utf8.elementsEqual($1.utf8) }),
              player.rangeOfCharacter(from: CharacterSet(charactersIn: "#|()[]\n\r")) == nil,
              cardNumber.range(of: #"\A[0-9]+\z"#, options: .regularExpression) != nil,
              !priceUngraded.isEmpty,
              ([priceUngraded, priceDearest] + gradeQuotes).allSatisfy({ amount in
                  if amount.isEmpty { return true }
                  guard let value = Double(amount), value > 0, value < 1_000_000_000 else { return false }
                  return amount.range(of: #"\A(?:0|[1-9][0-9]*)\.[0-9]{2}\z"#, options: .regularExpression) != nil
              }) else { return false }

        if proof.role == "exact_raw" {
            return matchesRawCredit(source: proof.fields[fields.count], date: proof.fields[fields.count + 1])
        }
        let prefix = "price guide: \(player) "
        guard priceProduct.hasPrefix(prefix), let split = priceProduct.range(of: " #\(cardNumber) (") else { return false }
        let caption = String(priceProduct[..<split.lowerBound].dropFirst(prefix.count))
        let credit = String(priceProduct[split.upperBound...])
        guard matchesPriceSource(String(credit.dropLast())),
              credit.range(of: #"\A[^()#\[\]\r\n]+(?:\([^()#\[\]\r\n]+\)[^()#\[\]\r\n]*)?\)\z"#,
                           options: .regularExpression) != nil else { return false }
        switch proof.role {
        case "single_caption":
            return priceNote.isEmpty && priceDearest.isEmpty && [
                "(BOYHOOD PHOTO)", "(ALL TIME ALL STAR)", "(HIGHLIGHT)", "(TURN BACK THE CLOCK)",
                "(ALL STAR ROOKIE)", "(ALL STAR ROOKIE) (ROOKIE CARD)",
            ].contains(caption)
        case "single_outlier_omitted":
            let count = #"[0-9]{1,3}(?:,[0-9]{3})*"#
            let amount = #"\$"# + count + #"\.[0-9]{2}"#
            let notice = #"\Athe guide's grade 9 price of "# + amount + " is left out" +
                "(?:, and its PSA 10 price of " + amount + " with it)?: it is " + count +
                #" times the ungraded price \("# + amount + #"\), where a card of this set sells for "# +
                count + #" times in the middle\z"#
            return pricePsa9.isEmpty && pricePsa10.isEmpty && priceDearest.isEmpty &&
                ["(ROOKIE CARD)", "(IN ACTION)", "(ALL TIME ALL STAR)"].contains(caption) &&
                priceNote.range(of: notice, options: .regularExpression) != nil
        case "unique_base":
            let parts = priceNote.components(separatedBy: "; ")
            guard caption == "(ROOKIE CARD)",
                  parts[0].range(of: #"\A(?:[2-9]|[1-9][0-9]+) variations of this card are listed\. Prices are for the base card\z"#,
                                 options: .regularExpression) != nil else { return false }
            if priceDearest.isEmpty { return parts.count == 1 }
            let alternate = "the dearest is \(player) "
            let amount = ", $\(priceDearest) ungraded"
            guard parts.count == 2, parts[1].hasPrefix(alternate), parts[1].hasSuffix(amount),
                  (Double(priceDearest) ?? 0) > (Double(priceUngraded) ?? 0) else { return false }
            let printing = String(parts[1].dropFirst(alternate.count).dropLast(amount.count))
            guard !["(ROOKIE CARD)", "(RC)"].contains(printing), !printing.contains("PHOTO") else { return false }
            return printing.range(of: #"\A\([A-Z]+(?: [A-Z]+)*\)(?: \(ROOKIE CARD\))?\z"#, options: .regularExpression) != nil
        default:
            return false
        }
    }

    /// A cached guide quote can predate server identity holds or survive a change of player.
    /// A card number or common surname cannot identify its printing.
    var hasUnconfirmedPrice: Bool {
        if priceUnconfirmed == true { return true }
        let binding = priceBinding ?? ""
        if priceProduct == "entered by hand" { return priceAuthority != nil || !binding.isEmpty }
        let priced = submissionEligible == true || ([priceUngraded] + gradeQuotes).contains { !$0.isEmpty }
        if hasSharedImage && (priced || !priceProduct.isEmpty) { return true }
        if (productConflict && (priced || !priceProduct.isEmpty)) || priceNote.localizedCaseInsensitiveContains("looked up by its card number alone") ||
            priceNote.localizedCaseInsensitiveContains("Comparison only. Confirm the complete title and printing") ||
            priceNote.localizedCaseInsensitiveContains("prices are for the cheapest") { return true }
        if !binding.isEmpty && !matchesPriceBinding(binding) { return true }
        if let priceAuthority { return !matchesCaption(priceAuthority, binding: binding) }
        if priceProduct.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            if guideScenarioOnly && priceBinding == nil { return false }
            // Old compact comparisons omitted listing and identity columns together.
            let identified = priceBinding != nil || !cardCode.isEmpty || !player.isEmpty || !brand.isEmpty || !cardNumber.isEmpty
            return identified && priced
        }
        guard [cardCode, player, year, brand, cardNumber].allSatisfy({
            !$0.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
        }), !unread, matchesPrintedCode else { return true }
        let prefix = "price guide: "
        // Compare the printed title and number, excluding the optional source credit.
        let product: Substring
        if priceProduct.hasPrefix(prefix) {
            product = priceProduct.dropFirst(prefix.count)
        } else if !binding.isEmpty, priceProduct.hasPrefix("PriceCharting API: "),
                  let separator = priceProduct.range(of: " — ") {
            let console = priceProduct[..<separator.lowerBound].dropFirst("PriceCharting API: ".count)
            guard matchesPriceSource(String(console), adapter: true) else { return true }
            product = priceProduct[separator.upperBound...]
        } else { return true }
        // Some printed titles include their own number, such as "TEAM CARD #1".
        // Search past that complete title, never inside it or the optional source credit.
        let search = product.hasPrefix(player + " #") ? product.dropFirst(player.count) : product
        guard let split = search.range(of: " #") else { return true }
        let numberAndCredit = product[split.upperBound...]
        let number = numberAndCredit.components(separatedBy: " (")[0]
        guard GuideSet.numberKey(number) == GuideSet.numberKey(cardNumber) else { return true }
        if priceProduct.hasPrefix(prefix) {
            // The number must end here, apart from one complete source credit.
            // A reference like (Catalogue #7) is not a second set number.
            let credit = numberAndCredit.dropFirst(number.count)
            let source = #"\A \((?:(?:[^()#\r\n]|\([^()#\r\n]+\))+|(?i:catalog(?:ue)?) #[0-9]+)\)\z"#
            guard number.range(of: #"\A[^#()\s]+\z"#, options: .regularExpression) != nil,
                  credit.isEmpty || (!credit.dropFirst(2).dropLast().trimmingCharacters(in: .whitespacesAndNewlines).isEmpty &&
                                    matchesPriceSource(String(credit.dropFirst(2).dropLast())) &&
                                    credit.range(of: source, options: .regularExpression) != nil) else { return true }
        }
        let title = String(product[..<split.lowerBound])
        if title == player { return false }
        func key(_ name: String) -> String {
            name.folding(options: [.caseInsensitive, .diacriticInsensitive], locale: Locale(identifier: "en_US_POSIX"))
                .filter { $0.isLetter || $0.isNumber }
        }
        let name = key(player)
        guard !name.isEmpty else { return true }
        if key(title) == name { return false }
        // A server-confirmed listing can append a subset, photo credit or rookie label.
        // Never drop a qualification from the card or silently select the cheapest printing.
        guard priceUnconfirmed == false, let label = title.firstIndex(where: { "([".contains($0) }) else { return true }
        // The local guide can describe a single numbered card with an extra caption.
        // Require the server's bound quote and the literal, complete checklist name and number.
        let caption = String(title[label...])
        if caption == "(ROOKIE CARD)" || caption == "(IN ACTION)" {
            guard !binding.isEmpty, priceProduct.hasPrefix(prefix), priceNote.isEmpty, priceDearest.isEmpty,
                  title[..<label] == player + " ", number == cardNumber else { return true }
            return false
        }
        let suffix = key(caption)
        return key(String(title[..<label])) != name || !["base", "rc", "rookie", "allstar", "photocredit"].contains(suffix)
    }

    internal var gradeQuotes: [String] {
        [pricePsa1, pricePsa2, pricePsa3, pricePsa4, pricePsa5,
         pricePsa6, pricePsa7, pricePsa8, pricePsa9, pricePsa10]
    }

    /// A personal valuation belongs in collection totals, never in a field labelled Raw.
    var rawQuoteAmount: Double? {
        guard !hasUnconfirmedPrice, let raw = CardLogic.amount(priceUngraded), CardLogic.cents(raw) != nil, raw > 0 else { return nil }
        return raw
    }

    private var verifiedProbabilities: [Double]? {
        guard let grade = aiGradeNumber, (1...10).contains(grade), aiProbMap.count == 10 else { return nil }
        let p = (1...10).compactMap { aiProbMap[String($0)] }
        guard p.count == 10, p.allSatisfy({ (0...1).contains($0) }),
              abs(p.reduce(0, +) - 1) <= 0.000501, p[grade - 1] == p.max() else { return nil }
        return p
    }

    internal func modelShare(_ includes: (Int) -> Bool) -> Double? {
        guard let p = verifiedProbabilities else { return nil }
        var mass = 0.0, missing = false
        for (index, weight) in p.enumerated() where weight > 0 {
            if includes(index + 1) { mass += weight }
            else { missing = true }
        }
        return missing ? min(mass / p.reduce(0, +), Double(1).nextDown) : 1
    }

    var modelAboveLimit: Bool {
        if aiEV?.aboveLimit == true { return true }
        guard let ceiling = priceCeiling else { return false }
        return aiProbabilities.enumerated().contains { $0.offset + 1 > ceiling && $0.element > 0 }
    }

    /// Inspect every positive outcome. A missing price can be too small to affect even the
    /// last bit of floating-point coverage. Keep that case distinct from a complete ladder.
    var exactModelCoverage: Double? {
        guard !pendingPriceEvidence, !hasUnconfirmedPrice, !productConflict else { return nil }
        let prices = gradeQuotes
        let coverage = modelShare { (CardLogic.cents(CardLogic.amount(prices[$0 - 1])) ?? 0) > 0 }
        return coverage == 1 && aiEV?.fullyQuoted == false ? nil : coverage
    }

    /// Recheck the cached model result against current prices and the library fee. A selected
    /// grade comparison is separate and may still be useful when this verification fails.
    var supportedAIValue: AIGradeValue? {
        guard var ev = aiEV, submissionEligible != false, !modelAboveLimit, exactModelCoverage == 1,
              let p = verifiedProbabilities, let raw = CardLogic.cents(rawQuoteAmount),
              let fee = currentFee ?? reviewSummary?.comparison?.fee, fee >= 0,
              CardLogic.cents(ev.fee) == fee else { return nil }
        let total = p.reduce(0, +)
        guard ev.pCovered == 1 || (ev.fullyQuoted == nil && abs(ev.pCovered - total) < 1e-8) else { return nil }
        let personal = CardLogic.cents(CardLogic.amount(value)) ?? 0
        let basis = personal > 0 ? personal : raw
        guard CardLogic.cents(ev.rawValue) == basis else { return nil }
        var weighted = Decimal.zero, mass = Decimal.zero
        var profitableGrades = Set<Int>()
        let prices = gradeQuotes
        for (index, probability) in p.enumerated() where probability > 0 {
            guard let price = CardLogic.cents(CardLogic.amount(prices[index])),
                  let weight = Decimal(string: String(probability), locale: Locale(identifier: "en_US_POSIX")),
                  weight > 0 else { return nil }
            weighted += weight * Decimal(price)
            mass += weight
            if price > fee + basis { profitableGrades.insert(index + 1) }
        }
        var average = weighted / mass, rounded = Decimal.zero
        NSDecimalRound(&rounded, &average, 0, .plain)
        guard let sale = CardLogic.cents(ev.expectedValue), rounded == Decimal(sale),
              CardLogic.cents(ev.expectedNet) == sale - fee - basis else { return nil }
        ev.pCovered = 1
        ev.pProfitable = modelShare(profitableGrades.contains) ?? 0
        ev.p8Plus = modelShare { $0 >= 8 } ?? 0
        ev.p9Plus = modelShare { $0 >= 9 } ?? 0
        return ev
    }

    /// The model's weighted scenario can use a different starting amount than the exact-grade comparison.
    var modelPriceBasis: String? {
        guard !aiGradingPaused, let raw = rawQuoteAmount, let basis = aiEV?.rawValue else { return nil }
        if (!aiProbMap.isEmpty || aiEV?.fullyQuoted != nil) && supportedAIValue == nil { return nil }
        if let personal = CardLogic.amount(value), personal > 0, personal == basis { return "your value" }
        return raw == basis ? "the raw quote" : nil
    }

    /// Legacy guide-only examples contain precomputed scenarios, sometimes without a selected grade.
    /// They may inform a hypothetical comparison, never an individual submission payout.
    var guideScenarioOnly: Bool {
        submissionEligible == nil && frontFile.isEmpty && backFile.isEmpty && gradeReview == nil &&
            ownGrade.isEmpty && aiGrade.isEmpty && backingSites == nil && backingReview == nil
    }

    internal var selectedPriceGrade: Int? {
        let own = ownGrade.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let n = own.isEmpty ? aiGradeNumber : Int(own), (1...10).contains(n) else { return nil }
        return n
    }

    internal var priceCeiling: Int? {
        [Int(scanGrade), gradeReview?.ceiling, gradeReview?.evidenceLimit, Int(conditionGrade), Int(centringGrade)]
            .compactMap { $0 }.min()
    }

    /// Missing image columns do not make a measured card a manual comparison.
    internal var incompleteScanPair: Bool {
        let front = frontFile.trimmingCharacters(in: .whitespacesAndNewlines)
        let back = backFile.trimmingCharacters(in: .whitespacesAndNewlines)
        if !front.isEmpty && !back.isEmpty { return front == back }
        return !front.isEmpty || !back.isEmpty || !frontOriginal.isEmpty || !backOriginal.isEmpty ||
            !scanGrade.isEmpty || !cornersSeen.isEmpty || !backCornersSeen.isEmpty || !conditionGrade.isEmpty ||
            !centeringWorst.isEmpty || gradeReview?.ceiling != nil || gradeReview?.frontCorners != nil ||
            gradeReview?.backCorners != nil || backingSites?.isEmpty == false
    }

    /// Only an exact, server-approved hand comparison may survive with no scans.
    var standaloneOwnerQuote: Bool {
        guard (gradingStatus ?? "").isEmpty, miscut.isEmpty, !hasUnconfirmedPrice, !hasSharedImage,
              priceProduct == "entered by hand", submissionEligible == true, priceUnconfirmed == false,
              let grade = Int(ownGrade), (1...10).contains(grade), exactQuote(at: grade, higher: false),
              !automaticGradingPaused, !CardLogic.isRescan(self), !backingHeld,
              !incompleteScanPair, aiProbMap.isEmpty, aiEV == nil else { return false }
        if let review = gradeReview {
            guard review.action == "rescan", review.aiPaused == true, !review.conflict,
                  review.level == "unrated", review.prediction == nil, review.edgeStatus == "pending",
                  review.edgeCeilings.isEmpty, review.dpi == nil, review.evidenceLimit == nil,
                  review.explanation?.factors.contains(where: { $0.binding || $0.limit != nil }) != true
            else { return false }
        }
        return [frontFile, backFile, dpi, cardSize, loadID ?? "", imageRevision ?? "", aiGrade, aiExpected, aiModel,
                edgeReview, cornerTipReview, conditionNote, cornerWear,
                borderMarks, centeringLeftRight, centeringTopBottom, centringGrade].allSatisfy { $0.isEmpty }
    }

    internal var pendingPriceEvidence: Bool {
        if standaloneOwnerQuote { return false }
        if frontFile.isEmpty && backFile.isEmpty && !guideScenarioOnly { return true }
        if aiGradingPaused || CardLogic.isRescan(self) || incompleteScanPair { return true }
        for count in [cornersSeen, backCornersSeen] where !count.isEmpty && Int(count) != 4 { return true }
        if let review = gradeReview {
            if !["clear", "stable"].contains(review.edgeStatus) { return true }
            if let front = review.frontCorners, front != 4 { return true }
            if let back = review.backCorners, back != 4 { return true }
        }
        if let backingSites, measuredBackingCount != 8 {
            // A compact legacy row may carry an empty column instead of any named backing sites.
            guard backingSites.isEmpty, submissionEligible == true, frontOriginal.isEmpty, backOriginal.isEmpty,
                  gradeReview?.frontCorners == 4, gradeReview?.backCorners == 4 else { return true }
        }
        // Only a new server can validate an omitted list of named sites on a measured scan.
        if submissionEligible == nil && (!frontFile.isEmpty || !backFile.isEmpty) &&
            (gradeReview != nil || !scanGrade.isEmpty || !cornersSeen.isEmpty || backingSites != nil) {
            return measuredBackingCount != 8 || gradeReview?.frontCorners != 4 || gradeReview?.backCorners != 4
        }
        return false
    }

    private func exactQuote(at grade: Int, higher: Bool) -> Bool {
        guard (1...10).contains(grade), grade <= (priceCeiling ?? 10),
              Int(higher ? longGrade : judgedGrade) == grade,
              let price = CardLogic.amount(gradeQuotes[grade - 1]), CardLogic.cents(price) != nil, price > 0 else { return false }
        return CardLogic.amount(higher ? longPrice : judgedPrice) == price
    }

    /// Eligibility is independent of a raw comparison. A priced owner grade can still lack a raw quote.
    var hasSubmissionQuote: Bool {
        guard !hasUnconfirmedPrice, submissionEligible != false, !pendingPriceEvidence,
              (gradingStatus ?? "").isEmpty || (gradingStatus == "returned" && triage == "submit"),
              let grade = selectedPriceGrade else { return false }
        return exactQuote(at: grade, higher: false)
    }

    private func supportedGain(higher: Bool) -> Double? {
        guard !hasUnconfirmedPrice, !aiGradingPaused || standaloneOwnerQuote,
              let amount = CardLogic.amount(higher ? longGain : gradingGain), amount.isFinite else { return nil }
        if guideScenarioOnly { return amount }
        guard hasSubmissionQuote, rawQuoteAmount != nil, comparisonAgrees, let selected = selectedPriceGrade else { return nil }
        if higher && (standaloneOwnerQuote || !exactQuote(at: selected + 1, higher: true)) { return nil }
        if let fee = currentFee ?? reviewSummary?.comparison?.fee, let raw = rawQuoteAmount,
           let price = CardLogic.amount(higher ? longPrice : judgedPrice) {
            guard fee >= 0, let sale = CardLogic.cents(price), let basis = CardLogic.cents(raw),
                  CardLogic.cents(amount) == sale - basis - fee
            else { return nil }
        }
        return amount
    }

    var gradingGainAmount: Double? { supportedGain(higher: false) }
    var longGainAmount: Double? { supportedGain(higher: true) }
    var submissionGainAmount: Double? { guideScenarioOnly ? nil : gradingGainAmount }
    internal var supportedAdvice: Bool {
        supportsAdvice(checkTarget: false)
    }

    private func supportsAdvice(checkTarget: Bool) -> Bool {
        guard !productConflict, (gradingStatus ?? "").isEmpty, !standaloneOwnerQuote else { return false }
        if !ownGrade.isEmpty || guideScenarioOnly { return true }
        if aiEV == nil && aiProbMap.isEmpty && priceProduct.isEmpty && priceBinding == nil { return true }
        guard let estimate = supportedAIValue else { return false }
        if !checkTarget { return true }
        guard let cents = CardLogic.cents(estimate.expectedNet), cents > 0 else { return false }
        return currentTarget.map { cents >= $0 } ?? true
    }

    var meetsGradingTarget: Bool {
        guard worthGrading, supportsAdvice(checkTarget: true), let gain = CardLogic.cents(gradingGainAmount)
        else { return false }
        return currentTarget.map { gain >= $0 } ?? true
    }
    var meetsHigherTarget: Bool {
        guard longShot, supportedAdvice, let gain = CardLogic.cents(longGainAmount),
              currentTarget.map({ gain >= $0 }) ?? true else { return false }
        if ownGrade.isEmpty, let target = currentTarget, let selected = CardLogic.cents(gradingGainAmount),
           selected >= target { return false }
        if let limit = priceCeiling { return Int(longGrade).map { $0 <= limit } == true }
        return true
    }

    /// An older aggregate can include a ceiling price, another player's estimate or a paused scan.
    internal var unreliableSubmission: Bool {
        if hasGradingConflict { return true }
        if hasUnconfirmedPrice && priceUnconfirmed != true { return true }
        if submissionEligible != nil && priceUnconfirmed != nil {
            return (submissionEligible == true && !hasSubmissionQuote) ||
                (!gradingGain.isEmpty && submissionGainAmount == nil)
        }
        if hasUnconfirmedPrice { return true }
        if guideScenarioOnly { return !scanGrade.isEmpty }
        return !hasSubmissionQuote || rawQuoteAmount == nil || !comparisonAgrees
    }

    /// The AI grader has graded the card.
    var hasAIGrade: Bool { !aiGradingPaused && !aiGrade.isEmpty }

    /// The grade that the AI grader holds most likely, 1 to 10; `nil` when it has not graded the card.
    var aiGradeNumber: Int? { aiGradingPaused ? nil : Int(aiGrade.trimmingCharacters(in: .whitespacesAndNewlines)) }

    /// The grade that the AI grader expects on average; `nil` when it has not graded the card.
    var aiExpectedGrade: Double? { aiGradingPaused ? nil : CardLogic.amount(aiExpected) }

    /// How likely the AI grader holds each grade from 1 to 10 (0 to 1), in that order; empty when it has not graded the card.
    var aiProbabilities: [Double] {
        guard !aiGradingPaused, !aiProbMap.isEmpty, aiProbMap.values.allSatisfy({ (0...1).contains($0) }) else { return [] }
        let p = (1 ... 10).map { aiProbMap[String($0)] ?? 0 }
        guard p.contains(1), p.filter({ $0 > 0 }).count > 1 else { return p }
        return p.map { min($0, Double(1).nextDown) }
    }
}
