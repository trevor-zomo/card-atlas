import CoreGraphics
import CoreText
import Foundation
import ImageIO
import Testing
import UniformTypeIdentifiers
@testable import CardGradingKit

@Suite("OnDeviceCardReader")
struct OnDeviceCardReaderTests {

    // MARK: - Helpers

    private static func makeGuide(includeMiniTwin: Bool = false) -> OfflineGuide {
        var sets: [GuideSet] = [
            GuideSet(
                year: "1975",
                brand: "Topps",
                twin: includeMiniTwin ? "Topps Mini" : "",
                cards: [
                    GuideCard(number: "320", player: "PETE ROSE"),
                    GuideCard(number: "223", player: "ROBIN YOUNT"),
                    GuideCard(number: "500", player: "NOLAN RYAN"),
                ]
            ),
            GuideSet(
                year: "1981",
                brand: "Fleer",
                cards: [
                    GuideCard(number: "371", player: "STEVE NICOSIA"),
                ]
            ),
        ]
        if includeMiniTwin {
            sets.append(GuideSet(
                year: "1975",
                brand: "Topps Mini",
                twin: "Topps",
                cards: [
                    GuideCard(number: "320", player: "PETE ROSE"),
                ]
            ))
        }
        return OfflineGuide(version: "test-1", sets: sets)
    }

    private static func makeRenderedCardPNG(lines: [String], storedRotatedCW degrees: Int) -> Data {
        let w = 600
        let h = 840
        let cs = CGColorSpaceCreateDeviceRGB()
        let ctx = CGContext(
            data: nil,
            width: w,
            height: h,
            bitsPerComponent: 8,
            bytesPerRow: 0,
            space: cs,
            bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue
        )!
        ctx.setFillColor(CGColor(red: 1, green: 1, blue: 1, alpha: 1))
        ctx.fill(CGRect(x: 0, y: 0, width: w, height: h))

        let font = CTFontCreateWithName("Helvetica-Bold" as CFString, 38, nil)
        for (idx, line) in lines.enumerated() {
            let attr = NSAttributedString(string: line, attributes: [
                kCTFontAttributeName as NSAttributedString.Key: font,
                kCTForegroundColorAttributeName as NSAttributedString.Key: CGColor(red: 0, green: 0, blue: 0, alpha: 1),
            ])
            let ctLine = CTLineCreateWithAttributedString(attr)
            ctx.textPosition = CGPoint(x: 48, y: CGFloat(h - 140 - idx * 84))
            CTLineDraw(ctLine, ctx)
        }
        let upright = ctx.makeImage()!
        let output: CGImage
        if degrees == 0 {
            output = upright
        } else {
            let outW = (degrees == 90 || degrees == 270) ? h : w
            let outH = (degrees == 90 || degrees == 270) ? w : h
            let rctx = CGContext(
                data: nil,
                width: outW,
                height: outH,
                bitsPerComponent: 8,
                bytesPerRow: 0,
                space: cs,
                bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue
            )!
            rctx.translateBy(x: CGFloat(outW) / 2, y: CGFloat(outH) / 2)
            rctx.rotate(by: -CGFloat(degrees) * .pi / 180.0)
            rctx.draw(upright, in: CGRect(x: -CGFloat(w) / 2, y: -CGFloat(h) / 2, width: CGFloat(w), height: CGFloat(h)))
            output = rctx.makeImage()!
        }

        let data = NSMutableData()
        let dest = CGImageDestinationCreateWithData(data, UTType.png.identifier as CFString, 1, nil)!
        CGImageDestinationAddImage(dest, output, nil)
        CGImageDestinationFinalize(dest)
        return data as Data
    }

    // MARK: - Orientation Detection (Real Apple Vision OCR)

