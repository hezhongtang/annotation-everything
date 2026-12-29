# Input and output formats

Use this reference with the [English workflow](workflow.en.md) and [shared protocol](protocol.md). The [Chinese reference](formats.md) documents the same inputs and storage fields. Display language never determines input language.

On platforms with vault support, the review server holds a shared lock on `.annotation-serving.lock` for its lifetime. A review using a temporary port stays protected against moving or forgetting it even if its server status file disappears.

This page covers existing reports, scripts, and review data. **To generate a new report from raw material**, read [Report generation: default paradigm](generation.en.md) first; the field contract for the verification record that accompanies new reports (schema `ae-report-record/1`, saved as `report-record.json` beside the report) and the public check entry `scripts/report_check.py` live in that guide. Existing reports without a record go straight into review; there is no need to backfill one.

## HTML report

```html
<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Sample report</title>
<style>.page{width:1280px;height:720px;padding:56px;box-sizing:border-box}</style>
</head><body>
<section class="page" data-page="1" data-key="cover" id="page-cover"><h1>Cover</h1></section>
<section class="page" data-page="2" data-key="summary" id="page-summary"><h2>Summary</h2></section>
</body></html>
```

Use one section per page, with `page` as a separate class token, an integer page number, and a stable unique key. Design at 1280 × 720. Nested sections are allowed. Duplicate or noninteger page numbers are errors. Without `data-key`, the generator uses `id` without `page-`, then `pN`; keys derived from page numbers cannot reliably track reordering.

The generator collects `<style>` and local stylesheets in order. Shadow DOM isolates them from the surrounding page. It maps `:root` and `html` to `:host`, preserves variables and root font size, and resets body layout properties that could displace slides. `vw`, `vh`, and media queries still use the browser window. Scripts and inline event handlers do not run.

Local images, fonts, audio, video, and CSS assets within the report directory are embedded as data URIs, with a 10 MB per-file limit. `--asset-root` can explicitly widen the allowed root. Unsupported types, out-of-root files, and external resources are skipped with warnings. Check the warnings and rendered result.

Links to `#page-KEY` navigate within the review (with `data-page-ref="KEY"` supported as fallback); the top navigation bar also provides a "Back to previous viewed page" button as a viewer supplement (it does not replace explicit bidirectional return links `<a href="#page-KEY">` inside the report). Mark supplementary pages with `data-kind="supplement"` on `<section class="page" ...>`; `request.lengthSpec.includeSupplements` in `report-record.json` controls whether they count toward length limits. For section navigation, links can use `data-range-start="KEY"` and `data-range-end="KEY"`. If `.toc-label` links exist, they define the main sections; nested ranges are omitted, and `--rebuild` recomputes section ranges by page key after reordering. Use `--sections` to override inference.

Assign unique, stable semantic keys when generating a draft and retain them on rebuild. Duplicate keys identify the conflicting pages and stop publication. Use an empty output directory or the matching review directory. A rebuild checks the viewer against the manifest for review identity, page order, keys and sections. Structural errors or unmet section requirements leave both files unchanged. Edit existing reports and scripts only within the authorized scope.

A missing anchor, reversed navigation range or skipped asset allows review to continue. Before delivery, check the indicated pages, repair the targets and restore required assets, then rebuild and inspect the affected pages. Global styles can affect all pages. An annotation with conflicting keys, or only a page number whose report or script content cannot be shown unchanged, retains its original position and is marked `orphan`. Confirm its target in the viewer before applying edits. Independent annotations can proceed.

Convert other source formats (except Word documents; see the next section) to this page structure first. Each section may contain a converted slide image. For PPTX, check declared fonts before conversion, compare PDF embedding afterwards, and inspect every page visually. `fc-list` (fontconfig, or the Windows font registry fallback when `fc-list` is absent on Windows) and `pdffonts` (poppler) provide evidence; missing tools, fallback fonts, script-specific fonts, outlines, and images can leave unknowns. A successful name comparison does not prove glyph-level rendering, and missing optional tools never block base HTML or DOCX review.

## Word documents (DOCX)

`--report` also accepts a `.docx` directly; no conversion to page-by-page HTML is needed:

```bash
python3 "$S/build_viewer.py" --report contract.docx --out contract-review --name "Purchase contract"
```

- **Pagination** follows the breaks Word saved (`w:lastRenderedPageBreak`), hard page breaks, page-break-before and section breaks. Page size, orientation and margins come from each section, so an A4 portrait page is shown at 794 × 1123 px instead of the landscape stage. Content longer than a page extends downward and is never cut off. The review page fits each page to the pane width and scrolls vertically.
- **Pagination confidence** appears in the generator output, in `review.json` (`docx.pagination`) and in the review page banner:

  | Value | Meaning | What to do |
  |---|---|---|
  | `verified` | Word's saved breaks match the page count in `docProps/app.xml` | Treat as Word's original pagination |
  | `unverified` | Saved breaks exist but the page count differs or is missing | The pagination may be stale; save once in Word and rebuild |
  | `estimated` | No saved breaks (python-docx and some online exports) | Split only at explicit breaks; pages are not Word page numbers. Save once in Word or WPS and rebuild |

  There is no read-only page-image mode.
- **Locators**: body paragraphs carry `data-docx-p` (document order of `w:p` in `document.xml`) and `data-docx-pid` (`w14:paraId`); runs carry `data-docx-r`. Page keys use the paraId of the first paragraph on the page (with `~c` when the page starts mid-paragraph), or a digest of the page's opening text when paraIds are missing. Body paragraphs also carry `data-docx-d` (text digest: the first 12 hex digits of the SHA-1 of the complete paragraph text, including whitespace), and the continuation of a paragraph split across pages carries `data-docx-o` (the character offset where that fragment starts). Headers, footers, text boxes and repeated table headers carry no locators.
- **Annotation locations**: quoting text, placing a point or drawing a region on the report writes a versioned `docx` field on the annotation (see `notes.json` below) with the paragraph's paraId, paragraph number, text digest and the character offsets of the selection inside the paragraph. When the browser exposes no selection inside the Shadow DOM (non-Chromium), the page looks the text up on the current page, writes a location only when exactly one paragraph contains it, and records the source as `text`. A rebuild first finds the page each paragraph is on now and updates `page`, `key` and `title`: a paraId that is unique in the document is used directly; when the paraId is missing, duplicated or gone, the paragraph number and text digest must agree (a unique digest is accepted; several identical digests also require the same number), and the generator output says so. Cross-paragraph quotes and regions check both endpoints and update both paragraph numbers. If either endpoint is missing, ambiguous or out of order, the annotation is marked `orphan` and keeps its page number and old fingerprint. Once the reviewer confirms where the annotation belongs or moves it to another page, its `docx` location is removed and the page key applies from then on. The digest includes whitespace; pagination changes alone leave it unchanged. After text or whitespace edits, only a unique paraId can still confirm the paragraph identity. A single-page paragraph retains `changed` and the old fingerprint. If the edited paragraph spans pages, the old offset cannot establish which fragment it belongs to: the annotation is marked `orphan` and keeps its page number. Without a unique paraId, text edits that change the digest also require confirmation. Page keys only apply to annotations without a paragraph location. `docx.fingerprint` in `review.json` is the SHA-256 of the source file; an annotation whose `docx.fp` equals it has been checked against the current version.
- **Write-back**: `docx_edit.py apply REVIEW --batch N`, or repeated `--id ID`, applies open report-side quick deletions and replacements. For a free-form annotation use `replace REVIEW --paragraph N --from ORIGINAL --to REPLACEMENT`; paragraph numbers start at 0. paraId, paragraph number and text digest are cross-checked; original text matches exactly first, then with whitespace differences ignored. Repeated text needs selection offsets that identify one occurrence. Cross-run edits retain run formatting; ranges crossing paragraphs, tabs, symbols or line-break structures are not written automatically. Quick edits on read-only structures, unlocated selections or cross-paragraph ranges still save as annotations and explain the limitation.
  - Only changed `w:t` elements in the intended paragraphs are rewritten. Other XML bytes and other ZIP members' local headers, compressed streams and descriptors are preserved; only required offsets change in the central directory. UTF-8, BOM, alternate namespace prefixes, entities, CDATA and empty text elements are supported. UTF-16, ZIP64/split archives and unsupported package structures are explicitly refused. Limits: 256 MiB package, 64 MiB per XML part, 512 MiB total expanded members.
  - In-place writing is the default: save a binary original with mode 0600, write a same-directory temporary file and fsync, then reopen and check XML, paragraph count, expected text and every member's CRC. Recheck the source fingerprint and Word owner file before committing with `os.replace`. Failure leaves the original in place and keeps any backup already created. Backups use `.snapshots/batch-N/docx-writeback/`, with N = 0 when no batch was specified.
  - Word owner files (`~$`), OS file-in-use locks (such as Word/WPS or a Windows file previewer holding the file, which leaves the original, annotations, and backup intact so you can close the lock holder and retry with fingerprint/anchor re-validation), a source fingerprint differing from `review.json`, digital signatures, editing protection and Track Changes block writing. Only Track Changes has an explicit override, `--allow-untracked`, which warns that AE writes untracked changes; paragraphs containing native revisions remain read-only. Follow other refusal instructions in Word and rebuild; there is no force-overwrite option.
  - `--dry-run` previews only; `--output NEW_PATH` writes a new file and keeps the source; `--locale zh-CN|en` chooses the CLI language. Write-back does not change annotation statuses or refresh the fingerprint: rebuild, check the result and record the outcome as described in the [revision workflow](workflow.en.md). Binary snapshots and page-text comparisons through `notes.py diff` also apply.
