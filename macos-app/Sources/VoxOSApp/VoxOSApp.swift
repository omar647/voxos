import AppKit
import SwiftUI
import VoxOSCore

@main
struct VoxOSApp: App {
    @NSApplicationDelegateAdaptor(AppDelegate.self) private var delegate
    @StateObject private var model = AppModel.shared

    var body: some Scene {
        MenuBarExtra {
            MenuView()
                .environmentObject(model)
        } label: {
            Image(systemName: model.state.status.symbol)
                .accessibilityLabel("VoxOS: \(model.state.status.title)")
        }
        .menuBarExtraStyle(.window)
    }
}

final class AppDelegate: NSObject, NSApplicationDelegate {
    func applicationDidFinishLaunching(_ notification: Notification) {
        MainActor.assumeIsolated {
            let model = AppModel.shared
            if !model.settings.onboardingComplete {
                Windows.shared.showOnboarding()
            }
        }
    }

    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        .terminateNow
    }

    /// The backend never outlives the app: this blocks until the child has exited.
    func applicationWillTerminate(_ notification: Notification) {
        MainActor.assumeIsolated {
            AppModel.shared.shutdownForQuit()
        }
    }
}

/// The app's ordinary windows (onboarding, settings, log), hosted in plain NSWindows so they can be opened from the
/// menu-bar popover and from launch, in an app with no Dock icon.
@MainActor
final class Windows {
    static let shared = Windows()
    private var windows: [String: NSWindow] = [:]

    func showOnboarding() {
        show("onboarding", title: "Welcome to VoxOS", size: NSSize(width: 640, height: 560)) {
            OnboardingView(close: { [weak self] in self?.close("onboarding") })
        }
    }

    func showSettings() {
        show("settings", title: "VoxOS Settings", size: NSSize(width: 620, height: 560)) { SettingsView() }
    }

    func showLog() {
        show("log", title: "VoxOS Log", size: NSSize(width: 760, height: 480)) { LogView() }
    }

    func close(_ id: String) {
        windows[id]?.close()
    }

    private func show<V: View>(_ id: String, title: String, size: NSSize, @ViewBuilder content: () -> V) {
        if let w = windows[id] {
            NSApp.activate(ignoringOtherApps: true)
            w.makeKeyAndOrderFront(nil)
            return
        }
        let host = NSHostingController(rootView: content().environmentObject(AppModel.shared))
        let w = NSWindow(contentViewController: host)
        w.title = title
        w.styleMask = [.titled, .closable, .miniaturizable, .resizable]
        w.setContentSize(size)
        w.isReleasedWhenClosed = false
        w.center()
        windows[id] = w
        NSApp.activate(ignoringOtherApps: true)
        w.makeKeyAndOrderFront(nil)
    }
}
