import SwiftUI

struct ShareRootView: View {
    var loader: (IngestClient) async throws -> SharedItem
    var complete: () -> Void

    @State private var message = "Sending to Trove…"
    @State private var finished = false

    var body: some View {
        VStack(spacing: 16) {
            Text(message)
                .multilineTextAlignment(.center)
                .padding()
            if finished {
                Button("Done", action: complete)
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .task { await send() }
    }

    private func send() async {
        let config = IngestSettings.config
        guard config.isReady else {
            message = "Open Trove and paste the URL and token first."
            finished = true
            return
        }
        let client = IngestClient(config: config)
        do {
            let item = try await loader(client)
            let response: IngestResponse
            switch item {
            case .file(let upload):
                response = try await client.upload(prepared: upload)
            case .url(let url):
                response = try await client.ingest(url: url)
            }
            message = "Posted as \(response.type)."
        } catch IngestError.httpStatus(let status) {
            message = "Trove returned \(status)."
        } catch {
            message = "Could not send this share."
        }
        finished = true
    }
}
