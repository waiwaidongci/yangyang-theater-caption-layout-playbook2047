"""Batch revision-impact review for the usher desk.

The review is initiated through the same operator dispatch as the caption
readback entry ``find-caption-control-playbook``.  Every original question
number is re-read with the existing :mod:`service.domain.index` path, so the
review never invents a parallel retrieval.

A whole batch is evaluated under one pinned published edition (``edition``,
``generation``) and one current reader permission epoch (``profile_epoch``).
The batch artifact is stored once per batch identifier and refreshed in
place: rerunning the same batch never inserts another review, while a failed
refresh rolls the transaction back and leaves the last successful report
untouched.  Original question numbers remain the only lookup key.
"""
import json

from ..codec import encode, payload_hash
from ..errors import ServiceError
from . import audiences, index, releases

BATCH_LIMIT = 96
RATIO_DIGITS = 6

# Stable reason codes carried on individual items; they never carry text.
REASON_UNKNOWN_NUMBER = "question_file_unknown"
REASON_PERMISSION = "permission_unavailable"
REASON_CHANNEL = "channel_denied"
REASON_WITHDRAWN = "copy_withdrawn"
REASON_READBACK = "readback_unavailable"
REASON_PIN = "batch_pin_mismatch"


def configure(db):
    db.execute("""CREATE TABLE IF NOT EXISTS revision_review_batches (
        batch TEXT PRIMARY KEY,
        shelf TEXT NOT NULL REFERENCES live_shelf(id),
        actor TEXT NOT NULL,
        channel TEXT NOT NULL,
        numbers_digest TEXT NOT NULL,
        numbers TEXT NOT NULL,
        pin_edition TEXT,
        pin_generation INTEGER NOT NULL,
        pin_epoch INTEGER NOT NULL,
        report TEXT NOT NULL,
        revision INTEGER NOT NULL DEFAULT 1,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    )""")


def _numbers(raw):
    if not isinstance(raw, list) or not 1 <= len(raw) <= BATCH_LIMIT:
        raise ValueError(f"Provide one to {BATCH_LIMIT} original question numbers")
    numbers, seen = [], set()
    for value in raw:
        number = releases.key(value)
        if number in seen:
            raise ValueError("Duplicate question number in review batch")
        seen.add(number)
        numbers.append(number)
    return numbers


def _rate(count, total):
    ratio = round(count / total, RATIO_DIGITS) if total else 0.0
    return {"count": count, "total": total, "ratio": ratio,
            "percent": round(ratio * 100, 2)}


def _pin(db, shelf_name, actor, channel):
    """Resolve the single edition/epoch pin shared by every batch item."""
    shelf = releases.head(db, shelf_name)
    reader = audiences.require(db, shelf, actor, channel)
    return shelf, reader


def _answer_turn(db, file_row, turn, cache):
    """Re-run the existing caption readback for one saved question turn."""
    key = (file_row["id"], turn)
    if key not in cache:
        row = db.execute("SELECT * FROM saved_questions WHERE file=? AND turn=?",
                         (file_row["id"], releases.integer(turn, 1))).fetchone()
        if row is None:
            raise ServiceError(404, "question_unknown", "Question number is unavailable")
        saved = dict(row)
        request = {"shelf": file_row["shelf"], "actor": file_row["actor"],
                   "channel": file_row["channel"],
                   "query": json.loads(saved["request"])}
        cache[key] = (saved, index.answer(db, request))
    return cache[key]


def _receipt_view(copy_row, current, pin):
    """Read one reissue receipt and test it against the live readback."""
    proof_matches = current["proof"] == copy_row["proof"]
    issuable_now = bool(current["decision"]["issuable"])
    pin_matches = (current["edition"] == pin["edition"]
                   and current["profile_epoch"] == pin["epoch"]
                   and current["generation"] == pin["generation"])
    valid = (copy_row["status"] == "issued" and proof_matches and issuable_now
             and pin_matches)
    return {
        "copy": copy_row["id"],
        "turn": copy_row["turn"],
        "status": copy_row["status"],
        "receipt": payload_hash({"copy": copy_row["id"], "proof": copy_row["proof"]}),
        "proof_matches": proof_matches,
        "issuable_now": issuable_now,
        "pin_matches": pin_matches,
        "valid": valid,
    }


