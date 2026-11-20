import Foundation
import Testing
@testable import CardGradingKit

@Suite("CardGradingKit", .serialized)
struct CardGradingKitTests {
    @Test("Decodes live /api/state JSON quirks (empty strings, string/int position, set cards)")
    func flexibleAppStateDecoding() throws {
        let json = """
        {
          "library": "/tmp/my_cards",
          "cards": [
            {
              "card_id": "box01-0001",
              "batch": "box01",
              "position": "1",
              "front_file": "images/box01/box01-0001_front.jpg",
              "back_file": "images/box01/box01-0001_back.jpg",
              "dpi": "300",
              "status": "ok",
              "note": "",
              "scanned_at": "2026-11-19T12:00:00",
              "sides": "checked",
              "same_as": "",
              "duplicate": "",
              "own_grade": "",
              "value": "",
              "rarity": "",
              "category": "",
              "kept_apart": "",
              "centering_left_right": "48/52",
              "centering_top_bottom": "50/50",
              "centering_worst": "52",
              "price_ungraded": "12.00",
              "price_psa8": "30.00",
              "price_psa9": "95.00",
              "price_psa10": "350.00",
              "price_product": "price guide: NOLAN RYAN #57",
              "card_code": "1981-FLEER-57-RYAN",
              "year": "1981",
              "brand": "FLEER",
              "card_number": "57",
              "player": "NOLAN RYAN",
              "team": "Astros",
              "player_position": "Pitcher",
              "identify_note": "",
              "read_by": "model",
              "alert": "",
              "condition_grade": "9",
              "condition_note": "",
              "corner_wear": "0.10",
              "border_marks": "0.0",
              "card_size": "standard",
              "scan_grade": "9",
              "judged_grade": "9",
              "judged_price": "95.00",
              "centring_grade": "10",
              "long_grade": "10",
              "long_price": "350.00",
              "set_aside": "sells for about $12 as it is",
              "load_place": 1,
              "load_size": 3
            },
            {
              "card_id": "box01-0002",
              "batch": "box01",
              "position": 2,
              "front_file": "",
              "back_file": "",
              "load_place": "",
              "load_size": ""
            }
          ],
          "settings": {"fee": 25.0, "min_gain": 50.0, "keep_value": 5.0, "auto": true, "notify": false},
          "sets": [
            {
              "year": "1969",
              "brand": "TCG",
              "cards": "",
              "have": 1,
              "copies": 1,
              "value": 0.0,
              "doubles": {},
              "unknown": [],
              "missing": []
            },
            {
              "year": "1981",
              "brand": "FLEER",
              "cards": 660,
              "have": 1,
              "copies": 2,
              "value": 12.0,
              "doubles": {"57": 2},
              "unknown": ["box01-0002"],
              "missing": [{"card_number": "1", "player": "PETE ROSE"}]
            }
          ],
          "price_db": {"sets": 16, "guide_rows": 11594, "checklist_rows": 11235, "psa8_rows": 76, "has_token": false, "last_import": ""},
          "job": {"number": 4, "name": "Identify", "state": "running", "message": "", "log": ["Reading 10 of 40 ..."], "cancellable": true},
          "scanner": true,
          "failed_scans": [{"name": "box02-20261119-100000", "pages": 6, "batch": "box02", "dpi": 300}],
          "defaults": {"resolution": 300, "url": "http://localhost:8001", "model": "card-reader"}
        }
        """
        let state = try JSONDecoder().decode(AppState.self, from: Data(json.utf8))
        #expect(state.cards.count == 2)
        #expect(state.cards[0].position == 1)
        #expect(state.cards[0].loadPlace == 1)
        #expect(state.cards[1].position == 2)
        #expect(state.cards[1].loadPlace == nil)

        #expect(state.sets.count == 2)
        #expect(state.sets[0].cardsCount == nil)
        #expect(state.sets[1].cardsCount == 660)
        #expect(state.sets[1].extraCopiesCount == 1)
        #expect(state.sets[1].displayTitle == "1981 Fleer")

        #expect(abs((state.job?.progressFraction ?? 0) - 0.25) < 0.001)
        #expect(state.failedScans.first?.dpi == 300)

        // Old snapshots lacking new opportunity/triage/PSA 6-7/AI/EV fields decode cleanly with defaults.
        #expect(state.cards[0].pricePsa6 == "")
        #expect(state.cards[0].pricePsa7 == "")
        #expect(state.cards[0].triage == "")
        #expect(state.cards[0].opportunityScore == 0)
        #expect(state.cards[0].opportunityReason == "")
        #expect(state.cards[0].scarcityTags.isEmpty)
        #expect(state.cards[0].variationHint == "")
        #expect(state.cards[0].upsideGrade == "")
        #expect(state.cards[0].upsidePrice == "")
        #expect(state.cards[0].evNet == nil)
        #expect(state.cards[0].evExpectedValue == nil)
        #expect(state.cards[0].evLikelyGrade == 0)
        #expect(state.cards[0].evProbProfitable == 0)
        #expect(state.cards[0].evDownsideRisk == 0)
        #expect(state.cards[0].evAction == "")
        #expect(state.cards[0].evActionReason == "")
        #expect(state.cards[0].gradeProbs.isEmpty)
        #expect(state.cards[0].aiInspected == false)
        #expect(state.cards[0].aiMode == "")
        #expect(state.cards[0].aiDefectsCount == 0)
        #expect(state.cards[0].aiSummary == "")
        #expect(state.cards[0].aiVariationStatus == "")
        #expect(state.cards[0].aiVariationEvidence == "")
        #expect(state.cards[0].aiInspectedAt == "")
        #expect(state.cards[0].hasSurfaceRelief == false)
    }

