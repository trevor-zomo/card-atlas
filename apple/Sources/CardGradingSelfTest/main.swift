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

func testFiltersFollowServerFields() {
    let ryan = Card(
        cardId: "box01-0001", batch: "box01", position: 1, year: "1981", brand: "FLEER", cardNumber: "57",
        player: "NOLAN RYAN", centeringWorst: "52", scanGrade: "9", priceUngraded: "12.00", pricePsa9: "95.00",
        pricePsa10: "350.00", judgedGrade: "9", judgedPrice: "95.00", longGrade: "10", longPrice: "350.00", setAside: "worth",
        worth: "12.00", gradingGain: "58.00", worthGrading: true, longGain: "313.00"
    )
    let longShot = Card(
        cardId: "box01-0002", batch: "box01", position: 2, year: "1981", brand: "FLEER", cardNumber: "1",
        player: "PETE ROSE", centeringWorst: "58", scanGrade: "10", priceUngraded: "10.00", pricePsa9: "45.00",
        pricePsa10: "200.00", judgedGrade: "9", judgedPrice: "45.00", longGrade: "10", longPrice: "200.00",
        worth: "10.00", gradingGain: "10.00", longGain: "165.00", longShot: true
    )
    let unread = Card(cardId: "box01-0003", batch: "box01", position: 3, unread: true)
    let rescan = Card(cardId: "box01-0004", batch: "box01", position: 4, sameAs: "box01-0001", duplicate: "rescan")

    check(ryan.gradingGainAmount == 58.0 && ryan.worthAmount == 12.0, "ryan gain and worth read from the server's strings")
    check(longShot.longGainAmount == 165.0, "rose long gain")
    check(CardLogic.scanEstimateLabel(longShot) == "ceiling 10", "scan estimate label")

    let all = [ryan, longShot, unread, rescan]
    func ids(_ cards: [Card], _ filter: CardFilter, search: String = "", sort: CardSort = .scan) -> [String] {
        CardLogic.filterAndSort(cards: cards, search: search, batch: "", filter: filter, sort: sort, activeSet: nil).map(\.cardId)
    }
    check(ids(all, .all) == ["box01-0001", "box01-0002", "box01-0003"], "default hides rescans")
    check(ids(all, .all, search: "#57") == ["box01-0001"], "#57 search")
    check(ids(all, .worth) == ["box01-0001"], "worth filter reads worth_grading")
    check(ids(all, .longshot) == ["box01-0002"], "longshot filter reads long_shot")
    check(ids(all, .unread) == ["box01-0003"], "unread filter reads unread")
    check(ids([unread, longShot, ryan], .all, sort: .gradingGain) == ["box01-0001", "box01-0002", "box01-0003"], "gradingGain tier sort")

    let exactSet = ActiveSetFilter(year: "1975", brand: "TOPPS", name: "1975 Topps")
    check(exactSet.matches(Card(cardId: "r", year: "1975", brand: "TOPPS")), "exact set match")
    check(!exactSet.matches(Card(cardId: "m", year: "1975", brand: "TOPPS MINI")), "exact set rejects mini")
    print("  [ok] testFiltersFollowServerFields")
}

