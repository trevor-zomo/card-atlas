import Foundation
import ImageIO
import UniformTypeIdentifiers

/// The layout selected when importing scanner files. Camera captures have no scan pairing.
public enum ScanPairing: String, Codable, Sendable {
    case named, alternating, fronts
    case splitOdd = "split_odd"
}

/// A folder drop never implies permission to take other files from a photo’s parent folder.
public enum ScanFolder {
    public static func droppedFolder(_ url: URL) -> URL? {
        guard url.isFileURL,
              let values = try? url.resourceValues(forKeys: [.isDirectoryKey, .isPackageKey, .isSymbolicLinkKey]),
              values.isDirectory == true, values.isPackage != true, values.isSymbolicLink != true else { return nil }
        return url
    }

    struct ReadError: LocalizedError {
        let errorDescription: String?
        init(_ message: String) { errorDescription = message }
    }

    public static let copyNotice = "HEIC photos are sent as JPEG copies. Keep the original HEIC files."

    static func read(_ folderURL: URL, singleSided: Bool, forUpload: Bool = true) throws -> [CapturedCard] {
        let allowedExts: Set<String> = ["jpg", "jpeg", "png", "tif", "tiff", "heic"]
        guard let contents = try? FileManager.default.contentsOfDirectory(
            at: folderURL,
            includingPropertiesForKeys: [.isRegularFileKey, .isHiddenKey]
        ) else {
            throw ReadError("Couldn’t open \(folderURL.lastPathComponent). Choose the folder again.")
        }
        // Inspect transfer markers even when hidden. Hidden pictures stay excluded.
        let entries = try contents.filter { try $0.resourceValues(forKeys: [.isHiddenKey]).isHidden != true }
        var imageURLs = try entries.filter { url in
            guard allowedExts.contains(url.pathExtension.lowercased()) else { return false }
            let values = try url.resourceValues(forKeys: [.isRegularFileKey, .isSymbolicLinkKey])
            guard values.isSymbolicLink != true else {
                throw ReadError("Remove links from the folder before pairing scans.")
            }
            return values.isRegularFile == true
        }
        guard !imageURLs.isEmpty else {
            throw ReadError("No JPEG, PNG, TIFF or HEIC images in \(folderURL.lastPathComponent).")
        }
        // IMG_1.HEIC beside its own copy IMG_1.jpg is not the other side of the card.
        let converted = Set(imageURLs.filter { !isHEIC($0) }.map { stem($0).lowercased() })
        imageURLs.removeAll { isHEIC($0) && converted.contains(stem($0).lowercased()) }

        // Pair by filename before decoding. Skipping a bad page would attach every subsequent
        // back to the wrong front. Queue the whole selection atomically; UploadQueue splits it.
        let (pairs, pairing) = layout(imageURLs, singleSided: singleSided)
        if pairing == .alternating, namesSayTheSide(imageURLs) {
            for (front, back) in pairs {
                guard let back, let side = saidSide(front)?.side, saidSide(back)?.side == side else { continue }
                throw ReadError("\(front.lastPathComponent) and \(back.lastPathComponent) would become one card, and both names "
                    + "say \(side). Add the missing image, or give both sides of a card the same name (front1.jpg and "
                    + "back1.jpg). No cards were added.")
            }
        }
        try validateNames(imageURLs, entries: entries, contents: contents, pairing: pairing)
        // An indivisible pair must fit unchanged. Check before reading large files,
        // then check the exact bytes again after loading and after any replacement.
        if forUpload {
            func size(_ url: URL) throws -> Int {
                try url.resourceValues(forKeys: [.fileSizeKey]).fileSize ?? 0
            }
            for pair in pairs {
                try UploadQueue.checkScanSize(front: size(pair.front), back: pair.back.map(size))
            }
        }
        var cards: [CapturedCard] = []
        for pair in pairs {
            let front = try page(from: pair.front, preserveScan: true)
            let back = try pair.back.map { try page(from: $0, preserveScan: true) }
            if forUpload { try UploadQueue.checkScanSize(front: front.data.count, back: back?.data.count) }
            var card = CapturedCard(front: front.data, back: back?.data, scanPairing: pairing)
            // A converted HEIC photo cannot establish physical scanner measurements.
            if front.converted || back?.converted == true { card.replacement = true }
            cards.append(card)
        }
        return cards
    }

