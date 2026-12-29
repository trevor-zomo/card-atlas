import Foundation
import PDFKit
import Testing
@testable import CardGradingKit

@Suite("Shared review, import history and storage")
struct OrganizationTests {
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
