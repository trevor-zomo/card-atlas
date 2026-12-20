import Foundation

// The lists of the library's sets with their prices, as the server hands them out at /api/guide
// and the phone keeps them for when the server is out of reach. Every price in here was worked out
// by the server (the cheapest variation, the dearest one named, a freak grade 9 price left out):
// the app only shows it.

/// One card of a set's list. Money is a string with two decimals, "" when the guide has none.
public struct GuideCard: Codable, Sendable, Equatable {
    public var number: String
    /// The name as the list has it. A card with variations that show different players has
    /// all their names, with " | " between them.
    public var player: String
    public var ungraded: String
    /// Nonempty only when the raw quote is a seller's asking price at this condition.
    public var askCondition: String
    public var psa1: String
    public var psa2: String
    public var psa3: String
    public var psa4: String
    public var psa5: String
    public var psa6: String
    public var psa7: String
    public var psa8: String
    public var psa9: String
    public var psa10: String
    /// What the dearest variation of the card sells for ungraded, and which one that is; "" when it has none.
    public var dearest: String
    public var dearestName: String

    enum CodingKeys: String, CodingKey {
        case number, player, ungraded, psa1, psa2, psa3, psa4, psa5, psa6, psa7, psa8, psa9, psa10, dearest
        case askCondition = "ask_condition"
        case dearestName = "dearest_name"
    }

    public init(
        number: String,
        player: String,
        ungraded: String = "",
        askCondition: String = "",
        psa1: String = "",
        psa2: String = "",
        psa3: String = "",
        psa4: String = "",
        psa5: String = "",
        psa6: String = "",
        psa7: String = "",
        psa8: String = "",
        psa9: String = "",
        psa10: String = "",
        dearest: String = "",
        dearestName: String = ""
    ) {
        self.number = number
        self.player = player
        self.ungraded = ungraded
        self.askCondition = askCondition
        self.psa1 = psa1
        self.psa2 = psa2
        self.psa3 = psa3
        self.psa4 = psa4
        self.psa5 = psa5
        self.psa6 = psa6
        self.psa7 = psa7
        self.psa8 = psa8
        self.psa9 = psa9
        self.psa10 = psa10
        self.dearest = dearest
        self.dearestName = dearestName
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        number = GuideDecoding.text(c, .number)
        player = GuideDecoding.text(c, .player)
        ungraded = GuideDecoding.text(c, .ungraded)
        askCondition = GuideDecoding.text(c, .askCondition)
        psa1 = GuideDecoding.text(c, .psa1)
        psa2 = GuideDecoding.text(c, .psa2)
        psa3 = GuideDecoding.text(c, .psa3)
        psa4 = GuideDecoding.text(c, .psa4)
        psa5 = GuideDecoding.text(c, .psa5)
        psa6 = GuideDecoding.text(c, .psa6)
        psa7 = GuideDecoding.text(c, .psa7)
        psa8 = GuideDecoding.text(c, .psa8)
        psa9 = GuideDecoding.text(c, .psa9)
        psa10 = GuideDecoding.text(c, .psa10)
        dearest = GuideDecoding.text(c, .dearest)
        dearestName = GuideDecoding.text(c, .dearestName)
    }

    /// The names that the list has for the card: one, but for a card whose variations show different players.
    public var names: [String] {
        player.components(separatedBy: " | ").map { $0.trimmingCharacters(in: .whitespaces) }.filter { !$0.isEmpty }
    }

    public func price(at grade: Int) -> String {
        switch grade {
        case 0: ungraded
        case 1: psa1
        case 2: psa2
        case 3: psa3
        case 4: psa4
        case 5: psa5
        case 6: psa6
        case 7: psa7
        case 8: psa8
        case 9: psa9
        case 10: psa10
        default: ""
        }
    }

    public var hasPrice: Bool {
        (0...10).contains { !price(at: $0).isEmpty }
    }
}

/// One set of the lists: its year, its maker and its cards in the order of their numbers.
public struct GuideSet: Codable, Sendable, Equatable, Identifiable {
    public var year: String
    public var brand: String
    /// The maker under which the same year has this set in its other size ("TOPPS MINI" for 1975
    /// Topps); "" for a set without one. The two share their cards, numbers and print.
    public var twin: String
    public var cards: [GuideCard]

    public var id: String { GuideSet.id(year: year, brand: brand) }
    public var title: String { SetInventory.title(year: year, brand: brand) }
    private var checklistLabels: (season: String, sport: String) {
        let label = brand.uppercased()
        if (label.hasSuffix(" BASKETBALL") || label.hasSuffix(" HOCKEY")), year.count == 4, let start = Int(year) {
            return (year + "–" + String(start + 1).suffix(2), "")
        }
        let named = GuideMatcher.sports.contains(where: { label.hasSuffix(" " + $0) }) || label.hasSuffix(" BASEBALL")
        return (year, named ? "" : " Baseball")
    }

    /// Distinguish the original baseball lists from other sports by the same maker.
    public var checklistTitle: String {
        let labels = checklistLabels
        return SetInventory.title(year: labels.season, brand: brand) + labels.sport
    }

