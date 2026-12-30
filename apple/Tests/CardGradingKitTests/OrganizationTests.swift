import CryptoKit
import Foundation
import PDFKit
import Testing
@testable import CardGradingKit

@Suite("Shared review, import history and storage")
struct OrganizationTests {
    @Test("Shared faces stay on hold through Inbox refresh and a same-version identity lookup")
    func sharedInboxDecision() throws {
        let base: [String: Any] = [
            "card_id": "Box-1", "target_id": "", "kind": "pair", "version": "v",
            "reason": "Check", "later": false, "status": "review", "can_read": false, "read": false
        ]
        func read<T: Decodable>(_ type: T.Type, _ changes: [String: Any]) throws -> T {
            let data = try JSONSerialization.data(withJSONObject: base.merging(changes) { _, new in new })
            return try JSONDecoder().decode(type, from: data)
        }
        let original = try read(IdentityItem.self, [:])
        #expect(original.canEdit(original))
        #expect(!original.canEdit(nil))
        let current = try read(IdentityItem.self, ["page_dispute": false])
        #expect(current.canEdit(original) && current.imageHoldMessage == nil)
        for flag: Any in [true, NSNull(), 1, "false"] {
            let conflict = try read(IdentityItem.self, ["page_dispute": flag, "shared_image": false])
            #expect(conflict.sharedImage == true && conflict.pageDispute == true)
            #expect(!conflict.canEdit(conflict) && !original.canEdit(conflict))
            #expect(conflict.imageHoldMessage?.contains("original image") == true)
            let restored = try JSONDecoder().decode(IdentityItem.self, from: JSONEncoder().encode(conflict))
            #expect(conflict == restored && !restored.canEdit(restored))
        }
        let disputed: [String: Any] = [
            "page_dispute": true, "shared_image": true, "facts": [], "candidates": [],
            "fields": ["year": "", "brand": "", "card_number": "", "player": ""]
        ]
        let originalPair = try read(IdentityDetail.self, disputed)
        let duplicate = try read(IdentityItem.self, ["shared_image": true])
        #expect(!duplicate.matchesDetail(originalPair.item))
        #expect(originalPair.imageHoldMessage?.contains("original image") == true)
        let warning = "Compare both sides. This original is part of a different pair."
        let explained = try read(IdentityDetail.self, disputed.merging(["warning": warning]) { _, new in new })
        #expect(explained.imageHoldMessage == warning)
        #expect(duplicate.imageHoldMessage?.contains("share a file") == true)
        for unexpected: Any in [NSNull(), [], 1] {
            let malformed = try read(IdentityItem.self, ["shared_faces": unexpected])
            #expect(!malformed.canEdit(malformed))
        }
        let prior = try read(ReviewItem.self, [:])
        #expect(!prior.needsSeparateImages)
        let names = "Box-1 front · Box-2 back"
        for claim: Any in [true, NSNull(), "false", 1] {
            let changes: [String: Any] = ["shared_image": claim, "shared_faces": names]
            let item = try read(ReviewItem.self, changes)
            let queue = try read(IdentityItem.self, changes)
            #expect(queue.version == original.version)
            #expect(!queue.canEdit(original) && !original.canEdit(queue) && !queue.canEdit(queue))
            let cached = try JSONDecoder().decode(ReviewItem.self, from: JSONEncoder().encode(item))
            #expect(cached.needsSeparateImages && cached.sharedFaces == names)
        }
    }

    @Test("A disputed price cannot erase a verified pair or protected-card warning")
    func disputedPairWarnings() throws {
        let verify = "Compare both images with the physical card before relying on these measurements."
        let protected = "Automatic grading is paused for protected cards."
        func cached(_ note: String, protection: String = "", action: String = "verify", paused: Bool = true) throws -> Card {
            let review: [String: Any] = ["ai_paused": paused, "action": action, "advice": verify]
            let payload: [String: Any] = [
                "card_id": "c", "grade_review": review, "protection": protection,
                "price_unconfirmed": true, "price_ungraded": "10.00", "price_psa8": "150.00",
                "worth_grading": true, "grading_gain": "115.00", "grading_note": note,
            ]
            let card = try JSONDecoder().decode(Card.self, from: JSONSerialization.data(withJSONObject: payload))
            let reopened = try JSONDecoder().decode(Card.self, from: JSONEncoder().encode(card))
            #expect(reopened.priceUngraded.isEmpty && reopened.pricePsa8.isEmpty && !reopened.worthGrading)
            #expect(reopened.gradingGain.isEmpty && reopened.ladder.isEmpty)
            return reopened
        }
        #expect(try cached(verify).gradingNote == verify)
        #expect(try cached(protected, protection: "reused").gradingNote == protected)
        #expect(try cached(verify + " Earn $115.").gradingNote.isEmpty)
        #expect(try cached(verify, action: "inspect").gradingNote.isEmpty)
        #expect(try cached(verify, paused: false).gradingNote.isEmpty)
        #expect(try cached(protected).gradingNote.isEmpty)
    }

    @Test("A paused scan can show a verified upper bound only in the evidence review")
    func partialScanEvidence() throws {
        func cached(_ fields: [String: Any] = [:]) throws -> Card {
            var review: [String: Any] = [
                "ai_paused": true, "action": "rescan", "conflict": false, "dpi": 600,
                "front_corners": 2, "back_corners": 2, "ceiling": 6, "evidence_limit": 6,
                "warnings": ["Check both original pages."],
            ]
            review.merge(fields) { _, new in new }
            let payload: [String: Any] = [
                "card_id": "c", "front_file": "front.tif", "back_file": "back.tif",
                "backing_sites": "front bottom-left|back top-right", "grade_review": review,
                "scan_grade": "6", "ai_grade": "10", "grading_gain": "450.00", "worth_grading": true,
            ]
            let card = try JSONDecoder().decode(Card.self, from: JSONSerialization.data(withJSONObject: payload))
            return try JSONDecoder().decode(Card.self, from: JSONEncoder().encode(card))
        }
        let partial = try cached()
        #expect(partial.measuredBackingCount == 2 && partial.visibleEvidenceLimit == 6)
        let perfect = try cached(["ceiling": 10, "evidence_limit": 10])
        #expect(perfect.gradeReview?.evidenceLimit == nil && perfect.visibleEvidenceLimit == nil)
        #expect(partial.gradeReview?.warnings == ["Check both original pages."])
        #expect(partial.aiGradingPaused && !partial.hasAIGrade && !partial.canRequestAIGrade)
        #expect(partial.review.grade == nil && partial.review.comparison == nil)
        #expect(CardLogic.primaryGrade(of: partial) == nil && CardLogic.scanEstimateLabel(partial) == nil)
        #expect(partial.gradingGainAmount == nil && !partial.meetsGradingTarget)
        #expect(!LadderRow(grade: "7", ruledOut: true).aboveLimit(for: partial))
        for value: Any in [NSNull(), "6", true, 0, -1, 6.5, 7, 11] as [Any] {
            let card = try cached(["evidence_limit": value])
            #expect(card.visibleEvidenceLimit == nil && card.aiGradingPaused)
        }
        let disputed: [[String: Any]] = [
            ["action": "verify"], ["action": "measure"], ["action": "unknown"], ["conflict": true],
            ["prediction": 6], ["front_corners": 5], ["back_corners": NSNull()], ["dpi": 0],
            ["ceiling": 7], ["ai_paused": "true"], ["front_corners": 0, "back_corners": 0],
        ]
        for changes in disputed {
            let card = try cached(changes)
            #expect(card.visibleEvidenceLimit == nil)
        }
        for field in [\Card.protection, \Card.edgeReview, \Card.cornerTipReview, \Card.scanGrade] {
            var card = partial
            card[keyPath: field] = "other"
            #expect(card.visibleEvidenceLimit == nil)
        }
        let legacy = #"{"card_id":"old","scan_grade":"9","ai_grade":"9","backing_sites":"none","grade_review":{"ai_paused":false}}"#
        let old = try JSONDecoder().decode(Card.self, from: Data(legacy.utf8))
        #expect(old.aiGradingPaused && old.visibleEvidenceLimit == nil && old.review.grade == nil)
        let noBound = #"{"card_id":"old","grade_review":{"ai_paused":true,"ceiling":9,"conflict":false,"action":"rescan"}}"#
        let held = try JSONDecoder().decode(Card.self, from: Data(noBound.utf8))
        #expect(held.gradeReview?.evidenceLimit == nil && held.visibleEvidenceLimit == nil)
        var card = partial
        card.backingReview = "back top-right"
        #expect(card.measuredBackingCount == nil && card.visibleEvidenceLimit == nil)
        card = partial
        card.backingSites = "front top-left|front top-right|front bottom-left"
        #expect(card.measuredBackingCount == nil && card.visibleEvidenceLimit == nil)
        card.backingSites = "none"
        #expect(card.measuredBackingCount == 0)
        for sites in ["", "missing", "alignment", "pair", "unverified", "front top-left|front top-left"] {
            card.backingSites = sites
            #expect(card.measuredBackingCount == nil && card.visibleEvidenceLimit == nil)
        }
        card = partial
        card.measurementHold = "yes"
        #expect(card.visibleEvidenceLimit == nil)
        card = partial
        card.backingConflicts = "front bottom-left"
        #expect(card.visibleEvidenceLimit == nil)
        card = partial
        card.backFile = card.frontFile
        #expect(card.visibleEvidenceLimit == nil)
    }

