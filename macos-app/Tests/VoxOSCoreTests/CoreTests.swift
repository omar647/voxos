import XCTest
@testable import VoxOSCore

final class BackendCommandTests: XCTestCase {
    private func settings(_ f: (inout AppSettings) -> Void = { _ in }) -> AppSettings {
        var s = AppSettings(backendPath: "/Users/me/voxos")
        f(&s)
        return s
    }

    func testDefaultListenCommand() throws {
        let cmd = try BackendCommand.listen(settings: settings(), baseEnvironment: ["PATH": "/usr/bin", "HOME": "/Users/me"],
                                            fileExists: { _ in true })
        XCTAssertEqual(cmd.executable, "/Users/me/voxos/voxos")
        XCTAssertEqual(cmd.arguments, ["listen", "--backend", "mac", "--planner", "auto", "--policy", "normal",
                                       "--events", "jsonl"])
        XCTAssertEqual(cmd.workingDirectory, "/Users/me/voxos")
        XCTAssertEqual(cmd.environment["NO_COLOR"], "1")
        XCTAssertEqual(cmd.environment["PYTHONUNBUFFERED"], "1")
        XCTAssertEqual(cmd.environment["HOME"], "/Users/me")
        XCTAssertNil(cmd.environment["VOXOS_OLLAMA_MODEL"])
        XCTAssertTrue(cmd.environment["PATH"]!.hasPrefix("/usr/bin:"))
        XCTAssertTrue(cmd.environment["PATH"]!.contains("/opt/homebrew/bin"))
    }

    func testPolicyIsAlwaysNormalNeverYolo() throws {
        for p in Planner.allCases {
            for events in [true, false] {
                for ptt in [true, false] {
                    let cmd = try BackendCommand.listen(settings: settings { $0.planner = p; $0.wakeWord = false; $0.pushToTalk = ptt },
                                                        events: events, parentPid: 123, baseEnvironment: [:],
                                                        fileExists: { _ in true })
                    XCTAssertEqual(cmd.arguments.filter { $0 == "--policy" }.count, 1)
                    XCTAssertEqual(cmd.arguments[cmd.arguments.firstIndex(of: "--policy")! + 1], "normal")
                    XCTAssertFalse(cmd.arguments.contains("yolo"))
                    XCTAssertEqual(cmd.arguments[4], p.rawValue)
                }
            }
        }
        XCTAssertEqual(BackendCommand.policy, "normal")
    }

    func testEventsParentPidAndKeychain() throws {
        let cmd = try BackendCommand.listen(settings: settings { $0.apiKeyKeychainService = " voxos-anthropic " },
                                            events: true, parentPid: 4242, baseEnvironment: [:], fileExists: { _ in true })
        XCTAssertEqual(Array(cmd.arguments.suffix(6)),
                       ["--events", "jsonl", "--parent-pid", "4242", "--api-key-keychain", "voxos-anthropic"])
        let rules = try BackendCommand.listen(settings: settings { $0.planner = .rules; $0.apiKeyKeychainService = "k" },
                                              events: true, parentPid: 4242, baseEnvironment: [:], fileExists: { _ in true })
        XCTAssertFalse(rules.arguments.contains("--api-key-keychain"))     // no Claude, no key lookup
        let noPid = try BackendCommand.listen(settings: settings(), events: true, parentPid: 1, baseEnvironment: [:],
                                              fileExists: { _ in true })
        XCTAssertFalse(noPid.arguments.contains("--parent-pid"))           // launchd is never "the app"
    }

    func testFallbackCommandHasNoNewFlags() throws {
        let cmd = try BackendCommand.listen(settings: settings { $0.apiKeyKeychainService = "k"; $0.pushToTalk = true },
                                            events: false, parentPid: 4242, baseEnvironment: [:], fileExists: { _ in true })
        XCTAssertEqual(cmd.arguments, ["listen", "--backend", "mac", "--planner", "auto", "--policy", "normal", "--ptt"])
    }

    func testPushToTalkAndWakeWord() throws {
        let ptt = try BackendCommand.listen(settings: settings { $0.pushToTalk = true; $0.wakeWord = false },
                                            baseEnvironment: [:], fileExists: { _ in true })
        XCTAssertTrue(ptt.arguments.contains("--ptt"))
        XCTAssertFalse(ptt.arguments.contains("--no-wake"))
        let noWake = try BackendCommand.listen(settings: settings { $0.wakeWord = false }, events: false,
                                               baseEnvironment: [:], fileExists: { _ in true })
        XCTAssertEqual(noWake.arguments.last, "--no-wake")
    }

    func testCustomOllamaModelGoesInEnvironment() throws {
        let cmd = try BackendCommand.listen(settings: settings { $0.ollamaModel = " llama3.1:8b " },
                                            baseEnvironment: [:], fileExists: { _ in true })
        XCTAssertEqual(cmd.environment["VOXOS_OLLAMA_MODEL"], "llama3.1:8b")
    }

    func testTildeExpandedAndErrors() throws {
        let cmd = try BackendCommand.listen(settings: AppSettings(backendPath: "~/voxos"), baseEnvironment: [:],
                                            fileExists: { _ in true })
        XCTAssertEqual(cmd.workingDirectory, NSHomeDirectory() + "/voxos")
        XCTAssertThrowsError(try BackendCommand.listen(settings: AppSettings(backendPath: "  "), baseEnvironment: [:],
                                                       fileExists: { _ in true })) {
            XCTAssertEqual($0 as? BackendCommand.BuildError, .noBackendPath)
        }
        XCTAssertThrowsError(try BackendCommand.listen(settings: settings(), baseEnvironment: [:], fileExists: { _ in false })) {
            XCTAssertEqual($0 as? BackendCommand.BuildError, .launcherMissing("/Users/me/voxos/voxos"))
        }
    }

    func testDisplayStringQuotesSpaces() throws {
        let cmd = try BackendCommand.listen(settings: AppSettings(backendPath: "/Users/me/my code/voxos"),
                                            baseEnvironment: [:], fileExists: { _ in true })
        XCTAssertEqual(cmd.displayString,
                       "cd '/Users/me/my code/voxos' && '/Users/me/my code/voxos/voxos' listen --backend mac --planner auto"
                       + " --policy normal --events jsonl")
    }

    func testMergedPathDoesNotDuplicate() {
        let p = BackendCommand.mergedPath("/opt/homebrew/bin:/custom")
        XCTAssertEqual(p.split(separator: ":").filter { $0 == "/opt/homebrew/bin" }.count, 1)
        XCTAssertTrue(p.hasPrefix("/opt/homebrew/bin:/custom:"))
        XCTAssertEqual(BackendCommand.mergedPath(nil), BackendCommand.extraPathEntries.joined(separator: ":"))
    }
}