def _review_item(db, shelf, pin, reader, number, position, cache):
    """Reconcile one original number with its receipts and current path."""
    item = {
        "position": position,
        "number": number,
        "file": number,
        "found": False,
        "edition": pin["edition"],
        "generation": pin["generation"],
        "profile_epoch": pin["epoch"],
        "turn": None,
        "receipts": [],
        "receipt_count": 0,
        "issued_receipt_count": 0,
        "pending_receipt_count": 0,
        "withdrawn_receipt_count": 0,
        "valid_receipt_count": 0,
        "complete": False,
        "issuable": False,
        "text_returned": False,
        "reissue_needed": False,
        "blocked_reasons": [],
    }
    row = db.execute("SELECT * FROM question_files WHERE id=?", (number,)).fetchone()
    # Numbers are the original lookup key; foreign/unknown numbers are
    # accounted per item instead of leaking or aborting the whole batch.
    if row is None or row["actor"] != reader.actor:
        item["reason"] = REASON_UNKNOWN_NUMBER
        item["blocked_reasons"].append(REASON_UNKNOWN_NUMBER)
        return item
    file_row = dict(row)
    item["found"] = True
    item["shelf"] = file_row["shelf"]
    item["channel"] = file_row["channel"]

    try:
        audiences.require(db, shelf, file_row["actor"], file_row["channel"])
    except ServiceError as exc:
        item["reason"] = exc.code if exc.code in {"profile_unavailable", "channel_denied"} else REASON_PERMISSION
        item["blocked_reasons"].append(
            REASON_CHANNEL if exc.code == "channel_denied" else REASON_PERMISSION)
        return item

    copies = db.execute("SELECT * FROM evidence_copies WHERE file=? ORDER BY rowid",
                        (number,)).fetchall()
    withdrawn = False
    latest_current = None
    for copy_row in copies:
        try:
            _, current = _answer_turn(db, file_row, copy_row["turn"], cache)
        except ServiceError as exc:
            item["reason"] = exc.code
            item["blocked_reasons"].append(REASON_READBACK)
            return item
        view = _receipt_view(dict(copy_row), current, pin)
        item["receipts"].append(view)
        item["receipt_count"] += 1
        if view["status"] == "issued":
            item["issued_receipt_count"] += 1
        elif view["status"] == "pending":
            item["pending_receipt_count"] += 1
        elif view["status"] == "withdrawn":
            item["withdrawn_receipt_count"] += 1
            withdrawn = True
        if view["valid"]:
            item["valid_receipt_count"] += 1

    latest_turn = file_row["last_turn"]
    item["turn"] = latest_turn
    try:
        _, latest_current = _answer_turn(db, file_row, latest_turn, cache)
    except ServiceError as exc:
        item["reason"] = exc.code
        item["blocked_reasons"].append(REASON_READBACK)
        return item

    pin_ok = (latest_current["edition"] == pin["edition"]
              and latest_current["profile_epoch"] == pin["epoch"]
              and latest_current["generation"] == pin["generation"])
    if not pin_ok:
        item["blocked_reasons"].append(REASON_PIN)

    # A withdrawn voucher or a broken batch pin forbids returning guide text
    # and removes the ticket from the still-issuable count.
    text_allowed = pin_ok and not withdrawn and not item["blocked_reasons"]
    decision = latest_current["decision"]
    complete = bool(decision.get("state") == "self_service_path" and decision.get("issuable"))
    item["complete"] = text_allowed and complete
    item["issuable"] = text_allowed and bool(decision.get("issuable"))
    item["text_returned"] = text_allowed
    item["current_proof"] = latest_current["proof"]
    item["current_edition"] = latest_current["edition"]
    item["current_profile_epoch"] = latest_current["profile_epoch"]

    if withdrawn:
        item["reason"] = REASON_WITHDRAWN
        item["blocked_reasons"].append(REASON_WITHDRAWN)
    elif not pin_ok:
        item["reason"] = REASON_PIN
    if text_allowed:
        # Exact ordered audience path and reader-bound provenance come from
        # the existing readback entry; blocked items never carry these keys.
        item["decision"] = decision
        item["citations"] = latest_current["citations"]

    has_fresh_receipt = any(
        view["valid"] and view["turn"] == latest_turn for view in item["receipts"])
    item["reissue_needed"] = item["issuable"] and not has_fresh_receipt
    return item


