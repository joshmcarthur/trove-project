import Foundation
import CommonCrypto

struct PerkeepConfig: Equatable {
    var origin: String
    var username: String
    var password: String

    var originURL: URL? {
        guard let url = URL(string: origin),
              let scheme = url.scheme?.lowercased(),
              ["http", "https"].contains(scheme),
              url.host != nil,
              url.user == nil,
              url.password == nil,
              url.path.isEmpty || url.path == "/",
              url.query == nil,
              url.fragment == nil
        else { return nil }
        let port = url.port.map { ":\($0)" } ?? ""
        return URL(string: "\(scheme)://\(url.host!)\(port)")
    }

    var isReady: Bool {
        originURL != nil
            && !username.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
            && !password.isEmpty
    }
}

struct CaptureRefs: Equatable {
    var permanodeRef: String
    var fileRef: String?
    var contentRef: String?
}

struct CaptureFile {
    var data: Data
    var filename: String
    var contentType: String
    var url: String?
}

extension CaptureFile {
    /// Text bytes stored unchanged; a JSON object or array is typed as JSON.
    static func text(_ text: String, url: String? = nil) -> CaptureFile {
        let data = Data(text.utf8)
        let json = try? JSONSerialization.jsonObject(with: data)
        let isJSON = json is [String: Any] || json is [Any]
        return CaptureFile(data: data,
                           filename: isJSON ? "shared-data.json" : "shared-text.txt",
                           contentType: isJSON ? "application/json" : "text/plain",
                           url: url)
    }
}

enum SharedCaptureItem {
    case file(CaptureFile)
    case text(String, url: String? = nil)
    case url(URL)
}

enum PerkeepError: Error, Equatable, LocalizedError {
    case notConfigured
    case emptyFile
    case invalidURL
    case invalidResponse
    case httpStatus(Int, String?)
    case missingDiscovery(String)
    case badBlobRef
    case claimFailed(String, String)

    var errorDescription: String? {
        switch self {
        case .notConfigured: "Perkeep origin and credentials are not configured."
        case .emptyFile: "The shared item has no file bytes."
        case .invalidURL: "The shared URL is not an HTTP(S) URL."
        case .invalidResponse: "Perkeep returned an invalid response."
        case let .httpStatus(status, path):
            path.map { "Perkeep returned HTTP \(status) at \($0)." }
                ?? "Perkeep returned HTTP \(status)."
        case let .missingDiscovery(name): "Perkeep discovery has no valid \(name)."
        case .badBlobRef: "Perkeep returned an invalid blob reference."
        case let .claimFailed(permanode, attribute):
            "Perkeep claim \(attribute) failed after permanode \(permanode)."
        }
    }
}

protocol PerkeepTransport {
    func data(for request: URLRequest) async throws -> (Data, URLResponse)
}

struct URLSessionPerkeepTransport: PerkeepTransport {
    let session: URLSession

    func data(for request: URLRequest) async throws -> (Data, URLResponse) {
        try await session.data(for: request)
    }
}

struct PerkeepClient {
    var config: PerkeepConfig
    var transport: PerkeepTransport

    init(config: PerkeepConfig, transport: PerkeepTransport? = nil) {
        self.config = config
        if let transport {
            self.transport = transport
        } else {
            let session = URLSession(
                configuration: .ephemeral,
                delegate: PerkeepRedirectDelegate(),
                delegateQueue: nil
            )
            self.transport = URLSessionPerkeepTransport(session: session)
        }
    }

    static func webURL(from text: String) -> URL? {
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let url = URL(string: trimmed, encodingInvalidCharacters: false),
              let scheme = url.scheme?.lowercased(),
              ["http", "https"].contains(scheme),
              let host = url.host,
              !host.isEmpty
        else { return nil }
        return url
    }

    func testConnection() async throws {
        guard config.isReady, let origin = config.originURL else {
            throw PerkeepError.notConfigured
        }
        _ = try await discover(origin: origin)
    }

