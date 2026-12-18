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
        let root = BackendCommand.expand(backendPath.trimmingCharacters(in: .whitespacesAndNewlines))
        guard !root.isEmpty else { throw BackendCommand.BuildError.noBackendPath }
        let launcher = (root as NSString).appendingPathComponent("voxos")
        guard fileExists(launcher) else { throw BackendCommand.BuildError.launcherMissing(launcher) }
        var env = baseEnvironment
        env["NO_COLOR"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        env["PATH"] = BackendCommand.mergedPath(env["PATH"])
        // the backend's stores are relative to its folder (logs/sessions, logs/audit): run it there
        return BackendCommand(executable: launcher, arguments: action.arguments, workingDirectory: root, environment: env)
    }

    /// Runs a short command to completion and returns its exit status and output (stdout then stderr). Killed after
    /// `timeout` seconds. Call it off the main thread.
    public static func run(_ cmd: BackendCommand, timeout: TimeInterval = 60) -> (status: Int32, output: String) {
        let p = Process()
        p.executableURL = URL(fileURLWithPath: cmd.executable)
        p.arguments = cmd.arguments
        p.currentDirectoryURL = URL(fileURLWithPath: cmd.workingDirectory)
        p.environment = cmd.environment
        let out = Pipe(), err = Pipe()
        p.standardOutput = out
        p.standardError = err
        p.standardInput = FileHandle.nullDevice
        let box = OutputBox()
        let group = DispatchGroup()
        for (pipe, isErr) in [(out, false), (err, true)] {
            group.enter()
            DispatchQueue.global(qos: .utility).async {
                box.set(pipe.fileHandleForReading.readDataToEndOfFile(), stderr: isErr)
                group.leave()
            }
        }
        do {
            try p.run()
        } catch {
            try? out.fileHandleForWriting.close()
            try? err.fileHandleForWriting.close()
            group.wait()
            return (-1, "could not run \(cmd.executable): \(error.localizedDescription)")
        }
        let deadline = Date().addingTimeInterval(timeout)
        while p.isRunning && Date() < deadline {
            usleep(20_000)
        }
        if p.isRunning {
            p.terminate()
            p.waitUntilExit()
        }
        group.wait()
        let text = box.text
        return (p.terminationStatus, text.trimmingCharacters(in: .whitespacesAndNewlines))
    }
}

private final class OutputBox: @unchecked Sendable {
    private let lock = NSLock()
    private var out = Data(), err = Data()

    func set(_ d: Data, stderr: Bool) {
        lock.lock()
        defer { lock.unlock() }
        if stderr { err = d } else { out = d }
    }

    var text: String {
        lock.lock()
        defer { lock.unlock() }
        return String(decoding: out, as: UTF8.self) + String(decoding: err, as: UTF8.self)
    }
}