    @Test("Decodes new Card opportunity/triage/PSA 6-7 fields and CardInspectGeometry")
    func newModelsDecoding() throws {
        let cardJSON = """
        {
          "card_id": "box01-0099",
          "batch": "box01",
          "position": 99,
          "year": "1969",
          "brand": "TOPPS",
          "card_number": "260",
          "player": "REGGIE JACKSON",
          "price_ungraded": "45.00",
          "price_psa6": "180.00",
          "price_psa7": "340.00",
          "price_psa8": "780.00",
          "price_psa9": "3200.00",
          "triage": "submit",
          "opportunity_score": "88",
          "opportunity_reason": "HOF rookie with strong PSA 7/8 upside",
          "scarcity_tags": ["Rookie", "Hall of Fame"],
          "variation_hint": "Check white letter variation",
          "upside_grade": "8",
          "upside_price": "780.00",
          "judged_grade": "7",
          "judged_price": "340.00"
        }
        """
        let card = try JSONDecoder().decode(Card.self, from: Data(cardJSON.utf8))
        #expect(card.pricePsa6 == "180.00")
        #expect(card.pricePsa7 == "340.00")
        #expect(card.triage == "submit")
        #expect(CardLogic.triageStatus(of: card) == .submit)
        #expect(card.opportunityScore == 88)
        #expect(card.opportunityReason == "HOF rookie with strong PSA 7/8 upside")
        #expect(card.scarcityTags == ["Rookie", "Hall of Fame"])
        #expect(card.variationHint == "Check white letter variation")
        #expect(card.upsideGrade == "8")
        #expect(card.upsidePrice == "780.00")

        let measuredJSON = """
        {
          "measured": true,
          "width": 750,
          "height": 1050,
          "left": 36,
          "right": 39,
          "top": 42,
          "bottom": 42,
          "left_ratio": 0.48,
          "top_ratio": 0.50
        }
        """
        let measured = try JSONDecoder().decode(CardInspectGeometry.self, from: Data(measuredJSON.utf8))
        #expect(measured.measured == true)
        #expect(measured.width == 750)
        #expect(measured.height == 1050)
        #expect(measured.left == 36)
        #expect(measured.right == 39)
        #expect(measured.top == 42)
        #expect(measured.bottom == 42)
        #expect(abs(measured.leftRatio - 0.48) < 0.0001)
        #expect(abs(measured.topRatio - 0.50) < 0.0001)

        let unmeasuredJSON = """
        {"measured": false}
        """
        let unmeasured = try JSONDecoder().decode(CardInspectGeometry.self, from: Data(unmeasuredJSON.utf8))
        #expect(unmeasured.measured == false)
        #expect(unmeasured.width == 0)
        #expect(unmeasured.height == 0)
        #expect(unmeasured.left == 0)
        #expect(unmeasured.right == 0)
        #expect(unmeasured.top == 0)
        #expect(unmeasured.bottom == 0)
        #expect(unmeasured.leftRatio == 0)
        #expect(unmeasured.topRatio == 0)

        #expect(TriageStatus.allCases == [.none, .evaluate, .rescan600, .submit, .pass])
        #expect(TriageStatus.none.label == "None")
        #expect(TriageStatus.evaluate.label == "Evaluate")
        #expect(TriageStatus.rescan600.label == "Rescan 600")
        #expect(TriageStatus.submit.label == "PSA Submit")
        #expect(TriageStatus.pass.label == "Pass")
        for status in TriageStatus.allCases {
            #expect(!status.shortLabel.isEmpty)
            #expect(!status.systemImage.isEmpty)
            #expect(status.id == status.rawValue)
        }

        #expect(CornerPosition.allCases == [.tl, .tr, .bl, .br])
        #expect(CornerPosition.tl.label == "Top Left")
        #expect(CornerPosition.tr.label == "Top Right")
        #expect(CornerPosition.bl.label == "Bottom Left")
        #expect(CornerPosition.br.label == "Bottom Right")
        #expect(CornerPosition.allCases.map(\.shortLabel) == ["TL", "TR", "BL", "BR"])
    }

