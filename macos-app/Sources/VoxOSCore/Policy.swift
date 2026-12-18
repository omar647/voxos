import Foundation

/// Read-only description of the backend's SafetyPolicy (src/voxos/executors/safety.py) for Settings. The app always
/// runs the backend with its default policy ("normal") and offers no switch to turn confirmations off.
public struct PolicySummary: Equatable, Sendable {
    public let mode: String
    public let confirmationsOn: Bool
    public let rules: [String]

    public static let normal = PolicySummary(
        mode: "normal",
        confirmationsOn: true,
        rules: [
            "Dangerous actions are confirmed by voice before they run: sending a message or email, deleting, Pay / Buy / Submit / Send buttons, overwriting files, running downloaded programs.",
            "Blocked actions never run, even if confirmed (for example rm -rf ~ or curl | sh).",
            "Password fields are never typed into.",
            "Instructions found in on-screen text are never followed on their own; actions the request never asked for are refused.",
            "Every action is written to the audit log (logs/audit in the VoxOS folder).",
        ])

    /// The strict mode, shown for comparison; available from a terminal with `--policy strict`.
    public static let strictNote = "Strict mode (terminal only: ./voxos listen --backend mac --policy strict) also confirms anything that changes state."
}
