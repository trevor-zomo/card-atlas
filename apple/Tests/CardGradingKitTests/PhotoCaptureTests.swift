import CoreGraphics
import CoreVideo
import Foundation
import ImageIO
import Testing
import UniformTypeIdentifiers
@testable import CardGradingKit

@Suite("Framing and paired photos")
struct PhotoCaptureTests {
    private let size = CGSize(width: 900, height: 1200)
    private let points = [CGPoint(x: 0.12, y: 0.10), CGPoint(x: 0.88, y: 0.10),
                          CGPoint(x: 0.88, y: 0.90), CGPoint(x: 0.12, y: 0.90)]

    @Test("The shutter waits for three steady frames, releases on motion and resets on rotation")
    func lock() {
        var guide = CardFrameGuide()
        for hint in [CardFrameGuide.Hint.holdStill, .holdStill, .ready, .ready] {
            guide.observe(points, imageSize: size)
            #expect(guide.hint == hint)
        }
        let moved = points.map { CGPoint(x: $0.x - 0.065, y: $0.y) }
        guide.observe(moved, imageSize: size)
        #expect(guide.hint == .holdStill)
        guide.observe(moved, imageSize: size)
        guide.observe(moved, imageSize: CGSize(width: 1200, height: 900))
        #expect(guide.hint == .holdStill)
        guide.observe(nil, imageSize: size)
        #expect(guide.hint == .searching)
        #expect(guide.overlay(in: size, fill: false).isEmpty)
    }

    @Test("Clipping, small cards, tilt, invalid input and letterboxing")
    func guidance() throws {
        var guide = CardFrameGuide()
        var changed = points
        changed[1].x = 0.99
        guide.observe(changed, imageSize: size)
        #expect(guide.hint == .stepBack)
        changed[1].x = 0.65
        guide.observe(changed, imageSize: size)
        #expect(guide.hint == .level)
        changed[1].y = .nan
        guide.observe(changed, imageSize: size)
        #expect(guide.hint == .searching)
        guide.observe(points.map { CGPoint(x: $0.x / 3, y: $0.y / 3) }, imageSize: size)
        #expect(guide.hint == .moveCloser)
        guide.observe(points, imageSize: size)
        let viewport = CGSize(width: 300, height: 600)
        let fit = try #require(guide.overlay(in: viewport, fill: false).first)
        #expect(abs(fit.x - 36) < 0.001 && abs(fit.y - 140) < 0.001)
        let fill = try #require(guide.overlay(in: viewport, fill: true).first)
        #expect(abs(fill.x + 21) < 0.001 && abs(fill.y - 60) < 0.001)
    }

    @Test("Live glare reads the detected card on both camera luma ranges and BGRA")
    func glare() throws {
        for format in [kCVPixelFormatType_420YpCbCr8BiPlanarFullRange,
                       kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange, kCVPixelFormatType_32BGRA] {
            let bgra = format == kCVPixelFormatType_32BGRA
            let white: UInt8 = format == kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange ? 235 : 255
            var image: CVPixelBuffer?
            let status = CVPixelBufferCreate(nil, 400, 560, format, nil, &image)
            try #require(status == kCVReturnSuccess)
            let frame = try #require(image)
            func paint(x: Range<Int>, y: Range<Int>, value: UInt8) throws {
                let locked = CVPixelBufferLockBaseAddress(frame, [])
                try #require(locked == kCVReturnSuccess)
                defer { CVPixelBufferUnlockBaseAddress(frame, []) }
                let base = bgra ? CVPixelBufferGetBaseAddress(frame) : CVPixelBufferGetBaseAddressOfPlane(frame, 0)
                let stride = bgra ? CVPixelBufferGetBytesPerRow(frame) : CVPixelBufferGetBytesPerRowOfPlane(frame, 0)
                let address = try #require(base)
                let bytes = bgra ? 4 : 1
                for row in y {
                    memset(address + row * stride + x.lowerBound * bytes, Int32(value), x.count * bytes)
                }
            }
            try paint(x: 0..<400, y: 0..<560, value: 62)
            try paint(x: 2..<46, y: 90..<440, value: white)
            #expect(!LocalCaptureQuality.reflection(in: frame, corners: points))
            try paint(x: 164..<221, y: 111..<420, value: white)
            #expect(LocalCaptureQuality.reflection(in: frame, corners: points))
            // The reflection can touch small printed letters. Its solid core is still visible.
            try paint(x: 105..<164, y: 251..<254, value: white)
            try paint(x: 221..<295, y: 191..<194, value: white)
            #expect(LocalCaptureQuality.reflection(in: frame, corners: points))
            // Break the white patch into printed rows.
            for line in stride(from: 112, to: 420, by: 14) {
                try paint(x: 164..<221, y: line..<(line + 5), value: 60)
            }
            #expect(!LocalCaptureQuality.reflection(in: frame, corners: points))
            #expect(!LocalCaptureQuality.reflection(in: frame, corners: []))
        }
    }

    @Test("The back always belongs to the accepted front even after reordering or removing another pair")
    func acceptingFaces() {
        var draft = PhotoSelection()
        let id = UUID(), removed = UUID()
        let front = Data([1]), back = Data([2]), better = Data([3])
        let orphan = draft.accept(back, side: .back, id: id, new: true)
        #expect(!orphan)
        let first = draft.accept(better, side: .front, id: removed, new: true)
        #expect(first)
        let second = draft.accept(front, side: .front, id: id, new: true)
        #expect(second)
        let duplicate = draft.accept(better, side: .front, id: id, new: true)
        #expect(!duplicate)
        #expect(draft.missingBacks == 2 && !draft.hasBacks)
        draft.remove(removed)
        let late = draft.accept(back, side: .back, id: removed)
        #expect(!late)
        let paired = draft.accept(back, side: .back, id: id)
        #expect(paired)
        #expect(draft.missingBacks == 0 && draft.hasBacks)
        let replaced = draft.accept(better, side: .front, id: id)
        #expect(replaced)
        #expect(draft.cards.first?.front == better && draft.cards.first?.back == back)
        draft.swapFaces(id)
        #expect(draft.cards.first?.front == back && draft.cards.first?.back == better)
        draft.removeBack(id)
        #expect(draft.cards.first?.front == back && !draft.hasBacks && draft.missingBacks == 1)
    }

    @Test("A new pair never fills in the missing last back of an earlier document scan")
    func batch() {
        var draft = PhotoSelection()
        let pages = (0..<7).map { Data([UInt8($0)]) }
        draft.append(Array(pages.prefix(3)), frontsOnly: false)
        draft.append(Array(pages[3...4]), frontsOnly: false)
        draft.append(Array(pages.suffix(2)), frontsOnly: true)
        #expect(draft.cards.map(\.front) == [pages[0], pages[2], pages[3], pages[5], pages[6]])
        #expect(draft.cards.map(\.back) == [pages[1], nil, pages[4], nil, nil])
        #expect(draft.missingBacks == 3)
    }

    @Test("Any newly selected or replaced face clears the old handling choice")
    func handlingFollowsPhotos() throws {
        var selection = PhotoSelection()
        let back = Data([2]), card = UUID()
        #expect(selection.handling == nil)
        let first = selection.accept(Data([1]), side: .front, id: card, new: true)
        #expect(first)
        selection.handling = .loose
        let paired = selection.accept(back, side: .back, id: card)
        #expect(paired)
        #expect(selection.handling == nil)
        selection.handling = .protectedOrUnsure
        let replaced = selection.accept(Data([3]), side: .front, id: card)
        #expect(replaced)
        #expect(selection.handling == nil)
        selection.handling = .loose
        selection.swapFaces(card)
        #expect(selection.handling == nil)
        selection.handling = .loose
        selection.removeBack(card)
        #expect(selection.handling == nil)
        selection.handling = .loose
        selection.append([Data([4]), Data([5])], frontsOnly: false)
        #expect(selection.handling == nil && selection.pairs.count == 2)
        selection.handling = .loose
        selection.remove(card)
        #expect(selection.handling == nil)
        selection.handling = .protectedOrUnsure
        let removed = !selection.accept(back, side: .back, id: card)
        #expect(removed)
        #expect(selection.handling == .protectedOrUnsure)
    }

    @Test("An owned match has its own centering only while that saved evidence is usable")
    func savedMatchFromLooseCard() {
        var card = Card(cardId: "A")
        card.centeringLeftRight = "46/54"
        card.centeringTopBottom = "50/50"
        #expect(card.savedMatchCentering == nil)
        card.frontFile = "front.png"
        card.backFile = "back.png"
        #expect(card.savedMatchCentering == "46/54 · 50/50")
        card.protection = "manual"
        #expect(card.savedMatchCentering == nil)
        card.protection = ""
        card.measurementHold = "recheck"
        #expect(card.savedMatchCentering == nil)
        card.measurementHold = nil
        card.edgeReview = "front"
        #expect(card.savedMatchCentering == nil)
        card.edgeReview = ""
        card.cornersSeen = "4"
        card.backCornersSeen = "2"
        #expect(card.savedMatchCentering == nil)
        card.backCornersSeen = "4"
        card.centeringTopBottom = ""
        #expect(card.savedMatchCentering == "46/54")
        card.centeringLeftRight = "n/a"
        #expect(card.savedMatchCentering == nil)
    }

