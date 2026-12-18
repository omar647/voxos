import Foundation

/// Decodes one stdout line of `voxos listen --events jsonl` (schema v1, docs/EVENTS.md in the VoxOS folder) into a
/// BackendEvent. Returns nil when the line isn't a schema event (then the app falls back to StatusParser), and
/// `.other` for an event it doesn't know (a newer schema version or a new type: ignored, as the schema asks).
public enum EventDecoder {
    public static let supportedVersion = 1

    public static func decode(_ line: String) -> BackendEvent? {
        let t = line.trimmingCharacters(in: .whitespacesAndNewlines)
        guard t.hasPrefix("{"), let data = t.data(using: .utf8),
              let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let v = obj["v"] as? Int, let type = obj["type"] as? String else {
            return nil
        }
        guard v <= supportedVersion else { return .other(t) }
        func str(_ k: String) -> String { obj[k] as? String ?? "" }
        func int(_ k: String) -> Int { (obj[k] as? NSNumber)?.intValue ?? 0 }
        func bool(_ k: String) -> Bool { (obj[k] as? NSNumber)?.boolValue ?? false }

        switch type {
        case "hello":
            return .hello
        case "state":
            switch str("state") {
            case "loading": return .loading(str("what"))
            case "idle": return .status(.ready, step: nil)
            case "listening": return .status(.listening, step: nil)
            case "thinking": return .status(.thinking, step: nil)
            case "acting": return .status(.acting, step: obj["step"] as? String)
            case "confirming": return .status(.confirming, step: nil)
            case "asking": return .status(.asking, step: nil)
            case "stopped": return .status(.stopped, step: nil)
            default: return .other(t)
            }
        case "planner":
            return .planner(ok: bool("ok"), reason: str("reason"))
        case "ptt":
            return .pttChanged(bool("held"))
        case "transcript":
            return .transcript(str("text"), (obj["confidence"] as? NSNumber)?.doubleValue)
        case "ignored":
            return .ignored("(ignored \(str("text")): \(str("reason")))")
        case "plan":
            return .plan(str("source"))
        case "step":
            let outcome: StepOutcome = bool("skipped") ? .skipped : (bool("ok") ? .ok : .failed)
            let detail = (obj["error"] as? String) ?? (obj["output"] as? String) ?? ""
            return .step(tool: str("tool"), outcome: outcome, detail: detail)
        case "confirm":
            return .confirm(id: int("id"), question: str("question"))
        case "confirm_answer":
            return .confirmAnswered(id: int("id"), yes: bool("yes"))
        case "ask":
            return .ask(id: int("id"), question: str("question"))
        case "answer":
            return .answered(id: int("id"))
        case "reply":
            return .reply(str("text"), done: bool("done"))
        case "error":
            return .warning(str("message"))
        case "cancel":
            return .warning("[cancel] \(str("text"))")
        case "exit":
            return .exit(str("reason"))
        default:                    // queued, note, and types added later
            return .other(t)
        }
    }

    /// The text the log viewer shows for an event line (the human-readable lines arrive on stderr in events mode,
    /// so most events need no log line of their own). nil: don't log it.
    public static func logText(_ event: BackendEvent) -> String? {
        switch event {
        case .warning(let w): return "[event] error: \(w)"
        case .planner(let ok, let reason): return ok ? nil : "[event] planner check failed: \(reason)"
        case .confirm(let id, let q): return "[event] confirm #\(id): \(q)"
        case .confirmAnswered(let id, let yes): return "[event] confirm #\(id): \(yes ? "yes" : "no")"
        case .ask(let id, let q): return "[event] question #\(id): \(q)"
        case .exit(let reason): return "[event] exit: \(reason)"
        default: return nil
        }
    }
}

/// What the app does with one output line of the backend.
public struct LineHandling: Equatable, Sendable {
    public var logText: String?         // nil: nothing to log
    public var isError: Bool
    /// argparse rejected --events: an older backend; restart without the event flags.
    public var rejectedEventFlags: Bool
}

extension BackendState {
    /// Applies one line: a schema event on stdout updates the state (and the human-readable lines, which then come
    /// on stderr, are only logged); without an event stream every line is parsed by StatusParser, as before.
    public mutating func consume(line: String, isStderr: Bool) -> LineHandling {
        if !isStderr, let event = EventDecoder.decode(line) {
            var isError = false
            if case .warning = event { isError = true }
            apply(event)
            return LineHandling(logText: EventDecoder.logText(event), isError: isError, rejectedEventFlags: false)
        }
        let plain = StatusParser.stripANSI(line)
        let rejected = isStderr && plain.contains("unrecognized arguments") && plain.contains("--events")
        let event = StatusParser.parse(line)
        var isError = false
        if case .warning = event { isError = true }
        if !eventsMode {
            apply(event)
        }
        return LineHandling(logText: plain, isError: isError || (isStderr && line.contains("Error")),
                            rejectedEventFlags: rejected)
    }
}
