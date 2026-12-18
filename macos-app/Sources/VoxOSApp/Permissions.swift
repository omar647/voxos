import AppKit
import ApplicationServices
import AVFoundation
import CoreGraphics
import Foundation
import VoxOSCore

/// Live permission status for onboarding and Settings. Checks are read-only; the request buttons trigger the
/// standard macOS prompt (or open the pane when macOS no longer prompts).
///
/// The backend runs as this app's child, so macOS attributes its microphone / accessibility / screen access to
/// VoxOS.app: granting the app covers `voxos listen`.
@MainActor
final class PermissionCenter: ObservableObject {
    @Published private(set) var states: [PermissionKind: PermissionState] = [:]

    func refresh() {
        states[.microphone] = Self.microphone()
        states[.accessibility] = AXIsProcessTrusted() ? .granted : .denied
        states[.screenRecording] = CGPreflightScreenCaptureAccess() ? .granted : .denied
        // Automation can block briefly (it talks to the target app), so it's checked off the main thread.
        Task.detached {
            let s = Self.automation(ask: false)
            await MainActor.run { self.states[.automation] = s }
        }
    }

    func state(_ kind: PermissionKind) -> PermissionState {
        states[kind] ?? .unknown
    }

    var requiredGranted: Bool {
        PermissionKind.allCases.filter(\.required).allSatisfy { state($0) == .granted }
    }

    func request(_ kind: PermissionKind) {
        switch kind {
        case .microphone:
            if Self.microphone() == .notDetermined {
                AVCaptureDevice.requestAccess(for: .audio) { _ in
                    Task { @MainActor in self.refresh() }
                }
            } else {
                openSettings(kind)
            }
        case .accessibility:
            let opts = [kAXTrustedCheckOptionPrompt.takeUnretainedValue() as String: true] as CFDictionary
            if !AXIsProcessTrustedWithOptions(opts) { openSettings(kind) }
        case .screenRecording:
            if !CGRequestScreenCaptureAccess() { openSettings(kind) }
        case .automation:
            Task.detached {
                let s = Self.automation(ask: true)
                await MainActor.run {
                    self.states[.automation] = s
                    if s != .granted { self.openSettings(kind) }
                }
            }
        }
        refresh()
    }

    func openSettings(_ kind: PermissionKind) {
        NSWorkspace.shared.open(kind.settingsURL)
    }

    nonisolated static func microphone() -> PermissionState {
        switch AVCaptureDevice.authorizationStatus(for: .audio) {
        case .authorized: return .granted
        case .denied, .restricted: return .denied
        case .notDetermined: return .notDetermined
        @unknown default: return .unknown
        }
    }

    /// Automation is per target app; System Events is the one VoxOS needs for menus and keystrokes.
    nonisolated static func automation(ask: Bool) -> PermissionState {
        var target = AEAddressDesc()
        let bundleID = "com.apple.systemevents"
        let err = bundleID.withCString { ptr -> OSStatus in
            OSStatus(AECreateDesc(typeApplicationBundleID, ptr, strlen(ptr), &target))
        }
        guard err == noErr else { return .unknown }
        defer { AEDisposeDesc(&target) }
        let status = AEDeterminePermissionToAutomateTarget(&target, typeWildCard, typeWildCard, ask)
        switch Int(status) {
        case Int(noErr): return .granted
        case -1743: return .denied             // errAEEventNotPermitted
        case -1744: return .notDetermined      // errAEEventWouldRequireUserConsent
        default: return .unknown               // e.g. -600: System Events not running yet
        }
    }
}

/// Runs the read-only setup checks (files on disk and one GET to Ollama's /api/tags).
@MainActor
final class SetupChecker: ObservableObject {
    @Published private(set) var checks: [SetupCheck] = []
    @Published private(set) var running = false

    func refresh(settings: AppSettings) {
        running = true
        let probe = EnvironmentProbe()
        let model = settings.ollamaModel
        let path = settings.backendPath
        Task.detached {
            var req = URLRequest(url: EnvironmentProbe.tagsURL)
            req.timeoutInterval = 1.5
            let body: Data? = await {
                guard let (data, resp) = try? await URLSession.shared.data(for: req),
                      (resp as? HTTPURLResponse)?.statusCode == 200 else { return nil }
                return data
            }()
            let all = probe.backendChecks(backendPath: path) + [probe.ollamaInstalledCheck()]
                + probe.ollamaChecks(tagsJSON: body, model: model)
            await MainActor.run {
                self.checks = all
                self.running = false
            }
        }
    }

    var allOK: Bool { !checks.isEmpty && checks.allSatisfy(\.ok) }
}
