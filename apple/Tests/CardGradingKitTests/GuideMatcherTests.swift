import Foundation
import Testing
@testable import CardGradingKit

// The text in these tests is what Apple Vision read on scans of the owner's cards (Lenn Sakata's
// 1981 Fleer, Bob Robertson's 1975 Topps Mini, the 1975 Orioles team card, the '74 victory
// leaders, John Morris's back with its misread copyright year), with where each piece stood.

private func line(_ text: String, _ x: Double = 0.1, _ y: Double = 0.5, _ width: Double = 0.3, _ height: Double = 0.03) -> ReadLine {
    ReadLine(text, x: x, y: y, width: width, height: height)
}

private func card(_ number: String, _ player: String, _ ungraded: String = "1.00", psa9: String = "") -> GuideCard {
    GuideCard(number: number, player: player, ungraded: ungraded, psa9: psa9)
}

private let topps75: [GuideCard] = [
    card("5", "NOLAN RYAN"), card("117", "BALTIMORE ORIOLES"), card("123", "JOHNNY BRIGGS"),
    card("310", "1974 VICTORY LEADERS"), card("409", "BOB ROBERTSON", "1.10", psa9: "33.00"),
    card("491", "DOYLE ALEXANDER"), card("500", "NOLAN RYAN", "38.94", psa9: "4500.00"),
    card("577", "JOHN MORRIS"), card("659", "BOB APODACA"),
]

private let guide = OfflineGuide(version: "test", sets: [
    GuideSet(year: "1971", brand: "TOPPS", cards: [card("106", "TOM DUKES"), card("477", "EARL WEAVER")]),
    GuideSet(year: "1975", brand: "TOPPS", twin: "TOPPS MINI", cards: topps75),
    GuideSet(year: "1975", brand: "TOPPS MINI", twin: "TOPPS", cards: topps75),
    GuideSet(year: "1976", brand: "TOPPS", cards: [card("449", "BOB ROBERTSON"), card("577", "MARC HILL")]),
    GuideSet(year: "1978", brand: "TOPPS", cards: [card("577", "A'S TEAM")]),
    GuideSet(year: "1981", brand: "FLEER", cards: [
        card("44", "FRANK WHITE"), card("80", "BUCKY DENT"),
        GuideCard(number: "87", player: "GRAIG NETTLES", ungraded: "2.73", psa9: "31.00", dearest: "11.42",
                  dearestName: "GRAIG NETTLES (CRAIG ON BACK)"),
        card("194", "LENN SAKATA", "1.07"), card("247", "BOBBY COX"),
    ]),
    GuideSet(year: "1981", brand: "TOPPS", cards: [card("287", "LENN SAKATA")]),
    GuideSet(year: "1982", brand: "FLEER", cards: [card("33", "BUCKY DENT"), card("177", "LENN SAKATA")]),
    GuideSet(year: "1982", brand: "TOPPS", cards: [
        card("21", "ORIOLES FUTURE STARS: BOB BONNER / CAL RIPKEN / JEFF SCHNEIDER", "60.00"),
        card("136", "LENN SAKATA"),
    ]),
])

private let matcher = GuideMatcher(guide: guide)

private let sakataFront = [
    line("Orioles", 0.08, 0.81, 0.23, 0.08), line("Fridles", 0.30, 0.37, 0.37, 0.19),
    line("LENN SAKATA", 0.45, 0.83, 0.36, 0.04), line("OUTFIELD", 0.51, 0.88, 0.24, 0.03),
]

/// The back of a 1981 Fleer card: the number large in the top left corner, the statistics small.
private func fleerBack(number: String? = "194", extraFigure: String? = nil) -> [ReadLine] {
    var lines = [
        line("LENN SAKATA", 0.26, 0.09, 0.45, 0.07), line("ORIOLES-OUTFIELD", 0.27, 0.17, 0.43, 0.06),
        line("ML AVG", 0.81, 0.10, 0.03, 0.13), line(".191", 0.86, 0.14, 0.07, 0.06),
        line("COMPLETE MAJOR AND MINOR LEAGUE BATTING RECORD", 0.12, 0.27, 0.80, 0.04),
        line("1975", 0.10, 0.37, 0.05, 0.03), line("Thetford Mines", 0.16, 0.37, 0.13, 0.03),
        line("1979", 0.10, 0.59, 0.05, 0.03), line("Brewers", 0.16, 0.59, 0.07, 0.03),
        line("1980", 0.10, 0.65, 0.05, 0.03), line("Orioles", 0.16, 0.65, 0.06, 0.03),
        line("Major League Totals", 0.10, 0.68, 0.18, 0.03),
        line(".257", 0.31, 0.37, 0.05, 0.03), line("121", 0.36, 0.37, 0.03, 0.03), line("63", 0.48, 0.38, 0.03, 0.03),
        line("64", 0.48, 0.41, 0.02, 0.03), line("23", 0.58, 0.41, 0.03, 0.03), line("130", 0.36, 0.69, 0.03, 0.03),
        line("329", 0.41, 0.69, 0.03, 0.03), line("44", 0.88, 0.69, 0.03, 0.03),
        line("© 1981 FLEER CORP., PHILA., PRINTED IN USA", 0.93, 0.35, 0.02, 0.49),
        line("Height 5'9'', Weight 160, Bats Right, Throws Right", 0.25, 0.86, 0.52, 0.04),
        line("Born 6-8-53, Place Honolulu, Haw., Home Honolulu, Haw.", 0.22, 0.89, 0.58, 0.05),
    ]
    if let number { lines.insert(line(number, 0.09, 0.14, 0.07, 0.05), at: 0) }
    if let extraFigure { lines.append(line(extraFigure, 0.52, 0.56, 0.03, 0.03)) }
    return lines
}

private let robertsonFront = [
    line("PIRATES", 0.10, 0.03, 0.74, 0.09), line("УЛІSАТE", 0.15, 0.63, 0.55, 0.20),
    line("1st Base", 0.74, 0.83, 0.15, 0.03), line("BOB ROBERTSON", 0.10, 0.90, 0.59, 0.04),
]

/// The back of a 1975 Topps card: the number beside the player's full first names, and the record below.
private func topps75Back(
    number: String = "409",
    name: String = "ROBERT EUGENE ROBERTSON • 1B",
    copyright: String = "* © 1975 TOPPS CHEWING GUM, INC. PRTD IN U.S.A",
    seasons: [String] = ["1967", "1969", "1971", "1972", "1973"],
    extraFigure: String? = nil
) -> [ReadLine] {
    var lines = [
        line("Height: 6 1 Weight: 212", 0.08, 0.08, 0.38, 0.03), line("Bats: Right Throws: Right", 0.08, 0.10, 0.41, 0.03),
        line("Born: 10-2-46, Frostburg", 0.08, 0.13, 0.37, 0.03),
        line(number, 0.06, 0.37, 0.10, 0.03), line(name, 0.19, 0.37, 0.72, 0.04),
        line("MAJOR LEAGUE BATTING RECORD", 0.20, 0.45, 0.58, 0.02), line("YEAR CLUB", 0.07, 0.50, 0.13, 0.02),
        line("1974 PIRATES", 0.07, 0.69, 0.16, 0.02), line("MAJOR LEAGUE TOTALS", 0.07, 0.72, 0.24, 0.02),
        line("35", 0.38, 0.54, 0.04, 0.02), line("390", 0.36, 0.58, 0.05, 0.02), line("469", 0.36, 0.61, 0.05, 0.02),
        line("306", 0.36, 0.63, 0.05, 0.02), line("112", 0.45, 0.58, 0.05, 0.02), line("127", 0.45, 0.61, 0.05, 0.02),
        line("82", 0.77, 0.58, 0.06, 0.02), line(".271", 0.86, 0.61, 0.05, 0.02), line("296 245", 0.78, 0.72, 0.13, 0.02),
        line("son in 1974, in drive for N.L.-East Flag.", 0.09, 0.86, 0.82, 0.04),
        line(copyright, 0.09, 0.95, 0.81, 0.02),
    ]
    for (index, season) in seasons.enumerated() {
        lines.append(line(season, 0.07, 0.54 + 0.025 * Double(index), 0.06, 0.02))
    }
    if let extraFigure { lines.append(line(extraFigure, 0.54, 0.66, 0.04, 0.02)) }
    return lines
}

/// The back of Ron Bryant's 1971 Topps card: its year is only in the one season of the record, which stands above
/// the totals of the career.
private func topps71Back(season: String? = "1970", innings: String = "158", name: String = "RON BRYANT",
                         number: String = "621") -> [ReadLine] {
    var lines = [
        line(number, 0.075, 0.055, 0.062, 0.050), line("* OT.C.G. PRTD. IN U.S.A.", 0.041, 0.308, 0.026, 0.426),
        line(name, 0.603, 0.090, 0.298, 0.055), line("SAN FRANCISCO GIANTS PITCHER", 0.554, 0.146, 0.399, 0.030),
        line("with 2.97 ERA at Fresno, 1967.", 0.552, 0.346, 0.400, 0.054),
        line("FIRST GAME IN MAJORS - 1967", 0.558, 0.614, 0.367, 0.044),
        line("MAJOR LEAGUE PITCHING RECORD", 0.238, 0.769, 0.571, 0.041),
        line("LIFE", 0.094, 0.905, 0.061, 0.028), line("34", 0.188, 0.867, 0.030, 0.029), line("51", 0.188, 0.909, 0.024, 0.026),
        line("96", 0.271, 0.872, 0.026, 0.023), line(innings, 0.258, 0.909, 0.045, 0.026),
        line("103", 0.556, 0.872, 0.036, 0.026), line("166", 0.553, 0.911, 0.038, 0.026),
        line("58", 0.635, 0.872, 0.026, 0.026), line("89", 0.633, 0.914, 0.024, 0.023),
        line("4.78", 0.915, 0.877, 0.045, 0.026), line("4.61", 0.912, 0.916, 0.045, 0.029),
    ]
    if let season { lines.append(line(season, 0.096, 0.869, 0.049, 0.026)) }
    return lines
}

