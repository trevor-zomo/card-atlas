import Foundation

public enum CardFilter: String, CaseIterable, Identifiable, Sendable {
    case all = ""
    case opportunities = "opportunities"
    case submitQueue = "submit_queue"
    case rescanQueue = "rescan_queue"
    case highSeries = "high_series"
    case rookiesAndHOF = "rookies_hof"
    case variations = "variations"
    case aside = "aside"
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
    case rescans = "rescans"

    public var id: String { rawValue }

    public var label: String {
        switch self {
        case .all: "All cards"
        case .opportunities: "Top Opportunities"
        case .submitQueue: "PSA Submit Queue"
        case .rescanQueue: "600 dpi Rescan Queue"
        case .highSeries: "High Series / SP"
        case .rookiesAndHOF: "Rookies & HOF"
        case .variations: "Variations & Errors"
        case .aside: "To set aside"
        case .kept: "Kept apart"
        case .review: "Needs a look"
        case .unread: "Not read yet"
        case .unidentified: "Not identified"
        case .top: "Looks like a 9 or 10"
        case .worth: "Worth grading"
        case .longshot: "Pays only in a top grade"
        case .alert: "On the watchlist"
        case .undecided: "Possible duplicates"
        case .priced: "Has prices"
        case .novalue: "No value of my own"
        case .graded: "Has a grade of my own"
        case .ungraded: "No grade of my own"
        case .rescans: "Rescans (hidden elsewhere)"
        }
    }
}

public enum CardSort: String, CaseIterable, Identifiable, Sendable {
    case scan = "scan"
    case newest = "newest"
    case opportunity = "opportunity"
    case value = "value"
    case gradingGain = "psa10"
    case player = "player"
    case year = "year"
    case grade = "grade"
    case centeringBest = "centering_best"
    case centeringWorst = "centering"

    public var id: String { rawValue }

    public var label: String {
        switch self {
        case .scan: "Scan order"
        case .newest: "Newest stack first"
        case .opportunity: "Opportunity score, highest first"
        case .value: "Value, highest first"
        case .gradingGain: "Gain from grading, highest first"
        case .player: "Player"
        case .year: "Year"
        case .grade: "Grade, highest first"
        case .centeringBest: "Centring, best first"
        case .centeringWorst: "Centring, worst first"
        }
    }
}

public struct ValueLadderStep: Identifiable, Sendable, Equatable {
    public var id: String
    public var grade: Int?
    public var label: String
    public var price: Double
    public var netGain: Double?
    public var isJudgedTarget: Bool
    public var isUpsideTarget: Bool
    public var isAchievableByScan: Bool

    public init(
        id: String,
        grade: Int?,
        label: String,
        price: Double,
        netGain: Double?,
        isJudgedTarget: Bool,
        isUpsideTarget: Bool,
        isAchievableByScan: Bool
    ) {
        self.id = id
        self.grade = grade
        self.label = label
        self.price = price
        self.netGain = netGain
        self.isJudgedTarget = isJudgedTarget
        self.isUpsideTarget = isUpsideTarget
        self.isAchievableByScan = isAchievableByScan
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
        self.cardNumbers = cardNumbers
        self.label = label ?? name
    }

    public func matches(_ card: Card) -> Bool {
        if let ids = cardIds {
            return ids.contains(card.cardId)
        }
        guard card.year == year, card.brand.uppercased() == brand.uppercased() else {
            return false
        }
        if let numbers = cardNumbers {
            return numbers.contains(card.cardNumber.uppercased())
        }
        return true
    }
}

