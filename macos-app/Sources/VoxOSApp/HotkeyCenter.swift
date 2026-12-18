import Carbon.HIToolbox
import Foundation
import VoxOSCore

/// One global hotkey through Carbon's RegisterEventHotKey: press and release events, no Input Monitoring needed.
@MainActor
final class HotkeyCenter {
    var onPress: (() -> Void)?
    var onRelease: (() -> Void)?

    private var ref: EventHotKeyRef?
    private var handler: EventHandlerRef?

    enum RegisterError: Error, CustomStringConvertible {
        case failed(OSStatus)
        var description: String {
            if case .failed(let s) = self {
                return "That hotkey is taken by another app or the system (error \(s)). Pick another."
            }
            return "Hotkey error"
        }
    }

    func register(_ hotkey: Hotkey) throws {
        installHandlerIfNeeded()
        let id = EventHotKeyID(signature: OSType(0x564F_584F), id: 1)    // 'VOXO'
        let status = RegisterEventHotKey(hotkey.keyCode, hotkey.modifiers, id, GetApplicationEventTarget(), 0, &ref)
        guard status == noErr else {
            ref = nil
            throw RegisterError.failed(status)
        }
    }

    func unregister() {
        if let ref { UnregisterEventHotKey(ref) }
        ref = nil
    }

    private func installHandlerIfNeeded() {
        guard handler == nil else { return }
        var types = [EventTypeSpec(eventClass: OSType(kEventClassKeyboard), eventKind: UInt32(kEventHotKeyPressed)),
                     EventTypeSpec(eventClass: OSType(kEventClassKeyboard), eventKind: UInt32(kEventHotKeyReleased))]
        let me = Unmanaged.passUnretained(self).toOpaque()
        InstallEventHandler(GetApplicationEventTarget(), { _, event, user -> OSStatus in
            guard let event, let user else { return noErr }
            let center = Unmanaged<HotkeyCenter>.fromOpaque(user).takeUnretainedValue()
            let pressed = GetEventKind(event) == UInt32(kEventHotKeyPressed)
            MainActor.assumeIsolated {
                pressed ? center.onPress?() : center.onRelease?()
            }
            return noErr
        }, types.count, &types, me, &handler)
    }
}
