import CardGradingKit
import CoreGraphics
import CoreImage
import Foundation
import ImageIO

// Measures how well the phone finds a card in the lists that it keeps, on the scans of a real
// library:
//
//     CardGradingSelfTest --match <guide export> <cards.csv> <library folder> [--limit N] [--cache FILE]
//                         [--as-photo]
//
// Every card goes the way a photo goes in Card Show Mode: its front through the app's own engine
// (OnDeviceVisionEngine.analyzeCardImage: the text with Apple Vision, and how much it looks like
// the owner's other cards of each set, from the prints of the small pictures that the phone
// keeps of them), its back through the engine's text reading, and what was read through the
// app's matcher (GuideMatcher). The answer is held against what the catalogue says the card is.
// For the likeness the card itself and its other copies are left out of the owner's cards: the
// question is what its set looks like, not whether the owner has this very card.
//
// Scans are flat, sharp and evenly lit, which a photo taken at a table is not: what comes out is
// the best that the phone can do, not what it will do.
//
// With --as-photo every scan is made worse before it is read (smaller, turned, seen at a slant,
// blurred, duller, on a table): a rough stand-in for a photo, not a photo. Keep its readings in a
// --cache file of their own.

/// What the phone makes of one card: the text of both sides, and how much its front looks like
/// the owner's other cards of each set (by the set's id), as the app's engine says it.
struct CardReading: Codable {
    var front: [ReadLine]
    var back: [ReadLine]
    var likeness: [String: Double]
}

/// A card of the catalogue that the measurement uses.
struct MeasuredCard {
    var cardId: String
    var code: String
    var setId: String
    var setTitle: String
    var numberKey: String
    var frontFile: String
    var backFile: String
}

/// The rows of a CSV file by the names of its columns. Fields may be quoted and hold commas and line breaks.
func readCSV(_ text: String) -> [[String: String]] {
    var records: [[String]] = []
    var record: [String] = []
    var field = ""
    var quoted = false
    var index = text.startIndex
    while index < text.endIndex {
        let character = text[index]
        if quoted {
            if character == "\"" {
                let next = text.index(after: index)
                if next < text.endIndex, text[next] == "\"" {
                    field.append("\"")
                    index = next
                } else {
                    quoted = false
                }
            } else {
                field.append(character)
            }
        } else if character == "\"" {
            quoted = true
        } else if character == "," {
            record.append(field)
            field = ""
        } else if character == "\n" || character == "\r\n" || character == "\r" {
            record.append(field)
            field = ""
            if !(record.count == 1 && record[0].isEmpty) { records.append(record) }
            record = []
        } else {
            field.append(character)
        }
        index = text.index(after: index)
    }
    if !field.isEmpty || !record.isEmpty {
        record.append(field)
        records.append(record)
    }
    guard let header = records.first else { return [] }
    return records.dropFirst().map { values in
        var row: [String: String] = [:]
        for (column, name) in header.enumerated() {
            row[name.trimmingCharacters(in: .whitespaces)] = column < values.count ? values[column] : ""
        }
        return row
    }
}

private func loadImage(_ url: URL) -> CGImage? {
    guard let source = CGImageSourceCreateWithURL(url as CFURL, nil) else { return nil }
    return CGImageSourceCreateImageAtIndex(source, 0, nil)
}

/// The picture as small as the phone keeps it of an owned card (360 pixels wide).
private func keptPicture(_ url: URL, width: Int = 360) -> CGImage? {
    guard let source = CGImageSourceCreateWithURL(url as CFURL, nil),
          let properties = CGImageSourceCopyPropertiesAtIndex(source, 0, nil) as? [CFString: Any],
          let pixelWidth = properties[kCGImagePropertyPixelWidth] as? Int,
          let pixelHeight = properties[kCGImagePropertyPixelHeight] as? Int, pixelWidth > 0 else {
        return nil
    }
    let longest = Int((Double(width) * Double(max(pixelWidth, pixelHeight)) / Double(pixelWidth)).rounded())
    let options: [CFString: Any] = [
        kCGImageSourceCreateThumbnailFromImageAlways: true,
        kCGImageSourceThumbnailMaxPixelSize: longest,
        kCGImageSourceCreateThumbnailWithTransform: true,
    ]
    return CGImageSourceCreateThumbnailAtIndex(source, 0, options as CFDictionary)
}

