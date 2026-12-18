import AppKit
import SwiftUI
import VoxOSCore

struct MenuView: View {
    @EnvironmentObject var model: AppModel
    @State private var answerText = ""
    @State private var requestText = ""

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack {
                Image(systemName: model.state.status.symbol)
                    .foregroundStyle(color(model.state.status))
                Text(model.state.status.title).font(.headline)
                Spacer()
                if model.settings.pushToTalk && model.isRunning {
                    Text(model.state.pushToTalkHeld ? "Recording" : "Hold \(hotkeyDisplay) to talk")
                        .font(.caption).foregroundStyle(.secondary)
                }
            }

            Button {
                model.toggle()
            } label: {
                Label(model.isRunning ? "Stop listening" : "Start listening",
                      systemImage: model.isRunning ? "stop.circle" : "mic.circle")
                    .frame(maxWidth: .infinity)
            }
            .controlSize(.large)
            .buttonStyle(.borderedProminent)
            .tint(model.isRunning ? .red : .accentColor)

            if let err = model.startError {
                Text(err).font(.caption).foregroundStyle(.red).fixedSize(horizontal: false, vertical: true)
            }

            if !model.state.currentStep.isEmpty {
                HStack {
                    Text("Step: \(model.state.currentStep)").font(.caption).foregroundStyle(.secondary)
                    Spacer()
                    if model.canAnswerInApp && model.state.status == .acting {
                        Button("Cancel") { model.cancelTurn() }.controlSize(.small)
                    }
                }
            }

            if let c = model.state.pendingConfirm {
                GroupBox {
                    VStack(alignment: .leading, spacing: 8) {
                        Label(c.question, systemImage: "questionmark.circle")
                            .fixedSize(horizontal: false, vertical: true)
                        Text("Say yes or no, or answer here.").font(.caption).foregroundStyle(.secondary)
                        HStack {
                            Button("Cancel", role: .cancel) { model.answerConfirm(false) }
                                .keyboardShortcut(.cancelAction)
                            Spacer()
                            Button("Confirm") { model.answerConfirm(true) }
                                .buttonStyle(.borderedProminent)
                        }
                        .disabled(!model.canAnswerInApp)
                    }
                }
            }

            if let q = model.state.pendingAsk {
                GroupBox {
                    VStack(alignment: .leading, spacing: 8) {
                        Label(q.question, systemImage: "questionmark.bubble")
                            .fixedSize(horizontal: false, vertical: true)
                        HStack {
                            TextField("Your answer (or say it)", text: $answerText)
                                .onSubmit(sendAnswer)
                            Button("Send", action: sendAnswer)
                                .disabled(answerText.trimmingCharacters(in: .whitespaces).isEmpty)
                        }
                        .disabled(!model.canAnswerInApp)
                    }
                }
            }

            if model.isRunning && model.canAnswerInApp {
                HStack {
                    TextField("Type a request", text: $requestText)
                        .onSubmit(sendRequest)
                    Button("Do it", action: sendRequest)
                        .disabled(requestText.trimmingCharacters(in: .whitespaces).isEmpty)
                }
                .disabled(!model.canTypeRequest)
            }

            if !model.state.plannerProblem.isEmpty {
                Label("Local planner model not in use: \(model.state.plannerProblem). Running on the rules planner "
                      + "until it is fixed (voxos model check).", systemImage: "exclamationmark.triangle")
                    .font(.caption).foregroundStyle(.orange).fixedSize(horizontal: false, vertical: true)
                    .textSelection(.enabled)
            }

            GroupBox("You said") {
                Text(model.state.lastTranscript.isEmpty ? "Nothing yet" : model.state.lastTranscript)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .foregroundStyle(model.state.lastTranscript.isEmpty ? .secondary : .primary)
                    .textSelection(.enabled)
            }
            GroupBox("VoxOS replied") {
                HStack(alignment: .top) {
                    if !model.state.lastReply.isEmpty {
                        Image(systemName: model.state.lastReplyDone ? "checkmark.circle" : "xmark.circle")
                            .foregroundStyle(model.state.lastReplyDone ? .green : .orange)
                    }
                    Text(model.state.lastReply.isEmpty ? "Nothing yet" : model.state.lastReply)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .foregroundStyle(model.state.lastReply.isEmpty ? .secondary : .primary)
                        .textSelection(.enabled)
                }
            }
            if !model.state.lastWarning.isEmpty {
                Text(model.state.lastWarning).font(.caption).foregroundStyle(.orange).lineLimit(3)
            }

            Divider()
            HStack {
                Button("Log") { Windows.shared.showLog() }
                Button("Settings") { Windows.shared.showSettings() }
                Button("Setup") { Windows.shared.showOnboarding() }
                Spacer()
                Button("Quit") { NSApp.terminate(nil) }
            }
        }
        .padding(14)
        .frame(width: 340)
    }

    private func sendRequest() {
        guard model.canTypeRequest else { return }
        model.sendTypedRequest(requestText)
        requestText = ""
    }

    private func sendAnswer() {
        model.answerQuestion(answerText)
        answerText = ""
    }

    private var hotkeyDisplay: String {
        (try? Hotkey.parse(model.settings.hotkey))?.display ?? model.settings.hotkey
    }

    private func color(_ s: BackendStatus) -> Color {
        switch s {
        case .stopped: return .secondary
        case .starting: return .yellow
        case .listening: return .green
        case .ready: return .secondary
        case .thinking: return .blue
        case .acting: return .purple
        case .confirming, .asking: return .orange
        case .failed: return .red
        }
    }
}

struct LogView: View {
    @EnvironmentObject var model: AppModel
    @State private var filter = ""
    @State private var follow = true

    var body: some View {
        VStack(spacing: 0) {
            HStack {
                TextField("Filter", text: $filter).textFieldStyle(.roundedBorder).frame(maxWidth: 240)
                Toggle("Follow", isOn: $follow)
                Spacer()
                Button("Copy all") {
                    NSPasteboard.general.clearContents()
                    NSPasteboard.general.setString(model.log.text, forType: .string)
                }
                Button("Reveal log file") {
                    NSWorkspace.shared.activateFileViewerSelecting([DataRetention.defaultAppLogDirectory])
                }
                Button("Clear view") { model.clearLogView() }
            }
            .padding(8)
            Divider()
            ScrollViewReader { proxy in
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 1) {
                        ForEach(lines) { line in
                            Text(line.text)
                                .font(.system(.caption, design: .monospaced))
                                .foregroundStyle(line.isError ? .red : .primary)
                                .frame(maxWidth: .infinity, alignment: .leading)
                                .textSelection(.enabled)
                                .id(line.id)
                        }
                    }
                    .padding(8)
                }
                .onChange(of: model.log.lines.last?.id) { _, last in
                    if follow, let last { proxy.scrollTo(last, anchor: .bottom) }
                }
            }
            if !model.lastCommand.isEmpty {
                Divider()
                Text(model.lastCommand).font(.system(.caption2, design: .monospaced)).foregroundStyle(.secondary)
                    .lineLimit(1).truncationMode(.middle).padding(6).textSelection(.enabled)
            }
        }
    }

    private var lines: [LogBuffer.Line] {
        filter.isEmpty ? model.log.lines : model.log.lines.filter { $0.text.localizedCaseInsensitiveContains(filter) }
    }
}