    func capture(_ item: SharedCaptureItem,
                 title: String = "",
                 notes: String = "",
                 claims: [String: String] = [:]) async throws -> CaptureRefs {
        guard config.isReady, let origin = config.originURL else {
            throw PerkeepError.notConfigured
        }
        if case let .file(file) = item, file.data.isEmpty {
            throw PerkeepError.emptyFile
        }
        let claims = Self.claimAttributes(claims)

        let roots = try await discover(origin: origin)
        switch item {
        case .text(let text, let url):
            return try await captureFile(
                CaptureFile(data: Data(text.utf8),
                            filename: "shared-text.txt",
                            contentType: "text/plain",
                            url: url),
                roots: roots, origin: origin, title: title, notes: notes,
                claims: claims
            )
        case .file(let file):
            return try await captureFile(
                file, roots: roots, origin: origin, title: title, notes: notes,
                claims: claims
            )
        case .url(let url):
            guard ["http", "https"].contains(url.scheme?.lowercased()),
                  url.host != nil
            else { throw PerkeepError.invalidURL }
            return try await captureURL(
                url, roots: roots, origin: origin, title: title, notes: notes,
                claims: claims
            )
        }
    }

    private struct Roots {
        var blobRoot: String
        var signHandler: String
        var signer: String
    }

    private func discover(origin: URL) async throws -> Roots {
        var request = URLRequest(url: perkeepURL(origin: origin,
                                                   path: "/?camli.mode=config"))
        request.httpMethod = "GET"
        request.setValue("text/x-camli-configuration", forHTTPHeaderField: "Accept")
        addAuthorization(to: &request)
        let (data, response) = try await transport.data(for: request)
        try validate(response: response, path: "/?camli.mode=config")
        guard let json = try JSONSerialization.jsonObject(with: data) as? [String: Any],
              let blobRoot = json["blobRoot"] as? String,
              isOriginRelative(blobRoot),
              let signing = json["signing"] as? [String: Any],
              let signer = signing["publicKeyBlobRef"] as? String,
              isBlobRef(signer),
              let signHandler = signing["signHandler"] as? String,
              isOriginRelative(signHandler)
        else { throw PerkeepError.missingDiscovery("blob root or signing handler") }
        return Roots(blobRoot: blobRoot, signHandler: signHandler, signer: signer)
    }

    private func captureURL(_ url: URL,
                            roots: Roots,
                            origin: URL,
                            title: String,
                            notes: String,
                            claims: [String: String]) async throws -> CaptureRefs {
        let permanodeRef = try await createPermanode(roots: roots, origin: origin)
        try await setAttribute(permanodeRef, attribute: "trove-consider", value: "true",
                               roots: roots, origin: origin)
        try await setAttribute(permanodeRef, attribute: "url", value: url.absoluteString,
                               roots: roots, origin: origin)
        if !title.isEmpty {
            try await setAttribute(permanodeRef, attribute: "title", value: title,
                                   roots: roots, origin: origin)
        }
        if !notes.isEmpty {
            try await setAttribute(permanodeRef, attribute: "notes", value: notes,
                                   roots: roots, origin: origin)
        }
        try await setAttributes(permanodeRef, claims, roots: roots, origin: origin)
        try await setProvenance(permanodeRef, roots: roots, origin: origin)
        return CaptureRefs(permanodeRef: permanodeRef, fileRef: nil, contentRef: nil)
    }

