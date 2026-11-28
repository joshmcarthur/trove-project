import SwiftUI
import UIKit
import UniformTypeIdentifiers

@objc(ShareViewController)
final class ShareViewController: UIViewController {
    override func viewDidLoad() {
        super.viewDidLoad()
        view.backgroundColor = .systemBackground
        let host = UIHostingController(
            rootView: ShareRootView(
                loader: { [weak self] client in
                    guard let self else {
                        throw ShareLoadError.missingAttachment
                    }
                    return try await self.loadSharedItem(client: client)
                },
                complete: { [weak self] in
                    self?.extensionContext?.completeRequest(
                        returningItems: [],
                        completionHandler: nil
                    )
                }
            )
        )
        addChild(host)
        host.view.frame = view.bounds
        host.view.autoresizingMask = [.flexibleWidth, .flexibleHeight]
        view.addSubview(host.view)
        host.didMove(toParent: self)
    }

    private func loadSharedItem(client: IngestClient) async throws -> SharedItem {
        guard
            let item = extensionContext?.inputItems.first as? NSExtensionItem,
            let provider = item.attachments?.first
        else {
            throw ShareLoadError.missingAttachment
        }

        if provider.registeredTypeIdentifiers.contains(UTType.url.identifier) {
            let value = try await loadItem(
                from: provider,
                typeIdentifier: UTType.url.identifier
            )
            if let value, let url = webURL(from: value) {
                return .url(url)
            }
        }

        if let typeIdentifier = preferredFileType(provider) {
            return .file(
                try await prepareFileRepresentation(
                    from: provider,
                    typeIdentifier: typeIdentifier,
                    client: client
                )
            )
        }

        if provider.hasItemConformingToTypeIdentifier(UTType.plainText.identifier) {
            let value = try await loadItem(
                from: provider,
                typeIdentifier: UTType.plainText.identifier
            )
            guard let value, let text = sharedText(from: value) else {
                throw ShareLoadError.unsupportedAttachment
            }
            if let url = webURL(from: text) {
                return .url(url)
            }
            return .file(try prepareText(text, client: client))
        }

        if provider.hasItemConformingToTypeIdentifier(UTType.data.identifier) {
            return .file(
                try await prepareFileRepresentation(
                    from: provider,
                    typeIdentifier: UTType.data.identifier,
                    client: client
                )
            )
        }

        if let typeIdentifier = provider.registeredTypeIdentifiers.first {
            return .file(
                try await prepareFileRepresentation(
                    from: provider,
                    typeIdentifier: typeIdentifier,
                    client: client
                )
            )
        }
        throw ShareLoadError.missingAttachment
    }

    private func loadItem(
        from provider: NSItemProvider,
        typeIdentifier: String
    ) async throws -> NSSecureCoding? {
        return try await withCheckedThrowingContinuation { continuation in
            provider.loadItem(forTypeIdentifier: typeIdentifier, options: nil) { value, error in
                if let error {
                    continuation.resume(throwing: error)
                    return
                }
                continuation.resume(returning: value)
            }
        }
    }

    private func prepareFileRepresentation(
        from provider: NSItemProvider,
        typeIdentifier: String,
        client: IngestClient
    ) async throws -> PreparedFileUpload {
        try await withCheckedThrowingContinuation { continuation in
            provider.loadFileRepresentation(forTypeIdentifier: typeIdentifier) { url, error in
                if let error {
                    continuation.resume(throwing: error)
                    return
                }
                guard let url else {
                    continuation.resume(throwing: ShareLoadError.missingAttachment)
                    return
                }
                do {
                    let filename = url.lastPathComponent.isEmpty
                        ? "share.bin"
                        : url.lastPathComponent
                    let contentType = UTType(filenameExtension: url.pathExtension)?
                        .preferredMIMEType
                        ?? UTType(typeIdentifier)?.preferredMIMEType
                        ?? "application/octet-stream"
                    let prepared = try client.prepareFileUpload(
                        fileURL: url,
                        filename: filename,
                        contentType: contentType
                    )
                    continuation.resume(returning: prepared)
                } catch {
                    continuation.resume(throwing: error)
                }
            }
        }
    }

    private func prepareText(_ text: String, client: IngestClient) throws -> PreparedFileUpload {
        let textURL = FileManager.default.temporaryDirectory
            .appendingPathComponent("trove-share-\(UUID().uuidString).txt")
        do {
            try Data(text.utf8).write(to: textURL, options: .atomic)
            let upload = try client.prepareFileUpload(
                fileURL: textURL,
                filename: "shared-text.txt",
                contentType: "text/plain"
            )
            removeTemporaryFile(at: textURL)
            return upload
        } catch {
            removeTemporaryFile(at: textURL)
            throw error
        }
    }

    private func preferredFileType(_ provider: NSItemProvider) -> String? {
        for type in [UTType.image, UTType.movie, UTType.fileURL] {
            if provider.hasItemConformingToTypeIdentifier(type.identifier) {
                return type.identifier
            }
        }
        return nil
    }

    private func sharedText(from value: NSSecureCoding) -> String? {
        if let text = value as? String {
            return text
        }
        if let data = value as? Data {
            return String(data: data, encoding: .utf8)
        }
        return nil
    }

    private func webURL(from value: NSSecureCoding) -> URL? {
        if let url = value as? URL {
            return webURL(from: url.absoluteString)
        }
        if let url = value as? NSURL {
            guard let absoluteString = url.absoluteString else { return nil }
            return webURL(from: absoluteString)
        }
        if let text = value as? String {
            return webURL(from: text)
        }
        return nil
    }

    private func webURL(from text: String) -> URL? {
        IngestClient.webURL(from: text)
    }

    private func removeTemporaryFile(at url: URL) {
        guard FileManager.default.fileExists(atPath: url.path) else { return }
        do {
            try FileManager.default.removeItem(at: url)
        } catch {
            NSLog("Could not remove temporary share file: %@", error.localizedDescription)
        }
    }
}

enum SharedItem {
    case file(PreparedFileUpload)
    case url(URL)
}

enum ShareLoadError: Error {
    case missingAttachment
    case unsupportedAttachment
}