def _aggregate(numbers, items):
    total = len(numbers)
    receipt_rows = sum(item["receipt_count"] for item in items)
    issued_rows = sum(item["issued_receipt_count"] for item in items)
    pending_rows = sum(item["pending_receipt_count"] for item in items)
    withdrawn_rows = sum(item["withdrawn_receipt_count"] for item in items)
    valid_receipts = sum(item["valid_receipt_count"] for item in items)
    complete = sum(1 for item in items if item["complete"])
    issuable = sum(1 for item in items if item["issuable"])
    text_returned = sum(1 for item in items if item["text_returned"])
    unknown = sum(1 for item in items if not item["found"])
    permission_blocked = sum(
        1 for item in items if REASON_PERMISSION in item["blocked_reasons"]
        or REASON_CHANNEL in item["blocked_reasons"])
    withdrawn_blocked = sum(
        1 for item in items if REASON_WITHDRAWN in item["blocked_reasons"])
    reissue_needed = sum(1 for item in items if item["reissue_needed"])
    return {
        "requested": total,
        "accounted": len(items),
        "found": total - unknown,
        "unknown_numbers": unknown,
        "text_returned": text_returned,
        "complete_paths": complete,
        "issuable": issuable,
        "permission_blocked": permission_blocked,
        "withdrawn_blocked": withdrawn_blocked,
        "reissue_needed": reissue_needed,
        "receipts": {
            "rows": receipt_rows,
            "issued": issued_rows,
            "pending": pending_rows,
            "withdrawn": withdrawn_rows,
            "valid": valid_receipts,
            "stale_issued": issued_rows - valid_receipts,
        },
    }


def _ratios(summary):
    total = summary["requested"]
    receipts = summary["receipts"]["rows"]
    return {
        "complete_path": _rate(summary["complete_paths"], total),
        "issuable": _rate(summary["issuable"], total),
        "text_returned": _rate(summary["text_returned"], total),
        "reissue_needed": _rate(summary["reissue_needed"], total),
        "valid_receipt": _rate(summary["receipts"]["valid"], receipts),
        "issued_receipt": _rate(summary["receipts"]["issued"], receipts),
        "withdrawn_receipt": _rate(summary["receipts"]["withdrawn"], receipts),
    }


