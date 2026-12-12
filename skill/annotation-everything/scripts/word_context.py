"""Exchange explicitly selected Word material through the review's bound receiver."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import sys

import notes_store as store
import review_stop
import wakeup
import word_revisions

API = "/api/word/"
REQUEST_FIELDS = {
    API + "submit": {"submitId", "paragraphs", "message"},
    API + "ack": {"batch"},
    API + "list": set(),
    API + "withdraw": {"id"},
    API + "recall": {"batch"},
}
MAX_BYTES = 256 * 1024
SELECTION_PREVIEW = 80
# Keep the default stable so a retry can recover a batch created by an older pane.
DEFAULT_MESSAGE = "请根据所选 Word 原文、改后文字及讨论返回建议。保留需核对的修订。"


class ContextError(ValueError):
    pass


def require(ok, message="invalid-word-context"):
    if not ok:
        raise ContextError(message)


def keys(value, fields):
    return isinstance(value, dict) and set(value) == set(fields.split())


def string(value, limit=20_000):
    return isinstance(value, str) and len(value) <= limit


def validate_threads(threads):
    require(isinstance(threads, list) and len(threads) <= 100)
    for thread in threads:
        require(keys(thread, "id authorName creationDate content range resolved replies"))
        require(type(thread["resolved"]) is bool and keys(thread["range"], "text") and string(thread["range"]["text"]))
        require(isinstance(thread["replies"], list) and len(thread["replies"]) <= 100)
        for entry in [thread, *thread["replies"]]:
            require(
                string(entry["id"], 512)
                and bool(entry["id"])
                and string(entry["authorName"], 512)
                and (entry["creationDate"] is None or string(entry["creationDate"], 128))
                and string(entry["content"])
            )
        require(all(keys(reply, "id authorName creationDate content") for reply in thread["replies"]))


def validate_paragraphs(paragraphs):
    require(isinstance(paragraphs, list) and 1 <= len(paragraphs) <= 32)
    seen = set()
    for p in paragraphs:
        fields = "n digest original current revisions threads"
        require(keys(p, fields) or keys(p, fields + " paraId"))
        if p.get("paraId") is not None:
            require(isinstance(p["paraId"], str) and re.fullmatch("[0-9A-F]{8}", p["paraId"]))
        require(type(p["n"]) is int and p["n"] >= 0 and p["n"] not in seen)
        seen.add(p["n"])
        require(string(p["digest"], 64) and re.fullmatch("[0-9a-f]{64}", p["digest"]))
        require(string(p["original"]) and string(p["current"]))
        require(isinstance(p["revisions"], list) and len(p["revisions"]) <= 200)
        for change in p["revisions"]:
            require(keys(change, "type author date text verified"))
            require(all(string(change[k], 512) for k in ("type", "author", "date")))
            require(string(change["text"]) and type(change["verified"]) is bool)
            require(change["verified"] or not change["text"])
        validate_threads(p["threads"])
        require(p["original"] or p["current"] or p["revisions"] or p["threads"])


def submit(review, receiver_id, fingerprint, paragraphs, submit_id, authorize, document_key=None, *, message=""):
    require(receiver_id and string(submit_id, 64) and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", submit_id))
    require(string(message, store.MAX_MSG), "invalid-word-message")
    validate_paragraphs(paragraphs)
    snap = {"bindingId": receiver_id, "fingerprint": fingerprint, "paragraphs": paragraphs}
    if document_key is not None:
        snap["documentKey"] = document_key
    _, item, _ = store.handoff_submit(
        review,
        message if message.strip() else DEFAULT_MESSAGE,
        by="word",
        authorize=authorize,
        submit_id=submit_id,
        word_submission=snap,
    )
    require(item["status"] != "void", "word-batch-recalled")
    return item["seq"]


def find_batch(doc, seq):
    item = next((b for b in doc["items"] if b["seq"] == seq and "wordSubmission" in b), None)
    require(item, "no-word-batch")
    return item


def acknowledge(binding, document_key, seq):
    require(type(seq) is int, "no-word-batch")
    with store.locked(binding.review):
        binding.authorize_receiver()
        doc = store.handoff_load(binding.review)
        batch = find_batch(doc, seq)
        snap = batch["wordSubmission"]
        require(
            snap.get("bindingId") == binding.receiver_id
            and snap.get("documentKey") == document_key
            and snap.get("fingerprint") == binding.fingerprint,
            "word-receipt-changed",
        )
        require(batch["status"] != "void", "word-batch-recalled")
        if batch.pop("wordAwaitingReceipt", False):
            store._handoff_commit(binding.review, doc, {"op": "word-ack", "seq": seq})


def parse_receipt(receipt):
    """Accept the legacy suggestion array or {summary?, suggestions?} with at least one of them."""
    if isinstance(receipt, list):
        return "", receipt
    require(
        isinstance(receipt, dict) and receipt and set(receipt) <= {"summary", "suggestions"}, "invalid-word-receipt"
    )
    summary = receipt.get("summary", "")
    require(string(summary, store.MAX_MSG) and ("summary" not in receipt or summary.strip()), "invalid-word-summary")
    suggestions = receipt.get("suggestions", [])
    require(isinstance(suggestions, list), "invalid-word-suggestions")
    return summary.strip(), suggestions


def return_suggestions(review, seq, receipt, harness=None, session=None):
    import vault

    if vault.contains_path(Path(review)):
        raise vault.VaultError("private-word")
    summary, suggestions = parse_receipt(receipt)
    require(type(seq) is int and len(suggestions) <= 100, "invalid-word-suggestions")
    with store.locked(review):
        review_stop.assert_accepts_work(review)
        doc = store.handoff_load(review)
        batch = find_batch(doc, seq)
        snap = batch["wordSubmission"]
        wakeup.assert_claim_owner(review, harness, session, expected_binding=snap["bindingId"])
        if batch.get("wordReceipt") == receipt:
            return batch["wordSuggestions"]
        require(batch["status"] == "claimed" and "wordReceipt" not in batch, "word-batch-not-claimed")
        selected = {p["n"]: p for p in snap["paragraphs"]}
        entries = []
        for i, entry in enumerate(suggestions):
            require(keys(entry, "n from to reason") or keys(entry, "n from to reason edge"), "invalid-word-suggestion")
            require(type(entry["n"]) is int and entry["n"] in selected)
            p = selected[entry["n"]]
            require(all(string(entry[k]) for k in ("from", "to", "reason")) and entry["reason"].strip())
            require(entry["from"] != entry["to"])
            if entry["from"]:
                require(entry["from"] in p["current"] and "edge" not in entry, "outside-word-selection")
            else:
                require(entry.get("edge") in ("Start", "End") and p["current"], "word-insertion-needs-anchor")
            entries.append(
                {
                    **entry,
                    "id": f"word-{seq}-{i + 1}",
                    "sourceBatch": seq,
                    "status": "pending",
                    "digest": p["digest"],
                    "paraId": p.get("paraId"),
                    "fp": snap["fingerprint"],
                    "selection": p["current"],
                }
            )
        batch.update(wordSuggestions=entries, wordReceipt=receipt)
        by = wakeup.caller_identity(harness, session)["harness"]
        store._finish(batch, None, doc["items"], by=by, summary=store.fix_text(summary))
        store._handoff_commit(review, doc, {"op": "word-return", "seq": seq, "count": len(entries)})
        return entries


def withdraw(review, item_id, authorize):
    with store.locked(review):
        authorize()
        word_revisions.ensure_withdrawable(review, item_id)
        doc = store.handoff_load(review)
        for batch in doc["items"]:
            for item in batch.get("wordSuggestions", []):
                if item["id"] == item_id:
                    if item["status"] != "withdrawn":
                        item["status"] = "withdrawn"
                        store._handoff_commit(review, doc, {"op": "word-withdraw", "seq": batch["seq"], "id": item_id})
                    return
        raise ContextError("no-word-suggestion")


def recall(review, seq, authorize):
    require(type(seq) is int, "no-word-batch")
    with store.locked(review):
        authorize()
        doc = store.handoff_load(review)
        batch = find_batch(doc, seq)
        if batch["status"] != "void":
            require(batch["status"] == "pending", "word-batch-already-received")
            batch.pop("wordAwaitingReceipt", None)
            batch.update(status="void", withdrawnAt=store.now_iso())
            store._handoff_commit(review, doc, {"op": "word-recall", "seq": seq})
        return [key for key in [batch.get("submitId"), *batch.get("wordRetryIds", [])] if key]


def _unique_offset(text, quote):
    start = text.find(quote)
    return start if quote and start >= 0 and start == text.rfind(quote) else None


def suggestions(binding, batches=None):
    # paragraph_locations exposes paraId only if it is unique in the entire saved document.
    by_id = {loc["paraId"]: n for n, loc in binding.locations.items() if "paraId" in loc}
    result = []
    if batches is None:
        batches = store.handoff_load(binding.review)["items"]
    for batch in batches:
        document_key = batch.get("wordSubmission", {}).get("documentKey")
        for item in batch.get("wordSuggestions", []):
            if item["status"] == "withdrawn":
                continue
            rebuilt = item["fp"] != binding.fingerprint
            n = by_id.get(item.get("paraId")) if rebuilt else item["n"]
            location = binding.locations.get(n, {})
            paragraph = binding.paragraphs[n].text if location else ""
            digest_matches = hashlib.sha256(paragraph.encode()).hexdigest() == item["digest"]
            needle = item["from"] or item["selection"]
            view = {**item, **location, "n": n if n is not None else item["n"], "paragraph": paragraph}
            if (rebuilt and not document_key) or (document_key and document_key != binding.canonical_document_key):
                view["writeRestriction"] = "无法确认建议来自同一文档，请重新提交。"
            elif not item.get("paraId") or item["paraId"] != location.get("paraId"):
                view["writeRestriction"] = "无法核对提交的选区与原文的段落标识，请在 Word 原页处理。"
            elif binding.restrictions.get(n, set()) - {"revision"}:
                view["writeRestriction"] = "原段落包含不支持的结构，请在 Word 原页处理。"
            elif rebuilt:
                selection_start = _unique_offset(paragraph, item["selection"])
                if not digest_matches or selection_start is None:
                    view["writeRestriction"] = "重建后无法核对原段落及提交的选区，请重新提交。"
                else:
                    # Keep the submitted snapshot intact. Use today's coordinates and fingerprint for this write.
                    view["fp"] = binding.fingerprint
                    within_selection = _unique_offset(item["selection"], needle)
                    if within_selection is not None:
                        start = selection_start + within_selection
                        view["sourceOffset"] = len(paragraph[:start].encode("utf-16-le")) // 2
            if (
                "writeRestriction" in view
                or not digest_matches
                or ("sourceOffset" not in view and _unique_offset(paragraph, needle) is None)
            ):
                view["status"] = "needs-relocation"
            result.append(view)
    return result


def batch_cards(items, document_key):
    """Cards for Word batches sent from this document, newest first. Recalled batches are left out.

    Batches from before the document key was recorded came from this review's only registered DOCX."""
    cards = []
    for batch in reversed(items):
        snap = batch.get("wordSubmission")
        if not snap or batch["status"] == "void" or snap.get("documentKey", document_key) != document_key:
            continue
        message = store.handoff_user_message(batch)
        cards.append(
            {
                "seq": batch["seq"],
                "at": batch.get("at", ""),
                "status": batch["status"],
                "userMessage": "" if message == DEFAULT_MESSAGE else message,
                "summary": batch.get("summary", ""),
                "returned": "wordReceipt" in batch,
                "suggestionCount": len(batch.get("wordSuggestions", [])),
                "selection": [{"n": p["n"], "text": p["current"][:SELECTION_PREVIEW]} for p in snap["paragraphs"]],
            }
        )
    return cards