@Suite("GuideMatcher")
struct GuideMatcherTests {
    @Test("A front alone names the card in every set that has it, and is never sure")
    func frontAloneIsNeverSure() {
        let match = matcher.match(sides: [sakataFront])
        #expect(match.confidence == .unsure)
        #expect(Set(match.candidates.map(\.setId)) == ["1981|fleer", "1981|topps", "1982|fleer", "1982|topps"])
        #expect(match.candidates.allSatisfy { $0.card.player == "LENN SAKATA" && $0.evidence.name == .exact })
        #expect(match.candidates.allSatisfy { $0.evidence.number == .unknown })
        #expect(match.note.contains("4 sets") && match.note.contains("back"))
        #expect(match.readName == "LENN SAKATA")

        // also when only one set of the lists has the name: the card could be of a set that is not listed
        let dukes = matcher.match(sides: [[line("PADRES"), line("tom dukes"), line("pitcher")]])
        #expect(dukes.confidence == .unsure && dukes.candidates.map(\.id) == ["1971|topps|106"])
        #expect(dukes.note.hasPrefix("The only card of this name"))
    }

    @Test("Among cards that are alike, those of the sets that the owner has cards of go first")
    func ownedSetsGoFirst() {
        let match = matcher.match(sides: [sakataFront], hints: GuideHints(ownedSets: ["1982|topps"]))
        #expect(match.confidence == .unsure && match.candidates.first?.id == "1982|topps|136")
        #expect(match.candidates.dropFirst().map(\.setId) == ["1981|fleer", "1981|topps", "1982|fleer"])
    }

    @Test("The set that the owner is looking through goes first, and is likely, not sure")
    func theSetThatTheOwnerNames() {
        let match = matcher.match(sides: [sakataFront], hints: GuideHints(lookingThrough: "1982|fleer"))
        #expect(match.confidence == .likely)
        #expect(match.candidates.first?.id == "1982|fleer|177")
        #expect(match.candidates.first?.reasons.contains("the set you are looking through") == true)
        #expect(match.candidates.count == 4)
    }

    @Test("The likeness to the owner's own cards of a set puts that set first; a faint one changes nothing")
    func theLookOfTheOwnersCards() {
        let alike = matcher.match(sides: [sakataFront], hints: GuideHints(likeness: ["1981|fleer": 0.9, "1982|topps": 0.1]))
        #expect(alike.confidence == .likely && alike.candidates.first?.id == "1981|fleer|194")
        #expect(alike.candidates.first?.reasons.contains("looks like your cards of this set") == true)

        let faint = matcher.match(sides: [sakataFront], hints: GuideHints(likeness: ["1981|fleer": 0.3]))
        #expect(faint.confidence == .unsure && faint.candidates.first?.id == "1981|fleer|194")
    }

    @Test("Front and back: the name with the card number is sure, and says which set")
    func nameAndNumberAreSure() {
        let match = matcher.match(sides: [sakataFront, fleerBack()])
        #expect(match.confidence == .sure && match.note.isEmpty)
        let first = match.candidates[0]
        #expect(first.id == "1981|fleer|194" && first.card.ungraded == "1.07" && !first.sizeTwin)
        #expect(first.evidence.name == .exact && first.evidence.number == .printed)
        #expect(first.evidence.year == .printed && first.evidence.maker == .agrees)
        #expect(first.reasons == ["name read", "number 194 read", "printed 1981", "maker read"])
        #expect(match.answer.map(\.id) == ["1981|fleer|194"])
        // the same player's cards of other sets stay in the list, behind it
        #expect(match.candidates.count == 4 && match.candidates[1].score < first.score - 3)
        #expect((match.readNumber, match.readYear, match.readMaker) == ("194", "1981", "Fleer"))

        // the back alone is enough when it prints the name as the list has it
        #expect(matcher.match(sides: [fleerBack()]).confidence == .sure)
    }

    @Test("A card that does not fill the photo: the number is in a corner of what is printed, not of the photo")
    func cardThatDoesNotFillThePhoto() {
        // the same back, photographed from further away: it takes up the middle of the picture
        let smaller = fleerBack().map { ReadLine($0.text, x: 0.22 + 0.5 * $0.x, y: 0.30 + 0.4 * $0.y, width: 0.5 * $0.width, height: 0.4 * $0.height) }
        let match = matcher.match(sides: [smaller])
        #expect(match.confidence == .sure && match.candidates.first?.id == "1981|fleer|194")
        #expect(match.candidates.first?.evidence.number == .printed)
    }

    @Test("A player's name on a card that is titled as a card of several players is not called likely")
    func titledAsACardOfSeveralPlayers() {
        let front = [line("1964-MOST VALUABLE PLAYERS", 0.16, 0.08, 0.69, 0.08), line("BOB APODACA", 0.1, 0.8, 0.3, 0.03)]
        let alike = GuideHints(likeness: ["1975|toppsmini": 1.0])
        let match = matcher.match(sides: [front], hints: alike)
        // the set may well be right; the card is not the player's own, and it is not said to be
        #expect(match.confidence == .unsure && match.candidates.first?.card.player == "BOB APODACA")
        // the same name on a card without such a title is
        let own = matcher.match(sides: [[line("METS"), line("BOB APODACA", 0.1, 0.8, 0.3, 0.03)]], hints: alike)
        #expect(own.confidence == .likely && own.answer.map(\.card.number) == ["659", "659"])
    }

    @Test("Use the number beside a leaders heading and the full title across both faces")
    func leadersHeading() {
        let list = OfflineGuide(version: "leaders", sets: [
            GuideSet(year: "1975", brand: "TOPPS MINI", cards: [
                card("309", "1974 STOLEN BASE LEADERS"), card("54", "ERIC SODERHOLM"),
                card("2", "LOU BROCK"), card("121", "BILL NORTH")
            ])
        ])
        let front = [line("STOLEN BASE LEADERS-1974"), line("BILL NORTH"), line("LOU BROCK")]
        let back = [line("309 74 STOLEN BASE LDRS", 0.07, 0.05, 0.82, 0.059),
                    line("1. Bill North"), line("54", 0.9, 0.23, 0.04, 0.02),
                    line("2"), line("38"), line("36"), line("© 1975 TOPPS CHEWING GUM")]
        let reading = OnDeviceCardReader.interpret(
            front: SideOCRResult(lines: front), back: SideOCRResult(lines: back), matcher: GuideMatcher(guide: list)
        )
        #expect(reading.cardNumber == "309")
        #expect(reading.player == "1974 STOLEN BASE LEADERS")
        #expect(reading.evidence?.number == "309")
        #expect(reading.evidence?.front == reading.player)
        #expect(reading.evidence?.warning.contains("several players") == true)
        let differentSeason = [line("STOLEN BASE LEADERS-1972"), line("BILL NORTH"), line("LOU BROCK")]
        let conflicting = GuideMatcher(guide: list).match(sides: [differentSeason, back])
        #expect(conflicting.confidence != .sure)
    }

    @Test("A tilted table keeps the card number beside its heading and ignores the first statistic")
    func tiltedTableHeading() {
        let front = [line("'74 VICTORY LEADERS"), line("JIM HUNTER")]
        let back = [
            line("310", 0.19, 0.188, 0.064, 0.027), line("'74 VICTORY LDRS", 0.30, 0.145, 0.37, 0.064),
            line("5", 0.16, 0.34, 0.04, 0.05), line("Nolan Ryan", 0.24, 0.34, 0.22, 0.045),
            line("24"), line("26"), line("12"), line("© 1975 TOPPS"),
        ]
        let result = matcher.match(sides: [front, back])
        #expect(result.readNumber == "310")
        #expect(result.candidates.first?.card.number == "310")
        #expect(result.candidates.first { $0.card.number == "5" }?.evidence.number != .printed)
    }

    @Test("A number beside a postseason heading outranks the series year, game number and box score")
    func seriesGameHeading() {
        let guide = OfflineGuide(version: "playoffs", sets: [
            GuideSet(year: "1975", brand: "TOPPS", cards: [
                card("4", "HANK AARON"), card("464", "WORLD SERIES GAME 4"), card("465", "WORLD SERIES GAME 5")
            ]),
            GuideSet(year: "1976", brand: "TOPPS", cards: [card("462", "1975 WORLD SERIES")])
        ])
        let reader = GuideMatcher(guide: guide)
        for title in ["1974 WORLD SERIES", "1974 WORLD SEKIES"] {
            let front = [line("OAKLAND 5"), line("LOS ANGELES 2"), line("WORLD SERIES-1974"), line("GAME 4")]
            let back = [
                line("464", 0.18, 0.151, 0.069, 0.031), line(title, 0.285, 0.103, 0.43, 0.067),
                line("Game #4-at Oakland, Wed., Oct. 16", 0.26, 0.128, 0.47, 0.072), line("TOTALS"),
                line("4"), line("2"), line("1"), line("7"), line("© 1975 TOPPS"),
            ]
            let result = reader.match(sides: [front, back])
            #expect(result.readNumber == "464")
            #expect(result.candidates.first?.card.number == "464")
            #expect(result.confidence != .sure)
        }
    }

    @Test("An isolated player name on the front breaks a tie with someone mentioned in a story")
    func titleBeforeAnecdote() {
        let guide = OfflineGuide(version: "prose", sets: [
            GuideSet(year: "1975", brand: "TOPPS", cards: [card("17", "EDDIE LEON"), card("52", "BILL BUTLER")])
        ])
        let front = [line("TWINS"), line("Pitcher"), line("BILL BUTLER")]
        let back = [line("HEIGHT"), line("BATS"), line("The only hit came from Eddie Leon."), line("© 1975 TOPPS")]
        for sides in [[front, back], [back, front]] {
            let result = GuideMatcher(guide: guide).match(sides: sides)
            #expect(result.candidates.first?.card.player == "BILL BUTLER")
            #expect(result.confidence == .unsure)
            #expect(result.readNumber.isEmpty)
        }
    }

    @Test("An award heading and its year identify the title, not an athlete in the picture")
    func awards() {
        let list = OfflineGuide(version: "awards", sets: [
            GuideSet(year: "1975", brand: "TOPPS MINI", cards: [
                card("192", "1954 MVP'S"), card("193", "1955 MVP'S"), card("24", "WILLIE MAYS")
            ])
        ])
        let front = [line("1954-MOST VALUABLE PLAYERS"), line("YOGI BERRA"), line("WILLIE MAYS")]
        let back = [line("192 MOST VALUABLE PLAYERS-1954", 0.07, 0.05, 0.82, 0.05),
                    line("For Yogi Berra"), line("© 1975 TOPPS CHEWING GUM")]
        let match = GuideMatcher(guide: list).match(sides: [front, back])
        #expect(match.confidence == .sure)
        #expect(match.answer.first?.card.number == "192")
    }

