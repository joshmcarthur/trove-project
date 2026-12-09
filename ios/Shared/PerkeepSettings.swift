import Foundation
import Security

enum PerkeepSettings {
    static let appGroup = "group.com.joshmcarthur.trove"
    static let originKey = "perkeepOrigin"
    static let usernameKey = "perkeepUsername"
    static let deviceNameKey = "deviceName"
    static let passwordService = "com.joshmcarthur.trove.perkeep"
    static let passwordAccount = "owner-password"

    static var store: UserDefaults {
        UserDefaults(suiteName: appGroup) ?? .standard
    }

    static var config: PerkeepConfig {
        store.removeObject(forKey: "ingestBaseURL")
        store.removeObject(forKey: "ingestToken")
        return PerkeepConfig(
            origin: store.string(forKey: originKey) ?? "",
            username: store.string(forKey: usernameKey) ?? "",
            password: readPassword() ?? ""
        )
    }

    static var deviceName: String {
        (store.string(forKey: deviceNameKey) ?? "")
            .trimmingCharacters(in: .whitespacesAndNewlines)
    }

    static func save(_ config: PerkeepConfig) throws {
        guard config.isReady else { throw PerkeepError.notConfigured }
        store.set(config.origin, forKey: originKey)
        store.set(config.username, forKey: usernameKey)
        try writePassword(config.password)
    }

    private static func readPassword() -> String? {
        var query = baseQuery()
        query[kSecReturnData as String] = true
        query[kSecMatchLimit as String] = kSecMatchLimitOne
        var item: CFTypeRef?
        guard SecItemCopyMatching(query as CFDictionary, &item) == errSecSuccess,
              let data = item as? Data
        else { return nil }
        return String(data: data, encoding: .utf8)
    }

    private static func writePassword(_ password: String) throws {
        let data = Data(password.utf8)
        var query = baseQuery()
        let status = SecItemCopyMatching(query as CFDictionary, nil)
        if status == errSecSuccess {
            let update: [String: Any] = [kSecValueData as String: data]
            guard SecItemUpdate(query as CFDictionary, update as CFDictionary) == errSecSuccess
            else { throw PerkeepError.invalidResponse }
        } else {
            query[kSecValueData as String] = data
            query[kSecAttrAccessible as String] = kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly
            guard SecItemAdd(query as CFDictionary, nil) == errSecSuccess
            else { throw PerkeepError.invalidResponse }
        }
    }

    private static func baseQuery() -> [String: Any] {
        [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: passwordService,
            kSecAttrAccount as String: passwordAccount
        ]
    }
}
