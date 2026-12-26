# Changelog

## v2.9 - 2026-12-26

The face is flattened and quieted: less decoration, and the ember colour is saved for the things it means.

- Buttons are flat now instead of gradient filled, and the surface shades are cut from nineteen down to five levels, so panels sit calmly next to each other instead of each wearing its own tint.
- Panel borders are a quiet neutral grey. The ember colour now only marks the main action, the keyboard focus, and live state, so when something glows it is telling you something.
- The meters sit in a quiet tan unless they are warning. Full and hot still show; normal no longer shouts.
- The welcome text sits directly on the window instead of inside a card, and the section headers lose their bracket numbers.
- The menu button no longer opens wearing a focus ring, and the cursor starts in the message box, ready to type.
- One download, engine inside, and everything from v2.8 carries over: the built-in Fyrn engine, project modules, tools called on per task, and the rest.

## v2.8 - 2026-12-24

The local engine moves inside the app, projects get their own modules, and tools are called on only when a task needs them.

- One download, engine inside: the Fyrn engine now ships inside Code Forge and runs your local models itself. A separate engine install is no longer needed. Models live in the app data folder, not the program folder, and models already sitting in an Ollama store on the machine are found and used as they are.
- The Models window has a downloads section: pulls resume where they stopped, every finished file is hash checked, and stopping a download keeps the partial file. The built-in model list is still being filled in, so a roster model can show as not available for download yet; models you already have work today.
- If a standalone Fyrn bridge is already running on the machine, Code Forge uses it, and a model that is busy there is never silently rerun here. Sampling controls that the engine cannot take yet are labelled honestly in the Models window.
- Projects carry their own modules now: Project Soul, Project Memory, Project Rules, and Project Design Philosophy, generated from the project's own plan and design documents and refreshed when those sources change. A project scaffold is written from the real plan, never from boilerplate, and project instructions ride as a module of their own. The Modules tab in Customize shows the open project's modules next to the app-wide ones, and one shared budget covers both sets.
- Tools are called on per task: a fresh chat now offers 17 core tools instead of all 46, and the rest sit in groups the agent turns on when a task needs them. A group stays on only for that task and turns off when the task ends; nothing stays on between tasks, and turning a group on never asks for approval. Every tool still faces its own permission check when it is actually called. A fresh chat now fills about 43 percent of the window instead of about 85 percent.
- New read-only tool, gui_status: it reports what desktop control can see on this machine, the session type, which running apps publish their controls, and which do not, with the likely reasons in plain words. It changes nothing and needs no approval.
- Maintenance review now shows a real per-file diff for each candidate, with a plain-words reason when a side cannot be shown (missing, too large, unreadable, or binary).
- Project hooks are contained for real: a hook command that would escape its containment is refused before it runs, at every call site. The trust question for project hooks can no longer stack on top of itself.
- Phone deck honesty and safety: the deck link warning says plainly what sharing the link means, everything the deck pushes to the phone is scrubbed for secrets first, failed sign-in attempts are counted per address with an alert after five inside a minute, and the panel shows the session total.
- The vault is health checked at startup, and the result shows in the Privacy window. Old conversation history can be scrubbed for secrets in one pass, with a backup taken first; the app offers it once and the menu entry stays.

## v2.7 - 2026-11-21

Modular PDF knowledge system, branch 1.

- Knowledge the model needs now lives in modular PDF files and loads only when it is relevant to the turn, inside a strict budget of 20 percent of the context window. Everything else stays on disk and costs no context.
- The project brief, approved guidelines, learnings, and macros now ride as self-updating modules (Code Forge Memories, Code Forge Rules, Code Forge Workflows). Each one refreshes itself the moment its store changes.
- New Modules tab in Customize: see every module, turn modules off, or add your own PDF files.
- Three starter modules in the box: homework protocol, debugging protocol, review checklist.
- If anything in the module path fails, the prompt falls back to the previous behaviour. A module problem can never break a turn.
- A fresh Code turn starts 229 tokens lighter than in v2.6.
- Verified with the full test suite: 3,227 tests run, and every failure was traced and accounted for (one known FFmpeg test-side item among them).

