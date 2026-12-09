"""Revision-impact batch review over the original question numbers."""
from http.client import HTTPConnection
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from threading import Thread
import unittest

from service.application import Application
from service.domain import workflow
from service.errors import ServiceError
from service.http_api import ApiServer
from tests.test_cycle import EvidenceCase


SHELF = "review-stage"
ACTOR = "usher-desk-1"
CHANNEL = "usher-desk"
BATCH = "evening-impact-batch-96"
VENUE = "dawn-studio"
SCREEN = "seat-lcd7"
LOCALE = "zh-cn"
QUERY = {"words": "字幕 语言 遥控器", "venue": VENUE, "screen": SCREEN,
         "control": "remote", "stage": "changing-language", "locale": LOCALE,
         "languages": ["en"], "firmware": 26}
MISSING_FIRMWARE = 199

NUMBERS = [f"counter-question-{index:02d}" for index in range(1, 97)]
# 01..60 fresh replacement receipts after twelve correction rounds;
# 61..84 only hold the original stale receipts and need reissue;
# 85..92 receipts were withdrawn; 93..96 have no matching guide path.
FRESH_GROUP = set(NUMBERS[:60])
STALE_GROUP = set(NUMBERS[60:84])
WITHDRAWN_GROUP = set(NUMBERS[84:92])
INCOMPLETE_GROUP = set(NUMBERS[92:])


def guide_row(document, step, instruction, phase=(20, 45)):
    return {"operation": "upsert", "scope": "published", "starts": 10, "until": 100000,
            "document": document,
            "record": {"heading": f"{step} 说明", "quotation": instruction,
                       "venue": VENUE, "screen": SCREEN, "control": "remote",
                       "stage": "changing-language", "locale": LOCALE,
                       "phase": [phase[0], phase[1]], "step": step,
                       "instruction": instruction, "track": "evening-guide"}}


