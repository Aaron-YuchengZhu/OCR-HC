"""Command line interface for the OCR-HC Feedback Engine (T1 §5).

Usage:
    python -m feedback_engine.cli --root <project_root> feedback init
    python -m feedback_engine.cli feedback ingest --evidence <file|->
    ...
Every command prints exactly one JSON envelope on stdout and exits with the
mapped exit code (0/2/3/4/5/1).
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path

from . import __version__
from . import candidates as candidates_mod
from . import knowledge as knowledge_mod
from . import review as review_mod
from . import vlm as vlm_mod
from .db import SCHEMA_VERSION, db_error, db_path_for, initialize, open_db, schema_version_of
from .errors import API, FeedbackError, error_envelope, ok_envelope
from .export import INCLUDE_CHOICES, backup_db, build_export, build_knowledge_csv, restore_db
from .ingest import ingest_evidence
from .paths import resolve_cli_path, resolve_project_root, resolve_store_root
from evidence.ocr_adapter import reusable_evidence, run_adapter


class JsonArgumentParser(argparse.ArgumentParser):
    """argparse that reports usage errors through the FeedbackError envelope."""

    def error(self, message):  # noqa: D401 - argparse hook
        raise FeedbackError("USAGE", message, {"usage": self.format_usage().strip(), "prog": self.prog})


def _common(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--root", default=argparse.SUPPRESS, help="项目根目录（含 production/加硬表识别/scripts/recognize.py）")
    parser.add_argument("--store", default=argparse.SUPPRESS, help="存储目录（默认 <root>/experiments/ocr_feedback/store）")
    parser.add_argument("--pretty", action="store_true", default=argparse.SUPPRESS, help="JSON 缩进输出")


def build_parser() -> JsonArgumentParser:
    parser = JsonArgumentParser(prog="feedback", description="OCR-HC Feedback Engine CLI (JSON envelope)")
    _common(parser)
    groups = parser.add_subparsers(dest="group", metavar="{feedback,review,knowledge,vlm}", required=True)

    fb = groups.add_parser("feedback", help="证据入库 / 导出 / 备份", parents=[])
    _common(fb)
    fb_cmds = fb.add_subparsers(dest="command", metavar="command", required=True)

    p = fb_cmds.add_parser("init", help="初始化存储（创建 schema）", parents=[])
    _common(p)

    p = fb_cmds.add_parser("ingest", help="导入 ocr_evidence/v1 证据（幂等）", parents=[])
    _common(p)
    p.add_argument("--evidence", required=True, help="证据 JSON 文件（项目相对路径）或 - 读取 stdin")

    p = fb_cmds.add_parser("recognize", help="运行识别并生成/入库 ocr_evidence/v1", parents=[])
    _common(p)
    p.add_argument("--src", required=True, help="照片目录（项目相对路径）")
    p.add_argument("--out", required=True, help="识别输出目录（项目相对路径）")
    p.add_argument("--evidence-out", default=None, help="证据 JSON 输出（默认 <out>/ocr_evidence.json）")
    p.add_argument("--no-ingest", action="store_true", help="只生成证据，不入库")
    p.add_argument("--force", action="store_true", help="忽略已有且输入未变的证据，重新运行识别")

    p = fb_cmds.add_parser("export", help="导出反馈记录", parents=[])
    _common(p)
    p.add_argument("--format", required=True, choices=["jsonl", "csv"])
    p.add_argument("--out", default=None, help="输出文件（项目相对路径；默认输出到 JSON 的 data.content）")
    p.add_argument("--batch", default=None, help="只导出指定 batch")
    p.add_argument("--include", action="append", choices=list(INCLUDE_CHOICES), default=None,
                   help="jsonl 附加 corrections / events（可重复）")
    p.add_argument("--bom", action="store_true", help="CSV 开头加 UTF-8 BOM（便于 Excel 打开）")
    p.add_argument("--allow-outside", action="store_true", help="允许 --out 为绝对路径或越出项目根")
    p.add_argument("--include-knowledge", action="store_true", help="同时导出 active 知识项（JSONL 追加行；CSV 生成 _knowledge.csv）")

    p = fb_cmds.add_parser("backup", help="备份数据库", parents=[])
    _common(p)
    p.add_argument("--to", required=True, help="备份文件路径（项目相对路径；默认拒绝绝对路径/..）")
    p.add_argument("--allow-outside", action="store_true", help="允许 --to 为绝对路径或越出项目根")

    p = fb_cmds.add_parser("restore", help="从备份恢复数据库", parents=[])
    _common(p)
    p.add_argument("--from", dest="from_", required=True, help="备份文件路径（项目相对路径）")
    p.add_argument("--allow-outside", action="store_true", help="允许 --from 为绝对路径或越出项目根")

    rv = groups.add_parser("review", help="复核队列与决策", parents=[])
    _common(rv)
    rv_cmds = rv.add_subparsers(dest="command", metavar="command", required=True)

    p = rv_cmds.add_parser("list", help="列出复核记录（默认仅 pending）", parents=[])
    _common(p)
    p.add_argument("--batch", required=True)
    p.add_argument("--status", default="pending", help="pending|deferred|all|confirmed|corrected|keep_original|rejected|cancelled 或逗号列表（pending 默认不含已暂存，deferred 只取已暂存）")
    p.add_argument("--field", default=None)
    p.add_argument("--limit", type=int, default=50)
    p.add_argument("--offset", type=int, default=0)
    p.add_argument("--verify-image", action="store_true", help="同时校验图片 sha256（默认只检查存在，sha256/sha256_ok 为 null）")

    p = rv_cmds.add_parser("get", help="读取单条复核记录（图片失效报 IMAGE_NOT_FOUND 退出 5）", parents=[])
    _common(p)
    p.add_argument("--id", required=True)
    p.add_argument("--allow-changed-image", action="store_true", help="图片哈希变化时仍允许读取（带 warning）")

    p = rv_cmds.add_parser("submit", help="提交人工复核值", parents=[])
    _common(p)
    p.add_argument("--id", required=True)
    p.add_argument("--value", required=True)
    p.add_argument("--reason", default=None)
    p.add_argument("--source", default="manual", choices=["manual", "candidate"])
    p.add_argument("--candidate-ref", default=None)
    p.add_argument("--reviewer", default=None)
    p.add_argument("--supersede", action="store_true", help="覆盖既有决策版本（旧版本标记 superseded 并保留历史）")

    p = rv_cmds.add_parser("confirm", help="确认当前 final_value", parents=[])
    _common(p)
    p.add_argument("--id", required=True)
    p.add_argument("--reason", default=None)
    p.add_argument("--reviewer", default=None)
    p.add_argument("--supersede", action="store_true")

    p = rv_cmds.add_parser("keep-original", help="回退到 original_value", parents=[])
    _common(p)
    p.add_argument("--id", required=True)
    p.add_argument("--reason", default=None)
    p.add_argument("--reviewer", default=None)
    p.add_argument("--supersede", action="store_true")

    p = rv_cmds.add_parser("reject", help="拒绝该记录", parents=[])
    _common(p)
    p.add_argument("--id", required=True)
    p.add_argument("--reason", default=None)
    p.add_argument("--reviewer", default=None)
    p.add_argument("--supersede", action="store_true")

    p = rv_cmds.add_parser("skip", help="暂存（不改 review_status，只追加 skipped 事件；从待核对列表移入暂存区）", parents=[])
    _common(p)
    p.add_argument("--id", required=True)
    p.add_argument("--reason", default=None)
    p.add_argument("--reviewer", default=None)

    p = rv_cmds.add_parser("release", help="从暂存区退回待核对工作区（追加 released 事件）", parents=[])
    _common(p)
    p.add_argument("--id", required=True)
    p.add_argument("--reason", default=None)
    p.add_argument("--reviewer", default=None)

    p = rv_cmds.add_parser("cancel", help="取消复核（需要 --reason）", parents=[])
    _common(p)
    p.add_argument("--id", required=True)
    p.add_argument("--reason", required=True)
    p.add_argument("--reviewer", default=None)

    p = rv_cmds.add_parser("history", help="完整历史（记录 + corrections + events）", parents=[])
    _common(p)
    p.add_argument("--id", required=True)

    p = rv_cmds.add_parser("summary", help="批次复核统计", parents=[])
    _common(p)
    p.add_argument("--batch", required=True)

    p = rv_cmds.add_parser("submit-batch", help="批量提交决策文件", parents=[])
    _common(p)
    p.add_argument("--file", required=True, help="decisions.json（项目相对路径）")
    p.add_argument("--atomic", action="store_true", help="全部成功或全部回滚")
    p.add_argument("--reviewer", default=None)

    kn = groups.add_parser("knowledge", help="知识候选生成与审批", parents=[])
    _common(kn)
    kn_cmds = kn.add_subparsers(dest="command", metavar="command", required=True)

    p = kn_cmds.add_parser("derive", help="从已批准修正事实生成候选", parents=[])
    _common(p)
    p.add_argument("--batch", default=None)
    p.add_argument("--since", default=None)
    p.add_argument("--dry-run", action="store_true")

    p = kn_cmds.add_parser("candidates", help="列出知识候选", parents=[])
    _common(p)
    p.add_argument("--type", default=None, choices=["order", "lens", "process", "rule"])
    p.add_argument("--status", default="pending",
                   choices=["pending", "approved", "rejected", "deprecated", "all"])
    p.add_argument("--limit", type=int, default=50)
    p.add_argument("--offset", type=int, default=0)

    p = kn_cmds.add_parser("approve", help="批准候选并生成知识项", parents=[])
    _common(p)
    p.add_argument("--id", required=True)
    p.add_argument("--reviewer", required=True)
    p.add_argument("--note", default=None)
    p.add_argument("--valid-from", default=None)
    p.add_argument("--valid-to", default=None)

    p = kn_cmds.add_parser("reject", help="拒绝候选", parents=[])
    _common(p)
    p.add_argument("--id", required=True)
    p.add_argument("--reviewer", required=True)
    p.add_argument("--note", default=None)

    p = kn_cmds.add_parser("deprecate", help="废弃已批准候选", parents=[])
    _common(p)
    p.add_argument("--id", required=True)
    p.add_argument("--reviewer", required=True)
    p.add_argument("--note", default=None)

    vl = groups.add_parser("vlm", help="GLM VLM 二次识别候选（只写 suggested_candidates，不改 final_value）", parents=[])
    _common(vl)
    vl_cmds = vl.add_subparsers(dest="command", metavar="command", required=True)

    p = vl_cmds.add_parser("run", help="对带 OCR 标记的 pending 记录跑 VLM opinion", parents=[])
    _common(p)
    p.add_argument("--batch", required=True, help="批次 ID（如 b_01597566501cf197）")
    p.add_argument("--model", default=None, help=f"GLM 模型（默认 {vlm_mod.DEFAULT_MODEL} 或环境变量 VLM_MODEL）")
    p.add_argument("--limit", type=int, default=None, help="最多处理多少条记录（按图片/行/列排序）")
    p.add_argument("--record-id", action="append", default=None, help="只处理指定 record_id（可重复）")
    p.add_argument("--sleep", type=float, default=vlm_mod.DEFAULT_SLEEP, help="串行调用间隔秒数")
    p.add_argument("--dry-run", action="store_true", help="只列出目标记录，不调用 VLM、不写库")

    return parser


# ---------------------------------------------------------------------------
# store helpers
# ---------------------------------------------------------------------------
def _root_store(args) -> tuple[Path, Path]:
    root = resolve_project_root(getattr(args, "root", None))
    store = resolve_store_root(root, getattr(args, "store", None))
    return root, store


def _open_write(store: Path) -> sqlite3.Connection:
    con = open_db(store)
    try:
        initialize(con)
    except BaseException:
        con.close()
        raise
    return con


def _open_read(store: Path) -> sqlite3.Connection:
    dbp = db_path_for(store)
    if not dbp.is_file():
        raise FeedbackError(
            "DB_ERROR", f"存储尚未初始化（缺少 {dbp}），请先运行 feedback init", {"db": str(dbp)}
        )
    con = open_db(store)
    version = schema_version_of(con)
    if version is None:
        con.close()
        raise FeedbackError("DB_ERROR", f"存储结构不完整（缺少 schema_meta）：{dbp}", {"db": str(dbp)})
    if version != SCHEMA_VERSION:
        con.close()
        raise FeedbackError(
            "SCHEMA_VERSION_MISMATCH",
            f"数据库 schema_version={version} 与引擎版本 {SCHEMA_VERSION} 不兼容",
            {"found": version, "expected": SCHEMA_VERSION, "db": str(dbp)},
        )
    return con


# ---------------------------------------------------------------------------
# handlers
# ---------------------------------------------------------------------------
def _load_evidence(root: Path, raw: str) -> tuple[dict, str]:
    if raw == "-":
        text = sys.stdin.read()
        label = "stdin"
    else:
        path = resolve_cli_path(root, raw, "evidence")
        if not path.is_file():
            raise FeedbackError("IO_ERROR", f"证据文件不存在：{raw}（已解析：{path}）", {"path": raw, "absolute_path": str(path)})
        try:
            text = path.read_text(encoding="utf-8-sig")
        except UnicodeDecodeError as exc:
            raise FeedbackError("VALIDATION_ERROR", f"证据文件不是 UTF-8 文本：{raw}", {"path": raw}) from exc
        except OSError as exc:
            raise FeedbackError("IO_ERROR", f"读取证据文件失败：{raw}（{exc}）", {"path": raw}) from exc
        label = raw
    try:
        obj = json.loads(text)
    except ValueError as exc:
        raise FeedbackError("VALIDATION_ERROR", f"证据 JSON 解析失败：{exc}", {"path": label}) from exc
    return obj, label


def cmd_feedback_init(args, root: Path, store: Path):
    dbp = db_path_for(store)
    existed = dbp.is_file()
    con = _open_write(store)
    try:
        version = schema_version_of(con)
    finally:
        con.close()
    data = {
        "project_root": str(root),
        "store_root": str(store),
        "db_path": str(dbp),
        "schema_version": version,
        "created": not existed,
        "engine_version": __version__,
    }
    return data, None, None


def cmd_feedback_ingest(args, root: Path, store: Path):
    evidence, label = _load_evidence(root, args.evidence)
    con = _open_write(store)
    try:
        result = ingest_evidence(con, root, evidence, source_label=label)
    finally:
        con.close()
    return result, result["idempotent"], result["warnings"]


def cmd_feedback_recognize(args, root: Path, store: Path):
    src = resolve_cli_path(root, args.src, "src")
    out = resolve_cli_path(root, args.out, "out")
    if not src.is_dir():
        raise FeedbackError("IO_ERROR", f"照片目录不存在：{args.src}", {"src": args.src})
    if args.evidence_out:
        evidence_path = resolve_cli_path(root, args.evidence_out, "evidence_out")
    else:
        evidence_path = out / "ocr_evidence.json"
    reused = False
    evidence = None if args.force else reusable_evidence(root, src, out, evidence_path)
    if evidence is not None:
        reused = True
        metrics = {
            "elapsed_seconds": 0.0,
            "images": len(evidence["images"]),
            "records": len(evidence["records"]),
            "evidence": evidence_path.resolve().relative_to(root.resolve()).as_posix(),
        }
    else:
        evidence, metrics = run_adapter(root, src, out, evidence_path)
    data = {
        "src": evidence["source_dir"],
        "out": evidence["output_dir"],
        "evidence": metrics["evidence"],
        "elapsed_seconds": metrics["elapsed_seconds"],
        "images": len(evidence["images"]),
        "records": len(evidence["records"]),
        "reused": reused,
        "ingested": False,
    }
    if args.no_ingest:
        return data, False, []
    con = _open_write(store)
    try:
        result = ingest_evidence(con, root, evidence, source_label="ocr_adapter")
    finally:
        con.close()
    data["ingested"] = True
    data.update({k: v for k, v in result.items() if k != "warnings"})
    return data, bool(result.get("idempotent")), result.get("warnings", [])


def cmd_feedback_export(args, root: Path, store: Path):
    con = _open_read(store)
    try:
        content, count = build_export(
            con,
            args.format,
            batch=args.batch,
            include=args.include,
            bom=args.bom and args.format == "csv",
            include_knowledge=args.include_knowledge and args.format == "jsonl",
        )
        knowledge_content = None
        knowledge_count = 0
        if args.include_knowledge and args.format == "csv":
            knowledge_content, knowledge_count = build_knowledge_csv(con, bom=args.bom)
    finally:
        con.close()
    if args.out:
        out_path = resolve_cli_path(root, args.out, "out", allow_outside=args.allow_outside)
        try:
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(content, encoding="utf-8", newline="")
            if knowledge_content is not None:
                if out_path.suffix:
                    knowledge_path = out_path.with_name(out_path.stem + "_knowledge.csv")
                else:
                    knowledge_path = out_path.with_name(out_path.name + "_knowledge.csv")
                knowledge_path.write_text(knowledge_content, encoding="utf-8", newline="")
        except OSError as exc:
            raise FeedbackError("IO_ERROR", f"写出导出文件失败：{exc}", {"out": str(out_path)}) from exc
        data = {
            "format": args.format,
            "out": str(out_path),
            "bytes": len(content.encode("utf-8")),
            "records": count,
            "batch": args.batch,
        }
        if knowledge_content is not None:
            data["knowledge_out"] = str(knowledge_path)
            data["knowledge_items"] = knowledge_count
    else:
        data = {
            "format": args.format,
            "content": content,
            "records": count,
            "batch": args.batch,
        }
        if knowledge_content is not None:
            data["knowledge_content"] = knowledge_content
            data["knowledge_items"] = knowledge_count
    return data, None, None


def cmd_feedback_backup(args, root: Path, store: Path):
    dbp = db_path_for(store)
    if not dbp.is_file():
        raise FeedbackError("DB_ERROR", f"存储尚未初始化（缺少 {dbp}），请先运行 feedback init", {"db": str(dbp)})
    to_path = resolve_cli_path(root, args.to, "to", allow_outside=args.allow_outside)
    if to_path == dbp.resolve():
        raise FeedbackError("VALIDATION_ERROR", "backup 的 --to 不能指向当前数据库文件", {"to": str(to_path)})
    con = _open_read(store)
    try:
        result = backup_db(con, to_path)
    finally:
        con.close()
    result.update(
        {
            "db_path": str(dbp),
            "schema_version": SCHEMA_VERSION,
            "backup_ok": result.get("integrity_check") == "ok",
        }
    )
    if result.get("integrity_check") != "ok":
        raise FeedbackError("DB_ERROR", f"备份文件 integrity_check 失败：{result.get('integrity_check')}", result)
    return result, None, None


def cmd_feedback_restore(args, root: Path, store: Path):
    src = resolve_cli_path(root, args.from_, "from", allow_outside=args.allow_outside)
    result = restore_db(store, src)
    return result, None, None


def cmd_review_list(args, root: Path, store: Path):
    con = _open_read(store)
    try:
        result = review_mod.list_records(
            con,
            root,
            args.batch,
            status=args.status,
            field=args.field,
            limit=args.limit,
            offset=args.offset,
            verify_image=args.verify_image,
        )
    finally:
        con.close()
    return result, None, result["warnings"]


def cmd_review_get(args, root: Path, store: Path):
    con = _open_read(store)
    try:
        result = review_mod.get_record(con, root, args.id, allow_changed_image=args.allow_changed_image)
    finally:
        con.close()
    return result, None, result.get("warnings")


def _decide(args, root: Path, store: Path, action: str, value=None):
    con = _open_write(store)
    try:
        result = review_mod.decide(
            con,
            root,
            args.id,
            action,
            value=value,
            reason=args.reason,
            source=getattr(args, "source", "manual"),
            candidate_ref=getattr(args, "candidate_ref", None),
            reviewer=args.reviewer,
            supersede=getattr(args, "supersede", False),
        )
    finally:
        con.close()
    return result, result["idempotent"], result["warnings"]


def cmd_review_submit(args, root: Path, store: Path):
    return _decide(args, root, store, "submit", value=args.value)


def cmd_review_confirm(args, root: Path, store: Path):
    return _decide(args, root, store, "confirm")


def cmd_review_keep_original(args, root: Path, store: Path):
    return _decide(args, root, store, "keep-original")


def cmd_review_reject(args, root: Path, store: Path):
    return _decide(args, root, store, "reject")


def cmd_review_skip(args, root: Path, store: Path):
    return _decide(args, root, store, "skip")


def cmd_review_release(args, root: Path, store: Path):
    return _decide(args, root, store, "release")


def cmd_review_cancel(args, root: Path, store: Path):
    return _decide(args, root, store, "cancel")


def cmd_review_history(args, root: Path, store: Path):
    con = _open_read(store)
    try:
        result = review_mod.get_history(con, root, args.id)
    finally:
        con.close()
    return result, None, None


def cmd_review_summary(args, root: Path, store: Path):
    con = _open_read(store)
    try:
        result = review_mod.get_summary(con, args.batch)
    finally:
        con.close()
    return result, None, None


def cmd_review_submit_batch(args, root: Path, store: Path):
    path = resolve_cli_path(root, args.file, "file")
    if not path.is_file():
        raise FeedbackError("IO_ERROR", f"决策文件不存在：{args.file}（已解析：{path}）", {"path": args.file})
    try:
        text = path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError as exc:
        raise FeedbackError("VALIDATION_ERROR", f"决策文件不是 UTF-8 文本：{args.file}", {"path": args.file}) from exc
    except OSError as exc:
        raise FeedbackError("IO_ERROR", f"读取决策文件失败：{args.file}（{exc}）", {"path": args.file}) from exc
    try:
        decisions = json.loads(text)
    except ValueError as exc:
        raise FeedbackError("VALIDATION_ERROR", f"决策 JSON 解析失败：{exc}", {"path": args.file}) from exc
    con = _open_write(store)
    try:
        result = review_mod.submit_batch(
            con,
            root,
            decisions,
            atomic=args.atomic,
            reviewer=args.reviewer,
        )
    finally:
        con.close()
    return result, None, result["warnings"]


def cmd_knowledge_derive(args, root: Path, store: Path):
    con = _open_write(store)
    try:
        data = candidates_mod.derive_candidates(
            con, root, batch=args.batch, since=args.since, dry_run=args.dry_run
        )
    finally:
        con.close()
    idempotent = None
    if not args.dry_run:
        idempotent = (
            data["dictionary"]["created"] == 0
            and data["dictionary"]["updated"] == 0
            and data["rule"]["created"] == 0
            and data["rule"]["updated"] == 0
        )
    return data, idempotent, data.get("warnings") or None


def cmd_knowledge_candidates(args, root: Path, store: Path):
    con = _open_read(store)
    try:
        data = knowledge_mod.list_candidates(
            con, type_filter=args.type, status=args.status, limit=args.limit, offset=args.offset
        )
    finally:
        con.close()
    return data, None, None


def cmd_knowledge_approve(args, root: Path, store: Path):
    con = _open_write(store)
    try:
        data = knowledge_mod.approve(
            con, args.id, args.reviewer, note=args.note,
            valid_from=args.valid_from, valid_to=args.valid_to,
        )
    finally:
        con.close()
    return data, bool(data.get("idempotent")), None


def cmd_knowledge_reject(args, root: Path, store: Path):
    con = _open_write(store)
    try:
        data = knowledge_mod.reject(con, args.id, args.reviewer, note=args.note)
    finally:
        con.close()
    return data, bool(data.get("idempotent")), None


def cmd_knowledge_deprecate(args, root: Path, store: Path):
    con = _open_write(store)
    try:
        data = knowledge_mod.deprecate(con, args.id, args.reviewer, note=args.note)
    finally:
        con.close()
    return data, bool(data.get("idempotent")), None


def cmd_vlm_run(args, root: Path, store: Path):
    con = _open_write(store)
    try:
        data = vlm_mod.run_opinions(
            con,
            root,
            args.batch,
            model=args.model,
            record_ids=args.record_id,
            limit=args.limit,
            dry_run=args.dry_run,
            sleep_seconds=args.sleep,
        )
    finally:
        con.close()
    idempotent = (
        None
        if args.dry_run
        else data["candidates_written"] == 0 and data["no_opinion"] == 0 and data["skipped"] == 0
    )
    return data, idempotent, data.get("warnings") or None


_HANDLERS = {
    ("feedback", "init"): cmd_feedback_init,
    ("feedback", "ingest"): cmd_feedback_ingest,
    ("feedback", "recognize"): cmd_feedback_recognize,
    ("feedback", "export"): cmd_feedback_export,
    ("feedback", "backup"): cmd_feedback_backup,
    ("feedback", "restore"): cmd_feedback_restore,
    ("review", "list"): cmd_review_list,
    ("review", "get"): cmd_review_get,
    ("review", "submit"): cmd_review_submit,
    ("review", "confirm"): cmd_review_confirm,
    ("review", "keep-original"): cmd_review_keep_original,
    ("review", "reject"): cmd_review_reject,
    ("review", "skip"): cmd_review_skip,
    ("review", "release"): cmd_review_release,
    ("review", "cancel"): cmd_review_cancel,
    ("review", "history"): cmd_review_history,
    ("review", "summary"): cmd_review_summary,
    ("review", "submit-batch"): cmd_review_submit_batch,
    ("knowledge", "derive"): cmd_knowledge_derive,
    ("knowledge", "candidates"): cmd_knowledge_candidates,
    ("knowledge", "approve"): cmd_knowledge_approve,
    ("knowledge", "reject"): cmd_knowledge_reject,
    ("knowledge", "deprecate"): cmd_knowledge_deprecate,
    ("vlm", "run"): cmd_vlm_run,
}


def dispatch(args):
    handler = _HANDLERS[(args.group, args.command)]
    root, store = _root_store(args)
    return handler(args, root, store)


def _emit(envelope: dict, pretty: bool) -> None:
    if pretty:
        text = json.dumps(envelope, ensure_ascii=False, indent=2)
    else:
        text = json.dumps(envelope, ensure_ascii=False, separators=(",", ":"))
    print(text)


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except Exception:  # pragma: no cover - stream may not support it
            pass
    pretty = False
    try:
        parser = build_parser()
        args = parser.parse_args(argv)
        pretty = bool(getattr(args, "pretty", False))
        data, idempotent, warnings = dispatch(args)
        envelope = ok_envelope(data, idempotent=idempotent, warnings=warnings)
        _emit(envelope, pretty)
        return 0
    except FeedbackError as err:
        _emit(error_envelope(err), pretty)
        return err.exit_code
    except SystemExit:
        raise
    except sqlite3.Error as exc:
        err = db_error(exc, "数据库错误")
        _emit(error_envelope(err), pretty)
        return err.exit_code
    except Exception as exc:  # noqa: BLE001 - last-resort envelope
        err = FeedbackError("INTERNAL", f"未预期错误：{type(exc).__name__}: {exc}", {})
        _emit(error_envelope(err), pretty)
        return err.exit_code


if __name__ == "__main__":
    sys.exit(main())