## 2026-11-20 — Version 2.6: live-model fixes, the fit and truth pass, and auto-update

- Code mode now offers the tools that fit the model's window instead of offering all of them and dropping the calls. The old surface overflowed the 8K window, turns died at the first step, and the model invented results for calls that never ran. A dropped call now says plainly that it was dropped, and repeating the same dropped call three times ends the turn instead of looping.
- A damaged conversations file no longer stops the app from starting: it is set aside and a fresh one is started, the same way damaged settings were already handled.
- Closing the Bench window during a run no longer crashes the app; it waits for the run to stop first. Bench tasks get 15 minutes each instead of 4, which real generations on a small machine need.
- Homework rounds stop at half the turn's time budget instead of eating the whole turn, and a stuck generation is now caught even when the model goes quiet. Local models no longer spend time thinking before answering, which is the speed fix.
- The tool surface is 25 percent lighter, so a fresh Code chat offers all 44 tools inside the window, and the context gauge reads what is actually sent: a fresh chat reads 85 percent, not 106.
- The SKRIBE grading check now runs only on job modes (Plan, Write, Research, Architect, Design, Review) instead of on every file-writing turn in every mode.
- Fit and truth pass: the sidebar project list scrolls instead of crushing rows; the Customize, UI builder, and Research windows fit a 1366x768 screen; the View menu is split into Windows and Dialogs submenus; the app no longer claims a request was sent before the safety check has passed; a failed turn leaves a plain note in the transcript and the status settles back to Ready; Artifacts buttons dim when nothing is picked; long skill and plugin rows shorten with the full text on hover; the empty-history card opens at the top; mode-room copy is cleaned up.
- Recipes can be written inside the app: the Recipes window has a New recipe form (name, prompt, parameters), and a recipe that could never run is refused at saving, with the reason.
- The installer's verdict is honest: it no longer says nothing needs updating when packages are missing or the environment does not exist yet. The Write window remembers its panel sizes, the Debugger no longer pre-picks a file, and the Testing window answers in plain words when no test command is typed.
- Converting an HTML file to Markdown works again, the Run window remembers your file pick per project, and the phone deck's section headers have full-size touch targets.
- Code Forge now checks for updates on launch: silent when you are current, a popup when a newer release exists, the download starts only on your tap, the checksum is verified before anything installs, and you choose whether to restart now or on the next launch. The Help menu has a Check for updates entry. Version numbers are plain from here on: this is 2.6.
- One-time note: after this update, re-enable the six bundled plugins once in Customize. Their descriptions changed, so the app asks you to confirm them again. That is by design.
- Full test suite: 3,209 tests. One known item, not a regression: a pre-existing FFmpeg probe test whose premise is stale.

## 2026-11-16 — Spark glow, memory check before loading, menu trim, motion, deck wrap

- The brand spark now glows from the inside on its slow pulse — the halo was being clipped by the widget, so the glow never showed. Fixed: the halo spills out around the spark at the peak of each breath.
- Before a local model loads, Code Forge unloads anything left in memory from last time, then shows which programs are using a lot of memory and lets you close some first. Provider turns skip the check entirely.
- The Menu is trimmed from 38 entries to 12 — the duplicates that also live in View are gone, so it fits on one screen. The palette now says "Menu or View" when it points you at an action.
- Windows glide open from the mode button (a short morph), and Send and Approve buttons dip slightly when pressed.
- Long unbroken links and hashes on the phone deck now wrap inside their cards instead of overflowing the screen.
- The five merge batteries are green (234 tests across them); the full suite runs after this release.

## 2026-11-16 — History search, model notes, chat follow, and dead-end guidance

