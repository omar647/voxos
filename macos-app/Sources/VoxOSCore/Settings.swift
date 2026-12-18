import Foundation

/// Which planner `voxos listen` uses (`--planner`). Mirrors the choices in src/voxos/cli.py.
public enum Planner: String, CaseIterable, Codable, Identifiable, Sendable {
    case auto, rules, ollama, claude

    public var id: String { rawValue }

    public var title: String {
        switch self {
        case .auto: return "Auto (local model, then LLM when needed)"
        case .rules: return "Rules only (no LLM, fastest)"
        case .ollama: return "Local LLM (Ollama)"
        case .claude: return "Claude (needs ANTHROPIC_API_KEY)"
        }
    }
}

/// Everything the user can change. Stored as one JSON blob in UserDefaults so it versions cleanly.
public struct AppSettings: Codable, Equatable, Sendable {
    /// The VoxOS checkout: the folder holding the `voxos` launcher and `.venv`.
    public var backendPath: String
    public var planner: Planner
    /// Push-to-talk: hold the hotkey to talk (the backend runs with `--ptt`). Off: the wake word / always-on loop.
    public var pushToTalk: Bool
    public var hotkey: String
    /// Require "Vox, ..." before each request (off adds `--no-wake`). Ignored with push-to-talk.
    public var wakeWord: Bool
    public var ollamaModel: String
    public var onboardingComplete: Bool
    /// A Keychain service holding the Claude API key (a generic password). Empty: none. The app and the backend only
    /// read it; the user stores it with `security add-generic-password -s <service> -a "$USER" -w`.
    public var apiKeyKeychainService: String

    public static let defaultHotkey = "ctrl+option+space"
    public static let defaultOllamaModel = "qwen2.5:7b"

    public init(backendPath: String = "", planner: Planner = .auto, pushToTalk: Bool = false,
                hotkey: String = AppSettings.defaultHotkey, wakeWord: Bool = true,
                ollamaModel: String = AppSettings.defaultOllamaModel, onboardingComplete: Bool = false,
                apiKeyKeychainService: String = "") {
        self.backendPath = backendPath
        self.planner = planner
        self.pushToTalk = pushToTalk
        self.hotkey = hotkey
        self.wakeWord = wakeWord
        self.ollamaModel = ollamaModel
        self.onboardingComplete = onboardingComplete
        self.apiKeyKeychainService = apiKeyKeychainService
    }

    // Decode field by field with defaults, so settings saved by an older build (missing keys) still load.
    private enum CodingKeys: String, CodingKey {
        case backendPath, planner, pushToTalk, hotkey, wakeWord, ollamaModel, onboardingComplete, apiKeyKeychainService
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        let d = AppSettings()
        backendPath = try c.decodeIfPresent(String.self, forKey: .backendPath) ?? d.backendPath
        planner = (try? c.decodeIfPresent(Planner.self, forKey: .planner)) ?? d.planner
        pushToTalk = try c.decodeIfPresent(Bool.self, forKey: .pushToTalk) ?? d.pushToTalk
        hotkey = try c.decodeIfPresent(String.self, forKey: .hotkey) ?? d.hotkey
        wakeWord = try c.decodeIfPresent(Bool.self, forKey: .wakeWord) ?? d.wakeWord
        ollamaModel = try c.decodeIfPresent(String.self, forKey: .ollamaModel) ?? d.ollamaModel
        onboardingComplete = try c.decodeIfPresent(Bool.self, forKey: .onboardingComplete) ?? d.onboardingComplete
        apiKeyKeychainService = try c.decodeIfPresent(String.self, forKey: .apiKeyKeychainService)
            ?? d.apiKeyKeychainService
    }
}

/// Loads and saves AppSettings. The UserDefaults suite is injectable so tests use a throwaway one.
public final class SettingsStore {
    public static let key = "VoxOSSettings.v1"
    private let defaults: UserDefaults

    public init(defaults: UserDefaults = .standard) {
        self.defaults = defaults
    }

    /// Saved settings, or defaults with the backend path guessed from the usual checkout locations.
    public func load(fileExists: (String) -> Bool = { FileManager.default.fileExists(atPath: $0) },
                     home: String = NSHomeDirectory()) -> AppSettings {
        if let data = defaults.data(forKey: Self.key),
           let s = try? JSONDecoder().decode(AppSettings.self, from: data) {
            return s
        }
        var s = AppSettings()
        s.backendPath = BackendLocator.guess(home: home, fileExists: fileExists) ?? ""
        return s
    }

    public func save(_ settings: AppSettings) {
        if let data = try? JSONEncoder().encode(settings) {
            defaults.set(data, forKey: Self.key)
        }
    }

    public func reset() {
        defaults.removeObject(forKey: Self.key)
    }
}

/// Finds a VoxOS checkout without being told.
public enum BackendLocator {
    public static func candidates(home: String) -> [String] {
        ["Desktop/voxos", "voxos", "Developer/voxos", "Projects/voxos", "src/voxos", "code/voxos"]
            .map { (home as NSString).appendingPathComponent($0) }
    }

    public static func guess(home: String, fileExists: (String) -> Bool) -> String? {
        candidates(home: home).first { fileExists(($0 as NSString).appendingPathComponent("voxos")) }
    }
}
