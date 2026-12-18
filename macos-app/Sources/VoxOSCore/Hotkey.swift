import Foundation

/// A global hotkey written as text ("ctrl+option+space"), parsed into a Carbon virtual key code and modifier mask
/// for RegisterEventHotKey. Carbon hotkeys need no Input Monitoring permission.
public struct Hotkey: Equatable, Sendable {
    public let keyCode: UInt32
    public let modifiers: UInt32       // Carbon: cmdKey | shiftKey | optionKey | controlKey
    public let display: String         // "⌃⌥Space"

    // Carbon modifier bits (Events.h), copied so this file needs no Carbon import.
    public static let cmd: UInt32 = 0x0100
    public static let shift: UInt32 = 0x0200
    public static let option: UInt32 = 0x0800
    public static let control: UInt32 = 0x1000

    public enum ParseError: Error, Equatable, CustomStringConvertible {
        case empty, unknownKey(String), unknownModifier(String), noModifier

        public var description: String {
            switch self {
            case .empty: return "Type a hotkey such as ctrl+option+space."
            case .unknownKey(let k): return "Unknown key \"\(k)\"."
            case .unknownModifier(let m): return "Unknown modifier \"\(m)\" (use cmd, ctrl, option, shift)."
            case .noModifier: return "Add at least one of cmd, ctrl or option, so typing never triggers it (F-keys are fine alone)."
            }
        }
    }

    static let modifierNames: [String: (UInt32, String)] = [
        "cmd": (cmd, "⌘"), "command": (cmd, "⌘"), "⌘": (cmd, "⌘"),
        "shift": (shift, "⇧"), "⇧": (shift, "⇧"),
        "opt": (option, "⌥"), "option": (option, "⌥"), "alt": (option, "⌥"), "⌥": (option, "⌥"),
        "ctrl": (control, "⌃"), "control": (control, "⌃"), "⌃": (control, "⌃"),
    ]

    // US-layout virtual key codes (HIToolbox/Events.h kVK_*).
    static let keys: [String: (UInt32, String)] = {
        var k: [String: (UInt32, String)] = [
            "space": (49, "Space"), "return": (36, "Return"), "enter": (36, "Return"), "tab": (48, "Tab"),
            "escape": (53, "Esc"), "esc": (53, "Esc"), "delete": (51, "Delete"),
            "`": (50, "`"), "-": (27, "-"), "=": (24, "="), "[": (33, "["), "]": (30, "]"), "\\": (42, "\\"),
            ";": (41, ";"), "'": (39, "'"), ",": (43, ","), ".": (47, "."), "/": (44, "/"),
        ]
        let letters: [(String, UInt32)] = [("a", 0), ("s", 1), ("d", 2), ("f", 3), ("h", 4), ("g", 5), ("z", 6),
            ("x", 7), ("c", 8), ("v", 9), ("b", 11), ("q", 12), ("w", 13), ("e", 14), ("r", 15), ("y", 16),
            ("t", 17), ("o", 31), ("u", 32), ("i", 34), ("p", 35), ("l", 37), ("j", 38), ("k", 40), ("n", 45),
            ("m", 46)]
        for (l, c) in letters { k[l] = (c, l.uppercased()) }
        let digits: [(String, UInt32)] = [("1", 18), ("2", 19), ("3", 20), ("4", 21), ("6", 22), ("5", 23),
                                          ("9", 25), ("7", 26), ("8", 28), ("0", 29)]
        for (d, c) in digits { k[d] = (c, d) }
        let fkeys: [UInt32] = [122, 120, 99, 118, 96, 97, 98, 100, 101, 109, 103, 111, 105, 107, 113, 106, 64, 79, 80, 90]
        for (i, c) in fkeys.enumerated() { k["f\(i + 1)"] = (c, "F\(i + 1)") }
        return k
    }()

    public static func parse(_ text: String) throws -> Hotkey {
        let parts = text.lowercased().split(whereSeparator: { $0 == "+" || $0 == " " }).map(String.init)
        guard let keyName = parts.last else { throw ParseError.empty }
        guard let (code, keyDisplay) = keys[keyName] else { throw ParseError.unknownKey(keyName) }
        var mods: UInt32 = 0
        for m in parts.dropLast() {
            guard let (bit, _) = modifierNames[m] else { throw ParseError.unknownModifier(m) }
            mods |= bit
        }
        let isFKey = keyName.hasPrefix("f") && keyName.count > 1
        if mods & (cmd | control | option) == 0 && !isFKey { throw ParseError.noModifier }
        // Display order as macOS menus show it: ⌃⌥⇧⌘
        var shown = ""
        if mods & control != 0 { shown += "⌃" }
        if mods & option != 0 { shown += "⌥" }
        if mods & shift != 0 { shown += "⇧" }
        if mods & cmd != 0 { shown += "⌘" }
        return Hotkey(keyCode: code, modifiers: mods, display: shown + keyDisplay)
    }
}
