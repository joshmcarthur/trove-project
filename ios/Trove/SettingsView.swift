import SwiftUI

struct SettingsView: View {
    @Binding private var config: PerkeepConfig
    @State private var origin: String
    @State private var username: String
    @State private var password: String
    @AppStorage(PerkeepSettings.deviceNameKey, store: PerkeepSettings.store)
    private var deviceName = ""
    @State private var saved = false
    @State private var errorMessage: String?

    init(config: Binding<PerkeepConfig>) {
        _config = config
        _origin = State(initialValue: config.wrappedValue.origin)
        _username = State(initialValue: config.wrappedValue.username)
        _password = State(initialValue: config.wrappedValue.password)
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
                Section {
                    TextField("Device name", text: $deviceName)
                } header: {
                    Text("Shortcuts")
                } footer: {
                    Text("Saved as you type. Recorded as the device claim on Shortcuts captures. Leave empty to omit it.")
                }
                Button("Save") {
                    do {
                        let updatedConfig = PerkeepConfig(
                            origin: origin,
                            username: username,
                            password: password
                        )
                        try PerkeepSettings.save(updatedConfig)
                        config = updatedConfig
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