final class StatusParserTests: XCTestCase {
    func testTranscriptWithConfidence() {
        XCTAssertEqual(StatusParser.parse("heard> open safari (0.93)"), .transcript("open safari", 0.93))
        XCTAssertEqual(StatusParser.parse("heard> what is (this) thing"), .transcript("what is (this) thing", nil))
    }

    func testReply() {
        XCTAssertEqual(StatusParser.parse("  > Opened Safari.  [done; total=5ms]"), .reply("Opened Safari.", done: true))
        XCTAssertEqual(StatusParser.parse("  > I couldn't find that.  [not done; stt=300ms plan=20ms]"),
                       .reply("I couldn't find that.", done: false))
        XCTAssertEqual(StatusParser.parse("  > Hi"), .reply("Hi", done: true))
    }

    func testStripsColour() {
        XCTAssertEqual(StatusParser.parse("\u{1B}[34mheard> hi\u{1B}[0m\u{1B}[2m (0.50)\u{1B}[0m"), .transcript("hi", 0.5))
        XCTAssertEqual(StatusParser.parse("  \u{1B}[1m> Done.\u{1B}[0m  [\u{1B}[32mdone\u{1B}[0m; total=1ms]"),
                       .reply("Done.", done: true))
    }

    func testLifecycleLines() {
        XCTAssertEqual(StatusParser.parse("Loading speech model..."), .loading("Loading speech model..."))
        XCTAssertEqual(StatusParser.parse("Loading qwen2.5:7b..."), .loading("Loading qwen2.5:7b..."))
        XCTAssertEqual(StatusParser.parse("Speech model: hybrid (Parakeet, Whisper turbo when unsure)"),
                       .loading("Speech model: hybrid (Parakeet, Whisper turbo when unsure)"))
        XCTAssertEqual(StatusParser.parse("Listening. Ctrl-C to quit. Start each request with \"Vox\", e.g. \"Vox, open Safari\"."), .ready)
        XCTAssertEqual(StatusParser.parse("  [listening]"), .pttChanged(true))
        XCTAssertEqual(StatusParser.parse("  [stopped]"), .pttChanged(false))
    }

    func testPlanRouterAndSteps() {
        XCTAssertEqual(StatusParser.parse("  router 2.5ms: new_terminal(1.00) | volume_set(1.00) level='20'"), .routing)
        XCTAssertEqual(StatusParser.parse("  escalate: rules: the plan leaves out part of the request"), .routing)
        XCTAssertEqual(StatusParser.parse("  plan [rules]"), .plan("rules"))
        XCTAssertEqual(StatusParser.parse("  plan [ollama] some notes"), .plan("ollama"))
        XCTAssertEqual(StatusParser.parse("    ok open_app (12ms) -> opened Safari"),
                       .step(tool: "open_app", outcome: .ok, detail: "opened Safari"))
        XCTAssertEqual(StatusParser.parse("    FAIL click (3ms) no button named Send"),
                       .step(tool: "click", outcome: .failed, detail: "no button named Send"))
        XCTAssertEqual(StatusParser.parse("    skip set_volume (0ms)"), .step(tool: "set_volume", outcome: .skipped, detail: ""))
        // a plan action line ("- tool {...}") is not a step
        XCTAssertEqual(StatusParser.parse("    - open_app {\"name\": \"Safari\"}"), .other("- open_app {\"name\": \"Safari\"}"))
        // "ok" as an ordinary word is not a step
        XCTAssertEqual(StatusParser.parse("ok so that is it"), .other("ok so that is it"))
    }

    func testWarnings() {
        XCTAssertEqual(StatusParser.parse("  [error] mic stalled"), .warning("[error] mic stalled"))
        XCTAssertEqual(StatusParser.parse("  [cancel] "), .warning("[cancel]"))
        XCTAssertEqual(StatusParser.parse("Traceback (most recent call last):"), .warning("Traceback (most recent call last):"))
        XCTAssertEqual(StatusParser.parse("ModuleNotFoundError: No module named 'mlx'"),
                       .warning("ModuleNotFoundError: No module named 'mlx'"))
        XCTAssertEqual(StatusParser.parse("  (ignored 'hello there': no wake word)"), .ignored("(ignored 'hello there': no wake word)"))
    }
}

final class BackendStateTests: XCTestCase {
    func testATurn() {
        var s = BackendState()
        XCTAssertEqual(s.status, .stopped)
        s.processStarted()
        XCTAssertEqual(s.status, .starting)
        for line in ["Loading speech model...", "Listening. Ctrl-C to quit."] { s.apply(StatusParser.parse(line)) }
        XCTAssertEqual(s.status, .listening)
        s.apply(StatusParser.parse("heard> open notes (0.91)"))
        XCTAssertEqual(s.status, .thinking)
        XCTAssertEqual(s.lastTranscript, "open notes")
        s.apply(StatusParser.parse("  plan [rules]"))
        XCTAssertEqual(s.status, .acting)
        s.apply(StatusParser.parse("    FAIL open_app (5ms) not installed"))
        XCTAssertEqual(s.currentStep, "open_app (failed)")
        s.apply(StatusParser.parse("  > Notes isn't installed.  [not done; total=9ms]"))
        XCTAssertEqual(s.status, .listening)
        XCTAssertEqual(s.lastReply, "Notes isn't installed.")
        XCTAssertFalse(s.lastReplyDone)
        XCTAssertEqual(s.currentStep, "")
    }

    func testIgnoredGoesBackToListening() {
        var s = BackendState()
        s.processStarted()
        s.apply(.ready)
        s.apply(.transcript("hello", nil))
        s.apply(.ignored("(ignored 'hello': no wake word)"))
        XCTAssertEqual(s.status, .listening)
    }

    func testExit() {
        var s = BackendState()
        s.processStarted()
        s.apply(.ready)
        s.apply(.pttChanged(true))
        s.processExited(code: 0, requested: true)
        XCTAssertEqual(s.status, .stopped)
        XCTAssertFalse(s.pushToTalkHeld)
        s.processStarted()
        XCTAssertEqual(s.lastWarning, "")
        s.processExited(code: 1, requested: false)
        XCTAssertEqual(s.status, .failed)
        XCTAssertTrue(s.lastWarning.contains("status 1"))
        s.processStarted()
        s.processExited(code: 15, requested: true)      // stopped by us: not an error
        XCTAssertEqual(s.status, .stopped)
    }
}

final class SettingsTests: XCTestCase {
    private var suite: String!
    private var defaults: UserDefaults!

    override func setUp() {
        suite = "voxos.tests.\(UUID().uuidString)"
        defaults = UserDefaults(suiteName: suite)
    }

