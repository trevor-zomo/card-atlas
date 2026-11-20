import CardGradingKit
import Foundation

func check(_ condition: Bool, _ message: String) {
    if !condition {
        fputs("FAIL: \(message)\n", stderr)
        exit(1)
    }
}

func testFlexibleDecoding() throws {
    let json = """
    {
      "library": "/tmp/my_cards",
      "cards": [
        {
          "card_id": "box01-0001", "batch": "box01", "position": "1",
          "front_file": "images/box01/box01-0001_front.jpg", "back_file": "images/box01/box01-0001_back.jpg",
          "dpi": "300", "status": "ok", "scanned_at": "2026-11-19T12:00:00",
          "centering_worst": "52", "scan_grade": "9", "judged_grade": "9", "judged_price": "95.00",
          "price_ungraded": "12.00", "price_psa9": "95.00", "price_psa10": "350.00",
          "load_place": 1, "load_size": 3
        },
        {
          "card_id": "box01-0002", "batch": "box01", "position": 2, "load_place": "", "load_size": ""
        }
      ],
      "settings": {"fee": 25.0, "min_gain": 50.0, "keep_value": 5.0, "auto": true, "notify": false},
      "sets": [
        {"year": "1969", "brand": "TCG", "cards": "", "have": 1, "copies": 1, "value": 0.0, "doubles": {}, "unknown": [], "missing": []},
        {"year": "1981", "brand": "FLEER", "cards": 660, "have": 1, "copies": 2, "value": 12.0, "doubles": {"57": 2}, "unknown": ["box01-0002"], "missing": [{"card_number": "1", "player": "PETE ROSE"}]}
      ],
      "price_db": {"sets": 16, "guide_rows": 11594, "checklist_rows": 11235, "psa8_rows": 76, "has_token": false, "last_import": ""},
      "job": {"number": 4, "name": "Identify", "state": "running", "message": "", "log": ["Reading 10 of 40 ..."], "cancellable": true},
      "scanner": true,
      "failed_scans": [{"name": "box02-20261119-100000", "pages": 6, "batch": "box02", "dpi": 300}],
      "defaults": {"resolution": 300, "url": "http://localhost:8001", "model": "card-reader"}
    }
    """
    let state = try JSONDecoder().decode(AppState.self, from: Data(json.utf8))
    check(state.cards.count == 2, "expected 2 cards")
    check(state.cards[0].position == 1 && state.cards[0].loadPlace == 1, "card 0 position/loadPlace")
    check(state.cards[1].position == 2 && state.cards[1].loadPlace == nil, "card 1 empty loadPlace")
    check(state.sets[0].cardsCount == nil && state.sets[1].cardsCount == 660, "set cardsCount")
    check(state.sets[1].extraCopiesCount == 1 && state.sets[1].displayTitle == "1981 Fleer", "set helpers")
    check(abs((state.job?.progressFraction ?? 0) - 0.25) < 0.001, "job progress parsing")
    check(state.failedScans.first?.dpi == 300, "failed scan dpi")
    print("  [ok] testFlexibleDecoding")
}

func testCardLogicParity() {
    let settings = LibrarySettings(fee: 25, minGain: 50, keepValue: 5, auto: true, notify: true)
    let ryan = Card(
        cardId: "box01-0001", batch: "box01", position: 1, year: "1981", brand: "FLEER", cardNumber: "57",
        player: "NOLAN RYAN", centeringWorst: "52", scanGrade: "9", priceUngraded: "12.00", pricePsa9: "95.00",
        pricePsa10: "350.00", judgedGrade: "9", judgedPrice: "95.00", longGrade: "10", longPrice: "350.00", setAside: "worth"
    )
    let longShot = Card(
        cardId: "box01-0002", batch: "box01", position: 2, year: "1981", brand: "FLEER", cardNumber: "1",
        player: "PETE ROSE", centeringWorst: "58", scanGrade: "10", priceUngraded: "10.00", pricePsa9: "45.00",
        pricePsa10: "200.00", judgedGrade: "9", judgedPrice: "45.00", longGrade: "10", longPrice: "200.00"
    )
    let unread = Card(cardId: "box01-0003", batch: "box01", position: 3)
    let rescan = Card(cardId: "box01-0004", batch: "box01", position: 4, sameAs: "box01-0001", duplicate: "rescan")

    check(CardLogic.gain(ryan, settings: settings) == 58.0, "ryan gain")
    check(CardLogic.isWorthGrading(ryan, settings: settings), "ryan worth grading")
    check(CardLogic.isLongShot(longShot, settings: settings), "rose long shot")
    check(CardLogic.scanEstimateLabel(longShot) == "looks 9\u{2013}10", "scan estimate label")

    let all = [ryan, longShot, unread, rescan]
    let visible = CardLogic.filterAndSort(cards: all, search: "", batch: "", filter: .all, sort: .scan, activeSet: nil, settings: settings)
    check(visible.map(\.cardId) == ["box01-0001", "box01-0002", "box01-0003"], "default hides rescans")

    let byHash = CardLogic.filterAndSort(cards: all, search: "#57", batch: "", filter: .all, sort: .scan, activeSet: nil, settings: settings)
    check(byHash.map(\.cardId) == ["box01-0001"], "#57 search")

    let byGain = CardLogic.filterAndSort(cards: [unread, longShot, ryan], search: "", batch: "", filter: .all, sort: .gradingGain, activeSet: nil, settings: settings)
    check(byGain.map(\.cardId) == ["box01-0001", "box01-0002", "box01-0003"], "gradingGain tier sort")

    let exactSet = ActiveSetFilter(year: "1975", brand: "TOPPS", name: "1975 Topps")
    check(exactSet.matches(Card(cardId: "r", year: "1975", brand: "TOPPS")), "exact set match")
    check(!exactSet.matches(Card(cardId: "m", year: "1975", brand: "TOPPS MINI")), "exact set rejects mini")
    print("  [ok] testCardLogicParity")
}