def review_impact(db, data):
    releases.fields(data, ("shelf", "actor", "channel", "batch", "numbers"))
    shelf_name = releases.key(data["shelf"])
    actor = releases.key(data["actor"])
    channel = releases.key(data["channel"])
    batch = releases.key(data["batch"])
    numbers = _numbers(data["numbers"])
    numbers_digest = payload_hash(numbers)

    shelf, reader = _pin(db, shelf_name, actor, channel)
    pin = {"shelf_id": shelf["id"], "edition": shelf["active"],
           "generation": shelf["generation"], "epoch": reader.epoch,
           "clock": shelf["clock"]}

    previous = db.execute("SELECT * FROM revision_review_batches WHERE batch=?",
                          (batch,)).fetchone()
    if previous is not None:
        same_scope = (previous["shelf"] == shelf["id"] and previous["actor"] == actor
                      and previous["channel"] == channel
                      and previous["numbers_digest"] == numbers_digest)
        if not same_scope:
            raise ServiceError(409, "review_batch_conflict",
                               "Batch identifier was already used for another review scope")

    cache = {}
    items = [_review_item(db, shelf, pin, reader, number, position, cache)
             for position, number in enumerate(numbers, 1)]
    summary = _aggregate(numbers, items)
    ratios = _ratios(summary)

    # Cross-check the per-ticket accumulation against the raw receipt table so
    # the aggregate reissue volume can never drift from the ticket results.
    placeholders = ",".join("?" for _ in numbers)
    table_rows = db.execute(
        f"SELECT COUNT(*) AS n FROM evidence_copies WHERE file IN ({placeholders})",
        numbers).fetchone()["n"]
    table_issued = db.execute(
        f"SELECT COUNT(*) AS n FROM evidence_copies WHERE file IN ({placeholders}) "
        "AND status='issued'", numbers).fetchone()["n"]
    reconciliation = {
        "items": len(items),
        "receipts_summed_from_items": summary["receipts"]["rows"],
        "receipts_in_table": table_rows,
        "issued_summed_from_items": summary["receipts"]["issued"],
        "issued_in_table": table_issued,
        "matches": (summary["receipts"]["rows"] == table_rows
                    and summary["receipts"]["issued"] == table_issued
                    and summary["accounted"] == summary["requested"]),
    }

    revision = (previous["revision"] if previous else 0) + 1
    report = {
        "review_id": batch,
        "batch": batch,
        "revision": revision,
        "shelf": shelf["id"],
        "actor": actor,
        "channel": channel,
        "edition": pin["edition"],
        "generation": pin["generation"],
        "profile_epoch": pin["epoch"],
        "clock": pin["clock"],
        "numbers": numbers,
        "total": len(numbers),
        "items": items,
        "summary": summary,
        "ratios": ratios,
        "reconciliation": reconciliation,
    }
    db.execute("""
        INSERT INTO revision_review_batches(
            batch, shelf, actor, channel, numbers_digest, numbers,
            pin_edition, pin_generation, pin_epoch, report, revision)
        VALUES(?,?,?,?,?,?,?,?,?,?,1)
        ON CONFLICT(batch) DO UPDATE SET
            shelf=excluded.shelf, actor=excluded.actor, channel=excluded.channel,
            numbers_digest=excluded.numbers_digest, numbers=excluded.numbers,
            pin_edition=excluded.pin_edition, pin_generation=excluded.pin_generation,
            pin_epoch=excluded.pin_epoch, report=excluded.report,
            revision=revision_review_batches.revision + 1,
            updated_at=CURRENT_TIMESTAMP
    """, (batch, shelf["id"], actor, channel, numbers_digest, encode(numbers),
          pin["edition"], pin["generation"], pin["epoch"], encode(report)))
    report["rerun"] = previous is not None
    return report


def get_review(db, data):
    """Read the last successfully retained report for one batch."""
    releases.fields(data, ("shelf", "actor", "channel", "batch"))
    shelf, reader = _pin(db, data["shelf"], releases.key(data["actor"]),
                         releases.key(data["channel"]))
    batch = releases.key(data["batch"])
    row = db.execute("SELECT * FROM revision_review_batches WHERE batch=?",
                     (batch,)).fetchone()
    if row is None or row["shelf"] != shelf["id"] or row["actor"] != reader.actor:
        raise ServiceError(404, "review_batch_unknown", "Review batch is unavailable")
    return {
        "review": json.loads(row["report"]),
        "batch": batch,
        "revision": row["revision"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "current_pin": {
            "edition": shelf["active"],
            "generation": shelf["generation"],
            "profile_epoch": reader.epoch,
            "clock": shelf["clock"],
        },
    }
