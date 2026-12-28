#if canImport(AppKit)
import AppKit
import Testing

/// The system draws nothing for the name of an icon that it does not know, and does not say so.
@Test func everyIconThatTheAppsNameExists() throws {
    let sources = URL(fileURLWithPath: #filePath).deletingLastPathComponent()
        .appendingPathComponent("../../Sources/CardGradingApp").standardizedFileURL
    let files = try #require(FileManager.default.enumerator(at: sources, includingPropertiesForKeys: nil))
        .compactMap { $0 as? URL }.filter { $0.pathExtension == "swift" }
    var names: Set<String> = []
    for file in files {
        for line in try String(contentsOf: file, encoding: .utf8).split(separator: "\n")
        where line.contains("systemImage") || line.contains("systemName") || line.contains("symbol:") {
            names.formUnion(line.matches(of: /"([a-z0-9]+(?:\.[a-z0-9]+)+)"/).map { String($0.1) })
        }
    }
    #expect(names.count > 60)
    #expect(names.filter { NSImage(systemSymbolName: $0, accessibilityDescription: nil) == nil }.sorted() == [])
}
#endif