    @Test("On a checklist the series takes precedence over any of the players listed")
    func checklistSeries() {
        let list = OfflineGuide(version: "lists", sets: [
            GuideSet(year: "1971", brand: "TOPPS", cards: [
                card("54", "CHECKLIST 1-132"), card("123", "CHECKLIST 133-263"),
                card("133", "MICKEY LOLICH"), card("619", "CHECKLIST"), card("644", "JIM STEWART")
            ])
        ])
        for (start, name, expected) in [(133, "Mickey Lolich", "123"), (644, "Jim Stewart", "619")] {
            let front = [line("TOPPS"), line("Series Checklist"), line("\(start) \(name)")]
                + ((start + 1) ... (start + 12)).map { line(String($0)) }
            let back = [line(expected), line("© 1971 TOPPS CHEWING GUM")]
            let reading = OnDeviceCardReader.interpret(
                front: SideOCRResult(lines: front), back: SideOCRResult(lines: back), matcher: GuideMatcher(guide: list)
            )
            #expect(reading.suggestions.first?.card.number == expected)
            #expect(reading.suggestions.allSatisfy { $0.card.player.hasPrefix("CHECKLIST") })
            #expect(!reading.isIdentifiable && reading.evidence?.number == "")
        }
        let statistics = [line("133 Mickey Lolich"), line("© 1971 TOPPS CHEWING GUM")]
            + (1 ... 28).map { line(String($0)) }
        let player = GuideMatcher(guide: list).match(sides: [[line("MICKEY LOLICH")], statistics])
        #expect(player.candidates.first?.card.player == "MICKEY LOLICH")
        #expect(!player.isChecklist)
    }

    @Test("Team records identify the club, not the first record holder")
    func teamRecords() {
        let list = OfflineGuide(version: "records", sets: [
            GuideSet(year: "1971", brand: "TOPPS", cards: [
                card("442", "CALIFORNIA ANGELS"), card("156", "BART JOHNSON")
            ])
        ])
        let back = [line("442", 0.05, 0.08, 0.08, 0.035),
                    line("ANGELS TEAM RECORDS", 0.2, 0.08, 0.74, 0.04), line("BATTING"),
                    line("Games"), line("156"), line("BART JOHNSON"), line("© TOPPS")]
        let matcher = GuideMatcher(guide: list)
        let match = matcher.match(sides: [[line("ANGELS")], back])
        #expect(match.candidates.first?.card.number == "442")
        #expect(match.candidates.first?.evidence.number == .printed)
        let reading = OnDeviceCardReader.interpret(
            front: SideOCRResult(lines: [line("ANGELS")]), back: SideOCRResult(lines: back), matcher: matcher
        )
        #expect(reading.isIdentifiable && reading.confidence == .sure && reading.player == "CALIFORNIA ANGELS")
        #expect(reading.evidence?.number == "442" && reading.evidence?.warning.isEmpty == false)
    }

    @Test("Team records date the achievements, even when the card has no copyright year")
    func historicalTeamRecords() {
        let set = GuideSet(year: "1971", brand: "TOPPS", cards: [
            card("652", "BRAVES TEAM"), card("543", "NEW YORK YANKEES")
        ])
        let other = GuideSet(year: "1968", brand: "TOPPS", cards: [card("652", "HANK AARON")])
        let matcher = GuideMatcher(guide: OfflineGuide(version: "records", sets: [set, other]))
        let front = [line("BRAVES", 0.25, 0.11, 0.50, 0.095)]
        let back = [
            line("652", 0.10, 0.065, 0.087, 0.037), line("BRAVES", 0.40, 0.037, 0.32, 0.05),
            line("TEAM RECORDS", 0.23, 0.095, 0.64, 0.054), line("BATTING"), line("At- Bats"),
            line("Hank Aaron"), line("1967"), line("PENNANT WINNERS"), line("YEAR"), line("MGR."),
            line("1957"), line("1958"), line("Yankees"), line("©T.C.G. PRTD. IN U.S.A.")
        ]
        let result = matcher.match(sides: [front, back])
        #expect(result.confidence == .sure)
        #expect(result.candidates.map(\.id) == ["1971|topps|652"])
        #expect(result.readYear.isEmpty && result.candidates.first?.evidence.year == .unknown)
        let reading = OnDeviceCardReader.interpret(
            front: SideOCRResult(lines: front), back: SideOCRResult(lines: back), matcher: matcher
        )
        #expect(reading.isIdentifiable && reading.confidence == .sure)
        #expect(reading.player == "BRAVES TEAM" && reading.year == "1971")
        #expect(reading.evidence?.number == "652" && reading.evidence?.back != "HANK AARON")
        #expect(reading.evidence?.front == "" && reading.evidence?.warning.isEmpty == false)
        for fragment in ["lettering O", "blur O E", "Злани Вкатна,"] {
            let noisy = OnDeviceCardReader.interpret(
                front: SideOCRResult(lines: front + [line(fragment)]), back: SideOCRResult(lines: back), matcher: matcher
            )
            #expect(noisy.isIdentifiable && noisy.player == "BRAVES TEAM" && noisy.evidence == reading.evidence)
        }
        for extra in ["HANK AARONN", "UNLISTED PLAYER", "YANKEES"] {
            let mixed = OnDeviceCardReader.interpret(
                front: SideOCRResult(lines: front + [line(extra)]), back: SideOCRResult(lines: back), matcher: matcher
            )
            #expect(!mixed.isIdentifiable && mixed.evidence?.sure == false)
        }

        // Two club labels can land on the same OCR line. Even an exact
        // checklist title cannot resolve the competing club on that front.
        for labels in [["ROYALS BRAVES"], ["YANKEES BRAVES TEAM"], ["BRAVES TEAM", "YANKEES"],
                       ["ATLANTA BRAVES"], ["BRAVES TEAM"]] {
            let paired = OnDeviceCardReader.interpret(
                front: SideOCRResult(lines: labels.map { line($0) }), back: SideOCRResult(lines: back), matcher: matcher
            )
            let valid = labels == ["ATLANTA BRAVES"] || labels == ["BRAVES TEAM"]
            #expect(paired.isIdentifiable == valid && paired.evidence?.sure == valid, "\(labels)")
            if !valid {
                #expect(paired.player.isEmpty && paired.identifyNote.contains("pair"))
                #expect(paired.suggestions.first?.card.number == "652" && paired.evidence?.number == "652")
            }
        }

        let conflict = matcher.match(sides: [front, back + [line("© 1972 TOPPS")]])
        #expect(conflict.confidence == .unsure && conflict.candidates.first?.evidence.year == .conflict)
        let duplicate = GuideSet(year: "1968", brand: "TOPPS", cards: [card("652", "ATLANTA BRAVES")])
        let ambiguous = GuideMatcher(guide: OfflineGuide(version: "two", sets: [set, duplicate]))
        #expect(ambiguous.match(sides: [front, back]).confidence == .unsure)
        for (face, panel) in [([line("YANKEES")], back), (front, Array(back.dropFirst())),
                              (front + [line("HANK AARON")], back)] {
            let uncertain = OnDeviceCardReader.interpret(
                front: SideOCRResult(lines: face), back: SideOCRResult(lines: panel), matcher: matcher
            )
            #expect(!uncertain.isIdentifiable && uncertain.year.isEmpty)
            #expect(uncertain.player == "TEAM RECORDS" && uncertain.suggestions.isEmpty)
        }
    }

    @Test("A damaged copyright symbol supports the right set without completing a clipped number")
    func copyrightWithMissingCircle() {
        let matcher = GuideMatcher(guide: OfflineGuide(version: "imprints", sets: [
            GuideSet(year: "1976", brand: "TOPPS FOOTBALL", cards: [card("53", "MIKE BARNES")]),
            GuideSet(year: "1976", brand: "TOPPS HOCKEY", cards: [card("5", "CHECKLIST 1-132")]),
            GuideSet(year: "1995", brand: "SKYBOX IMPACT FOOTBALL", cards: [card("5", "JEFF GEORGE")])
        ]))
        let front = [line("COLTS"), line("MIKE BARNES")]
        let back = [line("5", 0.05, 0.05, 0.09, 0.07), line("MIKE BARNES - DT"),
                    line("Colt George Radosevich."), line("CHEWING GUM, INC")]
        for imprint in ["* C 1976, TOPPS", "Copyright 1976 Topps"] {
            let result = matcher.match(sides: [front, back + [line(imprint)]])
            #expect(result.readYear == "1976" && result.candidates.first?.card.player == "MIKE BARNES")
            #expect(result.readNumber == "5" && result.confidence == .unsure)
            #expect(result.candidates.first?.evidence.number == .absent)
            #expect(!result.candidates.contains { $0.brand == "TOPPS HOCKEY" })
        }
        let reverseOnly = matcher.match(sides: [back + [line("© 1976, TOPPS")]])
        #expect(reverseOnly.candidates.contains { $0.brand == "TOPPS HOCKEY" })
        let position = matcher.match(sides: [front, back + [line("C 1976, Baltimore"), line("TOPPS")]])
        #expect(position.readYear.isEmpty)
    }

    @Test("A figure of the statistics is not taken for the card number")
    func statisticsAreNotCardNumbers() {
        // the number was not read; "287" among the statistics is Sakata's number in 1981 Topps
        let match = matcher.match(sides: [sakataFront, fleerBack(number: nil, extraFigure: "287")])
        #expect(match.confidence != .sure)
        #expect(match.candidates.first?.id == "1981|fleer|194")   // what is printed on it still says 1981 Fleer
        let topps = match.candidates.first { $0.id == "1981|topps|287" }
        #expect(topps?.evidence.number == .seen && topps?.evidence.maker == .conflict)
        #expect(match.note == "The card number could not be read on the back.")

        // "44" in a row of the record, with "White Sox" before it, does not make it Frank White's #44
        var back = fleerBack(number: "80")
        back[1] = line("BUCKY DENT", 0.27, 0.09, 0.44, 0.07)
        back += [line("White Sox", 0.16, 0.53, 0.09, 0.03), line("44", 0.47, 0.53, 0.02, 0.03)]
        let dent = matcher.match(sides: [back])
        #expect(dent.confidence == .sure && dent.candidates.first?.id == "1981|fleer|80")
        #expect(!dent.candidates.contains { $0.card.player == "FRANK WHITE" })
    }

