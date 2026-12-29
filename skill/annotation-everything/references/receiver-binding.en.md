# Receiver binding and transfer

[简体中文](receiver-binding.zh-CN.md)

Read this page before configuring a receiver or changing its harness or session. “Connected to local service” means annotations can be saved. A separate indicator shows the receiver harness, a short session ID and its state. Hover to check the full ID; the submission dialog repeats the destination. `--by` is a processing signature, not a session identity.

## Configure the receiving session

Run `wakeup.py status REVIEW_DIR` first (`python3 "$S/wakeup.py"` on POSIX, `python "$S\wakeup.py"` in Windows PowerShell). Check that any existing binding belongs to this session; never copy another session's saved ID and use it as your own.

- **Event delivery on verified platforms**: only when the host supports a verified local event IPC (macOS Codex desktop; unavailable in Windows Phase 1, where `bind` returns `desktop-ipc-unavailable`), follow [Agent mechanisms](agent-mechanisms.en.md#event-delivery-flow-verified-platforms-only). Run `wakeup.py bind` using the current `CODEX_THREAD_ID` or the confirmed current chat ID. Keep event delivery and actual chat acknowledgement; do not start a claiming `wait`.
- **Waiting or active claiming**: use the current harness's stable session ID. If the host provides none, generate one random ID for this session and keep it for subsequent operations; use a new ID in a new session. A service PID, `--by` signature or temporary waiter process is not a session identity.

```bash
# POSIX (bash / zsh)
python3 "$S/wakeup.py" bind REVIEW_DIR --adapter wait --harness "<HARNESS>" --session CURRENT_SESSION_ID
python3 "$S/serve.py" REVIEW_DIR
python3 "$S/notes.py" ensure-wait REVIEW_DIR --harness "<HARNESS>" --session CURRENT_SESSION_ID
```

```powershell
# Windows PowerShell
python "$S\wakeup.py" bind REVIEW_DIR --adapter wait --harness "<HARNESS>" --session CURRENT_SESSION_ID
python "$S\serve.py" REVIEW_DIR
python "$S\notes.py" ensure-wait REVIEW_DIR --harness "<HARNESS>" --session CURRENT_SESSION_ID
```

Every time the review service is started or continued (running `serve.py`, including resuming a service that is already running), the agent runs `ensure-wait` in the bound session right away, without waiting for the user to ask, and runs it again after finishing each batch or round. Run it as a background task when the host supports completion notifications. It returns at once when a live waiter exists; otherwise it becomes the claiming `wait` (with `--events analysis`). See [Listener restore](#listener-restore) below.

If the host reclaims background processes across turns/sandboxes or lacks completion notifications, ask the user to run `serve.py` in a persistent terminal and explain clearly when they must keep the session open or return to chat to trigger `notes.py claim` or a bounded `ensure-wait --timeout 30`; never promise automatic wake-up of an arbitrary idle or closed chat.

`claim`, `resolve`, `reopen`, `review` and `done` also accept `--harness` / `--session`. The current process's `AE_HARNESS` / `AE_SESSION_ID` can supply them instead; explicit arguments take precedence. When neither is provided, only a known `CODEX_THREAD_ID` identifies a Codex session. Missing or mismatched identity returns exit code 2 without claiming or updating the batch. The receiving session coordinates permitted workers under the existing protocol. A separate session can take over review after drafting finishes and an explicit transfer is made.

After creating or changing a binding, restart this review service, refresh the page and check the harness and session. Submission is refused if the service needs a restart or the dialog's binding is stale. Annotations remain available; check the receiver and submit again. The page never silently forwards to a new session. Unbound legacy reviews retain saving, exports and legacy CLI compatibility, with an explicit “No receiver bound” indicator. Session claim protection applies once a receiver is bound.

## States and transfer

- **Waiting**: a live claiming waiter belongs to the bound session. Read-only `--no-claim` does not indicate a receiver. Stopping the waiter changes the state to “Receiving unavailable” and retains the binding. Only an older service that still reports idle shows “Not waiting”.
- **Processing**: the in-progress batch has a takeover receipt that matches this binding.
- **Takeover unconfirmed**: the batch is claimed, or the desktop accepted delivery, and the bound session has not written a takeover receipt. The submission is kept.
- **Receiving unavailable**: a wait binding has no live listener, or the desktop connection was refused. A submission that is still open is kept.
- **Event receiver bound**: Codex desktop event delivery is configured. Connecting, sending, desktop acceptance and actual chat receipt remain separate; lack of a waiter does not mean offline.
- **Unknown receiver / binding error / service disconnected**: the current receiver cannot be confirmed. Upgrade, check the binding or restore the service as indicated; do not guess another harness.

After the user explicitly chooses a new receiver, add `--replace` to its `bind` command. To switch to Codex desktop, use its event binding procedure for the target chat. Use `wakeup.py unbind REVIEW_DIR` to unbind. Finish and `done` any claimed drafting or reviewing batches first; transfer and unbinding are refused while they are active. Unclaimed batches remain available. Old waiters exit after detecting the binding change and never take it back automatically. Finally restart this review service and refresh the page.

## Takeover receipt

A claim only marks the batch in progress. The page shows “Processing” after the bound session writes a takeover receipt for this stage. Drafting and review are confirmed separately: after a review claim, run `confirm` again before processing.

On a wait binding, after `wait`, `claim`, or `ensure-wait` exits 0, run this in the same session before processing:

```bash
python3 "$S/notes.py" confirm REVIEW_DIR --harness "<HARNESS>" --session CURRENT_SESSION_ID
```

In Windows PowerShell, use `python` instead of `python3`. The command reprints that batch's brief. It does not claim again and does not change the claim time. Running it again for the same stage still names that batch. Exit codes: 0 wrote the receipt or this binding already confirmed it; 2 the identity does not match, the binding is not a wait adapter, or the receipt is incomplete or conflicts with the current review, session, batch or stage; 3 no batch is claimed; 4 the review is stopped; 5 more than one batch is in progress, so add `--seq N`. `--json` prints the result on stdout.

When a waiter claimed a batch and then exited with nobody reading its output, continue that batch with `confirm`. Do not `claim` it again. After the user stops the review, it stays stopped: `confirm` and `ensure-wait` both exit 4 until an explicit start. After a rebind, the old session cannot confirm or claim.

Desktop events do not run `confirm`. The bound chat runs the `wakeup.py ack` command in the message for the next event; `received` is that batch's takeover receipt. Accepted delivery still shows takeover unconfirmed. When the connection is refused, the submission is kept, the bound chat runs `wakeup.py bind`, and the page shows receiving unavailable.

After the batch reaches drafted (stop for review) or `done`, run `ensure-wait` once more before ending the turn when the host has background completion notifications. A new submission that arrives during processing stays queued, is claimed in order, is not claimed twice, and does not pass a stop the reviewer requested at drafted. On a host without background notifications, tell the user to return to this chat. A batch with no takeover receipt shows as takeover unconfirmed.

## Listener restore

The bound session's agent restores the listener itself: after every start or continue of the review service, it runs the command below in the bound session (the fixed step in "Configure the receiving session" above). The server never starts `wait`: a waiter started by the service cannot wake the session and would claim later submissions into output nobody reads. `serve.py` also reports on stderr whether the bound session has a live waiter (classified from the binding itself, not the server's environment); the reported command carries the binding's identity and runs as printed:

```bash
python3 "$S/notes.py" ensure-wait REVIEW_DIR --harness "<HARNESS>" --session CURRENT_SESSION_ID
```

`ensure-wait` returns at once when a live waiter exists. Otherwise the current process takes over as the claiming `wait` with `--events analysis` at every stage and prints the claimed batch, review request or analysis round to the calling session. `--timeout`, `--interval` and `--by` work as in `wait`. It has no `--stage`: the listener always receives all submissions. Run it as a background task in a host that supports background notification to get the wake-up; without that support, use a persistent terminal, `claim` or a bounded `ensure-wait --timeout 30` as described above.

When the bound session has ended and a new session takes over, the new session's identity differs from the binding, so `ensure-wait` returns 2 (`binding-mismatch`) and takes nothing over. After the user explicitly chooses the new receiver, rebind with `bind --replace` as described above, restart the service, then run `ensure-wait`.

The listener is the claiming `wait` that receives all submissions: `--events analysis` at stage any, which is what `ensure-wait` starts. It holds this binding's listener lock (`.annotation-listener.<binding>.lock` in the review directory) for its whole run and writes its pid into the lock file while it holds it. The OS releases the lock when the process exits, even when it is killed, and a reused pid cannot hold it. Proof of life is the lock holder, or a private wait mark whose bindingId, harness and session id match the binding, whose `expiresAt` has not passed and whose process is running. A pid file, a successful launch or an online service does not count. Status checks try the lock in shared mode, so they never conflict with each other; only the listener's exclusive hold counts. A check that stalls while it holds the lock (for example, a stopped process) only delays `ensure-wait`: it keeps trying for up to 2 seconds and then returns 7 instead of reporting alive.

- **Alive**: a fresh mark, or the listener lock is held and the holder's own mark has not expired. When the holder has just taken the lock and not yet written its mark, or is on its way out and has dropped it, `ensure-wait` waits up to 0.2 seconds: it takes over if the lock is released and otherwise reports alive. Never duplicated.
- **Unresponsive**: the listener lock is still held but the holder's own mark has expired (the process may be suspended). It is not replaced, to avoid a duplicate waiter; the holder's pid is reported. Check and end that process, then run `ensure-wait`. Expired marks left by other processes do not affect this verdict.
- **Stale**: the mark has expired and its pid is in use, but no process holds the listener lock (for example a reused pid). `ensure-wait` ignores expired marks and takes over. Keep the registration of a live process so that stopping a review or locking the vault can still account for it.
- **Exited**: only marks of exited processes remain; `ensure-wait` removes them. Taken over.
- **Missing**: no mark. Taken over.
- A stopped review is not taken over. Only an explicit start or continue resumes it.
- An unbound or invalid binding, or a caller identity that differs from the binding, is not taken over and only reports the reason. Codex desktop event receivers need no waiter.
- Claimed or in-progress batches and analysis rounds are not preempted, and nothing is taken over while they run.
- When several `ensure-wait` commands run at once, only one becomes the waiter; the others report alive and return.
- A claiming `wait` that takes only batches (no `--events analysis`) or a single stage is not the listener. It receives some submissions and the page still shows "Waiting", but `ensure-wait` starts a waiter that receives all submissions, and the start report says so. The `limited` field of every `ensure-wait` JSON result (printed to stderr on a takeover) and the start report list their pids, also while a listener is alive. They still claim batches. If the current host process did not start them (for example, background tasks left by an old host process), end them after checking: a batch they claim never reaches this session.
- Without a takeover it prints one JSON result. Exit codes: 10 a live waiter exists, 11 event delivery, 2 unbound, invalid or mismatched binding, 4 stopped, 5 in progress, 6 unresponsive, 7 the listener lock cannot be opened or locked, or stays busy for 2 seconds with no listener holding it (`lock-failed`, with the cause in `reason`; never reported as alive). After a takeover the exit codes are those of `wait` (0 received, 3 timed out). Only 0 means work was received.
- With exit code 10, `pids` in the JSON lists the waiters taken as alive; it is empty only when the lock holder recorded no pid. They are normally background tasks this session started earlier and need no handling. If the current host process did not start them (for example, the session was resumed in a new host process and its old background tasks kept running), their output cannot reach this session: after checking, end those processes and run `ensure-wait` again. When `limited` is not empty, check those waiters as described above.
- With exit code 7, check `reason` and the review directory and lock file permissions. Retry a busy dispatch or listener lock later and report persistent contention. Leave shared services, delivery workers and processes of uncertain ownership running.
- `legacy` lists older all-stage waits with unknown coverage, even alongside a new listener. If only these waits are present, the command exits with 8 (`legacy-waiter`). Match `pids` to background tasks in the original session. Once confirmed, end that session’s old wait in the host and run `ensure-wait` again. Report unclear ownership and leave the process alone.
- When batches or analysis rounds are waiting to be received at start or continue, the report says so; `ensure-wait` receives them first. While a batch is in progress, the report says to run `ensure-wait` after it is finished.
- The `listener` field of `serve.py status` gives `state`, `listener` (the liveness verdict) and `batch` (`none` / `pending` / `in-progress`), checked in the same order as `ensure-wait`.
- A review service started from the overview home does not show this stderr report. The review page and the overview add "Waiter exited", "Wait mark expired", or "Waiter unresponsive" after "Receiving unavailable". "Takeover unconfirmed" can include the same detail. Both states include an executable recovery step. An older service that still reports idle adds that detail after "Not waiting". When the review continues in the bound session, the agent runs `ensure-wait`; a claimed batch without a receipt runs `confirm` first.
- Takeover through a real host's background notification depends on the host and has not been verified in the sandbox.

## Private reviews in the vault

A private review stores its receiver binding inside its in-vault review directory. While the vault is unlocked, binding, status checks, claiming, waiting, and review-ID lookup work the same as ordinary reviews. While the vault is locked, `wakeup.py` and `notes.py` return exit code 2 with `vault-locked` (“The vault is locked. Ask the reviewer to unlock it.”) for private review paths, and unknown review IDs append “If the review is in the vault, ask the reviewer to unlock it first.” Stop immediately and wait for the reviewer to unlock the vault; **never ask for, record, or enter the password, and never attempt to unlock the vault yourself**. Locking stops running private reviews and their waiters while keeping receiver bindings; if the session still holds an active claimed batch, locking reports “Could not lock the vault” and keeps the vault unlocked until the work finishes with `done` and the reviewer locks again. The binding stays valid when a review moves into or out of the vault, so do not bind again; the dedicated port and paths change, so restart the waiter by review ID.
