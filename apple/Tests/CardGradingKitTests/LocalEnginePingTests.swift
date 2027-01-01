#if os(macOS)
import Foundation
import Testing
@testable import CardGradingKit

private final class EnginePingReply: URLProtocol, @unchecked Sendable {
    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    override func stopLoading() {}

    override func startLoading() {
        let url = request.url!
        #expect(url.path == "/api/ping")
        #expect(request.value(forHTTPHeaderField: "Authorization") == nil)
        #expect(request.value(forHTTPHeaderField: "Cache-Control") == "no-cache")
        #expect(request.cachePolicy == .reloadIgnoringLocalCacheData)
        if let port = url.port, let code = [8768: URLError.Code.cannotConnectToHost,
                                            8769: .timedOut, 8770: .networkConnectionLost][port] {
            client?.urlProtocol(self, didFailWithError: URLError(code))
            return
        }
        let status = url.port == 8766 ? 307 : 200
        let response = HTTPURLResponse(url: url, statusCode: status, httpVersion: nil,
                                       headerFields: status == 307 ? ["Location": "/other"] : nil)!
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        let text = url.port == 8767 ? #"{"ok":true,"app":"card-grading","error":"Wrong server"}"# :
            #"{"ok":true,"app":"card-grading"}"#
        client?.urlProtocol(self, didLoad: Data(text.utf8))
        client?.urlProtocolDidFinishLoading(self)
    }
}

private final class ReaderJobReply: URLProtocol, @unchecked Sendable {
    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    override func stopLoading() {}

    override func startLoading() {
        let url = request.url!
        #expect(request.value(forHTTPHeaderField: "X-Card-Mac-Reader-Only") == "1")
        #expect(request.value(forHTTPHeaderField: "X-Card-Library") == "K")
        #expect(request.cachePolicy == .reloadIgnoringLocalCacheData)
        let fields = [
            8771: #""mac_reader_only":true,"library":"A","library_key":"K","#,
            8772: #""mac_reader_only":false,"library":"A","library_key":"K","#,
            8773: #""mac_reader_only":true,"library":"B","library_key":"K","#,
            8774: #""mac_reader_only":true,"library":"A","library_key":"J","#,
            8775: #""mac_reader_only":1,"library":"A","library_key":"K","#,
        ]
        let reply = HTTPURLResponse(url: url, statusCode: url.port == 8777 ? 404 : 200,
                                    httpVersion: nil, headerFields: nil)!
        client?.urlProtocol(self, didReceive: reply, cacheStoragePolicy: .notAllowed)
        let record = "{\(fields[url.port!] ?? "")" + #""app":"card-grading","ok":true,"work":null,"scan":null}"#
        client?.urlProtocol(self, didLoad: Data(record.utf8))
        client?.urlProtocolDidFinishLoading(self)
    }
}

struct LocalEnginePingTests {
    @Test("A verified reader cannot adopt a replacement server or treat its jobs as idle")
    func verifiedJobs() async throws {
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [ReaderJobReply.self]
        let session = URLSession(configuration: config)
        defer { session.invalidateAndCancel() }
        for port in 8771...8777 {
            let url = URL(string: "http://127.0.0.1:\(port)")!
            let client = APIClient(baseURL: url, session: session, libraryKey: "K", library: "A", requiresMacReader: true)
            let idle = await client.confirmsIdleEngine(requireWork: true)
            #expect(idle == (port == 8771))
            do {
                let result = try await client.fetchJobs()
                #expect(result != nil && port == 8771)
            } catch APIError.httpError(409, _) {
                #expect(port != 8771)
            }
            if port == 8771 {
                let ping = try await client.ping()
                #expect(ping.macReaderOnly && ping.libraryKey == "K")
                // Also check that an explicit state refresh and edits carry the pin.
                _ = try? await client.fetchState()
                _ = try? await client.cancelJob(lane: .work)
            }
        }
    }
    @Test("The local engine probe requires a fresh direct response")
    func directOnly() async throws {
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [EnginePingReply.self]
        let session = URLSession(configuration: configuration)
        defer { session.invalidateAndCancel() }
        let first = APIClient(baseURL: URL(string: "http://127.0.0.1:8765")!, session: session)
        let reply = try await first.localEnginePing()
        #expect(reply.ok)
        let other = APIClient(baseURL: URL(string: "http://127.0.0.1:8766")!, session: session)
        do {
            _ = try await other.localEnginePing()
            Issue.record("Accepted a redirect")
        } catch APIError.httpError(307, _) {}
        let conflict = APIClient(baseURL: URL(string: "http://127.0.0.1:8767")!, session: session)
        do {
            _ = try await conflict.localEnginePing()
            Issue.record("Accepted a contradictory success")
        } catch APIError.decodeError {}
        for port in [8768, 8769, 8770] {
            let probe = APIClient(baseURL: URL(string: "http://127.0.0.1:\(port)")!, session: session)
            do {
                _ = try await probe.localEnginePing()
                Issue.record("Treated an unavailable server as a live reader")
            } catch is LocalConnectionRefused {
                #expect(port == 8768)
            } catch APIError.networkError {
                #expect(port != 8768)
            }
        }
        for invalid in [APIClient(baseURL: first.baseURL, token: "secret", session: session),
                        APIClient(baseURL: URL(string: "http://example.invalid")!, session: session)] {
            do {
                _ = try await invalid.localEnginePing()
                Issue.record("An invalid probe reached the session")
            } catch APIError.invalidURL {}
        }
    }
}
#endif