/// A scan made worse, to stand in for a photo taken by hand: 1400 pixels on its long side (a card
/// that fills a third of the phone's picture), turned by five degrees, seen at a slight slant,
/// a little out of focus and duller, lying on a grey table.
private func asPhoto(_ image: CGImage, turnedLeft: Bool) -> CGImage? {
    let scale = 1400.0 / Double(max(image.width, image.height))
    var photo = CIImage(cgImage: image).transformed(by: CGAffineTransform(scaleX: scale, y: scale))
    let size = photo.extent
    // seen at a slant: the far edge is shorter
    if let slant = CIFilter(name: "CIPerspectiveTransform") {
        let inset = size.width * 0.035
        slant.setValue(photo, forKey: kCIInputImageKey)
        slant.setValue(CIVector(x: inset, y: size.height * 0.985), forKey: "inputTopLeft")
        slant.setValue(CIVector(x: size.width - inset, y: size.height), forKey: "inputTopRight")
        slant.setValue(CIVector(x: 0, y: 0), forKey: "inputBottomLeft")
        slant.setValue(CIVector(x: size.width, y: size.height * 0.01), forKey: "inputBottomRight")
        photo = slant.outputImage ?? photo
    }
    photo = photo.transformed(by: CGAffineTransform(rotationAngle: (turnedLeft ? 5.0 : -5.0) * .pi / 180))
    let margin = max(size.width, size.height) * 0.12
    let frame = photo.extent.insetBy(dx: -margin, dy: -margin)
    let table = CIImage(color: CIColor(red: 0.42, green: 0.40, blue: 0.37)).cropped(to: frame)
    photo = photo.composited(over: table)
    photo = photo.clampedToExtent().applyingGaussianBlur(sigma: 1.3).cropped(to: frame)
    if let dull = CIFilter(name: "CIColorControls") {
        dull.setValue(photo, forKey: kCIInputImageKey)
        dull.setValue(0.88, forKey: kCIInputContrastKey)
        dull.setValue(-0.03, forKey: kCIInputBrightnessKey)
        photo = dull.outputImage ?? photo
    }
    return CIContext().createCGImage(photo, from: frame)
}

/// An image as a JPEG file's bytes: what a photo is when the engine gets it.
private func jpegData(of image: CGImage) -> Data? {
    let data = NSMutableData()
    guard let destination = CGImageDestinationCreateWithData(data, "public.jpeg" as CFString, 1, nil) else { return nil }
    CGImageDestinationAddImage(destination, image, [kCGImageDestinationLossyCompressionQuality: 0.9] as CFDictionary)
    return CGImageDestinationFinalize(destination) ? data as Data : nil
}

/// Values that several threads hand in, by card.
private final class Shelf<Value>: @unchecked Sendable {
    private let lock = NSLock()
    private var values: [String: Value] = [:]

    func put(_ cardId: String, _ value: Value) {
        lock.lock(); defer { lock.unlock() }
        values[cardId] = value
    }

    func get(_ cardId: String) -> Value? {
        lock.lock(); defer { lock.unlock() }
        return values[cardId]
    }
}

/// One way of asking: which sides the phone saw, and whether it had the owner's cards to compare with.
private struct Mode {
    var title: String
    var front: Bool
    var back: Bool
    var likeness: Bool
}

private struct Tally {
    var cards = 0
    var firstRight = 0
    var firstRightOrItsTwin = 0
    var shown = 0
    var sure = 0
    var sureWrong = 0
    var likely = 0
    var likelyWrong = 0
    var nothing = 0
    var candidates = 0
}

