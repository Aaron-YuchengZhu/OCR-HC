# 给 DeepSeek：删除外层旧目录

## 背景

`F:/WorkSpace/镀膜加硬/OCR-HC/` 已迁成独立 git repo（branch master，GitHub `Aaron-YuchengZhu/OCR-HC`），所有需要的东西都在里面并已 push。外层的 `F:/WorkSpace/镀膜加硬/` 只剩旧仓库和冗余副本，可以删。

## 任务

删除 `F:/WorkSpace/镀膜加硬/` 下**除 `OCR-HC/` 子目录以外的所有内容**（包括文件与目录：`.git/`、`.gitignore`、`.deploy/`、`.workbuddy/`、`debug.log`、`_pkgs/`、`output/`、`加硬表识别/`、`标注/`、`标注集/`、`源素材/`、`过程记录/`、`状态与方案.md`、`素材库*.json`、`加工名称缩写.csv`、三份 11 月表、发货计划 xlsx）。

## 删除前先验证（缺任一项就停手并报告）

1. `F:/WorkSpace/镀膜加硬/OCR-HC/.git` 是目录（不是 `gitdir:` 指针文件），`git -C F:/WorkSpace/镀膜加硬/OCR-HC status --short` 无输出。
2. `OCR-HC/golden/` 下有 `11月加硬生产记录表.xlsx`、`11月镀膜报表.xlsx`、`11月加镀日报表.xls`。
3. `OCR-HC/加硬表识别/scripts/recognize.py` 存在，`OCR-HC/_pkgs/` 存在。
4. `F:/WorkSpace/.dsh-deploy/` **不在待删范围内**（SSH key 在这里，OCR-HC 的 git push 依赖它）。

## 删除后验证

- `git -C F:/WorkSpace/镀膜加硬/OCR-HC status --short` 仍无输出。
- `git -C F:/WorkSpace/镀膜加硬/OCR-HC push origin master` 显示 Everything up-to-date。

## 红线

- 不要删 `OCR-HC/` 本身及其任何内容。
- 不要删 `F:/WorkSpace/.dsh-deploy/`。
- 不要删 `F:/WorkSpace/镀膜加硬/OCR-HC/.git/`。
