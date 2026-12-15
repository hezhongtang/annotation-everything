# Takeover-receipt acceptance (#251)

2026-12-15. This record covers the automated state machine only. This environment has no idle Codex desktop chat and no background completion notification that can wake a bound session between turns, so it does not include a real-host run of three consecutive idle submissions.

## Covered by automation

The tests use synthetic reviews only. `tests/test_session_receipt.py` covers:

- After a waiter claims a batch and before the bound session runs `confirm`, the state is takeover unconfirmed. After `confirm` it is processing, and the batch is not claimed a second time.
- Another session, a stopped review, no claimed batch, several in-progress batches without `--seq`, and a receipt that belongs to another binding are each refused.
- A wait binding with no live listener is receiving unavailable, and the recovery command is `ensure-wait`.
- A refused desktop connection keeps the submission, shows receiving unavailable, and recovers by binding again. Accepted delivery is not processing before `ack`. It is processing only after `ack` and a claim.
- Three batches are claimed in order. `--final` is refused while the batch stops for review. A submission that arrives during processing stays queued. A later review request is still taken in the original order.
- After a later review claim and before `confirm` runs again, the state is takeover unconfirmed. It is processing only after that confirm. Confirming the same stage again counts as already confirmed. The drafting receipt stays separate.
- After the waiter is killed, `confirm` continues the same batch. The next `ensure-wait` becomes the listener, and a second run reports that listener alive.
- A stop stays stopped. Confirmation works only after an explicit start. After a rebind, the old session cannot claim or confirm.

Page and overview copy is checked by the node probe in `tests/test_review_listener.py`: takeover unconfirmed, receiving unavailable, listener detail, desktop recovery steps, and a healthy desktop event line that is not replaced by a failed delivery.

## Not verified

- On a real host with background notifications, three consecutive submissions while the chat is idle: automatic wake-up, a unique claim, the session actually taking over, the required wrap-up, and resumed receiving.
- On a real host with desktop events, the page for a refused connection and for accepted delivery. Automation uses a synthetic binding and a refused-connection error, and does not connect to a real desktop.
- Automatic recovery by the original bound session's host notification after a waiter exits. Automation checks only the result of a later `confirm` and one `ensure-wait`.
- Live-region announcements on the review page and the overview in a browser. The node probe runs the same functions from the page script and does not open a browser.

## Out of scope

Not every host has to wake a session automatically. On a host without background notifications, the bound session tells the user to return to that chat. Unauthorized scheduled tasks, a substitute session, global configuration edits, and a claim loop whose output nobody reads are not a takeover receipt.
