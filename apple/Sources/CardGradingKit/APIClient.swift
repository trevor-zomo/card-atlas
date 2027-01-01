import CryptoKit
import Foundation

public enum APIError: LocalizedError, Sendable {
    case invalidURL(String)
    case httpError(Int, String)
    case networkError(String)
    case decodeError(String)
    case feederStatusUnknown(Int?)

    public var errorDescription: String? {
        switch self {
        case .invalidURL(let url): "Invalid server URL: \(url)"
        case .httpError(let code, let message): message.isEmpty ? "HTTP \(code)" : message
        case .networkError(let message): message
        case .decodeError(let message): "Could not read server response: \(message)"
        case .feederStatusUnknown(let code):
            "Scan status unknown\(code.map { " (HTTP \($0))" } ?? ""). \(FeederReview.recoveryAdvice)"
        }
    }
}

private struct ErrorEnvelope: Decodable {
    let error: String?
}

/// Only a failed connection to the selected loopback port permits a reader
/// launch. A timeout or a dropped reply could belong to an occupied listener.
struct LocalConnectionRefused: Error {}

private struct ReaderSessionStamp: Decodable {
    let library: String
    let libraryKey: String
    let readerOnly: Bool

    enum CodingKeys: String, CodingKey {
        case library, libraryKey = "library_key", readerOnly = "mac_reader_only"
    }
}

private struct RestoredScan: Decodable {
    let name: String
    enum CodingKeys: String, CodingKey { case restored }

    init(from decoder: Decoder) throws {
        guard try captureSucceeded(decoder) else { throw APIError.decodeError("Unconfirmed restore.") }
        name = try decoder.container(keyedBy: CodingKeys.self).decode(String.self, forKey: .restored)
    }
}

/// The scan endpoints can omit ok. A contradictory HTTP 200 must never authorize a
/// pass or make an uncertain submission look successful.
func captureSucceeded(_ decoder: Decoder) throws -> Bool {
    let fields = try decoder.container(keyedBy: PingInfo.CodingKeys.self)
    if fields.contains(.ok), try !fields.decode(Bool.self, forKey: .ok) { return false }
    return try ErrorEnvelope(from: decoder).error == nil
}

/// A redirect could fetch capabilities from a different server, contact a different device
/// or silently switch a pilot POST to a standard scan.
private final class FeederRedirectPolicy: NSObject, URLSessionTaskDelegate {
    func urlSession(_ session: URLSession, task: URLSessionTask,
                    willPerformHTTPRedirection response: HTTPURLResponse, newRequest request: URLRequest,
                    completionHandler: @escaping @Sendable (URLRequest?) -> Void) {
        completionHandler(nil)
    }
}

/// Older servers can omit health fields. Never override an explicit failure with a
/// capability flag. Photos and file imports do not need scanner software.
private struct CaptureServer: Decodable {
    let info: PingInfo
    let scannerAvailable: Bool

    init(from decoder: Decoder) throws {
        let fields = try decoder.container(keyedBy: PingInfo.CodingKeys.self)
        info = try PingInfo(from: decoder)
        scannerAvailable = !fields.contains(.scanner) || info.scanner
        guard !fields.contains(.app) || info.app == "card-grading",
              try captureSucceeded(decoder) else {
            throw APIError.decodeError("Could not verify this library server.")
        }
    }
}

/// Library snapshots tolerate incomplete legacy jobs. An acknowledgement that a physical
/// request was accepted has to identify an actual scan, even if it finished immediately.
private struct FeederReceipt: Decodable {
    let job: JobStatus

    init(from decoder: Decoder) throws {
        let fields = try decoder.container(keyedBy: JobStatus.CodingKeys.self)
        job = try JobStatus(from: decoder)
        guard try fields.decode(Int.self, forKey: .number) > 0,
              try captureSucceeded(decoder),
              job.lane == "scan", job.kind == "scan", !job.automatic, job.uploadId.isEmpty,
              job.isRunning || job.isDone || job.isFailed else {
            throw APIError.feederStatusUnknown(nil)
        }
    }
}

/// A missing or malformed lane is different from an explicitly idle scanner. The normal jobs
/// decoder is intentionally forgiving for old snapshots, so validate the recovery read here.
private struct FeederJobs: Decodable {
    let snapshot: JobsSnapshot
    enum CodingKeys: String, CodingKey { case scan }

    init(from decoder: Decoder) throws {
        let fields = try decoder.container(keyedBy: CodingKeys.self)
        snapshot = try JobsSnapshot(from: decoder)
        guard try captureSucceeded(decoder) else {
            throw APIError.decodeError("Scanner jobs unavailable.")
        }
        if try !fields.decodeNil(forKey: .scan) {
            guard let scan = snapshot.jobs.scan, scan.number > 0, scan.lane == "scan",
                  scan.isRunning || scan.isDone || scan.isFailed else {
                throw APIError.decodeError("Scanner job status unavailable.")
            }
        }
    }
}

/// The ordinary snapshot decoder tolerates incomplete old jobs. A malformed
/// work record cannot give permission to terminate a running server.
private struct EngineJobs: Decodable {
    let scanIdle: Bool
    let workIdle: Bool?
    enum Key: String, CodingKey { case work }

    init(from decoder: Decoder) throws {
        let jobs = try FeederJobs(from: decoder).snapshot.jobs
        scanIdle = jobs.scan?.isRunning != true
        let fields = try decoder.container(keyedBy: Key.self)
        if !fields.contains(.work) {
            workIdle = nil
        } else if try fields.decodeNil(forKey: .work) {
            workIdle = true
        } else if let work = jobs.work {
            workIdle = work.number > 0 && work.lane == "work" && (work.isDone || work.isFailed)
        } else {
            workIdle = false
        }
    }
}

public struct ChangedResponse: Codable, Sendable {
    public let changed: Int
    public let toConfirm: Int?
    public let activityID: String?
    enum CodingKeys: String, CodingKey { case changed, toConfirm = "to_confirm", activityID = "activity_id" }
}

public struct DeletedResponse: Codable, Sendable {
    public let deleted: String
    public let activityID: String?
    enum CodingKeys: String, CodingKey { case deleted, activityID = "activity_id" }
}

public struct APIClient: Sendable {
    /// Copies share this identity. A fresh connection at the same URL gets a new one.
    let instanceID = UUID()
    public let baseURL: URL
    public let token: String?
    let libraryKey: String?
    let library: String?
    let requiresMacReader: Bool
    private let session: URLSession

    public init(baseURL: URL, token: String? = nil, session: URLSession? = nil,
                libraryKey: String? = nil, library: String? = nil, requiresMacReader: Bool = false) {
        self.baseURL = baseURL
        self.requiresMacReader = requiresMacReader
        self.libraryKey = libraryKey
        self.library = library
        let trimmed = token?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        self.token = trimmed.isEmpty ? nil : trimmed
        if let session {
            self.session = session
        } else {
            self.session = URLSession(configuration: Self.sessionConfiguration)
        }
    }

    /// A request ends when nothing has come or gone for its timeout. One that makes progress may take long: a full
    /// capture is 46 MB, and away from home it can need several minutes.
    static var sessionConfiguration: URLSessionConfiguration {
        let config = URLSessionConfiguration.default
        config.timeoutIntervalForRequest = 20
        config.timeoutIntervalForResource = 3600
        config.waitsForConnectivity = false
        return config
    }

    public static func normalizeURLString(_ raw: String) -> URL? {
        var text = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty else { return nil }
        if !text.contains("://") {
            text = "http://" + text
        }
        while text.hasSuffix("/") {
            text.removeLast()
        }
        return URL(string: text)
    }

    // MARK: - Request Helpers

    private func makeURL(path: String, query: [URLQueryItem] = []) throws -> URL {
        guard var components = URLComponents(url: baseURL, resolvingAgainstBaseURL: false) else {
            throw APIError.invalidURL(baseURL.absoluteString)
        }
        let cleanPath = path.hasPrefix("/") ? path : "/" + path
        let basePath = components.path.hasSuffix("/") ? String(components.path.dropLast()) : components.path
        components.path = basePath + cleanPath
        if !query.isEmpty {
            components.queryItems = query
        }
        guard let url = components.url else {
            throw APIError.invalidURL(baseURL.absoluteString + cleanPath)
        }
        return url
    }

    private func makeRequest(
        path: String,
        method: String = "GET",
        query: [URLQueryItem] = [],
        body: Data? = nil,
        timeout: TimeInterval? = nil
    ) throws -> URLRequest {
        let url = try makeURL(path: path, query: query)
        var req = URLRequest(url: url)
        req.httpMethod = method
        if path == "/api/ping" || path == "/api/scanners/v1" || path == "/api/rescans/alignment" {
            req.cachePolicy = .reloadIgnoringLocalCacheData
            req.setValue("no-cache", forHTTPHeaderField: "Cache-Control")
        }
        if let timeout { req.timeoutInterval = timeout }
        // An in-flight request still belongs to the snapshot that created this client.
        // Discovery and an explicit refresh must be able to see a replacement library.
        if requiresMacReader {
            guard let libraryKey, !libraryKey.isEmpty, let library, !library.isEmpty else {
                throw APIError.invalidURL("Select the original Mac reader library first.")
            }
            req.setValue("1", forHTTPHeaderField: "X-Card-Mac-Reader-Only")
            req.setValue(libraryKey, forHTTPHeaderField: "X-Card-Library")
            req.cachePolicy = .reloadIgnoringLocalCacheData
            req.setValue("no-cache", forHTTPHeaderField: "Cache-Control")
        } else if let libraryKey, path != "/api/ping", path != "/api/state" {
            req.setValue(libraryKey, forHTTPHeaderField: "X-Card-Library")
        }
        if let token {
            req.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
        }
        if let body {
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
            req.httpBody = body
        }
        return req
    }

    private func sendJSON<T: Decodable>(
        path: String,
        method: String = "GET",
        query: [URLQueryItem] = [],
        bodyDict: [String: Any]? = nil,
        timeout: TimeInterval? = nil,
        rejectRedirects: Bool = false
    ) async throws -> T {
        let bodyData: Data?
        if let bodyDict {
            bodyData = try JSONSerialization.data(withJSONObject: bodyDict)
        } else if method == "POST" {
            bodyData = Data("{}".utf8)
        } else {
            bodyData = nil
        }
        let request = try makeRequest(path: path, method: method, query: query, body: bodyData, timeout: timeout)
        return try await execute(request, delegate: rejectRedirects ? FeederRedirectPolicy() : nil)
    }

    private func sendEncodable<Body: Encodable, T: Decodable>(
        path: String,
        method: String = "POST",
        body: Body,
        timeout: TimeInterval? = nil,
        verifiedLibraryKey: String? = nil
    ) async throws -> T {
        let encoder = JSONEncoder()
        encoder.outputFormatting = .withoutEscapingSlashes
        let encoded = try encoder.encode(body)
        if encoded.count > 50_000_000 && ["/api/upload/scans", "/api/upload/scans/v1", "/api/capture/check"].contains(path) {
            throw APIError.httpError(413, "These images exceed the server request limit. Keep the files and import them on the library computer.")
        }
        if encoded.count > 50_000_000 && ["/api/upload", "/api/upload/v1"].contains(path) {
            throw APIError.httpError(413, "Upload is too large. Retake at a smaller size. The original is still queued.")
        }
        // A verified destination may not redirect the selected photos to another library.
        var request = try makeRequest(path: path, method: method, body: encoded, timeout: timeout)
        if let verifiedLibraryKey { request.setValue(verifiedLibraryKey, forHTTPHeaderField: "X-Card-Library") }
        return try await execute(request, delegate: FeederRedirectPolicy())
    }

