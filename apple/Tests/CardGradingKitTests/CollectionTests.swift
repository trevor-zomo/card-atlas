import CoreGraphics
import Foundation
import ImageIO
import Testing
import UniformTypeIdentifiers
@testable import CardGradingKit

@Suite("Library work, edits and capture review")
struct CollectionTests {
    @Test("A pending linked result can be kept but cannot offer a stale grade")
    func linkedMeasurementHold() throws {
        let json = """
        {"card_id":"A1","batch":"Box","player":"","old":8,"new":10,"reason":"Check the border",
         "previous_reason":"Observed","level":"high","old_front":"4","old_back":"4","front":"4","back":"4",
         "state":"pending","locations":[]}
        """
        let decoder = JSONDecoder()
        let normal = try decoder.decode(MeasurementChange.self, from: Data(json.utf8))
        #expect(normal.canApply && normal.limits.contains("Proposed 10"))
        let text = json.dropLast() + #","remeasure":true}"#
        let stale = try decoder.decode(MeasurementChange.self, from: Data(text.utf8))
        #expect(!stale.canApply && stale.limits == "Measure again")
        #expect(stale.result.reason == "Check the border")
        #expect(stale.result.facts == "Saved measurements unchanged" && stale.result.more.isEmpty)
        let held = json.dropLast() + #","keep_only":true}"#
        let earlier = try decoder.decode(MeasurementChange.self, from: Data(held.utf8))
        #expect(!earlier.canApply && earlier.limits == "Check earlier findings")
        #expect(earlier.result.reason == "Check the border" && earlier.result.more.isEmpty)
    }

    @Test("Set search, progress and number filters agree across collection views")
    func setBrowse() throws {
        let sets = try JSONDecoder().decode([SetInventory].self, from: Data("""
        [{"year":"1968","brand":"TCG","cards":"","have":1,"value":60},
         {"year":"1975","brand":"O-PEE-CHEE","cards":300,"have":41,"value":25,"doubles":{"58A":3},
          "missing":[{"card_number":"58","player":"DAVE FROST"},{"card_number":"#58A","player":"NOLAN RYAN"}]},
         {"year":"1981","brand":"FLEER","cards":40,"have":38,"value":30}]
        """.utf8))
        #expect(SetInventory.browse(sets).first?.year == "1975")
        #expect(SetInventory.browse(sets, order: .year).first?.displayTitle == "1968 TCG")
        #expect(SetInventory.browse(sets, order: .value).first?.year == "1968")
        #expect(SetInventory.browse(sets, order: .progress).first?.year == "1981")
        let match = try #require(SetInventory.browse(sets, search: "o pee chee 75").first)
        #expect(match.displayTitle == "1975 O-Pee-Chee" && match.extraCopiesCount == 2)
        let missing = match.missingCards(matching: "#58a ryan")
        #expect(MissingCard.plainText(missing) == "#58A  Nolan Ryan")
        #expect(MissingCard.csv(missing) == "card_number,player\n\"#58A\",\"NOLAN RYAN\"\n")
        #expect(match.missingCards(matching: "#58").count == 1)
        #expect(match.missingCards(matching: "#58b").isEmpty)
        let filter = ActiveSetFilter(year: match.year, brand: match.brand, name: match.displayTitle, cardNumbers: ["#58a"])
        let card = Card(cardId: "C", year: "1975", brand: "O PEE CHEE", cardNumber: "58A")
        #expect(filter.matches(card))
    }