class ReviewBatchTests(EvidenceCase):
    def review_payload(self, numbers=None, batch=BATCH, actor=ACTOR, channel=CHANNEL):
        return {"shelf": SHELF, "actor": actor, "channel": channel,
                "batch": batch, "numbers": NUMBERS if numbers is None else numbers}

    def seed_ninety_six(self, rounds=12):
        """Build 96 tickets, 92 issued receipts and twelve correction rounds."""
        self.call("open-evidence-shelf", {"shelf": SHELF, "clock": 10})
        self.call("register-audience", {
            "shelf": SHELF, "actor": ACTOR, "expected_epoch": 0, "expires": 100000,
            "role": "coordinator", "channels": [CHANNEL], "scopes": ["published"],
            "sponsor": "none"})
        staged = self.call("stage-caption-guide-layouts", {
            "shelf": SHELF, "edition": "base-edition", "expected_generation": 0,
            "rows": [guide_row("bulletin-open", "open", "按遥控器的字幕键。"),
                     guide_row("bulletin-select", "select", "用方向键选语言。"),
                     guide_row("bulletin-confirm", "confirm", "按中间确认键保存。")]})
        self.assertEqual(staged["accepted"], 3)
        self.assertEqual(self.call("publish-caption-guide-layouts", {
            "shelf": SHELF, "edition": "base-edition", "expected_generation": 0})["generation"], 1)
        generation = 1

        for index, number in enumerate(NUMBERS, 1):
            query = dict(QUERY)
            if number in INCOMPLETE_GROUP:
                query["firmware"] = MISSING_FIRMWARE
            opened = self.call("open-caption-layout-file", {
                "shelf": SHELF, "actor": ACTOR, "channel": CHANNEL,
                "file": number, "query": query})
            self.assertEqual(opened["turn"], 1)
            if number in INCOMPLETE_GROUP:
                self.assertFalse(opened["decision"]["issuable"])
                continue
            copy = f"receipt-{index:02d}"
            self.assertEqual(self.call("prepare-evidence-copy", {
                "file": number, "actor": ACTOR, "copy": copy, "turn": 1})["status"], "pending")
            issued = self.call("issue-evidence-copy", {"file": number, "actor": ACTOR, "copy": copy})
            self.assertEqual(issued["status"], "issued")

        for round_number in range(1, rounds + 1):
            edition = f"correction-round-{round_number:02d}"
            wording = f"使用屏幕侧键确认（第{round_number}轮更正）。"
            staged = self.call("stage-caption-guide-layouts", {
                "shelf": SHELF, "edition": edition, "expected_generation": generation,
                "rows": [guide_row("bulletin-confirm", "confirm", wording)]})
            self.assertEqual(staged["accepted"], 1)
            published = self.call("publish-caption-guide-layouts", {
                "shelf": SHELF, "edition": edition, "expected_generation": generation})
            self.assertEqual(published["generation"], generation + 1)
            generation += 1

        # The first sixty tickets already took a fresh verified turn and a
        # replacement receipt against the final edition.
        for index, number in enumerate(NUMBERS[:60], 1):
            self.assertEqual(self.call("refine-evidence-question", {
                "file": number, "actor": ACTOR, "expected_turn": 1,
                "change": {"firmware": QUERY["firmware"]}})["turn"], 2)
            fresh_copy = f"receipt-{index:02d}-r2"
            self.assertEqual(self.call("prepare-evidence-copy", {
                "file": number, "actor": ACTOR, "copy": fresh_copy, "turn": 2})["status"], "pending")
            self.assertEqual(self.call("issue-evidence-copy", {
                "file": number, "actor": ACTOR, "copy": fresh_copy})["status"], "issued")

        # Eight vouchers are withdrawn before the review.
        for index, number in enumerate(NUMBERS[84:92], 85):
            result = self.call("withdraw-evidence-copy",
                               {"file": number, "actor": ACTOR, "copy": f"receipt-{index:02d}"})
            self.assertTrue(result["changed"])
        return generation

    def batch_row(self, batch=BATCH):
        with self.app.storage.connection() as db:
            return db.execute("SELECT * FROM revision_review_batches WHERE batch=?",
                              (batch,)).fetchone()

    def test_ninety_six_batch_reconciles_receipts_paths_and_ratios_within_5s(self):
        generation = self.seed_ninety_six()
        self.assertEqual(generation, 13)

        started = time.perf_counter()
        report = self.call("review-caption-revision-impact", self.review_payload())
        elapsed = time.perf_counter() - started
        self.assertLess(elapsed, 5.0, f"batch review took {elapsed:.3f}s")

        # One edition and one permission epoch for the whole batch.
        self.assertEqual(report["edition"], "correction-round-12")
        self.assertEqual(report["generation"], 13)
        self.assertEqual(report["profile_epoch"], 1)
        self.assertEqual(report["clock"], 10)
        self.assertEqual(report["total"], 96)
        self.assertEqual([item["number"] for item in report["items"]], NUMBERS)
        self.assertTrue(all(item["edition"] == report["edition"]
                            and item["profile_epoch"] == report["profile_epoch"]
                            for item in report["items"]))

        summary = report["summary"]
        self.assertEqual(summary["requested"], 96)
        self.assertEqual(summary["accounted"], 96)
        self.assertEqual(summary["found"], 96)
        self.assertEqual(summary["unknown_numbers"], 0)
        self.assertEqual(summary["complete_paths"], 84)
        self.assertEqual(summary["issuable"], 84)
        self.assertEqual(summary["text_returned"], 88)
        self.assertEqual(summary["withdrawn_blocked"], 8)
        self.assertEqual(summary["permission_blocked"], 0)
        self.assertEqual(summary["reissue_needed"], 24)
        self.assertEqual(summary["receipts"], {
            "rows": 152, "issued": 144, "pending": 0, "withdrawn": 8,
            "valid": 60, "stale_issued": 84})

        ratios = report["ratios"]
        self.assertEqual(ratios["complete_path"]["ratio"], 0.875)
        self.assertEqual(ratios["complete_path"]["percent"], 87.5)
        self.assertEqual(ratios["issuable"]["ratio"], 0.875)
        self.assertEqual(ratios["reissue_needed"], {"count": 24, "total": 96,
                                                    "ratio": 0.25, "percent": 25.0})
        self.assertEqual(ratios["valid_receipt"]["count"], 60)
        self.assertEqual(ratios["valid_receipt"]["total"], 152)
        self.assertAlmostEqual(ratios["valid_receipt"]["ratio"], 60 / 152, places=6)
        self.assertEqual(ratios["withdrawn_receipt"]["count"], 8)
        self.assertEqual(ratios["withdrawn_receipt"]["total"], 152)
        self.assertTrue(report["reconciliation"]["matches"])

        by_number = {item["number"]: item for item in report["items"]}
        # Fresh-group tickets carry both the stale original and the valid
        # replacement receipt, and return the current complete path text.
        first = by_number["counter-question-01"]
        self.assertEqual(first["turn"], 2)
        self.assertEqual([view["copy"] for view in first["receipts"]],
                         ["receipt-01", "receipt-01-r2"])
        self.assertEqual([view["valid"] for view in first["receipts"]], [False, True])
        self.assertTrue(first["complete"] and first["issuable"] and first["text_returned"])
        confirm = next(step for step in first["decision"]["instructions"]
                       if step["step"] == "confirm")
        self.assertEqual(confirm["instruction"], "使用屏幕侧键确认（第12轮更正）。")
        self.assertTrue(first["citations"])
        self.assertFalse(first["reissue_needed"])

        # Stale-group tickets get the new complete path but must换发.
        stale = by_number["counter-question-61"]
        self.assertEqual(stale["turn"], 1)
        self.assertEqual(len(stale["receipts"]), 1)
        self.assertFalse(stale["receipts"][0]["valid"])
        self.assertTrue(stale["complete"] and stale["issuable"])
        self.assertTrue(stale["reissue_needed"])
        self.assertEqual(stale["decision"]["state"], "self_service_path")

        # Withdrawn receipts: no original text and not counted issuable.
        for number in sorted(WITHDRAWN_GROUP):
            blocked = by_number[number]
            self.assertFalse(blocked["text_returned"])
            self.assertFalse(blocked["issuable"])
            self.assertFalse(blocked["complete"])
            self.assertIn("copy_withdrawn", blocked["blocked_reasons"])
            self.assertNotIn("decision", blocked)
            self.assertNotIn("citations", blocked)
            self.assertEqual(blocked["receipts"][0]["status"], "withdrawn")
        serialized = json.dumps(report, ensure_ascii=False)
        self.assertNotIn("使用屏幕侧键确认（第12轮更正）。",
                         json.dumps([by_number[n] for n in WITHDRAWN_GROUP], ensure_ascii=False))

        # Incomplete-group tickets have no path and no receipts.
        for number in sorted(INCOMPLETE_GROUP):
            item = by_number[number]
            self.assertFalse(item["complete"])
            self.assertFalse(item["issuable"])
            self.assertEqual(item["receipts"], [])
            self.assertEqual(item["decision"]["state"], "evidence_unavailable")

        row = self.batch_row()
        self.assertIsNotNone(row)
        self.assertEqual(row["revision"], 1)
        self.assertEqual(json.loads(row["numbers"]), NUMBERS)

    def test_same_batch_rerun_updates_one_review_and_failed_rerun_keeps_last_report(self):
        self.seed_ninety_six(rounds=12)
        first = self.call("review-caption-revision-impact", self.review_payload())
        self.assertFalse(first["rerun"])
        self.assertEqual(first["revision"], 1)

        second = self.call("review-caption-revision-impact", self.review_payload())
        self.assertTrue(second["rerun"])
        self.assertEqual(second["revision"], 2)
        with self.app.storage.connection() as db:
            self.assertEqual(db.execute(
                "SELECT COUNT(*) AS n FROM revision_review_batches WHERE batch=?",
                (BATCH,)).fetchone()["n"], 1)

        # A further correction round moves the whole batch to the new edition.
        generation = 13
        wording = "使用屏幕侧键确认（第13轮更正）。"
        self.call("stage-caption-guide-layouts", {
            "shelf": SHELF, "edition": "correction-round-13",
            "expected_generation": generation,
            "rows": [guide_row("bulletin-confirm", "confirm", wording)]})
        self.call("publish-caption-guide-layouts", {
            "shelf": SHELF, "edition": "correction-round-13",
            "expected_generation": generation})
        third = self.call("review-caption-revision-impact", self.review_payload())
        self.assertEqual(third["revision"], 3)
        self.assertEqual(third["edition"], "correction-round-13")
        self.assertEqual(third["generation"], 14)
        by_number = {item["number"]: item for item in third["items"]}
        confirm = next(step for step in by_number["counter-question-61"]["decision"]["instructions"]
                       if step["step"] == "confirm")
        self.assertEqual(confirm["instruction"], wording)
        self.assertEqual(self.batch_row()["revision"], 3)

        # Reusing the batch id with another member set is a conflict.
        self.expect_error("review-caption-revision-impact",
                          self.review_payload(numbers=NUMBERS[:-1]),
                          409, "review_batch_conflict")
        self.assertEqual(self.batch_row()["revision"], 3)

        # Current permission dies: the rerun is refused and writes nothing,
        # so the previous successful report stays as the retained artifact.
        self.call("revoke-audience", {"shelf": SHELF, "actor": ACTOR, "expected_epoch": 1})
        self.expect_error("review-caption-revision-impact", self.review_payload(),
                          403, "profile_unavailable")
        retained = self.batch_row()
        self.assertEqual(retained["revision"], 3)
        self.assertIn("correction-round-13", retained["report"])
        self.assertNotIn('"rerun"', retained["report"])

        # The retained report itself is also gated by current permission.
        self.expect_error("get-caption-revision-review",
                          {"shelf": SHELF, "actor": ACTOR, "channel": CHANNEL, "batch": BATCH},
                          403, "profile_unavailable")

        # Restoring access opens the last good report; its pin is the old epoch.
        self.call("register-audience", {
            "shelf": SHELF, "actor": ACTOR, "expected_epoch": 2, "expires": 100000,
            "role": "coordinator", "channels": [CHANNEL], "scopes": ["published"]})
        retained_view = self.call("get-caption-revision-review",
                                  {"shelf": SHELF, "actor": ACTOR, "channel": CHANNEL,
                                   "batch": BATCH})
        self.assertEqual(retained_view["revision"], 3)
        self.assertEqual(retained_view["review"]["edition"], "correction-round-13")
        self.assertEqual(retained_view["review"]["profile_epoch"], 1)
        self.assertEqual(retained_view["current_pin"]["profile_epoch"], 3)

        # A fresh rerun under the new epoch invalidates every old proof and
        # therefore every old receipt, driving the full replacement count.
        refreshed = self.call("review-caption-revision-impact", self.review_payload())
        self.assertEqual(refreshed["revision"], 4)
        self.assertEqual(refreshed["profile_epoch"], 3)
        self.assertEqual(refreshed["summary"]["receipts"]["valid"], 0)
        self.assertEqual(refreshed["summary"]["reissue_needed"], 84)
        self.assertTrue(refreshed["reconciliation"]["matches"])

    def test_small_fixture_withdrawal_withholds_text_and_zeroes_issuable(self):
        self.seed()  # morning-edition, lead-reader / audience-help, receipt-12
        self.open_file()
        handoff = self.sample["handoff"]
        self.call("prepare-evidence-copy", handoff | {"turn": 1})
        self.assertEqual(self.call("issue-evidence-copy", handoff)["status"], "issued")
        self.assertEqual(self.call("withdraw-evidence-copy", handoff)["status"], "withdrawn")

        payload = {"shelf": self.sample["request"]["shelf"],
                    "actor": self.sample["request"]["actor"],
                    "channel": self.sample["request"]["channel"],
                    "batch": "single-ticket-review", "numbers": ["counter-question-12"]}
        report = self.call("review-caption-revision-impact", payload)
        self.assertEqual(report["edition"], "morning-edition")
        item = report["items"][0]
        self.assertEqual(item["number"], "counter-question-12")
        self.assertFalse(item["text_returned"])
        self.assertFalse(item["issuable"])
        self.assertIn("copy_withdrawn", item["blocked_reasons"])
        self.assertNotIn("decision", item)
        self.assertEqual(report["summary"]["issuable"], 0)
        self.assertEqual(report["ratios"]["issuable"]["ratio"], 0.0)
        self.assertEqual(report["summary"]["receipts"]["withdrawn"], 1)
        self.assertTrue(report["reconciliation"]["matches"])
        self.assertNotIn("按中间确认键保存。", json.dumps(report, ensure_ascii=False))

        # Rerun after revoking the reader fails closed and keeps the report.
        self.call("revoke-audience", {"shelf": "reading-room", "actor": "lead-reader",
                                      "expected_epoch": 1})
        self.expect_error("review-caption-revision-impact", payload, 403, "profile_unavailable")
        row = self.batch_row("single-ticket-review")
        self.assertIsNotNone(row)
        self.assertEqual(row["revision"], 1)
        self.expect_error("get-caption-revision-review",
                          {k: payload[k] for k in ("shelf", "actor", "channel", "batch")},
                          403, "profile_unavailable")

    def test_unknown_numbers_are_accounted_per_item(self):
        self.seed()
        self.open_file()
        payload = {"shelf": "reading-room", "actor": "lead-reader",
                   "channel": "audience-help", "batch": "mixed-numbers",
                   "numbers": ["counter-question-12", "counter-question-99"]}
        report = self.call("review-caption-revision-impact", payload)
        self.assertEqual([item["found"] for item in report["items"]], [True, False])
        self.assertEqual(report["summary"]["accounted"], 2)
        self.assertEqual(report["summary"]["unknown_numbers"], 1)
        self.assertEqual(report["ratios"]["issuable"]["total"], 2)
        self.assertTrue(report["reconciliation"]["matches"])

    def test_batch_input_validation(self):
        base = {"shelf": "reading-room", "actor": "lead-reader",
                "channel": "audience-help", "batch": "bad-inputs"}
        self.expect_error("review-caption-revision-impact", base | {"numbers": []},
                          422, "invalid_action_input")
        self.expect_error("review-caption-revision-impact",
                          base | {"numbers": [f"n{i:03d}" for i in range(97)]},
                          422, "invalid_action_input")
        self.expect_error("review-caption-revision-impact",
                          base | {"numbers": ["counter-question-1", "counter-question-1"]},
                          422, "invalid_action_input")
        self.expect_error("review-caption-revision-impact",
                          base | {"numbers": ["bad id!"]},
                          422, "invalid_action_input")
        self.expect_error("review-caption-revision-impact",
                          {"shelf": "reading-room", "actor": "lead-reader",
                           "channel": "audience-help", "numbers": ["counter-question-1"]},
                          422, "invalid_action_input")

    def test_get_unknown_batch_is_404(self):
        self.seed()
        self.expect_error("get-caption-revision-review",
                          {"shelf": "reading-room", "actor": "lead-reader",
                           "channel": "audience-help", "batch": "never-created"},
                          404, "review_batch_unknown")

    def test_short_alias_dispatches_same_review(self):
        self.seed()
        self.open_file()
        payload = {"shelf": "reading-room", "actor": "lead-reader",
                   "channel": "audience-help", "batch": "alias-batch",
                   "numbers": ["counter-question-12"]}
        canonical = self.call("review-caption-revision-impact", payload)
        self.assertEqual(canonical["review_id"], "alias-batch")
        alias_payload = dict(payload, batch="alias-batch-2")
        aliased = self.call("review-revision-impact", alias_payload)
        self.assertEqual(aliased["total"], 1)