func testTriageAndServerLadder() throws {
    let cardJSON = """
    {
      "card_id": "v-001", "year": "1969", "brand": "TOPPS", "card_number": "260", "player": "REGGIE JACKSON",
      "price_ungraded": "45.00", "price_psa6": "180.00", "price_psa7": "340.00", "price_psa8": "780.00",
      "triage": "submit",
      "judged_grade": "7", "judged_price": "340.00", "long_grade": "8", "long_price": "780.00",
      "scan_grade": "7", "corners_seen": "4",
      "worth": "45.00", "grading_gain": "270.00", "worth_grading": true, "long_gain": "710.00", "long_shot": false,
      "ladder": [
        {"grade": "raw", "price": "45.00", "net": "", "mark": "", "ruled_out": false},
        {"grade": "6", "price": "180.00", "net": "110.00", "mark": "", "ruled_out": false},
        {"grade": "7", "price": "340.00", "net": "270.00", "mark": "judged", "ruled_out": false},
        {"grade": "8", "price": "780.00", "net": "710.00", "mark": "long", "ruled_out": true}
      ]
    }
    """
    let decoded = try JSONDecoder().decode(Card.self, from: Data(cardJSON.utf8))
    check(decoded.pricePsa6 == "180.00" && decoded.pricePsa7 == "340.00", "psa 6/7 decode")
    check(CardLogic.triageStatus(of: decoded) == .submit, "triageStatus submit")
    check(decoded.worthGrading && decoded.gradingGainAmount == 270.0 && decoded.cornersSeen == "4", "server figures decode")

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

    // The ladder is shown as the server sends it: rows, order, nets and marks.
    let ladder = decoded.ladder
    check(ladder.map(\.label) == ["Raw", "PSA 6", "PSA 7", "PSA 8"], "ladder labels")
    check(ladder[0].isRaw && ladder[0].net == "", "raw row")
    check(ladder[2].isJudged && !ladder[2].ruledOut && CardLogic.amount(ladder[2].net) == 270.0, "judged row")
    check(ladder[3].isLong && ladder[3].ruledOut, "long row that the scans rule out")

    check(CardLogic.bestPricedGrade(Card(cardId: "p6", pricePsa6: "15.00")) == 6, "bestPricedGrade 6")
    check(CardLogic.bestPricedGrade(Card(cardId: "p7", pricePsa7: "30.00")) == 7, "bestPricedGrade 7")

    let highSp = Card(cardId: "sp1", priceUngraded: "10.00", triage: "rescan_600")
    check(CardLogic.triageStatus(of: highSp) == .none, "rescan_600 is no triage mark any more")
    check(CardLogic.filterAndSort(cards: [highSp, decoded], search: "", batch: "", filter: .submitQueue, sort: .scan, activeSet: nil).map(\.cardId) == ["v-001"], "submitQueue filter")
    check(AppTab.allCases == [.home, .scan, .cards, .sets, .tools] && AppTab.home.title == "Discover" && AppTab.home.systemImage == "sparkles", "AppTab home first")
    print("  [ok] testTriageAndServerLadder")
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
    // A library contract check must never probe attached scanners. Discovery is exercised
    // only with a protocol mock in the test suite.
    if let first = state.cards.first(where: { !$0.frontFile.isEmpty }) {
        let img = try await client.fetchImageData(relativePath: first.frontFile, width: 120)
        check((img.data?.count ?? 0) > 100 && img.etag != nil, "live image fetch + ETag")
        let notMod = try await client.fetchImageData(relativePath: first.frontFile, width: 120, etag: img.etag)
        check(notMod.data == nil, "live image 304 ETag cache hit")
    }
    print("  [ok] testLiveServer (\(state.cards.count) real cards, \(state.sets.count) sets, ETag 304 verified)")
}

// MARK: - Checking a saved /api/state answer

/// The per-card fields the server adds to /api/state, and the ones it stopped sending.
let addedCardFields = [
    "unread", "needs_look", "worth", "grading_gain", "worth_grading", "long_gain", "long_shot",
    "grading_note", "corners_seen", "closer_look", "ladder",
    "grade_review", "ai_grade", "ai_expected", "ai_model", "ai_prob_map", "ai_ev", "edit_version", "image_revision",
    "protection", "front_original", "back_original",
]
let currentAIFields: Set<String> = ["ai_grade", "ai_expected", "ai_probs", "ai_model", "ai_prob_map", "ai_ev"]
let removedCardFields = [
    "opportunity_score", "opportunity_reason", "scarcity_tags", "variation_hint", "upside_grade",
    "upside_price", "has_surface_relief",
]

func isAbsent(_ raw: Any?) -> Bool {
    raw == nil || raw is NSNull
}

