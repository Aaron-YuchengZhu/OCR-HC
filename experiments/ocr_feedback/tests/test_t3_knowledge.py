"""T3 acceptance tests: candidate generation, knowledge approval, export."""

from __future__ import annotations

import json
import sqlite3
import unittest
from pathlib import Path

from t3_common import T3Base, mutate_fixture, production_hashes, load_fixture

KEY_7005 = (2, 3, "新片投产")
KEY_LENS = (1, 1, "镜片种类")
KEY_PROCESS = (6, 2, "加工要求")
KEY_ORDER = (7, 0, "订单编号")


def flag(code: str) -> dict:
    return {"code": code, "message": code, "detail": {}}


class T3KnowledgeTest(T3Base):
    # ---- T3-01 / T3-02 -------------------------------------------------
    def test_01_derive_is_idempotent(self):
        batch = self.ingest(load_fixture())
        self.submit(batch, KEY_7005, "70.5")
        self.submit(batch, KEY_PROCESS, "PEM")
        first = self.derive(batch)
        self.assertGreater(first["dictionary"]["created"] + first["rule"]["created"], 0)
        ids = {*first["candidates"]["dictionary"], *first["candidates"]["rule"]}
        second = self.derive(batch)
        self.assertEqual(second["dictionary"]["created"] + second["dictionary"]["updated"], 0)
        self.assertEqual(second["rule"]["created"] + second["rule"]["updated"], 0)
        self.assertEqual(set(second["candidates"]["dictionary"]) | set(second["candidates"]["rule"]), ids)

    def test_02_pending_candidates_do_not_change_export(self):
        batch = self.ingest(load_fixture())
        self.submit(batch, KEY_7005, "70.5")
        before = self.run_cli("feedback", "export", "--format", "jsonl")[1]["data"]["content"]
        hashes_before = production_hashes()
        self.derive(batch)
        after = self.run_cli("feedback", "export", "--format", "jsonl")[1]["data"]["content"]
        self.assertEqual(before, after)
        self.assertEqual(hashes_before, production_hashes())

    # ---- T3-03 / T3-04 -------------------------------------------------
    def test_03_quantity_rule_is_complete(self):
        data = mutate_fixture({KEY_7005: {"business_rule_flags": [flag("QTY_FORMAT_INVALID"), flag("QTY_OUT_OF_RANGE")]} }, "31")
        batch = self.ingest(data)
        self.submit(batch, KEY_7005, "70.5")
        con = self.db()
        before = con.execute("SELECT suggested_candidates FROM review_records WHERE record_id=(SELECT record_id FROM review_records WHERE batch_id=? AND field_name='新片投产')", (batch,)).fetchone()[0]
        result = self.derive(batch)
        rules = self._candidates("rule")
        rule = next(r for r in rules if r["rule_type"] == "quantity_pattern")
        self.assertIn(rule["rule_id"], result["candidates"]["rule"])
        self.assertEqual(rule["evidence"][0]["before"], "7005")
        self.assertEqual(rule["evidence"][0]["after"], "70.5")
        self.assertEqual([c["value"] for c in rule["counter_examples"]], ["100", "2005"])
        self.assertEqual(rule["test_cases"][0], {"input": "7005", "expected": "70.5", "note": f"来自 record_id {rule['evidence'][0]['record_id']}"})
        row = con.execute("SELECT final_value, suggested_candidates FROM review_records WHERE record_id=?",
                          (rule["evidence"][0]["record_id"],)).fetchone()
        self.assertEqual(row["final_value"], "70.5")
        self.assertEqual(row["suggested_candidates"], before)

    def test_04_27005_is_research_only(self):
        data = mutate_fixture({
            KEY_7005: {"raw_ocr": "27005", "original_value": "27005",
                       "business_rule_flags": [flag("QTY_FORMAT_INVALID"), flag("QTY_OUT_OF_RANGE")]}
        }, "32")
        batch = self.ingest(data)
        self.derive(batch)
        self.assertEqual(self._candidates("order"), [])
        self.assertEqual(self._candidates("lens"), [])
        self.assertEqual(self._candidates("process"), [])
        rule = next(r for r in self._candidates("rule") if r["rule_type"] == "quantity_pattern")
        self.assertEqual(rule["evidence"], [])
        self.assertEqual(rule["test_cases"], [])
        self.assertIn("研究性候选", rule["candidate_generation_logic"])
        code, payload, _ = self.run_cli("knowledge", "approve", "--id", rule["rule_id"], "--reviewer", "reviewer")
        self.assertEqual(code, 4)
        self.assertEqual(payload["error"]["code"], "VALIDATION_ERROR")
        self.assertEqual(payload["error"]["details"]["reason"], "RULE_REQUIRES_TEST_CASES")
        self.assertEqual(self._knowledge_count(), 0)

    # ---- T3-05 / T3-06 / T3-07 -----------------------------------------
    def test_05_lens_guard_passes(self):
        batch = self.ingest(load_fixture())
        self.submit(batch, KEY_LENS, "1.60MR-8球")
        self.derive(batch)
        lens = self._candidates("lens")
        self.assertEqual(len(lens), 1)
        ctx = lens[0]["context"]
        for field in ("refractive_index", "material", "base_curve", "lens_type", "diameter", "parse_status"):
            self.assertIn(field, ctx)
        self.assertEqual(lens[0]["evidence_count"], 1)

    def test_06_lens_guard_rejects_unstable_target(self):
        batch = self.ingest(load_fixture())
        self.submit(batch, KEY_LENS, "1.60MR-9非")
        result = self.derive(batch)
        self.assertEqual(self._candidates("lens"), [])
        self.assertIn("LENS_GUARD_FAILED", [s["reason"] for s in result["skipped"]])
        rule = next(r for r in self._candidates("rule") if r["rule_type"] == "lens_normalization")
        self.assertFalse(rule["approvable"])
        self.assertEqual(rule["test_cases"], [])

    def test_07_confirmed_original_stays(self):
        batch = self.ingest(load_fixture())
        from feedback_engine import review
        con = self.db()
        record = self.items(con, batch)[KEY_LENS]
        review.decide(con, self.root, record["record_id"], "confirm", source="manual", reviewer="t3-tester")
        self.derive(batch)
        self.assertEqual(self._candidates("lens"), [])
        row = con.execute("SELECT final_value FROM review_records WHERE record_id=?", (record["record_id"],)).fetchone()
        self.assertEqual(row["final_value"], "1.60ve-84")

    # ---- T3-08 / T3-09 / T3-10 / T3-11 --------------------------------
    def test_08_process_context(self):
        batch = self.ingest(load_fixture())
        self.submit(batch, KEY_PROCESS, "PEM")
        self.derive(batch)
        process = self._candidates("process")
        self.assertEqual(len(process), 1)
        self.assertEqual(process[0]["context"]["membrane_system"], "防雾膜")
        self.assertEqual(process[0]["source_value"], "Dtm")

        conflict = mutate_fixture({KEY_PROCESS: {"raw_ocr": "防雾", "original_value": "防雾"}}, "33")
        batch2 = self.ingest(conflict)
        self.submit(batch2, KEY_PROCESS, "PSH")
        second = self.derive(batch2)
        self.assertIn("PROCESS_FAMILY_CONFLICT", [s["reason"] for s in second["skipped"]])
        pair = [c for c in self._candidates("process") if c["source_value"] == "防雾"]
        self.assertEqual(pair, [])
        rule = next(r for r in self._candidates("rule") if r["rule_type"] == "process_context")
        self.assertFalse(rule["approvable"])

    def test_09_order_flags_never_change_values(self):
        data = mutate_fixture({KEY_ORDER: {"business_rule_flags": [flag("ORDER_EXPIRED")]} }, "34")
        batch = self.ingest(data)
        self.derive(batch)
        self.assertEqual(self._candidates("order"), [])
        rule = next(r for r in self._candidates("rule") if r["rule_type"] == "order_validity")
        self.assertFalse(rule["approvable"])
        con = self.db()
        row = con.execute("SELECT final_value, suggested_candidates FROM review_records WHERE batch_id=? AND field_name='订单编号'",
                          (batch,)).fetchone()
        self.assertEqual(row["final_value"], "J0P2611039")
        self.assertEqual(json.loads(row["suggested_candidates"] or "[]"), [])

    def test_10_order_prefix_and_cross_batch(self):
        batch = self.ingest(load_fixture())
        self.submit(batch, KEY_ORDER, "J0P2611039")
        self.derive(batch)
        self.assertEqual(self._candidates("order"), [])

        first = mutate_fixture({KEY_ORDER: {"raw_ocr": "J0P2611039", "original_value": "J0P2611039"}}, "35")
        b1 = self.ingest(first)
        self.submit(b1, KEY_ORDER, "J0P2611040")
        self.derive(b1)
        orders = self._candidates("order")
        self.assertEqual(len(orders), 1)
        self.assertEqual(orders[0]["context"]["prefix"], "J")
        self.assertEqual(orders[0]["context"]["prefix_source"], "leading_alpha")
        self.assertEqual(orders[0]["evidence_count"], 1)

        second = mutate_fixture({KEY_ORDER: {"raw_ocr": "J0P2611039", "original_value": "J0P2611039"}}, "36")
        b2 = self.ingest(second)
        self.submit(b2, KEY_ORDER, "J0P2611040")
        self.derive(b2)
        orders = self._candidates("order")
        self.assertEqual(len(orders), 1)
        self.assertEqual(orders[0]["evidence_count"], 2)
        self.assertEqual(sorted(orders[0]["context"]["batch_ids"]), sorted([b1, b2]))

    def test_11_cross_batch_level_dictionary(self):
        first = mutate_fixture({KEY_LENS: {"raw_ocr": "1.60ve-84", "original_value": "1.60ve-84"}}, "37")
        b1 = self.ingest(first)
        self.submit(b1, KEY_LENS, "1.60MR-8球")
        self.derive(b1)
        second = mutate_fixture({KEY_LENS: {"raw_ocr": "1.60ve-84", "original_value": "1.60ve-84"}}, "38")
        b2 = self.ingest(second)
        self.submit(b2, KEY_LENS, "1.60MR-8球")
        self.derive(b2)
        lens = self._candidates("lens")
        self.assertEqual(len(lens), 1)
        self.assertEqual(lens[0]["evidence_count"], 2)
        self.assertEqual(sorted(lens[0]["context"]["batch_ids"]), sorted([b1, b2]))
        self.derive(b2)
        self.assertEqual(len(self._candidates("lens")), 1)

    # ---- T3-12 / T3-13 / T3-14 ----------------------------------------
    def test_12_approve_is_versioned_and_idempotent(self):
        batch = self.ingest(load_fixture())
        self.submit(batch, KEY_LENS, "1.60MR-8球")
        self.derive(batch)
        cid = self._candidates("lens")[0]["candidate_id"]
        first = self.run_cli("knowledge", "approve", "--id", cid, "--reviewer", "reviewer")[1]["data"]
        self.assertFalse(first["idempotent"])
        self.assertEqual(first["version"], 1)
        again = self.run_cli("knowledge", "approve", "--id", cid, "--reviewer", "reviewer")[1]["data"]
        self.assertTrue(again["idempotent"])
        self.assertEqual(again["version"], 1)
        con = self.db()
        self.assertEqual(con.execute("SELECT COUNT(*) FROM knowledge_items").fetchone()[0], 1)
        self.assertEqual(con.execute("SELECT active FROM knowledge_items").fetchone()[0], 1)

    def test_13_research_rule_cannot_be_approved(self):
        data = mutate_fixture({
            KEY_7005: {"raw_ocr": "27005", "original_value": "27005",
                       "business_rule_flags": [flag("QTY_FORMAT_INVALID"), flag("QTY_OUT_OF_RANGE")]}
        }, "39")
        batch = self.ingest(data)
        self.derive(batch)
        rule = next(r for r in self._candidates("rule") if r["rule_type"] == "quantity_pattern")
        code, payload, _ = self.run_cli("knowledge", "approve", "--id", rule["rule_id"], "--reviewer", "reviewer")
        self.assertEqual(code, 4)
        self.assertEqual(payload["error"]["details"]["reason"], "RULE_REQUIRES_TEST_CASES")
        self.assertEqual(self._knowledge_count(), 0)
        self.assertEqual(self.db().execute("SELECT COUNT(*) FROM knowledge_releases").fetchone()[0], 0)

    def test_14_reject_and_deprecate(self):
        batch = self.ingest(load_fixture())
        self.submit(batch, KEY_LENS, "1.60MR-8球")
        self.derive(batch)
        cid = self._candidates("lens")[0]["candidate_id"]
        self.run_cli("knowledge", "approve", "--id", cid, "--reviewer", "reviewer")
        self.run_cli("knowledge", "deprecate", "--id", cid, "--reviewer", "reviewer")
        dep = self.run_cli("knowledge", "deprecate", "--id", cid, "--reviewer", "reviewer")[1]["data"]
        self.assertTrue(dep["idempotent"])
        self.assertEqual(dep["active"], False)
        self.assertEqual(self.conf("SELECT active FROM knowledge_items"), 0)
        self.assertEqual(self.conf("SELECT COUNT(*) FROM knowledge_releases"), 1)
        bad = self.run_cli("knowledge", "reject", "--id", cid, "--reviewer", "reviewer")
        self.assertEqual(bad[0], 4)
        self.assertEqual(bad[1]["error"]["code"], "INVALID_STATE_TRANSITION")

    # ---- T3-15 / T3-16 / T3-17 ----------------------------------------
    def test_15_approval_does_not_touch_production(self):
        before = production_hashes()
        batch = self.ingest(load_fixture())
        self.submit(batch, KEY_LENS, "1.60MR-8球")
        self.derive(batch)
        cid = self._candidates("lens")[0]["candidate_id"]
        self.run_cli("knowledge", "approve", "--id", cid, "--reviewer", "reviewer")
        self.assertEqual(before, production_hashes())

    def test_16_export_knowledge_lifecycle(self):
        batch = self.ingest(load_fixture())
        self.submit(batch, KEY_LENS, "1.60MR-8球")
        self.derive(batch)
        cid = self._candidates("lens")[0]["candidate_id"]
        plain = self.run_cli("feedback", "export", "--format", "jsonl")[1]["data"]["content"]
        self.run_cli("knowledge", "approve", "--id", cid, "--reviewer", "reviewer")
        with_kb = self.run_cli("feedback", "export", "--format", "jsonl", "--include-knowledge")[1]["data"]["content"]
        self.assertTrue(with_kb.startswith(plain))
        tail = [json.loads(line) for line in with_kb[len(plain):].splitlines()]
        self.assertEqual([t["type"] for t in tail], ["knowledge_item"])
        self.assertEqual(tail[0]["candidate_id"], cid)
        plain_batch = self.run_cli("feedback", "export", "--format", "jsonl", "--batch", batch)[1]["data"]["content"]
        self.assertEqual(plain_batch, plain)
        self.run_cli("knowledge", "deprecate", "--id", cid, "--reviewer", "reviewer")
        after = self.run_cli("feedback", "export", "--format", "jsonl", "--include-knowledge")[1]["data"]["content"]
        self.assertEqual(after, plain)

    def test_17_csv_dual_files_and_bom(self):
        batch = self.ingest(load_fixture())
        self.submit(batch, KEY_LENS, "1.60MR-8球")
        self.derive(batch)
        cid = self._candidates("lens")[0]["candidate_id"]
        self.run_cli("knowledge", "approve", "--id", cid, "--reviewer", "reviewer")
        out = self.tmp / "export.csv"
        code, payload, _ = self.run_cli(
            "feedback", "export", "--format", "csv", "--include-knowledge",
            "--out", str(out), "--allow-outside", "--bom",
        )
        self.assertEqual(code, 0)
        knowledge = Path(payload["data"]["knowledge_out"])
        self.assertEqual(payload["data"]["knowledge_items"], 1)
        self.assertTrue(knowledge.read_bytes().startswith(b"\xef\xbb\xbf"))
        self.assertTrue(out.read_bytes().startswith(b"\xef\xbb\xbf"))
        header = out.read_text(encoding="utf-8-sig").splitlines()[0].split(",")
        self.assertEqual(len(header), 20)
        kheader = knowledge.read_text(encoding="utf-8-sig").splitlines()[0].split(",")
        self.assertEqual(len(kheader), 11)

    # ---- T3-18 / T3-19 / T3-20 ----------------------------------------
    def test_18_terminal_candidate_is_frozen(self):
        batch = self.ingest(load_fixture())
        self.submit(batch, KEY_LENS, "1.60MR-8球")
        self.derive(batch)
        cid = self._candidates("lens")[0]["candidate_id"]
        self.run_cli("knowledge", "reject", "--id", cid, "--reviewer", "reviewer")
        before = self.db().execute(
            "SELECT status, evidence_records FROM dictionary_candidates WHERE candidate_id=?", (cid,)
        ).fetchone()
        second = mutate_fixture({KEY_LENS: {"raw_ocr": "1.60ve-84", "original_value": "1.60ve-84"}}, "40")
        b2 = self.ingest(second)
        self.submit(b2, KEY_LENS, "1.60MR-8球")
        result = self.derive(b2)
        after = self.db().execute(
            "SELECT status, evidence_records FROM dictionary_candidates WHERE candidate_id=?", (cid,)
        ).fetchone()
        self.assertEqual(tuple(before), tuple(after))
        self.assertIn(("CANDIDATE_TERMINAL", {"candidate_id": cid, "status": "rejected"}),
                      [(s["reason"], s["detail"]) for s in result["skipped"]])

    def test_19_errors_and_exit_codes(self):
        self.run_cli("knowledge", "candidates")
        cases = [
            (("knowledge", "approve", "--id", "dc_deadbeefdeadbeef", "--reviewer", "r"), 3, "CANDIDATE_NOT_FOUND"),
            (("knowledge", "approve", "--id", "dc_x", "--reviewer", " "), 4, "VALIDATION_ERROR"),
            (("knowledge", "candidates", "--limit", "0"), 4, "VALIDATION_ERROR"),
            (("knowledge", "derive", "--since", "not-a-date"), 4, "VALIDATION_ERROR"),
            (("knowledge", "derive", "--batch", "b_missing"), 3, "BATCH_NOT_FOUND"),
        ]
        for args, expected_code, expected_error in cases:
            code, payload, _ = self.run_cli(*args)
            self.assertEqual((code, payload["ok"], payload["error"]["code"]), (expected_code, False, expected_error))
        self.assertEqual(self.conf("SELECT COUNT(*) FROM knowledge_releases"), 0)

    def test_20_path_safety(self):
        self.init_con()
        code, payload, _ = self.run_cli(
            "feedback", "export", "--format", "csv", "--include-knowledge", "--out", "../outside.csv"
        )
        self.assertEqual(code, 5)
        self.assertEqual(payload["error"]["code"], "PATH_OUTSIDE_ROOT")
        self.assertFalse((self.root.parent / "outside.csv").exists())
        self.assertFalse((self.root.parent / "outside_knowledge.csv").exists())

    # ---- helpers -------------------------------------------------------
    def _candidates(self, type_filter: str) -> list:
        return self.run_cli("knowledge", "candidates", "--type", type_filter, "--status", "all")[1]["data"]["items"]

    def _knowledge_count(self) -> int:
        con = self.db()
        return con.execute("SELECT COUNT(*) FROM knowledge_items").fetchone()[0]

    def conf(self, sql: str) -> int:
        return self.db().execute(sql).fetchone()[0]


if __name__ == "__main__":
    unittest.main()