    @Test("1975 Topps and 1975 Topps Mini are always shown together")
    func theTwoSizesOfOneCard() {
        let front = matcher.match(sides: [robertsonFront], hints: GuideHints(ownedSets: ["1975|toppsmini"]))
        #expect(front.confidence == .unsure)
        #expect(front.candidates.prefix(2).map(\.id) == ["1975|toppsmini|409", "1975|topps|409"])
        #expect(front.candidates.prefix(2).allSatisfy(\.sizeTwin) && front.candidates[2].id == "1976|topps|449")
        #expect(!front.candidates[2].sizeTwin)

        let both = matcher.match(sides: [robertsonFront, topps75Back()])
        #expect(both.confidence == .sure)
        #expect(both.answer.map(\.id) == ["1975|topps|409", "1975|toppsmini|409"])
        #expect(both.note == "The same card in two sizes: a photo does not show which one this is.")
        #expect(both.candidates[0].card.psa9 == "33.00")

        // looking through the minis puts the mini first; the regular card still stands next to it
        let minis = matcher.match(sides: [robertsonFront, topps75Back()], hints: GuideHints(lookingThrough: "1975|toppsmini"))
        #expect(minis.answer.count == 2 && minis.confidence == .sure)

        // a likeness that was measured on the minis counts for the regular set too: one design
        let alike = matcher.match(sides: [robertsonFront], hints: GuideHints(likeness: ["1975|toppsmini": 0.9]))
        #expect(alike.confidence == .likely && alike.answer.count == 2)
        #expect(alike.answer.allSatisfy { $0.evidence.likeness == 0.9 })
    }

    @Test("A back that prints the full first names is matched by the surname beside the number")
    func surnameBesideTheNumber() {
        let match = matcher.match(sides: [topps75Back()])
        #expect(match.confidence == .sure && match.answer.count == 2)
        #expect(match.candidates[0].evidence.name == .surname && match.candidates[0].evidence.number == .printed)
        #expect(match.candidates[0].evidence.year == .printed)

        // "409 ROBERT EUGENE ROBERTSON" read as one line
        var joined = topps75Back()
        joined.removeAll { $0.text == "409" }
        joined[3] = line("409 ROBERT EUGENE ROBERTSON • 1B", 0.06, 0.37, 0.86, 0.04)
        #expect(matcher.match(sides: [joined]).confidence == .sure)

        // the 1976 card of the same player is not it, though "449" stands among the statistics
        let other = matcher.match(sides: [robertsonFront, topps75Back(extraFigure: "449")])
        #expect(other.confidence == .sure && other.answer.first?.year == "1975")
        #expect(other.candidates.first { $0.id == "1976|topps|449" }?.evidence.year == .conflict)
    }

    @Test("A numbered full name and the printed short name corroborate a size twin independently")
    func numberedTwinName() {
        func proof(_ back: [ReadLine]) -> FaceEvidence {
            let match = matcher.match(sides: [robertsonFront, back])
            return matcher.faceEvidence(front: robertsonFront, back: back, match: match)
        }
        let bio = line("Bob's first grand slam came in June.", 0.09, 0.82, 0.79, 0.03)
        let both = proof(topps75Back() + [bio])
        #expect(both.sure && both.twin && both.warning.isEmpty)
        #expect(both.front == "BOB ROBERTSON" && both.back == both.front && both.number == "409")
        #expect(proof(topps75Back(name: "BOB EUGENE ROBERTSON • 1B")).back == both.front)
        let family = topps75Back(name: "BOB EUGENE ROBERTSON (SILVA) • 1B")
        #expect(proof(family + [bio]).back == both.front)
        var joined = topps75Back()
        joined.removeAll { $0.text == "409" }
        joined[3] = line("409 ROBERT EUGENE ROBERTSON • 1B", 0.06, 0.37, 0.86, 0.04)
        #expect(proof(joined + [bio]).back == both.front)

        // A shared surname, a name in the trivia, a different first name or
        // a statistic elsewhere on the back cannot supply the missing proof.
        for back in [
            topps75Back(), family, topps75Back() + [line("When did Bob play?", 0.1, 0.22, 0.7, 0.02)],
            topps75Back(name: "BOB EUGENE ROBERTSON (JOE SMITH) • 1B") + [bio],
            topps75Back(name: "BOB EUGENE ROBERTSON (JR.) • 1B") + [bio],
            topps75Back(name: "BILL EUGENE ROBERTSON • OF") + [bio],
            topps75Back(name: "ROBERT EUGENE ROBERTS • OF") + [bio],
            topps75Back(number: "411", extraFigure: "409") + [bio],
            topps75Back(copyright: "") + [bio],
        ] {
            #expect(proof(back).back != both.front)
        }
    }

    @Test("The whole name of another player ends a match by surname and number, or by number and year")
    func anotherPlayersCard() {
        let lists = GuideMatcher(guide: OfflineGuide(version: "test", sets: [
            GuideSet(year: "1974", brand: "TOPPS", cards: [card("392", "DICK GREEN")]),
            GuideSet(year: "1975", brand: "TOPPS FOOTBALL", cards: [card("91", "CORNELL GREEN"), card("250", "KEN BRETT")]),
            GuideSet(year: "1980", brand: "TOPPS", cards: [card("682", "RAMON AVILES"), card("521", "KENNY BRETT")]),
            GuideSet(year: "1981", brand: "FLEER TEAM ACTION FOOTBALL", cards: [card("23", "KANSAS CITY CHIEFS - ON THE BALL")]),
        ]))
        func match(_ front: String, _ back: String, _ number: String) -> GuideMatch {
            lists.match(sides: [[line(front, 0.10, 0.90, 0.59, 0.04)], topps75Back(number: number, name: back)])
        }
        // no list has the 1975 card of Dick Green: Cornell Green's has its number, surname, year and maker
        let green = match("DICK GREEN", "RICHARD LARRY GREEN • 2B", "91")
        #expect(green.confidence == .unsure && green.candidates.first?.card.player == "CORNELL GREEN")
        #expect(green.note == "Dick Green was read, and no card of that name in your lists fits the back.")
        // without a name that says otherwise it stays what it was, and the short form of a first name says nothing
        #expect(match("GREEN", "RICHARD LARRY GREEN • 2B", "91").confidence == .sure)
        #expect(match("KENNY BRETT", "KENNETH ALVEN BRETT • P", "250").confidence == .sure)

        // of a team's card only the number, the year and the maker fit
        var back = fleerBack(number: "23").filter { $0.text != "LENN SAKATA" }
        let unnamed = lists.match(sides: [back])
        #expect(unnamed.confidence == .likely && unnamed.candidates.first?.id == "1981|fleerteamactionfootball|23")
        back.append(line("RAMON AVILES", 0.26, 0.09, 0.45, 0.07))
        let aviles = lists.match(sides: [back])
        #expect(aviles.confidence == .unsure && aviles.note.hasPrefix("Ramon Aviles was read"))
    }

