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
    @VisionActor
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

    @Test("More cards can be read at once than there are processors")
    func readsManyCardsAtOnce() async {
        let png = Self.makeRenderedCardPNG(lines: ["1975 TOPPS", "320 PETE ROSE", "CINCINNATI REDS"], storedRotatedCW: 0)
        let many = ProcessInfo.processInfo.activeProcessorCount + 1
        let read = await withTaskGroup(of: Bool.self) { group in
            for _ in 0..<many {
                group.addTask {
                    let reading = await OnDeviceCardReader.readCard(frontData: png, backData: nil, matcher: nil, visionEngine: nil,
                                                                    cards: [], ownedSets: [], deviceName: "Test")
                    return reading.year == "1975" && reading.brand.uppercased() == "TOPPS"
                }
            }
            return await group.reduce(0) { $0 + ($1 ? 1 : 0) }
        }
        #expect(read == many)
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

    @Test("A second reverse panel cannot supply independent front evidence")
    func reverseInFrontSlot() throws {
        let matcher = GuideMatcher(guide: Self.makeGuide())
        let back = Self.back("PETE ROSE", number: "320")
        var reverse = back
        reverse.lines += [ReadLine("BATS BOTH"), ReadLine("THROWS RIGHT")]
        reverse.rotationDegreesCW = 90
        for lists in [matcher, nil] {
            let result = OnDeviceCardReader.interpret(front: reverse, back: back, matcher: lists)
            #expect(!result.isIdentifiable)
            #expect(result.evidence?.front == "")
            #expect(result.evidence?.back == "PETE ROSE")
            #expect(result.evidence?.number == "320")
            #expect(result.evidence?.warning == FaceEvidence.unconfirmedFront)
            #expect(result.frontRotationCW == 90)
            #expect(result.disputesPair)
            #if os(macOS)
            #expect(try APIClient.localPairReading(result, identicalFaces: false).decision == "dispute")
            #endif
        }
        let different = Self.back("NOLAN RYAN", number: "500")
        let crossed = OnDeviceCardReader.interpret(front: reverse, back: different, matcher: matcher)
        #expect(crossed.disputesPair)
        #expect(crossed.evidence?.front == "PETE ROSE" && crossed.evidence?.back == "NOLAN RYAN")
        let oneSide = OnDeviceCardReader.interpret(front: .init(), back: reverse, matcher: matcher)
        #expect(oneSide.isIdentifiable)
    }

    @Test("A numerical table or imprint needs separate reverse captions before rejecting a front")
    func reversePanelSignals() {
        let matcher = GuideMatcher(guide: Self.makeGuide())
        let back = Self.back("PETE ROSE", number: "320")
        let table = ["1971", "1972", "1973", "1974", ".278", "145"]
        func check(_ lines: [String]) -> DeviceCardReading {
            OnDeviceCardReader.interpret(front: .init(lines: (["PETE ROSE"] + lines).map { ReadLine($0) }),
                                         back: back, matcher: matcher)
        }
        for captions in [["BORN 1941", "HEIGHT 5-11"], ["BATS BOTH", "THROWS RIGHT"]] {
            #expect(check(captions + ["© 1975 TOPPS"]).disputesPair)
            #expect(check(captions + table).disputesPair)
            #expect(check(captions).isIdentifiable)
        }
        #expect(check(["© 1975 TOPPS", "BATS BOTH", "BATS"]).isIdentifiable)
        #expect(check(["© 1975 TOPPS", "PRINTED", "PRTD"]).isIdentifiable)
        #expect(check(table).isIdentifiable)
    }

    @Test("A numbered back can corroborate a player on two stacked, centered lines")
    func stackedBackEvidence() {
        let matcher = GuideMatcher(guide: Self.makeGuide())
        func check(_ left: String = "PETE", _ right: String = "ROSE", x: Double = 0.37, y: Double = 0.16,
                   stamp: String = "© 1975 TOPPS", extra: [ReadLine] = []) -> DeviceCardReading {
            let back = [ReadLine("320", x: 0.06, y: 0.04, width: 0.08, height: 0.04),
                        ReadLine(left, x: 0.35, y: 0.10, width: 0.30, height: 0.05),
                        ReadLine(right, x: x, y: y, width: 0.26, height: 0.05)] + extra +
                [ReadLine("HEIGHT 6-2 WEIGHT 195"), ReadLine(stamp, x: 0.1, y: 0.95, width: 0.7, height: 0.02)]
            return OnDeviceCardReader.interpret(front: .init(lines: [ReadLine("PETE ROSE")]),
                                                 back: .init(lines: back), matcher: matcher)
        }
        let r = check()
        #expect(r.isIdentifiable && r.confidence == .sure)
        #expect(r.evidence?.back == "PETE ROSE")
        #expect(r.evidence?.number == "320")
        #expect(check("NOLAN", "RYAN").disputesPair)
        for other in [check("PETE", "ROSS"), check(x: 0.7), check(y: 0.09), check(y: 0.38),
                      check(stamp: "TOPPS"), check(extra: [ReadLine("NOLAN RYAN")])] {
            #expect(other.evidence?.back != "PETE ROSE")
        }
    }

    @Test("A second marked number in the heading stays for review")
    func competingMarkedNumbers() {
        let lists = GuideMatcher(guide: Self.makeGuide())
        func check(_ label: String, y: Double = 0.05) -> DeviceCardReading {
            var back = Self.back("PETE ROSE", number: "320")
            back.lines.insert(ReadLine(label, x: 0.8, y: y, width: 0.09, height: 0.05), at: 1)
            return OnDeviceCardReader.interpret(front: .init(lines: [ReadLine("PETE ROSE")]),
                                                 back: back, matcher: lists)
        }
        for tag in ["#321", "No. 321"] {
            let r = check(tag)
            #expect(!r.isIdentifiable)
            #expect(r.evidence?.sure == false)
            #expect(r.evidence?.number.isEmpty == true)
            #expect(r.identifyNote.contains("numbers"))
            #expect(r.suggestions.first?.card.number == "320")
        }
        #expect(check("#320").isIdentifiable)
        #expect(check("9").isIdentifiable)
        #expect(check("#321", y: 0.75).isIdentifiable)
        #expect(check("A #321 draft pick").isIdentifiable)
    }

    @Test("Competing card labels on either face outweigh a matching checklist and player")
    func explicitNumberConflicts() throws {
        let lists = GuideMatcher(guide: Self.makeGuide())
        func read(_ text: String, frontLabel: Bool) -> DeviceCardReading {
            var front = SideOCRResult(lines: [ReadLine("PETE ROSE")])
            var back = Self.back("PETE ROSE", number: "320")
            let line = ReadLine(text, x: 0.06, y: text.hasPrefix("CARD") ? 0.81 : 0.19,
                                width: 0.20, height: 0.04)
            if frontLabel { front.lines.append(line) } else { back.lines.append(line) }
            return OnDeviceCardReader.interpret(front: front, back: back, matcher: lists)
        }
        for face in [true, false] {
            for tag in ["CARD NO. 321", "Card No. 321 of 660", "CARD #321", "CARD NUMBER: 321",
                        "#321", "No. 321 PETE ROSE", "#321 PETE ROSE"] {
                let r = read(tag, frontLabel: face)
                #expect(!r.isIdentifiable && r.evidence?.sure == false, "\(tag)")
                #expect(r.cardNumber.isEmpty && r.evidence?.number == "")
                #expect(r.identifyNote.contains("numbers"))
                #expect(r.suggestions.first?.card.number == "320")
                #if os(macOS)
                #expect(try APIClient.localPairReading(r, identicalFaces: false).decision != "identify")
                #endif
            }
            for safe in ["CARD NO. 320", "NO. 320", "#320", "#1 DRAFT PICK", "# 2B 3B HR",
                         "NO. 7 IN THE LEAGUE", "Wears No. 3 for his soccer team", "321", ".321",
                         "# .321", "No. .321", "No. -2", "11-7", "AVG .321", "120 RBI"] {
                #expect(read(safe, frontLabel: face).isIdentifiable, "\(safe)")
            }
        }
    }

    @Test("A card number joined to publisher or player text still challenges the corner")
    func mergedCardLabelConflicts() throws {
        let matcher = GuideMatcher(guide: OfflineGuide(version: "labels", sets: [
            GuideSet(year: "1993", brand: "FLEER", cards: [GuideCard(number: "37", player: "MARCUS RIVERS")]),
            GuideSet(year: "1992", brand: "FLEER", cards: [GuideCard(number: "87", player: "MARCUS RIVERS")]),
        ]))
        func read(_ legend: String, onFront: Bool) -> DeviceCardReading {
            var front = [ReadLine("MARCUS RIVERS", x: 0.20, y: 0.12, width: 0.53, height: 0.04),
                         ReadLine("DODGERS", x: 0.20, y: 0.18, width: 0.33, height: 0.04),
                         ReadLine("CATCHER", x: 0.20, y: 0.25, width: 0.33, height: 0.04)]
            var back = [ReadLine("37", x: 0.05, y: 0.03, width: 0.06, height: 0.05),
                        ReadLine("MARCUS RIVERS", x: 0.34, y: 0.11, width: 0.5, height: 0.04),
                        ReadLine("BATS: R  THROWS: L", x: 0.2, y: 0.39, width: 0.5, height: 0.04),
                        ReadLine("© 1993 FLEER CORP.", x: 0.2, y: 0.92, width: 0.65, height: 0.04)]
            let line = ReadLine(legend, x: 0.15, y: 0.72, width: 0.68, height: 0.04)
            if onFront { front.append(line) } else { back.append(line) }
            let b = SideOCRResult(lines: back)
            let read = OnDeviceCardReader.interpret(front: .init(lines: front), back: b, matcher: matcher)
            return OnDeviceCardReader.checkRivalNumber(read, back: b, matcher: matcher,
                                                      confirm: { _ in }, native: { _ in ["37"] }) { _ in ["37"] }
        }
        for side in [true, false] {
            for tag in ["CARD NO. 87 OF 600 • FLEER", "CARD #87 MARCUS RIVERS • CATCHER", "CARD #87 • FLEER",
                        "FLEER · CARD NO. 87 OF 600", "MARCUS RIVERS | CARD NUMBER: 87", "CARD #87/600",
                        "CARD NO. 87 OF 600 © 1993 FLEER", "CARD #37 • CARD #87", "CARD #87 • CARD #37"] {
                let result = read(tag, onFront: side)
                #expect(!result.isIdentifiable && result.evidence?.sure == false, "front \(side), \(tag)")
                #expect(result.cardNumber.isEmpty && result.evidence?.number == "" && result.identifyNote.contains("numbers"))
                #expect(result.suggestions.first?.card.number == "37")
                #if os(macOS)
                #expect(try APIClient.localPairReading(result, identicalFaces: false).decision == "review")
                #endif
            }
            for tag in ["CARD #37 • FLEER", "CARD NO. 37 OF 600 • FLEER", "WORE #87 IN HIS ROOKIE SEASON",
                        "ALSO SEE CARD NO. 87 FOR CAREER STATS", "UNIFORM NO. 87", "87 OF 600",
                        "ALSO SEE • CARD #87", "WEARS • NO. 87", "CARD #37/600", "87/600",
                        "CAREER • #87", "CARD #.287 • FLEER", "CARD #87 WAS HIS FIRST CARD",
                        "FLEER • CARD #37", "MARCUS RIVERS • CARD #37", "CARD #37 • CARD #37"] {
                let result = read(tag, onFront: side)
                #expect(result.confidence == .sure && result.cardNumber == "37", "front \(side), \(tag)")
                #if os(macOS)
                #expect(try APIClient.localPairReading(result, identicalFaces: false).decision == "identify")
                #endif
            }
        }
        for tag in ["CARD NO. 87 OF 600 • FLEER", "CARD #87/600", "CARD #37 • CARD #87"] {
            let number = OnDeviceCardReader.corroboratedNumber("37", label: ["37", tag], corner: ["37"],
                                                              right: false) { _ in ["37"] }
            #expect(number == nil, "\(tag)")
        }
    }

    @Test("Competing dated publishers on either face are independent of the order or year")
    func competingIssuers() {
        let matcher = GuideMatcher(guide: Self.makeGuide())
        func check(_ first: String, _ second: String, bothOnBack: Bool = false) -> DeviceCardReading {
            var front = SideOCRResult(lines: [ReadLine("PETE ROSE")])
            var back = Self.back("PETE ROSE", number: "320", copyright: nil)
            if bothOnBack { back.lines.append(ReadLine(first)) } else { front.lines.append(ReadLine(first)) }
            back.lines.append(ReadLine(second))
            return OnDeviceCardReader.interpret(front: front, back: back, matcher: matcher)
        }
        let fleer = "© 1975 FLEER CORP.", topps = "© 1975 TOPPS CHEWING GUM, INC."
        for reading in [check(fleer, topps), check(topps, fleer), check(fleer, topps, bothOnBack: true),
                        check(topps, fleer, bothOnBack: true), check("", fleer + " • " + topps),
                        check("", "Printed in USA " + fleer + " • " + topps),
                        check("", "(C) 1975 FLEER • COPYRIGHT 1975 TOPPS")] {
            #expect(!reading.isIdentifiable && reading.evidence?.sure == false)
            #expect(reading.brand.isEmpty && reading.identifyNote.contains("publishers"))
        }
        for other in [topps, "© 1970 MLB logos", "Played baseball and soccer in 1972"] {
            #expect(check(other, topps).isIdentifiable)
        }
    }

    @Test("Only two crop reads of the same neighbouring checklist number challenge a sure read")
    func rivalCardNumbers() {
        let lists = GuideMatcher(guide: OfflineGuide(version: "numbers", sets: [
            GuideSet(year: "1975", brand: "TOPPS", cards: [GuideCard(number: "320", player: "PETE ROSE")]),
            GuideSet(year: "1976", brand: "TOPPS", cards: [
                GuideCard(number: "321", player: "PETE ROSE"), GuideCard(number: "322", player: "ROBIN YOUNT"),
                GuideCard(number: "456", player: "PETE ROSE")]),
            GuideSet(year: "1981", brand: "FLEER", cards: [GuideCard(number: "323", player: "PETE ROSE")])
        ]))
        let front = SideOCRResult(lines: [ReadLine("PETE ROSE")])
        let back = SideOCRResult(lines: [ReadLine("320", x: 0.05, y: 0.05, width: 0.11, height: 0.05),
                                        ReadLine("PETE ROSE", x: 0.18, y: 0.05, width: 0.45, height: 0.05),
                                        ReadLine("© 1975 TOPPS", x: 0.2, y: 0.85, width: 0.55, height: 0.03)])
        let original = OnDeviceCardReader.interpret(front: front, back: back, matcher: lists)
        #expect(original.isIdentifiable && original.confidence == .sure)
        func checked(_ first: [String], _ second: [String]) -> DeviceCardReading {
            var crops: [CGRect] = []
            return OnDeviceCardReader.checkRivalNumber(original, back: back, matcher: lists) { rect in
                #expect(!crops.contains(rect))
                crops.append(rect)
                return crops.count == 1 ? first : second
            }
        }
        let result = checked(["321"], ["#321"])
        #expect(!result.isIdentifiable && result.confidence == .unreadable)
        #expect(result.cardNumber.isEmpty && result.year.isEmpty && result.evidence?.number == "")
        #expect(result.evidence?.sure == false && result.evidence?.back == "PETE ROSE")
        #expect(result.suggestions == original.suggestions)
        #expect(result.identifyNote.contains("320") && result.identifyNote.contains("321"))
        for other in ["322", "323", "456", "320", "32", ""] {
            #expect(checked([other], [other]) == original)
            #expect(checked(["321"], [other]) == original)
        }
        #expect(checked(["321", "322"], ["321"]) == original)
        var far = back
        far.lines[0].y = 0.65
        for side in [far, SideOCRResult()] {
            #expect(OnDeviceCardReader.checkRivalNumber(original, back: side, matcher: lists) { _ in
                Issue.record("Only check an isolated printed number in a top corner")
                return []
            } == original)
        }
    }

    @Test("A career table cannot override the dated publisher line")
    func incompatiblePublisherYear() {
        let lists = GuideMatcher(guide: Self.makeGuide())
        func read(_ line: String) -> DeviceCardReading {
            OnDeviceCardReader.interpret(front: .init(lines: [ReadLine("PETE ROSE")]),
                back: Self.back("PETE ROSE", number: "320", copyright: line), matcher: lists)
        }
        let conflict = read("© 1974 TOPPS")
        #expect(!conflict.isIdentifiable && conflict.year.isEmpty)
        #expect(conflict.evidence?.sure == false && conflict.evidence?.number == "320")
        #expect(read("© 1975 TOPPS").isIdentifiable)
        #expect(read("© 1974 League logos").isIdentifiable)
    }

    @Test("A trusted number cannot resolve conflicting player, club, set or sport captions")
    func conflictingPrintedCaptions() throws {
        let guide = GuideMatcher(guide: OfflineGuide(version: "captions", sets: [
            GuideSet(year: "1989", brand: "UPPER DECK", cards: [
                GuideCard(number: "216", player: "FRANK MORGAN"), GuideCard(number: "407", player: "LAURA HAYES"),
                GuideCard(number: "512", player: "NEW YORK YANKEES"), GuideCard(number: "513", player: "ATLANTA BRAVES")
            ]),
            GuideSet(year: "1994", brand: "UPPER DECK", cards: [GuideCard(number: "218", player: "FRANK MORGAN")]),
            GuideSet(year: "1988", brand: "TOPPS", cards: [GuideCard(number: "616", player: "JOE WAYNE")])
        ]))
        func read(_ face: String = "", _ heading: String = "", team: String = "YANKEES",
                  club: String = "YANKEES", body: String = "") -> DeviceCardReading {
            let front = SideOCRResult(lines: [ReadLine(team), ReadLine(face), ReadLine("FRANK MORGAN"),
                                              ReadLine("SHORTSTOP")], rotationDegreesCW: 90)
            let back = SideOCRResult(lines: [
                ReadLine("#216", x: 0.88, y: 0.04, width: 0.08, height: 0.05),
                ReadLine("FRANK MORGAN", x: 0.06, y: 0.07, width: 0.45, height: 0.04),
                ReadLine(club, x: 0.07, y: 0.12, width: 0.3, height: 0.04),
                ReadLine(heading, x: 0.1, y: 0.21, width: 0.65, height: 0.04),
                ReadLine(body, x: 0.1, y: 0.73, width: 0.65, height: 0.04),
                ReadLine("© 1989 UPPER DECK", x: 0.12, y: 0.94, width: 0.63, height: 0.03)
            ], rotationDegreesCW: 270)
            let reading = OnDeviceCardReader.interpret(front: front, back: back, matcher: guide)
            return OnDeviceCardReader.checkRivalNumber(reading, back: back, matcher: guide, confirm: { _ in },
                                                      native: { _ in ["216"] }) { _ in ["216"] }
        }
        let conflicts = [
            ("year", read("1994 UPPER DECK")), ("year", read("Upper  Deck 1994")),
            ("player", read("LAURA HAYES · SHORTSTOP")), ("player", read("", "JOE WAYNE | FIRST BASEMAN")),
            ("player", read("", "SHORTSTOP • JOE WAYNE")),
            ("clubs", read(team: "BRAVES • SHORTSTOP")), ("clubs", read(club: "SHORTSTOP | ATLANTA BRAVES")),
            ("sport", read("PRO HOCKEY")), ("sport", read("UPPER DECK FOOTBALL"))
        ]
        for (field, result) in conflicts {
            #expect(!result.isIdentifiable && result.confidence == .unreadable && result.evidence?.sure == false,
                    "\(field)")
            #expect(result.identifyNote.contains(field) && result.identifyNote == result.evidence?.warning, "\(field)")
            #expect(result.cardNumber == "216" && result.evidence?.number == "216")
            #expect(result.suggestions.first?.card.number == "216")
            #expect(result.frontRotationCW == 90 && result.backRotationCW == 270)
            #if os(macOS)
            #expect(try APIClient.localPairReading(result, identicalFaces: false).decision == "review")
            #endif
        }
        let controls = [
            read("1989 UPPER DECK"), read("1983 UPPER DECK"), read("1994"), read("1994 UPPER DECK ALL STARS"),
            read("FRANK MORGAN • SHORTSTOP"), read("", "FRANK MORGAN #218"), read("NEW YORK • SHORTSTOP"),
            read("SCOUTING REPORT • SHORTSTOP"), read("", "FACING JOE WAYNE • SHORTSTOP"),
            read(team: "YANKEES / BRAVES"), read(team: "NEW YORK YANKEES • SHORTSTOP"),
            read("BRAVES • SHORTSTOP", team: "YANKEES / BRAVES"), read("", "BRAVES • SHORTSTOP", club: "YANKEES / BRAVES"),
            read("PRO BASEBALL", team: "PRO HOCKEY"),
            read(body: "JOE WAYNE • FIRST BASEMAN"), read(body: "ATLANTA BRAVES | SHORTSTOP"),
            read("PRO BASEBALL"), read("HOCKEY"), read("HIS DAD PLAYED PRO HOCKEY"), read("PRO BASEBALL / PRO HOCKEY")
        ]
        for result in controls {
            #expect(result.confidence == .sure && result.year == "1989" && result.cardNumber == "216")
            #expect(result.player == "FRANK MORGAN" && result.brand == "UPPER DECK")
            #if os(macOS)
            #expect(try APIClient.localPairReading(result, identicalFaces: false).decision == "identify")
            #endif
        }
    }

    @Test("Opposing club headings with the same player and number wait for review")
    func contraryClubHeadings() {
        let lists = GuideMatcher(guide: OfflineGuide(version: "clubs", sets: [
            GuideSet(year: "1975", brand: "TOPPS", cards: [
                GuideCard(number: "320", player: "PETE ROSE"),
                GuideCard(number: "301", player: "PHILADELPHIA PHILLIES"),
                GuideCard(number: "302", player: "CINCINNATI REDS")])
        ]))
        func read(_ team: String, y: Double = 0.12) -> DeviceCardReading {
            var back = Self.back("PETE ROSE", number: "320")
            back.lines.insert(ReadLine(team, x: 0.17, y: y, width: 0.36, height: 0.06), at: 1)
            return OnDeviceCardReader.interpret(front: .init(lines: [ReadLine("REDS"), ReadLine("PETE ROSE")]),
                                                back: back, matcher: lists)
        }
        let conflict = read("PHILADELPHIA PHILLIES")
        #expect(!conflict.isIdentifiable && conflict.evidence?.sure == false)
        #expect(conflict.identifyNote.contains("clubs"))
        #expect(conflict.evidence?.front == "PETE ROSE" && conflict.evidence?.back == "PETE ROSE")
        #expect(read("CINCINNATI REDS").isIdentifiable)
        #expect(read("PHILADELPHIA PHILLIES", y: 0.66).isIdentifiable)
        #expect(read("HE JOINED PHILLIES").isIdentifiable)
    }

    @Test("An unambiguous position on the front can veto a competing sports product")
    func sportPositionAndProduct() {
        let lists = GuideMatcher(guide: OfflineGuide(version: "sport", sets: [
            GuideSet(year: "1975", brand: "TOPPS", cards: [GuideCard(number: "320", player: "PETE ROSE")]),
            GuideSet(year: "1975", brand: "TOPPS FOOTBALL", cards: [GuideCard(number: "320", player: "JOHN SMITH")])
        ]))
        func read(_ position: String, matcher: GuideMatcher) -> DeviceCardReading {
            OnDeviceCardReader.interpret(front: .init(lines: [ReadLine(position), ReadLine("PETE ROSE")]),
                back: Self.back("PETE ROSE", number: "320"), matcher: matcher)
        }
        let conflict = read("QUARTERBACK", matcher: lists)
        #expect(!conflict.isIdentifiable && conflict.evidence?.sure == false)
        #expect(conflict.identifyNote.contains("sport"))
        #expect(read("OUTFIELD", matcher: lists).isIdentifiable)
        #expect(read("CENTER", matcher: lists).isIdentifiable)
        #expect(read("HE PLAYED QUARTERBACK AT SCHOOL", matcher: lists).isIdentifiable)
        let onlyBaseball = GuideMatcher(guide: Self.makeGuide())
        for position in ["QUARTERBACK", "KICKER", "DEFENCEMAN", "DEFENSEMAN", "GOALTENDER",
                         "GOALIE", "LEFT WING", "RIGHT WING", "POINT GUARD", "PITCHER • GOALTENDER",
                         "BRUINS - GOALTENDER"] {
            let r = read(position, matcher: onlyBaseball)
            #expect(!r.isIdentifiable && r.evidence?.sure == false, "\(position)")
            #expect(r.identifyNote.contains("sport"))
        }
        for text in ["CENTER", "COACH", "GUARD", "FORWARD", "HE PLAYED QUARTERBACK AT SCHOOL",
                     "HE ALSO PLAYED SOCCER", "MULTISPORT STAR"] {
            #expect(read(text, matcher: onlyBaseball).isIdentifiable)
        }
        for product in ["OPC HOCKEY", "TOPPS SOCCER", "TOPPS MULTI-SPORT", "TOPPS MULTISPORT"] {
            #expect(!GuideMatcher.conflictingSport(positions: ["Left Wing"], brand: product))
        }
        #expect(!GuideMatcher.conflictingSport(positions: ["Quarterback"], brand: "TOPPS FOOTBALL"))
        #expect(GuideMatcher.conflictingSport(positions: ["Quarterback"], brand: "TOPPS HOCKEY"))
    }

    @Test("Local number proof requires two complete literal readings without a conflict")
    func literalNumberProof() {
        func verify(_ label: [String], _ corner: [String], number: String = "320", native: [[String]] = []) -> String? {
            var seen: [CGRect] = []
            return OnDeviceCardReader.corroboratedNumber(number, label: label, corner: corner, right: false) { box in
                #expect(!seen.contains(box))
                seen.append(box)
                guard seen.count <= native.count else {
                    Issue.record("A contradictory or complete reading should not trigger more reads")
                    return []
                }
                return native[seen.count - 1]
            }
        }
        var regions: [CGRect] = []
        let verified = OnDeviceCardReader.corroboratedNumber("320", label: [], corner: [], right: true) {
            regions.append($0)
            return ["320"]
        }
        #expect(verified == "320")
        #expect(regions == [CGRect(x: 0, y: 0, width: 1, height: 0.25),
                            CGRect(x: 0.75, y: 0, width: 0.25, height: 0.5)])
        #expect(verify(["003"], ["003"], number: "003") == "003")
        #expect(verify(["3"], ["003"], number: "003") == nil)
        #expect(verify(["320"], ["320"]) == "320")
        #expect(verify(["320"], ["320."], native: [["320"], ["320"]]) == "320")
        #expect(verify([], [], native: [["320"], ["320"]]) == "320")
        #expect(verify(["320"], [], native: [["320"], ["319"]]) == nil)
        #expect(verify([], [], native: [["321"]]) == nil)
        #expect(verify(["#320"], ["320"], native: [["#320"]]) == nil)
        #expect(verify(["320", "CARD NO. 321"], ["320"]) == nil)
        #expect(verify(["320"], ["320", "CARD #321"]) == nil)
        #expect(verify(["320"], ["320"], number: "0320") == nil)
        #expect(verify(["320"], ["320"], number: "٣٢٠") == nil)
        #expect(verify(["320"], ["320"], number: "") == nil)
        for contrary in [["321"], ["320", "320"], ["320", "3"], ["#321"], ["No. 321"], ["3200"], ["٣٢٠"]] {
            #expect(verify(contrary, ["320"]) == nil)
            #expect(verify(["320"], contrary) == nil)
        }
    }

    @Test("Number corroboration stays outside app evidence and only covers same-product cross-year rivals")
    func localCrossYearProof() throws {
        let sets = [
            GuideSet(year: "1975", brand: "Topps Football", cards: [
                GuideCard(number: "003", player: "JOHN SMITH"), GuideCard(number: "004", player: "JOHN SMITH")]),
            GuideSet(year: "1976", brand: "TOPPS-FOOTBALL", cards: [
                GuideCard(number: "013", player: "JOE COLE | JOHN SMITH"),
                GuideCard(number: "033", player: "TOM SMITH"),
                GuideCard(number: "053", player: "JOHN SMITH JR."),
                GuideCard(number: "8", player: "JOHN SMITH")]),
            GuideSet(year: "1977", brand: "TOPPS", cards: [GuideCard(number: "006", player: "JOHN SMITH")]),
            GuideSet(year: "1978", brand: "TOPPS CHROME FOOTBALL", cards: [
                GuideCard(number: "007", player: "JOHN SMITH")])
        ]
        let matcher = GuideMatcher(guide: OfflineGuide(version: "number", sets: sets))
        #expect(matcher.rivalNumbers(player: "John Smith", brand: "TOPPS FOOTBALL", number: "003",
                                     excludingYear: 1975) == ["013"])
        #expect(matcher.rivalNumbers(player: "Smith", brand: "TOPPS FOOTBALL", number: "003",
                                     excludingYear: 1975).isEmpty)
        let back = SideOCRResult(lines: [ReadLine("003", x: 0.06, y: 0.04, width: 0.08, height: 0.04)])
        var card = DeviceCardReading(confidence: .sure, year: "1975", brand: "TOPPS FOOTBALL", cardNumber: "003",
                                     player: "JOHN SMITH", readBy: "Mac")
        card.evidence = FaceEvidence(front: "JOHN SMITH", back: "JOHN SMITH", number: "003", sure: true)
        func check(_ input: DeviceCardReading, guide: GuideMatcher) -> String? {
            var confirmation: String?
            let result = OnDeviceCardReader.checkRivalNumber(input, back: back, matcher: guide, confirm: {
                confirmation = $0
            }, native: { _ in [] }) { _ in ["003"] }
            #expect(result == input)
            return confirmation
        }
        #expect(check(card, guide: matcher) == "003")
        let oneYear = GuideMatcher(guide: OfflineGuide(version: "one", sets: [sets[0]]))
        #expect(check(card, guide: oneYear) == nil)
        #if os(macOS)
        let payload = try #require(APIClient.localPairReading(card, identicalFaces: false).payload)
        #expect(Set(payload.keys) == ["reading", "front_rotation", "back_rotation", "suggestions"])
        #expect(!(try String(decoding: JSONSerialization.data(withJSONObject: payload), as: UTF8.self))
            .contains("verified_number"))
        #endif
        card.evidence?.back = ""
        #expect(check(card, guide: matcher) == nil)
        card.evidence?.back = "ANOTHER PLAYER"
        #expect(check(card, guide: matcher) == nil)
    }

    @Test("The Mac can recheck a size twin's numbered name above the career table")
    func localTwinNumber() {
        let cards = [GuideCard(number: "320", player: "PETE ROSE")]
        let matcher = GuideMatcher(guide: OfflineGuide(version: "twins", sets: [
            GuideSet(year: "1975", brand: "TOPPS", twin: "TOPPS MINI", cards: cards),
            GuideSet(year: "1975", brand: "TOPPS MINI", twin: "TOPPS", cards: cards),
            GuideSet(year: "1974", brand: "TOPPS", cards: [GuideCard(number: "321", player: "PETE ROSE")])
        ]))
        let front = SideOCRResult(lines: [ReadLine("PETE ROSE")])
        let back = SideOCRResult(lines: [
            ReadLine("320", x: 0.07, y: 0.38, width: 0.1, height: 0.04),
            ReadLine("PETE ROSE", x: 0.19, y: 0.38, width: 0.5, height: 0.04),
            ReadLine("© 1975 TOPPS", x: 0.2, y: 0.94, width: 0.6, height: 0.03)
        ])
        let card = OnDeviceCardReader.interpret(front: front, back: back, matcher: matcher, deviceName: "Mac")
        #expect(card.confidence == .likely && card.evidence?.twin == true && card.evidence?.sure == true)
        for caption in ["PRO HOCKEY", "QUARTERBACK", "1976 TOPPS"] {
            let conflict = SideOCRResult(lines: front.lines + [ReadLine(caption)])
            let result = OnDeviceCardReader.interpret(front: conflict, back: back, matcher: matcher, deviceName: "Mac")
            #expect(!result.isIdentifiable && result.evidence?.sure == false, "\(caption)")
        }
        func check(_ source: SideOCRResult, _ first: [String], _ second: [String]) -> String? {
            var verified: String?
            var regions: [CGRect] = []
            let result = OnDeviceCardReader.checkRivalNumber(card, back: source, matcher: matcher,
                confirm: { verified = $0 }, native: { regions.append($0); return second },
                read: { regions.append($0); return first })
            #expect(result == card)
            if verified != nil {
                #expect(regions.count == 2 && regions[0] != regions[1])
                #expect(regions.allSatisfy { $0.contains(CGPoint(x: 0.12, y: 0.4)) && $0.maxY < 0.5 })
            }
            return verified
        }
        #expect(check(back, ["320"], ["320"]) == "320")
        for bad in [[], ["321"], ["#320"], ["320", "321"]] {
            #expect(check(back, bad, ["320"]) == nil)
            #expect(check(back, ["320"], bad) == nil)
        }
        var table = back
        table.lines[0].y = 0.68
        #expect(check(table, ["320"], ["320"]) == nil)
        var wrongName = back
        wrongName.lines[1].text = "JOHNNY BENCH"
        #expect(check(wrongName, ["320"], ["320"]) == nil)
        var repeated = back
        repeated.lines.append(back.lines[0])
        #expect(check(repeated, ["320"], ["320"]) == nil)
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

    @Test("A club or a near match to a different player cannot confirm a numbered back")
    func unsupportedPlayerPair() {
        let baseball = GuideSet(year: "1971", brand: "TOPPS", cards: [
            GuideCard(number: "652", player: "BRAVES TEAM"), GuideCard(number: "646", player: "BOBBY FLOYD"),
            GuideCard(number: "685", player: "MOE DRABOWSKY")
        ])
        let football = GuideSet(year: "1976", brand: "TOPPS FOOTBALL", cards: [
            GuideCard(number: "441", player: "MICK TINGELHOFF"), GuideCard(number: "646", player: "OTHER PLAYER")
        ])
        let basketball = GuideSet(year: "1975", brand: "TOPPS BASKETBALL", cards: [
            GuideCard(number: "276", player: "GERALD GOVAN")
        ])
        let matcher = GuideMatcher(guide: OfflineGuide(version: "pairs", sets: [football, baseball, basketball]))
        for (set, number, name, labels) in [
            (baseball, "646", "BOBBY FLOYD", ["BOBBY FLOYD", "KANSAS CITY ROYALS"]),
            (baseball, "685", "MOE DRABOWSKY", ["MOE DRABOWSKY", "ST. LOUIS CARDINALS"]),
            // Two separate OCR lines give a checklist surname but no independent full back name.
            (basketball, "276", "GERALD GOVAN", ["GERALD", "GOVAN", "UTAH STARS • FORWARD"])
        ] {
            let back = SideOCRResult(lines: [
                ReadLine(number, x: 0.05, y: 0.04, width: 0.12, height: 0.07)
            ] + labels.map { ReadLine($0) } + [
                ReadLine("© \(set.year) TOPPS", x: 0.1, y: 0.9, width: 0.6, height: 0.03)
            ], rotationDegreesCW: 180)
            let good = OnDeviceCardReader.interpret(
                front: SideOCRResult(lines: [ReadLine(name)]), back: back, matcher: matcher
            )
            #expect(good.isIdentifiable && good.confidence == .sure && good.player == name)
            #expect(good.evidence?.front == name && good.evidence?.number == number)
            for label in ["BRAVES", "ROYALS", "MICK TINGELHOF"] {
                let front = SideOCRResult(lines: [ReadLine(label)], rotationDegreesCW: 270)
                for hints in [[:], [set.id: 1.0]] {
                    let read = OnDeviceCardReader.interpret(front: front, back: back, likeness: hints,
                        matcher: matcher, ownedSets: Set(hints.keys), deviceName: "Offline")
                    #expect(!read.isIdentifiable && read.confidence == .unreadable && read.player.isEmpty)
                    #expect(read.suggestions.first?.card.player == name && read.cardNumber == number)
                    #expect(read.evidence?.front == "" && read.evidence?.back == (number == "276" ? "" : name))
                    #expect(read.evidence?.number == number && read.evidence?.sure == false)
                    #expect(read.identifyNote.contains("pair") && read.evidence?.warning == read.identifyNote)
                    #expect(read.readBy == "Offline" && read.frontRotationCW == 270 && read.backRotationCW == 180)
                }
            }
        }
    }

    @Test("Uncached OCR does not join a front to a different plain or split back heading")
    func unlistedPairs() {
        for matcher in [GuideMatcher(guide: Self.makeGuide()), nil] {
            for labels in [["GERALD GOVAN"], ["GERALD", "GOVAN"]] {
                var lines = [ReadLine("276", x: 0.06, y: 0.05, width: 0.08, height: 0.04)]
                for (i, label) in labels.enumerated() {
                    lines.append(ReadLine(label, x: 0.32, y: 0.10 + Double(i) * 0.06, width: 0.30, height: 0.05))
                }
                lines += [ReadLine("YEAR TEAM", x: 0.15, y: 0.62, width: 0.2, height: 0.03),
                          ReadLine("© 1975 TOPPS", x: 0.1, y: 0.9, width: 0.6, height: 0.03)]
                for label in ["BRAVES", "MICK TINGELHOF", "GERALD GOVAN"] {
                    let read = OnDeviceCardReader.interpret(front: SideOCRResult(lines: [ReadLine(label)]),
                        back: SideOCRResult(lines: lines), matcher: matcher)
                    if label == "GERALD GOVAN" {
                        #expect(read.isIdentifiable && read.confidence == .ocrOnly && read.player == label)
                    } else {
                        #expect(!read.isIdentifiable && read.player.isEmpty && read.identifyNote.contains("pair"))
                    }
                    #expect(read.evidence?.sure == false)
                }
            }
        }
    }

    @Test("A one-letter difference can name a different player, even with no cached checklist")
    func neighboringNames() {
        let collins = GuideSet(year: "1976", brand: "TOPPS", cards: [GuideCard(number: "363", player: "DAVE COLLINS")])
        let hollins = GuideSet(year: "1990", brand: "BOWMAN", cards: [GuideCard(number: "161", player: "DAVE HOLLINS")])
        let back = SideOCRResult(lines: [
            ReadLine("363", x: 0.05, y: 0.04, width: 0.12, height: 0.07),
            ReadLine("DAVE COLLINS", x: 0.2, y: 0.05, width: 0.46, height: 0.06),
            ReadLine("© 1976 TOPPS", x: 0.1, y: 0.9, width: 0.6, height: 0.03)
        ])
        for sets in [[collins, hollins], [collins], []] {
            let matcher = sets.isEmpty ? nil : GuideMatcher(guide: OfflineGuide(version: "neighbors", sets: sets))
            for name in ["DAVE COLLINS", "DAVE HOLLINS"] {
                let read = OnDeviceCardReader.interpret(front: SideOCRResult(lines: [ReadLine(name)]),
                    back: back, matcher: matcher)
                #expect(read.isIdentifiable == (name == "DAVE COLLINS"))
                #expect(read.evidence?.sure == (name == "DAVE COLLINS" && matcher != nil))
            }
        }
    }

    @Test("A likely player without a reliable number still needs the front name")
    func warnedLikelyPair() {
        let matcher = GuideMatcher(guide: Self.makeGuide())
        var back = Self.back("PETE ROSE", number: nil)
        back.lines.append(ReadLine("320", x: 0.50, y: 0.54, width: 0.06, height: 0.02))
        func read(_ label: String) -> DeviceCardReading {
            OnDeviceCardReader.interpret(front: SideOCRResult(lines: [ReadLine(label)]), back: back, matcher: matcher)
        }
        let wrong = read("REDS")
        #expect(!wrong.isIdentifiable && wrong.player.isEmpty && wrong.cardNumber.isEmpty)
        #expect(wrong.evidence?.number == "" && wrong.evidence?.back == "PETE ROSE")
        #expect(wrong.suggestions.first?.card.number == "320" && wrong.identifyNote.contains("pair"))
        let right = read("PETE ROSE")
        #expect(right.isIdentifiable && right.confidence == .likely && right.player == "PETE ROSE")
        #expect(right.evidence?.sure == false && right.evidence?.number == "")
        #expect(right.evidence?.warning.isEmpty == false)
    }

    @Test("An unreadable supplied front is different from a single-sided back")
    @VisionActor
    func suppliedFrontRequiresSupport() async {
        let matcher = GuideMatcher(guide: Self.makeGuide())
        let back = Self.makeRenderedCardPNG(lines: ["#320", "PETE ROSE", "© 1975 TOPPS"], storedRotatedCW: 0)
        func read(_ lines: [String]?) async -> DeviceCardReading {
            let front = lines.map { Self.makeRenderedCardPNG(lines: $0, storedRotatedCW: 0) }
            return await OnDeviceCardReader.readCard(frontData: front, backData: back, matcher: matcher,
                visionEngine: nil, cards: [], ownedSets: [], deviceName: "Offline")
        }
        let single = await read(nil)
        #expect(single.isIdentifiable && single.player == "PETE ROSE")
        for lines in [[], ["REDS"], ["UNLISTED PLAYER"]] {
            let result = await read(lines)
            #expect(!result.isIdentifiable && result.evidence?.sure == false)
            #expect(result.suggestions.first?.card.number == "320" && result.identifyNote.contains("pair"))
        }
        let paired = await read(["PETE ROSE"])
        #expect(paired.isIdentifiable && paired.player == "PETE ROSE" && paired.evidence?.warning == "")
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

    @Test("A repeated player heading beats draft picks, team names and another sport's checklist")
    func numberedPlayerHeading() {
        let otherSport = GuideMatcher(guide: OfflineGuide(version: "football-control", sets: [
            GuideSet(year: "1976", brand: "Topps", cards: [
                GuideCard(number: "46", player: "DODGERS TEAM"),
                GuideCard(number: "392", player: "CHECKLIST 265-396"),
                GuideCard(number: "500", player: "ANOTHER PLAYER")
            ])
        ]))
        let cases = [
            ("FRAN TARKENTON", "QUARTERBACK", "MINNESOTA VIKINGS", "500", "•OB", "Vikings #3-1961"),
            ("NEIL CLABO", "PUNTER", "MINNESOTA VIKINGS", "46", " • P", "Vikings #10-1975"),
            ("LLOYD MUMPHORD", "CORNERBACK", "BALTIMORE COLTS", "392", " - CB", "Dolphins #16-1969"),
            ("MIKE BARNES", "DEFENSIVE TACKLE", "BALTIMORE COLTS", "53", " • DT", "Colts #2-1973"),
            ("HOWARD STEVENS", "RUNNING BACK", "BALTIMORE COLTS", "288", " RB", "Saints #16-1973")
        ]
        for (player, position, team, number, suffix, draft) in cases {
            let front = SideOCRResult(lines: [ReadLine(position), ReadLine(player)], rotationDegreesCW: 180)
            let back = SideOCRResult(lines: [
                ReadLine(number, x: 0.06, y: 0.07, width: 0.06, height: 0.05), ReadLine(team),
                ReadLine(player + suffix, x: 0.2, y: 0.14, width: 0.35, height: 0.06),
                ReadLine("Drafted: " + draft), ReadLine("One of the finest young players"), ReadLine("© 1976, TOPPS")
            ], rotationDegreesCW: 90)
            for guide in [otherSport, nil] {
                let result = OnDeviceCardReader.interpret(front: front, back: back, matcher: guide)
                #expect(result.confidence == .ocrOnly && result.isIdentifiable)
                #expect(result.player == player && result.cardNumber == number)
                #expect(result.year == "1976" && result.brand == "TOPPS")
                #expect(result.team == team.split(separator: " ").last?.capitalized)
                #expect(result.evidence?.number == number && result.evidence?.front == player)
                #expect(result.evidence?.back == player && result.evidence?.sure == false)
                #expect(result.frontRotationCW == 180 && result.backRotationCW == 90)
                #expect(result.suggestions.isEmpty)
            }
        }
    }

    @Test("A sport and publisher need independent evidence when two guides share a number")
    func courtAndIce() {
        let matcher = GuideMatcher(guide: OfflineGuide(version: "sports", sets: [
            GuideSet(year: "1979", brand: "TOPPS", cards: [GuideCard(number: "18", player: "BASEBALL PLAYER")]),
            GuideSet(year: "1979", brand: "TOPPS HOCKEY", cards: [GuideCard(number: "18", player: "WAYNE GRETZKY")]),
            GuideSet(year: "1979", brand: "O-PEE-CHEE HOCKEY", cards: [GuideCard(number: "18", player: "WAYNE GRETZKY")]),
            GuideSet(year: "1981", brand: "TOPPS BASKETBALL", cards: [
                GuideCard(number: "E67", player: "CHARLIE CRISS"), GuideCard(number: "W67", player: "ANOTHER PLAYER")
            ]),
            GuideSet(year: "1981", brand: "TOPPS HOCKEY", cards: [GuideCard(number: "E67", player: "DWIGHT FOSTER")])
        ]))
        func scan(_ year: String, _ maker: String, _ number: String, _ player: String, _ position: String) -> DeviceCardReading {
            let front = SideOCRResult(lines: [ReadLine(player)])
            let back = SideOCRResult(lines: [
                ReadLine(number, x: 0.06, y: 0.1, width: 0.07, height: 0.05),
                ReadLine("\(player) \(position)", x: 0.18, y: 0.13, width: 0.45, height: 0.05),
                ReadLine("HEIGHT 6-0"), ReadLine("© \(year) \(maker)")
            ])
            return OnDeviceCardReader.interpret(front: front, back: back, matcher: matcher)
        }
        for maker in ["TOPPS", "O-PEE-CHEE", "O PEE CHEE", "OPC"] {
            let reading = scan("1979", maker, "18", "WAYNE GRETZKY", "C")
            #expect(reading.confidence == .sure)
            #expect(reading.brand == (maker == "TOPPS" ? "TOPPS HOCKEY" : "O-PEE-CHEE HOCKEY"))
            #expect(reading.player == "WAYNE GRETZKY" && reading.cardNumber == "18")
        }
        #expect(scan("1979", "", "18", "WAYNE GRETZKY", "C").confidence != .sure)
        for number in ["E67", "67E", "E-67"] {
            let reading = scan("1981", "TOPPS", number, "CHARLIE CRISS", "PG")
            #expect(reading.confidence == .sure && reading.brand == "TOPPS BASKETBALL")
            #expect(reading.cardNumber == "E67" && reading.evidence?.number == "E67")
        }
        #expect(scan("1981", "TOPPS", "E67", "DWIGHT FOSTER", "RW").brand == "TOPPS HOCKEY")
        #expect(scan("1981", "TOPPS", "W67", "CHARLIE CRISS", "PG").confidence != .sure)
        #expect(scan("1981", "TOPPS", "67", "CHARLIE CRISS", "PG").confidence != .sure)
        #expect(GuideMatcher.loneNumber("MW-110") == "m110")
        #expect(GuideMatcher.loneNumber("M111") == nil)
        #expect(GuideMatcher.loneNumber("12W") == nil)
        #expect(!GuideMatcher.isPersonName(["LOS", "ANGELES", "KINGS"]))
        #expect(!GuideMatcher.isPersonName(["NEW", "JERSEY", "NETS"]))
        #expect(GuideMatcher.isPersonName(["BERNARD", "KING"]))
    }

    @Test("Multiword publishers distinguish 1990s guides without treating league or player words as imprints")
    func multiwordPublishers() {
        let labels = ["UPPER DECK HOCKEY", "PRO SET FOOTBALL", "NBA HOOPS BASKETBALL", "STAR BASKETBALL",
                      "LEAF", "SCORE HOCKEY"]
        let matcher = GuideMatcher(guide: OfflineGuide(version: "publishers", sets: labels.map { label in
            GuideSet(year: "1991", brand: label, cards: [GuideCard(number: "10", player: "SAME PLAYER")])
        }))
        for (imprint, label) in [("UPPER DECK", labels[0]), ("PRO SET", labels[1]), ("NBA HOOPS", labels[2]),
                                 ("HOOPS", labels[2]), ("STAR COMPANY", labels[3]), ("SCORE", labels[5])] {
            let text = "© 1991 " + imprint
            let parsed = OnDeviceVisionEngine.parseCardText(lines: [text])
            #expect(GuideMatcher.hasImprint(parsed.brand, in: GuideMatcher.words(text)))
            let candidate = matcher.sportPlayer(year: "1991", maker: parsed.brand, number: "10", player: "SAME PLAYER")
            #expect(candidate?.brand == label)
            let result = matcher.match(sides: [[ReadLine("SAME PLAYER")], [
                ReadLine("#10"), ReadLine("SAME PLAYER"), ReadLine("HEIGHT 6-0"), ReadLine(text)
            ]])
            #expect(result.candidates.first?.brand == label)
            #expect(result.candidates.first?.evidence.maker == .agrees)
        }
        for line in ["NBA", "PRO", "UPPER", "ALL-STAR", "RYAN LEAF", "FINAL SCORE"] {
            let result = matcher.match(sides: [[ReadLine("SAME PLAYER"), ReadLine(line)]])
            #expect(result.candidates.first?.evidence.maker == .unknown)
            #expect(result.readMaker.isEmpty)
        }
    }

    @Test("Compound imprints distinguish the nineties sets without borrowing words from game captions")
    func ninetiesPublishers() {
        let brands = ["PRO LINE", "ACTION PACKED", "COLLECTOR'S CHOICE", "COLLECTOR'S EDGE", "SPX FINITE",
                      "UD CHOICE", "SKYBOX IMPACT", "WILD CARD", "PLAYOFF", "PACIFIC", "STUDIO", "FLAIR",
                      "SCORE TRADED", "BOWMAN'S BEST", "TOPPS USFL", "BE A PLAYER",
                      "O-PEE-CHEE PREMIER", "KELLOGG'S"]
        let matcher = GuideMatcher(guide: OfflineGuide(version: "logos", sets: brands.map {
            GuideSet(year: "1997", brand: $0 + " FOOTBALL", cards: [GuideCard(number: "12", player: "TEST PLAYER")])
        }))
        for brand in brands {
            let line = "© 1997 " + brand
            #expect(OnDeviceVisionEngine.parseCardText(lines: [line]).brand == brand)
            #expect(GuideMatcher.hasImprint(brand, in: GuideMatcher.words(line)))
            let match = matcher.match(sides: [[ReadLine("TEST PLAYER")], [
                ReadLine("#12"), ReadLine("TEST PLAYER"), ReadLine("HEIGHT 6-0"), ReadLine(line),
            ]])
            #expect(match.answer.first?.brand == brand + " FOOTBALL")
            #expect(match.confidence == .sure, "Imprint \(brand), read as \(match.readMaker)")
        }
        #expect(OnDeviceVisionEngine.parseCardText(lines: ["OPC PREMIER"]).brand == "O-PEE-CHEE PREMIER")
        #expect(OnDeviceVisionEngine.parseCardText(lines: ["SCORE ROOKIE & TRADED"]).brand == "SCORE TRADED")
        #expect(OnDeviceVisionEngine.parseCardText(lines: ["#R23", "© 1996 BOWMAN’S BEST"]).cardNumber == "R23")
        for caption in ["PRO", "COLLECTOR'S", "WILD CARD GAME", "PACIFIC DIVISION", "PLAYOFF HIGHLIGHTS",
                        "THEY WERE PLAYOFF CONTENDERS", "HE WOULD BE A PLAYER TO WATCH"] {
            let result = matcher.match(sides: [[ReadLine("TEST PLAYER"), ReadLine(caption)]])
            #expect(result.readMaker.isEmpty)
            #expect(OnDeviceVisionEngine.parseCardText(lines: [caption]).brand.isEmpty)
        }
    }

    @Test("Playoff alone leaves a shared Contenders number for review")
    func playoffContenders() {
        let matcher = GuideMatcher(guide: OfflineGuide(version: "series", sets: ["PLAYOFF", "PLAYOFF CONTENDERS"].map {
            GuideSet(year: "1997", brand: $0 + " FOOTBALL", cards: [GuideCard(number: "12", player: "TEST PLAYER")])
        }))
        for logo in ["PLAYOFF", "PLAYOFF CONTENDERS"] {
            let imprint = "© 1997 " + logo
            #expect(OnDeviceVisionEngine.parseCardText(lines: [imprint]).brand == logo)
            let read = matcher.match(sides: [[ReadLine("TEST PLAYER")], [
                ReadLine("#12"), ReadLine("TEST PLAYER"), ReadLine("HEIGHT 6-0"), ReadLine(imprint),
            ]])
            #expect(read.answer.first?.brand == logo + " FOOTBALL")
            #expect(read.needsSeriesReview == (logo == "PLAYOFF"))
            #expect(read.confidence == (logo == "PLAYOFF" ? .unsure : .sure))
        }
    }

    @Test("A late nineties copyright distinguishes the same player and number in multiple years")
    func lateNinetiesYears() {
        let matcher = GuideMatcher(guide: OfflineGuide(version: "late", sets: ["1987", "1996", "1997", "1998", "1999"].map {
            GuideSet(year: $0, brand: "TOPPS", cards: [GuideCard(number: "1", player: "ROGER CLEMENS")])
        }))
        for year in 1996 ... 1999 {
            let match = matcher.match(sides: [[ReadLine("ROGER CLEMENS")], [
                ReadLine("#1"), ReadLine("ROGER CLEMENS"), ReadLine("HEIGHT 6-4"), ReadLine("© \(year) TOPPS"),
            ]])
            #expect(match.confidence == .sure)
            #expect(match.readYear == String(year))
            #expect(match.answer.first?.year == String(year))
            #expect(match.answer.first?.evidence.year == .printed)
        }
        for season in ["1999–00", "1999-2000", "1999 / 2000", "1999–2000"] {
            let line = "© \(season) UPPER DECK"
            #expect(GuideMatcher.years(in: line) == [1999])
            #expect(OnDeviceVisionEngine.parseCardText(lines: [line]).year == "1999")
        }
        #expect(GuideMatcher.years(in: "1998, 1999") == [1998, 1999])
        #expect(GuideMatcher.years(in: "19990 61996 1949 2031") == [])
    }

    @Test("Rank the matching player at a shared number and preserve the digits that were actually read")
    func sharedPrintedNumber() {
        let set = GuideSet(year: "1996", brand: "TOPPS FINEST BASKETBALL", cards: [
            GuideCard(number: "44", player: "PATRICK EWING"),
            GuideCard(number: "136A", player: "JEFF HORNACEK"),
            GuideCard(number: "136B", player: "CHRISTIAN LAETTNER"),
            GuideCard(number: "136C", player: "PATRICK EWING"),
        ])
        let matcher = GuideMatcher(guide: OfflineGuide(version: "numbers", sets: [set]))
        let front = [ReadLine("PATRICK EWING"), ReadLine("TOPPS FINEST")]
        for title in ["PATRICK EWING", "PATRICK EWING • C"] {
            let back = [
                ReadLine("#136", x: 0.06, y: 0.1, width: 0.09, height: 0.06),
                ReadLine(title, x: 0.18, y: 0.1, width: 0.5, height: 0.05),
                ReadLine("HEIGHT 7-0"), ReadLine("© 1996 TOPPS"),
            ]
            let match = matcher.match(sides: [front, back])
            #expect(match.answer.first?.card.number == "136C")
            #expect(match.answer.first?.evidence.number == .shared("136"))
            #expect(match.confidence == .unsure && match.readNumber == "136")
            let reading = OnDeviceCardReader.interpret(
                front: SideOCRResult(lines: front), back: SideOCRResult(lines: back), matcher: matcher
            )
            #expect(reading.confidence == .ocrOnly && reading.cardNumber == "136")
            #expect(reading.evidence?.number == "136" && reading.evidence?.sure == false)
            #expect(reading.suggestions.first?.card.number == "136C")
            #expect(reading.identifyNote.contains("share #136"))
        }
        var regular = set
        regular.cards.append(GuideCard(number: "136", player: "ANOTHER PLAYER"))
        let other = GuideMatcher(guide: OfflineGuide(version: "regular", sets: [regular]))
        let match = other.match(sides: [front, [ReadLine("#136"), ReadLine("PATRICK EWING"), ReadLine("© 1996 TOPPS")]])
        #expect(!match.candidates.contains { $0.evidence.number == .shared("136") })
    }

    @Test("A shared name, maker and number require a series imprint to distinguish premium cards")
    func printedSeries() {
        let names = ["TOPPS BASKETBALL", "TOPPS CHROME BASKETBALL", "TOPPS FINEST BASKETBALL"]
        let matcher = GuideMatcher(guide: OfflineGuide(version: "series", sets: names.map {
            GuideSet(year: "1996", brand: $0, cards: [GuideCard(number: "138", player: "KOBE BRYANT")])
        }))
        let back = [ReadLine("#138"), ReadLine("KOBE BRYANT"), ReadLine("HEIGHT 6-6"), ReadLine("© 1996 TOPPS")]
        let front = [ReadLine("KOBE BRYANT")]
        let plain = matcher.match(sides: [front, back])
        #expect(plain.confidence == .unsure)
        #expect(plain.needsSeriesReview && plain.candidates.first?.brand == names[0])
        #expect(plain.note.contains("Topps Chrome") && plain.note.contains("Topps Finest"))
        let reading = OnDeviceCardReader.interpret(
            front: SideOCRResult(lines: front), back: SideOCRResult(lines: back), matcher: matcher
        )
        #expect(!reading.isIdentifiable && reading.identifyNote == plain.note)
        #expect(reading.suggestions.count == 3 && reading.evidence?.sure == false)
        let narrowed = matcher.match(sides: [front, back], hints: GuideHints(lookingThrough: "1996|toppschromebasketball"))
        #expect(narrowed.needsSeriesReview && narrowed.confidence == .unsure)
        #expect(matcher.sportPlayer(year: "1996", maker: "TOPPS", number: "138", player: "KOBE BRYANT") == nil)
        for (i, series) in [(1, "TOPPS CHROME"), (2, "TOPPS FINEST")] {
            for sides in [[front + [ReadLine(series)], back], [front, back + [ReadLine(series)]]] {
                let match = matcher.match(sides: sides)
                #expect(match.confidence == .sure)
                #expect(!match.needsSeriesReview)
                #expect(match.candidates.first?.brand == names[i])
                #expect(match.candidates.dropFirst().allSatisfy { $0.evidence.maker == .conflict })
            }
            let parsed = OnDeviceVisionEngine.parseCardText(lines: ["© 1996 TOPPS", series])
            #expect(parsed.brand == series)
            #expect(GuideMatcher.hasImprint(series, in: GuideMatcher.words("© 1996 " + series)))
            #expect(!GuideMatcher.hasImprint(series, in: GuideMatcher.words("© 1996 TOPPS")))
            let match = matcher.sportPlayer(year: "1996", maker: series, number: "138", player: "KOBE BRYANT")
            #expect(match?.brand == names[i])
        }
        let conflict = matcher.match(sides: [front + [ReadLine("BOWMAN CHROME")], back])
        #expect(conflict.confidence == .unsure)
        #expect(conflict.candidates.allSatisfy { $0.evidence.maker == .conflict })
        let twoSeries = matcher.match(sides: [front + [ReadLine("TOPPS CHROME")], back + [ReadLine("TOPPS FINEST")]])
        #expect(twoSeries.confidence == .unsure)
        #expect(twoSeries.candidates.allSatisfy { $0.evidence.maker == .conflict })
    }

    @Test("A numbered basketball heading can follow a cartoon above a short statistics table")
    func allStarReading() {
        let matcher = GuideMatcher(guide: OfflineGuide(version: "all-stars", sets: [
            GuideSet(year: "1972", brand: "TOPPS BASKETBALL", cards: [GuideCard(number: "195", player: "JULIUS ERVING")]),
            GuideSet(year: "1973", brand: "TOPPS BASKETBALL", cards: [GuideCard(number: "240", player: "JULIUS ERVING")])
        ]))
        let front = SideOCRResult(lines: [ReadLine("ABA All-Stars"), ReadLine("1972-1973 / SECOND TEAM"),
                                          ReadLine("Julius Erving"), ReadLine("Forward")])
        let back = SideOCRResult(lines: [
            ReadLine("They"), ReadLine("call him"), ReadLine("Dr. J."),
            ReadLine("240", x: 0.05, y: 0.28, width: 0.08, height: 0.04),
            ReadLine("JULIUS ERVING • Fwd", x: 0.18, y: 0.28, width: 0.72, height: 0.05),
            ReadLine("Drafted: Virginia FA--1971"), ReadLine("CAREER PRO STATISTICS")
        ])
        let r = OnDeviceCardReader.interpret(front: front, back: back, matcher: matcher)
        #expect(r.confidence == .sure && r.brand == "TOPPS BASKETBALL")
        #expect(r.year == "1973" && r.cardNumber == "240" && r.player == "JULIUS ERVING")
        #expect(r.evidence?.front == r.player && r.evidence?.back == r.player && r.evidence?.number == "240")
    }

    @Test("A football player and printed number outweigh a club heading and other sports")
    func footballSetReading() {
        let football = GuideSet(year: "1976", brand: "TOPPS FOOTBALL", cards: [
            GuideCard(number: "53", player: "MIKE BARNES"), GuideCard(number: "303", player: "DICK HIMES"),
            GuideCard(number: "441", player: "MICK TINGELHOFF"), GuideCard(number: "500", player: "FRAN TARKENTON")
        ])
        let baseball = GuideSet(year: "1976", brand: "TOPPS", cards: [
            GuideCard(number: "303", player: "OTHER PLAYER"), GuideCard(number: "500", player: "REGGIE JACKSON")
        ])
        let teams = GuideSet(year: "1980", brand: "TOPPS FOOTBALL", cards: [
            GuideCard(number: "303", player: "GREEN BAY PACKERS"), GuideCard(number: "101", player: "BALTIMORE COLTS"),
            GuideCard(number: "110", player: "MINNESOTA VIKINGS")
        ])
        let matcher = GuideMatcher(guide: OfflineGuide(version: "football", sets: [baseball, football, teams]))
        func scan(_ name: String, _ number: String, _ club: String, _ line: String) -> DeviceCardReading {
            let front = SideOCRResult(lines: [ReadLine("TACKLE"), ReadLine(name)])
            let back = SideOCRResult(lines: [
                ReadLine(number, x: 0.06, y: 0.1, width: 0.05, height: 0.05),
                ReadLine(club, x: 0.21, y: 0.09, width: 0.32, height: 0.04),
                ReadLine(line, x: 0.18, y: 0.15, width: 0.32, height: 0.05),
                ReadLine("Height: 6'4 Weight: 255"), ReadLine("Drafted: #3-1968"), ReadLine("O 1976, TOPPS")
            ])
            return OnDeviceCardReader.interpret(front: front, back: back, matcher: matcher)
        }
        for (number, name, club, position) in [
            ("303", "DICK HIMES", "GREEN BAY PACKERS", "T"),
            ("441", "MICK TINGELHOFF", "MINNESOTA VIKINGS", "C"),
            ("500", "FRAN TARKENTON", "MINNESOTA VIKINGS", "QB")
        ] {
            let result = scan(name, number, club, "\(name) • \(position)")
            #expect(result.confidence == .sure && result.isIdentifiable)
            #expect(result.year == "1976" && result.brand == "TOPPS FOOTBALL")
            #expect(result.cardNumber == number && result.player == name)
            #expect(result.evidence?.front == name && result.evidence?.back == name)
            #expect(result.evidence?.number == number && result.evidence?.warning == "")
        }
        let short = scan("MIKE BARNES", "5", "BALTIMORE COLTS", "MIKE BARNES - DT")
        #expect(short.confidence == .ocrOnly && short.cardNumber == "5")
        #expect(short.evidence?.sure == false)
        let conflict = scan("DICK HIMES", "500", "MINNESOTA VIKINGS", "FRAN TARKENTON • QB")
        #expect(!conflict.isIdentifiable && conflict.identifyNote.contains("pair"))

        let tie = GuideSet(year: "1976", brand: "TOPPS", cards: [GuideCard(number: "303", player: "DICK HIMES")])
        let ambiguous = GuideMatcher(guide: OfflineGuide(version: "tie", sets: [football, tie]))
        #expect(ambiguous.sportPlayer(year: "1976", maker: "TOPPS", number: "303", player: "DICK HIMES") == nil)
        #expect(matcher.sportPlayer(year: "1976", maker: "TOPPS", number: "303", player: "OTHER HIMES") == nil)
    }

    @Test("An unrelated numbered back outside the cached checklists needs pair review")
    func unrelatedPlayerHeading() {
        let front = SideOCRResult(lines: [ReadLine("QUARTERBACK"), ReadLine("BERT JONES")])
        let back = SideOCRResult(lines: [ReadLine("500"), ReadLine("MINNESOTA VIKINGS"),
            ReadLine("FRAN TARKENTON • QB"), ReadLine("Drafted: Vikings #3-1961"), ReadLine("© 1976, TOPPS")])
        let result = OnDeviceCardReader.interpret(front: front, back: back, matcher: nil)
        #expect(!result.isIdentifiable && result.confidence == .unreadable)
        #expect(result.evidence?.front == "BERT JONES" && result.evidence?.back == "FRAN TARKENTON")
        #expect(result.identifyNote.contains("pair"))
    }

    @Test("Small labels need consistent readings and may never shorten a printed number")
    func smallPrintAgreement() {
        let front = SideOCRResult(lines: [ReadLine("1975 AFC"), ReadLine("DEFENSIVE END"), ReadLine("JOHN DUTTON")])
        func scan(_ number: String, _ details: [String], _ imprints: [String]) -> DeviceCardReading {
            let back = SideOCRResult(lines: [
                ReadLine(number, x: 0.06, y: 0.07, width: 0.04, height: 0.05),
                ReadLine("BALTIMORE COLTS"), ReadLine("JOHN DUTTON-DE"),
                ReadLine("Drafted: Colts #1-1974"),
                ReadLine("© 1978, TOPPS", x: 0.76, y: 0.81, width: 0.16, height: 0.04)
            ])
            var reading = OnDeviceCardReader.interpret(front: front, back: back, matcher: nil)
            OnDeviceCardReader.checkSmallPrint(&reading, front: front, back: back) { isFront, region, scale, gray in
                #expect(!isFront)
                if region.minY > 0.5 {
                    #expect(gray)
                    return [imprints[scale == 3 ? 0 : 1]]
                }
                #expect(!gray && number.count < 3)
                return [details[scale == 1 ? 0 : 1]]
            }
            return reading
        }
        let imprints = ["© 1976, TOPPS", "* © 1976. TOPPS"]
        let fixed = scan("13", ["130", "130"], imprints)
        #expect(fixed.year == "1976" && fixed.cardNumber == "130" && fixed.evidence?.number == "130")
        #expect(fixed.confidence == .ocrOnly && fixed.evidence?.sure == false)
        let disputed = scan("13", ["130", "139"], ["© 1976, TOPPS", "1978 TOPPS"])
        #expect(disputed.year == "1978" && disputed.cardNumber == "13")
        #expect(scan("13", ["93", "93"], imprints).cardNumber == "13")
        #expect(scan("13", ["1", "1"], imprints).cardNumber == "13")
        #expect(scan("130", [], ["© 1976, FLEER", "© 1976, FLEER"]).year == "1978")
        #expect(scan("130", [], ["", ""]).cardNumber == "130")
    }

    @Test("A close spelling still needs independent support to save both faces as a match")
    func closeSpellingNeedsConfirmation() {
        let front = SideOCRResult(lines: [
            ReadLine("CENTER"), ReadLine("MICK TINGELHOF", x: 0.52, y: 0.93, width: 0.4, height: 0.045)
        ])
        let back = SideOCRResult(lines: [ReadLine("441"), ReadLine("MINNESOTA VIKINGS"),
                                        ReadLine("MICK TINGELHOFF • C"), ReadLine("© 1976, TOPPS")])
        for text in ["MICK TINGELHOFF", "MICK TINGELHOF", ""] {
            var reading = OnDeviceCardReader.interpret(front: front, back: back, matcher: nil)
            OnDeviceCardReader.checkSmallPrint(&reading, front: front, back: back) { isFront, _, _, _ in
                #expect(isFront)
                return [text]
            }
            #expect(reading.isIdentifiable == (text == "MICK TINGELHOFF"))
            #expect((reading.evidence?.front == reading.evidence?.back) == reading.isIdentifiable)
        }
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


    @Test("A sport printed beside the publisher can distinguish a name also listed in the base set")
    func sportLogo() {
        let guide = GuideMatcher(guide: OfflineGuide(version: "sports", sets: [
            GuideSet(year: "1982", brand: "TOPPS", cards: [
                GuideCard(number: "167", player: "ERA LEADERS: NOLAN RYAN / STEVE MCCATTY | MARK GASTINEAU")
            ]),
            GuideSet(year: "1982", brand: "TOPPS FOOTBALL", cards: [
                GuideCard(number: "167", player: "MARK GASTINEAU")
            ])
        ]))
        func read(_ face: String, _ reverse: String, _ lists: GuideMatcher?) -> DeviceCardReading {
            let front = SideOCRResult(lines: [ReadLine("MARK GASTINEAU"), ReadLine(face)])
            let back = SideOCRResult(lines: [ReadLine("#167"), ReadLine("MARK GASTINEAU"),
                ReadLine("HEIGHT 6-6"), ReadLine("© 1982 TOPPS"), ReadLine(reverse)])
            return OnDeviceCardReader.interpret(front: front, back: back, matcher: lists)
        }
        for lists in [guide, nil] {
            for (face, reverse) in [("TOPPS FOOTBALL", ""), ("", "TOPPS FOOTBALL")] {
                let reading = read(face, reverse, lists)
                #expect(reading.isIdentifiable && reading.brand == "TOPPS FOOTBALL")
                #expect(reading.player == "MARK GASTINEAU" && reading.cardNumber == "167")
            }
            #expect(!read("TOPPS FOOTBALL", "TOPPS HOCKEY", lists).isIdentifiable)
        }
        #expect(!read("", "", guide).isIdentifiable)
        #expect(!read("JETS", "NFL", guide).isIdentifiable)
        #expect(read("Played Topps football as a child", "", nil).brand == "TOPPS")
        let variants = GuideMatcher(guide: OfflineGuide(version: "series", sets: [
            "TOPPS FOOTBALL", "TOPPS CHROME FOOTBALL"
        ].map { GuideSet(year: "1982", brand: $0, cards: [GuideCard(number: "167", player: "MARK GASTINEAU")]) }))
        #expect(!read("TOPPS FOOTBALL", "", variants).isIdentifiable)
    }

    @Test("Separate adjacent copyrights and hold conflicting publisher dates")
    func adjacentCopyrights() {
        let lists = GuideMatcher(guide: OfflineGuide(version: "years", sets: ["1976", "1981"].map {
            GuideSet(year: $0, brand: "TOPPS FOOTBALL", cards: [GuideCard(number: "525", player: "BERT JONES")])
        }))
        let front = SideOCRResult(lines: [ReadLine("QUARTERBACK"), ReadLine("BERT JONES")])
        for guide in [lists, nil] {
            func check(_ labels: [String]) -> DeviceCardReading {
                let back = SideOCRResult(lines: [ReadLine("525"), ReadLine("BERT JONES • QB"),
                    ReadLine("Height: 6-3"), ReadLine("Drafted 1973")] + labels.map { ReadLine($0) })
                return OnDeviceCardReader.interpret(front: front, back: back, matcher: guide)
            }
            for lines in [["© 1976 TOPPS • © 1981 NFL logos"], ["© 1981 NFL logos / © 1976 TOPPS"],
                          ["© 1976 TOPPS", "© 1976 TOPPS"]] {
                let result = check(lines)
                #expect(result.isIdentifiable && result.year == "1976")
            }
            for lines in [["© 1981 TOPPS", "© 1976 TOPPS"], ["© 1976 TOPPS", "© 1981 TOPPS"],
                          ["© 1976 TOPPS © 1981 TOPPS"], ["© 1976 TOPPS REPRINT 1981"],
                          ["O 1976 TOPPS", "© 1981 TOPPS"], ["Q 1976 TOPPS", "© 1981 TOPPS"]] {
                let result = check(lines)
                #expect(!result.isIdentifiable && result.year.isEmpty && result.evidence?.sure == false)
                #expect(result.player == "BERT JONES" && result.cardNumber == "525")
            }
        }
    }

    @Test("Prefer a publisher's date to a league copyright for a repeated player and number")
    func repeatedNumberCopyright() {
        let cards = [GuideCard(number: "525", player: "BERT JONES")]
        let lists = GuideMatcher(guide: OfflineGuide(version: "years", sets: ["1976", "1981"].map {
            GuideSet(year: $0, brand: "TOPPS FOOTBALL", cards: cards)
        }))
        let front = SideOCRResult(lines: [ReadLine("QUARTERBACK"), ReadLine("BERT JONES")])
        for stamp in ["O 1976, TOPPS", "* * Q 1976, TOPPS", "© 1976 TOPPS CHEWING GUM, INC."] {
            for copyright in ["© 1971 League logos", "© 1981 League logos"] {
                for labels in [[copyright, stamp], [stamp, copyright]] {
                    let back = SideOCRResult(lines: [ReadLine("525"), ReadLine("BERT JONES • QB"),
                        ReadLine("Height: 6-3"), ReadLine("Drafted: Colts #1-1973")] + labels.map { ReadLine($0) })
                    for matcher in [lists, nil] {
                        let r = OnDeviceCardReader.interpret(front: front, back: back, matcher: matcher)
                        #expect(r.isIdentifiable && r.year == "1976" && r.cardNumber == "525")
                        #expect(r.player == "BERT JONES" && r.evidence?.back == "BERT JONES")
                    }
                }
            }
        }
    }

    @Test("An unlisted player needs a publication date independent of the biography and statistics")
    func undatedBiography() {
        let front = SideOCRResult(lines: [ReadLine("BILL BUTLER")])
        let lines = [ReadLine("681"), ReadLine("BILL BUTLER"), ReadLine("PITCHER"),
                     ReadLine("Named to TOPPS"), ReadLine("1969 All-Stars"), ReadLine("1970"), ReadLine("LIFE")]
        for label in ["", "© 1970 League logos", "Since 1970 he was with the Royals"] {
            let r = OnDeviceCardReader.interpret(front: front, back: .init(lines: lines + [ReadLine(label)]), matcher: nil)
            #expect(!r.isIdentifiable && r.year.isEmpty)
            #expect(r.player == "BILL BUTLER" && r.cardNumber == "681" && r.evidence?.number == "681")
            #expect(r.evidence?.sure == false && r.identifyNote.contains("year"))
        }
        let back = SideOCRResult(lines: lines + [ReadLine("1971 TOPPS")])
        #expect(OnDeviceCardReader.interpret(front: front, back: back, matcher: nil).isIdentifiable)
    }

    @Test("Use an independent plain or stacked heading above the statistics on an uncached card")
    func actualHeader() {
        let columns = ["Year", "Club", "1973", "1974", "Memphis", "San Antonio", "New Orleans"].map {
            ReadLine($0, x: 0.1, y: 0.7, width: 0.15, height: 0.025)
        }
        for name in ["GERALD GOVAN", "MIKE MARSHALL"] {
            let front = SideOCRResult(lines: [ReadLine(name)])
            let expected = name == "GERALD GOVAN" ? ["GERALD", "GOVAN"] : [name]
            for labels in [expected, ["DAVE", "HOLLINS"], ["DAVE COLLINS"]] {
                let title = labels.enumerated().map { index, text in
                    ReadLine(text, x: 0.3, y: 0.1 + Double(index) * 0.06, width: 0.36, height: 0.05)
                }
                let back = SideOCRResult(lines: [ReadLine("#276")] + columns + title + [
                    ReadLine("© 1970 Association © 1971 Club logos", x: 0.07, y: 0.88, width: 0.7, height: 0.02),
                    ReadLine("©1975 TOPPS", x: 0.1, y: 0.94, width: 0.7, height: 0.02)])
                let r = OnDeviceCardReader.interpret(front: front, back: back, matcher: nil)
                if labels == expected {
                    #expect(r.isIdentifiable && r.year == "1975" && r.player == name)
                    #expect(r.evidence?.front == name && r.evidence?.back == name && r.evidence?.sure == false)
                } else {
                    #expect(!r.isIdentifiable && r.identifyNote.contains("pair"))
                }
            }
        }
    }

    @Test("On an uncached card a series logo on either face outweighs the publisher alone")
    func uncachedSeries() {
        let matcher = GuideMatcher(guide: OfflineGuide(version: "series", sets: ["TOPPS", "TOPPS CHROME"].map {
            GuideSet(year: "1996", brand: $0 + " BASKETBALL", cards: [GuideCard(number: "138", player: "KOBE BRYANT")])
        }))
        for lists in [matcher, nil] {
            for suffix in ["", " • G"] {
                func read(_ front: String, _ back: String) -> DeviceCardReading {
                    OnDeviceCardReader.interpret(front: .init(lines: [ReadLine("KOBE BRYANT"), ReadLine(front)]),
                        back: .init(lines: [ReadLine("#138"), ReadLine("KOBE BRYANT" + suffix),
                            ReadLine("Height: 6-6"), ReadLine("© 1996 TOPPS"), ReadLine(back)]), matcher: lists)
                }
                for r in [read("TOPPS CHROME", ""), read("", "TOPPS CHROME")] {
                    #expect(r.isIdentifiable && r.brand.hasPrefix("TOPPS CHROME"))
                    #expect(r.year == "1996" && r.player == "KOBE BRYANT" && r.cardNumber == "138")
                }
                for r in [read("TOPPS CHROME", "TOPPS FINEST"), read("BOWMAN CHROME", "")] {
                    #expect(!r.isIdentifiable && r.evidence?.sure == false)
                    #expect(r.identifyNote.contains("series"))
                }
            }
        }
    }
    @Test("An imprint must be read consistently on two crops before retrying an exact numbered heading")
    func damagedDate() {
        let sets = [("1976", "130"), ("1978", "280")].map {
            GuideSet(year: $0.0, brand: "TOPPS FOOTBALL", cards: [GuideCard(number: $0.1, player: "JOHN DUTTON")])
        }
        let matcher = GuideMatcher(guide: OfflineGuide(version: "years", sets: sets))
        for lists in [matcher, nil] {
            let season = lists == nil ? [] : [ReadLine("1975 AFC")]
            let front = SideOCRResult(lines: season + [ReadLine("DEFENSIVE END"), ReadLine("JOHN DUTTON")])
            let date = lists == nil ? "1876" : "1978"
            let back = SideOCRResult(lines: [
                ReadLine("130", x: 0.04, y: 0.06, width: 0.07, height: 0.06),
                ReadLine("BALTIMORE COLTS"), ReadLine("JOHN DUTTON-DE"), ReadLine("In the game since 1970"),
                ReadLine("© \(date), TOPPS", x: 0.76, y: 0.8, width: 0.16, height: 0.04)
            ])
            let r = OnDeviceCardReader.interpret(front: front, back: back, matcher: lists)
            #expect(!r.isIdentifiable)
            let good = "© 1976 TOPPS"
            for other in ["© 1976 FLEER", "© 1978 TOPPS", "© 1976 League marks", "In 1976 he led the league", ""] {
                let disputed = OnDeviceCardReader.correctedDate(r, front: front, back: back) { _, scale in
                    [scale == 3 ? good : other]
                }
                #expect(disputed == nil)
            }
            let agreed = OnDeviceCardReader.correctedDate(r, front: front, back: back) { _, _ in [good] }
            #expect(agreed != nil)
            if let agreed {
                let retry = OnDeviceCardReader.interpret(front: front, back: agreed, matcher: lists)
                #expect(retry.year == "1976" && retry.cardNumber == "130" && retry.player == "JOHN DUTTON")
                #expect(retry.confidence == (lists == nil ? .ocrOnly : .sure))
            }
            var wrong = r
            wrong.evidence?.front = "ANOTHER PLAYER"
            #expect(OnDeviceCardReader.correctedDate(wrong, front: front, back: back) { _, _ in [good] } == nil)
        }
    }
    @Test("Printings listed at one number preserve the two independently read player names")
    func namesOnSharedChecklistRow() {
        let card = GuideCard(number: "514", player: "BILLY TRAVERS | BILL TRAVERS | JERRY AUGUSTINE")
        let set = GuideSet(year: "1981", brand: "FLEER", cards: [card])
        let matcher = GuideMatcher(guide: OfflineGuide(version: "players", sets: [set]))
        for a in card.names {
            let front = SideOCRResult(lines: [ReadLine(a)])
            for b in card.names + [""] {
                let back = SideOCRResult(lines: [
                    ReadLine("#514", x: 0.04, y: 0.07, width: 0.08, height: 0.05),
                    ReadLine(b, x: 0.2, y: 0.07, width: 0.45, height: 0.05),
                    ReadLine("HEIGHT 6-6"), ReadLine("© 1981 FLEER")
                ])
                let result = OnDeviceCardReader.interpret(front: front, back: back, matcher: matcher)
                #expect(result.evidence?.front == a && result.evidence?.back == b)
                if a == b {
                    #expect(result.confidence == .sure && result.player == a)
                    #expect(result.evidence?.sure == true && result.suggestions.first?.card.names.first == a)
                } else {
                    #expect(!result.isIdentifiable && result.evidence?.sure == false)
                    #expect(result.identifyNote.contains(b.isEmpty ? "printings" : "differ"))
                }
            }
        }
        #expect(matcher.guide.sets.first?.cards.first == card)
    }


    @Test("Touching corner digits require an exact candidate and two consistent crop readings")
    func splitCornerDigits() {
        let card = GuideCard(number: "59", player: "GENE MAUCH")
        let guide = GuideMatcher(guide: OfflineGuide(version: "split", sets: [
            GuideSet(year: "1971", brand: "TOPPS", cards: [card])
        ]))
        let front = SideOCRResult(lines: [ReadLine("GENE MAUCH")])
        let left = ReadLine("5", x: 0.05, y: 0.06, width: 0.02, height: 0.05)
        let right = ReadLine("9", x: 0.07, y: 0.06, width: 0.02, height: 0.05)
        let back = SideOCRResult(lines: [left, right, ReadLine("GENE MAUCH"), ReadLine("© 1971 TOPPS")])
        let exact = OnDeviceCardReader.interpret(front: front,
            back: .init(lines: [ReadLine("#59"), ReadLine("GENE MAUCH"), ReadLine("© 1971 TOPPS")]), matcher: guide)
        var draft = exact
        draft.confidence = .unreadable
        draft.cardNumber = ""
        draft.evidence?.number = ""
        draft.evidence?.sure = false
        #expect(OnDeviceCardReader.joinedNumber(draft, back: back) { _, _ in ["59"] }?.lines.first?.text == "59")
        for other in [["95"], ["5", "9"], [], ["59", "8"]] {
            #expect(OnDeviceCardReader.joinedNumber(draft, back: back) { _, scale in
                scale == 1 ? ["59"] : other
            } == nil)
        }
        var apart = back
        apart.lines[1].x = 0.14
        #expect(OnDeviceCardReader.joinedNumber(draft, back: apart) { _, _ in ["59"] } == nil)
        var stacked = back
        stacked.lines[1].y = 0.12
        #expect(OnDeviceCardReader.joinedNumber(draft, back: stacked) { _, _ in ["59"] } == nil)
        var unknown = draft
        unknown.suggestions = []
        #expect(OnDeviceCardReader.joinedNumber(unknown, back: back) { _, _ in ["59"] } == nil)
        draft.evidence?.back = "ANOTHER PLAYER"
        #expect(OnDeviceCardReader.joinedNumber(draft, back: back) { _, _ in ["59"] } == nil)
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
        let saved = try await api.submitDeviceRead("box01-0001", reading: reading, version: "first-pair")
        #expect(StubProtocol.recorded.payloads.first?["_version"] as? String == "first-pair")
        #expect(saved.cardCode == "1975-TOPPS-320-ROSE")
        #expect(StubProtocol.recorded.paths == ["/api/card/box01-0001/device_read"])
        #expect(StubProtocol.recorded.payloads.first?["front_rotation"] as? Int == 90)
        #expect(StubProtocol.recorded.payloads.first?["read_by"] as? String == "iPhone")

        // A modern server also answers 404 when a card disappeared during OCR.
        StubProtocol.recorded = Recorded()
        StubProtocol.recorded.return404ForDeviceRead = true
        do {
            _ = try await api.submitDeviceRead("box01-0001", reading: reading, version: "old-pair")
            Issue.record("Missing card was rotated or edited")
        } catch APIError.httpError(404, _) {}
        #expect(StubProtocol.recorded.paths == ["/api/card/box01-0001/device_read"])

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

#if os(macOS)
@Suite("Offline Mac pair reader")
struct LocalPairReadingTests {
    private func confirmed() -> DeviceCardReading {
        var reading = DeviceCardReading(confidence: .sure, year: "1975", brand: "Topps", cardNumber: "320",
                                       player: "PETE ROSE", readBy: "Mac", frontRotationCW: 90, backRotationCW: 180)
        reading.evidence = FaceEvidence(front: "Pete Rose", back: "PETE ROSE", number: "320", sure: true)
        return reading
    }

    @Test("Both names and the printed number corroborate an unambiguous staged read")
    func corroborated() throws {
        let result = try APIClient.localPairReading(confirmed(), identicalFaces: false)
        #expect(result.decision == "identify")
        let payload = try #require(result.payload)
        #expect(Set(payload.keys) == ["reading", "suggestions", "front_rotation", "back_rotation"])
        #expect(payload["front_rotation"] as? Int == 90)
        #expect(payload["back_rotation"] as? Int == 180)
        let fields = try #require(payload["reading"] as? [String: Any])
        #expect(fields["card_number"] as? String == "320")
        #expect(fields["read_by"] as? String == "Mac")
        let proof = try #require(fields["evidence"] as? [String: Any])
        #expect(proof["front"] as? String == "Pete Rose")
        #expect(proof["back"] as? String == "PETE ROSE")
        var numbered = confirmed()
        numbered.evidence?.back = ""
        #expect(try APIClient.localPairReading(numbered, identicalFaces: false).decision == "identify")
        numbered.evidence?.back = "NOLAN RYAN"
        #expect(try APIClient.localPairReading(numbered, identicalFaces: false).decision == "dispute")
    }

    @Test("A repeated numbered back is not independent front evidence. Blank duplicates remain unreadable.")
    func repeatedFace() throws {
        let repeated = try APIClient.localPairReading(confirmed(), identicalFaces: true)
        #expect(repeated.decision == "dispute")
        #expect(repeated.payload != nil)
        let blank = try APIClient.localPairReading(DeviceCardReading(), identicalFaces: true)
        #expect(blank.decision == "unreadable")
        #expect(blank.payload == nil)
    }

    @Test("Disagreements take precedence even if the reader withheld the identity")
    func crossed() throws {
        var conflict = confirmed()
        conflict.evidence?.number = "321"
        #expect(try APIClient.localPairReading(conflict, identicalFaces: false).decision == "dispute")
        conflict.confidence = .unreadable
        conflict.player = ""
        conflict.cardNumber = ""
        conflict.evidence?.front = "NOLAN RYAN"
        let reply = try APIClient.localPairReading(conflict, identicalFaces: false)
        #expect(reply.decision == "dispute")
        #expect(reply.payload != nil)
        conflict.evidence?.front = ""
        conflict.evidence?.warning = FaceEvidence.unconfirmedFront
        #expect(try APIClient.localPairReading(conflict, identicalFaces: false).decision == "dispute")
    }

    @Test("A warning, partial read, weak match, twin or one-sided evidence needs review")
    func review() throws {
        let edits: [(inout DeviceCardReading) -> Void] = [
            { $0.confidence = .likely }, { $0.confidence = .ocrOnly }, { $0.confidence = .unreadable },
            { $0.year = "" }, { $0.evidence = nil }, { $0.evidence?.sure = false },
            { $0.evidence?.number = "" }, { $0.evidence?.twin = true }, { $0.evidence?.warning = "Check the set" },
            { $0.identifyNote = "Check the year" }
        ]
        for edit in edits {
            var reading = confirmed()
            edit(&reading)
            let result = try APIClient.localPairReading(reading, identicalFaces: false)
            #expect(result.decision == "review")
            #expect(result.payload != nil)
        }
    }

    @Test("An empty read has no draft. Real suggestions retain the existing maximum of five.")
    func noRead() throws {
        var empty = DeviceCardReading(player: "unknown", identifyNote: "No text", frontRotationCW: 90)
        let unreadable = try APIClient.localPairReading(empty, identicalFaces: false)
        #expect(unreadable.decision == "unreadable")
        #expect(unreadable.payload == nil)
        empty.suggestions = (1...7).map {
            GuideCandidate(setId: "1975", year: "1975", brand: "Topps",
                           card: GuideCard(number: String($0), player: "PETE ROSE"),
                           evidence: GuideEvidence(), score: 1, sizeTwin: false)
        }
        let result = try APIClient.localPairReading(empty, identicalFaces: false)
        #expect(result.decision == "review")
        #expect((result.payload?["suggestions"] as? [[String: Any]])?.count == 5)
    }
}
#endif
