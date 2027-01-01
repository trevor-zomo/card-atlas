import Foundation

// Finds a photographed card in the lists that the phone keeps (see OfflineGuide.swift), from the
// text that was read on it. A photo seldom says everything: the front of most of these cards has
// the name and the team, and neither the year nor the card number, and the same player is in up
// to thirteen of the sets. So the answer is a list of candidates, the best first, and it says how
// far it can be trusted. Only a card number together with the name makes it sure.

/// How far an answer can be trusted.
public enum GuideConfidence: String, Sendable, Equatable {
    /// The card number and the name were both read, and one card of the lists has both.
    case sure
    /// One card stands out, by more than its name: it is still a guess.
    case likely
    /// Several cards fit (or one, by its name alone): the owner picks.
    case unsure
    /// Nothing of the lists fits what was read.
    case none
}

/// What speaks for a candidate.
public struct GuideEvidence: Sendable, Equatable {
    public enum Name: Sendable, Equatable {
        /// The card's name was read as the list has it.
        case exact
        /// The card's name was read but for a letter or two.
        case close
        /// A name that the card lists was read (a card of several players): how many of how many.
        case listed(Int, Int)
        /// Only the surname was read, as on a back that prints the full first names.
        case surname
        /// A team's own card: its front names the team and its manager.
        case team
        /// The numbers in the list, distinct from the number of the checklist itself.
        case checklist
        case none
    }

    public enum Number: Sendable, Equatable {
        /// The card's number stands on the back as a card number does: beside the card's name,
        /// or large in a corner.
        case printed
        /// The printed number belongs to several players. The suffix in the
        /// checklist distinguishes the cards but does not appear on the scan.
        case shared(String)
        /// The card's number is among the figures on the back: it may be one of the statistics.
        case seen
        /// A back was read, with figures, and the card's number is not among them.
        case absent
        /// No back was read.
        case unknown
    }

    public enum Year: Sendable, Equatable {
        /// The copyright line names the set's year.
        case printed
        /// The last season on the back is the year before the set's: as it is on a card of that set.
        case fits
        /// The latest year on the back is the set's own year.
        case possible
        /// The years on the back are another set's.
        case conflict
        case unknown
    }

    public enum Maker: Sendable, Equatable {
        case agrees
        case conflict
        case unknown
    }

    public var name: Name = .none
    public var number: Number = .unknown
    public var year: Year = .unknown
    public var maker: Maker = .unknown
    /// The set is the one that the owner said they are looking through.
    public var lookingThrough: Bool = false
    /// How much the photo looks like the owner's own cards of the set, from 0 to 1; `nil` when
    /// the owner has no cards of it to compare with.
    public var likeness: Double?
}

public struct GuideCandidate: Identifiable, Sendable, Equatable {
    public var setId: String
    public var year: String
    public var brand: String
    public var card: GuideCard
    public var evidence: GuideEvidence
    public var score: Double
    /// The candidate next to this one is the same card of the same year in the other size (1975
    /// Topps and 1975 Topps Mini): a photo does not show which of the two it is.
    public var sizeTwin: Bool

    public var id: String { "\(setId)|\(GuideSet.numberKey(card.number))" }
    public var setTitle: String { SetInventory.title(year: year, brand: brand) }

    /// Why this card, in a few plain words.
    public var reasons: [String] {
        var said: [String] = []
        switch evidence.name {
        case .exact: said.append("name read")
        case .close: said.append("name read, but for a letter")
        case .listed(let found, let of): said.append(found == of ? "its names read" : "\(found) of its \(of) names read")
        case .surname: said.append("surname read")
        case .team: said.append("team card heading")
        case .checklist: said.append("checklist series")
        case .none: break
        }
        switch evidence.number {
        case .printed: said.append("number \(card.number) read")
        case .shared(let number): said.append("printed #\(number) is shared by several cards")
        case .seen: said.append("\(card.number) is among the figures on the back")
        case .absent: said.append("number \(card.number) not found on the back")
        case .unknown: break
        }
        switch evidence.year {
        case .printed: said.append("printed \(year)")
        case .fits: said.append("the seasons on the back fit \(year)")
        case .possible: said.append("\(year) is on the back")
        case .conflict: said.append("the years on the back are another set's")
        case .unknown: break
        }
        switch evidence.maker {
        case .agrees: said.append("maker read")
        case .conflict: said.append("another maker is printed on it")
        case .unknown: break
        }
        if evidence.lookingThrough { said.append("the set you are looking through") }
        if let likeness = evidence.likeness, likeness >= GuideMatcher.likenessThatCounts {
            said.append("looks like your cards of this set")
        }
        return said
    }
}

public struct GuideMatch: Sendable, Equatable {
    public var confidence: GuideConfidence
    /// The cards that fit, the best first. With `.sure` and `.likely` the first is the answer
    /// (and the one after it too, when it is its twin in the other size).
    public var candidates: [GuideCandidate]
    /// What was read, for when nothing fits: the line most like a name, the card number, the year and the maker.
    public var readName: String
    public var readNumber: String
    public var readYear: String
    public var readMaker: String
    /// What would make the answer sure, or why nothing was found; "" when it is sure.
    public var note: String
    public var isChecklist: Bool = false
    var isTeamRecords = false
    public var conflictingFaces: Bool = false
    public var needsSeriesReview: Bool = false
    var needsPrintingReview = false

    public static let nothing = GuideMatch(
        confidence: .none, candidates: [], readName: "", readNumber: "", readYear: "", readMaker: "", note: ""
    )

    /// The cards that the answer names: the first candidate and, when it has one, its twin in the other size.
    public var answer: [GuideCandidate] {
        guard let first = candidates.first else { return [] }
        if first.sizeTwin, candidates.count > 1, candidates[1].sizeTwin,
           GuideSet.numberKey(candidates[1].card.number) == GuideSet.numberKey(first.card.number) {
            return [first, candidates[1]]
        }
        return [first]
    }
}

/// What the owner and the owner's own cards add to the text of a photo.
public struct GuideHints: Sendable, Equatable {
    /// The id of the set that the owner is looking through at a table (see `GuideSet.id`), if any.
    public var lookingThrough: String?
    /// For the sets that the owner has cards of: how much the photo looks like those cards, from 0 to 1.
    public var likeness: [String: Double]
    /// The sets that the owner has cards of: among candidates that are otherwise alike, theirs go first.
    public var ownedSets: Set<String>

    public init(lookingThrough: String? = nil, likeness: [String: Double] = [:], ownedSets: Set<String> = []) {
        self.lookingThrough = lookingThrough
        self.likeness = likeness
        self.ownedSets = ownedSets
    }
}

public struct GuideMatcher: Sendable {
    public let guide: OfflineGuide

    private struct Entry: Sendable {
        var set: Int
        var card: Int
        var setId: String
        var twinId: String?
        var year: Int?
        var maker: String
        var numberKey: String
        /// The card shows one player: its name is a person's, so that name is on the card.
        var isPerson: Bool
    }

    private let entries: [Entry]
    private let byName: [String: [Int]]
    private let byListedName: [String: [(entry: Int, of: Int)]]
    private let bySurname: [String: [Int]]
    private let byNumber: [String: [Int]]
    /// The cards of a team, by the last word of their name ("ORIOLES" for BALTIMORE ORIOLES).
    private let teamCards: [String: [Int]]
    private let nameKeys: [[UInt8]]
    private let nameKeyTexts: [String]
    private let makers: Set<String>
    private let seriesBySet: [String?]

    /// Bound the number of suggestions even for players in hundreds of sets.
    public static let mostCandidates = 16
    /// From this likeness on, a photo is said to look like the owner's cards of a set.
    public static let likenessThatCounts = 0.6

    public init(guide: OfflineGuide) {
        self.guide = guide
        var entries: [Entry] = []
        var byName: [String: [Int]] = [:]
        var byListedName: [String: [(entry: Int, of: Int)]] = [:]
        var bySurname: [String: [Int]] = [:]
        var byNumber: [String: [Int]] = [:]
        var teamCards: [String: [Int]] = [:]
        var makers: Set<String> = []

        for (setIndex, set) in guide.sets.enumerated() {
            let maker = Self.publisher(set.brand)
            let setId = set.id, twinId = set.twinId
            let year = Int(set.year.trimmingCharacters(in: .whitespaces))
            if !maker.isEmpty { makers.insert(maker) }
            for (cardIndex, card) in set.cards.enumerated() {
                let index = entries.count
                let numberKey = GuideSet.numberKey(card.number)
                let names = card.names
                var isPerson = false
                if !numberKey.isEmpty { byNumber[numberKey, default: []].append(index) }
                for name in names {
                    let words = Self.words(name)
                    let person = Self.isPersonName(words)
                    let numbered = name.contains(where: \.isNumber)
                    if person && !numbered { isPerson = true }
                    let key = words.joined()
                    if key.count >= 3, byName[key]?.last != index { byName[key, default: []].append(index) }
                    if person, let surname = Self.surname(of: words), surname.count >= 3,
                       bySurname[surname]?.last != index {
                        bySurname[surname, default: []].append(index)
                    }
                    // a card of several players names them behind a colon: "... FUTURE STARS: A / B / C"
                    if let colon = name.firstIndex(of: ":") {
                        let listed = name[name.index(after: colon)...].split(separator: "/")
                            .map { Self.words(String($0)) }.filter(Self.isPersonName)
                        for words in listed {
                            byListedName[words.joined(), default: []].append((index, listed.count))
                        }
                    }
                    // a team's own card: "BALTIMORE ORIOLES", "ORIOLES TEAM"
                    if !name.contains(":"), !numbered {
                        let club = words.filter { $0 != "TEAM" && $0 != "CARD" }
                        if let last = club.last, Self.clubs.contains(last), club.count <= 3,
                           teamCards[last]?.last != index {
                            teamCards[last, default: []].append(index)
                        }
                    }
                }
                entries.append(Entry(set: setIndex, card: cardIndex, setId: setId, twinId: twinId,
                                     year: year, maker: maker, numberKey: numberKey, isPerson: isPerson))
            }
        }
        self.entries = entries
        self.byName = byName
        self.byListedName = byListedName
        self.bySurname = bySurname
        self.byNumber = byNumber
        self.teamCards = teamCards
        self.makers = makers
        self.seriesBySet = guide.sets.map { Self.printedSeries(in: Self.words($0.brand)) }
        let keys = byName.keys.filter { $0.count >= Self.shortestCloseName }.sorted()
        self.nameKeyTexts = keys
        self.nameKeys = keys.map { Array($0.utf8) }
    }

    // MARK: - Reading the text

    /// A name is only taken for one that is a letter off when it has this many letters.
    static let shortestCloseName = 7
    /// A figure counts as printed like a card number when it is this much larger than the figures around it.
    static let largerThanStatistics = 1.3
    /// A side with this many figures of its own is a back: a front has a uniform number at most.
    static let figuresOfABack = 5
    /// A card number stands in a corner of the back: within this part of the width and the height
    /// of what is printed on it from one. (Of what is printed, not of the photo: a card seldom
    /// fills the photo, and lies in it at a slant.)
    static let cornerOfTheBack = 0.22
    /// ... or right before the card's name: no further from it than this part of the width.
    static let besideTheName = 0.15

