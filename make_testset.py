# -*- coding: utf-8 -*-
"""从源素材分层留出独立测试集（固定种子，可复现）。

注意：41 张全部参与过调优，且 1127夜班 有用户手写金标准——这不是严格独立测试集，
是「留出复核集」。排除金标准表避免答案泄漏。输出 测试集/ 目录（源图副本，不动原文）。
"""
import os, glob, random, shutil
ROOT = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(ROOT, "源素材", "手写生产表")
DST = os.path.join(ROOT, "测试集")
GOLD = "生产记录表1127夜班.jpg"   # 用户手写金标准，排除
SEED = 20261209
random.seed(SEED)

GROUPS = {
    "加硬生产记录表": 2,
    "检验日报表": 8,
    "检验日报表汇总版": 1,
}

manifest = []
for grp, n in GROUPS.items():
    files = [f for f in sorted(glob.glob(os.path.join(SRC, grp, "*.jpg")))
             if os.path.basename(f) != GOLD]
    picked = random.sample(files, min(n, len(files)))
    dest_dir = os.path.join(DST, grp)
    os.makedirs(dest_dir, exist_ok=True)
    for f in picked:
        shutil.copy2(f, os.path.join(dest_dir, os.path.basename(f)))
        manifest.append((grp, os.path.basename(f)))
    print("%s: 源%d 留%d" % (grp, len(files), len(picked)))

with open(os.path.join(DST, "测试集说明.md"), "w", encoding="utf-8") as fp:
    fp.write("# 测试集说明\n\n")
    fp.write("- 划分：固定种子 %d 分层抽样，加硬2 / 日报8 / 汇总1，共 %d 张。\n" % (SEED, len(manifest)))
    fp.write("- 排除 `生产记录表1127夜班.jpg`（用户手写金标准，避免答案泄漏）。\n")
    fp.write("- **非严格独立测试集**：41 张源图全部参与过参数调优，此集是「留出复核集」，")
    fp.write("用于按固化标准端到端跑一遍看真实水位，不能当无偏准确率。\n")
    fp.write("- 复现：删除本目录后重跑 `python make_testset.py`。\n\n")
    fp.write("| 类别 | 文件 |\n| --- | --- |\n")
    for grp, name in manifest:
        fp.write("| %s | %s |\n" % (grp, name))
print("DONE -> 测试集/ (%d 张)" % len(manifest))
