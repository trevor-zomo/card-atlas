#if os(macOS)
import Foundation
import Testing
@testable import CardGradingKit

@Suite("Explicit local Mac reader starts")
struct MacReaderLaunchTests {
    private let program = "/Card Atlas/.venv/bin/card-grading-app"
    private let helper = "/Card Atlas/apple/.build/release/CardAtlasReader"
    private let library = URL(fileURLWithPath: "/private/tmp", isDirectory: true)

    private func plan(_ reader: Bool, program: String? = nil, share: Bool = true, model: String = "http://reader.invalid") -> LocalServerLaunch {
        LocalServerLaunch(program: program ?? self.program, library: library, port: 8765, token: "saved",
                          shareOnLAN: share, modelURLs: model, macReaderOnly: reader)
    }

    private func reply(_ capability: String = "") throws -> PingInfo {
        let json = #"{"ok":true,"app":"card-grading","library":"/private/tmp","library_key":"A"\#(capability)}"#
        return try JSONDecoder().decode(PingInfo.self, from: Data(json.utf8))
    }

    @Test("A child that would inherit different credentials needs an explicit access token before launch")
    func inheritedToken() {
        for strict in [false, true] {
            let blank = LocalServerLaunch(program: program, library: library, port: 8765, token: "",
                                          shareOnLAN: false, modelURLs: "", macReaderOnly: strict)
            let env = ["CARD_GRADING_APP_TOKEN": "test-value-only"]
            let issue = blank.tokenIssue(in: env)
            #expect(issue?.contains("access token") == true)
            #expect(issue?.contains("test-value-only") == false)
            #expect(blank.tokenIssue(in: [:]) == nil)
            #expect(blank.tokenIssue(in: ["CARD_GRADING_APP_TOKEN": "  \n"]) == nil)
            #expect(plan(strict).tokenIssue(in: env) == nil)
        }
    }