    /// The upload protocol replaces filenames with card positions. Reject ambiguous
    /// pairings and scanner receipts here, while the original names are still available.
    private static func validateNames(_ urls: [URL], entries: [URL], contents: [URL], pairing: ScanPairing) throws {
        let names = urls.map { stem($0).lowercased() }
        let distinct = Set(names)
        guard names.count == distinct.count else {
            throw ReadError("Keep only one image of each side. Two files have the same name without the extension.")
        }
        let unreadable = ["heif", "webp", "avif", "gif", "dng", "bmp", "jp2", "jxl", "jpe"]
        if let missing = entries.first(where: {
            unreadable.contains($0.pathExtension.lowercased()) && !distinct.contains(stem($0).lowercased())
        }) {
            throw ReadError("Convert \(missing.lastPathComponent) to JPEG first. Skipping that image could shift the pairs.")
        }
        // Named front/back pairs can share a card number. In an alternating
        // sequence each number belongs to a page, beginning at one.
        let sides = urls.compactMap(saidSide)
        let labels = pairing == .alternating ? urls.map {
            (saidSide($0)?.card ?? stem($0).lowercased()).trimmingCharacters(in: CharacterSet(charactersIn: " _-"))
        } : names
        let pages = labels.compactMap { $0.wholeMatch(of: /((?:page|scan|sheet|capture)[ _-]?)?([0-9]+)/) }
        if pairing == .alternating && !sides.isEmpty &&
            (sides.count != urls.count || (!pages.isEmpty && Set(sides.map(\.side)).count == 1)) {
            throw ReadError("Check the named sides and page numbers before pairing.")
        }
        if !pages.isEmpty && (pairing == .alternating || names.contains(where: { $0.hasPrefix("page") })) {
            guard Set(pages.map { $0.1 }).count == 1,
                  pages.compactMap({ Int($0.2) }).sorted() == Array(1...urls.count) else {
                throw ReadError("Mixed or missing page numbers. Check the complete sequence before pairing.")
            }
        }
        if contents.contains(where: { url in
            let name = url.lastPathComponent.lowercased()
            if [".scanning", "sane.json", "acquisition.json"].contains(name) { return true }
            return !pages.isEmpty && (["transfer.json", "manifest.json", "request.json", "report.json"].contains(name)
                || ["part", "tmp", "raw"].contains(url.pathExtension.lowercased()))
        }) {
            throw ReadError("Check this scanner transfer on the library computer before importing its pages.")
        }

        let roles = distinct.filter { $0.hasSuffix("_a") || $0.hasSuffix("_b") }
        let fronts = Set(sides.filter { $0.side == "front" }.map(\.card))
        let backs = Set(sides.filter { $0.side == "back" }.map(\.card))
        if !roles.isEmpty {
            let originals = distinct.subtracting(roles)
            guard fronts.isEmpty || backs.isEmpty,
                  roles.allSatisfy({ originals.contains(String($0.dropLast(2))) }) else {
                throw ReadError("Check the FastFoto names and keep each original with its own back and enhanced copy.")
            }
            return
        }
        guard !fronts.isEmpty, !backs.isEmpty else { return }
        let mismatch = ReadError("Check the front and back names and page numbers before pairing.")
        guard sides.count == urls.count, fronts.count + backs.count == urls.count else { throw mismatch }
        if !fronts.isDisjoint(with: backs) {
            guard fronts.isSubset(of: backs) || backs.isSubset(of: fronts) else { throw mismatch }
            return
        }
        // Distinct numbers on fronts and backs must count consecutive pages of one sequence.
        let ordered = urls.sorted { stem($0).localizedStandardCompare(stem($1)) == .orderedAscending }.compactMap(saidSide)
        let numbers = ordered.compactMap { $0.card.wholeMatch(of: /(.*?)([0-9]+)([^0-9]*)/) }
        let sequence = numbers.compactMap { Int($0.2) }
        guard sequence.count == urls.count, Set(numbers.map { $0.1 }).count == 1,
              Set(numbers.map { $0.3 }).count == 1,
              zip(ordered, ordered.dropFirst()).allSatisfy({ $0.side != $1.side }),
              zip(sequence, sequence.dropFirst()).allSatisfy({ $1 - $0 == 1 }) else { throw mismatch }
    }

    /// Photo pickers require JPEG. Folder imports retain the original bytes of supported pages.
    public static func jpegData(from url: URL) -> Data? {
        try? page(from: url, preserveScan: false).data
    }

    private static func page(from url: URL, preserveScan: Bool) throws -> (data: Data, converted: Bool) {
        let unreadable = ReadError("Couldn’t read \(url.lastPathComponent). No cards were added.")
        // Decode the same bytes that will enter the queue. A second read could select a newer file.
        guard let bytes = try? Data(contentsOf: url),
              let source = CGImageSourceCreateWithData(bytes as CFData, nil),
              let type = CGImageSourceGetType(source) as String? else { throw unreadable }
        if (type == UTType.tiff.identifier || type == UTType.png.identifier), CGImageSourceGetCount(source) != 1 {
            throw ReadError("Save each page of \(url.lastPathComponent) as a separate image before pairing.")
        }
        guard let image = CGImageSourceCreateImageAtIndex(source, 0, nil),
              CGImageSourceGetStatusAtIndex(source, 0) == .statusComplete else { throw unreadable }
        if type == UTType.jpeg.identifier || (preserveScan && [UTType.tiff.identifier, UTType.png.identifier].contains(type)) {
            return (bytes, false)
        }
        if preserveScan && type != UTType.heic.identifier && type != UTType.heif.identifier { throw unreadable }
        let out = NSMutableData()
        guard let dest = CGImageDestinationCreateWithData(out, UTType.jpeg.identifier as CFString, 1, nil) else {
            throw unreadable
        }
        var options: [CFString: Any] = [kCGImageDestinationLossyCompressionQuality: 0.92]
        if let props = CGImageSourceCopyPropertiesAtIndex(source, 0, nil) as? [CFString: Any] {
            for key in [kCGImagePropertyOrientation, kCGImagePropertyDPIWidth, kCGImagePropertyDPIHeight] {
                options[key] = props[key]
            }
        }
        CGImageDestinationAddImage(dest, image, options as CFDictionary)
        guard CGImageDestinationFinalize(dest) else { throw unreadable }
        return (out as Data, true)
    }

