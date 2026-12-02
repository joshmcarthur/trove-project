import SwiftUI

struct ShareRootView: View {
    var loader: (PerkeepClient) async throws -> SharedCaptureItem
    var complete: () -> Void

    @State private var message = "Sending to Perkeep…"
    @State private var refs: CaptureRefs?
    @State private var finished = false

    var body: some View {
        VStack(spacing: 16) {
            Text(message).multilineTextAlignment(.center).padding()
            if let refs {
                Text("Permanode: \(refs.permanodeRef)").font(.caption).textSelection(.enabled)
                if let fileRef = refs.fileRef {
                    Text("File: \(fileRef)").font(.caption).textSelection(.enabled)
                }
                if let contentRef = refs.contentRef {
                    Text("Content: \(contentRef)").font(.caption).textSelection(.enabled)
                }
            }
            if finished {
                Button("Done", action: complete)
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .task { await send() }
    }

    private func send() async {
        let config = PerkeepSettings.config
        guard config.isReady else {
            message = "Open Trove and configure the Perkeep origin and owner password."
            finished = true
            return
        }
        let client = PerkeepClient(config: config)
        do {
            let item = try await loader(client)
            let captureItem: SharedCaptureItem
            if case let .url(url) = item {
                captureItem = .file(try await URLCapture.fetch(url))
            } else {
                captureItem = item
            }
            let result = try await client.capture(captureItem)
            refs = result
            message = "Captured to Perkeep."
        } catch let error as PerkeepError {
            message = error.localizedDescription
        } catch {
            message = "Could not send this share."
        }
        finished = true
    }
}
