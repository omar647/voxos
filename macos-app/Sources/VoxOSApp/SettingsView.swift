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
                if model.settings.planner == .claude || model.settings.planner == .auto {
                    TextField("Claude API key (Keychain service)", text: $model.settings.apiKeyKeychainService,
                              prompt: Text("voxos-anthropic"))
                    Text("Optional. The backend reads the key from this login-Keychain item (read only; nothing is ever written to your Keychain). Store it once in Terminal: security add-generic-password -s voxos-anthropic -a \"$USER\" -w")
                        .font(.caption).foregroundStyle(.secondary).textSelection(.enabled)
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
    @EnvironmentObject var model: AppModel
    /// The backend's own answer (`voxos policy --json --policy normal`); until it comes, or if it can't be had,
    /// the built-in summary below.
    @State private var report: PolicyReport?
    @State private var problem: String?

    private var policy: PolicySummary { report.map(PolicySummary.init(report:)) ?? .normal }

    var body: some View {
        Form {
            Section("Confirmations") {
                LabeledContent("Safety confirmations", value: policy.confirmationsOn ? "On" : "Off")
                LabeledContent("Policy", value: policy.mode)
                if let r = report {
                    Text("This policy \(r.modeText).")
                        .font(.caption).foregroundStyle(.secondary)
                    LabeledContent("Capabilities", value: r.capabilities.granted.joined(separator: ", "))
                    if !r.alwaysConfirmed.isEmpty {
                        LabeledContent("Always confirmed", value: r.alwaysConfirmed.joined(separator: ", "))
                    }
                    LabeledContent("Steps per request", value: "at most \(r.maxActionsPerTurn)")
                }
                Text("Read-only: the app always runs the backend with this policy, and confirmations can't be turned off here.")
                    .font(.caption).foregroundStyle(.secondary)
            }
            Section("What is checked") {
                ForEach(policy.rules, id: \.self) { rule in
                    Label(rule, systemImage: "checkmark.shield").fixedSize(horizontal: false, vertical: true)
                }
                Text(PolicySummary.strictNote).font(.caption).foregroundStyle(.secondary)
                Text(sourceNote)
                    .font(.caption2).foregroundStyle(.tertiary).fixedSize(horizontal: false, vertical: true)
            }
        }
        .formStyle(.grouped)
        .onAppear(perform: load)
        .onChange(of: model.settings.backendPath) { _, _ in load() }
    }

    private var sourceNote: String {
        if report != nil { return "From the backend (voxos policy --json)." }
        guard let why = problem else { return "Built-in summary." }
        return "Built-in summary: the backend's own description isn't available (\(why))."
    }

    private func load() {
        model.loadPolicy { r, why in
            report = r
            problem = why
        }
    }
}

private struct DataSettings: View {
    @EnvironmentObject var model: AppModel
    @State private var pending: DataRetention.Kind?
    @State private var message = ""
    @State private var refresh = 0
    @State private var privacyOutput = ""
    @State private var clearAllPreview: String?
    @State private var busy = false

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
            Section("Clear my data") {
                Text("Everything VoxOS keeps about you, with the backend's own retention rules (voxos privacy): what you said and did, the audit log, recordings, the one-shot memory, taught skills, plus this app's log. Old files are pruned automatically: 30 days for logs.")
                    .font(.caption).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
                HStack {
                    Button("Show what's stored") { run(.show) }
                    Spacer()
                    Button("Clear all my data...", role: .destructive) { previewClearAll() }
                        .disabled(model.isRunning)
                }
                .disabled(busy)
                if model.isRunning {
                    Text("Stop listening before clearing.").font(.caption).foregroundStyle(.secondary)
                }
                if !privacyOutput.isEmpty {
                    ScrollView {
                        Text(privacyOutput).font(.caption2.monospaced()).textSelection(.enabled)
                            .frame(maxWidth: .infinity, alignment: .leading)
                    }
                    .frame(maxHeight: 160)
                }
            }
        }
        .formStyle(.grouped)
        .confirmationDialog("Clear all your VoxOS data?", isPresented: Binding(
            get: { clearAllPreview != nil }, set: { if !$0 { clearAllPreview = nil } })) {
            Button("Clear everything", role: .destructive) {
                clearAllPreview = nil
                clearAll()
            }
        } message: {
            Text((clearAllPreview ?? "") + "\n\nThis can't be undone. The local model stays; it no longer retrains from what was cleared.")
        }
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

    private func run(_ action: PrivacyCommand.Action) {
        busy = true
        model.privacy(action) { status, output in
            busy = false
            privacyOutput = status == 0 ? output : "voxos privacy failed (status \(status)):\n\(output)"
        }
    }

    /// First the backend's dry run (lists what would go), then a confirmation, then the real clear.
    private func previewClearAll() {
        busy = true
        model.privacy(.previewClearAll) { status, output in
            busy = false
            if status == 0 {
                clearAllPreview = output.split(separator: "\n").first.map(String.init) ?? output
            } else {
                privacyOutput = "voxos privacy failed (status \(status)):\n\(output)"
            }
        }
    }

    private func clearAll() {
        busy = true
        model.privacy(.clearAll) { status, output in
            busy = false
            var text = status == 0 ? output : "voxos privacy failed (status \(status)):\n\(output)"
            if status == 0 {
                let n = (try? DataRetention(backendPath: model.settings.backendPath).clear(.appLog)) ?? 0
                text += "\nremoved \(n) app log file(s)"
            }
            privacyOutput = text
            refresh += 1
        }
    }
}