    @Test("Detects exact clockwise fix rotation across 0, 90, 180, and 270 degree scans via Apple Vision")
    func detectsAllFourOrientations() {
        let lines = ["1975 TOPPS", "320 PETE ROSE", "CINCINNATI REDS", "OUTFIELD", "BATTING RECORD"]
        for storedCW in [0, 90, 180, 270] {
            let expectedFixCW = (360 - storedCW) % 360
            let png = Self.makeRenderedCardPNG(lines: lines, storedRotatedCW: storedCW)
            let (result, upright) = OnDeviceCardReader.detectUprightAndReadText(from: png)
            #expect(result.rotationDegreesCW == expectedFixCW)
            #expect(upright != nil)
            let joined = result.lines.map(\.text).joined(separator: " ").uppercased()
            #expect(joined.contains("PETE ROSE"))
            #expect(joined.contains("320"))
        }
    }

    // MARK: - Checklist & General OCR Interpretation

    @Test("GuideMatcher sure match produces clean identification with no identify note")
    func sureChecklistMatch() {
        let matcher = GuideMatcher(guide: Self.makeGuide(includeMiniTwin: false))
        let front = SideOCRResult(
            lines: [
                ReadLine("PETE ROSE", x: 0.15, y: 0.82, width: 0.55, height: 0.08),
                ReadLine("REDS", x: 0.15, y: 0.72, width: 0.30, height: 0.06),
                ReadLine("OUTFIELD", x: 0.55, y: 0.72, width: 0.30, height: 0.05),
            ],
            rotationDegreesCW: 0
        )
        let back = SideOCRResult(
            lines: [
                ReadLine("320", x: 0.05, y: 0.04, width: 0.14, height: 0.08),
                ReadLine("PETE ROSE", x: 0.22, y: 0.05, width: 0.45, height: 0.06),
                ReadLine("1974", x: 0.10, y: 0.50, width: 0.12, height: 0.03),
                ReadLine("659", x: 0.25, y: 0.50, width: 0.09, height: 0.03),
                ReadLine("185", x: 0.38, y: 0.50, width: 0.09, height: 0.03),
                ReadLine("45", x: 0.50, y: 0.50, width: 0.07, height: 0.03),
                ReadLine(".284", x: 0.65, y: 0.50, width: 0.11, height: 0.03),
                ReadLine("© 1975 TOPPS CHEWING GUM, INC.", x: 0.10, y: 0.92, width: 0.75, height: 0.03),
            ],
            rotationDegreesCW: 180
        )

        let reading = OnDeviceCardReader.interpret(
            front: front,
            back: back,
            matcher: matcher,
            deviceName: "iPhone"
        )
        #expect(reading.confidence == .sure)
        #expect(reading.isIdentifiable)
        #expect(reading.year == "1975")
        #expect(reading.brand == "Topps")
        #expect(reading.cardNumber == "320")
        #expect(reading.player == "PETE ROSE")
        #expect(reading.team == "Reds")
        #expect(reading.playerPosition == "Outfield")
        #expect(reading.identifyNote.isEmpty)
        #expect(reading.readBy == "iPhone")
        #expect(reading.frontRotationCW == 0)
        #expect(reading.backRotationCW == 180)
        #expect(reading.evidence?.front == "PETE ROSE")
        #expect(reading.evidence?.back == "PETE ROSE")
        #expect(reading.evidence?.number == "320")
        #expect(reading.evidence?.sure == true)
        #expect(reading.evidence?.warning.isEmpty == true)
        #expect(reading.suggestions.first?.card.number == "320")
    }