    override func tearDown() {
        defaults.removePersistentDomain(forName: suite)
    }

    func testRoundTrip() {
        let store = SettingsStore(defaults: defaults)
        var s = AppSettings(backendPath: "/x/voxos", planner: .rules, pushToTalk: true, hotkey: "cmd+shift+v",
                            wakeWord: false, ollamaModel: "m:1", onboardingComplete: true)
        store.save(s)
        XCTAssertEqual(store.load(fileExists: { _ in false }), s)
        s.planner = .claude
        store.save(s)
        XCTAssertEqual(SettingsStore(defaults: defaults).load().planner, .claude)
    }

    func testFirstRunGuessesBackend() {
        let store = SettingsStore(defaults: defaults)
        let s = store.load(fileExists: { $0 == "/Users/me/voxos/voxos" }, home: "/Users/me")
        XCTAssertEqual(s.backendPath, "/Users/me/voxos")
        XCTAssertFalse(s.onboardingComplete)
        XCTAssertEqual(s.hotkey, AppSettings.defaultHotkey)
        XCTAssertEqual(store.load(fileExists: { _ in false }, home: "/Users/me").backendPath, "")
        // Desktop/voxos is preferred over ~/voxos
        XCTAssertEqual(store.load(fileExists: { _ in true }, home: "/Users/me").backendPath, "/Users/me/Desktop/voxos")
    }

    func testOldOrPartialDataStillLoads() throws {
        let partial = #"{"backendPath":"/a","planner":"nonsense"}"#
        defaults.set(Data(partial.utf8), forKey: SettingsStore.key)
        let s = SettingsStore(defaults: defaults).load()
        XCTAssertEqual(s.backendPath, "/a")
        XCTAssertEqual(s.planner, .auto)
        XCTAssertEqual(s.ollamaModel, AppSettings.defaultOllamaModel)
        XCTAssertTrue(s.wakeWord)
    }

    func testReset() {
        let store = SettingsStore(defaults: defaults)
        store.save(AppSettings(backendPath: "/a", onboardingComplete: true))
        store.reset()
        XCTAssertFalse(store.load(fileExists: { _ in false }).onboardingComplete)
    }
}

final class HotkeyTests: XCTestCase {
    func testParse() throws {
        let h = try Hotkey.parse("ctrl+option+space")
        XCTAssertEqual(h.keyCode, 49)
        XCTAssertEqual(h.modifiers, Hotkey.control | Hotkey.option)
        XCTAssertEqual(h.display, "⌃⌥Space")
        let v = try Hotkey.parse("Cmd + Shift + V")
        XCTAssertEqual(v.keyCode, 9)
        XCTAssertEqual(v.display, "⇧⌘V")
        XCTAssertEqual(try Hotkey.parse("f13").display, "F13")
        XCTAssertEqual(try Hotkey.parse("alt+5").keyCode, 23)
    }

    func testErrors() {
        XCTAssertThrowsError(try Hotkey.parse("")) { XCTAssertEqual($0 as? Hotkey.ParseError, .empty) }
        XCTAssertThrowsError(try Hotkey.parse("ctrl+banana")) { XCTAssertEqual($0 as? Hotkey.ParseError, .unknownKey("banana")) }
        XCTAssertThrowsError(try Hotkey.parse("hyper+a")) { XCTAssertEqual($0 as? Hotkey.ParseError, .unknownModifier("hyper")) }
        XCTAssertThrowsError(try Hotkey.parse("shift+a")) { XCTAssertEqual($0 as? Hotkey.ParseError, .noModifier) }
        XCTAssertThrowsError(try Hotkey.parse("space")) { XCTAssertEqual($0 as? Hotkey.ParseError, .noModifier) }
    }
}

final class EnvironmentProbeTests: XCTestCase {
    func testBackendChecks() {
        let ok = EnvironmentProbe(fileExists: { _ in true }, isExecutable: { _ in true }, home: "/h")
            .backendChecks(backendPath: "/h/voxos")
        XCTAssertTrue(ok.allSatisfy(\.ok))
        XCTAssertTrue(ok.allSatisfy { $0.fixCommand == nil })

        let noVenv = EnvironmentProbe(fileExists: { _ in true }, isExecutable: { _ in false }, home: "/h")
            .backendChecks(backendPath: "/h/my voxos")
        XCTAssertTrue(noVenv[0].ok)
        XCTAssertFalse(noVenv[1].ok)
        XCTAssertEqual(noVenv[1].fixCommand,
                       "cd '/h/my voxos' && uv venv --python 3.12 .venv && uv pip install --python .venv/bin/python -e '.[dev]'")

        let unset = EnvironmentProbe(fileExists: { _ in false }, isExecutable: { _ in false }, home: "/h")
            .backendChecks(backendPath: "")
        XCTAssertFalse(unset[0].ok)
        XCTAssertFalse(unset[1].ok)
    }

