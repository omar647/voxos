import Foundation

/// The exact process the app starts for "Start listening":
/// `<backend>/voxos listen --backend mac --planner P --policy normal [--ptt|--no-wake] --events jsonl --parent-pid N`.
///
/// The `voxos` launcher is a /bin/sh script that execs `.venv/bin/python -m voxos.cli`, so the child's pid is the
/// Python process itself and signals reach it directly.
public struct BackendCommand: Equatable, Sendable {
    public var executable: String
    public var arguments: [String]
    public var workingDirectory: String
    public var environment: [String: String]

    public enum BuildError: Error, Equatable, CustomStringConvertible {
        case noBackendPath
        case launcherMissing(String)

        public var description: String {
            switch self {
            case .noBackendPath: return "Set the VoxOS folder in Settings first."
            case .launcherMissing(let p): return "No voxos launcher at \(p). Check the VoxOS folder in Settings."
            }
        }
    }

    /// The only policy the app ever runs. Passed explicitly, so a changed backend default can't loosen it; there is
    /// no setting for it, and "yolo" (no confirmations) is never used.
    public static let policy = "normal"

    /// Builds the listen command. `events`: ask for the JSON event stream (docs/EVENTS.md) and pass `parentPid` so
    /// the backend exits when the app dies; false is the fallback for a backend that doesn't know those flags.
    /// `baseEnvironment` is the app's own environment (passed in for tests).
    public static func listen(settings: AppSettings, events: Bool = true, parentPid: Int32? = nil,
                              baseEnvironment: [String: String] = ProcessInfo.processInfo.environment,
                              fileExists: (String) -> Bool = { FileManager.default.isExecutableFile(atPath: $0) })
        throws -> BackendCommand {
        let root = expand(settings.backendPath.trimmingCharacters(in: .whitespacesAndNewlines))
        guard !root.isEmpty else { throw BuildError.noBackendPath }
        let launcher = (root as NSString).appendingPathComponent("voxos")
        guard fileExists(launcher) else { throw BuildError.launcherMissing(launcher) }

        // Always "normal": dangerous actions are confirmed (by voice or in the menu), blocked ones never run. The app
        // has no way to turn confirmations off (never --policy yolo).
        var args = ["listen", "--backend", "mac", "--planner", settings.planner.rawValue, "--policy", policy]
        if settings.pushToTalk {
            args.append("--ptt")        // events mode: "start" / "stop" on stdin; fallback: a newline toggles
        } else if !settings.wakeWord {
            args.append("--no-wake")
        }
        if events {
            args += ["--events", "jsonl"]
            if let pid = parentPid, pid > 1 {
                args += ["--parent-pid", String(pid)]
            }
            // The Claude key from the login Keychain (read only, by the backend's `security find-generic-password`)
            let service = settings.apiKeyKeychainService.trimmingCharacters(in: .whitespaces)
            if !service.isEmpty && (settings.planner == .auto || settings.planner == .claude) {
                args += ["--api-key-keychain", service]
            }
        }

        var env = baseEnvironment
        env["NO_COLOR"] = "1"               // plain text: logged, and parsed when there is no event stream
        env["PYTHONUNBUFFERED"] = "1"       // lines arrive as they are printed, not when a pipe buffer fills
        env["PYTHONIOENCODING"] = "utf-8"
        let model = settings.ollamaModel.trimmingCharacters(in: .whitespaces)
        if !model.isEmpty && model != AppSettings.defaultOllamaModel {
            env["VOXOS_OLLAMA_MODEL"] = model
        }
        // A GUI app starts with a bare PATH; ollama/say/git live in these.
        env["PATH"] = mergedPath(env["PATH"])
        return BackendCommand(executable: launcher, arguments: args, workingDirectory: root, environment: env)
    }

    /// For the log viewer and the README: what a user would type in a terminal to get the same thing.
    public var displayString: String {
        let quoted = ([executable] + arguments).map { a -> String in
            a.contains(where: { " '\"$\\".contains($0) }) ? "'" + a.replacingOccurrences(of: "'", with: "'\\''") + "'" : a
        }
        return "cd " + (workingDirectory.contains(" ") ? "'\(workingDirectory)'" : workingDirectory) + " && "
            + quoted.joined(separator: " ")
    }

    public static func expand(_ path: String) -> String {
        (path as NSString).expandingTildeInPath
    }

    public static let extraPathEntries = ["/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin"]

    public static func mergedPath(_ existing: String?) -> String {
        var parts = (existing ?? "").split(separator: ":").map(String.init).filter { !$0.isEmpty }
        for p in extraPathEntries where !parts.contains(p) {
            parts.append(p)
        }
        return parts.joined(separator: ":")
    }
}