    @Test("An exact name and number on the back cannot overrule the other player on the front")
    func disagreeingNamesRequireReview() {
        let matcher = GuideMatcher(guide: Self.makeGuide())
        let front = SideOCRResult(lines: [ReadLine("NOLAN RYAN")])
        let back = SideOCRResult(lines: [
            ReadLine("320", x: 0.05, y: 0.04, width: 0.14, height: 0.08),
            ReadLine("PETE ROSE", x: 0.22, y: 0.05, width: 0.45, height: 0.06),
            ReadLine("1974 659 185 45 .284"), ReadLine("© 1975 TOPPS CHEWING GUM, INC.")
        ])
        for order in [[front.lines, back.lines], [back.lines, front.lines]] {
            let match = matcher.match(sides: order, hints: GuideHints(lookingThrough: "1975|topps"))
            #expect(match.conflictingFaces && match.confidence == .unsure)
        }
        let reading = OnDeviceCardReader.interpret(front: front, back: back, matcher: matcher)
        #expect(!reading.isIdentifiable && !reading.suggestions.isEmpty)
        #expect(reading.evidence?.front == "NOLAN RYAN")
        #expect(reading.evidence?.back == "PETE ROSE")
        #expect(reading.evidence?.sure == false)

        // A trivia question or a trade note can mention a different player in running text.
        var trivia = back.lines
        trivia[1] = ReadLine("PETER EDWARD ROSE", x: 0.22, y: 0.05, width: 0.45, height: 0.06)
        trivia.append(ReadLine("How many strikeouts did Nolan Ryan record?"))
        let correct = OnDeviceCardReader.interpret(front: SideOCRResult(lines: [ReadLine("PETE ROSE")]),
                                                   back: SideOCRResult(lines: trivia), matcher: matcher)
        #expect(correct.isIdentifiable && correct.player == "PETE ROSE")
        #expect(correct.evidence?.back != "NOLAN RYAN")
    }

    @Test("Size-twin checklist match (Topps vs Topps Mini) keeps caveat note and marks likely")
    func sizeTwinAddsCaveatNote() {
        let matcher = GuideMatcher(guide: Self.makeGuide(includeMiniTwin: true))
        let back = SideOCRResult(
            lines: [
                ReadLine("320", x: 0.05, y: 0.04, width: 0.14, height: 0.08),
                ReadLine("PETE ROSE", x: 0.22, y: 0.05, width: 0.45, height: 0.06),
                ReadLine("1974", x: 0.10, y: 0.50, width: 0.12, height: 0.03),
                ReadLine("659", x: 0.25, y: 0.50, width: 0.09, height: 0.03),
                ReadLine("185", x: 0.38, y: 0.50, width: 0.09, height: 0.03),
                ReadLine("45", x: 0.50, y: 0.50, width: 0.07, height: 0.03),
                ReadLine(".284", x: 0.65, y: 0.50, width: 0.11, height: 0.03),
                ReadLine("© 1975 TOPPS CHEWING GUM, INC.", x: 0.10, y: 0.92, width: 0.75, height: 0.03),
            ]
        )

        let reading = OnDeviceCardReader.interpret(
            front: SideOCRResult(),
            back: back,
            matcher: matcher,
            deviceName: "iPhone"
        )
        #expect(reading.confidence == .likely)
        #expect(reading.isIdentifiable)
        #expect(reading.year == "1975")
        #expect(reading.cardNumber == "320")
        #expect(reading.identifyNote.contains("two sizes"))
        #expect(reading.evidence?.twin == true)
        #expect(reading.evidence?.front.isEmpty == true)
        #expect(reading.evidence?.warning.isEmpty == false)

        let both = OnDeviceCardReader.interpret(
            front: SideOCRResult(lines: [ReadLine("PETE ROSE")]), back: back, matcher: matcher
        )
        #expect(both.evidence?.twin == true)
        #expect(both.evidence?.sure == true)
        #expect(both.evidence?.warning.isEmpty == true)
        #expect(both.confidence == .likely) // Only the server has the scanner measurements.
    }