    func testModelNamesAndMatching() {
        let json = Data(#"{"models":[{"name":"qwen2.5:7b","size":1},{"name":"llava"}]}"#.utf8)
        XCTAssertEqual(EnvironmentProbe.modelNames(json), ["qwen2.5:7b", "llava"])
        XCTAssertEqual(EnvironmentProbe.modelNames(Data("garbage".utf8)), [])
        XCTAssertTrue(EnvironmentProbe.hasModel("qwen2.5:7b", in: ["qwen2.5:7b"]))
        XCTAssertFalse(EnvironmentProbe.hasModel("qwen2.5:7b", in: ["qwen2.5:3b", "qwen2.5:7b-instruct"]))
        XCTAssertTrue(EnvironmentProbe.hasModel("llava", in: ["llava:latest"]))
        XCTAssertTrue(EnvironmentProbe.hasModel("llava:latest", in: ["llava"]))
    }

    func testOllamaChecks() {
        let probe = EnvironmentProbe(fileExists: { _ in false }, isExecutable: { _ in false }, home: "/h")
        let down = probe.ollamaChecks(tagsJSON: nil, model: "qwen2.5:7b")
        XCTAssertEqual(down.map(\.ok), [false, false])
        XCTAssertEqual(down[1].fixCommand, "ollama pull qwen2.5:7b")
        let missing = probe.ollamaChecks(tagsJSON: Data(#"{"models":[{"name":"llama3:8b"}]}"#.utf8), model: "qwen2.5:7b")
        XCTAssertEqual(missing.map(\.ok), [true, false])
        XCTAssertTrue(missing[1].detail.contains("llama3:8b"))
        let have = probe.ollamaChecks(tagsJSON: Data(#"{"models":[{"name":"qwen2.5:7b"}]}"#.utf8), model: "qwen2.5:7b")
        XCTAssertEqual(have.map(\.ok), [true, true])
        XCTAssertNil(have[1].fixCommand)
        XCTAssertFalse(probe.ollamaInstalledCheck().ok)
        XCTAssertNotNil(probe.ollamaInstalledCheck().fixCommand)
    }

    func testManifestOnDiskCountsWhenOllamaIsDown() {
        let want = "/h/.ollama/models/manifests/registry.ollama.ai/library/qwen2.5/7b"
        let probe = EnvironmentProbe(fileExists: { $0 == want }, isExecutable: { _ in false }, home: "/h")
        XCTAssertTrue(probe.manifestExists("qwen2.5:7b"))
        XCTAssertFalse(probe.manifestExists("someone/model:1"))
        XCTAssertEqual(probe.ollamaChecks(tagsJSON: nil, model: "qwen2.5:7b").map(\.ok), [false, true])
    }

    func testPermissionURLs() {
        XCTAssertEqual(PermissionKind.accessibility.settingsURL.absoluteString,
                       "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility")
        XCTAssertEqual(PermissionKind.screenRecording.settingsURL.absoluteString,
                       "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture")
        XCTAssertEqual(PermissionKind.allCases.filter(\.required), [.microphone, .accessibility, .automation])
    }
}

final class LogsTests: XCTestCase {
    func testLogBufferCapacity() {
        var b = LogBuffer(capacity: 3)
        for i in 0..<5 { b.append("l\(i)") }
        XCTAssertEqual(b.lines.map(\.text), ["l2", "l3", "l4"])
        XCTAssertEqual(b.lines.map(\.id), [2, 3, 4])
        XCTAssertEqual(b.text, "l2\nl3\nl4")
        b.clear()
        XCTAssertTrue(b.lines.isEmpty)
    }

    func testLineSplitter() {
        var s = LineSplitter()
        XCTAssertEqual(s.feed(Data("hel".utf8)), [])
        XCTAssertEqual(s.feed(Data("lo\nwor".utf8)), ["hello"])
        XCTAssertEqual(s.feed(Data("ld\n\né".utf8)), ["world", ""])
        XCTAssertEqual(s.flush(), "é")
        XCTAssertNil(s.flush())
        // a multi-byte character split across chunks
        let bytes = Array("añ\n".utf8)
        XCTAssertEqual(s.feed(Data(bytes[0..<2])), [])
        XCTAssertEqual(s.feed(Data(bytes[2...])), ["añ"])
    }

    func testDataRetentionClearsOnlyLogFolders() throws {
        let fm = FileManager.default
        let tmp = fm.temporaryDirectory.appendingPathComponent("voxos-tests-\(UUID().uuidString)")
        defer { try? fm.removeItem(at: tmp) }
        let root = tmp.appendingPathComponent("voxos")
        let sessions = root.appendingPathComponent("logs/sessions")
        let audit = root.appendingPathComponent("logs/audit")
        let models = root.appendingPathComponent("models")
        let appLogs = tmp.appendingPathComponent("AppLogs")
        for d in [sessions, audit, models, appLogs] { try fm.createDirectory(at: d, withIntermediateDirectories: true) }
        try Data("a".utf8).write(to: sessions.appendingPathComponent("1.jsonl"))
        try Data("bb".utf8).write(to: sessions.appendingPathComponent("2.jsonl"))
        try Data("c".utf8).write(to: audit.appendingPathComponent("2026-12-18.jsonl"))
        try Data("m".utf8).write(to: models.appendingPathComponent("router.npz"))
        try Data("x".utf8).write(to: appLogs.appendingPathComponent("backend.log"))

        let r = DataRetention(backendPath: root.path, appLogDirectory: appLogs)
        XCTAssertEqual(r.usage(.sessions).files, 2)
        XCTAssertEqual(r.usage(.sessions).bytes, 3)
        XCTAssertEqual(try r.clear(.sessions), 2)
        XCTAssertEqual(r.usage(.sessions).files, 0)
        XCTAssertTrue(fm.fileExists(atPath: sessions.path), "the folder itself stays")
        XCTAssertEqual(r.usage(.audit).files, 1)
        XCTAssertEqual(try r.clear(.appLog), 1)
        XCTAssertTrue(fm.fileExists(atPath: models.appendingPathComponent("router.npz").path))
        XCTAssertEqual(try r.clear(.audit), 1)
        // no backend path: nothing to clear, nothing touched
        XCTAssertNil(DataRetention(backendPath: "", appLogDirectory: appLogs).directory(.sessions))
        XCTAssertEqual(try DataRetention(backendPath: "", appLogDirectory: appLogs).clear(.audit), 0)
    }
}

final class PidFileTests: XCTestCase {
    func testRoundTripAndChildMatch() {
        let url = FileManager.default.temporaryDirectory.appendingPathComponent("voxos-pid-\(UUID().uuidString)/b.pid")
        defer { try? FileManager.default.removeItem(at: url.deletingLastPathComponent()) }
        let pf = PidFile(url: url)
        XCTAssertNil(pf.read())
        pf.write(pid: 4242, executable: "/r/voxos/voxos")
        XCTAssertEqual(pf.read()?.pid, 4242)
        XCTAssertEqual(pf.read()?.executable, "/r/voxos/voxos")
        pf.clear()
        XCTAssertNil(pf.read())

        let resolve: (String) -> String = { $0 == "/r/voxos/.venv/bin/python" ? "/uv/cpython-3.12/bin/python3.12" : $0 }
        XCTAssertTrue(PidFile.looksLikeOurChild(processPath: "/uv/cpython-3.12/bin/python3.12", launcher: "/r/voxos/voxos", resolve: resolve))
        XCTAssertTrue(PidFile.looksLikeOurChild(processPath: "/r/voxos/.venv/bin/python3", launcher: "/r/voxos/voxos", resolve: { $0 }))
        XCTAssertFalse(PidFile.looksLikeOurChild(processPath: "/Applications/Safari.app/Contents/MacOS/Safari",
                                                 launcher: "/r/voxos/voxos", resolve: resolve))
        // not a symlink: only paths inside the .venv count
        XCTAssertFalse(PidFile.looksLikeOurChild(processPath: "/r/voxos/.venv/bin/python", launcher: "/x/voxos", resolve: { $0 }))
    }
}

/// The child-process plumbing, exercised with /bin/sh scripts (nothing VoxOS-specific runs).
final class BackendProcessTests: XCTestCase {
    private func command(_ script: String) -> BackendCommand {
        BackendCommand(executable: "/bin/sh", arguments: ["-c", script], workingDirectory: "/tmp", environment: [:])
    }

    func testLinesAndExit() throws {
        let p = BackendProcess()
        var lines: [String] = []
        let done = expectation(description: "exit")
        var status: Int32 = -99
        p.onLine = { l, err in lines.append((err ? "E:" : "") + l) }
        p.onExit = { s, _ in status = s; done.fulfill() }
        try p.start(command("echo 'heard> hi (0.9)'; echo oops >&2; printf 'tail'; exit 3"))
        wait(for: [done], timeout: 10)
        XCTAssertEqual(status, 3)
        XCTAssertTrue(lines.contains("heard> hi (0.9)"))
        XCTAssertTrue(lines.contains("E:oops"))
        XCTAssertTrue(lines.contains("tail"))
        XCTAssertFalse(p.isRunning)
    }

    func testStdinNewlinesReachTheChild() throws {
        let p = BackendProcess()
        var lines: [String] = []
        let got = expectation(description: "two toggles")
        p.onLine = { l, _ in
            lines.append(l)
            if lines.count == 2 { got.fulfill() }
        }
        try p.start(command("while read x; do echo toggled; done"))
        p.sendNewline()
        p.sendNewline()
        wait(for: [got], timeout: 10)
        XCTAssertEqual(lines, ["toggled", "toggled"])
        p.stop()
        XCTAssertFalse(p.isRunning)
    }

    func testStopEscalatesWhenInterruptIsIgnored() throws {
        let url = FileManager.default.temporaryDirectory.appendingPathComponent("voxos-pid-\(UUID().uuidString).pid")
        let p = BackendProcess(pidFile: PidFile(url: url))
        p.interruptGrace = 0.3
        p.terminateGrace = 0.3
        let exited = expectation(description: "exit")
        var requested = false
        let ready = expectation(description: "traps installed")
        p.onExit = { _, r in requested = r; exited.fulfill() }
        p.onLine = { l, _ in if l == "ready" { ready.fulfill() } }
        // ignores SIGINT and SIGTERM: only SIGKILL ends it
        try p.start(command("trap '' INT TERM; echo ready; while true; do sleep 0.05; done"))
        wait(for: [ready], timeout: 10)
        XCTAssertNotNil(PidFile(url: url).read())
        let t0 = Date()
        p.stop()
        let took = Date().timeIntervalSince(t0)
        XCTAssertFalse(p.isRunning)
        XCTAssertGreaterThanOrEqual(took, 0.6, "SIGINT and SIGTERM were both given their grace period")
        XCTAssertLessThan(took, 5)
        wait(for: [exited], timeout: 10)
        XCTAssertTrue(requested)
        XCTAssertNil(PidFile(url: url).read(), "pid file removed after exit")
    }

    func testSendWritesOneCommandLine() throws {
        let p = BackendProcess()
        var lines: [String] = []
        let got = expectation(description: "two commands")
        p.onLine = { l, _ in
            lines.append(l)
            if lines.count == 2 { got.fulfill() }
        }
        try p.start(command("while read x; do echo \"got:$x\"; done"))
        p.send("confirm 3 yes")
        p.send("answer the\nblue one")          // a newline can't split it into two commands
        wait(for: [got], timeout: 10)
        XCTAssertEqual(lines, ["got:confirm 3 yes", "got:answer the blue one"])
        p.stop()
    }

    func testStartTwiceIsANoOp() throws {
        let p = BackendProcess()
        try p.start(command("sleep 5"))
        let pid = p.pid
        try p.start(command("sleep 5"))
        XCTAssertEqual(p.pid, pid)
        p.stop()
        XCTAssertFalse(p.isRunning)
    }
}

/// `voxos listen --events jsonl` lines (schema v1, docs/EVENTS.md), decoded and folded into the menu state.
final class EventDecoderTests: XCTestCase {
    func testNotAnEventFallsBack() {
        XCTAssertNil(EventDecoder.decode("heard> open safari (0.93)"))
        XCTAssertNil(EventDecoder.decode("{not json"))
        XCTAssertNil(EventDecoder.decode(#"{"type":"state"}"#))                 // no version: not ours
        XCTAssertEqual(EventDecoder.decode(#"{"v":2,"type":"state","state":"x"}"#),
                       .other(#"{"v":2,"type":"state","state":"x"}"#))          // newer schema: ignored
        XCTAssertEqual(EventDecoder.decode(#"{"v":1,"type":"queued","t":1,"text":"x"}"#),
                       .other(#"{"v":1,"type":"queued","t":1,"text":"x"}"#))
    }

    func testEachType() {
        let cases: [(String, BackendEvent)] = [
            (#"{"v":1,"type":"hello","t":1,"schema":"voxos.events","pid":5}"#, .hello),
            (#"{"v":1,"type":"state","t":1,"state":"loading","what":"speech model"}"#, .loading("speech model")),
            (#"{"v":1,"type":"state","t":1,"state":"idle"}"#, .status(.ready, step: nil)),
            (#"{"v":1,"type":"state","t":1,"state":"listening"}"#, .status(.listening, step: nil)),
            (#"{"v":1,"type":"state","t":1,"state":"thinking","waiting":"planner"}"#, .status(.thinking, step: nil)),
            (#"{"v":1,"type":"state","t":1,"state":"acting","step":"open_app"}"#, .status(.acting, step: "open_app")),
            (#"{"v":1,"type":"state","t":1,"state":"confirming","id":2}"#, .status(.confirming, step: nil)),
            (#"{"v":1,"type":"state","t":1,"state":"stopped"}"#, .status(.stopped, step: nil)),
            (#"{"v":1,"type":"planner","t":1,"ok":false,"reason":"digest mismatch","using":["rules"]}"#,
             .planner(ok: false, reason: "digest mismatch")),
            (#"{"v":1,"type":"ptt","t":1,"held":true}"#, .pttChanged(true)),
            (#"{"v":1,"type":"transcript","t":1,"text":"open safari","confidence":0.93}"#, .transcript("open safari", 0.93)),
            (#"{"v":1,"type":"plan","t":1,"source":"rules","actions":[]}"#, .plan("rules")),
            (#"{"v":1,"type":"step","t":1,"tool":"open_app","ok":true,"skipped":false,"ms":3,"output":"opened"}"#,
             .step(tool: "open_app", outcome: .ok, detail: "opened")),
            (#"{"v":1,"type":"step","t":1,"tool":"click","ok":false,"skipped":true,"ms":0,"error":"declined"}"#,
             .step(tool: "click", outcome: .skipped, detail: "declined")),
            (#"{"v":1,"type":"confirm","t":1,"id":3,"question":"Should I run shell: rm x?","tool":"run_shell"}"#,
             .confirm(id: 3, question: "Should I run shell: rm x?")),
            (#"{"v":1,"type":"confirm_answer","t":1,"id":3,"yes":false}"#, .confirmAnswered(id: 3, yes: false)),
            (#"{"v":1,"type":"ask","t":1,"id":4,"question":"Which one?"}"#, .ask(id: 4, question: "Which one?")),
            (#"{"v":1,"type":"answer","t":1,"id":4,"text":"the first"}"#, .answered(id: 4)),
            (#"{"v":1,"type":"reply","t":1,"text":"Opened Safari.","done":true,"ms":12}"#, .reply("Opened Safari.", done: true)),
            (#"{"v":1,"type":"error","t":1,"message":"microphone: no permission"}"#, .warning("microphone: no permission")),
            (#"{"v":1,"type":"exit","t":1,"reason":"parent gone"}"#, .exit("parent gone")),
        ]
        for (line, want) in cases {
            XCTAssertEqual(EventDecoder.decode(line), want, line)
        }
    }

    func testATurnFromEvents() {
        var s = BackendState()
        s.processStarted()
        let lines = [
            #"{"v":1,"type":"hello","t":1}"#,
            #"{"v":1,"type":"state","t":1,"state":"loading","what":"agent"}"#,
            #"{"v":1,"type":"state","t":1,"state":"listening"}"#,
            #"{"v":1,"type":"transcript","t":1,"text":"delete old stuff","confidence":0.9}"#,
            #"{"v":1,"type":"state","t":1,"state":"thinking"}"#,
            #"{"v":1,"type":"plan","t":1,"source":"rules","actions":[]}"#,
            #"{"v":1,"type":"state","t":1,"state":"confirming","id":1}"#,
            #"{"v":1,"type":"confirm","t":1,"id":1,"question":"Should I run shell: rm -rf ~/old?"}"#,
        ]
        for l in lines { _ = s.consume(line: l, isStderr: false) }
        XCTAssertTrue(s.eventsMode)
        XCTAssertEqual(s.status, .confirming)
        XCTAssertEqual(s.lastTranscript, "delete old stuff")
        XCTAssertEqual(s.pendingConfirm, PendingQuestion(id: 1, question: "Should I run shell: rm -rf ~/old?"))
        // in events mode the human-readable lines (stderr) are logged but don't move the state
        let h = s.consume(line: "  > something  [done; total=1ms]", isStderr: true)
        XCTAssertEqual(h.logText, "  > something  [done; total=1ms]")
        XCTAssertEqual(s.status, .confirming)
        XCTAssertEqual(s.lastReply, "")
        for l in [#"{"v":1,"type":"confirm_answer","t":1,"id":1,"yes":false}"#,
                  #"{"v":1,"type":"state","t":1,"state":"acting"}"#,
                  #"{"v":1,"type":"step","t":1,"tool":"run_shell","ok":false,"skipped":true,"ms":0,"error":"user declined"}"#,
                  #"{"v":1,"type":"reply","t":1,"text":"Okay, I didn't.","done":false}"#,
                  #"{"v":1,"type":"state","t":1,"state":"listening"}"#] {
            _ = s.consume(line: l, isStderr: false)
        }
        XCTAssertNil(s.pendingConfirm)
        XCTAssertEqual(s.lastReply, "Okay, I didn't.")
        XCTAssertFalse(s.lastReplyDone)
        XCTAssertEqual(s.status, .listening)
        XCTAssertEqual(s.currentStep, "")
    }

    func testActingStepAndQuestion() {
        var s = BackendState()
        s.apply(.hello)
        s.apply(.status(.acting, step: "open_app"))
        XCTAssertEqual(s.currentStep, "open_app")
        s.apply(.ask(id: 7, question: "Which Alex?"))
        XCTAssertEqual(s.status, .asking)
        s.apply(.answered(id: 6))
        XCTAssertNotNil(s.pendingAsk)                    // another question's answer doesn't clear it
        s.apply(.answered(id: 7))
        XCTAssertNil(s.pendingAsk)
        s.apply(.confirm(id: 8, question: "Send it?"))
        s.processExited(code: 0, requested: true)
        XCTAssertNil(s.pendingConfirm)
    }

    func testPlannerProblemFromEventOrLine() {
        var s = BackendState()
        s.apply(.planner(ok: false, reason: "qwen2.5:7b isn't the pinned model"))
        XCTAssertEqual(s.plannerProblem, "qwen2.5:7b isn't the pinned model")
        s.apply(.planner(ok: true, reason: "answers with valid plans"))
        XCTAssertEqual(s.plannerProblem, "")
        // fallback: the backend's stderr line
        XCTAssertEqual(StatusParser.parse("[planner check failed: the model qwen2.5:7b is not installed. Using the rules planner until it is fixed.]"),
                       .planner(ok: false, reason: "the model qwen2.5:7b is not installed"))
        var t = BackendState()
        _ = t.consume(line: "[planner check failed: digest changed. Using the rules planner and Claude until it is fixed.]",
                      isStderr: true)
        XCTAssertEqual(t.plannerProblem, "digest changed")
    }

    func testFallbackLinesStillDriveTheState() {
        var s = BackendState()
        s.processStarted()
        for l in ["Listening. Ctrl-C to quit.", "heard> open notes (0.91)", "  plan [rules]"] {
            _ = s.consume(line: l, isStderr: false)
        }
        XCTAssertFalse(s.eventsMode)
        XCTAssertEqual(s.status, .acting)
        XCTAssertEqual(s.lastTranscript, "open notes")
    }

    func testOldBackendRejectingTheFlagsIsNoticed() {
        var s = BackendState()
        let h = s.consume(line: "voxos: error: unrecognized arguments: --events jsonl --parent-pid 77", isStderr: true)
        XCTAssertTrue(h.rejectedEventFlags)
        XCTAssertFalse(s.consume(line: "voxos: error: unrecognized arguments: --foo", isStderr: true).rejectedEventFlags)
    }

    func testLogTextForEvents() {
        XCTAssertEqual(EventDecoder.logText(.confirm(id: 2, question: "Send it?")), "[event] confirm #2: Send it?")
        XCTAssertEqual(EventDecoder.logText(.planner(ok: false, reason: "down")), "[event] planner check failed: down")
        XCTAssertNil(EventDecoder.logText(.planner(ok: true, reason: "fine")))
        XCTAssertNil(EventDecoder.logText(.status(.listening, step: nil)))
    }
}

/// Private files (0600 in 0700 folders), the app log's retention, and `voxos privacy` from the app.
final class PrivacyTests: XCTestCase {
    private func tempDir() -> URL {
        let d = FileManager.default.temporaryDirectory.appendingPathComponent("voxos-priv-\(UUID().uuidString)")
        try? FileManager.default.createDirectory(at: d, withIntermediateDirectories: true)
        return d
    }

    func testFileLogIsPrivate() {
        let dir = tempDir().appendingPathComponent("Logs/VoxOS")
        let log = FileLog(directory: dir)
        log.write("heard> my password is not here")
        log.sync()
        XCTAssertEqual(PrivateFiles.mode(log.url), 0o600)
        XCTAssertEqual(PrivateFiles.mode(dir), 0o700)
        // an existing world-readable log is tightened on the next write
        chmod(log.url.path, 0o644)
        log.write("again")
        log.sync()
        XCTAssertEqual(PrivateFiles.mode(log.url), 0o600)
        XCTAssertTrue((try? String(contentsOf: log.url, encoding: .utf8))?.contains("again") ?? false)
    }

    func testFileLogPrunesOldLogsOnly() throws {
        let dir = tempDir()
        let fm = FileManager.default
        let old = dir.appendingPathComponent("backend.1.log"), keep = dir.appendingPathComponent("backend.log")
        let other = dir.appendingPathComponent("notes.txt")
        for u in [old, keep, other] { fm.createFile(atPath: u.path, contents: Data("x".utf8)) }
        let longAgo = Date().addingTimeInterval(-40 * 86_400)
        try fm.setAttributes([.modificationDate: longAgo], ofItemAtPath: old.path)
        try fm.setAttributes([.modificationDate: longAgo], ofItemAtPath: other.path)
        XCTAssertEqual(FileLog.prune(directory: dir, olderThan: Date().addingTimeInterval(-30 * 86_400)), 1)
        XCTAssertFalse(fm.fileExists(atPath: old.path))
        XCTAssertTrue(fm.fileExists(atPath: keep.path))
        XCTAssertTrue(fm.fileExists(atPath: other.path))      // not a log: never touched
    }

    func testPidFileIsPrivate() {
        let url = tempDir().appendingPathComponent("VoxOS/backend.pid")
        PidFile(url: url).write(pid: 123, executable: "/x/voxos")
        XCTAssertEqual(PrivateFiles.mode(url), 0o600)
        XCTAssertEqual(PrivateFiles.mode(url.deletingLastPathComponent()), 0o700)
    }

    func testPrivacyCommands() throws {
        let show = try PrivacyCommand.command(.show, backendPath: "/Users/me/voxos", baseEnvironment: [:],
                                              fileExists: { _ in true })
        XCTAssertEqual(show.executable, "/Users/me/voxos/voxos")
        XCTAssertEqual(show.workingDirectory, "/Users/me/voxos")       // the stores are relative to the folder
        XCTAssertEqual(show.arguments, ["privacy", "show"])
        XCTAssertEqual(try PrivacyCommand.command(.previewClearAll, backendPath: "/v", baseEnvironment: [:],
                                                  fileExists: { _ in true }).arguments, ["privacy", "clear", "--all"])
        XCTAssertEqual(try PrivacyCommand.command(.clearAll, backendPath: "/v", baseEnvironment: [:],
                                                  fileExists: { _ in true }).arguments,
                       ["privacy", "clear", "--all", "--yes"])
        XCTAssertThrowsError(try PrivacyCommand.command(.show, backendPath: " ", baseEnvironment: [:], fileExists: { _ in true }))
        XCTAssertThrowsError(try PrivacyCommand.command(.show, backendPath: "/v", baseEnvironment: [:], fileExists: { _ in false }))
    }

    func testPrivacyRunWithAStandInLauncher() throws {
        // a /bin/sh stand-in for ./voxos that prints its arguments and working folder (nothing is deleted)
        let dir = tempDir()
        let launcher = dir.appendingPathComponent("voxos")
        try "#!/bin/sh\necho \"args: $*\"\necho \"cwd: $(pwd -P)\"\necho warn >&2\nexit 0\n".write(to: launcher, atomically: true, encoding: .utf8)
        chmod(launcher.path, 0o755)
        let cmd = try PrivacyCommand.command(.clearAll, backendPath: dir.path)
        let (status, out) = PrivacyCommand.run(cmd, timeout: 10)
        XCTAssertEqual(status, 0)
        XCTAssertTrue(out.contains("args: privacy clear --all --yes"), out)
        XCTAssertTrue(out.contains("cwd: /") && out.contains(dir.lastPathComponent + "\n"), out)   // ran in the folder
        XCTAssertTrue(out.hasSuffix("warn"))
    }

    func testTypedRequestCommand() {
        XCTAssertEqual(StdinCommand.typedRequest("open safari"), "text open safari")
        XCTAssertEqual(StdinCommand.typedRequest("  open safari \n and mute\r"), "text open safari   and mute")
        XCTAssertNil(StdinCommand.typedRequest("   "))
        XCTAssertNil(StdinCommand.typedRequest("\n"))
        XCTAssertTrue(StdinCommand.canType(eventsMode: true, running: true, confirming: false, asking: false))
        XCTAssertFalse(StdinCommand.canType(eventsMode: false, running: true, confirming: false, asking: false))
        XCTAssertFalse(StdinCommand.canType(eventsMode: true, running: false, confirming: false, asking: false))
        XCTAssertFalse(StdinCommand.canType(eventsMode: true, running: true, confirming: true, asking: false))
        XCTAssertFalse(StdinCommand.canType(eventsMode: true, running: true, confirming: false, asking: true))
    }
}

/// `voxos doctor --json` and `voxos policy --json` (../docs/CLI_JSON.md): the commands, and decoding their answers.
final class BackendReportTests: XCTestCase {
    static let doctorJSON = #"{"v":1,"schema":"voxos.doctor","ok":false,"voxos":"0.1.0","python":{"version":"3.12.8","executable":"/v/.venv/bin/python"},"checks":[{"id":"accessibility","title":"Accessibility permission","kind":"permission","ok":true,"required":true,"detail":"granted","fix":null},{"id":"input_device","title":"Microphone input","kind":"audio","ok":false,"required":true,"detail":"no input device","fix":"connect a microphone"},{"id":"ollama","title":"Ollama","kind":"service","ok":true,"required":false,"detail":"answering","fix":null},{"id":"planner_model","title":"Planner model","kind":"model","ok":false,"required":false,"detail":"voxos-planner in Ollama isn't the pinned model","fix":"voxos model check"},{"id":"vosk","title":"Vosk (game mode)","kind":"component","ok":false,"required":false,"detail":"not installed","fix":"uv pip install vosk"}],"permissions":{"accessibility":"granted","microphone":"not_determined","screen_recording":"denied","automation":"unknown"},"input_device":null,"planner":{"model":"voxos-planner","source":"pin","pinned":true,"pin_file":"/h/.voxos/planner.json","digest":"aaaaaaaaaaaa","installed":true,"installed_digest":"cccccccccccc","digest_ok":false,"prompt":"compact","output_format":"schema-why","examples":0},"ollama":{"reachable":true,"host":"http://localhost:11434","models":["voxos-planner:latest"]},"paths":{"install":{"path":"/v","exists":true}},"some_future_key":1}"#

    static let policyJSON = #"{"v":1,"schema":"voxos.policy","mode":"normal","mode_text":"confirms dangerous steps","modes":[{"mode":"normal","text":"confirms dangerous steps"}],"confirm":{"safe":false,"moderate":false,"dangerous":true,"blocked":false},"confirm_from":"dangerous","capabilities":{"granted":["read","local","external","code"],"all":["read","local","external","code"],"words":{"read":"read the screen"},"all_granted":true},"max_actions_per_turn":40,"base_risk_is_floor":true,"tools":[{"tool":"open_app","base_risk":"safe","capability":"local","granted":true,"confirmed_at_base":false},{"tool":"send_message","base_risk":"dangerous","capability":"external","granted":true,"confirmed_at_base":true}],"rules":[{"id":"dangerous_confirmed","decision":"confirm","applies":true,"text":"Dangerous steps wait for your yes."},{"id":"x","decision":"block","applies":false,"text":"Not in this mode."}]}"#

    func testQueryCommands() throws {
        let d = try BackendQuery.command(.doctor, backendPath: "/Users/me/voxos", baseEnvironment: [:], fileExists: { _ in true })
        XCTAssertEqual(d.executable, "/Users/me/voxos/voxos")
        XCTAssertEqual(d.workingDirectory, "/Users/me/voxos")
        XCTAssertEqual(d.arguments, ["doctor", "--json"])
        XCTAssertEqual(d.environment["NO_COLOR"], "1")
        let p = try BackendQuery.command(.policy, backendPath: "/v", baseEnvironment: [:], fileExists: { _ in true })
        XCTAssertEqual(p.arguments, ["policy", "--json", "--policy", "normal"])     // the app's only policy
        XCTAssertFalse(p.arguments.contains("yolo"))
        XCTAssertThrowsError(try BackendQuery.command(.doctor, backendPath: "", baseEnvironment: [:], fileExists: { _ in true }))
        XCTAssertThrowsError(try BackendQuery.command(.doctor, backendPath: "/v", baseEnvironment: [:], fileExists: { _ in false }))
    }

    func testDoctorDecoding() throws {
        let r = try DoctorReport.decode(stdout: "a warning line\n" + Self.doctorJSON + "\n")
        XCTAssertFalse(r.ok)
        XCTAssertEqual(r.checks.count, 5)
        XCTAssertEqual(r.permissions["microphone"], "not_determined")
        XCTAssertNil(r.inputDevice)
        XCTAssertEqual(r.planner?.digestOk, false)
        XCTAssertEqual(r.planner?.installedDigest, "cccccccccccc")
        XCTAssertEqual(r.paths["install"], DoctorReport.PathInfo(path: "/v", exists: true))
        // permissions and Ollama-up are the app's own rows; the rest are the backend's
        XCTAssertEqual(r.backendChecks.map(\.id), ["input_device", "planner_model", "vosk"])
        XCTAssertFalse(r.requiredBackendOK)                         // the input device is required
        let rows = r.setupRows
        XCTAssertEqual(rows.map(\.id), [.backend("input_device"), .backend("planner_model"), .backend("vosk")])
        XCTAssertEqual(rows[2].title, "Vosk (game mode) (optional)")
        XCTAssertEqual(rows[1].fixCommand, "voxos model check")
    }

    func testDoctorOnlyOptionalFailuresAreOK() throws {
        let json = Self.doctorJSON.replacingOccurrences(of: #""ok":false,"required":true,"detail":"no input device""#,
                                                        with: #""ok":true,"required":true,"detail":"Mic""#)
        XCTAssertTrue(try DoctorReport.decode(stdout: json).requiredBackendOK)
    }

    func testOlderBackendOrOtherAnswers() {
        // an older backend: argparse rejects --json, nothing on stdout
        XCTAssertThrowsError(try DoctorReport.decode(stdout: "")) {
            guard case ReportError.notJSON = $0 else { return XCTFail("\($0)") }
        }
        XCTAssertThrowsError(try DoctorReport.decode(stdout: "ok   Ollama: models: qwen2.5:7b"))
        XCTAssertThrowsError(try DoctorReport.decode(stdout: Self.policyJSON)) {
            XCTAssertEqual($0 as? ReportError, .wrongSchema("voxos.policy"))
        }
        XCTAssertThrowsError(try PolicyReport.decode(stdout: #"{"v":2,"schema":"voxos.policy"}"#)) {
            XCTAssertEqual($0 as? ReportError, .newerVersion(2))
        }
    }

    func testPolicyDecodingAndSummary() throws {
        let r = try PolicyReport.decode(stdout: Self.policyJSON)
        XCTAssertEqual(r.mode, "normal")
        XCTAssertEqual(r.confirmFrom, "dangerous")
        XCTAssertTrue(r.confirmationsOn)
        XCTAssertEqual(r.maxActionsPerTurn, 40)
        XCTAssertEqual(r.capabilities.granted, ["read", "local", "external", "code"])
        XCTAssertEqual(r.alwaysConfirmed, ["send_message"])
        XCTAssertEqual(r.ruleTexts, ["Dangerous steps wait for your yes."])      // rules not in effect are left out
        let s = PolicySummary(report: r)
        XCTAssertEqual(s.mode, "normal")
        XCTAssertTrue(s.confirmationsOn)
        XCTAssertEqual(s.rules, r.ruleTexts)
    }

    func testRunKeepsStdoutApart() throws {
        // a /bin/sh stand-in for ./voxos: JSON on stdout, a warning on stderr
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent("voxos-q-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        let launcher = dir.appendingPathComponent("voxos")
        try "#!/bin/sh\necho 'warn' >&2\necho '{\"v\":1,\"schema\":\"voxos.policy\",\"mode\":\"normal\",\"mode_text\":\"m\",\"confirm_from\":\"dangerous\",\"capabilities\":{\"granted\":[],\"all\":[],\"words\":{}},\"max_actions_per_turn\":40,\"tools\":[],\"rules\":[]}'\n"
            .write(to: launcher, atomically: true, encoding: .utf8)
        chmod(launcher.path, 0o755)
        let r = OneShotCommand.run(try BackendQuery.command(.policy, backendPath: dir.path), timeout: 10)
        XCTAssertEqual(r.status, 0)
        XCTAssertEqual(r.stderr, "warn\n")
        XCTAssertEqual(try PolicyReport.decode(stdout: r.stdout).maxActionsPerTurn, 40)
    }
}
