# -*- coding: utf-8 -*-
"""从 2026年12月份发货计划和生产12-4-1.xlsx 的存货名称中提取加工缩写。

用法：python 提取加工名称缩写.py
输出：加工名称缩写.csv / 加工名称缩写.md
自检：python 提取加工名称缩写.py --selftest
"""
import csv, re, sys
from collections import Counter, defaultdict

sys.stdout.reconfigure(encoding="utf-8")

SRC = "2026年12月份发货计划和生产12-4-1.xlsx"
SHEETS = ["国际未完成", "国内未完成", "国际已完成", "国内已完成",
          "国际包装已换好", "国内包装已换好", "本月国际发货", "本月国内发货", "暂停订单"]
H = 7  # 0-based -> H 列「存货名称」

# 规范名 -> (类别, 匹配模式[同义写法], 含义)
KNOWN = {
    # ===== 镀膜 / 膜系 =====
    "PSH-HT":     ("镀膜膜系", ["PSH-HT", "PSHHT"], "P 面 SH-HT 复合膜系"),
    "PSH-HT+CSD": ("镀膜膜系", ["PSH-HT+CSD"], "PSH-HT 再叠 CSD 膜"),
    "SH-HT":      ("镀膜膜系", ["SH-HT", "SHHT"], "SH-HT 复合膜系（SH 面 + HT 顶层）"),
    "SH-HT+CSD":  ("镀膜膜系", ["SH-HT+CSD"], "SH-HT 再叠 CSD 膜"),
    "EMI":        ("镀膜膜系", ["EMI"], "防电磁辐射膜（Electromagnetic Interference）"),
    "PEMI":       ("镀膜膜系", ["PEMI"], "P 面 EMI"),
    "HC":         ("镀膜膜系", ["HC"], "加硬膜（Hard Coating）"),
    "PHC":        ("镀膜膜系", ["PHC"], "P 面 HC"),
    "HCT":        ("镀膜膜系", ["HCT"], "HC + T（含 T 层）"),
    "CSD":        ("镀膜膜系", ["CSD"], "CSD 膜系（备注写「莱宝绿膜」）"),
    "IR-P":       ("镀膜膜系", ["IR-P"], "抗红外膜，P 面"),
    "IR-O":       ("镀膜膜系", ["IR-O"], "抗红外膜，O 面"),
    "AG":         ("镀膜膜系", ["AG"], "AG 防眩膜"),
    "OD":         ("镀膜膜系", ["OD"], "防蓝光 OD 膜"),
    "ID":         ("镀膜膜系", ["ID"], "防蓝光 ID 膜"),
    "DMO":        ("镀膜膜系", ["DMO"], "DMO 膜"),
    "SOMO":       ("镀膜膜系", ["SOMO"], "SOMO 膜"),
    "ESL":        ("镀膜膜系", ["ESL"], "ESL 膜"),
    "T90":        ("镀膜膜系", ["T90"], "T90 膜"),
    # ===== UV 截止 =====
    "UV++":  ("UV截止", ["UV++", "V++"], "UV++ 高截止"),
    "UV400": ("UV截止", ["UV400"], "UV400 截止"),
    "UV406": ("UV截止", ["UV406"], "UV406 截止"),
    "UV420": ("UV截止", ["UV420"], "UV420 截止"),
    "UV380": ("UV截止", ["UV380"], "UV380 截止"),
    "UV345": ("UV截止", ["UV345"], "UV345 截止"),
    "UV3G":  ("UV截止", ["UV3G"], "UV3G 截止"),
    "UV":    ("UV截止", ["UV"], "UV 系列（泛称）"),
    # ===== 单体 / 材料 =====
    "MR-8":  ("单体材料", ["MR-8"], "MR-8 单体"),
    "MR-7":  ("单体材料", ["MR-7"], "MR-7 单体"),
    "MR-10": ("单体材料", ["MR-10"], "MR-10 单体"),
    "MR74":  ("单体材料", ["MR74"], "MR74 单体"),
    "MR7":   ("单体材料", ["MR7"], "MR7 单体"),
    "MR10":  ("单体材料", ["MR10"], "MR10 单体"),
    "MR170": ("单体材料", ["MR170"], "MR170 单体"),
    "MR95":  ("单体材料", ["MR95"], "MR95 单体"),
    "PC":    ("单体材料", ["PC"], "PC 片（聚碳酸酯）"),
    "TAC":   ("单体材料", ["TAC"], "TAC 片"),
    "ASA":   ("单体材料", ["ASA"], "ASA 片"),
    "MMA":   ("单体材料", ["MMA"], "MMA 片"),
    "KP":    ("单体材料", ["KP"], "KP 抗疲劳渐进基片"),
    "BASE":  ("单体材料", ["BASE", "Base"], "600Base 偏光基片"),
    "BLOKZ": ("单体材料", ["BLOKZ"], "BLOKZ BOOST 膜变"),
    "BOOST": ("单体材料", ["BOOST", "Boost"], "BLOKZ BOOST 膜变"),
    # ===== 型号 / 客户代号 =====
    "PLUS":       ("型号代号", ["PLUS"], "PLUS 系列"),
    "HIVEX60":    ("型号代号", ["HIVEX60", "Hivex60"], "Hivex60"),
    "COLORBOOST": ("型号代号", ["COLORBOOST", "Colorboost"], "Colorboost 染色"),
    "BLUE17":     ("型号代号", ["BLUE17", "Blue17"], "Blue17"),
    "VB15": ("型号代号", ["VB15"], "偏光片型号"), "VB16": ("型号代号", ["VB16"], "偏光片型号"),
    "G15": ("型号代号", ["G15"], "偏光片型号"), "G16": ("型号代号", ["G16"], "偏光片型号"),
    "G30": ("型号代号", ["G30"], "偏光片型号"), "G40": ("型号代号", ["G40"], "偏光片型号"),
    "G45": ("型号代号", ["G45"], "偏光片型号"), "G50": ("型号代号", ["G50"], "偏光片型号"),
    "G70": ("型号代号", ["G70"], "偏光片型号"),
    "B15": ("型号代号", ["B15"], "偏光片型号"), "B16": ("型号代号", ["B16"], "偏光片型号"),
    "B17": ("型号代号", ["B17"], "偏光片型号"), "B50": ("型号代号", ["B50"], "偏光片型号"),
    "S15": ("型号代号", ["S15"], "偏光片型号"), "Y30": ("型号代号", ["Y30"], "偏光片型号"),
    "Y33": ("型号代号", ["Y33"], "偏光片型号"),
    "CF": ("型号代号", ["CF"], "型号"), "C9": ("型号代号", ["C9"], "C9 膜代号"),
    "M2": ("型号代号", ["M2"], "M2 变体"),
    "XJP": ("型号代号", ["XJP"], "客户专供"), "HK": ("型号代号", ["HK"], "客户专供"),
    "WP": ("型号代号", ["WP"], "客户专供"), "RW": ("型号代号", ["RW"], "客户专供"),
    "MEI": ("型号代号", ["MEI"], "MEI 专供"), "GT": ("型号代号", ["GT"], "客户专供"),
    "BG": ("型号代号", ["BG"], "客户专供"), "NU": ("型号代号", ["NU"], "NU/UP 变体"),
    "UP": ("型号代号", ["UP"], "UP 变体"), "EX": ("型号代号", ["EX"], "朝日 EX"),
}

