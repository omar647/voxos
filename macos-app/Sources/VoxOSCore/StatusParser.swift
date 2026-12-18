import Foundation

/// What the menu shows: what the backend is doing right now.
public enum BackendStatus: String, Equatable, Sendable {
    case stopped        // no child process
    case starting       // process up, loading the speech model / LLM
    case listening      // waiting for speech
    case ready          // push-to-talk: running, the talk key isn't held (events mode "idle")
    case thinking       // heard something; routing or waiting on the planner
    case acting         // running plan steps on the Mac
    case confirming     // a risky step waits for yes / no
    case asking         // VoxOS asked a question and waits for the answer
    case failed         // the process exited with an error

    public var title: String {
        switch self {
        case .stopped: return "Idle"
        case .starting: return "Starting..."
        case .listening: return "Listening"
        case .ready: return "Ready"
        case .thinking: return "Thinking"
        case .acting: return "Acting"
        case .confirming: return "Waiting for your OK"
        case .asking: return "Waiting for your answer"
        case .failed: return "Stopped with an error"
        }
    }

    /// SF Symbol for the menu-bar icon.
    public var symbol: String {
        switch self {
        case .stopped: return "mic.slash"
        case .starting: return "hourglass"
        case .listening: return "mic.fill"
        case .ready: return "mic"
        case .thinking: return "ellipsis.bubble"
        case .acting: return "bolt.fill"
        case .confirming: return "questionmark.circle"
        case .asking: return "questionmark.bubble"
        case .failed: return "exclamationmark.triangle"
        }
    }
}

/// What the backend did, from either source: a schema-v1 JSON event (`voxos listen --events jsonl`, docs/EVENTS.md;
/// decoded by EventDecoder) or, as a fallback for a backend without the event stream, one human-readable line
/// (StatusParser, the formats of Printer and cmd_listen in src/voxos/cli.py with NO_COLOR=1). Tests pin both.
public enum BackendEvent: Equatable, Sendable {
    case loading(String)                 // "Loading speech model...", "Speech model: ..."
    case ready                           // "Listening. Ctrl-C to quit. ..."
    case transcript(String, Double?)     // "heard> open safari (0.93)"
    case routing                         // "  router 2.1ms: ..." / "  escalate: ..."
    case plan(String)                    // "  plan [rules]"
    case step(tool: String, outcome: StepOutcome, detail: String)   // "    ok open_app (12ms) -> ..."
    case reply(String, done: Bool)       // "  > Opened Safari.  [done; total=5ms]"
    case pttChanged(Bool)                // "  [listening]" / "  [stopped]" (push-to-talk)
    case ignored(String)                 // "  (ignored 'x': no wake word)"
    case warning(String)                 // "  [error] ...", "  [cancel] ...", "  error: ...", tracebacks
    case planner(ok: Bool, reason: String)   // "[planner check failed: <reason>. Using ...]" / a "planner" event
    // event stream only
    case hello                           // the backend speaks the event schema
    case status(BackendStatus, step: String?)   // a "state" event
    case confirm(id: Int, question: String)
    case confirmAnswered(id: Int, yes: Bool)
    case ask(id: Int, question: String)
    case answered(id: Int)
    case exit(String)
    case other(String)
}

public enum StepOutcome: String, Equatable, Sendable {
    case ok, failed, skipped
}

public enum StatusParser {
    /// Removes ANSI colour codes, in case NO_COLOR is ignored somewhere.
    public static func stripANSI(_ s: String) -> String {
        s.replacingOccurrences(of: "\u{1B}\\[[0-9;?]*[A-Za-z]", with: "", options: .regularExpression)
    }

    public static func parse(_ raw: String) -> BackendEvent {
        let line = stripANSI(raw).replacingOccurrences(of: "\r", with: "")
        let t = line.trimmingCharacters(in: .whitespaces)

        if t.hasPrefix("heard> ") {
            var text = String(t.dropFirst("heard> ".count))
            var conf: Double?
            if let m = text.range(of: #" \((\d+(?:\.\d+)?)\)$"#, options: .regularExpression) {
                conf = Double(text[m].dropFirst(2).dropLast())
                text = String(text[..<m.lowerBound])
            }
            return .transcript(text, conf)
        }
        if t.hasPrefix("> ") {
            var body = String(t.dropFirst(2))
            var done = true
            // "<reply>  [done; total=5ms]" or "[not done; ...]"
            if let r = body.range(of: #"\s+\[(done|not done)(;[^\]]*)?\]$"#, options: .regularExpression) {
                done = !body[r].contains("not done")
                body = String(body[..<r.lowerBound])
            }
            return .reply(body, done: done)
        }
        if t.hasPrefix("Listening.") { return .ready }
        if t.hasPrefix("Loading ") || t.hasPrefix("Speech model:") || t.hasPrefix("Reading contact names") {
            return .loading(t)
        }
        if t == "[listening]" { return .pttChanged(true) }
        if t == "[stopped]" { return .pttChanged(false) }
        if t.hasPrefix("router ") && t.contains("ms:") { return .routing }
        if t.hasPrefix("escalate:") { return .routing }
        if t.hasPrefix("plan [") {
            let src = t.dropFirst("plan [".count).prefix { $0 != "]" }
            return .plan(String(src))
        }
        if let step = parseStep(t) { return step }
        if t.hasPrefix("(ignored ") { return .ignored(t) }
        if t.hasPrefix("[planner check failed: ") {
            // "[planner check failed: <reason>. Using the rules planner until it is fixed.]"
            var reason = String(t.dropFirst("[planner check failed: ".count))
            if let r = reason.range(of: ". Using the ") { reason = String(reason[..<r.lowerBound]) }
            return .planner(ok: false, reason: reason)
        }
        if t.hasPrefix("[error]") || t.hasPrefix("[cancel]") || t.hasPrefix("error:")
            || t.hasPrefix("Traceback (most recent call last)") || t.range(of: #"^[A-Za-z_.]*Error: "#, options: .regularExpression) != nil {
            return .warning(t)
        }
        return .other(t)
    }