- History search now runs off the UI thread (150 ms debounce), so typing in the history box no longer freezes the chat. The 200-result cap shows its real count, and the history pane says plainly when there is nothing to show.
- Model rows say what each model does, and a stopped pull says it can be resumed ("Pull {tag} again to pick up where it left off.").
- The chat now keeps following new output when you are pinned to the bottom, instead of silently stopping.
- The command palette says plainly when nothing matches and how to find the action, and broken skills are named in Customize instead of being silently dropped.
- Full test suite: 2,983 tests. Five known items, none a regression: two ParallelTurns timing failures (pre-existing, also in the last build), one pre-existing FFmpeg probe failure (its premise is stale), and two CheckpointEngine errors that were disk-full on the test machine and pass on their own.

## 2026-11-15 — How to Use, safety confirmations, no auto-select, single instance, debug report

- The Menu now has a "How to use Code Forge" index: 11 sections, each indexed by the task you want to do, in its own window.
- Restoring a snapshot or checkpoint now asks first, and the answer defaults to No. Abandoning a plan asks first too, and the phone deck asks twice (tap to arm, tap again to confirm).
- Lists stop jumping to the first row on their own: the Run file list, the Inbox lists, and the Converter targets list keep no selection until you pick one. Switching projects keeps your place, and the Inbox says plainly when nothing needs attention.
- Starting Code Forge a second time now brings the running window forward instead of opening a second copy.
- The Maintenance window has a "Debug report" button: it writes a scrubbed report (log tail, versions, settings) and shows where it went. Nothing secret leaves the machine in it.
- Full test suite: 2,945 tests. Three known items, none a regression: two ParallelTurns timing failures that pass on their own when the machine is quiet, one pre-existing FFmpeg probe failure (its premise is stale), and one deck port race that passes on its own.

## 2026-11-14 — Context fixes, deck touch targets, and window memory

