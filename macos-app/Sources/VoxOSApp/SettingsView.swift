import AppKit
import SwiftUI
import VoxOSCore

struct SettingsView: View {
    var body: some View {
        TabView {
            GeneralSettings().tabItem { Label("General", systemImage: "gearshape") }
            SafetySettings().tabItem { Label("Safety", systemImage: "checkmark.shield") }
            PermissionList().padding(20).tabItem { Label("Permissions", systemImage: "lock.shield") }
            DataSettings().tabItem { Label("Data", systemImage: "externaldrive") }
        }
        .padding(12)
        .frame(minWidth: 580, minHeight: 500)
    }
}

private struct GeneralSettings: View {
    @EnvironmentObject var model: AppModel
    @State private var hotkeyText = ""

    var body: some View {
        Form {
            Section("Backend") {
                BackendFolderPicker()
                Picker("Planner", selection: $model.settings.planner) {
                    ForEach(Planner.allCases) { Text($0.title).tag($0) }
                }
                TextField("Ollama model", text: $model.settings.ollamaModel)
                if model.settings.planner == .claude {
                    Text("Claude needs ANTHROPIC_API_KEY in the backend's environment. Apps started from Finder don't see your shell's variables; see the README.")
                        .font(.caption).foregroundStyle(.secondary)
                }
            }
            Section("Listening") {
                Toggle("Push-to-talk (hold the hotkey while speaking)", isOn: $model.settings.pushToTalk)
                Toggle("Require the wake word (\"Vox, ...\")", isOn: $model.settings.wakeWord)
                    .disabled(model.settings.pushToTalk)
                HStack {
                    TextField("Hotkey", text: $hotkeyText, prompt: Text(AppSettings.defaultHotkey))
                        .onSubmit(applyHotkey)
                    Button("Apply", action: applyHotkey)
                }
                if let err = model.hotkeyError {
                    Text(err).font(.caption).foregroundStyle(.red)
                } else if let hk = try? Hotkey.parse(model.settings.hotkey) {
                    Text(model.settings.pushToTalk ? "Hold \(hk.display) to talk." : "\(hk.display) starts and stops listening.")
                        .font(.caption).foregroundStyle(.secondary)
                }
                Text("Changes apply the next time listening starts.").font(.caption).foregroundStyle(.secondary)
            }
            if !model.lastCommand.isEmpty {
                Section("Last command") {
                    Text(model.lastCommand).font(.system(.caption, design: .monospaced)).textSelection(.enabled)
                }
            }
        }
        .formStyle(.grouped)
        .onAppear { hotkeyText = model.settings.hotkey }
    }

    private func applyHotkey() {
        model.settings.hotkey = hotkeyText.trimmingCharacters(in: .whitespaces).isEmpty
            ? AppSettings.defaultHotkey : hotkeyText
    }
}

private struct SafetySettings: View {
    private let policy = PolicySummary.normal

    var body: some View {
        Form {
            Section("Confirmations") {
                LabeledContent("Safety confirmations", value: policy.confirmationsOn ? "On" : "Off")
                LabeledContent("Policy", value: policy.mode)
                Text("Read-only: the app always runs the backend with this policy, and confirmations can't be turned off here.")
                    .font(.caption).foregroundStyle(.secondary)
            }
            Section("What is checked") {
                ForEach(policy.rules, id: \.self) { rule in
                    Label(rule, systemImage: "checkmark.shield").fixedSize(horizontal: false, vertical: true)
                }
                Text(PolicySummary.strictNote).font(.caption).foregroundStyle(.secondary)
            }
        }
        .formStyle(.grouped)
    }
}

private struct DataSettings: View {
    @EnvironmentObject var model: AppModel
    @State private var pending: DataRetention.Kind?
    @State private var message = ""
    @State private var refresh = 0

    var body: some View {
        let retention = DataRetention(backendPath: model.settings.backendPath)
        Form {
            Section("Stored on this Mac") {
                ForEach(DataRetention.Kind.allCases) { kind in
                    let usage = retention.usage(kind)
                    HStack(alignment: .top) {
                        VStack(alignment: .leading, spacing: 2) {
                            Text(kind.title)
                            Text(kind.note).font(.caption).foregroundStyle(.secondary)
                                .fixedSize(horizontal: false, vertical: true)
                            Text(retention.directory(kind)?.path ?? "Set the VoxOS folder first")
                                .font(.caption2.monospaced()).foregroundStyle(.tertiary).textSelection(.enabled)
                        }
                        Spacer()
                        Text("\(usage.files) files, \(ByteCountFormatter.string(fromByteCount: usage.bytes, countStyle: .file))")
                            .font(.caption).foregroundStyle(.secondary)
                        Button("Clear...") { pending = kind }
                            .disabled(usage.files == 0 || (kind != .appLog && model.isRunning))
                    }
                }
                .id(refresh)
                if model.isRunning {
                    Text("Stop listening before clearing the backend's logs.").font(.caption).foregroundStyle(.secondary)
                }
                if !message.isEmpty { Text(message).font(.caption) }
            }
        }
        .formStyle(.grouped)
        .confirmationDialog("Clear \(pending?.title ?? "")?", isPresented: Binding(
            get: { pending != nil }, set: { if !$0 { pending = nil } })) {
            Button("Clear", role: .destructive) {
                if let kind = pending {
                    do {
                        let n = try retention.clear(kind)
                        message = "Removed \(n) item(s) from \(kind.title.lowercased())."
                    } catch {
                        message = "Could not clear: \(error.localizedDescription)"
                    }
                }
                pending = nil
                refresh += 1
            }
        } message: {
            Text((pending?.note ?? "") + " This can't be undone.")
        }
    }
}