class ReviewHttpAndCliTests(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.db = Path(self.directory.name) / "review.sqlite3"
        self.app = Application(self.db, workflow.configure, workflow.ACTIONS,
                               workflow.REPLAY_ACTIONS)
        self.app.dispatch("open-evidence-shelf", {"shelf": SHELF, "clock": 10})
        self.app.dispatch("register-audience", {
            "shelf": SHELF, "actor": ACTOR, "expected_epoch": 0, "expires": 100000,
            "role": "coordinator", "channels": [CHANNEL], "scopes": ["published"]})
        self.api = ApiServer(("127.0.0.1", 0), self.app)
        self.addCleanup(self.api.server_close)
        worker = Thread(target=self.api.serve_forever, kwargs={"poll_interval": 0.02},
                        daemon=True)
        worker.start()
        self.addCleanup(worker.join, 2)
        self.addCleanup(self.api.shutdown)

    def request(self, method, path, body=None):
        conn = HTTPConnection(*self.api.server_address, timeout=5)
        self.addCleanup(conn.close)
        raw = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"Content-Type": "application/json"} if raw is not None else {}
        conn.request(method, path, raw, headers)
        response = conn.getresponse()
        return response.status, json.loads(response.read())

    def test_http_entry_exposes_and_runs_review(self):
        status, actions = self.request("GET", "/v1/actions")
        self.assertEqual(status, 200)
        self.assertIn("review-caption-revision-impact", actions["actions"])
        self.assertIn("get-caption-revision-review", actions["actions"])

        status, body = self.request("POST", "/v1/actions/review-caption-revision-impact", {
            "shelf": SHELF, "actor": ACTOR, "channel": CHANNEL,
            "batch": "http-batch", "numbers": ["counter-question-01"]})
        self.assertEqual(status, 200, body)
        self.assertFalse(body["replayed"])
        self.assertEqual(body["result"]["total"], 1)
        self.assertEqual(body["result"]["edition"], None)
        self.assertEqual(body["result"]["items"][0]["found"], False)

        status, fetched = self.request("POST", "/v1/actions/get-caption-revision-review", {
            "shelf": SHELF, "actor": ACTOR, "channel": CHANNEL, "batch": "http-batch"})
        self.assertEqual(status, 200, fetched)
        self.assertEqual(fetched["result"]["review"]["batch"], "http-batch")

    def test_cli_entry_runs_review_and_help_lists_it(self):
        import subprocess
        import sys
        payload = json.dumps({"shelf": SHELF, "actor": ACTOR, "channel": CHANNEL,
                              "batch": "cli-batch", "numbers": ["counter-question-01"]})
        completed = subprocess.run(
            [sys.executable, "-m", "service", "--db", str(self.db),
             "review-caption-revision-impact", "--json", payload],
            check=False, capture_output=True, text=True)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        parsed = json.loads(completed.stdout)
        self.assertEqual(parsed["result"]["batch"], "cli-batch")
        self.assertFalse(parsed["replayed"])

        help_run = subprocess.run([sys.executable, "-m", "service", "--help"],
                                   check=True, capture_output=True, text=True)
        self.assertIn("review-caption-revision-impact", help_run.stdout)