    @Test("The people of the card itself are nobody else: both of two, a team's manager, the players of its list")
    func thePeopleOfTheCard() {
        let lists = GuideMatcher(guide: OfflineGuide(version: "test", sets: [
            GuideSet(year: "1974", brand: "TOPPS", cards: [card("267", "ANDY MESSERSMITH")]),
            GuideSet(year: "1975", brand: "TOPPS", cards: [
                card("91", "RAMON AVILES"), card("558", "GUIDRY / TOMMY JOHN"), card("442", "CALIFORNIA ANGELS"),
            ]),
            GuideSet(year: "1976", brand: "TOPPS", cards: [card("15", "TOMMY JOHN"), card("16", "RON GUIDRY"), card("18", "DICK WILLIAMS")]),
            GuideSet(year: "1981", brand: "FLEER", cards: [
                card("5", "MIKE SCHMIDT"), card("636", "TRIED & TRUE SLUGGERS (MIKE SCHMIDT / GARY CARTER)"),
            ]),
        ]))
        for name in ["TOMMY JOHN", "RON GUIDRY"] { #expect(GuideMatcher.title("GUIDRY / TOMMY JOHN", names: name), "\(name)") }
        #expect(GuideMatcher.title("KEN BRETT", names: "KENNY BRETT") && !GuideMatcher.title("CORNELL GREEN", names: "DICK GREEN"))
        let john = lists.match(sides: [[line("TOMMY JOHN", 0.10, 0.90, 0.40, 0.04)], topps75Back(number: "558", name: "TOMMY JOHN")])
        #expect(john.confidence == .sure && john.candidates.first?.id == "1975|topps|558")
        let sluggers = lists.match(sides: [fleerBack(number: "636").filter { $0.text != "LENN SAKATA" } + [
            line("TRIED & TRUE SLUGGERS", 0.26, 0.04, 0.45, 0.04), line("MIKE SCHMIDT", 0.26, 0.09, 0.45, 0.04),
        ]])
        #expect(sluggers.confidence == .likely && sluggers.candidates.first?.id == "1981|fleer|636")

        // the manager on the front and the players on the back belong to a team's card
        let team = [line("Dick Williams, Mgr.", 0.03, 0.91, 0.22, 0.05), line("ANGELS", 0.35, 0.80, 0.56, 0.13)]
        func back(_ player: String, of team: String = "CALIFORNIA ANGELS") -> [ReadLine] {
            topps75Back(number: "442", name: team) + [line(player, 0.10, 0.25, 0.30, 0.03)]
        }
        for sides in [[team, back("A. MESSERSMITH")], [[team[1]], back("ANDY MESSERSMITH")], [back("ANDY MESSERSMITH")]] {
            let angels = lists.match(sides: sides)
            #expect(angels.confidence == .sure && angels.candidates.first?.id == "1975|topps|442")
        }
        // A club-only front also supports an ordinary numbered team heading.
        // It cannot support a different club, even with a strong checklist match.
        for front in ["ANGELS", "YANKEES"] {
            let read = OnDeviceCardReader.interpret(front: SideOCRResult(lines: [line(front)]),
                back: SideOCRResult(lines: back("ANDY MESSERSMITH")), matcher: lists)
            #expect(read.isIdentifiable == (front == "ANGELS"))
            #expect(read.evidence?.sure == (front == "ANGELS"))
            #expect(read.evidence?.warning.isEmpty == false)
        }
        for labels in [team, team + [line("YANKEES")], [line("YANKEES CALIFORNIA ANGELS")]] {
            let read = OnDeviceCardReader.interpret(front: SideOCRResult(lines: labels),
                back: SideOCRResult(lines: back("A. MESSERSMITH")), matcher: lists)
            #expect(read.isIdentifiable == (labels == team))
            #expect(read.evidence?.sure == (labels == team))
        }
        // The existing conflict between two independently recognized players still requires review.
        let conflicting = OnDeviceCardReader.interpret(front: SideOCRResult(lines: team),
            back: SideOCRResult(lines: back("ANDY MESSERSMITH")), matcher: lists)
        #expect(!conflicting.isIdentifiable && conflicting.evidence?.sure == false)
        let misread = lists.match(sides: [back("ANDY MESSERSMITH", of: "CALIFORNIA ANGEIS")])
        #expect(misread.confidence != .unsure && misread.candidates.first?.id == "1975|topps|442")
        let proof = lists.faceEvidence(front: team, back: back("A. MESSERSMITH"), match: lists.match(sides: [team, back("A. MESSERSMITH")]))
        #expect(proof.front == "CALIFORNIA ANGELS" && proof.back == "CALIFORNIA ANGELS" && proof.warning.isEmpty)
        // (also when the number of the team's card is only one of many)
        let unnumbered = lists.match(sides: [topps75Back(number: "GG2", name: "CALIFORNIA ANGELS")
            + [line("ANDY MESSERSMITH", 0.10, 0.25, 0.30, 0.03), line("442", 0.60, 0.60, 0.04, 0.02)]])
        #expect(unnumbered.confidence == .likely && unnumbered.candidates.first?.id == "1975|topps|442", "\(unnumbered.note)")
        // a player on the front does not, though it names his team
        for others in [[], [line("CALIFORNIA ANGELS", 0.10, 0.05, 0.60, 0.06)]] {
            let player = lists.match(sides: [others + [line("ANDY MESSERSMITH", 0.10, 0.90, 0.40, 0.04)], back("A. MESSERSMITH")])
            #expect(player.confidence == .unsure && player.conflictingFaces)
        }
    }

    @Test("A player whom the story mentions does not take the place of the player of the card")
    func thePlayerOfTheStory() {
        let lists = GuideMatcher(guide: OfflineGuide(version: "test", sets: [
            GuideSet(year: "1971", brand: "TOPPS", cards: [card("5", "THURMAN MUNSON"), card("662", "MIKE HEDLUND")]),
            GuideSet(year: "1980", brand: "TOPPS", cards: [card("30", "VIDA BLUE")]),
            GuideSet(year: "1981", brand: "DONRUSS", cards: [card("342", "PAUL SPLITTORFF")]),
            GuideSet(year: "1982", brand: "FLEER", cards: [card("423", "PAUL SPLITTORFF")]),
        ]))
        // the number of the card cannot be read, and Munson's is among the statistics
        let front = [line("ROYALS", 0.10, 0.03, 0.70, 0.09), line("MIKE HEDLUND", 0.10, 0.90, 0.40, 0.04)]
        let back = topps71Back(name: "MIKE HEDLUND", number: "GG2")
            + [line("(Thurman Munson broke", 0.55, 0.45, 0.35, 0.04), line("5", 0.352, 0.872, 0.013, 0.023)]
        let hedlund = lists.match(sides: [front, back])
        #expect(hedlund.confidence == .unsure && hedlund.candidates.first?.id == "1971|topps|662")
        #expect(hedlund.note == "The card number could not be read on the back.")

        // a card of 1981 Fleer, which is not listed: "Blue Springs" is no player, and VIDA BLUE no team, on whose back
        // other players would stand
        let splittorff = lists.match(sides: [
            fleerBack(number: "30").filter { $0.text != "LENN SAKATA" && !$0.text.contains("©") } + [
                line("FLEER", 0.17, 0.10, 0.02, 0.10), line("PAUL SPLITTORFF", 0.23, 0.08, 0.49, 0.08),
                line("Born 10-8-46, Place Evansville, IN, Home Blue Springs,", 0.19, 0.91, 0.56, 0.05),
            ],
        ])
        #expect(splittorff.confidence == .unsure && splittorff.note.hasPrefix("Paul Splittorff was read"))
    }

    @Test("A front that names somebody else is not sure, whatever number the back has")
    func aFrontOfAnotherCard() {
        let lists = GuideMatcher(guide: OfflineGuide(version: "test", sets: [
            GuideSet(year: "1974", brand: "TOPPS", cards: [card("10", "JOHNNY BENCH"), card("300", "PETE ROSE"), card("95", "STEVE CARLTON")]),
            GuideSet(year: "1975", brand: "TOPPS", cards: [
                card("409", "BOB ROBERTSON"), card("185", "STEVE CARLTON"), card("46", "PHILADELPHIA PHILLIES"),
            ]),
            GuideSet(year: "1976", brand: "TOPPS", cards: [card("355", "STEVE & CARLTON")]),
        ]))
        // one that names two others, on the front of a card of several players
        let bench = lists.match(sides: [[line("JOHNNY BENCH", 0.10, 0.80, 0.40, 0.04), line("PETE ROSE", 0.10, 0.90, 0.40, 0.04)],
                                        topps75Back(name: "BOB ROBERTSON")])
        #expect(bench.confidence == .unsure && bench.conflictingFaces)
        #expect(bench.note == "The names on the front and back differ. Check both images.")
        // a name that one list spells in another way is still one name
        let carlton = lists.match(sides: [[line("STEVE CARLTON", 0.10, 0.90, 0.40, 0.04)],
                                          topps75Back(number: "185", name: "STEVE CARLTON")])
        #expect(carlton.confidence == .sure && carlton.candidates.first?.id == "1975|topps|185")
        for back in [topps75Back(name: "BOB ROBERTSON"), topps75Back(number: "46", name: "PHILADELPHIA PHILLIES")] {
            let mixed = lists.match(sides: [[line("STEVE CARLTON", 0.10, 0.90, 0.40, 0.04)], back])
            #expect(mixed.confidence == .unsure && mixed.conflictingFaces)
        }
    }

    @Test("A name that the lists spell in several ways, or with initials, is the card's own")
    func namesWithInitials() {
        func set(_ year: String, _ names: [String]) -> GuideSet {
            GuideSet(year: year, brand: "TOPPS", cards: names.enumerated().map { card("\($0 + 34)", $1) })
        }
        let lists = GuideMatcher(guide: OfflineGuide(version: "test", sets: [
            set("1975", ["U. L. WASHINGTON", "IVAN DE JESUS", "J. R. RICHARD"]),
            set("1979", ["U.L. WASHINGTON", "IVAN DEJESUS", "J. R. RICHARD"]), set("1980", ["U.L. WASHINGTON", "IVAN DEJESUS", "J. R. RICHARD"]),
        ]))
        for (number, name) in [("34", "U.L. WASHINGTON"), ("34", "U L WASHINGTON"), ("35", "IVAN DE JESUS"), ("36", "J. R. RICHARD")] {
            let match = lists.match(sides: [[line(name, 0.10, 0.90, 0.40, 0.04)], topps75Back(number: number, name: name)])
            #expect(match.confidence == .sure && match.candidates.first?.id == "1975|topps|\(number)", "\(name): \(match.note)")
        }
        #expect(!lists.isOtherCard(year: "1975", brand: "TOPPS", number: "36", player: "J. R. RICHARD"))
        #expect(!GuideMatcher.title("J. R. RICHARD", names: "K. RICHARD"))
    }

    @Test("A title that names nobody: its own people belong to it, and the front of another card does not")
    func theTitleOfARookieCard() {
        let lists = GuideMatcher(guide: OfflineGuide(version: "test", sets: [
            GuideSet(year: "1974", brand: "TOPPS", cards: [card("509", "BOB STRAMPE"), card("300", "PETE ROSE")]),
            GuideSet(year: "1975", brand: "TOPPS", cards: [card("604", "1975 ROOKIE PITCHERS"), card("91", "PETE ROSE")]),
        ]))
        let men = ["JESSE JEFFERSON", "DENNIS O'TOOLE", "BOB STRAMPE"].enumerated().map { line($1, 0.10, 0.80 + 0.05 * Double($0), 0.40, 0.04) }
        let back = topps75Back(number: "604", name: "1975 ROOKIE PITCHERS") + men
        for title in ["1975 ROOKIE PITCHERS", "1975 ROOKIE PITCHERS - RHP"] {
            let rookies = lists.match(sides: [[line(title, 0.10, 0.03, 0.70, 0.05)] + men, back])
            #expect(rookies.confidence == .sure && rookies.candidates.first?.id == "1975|topps|604", "\(title): \(rookies.note)")
        }
        let mixed = lists.match(sides: [[line("PETE ROSE", 0.10, 0.90, 0.40, 0.04)], back])
        #expect(mixed.confidence == .unsure && mixed.conflictingFaces)
    }

    @Test("The number of a team's card is misread when the whole name of a player stands on the back")
    func theNumberOfATeam() {
        let lists = GuideMatcher(guide: OfflineGuide(version: "test", sets: [GuideSet(year: "1971", brand: "TOPPS", cards: [
            card("563", "SAN FRANCISCO GIANTS"), card("573", "ED KRANEPOOL"), card("621", "RON BRYANT"),
        ])]))
        let kranepool = topps71Back(name: "ED KRANEPOOL", number: "563").filter { !$0.text.contains("GIANTS") } + [
            line("NEW YORK METS 1ST BASE", 0.554, 0.146, 0.399, 0.030), line("hit .500 against the Giants", 0.552, 0.4, 0.4, 0.03),
        ]
        // or it stands among the statistics of a player of that very team, whose own number cannot be read
        let bryant = topps71Back(innings: "563", number: "GG2")
        for (name, back) in [("Ed Kranepool", kranepool), ("Ron Bryant", bryant)] {
            let match = lists.match(sides: [back])
            #expect(match.confidence == .unsure && match.candidates.first?.card.player == name.uppercased(), "\(name): \(match.note)")
        }
    }

    @Test("Whether the lists have a number as somebody else's card")
    func isOtherCard() {
        #expect(matcher.isOtherCard(year: "1981", brand: "FLEER", number: "194", player: "TOM UNDERWOOD"))
        #expect(!matcher.isOtherCard(year: "1981", brand: "FLEER", number: "194", player: "LEN SAKATA"))
        // nothing is known of a set or a number that no list has
        #expect(!matcher.isOtherCard(year: "1983", brand: "FLEER", number: "194", player: "TOM UNDERWOOD"))
        #expect(!matcher.isOtherCard(year: "1981", brand: "FLEER", number: "195", player: "TOM UNDERWOOD"))
    }

    @Test("The years after 1995 count like any other")
    func laterYears() {
        let lists = GuideMatcher(guide: OfflineGuide(version: "test", sets: [
            GuideSet(year: "1996", brand: "FLEER FOOTBALL", cards: [card("182", "MARCUS ALLEN")]),
            GuideSet(year: "1997", brand: "FLEER FOOTBALL", cards: [card("182", "ERIC ALLEN")]),
        ]))
        func back(_ copyright: String, _ seasons: [String]) -> [ReadLine] {
            topps75Back(number: "182", name: "ERIC ANDRE ALLEN • CB", copyright: copyright, seasons: seasons)
        }
        let match = lists.match(sides: [back("© 1997 FLEER CORP.", ["1993", "1994", "1995", "1996"])])
        #expect(match.confidence == .sure && match.candidates.first?.year == "1997")
        #expect(match.candidates.first?.evidence.year == .printed)
        // a card of 2001 is in neither set
        let later = lists.match(sides: [back("© 2001 FLEER CORP.", ["1998", "1999", "2000"])])
        #expect(later.confidence == .unsure && later.readYear == "2001")
        #expect(later.candidates.allSatisfy { $0.evidence.year == .conflict })
        // a column of years counts wherever it stands, here behind the clubs
        let behind = ["1993", "1994", "1995", "1996"].enumerated().flatMap { row, year in
            [line("Rams", 0.07, 0.54 + 0.03 * Double(row), 0.08, 0.02), line(year, 0.30, 0.54 + 0.03 * Double(row), 0.05, 0.02)]
        }
        let column = lists.match(sides: [back("© FLEER CORP.", []) + behind])
        #expect(column.confidence == .likely && column.readYear == "1997" && column.candidates.first?.year == "1997")
    }

    @Test("A total of the career is no season, though it reads like a year")
    func totalOfTheCareer() {
        let lists = GuideMatcher(guide: OfflineGuide(version: "test", sets: ["1970", "1971", "1972"].map {
            GuideSet(year: $0, brand: "TOPPS", cards: [card("621", $0 == "1971" ? "RON BRYANT" : "DON NOTTEBART")])
        }))
        for innings in ["158", "2014", "1986"] {
            let match = lists.match(sides: [topps71Back(innings: innings)])
            #expect(match.confidence == .sure && match.readYear == "1971", "\(innings) innings")
            #expect(match.candidates.first?.id == "1971|topps|621" && match.candidates.first?.evidence.year == .fits)
            // (one line with the figure of the next column)
            let joined = lists.match(sides: [topps71Back(innings: innings + " 126")])
            #expect(joined.confidence == .sure && joined.readYear == "1971", "\(innings) innings and 126")
            // nor does it take the place of a season that was not read
            #expect(lists.match(sides: [topps71Back(season: nil, innings: innings)]).readYear.isEmpty)
        }
    }

    @Test("A copyright line with nothing but the maker decides the year, though its mark was misread")
    func copyrightLineWithoutItsMark() {
        let lists = GuideMatcher(guide: OfflineGuide(version: "test", sets: ["1980", "1981"].map {
            GuideSet(year: $0, brand: "FLEER", cards: [card("194", $0 == "1981" ? "LENN SAKATA" : "TOM UNDERWOOD")])
        }))
        func back(_ copyright: String) -> [ReadLine] {
            fleerBack().filter { $0.text != "1980" && !$0.text.contains("FLEER") } + [line(copyright, 0.93, 0.35, 0.02, 0.49)]
        }
        // the last season that could be read is 1979
        let match = lists.match(sides: [back("O 1981 FLEER CO.")])
        #expect(match.confidence == .sure && match.readYear == "1981")
        #expect(match.candidates.first?.evidence.year == .printed)
        #expect(lists.match(sides: [back("Signed by FLEER in 1981")]).readYear == "1980")
    }

    @Test("A zero that was read as the letter O names no maker")
    func theLetterOIsNoMaker() {
        let lists = GuideMatcher(guide: OfflineGuide(version: "test", sets: [
            GuideSet(year: "1981", brand: "O PEE CHEE", cards: [card("38", "RICK CERONE")]),
            GuideSet(year: "1981", brand: "TOPPS", cards: [card("338", "PAT ZACHRY")]),
        ]))
        func maker(_ text: String) -> String { lists.match(sides: [topps75Back(copyright: text) + [line("O", 0.6, 0.6, 0.02, 0.02)]]).readMaker }
        #expect(maker("Major League totals").isEmpty)
        #expect(maker("© 1981 TOPPS CHEWING GUM, INC.").uppercased() == "TOPPS")
        #expect(maker("© 1981 O-PEE-CHEE CO. LTD.").uppercased().hasPrefix("O"))
    }

    @Test("A copyright year that was misread does not undo the name and the number")
    func misreadCopyrightYear() {
        let back = topps75Back(
            number: "577", name: "JOHN WALLACE MORRIS • P",
            copyright: "** © 1978 TOPPS CHEWING GUM, INC. PRTD IN U.8.A.",
            seasons: ["1966", "1968", "1989", "1970", "1971", "1972-", "1973"]
        )
        let match = matcher.match(sides: [[line("GIANTS"), line("JOHN MORRIS", 0.15, 0.92, 0.50, 0.04)], back])
        // the seasons end in 1974, so the card is of 1975, whatever was read as the copyright year
        // (and "1989", read for 1969, stands alone among the seasons)
        #expect(match.confidence == .sure && match.answer.map(\.year) == ["1975", "1975"])
        #expect(match.candidates[0].card.player == "JOHN MORRIS" && match.candidates[0].evidence.year == .fits)
        #expect(!match.candidates.contains { $0.id == "1978|topps|577" })
    }

    @Test("A team's own card: named by team and manager on the front, sure by its back")
    func teamCard() {
        let front = [line("Earl Weaver, Mgr.", 0.03, 0.91, 0.22, 0.049), line("ORIOLES", 0.35, 0.80, 0.56, 0.126)]
        let alone = matcher.match(sides: [front])
        #expect(alone.confidence == .unsure)
        #expect(alone.candidates.contains { $0.id == "1975|topps|117" && $0.evidence.name == .team })
        #expect(alone.candidates.contains { $0.id == "1971|topps|477" && $0.evidence.name == .exact })

        // its back lists the team's players by surname and number (photographed turned, as it was scanned)
        let back = [
            line("117", 0.09, 0.84, 0.05, 0.068), line("BALTIMORE ORIOLES", 0.08, 0.24, 0.07, 0.538),
            line("Player/Position", 0.19, 0.64, 0.03, 0.176),
            line("491 EJ Alexander, D./P", 0.25, 0.62, 0.05, 0.273), line("382 E] Baylor, Don/OF.", 0.30, 0.62, 0.05, 0.279),
            line("123 LJ Briggs, John/OF", 0.34, 0.61, 0.05, 0.269), line("117 LJ Weaver, E./Mgr.", 0.78, 0.31, 0.05, 0.275),
            line("*© 1975 TOPPS CHEWING GUM, INC. PRTD IN U.S.A.", 0.91, 0.17, 0.03, 0.576),
            line("TEAM", 0.08, 0.06, 0.03, 0.081), line("CHECKLIST", 0.11, 0.02, 0.04, 0.162),
        ]
        let match = matcher.match(sides: [front, back])
        #expect(match.confidence == .sure)
        #expect(match.answer.map(\.card.player) == ["BALTIMORE ORIOLES", "BALTIMORE ORIOLES"])
        // the players of its list are behind it: only their surnames and numbers were read
        #expect(match.candidates.contains { $0.card.player == "DOYLE ALEXANDER" && $0.evidence.name == .surname })
    }

    @Test("A card of several players is not taken for the card of one of them")
    func cardThatListsPlayers() {
        let front = [
            line("'74 VICTORY LEADERS", 0.06, 0.05, 0.86, 0.052), line("JIM HUNTER", 0.16, 0.49, 0.22, 0.025),
            line("FERGIE JENKINS", 0.56, 0.49, 0.29, 0.023), line("Rangers", 0.63, 0.52, 0.14, 0.023),
        ]
        var back = [
            line("310", 0.07, 0.06, 0.11, 0.041), line("'74 VICTORY LDRS", 0.26, 0.05, 0.58, 0.058),
            line("AMERICAN LEAGUE", 0.34, 0.14, 0.31, 0.029), line("1. Jim Hunter", 0.11, 0.19, 0.24, 0.032),
            line("3. Nolan Ryan", 0.11, 0.30, 0.25, 0.030), line("Angels", 0.54, 0.30, 0.12, 0.032),
            line("5. Don Gullett", 0.10, 0.71, 0.24, 0.029), line("7. Jerry Reuss", 0.09, 0.87, 0.25, 0.032),
            line("# © 1975 TOPPS CHEWING GUM, INC. PRTD IN U.S", 0.09, 0.93, 0.76, 0.033), line("No", 0.85, 0.17, 0.05, 0.027),
        ]
        for (index, wins) in ["25", "25", "22", "22", "22", "21", "20", "19", "17", "16"].enumerated() {
            back.append(line(wins, 0.85, 0.20 + 0.027 * Double(index), 0.05, 0.027))
        }

        // the back alone: found by its number and year, which is a guess; Nolan Ryan's #5 is not it,
        // though his name is on it and "5." begins another player's line
        let alone = matcher.match(sides: [back])
        #expect(alone.confidence == .likely && alone.answer.map(\.card.number) == ["310", "310"])
        #expect(alone.candidates[0].evidence.name == GuideEvidence.Name.none)
        #expect(alone.note == "Found by its number and year alone: its name was not read.")
        let ryan = alone.candidates.first { $0.card.player == "NOLAN RYAN" && $0.card.number == "5" }
        #expect(ryan != nil && ryan?.evidence.number != .printed)

        // with the front, whose title the list has, it is sure
        let both = matcher.match(sides: [front, back])
        #expect(both.confidence == .sure && both.answer.first?.card.player == "1974 VICTORY LEADERS")
    }

    @Test("The names on a card of several players bring that card first")
    func futureStars() {
        let match = matcher.match(sides: [[
            line("ORIOLES"), line("BOB BONNER"), line("CAL RIPKEN"), line("JEFF SCHNEIDER"), line("FUTURE STARS"),
        ]])
        #expect(match.candidates.first?.id == "1982|topps|21")
        #expect(match.candidates.first?.evidence.name == .listed(3, 3))
        #expect(match.candidates.first?.reasons.first == "its names read")
        #expect(match.confidence == .unsure)
    }

    @Test("Names that were read a letter off, in another alphabet's letters, or in their short form")
    func namesAsTheyAreRead() {
        // Vision hands out look-alike letters of other alphabets now and then
        let cyrillic = matcher.match(sides: [[line("METS"), line("\u{0412}\u{041E}\u{0412} \u{0410}PODA\u{0421}\u{0410}"), line("Pitcher")]])
        #expect(cyrillic.candidates.first?.card.player == "BOB APODACA")
        #expect(cyrillic.candidates.first?.evidence.name == .exact)

        let letterOff = matcher.match(sides: [[line("LENN SAKATO")]])
        #expect(letterOff.candidates.count == 4 && letterOff.candidates.allSatisfy { $0.evidence.name == .close })
        #expect(letterOff.candidates.first?.reasons == ["name read, but for a letter"])

        let short = matcher.match(sides: [[line("Braves"), line("BOB COX"), line("MANAGER")]])
        #expect(short.candidates.map(\.id) == ["1981|fleer|247"] && short.candidates[0].evidence.name == .close)

        // a short name that is merely like another is not taken for it
        #expect(matcher.match(sides: [[line("BOB FOX")]]).candidates.isEmpty)
        #expect(GuideMatcher.words("O'Brien, Jr. #12") == ["OBRIEN", "JR"])
        #expect(GuideMatcher.lettersApart(Array("SAKATA".utf8), Array("SAKATO".utf8), limit: 1) == 1)
        #expect(GuideMatcher.lettersApart(Array("SAKATA".utf8), Array("SOKOTO".utf8), limit: 1) == nil)
        #expect(GuideMatcher.loneNumber("#194") == "194" && GuideMatcher.loneNumber("No. 12") == "12")
        #expect(GuideMatcher.loneNumber(".191") == nil && GuideMatcher.loneNumber("1974") == nil)
        #expect(GuideMatcher.leadingNumber("409 ROBERT EUGENE ROBERTSON") == "409")
        #expect(GuideMatcher.leadingNumber("296 245") == nil)
    }

    @Test("Nothing of the lists: it says so, and what it read")
    func nothingFits() {
        let unknown = matcher.match(sides: [[line("CUBS"), line("RYNE SANDBERG"), line("3rd Base")]])
        #expect(unknown.confidence == GuideConfidence.none && unknown.candidates.isEmpty)
        #expect(unknown.readName == "RYNE SANDBERG" && unknown.note == "No card of your lists has this name or number.")

        let donruss = matcher.match(sides: [[line("DONRUSS '82"), line("RYNE SANDBERG")]])
        #expect(donruss.note == "This reads as a Donruss card: no set of your lists.")

        // a name of the lists on another maker's card: shown, and trusted no further
        let other = matcher.match(sides: [[line("DONRUSS"), line("LENN SAKATA")]], hints: GuideHints(lookingThrough: "1981|fleer"))
        #expect(other.confidence == .unsure && other.candidates.allSatisfy { $0.evidence.maker == .conflict })

        let empty = matcher.match(sides: [[]])
        #expect(empty.confidence == GuideConfidence.none && empty.note == "No text could be read on the photo.")
        #expect(GuideMatch.nothing.answer.isEmpty)
    }

    @Test("Whether the owner has the card, from the library that the device keeps")
    func ownership() {
        let match = matcher.match(sides: [sakataFront, fleerBack()])
        let sakata = match.candidates[0]
        let cards = [
            Card(cardId: "box01-0276", year: "1981", brand: "Fleer", cardNumber: "194", scanGrade: "7"),
            Card(cardId: "box01-0300", year: "1981", brand: "FLEER", cardNumber: "#194", ownGrade: "9"),
            Card(cardId: "box01-0301", sameAs: "box01-0276", duplicate: "rescan", year: "1981", brand: "FLEER", cardNumber: "194"),
            Card(cardId: "box01-0400", year: "1982", brand: "FLEER", cardNumber: "194"),
        ]
        #expect(GuideMatcher.ownership(of: sakata, cards: cards, sets: []) == .owned(count: 2, bestCardId: "box01-0300"))

        let mini = matcher.match(sides: [robertsonFront, topps75Back()]).answer[1]
        let sets = [SetInventory(
            year: "1975", brand: "TOPPS MINI", cardsCount: 660, have: 300, copies: 320, value: 0, doubles: [:], unknown: [],
            missing: [MissingCard(cardNumber: "409", player: "BOB ROBERTSON")]
        )]
        #expect(mini.setId == "1975|toppsmini")
        #expect(GuideMatcher.ownership(of: mini, cards: cards, sets: sets) == .missing(setTitle: "1975 Topps Mini"))
        #expect(GuideMatcher.ownership(of: match.candidates[1], cards: cards, sets: sets) == .notInLibrary)
    }

    @Test("The likeness to the owner's cards of a set, from the distances of their prints")
    func likenessFromPrints() {
        func prints(_ setId: String, _ distances: [Double]) -> [GuideMatcher.PrintDistance] {
            distances.map { GuideMatcher.PrintDistance(setId: setId, distance: $0) }
        }
        let distances = prints("1981|fleer", [0.60, 0.61, 0.62, 0.80, 0.85, 0.90])
            + prints("1975|toppsmini", [0.74, 0.75, 0.76, 0.77, 0.78])
            + prints("1971|topps", [0.30, 0.31])   // too few cards to say what the set looks like
        let found = GuideMatcher.likeness(from: distances)
        #expect(Set(found.keys) == ["1981|fleer", "1975|toppsmini"])
        #expect(abs((found["1981|fleer"] ?? 0) - (0.72 - 0.61) / 0.14) < 0.0001)
        // a set that the photo does not look like keeps its place behind the nearer one, and no more
        #expect(found["1975|toppsmini"] == GuideMatcher.leastLikenessOfTheNearest / 2)
        let far = GuideMatcher.likeness(from: prints("1981|fleer", [0.90, 0.91, 0.92, 0.93, 0.94])
            + prints("1975|toppsmini", [0.80, 0.81, 0.82, 0.83, 0.84]))
        #expect(far["1975|toppsmini"] == 0.04 && far["1981|fleer"] == 0.02)
        #expect((found["1981|fleer"] ?? 0) >= GuideMatcher.likenessThatCounts)
        #expect(GuideMatcher.setDistances(from: distances).map(\.setId) == ["1981|fleer", "1975|toppsmini"])

        // as the engine hands it out: by the sets of the owner's cards, rescans left out
        let cards = (1 ... 6).map { Card(cardId: "f\($0)", year: "1981", brand: "FLEER") }
            + [Card(cardId: "r1", sameAs: "f1", duplicate: "rescan", year: "1981", brand: "FLEER"), Card(cardId: "unread")]
        var seen: [String: Float] = ["r1": 0.01, "unread": 0.01]
        for (index, card) in cards.prefix(6).enumerated() { seen[card.cardId] = 0.60 + Float(index) * 0.01 }
        let likeness = OnDeviceVisionEngine.setLikeness(visualDistances: seen, cards: cards)
        #expect(Set(likeness.keys) == ["1981|fleer"] && abs((likeness["1981|fleer"] ?? 0) - 0.7857) < 0.001)
    }
}

@Suite("OfflineGuide")
struct OfflineGuideTests {
    @Test("Keep printed decimal numbers distinct from each other and from statistics")
    func decimalNumbers() {
        let set = GuideSet(year: "1996", brand: "PINNACLE", cards: [
            card("305.3", "PAUL MOLITOR"), card("305.6", "JEFF BAGWELL"),
        ])
        let guide = OfflineGuide(version: "decimals", sets: [set])
        var expected = set
        expected.cards = [set.cards[0]]
        #expect(guide.browse("#305.3") == .cards([expected]))
        #expect(guide.browse("#305") == .cards([]))
        #expect(GuideMatcher.loneNumber("#305.3") == "305.3")
        #expect(GuideMatcher.loneNumber("No. 305.6") == "305.6")
        #expect(GuideMatcher.loneNumber("305.3") == nil)
        #expect(GuideMatcher.loneNumber(".305") == nil)
    }