- Homework now stops reading when the context window is nearly full and drafts from what it has read, instead of running past the window for an hour.
- A turn gets 30 minutes of model thinking time, then stops cleanly (approval waits don't count). Change it in Settings.
- Long tool results are trimmed to fit the window, scaled to the model's size.
- The bench now shows what the model is doing live: phase, elapsed time, tokens, and speed.
- When models switch, the "in RAM (local)" readout says "Loading…" until the new model is actually loaded.
- Deck buttons and list rows are full touch size (44×44) — no more missed taps.
- Manual updates are gated: the update dialog shows a preview and a checksum check before installing, and refuses an unverified file unless you acknowledge it.
- If a skill or plugin changes on disk after you enabled it, it comes up disabled until you re-enable it in Customize — same for any extension changed by an update.
- The brand spark now breathes on a slow 4-second rhythm.
- Long project names in the sidebar show with "…" and the full name in the tooltip, and re-shorten when you resize the sidebar.
- The window opens fitted to your screen and remembers its size and position — every window does.
- Plugin fixes: model and repository search no longer fail on every call, and a bad limit number gets a plain message instead of a crash.
- The tree has no size cap anymore — the footprint is measured and reported, not gated.
- The published README now carries the Performance envelope section, so the test that checks for it passes from a fresh clone.
- Full test suite: 2,878 tests. One known pre-existing failure in the FFmpeg probe test (its premise is stale — it expects no transcription target when one is installed); everything else green.

## 2026-11-13 — Project-scoped conversations, security fixes, and plan tools

- The Conversations panel now follows the project on the bench: it shows that project's chats plus unfiled ones, and re-aligns when you switch projects or open a chat from another project. Saved chats were already filed by project; the panel just lists them that way now.
- Security fixes: the cloud storage config file is protected from tool writes; deck download filenames are sanitized; remembered rules no longer bypass approval for skill and plugin updates.
- Plans can be abandoned explicitly from the plan window, the palette, or the deck. Runs can be saved as recipe drafts, and a replay can be exported as a tool.
- Fan-out batches now run sequentially in fresh contexts instead of refusing when the cap is one. Fold archives show their count and size, can be pruned, and auto-prune is off by default. Truncated sections are marked with how much more is in the fold archives. Handoffs can carry a Decisions section.
- Recipe skills for auth, database, and payments now ship with the build.
- Repository hygiene: .gitignore now covers secret files (.env, keys, provider and connector configs, vault files).

## 2026-11-13 — Security gates, plain-language errors, and interface polish

- Error dialogs now say what happened in plain words, with the technical detail underneath — 19 error sites across the app, no behavior changed.
- Browser and connector security fixes: verifying in the browser and the cloud storage binary now go through the trust gate, verification results are framed, and redirects are re-checked on every hop.
- Focus is visible: inputs, buttons, lists, and checkboxes show a clear focus ring, and Tab moves through the Settings and Customize dialogs in order.
- The command palette now sorts by recent and frequent use, shows match highlights, and its rows are no longer clipped.
- Chat renders a small markdown subset (bold, inline code, fenced blocks) without disturbing streaming.
- The ember animation timer stops when the ember is at rest and wakes on the next token, mode change, or flare.
- Repository hygiene: .gitignore and SECURITY.md added. The leftover first-test demo folder is removed.

## 2026-11-13 — Review workflow, pre-send secret scan, and bench polish

- Review window gains Autofix: findings are fixed a few at a time, one Code turn per round, with a re-review after each round — capped at 3 rounds and 5 findings per round, and the owner clicks every round. Rounds are recorded in the review file.
- New `forge review --agent` command: reads a filed review and emits it as structured JSON with an exit-code gate, so other bots and agents can consume Forge reviews. It never runs a review — no model, no display.
- The Turn Timeline head now shows the findings acceptance rate for the current project: how many findings were sent for fixing vs taught from, overall and by severity. Blank until the owner decides on a finding.
- Pre-send secret scan: before any message goes to a cloud provider, Forge scans it for secrets (keys, tokens, private keys). A hit blocks the send and the owner decides — send anyway, redact and send, allow, or cancel. Nothing is sent before the decision. Local Ollama turns are never scanned. The allow-list lives in the owner's settings, and every exemption is logged.
- Bench polish: selected text now highlights in the warm accent color; a LIGHT MACHINE chip appears in the header when the Light Machine profile is on; the header reflows to two rows at narrow window widths instead of clipping; the subtitle reads "v2.5 · LOCAL AGENT"; state colors (error, thinking, warning) come from the bench tokens; the phone deck's danger colors come from the same tokens, with the served page byte-identical.
- Removed seven third-party brand mentions that arrived with the review-workflow code from comments and documentation.
- Full test suite green: 2,636 tests, zero failures.

## 2026-11-12 — Decisions lane, finishing touches, GoFish rename, and doc cleanup

- SKRIBE grading gets an optional Decisions lane: with the lane on, each queued draft is scored through the Gemini Decisions API (free tier, on the existing Gemini key) and the shell's finalize rule still makes the call. Off by default; when off, grading works exactly as before.
- Review window gains finishing touches: Docstrings and Unit tests checkboxes plus a "Run finishing touches" button that sends the review's files to the Driver for docstrings or tests.
- The plan-review pass is now GoFish. Old plans, the toggle, and the skill's on/off state carry over automatically.
- Removed third-party brand names from code comments and documentation throughout the tree.
- Fixed: a canvas test failed when an earlier test left the app in Plan mode. The test now sets its own mode.
- Full test suite green: 2,480 tests, zero failures.

## 2026-11-12 — Code graph, message queue, and full-suite fixes

- Code graph: a new read-only code_graph tool — Forge can find where a name is defined, what uses it, and which files are related, from an index of the project's Python files.
- Message queue: sending a message while a turn or fold runs now queues it instead of disabling Send. Queued messages drain in order when the turn settles, and each can be edited or deleted while it waits. Sent messages can be edited (the full original is kept in history first). One fold attempt per send, then the send proceeds.
- Fixed: settings could fail to save and crash on a cleanup line that referenced a name that no longer exists.
- Fixed: Research with the web switched off still offered the browse tools to the model. The switch now removes them from the offer as well as refusing the call.
- Fixed: the failure dialog could trip over the busy-check when the worker slot held a stand-in instead of a running thread.
- Fixed: the reviews folder prompt lost the "findings by severity" line in the review rewrite. Restored.
- Full test suite green: 2,435 tests, zero failures.

## 2026-11-12 — Double-click installer and app-menu entry (Release retrofit)
- Code Forge now installs as a real program on Linux Mint: double-click "Install Code Forge" in the Release zip, answer the dialogs, and it lands in ~/.local/share/code-forge with a "Code Forge" entry in the app menu and its own icon. No terminal needed.
- The installer backs up a previous install first (code only — the Python environment is rebuilt, and settings and keys live outside the program folder and are never touched), sets up the Python environment, and offers to launch Code Forge when it finishes. A previous install is upgraded in place.
- install.sh now uses the graphical password prompt when run from the installer (sudo -A with SUDO_ASKPASS), writes the menu entry as code-forge.desktop with the shipped icon, and retires the old linux-forge-agent-shell.desktop name so the menu never shows two Forges.
- The app icon is the pixel-ember Spark mark (assets/code-forge.png in the Release zip; the repo carries the base64 text as assets/code-forge.png.b64 and the installer decodes it when the PNG is absent).

## 2026-11-12 — Chat streaming glitch fix
- Fixed: the chat window could show duplicated or overlapping text when scrolled to the bottom during a streaming turn. The streaming anchor had been dead since the Reply links landed — it read the second-to-last block as the bubble header, but the tail bubble is three blocks now (header, body, Reply links), so the anchor never established and every tick rebuilt the whole chat. It now checks the third-to-last block first, with the two-block shape as fallback, and a parked turn at an approval gate no longer repaints at all.

## 2026-11-12 — Linter layer
- New "Run linters" button in the Review window: runs the project's own installed linters (Ruff, ShellCheck, ESLint) on demand and loads their findings into the composer, in the review format with the tool as the Source. Nothing is installed, nothing auto-runs, nothing auto-fixes. When no linter is installed it says so plainly.

## 2026-11-12 — Widget styling token pass (GUIFX T3)
- Tooltips, tab bars, checkboxes, radio buttons, and list items are now styled from the bench tokens, matching the rest of the window.

## 2026-11-12 — Queue fixes F1–F7
- The "[Plan progress]" reminder is retired; plan abandonment is now a real signal (a plan's trajectory records active, superseded, or abandoned, and approving a new plan supersedes the old one).
- Fan-out and Proposals get their own windows (palette entries plus deck items), so the queue features are reachable from the bench instead of existing only in code.
- New file-change watcher (forge/project_watcher.py): proposes when project files change on disk. Off by default, propose-only, and watches every file — no cap.
- The Knowledge distiller gets its own client instead of sharing the driver's, and the stable-prefix test now proves determinism by time travel instead of pinning a date.

## 2026-11-11 — LOADED MODEL label fix
- The bench header stamp that read LOADED MODEL now reads IN RAM (LOCAL). It names the local models sitting in this PC's RAM (from Ollama), not the model running the turn — hovering it says so plainly, and names the dropdown as the model doing the work. Same data, same refresh, same MODELS row.

## 2026-11-11 — EXAONE rate-limit message fix
- The rate-limit dialog no longer claims Forge shrank its requests for every provider: that shrink exists only for Groq, whose requests are pre-sized to its recorded 8,000 tokens-per-minute cap. For EXAONE and Gemini the dialog now says plainly that Forge does not know the provider's limit and cannot size its requests to fit it.
- The dialog names a time window (per-minute / per-day) only when the provider's own error text names it, or when a recorded cap says so. The provider's full error is still kept in the session log. No number is invented for EXAONE — LG publishes none.

## 2026-11-11 — Gemini thought signature fix
- Gemini 3 models failed with HTTP 400 on the second tool call in a turn ("Function call is missing a thought_signature"). Forge now captures the thoughtSignature Gemini attaches to each functionCall part and sends it back verbatim on the same part in later requests, as Google requires. Parallel calls (only the first carries one) and multi-step calls (each carries its own) are both handled.
- The signature never leaks into other providers: Groq and EXAONE payloads are rebuilt from name and arguments only, and the local Ollama client strips the key before sending.

## 2026-11-11 — Inbox mode
- New Inbox window (menu + palette): one view of what needs attention, what's running, and what's ready to merge, across all projects. Groups: Working, Needs attention, Ready to merge, On hold, Done.
- Triage actions: Dismiss from Inbox (a dismissed item comes back on new activity), Put on Hold, Snooze (1 hour, until tomorrow 09:00, or until next launch), Mark as Done, Undo. Dismiss never stops a running turn and never archives anything. Ready items offer the real next step: approve a parallel job's merge, view its diff, or open a turn's checkpoints.

## 2026-11-11 — Code turns can use tools again (budget-stop fix)
- Fixed: the mid-turn context-budget stop was firing on the first generation of every Code turn (the tool surface had grown past the 90% threshold), so turns wrapped up without ever calling a tool. The stop now applies from the second generation onward; the first generation offers tools whenever the request fits the window at all. Mid-turn wrap-up behavior is unchanged.

## 2026-11-11 — Queue items M1–M13
- Deterministic system prompts (stable prefix), filesystem context in prompts, programmatic plan recitation, errors kept in the conversation, a stable tool surface (homework and research gates enforced at execution), anti-rut detection, handoff keeper (ASKED/DONE/FILES/EVIDENCE/OPEN, one repair round), trajectory summaries, session replay, save-a-run-as-a-skill (off by default), authoritative sources for Research, fan-out batches (owner-seeded, up to 4), and gated local event triggers (proposals, 24-hour expiry).
- The handoff keeper's learning store is the same one the review room uses — one helper, not two.

## 2026-11-11 — Scrollbar styling (GUIFX T2)
- Scrollbars are styled to match the bench (warm-charcoal track and thumb, no blue).

## 2026-11-11 — Review improvements, Tier 1
- Review turns and Council now carry owner-taught learnings ("Not a finding — teach" in the Review room); findings carry severity labels (Critical/Major/Minor/Trivial) plus type and source; reports get a Walkthrough section and a counted findings heading.
- Owner-approved project guidelines (AGENTS.md and similar) are detected and applied only after approval, never silently. Review profiles: Quiet, Chill, Assertive.
- Incremental review: "Mark reviewed" and "Review what's new" track what's been seen (.forge/reviews/). Per-finding "Prompt for the Driver", "Fix with Driver" (recorded under Fix requests), and owner pre-merge checks at the plan gate (.forge/gate-checks.md).
- The system prompt now ranks its sections and compresses to half the window when it would overflow; unchanged when everything fits.

## 2026-11-11 — Security stack S2–S7
- Secrets are scrubbed from stored conversations and exports; provider keys live in an encrypted vault (not plain text in settings); app files and directories are created with private permissions.
- Project hooks and MCP servers run only after the owner's trust decision; untrusted hooks never execute. Update and extension diffs are shown for approval before anything is applied.

## 2026-11-11 — Button states (GUIFX T1)
- Buttons now show pressed and disabled states across the bench (primary, navigation, accordion, top-bar). No new colors — existing tokens only.

## 2026-11-11 — Design Shell bridge (Phase B1)
- New tool "design_shell": Forge can now call the standalone Design Shell program (installed separately) and drive it from chat — draft a design plan from words, search the shell's library, build approved jobs, generate batches of 3 reference images, file and import finished work.
- Approval stays the owner's: a plan comes back as a plain-English summary and stops; the model cannot approve its own plan. Approving happens from the menu ("Approve Design Shell job") and spends a one-time gate token.
- Built results are COPIED into the project (.forge/design/<job>/) with the description file and build report as lineage; the shell keeps its originals. Reference-image picking uses the shell's picker page (a link is given in the result).
- Heavy work is guarded: a build or image batch refuses in plain words while a local model is resident in RAM, so the shell and Ollama don't thrash the machine. Set the shell's folder under Settings -> Behavior ("Design Shell folder"); keys stay in the environment only, never stored.

## 2026-11-11 — Header loaded-models readout
- The bench header's gauge box gains a third row, MODELS, under RAM and CPU: it shows how many local models are resident in memory and their total weight (e.g. "2 · 3.0 GB"), or "none loaded", or a dash while Ollama isn't answering. Hovering lists each resident model with its size.
- The data comes from the governor's existing Ollama report on the existing 3-second gauge refresh — no new timer, no extra calls. Provider models never appear (they don't run on this machine).

## 2026-11-11 — Performance envelope: footprint ceiling raised
- The install footprint ceiling is raised from 4 MiB / 150 files to 6 MiB / 200 files (owner's call). The tree measured 4,455,870 bytes across 140 files after today's builds landed (browser package, Research/Write rooms, parallel agents, project knowledge, export/convert, Light Machine). The guard still trips on a vendored dependency or stray binary; BENCH.md and the README table state the same numbers.

## 2026-11-11 — Ollama start-timeout fix
- When Ollama fails to start a local model in time ("timed out waiting for llama-server to start", seen on slow hard drives while models load or swap), Forge now waits 3 seconds and retries the generation once on its own, and logs the retry in the session log.
- If the retry also fails, the message is plain language — what happened, that nothing was lost, send the message again — with the raw Ollama text kept in the session log. No other errors are retried.

## 2026-11-11 — Light Machine profile
- New Settings -> Behavior toggle "Light machine: one model in memory at a time" (default off; read at use time; off = previous behavior).
- When on: local helper generations (reviewer, tester, SKRIBE grading, vision seat, knowledge distiller) unload their model when they finish; before a local model runs, a different resident local model is unloaded first, with a log line naming the swap; the knowledge distiller waits for the machine to be idle (up to about 10 minutes, then skips quietly); parallel jobs are capped to 1; local context budgets are capped at 4096. Provider models are never unloaded or capped; the Groq per-minute budget math is unchanged.
- New "Unload all models" button in the Models window: one click unloads every resident local model and shows a receipt line. Works with the toggle on or off.
- Verified with fake clients (no real Ollama): 233 tests on the merged tree, plus 61 for the unload-all addendum; the Settings toggle was probe-checked headlessly.

## 2026-11-11 — Export & Convert
- Export chat: the open conversation (hamburger menu) or a saved one (right-click in history) exports to PDF, Markdown, or HTML, with images embedded at the turn they belong to; the open chat exports with its images — saved chats are stored text-only by design today, and the export dialog says so when a chat has no images
- Markdown exports copy images into a matching _assets folder and link them
- New Converter window: choose a file, pick from the formats that file can become, Convert — documents (PDF/DOCX/ODT to text or Markdown; Markdown/text/HTML to PDF), data (JSON to CSV, CSV to JSON), images (PNG/JPG/BMP/WebP), and, when ffmpeg is installed, audio between formats, video between formats, video to its audio track, and video to GIF
- Audio-to-text is offered when a transcription backend is set up
- If ffmpeg is not installed, one line in the converter window says so with the install command; everything else works

## 2026-11-11 — Parallel agents
- Mission Control has a Parallel Jobs section: start a job with a task, a project, and a model, and watch its state, elapsed time, and current step
- Code jobs run in their own git worktree of the project — isolated from your files and from each other; read-only jobs (research, design, review) run against the real project and file results in that mode's folder
- Nothing merges back on its own: a finished job shows its diff, and you Approve the merge or Discard it; a merge conflict is reported and leaves your files untouched
- Two jobs at a time by default (adjustable in the jobs section); when the machine is loaded, new jobs wait in the queue and the row says so
- Stop leaves a job's partial work in place for inspection; jobs are recorded in the project (.forge/parallel), so a crash shows them as interrupted instead of losing them
- An approved plan's steps can be dispatched as parallel jobs by ticking them — the tick and Start are your approval; the model does not split work on its own
- A project that is not a git repo gets a plain refusal for code jobs, with read-only jobs offered instead

## 2026-11-11 — Forge Browser inside Code Forge
- The forge/browser package is part of Code Forge now (search, fetch, render, vault, media seats — no API keys)
- Settings → Behavior: Research can use Forge Browser as its web engine instead of the Browse connector; the project's browse allowlist and wall rules apply the same either way
- Browser engine choice (auto / Chromium / Lightpanda) in the same place; installing an engine stays a manual one-time step (browser-setup.sh), nothing downloads from the settings pane
- Every browser verification now files a recording artifact in the project: the step log plus the screenshots taken — it states on its face that it is a log and stills, not a video
- Under the Forge Browser engine, clicking and typing answer in plain words; those actions still ride the Browse connector

## 2026-11-11 — Write canvas
- The Write window is a canvas now: conversation, document, and suggestions side by side in one window
- Type in the document and it auto-saves; every save keeps a steppable version
- Suggest edits: the model proposes changes as cards; Apply lands that one edit, Dismiss drops it — nothing is applied without you
- Length and tone steppers (five steps each) apply to a selection or the whole document
- Selection edits show exactly which passage is targeted

## 2026-11-11 — Project system
- New projects are created prebuilt: the full .forge folder tree and starter files are laid down at creation, never a bare folder
- Every folder carries a short PROMPT.md instruction file, and the agent loads the prompt for the folder a mode works in
- Each project has its own settings file (.forge/settings.json), its own instructions, sources, and uploads
- Creating a project asks its type (generic, app, tool, data, writing, music, game); a non-generic type sets the reference-build profile for that project
- A new project starts as a git repo with a first commit of the scaffold, when git is available; creation succeeds either way and the receipt says which happened
- Every project gets a brief.md (status, decisions, next) created at birth

## 2026-11-11 — Project knowledge
- Finished work distills itself into draft knowledge entries for the project (decisions, dead ends, current state)
- Drafts wait in the Artifacts window: Approve files the entry and adds its summary to the project brief; Discard deletes it; nothing unapproved reaches the agent's context
- Approved entries are indexed like sources (name + one-line summary at rest, full text read on demand with the new read_knowledge tool)
- The project brief and the approved knowledge index are part of what the agent reads when a project opens
- You can add a knowledge entry by hand from the same window

## 2026-11-11 — Research room
- Research window rebuilt: pick sources (Web / project files / supplied files) and depth (Standard / Deep) in the room
- The research plan is drafted and approved in the Research room; nothing browses before approval
- Live run view: current step, pages used of the budget, sites browsed, tokens, elapsed time, Stop button
- Reports open in the room with Sources cited and Sources consulted listed separately; edits save as new versions you can step through
- Web access can be switched off for a run; with it off, web tools are not offered to the model and are refused if requested
- Follow-up questions answer from the open report, or draft a small top-up plan through the same approval gate

One current build lives on the main branch. This file records what changed in each update.

## 2026-11-11

- **Rate-limit fix.** Provider requests to Groq are now sized to Groq's free per-minute token cap (8,000 tokens per minute, prompt and reply counted together) instead of the model's full catalog window, which caused instant "rate limit reached" errors on the first turn. A provider rate-limit error now shows a plain-language message naming the limit that was hit; the raw provider text is kept in the session log. Gemini, EXAONE, and local models are unchanged.
- **README** rewritten to plain facts.
- **Public release.** First public version of Code Forge (the v2.5 build): eight modes with working mode rooms, plan gate and diff approvals, SKRIBE grading, phone deck, optional Groq / Gemini / EXAONE providers with your own keys, local Ollama models by default.
