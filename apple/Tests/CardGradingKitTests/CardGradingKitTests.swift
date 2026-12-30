import Foundation
import Testing
@testable import CardGradingKit

@Suite("CardGradingKit", .serialized)
struct CardGradingKitTests {
    @Test("A selected pilot never silently becomes a standard scan after relaunch")
    @MainActor func feederChoicesSurviveRelaunch() throws {
        let suite = "CardGradingTests.\(UUID())"
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        let store = AppStore(userDefaults: defaults)
        #expect(store.feederProfile == .standard && !store.protectedFolder)
        store.protectedFolder = true
        store.feederProfile = .ff680w
        store.pilotDevice = "epsonds:net:pretend"
        store.pilotCards = 10
        let reopened = AppStore(userDefaults: defaults)
        #expect(reopened.protectedFolder && reopened.feederProfile == .ff680w)
        #expect(reopened.pilotDevice.isEmpty && reopened.pilotCards == 1 && !reopened.canScan)
    }

    @Test("Legacy scanner guidance never directs an unreviewed card into the feeder")
    @MainActor func feederAdvice() {
        for text in ["Feed the opposite edge first. Include both sides.",
                     "Scan both sides again at 600 dpi with the opposite edge first.",
                     "Clean the scanner glass and feed this card flat."] {
            let displayed = FeederReview.displayAdvice(text)
            #expect(displayed.contains("photos or files") && !displayed.contains("edge first"))
        }
        let neutral = "Check the back for an unreadable card number."
        #expect(FeederReview.displayAdvice(neutral) == neutral)
        let report = "6 of 8 have 0.5 mm of backing. Check the JPEG. For a suitable loose card, use the opposite edge."
        let message = FeederReview.displayAdvice(report)
        #expect(message.hasPrefix("6 of 8 have 0.5 mm of backing. Check the JPEG.") && !message.contains("opposite edge"))
        for text in ["Press Scan feeder again.", "Feed the cards again.", "Re-feed this card.",
                     "Scan again or set it aside.", "Reload the feeder."] {
            #expect(FeederReview.displayAdvice(text) == FeederReview.recoveryAdvice)
        }
    }

    @Test("Every pass has a fresh safety check and interruptions preserve the reported evidence")
    @MainActor func feederSafetyCopy() {
        for word in ["unknown stock", "plastic", "protected", "valuable", "damaged", "jams", "count",
                     "missing cards", "saved originals", "No automatic retry", "Confirm every pass"] {
            #expect(FeederReview.safetyNote.contains(word))
        }
        let old = "Transfer failed at pair 2. Check the feeder for a jam or double feed and separate the cards. "
            + "Any completed pages were kept."
        let failure = FeederReview.failureAdvice(old)
        for fact in ["pair 2", "jam or double feed", "completed pages", "saved originals", "fresh confirmation"] {
            #expect(failure.contains(fact))
        }
        #expect(!failure.contains("separate the cards"))
        #expect(FeederReview.failureAdvice(failure) == failure)
        let lost = "Jam at pair 3. Try again. 4 pages were kept in Box."
        let recovery = FeederReview.failureAdvice(lost)
        #expect(recovery.contains("pair 3") && recovery.contains("4 pages were kept in Box."))
        #expect(!recovery.contains("Try again") && recovery.contains("fresh confirmation"))
        let safe = "Check the saved scans again. Retry the scan from files only."
        #expect(FeederReview.displayAdvice(safe) == safe)
        let paused = FeederReview.displayAdvice("Stopped before adding cards. Scanned pages saved for retry.")
        #expect(paused.contains("Saved scans") && paused.contains("Do not reload") && !paused.contains("for retry"))
        let file = "Couldn’t open the selected photo. Try again."
        #expect(FeederReview.displayAdvice(file) == file)
        let interrupted = "Transfer failed at pair 4.\nCheck the feeder and separate cards.\n6 pages were kept."
        let notice = FeederReview.failureAdvice(interrupted)
        #expect(notice.contains("pair 4") && notice.contains("6 pages were kept."))
        #expect(!notice.contains("separate cards") && notice.contains("saved originals"))
        let oldHint = "Rescan both sides at 600 dpi with backing visible around all four edges."
        let hint = FeederReview.displayAdvice(oldHint)
        #expect(hint.contains("600 dpi") && hint.contains("backing") && !hint.contains("Rescan"))
        let glare = FeederReview.displayAdvice("Move the light to one side or tilt the sleeve away from it.")
        #expect(glare.contains("photos") && !glare.contains("tilt the sleeve"))
    }

