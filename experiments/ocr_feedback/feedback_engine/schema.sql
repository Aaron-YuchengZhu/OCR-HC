CREATE TABLE IF NOT EXISTS schema_meta (
  key   TEXT PRIMARY KEY,
  value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS batches (
  batch_id         TEXT PRIMARY KEY,            -- 'b_' || substr(evidence_sha256,1,16)
  evidence_sha256  TEXT NOT NULL UNIQUE,        -- 规范化 evidence JSON 的 sha256
  source_dir       TEXT NOT NULL,               -- 相对 project_root
  output_dir       TEXT NOT NULL,               -- 相对 project_root
  recognize_sha256 TEXT,                        -- 生产 recognize.py 或 EXE 的 sha256（未知为 NULL）
  ocr_engine       TEXT,                        -- 'exe:<sha8>' | 'source:<sha8>' | 'fixture:<name>'
  evidence_schema  TEXT NOT NULL,               -- 如 'ocr_evidence/v1'
  created_at       TEXT NOT NULL,
  note             TEXT,
  deleted_at       TEXT                          -- 软删除时间；删除后从列表隐藏，追加审计表不动
);

CREATE TABLE IF NOT EXISTS images (
  image_id  TEXT PRIMARY KEY,                   -- 'img_' || substr(sha256(batch_id||'|'||rel_path),1,16)
  batch_id  TEXT NOT NULL REFERENCES batches(batch_id) ON DELETE RESTRICT,
  rel_path  TEXT NOT NULL,                      -- 相对 project_root，POSIX 分隔符
  sha256    TEXT NOT NULL,                      -- 文件内容哈希
  width     INTEGER,
  height    INTEGER,
  kind      TEXT NOT NULL CHECK (kind IN ('hard','daily','summary','unknown')),
  UNIQUE (batch_id, rel_path)
);

CREATE TABLE IF NOT EXISTS review_records (
  record_id             TEXT PRIMARY KEY,
  batch_id              TEXT NOT NULL REFERENCES batches(batch_id) ON DELETE RESTRICT,
  image_id              TEXT NOT NULL REFERENCES images(image_id) ON DELETE RESTRICT,
  image_path            TEXT NOT NULL,          -- 相对 project_root
  crop_path             TEXT,
  grid_row              INTEGER NOT NULL DEFAULT 0 CHECK (grid_row >= 0),
  grid_col              INTEGER NOT NULL DEFAULT 0 CHECK (grid_col >= 0),
  bbox                  TEXT,                   -- 提取时记录的真实格坐标 [x0,y0,x1,y1]（JSON）
  field_name            TEXT NOT NULL,
  field_type            TEXT NOT NULL CHECK (field_type IN ('number','text','header','derived')),
  raw_ocr               TEXT NOT NULL,
  original_value        TEXT,
  rule_value            TEXT,
  final_value           TEXT,
  human_corrected_value TEXT,
  confidence            REAL CHECK (confidence IS NULL OR (confidence >= 0 AND confidence <= 1)),
  agree                 INTEGER CHECK (agree IS NULL OR agree IN (0,1)),
  six_view_candidates   TEXT,                   -- JSON 数组或 NULL
  views_source          TEXT NOT NULL DEFAULT 'unavailable'
                        CHECK (views_source IN ('adapter','baseline','unavailable')),
  business_rule_flags   TEXT NOT NULL DEFAULT '[]',
  suggested_candidates  TEXT NOT NULL DEFAULT '[]',
  review_status         TEXT NOT NULL DEFAULT 'pending'
                        CHECK (review_status IN ('pending','confirmed','corrected','keep_original','rejected','cancelled')),
  correction_type       TEXT NOT NULL DEFAULT 'none'
                        CHECK (correction_type IN ('none','adopt_candidate','manual_input')),
  reviewer              TEXT,
  created_at            TEXT NOT NULL,
  reviewed_at           TEXT,
  decision_seq          INTEGER NOT NULL DEFAULT 0 CHECK (decision_seq >= 0),
  content_sha256        TEXT NOT NULL,
  UNIQUE (batch_id, image_id, grid_row, grid_col, field_name),
  CHECK (review_status <> 'pending' OR (reviewed_at IS NULL AND decision_seq = 0)),
  CHECK (review_status NOT IN ('confirmed','corrected','keep_original','rejected')
         OR (reviewed_at IS NOT NULL AND decision_seq >= 1)),
  CHECK (review_status <> 'corrected' OR correction_type <> 'none'),
  CHECK (review_status <> 'confirmed' OR correction_type = 'none'),
  CHECK (review_status <> 'cancelled' OR decision_seq = 0),
  CHECK (review_status <> 'pending' OR human_corrected_value IS NULL)
);

CREATE INDEX IF NOT EXISTS idx_rr_batch_status ON review_records(batch_id, review_status);
CREATE INDEX IF NOT EXISTS idx_rr_status       ON review_records(review_status);
CREATE INDEX IF NOT EXISTS idx_rr_image        ON review_records(image_id);
CREATE INDEX IF NOT EXISTS idx_rr_field        ON review_records(field_name);
CREATE INDEX IF NOT EXISTS idx_rr_reviewed_at  ON review_records(reviewed_at);

-- 原始 OCR 与身份字段不可变
CREATE TRIGGER IF NOT EXISTS trg_rr_immutable
BEFORE UPDATE OF record_id, batch_id, image_id, image_path, grid_row, grid_col,
                 field_name, field_type, raw_ocr, original_value, rule_value,
                 content_sha256, created_at
ON review_records
BEGIN
  SELECT RAISE(ABORT, 'IMMUTABLE_FIELD');
END;

CREATE TABLE IF NOT EXISTS correction_records (
  correction_id     TEXT PRIMARY KEY,
  record_id         TEXT NOT NULL REFERENCES review_records(record_id) ON DELETE RESTRICT,
  decision_seq      INTEGER NOT NULL CHECK (decision_seq >= 1),
  raw_ocr           TEXT NOT NULL,
  previous_value    TEXT,
  corrected_value   TEXT,
  correction_reason TEXT,
  field_name        TEXT NOT NULL,
  image_path        TEXT NOT NULL,
  crop_path         TEXT,
  reviewer          TEXT NOT NULL,
  timestamp         TEXT NOT NULL,
  approval_status   TEXT NOT NULL DEFAULT 'approved'
                    CHECK (approval_status IN ('pending','approved','rejected','superseded')),
  action            TEXT NOT NULL
                    CHECK (action IN ('confirm','adopt_candidate','manual_input','keep_original','reject')),
  candidate_source  TEXT,
  is_supersede      INTEGER NOT NULL DEFAULT 0 CHECK (is_supersede IN (0,1)),
  UNIQUE (record_id, decision_seq)
);

CREATE INDEX IF NOT EXISTS idx_cr_record ON correction_records(record_id, decision_seq);
CREATE INDEX IF NOT EXISTS idx_cr_field  ON correction_records(field_name, timestamp);

CREATE TRIGGER IF NOT EXISTS trg_cr_no_delete
BEFORE DELETE ON correction_records
BEGIN
  SELECT RAISE(ABORT, 'APPEND_ONLY');
END;

-- 仅允许把 approval_status 从 approved 改为 superseded
CREATE TRIGGER IF NOT EXISTS trg_cr_only_status_update
BEFORE UPDATE OF correction_id, record_id, decision_seq, raw_ocr, previous_value,
                 corrected_value, correction_reason, field_name, image_path,
                 crop_path, reviewer, timestamp, action, candidate_source, is_supersede
ON correction_records
BEGIN
  SELECT RAISE(ABORT, 'IMMUTABLE_FIELD');
END;

CREATE TRIGGER IF NOT EXISTS trg_cr_status_transition
BEFORE UPDATE OF approval_status ON correction_records
WHEN NOT (OLD.approval_status = 'approved' AND NEW.approval_status = 'superseded')
BEGIN
  SELECT RAISE(ABORT, 'INVALID_STATUS_TRANSITION');
END;

CREATE TABLE IF NOT EXISTS review_events (
  event_id   INTEGER PRIMARY KEY AUTOINCREMENT,
  record_id  TEXT NOT NULL REFERENCES review_records(record_id) ON DELETE RESTRICT,
  event_type TEXT NOT NULL
             CHECK (event_type IN ('created','skipped','confirmed','corrected','keep_original',
                                   'rejected','cancelled','superseded')),
  payload    TEXT NOT NULL DEFAULT '{}',
  actor      TEXT,
  at         TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_events_record ON review_events(record_id, event_id);

CREATE TRIGGER IF NOT EXISTS trg_events_no_update
BEFORE UPDATE ON review_events
BEGIN
  SELECT RAISE(ABORT, 'APPEND_ONLY');
END;

CREATE TRIGGER IF NOT EXISTS trg_events_no_delete
BEFORE DELETE ON review_events
BEGIN
  SELECT RAISE(ABORT, 'APPEND_ONLY');
END;

CREATE TABLE IF NOT EXISTS dictionary_candidates (
  candidate_id      TEXT PRIMARY KEY,
  dictionary_type   TEXT NOT NULL CHECK (dictionary_type IN ('order','lens','process')),
  source_value      TEXT NOT NULL,
  target_value      TEXT NOT NULL,
  context           TEXT NOT NULL DEFAULT '{}',
  context_key       TEXT NOT NULL DEFAULT '',
  dedupe_key        TEXT NOT NULL UNIQUE,
  evidence_count    INTEGER NOT NULL DEFAULT 1 CHECK (evidence_count >= 1),
  evidence_records  TEXT NOT NULL DEFAULT '[]',
  counter_examples  TEXT NOT NULL DEFAULT '[]',
  status            TEXT NOT NULL DEFAULT 'pending'
                    CHECK (status IN ('pending','approved','rejected','deprecated')),
  reviewer          TEXT,
  created_at        TEXT NOT NULL,
  approved_at       TEXT,
  deprecated_at     TEXT,
  version           INTEGER NOT NULL DEFAULT 1 CHECK (version >= 1),
  note              TEXT
);

CREATE INDEX IF NOT EXISTS idx_dc_type_status ON dictionary_candidates(dictionary_type, status);
CREATE INDEX IF NOT EXISTS idx_dc_status      ON dictionary_candidates(status);

CREATE TABLE IF NOT EXISTS rule_candidates (
  rule_id                    TEXT PRIMARY KEY,
  rule_type                  TEXT NOT NULL
                             CHECK (rule_type IN ('quantity_range','quantity_decimal','quantity_pattern',
                                                  'order_validity','order_prefix','lens_normalization',
                                                  'process_context','arithmetic_closure','other')),
  description                TEXT NOT NULL,
  applicable_fields          TEXT NOT NULL DEFAULT '[]',
  trigger_conditions         TEXT NOT NULL DEFAULT '[]',
  candidate_generation_logic TEXT NOT NULL,
  evidence                   TEXT NOT NULL DEFAULT '[]',
  counter_examples           TEXT NOT NULL DEFAULT '[]',
  test_cases                 TEXT NOT NULL DEFAULT '[]',
  dedupe_key                 TEXT NOT NULL UNIQUE,
  status                     TEXT NOT NULL DEFAULT 'pending'
                             CHECK (status IN ('pending','approved','rejected','deprecated')),
  reviewer                   TEXT,
  version                    INTEGER NOT NULL DEFAULT 1 CHECK (version >= 1),
  created_at                 TEXT NOT NULL,
  approved_at                TEXT,
  deprecated_at              TEXT,
  note                       TEXT
);

CREATE INDEX IF NOT EXISTS idx_rc_type_status ON rule_candidates(rule_type, status);
CREATE INDEX IF NOT EXISTS idx_rc_status      ON rule_candidates(status);

CREATE TABLE IF NOT EXISTS knowledge_releases (
  version    INTEGER PRIMARY KEY,
  created_at TEXT NOT NULL,
  created_by TEXT NOT NULL,
  note       TEXT
);

CREATE TABLE IF NOT EXISTS knowledge_items (
  item_id         TEXT PRIMARY KEY,              -- 'kb_' || candidate_id
  item_type       TEXT NOT NULL CHECK (item_type IN ('dictionary','rule')),
  candidate_id    TEXT NOT NULL,                 -- 指向 dictionary_candidates / rule_candidates；应用层校验
  dictionary_type TEXT,
  rule_type       TEXT,
  payload         TEXT NOT NULL,                 -- 批准时冻结的 JSON：映射/上下文/规则与测试
  version         INTEGER NOT NULL REFERENCES knowledge_releases(version),
  approved_by     TEXT NOT NULL,
  approved_at     TEXT NOT NULL,
  active          INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0,1)),
  deprecated_at   TEXT,
  UNIQUE (item_type, candidate_id)
);

