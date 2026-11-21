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

        // Old snapshots lacking triage and PSA 6-7 fields decode cleanly with defaults.
        #expect(state.cards[0].pricePsa6 == "")
        #expect(state.cards[0].pricePsa7 == "")
        #expect(state.cards[0].triage == "")
    }

    @Test("Decodes Card triage/PSA 6-7 fields, ignores the removed AI fields, and CardInspectGeometry")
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
        // opportunity_*, scarcity_tags, variation_hint and upside_* above are what an older server
        // still sends: they are skipped, not an error.
        #expect(card.judgedGrade == "7")
        #expect(card.judgedPrice == "340.00")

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

        // Centring geometry with the measuring method and its confidence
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

    @Test("ValueLadder, parseCenteringSplit, bestPricedGrade 6-10, and triage filters")
    func valueLadderAndTriageFilters() {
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
            longGrade: "9",
            longPrice: "650.00"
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

        // Triage filters; rescans stay out of every filter but their own
        let queued = Card(cardId: "c1", priceUngraded: "15.00", triage: "submit")
        let toRescan = Card(cardId: "c2", priceUngraded: "40.00", triage: "rescan_600")
        let evaluating = Card(cardId: "c3", priceUngraded: "8.00", triage: "evaluate")
        let passed = Card(cardId: "c4", priceUngraded: "1.00", triage: "pass")
        let rescanSubmit = Card(cardId: "c5", duplicate: "rescan", triage: "submit")
        let deck = [passed, evaluating, queued, toRescan, rescanSubmit]

        let submit = CardLogic.filterAndSort(
            cards: deck, search: "", batch: "", filter: .submitQueue, sort: .scan, activeSet: nil, settings: settings
        )
        #expect(submit.map(\.cardId) == ["c1"])

        let rescanQ = CardLogic.filterAndSort(
            cards: deck, search: "", batch: "", filter: .rescanQueue, sort: .scan, activeSet: nil, settings: settings
        )
        #expect(rescanQ.map(\.cardId) == ["c2"])

        let byValue = CardLogic.filterAndSort(
            cards: deck, search: "", batch: "", filter: .all, sort: .value, activeSet: nil, settings: settings
        )
        #expect(byValue.map(\.cardId) == ["c2", "c1", "c3", "c4"])
    }

    @Test("AppStore Discover tab, queues, submission summary, and corner cache")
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
            judgedPrice: "95.00"
        )
        let c2 = Card(
            cardId: "s2",
            priceUngraded: "10.00",
            triage: "submit",
            judgedGrade: "8",
            judgedPrice: "60.00"
        )
        let c3 = Card(
            cardId: "r1",
            priceUngraded: "20.00",
            triage: "rescan_600"
        )
        let c4 = Card(
            cardId: "x1",
            duplicate: "rescan",
            priceUngraded: "100.00",
            triage: "submit",
            judgedPrice: "500.00"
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

        #expect(store.submissionQueueCards.map(\.cardId) == ["s1", "s2"])
        #expect(store.rescanQueueCards.map(\.cardId) == ["r1"])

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