    private func execute<T: Decodable>(_ request: URLRequest, delegate: URLSessionTaskDelegate? = nil,
                                       localProbe: Bool = false) async throws -> T {
        let data: Data
        let response: URLResponse
        let policy = delegate ?? (requiresMacReader ? FeederRedirectPolicy() : nil)
        do {
            (data, response) = try await session.data(for: request, delegate: policy)
        } catch let error as URLError where localProbe && error.code == .cannotConnectToHost {
            throw LocalConnectionRefused()
        } catch {
            throw APIError.networkError(error.localizedDescription)
        }
        guard let http = response as? HTTPURLResponse else {
            throw APIError.networkError("Unexpected response from server")
        }
        if policy is FeederRedirectPolicy, http.url != request.url {
            throw APIError.networkError("The library server changed.")
        }
        guard (200 ..< 300).contains(http.statusCode) else {
            let msg = (try? JSONDecoder().decode(ErrorEnvelope.self, from: data).error)
                ?? HTTPURLResponse.localizedString(forStatusCode: http.statusCode)
            throw APIError.httpError(http.statusCode, msg)
        }
        if requiresMacReader, let path = request.url?.path, path.hasSuffix("/api/ping") || path.hasSuffix("/api/jobs") {
            guard let reply = try? JSONDecoder().decode(ReaderSessionStamp.self, from: data),
                  reply.readerOnly, reply.libraryKey == libraryKey, reply.library == library else {
                throw APIError.httpError(409, "Check the original Mac reader and library in Tools.")
            }
        }
        do {
            return try JSONDecoder().decode(T.self, from: data)
        } catch {
            throw APIError.decodeError(error.localizedDescription)
        }
    }

