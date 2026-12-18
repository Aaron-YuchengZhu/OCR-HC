# -*- coding: utf-8 -*-
"""Step 7 —— 评估 101 格回归（独立 / 组合两口径）。

读 artifacts/third_round/results_1127.json（run_third_round.py 产物），不重跑 OCR。
指标：命中 / 新增（原错→策略对）/ 误纠（原对→策略错）/ 推荐 / 复核 / 未解析。
真值统一 business_hit（sheet27 + owner 覆盖层）。
"""
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
from kernel_setup import bootstrap       # noqa: E402
C = bootstrap()
from business_truth import business_hit  # noqa: E402

SRC = C["ARTIFACTS"] / "third_round" / "results_1127.json"
OUT = C["ARTIFACTS"] / "third_round" / "evaluation_1127.json"


def hit(cell, key):
    return business_hit(cell[key], {cell["field"]: cell["truth"]}, cell["field"])


def metric(cells):
    total = len(cells)
    base_hit = sum(1 for c in cells if hit(c, "base"))
    strat_hit = sum(1 for c in cells if hit(c, "chosen"))
    new = sum(1 for c in cells if not hit(c, "base") and hit(c, "chosen"))
    false = sum(1 for c in cells if hit(c, "base") and not hit(c, "chosen"))
    recommended = sum(1 for c in cells if c["recommended"] is not None)
    # 复核 = 策略显式 manual_review，或有候选但未自动采用（镜片/数量只产候选）
    manual = sum(1 for c in cells
                 if c["status"] == "manual_review"
                 or (c["recommended"] is None and c["candidates"]))
    unresolved = sum(1 for c in cells if c["status"] == "unresolved")
    return {
        "total": total,
        "baseline_hits": base_hit,
        "strategy_hits": strat_hit,
        "new_corrections": new,
        "false_corrections": false,
        "false_rate": round(false / total, 4) if total else 0.0,
        "recommended": recommended,
        "manual_review": manual,
        "unresolved": unresolved,
        "baseline_accuracy": round(base_hit / total, 4) if total else 0.0,
        "strategy_accuracy": round(strat_hit / total, 4) if total else 0.0,
    }


def main():
    data = json.load(open(SRC, encoding="utf-8"))
    out = {
        "meta": data["meta"],
        "independent": metric(data["independent"]),
        "combined": metric(data["combined"]),
    }
    json.dump(out, open(OUT, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print("evaluate_third_round OK:", OUT)
    for mode in ("independent", "combined"):
        m = out[mode]
        print("  %-12s hit %d->%d new=%d false=%d recommended=%d review=%d unresolved=%d" %
              (mode, m["baseline_hits"], m["strategy_hits"], m["new_corrections"],
               m["false_corrections"], m["recommended"], m["manual_review"],
               m["unresolved"]))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
