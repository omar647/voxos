import Foundation

/// One-shot backend commands that answer with a single JSON object on stdout (../docs/CLI_JSON.md):
/// `voxos doctor --json` (onboarding shows the backend's own checks) and `voxos policy --json --policy normal`
/// (the Safety pane shows the policy the backend really runs). Both only read; neither prompts for a permission.
public enum BackendQuery: Equatable, Sendable {
    case doctor
    case policy

    public var arguments: [String] {
        switch self {
        case .doctor: return ["doctor", "--json"]
        // the app's only policy (BackendCommand.policy), asked for explicitly so the pane describes what listen runs
        case .policy: return ["policy", "--json", "--policy", BackendCommand.policy]
        }
    }

    /// Run in the VoxOS folder (the stores the doctor lists are relative to it), like `voxos privacy`.
    public static func command(_ query: BackendQuery, backendPath: String,
                               baseEnvironment: [String: String] = ProcessInfo.processInfo.environment,
                               fileExists: (String) -> Bool = { FileManager.default.isExecutableFile(atPath: $0) })
        throws -> BackendCommand {
        try OneShotCommand.make(arguments: query.arguments, backendPath: backendPath,
                                baseEnvironment: baseEnvironment, fileExists: fileExists)
    }
}

/// A short backend command run to completion (`voxos privacy`, `voxos doctor --json`, `voxos policy --json`).
public enum OneShotCommand {
    public static func make(arguments: [String], backendPath: String,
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
        return BackendCommand(executable: launcher, arguments: arguments, workingDirectory: root, environment: env)
    }

    /// Runs `cmd` to completion and returns its exit status, stdout and stderr separately. Killed after `timeout`
    /// seconds. Call it off the main thread.
    public static func run(_ cmd: BackendCommand, timeout: TimeInterval = 60)
        -> (status: Int32, stdout: String, stderr: String) {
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
            return (-1, "", "could not run \(cmd.executable): \(error.localizedDescription)")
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
        return (p.terminationStatus, box.stdout, box.stderr)
    }
}

final class OutputBox: @unchecked Sendable {
    private let lock = NSLock()
    private var out = Data(), err = Data()

    func set(_ d: Data, stderr: Bool) {
        lock.lock()
        defer { lock.unlock() }
        if stderr { err = d } else { out = d }
    }

    var stdout: String {
        lock.lock()
        defer { lock.unlock() }
        return String(decoding: out, as: UTF8.self)
    }

    var stderr: String {
        lock.lock()
        defer { lock.unlock() }
        return String(decoding: err, as: UTF8.self)
    }
}

public enum ReportError: Error, Equatable, CustomStringConvertible {
    case notJSON(String)
    case wrongSchema(String)
    case newerVersion(Int)

    public var description: String {
        switch self {
        case .notJSON(let s): return "the backend didn't answer with JSON (an older VoxOS?): \(s.prefix(200))"
        case .wrongSchema(let s): return "unexpected answer from the backend (schema \(s))"
        case .newerVersion(let v): return "the backend's answer is a newer format (v\(v)); update the app"
        }
    }
}

/// The last stdout line that starts with "{": the object (anything printed before it is ignored).
func lastJSONLine(_ stdout: String) -> Data? {
    stdout.split(whereSeparator: \.isNewline).last(where: { $0.first == "{" }).map { Data($0.utf8) }
}

private struct ReportHeader: Decodable {
    let v: Int
    let schema: String
}

private func decodeReport<T: Decodable>(_ type: T.Type, stdout: String, schema: String) throws -> T {
    guard let data = lastJSONLine(stdout), let h = try? JSONDecoder().decode(ReportHeader.self, from: data) else {
        throw ReportError.notJSON(stdout.trimmingCharacters(in: .whitespacesAndNewlines))
    }
    guard h.schema == schema else { throw ReportError.wrongSchema(h.schema) }
    guard h.v <= 1 else { throw ReportError.newerVersion(h.v) }
    do {
        return try JSONDecoder().decode(T.self, from: data)
    } catch {
        throw ReportError.notJSON("\(error)")
    }
}

/// `voxos doctor --json` (schema voxos.doctor v1). Unknown keys are ignored; optional ones may be missing.
public struct DoctorReport: Decodable, Equatable, Sendable {
    public struct Check: Decodable, Equatable, Identifiable, Sendable {
        public let id: String
        public let title: String
        public let kind: String
        public let ok: Bool
        public let required: Bool
        public let detail: String
        public let fix: String?
    }

