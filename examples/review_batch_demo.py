#!/usr/bin/env python3
"""Pre-show rehearsal: 96 question tickets, twelve correction rounds.

Seeds a fresh store through the same ``Application.dispatch`` entry used by
the CLI (``python3 -m service review-caption-revision-impact``) and the HTTP
API (``POST /v1/actions/review-caption-revision-impact``), then runs the
revision-impact review and prints the reconciled receipts, complete paths and
ratios together with the wall-clock latency.

The seed deliberately mixes four ticket populations:

* 60 tickets already re-issued against the final edition (one stale original
  receipt plus one valid replacement receipt);
* 24 tickets whose original receipts are stale but whose current path is
  complete (they need replacement cards);
* 8 tickets whose receipts were withdrawn (original text must be withheld);
* 4 tickets whose firmware window no longer matches any guide step.

Usage:

    python3 examples/review_batch_demo.py
    python3 examples/review_batch_demo.py --db state/review-demo.sqlite3
"""
import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from service.application import Application  # noqa: E402
from service.domain import workflow  # noqa: E402

SHELF = "review-stage"
ACTOR = "usher-desk-1"
CHANNEL = "usher-desk"
BATCH = "evening-impact-batch-96"
NUMBERS = [f"counter-question-{i:02d}" for i in range(1, 97)]
QUERY = {"words": "字幕 语言 遥控器", "venue": "dawn-studio", "screen": "seat-lcd7",
         "control": "remote", "stage": "changing-language", "locale": "zh-cn",
         "languages": ["en"], "firmware": 26}


def guide_row(document, step, instruction):
    return {"operation": "upsert", "scope": "published", "starts": 10, "until": 100000,
            "document": document,
            "record": {"heading": f"{step} 说明", "quotation": instruction,
                       "venue": "dawn-studio", "screen": "seat-lcd7", "control": "remote",
                       "stage": "changing-language", "locale": "zh-cn",
                       "phase": [20, 45], "step": step,
                       "instruction": instruction, "track": "evening-guide"}}


def seed(app):
    call = lambda action, data: app.dispatch(action, data)[0]
    call("open-evidence-shelf", {"shelf": SHELF, "clock": 10})
    call("register-audience", {
        "shelf": SHELF, "actor": ACTOR, "expected_epoch": 0, "expires": 100000,
        "role": "coordinator", "channels": [CHANNEL], "scopes": ["published"]})
    call("stage-caption-guide-layouts", {
        "shelf": SHELF, "edition": "base-edition", "expected_generation": 0,
        "rows": [guide_row("bulletin-open", "open", "按遥控器的字幕键。"),
                 guide_row("bulletin-select", "select", "用方向键选语言。"),
                 guide_row("bulletin-confirm", "confirm", "按中间确认键保存。")]})
    call("publish-caption-guide-layouts",
         {"shelf": SHELF, "edition": "base-edition", "expected_generation": 0})
    generation = 1

    for index, number in enumerate(NUMBERS, 1):
        query = dict(QUERY)
        if index >= 93:
            query["firmware"] = 199
        call("open-caption-layout-file", {"shelf": SHELF, "actor": ACTOR,
                                          "channel": CHANNEL, "file": number, "query": query})
        if index >= 93:
            continue
        copy = f"receipt-{index:02d}"
        call("prepare-evidence-copy", {"file": number, "actor": ACTOR, "copy": copy, "turn": 1})
        call("issue-evidence-copy", {"file": number, "actor": ACTOR, "copy": copy})

    for round_number in range(1, 13):
        edition = f"correction-round-{round_number:02d}"
        wording = f"使用屏幕侧键确认（第{round_number}轮更正）。"
        call("stage-caption-guide-layouts", {
            "shelf": SHELF, "edition": edition, "expected_generation": generation,
            "rows": [guide_row("bulletin-confirm", "confirm", wording)]})
        call("publish-caption-guide-layouts",
             {"shelf": SHELF, "edition": edition, "expected_generation": generation})
        generation += 1

    for index, number in enumerate(NUMBERS[:60], 1):
        call("refine-evidence-question", {"file": number, "actor": ACTOR,
                                           "expected_turn": 1, "change": {"firmware": 26}})
        fresh = f"receipt-{index:02d}-r2"
        call("prepare-evidence-copy", {"file": number, "actor": ACTOR, "copy": fresh, "turn": 2})
        call("issue-evidence-copy", {"file": number, "actor": ACTOR, "copy": fresh})

    for index in range(85, 93):
        call("withdraw-evidence-copy",
             {"file": NUMBERS[index - 1], "actor": ACTOR, "copy": f"receipt-{index:02d}"})
    return generation


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", default="state/review-demo.sqlite3")
    args = parser.parse_args(argv)
    db_path = Path(args.db)
    if db_path.exists():
        db_path.unlink()
    app = Application(db_path, workflow.configure, workflow.ACTIONS, workflow.REPLAY_ACTIONS)

    seeded_generation = seed(app)
    payload = {"shelf": SHELF, "actor": ACTOR, "channel": CHANNEL,
               "batch": BATCH, "numbers": NUMBERS}

    started = time.perf_counter()
    report = app.dispatch("review-caption-revision-impact", payload)[0]
    elapsed_ms = (time.perf_counter() - started) * 1000

    # A rerun must reuse the single batch review instead of creating another.
    rerun = app.dispatch("review-caption-revision-impact", payload)[0]

    summary = report["summary"]
    print(json.dumps({
        "seeded_generation": seeded_generation,
        "latency_ms": round(elapsed_ms, 2),
        "within_5_seconds": elapsed_ms < 5000,
        "pin": {k: report[k] for k in ("edition", "generation", "profile_epoch", "clock")},
        "revision_first": report["revision"],
        "revision_rerun": rerun["revision"],
        "rerun_flag": rerun["rerun"],
        "summary": summary,
        "ratios": report["ratios"],
        "reconciliation": report["reconciliation"],
        "sample_complete": {
            "number": "counter-question-01",
            "path": next(i["decision"]["instructions"] for i in report["items"]
                         if i["number"] == "counter-question-01"),
        },
        "sample_stale_needs_reissue": {
            "number": "counter-question-61",
            "issuable": next(i["issuable"] for i in report["items"]
                             if i["number"] == "counter-question-61"),
            "reissue_needed": next(i["reissue_needed"] for i in report["items"]
                                   if i["number"] == "counter-question-61"),
        },
        "sample_withdrawn": {
            "number": "counter-question-85",
            "text_returned": next(i["text_returned"] for i in report["items"]
                                  if i["number"] == "counter-question-85"),
            "blocked_reasons": next(i["blocked_reasons"] for i in report["items"]
                                     if i["number"] == "counter-question-85"),
        },
    }, ensure_ascii=False, indent=2))

    full_report_path = db_path.with_suffix(".review.json")
    full_report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2),
                                encoding="utf-8")
    print(f"full per-ticket report written to {full_report_path}", file=sys.stderr)

    ok = (elapsed_ms < 5000 and report["reconciliation"]["matches"]
          and report["summary"]["receipts"]["valid"] == 60
          and report["summary"]["reissue_needed"] == 24
          and rerun["revision"] == 2)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