    @Test("ValueLadder, parseCenteringSplit, bestPricedGrade 6-10, and new filters/sorts")
    func valueLadderAndOpportunityLogic() {
        let settings = LibrarySettings(fee: 25, minGain: 50, keepValue: 5, auto: true, notify: true)

        // parseCenteringSplit
        let split48 = CardLogic.parseCenteringSplit("48/52")
        #expect(split48 != nil)
        #expect(abs((split48?.0 ?? 0) - 0.48) < 0.0001)
        #expect(abs((split48?.1 ?? 0) - 0.52) < 0.0001)

        let splitSpaces = CardLogic.parseCenteringSplit(" 50 / 50 ")
        #expect(abs((splitSpaces?.0 ?? 0) - 0.50) < 0.0001)
        #expect(abs((splitSpaces?.1 ?? 0) - 0.50) < 0.0001)

        #expect(CardLogic.parseCenteringSplit("") == nil)
        #expect(CardLogic.parseCenteringSplit("52") == nil)
        #expect(CardLogic.parseCenteringSplit("48/52/0") == nil)
        #expect(CardLogic.parseCenteringSplit("0/0") == nil)
        #expect(CardLogic.parseCenteringSplit("-5/105") == nil)

        // bestPricedGrade checks 10, 9, 8, 7, 6
        let psa6Only = Card(cardId: "p6", pricePsa6: "20.00")
        let psa7Only = Card(cardId: "p7", pricePsa6: "20.00", pricePsa7: "40.00")
        #expect(CardLogic.bestPricedGrade(psa6Only) == 6)
        #expect(CardLogic.hasAnyPrice(psa6Only))
        #expect(CardLogic.bestPricedGrade(psa7Only) == 7)

        // valueLadder
        let vintage = Card(
            cardId: "v1",
            scanGrade: "8",
            priceUngraded: "20.00",
            pricePsa6: "35.00",
            pricePsa7: "75.00",
            pricePsa8: "190.00",
            pricePsa9: "650.00",
            judgedGrade: "8",
            judgedPrice: "190.00",
            centringGrade: "9",
            upsideGrade: "9",
            upsidePrice: "650.00"
        )
        let ladder = CardLogic.valueLadder(for: vintage, settings: settings)
        #expect(ladder.map(\.label) == ["Raw", "PSA 6", "PSA 7", "PSA 8", "PSA 9"])
        #expect(ladder[0].grade == nil)
        #expect(ladder[0].netGain == nil)
        #expect(ladder[0].isAchievableByScan == true)

        #expect(ladder[1].grade == 6)
        #expect(ladder[1].netGain == -10.0) // 35 - (20 + 25)
        #expect(ladder[1].isAchievableByScan == true)

        #expect(ladder[3].grade == 8)
        #expect(ladder[3].netGain == 145.0) // 190 - 45
        #expect(ladder[3].isJudgedTarget == true)
        #expect(ladder[3].isUpsideTarget == false)
        #expect(ladder[3].isAchievableByScan == true)

        #expect(ladder[4].grade == 9)
        #expect(ladder[4].netGain == 605.0)
        #expect(ladder[4].isJudgedTarget == false)
        #expect(ladder[4].isUpsideTarget == true)
        #expect(ladder[4].isAchievableByScan == false) // scanGrade is 8

        let emptyLadder = CardLogic.valueLadder(for: Card(cardId: "empty"), settings: settings)
        #expect(emptyLadder.isEmpty)

        // New filters and opportunity sort
        let highSp = Card(
            cardId: "c1",
            priceUngraded: "15.00",
            triage: "submit",
            opportunityScore: 65,
            scarcityTags: ["High Series SP"]
        )
        let rookieHof = Card(
            cardId: "c2",
            priceUngraded: "40.00",
            triage: "rescan_600",
            opportunityScore: 85,
            scarcityTags: ["Rookie", "Hall of Fame"]
        )
        let errCard = Card(
            cardId: "c3",
            priceUngraded: "8.00",
            triage: "evaluate",
            opportunityScore: 65,
            scarcityTags: ["Variation / Error"],
            variationHint: "Yellow letters error"
        )
        let common = Card(
            cardId: "c4",
            priceUngraded: "1.00",
            triage: "pass",
            opportunityScore: 10
        )
        let rescanSubmit = Card(
            cardId: "c5",
            duplicate: "rescan",
            triage: "submit",
            opportunityScore: 99,
            scarcityTags: ["Rookie"]
        )
        let deck = [common, errCard, highSp, rookieHof, rescanSubmit]

        let opp = CardLogic.filterAndSort(
            cards: deck, search: "", batch: "", filter: .opportunities, sort: .opportunity, activeSet: nil, settings: settings
        )
        #expect(opp.map(\.cardId) == ["c2", "c1", "c3"]) // 85, then 65 ($15) before 65 ($8); rescan excluded

        let submit = CardLogic.filterAndSort(
            cards: deck, search: "", batch: "", filter: .submitQueue, sort: .scan, activeSet: nil, settings: settings
        )
        #expect(submit.map(\.cardId) == ["c1"])

        let rescanQ = CardLogic.filterAndSort(
            cards: deck, search: "", batch: "", filter: .rescanQueue, sort: .scan, activeSet: nil, settings: settings
        )
        #expect(rescanQ.map(\.cardId) == ["c2"])

        let highSeries = CardLogic.filterAndSort(
            cards: deck, search: "", batch: "", filter: .highSeries, sort: .scan, activeSet: nil, settings: settings
        )
        #expect(highSeries.map(\.cardId) == ["c1"])

        let rookies = CardLogic.filterAndSort(
            cards: deck, search: "", batch: "", filter: .rookiesAndHOF, sort: .scan, activeSet: nil, settings: settings
        )
        #expect(rookies.map(\.cardId) == ["c2"])

        let variations = CardLogic.filterAndSort(
            cards: deck, search: "", batch: "", filter: .variations, sort: .scan, activeSet: nil, settings: settings
        )
        #expect(variations.map(\.cardId) == ["c3"])
    }

    @Test("AppStore Discover tab, queues, rare finds, submission summary, and corner cache")
    @MainActor
    func appStoreQueuesAndSummary() async {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString, isDirectory: true)
        defer { try? FileManager.default.removeItem(at: dir) }

        let suiteName = "CardGradingKitTests.\(UUID().uuidString)"
        let userDefaults = UserDefaults(suiteName: suiteName)!
        defer { userDefaults.removePersistentDomain(forName: suiteName) }

        let cache = OfflineCache(directory: dir)
        let store = AppStore(defaultServerURL: "http://127.0.0.1:8765", cache: cache, userDefaults: userDefaults)

        #expect(AppTab.allCases == [.home, .scan, .cards, .sets, .tools])
        #expect(AppTab.home.title == "Discover")
        #expect(AppTab.home.systemImage == "sparkles")
        #expect(store.selectedTab == .home)

        let c1 = Card(
            cardId: "s1",
            priceUngraded: "12.00",
            triage: "submit",
            judgedGrade: "9",
            judgedPrice: "95.00",
            opportunityScore: 70,
            scarcityTags: ["Hall of Fame"]
        )
        let c2 = Card(
            cardId: "s2",
            priceUngraded: "10.00",
            triage: "submit",
            judgedGrade: "8",
            judgedPrice: "60.00",
            opportunityScore: 55,
            scarcityTags: ["High Series SP"]
        )
        let c3 = Card(
            cardId: "r1",
            priceUngraded: "20.00",
            triage: "rescan_600",
            opportunityScore: 70,
            scarcityTags: ["All-Time Icon"]
        )
        let c4 = Card(
            cardId: "x1",
            duplicate: "rescan",
            priceUngraded: "100.00",
            triage: "submit",
            judgedPrice: "500.00",
            opportunityScore: 99,
            scarcityTags: ["Rookie"]
        )
        store.state = AppState(
            library: "/tmp/lib",
            cards: [c1, c2, c3, c4],
            settings: LibrarySettings(fee: 25, minGain: 50, keepValue: 5, auto: true, notify: true),
            sets: [],
            priceDb: .empty,
            job: nil,
            scanner: false,
            failedScans: [],
            defaults: .defaults
        )