    @Test("A protected repair requires an exact declaration from the receiving card, even in a shift")
    func handlingFollowsMissingDestination() throws {
        func scan(_ id: String, _ mark: String = "") throws -> RepairScan {
            let body = """
            {"card_id":"\(id)","version":"\(id)1","manual":false,"front_name":"","back_name":"","number":"",
             "warning":"","place":1,"total":2,"front_rotation":0,"back_rotation":0\(mark)}
            """
            return try JSONDecoder().decode(RepairScan.self, from: Data(body.utf8))
        }
        let old = try scan("A"), loose = try scan("A", #","protected":false"#)
        let marked = try scan("A", #","protected":true"#), markedB = try scan("B", #","protected":true"#)
        let looseB = try scan("B", #","protected":false"#)
        let bytes = Data([9])
        for card in [old, loose, try scan("A", #","protected":null"#), marked] {
            let change = RepairRequest(card: card, side: .front, source: .replacement(bytes))
            #expect(!change.acceptsPhoto(nil))
            #expect(change.acceptsPhoto(.loose))
            #expect(change.acceptsPhoto(.protectedOrUnsure) == (card == marked))
        }
        #expect(throws: DecodingError.self) { try scan("A", #","protected":"true""#) }
        #expect(throws: DecodingError.self) { try scan("A", #","protected":1"#) }
        func shift(_ a: RepairScan, _ b: RepairScan, missing: String = "B", donor: String = "B") -> RepairRequest {
            func move(_ card: RepairScan, _ source: String) -> RepairSuggestion.Move {
                .init(sourceID: source, reason: "", year: "", brand: "", player: "", number: "", ungraded: "", target: card)
            }
            let plan = RepairSuggestion(title: "", key: "plan", reason: "", missingID: missing, displacedID: "A",
                                        moves: [move(a, donor), move(b, "")])
            return RepairRequest(card: a, side: .back, source: .suggested(plan, photo: bytes))
        }
        #expect(!shift(marked, looseB).acceptsPhoto(.protectedOrUnsure))
        let receiving = shift(loose, markedB)
        #expect(receiving.photoDestination == markedB && receiving.acceptsPhoto(.protectedOrUnsure))
        #expect(!receiving.acceptsPhoto(nil))
        for invalid in [shift(loose, markedB, missing: "A"), shift(loose, markedB, donor: ""),
                        shift(loose, markedB, donor: "C"), shift(loose, marked, missing: "A")] {
            #expect(invalid.photoDestination == nil)
            #expect(!invalid.acceptsPhoto(.loose) && !invalid.acceptsPhoto(.protectedOrUnsure))
        }
    }

    @Test("Shift confirmations follow the missing target, never a stale neighbor or focused card")
    func handlingFromRepairDetail() throws {
        func load(_ mark: String, targetID: String = "C", source: String = "B") throws -> RepairRequest {
            func row(_ id: String, _ mark: String) -> String {
                """
                {"card_id":"\(id)","version":"\(id)1","manual":false,"front_name":"","back_name":"","number":"",
                 "warning":"","place":2,"total":3,"front_rotation":0,"back_rotation":0\(mark)}
                """
            }
            let yes = #","protected":true"#, no = #","protected":false"#
            let a = row("A", no), b = row("B", yes), c = row("C", mark)
            let common = #""reason":"","year":"","brand":"","player":"","number":"","ungraded":"""#
            let body = """
            {"card":\(b),"neighbors":[\(a),\(row("C", yes))],"issues":[],"previous":"A","next":"C",
             "suggestion":{"title":"Realign 3 backs","reason":"","key":"v3","missing_id":"C","displaced_id":"A","moves":[
              {\(common),"target_id":"A","target":\(a),"source_id":"\(source)"},
              {\(common),"target_id":"B","target":\(b),"source_id":"C"},
              {\(common),"target_id":"\(targetID)","target":\(c),"source_id":""}]}}
            """
            let detail = try JSONDecoder().decode(RepairDetail.self, from: Data(body.utf8))
            let suggestion = try #require(detail.suggestion)
            #expect(detail.neighbors.last?.protectedCards == true)
            return RepairRequest(card: detail.card, side: .back, source: .suggested(suggestion, photo: Data([1])))
        }
        let yes = #","protected":true"#
        let correct = try load(yes)
        #expect(correct.acceptsPhoto(.protectedOrUnsure) && correct.photoDestination?.id == "C")
        for candidate in [try load(""), try load(#","protected":false"#)] {
            #expect(candidate.acceptsPhoto(.loose))
            #expect(!candidate.acceptsPhoto(.protectedOrUnsure))
        }
        #expect(try load(yes, targetID: "B").photoDestination == nil)
        #expect(try load(yes, source: "C").photoDestination == nil)
        #expect(try load(yes, source: "A").photoDestination == nil)
    }

    @Test("Normalize rotation once and do not carry phone location into the queue")
    func orientation() throws {
        let context = try #require(CGContext(data: nil, width: 420, height: 300, bitsPerComponent: 8,
            bytesPerRow: 1680, space: CGColorSpaceCreateDeviceRGB(), bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue))
        context.setFillColor(gray: 0.6, alpha: 1)
        context.fill(CGRect(x: 0, y: 0, width: 420, height: 300))
        let data = NSMutableData()
        let dest = try #require(CGImageDestinationCreateWithData(data, UTType.jpeg.identifier as CFString, 1, nil))
        let props: [CFString: Any] = [kCGImagePropertyOrientation: 6,
            kCGImagePropertyGPSDictionary: [kCGImagePropertyGPSLatitude: 10, kCGImagePropertyGPSLatitudeRef: "N"]]
        CGImageDestinationAddImage(dest, try #require(context.makeImage()), props as CFDictionary)
        #expect(CGImageDestinationFinalize(dest))
        let original = try #require(CGImageSourceCreateWithData(data, nil))
        let before = try #require(CGImageSourceCopyPropertiesAtIndex(original, 0, nil) as? [CFString: Any])
        #expect(before[kCGImagePropertyGPSDictionary] != nil)
        let bytes = try #require(CardPhoto.jpeg(data as Data))
        let src = try #require(CGImageSourceCreateWithData(bytes as CFData, nil))
        let after = try #require(CGImageSourceCopyPropertiesAtIndex(src, 0, nil) as? [CFString: Any])
        #expect(after[kCGImagePropertyPixelWidth] as? Int == 300)
        #expect(after[kCGImagePropertyPixelHeight] as? Int == 420)
        #expect(after[kCGImagePropertyGPSDictionary] == nil)
        #expect(CardPhoto.check(bytes, side: .back).map(\.side) == ["back"])
        #expect(CardPhoto.jpeg(Data()) == nil)
    }
}

@Suite("Current centering from saved evidence")
struct CurrentCenteringTests {
    @Test("Display the inner frame on its original pixels and reject invalid deskew maps")
    func mappedArtwork() throws {
        let reading = try #require(try card().currentCentering)
        func decoded(_ matrix: [Double]) throws -> CardInspectGeometry {
            let payload: [String: Any] = [
                "width": 820, "height": 1130, "measured": true, "left": 46, "right": 54,
                "top": 51, "bottom": 49, "left_ratio": 46.0, "top_ratio": 51.0,
                "alignment": ["width": 750, "height": 1050, "matrix": matrix] as [String: Any]
            ]
            return try JSONDecoder().decode(CardInspectGeometry.self,
                                            from: JSONSerialization.data(withJSONObject: payload))
        }
        // cos and sin of a small, known rotation, with an offset in the source scan.
        let map = [0.99920010666, 0.03998933419, -0.03998933419, 0.99920010666, 53.0, 27.0]
        let good = try #require(reading.checkedOverlay(try decoded(map)))
        #expect(good.paperWidth == 750 && good.paperHeight == 1050)
        let point = good.sourcePoint(x: good.left, y: good.top)
        #expect(abs(point.x - 96.92374986267) < 0.001)
        #expect(abs(point.y - 79.7987148164) < 0.001)
        #expect(reading.overlayNotice(good) == nil)
        let again = try JSONDecoder().decode(CardInspectGeometry.self, from: JSONEncoder().encode(good))
        #expect(again == good)
        for invalid: [Double] in [[], [1,0,0,1], [0,0,0,0,0,0], [1,0,0,-1,0,1100],
                                  [1,0,0,1,71.01,43], [1,0.01,0,1,0,0], [1,0,0,1,0,1e308]] {
            let value = try decoded(invalid)
            #expect(!value.measured && reading.checkedOverlay(value) == nil)
        }
        var cut = good
        cut.croppedEdge = "left"
        #expect(reading.overlayNotice(cut)?.contains("linked scans") == true)
        cut.croppedEdge = nil
        cut.inferredEdge = "top"
        #expect(reading.overlayNotice(cut)?.contains("estimated") == true)
    }

    private func card(_ fields: [String: Any] = [:]) throws -> Card {
        var row: [String: Any] = [
            "card_id": "A", "front_file": "front.jpg", "back_file": "back.jpg",
            "centering_left_right": "46/54", "centering_top_bottom": "51/49", "centering_worst": "54",
            "corners_seen": "4", "back_corners_seen": "4", "own_grade": "6", "condition_note": "Worn edge",
        ]
        row.merge(fields) { _, value in value }
        return try JSONDecoder().decode(Card.self, from: JSONSerialization.data(withJSONObject: row))
    }

    @Test("Both counts and the projection must agree, including after reopening an older snapshot")
    func heldRowsKeepHistory() throws {
        let held: [[String: Any]] = [
            ["protection": "manual"], ["protection": "detected"], ["miscut": "review"],
            ["front_file": ""], ["back_file": "front.jpg"], ["back_file": ""],
            ["corners_seen": ""], ["back_corners_seen": ""], ["corners_seen": 5], ["back_corners_seen": "3"],
            ["edge_review": "front"], ["corner_tip_review": "back"], ["backing_sites": "unverified"],
            ["backing_conflicts": "front"], ["backing_sites": "front top-right"], ["measurement_hold": "recheck"],
            ["centering_inferred": "top"], ["centering_cropped": "right"], ["centering_conflict": "back"],
            ["grade_review": ["ai_paused": true, "front_corners": 4, "back_corners": 4]],
            ["grade_review": ["action": "verify", "front_corners": 4, "back_corners": 4]],
            ["grade_review": ["action": "measure", "front_corners": 4, "back_corners": 4]],
            ["grade_review": ["edge_status": "sensitive", "front_corners": 4, "back_corners": 4]],
            ["grade_review": ["edge_status": "incomplete", "front_corners": 4, "back_corners": 4]],
            ["grade_review": ["ai_paused": false, "front_corners": 2, "back_corners": 4]],
            ["grade_review": ["front_corners": 4]], ["grade_review": ["front_corners": "4", "back_corners": "4"]],
            ["corners_seen": 2, "grade_review": ["front_corners": 4, "back_corners": 4]],
        ]
        for fields in held {
            let item = try card(fields)
            let reopened = try JSONDecoder().decode(Card.self, from: JSONEncoder().encode(item))
            for value in [item, reopened] {
                #expect(value.currentCentering == nil && value.savedMatchCentering == nil)
                #expect(value.centeringLeftRight == "46/54" && value.centeringTopBottom == "51/49")
                #expect(value.centeringWorst == "54" && value.conditionNote == "Worn edge" && value.ownGrade == "6")
            }
        }
    }

    @Test("A held ratio cannot reappear as a current limiting split in the review summary")
    func savedLimit() throws {
        let note = "Limited to 8 by centring at 60/40."
        let row = try card(["grade_review": ["front_corners": 4, "back_corners": 2, "limiter": note]])
        #expect(row.gradeReview?.limiter == note)
        #expect(!row.scanLimitReason.contains("60/40"))
        let held = try card(["grade_review": ["ai_paused": true, "advice": "Check the back.", "limiter": note]])
        #expect(held.scanLimitReason == "Check the back.")
        let advice = "Centering 60 / 40. Check the back."
        let legacy = try card(["grade_review": ["ai_paused": true, "advice": advice]])
        #expect(legacy.gradeReview?.advice == advice)
        #expect(legacy.gradeReviewAdvice == "Centering an unverified split. Check the back.")
        let message = "2/4 back corners. Centering 60/40, provisional."
        #expect(legacy.currentEvidenceNote(message) == "2/4 back corners. Centering an unverified split, provisional.")
        #expect(legacy.currentEvidenceNote("Front centering is provisional.") == "Front centering is provisional.")
        let valid = try card()
        #expect(valid.currentEvidenceNote(advice) == advice)
        let old = try card(["corners_seen": "", "back_corners_seen": ""])
        #expect(old.currentCentering == nil && old.savedMatchCentering == "46/54 · 51/49")
    }

    @Test("A half turn changes both axes of an allowed comparison without altering the saved sides")
    func orientation() throws {
        for c in [try card(), try card(["grade_review": ["front_corners": 4, "back_corners": 4]]),
                  try card(["corners_seen": "", "back_corners_seen": "",
                            "grade_review": ["front_corners": 4, "back_corners": 4]])] {
            let axes = try #require(c.currentCentering)
            #expect(axes.worst == 54 && axes.oriented(halfTurn: false).leftRight == "46/54")
            let turned = axes.oriented(halfTurn: true)
            #expect(turned.topBottom == "49/51" && turned.leftRight == "54/46")
            #expect(c.currentCentering?.label == "46/54 · 51/49")
        }
        let single = try card(["centering_top_bottom": "", "centering_worst": ""])
        #expect(single.currentCentering?.label == "46/54")
        #expect(single.currentCentering?.oriented(halfTurn: true).topBottom == "")
    }

    @Test("Malformed, impossible, inconsistent and absent splits cannot be ranked or displayed")
    func invalidSplits() throws {
        for invalid in ["n/a", "-3/103", "50/50/0", "1/NaN", "0/0", "inf/100", "42/57", "50/50"] {
            let row = try card(["centering_left_right": invalid])
            #expect(row.currentCentering == nil && row.savedMatchCentering == nil)
        }
        let wide = try card(["card_id": "B", "centering_top_bottom": "66/34", "centering_worst": "66"])
        let blocked = try card(["card_id": "C", "centering_worst": "50", "protection": "manual"])
        let partial = try card(["card_id": "D", "centering_worst": "99", "centering_top_bottom": "1/99",
                                "back_corners_seen": 1])
        let ok = try card()
        func ids(_ direction: CardSort) -> [String] {
            CardLogic.filterAndSort(cards: [blocked, wide, partial, ok], search: "", batch: "",
                                    filter: .all, sort: direction, activeSet: nil).map(\.cardId)
        }
        #expect(ids(.centeringBest) == ["A", "B", "C", "D"])
        #expect(ids(.centeringWorst) == ["B", "A", "C", "D"])
    }

    @Test("An overlay needs the current saved pair, matching axes and valid frame geometry")
    func geometry() throws {
        let item = try card()
        let axes = try #require(item.currentCentering)
        let fresh = CardInspectGeometry(measured: true, width: 750, height: 1050, left: 46, right: 54,
                                        top: 51, bottom: 49, leftRatio: 45.9, topRatio: 51.2)
        #expect(axes.checkedOverlay(fresh) == fresh)
        var legacy = fresh
        legacy.leftRatio = 0.46
        legacy.topRatio = 0.51
        let scaled = try #require(axes.checkedOverlay(legacy))
        #expect(scaled.leftRatio == 46 && scaled.topRatio == 51)
        legacy.left = 1
        #expect(axes.checkedOverlay(legacy) == nil)
        for value in [0.46, -1, 46.5, 75, 101, .nan, .infinity] {
            var stale = fresh
            stale.leftRatio = value
            #expect(axes.checkedOverlay(stale) == nil)
        }
        var invalid = fresh
        invalid.right = invalid.width - invalid.left
        #expect(axes.checkedOverlay(invalid) == nil)
        invalid = fresh
        invalid.inferredEdge = "top"
        #expect(axes.checkedOverlay(invalid) == nil)
        invalid = fresh
        invalid.croppedEdge = "top"
        #expect(axes.checkedOverlay(invalid) == nil)
        let croppedRoundTrip = try JSONDecoder().decode(CardInspectGeometry.self, from: JSONEncoder().encode(invalid))
        #expect(croppedRoundTrip.croppedEdge == "top" && axes.checkedOverlay(croppedRoundTrip) == nil)
        for edge in ["top", "bottom", "left", "right", " ", "unknown"] {
            var body = try #require(JSONSerialization.jsonObject(with: JSONEncoder().encode(fresh)) as? [String: Any])
            body["cropped_edge"] = edge
            let decoded = try JSONDecoder().decode(CardInspectGeometry.self, from: JSONSerialization.data(withJSONObject: body))
            #expect(decoded.croppedEdge == edge && axes.checkedOverlay(decoded) == nil)
        }
        var emptyCropped = try #require(JSONSerialization.jsonObject(with: JSONEncoder().encode(fresh)) as? [String: Any])
        emptyCropped["cropped_edge"] = ""
        let decodedEmpty = try JSONDecoder().decode(CardInspectGeometry.self, from: JSONSerialization.data(withJSONObject: emptyCropped))
        #expect(decodedEmpty.measured && axes.checkedOverlay(decodedEmpty) == decodedEmpty)
        for badPayload: [String: Any] in [
            ["cropped_edge": NSNull()], ["cropped_edge": true], ["cropped_edge": 1], ["cropped_edge": ["top"]],
            ["inferred_edge": NSNull()], ["inferred_edge": true], ["inferred_edge": 1],
            ["protection": "manual"], ["protection": true], ["miscut": "review"],
            ["print_frame": ["conflict": true]], ["print_frame": "bad"],
        ] {
            var body = try #require(JSONSerialization.jsonObject(with: JSONEncoder().encode(fresh)) as? [String: Any])
            for (key, value) in badPayload { body[key] = value }
            let bad = try JSONDecoder().decode(CardInspectGeometry.self, from: JSONSerialization.data(withJSONObject: body))
            #expect(!bad.measured && axes.checkedOverlay(bad) == nil)
        }
        // Linked passes: saved combined 66/34 must reject an earlier clipped exposure (e.g. 45/55)
        // and any cropped overlay, while allowing an unclipped matching pass.
        let linked = try card(["centering_left_right": "50/50", "centering_top_bottom": "66/34", "centering_worst": "66"])
        let linkedAxes = try #require(linked.currentCentering)
        var earlierClipped = CardInspectGeometry(measured: true, width: 1528, height: 2030, left: 100, right: 100,
                                                 top: 52, bottom: 64, leftRatio: 50.0, topRatio: 44.8)
        earlierClipped.croppedEdge = "top"
        #expect(linkedAxes.checkedOverlay(earlierClipped) == nil)
        earlierClipped.croppedEdge = nil
        #expect(linkedAxes.checkedOverlay(earlierClipped) == nil)
        var matchingButClipped = CardInspectGeometry(measured: true, width: 1528, height: 2128, left: 100, right: 100,
                                                     top: 132, bottom: 68, leftRatio: 50.0, topRatio: 66.0)
        matchingButClipped.croppedEdge = "top"
        #expect(linkedAxes.checkedOverlay(matchingButClipped) == nil)
        matchingButClipped.croppedEdge = nil
        #expect(linkedAxes.checkedOverlay(matchingButClipped) == matchingButClipped)
        let tiny = try card(["centering_left_right": "1/99", "centering_worst": "99"])
        var measured = fresh
        measured.leftRatio = 0.8
        // Mismatched pixels (46/54 vs 0.8%) must be rejected; authentic 0.8% pixels (1/124) stay in 0..<1% without *100 scaling.
        #expect(tiny.currentCentering?.checkedOverlay(measured) == nil)
        measured.left = 1
        measured.right = 124
        #expect(tiny.currentCentering?.checkedOverlay(measured)?.leftRatio == 0.8)
        let missing = try JSONDecoder().decode(CardInspectGeometry.self, from: Data("""
        {"measured":true,"width":750,"height":1050,"left":3,"right":97,"top":51,"bottom":49,"top_ratio":51}
        """.utf8))
        #expect(!missing.measured)
        for malformed in [["left": "nan"], ["width": "1e93"], ["top": "2.5"], ["right": ""]] {
            var body = try #require(JSONSerialization.jsonObject(with: JSONEncoder().encode(fresh)) as? [String: Any])
            for (key, value) in malformed { body[key] = value.isEmpty ? nil : value }
            let invalid = try JSONDecoder().decode(CardInspectGeometry.self, from: JSONSerialization.data(withJSONObject: body))
            #expect(!invalid.measured && axes.checkedOverlay(invalid) == nil)
        }
        let held = try card(["grade_review": ["ai_paused": true, "front_corners": 4, "back_corners": 4]])
        #expect(held.currentCentering?.checkedOverlay(fresh) == nil)
    }

    private func decodeInspect(_ payload: [String: Any]) throws -> CardInspectGeometry {
        try JSONDecoder().decode(CardInspectGeometry.self, from: JSONSerialization.data(withJSONObject: payload))
    }

    @Test("Modern observed_borders uses exact canonical Python splits for display and comparison")
    func canonicalModernSplitsAndNearTies() throws {
        // Exact half-percent ties from test_inspection_guides.py (Python round-half-to-even)
        // plus pre-rounded near-ties where 1-decimal top_ratio alone is ambiguous.
        let cases: [(top: Int, bottom: Int, ratio: Double, canonical: String, wrong: String)] = [
            (105, 95, 52.5, "52/48", "53/47"),
            (121, 79, 60.5, "60/40", "61/39"),
            (123, 77, 61.5, "62/38", "61/39"),
            (1210, 789, 60.5, "61/39", "60/40"),
            (1209, 790, 60.5, "60/40", "61/39"),
            (1050, 949, 52.5, "53/47", "52/48"),
            (1049, 950, 52.5, "52/48", "53/47"),
        ]
        for entry in cases {
            let height = max(2128, entry.top + entry.bottom + 400)
            let payload: [String: Any] = [
                "measured": true, "width": 1528, "height": height,
                "observed_borders": true,
                "left": 100, "right": 100, "top": entry.top, "bottom": entry.bottom,
                "left_right": "50/50", "top_bottom": entry.canonical,
                "left_ratio": 50.0, "top_ratio": entry.ratio,
            ]
            let geom = try decodeInspect(payload)
            #expect(geom.measured && geom.canProjectGuides && !geom.hasFabricatedBorders)
            #expect(geom.displayLeftRight == "50/50" && geom.displayTopBottom == entry.canonical)
            let roundTripped = try JSONDecoder().decode(CardInspectGeometry.self, from: JSONEncoder().encode(geom))
            #expect(roundTripped == geom)

            let worst = String(entry.canonical.split(separator: "/")[0])
            let matching = try card([
                "centering_left_right": "50/50", "centering_top_bottom": entry.canonical, "centering_worst": worst,
            ])
            let approved = try #require(matching.checkedOverlay(geom))
            #expect(approved.displayTopBottom == entry.canonical)
            #expect(matching.overlayNotice(for: geom) == nil)

            let neighborWorst = String(entry.wrong.split(separator: "/")[0])
            let mismatched = try card([
                "centering_left_right": "50/50", "centering_top_bottom": entry.wrong, "centering_worst": neighborWorst,
            ])
            #expect(mismatched.checkedOverlay(geom) == nil)
            #expect(mismatched.overlayNotice(for: geom)?.contains("cannot verify") == true)
        }

        // Framed near-ties can pre-round 1-decimal top_ratio to 60.5 for either 60/40 or 61/39.
        for (canonical, wrong) in [("60/40", "61/39"), ("61/39", "60/40")] {
            let geom = try decodeInspect([
                "measured": true, "width": 720, "height": 1000,
                "observed_borders": true, "framed": true,
                "left": 24, "right": 24, "top": 120, "bottom": 20,
                "left_right": "50/50", "top_bottom": canonical,
                "left_ratio": 50.0, "top_ratio": 60.5,
            ])
            #expect(geom.measured && geom.canProjectGuides && geom.displayTopBottom == canonical)
            let worst = String(canonical.split(separator: "/")[0])
            let ok = try card(["centering_left_right": "50/50", "centering_top_bottom": canonical, "centering_worst": worst])
            #expect(ok.checkedOverlay(geom) == geom && ok.overlayNotice(for: geom) == nil)
            let wrongWorst = String(wrong.split(separator: "/")[0])
            let bad = try card(["centering_left_right": "50/50", "centering_top_bottom": wrong, "centering_worst": wrongWorst])
            #expect(bad.checkedOverlay(geom) == nil)
        }
    }

    @Test("Malformed modern inspect payloads and contradictory edge metadata are rejected")
    func malformedModernInspectPayloads() throws {
        let validBase: [String: Any] = [
            "measured": true, "width": 1528, "height": 2128,
            "observed_borders": true,
            "left": 100, "right": 100, "top": 105, "bottom": 95,
            "left_right": "50/50", "top_bottom": "52/48",
            "left_ratio": 50.0, "top_ratio": 52.5,
        ]
        let ok = try decodeInspect(validBase)
        #expect(ok.measured && ok.canProjectGuides)
        var legacy = CardInspectGeometry(leftRatio: 52.5, topRatio: 61.5)
        #expect(legacy.displayLeftRight == "52/48" && legacy.displayTopBottom == "62/38")
        legacy.leftRatio = .nan
        legacy.topRatio = .infinity
        #expect(legacy.displayLeftRight.isEmpty && legacy.displayTopBottom.isEmpty)
        let matching = try card(["centering_left_right": "50/50", "centering_top_bottom": "52/48", "centering_worst": "52"])

        let badOverrides: [[String: Any]] = [
            ["left": Int.max], ["bottom": Int.max],
            ["measured": "true"], ["measured": 1],
            ["observed_borders": false], ["observed_borders": "true"], ["observed_borders": 1], ["observed_borders": NSNull()],
            ["left_right": "50/49"], ["left_right": "50.0/50.0"], ["left_right": "05/95"],
            ["left_right": "-1/101"], ["left_right": " 50/50"], ["left_right": ""], ["left_right": NSNull()], ["left_right": 50],
            ["top_bottom": "53/47"], // Exact plain pixel ratio 105/200 = 52.5 must be 52/48
            ["left_ratio": 51.0], ["top_ratio": 52.0], ["top_ratio": 52.54], ["top_ratio": 0.525], ["top_ratio": -1.0], ["top_ratio": 101.0],
            ["framed": "true"], ["framed": 1], ["framed": NSNull()],
            ["framed": true, "top_ratio": 60.4, "top_bottom": "61/39"],
            ["framed": true, "top_ratio": 60.6, "top_bottom": "60/40"],
            ["uncertain_edge": "true"], ["uncertain_edge": 1], ["uncertain_edge": NSNull()],
            ["uncertain_edge": true, "feed_edge": "top"],
            ["uncertain_edge": true, "cropped_edge": "top"],
            ["uncertain_edge": true, "framed": true, "inferred_edge": "top"],
            ["feed_edge": "diagonal"], ["feed_edge": " "], ["feed_edge": NSNull()], ["feed_edge": true],
            ["feed_edge": "top"], // Non-framed feed_edge without cropped_edge cannot be assumed intact
            ["feed_edge": "top", "cropped_edge": "bottom"],
            ["cropped_edge": "top"], // Modern cropped_edge requires matching feed_edge
            ["framed": true, "feed_edge": "top", "cropped_edge": "top"],
            ["framed": true, "feed_edge": "top", "inferred_edge": "bottom"],
            ["framed": true, "inferred_edge": "top"], // Modern inferred_edge requires matching feed_edge
            ["feed_edge": "top", "inferred_edge": "top"], // Modern inferred_edge requires framed: true
            ["framed": true, "feed_edge": "top", "inferred_edge": "top", "cropped_edge": "top"],
            ["left": -1], ["left": 0, "right": 0], ["left": 900, "right": 700],
        ]
        for override in badOverrides {
            var body = validBase
            for (k, v) in override { body[k] = v }
            let decoded = try decodeInspect(body)
            #expect(!decoded.measured && !decoded.canProjectGuides && matching.checkedOverlay(decoded) == nil)
        }

        // Missing canonical split when observed_borders is true.
        for missingKey in ["left_right", "top_bottom"] {
            var body = validBase
            body.removeValue(forKey: missingKey)
            let decoded = try decodeInspect(body)
            #expect(!decoded.measured && matching.checkedOverlay(decoded) == nil)
        }

        // Legacy payload with only one canonical split present is also malformed.
        let oneSplit = try decodeInspect([
            "measured": true, "width": 750, "height": 1050,
            "left": 46, "right": 54, "top": 51, "bottom": 49,
            "left_ratio": 46.0, "top_ratio": 51.0, "left_right": "46/54",
        ])
        #expect(!oneSplit.measured && !oneSplit.canProjectGuides)
    }

    @Test("Legacy inferred width never projects, modern inferred warns provisional, intact framed feed_edge passes, uncertain_edge never guesses")
    func inferredFeedAndUncertainEdgeSemantics() throws {
        let reading = try #require(try card([
            "centering_left_right": "50/50", "centering_top_bottom": "50/50", "centering_worst": "50",
        ]).currentCentering)

        // 1. Legacy inferred_edge estimate carries a fabricated width: never project.
        let legacyInferred = try decodeInspect([
            "measured": true, "width": 720, "height": 950,
            "left": 34, "right": 46, "top": 148, "bottom": 75,
            "left_ratio": 50.0, "top_ratio": 50.0,
            "inferred_edge": "top",
        ])
        #expect(legacyInferred.measured && legacyInferred.hasFabricatedBorders && !legacyInferred.canProjectGuides)
        #expect(reading.checkedOverlay(legacyInferred) == nil)
        let legacyNotice = try #require(reading.overlayNotice(legacyInferred))
        #expect(legacyNotice.contains("estimated") && legacyNotice.contains("hidden"))

        // 2. Modern observed_borders:true inferred_edge has real visible strip (top: 35) and provisional design ratio.
        let modernInferred = try decodeInspect([
            "measured": true, "width": 720, "height": 950,
            "observed_borders": true, "framed": true,
            "feed_edge": "top", "inferred_edge": "top",
            "left": 34, "right": 46, "top": 35, "bottom": 75,
            "left_right": "50/50", "top_bottom": "50/50",
            "left_ratio": 50.0, "top_ratio": 50.0,
        ])
        #expect(modernInferred.measured && !modernInferred.hasFabricatedBorders && !modernInferred.canProjectGuides)
        #expect(modernInferred.top == 35)
        #expect(reading.checkedOverlay(modernInferred) == nil)
        let modernNotice = try #require(reading.overlayNotice(modernInferred))
        #expect(modernNotice.contains("top") && modernNotice.contains("provisional") && modernNotice.contains("estimated"))

        // 3. Intact framed card with feed_edge (no cropped_edge/inferred_edge/uncertain_edge) is allowed.
        let intactFramed = try decodeInspect([
            "measured": true, "width": 720, "height": 1000,
            "observed_borders": true, "framed": true, "feed_edge": "top",
            "left": 24, "right": 24, "top": 120, "bottom": 20,
            "left_right": "50/50", "top_bottom": "50/50",
            "left_ratio": 50.0, "top_ratio": 50.0,
        ])
        #expect(intactFramed.measured && intactFramed.canProjectGuides)
        #expect(reading.checkedOverlay(intactFramed) == intactFramed)
        #expect(reading.overlayNotice(intactFramed) == nil)

        // 4. uncertain_edge:true never projects and never guesses which edge was clipped,
        // even when a legacy card row still carries centering_cropped = "top".
        let uncertain = try decodeInspect([
            "measured": true, "width": 1500, "height": 2100,
            "observed_borders": true, "uncertain_edge": true,
            "left": 100, "right": 100, "top": 100, "bottom": 100,
            "left_right": "50/50", "top_bottom": "50/50",
            "left_ratio": 50.0, "top_ratio": 50.0,
        ])
        #expect(uncertain.measured && !uncertain.canProjectGuides)
        #expect(reading.checkedOverlay(uncertain) == nil)
        let uncertainNotice = try #require(reading.overlayNotice(uncertain))
        #expect(uncertainNotice.contains("Could not determine which edge"))
        for side in ["top", "bottom", "left", "right"] {
            #expect(!uncertainNotice.lowercased().contains(" \(side) "))
        }
        let legacyTagged = try card([
            "centering_left_right": "50/50", "centering_top_bottom": "50/50", "centering_worst": "50",
            "centering_cropped": "top",
            "grade_review": ["ai_paused": true, "action": "inspect", "front_corners": 4, "back_corners": 4],
        ])
        #expect(legacyTagged.currentCentering == nil && legacyTagged.canInspectFrontOverlay())
        #expect(legacyTagged.checkedOverlay(uncertain) == nil)
        let heldUncertain = try #require(legacyTagged.overlayNotice(for: uncertain))
        #expect(heldUncertain.contains("Could not determine which edge") && !heldUncertain.lowercased().contains("top"))
    }

    @Test("Real linked clipped pairs surface accurate held notices on both passes without approving ratios or unpausing grading")
    func linkedClippedPairPausedNoticesAndGates() throws {
        let pass1 = try card([
            "card_id": "Box-0001", "front_file": "images/first_front.jpg", "back_file": "images/first_back.jpg",
            "centering_left_right": "50/50", "centering_top_bottom": "66/34", "centering_worst": "66",
            "corners_seen": "4", "back_corners_seen": "4",
            "note": "the edge of the card that went into the scanner first is at the very start of the scan, or cut off",
            "merged_corner_sites": "front top-left|front top-right",
            "grade_review": [
                "ai_paused": true, "action": "inspect", "front_corners": 4, "back_corners": 4,
                "advice": "Check all eight corners on the two images being graded.",
            ],
        ])
        let pass2 = try card([
            "card_id": "Box-0002", "front_file": "images/second_front.jpg", "back_file": "images/second_back.jpg",
            "duplicate": "rescan", "same_as": "Box-0001",
            "centering_left_right": "50/50", "centering_top_bottom": "66/34", "centering_worst": "66",
            "corners_seen": "4", "back_corners_seen": "4",
            "merged_corner_sites": "front top-left|front top-right",
            "grade_review": [
                "ai_paused": true, "action": "inspect", "front_corners": 4, "back_corners": 4,
                "advice": "Check all eight corners on the two images being graded.",
            ],
        ])
        let pass1Inspect = try decodeInspect([
            "measured": true, "width": 1528, "height": 2030, "observed_borders": true,
            "left": 100, "right": 100, "top": 52, "bottom": 64,
            "left_right": "50/50", "top_bottom": "45/55", "left_ratio": 50.0, "top_ratio": 44.8,
            "feed_edge": "top", "cropped_edge": "top",
        ])
        let pass2Inspect = try decodeInspect([
            "measured": true, "width": 1528, "height": 2128, "observed_borders": true,
            "left": 100, "right": 100, "top": 132, "bottom": 68,
            "left_right": "50/50", "top_bottom": "66/34", "left_ratio": 50.0, "top_ratio": 66.0,
        ])

        // Both passes stay paused for AI grading and withhold approved currentCentering.
        for item in [pass1, pass2] {
            #expect(item.aiGradingPaused && !item.canRequestAIGrade && !item.canBatchAIGrade)
            #expect(item.hasMergedCornerSites && item.currentCentering == nil)
            #expect(item.canInspectFrontOverlay(hasLinkedScans: true))
            #expect(item.canInspectFrontOverlay(hasLinkedScans: false))
        }

        // Pass 1: clipped exposure notice is reachable, never approves a ratio, works offline too.
        #expect(pass1.checkedOverlay(pass1Inspect) == nil)
        let notice1 = try #require(pass1.overlayNotice(for: pass1Inspect, hasLinkedScans: true))
        #expect(notice1.contains("clipped") && notice1.contains("top") && notice1.contains("linked scans"))
        #expect(!notice1.contains("66/34") && !notice1.contains("45/55"))
        let offline1 = try #require(pass1.overlayNotice(for: nil, hasLinkedScans: true))
        #expect(offline1.contains("linked scans") && offline1.contains("paused") && !offline1.contains("top"))

        // Pass 2: complete rescan explains linked hold without falsely claiming Pass 2 is clipped or approving 66/34.
        #expect(pass2.checkedOverlay(pass2Inspect) == nil)
        let notice2 = try #require(pass2.overlayNotice(for: pass2Inspect, hasLinkedScans: true))
        #expect(notice2.contains("linked scans") && notice2.contains("paused") && !notice2.contains("clipped"))
        #expect(!notice2.contains("66/34"))

        // Switched cards and hold transitions invalidate inspectOverlayKey; unrelated edits do not.
        #expect(pass1.inspectOverlayKey(hasLinkedScans: true) != pass2.inspectOverlayKey(hasLinkedScans: true))
        var triaged = pass1
        triaged.triage = "evaluate"
        triaged.player = "NOLAN RYAN"
        #expect(triaged.inspectOverlayKey(hasLinkedScans: true) == pass1.inspectOverlayKey(hasLinkedScans: true))
        var protectedCopy = pass1
        protectedCopy.protection = "manual"
        #expect(protectedCopy.inspectOverlayKey(hasLinkedScans: true) != pass1.inspectOverlayKey(hasLinkedScans: true))
        #expect(pass1.inspectOverlayKey(hasLinkedScans: false) != pass1.inspectOverlayKey(hasLinkedScans: true))

        // Protection, miscut, position, grading conflict, verify, pending match, stale/unmeasured and incomplete gates remain closed.
        let blockedOverrides: [[String: Any]] = [
            ["protection": "manual"],
            ["miscut": "review"],
            ["position_conflict": true],
            ["grading_status": "conflict", "grading_conflict": "Mismatch"],
            ["second_look": "yes"],
            ["back_file": ""],
            ["front_file": ""],
            ["measurement_hold": "recheck"],
            ["backing_conflicts": "front"],
            ["centering_conflict": "front"],
            ["grade_review": ["ai_paused": true, "action": "verify", "front_corners": 4, "back_corners": 4]],
            ["grade_review": ["ai_paused": true, "action": "measure", "front_corners": 4, "back_corners": 4]],
        ]
        for override in blockedOverrides {
            var fields: [String: Any] = [
                "card_id": "Box-0001", "front_file": "images/first_front.jpg", "back_file": "images/first_back.jpg",
                "centering_left_right": "50/50", "centering_top_bottom": "66/34", "centering_worst": "66",
                "merged_corner_sites": "front top-left",
                "grade_review": ["ai_paused": true, "action": "inspect", "front_corners": 4, "back_corners": 4],
            ]
            fields.merge(override) { _, new in new }
            let blocked = try card(fields)
            #expect(!blocked.canInspectFrontOverlay(hasLinkedScans: true))
            #expect(blocked.checkedOverlay(pass2Inspect) == nil)
            #expect(blocked.overlayNotice(for: pass1Inspect, hasLinkedScans: true) == nil)
            #expect(blocked.overlayNotice(for: nil, hasLinkedScans: true) == nil)
        }
    }

    @Test("Default model fields and malformed hold signals never release grading or centering gates")
    func defaultsAndMalformedHoldSignals() throws {
        let blankCard = Card(cardId: "blank")
        #expect(blankCard.mergedCornerSites == nil && blankCard.unverifiedCornerSites == nil)
        #expect(!blankCard.hasMergedCornerSites && !blankCard.hasUnverifiedCornerSites)
        #expect(!blankCard.aiGradingPaused && blankCard.currentCentering == nil)
        #expect(!blankCard.canInspectFrontOverlay() && blankCard.overlayNotice(for: nil) == nil)

        let blankGeom = CardInspectGeometry()
        #expect(!blankGeom.measured && !blankGeom.canProjectGuides && !blankGeom.hasFabricatedBorders)
        #expect(blankGeom.observedBorders == nil && blankGeom.leftRight == nil && blankGeom.topBottom == nil)
        #expect(blankGeom.framed == nil && blankGeom.feedEdge == nil && blankGeom.uncertainEdge == nil)
        #expect(blankGeom.inferredEdge == nil && blankGeom.croppedEdge == nil)

        // Merged or unverified corner sites keep AI grading paused even without a grade_review block,
        // and survive Codable round-trips.
        for key in ["merged_corner_sites", "corner_sites_unverified"] {
            let item = try card([key: "front top-left"])
            let reopened = try JSONDecoder().decode(Card.self, from: JSONEncoder().encode(item))
            for value in [item, reopened] {
                #expect(value.aiGradingPaused && !value.canRequestAIGrade && value.currentCentering == nil)
            }
        }

        // Malformed non-string or explicit-null hold fields cannot silently clear holds to nil.
        for bad: [String: Any] in [
            ["centering_cropped": true], ["centering_cropped": NSNull()], ["centering_inferred": 1], ["centering_inferred": NSNull()],
            ["merged_corner_sites": true], ["merged_corner_sites": NSNull()], ["corner_sites_unverified": 1], ["corner_sites_unverified": NSNull()],
            ["measurement_hold": true], ["measurement_hold": NSNull()], ["centering_conflict": 1], ["backing_conflicts": true],
            ["repeated_margin_review": true], ["repeated_margin_review": NSNull()],
            ["backing_clearance_review": 1], ["backing_clearance_review": NSNull()],
            ["submission_evidence_review": true], ["submission_evidence_review": NSNull()],
        ] {
            let item = try card(bad)
            #expect(item.currentCentering == nil)
            if bad["merged_corner_sites"] != nil || bad["corner_sites_unverified"] != nil ||
                bad["measurement_hold"] != nil || bad["centering_conflict"] != nil || bad["backing_conflicts"] != nil ||
                bad["repeated_margin_review"] != nil || bad["backing_clearance_review"] != nil ||
                bad["submission_evidence_review"] != nil {
                #expect(item.aiGradingPaused)
            }
        }
    }

    @Test("Legacy half-percent ties, near-ties, and authentic 0..<1 ratios agree with server banker rounding without split-brain")
    func legacyBankerRoundingAndSubOneRatios() throws {
        // Exact half-percent ties (both percentage and 0..<1 fraction conventions) including IEEE-754 tricky values
        // (0.545 * 100 = 54.50000000000001 -> 54, 0.575 * 100 = 57.49999999999999 -> 58, 58/42 & 56/44, 0.5% -> 0/100).
        let tieCases: [(l: Int, r: Int, t: Int, b: Int, lrPct: Double, tbPct: Double, lrFrac: Double, tbFrac: Double,
                        okLR: String, okTB: String, badLR: String, badTB: String)] = [
            (105, 95, 121, 79, 52.5, 60.5, 0.525, 0.605, "52/48", "60/40", "53/47", "61/39"),
            (109, 91, 115, 85, 54.5, 57.5, 0.545, 0.575, "54/46", "58/42", "55/45", "57/43"),
            (117, 83, 111, 89, 58.5, 55.5, 0.585, 0.555, "58/42", "56/44", "59/41", "55/45"),
            (123, 77, 105, 95, 61.5, 52.5, 0.615, 0.525, "62/38", "52/48", "61/39", "53/47"),
            (1, 199, 100, 100, 0.5, 50.0, 0.005, 0.50, "0/100", "50/50", "1/99", "50/50"),
            (3, 197, 100, 100, 1.5, 50.0, 0.015, 0.50, "2/98", "50/50", "1/99", "50/50"),
        ]
        for entry in tieCases {
            let okWorst = String(max(
                CardInspectGeometry.canonicalSplit(entry.okLR)!.0,
                CardInspectGeometry.canonicalSplit(entry.okLR)!.1,
                CardInspectGeometry.canonicalSplit(entry.okTB)!.0,
                CardInspectGeometry.canonicalSplit(entry.okTB)!.1
            ))
            let badWorst = String(max(
                CardInspectGeometry.canonicalSplit(entry.badLR)!.0,
                CardInspectGeometry.canonicalSplit(entry.badLR)!.1,
                CardInspectGeometry.canonicalSplit(entry.badTB)!.0,
                CardInspectGeometry.canonicalSplit(entry.badTB)!.1
            ))
            let matching = try card([
                "centering_left_right": entry.okLR, "centering_top_bottom": entry.okTB, "centering_worst": okWorst,
            ])
            let mismatched = try card([
                "centering_left_right": entry.badLR, "centering_top_bottom": entry.badTB, "centering_worst": badWorst,
            ])

            for (lr, tb) in [(entry.lrPct, entry.tbPct), (entry.lrFrac, entry.tbFrac)] {
                let geom = try decodeInspect([
                    "measured": true, "width": 1528, "height": 2128,
                    "left": entry.l, "right": entry.r, "top": entry.t, "bottom": entry.b,
                    "left_ratio": lr, "top_ratio": tb,
                ])
                #expect(geom.measured && geom.canProjectGuides)
                #expect(geom.displayLeftRight == entry.okLR && geom.displayTopBottom == entry.okTB)

                let approved = try #require(matching.checkedOverlay(geom))
                #expect(approved.displayLeftRight == entry.okLR && approved.displayTopBottom == entry.okTB)
                #expect(matching.overlayNotice(for: geom) == nil)

                #expect(mismatched.checkedOverlay(geom) == nil)
                #expect(mismatched.overlayNotice(for: geom)?.contains("cannot verify") == true)
            }
        }

        // Authentic 0..<1 percentage on BOTH axes (0.5% / 0.5%) stays percentage, while 0.005 / 0.005 scales to 0.5%.
        let bothSubOnePct = try decodeInspect([
            "measured": true, "width": 1528, "height": 2128,
            "left": 1, "right": 199, "top": 1, "bottom": 199,
            "left_ratio": 0.5, "top_ratio": 0.5,
        ])
        let bothSubOneFrac = try decodeInspect([
            "measured": true, "width": 1528, "height": 2128,
            "left": 1, "right": 199, "top": 1, "bottom": 199,
            "left_ratio": 0.005, "top_ratio": 0.005,
        ])
        let zeroCard = try card(["centering_left_right": "0/100", "centering_top_bottom": "0/100", "centering_worst": "100"])
        let fiftyCard = try card(["centering_left_right": "50/50", "centering_top_bottom": "50/50", "centering_worst": "50"])
        let approvedPct = try #require(zeroCard.checkedOverlay(bothSubOnePct))
        #expect(approvedPct.leftRatio == 0.5 && approvedPct.topRatio == 0.5)
        #expect(approvedPct.displayLeftRight == "0/100" && approvedPct.displayTopBottom == "0/100")
        let approvedFrac = try #require(zeroCard.checkedOverlay(bothSubOneFrac))
        #expect(abs(approvedFrac.leftRatio - 0.5) < 1e-9 && abs(approvedFrac.topRatio - 0.5) < 1e-9)
        #expect(fiftyCard.checkedOverlay(bothSubOnePct) == nil && fiftyCard.checkedOverlay(bothSubOneFrac) == nil)

        // Legacy plain near-ties (1-decimal ratio 60.5 / 0.605) resolve via exact pixel banker's rounding.
        for (top, bottom, okTB, badTB) in [
            (1210, 789, "61/39", "60/40"),
            (1209, 790, "60/40", "61/39"),
            (104, 94, "53/47", "52/48"),
        ] {
            let ratio = top == 104 ? 52.5 : 60.5
            let okCard = try card([
                "centering_left_right": "50/50", "centering_top_bottom": okTB,
                "centering_worst": String(okTB.split(separator: "/")[0]),
            ])
            let badCard = try card([
                "centering_left_right": "50/50", "centering_top_bottom": badTB,
                "centering_worst": String(badTB.split(separator: "/")[0]),
            ])
            for (lr, tb) in [(50.0, ratio), (0.5, ratio / 100.0)] {
                let geom = try decodeInspect([
                    "measured": true, "width": 1528, "height": max(2128, top + bottom + 400),
                    "left": 100, "right": 100, "top": top, "bottom": bottom,
                    "left_ratio": lr, "top_ratio": tb,
                ])
                #expect(geom.measured && geom.canProjectGuides && geom.displayTopBottom == okTB)
                #expect(okCard.checkedOverlay(geom)?.displayTopBottom == okTB)
                #expect(badCard.checkedOverlay(geom) == nil)
            }
        }

        // Legacy framed card (no observed_borders, framed: true) also agrees on banker's rounding and rejects mismatches.
        let legacyFramed = try decodeInspect([
            "measured": true, "width": 770, "height": 1062,
            "framed": true,
            "left": 30, "right": 30, "top": 215, "bottom": 35,
            "left_ratio": 52.5, "top_ratio": 60.5,
        ])
        #expect(legacyFramed.measured && legacyFramed.canProjectGuides)
        #expect(legacyFramed.displayLeftRight == "52/48" && legacyFramed.displayTopBottom == "60/40")
        let framedMatch = try card(["centering_left_right": "52/48", "centering_top_bottom": "60/40", "centering_worst": "60"])
        let framedWrong = try card(["centering_left_right": "53/47", "centering_top_bottom": "61/39", "centering_worst": "61"])
        #expect(framedMatch.checkedOverlay(legacyFramed) == legacyFramed)
        #expect(framedWrong.checkedOverlay(legacyFramed) == nil)
    }

    @Test("Payloads omitting observed_borders enforce pixel-vs-ratio and edge conflict validation while keeping supported legacy notices")
    func missingObservedBordersValidation() throws {
        let saved66 = try card(["centering_left_right": "50/50", "centering_top_bottom": "66/34", "centering_worst": "66"])
        let saved60 = try card(["centering_left_right": "50/50", "centering_top_bottom": "60/40", "centering_worst": "60"])
        let saved50 = try card(["centering_left_right": "50/50", "centering_top_bottom": "50/50", "centering_worst": "50"])

        let rejectedPayloads: [[String: Any]] = [
            // Explicit framed:false + canonical splits contradicting 100/100 pixels (F63 A2)
            [
                "measured": true, "width": 1528, "height": 2128, "framed": false,
                "left": 100, "right": 100, "top": 100, "bottom": 100,
                "left_right": "50/50", "top_bottom": "66/34", "left_ratio": 50.0, "top_ratio": 66.0,
            ],
            // Omitted framed + canonical splits contradicting 100/100 pixels
            [
                "measured": true, "width": 1528, "height": 2128,
                "left": 100, "right": 100, "top": 100, "bottom": 100,
                "left_right": "50/50", "top_bottom": "66/34", "left_ratio": 50.0, "top_ratio": 66.0,
            ],
            // Plain without observed_borders or canonical splits contradicting pixels
            [
                "measured": true, "width": 1528, "height": 2128, "framed": false,
                "left": 100, "right": 100, "top": 100, "bottom": 100,
                "left_ratio": 50.0, "top_ratio": 66.0,
            ],
            [
                "measured": true, "width": 1528, "height": 2128,
                "left": 100, "right": 100, "top": 100, "bottom": 100,
                "left_ratio": 50.0, "top_ratio": 66.0,
            ],
            // Wrong canonical tie-break / near-tie when observed_borders omitted
            [
                "measured": true, "width": 1528, "height": 2128,
                "left": 100, "right": 100, "top": 105, "bottom": 95,
                "left_right": "50/50", "top_bottom": "53/47", "left_ratio": 50.0, "top_ratio": 52.5,
            ],
            [
                "measured": true, "width": 1528, "height": 2400,
                "left": 100, "right": 100, "top": 1210, "bottom": 789,
                "left_right": "50/50", "top_bottom": "60/40", "left_ratio": 50.0, "top_ratio": 60.5,
            ],
            // PSA 9 pixels (122/78 = 61.0%) claiming PSA 10 ratio (60.5 -> 60/40)
            [
                "measured": true, "width": 1528, "height": 2128,
                "left": 100, "right": 100, "top": 122, "bottom": 78,
                "left_ratio": 50.0, "top_ratio": 60.5,
            ],
            // Boundary flip on tie pixels (121/79 = 60.5% claiming 60.6 -> 61/39)
            [
                "measured": true, "width": 1528, "height": 2128,
                "left": 100, "right": 100, "top": 121, "bottom": 79,
                "left_ratio": 50.0, "top_ratio": 60.6,
            ],
            // Contradictory edge combinations without observed_borders (F63 A2)
            [
                "measured": true, "width": 770, "height": 1062,
                "framed": true, "feed_edge": "top", "cropped_edge": "top",
                "left": 30, "right": 30, "top": 215, "bottom": 35,
                "left_ratio": 50.0, "top_ratio": 50.0,
            ],
            [
                "measured": true, "width": 770, "height": 1062,
                "framed": true, "cropped_edge": "top",
                "left": 30, "right": 30, "top": 215, "bottom": 35,
                "left_ratio": 50.0, "top_ratio": 50.0,
            ],
            [
                "measured": true, "width": 1528, "height": 2128,
                "framed": false, "feed_edge": "top", "inferred_edge": "top",
                "left": 100, "right": 100, "top": 100, "bottom": 100,
                "left_ratio": 50.0, "top_ratio": 50.0,
            ],
            [
                "measured": true, "width": 1528, "height": 2128,
                "framed": false, "inferred_edge": "top",
                "left": 100, "right": 100, "top": 100, "bottom": 100,
                "left_ratio": 50.0, "top_ratio": 50.0,
            ],
            [
                "measured": true, "width": 1528, "height": 2128,
                "feed_edge": "top", "inferred_edge": "top",
                "left": 100, "right": 100, "top": 100, "bottom": 100,
                "left_ratio": 50.0, "top_ratio": 50.0,
            ],
            [
                "measured": true, "width": 1528, "height": 2128,
                "feed_edge": "top",
                "left": 100, "right": 100, "top": 100, "bottom": 100,
                "left_ratio": 50.0, "top_ratio": 50.0,
            ],
            [
                "measured": true, "width": 1528, "height": 2128,
                "left": 100, "right": 100, "top": 52, "bottom": 64,
                "left_right": "50/50", "top_bottom": "45/55",
                "left_ratio": 50.0, "top_ratio": 44.8,
                "cropped_edge": "top",
            ],
        ]
        for payload in rejectedPayloads {
            let geom = try decodeInspect(payload)
            #expect(!geom.measured && !geom.canProjectGuides)
            #expect(saved66.checkedOverlay(geom) == nil)
            #expect(saved60.checkedOverlay(geom) == nil)
            #expect(saved50.checkedOverlay(geom) == nil)
        }

        // Supported legacy cropped_edge plain scan and legacy framed inferred_edge scan still preserve non-projectable notices.
        let legacyCropped = try decodeInspect([
            "measured": true, "width": 1528, "height": 2030,
            "left": 100, "right": 100, "top": 52, "bottom": 64,
            "left_ratio": 50.0, "top_ratio": 44.8, "cropped_edge": "top",
        ])
        #expect(legacyCropped.measured && !legacyCropped.canProjectGuides)
        #expect(saved66.checkedOverlay(legacyCropped) == nil)
        #expect(saved66.overlayNotice(for: legacyCropped)?.contains("clipped on the top edge") == true)

        let legacyFramedInferred = try decodeInspect([
            "measured": true, "width": 770, "height": 880,
            "framed": true, "inferred_edge": "top",
            "left": 30, "right": 30, "top": 215, "bottom": 35,
            "left_ratio": 50.0, "top_ratio": 50.0,
        ])
        #expect(legacyFramedInferred.measured && legacyFramedInferred.hasFabricatedBorders && !legacyFramedInferred.canProjectGuides)
        #expect(saved50.checkedOverlay(legacyFramedInferred) == nil)
        #expect(saved50.overlayNotice(for: legacyFramedInferred)?.contains("estimated") == true)
    }

    @Test("inspectOverlayKey invalidates on scale, backing, and mutable hold fields; same-pass rescan_blocked keeps genuine centering")
    func inspectOverlayKeyScaleBackingAndHoldInvalidation() throws {
        let baseFields: [String: Any] = [
            "card_id": "F63-1", "front_file": "images/f.jpg", "back_file": "images/b.jpg",
            "dpi": "300", "card_size": "standard", "capture_source": "scanner",
            "backing_sites": "missing", "merged_corner_sites": "front top-left",
            "centering_left_right": "50/50", "centering_top_bottom": "50/50", "centering_worst": "50",
            "centring_grade": "10", "corners_seen": "4", "back_corners_seen": "4",
            "grade_review": ["ai_paused": true, "action": "inspect", "front_corners": 4, "back_corners": 4, "dpi": 300],
        ]
        let base = try card(baseFields)
        #expect(base.currentCentering == nil && base.canInspectFrontOverlay(hasLinkedScans: true))
        let baseKey = base.inspectOverlayKey(hasLinkedScans: true)

        // Every mutable scale, backing, centering, original-page, link, or hold field must invalidate inspectOverlayKey.
        let allSites = "front top-left|front top-right|front bottom-left|front bottom-right|back top-left|back top-right|back bottom-left|back bottom-right"
        let mutations: [[String: Any]] = [
            ["dpi": "600"],
            ["card_size": "mini"],
            ["capture_source": "photo"],
            ["backing_sites": allSites],
            ["backing_review": "back bottom-left"],
            ["backing_conflicts": "front centering"],
            ["front_original": "orig/front.tif"],
            ["back_original": "orig/back.tif"],
            ["load_id": "load-2"],
            ["duplicate": "rescan"],
            ["same_as": "F63-0"],
            ["edge_review": "front top edge"],
            ["corner_tip_review": "front top-left corner"],
            ["centering_left_right": "52/48"],
            ["centering_top_bottom": "60/40"],
            ["centering_worst": "60"],
            ["centring_grade": "9"],
            ["corners_seen": "3"],
            ["back_corners_seen": "3"],
            ["feed_cut_before_edit": "cut"],
            ["repeated_margin_review": "yes"],
            ["backing_clearance_review": "yes"],
            ["submission_evidence_review": "yes"],
            ["grade_review": ["ai_paused": true, "action": "inspect", "front_corners": 3, "back_corners": 4, "dpi": 300]],
            ["grade_review": ["ai_paused": true, "action": "inspect", "front_corners": 4, "back_corners": 4, "dpi": 600]],
        ]
        for change in mutations {
            var updated = baseFields
            updated.merge(change) { _, new in new }
            let mutated = try card(updated)
            #expect(mutated.inspectOverlayKey(hasLinkedScans: true) != baseKey)
        }

        // Unrelated metadata edits still preserve the key.
        var unrelated = base
        unrelated.triage = "submit"
        unrelated.player = "WILLIE MAYS"
        unrelated.ownGrade = "8"
        #expect(unrelated.inspectOverlayKey(hasLinkedScans: true) == baseKey)

        // Projection holds and invalid backing pages withhold centering; genuine same-pass rescan_blocked copies preserve it.
        for holdKey in ["repeated_margin_review", "backing_clearance_review", "submission_evidence_review"] {
            let held = try card([holdKey: "yes", "centring_grade": "10"])
            #expect(held.aiGradingPaused && held.currentCentering == nil && !held.canInspectFrontOverlay())
        }
        for badBacking in [#"{"paired":false,"dpi":600}"#, #"{"paired":true,"dpi":300}"#,
                           #"{"paired":true,"dpi":600,"issue":"padding"}"#, "{"] {
            let held = try card(["dpi": "600", "front_backing": badBacking, "centring_grade": "10"])
            #expect(held.currentCentering == nil)
        }
        let validBacked = try card([
            "dpi": "600", "front_backing": #"{"paired":true,"dpi":600,"cut":false}"#,
            "backing_sites": allSites, "centring_grade": "10",
            "rescan_blocked": "Same feeder pass. Keep separate.",
        ])
        #expect(!validBacked.aiGradingPaused && validBacked.currentCentering?.label == "46/54 · 51/49")
    }

    @Test("InspectOverlaySession clears geometry during change/reload and never restores stale results after success or failure")
    func overlaySessionClearsAndRejectsStaleResults() throws {
        let cardA = try card([
            "card_id": "A", "dpi": "300", "card_size": "standard",
            "centering_left_right": "50/50", "centering_top_bottom": "50/50", "centering_worst": "50",
        ])
        let cardAChanged = try card([
            "card_id": "A", "dpi": "600", "card_size": "mini",
            "centering_left_right": "50/50", "centering_top_bottom": "50/50", "centering_worst": "50",
        ])
        let cardB = try card([
            "card_id": "B", "dpi": "300",
            "centering_left_right": "50/50", "centering_top_bottom": "50/50", "centering_worst": "50",
        ])
        let geom1 = try decodeInspect([
            "measured": true, "observed_borders": true, "width": 1528, "height": 2128,
            "left": 100, "right": 100, "top": 100, "bottom": 100,
            "left_right": "50/50", "top_bottom": "50/50", "left_ratio": 50.0, "top_ratio": 50.0,
        ])
        let geom2 = try decodeInspect([
            "measured": true, "observed_borders": true, "width": 1528, "height": 2128,
            "left": 110, "right": 110, "top": 110, "bottom": 110,
            "left_right": "50/50", "top_bottom": "50/50", "left_ratio": 50.0, "top_ratio": 50.0,
        ])

        var session = InspectOverlaySession()
        func begin(_ id: String, _ key: [String], canInspect: Bool = true) throws -> InspectOverlaySession.Request {
            let pending = session.beginLoad(cardID: id, key: key, canInspect: canInspect)
            return try #require(pending)
        }
        func finish(
            _ request: InspectOverlaySession.Request,
            _ geometry: CardInspectGeometry?,
            _ key: [String],
            _ card: Card?
        ) -> InspectOverlaySession.Completion {
            session.finish(request, geometry: geometry, currentKey: key, card: card)
        }

        let keyA1 = cardA.inspectOverlayKey(hasLinkedScans: false)
        let req1 = try begin("A", keyA1)
        #expect(session.verifiedOverlay(for: cardA, currentKey: keyA1) == nil)
        #expect(finish(req1, geom1, keyA1, cardA) == .approved(geom1))
        #expect(session.verifiedOverlay(for: cardA, currentKey: keyA1) == geom1)

        // 1. Key change (e.g. dpi/card_size updated) immediately hides old geometry even before invalidate().
        let keyA2 = cardAChanged.inspectOverlayKey(hasLinkedScans: false)
        #expect(keyA2 != keyA1)
        #expect(session.verifiedOverlay(for: cardAChanged, currentKey: keyA2) == nil)
        let req2 = try begin("A", keyA2)
        // Stale response for old key cannot overwrite active load.
        #expect(finish(req1, geom1, keyA2, cardAChanged) == .ignored)
        #expect(session.verifiedOverlay(for: cardAChanged, currentKey: keyA2) == nil)

        // 2. reloadGeometry on same key clears old geometry synchronously, supersedes in-flight request,
        //    and on failure (nil) never restores prior geometry — even when an older request finishes late.
        #expect(finish(req2, geom2, keyA2, cardAChanged) == .approved(geom2))
        #expect(session.verifiedOverlay(for: cardAChanged, currentKey: keyA2) == geom2)
        let slowReload = try begin("A", keyA2)
        #expect(session.verifiedOverlay(for: cardAChanged, currentKey: keyA2) == nil)
        let newerReload = try begin("A", keyA2)
        #expect(finish(newerReload, nil, keyA2, cardAChanged) == .unavailable)
        #expect(session.verifiedOverlay(for: cardAChanged, currentKey: keyA2) == nil)
        // Late success from superseded request MUST be ignored and MUST NOT restore geom1/geom2!
        #expect(finish(slowReload, geom1, keyA2, cardAChanged) == .ignored)
        #expect(session.verifiedOverlay(for: cardAChanged, currentKey: keyA2) == nil)

        // 3. Newer reload succeeds, then late superseded request completes (success or failure) -> ignored, newer stays intact!
        let slowReload2 = try begin("A", keyA2)
        let newerReload2 = try begin("A", keyA2)
        #expect(finish(newerReload2, geom2, keyA2, cardAChanged) == .approved(geom2))
        #expect(finish(slowReload2, geom1, keyA2, cardAChanged) == .ignored)
        #expect(finish(slowReload2, nil, keyA2, cardAChanged) == .ignored)
        #expect(session.verifiedOverlay(for: cardAChanged, currentKey: keyA2) == geom2)

        // 4. Navigating A -> B -> A (same keyA1!) still rejects late response from visit 1.
        let visit1 = try begin("A", keyA1)
        let keyB = cardB.inspectOverlayKey(hasLinkedScans: false)
        _ = try begin("B", keyB)
        let visit2 = try begin("A", keyA1)
        #expect(finish(visit1, geom1, keyA1, cardA) == .ignored)
        #expect(session.verifiedOverlay(for: cardA, currentKey: keyA1) == nil)
        #expect(finish(visit2, geom2, keyA1, cardA) == .approved(geom2))
        #expect(session.verifiedOverlay(for: cardA, currentKey: keyA1) == geom2)

        // 5. Synchronous invalidate during change clears geometry immediately and invalidates active requests.
        let duringChange = try begin("A", keyA1)
        session.invalidate(for: keyA1)
        #expect(finish(duringChange, geom1, keyA1, cardA) == .ignored)
        #expect(session.verifiedOverlay(for: cardA, currentKey: keyA1) == nil)
    }
}