    @Test("Search a duplicated printed number together or by its exact checklist suffix")
    func sharedNumbers() {
        let triple = GuideSet(year: "1996", brand: "TOPPS FINEST BASKETBALL", cards: [
            card("136A", "JEFF HORNACEK"), card("136B", "CHRISTIAN LAETTNER"), card("136C", "PATRICK EWING"),
        ])
        let finest = OfflineGuide(version: "finest", sets: [triple])
        #expect(finest.browse("#136") == .cards([triple]))
        var ewing = triple
        ewing.cards = [triple.cards[2]]
        #expect(finest.browse("#136C") == .cards([ewing]))
        #expect(finest.browse("ewing #136") == .cards([ewing]))
        let pair = GuideSet(year: "1986", brand: "TOPPS", cards: [card("57A", "FIRST PLAYER"), card("57B", "SECOND PLAYER")])
        let normal = GuideSet(year: "1986", brand: "FLEER", cards: [card("57", "BASE"), card("57A", "OTHER")])
        let guide = OfflineGuide(version: "paired", sets: [pair, normal])
        #expect(guide.browse("#57", inSet: pair.id) == .cards([pair]))
        var one = pair
        one.cards = [pair.cards[1]]
        #expect(guide.browse("second #57") == .cards([one]))
        #expect(guide.browse("#57b") == .cards([one]))
        var base = normal
        base.cards = [normal.cards[0]]
        #expect(guide.browse("#57", inSet: normal.id) == .cards([base]))
        #expect(guide.browse("#57 #58") == .cards([]))
    }

