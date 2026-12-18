import Foundation

/// Commands the app writes to `voxos listen --events jsonl` on stdin (docs/EVENTS.md), built in one place so their
/// form is pinned by tests.
public enum StdinCommand {
    /// A typed request, handled by the backend like a heard one (no wake word): `text <request>`. Nil for an empty
    /// request (the backend would answer with an error). Newlines become spaces: one request, one line.
    public static func typedRequest(_ request: String) -> String? {
        let one = request.replacingOccurrences(of: "\r", with: " ").replacingOccurrences(of: "\n", with: " ")
            .trimmingCharacters(in: .whitespaces)
        return one.isEmpty ? nil : "text \(one)"
    }

    /// A typed request can go now: the event stream is up and VoxOS isn't waiting for a confirmation or an answer
    /// (typed text then belongs in that box; the backend would take it as a new request).
    public static func canType(eventsMode: Bool, running: Bool, confirming: Bool, asking: Bool) -> Bool {
        eventsMode && running && !confirming && !asking
    }
}
