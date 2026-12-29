"""日报表拆格约束：表头行/废行识别。"""

from __future__ import annotations

from feedback_engine import grid_constraints as gc


def _rec(field: str, text: str, ftype: str = "text") -> dict:
    return {"field_name": field, "raw_ocr": text, "field_type": ftype}


def test_header_row_detected_from_truncated_printed_names():
    """旧批次 row1 把表头拆成 20 格，截断的列名/表头词也应命中。"""
    rows = [
        _rec("镀膜工号", "检验"),
        _rec("炉号", "炉号"),
        _rec("订单编号", "订单编号"),
        _rec("镜片种类", "镜片种类"),
        _rec("加工要求", "加工"),
        _rec("检验数量", "检验"),
        _rec("加硬点划伤", "加硬"),
        _rec("伤", "镀膜"),
        _rec("点子", "片"),
    ]
    assert gc.is_header_row(rows) is True
    assert gc.header_hits(rows) >= 3


def test_data_row_not_treated_as_header():
    rows = [
        _rec("镀膜工号", "96", "number"),
        _rec("炉号", "10", "number"),
        _rec("订单编号", "m= 0lzh yl"),
        _rec("镜片种类", "CMRHO"),
        _rec("加工要求", "th"),
        _rec("检验数量", "110", "number"),
    ]
    assert gc.is_header_row(rows) is False
    assert gc.is_junk_row(rows) is False


def test_junk_row_detected():
    rows = [
        _rec("订单编号", "—"),
        _rec("镜片种类", "L"),
        _rec("加工要求", "_"),
        _rec("检验数量", "一"),
    ]
    assert gc.is_header_row(rows) is False
    assert gc.is_junk_row(rows) is True


def test_classify_rows_groups_by_image_and_row():
    records = [
        {"image_path": "a.jpg", "grid_row": 1, **_rec("炉号", "炉号")},
        {"image_path": "a.jpg", "grid_row": 1, **_rec("订单编号", "订单编号")},
        {"image_path": "a.jpg", "grid_row": 1, **_rec("镜片种类", "镜片种类")},
        {"image_path": "a.jpg", "grid_row": 2, **_rec("订单编号", "DA2T0A")},
        {"image_path": "a.jpg", "grid_row": 2, **_rec("检验数量", "110", "number")},
    ]
    out = gc.classify_rows(records, kind="daily")
    assert out[("a.jpg", 1)][0] == "header"
    assert out[("a.jpg", 2)][0] == "valid"


def test_hard_kind_not_classified():
    records = [{"image_path": "a.jpg", "grid_row": 1, **_rec("炉号", "炉号")}]
    assert gc.classify_rows(records, kind="hard") == {}


def test_snap_bbox_uses_row_and_col_consensus():
    records = []
    # 同行 y=[100,180]、同列 x=[200,320] 的多数格
    for row in (1, 2):
        for col in (0, 1, 2):
            records.append({"image_path": "a.jpg", "grid_row": row, "grid_col": col,
                            "bbox": [200 + col * 120, 100 + (row - 1) * 80,
                                     320 + col * 120, 180 + (row - 1) * 80]})
    # 单格拆歪
    records[2]["bbox"] = [250, 130, 400, 220]
    out = gc.snap_bbox(records, image_path="a.jpg", grid_row=1, grid_col=2,
                       current=records[2]["bbox"])
    assert out == [440, 100, 560, 180]
