import Darwin
import Foundation

/// Runs the backend as a child process: line-by-line output, stdin kept open (push-to-talk writes newlines to it),
/// and a stop that escalates SIGINT -> SIGTERM -> SIGKILL so the child never outlives the app.
///
/// Callbacks arrive on a private serial queue; UI code hops to the main actor itself.
public final class BackendProcess: @unchecked Sendable {
    public typealias LineHandler = (_ line: String, _ isStderr: Bool) -> Void
    public typealias ExitHandler = (_ status: Int32, _ requested: Bool) -> Void

    private let queue = DispatchQueue(label: "voxos.backend-process")
    private var process: Process?
    private var stdinPipe: Pipe?
    private var stopRequested = false
    private var outSplit = LineSplitter()
    private var errSplit = LineSplitter()
    private var pidFile: PidFile?

    public var onLine: LineHandler?
    public var onExit: ExitHandler?

    /// Grace periods for stop(): SIGINT (Python's KeyboardInterrupt: logs flush) then SIGTERM, then SIGKILL.
    public var interruptGrace: TimeInterval = 3
    public var terminateGrace: TimeInterval = 2

    public init(pidFile: PidFile? = nil) {
        self.pidFile = pidFile
    }

    public var isRunning: Bool {
        queue.sync { process?.isRunning ?? false }
    }

    public var pid: Int32? {
        queue.sync { process.flatMap { $0.isRunning ? $0.processIdentifier : nil } }
    }

    public func start(_ command: BackendCommand) throws {
        try queue.sync {
            if let p = process, p.isRunning { return }
            let p = Process()
            p.executableURL = URL(fileURLWithPath: command.executable)
            p.arguments = command.arguments
            p.currentDirectoryURL = URL(fileURLWithPath: command.workingDirectory)
            p.environment = command.environment
            let out = Pipe(), err = Pipe(), inp = Pipe()
            p.standardOutput = out
            p.standardError = err
            p.standardInput = inp
            outSplit = LineSplitter()
            errSplit = LineSplitter()
            stopRequested = false
            // One reader per pipe until EOF; the exit is reported after both have drained (or 2 s, in case a
            // grandchild still holds a pipe open).
            let readers = DispatchGroup()
            for (pipe, isErr) in [(out, false), (err, true)] {
                readers.enter()
                let handle = pipe.fileHandleForReading
                DispatchQueue.global(qos: .utility).async { [weak self] in
                    while true {
                        let data = handle.availableData
                        if data.isEmpty { break }
                        self?.queue.async { self?.deliver(data, stderr: isErr) }
                    }
                    readers.leave()
                }
            }
            p.terminationHandler = { [weak self] proc in
                DispatchQueue.global(qos: .utility).async {
                    _ = readers.wait(timeout: .now() + 2)
                    self?.queue.async { self?.exited(proc) }
                }
            }
            do {
                try p.run()
            } catch {
                // end the readers: nobody else holds the write ends
                try? out.fileHandleForWriting.close()
                try? err.fileHandleForWriting.close()
                throw error
            }
            process = p
            stdinPipe = inp
            pidFile?.write(pid: p.processIdentifier, executable: command.executable)
        }
    }

    private func deliver(_ data: Data, stderr: Bool) {
        let lines = stderr ? errSplit.feed(data) : outSplit.feed(data)
        for l in lines { onLine?(l, stderr) }
    }

    /// Runs on `queue`, after the readers have delivered everything they read.
    private func exited(_ proc: Process) {
        if let t = outSplit.flush() { onLine?(t, false) }
        if let t = errSplit.flush() { onLine?(t, true) }
        let requested = stopRequested
        if process === proc {
            process = nil
            try? stdinPipe?.fileHandleForWriting.close()
            stdinPipe = nil
            pidFile?.clear()
        }
        onExit?(proc.terminationStatus, requested)
    }

    /// Writes a newline to the child's stdin (the backend's push-to-talk toggles on each one).
    public func sendNewline() {
        send("")
    }

