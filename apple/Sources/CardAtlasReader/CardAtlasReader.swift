#if os(macOS)
import CardGradingKit
import Darwin
import Foundation
import ImageIO

private enum InputError: Error { case invalidGuide, pipe }

/// The app's cache decoder tolerates older or incomplete guides. A dropped set or row
/// could turn an ambiguous match into an apparent unique one, so verify the export here.
private struct Start: Decodable {
    private enum Key: String, CodingKey { case version, guide, format, sets, cards }
    let matcher: GuideMatcher

    init(from decoder: Decoder) throws {
        let packet = try decoder.container(keyedBy: Key.self)
        guard try packet.decode(Int.self, forKey: .version) == 1 else { throw InputError.invalidGuide }
        let source = try packet.superDecoder(forKey: .guide)
        let fields = try source.container(keyedBy: Key.self)
        guard try fields.decode(Int.self, forKey: .format) == 1 else { throw InputError.invalidGuide }
        var sets = try fields.nestedUnkeyedContainer(forKey: .sets)
        let guide = try OfflineGuide(from: source)
        guard sets.count == guide.sets.count else { throw InputError.invalidGuide }
        for set in guide.sets {
            let group = try sets.nestedContainer(keyedBy: Key.self)
            let entries = try group.nestedUnkeyedContainer(forKey: .cards)
            guard entries.count == set.cards.count, !set.year.isEmpty, !set.brand.isEmpty,
                  set.cards.allSatisfy({ !$0.player.isEmpty && !$0.number.isEmpty }) else {
                throw InputError.invalidGuide
            }
        }
        if fields.contains(.cards), try fields.decode(Int.self, forKey: .cards) != guide.cardCount {
            throw InputError.invalidGuide
        }
        matcher = GuideMatcher(guide: guide)
    }
}

/// Discard an oversized row through its delimiter. Never reinterpret its tail as another card.
private struct Lines {
    private var bytes = Data()
    private var chunk = [UInt8](repeating: 0, count: 65536)

    mutating func next(limit: Int) throws -> Data? {
        var line = Data()
        var overflow = false
        while true {
            if bytes.isEmpty {
                // Foundation can wait for the requested byte count on a pipe. Return as soon as
                // the writer has supplied a complete line, even when it keeps stdin open.
                let count = chunk.withUnsafeMutableBytes { Darwin.read(STDIN_FILENO, $0.baseAddress, $0.count) }
                if count < 0 {
                    if errno == EINTR { continue }
                    throw InputError.pipe
                }
                guard count > 0 else { return !overflow && line.isEmpty ? nil : Data() }
                bytes = Data(chunk.prefix(count))
            }
            let end = bytes.firstIndex(of: 10) ?? bytes.endIndex
            let block = bytes[..<end]
            if line.count + block.count > limit { overflow = true }
            if !overflow { line.append(block) }
            if end != bytes.endIndex {
                bytes.removeSubrange(...end)
                return overflow ? Data() : line
            }
            bytes.removeAll(keepingCapacity: false)
        }
    }
}

private struct Pair {
    var id = ""
    var front: Data?
    var back: Data?

    init(_ line: Data) {
        guard let row = try? JSONSerialization.jsonObject(with: line) as? [String: Any],
              let token = row["id"] as? String, (1...128).contains(token.utf8.count),
              token.utf8.allSatisfy({ byte in
                  switch byte {
                  case 48...57, 65...90, 97...122, 45, 46, 95: true
                  default: false
                  }
              }) else { return }
        id = token
        guard row.count == 3 else { return }
        front = Self.image(row["front"])
        back = Self.image(row["back"])
    }

    /// Check the page itself. A damaged supplied face must never become a one-sided read.
    private static func image(_ encoded: Any?) -> Data? {
        guard let text = encoded as? String, (1...32 * 1024 * 1024).contains(text.utf8.count),
              let data = Data(base64Encoded: text),
              let source = CGImageSourceCreateWithData(data as CFData, nil),
              CGImageSourceGetCount(source) == 1,
              let info = CGImageSourceCopyPropertiesAtIndex(source, 0, nil) as? [CFString: Any],
              let width = info[kCGImagePropertyPixelWidth] as? Int,
              let height = info[kCGImagePropertyPixelHeight] as? Int,
              width > 0, height > 0, width <= 32_000_000 / height,
              CGImageSourceCreateImageAtIndex(source, 0, nil) != nil,
              CGImageSourceGetStatusAtIndex(source, 0) == .statusComplete else { return nil }
        return data
    }

    func response(using matcher: GuideMatcher) async throws -> Data {
        var output: [String: Any] = ["id": id, "decision": "error"]
        if let front, let back {
            let pair = await OnDeviceCardReader.readLocalPair(frontData: front, backData: back, matcher: matcher)
            let result = try APIClient.localPairReading(pair.reading, identicalFaces: front == back)
            let sizeReview = result.decision == "review" && pair.reading.evidence?.twin == true
            if result.decision == "identify" || sizeReview, let number = pair.verifiedNumber {
                output["verified_number"] = number
            }
            output["decision"] = result.decision
            output["payload"] = result.payload
        }
        return try JSONSerialization.data(withJSONObject: output, options: [.sortedKeys, .withoutEscapingSlashes])
    }
}

@main
private enum CardAtlasReader {
    static func main() async {
        guard CommandLine.arguments.dropFirst() == ["--stdio-v1"] else { exit(64) }
        var input = Lines()
        do {
            let start = try autoreleasepool {
                guard let line = try input.next(limit: 256 << 20) else { throw InputError.invalidGuide }
                return try JSONDecoder().decode(Start.self, from: line)
            }
            let output = FileHandle.standardOutput
            try output.write(contentsOf: Data("{\"version\":1,\"ready\":true}\n".utf8))
            while let line = try input.next(limit: 64 << 20) {
                let pair = autoreleasepool { Pair(line) }
                var response = try await pair.response(using: start.matcher)
                response.append(10)
                try output.write(contentsOf: response)
            }
        } catch {
            // Never echo input bytes, paths, guide contents or OCR diagnostics.
            exit(65)
        }
    }
}
#endif