PATS = sorted(((p.upper(), k) for k, v in KNOWN.items() for p in v[1]), key=lambda x: -len(x[0]))
ASCII_RUN = re.compile(r"[A-Za-z][A-Za-z0-9+\-]*")


def split_runs(s):
    """只在 ASCII 字母段内做最长匹配；中文/数字/符号是天然分隔符。

    这样 `1.74￠75非球面基片(UV++)PSH-HTMR74` 切成 UV++ / PSH-HT / MR74，
    而 `HC/凸面EMI` 切成 HC / EMI（"凸面" 是中文，天然断开）。
    """
    hits = []
    for m in ASCII_RUN.finditer(s):
        up = m.group(0).upper()
        i = 0
        while i < len(up):
            for pat, key in PATS:
                if up.startswith(pat, i):
                    hits.append(key)
                    i += len(pat)
                    break
            else:
                j = i + 1
                while j < len(up) and up[j].isalpha():
                    j += 1
                i = j
    return hits


def selftest():
    cases = {
        "1.74￠75非球面基片(UV++)PSH-HTMR74": ["UV++", "PSH-HT", "MR74"],
        "1.56￠75/28平顶双光模块HC/凸面EMI": ["HC", "EMI"],
        "1.60￠75非球面基片PLUS PSH-HT+CSD MR-8": ["PLUS", "PSH-HT+CSD", "MR-8"],
        "1.67￠75偏光球面模块G16HC MR10": ["G16", "HC", "MR10"],
        "1.74￠70球面模块HC/凸面PEMI MR74": ["HC", "PEMI", "MR74"],
        "1.60￠75非球面基片(UV++)SH-HT-2 MR-8": ["UV++", "SH-HT", "MR-8"],
    }
    for name, want in cases.items():
        got = split_runs(name)
        assert got == want, f"{name}\n  want {want}\n  got  {got}"
    print(f"selftest ok ({len(cases)} cases)")