    public struct Planner: Decodable, Equatable, Sendable {
        public let model: String
        public let source: String
        public let pinned: Bool
        public let digest: String?
        public let installed: Bool
        public let installedDigest: String?
        public let digestOk: Bool?

        enum CodingKeys: String, CodingKey {
            case model, source, pinned, digest, installed
            case installedDigest = "installed_digest"
            case digestOk = "digest_ok"
        }
    }

    public struct PathInfo: Decodable, Equatable, Sendable {
        public let path: String
        public let exists: Bool
    }

    public let ok: Bool
    public let checks: [Check]
    public let permissions: [String: String]
    public let inputDevice: String?
    public let planner: Planner?
    public let paths: [String: PathInfo]

    enum CodingKeys: String, CodingKey {
        case ok, checks, permissions, planner, paths
        case inputDevice = "input_device"
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        ok = try c.decode(Bool.self, forKey: .ok)
        checks = try c.decode([Check].self, forKey: .checks)
        permissions = (try? c.decodeIfPresent([String: String].self, forKey: .permissions)) ?? [:]
        inputDevice = try? c.decodeIfPresent(String.self, forKey: .inputDevice)
        planner = try? c.decodeIfPresent(Planner.self, forKey: .planner)
        paths = (try? c.decodeIfPresent([String: PathInfo].self, forKey: .paths)) ?? [:]
    }

    public static func decode(stdout: String) throws -> DoctorReport {
        try decodeReport(DoctorReport.self, stdout: stdout, schema: "voxos.doctor")
    }

    /// The checks onboarding shows under "The backend's checks": everything but the permissions (they have their
    /// own page, with live status from the app itself) and Ollama being up (the app's own "Ollama running" row).
    public var backendChecks: [Check] { checks.filter { $0.kind != "permission" && $0.id != "ollama" } }

    /// Every required backend check (permissions left out: the app checks those itself) passed.
    public var requiredBackendOK: Bool { backendChecks.filter(\.required).allSatisfy(\.ok) }

    /// The same checks as setup rows (an id per backend check, so a list can tell them apart).
    public var setupRows: [SetupCheck] {
        backendChecks.map {
            SetupCheck(id: .backend($0.id), title: $0.title + ($0.required ? "" : " (optional)"), ok: $0.ok,
                       detail: $0.detail, fixCommand: $0.fix)
        }
    }
}

/// `voxos policy --json` (schema voxos.policy v1).
public struct PolicyReport: Decodable, Equatable, Sendable {
    public struct Rule: Decodable, Equatable, Identifiable, Sendable {
        public let id: String
        public let decision: String
        public let applies: Bool
        public let text: String
    }

    public struct Tool: Decodable, Equatable, Sendable {
        public let tool: String
        public let baseRisk: String
        public let capability: String?
        public let granted: Bool
        public let confirmedAtBase: Bool

        enum CodingKeys: String, CodingKey {
            case tool, capability, granted
            case baseRisk = "base_risk"
            case confirmedAtBase = "confirmed_at_base"
        }
    }

    public struct Capabilities: Decodable, Equatable, Sendable {
        public let granted: [String]
        public let all: [String]
        public let words: [String: String]
    }

    public let mode: String
    public let modeText: String
    public let confirmFrom: String?
    public let capabilities: Capabilities
    public let maxActionsPerTurn: Int
    public let tools: [Tool]
    public let rules: [Rule]

    enum CodingKeys: String, CodingKey {
        case mode, capabilities, tools, rules
        case modeText = "mode_text"
        case confirmFrom = "confirm_from"
        case maxActionsPerTurn = "max_actions_per_turn"
    }

    public static func decode(stdout: String) throws -> PolicyReport {
        try decodeReport(PolicyReport.self, stdout: stdout, schema: "voxos.policy")
    }

    /// Confirmations are on when some risk level is confirmed (always, for the app's "normal").
    public var confirmationsOn: Bool { confirmFrom != nil }

    /// Tools whose every step waits for a yes, before their arguments are even looked at.
    public var alwaysConfirmed: [String] { tools.filter { $0.granted && $0.confirmedAtBase }.map(\.tool) }

    /// The rules in effect in this mode, as sentences for the Safety pane.
    public var ruleTexts: [String] { rules.filter(\.applies).map(\.text) }
}

extension PolicySummary {
    /// The Safety pane's summary from the backend's own answer (`voxos policy --json`).
    public init(report: PolicyReport) {
        self.init(mode: report.mode, confirmationsOn: report.confirmationsOn, rules: report.ruleTexts)
    }
}