    private static let nameSuffixes: Set<String> = ["JR", "SR", "II", "III", "IV"]
    private static let notAPerson: Set<String> = [
        "TEAM", "LEADERS", "LEADER", "CHECKLIST", "ROOKIE", "ROOKIES", "STARS", "STAR", "FUTURE", "RECORD",
        "BREAKER", "HIGHLIGHTS", "HIGHLIGHT", "SERIES", "WORLD", "PLAYOFFS", "PLAYOFF", "CHAMPIONS",
        "CHAMPIONSHIP", "CHAMPIONSHIPS", "GAME", "ALL", "PITCHERS", "CATCHERS", "INFIELDERS", "OUTFIELDERS",
        "SHORTSTOPS", "MANAGERS", "LEAGUE", "FIELD", "CARD", "THE", "MVP", "MVPS", "LDRS",
    ]
    // A team heading can be an exact match to another year's team card.
    // Keep it out of the independent player names used to detect a swapped back.
    static let otherClubs = [
        "BEARS", "BENGALS", "BILLS", "BRONCOS", "BROWNS", "BUCCANEERS", "CARDINALS", "CHARGERS",
        "CHIEFS", "COLTS", "COWBOYS", "DOLPHINS", "EAGLES", "FALCONS", "49ERS", "GIANTS", "JETS",
        "LIONS", "OILERS", "PACKERS", "PATRIOTS", "RAIDERS", "RAMS", "REDSKINS", "SAINTS", "SEAHAWKS",
        "STEELERS", "VIKINGS",
        "76ERS", "BRAVES", "BUCKS", "BULLS", "BULLETS", "CAVALIERS", "CELTICS", "CLIPPERS", "COLONELS",
        "HAWKS", "HEAT", "JAZZ", "KINGS", "KNICKS", "LAKERS", "NETS", "NUGGETS", "PACERS", "PISTONS",
        "ROCKETS", "SPURS", "SUNS", "SUPERSONICS", "TRAIL BLAZERS", "WARRIORS",
        "BLACKHAWKS", "BLACK HAWKS", "BLUES", "BRUINS", "CANADIENS", "CANUCKS", "CAPITALS", "FLAMES",
        "FLYERS", "ISLANDERS", "MAPLE LEAFS", "NORDIQUES", "NORTH STARS", "PENGUINS", "RED WINGS",
        "ROCKIES", "SABRES", "SEALS", "WHALERS",
    ]
    private static let otherClubEndings = Set(otherClubs.compactMap { $0.split(separator: " ").last.map(String.init) })
    private static let clubs = otherClubEndings.union([
        "ANGELS", "ASTROS", "ATHLETICS", "AS", "BLUE", "JAYS", "BRAVES", "BREWERS", "CARDINALS", "CUBS", "DODGERS",
        "EXPOS", "GIANTS", "INDIANS", "MARINERS", "METS", "ORIOLES", "PADRES", "PHILLIES", "PILOTS", "PIRATES",
        "RANGERS", "REDS", "ROYALS", "SENATORS", "SOX", "TIGERS", "TWINS", "YANKEES",
    ])
    /// Words in the title of a card that shows several players, or none: a name read on such a
    /// card is of a player who is on it, not the name of the card.
    private static let titlesOfOtherCards: Set<String> = [
        "LEADERS", "LDRS", "VALUABLE", "MVP", "MVPS", "CHECKLIST", "SERIES", "CHAMPIONSHIP", "CHAMPIONSHIPS",
        "CHAMPS", "HIGHLIGHT", "HIGHLIGHTS", "BREAKER", "STARS", "PLAYOFF", "PLAYOFFS",
    ]
    private static let backWords: Set<String> = [
        "BORN", "BATS", "THROWS", "HEIGHT", "WEIGHT", "HT", "WT", "TOTALS", "PRTD", "PRINTED", "LIFE", "AVG", "PCT",
        "DRAFTED", "STATISTICS",
    ]
    private static func hasPrintMark(_ upper: String, words: [String]) -> Bool {
        upper.contains("©") || upper.contains("(C)") || words.contains("COPYRIGHT")
            || words.contains("TCG") || words.contains("PRTD") || words.contains("PRINTED")
            || words.contains("CHEWING") || words.contains("CORP")
    }

    /// A publisher logo, a number or a season on a front is unremarkable.
    /// Require separate biographical or statistical labels together with
    /// a print mark or a table before challenging the assigned side.
    static func showsReversePanel(_ lines: [ReadLine]) -> Bool {
        var captions = Set<String>()
        var figures = 0
        var imprint = false
        for line in lines {
            let labels = words(line.text)
            captions.formUnion(labels.filter(backWords.contains))
            if isFigure(line.text) { figures += 1 }
            if hasPrintMark(line.text.uppercased(), words: labels) { imprint = true }
        }
        captions.subtract(["PRTD", "PRINTED"])
        return captions.count >= 2 && (imprint || figures >= figuresOfABack)
    }

    private static let otherMakers: [String: String] = [
        "DONRUSS": "Donruss", "BOWMAN": "Bowman", "KELLOGG": "Kellogg's", "KELLOGGS": "Kellogg's",
        "HOSTESS": "Hostess", "OPEECHEE": "O-Pee-Chee", "UPPERDECK": "Upper Deck",
        "PROSET": "Pro Set", "NBAHOOPS": "NBA Hoops", "PARKHURST": "Parkhurst",
        "PROLINE": "Pro Line", "ACTIONPACKED": "Action Packed", "WILDCARD": "Wild Card",
        "UDCHOICE": "UD Choice", "SPX": "SPx", "BEAPLAYER": "Be a Player",
    ]
    /// Letters of other alphabets that look like ours: the reader hands them out now and then
    /// ("ВОВ АРODAСА" in Cyrillic letters for BOB APODACA).
    private static let lookAlikes: [Unicode.Scalar: Unicode.Scalar] = [
        "\u{0410}": "A", "\u{0412}": "B", "\u{0421}": "C", "\u{0415}": "E", "\u{041D}": "H", "\u{0406}": "I",
        "\u{0408}": "J", "\u{041A}": "K", "\u{041C}": "M", "\u{041E}": "O", "\u{0420}": "P", "\u{0405}": "S",
        "\u{0422}": "T", "\u{0425}": "X", "\u{0423}": "Y", "\u{0391}": "A", "\u{0392}": "B", "\u{0395}": "E",
        "\u{0397}": "H", "\u{0399}": "I", "\u{039A}": "K", "\u{039C}": "M", "\u{039D}": "N", "\u{039F}": "O",
        "\u{03A1}": "P", "\u{03A4}": "T", "\u{03A5}": "Y", "\u{03A7}": "X", "\u{0396}": "Z",
    ]

    /// The words of a text in capitals, letters only: "O'Brien, Jr." gives OBRIEN and JR. A word
    /// with a figure in it is none.
    static func words(_ text: String) -> [String] {
        let folded = text.folding(options: [.diacriticInsensitive], locale: nil).uppercased()
        var words: [String] = []
        var current = ""
        var hasFigure = false
        func close() {
            if !current.isEmpty && !hasFigure { words.append(current) }
            current = ""
            hasFigure = false
        }
        for raw in folded.unicodeScalars {
            let scalar = lookAlikes[raw] ?? raw
            switch scalar {
            case "A" ... "Z":
                current.unicodeScalars.append(scalar)
            case "0" ... "9":
                hasFigure = true
                current.unicodeScalars.append(scalar)
            case "'", "\u{2019}", "`", ".":
                continue   // within a word: O'BRIEN, JR., T.C.G.
            default:
                close()
            }
        }
        close()
        return words
    }

    static func isPersonName(_ words: [String]) -> Bool {
        guard (2 ... 4).contains(words.count), !otherClubEndings.contains(words.last ?? "") else { return false }
        return !words.contains(where: notAPerson.contains)
    }

    static func surname(of words: [String]) -> String? {
        words.last(where: { !nameSuffixes.contains($0) })
    }

    static let cardYears = 1950 ... 2030

    /// A season such as 1999–2000 is filed under 1999. Independent dates on
    /// the same line still count separately, as do years in a statistics table.
    static func years(in text: String) -> [Int] {
        var found: [Int] = []
        var previousEnd: String.Index?
        for digits in text.split(whereSeparator: { !$0.isASCII || !$0.isNumber }) where digits.count == 4 {
            guard let year = Int(digits), cardYears.contains(year) else { continue }
            if let end = previousEnd, found.last == year - 1 {
                let separator = text[end ..< digits.startIndex].trimmingCharacters(in: .whitespaces)
                if ["-", "–", "—", "/"].contains(separator) { continue }
            }
            found.append(year)
            previousEnd = digits.endIndex
        }
        return found
    }

    /// Keep the region on 1981 Topps numbers. E67, M67 and W67 name different cards.
    static func regionalNumber(_ text: String) -> String? {
        let tag = text.lowercased().filter { $0 != " " && $0 != "-" }.replacingOccurrences(of: "mw", with: "m")
        for region in ["e", "m", "w"] {
            let digits: Substring
            if tag.hasPrefix(region) { digits = tag.dropFirst() }
            else if tag.hasSuffix(region) { digits = tag.dropLast() }
            else { continue }
            if digits.allSatisfy(\.isNumber), let n = Int(digits), (67 ... (region == "m" ? 110 : 132)).contains(n) {
                return region + String(n)
            }
        }
        return nil
    }

    /// A series mark is part of the identity. Never infer T or U from an unmarked number.
    static func seriesNumber(_ text: String) -> String? {
        let value = text.lowercased()
        for prefix in ["u-", "u", "t", "cl", "f-", "s-", "xt", "x", "d", "ec", "er", "spx", "rt", "r", "tb"]
            where value.hasPrefix(prefix) {
            let digits = value.dropFirst(prefix.count)
            if ["xt", "x", "d", "ec", "er"].contains(prefix), digits.count != 3 { continue }
            if (1...3).contains(digits.count), digits.allSatisfy({ $0.isASCII && $0.isNumber }) {
                // The 1996–97 Bowman's Best rookies and throwbacks have their own numbering.
                if prefix == "r" || prefix == "tb" {
                    guard let index = Int(digits), (1 ... (prefix == "r" ? 25 : 20)).contains(index) else { continue }
                }
                return (prefix == "u" ? "u-" : prefix) + digits
            }
        }
        if let last = value.last, last == "t" || last == "u", (2...4).contains(value.count),
           value.dropLast().allSatisfy({ $0.isASCII && $0.isNumber }) { return value }
        if let last = value.last, last == "s" || last == "r", value.count == 4,
           value.dropLast().allSatisfy({ $0.isASCII && $0.isNumber }) { return value }
        return nil
    }

    /// A text that is nothing but a card number, such as "194", "#194" or "No. 12": the number. Else `nil`.
    /// (".191" is an average, not a card number.)
    static func loneNumber(_ text: String) -> String? {
        var trimmed = text.trimmingCharacters(in: .whitespaces)
        if trimmed.hasPrefix(".") || trimmed.hasPrefix("-") { return nil }
        let marked = trimmed.hasPrefix("#") || trimmed.uppercased().hasPrefix("NO")
        trimmed = trimmed.trimmingCharacters(in: CharacterSet(charactersIn: " .,:;*•·#"))
        if trimmed.uppercased().hasPrefix("NO") {
            trimmed = String(trimmed.dropFirst(2)).trimmingCharacters(in: CharacterSet(charactersIn: " .#"))
        }
        if trimmed.count <= 6, trimmed.contains(where: \.isLetter) {
            return regionalNumber(trimmed) ?? seriesNumber(trimmed)
        }
        // Pinnacle's .300 Series has distinct #305.3 and #305.6. A statistic has no number mark.
        if marked, trimmed.contains("."), trimmed.range(of: #"^[0-9]{1,3}\.[0-9]$"#, options: .regularExpression) != nil {
            return trimmed
        }
        guard (1 ... 3).contains(trimmed.count), trimmed.allSatisfy({ $0.isASCII && $0.isNumber }),
              let value = Int(trimmed), value > 0 else {
            return nil
        }
        return String(value)
    }

