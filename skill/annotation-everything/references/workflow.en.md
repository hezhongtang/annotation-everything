# English workflow

Read [Shared safety and protocol](protocol.md) before acting. `$S` is the `scripts/` directory in the loaded skill copy. `$R` is the chosen review directory. Use absolute paths when invoking commands from another directory.

**Activation without a task**. If the user only activates the skill (for example, by entering `/annotation-everything`) and this turn contains no material, task, or handoff event, follow [Start the overview home](#start-the-overview-home) to open the standalone overview home.

Pick the entry point by request: **generate a new report from raw material** (the user supplies material and a request; no report exists yet) — read [Report generation: default paradigm](generation.en.md) first, complete the nine-dimension request alignment and Q&A before drafting, then continue from section 2 below once the draft and its verification are done; **review an existing report** starts at section 1; **apply annotations** starts at section 3; for an **explicitly requested full verification** run `report_check.py` on the complete artifact set (see step 5 of the generation guide), and never treat annotation-processing status as the report's quality verdict. The generation entry uses the built-in paradigm by default; when the user names an external generation skill, see "Generation method: built-in paradigm and external generation skills" in the generation guide for the selection, pre-draft alignment parity, and integration rules.

## 1. Find the review and select a language

```bash
python3 "$S/serve.py" list --locale en
python3 "$S/serve.py" list --under /path/to/project --locale en
```

If the user asks to apply annotations without naming a review, run `serve.py list` and match the review name and directory before editing. Each review has its own `reviewId` and dedicated port. Most `serve.py` and `notes.py` commands accept a unique ID prefix of at least four characters instead of a directory; `build_viewer.py` needs a directory. A missing or mismatched ledger entry keeps its port until the user confirms it can be forgotten. Use `serve.py prune --stale [--list] [--under DIR | --all]` for bulk cleanup. The default selects only missing directories in temporary areas and preserves missing real paths.

Choose `--locale en`, `zh-CN`, or `auto` explicitly when requested. The page's saved browser preference overrides the review default. `auto` matches browser languages in preference order and falls back to English. A new review with no locale option stays Chinese; rebuilding retains its saved setting. The display language does not choose the material language.

CLI commands accept `--locale` and `AE_LOCALE`. An explicit option wins, then the environment, then the review setting for review-specific commands. Unconfigured calls remain Chinese. Only `auto` follows the system language. The repository's `ae.py` has no review default. Use `notes.py export --lang en` to select the export wrapper language. Commands and raw JSON values stay unchanged. Inspect `--help` for the command's arguments.

### Windows PowerShell and local-disk boundary (Phase 1)

- **PowerShell quoting and encoding**: On Windows PowerShell, invoke scripts with `python` and wrap paths containing spaces or non-ASCII characters in double quotes (for example, `python "$S\build_viewer.py" --report "D:\Materials\report.html" --out "C:\Work\my-review"`). Set `$env:PYTHONUTF8 = "1"` (and `chcp 65001` if needed) if console text is garbled. Cross-drive builds (such as source material on `D:\` and review directory on `C:\`) work and rebuild cleanly.
- **Sync and shared drive boundary**: Phase 1 supports active reviews only on **local fixed disks**. Do not run active reviews directly inside OneDrive, SharePoint, iCloud, Dropbox, mapped network drives, or `\\server\share` UNC paths (the tool does not promise automatic detection of every third-party sync service). Copy the material to a local working folder first (for example, `Copy-Item "C:\Users\<user>\OneDrive\Deck\*" -Destination "D:\work\deck\" -Recurse`), run `build_viewer.py` there, and copy finalized files back manually.
- **Manual upgrades in Phase 1**: `update.py auto` does not perform automatic in-place replacement on Windows and never blocks review (`update.py check` checks whether a newer release tag exists). To upgrade manually, stop running review services, waiters, and overview home first, update the source repository, and run `python ae.py upgrade` (add `--target <dir>` for a custom skills directory, `--force` only to overwrite local edits in the copy, or `python ae.py install` for an initial install). Review directories, annotations, history, ledger, and receiver bindings are preserved.

### Use the review overview in the browser

To enter from a specific review, start its service with `python3 "$S/serve.py" <review-id>` and choose "Review overview" on its review page or open `/#overview` at its address. Follow [Start the overview home](#start-the-overview-home) to open the standalone overview directly.

- The default scope is "This workspace"; choose "All on this machine" to see other reviews in the same ledger. The workspace is the current review's git repository root, or the review directory's parent when it is outside a git repository. Paths are relative to the workspace; paths in other workspaces start with `~` or show only the review name.
- Reviews are grouped as Running, Stopped, Archived and Invalid, with the latest activity first within each group. Select a review to see its summary, purpose, audience, core questions and pending receipt/review counts. A missing summary shows "(No summary)" with the cover title. Material text retains its original language.
- Choose "Open" for a running review or "Start and open" for a stopped review. Both open the target review page in a new tab. Starting uses the target's owned port; if the port is occupied or startup fails, follow the error guidance before retrying. The start result and details show the target's receiver and binding state: with no receiver configured it warns immediately and offers a copyable `notes.py wait <short-id>` (run it from the bound session). When starting from the overview home (`serve.py overview`), the `--on-handoff` hook on the overview's command line is inherited by the newly started service; conflict and recovery rules are in [the matching mechanisms per agent](agent-mechanisms.en.md). Check the rest of the receiver setup under section 4. "Back to current review" returns to the page hosting the overview.
- Choose "Stop review" in a running review's details. Enable "Show archived" to stop an archived review that is still running. The overview displays "Stopping…", "Stopped" or "Stop incomplete". Stopping retains materials, annotations, submission and batch state, analysis history, receiver binding and the owned port. If you stop the review hosting the overview, reopen the overview from a running review to refresh it.
- The overview asks registered target pages to save queued changes. If saves remain unconfirmed, open the target at the same address in the original browser, recover any queued or failed changes, and choose "Retry stop". When the original browser storage is gone and none of those storages reconnected in this run, a second confirmation can accept the count already shown and continue stopping. A reconnected page or a changed count accepts nothing. If the service lacks stop support, update the skill and service. If the target page lacks save confirmation, rebuild and reload it before retrying.
- To stop all running reviews in a scope, select "This workspace" or "All on this machine", then choose the corresponding "Stop all running reviews" button. Check the scope and count in the confirmation, including archived reviews that are still running. Confirmation fixes the target list. Check the new count and start another batch for reviews started later.
- The batch result shows each target's progress and any reason it could not stop. Changing scope or interface language keeps the original scope visible. The same tab retains the latest batch when reloaded. Check the status of any interrupted request before retrying. Choose "Retry failures only" after resolving the reported issues. If the review hosting the overview has stopped, run the start command shown in the result and refresh the same tab. The confirmed result for that host stays in the batch.
- Archiving means the review is no longer being advanced and hides it by default. Annotations, submissions and the owned port remain, and the service keeps running. Choose "Expand" or "Show archived" to reveal archived reviews, then select one and choose "Unarchive". An archived current review shows a banner in both views and still accepts annotations and submissions. **Archiving does not cancel work on submitted annotations**; continue according to the batch requirements.
- Invalid entries cannot be opened. Their details provide `serve.py forget <short-id>`. The overview home also prunes invalid entries in bulk after a count confirmation. Confirmation fixes the targets, and the list refreshes after completion. The default selects only missing directories in temporary areas. Metadata deletion is a separate action. Before deletion, copy the full path or open the directory to back it up. The action removes only archive, binding, delivery, waiting and stop-state files. It preserves metadata owned by another valid review and never deletes annotations, materials or review directories. `serve.py list` and `list --json` still include all reviews and mark archived entries.

### Overview home: open the overview without a review

#### Start the overview home

1. After following the `update.py auto` instructions in `SKILL.md`, run the help probe in the current skill copy. Run it as shown for a bare activation. The conversation language selects the workflow and update messages. Pass `--locale` to the probe and launch only when the user explicitly chooses the browser page language, for example “Show the overview page in English”. Keep the CLI display setting in all other cases.

   ```bash
   overview_help=$(python3 "$S/serve.py" --help) || exit $?
   printf '%s\n' "$overview_help" | grep -qw overview || {
     echo 'The help for this skill copy does not list the overview subcommand. Follow the upgrade instructions to update or reinstall, then retry.' >&2
     exit 1
   }
   ```

   If the help command fails, report the CLI error and end this launch attempt. If help prints successfully without listing the subcommand, end this attempt and tell the user [how to upgrade the skill copy](#upgrade-the-skill-copy).

2. When the check passes, run the following command in the host's background execution mechanism. Confirm the home address in the startup output.

   ```bash
   python3 "$S/serve.py" overview
   ```

   Add `--under /path/to/project` if the user has specified a directory scope.

#### Upgrade the skill copy

- If a stable release includes `overview` and the current copy has the updater, run `python3 "$S/update.py" now`.
- If no stable release includes `overview` yet, you can wait for one that does. [Stable releases](https://github.com/hezhongtang/annotation-everything/releases)
- If the current copy lacks the updater or you need the home before a stable release is available, run `python3 ae.py install` from a checkout that includes the standalone overview home. For a custom location, reuse the original `--target`. [Installation and maintenance](https://github.com/hezhongtang/annotation-everything/blob/main/README.md#installation-and-maintenance)
- After updating or reinstalling, reload the `SKILL.md` in use and check `serve.py --help` in the same copy again. To open the home with a bare activation, install a copy that includes this routing rule.

#### Overview home behavior

- Entry and host: one command opens the standalone overview home — **no review has to be running**. The old path, entering the overview from any running review page, stays as is. The home serves only the overview view under the same local security gates (loopback binding, Host and same-origin write checks); review-only APIs (annotations, analysis, handoff, stop lifecycle) are explicitly refused there with stable reason codes.
- Reserved address: the home's reserved port is recorded in the review ledger directory and shares the ledger write lock with review-owned ports. After quitting, a restart returns the same reserved address you can bookmark. The home avoids reviews' owned ports, and new review services avoid the home's reserved port when assigning, claiming or falling back — also after the home quits.
- Single instance and reuse: one home per ledger. The same start configuration (normalized `--under`, an explicit `--port`, `--locale`, hook arguments and the hook working directory) reuses the running instance and its address; a different configuration exits non-zero and asks you to quit the current home first. `--no-open` only affects whether this call opens the browser.
- Temporary fallback: when the reserved port is taken, or an older registered port conflicts, this run falls back temporarily with a warning; the reserved-port record stays, and `--port N` affects only this run's address.
- `--under` scope: the same directory-containment rule as `serve.py list --under`. Listing, starting, archiving and unarchiving, individual or batch stopping, pruning and directory opening are all validated server-side against the same effective scope; the workspace scope (`scope=workspace`) is unavailable on the home (HTTP 400) — pass `--under` to limit the directory.
- Exit and maintenance: the home has no stop lifecycle. Press `Ctrl+C` in the terminal that started it. Quitting clears run state and keeps the reserved-port record; the page, log and status files live in the ledger directory. While the home runs it holds the copy's update lock, so `update.py` reports a running service and defers; quit the home before updating. `ae.py uninstall` recognizes a running home and refuses; `--stop-servers` verifies the process identity and stops it first (the same path as review servers). Review directories are never touched.
- Receiver rules for delegated starts from the home (hook inheritance, binding conflicts, backlog claiming) are in [the matching mechanisms per agent](agent-mechanisms.en.md).

When generating a new report, write a one- or two-sentence `summary` in its verification record so the overview can identify it. This optional field requires no backfill for older records. See [step 4, "Write the verification record," in the generation guide](generation.en.md).

## 2. Generate or rebuild the page

```bash
python3 "$S/build_viewer.py" --report /path/to/report.html --script /path/to/script.md --out "$R" --name "Q3 review" --locale en
python3 "$S/build_viewer.py" --rebuild "$R"
```

Name the directory after the material, such as `q3-review/`. The report uses one `<section class="page" data-page="N" data-key="stable-key">` per page. Speaker notes use `### Page N｜Title` and `**Duration**`, `**Talking points**`, `**Transition**`, `**Likely questions**`. Chinese headers and mixed-language notes also work. See the [format reference](formats.en.md) before adapting unfamiliar material.

`--script` is optional. Page mismatches stop generation. Use `--lenient` only after confirming missing note pages are intentional. Malformed headers and duplicate page numbers remain errors. Read warnings about fields, duration, unstable keys, and skipped resources before delivery. Local assets are embedded only within the allowed asset root. Use `--sections "Opening:1-4,Main line:5-6"` if inferred navigation is wrong. `--title` overrides the title.

For a multi-topic review that needs navigation, add `--require-sections` on a build or rebuild to require at least one valid section. Optionally specify `--expect-section-count 2` or list every name in navigation order with `--expect-section Opening --expect-section "Main line"`. Either option enables checking, and they can be combined. You choose the grouping. The builder checks your requirements without inferring categories from topics or page count. On failure, correct the navigation links or provide `--sections` before delivery.

A successful build saves the checks in `review.json` under `build.sectionCheck` for subsequent rebuilds. Without requirements, zero sections are valid. `--no-sections` hides navigation and clears saved checks. It cannot be combined with a request to require sections.

**Check manual `--sections` ranges after adding, removing, or reordering pages.** Ranges use page numbers. When reusing saved ranges, the builder reports changes in page count and lists pages newly outside all sections. With unique, stable keys, it also identifies changes to each section’s first or last page and pages that switched sections. You can leave pages such as the cover outside all sections.

By default the builder warns and uses the saved ranges. With current or saved section checks, these changes cause a nonzero exit and leave `index.html` and `review.json` intact. Check the displayed `--sections` value, edit it if needed, and pass it again, for example `python3 "$S/build_viewer.py" --rebuild "$R" --sections "Opening:1-2,Body:3-5"`. Explicit ranges must still satisfy the declared checks.

For PPTX inputs, run `check_pptx_fonts.py input.pptx --locale en` before conversion and add `--pdf converted.pdf` afterwards. Exit codes are 0 for no detected difference, 1 for discrepancies or unknowns, and 2 for input or tool errors. Verify wrapping, spacing, and overlap on every converted page; matching font names do not prove correct glyph rendering.

`--report` also accepts a Word document (`.docx`) directly: the review page is generated with the pagination, page size, and orientation Word saved — no HTML conversion step. The generator prints the **pagination confidence** (verified / unverified / estimated) and records it in the page banner; estimated page numbers are not Word page numbers, and the page suggests saving the document once in Word or WPS and rebuilding. Structure and write-back limits, including the support matrix, are in the [format reference](formats.en.md) under "Word documents (DOCX)." **Read the pagination and limits warnings before delivery.**

`--report deck.pptx` shows one page per slide in the original order, size and orientation. Page names prefer slide titles. The default 150 DPI images come from local LibreOffice and Poppler. Line breaks and character spacing may differ from PowerPoint. Speaker notes appear on the script side unless you supply `--script`. An external script replaces the speaker notes and leaves page titles unchanged.

For PowerPoint or WPS layout, ask the reviewer to export a PDF in the same order with one slide per page. Run `python3 "$S/build_viewer.py" --report deck.pptx --pptx-pdf slides.pdf --out deck-review --locale en`. Poppler supplies the images and, when available, character positions. Elements, source text, notes and write-back still use the PPTX. Private reviews copy external materials into the vault first.

Reviewers can drag across text within one paragraph on the slide to quote it, including in full screen. If the position is uncertain, AE exits full screen and opens **Element text**. Check table comments by row and column. Table cells and other read-only elements support quotations. Make any changes to them in PowerPoint or WPS.

`--rebuild deck-review` reuses the recorded PDF. If the banner warns that images may be out of date, export again and run `python3 "$S/build_viewer.py" --rebuild deck-review --pptx-pdf updated.pdf`. For a private review, supply the new external file explicitly. **Check the banner and font evidence, then compare the images, order and text page by page.** Group interiors, charts, SmartArt and media can be selected and annotated as read-only elements. See the [format reference](formats.en.md) under PPTX for write-back limits.

When Microsoft PowerPoint is installed and a new PPT review is built without choosing an image source, the command prints a hint about `--pptx-renderer powerpoint`. **Tell the user first that the build opens PowerPoint to export the images, and add the option only after they agree.** Otherwise keep the default images or use `--pptx-pdf`. After agreement run `python3 "$S/build_viewer.py" --report deck.pptx --pptx-renderer powerpoint --out deck-review --locale en`. It needs macOS, Microsoft PowerPoint, Poppler and automation permission over PowerPoint for the app running the command (macOS asks for it on first use); save and close the deck in PowerPoint first.

`--rebuild deck-review` keeps the chosen image source: a changed PPTX is exported again, an unchanged one reuses the previous export without starting PowerPoint, and the CLI says which happened. Add `--pptx-renderer libreoffice` to return to the default images or `--pptx-pdf slides.pdf` to use an external PDF; the two options are mutually exclusive. Private reviews do not support PowerPoint images. Failures and interrupts are covered in section 8, Troubleshooting.

Rebuilding retains identity and annotations and remaps pages by stable keys. A copied review gets a new identity. An annotation whose page disappeared is marked orphaned; confirm its destination. Only the report and notes source files enter batch snapshots; upstream renderer changes need their own source-control review.

### Private reviews in the vault

- Any review directory inside the vault mount (`AE_HOME/mount.noindex/`) is handled as a **private review** and registered only in the **vault ledger** inside the volume. The ordinary review ledger stores only the vault's reserved port range (`vault.portRange`) and never records private review IDs, names, paths, or counts. Private reviews receive dedicated ports only from that reserved range; when the range is exhausted, startup fails with a prompt to move out or remove an unneeded private review.
- When creating a private review from original materials outside the vault, `build_viewer.py` first copies the originals and used local assets into the vault's `materials/` area and prompts that the external originals can be deleted after verifying the copy. If original materials cannot be found inside the vault, registration as a private review is refused.
- **Edit in-vault originals only**: always edit the in-vault source paths reported by `notes.py show`; never edit copies outside the vault.
- **Never ask for, record, or enter the password, and never unlock the vault yourself**: unlocking (`ae.py vault unlock`) is performed only by the reviewer in an interactive terminal. While the vault is locked, `notes.py` (`claim`, `wait`, `show`) returns exit code 2 with `vault-locked` (“The vault is locked. Ask the reviewer to unlock it.”) for private review paths, and unknown review IDs append “If the review is in the vault, ask the reviewer to unlock it first.” Stop immediately and wait for the reviewer to unlock the vault before retrying. Once unlocked, lookup by review ID searches both ledgers and behaves the same as ordinary reviews.
- Locking (`ae.py vault lock`) runs the review-stop lifecycle for every running private review inside the vault and detaches only after all reach “stopped”. If any private review is not fully stopped (for example, an active claimed batch remains) or the vault is still in use, locking reports “Could not lock the vault” with per-review reasons and keeps the vault unlocked.
- Moving in and out keeps the review ID, receiver binding, annotations, batches, and analysis records, and assigns a new dedicated port:
  - Either move requires a “stopped” review with no claimed batch left open. Finish with `done` first, then let the reviewer stop the review.
  - **Move in**: when the reviewer asks for it, run `ae.py vault move-in <review ID>`. Then relay the outside originals and any files it reports as not deleted, plus its reminder to clear site data for the old address. The reviewer decides whether to delete those files. A video review linked to a source project cannot be moved in.
  - **Move out**: this turns materials and annotations back into plain text, so only the reviewer runs `ae.py vault move-out <review ID> --to <directory>` in an interactive terminal and answers both confirmations, or completes it on the overview home. Give them the command, then stop and wait.
  - Every old path is invalid after a move. Run `notes.py show <review ID>` again and edit the paths it reports. A failed move restores the previous state; resolve the reported cause, then retry.

### Review a video cut

1. For an MP4, run `python3 "$S/build_viewer.py" --report cut.mp4 --out cut-review --locale en`. Start the service and open its local URL. The review keeps its own V1. Pause on a frame and mark the picture, or set the start and end of a range for a sound or timing note.
2. With a local project, run `python3 "$S/video_engines.py" inspect PROJECT`. Choose the Remotion composition ID or HyperFrames HTML entry. Run `python3 "$S/build_viewer.py" --report PROJECT --video-composition ENTRY --out cut-review --locale en`. The builder checks existing cuts and can render V1 with the project's installed engine. If it asks for a reuse decision, inspect the candidate and use `--reuse-movie PATH` or request a new render with `--no-reuse`.
3. In an MP4-first review, use **Link source project** to enter the engine, local project root and composition. Review any differences and confirm the intended entry. Bind one receiving session by following the [receiver guide](receiver-binding.en.md). In the handoff dialog, keep the annotations to send checked and add the batch message. The page reuses the original `submitId` when retrying and shows the original batch and its current stage.
4. In that session, claim the batch with `notes.py claim` or `notes.py wait`. Read the selected IDs, original media, locations, prior review history and project entry. Edit the project and render a new MP4. Run `python3 "$S/notes.py" video-receipt REVIEW --seq N --review-id ID --receipt-id KEY --movie NEW.mp4 --receipt receipt.json`. Retry a receipt with its original `receiptId`. Without `--seq`, a known ID selects its original batch and a new delivery selects the only claimed batch. If the records are ambiguous, check the batch history and specify `--seq`. For partial deliveries use `--no-finish` and set `--receipt-id` or a top-level JSON `receiptId` before sending. Reuse that ID after a lost response. Use a fresh ID for the next part and omit `--no-finish` on the final delivery. For a failed render use `--render-error REASON`. Use the [per-annotation video receipt example](formats.en.md#per-annotation-video-receipt-example) to fill in the JSON. Add any omitted IDs the CLI lists. For IDs reported as missing evidence, check the change descriptions and new-cut positions.
5. The reviewer opens each original annotation to compare the marked frames or independently play both clips. A deleted shot has a cut point with context. Correct an uncertain location when the annotation has its own processing record or evidence in a newer cut. Select and submit a fresh annotation first. A question shows Needs reply until you save an answer. Its card and count then show Replied, and the resubmission dialog shows the saved reply. Approve or return a ready change, or answer a question on the original annotation. You can also select changes you have checked and approve them together. Approval is irreversible. The page explains each skipped annotation. If its evidence has changed, reopen it and compare the new revision. To request rework, explicitly submit the selected items again. The annotation retains the original location, receipts and decisions across versions.
6. If a new receipt replaces the evidence while you are comparing an annotation, review the updated picture, location and change summary. Choose **I have reviewed the updated evidence** before approving the change, individually or in a batch. Each replacement needs its own confirmation. Playback and text you have entered are preserved when the same receipt is replayed or another annotation changes.
7. If a new cut fails to decode, the original receiver can submit a repaired cut to the same batch with a new `--receipt-id`. If that session has left, open **Processing history**, choose **End repair** on the failed batch, and confirm. Change the receiver if needed, then select the failed annotations and submit them for revision. The original batch keeps the failed cut and its approval history.

## 3. Skills and standing requirements

Generation discovers local skills and plugin caches. `--skills-from /path` adds a source; `--no-scan-skills` disables scanning. Rebuilds retain these choices and manual edits. Plugin candidates use `plugin:skill` names; a cached plugin may not be enabled. Search uses original skill names and descriptions without translating them. Large catalogs require current tools throughout.

```bash
python3 "$S/notes.py" skills "$R" --set "writer=Editorial checks" "layout=Layout checks" --locale en
python3 "$S/notes.py" skills "$R" --always "writer=script" "layout=style" --locale en
```

Scopes accept `all`, `report`, `script`, `style` or their Chinese equivalents. The CLI maps aliases to the same stored values. `--always-add`, `--always-remove NAME`, and `--always-clear` maintain the list. In the page, search by name or description, use arrows and Enter to select, or enter an unlisted name. Separate names with commas. The standing dialog uses Enter for the next row and Ctrl/Cmd+Enter to save. Applicable standing and per-annotation skills must both be invoked under the shared protocol. Read [Agent mechanisms](agent-mechanisms.en.md) before selecting the host-specific invocation method. Report each applicable skill’s scope, invocation and result. A catalog match alone proves only discovery. If a skill is unavailable, explain the gap and how to retry. Keep dependent required checks pending and continue independent edits.

## 4. Start the service and wait

First bind the current receiving session using [Receiver binding and transfer](receiver-binding.en.md), then inspect the current shell, cross-turn/sandbox process survival, background completion notifications, and event capabilities in [Agent mechanisms](agent-mechanisms.en.md). Windows Phase 1 does not provide or verify Codex desktop private IPC (`DesktopIPC` returns `desktop-ipc-unavailable`); use `--adapter wait` and choose background wait, bounded polling, or `--on-handoff` according to actual host capabilities. Only use event mode without a claiming waiter on platforms where event IPC is verified (such as macOS Codex desktop). Check service connection, delivery acceptance, chat receipt, and batch completion separately on the page.

```bash
# POSIX (bash / zsh); in Windows PowerShell use python instead of python3 and quote paths
python3 "$S/serve.py" "$R" --locale en
python3 "$S/notes.py" ensure-wait "$R" --harness "<HARNESS>" --session CURRENT_SESSION_ID --locale en
```

These are long-running commands. **Never assume exit code 0 means a background service or waiter stays alive after a turn or sandbox ends**: if the host reclaims child processes, ask the user to run `serve.py` in a persistent terminal and explain how to keep it running or restart it; if the host lacks background completion notifications or event delivery, explicitly tell the user to keep the session open or return to chat after submitting so the agent can run `notes.py claim` or `ensure-wait --timeout 30` (never promise automatic wake-up of an arbitrary idle or closed chat). `wait --timeout SECONDS` exits 3 when no submission arrives before the timeout. `notes.py claim "$R" --events analysis` accepts a waiting submission, prints JSON, and exits 0; no waiting batch exits 3. One waiter handles one review. Start the selected waiting or continuation mechanism before reporting that the review is ready.

Reuse a matching running service. If the dedicated port is occupied, read the temporary address from the service output; do not casually change port ownership. Stop the whole review with `serve.py stop REVIEW_ID`; query with `--status` and retry the same command for unfinished components. A waiter stopped by this lifecycle exits 4 rather than timing out; do not re-suspend it. Only an explicit service start accepts work again. An optional user-configured `--on-handoff "command arguments"` hook receives JSON on stdin and `AE_EVENT`, `AE_REVIEW_DIR`, `AE_HANDOFF_SEQ`, `AE_URL`. It runs from the service's starting directory without a shell. Its snapshot can be older than the accepted batch, so claim before editing. Repeated pending submissions merge rather than trigger another hook. When the overview home starts the review (`serve.py overview --on-handoff "command arguments"`), the hook comes only from the overview's command line, never from the web page; the newly started service inherits the parsed arguments and runs in the overview's starting directory (relative paths resolve there). A saved receiver binding conflicts with the hook and blocks the start; the binding stays untouched.

**Run `ensure-wait` after every start or continue of the service.** Whether the service starts for the first time, an already running service is resumed, or the user comes back to continue the review, the agent runs the `notes.py ensure-wait` command above in the bound session right away, without waiting for the user to ask; run it as a background task when the host supports completion notifications. With a live waiter it returns at once (exit code 10, or 8 for unknown coverage on upgrade. Verify task ownership and output in the original session); when the waiter is missing, stale or exited, the process becomes the claiming `wait`, leaving stopped reviews, mismatched bindings and in-progress batches alone. The server never starts a waiter; it only reports the listener state and a ready-to-run command on stderr. See [Listener restore](receiver-binding.en.md#listener-restore).

**Confirm the takeover immediately after a claim.** After `wait`, `claim`, or `ensure-wait` exits 0, run `notes.py confirm "$R" --harness "<HARNESS>" --session CURRENT_SESSION_ID` in this session before processing. It does not claim again. A claimed batch without a takeover receipt continues with the same command. After a review claim, run it again before processing. Desktop events run the `wakeup.py ack` command in the message and do not run `confirm`. Exit codes, stop, and rebind rules are in [Takeover receipt](receiver-binding.en.md#takeover-receipt).

The page supports ordinary annotations, quotations, exact delete/replace edits, paired edits, point/region marks, re-annotation, style requests, and skill requirements. Reviewers choose finalization or a stop after the initial edit, subagent permission, and the full check. Processing history shows each batch and its results. Chrome and Edge provide the most reliable report text selection; other browsers can still annotate and mark regions.

In service mode, choose “Stop review” in the top bar. Press `Esc` to cancel confirmation. The page sends pending changes first. It then coordinates stopping this review’s waiters and active agent work before closing the local service. Materials, annotations, submissions and processing history, the receiver binding, the owned port and open tabs are kept. The page shows “Stopping review”, “Review stopped”, or “Review not fully stopped”. Other tabs at the same address receive confirmed status updates. Expand “Stop components” for details and choose “Retry stop” after addressing incomplete components. When the original browser storage is gone, none of those storages reconnected in this run, and the count is already shown, accept it from the overview, or run `serve.py stop REVIEW_ID --accept-unconfirmed-saves`. Ordinary acceptance requires an unchanged count and no reconnections or unresolved changes. If the page loses its connection, use `serve.py stop REVIEW_ID --status` to check the persisted state. Run the displayed `serve.py REVIEW_ID` command to explicitly reopen the review.

The bottom bar shows the save status for this browser. “Save now” sends added notes and queued actions. Drafts stay in the editor. Each other browser confirms saving independently.

If browser storage is full, only the original tab holds changes that could not be queued. Keep it open, free up space and choose “Save now” in that tab. If the service rejects a note and the editor cannot restore it, download the failed changes from Annotations.

If stopping fails, reconnect in the original browser and retry. The overview and CLI count storage contexts from previous runs (`unseen`), active within 30 seconds (`active`), silent for longer (`silent`), and those with reported changes or failures awaiting a successful receipt (`changed`). Retry to refresh older records that lack counts.

- For mixed results, clear eligible historical registrations separately in the overview or append `--clear-unseen-saves N` to the stop command using the `clearable` count. The command also works offline. Run a normal stop first to refresh the count. If unsaved changes remain, the result stays `incomplete`.
- Only when all remaining contexts have been silent for over 30 seconds with no pending reports can you accept the risk in the overview or append `--force-silent-saves N` using the `silent` count. A frozen page may still have unsent edits that could be lost permanently. The service rechecks eligibility and records the count and time. Active contexts and those with reported changes or failures still require a successful save.

When the page asks for a service update, send pending changes first and use the current `serve.py stop REVIEW_ID` command. If it returns `upgrade-required`, check that this review’s active work has ended in the original agent session, then press `Ctrl+C` in the terminal that started the old service. Rebuild the page, start the current service and refresh the browser.

The overview and command line use registered review pages to confirm saves for each service address and browser storage context. If a tab reloads or closes, reopen the same address in the original browser and retry. After an incomplete stop, a retry checks registered browser storage again for any changes queued since the last confirmation. Previously confirmed waiters and agent work keep their results. Before upgrading an older review page, send or export its queued changes. After rebuilding, reload each open older tab at its original address to enable save confirmation before stopping from the overview or command line.

After checking the drafts, the reviewer can use **Finalize all (N)** above the annotation list. One confirmation lists the eligible drafts, batches and skipped count. Only drafts in `drafted` or `review` batches are finalized; `claimed` and `reviewing` batches are skipped, including review claims made after confirmation opens. The result uses actual server counts and explains skips. Single-annotation finalization, per-batch finalization and requesting agent review remain available. File mode, disconnection and older services explain how to start, update or restart the service and refresh the page. Agents still stop at the requested stage and must leave this decision to the reviewer.

Without a service, open `index.html` directly. Annotations persist in browser storage, and the reviewer can copy or download them. File mode does not perform a live submission; use the import path in section 7.

## 5. Read the accepted batch and edit sources

For native revisions and comments in desktop Word, follow [Connect a review in Word](word-native.en.md) to select the document, start the review and connect its pane.

**Locations of DOCX annotations**: `show` prints a `DOCX location` line under the annotation (paragraph number, paraId, character offsets in the paragraph, source). A line starting with ⚠ means the location cannot be used as is: when the paragraph text has changed, check the position against the quoted text; when the location was written against another version of the source file, rebuild the review page first; when its version is newer than this tool supports, it cannot be used for write-back. For an annotation marked orphaned after a rebuild, confirm with the user which paragraph it belongs to.

**DOCX write-back**: use `show` to check the accepted batch requirements, original text and paragraph locations, then follow this branch. Supported content and refusal reasons are in [Formats](formats.en.md), under “Word documents (DOCX)”.

```bash
python3 "$S/docx_edit.py" apply "$R" --batch N --dry-run --locale en
python3 "$S/docx_edit.py" apply "$R" --batch N --locale en
# To apply selected quick edits, replace --batch N with --id ID (repeatable).
# For a free-form annotation, check the zero-based paragraph number and original text.
# After a successful preview, remove --dry-run to execute the same replacement.
python3 "$S/docx_edit.py" replace "$R" --paragraph 12 --from "Original text" --to "Revised text" --batch N --dry-run --locale en
```

- Quick edits are checked as a whole: an ambiguous location, overlapping edit or read-only structure prevents the entire selection from being written. Use the per-annotation reasons to adjust the selection. Handle speaker-note edits through the existing workflow; free-form replacements must follow the user's intent.
- The default updates the source DOCX after saving a binary original (0600) in `.snapshots/batch-N/docx-writeback/`. ID-based edits and replacements without a batch use `batch-0`. `--output new.docx` keeps the source and requires a new output path; create a separate review from that output. `--dry-run` writes neither document nor backup.
- Resolve Word owner files, fingerprint mismatches, signatures and editing protection as instructed by the error. Track Changes is refused by default; use `--allow-untracked` only when the user explicitly allows untracked edits, and explain that AE writes untracked changes. Paragraphs containing native revisions still require Word. A table style with hidden-text properties, including conditional styles, makes the entire table read-only.
- After each successful write, rebuild the review page, check the revised text and `notes.py diff`, then record each result with `resolve` and finish with `done` according to the batch requirements. The command never resolves annotations automatically. Rebuild and recheck locations before another write; stale quotes or unconfirmed locations cannot be forced. Write-back retains the pagination markers and does not calculate Word's new layout; to verify actual pagination, open and save in Word/WPS, then rebuild again.

**Locations of PPT annotations**: in a PPT review `show` prints a `Slide location v1` line (whole page / element targets / text range / region, slide key, logical paragraph and code-point offsets, read-only limits, source). Check each one before acting: **read-only elements** (pictures, charts, SmartArt, group interiors, media) state that they cannot be written back automatically — hand those requests to the user for PowerPoint/WPS instead of trying `pptx_edit.py`; check text locations against the annotation's quoted text, and when the source file has changed (fingerprint mismatch) or the location is marked stale/orphaned, rebuild the review page and recheck instead of forcing the old offsets.

**PPTX write-back**: use `show` to check the accepted batch requirements, original text and slide locations, then follow this branch. Supported content, the whitelist contract and refusal reasons are in [Formats](formats.en.md), under "PPTX".

```bash
python3 "$S/pptx_edit.py" apply "$R" --batch N --dry-run --locale en
python3 "$S/pptx_edit.py" apply "$R" --batch N --locale en
# To apply selected quick edits, replace --batch N with --id ID (repeatable).
```

- `apply` writes report-side quick replacements/deletions (following the slide location down to the exact text) and existing speaker-notes edits (only when no external script is used). Edits are checked as a whole: an ambiguous location, mismatched original text or read-only structure prevents the entire selection from being written. Quick replacements keep untouched paragraphs and run properties; chart data, SmartArt, animations, media and OLE are outside the write scope.
- Whitelisted geometry and common style changes go through an operations file (normalized coordinates, per-target evidence digests):
  ```bash
  python3 "$S/pptx_edit.py" ops "$R" --ops opsfile.json --dry-run --locale en
  python3 "$S/pptx_edit.py" ops "$R" --ops opsfile.json --locale en
  ```
  The operations format and capability boundaries are in [Formats](formats.en.md); one element can be hit by at most one operation per group. `warnings` are automatic geometry hints (overlap, possible text overflow) — advisory only; `visual` is always "not run".
- The default updates the source PPTX after saving a binary original (0600) in `.snapshots/batch-N/pptx-writeback/`; ops without a batch use `batch-0`. `--output new.pptx` keeps the source and requires a new output path. `--dry-run` writes neither document nor backup. PowerPoint owner files and source fingerprint changes are refused before writing; when the source has changed since the review was built — including the agent's own previous write — rebuild the review page before continuing.
- After each successful write, rebuild the review page (re-rendering the affected slides and checking them one by one for overflow, overlap, out-of-canvas content and fonts), check `notes.py diff`, then record each result with `resolve` and finish with `done` per the batch requirements; the command never resolves annotations automatically. **A successful write, an openable ZIP, or parseable XML never counts as visual verification.**

For an analysis round, follow the [analysis guide](analysis.en.md) instead of the revision steps below. Analysis proposes questions and explanations; only annotations later confirmed by the reviewer enter revision.

`wait` prints the batch number, original message, structured requirements, applicable skills, and annotations. It also claims the batch. A review request starts the review stage in section 6. Inspect the state at any time:

```bash
python3 "$S/notes.py" show "$R" --batch N --locale en
python3 "$S/notes.py" show "$R" --all --locale en
python3 "$S/notes.py" show "$R" --json
```

`--page N` filters by page. The source paths at the top identify what to edit. Read the target, stable key, exact edit, paired sentence, quotation and side, point or region percentages, anchor hints, skills, and processing trail. Do not treat English labels as stored enums. English output retains every original annotation and handling explanation.

For each annotation:

1. Invoke its applicable skills. Locate the quoted text or marked element in the original source. For generated reports, edit upstream and render again.
2. Make the requested edit. Check the other source on the same page and record whether it also changed. A region applies to all content inside it. Style requests change layout, alignment, hierarchy, color, spacing, or charts without inventing facts.
3. Follow the shared protocol's full-check requirements when selected. Leave unsupported decisions for the user and report any unread or ambiguous material.
4. Rebuild the review page. The browser offers an update/refresh notice.
5. Record each completed annotation, then finish the accepted batch:

```bash
python3 "$S/notes.py" resolve "$R" ANNOTATION_ID --seq N --by agent --note "Updated the heading and the matching speaker notes." --locale en
python3 "$S/notes.py" done "$R" --seq N --summary "Updated both sources. Checked all six pages; supplier choice still needs your decision." --locale en
python3 "$S/notes.py" batches "$R" --last 3 --locale en
```

Use `--by` to identify each worker; [Agent mechanisms](agent-mechanisms.en.md) describes the environment-dependent default. Use a summary that describes what was actually checked. Keep unimplemented annotations open and explain why. `reopen` corrects a mistaken resolution. Report changed pages, unresolved decisions, and full-check scope to the user; ask them to refresh and inspect. With a saved, verified event binding on a supported platform, leave the service running and end the turn. After the batch reaches drafted or done, and the host has verified completion notifications with a persistent process, run `notes.py ensure-wait` again. Otherwise tell the user to keep the session open and return to chat after the next submission. A running process, exit 0, accepted delivery, or a claimed batch is not a takeover receipt. If the batch requested a stop after the initial edit, stop at that stage as specified below.

If the user says “apply my annotations” directly, first run `show`. Claim a pending submission before editing so its options and source snapshot apply. With no submission, work from the explicit request and resolve completed annotations; `done` reports that no batch exists.

### Maintaining verification info after a revision (reports with a verification record)

When the report has a verification record beside it (`report-record.json`, step 4 of the [generation guide](generation.en.md)), any content, source, or style change requires maintaining the affected verification info. Old deliverable verdicts never silently cover new content; the check entry marks records that no longer match the current artifacts as such.

- **Determine the affected scope**: check the citations and calculations for the pages you changed; when the same figure or wording appears on other pages or in the matching script sentence, check those too (both sides stay in sync); when a shared style or template changed, include every affected page in the visual check and redo the page-by-page evidence before declaring. After reordering pages, annotations and record references follow the stable page keys (`data-key`) — rewrite the document order and update `data-page`; do not just swap attributes.
- **Update the record**: refresh `links.sha256` for the changed artifacts; update the affected `findings` (refs, calculation, support) and check results to match what you actually verified; then write the `revision` declaration — `basis` states how the affected scope was determined, `rechecked` lists the check ids verified this time (each with an actual result in `checks`), and items whose scope could not be confirmed go into `pending` with scope and reason. Never pretend verification completed. Evidence you can prove unaffected keeps its original status; it does not count as rechecked.
- **Re-verify**: after rebuilding, run `report_check.py` (step 5 of the generation guide). The summary lists the rechecked scope and the pending scope; until the pending items are confirmed, the report cannot reach a deliverable verdict. A normal revision maintains only the affected scope and never opens a full check on its own; when the user explicitly asks for overall verification, run the complete checklist and disclose the full coverage.
- **Existing reports without a record**: reviewing, annotating, editing, and rebuilding work exactly as before; do not force a generated record onto them. When the user explicitly requests overall verification, build the record with the complete checklist; register any unavailable original evidence as a gap instead of treating the report's own claims as source evidence.
- **Status separation**: maintaining verification info only affects the report quality verdict, never batch status or review rights — a batch stopped at *drafted, waiting for review* still waits for the user; subagent permissions, exact edits, and existing stop conditions keep constraining revisions; overlapping operations keep following the existing file locks and batch rules, and locked state files are never rewritten directly.

**Locate and verify each change.** Check page keys, literal quotations and context in both originals. Leave a missing or ambiguous target open, then continue independent edits. Record the authorized change and the counterpart decision. Inspect `record.impact` in `report_check.py --json` for old and new versions, sources, page keys and zero-based finding indexes. Check IDs still needing work appear under `pending`. An uncertain scope sets `uncertain`. Keep the original `verifiedInputs`. For each actual recheck, include its ID in `revision.rechecked` and record `verifiedFor` (the inspected `record.currentInputs.fingerprint`), `reviewedPages` (page keys covering the affected scope), a specific `note` and the actual result under `checks[]`. Rerun the entry and compare `impact.rechecked` with outstanding gaps. Updating file hashes alone leaves verification incomplete.

Replacing a resource in place changes the version. Inspect `record.impact.changedAssets` and recheck affected pages in the standalone report and viewer. Follow `pending` across all relevant pages for shared styles, uncertain scope or a change in task or method. If a positional annotation key conflicts with a stable manifest key, retain the original location until its target is confirmed.

**Only for a requested full check**, inspect both sides in each phase and run `notes.py done REVIEW --seq N --summary "Scope, changes and open issues" --full-check-evidence REVIEW/proof.json`. See the [evidence example](protocol.md#full-check--全量勾稽). Read `stages[].verification` via `notes.py batches REVIEW --json` for the versions, gaps and `fullCheck` at completion. Missing evidence, skipped pages or another material change leave verification incomplete. The original phase can still finish under its own rules.

## 6. Initial edit, review, and delegation

| Accepted requirement | Required result |
|---|---|
| Finalize, no subagents | Handle the work personally. `resolve` records a final resolution; `done` finishes the batch. |
| Stop at drafted, waiting for review | `resolve` records an initial edit. `done` stops at that stage. Report it and wait for the user to request review or finalize. When the host has background completion notifications, run `ensure-wait` before ending the turn. |
| Subagents allowed | You may delegate permitted work. Carry the batch number, target, full-check option, source paths, and skills to each worker. |
| Full check | Check the whole report and notes after each editing stage, with evidence and uncertainty as defined in the shared protocol. |

A review request is an explicit later action. Accept it with `wait` or `claim --stage review --seq N`. Then inspect the initial edits:

```bash
python3 "$S/notes.py" diff "$R" --batch N --locale en
python3 "$S/notes.py" diff "$R" --batch N --to current --locale en
python3 "$S/notes.py" review "$R" ANNOTATION_ID --seq N --ok --locale en
python3 "$S/notes.py" review "$R" ANNOTATION_ID --seq N --revise --note "Shortened the heading and updated the notes." --locale en
python3 "$S/notes.py" review "$R" ANNOTATION_ID --seq N --return --note "Two definitions remain possible; please choose." --locale en
```

Approve, revise directly, or return a decision to the user. Give reasons for revision or return. Do not send work back to the initial editor. Handle remaining open annotations in the same accepted batch with `resolve --seq N`. Review verdicts cannot apply to another batch or to a batch that has not entered review. Rebuild and run `done --seq N --summary ...`. Unreviewed drafts block completion; use `--accept-rest` only after confirming every remaining draft is acceptable.

For permitted delegation, choose the host-specific method in [Agent mechanisms](agent-mechanisms.en.md). If model selection is available, a lower-cost model can make the initial edit and a stronger model can review it. Without a subagent mechanism, the main session handles the accepted work personally. When delegating, the main agent gives an initial-edit worker the accepted requirements and asks it to `resolve --seq N --by NAME`, without `done`. The main agent runs `done --seq N --draft`. A final target enters the review queue; a review target stops for the user. Claim an authorized review with `claim --stage review --seq N`, give the reviewer the same requirements, and finish with `done --seq N` after its verdicts. Separate sessions may wait with `--stage draft` or `--stage review`; each handles only its accepted sequence.

## 7. Imports and recovery

```bash
python3 "$S/notes.py" import "$R" annotations.md --locale en
python3 "$S/notes.py" export "$R" --lang en --all --out annotations.md
python3 "$S/notes.py" export "$R" --format json --all --out annotations.json
```

Import pasted Markdown by saving it as UTF-8 first. Imports retain visible edits, marks, pairs, styles, skills, and declared statuses. JSON is the complete structured backup. Marked Markdown selects its own grammar; old Chinese Markdown still imports. Same-ID annotations update only when newer; identical content does not duplicate. Always-on skills import too; an existing different list produces a conflict for the user to resolve with `skills --always`.

JSON review IDs are checked. Import into the matching review, or obtain confirmation before forcing a different identity. Browser “unsaved changes from another review” exports carry that other identity; recover them there. Queued edits, deletions, and submissions remain in `ops` for inspection and are not replayed by annotation import. Clear recovered browser data only after confirming the import.

After an interrupted session, run `show`. `wait` immediately accepts pending initial-edit or review requests. If a batch is already claimed or reviewing and no agent is handling it, run `notes.py confirm` to continue that same batch, then finish that stage with its accepted options. Do not claim it again.

For browser data from file mode, export under the original `file://` origin, then import into the service review. For an old page, use its copy/download controls; the current page can also offer a legacy import when data is visible under the same origin. A disconnected service queues changes and sends them after reconnection. A wrong service keeps them isolated rather than writing into a different review.

## 8. Troubleshooting

```bash
python3 "$S/serve.py" status "$R" --locale en
python3 "$S/serve.py" check --locale en
python3 "$S/serve.py" "$R" --debug --locale en
```

- Status exit codes: 0 running; 3 stopped; 4 stale state cleared after the process exited; 5 process alive but not responding. Startup code 6 means an old service is still running. Upgrade in this order: stop it, rebuild, start the current service, refresh the page.
- For missing PPT tools (`noRenderer` / `noRasterizer`), all three sources need Poppler's `pdftoppm`. Only the default conversion needs LibreOffice's `soffice`. An unreadable PDF, a page-count mismatch or any page with a different aspect ratio stops the build and preserves the existing review. Check export range, hidden slides, paper ratio and file paths before rebuilding. See the [format reference](formats.en.md) under PPTX for installation details.
- When the PowerPoint source (`--pptx-renderer powerpoint`) fails, the build stops and keeps the previous PDF, `index.html` and `review.json`, and the CLI gives the reason: not installed (`noPowerpoint`), the deck could not be copied into the container (`copyFailed`; check free disk space and the folder's permissions), automation permission not granted (`powerpointDenied`; allow it under System Settings › Privacy & Security › Automation and retry), PowerPoint did not open the temporary copy (`powerpointOpenRefused`; it is probably showing a dialog or waiting for consent, so ask the user to look at the PowerPoint window, handle the prompt and retry), export timeout (`timeout`), a page-count or aspect-ratio mismatch (PowerPoint leaves hidden slides out of its PDF export; on `powerpointPageCount`, ask the user to unhide them or use another image source), the deck saved again during the export (`sourceChanged`; stop editing and build again), or the deck still open in PowerPoint (`sourceOpen`; save and close it). If the CLI reports a temporary copy that could not be closed, tell the user its name and ask them to close it in PowerPoint and delete its folder. Whether to switch to the default images or `--pptx-pdf` is the user's decision.
- When a build or rebuild is interrupted by Ctrl+C or fails before the page remap finishes, the `index.html`, `review.json` and export cache already written are restored to their pre-build contents and notes are left untouched. If the CLI lists files that could not be restored, ask the user to restore them from a backup or version control before building again.
- A local-file badge while a service is running means the user opened the HTML directly; use the printed HTTP address. A wrong-service badge identifies another review or program on the port and gives a command to start the intended review by ID.
- `reject_counts` uses stable codes such as `bad-host`, `bad-origin`, `no-origin`, `cross-site`, `bad-content-type`, and `review-mismatch`. `errors` counts server-side write failures. Read reason codes and timestamps in `server.log`; request-supplied text is untrusted. Preserve validation when resolving a problem.
- Repeatedly failed changes can leave the send queue. Download the browser backup and inspect/import it. A corrupt `notes.json` prevents startup and is not overwritten; preserve a backup and use `notes.jsonl` as recovery evidence.
- A corrupt ledger does not overwrite itself. Review generation and annotation handling can continue with a warning and temporary port allocation. Repair the ledger or move it aside after preserving it. For synthetic demos, set `AE_HOME` to a temporary directory before any command.
- For installation or port problems, find the repository path in the skill copy's `.install-record.json` (`repo`). Run `python3 /path/to/repo/ae.py doctor --locale en` or add `--json`. For a custom installation, add `--target "/path/to/skills"` to both `doctor` and `repair`; this is the parent directory of the skill copy after resolving symlinks. `repair` lists its plan and performs safe repairs. Obtain approval for destructive options such as `--forget-stale` or `--stop-orphans`.