    private static func encodedCardId(_ cardId: String) -> String {
        cardId.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) ?? cardId
    }

    // MARK: - Core Read Endpoints

    public func ping() async throws -> PingInfo {
        try await sendJSON(path: "/api/ping", timeout: 5)
    }

    #if os(macOS)
    /// Only the loopback listener itself can confirm the requested local mode.
    func localEnginePing() async throws -> PingInfo {
        guard baseURL.scheme == "http", baseURL.host == "127.0.0.1", token == nil else {
            throw APIError.invalidURL("Expected a local engine probe without credentials.")
        }
        let result: CaptureServer = try await execute(makeRequest(path: "/api/ping", timeout: 5),
                                                      delegate: FeederRedirectPolicy(), localProbe: true)
        return result.info
    }
    #endif

    public func fetchState() async throws -> AppState {
        try await sendJSON(path: "/api/state")
    }

    /// The job of each lane and how the cards that wait stand: a few lines, without the cards.
    /// `nil` from a server from before the lanes, which does not know the question (see `fetchJob`).
    public func fetchJobs() async throws -> JobsSnapshot? {
        do {
            let snapshot: JobsSnapshot = try await sendJSON(path: "/api/jobs", timeout: 8)
            return snapshot
        } catch APIError.httpError(404, _) {
            if requiresMacReader { throw APIError.httpError(409, "Check the original Mac reader in Tools.") }
            return nil
        }
    }

    /// The one job of a server from before the lanes. A newer server answers this too, for the
    /// apps that know of one job only: what the app goes by there is `fetchJobs`.
    public func fetchJob() async throws -> JobStatus? {
        let request = try makeRequest(path: "/api/job", timeout: 8)
        let data: Data
        let response: URLResponse
        do {
            (data, response) = try await session.data(for: request)
        } catch {
            throw APIError.networkError(error.localizedDescription)
        }
        guard let http = response as? HTTPURLResponse else {
            throw APIError.networkError("Unexpected response")
        }
        guard (200 ..< 300).contains(http.statusCode) else {
            let msg = (try? JSONDecoder().decode(ErrorEnvelope.self, from: data).error) ?? "HTTP \(http.statusCode)"
            throw APIError.httpError(http.statusCode, msg)
        }
        if String(data: data, encoding: .utf8)?.trimmingCharacters(in: .whitespacesAndNewlines) == "null" {
            return nil
        }
        return try JSONDecoder().decode(JobStatus.self, from: data)
    }

    /// The card reader as the server sees it. With `refresh` the server checks it now.
    public func fetchReader(refresh: Bool) async throws -> ReaderStatus {
        try await sendJSON(
            path: "/api/reader",
            query: refresh ? [URLQueryItem(name: "refresh", value: "1")] : [],
            timeout: 30
        )
    }

    /// The AI grader as the server sees it. With `refresh` the server asks it now.
    public func fetchGrader(refresh: Bool) async throws -> GraderStatus {
        try await sendJSON(
            path: "/api/grader",
            query: refresh ? [URLQueryItem(name: "refresh", value: "1")] : [],
            timeout: 30
        )
    }

    /// Only called for explicit scanner discovery or a freshly confirmed pass. Never reuse a
    /// previous capability check, even for an ordinary, untargeted scan at the same address.
    private func checkFeeder(pilot: Bool, scannerKey: String? = nil) async throws -> PingInfo {
        let info: PingInfo
        do {
            let server = try await captureServer()
            guard server.scannerAvailable else { throw APIError.decodeError("Scanner service unavailable.") }
            info = server.info
        } catch {
            throw APIError.networkError("Could not verify this library server. No scanner request was sent.")
        }
        guard info.feederConfirmation else {
            throw APIError.httpError(412, "Update the library server to require a fresh confirmation for each feeder pass. No scanner request was sent.")
        }
        guard info.feederRoutesV1 else {
            throw APIError.httpError(412, "Update CardAtlas on the library computer before using the scanner. No scanner request was sent.")
        }
        guard !pilot || info.ff680wPilot else {
            throw APIError.httpError(412, "This server does not support the FF-680W pilot. No scanner request was sent.")
        }
        guard library == nil || library == info.library,
              libraryKey == nil || libraryKey == info.libraryKey,
              scannerKey == nil || scannerKey == info.libraryKey else {
            throw APIError.httpError(412, "The library changed. Refresh the library and check the scanner selection. No scanner request was sent.")
        }
        return info
    }

    /// A lookup can probe USB and network devices. Keep it off the library refresh path.
    func discoverScanners(pilot: Bool, validate: (@MainActor @Sendable () throws -> Void)? = nil)
    async throws -> (devices: ScannersResponse, server: PingInfo) {
        let info = try await checkFeeder(pilot: pilot)
        var request = try makeRequest(path: "/api/scanners/v1", timeout: 20)
        request.setValue(info.libraryKey, forHTTPHeaderField: "X-Card-Library")
        try await validate?()
        try Task.checkCancellation()
        let devices: ScannersResponse = try await execute(request, delegate: FeederRedirectPolicy())
        return (devices, info)
    }

    public func fetchScanners() async throws -> ScannersResponse {
        try await discoverScanners(pilot: false).devices
    }

    public func fetchFailedScans() async throws -> [FailedScan] {
        try await execute(feederRead("/api/failed_scans", scannerKey: nil), delegate: FeederRedirectPolicy())
    }

    private func feederRead(_ path: String, scannerKey: String?) throws -> URLRequest {
        var request = try makeRequest(path: path, timeout: 8)
        request.cachePolicy = .reloadIgnoringLocalCacheData
        request.setValue("no-cache", forHTTPHeaderField: "Cache-Control")
        request.setValue(libraryKey ?? scannerKey, forHTTPHeaderField: "X-Card-Library")
        return request
    }

    private func feederJobs(scannerKey: String?) async throws -> JobsSnapshot {
        let request = try feederRead("/api/jobs", scannerKey: scannerKey)
        let jobs: FeederJobs = try await execute(request, delegate: FeederRedirectPolicy())
        return jobs.snapshot
    }

    /// Another client can submit a pass or start a read between menu bar polls.
    func confirmsIdleEngine(requireWork: Bool) async -> Bool {
        guard let request = try? feederRead("/api/jobs", scannerKey: libraryKey),
              let current: EngineJobs = try? await execute(request, delegate: FeederRedirectPolicy()) else { return false }
        return !Task.isCancelled && current.scanIdle && (current.workIdle ?? !requireWork)
    }

    func fetchFeederStatus(scannerKey: String?) async throws -> (JobsSnapshot, [FailedScan]) {
        let jobs = try await feederJobs(scannerKey: scannerKey)
        let saved: [FailedScan] = try await execute(feederRead("/api/failed_scans", scannerKey: scannerKey),
                                                   delegate: FeederRedirectPolicy())
        guard saved.allSatisfy(\.validInventory) else {
            throw APIError.decodeError("Saved scans unavailable.")
        }
        if jobs.jobs.feederRevision != nil {
            let after = try await feederJobs(scannerKey: scannerKey)
            guard jobs.jobs.sameFeeder(as: after.jobs) else {
                throw APIError.httpError(409, "The last scanner job changed while checking saved scans.")
            }
        }
        return (jobs, saved)
    }

    public func fetchInspectGeometry(_ cardId: String) async throws -> CardInspectGeometry {
        try await sendJSON(path: "/api/card/\(Self.encodedCardId(cardId))/inspect")
    }

    public func fetchEvidence(_ cardId: String, side: String) async throws -> ScanEvidence {
        let report: ScanEvidence = try await sendJSON(
            path: "/api/card/\(Self.encodedCardId(cardId))/evidence",
            query: [URLQueryItem(name: "side", value: side)], timeout: 60
        )
        guard report.side == side, report.width > 0, report.height > 0, report.imageSHA256.count == 64 else {
            throw APIError.decodeError("The report does not match this scan.")
        }
        return report
    }

    /// A previously cached thumbnail, or a different image with the same dimensions, is not evidence.
    public func fetchReviewedScan(relativePath: String, report: ScanEvidence) async throws -> Data {
        let result = try await fetchImageData(relativePath: relativePath, sha256: report.imageSHA256)
        guard let data = result.data,
              SHA256.hash(data: data).map({ String(format: "%02x", $0) }).joined() == report.imageSHA256 else {
            throw APIError.httpError(409, "The scan changed. Reload the findings.")
        }
        return data
    }

    public func saveFinding(_ cardId: String, report: ScanEvidence, findingID: String,
                            decision: FindingDecision) async throws -> FindingReviews {
        try await sendJSON(
            path: "/api/card/\(Self.encodedCardId(cardId))/evidence", method: "POST",
            bodyDict: ["side": report.side, "image_sha256": report.imageSHA256, "revision": report.revision,
                       "finding_id": findingID, "decision": decision.rawValue], timeout: 60
        )
    }

    public func fetchSubmissionCSV() async throws -> String {
        var req = try makeRequest(path: "/api/submission.csv")
        req.cachePolicy = .reloadIgnoringLocalCacheData
        let data: Data
        let response: URLResponse
        do {
            (data, response) = try await session.data(for: req)
        } catch {
            throw APIError.networkError(error.localizedDescription)
        }
        guard let http = response as? HTTPURLResponse else {
            throw APIError.networkError("Unexpected response from server")
        }
        guard (200 ..< 300).contains(http.statusCode) else {
            let msg = (try? JSONDecoder().decode(ErrorEnvelope.self, from: data).error)
                ?? HTTPURLResponse.localizedString(forStatusCode: http.statusCode)
            throw APIError.httpError(http.statusCode, msg)
        }
        guard let text = String(data: data, encoding: .utf8) else {
            throw APIError.decodeError("Submission CSV was not valid UTF-8")
        }
        return text
    }

    // MARK: - Images

    public func imageURL(relativePath: String, width: Int? = nil, cacheBuster: Int = 0) -> URL? {
        let encodedSegments = relativePath
            .split(separator: "/")
            .map { String($0).addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) ?? String($0) }
            .joined(separator: "/")
        var query: [URLQueryItem] = []
        if let width { query.append(URLQueryItem(name: "w", value: String(width))) }
        if cacheBuster > 0 { query.append(URLQueryItem(name: "t", value: String(cacheBuster))) }
        return try? makeURL(path: "/image/\(encodedSegments)", query: query)
    }

    public func fetchImageData(relativePath: String, width: Int? = nil, etag: String? = nil,
                               sha256: String? = nil) async throws -> (data: Data?, etag: String?) {
        let encodedSegments = relativePath
            .split(separator: "/")
            .map { String($0).addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) ?? String($0) }
            .joined(separator: "/")
        var query: [URLQueryItem] = []
        if let width { query.append(URLQueryItem(name: "w", value: String(width))) }
        if let sha256 { query.append(URLQueryItem(name: "sha256", value: sha256)) }
        var req = try makeRequest(path: "/image/\(encodedSegments)", query: query)
        req.cachePolicy = .reloadIgnoringLocalCacheData
        if let etag { req.setValue(etag, forHTTPHeaderField: "If-None-Match") }

        let (data, response) = try await session.data(for: req)
        guard let http = response as? HTTPURLResponse else {
            throw APIError.networkError("Invalid image response")
        }
        if http.statusCode == 304 {
            return (nil, etag)
        }
        if http.statusCode == 409, sha256 != nil {
            throw APIError.httpError(409, "The scan changed. Reload the findings.")
        }
        guard (200 ..< 300).contains(http.statusCode) else {
            throw APIError.httpError(http.statusCode, "Image unavailable (HTTP \(http.statusCode))")
        }
        return (data, http.value(forHTTPHeaderField: "ETag"))
    }

    public func fetchCornerImageData(
        cardId: String,
        side: String,
        corner: CornerPosition,
        etag: String? = nil
    ) async throws -> (data: Data?, etag: String?) {
        let encodedSide = side.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) ?? side
        var req = try makeRequest(
            path: "/image/corner/\(Self.encodedCardId(cardId))/\(encodedSide)/\(corner.rawValue)"
        )
        req.cachePolicy = .reloadIgnoringLocalCacheData
        if let etag { req.setValue(etag, forHTTPHeaderField: "If-None-Match") }

        let data: Data
        let response: URLResponse
        do {
            (data, response) = try await session.data(for: req)
        } catch {
            throw APIError.networkError(error.localizedDescription)
        }
        guard let http = response as? HTTPURLResponse else {
            throw APIError.networkError("Invalid corner image response")
        }
        if http.statusCode == 304 {
            return (nil, etag)
        }
        guard (200 ..< 300).contains(http.statusCode) else {
            throw APIError.httpError(http.statusCode, "Corner image unavailable (HTTP \(http.statusCode))")
        }
        return (data, http.value(forHTTPHeaderField: "ETag"))
    }

    // MARK: - Card Edits

    public func updateCard(_ cardId: String, changes: [String: String], version: String? = nil) async throws -> Card {
        if let decision = changes["duplicate"] {
            guard decision.isEmpty, changes.count == 1, version?.isEmpty == false else {
                throw APIError.httpError(409, "Review both cards before changing a copy decision.")
            }
            _ = try checkedLibrary()
        }
        var fields = changes
        fields["_version"] = version
        return try await sendJSON(path: "/api/card/\(Self.encodedCardId(cardId))", method: "POST", bodyDict: fields)
    }

    /// A review-only read can have no candidate ID. Never send these fields as
    /// a catalogue edit, even when the server lacks the device reader endpoint.
    func requireDeviceReview() async throws {
        let key = try checkedLibrary()
        let info = try await captureServer().info
        guard info.ok, info.app == "card-grading", info.deviceReviewV1, info.libraryKey == key else {
            throw APIError.httpError(412, "Reconnect to the updated library server to save the pair for review.")
        }
    }

    func submitDeviceReview(_ card: Card, item: IdentityItem?, reading: DeviceCardReading,
                            validate: @MainActor @Sendable () throws -> Void) async throws {
        struct Receipt: Decodable {
            let card_id, activity_id: String
            let review_only, check_pair, confirmed: Bool
            let ok: Bool?
            let error: String?
        }
        guard let version = card.editVersion, !version.isEmpty,
              card.readBy != "hand", card.cardCode.isEmpty, reading.disputesPair(on: card),
              card.pendingMatch ? (item == nil && card.deviceReviewVersion?.isEmpty == false)
                                : (item?.cardID == card.id && item?.version.isEmpty == false) else {
            throw APIError.httpError(409, "Refresh and check both scans before saving this pair for review.")
        }
        try await requireDeviceReview()
        try await validate()
        try Task.checkCancellation()
        var payload = try Self.stagedReading(reading)
        payload["review_only"] = true
        payload["_version"] = version
        if card.pendingMatch { payload["device_review_version"] = card.deviceReviewVersion }
        else { payload["version"] = item?.version }
        let request = try makeRequest(path: "/api/card/\(Self.encodedCardId(card.id))/device_read",
                                      method: "POST", body: JSONSerialization.data(withJSONObject: payload), timeout: 90)
        let reply: Receipt = try await execute(request, delegate: FeederRedirectPolicy())
        guard reply.review_only, reply.check_pair, !reply.confirmed, reply.card_id == card.id,
              !reply.activity_id.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty, reply.ok != false, reply.error == nil else {
            throw APIError.decodeError("The server did not confirm the scan pair review. Refresh and check both scans.")
        }
    }

    /// Only legacy readings without a version or face evidence can fall back
    /// to separate rotation and edit calls on an older server.
    public func submitDeviceRead(_ cardId: String, reading: DeviceCardReading, version: String? = nil) async throws -> Card {
        guard reading.isIdentifiable, !reading.conflictingFields else {
            throw APIError.httpError(409, "Check this reading in Identify cards.")
        }
        var payload: [String: Any] = [
            "year": reading.year,
            "brand": reading.brand,
            "card_number": reading.cardNumber,
            "player": reading.player,
            "identify_note": reading.identifyNote,
            "read_by": reading.readBy,
        ]
        payload["_version"] = version
        if !reading.team.isEmpty { payload["team"] = reading.team }
        if !reading.playerPosition.isEmpty { payload["player_position"] = reading.playerPosition }
        if let evidence = reading.evidence {
            payload["evidence"] = try JSONSerialization.jsonObject(with: JSONEncoder().encode(evidence))
        }
        if reading.frontRotationCW != 0 { payload["front_rotation"] = reading.frontRotationCW }
        if reading.backRotationCW != 0 { payload["back_rotation"] = reading.backRotationCW }

        do {
            return try await sendJSON(
                path: "/api/card/\(Self.encodedCardId(cardId))/device_read",
                method: "POST",
                bodyDict: payload
            )
        } catch APIError.httpError(404, _) where version == nil && reading.evidence == nil {
            // A missing card or face evidence must never fall through to separate unguarded edits.
            if reading.frontRotationCW != 0 {
                _ = try? await rotateCard(cardId, side: "front", degrees: reading.frontRotationCW)
            }
            if reading.backRotationCW != 0 {
                _ = try? await rotateCard(cardId, side: "back", degrees: reading.backRotationCW)
            }
            var changes: [String: String] = [
                "year": reading.year,
                "brand": reading.brand,
                "card_number": reading.cardNumber,
                "player": reading.player,
            ]
            if !reading.team.isEmpty { changes["team"] = reading.team }
            if !reading.playerPosition.isEmpty { changes["player_position"] = reading.playerPosition }
            return try await updateCard(cardId, changes: changes)
        }
    }

    public func rotateCard(_ cardId: String, side: String, degrees: Int, version: String? = nil) async throws -> Card {
        var payload: [String: Any] = ["side": side, "degrees": degrees]
        payload["_version"] = version
        return try await sendJSON(
            path: "/api/card/\(Self.encodedCardId(cardId))/rotate",
            method: "POST",
            bodyDict: payload
        )
    }

    public func swapCard(_ cardId: String, version: String? = nil) async throws -> Card {
        try await sendJSON(path: "/api/card/\(Self.encodedCardId(cardId))/swap", method: "POST",
                           bodyDict: version.map { ["_version": $0] })
    }

    public func measureCard(_ cardId: String) async throws -> Card {
        try await sendJSON(path: "/api/card/\(Self.encodedCardId(cardId))/measure", method: "POST")
    }

    /// Has the AI grader grade this one card now, and answers with the card as it is then.
    public func aiGradeCard(_ cardId: String) async throws -> Card {
        try await sendJSON(path: "/api/card/\(Self.encodedCardId(cardId))/ai_grade", method: "POST", timeout: 120)
    }

    public func deleteCard(_ cardId: String, version: String? = nil) async throws -> DeletedResponse {
        let path = "/api/card/\(Self.encodedCardId(cardId))"
        if let version {
            return try await sendJSON(path: path + "/delete", method: "POST", bodyDict: ["_version": version])
        }
        return try await sendJSON(path: path, method: "DELETE")
    }

    public func decideDuplicates(_ selection: DuplicateSelection, duplicate: String) async throws -> ChangedResponse {
        guard duplicate == "copy", try checkedLibrary() == selection.libraryKey else {
            throw APIError.httpError(409, "Review each physical copy individually before linking scans.")
        }
        return try await sendJSON(
            path: "/api/duplicates/confirm",
            method: "POST",
            bodyDict: ["card_ids": selection.versions.keys.sorted(), "duplicate": duplicate,
                       "_versions": selection.versions, "library_key": selection.libraryKey]
        )
    }

    public func setKeptApart(cardIds: [String], keptApart: String) async throws -> ChangedResponse {
        try await sendJSON(
            path: "/api/kept_apart",
            method: "POST",
            bodyDict: ["card_ids": cardIds, "kept_apart": keptApart]
        )
    }

    public func setTriage(cardIds: [String], triage: String) async throws -> ChangedResponse {
        try await sendJSON(
            path: "/api/triage",
            method: "POST",
            bodyDict: ["card_ids": cardIds, "triage": triage, "receipt": true]
        )
    }

    // MARK: - Settings

    public func updateSettings(_ changes: [String: Any]) async throws -> LibrarySettings {
        try await sendJSON(path: "/api/settings", method: "POST", bodyDict: changes)
    }

    // MARK: - Measurement review and rescans

    public func previewMeasurements(_ scope: MeasurementScope) async throws -> JobStatus {
        try await sendJSON(path: "/api/measurements/preview", method: "POST", bodyDict: scope.parameters)
    }

    public func measurementHistory() async throws -> [MeasurementRun] {
        struct History: Decodable { let runs: [MeasurementRun] }
        let result: History = try await sendJSON(path: "/api/measurements")
        return result.runs
    }

    public func measurementRun(_ id: String) async throws -> MeasurementRun {
        try await sendJSON(path: "/api/measurements", query: [URLQueryItem(name: "run_id", value: id)])
    }

    public func decideMeasurements(_ action: MeasurementDecision, runID: String, cardIDs: [String]) async throws -> MeasurementRun {
        try await sendJSON(path: "/api/measurements/decide", method: "POST",
                           bodyDict: ["action": action.rawValue, "run_id": runID, "card_ids": cardIDs], timeout: 120)
    }

    public func setPulled(_ pulled: Bool, card: Card) async throws -> PullResult {
        try await sendJSON(path: "/api/rescans/pull", method: "POST",
                           bodyDict: ["card_id": card.cardId, "stamp": card.scannedAt, "pulled": pulled])
    }

    public func resolveRescan(_ scan: Card, original: Card?, approval: CopyReview.Approval? = nil) async throws -> MatchResult {
        guard scan.pendingMatch, scan.duplicate.isEmpty else {
            throw APIError.httpError(409, "Refresh the pending scans before deciding.")
        }
        try await checkLink(approval, scan: scan, earlier: original)
        var payload: [String: Any] = ["card_id": scan.cardId, "stamp": scan.scannedAt, "code": scan.cardCode,
            "decision": original == nil ? "separate" : "link", "library_key": try checkedLibrary(),
            "_versions": try versions([scan] + (original.map { [$0] } ?? []))]
        if let original {
            payload["target_id"] = original.cardId
            payload["target_stamp"] = original.scannedAt
        }
        return try await sendJSON(path: "/api/rescans/match", method: "POST", bodyDict: payload, timeout: 60,
                                  rejectRedirects: approval != nil)
    }

    @discardableResult
    public func changeSession(_ action: RescanAction, version: String? = nil, cardIDs: [String] = [],
                              cleanupVersion: String? = nil) async throws -> RescanSession? {
        struct Result: Decodable { let session: RescanSession? }
        var payload: [String: Any] = ["action": action.rawValue]
        if action == .start {
            payload["card_ids"] = cardIDs
            payload["cleanup_version"] = cleanupVersion
        } else { payload["version"] = version }
        let result: Result = try await sendJSON(path: "/api/rescans/session", method: "POST",
                                                bodyDict: payload, timeout: 90)
        return result.session
    }

    // MARK: - Shared review and physical storage

    private func versions(_ cards: [Card]) throws -> [String: String] {
        var versions: [String: String] = [:]
        for card in cards {
            guard let version = card.editVersion, !version.isEmpty, versions[card.id] == nil else {
                throw APIError.httpError(409, "Check the current cards before saving.")
            }
            versions[card.id] = version
        }
        return versions
    }

    private func checkedLibrary() throws -> String {
        guard let libraryKey, !libraryKey.isEmpty else {
            throw APIError.httpError(409, "Reconnect to this library before saving.")
        }
        return libraryKey
    }

    public func quickReview(_ action: QuickAction, session: QuickSession? = nil) async throws -> QuickSession {
        var body: [String: Any] = ["library_key": try checkedLibrary(), "version": session?.version ?? ""]
        switch action {
        case .open: body["action"] = "open"
        case .start(let size, let scope):
            body["action"] = "start"
            body["load_id"] = scope
            body["size"] = size
        case .mark(let id, let choice):
            guard session?.items.contains(where: { $0.id == id }) == true else {
                throw APIError.decodeError("Open this review group again.")
            }
            body["action"] = "mark"
            body["card_id"] = id
            body["choice"] = choice.rawValue
        case .discard: body["action"] = "discard"
        case .finish:
            guard let marks = session?.marked, !marks.isEmpty, Set(marks.map(\.id)).count == marks.count else {
                throw APIError.decodeError("Review at least one suggestion first.")
            }
            body["action"] = "finish"
            body["choices"] = Dictionary(uniqueKeysWithValues: marks.map { ($0.id, $0.choice.rawValue) })
        }
        return try await sendJSON(path: "/api/quick-review", method: "POST", bodyDict: body, timeout: 90)
    }

    public func quickScans(_ candidate: QuickCandidate) async throws -> QuickScans {
        try await sendJSON(path: "/api/quick-review/scans", method: "POST",
            bodyDict: ["library_key": try checkedLibrary(), "card_id": candidate.id, "version": candidate.version],
            timeout: 60)
    }

    public func gradingCenter(_ action: GradingCenterAction, shown: GradingCenter? = nil) async throws -> GradingCenter {
        var body: [String: Any] = ["library_key": try checkedLibrary(), "version": shown?.version ?? ""]
        switch action {
        case .open: body["action"] = "open"
        case .inspect(let id, let checks, let note):
            body["action"] = "inspect"
            body["card_id"] = id
            body["checks"] = checks
            body["note"] = note
        case .costs(let budget, let shipping, let insurance):
            body["action"] = "costs"
            body["budget"] = budget
            body["shipping"] = shipping
            body["insurance"] = insurance
        case .add(let id): body["action"] = "add"; body["card_id"] = id
        case .remove(let id): body["action"] = "remove"; body["card_id"] = id
        case .recheck(let id): body["action"] = "recheck"; body["card_id"] = id
        case .propose:
            body["action"] = "propose"
            body["card_ids"] = shown?.plan.proposed ?? []
        case .queue(let ids):
            guard let plan = shown?.plan, plan.canQueue, !ids.isEmpty, ids == plan.ids else {
                throw APIError.decodeError("Check the current draft and costs first.")
            }
            body["action"] = "queue"
            body["confirmed"] = true
            body["card_ids"] = ids
        }
        return try await sendJSON(path: "/api/grading-center", method: "POST", bodyDict: body, timeout: 90)
    }

    public func pauseReview(loadID: String, version: String, group: String = "", cardID: String = "") async throws {
        var body = ["library_key": try checkedLibrary(), "action": "pause", "load_id": loadID, "version": version]
        if !group.isEmpty { body["group"] = group }
        if !cardID.isEmpty { body["card_id"] = cardID }
        let _: OrganizationResult = try await sendJSON(path: "/api/inbox", method: "POST", bodyDict: body)
    }

    public func toggleLater(_ item: ReviewItem) async throws -> OrganizationResult {
        try await sendJSON(path: "/api/inbox", method: "POST",
            bodyDict: ["library_key": try checkedLibrary(), "action": item.later ? "resume" : "later",
                       "card_id": item.id, "version": item.version])
    }

    private func requirePositionChecks() async throws {
        guard let info = try? await captureServer().info, info.ok, info.app == "card-grading",
              info.rescanPositionsV1, let key = libraryKey, !key.isEmpty, info.libraryKey == key else {
            throw APIError.httpError(412, "Update the library server and reconnect before changing rescan links. You can still keep separate copies.")
        }
        try Task.checkCancellation()
    }

    func reopenPositions(_ decision: PositionDecision, in store: AppStore) async throws -> PositionResult {
        try await requirePositionChecks()
        try await store.checkPositions(decision, using: self)
        let plan = decision.plan
        let result: PositionResult = try await sendJSON(
            path: "/api/rescans/reopen", method: "POST",
            bodyDict: ["card_ids": plan.members, "library_key": try checkedLibrary(),
                       "_versions": try versions(decision.cards),
                       "position_review": ["members": plan.members, "counted": plan.counted,
                                           "unassigned": plan.unassigned]],
            timeout: 90, rejectRedirects: true)
        guard result.counted == plan.counted, result.unassigned == plan.unassigned,
              !result.activityID.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
            throw APIError.httpError(409, "The response did not match this group. Check the refreshed library and Activity.")
        }
        return result
    }

    private func checkLink(_ approval: CopyReview.Approval?, scan: Card, earlier: Card?) async throws {
        if earlier == nil && approval == nil { return }
        guard let pair = approval?.review, pair.clientID == instanceID, pair.scan == scan,
              pair.earlier == earlier, pair.linkIssue == nil else {
            throw APIError.httpError(409, "Compare both sides of both cards and confirm the exact physical copy.")
        }
        // Earlier servers could join two different feeder positions, even after an explicit comparison.
        try await requirePositionChecks()
        try await pair.recheck(using: self)
    }

    public func compareDuplicate(_ card: Card, with earlier: Card, sameCopy: Bool,
                                 approval: CopyReview.Approval? = nil) async throws -> ChangedResponse {
        try await checkLink(approval, scan: card, earlier: sameCopy ? earlier : nil)
        guard CardLogic.isUndecidedDuplicate(card), !earlier.hasPositionConflict,
              card.sameAs == earlier.id, card.id != earlier.id else {
            throw APIError.httpError(409, "Check the current comparison before saving.")
        }
        return try await sendJSON(path: "/api/duplicates/confirm", method: "POST",
            bodyDict: ["library_key": try checkedLibrary(), "card_ids": [card.id],
                       "_versions": try versions([card]), "comparison": try versions([earlier]),
                       "duplicate": sameCopy ? "rescan" : "copy"], timeout: 90, rejectRedirects: sameCopy)
    }

    public func moveCards(_ cards: [Card], to destination: StorageDestination?) async throws -> ChangedResponse {
        guard !cards.isEmpty else { throw APIError.httpError(400, "Choose at least one card.") }
        var payload: [String: Any] = ["library_key": try checkedLibrary(), "card_ids": cards.map(\.id),
                                      "_versions": try versions(cards)]
        if let destination {
            if let issue = destination.issue(count: cards.count) { throw APIError.httpError(400, issue) }
            payload["location"] = destination.fields
        } else {
            payload["reset"] = true
        }
        return try await sendJSON(path: "/api/storage/move", method: "POST", bodyDict: payload)
    }

    public func changePull(_ action: PullAction, card: Card, entry: PullEntry?) async throws -> OrganizationResult {
        guard entry?.id == card.id || (entry == nil && action == .add) else {
            throw APIError.httpError(409, "Check the current pull list before saving.")
        }
        return try await sendJSON(path: "/api/storage/pull", method: "POST",
            bodyDict: ["library_key": try checkedLibrary(), "card_id": card.id, "_versions": try versions([card]),
                       "action": action.rawValue, "version": entry?.version ?? "", "kinds": entry?.kinds ?? []])
    }

    public func changeCleanup(_ action: CleanupAction, version: String) async throws -> CleanupPass {
        struct Reply: Decodable { let cleanup: CleanupPass }
        let reply: Reply = try await sendJSON(path: "/api/cleanup", method: "POST",
                                               bodyDict: ["action": action.rawValue, "version": version])
        return reply.cleanup
    }

    public struct ScanComparison: Decodable, Sendable {
        public let halfTurn: Set<String>
        public let printConflict: Set<String>?
        public let unaligned: Set<String>?

        // Both measurements are optional as a unit. A bad hint must not obscure a real alignment warning.
        private struct Reading: Decodable, Sendable {
            let offset: Double
            let range: [Double]
            enum CodingKeys: String, CodingKey { case offset = "offset_mm", range = "range_mm" }

            var display: PrintPlacement.Shift? {
                guard range.count == 2, range[0] <= offset, offset <= range[1],
                      let value = Int(exactly: (offset * 10).rounded()),
                      let low = Int(exactly: (range[0] * 10).rounded()),
                      let high = Int(exactly: (range[1] * 10).rounded()) else { return nil }
                func signed(_ n: Int) -> String {
                    let sign = n < 0 ? "−" : n > 0 ? "+" : ""
                    return "\(sign)\(n.magnitude / 10).\(n.magnitude % 10)"
                }
                let direction = value < 0 ? " left" : value > 0 ? " right" : ""
                return .init(estimate: "≈ \(signed(value)) mm\(direction)",
                             range: low == high ? nil : "\(signed(low)) to \(signed(high)) mm")
            }
        }

        private let readings: [String: Reading]?
        private let versions: [String: String]?
        private let sources: CornerSources?
        enum CodingKeys: String, CodingKey {
            case halfTurn = "half_turn", printConflict = "print_conflict", unaligned
            case readings = "lateral_print", versions = "lateral_versions"
            case sources = "corner_sources"
        }

        public init(from decoder: Decoder) throws {
            let c = try decoder.container(keyedBy: CodingKeys.self)
            let turns = try c.decode([String].self, forKey: .halfTurn)
            halfTurn = Set(turns)
            printConflict = try c.decodeIfPresent(Set<String>.self, forKey: .printConflict)
            unaligned = try c.decodeIfPresent(Set<String>.self, forKey: .unaligned)
            guard turns.count == halfTurn.count, halfTurn.isSubset(of: ["front", "back"]),
                  !c.contains(.printConflict) || printConflict?.isEmpty == true,
                  !c.contains(.unaligned) || unaligned?.isEmpty == true else {
                readings = nil
                versions = nil
                sources = nil
                return
            }
            readings = try? c.decode([String: Reading].self, forKey: .readings)
            versions = try? c.decode([String: String].self, forKey: .versions)
            sources = try? c.decode(CornerSources.self, forKey: .sources)
        }

        public struct PrintPlacement: Equatable, Sendable {
            public struct Shift: Equatable, Sendable {
                public let estimate: String
                public let range: String?
            }

            public let target, scan: String
            public let front, back: Shift
        }

        /// The server signs each face in the displayed target's orientation. Never reuse it for a reversed pair.
        public func printPlacement(for checked: CopyReview, current: CopyReview?,
                                   turnedFaces: Set<String>) -> PrintPlacement? {
            let a = checked.earlier, b = checked.scan
            guard checked == current, turnedFaces == halfTurn, !checked.libraryKey.isEmpty,
                  let versions, versions.count == 2, let readings, readings.count == 2,
                  let target = versions["target"], !target.isEmpty, target == a.editVersion,
                  let scan = versions["scan"], !scan.isEmpty, scan == b.editVersion,
                  !a.id.isEmpty, !b.id.isEmpty, a.id != b.id, !CardLogic.isRescan(a),
                  !b.pendingMatch || checked.candidates.contains(a.id),
                  b.duplicate != "rescan" || b.sameAs == a.id,
                  !a.cardCode.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty, a.cardCode == b.cardCode,
                  let front = readings["front"]?.display, let back = readings["back"]?.display else { return nil }
            for card in [a, b] {
                guard card.status == "ok", !card.hasPositionConflict, !card.isProtected,
                      card.gradeReview?.action != "verify", (card.rescanBlocked ?? "").isEmpty else { return nil }
            }
            let paths = Set([a.frontFile, a.backFile, b.frontFile, b.backFile].map {
                $0.trimmingCharacters(in: .whitespacesAndNewlines)
            })
            guard paths.count == 4, !paths.contains("") else { return nil }
            return PrintPlacement(target: a.id, scan: b.id, front: front, back: back)
        }

        public func pairCorners(for checked: CopyReview, current: CopyReview?, turnedFaces: Set<String>,
                                manuallyTurned: Set<String>) -> PairCorners? {
            guard manuallyTurned.isEmpty, checked.canCompareCorners,
                  printPlacement(for: checked, current: current, turnedFaces: turnedFaces) != nil else { return nil }
            return sources?.aligned(halfTurn: halfTurn)
        }

        public var warning: String? {
            let order = ["front", "back"]
            let conflicts = order.filter { printConflict?.contains($0) == true }
            let unmatched = order.filter { unaligned?.contains($0) == true }
            guard !conflicts.isEmpty || !unmatched.isEmpty else { return nil }
            let what = conflicts.isEmpty ? "The artwork does not align on the " + unmatched.joined(separator: " and ")
                : "Printed details disagree on the " + conflicts.joined(separator: " and ")
            return what + ". Check the card number and image order. Keep different copies separate."
        }
    }

    public func compareScans(scan: String, original: String) async throws -> ScanComparison {
        try await sendJSON(path: "/api/rescans/alignment", query: [
            URLQueryItem(name: "card_id", value: scan), URLQueryItem(name: "target_id", value: original)
        ])
    }

    /// Only ask for per-pass measurements on an explicit comparison of a confirmed rescan.
    public func compareLinkedCorners(_ pair: CopyReview) async throws -> ScanComparison {
        guard pair.clientID == instanceID, pair.canCompareCorners else {
            throw APIError.decodeError("Refresh the linked scans before comparing corners.")
        }
        return try await sendJSON(path: "/api/rescans/alignment", query: [
            URLQueryItem(name: "card_id", value: pair.scan.id), URLQueryItem(name: "target_id", value: pair.earlier.id),
            URLQueryItem(name: "corner_sources", value: "1")
        ], rejectRedirects: true)
    }

    public func comparisonHalfTurns(scan: String, original: String) async throws -> Set<String> {
        try await compareScans(scan: scan, original: original).halfTurn
    }

    public func identityDetail(_ cardID: String, query: String = "") async throws -> IdentityDetail {
        try await sendJSON(path: "/api/identities", query: [
            URLQueryItem(name: "card_id", value: cardID), URLQueryItem(name: "q", value: query)
        ])
    }

    public func decideIdentity(_ item: IdentityItem, decision: IdentityDecision,
                               checkedPair: Bool = false) async throws -> IdentityResult {
        var payload: [String: Any] = ["card_id": item.cardID, "version": item.version]
        switch decision {
        case .later: payload["action"] = "later"
        case .resume: payload["action"] = "resume"
        case .confirm(let fields):
            payload["action"] = "confirm"
            payload["fields"] = fields.payload
            if item.checkPair == true && checkedPair { payload["checked_pair"] = true }
        case .stage(let reading):
            payload["action"] = "stage"
            payload.merge(try Self.stagedReading(reading)) { _, new in new }
        }
        return try await sendJSON(path: "/api/identities/decide", method: "POST", bodyDict: payload, timeout: 90)
    }

    #if os(macOS)
    /// Both image files were supplied. Use the same pair checks and wire fields as a staged Apple read.
    public static func localPairReading(_ reading: DeviceCardReading, identicalFaces: Bool) throws
        -> (decision: String, payload: [String: Any]?) {
        let decision: String
        // A repeated numbered back can satisfy both OCR checks without independent front evidence.
        if reading.disputesPair || (identicalFaces && reading.hasReviewEvidence) {
            // This must precede the identity check. A disputed read can deliberately withhold a name.
            decision = "dispute"
        } else if !reading.hasReviewEvidence {
            return ("unreadable", nil)
        } else if reading.confidence == .sure, reading.isIdentifiable, !reading.conflictingFields,
                  let proof = reading.evidence, proof.sure, !proof.twin,
                  proof.warning.isEmpty, reading.identifyNote.isEmpty,
                  !GuideMatcher.words(reading.player).isEmpty,
                  GuideMatcher.words(proof.front) == GuideMatcher.words(reading.player),
                  proof.back.isEmpty || GuideMatcher.words(proof.back) == GuideMatcher.words(reading.player),
                  !GuideSet.numberKey(reading.cardNumber).isEmpty,
                  GuideSet.numberKey(proof.number) == GuideSet.numberKey(reading.cardNumber) {
            decision = "identify"
        } else {
            decision = "review"
        }
        return (decision, try stagedReading(reading))
    }
    #endif

    private static func stagedReading(_ reading: DeviceCardReading) throws -> [String: Any] {
        var values: [String: Any] = [
            "year": reading.year, "brand": reading.brand, "card_number": reading.cardNumber,
            "player": reading.player, "team": reading.team, "player_position": reading.playerPosition,
            "identify_note": reading.identifyNote, "read_by": reading.readBy
        ]
        if let evidence = reading.evidence {
            values["evidence"] = try JSONSerialization.jsonObject(with: JSONEncoder().encode(evidence))
        }
        let candidates = reading.suggestions.prefix(5).map { candidate in
            IdentityFields(year: candidate.year, brand: candidate.brand, number: candidate.card.number,
                           player: candidate.card.names.first ?? candidate.card.player).payload
        }
        return ["reading": values, "front_rotation": reading.frontRotationCW,
                "back_rotation": reading.backRotationCW, "suggestions": candidates]
    }

    public func readMissingIdentities(batch: String = "", cardID: String? = nil) async throws -> JobStatus {
        var payload = ["batch": batch]
        payload["card_id"] = cardID
        return try await sendJSON(path: "/api/identities/read", method: "POST", bodyDict: payload)
    }

    private struct MacReadReceipt: Decodable {
        let job: JobStatus

        init(from decoder: Decoder) throws {
            let c = try decoder.container(keyedBy: JobStatus.CodingKeys.self)
            job = try JobStatus(from: decoder)
            guard try captureSucceeded(decoder), try c.decode(Int.self, forKey: .number) > 0,
                  try c.decode([String].self, forKey: .log) == job.log,
                  job.kind == "identities", job.lane == "work", !job.automatic,
                  job.isRunning || job.isDone || job.isFailed else {
                throw APIError.decodeError("Check the Mac read in Jobs.")
            }
            if let id = job.requestID {
                guard id.hasPrefix("mac:"), id.utf8.count == 36,
                      id.utf8.dropFirst(4).allSatisfy({ (48...57).contains($0) || (97...102).contains($0) }) else {
                    throw APIError.decodeError("Invalid Mac read receipt. Check Jobs.")
                }
            }
        }
    }

    func readOnMac(_ plan: MacIdentityRead) async throws -> JobStatus {
        let directed = plan.rescan != nil
        guard plan.clientID == instanceID, (1...500).contains(plan.targets.count) else {
            throw APIError.httpError(409, directed
                ? "Refresh Matches and check the selected rescan."
                : "Reload Identification and check the selected cards.")
        }
        if directed && (!plan.single || plan.targets.count != 1 || plan.more) {
            throw APIError.httpError(409, "Choose one pending rescan and check the original.")
        }
        _ = try checkedLibrary()
        let targets = plan.targets.map { ["card_id": $0.cardID, "version": $0.version] }
        try Task.checkCancellation()
        let reply: MacReadReceipt = try await sendJSON(
            path: directed ? "/api/rescans/local/v1" : "/api/identities/local/v1", method: "POST",
            bodyDict: ["batch": plan.batch, "targets": targets], timeout: 30, rejectRedirects: true
        )
        if directed && reply.job.requestID == nil {
            throw APIError.decodeError("Check the rescan read in Jobs.")
        }
        return reply.job
    }

    private func captureServer() async throws -> CaptureServer {
        try await execute(makeRequest(path: "/api/ping", timeout: 5), delegate: FeederRedirectPolicy())
    }

    private func verifiedFileKey(_ info: PingInfo) throws -> String {
        guard info.ok, info.app == "card-grading", let key = info.libraryKey,
              !key.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty,
              library == nil || library == info.library,
              libraryKey == nil || libraryKey == key else {
            throw APIError.httpError(412, "Reconnect to the original library and refresh before continuing.")
        }
        return key
    }

    /// Older servers ignore unknown fields. Verify support before sending a protected image or a prepared rescan.
    @discardableResult
    private func checkTarget(_ target: RescanTarget?, batch: String, secondLook: Bool,
                             destination: CaptureDestination? = nil, protectedCards: Bool = false,
                             checkedServer: PingInfo? = nil) async throws -> String? {
        guard target != nil || destination != nil || protectedCards else { return nil }
        let info: PingInfo
        if let checkedServer { info = checkedServer }
        else { info = try await captureServer().info }
        if protectedCards && !(info.protectedCards && info.protectedRoutesV1) {
            throw APIError.httpError(412, "Update CardAtlas on the library computer and refresh before importing protected cards.")
        }
        if protectedCards && secondLook {
            throw APIError.httpError(412, "Import protected cards separately from second looks.")
        }
        if let destination {
            let mismatch = APIError.httpError(412, "Reconnect to the library where you took these photos.")
            guard destination.origin == CaptureDestination.endpoint(baseURL.absoluteString),
                  info.library == destination.library else { throw mismatch }
            if let expected = destination.key {
                // A server predating the ping field may still expose the source in Home.
                let actual: String?
                if let key = info.libraryKey { actual = key }
                else { actual = try await fetchState().home?.source.key }
                guard actual == expected else { throw mismatch }
            }
        }
        guard let target else { return protectedCards ? try verifiedFileKey(info) : nil }
        guard secondLook, target.batch == batch else {
            throw APIError.httpError(412, "Keep Second look on and choose the original box.")
        }
        guard info.targetedRescans else {
            throw APIError.httpError(412, "Update the library server before sending a prepared rescan.")
        }
        if target.step != nil && !info.guidedRescans {
            throw APIError.httpError(412, "Reconnect to the updated library before sending this session scan.")
        }
        guard target.library.isEmpty || info.library == target.library else {
            throw APIError.httpError(412, "Reconnect to the library where you selected this card.")
        }
        return nil
    }

    // MARK: - Jobs

    /// Only the affirmative action in a feeder confirmation supplies a request ID. Missing
    /// confirmation fails locally, including on servers that predate the safety check.
    public func startScan(
        profile: FeederProfile,
        batch: String,
        resolution: Int,
        device: String?,
        fullArea: Bool,
        flip: Bool,
        singleSided: Bool,
        secondLook: Bool,
        target: RescanTarget? = nil,
        requestID: UUID? = nil,
        pilotCards: Int? = nil,
        scannerKey: String? = nil,
        requireReceipts: Bool = false,
        lastScan: JobStatus? = nil,
        feederRevision: String? = nil,
        rescanRevision: String? = nil,
        closerIDs: [String] = [],
        validatePass: (@MainActor @Sendable () throws -> Void)? = nil
    ) async throws -> JobStatus {
        guard let requestID else {
            throw APIError.httpError(412, "Confirm the loose paper cards loaded for this pass first.")
        }
        // An absent or stray pilot count must never select a different physical endpoint.
        let pilot = profile == .ff680w
        guard pilot == (pilotCards != nil), let device, !device.isEmpty,
              device == device.trimmingCharacters(in: .whitespacesAndNewlines),
              device.rangeOfCharacter(from: .controlCharacters) == nil else {
            throw APIError.httpError(412, "Check the confirmed feeder profile and scanner.")
        }
        if target != nil && (!secondLook || singleSided) {
            throw APIError.httpError(412, "A prepared feeder rescan requires both sides of one card.")
        }
        guard secondLook == (rescanRevision != nil),
              rescanRevision?.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty != true,
              closerIDs.isEmpty || (secondLook && target == nil && !singleSided &&
                !closerIDs.contains("") && Set(closerIDs).count == closerIDs.count) else {
            throw APIError.httpError(412, "Refresh the library and review the current rescan list before scanning.")
        }
        if let pilotCards {
            guard (!secondLook || pilotCards == 1),
                  FeederProfile.pilotCounts.contains(pilotCards),
                  FeederProfile.acceptsPilotDevice(device),
                  CardLogic.boxNameError(batch) == nil else {
                throw APIError.httpError(412, "Choose a box, an Epson device and a supported pilot count.")
            }
        }
        let info = try await checkFeeder(pilot: pilot, scannerKey: scannerKey)
        guard !secondLook || info.reviewedRescans else {
            throw APIError.httpError(412, "Update CardAtlas on the library computer before a feeder rescan.")
        }
        try await checkTarget(target, batch: batch, secondLook: secondLook, checkedServer: info)
        // A different device may have finished a pass since the last automatic poll.
        // Never downgrade a verified scanner or retry the POST to resolve uncertainty.
        if requireReceipts || info.feederReceipts {
            guard info.feederReceipts, let current = try? await feederJobs(scannerKey: info.libraryKey).jobs,
                  current.scan == lastScan, current.scan?.isRunning != true,
                  current.feederRevision == feederRevision,
                  feederRevision?.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty == false,
                  lastScan?.isFeederJob != true || lastScan?.requestID?.isEmpty == false,
                  !secondLook || current.revision == rescanRevision else {
                throw APIError.httpError(412, "Refresh the library and check the last scanner job. No pass was sent.")
            }
        }
        var payload: [String: Any] = [
            "batch": batch,
            "device": device,
            "loose_confirmed": true,
            "request_id": requestID.uuidString.lowercased(),
            "resolution": pilot ? 600 : resolution,
            "full_area": !pilot && fullArea,
            "check_before_add": true,
            "flip": flip,
            "single_sided": !pilot && singleSided,
            "second_look": secondLook,
        ]
        if let feederRevision { payload["feeder_revision"] = feederRevision }
        if let pilotCards { payload["pilot_cards"] = pilotCards }
        if !closerIDs.isEmpty { payload["closer_ids"] = closerIDs }
        payload["rescan_revision"] = rescanRevision
        payload["rescan_target"] = target?.cardID
        payload["rescan_stamp"] = target?.stamp
        payload["rescan_code"] = target?.code
        payload["rescan_step"] = target?.step
        // A server rollback after the last GET must leave this route unhandled.
        // Never fall back to an unversioned device endpoint on a failed POST.
        var request = try makeRequest(path: pilot ? "/api/scan/ff680w/v1" : "/api/scan/v1", method: "POST",
                                      body: JSONSerialization.data(withJSONObject: payload))
        request.setValue(info.libraryKey, forHTTPHeaderField: "X-Card-Library")
        try Task.checkCancellation()
        try await validatePass?()
        // Once sent, even a missing or unreadable response may mean that cards moved. Never
        // retry the POST or display server advice to repeat it. Poll only for evidence.
        do {
            try Task.checkCancellation()
            let receipt: FeederReceipt = try await execute(request, delegate: FeederRedirectPolicy())
            if info.feederReceipts || receipt.job.requestID != nil {
                guard receipt.job.requestID == requestID.uuidString.lowercased() else {
                    throw APIError.feederStatusUnknown(nil)
                }
            }
            return receipt.job
        } catch APIError.httpError(let code, _) {
            throw APIError.feederStatusUnknown(code)
        } catch {
            throw APIError.feederStatusUnknown(nil)
        }
    }

    public func startImportFolder(
        batch: String,
        folder: String,
        singleSided: Bool,
        secondLook: Bool,
        target: RescanTarget? = nil,
        protectedCards: Bool = false,
        destination: CaptureDestination? = nil,
        validate: (@MainActor @Sendable () throws -> Void)? = nil
    ) async throws -> JobStatus {
        let key = try await checkTarget(target, batch: batch, secondLook: secondLook,
                                        destination: destination, protectedCards: protectedCards)
        var payload: [String: Any] = ["batch": batch, "folder": folder, "check_before_add": true,
                                      "single_sided": singleSided, "second_look": secondLook]
        payload["rescan_target"] = target?.cardID
        payload["rescan_stamp"] = target?.stamp
        payload["rescan_code"] = target?.code
        payload["rescan_step"] = target?.step
        if protectedCards { payload["protected"] = true }
        try await validate?()
        try Task.checkCancellation()
        var request = try makeRequest(path: protectedCards ? "/api/import/v1" : "/api/import", method: "POST",
                                      body: JSONSerialization.data(withJSONObject: payload))
        if let key { request.setValue(key, forHTTPHeaderField: "X-Card-Library") }
        return try await execute(request, delegate: FeederRedirectPolicy())
    }

    /// Uploads photographed cards. `uploadId` names the upload: the server takes an upload in
    /// once, and answers one that it has already with `.alreadyAdded` and no job. A server from
    /// before it knew such names starts a job every time.
    public func uploadCards(
        batch: String,
        cards: [CardUploadItem],
        singleSided: Bool = false,
        secondLook: Bool = false,
        preserveSides: Bool? = nil,
        protectedCards: Bool = false,
        uploadId: String,
        target: RescanTarget? = nil,
        destination: CaptureDestination? = nil,
        scanPairing: ScanPairing? = nil
    ) async throws -> UploadAnswer {
        struct UploadBody: Encodable {
            let batch: String
            let cards: [CardUploadItem]
            let check_before_add = true
            let single_sided: Bool
            let second_look: Bool
            let preserve_sides: Bool?
            let protected: Bool?
            let scan_pairing: ScanPairing?
            let upload_id: String
            let library_key: String?
            let rescan_target: String?
            let rescan_stamp: String?
            let rescan_code: String?
            let rescan_step: String?
        }
        struct Answer: Decodable {
            let alreadyAdded: Bool
            let receiptID: String?
            var receiptBatch: String?
            var receiptCount: Int?
            let message: String
            let job: JobStatus?

            enum CodingKeys: String, CodingKey {
                case message
                case alreadyAdded = "already_added"
                case receiptID = "upload_id"
                case batch, cards
            }

            init(from decoder: Decoder) throws {
                let c = try decoder.container(keyedBy: CodingKeys.self)
                guard try captureSucceeded(decoder) else {
                    throw APIError.decodeError("The server did not confirm this upload.")
                }
                receiptID = try c.decodeIfPresent(String.self, forKey: .receiptID)
                alreadyAdded = (try? c.decodeIfPresent(Bool.self, forKey: .alreadyAdded)) ?? false
                if alreadyAdded {
                    if c.contains(.batch) { receiptBatch = try c.decode(String.self, forKey: .batch) }
                    if c.contains(.cards) { receiptCount = try c.decode(Int.self, forKey: .cards) }
                }
                message = (try? c.decodeIfPresent(String.self, forKey: .message)) ?? ""
                job = alreadyAdded ? nil : try? JobStatus(from: decoder)
            }
        }
        if scanPairing != nil && cards.count > UploadQueue.mostCards {
            throw APIError.httpError(413, "Split this folder into uploads of up to 40 cards. Keep both sides together.")
        }
        if target != nil && cards.count != 1 {
            throw APIError.httpError(412, "Send just one card for a prepared rescan.")
        }
        if target?.step != nil, singleSided || cards.first?.back?.isEmpty != false {
            throw APIError.httpError(412, "Include both sides of the card for this session.")
        }
        let key = try await checkTarget(target, batch: batch, secondLook: secondLook, destination: destination,
                                        protectedCards: protectedCards)
        let path = scanPairing == nil ? "/api/upload" : "/api/upload/scans"
        let answer: Answer = try await sendEncodable(
            path: protectedCards ? path + "/v1" : path,
            body: UploadBody(
                batch: batch,
                cards: cards,
                single_sided: singleSided,
                second_look: secondLook,
                preserve_sides: preserveSides,
                protected: protectedCards ? true : nil,
                scan_pairing: scanPairing,
                upload_id: uploadId,
                library_key: destination?.key ?? key,
                rescan_target: target?.cardID,
                rescan_stamp: target?.stamp,
                rescan_code: target?.code,
                rescan_step: target?.step
            ),
            timeout: 120, verifiedLibraryKey: key
        )
        if answer.alreadyAdded {
            guard !uploadId.isEmpty, answer.receiptID == uploadId,
                  answer.receiptBatch == nil || answer.receiptBatch == batch.trimmingCharacters(in: .whitespacesAndNewlines),
                  answer.receiptCount == nil || answer.receiptCount == cards.count else {
                throw APIError.decodeError("The server returned a receipt for a different upload.")
            }
            return .alreadyAdded(answer.message.isEmpty ? "already added" : answer.message)
        }
        guard let job = answer.job, job.number > 0 else {
            throw APIError.decodeError("the answer to the upload names no job")
        }
        return .started(job)
    }

    /// The set lists and prices for the phone to keep, as the server sends them (see OfflineGuide.swift).
    /// A server that has no such thing answers 404.
    public func fetchGuideData() async throws -> Data {
        var request = try makeRequest(path: "/api/guide", timeout: 60)
        request.cachePolicy = .reloadIgnoringLocalCacheData
        let data: Data
        let response: URLResponse
        do {
            (data, response) = try await session.data(for: request)
        } catch {
            throw APIError.networkError(error.localizedDescription)
        }
        guard let http = response as? HTTPURLResponse else {
            throw APIError.networkError("Unexpected response from server")
        }
        guard (200 ..< 300).contains(http.statusCode) else {
            let message = (try? JSONDecoder().decode(ErrorEnvelope.self, from: data).error)
                ?? HTTPURLResponse.localizedString(forStatusCode: http.statusCode)
            throw APIError.httpError(http.statusCode, message)
        }
        return data
    }

    /// Old servers delete the original pages by name and ignore the revision. Only a
    /// versioned route remains safe if the server is replaced after this check.
    private func checkSavedScan(name: String, revision: String?, protectedCards: Bool) async throws -> String {
        guard FailedScan.validSelection(name: name, revision: revision) else {
            throw APIError.httpError(412, "Update CardAtlas on the library computer and refresh Saved scans before continuing.")
        }
        let info = try await captureServer().info
        guard info.savedScanRoutesV1 else {
            throw APIError.httpError(412, "Update CardAtlas on the library computer and refresh Saved scans before continuing.")
        }
        guard !protectedCards || (info.protectedCards && info.protectedRetries) else {
            throw APIError.httpError(412, "Update the library server before processing protected saved scans.")
        }
        return try verifiedFileKey(info)
    }

    public func retryFailedScan(name: String, batch: String, protectedCards: Bool = false,
                                revision: String? = nil,
                                validate: (@MainActor @Sendable () throws -> Void)? = nil) async throws -> JobStatus {
        var payload: [String: Any] = ["name": name, "batch": batch, "check_before_add": true]
        if let revision { payload["revision"] = revision }
        let key = try await checkSavedScan(name: name, revision: revision, protectedCards: protectedCards)
        if protectedCards { payload["protected"] = true }
        var request = try makeRequest(path: "/api/failed_scans/retry/v1", method: "POST",
                                      body: JSONSerialization.data(withJSONObject: payload))
        request.setValue(key, forHTTPHeaderField: "X-Card-Library")
        try await validate?()
        try Task.checkCancellation()
        return try await execute(request, delegate: FeederRedirectPolicy())
    }

    func inspectSavedPilot(_ scan: FailedScan) async throws -> SavedPilotInspection {
        guard scan.canCheckPositions, let loadID = scan.reviewLoadID else {
            throw APIError.httpError(412, "This saved load has no pilot check available.")
        }
        try Task.checkCancellation()
        let report: SavedPilotInspection = try await sendEncodable(
            path: "/api/failed_scans/inspect", body: ["name": scan.name, "load_id": loadID], timeout: 60
        )
        guard report.matches(scan) else {
            throw APIError.decodeError("The position check does not match this saved load.")
        }
        return report
    }

    func compareSavedPilot(_ report: SavedPilotInspection) async throws -> SavedPilotComparison {
        guard libraryKey?.isEmpty == false, report.comparisonStatuses != nil else {
            throw APIError.httpError(412, "Check the saved load in its original library.")
        }
        try Task.checkCancellation()
        let result: SavedPilotComparison = try await sendEncodable(
            path: "/api/failed_scans/compare", body: ["name": report.name, "load_id": report.loadID], timeout: 60
        )
        guard result.matches(report) else { throw APIError.decodeError("The saved pages changed.") }
        return result
    }

    private struct RecoveryReceipt: Decodable {
        let job: JobStatus

        init(from decoder: Decoder) throws {
            let c = try decoder.container(keyedBy: JobStatus.CodingKeys.self)
            job = try JobStatus(from: decoder)
            guard try captureSucceeded(decoder), try c.decode(Int.self, forKey: .number) > 0,
                  job.lane == "scan", job.kind == "import", !job.automatic,
                  !c.contains(.uploadId), !c.contains(.requestID),
                  job.isRunning || job.isDone || job.isFailed else {
                throw APIError.decodeError("Check the import in Jobs and Saved scans.")
            }
        }
    }

    @MainActor func recoverSavedPilot(_ comparison: SavedPilotComparison) async throws -> JobStatus {
        guard libraryKey?.isEmpty == false else { throw APIError.httpError(412, "Check the library.") }
        let request = try makeRequest(path: "/api/failed_scans/recover", method: "POST",
                                      body: comparison.recoveryBody(), timeout: 60)
        try Task.checkCancellation()
        let reply: RecoveryReceipt = try await execute(request, delegate: FeederRedirectPolicy())
        guard reply.job.recoveryID == comparison.loadID else {
            throw APIError.decodeError("Check the reviewed load in Jobs and Saved scans.")
        }
        return reply.job
    }

    func restoreSetAsideScan(_ scan: SetAsideScan) async throws {
        guard scan.canRestore, let id = scan.id, let revision = scan.revision else {
            throw APIError.httpError(412, "Check the saved pages and receipt in Originals.")
        }
        try Task.checkCancellation()
        let reply: RestoredScan = try await sendEncodable(path: "/api/failed_scans/restore",
                                                         body: ["id": id, "revision": revision])
        guard reply.name.utf8.elementsEqual(scan.name.utf8) else {
            throw APIError.decodeError("The server did not confirm this load. Check Saved scans.")
        }
    }

    public func deleteFailedScan(name: String, revision: String? = nil,
                                 validate: (@MainActor @Sendable () throws -> Void)? = nil) async throws -> DeletedResponse {
        let key = try await checkSavedScan(name: name, revision: revision, protectedCards: false)
        var payload = ["name": name]
        payload["revision"] = revision
        try await validate?()
        try Task.checkCancellation()
        let reply: DeletedResponse = try await sendEncodable(path: "/api/failed_scans/delete/v1", body: payload,
                                                             verifiedLibraryKey: key)
        guard reply.deleted.utf8.elementsEqual(name.utf8) else {
            throw APIError.decodeError("The server did not confirm this load. Check Saved scans.")
        }
        return reply
    }

    // Which card reader is asked is the server's setting (reader_url, reader_model): no request names one.

    public func startProcess(redo: Bool, batch: String) async throws -> JobStatus {
        try await sendJSON(
            path: "/api/process",
            method: "POST",
            bodyDict: ["redo": redo, "batch": batch]
        )
    }

    /// Reads, checks and prices the unread cards of every box: the server's answer to an empty body.
    public func startProcessUnread() async throws -> JobStatus {
        try await sendJSON(path: "/api/process", method: "POST")
    }

    public func startIdentify(redo: Bool, batch: String) async throws -> JobStatus {
        try await sendJSON(
            path: "/api/identify",
            method: "POST",
            bodyDict: ["redo": redo, "batch": batch]
        )
    }

    /// Measures condition. Without a box it covers every box; with `redo` it measures cards again.
    public func startAssess(batch: String, redo: Bool) async throws -> JobStatus {
        var payload: [String: Any] = ["redo": redo]
        if !batch.isEmpty {
            payload["batch"] = batch
        }
        return try await sendJSON(path: "/api/assess", method: "POST", bodyDict: payload)
    }

    /// Has the AI grader grade the cards that it has not graded: of one box, or of every box
    /// without one. With `redo` it grades every card again.
    public func startAIGrade(batch: String, redo: Bool) async throws -> JobStatus {
        var payload: [String: Any] = ["redo": redo]
        if !batch.isEmpty {
            payload["batch"] = batch
        }
        return try await sendJSON(path: "/api/ai_grade", method: "POST", bodyDict: payload)
    }

    public func startPrices(redo: Bool, batch: String = "") async throws -> JobStatus {
        try await sendJSON(path: batch.isEmpty ? "/api/prices" : "/api/prices/box", method: "POST",
                           bodyDict: ["redo": redo, "batch": batch])
    }

    public func startImportPricesCSV(source: String, year: String, brand: String, sport: String) async throws -> JobStatus {
        try await sendJSON(
            path: "/api/prices/import",
            method: "POST",
            bodyDict: ["source": source, "year": year, "brand": brand, "sport": sport]
        )
    }

    public func startFetchPricesAPI(token: String, onlyMissing: Bool, batch: String) async throws -> JobStatus {
        try await sendJSON(
            path: "/api/prices/api",
            method: "POST",
            bodyDict: ["token": token, "only_missing": onlyMissing, "redo": false, "batch": batch]
        )
    }

    public func startBackup(folder: String) async throws -> JobStatus {
        try await sendJSON(path: "/api/backup", method: "POST", bodyDict: ["folder": folder])
    }

    /// Stops the job that is running in a lane. A server from before the lanes has one job, and stops that.
    public func cancelJob(lane: JobLane, displayed: JobStatus? = nil) async throws -> JobStatus {
        var fields: [String: Any] = ["lane": lane.rawValue]
        if let displayed {
            fields["number"] = displayed.number
            fields["request_id"] = displayed.requestID
        }
        return try await sendJSON(path: "/api/cancel", method: "POST", bodyDict: fields,
                                  rejectRedirects: displayed?.kind == "identities")
    }
}