    /// A second marked label is a veto only. Plain figures, ranks, uniform
    /// numbers in a story and table headings must not become competing cards.
    static func markedLabel(_ text: String, player: String = "", heading: Bool = true) -> String? {
        let upper = text.trimmingCharacters(in: .whitespacesAndNewlines).uppercased()
        guard upper.hasPrefix("CARD") || (heading && (upper.hasPrefix("#") || upper.hasPrefix("NO"))),
              let mark = upper.range(of: #"^(?:CARD\s*(?:NUMBER|NO\.?|#)|NO\.?|#)\s*[:#]?\s*"#,
                                     options: .regularExpression) else { return nil }
        var label = String(upper[mark.upperBound...])
        // Don't turn a batting average or a signed statistic into an integer.
        guard let start = label.first, start.isASCII && (start.isNumber || start.isLetter) else { return nil }
        let run = upper.hasPrefix("CARD") ? #"(?:\s+OF\s+|\s*/\s*)[0-9]{1,5}$"# : #"\s+OF\s+[0-9]{1,5}$"#
        if let size = label.range(of: run, options: .regularExpression) {
            label.removeSubrange(size)
        }
        if let number = loneNumber("#" + label) { return number }
        let parts = label.split(maxSplits: 1, whereSeparator: \.isWhitespace)
        guard parts.count == 2, !player.isEmpty, !parts[1].contains(where: \.isNumber),
              words(String(parts[1])) == words(player) else { return nil }
        return loneNumber("#" + parts[0])
    }

    /// OCR may join a printed CARD label to a separate caption or imprint.
    /// Only veto an answer. A story mentioning another card is not a label.
    static func conflictingLabel(_ text: String, number: String, player: String = "", brand: String = "",
                                 heading: Bool = true) -> Bool {
        if let marked = markedLabel(text, player: player, heading: heading) {
            return GuideSet.numberKey(marked) != GuideSet.numberKey(number)
        }
        guard text.range(of: "CARD", options: .caseInsensitive) != nil else { return false }
        let fields = text.components(separatedBy: CharacterSet(charactersIn: "•·|©"))
        guard fields.count > 1 else { return false }
        for part in fields {
            let field = part.trimmingCharacters(in: .whitespacesAndNewlines)
            if let marked = markedLabel(field, player: player, heading: false) {
                if GuideSet.numberKey(marked) != GuideSet.numberKey(number) { return true }
            } else if !field.isEmpty && ![player, brand].contains(where: { field.caseInsensitiveCompare($0) == .orderedSame }) {
                break
            }
        }
        return false
    }

    /// The card number that a line begins with, when more follows it: "409 ROBERT EUGENE ROBERTSON".
    static func leadingNumber(_ text: String) -> String? {
        let parts = text.trimmingCharacters(in: .whitespaces).split(separator: " ", maxSplits: 1)
        guard parts.count == 2, parts[1].contains(where: \.isLetter) else { return nil }
        return loneNumber(String(parts[0]))
    }

    /// Whether a text is one figure of a table: a count, an average, a year.
    static func isFigure(_ text: String) -> Bool {
        let trimmed = text.trimmingCharacters(in: .whitespaces)
        guard !trimmed.isEmpty, trimmed.count <= 6 else { return false }
        return trimmed.contains(where: \.isNumber) && trimmed.allSatisfy { $0.isNumber || $0 == "." || $0 == "-" }
    }

    /// Whether two lines of an upright side stand at the same height.
    static func inOneRow(_ a: ReadLine, _ b: ReadLine) -> Bool {
        min(a.y + a.height, b.y + b.height) - max(a.y, b.y) >= 0.5 * min(a.height, b.height)
    }

    /// Whether a line with a year names nothing but the maker: "O 1981 FLEER CO." is a copyright line whose © and
    /// CORP. were misread.
    private static func namesOnlyTheSet(_ words: [String], _ makers: Set<String>) -> Bool {
        words.contains { $0 != "O" && makers.contains($0) }
            && words.allSatisfy { makers.contains($0) || ["O", "C", "Q", "CO", "INC", "GUM", "COMPANY"].contains($0) }
    }

    /// A league logo and the card can have different copyrights. Prefer the
    /// date printed with the publisher, including a damaged © in "O 1976 TOPPS".
    static func publisherLine(_ text: String, maker: String) -> Bool {
        let words = Self.words(text)
        guard !maker.isEmpty, hasImprint(maker, in: words) else { return false }
        return text.contains("©") || text.uppercased().contains("(C)")
            || !Set(["COPYRIGHT", "PRINTED", "PRTD", "CHEWING", "CORP"]).isDisjoint(with: words)
            || namesOnlyTheSet(words, Set(Self.words(maker)))
    }

    /// How large a piece of text is printed, whichever way it runs: from the room that each of its characters takes.
    static func printSize(_ line: ReadLine) -> Double {
        let characters = line.text.filter { !$0.isWhitespace }.count
        guard characters > 0, line.width > 0, line.height > 0 else { return 0 }
        return (line.width * line.height / Double(characters)).squareRoot()
    }

    /// How many letters two words differ by, when that is at most `limit`; `nil` when it is more.
    static func lettersApart(_ a: [UInt8], _ b: [UInt8], limit: Int) -> Int? {
        if abs(a.count - b.count) > limit { return nil }
        if a == b { return 0 }
        guard !a.isEmpty, !b.isEmpty else { return max(a.count, b.count) <= limit ? max(a.count, b.count) : nil }
        var previous = Array(0 ... b.count)
        var current = [Int](repeating: 0, count: b.count + 1)
        for i in 1 ... a.count {
            current[0] = i
            var least = current[0]
            for j in 1 ... b.count {
                let change = previous[j - 1] + (a[i - 1] == b[j - 1] ? 0 : 1)
                current[j] = min(change, previous[j] + 1, current[j - 1] + 1)
                least = min(least, current[j])
            }
            if least > limit { return nil }
            swap(&previous, &current)
        }
        return previous[b.count] <= limit ? previous[b.count] : nil
    }

    /// Whether two first names can be one: "BOB" and "BOBBY", "MIKE" and "MICHAEL".
    static func sameFirstName(_ a: String, _ b: String) -> Bool {
        if a.hasPrefix(b) || b.hasPrefix(a) { return a == b || min(a.count, b.count) >= 2 }
        return a.count >= 3 && b.count >= 3 && a.prefix(3) == b.prefix(3)
    }

    /// Whether the title of a card names a person: "KEN BRETT" is Kenny Brett, and "GUIDRY / TOMMY JOHN" names
    /// Tommy John and Ron Guidry.
    static func title(_ title: String, names person: String) -> Bool {
        let person = words(person)
        guard let first = person.first, let last = surname(of: person) else { return false }
        return title.split(whereSeparator: { "/&,:;()".contains($0) }).map { words(String($0)) }.contains { part in
            part.contains { lettersApart(Array($0.utf8), Array(last.utf8), limit: 1) != nil }
                && (part.count == 1 || part.dropLast().contains { sameFirstName($0, first) })
        }
    }

    /// Whether a title is that of a team's card: "CALIFORNIA ANGELS", "REDS TEAM", but not "VIDA BLUE".
    private static func isTeam(_ title: String) -> Bool {
        guard let last = words(title).last(where: { $0 != "TEAM" && $0 != "CARD" }) else { return false }
        return last != "BLUE" && clubs.contains(last)
    }

    /// An exact team title can share an OCR line with a different club.
    /// BLUE alone is a color, as in the team title check above.
    static func hasCompetingClub(_ front: [ReadLine], for title: String) -> Bool {
        guard isTeam(title) else { return false }
        let others = clubs.subtracting(words(title) + ["BLUE"])
        return front.contains { !others.isDisjoint(with: words($0.text)) }
    }

    /// A team card can print just the club on the front, e.g. ANGELS for
    /// CALIFORNIA ANGELS. A player label makes that ambiguous.
    static func teamFront(_ front: [ReadLine], player: String, matches title: String) -> Bool {
        guard isTeam(title) else { return false }
        // Stray lettering on a team photo can look like words followed by
        // isolated initials. Require a readable surname before treating it as a player.
        let name = words(player)
        if isPersonName(name), let last = surname(of: name), last.count > 1 { return false }
        func label(_ text: String) -> [String] { words(text).filter { $0 != "TEAM" && $0 != "CARD" } }
        let club = label(title)
        var found = false
        for line in front {
            let text = label(line.text)
            guard !text.isEmpty else { continue }
            if club.suffix(text.count).elementsEqual(text) || text.suffix(club.count).elementsEqual(club) {
                found = true
            } else if !clubs.isDisjoint(with: text) {
                return false
            }
        }
        return found
    }

    /// What one photographed side says.
    private struct Side {
        var isBack = false
        var names: [Int: GuideEvidence.Name] = [:]
        /// The complete name appears on a line of its own, separate from stories and trivia.
        var nameHeadings: Set<Int> = []
        var listed: [Int: Set<String>] = [:]
        var listedOf: [Int: Int] = [:]
        var surnames: Set<Int> = []
        /// Keep the actual name lines beside each matching printed number.
        var numberedLines: [Int: [ReadLine]] = [:]
        /// The figures that are printed as a card number is: large, and in a corner.
        var printedNumbers: Set<String> = []
        var headingNumbers: Set<String> = []
        var isTeamRecords = false
        var headingClubs: Set<String> = []
        var listNumbers: Set<Int> = []
        var seenNumbers: Set<String> = []
        var copyrightYear: Int?
        var latestSeason: Int?
        var years: Set<Int> = []
        var maker = ""
        var series: Set<String> = []
        var otherMaker = ""
        var nameLine = ""
        /// The side has a title of a card of several players ("'74 VICTORY LEADERS", "MOST VALUABLE PLAYERS").
        var hasOtherTitle = false
        var hasManager = false
        var titleWords: Set<String> = []

        func showsTitle(_ name: String) -> Bool {
            guard hasOtherTitle else { return false }
            var required = Set(GuideMatcher.words(name).map { $0 == "LEADER" ? "LEADERS" : $0 })
            if required == ["MVPS"] || required == ["MVP"] {
                guard !GuideMatcher.years(in: name).isEmpty else { return false }
                required = ["MOST", "VALUABLE", "PLAYERS"]
            }
            return required.count >= 3 && !required.isDisjoint(with: ["LEADERS", "STARS", "VALUABLE"])
                && years.isSuperset(of: GuideMatcher.years(in: name))
                && required.isSubset(of: titleWords)
        }
    }

