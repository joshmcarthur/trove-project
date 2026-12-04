import SwiftUI

@main
struct TroveApp: App {
    @State private var config = PerkeepSettings.config

    var body: some Scene {
        WindowGroup {
            TabView {
                PerkeepView(config: config)
                    .tabItem {
                        Label("Perkeep", systemImage: "globe")
                    }

                SettingsView(config: $config)
                    .tabItem {
                        Label("Config", systemImage: "gearshape")
                    }
            }
        }
    }
}
