import Foundation

/// The exact process the app starts for "Start listening": `<backend>/voxos listen --backend mac ...`.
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

    /// Builds the listen command. `baseEnvironment` is the app's own environment (passed in for tests).
    public static func listen(settings: AppSettings, baseEnvironment: [String: String] = ProcessInfo.processInfo.environment,
                              fileExists: (String) -> Bool = { FileManager.default.isExecutableFile(atPath: $0) })
        throws -> BackendCommand {
        let root = expand(settings.backendPath.trimmingCharacters(in: .whitespacesAndNewlines))
        guard !root.isEmpty else { throw BuildError.noBackendPath }
        let launcher = (root as NSString).appendingPathComponent("voxos")
        guard fileExists(launcher) else { throw BuildError.launcherMissing(launcher) }

        // The policy is never passed: the backend's default ("normal") confirms dangerous actions by voice and never
        // runs blocked ones. The app has no way to turn confirmations off (no --policy yolo).
        var args = ["listen", "--backend", "mac", "--planner", settings.planner.rawValue]
        if settings.pushToTalk {
            args.append("--ptt")        // the backend toggles recording on each newline on stdin
        } else if !settings.wakeWord {
            args.append("--no-wake")
        }

        var env = baseEnvironment
        env["NO_COLOR"] = "1"               // plain text: the app parses the lines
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