    @Test("Falls back to general OCR parsing for cards outside cached set lists")
    func generalOCRFallbackOutsideGuide() {
        let matcher = GuideMatcher(guide: Self.makeGuide())
        let front = SideOCRResult(lines: [
            ReadLine("KEN GRIFFEY JR"),
            ReadLine("MARINERS"),
            ReadLine("OUTFIELD"),
        ])
        let back = SideOCRResult(lines: [
            ReadLine("#1"),
            ReadLine("KEN GRIFFEY JR"),
            ReadLine("© 1989 UPPER DECK COMPANY"),
        ])

        let reading = OnDeviceCardReader.interpret(
            front: front,
            back: back,
            matcher: matcher,
            deviceName: "iPhone"
        )
        #expect(reading.confidence == .ocrOnly)
        #expect(reading.isIdentifiable)
        #expect(reading.year == "1989")
        #expect(reading.brand == "UPPER DECK")
        #expect(reading.cardNumber == "1")
        #expect(reading.player.uppercased().contains("GRIFFEY"))
        #expect(reading.identifyNote.contains("not in set lists"))
    }

    @Test("Returns unreadable when required fields cannot be read, leaving the card for the server")
    func unreadableLeavesCardUntouched() {
        let reading = OnDeviceCardReader.interpret(
            front: SideOCRResult(lines: [ReadLine("BASEBALL")]),
            back: SideOCRResult(),
            matcher: GuideMatcher(guide: Self.makeGuide()),
            deviceName: "iPhone"
        )
        #expect(reading.confidence == .unreadable)
        #expect(!reading.isIdentifiable)
    }

    /// A back as Topps printed it in 1975: a record in small figures, and the number of the card larger, if it can be read.
    private static func back(_ name: String, number: String?, copyright: String? = "© 1975 TOPPS CHEWING GUM, INC.",
                             seasons: [String] = ["1973", "1974"]) -> SideOCRResult {
        var lines = [ReadLine(".284", x: 0.80, y: 0.10, width: 0.08, height: 0.02), ReadLine("OF-1B", x: 0.85, y: 0.04, width: 0.08, height: 0.02)]
        if let number { lines.append(ReadLine(number, x: 0.05, y: 0.35, width: 0.10, height: 0.05)) }
        lines.append(ReadLine(name, x: 0.20, y: 0.35, width: 0.45, height: 0.04))
        lines.append(ReadLine("YEAR CLUB # 2B 3B HR RBI", x: 0.10, y: 0.45, width: 0.60, height: 0.02))
        for (row, season) in seasons.enumerated() {
            let y = 0.50 + 0.04 * Double(row)
            lines += [ReadLine(season, x: 0.10, y: y, width: 0.08, height: 0.02), ReadLine("659", x: 0.25, y: y, width: 0.06, height: 0.02),
                      ReadLine("185", x: 0.38, y: y, width: 0.06, height: 0.02), ReadLine("45", x: 0.50, y: y, width: 0.04, height: 0.02)]
        }
        if let copyright { lines.append(ReadLine(copyright, x: 0.10, y: 0.92, width: 0.75, height: 0.02)) }
        return SideOCRResult(lines: lines)
    }

    @Test("A card whose number cannot be read is left for review, not saved under a figure of its statistics")
    func aStatisticIsNoCardNumber() {
        let matcher = GuideMatcher(guide: Self.makeGuide())
        let rose = OnDeviceCardReader.interpret(front: SideOCRResult(lines: [ReadLine("PETE ROSE")]),
                                                back: Self.back("PETE ROSE", number: nil), matcher: matcher)
        #expect(rose.confidence == .unreadable && !rose.isIdentifiable)
        #expect(rose.cardNumber.isEmpty && rose.evidence?.number == "")
        #expect(rose.suggestions.first?.card.number == "320")

        // the same for a player of whom no list knows
        for lists in [matcher, nil] {
            let front = SideOCRResult(lines: [ReadLine("GEORGE BRETT")])
            let unread = OnDeviceCardReader.interpret(front: front, back: Self.back("GEORGE BRETT", number: nil), matcher: lists)
            #expect(!unread.isIdentifiable && unread.cardNumber.isEmpty && unread.evidence?.number == "")
            let read = OnDeviceCardReader.interpret(front: front, back: Self.back("GEORGE BRETT", number: "228"), matcher: lists)
            #expect(read.confidence == .ocrOnly && read.isIdentifiable)
            #expect([read.year, read.brand, read.cardNumber, read.player] == ["1975", "TOPPS", "228", "GEORGE BRETT"])
        }

        // the one figure of the heading needs no larger print; with an average beside it, it could be anything
        var heading = Self.back("GEORGE BRETT", number: nil).lines.filter { $0.text != ".284" }
        heading.append(ReadLine("228", x: 0.06, y: 0.10, width: 0.06, height: 0.02))
        #expect(OnDeviceCardReader.isCardNumber("228", front: [], back: heading))
        #expect(!OnDeviceCardReader.isCardNumber("659", front: [], back: heading))
        heading.append(ReadLine(".284", x: 0.80, y: 0.10, width: 0.08, height: 0.02))
        #expect(!OnDeviceCardReader.isCardNumber("228", front: [], back: heading))
        #expect(OnDeviceCardReader.isCardNumber("228", front: [], back: heading + [ReadLine("Card No. 228 of 660")]))
    }