    private func read(_ lines: [ReadLine]) -> Side {
        var side = Side()
        var figureSizes: [Double] = []
        var figures = 0
        var marks = 0
        var lone: [(number: String, line: ReadLine, marked: Bool)] = []
        var headings: [ReadLine] = []
        // the lines that name a card, or the surname of one, with the number that they begin with
        var naming: [(line: ReadLine, entries: Set<Int>, leading: String?)] = []
        var seasons: [(year: Int, line: ReadLine)] = []
        var publisherYear: Int?
        var clubWords: [String] = []
        var bestNameLine: (text: String, rank: Int) = ("", 0)
        let upright = lines.filter { $0.text.count >= 4 && $0.width > $0.height }.count * 2 >= lines.filter { $0.text.count >= 4 }.count

        for line in lines {
            let text = line.text
            let words = Self.words(text)
            let upper = text.uppercased()
            let hasDigits = text.contains(where: \.isNumber)
            side.titleWords.formUnion(words)
            // A dated World Series box score has a game number and many totals
            // below its heading. Only the figure alongside the heading is the card number.
            let datedSeries = words.count == 2 && words.first == "WORLD" && !Self.years(in: text).isEmpty
                && Self.lettersApart(Array(words[1].utf8), Array("SERIES".utf8), limit: 1) != nil
            // Vision can put the number and the heading in a single line, for example
            // "309 74 STOLEN BASE LDRS". A statistic in the rows below is not a card number.
            let prominent = line.y <= 0.2 && line.height >= 0.03
            let teamRecords = words.contains("TEAM") && words.contains("RECORDS")
            if prominent {
                // The club and TEAM RECORDS can be two separate lines. Opponents
                // in a pennant table farther down do not identify the card.
                side.headingClubs.formUnion(words.filter(Self.clubs.contains))
                if teamRecords { side.isTeamRecords = true }
            }
            if prominent, words.count >= 2,
               datedSeries || words.contains("LDRS") || words.contains("LEADERS") || words.contains("VALUABLE") || teamRecords {
                headings.append(line)
                if line.x <= 0.32, let number = Self.leadingNumber(text), number.count <= 3 {
                    side.headingNumbers.insert(number)
                    side.seenNumbers.insert(number)
                }
            }
            if hasDigits, let number = Self.loneNumber(text) ?? Self.leadingNumber(text),
               let value = Int(number) { side.listNumbers.insert(value) }

            // figures, and what the side is
            if Self.isFigure(text) {
                figures += 1
                let size = Self.printSize(line)
                if size > 0 { figureSizes.append(size) }
            }
            if let number = Self.loneNumber(text) {
                lone.append((number, line, text.contains("#") || upper.hasPrefix("NO")))
            }
            marks += words.filter(Self.backWords.contains).count
            let imprint = Self.compoundMaker(words)
            // Vision can drop the circle in “© 1976, TOPPS”. A lone C can
            // also be a player's position, so require the date and publisher.
            let bareCopyright = words.first == "C" && words.count > 1
                && (imprint != nil || makers.contains(words[1]))
                && upper.range(of: #"^[\s*•]*C\s+[0-9]{4},\s*[A-Z]"#, options: .regularExpression) != nil
            let isCopyright = bareCopyright || Self.hasPrintMark(upper, words: words)
            if isCopyright { marks += 2 }
            if words.contains("MGR") || words.contains("MANAGER") { side.hasManager = true }
            if words.contains(where: Self.titlesOfOtherCards.contains) { side.hasOtherTitle = true }
            if words.count <= 2, let last = words.last, Self.clubs.contains(last) { clubWords.append(last) }

            // the maker, and the years
            if let series = Self.printedSeries(in: words) { side.series.insert(series) }
            if let imprint {
                if makers.contains(imprint) { side.maker = imprint }
                else { side.otherMaker = Self.otherMakers[imprint] ?? imprint }
            }
            for word in words where side.maker != "OPEECHEE" {
                // "All-Star", a player's surname (Ryan Leaf), and game scores are common on other cards.
                if ["COLLECTORS", "ACTION", "PRO", "WILD", "UD", "BE"].contains(word) { continue }
                if ["PLAYOFF", "PACIFIC", "FLAIR", "STUDIO"].contains(word), !isCopyright, words.count != 1 { continue }
                if ["STAR", "LEAF", "SCORE", "SP", "METAL"].contains(word),
                   !isCopyright || words.contains("ALL") || words.contains("PLAYERS") { continue }
                if word == "TCG" || word == "TOPPS" {
                    if makers.contains("TOPPS") || side.maker.isEmpty { side.maker = "TOPPS" }
                } else if makers.contains(word), word != "O" || words.contains("PEE"), isCopyright || words.count <= 3 {
                    side.maker = word
                } else if let other = Self.otherMakers[word], isCopyright || words.count <= 2 {
                    side.otherMaker = other
                }
            }
            let years = Self.years(in: text)
            if let latest = years.max() {
                if isCopyright || Self.namesOnlyTheSet(words, makers) {
                    if Self.publisherLine(text, maker: side.maker) {
                        publisherYear = max(publisherYear ?? 0, latest)
                    }
                    side.copyrightYear = publisherYear ?? max(side.copyrightYear ?? 0, latest)
                } else if !words.contains("BORN") {   // a birthday says nothing of the set's year
                    side.years.formUnion(years)
                    // a season of the record: a line that is a year, or begins with one ("1974 PIRATES")
                    let first = text.trimmingCharacters(in: .whitespaces).prefix(4)
                    if let season = Int(first), first.count == 4, years.contains(season), text.count <= 24 {
                        seasons.append((season, line))
                    }
                }
            }

            // names
            guard !words.isEmpty else { continue }
            var named: Set<Int> = []
            let key = words.joined()
            for hit in byName[key] ?? [] {
                side.names[hit] = .exact
                side.nameHeadings.insert(hit)
                named.insert(hit)
            }
            if words.count > 2 {
                // a name within a line: "TOM SEAVER PITCHER", "3. Nolan Ryan Angels"
                for length in stride(from: min(4, words.count - 1), through: 2, by: -1) {
                    for start in 0 ... (words.count - length) {
                        let part = words[start ..< start + length].joined()
                        guard part.count >= 6 else { continue }
                        for hit in byName[part] ?? [] {
                            side.names[hit] = .exact
                            named.insert(hit)
                        }
                    }
                }
            }
            for length in 2 ... 4 where words.count >= length {
                for start in 0 ... (words.count - length) {
                    let part = words[start ..< start + length].joined()
                    for hit in byListedName[part] ?? [] {
                        side.listed[hit.entry, default: []].insert(part)
                        side.listedOf[hit.entry] = hit.of
                    }
                }
            }
            let nameLike = (2 ... 4).contains(words.count) && !hasDigits
            if named.isEmpty, nameLike {
                if key.count >= Self.shortestCloseName {
                    // a letter or two off: "LARRY BIITNER"
                    let letters = Array(key.utf8)
                    let limit = letters.count >= 12 ? 2 : 1
                    for (index, candidate) in nameKeys.enumerated() {
                        guard Self.lettersApart(letters, candidate, limit: limit) != nil else { continue }
                        for hit in byName[nameKeyTexts[index]] ?? [] {
                            if side.names[hit] == nil { side.names[hit] = .close }
                            named.insert(hit)
                        }
                    }
                }
                if named.isEmpty, words.count == 2, let last = words.last {
                    // the short form of a first name: "BOB COX" for BOBBY COX
                    for hit in bySurname[last] ?? [] {
                        let entry = entries[hit]
                        let listed = guide.sets[entry.set].cards[entry.card].names.map(Self.words)
                        if listed.contains(where: { $0.count == 2 && $0[1] == last && Self.sameFirstName($0[0], words[0]) }) {
                            if side.names[hit] == nil { side.names[hit] = .close }
                            named.insert(hit)
                        }
                    }
                }
            }
            var mentioned = named
            for word in words where word.count >= 3 {
                for hit in bySurname[word] ?? [] {
                    side.surnames.insert(hit)
                    mentioned.insert(hit)
                }
            }
            if !mentioned.isEmpty {
                naming.append((line, mentioned, Self.leadingNumber(text)))
            }
            // the line most like a name, to show when nothing of the lists fits
            let rank = !named.isEmpty ? 3
                : (nameLike && Self.isPersonName(words) && !words.contains(where: Self.backWords.contains)
                    ? (words.count == 2 ? 2 : 1) : 0)
            if rank > bestNameLine.rank { bestNameLine = (text, rank) }
        }
        side.nameLine = bestNameLine.text
        for (number, line, _) in lone where line.y <= 0.2 && line.x <= 0.28 && line.height >= 0.024 {
            if headings.contains(where: { heading in
                guard heading.x > line.x else { return false }
                if abs(heading.y - line.y) < 0.035 { return true }
                // A tilted long title has a taller bounding box than the short number.
                // Require actual overlap and a small gap before tolerating that offset.
                let overlap = min(heading.y + heading.height, line.y + line.height) - max(heading.y, line.y)
                let gap = heading.x - (line.x + line.width)
                return gap >= -0.02 && gap <= Self.besideTheName && overlap >= 0.5 * min(line.height, heading.height)
            }) {
                side.headingNumbers.insert(number)
            }
        }
        side.isBack = figures >= Self.figuresOfABack || marks >= 2 || !side.headingNumbers.isEmpty || side.isTeamRecords

        // All-time records have historical dates and an MGR column. Only the
        // number beside the title and an explicit imprint belong to the issue.
        if side.isTeamRecords {
            side.printedNumbers = side.headingNumbers
            return side
        }

        // a team's own card names its manager and the team: "Earl Weaver, Mgr." above ORIOLES
        if side.hasManager {
            for club in clubWords {
                for hit in teamCards[club] ?? [] where side.names[hit] == nil { side.names[hit] = .team }
            }
        }

        // the last season of the record: the latest year that stands in a run of seasons (a year
        // that was misread stands alone: "1989" among 1968 to 1974). It begins its row or is one of a column of
        // years: any other figure is a total of the career ("2014" innings in the row of LIFE).
        let sorted = Set(seasons.filter { year, line in
            guard upright, line.text.split(separator: " ").allSatisfy({ Self.isFigure(String($0)) }) else { return true }
            return !lines.contains { $0.x < line.x - 0.01 && Self.inOneRow($0, line) }
                || seasons.contains { $0.year != year && abs($0.year - year) <= 3 && abs($0.line.x - line.x) <= 0.03 }
        }.map(\.year)).sorted()
        side.latestSeason = sorted.last { year in sorted.count == 1 || sorted.contains { $0 < year && year - $0 <= 3 } }
            ?? sorted.last

        // Which figure is the card number. A figure of its own that is printed larger than the
        // statistics and stands in a corner is one, for any card...
        let usual = figureSizes.sorted().dropFirst(figureSizes.count / 2).first ?? 0
        let left = lines.map(\.x).min() ?? 0, right = lines.map { $0.x + $0.width }.max() ?? 1
        let top = lines.map(\.y).min() ?? 0, bottom = lines.map { $0.y + $0.height }.max() ?? 1
        // A numbered leaders heading identifies the table. Its ranks and totals may be
        // large and stand right beside a name, even in the corner of the card.
        side.printedNumbers = side.headingNumbers
        for (number, line, marked) in lone {
            side.seenNumbers.insert(number)
            if !marked && !side.headingNumbers.isEmpty { continue }
            let large = usual > 0 && Self.printSize(line) >= Self.largerThanStatistics * usual
            // where the figure stands in what is printed on the side, from 0 to 1 each way
            let x = right > left ? (line.x + line.width / 2 - left) / (right - left) : 0.5
            let y = bottom > top ? (line.y + line.height / 2 - top) / (bottom - top) : 0.5
            let inCorner = min(x, 1 - x) <= Self.cornerOfTheBack && min(y, 1 - y) <= Self.cornerOfTheBack
            if marked || (large && inCorner) || (figureSizes.count <= 1 && inCorner) {
                side.printedNumbers.insert(number)
            }
        }
        // ... and for the card that a line names: the number that the line begins with ("409 ROBERT
        // EUGENE ROBERTSON") or that stands beside it, when it is that card's number
        for (line, mentioned, leading) in naming {
            var beside: Set<String> = []
            if let leading {
                side.seenNumbers.insert(leading)
                beside.insert(leading)
            }
            for (number, figure, _) in lone {
                // in the line of the name, and right before it (after it too, on a side that was
                // photographed turned: which way it reads is not known then)
                let overlap = upright
                    ? min(figure.y + figure.height, line.y + line.height) - max(figure.y, line.y)
                    : min(figure.x + figure.width, line.x + line.width) - max(figure.x, line.x)
                let least = upright ? min(figure.height, line.height) : min(figure.width, line.width)
                let gap = upright
                    ? line.x - (figure.x + figure.width)
                    : max(line.y - (figure.y + figure.height), figure.y - (line.y + line.height))
                if least > 0, overlap >= 0.5 * least, gap >= -0.02, gap <= Self.besideTheName {
                    beside.insert(number)
                }
            }
            if !side.headingNumbers.isEmpty { beside.formIntersection(side.printedNumbers) }
            for entry in mentioned where beside.contains(entries[entry].numberKey) {
                side.numberedLines[entry, default: []].append(line)
            }
        }
        return side
    }

    // MARK: - Matching

    static let sports = ["FOOTBALL", "BASKETBALL", "HOCKEY"]

    /// Require the complete label. A team, position or sport in a story
    /// does not identify a publisher's particular product.
    static func sportLabel(_ words: [String], maker: String) -> String? {
        guard let sport = words.last, sports.contains(sport), !maker.isEmpty,
              words.dropLast().elementsEqual(Self.words(maker)) else { return nil }
        return maker.uppercased() + " " + sport
    }

    static func isOPC(_ words: [String]) -> Bool {
        words.contains("OPC") || words.contains("OPEECHEE") ||
            (words.contains("PEE") && (" " + words.joined(separator: " ") + " ").contains(" O PEE CHEE "))
    }

    /// A series logo can distinguish two cards with the same player, number and
    /// copyright. Keep the publisher alone ambiguous when the logo is unreadable.
    private static let seriesNames: Set<String> = [
        "TOPPS CHROME", "BOWMAN CHROME", "TOPPS FINEST", "FLEER ULTRA", "STADIUM CLUB",
        "SP AUTHENTIC", "METAL UNIVERSE", "SKYBOX PREMIUM", "FLEER TRADITION", "TOPPS PREMIER",
        "TOPPS TRADED", "FLEER UPDATE", "SCORE SUPPLEMENTAL", "PARKHURST INTERNATIONAL",
        "SPX FINITE", "SKYBOX IMPACT", "FLEER STICKERS", "TOPPS USFL", "SCORE TRADED",
    ]

    static func printedSeries(in words: [String]) -> String? {
        if words.contains("PREMIER"), isOPC(words) { return "O-PEE-CHEE PREMIER" }
        if words.contains("SCORE"), words.joined(separator: " ").contains("SCORE ROOKIE TRADED") {
            return "SCORE TRADED"
        }
        if words.starts(with: ["PLAYOFF", "CONTENDERS"]),
           words.count == 2 || sports.contains(words[2]) { return "PLAYOFF CONTENDERS" }
        for (first, second) in zip(words, words.dropFirst()) {
            if first == "COLLECTORS", second == "CHOICE" || second == "EDGE" { return "COLLECTOR'S " + second }
            if first == "BOWMANS", second == "BEST" { return "BOWMAN'S BEST" }
            let pair = first + " " + second
            if seriesNames.contains(pair) { return pair }
        }
        return nil
    }

    /// Shared by the guide index and OCR. "NBA", "PRO" and "UPPER" alone identify no publisher.
    private static func compoundMaker(_ words: [String]) -> String? {
        if isOPC(words) { return "OPEECHEE" }
        let line = " " + words.joined(separator: " ") + " "
        if words.contains("UPPERDECK") || line.contains(" UPPER DECK ") { return "UPPERDECK" }
        if words.contains("PROSET") || line.contains(" PRO SET ") { return "PROSET" }
        if words.contains("PROLINE") || line.contains(" PRO LINE ") { return "PROLINE" }
        if line.contains(" ACTION PACKED ") { return "ACTIONPACKED" }
        if line.contains(" UD CHOICE ") { return "UDCHOICE" }
        if words.starts(with: ["BE", "A", "PLAYER"]),
           words.count == 3 || sports.contains(words[3]) { return "BEAPLAYER" }
        if words.contains("KELLOGGS") { return "KELLOGGS" }
        if words.starts(with: ["WILD", "CARD"]),
           words.count == 2 || words[2] == "INC" || sports.contains(words[2]) { return "WILDCARD" }
        if words.contains("NBAHOOPS") || line.contains(" NBA HOOPS ") || words == ["HOOPS"] { return "NBAHOOPS" }
        return nil
    }

    static func hasImprint(_ brand: String, in words: [String]) -> Bool {
        if let series = printedSeries(in: Self.words(brand)) { return printedSeries(in: words) == series }
        if let maker = compoundMaker(Self.words(brand)) { return compoundMaker(words) == maker }
        return words.contains(brand.uppercased())
    }

    static func publisher(_ brand: String) -> String {
        let tokens = words(brand)
        return compoundMaker(tokens) ?? tokens.first ?? ""
    }

    /// Compare a stand-alone club label or a complete team name from
    /// the lists. A club mentioned in a story or a stat row is inconclusive.
    func conflictingClubs(front: [ReadLine], header: [ReadLine],
                          frontCaptions: [ReadLine] = [], backCaptions: [ReadLine] = []) -> Bool {
        func club(_ line: ReadLine) -> String? {
            guard !line.text.contains(where: \.isNumber) else { return nil }
            let words = Self.words(line.text)
            guard let last = words.last, Self.clubs.contains(last), !["BLUE", "AS"].contains(last) else { return nil }
            if words.count == 1 { return last == "SOX" ? nil : last }
            guard (byName[words.joined()] ?? []).contains(where: { index in
                let entry = entries[index]
                return guide.sets[entry.set].cards[entry.card].names.contains { Self.words($0) == words && Self.isTeam($0) }
            }) else { return nil }
            return last == "SOX" ? words.suffix(2).joined(separator: " ") : last
        }
        var first = Set(front.compactMap(club)), second = Set(header.compactMap(club))
        if first.count == 1, second.count == 1, first != second { return true }
        guard !frontCaptions.isEmpty || !backCaptions.isEmpty else { return false }
        // A position may repeat one of two clubs printed together on a trade card.
        // Preserve the original check above even when additional captions disagree.
        for side in [front, header] {
            let names = Set(side.flatMap { Self.words($0.text) }).intersection(Self.clubs).subtracting(["BLUE", "AS"])
            if names.count > 1 { return false }
        }
        first.formUnion(frontCaptions.compactMap(club))
        second.formUnion(backCaptions.compactMap(club))
        return first.count == 1 && second.count == 1 && first != second
    }

    /// Only another named player beside a position can challenge a single-player
    /// card here. Places and phrases can also look like two-word names.
    func conflictingPlayer(_ captions: [ReadLine], with candidate: GuideCandidate) -> Bool {
        let title = candidate.card.player
        guard !captions.isEmpty, candidate.evidence.name == .exact, candidate.card.names.count == 1,
              entryIsPerson(candidate), !Self.isTeam(title), !title.contains(where: { "/&:".contains($0) })
        else { return false }
        return captions.contains { line in
            let name = Self.words(line.text)
            guard Self.isPersonName(name), Self.clubs.isDisjoint(with: name),
                  !Self.title(title, names: line.text) else { return false }
            return (byName[name.joined()] ?? []).contains { index in
                let entry = entries[index]
                return entry.isPerson && guide.sets[entry.set].cards[entry.card].names.contains { Self.words($0) == name }
            }
        }
    }

    /// An exact position label can challenge a product. It must never
    /// choose a product or extend the printed team or player evidence.
    static func conflictingSport(positions: [String], brand: String, front: [ReadLine] = []) -> Bool {
        let product = words(brand)
        guard let last = product.last,
              !product.contains("SOCCER"), !product.contains("MULTI"), !product.contains("MULTISPORT"),
              !product.contains("MULTISPORTS"), last != "SPORTS" else { return false }
        // Unqualified catalogue brands are baseball, even without another
        // guide row for this number. Ambiguous roles like Center provide no veto.
        let sport = sports.contains(last) ? last : "BASEBALL"
        // Require a complete front label. A sport alone or mentioned in a story
        // is not a set logo. A dual-sport design gives no unique label.
        let base = last == sport ? Array(product.dropLast()) : product
        let labels = Set(front.compactMap { line -> String? in
            guard !line.text.contains(where: \.isNumber) else { return nil }
            let fields = words(line.text)
            guard let label = fields.last, sports.contains(label) || label == "BASEBALL",
                  (!base.isEmpty && fields.dropLast().elementsEqual(base)) || fields == ["PRO", label] else { return nil }
            return label
        })
        if labels.count == 1, !labels.contains(sport) { return true }
        return positions.contains { position in
            switch position {
            case "Quarterback", "Running Back", "Wide Receiver", "Tight End", "Linebacker",
                 "Defensive End", "Defensive Tackle", "Cornerback", "Punter", "Tackle", "Safety", "Kicker":
                sport != "FOOTBALL"
            case "Point Guard", "Shooting Guard", "Small Forward", "Power Forward":
                sport != "BASKETBALL"
            case "Defenseman", "Goaltender", "Goalie", "Left Wing", "Right Wing":
                sport != "HOCKEY"
            case "Pitcher", "Shortstop", "Catcher", "First Base", "Second Base", "Third Base",
                 "Outfield", "Infield", "Designated Hitter":
                sport != "BASEBALL"
            default: false
            }
        }
    }

    /// A one-digit difference can pick a real card of the same player
    /// from a different year. Use such rivals to request a second look only.
    func rivalNumbers(player: String, brand: String, number: String, excludingYear: Int? = nil) -> Set<String> {
        let name = Self.words(player), product = GuideSet.makerKey(brand)
        guard !product.isEmpty, Self.isPersonName(name), (1...3).contains(number.count),
              number.allSatisfy({ $0.isASCII && $0.isNumber }) else { return [] }
        return Set((byName[name.joined()] ?? []).compactMap { hit in
            let entry = entries[hit], rival = entry.numberKey
            if let excludingYear, entry.year == nil || entry.year == excludingYear { return nil }
            guard entry.isPerson, rival.count == number.count, rival.allSatisfy({ $0.isASCII && $0.isNumber }),
                  zip(number, rival).filter({ $0 != $1 }).count == 1 else { return nil }
            let set = guide.sets[entry.set]
            guard GuideSet.makerKey(set.brand) == product,
                  set.cards[entry.card].names.contains(where: { Self.words($0) == name }) else { return nil }
            return rival
        })
    }

    /// An independent front name, numbered player heading and publisher imprint
    /// all agree. Reject ties across sports, sizes or subsets of the same maker.
    func sportPlayer(year: String, maker: String, number: String, player: String) -> GuideCandidate? {
        let name = Self.words(player)
        let publisher = Self.publisher(maker)
        let series = Self.printedSeries(in: Self.words(maker))
        let imprint = series.map(GuideSet.makerKey) ?? publisher.lowercased()
        guard Self.isPersonName(name), let printedYear = Int(year), !publisher.isEmpty,
              [imprint, "opc", "hoops"].contains(GuideSet.makerKey(maker)) else { return nil }
        let matches = (byNumber[GuideSet.numberKey(number)] ?? []).compactMap { index -> Entry? in
            let entry = entries[index]
            guard entry.year == printedYear, entry.maker == publisher, entry.isPerson else { return nil }
            if let series, seriesBySet[entry.set] != series { return nil }
            let card = guide.sets[entry.set].cards[entry.card]
            return card.names.contains { Self.words($0) == name } ? entry : nil
        }
        guard matches.count == 1, let entry = matches.first, entry.twinId == nil else { return nil }
        let set = guide.sets[entry.set]
        guard Self.sports.contains(where: { GuideSet.makerKey(set.brand) == imprint + $0.lowercased() }) else {
            return nil
        }
        let evidence = GuideEvidence(name: .exact, number: .printed, year: .printed, maker: .agrees)
        return GuideCandidate(setId: set.id, year: set.year, brand: set.brand, card: set.cards[entry.card],
                              evidence: evidence, score: Self.score(evidence), sizeTwin: false)
    }

    private func singlePlayer(on side: Side) -> String? {
        let named = players(on: side)
        return named.count == 1 ? named[0].name : nil
    }

    /// The players whose whole names stand on a side, each with the cards that the lists have by that name.
    private func players(on side: Side) -> [(name: String, entries: Set<Int>)] {
        // (one name can be spelled in several ways: "STEVE & CARLTON" in a list, "U. L." and "U.L. WASHINGTON")
        var names: [String: [(name: String, entry: Int)]] = [:]
        for (index, level) in side.names {
            guard level == .exact, entries[index].isPerson else { continue }
            let entry = entries[index]
            if side.isBack && !side.nameHeadings.contains(index) && side.numberedLines[index] == nil
                && !side.printedNumbers.contains(entry.numberKey) { continue }
            // Team headings can look like two-word names alongside the manager's name.
            guard let name = guide.sets[entry.set].cards[entry.card].names.first,
                  Self.clubs.isDisjoint(with: Self.words(name)) else { continue }
            names[Self.words(name).joined(), default: []].append((name, index))
        }
        return names.values.compactMap { spelled in
            Dictionary(grouping: spelled, by: \.name).max { ($0.value.count, $1.key) < ($1.value.count, $0.key) }
                .map { ($0.key, Set(spelled.map(\.entry))) }
        }.sorted { $0.name < $1.name }
    }

    /// Whether the lists have a set's card of this number as somebody else's.
    func isOtherCard(year: String, brand: String, number: String, player: String) -> Bool {
        let set = GuideSet.id(year: year, brand: brand)
        let cards = (byNumber[GuideSet.numberKey(number)] ?? []).filter { entries[$0].setId == set }
        return !cards.isEmpty && !cards.contains { index in
            guide.sets[entries[index].set].cards[entries[index].card].names.contains { Self.title($0, names: player) }
        }
    }

    /// A checklist row can name several different printings. An index hit
    /// identifies the row, but only a printed name identifies its player.
    private static func printingNames(_ card: GuideCard, on lines: [ReadLine]) -> Set<String> {
        let labels = lines.map { words($0.text) }
        return Set(card.names.filter { title in
            let name = words(title)
            return labels.contains { label in
                label == name || (label.count == name.count + 1 && label.starts(with: name)
                    && ["P", "C", "OF", "IF", "SS", "RF", "CF", "LF", "PITCHER", "CATCHER"].contains(label.last!))
            }
        })
    }

    /// Some backs place the given name above the surname. Only join
    /// consecutive centered lines under a single printed number. Require
    /// the complete literal name to appear in the checklist independently.
    private func stackedName(_ back: [ReadLine], number: String) -> String? {
        guard back.count >= 3, Self.loneNumber(back[0].text) == number else { return nil }
        let first = back[1], last = back[2]
        guard first.y > back[0].y, last.y <= 0.25,
              first.width > 0, last.width > 0, first.height > 0, last.height > 0,
              last.y - first.y >= first.height / 2, last.y - first.y <= 2 * max(first.height, last.height),
              abs(first.x + first.width / 2 - last.x - last.width / 2) <= 0.1,
              first.text.count > 1, last.text.count > 1,
              first.text.allSatisfy(\.isLetter), last.text.allSatisfy(\.isLetter) else { return nil }
        let title = (first.text + " " + last.text).uppercased()
        let name = Self.words(title)
        guard let hits = byName[name.joined()], hits.contains(where: { index in
            let entry = entries[index]
            return entry.isPerson && guide.sets[entry.set].cards[entry.card].names.contains { Self.words($0) == name }
        }) else { return nil }
        return title
    }

    /// Vintage backs can print a full legal name beside the card number and
    /// use the checklist's short name in the biography below the record.
    /// A surname or a nickname expansion alone cannot confirm the back.
    private static func confirmsNumberedName(_ name: String, headings: [ReadLine], back: [ReadLine]) -> Bool {
        let listed = words(name)
        guard listed.count == 2, headings.count == 1, let line = headings.first,
              line.y < 0.5, line.width > 0.25, line.height > 0,
              let label = line.text.split(separator: "•").first else { return false }
        let heading = label.trimmingCharacters(in: .whitespaces)
        let namePart = heading.prefix { $0 != "(" }
        let printed = words(String(namePart))
        guard isPersonName(printed), printed.last == listed.last else { return false }
        let given = listed[0]
        if namePart.count != heading.count {
            // Some numbered headings append a second family name in
            // parentheses. Require the exact given name and its biography.
            let extra = heading.dropFirst(namePart.count).dropFirst().dropLast()
            guard printed.first == given, heading.last == ")", extra.count >= 3,
                  extra.allSatisfy(\.isLetter), !nameSuffixes.contains(extra.uppercased()) else { return false }
        } else if printed.first == given {
            return true
        }
        // These forms only check compatibility. Require the actual short
        // name as a separate printed word, outside the quiz and statistics.
        let formal = ["BILL": "WILLIAM", "BOB": "ROBERT", "CHARLIE": "CHARLES", "DAVE": "DAVID",
                      "DICK": "RICHARD", "HAL": "HAROLD", "JIM": "JAMES", "TOM": "THOMAS"]
        guard given.count >= 3, printed.dropLast().contains(where: {
            $0.hasPrefix(given) || $0 == formal[given]
        }) else { return false }
        return back.contains { row in
            guard row.y > 0.55, row.width > 0.25 else { return false }
            let text = row.text.uppercased().replacingOccurrences(of: "’S", with: "")
                .replacingOccurrences(of: "'S", with: "")
            let tokens = words(text)
            return tokens.count >= 3 && tokens.contains(given)
        }
    }

    /// Examine the designated front and back independently. A name taken from the back
    /// alone cannot corroborate a front, and a season statistic cannot stand in for a number.
    func faceEvidence(front: [ReadLine], back: [ReadLine], match: GuideMatch) -> FaceEvidence {
        let face = read(front), reverse = read(back)
        var evidence = FaceEvidence()
        evidence.twin = match.answer.count == 2
        evidence.sure = match.confidence == .sure
        guard let top = match.candidates.first else { return evidence }
        let number = GuideSet.numberKey(top.card.number)
        let indices = (byNumber[number] ?? []).filter { entries[$0].setId == top.setId }
        let name = top.card.names.first ?? top.card.player
        let title = face.showsTitle(name)
        if indices.contains(where: { face.names[$0] == .exact || face.names[$0] == .team }) { evidence.front = name }
        if title { evidence.front = name }
        if indices.contains(where: { reverse.names[$0] == .exact }) { evidence.back = name }
        if reverse.isBack && (reverse.printedNumbers.contains(number)
            || indices.contains(where: { reverse.numberedLines[$0] != nil })) {
            evidence.number = top.card.number
        } else if case .shared(let printed) = top.evidence.number, reverse.printedNumbers.contains(printed) {
            evidence.number = printed
        }
        if evidence.front.isEmpty { evidence.front = singlePlayer(on: face) ?? "" }
        if evidence.back.isEmpty && !title && !reverse.isTeamRecords { evidence.back = singlePlayer(on: reverse) ?? "" }
        if evidence.back.isEmpty, evidence.sure, evidence.twin, !title, !reverse.isTeamRecords,
           evidence.front == name, evidence.number == top.card.number, top.card.names.count == 1,
           indices.count == 1, let index = indices.first, entries[index].isPerson,
           let year = reverse.copyrightYear, year == entries[index].year,
           !reverse.maker.isEmpty, reverse.maker == entries[index].maker,
           let headings = reverse.numberedLines[index],
           Self.confirmsNumberedName(name, headings: headings, back: back) {
            evidence.back = name
        }
        if evidence.back.isEmpty, evidence.sure, !evidence.twin, !evidence.front.isEmpty,
           !evidence.number.isEmpty, reverse.printedNumbers == [number], !title, !reverse.isTeamRecords,
           top.card.names.count == 1, top.evidence.name == .exact,
           top.evidence.year == .printed, top.evidence.maker == .agrees,
           let printed = stackedName(back, number: number) {
            evidence.back = printed
        }
        if top.card.names.count > 1, entryIsPerson(top) {
            let left = Self.printingNames(top.card, on: front), right = Self.printingNames(top.card, on: back)
            evidence.front = left.count == 1 ? left.first! : ""
            evidence.back = right.count == 1 ? right.first! : ""
        }
        if !evidence.front.isEmpty && !evidence.back.isEmpty && Self.words(evidence.front) != Self.words(evidence.back) {
            evidence.warning = "The names on the front and back differ. Check both images."
        } else if top.evidence.year == .conflict || top.evidence.maker == .conflict {
            evidence.warning = "The maker or year conflicts with the checklist."
        } else if reverse.isTeamRecords && evidence.front.isEmpty {
            evidence.warning = FaceEvidence.clubHeading
        } else if evidence.front.isEmpty || evidence.number.isEmpty {
            evidence.warning = "Check the name on the front and the printed number on the back."
        } else if title {
            evidence.warning = "This card lists several players. Check the title and printed number."
        } else if !evidence.sure {
            evidence.warning = match.note.isEmpty ? "Other identities could fit this reading." : match.note
        }
        return evidence
    }

    /// A checklist has a run of sequential numbers. Match that range, never the first
    /// listed player. Without a range in the guide, require the checklist's own number
    /// outside that run. Leave every such identification for the collector to check.
    private func checklist(_ sides: [Side], hints: GuideHints) -> GuideMatch? {
        let numbers = sides.reduce(into: Set<Int>()) { $0.formUnion($1.listNumbers) }
        guard numbers.count >= 8 else { return nil }
        var series: Set<Int> = []
        for start in numbers where !numbers.contains(start - 1) {
            var end = start
            while numbers.contains(end + 1) { end += 1 }
            if end - start >= 3 { series.formUnion(start ... end) }
        }
        let titled = sides.contains { $0.titleWords.contains("CHECKLIST") }
        // A player's statistics may include every number from 1 to 30. Without an
        // explicit heading there must be an extensive list on *both* sides.
        let twoLists = sides.filter { $0.listNumbers.intersection(series).count >= 8 }.count >= 2
        guard titled ? series.count >= 8 : twoLists && series.count >= 16 && series.count * 2 >= numbers.count
        else { return nil }
        let years = sides.reduce(into: Set<Int>()) { $0.formUnion($1.years) }
        let maker = sides.map(\.maker).first { !$0.isEmpty } ?? ""
        var candidates: [GuideCandidate] = []
        for index in byName["CHECKLIST"] ?? [] {
            let entry = entries[index], set = guide.sets[entry.set]
            let card = set.cards[entry.card]
            let range = card.player.split(whereSeparator: { !$0.isNumber }).compactMap { Int($0) }
            let seen = Int(entry.numberKey).map(numbers.contains) ?? false
            let support: Double
            if range.count >= 2, range[0] < range[1] {
                let overlap = series.filter { (range[0] ... range[1]).contains($0) }.count
                guard overlap >= 8, overlap * 2 >= series.count else { continue }
                support = Double(overlap) / Double(range[1] - range[0] + 1)
            } else {
                guard titled, seen, let number = Int(entry.numberKey), !series.contains(number) else { continue }
                support = 1
            }
            var evidence = GuideEvidence(name: .checklist, number: seen ? .seen : .unknown)
            if let year = entry.year, years.contains(year) { evidence.year = .possible }
            if !maker.isEmpty { evidence.maker = maker == entry.maker ? .agrees : .conflict }
            evidence.lookingThrough = hints.lookingThrough == entry.setId
            evidence.likeness = hints.likeness[entry.setId]
            candidates.append(GuideCandidate(setId: entry.setId, year: set.year, brand: set.brand,
                card: card, evidence: evidence, score: Self.score(evidence) + 3 * support, sizeTwin: false))
        }
        candidates.sort { a, b in
            if a.score != b.score { return a.score > b.score }
            let ownA = hints.ownedSets.contains(a.setId), ownB = hints.ownedSets.contains(b.setId)
            return ownA == ownB ? a.id < b.id : ownA
        }
        return GuideMatch(confidence: .unsure,
            candidates: Self.withTwins(Array(candidates.prefix(Self.mostCandidates)), in: self),
            readName: "CHECKLIST", readNumber: "", readYear: "", readMaker: maker.capitalized,
            note: "Check the series and the checklist’s own number. The names belong to the list.", isChecklist: true)
    }

    /// The cards of the lists that fit the text read on one or two sides of a card, the best first.
    ///
    /// Which side is the front does not have to be said: a side that has statistics is a back.
    public func match(sides: [[ReadLine]], hints: GuideHints = GuideHints()) -> GuideMatch {
        let read = sides.filter { !$0.isEmpty }.map(read)
        if let list = checklist(read, hints: hints) { return list }
        let backs = read.filter(\.isBack)
        let backRead = !backs.isEmpty

        var names: [Int: GuideEvidence.Name] = [:]
        // A team records panel names many athletes. Its club heading and number
        // belong to the team card, not to the first record holder in the table.
        let records = backs.first(where: \.isTeamRecords)
        if let records, records.headingClubs.count == 1, let club = records.headingClubs.first,
           records.headingNumbers.count == 1,
           read.contains(where: { !$0.isBack && $0.titleWords.contains(club) && singlePlayer(on: $0) == nil }) {
            for hit in teamCards[club] ?? [] where records.headingNumbers.contains(entries[hit].numberKey) {
                names[hit] = .team
            }
        }
        var surnames: Set<Int> = []
        for side in read where records == nil {
            for (entry, level) in side.names where names[entry] != .exact { names[entry] = level }
            for (entry, parts) in side.listed {
                if let before = names[entry] {
                    guard case .listed(let found, _) = before, found < parts.count else { continue }
                }
                names[entry] = .listed(parts.count, side.listedOf[entry] ?? parts.count)
            }
            surnames.formUnion(side.surnames)
        }
        let beside = backs.reduce(into: Set<Int>()) { $0.formUnion($1.numberedLines.keys) }
        let printed = backs.reduce(into: Set<String>()) { $0.formUnion($1.printedNumbers) }
        let seen = backs.reduce(into: Set<String>()) { $0.formUnion($1.seenNumbers) }
        let copyrightYear = backs.compactMap(\.copyrightYear).max() ?? read.compactMap(\.copyrightYear).max()
        let latestSeason = backs.compactMap(\.latestSeason).max()
        let frontYears = read.filter { !$0.isBack }.reduce(into: Set<Int>()) { $0.formUnion($1.years) }
        let maker = read.map(\.maker).first { !$0.isEmpty } ?? ""
        let sportLabels = Set(sides.joined().compactMap { Self.sportLabel(Self.words($0.text), maker: maker) })
        let series = read.reduce(into: Set<String>()) { $0.formUnion($1.series) }
        let otherMaker = maker.isEmpty ? (read.map(\.otherMaker).first { !$0.isEmpty } ?? "") : ""
        // a front that is titled as a card of several players: a player's name on it is not the card's
        let listsPlayers = read.contains { !$0.isBack && $0.hasOtherTitle }

        func yearEvidence(_ entry: Entry) -> GuideEvidence.Year {
            guard let year = entry.year else { return .unknown }
            if listsPlayers, !entry.isPerson, !frontYears.isEmpty {
                let title = guide.sets[entry.set].cards[entry.card].player
                let seasons = Self.years(in: title)
                if !seasons.isEmpty && frontYears.isDisjoint(with: seasons) { return .conflict }
            }
            if copyrightYear == year { return .printed }
            if let latestSeason, latestSeason + 1 == year { return .fits }
            if copyrightYear != nil { return .conflict }
            if let latestSeason { return latestSeason == year ? .possible : .conflict }
            if !frontYears.isEmpty {
                // "WORLD SERIES-1974" is on a card of 1975, "1974 ROOKIE PITCHERS" on one of 1974
                return frontYears.contains(year) || frontYears.contains(year - 1) ? .possible : .conflict
            }
            return .unknown
        }
        func makerEvidence(_ entry: Entry) -> GuideEvidence.Maker {
            if !sportLabels.isEmpty {
                let brand = guide.sets[entry.set].brand.uppercased()
                guard sportLabels.count == 1, let mark = sportLabels.first, let sport = mark.split(separator: " ").last,
                      brand.hasSuffix(" " + sport) else { return .conflict }
            }
            if !series.isEmpty {
                return series.count == 1 && series.first == seriesBySet[entry.set] ? .agrees : .conflict
            }
            if !otherMaker.isEmpty { return .conflict }
            if maker.isEmpty { return .unknown }
            return maker == entry.maker ? .agrees : .conflict
        }
        func numberEvidence(_ index: Int) -> GuideEvidence.Number {
            guard backRead else { return .unknown }
            let entry = entries[index]
            let number = entry.numberKey
            if beside.contains(index) || printed.contains(number) { return .printed }
            // Only suggest a suffix for an exact name in a set that really
            // shares this number. Keep the literal reading for review.
            if names[index] == .exact, printed.count == 1, let plain = printed.first,
               number.dropLast() == plain, let suffix = number.last, "abc".contains(suffix),
               guide.sets[entry.set].numbered(plain).contains(where: { GuideSet.numberKey($0.number) == number }) {
                return .shared(plain)
            }
            if seen.contains(number) { return .seen }
            return seen.isEmpty ? .unknown : .absent
        }

        // Who is a candidate: a card whose name was read; a card whose surname was read on a back
        // that has its number; and a card that shows no one player (its name is not on it) whose
        // number is printed on a back of its year.
        var chosen: [Int: GuideEvidence] = [:]
        for (index, level) in names {
            chosen[index] = GuideEvidence(name: level)
        }
        for index in surnames where chosen[index] == nil {
            if beside.contains(index) || printed.contains(entries[index].numberKey) {
                chosen[index] = GuideEvidence(name: .surname)
            }
        }
        // A clipped digit can coincide with a team card or a checklist in a
        // different sport. When both faces name the player and the imprint
        // agrees, leave the number unresolved until the reader checks it.
        let pairedPlayer = !listsPlayers && !printed.isEmpty && read.contains { face in
            !face.isBack && face.nameHeadings.contains { index in
                let entry = entries[index]
                return entry.isPerson && yearEvidence(entry) == .printed && makerEvidence(entry) == .agrees
                    && backs.contains { $0.names[index] == .exact }
            }
        }
        for number in printed where records == nil {
            for index in byNumber[number] ?? [] where !entries[index].isPerson {
                let entry = entries[index]
                let year = yearEvidence(entry)
                let titles = guide.sets[entry.set].cards[entry.card].names
                if read.contains(where: { !$0.isBack && titles.contains(where: $0.showsTitle) }) {
                    chosen[index] = GuideEvidence(name: .exact)
                } else if !pairedPlayer, chosen[index] == nil, year == .printed || year == .fits,
                          makerEvidence(entry) != .conflict {
                    chosen[index] = GuideEvidence(name: GuideEvidence.Name.none)
                }
            }
        }

        var candidates: [GuideCandidate] = chosen.map { index, evidence in
            let entry = entries[index]
            var evidence = evidence
            evidence.number = numberEvidence(index)
            evidence.year = yearEvidence(entry)
            evidence.maker = makerEvidence(entry)
            evidence.lookingThrough = hints.lookingThrough != nil
                && (hints.lookingThrough == entry.setId || hints.lookingThrough == entry.twinId)
            evidence.likeness = [hints.likeness[entry.setId], entry.twinId.flatMap { hints.likeness[$0] }]
                .compactMap { $0 }.max()
            let set = guide.sets[entry.set]
            return GuideCandidate(
                setId: entry.setId, year: set.year, brand: set.brand, card: set.cards[entry.card],
                evidence: evidence, score: Self.score(evidence), sizeTwin: false
            )
        }
        // When the number is unreadable, a player mentioned in a story on the back
        // can tie the full name on the front. Break the tie without raising confidence.
        let high = candidates.map(\.score).max() ?? 0
        let tied = candidates.filter { high - $0.score <= 0.0001 }
        // Without the series logo the publisher's ordinary set and Chrome
        // can tie. Show the ordinary set first without increasing its score.
        var plainSets = Set<String>()
        if tied.count > 1, series.isEmpty, !maker.isEmpty {
            for card in tied where card.evidence.maker == .agrees && Self.printedSeries(in: Self.words(card.brand)) == nil {
                plainSets.insert(card.setId)
            }
        }
        var frontNames = Set<String>()
        if backRead, tied.count > 1, !tied.contains(where: { $0.evidence.number == .printed }) {
            for face in read where !face.isBack && !face.hasOtherTitle {
                for i in face.nameHeadings where entries[i].isPerson {
                    frontNames.insert("\(entries[i].setId)|\(entries[i].numberKey)")
                }
            }
            frontNames.formIntersection(tied.map(\.id))
        }
        candidates.sort { a, b in
            if abs(a.score - b.score) > 0.0001 { return a.score > b.score }
            if !frontNames.isEmpty {
                let frontA = frontNames.contains(a.id), frontB = frontNames.contains(b.id)
                if frontA != frontB { return frontA }
            }
            let ownedA = hints.ownedSets.contains(a.setId), ownedB = hints.ownedSets.contains(b.setId)
            if ownedA != ownedB { return ownedA }
            if a.year != b.year { return a.year < b.year }
            if !plainSets.isEmpty {
                let plainA = plainSets.contains(a.setId), plainB = plainSets.contains(b.setId)
                if plainA != plainB { return plainA }
            }
            if a.brand != b.brand { return a.brand < b.brand }
            return a.card.number.localizedStandardCompare(b.card.number) == .orderedAscending
        }
        candidates = Self.withTwins(Array(candidates.prefix(Self.mostCandidates)), in: self)

        let readMaker = maker.isEmpty ? otherMaker : Self.otherMakers[maker] ?? maker.capitalized
        var match = GuideMatch(
            confidence: .none, candidates: candidates,
            readName: records == nil ? read.map(\.nameLine).first { !$0.isEmpty } ?? "" : "TEAM RECORDS",
            readNumber: printed.count == 1 ? printed.first! : "",
            readYear: (copyrightYear ?? latestSeason.map { $0 + 1 }).map(String.init) ?? "",
            readMaker: series.count == 1 ? series.first ?? readMaker : readMaker,
            note: "", isTeamRecords: records != nil
        )
        guard let top = candidates.first else {
            if match.isTeamRecords {
                match.note = FaceEvidence.unconfirmedClub
            } else if !otherMaker.isEmpty {
                match.note = "This reads as a \(otherMaker) card: no set of your lists."
            } else {
                match.note = read.isEmpty ? "No text could be read on the photo." : "No card of your lists has this name or number."
            }
            return match
        }

        if top.card.names.count > 1, entryIsPerson(top) {
            let labels = sides.filter { !$0.isEmpty }.map { Self.printingNames(top.card, on: $0) }
            let seen = Set(labels.flatMap { $0 })
            guard seen.count == 1, let selected = seen.first, labels.allSatisfy({ $0.count == 1 }) else {
                match.confidence = .unsure
                match.conflictingFaces = seen.count > 1 && labels.allSatisfy { $0.count == 1 }
                match.needsPrintingReview = true
                match.note = match.conflictingFaces ? "The names on the front and back differ. Check both images."
                    : "Several printings share this number. Check the name on both faces."
                return match
            }
            // The device and review suggestions use the first listed name.
            // Reorder the result only, preserving the complete local guide.
            let others = top.card.names.filter { $0 != selected }
            match.candidates[0].card.player = ([selected] + others).joined(separator: " | ")
        }

        // A complete name and number on one back can still be paired with a different front.
        // Keep the ranking for review, even when the collector narrowed the set in advance.
        if read.count == 2, entryIsPerson(top), let left = singlePlayer(on: read[0]),
           let right = singlePlayer(on: read[1]), Self.words(left) != Self.words(right) {
            match.confidence = .unsure
            match.conflictingFaces = true
            match.note = "The names on the front and back differ. Check both images."
            return match
        }

        // Somebody whom a side names, and nobody of the card: on the back of a team's card stand its players and
        // on its front the manager, and a title such as "ROOKIE PITCHERS" does not say who they are.
        let ofATeam = top.card.names.contains(where: Self.isTeam)
        let ofOnePlayer = entryIsPerson(top) && !ofATeam
        let own = Set((byNumber[GuideSet.numberKey(top.card.number)] ?? []).filter { entries[$0].setId == top.setId })
        func stranger(on side: Side) -> String? {
            let named = players(on: side)
            if !ofOnePlayer {
                // (the back of a player has the name of his team beside his position: that is no title)
                let titled = own.contains { index in
                    side.nameHeadings.contains(index) || side.names[index] == .close || !ofATeam && side.names[index] == .exact
                }
                if named.count != 1 || side.hasOtherTitle || ofATeam && side.hasManager { return nil }
                if titled && (side.isBack || !ofATeam) { return nil }
            }
            let ofTheCard = named.contains { name, entries in
                !own.isDisjoint(with: entries) || top.card.names.contains { Self.title($0, names: name) }
            }
            return ofTheCard ? nil : named.first?.name
        }

        // The whole name of another player was read: "JOHN STARKS" is not Duane Starks, and "RAMON AVILES" is
        // not the Kansas City Chiefs. A surname with a number, or a number with a year, is no answer then, and
        // neither is a player of the story whose number is among the statistics.
        let halfRead = switch top.evidence.name {
        case .surname, .close, .none: true
        case .exact: top.evidence.number == .seen
        default: false
        }
        if halfRead, let other = read.compactMap(stranger).first {
            match.confidence = .unsure
            let own = candidates.filter { candidate in
                candidate.evidence.year != .conflict && candidate.evidence.maker != .conflict
                    && candidate.card.names.contains { Self.title($0, names: other) }
            }
            if own.isEmpty {
                match.note = "\(CardLogic.nice(other)) was read, and no card of that name in your lists fits the back."
            } else {
                match.candidates = own + candidates.filter { !own.contains($0) }
                match.note = "The card number could not be read on the back."
            }
            return match
        }
        if read.contains(where: { !$0.isBack && stranger(on: $0) != nil }) {
            match.confidence = .unsure
            match.conflictingFaces = true
            match.note = "The names on the front and back differ. Check both images."
            return match
        }

        // Sure is a card whose name and number were both read, with nothing printed on it that
        // speaks against its set, when no other card can say the same. The same card in the other
        // size is no other card.
        func settled(_ candidate: GuideCandidate, rival: Bool = false) -> Bool {
            let evidence = candidate.evidence
            guard evidence.name != GuideEvidence.Name.none,
                  evidence.year != .conflict, evidence.maker != .conflict else { return false }
            if case .shared = evidence.number { return rival }
            return evidence.number == .printed
        }
        // (a card that is known by its whole name is not rivalled by one of which only the surname
        // was read: the back of a team's card lists its players by surname and number)
        func byWholeName(_ candidate: GuideCandidate) -> Bool { candidate.evidence.name != .surname }
        let twinOfTop = match.answer.count > 1 ? match.answer[1] : nil
        let rivals = candidates.filter { $0.id != top.id && $0.id != twinOfTop?.id }
        let unopposed = top.evidence.year != .conflict && top.evidence.maker != .conflict
        let lead = top.score - (rivals.first?.score ?? 0)

        if series.isEmpty, top.evidence.name == .exact, top.evidence.number == .printed,
           top.evidence.year == .printed, top.evidence.maker == .agrees {
            let selected = Self.words(match.candidates[0].card.names.first ?? top.card.player)
            let alternatives = candidates.filter {
                $0.year == top.year && $0.card.number == top.card.number && $0.evidence.name == .exact
                    && $0.evidence.maker == .agrees && $0.evidence.number == .printed
                    && $0.card.names.contains(where: { Self.words($0) == selected })
            }
            let labels = Set(alternatives.compactMap {
                Self.printedSeries(in: Self.words($0.brand)) ?? Self.sportLabel(Self.words($0.brand), maker: maker)
            })
            if !labels.isEmpty, Set(alternatives.map(\.brand)).count > 1 {
                let logos = labels.sorted().map(CardLogic.nice).joined(separator: " or ")
                match.confidence = .unsure
                match.needsSeriesReview = true
                match.note = "Check the card for \(logos). The player and number appear in more than one set."
                return match
            }
        }

        if settled(top), !rivals.contains(where: { settled($0, rival: true) && (byWholeName($0) || !byWholeName(top)) }) {
            match.confidence = .sure
        } else if unopposed, lead >= Self.leadOfALikelyCard,
                  // more than the name has to speak for it: its number on a back that was read; and
                  // for a front alone, the set that the owner named or the look of the owner's cards
                  backRead
                    ? top.evidence.number == .printed || top.evidence.number == .seen
                    : (top.evidence.lookingThrough || (top.evidence.likeness ?? 0) >= Self.likenessThatCounts)
                        && !(listsPlayers && top.evidence.name == .exact && entryIsPerson(top)) {
            match.confidence = .likely
        } else {
            match.confidence = .unsure
        }

        switch match.confidence {
        case .sure:
            match.note = twinOfTop == nil ? "" : "The same card in two sizes: a photo does not show which one this is."
        case .likely, .unsure:
            if !backRead {
                let sets = Set(candidates.map(\.setId)).count
                match.note = rivals.isEmpty
                    ? "The only card of this name in your lists. A photo of the back makes it sure."
                    : "The name is in \(sets) sets. A photo of the back says which."
            } else if case .shared(let number) = top.evidence.number {
                match.note = "Several cards share #\(number). Confirm the player and checklist entry."
            } else if top.evidence.number != .printed {
                match.note = "The card number could not be read on the back."
            } else if top.evidence.name == GuideEvidence.Name.none {
                match.note = "Found by its number and year alone: its name was not read."
            } else {
                match.note = "The name and the number do not point to one card."
            }
        case .none:
            break
        }
        return match
    }

    /// A candidate has to be this far ahead of the next to be called likely.
    static let leadOfALikelyCard = 1.0

    /// Whether a candidate is the card of one player, as its name says.
    private func entryIsPerson(_ candidate: GuideCandidate) -> Bool {
        candidate.card.names.contains { Self.isPersonName(Self.words($0)) && !$0.contains(where: \.isNumber) }
    }

    static func score(_ evidence: GuideEvidence) -> Double {
        var score = 0.0
        switch evidence.name {
        case .exact: score += 3.0
        case .close: score += 2.4
        case .team: score += 2.2
        case .checklist: score += 3
        case .listed(let found, let of): score += found >= 2 ? 3.4 : (of <= 1 ? 2.6 : 2.0)
        case .surname: score += 1.5
        case .none: break
        }
        switch evidence.number {
        case .printed: score += 4.0
        case .shared: score += 3.5
        case .seen: score += 1.0
        case .absent: score -= 1.5
        case .unknown: break
        }
        switch evidence.year {
        case .printed: score += 1.5
        case .fits: score += 1.5
        case .possible: score += 0.5
        case .conflict: score -= 2.0
        case .unknown: break
        }
        switch evidence.maker {
        case .agrees: score += 0.5
        case .conflict: score -= 2.5
        case .unknown: break
        }
        if evidence.lookingThrough { score += 1.5 }
        if let likeness = evidence.likeness { score += 1.5 * likeness }
        return score
    }

    /// Puts the same card of the other size next to every candidate of a set that has a twin, so
    /// that the two are always shown together.
    private static func withTwins(_ candidates: [GuideCandidate], in matcher: GuideMatcher) -> [GuideCandidate] {
        var result: [GuideCandidate] = []
        var placed: Set<String> = []
        let byId = Dictionary(candidates.map { ($0.id, $0) }, uniquingKeysWith: { first, _ in first })
        for candidate in candidates where !placed.contains(candidate.id) {
            var first = candidate
            placed.insert(first.id)
            guard let set = matcher.guide.sets.first(where: { $0.id == first.setId }), let twinId = set.twinId,
                  let twinSet = matcher.guide.sets.first(where: { $0.id == twinId }),
                  let twinCard = twinSet.cards.first(where: {
                      GuideSet.numberKey($0.number) == GuideSet.numberKey(first.card.number)
                  }) else {
                result.append(first)
                continue
            }
            let twinKey = "\(twinId)|\(GuideSet.numberKey(twinCard.number))"
            var twin = byId[twinKey] ?? GuideCandidate(
                setId: twinId, year: twinSet.year, brand: twinSet.brand, card: twinCard,
                evidence: first.evidence, score: first.score, sizeTwin: true
            )
            first.sizeTwin = true
            twin.sizeTwin = true
            placed.insert(twin.id)
            result.append(first)
            result.append(twin)
        }
        return result
    }
}

// MARK: - Likeness to the owner's own cards

extension GuideMatcher {
    /// How far the print of a photo is from the print of one card that the owner has, and that card's set.
    public struct PrintDistance: Sendable, Equatable {
        public var setId: String
        public var distance: Double