// MARK: - Library history, scan repair and capture checks

extension APIClient {
    public func changes(cardID: String? = nil, deleted: Bool = false, before: Int? = nil) async throws -> ChangePage {
        var query = [URLQueryItem]()
        if let cardID { query.append(.init(name: "card_id", value: cardID)) }
        if deleted { query.append(.init(name: "deleted", value: "1")) }
        if let before { query.append(.init(name: "before", value: String(before))) }
        return try await sendJSON(path: "/api/activity", query: query)
    }

    public func changeDetail(_ id: String) async throws -> ChangeDetail {
        try await sendJSON(path: "/api/activity", query: [.init(name: "id", value: id)])
    }

    public func undoChange(_ id: String) async throws -> UndoResult {
        try await sendJSON(path: "/api/activity/undo", method: "POST", bodyDict: ["id": id], timeout: 120)
    }

    public func repairDetail(_ cardID: String, around: String? = nil) async throws -> RepairDetail {
        var query = [URLQueryItem(name: "card_id", value: cardID)]
        if let around { query.append(.init(name: "around", value: around)) }
        return try await sendJSON(path: "/api/repairs", query: query)
    }

    private func repairPayload(_ change: RepairRequest) throws -> [String: Any] {
        var payload: [String: Any] = ["card_id": change.card.id, "version": change.card.version,
                                      "side": change.side.rawValue]
        switch change.source {
        case .exchange(let other):
            payload["other_id"] = other.id
            payload["other_version"] = other.version
        case .replacement(let data):
            payload["photo"] = data.base64EncodedString()
        case .suggested(let plan, let photo):
            let targets = Set(change.scans.map(\.id))
            guard change.side == .back, !plan.key.isEmpty, targets.contains(change.card.id),
                  targets.count == plan.moves.count, plan.missingID.isEmpty == (photo == nil),
                  plan.moves.allSatisfy({ $0.sourceID.isEmpty ? $0.id == plan.missingID : targets.contains($0.sourceID) })
            else { throw APIError.decodeError("Reload the suggested repair and check every back.") }
            payload["library_key"] = try checkedLibrary()
            payload["plan"] = plan.key
            if let photo { payload["photo"] = photo.base64EncodedString() }
        }
        return payload
    }

