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
        let imageURLs = entries.filter { url in
            guard allowedExts.contains(url.pathExtension.lowercased()),
                  let values = try? url.resourceValues(forKeys: [.isRegularFileKey, .isSymbolicLinkKey]) else { return false }
            return values.isRegularFile == true && values.isSymbolicLink != true
        }
        guard !imageURLs.isEmpty else {
            throw ReadError("No JPEG, PNG, TIFF or HEIC images in \(folderURL.lastPathComponent).")
        }

        // Pair by filename before decoding. Skipping a bad page would attach every subsequent
        // back to the wrong front. Queue the whole selection atomically; UploadQueue splits it.
        let (pairs, pairing) = layout(imageURLs, singleSided: singleSided)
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

    private static func layout(_ urls: [URL], singleSided: Bool) -> ([(front: URL, back: URL?)], ScanPairing) {
        let sorted = urls.sorted { $0.lastPathComponent.localizedStandardCompare($1.lastPathComponent) == .orderedAscending }
        func stem(_ url: URL) -> String { url.deletingPathExtension().lastPathComponent }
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
        let pages = stride(from: 0, to: sorted.count, by: singleSided ? 1 : 2).map { index -> (URL, URL?) in
            (sorted[index], !singleSided && index + 1 < sorted.count ? sorted[index + 1] : nil)
        }
        return (pages, singleSided ? .fronts : .alternating)
    }
}
