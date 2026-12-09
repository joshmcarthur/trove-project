import AppIntents
import UniformTypeIdentifiers

@available(iOS 16.0, *)
struct CaptureToTroveIntent: AppIntent {
    static var title: LocalizedStringResource = "Capture to Trove"

    @Parameter(title: "File")
    var file: IntentFile?

    @Parameter(title: "Title")
    var title: String?

    @Parameter(title: "Notes")
    var notes: String?

    @Parameter(title: "Text")
    var text: String?

    @Parameter(title: "Kind")
    var kind: String?

    @Parameter(title: "URL")
    var url: String?

    func perform() async throws -> some IntentResult & ReturnsValue<String> {
        let config = PerkeepSettings.config
        guard config.isReady else {
            throw PerkeepError.notConfigured
        }

        let url = Self.nonBlank(url)
        let text = Self.nonBlank(text)
        let item: SharedCaptureItem
        if let file {
            item = .file(CaptureFile(data: file.data,
                                     filename: file.filename,
                                     contentType: UTType(filenameExtension:
                                         URL(fileURLWithPath: file.filename).pathExtension
                                     )?.preferredMIMEType ?? "application/octet-stream",
                                     url: url))
        } else if let text {
            item = .file(.text(text, url: url))
        } else if let url, let webURL = PerkeepClient.webURL(from: url) {
            item = .file(try await URLCapture.fetch(webURL))
        } else if let url {
            item = .file(.text(url, url: url))
        } else {
            throw PerkeepError.emptyFile
        }

        let refs = try await PerkeepClient(config: config).capture(
            item,
            title: title ?? "",
            notes: notes ?? "",
            claims: ["source": "shortcuts",
                     "kind": kind?.trimmingCharacters(in: .whitespacesAndNewlines) ?? "",
                     "device": PerkeepSettings.deviceName]
        )
        return .result(value: refs.permanodeRef)
    }

    private static func nonBlank(_ value: String?) -> String? {
        guard let value,
              !value.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
        else { return nil }
        return value
    }
}