    public func previewRepair(_ change: RepairRequest) async throws -> RepairPreview {
        try await sendJSON(path: "/api/repairs/preview", method: "POST", bodyDict: repairPayload(change), timeout: 60)
    }

    public func dismissQualityReminder(_ card: RepairScan) async throws -> RepairResult {
        try await sendJSON(path: "/api/repairs/dismiss", method: "POST",
                           bodyDict: ["card_id": card.id, "version": card.version])
    }

    public func applyRepair(_ change: RepairRequest, preview: RepairPreview, verified: Bool,
                            readings: [String: DeviceCardReading] = [:], checkedIDs: Set<String> = []) async throws -> RepairResult {
        guard verified, preview.checks.map(\.id) == change.scans.map(\.id) else {
            throw APIError.decodeError("Check the preview against the physical cards before saving.")
        }
        var payload = try repairPayload(change)
        if change.suggestion != nil {
            let ids = change.scans.map(\.id)
            guard Set(ids) == checkedIDs else { throw APIError.decodeError("Check every physical card first.") }
            payload["checked_ids"] = ids
        }
        payload["preview"] = preview.preview
        payload["verified"] = verified
        payload["readings"] = try readings.mapValues(Self.stagedReading)
        return try await sendJSON(path: "/api/repairs/apply", method: "POST", bodyDict: payload, timeout: 180)
    }