    /// Writes one command line to the child's stdin (`voxos listen --events jsonl` commands: start, stop,
    /// confirm <id> yes|no, answer <text>, ...). Newlines inside `line` are replaced so it stays one command.
    public func send(_ line: String) {
        let one = line.replacingOccurrences(of: "\r", with: " ").replacingOccurrences(of: "\n", with: " ")
        queue.async { [weak self] in
            guard let h = self?.stdinPipe?.fileHandleForWriting else { return }
            try? h.write(contentsOf: Data((one + "\n").utf8))
        }
    }

    /// Stops the child. Returns once it has exited (or after SIGKILL). Safe to call from any thread but the queue.
    public func stop() {
        guard let p = queue.sync(execute: { () -> Process? in
            stopRequested = true
            return process
        }), p.isRunning else { return }
        let pid = p.processIdentifier
        kill(pid, SIGINT)
        if waitForExit(p, seconds: interruptGrace) { return }
        kill(pid, SIGTERM)
        if waitForExit(p, seconds: terminateGrace) { return }
        kill(pid, SIGKILL)
        _ = waitForExit(p, seconds: 2)
    }

    private func waitForExit(_ p: Process, seconds: TimeInterval) -> Bool {
        let deadline = Date().addingTimeInterval(seconds)
        while p.isRunning && Date() < deadline {
            usleep(20_000)
        }
        return !p.isRunning
    }
}

/// Remembers the child's pid on disk so that, if the app is force-quit or crashes and the child survives, the next
/// launch can stop it. It only kills a pid whose executable is still the recorded one's Python (pids get reused).
public struct PidFile: Sendable {
    public let url: URL

    public init(url: URL) {
        self.url = url
    }

    public static var `default`: PidFile {
        let dir = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
            .appendingPathComponent("VoxOS", isDirectory: true)
        return PidFile(url: dir.appendingPathComponent("backend.pid"))
    }

    struct Record: Codable {
        let pid: Int32
        let executable: String
    }

    public func write(pid: Int32, executable: String) {
        PrivateFiles.ensureDirectory(url.deletingLastPathComponent())
        if let data = try? JSONEncoder().encode(Record(pid: pid, executable: executable)) {
            try? data.write(to: url, options: .atomic)
            PrivateFiles.tighten(url)
        }
    }

    public func read() -> (pid: Int32, executable: String)? {
        guard let data = try? Data(contentsOf: url), let r = try? JSONDecoder().decode(Record.self, from: data) else {
            return nil
        }
        return (r.pid, r.executable)
    }

    public func clear() {
        try? FileManager.default.removeItem(at: url)
    }

    /// The launcher execs .venv/bin/python, which is usually a symlink to a uv- or Homebrew-managed interpreter, so
    /// a surviving child's image is that interpreter (or something inside the checkout's .venv).
    public static func looksLikeOurChild(processPath: String, launcher: String,
                                         resolve: (String) -> String = { ($0 as NSString).resolvingSymlinksInPath })
        -> Bool {
        let root = (launcher as NSString).deletingLastPathComponent
        let venv = (root as NSString).appendingPathComponent(".venv")
        let python = (venv as NSString).appendingPathComponent("bin/python")
        let target = resolve(python)
        return processPath.hasPrefix(venv + "/") || (target != python && processPath == target)
    }

    /// Stops a backend left behind by a previous run of the app. Returns the pid it signalled, if any.
    @discardableResult
    public func reapStale() -> Int32? {
        defer { clear() }
        guard let rec = read(), rec.pid > 1, kill(rec.pid, 0) == 0 else { return nil }
        var buf = [CChar](repeating: 0, count: 4096)
        guard proc_pidpath(rec.pid, &buf, UInt32(buf.count)) > 0 else { return nil }
        let path = String(cString: buf)
        guard Self.looksLikeOurChild(processPath: path, launcher: rec.executable) else { return nil }
        kill(rec.pid, SIGTERM)
        return rec.pid
    }
}
