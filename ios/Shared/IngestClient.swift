import Foundation

struct IngestConfig: Equatable {
    var baseURL: String
    var token: String

    var ingestURL: URL? {
        let trimmed = baseURL.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return nil }
        let root = trimmed.hasSuffix("/") ? String(trimmed.dropLast()) : trimmed
        return URL(string: root + "/ingest/")
    }

    var isReady: Bool {
        ingestURL != nil
            && !token.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
    }
}

struct IngestResponse: Equatable {
    var id: String
    var type: String
}

struct PreparedFileUpload {
    var request: URLRequest
    var bodyURL: URL
}

enum IngestError: Error, Equatable {
    case notConfigured
    case emptyFile
    case invalidURL
    case httpStatus(Int)
    case badResponse
}

struct IngestClient {
    var config: IngestConfig

    static func webURL(from text: String) -> URL? {
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard
            let url = URL(string: trimmed, encodingInvalidCharacters: false),
            let scheme = url.scheme?.lowercased(),
            ["http", "https"].contains(scheme),
            let host = url.host, !host.isEmpty
        else {
            return nil
        }
        return url
    }

    func makeRequest(
        file: Data,
        filename: String,
        contentType: String,
        title: String = "",
        notes: String = "",
        pageURL: String = ""
    ) throws -> URLRequest {
        guard config.isReady else {
            throw IngestError.notConfigured
        }
        guard !file.isEmpty else {
            throw IngestError.emptyFile
        }

        let boundary = "Boundary-\(UUID().uuidString)"
        var request = try makeBaseRequest(boundary: boundary)
        request.httpBody = multipartBody(
            boundary: boundary,
            file: file,
            filename: filename,
            contentType: contentType,
            title: title,
            notes: notes,
            pageURL: pageURL
        )
        return request
    }

    func makeURLRequest(for sharedURL: URL) throws -> URLRequest {
        guard
            let scheme = sharedURL.scheme?.lowercased(),
            ["http", "https"].contains(scheme),
            sharedURL.host != nil
        else {
            throw IngestError.invalidURL
        }

        let boundary = "Boundary-\(UUID().uuidString)"
        var request = try makeBaseRequest(boundary: boundary)
        var body = Data()
        appendField("url", sharedURL.absoluteString, boundary: boundary, to: &body)
        body.append(Data("--\(boundary)--\r\n".utf8))
        request.httpBody = body
        return request
    }

    func prepareFileUpload(
        fileURL: URL,
        filename: String,
        contentType: String,
        title: String = "",
        notes: String = "",
        pageURL: String = ""
    ) throws -> PreparedFileUpload {
        let attributes = try FileManager.default.attributesOfItem(atPath: fileURL.path)
        guard ((attributes[.size] as? NSNumber)?.intValue ?? 0) > 0 else {
            throw IngestError.emptyFile
        }
        guard config.isReady else {
            throw IngestError.notConfigured
        }

        let boundary = "Boundary-\(UUID().uuidString)"
        let request = try makeBaseRequest(boundary: boundary)
        let bodyURL = FileManager.default.temporaryDirectory
            .appendingPathComponent("trove-share-\(UUID().uuidString).multipart")
        do {
            try writeMultipartFile(
                sourceURL: fileURL,
                destinationURL: bodyURL,
                boundary: boundary,
                filename: filename,
                contentType: contentType,
                title: title,
                notes: notes,
                pageURL: pageURL
            )
        } catch {
            removeTemporaryFile(at: bodyURL)
            throw error
        }
        return PreparedFileUpload(request: request, bodyURL: bodyURL)
    }

    func parseResponse(data: Data, statusCode: Int) throws -> IngestResponse {
        guard statusCode == 201 else {
            throw IngestError.httpStatus(statusCode)
        }
        guard
            let json = try JSONSerialization.jsonObject(with: data) as? [String: Any],
            let id = json["id"] as? String,
            let type = json["type"] as? String
        else {
            throw IngestError.badResponse
        }
        return IngestResponse(id: id, type: type)
    }

    func upload(
        file: Data,
        filename: String,
        contentType: String,
        session: URLSession = .shared
    ) async throws -> IngestResponse {
        let request = try makeRequest(
            file: file,
            filename: filename,
            contentType: contentType
        )
        let (data, response) = try await session.data(for: request)
        let status = (response as? HTTPURLResponse)?.statusCode ?? 0
        return try parseResponse(data: data, statusCode: status)
    }

