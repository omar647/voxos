import Foundation

/// "Clear my data" in Settings: the backend's own `voxos privacy` (src/voxos/core/retention.py), so the app clears
/// exactly the stores the backend keeps (session lines, the audit log, the retrain log, the one-shot context,
/// mic-test recordings, the self-check report, taught skills) with its rules (~/.voxos/locked is never touched).
public enum PrivacyCommand {
    public enum Action: Equatable, Sendable {
        case show               // what is stored, and for how long
        case previewClearAll    // what clearing everything would remove (deletes nothing)
        case clearAll           // delete it

        var arguments: [String] {
            switch self {
            case .show: return ["privacy", "show"]
            case .previewClearAll: return ["privacy", "clear", "--all"]
            case .clearAll: return ["privacy", "clear", "--all", "--yes"]
            }
        }
    }

    public static func command(_ action: Action, backendPath: String,
                               baseEnvironment: [String: String] = ProcessInfo.processInfo.environment,
                               fileExists: (String) -> Bool = { FileManager.default.isExecutableFile(atPath: $0) })
        throws -> BackendCommand {
        // the backend's stores are relative to its folder (logs/sessions, logs/audit): run it there
        try OneShotCommand.make(arguments: action.arguments, backendPath: backendPath,
                                baseEnvironment: baseEnvironment, fileExists: fileExists)
    }

    /// Runs a short command to completion and returns its exit status and output (stdout then stderr). Killed after
    /// `timeout` seconds. Call it off the main thread.
    public static func run(_ cmd: BackendCommand, timeout: TimeInterval = 60) -> (status: Int32, output: String) {
        let r = OneShotCommand.run(cmd, timeout: timeout)
        return (r.status, (r.stdout + r.stderr).trimmingCharacters(in: .whitespacesAndNewlines))
    }
}
