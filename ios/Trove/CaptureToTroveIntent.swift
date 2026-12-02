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

    @Parameter(title: "URL")
    var url: String?

    func perform() async throws -> some IntentResult & ReturnsValue<String> {
        let config = PerkeepSettings.config
        guard config.isReady else {
            throw PerkeepError.notConfigured
        }

        let item: SharedCaptureItem
        if let file {
            item = .file(CaptureFile(data: file.data,
                                     filename: file.filename,
                                     contentType: UTType(filenameExtension:
                                         URL(fileURLWithPath: file.filename).pathExtension
                                     )?.preferredMIMEType ?? "application/octet-stream",
                                     url: url))
        } else if let text = url, PerkeepClient.webURL(from: text) != nil {
            item = .file(try await URLCapture.fetch(PerkeepClient.webURL(from: text)!))
        } else if let text = url {
            item = .text(text, url: text)
        } else {
            throw PerkeepError.emptyFile
        }

        let refs = try await PerkeepClient(config: config).capture(
            item,
            title: title ?? "",
            notes: notes ?? ""
        )
        return .result(value: refs.permanodeRef)
    }
}
