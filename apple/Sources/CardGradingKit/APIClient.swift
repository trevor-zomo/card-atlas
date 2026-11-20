import Foundation

public enum APIError: LocalizedError, Sendable {
    case invalidURL(String)
    case httpError(Int, String)
    case networkError(String)
    case decodeError(String)

    public var errorDescription: String? {
        switch self {
        case .invalidURL(let url): "Invalid server URL: \(url)"
        case .httpError(let code, let message): message.isEmpty ? "HTTP \(code)" : message
        case .networkError(let message): message
        case .decodeError(let message): "Could not read server response: \(message)"
        }
    }
}

private struct ErrorEnvelope: Decodable {
    let error: String?
}

private struct JobOrWrapped: Decodable {
    let job: JobStatus

    init(from decoder: Decoder) throws {
        if let wrapped = try? decoder.container(keyedBy: CodingKeys.self),
           let inner = try? wrapped.decode(JobStatus.self, forKey: .job) {
            self.job = inner
            return
        }
        self.job = try JobStatus(from: decoder)
    }

    enum CodingKeys: String, CodingKey { case job }
}

private struct AIConfigOrWrapped: Decodable {
    let config: AIConfigDTO

    init(from decoder: Decoder) throws {
        if let wrapped = try? decoder.container(keyedBy: CodingKeys.self),
           let inner = try? wrapped.decode(AIConfigDTO.self, forKey: .config) {
            self.config = inner
            return
        }
        self.config = try AIConfigDTO(from: decoder)
    }

    enum CodingKeys: String, CodingKey { case config }
}

private struct EmbeddingStatsOrWrapped: Decodable {
    let stats: EmbeddingStatsDTO

    init(from decoder: Decoder) throws {
        if let wrapped = try? decoder.container(keyedBy: CodingKeys.self) {
            if let inner = try? wrapped.decode(EmbeddingStatsDTO.self, forKey: .embeddings) {
                self.stats = inner
                return
            }
            if let inner = try? wrapped.decode(EmbeddingStatsDTO.self, forKey: .stats) {
                self.stats = inner
                return
            }
        }
        self.stats = try EmbeddingStatsDTO(from: decoder)
    }

    enum CodingKeys: String, CodingKey { case embeddings, stats }
}

public struct ChangedResponse: Codable, Sendable {
    public let changed: Int
}

public struct DeletedResponse: Codable, Sendable {
    public let deleted: String
}

public struct APIClient: Sendable {
    public let baseURL: URL
    public let token: String?
    private let session: URLSession

    public init(baseURL: URL, token: String? = nil, session: URLSession? = nil) {
        self.baseURL = baseURL
        let trimmed = token?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        self.token = trimmed.isEmpty ? nil : trimmed
        if let session {
            self.session = session
        } else {
            let config = URLSessionConfiguration.default
            config.timeoutIntervalForRequest = 20
            config.timeoutIntervalForResource = 120
            config.waitsForConnectivity = false
            self.session = URLSession(configuration: config)
        }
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
        if let timeout { req.timeoutInterval = timeout }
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
        timeout: TimeInterval? = nil
    ) async throws -> T {
        let bodyData: Data?
        if let bodyDict {
            bodyData = try JSONSerialization.data(withJSONObject: bodyDict)
        } else if method == "POST" {
            bodyData = Data("{}".utf8)
        } else {
            bodyData = nil
        }
        return try await execute(makeRequest(path: path, method: method, query: query, body: bodyData, timeout: timeout))
    }

    private func sendEncodable<Body: Encodable, T: Decodable>(
        path: String,
        method: String = "POST",
        body: Body,
        timeout: TimeInterval? = nil
    ) async throws -> T {
        let encoded = try JSONEncoder().encode(body)
        return try await execute(makeRequest(path: path, method: method, body: encoded, timeout: timeout))
    }