CREATE INDEX IF NOT EXISTS idx_ki_active ON knowledge_items(active, item_type);

CREATE TABLE IF NOT EXISTS dict_csv_candidates (
  candidate_id      TEXT PRIMARY KEY,
  record_id         TEXT NOT NULL,
  batch_id          TEXT NOT NULL,
  field_name        TEXT NOT NULL,
  ocr_raw           TEXT NOT NULL,
  ocr_raw_norm      TEXT NOT NULL,
  truth             TEXT NOT NULL,
  suggested_category TEXT NOT NULL,
  status            TEXT NOT NULL DEFAULT 'pending'
                    CHECK (status IN ('pending','approved','rejected','ambiguous')),
  evidence_json     TEXT NOT NULL DEFAULT '{}',
  decision_source   TEXT,
  created_at        TEXT NOT NULL,
  updated_at        TEXT NOT NULL,
  reviewer          TEXT,
  approved_at       TEXT,
  rejected_at       TEXT,
  reject_reason     TEXT,
  csv_backup_path   TEXT,
  selftest_result   TEXT,
  note              TEXT
);

CREATE INDEX IF NOT EXISTS idx_dcc_status ON dict_csv_candidates(status, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_dcc_norm ON dict_csv_candidates(suggested_category, ocr_raw_norm);
CREATE INDEX IF NOT EXISTS idx_dcc_record ON dict_csv_candidates(record_id);

-- 用户人工标记（⚑ 待处理/待复核标记，区别于 OCR 自动 flags；只追加新表，不动既有结构）
CREATE TABLE IF NOT EXISTS user_flags (
  record_id     TEXT PRIMARY KEY REFERENCES review_records(record_id),
  flagged       INTEGER NOT NULL DEFAULT 1,
  note          TEXT,
  reviewer      TEXT,
  updated_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_uf_flagged ON user_flags(flagged, updated_at DESC);

-- 记忆隔离：坐标错位批次的人工确认结果不得进入纠错记忆/few-shot/训练导出
CREATE TABLE IF NOT EXISTS memory_blocklist (
  record_id  TEXT PRIMARY KEY,
  reason     TEXT,
  created_at TEXT NOT NULL
);