- **Not supported**: legacy binary `.doc`, encrypted documents and Strict Open XML stop with a specific error and a fix; they are never read as text. DOCX files are treated as untrusted: colors and font names are validated before they reach styles, XML parts are size-limited and DTDs are rejected.

Support matrix (the generator lists structures that are approximated, placeholders, hidden or read-only, with their pages; the review page shows the same list under "Show limitations"):

| Structure | Display | Paragraph write-back |
|---|---|---|
| Body text, highlighting, strikethrough, bold, italic, underline, size, color | As written | Yes |
| Tables (column widths, merged cells, shading, borders, repeated headers) | Approximate: conditional table-style formatting is not reproduced; rows spanning pages are split at break markers | Yes |
| List numbering | Approximate: computed with Word's rules, not selectable | Yes (numbers themselves are not written) |
| Headers and footers | Approximate: per section, first-page and odd/even settings; PAGE / NUMPAGES / SECTIONPAGES use actual numbers | Not applicable |
| Images | Approximate: inline at original size, each image embedded once; over 10 MB shows a placeholder | Not applicable |
| Floating images and shapes | Approximate: shown at the anchor, without original position | Not applicable |
| Tracked changes (insertions, deletions, moves, table row/cell changes) | Approximate: green underline / red strikethrough; neither accepted nor rejected | No |
| Formatting changes | Approximate: current formatting only | No |
| Word comments | Placeholder: `[W id]` marker with hover text and a tinted range; not imported as AE annotations | Yes |
| Text boxes | Approximate: inline dashed box at the anchor | No (and not locatable) |
| Fields (TOC, dates, cross-references) | Approximate: result saved by Word | No |
| Footnotes and endnotes | Placeholder: reference marks only | Not applicable |
| Equations | Approximate: plain text | No |
| Content controls | Approximate: their content | No |
| Hidden text | Hidden (as in Word by default) | No |
| Embedded OLE objects, linked images, unsupported image formats | Placeholder | No |
| Multiple columns | Approximate: single column | Not applicable |
| Unrecognized structures | Hidden; the diagnostic lists element names | No |

`review.json` records `format` as `{"report": "docx", "version": 1}`. When the version is newer than the installed copy supports, `--rebuild`, `serve.py` and `notes.py` stop with a clear error instead of reading the file as text. Older reviews have no `format` field and are treated as page-by-page HTML.

## Video MP4 and cut versions

`--report` accepts a local `.mp4` directly (no script input):

```bash
python3 "$S/build_viewer.py" --report cut.mp4 --out cut-review --name "Synthetic cut"
```