    @Test("A number is one that a line begins with: not a rank, a draft pick or a figure of the story")
    func numbersOfTheStory() {
        let marked = OnDeviceVisionEngine.markedCardNumber
        #expect(marked("No. 549") == "549" && marked("#57 John Smith") == "57" && marked("Card No. 228 of 660") == "228")
        #expect(marked("CARD NO. 12") == "12")
        for text in ["A, 1968, & ranked No. 3 in NL", "No. 3 in the NL", "Wears No. 5", "No. 1 pick of the draft in 1977.", "#1 DRAFT PICK", "1968"] {
            #expect(marked(text) == nil, "\(text)")
        }

        let story = Self.back("JIM BREWER", number: "549", copyright: "© 1968 TOPPS CHEWING GUM, INC.", seasons: ["1966", "1967"]).lines
            + [ReadLine("A, 1967, & ranked No. 3 in NL", x: 0.10, y: 0.80, width: 0.60, height: 0.03)]
        #expect(!OnDeviceCardReader.isCardNumber("3", front: [], back: story))
        for lists in [GuideMatcher(guide: Self.makeGuide()), nil] {
            let brewer = OnDeviceCardReader.interpret(front: SideOCRResult(lines: [ReadLine("JIM BREWER")]),
                                                      back: SideOCRResult(lines: story), matcher: lists)
            #expect(brewer.isIdentifiable && brewer.cardNumber == "549" && brewer.year == "1968")
        }
    }

    @Test("A number that contradicts the lists is not saved, one that several sets share is")
    func listedPlayerUnderAnotherNumber() {
        let front = SideOCRResult(lines: [ReadLine("PETE ROSE")])
        let misread = OnDeviceCardReader.interpret(front: front, back: Self.back("PETE ROSE", number: "329"),
                                                   matcher: GuideMatcher(guide: Self.makeGuide()))
        #expect(!misread.isIdentifiable && misread.suggestions.first?.card.number == "320")

        var guide = Self.makeGuide()
        guide.sets.append(GuideSet(year: "1975", brand: "Topps Tiffany", cards: [GuideCard(number: "320", player: "PETE ROSE")]))
        let shared = OnDeviceCardReader.interpret(front: front, back: Self.back("PETE ROSE", number: "320"),
                                                  matcher: GuideMatcher(guide: guide))
        #expect(shared.confidence == .ocrOnly && shared.isIdentifiable && shared.suggestions.count >= 2)
        #expect([shared.year, shared.brand, shared.cardNumber] == ["1975", "TOPPS", "320"])
    }

    @Test("A year that contradicts the lists is not saved: the player has this very number in another year")
    func listedPlayerInAnotherYear() {
        let matcher = GuideMatcher(guide: Self.makeGuide())
        func read(_ number: String) -> DeviceCardReading {
            OnDeviceCardReader.interpret(front: SideOCRResult(lines: [ReadLine("PETE ROSE")]),
                                         back: Self.back("PETE ROSE", number: number, copyright: "© 1978 TOPPS CHEWING GUM, INC.",
                                                         seasons: ["1976", "1977"]), matcher: matcher)
        }
        let misread = read("320")
        #expect(!misread.isIdentifiable && misread.suggestions.first?.card.number == "320")
        // under another number it is a card of a set that is not in the lists
        let unlisted = read("20")
        #expect(unlisted.confidence == .ocrOnly && [unlisted.year, unlisted.cardNumber] == ["1978", "20"])
    }