func testOpportunityTriageAndValueLadder() throws {
    let settings = LibrarySettings(fee: 25, minGain: 50, keepValue: 5, auto: true, notify: true)

    let cardJSON = """
    {
      "card_id": "v-001", "year": "1969", "brand": "TOPPS", "card_number": "260", "player": "REGGIE JACKSON",
      "price_ungraded": "45.00", "price_psa6": "180.00", "price_psa7": "340.00", "price_psa8": "780.00",
      "triage": "submit", "opportunity_score": 88, "opportunity_reason": "HOF RC",
      "scarcity_tags": ["Rookie", "Hall of Fame"], "variation_hint": "White letters",
      "judged_grade": "7", "judged_price": "340.00", "upside_grade": "8", "upside_price": "780.00",
      "scan_grade": "7"
    }
    """
    let decoded = try JSONDecoder().decode(Card.self, from: Data(cardJSON.utf8))
    check(decoded.pricePsa6 == "180.00" && decoded.pricePsa7 == "340.00", "psa 6/7 decode")
    check(CardLogic.triageStatus(of: decoded) == .submit, "triageStatus submit")
    check(decoded.opportunityScore == 88 && decoded.scarcityTags == ["Rookie", "Hall of Fame"], "opportunity + tags")
    check(decoded.variationHint == "White letters" && decoded.upsideGrade == "8", "variation + upside")

    let unmeasured = try JSONDecoder().decode(CardInspectGeometry.self, from: Data("{\"measured\":false}".utf8))
    check(!unmeasured.measured && unmeasured.width == 0 && unmeasured.leftRatio == 0, "unmeasured geometry defaults")

    let measured = try JSONDecoder().decode(
        CardInspectGeometry.self,
        from: Data("{\"measured\":true,\"width\":750,\"height\":1050,\"left\":36,\"right\":39,\"top\":42,\"bottom\":42,\"left_ratio\":0.48,\"top_ratio\":0.5}".utf8)
    )
    check(measured.measured && measured.width == 750 && abs(measured.leftRatio - 0.48) < 0.0001, "measured geometry")

    let split = CardLogic.parseCenteringSplit("48/52")
    check(split != nil && abs((split?.0 ?? 0) - 0.48) < 0.0001 && abs((split?.1 ?? 0) - 0.52) < 0.0001, "parseCenteringSplit 48/52")
    check(CardLogic.parseCenteringSplit("invalid") == nil, "parseCenteringSplit invalid")

    let ladder = CardLogic.valueLadder(for: decoded, settings: settings)
    check(ladder.map(\.label) == ["Raw", "PSA 6", "PSA 7", "PSA 8"], "valueLadder labels")
    check(ladder[0].netGain == nil && ladder[0].grade == nil, "raw step")
    check(ladder[2].isJudgedTarget && ladder[2].isAchievableByScan && ladder[2].netGain == 270.0, "judged step")
    check(ladder[3].isUpsideTarget && !ladder[3].isAchievableByScan, "upside step above scan grade")

    check(CardLogic.bestPricedGrade(Card(cardId: "p6", pricePsa6: "15.00")) == 6, "bestPricedGrade 6")
    check(CardLogic.bestPricedGrade(Card(cardId: "p7", pricePsa7: "30.00")) == 7, "bestPricedGrade 7")

    let highSp = Card(cardId: "sp1", priceUngraded: "10.00", triage: "rescan_600", opportunityScore: 45, scarcityTags: ["High Series SP"])
    let filteredOpp = CardLogic.filterAndSort(
        cards: [highSp, decoded], search: "", batch: "", filter: .opportunities, sort: .opportunity, activeSet: nil, settings: settings
    )
    check(filteredOpp.map(\.cardId) == ["v-001", "sp1"], "opportunities filter + sort")
    check(CardLogic.filterAndSort(cards: [highSp, decoded], search: "", batch: "", filter: .submitQueue, sort: .scan, activeSet: nil, settings: settings).map(\.cardId) == ["v-001"], "submitQueue filter")
    check(CardLogic.filterAndSort(cards: [highSp, decoded], search: "", batch: "", filter: .rescanQueue, sort: .scan, activeSet: nil, settings: settings).map(\.cardId) == ["sp1"], "rescanQueue filter")
    check(CardLogic.filterAndSort(cards: [highSp, decoded], search: "", batch: "", filter: .highSeries, sort: .scan, activeSet: nil, settings: settings).map(\.cardId) == ["sp1"], "highSeries filter")
    check(CardLogic.filterAndSort(cards: [highSp, decoded], search: "", batch: "", filter: .rookiesAndHOF, sort: .scan, activeSet: nil, settings: settings).map(\.cardId) == ["v-001"], "rookiesAndHOF filter")
    check(CardLogic.filterAndSort(cards: [highSp, decoded], search: "", batch: "", filter: .variations, sort: .scan, activeSet: nil, settings: settings).map(\.cardId) == ["v-001"], "variations filter")
    check(AppTab.allCases == [.home, .scan, .cards, .sets, .tools] && AppTab.home.title == "Discover" && AppTab.home.systemImage == "sparkles", "AppTab home first")
    print("  [ok] testOpportunityTriageAndValueLadder")
}