    fileprivate var checklistKey: String {
        // The display substitutions only change case for ASCII makers. Keep full
        // title formatting for Unicode names whose capitalization can expand.
        let labels = checklistLabels
        let text = brand.utf8.allSatisfy { $0 < 128 } ? labels.season + brand + labels.sport : checklistTitle
        let alias = Self.makerKey(brand).hasPrefix("opeechee") ? "opc" : ""
        return Self.makerKey(text) + alias
    }

    /// A printed 67W or MW67 is a specific regional card. Never infer a region from 67 alone.
    fileprivate func searchTerm(_ word: String) -> String {
        if ["fleerupdate", "collectorschoiceupdate"].contains(Self.makerKey(brand)),
           let number = GuideMatcher.seriesNumber(Self.numberKey(word)),
           number.hasPrefix("u-") { return "#" + number }
        guard year == "1981", ["toppsbasketball", "toppshockey"].contains(Self.makerKey(brand)),
              let number = GuideMatcher.regionalNumber(Self.numberKey(word)) else { return word }
        return "#" + number
    }

    /// When a printed number is shared, the checklist may distinguish the cards as 57A and 57B.
    /// Prefer an exact match and never infer a series or a region from a plain number.
    func numbered(_ number: String) -> [GuideCard] {
        let numeric = number.allSatisfy(\.isNumber)
        let a = number + "a", b = number + "b", c = number + "c"
        var exact: [GuideCard] = [], shared: [GuideCard] = []
        for card in cards {
            let key = Self.numberKey(card.number)
            if key == number { exact.append(card) }
            else if numeric && (key == a || key == b || key == c) { shared.append(card) }
        }
        guard exact.isEmpty, shared.count >= 2 else { return exact }
        let keys = Set(shared.map { Self.numberKey($0.number) })
        return keys.contains(a) && keys.contains(b) ? shared : []
    }
    /// The other size of this set, as the id of that set; `nil` when it has none.
    public var twinId: String? { twin.isEmpty ? nil : GuideSet.id(year: year, brand: twin) }

    /// How a set is told from the others: its year and its maker, however the maker is spelled.
    public static func id(year: String, brand: String) -> String {
        "\(year.trimmingCharacters(in: .whitespaces))|\(makerKey(brand))"
    }

    public static func makerKey(_ brand: String) -> String {
        let maker = brand.lowercased().unicodeScalars.filter { $0.isASCII && CharacterSet.alphanumerics.contains($0) }
        return String(String.UnicodeScalarView(maker))
    }

    /// A card number as cards are found by: without "#" and in small letters.
    public static func numberKey(_ number: String) -> String {
        if number.utf8.allSatisfy({ (48...57).contains($0) }) { return number }
        var text = number.trimmingCharacters(in: .whitespaces)
        while text.hasPrefix("#") { text.removeFirst() }
        return text.lowercased()
    }

    public init(year: String, brand: String, twin: String = "", cards: [GuideCard]) {
        self.year = year
        self.brand = brand
        self.twin = twin
        self.cards = cards
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        year = GuideDecoding.text(c, .year)
        brand = GuideDecoding.text(c, .brand)
        twin = GuideDecoding.text(c, .twin)
        cards = (try? c.decode([GuideCard].self, forKey: .cards)) ?? []
    }
}

/// The whole export. A server that has no lists sends one without sets.
public struct OfflineGuide: Codable, Sendable, Equatable {
    public var format: Int
    /// Changes when a card, a name or a price of the lists does: /api/state names the server's.
    public var version: String
    public var madeAt: String
    public var sets: [GuideSet]

    public var cardCount: Int { sets.reduce(0) { $0 + $1.cards.count } }

    public enum Results: Sendable, Equatable {
        case index([GuideSet])
        case cards([GuideSet])
    }

    /// A sport, season or maker narrows the index. Search player names and exact printed
    /// numbers across sets, or just inside the chosen checklist. Preserve the original prices.
    public func browse(_ search: String, inSet selected: String? = nil) -> Results {
        let words = search.lowercased().split(whereSeparator: \.isWhitespace).filter { $0 != "#" }.map(String.init)
        if words.isEmpty && selected == nil { return .index(sets) }
        let needsTitle = selected == nil && words.contains { !$0.hasPrefix("#") }
        let groups = sets.filter { selected == nil || $0.id == selected }.map { set in
            let key = needsTitle ? set.checklistKey : ""
            let terms = words.filter { !needsTitle || $0.hasPrefix("#") || !key.contains(GuideSet.makerKey($0)) }
                .map(set.searchTerm)
            return (set, terms)
        }
        if selected == nil {
            let index = groups.compactMap { set, terms in terms.isEmpty ? set : nil }
            if !index.isEmpty || groups.isEmpty { return .index(index) }
        }
        return .cards(groups.compactMap { set, terms in
            if terms.isEmpty { return set }
            var result = set
            let numbers = Set(terms.filter { $0.hasPrefix("#") }.map(GuideSet.numberKey))
            guard numbers.count <= 1 else { return nil }
            let names = terms.filter { !$0.hasPrefix("#") }
            if let number = numbers.first { result.cards = set.numbered(number) }
            if !names.isEmpty {
                result.cards = result.cards.filter { card in
                    let title = (card.number + " " + card.player).lowercased()
                    return names.allSatisfy { title.contains($0) }
                }
            }
            return result.cards.isEmpty ? nil : result
        })
    }