- The build reads only the MP4 metadata the standard library can establish: exactly one video track, the actual picture size, a constant frame rate, media duration, and the sample table. Missing evidence, variable frame durations, or an unrecognized container fail with a specific error; frame rates are never guessed and a text preview never stands in for video review.
- For MP4 files with an edit list, the registered duration and frame count cover the presented interval. A single normal-speed edit starting on a presentation frame boundary is supported. Registration rejects multiple segments, empty edits, dwell edits, rate changes, and out-of-bounds edits.
- The first version is registered as `V1`: the original file is copied byte-for-byte to the private `media/v1.mp4` inside the review (mode 0600), and the manifest records its SHA-256, picture size, duration, fps, and frame clock. Overwriting the original output afterwards cannot affect the registered version; `--rebuild` reads only the private copy and does not migrate or rewrite video annotations.
- `review.json` stores `format: {"report": "video", "version": 1}` plus `video.currentVersionId` / `versions[]`. A newer format version stops the installed tools with a clear error.
- The compatibility `page` of a video annotation is always 1; the real location is the `video` field in `notes.json` (below). Until a source project is linked, the page explains that the cut can be annotated now and source-change delivery waits for a later Remotion / HyperFrames link.
- Media is read only through the local service: `GET /api/video/versions` and `GET /api/video/versions/<versionId>` return registered metadata (never private paths), while `GET/HEAD /api/video/<reviewId>/versions/<versionId>/media` returns that version's bytes and supports one `Range: bytes=…`. Unregistered versions, arbitrary path parameters, cross-review paths, `..`, absolute paths, or symlinks under `media/` are all 404. Host checks, same-origin Origin checks, no CORS, and exposing only index.html plus `/api/*` remain unchanged.
- Players and handoff recipients use the `url` in the version metadata. A media link saved before review IDs were included returns 404. Reopen the review for a fresh link or use `--rebuild` to update an older generated page.
- For an MP4-first review, enter the engine, absolute local project root, and entry in **Link source project**. The service inspects the source files and existing cuts for both Remotion and HyperFrames. When it finds one static entry and one candidate movie, it checks the media parameters, SHA-256, and modification time. It also verifies that the local ledger records a render of that movie from the same project, entry, and current inputs. A match links the project directly (`match=verified`).
- A pending proposal shows the dimensions, frame rate, frame count and duration of the reviewed cut and each existing project cut, along with any differences. Even when the properties match, a different file hash, a newer source file or a missing render record requires confirmation. Each candidate entry shows its declared media properties and marks missing values as unknown.
- If the entered Remotion ID differs from the static declarations, the page offers the visible entries and the manually entered ID. For a dynamic composition, run `video_engines.py inspect PROJECT` in the project environment before confirming it. Confirmation records `match=confirmed` in `video.sourceProject` in `review.json`. Annotations continue to open the original cut. The endpoints are `GET/POST /api/video/source-project` and `POST /api/video/source-project/confirm`. Confirmation requires the displayed proposal’s `proposalRevision`. If the proposal changes, the service returns HTTP 409 so the reviewer can check the new proposal.
- The human-readable output of `notes.py show` and `notes.py wait` identifies the project root, engine and entry to edit and labels the registered cuts as review material. An unlinked review asks the recipient to link and confirm a project first.
- On the first video handoff, the dialog selects all eligible annotations. Each submission sends the explicit `noteIds` and its own operation ID, `submitId`. The service requires a confirmed source project and a valid receiver binding. The page keeps the selection and explains any missing prerequisite.
- The batch captures the selected annotations’ wording, locations, version evidence, review history, project entry, and batch message at submission. Retrying the same `submitId` returns the original batch’s `seq` and `status`. The page shows whether that submission is waiting for pickup, in progress, or complete, even after a later batch has been submitted. A separate submission can send other annotations while this batch awaits pickup. Annotations already in flight must finish their current batch first. The service advertises this contract as `video-handoff-snapshot`. Older services can still handle document batches under their existing rules.
- The claim payload is self-contained: the bound session's `notes.py claim` JSON carries `reviewId`, `seq`, `noteIds`, and `userMessage`, plus per-annotation `materials[]` (`noteId`, `text`, optional `quote`, the `video` location — version, frame or half-open range, clock, optional point/region — `media` with the relative URL, the private in-review path, and the SHA-256, plus an absolute URL when the local service is running, and any existing `videoReview` history); with a linked source project it also carries `sourceProject` (engine, project root, entry, and the targeted cut version), alongside the public `video` version manifest. The human-readable `notes.py wait` output prints the same source-project line and omits unticked annotations, so the scope needs no extra `show --batch` read.
- Multi-version renders, per-annotation receipts, and manual approval gate (#195):
  - `notes.py video-receipt <dir> [--seq N] [--review-id ID] [--receipt FILE|-] [--movie NEW.mp4] [--receipt-id ID] [--render-error REASON] [--summary TEXT] [--no-finish] [--by ACTOR] [--json]` writes receipts back under the original annotations. New renders are staged at `0600` with `fsync`, probed (constant frame rate, single video track, valid dimensions and duration), and atomically placed at `media/v{N}.mp4` under the ledger metadata lock — appending to `review.json` `video.versions[]`, updating `currentVersionId`, and clearing `lastFailure` without ever overwriting `V1` or leaking source paths. Failed renders or unplayable MP4s record `video.lastFailure` / `video.failures[]` while preserving the previous valid version. After an interrupted registration, the next registration or resumed publication in the same review clears AE’s private copying slot in `media/.ae-staging/` under the metadata lock. Other temporary files in the review directory remain under their creator’s control.
  - `--render-error` accepts raw engine output. The private `review.json` keeps it in `video.failures[]`, and local `notes.py show` displays the most recent failure reason. Static `index.html`, the public version manifest and the single-version endpoint generate a localized summary from `lastFailure.stage` or `playbackFailure.stage`. The stages are `render`, `probe` and `decode`. An unknown stage displays “The new cut is unavailable.” Live annotations, their processing history and batch receipts also summarize copies of the same diagnostic. Receivers’ separate per-annotation explanations and reviewers’ comments and replies retain their own wording. Rebuilding or querying a review applies this rule to existing records.
  - Removing a selected annotation records a withdrawal in its original batch. The receiver can finish once all remaining entries have receipts or reviewer decisions. When an older video batch is still in an agent review stage, **Recover video review** restores outstanding work to the original receiver when its identity is known. Ready drafts return to the reviewer. The batch history lists any uncovered IDs to select again when the original receiver cannot be identified.
  - Give each delivery in a review a distinct `receiptId`. Retry the same operation with its original ID to retrieve the recorded receipt. When `--seq` is omitted, a known ID selects its original batch and a new ID selects the only claimed batch. If several batches are claimed or older records leave ownership unclear, check the history and specify the original batch with `--seq`. An explicit batch must agree with the existing receipt records.
  - A new render defaults to the current version recorded at submission or the latest playable render in the same batch. If another batch publishes a newer cut, render against the current version and submit with a new `receiptId`. Set the top-level `baseVersionId` in the receipt JSON to the version used, for example `"baseVersionId": "V3"`. Render and probe failures enter the failure history when the batch accepts the receipt.
  - The original location stays in `video`. Each receipt appends to `videoReview.history[]`. An outcome of `fixed` or `deleted` enters `pending_review` with a successful render registered to the same batch, a change summary, and an in-bounds target in that version. An original time range needs a playable target range or cut context. A single target frame leaves the annotation in `missing_evidence` until the reviewer supplies the interval. Deleted shots need a `cut` with context. For a partial delivery, keep the batch open with `--no-finish` and provide `--receipt-id` or a top-level `receiptId` in the receipt JSON before sending it. Retrying after a lost response records the operation once. Use a fresh ID for the next delivery and omit `--no-finish` on the final one. A missing target, a question, a location needing correction, and a render failure appear as `missing_evidence`, `needs_reply`, `needs_relocate`, and `failed`.
  - The receiving session returns evidence using `video-receipt`. Before an individual or group approval, the browser decodes the original and new cuts at each annotation’s specified positions. The service checks the displayed evidence revision, batch, summary, and registered media. Reopen an annotation if its evidence has changed. If the browser reports a decoding error or unsupported media for the new cut, a service advertising `video-decode-feedback` records the annotation, batch, version, evidence revision, and media error code through same-origin `POST /api/video/playback-failure`. The previous valid cut remains available and the bound session can return a repaired cut to the same batch using a fresh receipt.
  - If the receiver was unbound while awaiting review, rebind the harness and session that originally claimed the batch before submitting the repair with `video-receipt`. Finish any other active batch, analysis, or delivery before changing the binding. For older batches whose original receiver cannot be identified, the reviewer can select the affected annotations on the page and submit them again.
  - If the original receiver has left, the reviewer can open **Processing history**, choose **End repair** on the failed batch, and confirm. A service advertising `video-release-repair` accepts same-origin `POST /api/video/release-repair` with `X-AE-Review`, the original `batch`, and the failed cut’s `versionId`. The batch’s `videoRepairRelease` records the version, failed annotation IDs, reviewer, and time. The failed cut, receipts, and human decisions remain in the review. Pending annotations on other cuts remain available for review. The reviewer can transfer or remove the binding under the usual rules, then select the failed annotations for a new submission. Repeating the release returns the current state.
  - The original receiver can submit a repair to the same batch. Reusing a receipt ID for a cut that failed to decode makes `video-receipt` exit with an error asking for a new `--receipt-id`.
- Side-by-side compare, deleted-shot context, and human relocation (#196):
  - The review page offers an independent Before/After `<video>` comparison stage (`video-compare` feature): frames and half-open intervals convert strictly using each registered version's own `timebase` (`num/den`) and `fps`; visual notes seek to each version's target frame with normalized `mark` overlays, temporal/audio notes play independent unmuted intervals without overlapping audio tracks, and deleted shots (`outcome: "deleted"`, `target.kind: "cut"`) display the deletion reason, new cut point, and playable context window while keeping original shot evidence playable.
  - Reviewers can relocate or supplement a target on unapproved video notes via `POST /api/notes/<id>/video-relocate` (`video-relocate` feature; enforcing Host, same-origin `Origin`, JSON `Content-Type`, `X-AE-Review`, and stop gating): validates `versionId` and `target` strictly against the target version's bounds, archives prior state/target/reason into `videoReview.relocatedFrom` and appends traceable entries to `videoReview.history[]` and `trail` without altering the original `video` anchor or text (preserved across later receipts), and transitions to `pending_review` only once a non-empty `summary` is present (otherwise remaining `missing_evidence` and unapprovable).
  - An older annotation can qualify through its drafted status, its recorded batch, selection by ID in a batch that produced a registered cut, its own processing or relocation history, or a newer cut identified in its receipt or target. The handoff summary lists eligible IDs in `videoRelocationBatches`. A `null` batch allows the reviewer to record the new position while the annotation stays in Missing evidence. A cut produced for another annotation leaves a fresh annotation Unsubmitted. An existing reviewer decision protects its batch, reply, return reason and evidence from relocation.
- Manual single/selective batch approval, returns, and same-ID rework (#197):
  - The service advertises `video-decisions`. The page posts `approve`, `return`, or `reply` to `/api/notes/<id>/video-decision`. Requests can carry `expectedBatch` and `expectedVersion`. Returning a note or replying requires the `video-feedback-revision` capability. All three decisions require `expectedEvidence` from the displayed `videoReview.evidenceRevision`, using `legacy` for older receipts without a revision. A new receipt, a corrected location, a return, or a reply changes the evidence revision. Saving a corrected location also requires the displayed revision and the `video-relocate-revision` service capability.
    - `approve` marks an eligible annotation as `approved`, records who decided, when, and against which batch, and updates the batch counts and annotation history.
    - `return` (requires non-empty `reason`): saves strictly on the original note in `notes.json` (`status = "open"`, `videoReview.state = "returned"`, `decision = "returned"`, `returnReason`, `decisionBatch`, `decidedAt`, `decidedBy`, clears `draft*`/`resolved*` and in-flight ownership, appends history and `returned` trail) and **never auto-creates a pending handoff batch**.
    - `reply` requires an open annotation whose current receipt has `state = "needs_reply"` and no reviewer decision. A non-empty reply records `reply`, `repliedAt`, `repliedBy`, `decision = "replied"`, and `decisionBatch`. Retrying the same reply against its original revision is idempotent. A later question can receive a new reply.
  - The format retains seven stored values for `videoReview.state`. Cards, counts, processing history and the resubmission dialog display Replied from `decision = "replied"`, including existing records. Batch statistics expose `needsReplyIds` / `needsReplyCount` and `repliedIds` / `repliedCount`. New receipt, relocation, return and reply history entries record `previousEvidenceRevision` and `evidenceRevision` so the reviewer can trace the evidence used for each decision.
  - `POST /api/handoff/finalize-all` takes the selected batches and annotation IDs, with an `evidence` map from ID to the revision the reviewer saw. It approves the selected annotations that are still ready and match those revisions. Approval is irreversible. Each `skipped` entry identifies the annotation and its reason, including questions awaiting a reply, answered questions, missing locations or evidence, and unreadable media. A mismatched revision returns `reason: "changed"` and `detail: "evidence-changed"`. Reopen that annotation to check the new evidence.
  - Once the receiver has supplied receipts for every selected video annotation, `notes.py done` can close the initial edit. The same routing applies with `--draft`. Drafts awaiting human review stay in `drafted`. The batch is complete when no drafts await review. For video batches, `POST /api/handoff/review` directs the reviewer to compare the evidence on the page.
  - HTML, DOCX and PPTX reviews reject new video locations on creation, import and update. Existing video locations and human decisions in historical data are preserved. Ordinary annotations in the same batch follow document finalization rules.
  - Selective rework and stale/immutability guards: the handoff modal defaults to an empty selection (with a "Returned only" quick pick and status tags) whenever prior receipts exist so resubmitting only returned notes carries only those chosen notes and their prior `videoReview` context (`returnReason`, V2 target, `history`) without dragging approved notes or unsubmitted replies. Duplicate confirms, replays, `set_status("open")`, or stale receipts never overwrite human decisions (`approved` rejects all receipts with `note-already-decided`; `returned`/`replied` at batch `k` reject receipts from batch `<= k` with `stale-receipt`), while an explicitly submitted rework batch `m > k` delivers V3 receipts under the same note ID preserving full V1→V2→V3 history.

### Per-annotation video receipt example

Save the receipt as UTF-8 `receipt.json` and pass it to `notes.py video-receipt` with `--receipt receipt.json`. The top-level `notes` array lists the annotations in this delivery. Use each original ID from the claim’s `noteIds` at most once in the array.

| Entry fields | When to supply them |
|---|---|
| `noteId`, `outcome` | Required for every entry. Choose `fixed`, `deleted`, `question`, `needs_relocate` or `failed`. |
| `summary`, `target` | For a fix or a deleted shot to enter review, describe the change and give its location in the new cut. The CLI lists the IDs with missing evidence in this receipt. JSON output includes them in `missingEvidenceIds`. |
| `versionId` | Optional. Name a successful render registered to this batch. The default is the cut supplied with `--movie` or the latest render in this batch. |
| `question` | For `question`, write the question the reviewer needs to answer. |
| `relocateReason` | For `needs_relocate`, explain why the new location is uncertain. |
| `failure` | For `failed`, explain why this annotation could not be addressed. Use `--render-error` for a shared render failure. Omitting the list applies that reason only to open annotations in this batch that can still receive a failure receipt. |

Frame numbers start at zero. A frame target looks like `{"kind":"frame","frame":108}`. A range looks like `{"kind":"range","startFrame":132,"endFrame":180}` and plays from the first frame up to the exclusive end. An original range needs a playable interval in the new cut. For a deleted shot set `kind` to `cut` and give its `frame`. Omit both `contextStart` and `contextEnd` for an automatic window based on the frame rate. An explicit half-open window must show both sides of an interior cut, with `contextStart < frame < contextEnd`. A cut at frame zero needs a window starting at zero. A cut at the total frame count needs a window ending at that count.

This synthetic batch contains `n1` through `n5` and receives a new cut with `--movie`. Replace the IDs, descriptions and target frames with those of your batch. Choose a fresh `receiptId` for each new delivery.

```json
{
  "receiptId": "demo-cut-2",
  "notes": [
    {"noteId": "n1", "outcome": "fixed", "summary": "Raised the subtitle to uncover the icon", "target": {"kind": "frame", "frame": 108}},
    {"noteId": "n2", "outcome": "deleted", "summary": "Removed the repeated shot", "target": {"kind": "cut", "frame": 60, "contextStart": 45, "contextEnd": 75}},
    {"noteId": "n3", "outcome": "question", "question": "How long should the intro run?"},
    {"noteId": "n4", "outcome": "needs_relocate", "relocateReason": "The transition became two sequences. Which one needs review?"},
    {"noteId": "n5", "outcome": "failed", "failure": "The source footage for the closing color grade is missing"}
  ]
}
```

Finishing checks every selected ID against this batch’s receipts, including earlier partial deliveries, and existing reviewer decisions. If the command lists omitted IDs, add those entries to the current receipt and retry. To deliver a partial result first, use `--no-finish` with a receipt ID chosen in advance, then use a fresh ID for the remaining entries.

## Starting from a source project (Remotion / HyperFrames)

`--report` also accepts a local source project directory (again no script input); the resulting review is the same shape as the MP4 entry (same `format: video` manifest, private V1 copy, SHA-256, annotation and handoff flow):

```bash
python3 "$S/build_viewer.py" --report source-project --out project-review --name "Cut review"
python3 "$S/video_engines.py" inspect source-project    # read-only report: engine, candidates, movie evidence (JSON)
```

- **AE identifies the engine from project files. Listing Remotion compositions runs the project-local CLI and loads the entry.** Remotion: `package.json` depends on `remotion` (or `node_modules/.bin/remotion` exists); the entry comes from `setEntryPoint` in `remotion.config.ts`, else `src/index.tsx/.ts/.jsx/.js` in that order; the composition list comes from the project-local `node_modules/.bin/remotion compositions <entry>`, using either a header-based table or Remotion 4 rows of the form `ID FPS WxH FRAMES (seconds)`. HyperFrames: depends on `hyperframes` (or the bin exists); candidates are HTML files in the project root and one directory level (excluding `node_modules` and hidden folders); fps comes from `<html data-fps>`, then the element with `data-composition-id`, with a 30 fps fallback, and width/height/duration follow the actual render. Both engine indicators in one project fail loudly. Entry or composition paths that resolve outside the project are rejected.
- Use `video_engines.py inspect PROJECT --locale en` to read candidate descriptions, media properties and errors in the selected language. Remotion config files must be readable UTF-8. MP4 metadata supports up to 32 levels of box nesting. Export a new cut if it exceeds that limit. The source-project dialog identifies unreadable files alongside other candidates. The media endpoint accepts a single byte range with at most 20 decimal digits per offset or suffix length. It returns HTTP 416 and `Content-Range: bytes */size` for an unsupported range.
- After a successful local Remotion or HyperFrames render, AE records the project root, chosen composition, a content fingerprint of the source and assets, and the movie SHA-256 in the private ledger for that `AE_HOME`. A later build can automatically reuse a fresh, unique candidate when that record matches. An external export, a reference movie with the same parameters, a stale movie, or multiple candidates requires review. Use `video_engines.py inspect PROJECT` to see the candidates, `--reuse-movie PATH` to confirm the cut, or `--no-reuse` to render. The fingerprint covers hidden assets and link targets verified inside the project. External, broken, or unreadable inputs require confirmation. After an upgrade, confirm a cut backed by the older fingerprint or render it again to record fresh evidence.
- A successful project build records the engine, chosen entry, and V1 in `video.sourceProject`. A project render or automatically reused cut that agrees with the entry declaration records `match=verified`. A matching cut explicitly selected with `--reuse-movie` records `match=confirmed`. When the declaration and the actual cut differ, the link stays `pending` so the reviewer can check the differences and confirm. Use `--video-composition` to select a composition reported by the inspection.
- **Rendering uses the project's own engine in its environment**: cwd is the project root, `shell=False` with fixed argv — Remotion `render <entry> <composition-id> <output> --codec=h264 --overwrite=false`, HyperFrames `render . --format mp4 -o <output> -c <composition html>`; only the project-local `node_modules/.bin` is used, a missing binary fails with a hint to install dependencies inside the project, and AE never installs dependencies, goes online, or implicitly calls `npx`. Output goes to the review's `.render/` staging path (checked not to exist beforehand) and is deleted after V1 registration. A receipt write failure clears this render’s staging directory. Fix the directory or file named in the diagnostic and retry. Set a finite timeout in seconds with `--render-timeout` or `AE_VIDEO_RENDER_TIMEOUT`. Values must be greater than 0 and at most 2147483. The default is 1800. A timeout or an interrupted wait terminates the engine process group. Render output must still pass MP4 probing (constant frame rate, one video track) or it is rejected.
- **Failures come with actionable recovery**: engine exit code and stderr tail, an install hint when dependencies are missing, and a retry suggestion on timeout are all in the error; fix the project and rerun the same command to continue the same review (failed attempts never write `review.json`). Re-entering an already-registered review through the project directory is refused; use `--rebuild`.
- Unit tests use the synthetic project skeletons in `tests/fixtures/video/` plus fake engine commands to verify argv, path boundaries, timeouts and failure recovery; the source projects for real renders are generated by the repository’s `fixtures/video/make_demos.py`.

## PPTX (direct review and whitelisted write-back)

`--report deck.pptx` preserves the slide order, size and orientation. To limit memory use during rendering, the reader rejects slides wider or taller than 56 inches. Save legacy binary `.ppt`, `.pptm`, `.potx` and `.ppsx` files as `.pptx` in PowerPoint or WPS first. Page names use the first nonempty title placeholder (`title` or `ctrTitle`), then the first line of element text, then an element name, and finally the page number. Title line breaks, soft breaks and nonbreaking spaces become spaces. Names are capped at 60 characters. The viewer and `pptx_render.py` both use 150 DPI. A 13⅓-inch 16:9 slide yields about 2000 × 1125 pixels on the same 1280 × 720 stage. Point and region coordinates remain normalized. The larger embedded images increase the size of `index.html`.

- **Default images** come from LibreOffice (`soffice`) and Poppler (`pdftoppm`). The banner warns that line breaks and spacing may differ from PowerPoint. Install LibreOffice.app on macOS or `libreoffice` and `poppler-utils` on Linux. Windows checks `PATH` and standard locations such as `Program Files` and `LocalAppData\Programs`. Missing tools, conversion failures or empty output stop the build. HTML and DOCX reviews remain available.
- **External images** require only Poppler. Supply `--pptx-pdf slides.pdf` after exporting one slide per page in the original order from PowerPoint or WPS. AE leaves those apps under your control. The builder checks readability, page count and each rendered page's aspect ratio. The short edge may differ by 0.2% or one pixel, whichever is greater. Failure preserves the existing review and stops the build without switching to LibreOffice. Check page order, content and origin yourself.
- **Manifest and rebuilds** retain PPTX format v1. In `review.json`, `pptx.renderer.source` is `libreoffice` (also the default for older manifests) or `external-pdf`. The relative and absolute PDF paths are `sources.pptxPdf` and `sourcesAbs.pptxPdf`. The renderer records the PDF's SHA-256 in `pdfFingerprint` and the PPTX fingerprint at pairing time in `pairedPptxFingerprint`. Rebuilds try the relative path first. If the PPTX changes while the PDF stays the same, `stale` becomes true. Both the CLI and the banner warn until the PDF is updated and the review rebuilt. Private reviews keep materials and temporary files inside the vault. The PDF is excluded from batch snapshots and write-back.
- **Fonts and visual checks** use `python3 $S/check_pptx_fonts.py deck.pptx`, then add `--pdf slides.pdf` for the PDF font evidence. Both sources retain `visual` in `pptx.unverified`. Matching fonts and page counts cannot establish that the PDF came from this deck. Check wrapping, spacing and overlap on every page before delivery.

**Element text** starts collapsed below the slide. Click the heading or focus it and press Enter or Space. This browser remembers your choice across slides, reloads and rebuilds for each regular review. In a private review, reloading collapses the panel again. Click a text element to reveal and scroll to its highlighted text without changing your preference. Full screen hides the panel until you exit. Slides without selectable text omit the heading.

Drag to select ordinary text to quote, delete or replace it. Annotations retain the element identity, paragraph and character offsets. Element selection and point/region marks remain available on the canvas. The text panel uses its own layout; use the rendered slide for visual checks.

**Text and notes write-back**: `python3 $S/pptx_edit.py apply REVIEW --batch N` (or repeated `--id ID`) applies pending report-side quick replacements/deletions and existing speaker-notes edits. Report-side edits follow the annotation's slide location (slide key + element identity + logical paragraph + code-point offsets) down to the exact `a:t`; cross-run ranges keep untouched text and its properties. The script side is written only when no external script is used, matching the quoted text uniquely. Only the target slide/notes parts are rewritten; all other parts and ZIP metadata keep their original bytes. A 0600 binary backup is saved first (`.snapshots/batch-N/pptx-writeback/`), then the package is written to a temporary file and atomically replaced; after writing, every member CRC and the text model are re-checked. PowerPoint owner files (`~$`), OS file-in-use locks (from PowerPoint/WPS or a file previewer, leaving the original, annotations, and backup intact for safe retry after closing), and source fingerprint changes are refused. `--dry-run` previews; `--output NEW` writes to a file that does not exist yet. Write-back never changes annotation status; rebuild the review page and re-render the affected slides afterwards.

**Geometry and style write-back (whitelist contract v1)**: agents issue explicit element-level changes through `python3 $S/pptx_edit.py ops REVIEW --ops OPSFILE`. The operations file is UTF-8 JSON `{"v": 1, "ops": [...]}`; a `v` newer than the supported version is rejected as a whole. Each operation looks like:

```json
{"v": 1, "ops": [
  {"id": "move-title", "slide": "s260", "aspect": "geometry", "unit": "normalized",
   "set": {"x": 0.25, "y": 0.125, "width": 0.5, "height": 0.25},
   "target": {"key": "e2", "id": "2", "digest": "64-hex evidence digest"}},
  {"id": "recolor", "slide": "s260", "aspect": "style", "scope": "fill",
   "props": {"color": "FF8800"},
   "target": {"key": "e2", "id": "2", "digest": "64-hex evidence digest"}}
]}
```

- **Target**: `slide` is the persistent slide key; `target` has the same shape as an element target in the annotation exchange (`key`/`id`/`digest` required). The element is resolved by identity first: a unique shape id is accepted, otherwise the evidence digest disambiguates. Failed resolution, conflicting evidence and duplicate ids are refused; a nearby look-alike is never guessed. One element can be hit by at most one operation per group.
- **Capability boundary**: only elements whose capability matrix declares `geometryWrite` / `styleWrite` are writable - top-level ordinary shapes (including placeholders with an explicit `a:xfrm`). Group interiors, pictures, charts, SmartArt, media, OLE, shapes with extensions or fields stay read-only; elements without their own `a:xfrm` (geometry inherited from the layout) cannot have geometry written.
- **Geometry (aspect=geometry)**: `unit` must be `normalized` (0 to 1 relative to the slide canvas); other units are refused. `set` takes a non-empty subset of `x`, `y`, `width`, `height`, converted to source EMU per the canvas size (`a:off` x/y, `a:ext` cx/cy); dimensions that are not set keep their current values. Negative positions, non-positive sizes, values beyond the canvas (tolerance 0.0001) and degenerate conversions are refused.
- **Style (aspect=style)**: `scope` is `text` (applies to every text run in the shape), `fill` (shape fill) or `line` (outline). The only allowed properties are - text: `bold`, `italic`, `underline` (booleans; false writes an explicit off), `size` (points, 1 to 4000, written as hundredths of a point), `color` (6-digit sRGB hex); fill: `color`; line: `color`, `width` (points, greater than 0 and at most 1584, written as EMU). Writes are always direct formatting: run `a:rPr` attributes and fill, the fill inside `p:spPr`, and the width and fill of `a:ln`. Untouched attributes and child elements (such as `a:prstDash`) keep their bytes, and new elements are inserted in ECMA-376 child order. Unknown properties, child structures outside the whitelist, out-of-range values and no-op operations that match the current direct formatting are refused; structures whose safety cannot be proven stay read-only instead of guessing inheritance.
- **Preflight and closed loop**: multi-element changes are preflighted target by target; if any target is unsafe nothing is written. The fingerprint, snapshot and atomic-replacement loop is shared with the text path. The result JSON lists actual property changes per operation in `changes` (`from`/`to`: EMU for geometry, contract units for style; `from` is `null` when no direct formatting existed and `mixed` when runs disagree). `warnings` are automatic geometric hints (new rectangle overlapping other elements, reduced size that may overflow text, edges slightly outside the canvas after EMU rounding) - advisory only; `visual` is always `{"status": "notRun"}` - visual verification has not run until the review page is rebuilt and the slides are inspected one by one, and the write-back must not be treated as passed before that.
- **Not supported**: arbitrary XML path or attribute writes, chart data, SmartArt, animations, media, master/theme rewrites, one-click restyling or auto-layout; do these in PowerPoint/WPS.

## Markdown speaker notes

```markdown
# Speaker notes: Sample report

## How to use these notes
- Lead with the conclusion.

### Page 1｜Cover
**Duration**: 20 s
**Talking points**:
All figures in this example are synthetic.
**Transition**: Now the summary.

### Page 2 | Summary
**Time**: 1 min 30 s
**Talk**:
One line per paragraph.
**Q&A**:
- Q: Where did growth come from? A: New stores.
```

Content before the first page header becomes the instruction overlay. A page header must use three hashes, `Page N` or `第 N 页`, a full-width `｜` or ASCII `|`, then the title. English headers are case-insensitive; spacing after `Page` is optional. Chinese and English pages and fields can be mixed in one file.

| Meaning | Chinese field | English field | English aliases |
|---|---|---|---|
| Duration | `**时长**` | `**Duration**` | `**Time**` |
| Body | `**讲法**` | `**Talking points**` | `**Talking point**`, `**Talk**` |
| Transition | `**过渡**` | `**Transition**` | — |
| Questions | `**可能被问**` | `**Likely questions**` | `**Likely question**`, `**Q&A**`, `**Questions**` |

Fields accept ASCII or full-width colons, case-insensitive English names, and flexible spaces between English words. Text before the first field, or the whole page when no fields exist, remains body text. A duplicate field uses its last value and warns about earlier lines. Unknown fields remain visible body text and produce a warning.

Write questions as `- Q: ... A: ...` or `- 问：...答：...`. A question marker is stripped only at the start. The first recognized answer marker separates the answer. A bare word-ending `A:` is not an answer delimiter. Optional leading `-`, `*`, or `•` is stripped.

Durations accept Chinese minutes/seconds, `min`, `minutes`, `seconds`, and `s`, including mixed components. Recognized components add up; a nonempty duration with no recognized component produces a warning.

Speaker-note page numbers must match the report sequence. A mismatch lists differences and stops; `--lenient` uses report order and leaves missing notes empty. Duplicate pages or malformed headers remain errors even in lenient mode, with a line number, source text, and expected syntax. Avoid page-like level-three headings in ordinary body text.

## Structured annotations

`notes.json` has `version: 1`, `rev`, `updatedAt`, and a `notes` array. New state writes use the CLI or service, not direct file edits. Key fields are:

| Field | Meaning and stable values |
|---|---|
| `id`, `page`, `key`, `title` | Annotation identity, page number, stable page key, original title |
| `target` | `报告` (report), `讲稿` (speaker notes), `报告和讲稿` (both) |
| `text`, `quote`, `quoteFrom` | Original annotation, quotation, and source side |
| `pin` | `{x, y}` percentages from the report's top-left corner |
| `region` | `{x, y, w, h}` percentages for the selected region |
| `anchor` | Text hints about elements under a point or within a region |
| `edit` | `{op: "delete", from: "..."}` or `{op: "replace", from: "...", to: "..."}` |
| `pair` | `{side, text, match}`; side uses the same Chinese values; match is `exact` or `similar` |
| `style` | `{scope}` where scope is `page`, `pin`, or `region`; the target is the report |
| `skills` | Original skill invocation names |
| `status` | `open`, `drafted`, `resolved`, or `held` |
| `resolution` | Original handling explanation, including the initial edit explanation for a draft |
| `at`, `updatedAt`, `resolvedAt`, `resolvedBy`, `resolvedBatch` | Creation, update, and final handling metadata |
| `draftedAt`, `draftedBy`, `draftBatch` | Initial edit metadata |
| `trail` | Append-only stage actions with `at`, `by`, `stage`, `batch`, `action`, `note`; at most 50 entries |
| `orphan` | Original page (DOCX: original paragraph) can no longer be found; confirm before handling |
| `docx` | DOCX reviews only. `{v: 1, kind: quote/pin/region, via: selection/text/point, fp, para: {id, n, digest}, start, end, endPara, run, changed}`: paragraph location with character offsets in Unicode code points; `run` is a hint only; `changed` means the paragraph text changed after a rebuild, so offsets refer to the old version. A `v` newer than the installed copy supports is kept as is (up to 4000 characters), is not used for remapping, and `notes.py show` marks it as unusable for write-back |
| `video` | Video reviews only. `{v: 1, versionId, frame or startFrame/endFrame, fps, timebase: {num,den}, frames, videoWidth, videoHeight, mark?}`: frames count from 0 and ranges are half-open `[start,end)`; fps with the per-frame timebase is the primary clock. `mark` is optional and normalized against the actual decoded picture (`{kind:"point",x,y}` or `{kind:"region",x,y,width,height}`). The location is immutable once written. A newer `v` is kept as is (up to 4000 characters) and `notes.py show` marks it unusable for locating |
| `videoReview` | Protected video-receipt field (cannot be altered via generic `PATCH` or imports). Stores `state` (`pending_review`, `needs_reply`, `needs_relocate`, `missing_evidence`, `failed`, `returned`, or `approved`), `batch`, `receiptId`, `outcome`, `versionId`, `summary`, validated `target` (`frame`, `range`, or `cut` with optional `contextStart`/`contextEnd`), optional `decision` / `decisionBatch` / `decidedAt` / `decidedBy`, `question` / `reply` (`repliedAt`, `repliedBy`) / `relocateReason` / `relocatedReason` / `failure` / `returnReason`, `relocatedFrom`, and per-round `history[]` |

New annotations use either a point or a region. Older annotations can contain both. Legacy `style.region` is migrated on read. Rebuilds use stable keys to remap annotations and mark missing pages as orphaned; in DOCX reviews, annotations with a `docx` location are remapped by paragraph first. DOCX review pages require the `docx` service feature: older services that do not advertise it drop the `docx` field, so the page shows a blocking notice and stops writing until a current service is started and the page reloaded. Video review pages require the `video` feature for the same reason. The Markdown export carries DOCX locations on a `DOCX location: v1 …` line (`DOCX 定位：v1 …` in the Chinese grammar) and video locations as one `Video location: {…}` / `视频定位：{…}` JSON line, restoring both on import. Skill scopes in `skills.json` remain `all`, `报告`, `讲稿`, or `style`.

`notes.jsonl` is an operation log. It includes annotation and submission operations and supports inspection and recovery. It is not an alternate unlocked write interface.

Held annotations use `status: "held"`, a `hold` reason (`分析中` or `结论已变`), and `heldBy` for the related analysis. Revision snapshots include only `open`. `fromAnalysis`, `basis`, and a source annotation's `analysisId` retain analysis links; same-ID updates and imports preserve unrecognized fields. Older importers and pages treat an unknown held status as open. Old services still submit only open annotations. Restart the service, rebuild the page, and refresh after an upgrade.

## Analysis data

`analysis/<analysis-id>/events.jsonl` contains append-only events; its first event carries the schema version. Current state is derived from the log, without batch-history or handling-trail limits on questions and answers. `analysis/counter.json` assigns round numbers unique across the review. `handoff.json` uses shared `submitSeq` / `order` values for revision, review, and analysis submission order, including submissions in the same second.

Analysis, annotations, and batches share `.notes.lock`. Starting an analysis holds the source and removes it from unclaimed snapshots under that lock. An emptied batch becomes `void`. Conclusion drafts stay in analysis events; confirmation adds an open annotation. Stable page keys are mapped again at conversion and confirmation; a deleted or ambiguous page is marked `orphan`.

`GET /api/analysis` returns summaries and queue counts; `?analysis=<id>` adds the full state, `linkedNotes` and current-line round context. Add `&round=N` to read any round in that analysis without switching lines. Reviewer writes use `/api/analysis/start|answer|submit|convert|confirm|release|activate|pause|redecide|update-note|keep-note|delete-note|seal|fork|switch-line|close|reopen|refute` with the existing Host, Origin, JSON content type, review identity, and applicable receiver checks. `start` accepts a source `noteId`, or `focus` with optional `page` and no source annotation. The `analysis` feature declares support; file mode does not provide analysis.

A round's `line` identifies its analysis line. `assumptions` stores stable identities and `confirmed` states (`pending`, `confirmed`, or `rejected`) per line; `refuted` is distinct from rejection. A decision's `assumptions` lists its direct dependencies. `facts` preserves stable identities, original text, sources and optional question references. `analysis-writeback --proposals` accepts the legacy question list or an object containing `proposals`, `assumptions` and `facts`. Adding, splitting, merging and voiding are structure proposals: confirmation changes the tree while historical nodes and decisions remain. See the [analysis guide](analysis.en.md) for fields and handling rules.

Free-text answers retain the original words and create stable options. `park` moves a question out of the frontier; `verify` records a verification request with Boolean `allowExternal` defaulting to `false`. Pausing or switching an analysis changes focus without increasing its baseline revision or cancelling submitted or claimed rounds. `notes.py suggest-analysis` only adds an annotation's `analysisSuggestion`; it does not create an analysis.

`protection` reports whether this analysis has a claimed round. A node's `branch` distinguishes the current branch, a detached branch and a void branch. Changing a decision or requesting an update voids unclaimed rounds on that line; a rejected baseline voids its round too. Still-valid answers carry into a new request on the same line without recreating confirmed entities. Done and void rounds reject further answers; valid answers during a claim do not increase the baseline revision.

A derived annotation's `tracking` controls whether it follows its basis. Invalid bases affect only open annotations or those held for changed conclusions. Claimed/reviewing batches keep their annotations, and resolved statuses remain unchanged. `updateRequests` stores requests and `updates` stores the agent's text drafts. Confirming a round's `U:` item changes the ordinary annotation and appends its old text and basis to `analysisHistory`. A writeback object can include `updates: [{noteId, text, node?}]`; rejecting a draft preserves the original text.

`lines` holds each line's latest node projection; `nodes` remains the current line's projection. Decisions, assumptions, facts and node-option identities are shared across lines. `checkpoints` has stable `cpN` identities, a line, source round, automatic/sealed flags and a snapshot. Snapshots include the focus, nodes, decisions, assumptions, facts, effective conclusions, unresolved questions and parked questions without nesting earlier checkpoints. Sealing an existing checkpoint changes only `sealed`; forking preserves inherited identities.

A snapshot's `pendingProposals` retains unconfirmed structure proposals without creating nodes on a fork. After refutation, a node's `reopened` preserves its old decision, answer, assumption and reason. `needsReview` includes invalid dependencies on the node or its ancestors; the old line's `basedOnRefuted` identifies the assumptions. Refutation is global, while snapshots and frozen contexts retain the judgement recorded at that time.

A writeback can include `deadEnds`, using stable `key` values for option or line proposals, full `reason` text and existing assumption dependencies. `state.deadEnds` assigns stable `eN` identities with `pending`, `confirmed`, `rejected` or `review` status. Refuting a dependency changes the same record to `review`. Round `D:` items use the answer operation for confirmation. The next round is ordered D → U → A → S → Q. Dead-end rejections expose only safe details such as the reason and original assumption text for presentation in the current language.

New rounds freeze complete context on `done` / `void`. Historical reads return `historical: true`, original `items`, `answeredItems`, answers, explanations and `writeback`. Old logs without frozen context retain compatible derived reads. A round's line is separate from the page's current line: background claims, answers, writebacks and automatic checkpoints belong to the round, while annotation validity follows the current line. `closed` rejects answers and state changes; reopening queues a new request. There is no analysis-delete operation.

Neither JSON nor Markdown exports contain analysis events, questions, trees, or round queues. Annotation JSON may retain held states and source/basis references but cannot reconstruct the analysis. JSON backs up annotations and standing skills, not the entire review; preserve the review directory for a complete backup. Markdown keeps its existing grammar and omits analysis links and hold reasons, so imported held annotations are interpreted as open.

## Submissions and stages

`handoff.json` stores `version`, `seq`, `updatedAt`, and `items`. Each batch has its sequence, status, original `userMessage`, compatibility `message`, `target` (`final` or `review`), `allowSubagents`, `fullCheck`, included annotation IDs and pages, standing skills, timestamps, handling summaries, and stage history.

Batch states are `pending` → `claimed` → `done`, with optional `drafted` → `review` → `reviewing` before completion. A `review` target stops at `drafted` until the user requests review or finalizes. New agents use structured options and the original message. Legacy `message` can contain the fixed Chinese full-check requirement; the current CLI handles this compatibility rule independently of locale.

The local API uses `POST /api/handoff`, `/api/handoff/review`, and `/api/handoff/finalize`. A submission accepts `message`, `userMessage`, `target`, `allowSubagents`, and `fullCheck`. Omitting `fullCheck` preserves it when merging a pending batch and otherwise defaults to false. `acceptedFullCheck` confirms what was stored. Review requests retain the accepted options. Use the CLI for agent operations so locking and batch ownership remain enforced.

`POST /api/server/stop` enters the review-scoped stop lifecycle, including for older pages. The body may include `acceptUnconfirmed`: an integer is accepted only when it equals the number of browser storages that still owe a receipt and none of them reconnected in this run. A reconnected page or a changed count accepts nothing. Acceptance is the reviewer's confirmation, not a page save receipt, and it cannot skip a failed receipt, a page that registered again, a missing save protocol, or an unreadable registry. `.annotation-stop.json` privately and atomically persists the stop id, `stopping` / `stopped` / `incomplete` state, per-component confirmations, and hook configuration and process ids. `saveAcceptances` keeps the accepted count, time, and that a reviewer accepted it. It stores counts only, never a page id or origin. New submissions and background work are rejected before save protection, waiter exit, turn cancellation and HTTP shutdown. HTTP is confirmed stopped only after `server_close()` returns. An independent hook must actually exit after its service disappears. `connecting` / `sending` deliveries count as active work; stopping and direct delivery share one dispatch lock so no turn can start after the cancellation snapshot. An explicit start from either the CLI or the overview reopens the review even when it reuses a running service; batches, bindings and the reserved port are unchanged. The `stop-review` feature declares review-scoped stopping.

The `stop-review-status` feature declares the page status protocol. `GET /api/server/stop` requires a matching `X-AE-Review` and returns `{app, reviewId, stop}`. `GET /api/notes` includes the same `stop` snapshot. It contains `reviewId`, `stopId`, `state`, `attempts`, a monotonic `revision`, and component states and reason codes. Add `?wait=<stopId>` to wait for a result during that operation. After confirming saves, the new page sends `POST /api/server/stop` with `waitForExit: true` and `expectedStop: {stopId, attempts}` from the snapshot. If another attempt has already started, the server returns its current snapshot. A successful stop replies after the listener closes and the terminal state is persisted. Older pages can still use the original request. New pages prompt for an update when the service lacks this capability.

Bulk finalization is reserved for reviewer confirmation on the page; there is no Agent or CLI entry. The `finalize-all` service feature advertises support. Older services hide the button and show update, restart and refresh guidance. `GET /api/notes` includes `handoff.finalizable`; `GET /api/handoff` includes top-level `finalizable`. This snapshot is `{count, batches: [{seq, ids}], skipped: [{id, batch, reason}]}`. Only `drafted` annotations in `drafted` or `review` batches are eligible; drafts in `claimed` or `reviewing` batches are skipped.

`POST /api/handoff/finalize-all` accepts JSON `{batches: [{seq, ids}]}` from the confirmed snapshot. Batch numbers must be positive integers; batch numbers and annotation IDs must be unique. An empty list makes no writes. Under the shared `.notes.lock`, the service rereads state and checks batch ownership and annotation status: non-video reviews retain whole-batch atomic behavior (any newly added or omitted draft skips that batch), whereas **video reviews** finalize only the explicitly selected `pending_review` notes that still pass `review_readiness` (recording `decision: "approved"`, `decidedAt`, `decidedBy`, and `history`) while leaving unchecked ready notes `drafted` and listing unready notes in `skipped`. New batches remain outside the confirmation. The response includes `finalizedCount`, `finalizedIds`, batch numbers with approvals in `batches`, `skippedCount`, and `skipped`, and updated `doc` and `handoff`. Reasons are `claimed` (being drafted), `reviewing` (being reviewed), `unavailable` (missing or ineligible batch), `changed` (status or ownership changed), `unconfirmed` (outside this confirmation), and `unready` (video annotation lacks complete receipt evidence or is not in `pending_review`). The page reports actual partial results; cancel sends no write request, and disconnected actions are neither queued nor applied optimistically.

The summary and response fields are additive; older pages can ignore them. Stored formats and the batch state machine stay unchanged. Finalization uses the existing `accepted` annotation trail, `accept` batch stage, `done` status and per-batch logs. Existing endpoints continue serving older pages. The new write endpoint shares Host validation, same-origin Origin, JSON Content-Type and the no-CORS rule.

Source snapshots are stored in `.snapshots/batch-N/base/` when an initial edit is accepted and `draft/` when it finishes. They cover only the report and speaker-notes source paths, retain the latest 30 batches, and share the review's data protections. Processing history retains the latest 200 batches. `notes.py diff` compares pages against those snapshots.

## Stale ledger pruning

`serve.py prune --stale [--list] [--under DIR | --all]` uses one ledger lock to remove stale entries and a read-only ledger snapshot to preview them. The default selects only missing directories under `/tmp/`, `/private/tmp/`, or `/var/folders/` (or `tempfile.gettempdir()`, `%TEMP%`, and `%TMP%` on Windows), including their resolved paths. `--under` selects every stale entry in that directory scope. `--all` selects every stale entry. `--list` does not change the ledger or metadata. An empty `AE_HOME` remains uncreated during a preview. With `--delete-metadata`, the preview checks current service status and skips running reviews.

The overview home sends `POST /api/overview/prune` with `{reviewIds, allStale, deleteMetadata}`. The server applies its `--under` scope and rechecks every target under the ledger lock. `reviewIds` fixes the targets shown in the confirmation. The response contains `removed`, `metadataDeleted`, `metadataPreserved`, `metadataErrors`, and `skipped`. The open-directory action sends `POST /api/overview/reveal` with `{reviewId}`. It accepts only an in-scope id-mismatch entry whose directory still exists. If the file manager cannot launch, exits with a nonzero status, or fails to confirm the open before the timeout, the API returns `500 overview-reveal-failed` and the overview prompts the user to copy the full path and open it manually.

`--delete-metadata` requires `--under` or `--all`. This option and the corresponding overview action remove only archive, receiver binding, delivery, waiting, and stop-state files. They never remove review directories, annotations, or materials. If a directory contains a different valid `reviewId`, the implementation preserves its metadata and reports `owned-by-other-review`. An unreadable, missing, or structurally invalid manifest also preserves metadata. Invalid status structures preserve metadata. A live service skips both metadata deletion and ledger removal.

Before deletion, the implementation pins the directory with a file descriptor and holds `.annotation-metadata.lock`. Manifest and status writers use the same lock. The lock covers final checks, ledger commit, and quarantine cleanup. Selected files move into a private quarantine before the ledger commit. A failure before the commit restores them with no-replace hard links. A conflict preserves both the new file and the quarantined old file and reports the quarantine path. A cleanup failure after the commit returns the quarantine path in `metadataErrors`. The overview provides a full-path copy action and an open-directory action for backup before deletion.

## Stopping a review from the overview

The overview sends `{reviewId, scope}` to `POST /api/overview/stop`. Use the full target review ID and either `workspace` or `all` for `scope`. After the unconfirmed count is shown, a second confirmation may also send `acceptUnconfirmedSaves`. It has the same meaning as `acceptUnconfirmed`, and the count stays in the body. `X-AE-Review` identifies the review hosting the overview. The response `reviewId` identifies the target, and `stop` contains its lifecycle state and component results. Each `GET /api/overview` row also includes a `stop` snapshot from the target's persisted state. `overview-stop` advertises overview stopping and `stop-save-protection` advertises browser save receipts.

Batch stop captures the scope and target review IDs at confirmation. The overview uses the same stop request for each target and keeps the latest batch in the original tab's session storage. A target counts as stopped after its response or persisted snapshot confirms the lifecycle completed.

Target pages register their browser storage context using same-origin JSON `POST /api/server/save-protection`. During a stop, the target service issues a save request with a `stopId` and an attempt token. The page flushes its local queue and returns a receipt for that request. The private `.annotation-save-pages.json` file keeps random registration IDs and loopback origins in the review directory. The target service stays available for retry if a registered page is unreachable or reports a failed save.

Pages report queued operations with `changed: true` and receive a page-specific `changeToken`. After a successful flush with empty queues and no failed changes, the page returns its latest token in `drained`. This settles only that page's changes. Stopping still requires a separate receipt. Pages report operations that could not enter shared storage with `pageOnly: true`. Their registrations survive a restart and other tabs cannot confirm those operations.

Scoped confirmation uses `saveDecision` with a `kind` of `history` or `silent`, a positive integer `count` and the stop snapshot's `revision`. For offline cleanup, the private registry keeps a digest of the stop ID and eligible storage contexts in `historyOffer` to recheck the next confirmation.

## Markdown exchange and JSON backup

The Markdown export begins with `<!-- annotation-everything export v1 lang=en -->` or `lang=zh-CN`. The declared language selects the grammar in either interface. Unmarked legacy Chinese Markdown remains readable. Unsupported versions, languages, and unrecognized text produce errors rather than a guessed empty import. Old tools require an upgrade to read the new English format.

```markdown
<!-- annotation-everything export v1 lang=en -->
# Annotations · Sample review

## Page 2 | Summary
1. [Report · Pin 1 (x 38.8%, y 59.8%)] Change +12% to "YoY +12%"
   > Quote (Report): +12%
2. [Script] [Drafted] Shorten this sentence.
   Draft note: Shortened without changing the figures.
```

Markdown preserves page numbers and titles, targets, content, quotations, marks, edits, pairs, style, skills, status and visible handling explanations, plus standing skills. It does **not** preserve IDs, stable page keys, timestamps, processing trails, or batches. JSON carries the complete annotation structure and review identity. The visible Markdown body is authoritative when edited; there is no hidden snapshot overriding it.

Three legacy grammar limits also apply to English exports: body lines that look like metadata can be read as metadata; blank body lines and trailing newlines are discarded; a body starting with a status marker such as `[Resolved] ` or `[Drafted] ` is interpreted as that status. Multiline quotations fold into one line. Delete/replace operations retain the historical fixed Chinese forms (`删除引用的这段文字` and `改为：...`) for compatibility. Prefer JSON when exact structure or unconstrained text must survive. JSON backs up annotations and standing skills; it is not an archive of analysis events, submission history, or source snapshots. Preserve the complete review directory to retain those records.

```bash
python3 "$S/notes.py" export "$R" --lang en --all --out annotations.md
python3 "$S/notes.py" export "$R" --format json --all --out annotations.json
python3 "$S/notes.py" import "$R" annotations.md --locale zh-CN
```

Imports deduplicate annotations and check JSON review identity. A mismatched identity requires the matching target review or the user's confirmed `--force`. Original text, names, and v1 protocol values remain unchanged in either language.