    private func captureFile(_ file: CaptureFile,
                             roots: Roots,
                             origin: URL,
                             title: String,
                             notes: String,
                             claims: [String: String]) async throws -> CaptureRefs {
        var parts: [[String: Any]] = []
        var contentRefs: [String] = []
        let chunkSize = 1024 * 1024
        if file.data.isEmpty { throw PerkeepError.emptyFile }
        var offset = 0
        while offset < file.data.count {
            let end = min(offset + chunkSize, file.data.count)
            let chunk = file.data.subdata(in: offset..<end)
            let contentRef = try await uploadBlob(chunk, roots: roots, origin: origin)
            contentRefs.append(contentRef)
            parts.append(["blobRef": contentRef, "size": chunk.count])
            offset = end
        }
        let schema: [String: Any] = [
            "camliVersion": 1,
            "camliType": "file",
            "parts": parts,
            "mimeType": file.contentType,
            "fileName": file.filename
        ]
        let schemaData = try JSONSerialization.data(withJSONObject: schema)
        let fileRef = try await uploadBlob(schemaData, roots: roots, origin: origin)
        let permanodeRef = try await createPermanode(roots: roots, origin: origin)
        try await setAttribute(permanodeRef, attribute: "camliContent", value: fileRef,
                               roots: roots, origin: origin)
        try await setAttribute(permanodeRef, attribute: "trove-consider", value: "true",
                               roots: roots, origin: origin)
        try await setAttribute(permanodeRef, attribute: "fileName", value: file.filename,
                               roots: roots, origin: origin)
        if !title.isEmpty {
            try await setAttribute(permanodeRef, attribute: "title", value: title,
                                   roots: roots, origin: origin)
        }
        if !notes.isEmpty {
            try await setAttribute(permanodeRef, attribute: "notes", value: notes,
                                   roots: roots, origin: origin)
        }
        if let url = file.url {
            try await setAttribute(permanodeRef, attribute: "url", value: url,
                                   roots: roots, origin: origin)
        }
        try await setAttributes(permanodeRef, claims, roots: roots, origin: origin)
        try await setProvenance(permanodeRef, roots: roots, origin: origin)
        return CaptureRefs(permanodeRef: permanodeRef,
                           fileRef: fileRef,
                           contentRef: contentRefs.first)
    }

    private func uploadBlob(_ data: Data, roots: Roots, origin: URL) async throws -> String {
        let ref = blobRef(for: data)
        let boundary = "trove-\(UUID().uuidString)"
        var body = Data()
        body.append(Data("--\(boundary)\r\n".utf8))
        body.append(Data("Content-Disposition: form-data; name=\"\(ref)\"; filename=\"\(ref)\"\r\n".utf8))
        body.append(Data("Content-Type: application/octet-stream\r\n\r\n".utf8))
        body.append(data)
        body.append(Data("\r\n--\(boundary)--\r\n".utf8))
        var request = URLRequest(url: perkeepURL(
            origin: origin,
            path: roots.blobRoot + "camli/upload"
        ))
        request.httpMethod = "POST"
        request.httpBody = body
        request.setValue("multipart/form-data; boundary=\(boundary)",
                         forHTTPHeaderField: "Content-Type")
        addAuthorization(to: &request)
        let (responseData, response) = try await transport.data(for: request)
        try validate(response: response, path: roots.blobRoot + "camli/upload")
        guard let json = try JSONSerialization.jsonObject(with: responseData) as? [String: Any],
              let received = json["received"] as? [[String: Any]],
              received.contains(where: { ($0["blobRef"] as? String) == ref })
        else { throw PerkeepError.badBlobRef }
        return ref
    }

    private func createPermanode(roots: Roots, origin: URL) async throws -> String {
        let unsigned: [String: Any] = [
            "camliVersion": 1,
            "camliType": "permanode",
            "camliSigner": roots.signer,
            "random": UUID().uuidString.replacingOccurrences(of: "-", with: "")
        ]
        let signed = try await sign(unsigned, roots: roots, origin: origin)
        let ref = try await uploadBlob(signed, roots: roots, origin: origin)
        guard isBlobRef(ref) else { throw PerkeepError.badBlobRef }
        return ref
    }

    private func setAttribute(_ permanode: String,
                              attribute: String,
                              value: String,
                              roots: Roots,
                              origin: URL) async throws {
        let unsigned: [String: Any] = [
            "camliVersion": 1,
            "camliType": "claim",
            "camliSigner": roots.signer,
            "claimDate": ISO8601DateFormatter().string(from: Date()),
            "permaNode": permanode,
            "claimType": "set-attribute",
            "attribute": attribute,
            "value": value
        ]
        do {
            let signed = try await sign(unsigned, roots: roots, origin: origin)
            _ = try await uploadBlob(signed, roots: roots, origin: origin)
        } catch {
            throw PerkeepError.claimFailed(permanode, attribute)
        }
    }

