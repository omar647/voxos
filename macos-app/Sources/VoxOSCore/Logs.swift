import Foundation

/// The last N lines of backend output, for the log viewer. Also appended to a file so a crash leaves a trail.
public struct LogBuffer: Equatable, Sendable {
    public struct Line: Equatable, Identifiable, Sendable {
        public let id: Int
        public let date: Date
        public let text: String
        public let isError: Bool
    }

    public private(set) var lines: [Line] = []
    public let capacity: Int
    private var nextID = 0

    public init(capacity: Int = 2000) {
        self.capacity = max(1, capacity)
    }

    public mutating func append(_ text: String, isError: Bool = false, date: Date = Date()) {
        lines.append(Line(id: nextID, date: date, text: text, isError: isError))
        nextID += 1
        if lines.count > capacity {
            lines.removeFirst(lines.count - capacity)
        }
    }

    public mutating func clear() {
        lines.removeAll()
    }

    public var text: String {
        lines.map(\.text).joined(separator: "\n")
    }
}

/// Splits a byte stream into lines; keeps the unfinished tail for the next chunk.
public struct LineSplitter: Sendable {
    private var pending = Data()

    public init() {}

    public mutating func feed(_ data: Data) -> [String] {
        pending.append(data)
        var out: [String] = []
        while let nl = pending.firstIndex(of: UInt8(ascii: "\n")) {
            let lineData = pending[pending.startIndex..<nl]
            out.append(String(decoding: lineData, as: UTF8.self))
            pending.removeSubrange(pending.startIndex...nl)
        }
        return out
    }

    /// At end of stream: whatever was left without a newline.
    public mutating func flush() -> String? {
        defer { pending.removeAll() }
        return pending.isEmpty ? nil : String(decoding: pending, as: UTF8.self)
    }
}

/// "Data retention" in Settings: what VoxOS keeps on disk, and clearing it.
///
/// Inside the VoxOS folder: logs/sessions (labelled turns; also the data the local model retrains from) and
/// logs/audit (one line per action taken). The app's own copy of the backend output lives in
/// ~/Library/Logs/VoxOS. Clearing never touches anything else (no models, no skills, nothing under ~/.voxos).
public struct DataRetention {
    public enum Kind: String, CaseIterable, Identifiable, Sendable {
        case appLog, sessions, audit
        public var id: String { rawValue }

        public var title: String {
            switch self {
            case .appLog: return "App log (backend output)"
            case .sessions: return "Session logs (what you said and what happened)"
            case .audit: return "Audit log (every action taken)"
            }
        }

        public var note: String {
            switch self {
            case .appLog: return "Only this app's copy of the output."
            case .sessions: return "The local model also retrains from these; clearing them resets what it has learned from your use (the current model stays)."
            case .audit: return "The record of what VoxOS did on this Mac."
            }
        }
    }

    public let backendPath: String
    public let appLogDirectory: URL

    public init(backendPath: String, appLogDirectory: URL = DataRetention.defaultAppLogDirectory) {
        self.backendPath = BackendCommand.expand(backendPath)
        self.appLogDirectory = appLogDirectory
    }

    public static var defaultAppLogDirectory: URL {
        FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Logs/VoxOS", isDirectory: true)
    }

    public func directory(_ kind: Kind) -> URL? {
        switch kind {
        case .appLog: return appLogDirectory
        case .sessions, .audit:
            guard !backendPath.isEmpty else { return nil }
            return URL(fileURLWithPath: backendPath).appendingPathComponent("logs/\(kind.rawValue)", isDirectory: true)
        }
    }

    /// Total bytes and file count in that folder (non-recursive into symlinks).
    public func usage(_ kind: Kind, fm: FileManager = .default) -> (files: Int, bytes: Int64) {
        guard let dir = directory(kind),
              let e = fm.enumerator(at: dir, includingPropertiesForKeys: [.fileSizeKey, .isRegularFileKey]) else {
            return (0, 0)
        }
        var files = 0
        var bytes: Int64 = 0
        for case let url as URL in e {
            let v = try? url.resourceValues(forKeys: [.fileSizeKey, .isRegularFileKey])
            if v?.isRegularFile == true {
                files += 1
                bytes += Int64(v?.fileSize ?? 0)
            }
        }
        return (files, bytes)
    }

    /// Deletes the files inside that folder (the folder itself stays). Returns how many were removed.
    @discardableResult
    public func clear(_ kind: Kind, fm: FileManager = .default) throws -> Int {
        guard let dir = directory(kind) else { return 0 }
        // Guard against a mistyped backend path: only ever delete inside a folder literally named logs/<kind>
        // or the app's own log folder.
        let ok = kind == .appLog || (dir.lastPathComponent == kind.rawValue
                                     && dir.deletingLastPathComponent().lastPathComponent == "logs")
        guard ok, let items = try? fm.contentsOfDirectory(at: dir, includingPropertiesForKeys: nil) else { return 0 }
        var n = 0
        for item in items {
            try fm.removeItem(at: item)
            n += 1
        }
        return n
    }
}
