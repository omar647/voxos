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
            cmd = try BackendCommand.listen(settings: settings)
        } catch {
            startError = "\(error)"
            appendLog("[app] \(error)", isError: true)
            return
        }
        lastCommand = cmd.displayString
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
        let event = StatusParser.parse(line)
        let isError: Bool
        if case .warning = event { isError = true } else { isError = false }
        appendLog(StatusParser.stripANSI(line), isError: isError || (isStderr && line.contains("Error")))
        state.apply(event)
    }

    private func handleExit(status: Int32, requested: Bool) {
        state.processExited(code: status, requested: requested)
        appendLog("[app] voxos exited (status \(status))", isError: !requested && status != 0)
        pttDown = false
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
                process.sendNewline()
            }
        } else {
            toggle()
        }
    }

    private func hotkeyReleased() {
        guard settings.pushToTalk, pttDown else { return }
        pttDown = false
        process.sendNewline()
    }
}

/// Appends backend output to ~/Library/Logs/VoxOS/backend.log (rotated at 5 MB), off the main thread.
final class FileLog: @unchecked Sendable {
    private let queue = DispatchQueue(label: "voxos.filelog")
    private let url: URL
    private let maxBytes: UInt64 = 5_000_000
    private let stamp: ISO8601DateFormatter = {
        let f = ISO8601DateFormatter()
        f.formatOptions = [.withInternetDateTime]
        return f
    }()

    init(directory: URL) {
        url = directory.appendingPathComponent("backend.log")
    }

    func write(_ line: String) {
        let text = "\(stamp.string(from: Date())) \(line)\n"
        queue.async { [url, maxBytes] in
            let fm = FileManager.default
            try? fm.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
            if let size = (try? fm.attributesOfItem(atPath: url.path))?[.size] as? UInt64, size > maxBytes {
                let old = url.deletingPathExtension().appendingPathExtension("1.log")
                try? fm.removeItem(at: old)
                try? fm.moveItem(at: url, to: old)
            }
            if !fm.fileExists(atPath: url.path) {
                fm.createFile(atPath: url.path, contents: nil)
            }
            guard let h = try? FileHandle(forWritingTo: url) else { return }
            defer { try? h.close() }
            _ = try? h.seekToEnd()
            try? h.write(contentsOf: Data(text.utf8))
        }
    }
}