    @Test("Scanned cards require owner-first, exact quotes and a separate raw price")
    func scanPriceSources() throws {
        let json = #"""
        {"card_id":"c","front_file":"a","back_file":"b","own_grade":"8","ai_grade":"7",
         "price_ungraded":"10.00","price_psa7":"125.00","value":"30.00","worth":"30.00",
         "judged_grade":"7","judged_price":"125.00","grading_gain":"90.00","worth_grading":true,
         "review_summary":{"source":"ai","grade":7,"recommendation":"Consider grading","reason":"Stale",
             "comparison":{"grade":7,"raw":1000,"price":12500,"gain":9000,"fee":2500,"above_limit":false}}}
        """#
        var card = try JSONDecoder().decode(Card.self, from: Data(json.utf8))
        #expect(card.review.source == .owner && card.review.grade == 8 && card.review.comparison == nil)
        #expect(card.gradingGainAmount == nil && !card.meetsGradingTarget)
        #expect(LadderRow(grade: "7", mark: "judged").source(for: card) == nil)
        #expect(card.rawQuoteAmount == 10 && card.worthAmount == 30)
        card.ownGrade = ""
        #expect(card.gradingGainAmount == 90 && card.meetsGradingTarget)
        card.aiGrade = "8"
        #expect(card.gradingGainAmount == nil && card.review.comparison == nil && card.review.grade == 8)
        card.ownGrade = "8"
        card.aiGrade = "7"
        card.pricePsa8 = "150.00"
        card.judgedGrade = "8"
        card.judgedPrice = "150.00"
        card.gradingGain = "115.00"
        #expect(card.gradingGainAmount == 115)
        card.aiEV = AIGradeValue(rawValue: 30)
        #expect(card.modelPriceBasis == "your value")
        card.aiEV?.rawValue = 10
        #expect(card.modelPriceBasis == "the raw quote")
        card.aiEV?.rawValue = 40
        #expect(card.modelPriceBasis == nil)
        card.aiEV?.rawValue = 30
        for invalid in ["", "0", "-1", "NaN", "inf"] {
            card.priceUngraded = invalid
            #expect(card.modelPriceBasis == nil && card.rawQuoteAmount == nil)
            #expect(card.gradingGainAmount == nil && !card.meetsGradingTarget)
        }
    }

    private func library() throws -> AppState {
        let snapshot = """
        {"library":"Sports","home":{"source":{"key":"a","name":"Sports","host":"home","label":"Mac"},
          "tasks":[],"batch":"A","recent":["1"],"boxes":[],
          "loads":[{"id":"new","batch":"A","scanned_at":"today","card_ids":["2","1"],"captured":3,
            "added":2,"linked":0,"matches":0,"removed":1,"priced":1,"value":"2.75","measured":2,"graded":0,
            "identified":1,"aside":1,"waiting":{"grade":2}}],
          "inbox":{"items":[
            {"card_id":"3","kind":"pair","target_id":"","reason":"Different players","later":false,"version":"v1"},
            {"card_id":"2","kind":"duplicate","target_id":"3","reason":"Compare","later":false,"version":"v2"},
            {"card_id":"1","kind":"identity","target_id":"","reason":"Name","later":true,"version":"v3"}],
            "identified":1,"opportunities":[],"resume":"new","resume_version":"first","resume_group":"duplicate","resume_card":"2"},
          "storage":{"containers":[{"id":"box:A","kind":"box","name":"A","card_ids":["3"]},
            {"id":"binder:B","kind":"binder","name":"B","card_ids":["2","1"]}],
            "pulls":[{"card_id":"3","state":"pulled","kinds":[],"version":"out"},
              {"card_id":"2","state":"waiting","kinds":["review","aside"],"version":"next"},
              {"card_id":"1","state":"returned","kinds":["review"],"version":"done"}],
            "copies":[{"card_ids":["1","3"],"measured":2,"leaders":["3","1"],"limit":7}]}},
          "cards":[{"card_id":"1","batch":"A","scanned_at":"today","load_id":"new",
            "location":{"box":"","row":"","divider":"","binder":"B","page":"10","slot":"2",
              "container":"binder:B","custom":true,"title":"Binder B · Page 10 · Slot 2"}},
            {"card_id":"2","batch":"A","scanned_at":"today","load_id":"new"},
            {"card_id":"3","batch":"A","scanned_at":"today","load_id":"old"}]}
        """
        let state = try JSONDecoder().decode(AppState.self, from: Data(snapshot.utf8))
        return try JSONDecoder().decode(AppState.self, from: JSONEncoder().encode(state))
    }

    @Test("An import never widens to another import in the same second or a deleted receipt")
    func receipt() throws {
        let state = try library()
        let home = try #require(state.home)
        let load = try #require(home.receipt(for: ["1", "2"]))
        #expect(CardLogic.loadKey(state.cards[0]) != CardLogic.loadKey(state.cards[2]))
        #expect(home.receipt(for: ["1","3"]) == nil)
        #expect(home.receipt(for: []) == nil)
        #expect(load.valueLabel == "$2.75")
        #expect(load.summary(remaining: 2) == "2 added · 1 removed · 2 to review")
        #expect(home.inbox?.resume == load.id)
        #expect(home.inbox?.resumeGroup == "duplicate" && home.inbox?.resumeCard == "2")
        #expect(home.reviewItems(group: "").map(\.id) == ["3","2"])
        #expect(home.reviewItems(loadID: load.id).map(\.id) == ["2","1"])
        #expect(home.reviewItems(loadID: load.id, group: "").map(\.id) == ["2"])
        #expect(home.reviewItems(loadID: load.id, group: "later").map(\.id) == ["1"])
        #expect(home.reviewItems(loadID: "removed").isEmpty)
    }

    @Test("A receipt keeps backing and corner checks independent of inbox decisions and copy labels")
    func receiptEvidence() throws {
        let snapshot = """
        {"id":"load","batch":"Box","scanned_at":"today","card_ids":["b","a","c","d"],
         "first_card_id":"removed","captured":5,"added":4,"linked":0,"matches":0,"removed":1,"priced":4,
         "value":"5.75","measured":4,"graded":0,"identified":4,"aside":0,"waiting":{},
         "coverage":{"incomplete":["a","b","a","outside"],"unknown":[],"unverified":["d"],
         "inspect":["c"],"rescan":["b"],"copies":[],"protected":[],"artifacts":["a"],"reviewed":2,
         "backing":{"a":8,"b":0,"c":6,"outside":3}}}
        """
        let receipt = try JSONDecoder().decode(ImportReceipt.self, from: Data(snapshot.utf8))
        let load = try JSONDecoder().decode(ImportReceipt.self, from: JSONEncoder().encode(receipt))
        #expect(load.firstCardID == "removed")
        #expect(load.evidenceIDs(.incomplete) == ["b", "a"])
        #expect(load.evidenceIDs(.backing) == ["b", "c"])
        #expect(load.evidenceIDs(.unverified) == ["d"])
        #expect(load.evidenceIDs(.inspect) == ["c"])
        #expect(load.evidenceIDs(.rescan) == ["b"])
        #expect(load.evidenceIDs(.artifacts) == ["a"])
        #expect(load.summary(remaining: 0).contains("2 with incomplete coverage"))
        #expect(load.summary(remaining: 0).contains("1 to inspect"))
        #expect(!load.summary(remaining: 0).contains("Reviewed"))
    }

    @Test("A saved snapshot preserves physical neighbors and pulls independently of scan order")
    func storage() throws {
        let state = try library()
        let storage = try #require(state.home?.storage)
        let card = state.cards[0]
        #expect(storage.neighbors(of: card).previous == "2")
        #expect(storage.neighbors(of: card).next == nil)
        #expect(storage.copies.first?.leaders == ["3", "1"])
        #expect(storage.list(reason: "review").map(\.id) == ["2", "1"])
        #expect(storage.list(container: "binder:B", reason: "aside", state: "waiting").map(\.id) == ["2"])
        #expect(storage.list(container: "gone").isEmpty)
        #expect(storage.list(state: "pulled").first?.reasons == "Ready to return")
        #expect(storage.list(within: ["1","2"]).map(\.id) == ["2","1"])
        #expect(storage.list(within: []).isEmpty)
        let found = CardLogic.filterAndSort(cards: state.cards, search: "binder 10", batch: "A", filter: .all,
                                           sort: .storage, activeSet: nil, storage: storage)
        #expect(found.map(\.id) == ["1"])
        let ordered = CardLogic.filterAndSort(cards: state.cards, search: "", batch: "", filter: .all,
                                             sort: .storage, activeSet: nil, storage: storage)
        #expect(ordered.map(\.id) == ["3","2","1"])
    }

    @Test("PDFs repeat headings, follow physical order and hide unconfirmed set guesses")
    func printStorage() throws {
        let state = try library()
        let storage = try #require(state.home?.storage)
        let entries = Array(repeating: storage.pulls, count: 4).flatMap { $0 }
        let data = try StoragePaper.pulls(entries).render(library: "Cards", cards: state.cards)
        let document = try #require(PDFDocument(data: data))
        #expect(document.pageCount == 2)
        for i in 0..<document.pageCount {
            let text = try #require(document.page(at: i)?.string)
            #expect(text.contains("Location") && text.contains("Reasons") && text.contains("Page \(i + 1) of 2"))
        }
        let text = try #require(document.page(at: 0)?.string)
        let outside = try #require(text.range(of: "Ready to return"))
        let waiting = try #require(text.range(of: "Set aside"))
        #expect(outside.lowerBound < waiting.lowerBound)
        var cards = state.cards
        cards[0].year = "1982"
        cards[0].brand = "Unchecked"
        let labels = try StoragePaper.labels(storage.containers).render(library: "Cards", cards: cards)
        let names = try #require(PDFDocument(data: labels)?.string)
        #expect(names.contains("Binder B") && names.contains("2 cards") && !names.contains("Unchecked"))
        #expect(throws: APIError.self) {
            try StoragePaper.pulls(storage.pulls).render(library: "Changed", cards: [])
        }
    }

    @Test("A move omits inactive fields and validates the final consecutive slot")
    func destination() throws {
        let state = try library()
        var draft = StorageDestination(state.cards[0].location)
        #expect(draft.inBinder && draft.fields["page"] == "10")
        draft.inBinder = false
        #expect(draft.issue(count: 2) != nil)
        draft.box = "  1975  "
        draft.row = "Top"
        draft.slot = "9999999"
        #expect(draft.fields["binder"] == "" && draft.fields["page"] == "" && draft.fields["box"] == "1975")
        #expect(draft.issue(count: 2) != nil && draft.issue(count: 1) == nil)
        draft.slot = "0"
        #expect(draft.issue(count: 1) != nil)
        draft.slot = ""
        #expect(draft.issue(count: 3) == nil)
    }
}

@Suite("Evidence and identity checks on submission amounts")
struct SubmissionEligibilityTests {
    private static let numberNote = "looked up by its card number alone: the card's name was not read with certainty"
    private static let sites = ["front", "back"].flatMap { side in
        ["top-left", "top-right", "bottom-left", "bottom-right"].map { side + " " + $0 }
    }.joined(separator: "|")

    private func card(_ extra: [String: Any] = [:], edge: String = "clear",
                      legacy: Bool = false, withReview: Bool = true) throws -> Card {
        let comparison: [String: Any] = ["grade": 8, "raw": 1000, "price": 15000, "fee": 2500, "net": 12500,
                                           "gain": 11500, "break_even": 3500, "above_limit": false]
        let summary: [String: Any] = ["source": "owner", "grade": 8, "recommendation": "Consider grading",
                                      "reason": "An old snapshot", "comparison": comparison]
        let review: [String: Any] = ["front_corners": 4, "back_corners": 4, "ceiling": 9, "ai_paused": false,
                                     "action": "inspect", "edge_status": edge]
        var row: [String: Any] = [
            "card_id": "scan", "year": "1976", "front_file": "front.jpg", "back_file": "back.jpg",
            "own_grade": "8", "scan_grade": "9", "triage": "submit", "price_ungraded": "10",
            "price_psa8": "150", "price_psa9": "210", "price_psa10": "500", "worth": "10",
            "judged_grade": "8", "judged_price": "150", "grading_gain": "115", "worth_grading": true,
            "long_grade": "9", "long_price": "210", "long_gain": "175", "long_shot": true,
            "review_summary": summary, "grade_review": review, "set_aside": "worth grading: about $115",
            "ladder": [["grade": "8", "price": "150", "net": "115"]]
        ]
        if !legacy {
            row["submission_eligible"] = true
            row["price_unconfirmed"] = false
        }
        if !withReview { row.removeValue(forKey: "grade_review") }
        row.merge(extra) { _, new in new }
        return try JSONDecoder().decode(Card.self, from: JSONSerialization.data(withJSONObject: row))
    }

    @Test("A previously excluded grade cannot become profitable after losing evidence")
    func plannerProceeds() throws {
        let payload = """
        {"card_id":"scan","edit_version":"shown","group":"inspect","in_focus":true,"reason":"","queued":false,
         "raw":1000,"cost":2500,"gain":11500,"target_grade":8,"break_even":8,
         "ladder":[{"grade":8,"price":15000,"net":12500,"gain":11500,"above_limit":false},
                   {"grade":10,"price":50000,"net":47500,"gain":46500,"above_limit":true}],
         "inspection":{"checks":{},"note":"","stale":false}}
        """
        let plan = try JSONDecoder().decode(GradeDecision.self, from: Data(payload.utf8))
        let current = try card(["edit_version": "shown"])
        #expect(plan.supportsProceeds(for: current))
        #expect(plan.aboveLimit(plan.ladder[1], for: current))
        let changes: [[String: Any]] = [["edit_version": "later"], ["front_file": ""], ["protection": "manual"],
                                        ["submission_eligible": false], ["price_psa8": "151"], ["price_ungraded": "11"],
                                        ["grading_status": "submitted"], ["grading_conflict": "Check return"],
                                        ["back_corners_seen": "3"], ["grade_review": ["action": "verify"]]]
        for fields in changes {
            let held = try card(fields.merging(["edit_version": "shown"]) { old, _ in old })
            #expect(!plan.supportsProceeds(for: held))
        }
        for edit in [("\"inspect\"", "\"rescan\""), ("11500", "null"), ("47500", "null"), ("12500", "13500")] {
            let altered = payload.replacingOccurrences(of: edit.0, with: edit.1)
            let response = try JSONDecoder().decode(GradeDecision.self, from: Data(altered.utf8))
            #expect(response.supportsProceeds(for: current) == (edit.0 == "47500"))
        }
    }

    @Test("Number-only candidates never become another player's raw price or editable quotes")
    func numberOnly() throws {
        for note in [Self.numberNote, "no sales; " + Self.numberNote + "; check printing"] {
            let legacy = try card(["price_note": note, "price_product": "Other player", "value": "30"], legacy: true)
            #expect(legacy.hasUnconfirmedPrice && legacy.rawQuoteAmount == nil && legacy.worthAmount == 30)
            #expect(legacy.gradingGainAmount == nil && !legacy.meetsHigherTarget && !legacy.meetsGradingTarget)
            #expect(!CardLogic.hasAnyPrice(legacy) && CardLogic.bestPricedGrade(legacy) == nil)
            #expect(legacy.review.recommendation == "Check identity" && legacy.review.comparison == nil)
            #expect(!legacy.setAside.isEmpty && !legacy.setAside.contains("$"))
            #expect(legacy.priceProduct == "Other player" && legacy.ownGrade == "8" && legacy.priceNote == note)
            #expect(legacy.ladder.isEmpty && legacy.judgedPrice.isEmpty && legacy.longPrice.isEmpty)
            #expect(CardEditDraft(legacy).values.pricePsa8.isEmpty)
            let manual = try card(["price_note": note, "price_product": "entered by hand"])
            #expect(!manual.hasUnconfirmedPrice && manual.submissionGainAmount == 115)
        }
        for flag: Any in [true, "false", NSNull()] {
            let candidate = try card(["price_unconfirmed": flag])
            #expect(candidate.rawQuoteAmount == nil && candidate.submissionGainAmount == nil)
            #expect(candidate.worthAmount == 0 && candidate.personalGradeScenario == nil)
        }
    }

    @Test("A complete compact receipt can omit sites. Incomplete legacy evidence cannot fund a submission.")
    func summaryReceipts() throws {
        let clear = try card()
        #expect(clear.submissionGainAmount == 115 && clear.hasSubmissionQuote && clear.meetsGradingTarget)
        #expect(clear.review.comparison?.gain == 11500)
        let restored = try JSONDecoder().decode(Card.self, from: JSONEncoder().encode(clear))
        #expect(restored.submissionEligible == true && restored.priceUnconfirmed == false)
        #expect(restored.submissionGainAmount == 115)
        let verified = try card(["backing_sites": Self.sites], legacy: true)
        #expect(verified.submissionGainAmount == 115)
        for fields: [String: Any] in [[:], ["backing_sites": ""], ["backing_sites": "front top-left"],
                                      ["backing_sites": "bad"], ["backing_sites": Self.sites, "measurement_hold": "yes"]] {
            let held = try card(fields, legacy: true)
            #expect(held.submissionGainAmount == nil && !held.meetsGradingTarget && held.longGainAmount == nil)
            #expect(held.review.comparison == nil && held.review.recommendation != "Consider grading")
        }
        for flag: Any in [false, "true", NSNull()] {
            let blocked = try card(["submission_eligible": flag])
            #expect(blocked.gradingGainAmount == nil && blocked.longGainAmount == nil)
        }
        let noRaw = try card(["price_ungraded": ""])
        #expect(noRaw.hasSubmissionQuote && noRaw.submissionGainAmount == nil)
        #expect(noRaw.review.comparison == nil && noRaw.personalGradeScenario == nil)
    }

    @Test("Unverified backing can retain a labelled personal scenario without any payout")
    func personalScenario() throws {
        for edge in ["pending", "incomplete", "sensitive"] {
            let held = try card(["submission_eligible": false, "grading_gain": "", "judged_price": ""], edge: edge)
            #expect(held.submissionGainAmount == nil && held.longGainAmount == nil && !held.meetsGradingTarget)
            #expect(held.review.comparison == nil && held.personalGradeScenario?.gain == 11500)
            #expect(!held.setAside.isEmpty && !held.setAside.contains("$"))
        }
        for fields in [["protection": "manual"], ["own_grade": "9"], ["price_psa8": "20"],
                       ["price_ungraded": "8"], ["measurement_hold": "yes"]] {
            let held = try card(fields, edge: "pending")
            #expect(held.personalGradeScenario == nil && held.submissionGainAmount == nil)
        }
    }

    @Test("A paused owner comparison can use only the matching hypothetical ladder amount")
    func personalLadder() throws {
        let comparison: [String: Any] = ["grade": 8, "raw": 1000, "price": 15000, "fee": 2500,
                                          "break_even": 3500, "above_limit": false]
        let summary: [String: Any] = ["source": "owner", "grade": 8, "recommendation": "Check saved scans",
                                      "reason": "Review the edges", "comparison": comparison]
        let row = ["grade": "8", "price": "150", "net": "115"]
        var data: [String: Any] = ["grading_gain": "", "submission_eligible": false, "review_summary": summary]
        let held = try card(data, edge: "pending")
        #expect(held.personalGradeScenario?.gain == 11500 && held.personalGradeScenario?.net == nil)
        #expect(held.submissionGainAmount == nil && held.review.comparison == nil && !held.meetsGradingTarget)
        for rows in [[], [row, row], [["grade": "7", "price": "150", "net": "115"]],
                     [["grade": "8", "price": "155", "net": "115"]], [["grade": "8", "price": "150", "net": "125"]]] {
            data["ladder"] = rows
            #expect(try card(data, edge: "pending").personalGradeScenario == nil)
        }
        let stale = try card(["price_ungraded": "11"])
        #expect(stale.submissionGainAmount == nil && stale.review.comparison == nil)
    }

    @Test("A pre-1980 limit is not a grade. Keep only explicitly hypothetical guide ladder outcomes.")
    func ceilingOnly() throws {
        for grade in ["7", "8"] {
            let scan = try card(["own_grade": "", "ai_grade": "", "judged_grade": grade,
                                 "price_psa" + grade: "125", "judged_price": "125", "grading_gain": "90",
                                 "submission_eligible": false])
            #expect(scan.review.grade == 9 && scan.review.source == .scan && scan.review.comparison == nil)
            #expect(scan.review.recommendation == "Grade needed")
            #expect(scan.gradingGainAmount == nil && scan.longGainAmount == nil && !scan.meetsGradingTarget)
            let rung = LadderRow(grade: grade, price: "125", net: "90")
            #expect(rung.scenarioGain(for: scan) == 90 && rung.source(for: scan) == nil)
        }
        let guide = Card(cardId: "guide", scanGrade: "9", gradingGain: "90")
        #expect(guide.guideScenarioOnly && guide.gradingGainAmount == 90 && guide.submissionGainAmount == nil)
    }

    @Test("The next grade must be a supported, exact quote within both limits")
    func higherGrade() throws {
        func filtered(_ card: Card) -> [Card] {
            CardLogic.filterAndSort(cards: [card], search: "", batch: "", filter: .longshot, sort: .scan, activeSet: nil)
        }
        let allowed = try card()
        #expect(allowed.longGainAmount == 175 && filtered(allowed).count == 1)
        for source in ["own_grade", "ai_grade"] {
            var fields = ["own_grade": "", "judged_grade": "9", "judged_price": "210", "long_grade": "10",
                          "long_price": "500", "long_gain": "465", "grading_gain": "175"]
            fields[source] = "9"
            let limited = try card(fields)
            #expect(limited.gradingGainAmount == 175 && limited.longGainAmount == nil)
            #expect(!limited.meetsHigherTarget && filtered(limited).isEmpty)
            let rung = LadderRow(grade: "10", price: "500", net: "465", mark: "long")
            #expect(rung.aboveLimit(for: limited) && rung.scenarioGain(for: limited) == nil)
        }
        let stale = try card(["long_price": "500"])
        #expect(stale.longGainAmount == nil && filtered(stale).isEmpty)
    }

    @Test("Automatic quotes must match the saved title, printing and number, including cached receipts")
    func guideIdentity() throws {
        let title = "REGGIE JACKSON"
        let base: [String: Any] = ["player": title, "card_code": "1981-FLEER-79-JACKSON", "year": "1981",
                                  "brand": "FLEER", "card_number": "79", "price_product": "price guide: REGGIE JACKSON #79 (fixture)"]
        let other = "price guide: REGGIE JACKSON (PORTRAIT) #79 (fixture)"
        for change: [String: Any] in [
            ["card_code": ""], ["player": ""], ["card_number": "79A"], ["player": "JACKSON"],
            ["player": "OTHER PLAYER"], ["price_product": "price guide: OTHER PLAYER #79"],
            ["price_product": other, "price_note": "2 variations of this card are listed. Prices are for the cheapest"],
            ["price_product": other, "player": "REGGIE JACKSON (BATTING)"], ["unread": true],
            ["price_note": Self.numberNote, "price_unconfirmed": false]
        ] {
            let stale = try card(base.merging(change) { _, new in new })
            let cached = try JSONDecoder().decode(Card.self, from: JSONEncoder().encode(stale))
            for candidate in [stale, cached] {
                #expect(candidate.hasUnconfirmedPrice && candidate.rawQuoteAmount == nil && candidate.worthAmount == 0)
                #expect(candidate.submissionGainAmount == nil && !candidate.meetsHigherTarget)
                #expect(candidate.review.recommendation == "Check identity" && candidate.unreliableSubmission)
                #expect(CardEditDraft(candidate).values.pricePsa8.isEmpty && candidate.ladder.isEmpty)
            }
        }
        for change: [String: Any] in [
            [:], ["price_note": "2 variations of this card are listed. Prices are for the base card"],
            ["price_product": other, "player": "REGGIE JACKSON (PORTRAIT)"],
            ["price_product": "price guide: REGGIE JACKSON (ALL STAR) #79 (Guide)"],
            ["price_product": "price guide: REGGIE JACKSON (PHOTO CREDIT) #79"],
            ["price_product": "entered by hand", "player": "", "card_code": "", "price_note": Self.numberNote]
        ] {
            let match = try card(base.merging(change) { _, new in new })
            #expect(!match.hasUnconfirmedPrice && match.rawQuoteAmount == 10 && match.submissionGainAmount == 115)
        }
    }

    @Test("Legacy scan remnants, duplicate images and conflicting grades cannot fund a submission")
    func incompleteEvidence() throws {
        for legacy in [true, false] {
            for change: [String: Any] in [
                ["front_file": "", "back_file": "", "condition_grade": "6", "corners_seen": "2"],
                ["back_file": " "], ["front_file": "back.jpg"], ["front_file": ""],
                ["back_corners_seen": "3"], ["corners_seen": "2"], ["condition_grade": "6"], ["centring_grade": "7"]
            ] {
                let row = try card(change.merging(["backing_sites": Self.sites]) { saved, _ in saved }, legacy: legacy)
                let cached = try JSONDecoder().decode(Card.self, from: JSONEncoder().encode(row))
                #expect(cached.submissionGainAmount == nil && !cached.hasSubmissionQuote && !cached.meetsGradingTarget)
                #expect(cached.personalGradeScenario == nil && cached.review.comparison == nil)
                #expect(!cached.meetsHigherTarget && cached.unreliableSubmission)
            }
        }
        for name in ["condition_grade", "scan_grade", "centering_worst", "back_corners_seen", "corners_seen"] {
            let row = try card(["front_file": "", "back_file": "", "scan_grade": "", "price_product": "entered by hand"]
                .merging([name: "4"]) { _, n in n }, withReview: false)
            #expect(row.submissionGainAmount == nil && row.review.comparison == nil)
        }
        let explicit = try card(["front_file": "", "back_file": "", "scan_grade": "",
                                 "price_product": "entered by hand", "long_gain": "999"], withReview: false)
        let malformed = try card(["grade_review": NSNull()])
        #expect(malformed.submissionGainAmount == nil)
        #expect(explicit.submissionGainAmount == 115 && explicit.longGainAmount == nil)
        let counted = try card(["backing_sites": "", "corners_seen": "4", "back_corners_seen": "4"])
        #expect(counted.submissionGainAmount == 115)
        let missing = try card(["backing_sites": "", "front_original": "original.tif"])
        #expect(missing.submissionGainAmount == nil)
    }

    @MainActor @Test("Current totals must agree with the eligible rows and fee-only rows")
    func inconsistentSums() throws {
        let temp = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: temp) }
        let name = "CardGradingKitTests." + UUID().uuidString
        let defaults = try #require(UserDefaults(suiteName: name))
        defer { defaults.removePersistentDomain(forName: name) }
        let store = AppStore(defaultServerURL: "", cache: OfflineCache(directory: temp),
                             guideStore: OfflineGuideStore(directory: temp), uploadQueue: UploadQueue(directory: temp),
                             userDefaults: defaults)
        let held = try card(["submission_eligible": false, "judged_price": "", "grading_gain": ""])
        store.state.cards = [held]
        let paid = SubmissionTotals(cards: 1, fees: "25", rawValue: "10", gradedValue: "150", net: "115")
        store.state.submission = paid
        #expect(store.submissionValuesHeld && store.submissionNet == nil)
        store.state.submission = SubmissionTotals(cards: 1, fees: "25", rawValue: "10", gradedValue: "10", net: "-25")
        #expect(!store.submissionValuesHeld && store.submissionNet == -25)
        store.state.cards = [try card()]
        #expect(store.submissionValuesHeld && store.submissionNet == nil)
        store.state.submission = paid
        #expect(store.submissionNet == 115)
        store.state.submission?.net = "116"
        #expect(store.submissionValuesHeld && store.submissionNet == nil)
        let rejected = try card(["price_product": "price guide: UNKNOWN #55"])
        store.state.cards = [rejected]
        store.state.totals = LibraryTotals(cards: 1, value: "10")
        #expect(store.submissionValuesHeld && store.libraryValue == nil)
        let resolved = try card(["price_unconfirmed": true, "submission_eligible": false, "price_ungraded": "",
                                 "grading_gain": "", "price_psa8": "", "judged_price": "", "value": "30"])
        store.state.cards = [resolved]
        store.state.totals = LibraryTotals(cards: 1, value: "30")
        store.state.submission = SubmissionTotals(cards: 1, fees: "25", rawValue: "0", gradedValue: "0", net: "-25")
        #expect(store.submissionNet == -25 && store.libraryValue == 30 && resolved.worthAmount == 30)
    }

    @Test("Approved hand quotes can fund an owner comparison with no scan and no AI grade")
    func manualOwnerComparison() throws {
        let review: [String: Any] = ["action": "rescan", "ai_paused": true, "edge_status": "pending"]
        let fields: [String: Any] = ["grade_review": review, "front_file": "", "back_file": "", "scan_grade": "",
                                     "price_product": "entered by hand"]
        let approved = try card(fields)
        #expect(approved.standaloneOwnerQuote && approved.aiGradingPaused && !approved.canRequestAIGrade)
        #expect(approved.review.source == .owner && approved.review.comparison?.gain == 11500)
        #expect(approved.submissionGainAmount == 115 && !approved.unreliableSubmission)
        let noRaw = try card(fields.merging(["price_ungraded": "", "grading_gain": ""]) { _, new in new })
        #expect(noRaw.hasSubmissionQuote && noRaw.submissionGainAmount == nil && !noRaw.unreliableSubmission)
        #expect(noRaw.review.recommendation == "Raw quote needed" && noRaw.review.comparison == nil)
        for cause: [String: Any] in [
            ["submission_eligible": false], ["price_unconfirmed": true], ["price_product": ""],
            ["protection": "manual"], ["miscut": "review"], ["measurement_hold": "pending"],
            ["merged_corner_sites": "front top-left"], ["corner_sites_unverified": "back top-right"],
            ["back_corners_seen": "4"], ["condition_grade": "6"], ["scan_grade": "6"], ["centering_worst": "61"],
            ["back_file": "b.jpg"], ["front_original": "f.tif"], ["dpi": "600"], ["ai_grade": "8"],
            ["grade_review": ["action": "verify", "ai_paused": true]]
        ] {
            let held = try card(fields.merging(cause) { _, new in new })
            #expect(!held.standaloneOwnerQuote && held.submissionGainAmount == nil)
        }
    }

    @Test("Legacy local guide dollar and decimal comma fields respect exact quotes and bad separators")
    func formattedAmounts() throws {
        for (raw, grade) in [("$10.00", "$150.00"), ("10,00", "150,00"), ("$ 10,0", "150.00")] {
            let saved = try card(["price_ungraded": raw, "price_psa8": grade])
            #expect(saved.rawQuoteAmount == 10 && saved.submissionGainAmount == 115 && saved.meetsGradingTarget)
        }
        for malformed in ["1,0,0", "$-10", "ten", "1.0,0", "$ten", "$1000000000"] {
            let held = try card(["price_ungraded": malformed])
            #expect(held.rawQuoteAmount == nil && held.submissionGainAmount == nil)
        }
    }

    @MainActor @Test("Mixed queues trust an eligible receipt, never an older paid-out hold")
    func mixedQueue() throws {
        let temp = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: temp) }
        let name = "CardGradingKitTests." + UUID().uuidString
        let defaults = try #require(UserDefaults(suiteName: name))
        defer { defaults.removePersistentDomain(forName: name) }
        let store = AppStore(defaultServerURL: "", cache: OfflineCache(directory: temp),
                             guideStore: OfflineGuideStore(directory: temp), uploadQueue: UploadQueue(directory: temp),
                             userDefaults: defaults)
        let clear = try card()
        let pending = try card(["card_id": "held", "submission_eligible": false, "grading_gain": ""], edge: "pending")
        store.state.cards = [clear, pending]
        store.state.submission = SubmissionTotals(cards: 2, fees: "50", rawValue: "20", gradedValue: "160", net: "90")
        #expect(store.submissionNet == 90 && !store.submissionValuesHeld && store.worthGradingCount == 1)
        store.state.submission?.cards = 3
        #expect(store.submissionNet == nil && store.submissionValuesHeld)
        store.state.submission?.cards = 2
        store.state.cards[1] = try card(["card_id": "old"], edge: "pending", legacy: true)
        store.state.submission?.net = "230"
        #expect(store.submissionNet == nil && store.submissionValuesHeld && store.submissionCount == 2)
        store.state.cards[1] = try card(["card_id": "unknown", "price_note": Self.numberNote], legacy: true)
        store.state.totals = LibraryTotals(cards: 2, value: "20")
        #expect(store.libraryValue == nil && store.valuedCardCount == 1 && store.submissionNet == nil)
        let unconfirmed = Card(cardId: "held", priceUngraded: "100", priceNote: Self.numberNote)
        #expect(unconfirmed.priceUngraded.isEmpty && store.requiresNonFeederCapture(unconfirmed))
    }
}

@Suite("Current exact quotes and model coverage")
struct VerifiedPricingTests {
    private func state(_ extra: [String: Any] = [:], fee: Any = 25,
                       tail: Double = 0, ev: [String: Any] = [:]) throws -> AppState {
        var probabilities = Dictionary(uniqueKeysWithValues: (1...10).map { (String($0), 0.0) })
        probabilities["8"] = 1 - tail
        probabilities["10"] = tail
        let model: [String: Any] = ["expected_value": 150, "expected_net": 115, "raw_value": 10,
                                    "fee": 25, "p_profitable": 1, "p_covered": 1]
        let comparison: [String: Any] = ["grade": 8, "raw": 1000, "price": 15000, "fee": 2500, "net": 12500,
                                          "gain": 11500, "break_even": 3500, "above_limit": false]
        let summary: [String: Any] = ["source": "ai", "grade": 8, "recommendation": "Consider grading",
                                      "reason": "Old projection", "comparison": comparison,
                                      "interval": ["low": 8, "high": 8, "share": 1]]
        let review: [String: Any] = ["front_corners": 4, "back_corners": 4, "ceiling": 10, "ai_paused": false,
                                     "action": "inspect", "edge_status": "clear", "prediction": 8]
        let row: [String: Any] = [
            "card_id": "1", "front_file": "f.jpg", "back_file": "b.jpg", "triage": "submit",
            "price_product": "entered by hand", "price_ungraded": "10.00", "price_psa8": "150.00",
            "ai_grade": "8", "ai_prob_map": probabilities, "ai_ev": model.merging(ev) { _, new in new },
            "judged_grade": "8", "judged_price": "150", "grading_gain": "115", "worth_grading": true,
            "review_summary": summary, "grade_review": review, "price_unconfirmed": false, "submission_eligible": true,
            "ladder": [["grade": "8", "price": "150", "net": "115"]]
        ]
        let snapshot: [String: Any] = [
            "cards": [row.merging(extra) { _, new in new }], "settings": ["fee": fee, "min_gain": 50],
            "submission": ["cards": 1, "fees": "25", "raw_value": "10", "graded_value": "150", "net": "115"]
        ]
        return try JSONDecoder().decode(AppState.self, from: JSONSerialization.data(withJSONObject: snapshot))
    }

    @Test("Even a tiny unpriced outcome invalidates a model gain without losing the exact selected sale")
    func missingOutcome() throws {
        for tail in [0.0005, 0.0001, 1e-7, 1e-19] {
            for flag: [String: Any] in [[:], ["fully_quoted": true], ["fully_quoted": false]] {
                let card = try state(["price_psa9": "5000"], tail: tail, ev: flag).cards[0]
                #expect(card.supportedAIValue == nil && card.modelPriceBasis == nil && !card.meetsGradingTarget)
                #expect(card.review.recommendation == "Check graded prices")
                #expect(card.review.comparison?.gain == 11500 && card.submissionGainAmount == 115)
                let coverage = try #require(card.exactModelCoverage)
                #expect(coverage < 1 && CardLogic.probabilityLabel(coverage) != "100%")
                #expect(card.review.interval?.label.contains("100%") == false)
            }
        }
        #expect(CardLogic.probabilityLabel(0.9995) == "99.95%")
        #expect(CardLogic.probabilityLabel(1) == "100%")
        #expect(AIGradeValue(pProfitable: 1, pCovered: 0.9995).profitChance == nil)
    }

    @Test("Verify cents, fee, basis and the entire distribution before using a saved model result")
    func completeOutcomes() throws {
        for fields: [String: Any] in [[:], ["fully_quoted": true]] {
            let good = try state(ev: fields).cards[0]
            #expect(good.supportedAIValue?.expectedNet == 115 && good.meetsGradingTarget)
            #expect(good.review.recommendation == "Consider grading")
        }
        var rounded = Dictionary(uniqueKeysWithValues: (1...10).map { (String($0), 0.0) })
        rounded["8"] = 0.9995
        let legacy = try state(["ai_prob_map": rounded], ev: ["p_covered": 0.9995]).cards[0]
        #expect(legacy.supportedAIValue?.expectedNet == 115 && legacy.exactModelCoverage == 1)
        let tie = try state(["price_psa10": "150.01"], tail: 0.5,
                            ev: ["expected_value": 150.01, "expected_net": 115.01]).cards[0]
        #expect(tie.supportedAIValue?.expectedNet == 115.01)
        let own = try state(["value": "30"], ev: ["raw_value": 30, "expected_net": 95]).cards[0]
        #expect(own.modelPriceBasis == "your value" && own.supportedAIValue?.expectedNet == 95)
        #expect(own.submissionGainAmount == 115 && own.rawQuoteAmount == 10)
        for change: [String: Any] in [["expected_value": 151], ["expected_net": 116], ["fee": 26], ["raw_value": 11],
                                      ["p_covered": 0.9995], ["fully_quoted": false], ["fully_quoted": 1]] {
            let stale = try state(ev: change).cards[0]
            #expect(stale.supportedAIValue == nil && !stale.meetsGradingTarget)
        }
        let above = try state(["scan_grade": "9", "price_psa10": "150"], tail: 0.0001).cards[0]
        #expect(above.modelAboveLimit && above.supportedAIValue == nil)
        var changed = try state()
        changed.settings.minGain = 200
        #expect(!changed.cards[0].meetsGradingTarget && changed.cards[0].review.recommendation != "Consider grading")
        let fractional = try state(["price_psa10": "650"], tail: 0.00001,
                                   ev: ["expected_value": 150.01, "expected_net": 115.01]).cards[0]
        #expect(fractional.supportedAIValue?.expectedNet == 115.01)
        let partial = try state(["ai_prob_map": ["8": 1]]).cards[0]
        #expect(partial.supportedAIValue == nil)
    }

    @Test("A number in the printed title is distinct from the set number and source credit")
    func numberedTitles() throws {
        let row: [String: Any] = ["year": "1991", "brand": "SKYBOX BASKETBALL", "card_number": "544",
                                  "player": "TEAM CARD #1", "card_code": "1991-SKYBOXBASKETBALL-544-CARD"]
        for (text, valid) in [("TEAM CARD #1 #544", true), ("TEAM CARD #1 #544 (Catalogue #7)", true),
                              ("TEAM CARD #1 #545", false), ("TEAM CARD #2 #544", false),
                              ("TEAM CARD #1", false), ("TEAM CARD #544 (Catalogue #1)", false)] {
            let fields = row.merging(["price_product": "price guide: " + text]) { _, new in new }
            let original = try state(fields).cards[0]
            let cached = try JSONDecoder().decode(Card.self, from: JSONEncoder().encode(original))
            for card in [original, cached] {
                #expect(card.hasUnconfirmedPrice != valid)
                #expect((card.rawQuoteAmount == 10) == valid)
            }
        }
    }

    @Test("A legacy guide credit cannot hide another card number, even if the quote was rebound")
    func sourceCredit() throws {
        let key = ["1981", "FLEER", "574", "RICKEY HENDERSON", "1981-FLEER-574-HENDERSON"]
        for (suffix, valid) in [
            ("", true), (" (Catalogue #7)", true), (" (fixture (PSA 8/9), 2026-12-18)", true),
            (" (My football guide, 2024-02-29)", false), (" ($12.45, 2024-02-29)", false),
            (" (2025 Football Guide, 2024-02-29)", false), (" (List; PSA 8: Pro Hockey Monthly, 2024-02-29)", false),
            (" (USD 125.50, 2024-02-29)", false), (" (125 USD, 2024-02-29)", false),
            (" (-4.25, 2024-02-29)", false), (" (2025 Baseball Guide, 2024-02-29)", true),
            (" (List; PSA 8: Hockey issue, 2024-02-29)", false), (" (List; PSA 8: Sold listings, 2024-02-29)", true),
            (" (Baseball annual, 2024-02-29)", true), (" (2024-02-29)", true),
            (" (credit) #575", false), (" (credit) #575 (second)", false), (" #575", false),
            (" (credit) (second)", false), (" (credit #575)", false), (" (#575)", false),
            (" (credit", false), (" ()", false), (" ( )", false), (" (credit)\n", false), ("/575", false), ("A", false),
        ] {
            let title = "price guide: RICKEY HENDERSON #574" + suffix
            let fields = key + [title, "", "", "10.00", "", "", "", "", "", "", "", "150.00", "", ""]
            let bytes = try JSONSerialization.data(withJSONObject: fields, options: .withoutEscapingSlashes)
            let digest = SHA256.hash(data: bytes).map { String(format: "%02x", $0) }.joined()
            for binding in ["", digest] {
                let row: [String: Any] = ["year": key[0], "brand": key[1], "card_number": key[2], "player": key[3],
                                          "card_code": key[4], "price_product": title, "price_binding": binding]
                let first = try state(row).cards[0]
                let reopened = try JSONDecoder().decode(Card.self, from: JSONEncoder().encode(first))
                for card in [first, reopened] {
                    #expect(card.hasUnconfirmedPrice != valid)
                    #expect((card.rawQuoteAmount == 10) == valid)
                    #expect((card.submissionGainAmount == 115) == valid)
                }
            }
        }
    }

    @Test("A cached adapter listing for another sport cannot fund a submission")
    func adapterSport() throws {
        // Saved responses from the local price adapter, including its original binding.
        for (sport, binding, valid) in [
            ("Baseball", "16dd7b16ca00f5c28be0ceb1468176ac63c44f92a7e7d1fcae067f12daad6449", true),
            ("Soccer", "5022d76867759c416f06bce8e745ab62e03905619085c521b777dae47dd28fc6", false)
        ] {
            let first = try state(["year": "1975", "brand": "TOPPS", "card_number": "7", "player": "TEST PLAYER",
                                   "card_code": "1975-TOPPS-7-PLAYER", "price_binding": binding,
                                   "price_product": "PriceCharting API: \(sport) Cards 1975 Topps — Test Player #7"]).cards[0]
            let cached = try JSONDecoder().decode(Card.self, from: JSONEncoder().encode(first))
            for card in [first, cached] {
                #expect(card.hasUnconfirmedPrice != valid)
                #expect((card.submissionGainAmount == 115) == valid)
                #expect((card.rawQuoteAmount == 10) == valid)
            }
        }
    }

    private func captioned(_ role: String, _ label: String, note: String = "", dearest: String = "",
                           changes: [String: String] = [:]) throws -> [String: Any] {
        let keys = ["year", "brand", "card_number", "player", "card_code", "price_product", "price_note",
                    "price_dearest", "price_ungraded"] + (1...10).map { "price_psa\($0)" }
        let title = "price guide: CASEY SKATER \(label) #38 (fixture (lot 8), 2026)"
        let original = ["1972", "TEST", "38", "CASEY SKATER", "1972-TEST-38-SKATER", title, note, dearest,
                        "10.00", "", "", "", "", "", "", "", "150.00", "", ""]
        let values = zip(keys, original).map { changes[$0] ?? $1 }
        let bytes = try JSONSerialization.data(withJSONObject: values, options: .withoutEscapingSlashes)
        let binding = SHA256.hash(data: bytes).map { String(format: "%02x", $0) }.joined()
        let proof: [String: Any] = ["role": role, "fields": ["caption-v1", role, "owner", binding] + values]
        var row: [String: Any] = ["card_id": "owner", "unread": false, "price_unconfirmed": false,
                                  "price_binding": binding, "price_authority": proof]
        for (key, value) in zip(keys, values) { row[key] = value }
        return row
    }

    @Test("Numbered publication evidence is valid only for the original, ungraded quote")
    func numberedGuideCredit() throws {
        func receipt(_ source: String = "Football price guide #47", date: String = "2024-02-29",
                     changes: [String: String] = [:]) throws -> [String: Any] {
            let title = "price guide: CASEY SKATER #38 (\(source), \(date))"
            let terms = ["price_product": title, "price_psa8": "", "brand": "TEST FOOTBALL",
                         "card_code": "1972-TESTFOOTBALL-38-SKATER"].merging(changes) { _, new in new }
            var row = try captioned("exact_raw", "", changes: terms)
            let proof = try #require(row["price_authority"] as? [String: Any])
            let fields = try #require(proof["fields"] as? [String])
            row["price_authority"] = ["role": "exact_raw", "fields": fields + [source, date]] as [String: Any]
            row["submission_eligible"] = false
            return row
        }
        func check(_ row: [String: Any], accepted: Bool = false) throws {
            let card = try JSONDecoder().decode(Card.self, from: JSONSerialization.data(withJSONObject: row))
            let cached = try JSONDecoder().decode(Card.self, from: JSONEncoder().encode(card))
            for copy in [card, cached] {
                #expect(copy.hasUnconfirmedPrice != accepted)
                #expect(copy.rawQuoteAmount == (accepted ? 10 : nil))
                #expect(copy.submissionGainAmount == nil && copy.gradeQuotes.allSatisfy(\.isEmpty))
            }
        }
        let row = try receipt()
        try check(row, accepted: true)
        try check(receipt("Different issue #48 revised"), accepted: true)
        let maker = ["brand": "BOWMAN'S BEST FOOTBALL", "card_code": "1972-BOWMAN'SBESTFOOTBALL-38-SKATER"]
        let quoted = try receipt(changes: maker)
        try check(quoted, accepted: true)
        try check(quoted.merging(["brand": "BOWMANS BEST FOOTBALL"]) { _, new in new })
        for (name, valid) in [("O'NEIL JR.", true), ("O''NEIL JR.", false)] {
            let terms = ["player": "CASEY " + name, "card_code": "1972-BOWMAN'SBESTFOOTBALL-38-ONEIL",
                         "price_product": "price guide: CASEY \(name) #38 (Football price guide #47, 2024-02-29)"]
            try check(receipt(changes: maker.merging(terms) { _, new in new }), accepted: valid)
        }
        for invalid in ["'BOWMANS", "BOWMANS'", "BOWMAN''S", "BOWMAN'1", "BOW'MAN'S"] {
            try check(receipt(changes: ["brand": invalid, "card_code": "1972-\(invalid)-38-SKATER"]))
        }
        for edit in [["brand": "BOWMANS BEST FOOTBALL"], ["card_code": "1972-BOWMAN'SBESTFOOTBALL-38-SKA'TER"],
                     ["brand": "BOWMAN' S BEST FOOTBALL"],
                     ["card_code": "1972-BOWMAN'SBESTFOOTBALL-39-SKATER"], ["price_psa8": "80.00"],
                     ["price_product": "price guide: CASEY SKATER (RED) #38 (Football price guide #47, 2024-02-29)"]] {
            try check(receipt(changes: maker.merging(edit) { _, new in new }))
        }
        try check(captioned("single_caption", "(HIGHLIGHT)", changes: maker))
        for key in row.keys {
            var missing = row
            missing[key] = nil
            try check(missing)
        }
        for value: Any in [true, 0, "false", NSNull()] as [Any] {
            try check(row.merging(["submission_eligible": value]) { _, new in new })
        }
        try check(row.merging(["miscut": false]) { _, new in new })
        try check(row.merging(["identify_note": "Check the sport and series before choosing the set"]) { _, new in new })
        for grade in 1...10 { try check(receipt(changes: ["price_psa\(grade)": "80.00"])) }
        try check(receipt("OTHER PLAYER #575"))
        try check(receipt("Football price guide #47 #575"))
        try check(receipt("Baseball price guide #47"))
        try check(receipt("Hockey issue #8"))
        try check(receipt(date: "9999-01-01"))
        let baseball = ["brand": "TEST", "card_code": "1972-TEST-38-SKATER"]
        try check(receipt(changes: baseball))
        try check(receipt("Baseball price guide #47", changes: baseball), accepted: true)
        try check(receipt(date: "2026-02-29"))
        try check(receipt(changes: ["price_product": "price guide: CASEY SKATER #38 (Different issue #48, 2024-02-29)"]))
    }

    @Test("A current caption decision must bind the complete card and quote before and after caching")
    func currentCaptionProof() throws {
        let omission = "the guide's grade 9 price of $3,200.00 is left out, and its PSA 10 price of $4,000.00 with it" +
            ": it is 320 times the ungraded price ($10.00), where a card of this set sells for 5 times in the middle"
        let notice = "2 variations of this card are listed. Prices are for the base card"
        let alternate = "; the dearest is CASEY SKATER (RED), $20.00 ungraded"
        let one = "single_caption", outlier = "single_outlier_omitted", base = "unique_base", rookie = "(ROOKIE CARD)"
        func check(_ row: [String: Any], accepted: Bool = false) throws {
            let first = try JSONDecoder().decode(Card.self, from: JSONSerialization.data(withJSONObject: row))
            let cached = try JSONDecoder().decode(Card.self, from: JSONEncoder().encode(first))
            for card in [first, cached] {
                #expect(card.hasUnconfirmedPrice != accepted)
                #expect(card.priceUngraded == (accepted ? "10.00" : ""))
                #expect(card.pricePsa8 == (accepted ? "150.00" : ""))
                #expect(card.pricePsa9.isEmpty && card.pricePsa10.isEmpty)
                #expect(card.submissionGainAmount == nil)
            }
        }
        for row in try [
            captioned(one, "(BOYHOOD PHOTO)"), captioned(one, "(ALL STAR ROOKIE) (ROOKIE CARD)"),
            captioned(outlier, rookie, note: omission), captioned(outlier, "(IN ACTION)", note: omission),
            captioned(base, rookie, note: notice), captioned(base, rookie, note: notice + alternate, dearest: "20.00"),
        ] {
            try check(row, accepted: true)
            // Keep the independent grade and fee checks in the full snapshot.
            let good = try state(row).cards[0]
            #expect(good.rawQuoteAmount == 10 && good.submissionGainAmount == 115)
            let paused = try state(row.merging(["submission_eligible": false]) { _, new in new }).cards[0]
            #expect(paused.rawQuoteAmount == 10 && paused.submissionGainAmount == nil)
            for key in row.keys {
                var missing = row
                missing[key] = nil
                try check(missing)
            }
            for edit: [String: Any] in [
                ["price_psa1": NSNull()], ["unread": 0], ["price_unconfirmed": true], ["price_psa8": 150],
                ["price_ungraded": "150.00", "price_psa8": "10.00"], ["price_psa10": "4000.00"],
                ["card_id": "copy"], ["price_authority": NSNull()], ["price_authority": ["role": one]],
                ["read_warning": "Check this pair"], ["price_binding": ""], ["price_note": "modified"],
            ] { try check(row.merging(edit) { _, new in new }) }
        }
        // Regenerate both the digest and the fields. An internally consistent but invalid label is still held.
        for label in ["(RED)", "(MVP)", "(PHOTO OTHER PLAYER)", "(HIGHLIGHT) (RED)", "(HIGHLIGHT) #38"] {
            try check(captioned(one, label))
        }
        for tail in ["#038 (guide)", "#38 (List #39)", "#38 (List (unclosed)", "#38 (guide) (RED)"] {
            try check(captioned(one, "(HIGHLIGHT)", changes: [
                "price_product": "price guide: CASEY SKATER (HIGHLIGHT) " + tail]))
        }
        try check(captioned(one, "(HIGHLIGHT)", changes: ["player": "OTHER SKATER"]))
        try check(captioned(outlier, rookie, note: omission, changes: ["price_psa9": "3200.00"]))
        try check(captioned(outlier, rookie, note: "the guide's grade 9 price of $4 is left out"))
        try check(captioned(base, rookie, note: notice + alternate, dearest: "35.00"))
        try check(captioned(base, "(IN ACTION)", note: notice))
        try check(captioned("unknown", "(BOYHOOD PHOTO)"))
    }

    @Test("A local guide caption requires a bound listing for the complete, unqualified checklist title")
    func boundGuideCaptions() throws {
        // Generate independently bound ASCII fixtures so an altered title cannot fail just on a stale digest.
        func listing(_ product: String, player: String = "CASEY SKATER", note: String = "", dearest: String = "") throws -> [String: Any] {
            let code = "1972-TEST-38-SKATER"
            let prices = ["10.00", "", "", "", "", "", "", "", "150.00", "", ""]
            let fields = ["1972", "TEST", "38", player, code, product, note, dearest] + prices
            let bytes = try JSONSerialization.data(withJSONObject: fields, options: .withoutEscapingSlashes)
            let digest = SHA256.hash(data: bytes).map { String(format: "%02x", $0) }.joined()
            return ["year": "1972", "brand": "TEST", "card_number": "38", "player": player, "card_code": code,
                    "price_product": product, "price_note": note, "price_dearest": dearest, "price_binding": digest]
        }
        for caption in ["(ROOKIE CARD)", "(IN ACTION)"] {
            let title = "CASEY SKATER " + caption
            let product = "price guide: " + title + " #38 (fixture (grade 8), 2026)"
            let fields = try listing(product)
            let current = try state(fields).cards[0]
            let cached = try JSONDecoder().decode(Card.self, from: JSONEncoder().encode(current))
            for card in [current, cached] {
                #expect(!card.hasUnconfirmedPrice && card.rawQuoteAmount == 10 && card.hasSubmissionQuote)
                #expect(card.submissionGainAmount == 115 && card.ladder.count == 1 && card.meetsGradingTarget)
            }
            var legacy = current
            legacy.priceUnconfirmed = nil
            #expect(legacy.hasUnconfirmedPrice && legacy.rawQuoteAmount == nil)
            for change: [String: Any] in [
                ["price_binding": ""], ["price_unconfirmed": true], ["price_psa8": "151.00"],
                ["price_ungraded": ""], ["price_psa8": ""], ["unread": true],
                ["read_warning": "Check the sport and series before choosing the set."],
            ] {
                let held = try state(fields.merging(change) { _, new in new }).cards[0]
                #expect(held.hasUnconfirmedPrice && held.rawQuoteAmount == nil && held.submissionGainAmount == nil)
            }
            for change: [String: Any] in [
                ["submission_eligible": false], ["judged_grade": "9"], ["judged_price": "151"],
                ["grading_gain": "116"], ["own_grade": "9"], ["ai_grade": ""], ["back_file": ""],
            ] {
                let held = try state(fields.merging(change) { _, new in new }).cards[0]
                #expect(held.rawQuoteAmount == 10 && held.submissionGainAmount == nil && !held.meetsGradingTarget)
            }
            for conflict in try [
                listing(product, player: "OTHER SKATER"), listing(product, player: "SKATER"),
                listing(product, player: "CASEY SKATER (RED)"), listing(product, dearest: "35"),
                listing(product, note: "2 variations of this card are listed. Prices are for the base card"),
                listing("price guide: CASEY SKATER (RED) " + caption + " #38", player: "CASEY SKATER (RED)"),
                listing("price guide: " + title + " #39"), listing("price guide: " + title + " ##38"),
                listing("price guide: " + title + " (RED) #38"), listing("price guide: " + title + " #038"),
                listing(product + " #39"), listing(product + " (RED)"), listing(String(product.dropLast())),
                listing("price guide: CASEYSKATER " + caption + " #38"),
                listing("price guide: CASEY SKATER " + caption.dropLast() + " #38"),
            ] {
                let held = try state(conflict).cards[0]
                #expect(held.hasUnconfirmedPrice && held.ladder.isEmpty && held.submissionGainAmount == nil)
            }
        }
    }

    @Test("An automatic quote needs a consistent identity even if the server bound the wrong printed number")
    func boundIdentity() throws {
        let listing: [String: Any] = [
            "year": "1981", "brand": "FLEER", "card_number": "574", "player": "RICKEY HENDERSON",
            "price_product": "price guide: RICKEY HENDERSON #574 (fixture)", "card_code": "1981-FLEER-574-HENDERSON",
            "price_binding": "cd7d79628610c62c80741e003fbd9996ddf2ca47894624ac6954913f0f1371ed"
        ]
        let good = try state(listing).cards[0]
        #expect(good.submissionGainAmount == 115 && good.supportedAIValue?.expectedNet == 115)
        let conflict = "Check the sport and series before choosing the set."
        for bad in [["year": ""], ["brand": ""], ["card_number": ""], ["price_binding": "review"],
                    ["price_psa9": "5000"], ["price_product": "entered by hand"], ["price_product": ""],
                    ["read_warning": conflict], ["identify_note": conflict],
                    ["card_code": "1981-FLEER-431-HENDERSON",
                     "price_binding": "7391ceac30aab7d9a8e44201945abf61bc8de2154199756d8f57fcf78578c4c3"]] {
            let stale = try state(listing.merging(bad) { _, new in new }).cards[0]
            #expect(stale.hasUnconfirmedPrice && stale.submissionGainAmount == nil && stale.supportedAIValue == nil)
        }
        let personal = try state(["read_warning": conflict, "own_grade": "8"]).cards[0]
        #expect(personal.rawQuoteAmount == 10 && personal.submissionGainAmount == 115 && !personal.meetsGradingTarget)
    }

    @MainActor @Test("A changed fee invalidates both the aggregate and the old line items, including after a cache reload")
    func feeChanges() throws {
        let temp = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: temp) }
        let name = "CardGradingKitTests." + UUID().uuidString
        let defaults = try #require(UserDefaults(suiteName: name))
        defer { defaults.removePersistentDomain(forName: name) }
        let store = AppStore(defaultServerURL: "", cache: OfflineCache(directory: temp),
                             guideStore: OfflineGuideStore(directory: temp), uploadQueue: UploadQueue(directory: temp),
                             userDefaults: defaults)
        store.state = try state()
        #expect(store.submissionNet == 115 && store.worthGradingCount == 1)
        store.state.settings.fee = 200
        let reopened = try JSONDecoder().decode(AppState.self, from: JSONEncoder().encode(store.state))
        for candidate in [store.state, reopened, try state(fee: 200), try state(fee: "invalid")] {
            store.state = candidate
            let card = candidate.cards[0]
            #expect(store.submissionNet == nil && store.worthGradingCount == 0)
            #expect(card.rawQuoteAmount == 10 && card.submissionGainAmount == nil && card.supportedAIValue == nil)
            #expect(card.review.comparison == nil && card.ladder[0].scenarioGain(for: card) == nil)
        }
    }

    @Test("Old guide punctuation belongs to the bound data, including dollar signs and decimal commas")
    func lexicalProof() throws {
        let row = [
            "year": "1981", "brand": "FLEER", "card_number": "574", "player": "RICKEY HENDERSON",
            "price_product": "price guide: RICKEY HENDERSON #574 (fixture)", "card_code": "1981-FLEER-574-HENDERSON",
            "price_ungraded": "$10.00", "price_psa8": "150,00",
            "price_binding": "ebda45fafb7e3bce77a26019762d78ffa8334b77ff888a454ee1f9ebd902a261"
        ]
        let current = try state(row)
        let saved = try JSONDecoder().decode(AppState.self, from: JSONEncoder().encode(current))
        for record in [current, saved] {
            let card = record.cards[0]
            #expect(card.rawQuoteAmount == 10 && card.submissionGainAmount == 115)
            #expect(card.supportedAIValue?.expectedNet == 115)
        }
        var changed = saved.cards[0]
        changed.pricePsa8 = "149,00"
        #expect(changed.hasUnconfirmedPrice && changed.rawQuoteAmount == nil && changed.supportedAIValue == nil)
    }

    @Test("Only an exact, purely manual entry can use an image-free quote")
    func handOnly() throws {
        let review: [String: Any] = ["ai_paused": true, "edge_status": "pending", "action": "rescan"]
        let blank: [String: Any] = [
            "own_grade": "8", "ai_grade": "", "ai_prob_map": [:], "ai_ev": NSNull(),
            "grade_review": review, "front_file": "", "back_file": "", "review_summary": NSNull()
        ]
        let accepted = try state(blank).cards[0]
        #expect(accepted.standaloneOwnerQuote && accepted.submissionGainAmount == 115)
        let personal = try state(blank.merging(["triage": ""]) { _, v in v }).cards[0]
        #expect(personal.standaloneOwnerQuote && personal.submissionGainAmount == 115 && !personal.meetsGradingTarget)
        for signal: [String: Any] in [
            ["capture_source": "direct"], ["read_source": "reader"], ["load_id": "load"], ["dpi": "600"],
            ["card_size": "standard"], ["image_revision": "saved"], ["source_digest": "old"],
            ["folder_originals": ["f.jpg", "b.jpg"]], ["back_original": "b.jpg"], ["back_file": "b.jpg"],
            ["price_psa8": "", "price_psa7": "125"], ["grade_review": review.merging(["level": "low"]) { _, v in v }],
            ["submission_eligible": false], ["ai_prob_map": ["8": 1]], ["ai_expected": "8.0"]
        ] {
            let current = try state(blank.merging(signal) { _, v in v })
            let saved = try JSONDecoder().decode(AppState.self, from: JSONEncoder().encode(current))
            for card in [current.cards[0], saved.cards[0]] {
                #expect(!card.standaloneOwnerQuote && card.submissionGainAmount == nil)
                #expect(card.rawQuoteAmount == 10 && card.review.comparison == nil)
            }
        }
    }

    @Test("Card, ReviewItem and RepairScan decode ownership flags fail-closed and preserve offline compatibility")
    func cardOwnershipDecodingAndGating() throws {
        let baseCard: [String: Any] = [
            "card_id": "A1", "batch": "box01", "card_code": "1989-UD-1", "player": "KEN GRIFFEY JR",
            "front_file": "f.jpg", "back_file": "b.jpg", "status": "ok", "sides": "checked",
            "corners_seen": "4", "back_corners_seen": "4",
            "centering_left_right": "50/50", "centering_top_bottom": "50/50", "centering_worst": "50",
            "backing_sites": "front top-left|front top-right|front bottom-left|front bottom-right|back top-left|back top-right|back bottom-left|back bottom-right",
            "scan_grade": "9", "ai_grade": "9", "edit_version": "v1",
            "grade_review": ["ai_paused": false, "action": "inspect", "level": "high", "dpi": 600,
                             "front_corners": 4, "back_corners": 4, "ceiling": 9, "edge_status": "clear"]
        ]
        func decodeCard(_ extra: [String: Any]) throws -> Card {
            let data = try JSONSerialization.data(withJSONObject: baseCard.merging(extra) { _, new in new })
            return try JSONDecoder().decode(Card.self, from: data)
        }

        // Legacy snapshot omitting new keys and explicit clean flags remain unblocked (positive controls).
        let legacy = try decodeCard([:])
        let legacySaved = try JSONDecoder().decode(Card.self, from: JSONEncoder().encode(legacy))
        let explicitClean = try decodeCard(["shared_image": false, "page_dispute": false, "shared_faces": ""])
        for clean in [legacy, legacySaved, explicitClean] {
            #expect(!clean.hasSharedImage && clean.sharedImageNotice == nil)
            #expect(!clean.aiGradingPaused && clean.canRequestAIGrade && clean.canBatchAIGrade)
            #expect(clean.gradeAction(expanded: true) == .inspect)
            #expect(clean.measuredBackingCount == 8)
            #expect(clean.canInspectFrontOverlay())
        }
        let measureReview: [String: Any] = ["ai_paused": false, "action": "measure", "level": "unrated",
                                            "front_corners": 4, "back_corners": 4]
        let cleanMeasure = try decodeCard(["grade_review": measureReview])
        let reusedMeasure = try decodeCard(["grade_review": measureReview, "shared_image": true])
        #expect(cleanMeasure.gradeAction(expanded: false) == .measure)
        #expect(reusedMeasure.gradeAction(expanded: false) == .verify)

        // Reused image flag on a confirmed card pauses grading, overlay and measurement even with no queue tile.
        let reused = try decodeCard(["shared_image": true, "shared_faces": "A1 front · B2 back"])
        let reusedSaved = try JSONDecoder().decode(Card.self, from: JSONEncoder().encode(reused))
        for card in [reused, reusedSaved] {
            #expect(card.hasSharedImage && card.sharedImage == true && card.pageDispute == nil)
            #expect(card.sharedFaces == "A1 front · B2 back")
            #expect(card.aiGradingPaused && !card.canRequestAIGrade && !card.canBatchAIGrade)
            #expect(card.gradeAction(expanded: false) == .verify && card.gradeAction(expanded: true) == .verify)
            #expect(card.review.recommendation == "Check both faces")
            #expect(card.review.reason.contains("A1 front · B2 back"))
            #expect(card.review.reason.contains("Restore separate images"))
            #expect(card.measuredBackingCount == nil && card.visibleEvidenceLimit == nil)
            #expect(card.personalGradeScenario == nil && !card.standaloneOwnerQuote)
            #expect(!card.canInspectFrontOverlay())
            #expect(card.inspectOverlayKey() != legacy.inspectOverlayKey())
        }

        // Disputed original page flag reports original-image guidance and stays fail-closed.
        let disputed = try decodeCard(["page_dispute": true, "shared_faces": "A1 front · B2 front"])
        let disputedSaved = try JSONDecoder().decode(Card.self, from: JSONEncoder().encode(disputed))
        for card in [disputed, disputedSaved] {
            #expect(card.hasSharedImage && card.pageDispute == true && card.sharedImage == true)
            #expect(card.review.recommendation == "Check original pair")
            #expect(card.sharedImageNotice?.contains("original image") == true)
            #expect(card.sharedImageNotice?.contains("A1 front · B2 front") == true)
            #expect(card.inspectOverlayKey() != reused.inspectOverlayKey())
        }

        // A rescan card with shared_image cannot open Scan repair (.verify -> nil).
        let rescanHeld = try decodeCard(["duplicate": "rescan", "same_as": "orig", "shared_image": true])
        #expect(rescanHeld.gradeAction(expanded: false) == nil && rescanHeld.gradeAction(expanded: true) == nil)

        // Malformed ownership fields fail closed on Card and persist through Codable round-trips.
        let malformedPayloads: [[String: Any]] = [
            ["shared_image": "false"], ["shared_image": 1], ["shared_image": NSNull()],
            ["page_dispute": "no"], ["page_dispute": 1], ["page_dispute": NSNull()],
            ["shared_faces": 123], ["shared_faces": NSNull()], ["shared_faces": ["A1 front"]],
            ["shared_image": false, "shared_faces": "A1 front · B2 back"],
        ]
        for bad in malformedPayloads {
            let decoded = try decodeCard(bad)
            let roundTripped = try JSONDecoder().decode(Card.self, from: JSONEncoder().encode(decoded))
            #expect(decoded.hasSharedImage && decoded.aiGradingPaused)
            #expect(roundTripped.hasSharedImage && roundTripped.aiGradingPaused)
        }

        // ReviewItem decodes page_dispute and malformed shared_faces fail-closed.
        let baseReview: [String: Any] = [
            "card_id": "A1", "target_id": "", "kind": "pair", "reason": "Check", "later": false, "version": "v1"
        ]
        let reviewDispute = try JSONDecoder().decode(
            ReviewItem.self,
            from: JSONSerialization.data(withJSONObject: baseReview.merging(["page_dispute": true, "shared_faces": "A1 front · B2 front"]) { _, v in v })
        )
        #expect(reviewDispute.needsSeparateImages && reviewDispute.pageDispute == true && reviewDispute.sharedFaces == "A1 front · B2 front")
        let reviewMalformed = try JSONDecoder().decode(
            ReviewItem.self,
            from: JSONSerialization.data(withJSONObject: baseReview.merging(["shared_image": false, "shared_faces": 42]) { _, v in v })
        )
        #expect(reviewMalformed.needsSeparateImages && reviewMalformed.sharedImage == true)

        // RepairScan decodes page_dispute + malformed shared_faces fail-closed while preserving permitted shared_retake.
        let baseScan: [String: Any] = [
            "card_id": "A1", "version": "v1", "front_name": "", "back_name": "", "number": "", "warning": "",
            "front_file": "f.jpg", "back_file": "b.jpg", "place": 1, "total": 2,
            "front_rotation": 0, "back_rotation": 0, "manual": false
        ]
        func decodeScan(_ extra: [String: Any]) throws -> RepairScan {
            let data = try JSONSerialization.data(withJSONObject: baseScan.merging(extra) { _, v in v })
            return try JSONDecoder().decode(RepairScan.self, from: data)
        }
        let cleanNeighbor = try decodeScan(["card_id": "A2"])
        let permittedRetake = try decodeScan(["shared_image": true, "shared_faces": "A1 back · C3 front", "shared_retake": "back"])
        #expect(permittedRetake.needsSeparateImages && permittedRetake.canReplace(.back) && !permittedRetake.canReplace(.front))
        #expect(RepairRequest(card: permittedRetake, side: .back, source: .replacement(Data([1]))).isPermitted)
        #expect(!RepairRequest(card: permittedRetake, side: .front, source: .replacement(Data([1]))).isPermitted)
        #expect(!RepairRequest(card: permittedRetake, side: .back, source: .exchange(cleanNeighbor)).isPermitted)

        let disputedScan = try decodeScan(["shared_image": true, "page_dispute": true, "shared_retake": "back"])
        #expect(disputedScan.needsSeparateImages && disputedScan.pageDispute == true)
        #expect(!disputedScan.canReplace(.front) && !disputedScan.canReplace(.back))
        #expect(!RepairRequest(card: disputedScan, side: .back, source: .replacement(Data([1]))).isPermitted)

        let malformedScan = try decodeScan(["shared_image": true, "shared_faces": 99, "shared_retake": "back"])
        #expect(malformedScan.needsSeparateImages && !malformedScan.canReplace(.back))

        // Stale GradeDecision moves to hold for shared_image, page_dispute, position_conflict, verify or ownershipHeld.
        let decision = try JSONDecoder().decode(GradeDecision.self, from: Data(#"""
        {"card_id":"A1","edit_version":"v1","group":"ready","reason":"Ready","queued":false,"in_focus":true,
         "inspection":{"checks":{},"note":"","stale":false},"cost":2000,"gain":7500,"ladder":[]}
        """#.utf8))
        let positionHeld = try decodeCard(["position_conflict": true])
        #expect(decision.matches("ready", card: legacy) && decision.matches("focus", card: legacy))
        #expect(decision.matches("hold", card: reused) && !decision.matches("ready", card: reused) && !decision.matches("focus", card: reused))
        #expect(decision.matches("hold", card: disputed) && !decision.matches("ready", card: disputed))
        #expect(decision.matches("hold", card: positionHeld) && !decision.matches("ready", card: positionHeld) && !decision.matches("focus", card: positionHeld))
        #expect(decision.matches("hold", card: legacy, ownershipHeld: true) && !decision.matches("ready", card: legacy, ownershipHeld: true))
    }

    @Test("Active measurement surfaces suppress stale loupe, summary, metrics and review detail on held cards while preserving clean partial evidence and returns")
    @MainActor func heldMeasurementSurfacesAndCleanControls() throws {
        let suite = "OrganizationMeasurements.\(UUID())"
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        let store = AppStore(userDefaults: defaults, startDisconnected: true)

        let fullBacking = "front top-left|front top-right|front bottom-left|front bottom-right|back top-left|back top-right|back bottom-left|back bottom-right"
        let cleanReview: [String: Any] = [
            "ai_paused": false, "action": "inspect", "level": "high", "dpi": 600,
            "prediction": 9, "ceiling": 9, "front_corners": 4, "back_corners": 4,
            "edge_status": "clear", "conflict": false,
            "limiter": "Limited to 9 by 0.12 mm of wear on the front top-left corner.",
            "explanation": [
                "basis": "The image model estimated 9.",
                "support": "All eight corners were measured at high resolution.",
                "outlook": "Check gloss and fine scratches in hand.",
                "factors": [
                    ["name": "Front centering", "limit": 10, "binding": false,
                     "detail": "The widest split is 52/48, within the 55/45 threshold.", "area": "centering", "side": "front"],
                    ["name": "Condition", "limit": 9, "binding": true,
                     "detail": "0.12 mm of wear on the front top-left corner.", "area": "corners", "side": "front"],
                ],
            ],
        ]
        func makeCard(_ id: String, extra: [String: Any] = [:]) throws -> Card {
            var base: [String: Any] = [
                "card_id": id, "batch": "box01", "card_code": "1989-UD-1-GRIFFEY",
                "year": "1989", "brand": "UD", "card_number": "1", "player": "KEN GRIFFEY JR",
                "front_file": "\(id)_f.jpg", "back_file": "\(id)_b.jpg", "dpi": "600",
                "status": "ok", "sides": "checked", "card_size": "standard", "edit_version": "v1",
                "corners_seen": "4", "back_corners_seen": "4",
                "centering_left_right": "52/48", "centering_top_bottom": "50/50", "centering_worst": "52",
                "centring_grade": "10", "condition_grade": "9", "scan_grade": "9",
                "corner_wear": "0.12", "border_marks": "0.04",
                "own_grade": "8", "ai_grade": "9", "backing_sites": fullBacking,
                "grade_review": cleanReview,
            ]
            base.merge(extra) { _, new in new }
            return try JSONDecoder().decode(Card.self, from: JSONSerialization.data(withJSONObject: base))
        }

        let clean = try makeCard("clean")
        let returned = try makeCard("returned", extra: [
            "grading_status": "returned", "grading_conflict": "",
            "specimen_id": "spec-1", "capture_id": "cap-1",
        ])
        let partialReview: [String: Any] = [
            "ai_paused": true, "action": "rescan", "level": "low", "dpi": 600,
            "ceiling": 6, "evidence_limit": 6, "front_corners": 2, "back_corners": 2,
            "edge_status": "clear", "conflict": false,
            "advice": "Check the saved originals. Look for 600 dpi images of both sides with all corners visible.",
            "warnings": ["Only 2 of 4 front corners were measured."],
            "explanation": [
                "basis": "A partial scan sets a ceiling of 6.",
                "support": "Some corners could not be measured.",
                "outlook": "A different feed edge could reveal hidden corners.",
                "factors": [
                    ["name": "Front centering", "limit": 10, "binding": false,
                     "detail": "The widest split is 52/48.", "area": "centering", "side": "front"],
                    ["name": "Condition", "limit": 6, "binding": true,
                     "detail": "0.45 mm of wear on the front bottom-left corner.", "area": "corners", "side": "front"],
                ],
            ],
        ]
        let partial = try makeCard("partial", extra: [
            "corners_seen": "2", "back_corners_seen": "2",
            "scan_grade": "6", "condition_grade": "6", "corner_wear": "0.45", "border_marks": "0.12",
            "own_grade": "7", "backing_sites": "front bottom-left|back top-right",
            "grade_review": partialReview,
        ])
        let copyClean = try makeCard("copy1", extra: ["duplicate": "copy", "same_as": "clean"])
        store.state.cards = [clean, returned, partial, copyClean]

        // Positive controls: clean complete scan and verified professional return keep all measurements.
        for control in [clean, returned] {
            let loupe = store.cornerLoupePresentation(for: control)
            #expect(loupe.measurementsAvailable && loupe.cornersComplete)
            #expect(loupe.cornersSeenText == "4 of 4 corners seen")
            #expect(loupe.subtitle == "Worst corner 0.12 mm · Border marks 4%")

            let summary = store.scanSummary(for: control)
            #expect(summary.contains("Your grade 8") && summary.contains("AI estimate 9") && summary.contains("Scan limit 9"))
            #expect(summary.contains("4/4 front corners") && summary.contains("4/4 back corners"))
            #expect(store.scanLimitReason(for: control).contains("Limited to 9"))

            let metrics = store.scanMetrics(for: control, turned: false)
            #expect(metrics.centeringAvailable && metrics.leftRight == "52/48" && metrics.topBottom == "50/50")
            #expect(metrics.cornerWearLabel == "Corner wear 0.12 mm" && metrics.borderMarksLabel == "Border marks 4%")
            let turned = store.scanMetrics(for: control, turned: true)
            #expect(turned.leftRight == "48/52")

            let review = try #require(control.gradeReview)
            let gradePanel = store.gradeReviewPresentation(for: control, review: review)
            #expect(!gradePanel.paused && gradePanel.showScores && gradePanel.showTipCounts)
            #expect(gradePanel.factors.count == 2 && gradePanel.factors[1].detail == "0.12 mm of wear on the front top-left corner.")
            #expect(gradePanel.factors[1].isBinding)
        }

        // Positive control: clean incomplete AI-paused scan differentiates incomplete corners from invalid ownership.
        let partialLoupe = store.cornerLoupePresentation(for: partial)
        #expect(partialLoupe.measurementsAvailable && !partialLoupe.cornersComplete)
        #expect(partialLoupe.cornersSeenText == "2 of 4 corners seen")
        #expect(partialLoupe.subtitle == "Worst corner 0.45 mm · Border marks 12%")
        let partialSummary = store.scanSummary(for: partial)
        #expect(partialSummary.contains("Your grade 7") && partialSummary.contains("AI grading paused"))
        #expect(!partialSummary.contains("AI estimate") && !partialSummary.contains("Scan limit"))
        #expect(partialSummary.contains("2/4 front corners") && partialSummary.contains("2/4 back corners"))
        let partialMetrics = store.scanMetrics(for: partial)
        #expect(!partialMetrics.centeringAvailable && partialMetrics.cornerWearLabel == nil && partialMetrics.borderMarksLabel == nil)
        let partialPanel = store.gradeReviewPresentation(for: partial, review: try #require(partial.gradeReview))
        #expect(partialPanel.paused && !partialPanel.showScores && partialPanel.showTipCounts)
        #expect(partialPanel.backingCount == 2 && partialPanel.visibleEvidenceLimit == 6)
        #expect(partialPanel.factors.count == 2)
        #expect(partialPanel.factors[0].detail.contains("Check both faces"))
        #expect(partialPanel.factors[1].paused && !partialPanel.factors[1].isBinding)
        #expect(partialPanel.factors[1].detail == "0.45 mm of wear on the front bottom-left corner.")

        // Held controls: direct holds and linked-peer-only holds suppress loupe badges/wear, summary, metrics, limit reason, tips and factors.
        func assertHeldSurfaces(_ card: Card, expectedSummaryToken: String) throws {
            let loupe = store.cornerLoupePresentation(for: card)
            #expect(!loupe.measurementsAvailable && loupe.cornersSeenText == nil && !loupe.cornersComplete)
            #expect(loupe.subtitle == "Tap any corner to magnify")

            let summary = store.scanSummary(for: card)
            #expect(summary.contains(expectedSummaryToken))
            #expect(!summary.contains("Your grade") && !summary.contains("AI estimate") && !summary.contains("Scan limit"))
            #expect(!summary.contains("front corners") && !summary.contains("back corners"))
            let directSummary = card.scanSummary(in: store.state.cards,
                                                 sharedIssue: store.sharedImageIssue(for: card),
                                                 positionIssue: store.positionConflictIssue(for: card),
                                                 verifyHold: store.hasVerifyHold(for: card))
            #expect(directSummary == summary)

            let reason = store.scanLimitReason(for: card)
            #expect(!reason.contains("Limited to 9") && !reason.isEmpty)

            let metrics = store.scanMetrics(for: card)
            #expect(!metrics.centeringAvailable && metrics.leftRight == nil && metrics.topBottom == nil)
            #expect(metrics.cornerWearLabel == nil && metrics.borderMarksLabel == nil)

            let review = try #require(card.gradeReview)
            let gradePanel = store.gradeReviewPresentation(for: card, review: review)
            #expect(gradePanel.paused && !gradePanel.showScores && !gradePanel.showTipCounts)
            #expect(gradePanel.backingCount == nil && gradePanel.visibleEvidenceLimit == nil)
            #expect(gradePanel.factors.isEmpty)
        }

        // Direct shared_image, page_dispute, verify (with stale factors/counts), position_conflict, grading_conflict, measurement_hold.
        let directReused = try makeCard("d_shared", extra: ["shared_image": true, "shared_faces": "d_shared front · x back"])
        let directDispute = try makeCard("d_page", extra: ["page_dispute": true, "shared_faces": "d_page front · x front"])
        var verifyReview = cleanReview
        verifyReview["action"] = "verify"
        verifyReview["ai_paused"] = true
        let directVerify = try makeCard("d_verify", extra: ["grade_review": verifyReview])
        let directPosition = try makeCard("d_pos", extra: ["position_conflict": true, "rescan_blocked": "Two positions in one pass."])
        let directReturnConflict = try makeCard("d_ret", extra: ["grading_status": "conflict", "grading_conflict": "Check PSA submission."])
        store.state.cards = [directReused, directDispute, directVerify, directPosition, directReturnConflict]
        try assertHeldSurfaces(directReused, expectedSummaryToken: "Check both faces")
        try assertHeldSurfaces(directDispute, expectedSummaryToken: "Check original pair")
        try assertHeldSurfaces(directVerify, expectedSummaryToken: "Check both faces")
        try assertHeldSurfaces(directPosition, expectedSummaryToken: "Review feeder positions")
        try assertHeldSurfaces(directReturnConflict, expectedSummaryToken: "Check PSA history")

        // Measurement-unavailable holds (measurement_hold and action == "measure") hide loupe wear/badges, tips and factors.
        let measHeld = try makeCard("m_hold", extra: ["measurement_hold": "recheck"])
        var measureReview = cleanReview
        measureReview["action"] = "measure"
        let needsMeasure = try makeCard("m_action", extra: ["grade_review": measureReview])
        let impossible = try makeCard("impossible", extra: ["corners_seen": "5", "backing_sites": ""])
        let crossedCounts = try makeCard("crossed", extra: ["back_corners_seen": "2"])
        let missingBack = try makeCard("no-back", extra: ["back_file": ""])
        let heldRows = [measHeld, needsMeasure, impossible, crossedCounts, missingBack]
        store.state.cards = heldRows
        for card in heldRows {
            let loupe = store.cornerLoupePresentation(for: card)
            #expect(!loupe.measurementsAvailable && loupe.cornersSeenText == nil && loupe.subtitle == "Tap any corner to magnify")
            let panel = store.gradeReviewPresentation(for: card, review: try #require(card.gradeReview))
            #expect(!panel.showTipCounts && panel.factors.isEmpty && panel.visibleEvidenceLimit == nil)
            #expect(panel.paused && !panel.showScores)
            #expect(!panel.advice.contains("Limited to 9") && !panel.advice.contains("0.12 mm"))
            let summary = store.scanSummary(for: card)
            #expect(!summary.contains("front corners") && !summary.contains("back corners"))
            #expect(!summary.contains("AI estimate") && !summary.contains("Scan limit"))
            #expect(!store.scanLimitReason(for: card).contains("Limited to 9"))
        }

        // Linked-peer-only holds: owner `clean` has completely clean fields while linked rescan peer is disputed.
        let linkedVariants: [([String: Any], String)] = [
            (["shared_image": true, "shared_faces": "peer back · z front"], "Check both faces"),
            (["page_dispute": true, "shared_faces": "peer front · z front"], "Check original pair"),
            (["grade_review": verifyReview], "Check both faces"),
            (["position_conflict": true, "rescan_blocked": "Conflicting feeder positions."], "Review feeder positions"),
        ]
        for (peerExtra, token) in linkedVariants {
            let peer = try makeCard("peer", extra: peerExtra.merging(["duplicate": "rescan", "same_as": "clean"]) { _, v in v })
            store.state.cards = [clean, peer, copyClean]
            try assertHeldSurfaces(clean, expectedSummaryToken: token)
            // Pure Card.scanSummary(in:) without store also catches linked rescan peer disputes.
            let cardOnlySummary = clean.scanSummary(in: store.state.cards)
            #expect(cardOnlySummary.contains(token) && !cardOnlySummary.contains("Your grade") && !cardOnlySummary.contains("Scan limit"))
            // Separate physical copy (`duplicate == "copy"`) stays unaffected.
            let sepLoupe = store.cornerLoupePresentation(for: copyClean)
            #expect(sepLoupe.measurementsAvailable && sepLoupe.cornersSeenText == "4 of 4 corners seen")
            #expect(store.scanSummary(for: copyClean).contains("Your grade 8"))
            #expect(store.scanMetrics(for: copyClean).centeringAvailable)
        }

        // Queue-only inbox page dispute on linked owner suppresses active surfaces via store.sharedImageIssue.
        store.state.cards = [clean]
        let inboxJSON = #"""
        {"source":{"key":"lib-q","label":"Mac","host":"local","name":"Cards"},
         "tasks":[],"boxes":[],"batch":"box01","recent":[],
         "inbox":{"items":[{"card_id":"clean","target_id":"","kind":"pair","reason":"Check","later":false,"version":"v1",
                           "page_dispute":true,"shared_faces":"clean front · other front"}],
                  "identified":1,"opportunities":[],"resume":"","resume_version":""}}
        """#
        store.state.home = try JSONDecoder().decode(LibraryHome.self, from: Data(inboxJSON.utf8))
        try assertHeldSurfaces(clean, expectedSummaryToken: "Check original pair")
    }

    @Test("Grading center decisions, rows and copy comparison stay in hold on live position conflicts and reject stale projections")
    @MainActor func gradingDecisionsLivePositionAndStaleComparison() throws {
        let suite = "OrganizationGrading.\(UUID())"
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        let store = AppStore(userDefaults: defaults, startDisconnected: true)

        let fullBacking = "front top-left|front top-right|front bottom-left|front bottom-right|back top-left|back top-right|back bottom-left|back bottom-right"
        func makeCopy(_ id: String, ceiling: Int, limiter: String, extra: [String: Any] = [:]) throws -> Card {
            var base: [String: Any] = [
                "card_id": id, "batch": "box01", "card_code": "1989-UD-1-GRIFFEY",
                "year": "1989", "brand": "UD", "card_number": "1", "player": "KEN GRIFFEY JR",
                "front_file": "\(id)_f.jpg", "back_file": "\(id)_b.jpg", "dpi": "600",
                "status": "ok", "sides": "checked", "edit_version": "v1",
                "corners_seen": "4", "back_corners_seen": "4",
                "centering_left_right": "50/50", "centering_top_bottom": "50/50", "centering_worst": "50",
                "scan_grade": String(ceiling), "own_grade": "8", "ai_grade": "9",
                "backing_sites": fullBacking,
                "location": ["box": "Box 1", "row": "", "divider": "", "binder": "", "page": "", "slot": "",
                             "title": "Box 1", "container": "box:Box 1", "custom": false],
                "grade_review": [
                    "ai_paused": false, "action": "inspect", "level": "high", "dpi": 600,
                    "prediction": 9, "ceiling": ceiling, "front_corners": 4, "back_corners": 4,
                    "edge_status": "clear", "conflict": false, "limiter": limiter,
                ],
            ]
            base.merge(extra) { _, new in new }
            return try JSONDecoder().decode(Card.self, from: JSONSerialization.data(withJSONObject: base))
        }

        let decisionJSON = #"""
        {"card_id":"C1","edit_version":"v1","group":"ready","reason":"Ready to submit","queued":false,"in_focus":true,
         "inspection":{"checks":{},"note":"","stale":false},"cost":2500,"raw":1000,"gain":11500,"ladder":[]}
        """#
        let readyDecision = try JSONDecoder().decode(GradeDecision.self, from: Data(decisionJSON.utf8))
        let recordedDecision = try JSONDecoder().decode(GradeDecision.self, from: Data(#"""
        {"card_id":"R1","edit_version":"v1","group":"recorded","reason":"Returned from PSA","queued":false,"in_focus":false,
         "inspection":{"checks":{},"note":"","stale":false},"cost":2500,"ladder":[]}
        """#.utf8))
        let partialDecision = try JSONDecoder().decode(GradeDecision.self, from: Data(#"""
        {"card_id":"P1","edit_version":"v1","group":"rescan","reason":"Rescan for missing corners","queued":false,"in_focus":false,
         "inspection":{"checks":{},"note":"","stale":false},"cost":2500,"ladder":[]}
        """#.utf8))

        let c1 = try makeCopy("C1", ceiling: 9, limiter: "Limited to 9 by minor corner wear.")
        let c2 = try makeCopy("C2", ceiling: 7, limiter: "Limited to 7 by top-left wear.")
        let returnedClean = try makeCopy("R1", ceiling: 9, limiter: "Limited to 9 by minor corner wear.", extra: [
            "grading_status": "returned", "grading_conflict": "",
            "specimen_id": "spec-r1", "capture_id": "cap-r1",
        ])
        let partialClean = try makeCopy("P1", ceiling: 6, limiter: "Limited to 6 by front corner wear.", extra: [
            "corners_seen": "2", "back_corners_seen": "2", "backing_sites": "front bottom-left|back top-right",
            "grade_review": [
                "ai_paused": true, "action": "rescan", "level": "low", "dpi": 600,
                "ceiling": 6, "evidence_limit": 6, "front_corners": 2, "back_corners": 2,
                "edge_status": "clear", "conflict": false, "advice": "Check originals for missing corners.",
            ],
        ])
        store.state.cards = [c1, c2, returnedClean, partialClean]

        // Positive controls: clean ready, verified professional return and clean incomplete AI-paused scan stay in their groups.
        #expect(store.matchesDecision(readyDecision, group: "ready") && store.matchesDecision(readyDecision, group: "focus"))
        #expect(!store.matchesDecision(readyDecision, group: "hold"))
        let cleanRow = store.gradingRowPresentation(for: readyDecision, card: c1)
        #expect(cleanRow.group == "ready" && !cleanRow.held && cleanRow.showQuoteSummary)
        #expect(store.matchesDecision(recordedDecision, group: "recorded") && !store.matchesDecision(recordedDecision, group: "hold"))
        #expect(store.matchesDecision(partialDecision, group: "rescan") && !store.matchesDecision(partialDecision, group: "hold"))

        let copies = PhysicalCopies(cardIDs: ["C1", "C2"], leaders: ["C1"], measured: 2, limit: 9)
        let cleanComp = store.copyComparisonPresentation(for: copies, currentCard: c1)
        #expect(cleanComp.title == "Highest measured limit · 9" && cleanComp.leaders == ["C1"] && cleanComp.limit == 9)
        #expect(cleanComp.measuredCount == 2 && cleanComp.totalCount == 2)
        #expect(cleanComp.entries.first(where: { $0.id == "C1" })?.isLeader == true)
        #expect(cleanComp.entries.first(where: { $0.id == "C1" })?.subtitle == "Box 1 · Limited to 9 by minor corner wear.")

        // Verified professional return remains comparable alongside a clean copy.
        let returnCopies = PhysicalCopies(cardIDs: ["R1", "C2"], leaders: ["R1"], measured: 2, limit: 9)
        let returnComp = store.copyComparisonPresentation(for: returnCopies, currentCard: returnedClean)
        #expect(returnComp.leaders == ["R1"] && returnComp.limit == 9 && returnComp.measuredCount == 2)

        // Live position conflict with unassigned member drops C1 out of keptCards yet keeps it in hold (not ready/focus).
        let posPlan = PositionReview(members: ["C1", "C3", "C4"], counted: ["C3", "C4"], unassigned: ["C1"])
        var c1Pos = c1
        c1Pos.positionConflict = true
        c1Pos.positionReview = posPlan
        c1Pos.rescanBlocked = "Different feeder positions cannot share one card."
        store.state.cards = [c1Pos, c2]
        #expect(!store.keptCards.contains(where: { $0.id == "C1" }))
        #expect(readyDecision.matches("hold", card: c1Pos) && !readyDecision.matches("ready", card: c1Pos) && !readyDecision.matches("focus", card: c1Pos))
        #expect(store.matchesDecision(readyDecision, group: "hold"))
        #expect(!store.matchesDecision(readyDecision, group: "ready") && !store.matchesDecision(readyDecision, group: "focus"))
        let posRow = store.gradingRowPresentation(for: readyDecision)
        #expect(posRow.group == "hold" && posRow.held && !posRow.showQuoteSummary)
        #expect(posRow.reason.contains("Different feeder positions"))
        #expect(store.gradingBlockReason(for: .add("C1"), proposed: []) != nil)
        #expect(store.gradingBlockReason(for: .remove("C1"), proposed: []) == nil)

        // Stale copy comparison drops leaders, limit, measured count and replaces stale scanLimitReason when a copy is position-held.
        let posComp = store.copyComparisonPresentation(for: copies, currentCard: c2)
        #expect(posComp.title == "Compare copies" && posComp.leaders.isEmpty && posComp.limit == nil && posComp.measuredCount == 1)
        let c1Entry = try #require(posComp.entries.first(where: { $0.id == "C1" }))
        #expect(!c1Entry.isLeader && c1Entry.subtitle.contains("Different feeder positions") && !c1Entry.subtitle.contains("Limited to 9"))

        // Linked-peer-only verify or shared/page dispute on C1 moves ready decision to hold and invalidates comparison projection.
        let verifyPeer = try makeCopy("C1_rescan", ceiling: 9, limiter: "Stale", extra: [
            "duplicate": "rescan", "same_as": "C1",
            "grade_review": ["ai_paused": true, "action": "verify", "advice": "Compare both faces before grading."],
        ])
        store.state.cards = [c1, verifyPeer, c2]
        #expect(store.matchesDecision(readyDecision, group: "hold") && !store.matchesDecision(readyDecision, group: "ready"))
        let verifyRow = store.gradingRowPresentation(for: readyDecision, card: c1)
        #expect(verifyRow.group == "hold" && verifyRow.held && !verifyRow.showQuoteSummary && !verifyRow.reason.contains("Ready to submit"))
        #expect(store.gradingBlockReason(for: .add("C1"), proposed: []) != nil)
        let verifyComp = store.copyComparisonPresentation(for: copies, currentCard: c2)
        #expect(verifyComp.leaders.isEmpty && verifyComp.limit == nil && verifyComp.measuredCount == 1)
        #expect(verifyComp.entries.first(where: { $0.id == "C1" })?.subtitle.contains("Limited to 9") == false)

        // Non-leader C2 becoming held drops measuredCount below 2 and clears stale leader C1.
        let c2PeerShared = try makeCopy("C2_rescan", ceiling: 7, limiter: "Stale", extra: [
            "duplicate": "rescan", "same_as": "C2",
            "page_dispute": true, "shared_faces": "C2_rescan front · other front",
        ])
        store.state.cards = [c1, c2, c2PeerShared]
        let peerComp = store.copyComparisonPresentation(for: copies, currentCard: c1)
        #expect(peerComp.title == "Compare copies" && peerComp.leaders.isEmpty && peerComp.limit == nil && peerComp.measuredCount == 1)
        #expect(peerComp.entries.first(where: { $0.id == "C2" })?.subtitle.contains("original image") == true)
        #expect(peerComp.entries.first(where: { $0.id == "C2" })?.subtitle.contains("Limited to 7") == false)

        // Stale ceiling projection (C2 improved to 9 so C1 is no longer the sole leader) clears stale leader projection.
        let c2Tied = try makeCopy("C2", ceiling: 9, limiter: "Limited to 9 by top-left wear.")
        store.state.cards = [c1, c2Tied]
        let staleTieComp = store.copyComparisonPresentation(for: copies, currentCard: c1)
        #expect(staleTieComp.title == "Compare copies" && staleTieComp.leaders.isEmpty && staleTieComp.limit == nil && staleTieComp.measuredCount == 2)
    }

    private func heldFixtureCard(_ id: String, extra: [String: Any] = [:]) throws -> Card {
        let probabilities: [String: Double] = [
            "1": 0, "2": 0, "3": 0, "4": 0, "5": 0, "6": 0, "7": 0, "8": 0, "9": 1, "10": 0,
        ]
        let review: [String: Any] = [
            "ai_paused": false, "action": "inspect", "level": "high", "dpi": 600,
            "front_corners": 4, "back_corners": 4, "ceiling": 10, "edge_status": "clear", "prediction": 9,
        ]
        let comparison: [String: Any] = [
            "grade": 9, "raw": 1000, "price": 15000, "fee": 2500, "net": 12500,
            "gain": 11500, "break_even": 3500, "above_limit": false,
        ]
        let summary: [String: Any] = [
            "source": "ai", "grade": 9, "recommendation": "Consider grading",
            "reason": "Verified", "comparison": comparison,
            "interval": ["low": 9, "high": 9, "share": 1],
        ]
        let model: [String: Any] = [
            "expected_value": 150, "expected_net": 115, "raw_value": 10,
            "fee": 25, "p_profitable": 1, "p_covered": 1,
        ]
        var row: [String: Any] = [
            "card_id": id, "batch": "box01", "card_code": "1989-UD-1-GRIFFEY",
            "year": "1989", "brand": "UD", "card_number": "1", "player": "KEN GRIFFEY JR",
            "front_file": "\(id)-f.jpg", "back_file": "\(id)-b.jpg", "status": "ok", "sides": "checked",
            "corners_seen": "4", "back_corners_seen": "4",
            "centering_left_right": "50/50", "centering_top_bottom": "50/50", "centering_worst": "50",
            "backing_sites": "front top-left|front top-right|front bottom-left|front bottom-right|back top-left|back top-right|back bottom-left|back bottom-right",
            "scan_grade": "10", "ai_grade": "9", "ai_expected": "9.10", "ai_prob_map": probabilities,
            "ai_ev": model, "grade_review": review, "review_summary": summary,
            "worth": "10.00", "price_ungraded": "10.00", "price_psa9": "150.00", "price_psa10": "300.00",
            "price_product": "price guide: KEN GRIFFEY JR #1", "price_unconfirmed": false,
            "submission_eligible": true, "judged_grade": "9", "judged_price": "150.00",
            "grading_gain": "115.00", "worth_grading": true,
            "long_grade": "10", "long_price": "300.00", "long_gain": "265.00", "long_shot": true,
        ]
        row.merge(extra) { _, new in new }
        let snapshot: [String: Any] = ["cards": [row], "settings": ["fee": 25, "min_gain": 50]]
        return try JSONDecoder().decode(AppState.self, from: JSONSerialization.data(withJSONObject: snapshot)).cards[0]
    }

    private func reviewCard(_ id: String, extra: [String: Any] = [:]) throws -> Card {
        var base: [String: Any] = [
            "card_id": id,
            "batch": "box01",
            "year": "1989",
            "brand": "UD",
            "card_number": "1",
            "player": "KEN GRIFFEY JR",
            "card_code": "1989-UD-1-GRIFFEY",
            "front_file": "images/\(id)_f.jpg",
            "back_file": "images/\(id)_b.jpg",
            "scanned_at": "2026-12-20T10:00:00Z",
            "edit_version": "ev-\(id)",
            "status": "ok",
            "sides": "checked",
            "dpi": "600",
            "corners_seen": "4",
            "back_corners_seen": "4",
            "centering_left_right": "52/48",
            "centering_top_bottom": "54/46",
            "centering_worst": "54",
            "centring_grade": "10",
            "scan_grade": "9",
            "condition_grade": "9",
            "corner_wear": "0.12",
            "border_marks": "0.03",
            "ai_grade": "9",
            "ai_expected": "8.90",
            "ai_model": "model-v1",
            "ai_prob_map": ["9": 1.0],
            "price_product": "price guide: KEN GRIFFEY JR #1",
            "price_unconfirmed": false,
            "submission_eligible": true,
            "worth": "120.00",
            "price_ungraded": "120.00",
            "price_psa9": "300.00",
            "grade_review": [
                "ai_paused": false,
                "action": "inspect",
                "level": "high",
                "dpi": 600,
                "front_corners": 4,
                "back_corners": 4,
                "ceiling": 9,
                "prediction": 9,
                "edge_status": "clear",
                "conflict": false,
                "limiter": "Limited to 9 by minor corner wear.",
                "advice": "Inspect corners under light.",
                "explanation": [
                    "basis": "AI estimate 9 within scan limit 9.",
                    "support": "All 8 corners observed at 600 dpi.",
                    "outlook": "Another scan is unlikely to change the limit.",
                    "factors": [
                        [
                            "name": "Corners",
                            "limit": 9,
                            "binding": true,
                            "detail": "Minor wear at top-left.",
                            "area": "corners",
                            "side": "front",
                        ]
                    ],
                ],
            ],
        ]
        for (k, v) in extra { base[k] = v }
        let data = try JSONSerialization.data(withJSONObject: base)
        return try JSONDecoder().decode(Card.self, from: data)
    }

    @Test("A feeder position dispute or linked PSA conflict pauses measurements and rescan preparation")
    @MainActor func measurementAndReviewSurfacesUnderProjectedPositionAndLinkedPSAConflict() throws {
        let (store, dir, suite) = try makeOfflineStore()
        defer {
            store.defaults.removePersistentDomain(forName: suite)
            try? FileManager.default.removeItem(at: dir)
        }

        // Clean controls: healthy linked pair + separate copy.
        let cleanOwner = try reviewCard("clean_owner")
        let cleanRescan = try reviewCard("clean_rescan", extra: [
            "duplicate": "rescan", "same_as": "clean_owner",
        ])
        let separateCopy = try reviewCard("sep_copy", extra: [
            "duplicate": "copy", "same_as": "proj_owner",
        ])

        // Projected position conflict: copy_positions.Inventory clears duplicate/same_as and puts both in positionReview.members.
        let projOwner = try reviewCard("proj_owner")
        var projPeer = try reviewCard("proj_peer", extra: [
            "position_conflict": true,
            "rescan_blocked": "proj_owner was in position 1 and proj_peer in position 2 of the same feeder pass.",
        ])
        projPeer.positionReview = PositionReview(
            members: ["proj_owner", "proj_peer"],
            counted: ["proj_owner", "proj_peer"],
            unassigned: []
        )

        // Linked PSA grading conflict on a confirmed rescan peer (owner card itself still carries stale clean fields).
        let psaOwner = try reviewCard("psa_owner")
        let psaRescan = try reviewCard("psa_rescan", extra: [
            "duplicate": "rescan",
            "same_as": "psa_owner",
            "grading_status": "conflict",
            "grading_conflict": "Linked scans have separate PSA returns.",
        ])

        store.state.cards = [cleanOwner, cleanRescan, separateCopy, projOwner, projPeer, psaOwner, psaRescan]

        // Clean controls stay operational.
        for control in [cleanOwner, separateCopy] {
            let rev = try #require(control.gradeReview)
            let panel = store.gradeReviewPresentation(for: control, review: rev)
            #expect(!panel.paused && panel.showScores && panel.showTipCounts && !panel.factors.isEmpty)
            #expect(store.cornerLoupePresentation(for: control).measurementsAvailable)
            #expect(store.scanMetrics(for: control).centeringAvailable)
            #expect(store.scanSummary(for: control).contains("AI estimate 9"))
            #expect(store.gradeAction(for: control, expanded: true) == .inspect)
            #expect(store.canPrepareRescan(control))
        }

        for held in [projOwner, psaOwner] {
            let rev = try #require(held.gradeReview)
            let panel = store.gradeReviewPresentation(for: held, review: rev)
            #expect(panel.paused)
            #expect(!panel.showScores)
            #expect(!panel.showTipCounts)
            #expect(panel.factors.isEmpty)

            let loupe = store.cornerLoupePresentation(for: held)
            #expect(!loupe.measurementsAvailable)
            #expect(loupe.cornersSeenText == nil)

            let metrics = store.scanMetrics(for: held)
            #expect(!metrics.centeringAvailable)
            #expect(metrics.cornerWearLabel == nil)
            #expect(metrics.borderMarksLabel == nil)

            let summary = store.scanSummary(for: held)
            #expect(!summary.contains("AI estimate"))
            #expect(!summary.contains("Scan limit"))
            #expect(!summary.contains("4/4 front corners"))

            #expect(store.gradeAction(for: held, expanded: true) == nil)
            #expect(store.rescanBlockReason(for: held) != nil)
            #expect(store.findingSaveIssue(for: held.id) != nil)
            #expect(!store.canRequestAIGrade(for: held))
            #expect(!store.canBatchAIGrade(for: held))
            #expect(!store.canMeasureCard(held))
        }
    }

    @Test("Linked and projected disputes block grading choices while keeping plan removal available")
    @MainActor func gradingBlockReasonCoversProjectedPositionAndLinkedPSAConflict() throws {
        let (store, dir, suite) = try makeOfflineStore()
        defer {
            store.defaults.removePersistentDomain(forName: suite)
            try? FileManager.default.removeItem(at: dir)
        }

        let cleanOwner = try reviewCard("clean_owner")
        let projOwner = try reviewCard("proj_owner")
        var projPeer = try reviewCard("proj_peer", extra: ["position_conflict": true])
        projPeer.positionReview = PositionReview(
            members: ["proj_owner", "proj_peer"], counted: ["proj_owner", "proj_peer"], unassigned: []
        )
        let psaOwner = try reviewCard("psa_owner")
        let psaRescan = try reviewCard("psa_rescan", extra: [
            "duplicate": "rescan", "same_as": "psa_owner",
            "grading_status": "conflict", "grading_conflict": "Linked scans have separate PSA returns.",
        ])
        store.state.cards = [cleanOwner, projOwner, projPeer, psaOwner, psaRescan]

        #expect(store.gradingBlockReason(for: .add("clean_owner"), proposed: []) == nil)
        #expect(store.gradingBlockReason(for: .remove("proj_owner"), proposed: []) == nil)
        #expect(store.gradingBlockReason(for: .remove("psa_owner"), proposed: []) == nil)

        #expect(store.gradingBlockReason(for: .queue(["proj_owner"]), proposed: []) != nil)
        #expect(store.gradingBlockReason(for: .add("proj_owner"), proposed: []) != nil)
        #expect(store.gradingBlockReason(for: .queue(["psa_owner"]), proposed: []) != nil)
        #expect(store.gradingBlockReason(for: .add("psa_owner"), proposed: []) != nil)
    }

    @Test("Quick Review, card edits and turns respect the current copy and its peers")
    @MainActor func quickReviewEditsAndTransformsEnforceLinkedAndProjectedHolds() throws {
        let (store, dir, suite) = try makeOfflineStore()
        defer {
            store.defaults.removePersistentDomain(forName: suite)
            try? FileManager.default.removeItem(at: dir)
        }

        let clean = try reviewCard("clean")
        let unrelatedDup = try reviewCard("dup_other", extra: [
            "duplicate": "", "same_as": "clean",
            "grade_review": ["ai_paused": true, "action": "verify"],
        ])
        let verifyOwner = try reviewCard("verify_owner")
        let verifyPeer = try reviewCard("verify_peer", extra: [
            "duplicate": "rescan", "same_as": "verify_owner",
            "grade_review": ["ai_paused": true, "action": "verify"],
        ])
        let projOwner = try reviewCard("proj_owner")
        var projPeer = try reviewCard("proj_peer", extra: ["position_conflict": true])
        projPeer.positionReview = PositionReview(
            members: ["proj_owner", "proj_peer"], counted: ["proj_owner", "proj_peer"], unassigned: []
        )
        let psaOwner = try reviewCard("psa_owner")
        let psaPeer = try reviewCard("psa_peer", extra: [
            "duplicate": "rescan", "same_as": "psa_owner",
            "grading_status": "conflict", "grading_conflict": "Return conflict on linked scan.",
        ])

        store.state.cards = [clean, unrelatedDup, verifyOwner, verifyPeer, projOwner, projPeer, psaOwner, psaPeer]

        // A possible duplicate on a separate record does not hold the clean card.
        #expect(store.quickReviewConfirmIssue(for: "clean") == nil)
        #expect(store.canTransformScan(clean))
        #expect(store.cardEditBlockReason(for: "clean", changes: ["player": "KEN GRIFFEY JR"]) == nil)

        // Linked verify & projected positionReview.members must block Quick Review confirmation.
        #expect(store.quickReviewConfirmIssue(for: "verify_owner") != nil)
        #expect(store.quickReviewConfirmIssue(for: "proj_owner") != nil)

        // Linked holds & projected positionReview.members must block edits and transforms.
        #expect(!store.canTransformScan(projOwner))
        #expect(store.triageBlockReason(cards: [projOwner], status: .submit) != nil)
        #expect(store.triageBlockReason(cards: [psaOwner], status: .submit) != nil)
        #expect(store.cardEditBlockReason(for: "verify_owner", changes: ["note": "check both sides"]) == nil)
        #expect(store.cardEditBlockReason(for: "psa_owner", changes: ["own_grade": ""]) == nil)
        #expect(store.cardEditBlockReason(for: "proj_owner", changes: ["protection": "manual"]) == nil)
        #expect(store.rescanBlockReason(for: verifyOwner) != nil)

        // A disputed location can be recorded only on the peer. Neither endpoint
        // of a duplicate choice may be assigned another position.
        let candidate = try reviewCard("candidate", extra: ["duplicate": "", "same_as": "proj_owner"])
        let assigned = try reviewCard("proj_owner", extra: ["duplicate": "", "same_as": "clean"])
        store.state.cards = [clean, candidate, assigned, projPeer, unrelatedDup]
        store.selectedFilter = .undecided
        #expect(store.duplicateBatchIssue(for: [candidate]) != nil)
        #expect(store.duplicateBatchIssue(for: [assigned]) != nil)
        #expect(store.undecidedDuplicatesCount == 1)
        #expect(store.filteredCards.map(\.id) == ["dup_other"])
        #expect(store.positionConflictTargetID(for: assigned) == projPeer.id)
        #expect(store.cardEditBlockReason(for: "proj_owner", changes: ["note": "edit"]) != nil)
        #expect(store.cardEditBlockReason(for: "verify_owner", changes: ["player": "PETE ROSE"]) != nil)
        #expect(store.cardEditBlockReason(for: "psa_owner", changes: ["own_grade": "9"]) != nil)
        #expect(store.cardEditBlockReason(for: "psa_owner", changes: ["triage": "submit"]) != nil)
    }
    @Test("Disputed cards cannot revive a cached price or hide a verified personal set value")
    @MainActor func libraryTotalsAndSetManualValueConsistency() throws {
        let (store, dir, suite) = try makeOfflineStore()
        defer {
            store.defaults.removePersistentDomain(forName: suite)
            try? FileManager.default.removeItem(at: dir)
        }

        // Case A: Held manual-value card with empty worth (or stale server total of $250 from prior guide quote) must not surface $250.
        let heldPersonal = try reviewCard("held_personal", extra: [
            "value": "18.00", "worth": "", "price_ungraded": "250.00",
        ])
        let verifyPeer = try reviewCard("verify_peer", extra: [
            "duplicate": "rescan", "same_as": "held_personal",
            "grade_review": ["ai_paused": true, "action": "verify"],
        ])
        store.state.cards = [heldPersonal, verifyPeer]
        store.state.totals = LibraryTotals(cards: 1, value: "250.00")
        #expect(store.libraryValue == nil)
        #expect(store.libraryValueSummary == .unavailable(valuedCount: 1, held: true))

        store.state.totals = LibraryTotals(cards: 1, value: "18.00")
        #expect(store.libraryValue == 18)
        store.state.totals = LibraryTotals(cards: 2, value: "18.00")
        #expect(store.libraryValueSummary == .unavailable(valuedCount: 1, held: true))

        let hand = try reviewCard("held_personal", extra: [
            "price_product": "entered by hand", "value": "", "worth": "250.00", "price_ungraded": "12.00",
        ])
        store.state.cards = [hand, verifyPeer]
        store.state.totals = LibraryTotals(cards: 1, value: "250.00")
        #expect(store.libraryValue == nil)
        store.state.totals = LibraryTotals(cards: 1, value: "12.00")
        #expect(store.libraryValueSummary == .amount(12))

        // No displayed price supports a non-zero library total here.
        let unconfirmed = try reviewCard("unconf", extra: [
            "price_unconfirmed": true, "worth": "", "value": "", "price_ungraded": "",
        ])
        store.state.cards = [unconfirmed]
        store.state.totals = LibraryTotals(cards: 1, value: "250.00")
        #expect(store.libraryValue == nil)
        #expect(store.libraryValueSummary == .unavailable(valuedCount: 0, held: true))

        // Case C: Manual-valued card in a set whose server-projected positionReview includes an unassigned scan (not counted in sets.inventory).
        var manualCounted = try reviewCard("manual_a", extra: [
            "year": "1982", "brand": "TOPPS", "card_number": "20",
            "price_product": "entered by hand", "value": "18.00", "worth": "18.00", "price_ungraded": "18.00",
            "position_conflict": true,
        ])
        var manualUnassigned = try reviewCard("manual_u", extra: [
            "year": "1982", "brand": "TOPPS", "card_number": "20",
            "price_product": "", "value": "", "worth": "", "price_ungraded": "",
            "position_conflict": true, "second_look": "review",
        ])
        let plan = PositionReview(
            members: ["manual_a", "manual_b", "manual_u"],
            counted: ["manual_a", "manual_b"],
            unassigned: ["manual_u"]
        )
        let manualSecond = try reviewCard("manual_b", extra: [
            "year": "1982", "brand": "TOPPS", "card_number": "20",
            "price_product": "entered by hand", "value": "20.00", "worth": "20.00", "price_ungraded": "20.00",
            "position_conflict": true,
        ])
        manualCounted.positionReview = plan
        manualUnassigned.positionReview = plan
        var manualSecondWithPlan = manualSecond
        manualSecondWithPlan.positionReview = plan
        let manualSet = SetInventory(
            year: "1982", brand: "TOPPS", cardsCount: 100, have: 1, copies: 2, value: 38.0,
            doubles: ["20": 2], unknown: [], missing: []
        )
        store.state.cards = [manualCounted, manualSecondWithPlan, manualUnassigned]
        store.state.sets = [manualSet]
        // Server sets.inventory counts only counted originals (copies == 2, value == 38.0).
        // Owner's independent manual values must remain visible.
        #expect(store.setValueSummary(for: manualSet) == .amount(38))
        #expect(store.setsValueSummary == .amount(38))
        store.state.totals = LibraryTotals(cards: 2, value: "38")
        #expect(store.libraryValueSummary == .amount(38))
        store.state.totals = LibraryTotals(cards: 3, value: "38")
        #expect(store.libraryValue == nil)
    }

    @MainActor private func makeOfflineStore() throws -> (AppStore, URL, String) {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        let suite = "OrganizationTests.\(UUID().uuidString)"
        let defaults = try #require(UserDefaults(suiteName: suite))
        let store = AppStore(
            defaultServerURL: "",
            cache: OfflineCache(directory: dir.appendingPathComponent("cache")),
            guideStore: OfflineGuideStore(directory: dir.appendingPathComponent("guide")),
            uploadQueue: UploadQueue(directory: dir.appendingPathComponent("queue")),
            userDefaults: defaults
        )
        return (store, dir, suite)
    }

    @Test("Filter and sort withhold untrusted guide values and grade projections on linked, verify and position holds while keeping manual and professional evidence")
    @MainActor func heldFilterAndSortWithholding() throws {
        let (store, dir, suite) = try makeOfflineStore()
        defer {
            store.defaults.removePersistentDomain(forName: suite)
            try? FileManager.default.removeItem(at: dir)
        }

        let clean = try heldFixtureCard("clean", extra: [
            "centering_left_right": "58/42", "centering_top_bottom": "56/44", "centering_worst": "58",
            "ai_grade": "8", "ai_expected": "7.80",
            "ai_prob_map": ["1": 0, "2": 0, "3": 0, "4": 0, "5": 0, "6": 0, "7": 0, "8": 1, "9": 0, "10": 0],
            "ai_ev": ["expected_value": 100, "expected_net": 70, "raw_value": 5, "fee": 25, "p_profitable": 1, "p_covered": 1],
            "grade_review": ["ai_paused": false, "action": "inspect", "level": "high", "dpi": 600,
                             "front_corners": 4, "back_corners": 4, "ceiling": 9, "edge_status": "clear", "prediction": 8],
            "review_summary": ["source": "ai", "grade": 8, "recommendation": "Consider grading", "reason": "Verified",
                               "comparison": ["grade": 8, "raw": 500, "price": 10000, "fee": 2500, "net": 7500,
                                              "gain": 7000, "break_even": 3000, "above_limit": false]],
            "worth": "5.00", "price_ungraded": "5.00", "price_psa8": "100.00", "price_psa9": "200.00",
            "judged_grade": "8", "judged_price": "100.00", "grading_gain": "70.00", "worth_grading": true,
            "long_grade": "9", "long_price": "200.00", "long_gain": "170.00", "long_shot": false,
        ])
        let cleanLongshot = try heldFixtureCard("clean_longshot", extra: [
            "centering_left_right": "60/40", "centering_top_bottom": "58/42", "centering_worst": "60",
            "ai_grade": "8", "ai_expected": "7.50",
            "ai_prob_map": ["1": 0, "2": 0, "3": 0, "4": 0, "5": 0, "6": 0, "7": 0, "8": 1, "9": 0, "10": 0],
            "ai_ev": ["expected_value": 40, "expected_net": 10, "raw_value": 5, "fee": 25, "p_profitable": 1, "p_covered": 1],
            "grade_review": ["ai_paused": false, "action": "inspect", "level": "high", "dpi": 600,
                             "front_corners": 4, "back_corners": 4, "ceiling": 9, "edge_status": "clear", "prediction": 8],
            "review_summary": ["source": "ai", "grade": 8, "recommendation": "Review", "reason": "Verified",
                               "comparison": ["grade": 8, "raw": 500, "price": 4000, "fee": 2500, "net": 1500,
                                              "gain": 1000, "break_even": 3000, "above_limit": false]],
            "worth": "5.00", "price_ungraded": "5.00", "price_psa8": "40.00", "price_psa9": "200.00",
            "judged_grade": "8", "judged_price": "40.00", "grading_gain": "10.00", "worth_grading": false,
            "long_grade": "9", "long_price": "200.00", "long_gain": "170.00", "long_shot": true,
        ])
        let origShared = try heldFixtureCard("orig_shared")
        let repeatShared = Card(
            cardId: "repeat_shared", batch: "box01", sameAs: "orig_shared", duplicate: "rescan",
            sharedImage: true, sharedFaces: "repeat_shared back · peer front"
        )
        let origDisputed = try heldFixtureCard("orig_disputed", extra: [
            "ai_ev": ["expected_value": 45, "expected_net": 10, "raw_value": 10, "fee": 25, "p_profitable": 1, "p_covered": 1],
            "review_summary": ["source": "ai", "grade": 9, "recommendation": "Review", "reason": "Verified",
                               "comparison": ["grade": 9, "raw": 1000, "price": 4500, "fee": 2500, "net": 2000,
                                              "gain": 1000, "break_even": 3500, "above_limit": false]],
            "price_psa9": "45.00", "judged_price": "45.00", "grading_gain": "10.00", "worth_grading": false,
            "long_grade": "10", "long_price": "300.00", "long_gain": "265.00", "long_shot": true,
        ])
        let repeatDisputed = Card(
            cardId: "repeat_disputed", batch: "box01", sameAs: "orig_disputed", duplicate: "rescan",
            pageDispute: true, sharedFaces: "repeat_disputed front · peer front"
        )
        let verifyHeld = try heldFixtureCard("verify_held", extra: [
            "own_grade": "10", "worth": "300.00", "price_ungraded": "300.00",
            "grade_review": ["ai_paused": true, "action": "verify", "front_corners": 4, "back_corners": 4],
        ])
        let positionHeld = try heldFixtureCard("position_held", extra: [
            "own_grade": "10", "worth": "250.00", "price_ungraded": "250.00",
            "position_conflict": true,
        ])
        let manualVerify = try heldFixtureCard("manual_verify", extra: [
            "own_grade": "10", "value": "18.00", "worth": "18.00", "price_ungraded": "12.00",
            "price_product": "entered by hand",
            "grade_review": ["ai_paused": true, "action": "verify", "front_corners": 4, "back_corners": 4],
        ])
        let returnedClean = try heldFixtureCard("returned_clean", extra: [
            "grading_status": "returned", "grading_conflict": "", "specimen_id": "sp1", "capture_id": "cap1",
            "own_grade": "9", "ai_grade": "", "ai_expected": "", "ai_prob_map": [String: Double](), "ai_ev": NSNull(),
            "worth": "12.00", "price_ungraded": "12.00",
            "worth_grading": false, "long_shot": false, "review_summary": NSNull(),
        ])

        // Positive baseline: without their linked repeats, the originals genuinely qualify for all filters/sorts.
        #expect(origShared.meetsGradingTarget && origShared.hasAIGrade && CardLogic.primaryGrade(of: origShared) == 9)
        #expect(origShared.currentCentering?.worst == 50 && origDisputed.meetsHigherTarget)
        #expect(clean.meetsGradingTarget && cleanLongshot.meetsHigherTarget && !returnedClean.hasGradingConflict)

        let deck = [origShared, repeatShared, origDisputed, repeatDisputed, verifyHeld, positionHeld, manualVerify, returnedClean, clean, cleanLongshot]
        func directIDs(_ filter: CardFilter, sort: CardSort = .scan) -> [String] {
            CardLogic.filterAndSort(cards: deck, search: "", batch: "", filter: filter, sort: sort, activeSet: nil).map(\.cardId)
        }

        // Untrusted guide/grade projections on all three hold types are excluded from .worth, .top, .aiGraded, .longshot.
        #expect(directIDs(.worth) == ["clean"])
        #expect(directIDs(.longshot) == ["clean_longshot"])
        #expect(directIDs(.aiGraded) == ["clean", "clean_longshot"])
        #expect(directIDs(.top) == ["returned_clean"])

        // Held cards sort behind clean/manual/professional evidence across .grade, .aiGrade, .centeringBest, .value, .gradingGain.
        #expect(Array(directIDs(.all, sort: .grade).prefix(3)) == ["returned_clean", "clean", "clean_longshot"])
        #expect(Array(directIDs(.all, sort: .aiGrade).prefix(2)) == ["clean", "clean_longshot"])
        #expect(Array(directIDs(.all, sort: .centeringBest).prefix(3)) == ["returned_clean", "clean", "clean_longshot"])
        #expect(Array(directIDs(.all, sort: .gradingGain).prefix(2)) == ["clean", "clean_longshot"])
        // .value preserves genuine manual value (18) and clean values (12, 5, 5) while withholding guide values (300, 250, 10, 10).
        #expect(Array(directIDs(.all, sort: .value).prefix(4)) == ["manual_verify", "returned_clean", "clean", "clean_longshot"])

        // AppStore.filteredCards also propagates inbox/queue-only shared holds onto an otherwise clean original.
        let inboxHeld = try heldFixtureCard("inbox_held", extra: ["worth": "10.00", "price_ungraded": "10.00"])
        let stateJSON = #"""
        {"library":"cards","cards":[],"home":{"source":{"key":"k","name":"Cards","host":"mac","label":"Mac"},
         "tasks":[],"batch":"box01","recent":[],"boxes":[],
         "inbox":{"items":[{"card_id":"inbox_held","target_id":"","kind":"pair","reason":"Shared","later":false,
                           "version":"v1","shared_image":true,"shared_faces":"inbox_held front · z back"}],
                  "identified":1,"opportunities":["inbox_held","orig_shared","orig_disputed","verify_held","position_held","clean","clean_longshot"],
                  "resume":"","resume_version":""}}}
        """#
        store.state = try JSONDecoder().decode(AppState.self, from: Data(stateJSON.utf8))
        store.state.cards = [inboxHeld, origShared, repeatShared, origDisputed, repeatDisputed, verifyHeld, positionHeld, clean, cleanLongshot]
        store.selectedFilter = .worth
        #expect(store.filteredCards.map(\.cardId) == ["clean"])
        store.selectedFilter = .top
        #expect(store.filteredCards.isEmpty)
        store.selectedFilter = .aiGraded
        #expect(store.filteredCards.map(\.cardId) == ["clean", "clean_longshot"])
        store.selectedFilter = .longshot
        #expect(store.filteredCards.map(\.cardId) == ["clean_longshot"])
        store.selectedFilter = .all
        store.selectedSort = .value
        #expect(Array(store.filteredCards.prefix(2).map(\.cardId)) == ["clean", "clean_longshot"])
        store.selectedSort = .centeringBest
        #expect(Array(store.filteredCards.prefix(2).map(\.cardId)) == ["clean", "clean_longshot"])
        store.selectedSort = .gradingGain
        #expect(Array(store.filteredCards.prefix(2).map(\.cardId)) == ["clean", "clean_longshot"])

        // OrganizerHomeView active opportunities exclude held cards and keep clean ones.
        let opportunities = store.activeOpportunityCards(from: store.state.home?.inbox?.opportunities ?? [])
        #expect(opportunities.map(\.cardId) == ["clean", "clean_longshot"])
    }

    @Test("Library totals, CardsView narrowed totals and OrganizerHomeView distinguish clean zero, no price and unavailable holds")
    @MainActor func totalsAndNarrowedValueSummaries() throws {
        let (store, dir, suite) = try makeOfflineStore()
        defer {
            store.defaults.removePersistentDomain(forName: suite)
            try? FileManager.default.removeItem(at: dir)
        }

        // Clean unpriced library -> .none ("No prices yet").
        store.state.cards = [Card(cardId: "blank", batch: "box01"), Card(cardId: "graded_only", batch: "box01", pricePsa10: "30.00")]
        store.state.totals = LibraryTotals(cards: 2, value: "0.00")
        #expect(store.libraryValue == nil && store.valuedCardCount == 0)
        #expect(store.libraryValueSummary == .none)
        #expect(store.cardsValueSummary(for: store.keptCards, showsWholeLibrary: false) == .none)

        // Clean explicit zero -> .amount(0), distinct from .none and .unavailable.
        store.state.cards = [Card(cardId: "zero", batch: "box01", value: "0.00", worth: "0.00")]
        store.state.totals = LibraryTotals(cards: 1, value: "0.00")
        #expect(store.libraryValue == 0 && store.valuedCardCount == 1)
        #expect(store.libraryValueSummary == .amount(0))
        #expect(store.cardsValueSummary(for: store.keptCards, showsWholeLibrary: false) == .amount(0))

        // Clean priced card without server totals -> unavailable (not "No prices yet").
        let clean = try heldFixtureCard("clean", extra: ["worth": "25.00", "price_ungraded": "25.00"])
        store.state.cards = [clean]
        store.state.totals = nil
        #expect(store.libraryValue == nil && store.valuedCardCount == 1)
        #expect(store.libraryValueSummary == .unavailable(valuedCount: 1, held: false))

        // Each hold type with an untrusted guide value withholds libraryValue, excludes from valuedCardCount,
        // and marks both whole-library and narrowed mixed totals unavailable instead of showing partial sums.
        let heldCases: [([Card], String)] = [
            ([try heldFixtureCard("orig_shared", extra: ["worth": "10.00", "price_ungraded": "10.00"]),
              Card(cardId: "rep1", batch: "box01", sameAs: "orig_shared", duplicate: "rescan", sharedImage: true)],
             "orig_shared"),
            ([try heldFixtureCard("orig_disputed", extra: ["worth": "10.00", "price_ungraded": "10.00"]),
              Card(cardId: "rep2", batch: "box01", sameAs: "orig_disputed", duplicate: "rescan", pageDispute: true)],
             "orig_disputed"),
            ([try heldFixtureCard("verify_card", extra: [
                "worth": "10.00", "price_ungraded": "10.00",
                "grade_review": ["ai_paused": true, "action": "verify"],
            ])], "verify_card"),
            ([try heldFixtureCard("pos_card", extra: [
                "worth": "10.00", "price_ungraded": "10.00", "position_conflict": true,
            ])], "pos_card"),
        ]

        for (heldGroup, heldID) in heldCases {
            let heldCard = try #require(heldGroup.first { $0.cardId == heldID })
            store.state.cards = [clean] + heldGroup
            store.state.totals = LibraryTotals(cards: 2, value: "35.00")
            #expect(store.libraryValue == nil)
            #expect(store.valuedCardCount == 1)
            #expect(store.libraryValueSummary == .unavailable(valuedCount: 1, held: true))
            #expect(store.cardsValueSummary(for: [clean, heldCard], showsWholeLibrary: false) == .unavailable(valuedCount: 1, held: true))
            #expect(store.cardsValueSummary(for: [heldCard], showsWholeLibrary: false) == .unavailable(valuedCount: 0, held: true))
            #expect(store.cardsValueSummary(for: [clean], showsWholeLibrary: false) == .amount(25))

            // Held card alone -> unavailable(valuedCount: 0, held: true), never "No prices yet".
            store.state.cards = heldGroup
            store.state.totals = LibraryTotals(cards: 1, value: "10.00")
            #expect(store.libraryValue == nil && store.valuedCardCount == 0)
            #expect(store.libraryValueSummary == .unavailable(valuedCount: 0, held: true))
        }

        // Genuine manual value and hand-entered manual prices remain valid on held cards.
        let manualOwner = try heldFixtureCard("manual_owner", extra: [
            "value": "18.00", "worth": "18.00", "price_ungraded": "10.00",
            "grade_review": ["ai_paused": true, "action": "verify"],
        ])
        store.state.cards = [clean, manualOwner]
        store.state.totals = LibraryTotals(cards: 2, value: "43.00")
        #expect(store.libraryValue == 43 && store.valuedCardCount == 2)
        #expect(store.libraryValueSummary == .amount(43))
        #expect(store.cardsValueSummary(for: [clean, manualOwner], showsWholeLibrary: false) == .amount(43))

        let manualHand = try heldFixtureCard("manual_hand", extra: [
            "value": "", "worth": "12.00", "price_ungraded": "12.00",
            "price_product": "entered by hand", "position_conflict": true,
        ])
        store.state.cards = [manualHand]
        store.state.totals = LibraryTotals(cards: 1, value: "12.00")
        #expect(store.libraryValue == 12 && store.valuedCardCount == 1)
        #expect(store.libraryValueSummary == .amount(12))
        #expect(store.cardsValueSummary(for: [manualHand], showsWholeLibrary: false) == .amount(12))

        // Conflicting stale guide worth exceeding manual owner value still withholds totals.
        var conflictingWorth = manualOwner
        conflictingWorth.worth = "99.00"
        store.state.cards = [conflictingWorth]
        store.state.totals = LibraryTotals(cards: 1, value: "99.00")
        #expect(store.libraryValue == nil)
        #expect(store.libraryValueSummary == .unavailable(valuedCount: 1, held: true))
    }

    @Test("CardShowScannerView match summary withholds untrusted guide prices and saved centering while keeping manual quotes")
    @MainActor func matchSummaryHolds() throws {
        let (store, dir, suite) = try makeOfflineStore()
        defer {
            store.defaults.removePersistentDomain(forName: suite)
            try? FileManager.default.removeItem(at: dir)
        }

        let clean = try heldFixtureCard("clean")
        store.state.cards = [clean]
        let cleanSummary = store.matchSummary(for: clean)
        #expect(cleanSummary.rawPrice == 10 && cleanSummary.psa9Price == 150)
        #expect(!cleanSummary.ownershipHeld && !cleanSummary.manualOnly)
        #expect(cleanSummary.centeringText != nil && cleanSummary.centeringVerified)

        // Linked shared repeat and linked disputed repeat withhold guide prices and saved centering on the original.
        for disputed in [false, true] {
            let repeatCard = Card(
                cardId: "rep", batch: "box01", sameAs: "clean", duplicate: "rescan",
                sharedImage: disputed ? nil : true,
                pageDispute: disputed ? true : nil,
                sharedFaces: "rep back · other front"
            )
            store.state.cards = [clean, repeatCard]
            let heldSummary = store.matchSummary(for: clean)
            #expect(heldSummary.ownershipHeld && !heldSummary.manualOnly)
            #expect(heldSummary.rawPrice == nil && heldSummary.psa9Price == nil)
            #expect(heldSummary.centeringText == nil && !heldSummary.centeringVerified)
        }

        // Verify and positionConflict with guide prices withhold both prices and centering.
        let verifyCard = try heldFixtureCard("verify", extra: [
            "grade_review": ["ai_paused": true, "action": "verify"],
        ])
        let positionCard = try heldFixtureCard("pos", extra: ["position_conflict": true])
        for card in [verifyCard, positionCard] {
            store.state.cards = [card]
            let summary = store.matchSummary(for: card)
            #expect(summary.ownershipHeld && !summary.manualOnly)
            #expect(summary.rawPrice == nil && summary.psa9Price == nil && summary.centeringText == nil)
        }

        // Genuine manual prices remain available and labelled manual-only while centering stays withheld.
        let manualHeld = try heldFixtureCard("manual_held", extra: [
            "price_product": "entered by hand", "price_ungraded": "12.00", "price_psa9": "90.00",
            "grade_review": ["ai_paused": true, "action": "verify"],
        ])
        store.state.cards = [manualHeld]
        let manualSummary = store.matchSummary(for: manualHeld)
        #expect(manualSummary.ownershipHeld && manualSummary.manualOnly)
        #expect(manualSummary.rawPrice == 12 && manualSummary.psa9Price == 90)
        #expect(manualSummary.centeringText == nil && !manualSummary.centeringVerified)
    }

    @Test("Submission summary withholds stale fees when held without net, flags stale menu bar counts, and preserves #297 fee-only negative net")
    @MainActor func submissionSummaryPresentationHolds() throws {
        let (store, dir, suite) = try makeOfflineStore()
        defer {
            store.defaults.removePersistentDomain(forName: suite)
            try? FileManager.default.removeItem(at: dir)
        }

        // Empty clean queue stays hidden in MenuBarView.
        store.state.cards = []
        store.state.submission = nil
        #expect(!store.submissionSummary.showInMenuBar && store.submissionSummary.status == nil && store.submissionSummary.fees == nil)

        // #297 held manual fee-only row: submissionValuesHeld is true, submissionNet is -25,
        // verified fees stay visible, raw/graded stay withheld, and MenuBarView shows explicit fee-only negative net.
        let heldManual = try heldFixtureCard("held_manual", extra: [
            "triage": "submit", "price_product": "entered by hand", "price_unconfirmed": false,
            "price_ungraded": "10.00", "price_psa8": "150.00", "own_grade": "8",
            "submission_eligible": false, "judged_grade": "", "judged_price": "",
            "grading_gain": "", "worth_grading": false, "long_shot": false,
            "grade_review": ["action": "verify", "ai_paused": true],
        ])
        store.state.cards = [heldManual]
        store.state.settings.fee = 25
        store.state.submission = SubmissionTotals(cards: 1, fees: "25.00", rawValue: "10.00", gradedValue: "10.00", net: "-25.00")
        #expect(store.submissionValuesHeld && store.submissionNet == -25)
        let feeOnly = store.submissionSummary
        #expect(feeOnly.cardCount == 1 && feeOnly.isHeld && feeOnly.showInMenuBar)
        #expect(feeOnly.fees == 25 && feeOnly.rawValue == nil && feeOnly.gradedValue == nil && feeOnly.net == -25)
        #expect(feeOnly.status == .heldFeesOnly(-25))

        // Changing fee makes server fees stale -> submissionValuesHeld && submissionNet == nil -> stale fees withheld.
        store.state.settings.fee = 45
        #expect(store.submissionValuesHeld && store.submissionNet == nil)
        let staleFees = store.submissionSummary
        #expect(staleFees.isHeld && staleFees.fees == nil && staleFees.rawValue == nil && staleFees.gradedValue == nil && staleFees.net == nil)
        #expect(staleFees.status == .reviewRequired && staleFees.showInMenuBar)

        // Linked shared hold or positionConflict on queued row also withholds stale fees and requires queue review.
        store.state.settings.fee = 25
        store.state.cards = [
            heldManual,
            Card(cardId: "rep", batch: "box01", sameAs: "held_manual", duplicate: "rescan", sharedImage: true),
        ]
        #expect(store.submissionValuesHeld && store.submissionNet == nil)
        #expect(store.submissionSummary.fees == nil && store.submissionSummary.status == .reviewRequired)

        var posQueued = heldManual
        posQueued.positionConflict = true
        store.state.cards = [posQueued]
        #expect(store.submissionValuesHeld && store.submissionNet == nil)
        #expect(store.submissionSummary.fees == nil && store.submissionSummary.status == .reviewRequired)

        // Stale server count of 0 with 1 live queued card stays visible in MenuBarView with live count and reviewRequired.
        store.state.cards = [heldManual]
        store.state.submission = SubmissionTotals(cards: 0, fees: "0.00", rawValue: "0.00", gradedValue: "0.00", net: "0.00")
        let staleZero = store.submissionSummary
        #expect(staleZero.cardCount == 1 && staleZero.showInMenuBar && staleZero.fees == nil && staleZero.status == .reviewRequired)

        // Stale server count of 2 with 0 live queued cards surfaces stale review condition without fabricating 2 queued cards.
        store.state.cards = []
        store.state.submission = SubmissionTotals(cards: 2, fees: "50.00", rawValue: "20.00", gradedValue: "160.00", net: "90.00")
        let stalePhantom = store.submissionSummary
        #expect(stalePhantom.cardCount == 0 && stalePhantom.showInMenuBar && stalePhantom.fees == nil && stalePhantom.status == .reviewRequired)

        // Clean verified queue reports verifiedNet and all amounts.
        let cleanQueued = try heldFixtureCard("clean_q", extra: ["triage": "submit"])
        store.state.cards = [cleanQueued]
        store.state.submission = SubmissionTotals(cards: 1, fees: "25.00", rawValue: "10.00", gradedValue: "150.00", net: "115.00")
        let verified = store.submissionSummary
        #expect(!verified.isHeld && verified.cardCount == 1 && verified.showInMenuBar)
        #expect(verified.fees == 25 && verified.rawValue == 10 && verified.gradedValue == 150 && verified.net == 115)
        #expect(verified.status == .verifiedNet(115))
    }

    @Test("Conflicting scan counts cannot promote a match, a candidate or a grade filter")
    @MainActor func conflictedScanInValueLists() throws {
        let (store, dir, suite) = try makeOfflineStore()
        defer {
            store.defaults.removePersistentDomain(forName: suite)
            try? FileManager.default.removeItem(at: dir)
        }
        let clean = try heldFixtureCard("clear")
        let stale = try heldFixtureCard("stale", extra: ["corners_seen": "2"])
        let impossible = try heldFixtureCard("impossible", extra: ["back_corners_seen": "5"])
        let noBack = try heldFixtureCard("lost", extra: ["back_file": ""])
        let cards = [stale, impossible, noBack, clean]
        store.state.cards = cards
        let ids = cards.map(\.cardId)
        #expect(store.activeOpportunityCards(from: ids).map(\.cardId) == ["clear"])
        for card in cards.dropLast() {
            #expect(card.hasInvalidMeasurementState)
            let summary = store.matchSummary(for: card)
            #expect(!summary.centeringVerified && summary.centeringText == nil)
            // The identity and its raw quote are still verified, even when the scan is incomplete.
            #expect(summary.rawPrice == 10)
        }
        #expect(store.matchSummary(for: clean).centeringVerified)
        func selected(_ filter: CardFilter, _ sort: CardSort = .scan) -> [String] {
            CardLogic.filterAndSort(cards: cards, search: "", batch: "", filter: filter,
                                    sort: sort, activeSet: nil).map(\.cardId)
        }
        #expect(selected(.aiGraded) == ["clear"])
        #expect(selected(.worth) == ["clear"])
        #expect(selected(.priced) == ids)
        for sort: CardSort in [.grade, .aiGrade, .centeringBest, .gradingGain] {
            #expect(selected(.all, sort).first == "clear")
        }
    }

    @Test("Healthy linked rescans stay actionable while linked verify and position conflicts protect owners and sibling rescans")
    @MainActor func linkedDisputeTypedHoldsAndHealthyControls() async throws {
        let (store, dir, suite) = try makeOfflineStore()
        defer {
            store.defaults.removePersistentDomain(forName: suite)
            try? FileManager.default.removeItem(at: dir)
        }

        // Control 1: healthy linked rescan (`action == "inspect"`, no dispute) must NOT silence owner.
        let healthyOwner = try heldFixtureCard("c_ok", extra: [
            "centering_left_right": "58/42", "centering_top_bottom": "56/44", "centering_worst": "58",
            "corner_wear": "0.14", "border_marks": "0.04",
            "worth": "12.00", "price_ungraded": "12.00", "price_psa9": "150.00",
            "judged_grade": "9", "judged_price": "150.00", "grading_gain": "113.00", "worth_grading": true,
            "ai_ev": ["expected_value": 150, "expected_net": 113, "raw_value": 12, "fee": 25, "p_profitable": 1, "p_covered": 1],
            "review_summary": ["source": "ai", "grade": 9, "recommendation": "Consider grading", "reason": "Verified",
                               "comparison": ["grade": 9, "raw": 1200, "price": 15000, "fee": 2500, "net": 12500,
                                              "gain": 11300, "break_even": 3700, "above_limit": false],
                               "interval": ["low": 9, "high": 9, "share": 1]],
            "closer_look": "Check gloss",
        ])
        let healthyRescan = try heldFixtureCard("r_ok", extra: [
            "duplicate": "rescan", "same_as": "c_ok",
            "worth": "12.00", "price_ungraded": "12.00",
        ])
        // Control 2: separate physical copy (`duplicate == "copy"`) stays unaffected by sibling rescan holds.
        let separateCopy = try heldFixtureCard("copy_ok", extra: [
            "duplicate": "copy", "same_as": "c_verify",
            "centering_left_right": "56/44", "centering_top_bottom": "54/46", "centering_worst": "56",
            "worth": "15.00", "price_ungraded": "15.00", "price_psa9": "150.00",
            "judged_grade": "9", "judged_price": "150.00", "grading_gain": "110.00", "worth_grading": true,
            "ai_ev": ["expected_value": 150, "expected_net": 110, "raw_value": 15, "fee": 25, "p_profitable": 1, "p_covered": 1],
            "review_summary": ["source": "ai", "grade": 9, "recommendation": "Consider grading", "reason": "Verified",
                               "comparison": ["grade": 9, "raw": 1500, "price": 15000, "fee": 2500, "net": 12500,
                                              "gain": 11000, "break_even": 4000, "above_limit": false],
                               "interval": ["low": 9, "high": 9, "share": 1]],
        ])

        // Linked verify on rescan r_verify with stale clean owner c_verify and stale clean sibling r_verify_sib.
        let verifyOwner = try heldFixtureCard("c_verify", extra: [
            "centering_left_right": "50/50", "centering_top_bottom": "50/50", "centering_worst": "50",
            "corner_wear": "0.10", "border_marks": "0.02",
            "worth": "250.00", "price_ungraded": "250.00", "price_psa9": "600.00",
            "judged_grade": "9", "judged_price": "600.00", "grading_gain": "325.00", "worth_grading": true,
            "ai_ev": ["expected_value": 600, "expected_net": 325, "raw_value": 250, "fee": 25, "p_profitable": 1, "p_covered": 1],
            "review_summary": ["source": "ai", "grade": 9, "recommendation": "Consider grading", "reason": "Verified",
                               "comparison": ["grade": 9, "raw": 25000, "price": 60000, "fee": 2500, "net": 57500,
                                              "gain": 32500, "break_even": 27500, "above_limit": false],
                               "interval": ["low": 9, "high": 9, "share": 1]],
            "ladder": [["grade": "9", "price": "600.00", "net": "325.00", "mark": "judged"]],
            "closer_look": "Check corner",
        ])
        let verifyRescan = try heldFixtureCard("r_verify", extra: [
            "duplicate": "rescan", "same_as": "c_verify",
            "grade_review": ["ai_paused": true, "action": "verify", "front_corners": 4, "back_corners": 4,
                             "advice": "Confirm both faces show the same card."],
        ])
        let verifySibling = try heldFixtureCard("r_verify_sib", extra: [
            "duplicate": "rescan", "same_as": "c_verify",
            "worth": "250.00", "price_ungraded": "250.00", "corner_wear": "0.10", "border_marks": "0.02",
        ])

        // Linked positionConflict via duplicate=="rescan" AND via projected positionReview.members (cleared duplicate/same_as).
        let posOwner = try heldFixtureCard("c_pos", extra: [
            "worth": "300.00", "price_ungraded": "300.00", "price_psa9": "700.00",
            "judged_grade": "9", "judged_price": "700.00", "grading_gain": "375.00", "worth_grading": true,
            "ai_ev": ["expected_value": 700, "expected_net": 375, "raw_value": 300, "fee": 25, "p_profitable": 1, "p_covered": 1],
            "review_summary": ["source": "ai", "grade": 9, "recommendation": "Consider grading", "reason": "Verified",
                               "comparison": ["grade": 9, "raw": 30000, "price": 70000, "fee": 2500, "net": 67500,
                                              "gain": 37500, "break_even": 32500, "above_limit": false],
                               "interval": ["low": 9, "high": 9, "share": 1]],
            "ladder": [["grade": "9", "price": "700.00", "net": "375.00", "mark": "judged"]],
        ])
        let posRescan = try heldFixtureCard("r_pos", extra: [
            "duplicate": "rescan", "same_as": "c_pos",
            "position_conflict": true, "rescan_blocked": "Feeder positions overlap on this pass.",
        ])
        let posSibling = try heldFixtureCard("r_pos_sib", extra: [
            "duplicate": "rescan", "same_as": "c_pos",
            "worth": "300.00", "price_ungraded": "300.00",
        ])
        let projectedOwner = try heldFixtureCard("c_proj", extra: [
            "worth": "400.00", "price_ungraded": "400.00", "price_psa9": "800.00",
            "judged_grade": "9", "judged_price": "800.00", "grading_gain": "375.00", "worth_grading": true,
            "ai_ev": ["expected_value": 800, "expected_net": 375, "raw_value": 400, "fee": 25, "p_profitable": 1, "p_covered": 1],
            "review_summary": ["source": "ai", "grade": 9, "recommendation": "Consider grading", "reason": "Verified",
                               "comparison": ["grade": 9, "raw": 40000, "price": 80000, "fee": 2500, "net": 77500,
                                              "gain": 37500, "break_even": 42500, "above_limit": false],
                               "interval": ["low": 9, "high": 9, "share": 1]],
        ])
        var projectedPeer = try heldFixtureCard("r_proj", extra: [
            "position_conflict": true, "rescan_blocked": "Check projected group positions.",
        ])
        projectedPeer.positionReview = PositionReview(
            members: ["c_proj", "r_proj"], counted: ["c_proj", "r_proj"], unassigned: []
        )
        let projectedSibling = try heldFixtureCard("r_proj_sib", extra: [
            "duplicate": "rescan", "same_as": "c_proj",
            "worth": "400.00", "price_ungraded": "400.00",
        ])

        // Healthy linked control first on its own: nothing silenced.
        store.state.cards = [healthyOwner, healthyRescan]
        store.state.totals = LibraryTotals(cards: 1, value: "12.00")
        #expect(store.libraryValue == 12)
        #expect(store.libraryValueSummary == .amount(12))
        #expect(store.worthGradingCount == 1)
        #expect(store.activeOpportunityCards(from: ["c_ok"]).map(\.cardId) == ["c_ok"])
        let healthyMatch = store.matchSummary(for: healthyOwner)
        #expect(!healthyMatch.ownershipHeld && healthyMatch.rawPrice == 12 && healthyMatch.psa9Price == 150 && healthyMatch.centeringVerified)
        let healthyTile = store.tilePresentation(for: healthyOwner)
        #expect(healthyTile.gradePill == .ai(9, lowConfidence: false) && healthyTile.price == .verified(12))
        #expect(healthyTile.status == .gradeROI(guideOnly: false))
        let healthyLadder = store.valueLadderPresentation(for: healthyOwner)
        #expect(!healthyLadder.ownershipHeld && healthyLadder.showVerifiedEstimates)
        let healthyCond = store.conditionPresentation(for: healthyOwner)
        #expect(!healthyCond.held && !healthyCond.paused && healthyCond.corners == "4/4 front · 0.14 mm max")
        #expect(healthyCond.edges == "4% max border marks" && healthyCond.centering == "58/42 · 56/44")
        let healthyComp = store.compareCardPresentation(for: healthyOwner)
        #expect(!healthyComp.ownershipHeld && healthyComp.aiEstimate == "9" && healthyComp.leftRight == "58/42" && healthyComp.rawPrice == "$12.00")
        let healthyQueueRow = store.queueRowPresentation(for: healthyOwner, queueHeld: false)
        #expect(healthyQueueRow.holdBadge == nil && healthyQueueRow.gradeBadge == .ai(9, warn: false))
        #expect(healthyQueueRow.outcomeBadge == .gain(amount: 113, grade: "9"))

        // Full deck with healthy + separate copy + linked verify + linked positionConflict + projected positionReview.members.
        store.state.cards = [
            healthyOwner, healthyRescan, separateCopy,
            verifyOwner, verifyRescan, verifySibling,
            posOwner, posRescan, posSibling,
            projectedOwner, projectedPeer, projectedSibling,
        ]
        store.state.totals = LibraryTotals(cards: 6, value: "977.00")

        // Filters & sorts protect owners and sibling rescans while preserving healthy linked & separate copy controls.
        func filtered(_ filter: CardFilter, sort: CardSort = .scan) -> [String] {
            store.selectedFilter = filter
            store.selectedSort = sort
            return store.filteredCards.map(\.cardId)
        }
        #expect(filtered(.worth) == ["c_ok", "copy_ok"])
        #expect(filtered(.top) == ["c_ok", "copy_ok"])
        #expect(filtered(.aiGraded) == ["c_ok", "copy_ok"])
        #expect(filtered(.priced) == ["c_ok", "copy_ok"])
        #expect(Array(filtered(.all, sort: .value).prefix(2)) == ["copy_ok", "c_ok"])
        #expect(Array(filtered(.all, sort: .grade).prefix(2)) == ["c_ok", "copy_ok"])
        #expect(Array(filtered(.all, sort: .gradingGain).prefix(2)) == ["c_ok", "copy_ok"])
        #expect(Array(filtered(.all, sort: .centeringBest).prefix(2)) == ["copy_ok", "c_ok"])
        #expect(filtered(.rescans, sort: .value).first == "r_ok")
        #expect(filtered(.rescans, sort: .centeringBest).first == "r_ok")
        #expect(store.closerLookCards.map(\.cardId) == ["c_ok", "c_verify"])

        // Totals, opportunity counts, match summary, tiles, ladder, review, condition, compare and queue rows.
        #expect(store.libraryValue == nil)
        #expect(store.libraryValueSummary == .unavailable(valuedCount: 2, held: true))
        #expect(store.cardsValueSummary(for: [verifyOwner], showsWholeLibrary: false) == .unavailable(valuedCount: 0, held: true))
        #expect(store.cardsValueSummary(for: [verifySibling], showsWholeLibrary: false) == .unavailable(valuedCount: 0, held: true))
        #expect(store.cardsValueSummary(for: [projectedOwner], showsWholeLibrary: false) == .unavailable(valuedCount: 0, held: true))
        #expect(store.worthGradingCount == 2)
        #expect(store.activeOpportunityCards(from: ["c_ok", "copy_ok", "c_verify", "c_pos", "c_proj"]).map(\.cardId) == ["c_ok", "copy_ok"])

        for affected in [verifyOwner, verifySibling] {
            let match = store.matchSummary(for: affected)
            #expect(match.ownershipHeld && match.rawPrice == nil && match.psa9Price == nil && match.centeringText == nil && !match.centeringVerified)
            let tile = store.tilePresentation(for: affected)
            #expect(tile.gradePill == nil && tile.price == nil && tile.status == .checkScans)
            let ladder = store.valueLadderPresentation(for: affected)
            #expect(ladder.ownershipHeld && ladder.rows.isEmpty && !ladder.showVerifiedEstimates)
            let review = store.cardReview(for: affected)
            #expect(review.recommendation == "Check both faces" && review.grade == nil && review.source == .none)
            let cond = store.conditionPresentation(for: affected)
            #expect(cond.held && cond.paused && cond.confidence == "unrated" && cond.centering == "Paused" && cond.corners == "Paused" && cond.edges == "Paused")
            let comp = store.compareCardPresentation(for: affected)
            #expect(comp.ownershipHeld && comp.ownGrade == "Paused" && comp.aiEstimate == "Paused" && comp.scanLimit.isEmpty && comp.leftRight.isEmpty && comp.cornerWear.isEmpty && comp.rawPrice == "—")
            let qRow = store.queueRowPresentation(for: affected, queueHeld: true)
            #expect(qRow.holdBadge == .checkScans && qRow.gradeBadge == nil && qRow.outcomeBadge == nil && qRow.modelAverage == nil)
        }

        for affected in [posOwner, posSibling, projectedOwner, projectedSibling] {
            #expect(store.activePositionConflictIssue(for: affected) != nil)
            #expect(store.activePositionConflictTargetID(for: affected) != nil)
            let match = store.matchSummary(for: affected)
            #expect(match.ownershipHeld && match.rawPrice == nil && match.psa9Price == nil && match.centeringText == nil)
            let tile = store.tilePresentation(for: affected)
            #expect(tile.gradePill == nil && tile.price == nil && tile.status == .checkPositions)
            let ladder = store.valueLadderPresentation(for: affected)
            #expect(ladder.ownershipHeld && ladder.rows.isEmpty && !ladder.showVerifiedEstimates)
            let review = store.cardReview(for: affected)
            #expect(review.recommendation == "Grading paused" && review.grade == nil && review.source == .none)
            let cond = store.conditionPresentation(for: affected)
            #expect(cond.held && cond.paused && cond.centering == "Paused" && cond.corners == "Paused" && cond.edges == "Paused")
            let comp = store.compareCardPresentation(for: affected)
            #expect(comp.ownershipHeld && comp.ownGrade == "Paused" && comp.aiEstimate == "Paused" && comp.rawPrice == "—")
            let qRow = store.queueRowPresentation(for: affected, queueHeld: true)
            #expect(qRow.holdBadge == .checkPositions && qRow.gradeBadge == nil && qRow.outcomeBadge == nil && qRow.modelAverage == nil)
        }

        // Queue values, PSA CSV export and #297 fee-only exception under linked verify vs linked positionConflict.
        var queuedVerify = verifyOwner
        queuedVerify.triage = "submit"
        store.state.cards = [queuedVerify, verifyRescan]
        store.state.settings.fee = 25
        store.state.submission = SubmissionTotals(cards: 1, fees: "25.00", rawValue: "250.00", gradedValue: "600.00", net: "325.00")
        #expect(store.submissionValuesHeld && store.submissionNet == nil)
        #expect(store.submissionSummary.status == .reviewRequired && store.submissionSummary.fees == nil)
        #expect(await store.exportSubmissionCSV(notify: false) == nil)

        // Genuine manual-price fee-only row with linked verify preserves #297 fee-only net (-$25) while blocking CSV export.
        let manualOwner = try heldFixtureCard("manual_linked", extra: [
            "triage": "submit", "submission_eligible": false, "price_unconfirmed": false,
            "price_product": "entered by hand", "value": "18.00", "worth": "18.00",
            "price_ungraded": "12.00", "price_psa9": "150.00",
            "judged_grade": "", "judged_price": "", "grading_gain": "", "worth_grading": false,
            "ladder": [["grade": "9", "price": "150.00", "net": "113.00", "mark": "judged"]],
        ])
        let manualVerifyPeer = try heldFixtureCard("manual_peer_verify", extra: [
            "duplicate": "rescan", "same_as": "manual_linked",
            "grade_review": ["ai_paused": true, "action": "verify"],
        ])
        store.state.cards = [manualOwner, manualVerifyPeer]
        store.state.submission = SubmissionTotals(cards: 1, fees: "25.00", rawValue: "12.00", gradedValue: "12.00", net: "-25.00")
        #expect(store.submissionValuesHeld && store.submissionNet == -25)
        #expect(store.submissionSummary.status == .heldFeesOnly(-25) && store.submissionSummary.fees == 25)
        #expect(store.submissionSummary.rawValue == nil && store.submissionSummary.gradedValue == nil)
        #expect(await store.exportSubmissionCSV(notify: false) == nil)
        // Genuine manual valuation is retained on tiles, ladder, match summary, compare and subset total.
        #expect(store.tilePresentation(for: manualOwner).price == .manualOnly(18))
        #expect(store.cardsValueSummary(for: [manualOwner], showsWholeLibrary: false) == .amount(18))
        let manualLadder = store.valueLadderPresentation(for: manualOwner)
        #expect(manualLadder.ownershipHeld && manualLadder.manualOnly && manualLadder.manualOwnerValue == 18 && manualLadder.rows.count == 1 && manualLadder.rows[0].net.isEmpty)
        let manualMatch = store.matchSummary(for: manualOwner)
        #expect(manualMatch.ownershipHeld && manualMatch.manualOnly && manualMatch.rawPrice == 12 && manualMatch.psa9Price == 150 && manualMatch.centeringText == nil)
        let manualComp = store.compareCardPresentation(for: manualOwner)
        #expect(manualComp.rawPrice == "$12.00 (manual)" && manualComp.psa9Price == "$150.00 (manual)")

        // Linked positionConflict on the same manual fee-only row blocks even fee-only totals.
        let manualPosPeer = try heldFixtureCard("manual_peer_pos", extra: [
            "duplicate": "rescan", "same_as": "manual_linked", "position_conflict": true,
        ])
        store.state.cards = [manualOwner, manualPosPeer]
        #expect(store.submissionValuesHeld && store.submissionNet == nil)
        #expect(store.submissionSummary.status == .reviewRequired && store.submissionSummary.fees == nil)
    }

    @Test("Verified submitted and returned PSA results stay intact in Card.review and AppStore.cardReview while conflicts and holds still override")
    @MainActor func verifiedPSARecordReviewPreservation() throws {
        let (store, dir, suite) = try makeOfflineStore()
        defer {
            store.defaults.removePersistentDomain(forName: suite)
            try? FileManager.default.removeItem(at: dir)
        }

        // Verified returned PSA 9 card (triage != submit, so hasSubmissionQuote == false) must NOT be clobbered.
        let returnedClean = try heldFixtureCard("ret_clean", extra: [
            "grading_status": "returned", "grading_conflict": "",
            "specimen_id": "spec-ret-1", "capture_id": "cap-ret-1",
            "triage": "", "worth_grading": false, "long_shot": false,
            "review_summary": [
                "source": "ai", "grade": 9,
                "recommendation": "PSA 9",
                "reason": "Certificate 12345678, checked on 2026-12-20.",
                "comparison": ["grade": 9, "raw": 1000, "price": 15000, "fee": 2500, "net": 12500,
                               "gain": 11500, "break_even": 3500, "above_limit": false],
                "interval": ["low": 9, "high": 9, "share": 1],
            ],
        ])
        // Verified returned card that is now slabbed (isProtected) and unpriced still preserves PSA 9 & certificate.
        let returnedProtected = try heldFixtureCard("ret_slab", extra: [
            "grading_status": "returned", "grading_conflict": "",
            "specimen_id": "spec-ret-2", "capture_id": "cap-ret-2",
            "protection": "slab", "own_grade": "", "price_ungraded": "", "price_psa9": "", "price_psa10": "",
            "review_summary": [
                "source": "none",
                "recommendation": "PSA 8.5",
                "reason": "Certificate 98765432, checked on 2026-12-18.",
            ],
        ])
        // Verified submitted ("At PSA") card preserves At PSA and sent date with comparison stripped.
        let submittedClean = try heldFixtureCard("sub_clean", extra: [
            "grading_status": "submitted", "grading_conflict": "",
            "specimen_id": "spec-sub-1", "capture_id": "cap-sub-1",
            "triage": "", "worth_grading": false, "long_shot": false,
            "review_summary": [
                "source": "ai", "grade": 9,
                "recommendation": "At PSA",
                "reason": "Sent on 2026-12-10. Record the returned grade in Card history.",
                "comparison": ["grade": 9, "raw": 1000, "price": 15000, "fee": 2500, "net": 12500,
                               "gain": 11500, "break_even": 3500, "above_limit": false],
            ],
        ])

        store.state.cards = [returnedClean, returnedProtected, submittedClean]

        for summary in [returnedClean.review(sharedIssue: nil), store.cardReview(for: returnedClean)] {
            #expect(summary.recommendation == "PSA 9")
            #expect(summary.reason == "Certificate 12345678, checked on 2026-12-20.")
            #expect(summary.comparison == nil && summary.source == .ai && summary.grade == 9)
        }
        #expect(returnedClean.personalGradeScenario == nil)

        for summary in [returnedProtected.review(sharedIssue: nil), store.cardReview(for: returnedProtected)] {
            #expect(summary.recommendation == "PSA 8.5")
            #expect(summary.reason == "Certificate 98765432, checked on 2026-12-18.")
            #expect(summary.comparison == nil && summary.source == .none && summary.grade == nil && summary.interval == nil)
        }

        for summary in [submittedClean.review(sharedIssue: nil), store.cardReview(for: submittedClean)] {
            #expect(summary.recommendation == "At PSA")
            #expect(summary.reason == "Sent on 2026-12-10. Record the returned grade in Card history.")
            #expect(summary.comparison == nil && summary.source == .ai && summary.grade == 9)
        }

        // Unverified / forged PSA summaries are rejected and never trusted.
        let forgedZeroCert = try heldFixtureCard("forged_cert", extra: [
            "grading_status": "returned", "grading_conflict": "",
            "specimen_id": "spec-f1", "capture_id": "cap-f1",
            "review_summary": ["source": "ai", "grade": 9, "recommendation": "PSA 9", "reason": "Certificate 0000000."],
        ])
        let forgedDate = try heldFixtureCard("forged_date", extra: [
            "grading_status": "submitted", "grading_conflict": "",
            "specimen_id": "spec-f2", "capture_id": "cap-f2",
            "review_summary": ["source": "ai", "grade": 9, "recommendation": "At PSA",
                               "reason": "Sent on 2026-02-30. Record the returned grade in Card history."],
        ])
        #expect(forgedZeroCert.review(sharedIssue: nil).recommendation != "PSA 9")
        #expect(forgedDate.review(sharedIssue: nil).recommendation != "At PSA")

        // Direct or linked holds ALWAYS override a verified PSA return/submission.
        #expect(returnedClean.review(sharedIssue: "ret_clean front · other back · Restore separate images.").recommendation == "Check both faces")
        let linkedVerify = try heldFixtureCard("ret_peer_v", extra: [
            "duplicate": "rescan", "same_as": "ret_clean",
            "grade_review": ["ai_paused": true, "action": "verify"],
        ])
        store.state.cards = [returnedClean, linkedVerify]
        let verifyOverride = store.cardReview(for: returnedClean)
        #expect(verifyOverride.recommendation == "Check both faces" && verifyOverride.grade == nil && verifyOverride.source == .none)

        let linkedPos = try heldFixtureCard("ret_peer_p", extra: [
            "duplicate": "rescan", "same_as": "ret_clean",
            "position_conflict": true, "rescan_blocked": "Feeder positions conflict.",
        ])
        store.state.cards = [returnedClean, linkedPos]
        let posOverride = store.cardReview(for: returnedClean)
        #expect(posOverride.recommendation == "Grading paused" && posOverride.grade == nil && posOverride.source == .none)

        let linkedConflict = try heldFixtureCard("ret_peer_g", extra: [
            "duplicate": "rescan", "same_as": "ret_clean",
            "grading_status": "conflict", "grading_conflict": "Return mismatch on linked scan.",
        ])
        store.state.cards = [returnedClean, linkedConflict]
        let conflictOverride = store.cardReview(for: returnedClean)
        #expect(conflictOverride.recommendation == "Check PSA history" && conflictOverride.grade == nil && conflictOverride.source == .none)
    }

    @Test("Storage copy comparison, comparableLeaders, sets aggregates, ConditionOverview, CompareCardsSheet and Inbox evidenceLabel enforce holds while preserving controls")
    @MainActor func storageSetsConditionCompareAndEvidenceControls() throws {
        let (store, dir, suite) = try makeOfflineStore()
        defer {
            store.defaults.removePersistentDomain(forName: suite)
            try? FileManager.default.removeItem(at: dir)
        }

        let copyA = try heldFixtureCard("copyA", extra: [
            "year": "1989", "brand": "UD", "card_number": "1",
            "scan_grade": "9", "corner_wear": "0.12", "border_marks": "0.04",
            "worth": "15.00", "price_ungraded": "15.00",
            "grade_review": ["ai_paused": false, "action": "inspect", "level": "high", "dpi": 600,
                             "front_corners": 4, "back_corners": 4, "ceiling": 9, "edge_status": "clear",
                             "prediction": 9, "limiter": "Limited to 9 by minor wear."],
        ])
        let copyB = try heldFixtureCard("copyB", extra: [
            "year": "1989", "brand": "UD", "card_number": "1", "duplicate": "copy", "same_as": "copyA",
            "scan_grade": "7", "corner_wear": "0.35", "border_marks": "0.08",
            "worth": "10.00", "price_ungraded": "10.00",
            "grade_review": ["ai_paused": false, "action": "inspect", "level": "high", "dpi": 600,
                             "front_corners": 4, "back_corners": 4, "ceiling": 7, "edge_status": "clear",
                             "prediction": 7, "limiter": "Limited to 7 by corner wear."],
        ])
        let copies = PhysicalCopies(cardIDs: ["copyA", "copyB"], leaders: ["copyA"], measured: 2, limit: 9)

        // Clean baseline for comparableLeaders and copyComparisonPresentation.
        store.state.cards = [copyA, copyB]
        #expect(store.comparableLeaders(copies) == ["copyA"])
        let cleanComp = store.copyComparisonPresentation(for: copies, currentCard: copyA)
        #expect(cleanComp.leaders == ["copyA"] && cleanComp.limit == 9 && cleanComp.measuredCount == 2)
        #expect(cleanComp.entries.first(where: { $0.id == "copyA" })?.ceiling == 9)
        #expect(cleanComp.entries.first(where: { $0.id == "copyB" })?.ceiling == 7)

        // Linked verify, linked positionConflict, linked gradingConflict and changed ceiling invalidate comparableLeaders & copyComparisonPresentation.
        let verifyPeerA = try heldFixtureCard("peerA_v", extra: [
            "duplicate": "rescan", "same_as": "copyA",
            "grade_review": ["ai_paused": true, "action": "verify"],
        ])
        store.state.cards = [copyA, copyB, verifyPeerA]
        #expect(store.comparableLeaders(copies).isEmpty)
        let heldComp = store.copyComparisonPresentation(for: copies, currentCard: copyB)
        #expect(heldComp.leaders.isEmpty && heldComp.limit == nil && heldComp.measuredCount == 1)
        #expect(heldComp.entries.first(where: { $0.id == "copyA" })?.ceiling == nil)
        #expect(heldComp.entries.first(where: { $0.id == "copyA" })?.subtitle.contains("Limited to 9") == false)

        var loweredA = copyA
        loweredA.scanGrade = "7"
        loweredA.gradeReview = try JSONDecoder().decode(GradeReview.self, from: Data(#"""
            {"ai_paused":false,"action":"inspect","level":"high","dpi":600,"front_corners":4,"back_corners":4,"ceiling":7,"edge_status":"clear"}
        """#.utf8))
        store.state.cards = [loweredA, copyB]
        #expect(store.comparableLeaders(copies).isEmpty)

        // SetsView aggregates & value sorting: withhold held guide set value, preserve clean & manual-valued sets.
        let heldSetCard = try heldFixtureCard("set_held", extra: [
            "year": "1981", "brand": "FLEER", "card_number": "10",
            "card_code": "1981-FLEER-10-GRIFFEY", "price_product": "price guide: KEN GRIFFEY JR #10",
            "worth": "250.00", "price_ungraded": "250.00",
        ])
        let heldSetPeer = try heldFixtureCard("set_held_peer", extra: [
            "duplicate": "rescan", "same_as": "set_held",
            "grade_review": ["ai_paused": true, "action": "verify"],
        ])
        let manualSetCard = try heldFixtureCard("set_manual", extra: [
            "year": "1982", "brand": "TOPPS", "card_number": "20",
            "value": "18.00", "worth": "18.00", "price_ungraded": "18.00",
            "price_product": "entered by hand", "position_conflict": true,
        ])
        let mismatched = try heldFixtureCard("set_clean", extra: [
            "year": "1983", "brand": "DONRUSS", "card_number": "30",
            "worth": "15.00", "price_ungraded": "15.00",
        ])
        let cleanSetCard = try heldFixtureCard("set_clean", extra: [
            "year": "1983", "brand": "DONRUSS", "card_number": "30",
            "card_code": "1983-DONRUSS-30-GRIFFEY", "price_product": "price guide: KEN GRIFFEY JR #30",
            "worth": "15.00", "price_ungraded": "15.00",
        ])
        let heldSet = SetInventory(year: "1981", brand: "FLEER", cardsCount: 100, have: 1, copies: 1, value: 250.0, doubles: [:], unknown: [], missing: [])
        let manualSet = SetInventory(year: "1982", brand: "TOPPS", cardsCount: 100, have: 1, copies: 1, value: 18.0, doubles: [:], unknown: [], missing: [])
        let cleanSet = SetInventory(year: "1983", brand: "DONRUSS", cardsCount: 100, have: 1, copies: 1, value: 15.0, doubles: [:], unknown: [], missing: [])
        #expect(!heldSetCard.hasUnconfirmedPrice)
        #expect(!cleanSetCard.hasUnconfirmedPrice)
        #expect(mismatched.hasUnconfirmedPrice)
        store.state.cards = [mismatched]
        #expect(store.setValueSummary(for: cleanSet) == .unavailable(valuedCount: 0, held: true))
        store.state.cards = [heldSetCard, heldSetPeer, manualSetCard, cleanSetCard]
        store.state.sets = [heldSet, manualSet, cleanSet]

        #expect(store.setValueSummary(for: heldSet) == .unavailable(valuedCount: 0, held: true))
        #expect(store.setValueSummary(for: manualSet) == .amount(18))
        #expect(store.setValueSummary(for: cleanSet) == .amount(15))
        #expect(store.setsValueSummary == .unavailable(valuedCount: 0, held: true))
        #expect(store.browsedSets(order: .value).map(\.year) == ["1982", "1983", "1981"])

        store.state.sets = [manualSet, cleanSet]
        #expect(store.setsValueSummary == .amount(33))
        var staleSet = cleanSet
        staleSet.value = 250
        #expect(store.setValueSummary(for: staleSet) == .unavailable(valuedCount: 1, held: true))
        store.state.cards = [manualSetCard]
        #expect(store.setValueSummary(for: cleanSet) == .unavailable(valuedCount: 0, held: true))

        // A narrowed or stale selection may contain a link that hasn't arrived in the main list.
        store.state.cards = [heldSetCard]
        #expect(store.cardsValueSummary(for: [heldSetCard], showsWholeLibrary: false) == .amount(250))
        let repeatScan = try heldFixtureCard("repeat", extra: ["duplicate": "rescan", "same_as": "set_held"])
        let separate = try heldFixtureCard("separate", extra: ["duplicate": "copy", "same_as": "set_held"])
        #expect(store.cardsValueSummary(for: [heldSetCard, repeatScan, separate], showsWholeLibrary: false) == .amount(260))
        #expect(store.cardsValueSummary(for: [heldSetCard, heldSetCard], showsWholeLibrary: false)
                == .unavailable(valuedCount: 1, held: true))
        #expect(store.cardsValueSummary(for: [heldSetCard, heldSetPeer], showsWholeLibrary: false)
                == .unavailable(valuedCount: 0, held: true))
        let outsideScan = try heldFixtureCard("outside", extra: ["duplicate": "rescan", "same_as": "set_held"])
        store.state.cards = [heldSetPeer]
        #expect(store.isOwnershipOrPairHeld(for: outsideScan))
        #expect(store.cardsValueSummary(for: [outsideScan], showsWholeLibrary: false)
                == .unavailable(valuedCount: 0, held: true))

        // ConditionOverview, CompareCardsSheet & InboxView.evidenceLabel: preserve clean incomplete AI-paused scan, withhold invalid/held scans.
        let partial = try heldFixtureCard("partial_ok", extra: [
            "corners_seen": "2", "back_corners_seen": "2", "corner_wear": "0.45", "border_marks": "0.12",
            "scan_grade": "6", "condition_grade": "6", "backing_sites": "front bottom-left|back top-right",
            "grade_review": [
                "ai_paused": true, "action": "rescan", "level": "low", "dpi": 600,
                "ceiling": 6, "evidence_limit": 6, "front_corners": 2, "back_corners": 2,
                "edge_status": "clear", "conflict": false, "advice": "Rescan to capture the missing corners.",
            ],
        ])
        let measHeld = try heldFixtureCard("meas_held", extra: [
            "corner_wear": "0.12", "border_marks": "0.04", "measurement_hold": "recheck",
            "grade_review": ["ai_paused": false, "action": "inspect", "level": "high", "dpi": 600,
                             "front_corners": 4, "back_corners": 4, "ceiling": 9, "edge_status": "clear",
                             "limiter": "Limited to 9 by minor wear.", "advice": "Stale advice."],
        ])
        let psaConflict = try heldFixtureCard("psa_conf", extra: [
            "grading_status": "conflict", "grading_conflict": "Check original submission.",
            "corner_wear": "0.12", "border_marks": "0.04",
            "worth": "10.00", "price_ungraded": "10.00",
        ])
        let posCopy = try heldFixtureCard("pos_copy", extra: [
            "same_as": "copyA", "position_conflict": true, "rescan_blocked": "Feeder positions overlap.",
            "grade_review": ["ai_paused": false, "action": "inspect", "front_corners": 4, "back_corners": 4, "advice": "Stale advice."],
        ])
        store.state.cards = [partial, measHeld, psaConflict, posCopy, heldSetCard, heldSetPeer, cleanSetCard]

        let partialCond = store.conditionPresentation(for: partial)
        #expect(!partialCond.held && partialCond.paused && partialCond.confidence == "unrated")
        #expect(partialCond.centering == "Paused" && partialCond.corners == "2/4 front · 0.45 mm max" && partialCond.edges == "12% max border marks")

        let measCond = store.conditionPresentation(for: measHeld)
        #expect(measCond.paused && measCond.centering == "Paused" && measCond.corners == "Paused" && measCond.edges == "Paused")
        #expect(!measCond.reason.contains("Limited to 9"))
        let measComp = store.compareCardPresentation(for: measHeld)
        #expect(measComp.aiEstimate == "Paused" && measComp.leftRight.isEmpty && measComp.cornerWear.isEmpty)

        let conflictComp = store.compareCardPresentation(for: psaConflict)
        #expect(conflictComp.ownGrade == "Check history" && conflictComp.aiEstimate == "Paused" && conflictComp.cornerWear.isEmpty && conflictComp.rawPrice == "$10.00")

        let receiptJSON = #"""
        {"id":"load-1","batch":"box01","scanned_at":"2026-12-20T12:00:00","value":"265.00",
         "card_ids":["partial_ok","meas_held","psa_conf","pos_copy","set_held","set_clean"],
         "captured":6,"added":6,"removed":0,"linked":0,"matches":0,"identified":6,"measured":6,"graded":4,"priced":2,"aside":0,
         "waiting":{},
         "coverage":{"incomplete":["partial_ok"],"unknown":[],"unverified":[],"inspect":["meas_held","set_held"],"rescan":["partial_ok"],"copies":["pos_copy"],"protected":[],"artifacts":[],
                     "backing":{"partial_ok":2,"meas_held":8,"set_held":8,"pos_copy":8,"set_clean":8},"reviewed":0}}
        """#
        let receipt = try JSONDecoder().decode(ImportReceipt.self, from: Data(receiptJSON.utf8))
        let partialLabel = store.evidenceLabel(for: partial, in: receipt, group: .rescan)
        #expect(partialLabel.contains("Front 2/4") && partialLabel.contains("Back 2/4") && partialLabel.contains("2/8 supported"))
        #expect(partialLabel.contains("Rescan to capture the missing corners."))

        let cleanLabel = store.evidenceLabel(for: cleanSetCard, in: receipt, group: .inspect)
        #expect(cleanLabel.contains("Front 4/4") && cleanLabel.contains("Back 4/4") && cleanLabel.contains("8/8 supported"))

        for heldCard in [measHeld, psaConflict, heldSetCard, posCopy] {
            let label = store.evidenceLabel(for: heldCard, in: receipt, group: heldCard.cardId == "pos_copy" ? .copies : .inspect)
            #expect(!label.contains("Front 4/4") && !label.contains("Back 4/4") && !label.contains("8/8 supported"))
            #expect(!label.contains("Stale advice") && !label.contains("Compare with copyA"))
        }

        // Import receipt value label withholds raw server aggregate when a receipt card carries a withheld guide value.
        #expect(store.importValueLabel(for: receipt) == "Unavailable")
        let cleanReceiptJSON = receiptJSON
            .replacingOccurrences(of: #""card_ids":["partial_ok","meas_held","psa_conf","pos_copy","set_held","set_clean"]"#,
                                  with: #""card_ids":["set_clean"]"#)
            .replacingOccurrences(of: #""value":"265.00""#, with: #""value":"15.00""#)
            .replacingOccurrences(of: #""priced":2"#, with: #""priced":1"#)
            .replacingOccurrences(of: #""captured":6,"added":6"#, with: #""captured":1,"added":1"#)
        let cleanReceipt = try JSONDecoder().decode(ImportReceipt.self, from: Data(cleanReceiptJSON.utf8))
        #expect(store.importValueLabel(for: cleanReceipt) == "$15.00")
        let staleJSON = cleanReceiptJSON.replacingOccurrences(of: #""value":"15.00""#, with: #""value":"250.00""#)
        let staleReceipt = try JSONDecoder().decode(ImportReceipt.self, from: Data(staleJSON.utf8))
        #expect(store.importValueLabel(for: staleReceipt) == "Unavailable")
        store.state.cards = []
        #expect(store.importValueLabel(for: cleanReceipt) == "Unavailable")
        store.state.cards = [mismatched]
        #expect(store.importValueLabel(for: cleanReceipt) == "Unavailable")
    }

    @Test("Partial library totals withhold nil, invalid and unpriced position conflicts while keeping clean partial controls")
    @MainActor func partialLibraryTotalsWithholdNilPositionReviewConflicts() throws {
        let (store, dir, suite) = try makeOfflineStore()
        defer {
            store.defaults.removePersistentDomain(forName: suite)
            try? FileManager.default.removeItem(at: dir)
        }

        let clean = try heldFixtureCard("clean_partial", extra: [
            "worth": "10.00", "price_ungraded": "10.00",
        ])
        let healthyRescan = try heldFixtureCard("healthy_partial_rescan", extra: [
            "duplicate": "rescan", "same_as": "clean_partial",
            "worth": "10.00", "price_ungraded": "10.00",
        ])

        // Clean partial server totals remain authoritative when no holds exist.
        store.state.cards = [clean]
        store.state.totals = LibraryTotals(cards: 5, value: "500.00")
        #expect(store.libraryValueSummary == .amount(500))

        store.state.cards = [clean, healthyRescan]
        #expect(store.libraryValueSummary == .amount(500))

        // True server payload for UNKNOWN / OWNER_REVIEW omits position_review -> card.positionReview == nil.
        let omittedPlanRescan = try heldFixtureCard("r_unknown_omitted", extra: [
            "duplicate": "rescan", "same_as": "missing_owner",
            "position_conflict": true,
            "worth": "490.00", "price_ungraded": "490.00",
            "price_product": "price guide: KEN GRIFFEY JR #1",
        ])
        #expect(omittedPlanRescan.positionReview == nil)
        store.state.cards = [clean, omittedPlanRescan]
        #expect(store.libraryValueSummary == .unavailable(valuedCount: 1, held: true))
        #expect(store.libraryValue == nil)

        // Malformed null position_review (decoded as .invalid) also withholds partial totals.
        let nullPlanRescan = try heldFixtureCard("r_unknown_null", extra: [
            "duplicate": "rescan", "same_as": "missing_owner",
            "position_conflict": true, "position_review": NSNull(),
            "worth": "490.00", "price_ungraded": "490.00",
            "price_product": "price guide: KEN GRIFFEY JR #1",
        ])
        #expect(nullPlanRescan.positionReview?.complete == false)
        store.state.cards = [clean, nullPlanRescan]
        #expect(store.libraryValueSummary == .unavailable(valuedCount: 1, held: true))

        // Unpriced nil-positionReview conflict rescan whose owner is missing from the partial snapshot
        // must also withhold the partial total rather than trusting the unverified $500 figure.
        let unpricedNilPlanRescan = try heldFixtureCard("r_unknown_unpriced", extra: [
            "duplicate": "rescan", "same_as": "missing_owner",
            "position_conflict": true,
            "value": "", "worth": "", "price_ungraded": "", "price_psa9": "", "price_psa10": "",
            "price_product": "", "price_unconfirmed": false,
            "submission_eligible": false, "judged_grade": "", "judged_price": "",
            "grading_gain": "", "worth_grading": false, "long_grade": "", "long_price": "",
            "long_gain": "", "long_shot": false, "ai_ev": NSNull(), "review_summary": NSNull(),
        ])
        #expect(unpricedNilPlanRescan.positionReview == nil)
        store.state.cards = [clean, unpricedNilPlanRescan]
        #expect(store.libraryValueSummary == .unavailable(valuedCount: 1, held: true))

        // A non-position held rescan (verify / shared_image) whose owner is absent from a partial snapshot
        // must likewise withhold the partial library total.
        let missingOwnerVerifyRescan = try heldFixtureCard("r_missing_verify", extra: [
            "duplicate": "rescan", "same_as": "missing_owner",
            "grade_review": ["ai_paused": true, "action": "verify"],
            "value": "", "worth": "", "price_ungraded": "", "price_psa9": "", "price_psa10": "",
            "price_product": "", "submission_eligible": false,
        ])
        store.state.cards = [clean, missingOwnerVerifyRescan]
        #expect(store.libraryValueSummary == .unavailable(valuedCount: 1, held: true))

        // Complete snapshot control: a counted manual-valued card with position_conflict and nil position_review
        // still preserves its verified manual total.
        let manualComplete = try heldFixtureCard("manual_complete", extra: [
            "position_conflict": true,
            "value": "", "worth": "12.00", "price_ungraded": "12.00",
            "price_product": "entered by hand",
        ])
        #expect(manualComplete.positionReview == nil)
        store.state.cards = [manualComplete]
        store.state.totals = LibraryTotals(cards: 1, value: "12.00")
        #expect(store.libraryValueSummary == .amount(12))
    }

    @Test("Completed mixed-dispute loads preserve counted manual totals only while PositionReview authority and receipt counts are intact")
    @MainActor func mixedDisputeImportLoadsPreserveAuthoritativeManualTotals() throws {
        let (store, dir, suite) = try makeOfflineStore()
        defer {
            store.defaults.removePersistentDomain(forName: suite)
            try? FileManager.default.removeItem(at: dir)
        }

        func decodeLoad(_ json: String) throws -> ImportReceipt {
            try JSONDecoder().decode(ImportReceipt.self, from: Data(json.utf8))
        }

        let completedPlan = PositionReview(
            members: ["A1", "A2", "U1"], counted: ["A1", "A2"], unassigned: ["U1"]
        )
        var a1 = try heldFixtureCard("A1", extra: [
            "position_conflict": true,
            "value": "18.00", "worth": "18.00", "price_ungraded": "18.00",
            "price_product": "entered by hand",
        ])
        a1.positionReview = completedPlan
        var a2 = try heldFixtureCard("A2", extra: [
            "duplicate": "copy", "same_as": "A1", "position_conflict": true,
            "value": "12.00", "worth": "12.00", "price_ungraded": "12.00",
            "price_product": "entered by hand",
        ])
        a2.positionReview = completedPlan
        var u1 = try heldFixtureCard("U1", extra: [
            "second_look": "review", "position_conflict": true,
            "value": "", "worth": "250.00", "price_ungraded": "250.00",
            "price_product": "price guide: KEN GRIFFEY JR #1",
        ])
        u1.positionReview = completedPlan

        store.state.cards = [a1, a2, u1]
        store.state.totals = LibraryTotals(cards: 2, value: "30.00")
        let mixedSet = SetInventory(
            year: "1989", brand: "UD", cardsCount: 100, have: 1, copies: 2, value: 30.0,
            doubles: ["1": 2], unknown: [], missing: []
        )
        let mixedLoad = try decodeLoad(#"""
        {"id":"load-mix","batch":"box01","scanned_at":"2026-12-20T12:00:00","value":"30.00",
         "card_ids":["A1","A2","U1"],"captured":3,"added":2,"removed":0,"linked":0,"matches":1,
         "identified":2,"measured":0,"graded":0,"priced":2,"aside":0,"waiting":{},
         "coverage":{"incomplete":[],"unknown":[],"unverified":[],"inspect":[],"rescan":[],"copies":[],
                     "protected":[],"artifacts":[],"backing":{},"reviewed":0}}
        """#)

        // Intact completed PositionReview preserves genuine manual totals across library, set and import receipt.
        #expect(store.libraryValueSummary == .amount(30))
        #expect(store.setValueSummary(for: mixedSet) == .amount(30))
        #expect(store.importValueLabel(for: mixedLoad) == "$30.00")

        // Mixed load with an additional clean card and cross-load subset (A2 in state.cards from an earlier load).
        let cleanExtra = try heldFixtureCard("C_CLEAN", extra: [
            "worth": "15.00", "price_ungraded": "15.00",
        ])
        store.state.cards = [cleanExtra, a1, a2, u1]
        let combinedLoad = try decodeLoad(#"""
        {"id":"load-comb","batch":"box01","scanned_at":"2026-12-20T12:00:00","value":"45.00",
         "card_ids":["C_CLEAN","A1","A2","U1"],"captured":4,"added":3,"removed":0,"linked":0,"matches":1,
         "identified":3,"measured":0,"graded":0,"priced":3,"aside":0,"waiting":{}}
        """#)
        #expect(store.importValueLabel(for: combinedLoad) == "$45.00")

        let crossLoad = try decodeLoad(#"""
        {"id":"load-cross","batch":"box01","scanned_at":"2026-12-20T12:00:00","value":"18.00",
         "card_ids":["A1","U1"],"captured":2,"added":1,"removed":0,"linked":0,"matches":1,
         "identified":1,"measured":0,"graded":0,"priced":1,"aside":0,"waiting":{}}
        """#)
        #expect(store.importValueLabel(for: crossLoad) == "$18.00")

        // Negative control: if a counted copy carries a held guide quote, all three aggregates withhold.
        var heldA1 = a1
        heldA1.value = ""
        heldA1.priceProduct = "price guide: KEN GRIFFEY JR #1"
        store.state.cards = [heldA1, a2, u1]
        #expect(store.importValueLabel(for: mixedLoad) == "Unavailable")
        #expect(store.setValueSummary(for: mixedSet) == .unavailable(valuedCount: 1, held: true))
        #expect(store.libraryValueSummary == .unavailable(valuedCount: 1, held: true))

        // Broken authority: nil positionReview on U1 (UNKNOWN / OWNER_REVIEW) must withhold.
        var nilPlanU1 = u1
        nilPlanU1.positionReview = nil
        store.state.cards = [a1, a2, nilPlanU1]
        #expect(store.importValueLabel(for: mixedLoad) == "Unavailable")
        #expect(store.setValueSummary(for: mixedSet) == .unavailable(valuedCount: 2, held: true))
        #expect(store.libraryValueSummary == .unavailable(valuedCount: 2, held: true))

        // Broken authority: incomplete / invalid positionReview on U1 must withhold.
        var incompleteU1 = u1
        incompleteU1.positionReview = PositionReview(members: ["A1", "U1"], counted: ["A1"], unassigned: ["U1"])
        store.state.cards = [a1, a2, incompleteU1]
        #expect(store.importValueLabel(for: mixedLoad) == "Unavailable")
        #expect(store.setValueSummary(for: mixedSet) == .unavailable(valuedCount: 2, held: true))
        #expect(store.libraryValueSummary == .unavailable(valuedCount: 2, held: true))

        // Broken authority: peer A2 missing from state.cards or disagreeing on positionReview must withhold.
        store.state.cards = [a1, u1]
        #expect(store.importValueLabel(for: crossLoad) == "Unavailable")
        var disagreeA2 = a2
        disagreeA2.positionReview = nil
        store.state.cards = [a1, disagreeA2, u1]
        #expect(store.importValueLabel(for: mixedLoad) == "Unavailable")
        #expect(store.setValueSummary(for: mixedSet) == .unavailable(valuedCount: 2, held: true))
        #expect(store.libraryValueSummary == .unavailable(valuedCount: 2, held: true))

        // Broken authority: overlapping positionReview on another unpriced row in another set must still withhold.
        var overlapping = try heldFixtureCard("X_OVERLAP", extra: [
            "year": "1985", "brand": "TOPPS", "card_number": "99", "position_conflict": true,
            "value": "", "worth": "", "price_ungraded": "", "price_psa9": "", "price_psa10": "",
            "price_product": "", "price_unconfirmed": false, "submission_eligible": false,
        ])
        overlapping.positionReview = PositionReview(members: ["A1", "X_OVERLAP"], counted: ["A1", "X_OVERLAP"], unassigned: [])
        store.state.cards = [a1, a2, u1, overlapping]
        #expect(store.importValueLabel(for: mixedLoad) == "Unavailable")
        #expect(store.setValueSummary(for: mixedSet) == .unavailable(valuedCount: 2, held: true))
        #expect(store.libraryValueSummary == .unavailable(valuedCount: 2, held: true))

        // Broken authority: U1 missing second_look="review" or still carrying duplicate="rescan" contradicts
        // copy_positions.Inventory / load_history.py and must withhold.
        var unheldSecondLookU1 = u1
        unheldSecondLookU1.secondLook = ""
        store.state.cards = [a1, a2, unheldSecondLookU1]
        #expect(store.importValueLabel(for: mixedLoad) == "Unavailable")
        #expect(store.setValueSummary(for: mixedSet) == .unavailable(valuedCount: 2, held: true))
        #expect(store.libraryValueSummary == .unavailable(valuedCount: 2, held: true))

        var unprojectedRescanU1 = u1
        unprojectedRescanU1.duplicate = "rescan"
        unprojectedRescanU1.sameAs = "A1"
        store.state.cards = [a1, a2, unprojectedRescanU1]
        #expect(store.importValueLabel(for: mixedLoad) == "Unavailable")

        // False totals: inflated load.value, wrong load.added, or inconsistent load.priced must withhold.
        store.state.cards = [a1, a2, u1]
        for badLoadJSON in [
            #"""
            {"id":"load-inflated","batch":"box01","scanned_at":"2026-12-20T12:00:00","value":"280.00",
             "card_ids":["A1","A2","U1"],"captured":3,"added":2,"removed":0,"linked":0,"matches":1,
             "identified":2,"measured":0,"graded":0,"priced":2,"aside":0,"waiting":{}}
            """#,
            #"""
            {"id":"load-added","batch":"box01","scanned_at":"2026-12-20T12:00:00","value":"30.00",
             "card_ids":["A1","A2","U1"],"captured":3,"added":3,"removed":0,"linked":0,"matches":0,
             "identified":2,"measured":0,"graded":0,"priced":2,"aside":0,"waiting":{}}
            """#,
            #"""
            {"id":"load-zero-priced","batch":"box01","scanned_at":"2026-12-20T12:00:00","value":"30.00",
             "card_ids":["A1","A2","U1"],"captured":3,"added":2,"removed":0,"linked":0,"matches":1,
             "identified":2,"measured":0,"graded":0,"priced":0,"aside":0,"waiting":{}}
            """#,
            #"""
            {"id":"load-over-priced","batch":"box01","scanned_at":"2026-12-20T12:00:00","value":"30.00",
             "card_ids":["A1","A2","U1"],"captured":3,"added":2,"removed":0,"linked":0,"matches":1,
             "identified":2,"measured":0,"graded":0,"priced":3,"aside":0,"waiting":{}}
            """#,
        ] {
            let badLoad = try decodeLoad(badLoadJSON)
            #expect(store.importValueLabel(for: badLoad) == "Unavailable")
        }

        // Prior hold preservation: an ordinary held linked rescan outside any completed PositionReview
        // still withholds the import receipt value label.
        let manualOwner = try heldFixtureCard("M1", extra: [
            "value": "18.00", "worth": "18.00", "price_ungraded": "18.00",
            "price_product": "entered by hand",
        ])
        let verifyRescan = try heldFixtureCard("M1_R", extra: [
            "duplicate": "rescan", "same_as": "M1",
            "grade_review": ["ai_paused": true, "action": "verify"],
            "worth": "250.00", "price_ungraded": "250.00",
            "price_product": "price guide: KEN GRIFFEY JR #1",
        ])
        store.state.cards = [manualOwner, verifyRescan]
        let linkedLoad = try decodeLoad(#"""
        {"id":"load-link","batch":"box01","scanned_at":"2026-12-20T12:00:00","value":"18.00",
         "card_ids":["M1","M1_R"],"captured":2,"added":1,"removed":0,"linked":1,"matches":0,
         "identified":1,"measured":0,"graded":0,"priced":1,"aside":0,"waiting":{}}
        """#)
        #expect(store.importValueLabel(for: linkedLoad) == "Unavailable")

        // Unpriced vs explicit-zero import receipt controls.
        let unpriced = Card(cardId: "U_ZERO", batch: "box01")
        let explicitZero = Card(cardId: "E_ZERO", batch: "box01", value: "0.00", worth: "0.00")
        store.state.cards = [unpriced, explicitZero]
        let unpricedLoad = try decodeLoad(#"""
        {"id":"load-u","batch":"box01","scanned_at":"2026-12-20T12:00:00","value":"0.00",
         "card_ids":["U_ZERO"],"captured":1,"added":1,"removed":0,"linked":0,"matches":0,
         "identified":0,"measured":0,"graded":0,"priced":0,"aside":0,"waiting":{}}
        """#)
        let falseZeroLoad = try decodeLoad(#"""
        {"id":"load-fz","batch":"box01","scanned_at":"2026-12-20T12:00:00","value":"0.00",
         "card_ids":["U_ZERO"],"captured":1,"added":1,"removed":0,"linked":0,"matches":0,
         "identified":0,"measured":0,"graded":0,"priced":1,"aside":0,"waiting":{}}
        """#)
        let explicitZeroLoad = try decodeLoad(#"""
        {"id":"load-ez","batch":"box01","scanned_at":"2026-12-20T12:00:00","value":"0.00",
         "card_ids":["E_ZERO"],"captured":1,"added":1,"removed":0,"linked":0,"matches":0,
         "identified":0,"measured":0,"graded":0,"priced":1,"aside":0,"waiting":{}}
        """#)
        #expect(store.importValueLabel(for: unpricedLoad) == "Unpriced")
        #expect(store.importValueLabel(for: falseZeroLoad) == "Unavailable")
        #expect(store.importValueLabel(for: explicitZeroLoad) == "$0.00")
    }

    @Test("Unsaved pair reviews and unresolved reads block queued submission net, summary and CSV export while preserving clean controls and server-confirmed fee-only rows")
    @MainActor func submissionQueueBlocksUnsavedPairReviewAndUnresolvedReads() async throws {
        let host = "accounting-\(UUID().uuidString.lowercased()).local"
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        let suite = "OrganizationTests.\(UUID().uuidString)"
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer {
            AccountingCSVProtocol.clear(host: host)
            defaults.removePersistentDomain(forName: suite)
            try? FileManager.default.removeItem(at: dir)
        }
        let store = AppStore(
            defaultServerURL: "http://\(host):8765",
            cache: OfflineCache(directory: dir.appendingPathComponent("cache")),
            guideStore: OfflineGuideStore(directory: dir.appendingPathComponent("guide")),
            uploadQueue: UploadQueue(directory: dir.appendingPathComponent("queue")),
            userDefaults: defaults,
            session: AccountingCSVProtocol.session()
        )
        defer { store.pollTask?.cancel() }

        store.connectionStatus = .online
        store.state.library = "/cards"
        store.state.home = try JSONDecoder().decode(LibraryHome.self, from: Data(#"""
        {"source":{"key":"K4C","label":"Mac","host":"local","name":"my_cards"},
         "tasks":[],"boxes":[],"batch":"box01","recent":[]}
        """#.utf8))
        store.state.settings.fee = 25

        let queued = try heldFixtureCard("Q1", extra: [
            "card_code": "", "read_by": "", "triage": "submit",
            "own_grade": "8", "ai_grade": "", "ai_expected": "", "ai_model": "",
            "ai_prob_map": [:], "ai_ev": NSNull(), "review_summary": NSNull(),
            "price_product": "entered by hand", "price_unconfirmed": false,
            "submission_eligible": true,
            "worth": "10.00", "price_ungraded": "10.00", "price_psa8": "150.00", "price_psa9": "",
            "judged_grade": "8", "judged_price": "150.00", "grading_gain": "115.00",
        ])
        let linkedRescan = try heldFixtureCard("Q1_R", extra: [
            "duplicate": "rescan", "same_as": "Q1",
        ])
        let separateCopy = try heldFixtureCard("Q1_COPY", extra: [
            "duplicate": "copy", "same_as": "Q1", "triage": "",
        ])
        let unrelated = try heldFixtureCard("OTHER_1", extra: ["triage": ""])

        store.state.cards = [queued, linkedRescan, separateCopy, unrelated]
        store.state.submission = SubmissionTotals(
            cards: 1, fees: "25.00", rawValue: "10.00", gradedValue: "150.00", net: "115.00"
        )

        // Clean baseline: verified net, summary and CSV export all succeed.
        #expect(!store.submissionValuesHeld && store.submissionNet == 115)
        #expect(store.submissionSummary.status == .verifiedNet(115) && store.submissionSummary.fees == 25)
        #expect(await store.exportSubmissionCSV(notify: false) == "card_id\nQ1\n")
        #expect(AccountingCSVProtocol.recordedPaths(forHost: host) == ["/api/submission.csv"])
        AccountingCSVProtocol.clear(host: host)

        func expectBlocked(_ label: String) async {
            #expect(store.submissionValuesHeld, "submissionValuesHeld must be true for \(label)")
            #expect(store.submissionNet == nil, "submissionNet must be nil for \(label)")
            #expect(store.submissionSummary.status == .reviewRequired && store.submissionSummary.fees == nil,
                    "submissionSummary must require review and withhold fees for \(label)")
            #expect(await store.exportSubmissionCSV(notify: false) == nil,
                    "exportSubmissionCSV must block for \(label)")
            #expect(AccountingCSVProtocol.recordedPaths(forHost: host).isEmpty,
                    "exportSubmissionCSV must not contact server for \(label)")
        }

        // 1. Direct unsaved pair review on queued card blocks net, summary and export.
        store.unsavedPairReviews["Q1"] = AppStore.UnsavedPairReview(
            imageStamp: queued.imageStamp, frontFile: queued.frontFile, backFile: queued.backFile,
            pending: false, editVersion: queued.editVersion, deviceReviewVersion: queued.deviceReviewVersion,
            readBy: "Mac"
        )
        await expectBlocked("direct unsaved pair review")
        store.unsavedPairReviews.removeAll()

        // 2. Unsaved pair review on a confirmed linked rescan blocks its queued owner.
        store.unsavedPairReviews["Q1_R"] = AppStore.UnsavedPairReview(
            imageStamp: linkedRescan.imageStamp, frontFile: linkedRescan.frontFile, backFile: linkedRescan.backFile,
            pending: false, editVersion: linkedRescan.editVersion, deviceReviewVersion: linkedRescan.deviceReviewVersion,
            readBy: "Mac"
        )
        await expectBlocked("linked rescan unsaved pair review")
        store.unsavedPairReviews.removeAll()

        // 3. Unrelated card or separate physical copy with unsaved pair review / device read must NOT block Q1.
        store.unsavedPairReviews["OTHER_1"] = AppStore.UnsavedPairReview(
            imageStamp: unrelated.imageStamp, frontFile: unrelated.frontFile, backFile: unrelated.backFile,
            pending: false, editVersion: unrelated.editVersion, deviceReviewVersion: unrelated.deviceReviewVersion,
            readBy: "Mac"
        )
        store.unsavedPairReviews["Q1_COPY"] = AppStore.UnsavedPairReview(
            imageStamp: separateCopy.imageStamp, frontFile: separateCopy.frontFile, backFile: separateCopy.backFile,
            pending: false, editVersion: separateCopy.editVersion, deviceReviewVersion: separateCopy.deviceReviewVersion,
            readBy: "Mac"
        )
        store.deviceReadingCardIds = ["OTHER_1", "Q1_COPY"]
        #expect(!store.submissionValuesHeld && store.submissionNet == 115)
        store.unsavedPairReviews.removeAll()
        store.deviceReadingCardIds.removeAll()

        // 4. Single-card on-device read on Q1 blocks; batch on-device read blocks unidentified Q1,
        //    but does not falsely block an already-identified queued card.
        store.deviceReadingCardIds = ["Q1"]
        await expectBlocked("on-device single-card read on Q1")
        store.deviceReadingCardIds.removeAll()

        store.isReadingOnDevice = true
        await expectBlocked("batch on-device read while Q1 is unidentified")
        var identifiedQueued = queued
        identifiedQueued.cardCode = "1989-UD-1-GRIFFEY"
        identifiedQueued.readBy = "hand"
        identifiedQueued.unread = false
        store.state.cards = [identifiedQueued, linkedRescan, separateCopy, unrelated]
        #expect(!store.submissionValuesHeld && store.submissionNet == 115)
        store.isReadingOnDevice = false
        store.state.cards = [queued, linkedRescan, separateCopy, unrelated]

        // 5. Running Mac identity read and stale post-read snapshot both block queued submission.
        store.startingMacRead = true
        await expectBlocked("starting Mac identity read")
        store.startingMacRead = false

        let runningRead = try JSONDecoder().decode(JobStatus.self, from: Data(#"""
        {"number":7,"name":"Read on this Mac","lane":"work","kind":"identities","state":"running",
         "request_id":"mac:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
         "card_ids":[],"step":"read","done":0,"total":1,"progress":0,"message":"Reading","problem":"",
         "started_at":"2026-12-29T10:00:00Z","finished_at":"","cancellable":true,"log":[]}
        """#.utf8))
        let doneRead = try JSONDecoder().decode(JobStatus.self, from: Data(#"""
        {"number":7,"name":"Read on this Mac","lane":"work","kind":"identities","state":"done",
         "request_id":"mac:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
         "card_ids":["Q1"],"step":"read","done":1,"total":1,"progress":1,"message":"Done","problem":"",
         "started_at":"2026-12-29T10:00:00Z","finished_at":"2026-12-29T10:00:05Z","cancellable":false,"log":[]}
        """#.utf8))
        store.jobs = LaneJobs(work: runningRead)
        await expectBlocked("running Mac identities job")

        store.jobs = LaneJobs(work: doneRead)
        await expectBlocked("completed Mac identities job not yet reflected in state.jobs")

        store.state.jobs = LaneJobs(work: doneRead)
        #expect(!store.submissionValuesHeld && store.submissionNet == 115)
        store.jobs = LaneJobs()
        store.state.jobs = nil

        // 6. Uncertain or superseded directed Mac rescan read targeting Q1 as originalID blocks Q1,
        //    while an unrelated uncertain read or a reconciled terminal failed read does not falsely block Q1.
        let origTarget = DirectedMacReadTarget(source: store.collectionSource, scanID: "repeat_scan", originalID: "Q1")
        store.directedMacReads[origTarget] = AppStore.TrackedMacRescanRead(
            target: origTarget, version: "v1", job: nil, uncertain: true, superseded: false
        )
        await expectBlocked("uncertain directed Mac read referencing Q1 as original")

        store.directedMacReads[origTarget] = AppStore.TrackedMacRescanRead(
            target: origTarget, version: "v1", job: nil, uncertain: false, superseded: true
        )
        await expectBlocked("superseded directed Mac read referencing Q1 as original")

        let failedRead = try JSONDecoder().decode(JobStatus.self, from: Data(#"""
        {"number":8,"name":"Read on this Mac","lane":"work","kind":"identities","state":"failed",
         "request_id":"mac:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
         "card_ids":[],"step":"read","done":1,"total":1,"progress":1,"message":"Failed","problem":"Error",
         "started_at":"2026-12-29T10:01:00Z","finished_at":"2026-12-29T10:01:05Z","cancellable":false,"log":[]}
        """#.utf8))
        store.directedMacReads[origTarget] = AppStore.TrackedMacRescanRead(
            target: origTarget, version: "v1", job: failedRead, uncertain: false, superseded: false
        )
        let unrelatedTarget = DirectedMacReadTarget(source: store.collectionSource, scanID: "other_r", originalID: "OTHER_1")
        store.directedMacReads[unrelatedTarget] = AppStore.TrackedMacRescanRead(
            target: unrelatedTarget, version: "v1", job: nil, uncertain: true, superseded: false
        )
        #expect(!store.submissionValuesHeld && store.submissionNet == 115)
        store.directedMacReads.removeAll()

        // 7. Saved identityQueue checkPair hold on an eligible queued card blocks grade/net/export.
        let pairQueue = try JSONDecoder().decode(IdentityQueue.self, from: Data(#"""
        {"local_reader":true,"external_reader":true,"confirmed":0,
         "items":[{"card_id":"Q1","version":"v1","status":"review","read":false,"can_read":false,"check_pair":true}]}
        """#.utf8))
        store.state.identityQueue = pairQueue
        await expectBlocked("identityQueue checkPair on eligible queued card")

        // 8. #297 manual fee-only row preserves confirmed -$25 fee-only net with saved pair check,
        //    but withholds even fee-only net when an unsaved pair review or unresolved read is active.
        let feeOnlyCard = try heldFixtureCard("Q1", extra: [
            "card_code": "", "read_by": "", "triage": "submit",
            "own_grade": "8", "ai_grade": "", "ai_expected": "", "ai_model": "",
            "ai_prob_map": [:], "ai_ev": NSNull(), "review_summary": NSNull(),
            "price_product": "entered by hand", "price_unconfirmed": false,
            "submission_eligible": false, "worth": "10.00", "price_ungraded": "10.00",
            "price_psa8": "150.00", "price_psa9": "",
            "judged_grade": "", "judged_price": "", "grading_gain": "", "worth_grading": false,
            "grade_review": ["ai_paused": true, "action": "verify"],
        ])
        store.state.cards = [feeOnlyCard]
        store.state.submission = SubmissionTotals(
            cards: 1, fees: "25.00", rawValue: "10.00", gradedValue: "10.00", net: "-25.00"
        )
        #expect(store.submissionValuesHeld && store.submissionNet == -25)
        #expect(store.submissionSummary.status == .heldFeesOnly(-25) && store.submissionSummary.fees == 25)
        #expect(await store.exportSubmissionCSV(notify: false) == nil)
        #expect(AccountingCSVProtocol.recordedPaths(forHost: host).isEmpty)

        store.unsavedPairReviews["Q1"] = AppStore.UnsavedPairReview(
            imageStamp: feeOnlyCard.imageStamp, frontFile: feeOnlyCard.frontFile, backFile: feeOnlyCard.backFile,
            pending: false, editVersion: feeOnlyCard.editVersion, deviceReviewVersion: feeOnlyCard.deviceReviewVersion,
            readBy: "Mac"
        )
        await expectBlocked("unsaved pair review on #297 fee-only row")
        store.unsavedPairReviews.removeAll()
        store.state.identityQueue = nil
    }
}

private final class AccountingCSVProtocol: URLProtocol, @unchecked Sendable {
    private static let lock = NSLock()
    nonisolated(unsafe) private static var pathsByHost: [String: [String]] = [:]

    static func recordedPaths(forHost host: String) -> [String] {
        lock.withLock { pathsByHost[host] ?? [] }
    }

    static func clear(host: String) {
        _ = lock.withLock { pathsByHost.removeValue(forKey: host) }
    }

    static func session() -> URLSession {
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [AccountingCSVProtocol.self]
        return URLSession(configuration: config)
    }

    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    override func stopLoading() {}

    override func startLoading() {
        let url = request.url ?? URL(string: "http://accounting.local:8765/api/submission.csv")!
        let host = url.host ?? ""
        let path = url.path
        Self.lock.withLock {
            Self.pathsByHost[host, default: []].append(path)
        }
        let body = path == "/api/submission.csv" ? "card_id\nQ1\n" : "{}"
        let response = HTTPURLResponse(
            url: url,
            statusCode: path == "/api/submission.csv" ? 200 : 404,
            httpVersion: "HTTP/1.1",
            headerFields: ["Content-Type": path == "/api/submission.csv" ? "text/csv" : "application/json"]
        )!
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: Data(body.utf8))
        client?.urlProtocolDidFinishLoading(self)
    }
}