    @Test("Both launches keep the scanner lock location and isolate Python from the parent shell")
    func pythonEnvironment() {
        let removed = ["PYTHONHOME", "PYTHONPATH", "PYTHONUSERBASE", "PYTHONEXECUTABLE",
                       "PYTHONPYCACHEPREFIX", "__PYVENV_LAUNCHER__", "CARD_GRADING_APP_TOKEN"]
        let required = ["PYTHONNOUSERSITE", "PYTHONSAFEPATH", "PYTHONDONTWRITEBYTECODE", "PYTHONUNBUFFERED"]
        var parent = ["HOME": "/fixture/home", "PATH": "/fixture/bin", "SANE_CONFIG_DIR": "/fixture/sane"]
        for key in removed + required { parent[key] = "other" }
        for strict in [false, true] {
            let child = plan(strict).childEnvironment(from: parent)
            for key in removed { #expect(child[key] == nil) }
            for key in required { #expect(child[key] == "1") }
            #expect(child["HOME"] == parent["HOME"] && child["SANE_CONFIG_DIR"] == parent["SANE_CONFIG_DIR"])
            #expect(child["PATH"]?.hasSuffix(":/fixture/bin") == true)
            #expect(parent["PYTHONPATH"] == "other")
        }
    }

    @Test("No network defaults or saved sharing on a Mac reader launch")
    func arguments() {
        let reader = plan(true)
        #expect(!reader.shared)
        #expect(reader.arguments == [
            "--library", library.path, "--port", "8765", "--host", "127.0.0.1", "--no_browser",
            "--mac-reader-only", "--url", "", "--grader-url", "", "--token", "saved"
        ])
        let standard = plan(false)
        #expect(standard.shared)
        #expect(standard.arguments == [
            "--library", library.path, "--port", "8765", "--host", "0.0.0.0", "--no_browser",
            "--url", "http://reader.invalid", "--token", "saved"
        ])
        let local = plan(false, share: false, model: "")
        #expect(!local.arguments.contains("--url") && !local.shared)
    }

    @Test("Require the selected checkout and its release helper without probing other programs")
    func setup() {
        #expect(plan(true).readerSetupIssue { $0 == program }?.contains("release") == true)
        #expect(plan(true).readerSetupIssue { $0 == helper }?.contains(".venv") == true)
        #expect(plan(true, program: "/usr/local/bin/card-grading-app").readerSetupIssue { _ in true } != nil)
        #expect(plan(true).readerSetupIssue { $0 == program || $0 == helper } == nil)
        #expect(plan(false).readerSetupIssue { _ in false } == nil)
    }

    @Test("Window opening never probes or starts in reader mode. An active listener is never adopted.")
    @MainActor func startChoice() async throws {
        let reader = plan(true), regular = plan(false)
        let active = try reply(), matching = try reply(#","mac_reader_only":true"#)
        let automatic = await reader.action(intentional: false) {
            Issue.record("Probed while opening a window")
            return active
        }
        #expect(automatic == .wait)
        for ping in [active, matching] {
            let result = await reader.action(intentional: true) { ping }
            #expect(result == .occupied)
        }
        let refusal = await reader.action(intentional: true) { throw APIError.httpError(403, "Busy") }
        #expect(refusal == .occupied)
        let unknown = await reader.action(intentional: true) { throw APIError.networkError("Unavailable") }
        #expect(unknown == .occupied)
        let timedOut = await reader.action(intentional: true) { throw URLError(.timedOut) }
        #expect(timedOut == .occupied)
        let free = await reader.action(intentional: true) { throw LocalConnectionRefused() }
        #expect(free == .start)
        let attached = await regular.action(intentional: false) { active }
        #expect(attached == .attach(active))
    }

    @Test("Only an exact loopback child library and affirmative mode can open")
    func verifiesMode() throws {
        let reader = plan(true)
        for flag in ["", #","mac_reader_only":null"#, #","mac_reader_only":"true""#,
                     #","mac_reader_only":1"#, #","mac_reader_only":false"#] {
            let ping = try reply(flag)
            #expect(!reader.accepts(ping))
            #expect(plan(false).accepts(ping))
        }
        var verified = try reply(#","mac_reader_only":true"#)
        #expect(reader.accepts(verified))
        verified.libraryKey = nil
        #expect(!reader.accepts(verified))
        verified.libraryKey = "  "
        #expect(!reader.accepts(verified))
        verified.libraryKey = "A"
        verified.library += " 2"
        #expect(!reader.accepts(verified))
        verified.library = library.path
        verified.app = "something-else"
        #expect(!reader.accepts(verified))
        verified.app = "card-grading"
        verified.ok = false
        #expect(!reader.accepts(verified))
    }

    @Test("Resolve Finder and Python aliases to the same existing directory")
    func resolvesLibrary() throws {
        let root = "/private/tmp/CardAtlas Test " + UUID().uuidString
        let files = FileManager.default
        try files.createDirectory(atPath: root, withIntermediateDirectories: false)
        defer { try? files.removeItem(atPath: root) }
        let expected = root + "/Box 1"
        try files.createDirectory(atPath: expected, withIntermediateDirectories: false)
        try files.createSymbolicLink(atPath: root + "/Selected", withDestinationPath: expected)
        let selected = URL(fileURLWithPath: String(root.dropFirst("/private".count)) + "/Selected", isDirectory: true)
        let launch = LocalServerLaunch(program: program, library: selected, port: 8765,
                                       token: "", shareOnLAN: false, modelURLs: "", macReaderOnly: true)
        var active = try reply(#","mac_reader_only":true"#)
        active.library = expected
        #expect(launch.accepts(active))
        active.library = root + "/Box 2"
        #expect(!launch.accepts(active))
        try files.removeItem(atPath: expected)
        active.library = expected
        #expect(!launch.accepts(active))
    }
}
#endif
