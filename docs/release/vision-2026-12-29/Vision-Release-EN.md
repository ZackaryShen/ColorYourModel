# Pre-release checks and limits

[中文](Vision-Release.md) · [English](Vision-Release-EN.md)

[Summary](Vision-Segmentation-EN.md) · [Getting started](Vision-Setup-EN.md) · [Everyday objects](Vision-Mesh-Benchmark-EN.md) · [Characters](Vision-Characters-EN.md) · [Previous experiments](Vision-History-EN.md) · **Release checks** · [All 26 scores](Vision-Per-Object-EN.md)

**Dec 29, 2026 · Experimental branch.** Review covered `7e3b408` through `0c51819`. The application retains the project's existing version number. These checks describe branch builds. No release has been announced.

## Five issues from the earlier review

| Issue | Changes verified | Remaining limit |
|---|---|---|
| Instructions inside images | Treat images as data. Run Astra in an ephemeral, read-only session with a temporary working directory, user project instructions disabled and no browsing, shell, apps or plugins. Abort on unsupported CLI options, tool events or incomplete output | A language model cannot provide isolation against malicious content. An image can still mislead the model, and clients cannot fully control provider behaviour. Use trusted services and review results |
| Cancellation affecting another task | Each check or analysis receives a separate request ID. Subsequent stages share that action's ID. Stopping discards late results and prevents later review stages from starting | Local concurrency tests cancelled one request while a peer completed, including body reads and late starts. Remote termination or billing cannot be guaranteed |
| No Windows build | Added Windows Credential Manager support and a Windows link step in CI. Checked the full desktop and test code for GNU, linked an x64 EXE and checked WebView2Loader.dll, frontend assets and ZIP contents | The link used gnullvm. MSVC checks covered the isolated vision module without the full TLS dependency chain. Native Windows installation, WebView2 and credential storage still need testing |
| Oversized frontend chunks | Load the dialogs on demand. Move the original OpenSCAD WASM out of inline JavaScript into a binary asset that each worker can reuse. Failed imports are retryable. Late imports cannot reopen a tool for an old tab | No warning threshold was raised. The first OpenSCAD task must still load and compile 10,331,886 bytes. File sizes do not establish runtime speed |
| Missing native Anthropic Messages support | Added a dedicated Messages adapter with image blocks, separate authentication headers and completion-state checks. OpenAI-compatible and Astra routes remain available | Local protocol tests passed. Live Anthropic credentials, rate limits and model access remain unverified |

Astra still requires a local Codex login. When Finder omits Node from its search path, CYM can locate the matching native program within the same installation. With a minimal PATH, three of four fixed colour combinations passed initially. After adding grey borders and gaps, two rounds with the same permutations each passed 4/4. This small repeated sample cannot guarantee recognition of arbitrary colours.

## User-facing recovery

- Profiles are separate. Switching profiles retains the current profile's read error. Failed credential writes trigger a configuration rollback. Old endpoint cleanup can be retried. Profile metadata omits API keys. System and profile stores are separate, so interruptions or repeated storage failures still require inspection.
- Save success and failure messages remain visible at the supported minimum window size of 1024 × 600. Isolated browser tests with mock credentials covered Chinese and English, switching, retrying, stopping and late replies.
- Large models may have named groups outside the selection. The panel shows how many named regions are selected. **Select remaining named regions** preserves selected unnamed groups without accepting pending names, enabling cuts or reviving an inactive merge.
- Closing settings or reopening the dialog during a write keeps analysis disabled for that profile until completion. If a warning appears by the gear, open the settings, check the relevant profile and retry. Late receipts leave other profiles intact. If a save or deletion fails after the window closes, reopening that profile in the same app session shows a retry notice. The notice retains only the operation type and omits raw errors.

## Size and execution checks

Raw build sizes in bytes. Initial JavaScript includes the entry point and module preloads. The worker reduction includes moving WASM into its own resource, so total assets matter too.

| Metric | Before | Current | Change |
|---|---:|---:|---:|
| Initial JS | 1,787,480 | 1,452,667 | −18.73% |
| Largest JS file | 14,120,880 | 420,495 | −97.02% |
| Modeling worker JS | 14,120,880 | 274,023 | −98.06% |
| All frontend assets | 16,491,150 | 13,061,372 | −20.80% |

The Chromium production test used mocked desktop communication to load the viewport, three on-demand dialogs and a worker. A separate macOS WKWebView test used a custom protocol. In both tests, OpenSCAD loaded only after the topology-only job. Two successive shape calculations read the WASM once and produced identical outputs.

## Verification record

| Check | Observed result |
|---|---|
| Frontend | 127 test files, 904 passed, 2 skipped |
| Rust library | 614 passed, 54 ignored by default. A live Astra colour check was also run separately |
| Feedback and documentation | 9/9 feedback tests, 37 generated pages and zero broken internal links. Rebuilding preserved the handwritten design |
| macOS arm64 | TypeScript, Vite, Tauri release app build and ZIP verification passed. All 27 embedded frontend assets matched the build byte for byte. Launched the extracted app and tested 3MF import, local segmentation and live Astra vision in the native window. No Developer ID signing or notarization |
| Windows x64 | Verified the unsigned portable ZIP, runtime loader and all 27 embedded frontend assets in the cross-built executable. Native Windows CI is configured and was not run here |
| Pending | Windows installation and relaunch, paid live Anthropic requests, further compatible providers, timed manual correction and physical prints |

The build still reports pre-existing Rust warnings and a Tauri notice about the application identifier ending in `.app`. This work retains that identifier.

## Checks before a stable release

1. **Install and restart.** Launch the candidate on clean macOS and Windows profiles. Confirm the experiment defaults to off, import a mesh, enable the toolbar entry and cancel offline segmentation. On Windows, verify WebView2 and test saving, reloading after a restart and deleting a credential.
2. **Live accounts.** Test colour patterns with a signed-in Codex CLI and authorized Anthropic and compatible services. Inspect the part names for one mesh. Cancel and retry. Verify that profiles and existing segments stay separate.
3. **Edit and undo.** Preview the same mesh with zero photos and with one photo. Record selections, splits and merges. Cancelling the preview should preserve the original model and undo after confirmation should restore it.
4. **Algorithm and manual correction.** Freeze view and request budgets on new objects held out from tuning. Record segmentation IoU, boundaries, failures and time. Keep paired correction timing with one operator and physical print quality as separate checks.

**Release recommendation**  Keep the feature off by default. Retain a preview, the ability to back out and manual confirmation. Avoid promising complete automatic character segmentation, a fixed time saving or print-ready output in one click. No release tag or updater URL was changed for this report.

---

← [Previous experiments](Vision-History-EN.md)　·　[All 26 scores](Vision-Per-Object-EN.md) →