    /// Match capture.pair_scans on the server, including FastFoto's enhanced copies and missing backs.
    static func pairs(in urls: [URL], singleSided: Bool) -> [(front: URL, back: URL?)] {
        layout(urls, singleSided: singleSided).0
    }

    private static func stem(_ url: URL) -> String { url.deletingPathExtension().lastPathComponent }
    private static func isHEIC(_ url: URL) -> Bool { url.pathExtension.lowercased() == "heic" }

    /// Which side of a card the name of a file says that it shows, and the rest of the name: that of the card.
    private static func saidSide(_ url: URL) -> (side: String, card: String)? {
        // Frontier and Backman are not sides.
        stem(url).lowercased().wholeMatch(of: /(.*)(front|back)((?:side)?(?![a-z]).*)/)
            .map { (String($0.2), String($0.1 + $0.3)) }
    }

    /// Whether the names say which side each picture shows. If none says front, "back" is a part of the name
    /// that they share (throwback_001.jpg).
    private static func namesSayTheSide(_ urls: [URL]) -> Bool {
        let sides = urls.compactMap { saidSide($0)?.side }
        return sides.count == urls.count && sides.contains("front")
    }

    /// The front and the back of every card, going by names that say so (front1.jpg, back1.jpg). A card may have one
    /// of them alone. Nil when the names do not tell which two are of one card: some say no side, none says front, or
    /// no card has both, which is so when they count the pages (scan1_front.jpg, scan2_back.jpg).
    private static func sidesByName(_ sorted: [URL]) -> [(front: URL?, back: URL?)]? {
        var fronts: [String: URL] = [:], backs: [String: URL] = [:]
        for url in sorted {
            guard let (side, card) = saidSide(url) else { return nil }
            let other = side == "front" ? fronts.updateValue(url, forKey: card) : backs.updateValue(url, forKey: card)
            guard other == nil else { return nil }
        }
        let cards = Set(fronts.keys).union(backs.keys)
        if fronts.isEmpty || (!backs.isEmpty && cards.count == fronts.count + backs.count) { return nil }
        return cards.sorted { $0.localizedStandardCompare($1) == .orderedAscending }.map { (fronts[$0], backs[$0]) }
    }

    private static func layout(_ urls: [URL], singleSided: Bool) -> ([(front: URL, back: URL?)], ScanPairing) {
        // The names without their extension come first, so that Scan.jpeg stands before Scan 1.jpeg.
        let sorted = urls.sorted {
            let order = stem($0).localizedStandardCompare(stem($1))
            return order == .orderedSame ? $0.pathExtension < $1.pathExtension : order == .orderedAscending
        }
        let byName = Dictionary(grouping: sorted) { stem($0).lowercased() }
        let copies = Set(byName.keys.filter { name in
            (name.hasSuffix("_a") || name.hasSuffix("_b")) && byName[String(name.dropLast(2))] != nil
        })
        if !copies.isEmpty {
            let named = sorted.filter { !copies.contains(stem($0).lowercased()) }.map { front -> (URL, URL?) in
                let backs = byName[stem(front).lowercased() + "_b"] ?? []
                let matching = backs.first { $0.pathExtension.lowercased() == front.pathExtension.lowercased() }
                return (front, singleSided ? nil : (matching ?? backs.first))
            }
            return (named, singleSided ? .fronts : .named)
        }
        if singleSided {
            let known = namesSayTheSide(sorted)
            return (sorted.filter { !known || saidSide($0)?.side == "front" }.map { ($0, nil) }, .fronts)
        }
        if let cards = sidesByName(sorted) {
            // A back without its front is a card of its own, as with FastFoto's names.
            return (cards.compactMap { card in
                card.front.map { ($0, card.back) } ?? card.back.map { ($0, nil) }
            }, .named)
        }
        let pages = stride(from: 0, to: sorted.count, by: 2).map { index -> (URL, URL?) in
            (sorted[index], index + 1 < sorted.count ? sorted[index + 1] : nil)
        }
        return (pages, .alternating)
    }
}
