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

    private func loadSharedItem(client: PerkeepClient) async throws -> SharedCaptureItem {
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
            return .file(try await prepareCaptureFile(
                from: provider,
                typeIdentifier: typeIdentifier
            ))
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
            return .text(text, url: nil)
        }

        if provider.hasItemConformingToTypeIdentifier(UTType.data.identifier) {
            return .file(try await prepareCaptureFile(
                from: provider,
                typeIdentifier: UTType.data.identifier
            ))
        }

        if let typeIdentifier = provider.registeredTypeIdentifiers.first {
            return .file(try await prepareCaptureFile(
                from: provider,
                typeIdentifier: typeIdentifier
            ))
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

    private func prepareCaptureFile(
        from provider: NSItemProvider,
        typeIdentifier: String
    ) async throws -> CaptureFile {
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
                    let data = try Data(contentsOf: url)
                    guard !data.isEmpty else {
                        continuation.resume(throwing: PerkeepError.emptyFile)
                        return
                    }
                    continuation.resume(returning: CaptureFile(
                        data: data,
                        filename: filename,
                        contentType: contentType,
                        url: nil
                    ))
                } catch {
                    continuation.resume(throwing: error)
                }
            }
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
        PerkeepClient.webURL(from: text)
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

enum ShareLoadError: Error {
    case missingAttachment
    case unsupportedAttachment
}