public enum CardLogic {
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
        card.duplicate == "rescan"
    }

    public static func isUndecidedDuplicate(_ card: Card) -> Bool {
        !card.sameAs.isEmpty && card.duplicate.isEmpty
    }

    public static func worth(_ card: Card) -> Double {
        if let v = Double(card.value), v > 0 { return v }
        if let p = Double(card.priceUngraded), p > 0 { return p }
        return 0
    }

    public static func bestPricedGrade(_ card: Card) -> Int? {
        if let p = Double(card.pricePsa10), p > 0 { return 10 }
        if let p = Double(card.pricePsa9), p > 0 { return 9 }
        if let p = Double(card.pricePsa8), p > 0 { return 8 }
        if let p = Double(card.pricePsa7), p > 0 { return 7 }
        if let p = Double(card.pricePsa6), p > 0 { return 6 }
        return nil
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

    private static func scanAchievableCeiling(for card: Card) -> Int {
        let inferredCentering: Int? = {
            if let cg = Int(card.centringGrade) { return cg }
            guard let worst = Double(card.centeringWorst), worst > 0 else { return nil }
            if worst <= 60 { return 10 }
            if worst <= 65 { return 9 }
            if worst <= 70 { return 8 }
            if worst <= 75 { return 7 }
            if worst <= 80 { return 6 }
            if worst <= 85 { return 5 }
            return 4
        }()
        let limits = [
            Int(card.scanGrade),
            inferredCentering,
            Int(card.conditionGrade),
        ].compactMap { $0 }
        return limits.min() ?? 10
    }

    public static func valueLadder(for card: Card, settings: LibrarySettings) -> [ValueLadderStep] {
        var steps: [ValueLadderStep] = []
        let totalCost = costs(card, settings: settings)
        let judgedTarget = Int(card.judgedGrade)
        let upsideTarget = Int(card.upsideGrade) ?? Int(card.longGrade)
        let maxScanGrade = scanAchievableCeiling(for: card)

        if let rawPrice = Double(card.priceUngraded), rawPrice > 0 {
            steps.append(ValueLadderStep(
                id: "raw",
                grade: nil,
                label: "Raw",
                price: rawPrice,
                netGain: nil,
                isJudgedTarget: false,
                isUpsideTarget: false,
                isAchievableByScan: true
            ))
        }

        func priceForGrade(_ grade: Int, field: String) -> Double? {
            if let p = Double(field), p > 0 { return p }
            if judgedTarget == grade, let p = Double(card.judgedPrice), p > 0 { return p }
            if Int(card.upsideGrade) == grade, let p = Double(card.upsidePrice), p > 0 { return p }
            if Int(card.longGrade) == grade, let p = Double(card.longPrice), p > 0 { return p }
            return nil
        }

        let gradedEntries: [(Int, String)] = [
            (6, card.pricePsa6),
            (7, card.pricePsa7),
            (8, card.pricePsa8),
            (9, card.pricePsa9),
            (10, card.pricePsa10),
        ]

        for (grade, field) in gradedEntries {
            guard let price = priceForGrade(grade, field: field) else { continue }
            steps.append(ValueLadderStep(
                id: "psa\(grade)",
                grade: grade,
                label: "PSA \(grade)",
                price: price,
                netGain: price - totalCost,
                isJudgedTarget: judgedTarget == grade,
                isUpsideTarget: upsideTarget == grade,
                isAchievableByScan: grade <= maxScanGrade
            ))
        }

        return steps
    }

    public static func hasAnyPrice(_ card: Card) -> Bool {
        bestPricedGrade(card) != nil || (Double(card.priceUngraded) ?? 0) > 0
    }

    public static func costs(_ card: Card, settings: LibrarySettings) -> Double {
        (Double(card.priceUngraded) ?? 0) + settings.fee
    }

    public static func gain(_ card: Card, settings: LibrarySettings) -> Double? {
        guard let judged = Double(card.judgedPrice), judged > 0 else { return nil }
        return judged - costs(card, settings: settings)
    }

    public static func isWorthGrading(_ card: Card, settings: LibrarySettings) -> Bool {
        guard let g = gain(card, settings: settings) else { return false }
        return g >= settings.minGain
    }

    public static func longShotGain(_ card: Card, settings: LibrarySettings) -> Double? {
        guard let price = Double(card.longPrice), price > 0 else { return nil }
        return price - costs(card, settings: settings)
    }

    public static func isLongShot(_ card: Card, settings: LibrarySettings) -> Bool {
        guard !isWorthGrading(card, settings: settings),
              let g = longShotGain(card, settings: settings) else {
            return false
        }
        return g >= settings.minGain
    }

    public static func needsLook(_ card: Card) -> Bool {
        card.status == "needs_review" || (card.cardCode.isEmpty && !card.identifyNote.isEmpty)
    }

    public static func isUnread(_ card: Card) -> Bool {
        card.cardCode.isEmpty && card.identifyNote.isEmpty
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
        "\(card.batch)|\(card.scannedAt)"
    }

    public static func scanEstimateLabel(_ card: Card) -> String? {
        guard let n = Int(card.scanGrade) else { return nil }
        return n >= 10 ? "looks 9\u{2013}10" : "looks \(n)"
    }

    public static func allowsGradeText(_ grade: String) -> String {
        (Int(grade) ?? 0) >= 10 ? "a 10" : "a PSA \(grade)"
    }

    public static func scanLimitsText(_ card: Card) -> String {
        var parts: [String] = []
        if let cg = Int(card.centringGrade), cg < 10, let cw = Int(card.centeringWorst) {
            parts.append("centring \(cw)/\(100 - cw)")
        }
        if !card.conditionNote.isEmpty {
            parts.append(card.conditionNote)
        }
        return parts.isEmpty ? "nothing found on the scan" : parts.joined(separator: "; ")
    }

    public static func displayTitle(_ card: Card) -> String {
        card.player.isEmpty ? card.cardId : card.player
    }

    public static func displaySubtitle(_ card: Card) -> String {
        let parts = [
            card.year.isEmpty ? nil : card.year,
            card.brand.isEmpty ? nil : card.brand,
            card.cardNumber.isEmpty ? nil : "#\(card.cardNumber)",
        ].compactMap { $0 }
        return parts.isEmpty ? card.cardId : parts.joined(separator: " ")
    }

    public static func shortScannedAt(_ scannedAt: String) -> String {
        guard scannedAt.count >= 16 else { return scannedAt }
        return String(scannedAt.prefix(16)).replacingOccurrences(of: "T", with: " ")
    }

    public static func filterAndSort(
        cards: [Card],
        search: String,
        batch: String,
        filter: CardFilter,
        sort: CardSort,
        activeSet: ActiveSetFilter?,
        settings: LibrarySettings
    ) -> [Card] {
        let words = search
            .lowercased()
            .split(whereSeparator: { $0.isWhitespace })
            .map { word -> String in
                let s = String(word)
                return s.hasPrefix("#") ? String(s.dropFirst()) : s
            }
            .filter { !$0.isEmpty }

        var result = cards.filter { card in
            if filter != .rescans && isRescan(card) { return false }
            if !batch.isEmpty && card.batch != batch { return false }
            if let setFilter = activeSet, !setFilter.matches(card) { return false }

            let matchesFilter: Bool = switch filter {
            case .all: true
            case .opportunities: card.opportunityScore >= 30
            case .submitQueue: triageStatus(of: card) == .submit
            case .rescanQueue: triageStatus(of: card) == .rescan600
            case .highSeries:
                card.scarcityTags.contains { tag in
                    tag == "High Series SP"
                        || tag.localizedCaseInsensitiveContains("high series")
                        || tag.localizedCaseInsensitiveContains("short print")
                }
            case .rookiesAndHOF:
                card.scarcityTags.contains { tag in
                    tag == "Rookie"
                        || tag == "Hall of Fame"
                        || tag == "All-Time Icon"
                        || tag.localizedCaseInsensitiveContains("rookie")
                        || tag.localizedCaseInsensitiveContains("hall of fame")
                        || tag.localizedCaseInsensitiveContains("hof")
                        || tag.localizedCaseInsensitiveContains("all-time icon")
                } || card.category.localizedCaseInsensitiveContains("rookie")
            case .variations:
                card.scarcityTags.contains { tag in
                    tag == "Variation / Error"
                        || tag.localizedCaseInsensitiveContains("variation")
                        || tag.localizedCaseInsensitiveContains("error")
                } || !card.variationHint.isEmpty
                    || (Double(card.priceDearest) ?? 0) > 0
                    || card.category.localizedCaseInsensitiveContains("error")
            case .aside: isToSetAside(card)
            case .kept: card.keptApart == "yes"
            case .review: needsLook(card)
            case .unread: isUnread(card)
            case .unidentified: card.cardCode.isEmpty
            case .top: (Int(card.scanGrade) ?? 0) >= 9
            case .worth: isWorthGrading(card, settings: settings)
            case .longshot: isLongShot(card, settings: settings)
            case .alert: !watchedAlert(card).isEmpty
            case .undecided: isUndecidedDuplicate(card)
            case .priced: hasAnyPrice(card)
            case .novalue: card.value.isEmpty
            case .graded: !card.ownGrade.isEmpty
            case .ungraded: card.ownGrade.isEmpty
            case .rescans: isRescan(card)
            }
            guard matchesFilter else { return false }

            if words.isEmpty { return true }
            let haystack = [
                card.cardId, card.cardCode, card.cardNumber, card.player,
                card.playerPosition, card.team, card.brand, card.year,
                card.category, card.rarity, card.note,
                card.opportunityReason, card.variationHint,
                card.scarcityTags.joined(separator: " "),
            ].map { $0.lowercased() }
            return words.allSatisfy { word in
                haystack.contains { $0.contains(word) }
            }
        }

        switch sort {
        case .scan:
            break
        case .newest:
            result.sort { a, b in
                if a.scannedAt != b.scannedAt { return a.scannedAt > b.scannedAt }
                return a.position < b.position
            }
        case .opportunity:
            result.sort { a, b in
                if a.opportunityScore != b.opportunityScore {
                    return a.opportunityScore > b.opportunityScore
                }
                return worth(a) > worth(b)
            }
        case .value:
            result.sort { worth($0) > worth($1) }
        case .gradingGain:
            func tier(_ c: Card) -> Int {
                if isWorthGrading(c, settings: settings) { return 3 }
                if isLongShot(c, settings: settings) { return 2 }
                if gain(c, settings: settings) != nil || longShotGain(c, settings: settings) != nil { return 1 }
                return 0
            }
            func score(_ c: Card) -> Double {
                if isWorthGrading(c, settings: settings) { return gain(c, settings: settings) ?? -1e9 }
                if isLongShot(c, settings: settings) { return longShotGain(c, settings: settings) ?? -1e9 }
                return gain(c, settings: settings) ?? longShotGain(c, settings: settings) ?? -1e9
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
            func g(_ c: Card) -> Int { Int(c.ownGrade) ?? Int(c.scanGrade) ?? 0 }
            result.sort { g($0) > g($1) }
        case .centeringBest:
            result.sort { a, b in
                let ca = Int(a.centeringWorst) ?? 0
                let cb = Int(b.centeringWorst) ?? 0
                if ca == 0 && cb == 0 { return false }
                if ca == 0 { return false }
                if cb == 0 { return true }
                return ca < cb
            }
        case .centeringWorst:
            result.sort { (Int($0.centeringWorst) ?? 0) > (Int($1.centeringWorst) ?? 0) }
        }

        return result
    }
}