func measureMatching(arguments: [String]) async -> Int32 {
    var paths: [String] = []
    var limit = Int.max
    var cachePath: String?
    var examples = 12
    var show: [String] = []
    var resultsPath: String?
    var likePhotos = false
    var index = 0
    while index < arguments.count {
        let argument = arguments[index]
        switch argument {
        case "--limit":
            index += 1
            limit = index < arguments.count ? (Int(arguments[index]) ?? Int.max) : Int.max
        case "--cache":
            index += 1
            cachePath = index < arguments.count ? arguments[index] : nil
        case "--examples":
            index += 1
            examples = index < arguments.count ? (Int(arguments[index]) ?? examples) : examples
        case "--as-photo":
            likePhotos = true
        case "--results":
            index += 1
            resultsPath = index < arguments.count ? arguments[index] : nil
        case "--show":
            index += 1
            if index < arguments.count { show.append(arguments[index]) }
        default:
            paths.append(argument)
        }
        index += 1
    }
    guard paths.count == 3 else {
        fputs("usage: CardGradingSelfTest --match <guide export> <cards.csv> <library folder> [--limit N] [--cache FILE] [--as-photo] [--examples N] [--show CARD_ID] [--results FILE]\n", stderr)
        return 1
    }
    func expanded(_ path: String) -> URL { URL(fileURLWithPath: (path as NSString).expandingTildeInPath) }
    let library = expanded(paths[2])

    guard let guideData = try? Data(contentsOf: expanded(paths[0])),
          let guide = try? JSONDecoder().decode(OfflineGuide.self, from: guideData), !guide.sets.isEmpty else {
        fputs("ERROR: \(paths[0]) is not an export of set lists and prices (GET /api/guide)\n", stderr)
        return 1
    }
    guard let catalogue = try? String(contentsOf: expanded(paths[1]), encoding: .utf8) else {
        fputs("ERROR: cannot read \(paths[1])\n", stderr)
        return 1
    }
    let listed: [String: Set<String>] = Dictionary(uniqueKeysWithValues: guide.sets.map { set in
        (set.id, Set(set.cards.map { GuideSet.numberKey($0.number) }))
    })

    // the cards that the catalogue is sure of, and that the lists hold: what an answer can be held against
    var cards: [MeasuredCard] = []
    var everyCard: [Card] = []   // every card of the library, as the phone knows the owner's cards
    for row in readCSV(catalogue) {
        guard row["duplicate"] != "rescan", let front = row["front_file"], !front.isEmpty else { continue }
        let setId = GuideSet.id(year: row["year"] ?? "", brand: row["brand"] ?? "")
        everyCard.append(Card(
            cardId: row["card_id"] ?? "", frontFile: front, cardCode: row["card_code"] ?? "",
            year: row["year"] ?? "", brand: row["brand"] ?? "", cardNumber: row["card_number"] ?? ""
        ))
        guard let code = row["card_code"], !code.isEmpty, let back = row["back_file"], !back.isEmpty else { continue }
        let number = GuideSet.numberKey(row["card_number"] ?? "")
        guard listed[setId]?.contains(number) == true else { continue }
        cards.append(MeasuredCard(
            cardId: row["card_id"] ?? "", code: code, setId: setId,
            setTitle: SetInventory.title(year: row["year"] ?? "", brand: row["brand"] ?? ""),
            numberKey: number, frontFile: front, backFile: back
        ))
    }
    if cards.count > limit {
        // evenly through the catalogue, so that every set is among them
        let step = Double(cards.count) / Double(limit)
        cards = (0 ..< limit).map { cards[Int(Double($0) * step)] }
    }
    print("Lists: \(guide.cardCount) cards of \(guide.sets.count) sets (version \(guide.version))")
    print("Catalogue: \(cards.count) cards that it is sure of and that the lists hold" + (limit < Int.max ? " (--limit \(limit))" : ""))
    if likePhotos {
        print("Every scan is made worse before it is read (--as-photo): 1400 pixels on its long side, turned by 5 degrees,")
        print("seen at a slant, a little out of focus and duller, on a grey table. A rough stand-in for a photo, not a photo.")
    }

    // ---- read the cards (kept in --cache, so that the matcher can be measured again without reading them again)
    var read: [String: CardReading] = [:]
    if let cachePath, let data = try? Data(contentsOf: expanded(cachePath)),
       let decoded = try? JSONDecoder().decode([String: CardReading].self, from: data) {
        read = decoded
    }
    let toRead = cards.filter { read[$0.cardId] == nil }
    let owned = everyCard
    let asPhotos = likePhotos
    if !toRead.isEmpty {
        let started = Date()
        let work = FileManager.default.temporaryDirectory.appendingPathComponent("match-\(UUID().uuidString)", isDirectory: true)
        defer { try? FileManager.default.removeItem(at: work) }

        // the owner's cards as the phone has them: a small picture of every front, and the engine's prints of those
        print("Indexing the \(owned.count) fronts of the library as the phone keeps them ...")
        let pictures = Shelf<Data>()
        DispatchQueue.concurrentPerform(iterations: owned.count) { position in
            let card = owned[position]
            if let small = keptPicture(library.appendingPathComponent(card.frontFile)), let data = jpegData(of: small) {
                pictures.put(card.cardId, data)
            }
        }
        let cache = OfflineCache(directory: work.appendingPathComponent("cache", isDirectory: true))
        for card in owned {
            if let data = pictures.get(card.cardId) {
                await cache.saveImage(data, etag: nil, relativePath: card.frontFile, width: 360)
            }
        }
        let engine = OnDeviceVisionEngine(storageURL: work.appendingPathComponent("featureprints.bin"))
        let indexed = await engine.indexThumbnails(for: owned, cache: cache)
        print("  \(indexed.indexedCount) indexed (\(Int(Date().timeIntervalSince(started))) s)")

        print("Reading \(toRead.count) cards with Apple Vision ...")
        // the backs: their text
        let backs = Shelf<[ReadLine]>()
        DispatchQueue.concurrentPerform(iterations: toRead.count) { position in
            let card = toRead[position]
            guard var back = loadImage(library.appendingPathComponent(card.backFile)) else { return }
            if asPhotos { back = asPhoto(back, turnedLeft: position % 2 == 1) ?? back }
            backs.put(card.cardId, OnDeviceVisionEngine.readText(in: back))
        }
        // the fronts: through the engine, as a photo goes through it in Card Show Mode
        for (position, card) in toRead.enumerated() {
            let url = library.appendingPathComponent(card.frontFile)
            var photo = try? Data(contentsOf: url)
            if asPhotos, let scan = loadImage(url), let worse = asPhoto(scan, turnedLeft: position % 2 == 0) {
                photo = jpegData(of: worse)
            }
            guard let photo else { continue }
            // the card itself and its other copies are not among the owner's cards that it is compared with
            let others = owned.filter { $0.cardId != card.cardId && ($0.cardCode.isEmpty || $0.cardCode != card.code) }
            let result = await engine.analyzeCardImage(photo, cards: others, sets: [])
            read[card.cardId] = CardReading(
                front: result.lines, back: backs.get(card.cardId) ?? [], likeness: result.setLikeness
            )
            if (position + 1) % 100 == 0 {
                print("  \(position + 1) of \(toRead.count) (\(Int(Date().timeIntervalSince(started))) s)")
                fflush(stdout)
            }
        }
        if let cachePath, let data = try? JSONEncoder().encode(read) {
            try? data.write(to: expanded(cachePath), options: .atomic)
        }
    }
    let ownedSets = Set(cards.map(\.setId))

    let matcher = GuideMatcher(guide: guide)
    let modes = [
        Mode(title: "Front only, text alone", front: true, back: false, likeness: false),
        Mode(title: "Front only, with the likeness to the owner's other cards", front: true, back: false, likeness: true),
        Mode(title: "Back only, text alone", front: false, back: true, likeness: false),
        Mode(title: "Front and back, text alone", front: true, back: true, likeness: false),
        Mode(title: "Front and back, with the likeness to the owner's other cards", front: true, back: true, likeness: true),
    ]
    let setTitles = Array(Set(cards.map(\.setTitle))).sorted()

    // how much the front of a card looks like the owner's other cards of its own set, and of the other sets
    var ownSet: [Double] = []
    var otherSets: [Double] = []
    var mostLikeOwn = 0
    var compared = 0
    var likenessByCard: [String: [String: Double]] = [:]
    for card in cards {
        let found = read[card.cardId]?.likeness ?? [:]
        likenessByCard[card.cardId] = found
        for (setId, likeness) in found {
            if setId == card.setId { ownSet.append(likeness) } else { otherSets.append(likeness) }
        }
        if let most = found.max(by: { $0.value < $1.value }), most.value > 0 {
            compared += 1
            if most.key == card.setId { mostLikeOwn += 1 }
        }
    }
    func quantiles(_ values: [Double]) -> String {
        guard !values.isEmpty else { return "none" }
        let sorted = values.sorted()
        return [0.05, 0.25, 0.5, 0.75, 0.95].map { part in
            String(format: "%.2f", sorted[min(sorted.count - 1, Int(part * Double(sorted.count)))])
        }.joined(separator: " / ")
    }
    print("\nLikeness of a front to the owner's other cards, from 0 to 1 (5% / 25% / middle / 75% / 95% of the cards):")
    print("  of its own set:  \(quantiles(ownSet))")
    print("  of another set:  \(quantiles(otherSets))")
    print("  the set that a front looks most like is its own for \(mostLikeOwn) of \(compared) cards")

    // --show CARD_ID: what was read on one card, and what the matcher makes of it
    for cardId in show {
        guard let card = cards.first(where: { $0.cardId == cardId }), let reading = read[cardId] else {
            print("\n\(cardId): not among the measured cards")
            continue
        }
        print("\n\(cardId) is \(card.code)")
        for (name, lines) in [("front", reading.front), ("back", reading.back)] {
            print("  \(name):")
            for line in lines {
                print(String(format: "    [%.2f %.2f %.2fx%.3f] %@", line.x, line.y, line.width, line.height, line.text))
            }
        }
        for mode in modes {
            var sides: [[ReadLine]] = []
            if mode.front { sides.append(reading.front) }
            if mode.back { sides.append(reading.back) }
            let hints = GuideHints(likeness: mode.likeness ? (likenessByCard[cardId] ?? [:]) : [:], ownedSets: ownedSets)
            let match = matcher.match(sides: sides, hints: hints)
            print("  \(mode.title): \(match.confidence.rawValue). \(match.note)")
            for candidate in match.candidates.prefix(6) {
                print(String(format: "    %.2f  %@ #%@ %@  (%@)", candidate.score, candidate.setTitle, candidate.card.number,
                             candidate.card.player, candidate.reasons.joined(separator: "; ")))
            }
        }
    }
    if !show.isEmpty { return 0 }

    // the cards of which it said "sure" and named another card than the catalogue does, with the ways of asking
    var sureAndOtherwise: [String: (said: String, code: String, modes: [String])] = [:]
    var results: [String] = ["mode\tcard_id\tcard_code\tsays\tright\tfirst\treasons"]
    for (modeNumber, mode) in modes.enumerated() {
        var tallies: [String: Tally] = [:]
        var misses: [String] = []
        for card in cards {
            guard let reading = read[card.cardId] else { continue }
            var sides: [[ReadLine]] = []
            if mode.front { sides.append(reading.front) }
            if mode.back { sides.append(reading.back) }
            let hints = GuideHints(
                likeness: mode.likeness ? (likenessByCard[card.cardId] ?? [:]) : [:],
                ownedSets: ownedSets
            )
            let match = matcher.match(sides: sides, hints: hints)
            let truth = "\(card.setId)|\(card.numberKey)"
            let answer = match.answer.map(\.id)
            let first = match.candidates.first?.id
            let isShown = match.candidates.contains { $0.id == truth }
            for key in [card.setTitle, "All"] {
                var tally = tallies[key] ?? Tally()
                tally.cards += 1
                tally.candidates += match.candidates.count
                if first == truth { tally.firstRight += 1 }
                if answer.contains(truth) { tally.firstRightOrItsTwin += 1 }
                if isShown { tally.shown += 1 }
                switch match.confidence {
                case .sure:
                    tally.sure += 1
                    if !answer.contains(truth) { tally.sureWrong += 1 }
                case .likely:
                    tally.likely += 1
                    if !answer.contains(truth) { tally.likelyWrong += 1 }
                case .none:
                    tally.nothing += 1
                case .unsure:
                    break
                }
                tallies[key] = tally
            }
            let said = match.candidates.first.map { "\($0.setTitle) #\($0.card.number) \($0.card.player)" } ?? "nothing"
            results.append([
                "\(modeNumber + 1)", card.cardId, card.code, match.confidence.rawValue,
                answer.contains(truth) ? "right" : (isShown ? "shown" : "missing"), said,
                match.candidates.first?.reasons.joined(separator: "; ") ?? "",
            ].joined(separator: "\t"))
            if match.confidence == .sure, !answer.contains(truth) {
                var entry = sureAndOtherwise[card.cardId] ?? (said, card.code, [])
                entry.modes.append(mode.title)
                sureAndOtherwise[card.cardId] = entry
            } else if !isShown, misses.count < examples {
                let lines = sides.joined().prefix(8).map(\.text).joined(separator: " | ")
                misses.append("\(card.cardId) is \(card.code); said \(match.confidence.rawValue): \(said); read: \(lines)")
            }
        }

        print("\n\(mode.title)")
        // "first right": the first card shown is the card that the catalogue names ("or its twin": or
        // the same card in the other size, which is always shown with it); "+other": it said so of a
        // card that the catalogue names otherwise
        print("  " + "set".padding(toLength: 18, withPad: " ", startingAt: 0)
              + "cards  first right  (or its twin)  among shown  shown each  says sure  sure+other  says likely  likely+other  nothing")
        for key in setTitles + ["All"] {
            guard let tally = tallies[key], tally.cards > 0 else { continue }
            func share(_ count: Int) -> String {
                String(format: "%5.1f%%", 100.0 * Double(count) / Double(tally.cards))
            }
            func column(_ text: String, _ width: Int) -> String {
                String(repeating: " ", count: max(0, width - text.count)) + text
            }
            print("  " + key.padding(toLength: 18, withPad: " ", startingAt: 0)
                  + column("\(tally.cards)", 5)
                  + column(share(tally.firstRight), 13)
                  + column(share(tally.firstRightOrItsTwin), 15)
                  + column(share(tally.shown), 13)
                  + column(String(format: "%.1f", Double(tally.candidates) / Double(tally.cards)), 12)
                  + column(share(tally.sure), 11)
                  + column("\(tally.sureWrong)", 12)
                  + column(share(tally.likely), 13)
                  + column("\(tally.likelyWrong)", 14)
                  + column("\(tally.nothing)", 9))
        }
        if !misses.isEmpty {
            print("  the right card was not among those shown, for example:")
            for miss in misses { print("    \(miss)") }
        }
    }

    if let resultsPath {
        try? results.joined(separator: "\n").write(to: expanded(resultsPath), atomically: true, encoding: .utf8)
    }
    print("")
    if sureAndOtherwise.isEmpty {
        print("It never said \"sure\" of another card than the catalogue names.")
    } else {
        print("It said \"sure\" of another card than the catalogue names for \(sureAndOtherwise.count) card(s). "
              + "Look at them: one of the two is wrong, and it can be the catalogue.")
        for (cardId, entry) in sureAndOtherwise.sorted(by: { $0.key < $1.key }) {
            print("  \(cardId): the catalogue has \(entry.code), it said \(entry.said) (\(entry.modes.joined(separator: "; ")))")
        }
    }
    print(likePhotos
        ? "These are scans that were made worse, not photos: what a hand, a sleeve, glare and a busy table do is not in them."
        : "These are scans: flat, sharp and evenly lit. A photo taken at a table is harder, so take these figures as the upper bound.")
    return 0
}
