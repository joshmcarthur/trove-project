import SwiftUI
import WebKit

private func effectivePort(_ url: URL) -> Int {
    if let port = url.port {
        return port
    }
    return url.scheme?.lowercased() == "https" ? 443 : 80
}

struct PerkeepView: View {
    let config: PerkeepConfig

    var body: some View {
        NavigationStack {
            if config.isReady {
                PerkeepWebView(config: config)
                    .navigationTitle("Perkeep")
                    .navigationBarTitleDisplayMode(.inline)
            } else {
                ContentUnavailableView(
                    "Perkeep is not configured",
                    systemImage: "globe",
                    description: Text("Open Config to set the Perkeep origin and owner credentials.")
                )
            }
        }
    }
}

private struct PerkeepWebView: UIViewRepresentable {
    let config: PerkeepConfig

    func makeCoordinator() -> Coordinator {
        Coordinator(config: config)
    }

    func makeUIView(context: Context) -> WKWebView {
        let preferences = WKPreferences()
        preferences.isElementFullscreenEnabled = true

        let configuration = WKWebViewConfiguration()
        configuration.preferences = preferences

        let webView = WKWebView(frame: .zero, configuration: configuration)
        webView.navigationDelegate = context.coordinator
        webView.allowsBackForwardNavigationGestures = true
        loadOrigin(in: webView)
        context.coordinator.lastLoadedConfig = config
        return webView
    }

    func updateUIView(_ webView: WKWebView, context: Context) {
        context.coordinator.config = config
        if context.coordinator.lastLoadedConfig != config {
            loadOrigin(in: webView)
            context.coordinator.lastLoadedConfig = config
        }
    }

    private func loadOrigin(in webView: WKWebView) {
        guard let origin = config.originURL else { return }
        var request = URLRequest(url: origin)
        let credential = "\(config.username):\(config.password)"
        request.setValue(
            "Basic \(Data(credential.utf8).base64EncodedString())",
            forHTTPHeaderField: "Authorization"
        )
        webView.load(request)
    }

    final class Coordinator: NSObject, WKNavigationDelegate {
        var config: PerkeepConfig
        var lastLoadedConfig: PerkeepConfig?

        init(config: PerkeepConfig) {
            self.config = config
        }

        func webView(
            _ webView: WKWebView,
            decidePolicyFor navigationAction: WKNavigationAction,
            decisionHandler: @escaping (WKNavigationActionPolicy) -> Void
        ) {
            guard let origin = config.originURL,
                  let destination = navigationAction.request.url,
                  destination.scheme?.lowercased() == origin.scheme?.lowercased(),
                  destination.host?.lowercased() == origin.host?.lowercased(),
                  effectivePort(destination) == effectivePort(origin)
            else {
                decisionHandler(.cancel)
                return
            }
            decisionHandler(.allow)
        }

        func webView(
            _ webView: WKWebView,
            didReceive challenge: URLAuthenticationChallenge,
            completionHandler: @escaping (URLSession.AuthChallengeDisposition, URLCredential?) -> Void
        ) {
            guard let origin = config.originURL,
                  challenge.protectionSpace.host.lowercased() == origin.host?.lowercased(),
                  challenge.protectionSpace.port == effectivePort(origin)
            else {
                completionHandler(.performDefaultHandling, nil)
                return
            }

            if challenge.protectionSpace.authenticationMethod
                == NSURLAuthenticationMethodHTTPBasic
                || challenge.protectionSpace.authenticationMethod
                == NSURLAuthenticationMethodHTTPDigest
            {
                completionHandler(
                    .useCredential,
                    URLCredential(
                        user: config.username,
                        password: config.password,
                        persistence: .forSession
                    )
                )
            } else {
                completionHandler(.performDefaultHandling, nil)
            }
        }
    }
}
