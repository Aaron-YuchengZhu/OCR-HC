# 实验数据说明

- **原始图片不在此目录**：基线图片在生产目录 `data/source/手写生产表/加硬生产记录表/生产记录表1127夜班.jpg`。
- **Golden 不在此目录**：`production/加硬表识别/data/golden.json`（零改）。
- 本目录的 `artifacts/` 保存逐格 crop、视图、OCR 原始输出等中间产物，**全部 .gitignore，不进 Git**。
- 不复制 OCR 模型：一律用 `_pkgs/rapidocr/models/` 下的 PP-OCRv6 模型。