        public init(setId: String, distance: Double) {
            self.setId = setId
            self.distance = distance
        }
    }

    /// How far a photo is from the owner's cards of one set.
    public struct SetDistance: Sendable, Equatable {
        public var setId: String
        public var distance: Double
    }

    /// The owner needs this many cards of a set for a photo to be compared with them.
    public static let fewestCardsToCompare = 5
    /// A photo is held against this many of the set's cards that are nearest to it.
    static let nearestCardsCompared = 3
    /// The print distances between which the likeness goes from 1 down to 0.
    static let distanceOfTheSameSet = 0.58
    static let distanceOfAnotherSet = 0.72

    /// How far a photo is from the owner's cards of each set: the mean distance of its nearest
    /// cards of that set. A set of which the owner has too few cards is left out.
    public static func setDistances(from distances: [PrintDistance]) -> [SetDistance] {
        var bySet: [String: [Double]] = [:]
        for item in distances { bySet[item.setId, default: []].append(item.distance) }
        return bySet.compactMap { setId, values in
            guard values.count >= fewestCardsToCompare else { return nil }
            let nearest = values.sorted().prefix(nearestCardsCompared)
            return SetDistance(setId: setId, distance: nearest.reduce(0, +) / Double(nearest.count))
        }.sorted { $0.distance < $1.distance }
    }

