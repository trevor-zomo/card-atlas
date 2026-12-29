import CryptoKit
import Foundation

/// Keep images and their Vision fingerprints with the scan that produced them. A filename
/// alone can be reused in another library, or when the last card of a load is replaced.
struct ScanSource: Equatable, Sendable {
    let server: String
    let library: String
    var libraryKey: String?

    func key(_ path: String, stamp: String) -> String {
        [server, library, libraryKey, stamp, path].compactMap { $0 }.joined(separator: "\0")
    }
}

public struct CachedSnapshot: Codable, Sendable {
    public var savedAt: Date
    public var serverURL: String
    public var state: AppState
    // On upgrade only the previously saved library may reuse unscoped image and Vision keys.
    var legacyImageOwner: String?
    var receipt: String?
}

public struct CacheStats: Sendable, Equatable {
    public var snapshotDate: Date?
    public var cachedImages: Int
    public var totalBytes: Int64

    public static let empty = CacheStats(snapshotDate: nil, cachedImages: 0, totalBytes: 0)

    public var formattedSize: String {
        ByteCountFormatter.string(fromByteCount: totalBytes, countStyle: .file)
    }
}

/// Persistent offline cache for `AppState` and card JPEG thumbnails (used on iOS for card shows and fast launch on Mac).
public actor OfflineCache {
    private let rootURL: URL
    nonisolated var featurePrintsURL: URL { rootURL.appendingPathComponent("featureprints.bin") }
    private let imagesURL: URL
    private let snapshotURL: URL
    nonisolated let receiptKey: String
    private var memoryImages: [String: Data] = [:]
    private let maxMemoryImages = 400

    public init(directory: URL? = nil) {
        let base: URL
        if let directory {
            base = directory
        } else {
            let appSupport = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask).first
                ?? FileManager.default.temporaryDirectory
            base = appSupport.appendingPathComponent("CardGrading/OfflineCache", isDirectory: true)
        }
        self.rootURL = base
        self.imagesURL = base.appendingPathComponent("images", isDirectory: true)
        self.snapshotURL = base.appendingPathComponent("snapshot.json")
        try? FileManager.default.createDirectory(at: imagesURL, withIntermediateDirectories: true)
        // The system can relocate the app container. Only custom caches need a directory-specific key.
        // Resolve aliases after creation so first use and subsequent opens agree.
        let scope = directory.map { url in
            let path = url.resolvingSymlinksInPath().path
            return SHA256.hash(data: Data(path.utf8)).map { String(format: "%02x", $0) }.joined()
        }
        self.receiptKey = "cardgrading.snapshotReceipt." + (scope ?? "default")
    }

    // MARK: - State Snapshot

    @discardableResult
    public func saveSnapshot(_ state: AppState, serverURL: String, legacyImageOwner: String = "",
                             receipt: String? = nil) -> Bool {
        let snap = CachedSnapshot(savedAt: Date(), serverURL: serverURL, state: state,
                                  legacyImageOwner: legacyImageOwner, receipt: receipt)
        let encoder = JSONEncoder()
        encoder.dateEncodingStrategy = .iso8601
        do {
            let data = try encoder.encode(snap)
            try FileManager.default.createDirectory(at: rootURL, withIntermediateDirectories: true)
            try data.write(to: snapshotURL, options: .atomic)
            return true
        } catch {
            return false
        }
    }

    public func loadSnapshot() -> CachedSnapshot? {
        guard let data = try? Data(contentsOf: snapshotURL) else { return nil }
        let decoder = JSONDecoder()
        decoder.dateDecodingStrategy = .iso8601
        return try? decoder.decode(CachedSnapshot.self, from: data)
    }

    // MARK: - Image Cache

    private func cacheKey(relativePath: String, width: Int?) -> String {
        let raw = "\(relativePath)|\(width ?? 0)"
        let digest = SHA256.hash(data: Data(raw.utf8))
        return digest.map { String(format: "%02x", $0) }.joined()
    }

    private func fileURL(forKey key: String) -> URL {
        imagesURL.appendingPathComponent(key + ".jpg")
    }

    private func etagURL(forKey key: String) -> URL {
        imagesURL.appendingPathComponent(key + ".etag")
    }

    public func cachedImage(relativePath: String, width: Int?) -> (data: Data, etag: String?)? {
        let key = cacheKey(relativePath: relativePath, width: width)
        if let mem = memoryImages[key] {
            let etag = try? String(contentsOf: etagURL(forKey: key), encoding: .utf8)
            return (mem, etag)
        }
        let path = fileURL(forKey: key)
        guard let disk = try? Data(contentsOf: path) else { return nil }
        storeInMemory(key: key, data: disk)
        let etag = try? String(contentsOf: etagURL(forKey: key), encoding: .utf8)
        return (disk, etag)
    }

    public func saveImage(_ data: Data, etag: String?, relativePath: String, width: Int?) {
        let key = cacheKey(relativePath: relativePath, width: width)
        storeInMemory(key: key, data: data)
        try? FileManager.default.createDirectory(at: imagesURL, withIntermediateDirectories: true)
        try? data.write(to: fileURL(forKey: key), options: .atomic)
        if let etag {
            try? Data(etag.utf8).write(to: etagURL(forKey: key), options: .atomic)
        }
    }

    public func invalidateImage(relativePath: String) {
        for width in [nil, 120, 180, 360, 720, 900, 960, 1600] as [Int?] {
            let key = cacheKey(relativePath: relativePath, width: width)
            memoryImages.removeValue(forKey: key)
            try? FileManager.default.removeItem(at: fileURL(forKey: key))
            try? FileManager.default.removeItem(at: etagURL(forKey: key))
        }
    }

    private func storeInMemory(key: String, data: Data) {
        if memoryImages.count >= maxMemoryImages {
            memoryImages.removeAll(keepingCapacity: true)
        }
        memoryImages[key] = data
    }

    // MARK: - Stats & Maintenance

    public func stats() -> CacheStats {
        let snapshotDate = loadSnapshot()?.savedAt
        var count = 0
        var bytes: Int64 = 0
        if let attrs = try? FileManager.default.attributesOfItem(atPath: snapshotURL.path),
           let size = attrs[.size] as? NSNumber {
            bytes += size.int64Value
        }
        if let items = try? FileManager.default.contentsOfDirectory(
            at: imagesURL,
            includingPropertiesForKeys: [.fileSizeKey]
        ) {
            for item in items where item.pathExtension == "jpg" {
                count += 1
                if let vals = try? item.resourceValues(forKeys: [.fileSizeKey]),
                   let size = vals.fileSize {
                    bytes += Int64(size)
                }
            }
        }
        return CacheStats(snapshotDate: snapshotDate, cachedImages: count, totalBytes: bytes)
    }

    @discardableResult
    public func clearAll() -> Bool {
        memoryImages.removeAll()
        let files = FileManager.default
        do {
            if files.fileExists(atPath: imagesURL.path) { try files.removeItem(at: imagesURL) }
            if files.fileExists(atPath: snapshotURL.path) { try files.removeItem(at: snapshotURL) }
            try files.createDirectory(at: imagesURL, withIntermediateDirectories: true)
            return true
        } catch {
            return false
        }
    }
}
