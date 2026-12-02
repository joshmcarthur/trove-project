import Foundation
import UniformTypeIdentifiers

enum URLCapture {
    static let maxBytes = 512 * 1024 * 1024

    static func fetch(_ url: URL) async throws -> CaptureFile {
        guard ["http", "https"].contains(url.scheme?.lowercased()),
              url.host != nil
        else { throw PerkeepError.invalidURL }

        let configuration = URLSessionConfiguration.ephemeral
        let session = URLSession(configuration: configuration)
        var request = URLRequest(url: url)
        request.setValue("Trove/0.1 (direct capture)", forHTTPHeaderField: "User-Agent")

        let (data, response) = try await session.data(for: request)
        guard let http = response as? HTTPURLResponse,
              (200...299).contains(http.statusCode)
        else { throw PerkeepError.invalidResponse }
        guard !data.isEmpty, data.count <= maxBytes else {
            throw PerkeepError.emptyFile
        }

        let contentType = http.value(forHTTPHeaderField: "Content-Type")
            .flatMap { $0.split(separator: ";", maxSplits: 1).first }
            .map { String($0).trimmingCharacters(in: .whitespaces).lowercased() }
        guard let contentType,
              contentType.hasPrefix("text/") || contentType.hasPrefix("image/")
        else { throw PerkeepError.invalidResponse }

        let finalURL = response.url ?? url
        let filename = finalURL.lastPathComponent.isEmpty
            ? (contentType.hasPrefix("text/") ? "shared-text.txt" : "shared-image")
            : finalURL.lastPathComponent
        return CaptureFile(data: data,
                           filename: filename,
                           contentType: contentType,
                           url: url.absoluteString)
    }
}
