import AppKit
import Foundation
import VoxOSCore

/// The app's single source of truth: settings, the backend child process, its parsed state and the log.
@MainActor
final class AppModel: ObservableObject {
    static let shared = AppModel()

    @Published var settings: AppSettings {
        didSet {
            guard settings != oldValue else { return }
            store.save(settings)
            if settings.hotkey != oldValue.hotkey || settings.pushToTalk != oldValue.pushToTalk {
                registerHotkey()
            }
        }
    }
    @Published private(set) var state = BackendState()
    @Published private(set) var log = LogBuffer(capacity: 3000)
    @Published private(set) var hotkeyError: String?
    @Published private(set) var lastCommand: String = ""
    @Published private(set) var startError: String?

    let permissions = PermissionCenter()
    let setup = SetupChecker()

    private let store = SettingsStore()
    private let process: BackendProcess
    private let pidFile = PidFile.default
    private let hotkeys = HotkeyCenter()
    private let fileLog = FileLog(directory: DataRetention.defaultAppLogDirectory)
    private var stopping = false
    /// Ask for the JSON event stream (docs/EVENTS.md). Turned off for this run of the app if the backend is older
    /// and rejects the flags; then the human-readable lines are parsed (StatusParser), as before.
    private var useEvents = true
    private var rejectedEventFlags = false

    private init() {
        settings = store.load()
        process = BackendProcess(pidFile: pidFile)
        process.onLine = { [weak self] line, isStderr in
            Task { @MainActor in self?.handle(line: line, isStderr: isStderr) }
        }
        process.onExit = { [weak self] status, requested in
            Task { @MainActor in self?.handleExit(status: status, requested: requested) }
        }
        if let pid = pidFile.reapStale() {
            appendLog("[app] stopped a backend left running by a previous session (pid \(pid))", isError: true)
        }
        hotkeys.onPress = { [weak self] in self?.hotkeyPressed() }
        hotkeys.onRelease = { [weak self] in self?.hotkeyReleased() }
        registerHotkey()
    }

    var isRunning: Bool { state.status != .stopped && state.status != .failed }

    // MARK: start / stop

    func start() {
        guard !isRunning else { return }
        startError = nil
        let cmd: BackendCommand
        do {
            cmd = try BackendCommand.listen(settings: settings, events: useEvents,
                                            parentPid: ProcessInfo.processInfo.processIdentifier)
        } catch {
            startError = "\(error)"
            appendLog("[app] \(error)", isError: true)
            return
        }
        lastCommand = cmd.displayString
        rejectedEventFlags = false
        appendLog("[app] starting: \(cmd.displayString)")
        state.processStarted()
        do {
            try process.start(cmd)
        } catch {
            state.processExited(code: -1, requested: false)
            startError = "Could not start voxos: \(error.localizedDescription)"
            appendLog("[app] \(startError!)", isError: true)
        }
    }

    func stop() {
        guard process.isRunning, !stopping else { return }
        stopping = true
        appendLog("[app] stopping")
        let p = process
        Task.detached {
            p.stop()
            await MainActor.run { self.stopping = false }
        }
    }

    func toggle() {
        isRunning ? stop() : start()
    }

    /// Called from applicationWillTerminate: blocks until the child is gone (SIGINT, then SIGTERM, then SIGKILL).
    func shutdownForQuit() {
        process.stop()
        pidFile.clear()
    }

    // MARK: output

    private func handle(line: String, isStderr: Bool) {
        let h = state.consume(line: line, isStderr: isStderr)
        if h.rejectedEventFlags { rejectedEventFlags = true }
        if let text = h.logText { appendLog(text, isError: h.isError) }
    }

    private func handleExit(status: Int32, requested: Bool) {
        state.processExited(code: status, requested: requested)
        appendLog("[app] voxos exited (status \(status))", isError: !requested && status != 0)
        pttDown = false
        if useEvents && rejectedEventFlags && !requested {
            useEvents = false
            appendLog("[app] this VoxOS backend has no event stream (--events); reading its text output instead")
            start()
        }
    }

    // MARK: answers from the menu (event stream only; a spoken answer works too)

