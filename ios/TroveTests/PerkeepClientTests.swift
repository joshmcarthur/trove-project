import XCTest

final class PerkeepClientTests: XCTestCase {
    func testPerkeepOriginValidation() {
        XCTAssertTrue(PerkeepConfig(
            origin: "https://perkeep.example.ts.net",
            username: "owner",
            password: "secret"
        ).isReady)
        XCTAssertTrue(PerkeepConfig(
            origin: "http://perkeep.example.ts.net",
            username: "owner",
            password: "secret"
        ).isReady)
        XCTAssertFalse(PerkeepConfig(
            origin: "https://owner:secret@perkeep.example.ts.net",
            username: "owner",
            password: "secret"
        ).isReady)
        XCTAssertFalse(PerkeepConfig(
            origin: "https://perkeep.example.ts.net/perkeep",
            username: "owner",
            password: "secret"
        ).isReady)
        XCTAssertFalse(PerkeepConfig(
            origin: "",
            username: "owner",
            password: "secret"
        ).isReady)
    }

    func testSharedTextIsOnlyAURLWhenItStrictlyParses() {
        XCTAssertEqual(
            PerkeepClient.webURL(from: " https://example.com/a%20hello\n")?.absoluteString,
            "https://example.com/a%20hello"
        )
        XCTAssertNil(PerkeepClient.webURL(from: "https://example.com/a hello"))
        XCTAssertNil(PerkeepClient.webURL(from: "https://example.com/a\nmore text"))
        XCTAssertNil(PerkeepClient.webURL(from: "ftp://example.com/file"))
    }

    func testCaptureFileTypeCarriesMimeAndFilename() async throws {
        let file = CaptureFile(
            data: Data("movie".utf8),
            filename: "clip.mov",
            contentType: "video/quicktime"
        )
        XCTAssertEqual(file.filename, "clip.mov")
        XCTAssertEqual(file.contentType, "video/quicktime")
        XCTAssertFalse(file.data.isEmpty)
    }

    func testCaptureURLMetadataRetainsURLWithoutFetching() {
        let item = SharedCaptureItem.url(
            URL(string: "https://example.com/article")!
        )
        guard case let .url(url) = item else {
            return XCTFail("Expected URL capture")
        }
        XCTAssertEqual(url.absoluteString, "https://example.com/article")
    }

    func testCaptureRefsKeepSuccessState() {
        let refs = CaptureRefs(
            permanodeRef: "sha224-p",
            fileRef: "sha224-f",
            contentRef: "sha224-c"
        )
        XCTAssertEqual(refs.permanodeRef, "sha224-p")
        XCTAssertEqual(refs.fileRef, "sha224-f")
        XCTAssertEqual(refs.contentRef, "sha224-c")
    }

    func testEmptyFileFailsBeforeNetwork() async {
        let client = PerkeepClient(config: PerkeepConfig(
            origin: "https://perkeep.example",
            username: "owner",
            password: "secret"
        ))
        do {
            _ = try await client.capture(.file(CaptureFile(
                data: Data(),
                filename: "empty.bin",
                contentType: "application/octet-stream"
            )))
            XCTFail("Empty files must fail")
        } catch PerkeepError.emptyFile {
        } catch {
            XCTFail("Unexpected error: \(error)")
        }
    }

    func testMissingConfigurationFailsBeforeNetwork() async {
        let client = PerkeepClient(config: PerkeepConfig(
            origin: "",
            username: "",
            password: ""
        ))
        do {
            _ = try await client.capture(.text("hello", url: nil))
            XCTFail("Missing configuration must fail")
        } catch PerkeepError.notConfigured {
        } catch {
            XCTFail("Unexpected error: \(error)")
        }
    }

    func testClaimAttributesDropBlankValuesAndProtectedKeys() {
        let claims = PerkeepClient.claimAttributes([
            "source": "shortcuts",
            "kind": "",
            "device": "  \n",
            "camliContent": "sha224-x",
            "trove-consider": "false",
            "trove-tool": "other"
        ])
        XCTAssertEqual(claims, ["source": "shortcuts"])
    }

    func testTextIsTypedAsJSONOnlyForObjectsAndArrays() {
        for json in ["{\"a\": 1}", "\n  [1, 2]\n"] {
            let file = CaptureFile.text(json)
            XCTAssertEqual(file.contentType, "application/json")
            XCTAssertEqual(file.filename, "shared-data.json")
            XCTAssertEqual(file.data, Data(json.utf8))
        }
        for plain in ["When I got home", "42", "\"hi\"", "{ not json"] {
            let file = CaptureFile.text(plain, url: "u")
            XCTAssertEqual(file.contentType, "text/plain")
            XCTAssertEqual(file.filename, "shared-text.txt")
            XCTAssertEqual(file.url, "u")
        }
    }
}