    @Test("Traded and Update numbers keep their series mark")
    func updateNumbers() {
        let base = GuideSet(year: "1984", brand: "FLEER", cards: [card("27", "BASE PLAYER")])
        let update = GuideSet(year: "1984", brand: "FLEER UPDATE", cards: [card("U-27", "UPDATE PLAYER")])
        let choice = GuideSet(year: "1997", brand: "COLLECTOR'S CHOICE UPDATE", cards: [card("U-1", "JIM LEYRITZ")])
        let spx = GuideSet(year: "1997", brand: "SPX", cards: [card("SPX1", "EDDIE MURRAY")])
        let guide = OfflineGuide(version: "updates", sets: [base, update, choice, spx])
        #expect(guide.browse("#27") == .cards([base]))
        #expect(guide.browse("#U27") == .cards([update]))
        #expect(guide.browse("U-27", inSet: update.id) == .cards([update]))
        #expect(guide.browse("#u1") == .cards([choice]))
        #expect(guide.browse("#spx1") == .cards([spx]))
        #expect(guide.browse("#1") == .cards([]))
        #expect(GuideMatcher.loneNumber("SPX45") == "spx45")
        #expect(GuideMatcher.loneNumber("SPX1997") == nil)
        #expect(OnDeviceVisionEngine.parseCardText(lines: ["SPX45", "© 1997 SPX"]).cardNumber == "SPX45")
        #expect(GuideMatcher.loneNumber("U27") == "u-27")
        #expect(GuideMatcher.loneNumber("#11T") == "11t")
        #expect(GuideMatcher.loneNumber("No. T33") == "t33")
        for printed in ["#331S", "#261R", "#X181", "#XT443", "#D211", "#F-32", "#S-110", "#ER200", "#EC165",
                        "#RT1", "#RT267", "#R1", "#R23", "#R25", "#TB1", "#TB20"] {
            #expect(GuideMatcher.loneNumber(printed) == String(printed.dropFirst()).lowercased())
        }
        for invalid in ["R0", "R26", "TB21", "RT1998"] {
            #expect(GuideMatcher.loneNumber(invalid) == nil)
        }
        #expect(GuideMatcher.loneNumber("1R") == nil)
        #expect(GuideMatcher.loneNumber("D1") == nil)
        #expect(GuideMatcher.loneNumber("1B") == nil)
        #expect(GuideMatcher.loneNumber("T1999") == nil)
    }