    public func checkPhotos(_ cards: [CapturedCard], secondLook: Bool = false,
                            target: RescanTarget? = nil) async throws -> CaptureReport {
        struct Check: Encodable {
            let cards: [CardUploadItem]
            let scan_pairing: ScanPairing?
            let second_look: Bool
            let rescan_target: String?
        }
        let body = Check(cards: cards.map(CardUploadItem.init), scan_pairing: cards.first?.scanPairing,
                         second_look: secondLook, rescan_target: target?.cardID)
        return try await sendEncodable(path: "/api/capture/check", body: body, timeout: 60)
    }

    public func decideLoad(_ review: LoadReview, keep: Bool) async throws {
        struct Answer: Decodable { let accepted: Bool }
        let result: Answer = try await sendJSON(path: "/api/capture/decision", method: "POST",
                                                bodyDict: ["token": review.token, "action": keep ? "keep" : "stop"])
        if !result.accepted { throw APIError.decodeError("The load changed. Check the current scans.") }
    }
}

extension APIClient: UploadTransport {
    public func upload(_ capture: QueuedCapture, items: [CardUploadItem]) async throws -> UploadAnswer {
        guard let destination = capture.destination else {
            throw APIError.httpError(412, "Choose a destination for this capture before uploading.")
        }
        return try await uploadCards(
            batch: capture.batch,
            cards: items,
            singleSided: capture.singleSided,
            secondLook: capture.secondLook,
            preserveSides: capture.preserveSides,
            protectedCards: capture.protectedCards == true,
            uploadId: capture.id,
            target: capture.rescanTarget,
            destination: destination,
            scanPairing: capture.scanPairing
        )
    }

