"""Shared helpers for T3 tests (not a test module)."""

from __future__ import annotations

import copy
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

from test_feedback_engine import EngineTestCase, PROJECT_ROOT, FIXTURE, PRODUCTION_FILES

FEEDBACK_DIR = Path(__file__).resolve().parents[1]


def load_fixture() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def mutate_fixture(edits: dict, tag: str) -> dict:
    """Copy the fixture, apply {(row,col,field): {key: value}}, and change its batch id."""
    data = copy.deepcopy(load_fixture())
    data["generated_at"] = f"2026-12-17T00:00:{tag.zfill(2)}+08:00"
    for record in data["records"]:
        key = (record["grid_row"], record["grid_col"], record["field_name"])
        for k, v in (edits.get(key) or {}).items():
            record[k] = v
    return data


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def production_hashes() -> dict:
    paths = list(PRODUCTION_FILES)
    paths += [
        "data/catalog/素材库_精简.json",
        "data/catalog/加工名称缩写.csv",
        "production/加硬表识别/data/加工名称缩写.csv",
        "production/加硬表识别/data/领域映射表.csv",
    ]
    return {p: sha256_of(PROJECT_ROOT / p) for p in paths if (PROJECT_ROOT / p).is_file()}


class T3Base(EngineTestCase):
    def run_cli(self, *args: str, root: Path | None = None, store: Path | None = None):
        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONPATH"] = str(FEEDBACK_DIR.parent) + os.pathsep + env.get("PYTHONPATH", "")
        for key in ("OCR_FEEDBACK_ROOT", "OCR_FEEDBACK_STORE", "OCR_FEEDBACK_REVIEWER"):
            env.pop(key, None)
        proc = subprocess.run(
            [
                sys.executable, "-B", "-m", "feedback_engine.cli",
                *args, "--root", str(root or PROJECT_ROOT), "--store", str(store or self.store),
            ],
            cwd=str(FEEDBACK_DIR),
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env,
        )
        try:
            payload = json.loads(proc.stdout)
        except json.JSONDecodeError:
            self.fail(f"stdout is not JSON:\n{proc.stdout}\n{proc.stderr}")
        return proc.returncode, payload, proc.stderr

    def ingest(self, data: dict) -> str:
        con = self.init_con()
        from feedback_engine.ingest import ingest_evidence
        return ingest_evidence(con, self.root, data, source_label="t3")["batch_id"]

    def submit(self, batch: str, key, value: str):
        from feedback_engine import review
        con = self.init_con()
        items = {
            (i["grid_row"], i["grid_col"], i["field_name"]): i
            for i in review.list_records(con, self.root, batch, status="all", limit=1000)["items"]
        }
        return review.decide(
            con, self.root, items[key]["record_id"], "submit", value=value,
            reason="t3-test", source="manual", reviewer="t3-tester",
        )

    def derive(self, batch: str | None = None):
        from feedback_engine.candidates import derive_candidates
        con = self.init_con()
        return derive_candidates(con, self.root, batch=batch)

    def db(self):
        return self.init_con()
