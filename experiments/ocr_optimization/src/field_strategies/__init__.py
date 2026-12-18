# -*- coding: utf-8 -*-
"""OCR-HC 第三轮：业务约束驱动的字段级候选策略（只读生产数据）。

六个模块：
  quantity_inference  孤立0/.5 + 多视图候选（只产候选，不覆盖原值）
  quantity_validation 1127 两个数量真错的单元验证
  order_match         订单闭集 <=1 候选自动采用，多候选复核
  lens_parser         折射率/材料/面型/后缀 + 守卫二次归一 + 直径派生视图
  process_match       有限词典 + 短码吸附，防雾膜!=防滑膜
  dispatcher          统一状态枚举（exact_match/corrected_candidate/
                      manual_review/unresolved/no_change）
"""
from . import quantity_inference, quantity_validation, order_match, lens_parser, process_match, dispatcher

__all__ = ["quantity_inference", "quantity_validation", "order_match",
           "lens_parser", "process_match", "dispatcher"]
