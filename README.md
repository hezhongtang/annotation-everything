<p align="center"><a href="README.zh-CN.md">简体中文</a> · <b>English</b></p>

# annotation-everything

## Install: give this to your agent

Copy this prompt to your agent to install the skill and check it. The skill supports Python 3.9 or later on macOS and Linux. The Windows 11 x64 runtime and PowerShell CLI are available. Formal Windows support awaits Edge/Chrome desktop testing and a live host Agent handoff.

```text
Install the annotation-everything skill from https://github.com/hezhongtang/annotation-everything.
Run python3 ae.py install in the repository (or python ae.py install in Windows PowerShell; use --target <agent-skills-dir> if symlinks are unavailable). Set --link for the current agent; Claude Code needs no link.
Then run python3 ae.py doctor --json (or python ae.py doctor --json on Windows), confirm installation checks pass, and report any remaining issues.
```

The default skill copy lives at `~/.claude/skills/annotation-everything`; links let other agents use that same copy. For custom directories, updates, repairs and removal, see [Installation and maintenance](#installation-and-maintenance).

<p align="center"><img src="docs/assets/banner.en.svg" alt="annotation-everything: annotate for revision, analyze questions, confirm before handing to an agent" width="100%"></p>

<p align="center">
  <img alt="version 0.12.1" src="https://img.shields.io/badge/version-0.12.1-1f3a5f?style=flat-square">
  <img alt="Agent Skills skill" src="https://img.shields.io/badge/Agent_Skills-skill-d97757?style=flat-square">
  <img alt="Python standard library only" src="https://img.shields.io/badge/Python-standard_library_only-3776ab?style=flat-square&logo=python&logoColor=white">
  <img alt="listens on 127.0.0.1 only" src="https://img.shields.io/badge/listens_on-127.0.0.1-2fa36b?style=flat-square">
  <img alt="usage data not sent" src="https://img.shields.io/badge/usage_data-not_sent-555?style=flat-square">
  <img alt="license Apache-2.0" src="https://img.shields.io/badge/license-Apache--2.0-a0522d?style=flat-square">
</p>

This README follows `main`; automatic updates install only stable release tags. To upgrade an existing review, stop the old service, rebuild the page, restart the service and refresh the browser.

<p align="center"><a href="#features">Annotations and analysis</a> · <a href="#quick-start">Quick start</a> · <a href="#usage-reference">Usage reference</a> · <a href="#installation-and-maintenance">Maintenance</a> · <a href="#how-it-works">How it works</a> · <a href="#development">Development</a></p>

## Features

**Annotations tie revisions to the source. Analysis turns questions into supported conclusions.** Both modes work with the same report and speaker notes; the agent receives revision batches or analysis rounds.

### Annotate: point to the change, revise both documents

- **Comment directly on the material.** Read report pages and speaker notes side by side. Select text to quote, delete or rewrite it, or place pins and regions on the report. Matching sentences can be marked for changes on both sides.
- **Check section navigation before delivery.** Require sections in a multi-topic review and optionally check their count and names. A mismatch stops the build and preserves the previous review.
- **Review Word documents directly.** A `.docx` needs no HTML conversion: the review page keeps the pagination and page orientation Word saved. Pagination confidence and approximated structures are shown on the page and in the CLI; annotations record their paragraph and text position, so they stay with the paragraph when Word reflows the document and the review page is rebuilt. Supported plain-text deletions and replacements can be written back by batch or annotation, with validation, backup and atomic replacement; read-only structures explain their limits.
- **Review in desktop Word.** Connect a new or existing DOCX review in Word for Mac with WordApi 1.6. Development sideloading was tested with Word for Mac 16.115.2. The Windows path awaits desktop validation. Select text in Word and hand it to the agent with an optional message. The pane attaches only the Word comments you select. Post and reply to comments in Word under **Review → Comments**. The pane shows each batch with the agent's explanation and suggestions. Select suggestions and preflight the whole selection before writing them as revisions. A preflight conflict stops the entire selection. A conflict during writing stops the remaining changes. Reconnect to check each native revision and its save status. [Office write-back and recovery](docs/verify/office-writeback.md). Word for Mac preserved the original Word comment and its replies when an overlapping suggestion was held for review. [Open or reconnect from the skill](skill/annotation-everything/references/word-native.en.md) · [Prototype walkthrough (Chinese)](docs/word-taskpane-prototype.md) · [Recipient acceptance matrix (Chinese)](docs/word-recipient-acceptance.md)
- **Review PowerPoint decks directly.** Each slide keeps its original size and position in the deck. Page names prefer slide titles. The 150 DPI images come from LibreOffice and Poppler by default. To see PowerPoint or WPS layout, supply an exported PDF with `--pptx-pdf`. Only Poppler is needed in this mode. The banner warns when the PPTX changes and the PDF stays the same. On a Mac with Microsoft PowerPoint, `--pptx-renderer powerpoint` lets AE open PowerPoint and export the images (ask the reviewer first); rebuilds export again when the PPTX changes and reuse the last export otherwise. Elements, locations and edits still use the PPTX. Speaker notes appear on the script side. On macOS and Linux, builds with Poppler GLib and `pdfinfo` let you drag to quote text on the slide when the positions match, even in full screen. Table comments keep the row and column. Cells stay read-only. If AE cannot locate the text, it leaves full screen and opens **Element text**. Expand **Element text** below the slide or click a text element to jump to its text. The panel starts collapsed and hides in full screen. This browser remembers your choice for each review. Private reviews keep it only until you reload. Drag to select text to keep element identity, paragraph and character offsets. Point and region annotations use normalized coordinates. Stable slide keys carry annotations through rebuilds and reordering. Charts, SmartArt, pictures, group interiors and media are read-only and can still receive annotations. Supported edits use preflight checks, private snapshots and atomic replacement. Always check the font evidence and compare each slide visually. [Text-selection example](docs/assets/pptx-text.en.png).
- **Review a video cut.** Mark a frame or a time range on a local MP4, or start with a Remotion or HyperFrames project. Send selected annotations to its receiving session. Open the original annotation to compare both cuts, listen to each clip, and approve the fix or return it with a reason. You can also select reviewed annotations and approve them together. Approval is irreversible. If a cut fails to load, use **Retry playback** or reopen its annotation. [Video walkthrough and acceptance evidence](docs/video-acceptance.en.md).
- **Send a batch for revision.** Annotations save automatically. Bind a receiving session and submit the batch. The [takeover receipt](docs/verify/review-receipts.md) confirms the current review, binding, batch and stage. The agent makes authorized changes and records each outcome.
- **Check and review as needed.** Request a full consistency check for figures, metric definitions and wording. Use a draft followed by review, or stop after the draft and let the reviewer decide when to finalize.
- **Check revisions and deliverables.** Rebuilding checks page keys, speaker notes, navigation and assets. It flags annotations that need relocation and checks that need repeating. You can deliver verified HTML first. A deck awaiting slide-by-slide inspection stays a draft.

<p align="center"><img src="docs/assets/receiver.en.png" alt="Synthetic review page showing the report, speaker notes, annotation, receiving session and top-bar Stop review button" width="92%"><br><sub>Attach changes to their text and position, then hand a batch to the agent. All material shown is synthetic.</sub></p>

### Analyze: work through the question before revising

- **Start from an annotation, a page or a question.** The agent breaks down the focus question and recommends answers. Choose an option, write free text, park an item or request verification. You can hand over a partially answered round.
- **See where each conclusion comes from.** Keep the question tree, assumptions, verified facts and complete timeline. Change an answer, fork from a checkpoint, refute an assumption or confirm a dead end while preserving the earlier reasoning.
- **Confirm before creating a revision request.** A conclusion first becomes an annotation draft. Reviewer confirmation adds it to the list, and an explicit revision submission hands it to the agent. Analysis itself never changes the report; outside research requires permission for each question.

<p align="center"><img src="docs/assets/analysis.en.png" alt="Synthetic analysis: focus question, question tree, candidate assumption, round answers and checkpoint timeline" width="92%"><br><sub>Analysis and annotations share the console layout. All materials, annotations and answers shown here are synthetic.</sub></p>

<details>
<summary><b>Analysis rules, protected operations and compatibility</b></summary>

In server mode, start an analysis from an open annotation, a page, or a focus question. A source annotation becomes held for analysis and stays out of revision submissions. It is removed from an unclaimed batch; an annotation already being revised cannot start an analysis. The analysis keeps the original source text even if that annotation is later edited or deleted. Starting from a page or focus question creates no placeholder annotation. An agent can suggest analysis of an annotation; the reviewer decides whether to start it.

Use the title-bar Annotations / Analysis switch. Analysis uses `/#analysis` and survives a refresh. The sidebar shows analyses, the question tree and parked questions; the main area shows the focus and current round. Bottom tabs show the timeline, assumptions, verified facts and parked questions. Accept the recommendation, choose an option, write free text, park a question or request verification. You can **Hand to the agent for analysis** after answering only part of a round. Outside research requires explicit permission for each question; verification otherwise uses the original material. An agent can propose adding, splitting, merging or voiding questions; only reviewer confirmation changes the tree. The reviewer also confirms or rejects candidate assumptions.

A review can contain several analyses with one active at a time. Switching pauses the others. Submitted rounds of paused analyses stay in the queue, and their results are visible when you return. Revision batches and analysis rounds have separate queues, share the receiver, and are claimed one at a time in submission order.

The system creates decisions from the reviewer's answers. Converting a conclusion first creates a draft; confirmation adds an annotation and resolves the source with a link to the analysis. The new annotation still needs an explicit revision submission. You can release the source's analysis hold manually. Analysis itself never changes the report.

Changing an answer preserves the old decision and detached branch so they can return when you choose that answer again. If an open derived annotation loses its basis, it becomes held for a changed conclusion and leaves unclaimed revision batches. Restoring its basis makes it open again. Ask the agent to draft updated text, then confirm to replace the text and basis while preserving the original. Keeping the original stops tracking; deleting removes the annotation. Claimed batches retain their annotations, and resolved statuses do not revert automatically.

While an agent holds a round, the reviewer can keep answering. Operations such as changing prior decisions, updating annotations and converting conclusions are protected for that analysis. A baseline mismatch rejects the writeback, voids the old round and requests new questions with still-valid answers carried forward. A revision's full check also lists four analysis-related categories for confirmation: changed-conclusion annotations, resolved annotations with invalid bases, report contradictions with current conclusions, and contradictions between analyses.

Each writeback records an automatic checkpoint. You can seal the current state or an existing checkpoint; sealed snapshots cannot change. Fork from any checkpoint to inherit the same question, decision and assumption identities and switch to the new line. The original line remains, and switching back restores its latest state. Annotation bases follow only the current line. The timeline shows complete round questions, answers and agent writebacks, checkpoint contents and forks. History is read-only. Close an analysis when no rounds are submitted or claimed; closing seals the final state. Reopening automatically requests new questions.

Refuting an assumption first records a checkpoint and forks when decisions on the current branch directly depend on it. Those questions reopen with their original answers and reasons preserved; the old line is marked as based on a refuted assumption. Choosing the old answer can restore unaffected downstream conclusions, while affected decisions must be formed again. Refutation and verified facts are shared across lines; confirmation belongs to each line.

An agent can propose that an option or an entire line is a dead end. Reviewer confirmation in the next round blocks that option, switching into that line and forking from its checkpoints across all lines. Refuting a dependency releases the block and marks it for review. The page explains the reason and assumptions. Reference cards preview the embedded report in an overlay, and each operation explains what changed.



For a wait binding, the agent runs `notes.py ensure-wait` after each start or resume to receive both revision batches and analysis rounds. When using `notes.py wait` directly, include `--events analysis` to receive analysis rounds. Agents read context with `notes.py analysis --round N --json` and use `analysis-writeback` with the accepted baseline revision. An unsupported service hides analysis and explains how to upgrade. Opening the HTML directly in file mode does not provide analysis.

Neither JSON nor Markdown exports include analysis questions, events, or trees; JSON is not a complete review backup. Older importers and pages treat an unknown held status as open, while old services still submit only `open` annotations. After upgrading, restart the service, rebuild the page, and refresh it. See the [format reference](skill/annotation-everything/references/formats.en.md#analysis-data).

</details>

### Private reviews: lock sensitive reviews in the vault

<p align="center"><img src="docs/assets/vault.en.png" alt="Overview home with an unlocked vault, a synthetic private review marked Private, and a button to move it out of the vault" width="92%"></p>

- **One place, locked as a whole.** The vault is an AES-256 encrypted volume on macOS. While it is locked, material, annotations, review names, and paths of private reviews exist only as ciphertext. The review overview shows “Vault · Locked” without a count.
- **Review as usual after unlocking.** The reviewer enters the password on the overview home or in a terminal, and it never goes through the agent. HTML, DOCX, PPTX, and local MP4 reviews support annotation, agent revisions, and analysis as usual. Revisions edit only the originals inside the vault.
- **Auto-lock.** The vault locks itself after 30 minutes without annotation writes or agent work, and the time is configurable. Running private reviews are stopped first. Any review that has not fully stopped is listed with its reason.
- **Move in and out.** A stopped ordinary review can move into the vault, and a private review can move out after two confirmations. The review ID, annotations, batches, and analysis records stay the same. A failed move restores the previous state.
- **Clear limits.** Private reviews do not support native Word review, linked source projects, or engine rendering. The first version supports macOS only.

While the vault is unlocked, a receiving session can read plaintext and the content is sent to the model provider. A forgotten password makes the vault’s contents unrecoverable. Read [The vault and private reviews](docs/vault-privacy.en.md) before you create one.

## Quick start

**1. Try it on the bundled sample**

```bash
S=skill/annotation-everything/scripts
export AE_HOME=$(mktemp -d)   # keep the review ledger in a temporary directory so your real ledger is untouched
python3 $S/build_viewer.py --report fixtures/sample/report.en.html --script fixtures/sample/script.en.md --out /tmp/ae-demo --locale en
python3 $S/serve.py /tmp/ae-demo --locale en
```

The review page opens in your browser. Add a few annotations, click **Hand to the agent for revision**, then run this in another terminal:

```bash
python3 $S/notes.py wait /tmp/ae-demo --locale en
```

The command prints the annotations you just submitted, which is exactly what the agent receives.

For Chinese material, use `fixtures/sample/report.html` and `fixtures/sample/script.md`. Keep `--locale en` to review it in English, or choose `--locale zh-CN` for a Chinese interface. Changing the source material alone does not change the interface language.

<details>
<summary><b>Windows PowerShell quick start & local-disk boundary (Phase 1, pending Win11 desktop acceptance)</b></summary>

No administrator privilege, Developer Mode, symlinks, or WSL are required for basic installation and HTML/DOCX/PPTX review. Use standard Windows PowerShell and quote paths containing spaces or non-ASCII characters:

```powershell
$env:PYTHONUTF8 = "1"
$env:AE_HOME = "$env:TEMP\ae-demo-ledger"   # keep the demo review ledger isolated
$S = "skill\annotation-everything\scripts"
python "$S\build_viewer.py" --report "fixtures\sample\report.en.html" --script "fixtures\sample\script.en.md" --out "$env:TEMP\ae-demo" --locale en
python "$S\serve.py" "$env:TEMP\ae-demo" --locale en
```

- **Sync and shared drives**: Active review directories must reside on a local fixed disk (different drives such as `C:\` and `D:\` are supported). Do not run active reviews directly in OneDrive, SharePoint, iCloud, Dropbox, mapped network drives, or UNC paths (`\\server\share`); the tool does not claim automatic detection of third-party sync services. Copy materials to a local folder first (e.g., `Copy-Item "C:\Users\<user>\OneDrive\Deck\*" -Destination "D:\work\deck\" -Recurse`), review locally, and copy updated files back manually.
- **Optional PPTX tools & font check**: LibreOffice (`soffice`) and Poppler (`pdftoppm` / `pdffonts`) are probed on `PATH` and standard Windows install locations (`Program Files`, `LocalAppData\Programs`). Missing optional tools never block HTML or DOCX review. When `fc-list` is absent on Windows, `check_pptx_fonts.py` falls back to the Windows font registry for installed-font enumeration while `pdffonts` still provides PDF font embedding evidence.
- **Manual upgrades**: Phase 1 Windows skips automatic in-place updates (`update.py auto` is non-blocking). To upgrade manually, stop running review services, waiters, and overview home first, then run `python ae.py upgrade` from the source repository (add `--target <dir>` for a custom skills directory).
- **Windows CI** is paused. Windows 11 x64 desktop acceptance (`e2e_browser.py` on Edge/Chrome and live host Agent handoff) requires an actual Windows 11 desktop environment. Windows 10, ARM64, Windows Server, WSL install paths, automatic updates, and arbitrary idle/closed-chat auto-wakeup remain out of scope.

</details>

**2. Prepare your own material**

- **Report**: one HTML file in which every page is a `<section class="page" data-page="N" data-key="unique-key">` element.
- **Speaker notes (optional)**: one Markdown file split into pages by `### 第 N 页｜标题` headings ("page N | title"), giving the duration, talking points, transition and likely questions for each page. English notes use `### Page N｜Title` with `**Duration**`, `**Talking points**`, `**Transition**` and `**Likely questions**` instead. Both forms may be mixed in one file, and which form is recognized does not depend on the interface language: a Chinese interface reviews English notes and an English interface reviews Chinese notes, with titles and body text kept exactly as written. When a heading cannot be recognized, a page number repeats or a field repeats, the builder reports the line number and the expected form in the current language instead of treating the input as an empty script.

- **Video**. Give the agent a local MP4 and ask it to review a frame or a sound cue. To request source changes, compare the reviewed cut with the project output and confirm the intended entry on the page. `notes.py show` and `wait` identify the source project and entry to edit. When starting from a source project, pass its directory as `--report` and choose a separate review directory for `--out`. [Try the two synthetic projects](fixtures/video/README.md).

If a video review write was interrupted, open the review and choose **Recover video review** in the status bar. Restart a stopped review first. Recovery publishes completed changes and synchronizes playback failures. If the pending annotation and batch record is damaged or belongs to another review, the page explains the problem and asks for confirmation to keep the original record in the review directory and continue with the saved annotations. Recovery also reconciles video batches left in an agent review stage by an older version. The batch history lists any unprocessed annotations that need to be selected again. Recover the original review before copying a directory with pending changes. For a page generated by an older version, rebuild it with `build_viewer.py --rebuild REVIEW --no-scan-skills` and refresh.

See the [English format reference](skill/annotation-everything/references/formats.en.md) for the full input and output formats.

<details>
<summary><b>Command reference</b></summary>

| Command | What it does |
|---|---|
| `ae.py install` / `upgrade` / `doctor` / `repair` / `uninstall` | Management commands run from the repository root: install the skill copy into `~/.claude/skills/` (`--target <dir>` for another skills root; `--link codex,agents,zcode` or `name=path` symlinks it into other agents' skill directories); `upgrade` stops/refuses active services first and performs a reliable manual upgrade from the checkout (required for Phase 1 Windows); `doctor` checks installation, runtime, optional tools and dev environment (`--json` for structured output); `repair` prints a plan first, fixes safe items automatically, `--forget-stale`/`--stop-orphans`/`--replace-with-links` run the destructive ones explicitly, `--dry-run` only prints; `uninstall` removes the skill copy and the links pointing at it, keeps the review ledger by default (`--purge` deletes it too; review directories are never touched; a running `serve.py` blocks uninstall unless `--stop-servers` stops it first). All subcommands accept `--target <dir>` to locate a custom copy |
| `ae.py vault create` / `unlock` / `lock` / `status [--json]` / `passwd` / `destroy` | Create, unlock, lock, inspect, change the password of, and permanently delete the macOS vault. Lock it before changing its password or deleting it. The reviewer enters the password in an interactive terminal |
| `ae.py vault config [--idle-timeout MINUTES] [--json]` | Show or set the idle auto-lock timeout of the vault, 30 minutes by default |
| `ae.py vault move-in <review>` / `move-out <review> --to <directory>` | Move a stopped review into or out of the vault. The reviewer confirms a move out twice in an interactive terminal, and the target must be a new or empty directory |
| `update.py auto` / `check` / `now` | Check and automatically install a release / only check / check and install immediately from the skill copy on macOS/Linux (Phase 1 Windows skips auto-install and defers to `ae.py upgrade`); the skill entry runs `auto` at most once a day |
| `verify.py plan` / `run` / `report` | From the repository root, inspect the plan, run checks into `.verify/` and read results. `unit-related` includes the global dictionary contract. `all` runs `unit`, `serve-check`, then `browser`. The independent `lint` group runs both Ruff checks across the repository. See the [record contract](docs/verify/record-contract.md) and [selection policy](docs/verify/selection-strategy.md) |
| `verify.py report --run <ID> --gate pr` | Check the current clean checkout, 24-hour freshness and coverage. Use `--gate ci` and `--gate ci-lint` in the corresponding CI checkout for product and lint artifacts. Set `--out-dir` to the records root |
| `verify.py run --group text-trial --phase development --no-reuse` | [Read-only trial for 16 tracked text categories](docs/verify/text-trial.md). Inspect the group plan first. Findings, exceptions and unavailable tools appear separately from required checks |
| `verify.py fix --baseline HEAD` / `verify.py text-gate` | The first command previews changes. Follow the [ownership and verification steps](docs/verify/text-policy.md) before applying safe Python fixes with `--owned` and `--apply`. The second command enforces the final LF on nonempty tracked SVG files in scope. Other text rules remain in trial |
| `python3 tools/grade_iteration.py <iteration-dir>` | Grades existing runs only. Check [skill evaluation evidence](docs/verify/skill-evidence.md) for execution, automated assertions and pending grades separately |
| `python3 tools/verify_pptx_powerpoint.py` | Manual real-machine acceptance on macOS with local Microsoft PowerPoint using a synthetic deck; skips with exit code 0 on non-macOS and stays out of `verify.py` and CI. See [real-machine acceptance](docs/verify/real-machine-acceptance.md) |
| `build_viewer.py --report … [--script …] --out <review-dir>` | Build a review from HTML, DOCX, PPTX, a local MP4, or a single-engine video project. Documents accept optional speaker notes; `--rebuild <review-dir>` rebuilds it with the recorded options; `--locale auto`, `zh-CN`, or `en` sets the interface language. Omit it and a new review stays in Chinese; a rebuild keeps the saved choice |
| `build_viewer.py --report deck.pptx --pptx-pdf slides.pdf --out deck-review` | Use an exported PDF for slide images. `--rebuild deck-review` reuses it. Pass `--pptx-pdf updated.pdf` to switch files. A page-count or aspect-ratio mismatch stops the build. |
| `build_viewer.py --report deck.pptx --pptx-renderer powerpoint --out deck-review` | Export slide images with local PowerPoint on macOS (ask the reviewer first; it opens PowerPoint). `--rebuild` keeps the source: a changed PPTX is exported again, an unchanged one is reused; `--pptx-renderer libreoffice` returns to the default. |
| `build_viewer.py --rebuild REVIEW --sections "Opening:1-2,Body:3-5"` | Manual ranges use page numbers. Check `--sections` after adding, removing, or reordering pages. Reusing a range that may be out of date triggers a warning. With current or saved section checks, the rebuild fails and preserves the existing files. |
| `build_viewer.py … --require-sections` | Check inferred or explicit sections on build and rebuild. Use `--expect-section-count N` for a count or repeat `--expect-section NAME` for the full list in navigation order. `--no-sections` clears saved checks. |
| `video_engines.py inspect PROJECT` / `build_viewer.py --report PROJECT --video-composition ENTRY --out REVIEW` | List the available compositions, then start a review with the chosen one. `--reuse-movie PATH` confirms an existing cut and `--no-reuse` requests a fresh render |
| `notes.py video-receipt REVIEW --seq N --review-id ID --receipt-id KEY --receipt FILE --movie CUT.mp4` | Register the cut and report each result under its original annotation. Reuse the receipt ID after a lost response. Use a new ID for a repaired cut. Report a failed render with `--render-error REASON` |
| `docx_edit.py apply REVIEW --batch N` / `replace REVIEW --paragraph N --from ORIGINAL --to REPLACEMENT` | Write DOCX quick edits or a single free-form replacement; repeat `--id ID` to select annotations, preview with `--dry-run`, or save a new file with `--output NEW_PATH`. The default backs up then edits in place; annotation statuses are unchanged |
| `word_taskpane.py REVIEW --document DOCX --cert CERT.pem --key KEY.pem [--open-word]` | Start the Word pane for a running review with a trusted loopback certificate. Optionally open the verified DOCX in Word, then use the Home ribbon button and binding code |
| `word_context.py return REVIEW --batch N --input receipt.json` | Return an explanation, suggestions, or both for a Word batch claimed by the bound receiver. [Submission and return workflow](skill/annotation-everything/references/word-native.en.md#submit-a-selection-and-read-the-agents-explanation) |
| `pptx_edit.py apply REVIEW --batch N` / `ops REVIEW --ops OPSFILE` | Write PPTX quick text/notes edits by slide location, or issue whitelisted element geometry and style changes from a JSON operations file; `--id ID` selects annotations, `--dry-run` previews, `--output NEW_PATH` saves a new file. Whole-group preflight, 0600 binary snapshots, atomic replacement; read-only elements are refused |
| `report_check.py report.html [--script script.md] [--record report-record.json]` | Public report verification entry: a readable summary by default, structured results with `--json`, and `--locale en` or `zh-CN` for the language. Exit 0 means program checks passed, not that the report is deliverable; 1 means checks failed; 2 means an input or usage error. Content, structure and visual coverage and delivery blockers are listed separately |
| `serve.py <review-dir-or-id>` | Start the local server; each review keeps its own dedicated port |
| `serve.py overview [--under DIR]` | Open the standalone overview home without any running review. It lists every review on the machine by default; `--under` limits the directory scope (listing, starting, archiving, individual or batch stops, pruning and directory opening are all validated against it). One home runs per ledger, the same start configuration reuses the running instance and its reserved address, and an occupied port falls back temporarily for this run. Quit with `Ctrl+C` |
| `/annotation-everything` (skill invocation) | Enter the command by itself to open the standalone overview home in an agent that supports skill slash commands. Use a skill copy that includes this routing rule. [Installation and maintenance](#installation-and-maintenance) |
| `http://127.0.0.1:<port>/#overview` (browser address) | Open the review overview to switch scope, inspect details, open, start or archive reviews, and stop reviews individually or by scope. Start a local service first, or open the overview home with `serve.py overview` |
| `serve.py list [--json]` | List every review on this machine, including archived entries; both readable output and JSON include an archive flag |
| `serve.py status <review-dir-or-id>` | Show one review's running status |
| `serve.py stop <review-dir-or-id> [--timeout N] [--accept-unconfirmed-saves / --clear-unseen-saves N / --force-silent-saves N]` / `stop <review-dir-or-id> --status` | Coordinate one review's save protection, waiters, agent turns and HTTP service to stop, or query its persistent state. JSON states are `stopping`, `stopped` and `incomplete`; exit 0 means fully stopped; 1 means incomplete, including a count that changes during the stop and is not accepted; 2 means an invalid or ambiguous target, or that the command refused to accept before stopping because a browser storage reconnected in this run. `--accept-unconfirmed-saves` accepts only the unconfirmed browser storages an earlier stop already counted, and only when none of them reconnected in this run. A reconnected page or a changed count accepts nothing. `stop-status` is an alias for `--status` |
| `serve.py forget <short-id>` | Remove one ledger entry confirmed unnecessary and release its owned port while keeping the review directory and metadata. The overview provides this command for invalid entries |
| `serve.py prune --stale [--list] [--under DIR \| --all]` | Preview or prune stale ledger entries in bulk and release their owned ports. By default, select only missing directories under `/tmp/`, `/private/tmp/`, `/var/folders/` (or Windows `%TEMP%` / `%TMP%` / `tempfile.gettempdir()`); `--under` selects every stale entry in scope and `--all` selects every stale entry. `--delete-metadata` explicitly deletes archive, binding, delivery, waiting and stop-state metadata where safe, preserves metadata owned by another valid review, and never deletes annotations, materials or review directories |
| `serve.py check` | Run the server's security self-check |
| `wakeup.py bind` / `status` / `check` / `ack` / `unbind` | Bind the receiving harness and session and inspect identity and state; Codex desktop uses events, other harnesses can use `--adapter wait`; transfer with `bind --replace` after active batches finish |
| `notes.py wait` / `claim` | Wait for or claim work. Opt in with `--events analysis`; default receivers never claim analysis or skip an earlier round. `--round N` requires that opt-in; `--seq N` targets a batch. Every filter respects the shared queue head |
| `notes.py ensure-wait REVIEW_DIR --harness H --session S` | Run in the bound session after every start or continue of the service. Returns at once (exit 10) when its waiter is alive; when it is missing, stale or exited, becomes the claiming `wait`. It never takes over a stopped review, a mismatched binding or an in-progress batch |
| `notes.py confirm REVIEW_DIR --harness H --session S` | After each successful claim on a wait binding, write this stage's takeover receipt in the same session. Reprints that batch's brief and does not claim again. After a review claim, write it again. Use it to continue a claimed batch whose output nobody read. Desktop events use `wakeup.py ack` instead |
| `notes.py analysis REVIEW_DIR --round N --json` / `analysis-writeback REVIEW_DIR --round N --base-rev R --proposals FILE` | Read round context / write back a JSON proposal list or an object with proposals, assumptions, facts, annotation updates and dead ends; `-` reads stdin. Writeback must match the accepted baseline revision |
| `notes.py suggest-analysis REVIEW_DIR NOTE_ID --reason REASON` | Suggest analysis of an open annotation; the reviewer decides whether to start it |
| `notes.py analysis-check REVIEW_DIR --json` | Read current-line conclusions and review items without changing state; works without an open round |
| `notes.py analysis-redecide REVIEW_DIR --analysis A --node N --option O` / `analysis-note REVIEW_DIR --analysis A --note-id N --action update\|keep\|delete` | Change a prior answer / request an update, keep or delete a changed-conclusion annotation, subject to protection and confirmation rules |
| `notes.py analysis-history REVIEW_DIR --analysis A --json` | Read analysis lines, checkpoints and complete history without submitting old rounds |
| `notes.py analysis-line REVIEW_DIR --analysis A --action seal\|fork\|switch\|close\|reopen [--checkpoint CP] [--line L]` | Seal, fork from a checkpoint, switch, close or reopen, subject to analysis-wide protection |
| `notes.py analysis-refute REVIEW_DIR --analysis A --assumption AID` | Refute an assumption and fork when current decisions directly depend on it; rejected while any round in the analysis is claimed |
| `notes.py show` / `resolve` / `reopen` | List annotations, mark them resolved, reopen them. `show --locale` chooses the reading language and beats `AE_LOCALE` and the review setting; `show --json` still exports the raw values |
| `notes.py export` / `import` | Export annotations as a re-importable summary (Markdown with a version and language marker, or structured annotation JSON) / import a page export. `export --lang` follows the same priority as `show --locale`, plus `--format json`, `--all`, `--page N` and `--out <file>` |
| `notes.py done` / `review` / `diff` | Close the current stage, record a review verdict, show page by page what the draft changed; all accept `--locale` to choose the output language |
| `notes.py done REVIEW --seq N --full-check-evidence REVIEW/proof.json` | For a requested full consistency check, submit [page keys inspected, evidence and pending items](skill/annotation-everything/references/protocol.md) for this stage. A closing summary leaves the resolved count unchanged |
| `notes.py batches` | Show batch history |
| `notes.py skills` | Show or set the skill catalog and standing skills. `--locale` chooses the output language and beats `AE_LOCALE` and the review setting; scopes accept `全部` / `报告` / `讲稿` / `风格优化` or `all` / `report` / `script` / `style` |
| `check_pptx_fonts.py original.pptx [--pdf converted.pdf]` | Check fonts before and after converting a PPTX file; `--locale auto\|zh-CN\|en` or `AE_LOCALE` picks the interface language |
| `pptx_build.py --deck deck.json --out deck.pptx [--json]` | Built-in PPTX builder: writes an editable deck from an `ae-pptx-deck/1` spec — named layouts, theme colors/fonts, sections, native charts with embedded editable data, speaker notes. Deterministic bytes; exit 2 on spec errors |
| `pptx_check.py deck.pptx [--json]` | File-level checks for generated PPTX packages: parts and relationship targets, content types, layout references and placeholders, native chart structure, theme parts, section coverage; result schema `ae-pptx-check/1` |
| `pptx_render.py deck.pptx --out-dir pages/ [--json]` | Optional-tool renderer (LibreOffice `soffice` + poppler `pdftoppm`, overridable via `AE_SOFFICE` / `AE_PDFTOPPM`): current-run PNGs and an `ae-pptx-render/1` manifest binding page hashes to the source PPTX hash, with tool versions |

</details>

## Usage reference

### Layout and shortcuts

The console layout puts all annotations, processing history, review overview and help in the activity bar. The sidebar groups pages by section and shows annotation counts. In service mode, use “Stop review” in the top bar. Press `Esc` to cancel confirmation. Toggle the sidebar, speaker notes and bottom panel with `[`, `]` and `\`; this browser remembers each review's choices. Press `F` for full-screen focus, `C` for the floating composer and `⌘ / Ctrl + ↵` to add an annotation. `P` marking, `S` styling and text-selection shortcuts work in focus mode. `Esc` closes the current overlay before leaving focus mode. Layout shortcuts do not run while typing.

When presenting a paged report, press `F` and use the bottom toolbar to turn pages or exit. Press `M` to toggle the pointer. Click the current style to see the other options, or press `1`, `4` or `6` for Classic Vermilion, Coral Origami or Blue Wing. The pointer stays on across pages and turns off when you exit full screen. With the pointer on, hold the left mouse button and drag on the report to draw a red trail from the arrow tip; after you release, the trail stays for 0.6 s and fades out over 0.9 s. Moving the mouse alone draws nothing, and turning the page or leaving full screen clears the trail.

Press `R` to drag out a red rectangle, `B` to draw freehand with the pen, and `M` to return from a drawing tool to the pointer. Pressing `M` while dragging a rectangle or pen stroke discards that stroke. Rectangles and strokes are kept per page: they stay across page turns, hide when you exit full screen, come back when you re-enter, and clear on refresh. Leaving full screen also turns the drawing tools off, so press `R` or `B` again after you re-enter. "Clear page" removes the presentation marks on the current page only and leaves annotations unchanged. Press `P` to switch to annotation mode. The pointer, trails, rectangles and strokes never become annotations. [See the presentation toolbar and pointer](docs/assets/focus-pointer.en.png).

Use **Add annotation** to save a comment for later. **Add and hand to agent** saves it and sends all ready annotations across this review’s pages in one batch. If the agent hasn’t claimed the previous batch yet, new annotations join it and keep its message and revision options. Check the count beside the button before sending. In focus mode, click the batch status to see processing history. If delivery fails after saving, retry without retyping. Video reviews keep their selection dialog. Opening the HTML file directly only saves annotations locally. [See the full-screen composer](docs/assets/inline-handoff.en.png).

<details>
<summary><b>Batches, review, skills and other features</b></summary>

<table>
  <tr>
    <td width="50%" valign="top">
      <h4>✍️ Annotate the text itself</h4>
      Select text in the report or the speaker notes to mark it for deletion, propose a rewrite, or quote it in a comment. When the same page on the other side has a matching sentence, the page suggests changing both.
    </td>
    <td width="50%" valign="top">
      <h4>📍 Mark positions on the report</h4>
      Click to drop a pin, or press and drag to mark a region. Pins and regions can be moved, and regions can be resized. Exported annotations include each mark's position, as percentages measured from the top-left corner of the page.
    </td>
  </tr>
  <tr>
    <td valign="top">
      <h4>🤖 Hand off to an agent in one click</h4>
      The agent binds its receiving session, then configures a waiter or event delivery. When the reviewer clicks <b>Hand to the agent for revision</b>, it revises the report and speaker notes, rebuilds the page and records each result. The page always shows the receiving harness, short session ID and state; other sessions cannot claim a bound review.
    </td>
    <td valign="top">
      <h4>🔍 Full consistency check</h4>
      An option you can tick when submitting. Besides handling the annotations, the agent checks the entire report and speaker notes for consistent figures, metric definitions and wording, fixes the problems that the source material supports, and lists anything the reviewer needs to confirm.
    </td>
  </tr>
  <tr>
    <td valign="top">
      <h4>🧭 Draft first, then review (optional)</h4>
      Handle a batch in two stages: one model drafts the changes, then a more capable model reviews them. You can also stop after the draft and decide whether to request a review or finalize directly. Use “Finalize all” above the annotation list to accept eligible drafts across batches with one confirmation. Every annotation keeps a record of what happened at each stage.
    </td>
    <td valign="top">
      <h4>🧩 Skills and standing skills</h4>
      Finds skills in common local skill directories and plugin caches (<code>~/.claude</code>, <code>~/.codex</code>, <code>~/.agents</code>, and <code>~/.zcode</code>), lets you search them by name and description, and suggests skills based on what is being reviewed. Once a skill is set as a standing skill, the agent calls it first for every annotation within its scope.
    </td>
  </tr>
  <tr>
    <td valign="top">
      <h4>🗂️ Batch history</h4>
      See, for each submission, how many annotations were resolved, who handled each stage, and what was done. The "Current task details" switch expands or collapses the latest batch. When you reopen the page, it tells you which page you were last annotating and whether the agent has finished.
    </td>
    <td valign="top">
      <h4>🔤 PPTX font check</h4>
      Before converting a PPTX file to images, list the fonts it declares and those missing on your machine. After converting to PDF, compare against the fonts embedded in the PDF. This catches cases where a missing font is silently replaced by a different one.
    </td>
  </tr>
  <tr>
    <td valign="top">
      <h4>📚 Review overview and archiving</h4>
      Browse reviews in this workspace or across the machine, find material by status and activity, and inspect summaries and pending submissions. Open, start or archive a review, or stop reviews individually or by scope. <code>serve.py overview</code> opens without any running review; <code>--under</code> limits the directory scope. A skill copy with the overview routing rule opens it when invoked with <code>/annotation-everything</code> by itself.
    </td>
    <td valign="top">
      <h4>🔄 Automatic release updates</h4>
      The skill periodically checks its installation source for stable releases, installs and announces updates, and keeps the current copy when offline or locally modified.
    </td>
  </tr>
</table>

</details>

### Update notice after a rebuild

<p align="center"><img src="docs/assets/update-notice.en.png" alt="A rebuilt synthetic review shows a persistent update banner with Reload and Dismiss controls; the unsent annotation stays in the composer" width="92%"></p>

In service mode, rebuilding the review page shows a "Review page updated" banner at the top. It stays until you reload or dismiss it. The page never reloads automatically; clicking "Reload" preserves unsent annotation drafts on every page. Dismissing a notice keeps it hidden for that update; another rebuild shows it again. The notice also works in narrow windows and focus mode, and follows the interface language.

### Review overview and archiving

<p align="center"><img src="docs/assets/overview.en.png" alt="Synthetic review overview with a stop button for the selected review and a stop-all button for three running reviews in this workspace" width="92%"></p>

Choose "Review overview" on any running review page, or open `/#overview` at its address. The default scope is "This workspace"; switch to "All on this machine" to see other registered reviews. The workspace is the review's git repository root, or its parent directory when it is outside a git repository. Paths are relative; other workspace paths start with `~` or show only the review name. If no review is running, open the standalone overview home with `serve.py overview`, or start one with `serve.py <review-id>` first.

The list groups Running, Stopped, Archived and Invalid reviews, with the latest activity first within each group. Select a review to see its summary, purpose, audience, core questions and pending receipt/review counts. Choose "Open" for a running review or "Start and open" for a stopped one to open its page in a new tab. Starting uses its owned port; free an occupied port or refresh the overview when the ledger entry or directory is invalid, then follow the guidance to retry. Invalid entries provide a `serve.py forget <short-id>` cleanup command. The standalone overview home also prunes a confirmed count of invalid entries and refreshes immediately, with missing temporary directories selected by default. Metadata deletion is a separate action: copy the full path or open the directory for backup first. Metadata owned by another valid review is preserved, and annotations, materials and review directories are never deleted. "Back to current review" returns to the page hosting the overview.

Choose "Stop review" in the details of a running review, including one in the Archived group. The confirmation names the review and the background activity visible in the overview. The target page tries to save queued changes before the service closes. For "Stop incomplete", check the reason on that review and choose "Retry stop" after recovery. A review can be restarted from "Start and open". Stopping the review that hosts the overview ends its connection. Open the overview from a running review to refresh it.

Use "Stop all running reviews" after checking the scope and count in the confirmation. The count includes archived reviews that are still running. Confirmation fixes the targets for that batch. To stop reviews started later, check the scope and count again before starting another batch. The overview displays each result and reports "All stopped" after every target confirms its stop. For a partial result, resolve the issues shown and choose "Retry failures only". If the review hosting the overview has stopped, start it using the command shown in the result and refresh the same tab to retry. The restarted host keeps its confirmed result for that batch.

Archiving hides reviews that are no longer being advanced from the default list. Annotations, submissions and the owned port remain, and the service keeps running. Choose "Expand" or "Show archived" to reveal them, then select a review and choose "Unarchive". An archived current review displays a banner in both views and still accepts annotations and submissions; archiving does not cancel submitted processing requirements. `serve.py list` still includes every review and marks archived entries.

The overview home (`serve.py overview [--under DIR]`) is the overview's other host: it opens with no review running, and the old path into the overview from any review page stays the same. Its reserved address is recorded in the review ledger, and a restart after quitting returns to the same address. One home runs per ledger; the same start configuration (normalized `--under`, an explicit `--port`, `--locale`, hook arguments and the hook working directory) reuses the running instance, and a different configuration exits non-zero, asking you to quit first. The home avoids reviews' owned ports, and review services avoid the home's reserved port when assigning, claiming or falling back; an occupied reserved port falls back temporarily for that run with a warning. `--under` follows the same directory-containment rule as `serve.py list --under`, and listing, starting, archiving, individual or batch stops, pruning and directory opening are validated server-side against that scope. Quit the home with `Ctrl+C`; while it runs, `update.py` defers updates, and `ae.py uninstall` refuses until `--stop-servers` verifies the process identity and stops it. When the invoked skill copy lacks `overview`, check `serve.py --help` and upgrade the copy following the guidance.

<p align="center"><img src="docs/assets/overview-home.en.png" alt="Standalone overview home showing batch controls for running and invalid reviews in a sample directory" width="92%"></p>

<details>
<summary><b>Current task and stopping a review</b></summary>
<br>
<p align="center"><img src="docs/assets/batch-controls.en.png" alt="Current task details switch in processing history" width="88%"></p>
Press `J` or click the agent status to open "Processing history". The current task is the latest batch handed to the agent. Its details start collapsed; expand them to see the note, requirements, stages and summary. Polling and language changes preserve the expanded state; a new batch starts collapsed.

Choose “Stop review” in the top bar. The confirmation describes the scope of active agent work and how to reopen the review. The page sends pending changes first. If saving fails, recover the changes and try again. If the service lacks stop status support, follow the upgrade guidance. [Review workflow](skill/annotation-everything/references/workflow.en.md#4-start-the-service-and-wait)

The page and other tabs at the same review address show “Stopping review”, “Review stopped”, or “Review not fully stopped”. Expand “Stop components” to see the results. After addressing an incomplete component, choose “Retry stop”. When the original browser storage is gone, none of those storages reconnected in this run, and the unconfirmed count is already shown, the overview offers “Accept the N unconfirmed browser storages and continue”, and the CLI uses `--accept-unconfirmed-saves`. That is not a page save receipt. Ordinary acceptance requires an unchanged count and no reconnections or unresolved changes. If the connection drops before the page confirms the result, run `serve.py stop <review-id> --status` for the persisted status.

The bottom bar shows the save status for this browser. “Save now” sends added notes and queued actions. Drafts stay in the editor. Each other browser confirms saving independently.

If browser storage is full, only the original tab holds changes that could not be queued. Keep it open, free up space and choose “Save now” in that tab. If the service rejects a note and the editor cannot restore it, download the failed changes from Annotations.

If stopping fails, reconnect in the original browser and retry. The overview and CLI count storage contexts from previous runs (`unseen`), active within 30 seconds (`active`), silent for longer (`silent`), and those with reported changes or failures awaiting a successful receipt (`changed`). Retry to refresh older records that lack counts.

- For mixed results, clear eligible historical registrations separately in the overview or append `--clear-unseen-saves N` to the stop command using the `clearable` count. The command also works offline. Run a normal stop first to refresh the count. If unsaved changes remain, the result stays `incomplete`.
- Only when all remaining contexts have been silent for over 30 seconds with no pending reports can you accept the risk in the overview or append `--force-silent-saves N` using the `silent` count. A frozen page may still have unsent edits that could be lost permanently. The service rechecks eligibility and records the count and time. Active contexts and those with reported changes or failures still require a successful save.

Stopping preserves materials, annotations, submissions, processing history, the receiver binding, the owned port, and open tabs. Other reviews and the shared agent session keep running. Use the displayed `serve.py <review-id>` command to reopen this review explicitly.
</details>

<details>
<summary><b>Export and import annotations</b></summary>
<br>
<p align="center"><img src="docs/assets/notes-export.en.png" alt="All annotations panel: choose export language, copy for an agent, download as Markdown or JSON, import" width="88%"></p>
When no agent is waiting, you can copy all annotations from the All annotations panel and paste them to any agent, or download them as a Markdown or JSON file and import them later.

The first line of the Markdown is a format marker (`<!-- annotation-everything export v1 lang=… -->`) that names the format version and the content language, so parsing picks the Chinese or English grammar from the file itself and never from the language of the importing interface: a Chinese export imports in an English page and an English export imports in a Chinese page, and both land with the same stored values. The export language can be picked in the panel (following the interface by default) or on the command line with `notes.py export --lang en`. Annotation text, quotes, resolution notes and skill names stay as written; only the surrounding wording is translated. Exports without the marker are read as the older Chinese format, and text that matches nothing gets a clear message instead of a guess. Older tools cannot read an English export and are told to upgrade rather than left to guess. The command line exports the same way: `notes.py export <review-dir> [--lang zh-CN|en] [--format json]`.
</details>

### Drafting from source material and verifying reports

When no report exists yet, give the agent your source material and requirements. The agent follows the [built-in generation guide](skill/annotation-everything/references/generation.en.md), shipped with the skill, to clarify a nine-dimension checklist before drafting and call the host's Q&A tool in a single round for missing density, visual style, or navigation preferences (or explain why if the Q&A tool is unavailable, and continue with explicit pending defaults if an async prompt goes unanswered).

- **Executable density and length rules**: reports target `presentation-led`, `standalone reading`, or `deep review` density, remain self-contained with or without speaker notes, and record whether length limits are `hard` or `reference` targets and whether `data-kind="supplement"` supplementary pages count (`request.lengthSpec`). A single `hard` page count is an upper bound; legacy records retain exact-count checks. Internal contradictions trigger tradeoff confirmation, and unresolved conflicts or unanswered Q&A items prevent delivery.
- **Concrete visual and task-oriented navigation**: abstract style words and references are translated into concrete variables, typography hierarchy, grid, whitespace, and chart rules verified under both standalone HTML and AE's `1280×720` Shadow DOM review scaling; reports support overview comprehension, section-topic lookup, and bidirectional conclusion ↔ evidence/supplement navigation via `href="#page-<key>"` (with `data-page-ref` fallback and a viewer back button across rebuilds).
- **Shared verification and legacy compatibility**: external generation skills follow the same alignment and verification rules (`record.alignment`, `report.navigation`, extended `record.length`, plus `request.alignment`, `request.qa`, `request.lengthSpec`, and `deviations` inside `ae-report-record/1`), while older records without the new fields stay valid and show unrecorded preferences cleanly.
- **Verify each deliverable.** Record required files in `request.deliverables` and versions and evidence for additional files in `deliverables[]`. Follow the [PPTX guide](skill/annotation-everything/references/generation-pptx.en.md) to check package structure, rendering, fonts, each slide and consistent figures across formats. When PowerPoint compatibility is required, document an actual open and edit test.

The agent still uses the supplied [base report stylesheet](skill/annotation-everything/references/report-base.css) by default. Reading source material depends on the host's available capabilities. The agent records what was read, partly read or unreadable, including the scope and reasons, and preserves citations and calculation definitions for key claims and figures. Gaps and deviations are disclosed; if all substantive material is unreadable, the draft cannot be declared complete. The report, requested speaker notes and `report-record.json` verification record stay beside the controlled source material. The generation guide defines the record and the workflow.

For a newly generated report, write a one- or two-sentence `summary` in its verification record to identify it in the overview. The field is optional and older records remain valid. Without it, the overview shows "(No summary)" with the cover title. The summary does not replace the report's verification verdict; see [step 4, "Write the verification record," in the generation guide](skill/annotation-everything/references/generation.en.md).

Duplicate page keys or failed strict section checks stop a rebuild and preserve the previous review page and manifest. Supply any declared speaker notes, repair broken links and missing assets, then confirm affected annotations. Existing reports can enter review without a record. Older records lacking version evidence, updated hashes alone or a lone `checked` flag still require verification. Inspect `record.currentInputs` and `record.impact` in `report_check.py --json`. Follow the [revision workflow](skill/annotation-everything/references/workflow.en.md) to maintain `verifiedInputs` and evidence for each check.

The `verdict` object separates program checks (`programPassed`), draft completion (`draftComplete`), HTML delivery (`deliverable`) and the full request (`requestComplete`). The agent must independently verify sources and inspect every page in both standalone HTML and the review page. A batch can close with progress recorded. The request is complete only when every required file is ready.

### Language and agent guides

One skill copy handles Chinese requests such as “按批注改” and English requests such as “review this report” or “apply my annotations”. The same `annotation-everything` entry point loads the [Chinese workflow](skill/annotation-everything/references/workflow.zh-CN.md) or [English workflow](skill/annotation-everything/references/workflow.en.md) on demand. Both read one [shared safety and protocol reference](skill/annotation-everything/references/protocol.md), including the stop before review, subagent permission, and evidence and uncertainty requirements for a full check. No language-specific installation is needed.

Supported languages are Simplified Chinese and English. English regional tags share the English resources; `zh` and `zh-Hans` map to Simplified Chinese. Traditional Chinese and other languages are not supported. The saved browser preference overrides the review default. `auto` matches browser languages in preference order and falls back to English. New reviews and old commands without a language setting remain Chinese. Interface, material, and annotation languages are independent; switching preserves drafts and unsent changes.

The page separates service connection from receiver binding and always shows the harness, short session ID, and waiting, processing, takeover-unconfirmed, or receiving-unavailable state. Stopping a waiter retains the binding; receivers never switch automatically. Finish active batches before an explicit transfer. A claim is not a takeover receipt. See [Receiver binding and transfer](skill/annotation-everything/references/receiver-binding.en.md) for setup and session changes.

Service mode accepts real submissions through a running waiter or hook. Automatic agent wake-up depends on host support. Codex desktop supports a review-scoped binding: the agent runs `wakeup.py bind REVIEW_DIR`, then normal `serve.py` starts and restarts restore event delivery. The page distinguishes desktop acceptance from actual chat acknowledgement. No Codex configuration changes are required. See [Agent mechanisms](skill/annotation-everything/references/agent-mechanisms.en.md#event-delivery-flow-verified-platforms-only) for compatibility and idle-chat verification. Opening `index.html` directly supports browser annotations, copying, and exports; import those annotations to give them to an agent. JSON preserves the annotation structure and review identity. Markdown omits IDs, page keys, timestamps, and processing batches and retains the legacy grammar's text limits; see the [format reference](skill/annotation-everything/references/formats.en.md). The [delivery evidence](docs/locale-delivery.en.md) records three complete language combinations, the compatibility matrix, environment, and limits.

[Codex idle-wakeup acceptance](docs/codex-delivery.en.md) records two real idle submissions from an isolated synthetic page, normal restart recovery, and adapter limits. [Takeover-receipt acceptance](docs/session-receipt-acceptance.en.md) records the states covered by automation and the real-host wake-up that is still unverified.

<details>
<summary><b>Bilingual interface and exchange-format coverage</b></summary>

The review page can use Simplified Chinese or English. Pass `--locale auto`, `zh-CN`, or `en` when building; the page can switch language too, and the choice stays in this browser. Annotation text stays as written, and the stored target values `报告`, `讲稿`, and `报告和讲稿` do not change with the language. Omitting `--locale` keeps a new review in Chinese and leaves an existing review on its saved choice. Adding, editing, deleting and reopening annotations, quotes, quick delete and replace, pins and area selection, re-annotating, styling, page numbers, the speaker-notes column, Q&A labels, the help text, tooltips and accessible names all follow the current language, as do the confirmation dialogs. So do the skill box, its suggestions and "Suggested" tag, the empty result, the standing-skill scope labels and add/remove prompts, and the output of `notes.py skills`. Search still matches the skill catalog's original name and description, and the stored scope values `all` / `报告` / `讲稿` / `style` stay unchanged. Exported Markdown can be Chinese or English (following the interface by default); both the page and CLI can import either language. The "Hand to the agent for revision" dialog, submission badge, batch history, resume hint and connection guidance also follow the current language. Submission options (finalize or stop at drafted, allow subagents, full check) do not depend on the interface language.

</details>

## Installation and maintenance

The management command is `ae.py` at the repository root (Python standard library only), with these subcommands: `install`, `upgrade`, `doctor`, `repair`, `uninstall`, and `vault` for the macOS vault. The tool is an Agent Skills skill: any agent that adopts the open Agent Skills standard can load `SKILL.md` and follow it. It installs into Claude Code's skill directory by default. `--target` and `--link` cover every other agent's skill directory (see below).

### Installation commands and maintenance options

Installation requires Python 3.9 or later. Formal support covers macOS and Linux. Windows 11 x64 PowerShell installation, review, Office materials, capability-based handoff, and maintenance await final Windows desktop acceptance.

```bash
python3 ae.py install                            # install: copy the skill into ~/.claude/skills/ (the skill copy)
python3 ae.py install --target <dir>             # or into another skills root (the copy lands at <dir>/annotation-everything)
python3 ae.py install --link codex,agents,zcode  # optional: also symlink the copy into these agents' skill directories
python3 ae.py install --link antigravity,gemini-cli  # optional: Antigravity and Gemini CLI each have their own skills directory
python3 ae.py install --link cursor=~/.cursor/skills  # --link also accepts name=path to link any skills directory
python3 ae.py doctor                             # check: installation, runtime, optional tools, dev environment
python3 ae.py repair                             # repair: prints a plan first, fixes the safe items automatically
python3 ae.py uninstall                          # uninstall: remove the skill copy and links, keep the review ledger by default
python3 ae.py doctor --target <dir>              # doctor/repair/uninstall accept the same --target to locate a custom copy
python3 ae.py doctor --locale en                 # optional: interface language auto, zh-CN or en (before or after the subcommand)
python3 ~/.claude/skills/annotation-everything/scripts/update.py check  # check releases now without installing
python3 ~/.claude/skills/annotation-everything/scripts/update.py now    # check now and install a newer release
```

On Windows PowerShell (ordinary user permissions; no admin, Developer Mode, symlinks, or WSL needed):

```powershell
$env:PYTHONUTF8 = "1"
python ae.py install                            # install to %USERPROFILE%\.claude\skills\annotation-everything
python ae.py install --target "D:\AgentSkills"  # or install directly into any agent skills root without symlinks
python ae.py upgrade                            # manual upgrade (stop running review services, waiters, and overview home first)
python ae.py doctor --target "D:\AgentSkills" --json
```

If `--link` fails on Windows because the account lacks symlink privilege, no elevation is attempted and the command exits non-zero with the direct install command without `--link` (preserving `--target` if given, or pass `--target <agent-skills-dir>` to install directly into an agent skills directory) and the `--link` retry command; Phase 1 Windows uses manual `python ae.py upgrade` (or `python ae.py install` for a fresh copy) instead of automatic in-place updates.

`install --link` and `upgrade --link` preserve existing links that already point to the selected skill copy. If a later link fails, the command restores replaced links and removes only links created by that attempt. Restoring an existing link does not require symlink creation privilege.

- **Installed files**. Evaluation cases and mock skills live in `skill/annotation-everything/evals/` in the source checkout. `install` (including `--target`), `upgrade`, automatic updates and `repair` exclude top-level `evals/` from the copy and its install record. Nested directories with that name and other runtime files still ship. An older updater may include the samples on its first update. Run the new `ae.py repair` to remove them, even at the same version. The tools check the previous install record and preserve the copy if they find edited samples or unknown files in `evals/`. Reinstalling or repairing still overwrites edits to other runtime files.

- **Release updates**: when an agent follows `SKILL.md`, each skill copy checks its install source's `origin` for stable version tags (`vMAJOR.MINOR.PATCH`) at most once a day, and automatically installs and announces a newer release. Prerelease tags are ignored. Automatic updates replace only the copy that is running the update script. They do not scan other host directories and do not install unreleased local commits. Offline, authentication, and source errors leave the current version usable. Local changes in the skill copy or a running review server or annotation process defer the update with a notice. Stop them and run `update.py now` to retry. For a custom installation, substitute that skill copy's path in the commands above. Set `AE_AUTO_UPDATE=0` to disable automatic checks; manual commands still work.
- Updates replace only the skill copy: its symlinks, review ledger, review directories, and source checkout are preserved. The release checkout used for later checks, repairs, and updates normally lives in `${XDG_DATA_HOME:-~/.local/share}/annotation-everything/updates/`; if that overlaps the copy, it lives in a separate directory beside it. Keep it while using that skill copy. To get the updater for the first time, run `ae.py install` once from a version that contains it. When upgrading an existing review, stop its old service, rebuild the review page, start the new service, and refresh the browser.
- Updating requires Git, access to the source repository, permission to enumerate local processes, and filesystem support for atomic directory exchange (`renamex_np` on macOS or a Linux C library that provides `renameat2`). A restricted environment leaves the current version in place and reports the limitation; run `update.py now` in a terminal with the required permissions. After a successful exchange, the old copy stays in `.ae-update-*` beside the installed copy so concurrent changes can be recovered.
- Each check reports pass / warning / failure; failures include a repair or diagnostic command. Exit code 0 means all passed or only warnings, 1 means there are failures, and 2 means the command itself failed (`doctor --json` outputs `error`). Development checks appear only when the current working directory is inside the source repository.
- Run `ae.py doctor --json` for the target and inspect `skill-copy-present`, `skill-copy-source`, `skill-copy-sync` and `skill-copy-version`. Once all four pass, compare `commit` in the copy’s `.install-record.json` with the intended revision. An automatic update can point the copy at a separate release checkout. See [installation, warnings and host checks](docs/verify/skill-evidence.md).
- **Interface language**: `ae.py`, `serve.py` (`serve` / `status` / `stop` / `list` / `forget` / `check` / `overview`), `notes.py`, `check_pptx_fonts.py` all accept `--locale auto|zh-CN|en` (before or after the subcommand) and the `AE_LOCALE` environment variable; generator help, results, and resource diagnostics follow the explicit `--locale`, then `AE_LOCALE`, then the saved review setting. The order is the explicit flag, then `AE_LOCALE`, and Chinese when neither is set; only `auto` reads `LC_ALL` / `LC_MESSAGES` / `LANG`. `serve.py serve`, `serve.py status` and `serve.py stop` also fall back to the `locale` saved in that review once its directory is resolved; `list`, `forget`, `check` and `overview` do not map to a single review and only honour the first two levels. An unsupported choice stops the command with exit code 2 and an explanation, changing nothing. Help, option descriptions, missing values, invalid values and command failures all use one language; source paths, commands, font names, skill names and raw system errors stay as they are.
- **Machine verdicts are separate from human wording**: in `doctor --json`, `category`, `level`, `code` and `summary` are the verdict fields older consumers read and stay in Chinese regardless of language; the language-independent additions are each item's `status` (`pass` / `warn` / `fail`) and `category_id` (`install` / `tools` / `dev` / `runtime`), plus the top-level `schema` (structure version) and `locale` (which language `message` uses). New consumers can compare `status` / `category_id` without comparing localized labels, while `message` and `fix_command` follow the language. `serve.py` works the same way: HTTP statuses and reason codes (`bad-host`, `cross-site`, `bad-origin`, `no-origin`, `bad-content-type`, `chunked`, `bad-length`, `too-large`, `bad-json`, `not-found`, `preflight`, `no-index`, `no-note`, `server-error`, `review-mismatch`, `no-api`) never change with the language, only the explanation does; an unknown error names the type and the recovery step and never echoes request content.
- In `repair`, deleting stale ledger entries (`--forget-stale`), stopping orphaned servers (`--stop-orphans`), and replacing a real directory with a symlink (`--replace-with-links`) are destructive and need their explicit flags; `--dry-run` only prints the plan. Plans and execution reports state plainly that nothing was executed this time, in either language.
- `repair --replace-with-links` refuses to replace the skill source directory or any directory that contains it or is inside it. It protects both the source beside the running `ae.py` and the source in the resolved repository, preserving uncommitted changes even when `--target` selects another installed copy.
- `uninstall` never touches review directories; `--purge` also deletes the review ledger; a running `serve.py` blocks it unless `--stop-servers` stops it first.
- **Install into another skills directory**: by default `install` copies the skill into `~/.claude/skills/` (`CLAUDE_SKILLS_DIR` still works as an override); `--target <dir>` installs to `<dir>/annotation-everything` instead. `doctor`, `repair` and `uninstall` accept the same `--target` to check, fix and remove that copy, and failing items' fix commands repeat the same `--target`. `--link` accepts registered host names (for example `codex`, `agents`, `zcode`, `antigravity`, `gemini-cli`) and also `name=path` (e.g. `cursor=~/.cursor/skills`) to symlink the copy into any skills directory and record it. The registered names come from the skills CLI global directory table (2026-11-17), including Antigravity at `~/.gemini/config/skills` and Gemini CLI at `~/.gemini/skills`. `doctor` checks these directories together. A real directory named annotation-everything that is not a symlink to the canonical copy produces a warning and two commands: `repair --replace-with-links` (explicit; replaces the real directory with a symlink to the canonical copy) and `install --target <that directory>` (upgrades that copy in place). Without the flag, the real directory is not deleted or replaced. Environment-variable locations outside the home directory are not registered and are not scanned. Custom links show up in the checks too (dangling ones fail with a fix command), `repair` rebuilds them and `uninstall` removes them. The install record lives inside the copy, so once the copy is gone an unregistered custom link can no longer be discovered automatically; links in registered directories still have the scan fallback.
- Before stopping a server, the command verifies that Python is executing the script from this repository or the current skill copy, then checks the process identity again before sending a signal; it refuses to stop an unverified process. `--purge` removes only known ledger files and refuses to proceed if the ledger is corrupt or its directory contains other files or unregistered review directories.

Install from a checkout with the overview routing rule to use `/annotation-everything` by itself in an agent that supports skill slash commands. For a specific task, tell your agent what to do, such as "review this report and its speaker notes" or "I've finished annotating, apply my notes". Wake-up and skill invocation vary by agent. [Agent mechanisms reference](skill/annotation-everything/references/agent-mechanisms.en.md)

Before an agent runs a repair with `--purge`, `--forget-stale`, `--stop-orphans`, `--stop-servers` or `--replace-with-links`, it must obtain user consent. Read `status` / `category_id` for machine decisions. Fix failed installation checks using their `fix_command` and rerun the check; report runtime problems and optional-tool warnings separately.

## Security and privacy

| Constraint | How it is enforced |
|---|---|
| Reachable from this machine only | The server listens on `127.0.0.1` only, validates the Host header, and never sends cross-origin resource sharing (CORS) headers |
| No cross-site forged writes | Write requests must come from the same origin as the page and use a JSON content type |
| Only what is needed is exposed | Only `index.html` and the `/api/*` endpoints are served; no other file in the review directory is reachable through the server |
| No third-party Python packages | The runtime uses the Python standard library only; the font check calls `fc-list` (or the Windows font registry fallback when `fc-list` is absent on Windows) and `pdffonts`, and explains how to install missing tools |
| Network access | Review servers coordinate through the local loopback interface. The updater contacts the installation's Git remote without sending review data or telemetry. The page embeds local images and fonts and blocks external report resources |
| Your data stays local | Annotations and the review page live in the review directory you choose; the local review ledger `~/.annotation-everything/` records only review IDs, directory paths and ports. Private reviews are registered only inside the vault |

Private reviews are stored in the vault, a macOS volume encrypted with AES-256:

- **While locked**: material, annotations, review names, titles, and paths exist only as ciphertext. The review ledger records only the port range reserved for the vault.
- **While unlocked**: review pages do not read or write localStorage or sessionStorage, responses are not stored in the browser cache, and the tab title is always “Private review”. The vault does not appear in the Finder sidebar, and Spotlight indexing is off.
- **Password**: the reviewer enters it on the overview home or in a terminal. It is never written to logs, files, or the keychain, and never goes through the agent. A forgotten password cannot be recovered.
- **Not protected**: content sent to the model provider, agent host session history, access by other local programs while unlocked, traces left by external programs, and data left on an SSD.

If a vault is present, `ae.py uninstall --purge` refuses to delete the review ledger. See [The vault and private reviews](docs/vault-privacy.en.md) for the full scope, limits, and operations.

Full validation during PR review includes `serve.py check` to verify these constraints; server security checks are deferred to that stage during implementation.

See [SECURITY.md](SECURITY.md) to report a vulnerability.

## How it works

### Architecture

Every component runs on your machine. The browser talks only to the local server; the agent reads and writes the same review directory through a command-line tool; and the review ledger records nothing more than each review's ID, directory and port.

```mermaid
flowchart LR
    U(["Reviewer"]) --> B["Browser<br>review page"]
    B <-->|"HTTP<br>127.0.0.1 only"| SV["serve.py<br>local server"]
    SV <--> DIR[("Review directory (one per review)<br>index.html: review page<br>review.json: review ID, sources and build options<br>notes.json, notes.jsonl: annotations and change log<br>handoff.json: submitted batches and their status<br>skills.json: skill catalog and standing skills<br>analysis/: append-only question and answer events")]
    NP["notes.py<br>annotation command line"] <--> DIR
    A(["Agent"]) <-->|"wait / show / analysis<br>resolve / done / analysis-writeback"| NP
    A -->|"revises per the annotations"| SRC["Source material<br>report: page-by-page HTML<br>speaker notes: Markdown"]
    SRC --> BV["build_viewer.py<br>builds and rebuilds the review page"] --> DIR
    L[("Review ledger<br>~/.annotation-everything/<br>review ID → review directory, dedicated port")] -.-> SV
    L -.-> NP
```

### One revision, end to end

```mermaid
sequenceDiagram
    autonumber
    actor U as Reviewer
    participant P as Review page (browser)
    participant S as Local server (127.0.0.1)
    participant A as Agent

    A->>S: Build the review page with build_viewer.py, start the server with serve.py
    A-->>S: Run notes.py wait to wait for the reviewer's submission
    U->>P: Annotate page by page: rewrite, quote, drop pins, mark regions
    P->>S: Each annotation is saved to the review directory automatically
    U->>P: Click "Hand to the agent for revision", optionally with the full consistency check
    S-->>A: Notify the agent and deliver this batch
    A->>A: Revise the report and speaker notes page by page, regenerate the review page
    A->>S: Mark each annotation resolved with notes.py resolve, then close the batch with notes.py done
    S-->>P: The page shows progress and batch history
    A-->>S: Run notes.py wait again for the next batch
```

### The life of a batch

Each click on **Hand to the agent for revision** creates a batch. Without the two-stage flow, a batch goes straight from "In progress" to "Resolved". With draft first, then review, a finished draft also goes through review, unless the reviewer finalizes it directly.

```mermaid
stateDiagram-v2
    direction LR
    state "Waiting to be received" as pending
    state "In progress (draft)" as claimed
    state "Drafted, awaiting review" as drafted
    state "Waiting for review" as review
    state "Under review" as reviewing
    state "Resolved" as done

    [*] --> pending: Reviewer clicks "Hand to the agent for revision"
    pending --> claimed: Agent receives it
    claimed --> done: Single stage, finished
    claimed --> drafted: Draft done, asked to stop for review
    claimed --> review: Draft done, asked to finalize
    drafted --> review: Reviewer requests a review
    drafted --> done: Reviewer finalizes directly
    review --> reviewing: Reviewing agent receives it
    reviewing --> done: Review finished, finalized
    done --> [*]
```

### Draft first, then review

The reviewing agent gives a verdict on each annotation: approve it, revise it further itself, or return it to the reviewer to decide. It never sends an annotation back to the drafting agent.

**Finalize all** appears above the annotation list when eligible drafts exist, with their count. Confirm once to finalize drafts in batches that are awaiting the reviewer or waiting for agent review. The confirmation lists the batches and skipped count. Batches being drafted or reviewed stay unchanged, including any review claimed after the confirmation opens. The result reports actual finalized and skipped counts and explains skipped drafts. Single-annotation and per-batch finalization remain available. Finalization is a reviewer decision; agents have no bulk-finalization CLI command. File mode, a disconnected service, or an older service shows recovery guidance; update the skill, restart the service and refresh when needed.

<p align="center"><img src="docs/assets/finalize-all.en.png" alt="Finalize all button with the number of eligible drafts above the annotation list" width="88%"></p>

```mermaid
flowchart LR
    S["A batch of annotations"] --> D["Draft<br>for example, by a lower-cost model"]
    D --> W{"What the reviewer asked for"}
    W -->|"Stop for review"| H["Reviewer checks the draft"]
    H -->|"Request a review"| RV
    H -->|"Finalize directly"| F["Resolved"]
    W -->|"Finalize"| RV["Review<br>for example, by a more capable model"]
    RV -->|"Approve"| F
    RV -->|"Revise further itself"| F
    RV -->|"Return to the reviewer"| U["Flags the annotations that need the reviewer's decision, with reasons"]
```

## Project layout

```text
skill/annotation-everything/       the skill itself; install copies runtime files except top-level evals/
├── SKILL.md                       bilingual discovery and on-demand workflow entry
├── LICENSE, NOTICE                 license and attribution notice shipped with the skill copy
├── references/
│   ├── protocol.md               shared safety, stop conditions, and protocol
│   ├── workflow.zh-CN.md          Chinese workflow
│   ├── workflow.en.md             English workflow
│   ├── analysis.zh-CN.md          Chinese analysis-round receive, read and writeback guide
│   ├── analysis.en.md             English analysis-round guide
│   ├── generation.zh-CN.md        Chinese generation guide, checklists and record contract
│   ├── generation.en.md           English generation guide, checklists and record contract
│   ├── report-base.css            base stylesheet for page-by-page HTML reports
│   ├── agent-mechanisms.zh-CN.md  Chinese agent mechanism reference
│   ├── agent-mechanisms.en.md     English agent mechanism reference
│   ├── receiver-binding.zh-CN.md  Receiving session identity, states and explicit transfer
│   ├── receiver-binding.en.md     English receiver binding and transfer
│   ├── word-native.{zh-CN,en}.md  Connect or recover a Word review and open its browser viewer
│   ├── formats.md                 Chinese input and output formats
│   └── formats.en.md              English input and output formats
├── locales/                       Chinese and English messages (zh-CN.json, en.json) and the locale contract
├── word-taskpane/                 Word add-in manifest and task pane assets
├── scripts/
│   ├── build_viewer.py            builds the review page index.html and review.json
│   ├── video_review.py            probes MP4 timing and preserves registered cut versions
│   ├── video_source.py            links a cut to a project and records the reviewer’s choice
│   ├── video_engines.py           discovers compositions and renders the selected project entry
│   ├── docx_review.py             renders DOCX pages, records pagination confidence and structure diagnostics, relocates annotations by paragraph
│   ├── docx_edit.py               writes DOCX annotation edits at byte level, with validation, backup and atomic replacement
│   ├── word_taskpane.py           same-origin HTTPS connection and identity checks for the Word task pane
│   ├── word_context.py            selected Word passages, batch recall and return of explanations and suggestions
│   ├── word_revisions.py          selected Word changes, one-use write permissions and native readbacks
│   ├── pptx_reader.py             safe PPTX package reader: OOXML element model, capability matrix and slide identity
│   ├── pptx_report.py             builds PPTX pages from LibreOffice or an external PDF with Poppler and font evidence
│   ├── pptx_text.py               optional page and character position checks with Poppler GLib and pdfinfo
│   ├── pptx_powerpoint.py         exports PPTX images with local PowerPoint: sandboxed copy, export by unique name, close-then-delete on failure
│   ├── pptx_edit.py               writes PPTX text, notes, and whitelisted geometry/style edits with preflight, snapshot and atomic replacement
│   ├── pptx_build.py              built-in PPTX builder: deterministic editable decks from an ae-pptx-deck/1 spec (layouts, theme, sections, native charts, notes)
│   ├── pptx_check.py              file-level checks for generated PPTX packages: parts, relationships, layouts, chart structure, sections
│   ├── pptx_render.py             renders a PPTX to per-page PNGs via optional LibreOffice/poppler, with a hashed render manifest
│   ├── report_check.py            report verification: deterministic rules, coverage and delivery verdict
│   ├── report_freshness.py        input fingerprints, affected pages and revision evidence
│   ├── i18n.py                    loads the shared catalogs and fills in the chosen language; holds the process-wide interface language state (set once by an entry, shared by every module); the command line boilerplate shared by every entry (reading --locale, translating argparse errors, reporting an unsupported language)
│   ├── update.py                  checks stable releases and updates the skill copy
│   ├── content_manifest.py        fingerprints the skill copy's files, directories and links
│   ├── viewer_template.html       review page and overview template (server mode and local file mode)
│   ├── serve.py                   local server: serve / status / stop / list / forget / check / overview
│   ├── review_overview.py         overview scope, report metadata and archive markers
│   ├── review_save.py             save receipts from the target review's browser
│   ├── review_stop.py             persistent review stop state and coordinated component shutdown
│   ├── wakeup.py                  Receiving session binding; Codex events, receipts, cancellation and deduplication
│   ├── listener.py                Bound session listener status and waiter coordination
│   ├── notes.py                   annotation command line: wait / show / resolve / done / review and more
│   ├── notes_store.py             annotation storage: atomic writes, file locks, change log
│   ├── analysis_store.py          append-only analysis events, round state and annotation links
│   ├── export_format.py           annotation exchange format: the marked Markdown grammar and the JSON backup
│   ├── ledger.py                  review ledger: review IDs, review directories and dedicated ports (including the overview home's reserved port); service status file and liveness check, copied-directory check
│   ├── vault.py                   macOS vault: encrypted volume backend, lifecycle and path checks
│   ├── vault_reviews.py           registers and finds private reviews, copies their material and runs the lock procedure
│   ├── vault_daemon.py            idle timer and auto-lock daemon for the vault
│   ├── vault_move.py              moves reviews into and out of the vault: verified copy, path rewrite, ledger transfer and rollback
│   ├── match.py                   finds matching sentences between the report and the speaker notes
│   ├── skill_sources.py           discovers skill directories on this machine
│   ├── fsutil.py                  shared helper for atomic writes, file locks and CSP script hashes
│   └── check_pptx_fonts.py        PPTX and PDF font check
└── evals/                         skill evaluations, including generation, verification and revisions (source-only, excluded from installed skill copies)
ae.py                             unified management command: install the skill copy, upgrade it manually, doctor checks it, repair fixes it, uninstall removes it, vault manages the macOS vault
verify.py                         unified verification entry: plan explains the scope, run executes and records, report only reads
verify_fix.py                     change preview, exclusive ownership and safe Python fixes
verify_text.py                    tracked text inventory, read-only trial and evidence
verify_text_web.py                template, pane, script and documentation checks
verify_text_config.py             configuration, dictionary, workflow, shell and Git checks
verify_text_policy.py             rule promotion, baselines and recurrence checks
verify_selection.py               staged test selection and shadow comparison strategy: versioned mapping, conservative fallback and gap comparison
verify_evidence.py                evidence reuse policy: valid same-input same-environment passes are referenced across stages
verify_report.py                  continuous efficiency reports, comparable groups and bounded deduplicated reviews
verify_parallel.py                bounded process scheduling inside a verification group; existing locks and failures are preserved
host_isolation.py                 host isolation protocol: locks and declarations for mutual exclusion by shared resource
pyproject.toml                    pinned Ruff configuration (version, py39 target, 120-column line length and rule set)
.git-blame-ignore-revs            revisions ignored by git blame (such as the whole-repo Ruff formatting commit)
fixtures/sample/                   synthetic sample (fictional data)
fixtures/docx/                     synthetic DOCX samples, generators and saved Word review checks
fixtures/pptx/                     synthetic PPTX sample generator (multi-page, styled runs, notes, read-only structures)
fixtures/video/                    reproducible Remotion and HyperFrames projects with picture and sound changes
fixtures/show-baseline/            verbatim baselines of notes.py show output in Chinese and English (synthetic data)
fixtures/verify-doc-allowlist.json  synthetic document-gate paths and dependency-contract examples
fixtures/verify-text-bytes.json    protected licenses, snapshots and verbatim baselines
fixtures/external-report-skill/    synthetic external generation skill; its output goes through the same acceptance
fixtures/external-report-skill-lite/ limited variant of it; proves missing evidence is reported as gaps
tests/                             unit tests and end-to-end browser tests
tests/test_report_alignment.py     pre-draft 9-dimension alignment, density/length, visual & navigation contracts
tests/test_build_integrity.py      build and rebuild safeguards, assets and annotation targets
tests/report_inputs.py             synthetic verification records and inputs
tests/test_report_freshness.py     stale revision evidence, partial rechecks and recovery
tests/test_verify_text*.py         text inventory, specialized trials and rule promotion
tests/test_verify_fix.py           ownership, write protection and idempotent formatting
tests/test_grade_iteration.py      skill execution evidence, automatic assertions and pending grades
tests/test_section_requirements.py section checks on build and rebuild, page navigation and compatibility
tests/test_docx_review.py          DOCX rendering, pagination, untrusted input and integration regressions
tests/test_docx_anchor.py          DOCX annotation locations, rebuild remapping, show and export
tests/test_docx_edit.py            DOCX write-back, byte preservation, preflight gates, failure recovery and CLI
tests/test_word_*.py               Word binding, submission, attached comments, revision recovery and recipient evidence
tests/test_pptx_reader.py          PPTX package reading, element model, capability matrix and untrusted input
tests/test_pptx_build.py           built-in PPTX builder: deck spec validation, editable package, theme/layouts/charts/notes, determinism
tests/test_pptx_check.py           PPTX file-level checks and synthetic counterexamples (missing targets, chart structure, stale evidence)
tests/test_pptx_render.py          render helper probing with fake tools: unavailable diagnosis and manifest binding
tests/test_report_check_deliverables.py  extra-deliverable verdicts: hash binding, page coverage, cross-format consistency, PowerPoint disclosure
tests/test_pptx_report.py          PPTX titles, image sources, rebuild warnings, font evidence and format routing
tests/test_pptx_powerpoint.py      PowerPoint export protocol, failure cleanup, source switching, discovery hint and rebuild reuse (fake osascript)
tests/test_build_commit.py         build commit protection: restore pages, manifest and export cache on failure or Ctrl+C before the commit point, notes untouched
tests/test_pptx_annotations.py     PPTX slide locations: storage contract, page/element/text/point/region fields
tests/test_pptx_remap.py           PPTX rebuild remapping, annotation exchange and speaker-notes handling
tests/test_pptx_edit.py            PPTX text and notes write-back, byte preservation, preflight gates and CLI
tests/test_pptx_ops.py             PPTX whitelisted geometry/style write-back, refusal matrix and warnings
tests/test_prune.py                stale-ledger pruning, metadata ownership guards, CLI and overview interfaces
tests/e2e_waits.py                  browser condition waits: bounded polling, events and scenario timeout diagnostics
tests/e2e_scenarios.py              browser scenario registry and selection scheduling (no browser dependency)
tests/e2e_servers.py                server start/stop for end-to-end tests and cleanup after interruption
tools/
├── setup-dev.sh                   enables the repository's git hooks and configures blame.ignoreRevsFile
├── collect_verify_history.py      reads existing verification artifacts and merge events from GitHub without running tests
├── grade_iteration.py             reports skill runs and assertion outcomes separately in grading.json
├── verify_pptx_powerpoint.py      manual macOS PowerPoint acceptance with synthetic input; skips on non-macOS (see docs/verify/real-machine-acceptance.md)
├── text-web/                      Web trial parser and locked dependencies for development and CI
├── release.py                     tag a version, backfill Releases and close the milestone after CI passes
└── git-hooks/                     refuse commits on main, pushes to main and deleting main
.github/                           CI, issue templates and the pull request template
.github/workflows/text-trial.yml   separate text trial and sanitized artifact
docs/                              architecture decision records (ADRs), agent conventions, README images
docs/verify/                       verification record field contract, the unified entry's onboarding guide and the browser scenario registry
docs/verify/quality-matrix.md      acceptance scenarios, check IDs, entry points and outstanding checks
docs/verify/text-baseline.json     initial read-only inventory of findings
LICENSE, NOTICE                    Apache-2.0 license and attribution notice
SECURITY.md                        how to report vulnerabilities, and the security scope
GLOSSARY.md                        glossary
```

## Development

After cloning, run `tools/setup-dev.sh` to enable the Git hooks and add `.git-blame-ignore-revs` to the repository's blame configuration. Running it again preserves other ignore files. On Windows without Bash, run these commands from the repository root in PowerShell.

```powershell
git config core.hooksPath tools/git-hooks
git config --local --replace-all blame.ignoreRevsFile .git-blame-ignore-revs '^[.]git-blame-ignore-revs$'
```

Linked worktrees share this configuration. If an older checkout lacks the ignore file, run `git blame --no-ignore-revs-file -- verify.py` there to read the full attribution. The same option works for a specific revision and line, for example `git blame --no-ignore-revs-file -L 622,622 41ec733e -- verify.py`.

During implementation, run related quick unit tests (target first feedback within 60 seconds), lint and formatting checks. Open the PR and hand off. Once the user initiates PR review, reviewers complete the full review and applicable local gate on the latest revision. See the [quality gate index](docs/verify/quality-matrix.md).

`protect-main` requires two successful GitHub Actions checks, `单元测试与服务安全自检（Python 3.12）` and `Lint 静态检查` (artifact `verify-lint`). Before merging, [check the effective rules](docs/verify/github-checks.md) against the PR source and CI checkout. The text trial reports separately. Windows and Python 3.9 CI are paused, while Ruff targets `py39`. Windows browser tests in the `browser` group (`tests/e2e_browser.py`, defaulting to `chrome` and supporting `AE_E2E_BROWSER_CHANNEL=msedge` for Edge) and live Windows 11 desktop Agent verification run on an actual Windows 11 desktop.

Lint and formatting use Ruff `0.17.5`, pinned in `pyproject.toml`. First run `python3 verify.py plan --group lint --phase development`. If the execution list contains only `lint`, run `python3 verify.py run --group lint --phase development` to record the full-repository read-only checks. If the efficiency guard adds product tests, hand the expanded run off to PR review.

The command recorded in the plan and results is `python3 verify.py _lint-runner`. It runs both `ruff check .` and `ruff format --check .` and returns `1` if either fails. Use `python3 verify.py report --run <ID>` to check whether each step started, its exit code and its duration. If uv cannot access its cache, setup can retry once with a temporary cache. Blocked steps remain unverified. Follow the [safe fix workflow](docs/verify/text-policy.md) only for changes you own exclusively and can show are equivalent. Leave mixed edits untouched. Review the diff and rerun checks. Record `git diff --check` separately as a whitespace check. Runtime scripts use only the Python standard library. Type checking is currently unconfigured. For quick-check scope, documentation-only changes, deferred slow checks and evidence requirements, see [AGENTS.md](AGENTS.md#开发与-pr-review) and the [verification onboarding guide](docs/verify/onboarding.md).

For the independent trial, prepare the [Web](docs/verify/text-web.md) and [configuration](docs/verify/text-config.md) tools. Install Web dependencies with `npm ci --ignore-scripts --no-audit --no-fund --prefix tools/text-web`. Run the trial separately only if `python3 verify.py plan --group text-trial --phase development` lists that group alone. Inspect [coverage and findings in text-trial.json](docs/verify/text-trial.md). AE users can skip trial tooling.

```bash
python3 verify.py plan                                            # unified verification entry: explains the groups and commands
python3 verify.py plan --phase development                        # read-only advice; defer full fallback requirements to PR review
python3 verify.py run unit-related tests/test_i18n.py --phase development --timeout 60 # quick unit example; choose related cases / classes
python3 verify.py plan --group lint --phase development           # inspect the execution list before running lint
python3 verify.py run --group lint --phase development            # run here only if the plan lists lint alone
python3 verify.py _lint-runner                                    # reproducible command: runs both ruff check . and ruff format --check .
git diff --check                                                 # whitespace check only (separate from Ruff lint / format)
python3 verify.py run --group all --phase pr --pr <number>         # full validation after the user invokes PR review
AE_VERIFY_SERIAL=1 python3 verify.py run --group all --phase pr    # serial fallback during PR review; retain the complete scope
python3 verify.py run --group all --phase pr --no-reuse            # independent full recheck during PR review
python3 verify.py report --latest                                 # read the latest record only, start nothing
python3 verify.py report --efficiency                             # read the efficiency report from existing records
python3 verify.py report --efficiency --rebuild                   # rebuild derived reports and reviews without tests
python3 -m unittest discover tests                               # direct PR review diagnostic: full units (standard library only)
uv run --no-project --with playwright python tests/e2e_browser.py   # direct PR review diagnostic: browser suite (uses local Google Chrome)
python3 skill/annotation-everything/scripts/serve.py check          # direct PR review diagnostic: server security self-check
python3 ae.py install                                               # sync to ~/.claude/skills/
uv run --no-project --with playwright python tests/e2e_browser.py --list            # browser scenario registry (IDs, behavior, fixtures, isolation)
uv run --no-project --with playwright python tests/e2e_browser.py --only skill-i18n # run only the selected scenarios (comma-separated, deduplicated; legacy flags like --delivery-only remain as aliases)
```

Records retain the commit, baseline, full input fingerprint, environment and per-case times. Reports preserve the original result and show whether the evidence is still valid. The local PR gate (`run --group all --phase pr`) may record product tests as `not_applicable` only when all effective changes stay within the two READMEs and `docs/assets/`, the baseline and built-in policy are trusted, and no fallback or guard expands the run. Other PRs run the full gate. CI and lint remain required. Empty or fully skipped test runs return 1.

Full unit runs, full browser runs and sensitive modules share a resource lock across worktrees and independent checkouts on the same host. Wait and hold times are separate. A timeout leaves the check incomplete. Pure logic tests can proceed independently. Verify each server self-check result against its summary and exit code. See the [host isolation protocol](docs/verify/isolation.md).

A verification group uses at most 3 isolated processes. Sensitive unit modules, runner tests and unclassified new modules remain in the original verification process; only explicitly approved independent modules run in parallel. Each full-browser scenario has its own browser, synthetic HOME, ledger and skill directories. The group retains its existing resource lock, so sensitive verification in other workspaces still queues. `AE_VERIFY_SERIAL=1` restores serial execution. The execution mode is recorded in the environment, and later successes never erase failed or incomplete results. See [docs/verify/parallel-execution.md](docs/verify/parallel-execution.md) for boundaries and fallback.

Staged selection and shadow comparison are on by default: `run` records what the versioned mapping in `verify_selection.py` suggests for the current changes, except for PRs that qualify for the built-in documentation allowlist exemption, the groups you actually run stay the requested groups; when the run finishes, the suggestion is compared side by side with the actual result, and any failure the full check found outside the suggested scope is kept as a candidate omission with an attribution. Unknown paths, bad baselines, broken rules, test-manifest gaps and changes to the strategy itself all recommend the full check with an explanation. The CLI's `issue` label covers requirements work without automatic tests; issue implementation records quick unit checks under `development` and defers full fallback requirements to PR review. When an efficiency guard would expand actual execution, the quick stage reads the plan only and never bypasses the guard. See [docs/verify/selection-strategy.md](docs/verify/selection-strategy.md) for the strategy, fallback kinds and comparison samples.

The `issue`, `development`, `review` and `manual` phases can reference valid evidence from the same session within 24 hours. The baseline, input fingerprint, environment and policy versions must match, and the earlier run must cover the requested scope. Only product tests can disregard differences confined to the built-in documentation allowlist. Lint always requires an exact fingerprint. The verifier stores only a hash of the first available session ID from `AE_VERIFY_SESSION`, `CODEX_THREAD_ID` or `CLAUDE_SESSION_ID`. See [terminal setup](docs/verify/onboarding.md).

Reuse is disabled for unknown sessions, host-dependent groups, named class or case rechecks and `pr` or `ci` gates. Reports identify each reference, scope and reason without counting results twice. If the original record is damaged, expired or invalid, the evidence and shadow conclusions also become invalid. Use `--no-reuse` to force execution.

Continuous efficiency reports update timings, repeated executions, evidence references and failure candidates after each run. Read history with `python3 verify.py report --efficiency`; add `--rebuild` to rebuild derived reports without starting product tests. Comparison rules, periodic reviews, CI gaps and policy maintenance are described in [docs/verify/efficiency.md](docs/verify/efficiency.md). See the [final acceptance record](docs/verify/final-acceptance.md) for coverage comparisons, performance samples and raw synthetic evidence.

The browser end-to-end tests are organized around a scenario registry: no arguments runs every registered scenario; `--list` prints the registry; `--only scenario1,scenario2` deduplicates and runs only the targets plus their declared fixtures, while unknown, empty or conflicting selections fail before the browser starts. See [docs/verify/browser-scenarios.md](docs/verify/browser-scenarios.md) for the registry, legacy flag aliases and how to register new scenarios.

Browser waits observe DOM state, files, network events or server revisions according to the behavior under test. Timeouts record the scenario, condition and last observed state. See [docs/verify/browser-waits.md](docs/verify/browser-waits.md) for retained fixed observation windows, behavior comparisons and performance evidence.

- Tests put the review ledger in a temporary directory (the `AE_HOME` environment variable). When trying things by hand or running skill evaluations, run `export AE_HOME=$(mktemp -d)` first, so throwaway reviews are not registered in your real ledger and do not take ports that belong to real reviews.
- Set `AE_DELIVERY_ARTIFACTS` to a directory under `skill/annotation-everything-workspace/` to keep synthetic sources, command outputs, batch state, offline exports, and screenshots. See the [delivery evidence](docs/locale-delivery.en.md) for the command and evaluation boundaries.
- `main` is updated only by squash-merging pull requests: branch from an issue, put `Closes #<number>` in the pull request body, and merge once full review, validation and CI pass; the issue closes automatically on merge. See "分支、issue 与 PR" (branches, issues and pull requests) in [AGENTS.md](AGENTS.md) for the full workflow.
- The repository holds synthetic samples only. Real material, annotations and review directories never go into the repository or the skill directory.
- [GLOSSARY.md](GLOSSARY.md) defines the terms, [docs/adr/](docs/adr/) holds the architecture decision records, and [AGENTS.md](AGENTS.md) describes the collaboration conventions. All three are in Chinese.

## License

This project is licensed under the [Apache License 2.0](LICENSE) (`Apache-2.0`). When you redistribute or adapt it, keep the license, the copyright notices and the attribution in [NOTICE](NOTICE).