def handle(binding, path, body):
    if path == API + "submit":
        seq = submit(
            binding.review,
            binding.receiver_id,
            binding.fingerprint,
            body["paragraphs"],
            body["submitId"],
            binding.authorize_receiver,
            binding.canonical_document_key,
            message=body["message"],
        )
        active = wakeup.load_binding(binding.review)
        delivery = "waiting"
        if active and active["adapter"] == "codex-desktop":
            try:
                delivery = wakeup.deliver(binding.review, "handoff", seq, expected_binding=binding.receiver_id)["state"]
            except (ValueError, OSError):
                delivery = "unconfirmed"
        return {"batch": seq, "delivery": delivery}
    if path == API + "ack":
        acknowledge(binding, binding.canonical_document_key, body["batch"])
        return {}
    receipt = {}
    if path == API + "recall":
        receipt["recalledSubmitIds"] = recall(binding.review, body["batch"], binding.authorize_receiver)
    if path == API + "withdraw":
        withdraw(binding.review, body["id"], binding.authorize_receiver)
    items = store.handoff_load(binding.review)["items"]
    return {
        **receipt,
        "suggestions": binding.suggestions(word_batches=items),
        "revisionOperations": word_revisions.operations(binding),
        "batches": batch_cards(items, binding.canonical_document_key),
        "browserBatches": sum("wordSubmission" not in b and b["status"] != "void" for b in items),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["return"])
    parser.add_argument("review", type=Path)
    parser.add_argument("--batch", type=int, required=True)
    parser.add_argument(
        "--input",
        type=Path,
        required=True,
        help='{"summary": TEXT, "suggestions": [{n, from, to, reason}]} with either key, or a legacy array; '
        "insertion adds edge",
    )
    parser.add_argument("--harness")
    parser.add_argument("--session")
    args = parser.parse_args(argv)
    try:
        import i18n
        import vault

        if vault.contains_path(args.review):
            raise vault.VaultError("private-word")
        with args.input.open("rb") as source:
            data = source.read(MAX_BYTES + 1)
        require(len(data) <= MAX_BYTES)
        receipt = json.loads(data)
        entries = return_suggestions(args.review, args.batch, receipt, args.harness, args.session)
        result = {"batch": args.batch, "suggestions": [e["id"] for e in entries]}
        if summary := parse_receipt(receipt)[0]:
            result["summary"] = summary
        print(json.dumps(result))
        return 0
    except vault.VaultError as exc:
        lang = i18n.cli_locale(None)
        print(f"{exc.code}: {i18n.Translator(lang)(f'vault.err.{exc.code}')}", file=sys.stderr)
        return 2
    except (ValueError, OSError, TypeError, KeyError, RecursionError) as exc:
        print(str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