    var canAnswerInApp: Bool { state.eventsMode && process.isRunning }

    func answerConfirm(_ yes: Bool) {
        guard canAnswerInApp, let c = state.pendingConfirm else { return }
        process.send("confirm \(c.id) \(yes ? "yes" : "no")")
        appendLog("[app] confirm #\(c.id): \(yes ? "yes" : "no")")
    }

    func answerQuestion(_ text: String) {
        let t = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard canAnswerInApp, state.pendingAsk != nil, !t.isEmpty else { return }
        process.send("answer \(t)")
    }

    var canTypeRequest: Bool {
        StdinCommand.canType(eventsMode: state.eventsMode, running: process.isRunning,
                             confirming: state.pendingConfirm != nil, asking: state.pendingAsk != nil)
    }

    /// A typed request from the menu (`text <request>`): handled like a heard one, through the same policy.
    func sendTypedRequest(_ text: String) {
        guard canTypeRequest, let cmd = StdinCommand.typedRequest(text) else { return }
        process.send(cmd)
        appendLog("[app] typed request")
    }

    func cancelTurn() {
        guard canAnswerInApp else { return }
        process.send("cancel")
    }

    // MARK: clear my data (`voxos privacy`)

    /// Runs `voxos privacy <action>` in the VoxOS folder off the main thread; the result comes back on the main actor.
    func privacy(_ action: PrivacyCommand.Action, done: @escaping @MainActor (Int32, String) -> Void) {
        let cmd: BackendCommand
        do {
            cmd = try PrivacyCommand.command(action, backendPath: settings.backendPath)
        } catch {
            done(-1, "\(error)")
            return
        }
        appendLog("[app] running: \(cmd.displayString)")
        Task.detached {
            let (status, output) = PrivacyCommand.run(cmd)
            await MainActor.run { done(status, output) }
        }
    }

    // MARK: the backend's policy (`voxos policy --json --policy normal`, for Settings > Safety)

    /// The policy the backend runs `listen` with, from the backend itself; nil and why when it can't say (no VoxOS
    /// folder yet, an older backend without `voxos policy`). Off the main thread; the answer comes on the main actor.
    func loadPolicy(done: @escaping @MainActor (PolicyReport?, String?) -> Void) {
        let cmd: BackendCommand
        do {
            cmd = try BackendQuery.command(.policy, backendPath: settings.backendPath)
        } catch {
            done(nil, "\(error)")
            return
        }
        Task.detached {
            let r = OneShotCommand.run(cmd, timeout: 30)
            let (report, why) = Self.decodePolicy(stdout: r.stdout, stderr: r.stderr)
            await MainActor.run { done(report, why) }
        }
    }

    nonisolated private static func decodePolicy(stdout: String, stderr: String) -> (PolicyReport?, String?) {
        do {
            return (try PolicyReport.decode(stdout: stdout), nil)
        } catch {
            let err = stderr.trimmingCharacters(in: .whitespacesAndNewlines)
            return (nil, err.isEmpty ? "\(error)" : "\(error) (\(err.prefix(200)))")
        }
    }

    private func appendLog(_ text: String, isError: Bool = false) {
        log.append(text, isError: isError)
        fileLog.write(text)
    }

    func clearLogView() {
        log.clear()
    }

    // MARK: hotkey

    private var pttDown = false

    private func registerHotkey() {
        hotkeys.unregister()
        do {
            let hk = try Hotkey.parse(settings.hotkey)
            try hotkeys.register(hk)
            hotkeyError = nil
        } catch {
            hotkeyError = "\(error)"
        }
    }

    /// Push-to-talk: hold to talk (the backend toggles recording on each newline). Otherwise: start/stop listening.
    private func hotkeyPressed() {
        if settings.pushToTalk {
            guard process.isRunning else {
                start()
                return
            }
            if !pttDown {
                pttDown = true
                state.eventsMode ? process.send("start") : process.sendNewline()
            }
        } else {
            toggle()
        }
    }

    private func hotkeyReleased() {
        guard settings.pushToTalk, pttDown else { return }
        pttDown = false
        state.eventsMode ? process.send("stop") : process.sendNewline()
    }
}
