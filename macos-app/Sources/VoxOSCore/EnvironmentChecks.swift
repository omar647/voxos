import Foundation

/// Read-only setup checks for onboarding. Nothing here installs, pulls or starts anything: each failing check
/// carries the command for the user to run themselves.
public struct SetupCheck: Equatable, Identifiable, Sendable {
    public enum ID: Hashable, Sendable {
        case backendFolder, pythonVenv, ollamaInstalled, ollamaRunning, model
        /// One of the backend's own checks (`voxos doctor --json`), by its check id.
        case backend(String)
    }

    public let id: ID
    public let title: String
    public let ok: Bool
    public let detail: String
    /// What to run in a terminal to fix it (shown with a Copy button; the app never runs it).
    public let fixCommand: String?
}

public struct EnvironmentProbe {
    public var fileExists: (String) -> Bool
    public var isExecutable: (String) -> Bool
    public var home: String

    public init(fileExists: @escaping (String) -> Bool = { FileManager.default.fileExists(atPath: $0) },
                isExecutable: @escaping (String) -> Bool = { FileManager.default.isExecutableFile(atPath: $0) },
                home: String = NSHomeDirectory()) {
        self.fileExists = fileExists
        self.isExecutable = isExecutable
        self.home = home
    }

    public static let ollamaLocations = ["/opt/homebrew/bin/ollama", "/usr/local/bin/ollama",
                                         "/Applications/Ollama.app/Contents/Resources/ollama"]
    public static let tagsURL = URL(string: "http://127.0.0.1:11434/api/tags")!

    public func backendChecks(backendPath: String) -> [SetupCheck] {
        let root = BackendCommand.expand(backendPath)
        let q = Self.shellQuote(root.isEmpty ? "~/Desktop/voxos" : root)
        let launcher = (root as NSString).appendingPathComponent("voxos")
        let folderOK = !root.isEmpty && fileExists(launcher)
        let folder = SetupCheck(id: .backendFolder, title: "VoxOS folder", ok: folderOK,
                                detail: folderOK ? root : (root.isEmpty ? "Not set. Choose the folder that holds the voxos launcher."
                                                                        : "No voxos launcher in \(root)."),
                                fixCommand: folderOK ? nil : "git clone <your VoxOS repository> \(q)")
        let python = (root as NSString).appendingPathComponent(".venv/bin/python")
        let venvOK = folderOK && isExecutable(python)
        let venv = SetupCheck(id: .pythonVenv, title: "Python environment (.venv)", ok: venvOK,
                              detail: venvOK ? python : "No .venv/bin/python in the VoxOS folder.",
                              fixCommand: venvOK ? nil : "cd \(q) && uv venv --python 3.12 .venv && uv pip install --python .venv/bin/python -e '.[dev]'")
        return [folder, venv]
    }

    public func ollamaInstalledCheck() -> SetupCheck {
        let found = Self.ollamaLocations.first(where: isExecutable)
        return SetupCheck(id: .ollamaInstalled, title: "Ollama installed", ok: found != nil,
                          detail: found ?? "Not found. Needed for the local planner (not for rules-only).",
                          fixCommand: found == nil ? "brew install ollama   # or download it from ollama.com" : nil)
    }

    /// `tagsJSON` is the body of GET /api/tags, or nil when Ollama didn't answer.
    public func ollamaChecks(tagsJSON: Data?, model: String) -> [SetupCheck] {
        let running = SetupCheck(id: .ollamaRunning, title: "Ollama running", ok: tagsJSON != nil,
                                 detail: tagsJSON != nil ? "Answering on localhost:11434" : "Not answering on localhost:11434.",
                                 fixCommand: tagsJSON == nil ? "ollama serve   # or open the Ollama app" : nil)
        let names = tagsJSON.map(Self.modelNames) ?? []
        let have = Self.hasModel(model, in: names) || manifestExists(model)
        let modelCheck = SetupCheck(id: .model, title: "Model \(model)", ok: have,
                                    detail: have ? "Present" : (names.isEmpty ? "Not found." : "Installed: \(names.joined(separator: ", "))"),
                                    fixCommand: have ? nil : "ollama pull \(model)")
        return [running, modelCheck]
    }

    public static func modelNames(_ json: Data) -> [String] {
        struct Tags: Decodable {
            struct Model: Decodable { let name: String }
            let models: [Model]?
        }
        return ((try? JSONDecoder().decode(Tags.self, from: json))?.models ?? []).map(\.name)
    }

    /// "qwen2.5:7b" matches "qwen2.5:7b"; a name without a tag matches ":latest".
    public static func hasModel(_ want: String, in names: [String]) -> Bool {
        let norm: (String) -> String = { $0.contains(":") ? $0 : $0 + ":latest" }
        return names.map(norm).contains(norm(want))
    }

    /// Ollama's on-disk manifest, so a pulled model shows as present even while Ollama isn't running.
    public func manifestExists(_ model: String) -> Bool {
        let parts = model.split(separator: ":", maxSplits: 1).map(String.init)
        guard let name = parts.first, !name.isEmpty, !name.contains("/") else { return false }
        let tag = parts.count > 1 ? parts[1] : "latest"
        let path = (home as NSString).appendingPathComponent(".ollama/models/manifests/registry.ollama.ai/library/\(name)/\(tag)")
        return fileExists(path)
    }

    public static func shellQuote(_ s: String) -> String {
        s.allSatisfy({ $0.isLetter || $0.isNumber || "/._-~+".contains($0) }) ? s
            : "'" + s.replacingOccurrences(of: "'", with: "'\\''") + "'"
    }
}

/// The privacy permissions VoxOS needs, and the System Settings pane for each.
public enum PermissionKind: String, CaseIterable, Identifiable, Sendable {
    case microphone, accessibility, screenRecording, automation

    public var id: String { rawValue }

    public var title: String {
        switch self {
        case .microphone: return "Microphone"
        case .accessibility: return "Accessibility"
        case .screenRecording: return "Screen Recording"
        case .automation: return "Automation"
        }
    }

    public var why: String {
        switch self {
        case .microphone: return "To hear your requests. Speech is transcribed on this Mac."
        case .accessibility: return "To read and press buttons, menus and fields in other apps."
        case .screenRecording: return "For screen vision in games and canvas apps (look / click_text). Optional."
        case .automation: return "To control apps such as Notes, Mail, Safari and System Events through AppleScript. macOS asks once per app."
        }
    }

    /// Opens Privacy & Security at the right list.
    public var settingsURL: URL {
        let anchor: String
        switch self {
        case .microphone: anchor = "Privacy_Microphone"
        case .accessibility: anchor = "Privacy_Accessibility"
        case .screenRecording: anchor = "Privacy_ScreenCapture"
        case .automation: anchor = "Privacy_Automation"
        }
        return URL(string: "x-apple.systempreferences:com.apple.preference.security?\(anchor)")!
    }

    public var required: Bool { self != .screenRecording }
}

public enum PermissionState: String, Equatable, Sendable {
    case granted, denied, notDetermined, unknown

    public var label: String {
        switch self {
        case .granted: return "Granted"
        case .denied: return "Not granted"
        case .notDetermined: return "Not asked yet"
        case .unknown: return "Unknown"
        }
    }
}