    @Test("A number that the set's list has for somebody else is saved only for a player of another sport")
    func numberOfSomebodyElse() {
        func read(_ back: String, _ brand: String = "Topps", front: String = "WALTER PAYTON") -> DeviceCardReading {
            let guide = OfflineGuide(version: "test-2", sets: [
                GuideSet(year: "1975", brand: brand, cards: [GuideCard(number: "228", player: "GEORGE BRETT")]),
                GuideSet(year: "1974", brand: "Topps", cards: [GuideCard(number: "7", player: "CATFISH HUNTER")]),
            ])
            return OnDeviceCardReader.interpret(front: SideOCRResult(lines: [ReadLine(front)]),
                                                back: Self.back(back, number: "228"), matcher: GuideMatcher(guide: guide))
        }
        #expect(!read("KANSAS CITY").isIdentifiable)
        // a card of another sport has the maker and the year of the listed set, and its own player on both sides
        let payton = read("WALTER PAYTON")
        #expect(payton.confidence == .ocrOnly && payton.cardNumber == "228" && payton.player == "WALTER PAYTON")
        #expect(read("WALTER JERRY PAYTON • RB").isIdentifiable)
        // of a player whom the lists know from another year of this set, the year was misread
        #expect(!read("CATFISH HUNTER", front: "CATFISH HUNTER").isIdentifiable)
        // and of a set that is not listed nothing is known
        #expect(read("KANSAS CITY", "Topps Football").isIdentifiable)
    }

    @Test("Without a copyright line the card is of the year after its last season, not of a season")
    func theYearAfterTheLastSeason() {
        let reading = OnDeviceCardReader.interpret(
            front: SideOCRResult(lines: [ReadLine("GEORGE BRETT"), ReadLine("TOPPS")]),
            back: Self.back("GEORGE BRETT", number: "228", copyright: nil, seasons: ["1996", "1997", "1998"]),
            matcher: GuideMatcher(guide: Self.makeGuide()))
        #expect(reading.year == "1999" && reading.isIdentifiable)
    }

    // MARK: - Activity Rows Integration

    @Test("Blocked reader row offers readOnDevice action only when enabled")
    func blockedReaderActivityRowIncludesFallback() {
        let queue = QueueStatus(
            auto: true,
            state: .waiting,
            waiting: QueueWaiting(measure: 0, read: 39, grade: 0),
            cards: 39,
            blocked: [QueueBlock(step: "read", reason: "the card reader does not answer")],
            retryIn: 40
        )

        let withoutFallback = Activity.labelAndScoreRow(job: nil, queue: queue)
        #expect(withoutFallback?.actions == [.checkNow, .dismiss])

        let withFallback = Activity.labelAndScoreRow(job: nil, queue: queue, canReadOnDevice: true)
        #expect(withFallback?.actions == [.checkNow, .readOnDevice, .dismiss])

        let failedIdentify = JobStatus(
            number: 3, name: "Identify", state: "failed",
            message: "The card reader does not answer: 39 cards not read",
            log: [], cancellable: false, lane: "work"
        )
        let failedRow = Activity.labelAndScoreRow(job: failedIdentify, queue: queue, canReadOnDevice: true)
        #expect(failedRow?.actions == [.readOnDevice, .dismiss])

        let active = Activity.deviceReadingRow(done: 12, total: 39, identified: 10, deviceName: "iPhone")
        #expect(active.tone == .working)
        #expect(active.title == "Reading 12 of 39 on iPhone")
        #expect(active.detail == "10 identified \u{00b7} 2 left for server")
        #expect(active.actions == [.stopDeviceRead])
    }