    @Test("Older measurements stay within the selected box even across saved snapshots")
    func previewScope() throws {
        let data = Data(#"{"stale_measurements":12,"stale_by_batch":{"A":8,"B":4}}"#.utf8)
        let active = try JSONDecoder().decode(AppState.self, from: data)
        let stored = try JSONDecoder().decode(AppState.self, from: JSONEncoder().encode(active))
        #expect(stored.olderMeasurementCount(batch: "A") == 8)
        #expect(stored.olderMeasurementCount(batch: "C") == 0)
        #expect(stored.olderMeasurementCount(batch: "") == 12)
        #expect(MeasurementScope.stale(batch: "B").parameters == ["scope":"stale","batch":"B"])
        #expect(MeasurementScope.stale.parameters == ["scope":"stale"])
    }

    private func state(_ key: String = "mac", count: Int = 1, extra: String = "") throws -> AppState {
        let json = """
        {"library":"my_cards","home":{"source":{"key":"\(key)","label":"Mac","host":"Office","name":"my_cards"},
          "tasks":[\(extra){"kind":"suggested","count":1,"card_id":"A"},{"kind":"review","count":1,"card_id":"B"},
                   {"kind":"pairs","count":1,"card_id":"C"}],"batch":"box","recent":["A","B"],
          "boxes":[{"batch":"box","identified":8,"total":10}]},
         "cards":[{"card_id":"A","batch":"box","scanned_at":"today","front_file":"f.jpg","back_file":"b.jpg",
                   "edit_version":"old"}],
         "activity":{"cursor":\(count),"added":\(count+3),"edits":\(count),"items":[]},
         "scan_repairs":[{"card_id":"C","kind":"pair","reason":"Different names"},
                         {"card_id":"D","kind":"missing","reason":"No back"}],
         "identity_queue":{"confirmed":8,"items":[
            {"card_id":"A","version":"a","status":"suggested","read":true,"can_read":true},
            {"card_id":"B","version":"b","status":"review","read":true,"can_read":true},
            {"card_id":"C","version":"c","status":"review","read":true,"can_read":true,"check_pair":true}]}}
        """
        return try JSONDecoder().decode(AppState.self, from: Data(json.utf8))
    }

    @Test("Cleanup survives offline caching, groups checks and preserves a running rescan")
    func cleanup() throws {
        let json = """
        {"active":true,"total":5,"skipped":1,"remaining":3,"added":2,"version":"pass",
         "counts":{"pair":1,"identity":1,"rescan":1},
         "current":{"card_id":"C","kind":"pair","reason":"Check the pair",
            "clue":{"year":"1971","brand":"TOPPS","card_number":"54A","player":"N.L. RBI LEADERS"},
            "scan":{"card_id":"C","front_file":"front.jpg","back_file":"back.jpg","front_name":"ONE",
                    "back_name":"TWO","number":"54","version":"revision","front_rotation":0,"back_rotation":90,
                    "manual":false,"place":3,"total":6,"warning":"Compare them"}}}
        """
        var library = try state()
        library.home?.cleanup = try JSONDecoder().decode(CleanupPass.self, from: Data(json.utf8))
        let cached = try JSONDecoder().decode(AppState.self, from: JSONEncoder().encode(library))
        let home = try #require(cached.home)
        let pass = try #require(home.cleanup)
        #expect(pass.current?.scan.backRotation == 90)
        let clue = try #require(pass.current?.clue)
        #expect(clue.setAndNumber == "1971 Topps #54A")
        #expect(CardLogic.nice(clue.player) == "N.L. RBI Leaders")
        #expect(pass.summary == "1 flagged pair · 1 uncertain identity · 1 urgent rescan")
        #expect(pass.title == "3 cards left in cleanup" && pass.offList == 1)
        let actions = home.actions(resuming: "A", queue: cached.identityQueue)
        #expect(actions.map(\.kind) == ["cleanup","suggested"] && actions.first?.cardID == "C")
        var session = try state(extra: #"{"kind":"session","count":1,"card_id":"A"},"#)
        session.home?.cleanup = pass
        #expect(session.home?.actions(resuming: nil, queue: cached.identityQueue).first?.kind == "session")
        #expect(try state().home?.cleanup == nil)
    }

    @Test("Each library remembers the previous visit, without moving the baseline on every refresh")
    @MainActor func visits() throws {
        let suite = "CollectionVisit.\(UUID())"
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        var store = AppStore(userDefaults: defaults)
        store.state = try state()
        let legacy = "IdentityReview.\(store.serverURLString).\(store.state.library)"
        defaults.set("C", forKey: legacy)
        store.noteLibraryVisit()
        #expect(store.resumedIdentityID == "C" && defaults.string(forKey: legacy) == nil)
        #expect(store.visitSummary.isEmpty)
        store.rememberIdentity("B")
        store = AppStore(userDefaults: defaults)
        store.state = try state(count: 3)
        store.noteLibraryVisit()
        #expect(store.visitSummary == "Since your last visit · 2 cards added · 2 changes")
        #expect(store.homeActions.first?.cardID == "B")
        store.state = try state(count: 4)
        store.noteLibraryVisit()
        #expect(store.visitSummary == "Since your last visit · 2 cards added · 2 changes")
        store.state = try state("nas", count: 6)
        store.noteLibraryVisit()
        #expect(store.visitSummary.isEmpty && store.resumedIdentityID.isEmpty)
        #expect(store.homeActions.first?.cardID == "A")
        #expect(store.repairs(kind: "pair").map(\.id) == ["C"])
        #expect(store.repairs(kind: "quality").map(\.id) == ["D"])
        store.rememberIdentity("C")
        #expect(store.homeActions.first?.kind == "pairs")
        store.state = try state("nas", extra: #"{"kind":"session","count":1,"card_id":"A"},"#)
        #expect(store.homeActions.first?.kind == "session")
        store.state = try state("nas", extra: #"{"kind":"matches","count":1,"card_id":"A"},"#)
        #expect(store.homeActions.first?.kind == "matches")
    }

    @Test("Repair and undo select the correct cached faces and corners, even with identical paths")
    @MainActor func revision() throws {
        // Changing libraries clears the persisted device selection. Keep that write in the fixture.
        let suite = "CollectionRevision.\(UUID())"
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        let store = AppStore(userDefaults: defaults)
        store.state = try state()
        let first = store.imageCacheKey("f.jpg")
        let corner = try #require(CornerPosition.allCases.first)
        let firstCorner = store.cornerCacheKey(cardId: "A", side: "front", corner: corner)
        store.state = try state("new-mount")
        #expect(store.imageCacheKey("f.jpg") != first)
        #expect(store.cornerCacheKey(cardId: "A", side: "front", corner: corner) != firstCorner)
        store.state = try state()
        store.state.cards[0].imageRevision = "repair"
        #expect(store.imageCacheKey("f.jpg") != first)
        #expect(store.cornerCacheKey(cardId: "A", side: "front", corner: corner) != firstCorner)
        let data = try JSONEncoder().encode(store.state)
        let copy = try JSONDecoder().decode(AppState.self, from: data)
        #expect(copy.cards.first?.editVersion == "old" && copy.cards.first?.imageRevision == "repair")
        #expect(copy.home == store.state.home && copy.scanRepairs == store.state.scanRepairs)
        #expect(copy.recentActivity == store.state.recentActivity)
        store.state.cards[0].imageRevision = ""
        #expect(store.imageCacheKey("f.jpg") == first)
        #expect(store.cornerCacheKey(cardId: "A", side: "front", corner: corner) == firstCorner)
        let legacy = try JSONDecoder().decode(AppState.self, from: Data(#"{"cards":[{"card_id":"OLD"}]}"#.utf8))
        #expect(legacy.home == nil && legacy.recentActivity == nil && legacy.scanRepairs == nil)
        #expect(legacy.cards.first?.editVersion == nil)
    }

    @Test("Cut review survives caching and keeps a personal grade distinct from automated grades")
    func physicalCutReview() throws {
        let data = Data(#"{"card_id":"A","miscut":"review","ai_grade":"9","scan_grade":"8","front_file":"a.jpg"}"#.utf8)
        let decoded = try JSONDecoder().decode(Card.self, from: data)
        var card = try JSONDecoder().decode(Card.self, from: JSONEncoder().encode(decoded))
        #expect(card.hasCutFlag && card.miscut == "review")
        #expect(card.review.grade == nil && CardLogic.primaryGrade(of: card) == nil)
        #expect(card.gradeAction(expanded: false) == nil)
        #expect(card.gradeAction(expanded: true) == .inspect)
        var draft = CardEditDraft(card)
        draft.values.miscut = "marked"
        #expect(draft.edits.map(\.id) == ["miscut"])
        #expect(!draft.needsPairReview)
        card.ownGrade = "4"
        #expect(card.review.source == .owner && CardLogic.primaryGrade(of: card) == 4)
        let old = try JSONDecoder().decode(Card.self, from: Data(#"{"card_id":"legacy","category":"Error card"}"#.utf8))
        #expect(!old.hasCutFlag && old.miscut.isEmpty)
    }

    @Test("Pair verification merges the typed identity with the reading and keeps unrelated edits")
    func draftDuringReview() {
        var initial = Card(cardId: "A")
        initial.editVersion = "v1"
        var draft = CardEditDraft(initial)
        draft.values.note = "My binder"
        #expect(!draft.needsPairReview)
        draft.values.player = " ELLIS "
        draft.values.pricePsa7 = "18"
        let fields = IdentityFields(year: "1971", brand: "TOPPS", number: "12", player: "Typo")
        #expect(draft.needsPairReview && draft.identity(over: fields)?.player == "ELLIS")
        #expect(draft.identity(over: fields)?.number == "12")
        var saved = initial
        saved.player = "ELLIS"
        saved.priceUngraded = "3.25"
        saved.editVersion = "v2"
        let needsComparison = draft.confirmed(saved)
        #expect(!needsComparison)
        #expect(draft.card.editVersion == "v2" && draft.values.priceUngraded == "3.25")
        #expect(!draft.needsPairReview && draft.edits.map(\.id) == ["note", "price_psa7"])
        saved.note = "Other device"
        let changed = draft.confirmed(saved)
        #expect(changed)
        #expect(draft.values.note == "My binder" && draft.card.note == "Other device")
    }

    @Test("Exchange and replacement use the same pairs in the preview and on-device read")
    func proposedScans() throws {
        func scan(_ id: String, paths: String = "") throws -> RepairScan {
            let json = """
            {"card_id":"\(id)",\(paths)"version":"v","place":1,"total":3,"manual":false,"warning":"",
             "front_name":"","back_name":"","number":"","front_rotation":0,"back_rotation":180}
            """
            return try JSONDecoder().decode(RepairScan.self, from: Data(json.utf8))
        }
        let a = try scan("A", paths: #""front_file":"","back_file":"new.jpg","image_revision":"r2","#)
        let b = try scan("B")
        let stale = Card(cardId: "A", frontFile: "old.jpg")
        #expect(a.path(.back, fallback: stale) == "new.jpg" && a.imageRevision == "r2")
        #expect(a.path(.front, fallback: stale).isEmpty)
        #expect(b.path(.back, fallback: Card(cardId: "B", backFile: "legacy.jpg")) == "legacy.jpg")
        for side in RepairSide.allCases {
            let other: RepairSide = side == .front ? .back : .front
            let swap = RepairRequest(card: a, side: side, source: .exchange(b))
            #expect(swap.scans.map(\.id) == ["A", "B"])
            #expect(swap.original(for: a, side: other)?.id == a.id)
            #expect(swap.original(for: b, side: other)?.id == b.id)
            #expect(swap.original(for: a, side: side)?.id == b.id)
            #expect(swap.original(for: b, side: side)?.id == a.id)
            let retake = RepairRequest(card: a, side: side, source: .replacement(Data([17])))
            #expect(retake.scans.count == 1)
            #expect(retake.original(for: a, side: other)?.id == a.id)
            #expect(retake.original(for: a, side: side) == nil)
        }
    }

    @Test("A paused scan is recognizable in the activity strip and a retry is bound to its token")
    func review() throws {
        let json = """
        {"number":20,"lane":"scan","kind":"scan","state":"running","step":"review","cancellable":true,
        "quality_review":{"token":"unique","total":2,"items":[{"index":2,"issues":[
          {"code":"edge","side":"back","title":"Check the edges","advice":"Feed card flat.","card_id":""}]}]}}
        """
        let job = try JSONDecoder().decode(JobStatus.self, from: Data(json.utf8))
        #expect(job.qualityReview?.id == "unique" && job.qualityReview?.items.first?.issues.first?.side == "back")
        let row = try #require(Activity.scannerRow(job: job))
        #expect(row.title == "Paused before adding" && row.detail.contains("1 of 2 cards"))
        #expect(!row.actions.contains(.stop))
    }

    private func image(_ style: String) throws -> Data {
        let context = try #require(CGContext(data: nil, width: 300, height: 420, bitsPerComponent: 8,
            bytesPerRow: 1200, space: CGColorSpaceCreateDeviceRGB(), bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue))
        context.setFillColor(gray: 0.2, alpha: 1)
        context.fill(CGRect(x: 0, y: 0, width: 300, height: 420))
        if style != "blur" {
            context.setFillColor(gray: 0.75, alpha: 1)
            for y in stride(from: 30, to: 380, by: 8) {
                context.fill(CGRect(x: 40, y: y, width: 220, height: 2))
            }
        }
        if style == "glare" || style == "table" {
            context.setFillColor(gray: 1, alpha: 1)
            context.fill(CGRect(x: 75, y: 160, width: 150, height: 100))
            if style == "table" {
                context.setFillColor(gray: 0, alpha: 1)
                for y in stride(from: 178, to: 250, by: 8) {
                    context.fill(CGRect(x: 84, y: y, width: 130, height: 3))
                }
            }
        }
        if style == "reflection" || style == "shirt" || style == "shaded shirt" {
            context.setFillColor(gray: 1, alpha: 1)
            context.translateBy(x: 150, y: 210)
            context.rotate(by: .pi / 5)
            if style == "reflection" {
                context.fill(CGRect(x: -110, y: -8, width: 220, height: 16))
            } else {
                let sleeve = [CGPoint(x: -85, y: -35), CGPoint(x: 85, y: -10), CGPoint(x: 85, y: 10), CGPoint(x: -85, y: 35)]
                if style == "shaded shirt" {
                    context.setStrokeColor(gray: 0.67, alpha: 1)
                    context.setLineWidth(20)
                    context.addLines(between: sleeve)
                    context.closePath()
                    context.strokePath()
                }
                context.addLines(between: sleeve)
                context.fillPath()
            }
        }
        if style == "corner" {
            context.setFillColor(gray: 1, alpha: 1)
            context.fill(CGRect(x: 0, y: 0, width: 22, height: 22))
        }
        if style == "cut" {
            context.setFillColor(gray: 1, alpha: 1)
            context.addLines(between: [.zero, CGPoint(x: 60, y: 0), CGPoint(x: 0, y: 60)])
            context.fillPath()
        }
        if style == "lines" {
            context.setFillColor(gray: 1, alpha: 1)
            for x in stride(from: 90, to: 220, by: 20) { context.fill(CGRect(x: x, y: 60, width: 4, height: 300)) }
        }
        if style == "margins" {
            context.setFillColor(gray: 0.93, alpha: 1)
            for x in [0, 222] { context.fill(CGRect(x: x, y: 0, width: 78, height: 420)) }
        }
        // How far the light of a lamp reaches, and how much wider than high it is
        let lamps: [String: (CGFloat, CGFloat)] = ["lamp": (110, 1), "margins": (100, 2.4), "lines": (110, 1), "ball": (60, 1)]
        if let (reach, width) = lamps[style] {
            let parts: [CGFloat] = [1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 0]
            let light = try #require(CGGradient(colorSpace: CGColorSpaceCreateDeviceRGB(), colorComponents: parts,
                                                locations: [0, 0.5, 1], count: 3))
            context.translateBy(x: 150, y: 210)
            context.scaleBy(x: width, y: 1)
            context.drawRadialGradient(light, startCenter: .zero, startRadius: 0, endCenter: .zero, endRadius: reach, options: [])
        }
        // Brightness and width of what lies around a white panel, from the outside to the panel
        let panels: [String: [(CGFloat, Int)]] = ["panel": [(0.95, 60), (0.1, 5), (1, 0)],
                                                  "frame": [(0.1, 14), (0.95, 7), (1, 0)], "paper": [(0.95, 60), (1, 0)]]
        for (gray, edge) in panels[style] ?? [] {
            context.setFillColor(gray: gray, alpha: 1)
            context.fill(CGRect(x: 75 - edge, y: 160 - edge, width: 150 + 2 * edge, height: 100 + 2 * edge))
        }
        let data = NSMutableData()
        let dest = try #require(CGImageDestinationCreateWithData(data, UTType.png.identifier as CFString, 1, nil))
        CGImageDestinationAddImage(dest, try #require(context.makeImage()), nil)
        #expect(CGImageDestinationFinalize(dest))
        return data as Data
    }

    @Test("Offline glare checks detect diagonal reflections and ignore a tapered uniform")
    func diagonalGlare() throws {
        let card = try CapturedCard(front: image("shirt"), back: image("reflection"))
        let still = try #require(CardPhoto.jpeg(try image("reflection")))
        #expect(CardPhoto.check(still, side: .back).contains { $0.code == "glare" && $0.side == "back" })
        let printed = try #require(CardPhoto.jpeg(try image("table")))
        #expect(!CardPhoto.check(printed, side: .front).contains { $0.code == "glare" })
        let issues = LocalCaptureQuality.report([card], secondLook: false).items[0].issues
        #expect(issues.filter { $0.code == "glare" }.map(\.side) == ["back"])
    }

    @Test("A lamp's light over the print and a large missing corner are noticed, white that is printed is not",
          arguments: [("sharp", []), ("lamp", ["glare"]), ("margins", ["glare"]), ("lines", ["glare"]), ("cut", ["corner"]),
                      ("ball", []), ("panel", []), ("frame", []), ("paper", []), ("shaded shirt", [])] as [(String, [String])])
    func lampAndLargeCorner(_ style: String, expected: [String]) throws {
        #expect(LocalCaptureQuality.inspect(try image(style), side: "front").map(\.code) == expected)
    }

    @Test("Offline warnings distinguish printed statistics from glare and never remove cards")
    func photoChecks() throws {
        let clean = try image("sharp")
        let cards = try [CapturedCard(front: clean, back: clean),
                         CapturedCard(front: clean, back: image("glare")),
                         CapturedCard(front: image("blur"), back: image("corner")),
                         CapturedCard(front: image("table"))]
        let result = LocalCaptureQuality.report(cards, secondLook: false)
        #expect(result.items.count == 4)
        #expect(result.items[0].issues.map(\.code) == ["pair"])
        #expect(result.items[1].issues.map(\.code) == ["glare", "duplicate"])
        #expect(result.items[2].issues.map(\.code) == ["blur", "corner"])
        #expect(result.items[3].issues.isEmpty)
        #expect(result.flagged.map(\.index) == [1, 2, 3])
        let second = LocalCaptureQuality.report(cards, secondLook: true)
        #expect(second.items[1].issues.map(\.code) == ["glare"])
    }
}