    func ingest(
        url: URL,
        session: URLSession = .shared
    ) async throws -> IngestResponse {
        let request = try makeURLRequest(for: url)
        let (data, response) = try await session.data(for: request)
        let status = (response as? HTTPURLResponse)?.statusCode ?? 0
        return try parseResponse(data: data, statusCode: status)
    }

    func upload(
        prepared: PreparedFileUpload,
        session: URLSession = .shared
    ) async throws -> IngestResponse {
        defer { removeTemporaryFile(at: prepared.bodyURL) }
        let (data, response) = try await session.upload(
            for: prepared.request,
            fromFile: prepared.bodyURL
        )
        let status = (response as? HTTPURLResponse)?.statusCode ?? 0
        return try parseResponse(data: data, statusCode: status)
    }

    private func makeBaseRequest(boundary: String) throws -> URLRequest {
        guard config.isReady, let url = config.ingestURL else {
            throw IngestError.notConfigured
        }
        let token = config.token.trimmingCharacters(in: .whitespacesAndNewlines)
        var request = URLRequest(url: url)
        request.httpMethod = "POST"
        request.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
        request.setValue(
            "multipart/form-data; boundary=\(boundary)",
            forHTTPHeaderField: "Content-Type"
        )
        return request
    }

    private func multipartBody(
        boundary: String,
        file: Data,
        filename: String,
        contentType: String,
        title: String,
        notes: String,
        pageURL: String
    ) -> Data {
        var body = Data()
        appendFileHeader(
            boundary: boundary,
            filename: filename,
            contentType: contentType,
            to: &body
        )
        body.append(file)
        appendFileFooter(
            boundary: boundary,
            title: title,
            notes: notes,
            pageURL: pageURL,
            to: &body
        )
        return body
    }

    private func writeMultipartFile(
        sourceURL: URL,
        destinationURL: URL,
        boundary: String,
        filename: String,
        contentType: String,
        title: String,
        notes: String,
        pageURL: String
    ) throws {
        guard FileManager.default.createFile(atPath: destinationURL.path, contents: nil) else {
            throw CocoaError(.fileWriteUnknown)
        }
        let source = try FileHandle(forReadingFrom: sourceURL)
        let destination = try FileHandle(forWritingTo: destinationURL)
        defer {
            try? source.close()
            try? destination.close()
        }

        var header = Data()
        appendFileHeader(
            boundary: boundary,
            filename: filename,
            contentType: contentType,
            to: &header
        )
        try destination.write(contentsOf: header)

        while let chunk = try source.read(upToCount: 64 * 1024), !chunk.isEmpty {
            try destination.write(contentsOf: chunk)
        }

        var footer = Data()
        appendFileFooter(
            boundary: boundary,
            title: title,
            notes: notes,
            pageURL: pageURL,
            to: &footer
        )
        try destination.write(contentsOf: footer)
    }

    private func appendFileHeader(
        boundary: String,
        filename: String,
        contentType: String,
        to body: inout Data
    ) {
        let safeFilename = filename
            .replacingOccurrences(of: "\r", with: "")
            .replacingOccurrences(of: "\n", with: "")
            .replacingOccurrences(of: "\\", with: "\\\\")
            .replacingOccurrences(of: "\"", with: "\\\"")
        body.append(
            Data(
                """
                --\(boundary)\r
                Content-Disposition: form-data; name="file"; filename="\(safeFilename)"\r
                Content-Type: \(contentType)\r
                \r

                """.utf8
            )
        )
    }

    private func appendFileFooter(
        boundary: String,
        title: String,
        notes: String,
        pageURL: String,
        to body: inout Data
    ) {
        body.append(Data("\r\n".utf8))
        appendField("title", title, boundary: boundary, to: &body)
        appendField("notes", notes, boundary: boundary, to: &body)
        appendField("url", pageURL, boundary: boundary, to: &body)
        body.append(Data("--\(boundary)--\r\n".utf8))
    }

    private func appendField(
        _ name: String,
        _ value: String,
        boundary: String,
        to body: inout Data
    ) {
        body.append(
            Data(
                "--\(boundary)\r\nContent-Disposition: form-data; name=\"\(name)\"\r\n\r\n\(value)\r\n"
                    .utf8
            )
        )
    }

    private func removeTemporaryFile(at url: URL) {
        guard FileManager.default.fileExists(atPath: url.path) else { return }
        do {
            try FileManager.default.removeItem(at: url)
        } catch {
            NSLog("Could not remove temporary upload file: %@", error.localizedDescription)
        }
    }
}