    private func execute<T: Decodable>(_ request: URLRequest) async throws -> T {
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
            let msg = (try? JSONDecoder().decode(ErrorEnvelope.self, from: data).error)
                ?? HTTPURLResponse.localizedString(forStatusCode: http.statusCode)
            throw APIError.httpError(http.statusCode, msg)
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

    public func fetchState() async throws -> AppState {
        try await sendJSON(path: "/api/state")
    }

    public func fetchJob() async throws -> JobStatus? {
        let request = try makeRequest(path: "/api/job", timeout: 8)
        let (data, response) = try await session.data(for: request)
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

    public func fetchScanners() async throws -> ScannersResponse {
        try await sendJSON(path: "/api/scanners", timeout: 20)
    }

    public func fetchFailedScans() async throws -> [FailedScan] {
        try await sendJSON(path: "/api/failed_scans")
    }

    public func fetchInspectGeometry(_ cardId: String) async throws -> CardInspectGeometry {
        try await sendJSON(path: "/api/card/\(Self.encodedCardId(cardId))/inspect")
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

    public func fetchImageData(relativePath: String, width: Int? = nil, etag: String? = nil) async throws -> (data: Data?, etag: String?) {
        let encodedSegments = relativePath
            .split(separator: "/")
            .map { String($0).addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) ?? String($0) }
            .joined(separator: "/")
        var query: [URLQueryItem] = []
        if let width { query.append(URLQueryItem(name: "w", value: String(width))) }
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

    private func fetchBinaryImageData(
        path: String,
        etag: String? = nil,
        errorLabel: String
    ) async throws -> (data: Data?, etag: String?) {
        var req = try makeRequest(path: path)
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
            throw APIError.networkError("Invalid \(errorLabel.lowercased()) response")
        }
        if http.statusCode == 304 {
            return (nil, etag)
        }
        guard (200 ..< 300).contains(http.statusCode) else {
            throw APIError.httpError(http.statusCode, "\(errorLabel) unavailable (HTTP \(http.statusCode))")
        }
        return (data, http.value(forHTTPHeaderField: "ETag"))
    }

    public func fetchHeatmapImageData(
        cardId: String,
        side: String,
        etag: String? = nil
    ) async throws -> (data: Data?, etag: String?) {
        let encodedSide = side.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) ?? side
        return try await fetchBinaryImageData(
            path: "/image/heatmap/\(Self.encodedCardId(cardId))/\(encodedSide)",
            etag: etag,
            errorLabel: "Surface heatmap"
        )
    }

    public func fetchSurfaceReliefImageData(
        cardId: String,
        etag: String? = nil
    ) async throws -> (data: Data?, etag: String?) {
        try await fetchBinaryImageData(
            path: "/image/surface_relief/\(Self.encodedCardId(cardId))",
            etag: etag,
            errorLabel: "Surface relief map"
        )
    }

    // MARK: - Card Edits

    public func updateCard(_ cardId: String, changes: [String: String]) async throws -> Card {
        try await sendJSON(path: "/api/card/\(Self.encodedCardId(cardId))", method: "POST", bodyDict: changes)
    }

    public func rotateCard(_ cardId: String, side: String, degrees: Int) async throws -> Card {
        try await sendJSON(
            path: "/api/card/\(Self.encodedCardId(cardId))/rotate",
            method: "POST",
            bodyDict: ["side": side, "degrees": degrees]
        )
    }

    public func swapCard(_ cardId: String) async throws -> Card {
        try await sendJSON(path: "/api/card/\(Self.encodedCardId(cardId))/swap", method: "POST")
    }

    public func measureCard(_ cardId: String) async throws -> Card {
        try await sendJSON(path: "/api/card/\(Self.encodedCardId(cardId))/measure", method: "POST")
    }

    public func deleteCard(_ cardId: String) async throws -> DeletedResponse {
        try await sendJSON(path: "/api/card/\(Self.encodedCardId(cardId))", method: "DELETE")
    }

    public func decideDuplicates(cardIds: [String], duplicate: String) async throws -> ChangedResponse {
        try await sendJSON(
            path: "/api/duplicates",
            method: "POST",
            bodyDict: ["card_ids": cardIds, "duplicate": duplicate]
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
            bodyDict: ["card_ids": cardIds, "triage": triage]
        )
    }

    // MARK: - Settings

    public func updateSettings(_ changes: [String: Any]) async throws -> LibrarySettings {
        try await sendJSON(path: "/api/settings", method: "POST", bodyDict: changes)
    }

    // MARK: - Jobs

    public func startScan(
        batch: String,
        resolution: Int,
        device: String?,
        fullArea: Bool,
        flip: Bool,
        singleSided: Bool,
        secondLook: Bool,
        url: String,
        model: String
    ) async throws -> JobStatus {
        var payload: [String: Any] = [
            "batch": batch,
            "resolution": resolution,
            "full_area": fullArea,
            "flip": flip,
            "single_sided": singleSided,
            "second_look": secondLook,
            "url": url,
            "model": model,
        ]
        if let device, !device.isEmpty {
            payload["device"] = device
        }
        return try await sendJSON(path: "/api/scan", method: "POST", bodyDict: payload)
    }

    public func startImportFolder(
        batch: String,
        folder: String,
        singleSided: Bool,
        secondLook: Bool,
        url: String,
        model: String
    ) async throws -> JobStatus {
        try await sendJSON(
            path: "/api/import",
            method: "POST",
            bodyDict: [
                "batch": batch,
                "folder": folder,
                "single_sided": singleSided,
                "second_look": secondLook,
                "url": url,
                "model": model,
            ]
        )
    }

    public func uploadCards(
        batch: String,
        cards: [CardUploadItem],
        singleSided: Bool = false,
        secondLook: Bool = false,
        url: String = "",
        model: String = ""
    ) async throws -> JobStatus {
        struct UploadBody: Encodable {
            let batch: String
            let cards: [CardUploadItem]
            let single_sided: Bool
            let second_look: Bool
            let url: String
            let model: String
        }
        return try await sendEncodable(
            path: "/api/upload",
            body: UploadBody(
                batch: batch,
                cards: cards,
                single_sided: singleSided,
                second_look: secondLook,
                url: url,
                model: model
            ),
            timeout: 120
        )
    }

    public func retryFailedScan(name: String, batch: String, url: String, model: String) async throws -> JobStatus {
        try await sendJSON(
            path: "/api/failed_scans/retry",
            method: "POST",
            bodyDict: ["name": name, "batch": batch, "url": url, "model": model]
        )
    }

    public func deleteFailedScan(name: String) async throws -> DeletedResponse {
        try await sendJSON(path: "/api/failed_scans/delete", method: "POST", bodyDict: ["name": name])
    }

    public func startProcess(url: String, model: String, redo: Bool, batch: String) async throws -> JobStatus {
        try await sendJSON(
            path: "/api/process",
            method: "POST",
            bodyDict: ["url": url, "model": model, "redo": redo, "batch": batch]
        )
    }

    public func startIdentify(url: String, model: String, redo: Bool, batch: String) async throws -> JobStatus {
        try await sendJSON(
            path: "/api/identify",
            method: "POST",
            bodyDict: ["url": url, "model": model, "redo": redo, "batch": batch]
        )
    }

    public func startAssess(batch: String, redo: Bool) async throws -> JobStatus {
        try await sendJSON(path: "/api/assess", method: "POST", bodyDict: ["batch": batch, "redo": redo])
    }

    public func startPrices(redo: Bool) async throws -> JobStatus {
        try await sendJSON(path: "/api/prices", method: "POST", bodyDict: ["redo": redo])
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

    public func cancelJob() async throws -> JobStatus {
        try await sendJSON(path: "/api/cancel", method: "POST")
    }

    // MARK: - AI Deep Inspect, Surface Sweep, Embeddings & Local AI

    public func fetchAIInspection(_ cardId: String) async throws -> AIInspectionResponse {
        try await sendJSON(path: "/api/card/\(Self.encodedCardId(cardId))/ai_inspect", timeout: 30)
    }

    public func runAIInspection(_ cardId: String, force: Bool = false) async throws -> AIInspectionResponse {
        try await sendJSON(
            path: "/api/card/\(Self.encodedCardId(cardId))/ai_inspect",
            method: "POST",
            bodyDict: ["force": force],
            timeout: 150
        )
    }

    public func startBatchAIInspect(
        minScore: Int? = nil,
        limit: Int? = nil,
        force: Bool = false,
        box: String = ""
    ) async throws -> JobStatus {
        var payload: [String: Any] = ["force": force]
        if let minScore { payload["min_score"] = minScore }
        if let limit { payload["limit"] = limit }
        if !box.isEmpty { payload["box"] = box }
        let res: JobOrWrapped = try await sendJSON(
            path: "/api/ai/batch_inspect",
            method: "POST",
            bodyDict: payload
        )
        return res.job
    }

    public func submitSurfaceSweep(cardId: String, frames: [Data]) async throws -> SurfaceSweepResponse {
        struct SweepBody: Encodable {
            let frames: [String]
        }
        return try await sendEncodable(
            path: "/api/card/\(Self.encodedCardId(cardId))/surface_sweep",
            body: SweepBody(frames: frames.map { $0.base64EncodedString() }),
            timeout: 120
        )
    }

    public func fetchEmbeddingStats() async throws -> EmbeddingStatsDTO {
        let res: EmbeddingStatsOrWrapped = try await sendJSON(path: "/api/embeddings/stats", timeout: 15)
        return res.stats
    }

    public func startEmbeddingIndex(force: Bool = false, sync: Bool = false) async throws -> JobStatus {
        let res: JobOrWrapped = try await sendJSON(
            path: "/api/embeddings/index",
            method: "POST",
            bodyDict: ["force": force, "sync": sync],
            timeout: sync ? 120 : 20
        )
        return res.job
    }

    public func fetchSimilarCards(_ cardId: String, topK: Int = 6) async throws -> [SimilarCardMatch] {
        let res: SimilarCardsResponse = try await sendJSON(
            path: "/api/card/\(Self.encodedCardId(cardId))/similar",
            query: [URLQueryItem(name: "top_k", value: String(topK))],
            timeout: 25
        )
        return res.matches
    }

    public func searchSimilarByImage(_ imageData: Data, topK: Int = 6) async throws -> [SimilarCardMatch] {
        struct SearchBody: Encodable {
            let image_b64: String
            let top_k: Int
        }
        let res: SimilarCardsResponse = try await sendEncodable(
            path: "/api/embeddings/search",
            body: SearchBody(image_b64: imageData.base64EncodedString(), top_k: topK),
            timeout: 30
        )
        return res.matches
    }

    public func verifyPhysicalDuplicate(
        cardId: String,
        otherCardId: String? = nil
    ) async throws -> DuplicateVerifyResponse {
        let payload: [String: Any]
        if let otherCardId, !otherCardId.isEmpty {
            payload = ["card_id_a": cardId, "card_id_b": otherCardId]
        } else {
            payload = ["card_id": cardId]
        }
        return try await sendJSON(
            path: "/api/duplicates/verify",
            method: "POST",
            bodyDict: payload,
            timeout: 45
        )
    }

    public func fetchAIStatus() async throws -> AIStatusResponse {
        try await sendJSON(path: "/api/ai/status", timeout: 15)
    }

    public func saveAIConfig(_ config: AIConfigDTO) async throws -> AIConfigDTO {
        let res: AIConfigOrWrapped = try await sendEncodable(
            path: "/api/ai/config",
            body: config,
            timeout: 15
        )
        return res.config
    }
}