    enum CodingKeys: String, CodingKey {
        case format, version, sets
        case madeAt = "made_at"
    }

    public init(format: Int = 1, version: String, madeAt: String = "", sets: [GuideSet]) {
        self.format = format
        self.version = version
        self.madeAt = madeAt
        self.sets = sets
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        format = (try? c.decode(Int.self, forKey: .format)) ?? 1
        version = GuideDecoding.text(c, .version)
        madeAt = GuideDecoding.text(c, .madeAt)
        sets = (try? c.decode([GuideSet].self, forKey: .sets)) ?? []
    }
}

enum GuideDecoding {
    /// A text of the export, read leniently: a number is taken as its text, anything else as "".
    static func text<Key: CodingKey>(_ c: KeyedDecodingContainer<Key>, _ key: Key) -> String {
        guard c.contains(key) else { return "" }
        if let text = try? c.decodeIfPresent(String.self, forKey: key) { return text }
        if let whole = try? c.decodeIfPresent(Int.self, forKey: key) { return String(whole) }
        if let number = try? c.decodeIfPresent(Double.self, forKey: key) { return String(format: "%.2f", number) }
        return ""
    }
}

/// What the phone knows of the lists that it keeps, without reading them.
public struct GuideInfo: Codable, Sendable, Equatable {
    public var version: String
    public var fetchedAt: Date
    public var serverURL: String
    public var libraryKey: String?
    public var cards: Int
    public var sets: Int

    public init(version: String, fetchedAt: Date, serverURL: String, cards: Int, sets: Int, libraryKey: String? = nil) {
        self.version = version
        self.fetchedAt = fetchedAt
        self.serverURL = serverURL
        self.libraryKey = libraryKey
        self.cards = cards
        self.sets = sets
    }
}

public enum GuideStoreError: LocalizedError, Sendable {
    case notAGuide

    public var errorDescription: String? {
        "What the server sent is not a list of sets and prices."
    }
}

/// Keeps the lists on the phone, in a folder that the system does not empty by itself (Application
/// Support, not the caches) and that "Clear offline cache" leaves alone.
public actor OfflineGuideStore {
    private let folder: URL
    private let guideURL: URL
    private let infoURL: URL

    public init(directory: URL? = nil) {
        let base: URL
        if let directory {
            base = directory
        } else {
            let appSupport = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask).first
                ?? FileManager.default.temporaryDirectory
            base = appSupport.appendingPathComponent("CardGrading/OfflineGuide", isDirectory: true)
        }
        folder = base
        guideURL = base.appendingPathComponent("guide.json")
        infoURL = base.appendingPathComponent("info.json")
    }

    /// The lists that are kept and what is known of them; `nil` when there are none, or they cannot be read.
    public func load() -> (guide: OfflineGuide, info: GuideInfo)? {
        guard let data = try? Data(contentsOf: guideURL),
              let guide = try? JSONDecoder().decode(OfflineGuide.self, from: data) else {
            return nil
        }
        return (guide, info() ?? GuideInfo(
            version: guide.version,
            fetchedAt: (try? guideURL.resourceValues(forKeys: [.contentModificationDateKey]))?.contentModificationDate ?? Date(),
            serverURL: "",
            cards: guide.cardCount,
            sets: guide.sets.count
        ))
    }

    public func info() -> GuideInfo? {
        guard let data = try? Data(contentsOf: infoURL) else { return nil }
        let decoder = JSONDecoder()
        decoder.dateDecodingStrategy = .iso8601
        return try? decoder.decode(GuideInfo.self, from: data)
    }

    /// Keeps what the server sent, in place of what was kept before. Throws when it is no export.
    @discardableResult
    public func save(_ data: Data, serverURL: String, fetchedAt: Date = Date(),
                     libraryKey: String? = nil) throws -> (guide: OfflineGuide, info: GuideInfo) {
        guard let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any], object["sets"] is [Any],
              let guide = try? JSONDecoder().decode(OfflineGuide.self, from: data) else {
            throw GuideStoreError.notAGuide
        }
        let info = GuideInfo(
            version: guide.version,
            fetchedAt: fetchedAt,
            serverURL: serverURL,
            cards: guide.cardCount,
            sets: guide.sets.count,
            libraryKey: libraryKey
        )
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        try data.write(to: guideURL, options: .atomic)
        let encoder = JSONEncoder()
        encoder.dateEncodingStrategy = .iso8601
        try encoder.encode(info).write(to: infoURL, options: .atomic)
        return (guide, info)
    }

    public func remove() {
        try? FileManager.default.removeItem(at: guideURL)
        try? FileManager.default.removeItem(at: infoURL)
    }
}
