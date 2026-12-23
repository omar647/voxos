# First launch and first release

What the owner does, in order. Every step runs on your Mac, at the keyboard. The version is **0.1.0** in
`pyproject.toml` and `src/voxos/__init__.py`. The app takes its version from the git tag. There is no tag yet, so the
first tag is `v0.1.0` and needs no version bump.

## 1. Before you start

```bash
cd ~/Desktop/voxos
git status                                        # commit or set aside other work; tag a clean tree
uv pip install --python .venv/bin/python -e '.[dev]'   # picks up mlx-whisper, now a declared dependency
PYTHONPATH=src .venv/bin/python -m pytest -q      # expect "N passed", 0 failed (no mic, network or real desktop)
./voxos model status                              # pinned: qwen2.5:7b, digest 845dbda0ea48...
./voxos privacy prune                             # optional: logs/audit is over its 100 MB cap from test runs
```

## 2. Build the app

```bash
cd macos-app
./scripts/build_app.sh        # swift test, release build, dist/VoxOS.app, VoxOS-0.1.0.zip / .dmg / .sha256
```

The build is ad-hoc signed, which is fine on this Mac. Signing and notarization are optional (macos-app/README.md).

## 3. First launch and permissions

1. Open `macos-app/dist/VoxOS.app`. It runs in the menu bar and opens onboarding.
2. In onboarding, grant these to **VoxOS** (not Terminal): **Microphone**, **Accessibility**, **Screen Recording**
   (for screen vision) and **Automation** (macOS asks once per app, such as System Events, Notes, Mail and Safari,
   the first time VoxOS uses it). Quit and reopen the app after granting Accessibility or Screen Recording.
3. After a rebuild, an ad-hoc signature changes and old grants can stop applying. Remove VoxOS from the
   Accessibility list with "-" and add it again.
4. Onboarding's "The backend's checks" list comes from `voxos doctor --json`. Every required check must pass:
   accessibility, microphone, input device, mlx-whisper and say.

## 4. First `voxos doctor` (terminal)

```bash
./voxos doctor            # one line per check: ok, warn (optional) or FAIL (required)
./voxos doctor --json     # the same checks as JSON; "ok" uses required checks only
```

- `warn Claude API key` is expected if you don't use Claude. VoxOS then plans with Ollama. Optional checks only
  warn; `doctor` exits 1 only on a FAIL (a required check: Accessibility, Microphone permission, input device,
  mlx-whisper, say). Both forms run the same checks, so `doctor` and `doctor --json` agree.
- Planner model must say `qwen2.5:7b installed, digest matches the pin`. If it doesn't, VoxOS runs on the rules and
  says why. Run `./voxos model check`. Never pull over the pin.
- macOS answers permission questions for the process that asks. In a terminal that is Terminal; in the app it is
  VoxOS.app. Grant both if you use both.

Optional, also live and run by you: `./voxos selfcheck --live` asks before each check and cleans up after itself
(README "Live self-check").

## 5. Live real-Mac benchmark

Close anything you are typing in. Grant Terminal Accessibility and Automation. Ollama must be running. Run the dry
run first; it touches nothing:

```bash
PYTHONPATH=src .venv/bin/python scripts/real_mac_bench.py --planner auto
PYTHONPATH=src .venv/bin/python scripts/real_mac_bench.py --live --i-am-at-the-mac --planner auto --repeat 3
```

`--live` needs `--i-am-at-the-mac` as well, and then a typed `yes`. Keep your hands off the keyboard and mouse.
Ctrl-C stops the run and puts everything back. It refuses to start if `~/VoxOSBench` or a note titled `VoxOSBench...`
already exists.

How to read `logs/real_mac_bench/<time>-live/report.md`:
- **Outcome**: passed / tasks that ran, by category. `refused` means the kit's guard stopped a step outside its
  allowlist. That is a safety stop, not a crash, but say which task. `skipped` is expected (for example an app you
  already had open, or appearance on Auto).
- **Latency**: end to end per turn (p50 / p95). Turns with a model call are the slow ones (seconds). Rules-only
  turns should be well under a second.
- **Not passed**: each failing check with what it found. Compare with the dry run: a task that passes on the
  simulator but fails live is a real-Mac gap worth a BACKLOG item.
- **Restore notes**: anything the kit could not put back (for example a non-text clipboard).

Paste `report.md` and the commit into docs/BENCHMARKS.md "Results".

## 6. CHANGELOG

Open `CHANGELOG.md`:
- Change `## 0.1.0 (unreleased)` to today's date.
- Check that nothing listed there is something you don't want to claim, and that the live benchmark result is
  mentioned if you want it in the release notes.
- Commit it together with any docs/BENCHMARKS.md result.

## 7. Tag and release

```bash
git tag -a v0.1.0 -m "VoxOS 0.1.0"
git push origin main
git push origin v0.1.0          # .github/workflows/release-macos.yml builds and attaches the zip, dmg and checksums
```

For later releases, bump the version in three places first: `version` in `pyproject.toml`, `__version__` in
`src/voxos/__init__.py`, and the tag (`v0.2.0`). Add a new section at the top of CHANGELOG.md.

## 8. Rollback

- **Tag not pushed yet**: `git tag -d v0.1.0`.
- **Tag pushed**: `git push --delete origin v0.1.0 && git tag -d v0.1.0`, and delete the GitHub release it created.
- **The app misbehaves**: Stop in the menu (or Quit) ends the backend. Use the terminal CLI meanwhile. To reset its
  grants, run `tccutil reset All com.voxos.menubar`.
- **Planner model**: `./voxos model rollback` restores the previous pin.
- **Router model** (after a retrain): `./voxos retrain --rollback`.
- **Your data**: `./voxos privacy clear --all` lists what it would delete; add `--yes` to delete. ~/.voxos/locked
  is never touched.
