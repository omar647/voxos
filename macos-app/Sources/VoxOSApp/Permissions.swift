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

/// Runs the read-only setup checks (files on disk and one GET to Ollama's /api/tags), then the backend's own
/// `voxos doctor --json` (router model, mlx-whisper, Vosk, the pinned planner's digest...; ../docs/CLI_JSON.md),
/// which never prompts for a permission and never opens the microphone.
@MainActor
final class SetupChecker: ObservableObject {
    @Published private(set) var checks: [SetupCheck] = []
    /// The backend's checks (`voxos doctor --json`), permissions left out (they have their own page).
    @Published private(set) var backendChecks: [SetupCheck] = []
    /// Why the backend's checks are missing (no VoxOS folder yet, an older backend without `doctor --json`...).
    @Published private(set) var backendNote: String?
    @Published private(set) var running = false
    private var backendRequiredOK = true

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
            let folder = probe.backendChecks(backendPath: path)
            let all = folder + [probe.ollamaInstalledCheck()]
                + probe.ollamaChecks(tagsJSON: body, model: model)
            let (rows, requiredOK, note): ([SetupCheck], Bool, String?) = folder.allSatisfy(\.ok)
                ? Self.doctor(backendPath: path)
                : ([], true, "The backend's own checks run once the VoxOS folder and its .venv are set up.")
            await MainActor.run {
                self.checks = all
                self.backendChecks = rows
                self.backendRequiredOK = requiredOK
                self.backendNote = note
                self.running = false
            }
        }
    }

    /// `voxos doctor --json` in the VoxOS folder: the backend's checks as rows, whether its required ones pass, and
    /// why there are none (an older backend without the flag answers with text, not JSON).
    nonisolated static func doctor(backendPath: String) -> ([SetupCheck], Bool, String?) {
        let cmd: BackendCommand
        do {
            cmd = try BackendQuery.command(.doctor, backendPath: backendPath)
        } catch {
            return ([], true, "\(error)")
        }
        let r = OneShotCommand.run(cmd, timeout: 30)
        do {
            let report = try DoctorReport.decode(stdout: r.stdout)
            return (report.setupRows, report.requiredBackendOK, nil)
        } catch {
            return ([], true, "The backend's own checks aren't available: \(error)")
        }
    }

    /// The app's checks all pass, and the backend's required ones (an optional one, like Vosk, may fail).
    var allOK: Bool { !checks.isEmpty && checks.allSatisfy(\.ok) && backendRequiredOK }
}
