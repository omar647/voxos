import AppKit
import Combine
import SwiftUI
import VoxOSCore

struct OnboardingView: View {
    @EnvironmentObject var model: AppModel
    let close: () -> Void
    @State private var page = 0
    private let pages = ["Welcome", "Setup", "Permissions", "Ready"]

    var body: some View {
        VStack(spacing: 0) {
            HStack(spacing: 6) {
                ForEach(pages.indices, id: \.self) { i in
                    Text(pages[i])
                        .font(.caption.weight(i == page ? .bold : .regular))
                        .foregroundStyle(i == page ? .primary : .secondary)
                    if i < pages.count - 1 { Image(systemName: "chevron.right").font(.caption2).foregroundStyle(.tertiary) }
                }
            }
            .padding(.top, 14)

            Group {
                switch page {
                case 0: WelcomePage()
                case 1: SetupPage()
                case 2: PermissionsPage()
                default: ReadyPage()
                }
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
            .padding(24)

            Divider()
            HStack {
                if page > 0 { Button("Back") { page -= 1 } }
                Spacer()
                if page < pages.count - 1 {
                    Button("Continue") { page += 1 }.keyboardShortcut(.defaultAction)
                } else {
                    Button("Finish") {
                        model.settings.onboardingComplete = true
                        close()
                    }
                    .keyboardShortcut(.defaultAction)
                }
            }
            .padding(14)
        }
        .frame(minWidth: 600, minHeight: 520)
    }
}

private struct WelcomePage: View {
    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            Label("VoxOS", systemImage: "mic.fill").font(.largeTitle.bold())
            Text("Talk to your Mac like a person, and it does the work.").font(.title3)
            Text("""
            Say "Vox, open a terminal in my projects folder and turn the volume down to twenty". VoxOS hears it with \
            on-device speech recognition, splits it into steps with its own small local model, and carries them out \
            through the Accessibility API, checking each step. Long or unusual requests go to a planner: a local model \
            through Ollama, or Claude if you have an API key.
            """)
            .fixedSize(horizontal: false, vertical: true)
            VStack(alignment: .leading, spacing: 6) {
                Label("Speech is transcribed on this Mac.", systemImage: "lock")
                Label("Sending, deleting and paying are always confirmed by voice first.", systemImage: "checkmark.shield")
                Label("Every action is written to an audit log you can clear.", systemImage: "list.bullet.rectangle")
            }
            .foregroundStyle(.secondary)
            Text("This app is a front end: it runs the VoxOS Python backend (voxos listen) for you. The next pages check that the backend is set up and walk you through the permissions macOS needs.")
                .font(.callout).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
        }
    }
}

struct SetupPage: View {
    @EnvironmentObject var model: AppModel
    @ObservedObject private var setup = AppModel.shared.setup

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text("Backend setup").font(.title2.bold())
            Text("These checks only look; nothing is installed or downloaded for you. Run the commands shown in Terminal, then press Check again.")
                .foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
            BackendFolderPicker()
            ScrollView {
                VStack(alignment: .leading, spacing: 10) {
                    ForEach(setup.checks) { CheckRow(check: $0) }
                    if !setup.backendChecks.isEmpty || setup.backendNote != nil {
                        Divider()
                        Text("The backend's checks (voxos doctor)").font(.headline)
                        ForEach(setup.backendChecks) { CheckRow(check: $0) }
                        if let note = setup.backendNote {
                            Text(note).font(.caption).foregroundStyle(.secondary)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                    }
                }
            }
            HStack {
                Button("Check again") { setup.refresh(settings: model.settings) }
                if setup.running { ProgressView().controlSize(.small) }
                Spacer()
                Text("Ollama is only needed for the local LLM planner; rules-only mode works without it.")
                    .font(.caption).foregroundStyle(.secondary)
            }
        }
        .onAppear { setup.refresh(settings: model.settings) }
        .onChange(of: model.settings.backendPath) { _, _ in setup.refresh(settings: model.settings) }
    }
}

struct CheckRow: View {
    let check: SetupCheck