    // "ok open_app (12ms) -> opened Safari" / "FAIL click (3ms) no such button" / "skip x (0ms)"
    static func parseStep(_ t: String) -> BackendEvent? {
        let outcomes: [(String, StepOutcome)] = [("ok ", .ok), ("FAIL ", .failed), ("skip ", .skipped)]
        for (prefix, outcome) in outcomes where t.hasPrefix(prefix) {
            let rest = t.dropFirst(prefix.count)
            guard let paren = rest.range(of: #"^[A-Za-z_][A-Za-z0-9_]* \(\d+ms\)"#, options: .regularExpression) else {
                return nil
            }
            let head = rest[paren]
            let tool = String(head.prefix { $0 != " " })
            var detail = rest[paren.upperBound...].trimmingCharacters(in: .whitespaces)
            if detail.hasPrefix("-> ") { detail = String(detail.dropFirst(3)) }
            return .step(tool: tool, outcome: outcome, detail: detail)
        }
        return nil
    }
}

/// Folds events into what the menu shows. Pure value type: the UI layer owns one and feeds it lines.
public struct BackendState: Equatable, Sendable {
    public var status: BackendStatus = .stopped
    public var lastTranscript: String = ""
    public var lastReply: String = ""
    public var lastReplyDone: Bool = true
    public var lastWarning: String = ""
    public var currentStep: String = ""
    public var pushToTalkHeld: Bool = false
    /// The backend sends schema events: human-readable lines are only logged, not parsed into state.
    public var eventsMode: Bool = false
    /// A confirmation / question waiting for an answer (event stream only; it can also be answered by voice).
    public var pendingConfirm: PendingQuestion?
    public var pendingAsk: PendingQuestion?
    /// Why the local planner model isn't used (the backend's planner check failed; it runs on the rules). Empty: fine.
    public var plannerProblem: String = ""

    public init() {}

    public mutating func processStarted() {
        self = BackendState()
        status = .starting
    }

    public mutating func processExited(code: Int32, requested: Bool) {
        status = (requested || code == 0) ? .stopped : .failed
        if status == .failed && lastWarning.isEmpty {
            lastWarning = "voxos exited with status \(code). See the log."
        }
        currentStep = ""
        pushToTalkHeld = false
        pendingConfirm = nil
        pendingAsk = nil
    }

    public mutating func apply(_ event: BackendEvent) {
        switch event {
        case .loading:
            if status == .stopped || status == .starting { status = .starting }
        case .ready:
            status = .listening
        case .transcript(let text, _):
            lastTranscript = text
            status = .thinking
            currentStep = ""
        case .routing:
            status = .thinking
        case .plan:
            status = .acting
        case .step(let tool, let outcome, _):
            status = .acting
            currentStep = outcome == .ok ? tool : "\(tool) (\(outcome.rawValue))"
        case .reply(let text, let done):
            lastReply = text
            lastReplyDone = done
            status = .listening
            currentStep = ""
        case .pttChanged(let held):
            pushToTalkHeld = held
            if status == .starting { status = .listening }
        case .ignored:
            if status == .thinking { status = .listening }
        case .warning(let w):
            lastWarning = w
        case .planner(let ok, let reason):
            plannerProblem = ok ? "" : (reason.isEmpty ? "the planner check failed" : reason)
        case .hello:
            eventsMode = true
        case .status(let s, let step):
            status = s
            if s == .acting, let step { currentStep = step }
            if s == .listening || s == .ready {
                currentStep = ""
                pendingConfirm = nil
                pendingAsk = nil
            }
        case .confirm(let id, let q):
            pendingConfirm = PendingQuestion(id: id, question: q)
            status = .confirming
        case .confirmAnswered(let id, _):
            if pendingConfirm?.id == id { pendingConfirm = nil }
        case .ask(let id, let q):
            pendingAsk = PendingQuestion(id: id, question: q)
            status = .asking
        case .answered(let id):
            if pendingAsk?.id == id { pendingAsk = nil }
        case .exit:
            pendingConfirm = nil
            pendingAsk = nil
        case .other:
            break
        }
    }
}

/// A confirmation or a question the backend is waiting on.
public struct PendingQuestion: Equatable, Sendable {
    public let id: Int
    public let question: String

    public init(id: Int, question: String) {
        self.id = id
        self.question = question
    }
}