    @Test("FF-680W pilot settings copy reports the fixed profile, warnings and stack safety limits")
    func ff680wPilotCopy() throws {
        for part in ["600 dpi", "Both sides", "JPEG quality 100", "Overscan + paper end"] {
            #expect(FeederReview.pilotProfileSummary.contains(part))
        }
        #expect(!FeederReview.pilotProfileSummary.localizedCaseInsensitiveContains("standard area"))
        for part in ["Leading corners", "clip", "Double-feed detection", "device default", "not confirmed"] {
            #expect(FeederReview.pilotWarning.contains(part))
        }
        #expect(FeederReview.pilotStackSafetyNote.contains("single-card pass"))
        #expect(FeederReview.pilotStackSafetyNote.contains("does not make a stack safe"))
        for part in [FeederReview.pilotStackSafetyNote, "Confirm each load separately",
                     "thick cards", "questionable stock", "protected card", "photos or files"] {
            #expect(FeederReview.pilotStackNote.contains(part))
        }
        #expect(!FeederReview.pilotStackNote.localizedCaseInsensitiveContains("smaller trial"))
        let scanViewURL = URL(fileURLWithPath: #filePath).deletingLastPathComponent()
            .appendingPathComponent("../../Sources/CardGradingApp/Views/ScanView.swift").standardizedFileURL
        let scanView = try String(contentsOf: scanViewURL, encoding: .utf8)
        #expect(scanView.contains("FeederReview.pilotProfileSummary"))
        #expect(scanView.contains("FeederReview.pilotWarning"))
        #expect(scanView.contains("FeederReview.pilotStackNote"))
        #expect(!scanView.localizedCaseInsensitiveContains("standard area"))
        #expect(!scanView.localizedCaseInsensitiveContains("smaller trial"))
    }

    @Test("Feeder preflight and discovery never follow redirects or reuse a cached ping")
    func feederPreflightRedirect() async throws {
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [MockURLProtocol.self]
        let api = APIClient(baseURL: URL(string: "http://library.test")!, session: URLSession(configuration: config))
        defer { MockURLProtocol.handler = nil }
        for route in ["/api/ping", "/api/scanners/v1", "/api/scan/v1"] {
            let seen = RequestLog()
            MockURLProtocol.handler = { request in
                let url = request.url!
                seen.record(path: url.path, query: "", body: Data())
                if url.path == "/api/ping" || url.path == "/api/scanners/v1" {
                    #expect(request.cachePolicy == .reloadIgnoringLocalCacheData)
                    #expect(request.value(forHTTPHeaderField: "Cache-Control") == "no-cache")
                }
                if url.path == route {
                    return (HTTPURLResponse(url: url, statusCode: 307, httpVersion: nil,
                                            headerFields: ["Location": "http://library.test/replacement"])!, Data())
                }
                return (HTTPURLResponse(url: url, statusCode: 200, httpVersion: nil, headerFields: nil)!,
                        Data(#"{"feeder_routes_v1":true,"feeder_confirmation":true}"#.utf8))
            }
            do {
                if route == "/api/scanners/v1" { _ = try await api.fetchScanners() }
                else {
                    _ = try await api.startScan(profile: .standard, batch: "box03", resolution: 300, device: "test", fullArea: false,
                                                flip: false, singleSided: false, secondLook: false, requestID: UUID())
                }
                Issue.record("Accepted a redirect at \(route)")
            } catch APIError.networkError(_) where route == "/api/ping" {
            } catch APIError.httpError(307, _) where route == "/api/scanners/v1" {
            } catch APIError.feederStatusUnknown(307) where route == "/api/scan/v1" {}
            #expect(seen.last(path: route) != nil && seen.last(path: "/replacement") == nil)
            if route != "/api/scan/v1" { #expect(seen.last(path: "/api/scan/v1") == nil) }
        }
    }

    @Test("Only JSON booleans advertise independent feeder safeguards")
    func feederCapabilities() throws {
        func ping(_ json: String) throws -> PingInfo {
            try JSONDecoder().decode(PingInfo.self, from: Data(json.utf8))
        }
        let ordinary = try ping(#"{"feeder_routes_v1":true,"feeder_confirmation":true}"#)
        #expect(ordinary.feederConfirmation && ordinary.feederRoutesV1 && !ordinary.ff680wPilot)
        let legacy = try ping(#"{"ff680w_pilot":true}"#)
        #expect(!legacy.feederConfirmation && !legacy.feederRoutesV1 && legacy.ff680wPilot)
        #expect(!legacy.savedScanRoutesV1 && !legacy.protectedRoutesV1)
        let files = try ping(#"{"saved_scan_routes_v1":true,"protected_routes_v1":true}"#)
        #expect(files.savedScanRoutesV1 && files.protectedRoutesV1 && !files.feederRoutesV1)
        for value in ["false", "1", "null", #""true""#, "[]", "{}"] {
            let info = try ping(#"{"feeder_routes_v1":\#(value),"feeder_confirmation":\#(value),"ff680w_pilot":\#(value),"protected_cards":true}"#)
            #expect(!info.feederConfirmation && !info.feederRoutesV1 && !info.ff680wPilot && info.protectedCards)
            let malformed = try ping(#"""
            {"targeted_rescans":\#(value),"guided_rescans":\#(value),"protected_cards":\#(value),"protected_retries":\#(value),
             "saved_scan_routes_v1":\#(value),"protected_routes_v1":\#(value)}
            """#)
            #expect(!malformed.targetedRescans && !malformed.guidedRescans)
            #expect(!malformed.protectedCards && !malformed.protectedRetries)
            #expect(!malformed.savedScanRoutesV1 && !malformed.protectedRoutesV1)
        }
    }

    @Test("A redirect cannot replay a confirmed pilot POST on the standard feeder")
    func feederRedirect() async throws {
        let config = URLSessionConfiguration.ephemeral
        config.timeoutIntervalForRequest = 3
        config.protocolClasses = [MockURLProtocol.self]
        let api = APIClient(baseURL: URL(string: "http://library.test")!, session: URLSession(configuration: config))
        let seen = RequestLog()
        MockURLProtocol.handler = { request in
            let url = request.url!
            seen.record(path: url.path, query: "", body: Data())
            if url.path == "/api/scan/ff680w/v1" {
                return (HTTPURLResponse(url: url, statusCode: 307, httpVersion: nil,
                                        headerFields: ["Location": "http://library.test/api/scan"])!, Data())
            }
            let body = url.path == "/api/ping" ? #"{"feeder_routes_v1":true,"feeder_confirmation":true,"ff680w_pilot":true}"# : #"{"number":42,"state":"running"}"#
            return (HTTPURLResponse(url: url, statusCode: 200, httpVersion: nil, headerFields: nil)!, Data(body.utf8))
        }
        defer { MockURLProtocol.handler = nil }
        do {
            _ = try await api.startScan(profile: .ff680w, batch: "box03", resolution: 600, device: "epsonds:net:pretend",
                fullArea: false, flip: false, singleSided: false, secondLook: false, requestID: UUID(), pilotCards: 1)
            Issue.record("The confirmed pilot followed a redirect")
        } catch APIError.feederStatusUnknown(307) {}
        #expect(seen.last(path: "/api/scan/ff680w/v1") != nil && seen.last(path: "/api/scan/v1") == nil)
        #expect(seen.last(path: "/api/scan") == nil && seen.last(path: "/api/scan/ff680w") == nil)
    }

    @Test("Protected cards retain prices and an owner grade without offering automatic estimates")
    func protectedCardReview() throws {
        let json = """
        {"card_id":"P","protection":"detected","front_original":"one.tif","back_original":"two.tif",
         "front_file":"a.jpg","ai_grade":"10","scan_grade":"9","ai_expected":"9.5","price_ungraded":"3.50"}
        """
        var card = try JSONDecoder().decode(Card.self, from: Data(json.utf8))
        #expect(card.isProtected && card.frontOriginal == "one.tif" && card.backOriginal == "two.tif")
        #expect(!card.hasAIGrade && card.aiGradeNumber == nil && card.aiExpectedGrade == nil)
        #expect(card.review.grade == nil && card.review.source == .none && card.review.comparison == nil)
        #expect(card.priceUngraded == "3.50" && CardLogic.primaryGrade(of: card) == nil)
        #expect(card.gradeAction(expanded: true) == nil && card.gradeAction(expanded: false) == nil)
        let loose = Card(cardId: "L")
        func matching(_ filter: CardFilter) -> [String] {
            CardLogic.filterAndSort(cards: [card, loose], search: "", batch: "", filter: filter,
                                    sort: .scan, activeSet: nil).map(\.cardId)
        }
        #expect(matching(.protected) == ["P"])
        #expect(matching(.notAIGraded) == ["L"])
        card.ownGrade = "6"
        #expect(card.review.source == .owner && CardLogic.primaryGrade(of: card) == 6)
        var edit = CardEditDraft(card)
        #expect(edit.edits.isEmpty)
        edit.values.protection = ""
        #expect(edit.edits.map(\.id) == ["protection"] && edit.edits.first?.draft == "")
    }

    @Test("A protected capture survives splitting and restart and requires a capable server")
    func protectedCardUpload() async throws {
        let folder = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: folder) }
        let queue = UploadQueue(directory: folder)
        let cards = Array(repeating: CapturedCard(front: Data([1, 2])), count: 41)
        do {
            try await queue.add(batch: "box", cards: cards, singleSided: true, secondLook: true, protectedCards: true)
            Issue.record("A protected batch was queued as a second look")
        } catch UploadQueueError.invalidTarget {}
        try await queue.add(batch: "box", cards: cards, singleSided: true, secondLook: false,
                            destination: .sample("http://library.test"), protectedCards: true)
        let reopened = UploadQueue(directory: folder)
        let captures = await reopened.captures()
        #expect(captures.count == 2 && captures.allSatisfy { $0.protectedCards == true })
        let capture = try #require(captures.first)
        let items = try #require(await reopened.uploadItems(for: capture))
        let seen = RequestLog()
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [MockURLProtocol.self]
        let api = APIClient(baseURL: URL(string: "http://library.test")!, session: URLSession(configuration: config))
        var ping = #"{"ok":true,"library":"/cards"}"#
        MockURLProtocol.handler = { request in
            let url = request.url!
            seen.record(path: url.path, query: "", body: MockURLProtocol.bodyData(of: request))
            let body = url.path == "/api/ping" ? ping : #"{"number":42,"state":"running"}"#
            return (HTTPURLResponse(url: url, statusCode: 200, httpVersion: nil, headerFields: nil)!, Data(body.utf8))
        }
        defer { MockURLProtocol.handler = nil }
        do {
            _ = try await api.upload(capture, items: items)
            Issue.record("An older server received protected images")
        } catch APIError.httpError(412, _) {}
        #expect(seen.last(path: "/api/upload") == nil)
        ping = #"{"ok":true,"app":"card-grading","library":"/cards","library_key":"A","protected_cards":true,"protected_routes_v1":true}"#
        _ = try await api.upload(capture, items: items)
        _ = try await api.startImportFolder(batch: "box", folder: "/in", singleSided: true,
                                            secondLook: false, protectedCards: true)
        _ = try await api.uploadCards(batch: "box", cards: items, singleSided: true, protectedCards: true,
                                      uploadId: "folder", scanPairing: .fronts)
        for path in ["/api/import", "/api/upload", "/api/upload/scans"] {
            #expect(seen.last(path: path + "/v1")?.json["protected"] as? Bool == true)
            #expect(seen.last(path: path) == nil)
        }
    }

    private func reviewedCopy(_ scan: Card, _ earlier: Card, on api: APIClient,
                              candidates: [String] = []) throws -> CopyReview.Approval {
        let pair = CopyReview(scan, earlier: earlier, client: api, scanVersion: 3, earlierVersion: 4,
                              candidates: candidates)
        var faces = CopyReview.Faces()
        for id in [scan.id, earlier.id] {
            for side in RepairSide.allCases { faces.show(pair, cardID: id, side: side, available: true) }
        }
        return try #require(faces.confirm(pair, physicallyVerified: true))
    }

    private func copyCard(_ id: String) -> Card {
        var card = Card(cardId: id)
        card.frontFile = "\(id)-front.jpg"
        card.backFile = "\(id)-back.jpg"
        card.cardCode = "C"
        card.editVersion = "version-\(id)"
        card.scannedAt = "pass-\(id)"
        return card
    }

    private var lateralFixture: String {
        """
        {"half_turn":["back"],"lateral_versions":{"target":"version-A","scan":"version-B"},
         "lateral_print":{"front":{"offset_mm":-0.83,"range_mm":[-0.91,-0.79]},
                          "back":{"offset_mm":1.39,"range_mm":[1.32,1.42]}}}
        """
    }

    private func linkedPass(_ id: String, extra: Int) throws -> Card {
        var card = copyCard(id)
        card.sides = "checked"
        card.dpi = "600"
        card.duplicate = id == "A" ? "" : "rescan"
        card.sameAs = id == "A" ? "other" : "A"
        card.cornersSeen = "4"
        card.backCornersSeen = "4"
        card.backingSites = "back top-left|back top-right|front bottom-left|front bottom-right|front top-left|front top-right"
        card.backingReview = "back bottom-left|back bottom-right"
        card.frontOriginal = "\(id)-front.tif"
        card.backOriginal = "\(id)-back.tif"
        card.frontBacking = #"{"paired":true,"dpi":600,"extra":90}"#
        card.backBacking = #"{"paired":true,"dpi":600,"extra":\#(extra)}"#
        let review = #"{"action":"inspect","ai_paused":true,"front_corners":4,"back_corners":4}"#
        card.gradeReview = try JSONDecoder().decode(GradeReview.self, from: Data(review.utf8))
        return card
    }

    @Test("Held corners link only to paired JPEGs with extra rows on the affected face of this copy")
    func linkedBackingOriginals() throws {
        let a = try linkedPass("A", extra: 11), b = try linkedPass("B", extra: 14), c = try linkedPass("C", extra: 0)
        var other = try linkedPass("other", extra: 23)
        other.duplicate = ""
        other.sameAs = "A"
        let data = try JSONEncoder().encode([a, b, c, other])
        let cards = try JSONDecoder().decode([Card].self, from: data)
        let inspection = try #require(BackingInspection(cards[2], in: cards))
        #expect(inspection.primary == "A" && inspection.passes == 3)
        #expect(inspection.scanIDs == ["A", "B", "C"])
        #expect(inspection.supported == 6 && inspection.held == ["back bottom-left", "back bottom-right"])
        #expect(inspection.originals.map(\.id) == ["original/A/back", "original/B/back"])
        #expect(inspection.originals.map(\.extra) == [11, 14])
        #expect(cards[2].aiGradingPaused && !cards[2].canRequestAIGrade)
        #expect(a.hasLinkedScans(in: cards) && !other.hasLinkedScans(in: cards))
        for invalid in [#"{"paired":false,"dpi":600,"extra":4}"#, #"{"paired":true,"dpi":300,"extra":4}"#,
                        #"{"paired":true,"dpi":600,"extra":4,"issue":"orientation"}"#, "broken"] {
            var stale = b
            stale.backBacking = invalid
            #expect(BackingInspection(c, in: [a, stale, c])?.originals.map(\.scanID) == ["A"])
        }
        var blocked = b
        blocked.protection = "manual"
        #expect(BackingInspection(c, in: [a, blocked, c]) == nil)
        blocked = b
        blocked.specimenID = "different-copy"
        #expect(BackingInspection(c, in: [a, blocked, c]) == nil)
        #expect(BackingInspection(c, in: [b, c]) == nil)
    }

    private func cornerFixture(opposite: Bool = false) -> String {
        func page(_ digest: String, _ measured: String, _ held: Bool = false) -> String {
            """
            {"measured":\(measured),"backed":\(held ? "[]" : measured),"review":\(held ? measured : "[]"),
             "extra_rows":\(held ? 11 : 0),"image_sha256":"\(String(repeating: digest, count: 64))"}
            """
        }
        let bottom = #"["bl","br"]"#, top = #"["tl","tr"]"#
        let records = """
        "corner_sources":{"version":1,"target":{"front":\(page("a", bottom)),"back":\(page("b", bottom, true))},
          "scan":{"front":\(page("c", opposite ? top : bottom)),"back":\(page("d", opposite ? bottom : top, !opposite))}},
        """
        return "{" + records + lateralFixture.dropFirst()
    }

    @Test("The selected scans can cover the same four tips after aligning just the back")
    func linkedCornerRequest() async throws {
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [MockURLProtocol.self]
        let api = APIClient(baseURL: URL(string: "http://library.test")!,
                            session: URLSession(configuration: config), libraryKey: "abc")
        let fixture = cornerFixture()
        MockURLProtocol.handler = { request in
            let url = request.url!
            #expect(request.httpMethod == "GET" && url.path == "/api/rescans/alignment")
            #expect(url.query == "card_id=B&target_id=A&corner_sources=1")
            #expect(request.value(forHTTPHeaderField: "X-Card-Library") == "abc")
            #expect(request.cachePolicy == .reloadIgnoringLocalCacheData)
            return (HTTPURLResponse(url: url, statusCode: 200, httpVersion: nil, headerFields: nil)!, Data(fixture.utf8))
        }
        defer { MockURLProtocol.handler = nil }
        let a = try linkedPass("A", extra: 11), b = try linkedPass("B", extra: 11)
        let pair = CopyReview(b, earlier: a, client: api, scanVersion: 1, earlierVersion: 1, candidates: [])
        let result = try await api.compareLinkedCorners(pair)
        let corners = try #require(result.pairCorners(for: pair, current: pair, turnedFaces: ["back"], manuallyTurned: []))
        #expect(corners.measured == 4 && corners.backed == 2 && corners.review == 2)
        #expect(corners.back.scan == [.bl, .br] && corners.back.review == [.bl, .br])
        #expect(corners.front.scan == [.bl, .br] && corners.front.backed == [.bl, .br])
        #expect(result.pairCorners(for: pair, current: pair, turnedFaces: [], manuallyTurned: []) == nil)
        #expect(result.pairCorners(for: pair, current: pair, turnedFaces: ["back"], manuallyTurned: ["back"]) == nil)
        #expect(result.pairCorners(for: pair, current: nil, turnedFaces: ["back"], manuallyTurned: []) == nil)

        let opposite = try JSONDecoder().decode(APIClient.ScanComparison.self, from: Data(cornerFixture(opposite: true).utf8))
        let other = CopyReview(try linkedPass("B", extra: 0), earlier: a, client: api, scanVersion: 2,
                               earlierVersion: 1, candidates: [])
        let turned = try #require(opposite.pairCorners(for: other, current: other, turnedFaces: ["back"], manuallyTurned: []))
        #expect(turned.measured == 8 && turned.backed == 6 && turned.review == 2)
        #expect(turned.back.scan == [.tl, .tr] && turned.back.review == [.bl, .br])
    }

    @Test("Stale, unlinked, protected and unsupported comparisons never supply per-pass claims")
    func linkedCornerGuards() throws {
        let api = APIClient(baseURL: URL(string: "http://library.test")!, libraryKey: "abc")
        let a = try linkedPass("A", extra: 11), b = try linkedPass("B", extra: 11)
        func coverage(_ json: String, scan: Card, target: Card) throws -> PairCorners? {
            let pair = CopyReview(scan, earlier: target, client: api, scanVersion: 1, earlierVersion: 1, candidates: [])
            let result = try JSONDecoder().decode(APIClient.ScanComparison.self, from: Data(json.utf8))
            return result.pairCorners(for: pair, current: pair, turnedFaces: result.halfTurn, manuallyTurned: [])
        }
        let fixture = cornerFixture()
        #expect(try coverage(lateralFixture, scan: b, target: a) == nil)
        #expect(try coverage(fixture, scan: a, target: b) == nil)
        for (text, bad) in [(#""version":1"#, #""version":2"#), ("version-A", "stale"),
                            (#""br""#, #""bl""#), (#""tr""#, #""bad""#), ("extra_rows\":11", "extra_rows\":0"),
                            ("image_sha256", "missing"), ("lateral_print", "missing"),
                            (#""review":[]"#, #""review":["tl"]"#), (#""half_turn":"#, #""unaligned":["front"],"half_turn":"#)] {
            #expect(try coverage(fixture.replacingOccurrences(of: text, with: bad), scan: b, target: a) == nil)
        }
        for change: (inout Card) -> Void in [
            { $0.protection = "manual" }, { $0.duplicate = "" }, { $0.sameAs = "C" }, { $0.sides = "" },
            { $0.positionConflict = true }, { $0.backingSites = "pair" }, { $0.frontFile = $0.backFile },
            { $0.specimenID = "different-copy" }
        ] {
            var invalid = b
            change(&invalid)
            #expect(try coverage(fixture, scan: invalid, target: a) == nil)
        }
    }

    @Test("A fresh read shows signed shifts in the displayed reference frame, without approving a link")
    func lateralPrintRead() async throws {
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [MockURLProtocol.self]
        let api = APIClient(baseURL: URL(string: "http://library.test")!,
                            session: URLSession(configuration: config), libraryKey: "abc")
        let fixture = lateralFixture
        MockURLProtocol.handler = { request in
            let url = request.url!
            #expect(request.httpMethod == "GET")
            #expect(url.path == "/api/rescans/alignment" && url.query == "card_id=B&target_id=A")
            #expect(request.cachePolicy == .reloadIgnoringLocalCacheData)
            #expect(request.value(forHTTPHeaderField: "X-Card-Library") == "abc")
            #expect(MockURLProtocol.bodyData(of: request).isEmpty)
            return (HTTPURLResponse(url: url, statusCode: 200, httpVersion: nil, headerFields: nil)!, Data(fixture.utf8))
        }
        defer { MockURLProtocol.handler = nil }
        var scan = copyCard("B")
        scan.secondLook = "review"
        let pair = CopyReview(scan, earlier: copyCard("A"), client: api, scanVersion: 1, earlierVersion: 1, candidates: ["A"])
        let result = try await api.compareScans(scan: "B", original: "A")
        let value = try #require(result.printPlacement(for: pair, current: pair, turnedFaces: ["back"]))
        #expect(value.target == "A" && value.scan == "B")
        #expect(value.front.estimate == "≈ −0.8 mm left" && value.front.range == "−0.9 to −0.8 mm")
        #expect(value.back.estimate == "≈ +1.4 mm right" && value.back.range == "+1.3 to +1.4 mm")
        #expect(result.printPlacement(for: pair, current: pair, turnedFaces: []) == nil)
        #expect(result.printPlacement(for: pair, current: pair, turnedFaces: ["front", "back"]) == nil)
        #expect(pair.linkIssue == nil && CopyReview.Faces().confirm(pair, physicallyVerified: true) == nil)
    }

    @Test("Both faces and versions must validate together, leaving existing alignment warnings intact")
    func lateralPrintValidation() throws {
        let api = APIClient(baseURL: URL(string: "http://library.test")!, libraryKey: "abc")
        let pair = CopyReview(copyCard("B"), earlier: copyCard("A"), client: api,
                              scanVersion: 1, earlierVersion: 1, candidates: [])
        let decoder = JSONDecoder()
        decoder.nonConformingFloatDecodingStrategy = .convertFromString(positiveInfinity: "Inf", negativeInfinity: "-Inf", nan: "NaN")
        for (key, bad) in [
            ("lateral_print", "other"), ("lateral_versions", "other"), ("version-A", "new"), ("version-B", "new"),
            ("target", "other"), ("front", "other"), (#""back":{"offset_mm""#, #""back":{"other""#),
            ("-0.83", "true"), ("-0.83", #""NaN""#), ("1.42", #""Inf""#), ("-0.91", "1e999"),
            ("-0.91", "-0.81"), ("1.42", "1.38"), ("1.32,1.42", "1.32"), ("1.32,1.42", "1.42,1.32"),
            ("1.32,1.42", "1.32,1.39,1.42"), (#"["back"]"#, #"["unknown"]"#), (#"["back"]"#, #"["back","back"]"#),
            (#"["back"]"#, #"["back"],"print_conflict":["front"]"#), (#"["back"]"#, #"["back"],"unaligned":["back"]"#)
        ] {
            let json = lateralFixture.replacingOccurrences(of: key, with: bad)
            let result = try decoder.decode(APIClient.ScanComparison.self, from: Data(json.utf8))
            #expect(result.printPlacement(for: pair, current: pair, turnedFaces: result.halfTurn) == nil, "\(key) → \(bad)")
            if bad.contains("conflict") || bad.contains("unaligned") { #expect(result.warning != nil) }
        }
        let legacy = try decoder.decode(APIClient.ScanComparison.self, from: Data(#"{"half_turn":["back"]}"#.utf8))
        #expect(legacy.halfTurn == ["back"] && legacy.warning == nil)
        #expect(legacy.printPlacement(for: pair, current: pair, turnedFaces: ["back"]) == nil)
    }

    @Test("Reversing roles needs a fresh reading, and a changed library, image or selection retires it")
    func lateralPrintSelection() throws {
        let url = URL(string: "http://library.test")!
        let api = APIClient(baseURL: url, libraryKey: "abc")
        func review(_ scan: Card, _ target: Card, client: APIClient? = nil, revision: Int = 1, choices: [String] = []) -> CopyReview {
            CopyReview(scan, earlier: target, client: client ?? api, scanVersion: revision, earlierVersion: 1, candidates: choices)
        }
        let a = copyCard("A"), b = copyCard("B")
        let pair = review(b, a), reversed = review(a, b)
        let result = try JSONDecoder().decode(APIClient.ScanComparison.self, from: Data(lateralFixture.utf8))
        for current: CopyReview? in [
            nil, reversed, review(b, copyCard("C")), review(b, a, revision: 2), review(b, a, choices: ["C"]),
            review(b, a, client: APIClient(baseURL: url, libraryKey: "other"))
        ] {
            #expect(result.printPlacement(for: pair, current: current, turnedFaces: ["back"]) == nil)
        }
        #expect(result.printPlacement(for: reversed, current: reversed, turnedFaces: ["back"]) == nil)
        let fresh = lateralFixture.replacingOccurrences(of: #""target":"version-A","scan":"version-B""#,
                                                       with: #""target":"version-B","scan":"version-A""#)
            .replacingOccurrences(of: "-0.83", with: "-0.01").replacingOccurrences(of: "-0.91,-0.79", with: "-0.02,0.01")
        let rotated = try JSONDecoder().decode(APIClient.ScanComparison.self, from: Data(fresh.utf8))
        let value = try #require(rotated.printPlacement(for: reversed, current: reversed, turnedFaces: ["back"]))
        #expect(value.target == "B" && value.scan == "A")
        #expect(value.front.estimate == "≈ 0.0 mm" && value.front.range == nil)
        #expect(value.back.estimate == "≈ +1.4 mm right")
        for change: (inout Card) -> Void in [
            { $0.editVersion = nil }, { $0.backFile = "" }, { $0.frontFile = a.frontFile }, { $0.cardCode = "other" },
            { $0.positionConflict = true }, { $0.rescanBlocked = "Blocked" }, { $0.protection = "manual" },
            { $0.secondLook = "review" }, { $0.duplicate = "rescan"; $0.sameAs = "C" }
        ] {
            var scan = b
            change(&scan)
            let invalid = review(scan, a)
            #expect(result.printPlacement(for: invalid, current: invalid, turnedFaces: ["back"]) == nil)
        }
    }

    @Test("Only four distinct, currently displayed faces and explicit physical verification permit a link")
    func copyReviewEvidence() throws {
        let api = APIClient(baseURL: URL(string: "http://library.test")!, libraryKey: "abc")
        var scan = copyCard("B")
        scan.sameAs = "A"
        let earlier = copyCard("A")
        func review(_ b: Card, _ a: Card, _ revision: Int = 1, choices: [String] = []) -> CopyReview {
            CopyReview(b, earlier: a, client: api, scanVersion: revision, earlierVersion: 1, candidates: choices)
        }
        let pair = review(scan, earlier)
        var faces = CopyReview.Faces()
        for id in ["A", "B"] {
            for side in RepairSide.allCases {
                #expect(!faces.canConfirm(pair))
                faces.show(pair, cardID: id, side: side, available: true)
                faces.show(pair, cardID: id, side: side, available: true)
            }
        }
        #expect(faces.canConfirm(pair))
        #expect(faces.confirm(pair, physicallyVerified: false) == nil)
        #expect(faces.confirm(pair, physicallyVerified: true)?.review == pair)
        for id in ["A", "B"] {
            for side in RepairSide.allCases {
                faces.show(pair, cardID: id, side: side, available: false)
                faces.show(pair, cardID: "C", side: side, available: true)
                #expect(faces.confirm(pair, physicallyVerified: true) == nil)
                faces.show(pair, cardID: id, side: side, available: true)
            }
        }
        let fresh = review(scan, earlier, 2)
        #expect(fresh != pair && !faces.canConfirm(fresh))
        faces.show(fresh, cardID: scan.id, side: .front, available: true)
        #expect(!faces.canConfirm(pair) && !faces.canConfirm(fresh))
        for change: (inout Card) -> Void in [
            { $0.editVersion = nil }, { $0.editVersion = "" }, { $0.frontFile = "" }, { $0.backFile = " " },
            { $0.backFile = $0.frontFile }, { $0.rescanBlocked = "Same physical pass" },
            { $0.cardCode = "" }, { $0.cardCode = "another" }, { $0.duplicate = "rescan" }
        ] {
            var b = scan, a = earlier
            change(&b)
            change(&a)
            #expect(review(b, earlier).linkIssue != nil)
            #expect(review(scan, a).linkIssue != nil)
        }
        var pending = scan
        pending.secondLook = "review"
        #expect(review(pending, earlier, choices: ["X"]).linkIssue != nil)
        #expect(review(pending, earlier, choices: ["X", "A"]).linkIssue == nil)
        #expect(review(scan, copyCard("D")).linkIssue != nil)
        var unknown = earlier
        unknown.cardCode = ""
        scan.cardCode = ""
        #expect(review(scan, unknown).linkIssue != nil)
        scan.cardCode = "  "
        unknown.cardCode = scan.cardCode
        #expect(review(scan, unknown).linkIssue != nil)
    }

    @Test("File reuse is a clue, never a replacement for the comparison target or a release of a server hold")
    func copyReviewProjection() throws {
        let api = APIClient(baseURL: URL(string: "http://library.test")!, libraryKey: "abc")
        let base = #"{"card_id":"B","same_as":"A","front_file":"bf","back_file":"bb","card_code":"C","edit_version":"b""#
        func scan(_ fields: String) throws -> Card {
            try JSONDecoder().decode(Card.self, from: Data((base + fields + "}").utf8))
        }
        let plain = try scan("")
        #expect(plain.repeatedFileNotice == nil && plain.rescanBlocked == nil)
        let different = try scan(#","same_files_as":"D""#)
        let warning = try #require(different.repeatedFileNotice)
        #expect(warning.contains("D") && warning.contains("A") && warning.contains("all three"))
        #expect(different.sameAs == "A")
        #expect(try scan(#","same_files_as":"A""#).repeatedFileNotice?.contains("all three") == false)
        let earlier = copyCard("A")
        let proof = try reviewedCopy(different, earlier, on: api)
        #expect(proof.review.earlier.id == "A")
        for block in [#""Different cards in one pass.""#, "false", "1", "null", "[]"] {
            let held = try scan(",\"same_files_as\":\"D\",\"rescan_blocked\":" + block)
            let reopened = try JSONDecoder().decode(Card.self, from: JSONEncoder().encode(held))
            #expect(held == reopened && reopened.repeatedFileNotice == warning)
            let pair = CopyReview(reopened, earlier: earlier, client: api, scanVersion: 0, earlierVersion: 0, candidates: [])
            #expect(pair.linkIssue?.isEmpty == false)
            #expect(pair.linkIssue == reopened.rescanBlocked)
        }
    }

    @Test("A reviewed pair cannot authorize another target, connection, version, bulk link or implicit undo")
    func copyReviewRequests() async throws {
        let seen = RequestLog()
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [MockURLProtocol.self]
        let session = URLSession(configuration: config)
        let url = URL(string: "http://library.test")!
        let api = APIClient(baseURL: url, session: session, libraryKey: "abc")
        let switched = APIClient(baseURL: url, session: session, libraryKey: "abc")
        MockURLProtocol.handler = { request in
            let url = request.url!
            seen.record(path: url.path, query: "", body: MockURLProtocol.bodyData(of: request))
            let body = #"{"card_id":"B","changed":1,"linked":false,"activity_id":"undo-id"}"#
            return (HTTPURLResponse(url: url, statusCode: 200, httpVersion: nil, headerFields: nil)!, Data(body.utf8))
        }
        defer { MockURLProtocol.handler = nil }
        let earlier = copyCard("A")
        var scan = copyCard("B")
        scan.sameAs = earlier.id
        scan.sameFilesAs = "D"
        let proof = try reviewedCopy(scan, earlier, on: api)
        let group = try #require(DuplicateSelection(cards: [scan], source: "here", libraryKey: "abc"))
        await #expect(throws: APIError.self) { try await api.decideDuplicates(group, duplicate: "rescan") }
        await #expect(throws: APIError.self) { try await api.compareDuplicate(scan, with: earlier, sameCopy: true) }
        for action in ["copy", "rescan"] {
            await #expect(throws: APIError.self) {
                try await api.updateCard("B", changes: ["duplicate": action], version: "b")
            }
        }
        await #expect(throws: APIError.self) { try await api.updateCard("B", changes: ["duplicate": ""]) }
        await #expect(throws: APIError.self) {
            try await api.updateCard("B", changes: ["duplicate": "", "player": "Changed"], version: "new")
        }
        await #expect(throws: APIError.self) {
            try await switched.compareDuplicate(scan, with: earlier, sameCopy: true, approval: proof)
        }
        for change: (inout Card) -> Void in [
            { $0.editVersion = "newer" }, { $0.imageRevision = "newer" }, { $0.backFile = "changed.jpg" },
            { $0.rescanBlocked = "Different physical cards" }, { $0.duplicate = "copy" }, { $0.sameFilesAs = "X" }
        ] {
            var new = scan, old = earlier
            change(&new)
            change(&old)
            await #expect(throws: APIError.self) {
                try await api.compareDuplicate(new, with: earlier, sameCopy: true, approval: proof)
            }
            await #expect(throws: APIError.self) {
                try await api.compareDuplicate(scan, with: old, sameCopy: true, approval: proof)
            }
        }
        var pending = scan
        pending.secondLook = "review"
        let match = try reviewedCopy(pending, earlier, on: api, candidates: ["A", "D"])
        await #expect(throws: APIError.self) {
            try await api.resolveRescan(pending, original: copyCard("D"), approval: match)
        }
        await #expect(throws: APIError.self) { try await api.resolveRescan(pending, original: nil, approval: match) }
        await #expect(throws: APIError.self) {
            try await api.compareDuplicate(scan, with: earlier, sameCopy: false, approval: proof)
        }
        for path in ["/api/duplicates/confirm", "/api/rescans/match", "/api/card/B"] {
            #expect(seen.last(path: path) == nil)
        }

        scan.backFile = ""
        scan.rescanBlocked = "Different cards in one pass"
        let copies = try await api.compareDuplicate(scan, with: earlier, sameCopy: false)
        #expect(copies.activityID == "undo-id")
        let sent = try #require(seen.last(path: "/api/duplicates/confirm")?.json)
        #expect(sent["duplicate"] as? String == "copy")
        #expect(sent["comparison"] as? [String: String] == ["A": "version-A"])
        #expect(sent["_versions"] as? [String: String] == ["B": "version-B"])
        pending.rescanBlocked = scan.rescanBlocked
        let kept = try await api.resolveRescan(pending, original: nil)
        #expect(!kept.linked && kept.activityID == "undo-id")
        let separate = try #require(seen.last(path: "/api/rescans/match")?.json)
        #expect(separate["decision"] as? String == "separate" && separate["target_id"] == nil)
        #expect(separate["_versions"] as? [String: String] == ["B": "version-B"])
        _ = try await api.updateCard("B", changes: ["duplicate": ""], version: "b-new")
        #expect(seen.last(path: "/api/card/B")?.json as? [String: String] == ["duplicate": "", "_version": "b-new"])
        #expect(seen.last(path: "/api/ping") == nil)
    }

    @Test("Comparison rejects old thumbnails, changed face versions, withdrawn targets and stale libraries")
    @MainActor func copyReviewStore() async throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        let suite = "CardGradingKitTests.\(UUID())"
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer {
            MockURLProtocol.handler = nil
            defaults.removePersistentDomain(forName: suite)
            try? FileManager.default.removeItem(at: dir)
        }
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [MockURLProtocol.self]
        let cache = OfflineCache(directory: dir.appendingPathComponent("cache"))
        let store = AppStore(defaultServerURL: "http://library.test:8765", cache: cache,
                             guideStore: OfflineGuideStore(directory: dir.appendingPathComponent("guide")),
                             uploadQueue: UploadQueue(directory: dir.appendingPathComponent("queue")),
                             userDefaults: defaults, session: URLSession(configuration: config))
        let fixture = """
        {"library":"first","home":{"source":{"key":"abc","label":"Mac","host":"Office","name":"first"},
         "tasks":[],"recent":[],"batch":"one","boxes":[]},"cards":[],
         "rescan_center":[{"card_id":"B","kind":"match","priority":-1,"pulled":false,"requested":false,
         "locations":[],"target_id":"A","reason":"Compare scans","candidates":["A","D"]}]}
        """
        store.state = try JSONDecoder().decode(AppState.self, from: Data(fixture.utf8))
        let earlier = copyCard("A")
        var pending = copyCard("B")
        pending.secondLook = "review"
        store.state.cards = [earlier, pending, copyCard("D")]
        store.connectionStatus = .online
        let api = try #require(store.client)
        let pair = try #require(store.copyReview(pending, earlier: earlier))
        #expect(pair.linkIssue == nil)
        try store.checkCopyReview(pair, using: api)

        for id in ["A", "B"] {
            let shared = """
            {"confirmed":0,"items":[{"card_id":"\(id)","version":"v","status":"review","read":false,
             "can_read":false,"shared_image":false,"shared_faces":"A front · B back"}]}
            """
            store.state.identityQueue = try JSONDecoder().decode(IdentityQueue.self, from: Data(shared.utf8))
            #expect(store.sharedImageIssue(for: id) != nil)
            #expect(store.reviewableIdentity(for: id) == nil)
            let held = try #require(store.copyReview(pending, earlier: earlier))
            #expect(held != pair)
            #expect(held.linkIssue?.contains("Restore separate images") == true)
            #expect(throws: APIError.self) { try store.checkCopyReview(pair, using: api) }
        }
        let unshared = """
        {"confirmed":0,"items":[
         {"card_id":"A","version":"v","status":"review","read":false,"can_read":true},
         {"card_id":"B","version":"v","status":"review","read":false,"can_read":true}]}
        """
        store.state.identityQueue = try JSONDecoder().decode(IdentityQueue.self, from: Data(unshared.utf8))
        #expect(store.reviewableIdentity(for: "A")?.id == "A")
        #expect(store.reviewableIdentity(for: "B") == nil)
        let alert = """
        "inbox":{"items":[{"card_id":"A","target_id":"","version":"v","reason":"Pair","kind":"pair",
         "later":false,"shared_image":true,"shared_faces":"A front · C back"}],
         "identified":0,"opportunities":[],"resume":"","resume_version":""},
        """
        var changedHome = try JSONDecoder().decode(AppState.self, from: Data(fixture.replacingOccurrences(
            of: "\"source\":", with: alert + "\"source\":").utf8))
        swap(&store.state.home, &changedHome.home)
        #expect(store.reviewableIdentity(for: "A") == nil)
        let conflict = try #require(store.copyReview(pending, earlier: earlier))
        #expect(conflict.linkIssue?.contains("A front · C back") == true)
        #expect(throws: APIError.self) { try store.checkCopyReview(pair, using: api) }
        swap(&store.state.home, &changedHome.home)
        #expect(store.reviewableIdentity(for: "A")?.id == "A")
        store.state.identityQueue = nil
        try store.checkCopyReview(pair, using: api)

        let path = pending.backFile
        await cache.saveImage(Data([5]), etag: "stale", relativePath: store.imageCacheKey(path), width: 1080)
        MockURLProtocol.handler = { request in
            let url = request.url!
            #expect(url.path == "/image/" + path)
            return (HTTPURLResponse(url: url, statusCode: 404, httpVersion: nil, headerFields: nil)!, Data())
        }
        let ordinary = await store.loadImageData(relativePath: path, width: 1080)
        let failed = await store.loadImageData(relativePath: path, width: 1080, requireCurrent: true)
        #expect(ordinary == Data([5]) && failed == nil)
        MockURLProtocol.handler = { request in
            let url = request.url!
            #expect(url.path == "/image/" + path)
            #expect(request.value(forHTTPHeaderField: "If-None-Match") == nil)
            return (HTTPURLResponse(url: url, statusCode: 200, httpVersion: nil, headerFields: nil)!, Data([6]))
        }
        let live = await store.loadImageData(relativePath: path, width: 1080, requireCurrent: true)
        #expect(live == Data([6]))
        var faces = CopyReview.Faces()
        for id in [pending.id, earlier.id] {
            for side in RepairSide.allCases { faces.show(pair, cardID: id, side: side, available: true) }
        }
        let approval = try #require(faces.confirm(pair, physicallyVerified: true))
        store.imageVersions[earlier.id] = 1
        #expect(throws: APIError.self) { try store.checkCopyReview(pair, using: api) }
        MockURLProtocol.handler = { request in
            let url = request.url!
            #expect(url.path == "/api/ping" && request.httpMethod == "GET")
            let ping = #"{"ok":true,"app":"card-grading","library_key":"abc","rescan_positions_v1":true}"#
            return (HTTPURLResponse(url: url, statusCode: 200, httpVersion: nil, headerFields: nil)!, Data(ping.utf8))
        }
        do {
            _ = try await api.resolveRescan(pending, original: earlier, approval: approval)
            Issue.record("The capability check must not revive a stale face approval.")
        } catch APIError.httpError(let status, _) { #expect(status == 409) }
        let revised = try #require(store.copyReview(pending, earlier: earlier))
        try store.checkCopyReview(revised, using: api)
        store.state.rescanCenter = []
        #expect(throws: APIError.self) { try store.checkCopyReview(revised, using: api) }
        #expect(store.copyReview(pending, earlier: earlier)?.linkIssue != nil)
        store.state.cards[0].editVersion = "new"
        #expect(store.copyReview(pending, earlier: earlier) == nil)
        store.state.cards[0] = earlier
        let beforeSwitch = try #require(store.copyReview(pending, earlier: earlier))
        store.state.library = "other"
        #expect(throws: APIError.self) { try store.checkCopyReview(beforeSwitch, using: api) }
        store.state.library = "first"
        #expect(throws: APIError.self) { try store.checkCopyReview(beforeSwitch, using: api) }
        store.connectionStatus = .connecting
        #expect(store.copyReview(pending, earlier: earlier) == nil)
        let unavailable = await store.loadImageData(relativePath: path, width: 1080, requireCurrent: true)
        #expect(unavailable == nil)
    }

    @Test("A mistaken attestation cannot publish a link or pending request through an older server")
    func copyReviewServerPreflight() async throws {
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [MockURLProtocol.self]
        let api = APIClient(baseURL: URL(string: "http://library.test")!, session: URLSession(configuration: config),
                            libraryKey: "abc")
        var scan = copyCard("B")
        scan.sameAs = "A"
        let earlier = copyCard("A")
        let direct = try reviewedCopy(scan, earlier, on: api)
        var pending = scan
        pending.secondLook = "review"
        let explicit = try reviewedCopy(pending, earlier, on: api, candidates: ["A"])
        defer { MockURLProtocol.handler = nil }
        let legacy = #"{"ok":true,"app":"card-grading","library_key":"abc","reviewed_rescans":true"#
        let valid = legacy + #","rescan_positions_v1":true}"#
        let replies = [legacy + "}", valid.replacingOccurrences(of: "abc", with: "other"),
                       valid.replacingOccurrences(of: "card-grading", with: "other"),
                       valid.replacingOccurrences(of: #""ok":true"#, with: #""ok":false"#)]
            + ["false", "1", "null", #""true""#, "[]", "{}"].map { legacy + #","rescan_positions_v1":\#($0)}"# }
        for reply in replies {
            let seen = RequestLog()
            MockURLProtocol.handler = { request in
                let url = request.url!
                seen.record(path: url.path, query: "", body: Data())
                #expect(url.path == "/api/ping" && request.httpMethod == "GET")
                #expect(request.cachePolicy == .reloadIgnoringLocalCacheData)
                #expect(request.value(forHTTPHeaderField: "Cache-Control") == "no-cache")
                return (HTTPURLResponse(url: url, statusCode: 200, httpVersion: nil, headerFields: nil)!, Data(reply.utf8))
            }
            do {
                _ = try await api.compareDuplicate(scan, with: earlier, sameCopy: true, approval: direct)
                Issue.record("Unverified server accepted a copy link")
            } catch APIError.httpError(let status, let message) {
                #expect(status == 412 && message.contains("Update") && message.contains("separate"))
            }
            await #expect(throws: APIError.self) {
                try await api.resolveRescan(pending, original: earlier, approval: explicit)
            }
            #expect(seen.last(path: "/api/ping") != nil)
            #expect(seen.last(path: "/api/rescans/match") == nil && seen.last(path: "/api/duplicates/confirm") == nil)
        }
        for displaced in ["/api/ping", "/api/duplicates/confirm"] {
            let seen = RequestLog()
            MockURLProtocol.handler = { request in
                let url = request.url!
                seen.record(path: url.path, query: "", body: Data())
                let actual = url.path == displaced ? URL(string: "http://other.test" + url.path)! : url
                let body = url.path == "/api/ping" ? valid : #"{"changed":1}"#
                return (HTTPURLResponse(url: actual, statusCode: 200, httpVersion: nil, headerFields: nil)!, Data(body.utf8))
            }
            await #expect(throws: APIError.self) {
                try await api.compareDuplicate(scan, with: earlier, sameCopy: true, approval: direct)
            }
            #expect((seen.last(path: "/api/duplicates/confirm") == nil) == (displaced == "/api/ping"))
        }
    }

    @Test("Storage, reviews and copy decisions send their displayed versions and library")
    func organizationRequests() async throws {
        let seen = RequestLog()
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [MockURLProtocol.self]
        let client = APIClient(baseURL: URL(string: "http://library.test")!, session: URLSession(configuration: config),
                               libraryKey: "abc")
        MockURLProtocol.handler = { request in
            let url = request.url!
            if url.path == "/api/ping" {
                let ping = #"{"ok":true,"app":"card-grading","library_key":"abc","rescan_positions_v1":true}"#
                return (HTTPURLResponse(url: url, statusCode: 200, httpVersion: nil, headerFields: nil)!, Data(ping.utf8))
            }
            let key = request.value(forHTTPHeaderField: "X-Card-Library")
            #expect(key == "abc")
            seen.record(path: url.path, query: "", body: MockURLProtocol.bodyData(of: request))
            let reply = #"{"changed":1,"card_id":"B","linked":true,"activity_id":"event"}"#
            return (HTTPURLResponse(url: url, statusCode: 200, httpVersion: nil, headerFields: nil)!, Data(reply.utf8))
        }
        defer { MockURLProtocol.handler = nil }
        var original = Card(cardId: "A")
        original.editVersion = "a1"
        var scan = Card(cardId: "B")
        scan.sameAs = "A"
        scan.editVersion = "b2"
        let item = try JSONDecoder().decode(ReviewItem.self, from: Data(
            #"{"card_id":"B","kind":"duplicate","target_id":"A","reason":"Compare","version":"work","later":false}"#.utf8))
        try await client.pauseReview(loadID: "import", version: "prior")
        #expect(seen.last(path: "/api/inbox")?.json as? [String: String] == [
            "action":"pause", "load_id":"import", "version":"prior", "library_key":"abc"])
        try await client.pauseReview(loadID: "import", version: "prior", group: "duplicate", cardID: "B")
        let bookmark = try #require(seen.last(path: "/api/inbox")?.json)
        #expect(bookmark["card_id"] as? String == "B" && bookmark["group"] as? String == "duplicate")
        _ = try await client.toggleLater(item)
        #expect(seen.last(path: "/api/inbox")?.json as? [String: String] == [
            "action":"later", "card_id":"B", "version":"work", "library_key":"abc"])
        await #expect(throws: APIError.self) { try await client.compareDuplicate(scan, with: original, sameCopy: true) }
        #expect(seen.last(path: "/api/duplicates/confirm") == nil)
        original.frontFile = "af"; original.backFile = "ab"; original.cardCode = "C"
        scan.frontFile = "bf"; scan.backFile = "bb"; scan.cardCode = "C"
        let approval = try reviewedCopy(scan, original, on: client)
        let copy = try await client.compareDuplicate(scan, with: original, sameCopy: true, approval: approval)
        #expect(copy.activityID == "event")
        let comparison = try #require(seen.last(path: "/api/duplicates/confirm")?.json)
        #expect(comparison["_versions"] as? [String: String] == ["B":"b2"])
        #expect(comparison["comparison"] as? [String: String] == ["A":"a1"])
        #expect(comparison["duplicate"] as? String == "rescan")
        await #expect(throws: APIError.self) { try await client.resolveRescan(scan, original: original) }
        #expect(seen.last(path: "/api/rescans/match") == nil)
        var pending = scan
        pending.secondLook = "review"
        let match = try reviewedCopy(pending, original, on: client, candidates: [original.id])
        let matched = try await client.resolveRescan(pending, original: original, approval: match)
        #expect(matched.activityID == "event")
        #expect(seen.last(path: "/api/rescans/match")?.json["_versions"] as? [String: String] == ["B":"b2","A":"a1"])
        var draft = StorageDestination()
        draft.inBinder = true
        draft.binder = "Summer"
        draft.slot = "8"
        _ = try await client.moveCards([scan, original], to: draft)
        let saved = try #require(seen.last(path: "/api/storage/move")?.json)
        #expect(saved["card_ids"] as? [String] == ["B","A"])
        #expect(saved["location"] as? [String: String] == draft.fields)
        #expect(saved["_versions"] as? [String: String] == ["B":"b2","A":"a1"])
        let entry = try JSONDecoder().decode(PullEntry.self, from: Data(
            #"{"card_id":"B","kinds":["review","aside"],"state":"waiting","version":"pick"}"#.utf8))
        let action = try await client.changePull(.pull, card: scan, entry: entry)
        #expect(action.activityID == "event")
        let pull = try #require(seen.last(path: "/api/storage/pull")?.json)
        #expect(pull["version"] as? String == "pick" && pull["kinds"] as? [String] == ["review","aside"])
        #expect(pull["library_key"] as? String == "abc" && pull["action"] as? String == "pull")
        await #expect(throws: APIError.self) { try await client.changePull(.pull, card: original, entry: entry) }
        await #expect(throws: APIError.self) { try await client.moveCards([scan, scan], to: draft) }
    }

    @Test("A rejected edit reloads saved values and a deliberate retry touches only the edited fields")
    @MainActor func editConflict() async throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        let suite = "CardGradingKitTests.\(UUID())"
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer {
            MockURLProtocol.handler = nil
            defaults.removePersistentDomain(forName: suite)
            try? FileManager.default.removeItem(at: dir)
        }
        let seen = RequestLog()
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [MockURLProtocol.self]
        let session = URLSession(configuration: config)
        let store = AppStore(defaultServerURL: "http://library.test", cache: OfflineCache(directory: dir),
                             uploadQueue: UploadQueue(directory: dir.appendingPathComponent("captures")),
                             userDefaults: defaults, session: session)
        store.state = try JSONDecoder().decode(AppState.self, from: Data(
            #"{"library":"cards","cards":[{"card_id":"A","value":"","edit_version":"v1"}]}"#.utf8))
        store.connectionStatus = .online
        MockURLProtocol.handler = { request in
            let url = request.url!
            let data = MockURLProtocol.bodyData(of: request)
            seen.record(path: url.path, query: "", body: data)
            let version = seen.last(path: "/api/card/A")?.json["_version"] as? String
            let rejected = url.path == "/api/card/A" && version != "v2"
            let status = rejected ? 409 : 200
            let saved = #"{"card_id":"A","note":"added elsewhere","value":"28.11","edit_version":"v2"}"#
            let updated = #"{"card_id":"A","note":"added elsewhere","value":"17.28","edit_version":"v3","activity_id":"edit"}"#
            let body: String
            if url.path == "/api/state" {
                body = #"{"library":"cards","cards":[\#(version == "v2" ? updated : saved)]}"#
            } else {
                body = rejected ? #"{"error":"Card changed"}"# : updated
            }
            return (HTTPURLResponse(url: url, statusCode: status, httpVersion: nil, headerFields: nil)!, Data(body.utf8))
        }
        let draft = ["value": "17.28"]
        let failed = await store.updateCard("A", changes: draft, version: "v1")
        #expect(!failed && store.card(withId: "A")?.value == "28.11")
        #expect(store.card(withId: "A")?.editVersion == "v2" && store.toastUndoID == nil)
        let retry = await store.updateCard("A", changes: draft, version: store.card(withId: "A")?.editVersion)
        #expect(retry && store.toastUndoID == "edit" && store.card(withId: "A")?.note == "added elsewhere")
        #expect(store.card(withId: "A")?.value == "17.28")
        #expect(seen.last(path: "/api/card/A")?.json as? [String: String] == ["value": "17.28", "_version": "v2"])
    }

    @Test("Quick Review applies only shown marks and the PSA queue uses the exact draft")
    func collectorRequests() async throws {
        let seen = RequestLog()
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [MockURLProtocol.self]
        let client = APIClient(baseURL: URL(string: "http://library.test")!, session: URLSession(configuration: config),
                               libraryKey: "home")
        let quick = """
        {"load_id":"first","version":"group","items":[
          {"card_id":"A","version":"face","year":"1971","brand":"TOPPS","player":"BOB HEISE",
           "card_number":"691","front_name":"BOB HEISE","printed_number":"691","ungraded":"3.29","choice":"confirm"},
          {"card_id":"B","version":"b","year":"1971","brand":"TOPPS","player":"BOB MOOSE",
           "card_number":"690","front_name":"BOB MOOSE","printed_number":"690","ungraded":"2.75","choice":""}]}
        """
        let grading = """
        {"activity_id":"","version":"draft","fee":2500,"target":5000,"items":[{
          "card_id":"A","edit_version":"a","group":"ready","in_focus":true,"reason":"Checked","queued":false,
          "raw":329,"cost":3100,"gain":9900,"target_grade":8,"break_even":7,"copies":null,
          "ladder":[{"grade":7,"price":null,"net":null,"gain":null,"above_limit":false}],
          "inspection":{"checks":{"edges":"ok"},"note":"","stale":false}}],
          "plan":{"ids":["A"],"proposed":[],"changed":[],"blocked":[],"can_queue":true,
          "budget":3100,"total":3100,"fees":2500,"shipping":499,"insurance":101,"remaining":0,"gain":9300},
          "outcomes":{"high":0,"low":0,"exact":0,"recurring":[],"comparisons":[]}}
        """
        MockURLProtocol.handler = { request in
            let url = request.url!
            seen.record(path: url.path, query: "", body: MockURLProtocol.bodyData(of: request))
            #expect(request.value(forHTTPHeaderField: "X-Card-Library") == "home")
            let body = switch url.path {
            case "/api/quick-review": quick
            case "/api/quick-review/scans":
                #"{"front":{"jpeg":"YQ==","box":{"x":0.5,"y":0.2,"width":0.2,"height":0.1}},"back":{"jpeg":"Yg==","box":null}}"#
            default: grading
            }
            return (HTTPURLResponse(url: url, statusCode: 200, httpVersion: nil, headerFields: nil)!, Data(body.utf8))
        }
        defer { MockURLProtocol.handler = nil }
        let group = try await client.quickReview(.start(size: 25, loadID: "first"))
        #expect(seen.last(path: "/api/quick-review")?.json["size"] as? Int == 25)
        #expect(group.next(after: 0) == 1 && group.next(after: 1) == 1)
        let scans = try await client.quickScans(group.items[0])
        #expect(scans.front.box?.x == 0.5 && scans.back.jpeg == Data("b".utf8))
        #expect(seen.last(path: "/api/quick-review/scans")?.json["version"] as? String == "face")
        await #expect(throws: APIError.self) { try await client.quickReview(.mark("C", .confirm), session: group) }
        _ = try await client.quickReview(.finish, session: group)
        let sent = try #require(seen.last(path: "/api/quick-review")?.json)
        #expect(sent["choices"] as? [String: String] == ["A":"confirm"])
        #expect(sent["version"] as? String == "group" && sent["library_key"] as? String == "home")
        for invalid in ["", "-4", "0.005", "3e2", "1,200.00", "1000000", "NaN"] {
            #expect(GradeDraft.cents(invalid) == nil)
        }
        #expect(GradeDraft.cents("0.01") == 1 && GradeDraft.cents("3,5") == 350 && GradeDraft.cents(".1") == 10)
        let board = try await client.gradingCenter(.open)
        #expect(board.decision("A")?.matches("focus") == true && board.items[0].ladder[0].gain == nil)
        _ = try await client.gradingCenter(.inspect("A", checks: ["gloss": "issue"], note: "Corner"), shown: board)
        #expect(seen.last(path: "/api/grading-center")?.json["checks"] as? [String: String] == ["gloss":"issue"])
        await #expect(throws: APIError.self) { try await client.gradingCenter(.queue(["B"]), shown: board) }
        _ = try await client.gradingCenter(.queue(["A"]), shown: board)
        let queue = try #require(seen.last(path: "/api/grading-center")?.json)
        #expect(queue["version"] as? String == "draft" && queue["confirmed"] as? Bool == true)
        #expect(queue["card_ids"] as? [String] == ["A"] && queue["library_key"] as? String == "home")
    }

    @Test("Repair requires the reviewed photos, both versions and the collector's approval")
    func repairAndRecover() async throws {
        let seen = RequestLog()
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [MockURLProtocol.self]
        let api = APIClient(baseURL: URL(string: "http://library.test")!, session: URLSession(configuration: config))
        let scan = #"{"card_id":"A","version":"a1","manual":false,"front_name":"","back_name":"","number":"","warning":"","place":1,"total":2,"front_rotation":0,"back_rotation":0}"#
        let other = scan.replacingOccurrences(of: "\"A\"", with: "\"B\"").replacingOccurrences(of: "a1", with: "b1")
        MockURLProtocol.handler = { request in
            let url = request.url!
            seen.record(path: url.path, query: url.query ?? "", body: MockURLProtocol.bodyData(of: request))
            let body: String
            switch url.path {
            case "/api/repairs":
                body = #"{"card":\#(scan),"neighbors":[\#(other)],"issues":[],"previous":"","next":""}"#
            case "/api/repairs/preview":
                body = #"{"preview":"verified-pixels","checks":[{"card_id":"A","issues":[]},{"card_id":"B","issues":[]}]}"#
            case "/api/repairs/apply":
                body = #"{"activity_id":"change","card_ids":["A","B"],"manual":[],"needs_read":[]}"#
            case "/api/repairs/dismiss":
                body = #"{"activity_id":"dismissal","card_ids":["A"],"manual":[],"needs_read":[],"reviewed":true}"#
            case "/api/activity/undo":
                body = #"{"id":"reversal","card_id":"A","restored":false}"#
            case "/api/activity":
                body = #"{"items":[],"more":false}"#
            case "/api/card/A/delete":
                body = #"{"deleted":"A","activity_id":"removal"}"#
            default: body = #"{"card_id":"A","edit_version":"a2","activity_id":"edit"}"#
            }
            return (HTTPURLResponse(url: url, statusCode: 200, httpVersion: nil, headerFields: nil)!, Data(body.utf8))
        }
        defer { MockURLProtocol.handler = nil }
        let cards = try await api.repairDetail("A", around: "B")
        #expect(seen.last(path: "/api/repairs")?.query.contains("around=B") == true)
        #expect(try await api.dismissQualityReminder(cards.card).reviewed == true)
        #expect(seen.last(path: "/api/repairs/dismiss")?.json as? [String: String] == ["version": "a1", "card_id": "A"])
        let request = RepairRequest(card: cards.card, side: .back, source: .exchange(try #require(cards.neighbors.first)))
        let preview = try await api.previewRepair(request)
        await #expect(throws: APIError.self) { try await api.applyRepair(request, preview: preview, verified: false) }
        let different = RepairRequest(card: cards.card, side: .back, source: .replacement(Data([2, 3])))
        await #expect(throws: APIError.self) { try await api.applyRepair(different, preview: preview, verified: true) }
        #expect(seen.last(path: "/api/repairs/apply") == nil)
        let home = APIClient(baseURL: api.baseURL, session: URLSession(configuration: config), libraryKey: "home")
        let plan = try JSONDecoder().decode(RepairSuggestion.self, from: Data("""
        {"title":"Exchange backs","reason":"Check both","key":"plan","missing_id":"","displaced_id":"","moves":[
          {"target":\(scan),"source_id":"B","reason":"Matched","player":"A","year":"1971","brand":"TOPPS","number":"1","ungraded":"1.50"},
          {"target":\(other),"source_id":"A","reason":"Matched","player":"B","year":"1971","brand":"TOPPS","number":"2","ungraded":""}]}
        """.utf8))
        let group = RepairRequest(card: cards.card, side: .back, source: .suggested(plan, photo: nil))
        #expect(group.scans.map(\.id) == ["A", "B"])
        #expect(group.original(for: group.scans[0], side: .front)?.id == "A")
        #expect(group.original(for: group.scans[0], side: .back)?.id == "B")
        await #expect(throws: APIError.self) {
            try await home.applyRepair(group, preview: preview, verified: true, checkedIDs: ["A"])
        }
        #expect(seen.last(path: "/api/repairs/apply") == nil)
        _ = try await home.applyRepair(group, preview: preview, verified: true, checkedIDs: ["B", "A"])
        let verified = try #require(seen.last(path: "/api/repairs/apply")?.json)
        #expect(verified["plan"] as? String == "plan" && verified["checked_ids"] as? [String] == ["A","B"])
        #expect(verified["library_key"] as? String == "home" && verified["other_id"] == nil)
        var reading = DeviceCardReading(cardNumber: "691", player: "BOB HEISE", backRotationCW: 90)
        reading.evidence = FaceEvidence(front: "BOB HEISE", number: "691")
        let result = try await api.applyRepair(request, preview: preview, verified: true, readings: ["A": reading])
        let sent = try #require(seen.last(path: "/api/repairs/apply")?.json)
        #expect(sent["version"] as? String == "a1" && sent["other_version"] as? String == "b1")
        #expect(sent["preview"] as? String == "verified-pixels" && sent["verified"] as? Bool == true)
        #expect(sent["side"] as? String == "back" && sent["other_id"] as? String == "B")
        let proof = try #require((sent["readings"] as? [String: [String: Any]])?["A"])
        #expect(proof["back_rotation"] as? Int == 90)
        let read = try #require(proof["reading"] as? [String: Any])
        #expect((read["evidence"] as? [String: Any])?["front"] as? String == "BOB HEISE")
        #expect(try await api.undoChange(result.activityID).cardID == "A")
        #expect(seen.last(path: "/api/activity/undo")?.json["id"] as? String == "change")
        let edit = try await api.updateCard("A", changes: ["value": "12"], version: "a1")
        #expect(edit.activityID == "edit" && seen.last(path: "/api/card/A")?.json["_version"] as? String == "a1")
        let deleted = try await api.deleteCard("A", version: edit.editVersion)
        #expect(deleted.activityID == "removal" && seen.last(path: "/api/card/A/delete")?.json["_version"] as? String == "a2")
        _ = try await api.changes(cardID: "A", deleted: true, before: 24)
        let query = try #require(seen.last(path: "/api/activity")?.query)
        #expect(query.contains("deleted=1") && query.contains("card_id=A") && query.contains("before=24"))
    }

    @Test("Photographs are checked before upload and feeder decisions are scoped to the current load")
    func reviewBeforeAdding() async throws {
        let seen = RequestLog()
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [MockURLProtocol.self]
        let api = APIClient(baseURL: URL(string: "http://library.test")!, session: URLSession(configuration: config))
        let items = #"[{"index":1,"issues":[{"code":"blur","side":"back","title":"Soft detail","advice":"Check the back","card_id":""}]}]"#
        MockURLProtocol.handler = { request in
            let url = request.url!
            seen.record(path: url.path, query: url.query ?? "", body: MockURLProtocol.bodyData(of: request))
            let body: String
            switch url.path {
            case "/api/capture/check": body = #"{"items":\#(items)}"#
            case "/api/capture/decision": body = #"{"accepted":true}"#
            case "/api/ping":
                body = #"{"ok":true,"app":"card-grading","library_key":"A","saved_scan_routes_v1":true,"feeder_routes_v1":true,"feeder_confirmation":true}"#
            case "/api/scan/v1": body = #"{"number":1,"lane":"scan","kind":"scan","state":"running"}"#
            default:
                body = #"{"number":1,"name":"Import","state":"running","step":"review","quality_review":{"token":"current","total":1,"items":\#(items)}}"#
            }
            return (HTTPURLResponse(url: url, statusCode: 200, httpVersion: nil, headerFields: nil)!, Data(body.utf8))
        }
        defer { MockURLProtocol.handler = nil }
        let pair = CapturedCard(front: Data([1]), back: Data([2]))
        let report = try await api.checkPhotos([pair], secondLook: true)
        #expect(report.flagged.first?.issues.first?.side == "back")
        let check = try #require(seen.last(path: "/api/capture/check")?.json)
        #expect(check["second_look"] as? Bool == true)
        #expect((check["cards"] as? [[String: String]])?.first?["back"] == pair.back?.base64EncodedString())
        _ = try await api.startScan(profile: .standard, batch: "b", resolution: 300, device: "mock", fullArea: false,
                                    flip: false, singleSided: false, secondLook: false, requestID: UUID())
        _ = try await api.retryFailedScan(name: "test", batch: "b", revision: String(repeating: "a", count: 64))
        let job = try await api.startImportFolder(batch: "b", folder: "/mock", singleSided: false, secondLook: false)
        for path in ["/api/scan/v1", "/api/failed_scans/retry/v1", "/api/import"] {
            #expect(seen.last(path: path)?.json["check_before_add"] as? Bool == true)
        }
        let review = try #require(job.qualityReview)
        #expect(review.items == report.items)
        for keep in [true, false] {
            try await api.decideLoad(review, keep: keep)
            let body = try #require(seen.last(path: "/api/capture/decision")?.json)
            #expect(body["token"] as? String == "current")
            #expect(body["action"] as? String == (keep ? "keep" : "stop"))
        }
    }

    @Test("Prices for grades 1–5 survive the offline guide, edits and older library snapshots")
    func lowerGradePrices() throws {
        let json = #"{"card_id":"c","price_psa2":"4.25","price_psa4":"8.00","price_psa5":"0.00"}"#
        let card = try JSONDecoder().decode(Card.self, from: Data(json.utf8))
        #expect(card.pricePsa2 == "4.25" && card.pricePsa3.isEmpty)
        #expect(CardLogic.bestPricedGrade(card) == 4)
        var draft = CardEditDraft(card)
        draft.values.pricePsa3 = "6.50"
        #expect(draft.edits.map(\.id) == ["price_psa3"])
        let guide = try JSONDecoder().decode(GuideCard.self, from: Data(#"{"number":"1","psa3":"6.50"}"#.utf8))
        #expect(guide.hasPrice && guide.price(at: 3) == "6.50")
        #expect(guide.price(at: 2).isEmpty && guide.price(at: 0).isEmpty)
        let cached = try JSONDecoder().decode(GuideCard.self, from: JSONEncoder().encode(guide))
        #expect(cached == guide)
    }

    @Test("The exact grade comparison preserves cents, losses, missing prices and scan warnings")
    func reviewComparison() throws {
        let json = """
        {"card_id":"c","review_summary":{"source":"ai","grade":4,"recommendation":"Check the grade","reason":"",
          "comparison":{"grade":4,"raw":425,"price":1200,"fee":2500,"net":-1300,
          "gain":-1725,"break_even":2925,"above_limit":true}}}
        """
        let card = try JSONDecoder().decode(Card.self, from: Data(json.utf8))
        let quote = try #require(card.review.comparison)
        #expect(quote.grade == 4 && quote.price == 1200 && quote.aboveLimit)
        #expect(quote.net == -1300 && quote.gain == -1725 && quote.breakEven == 2925)
        let cached = try JSONDecoder().decode(Card.self, from: JSONEncoder().encode(card))
        #expect(cached.review == card.review)
        let unknown = #"{"raw":425,"fee":2500,"break_even":2925,"above_limit":false}"#
        let scan = try JSONDecoder().decode(CardReviewSummary.Comparison.self, from: Data(unknown.utf8))
        #expect(scan.grade == nil && scan.price == nil && scan.net == nil && scan.gain == nil)
    }

    @Test("A saved grade keeps its source and range, and older offline snapshots stay usable")
    func cardReviewSummary() throws {
        let json = """
        {"card_id":"box01-0001","card_number":"58","player":"ENOS CABELL","border_marks":"0.13","scan_grade":"7",
        "ai_grade":"8","review_summary":{"source":"ai","grade":8,"interval":{"low":7,"high":9,"share":0.86},
        "recommendation":"Check the grade","reason":"Check the corner."}}
        """
        var card = try JSONDecoder().decode(Card.self, from: Data(json.utf8))
        #expect(card.review.source == .ai)
        #expect(LadderRow(grade: "8").source(for: card) == .ai)
        #expect(LadderRow(grade: "8").aboveLimit(for: card))
        #expect(!LadderRow(grade: "7").aboveLimit(for: card))
        #expect(LadderRow(grade: "7", mark: "judged").source(for: card) == nil)
        #expect(card.review.interval?.label.contains("7–9") == true)
        #expect(card.borderShare?.contains("13") == true)
        let cached = try JSONDecoder().decode(Card.self, from: JSONEncoder().encode(card))
        #expect(cached.review == card.review)
        #expect(card.matchesComparison("Cabell #58"))
        #expect(!card.matchesComparison("#5"))
        #expect(Card(cardId: "b", sameAs: card.cardId).comparisonRank(to: card) == 0)
        card.reviewSummary = nil
        #expect(card.review.grade == 8 && card.review.interval == nil)
        card.aiGrade = ""
        #expect(card.review.source == .scan && card.review.grade == 7)
        card.ownGrade = "6"
        #expect(card.review.source == .owner && card.review.grade == 6)
        #expect(LadderRow(grade: "6").source(for: card) == .owner)
        #expect(LadderRow(grade: "raw").source(for: Card(cardId: "missing")) == nil)
        #expect(Card(cardId: "missing").review.grade == nil)
    }

    @Test("A rescan sets up one capture and does not overwrite the usual resolution")
    @MainActor func prepareRescan() throws {
        let suite = "CardGradingTests.\(UUID())"
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        let store = AppStore(userDefaults: defaults)
        let card = Card(cardId: "box01-0001", batch: "box01")
        store.scanResolution = 300
        store.scanSingleSided = true
        store.prepareRescan(for: Card(cardId: "protected", batch: "box01", protection: "detected"))
        #expect(store.preparedRescanID == nil && !store.scanSecondLook && store.scanSingleSided)
        store.prepareRescan(for: card)
        #expect(store.scanBatch == "box01" && store.selectedTab == .scan)
        #expect(store.scanSecondLook && !store.scanSingleSided && store.preparedRescanID == card.cardId)
        #expect(store.nextScanResolution == 600 && store.scanResolution == 300)
        store.prepareRescan(for: card)
        store.scanSecondLook = false
        #expect(store.nextScanResolution == 300 && store.preparedRescanID == nil && store.scanSingleSided)
        store.prepareRescan(for: card)
        store.scanBatch = "box02"
        #expect(!store.scanSecondLook && store.preparedRescanID == nil && store.scanSingleSided)
        store.prepareRescan(for: card)
        store.serverURLString = "http://another.local:8765"
        #expect(!store.scanSecondLook && store.nextScanResolution == 300 && store.scanSingleSided)
    }

    @Test("A prepared feeder retry stays targeted until the job succeeds or hands off saved pages")
    @MainActor func retryRescan() throws {
        let suite = "CardGradingTests.\(UUID())"
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        let store = AppStore(userDefaults: defaults)
        let card = Card(cardId: "box01-0004", batch: "box01")
        store.scanResolution = 300
        store.scanSingleSided = true
        store.prepareRescan(for: card)
        let target = try #require(store.preparedTarget)
        var job = JobStatus(number: 9, name: "Scan", state: "running", message: "", log: [], cancellable: true, lane: "scan")
        store.submittedScan(job, secondLook: true, target: target)
        #expect(store.preparedTarget == target)
        job.state = "failed"
        var state = store.state
        state.jobs = LaneJobs(scan: job, work: nil)
        store.takeLanes(of: state)
        #expect(store.preparedTarget == target && store.nextScanResolution == 600 && !store.scanSingleSided)
        job.number = 10
        job.state = "done"
        store.submittedScan(job, secondLook: true, target: target)
        #expect(store.preparedTarget == nil && store.nextScanResolution == 300 && store.scanSingleSided)
        store.prepareRescan(for: card)
        job.state = "failed"
        job.savedScan = "saved"
        store.submittedScan(job, secondLook: true, target: target)
        #expect(store.preparedTarget == nil && store.scanSingleSided)
    }

    @Test("A prepared capture retains one immutable original across relaunch and all three intake paths")
    @MainActor func rescanTarget() async throws {
        let folder = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: folder) }
        let suite = "CardGradingTests.\(UUID())"
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        let store = AppStore(uploadQueue: UploadQueue(directory: folder), userDefaults: defaults)
        let original = Card(cardId: "box01-0004", batch: "box01", scannedAt: "stamp", cardCode: "1975_310")
        store.serverURLString = "http://library.test"
        store.state.library = "/cards"
        store.state.cards = [original]
        store.prepareRescan(for: original)
        let target = try #require(store.preparedTarget)
        let draft = store.captureDraft()
        let pair = CapturedCard(front: Data([1, 2]), back: Data([3, 4]))
        do {
            try await store.keepCapture(draft, cards: [pair, pair], singleSided: false)
            Issue.record("A second card was attached to one physical copy")
        } catch UploadQueueError.invalidTarget {}
        #expect(store.preparedTarget == target)
        let saved = try await store.keepCapture(draft, cards: [pair], singleSided: false)
        store.stopUploads()
        #expect(saved && store.preparedTarget == nil && !store.scanSecondLook)
        let reopened = UploadQueue(directory: folder)
        let captures = await reopened.captures()
        let capture = try #require(captures.first)
        #expect(captures.count == 1 && capture.rescanTarget == target)
        let items = try #require(await reopened.uploadItems(for: capture))
        let seen = RequestLog()
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [MockURLProtocol.self]
        let client = APIClient(baseURL: URL(string: "http://library.test")!, session: URLSession(configuration: config))
        var ping = #"{"ok":true,"library":"/cards"}"#
        MockURLProtocol.handler = { request in
            let url = request.url!
            seen.record(path: url.path, query: "", body: MockURLProtocol.bodyData(of: request))
            let body = url.path == "/api/ping" ? ping : #"{"number":42,"state":"running","lane":"scan","kind":"scan"}"#
            return (HTTPURLResponse(url: url, statusCode: 200, httpVersion: nil, headerFields: nil)!, Data(body.utf8))
        }
        defer { MockURLProtocol.handler = nil }
        for response in [ping, #"{"targeted_rescans":true,"library":"/different"}"#] {
            ping = response
            do {
                _ = try await client.upload(capture, items: items)
                Issue.record("The wrong server accepted a selected physical card")
            } catch APIError.httpError(412, _) {}
            #expect(seen.last(path: "/api/upload") == nil)
        }
        ping = #"{"targeted_rescans":true,"library":"/cards"}"#
        _ = try await client.upload(capture, items: items)
        _ = try await client.startImportFolder(batch: "box01", folder: "/in", singleSided: false, secondLook: true, target: target)
        do {
            _ = try await client.startScan(profile: .standard, batch: "box01", resolution: 600, device: "mock", fullArea: false,
                                           flip: false, singleSided: false, secondLook: true, target: target,
                                           requestID: UUID(), rescanRevision: "current")
            Issue.record("Prepared scans still need the feeder safeguard")
        } catch APIError.httpError(412, _) {}
        #expect(seen.last(path: "/api/scan/v1") == nil)
        ping = #"{"feeder_routes_v1":true,"feeder_confirmation":true,"targeted_rescans":true,"library":"/cards"}"#
        do {
            _ = try await client.startScan(profile: .standard, batch: "box01", resolution: 600, device: "mock", fullArea: false,
                                           flip: false, singleSided: false, secondLook: true, target: target,
                                           requestID: UUID(), rescanRevision: "current")
            Issue.record("An earlier server cannot recheck a review revision")
        } catch APIError.httpError(412, _) {}
        #expect(seen.last(path: "/api/scan/v1") == nil)
        ping = #"{"feeder_routes_v1":true,"feeder_confirmation":true,"targeted_rescans":true,"reviewed_rescans":true,"library":"/cards"}"#
        _ = try await client.startScan(profile: .standard, batch: "box01", resolution: 600, device: "mock", fullArea: false,
                                       flip: false, singleSided: false, secondLook: true, target: target,
                                       requestID: UUID(), rescanRevision: "current")
        #expect(seen.last(path: "/api/scan/v1")?.json["rescan_revision"] as? String == "current")
        for path in ["/api/import", "/api/upload", "/api/scan/v1"] {
            let body = try #require(seen.last(path: path)?.json)
            #expect(body["rescan_target"] as? String == original.cardId)
            #expect(body["rescan_stamp"] as? String == original.scannedAt)
            #expect(body["rescan_code"] as? String == original.cardCode)
            #expect(body["second_look"] as? Bool == true)
        }
    }

    @Test("A guided capture stays on its own step after relaunch, even when a second device moved on")
    func guidedUpload() async throws {
        let folder = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: folder) }
        let target = RescanTarget(Card(cardId: "box01-0001", batch: "box01"), library: "/cards", step: "once")
        let pair = CapturedCard(front: Data([1, 2]), back: Data([3, 4]))
        let queue = UploadQueue(directory: folder)
        do {
            _ = try await queue.add(batch: "box01", cards: [CapturedCard(front: pair.front)], singleSided: false,
                                    secondLook: true, rescanTarget: target)
            Issue.record("A guided rescan needs both faces")
        } catch UploadQueueError.missingBack {}
        let destination = CaptureDestination.sample("http://library.test")
        let saved = try await queue.add(batch: "box01", cards: [pair], singleSided: false,
                                        secondLook: true, rescanTarget: target, destination: destination)
        let reopened = UploadQueue(directory: folder)
        let capture = try #require(await reopened.captures().first)
        #expect(capture.rescanTarget?.step == "once" && capture.id == saved.first?.id)
        let items = try #require(await reopened.uploadItems(for: capture))
        let seen = RequestLog()
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [MockURLProtocol.self]
        let api = APIClient(baseURL: URL(string: "http://library.test")!, session: URLSession(configuration: config))
        var supportsSteps = false
        MockURLProtocol.handler = { request in
            let url = request.url!
            seen.record(path: url.path, query: "", body: MockURLProtocol.bodyData(of: request))
            let body: String
            switch url.path {
            case "/api/ping":
                body = #"{"feeder_routes_v1":true,"feeder_confirmation":true,"targeted_rescans":true,"reviewed_rescans":true,"guided_rescans":\#(supportsSteps),"library":"/cards"}"#
            case "/api/scan/v1": body = #"{"number":3,"state":"running","lane":"scan","kind":"scan"}"#
            case "/api/jobs": body = #"{"scan":null,"work":null}"#
            case "/api/upload": body = #"{"error":"This session moved on."}"#
            default: body = #"{"number":3,"state":"running"}"#
            }
            let code = url.path == "/api/upload" ? 412 : 200
            return (HTTPURLResponse(url: url, statusCode: code, httpVersion: nil, headerFields: nil)!, Data(body.utf8))
        }
        defer { MockURLProtocol.handler = nil }
        do {
            _ = try await api.upload(capture, items: items)
            Issue.record("A server without session support received a guided capture")
        } catch APIError.httpError(412, _) {}
        #expect(seen.last(path: "/api/upload") == nil)
        supportsSteps = true
        _ = try await api.startScan(profile: .standard, batch: "box01", resolution: 600, device: "mock", fullArea: false, flip: false,
                                    singleSided: false, secondLook: true, target: target, requestID: UUID(), rescanRevision: "current")
        _ = try await api.startImportFolder(batch: "box01", folder: "/in", singleSided: false,
                                            secondLook: true, target: target)
        let outcome = await UploadQueueRunner.run(queue: reopened, transport: api, retryFailed: false, destination: destination)
        #expect(outcome == .finished)
        for path in ["/api/scan/v1", "/api/upload", "/api/import"] {
            #expect(seen.last(path: path)?.json["rescan_step"] as? String == "once")
        }
        let retained = try #require(await reopened.captures().first)
        #expect(!retained.failure.isEmpty && retained.rescanTarget == target)
        #expect(await reopened.uploadItems(for: retained)?.first?.back == items[0].back)
    }

    @Test("Review suggestions round-trip offline and send only the chosen identity and exact revision")
    func reviewSuggestions() async throws {
        let item = #"{"card_id":"A","read":true,"can_read":true,"check_pair":true,"status":"review","version":"v1"}"#
        let session = """
        {"step":"one","version":"v2","total":2,"done":1,"accepted":0,"aside":1,"skipped":0,"retries":1,
         "outcomes":[{"card_id":"B","action":"aside"}],
         "current":{"card_id":"A","phase":"result","reason":"Check the cut","message":"Check both sides.",
                    "old":6,"new":9,"old_front":"2","old_back":"","front":"4","back":"3","ok":false,
                    "backed":7,"jpeg_review":["back top-left"],
                    "locations":["back top-left corner"],"missing":["back top-left corner"]}}
        """
        let state = try JSONDecoder().decode(AppState.self, from: Data("""
        {"cards":[],"rescan_session":\(session),"identity_queue":{"items":[\(item)],"confirmed":4}}
        """.utf8))
        #expect(try JSONDecoder().decode(AppState.self, from: JSONEncoder().encode(state)) == state)
        #expect(state.rescanSession?.current?.ok == false && state.identityQueue?.confirmed == 4)
        #expect(state.rescanSession?.current?.backed == 7)
        #expect(state.rescanSession?.current?.jpegReview == ["back top-left"])
        #expect(state.guidedRescans)
        let beforeStart = try JSONDecoder().decode(AppState.self, from: Data(#"{"guided_rescans":true}"#.utf8))
        #expect(beforeStart.guidedRescans && beforeStart.rescanSession == nil)
        #expect(!AppState.empty.guidedRescans)
        let seen = RequestLog()
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [MockURLProtocol.self]
        let api = APIClient(baseURL: URL(string: "http://library.test")!, session: URLSession(configuration: config))
        let fields = #"{"year":"1971","brand":"TOPPS","card_number":"72","player":"STRIKEOUT LEADERS"}"#
        let detail = """
        {"card_id":"A","read":true,"can_read":true,"check_pair":true,"status":"review","version":"v1","facts":[],
         "fields":\(fields),"candidates":[{"year":"1971","brand":"TOPPS","card_number":"72",
         "player":"STRIKEOUT LEADERS","ungraded":"2.61","reasons":["Number on back"]}],"back_rotation":180}
        """
        MockURLProtocol.handler = { request in
            let url = request.url!
            seen.record(path: url.path, query: url.query ?? "", body: MockURLProtocol.bodyData(of: request))
            let body: String
            switch url.path {
            case "/api/rescans/session": body = "{\"session\":\(session)}"
            case "/api/rescans/alignment":
                body = url.query?.contains("card_id=C") == true ?
                    #"{"half_turn":["front"],"print_conflict":["back"]}"# : #"{"half_turn":["front"]}"#
            case "/api/identities": body = detail
            default: body = #"{"confirmed":true,"price":"2.61","price_note":""}"#
            }
            return (HTTPURLResponse(url: url, statusCode: 200, httpVersion: nil, headerFields: nil)!, Data(body.utf8))
        }
        defer { MockURLProtocol.handler = nil }
        let current = try await api.changeSession(.start, cardIDs: ["B", "A"])
        #expect(current == state.rescanSession)
        #expect(seen.last(path: "/api/rescans/session")?.json["card_ids"] as? [String] == ["B", "A"])
        try await api.changeSession(.aside, version: current?.version)
        #expect(seen.last(path: "/api/rescans/session")?.json["version"] as? String == "v2")
        #expect(try await api.comparisonHalfTurns(scan: "B", original: "A") == ["front"])
        #expect(try await api.compareScans(scan: "B", original: "A").printConflict == nil)
        let conflict = try await api.compareScans(scan: "C", original: "A")
        #expect(conflict.halfTurn == ["front"] && conflict.printConflict == ["back"])
        #expect(conflict.warning?.contains("disagree on the back") == true)
        let noMatch = try JSONDecoder().decode(APIClient.ScanComparison.self,
                                               from: Data(#"{"half_turn":[],"unaligned":["front"]}"#.utf8))
        #expect(noMatch.warning?.contains("does not align on the front") == true)
        let held = try JSONDecoder().decode(MatchResult.self,
            from: Data(#"{"card_id":"scan","linked":false,"check_pair":true}"#.utf8))
        #expect(held.checkPair == true && held.separateMessage.contains("both faces"))
        let older = try JSONDecoder().decode(MatchResult.self, from: Data(#"{"card_id":"scan","linked":false}"#.utf8))
        #expect(older.checkPair == nil && !older.separateMessage.contains("both faces"))
        let result = try await api.identityDetail("A", query: "#72")
        #expect(result.backRotation == 180 && result.candidates.first?.fields == result.fields)
        #expect(result.item.checkPair == true)
        let saved = try await api.decideIdentity(result.item, decision: .confirm(result.fields), checkedPair: true)
        #expect(saved.confirmed && saved.price == "2.61")
        let request = try #require(seen.last(path: "/api/identities/decide")?.json)
        #expect(request["version"] as? String == "v1")
        #expect(request["checked_pair"] as? Bool == true)
        #expect(request["fields"] as? [String: String] == result.fields.payload)
    }

    @Test("Reviews preserve individual copy numbers and use the older-only scope and explicit match decision")
    func rescanReview() async throws {
        let state = try JSONDecoder().decode(AppState.self, from: Data("""
        {"cards":[{"card_id":"a","card_code":"C","scanned_at":"first","copy_count":4,"copy_number":3},
        {"card_id":"b","card_code":"C","scanned_at":"later","second_look":"review"}],
        "rescan_center":[{"card_id":"b","kind":"match","priority":-1,"pulled":false,"requested":false,
        "locations":[],"target_id":"a","reason":"Compare scans","candidates":["a"]}]}
        """.utf8))
        #expect(state.cards[0].copyLabel == "Copy 3 of 4")
        #expect(state.cards.filter { !CardLogic.isRescan($0) }.map(\.cardId) == ["a"])
        #expect(state.rescanCenter?.first?.targetID == "a")
        #expect(try JSONDecoder().decode(AppState.self, from: JSONEncoder().encode(state)) == state)
        let seen = RequestLog()
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [MockURLProtocol.self]
        let api = APIClient(baseURL: URL(string: "http://library.test")!, session: URLSession(configuration: config))
        let run = """
        {"id":"r","total":1,"unchanged":0,"saved":0,"protected":1,"pending":0,"dismissed":0,"undone":0,
        "created":"2026-12-17T04:00:00Z","label":"Older","changes":[{"card_id":"a","player":"P","batch":"box01",
        "state":"protected","old":6,"new":9,"reason":"Check wear","previous_reason":"Corner wear","locations":[],
        "old_front":"4","old_back":"","front":"2","back":"4","level":"low"}]}
        """
        MockURLProtocol.handler = { request in
            let url = request.url!
            seen.record(path: url.path, query: url.query ?? "", body: MockURLProtocol.bodyData(of: request))
            let body: String
            switch url.path {
            case "/api/ping": body = #"{"ok":true,"app":"card-grading","library_key":"abc","rescan_positions_v1":true}"#
            case "/api/measurements/preview": body = #"{"number":1,"state":"done","run_id":"r"}"#
            case "/api/measurements" where url.query == nil: body = "{\"runs\":[\(run)]}"
            case "/api/rescans/pull": body = #"{"card_id":"a","pulled":true}"#
            case "/api/rescans/match": body = #"{"linked":true,"card_id":"a","run_id":"r"}"#
            default: body = run
            }
            return (HTTPURLResponse(url: url, statusCode: 200, httpVersion: nil, headerFields: nil)!, Data(body.utf8))
        }
        defer { MockURLProtocol.handler = nil }
        let job = try await api.previewMeasurements(.stale)
        #expect(job.runID == "r" && seen.last(path: "/api/measurements/preview")?.json as? [String:String] == ["scope":"stale"])
        let history = try await api.measurementHistory()
        #expect(history.first?.summary == "1 protected")
        let result = try await api.measurementRun("r")
        #expect(result.changes?.first?.limits == "Kept 6 · Proposed 9")
        let protected = try #require(result.changes?.first?.result)
        #expect(protected.reason == "Check wear" && protected.facts == "Front 4/4 · Back —")
        #expect(protected.more.last?.contains("Proposed · Front 2/4") == true)
        for decision in ["undone", "dismissed", "saved", "pending"] {
            let json = run.replacingOccurrences(of: #""state":"protected""#, with: #""state":"\#(decision)""#)
                .replacingOccurrences(of: #""new":9"#, with: #""new":6,"previous_level":"high""#)
            let decoded = try JSONDecoder().decode(MeasurementRun.self, from: Data(json.utf8))
            let change = try #require(decoded.changes?.first)
            #expect(change.limits == "Scan limit unchanged · 6")
            if decision == "undone" || decision == "dismissed" {
                #expect(change.result.reason == "Corner wear" && change.result.facts.contains("Front 4/4 · Back — · High"))
                #expect(change.result.label == "Discarded measurement" && change.result.more.first == "Check wear")
            } else {
                #expect(change.result.reason == "Check wear" && change.result.facts.contains("4 → 2/4"))
                #expect(change.result.more.first == "Corner wear")
            }
        }
        #expect(seen.last(path: "/api/measurements")?.query == "run_id=r")
        _ = try await api.decideMeasurements(.undo, runID: "r", cardIDs: ["a", "c"])
        let undo = try #require(seen.last(path: "/api/measurements/decide")?.json)
        #expect(undo["action"] as? String == "undo" && undo["card_ids"] as? [String] == ["a", "c"])
        _ = try await api.setPulled(true, card: state.cards[0])
        #expect(seen.last(path: "/api/rescans/pull")?.json["stamp"] as? String == "first")
        await #expect(throws: APIError.self) { try await api.resolveRescan(state.cards[1], original: state.cards[0]) }
        #expect(seen.last(path: "/api/rescans/match") == nil)
        let current = APIClient(baseURL: URL(string: "http://library.test")!, session: URLSession(configuration: config),
                                libraryKey: "abc")
        var original = state.cards[0], scan = state.cards[1]
        original.frontFile = "af"; original.backFile = "ab"; original.editVersion = "first"
        scan.frontFile = "bf"; scan.backFile = "bb"; scan.editVersion = "later"
        let proof = try reviewedCopy(scan, original, on: current, candidates: state.rescanCenter?.first?.candidates ?? [])
        _ = try await current.resolveRescan(scan, original: original, approval: proof)
        let match = try #require(seen.last(path: "/api/rescans/match")?.json)
        #expect(match["library_key"] as? String == "abc")
        #expect(match["_versions"] as? [String: String] == ["a": "first", "b": "later"])
        #expect(match["target_id"] as? String == "a" && match["target_stamp"] as? String == "first")
        #expect(match["card_id"] as? String == "b" && match["decision"] as? String == "link")
    }

    @Test("Saved rim checks retain first-scan orientation and hold stale estimates after caching")
    func rimReview() throws {
        let edge = "front left edge at 36% from top"
        let flank = "front left edge near top-left corner"
        let tip = "back top-left corner"
        let json = """
        {"card_id":"repeat","same_as":"first","duplicate":"rescan","front_file":"f.jpg","back_file":"b.jpg",
         "front_original":"f.tif","back_original":"b.tif","scan_grade":"10","ai_grade":"10",
         "grade_review":{"ai_paused":false,"action":"inspect","level":"high","ceiling":10},
         "edge_review":"\(edge)|\(flank)|\(edge)"}
        """
        let decoded = try JSONDecoder().decode(Card.self, from: Data(json.utf8))
        var card = try JSONDecoder().decode(Card.self, from: JSONEncoder().encode(decoded))
        #expect(card.aiGradingPaused && !card.canRequestAIGrade && !card.hasAIGrade)
        #expect(card.review.grade == nil && card.firstScanID == "first")
        let combined = """
        {"side":"front","width":400,"height":600,"image_sha256":"abc","corners_seen":4,"edges_seen":2,
         "other_limited":false,"centering_limited":false,"revision":"first","decisions":{},"findings":[],
         "edge_review":"\(edge)|\(flank)","corner_tip_review":"\(tip)"}
        """
        let report = try JSONDecoder().decode(ScanEvidence.self, from: Data(combined.utf8))
        let review = RimReview(card: card, report: report)
        #expect(review.saved == [edge, flank])
        #expect(review.current == [tip] && review.sides == ["front", "back"])
        #expect(report.comparisonNote(savedLimit: 10, needsMeasurement: false) == nil)
        card.cornerTipReview = tip
        #expect(RimReview(card: card, report: report).current.isEmpty)
        #expect(card.rimSide(for: .edges) == "front" && card.rimSide(for: .corners) == "back")
        #expect(card.rimSide(for: .surface) == nil)
        card.edgeReview += "|back bottom edge at 61% from left"
        #expect(card.rimSide(for: .edges) == nil)
        card.backFile = ""
        #expect(!card.hasImage(on: "back") && card.hasImage(on: "front"))
        card.edgeReview = ""
        #expect(card.aiGradingPaused && RimReview(card: card).sides == ["back"])
        card.ownGrade = "6"
        #expect(card.review.source == .owner && card.review.grade == 6)
        card.cornerTipReview = ""
        #expect(!card.aiGradingPaused && RimReview(card: card).isEmpty)
        #expect(RimReview(card: card, report: report).current == [edge, flank, tip])

        var first = Card(cardId: "first", frontOriginal: "first.tif")
        var possible = card
        possible.cardId = "other"
        possible.duplicate = "maybe"
        #expect(possible.firstScanID == "other")
        let scans = [first, card, possible]
        #expect(card.originals(for: "front", in: scans).map(\.cardId) == ["first", "repeat"])
        #expect(card.originals(for: "back", in: scans).map(\.cardId) == ["repeat"])
        first.protection = "manual"
        #expect(card.originals(for: "front", in: [first, possible]).isEmpty)
    }

    @Test("Finding markers, the original pixels and decisions all belong to one face")
    func scanEvidence() async throws {
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [MockURLProtocol.self]
        let api = APIClient(baseURL: URL(string: "http://mock.local:8765")!, token: "qa", session: URLSession(configuration: config))
        let sha = "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
        let json = """
        {"side":"front","width":400,"height":600,"image_sha256":"\(sha)","ceiling":7,"corners_seen":3,"edges_seen":2,
         "other_limited":false,"centering_limited":false,"revision":"first","decisions":{},"findings":[
          {"id":"one","category":"corners","point":[2,598],"path":[],"title":"Tip","confidence":"high","limited":true,
           "detail":"Wear","impact":"Limits grade"},
          {"id":"two","category":"surface","point":[6,580],"path":[[5,560],[7,600]],"title":"Line","confidence":null,
           "detail":"Check","impact":"Review only","limited":false}]}
        """
        MockURLProtocol.handler = { request in
            let url = request.url!
            #expect(request.value(forHTTPHeaderField: "Authorization") == "Bearer qa")
            let body: Data
            if url.path.hasPrefix("/image/") {
                #expect(url.query == "sha256=\(sha)")
                body = Data((url.path.hasSuffix("new.jpg") ? "changed" : "abc").utf8)
            } else {
                #expect(url.path == "/api/card/box01-0001/evidence")
                if request.httpMethod == "POST" {
                    let payload = try JSONDecoder().decode([String: String].self, from: MockURLProtocol.bodyData(of: request))
                    #expect(payload == ["side":"front", "finding_id":"one", "image_sha256":sha, "revision":"first", "decision":"scan"])
                    body = Data(#"{"revision":"saved","decisions":{"one":"scan"}}"#.utf8)
                } else {
                    #expect(url.query == "side=front")
                    body = Data(json.utf8)
                }
            }
            return (HTTPURLResponse(url: url, statusCode: 200, httpVersion: nil, headerFields: nil)!, body)
        }
        defer { MockURLProtocol.handler = nil }
        var report = try await api.fetchEvidence("box01-0001", side: "front")
        let original = try await api.fetchReviewedScan(relativePath: "box01/front.jpg", report: report)
        #expect(report.comparisonNote(savedLimit: 7, needsMeasurement: true) == nil)
        #expect(report.comparisonNote(savedLimit: 7, needsMeasurement: false, savedCorners: 3) == nil)
        let coverage = try #require(report.comparisonNote(savedLimit: 7, needsMeasurement: true, savedCorners: 2))
        #expect(coverage.contains("3 of 4 front corners") && coverage.contains("used 2 of 4"))
        #expect(coverage.contains("Measure scans") && !coverage.contains("saved limit"))
        let combined = try #require(report.comparisonNote(savedLimit: 8, needsMeasurement: false, savedCorners: 4))
        #expect(combined.contains("saved limit is 8") && combined.contains("other scans"))
        #expect(report.comparisonNote(savedLimit: 8, needsMeasurement: true)?.contains("Measure scans") == true)
        #expect(report.comparisonNote(savedLimit: nil, needsMeasurement: false)?.contains("no saved limit") == true)
        #expect(original == Data("abc".utf8))
        await #expect(throws: APIError.self) { _ = try await api.fetchReviewedScan(relativePath: "box01/new.jpg", report: report) }
        let pins = report.pins(for: report.findings, in: CGSize(width: 200, height: 300))
        #expect(pins.count == 2 && hypot(pins[0].x - pins[1].x, pins[0].y - pins[1].y) >= 35)
        #expect(report.visible(.corners).map(\.id) == ["one"])
        let viewport = CGSize(width: 320, height: 220)
        for item in report.findings {
            let crop = item.crop(in: report.size, viewport: viewport, zoomed: false)
            let close = item.crop(in: report.size, viewport: viewport, zoomed: true)
            #expect(crop.contains(item.point) && close.contains(item.point) && close.width < crop.width)
            #expect(item.path.allSatisfy { crop.contains($0) })
        }
        let update = try await api.saveFinding("box01-0001", report: report, findingID: "one", decision: .scan)
        report.apply(update)
        #expect(report.revision == "saved" && report.decisions["one"]?.dismissed == true)
        #expect(report.ceiling == 7 && report.findings[0].limited)
    }

    @Test("Box corrections work before an upload and a bad draft never replaces the saved name")
    @MainActor func boxNames() async throws {
        for (typed, suggested) in [("1981 Fleer", "1981-Fleer"), ("../base..ball", "base.ball"),
                                   ("!?", "box01"), ("", "box01"), ("A/B", "A-B")] {
            #expect(CardLogic.boxNameError(typed) != nil)
            #expect(CardLogic.suggestedBoxName(typed) == suggested)
            #expect(CardLogic.boxNameError(suggested) == nil)
        }
        #expect(CardLogic.boxNameError(" Set_01-4.b ") == nil)
        #expect(CardLogic.boxNameError(String(repeating: "x", count: 121)) != nil)
        let suite = "CardGradingTests.\(UUID())"
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        let folder = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: folder) }
        let queue = UploadQueue(directory: folder)
        let store = AppStore(uploadQueue: queue, userDefaults: defaults)
        store.scanBatch = "1981-Fleer"
        store.scanBatch = "1981 Fleer"
        #expect(AppStore(userDefaults: defaults).scanBatch == "1981-Fleer")
        do {
            try await store.keepCapture(store.captureDraft(), cards: [CapturedCard(front: Data([1]))], singleSided: true)
            Issue.record("Accepted an invalid box name")
        } catch APIError.httpError(412, _) {}
        #expect(await queue.captures().isEmpty)
    }

    @Test("A photo drop never resolves to its parent and FastFoto copies never become new cards")
    func scanFolders() throws {
        let folder = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString, isDirectory: true)
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: folder) }
        func page(_ file: String) -> URL { folder.appendingPathComponent(file) }
        try Data([1]).write(to: page("a.jpg"))
        #expect(ScanFolder.droppedFolder(folder) == folder)
        #expect(ScanFolder.droppedFolder(page("a.jpg")) == nil)
        #expect(ScanFolder.droppedFolder(page("missing.jpg")) == nil)
        #expect(ScanFolder.droppedFolder(URL(string: "https://example.org/scans")!) == nil)
        let fastFoto = ["10.jpg", "2_b.png", "2.jpg", "2_a.jpg", "2_b.jpg", "10_a.jpg"].map(page)
        let pairs = ScanFolder.pairs(in: fastFoto, singleSided: false)
        #expect(pairs.map { $0.front.lastPathComponent } == ["2.jpg", "10.jpg"])
        #expect(pairs.map { $0.back?.lastPathComponent } == ["2_b.jpg", nil])
        let fronts = ScanFolder.pairs(in: fastFoto, singleSided: true)
        #expect(fronts.count == 2 && fronts.allSatisfy { $0.back == nil })
        let pages = ["p10.jpg", "p2.jpg", "p1.jpg"].map(page)
        let alternate = ScanFolder.pairs(in: pages, singleSided: false)
        #expect(alternate.map { $0.front.lastPathComponent } == ["p1.jpg", "p10.jpg"])
        #expect(alternate.map { $0.back?.lastPathComponent } == ["p2.jpg", nil])
        #expect(ScanFolder.pairs(in: pages, singleSided: true).count == 3)
    }

    /// The same names as in tests/test_capture.py: the server pairs a folder of its own as the app pairs this one.
    @Test("Names that scanning programs give pair every front with its back", arguments: [
        ["Scan.jpeg", "Scan 1.jpeg", "Scan 2.jpeg", "Scan 3.jpeg", "Scan 10.jpeg", "Scan 11.jpeg"],
        ["Scan.jpg", "Scan (2).jpg", "Scan (3).jpg", "Scan (4).jpg"],
        ["Card.tif", "Card-1.tif", "Card-2.tif", "Card-3.tif"],
        ["front1.jpg", "back1.jpg", "front2.jpg", "back2.jpg", "front10.jpg", "back10.jpg"],
        ["box 1 Front.png", "box 1 Back.png", "box 2 Front.png", "box 2 Back.png"],
        ["1 frontside.png", "1 backside.png", "2 frontside.png", "2 backside.png"],
        ["Backman_front.jpg", "Backman_back.jpg", "Frontier_front.jpg", "Frontier_back.jpg"],
        ["Frontier 1.jpg", "Frontier 2.jpg", "Frontier 3.jpg", "Frontier 4.jpg"],
    ])
    func scanNames(files: [String]) {
        let urls = files.map { URL(fileURLWithPath: "/scans/" + $0) }
        for given in [urls, urls.reversed(), urls.sorted { $0.path < $1.path }] {
            let cards = ScanFolder.pairs(in: given, singleSided: false)
            #expect(cards.flatMap { [$0.front.lastPathComponent, $0.back?.lastPathComponent] } == files)
        }
    }

    @Test("Names that say their side tell which side is missing", arguments: [
        // the files, the cards (front and back), and the fronts alone
        (["front1.jpg", "front2.jpg", "front3.jpg", "back3.jpg", "back1.jpg"],
         ["front1.jpg back1.jpg", "front2.jpg", "front3.jpg back3.jpg"], ["front1.jpg", "front2.jpg", "front3.jpg"]),
        // a back without its front is a card of its own, where it lay in the stack
        (["front1.jpg", "front3.jpg", "back1.jpg", "back2.jpg", "back3.jpg", "back10.jpg"],
         ["front1.jpg back1.jpg", "back2.jpg", "front3.jpg back3.jpg", "back10.jpg"], ["front1.jpg", "front3.jpg"]),
        // files that all show the front are of a card each
        (["front1.jpg", "front2.jpg", "front10.jpg"], ["front1.jpg", "front2.jpg", "front10.jpg"],
         ["front1.jpg", "front2.jpg", "front10.jpg"]),
        // if all say back and none says front, that is a part of the name they share: pages in their order
        (["throwback_001.jpg", "throwback_002.jpg", "throwback_003.jpg", "throwback_004.jpg"],
         ["throwback_001.jpg throwback_002.jpg", "throwback_003.jpg throwback_004.jpg"],
         ["throwback_001.jpg", "throwback_002.jpg", "throwback_003.jpg", "throwback_004.jpg"]),
        (["Back room 1.jpg", "Back room 2.jpg", "Back room 10.jpg"], ["Back room 1.jpg Back room 2.jpg", "Back room 10.jpg"],
         ["Back room 1.jpg", "Back room 2.jpg", "Back room 10.jpg"]),
        // these count the pages: no card has both sides
        (["scan_1_front.jpg", "scan_2_back.jpg", "scan_3_front.jpg", "scan_4_back.jpg"],
         ["scan_1_front.jpg scan_2_back.jpg", "scan_3_front.jpg scan_4_back.jpg"],
         ["scan_1_front.jpg", "scan_3_front.jpg"]),
    ])
    func scanNamesWithAMissingSide(files: [String], cards: [String], fronts: [String]) {
        let urls = files.map { URL(fileURLWithPath: "/scans/" + $0) }
        let pairs = ScanFolder.pairs(in: urls, singleSided: false)
        #expect(pairs.map { [$0.front, $0.back].compactMap(\.?.lastPathComponent).joined(separator: " ") } == cards)
        #expect(ScanFolder.pairs(in: urls, singleSided: true).map(\.front.lastPathComponent) == fronts)
    }

    @Test("Scanner discovery, missing prices and explicit zero are different states")
    @MainActor func intakeReadiness() throws {
        let suite = "CardGradingTests.\(UUID())"
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        let store = AppStore(userDefaults: defaults)
        #expect(!store.hasLibrarySnapshot)
        store.connectionStatus = .online
        #expect(store.hasLibrarySnapshot)
        store.scanBatch = "box01"
        store.state.library = "/cards"
        store.state.scanner = true
        #expect(!store.canScan && store.canFindScanners)
        store.scannersLoaded = true
        #expect(!store.canScan && store.canTakeCardsIn)
        store.scanners = [ScannerInfo(device: "scanner1", label: "Device", preferred: false)]
        #expect(!store.canScan)
        store.selectedDevice = "scanner1"
        #expect(store.canScan)
        store.scanBatch = "invalid box"
        #expect(!store.canScan)
        store.state.cards = [Card(cardId: "blank"), Card(cardId: "graded", pricePsa10: "30.00")]
        store.state.totals = LibraryTotals(cards: 2, value: "0.00")
        #expect(store.valuedCardCount == 0 && store.libraryValue == nil)
        store.state.cards += [Card(cardId: "zero", value: "0"), Card(cardId: "raw", priceUngraded: "3.00"),
                              Card(cardId: "copy", duplicate: "rescan", worth: "2.00")]
        #expect(store.valuedCardCount == 2)
        store.state.cards = [Card(cardId: "zero", value: "0")]
        store.state.totals = LibraryTotals(cards: 1, value: "0.00")
        #expect(store.libraryValue == 0 && store.libraryCountLabel == "1 card")
        store.state.cards = [
            Card(cardId: "both", sameAs: "first", unread: true, needsLook: true),
            Card(cardId: "duplicate", sameAs: "first"),
            Card(cardId: "scan", sameAs: "first", duplicate: "rescan", unread: true, needsLook: true),
        ]
        #expect(store.needsLookCount == 1 && store.unreadCount == 1)
        #expect(store.undecidedDuplicatesCount == 2 && store.attentionCount == 2)
    }

    @Test("A completed import opens its exact cards even in an existing box and resolves rescans")
    @MainActor func showAdded() async throws {
        let suite = "CardGradingTests.\(UUID())"
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        let store = AppStore(userDefaults: defaults)
        store.state.cards = [Card(cardId: "old", batch: "box01"), Card(cardId: "same", batch: "box01"),
                             Card(cardId: "new", batch: "box01"),
                             Card(cardId: "again", batch: "box01", sameAs: "same", duplicate: "rescan")]
        let job = try JSONDecoder().decode(JobStatus.self, from: Data(#"{"state":"done","card_ids":["new","again"]}"#.utf8))
        #expect(job.cardIds == ["new", "again"])
        store.searchText = "old"
        var opened: String?
        await store.showAddedCards(["again"]) { opened = $0 }
        #expect(opened == "same" && store.searchText == "old")
        opened = nil
        await store.showAddedCards(job.cardIds) { opened = $0 }
        #expect(opened == nil)
        #expect(store.selectedTab == .cards)
        #expect(store.filteredCards.map(\.cardId) == ["same", "new"])
        let legacy = try JSONDecoder().decode(JobStatus.self, from: Data(#"{"state":"done"}"#.utf8))
        #expect(legacy.cardIds.isEmpty)
    }

    @Test("A number prefixed by # is exact, even when mixed with ordinary words")
    func exactCardNumbers() {
        let cards = [Card(cardId: "a", cardNumber: "58", player: "Ryan"),
                     Card(cardId: "b", cardNumber: "558", player: "Ryan"),
                     Card(cardId: "c", cardNumber: "#58A", player: "Jones")]
        func ids(_ query: String) -> [String] {
            CardLogic.filterAndSort(cards: cards, search: query, batch: "", filter: .all,
                                    sort: .scan, activeSet: nil).map(\.cardId)
        }
        #expect(ids("ryan #58") == ["a"])
        #expect(ids("#58a") == ["c"])
        #expect(ids("58") == ["a", "b", "c"])
        #expect(ids("#") == ids(""))
    }

    @Test("Grade explanations retain their limiting face, optional measurements and next step offline")
    func gradeExplanation() throws {
        func saved(_ action: String) throws -> Card {
            let json = """
            {"card_id":"one","batch":"Box","front_file":"f.jpg","back_file":"b.jpg","grade_review":{
              "level":"low","limiter":"Centering unavailable","warnings":[],"action":"\(action)","advice":"Check both",
              "edge_status":"pending","edge_ceilings":[],"conflict":false,
              "explanation":{"basis":"Both limits required","support":"Back checked","outlook":"Try again",
              "factors":[{"name":"Front centering","limit":null,"binding":false,"detail":"Missing",
                          "area":"centering","side":"front"},
                         {"name":"Condition","limit":8,"binding":false,"detail":"Wear",
                          "area":"corners","side":"back"}]}}}
            """
            let card = try JSONDecoder().decode(Card.self, from: Data(json.utf8))
            return try JSONDecoder().decode(Card.self, from: JSONEncoder().encode(card))
        }
        let card = try saved("verify")
        let explanation = try #require(card.gradeReview?.explanation)
        #expect(explanation.factors.map(\.limit) == [nil, 8])
        #expect(explanation.factors.last?.category == .corners)
        #expect(explanation.factors.last?.side == "back")
        #expect(card.gradeAction(expanded: false) == .verify)
        #expect(card.gradeAction(expanded: true) == .verify)
        for protection in ["", "manual"] {
            var original = card
            original.protection = protection
            #expect(original.gradeAction(expanded: false) == .verify)
            for secondLook in ["yes", "review", ""] {
                var other = original
                other.secondLook = secondLook
                other.duplicate = secondLook.isEmpty ? "rescan" : ""
                #expect(other.gradeAction(expanded: false) == nil)
                #expect(other.gradeAction(expanded: true) == nil)
            }
        }
        #expect(try saved("measure").gradeAction(expanded: true) == .measure)
        #expect(try saved("optional").gradeAction(expanded: false) == nil)
        #expect(try saved("optional").gradeAction(expanded: true) == .rescan)
        var rescan = try saved("rescan")
        #expect(rescan.gradeAction(expanded: false) == .rescan)
        rescan.duplicate = "rescan"
        #expect(rescan.gradeAction(expanded: true) == .inspect)
    }

    @Test("Grade review survives offline caching and drives the confidence filters")
    func gradeReview() throws {
        let json = """
        {"card_id":"one","ai_grade":"7","scan_grade":"5","grade_review":{
          "level":"low","prediction":7,"ceiling":5,"within_one":0.82,"limiter":"Corner wear",
          "warnings":["Check the edges"],"action":"rescan","advice":"Rescan both sides",
          "edge_status":"sensitive","edge_ceilings":[5,8,null],"conflict":true,
          "front_corners":1,"back_corners":0,"dpi":300}}
        """
        let card = try JSONDecoder().decode(Card.self, from: Data(json.utf8))
        let cached = try JSONDecoder().decode(Card.self, from: JSONEncoder().encode(card))
        #expect(cached.gradeReview?.edgeCeilings == [5, 8, nil])
        #expect(cached.gradeReview?.withinOne == 0.82)
        #expect(cached.gradeReview?.explanation == nil)
        let old = try JSONDecoder().decode(Card.self, from: Data(#"{"card_id":"old"}"#.utf8))
        #expect(old.gradeReview == nil)
        for filter in [CardFilter.edgeChanges, .gradeConflict, .lowConfidence, .rescanAdvised] {
            let found = CardLogic.filterAndSort(cards: [cached, old], search: "", batch: "", filter: filter,
                                               sort: .scan, activeSet: nil)
            #expect(found.map(\.cardId) == ["one"])
        }
    }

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

        // A server that has not been updated sends none of the figures it now computes:
        // they are empty, false or nil, and nothing is worked out here in their place.
        let old = state.cards[0]
        #expect(old.unread == false && old.needsLook == false)
        #expect(old.worth == "" && old.worthAmount == 0)
        #expect(old.gradingGain == "" && old.gradingGainAmount == nil && old.worthGrading == false)
        #expect(old.longGain == "" && old.longGainAmount == nil && old.longShot == false)
        #expect(old.gradingNote == "" && old.cornersSeen == "" && old.closerLook == "")
        #expect(old.ladder.isEmpty)
        #expect(state.reader == nil && state.totals == nil && state.submission == nil)
        #expect(state.staleMeasurements == 0)
        #expect(state.settings.readerURL == "" && state.settings.readerModel == "")
        #expect(state.job?.problem == "" && state.job?.finishedWithProblem == false)
    }

    @Test("Decodes what the server computes: per-card figures, ladder, reader, totals, submission")
    func serverComputedFieldsDecoding() throws {
        let json = """
        {
          "library": "/tmp/my_cards",
          "cards": [
            {
              "card_id": "box01-0001", "batch": "box01", "position": 1,
              "card_code": "1981-FLEER-57-RYAN", "player": "NOLAN RYAN",
              "price_ungraded": "12.00", "price_psa9": "95.00", "price_psa10": "350.00",
              "scan_grade": "9", "condition_grade": "9", "centring_grade": "10",
              "judged_grade": "9", "judged_price": "95.00", "long_grade": "10", "long_price": "350.00",
              "unread": false, "needs_look": false,
              "worth": "12.00", "grading_gain": "58.00", "worth_grading": true,
              "long_gain": "313.00", "long_shot": false, "grading_note": "",
              "corners_seen": "4", "closer_look": "",
              "ladder": [
                {"grade": "raw", "price": "12.00", "net": "", "mark": "", "ruled_out": false},
                {"grade": "9", "price": "95.00", "net": "58.00", "mark": "judged", "ruled_out": false},
                {"grade": "10", "price": "350.00", "net": "313.00", "mark": "long", "ruled_out": true}
              ]
            },
            {
              "card_id": "box01-0002", "batch": "box01", "position": 2,
              "card_code": "1981-FLEER-1-ROSE", "player": "PETE ROSE",
              "price_ungraded": "10.00", "price_psa10": "200.00",
              "scan_grade": "", "condition_grade": "",
              "unread": false, "needs_look": true,
              "worth": "10.00", "grading_gain": "", "worth_grading": false,
              "long_gain": "165.00", "long_shot": true,
              "grading_note": "the front corners were not measured",
              "corners_seen": "2", "closer_look": "only 2 of 4 corners seen",
              "ladder": [
                {"grade": "raw", "price": "10.00", "net": "", "mark": "", "ruled_out": false},
                {"grade": "10", "price": "200.00", "net": "165.00", "mark": "long", "ruled_out": false}
              ]
            },
            {"card_id": "box01-0003", "batch": "box01", "position": 3, "unread": true, "corners_seen": ""}
          ],
          "settings": {
            "fee": 25.0, "min_gain": 50.0, "keep_value": 5.0, "auto": true, "notify": false,
            "reader_url": "http://spark1:8001,http://spark2:8001", "reader_model": "card-reader"
          },
          "sets": [],
          "job": {
            "number": 7, "name": "Read, check and price", "state": "done", "message": "40 cards checked",
            "log": [], "cancellable": false, "problem": "12 cards left unread: the card reader did not answer"
          },
          "scanner": true,
          "reader": {
            "url": "http://spark1:8001,http://spark2:8001", "model": "card-reader",
            "reachable": false, "detail": "connection refused", "checked_at": "2026-11-20T21:04:33"
          },
          "totals": {"cards": 3, "value": "22.00"},
          "submission": {"cards": 1, "fees": "25.00", "raw_value": "12.00", "graded_value": "95.00", "net": "58.00"},
          "stale_measurements": 14
        }
        """
        let state = try JSONDecoder().decode(AppState.self, from: Data(json.utf8))
        #expect(state.cards.count == 3)

        let ryan = state.cards[0]
        #expect(ryan.worth == "12.00" && ryan.worthAmount == 12.0)
        #expect(ryan.gradingGain == "58.00" && ryan.gradingGainAmount == 58.0)
        #expect(ryan.worthGrading && !ryan.longShot)
        #expect(ryan.longGainAmount == 313.0)
        #expect(ryan.cornersSeen == "4" && ryan.closerLook == "")
        #expect(ryan.ladder.map(\.grade) == ["raw", "9", "10"])
        #expect(ryan.ladder.map(\.label) == ["Raw", "PSA 9", "PSA 10"])
        #expect(ryan.ladder[0].isRaw && ryan.ladder[0].net == "")
        #expect(ryan.ladder[1].isJudged && ryan.ladder[1].net == "58.00" && !ryan.ladder[1].ruledOut)
        #expect(ryan.ladder[2].isLong && ryan.ladder[2].ruledOut)

        let rose = state.cards[1]
        #expect(rose.needsLook && rose.longShot && !rose.worthGrading)
        #expect(rose.scanGrade == "" && rose.conditionGrade == "")
        #expect(rose.gradingGainAmount == nil && rose.longGainAmount == 165.0)
        #expect(rose.gradingNote == "the front corners were not measured")
        #expect(rose.cornersSeen == "2" && rose.closerLook == "only 2 of 4 corners seen")

        #expect(state.cards[2].unread && state.cards[2].cornersSeen == "" && state.cards[2].ladder.isEmpty)

        #expect(state.settings.readerURL == "http://spark1:8001,http://spark2:8001")
        #expect(state.settings.readerModel == "card-reader")

        #expect(state.reader?.reachable == false)
        #expect(state.reader?.detail == "connection refused")
        #expect(state.reader?.checkedAt == "2026-11-20T21:04:33")
        #expect(state.totals == LibraryTotals(cards: 3, value: "22.00"))
        #expect(state.submission == SubmissionTotals(cards: 1, fees: "25.00", rawValue: "12.00", gradedValue: "95.00", net: "58.00"))
        #expect(state.staleMeasurements == 14)

        #expect(state.job?.isDone == true)
        #expect(state.job?.problem == "12 cards left unread: the card reader did not answer")
        #expect(state.job?.finishedWithProblem == true)

        // "reachable": null means the reader has not been checked yet.
        let unchecked = try JSONDecoder().decode(
            ReaderStatus.self,
            from: Data("{\"url\":\"http://localhost:8001\",\"model\":\"card-reader\",\"reachable\":null,\"detail\":\"\",\"checked_at\":\"\"}".utf8)
        )
        #expect(unchecked.reachable == nil && unchecked.url == "http://localhost:8001")

        // The offline snapshot keeps what the server said, the unchecked reader included.
        let copy = try JSONDecoder().decode(AppState.self, from: JSONEncoder().encode(state))
        #expect(copy == state)
        var withUnchecked = state
        withUnchecked.reader = unchecked
        #expect(try JSONDecoder().decode(AppState.self, from: JSONEncoder().encode(withUnchecked)) == withUnchecked)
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

        // "rescan_600" is gone: the closer-look list is the server's, not a triage mark.
        #expect(TriageStatus.allCases == [.none, .evaluate, .submit, .pass])
        #expect(TriageStatus(rawValue: "rescan_600") == nil)
        #expect(CardLogic.triageStatus(of: Card(cardId: "old", triage: "rescan_600")) == .none)
        #expect(TriageStatus.none.label == "None")
        #expect(TriageStatus.evaluate.label == "Evaluate")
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

    @Test("parseCenteringSplit, money strings, bestPricedGrade 6-10, and triage filters")
    func parsingAndTriageFilters() {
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

        // Money strings from the server: two decimals, "" when there is none
        #expect(CardLogic.amount("58.00") == 58.0)
        #expect(CardLogic.amount("-12.50") == -12.5)
        #expect(CardLogic.amount(" 7.25 ") == 7.25)
        #expect(CardLogic.amount("") == nil)

        // bestPricedGrade checks 10, 9, 8, 7, 6
        let psa6Only = Card(cardId: "p6", pricePsa6: "20.00")
        let psa7Only = Card(cardId: "p7", pricePsa6: "20.00", pricePsa7: "40.00")
        #expect(CardLogic.bestPricedGrade(psa6Only) == 6)
        #expect(CardLogic.hasAnyPrice(psa6Only))
        #expect(CardLogic.bestPricedGrade(psa7Only) == 7)

        // Triage filters; rescans stay out of every filter but their own
        let queued = Card(cardId: "c1", triage: "submit", worth: "15.00")
        let toRescan = Card(cardId: "c2", triage: "rescan_600", worth: "40.00")   // as an older server may still send
        let evaluating = Card(cardId: "c3", triage: "evaluate", worth: "8.00")
        let passed = Card(cardId: "c4", triage: "pass", worth: "1.00")
        let rescanSubmit = Card(cardId: "c5", duplicate: "rescan", triage: "submit")
        let deck = [passed, evaluating, queued, toRescan, rescanSubmit]

        let submit = CardLogic.filterAndSort(
            cards: deck, search: "", batch: "", filter: .submitQueue, sort: .scan, activeSet: nil
        )
        #expect(submit.map(\.cardId) == ["c1"])

        // "Value, highest first" orders by the worth the server gives, not by a price worked out here
        let byValue = CardLogic.filterAndSort(
            cards: deck, search: "", batch: "", filter: .all, sort: .value, activeSet: nil
        )
        #expect(byValue.map(\.cardId) == ["c2", "c1", "c3", "c4"])
    }

    private func modelQueue(tail: Double = 0, lower: Double = 0, fee: Int = 25,
                            fields: [String: Any] = [:], model: [String: Any] = [:]) throws -> AppState {
        var distribution = Dictionary(uniqueKeysWithValues: (1...10).map { (String($0), 0.0) })
        distribution["7"] = lower
        distribution["8"] = 1 - tail - lower
        distribution["10"] = tail
        let gain = 150 - 10 - fee
        let estimate: [String: Any] = ["expected_value": 150, "expected_net": gain, "raw_value": 10,
                                       "fee": fee, "p_covered": 1, "p_profitable": 1]
        var comparison: [String: Any] = ["grade": 8, "raw": 1000, "price": 15000, "fee": fee * 100,
                                          "net": (150 - fee) * 100, "gain": gain * 100,
                                          "break_even": (10 + fee) * 100, "above_limit": false]
        if fields["submission_eligible"] as? Bool == false {
            comparison["net"] = NSNull()
            comparison["gain"] = NSNull()
        }
        let review: [String: Any] = ["source": fields["own_grade"] == nil ? "ai" : "owner", "grade": 8,
                                      "recommendation": "Consider grading", "reason": "Stored advice", "comparison": comparison]
        let card: [String: Any] = [
            "card_id": "saved", "triage": "submit", "front_file": "f.jpg", "back_file": "b.jpg",
            "scan_grade": "10", "ai_grade": "8", "ai_prob_map": distribution,
            "ai_ev": estimate.merging(model) { _, v in v }, "review_summary": review,
            "price_product": "entered by hand", "price_ungraded": "10", "price_psa8": "150",
            "price_unconfirmed": false, "submission_eligible": true, "worth_grading": true,
            "judged_grade": "8", "judged_price": "150", "grading_gain": String(gain)
        ]
        let state: [String: Any] = [
            "library": "cards", "cards": [card.merging(fields) { _, v in v }],
            "settings": ["fee": fee, "min_gain": 50],
            "submission": ["cards": 1, "fees": String(fee), "raw_value": "10",
                           "graded_value": "150", "net": String(gain)]
        ]
        return try JSONDecoder().decode(AppState.self, from: JSONSerialization.data(withJSONObject: state))
    }

    @MainActor @Test("Cached model outcomes must support an AI payout before queue totals or CSV export")
    func cachedModelQueue() async throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        let suite = "CardGradingKitTests.\(UUID())"
        let defaults = try #require(UserDefaults(suiteName: suite))
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [MockURLProtocol.self]
        let session = URLSession(configuration: config)
        defer {
            session.invalidateAndCancel()
            MockURLProtocol.handler = nil
            defaults.removePersistentDomain(forName: suite)
            try? FileManager.default.removeItem(at: dir)
        }
        let seen = RequestLog()
        MockURLProtocol.handler = { request in
            let url = request.url!
            seen.record(path: url.path, query: "", body: Data())
            return (HTTPURLResponse(url: url, statusCode: 200, httpVersion: nil, headerFields: nil)!, Data("issued".utf8))
        }
        let store = AppStore(defaultServerURL: "http://library.test", cache: OfflineCache(directory: dir),
                             guideStore: OfflineGuideStore(directory: dir), uploadQueue: UploadQueue(directory: dir),
                             userDefaults: defaults, session: session)
        func reopen(_ state: AppState) async throws {
            await store.cache.saveSnapshot(state, serverURL: store.serverURLString)
            let saved = try #require(await store.cache.loadSnapshot())
            store.state = saved.state
        }

        let stale = try modelQueue(tail: 0.0005, fields: ["price_psa9": "5000"], model: ["fully_quoted": false])
        let above = try modelQueue(tail: 0.0005, fields: ["price_psa10": "150", "scan_grade": "9"])
        #expect(stale.cards.first?.submissionEstimateIssue == "Check prices")
        #expect(above.cards.first?.submissionEstimateIssue == "Check the grade")
        for example in try [
            stale, above,
            modelQueue(tail: 1e-19, model: ["fully_quoted": true]),
            modelQueue(model: ["expected_net": 116]), modelQueue(model: ["fee": 35]),
            modelQueue(fields: ["ai_ev": NSNull()]), modelQueue(fields: ["ai_prob_map": [:]]),
            modelQueue(fields: ["ai_prob_map": [:], "ai_ev": NSNull(), "ai_model": "frozen"])
        ] {
            try await reopen(example)
            let card = try #require(store.submissionQueueCards.first)
            #expect(card.submissionGainAmount == 115 && card.supportedAIValue == nil)
            #expect(card.submissionEstimateIssue != nil)
            #expect(store.submissionValuesHeld && store.submissionNet == nil)
            #expect(await store.exportSubmissionCSV(notify: false) == nil)
        }
        let owner = try modelQueue(tail: 0.0005, fields: ["card_id": "owner", "own_grade": "8"]).cards[0]
        store.state = stale
        store.state.cards.append(owner)
        store.state.submission = SubmissionTotals(cards: 2, fees: "50", rawValue: "20", gradedValue: "300", net: "230")
        #expect(owner.submissionEstimateIssue == nil && owner.submissionGainAmount == 115)
        #expect(store.submissionValuesHeld && store.submissionNet == nil)
        #expect(await store.exportSubmissionCSV(notify: false) == nil)
        #expect(seen.last(path: "/api/submission.csv") == nil)

        // A new server explicitly excludes the grade and counts the fee once.
        store.state = try modelQueue(tail: 0.0005, fields: ["submission_eligible": false, "judged_grade": "",
                                                          "judged_price": "", "grading_gain": "", "worth_grading": false])
        store.state.submission = SubmissionTotals(cards: 1, fees: "25", rawValue: "10", gradedValue: "10", net: "-25")
        #expect(store.state.cards[0].submissionEstimateIssue == nil)
        #expect(!store.submissionValuesHeld && store.submissionNet == -25)
        #expect(await store.exportSubmissionCSV(notify: false) == "issued")
        store.state.cards.append(owner)
        store.state.submission = SubmissionTotals(cards: 2, fees: "50", rawValue: "20", gradedValue: "160", net: "90")
        #expect(!store.submissionValuesHeld && store.submissionNet == 90)
        #expect(await store.exportSubmissionCSV(notify: false) == "issued")

        for example in try [modelQueue(fee: 35), modelQueue(tail: 0.0005, fee: 35, fields: ["own_grade": "8"])] {
            store.state = example
            #expect(!store.submissionValuesHeld && store.submissionNet == 105)
            #expect(await store.exportSubmissionCSV(notify: false) == "issued")
        }

        // The queue compares selected grades. The model's average misses the $50 target.
        let mixed = try modelQueue(lower: 0.49, fields: ["price_psa7": "0.10"],
                                   model: ["expected_value": 76.55, "expected_net": 41.55, "p_profitable": 0.51])
        try await reopen(mixed)
        let card = try #require(store.submissionQueueCards.first)
        #expect(card.supportedAIValue?.expectedNet == 41.55 && card.review.recommendation == "Review your target")
        #expect(!card.meetsGradingTarget && store.worthGradingCount == 0)
        #expect(card.submissionEstimateIssue == nil && card.modelPriceBasis == "the raw quote")
        #expect(card.submissionGainAmount == 115 && store.submissionNet == 115)
        #expect(await store.exportSubmissionCSV(notify: false) == "issued")
    }

    @Test("AppStore Discover tab, queues, the server's totals and submission sums, and corner cache")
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
            worth: "12.00",
            gradingGain: "58.00",
            worthGrading: true
        )
        let c2 = Card(
            cardId: "s2",
            priceUngraded: "10.00",
            triage: "submit",
            judgedGrade: "8",
            judgedPrice: "60.00",
            needsLook: true,
            worth: "10.00",
            gradingGain: "25.00"
        )
        let c3 = Card(
            cardId: "r1",
            priceUngraded: "20.00",
            unread: true,
            worth: "20.00",
            longGain: "140.00",
            closerLook: "a corner was cut off by the scan"
        )
        let c4 = Card(
            cardId: "x1",
            duplicate: "rescan",
            priceUngraded: "100.00",
            triage: "submit",
            judgedPrice: "500.00",
            worth: "100.00",
            gradingGain: "375.00",
            worthGrading: true
        )
        let settings = LibrarySettings(fee: 25, minGain: 50, keepValue: 5, auto: true, notify: true)
        store.state = AppState(
            library: "/tmp/lib",
            cards: [c1, c2, c3, c4],
            settings: settings,
            sets: [],
            priceDb: .empty,
            job: nil,
            scanner: false,
            failedScans: [],
            defaults: .defaults
        )

        #expect(store.submissionQueueCards.map(\.cardId) == ["s1", "s2"])
        #expect(store.closerLookCards.map(\.cardId) == ["r1"])
        #expect(AppStore.closerLookResolution == 600)

        // Counts read the server's booleans; a hidden rescan is not counted as worth grading.
        #expect(store.worthGradingCount == 1)
        #expect(store.needsLookCount == 1)
        #expect(store.unreadCount == 1)

        // A server that sends no totals: the app adds up no money of its own.
        #expect(store.libraryValue == nil)
        #expect(store.submissionNet == nil)
        #expect(store.libraryCardCount == 3)
        #expect(store.submissionCount == 2)

        // The server's totals and submission sums are shown as they are, even where they
        // differ from what the cards in hand would add up to.
        store.state.totals = LibraryTotals(cards: 1245, value: "18230.50")
        store.state.submission = SubmissionTotals(
            cards: 2, fees: "50.00", rawValue: "22.00", gradedValue: "155.00", net: "83.00"
        )
        #expect(store.libraryValue == 18230.50)
        #expect(store.libraryCardCount == 1245)
        #expect(store.submissionCount == 2)
        #expect(store.submissionNet == 83.0)

        // Corner image cache synthetic key round-trip while offline
        let cornerBytes = Data([0xFF, 0xD8, 0xAA, 0xBB, 0xFF, 0xD9])
        let key = store.cornerCacheKey(cardId: "s1", side: "front", corner: .tl)
        await cache.saveImage(cornerBytes, etag: "\"c1\"", relativePath: key, width: nil)
        let loaded = await store.loadCornerImageData(cardId: "s1", side: "front", corner: .tl)
        #expect(loaded == cornerBytes)
    }

    @Test("Offline comparisons never borrow a photo from another library, server or capture")
    @MainActor func imageIdentity() async throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        let suite = "CardGradingKitTests.\(UUID())"
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer {
            MockURLProtocol.handler = nil
            defaults.removePersistentDomain(forName: suite)
            try? FileManager.default.removeItem(at: dir)
        }
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [MockURLProtocol.self]
        let session = URLSession(configuration: config)
        let server = "http://mock.local:8765"
        let cache = OfflineCache(directory: dir)
        let path = "images/box02/box02-0651_front.jpg"
        let store = AppStore(defaultServerURL: server, cache: cache, userDefaults: defaults, session: session)
        store.state.library = "/a"
        let card = Card(cardId: "box02-0651", batch: "box02", frontFile: path, scannedAt: "one")
        store.state.cards = [card]
        store.connectionStatus = .online
        // An older app stored a different card under just this path. It is unsafe to reuse it.
        await cache.saveImage(Data([0]), etag: "legacy", relativePath: path, width: 960)
        MockURLProtocol.handler = { request in
            let url = request.url!
            #expect(url.path == "/image/" + path)
            #expect(request.value(forHTTPHeaderField: "If-None-Match") == nil)
            return (HTTPURLResponse(url: url, statusCode: 200, httpVersion: nil, headerFields: ["ETag": "a"])!, Data([1]))
        }
        let first = await store.loadImageData(relativePath: path, width: 960)
        #expect(first == Data([1]))
        let keyA = store.imageCacheKey(path)
        let cornerA = store.cornerCacheKey(cardId: card.cardId, side: "front", corner: .tl)
        await cache.saveImage(Data([3]), etag: nil, relativePath: cornerA, width: nil)
        store.prepareRescan(for: card)
        store.state.library = "/b"
        #expect(store.preparedTarget == nil)
        #expect(store.imageCacheKey(path) != keyA)
        MockURLProtocol.handler = { request in
            #expect(request.value(forHTTPHeaderField: "If-None-Match") == nil)
            return (HTTPURLResponse(url: request.url!, statusCode: 200, httpVersion: nil, headerFields: nil)!, Data([2]))
        }
        let second = await store.loadImageData(relativePath: path, width: 960)
        #expect(second == Data([2]))
        MockURLProtocol.handler = { _ in throw URLError(.notConnectedToInternet) }
        store.connectionStatus = .offline("Test")
        let otherCorner = await store.loadCornerImageData(cardId: card.cardId, side: "front", corner: .tl)
        #expect(otherCorner == nil)
        store.state.library = "/a"
        let restored = await store.loadImageData(relativePath: path, width: 960)
        #expect(restored == first)
        let restoredCorner = await store.loadCornerImageData(cardId: card.cardId, side: "front", corner: .tl)
        #expect(restoredCorner == Data([3]))
        store.state.cards[0].scannedAt = "two"
        let replacement = await store.loadImageData(relativePath: path, width: 960)
        #expect(replacement == nil)
        store.state.cards = [card]
        store.serverURLString = "http://other.local:8765"
        let otherHost = await store.loadImageData(relativePath: path, width: 960)
        #expect(otherHost == nil)
        store.serverURLString = server
        // Switching back cannot restore an unverified snapshot from another address.
        #expect(store.state.cards.isEmpty && store.imageCacheKey(path) != keyA)
        store.state.library = "/a"
        store.state.cards = [card]
        #expect(store.imageCacheKey(path) == keyA)
        let disk = OfflineCache(directory: dir)
        let saved = await disk.cachedImage(relativePath: store.imageCacheKey(path), width: 960)
        #expect(saved?.data == first)
        await disk.invalidateImage(relativePath: keyA)
        let invalidated = await disk.cachedImage(relativePath: keyA, width: 960)
        #expect(invalidated == nil)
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

    @Test("Requests name no card reader; reader check, read-unread and reader settings endpoints")
    func cardReaderEndpoints() async throws {
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [MockURLProtocol.self]
        let session = URLSession(configuration: config)
        let client = APIClient(baseURL: URL(string: "http://mock.local:8765")!, session: session)

        let seen = RequestLog()
        let jobJSON = "{\"number\":3,\"name\":\"Read and price\",\"state\":\"running\",\"message\":\"\",\"log\":[],\"cancellable\":true}"
        MockURLProtocol.handler = { request in
            let url = request.url!
            seen.record(path: url.path, query: url.query ?? "", body: MockURLProtocol.bodyData(of: request))
            let ok = HTTPURLResponse(url: url, statusCode: 200, httpVersion: nil, headerFields: ["Content-Type": "application/json"])!
            switch (request.httpMethod, url.path) {
            case ("GET", "/api/ping"):
                return (ok, Data(#"""
                {"ok":true,"app":"card-grading","library_key":"A","saved_scan_routes_v1":true,
                 "feeder_routes_v1":true,"feeder_confirmation":true,"reviewed_rescans":true}
                """#.utf8))
            case ("POST", "/api/scan/v1"):
                return (ok, Data(#"{"number":3,"state":"running","lane":"scan","kind":"scan"}"#.utf8))
            case ("GET", "/api/reader"):
                let body = "{\"url\":\"http://spark1:8001\",\"model\":\"card-reader\",\"reachable\":true,\"detail\":\"\",\"checked_at\":\"2026-11-20T21:04:33+00:00\"}"
                return (ok, Data(body.utf8))
            case ("POST", "/api/settings"):
                let body = "{\"fee\":25.0,\"min_gain\":50.0,\"keep_value\":5.0,\"auto\":true,\"notify\":true,\"reader_url\":\"http://spark1:8001\",\"reader_model\":\"card-reader\"}"
                return (ok, Data(body.utf8))
            case ("POST", "/api/import"), ("POST", "/api/upload"), ("POST", "/api/process"),
                 ("POST", "/api/identify"), ("POST", "/api/failed_scans/retry/v1"), ("POST", "/api/assess"):
                return (ok, Data(jobJSON.utf8))
            default:
                return (HTTPURLResponse(url: url, statusCode: 404, httpVersion: nil, headerFields: nil)!, Data())
            }
        }
        defer { MockURLProtocol.handler = nil }

        // Checking the reader now
        let reader = try await client.fetchReader(refresh: true)
        #expect(reader.reachable == true && reader.url == "http://spark1:8001")
        #expect(seen.last(path: "/api/reader")?.query == "refresh=1")
        _ = try await client.fetchReader(refresh: false)
        #expect(seen.last(path: "/api/reader")?.query == "")

        // The reader's address and model are settings of the server
        let saved = try await client.updateSettings(["reader_url": "http://spark1:8001", "reader_model": "card-reader"])
        #expect(saved.readerURL == "http://spark1:8001" && saved.readerModel == "card-reader")
        #expect(seen.last(path: "/api/settings")?.json["reader_url"] as? String == "http://spark1:8001")
        #expect(seen.last(path: "/api/settings")?.json["reader_model"] as? String == "card-reader")

        // Reading the unread cards of every box is an empty body
        _ = try await client.startProcessUnread()
        #expect(seen.last(path: "/api/process")?.json.isEmpty == true)

        // No request that reads cards says which reader to ask
        _ = try await client.startScan(
            profile: .standard, batch: "box01", resolution: 600, device: "mock", fullArea: false, flip: false, singleSided: false,
            secondLook: true, requestID: UUID(), rescanRevision: "current"
        )
        #expect(seen.last(path: "/api/scan/v1")?.json["resolution"] as? Int == 600)
        #expect(seen.last(path: "/api/scan/v1")?.json["second_look"] as? Bool == true)
        _ = try await client.startImportFolder(batch: "box01", folder: "/tmp/scans", singleSided: false, secondLook: false)
        _ = try await client.uploadCards(
            batch: "box01", cards: [CardUploadItem(frontJPEG: Data([0xFF, 0xD8]))], uploadId: "capture-1"
        )
        _ = try await client.startProcess(redo: false, batch: "box01")
        _ = try await client.startIdentify(redo: true, batch: "")
        _ = try await client.retryFailedScan(name: "box02-20261119-100000", batch: "box02", revision: String(repeating: "b", count: 64))
        for path in ["/api/scan/v1", "/api/import", "/api/upload", "/api/process", "/api/identify", "/api/failed_scans/retry/v1"] {
            let body = try #require(seen.last(path: path)?.json, "no request seen for \(path)")
            #expect(body["url"] == nil, "\(path) still sends a reader address")
            #expect(body["model"] == nil, "\(path) still sends a model name")
        }
        #expect(seen.last(path: "/api/process")?.json["batch"] as? String == "box01")
        #expect(seen.last(path: "/api/identify")?.json["redo"] as? Bool == true)

        // Measuring every card again is "redo" and nothing else; a box narrows it
        _ = try await client.startAssess(batch: "", redo: true)
        #expect(seen.last(path: "/api/assess")?.json["redo"] as? Bool == true)
        #expect(seen.last(path: "/api/assess")?.json["batch"] == nil)
        _ = try await client.startAssess(batch: "box02", redo: false)
        #expect(seen.last(path: "/api/assess")?.json["batch"] as? String == "box02")
    }

    @Test("Closer-look list: the server's cards, highest grading gain first, long gain where there is none")
    func closerLookOrder() {
        let small = Card(cardId: "a", gradingGain: "20.00", longGain: "900.00", closerLook: "2 of 4 corners seen")
        let big = Card(cardId: "b", gradingGain: "310.00", closerLook: "scanned at 300 dpi")
        let longOnly = Card(cardId: "c", longGain: "150.00", closerLook: "a corner was cut off by the scan")
        let noGain = Card(cardId: "d", closerLook: "the scan begins after the card's leading edge")
        let notListed = Card(cardId: "e", gradingGain: "5000.00", worthGrading: true)
        let tied = Card(cardId: "f", longGain: "150.00", closerLook: "2 of 4 corners seen")

        // A card is on the list because the server gave it a reason, and for no other cause.
        let ordered = CardLogic.closerLookOrder([small, noGain, notListed, longOnly, big, tied])
        #expect(ordered.map(\.cardId) == ["b", "c", "f", "a", "d"])
        var rescan = small
        rescan.cardId = "second-pass"
        rescan.duplicate = "rescan"
        #expect(CardLogic.closerLookOrder([notListed, rescan]).isEmpty)
        let filtered = CardLogic.filterAndSort(cards: [notListed, small, rescan], search: "", batch: "",
                                               filter: .closerLook, sort: .scan, activeSet: nil)
        #expect(filtered.map(\.cardId) == [small.cardId])
    }

    @Test("A card without a scan grade says Not measured, with the corners a scan showed")
    func notMeasuredAndCornersSeen() {
        let measured = Card(cardId: "m1", centeringWorst: "52", scanGrade: "9", centringGrade: "10", cornersSeen: "4")
        #expect(CardLogic.scanEstimateLabel(measured) == "ceiling 9")
        #expect(CardLogic.cornersSeenText(measured) == "4 of 4 corners seen")
        #expect(CardLogic.scanAssessmentText(measured) == "nothing found on the scan")

        // Two corners were cut off: the server gives no scan grade, and none is made up here.
        let partly = Card(cardId: "p1", centeringWorst: "55", scanGrade: "", centringGrade: "10", cornersSeen: "2")
        #expect(CardLogic.scanEstimateLabel(partly) == nil)
        #expect(CardLogic.cornersSeenText(partly) == "2 of 4 corners seen")
        #expect(CardLogic.scanAssessmentText(partly) == "not measured; 2 of 4 corners seen")

        // Corners unseen, but the centring alone limits the card: the server still gives a grade.
        let limited = Card(
            cardId: "l1", centeringWorst: "78", conditionNote: "worn corner", scanGrade: "7",
            centringGrade: "7", cornersSeen: "3"
        )
        #expect(CardLogic.scanEstimateLabel(limited) == "ceiling 7")
        #expect(CardLogic.scanAssessmentText(limited) == "centring 78/22; worn corner")

        // Never measured at all: nothing is said of corners, only that it was not measured.
        let fresh = Card(cardId: "f1")
        #expect(CardLogic.cornersSeenText(fresh) == nil)
        #expect(CardLogic.scanAssessmentText(fresh) == "not measured")
        #expect(CardLogic.notMeasuredLabel == "Not measured")
    }

    @Test("Server times: with a zone, without one, and unreadable")
    func serverTimes() throws {
        let zoned = try #require(CardLogic.parseServerTime("2026-11-20T21:04:33+00:00"))
        #expect(zoned.timeIntervalSince1970 == 1_795_208_673)
        #expect(CardLogic.parseServerTime("2026-11-20T21:04:33Z") == zoned)
        #expect(CardLogic.parseServerTime("2026-11-20T21:04:33.250000+00:00") != nil)

        // No zone: the server's own clock
        let naive = try #require(CardLogic.parseServerTime("2026-11-20T21:04:33"))
        let parts = Calendar.current.dateComponents([.year, .month, .day, .hour, .minute], from: naive)
        #expect(parts.year == 2026 && parts.month == 11 && parts.day == 20 && parts.hour == 21 && parts.minute == 4)
        #expect(CardLogic.parseServerTime("2026-11-20T21:04:33.123456") != nil)

        #expect(CardLogic.parseServerTime("") == nil)
        #expect(CardLogic.parseServerTime("yesterday") == nil)
        #expect(CardLogic.shortServerTime("") == "")
        #expect(CardLogic.shortServerTime("yesterday") == "yesterday")

        // Today's check shows the time of day only; an older one carries its date
        let sameDay = CardLogic.shortServerTime("2026-11-20T21:04:33", now: naive)
        let laterDay = CardLogic.shortServerTime("2026-11-20T21:04:33", now: naive.addingTimeInterval(3 * 86_400))
        #expect(!sameDay.isEmpty && laterDay.count > sameDay.count)
    }

    @Test("Filters and sorts follow the server's figures and booleans")
    func filtersFollowServerFields() {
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
            setAside: "worth grading",
            worth: "12.00",
            gradingGain: "58.00",
            worthGrading: true,
            longGain: "313.00"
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
            longPrice: "200.00",
            worth: "10.00",
            gradingGain: "10.00",
            longGain: "165.00",
            longShot: true
        )
        let unreadCard = Card(cardId: "box01-0003", batch: "box01", position: 3, unread: true)
        let rescanCard = Card(cardId: "box01-0004", batch: "box01", position: 4, sameAs: "box01-0001", duplicate: "rescan")
        // Its prices would make it worth grading by the old device-side sums; the server says
        // it is not (its corners were not measured), and the server is who is asked.
        let notMeasured = Card(
            cardId: "box01-0005",
            batch: "box01",
            position: 5,
            player: "GEORGE BRETT",
            identifyNote: "the card number could not be read",
            priceUngraded: "5.00",
            judgedGrade: "9",
            judgedPrice: "400.00",
            needsLook: true,
            worth: "5.00",
            gradingNote: "the front corners were not measured"
        )

        #expect(CardLogic.scanEstimateLabel(longShotCard) == "ceiling 10")

        let all = [ryan, longShotCard, unreadCard, rescanCard, notMeasured]
        func ids(_ filter: CardFilter, search: String = "", sort: CardSort = .scan) -> [String] {
            CardLogic.filterAndSort(
                cards: all, search: search, batch: "", filter: filter, sort: sort, activeSet: nil
            ).map(\.cardId)
        }

        #expect(ids(.all) == ["box01-0001", "box01-0002", "box01-0003", "box01-0005"])
        #expect(ids(.all, search: "#57") == ["box01-0001"])
        #expect(ids(.unread) == ["box01-0003"])
        #expect(ids(.review) == ["box01-0005"])
        #expect(ids(.worth) == ["box01-0001"])
        #expect(ids(.longshot) == ["box01-0002"])
        #expect(ids(.all, sort: .player) == ["box01-0005", "box01-0001", "box01-0002", "box01-0003"])

        // Worth grading first, then long shots, then cards with any gain, then the rest
        #expect(ids(.all, sort: .gradingGain) == ["box01-0001", "box01-0002", "box01-0003", "box01-0005"])
        #expect(ids(.all, sort: .value) == ["box01-0001", "box01-0002", "box01-0005", "box01-0003"])

        let mini = Card(cardId: "m1", year: "1975", brand: "TOPPS MINI", cardNumber: "228")
        let reg = Card(cardId: "r1", year: "1975", brand: "TOPPS", cardNumber: "228")
        let exactSet = ActiveSetFilter(year: "1975", brand: "TOPPS", name: "1975 Topps")
        #expect(exactSet.matches(reg))
        #expect(!exactSet.matches(mini))
        let copies = ActiveSetFilter(year: "1975", brand: "O-PEE-CHEE", name: "OPC", cardNumbers: ["58A"])
        #expect(copies.matches(Card(cardId: "c1", year: "1975", brand: "O Pee Chee", cardNumber: "#58a")))
        #expect(!copies.matches(Card(cardId: "c2", year: "1975", brand: "O Pee Chee", cardNumber: "58")))
        #expect(!exactSet.matches(Card(cardId: "c3", year: "1975", brand: "TOPPS")))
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

    @Test("Names as they are written: the catalogue's capitals become names, and what is stored is not touched")
    func namesAsTheyAreWritten() throws {
        // players, makers and teams
        #expect(CardLogic.nice("JERRY MUMPHREY") == "Jerry Mumphrey")
        #expect(CardLogic.nice("1981 FLEER") == "1981 Fleer")
        #expect(CardLogic.nice("1975 TOPPS MINI") == "1975 Topps Mini")
        #expect(CardLogic.nice("san diego padres") == "San Diego Padres")
        #expect(CardLogic.nice("") == "")
        // a word begins after a space, a hyphen, a slash, a full stop, a bracket, an ampersand and an apostrophe
        #expect(CardLogic.nice("JOHN O'DONOGHUE") == "John O'Donoghue")
        #expect(CardLogic.nice("J.R. RICHARD") == "J.R. Richard")
        #expect(CardLogic.nice("CHECKLIST 133-264") == "Checklist 133-264")
        #expect(CardLogic.nice("UPPER DECK/SP") == "Upper Deck/Sp")
        #expect(CardLogic.nice("PITCHERS (A-L)") == "Pitchers (A-L)")
        #expect(CardLogic.nice("BATTING & PITCHING LEADERS") == "Batting & Pitching Leaders")
        #expect(CardLogic.nice("3RD BASE") == "3rd Base")
        // Mc is followed by a capital; the s of a possessive is not the start of a word
        #expect(CardLogic.nice("TUG MCGRAW") == "Tug McGraw")
        #expect(CardLogic.nice("WILLIE MCCOVEY") == "Willie McCovey")
        #expect(CardLogic.nice("REGGIE'S 400TH") == "Reggie's 400th")
        #expect(CardLogic.nice("O'SULLIVAN") == "O'Sullivan")
        // what is written in capitals stays in capitals
        #expect(CardLogic.nice("KEN GRIFFEY II") == "Ken Griffey II")
        #expect(CardLogic.nice("CAL RIPKEN III") == "Cal Ripken III")
        #expect(CardLogic.nice("HENRY IV") == "Henry IV")
        #expect(CardLogic.nice("AL MVP") == "Al MVP")
        #expect(CardLogic.nice("RBI LEADERS") == "RBI Leaders")
        #expect(CardLogic.nice("ERA LEADERS") == "ERA Leaders")
        #expect(CardLogic.nice("POKEMON TCG") == "Pokemon TCG")
        #expect(CardLogic.nice("PSA 10") == "PSA 10")
        #expect(CardLogic.nice("TEAM USA") == "Team USA")
        // (only as words of their own)
        #expect(CardLogic.nice("ERASMO RAMIREZ") == "Erasmo Ramirez")
        #expect(CardLogic.nice("IVAN DE JESUS") == "Ivan De Jesus")

        // a card's title and the line under it are written so; the card itself keeps the capitals
        let state = try JSONDecoder().decode(AppState.self, from: Data("""
        {"library": "/tmp/my_cards", "cards": [
          {"card_id": "box01-0001", "batch": "box01", "position": 1, "player": "TUG MCGRAW",
           "year": "1981", "brand": "FLEER", "card_number": "657"},
          {"card_id": "box01-0002", "batch": "box01", "position": 2}
        ], "batches": ["box01"], "sets": []}
        """.utf8))
        let card = state.cards[0]
        #expect(CardLogic.displayTitle(card) == "Tug McGraw")
        #expect(CardLogic.displaySubtitle(card) == "1981 Fleer #657")
        #expect(card.player == "TUG MCGRAW" && card.brand == "FLEER")
        // a card that was not read is shown by its id, as it is
        #expect(CardLogic.displayTitle(state.cards[1]) == "box01-0002")
        #expect(CardLogic.displaySubtitle(state.cards[1]) == "box01-0002")
    }

    @Test("URL normalization accepts bare host:port, LAN IPs, and HTTPS Tailscale URLs")
    func urlNormalization() {
        #expect(APIClient.normalizeURLString("192.168.1.42:8765/")?.absoluteString == "http://192.168.1.42:8765")
        #expect(APIClient.normalizeURLString("https://my-mac.ts.net:8765")?.absoluteString == "https://my-mac.ts.net:8765")
        #expect(APIClient.normalizeURLString("   ") == nil)
    }

    @Test("Unified headline grade prioritizes own grade, then AI grade, then scan fallback")
    func unifiedPrimaryGradeFilterAndSort() {
        let own9 = Card(cardId: "c1", scanGrade: "7", ownGrade: "9", aiGrade: "6", aiExpected: "6.2")
        let ai9 = Card(cardId: "c2", scanGrade: "7", aiGrade: "9", aiExpected: "8.8")
        let ai7Scan9 = Card(cardId: "c3", scanGrade: "9", aiGrade: "7", aiExpected: "7.1")
        let scan9Only = Card(cardId: "c4", scanGrade: "9")
        let ungraded = Card(cardId: "c5")

        #expect(CardLogic.primaryGrade(of: own9) == 9)
        #expect(CardLogic.primaryGrade(of: ai9) == 9)
        #expect(CardLogic.primaryGrade(of: ai7Scan9) == 7)
        #expect(CardLogic.primaryGrade(of: scan9Only) == 9)
        #expect(CardLogic.primaryGrade(of: ungraded) == nil)
        #expect(CardFilter.top.label == "PSA 9 or 10")

        let deck = [ungraded, ai7Scan9, scan9Only, ai9, own9]
        let top = CardLogic.filterAndSort(cards: deck, search: "", batch: "", filter: .top, sort: .grade, activeSet: nil)
        #expect(top.map(\.cardId) == ["c1", "c2", "c4"])

        let sorted = CardLogic.filterAndSort(cards: deck, search: "", batch: "", filter: .all, sort: .grade, activeSet: nil)
        #expect(sorted.map(\.cardId) == ["c1", "c2", "c4", "c3", "c5"])
    }
}

/// What the mock server was sent, by path.
private final class RequestLog: @unchecked Sendable {
    struct Entry {
        let query: String
        let body: Data
        var json: [String: Any] {
            (try? JSONSerialization.jsonObject(with: body)) as? [String: Any] ?? [:]
        }
    }

    private let lock = NSLock()
    private var entries: [String: Entry] = [:]

    func record(path: String, query: String, body: Data) {
        lock.lock()
        defer { lock.unlock() }
        entries[path] = Entry(query: query, body: body)
    }

    func last(path: String) -> Entry? {
        lock.lock()
        defer { lock.unlock() }
        return entries[path]
    }
}

private final class MockURLProtocol: URLProtocol, @unchecked Sendable {
    nonisolated(unsafe) static var handler: ((URLRequest) throws -> (HTTPURLResponse, Data))?

    /// The body of a request as URLSession hands it to a protocol: as a stream.
    static func bodyData(of request: URLRequest) -> Data {
        if let body = request.httpBody { return body }
        guard let stream = request.httpBodyStream else { return Data() }
        stream.open()
        defer { stream.close() }
        var data = Data()
        var buffer = [UInt8](repeating: 0, count: 4096)
        while stream.hasBytesAvailable {
            let read = stream.read(&buffer, maxLength: buffer.count)
            if read <= 0 { break }
            data.append(buffer, count: read)
        }
        return data
    }

    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    override func startLoading() {
        guard let handler = Self.handler else {
            client?.urlProtocol(self, didFailWithError: URLError(.badServerResponse))
            return
        }
        do {
            let (response, data) = try handler(request)
            if response.statusCode == 307, let location = response.value(forHTTPHeaderField: "Location"),
               let url = URL(string: location) {
                var redirected = request
                redirected.url = url
                client?.urlProtocol(self, wasRedirectedTo: redirected, redirectResponse: response)
                // A delegate that declines the redirect receives the original response.
            }
            client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
            client?.urlProtocol(self, didLoad: data)
            client?.urlProtocolDidFinishLoading(self)
        } catch {
            client?.urlProtocol(self, didFailWithError: error)
        }
    }

    override func stopLoading() {}
}

@Suite("AppAppearance")
struct AppAppearanceTests {
    @Test("Appearance maps to ColorScheme and persists across AppStore instances")
    @MainActor
    func appearancePersistsInUserDefaults() {
        #expect(AppAppearance.system.colorScheme == nil)
        #expect(AppAppearance.light.colorScheme == .light)
        #expect(AppAppearance.dark.colorScheme == .dark)

        let suite = "com.cardgrading.tests.appearance.\(UUID().uuidString)"
        let defaults = UserDefaults(suiteName: suite)!
        defer { defaults.removePersistentDomain(forName: suite) }

        let first = AppStore(userDefaults: defaults)
        #expect(first.appearance == .system)
        first.appearance = .dark

        let second = AppStore(userDefaults: defaults)
        #expect(second.appearance == .dark)
        second.appearance = .light

        let third = AppStore(userDefaults: defaults)
        #expect(third.appearance == .light)
    }
}

@Test func missingGradePricesDoNotShowAFalseProbability() throws {
    let decoder = JSONDecoder()
    let noPrices = try decoder.decode(Card.self, from: Data(#"{"card_id":"empty"}"#.utf8))
    #expect(noPrices.aiEV == nil)
    let partial = try decoder.decode(Card.self, from: Data("""
    {"card_id":"partial","ai_ev":{"p_profitable":1.0,"expected_net":70,"p_covered":0.0}}
    """.utf8))
    #expect(partial.aiEV?.expectedNet == 70)
    #expect(partial.aiEV?.profitChance == nil)
    #expect(AIGradeValue(pProfitable: 0.8, pCovered: 0.7).profitChance == nil)
    #expect(AIGradeValue(pProfitable: 0.8, pCovered: 1).profitChance == 0.8)
    let hypothetical = try decoder.decode(AIGradeValue.self, from: Data("""
    {"p_profitable":0.2,"expected_net":379,"p_covered":1,"above_limit":true}
    """.utf8))
    #expect(hypothetical.aboveLimit && hypothetical.profitChance == nil && hypothetical.expectedNet == 379)
}

extension CardGradingKitTests {
    @Test("PSA results are bound to a server submission and preserve certificate digits")
    func gradingHistoryContract() async throws {
        let seen = RequestLog()
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [MockURLProtocol.self]
        let api = APIClient(baseURL: URL(string: "http://library.test")!, session: URLSession(configuration: config))
        MockURLProtocol.handler = { request in
            let url = request.url!
            seen.record(path: url.path, query: url.query ?? "", body: MockURLProtocol.bodyData(of: request))
            let body = """
            {"card_id":"A","capture_id":"cap","specimen_id":"copy","original_card_id":"A",
             "today":"2026-12-17","blocked":"","version":"v1","captures":[{"card_id":"A","capture_id":"cap"}],
             "records":[{"id":"order","status":"submitted","reference":"test","submitted":"2026-12-17",
             "card_id":"A","ai_grade":"7","ai_model":"old"}]}
            """
            return (HTTPURLResponse(url: url, statusCode: 200, httpVersion: nil, headerFields: nil)!, Data(body.utf8))
        }
        defer { MockURLProtocol.handler = nil }
        let history = try await api.gradingHistory("A")
        #expect(seen.last(path: "/api/grading")?.query == "card_id=A")
        #expect(history.latest?.aiGrade == "7" && history.specimenID == "copy")
        _ = try await api.recordGrading(history, action: .returned(day: history.today, certificate: "01234567",
            grade: "8", evidence: "PSA holder", confirmed: true))
        let result = try #require(seen.last(path: "/api/grading")?.json)
        #expect(result["version"] as? String == "v1" && result["submission_id"] as? String == "order")
        #expect(result["certificate"] as? String == "01234567" && result["confirmed"] as? Bool == true)
        #expect(result["ai_grade"] == nil)
        _ = try await api.recordGrading(history, action: .void(confirmed: true))
        #expect(seen.last(path: "/api/grading")?.json["action"] as? String == "void")
    }
}

extension CardGradingKitTests {
    private func returnCard(_ changes: [String: Any] = [:], omit: [String] = []) throws -> Card {
        var row: [String: Any] = [
            "card_id": "A", "specimen_id": "copy", "capture_id": "cap", "image_revision": "3",
            "front_file": "f.jpg", "back_file": "b.jpg", "player": "Pat Hayes", "card_number": "12",
            "year": "1977", "brand": "Test", "grading_status": "conflict", "grading_conflict": "Check this copy.",
            "ai_grade": "10", "scan_grade": "10", "ai_expected": "9.9", "ai_prob_map": ["10": 1],
            "price_ungraded": "5", "price_psa10": "100", "price_product": "entered by hand",
            "judged_grade": "10", "judged_price": "100", "grading_gain": "75", "long_gain": "95",
            "worth_grading": true, "long_shot": true, "value": "11", "own_grade": "10", "triage": "submit",
            "price_unconfirmed": false, "submission_eligible": true,
            "set_aside": "possible miscut, check both faces; worth grading: about $75 after the fee as a PSA 10",
            "location": ["box": "Blue", "row": "2", "divider": "", "binder": "", "page": "", "slot": "",
                         "title": "PSA 7 · Blue · 2", "container": "Blue", "custom": true] as [String: Any],
            "ladder": [["grade": "10", "price": "100", "net": "80", "mark": "judged"]],
            "grade_review": ["front_corners": 4, "back_corners": 4, "edge_status": "clear"] as [String: Any],
            "review_summary": ["recommendation": "PSA 7", "reason": "Certificate 0000047.", "source": "owner",
                               "grade": 10, "comparison": ["grade": 10, "fee": 2000, "price": 10000, "raw": 500,
                                                            "gain": 7500, "above_limit": false] as [String: Any]] as [String: Any],
        ]
        row.merge(changes) { _, value in value }
        for key in omit { row[key] = nil }
        return try JSONDecoder().decode(Card.self, from: JSONSerialization.data(withJSONObject: row))
    }

    private func returnedHistory(_ changes: [String: Any] = [:], record: [String: String]? = nil) throws -> GradingHistory {
        let original = ["id": "order", "status": "returned", "card_id": "A", "ai_grade": "9", "ai_model": "old",
                        "submitted": "2026-12-11", "player": "JAY FIELDS", "year": "1975", "brand": "Test",
                        "card_number": "007", "grade": "7", "certificate": "0000047", "reference": "order 1"]
        var body: [String: Any] = [
            "card_id": "A", "capture_id": "cap", "specimen_id": "copy", "original_card_id": "A",
            "today": "2026-12-29", "version": "v2", "blocked": "Check the originals.", "records": [record ?? original],
            "captures": [["card_id": "A", "capture_id": "cap"]],
        ]
        body.merge(changes) { _, value in value }
        return try JSONDecoder().decode(GradingHistory.self, from: JSONSerialization.data(withJSONObject: body))
    }

    @Test("A disputed return never projects a grade or a payout and preserves the submitted history separately")
    func returnConflictProjection() throws {
        let variants: [[String: Any]] = [
            [:], ["grading_status": "returned"], ["grading_conflict": ""],
            ["grading_status": "submitted"], ["grading_status": ""],
            ["grading_status": "odd", "grading_conflict": ""], ["grading_status": true, "grading_conflict": ""],
            ["grading_status": "returned", "grading_conflict": false],
            ["grading_status": "returned", "grading_conflict": NSNull()],
        ]
        let legacy = try returnCard(["grading_status": "returned"], omit: ["grading_conflict"])
        let partial = try returnCard(["grading_status": "returned", "grading_conflict": ""], omit: ["capture_id"])
        let hidden = try returnCard(omit: ["grading_status", "grading_conflict", "capture_id", "specimen_id"])
        for card in try variants.map({ try returnCard($0) }) + [legacy, partial, hidden] {
            let reopened = try JSONDecoder().decode(Card.self, from: JSONEncoder().encode(card))
            for c in [card, reopened] {
                #expect(c.hasGradingConflict && c.gradingIssue?.isEmpty == false && c.aiGradingPaused)
                #expect(c.review.recommendation == "Check PSA history" && c.review.grade == nil && c.review.source == .none)
                #expect(c.review.reason == c.gradingIssue && c.review.comparison == nil && c.review.interval == nil)
                let state = c.gradingStatus == "submitted" ? "At PSA · Check PSA history" : "Check PSA history"
                #expect(c.reviewSummary == nil && c.location?.title == state + " · Blue · 2")
                #expect(c.setAside == "possible miscut, check both faces")
                #expect(c.ownGrade == "10" && c.value == "11" && c.location?.box == "Blue")
                #expect(c.priceUngraded == "5" && c.pricePsa10 == "100")
                #expect(c.ladder.first?.price == "100" && c.ladder.first?.net == "" && c.ladder.first?.mark == "")
                #expect(!c.canRequestAIGrade && !c.canBatchAIGrade && !c.hasAIGrade && c.gradeAction(expanded: true) == nil)
                #expect(CardLogic.primaryGrade(of: c) == nil && c.visibleEvidenceLimit == nil && c.aiProbabilities.isEmpty)
                #expect(!c.hasSubmissionQuote && c.gradingGainAmount == nil && c.longGainAmount == nil && c.aiEV == nil)
                #expect(c.personalGradeScenario == nil && !c.worthGrading && !c.longShot && c.unreliableSubmission)
            }
        }
        #expect(legacy.gradingStatus == "returned")
        let verified = try returnCard(["grading_status": "returned", "grading_conflict": ""])
        let copy = try JSONDecoder().decode(Card.self, from: JSONEncoder().encode(verified))
        #expect(!copy.hasGradingConflict && copy.gradingConflict == "" && copy.gradingStatus == "returned")
        let box: [String: Any] = ["box": "PSA 10", "row": "2", "binder": "", "divider": "", "page": "",
                                  "slot": "", "title": "PSA 10 · 2", "container": "PSA 10", "custom": true]
        let normal = try returnCard(["grading_status": "", "grading_conflict": "", "location": box],
                                    omit: ["review_summary"])
        #expect(!normal.hasGradingConflict && normal.location?.title == "PSA 10 · 2")
        let ordinary = Card(cardId: "B", frontFile: "b.jpg", aiGrade: "6")
        let ranked = CardLogic.filterAndSort(cards: [legacy, ordinary], search: "", batch: "",
                                             filter: .all, sort: .grade, activeSet: nil)
        #expect(ranked.first?.cardId == "B")
        #expect(copy.location?.title == "PSA 7 · Blue · 2" && copy.reviewSummary?.reason == "Certificate 0000047.")
    }

    @Test("A saved return stays historical even with a matching title, a missing label, or a separate linked record")
    func returnConflictHistory() throws {
        let same = try returnCard(["player": "JAY FIELDS", "year": "1975", "card_number": "007"])
        let switched = try returnCard()
        let history = try returnedHistory()
        for card in [same, switched] {
            let access = try #require(history.access(for: card))
            #expect(access.warning == history.blocked && !access.canSubmit && !access.canReturn && access.canVoid)
        }
        let record = try #require(history.latest)
        #expect(record.submittedIdentity == "Jay Fields · 1975 · Test · #007 · A")
        #expect(record.historicalTitle == "Historical PSA return" && record.certificate == "0000047")
        let missing = try returnedHistory(record: ["id": "order", "status": "returned"])
        #expect(missing.latest?.submittedIdentity == "Original identity unavailable · Original card ID unavailable")
        #expect(missing.latest?.historicalTitle == "Historical PSA return" && missing.access(for: same)?.canVoid == false)
        let linked = try returnedHistory(["specimen_id": "separate", "captures": []])
        #expect(linked.access(for: same)?.canVoid == true && linked.access(for: same)?.canReturn == false)
        let duplicate = ["id": "order", "status": "returned", "card_id": "A"]
        let repeated = try returnedHistory(["records": [duplicate, duplicate]])
        #expect(repeated.access(for: same)?.canVoid == false && !repeated.permits(.void(confirmed: true)))
        let other = try returnedHistory(record: ["id": "order", "status": "returned", "card_id": "B"])
        #expect(other.access(for: same)?.canVoid == false && !other.permits(.void(confirmed: true)))
        let verified = try returnCard(["grading_status": "returned", "grading_conflict": ""])
        let current = try returnedHistory(["blocked": ""])
        #expect(current.access(for: verified)?.canSubmit == true)
        let unknown = try returnedHistory(["blocked": ""], record: ["id": "bad", "status": "returned", "card_id": "B"])
        #expect(unknown.access(for: verified)?.canSubmit == false)
        #expect(!unknown.permits(.submit(day: "2026-12-29", reference: "wrong copy")))
        let justVoided = try returnedHistory(["blocked": ""], record: ["id": "bad", "status": "voided", "card_id": "A"])
        #expect(justVoided.latest == nil && justVoided.access(for: verified)?.canVoid == false)
        #expect(justVoided.access(for: verified)?.canSubmit == false)
        for fields: [String: Any] in [["card_id": "B"], ["capture_id": "other"], ["specimen_id": "other"],
                                     ["captures": [] as [String], "blocked": ""],
                                     ["captures": [["card_id": "B", "capture_id": "cap"]]]] {
            let mismatch = try returnedHistory(fields)
            #expect(mismatch.access(for: same) == nil)
        }
    }

    @Test("Switching copies, libraries, identities or face revisions invalidates an open historical confirmation")
    func returnConflictScope() throws {
        let card = try returnCard()
        func key(_ value: Card, source: String = "local", version: Int = 3, online: Bool = true) -> [String] {
            value.gradingHistoryKey(source: source, imageVersion: version, online: online)
        }
        #expect(key(card) != key(card, source: "other") && key(card) != key(card, version: 4) && key(card) != key(card, online: false))
        for field in ["card_id", "capture_id", "specimen_id", "front_file", "back_file", "front_original", "back_original",
                      "year", "brand", "card_number", "player", "card_code", "image_revision", "edit_version",
                      "grading_status", "grading_conflict"] {
            let changed = try returnCard([field: "replacement"])
            #expect(key(changed) != key(card))
        }
    }

    @Test("A disputed copy is never prepared for rollers, queued by a stale plan or given a gain")
    @MainActor func returnConflictRoutes() throws {
        let suite = "CardGradingTests.\(UUID())"
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        let store = AppStore(userDefaults: defaults)
        let card = try returnCard(["grading_status": "", "grading_conflict": "Check the submitted copy.",
                                   "triage": "", "value": "", "price_ungraded": "", "own_grade": ""])
        #expect(store.requiresNonFeederCapture(card))
        let queued = try returnCard()
        store.state.cards = [queued]
        #expect(store.submissionValuesHeld && store.submissionNet == nil)
        let stale = try JSONDecoder().decode(GradeDecision.self, from: Data(#"""
        {"card_id":"A","edit_version":"v1","group":"ready","reason":"Ready","queued":false,"in_focus":true,
         "inspection":{"checks":{},"note":"","stale":false},"cost":2000,"gain":7500,"ladder":[]}
        """#.utf8))
        #expect(stale.matches("hold", card: card) && !stale.matches("ready", card: card) && !stale.matches("focus", card: card))
        let attempts: [GradingCenterAction] = [.add("A"), .recheck("A"), .propose, .queue(["B","A"])]
        for action in attempts { #expect(action.blockedByGradingConflict(in: [card], proposed: ["A"])) }
        #expect(!GradingCenterAction.remove("A").blockedByGradingConflict(in: [card], proposed: ["A"]))
        #expect(!GradingCenterAction.add("B").blockedByGradingConflict(in: [card], proposed: ["A"]))
    }

    @Test("A blocked submission only permits voiding its own original record after deliberate confirmation")
    func returnConflictCorrections() async throws {
        let history = try returnedHistory()
        let pendingRecord = ["id": "pending", "card_id": "A", "status": "submitted"]
        let pending = try returnedHistory(record: pendingRecord)
        let unblocked = try returnedHistory(["blocked": ""], record: pendingRecord)
        let card = try returnCard(["grading_status": "submitted", "grading_conflict": ""], omit: ["review_summary", "location"])
        #expect(card.gradingStatus == "submitted" && !card.hasGradingConflict)
        #expect(pending.latest?.historicalTitle == "At PSA · Original submission" && pending.latest?.grade == nil)
        #expect(unblocked.access(for: card)?.canReturn == true && pending.access(for: card)?.canReturn == false)
        let send = GradingAction.returned(day: "2026-12-29", certificate: "0000048", grade: "6",
                                           evidence: "PSA holder", confirmed: true)
        let seen = RequestLog()
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [MockURLProtocol.self]
        let api = APIClient(baseURL: URL(string: "http://library.test")!, session: URLSession(configuration: config))
        MockURLProtocol.handler = { request in
            seen.record(path: request.url!.path, query: "", body: MockURLProtocol.bodyData(of: request))
            let body = #"""
            {"card_id":"A","capture_id":"cap","specimen_id":"copy","original_card_id":"A",
             "today":"2026-12-29","blocked":"","version":"v3","captures":[{"card_id":"A","capture_id":"cap"}],
             "records":[{"id":"order","card_id":"A","status":"voided","grade":"7","certificate":"0000047"}]}
            """#
            return (HTTPURLResponse(url: request.url!, statusCode: 200, httpVersion: nil, headerFields: nil)!, Data(body.utf8))
        }
        defer { MockURLProtocol.handler = nil }
        let blocked: [(GradingHistory, GradingAction)] = [
            (history, .void(confirmed: false)), (history, .submit(day: "2026-12-29", reference: "")),
            (history, send), (pending, send), (try returnedHistory(["version": ""]), .void(confirmed: true)),
        ]
        for (record, action) in blocked {
            await #expect(throws: APIError.self) { _ = try await api.recordGrading(record, action: action) }
        }
        #expect(seen.last(path: "/api/grading") == nil)
        let updated = try await api.recordGrading(history, action: .void(confirmed: true))
        let payload = try #require(seen.last(path: "/api/grading")?.json)
        #expect(payload["action"] as? String == "void" && payload["confirmed"] as? Bool == true)
        #expect(payload["version"] as? String == "v2" && payload["submission_id"] as? String == "order")
        #expect(payload["card_id"] as? String == "A" && payload["certificate"] == nil)
        #expect(updated.latest == nil && updated.records.first?.historicalTitle == "Voided submission")
        await #expect(throws: APIError.self) { _ = try await api.gradingHistory("wrong") }
    }

    @Test("Grading history keys and access update on shared, page-dispute, verify and linked holds while preserving void")
    @MainActor func gradingHistoryUpdatesOnOwnershipHolds() throws {
        let suite = "CardGradingTests.\(UUID())"
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        let store = AppStore(userDefaults: defaults)

        let clean = try returnCard(["grading_status": "returned", "grading_conflict": ""], omit: ["review_summary"])
        let submitted = try returnCard(["grading_status": "submitted", "grading_conflict": ""], omit: ["review_summary", "location"])
        let returned = try returnedHistory(["blocked": ""])
        let pending = try returnedHistory(["blocked": ""], record: ["id": "pending", "card_id": "A", "status": "submitted"])

        // Positive baseline: clean card permits submit/return and produces a stable key.
        store.state.cards = [clean]
        let baseKey = clean.gradingHistoryKey(source: "local", imageVersion: 1, online: true)
        let baseStoreKey = store.gradingHistoryKey(for: clean)
        let cleanAccess = try #require(store.gradingHistoryAccess(returned, for: clean))
        #expect(cleanAccess.warning.isEmpty && cleanAccess.canSubmit && cleanAccess.canVoid)
        let pendingAccess = try #require(pending.access(for: submitted))
        #expect(pendingAccess.warning.isEmpty && pendingAccess.canReturn && pendingAccess.canVoid)

        // Direct shared_image, page_dispute, shared_faces, verify action and position_conflict invalidate key and block submit/return.
        let heldVariants: [[String: Any]] = [
            ["shared_image": true],
            ["page_dispute": true],
            ["shared_faces": "A front · B back"],
            ["grade_review": ["action": "verify", "ai_paused": true]],
            ["position_conflict": true],
        ]
        for fields in heldVariants {
            let held = try returnCard(["grading_status": "returned", "grading_conflict": ""].merging(fields) { _, v in v },
                                      omit: ["review_summary"])
            #expect(held.gradingHistoryKey(source: "local", imageVersion: 1, online: true) != baseKey)
            let access = try #require(returned.access(for: held))
            #expect(!access.warning.isEmpty && !access.canSubmit && !access.canReturn && access.canVoid)
            let heldSubmitted = try returnCard(["grading_status": "submitted", "grading_conflict": ""].merging(fields) { _, v in v },
                                               omit: ["review_summary", "location"])
            let returnAccess = try #require(pending.access(for: heldSubmitted))
            #expect(!returnAccess.warning.isEmpty && !returnAccess.canReturn && returnAccess.canVoid)
        }

        // Linked rescan shared hold updates store.gradingHistoryKey and blocks submit/return while keeping void accessible.
        store.state.cards = [
            clean,
            Card(cardId: "A_rescan", batch: "box01", sameAs: "A", duplicate: "rescan",
                 sharedImage: true, sharedFaces: "A_rescan back · Z front"),
        ]
        #expect(store.gradingHistoryKey(for: clean) != baseStoreKey)
        let linkedAccess = try #require(store.gradingHistoryAccess(returned, for: clean))
        #expect(linkedAccess.warning.contains("A_rescan back · Z front"))
        #expect(!linkedAccess.canSubmit && !linkedAccess.canReturn && linkedAccess.canVoid)
    }

    @Test("An open PSA editor notices a pending read or a hold on a linked capture")
    @MainActor func historyTracksDecisionsAcrossCopies() throws {
        let suite = "CardGradingTests.\(UUID())"
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        let store = AppStore(userDefaults: defaults)
        let clean = try returnCard(["grading_status": "submitted", "grading_conflict": ""], omit: ["review_summary", "location"])
        let pending = try returnedHistory(["blocked": ""], record: ["id": "pending", "card_id": "A", "status": "submitted"])
        var peer = Card(cardId: "R", batch: "box01", sameAs: "A", duplicate: "rescan")
        store.state.cards = [clean, peer]
        let key = store.gradingHistoryKey(for: clean)
        #expect(store.gradingHistoryAccess(pending, for: clean)?.canReturn == true)
        func held() throws {
            let access = try #require(store.gradingHistoryAccess(pending, for: clean))
            #expect(!access.warning.isEmpty && !access.canReturn && access.canVoid)
            #expect(store.gradingHistoryKey(for: clean) != key)
        }
        store.deviceReadingCardIds.insert(peer.cardId)
        try held()
        store.deviceReadingCardIds.removeAll()
        peer.gradeReview = try JSONDecoder().decode(GradeReview.self, from: Data(#"{"action":"verify","ai_paused":true}"#.utf8))
        store.state.cards = [clean, peer]
        try held()
        peer.gradeReview = nil
        peer.positionConflict = true
        store.state.cards = [clean, peer]
        try held()
        peer.positionConflict = nil
        peer.gradingStatus = "conflict"
        peer.gradingConflict = "Two submissions need review"
        store.state.cards = [clean, peer]
        try held()
        peer.duplicate = ""
        store.state.cards = [clean, peer]
        #expect(store.gradingHistoryKey(for: clean) == key)
        #expect(store.gradingHistoryAccess(pending, for: clean)?.canReturn == true)
    }
}