    private func setProvenance(_ permanode: String,
                               roots: Roots,
                               origin: URL) async throws {
        let attributes = [
            "trove-producer": "human",
            "trove-tool": "trove-ios",
            "trove-policy": "intentional-capture",
            "trove-policy-version": "1"
        ]
        try await setAttributes(permanode, attributes, roots: roots, origin: origin)
    }

    private func setAttributes(_ permanode: String,
                               _ attributes: [String: String],
                               roots: Roots,
                               origin: URL) async throws {
        for (attribute, value) in attributes.sorted(by: { $0.key < $1.key }) {
            try await setAttribute(permanode, attribute: attribute, value: value,
                                   roots: roots, origin: origin)
        }
    }

    /// Caller-supplied claims minus blank values, `camliContent` and the
    /// `trove-` namespace. Callers must not use the names the client sets
    /// itself (`title`, `notes`, `url`, `fileName`).
    static func claimAttributes(_ claims: [String: String]) -> [String: String] {
        claims.filter { name, value in
            name != "camliContent"
                && !name.hasPrefix("trove-")
                && !value.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
        }
    }

    private func sign(_ unsigned: [String: Any],
                      roots: Roots,
                      origin: URL) async throws -> Data {
        let json = try JSONSerialization.data(withJSONObject: unsigned)
        var components = URLComponents()
        components.queryItems = [
            URLQueryItem(name: "json",
                         value: String(decoding: json, as: UTF8.self))
        ]
        guard let form = components.percentEncodedQuery else {
            throw PerkeepError.invalidResponse
        }
        var request = URLRequest(url: perkeepURL(origin: origin, path: roots.signHandler))
        request.httpMethod = "POST"
        request.httpBody = form.data(using: .utf8)
        request.setValue("application/x-www-form-urlencoded",
                         forHTTPHeaderField: "Content-Type")
        addAuthorization(to: &request)
        let (data, response) = try await transport.data(for: request)
        try validate(response: response, path: roots.signHandler)
        guard !data.isEmpty else { throw PerkeepError.invalidResponse }
        return data
    }

    private func addAuthorization(to request: inout URLRequest) {
        let credential = "\(config.username):\(config.password)"
        request.setValue("Basic \(Data(credential.utf8).base64EncodedString())",
                         forHTTPHeaderField: "Authorization")
    }

    private func validate(response: URLResponse, path: String) throws {
        let status = (response as? HTTPURLResponse)?.statusCode ?? 0
        guard (200...299).contains(status) else {
            throw PerkeepError.httpStatus(status, path)
        }
    }

    private func isOriginRelative(_ value: String) -> Bool {
        value.hasPrefix("/") && !value.hasPrefix("//")
    }

    private func isBlobRef(_ value: String) -> Bool {
        value.range(of: #"^[a-z0-9]+-[0-9a-f]+$"#,
                    options: .regularExpression) != nil
    }

    private func blobRef(for data: Data) -> String {
        var digest = [UInt8](repeating: 0, count: Int(CC_SHA224_DIGEST_LENGTH))
        data.withUnsafeBytes { bytes in
            _ = CC_SHA224(bytes.baseAddress, CC_LONG(data.count), &digest)
        }
        return "sha224-" + digest.map { String(format: "%02x", $0) }.joined()
    }

    private func perkeepURL(origin: URL, path: String) -> URL {
        URL(string: path, relativeTo: origin)?.absoluteURL
            ?? origin.appendingPathComponent(path)
    }
}

private final class PerkeepRedirectDelegate: NSObject, URLSessionTaskDelegate {
    func urlSession(
        _ session: URLSession,
        task: URLSessionTask,
        willPerformHTTPRedirection response: HTTPURLResponse,
        newRequest request: URLRequest,
        completionHandler: @escaping (URLRequest?) -> Void
    ) {
        completionHandler(nil)
    }
}
