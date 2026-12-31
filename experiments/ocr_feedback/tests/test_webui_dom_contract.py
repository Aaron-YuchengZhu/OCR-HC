"""WebUI 前端 DOM 契约测试（静态，无浏览器依赖）。

守住关键前端契约：
1. app.js 引用的全部 DOM id 必须在 index.html 存在；
2. 候选按钮按 record_id 定位行，不写 state.currentInput；
3. 行内提示容器 .row-msg 挂在每行复核值单元格里，且 clearRowMessage 已定义；
4. 状态筛选含 deferred（暂存待定）；
5. 不自动预填候选，CSV 不手动导出（实时自动交付）；
6. 本体归一 / 识别设置 / 自动交付三个新视图完整接入。
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

STATIC = Path(__file__).resolve().parents[1] / "feedback_engine" / "webui" / "static"
APP_JS = STATIC / "app.js"
INDEX_HTML = STATIC / "index.html"


def _app_js() -> str:
    return APP_JS.read_text(encoding="utf-8")


def _index_html() -> str:
    return INDEX_HTML.read_text(encoding="utf-8")


def _html_ids() -> set[str]:
    return set(re.findall(r'\bid="([^"]+)"', _index_html()))


def _els_ids() -> list[str]:
    js = _app_js()
    m = re.search(r"const els = \{(.*?)\n  \};", js, re.S)
    assert m, "找不到 app.js 的 els 映射表"
    return re.findall(r"\$\('([^']+)'\)", m.group(1))


def _direct_get_element_ids() -> list[str]:
    return sorted(set(re.findall(r"getElementById\('([^']+)'\)", _app_js())))


class TestWebuiDomContract(unittest.TestCase):
    def test_every_els_id_exists_in_html(self):
        html_ids = _html_ids()
        missing = sorted({i for i in _els_ids() if i not in html_ids})
        self.assertEqual(missing, [], f"app.js 的 els 引用了 index.html 里不存在的 id：{missing}")

    def test_every_direct_get_element_id_exists_in_html(self):
        html_ids = _html_ids()
        missing = sorted({i for i in _direct_get_element_ids() if i not in html_ids})
        self.assertEqual(missing, [], f"app.js 直接 getElementById 了不存在的 id：{missing}")

    def test_status_filter_has_deferred_option(self):
        self.assertIn('<option value="deferred">', _index_html(), "状态筛选缺少「暂存待定」选项")

    def test_row_message_container_is_rendered_per_row(self):
        js = _app_js()
        self.assertIn("rowMsg.className = 'row-msg hidden'", js)
        self.assertIn("tdInput.appendChild(rowMsg)", js)
        self.assertIn("function rowMsgFor(", js)
        self.assertIn("function setRowMessage(", js)
        self.assertIn("function clearRowMessage(", js)
        self.assertIn("clearRowMessage(cur.record_id);", js)

    def test_candidate_clicks_target_record_row_not_stale_current_input(self):
        js = _app_js()
        self.assertIn("function fillRowValue(", js)
        for bad in (
            "state.currentInput.value = c.value;",
            "state.currentInput.value = s.truth;",
            "state.currentInput.value = ruleVal;",
        ):
            self.assertNotIn(bad, js, f"仍有候选按钮直接写 state.currentInput：{bad}")
        self.assertGreaterEqual(js.count("fillRowValue(cur.record_id"), 4)
        self.assertIn("function toggleCandidatePopover(", js)

    def test_validation_error_is_rendered_inline_with_dict_fix(self):
        js = _app_js()
        self.assertIn("setRowMessage(cur.record_id, fieldErr, dictFixAction(cur, checkVal));", js)
        self.assertIn("function dictFixAction(", js)
        self.assertIn("function addDictAndDecide(", js)
        self.assertIn("label: '＋ 加字典并确认'", js)

    def test_defer_and_release_actions_exist(self):
        js = _app_js()
        self.assertIn("const action = isDeferred ? 'release' : 'skip';", js)
        self.assertIn("function removeItemFromList(", js)
        self.assertIn("deferred: '暂存待定'", js)

    def test_multiselect_actions_are_unified(self):
        """勾选多行后确认/舍弃/暂存/一键 NA 均走同一批量处理器，无独立批量确认按钮。"""
        html = _index_html()
        js = _app_js()
        self.assertNotIn('id="batchConfirmBtn"', html)
        self.assertNotIn("batchConfirmBtn", js)
        self.assertIn("async function batchDecide(kind)", js)
        self.assertIn("if (state.selected.size) { batchDecide('confirm'); return; }", js)
        self.assertIn("if (state.selected.size) batchDecide('reject');", js)
        self.assertIn("if (state.selected.size) { batchDecide('na'); return; }", js)
        self.assertIn("if (state.selected.size) batchDecide(action);", js)

    def test_order_wide_crop_toggle_and_visual_guard(self):
        """订单编号扁长框：独立开关，实线标准格+虚线扩展区，落库 bbox 不变。"""
        html = _index_html()
        js = _app_js()
        self.assertIn('id="orderWideBtn"', html)
        self.assertIn("function orderWideBox(bbox, widthLimit)", js)
        self.assertIn("const wideOn = cur.field_name === '订单编号' && state.orderWideOn;", js)
        self.assertIn("syncOrderWideButton(state.current)", js)
        self.assertIn("localStorage.setItem(ORDER_WIDE_KEY", js)
        self.assertIn("ctx.strokeStyle = '#22d3ee';", js)
        self.assertIn("ctx.strokeStyle = '#f59e0b';", js)

    def test_no_auto_prefill_and_no_manual_csv_export(self):
        """候选不自动预填；CSV 由实时自动交付产出，不提供手动导出。"""
        js = _app_js()
        self.assertIn("function prefillFor(it)", js)
        self.assertIn("return '';", js)
        self.assertNotIn("best.auto_fill", js)
        self.assertNotIn("/export.csv", js)
        self.assertIn("function loadDelivery(", js)

    def test_column_grouped_review_and_new_views(self):
        html = _index_html()
        js = _app_js()
        for vid in ("ontologyView", "settingsView", "deliveryView", "fieldChips", "candidatePopover"):
            self.assertIn(f'id="{vid}"', html, f"缺少 {vid}")
        self.assertIn("function renderFieldChips(", js)
        self.assertIn("function loadOntology(", js)
        self.assertIn("function loadSettings(", js)
        self.assertIn("function loadDelivery(", js)
        self.assertIn("column_rule_error", js)
        self.assertNotIn("tdMap", js)


if __name__ == "__main__":
    unittest.main()