func testOfflineCacheRoundTrip() async throws {
    let dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString, isDirectory: true)
    defer { try? FileManager.default.removeItem(at: dir) }

    let cache = OfflineCache(directory: dir)
    var state = AppState.empty
    state.cards = [Card(cardId: "box01-0001", player: "GEORGE BRETT")]
    await cache.saveSnapshot(state, serverURL: "http://127.0.0.1:8765")
    let loaded = await cache.loadSnapshot()
    check(loaded?.state.cards.first?.player == "GEORGE BRETT", "snapshot round-trip")

    let jpeg = Data([0xFF, 0xD8, 0xFF, 0xD9])
    await cache.saveImage(jpeg, etag: "\"v1\"", relativePath: "images/box01/box01-0001_front.jpg", width: 360)
    let img = await cache.cachedImage(relativePath: "images/box01/box01-0001_front.jpg", width: 360)
    check(img?.data == jpeg && img?.etag == "\"v1\"", "image cache round-trip")
    await cache.invalidateImage(relativePath: "images/box01/box01-0001_front.jpg")
    let after = await cache.cachedImage(relativePath: "images/box01/box01-0001_front.jpg", width: 360)
    check(after == nil, "image invalidation")
    print("  [ok] testOfflineCacheRoundTrip")
}

func testURLNormalization() {
    check(APIClient.normalizeURLString("192.168.1.42:8765/")?.absoluteString == "http://192.168.1.42:8765", "bare ip")
    check(APIClient.normalizeURLString("https://mac.ts.net:8765")?.absoluteString == "https://mac.ts.net:8765", "https url")
    check(APIClient.normalizeURLString("  ") == nil, "blank url")
    print("  [ok] testURLNormalization")
}

func testLiveServer(urlString: String) async throws {
    guard let url = APIClient.normalizeURLString(urlString) else {
        check(false, "bad live URL \(urlString)")
        return
    }
    let client = APIClient(baseURL: url)
    let ping = try await client.ping()
    check(ping.ok && ping.app == "card-grading" && ping.cards > 0, "live ping")
    let state = try await client.fetchState()
    check(state.cards.count > 100 && !state.sets.isEmpty, "live state decoded \(state.cards.count) cards")
    let scanners = try await client.fetchScanners()
    check(scanners.installed, "live scanners endpoint")
    if let first = state.cards.first(where: { !$0.frontFile.isEmpty }) {
        let img = try await client.fetchImageData(relativePath: first.frontFile, width: 120)
        check((img.data?.count ?? 0) > 100 && img.etag != nil, "live image fetch + ETag")
        let notMod = try await client.fetchImageData(relativePath: first.frontFile, width: 120, etag: img.etag)
        check(notMod.data == nil, "live image 304 ETag cache hit")
    }
    print("  [ok] testLiveServer (\(state.cards.count) real cards, \(state.sets.count) sets, ETag 304 verified)")
}

do {
    try testFlexibleDecoding()
    testCardLogicParity()
    try testOpportunityTriageAndValueLadder()
    try await testOfflineCacheRoundTrip()
    testURLNormalization()
    if let liveURL = ProcessInfo.processInfo.environment["CARD_GRADING_LIVE_URL"] {
        try await testLiveServer(urlString: liveURL)
    }
    print("ALL CardGradingKit Swift self-tests passed!")
} catch {
    fputs("ERROR: \(error)\n", stderr)
    exit(1)
}