    /// The job of the scan lane: an upload comes in there, and waits only for what else does.
    /// The cards of the last stack being read in the other lane do not hold it up.
    public func currentJob() async throws -> JobStatus? {
        if let lanes = try await fetchJobs() {
            return lanes.jobs.scan
        }
        // a server from before the lanes: its one job holds up everything
        return try await fetchJob()
    }
}

extension APIClient {
    public func gradingHistory(_ cardID: String) async throws -> GradingHistory {
        let response: GradingHistory = try await sendJSON(path: "/api/grading", query: [.init(name: "card_id", value: cardID)])
        guard response.cardID == cardID else { throw APIError.decodeError("PSA history belongs to a different card.") }
        return response
    }

    public func recordGrading(_ history: GradingHistory, action: GradingAction) async throws -> GradingHistory {
        guard history.permits(action) else {
            throw APIError.httpError(409, "Check the original submission and reload PSA history before saving.")
        }
        var body: [String: Any] = ["card_id": history.cardID, "version": history.version]
        switch action {
        case .submit(let day, let reference):
            body["action"] = "submit"
            body["submitted"] = day
            body["reference"] = reference
        case .returned(let day, let certificate, let grade, let evidence, let confirmed):
            body["action"] = "return"
            body["submission_id"] = history.latest?.id
            body["verified_date"] = day
            body["certificate"] = certificate
            body["grade"] = grade
            body["evidence"] = evidence
            body["confirmed"] = confirmed
        case .void(let confirmed):
            body["action"] = "void"
            body["submission_id"] = history.latest?.id
            body["confirmed"] = confirmed
        }
        return try await sendJSON(path: "/api/grading", method: "POST", bodyDict: body)
    }
}