    /// What the nearest of the owner's sets gets at least, however far it is: enough to go first
    /// among cards that are otherwise alike, and far too little to make one likely.
    static let leastLikenessOfTheNearest = 0.04

    /// How much a photo looks like the owner's cards of each set, from 0 to 1. It says which
    /// design a card has, not which card it is: every card of a set shares its frame and print.
    ///
    /// The distances at which a photo looks like a set were taken from scans; a photo taken by
    /// hand is further from every card. So the sets also keep their order when none is near: the
    /// nearest gets a little, the next less.
    public static func likeness(from distances: [PrintDistance]) -> [String: Double] {
        var found: [String: Double] = [:]
        let sets = setDistances(from: distances)
        for (place, item) in sets.enumerated() {
            let part = (distanceOfAnotherSet - item.distance) / (distanceOfAnotherSet - distanceOfTheSameSet)
            let byPlace = leastLikenessOfTheNearest * Double(sets.count - place) / Double(sets.count)
            found[item.setId] = max(byPlace, min(1, part))
        }
        return found
    }
}

// MARK: - Whether the owner has the card

/// What the library says of a card of the lists, as far as the phone knows the library.
public enum GuideOwnership: Sendable, Equatable {
    /// The owner has it: how many copies, and the best of them.
    case owned(count: Int, bestCardId: String)
    /// The owner collects the set and this card is on its list of missing cards.
    case missing(setTitle: String)
    /// Neither: a card of a set that the owner has no cards of, or the library was never fetched.
    case notInLibrary
}

extension GuideMatcher {
    /// Whether the owner has a card of the lists, from the cards and the missing lists that the
    /// phone last got from the server. The best copy is the one with the highest grade.
    public static func ownership(of candidate: GuideCandidate, cards: [Card], sets: [SetInventory]) -> GuideOwnership {
        let number = GuideSet.numberKey(candidate.card.number)
        let copies = cards.filter { card in
            !CardLogic.isRescan(card) && GuideSet.numberKey(card.cardNumber) == number
                && GuideSet.id(year: card.year, brand: card.brand) == candidate.setId
        }
        if !copies.isEmpty {
            func grade(_ card: Card) -> Int { CardLogic.primaryGrade(of: card) ?? 0 }
            let best = copies.max { a, b in
                grade(a) != grade(b) ? grade(a) < grade(b) : a.cardId > b.cardId
            } ?? copies[0]
            return .owned(count: copies.count, bestCardId: best.cardId)
        }
        if let set = sets.first(where: { GuideSet.id(year: $0.year, brand: $0.brand) == candidate.setId }),
           set.missing.contains(where: { GuideSet.numberKey($0.cardNumber) == number }) {
            return .missing(setTitle: set.displayTitle)
        }
        return .notInLibrary
    }
}