/// Whether a decoded string says what the file says, read as leniently as the models read it.
func sameText(_ raw: Any?, _ decoded: String) -> Bool {
    if isAbsent(raw) { return decoded.isEmpty }
    if let text = raw as? String { return text == decoded }
    if let number = raw as? NSNumber { return Double(decoded) == number.doubleValue }
    return false
}

func sameFlag(_ raw: Any?, _ decoded: Bool) -> Bool {
    if isAbsent(raw) { return decoded == false }
    if let text = raw as? String {
        switch text.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() {
        case "true", "1", "yes", "y": return decoded == true
        default: return decoded == false
        }
    }
    if let number = raw as? NSNumber { return (number.doubleValue != 0) == decoded }
    return false
}

func sameNumber(_ raw: Any?, _ decoded: Int?) -> Bool {
    if isAbsent(raw) { return decoded == nil }
    if let text = raw as? String {
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        if trimmed.isEmpty { return decoded == nil }
        guard let number = Double(trimmed), let integer = Int(exactly: number) else { return false }
        return integer == decoded
    }
    if let number = raw as? NSNumber, let integer = Int(exactly: number.doubleValue) { return integer == decoded }
    return false
}

/// Check the shared API contract. The server alone computes the individual grade thresholds.
func validEvidence(_ review: GradeReview, _ explanation: GradeExplanation,
                   isProtected: Bool, fields: [String: Any], card: [String: Any]) -> Bool {
    let factors = explanation.factors
    guard !explanation.basis.isEmpty, !explanation.support.isEmpty, !explanation.outlook.isEmpty else { return false }
    if review.action == "verify" && factors.isEmpty {
        // A pair dispute discovered after measurement withdraws all claims about the combined card.
        // Require an explicit hold, including the public quote fields. Nil decoding alone is insufficient.
        let withdrawn = ["ceiling", "evidence_limit", "prediction", "within_one", "front_corners", "back_corners"]
        let hidden = ["ai_grade", "ai_expected", "ai_probs", "scan_grade", "condition_grade", "centring_grade",
                      "corners_seen", "back_corners_seen", "grading_gain", "long_gain", "judged_grade",
                      "judged_price", "long_grade", "long_price"]
        return (review.level == "unrated" || (!isProtected && review.level == "low")) &&
            fields["ai_paused"] as? Bool == true && fields["edge_status"] as? String == "pending" &&
            (fields["edge_ceilings"] as? [Any])?.isEmpty == true && withdrawn.allSatisfy { isAbsent(fields[$0]) } &&
            !review.advice.isEmpty && explanation.basis == review.advice && explanation.support == review.limiter &&
            hidden.allSatisfy { sameText(card[$0], "") } && isAbsent(card["ai_ev"]) &&
            (card["ai_prob_map"] as? [String: Any])?.isEmpty == true &&
            ["submission_eligible", "worth_grading", "long_shot"].allSatisfy { card[$0] as? Bool == false }
    }
    if isProtected {
        // The holder can obscure the edges. No measured limits or predictions are valid here.
        return factors.isEmpty && review.level == "unrated" && review.ceiling == nil && review.prediction == nil &&
            review.frontCorners == nil && review.backCorners == nil
    }
    guard factors.count == 2, factors.first?.area == "centering",
          factors.allSatisfy({ !$0.name.isEmpty && !$0.detail.isEmpty && ["front", "back", ""].contains($0.side) })
    else { return false }
    let limits = factors.compactMap(\.limit)
    let cap = limits.count == factors.count ? limits.min() : nil
    return cap == review.ceiling && limits.allSatisfy { (1...10).contains($0) } &&
        factors.allSatisfy { $0.binding == (cap != nil && cap != 10 && $0.limit == cap) }
}