/// Private library records. The original estimate remains frozen when later models reassess the scan.
public struct GradingHistory: Decodable, Sendable {
    public struct Capture: Decodable, Sendable {
        public let cardID, captureID: String
        enum CodingKeys: String, CodingKey { case cardID = "card_id", captureID = "capture_id" }
    }

    public struct Record: Decodable, Identifiable, Sendable {
        public let id, cardID, status, submitted, reference, aiGrade, aiModel: String
        public let grade, certificate, evidence, verifiedDate, difference: String?
        public let player, year, brand, cardNumber: String?
        enum CodingKeys: String, CodingKey {
            case id, status, submitted, reference, grade, certificate, evidence, difference
            case player, year, brand, cardNumber = "card_number"
            case cardID = "card_id", aiGrade = "ai_grade", aiModel = "ai_model", verifiedDate = "verified_date"
        }

        public init(from decoder: Decoder) throws {
            let c = try decoder.container(keyedBy: CodingKeys.self)
            id = try c.decode(String.self, forKey: .id)
            status = try c.decode(String.self, forKey: .status)
            cardID = (try? c.decode(String.self, forKey: .cardID)) ?? ""
            submitted = (try? c.decode(String.self, forKey: .submitted)) ?? ""
            reference = (try? c.decode(String.self, forKey: .reference)) ?? ""
            aiGrade = (try? c.decode(String.self, forKey: .aiGrade)) ?? ""
            aiModel = (try? c.decode(String.self, forKey: .aiModel)) ?? ""
            player = try? c.decode(String.self, forKey: .player)
            year = try? c.decode(String.self, forKey: .year)
            brand = try? c.decode(String.self, forKey: .brand)
            cardNumber = try? c.decode(String.self, forKey: .cardNumber)
            grade = try? c.decode(String.self, forKey: .grade)
            certificate = try? c.decode(String.self, forKey: .certificate)
            evidence = try? c.decode(String.self, forKey: .evidence)
            verifiedDate = try? c.decode(String.self, forKey: .verifiedDate)
            difference = try? c.decode(String.self, forKey: .difference)
        }

        /// A historical result belongs to the submitted snapshot, even on a later scan of the same player.
        public var submittedIdentity: String {
            let number = cardNumber.flatMap { $0.isEmpty ? nil : ($0.hasPrefix("#") ? $0 : "#" + $0) }
            let parts = [player.map(CardLogic.nice), year, brand.map(CardLogic.nice), number].compactMap { $0 }
                .filter { !$0.isEmpty }
            let identity = parts.isEmpty ? "Original identity unavailable" : parts.joined(separator: " · ")
            return identity + " · " + (cardID.isEmpty ? "Original card ID unavailable" : cardID)
        }

        public var historicalTitle: String {
            switch status {
            case "submitted": "At PSA · Original submission"
            case "returned": "Historical PSA return"
            case "voided": "Voided submission"
            default: "Submission history"
            }
        }
    }

    public let cardID, specimenID, captureID, originalCardID, version, today, blocked: String
    public let records: [Record]
    public let captures: [Capture]
    public var latest: Record? { records.first { $0.status != "voided" } }

    public struct Access: Equatable, Sendable {
        public let warning: String
        public let canSubmit, canReturn, canVoid: Bool
    }

    private var ownsLatest: Bool {
        guard let latest, !latest.id.isEmpty, !cardID.isEmpty, latest.cardID == cardID,
              ["submitted", "returned"].contains(latest.status) else { return false }
        return records.filter { $0.id == latest.id }.count == 1
    }

    private var matchingCapture: Bool {
        let members = captures.filter { $0.cardID == cardID || $0.captureID == captureID }
        return members.count == 1 && members[0].cardID == cardID && members[0].captureID == captureID
    }

    private var separateHistory: Bool {
        captures.isEmpty && !blocked.isEmpty && !records.isEmpty && records.allSatisfy { $0.cardID == cardID }
    }

    /// A linked scan with separate history may have a different specimen and no group members.
    /// Keep that history readable only for the requested capture and its own blocked records.
    public func access(for card: Card, ownershipIssue: String? = nil) -> Access? {
        guard !cardID.isEmpty, cardID == card.cardId, !captureID.isEmpty, captureID == card.captureID,
              !specimenID.isEmpty else { return nil }
        let regular = matchingCapture && specimenID == card.specimenID
        guard regular || separateHistory else { return nil }
        let hold = card.positionIssue ?? ownershipIssue ?? card.sharedImageNotice
            ?? (card.gradeReview?.action == "verify"
                ? "Check both faces before recording a PSA submission or return."
                : nil)
        let warning: String
        if !blocked.isEmpty {
            warning = blocked
        } else if let issue = card.gradingIssue {
            warning = issue
        } else if let hold {
            warning = hold
        } else if version.isEmpty || (latest != nil && !ownsLatest) ||
                    (latest?.status ?? "") != (card.gradingStatus ?? "") {
            warning = "The PSA record changed. Reload the collection before editing it."
        } else {
            warning = ""
        }
        let active = latest?.status
        return .init(warning: warning,
                     canSubmit: regular && warning.isEmpty && (active == nil || active == "returned"),
                     canReturn: regular && warning.isEmpty && ownsLatest && active == "submitted",
                     canVoid: ownsLatest && !version.isEmpty && (warning.isEmpty || !blocked.isEmpty || card.hasGradingConflict || hold != nil))
    }

    /// Enforce confirmation and the original owning record even if a stale control is tapped.
    func permits(_ action: GradingAction) -> Bool {
        guard !version.isEmpty, !cardID.isEmpty, !captureID.isEmpty, !specimenID.isEmpty,
              matchingCapture || separateHistory else { return false }
        switch action {
        case .submit:
            return blocked.isEmpty && (latest == nil || (ownsLatest && latest?.status == "returned"))
        case .returned(_, _, _, _, let confirmed):
            return confirmed && blocked.isEmpty && ownsLatest && latest?.status == "submitted"
        case .void(let confirmed):
            return confirmed && ownsLatest
        }
    }

    enum CodingKeys: String, CodingKey {
        case records, captures, version, today, blocked
        case cardID = "card_id", specimenID = "specimen_id", captureID = "capture_id", originalCardID = "original_card_id"
    }
}

extension Card {
    /// SwiftUI uses the same key to discard an open editor and to reject late replies.
    public func gradingHistoryKey(source: String, imageVersion: Int, online: Bool,
                                  ownershipIssue: String? = nil) -> [String] {
        [source, cardId, String(imageVersion), String(online), specimenID ?? "", captureID ?? "",
         activityID ?? "", editVersion ?? "", imageRevision ?? "", scannedAt, frontFile, backFile,
         frontOriginal, backOriginal, year, brand, player, cardNumber, cardCode, dpi,
         gradingStatus ?? "", gradingConflict ?? "", location?.title ?? "", protection, duplicate, sameAs,
         sharedImage == true ? "shared" : "", pageDispute == true ? "page_dispute" : "",
         sharedFaces ?? "", gradeReview?.action ?? "", positionIssue ?? "", ownershipIssue ?? ""]
    }
}

public enum GradingAction: Sendable {
    case submit(day: String, reference: String)
    case returned(day: String, certificate: String, grade: String, evidence: String, confirmed: Bool)
    case void(confirmed: Bool)
}
