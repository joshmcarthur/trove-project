import SwiftUI

struct SettingsView: View {
    @State private var origin: String
    @State private var username: String
    @State private var password: String
    @State private var saved = false
    @State private var errorMessage: String?

    init(config: PerkeepConfig = PerkeepSettings.config) {
        _origin = State(initialValue: config.origin)
        _username = State(initialValue: config.username)
        _password = State(initialValue: config.password)
    }

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    TextField("https://perkeep.example.ts.net", text: $origin)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                        .keyboardType(.URL)
                    TextField("Owner username", text: $username)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                    SecureField("Owner password", text: $password)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                } header: {
                    Text("Perkeep")
                } footer: {
                    Text("The password stays in Keychain. Shares go directly to Perkeep.")
                }
                Button("Save") {
                    do {
                        try PerkeepSettings.save(PerkeepConfig(
                            origin: origin,
                            username: username,
                            password: password
                        ))
                        let client = PerkeepClient(config: PerkeepSettings.config)
                        Task {
                            do {
                                _ = try await client.testConnection()
                                saved = true
                                errorMessage = nil
                            } catch {
                                saved = false
                                errorMessage = error.localizedDescription
                            }
                        }
                        errorMessage = nil
                    } catch {
                        saved = false
                        errorMessage = error.localizedDescription
                    }
                }
                .disabled(!PerkeepConfig(
                    origin: origin,
                    username: username,
                    password: password
                ).isReady)
                if saved { Text("Saved.") }
                if let errorMessage {
                    Text(errorMessage).foregroundStyle(.red)
                }
            }
            .navigationTitle("Trove")
        }
    }
}
