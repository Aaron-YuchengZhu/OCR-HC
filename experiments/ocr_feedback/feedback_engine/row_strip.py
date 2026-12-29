"""生成「行带对照图」：按 grid_row 把每行各格裁图横向拼接，用于人工核验行归属。

坐标自检只能证明「bbox 内 OCR == 入库 raw_ocr」，证明不了「bbox 圈到的是正确那一行」。
本工具把整表按行渲染成图片，肉眼即可判断：
- 某一行是否整行串到了上一行/下一行（行序错位）；
- 某格是否裁到了邻行/邻列的内容；
- 入库值是否与该行手写内容一致。

只读：不修改任何数据。
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from .db import open_db
from .paths import resolve_store_root

BAND_H = 72          # 行带单元格高度
LABEL_W = 520        # 左侧标签宽度
GAP = 6


def _load(con: sqlite3.Connection, batch_id: str) -> list[dict]:
    rows = con.execute(
        """SELECT r.record_id, r.image_path, r.grid_row, r.grid_col, r.field_name,
                  r.field_type, r.raw_ocr, r.final_value, r.review_status, r.bbox
           FROM review_records r
           WHERE r.batch_id = ?
           ORDER BY r.image_path, r.grid_row, r.grid_col, r.field_name""",
        (batch_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def build_strip(root: Path, batch_id: str, rows: list[dict], out_dir: Path) -> list[Path]:
    from evidence.ocr_adapter import load_recognize_module
    import cv2
    import numpy as np

    mod = load_recognize_module(root)
    written: list[Path] = []
    out_dir.mkdir(parents=True, exist_ok=True)

    by_image: dict[str, list[dict]] = {}
    for r in rows:
        by_image.setdefault(r["image_path"], []).append(r)

    for img_rel, recs in by_image.items():
        img = mod.imread_u(str(root / img_rel))
        if img is None:
            continue
        by_row: dict[int, list[dict]] = {}
        for r in recs:
            by_row.setdefault(int(r["grid_row"]), []).append(r)
        bands = []
        for gr in sorted(by_row):
            cells = []
            for r in sorted(by_row[gr], key=lambda x: int(x["grid_col"])):
                try:
                    bbox = json.loads(r["bbox"]) if r["bbox"] else None
                except (TypeError, ValueError):
                    bbox = None
                if not (isinstance(bbox, list) and len(bbox) == 4):
                    continue
                x0, y0, x1, y1 = [int(v) for v in bbox]
                crop = img[y0:y1, x0:x1]
                if crop is None or crop.size == 0:
                    continue
                h, w = crop.shape[:2]
                if h <= 0 or w <= 0:
                    continue
                scale = BAND_H / float(h)
                crop = cv2.resize(crop, (max(1, int(round(w * scale))), BAND_H))
                cells.append((r, crop))
            if not cells:
                continue
            label_lines = [f"行 {gr}"]
            for r, _c in cells:
                fin = r["final_value"]
                label_lines.append(
                    f"c{r['grid_col']} {r['field_name']}: OCR[{r['raw_ocr']}] 入库[{'' if fin is None else fin}]"
                )
            bands.append((gr, cells, label_lines))

        if not bands:
            continue
        total_w = LABEL_W + sum(c.shape[1] + GAP for _r, c in cells for _ in [0]) + GAP
        widths = []
        for _gr, cells, _l in bands:
            widths.append(sum(c.shape[1] + GAP for _r, c in cells) + GAP)
        total_w = LABEL_W + max(widths)
        total_h = len(bands) * (BAND_H + GAP) + GAP
        canvas = np.full((total_h, total_w, 3), 250, dtype=np.uint8)

        y = GAP
        for (gr, cells, label_lines), w in zip(bands, widths):
            # 左侧标签
            for i, line in enumerate(label_lines[:6]):
                cv2.putText(canvas, line, (4, y + 14 + i * 14),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.38, (40, 40, 40), 1, cv2.LINE_AA)
            x = LABEL_W
            for r, crop in cells:
                canvas[y:y + BAND_H, x:x + crop.shape[1]] = crop
                cv2.rectangle(canvas, (x, y), (x + crop.shape[1] - 1, y + BAND_H - 1), (210, 210, 210), 1)
                x += crop.shape[1] + GAP
            cv2.putText(canvas, f"row {gr}", (LABEL_W - 60, y + 16),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.45, (0, 0, 180), 1, cv2.LINE_AA)
            y += BAND_H + GAP

        name = Path(img_rel).stem.replace(" ", "_")[:40]
        out = out_dir / f"{batch_id}__{name}.png"
        ok, buf = cv2.imencode(".png", canvas)
        if ok:
            out.write_bytes(buf.tobytes())
            written.append(out)
    return written


def main(argv=None) -> int:
    import argparse

    ap = argparse.ArgumentParser(description="生成行带对照图（只读）")
    ap.add_argument("--root", required=True)
    ap.add_argument("--batch-id", default=None, help="缺省则对所有未删除批次生成")
    ap.add_argument("--out", default=None)
    args = ap.parse_args(argv)

    root = Path(args.root)
    store = resolve_store_root(root)
    con = open_db(store)
    try:
        if args.batch_id:
            batch_ids = [args.batch_id]
        else:
            batch_ids = [
                r[0] for r in con.execute(
                    "SELECT batch_id FROM batches WHERE deleted_at IS NULL ORDER BY created_at"
                ).fetchall()
            ]
        out_dir = Path(args.out) if args.out else root / "runs" / "audit_20261224" / "strips"
        all_paths = []
        for bid in batch_ids:
            rows = _load(con, bid)
            paths = build_strip(root, bid, rows, out_dir)
            all_paths.extend(paths)
            print(f"{bid}: {len(paths)} 张")
    finally:
        con.close()
    for p in all_paths:
        print(p)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