        #expect(store.topOpportunities.map(\.cardId) == ["r1", "s1", "s2"])
        #expect(store.submissionQueueCards.map(\.cardId) == ["s1", "s2"])
        #expect(store.rescanQueueCards.map(\.cardId) == ["r1"])
        #expect(store.rareFindsCards.map(\.cardId) == ["r1", "s1", "s2"])

        let summary = store.submissionSummary
        #expect(summary.count == 2)
        #expect(summary.totalFees == 50.0)
        #expect(summary.totalRawValue == 22.0)
        #expect(summary.estimatedGradedValue == 155.0)
        #expect(summary.estimatedNetGain == 83.0)

        // Corner image cache synthetic key round-trip while offline
        let cornerBytes = Data([0xFF, 0xD8, 0xAA, 0xBB, 0xFF, 0xD9])
        await cache.saveImage(cornerBytes, etag: "\"c1\"", relativePath: "corner/s1/front/tl", width: nil)
        let loaded = await store.loadCornerImageData(cardId: "s1", side: "front", corner: .tl)
        #expect(loaded == cornerBytes)
    }

    @Test("APIClient endpoints for triage, inspect geometry, corner image ETag/304, and submission CSV")
    func apiClientNewEndpoints() async throws {
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [MockURLProtocol.self]
        let session = URLSession(configuration: config)
        let client = APIClient(baseURL: URL(string: "http://mock.local:8765")!, session: session)

        MockURLProtocol.handler = { request in
            let url = request.url!
            switch (request.httpMethod, url.path) {
            case ("POST", "/api/triage"):
                let resp = HTTPURLResponse(url: url, statusCode: 200, httpVersion: nil, headerFields: ["Content-Type": "application/json"])!
                return (resp, Data("{\"changed\":2}".utf8))
            case ("GET", "/api/card/box01-0001/inspect"):
                let resp = HTTPURLResponse(url: url, statusCode: 200, httpVersion: nil, headerFields: ["Content-Type": "application/json"])!
                let body = "{\"measured\":true,\"width\":750,\"height\":1050,\"left\":36,\"right\":39,\"top\":40,\"bottom\":44,\"left_ratio\":0.48,\"top_ratio\":0.476}"
                return (resp, Data(body.utf8))
            case ("GET", "/image/corner/box01-0001/front/tr"):
                #expect(request.cachePolicy == .reloadIgnoringLocalCacheData)
                if request.value(forHTTPHeaderField: "If-None-Match") == "\"etag-tr\"" {
                    let resp = HTTPURLResponse(url: url, statusCode: 304, httpVersion: nil, headerFields: ["ETag": "\"etag-tr\""])!
                    return (resp, Data())
                }
                let resp = HTTPURLResponse(url: url, statusCode: 200, httpVersion: nil, headerFields: ["ETag": "\"etag-tr\""])!
                return (resp, Data([0xFF, 0xD8, 0x01, 0x02, 0xFF, 0xD9]))
            case ("GET", "/api/submission.csv"):
                let resp = HTTPURLResponse(url: url, statusCode: 200, httpVersion: nil, headerFields: ["Content-Type": "text/csv; charset=utf-8"])!
                return (resp, Data("card_id,player\nbox01-0001,NOLAN RYAN\n".utf8))
            default:
                let resp = HTTPURLResponse(url: url, statusCode: 404, httpVersion: nil, headerFields: nil)!
                return (resp, Data())
            }
        }
        defer { MockURLProtocol.handler = nil }

        let triageRes = try await client.setTriage(cardIds: ["box01-0001", "box01-0002"], triage: "submit")
        #expect(triageRes.changed == 2)

        let geom = try await client.fetchInspectGeometry("box01-0001")
        #expect(geom.measured == true)
        #expect(geom.width == 750 && geom.left == 36)
        #expect(abs(geom.leftRatio - 0.48) < 0.0001)

        let firstCorner = try await client.fetchCornerImageData(cardId: "box01-0001", side: "front", corner: .tr)
        #expect(firstCorner.data == Data([0xFF, 0xD8, 0x01, 0x02, 0xFF, 0xD9]))
        #expect(firstCorner.etag == "\"etag-tr\"")

        let notModified = try await client.fetchCornerImageData(
            cardId: "box01-0001", side: "front", corner: .tr, etag: firstCorner.etag
        )
        #expect(notModified.data == nil)
        #expect(notModified.etag == "\"etag-tr\"")

        let csv = try await client.fetchSubmissionCSV()
        #expect(csv.contains("box01-0001,NOLAN RYAN"))
    }

    @Test("CardLogic matches Python prices.py / web UI rules")
    func cardLogicParity() {
        let settings = LibrarySettings(fee: 25, minGain: 50, keepValue: 5, auto: true, notify: true)
        let ryan = Card(
            cardId: "box01-0001",
            batch: "box01",
            position: 1,
            cardCode: "1981-FLEER-57-RYAN",
            year: "1981",
            brand: "FLEER",
            cardNumber: "57",
            player: "NOLAN RYAN",
            centeringWorst: "52",
            scanGrade: "9",
            priceUngraded: "12.00",
            pricePsa9: "95.00",
            pricePsa10: "350.00",
            judgedGrade: "9",
            judgedPrice: "95.00",
            centringGrade: "10",
            longGrade: "10",
            longPrice: "350.00",
            setAside: "worth grading"
        )
        let longShotCard = Card(
            cardId: "box01-0002",
            batch: "box01",
            position: 2,
            cardCode: "1981-FLEER-1-ROSE",
            year: "1981",
            brand: "FLEER",
            cardNumber: "1",
            player: "PETE ROSE",
            centeringWorst: "58",
            scanGrade: "10",
            priceUngraded: "10.00",
            pricePsa9: "45.00",
            pricePsa10: "200.00",
            judgedGrade: "9",
            judgedPrice: "45.00",
            longGrade: "10",
            longPrice: "200.00"
        )
        let unreadCard = Card(cardId: "box01-0003", batch: "box01", position: 3)
        let rescanCard = Card(cardId: "box01-0004", batch: "box01", position: 4, sameAs: "box01-0001", duplicate: "rescan")

        #expect(CardLogic.worth(ryan) == 12.0)
        #expect(CardLogic.gain(ryan, settings: settings) == 58.0)
        #expect(CardLogic.isWorthGrading(ryan, settings: settings))
        #expect(!CardLogic.isLongShot(ryan, settings: settings))

        #expect(!CardLogic.isWorthGrading(longShotCard, settings: settings))
        #expect(CardLogic.isLongShot(longShotCard, settings: settings))
        #expect(CardLogic.scanEstimateLabel(longShotCard) == "looks 9\u{2013}10")

        let all = [ryan, longShotCard, unreadCard, rescanCard]
        let visible = CardLogic.filterAndSort(
            cards: all, search: "", batch: "", filter: .all, sort: .scan, activeSet: nil, settings: settings
        )
        #expect(visible.map(\.cardId) == ["box01-0001", "box01-0002", "box01-0003"])

        let byNum = CardLogic.filterAndSort(
            cards: all, search: "#57", batch: "", filter: .all, sort: .scan, activeSet: nil, settings: settings
        )
        #expect(byNum.map(\.cardId) == ["box01-0001"])

        let unread = CardLogic.filterAndSort(
            cards: all, search: "", batch: "", filter: .unread, sort: .scan, activeSet: nil, settings: settings
        )
        #expect(unread.map(\.cardId) == ["box01-0003"])

        let byPlayer = CardLogic.filterAndSort(
            cards: all, search: "", batch: "", filter: .all, sort: .player, activeSet: nil, settings: settings
        )
        #expect(byPlayer.map(\.cardId) == ["box01-0001", "box01-0002", "box01-0003"])

        let byGain = CardLogic.filterAndSort(
            cards: [unreadCard, longShotCard, ryan], search: "", batch: "", filter: .all, sort: .gradingGain, activeSet: nil, settings: settings
        )
        #expect(byGain.map(\.cardId) == ["box01-0001", "box01-0002", "box01-0003"])

        let mini = Card(cardId: "m1", year: "1975", brand: "TOPPS MINI", cardNumber: "228")
        let reg = Card(cardId: "r1", year: "1975", brand: "TOPPS", cardNumber: "228")
        let exactSet = ActiveSetFilter(year: "1975", brand: "TOPPS", name: "1975 Topps")
        #expect(exactSet.matches(reg))
        #expect(!exactSet.matches(mini))
    }

    @Test("OfflineCache persists and invalidates snapshots and thumbnails")
    func offlineCacheRoundTrip() async throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString, isDirectory: true)
        defer { try? FileManager.default.removeItem(at: dir) }

        let cache = OfflineCache(directory: dir)
        var state = AppState.empty
        state.library = "/tmp/test_lib"
        state.cards = [Card(cardId: "box01-0001", batch: "box01", player: "GEORGE BRETT")]

        await cache.saveSnapshot(state, serverURL: "http://127.0.0.1:8765")
        let loaded = await cache.loadSnapshot()
        #expect(loaded?.state.cards.first?.player == "GEORGE BRETT")
        #expect(loaded?.serverURL == "http://127.0.0.1:8765")

        let jpeg = Data([0xFF, 0xD8, 0xFF, 0xD9])
        await cache.saveImage(jpeg, etag: "\"v1\"", relativePath: "images/box01/box01-0001_front.jpg", width: 360)
        let img = await cache.cachedImage(relativePath: "images/box01/box01-0001_front.jpg", width: 360)
        #expect(img?.data == jpeg)
        #expect(img?.etag == "\"v1\"")

        let stats = await cache.stats()
        #expect(stats.cachedImages == 1)
        #expect(stats.totalBytes > 0)

        await cache.invalidateImage(relativePath: "images/box01/box01-0001_front.jpg")
        let clearedImg = await cache.cachedImage(relativePath: "images/box01/box01-0001_front.jpg", width: 360)
        #expect(clearedImg == nil)
    }

    @Test("URL normalization accepts bare host:port, LAN IPs, and HTTPS Tailscale URLs")
    func urlNormalization() {
        #expect(APIClient.normalizeURLString("192.168.1.42:8765/")?.absoluteString == "http://192.168.1.42:8765")
        #expect(APIClient.normalizeURLString("https://my-mac.ts.net:8765")?.absoluteString == "https://my-mac.ts.net:8765")
        #expect(APIClient.normalizeURLString("   ") == nil)
    }

    @Test("Decodes Phase 2 AI, EV, Surface Sweep, Duplicate Comparison, Similar & AI Status DTOs")
    func aiAndEVModelsDecoding() throws {
        // 1. Card with EV & AI summary fields
        let cardJSON = """
        {
          "card_id": "box02-0014",
          "player": "FRANK THOMAS",
          "year": "1990",
          "brand": "TOPPS",
          "card_number": "414",
          "ev_net": 142.30,
          "ev_expected_value": 179.80,
          "ev_likely_grade": 9,
          "ev_prob_profitable": 0.78,
          "ev_downside_risk": 0.14,
          "ev_action": "submit_now",
          "ev_action_reason": "Positive expected value with strong PSA 9/10 probability.",
          "grade_probs": {"6": 0.04, "7": 0.10, "8": 0.24, "9": 0.44, "10": 0.18},
          "ai_inspected": true,
          "ai_mode": "vlm",
          "ai_defects_count": 1,
          "ai_summary": "Crisp corners and glossy surface; minor print dot on lower back.",
          "ai_variation_status": "confirmed_error",
          "ai_variation_evidence": "Nameplate text completely absent in lower-left black box.",
          "ai_inspected_at": "2026-11-20T14:20:00Z",
          "has_surface_relief": true
        }
        """
        let card = try JSONDecoder().decode(Card.self, from: Data(cardJSON.utf8))
        #expect(abs((card.evNet ?? 0) - 142.30) < 0.001)
        #expect(abs((card.evExpectedValue ?? 0) - 179.80) < 0.001)
        #expect(card.evLikelyGrade == 9)
        #expect(abs(card.evProbProfitable - 0.78) < 0.001)
        #expect(abs(card.evDownsideRisk - 0.14) < 0.001)
        #expect(card.evAction == "submit_now")
        #expect(card.gradeProbs["9"] == 0.44)
        #expect(card.aiInspected == true)
        #expect(card.aiMode == "vlm")
        #expect(card.aiDefectsCount == 1)
        #expect(card.aiVariationStatus == "confirmed_error")
        #expect(card.hasSurfaceRelief == true)

        // 2. Universal centering geometry with method & confidence
        let geomJSON = """
        {
          "measured": true, "width": 750, "height": 1050,
          "left": 35, "right": 40, "top": 45, "bottom": 45,
          "left_ratio": 46.7, "top_ratio": 50.0,
          "method": "universal_frame", "confidence": 0.91
        }
        """
        let geom = try JSONDecoder().decode(CardInspectGeometry.self, from: Data(geomJSON.utf8))
        #expect(geom.method == "universal_frame")
        #expect(geom.methodDisplayLabel == "Universal Frame")
        #expect(abs(geom.confidence - 0.91) < 0.001)

        // 3. AIInspectionResponse (report + surface + ev + surface_sweep)
        let aiRespJSON = """
        {
          "ok": true,
          "card_id": "box02-0014",
          "has_surface_relief": true,
          "report": {
            "card_id": "box02-0014",
            "mode": "vlm",
            "provider": "openai_compat",
            "model": "mlx-community/Qwen2.5-VL-7B-Instruct-4bit",
            "inspected_at": "2026-11-20T14:20:00Z",
            "cached": false,
            "surface_score": 9.2,
            "corners_score": 9.0,
            "edges_score": 8.8,
            "centering_eye_appeal": 9.1,
            "defects": [
              {"type": "surface_scratch", "side": "front", "region": "upper-right", "severity": "minor", "summary": "Light hairline scratch in gloss", "bbox": [0.6, 0.1, 0.2, 0.05]}
            ],
            "grade_probs": {"6": 0.03, "7": 0.08, "8": 0.25, "9": 0.46, "10": 0.18},
            "overall_summary": "Strong Mint 9 candidate with NNOF error confirmed.",
            "variation_status": "confirmed_error",
            "variation_label": "No Name on Front (NNOF)",
            "variation_confidence": 0.96,
            "variation_evidence": "Black nameplate area shows solid ink with zero lettering.",
            "fallback_reason": ""
          },
          "surface": {
            "surface_score": 9.1,
            "surface_grade_cap": 9,
            "crease_score": 0.02,
            "stain_score": 0.01,
            "edge_chip_score": 0.05,
            "mode": "standalone",
            "defects": [],
            "summary": "Clean surface"
          },
          "ev": {
            "grade_probs": {"6": 0.03, "7": 0.08, "8": 0.25, "9": 0.46, "10": 0.18},
            "most_likely_grade": 9,
            "expected_graded_value": 180.0,
            "raw_value": 12.5,
            "grading_fee": 25.0,
            "expected_net_ev": 142.5,
            "prob_profitable": 0.89,
            "downside_risk": 0.11,
            "recommended_action": "submit_now",
            "action_reason": "High EV gain across PSA 8-10."
          },
          "surface_sweep": {
            "frame_count": 3,
            "aligned_count": 3,
            "surface_score": 9.4,
            "gloss_uniformity": 0.94,
            "scratch_index": 0.06,
            "crease_index": 0.0,
            "defects": ["Faint hairline gloss mark"],
            "summary": "Uniform gloss across 3/3 frames."
          }
        }
        """
        let aiResp = try JSONDecoder().decode(AIInspectionResponse.self, from: Data(aiRespJSON.utf8))
        #expect(aiResp.ok == true)
        #expect(aiResp.hasSurfaceRelief == true)
        #expect(aiResp.report?.surfaceScore == 9.2)
        #expect(aiResp.report?.defects.count == 1)
        #expect(aiResp.report?.defects.first?.bbox?.count == 4)
        #expect(aiResp.report?.variationStatus == "confirmed_error")
        #expect(aiResp.report?.variationLabel == "No Name on Front (NNOF)")
        #expect(aiResp.surface?.surfaceGradeCap == 9)
        #expect(aiResp.ev?.expectedNetEv == 142.5)
        #expect(aiResp.surfaceSweep?.alignedCount == 3)
        #expect(aiResp.surfaceSweep?.defects.first?.summary == "Faint hairline gloss mark")

        // 4. Physical Duplicate Verification Response
        let dupJSON = """
        {
          "ok": true,
          "card_id_a": "box01-0001",
          "card_id_b": "box01-0042",
          "comparison": {
            "verdict": "different_copy",
            "confidence": 0.91,
            "visual_similarity": 0.96,
            "micro_match_score": 0.54,
            "inlier_matches": 134,
            "border_alignment_diff": 0.021,
            "corner_micro_similarity": 0.68,
            "rotated_180": false,
            "reason": "Same card design, but border cut differs by 2.1%."
          }
        }
        """
        let dup = try JSONDecoder().decode(DuplicateVerifyResponse.self, from: Data(dupJSON.utf8))
        #expect(dup.cardIdA == "box01-0001" && dup.cardIdB == "box01-0042")
        #expect(dup.comparison.verdict == "different_copy")
        #expect(dup.comparison.inlierMatches == 134)
        #expect(abs(dup.comparison.microMatchScore - 0.54) < 0.001)

        // 5. AI Status Response (supports both contract keys and local_ai.py keys)
        let statusJSON = """
        {
          "ok": true,
          "hardware": {
            "os": "Darwin",
            "arch": "arm64",
            "is_apple_silicon": true,
            "cpu_brand": "Apple M3",
            "ram_gb": 16.0,
            "installed_packages": {"mlx": true, "mlx_vlm": true, "torch": false},
            "recommended_mlx": {
              "model": "mlx-community/Qwen2.5-VL-7B-Instruct-4bit",
              "label": "Qwen2.5-VL 7B (4-bit)",
              "ram_note": "16 GB unified memory fits 7B 4-bit cleanly."
            }
          },
          "mlx_setup_command": "pip install mlx-vlm && python -m mlx_vlm.server --model mlx-community/Qwen2.5-VL-7B-Instruct-4bit --port 8080",
          "endpoints": [
            {"url": "http://127.0.0.1:8080", "kind": "mlx-vlm", "reachable": true, "models": ["Qwen2.5-VL-7B"], "latency_ms": 14.2}
          ],
          "cloud_providers": {"openai": true, "anthropic": false, "gemini": true},
          "config": {
            "provider": "mlx-vlm",
            "url": "http://127.0.0.1:8080",
            "model": "Qwen2.5-VL-7B",
            "inspect_model": "Qwen2.5-VL-7B",
            "auto_inspect_min_score": 45,
            "embedding_backend": "descriptor"
          },
          "embeddings": {"indexed": 240, "dim": 512, "backend": "descriptor"},
          "inspected_count": 18
        }
        """
        let status = try JSONDecoder().decode(AIStatusResponse.self, from: Data(statusJSON.utf8))
        #expect(status.hardware.isAppleSilicon == true)
        #expect(status.hardware.cpuBrand == "Apple M3")
        #expect(status.hardware.ramGB == 16.0)
        #expect(status.hardware.installedPackages["mlx_vlm"] == true)
        #expect(status.hardware.recommendedMLX?.label == "Qwen2.5-VL 7B (4-bit)")
        #expect(status.mlxSetupCommand.contains("mlx_vlm.server"))
        #expect(status.endpoints.first?.reachable == true)
        #expect(status.cloudProviders.openai == true && status.cloudProviders.anthropic == false && status.cloudProviders.gemini == true)
        #expect(status.embeddings.indexed == 240 && status.embeddings.dim == 512)
        #expect(status.inspectedCount == 18)

        // Also test EmbeddingStatsDTO with EmbeddingIndex.stats() shape (`total_cards` + `backends`)
        let altEmbJSON = """
        {"total_cards": 120, "backends": {"descriptor": 120}, "dim": 512, "db_size_bytes": 262144}
        """
        let altEmb = try JSONDecoder().decode(EmbeddingStatsDTO.self, from: Data(altEmbJSON.utf8))
        #expect(altEmb.indexed == 120)
        #expect(altEmb.backend == "descriptor")
        #expect(altEmb.dbSizeBytes == 262144)
    }

    @Test("APIClient Phase 2 endpoints (AI inspect, heatmap/relief ETag, sweep, embeddings, duplicate verify, AI status)")
    func apiClientPhase2Endpoints() async throws {
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [MockURLProtocol.self]
        let session = URLSession(configuration: config)
        let client = APIClient(baseURL: URL(string: "http://mock.local:8765")!, session: session)

        MockURLProtocol.handler = { request in
            let url = request.url!
            switch (request.httpMethod, url.path) {
            case ("GET", "/api/card/c1/ai_inspect"), ("POST", "/api/card/c1/ai_inspect"):
                let resp = HTTPURLResponse(url: url, statusCode: 200, httpVersion: nil, headerFields: ["Content-Type": "application/json"])!
                return (resp, Data("{\"ok\":true,\"card_id\":\"c1\",\"has_surface_relief\":true}".utf8))
            case ("POST", "/api/ai/batch_inspect"):
                let resp = HTTPURLResponse(url: url, statusCode: 200, httpVersion: nil, headerFields: ["Content-Type": "application/json"])!
                return (resp, Data("{\"number\":9,\"name\":\"AI Inspect\",\"state\":\"running\",\"message\":\"\",\"log\":[],\"cancellable\":true}".utf8))
            case ("GET", "/image/heatmap/c1/front"):
                #expect(request.cachePolicy == .reloadIgnoringLocalCacheData)
                if request.value(forHTTPHeaderField: "If-None-Match") == "\"hm-1\"" {
                    let resp = HTTPURLResponse(url: url, statusCode: 304, httpVersion: nil, headerFields: ["ETag": "\"hm-1\""])!
                    return (resp, Data())
                }
                let resp = HTTPURLResponse(url: url, statusCode: 200, httpVersion: nil, headerFields: ["ETag": "\"hm-1\""])!
                return (resp, Data([0xFF, 0xD8, 0xAA, 0xFF, 0xD9]))
            case ("POST", "/api/card/c1/surface_sweep"):
                let resp = HTTPURLResponse(url: url, statusCode: 200, httpVersion: nil, headerFields: ["Content-Type": "application/json"])!
                let body = "{\"ok\":true,\"card_id\":\"c1\",\"sweep\":{\"frame_count\":3,\"aligned_count\":3,\"surface_score\":9.1,\"gloss_uniformity\":0.92,\"scratch_index\":0.05,\"crease_index\":0.0,\"defects\":[],\"summary\":\"Clean\"},\"relief_url\":\"/image/surface_relief/c1\"}"
                return (resp, Data(body.utf8))
            case ("GET", "/image/surface_relief/c1"):
                #expect(request.cachePolicy == .reloadIgnoringLocalCacheData)
                let resp = HTTPURLResponse(url: url, statusCode: 200, httpVersion: nil, headerFields: ["ETag": "\"rel-1\""])!
                return (resp, Data([0xFF, 0xD8, 0xBB, 0xFF, 0xD9]))
            case ("GET", "/api/embeddings/stats"):
                let resp = HTTPURLResponse(url: url, statusCode: 200, httpVersion: nil, headerFields: ["Content-Type": "application/json"])!
                return (resp, Data("{\"indexed\":42,\"dim\":512,\"backend\":\"descriptor\"}".utf8))
            case ("POST", "/api/embeddings/index"):
                let resp = HTTPURLResponse(url: url, statusCode: 200, httpVersion: nil, headerFields: ["Content-Type": "application/json"])!
                return (resp, Data("{\"number\":10,\"name\":\"Embeddings\",\"state\":\"running\",\"message\":\"\",\"log\":[],\"cancellable\":true}".utf8))
            case ("GET", "/api/card/c1/similar"):
                let resp = HTTPURLResponse(url: url, statusCode: 200, httpVersion: nil, headerFields: ["Content-Type": "application/json"])!
                return (resp, Data("{\"ok\":true,\"matches\":[{\"card_id\":\"c2\",\"similarity\":0.93,\"rotated_180\":true,\"player\":\"NOLAN RYAN\"}]}".utf8))
            case ("POST", "/api/embeddings/search"):
                let resp = HTTPURLResponse(url: url, statusCode: 200, httpVersion: nil, headerFields: ["Content-Type": "application/json"])!
                return (resp, Data("[{\"card_id\":\"c3\",\"similarity\":0.89,\"player\":\"GEORGE BRETT\"}]".utf8))
            case ("POST", "/api/duplicates/verify"):
                let resp = HTTPURLResponse(url: url, statusCode: 200, httpVersion: nil, headerFields: ["Content-Type": "application/json"])!
                let body = "{\"ok\":true,\"card_id_a\":\"c1\",\"card_id_b\":\"c2\",\"comparison\":{\"verdict\":\"same_physical_card\",\"confidence\":0.95,\"visual_similarity\":0.98,\"micro_match_score\":0.92,\"inlier_matches\":180,\"reason\":\"Identical borders\"}}"
                return (resp, Data(body.utf8))
            case ("GET", "/api/ai/status"):
                let resp = HTTPURLResponse(url: url, statusCode: 200, httpVersion: nil, headerFields: ["Content-Type": "application/json"])!
                return (resp, Data("{\"ok\":true,\"inspected_count\":7}".utf8))
            case ("POST", "/api/ai/config"):
                let resp = HTTPURLResponse(url: url, statusCode: 200, httpVersion: nil, headerFields: ["Content-Type": "application/json"])!
                return (resp, Data("{\"ok\":true,\"config\":{\"provider\":\"mlx-vlm\",\"url\":\"http://127.0.0.1:8080\",\"model\":\"qwen\"}}".utf8))
            default:
                let resp = HTTPURLResponse(url: url, statusCode: 404, httpVersion: nil, headerFields: nil)!
                return (resp, Data())
            }
        }
        defer { MockURLProtocol.handler = nil }

        let aiGet = try await client.fetchAIInspection("c1")
        #expect(aiGet.hasSurfaceRelief == true)

        let aiPost = try await client.runAIInspection("c1", force: true)
        #expect(aiPost.ok == true)

        let batchJob = try await client.startBatchAIInspect(minScore: 40, limit: 10, force: false, box: "box01")
        #expect(batchJob.number == 9)

        let hm1 = try await client.fetchHeatmapImageData(cardId: "c1", side: "front")
        #expect(hm1.data == Data([0xFF, 0xD8, 0xAA, 0xFF, 0xD9]))
        let hm304 = try await client.fetchHeatmapImageData(cardId: "c1", side: "front", etag: hm1.etag)
        #expect(hm304.data == nil)

        let sweep = try await client.submitSurfaceSweep(cardId: "c1", frames: [Data([1, 2]), Data([3, 4])])
        #expect(sweep.sweep.alignedCount == 3)
        #expect(sweep.reliefURL == "/image/surface_relief/c1")

        let relief = try await client.fetchSurfaceReliefImageData(cardId: "c1")
        #expect(relief.data == Data([0xFF, 0xD8, 0xBB, 0xFF, 0xD9]))

        let embStats = try await client.fetchEmbeddingStats()
        #expect(embStats.indexed == 42)

        let embJob = try await client.startEmbeddingIndex(force: false, sync: false)
        #expect(embJob.number == 10)

        let similar = try await client.fetchSimilarCards("c1", topK: 6)
        #expect(similar.count == 1 && similar[0].cardId == "c2" && similar[0].rotated180 == true)

        let imgSearch = try await client.searchSimilarByImage(Data([0xFF, 0xD8]), topK: 5)
        #expect(imgSearch.count == 1 && imgSearch[0].cardId == "c3")

        let dupRes = try await client.verifyPhysicalDuplicate(cardId: "c1", otherCardId: "c2")
        #expect(dupRes.comparison.verdict == "same_physical_card")

        let aiStatus = try await client.fetchAIStatus()
        #expect(aiStatus.inspectedCount == 7)

        let savedCfg = try await client.saveAIConfig(AIConfigDTO(provider: "mlx-vlm", url: "http://127.0.0.1:8080", model: "qwen"))
        #expect(savedCfg.provider == "mlx-vlm" && savedCfg.model == "qwen")
    }
}

private final class MockURLProtocol: URLProtocol, @unchecked Sendable {
    nonisolated(unsafe) static var handler: ((URLRequest) throws -> (HTTPURLResponse, Data))?

    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    override func startLoading() {
        guard let handler = Self.handler else {
            client?.urlProtocol(self, didFailWithError: URLError(.badServerResponse))
            return
        }
        do {
            let (response, data) = try handler(request)
            client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
            client?.urlProtocol(self, didLoad: data)
            client?.urlProtocolDidFinishLoading(self)
        } catch {
            client?.urlProtocol(self, didFailWithError: error)
        }
    }

    override func stopLoading() {}
}