    // MARK: - APIClient submitDeviceRead & 404 Fallback

    @Test("submitDeviceRead posts to /device_read and falls back to rotate + update on 404")
    func submitDeviceReadAndFallback() async throws {
        final class Recorded: @unchecked Sendable {
            var paths: [String] = []
            var payloads: [[String: Any]] = []
            var return404ForDeviceRead = false
        }
        final class StubProtocol: URLProtocol, @unchecked Sendable {
            nonisolated(unsafe) static var recorded = Recorded()
            override class func canInit(with request: URLRequest) -> Bool { true }
            override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
            override func startLoading() {
                let path = request.url?.path ?? ""
                Self.recorded.paths.append(path)
                if let stream = request.httpBodyStream {
                    stream.open()
                    var data = Data()
                    var buf = [UInt8](repeating: 0, count: 4096)
                    while stream.hasBytesAvailable {
                        let n = stream.read(&buf, maxLength: buf.count)
                        if n > 0 { data.append(buf, count: n) } else { break }
                    }
                    stream.close()
                    if let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any] {
                        Self.recorded.payloads.append(obj)
                    }
                } else if let body = request.httpBody,
                          let obj = try? JSONSerialization.jsonObject(with: body) as? [String: Any] {
                    Self.recorded.payloads.append(obj)
                }

                let status: Int
                let json: String
                if Self.recorded.return404ForDeviceRead && path.hasSuffix("/device_read") {
                    status = 404
                    json = #"{"error":"Not found"}"#
                } else {
                    status = 200
                    json = #"{"card_id":"box01-0001","batch":"box01","position":1,"year":"1975","brand":"Topps","card_number":"320","player":"PETE ROSE","card_code":"1975-TOPPS-320-ROSE","read_by":"iPhone","unread":false}"#
                }
                let resp = HTTPURLResponse(url: request.url!, statusCode: status, httpVersion: nil, headerFields: ["Content-Type": "application/json"])!
                client?.urlProtocol(self, didReceive: resp, cacheStoragePolicy: .notAllowed)
                client?.urlProtocol(self, didLoad: Data(json.utf8))
                client?.urlProtocolDidFinishLoading(self)
            }
            override func stopLoading() {}
        }

        let cfg = URLSessionConfiguration.ephemeral
        cfg.protocolClasses = [StubProtocol.self]
        let session = URLSession(configuration: cfg)
        let api = APIClient(baseURL: URL(string: "http://example.local:8765")!, session: session)

        let reading = DeviceCardReading(
            confidence: .sure,
            year: "1975",
            brand: "Topps",
            cardNumber: "320",
            player: "PETE ROSE",
            team: "Reds",
            playerPosition: "Outfield",
            identifyNote: "",
            readBy: "iPhone",
            frontRotationCW: 90,
            backRotationCW: 0
        )

        // 1. Modern server: single POST to /api/card/box01-0001/device_read
        StubProtocol.recorded = Recorded()
        let saved = try await api.submitDeviceRead("box01-0001", reading: reading)
        #expect(saved.cardCode == "1975-TOPPS-320-ROSE")
        #expect(StubProtocol.recorded.paths == ["/api/card/box01-0001/device_read"])
        #expect(StubProtocol.recorded.payloads.first?["front_rotation"] as? Int == 90)
        #expect(StubProtocol.recorded.payloads.first?["read_by"] as? String == "iPhone")

        // 2. Older server (404 on /device_read): falls back to /rotate + /api/card/box01-0001
        StubProtocol.recorded = Recorded()
        StubProtocol.recorded.return404ForDeviceRead = true
        let fallbackSaved = try await api.submitDeviceRead("box01-0001", reading: reading)
        #expect(fallbackSaved.cardCode == "1975-TOPPS-320-ROSE")
        #expect(StubProtocol.recorded.paths == [
            "/api/card/box01-0001/device_read",
            "/api/card/box01-0001/rotate",
            "/api/card/box01-0001",
        ])
    }
}
