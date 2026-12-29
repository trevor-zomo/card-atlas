import Foundation
import PDFKit
import Testing
@testable import CardGradingKit

@Suite("Shared review, import history and storage")
struct OrganizationTests {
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