    var body: some View {
        HStack(alignment: .top, spacing: 10) {
            Image(systemName: check.ok ? "checkmark.circle.fill" : "xmark.circle.fill")
                .foregroundStyle(check.ok ? .green : .red)
            VStack(alignment: .leading, spacing: 4) {
                Text(check.title).bold()
                Text(check.detail).font(.caption).foregroundStyle(.secondary).textSelection(.enabled)
                if let cmd = check.fixCommand {
                    HStack {
                        Text(cmd).font(.system(.caption, design: .monospaced)).textSelection(.enabled)
                            .padding(6).background(.quaternary, in: RoundedRectangle(cornerRadius: 5))
                        Button("Copy") {
                            NSPasteboard.general.clearContents()
                            NSPasteboard.general.setString(cmd, forType: .string)
                        }
                        .controlSize(.small)
                    }
                }
            }
        }
    }
}

struct BackendFolderPicker: View {
    @EnvironmentObject var model: AppModel

    var body: some View {
        HStack {
            Text("VoxOS folder:")
            TextField("~/Desktop/voxos", text: $model.settings.backendPath)
                .textFieldStyle(.roundedBorder)
            Button("Choose...") {
                let panel = NSOpenPanel()
                panel.canChooseDirectories = true
                panel.canChooseFiles = false
                panel.allowsMultipleSelection = false
                panel.message = "Choose the VoxOS folder (the one with the voxos launcher and .venv)"
                if panel.runModal() == .OK, let url = panel.url {
                    model.settings.backendPath = url.path
                }
            }
        }
    }
}

struct PermissionsPage: View {
    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text("Permissions").font(.title2.bold())
            Text("macOS asks for each of these once. Grant them to VoxOS (this app): the backend runs inside it, so it inherits them. The status updates live.")
                .foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
            PermissionList()
            Text("Accessibility and Screen Recording may need VoxOS to be restarted after you turn them on.")
                .font(.caption).foregroundStyle(.secondary)
        }
    }
}

struct PermissionList: View {
    @ObservedObject private var perms = AppModel.shared.permissions
    private let timer = Timer.publish(every: 1.5, on: .main, in: .common).autoconnect()

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            ForEach(PermissionKind.allCases) { kind in
                let state = perms.state(kind)
                HStack(alignment: .top, spacing: 10) {
                    Circle().fill(color(state)).frame(width: 10, height: 10).padding(.top, 4)
                    VStack(alignment: .leading, spacing: 2) {
                        HStack {
                            Text(kind.title).bold()
                            if !kind.required { Text("optional").font(.caption).foregroundStyle(.secondary) }
                        }
                        Text(kind.why).font(.caption).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
                    }
                    Spacer()
                    Text(state.label).font(.caption).foregroundStyle(.secondary)
                    if state == .granted {
                        Button("Open Settings") { perms.openSettings(kind) }.controlSize(.small)
                    } else {
                        Button(state == .notDetermined ? "Allow..." : "Open Settings") { perms.request(kind) }
                            .controlSize(.small)
                    }
                }
            }
        }
        .onAppear { perms.refresh() }
        .onReceive(timer) { _ in perms.refresh() }
    }

    private func color(_ s: PermissionState) -> Color {
        switch s {
        case .granted: return .green
        case .denied: return .red
        case .notDetermined: return .orange
        case .unknown: return .gray
        }
    }
}

private struct ReadyPage: View {
    @EnvironmentObject var model: AppModel
    @ObservedObject private var perms = AppModel.shared.permissions
    @ObservedObject private var setup = AppModel.shared.setup

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text("Ready").font(.title2.bold())
            if !setup.allOK || !perms.requiredGranted {
                Label("Some checks aren't green yet. You can finish now and come back with Setup in the menu.",
                      systemImage: "exclamationmark.triangle").foregroundStyle(.orange)
                    .fixedSize(horizontal: false, vertical: true)
            }
            Text("VoxOS lives in the menu bar. Click its microphone icon and press Start listening, then say:")
            Text("\"Vox, open Safari\"").font(.title3.monospaced())
            Text(model.settings.pushToTalk
                 ? "Push-to-talk is on: hold \(model.settings.hotkey) while you speak."
                 : "Press \(model.settings.hotkey) anywhere to start or stop listening. Push-to-talk can be turned on in Settings.")
                .foregroundStyle(.secondary)
            Text("The first start loads the speech model and the planner, which takes a few seconds.")
                .font(.callout).foregroundStyle(.secondary)
        }
        .onAppear {
            perms.refresh()
            setup.refresh(settings: model.settings)
        }
    }
}
