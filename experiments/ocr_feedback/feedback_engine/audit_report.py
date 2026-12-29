"""生成「人工复核清单」HTML（只读，不改库）。

把审计清单中未隔离批次（有效数据）的条目渲染成可点链接的表格，
方便逐格回 WebUI 复核。
"""

from __future__ import annotations

import collections
import csv
import html
from pathlib import Path

CSS = """
body{font-family:"Microsoft YaHei",sans-serif;background:#f6f7f9;margin:0;padding:24px;color:#1c1e21}
h1{font-size:20px}
h2{font-size:16px;margin-top:30px;color:#0b5cad}
table{border-collapse:collapse;width:100%;background:#fff;box-shadow:0 1px 3px rgba(0,0,0,.08);font-size:13px}
th,td{padding:7px 9px;border-bottom:1px solid #e4e6eb;text-align:left;vertical-align:top}
th{background:#eef1f5;position:sticky;top:0;font-weight:600}
.abn{color:#c0392b;font-weight:600}.rev{color:#b7791f}
.tag{display:inline-block;padding:1px 6px;border-radius:3px;font-size:12px;background:#eef1f5;margin-right:4px}
a{color:#0b5cad;text-decoration:none}a:hover{text-decoration:underline}
.note{background:#fff8e1;border-left:4px solid #f0ad4e;padding:12px 16px;margin:16px 0;line-height:1.8;font-size:13px}
.stats{background:#fff;border-left:4px solid #0b5cad;padding:12px 16px;margin:16px 0;font-size:13px;line-height:1.9}
"""


def build(csv_path: Path, out_path: Path, only_live: bool = True) -> Path:
    rows = list(csv.DictReader(csv_path.open(encoding="utf-8-sig")))
    if only_live:
        rows = [r for r in rows if r.get("批次已隔离") == "否"]
    else:
        rows = [r for r in rows if r.get("批次已隔离") == "是"]

    by_batch: dict[str, list[dict]] = collections.defaultdict(list)
    for r in rows:
        by_batch[r["batch_id"]].append(r)

    e = html.escape
    parts = [
        "<!DOCTYPE html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\">",
        "<title>审计复核清单</title><style>", CSS, "</style></head><body>",
        "<h1>全量一致性审计 · 人工复核清单</h1>",
        "<div class=\"note\"><b>只读审计，未修改任何入库数据。</b><br>",
        "「建议修正值」= bbox 内重跑 OCR 的读数，<b>仅供参考</b> —— OCR 会漏读尾数"
        "（173 被读成 17），<b>不要机械照抄改数</b>，请点「定位」看图确认。<br>",
        "<b>异常</b> = 已有客观证据（跨批次交叉验证确认的行序错位 / 表头行被当数据行 / 真漏识）；",
        "<b>待人工复核</b> = 规则无法判定对错，必须看图。</div>",
    ]

    n_abn = sum(1 for r in rows if r["结论"] == "异常")
    n_rev = sum(1 for r in rows if r["结论"] != "异常")
    parts.append(
        f"<div class=\"stats\">本清单共 <b>{len(rows)}</b> 条："
        f"<span class=\"abn\">异常 {n_abn}</span> · "
        f"<span class=\"rev\">待人工复核 {n_rev}</span></div>"
    )

    for bid, items in by_batch.items():
        name = e(items[0]["原材料名称"])
        parts.append(
            f"<h2>{e(bid)} · {name} "
            f"<span class=\"tag\">未隔离批次</span>"
            f"<span class=\"tag\">{len(items)} 条</span></h2>"
        )
        parts.append(
            "<table><tr><th>行·列</th><th>字段</th><th>OCR识别值</th>"
            "<th>图片可见值</th><th>当前入库值</th><th>疑似原因</th>"
            "<th>建议修正值</th><th>结论</th><th>复核</th></tr>"
        )
        for r in items:
            cls = "abn" if r["结论"] == "异常" else "rev"
            link = e(r.get("复核入口", ""))
            parts.append(
                "<tr>"
                f"<td>{e(r['grid_row'])}·{e(r['grid_col'])}</td>"
                f"<td>{e(r['字段'])}</td>"
                f"<td>{e(r['OCR识别值'])}</td>"
                f"<td>{e(r['图片可见值'])}</td>"
                f"<td><b>{e(r['当前入库值'])}</b></td>"
                f"<td>{e(r['疑似原因'])}</td>"
                f"<td>{e(r['建议修正值']) or '待人工复核'}</td>"
                f"<td class=\"{cls}\">{e(r['结论'])}</td>"
                f"<td><a href=\"{link}\" target=\"_blank\">定位 →</a></td>"
                "</tr>"
            )
        parts.append("</table>")

    parts.append("</body></html>")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("".join(parts), encoding="utf-8")
    return out_path


def main() -> int:
    import argparse

    ap = argparse.ArgumentParser(description="生成审计复核清单 HTML（只读）")
    ap.add_argument("--root", required=True)
    ap.add_argument("--csv", default=None)
    ap.add_argument("--out", default=None)
    ap.add_argument("--all", action="store_true", help="包含已隔离批次")
    args = ap.parse_args()

    root = Path(args.root)
    base = root / "runs" / "audit_20261224"
    csv_path = Path(args.csv) if args.csv else base / "异常清单.csv"
    out_path = Path(args.out) if args.out else base / "复核清单.html"
    p = build(csv_path, out_path, only_live=not args.all)
    print(p)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
