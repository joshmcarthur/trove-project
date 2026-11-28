import XCTest

final class IngestClientTests: XCTestCase {
    func testBuildsMultipartPostToIngest() throws {
        let client = IngestClient(
            config: IngestConfig(
                baseURL: "https://trove.example.ts.net",
                token: "secret"
            )
        )
        let request = try client.makeRequest(
            file: Data("png".utf8),
            filename: "x.png",
            contentType: "image/png"
        )
        XCTAssertEqual(request.httpMethod, "POST")
        XCTAssertEqual(
            request.url?.absoluteString,
            "https://trove.example.ts.net/ingest/"
        )
        XCTAssertEqual(
            request.value(forHTTPHeaderField: "Authorization"),
            "Bearer secret"
        )
        let body = String(decoding: request.httpBody ?? Data(), as: UTF8.self)
        XCTAssertTrue(body.contains("name=\"file\""))
        XCTAssertTrue(body.contains("filename=\"x.png\""))
        XCTAssertTrue(body.contains("name=\"title\""))
        XCTAssertTrue(body.contains("name=\"notes\""))
        XCTAssertTrue(body.contains("name=\"url\""))
    }

    func testStripsTrailingSlash() throws {
        let client = IngestClient(
            config: IngestConfig(
                baseURL: "https://trove.example.ts.net/",
                token: "t"
            )
        )
        let request = try client.makeRequest(
            file: Data("x".utf8),
            filename: "a.bin",
            contentType: "application/octet-stream"
        )
        XCTAssertEqual(
            request.url?.absoluteString,
            "https://trove.example.ts.net/ingest/"
        )
    }

    func testBuildsURLOnlyMultipartPost() throws {
        let client = IngestClient(
            config: IngestConfig(
                baseURL: "https://trove.example.ts.net",
                token: "secret"
            )
        )
        let sharedURL = try XCTUnwrap(URL(string: "https://example.com/article"))
        let request = try client.makeURLRequest(for: sharedURL)
        let body = String(decoding: request.httpBody ?? Data(), as: UTF8.self)

        XCTAssertEqual(request.httpMethod, "POST")
        XCTAssertEqual(
            request.value(forHTTPHeaderField: "Authorization"),
            "Bearer secret"
        )
        XCTAssertTrue(body.contains("name=\"url\""))
        XCTAssertTrue(body.contains("https://example.com/article"))
        XCTAssertFalse(body.contains("name=\"file\""))
    }

    func testSharedTextIsOnlyAURLWhenItStrictlyParses() {
        XCTAssertEqual(
            IngestClient.webURL(from: " https://example.com/a%20hello\n")?.absoluteString,
            "https://example.com/a%20hello"
        )
        XCTAssertNil(IngestClient.webURL(from: "https://example.com/a hello"))
        XCTAssertNil(IngestClient.webURL(from: "https://example.com/a\nmore text"))
        XCTAssertNil(IngestClient.webURL(from: "ftp://example.com/file"))
    }

    func testPreparesFileBackedMultipartUpload() throws {
        let client = IngestClient(
            config: IngestConfig(
                baseURL: "https://trove.example.ts.net",
                token: "secret"
            )
        )
        let sourceURL = FileManager.default.temporaryDirectory
            .appendingPathComponent("trove-test-\(UUID().uuidString).png")
        let payload = Data(repeating: 65, count: 150_000)
        try payload.write(to: sourceURL)
        defer { try? FileManager.default.removeItem(at: sourceURL) }

        let upload = try client.prepareFileUpload(
            fileURL: sourceURL,
            filename: "test.png",
            contentType: "image/png"
        )
        defer { try? FileManager.default.removeItem(at: upload.bodyURL) }

        let bodyData = try Data(contentsOf: upload.bodyURL)
        let body = String(decoding: bodyData, as: UTF8.self)
        let contentType = try XCTUnwrap(
            upload.request.value(forHTTPHeaderField: "Content-Type")
        )
        let boundary = String(contentType.dropFirst("multipart/form-data; boundary=".count))
        XCTAssertNil(upload.request.httpBody)
        XCTAssertEqual(
            upload.request.value(forHTTPHeaderField: "Authorization"),
            "Bearer secret"
        )
        XCTAssertTrue(body.hasPrefix("--\(boundary)\r\n"))
        XCTAssertTrue(body.contains("filename=\"test.png\""))
        XCTAssertTrue(body.contains("Content-Type: image/png\r\n\r\n"))
        XCTAssertTrue(body.contains(String(repeating: "A", count: payload.count)))
        XCTAssertTrue(body.contains("\r\n--\(boundary)\r\n"))
        XCTAssertTrue(body.contains("name=\"title\""))
        XCTAssertTrue(body.contains("name=\"notes\""))
        XCTAssertTrue(body.contains("name=\"url\""))
        XCTAssertTrue(body.hasSuffix("--\(boundary)--\r\n"))
    }

    func testParse201() throws {
        let client = IngestClient(
            config: IngestConfig(baseURL: "https://x.test", token: "t")
        )
        let json = Data(#"{"id":"abc","type":"capture.image"}"#.utf8)
        let response = try client.parseResponse(data: json, statusCode: 201)
        XCTAssertEqual(response.id, "abc")
        XCTAssertEqual(response.type, "capture.image")
    }

    func testEmptyFileAndMissingConfigFail() {
        let ready = IngestClient(
            config: IngestConfig(baseURL: "https://x.test", token: "t")
        )
        XCTAssertThrowsError(
            try ready.makeRequest(
                file: Data(),
                filename: "x.png",
                contentType: "image/png"
            )
        ) { error in
            XCTAssertEqual(error as? IngestError, .emptyFile)
        }

        let missing = IngestClient(config: IngestConfig(baseURL: "", token: ""))
        XCTAssertThrowsError(
            try missing.makeRequest(
                file: Data("x".utf8),
                filename: "x.png",
                contentType: "image/png"
            )
        ) { error in
            XCTAssertEqual(error as? IngestError, .notConfigured)
        }
    }
}
