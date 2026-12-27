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

    static func read(_ folderURL: URL, singleSided: Bool) throws -> [CapturedCard] {
        let allowedExts: Set<String> = ["jpg", "jpeg", "png", "tif", "tiff", "heic"]
        guard let entries = try? FileManager.default.contentsOfDirectory(
            at: folderURL,
            includingPropertiesForKeys: [.isRegularFileKey],
            options: [.skipsHiddenFiles]
        ) else {
            throw ReadError("Couldn’t open \(folderURL.lastPathComponent). Choose the folder again.")
        }
        var imageURLs = entries.filter { url in
            guard allowedExts.contains(url.pathExtension.lowercased()),
                  let values = try? url.resourceValues(forKeys: [.isRegularFileKey, .isSymbolicLinkKey]) else { return false }
            return values.isRegularFile == true && values.isSymbolicLink != true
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
        var cards: [CapturedCard] = []
        for pair in pairs {
            guard let front = Self.jpegData(from: pair.front) else {
                throw ReadError("Couldn’t read \(pair.front.lastPathComponent). No cards were added.")
            }
            var back: Data?
            if let url = pair.back {
                guard let data = Self.jpegData(from: url) else {
                    throw ReadError("Couldn’t read \(url.lastPathComponent). No cards were added.")
                }
                back = data
            }
            cards.append(CapturedCard(front: front, back: back, scanPairing: pairing))
        }
        return cards
    }

    /// The upload queue stores JPEGs. Preserve scan resolution and orientation when converting.
    public static func jpegData(from url: URL) -> Data? {
        guard let source = CGImageSourceCreateWithURL(url as CFURL, nil),
              let cgImage = CGImageSourceCreateImageAtIndex(source, 0, nil),
              CGImageSourceGetStatusAtIndex(source, 0) == .statusComplete else {
            return nil
        }
        if CGImageSourceGetType(source) as String? == UTType.jpeg.identifier {
            return try? Data(contentsOf: url)
        }
        let out = NSMutableData()
        guard let dest = CGImageDestinationCreateWithData(out, UTType.jpeg.identifier as CFString, 1, nil) else {
            return nil
        }
        var options: [CFString: Any] = [kCGImageDestinationLossyCompressionQuality: 0.92]
        if let props = CGImageSourceCopyPropertiesAtIndex(source, 0, nil) as? [CFString: Any] {
            for key in [kCGImagePropertyOrientation, kCGImagePropertyDPIWidth, kCGImagePropertyDPIHeight] {
                options[key] = props[key]
            }
        }
        CGImageDestinationAddImage(dest, cgImage, options as CFDictionary)
        guard CGImageDestinationFinalize(dest) else { return nil }
        return out as Data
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
        let byName = Dictionary(grouping: sorted, by: stem)
        let copies = Set(byName.keys.filter { name in
            (name.hasSuffix("_a") || name.hasSuffix("_b")) && byName[String(name.dropLast(2))] != nil
        })
        if !copies.isEmpty {
            let named = sorted.filter { !copies.contains(stem($0)) }.map { front -> (URL, URL?) in
                let backs = byName[stem(front) + "_b"] ?? []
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