    @Test("All checklists are searchable before collecting a card, with prices kept by issue")
    func browse() {
        #expect(SetInventory.title(year: "1984", brand: "TOPPS USFL FOOTBALL") == "1984 Topps USFL Football")
        #expect(SetInventory.title(year: "", brand: "SPX (SPX1-SPX50)") == "SPx (SPX1-SPX50)")
        #expect(SetInventory.title(year: "", brand: "NBA HOOPS BASKETBALL") == "NBA Hoops Basketball")
        #expect(SetInventory.title(year: "", brand: "BOWMAN'S BEST HOCKEY") == "Bowman's Best Hockey")
        let baseball = GuideSet(year: "1979", brand: "TOPPS", cards: [card("18", "OTHER PLAYER")])
        let opc = GuideSet(year: "1979", brand: "O-PEE-CHEE HOCKEY", cards: [card("18", "SAME PLAYER", "1.99")])
        let topps = GuideSet(year: "1979", brand: "TOPPS HOCKEY",
                             cards: [card("18", "SAME PLAYER", "3.25"), card("180", "SAME PLAYER")])
        let panel = GuideSet(year: "1980", brand: "TOPPS BASKETBALL", cards: [card("34-174-139", "THREE PLAYERS")])
        let region = GuideSet(year: "1981", brand: "TOPPS BASKETBALL", cards: [card("M67", "MIDWEST PLAYER")])
        let lists = OfflineGuide(version: "sample", sets: [baseball, opc, topps, panel, region])
        #expect(lists.browse("") == .index(lists.sets))
        #expect(lists.browse("baseball") == .index([baseball]))
        #expect(lists.browse("1979-80 hockey") == .index([opc, topps]))
        #expect(opc.checklistTitle == "1979–80 O-Pee-Chee Hockey")
        var just18 = topps
        just18.cards.removeLast()
        #expect(lists.browse("same #18") == .cards([opc, just18]))
        #expect(lists.browse("#18", inSet: topps.id) == .cards([just18]))
        #expect(lists.browse("OPC #18") == .cards([opc]))
        #expect(lists.browse("basketball #34-174-139") == .cards([panel]))
        #expect(lists.browse("#m67") == .cards([region]))
        #expect(lists.browse("MW67") == .cards([region]))
        #expect(lists.browse("#67MW", inSet: region.id) == .cards([region]))
        let west = GuideSet(year: "1981", brand: "TOPPS HOCKEY", cards: [card("W67", "WEST PLAYER")])
        let other = GuideSet(year: "1981", brand: "TOPPS", cards: [card("67W", "BASEBALL PLAYER")])
        let plain = GuideSet(year: "1981", brand: "O-PEE-CHEE HOCKEY", cards: [card("67", "HOCKEY PLAYER")])
        let sameYear = OfflineGuide(version: "sample", sets: [west, other, plain])
        #expect(sameYear.browse("#67W") == .cards([west, other]))
        #expect(sameYear.browse("hockey #67-W") == .cards([west]))
        #expect(sameYear.browse("#W67") == .cards([west]))
        #expect(sameYear.browse("1981 hockey #67") == .cards([plain]))
        #expect(sameYear.browse("1981 Topps #67") == .cards([]))
        #expect(lists.browse("#67") == .cards([]))
        #expect(lists.browse("#34") == .cards([]))
        #expect(lists.browse("79", inSet: opc.id) == .cards([]))
        #expect(lists.browse("", inSet: "unavailable") == .cards([]))
    }

    @Test("Search recognizes displayed seasons and maker spellings and keeps exact printed numbers")
    func browseTitles() {
        let issue = GuideSet(year: "1999", brand: "SKYBOX NBA BASKETBALL", cards: [card("0007", "ONE")])
        let other = GuideSet(year: "1999", brand: "ßETA", cards: [card("7", "TWO")])
        let guide = OfflineGuide(version: "test", sets: [issue, other])
        #expect(guide.browse(" # ") == .index([issue, other]))
        #expect(guide.browse("1999-00 skybox NBA") == .index([issue]))
        #expect(guide.browse(other.checklistTitle) == .index([other]))
        #expect(guide.browse("#0007") == .cards([issue]))
        #expect(guide.browse("#7") == .cards([other]))
        #expect(guide.browse("", inSet: other.id) == .cards([other]))
    }

    private static let export = """
    {"format": 1, "version": "4a45d76947174363", "made_at": "2026-11-21T10:15:00", "cards": 3,
     "sets": [
       {"year": "1981", "brand": "FLEER", "twin": "",
        "cards": [{"number": "87", "player": "GRAIG NETTLES", "ungraded": "2.73", "psa9": "31.00", "psa10": "72.49",
                   "dearest": "11.42", "dearest_name": "GRAIG NETTLES (CRAIG ON BACK)"},
                  {"number": 547, "player": "DON HOOD | PETE VUCKOVICH", "ungraded": 1.06, "ask_condition": "EX",
                   "psa6": 4, "psa7": "9.00"}]},
       {"year": 1975, "brand": "TOPPS MINI", "twin": "TOPPS", "cards": [{"number": "590", "player": "CESAR CEDENO"}],
        "something_new": true}
     ]}
    """

    @Test("The export decodes leniently, and a set knows its twin")
    func decoding() throws {
        let guide = try JSONDecoder().decode(OfflineGuide.self, from: Data(Self.export.utf8))
        #expect(guide.version == "4a45d76947174363" && guide.cardCount == 3 && guide.sets.count == 2)
        let nettles = guide.sets[0].cards[0]
        #expect(nettles.psa8.isEmpty && nettles.psa9 == "31.00" && nettles.dearestName == "GRAIG NETTLES (CRAIG ON BACK)")
        #expect(nettles.hasPrice && !guide.sets[1].cards[0].hasPrice)
        // a number where a text is expected is taken as its text
        let hood = guide.sets[0].cards[1]
        #expect(hood.askCondition == "EX" && nettles.askCondition.isEmpty)
        #expect(nettles.psa6.isEmpty && nettles.psa7.isEmpty)
        #expect(hood.psa6 == "4" && hood.psa7 == "9.00")
        #expect(GuideCard(number: "2", player: "Player", psa7: "9.00").hasPrice)
        #expect(hood.number == "547" && hood.ungraded == "1.06" && hood.names == ["DON HOOD", "PETE VUCKOVICH"])
        #expect(guide.sets[1].year == "1975" && guide.sets[1].title == "1975 Topps Mini")
        #expect(guide.sets[1].id == "1975|toppsmini" && guide.sets[1].twinId == "1975|topps")
        #expect(guide.sets[0].twinId == nil && GuideSet.id(year: " 1981 ", brand: "Fleer") == "1981|fleer")
        #expect(GuideSet.numberKey(" #12T ") == "12t")
        #expect(GuideSet.numberKey("0007") == "0007")
        #expect(GuideSet.numberKey(" ##0007 ") == "0007")

        // a server from before the lists: nothing of them in its state, and an answer that is no export
        let old = try JSONDecoder().decode(AppState.self, from: Data("{\"cards\": []}".utf8))
        #expect(old.guideVersion.isEmpty)
        let new = try JSONDecoder().decode(AppState.self, from: Data("{\"cards\": [], \"guide_version\": \"abc\"}".utf8))
        #expect(new.guideVersion == "abc")
        let none = try JSONDecoder().decode(OfflineGuide.self, from: Data("{}".utf8))
        #expect(none.sets.isEmpty && none.version.isEmpty)
    }

    @Test("The lists are kept on the device, and replaced only by what is an export")
    func store() async throws {
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString, isDirectory: true)
        defer { try? FileManager.default.removeItem(at: directory) }

        let before = await OfflineGuideStore(directory: directory).load()
        #expect(before == nil)
        let fetched = Date(timeIntervalSince1970: 1_795_000_000)
        let saved = try await OfflineGuideStore(directory: directory)
            .save(Data(Self.export.utf8), serverURL: "http://mac.local:8765", fetchedAt: fetched)
        #expect(saved.info == GuideInfo(version: "4a45d76947174363", fetchedAt: fetched, serverURL: "http://mac.local:8765", cards: 3, sets: 2))

        // another start of the app finds them as they were kept
        let again = OfflineGuideStore(directory: directory)
        let kept = try #require(await again.load())
        #expect(kept.guide == saved.guide && kept.info == saved.info)

        // an answer that is not an export (an error page, a state) leaves what is kept alone
        await #expect(throws: GuideStoreError.self) {
            try await again.save(Data("{\"error\": \"Not found\"}".utf8), serverURL: "http://mac.local:8765")
        }
        await #expect(throws: GuideStoreError.self) {
            try await again.save(Data("<html>".utf8), serverURL: "http://mac.local:8765")
        }
        let still = await again.load()
        #expect(still?.info.version == "4a45d76947174363")

        await again.remove()
        let gone = await again.load() == nil
        let info = await again.info()
        #expect(gone && info == nil)
    }
}