/// Decodes a saved /api/state answer with the app's own models and prints what the app would
/// show for it. The models read leniently, so every value is also held against the file: a
/// field the models read as something else than what is written counts as a failed decode.
///
/// Returns 0 when it decoded, 1 when it did not, and with `strict` 2 when it decoded but the
/// file lacks fields the server is to send (or still carries ones it is to have dropped).
func checkStateFile(path: String, strict: Bool) -> Int32 {
    let url = URL(fileURLWithPath: (path as NSString).expandingTildeInPath)
    guard let data = try? Data(contentsOf: url) else {
        fputs("ERROR: cannot read \(url.path)\n", stderr)
        return 1
    }
    let raw: [String: Any]
    do {
        guard let object = try JSONSerialization.jsonObject(with: data) as? [String: Any] else {
            fputs("ERROR: \(url.path) is not a JSON object, so it is not an /api/state answer\n", stderr)
            return 1
        }
        raw = object
    } catch {
        fputs("ERROR: \(url.path) is not JSON: \(error.localizedDescription)\n", stderr)
        return 1
    }
    let state: AppState
    do {
        state = try JSONDecoder().decode(AppState.self, from: data)
    } catch {
        fputs("ERROR: the app's models could not decode \(url.path): \(error)\n", stderr)
        return 1
    }

    var failures: [String] = []
    var notSent: [String] = []
    var stillSent: Set<String> = []

    // ---- cards
    let rawCards = raw["cards"] as? [[String: Any]]
    if rawCards == nil {
        failures.append("\"cards\" is not a list of cards")
    } else if rawCards!.count != state.cards.count {
        failures.append("the file holds \(rawCards!.count) cards and \(state.cards.count) were decoded")
    }
    var cardsWithout: [String: Int] = [:]
    var mismatches: [String: (count: Int, first: String)] = [:]
    func mismatch(_ field: String, _ cardId: String) {
        let seen = mismatches[field]
        mismatches[field] = ((seen?.count ?? 0) + 1, seen?.first ?? cardId)
    }
    let textFields: [(String, KeyPath<Card, String>)] = [
        ("card_id", \.cardId), ("worth", \.worth), ("grading_gain", \.gradingGain), ("long_gain", \.longGain),
        ("grading_note", \.gradingNote), ("corners_seen", \.cornersSeen), ("closer_look", \.closerLook),
        ("judged_grade", \.judgedGrade), ("judged_price", \.judgedPrice), ("long_grade", \.longGrade),
        ("long_price", \.longPrice), ("centring_grade", \.centringGrade), ("scan_grade", \.scanGrade),
        ("condition_grade", \.conditionGrade), ("set_aside", \.setAside), ("triage", \.triage), ("miscut", \.miscut),
        ("ai_grade", \.aiGrade), ("ai_expected", \.aiExpected), ("ai_model", \.aiModel),
        ("protection", \.protection), ("front_original", \.frontOriginal), ("back_original", \.backOriginal),
    ]
    let flagFields: [(String, KeyPath<Card, Bool>)] = [
        ("unread", \.unread), ("needs_look", \.needsLook), ("worth_grading", \.worthGrading), ("long_shot", \.longShot),
    ]
    var oldTriage = 0
    var withoutEvidence = 0
    for (rawCard, card) in zip(rawCards ?? [], state.cards) {
        for field in addedCardFields where rawCard[field] == nil {
            cardsWithout[field, default: 0] += 1
        }
        for key in rawCard.keys where removedCardFields.contains(key) || key.hasPrefix("ev_") ||
            (key.hasPrefix("ai_") && !currentAIFields.contains(key)) {
            stillSent.insert(key.hasPrefix("ev_") ? "ev_*" : key)
        }
        if (rawCard["triage"] as? String) == "rescan_600" { oldTriage += 1 }

        for (field, keyPath) in textFields where !sameText(rawCard[field], card[keyPath: keyPath]) {
            mismatch(field, card.cardId)
        }
        for (field, keyPath) in flagFields where !sameFlag(rawCard[field], card[keyPath: keyPath]) {
            mismatch(field, card.cardId)
        }
        if !sameNumber(rawCard["load_place"], card.loadPlace) { mismatch("load_place", card.cardId) }
        if !sameNumber(rawCard["load_size"], card.loadSize) { mismatch("load_size", card.cardId) }
        if !sameText(rawCard["edit_version"], card.editVersion ?? "") { mismatch("edit_version", card.cardId) }
        if !sameText(rawCard["image_revision"], card.imageRevision ?? "") { mismatch("image_revision", card.cardId) }
        if let rawReview = rawCard["grade_review"] {
            if let fields = rawReview as? [String: Any], let review = card.gradeReview {
                if !sameText(fields["level"], review.level) || !sameText(fields["action"], review.action)
                    || !sameNumber(rawCard["ai_grade"], review.prediction)
                    || !sameNumber(rawCard["scan_grade"], review.ceiling)
                    || !sameNumber(rawCard["corners_seen"], review.frontCorners)
                    || !sameNumber(rawCard["back_corners_seen"], review.backCorners) {
                    mismatch("grade_review", card.cardId)
                }
                if let explanation = review.explanation {
                    if !validEvidence(review, explanation, isProtected: card.isProtected, fields: fields, card: rawCard) {
                        mismatch("grade_review.explanation", card.cardId)
                    }
                } else {
                    withoutEvidence += 1
                }
            } else {
                mismatch("grade_review", card.cardId)
            }
        }
        if let probs = rawCard["ai_prob_map"], (probs as? [String: Double]) != card.aiProbMap {
            mismatch("ai_prob_map", card.cardId)
        }

        if !isAbsent(rawCard["ladder"]) {
            let rawLadder = rawCard["ladder"] as? [[String: Any]]
            let rowsMatch = rawLadder.map { rows in
                rows.count == card.ladder.count && zip(rows, card.ladder).allSatisfy { rawRow, row in
                    sameText(rawRow["grade"], row.grade) && sameText(rawRow["price"], row.price)
                        && sameText(rawRow["net"], row.net) && sameText(rawRow["mark"], row.mark)
                        && sameFlag(rawRow["ruled_out"], row.ruledOut)
                }
            } ?? false
            if !rowsMatch { mismatch("ladder", card.cardId) }
        }
    }
    if withoutEvidence > 0 {
        notSent.append("cards[].grade_review.explanation (on \(withoutEvidence) cards)")
    }
    for (field, found) in mismatches.sorted(by: { $0.key < $1.key }) {
        failures.append("\(field): read differently from the file on \(found.count) card(s), first \(found.first)")
    }
    for field in addedCardFields {
        if let without = cardsWithout[field], without > 0 {
            notSent.append(without == state.cards.count ? "cards[].\(field)" : "cards[].\(field) (on \(without) of \(state.cards.count) cards)")
        }
    }

    // The app also reads older offline snapshots. In strict mode a current server must supply
    // these queues, including an explicit empty list when there is no repair or activity.
    for key in ["home", "activity", "scan_repairs"] where isAbsent(raw[key]) { notSent.append(key) }
    if let home = state.home, let written = raw["home"] as? [String: Any] {
        if let pass = home.cleanup {
            let counts = pass.counts
            if pass.version.isEmpty || pass.remaining != counts.pair + counts.identity + counts.rescan ||
                pass.offList < 0 || (pass.remaining > 0) != (pass.current != nil) ||
                pass.current?.cardID != pass.current?.scan.cardID {
                failures.append("Guided cleanup counts or the current scan are inconsistent")
            }
        } else {
            notSent.append("home.cleanup")
        }
        let tasks = written["tasks"] as? [[String: Any]] ?? []
        if home.tasks.count != tasks.count || !zip(tasks, home.tasks).allSatisfy({ json, action in
            sameText(json["card_id"], action.cardID) && sameText(json["kind"], action.kind)
                && sameNumber(json["count"], action.count)
        }) || (written["recent"] as? [String]) != home.recent {
            failures.append("Home tasks or recently added cards differ from the file")
        }
    }
    if let activity = state.recentActivity, let written = raw["activity"] as? [String: Any] {
        let ids = (written["items"] as? [[String: Any]])?.compactMap { $0["id"] as? String }
        if !sameNumber(written["cursor"], activity.cursor) || !sameNumber(written["added"], activity.added)
            || !sameNumber(written["edits"], activity.edits) || ids != activity.items.map(\.id) {
            failures.append("Activity counters or recent changes differ from the file")
        }
    }
    if let repairs = raw["scan_repairs"] as? [[String: Any]],
       repairs.compactMap({ $0["card_id"] as? String }) != state.scanRepairs?.map(\.cardID) {
        failures.append("Scan repair order differs from the file")
    }

    // ---- reader, totals, submission, stale measurements, settings, job
    if let rawReader = raw["reader"] {
        if let fields = rawReader as? [String: Any], let reader = state.reader {
            let reachableMatches: Bool = {
                if isAbsent(fields["reachable"]) { return reader.reachable == nil }
                guard let flag = fields["reachable"] as? Bool else { return false }
                return reader.reachable == flag
            }()
            if !sameText(fields["url"], reader.url) || !sameText(fields["model"], reader.model)
                || !sameText(fields["detail"], reader.detail) || !sameText(fields["checked_at"], reader.checkedAt)
                || !reachableMatches {
                failures.append("reader: read differently from the file")
            }
        } else {
            failures.append("reader: the file has one and it was not decoded")
        }
    } else {
        notSent.append("reader")
    }
    if let rawTotals = raw["totals"] {
        if let fields = rawTotals as? [String: Any], let totals = state.totals {
            if !sameNumber(fields["cards"], totals.cards) || !sameText(fields["value"], totals.value) {
                failures.append("totals: read differently from the file")
            }
        } else {
            failures.append("totals: the file has them and they were not decoded")
        }
    } else {
        notSent.append("totals")
    }
    if let rawSubmission = raw["submission"] {
        if let fields = rawSubmission as? [String: Any], let submission = state.submission {
            if !sameNumber(fields["cards"], submission.cards) || !sameText(fields["fees"], submission.fees)
                || !sameText(fields["raw_value"], submission.rawValue)
                || !sameText(fields["graded_value"], submission.gradedValue) || !sameText(fields["net"], submission.net) {
                failures.append("submission: read differently from the file")
            }
        } else {
            failures.append("submission: the file has it and it was not decoded")
        }
    } else {
        notSent.append("submission")
    }
    if let rawStale = raw["stale_measurements"] {
        if !sameNumber(rawStale, state.staleMeasurements) {
            failures.append("stale_measurements: read differently from the file")
        }
    } else {
        notSent.append("stale_measurements")
    }
    let rawSettings = raw["settings"] as? [String: Any] ?? [:]
    for (field, value) in [("reader_url", state.settings.readerURL), ("reader_model", state.settings.readerModel)] {
        if rawSettings[field] == nil {
            notSent.append("settings.\(field)")
        } else if !sameText(rawSettings[field], value) {
            failures.append("settings.\(field): read differently from the file")
        }
    }
    if let rawJob = raw["job"] as? [String: Any] {
        if rawJob["problem"] == nil {
            notSent.append("job.problem")
        } else if let job = state.job {
            let written = (rawJob["problem"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines)
            if written != job.problem { failures.append("job.problem: read differently from the file") }
        } else {
            failures.append("job: the file has one and it was not decoded")
        }
    }
    if !stillSent.isEmpty {
        notSent.append("(still sent, though removed: \(stillSent.sorted().joined(separator: ", ")))")
    }
    if oldTriage > 0 {
        notSent.append("(\(oldTriage) card(s) still carry the removed triage value rescan_600)")
    }

    // ---- what the app would show
    let cards = state.cards
    let kept = cards.filter { !CardLogic.isRescan($0) }
    func counted(_ flag: (Card) -> Bool) -> String {
        let all = cards.filter(flag).count
        let shown = kept.filter(flag).count
        return all == shown ? "\(all)" : "\(all) (\(shown) without hidden rescans)"
    }
    func cardCount(_ count: Int) -> String { "\(count) \(count == 1 ? "card" : "cards")" }
    func absent(_ key: String) -> String { raw[key] == nil ? "not sent" : "in the file, but not decoded" }
    let readerText: String = {
        guard let reader = state.reader else { return absent("reader") }
        let stateWord: String = switch reader.reachable {
        case true?: "answering"
        case false?: "NOT answering"
        case nil: "not checked yet"
        }
        let facts = [
            [reader.model, reader.url].filter { !$0.isEmpty }.joined(separator: " at "),
            reader.detail,
            reader.checkedAt.isEmpty ? "" : "checked \(reader.checkedAt)",
        ].filter { !$0.isEmpty }.joined(separator: "; ")
        return facts.isEmpty ? stateWord : "\(stateWord) (\(facts))"
    }()
    func shown(_ money: String) -> String { money.isEmpty ? "\"\"" : money }

    print("/api/state file: \(url.path)")
    print("  cards:               \(cards.count)" + (kept.count == cards.count ? "" : " (\(kept.count) kept, \(cards.count - kept.count) hidden as rescans)"))
    print("  unread:              \(counted(\.unread))")
    print("  worth grading:       \(counted(\.worthGrading))")
    print("  long shots:          \(counted(\.longShot))")
    print("  on closer-look list: \(counted { !$0.closerLook.isEmpty })")
    print("  reader:              \(readerText)")
    print("  totals:              " + (state.totals.map { "\(cardCount($0.cards)), value \(shown($0.value))" } ?? absent("totals")))
    print("  submission:          " + (state.submission.map {
        "\(cardCount($0.cards)), fees \(shown($0.fees)), raw \(shown($0.rawValue)), graded \(shown($0.gradedValue)), net \(shown($0.net))"
    } ?? absent("submission")))
    print("  stale_measurements:  \(state.staleMeasurements)" + (raw["stale_measurements"] == nil ? " (not sent)" : ""))
    if let job = state.job {
        print("  job:                 \(job.name), \(job.state)" + (job.problem.isEmpty ? "" : ", problem: \(job.problem)"))
    }
    if !notSent.isEmpty {
        print("  not sent by this server (the app shows these as empty):")
        for field in notSent { print("    - \(field)") }
    }

    fflush(stdout)   // the report first, then what is wrong with it
    if !failures.isEmpty {
        for failure in failures { fputs("FAIL: \(failure)\n", stderr) }
        fputs("DECODING FAILED: \(failures.count) problem(s) in \(url.path)\n", stderr)
        return 1
    }
    if strict && !notSent.isEmpty {
        fputs("DECODED, but the file does not match what the server is to send (--strict)\n", stderr)
        return 2
    }
    print("OK: decoded with the app's models; every checked value reads as the file has it")
    return 0
}

// MARK: - Entry

// With the path of a saved /api/state answer: decode that file and report (see checkStateFile).
// Without one: the self-tests below, as before.
let arguments = Array(CommandLine.arguments.dropFirst())
if arguments.contains("-h") || arguments.contains("--help") {
    print("usage: CardGradingSelfTest                              run the self-tests")
    print("       CardGradingSelfTest [--strict] <state.json>      decode a saved /api/state answer and report")
    print("       CardGradingSelfTest --match <guide export> <cards.csv> <library folder> [--limit N] [--cache FILE]")
    print("                           [--as-photo] [--examples N] [--show CARD_ID] [--results FILE]")
    print("                                                        measure, on the scans of a library, how well the")
    print("                                                        phone finds a card in the lists that it keeps;")
    print("                                                        --as-photo makes every scan worse first, --show")
    print("                                                        prints what was read on one card")
    exit(0)
}
// With --match: measure the offline matching on the scans of a real library (see MatchMeasurement.swift).
if let matchAt = arguments.firstIndex(of: "--match") {
    exit(await measureMatching(arguments: Array(arguments[(matchAt + 1)...])))
}
if let statePath = arguments.first(where: { !$0.hasPrefix("-") }) {
    exit(checkStateFile(path: statePath, strict: arguments.contains("--strict")))
}

do {
    try testFlexibleDecoding()
    testFiltersFollowServerFields()
    try testTriageAndServerLadder()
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