def main():
    from openpyxl import load_workbook
    counts, by_sheet = Counter(), defaultdict(Counter)
    examples = defaultdict(list)
    n_rows = 0

    wb = load_workbook(SRC, data_only=True, read_only=True)
    for sh in SHEETS:
        ws = wb[sh]
        for row in ws.iter_rows(min_row=3, max_col=ws.max_column, values_only=True):
            if H >= len(row) or not isinstance(row[H], str):
                continue
            s = row[H].replace("\xa0", " ").strip()
            if not s:
                continue
            n_rows += 1
            for h in set(split_runs(s)):
                counts[h] += 1
                by_sheet[h][sh] += 1
                if len(examples[h]) < 2 and s not in examples[h]:
                    examples[h].append(s)

    rows = []
    for k, (cat, _pats, desc) in KNOWN.items():
        if not counts[k]:
            continue
        rows.append({"缩写": k, "类别": cat, "含义": desc, "出现次数": counts[k],
                     "覆盖表数": len(by_sheet[k]),
                     "示例存货名称": examples[k][0] if examples[k] else ""})
    rows.sort(key=lambda r: (r["类别"], -r["出现次数"]))

    with open("加工名称缩写.csv", "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["缩写", "类别", "含义", "出现次数", "覆盖表数", "示例存货名称"])
        w.writeheader()
        w.writerows(rows)

    ORDER = ["镀膜膜系", "UV截止", "单体材料", "型号代号"]
    md = ["# 加工名称缩写清单\n",
          f"来源：`{SRC}` 的 9 张明细表 H 列（存货名称），"
          f"共扫描 **{n_rows:,}** 行有效存货名称，切出 **{len(rows)}** 个缩写。\n",
          "> 缩写在实际数据里是**粘连**在中文名里的，例如 "
          "`1.74￠75非球面基片(UV++)PSH-HTMR74` 同时含 `UV++`、`PSH-HT`、`MR74`。"
          "下表按「最长匹配」切分统计，同一行重复出现的同一缩写只计 1 次。\n"]
    for cat in ORDER:
        sub = [r for r in rows if r["类别"] == cat]
        if not sub:
            continue
        md.append(f"\n## {cat}（{len(sub)} 个）\n")
        md.append("| 缩写 | 含义 | 出现行数 | 覆盖表数 | 示例存货名称 |")
        md.append("|---|---|---:|---:|---|")
        for r in sub:
            md.append(f"| `{r['缩写']}` | {r['含义']} | {r['出现次数']:,} | "
                      f"{r['覆盖表数']} | {r['示例存货名称'][:46]} |")
    open("加工名称缩写.md", "w", encoding="utf-8").write("\n".join(md))
    print(f"rows={len(rows)} scanned={n_rows}")


if __name__ == "__main__":
    selftest()
    if "--selftest" not in sys.argv:
        main()
