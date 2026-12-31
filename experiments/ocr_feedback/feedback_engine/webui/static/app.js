/* OCR-HC 人工核对 WebUI — 纯原生 JS，无第三方依赖、无 CDN。 */
(() => {
  'use strict';

  const FLAG_PRIORITY = ['NUM_UNPARSEABLE', 'OCR_VOTE_DISAGREE', 'OCR_LOW_CONFIDENCE'];

  const state = {
    view: 'batches',
    batches: [],
    batchId: null,
    batchInfo: null,
    summary: null,
    order: 'table',
    statusFilter: 'pending',
    showOutsideTable: false,
    showStats: false,
    statsHiddenCount: 0,
    items: [],
    index: 0,
    current: null,
    currentInput: null,
    flaggedFilter: false,
    dictValues: {},
    dictValuesLoaded: false,
    dictDatalists: {},
    busy: false,
    lastDecision: null,
    imageLoaded: false,
    loadToken: 0,
    recheck: null,
    // 订单编号手写常写出格：裁图/重检/VLM 默认向右多读约一列（覆盖镜片种类区域）
    orderWideOn: (() => {
      try {
        const v = localStorage.getItem('ocrhc_order_wide');
        return v === null ? true : v === '1';
      } catch (_) { return true; }
    })(),
    quickDictTarget: null,
    selected: new Set(),
    dictBucket: 'pending',
    dictField: '',
    dictQuery: '',
    reuploadTarget: null,
    // 未提交的复核值草稿（record_id → 输入值）：列表重渲染后恢复，
    // 决策成功或批量确认成功后清除（用户 2026-12-31 反馈：Enter 确认一条
    // 导致列表重建，其他行没确认的填写内容被冲掉）
    pendingEdits: new Map(),
    uploadFiles: [],
    uploadJobId: null,
    uploadSessionId: null,
    uploadPaused: false,
    uploadCancelled: false,
    uploadEstimate: null,
    uploadAbort: null,
    batchBusy: false,
    fieldFilter: '',
    fieldCounts: {},
    dictSuggestions: {},
    recognitionRules: null,
    ontoField: '',
    ontoSelected: new Set(),
    lastDelivery: null,
  };

  const $ = (id) => document.getElementById(id);
  const els = {
    batchesView: $('batchesView'),
    reviewView: $('reviewView'),
    batchHeader: $('batchHeader'),
    batchTitle: $('batchTitle'),
    backBtn: $('backBtn'),
    batchRows: $('batchRows'),
    batchesError: $('batchesError'),
    datasetSummary: $('datasetSummary'),
    batchActionStatus: $('batchActionStatus'),
    reuploadInput: $('reuploadInput'),
    uploadToggleBtn: $('uploadToggleBtn'),
    uploadPanel: $('uploadPanel'),
    upCategory: $('upCategory'),
    upImages: $('upImages'),
    upGoldenToggle: $('upGoldenToggle'),
    upGoldenFields: $('upGoldenFields'),
    upGoldenXlsx: $('upGoldenXlsx'),
    upSheet: $('upSheet'),
    upGroup: $('upGroup'),
    upVlmToggle: $('upVlmToggle'),
    upSubmitBtn: $('upSubmitBtn'),
    upStatus: $('upStatus'),
    uploadDropZone: $('uploadDropZone'),
    upFileList: $('upFileList'),
    upProgress: $('upProgress'),
    upProgressText: $('upProgressText'),
    upProgressPct: $('upProgressPct'),
    upProgressFill: $('upProgressFill'),
    batchSubtitle: $('batchSubtitle'),
    progressText: $('progressText'),
    progressBar: $('progressBar'),
    progressLegend: $('progressLegend'),
    segConfirmed: $('segConfirmed'),
    segCorrected: $('segCorrected'),
    segKeep: $('segKeep'),
    segRejected: $('segRejected'),
    segPending: $('segPending'),
    statusSelect: $('statusSelect'),
    orderSelect: $('orderSelect'),
    positionText: $('positionText'),
    goldenBanner: $('goldenBanner'),
    goldenExportBtn: $('goldenExportBtn'),
    reviewError: $('reviewError'),
    reviewMessage: $('reviewMessage'),
    batchProgress: $('batchProgress'),
    batchProgressText: $('batchProgressText'),
    batchProgressPct: $('batchProgressPct'),
    batchProgressFill: $('batchProgressFill'),
    sourceImage: $('sourceImage'),
    cropCanvas: $('cropCanvas'),
    cropEmpty: $('cropEmpty'),
    fieldName: $('fieldName'),
    rowCol: $('rowCol'),
    reviewStatus: $('reviewStatus'),
    confidence: $('confidence'),
    rawOcr: $('rawOcr'),
    originalValue: $('originalValue'),
    flagsBox: $('flagsBox'),
    recropBtn: $('recropBtn'),
    orderWideBtn: $('orderWideBtn'),
    candidatesBox: $('candidatesBox'),
    listRows: $('listRows'),
    flaggedToggle: $('flaggedToggle'),
    confirmBtn: $('confirmBtn'),
    discardBtn: $('discardBtn'),
    skipBtn: $('skipBtn'),
    prevBtn: $('prevBtn'),
    nextBtn: $('nextBtn'),
    warningsBox: $('warningsBox'),
    fieldRuleHint: $('fieldRuleHint'),
    fieldValueError: $('fieldValueError'),
    showStatsToggle: $('showStatsToggle'),
    quickDictBtn: $('quickDictBtn'),
    quickDictPanel: $('quickDictPanel'),
    quickDictField: $('quickDictField'),
    quickDictRaw: $('quickDictRaw'),
    quickDictTruth: $('quickDictTruth'),
    quickDictSave: $('quickDictSave'),
    quickDictCancel: $('quickDictCancel'),
    quickDictMsg: $('quickDictMsg'),
    selectAllBox: $('selectAllBox'),
    batchClearSelBtn: $('batchClearSelBtn'),
    oneClickNaBtn: $('oneClickNaBtn'),
    metricsPanel: $('metricsPanel'),
    metricsRefreshBtn: $('metricsRefreshBtn'),
    metricsRebuildBtn: $('metricsRebuildBtn'),
    metricsCards: $('metricsCards'),
    metricsDetail: $('metricsDetail'),
    workflowHelpBtn: $('workflowHelpBtn'),
    workflowHelp: $('workflowHelp'),
    fieldChips: $('fieldChips'),
    candidatePopover: $('candidatePopover'),
    ontologyView: $('ontologyView'),
    settingsView: $('settingsView'),
    deliveryView: $('deliveryView'),
    ontoFieldList: $('ontoFieldList'),
    ontoRows: $('ontoRows'),
    ontoCanonical: $('ontoCanonical'),
    ontoStandards: $('ontoStandards'),
    ontoSelCount: $('ontoSelCount'),
    ontoInitBtn: $('ontoInitBtn'),
    ontoRefreshBtn: $('ontoRefreshBtn'),
    ontoMergeBtn: $('ontoMergeBtn'),
    ontoError: $('ontoError'),
    ontoMessage: $('ontoMessage'),
    settingsSaveBtn: $('settingsSaveBtn'),
    settingsApplyBtn: $('settingsApplyBtn'),
    settingsError: $('settingsError'),
    settingsMessage: $('settingsMessage'),
    settingsBatchSelect: $('settingsBatchSelect'),
    ruleStopAnchor: $('ruleStopAnchor'),
    ruleStatsGuard: $('ruleStatsGuard'),
    ruleAnchorFields: $('ruleAnchorFields'),
    ruleEmptyTokens: $('ruleEmptyTokens'),
    ruleScope: $('ruleScope'),
    ruleRequirementPattern: $('ruleRequirementPattern'),
    ruleColorWords: $('ruleColorWords'),
    ruleDigitPolicy: $('ruleDigitPolicy'),
    ruleNumberPattern: $('ruleNumberPattern'),
    deliverySyncBtn: $('deliverySyncBtn'),
    deliveryRefreshBtn: $('deliveryRefreshBtn'),
    deliveryCards: $('deliveryCards'),
    deliveryError: $('deliveryError'),
    deliveryMessage: $('deliveryMessage'),
    dlvCsv: $('dlvCsv'),
    dlvLabeled: $('dlvLabeled'),
    dlvTraining: $('dlvTraining'),
    dlvRecGt: $('dlvRecGt'),
    dlvLast: $('dlvLast'),
    navTrainBtn: $('navTrainBtn'),
    trainView: $('trainView'),
    trainError: $('trainError'),
    trainMessage: $('trainMessage'),
    trainRefreshBtn: $('trainRefreshBtn'),
    trainOverview: $('trainOverview'),
    trainRecommend: $('trainRecommend'),
    trainName: $('trainName'),
    trainEpochs: $('trainEpochs'),
    trainValRatio: $('trainValRatio'),
    trainTestRatio: $('trainTestRatio'),
    trainBatchSize: $('trainBatchSize'),
    trainLr: $('trainLr'),
    trainPretrained: $('trainPretrained'),
    trainStartBtn: $('trainStartBtn'),
    trainJobs: $('trainJobs'),
    trainJobDetail: $('trainJobDetail'),
    trainJobTitle: $('trainJobTitle'),
    trainJobMeta: $('trainJobMeta'),
    trainJobStopBtn: $('trainJobStopBtn'),
    trainJobLog: $('trainJobLog'),
    trainAdvice: $('trainAdvice'),
    trainAdviceText: $('trainAdviceText'),
    trainAdviceBtn: $('trainAdviceBtn'),
    trainModels: $('trainModels'),
    navOcrBtn: $('navOcrBtn'),
    ocrView: $('ocrView'),
    ocrError: $('ocrError'),
    ocrMessage: $('ocrMessage'),
    ocrFile: $('ocrFile'),
    ocrCategory: $('ocrCategory'),
    ocrModel: $('ocrModel'),
    ocrStartBtn: $('ocrStartBtn'),
    ocrStatus: $('ocrStatus'),
    ocrProgress: $('ocrProgress'),
    ocrProgressText: $('ocrProgressText'),
    ocrProgressPct: $('ocrProgressPct'),
    ocrProgressFill: $('ocrProgressFill'),
    ocrSummary: $('ocrSummary'),
    ocrTableWrap: $('ocrTableWrap'),
  };

  // ------------------------------------------------------------------
  // 图标与导航状态（内联 SVG，无外部依赖）
  // ------------------------------------------------------------------
  const ICONS = new Set([
    'flag', 'chevron-left', 'chevron-right', 'arrow-left', 'plus', 'upload',
    'download', 'layers', 'book', 'search', 'refresh', 'x', 'check', 'edit', 'trash',
  ]);
  function icon(name) {
    const key = ICONS.has(name) ? name : 'flag';
    return `<svg class="icon" aria-hidden="true"><use href="#i-${key}"></use></svg>`;
  }
  function syncNav(view) {
    const pairs = [
      [document.getElementById('navBatchesBtn'), view === 'batches'],
      [document.getElementById('navTrainBtn'), view === 'train'],
      [document.getElementById('navOcrBtn'), view === 'ocr'],
      [document.getElementById('navDictBtn'), view === 'dict'],
      [document.getElementById('navOntologyBtn'), view === 'ontology'],
      [document.getElementById('navSettingsBtn'), view === 'settings'],
      [document.getElementById('navDeliveryBtn'), view === 'delivery'],
    ];
    for (const [btn, active] of pairs) {
      if (!btn) continue;
      btn.classList.toggle('active', active);
      if (active) btn.setAttribute('aria-current', 'page');
      else btn.removeAttribute('aria-current');
    }
    const menuBtn = document.getElementById('settingsMenuBtn');
    if (menuBtn) {
      const inSettings = ['ontology', 'settings', 'delivery', 'dict'].includes(view);
      menuBtn.classList.toggle('active', inSettings);
    }
  }

  // ------------------------------------------------------------------
  // API helpers
  // ------------------------------------------------------------------
  // 全局等待提示：任意请求超过 250ms 自动显示转圈 + 进度条，避免长等待无反馈
  let waitPending = 0;
  let waitTimer = null;
  let waitManual = false;
  function setWait(label, pct, manual = false) {
    const bar = document.getElementById('waitBar');
    if (!bar) return;
    if (!label) {
      waitManual = false;
      if (waitPending === 0) bar.classList.add('hidden');
      return;
    }
    waitManual = manual;
    bar.classList.remove('hidden');
    const txt = document.getElementById('waitText');
    if (txt) txt.textContent = label;
    const fill = document.getElementById('waitFill');
    if (fill) {
      const indeterminate = pct === null || pct === undefined;
      fill.classList.toggle('indeterminate', indeterminate);
      if (!indeterminate) fill.style.width = Math.max(0, Math.min(100, pct)) + '%';
    }
  }
  function waitStart(label) {
    waitPending += 1;
    if (waitPending === 1 && !waitManual) {
      waitTimer = setTimeout(() => setWait(label || '处理中…', null, false), 250);
    }
  }
  function waitEnd() {
    waitPending = Math.max(0, waitPending - 1);
    if (waitPending === 0 && !waitManual) {
      clearTimeout(waitTimer);
      waitTimer = null;
      setWait('');
    }
  }

  async function api(path, options = {}) {
    waitStart();
    try {
      let res;
      try {
        res = await fetch(path, options);
      } catch (networkErr) {
        const err = new Error('网络请求失败：' + networkErr.message);
        err.code = 'NETWORK_ERROR';
        throw err;
      }
      let payload = null;
      try {
        payload = await res.json();
      } catch (parseErr) {
        const err = new Error(`服务响应不是 JSON（HTTP ${res.status}）`);
        err.code = 'BAD_RESPONSE';
        throw err;
      }
      if (!res.ok || !payload || payload.ok !== true) {
        const raw = (payload && payload.error) || {};
        let _msg = raw.message || raw.code || `请求失败（HTTP ${res.status}）`;
        if (raw.code === 'USAGE' && /未知接口/.test(String(_msg))) _msg += '（服务端可能是旧进程，请重启 WebUI 后刷新本页）';
        const err = new Error(_msg);
        err.code = raw.code || `HTTP_${res.status}`;
        err.details = raw.details || {};
        throw err;
      }
      return payload;
    } finally {
      waitEnd();
    }
  }

  function formatApiError(err) {
    if (!err) return '未知错误';
    const code = err.code ? `[${err.code}] ` : '';
    return code + (err.message || String(err));
  }

  // ------------------------------------------------------------------
  // generic UI helpers
  // ------------------------------------------------------------------
  function showEl(el, visible) {
    if (!el) return; // 元素缺失时不让整条渲染链崩掉
    el.classList.toggle('hidden', !visible);
  }

  function showBatchesError(text) {
    if (!text) {
      showEl(els.batchesError, false);
      els.batchesError.textContent = '';
      return;
    }
    els.batchesError.textContent = text;
    showEl(els.batchesError, true);
  }

  function showReviewError(text) {
    if (!text) {
      showEl(els.reviewError, false);
      els.reviewError.textContent = '';
      return;
    }
    els.reviewError.textContent = text;
    showEl(els.reviewError, true);
  }

  function showMessage(text, kind = 'info') {
    if (!text) {
      showEl(els.reviewMessage, false);
      els.reviewMessage.textContent = '';
      return;
    }
    els.reviewMessage.className = 'alert ' + kind;
    els.reviewMessage.textContent = text;
    showEl(els.reviewMessage, true);
  }

  // 批量操作进度条：done=null 隐藏；否则显示「标签 + done/total + 百分比条」
  function setBatchProgress(done, total, label) {
    if (!els.batchProgress) return;
    if (done === null || done === undefined) {
      showEl(els.batchProgress, false);
      return;
    }
    const n = Math.max(0, Number(total) || 0);
    const d = Math.max(0, Math.min(n || done, Number(done) || 0));
    const pct = n > 0 ? Math.round((100 * d) / n) : 100;
    showEl(els.batchProgress, true);
    if (els.batchProgressText) els.batchProgressText.textContent = label || '处理中…';
    if (els.batchProgressPct) els.batchProgressPct.textContent = `${d} / ${n}`;
    if (els.batchProgressFill) els.batchProgressFill.style.width = `${pct}%`;
  }

  function flagRank(flags) {
    const codes = new Set((flags || []).map((f) => f && f.code).filter(Boolean));
    for (let i = 0; i < FLAG_PRIORITY.length; i += 1) {
      if (codes.has(FLAG_PRIORITY[i])) return i;
    }
    return FLAG_PRIORITY.length;
  }

  function textOrDash(value) {
    if (value === null || value === undefined) return '—';
    if (value === '') return '（空）';
    return String(value);
  }

  function setMonoValue(el, value) {
    el.textContent = value;
    el.classList.toggle('empty', value === '（空）' || value === '—');
  }

  // ------------------------------------------------------------------
  // batches view
  // ------------------------------------------------------------------
  async function loadDatasetSummary() {
    if (!els.datasetSummary) return;
    try {
      const payload = await api('/api/dataset/summary');
      const d = payload.data || {};
      els.datasetSummary.textContent = '';
      const add = (text, isStrong) => {
        const s = document.createElement(isStrong ? 'strong' : 'span');
        s.textContent = text;
        els.datasetSummary.appendChild(s);
      };
      add('可用训练数据 ');
      add(String(d.samples ?? 0), true);
      add(' 条样本 · 覆盖 ');
      add(String(d.fields ?? 0), true);
      add(' 个字段');
      add(`（已决定 ${d.decided ?? 0} 条）`);
    } catch (_) { /* 数据集体量读取失败不影响主流程 */ }
  }

  async function loadBatches() {
    showBatchesError('');
    try {
      const payload = await api('/api/batches');
      state.batches = (payload.data && payload.data.batches) || [];
      renderBatchRows();
      loadDatasetSummary();
    } catch (err) {
      showBatchesError('加载批次失败：' + formatApiError(err));
    }
  }

  function simplifyTableName(name) {
    let s = String(name || '未命名批次').replace(/\.(jpe?g|pdf)$/i, '');
    s = s.replace(/加硬镀膜镜片检验日报表/g, '检验日报')
         .replace(/加硬生产记录表/g, '生产记录')
         .replace(/镀膜镜片检验日报表/g, '检验日报')
         .replace(/生产记录表/g, '生产记录')
         .replace(/加硬镀膜/g, '镀膜')
         .replace(/-?webui测试/gi, '')
         .replace(/[_\s]+/g, ' ')
         .trim();
    if (s.includes(', ')) s = s.split(', ')[0] + ' 等';
    return s.length > 34 ? s.slice(0, 34) + '…' : s;
  }
  function fmtDuration(sec) {
    const s = Math.max(0, Math.round(sec || 0));
    if (s < 60) return `${s} 秒`;
    return `${Math.floor(s / 60)} 分 ${s % 60} 秒`;
  }

  function renderBatchRows() {
    els.batchRows.textContent = '';
    if (!state.batches.length) {
      const empty = document.createElement('div');
      empty.className = 'empty-state';
      empty.innerHTML = '<strong>还没有批次</strong><span>点右上角「上传新表」，选好表照片就会自动识别并进入校对。</span>';
      els.batchRows.appendChild(empty);
      return;
    }
    for (const b of state.batches) {
      const pendingWork = b.pending_work ?? b.pending ?? 0;
      const card = document.createElement('article');
      card.className = 'batch-card' + (pendingWork > 0 ? ' has-pending' : '');

      const head = document.createElement('div');
      head.className = 'batch-card-head';
      const idSpan = document.createElement('span');
      idSpan.className = 'batch-id mono';
      idSpan.textContent = b.batch_id;
      head.appendChild(idSpan);
      if (b.created_at) {
        const ts = document.createElement('span');
        ts.className = 'batch-date';
        ts.textContent = String(b.created_at).slice(0, 16).replace('T', ' ');
        head.appendChild(ts);
      }
      card.appendChild(head);

      const srcLine = document.createElement('div');
      srcLine.className = 'source-line';
      const fullName = b.source_table || '未命名批次';
      const srcName = document.createElement('span');
      srcName.className = 'source-table';
      srcName.textContent = simplifyTableName(fullName);
      srcName.title = fullName;
      srcLine.appendChild(srcName);
      const fmt = b.source_format === 'pdf' ? 'pdf' : b.source_format === 'mixed' ? 'jpg+pdf' : 'jpg';
      const fmtTag = document.createElement('span');
      fmtTag.className = 'fmt-tag';
      fmtTag.textContent = fmt;
      fmtTag.title = b.source_format === 'pdf' ? '原始上传为扫描 PDF（已按 300 DPI 转图识别）' : '原始上传格式';
      srcLine.appendChild(fmtTag);
      card.appendChild(srcLine);

      const stats = document.createElement('div');
      stats.className = 'batch-stats';
      const addStat = (label, value, tone) => {
        const cell = document.createElement('div');
        cell.className = 'stat' + (tone ? ' stat-' + tone : '');
        const v = document.createElement('span');
        v.className = 'stat-value';
        v.textContent = String(value ?? 0);
        const l = document.createElement('span');
        l.className = 'stat-label';
        l.textContent = label;
        cell.appendChild(v);
        cell.appendChild(l);
        stats.appendChild(cell);
      };
      addStat('待核对', pendingWork, pendingWork > 0 ? 'pending' : 'quiet');
      addStat('已确认', b.confirmed, 'quiet');
      addStat('已修正', b.corrected, 'quiet');
      addStat('总格数', b.total, 'quiet');
      card.appendChild(stats);

      const hints = [];
      if (b.pending_candidate_count) hints.push(`${b.pending_candidate_count} 格带候选`);
      if (b.deferred) hints.push(`${b.deferred} 格暂存待定`);
      if (hints.length) {
        const hint = document.createElement('div');
        hint.className = 'batch-hint';
        hint.textContent = hints.join(' · ');
        card.appendChild(hint);
      }

      const actions = document.createElement('div');
      actions.className = 'batch-actions';
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'btn primary';
      btn.textContent = pendingWork > 0 ? '开始核对' : '查看';
      btn.addEventListener('click', () => openBatch(b.batch_id));
      actions.appendChild(btn);

      const more = document.createElement('details');
      more.className = 'more-actions';
      const summary = document.createElement('summary');
      summary.className = 'btn ghost small';
      summary.textContent = '更多';
      more.appendChild(summary);
      const moreBody = document.createElement('div');
      moreBody.className = 'more-actions-body';

      const addMoreBtn = (text, title, cls, handler) => {
        const b2 = document.createElement('button');
        b2.type = 'button';
        b2.className = 'btn small ' + (cls || 'ghost');
        b2.textContent = text;
        b2.title = title || '';
        b2.disabled = state.batchBusy;
        b2.addEventListener('click', handler);
        moreBody.appendChild(b2);
      };
      addMoreBtn('重新OCR', '用本批次原图重跑 OCR；若结果有变会生成新批次，旧批次保留', 'ghost', () => reocrBatch(b));
      addMoreBtn('重传照片', '重新选择照片上传识别（生成新批次，旧批次可另行删除）', 'ghost', () => beginReupload(b));
      addMoreBtn('隔离记忆', '若本批次核对时出现过裁图/文字错位，隔离其人工纠错记忆，避免污染新批次候选', 'ghost', () => purgeBatchMemory(b));
      addMoreBtn('坐标自检', '逐格重跑 bbox 内 OCR，与入库 OCR 原文比对，检出文字/裁图不一致的记录', 'ghost', () => auditBatch(b));
      addMoreBtn('删除批次', '从列表移除该批次并清理上传原图（人工核对审计记录仅归档不再显示）', 'danger', () => deleteBatch(b));

      more.appendChild(moreBody);
      actions.appendChild(more);
      card.appendChild(actions);
      els.batchRows.appendChild(card);
    }
    if (els.metricsPanel) loadAccuracyMetrics();
  }
  // ------------------------------------------------------------------
  // 上传新表：识别 → 入库 →（可选 VLM / golden 自动标注）→ 自动进核对
  // ------------------------------------------------------------------
  function setUpStatus(msg, kind) {
    els.upStatus.textContent = msg || '';
    if (!msg) {
      showEl(els.upStatus, false);
      els.upStatus.className = 'alert hidden';
      return;
    }
    els.upStatus.className = 'alert' + (kind ? ' ' + kind : '');
    showEl(els.upStatus, true);
  }

  function setBatchActionStatus(msg, kind) {
    if (!els.batchActionStatus) return;
    els.batchActionStatus.textContent = msg || '';
    if (!msg) {
      showEl(els.batchActionStatus, false);
      els.batchActionStatus.className = 'alert hidden';
      return;
    }
    els.batchActionStatus.className = 'alert' + (kind ? ' ' + kind : '');
    showEl(els.batchActionStatus, true);
  }

  function fileToBase64(file) {
    return new Promise((resolve, reject) => {
      const r = new FileReader();
      r.onload = () => resolve(String(r.result).split(',')[1] || '');
      r.onerror = () => reject(new Error('读取文件失败：' + file.name));
      r.readAsDataURL(file);
    });
  }

  // ------------------------------------------------------------------
  // 上传面板：拖拽/文件列表/重名提示/进度条
  // ------------------------------------------------------------------
  // 按文件名猜表类型：生产记录表 → hard；检验日报表 → daily
  function guessCategoryByName(name) {
    const n = String(name || '');
    if (/生产记录表/.test(n)) return 'hard';
    if (/日报表/.test(n)) return 'daily';
    return '';
  }
  function existingBatchNames() {
    const names = new Set();
    for (const b of (state.batches || [])) {
      if (b.deleted_at) continue;
      if (b.source_table) names.add(String(b.source_table));
    }
    return names;
  }
  function renderUpFileList(statusByIndex = null) {
    if (!els.upFileList) return;
    els.upFileList.textContent = '';
    const files = state.uploadFiles || [];
    const existing = existingBatchNames();
    for (const f of files) {
      const li = document.createElement('li');
      const nm = document.createElement('span');
      nm.className = 'file-name';
      nm.textContent = f.name;
      nm.title = f.name;
      const tag = document.createElement('span');
      const isDup = existing.has(f.name);
      const st = statusByIndex ? statusByIndex.get(f.name) : null;
      tag.className = 'file-tag' + (isDup ? ' dup' : '')
        + (st === 'sent' ? ' sent' : st === 'sending' ? ' active' : '');
      if (st === 'sent') tag.textContent = '已提交';
      else if (st === 'sending') tag.textContent = '提交中…';
      else tag.textContent = isDup ? '同名批次已存在' : `${Math.max(1, Math.round((f.size || 0) / 1024))} KB`;
      li.appendChild(nm);
      li.appendChild(tag);
      if (st === 'sent') li.classList.add('sent');
      else if (st === 'sending') li.classList.add('sending');
      els.upFileList.appendChild(li);
    }
  }
  function setUploadFiles(fileList) {
    state.uploadFiles = Array.from(fileList || []).filter((f) => /\.(jpe?g|pdf)$/i.test(f.name || ''));
    renderUpFileList();
    // 按文件名自动选表类型（选错类型会把表1 当日报表跑，整张对不齐）
    const guesses = new Set(state.uploadFiles.map((f) => guessCategoryByName(f.name)).filter(Boolean));
    if (guesses.size === 1 && els.upCategory) {
      const g = Array.from(guesses)[0];
      if (els.upCategory.value !== g) {
        els.upCategory.value = g;
        setUpStatus(`已按文件名自动选择表类型：${g === 'hard' ? '加硬生产记录表' : '加硬镀膜镜片检验日报表'}（不对请改回）`, 'info');
      }
    } else if (guesses.size > 1) {
      setUpStatus('选中的文件名混着两类表（生产记录表 / 检验日报表），请一次只上传同一种表', 'warn');
    }
  }
  function setUploadProgress(pct, text, pctText) {
    if (!els.upProgress) return;
    if (pct === null || pct === undefined) { showEl(els.upProgress, false); return; }
    showEl(els.upProgress, true);
    if (els.upProgressText) els.upProgressText.textContent = text || '处理中…';
    if (els.upProgressPct) els.upProgressPct.textContent = pctText || '';
    if (els.upProgressFill) els.upProgressFill.style.width = `${Math.max(0, Math.min(100, pct))}%`;
  }
  const UPLOAD_STAGE_PCT = { queued: 4, save: 12, recognize: 45, vlm: 80, golden: 90, done: 100 };
  if (els.upImages) els.upImages.addEventListener('change', () => {
    setUploadFiles(els.upImages.files);
    setUpStatus('');
  });
  if (els.uploadDropZone) {
    ['dragenter', 'dragover'].forEach((ev) => els.uploadDropZone.addEventListener(ev, (e) => {
      e.preventDefault(); els.uploadDropZone.classList.add('dragging');
    }));
    ['dragleave', 'drop'].forEach((ev) => els.uploadDropZone.addEventListener(ev, (e) => {
      e.preventDefault(); els.uploadDropZone.classList.remove('dragging');
    }));
    els.uploadDropZone.addEventListener('drop', (e) => {
      const dt = e.dataTransfer;
      if (dt && dt.files && dt.files.length) setUploadFiles(dt.files);
    });
  }

  async function submitUpload() {
    const imageFiles = (state.uploadFiles && state.uploadFiles.length)
      ? state.uploadFiles : Array.from(els.upImages.files || []);
    if (!imageFiles.length) {
      setUpStatus('请选择至少一张 .jpg 表照片或 .pdf 扫描件', 'error');
      return;
    }
    const useGolden = !!els.upGoldenToggle.checked;
    if (useGolden && els.upCategory.value !== 'hard') {
      setUpStatus('golden 整表对照目前仅支持「加硬生产记录表」', 'error');
      return;
    }
    // 重名询问：与现有批次同名 → 确认后才上传（会新建批次，原批次保留）
    const existing = existingBatchNames();
    const dupNames = Array.from(new Set(imageFiles.map((f) => f.name).filter((n) => existing.has(n))));
    if (dupNames.length) {
      const ok = window.confirm(
        `以下表照片已存在同名批次：\n${dupNames.join('\n')}\n\n继续上传会新建一个批次（原批次保留；已删除的批次不算）。确定继续？`
      );
      if (!ok) return;
    }
    let goldenPayload = null;
    if (useGolden) {
      const gFile = (els.upGoldenXlsx.files || [])[0];
      const sheet = els.upSheet.value.trim();
      const group = els.upGroup.value.trim();
      if (!gFile) { setUpStatus('请选择 golden xlsx 文件', 'error'); return; }
      if (!sheet || !group) { setUpStatus('golden 模式需要填 sheet 名和组号', 'error'); return; }
      goldenPayload = {
        name: gFile.name,
        data_b64: await fileToBase64(gFile),
        sheet,
        group,
      };
    }
    const est = {
      count: imageFiles.length,
      bytes: imageFiles.reduce((a, f) => a + (f.size || 0), 0),
      pdfCount: imageFiles.filter((f) => /\.pdf$/i.test(f.name || '')).length,
    };
    state.uploadEstimate = est;
    state.uploadPaused = false;
    state.uploadCancelled = false;
    state.uploadAbort = new AbortController();
    els.upSubmitBtn.disabled = true;
    els.upSubmitBtn.setAttribute('aria-busy', 'true');
    try {
      setUpStatus('');
      const mb = (est.bytes / 1048576).toFixed(1);
      setUploadProgress(6, `读取 ${est.count} 个文件（共 ${mb} MB）… 预计约 ${fmtDuration(uploadEtaSeconds(est, 0, 0))}`, '0%');
      uploadControls(true, false);
      const upStatus = new Map();
      const sess = (await api('/api/upload/session', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ category: els.upCategory.value }),
      })).data || {};
      const sessionId = sess.session_id;
      if (!sessionId) throw new Error('服务端未返回 session_id');
      state.uploadSessionId = sessionId;
      // 并发上传（3 路）：本地读取 + 提交同时进行，整体上传耗时约为串行的 1/3
      let doneCount = 0;
      let nextIdx = 0;
      const UP_CONC = 3;
      async function upOne(i) {
        while (state.uploadPaused && !state.uploadCancelled) {
          await new Promise((r) => setTimeout(r, 200));
        }
        if (state.uploadCancelled) throw new Error('已取消上传');
        upStatus.set(imageFiles[i].name, 'sending');
        renderUpFileList(upStatus);
        const b64 = await fileToBase64(imageFiles[i]);
        await api('/api/upload/session/' + encodeURIComponent(sessionId) + '/file', {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ name: imageFiles[i].name, data_b64: b64 }),
          signal: state.uploadAbort ? state.uploadAbort.signal : undefined,
        });
        doneCount += 1;
        upStatus.set(imageFiles[i].name, 'sent');
        renderUpFileList(upStatus);
        setUploadProgress(
          6 + Math.round((10 * doneCount) / imageFiles.length),
          `已上传 ${doneCount}/${imageFiles.length} 个文件…`,
          `${doneCount} / ${imageFiles.length}`
        );
      }
      const upWorkers = [];
      for (let w = 0; w < Math.min(UP_CONC, imageFiles.length); w += 1) {
        upWorkers.push((async () => {
          for (;;) {
            const i = nextIdx;
            nextIdx += 1;
            if (i >= imageFiles.length) return;
            await upOne(i);
          }
        })());
      }
      await Promise.all(upWorkers);
      setUploadProgress(18, `识别中（共 ${imageFiles.length} 个文件）…`, '18%');
      const payload = await api('/api/upload/session/' + encodeURIComponent(sessionId) + '/start', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ golden: goldenPayload, run_vlm: !!els.upVlmToggle.checked }),
      });
      const jobId = payload.data && payload.data.job_id;
      if (!jobId) throw new Error('服务端未返回 job_id');
      state.uploadJobId = jobId;
      await pollUploadJob(jobId, setUpStatus, undefined, (pct, text, pctText) => setUploadProgress(pct, text, pctText));
      if (state.uploadCancelled) {
        setUpStatus('已取消上传', 'warn');
      } else {
        state.uploadFiles = [];
        if (els.upImages) els.upImages.value = '';
        renderUpFileList();
      }
    } catch (err) {
      setUpStatus(state.uploadCancelled ? '已取消上传' : '上传失败：' + formatApiError(err),
                  state.uploadCancelled ? 'warn' : 'error');
    } finally {
      // 会话未 start（中途取消/失败）时丢弃，避免服务端残留
      if (state.uploadSessionId && !state.uploadJobId) {
        const sid = state.uploadSessionId;
        api('/api/upload/session/' + encodeURIComponent(sid) + '/cancel', {
          method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}',
        }).catch(() => {});
      }
      state.uploadSessionId = null;
      state.uploadJobId = null;
      state.uploadPaused = false;
      state.uploadCancelled = false;
      state.uploadEstimate = null;
      state.uploadAbort = null;
      uploadControls(false, false);
      setUploadProgress(null);
      els.upSubmitBtn.disabled = false;
      els.upSubmitBtn.removeAttribute('aria-busy');
    }
  }

  function uploadControls(show, paused) {
    const p = document.getElementById('upPauseBtn');
    const r = document.getElementById('upResumeBtn');
    const c = document.getElementById('upCancelBtn');
    if (!p || !r || !c) return;
    showEl(p, !!show && !paused);
    showEl(r, !!show && paused);
    showEl(c, !!show);
  }
  function uploadEtaSeconds(est, pct, elapsed) {
    if (!est || !est.count) return null;
    const n = est.count;
    const mbPer = (est.bytes || 0) / 1048576 / n;
    const pdfPer = (est.pdfCount || 0) / n;
    // 依据文件数量、单文件体积和 PDF 页数估算；有实测进度后逐步以实测为准
    const baseline = n * (6 + Math.min(12, mbPer * 2.2) + pdfPer * 3) + 8;
    const frac = Math.max(0, Math.min(1, Number(pct || 0) / 100));
    if (elapsed >= 8 && pct >= 22) {
      const observed = Math.min(baseline * 2.5, elapsed / Math.max(0.05, (pct - 18) / 72));
      return Math.max(0, Math.round((0.7 * observed + 0.3 * baseline) * (1 - frac)));
    }
    return Math.max(0, Math.round(baseline * (1 - frac)));
  }
  async function uploadAction(action) {
    state.uploadPaused = action === 'pause';
    if (action === 'cancel') state.uploadCancelled = true;
    uploadControls(true, action === 'pause');
    if (action === 'cancel') setUpStatus('正在取消上传…', 'loading');
    const id = state.uploadJobId;
    if (!id) {
      // 文件还在逐个上传（会话阶段）：直接取消会话并中断当前请求
      if (action === 'cancel') {
        if (state.uploadSessionId) {
          const sid = state.uploadSessionId;
          api('/api/upload/session/' + encodeURIComponent(sid) + '/cancel', {
            method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}',
          }).catch(() => {});
          state.uploadSessionId = null;
        }
        if (state.uploadAbort) {
          try { state.uploadAbort.abort(); } catch (_) { /* noop */ }
        }
      }
      return;
    }
    try {
      await api(`/api/upload/${encodeURIComponent(id)}/${action}`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}',
      });
      if (action === 'cancel') setUpStatus('正在取消上传…', 'loading');
    } catch (err) {
      setUpStatus('操作失败：' + formatApiError(err), 'error');
    }
  }

  async function pollUploadJob(jobId, statusFn, etaHint, progressFn) {
    const report = statusFn || setUpStatus;
    const t0 = Date.now();
    for (;;) {
      let data;
      try {
        const payload = await api(`/api/upload/${encodeURIComponent(jobId)}`);
        data = payload.data || {};
      } catch (err) {
        report('查询任务失败：' + formatApiError(err), 'error');
        return;
      }
      const elapsed = Math.round((Date.now() - t0) / 1000);
      const extra = [];
      if (data.records) extra.push(`记录 ${data.records}`);
      if (data.vlm && !data.vlm.error) extra.push(`VLM候选 ${data.vlm.candidates_written ?? '?'}`);
      if (data.vlm && data.vlm.error) extra.push('VLM失败');
      if (data.golden_apply) extra.push(`golden标注 ${data.golden_apply.applied}/${(data.golden_apply.applied || 0) + (data.golden_apply.failed || 0)}`);
      const suffix = extra.length ? '（' + extra.join('，') + '）' : '';
      if (data.status === 'done') {
        if (progressFn) progressFn(100, '完成', '100%');
        uploadControls(false, false);
        report(`${data.message}${suffix}`, 'ok');
        await loadBatches();
        if (data.batch_id) openBatch(data.batch_id);
        return;
      }
      if (data.status === 'cancelled') {
        if (progressFn) progressFn(null);
        uploadControls(false, false);
        report(data.message || '已取消上传', 'warn');
        await loadBatches();
        return;
      }
      if (data.status === 'error') {
        if (progressFn) progressFn(null);
        uploadControls(false, false);
        report(data.message || data.error || '任务失败', 'error');
        if (data.batch_id) await loadBatches();
        return;
      }
      const paused = !!data.paused;
      state.uploadPaused = paused;
      const pct = data.pct !== undefined && data.pct !== null
        ? Number(data.pct) : (UPLOAD_STAGE_PCT[data.stage] || 25);
      if (progressFn) {
        const est = state.uploadEstimate || {
          count: data.file_count, bytes: data.total_bytes, pdfCount: data.pdf_count,
        };
        const etaSec = uploadEtaSeconds(est, pct, elapsed);
        const text = (data.message || '处理中…')
          + ` · 已用时 ${elapsed}s`
          + (paused ? ' · 已打断' : (etaSec !== null ? ` · 预计剩余约 ${fmtDuration(etaSec)}` : ''));
        progressFn(pct, text, paused ? '已打断' : `${Math.round(pct)}%`);
        uploadControls(true, paused);
      } else {
        const eta = etaHint === undefined ? '' : etaHint;
        report(`${data.message || '处理中…'}${suffix} · 已用时 ${elapsed}s${eta ? '（' + eta + '）' : ''}`, 'loading');
      }
      await new Promise((r) => setTimeout(r, 800));
    }
  }

  // ------------------------------------------------------------------
  // 批次操作：重新 OCR / 重传 / 删除
  // ------------------------------------------------------------------
  function categoryOfBatch(b) {
    const kinds = new Set((b.images || []).map((i) => i.kind));
    if (kinds.size === 1) {
      const k = [...kinds][0];
      if (k === 'hard' || k === 'daily') return k;
    }
    const src = String(b.source_dir || '') + String(b.source_table || '');
    return src.includes('加硬镀膜') || src.includes('检验日报表') ? 'daily' : 'hard';
  }

  function setBatchBusy(busy) {
    state.batchBusy = busy;
    for (const btn of els.batchRows.querySelectorAll('button')) btn.disabled = busy;
  }

  async function reocrBatch(b) {
    if (state.batchBusy) return;
    if (!window.confirm(`用「${b.source_table || b.batch_id}」的原图重新 OCR 识别？\n若识别结果有变化会生成新批次，旧批次与人工核对结果保留。`)) return;
    setBatchBusy(true);
    setBatchActionStatus('已提交重新识别任务…', 'loading');
    try {
      const payload = await api(`/api/batch/${encodeURIComponent(b.batch_id)}/reocr`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({}),
      });
      const jobId = payload.data && payload.data.job_id;
      if (!jobId) throw new Error('服务端未返回 job_id');
      await pollUploadJob(jobId, setBatchActionStatus);
    } catch (err) {
      setBatchActionStatus('重新识别失败：' + formatApiError(err), 'error');
    } finally {
      setBatchBusy(false);
    }
  }

  function beginReupload(b) {
    if (state.batchBusy) return;
    state.reuploadTarget = b;
    if (els.reuploadInput) els.reuploadInput.click();
  }

  async function handleReuploadFiles(files) {
    const b = state.reuploadTarget;
    state.reuploadTarget = null;
    if (!b || !files || !files.length) return;
    setBatchBusy(true);
    setBatchActionStatus(`重传中（${files.length} 张图）…`, '');
    try {
      const payloadFiles = [];
      for (const f of files) payloadFiles.push({ name: f.name, data_b64: await fileToBase64(f) });
      const payload = await api('/api/upload', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          category: categoryOfBatch(b),
          files: payloadFiles,
          golden: null,
          run_vlm: false,
        }),
      });
      const jobId = payload.data && payload.data.job_id;
      if (!jobId) throw new Error('服务端未返回 job_id');
      await pollUploadJob(jobId, setBatchActionStatus);
      setBatchActionStatus(`重传已完成；旧批次 ${b.batch_id} 仍保留，确认无误后可在列表删除`, 'ok');
    } catch (err) {
      setBatchActionStatus('重传失败：' + formatApiError(err), 'error');
    } finally {
      setBatchBusy(false);
      if (els.reuploadInput) els.reuploadInput.value = '';
    }
  }

  async function deleteBatch(b) {
    if (state.batchBusy) return;
    if (!window.confirm(`确定删除批次「${b.source_table || b.batch_id}」？\n\n• 该批次将从列表移除，上传的原图文件会一并清理\n• 已写入的人工纠错记忆与字典保留\n• 此操作不可撤销`)) return;
    setBatchBusy(true);
    setBatchActionStatus('删除中…', 'loading');
    try {
      const payload = await api(`/api/batch/${encodeURIComponent(b.batch_id)}/delete`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ remove_files: true }),
      });
      const d = payload.data || {};
      await loadBatches();
      setBatchActionStatus(`已删除批次 ${b.batch_id}${d.files_removed ? `，清理 ${d.files_removed} 个上传文件` : ''}`, 'ok');
    } catch (err) {
      setBatchActionStatus('删除失败：' + formatApiError(err), 'error');
    } finally {
      setBatchBusy(false);
    }
  }

  async function purgeBatchMemory(b) {
    if (state.batchBusy) return;
    if (!window.confirm(`隔离批次「${b.source_table || b.batch_id}」的人工纠错记忆？\n\n适用于该批次曾出现裁图/文字错位、人工确认值不可信的情况。隔离后这些标注不再作为候选、VLM few-shot 或训练素材，历史审计记录保留。`)) return;
    setBatchBusy(true);
    setBatchActionStatus('隔离记忆中…', 'loading');
    try {
      const payload = await api('/api/memory/purge', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ batch_id: b.batch_id, reason: '批次格坐标错位，人工确认值隔离' }),
      });
      const d = payload.data || {};
      setBatchActionStatus(`已隔离 ${d.blocked ?? 0} 条记忆，清理 ${d.cleaned_candidates ?? 0} 个候选；可点「重新OCR」刷新新批次候选`, 'ok');
    } catch (err) {
      setBatchActionStatus('隔离记忆失败：' + formatApiError(err), 'error');
    } finally {
      setBatchBusy(false);
    }
  }

  async function auditBatch(b) {
    if (state.batchBusy) return;
    setBatchBusy(true);
    setBatchActionStatus('坐标自检已启动，逐格重跑 OCR 比对中…', 'loading');
    try {
      const payload = await api(`/api/batch/${encodeURIComponent(b.batch_id)}/geometry-audit`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({}),
      });
      const jobId = payload.data && payload.data.job_id;
      if (!jobId) throw new Error('服务端未返回 job_id');
      await pollUploadJob(jobId, setBatchActionStatus, '按格数而定，请稍候');
      const job = (await api(`/api/upload/${encodeURIComponent(jobId)}`)).data || {};
      const a = job.audit;
      if (a && a.mismatches && a.mismatches.length) {
        const sample = a.mismatches.slice(0, 3).map((m) =>
          `${m.field_name}(${m.grid_row}·${m.grid_col}) ${m.raw_ocr}≠${m.check_ocr || m.issue}`).join('；');
        setBatchActionStatus(`${job.message}。示例：${sample}`, a.mismatch ? 'warn' : 'ok');
      }
    } catch (err) {
      setBatchActionStatus('坐标自检失败：' + formatApiError(err), 'error');
    } finally {
      setBatchBusy(false);
    }
  }

  if (els.reuploadInput) {
    els.reuploadInput.addEventListener('change', () => {
      const files = Array.from(els.reuploadInput.files || []);
      if (files.length) handleReuploadFiles(files);
    });
  }

  els.uploadToggleBtn.addEventListener('click', () => {
    const hidden = els.uploadPanel.classList.toggle('hidden');
    els.uploadToggleBtn.setAttribute('aria-expanded', String(!hidden));
    if (!hidden) { setUpStatus(''); renderUpFileList(); }
  });
  els.upGoldenToggle.addEventListener('change', () => {
    showEl(els.upGoldenFields, els.upGoldenToggle.checked);
  });
  els.upSubmitBtn.addEventListener('click', () => submitUpload());
  const upPauseBtn = document.getElementById('upPauseBtn');
  const upResumeBtn = document.getElementById('upResumeBtn');
  const upCancelBtn = document.getElementById('upCancelBtn');
  if (upPauseBtn) upPauseBtn.addEventListener('click', () => uploadAction('pause'));
  if (upResumeBtn) upResumeBtn.addEventListener('click', () => uploadAction('resume'));
  if (upCancelBtn) upCancelBtn.addEventListener('click', () => uploadAction('cancel'));

  // ------------------------------------------------------------------
  // review view
  // ------------------------------------------------------------------
  async function openBatch(batchId, opts = {}) {
    const info = state.batches.find((b) => b.batch_id === batchId) || null;
    state.batchId = batchId;
    state.batchInfo = info;
    state.order = 'table';
    state.statusFilter = opts.status || 'pending';
    els.orderSelect.value = 'table';
    if (els.statusSelect) els.statusSelect.value = state.statusFilter;
    state.items = [];
    state.index = 0;
    state.current = null;
    state.pendingEdits.clear();
    state.flaggedFilter = false;
    if (els.flaggedToggle) els.flaggedToggle.checked = false;
    state.showStats = false;
    if (els.showStatsToggle) els.showStatsToggle.checked = false;
    state.imageLoaded = false;
    state.lastDecision = null;
    state.view = 'review';
    els.batchesView.classList.add('hidden');
    els.reviewView.classList.remove('hidden');
    showEl(els.batchHeader, true);
    showBatchesError('');
    showReviewError('');
    showMessage('');
    const fullName = info ? (info.source_table || info.source_dir || '') : '';
    const shortName = simplifyTableName(fullName);
    const headText = shortName ? `${shortName} · ${batchId}` : batchId;
    els.batchTitle.textContent = headText;
    els.batchTitle.title = fullName ? `${fullName}\n${batchId}` : batchId;
    els.batchSubtitle.textContent = headText;
    els.batchSubtitle.title = els.batchTitle.title;
    const fmtTag = document.getElementById('batchFmtTag');
    if (fmtTag) {
      const fmt = info && info.source_format === 'pdf' ? 'pdf'
        : info && info.source_format === 'mixed' ? 'jpg+pdf' : 'jpg';
      fmtTag.textContent = fmt;
      showEl(fmtTag, !!info);
    }
    syncNav('review');
    // 先把字典真值拉齐再渲染列表：否则 prefillFor 无法判断候选值是否落在闭集内，
    // 会把必然被拦死的记忆候选自动填进复核框。
    await ensureDictValues();
    await refreshBatch({ resetIndex: true, focusRecordId: opts.focusRecordId || null });
  }

  async function refreshBatch({ resetIndex = false, focusRecordId = null } = {}) {
    const batchId = state.batchId;
    if (!batchId) return;
    const token = ++state.loadToken;
    showReviewError('');
    try {
      const flaggedQs = state.flaggedFilter ? '&flagged=1' : '';
      const statsQs = state.showStats ? '' : '&hide_stats=1';
      const [summaryPayload, recordsPayload] = await Promise.all([
        api(`/api/batch/${encodeURIComponent(batchId)}/summary`),
        api(`/api/batch/${encodeURIComponent(batchId)}/records?status=${encodeURIComponent(state.statusFilter)}&order=${encodeURIComponent(state.order)}${flaggedQs}${statsQs}`),
      ]);
      if (token !== state.loadToken) return;
      state.summary = summaryPayload.data;
      state.statsHiddenCount = Number(recordsPayload.data && recordsPayload.data.stats_hidden) || 0;
      const allItems = (recordsPayload.data && recordsPayload.data.items) || [];
      state.allItems = allItems;
      // 清理已不属于待核对的草稿（已决策/已不在本批次的记录）
      const stillPending = new Set(allItems.filter((it) => it.review_status === 'pending').map((it) => it.record_id));
      for (const rid of Array.from(state.pendingEdits.keys())) {
        if (!stillPending.has(rid)) state.pendingEdits.delete(rid);
      }
      state.items = state.showOutsideTable ? allItems : allItems.filter(it => !(it.business_rule_flags||[]).some(f => f && f.code === 'OUTSIDE_TABLE'));
      if (state.fieldFilter) {
        state.items = state.items.filter(it => it.field_name === state.fieldFilter);
      }
      if (focusRecordId) {
        const idx = state.items.findIndex((it) => it.record_id === focusRecordId);
        state.index = idx >= 0 ? idx : Math.min(state.index, Math.max(0, state.items.length - 1));
      } else if (resetIndex) {
        state.index = 0;
      } else {
        state.index = Math.min(state.index, Math.max(0, state.items.length - 1));
      }
      renderSummary();
      renderList();
      renderCurrent();
    } catch (err) {
      if (token !== state.loadToken) return;
      showReviewError('加载批次失败：' + formatApiError(err));
    }
  }

  function renderSummary() {
    const s = state.summary || {};
    const total = Number(s.total || 0);
    const pending = Number(s.pending || 0);
    const deferred = Number(s.deferred || 0);
    const pendingWork = Number(s.pending_work ?? Math.max(0, pending - deferred));
    const confirmed = Number(s.confirmed || 0);
    const corrected = Number(s.corrected || 0);
    const keep = Number(s.keep_original || 0);
    const rejected = Number(s.rejected || 0);
    const cancelled = Number(s.cancelled || 0);
    const decided = Number(s.decided || 0);
    const statsPending = Number(s.stats_pending || 0);
    // 舍弃（cancelled）的记录不进核对分母，避免「已核对完却仍显示没满」
    const active = Math.max(0, total - cancelled);
    const pct = (n) => (active > 0 ? `${(100 * n) / active}%` : '0%');
    els.segConfirmed.style.width = pct(confirmed);
    els.segCorrected.style.width = pct(corrected);
    els.segKeep.style.width = pct(keep);
    els.segRejected.style.width = pct(rejected);
    els.segPending.style.width = pct(pendingWork);
    els.progressText.textContent =
      `总 ${active} · 已核对 ${decided} · 待核对 ${pendingWork}`
      + (statsPending ? ` · 统计行隐藏 ${statsPending}` : '')
      + (deferred ? ` · 暂存待定 ${deferred}` : '')
      + (cancelled ? ` · 已舍弃 ${cancelled}` : '');

    els.progressLegend.textContent = '';
    const legend = [
      ['pending', '待核对', pendingWork],
      ['confirmed', '已确认', confirmed],
      ['corrected', '已修正', corrected],
      ['keep', '保留原值', keep],
    ];
    if (rejected) legend.push(['rejected', '已拒绝', rejected]);
    if (cancelled) legend.push(['cancelled', '已舍弃', cancelled]);
    for (const [cls, label, count] of legend) {
      const item = document.createElement('span');
      item.className = 'legend-item';
      const dot = document.createElement('span');
      dot.className = 'dot ' + cls;
      const txt = document.createElement('span');
      txt.textContent = `${label} ${count}`;
      item.appendChild(dot);
      item.appendChild(txt);
      els.progressLegend.appendChild(item);
    }
    if (deferred) {
      const item = document.createElement('span');
      item.className = 'legend-item';
      const dot = document.createElement('span');
      dot.className = 'dot deferred';
      const txt = document.createElement('span');
      txt.textContent = `暂存待定 ${deferred}`;
      item.appendChild(dot);
      item.appendChild(txt);
      els.progressLegend.appendChild(item);
    }
    if (statsPending) {
      const item = document.createElement('span');
      item.className = 'legend-item';
      const dot = document.createElement('span');
      dot.className = 'dot stats-hidden';
      const txt = document.createElement('span');
      txt.textContent = `统计行隐藏 ${statsPending}`;
      txt.title = '被判为「统计行」默认隐藏的待核对格（更多 → 显示统计行 可查看），不计入待核对';
      item.appendChild(dot);
      item.appendChild(txt);
      els.progressLegend.appendChild(item);
    }
    if (s.skipped_events) {
      const item = document.createElement('span');
      item.className = 'legend-item';
      item.textContent = `跳过事件 ${s.skipped_events}`;
      els.progressLegend.appendChild(item);
    }

    const ready = Boolean(s.golden_export_ready);
    showEl(els.goldenBanner, ready);
    if (ready) {
      const def = Number(s.deferred || 0);
      els.goldenBanner.querySelector('span').textContent = def
        ? `已自动交付 ${s.decided || 0} 条（另有 ${def} 格暂存待定，未进入训练素材）`
        : `已自动交付 ${s.decided || 0} 条：CSV、按复核值命名裁图、训练字典与 rec_gt.txt 均已实时更新`;
    }
    if (els.goldenExportBtn) {
      els.goldenExportBtn.disabled = false;
      els.goldenExportBtn.title = '查看实时自动交付状态';
    }

    // 工作流步骤条：核对完成 → 第 3 步「重命名归档」亮起
    const flowSteps = document.querySelectorAll('.flow-steps .flow-step');
    if (flowSteps.length === 3) {
      flowSteps[1].classList.toggle('current', !ready);
      flowSteps[1].classList.toggle('done', ready);
      flowSteps[2].classList.toggle('current', ready);
    }

    // 读屏进度：已决策 / 总数
    if (els.progressBar) {
      els.progressBar.setAttribute('aria-valuemin', '0');
      els.progressBar.setAttribute('aria-valuemax', String(active));
      els.progressBar.setAttribute('aria-valuenow', String(decided));
      els.progressBar.setAttribute('aria-label', `核对进度：已核对 ${decided} / ${active}，待核对 ${pendingWork}，已舍弃 ${cancelled}`);
    }
  }

  function syncControls() {
    const hasCurrent = Boolean(state.current);
    const disabled = state.busy || (!hasCurrent && !state.selected.size);
    const decided = Boolean(state.current && state.current.review_status && state.current.review_status !== 'pending');
    const isDeferred = Boolean(state.current && state.current.deferred);
    for (const btn of [els.confirmBtn, els.discardBtn,
                       document.getElementById('rejectRowBtn'),
                       document.getElementById('vlmOpinionBtn')]) {
      if (btn) btn.disabled = disabled;
    }
    // 多选不再有独立「批量确认」按钮：确认 / 舍弃 / 暂存 / 一键 NA 都直接作用于勾选行
    const selN = state.selected.size;
    if (els.confirmBtn) {
      els.confirmBtn.innerHTML = selN > 0
        ? `确认选中 <kbd>${selN}</kbd> <kbd>Enter</kbd>`
        : '确认 <kbd>Enter</kbd>';
    }
    if (els.discardBtn) els.discardBtn.textContent = selN > 0 ? `舍弃选中 (${selN})` : '舍弃';
    if (els.oneClickNaBtn) els.oneClickNaBtn.textContent = selN > 0 ? `一键 NA (${selN})` : '一键 NA';
    // 同一个按钮两用：普通 pending → 「暂存」；暂存区里的记录 → 「退回待核对」
    els.skipBtn.textContent = (isDeferred ? '退回待核对' : '暂存') + (selN > 0 ? `选中 (${selN})` : '');
    els.skipBtn.disabled = disabled || (selN === 0 && decided && !isDeferred);
    els.skipBtn.title = isDeferred
      ? '把这格从「暂存待定」退回待核对工作区'
      : (decided ? '已核对记录无需暂存；直接改值 Enter 改判' : '实在认不准时先收进「暂存待定」，已确认的继续往下推');
    // 最后一条决策时 renderSummary 在 busy=true 下禁用导出；这里必须同步恢复
    if (els.goldenExportBtn) {
      els.goldenExportBtn.disabled = false;
    }
    if (els.batchClearSelBtn) els.batchClearSelBtn.disabled = state.busy;
  }

  els.goldenExportBtn.addEventListener('click', () => switchView('delivery'));

  const STATUS_LABEL = {
    pending: '待核对',
    deferred: '暂存待定',
    confirmed: '已确认',
    corrected: '已修正',
    keep_original: '保留原值',
    rejected: '已拒绝',
    cancelled: '已取消',
  };

  function statusBadgeCls(status) {
    switch (status) {
      case 'confirmed': return 'st-confirmed';
      case 'corrected': return 'st-corrected';
      case 'keep_original': return 'st-keep';
      case 'rejected': return 'st-rejected';
      case 'deferred': return 'st-deferred';
      default: return 'st-pending';
    }
  }

  // 展示用状态：暂存记录 review_status 仍是 pending，但显示为「暂存待定」
  function displayStatus(it) {
    if (!it) return 'pending';
    return it.deferred ? 'deferred' : (it.review_status || 'pending');
  }

  function isNumericLike(s) {
    return /^-?\d+(\.\d+)?$/.test(String(s).trim());
  }

  // 数字格规则（用户 2026-12-23 确认）：读数只有整数或 x.5；
  // 整数尾点/两点/三点水 = 前整数 + 0.5；单独 0 / 0. / . 或 0 后跟杂字符 = 0.5。
  function numberRuleSuggestion(raw, fieldType) {
    if (fieldType !== 'number') return null;
    const s = String(raw || '').trim().replace(/，|·/g, '.').replace(/[Oo]/g, '0').replace(/[lI]/g, '1');
    if (s === '.' || /^0(?:\.+|[^\d.]*)$/.test(s)) return '0.5';
    const m = s.match(/^(\d+)(?:\.{2,}|氵|シ|：|;|；|。|\.)\s*$/);
    if (m) return String(Number(m[1]) + 0.5);
    return null;
  }

  function nonEmpty(c) {
    return c && c.value !== null && c.value !== undefined && String(c.value) !== '';
  }

  // 这个值填进复核框能不能通过校验？
  // 闭集字段（加工要求）的值必须已在字典内，否则按 Enter 必然被拦 —— 表现为"点了没反应"。
  function valueAcceptable(fieldName, value) {
    const v = String(value == null ? '' : value).trim();
    if (!v || isEmptyValue(v)) return true;
    const key = canonicalField(fieldName);
    if (key !== '加工要求') return true;   // 目前只有加工要求走闭集校验
    const values = state.dictValues[key] || [];
    if (!values.length) return true;        // 字典还没加载出来，别误杀
    return values.includes(v);
  }

  const FIELD_ALIASES_JS = {
    '镀片种类': '镜片种类', '品名': '镜片种类', '订单号': '订单编号',
    'uv': 'UV', 'uv相关': 'UV', 'uv截止': 'UV', 'uv截止波长': 'UV'
  };
  function canonicalField(name) {
    const key = String(name || '').trim().toLowerCase();
    return FIELD_ALIASES_JS[key] || name;
  }
  // 仅这 4 类字段需要映射字典；镀膜工号/完成检验工号/炉号/数字结果列一律不进字典
  const DICT_FIELDS_JS = new Set(['加工要求', '镜片种类', 'UV', '订单编号']);
  function isDictField(name) {
    return DICT_FIELDS_JS.has(canonicalField(name));
  }

  // 字段级识别规则提示（两类手写表，详见《两类手写表识别要求.md》）
  const NUMBER_RULE_HINT = '数字列：只可能是整数或 x.5（尾点/两点=前整数+0.5，单独 0/0./.=0.5）；不做字典映射';
  const FIELD_RULES = {
    '镀膜工号': '字母+数字，OCR 一步准确 + 人工矫正；不进字典',
    '完成检验工号': '数字+字母，数字不重要，只看末尾字母（加硬班组）；不进字典',
    '炉号': '1~20 的数字，用「、」分隔，最多 4 个；或填「无」；不进字典',
    '订单编号': '按原单照填缩写或全称（cf、kc 直接填写，不做全称映射）；写出格可用扁长框（实线标准格/虚线扩展区）看全，OCR 乱码可实时加字典对照',
    '镜片种类': '屈光度+材质+球面/非+UV++；球=球面基片、球模=球面模块，两类不能混；有直径按写的，无直径默认 75',
    '加工要求': '英文大写缩写（可带颜色/膜层描述，如 蓝膜PSH、凸蓝膜、前蓝后绿）；含数字为歧义字形',
    '备注': '文本，OCR + 人工矫正；不进字典',
    'UV': 'UV 闭集字典；确认后自动入库',
  };
  function fieldRuleHint(it) {
    const key = canonicalField(it.field_name);
    if (FIELD_RULES[key]) return FIELD_RULES[key];
    if (it.field_type === 'number') return NUMBER_RULE_HINT;
    return '文本格：OCR + 人工矫正；不进字典';
  }

  // 字段级字符约束（与后端 _validate_field_value 一致）
  const EMPTY_VALUE_TOKENS = new Set(['na', 'null', 'none', '-', '--', '—', '－', '一', '/', '//', '\\', '／', '＼', '空']);
  const DEFAULT_COLOR_WORDS = ['淘镜抗红外膜', '前蓝后绿', '防雾膜', '防滑膜', '黄绿膜', '蓝膜', '防雾', '特殊', '蓝', '兰', '凸', '凹'];
  // 膜层/颜色描述允许的汉字（与后端 recognition_rules.DEFAULT_COATING_CHARS 一致）：凸蓝膜、蓝膜P、前蓝后绿…
  const DEFAULT_COATING_CHARS = '蓝绿黄红紫灰橙棕茶粉黑金白青彩透明亮暗哑前后上下左右内外凸凹双单向渐层色膜防雾滑反光抗红外变';
  function isEmptyValue(v) {
    return EMPTY_VALUE_TOKENS.has(String(v || '').trim().toLowerCase());
  }
  function validateFieldInput(cur, val) {
    const v = String(val || '').trim();
    if (!v) return '复核框不能为空；空值请填 NA';
    if (isEmptyValue(v)) return null;
    if (!cur) return null;
    const field = cur.field_name || '';
    if (field === '镀膜工号' || field === '完成检验工号') {
      return /^[A-Za-z0-9]+$/.test(v) ? null : `${field} 只能是字母和数字`;
    }
    if (field === '炉号') {
      // 与后端 recognition_rules.parse_furnace_value 同口径：
      // 「无」或 1~4 个 1~20 的整数，用「、」分隔（兼容 OCR 把顿号读成点/逗号/空格）
      if (v === '无') return null;
      if (!/^[0-9、,，.．\s]+$/.test(v)) return '炉号可为 1~20 的数字，最多 4 个，用「、」分隔，或填「无」';
      const parts = v.split(/[、,，.．\s]+/).filter(Boolean);
      if (parts.length < 1 || parts.length > 4 || parts.some(p => !/^\d{1,2}$/.test(p) || +p < 1 || +p > 20)) {
        return '炉号可为 1~20 的数字，最多 4 个，用「、」分隔，或填「无」';
      }
      return null;
    }
    if (cur.field_type === 'number') {
      if (/^(?:[0-9]+(?:\.5)?|-)$/.test(v)) return null;
      // 数字A/数字B 形式（126/7.5，OCR 可读作 126/7-5）：两侧均为数值即放行；
      // 统计口径 A+B 在识别端生效，标注按原文保留。
      // 含 '/' 但不是合法 A/B 形式直接拒绝，不落入单簇兜底（如 "126/" 是残缺 A/B）
      if (String(v).includes('/')) {
        const sides = String(v).replace(/[，。]/g, '.').split('/');
        if (sides.length === 2) {
          const sum = sides.reduce((acc, s) => {
            const t = s.trim().replace(/(\d)-(\d)/g, '$1.$2');
            return acc + (/^\d+(?:\.\d+)?$/.test(t) ? parseFloat(t) : NaN);
          }, 0);
          if (!Number.isNaN(sum) && sum >= 0 && sum <= 20000) return null;
        }
        return `${field} 是数量格，只能是整数或 x.5（或填 - 表示空）`;
      }
      // 备注噪声兜底（粘：3 / 破92）：全文恰好一个合法数字簇（整数或 x.5，≤20000）时放行
      const clusters = String(v).replace(/[，。]/g, '.').match(/\d+(?:\.\d+)?/g) || [];
      if (clusters.length === 1) {
        const f = parseFloat(clusters[0]);
        if (f >= 0 && f <= 20000 && (Number.isInteger(f) || Number.isInteger(f * 2))) return null;
      }
      return `${field} 是数量格，只能是整数或 x.5（或填 - 表示空）`;
    }
    if (field === '订单编号') {
      // 按原单照填：cf / kc 等缩写直接写字面值，不做全称映射；
      // 直径符号变体（φ/⌀/∅/ø/￠）统一归一成 Ø 记成直径
      const norm = v.replace(/[φΦϕ⌀∅øØ￠]/g, 'Ø');
      return /^[A-Za-z0-9\u4e00-\u9fffØ][A-Za-z0-9\u4e00-\u9fffØ._\-/()*+ ]*$/.test(norm)
        ? null : `订单编号只能是缩写/全称标识符：${norm}`;
    }
    if (field === '加工要求') {
      const rules = state.recognitionRules || {};
      const g = (rules.column_grammars && rules.column_grammars['加工要求']) || {};
      const colors = (g.occasional_color_words || DEFAULT_COLOR_WORDS).slice().sort((a, b) => b.length - a.length);
      let rest = v;
      for (const w of colors) rest = rest.split(w).join('');
      rest = rest.replace(/\s+/g, '');
      const pattern = g.allowed_pattern || '^[A-Za-z—\\-\\s/]+$';
      if (/\d/.test(v)) {
        return `加工要求「${v}」含数字，是 EI / EMI / PEMI 的歧义 OCR 字形；请对照原图选英文大写缩写`;
      }
      if (rest === '' && v.trim() !== '') return null;
      const refSet = new Set(String(g.coating_chars || DEFAULT_COATING_CHARS).split(''));
      const cn = Array.from(rest).filter((ch) => /[\u4e00-\u9fff]/.test(ch)).join('');
      const letters = Array.from(rest).filter((ch) => !/[\u4e00-\u9fff]/.test(ch)).join('');
      if (cn && Array.from(cn).some((ch) => !refSet.has(ch))) {
        return `加工要求「${v}」不合法：只允许英文字母、连字符与颜色/膜层描述（如 蓝膜、凸蓝膜、前蓝后绿、防滑膜）`;
      }
      if (letters && !new RegExp(pattern).test(letters)) {
        return `加工要求「${v}」不合法：只允许英文字母、连字符与颜色/膜层描述（如 蓝膜、凸蓝膜、前蓝后绿、防滑膜）`;
      }
      if (letters || cn) return null;
      return `加工要求「${v}」不合法：只允许英文字母、连字符与颜色/膜层描述（如 蓝膜、凸蓝膜、前蓝后绿、防滑膜）`;
    }
    return null;
  }
  function renderFieldError(cur, val) {
    const err = validateFieldInput(cur, val);
    if (els.fieldValueError) {
      els.fieldValueError.textContent = err || '';
      showEl(els.fieldValueError, Boolean(err));
    }
    if (els.quickDictBtn) {
      const show = Boolean(cur && isDictField(cur.field_name));
      showEl(els.quickDictBtn, show);
      els.quickDictBtn.classList.remove('attention');
    }
    return err;
  }

  // ------------------------------------------------------------------
  // 行内定位：按 record_id 精确找到那一行的复核框。
  // 不用 state.currentInput —— 它在列表重建后可能已经指向被丢弃的旧节点，
  // 导致候选值填到别的行、或填进一个已经不在页面上的输入框。
  // ------------------------------------------------------------------
  function cssEscape(v) {
    const s = String(v == null ? '' : v);
    return (window.CSS && typeof CSS.escape === 'function') ? CSS.escape(s) : s.replace(/["\\]/g, '\\$&');
  }
  function rowInputFor(recordId) {
    if (!recordId) return null;
    return els.listRows.querySelector(`input.row-input:not(.map-input)[data-record-id="${cssEscape(recordId)}"]`);
  }
  function rowMsgFor(recordId) {
    const input = rowInputFor(recordId);
    if (!input) return null;
    const td = input.closest('td');
    return td ? td.querySelector('.row-msg') : null;
  }
  // 把候选值填进它自己所属的那一行（按 record_id 定位）
  function fillRowValue(recordId, value) {
    let input = rowInputFor(recordId);
    if (!input && state.current && state.current.record_id === recordId) input = state.currentInput;
    if (!input) return false;
    input.value = value === null || value === undefined ? '' : String(value);
    input.focus();
    state.currentInput = input;
    return true;
  }
  // 行内提示：贴在正在编辑的那一行下面。
  // 以前错误只出现在页面顶部横幅，离行太远 —— 用户看不到就以为"点了没反应"。
  function setRowMessage(recordId, text, action) {
    const box = rowMsgFor(recordId);
    if (!box) return;
    box.textContent = '';
    if (!text) { box.classList.add('hidden'); return; }
    box.classList.remove('hidden');
    const span = document.createElement('span');
    span.className = 'row-msg-text';
    span.textContent = text;
    box.appendChild(span);
    if (action) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'row-msg-btn';
      btn.textContent = action.label;
      btn.title = action.title || '';
      btn.addEventListener('click', (e) => { e.stopPropagation(); action.run(); });
      box.appendChild(btn);
    }
  }
  function clearRowMessage(recordId) {
    setRowMessage(recordId, '');
  }

  // 候选弹层：RapidOCR 自由识别 / 规则修复 / VLM / 词典记忆，全部只作候选，人工点选后可改
  function closeCandidatePopover() {
    if (!els.candidatePopover) return;
    els.candidatePopover.classList.add('hidden');
    els.candidatePopover.textContent = '';
  }
  function collectCandidates(it) {
    const groups = [
      ['RapidOCR 自由识别', []],
      ['规则修复', []],
      ['VLM 全格第二读法', []],
      ['词典 / 记忆', []],
      ['成品表对照', []],
    ];
    const push = (idx, value, note) => {
      if (value === null || value === undefined) return;
      const s = String(value).trim();
      if (!s || groups[idx][1].some(x => x.value === s)) return;
      groups[idx][1].push({ value: s, note: note || '' });
    };
    if (it.raw_ocr !== null && it.raw_ocr !== undefined && String(it.raw_ocr).trim()) {
      push(0, it.raw_ocr, 'OCR 原字形，不自动放行');
    }
    const ruleVal = numberRuleSuggestion(it.raw_ocr, it.field_type);
    if (ruleVal) push(1, ruleVal, '数字列规则建议');
    for (const c of (Array.isArray(it.suggested_candidates) ? it.suggested_candidates : [])) {
      if (!nonEmpty(c)) continue;
      const src = String(c.source || '');
      if (src.startsWith('vlm:')) push(2, c.value, c.reason || '');
      else if (/rule|digit|number/i.test(src)) push(1, c.value, c.reason || '');
      else if (/golden|whole_table/i.test(src)) push(4, c.value, c.reason || '');
      else if (src.startsWith('memory:') || src.startsWith('dict:')) push(3, c.value, c.reason || '');
      else push(0, c.value, c.reason || '');
    }
    for (const s of (state.dictSuggestions[it.record_id] || [])) {
      push(3, s.truth, s.exact ? '词典命中' : `词典相似 ${s.score}`);
    }
    return groups.filter(g => g[1].length);
  }
  function toggleCandidatePopover(it, anchor) {
    if (!els.candidatePopover) return;
    if (!els.candidatePopover.classList.contains('hidden')) {
      closeCandidatePopover();
      return;
    }
    const groups = collectCandidates(it);
    els.candidatePopover.textContent = '';
    const head = document.createElement('div');
    head.className = 'pop-head';
    head.innerHTML = `<strong>候选 · ${escapeHtml(it.field_name || '')}</strong><span class="muted small-note">点击填入，可修改后 Enter 确认</span>`;
    els.candidatePopover.appendChild(head);
    if (!groups.length) {
      const empty = document.createElement('div');
      empty.className = 'muted small-note pop-empty';
      empty.textContent = '无候选，请对照原图手输';
      els.candidatePopover.appendChild(empty);
    }
    for (const [label, list] of groups) {
      const sec = document.createElement('div');
      sec.className = 'pop-group';
      const t = document.createElement('div');
      t.className = 'pop-group-title';
      t.textContent = label;
      sec.appendChild(t);
      for (const c of list) {
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'pop-candidate';
        btn.title = c.note;
        btn.textContent = c.value;
        btn.addEventListener('click', () => {
          fillRowValue(it.record_id, c.value);
          closeCandidatePopover();
        });
        sec.appendChild(btn);
      }
      els.candidatePopover.appendChild(sec);
    }
    if (anchor) {
      const r = anchor.getBoundingClientRect();
      const host = els.candidatePopover.closest('.list-panel') || document.body;
      const hr = host.getBoundingClientRect();
      els.candidatePopover.style.top = `${Math.min(r.bottom - hr.top + 4, Math.max(8, hr.height - 220))}px`;
      els.candidatePopover.style.left = `${Math.min(Math.max(8, r.left - hr.left - 120), Math.max(8, hr.width - 300))}px`;
    }
    els.candidatePopover.classList.remove('hidden');
  }
  document.addEventListener('click', (e) => {
    if (!els.candidatePopover || els.candidatePopover.classList.contains('hidden')) return;
    if (e.target.closest('#candidatePopover') || e.target.closest('.row-cand-btn')) return;
    closeCandidatePopover();
  });
  function scrollRowIntoView(recordId) {
    const input = rowInputFor(recordId);
    if (input && typeof input.scrollIntoView === 'function') {
      input.scrollIntoView({ block: 'nearest' });
    }
  }
  // 值不在字典里时，给一条能直接执行出路，而不是死路
  function dictFixAction(cur, val) {
    if (!cur || !isDictField(cur.field_name)) return null;
    const v = String(val || '').trim();
    if (!v || isEmptyValue(v)) return null;
    const key = canonicalField(cur.field_name);
    const values = state.dictValues[key] || [];
    if (values.length && values.includes(v)) return null;
    return {
      label: '＋ 加字典并确认',
      title: `把「${v}」登记进${key}字典，然后立即确认本行`,
      run: () => addDictAndDecide(cur, v),
    };
  }
  async function addDictAndDecide(cur, val) {
    if (state.busy) return;
    const key = canonicalField(cur.field_name);
    const raw = String(cur.raw_ocr || '').trim() || val;
    let ready = false;
    setBusy(true);
    try {
      const payload = await api('/api/dict/add', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          ocr_raw: raw,
          truth: val,
          field_name: cur.field_name || '',
          allow_new_value: key === '加工要求',
          note: '复核行内一键加字典并确认',
        }),
      });
      const d = payload.data || {};
      if (d.ambiguous || d.approved === false) {
        const why = d.reason || d.message || '未知原因';
        showMessage('加字典未通过：' + why, 'warn');
        setRowMessage(cur.record_id, '加字典未通过：' + why, null);
        return;
      }
      state.dictValuesLoaded = false;
      await ensureDictValues();
      showMessage(`已加入${key}字典：${val}`, 'ok');
      ready = true;
    } catch (err) {
      const msg = '加字典失败：' + formatApiError(err);
      showMessage(msg, 'error');
      setRowMessage(cur.record_id, msg, null);
      return;
    } finally {
      setBusy(false);
    }
    // doDecide 自身会检查 busy，所以必须在 setBusy(false) 之后再调
    if (ready) {
      // 保证 doDecide 操作的就是这一行（防止用户在等待期间切换了选中行）
      if (!state.current || state.current.record_id !== cur.record_id) {
        const idx = state.items.findIndex((it) => it.record_id === cur.record_id);
        if (idx >= 0) selectItem(idx, { force: true });
      }
      await doDecide('submit', val);
    }
  }

  // 外框线常被 OCR 读成 1 / l / L / - / 一：数字格命中这些值时自动内缩重检，二次确认
  const BORDER_LINE_RAW = new Set(['1', 'l', 'L', 'I', '|', '-', '—', '－', '一', '.', '。', '/', '\\']);
  function needsRecheck(cur) {
    return cur && cur.field_type === 'number' && BORDER_LINE_RAW.has(String(cur.raw_ocr || '').trim());
  }
  const recheckToken = { v: 0 };
  async function maybeRecheck(cur, engine = 'rapid') {
    if (!needsRecheck(cur)) { state.recheck = null; return; }
    const token = ++recheckToken.v;
    try {
      const payload = await api('/api/record/recheck', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ record_id: cur.record_id, engine }),
      });
      if (token !== recheckToken.v || !state.current || state.current.record_id !== cur.record_id) return;
      const d = payload.data || {};
      state.recheck = d;
      updateCrop();
      const cands = (d.candidates || []).slice(0, 3);
      if (!cands.length) {
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'candidate recheck-suggest';
        btn.textContent = '内缩重检：无结果（可能是外框线/空格）';
        btn.title = '原框疑似外框线，内缩后未识别到字符';
        els.candidatesBox.appendChild(btn);
        const vbtn = document.createElement('button');
        vbtn.type = 'button';
        vbtn.className = 'candidate recheck-suggest';
        vbtn.textContent = 'VLM 内缩重检';
        vbtn.title = '把内缩后的中间区域交给 VLM 再判一次（较慢，需配置 VLM）';
        vbtn.addEventListener('click', () => maybeRecheck(cur, 'vlm'));
        els.candidatesBox.appendChild(vbtn);
        return;
      }
      for (const c of cands) {
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'candidate recheck-suggest';
        const src = document.createElement('span');
        src.className = 'candidate-source';
        src.textContent = d.engine === 'vlm' ? 'VLM 内缩重检' : '内缩重检';
        const val = document.createElement('span');
        val.className = 'candidate-value';
        val.textContent = `${c.value} ${Math.round(c.score * 100)}%`;
        btn.title = `原框 "${d.original}" 疑似单元格外框线；内缩 ${Math.round((d.inset || 0.18) * 100)}% 后重检结果，点击填入并按 Enter 二次确认`;
        btn.appendChild(src);
        btn.appendChild(val);
        btn.addEventListener('click', () => {
          fillRowValue(cur.record_id, c.value);
        });
        els.candidatesBox.appendChild(btn);
      }
    } catch (_) { /* 重检失败静默，保留原值由人工判断 */ }
  }

  async function ensureDictValues() {
    if (state.dictValuesLoaded) return;
    try {
      const payload = await api('/api/dict/values');
      state.dictValues = (payload.data && payload.data.values) || {};
      state.dictValuesLoaded = true;
      for (const input of els.listRows.querySelectorAll('.row-input')) {
        attachDatalist(input, input.dataset.field || '');
      }
    } catch (_) { /* 词典值加载失败静默：下拉只是辅助 */ }
  }

  function attachDatalist(input, fieldName) {
    if (!state.dictValuesLoaded || !input) return;
    const field = canonicalField(fieldName);
    const values = state.dictValues[field];
    if (!values || !values.length) return;
    let dl = state.dictDatalists[field];
    if (!dl) {
      dl = document.createElement('datalist');
      dl.id = 'dl-dict-' + field;
      for (const v of values) {
        const opt = document.createElement('option');
        opt.value = v;
        dl.appendChild(opt);
      }
      document.body.appendChild(dl);
      state.dictDatalists[field] = dl;
    }
    input.setAttribute('list', dl.id);
  }

  // 边界字典模糊匹配：pending 文本格自动建议「已批准映射里最像的 truth」
  const dictSuggestToken = { v: 0 };
  async function fetchDictSuggestions(cur) {
    const rawStr = String(cur.raw_ocr || '').trim();
    if (!isDictField(cur.field_name)) return; // 非词典字段不做映射建议
    if (!rawStr || isNumericLike(rawStr)) return; // 纯数字格不做词典映射
    if (cur.review_status && cur.review_status !== 'pending') return;
    const token = ++dictSuggestToken.v;
    try {
      const payload = await api(`/api/dict/suggest?raw=${encodeURIComponent(rawStr)}&field=${encodeURIComponent(cur.field_name || '')}&limit=5`);
      if (token !== dictSuggestToken.v) return;
      if (!state.current || state.current.record_id !== cur.record_id) return;
      const items = (payload.data && payload.data.items) || [];
      state.dictSuggestions[cur.record_id] = items;
      if (!items.length) return;
      for (const s of items) {
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'candidate dict-suggest';
        const src = document.createElement('span');
        src.className = 'candidate-source';
        src.textContent = s.exact ? (s.special ? '空值等价' : (s.pattern ? '模式' : '词典精确'))
          : `相似 ${s.score}`;
        const val = document.createElement('span');
        val.className = 'candidate-value';
        val.textContent = s.truth;
        btn.title = `已批准映射：${s.ocr_raw} → ${s.truth}（${s.exact ? '精确命中' : '仅相似参考，需人工确认'}）`;
        btn.appendChild(src);
        btn.appendChild(val);
        btn.addEventListener('click', () => {
          fillRowValue(cur.record_id, s.truth);
        });
        els.candidatesBox.appendChild(btn);
      }
      // 不自动预填：所有来源只作候选，人工点选或手输后确认
    } catch (_) { /* 建议失败静默 */ }
  }

  function prefillFor(it) {
    // 复核框只反映已确认的人工字面值；pending 一律留空，候选不自动预填。
    const decided = Boolean(it.review_status && it.review_status !== 'pending');
    if (decided && it.final_value !== null && it.final_value !== undefined) {
      return String(it.final_value);
    }
    return '';
  }

  function syncOrderWideButton(cur) {
    if (!els.orderWideBtn) return;
    showEl(els.orderWideBtn, Boolean(cur && cur.field_name === '订单编号'));
    els.orderWideBtn.textContent = state.orderWideOn ? '扁长框：开' : '扁长框：关';
    els.orderWideBtn.setAttribute('aria-pressed', state.orderWideOn ? 'true' : 'false');
    els.orderWideBtn.classList.toggle('active', state.orderWideOn);
  }

  function clearCurrentMeta() {
    els.fieldName.textContent = '';
    els.rowCol.textContent = '';
    els.rowCol.classList.add('hidden');
    els.reviewStatus.textContent = '';
    els.reviewStatus.classList.add('hidden');
    els.confidence.textContent = '';
    els.flagsBox.textContent = '';
    els.rawOcr.textContent = '';
    els.originalValue.textContent = '';
    els.candidatesBox.textContent = '';
    showEl(els.fieldRuleHint, false);
    els.fieldRuleHint.textContent = '';
    showEl(els.fieldValueError, false);
    showEl(els.quickDictBtn, false);
    showEl(els.quickDictPanel, false);
    showEl(els.orderWideBtn, false);
    state.recheck = null;
    showEl(els.warningsBox, false);
    els.warningsBox.textContent = '';
    const canvas = els.cropCanvas;
    const ctx = canvas.getContext('2d');
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    canvas.style.display = 'none';
    els.cropEmpty.style.display = 'block';
    els.cropEmpty.textContent = '';
  }

  function buildListRow(it, idx) {
    const tr = document.createElement('tr');
    tr.className = 'list-row' + (it.review_status && it.review_status !== 'pending' ? ' decided' : '');
    tr.dataset.idx = String(idx);
    if (state.current && state.current.record_id === it.record_id) tr.classList.add('selected');
    if (state.selected.has(it.record_id)) tr.classList.add('checked');

    // 批量多选
    const tdSel = document.createElement('td');
    tdSel.className = 'sel-cell';
    const cb = document.createElement('input');
    cb.type = 'checkbox';
    cb.className = 'row-check';
    cb.checked = state.selected.has(it.record_id);
    cb.title = '勾选用于批量确认';
    cb.addEventListener('click', (e) => e.stopPropagation());
    cb.addEventListener('change', () => {
      if (cb.checked) state.selected.add(it.record_id);
      else state.selected.delete(it.record_id);
      tr.classList.toggle('checked', cb.checked);
      syncSelectionUI();
    });
    tdSel.appendChild(cb);
    tr.appendChild(tdSel);

    // ⚑ 用户标记
    const tdFlag = document.createElement('td');
    tdFlag.className = 'flag-cell';
    const flagBtn = document.createElement('button');
    flagBtn.type = 'button';
    flagBtn.className = 'flag-btn' + (it.user_flagged ? ' flagged' : '');
    flagBtn.innerHTML = icon('flag');
    flagBtn.setAttribute('aria-label', it.user_flagged ? '取消标记' : '标记此格');
    flagBtn.setAttribute('aria-pressed', String(Boolean(it.user_flagged)));
    flagBtn.title = it.user_flagged ? '取消标记' : '标记此格（后续查找 / 批量重标注）';
    flagBtn.addEventListener('click', (e) => { e.stopPropagation(); toggleFlag(it, flagBtn); });
    tdFlag.appendChild(flagBtn);
    tr.appendChild(tdFlag);

    const tdField = document.createElement('td');
    tdField.textContent = it.field_name || '';
    tdField.title = it.field_type || '';
    tr.appendChild(tdField);

    const tdRC = document.createElement('td');
    tdRC.className = 'mono dim';
    tdRC.textContent = `${it.grid_row ?? ''}·${it.grid_col ?? ''}`;
    tr.appendChild(tdRC);

    const tdRaw = document.createElement('td');
    tdRaw.className = 'mono';
    tdRaw.textContent = it.raw_ocr === null || it.raw_ocr === undefined ? '' : String(it.raw_ocr);
    tr.appendChild(tdRaw);

    // 复核值输入框（pending 不自动预填，候选由弹层人工点选）
    const tdInput = document.createElement('td');
    tdInput.className = 'row-input-cell';
    const input = document.createElement('input');
    input.type = 'text';
    input.className = 'row-input';
    input.value = prefillFor(it);
    const savedEdit = state.pendingEdits.get(it.record_id);
    if (savedEdit !== undefined) input.value = savedEdit; // 恢复未提交的填写草稿
    input.placeholder = it.raw_ocr === null || it.raw_ocr === undefined ? '' : String(it.raw_ocr);
    input.spellcheck = false;
    input.setAttribute('autocomplete', 'off');
    input.dataset.recordId = it.record_id;
    input.dataset.field = it.field_name || '';
    attachDatalist(input, it.field_name);
    input.addEventListener('input', () => {
      // 跟踪未提交草稿：与预填一致则清除，否则记录，重渲染后恢复
      if (String(input.value) === String(prefillFor(it))) state.pendingEdits.delete(it.record_id);
      else state.pendingEdits.set(it.record_id, String(input.value));
    });
    input.addEventListener('focus', () => { if (state.index !== idx) selectItem(idx, { skipFocus: true }); });
    input.addEventListener('keydown', (e) => {
      if (e.isComposing || e.keyCode === 229) return;
      if (e.key === 'Enter') { e.preventDefault(); decideCurrent(); }
    });
    tdInput.appendChild(input);
    if (it.column_rule_error) tdInput.classList.add('rule-error');
    const candBtn = document.createElement('button');
    candBtn.type = 'button';
    candBtn.className = 'row-cand-btn';
    candBtn.textContent = '候选';
    candBtn.title = 'RapidOCR / 规则修复 / VLM 候选';
    candBtn.addEventListener('click', (e) => {
      e.stopPropagation();
      toggleCandidatePopover(it, candBtn);
    });
    tdInput.appendChild(candBtn);
    if (isDictField(it.field_name)) {
      const qbtn = document.createElement('button');
      qbtn.type = 'button';
      qbtn.className = 'row-dict-btn';
      qbtn.innerHTML = icon('plus');
      qbtn.title = `实时把本行 ${String(it.raw_ocr || '').trim() || 'OCR值'} → 复核值 加入字典`;
      qbtn.addEventListener('click', (e) => {
        e.stopPropagation();
        openQuickDict(it, input.value);
      });
      tdInput.appendChild(qbtn);
    }
    // 行内提示容器：校验失败 / 字典修复按钮都落在这里（贴着那一行，不再只有页面顶部横幅）
    const rowMsg = document.createElement('div');
    rowMsg.className = 'row-msg hidden';
    tdInput.appendChild(rowMsg);
    tr.appendChild(tdInput);

    const tdStatus = document.createElement('td');
    const statusCell = document.createElement('div');
    statusCell.className = 'status-cell';
    const badge = document.createElement('span');
    const dispStatus = displayStatus(it);
    badge.className = 'status-badge ' + statusBadgeCls(dispStatus);
    badge.textContent = STATUS_LABEL[dispStatus] || it.review_status || '待核对';
    statusCell.appendChild(badge);
    // 「已归档」标识：裁图已按复核值重命名到 runs/labeled/<复核值>/<record_id>.jpg
    const arch = document.createElement('span');
    arch.className = 'archive-badge' + (it.labeled ? '' : ' hidden');
    arch.textContent = '已归档';
    arch.title = it.labeled_path ? `裁图已重命名归档：${it.labeled_path}` : '裁图已重命名归档';
    statusCell.appendChild(arch);
    tdStatus.appendChild(statusCell);
    tr.appendChild(tdStatus);

    tr.addEventListener('click', () => { if (state.index !== idx) selectItem(idx); });
    return tr;
  }

  function renderFieldChips() {
    if (!els.fieldChips) return;
    const counts = {};
    for (const it of (state.allItems || [])) {
      const f = it.field_name || '未知';
      counts[f] = (counts[f] || 0) + 1;
    }
    state.fieldCounts = counts;
    els.fieldChips.textContent = '';
    const addChip = (label, key, count) => {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'field-chip' + (state.fieldFilter === key ? ' active' : '');
      btn.textContent = count === undefined ? label : `${label} ${count}`;
      btn.addEventListener('click', () => {
        state.fieldFilter = key;
        refreshBatch({ resetIndex: true });
      });
      els.fieldChips.appendChild(btn);
    };
    addChip('全部列', '', (state.allItems || []).length);
    for (const f of Object.keys(counts)) addChip(f, f, counts[f]);
  }

  function renderList() {
    renderFieldChips();
    els.listRows.textContent = '';
    if (!state.items.length) {
      const tr = document.createElement('tr');
      const td = document.createElement('td');
      td.colSpan = 7;
      td.className = 'empty-cell';
      td.textContent = state.flaggedFilter
        ? '当前筛选下没有带标记的记录。取消「只看标记」或切换状态后重试。'
        : (state.statsHiddenCount
          ? `当前筛选下没有记录：有 ${state.statsHiddenCount} 行被判为「统计行」已隐藏（勾选「更多 → 显示统计行」查看；整批都隐藏通常是表类型选错，如把「生产记录表」按「日报表」上传）。`
          : '当前筛选下没有记录。可切换「状态」筛选或调整排序。');
      tr.appendChild(td);
      els.listRows.appendChild(tr);
      return;
    }
    for (let i = 0; i < state.items.length; i += 1) {
      els.listRows.appendChild(buildListRow(state.items[i], i));
    }
    syncSelectionUI();
    fillDictColumn();
  }

  function syncSelectionUI() {
    const valid = state.items.filter((it) => state.selected.has(it.record_id)).length;
    if (state.selected.size !== valid) {
      // 清理切换批次/筛选后不在当前列表的勾选
      for (const rid of Array.from(state.selected)) {
        if (!state.items.some((it) => it.record_id === rid)) state.selected.delete(rid);
      }
    }
    const n = state.selected.size;
    showEl(els.batchClearSelBtn, n > 0);
    if (els.selectAllBox) {
      els.selectAllBox.checked = n > 0 && n === state.items.length;
      els.selectAllBox.indeterminate = n > 0 && n < state.items.length;
    }
    const bar = els.listRows && els.listRows.closest('.list-panel');
    const tb = bar && bar.querySelector('.list-toolbar');
    if (tb) tb.classList.toggle('has-selection', n > 0);
    syncControls();
  }

  // 映射值列：批量边界字典模糊匹配；命中填入输入框（未手改时），未命中留空可手填
  const dictColumnToken = { v: 0 };
  async function fillDictColumn() {
    const token = ++dictColumnToken.v;
    const jobs = [];
    for (const it of state.items) {
      if (!isDictField(it.field_name)) continue; // 非词典字段不填映射值
      const raw = String(it.raw_ocr || '').trim();
      if (!raw || isNumericLike(raw)) continue; // 纯数字/空 raw 不做词典映射
      jobs.push({ record_id: it.record_id, raw, field: it.field_name || '' });
      if (jobs.length >= 400) break;
    }
    if (!jobs.length) return;
    try {
      const payload = await api('/api/dict/suggest-batch', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ items: jobs }),
      });
      if (token !== dictColumnToken.v) return; // 列表已重建，丢弃过期结果
      const map = (payload.data && payload.data.items) || {};
      for (const tr of els.listRows.children) {
        const idx = Number(tr.dataset.idx);
        const it = state.items[idx];
        if (!it) continue;
        const s = map[it.record_id];
        const mi = tr.querySelector('.map-input');
        if (!mi || !s) continue;
        const kind = s.exact ? (s.special ? '空值等价' : (s.pattern ? '模式规则' : '精确命中'))
          : `相似参考 ${s.score}（不自动套用）`;
        mi.title = `已批准映射：${s.ocr_raw} → ${s.truth}${s.diameter_flag ? '（含直径标注）' : ''} · ${kind}；可直接改填后 Enter 添加/修正映射`;
        mi.classList.toggle('dict-weak', !s.exact);
        if (mi.dataset.dirty) continue; // 用户已手填，不覆盖
        if (s.auto_fill) {
          mi.value = s.truth;
          mi.classList.toggle('dict-hit', true);
        } else {
          mi.placeholder = s.truth; // 弱相似只提示，不填入
          mi.classList.toggle('dict-hit', false);
        }
      }
    } catch (_) { /* 匹配失败静默，输入框留空可手填 */ }
  }

  // 映射值列 Enter → 添加/修正映射（非歧义直接入库，写错可改后重提）
  async function submitMapping(it, input) {
    const truth = String(input.value || '').trim();
    const raw = String(it.raw_ocr || '').trim();
    if (!truth) { showMessage('映射值不能为空', 'warn'); return; }
    if (!raw) { showMessage('该行没有 OCR raw，无法建立映射', 'warn'); return; }
    if (truth === raw) { showMessage('映射值与 raw 相同，无需建立映射', 'info'); return; }
    input.disabled = true;
    try {
      const payload = await api('/api/dict/add', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ ocr_raw: raw, truth, field_name: it.field_name || '', note: '映射值列填写' }),
      });
      const d = payload.data || {};
      if (d.idempotent) {
        showMessage('该映射已存在（无需重复添加）', 'info');
      } else if (d.ambiguous) {
        showMessage(`已登记「待人工判断」：${d.reason || ''}（不进硬映射）`, 'warn');
      } else {
        showMessage('映射已入库（下次识别/复核自动套用），写错可直接改后重新 Enter', 'ok');
      }
    } catch (err) {
      showMessage('映射添加失败：' + formatApiError(err), 'error');
    } finally {
      input.disabled = false;
    }
  }

  function updateListRow(idx) {
    const it = state.items[idx];
    const tr = els.listRows.querySelector(`tr[data-idx="${idx}"]`);
    if (!it || !tr) return;
    tr.classList.toggle('decided', Boolean(it.review_status && it.review_status !== 'pending'));
    const badge = tr.querySelector('.status-badge');
    if (badge) {
      const dispStatus = displayStatus(it);
      badge.className = 'status-badge ' + statusBadgeCls(dispStatus);
      badge.textContent = STATUS_LABEL[dispStatus] || it.review_status || '';
    }
    const arch = tr.querySelector('.archive-badge');
    if (arch) {
      arch.classList.toggle('hidden', !it.labeled);
      arch.title = it.labeled_path ? `裁图已重命名归档：${it.labeled_path}` : '裁图已重命名归档';
    }
    const tdInput = tr.querySelector('td.row-input-cell');
    if (tdInput) tdInput.classList.toggle('rule-error', Boolean(it.column_rule_error));
    const input = tr.querySelector('input.row-input:not(.map-input)');
    if (input && it.review_status && it.review_status !== 'pending') {
      input.value = String(it.final_value ?? '');
    }
  }

  function selectItem(idx, { skipFocus = false, force = false } = {}) {
    // force：决策成功后内部推进到下一格；普通用户点击/键盘在 busy 时仍禁止切换
    if (state.busy && !force) return;
    if (idx < 0 || idx >= state.items.length) return;
    state.index = idx;
    for (const tr of els.listRows.children) {
      const i = Number(tr.dataset.idx);
      tr.classList.toggle('selected', i === idx);
      if (i === idx) tr.scrollIntoView({ block: 'nearest' });
    }
    renderCurrent({ skipFocus });
  }

  async function toggleFlag(it, btn) {
    if (state.busy) return;
    btn.disabled = true;
    try {
      const payload = await api('/api/record/flag', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ record_id: it.record_id }),
      });
      it.user_flagged = !!payload.data.flagged;
      btn.innerHTML = icon('flag');
      btn.setAttribute('aria-label', it.user_flagged ? '取消标记' : '标记此格');
      btn.setAttribute('aria-pressed', String(it.user_flagged));
      btn.className = 'flag-btn' + (it.user_flagged ? ' flagged' : '');
      btn.title = it.user_flagged ? '取消标记' : '标记此格（后续查找 / 批量重标注）';
      showMessage(it.user_flagged ? `已标记 ${it.field_name}，可用「只看标记」筛选` : '已取消标记', 'info');
    } catch (err) {
      showMessage('标记失败：' + formatApiError(err), 'error');
    } finally {
      btn.disabled = false;
    }
  }

  function renderCurrent({ skipFocus = false } = {}) {
    const cur = state.items[state.index] || null;
    state.current = cur;
    if (!cur) {
      clearCurrentMeta();
      els.positionText.textContent = '0 / 0';
      const statusLabel = state.statusFilter === 'all' ? '记录'
        : (state.statusFilter === 'decided' ? '已核对记录'
          : (state.statusFilter === 'deferred' ? '暂存待定记录' : 'pending 记录'));
      els.cropEmpty.textContent = (state.statusFilter === 'pending' && state.summary && state.summary.golden_export_ready)
        ? '待核对部分已处理完，结果已自动交付（暂存待定不进入训练素材）'
        : `当前筛选下没有${statusLabel}`;
      state.currentInput = null;
      els.sourceImage.removeAttribute('src');
      delete els.sourceImage.dataset.path;
      state.imageLoaded = false;
      syncControls();
      return;
    }

    els.positionText.textContent = `${state.index + 1} / ${state.items.length}`;

    // 精简详情条（一行 + 可折叠原始信息）
    els.fieldName.textContent = cur.field_name || '';
    els.rowCol.textContent = `行 ${cur.grid_row} · 列 ${cur.grid_col}`;
    els.rowCol.classList.remove('hidden');
    els.reviewStatus.textContent = STATUS_LABEL[displayStatus(cur)] || '待核对';
    els.reviewStatus.classList.remove('hidden');
    els.confidence.textContent = (cur.confidence === null || cur.confidence === undefined)
      ? '' : `置信度 ${(Number(cur.confidence) * 100).toFixed(1)}%`;

    els.flagsBox.textContent = '';
    const flags = Array.isArray(cur.business_rule_flags) ? cur.business_rule_flags : [];
    for (const f of flags) {
      const badge = document.createElement('span');
      const rank = Math.min(FLAG_PRIORITY.indexOf(f.code) >= 0 ? FLAG_PRIORITY.indexOf(f.code) : 3, 3);
      badge.className = 'badge flag-' + rank;
      badge.textContent = f.code || 'FLAG';
      badge.title = f.message || '';
      els.flagsBox.appendChild(badge);
    }

    els.fieldRuleHint.textContent = cur.column_rule_error
      ? `${cur.column_rule_error}（${fieldRuleHint(cur)}）`
      : fieldRuleHint(cur);
    els.fieldRuleHint.classList.toggle('rule-error-text', Boolean(cur.column_rule_error));
    showEl(els.fieldRuleHint, true);
    syncOrderWideButton(cur);
    closeCandidatePopover();

    setMonoValue(els.rawOcr, textOrDash(cur.raw_ocr));
    setMonoValue(els.originalValue, textOrDash(cur.original_value));

    // candidates（含数字格 0.5 规则候选）
    const cands = Array.isArray(cur.suggested_candidates) ? cur.suggested_candidates : [];
    const ruleVal = numberRuleSuggestion(cur.raw_ocr, cur.field_type);
    els.candidatesBox.textContent = '';
    if (!cands.length && !ruleVal) {
      const div = document.createElement('div');
      div.className = 'no-candidate';
      div.textContent = '无候选值';
      els.candidatesBox.appendChild(div);
    } else {
      if (ruleVal) {
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'candidate rule-suggest';
        btn.title = `数字格规则：${cur.raw_ocr} → ${ruleVal}；不进字典，可改`;
        const src = document.createElement('span');
        src.className = 'candidate-source';
        src.textContent = '数字规则';
        const val = document.createElement('span');
        val.className = 'candidate-value';
        val.textContent = ruleVal;
        btn.appendChild(src);
        btn.appendChild(val);
        btn.addEventListener('click', () => {
          fillRowValue(cur.record_id, ruleVal);
        });
        els.candidatesBox.appendChild(btn);
      }
      for (const c of cands) {
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'candidate' + (String(c.source || '').startsWith('memory:') ? ' memory-suggest' : '');
        const cMismatch = cur.field_type === 'text' && isNumericLike(c.value);
        if (cMismatch) {
          btn.style.opacity = '0.55';
          btn.title = '候选类型与文本格不符（可能是 VLM 误读），点击仍可填入';
        } else {
          btn.title = c.reason || '';
        }
        const src = document.createElement('span');
        src.className = 'candidate-source';
        src.textContent = c.source || 'candidate';
        const val = document.createElement('span');
        val.className = 'candidate-value';
        val.textContent = c.value === '' ? '（空）' : String(c.value ?? '');
        btn.appendChild(src);
        btn.appendChild(val);
        btn.addEventListener('click', () => {
          fillRowValue(cur.record_id, c.value);
        });
        els.candidatesBox.appendChild(btn);
      }
    }

    // warnings (bbox / crop)
    const warnings = [];
    if (cur.bbox_source && cur.bbox_source !== 'recorded') {
      warnings.push(`当前格缺少提取期真实坐标（${cur.bbox_source}）：禁止网格推算兜底，不显示裁图，请重新 OCR 或回补 bbox。`);
    }
    if (cur.bbox_error) warnings.push(`当前格 bbox 不可用（${cur.bbox_error}）；不会保存裁图素材。`);
    if (!cur.bbox) warnings.push('当前格未定位到 bbox：请参考源图人工判断。');
    if (warnings.length) {
      els.warningsBox.textContent = warnings.join('\n');
      showEl(els.warningsBox, true);
    } else {
      showEl(els.warningsBox, false);
      els.warningsBox.textContent = '';
    }

    // 边界字典相似映射建议（pending 文本格）
    fetchDictSuggestions(cur);
    // 外框线误识（数字格 1/L/-）内缩重检，二次确认
    state.recheck = null;
    if (needsRecheck(cur)) maybeRecheck(cur);

    loadImageForCurrent();
    syncControls();
    // 必须排除 .map-input（映射值框）：否则 Enter 会落进映射框而不是复核框，造成「要按两次 Enter」
    const rowInput = els.listRows.querySelector(`input.row-input:not(.map-input)[data-record-id="${(window.CSS && CSS.escape) ? CSS.escape(cur.record_id) : cur.record_id}"]`);
    state.currentInput = rowInput || null;
    // 刚选中、还没填值时不要立刻报「复核框不能为空」；有值才按列级语法校验
    const curVal = state.currentInput ? state.currentInput.value : '';
    if (curVal) renderFieldError(cur, curVal);
    else if (els.fieldValueError) { els.fieldValueError.textContent = ''; showEl(els.fieldValueError, false); }
    if (!skipFocus && !state.busy && rowInput) {
      rowInput.focus({ preventScroll: true });
      const len = rowInput.value.length;
      try {
        rowInput.setSelectionRange(len, len);
      } catch (_) { /* ignore */ }
    }
  }

  // ------------------------------------------------------------------
  // 裁图：源图仅作为隐藏 <img> 供 canvas 裁剪用（不再显示大图）
  // ------------------------------------------------------------------
  // 重拆此格：原 bbox 拆歪/裁图不可用时，按表格线重新定位本格并写回 bbox
  async function recropCurrent() {
    const cur = state.current;
    if (!cur || state.busy) return;
    setBusy(true);
    try {
      const payload = await api('/api/record/recrop', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ record_id: cur.record_id }),
      });
      const d = payload.data || {};
      if (Array.isArray(d.bbox) && d.bbox.length === 4) {
        cur.bbox = d.bbox;
        cur.bbox_error = null;
        cur.bbox_source = 'recorded';
        const twin = (state.allItems || []).find((x) => x.record_id === cur.record_id);
        if (twin) { twin.bbox = d.bbox; twin.bbox_error = null; twin.bbox_source = 'recorded'; }
      }
      updateCrop();
      showMessage(d.changed
        ? `已重拆此格：bbox ${JSON.stringify(d.old_bbox || null)} → ${JSON.stringify(d.bbox)}`
        : '已重拆此格：表格线定位与当前 bbox 一致（可能这格本来就是对的）', 'ok');
    } catch (err) {
      showMessage('重拆此格失败：' + formatApiError(err), 'warn');
    } finally {
      setBusy(false);
      if (state.currentInput) state.currentInput.focus({ preventScroll: true });
    }
  }
  if (els.recropBtn) els.recropBtn.addEventListener('click', recropCurrent);

  // 清理表头/废格：按行级约束取消表头行/废行，避免逐格重拆无效
  async function pruneInvalidRows() {
    if (!state.batchId || state.busy) return;
    if (!window.confirm('按拆格约束清理本批次的表头行/废行？对应待核对格将标为已取消（留审计，可撤销）。')) return;
    setBusy(true);
    try {
      const payload = await api(`/api/batch/${encodeURIComponent(state.batchId)}/prune-rows`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: '{}',
      });
      const d = payload.data || {};
      showMessage(d.cancelled
        ? `已清理 ${d.cancelled} 个表头/废格，剩余待核对 ${d.remaining_pending}`
        : '没有需要清理的表头/废格', 'ok');
      await refreshBatch({ resetIndex: true });
      await loadBatches();
    } catch (err) {
      showMessage('清理表头/废格失败：' + formatApiError(err), 'warn');
    } finally {
      setBusy(false);
    }
  }
  const pruneBtn = document.getElementById('pruneRowsBtn');
  if (pruneBtn) pruneBtn.addEventListener('click', pruneInvalidRows);

  // 单格裁图手动微调：点一下走一步，按住连续慢移；步长可编辑并持久化
  const NUDGE_STEP_KEY = 'ocrhc_nudge_step';
  const nudgeStepEl = document.getElementById('nudgeStep');
  function getNudgeStep() {
    const raw = nudgeStepEl ? Number(nudgeStepEl.value) : NaN;
    let saved = 6;
    try { saved = Number(localStorage.getItem(NUDGE_STEP_KEY)) || 6; } catch (_) { /* ignore */ }
    let n = Number.isFinite(raw) && raw > 0 ? Math.round(raw) : saved;
    return Math.max(1, Math.min(60, n));
  }
  function saveNudgeStep() {
    const n = getNudgeStep();
    try { localStorage.setItem(NUDGE_STEP_KEY, String(n)); } catch (_) { /* ignore */ }
    if (nudgeStepEl) nudgeStepEl.value = String(n);
  }
  if (nudgeStepEl) {
    try {
      const saved = Number(localStorage.getItem(NUDGE_STEP_KEY));
      if (saved > 0) nudgeStepEl.value = String(Math.max(1, Math.min(60, Math.round(saved))));
    } catch (_) { /* ignore */ }
    nudgeStepEl.addEventListener('change', saveNudgeStep);
    nudgeStepEl.addEventListener('blur', saveNudgeStep);
  }
  let nudgeInFlight = false;
  async function nudgeBbox(dx, dy, dw = 0, dh = 0, quiet = false) {
    const cur = state.current;
    if (!cur || nudgeInFlight) return;
    nudgeInFlight = true;
    try {
      const payload = await api('/api/record/bbox', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ record_id: cur.record_id, dx, dy, dw, dh }),
      });
      const d = payload.data || {};
      if (Array.isArray(d.bbox) && d.bbox.length === 4) {
        cur.bbox = d.bbox;
        cur.bbox_error = null;
        cur.bbox_source = 'recorded';
        const twin = (state.allItems || []).find((x) => x.record_id === cur.record_id);
        if (twin) { twin.bbox = d.bbox; twin.bbox_error = null; twin.bbox_source = 'recorded'; }
      }
      updateCrop();
      if (!quiet) showMessage('已微调裁图：' + JSON.stringify(d.bbox), 'ok');
    } catch (err) {
      showMessage('微调裁图失败：' + formatApiError(err), 'warn');
    } finally {
      nudgeInFlight = false;
      if (!quiet && state.currentInput) state.currentInput.focus({ preventScroll: true });
    }
  }
  // 方向单位向量 × 步长；＋=放大（内缩 bbox），－=缩小（外扩 bbox）
  const NUDGE_UNITS = {
    nudgeUp: [0, -1, 0, 0], nudgeDown: [0, 1, 0, 0],
    nudgeLeft: [-1, 0, 0, 0], nudgeRight: [1, 0, 0, 0],
    nudgeZoomIn: [0, 0, -1, -0.7], nudgeZoomOut: [0, 0, 1, 0.7],
  };
  let holdDelay = null;
  let holdRepeat = null;
  function stopNudgeHold() {
    if (holdDelay) { clearTimeout(holdDelay); holdDelay = null; }
    if (holdRepeat) { clearInterval(holdRepeat); holdRepeat = null; }
  }
  function fireNudge(id, quiet) {
    const u = NUDGE_UNITS[id];
    if (!u) return;
    const s = getNudgeStep();
    nudgeBbox(Math.round(u[0] * s), Math.round(u[1] * s),
              Math.round(u[2] * s), Math.round(u[3] * s), quiet);
  }
  for (const id of Object.keys(NUDGE_UNITS)) {
    const b = document.getElementById(id);
    if (!b) continue;
    b.addEventListener('pointerdown', (ev) => {
      if (ev.button !== undefined && ev.button !== 0) return;
      ev.preventDefault();
      stopNudgeHold();
      fireNudge(id, true);
      holdDelay = setTimeout(() => {
        holdRepeat = setInterval(() => fireNudge(id, true), 220);
      }, 320);
    });
    for (const ev of ['pointerup', 'pointerleave', 'pointercancel']) {
      b.addEventListener(ev, stopNudgeHold);
    }
    b.addEventListener('keydown', (ev) => {
      if (ev.key === 'Enter' || ev.key === ' ') {
        ev.preventDefault();
        fireNudge(id, false);
      }
    });
  }
  window.addEventListener('blur', stopNudgeHold);

  // 订单编号扁长框：与服务端 _order_wide_bbox 同口径，落库 bbox 始终是真实标准格线
  const ORDER_WIDE_KEY = 'ocrhc_order_wide';
  function orderWideBox(bbox, widthLimit) {
    const [x0, y0, x1, y1] = bbox.map(Number);
    const pad = Math.min(320, Math.max(120, Math.round((x1 - x0) * 1.0)));
    const wx1 = Number.isFinite(widthLimit) && widthLimit > 0
      ? Math.min(widthLimit, x1 + pad) : x1 + pad;
    return [x0, y0, Math.max(x1, wx1), y1];
  }
  if (els.orderWideBtn) {
    els.orderWideBtn.addEventListener('click', () => {
      state.orderWideOn = !state.orderWideOn;
      try { localStorage.setItem(ORDER_WIDE_KEY, state.orderWideOn ? '1' : '0'); } catch (_) { /* ignore */ }
      syncOrderWideButton(state.current);
      updateCrop();
      if (state.currentInput) state.currentInput.focus({ preventScroll: true });
    });
  }

  function updateCrop() {
    drawCrop();
  }

  function drawCrop() {
    const cur = state.current;
    const canvas = els.cropCanvas;
    const empty = els.cropEmpty;
    const ctx = canvas.getContext('2d');
    if (!cur) {
      canvas.style.display = 'none';
      empty.style.display = 'block';
      return;
    }
    if (cur.bbox_source && cur.bbox_source !== 'recorded') {
      canvas.style.display = 'none';
      empty.style.display = 'block';
      empty.textContent = `无权威坐标（${cur.bbox_source}）：请重新 OCR，禁止网格推算兜底`;
      return;
    }
    if (!Array.isArray(cur.bbox) || cur.bbox.length !== 4) {
      canvas.style.display = 'none';
      empty.style.display = 'block';
      empty.textContent = cur.bbox_error ? `无法定位当前格：${cur.bbox_error}` : '无裁图';
      return;
    }
    const img = els.sourceImage;
    if (!state.imageLoaded || !img.naturalWidth || img.dataset.path !== cur.image_path) {
      canvas.style.display = 'none';
      empty.style.display = 'block';
      empty.textContent = '图片加载中…';
      return;
    }
    const [x0, y0, x1, y1] = cur.bbox.map(Number);
    const wideOn = cur.field_name === '订单编号' && state.orderWideOn;
    const [dx0, dy0, dx1, dy1] = wideOn
      ? orderWideBox([x0, y0, x1, y1], img.naturalWidth)
      : [x0, y0, x1, y1];
    const dw = Math.max(1, dx1 - dx0);
    const dh = Math.max(1, dy1 - dy0);
    const w = Math.max(1, Math.round(dw * 2));
    const h = Math.max(1, Math.round(dh * 2));
    if (canvas.width !== w) canvas.width = w;
    if (canvas.height !== h) canvas.height = h;
    ctx.imageSmoothingEnabled = true;
    ctx.imageSmoothingQuality = 'high';
    ctx.clearRect(0, 0, w, h);
    try {
      ctx.drawImage(img, dx0, dy0, dw, dh, 0, 0, w, h);
      const sx = w / dw;
      const sy = h / dh;
      if (wideOn) {
        // 实线标标准格、虚线标向右扩展区，避免把右侧镜片种类误认为订单编号本体
        const bx = (x1 - dx0) * sx;
        ctx.save();
        ctx.strokeStyle = '#22d3ee';
        ctx.lineWidth = 2;
        ctx.strokeRect(1, 1, Math.max(1, (x1 - x0) * sx - 2), h - 2);
        ctx.strokeStyle = '#f59e0b';
        ctx.setLineDash([6, 4]);
        ctx.strokeRect(bx, 1, Math.max(1, w - bx - 2), h - 2);
        ctx.restore();
      }
      // 内缩重检时画虚线标出缩小后的中间区域
      if (state.recheck && state.recheck.record_id === cur.record_id
          && Array.isArray(state.recheck.inner_bbox) && state.recheck.inner_bbox.length === 4) {
        const ib = state.recheck.inner_bbox;
        ctx.save();
        ctx.strokeStyle = '#14b8a6';
        ctx.lineWidth = 2;
        ctx.setLineDash([6, 4]);
        ctx.strokeRect((ib[0] - x0) * sx, (ib[1] - y0) * sy,
                       (ib[2] - ib[0]) * sx, (ib[3] - ib[1]) * sy);
        ctx.restore();
      }
      canvas.style.display = 'block';
      empty.style.display = 'none';
    } catch (err) {
      canvas.style.display = 'none';
      empty.style.display = 'block';
      empty.textContent = '裁图失败：' + err.message;
    }
  }

  function loadImageForCurrent() {
    const cur = state.current;
    const img = els.sourceImage;
    if (!cur) {
      state.imageLoaded = false;
      img.removeAttribute('src');
      delete img.dataset.path;
      return;
    }
    if (img.dataset.path === cur.image_path && img.getAttribute('src')) {
      // 同一张图：换格只需重裁
      updateCrop();
      return;
    }
    state.imageLoaded = false;
    img.dataset.path = cur.image_path;
    img.src = cur.image_url;
    updateCrop();
  }

  els.sourceImage.addEventListener('load', () => {
    const cur = state.current;
    if (!cur || els.sourceImage.dataset.path !== cur.image_path) return;
    state.imageLoaded = true;
    updateCrop();
  });

  els.sourceImage.addEventListener('error', () => {
    state.imageLoaded = false;
    els.cropCanvas.style.display = 'none';
    els.cropEmpty.style.display = 'block';
    els.cropEmpty.textContent = '源图加载失败';
  });

  // ------------------------------------------------------------------
  // decisions
  // ------------------------------------------------------------------
  function setBusy(busy) {
    state.busy = busy;
    syncControls();
  }

  function nextItem() {
    if (state.busy || !state.items.length) return;
    selectItem((state.index + 1) % state.items.length);
  }

  function prevItem() {
    if (state.busy || !state.items.length) return;
    selectItem((state.index - 1 + state.items.length) % state.items.length);
  }

  function currentInputValue() {
    return state.currentInput ? String(state.currentInput.value) : '';
  }

  async function doDecide(action, explicitValue) {
    if (state.busy) return;
    const cur = state.current;
    if (!cur) return;
    const decided = Boolean(cur.review_status && cur.review_status !== 'pending');
    // store 状态机：只有 pending 可以暂存/退回；已核对记录请直接改值 Enter 改判
    if ((action === 'skip' || action === 'release') && decided) {
      showMessage(`该记录已核对（${STATUS_LABEL[cur.review_status] || cur.review_status}）：直接在复核框改值后 Enter 即可改判`, 'warn');
      if (state.currentInput) state.currentInput.focus();
      return;
    }
    const body = { record_id: cur.record_id, action, strict_validation: true };
    const inputVal = explicitValue !== undefined ? String(explicitValue) : currentInputValue();
    const checkVal = action === 'submit' ? inputVal
      : (action === 'confirm' ? (cur.final_value !== null && cur.final_value !== undefined ? String(cur.final_value) : cur.raw_ocr) : null);
    if (checkVal !== null) {
      const fieldErr = validateFieldInput(cur, checkVal);
      if (fieldErr) {
        // 报错要落在正在编辑的那一行下面，并给一条能直接执行出路
        renderFieldError(cur, checkVal);
        showMessage(fieldErr, 'warn');
        setRowMessage(cur.record_id, fieldErr, dictFixAction(cur, checkVal));
        scrollRowIntoView(cur.record_id);
        if (state.currentInput) state.currentInput.focus();
        return;
      }
    }
    // decided records: 改判=追加新版本（supersede），不回退删除
    if (decided) {
      body.supersede = true;
    }
    if (action === 'submit') {
      const val = inputVal;
      if (!val || !val.trim()) {
        showMessage('提交修正需要非空值', 'warn');
        if (state.currentInput) state.currentInput.focus();
        return;
      }
      body.value = val;
      body.source = 'manual';
    }
    setBusy(true);
    showReviewError('');
    showMessage('处理中…', 'loading');
    try {
      const payload = await api('/api/decide', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      });
      const data = payload.data || {};
      state.lastDecision = cur.record_id;
      state.pendingEdits.delete(cur.record_id); // 本格已落库，草稿清除
      if (data.summary) state.summary = data.summary;
      state.lastDelivery = data.delivery || null;
      clearRowMessage(cur.record_id);
      closeCandidatePopover();

      const labels = { confirm: '已确认', submit: '已提交修正', 'keep-original': '已保留原值', skip: '已暂存', release: '已退回待核对' };
      let msg = `${labels[action] || action}：${cur.field_name} (${cur.record_id})`;

      if (action === 'skip' || action === 'release') {
        const isSkip = action === 'skip';
        cur.deferred = isSkip;
        // 待核对工作区 / 暂存区视图里，这一格已经不属于当前视图 → 移出当前列表
        const dropFromView = (state.statusFilter === 'pending' && isSkip)
          || (state.statusFilter === 'deferred' && !isSkip);
        const removed = dropFromView ? removeItemFromList(cur.record_id) : false;
        if (isSkip) {
          msg = `已暂存：${cur.field_name} (${cur.record_id}) —— 已移出待核对列表，状态「暂存待定」，稍后在「暂存待定」视图里继续`;
          if (state.summary) {
            state.summary.deferred = Number(state.summary.deferred || 0) + 1;
            state.summary.pending_work = Math.max(0, Number(state.summary.pending_work ?? state.summary.pending ?? 0) - 1);
          }
        } else {
          msg = `已退回待核对：${cur.field_name} (${cur.record_id}) —— 已移出暂存区，回到待核对工作区`;
          if (state.summary) {
            state.summary.deferred = Math.max(0, Number(state.summary.deferred || 0) - 1);
            state.summary.pending_work = Number(state.summary.pending_work ?? state.summary.pending ?? 0) + 1;
          }
        }
        renderSummary();
        if (removed) {
          renderList();
          selectItem(Math.min(state.index, Math.max(0, state.items.length - 1)), { force: true });
        } else {
          const nextIdx = state.items.length ? (state.index + 1) % state.items.length : state.index;
          selectItem(nextIdx, { force: true });
        }
        showMessage(msg, 'ok');
      } else {
        // 稳定列表：决策后不删除条目，仅原地更新状态——←/→ 始终能回到刚决策的格改判
        const idx = state.items.findIndex((it) => it.record_id === cur.record_id);
        const dec = data.decision || {};
        if (idx >= 0) {
          const it = state.items[idx];
          it.review_status = dec.review_status || it.review_status;
          it.final_value = dec.final_value !== undefined ? dec.final_value : it.final_value;
          it.human_corrected_value = dec.human_corrected_value !== undefined ? dec.human_corrected_value : it.human_corrected_value;
          it.decision_seq = dec.decision_seq !== undefined ? dec.decision_seq : it.decision_seq;
          it.correction_type = dec.correction_type !== undefined ? dec.correction_type : it.correction_type;
          it.reviewer = dec.reviewer !== undefined ? dec.reviewer : it.reviewer;
          it.deferred = false;
          // 重命名归档结果（服务端同步交付后返回）→ 行内立刻显示「已归档」标识
          if (data.delivery && Object.prototype.hasOwnProperty.call(data.delivery, 'labeled_crop')) {
            it.labeled = Boolean(data.delivery.labeled_crop);
            it.labeled_path = data.delivery.labeled_crop || '';
          }
          updateListRow(idx);
        }
        // 队列语义：在「待核对 / 暂存待定」视图里，确认过的格已不属于该视图 → 移出列表，
        // 下一格自动顶上来；要看改判结果请切「已核对 / 全部」。
        // 在「已核对 / 全部」视图里保留该行，原地更新状态，← 可随时改判。
        if (state.statusFilter === 'pending' || state.statusFilter === 'deferred') {
          removeItemFromList(cur.record_id);
          renderSummary();
          renderList();
          if (state.items.length) selectItem(Math.min(idx >= 0 ? idx : state.index, state.items.length - 1), { force: true });
          else renderCurrent();
        } else {
          const nextIdx = state.items.length ? ((idx >= 0 ? idx : state.index) + 1) % state.items.length : state.index;
          renderSummary();
          selectItem(nextIdx, { force: true });
        }
        const corpus = data.corpus;
        if (corpus && corpus.recorded) {
          msg += ` · 素材已存 ${corpus.crop_path}`;
        } else if (corpus && corpus.warnings && corpus.warnings.length) {
          msg += ` · 素材跳过：${corpus.warnings.map((w) => w.code || w.message).join(', ')}`;
        }
        if (payload.meta && payload.meta.idempotent) {
          msg += ' · 值一致未改动（统一以最新确认为准）';
        }
        const dlv = data.delivery;
        if (dlv && dlv.labeled_crops !== undefined) {
          msg += ` · 自动交付：${dlv.labeled_crops} 张裁图按复核值归档`;
        } else if (dlv && dlv.ok === false) {
          msg += ` · 自动交付告警：${dlv.error}`;
        }
        if (state.summary && state.summary.golden_export_ready) {
          msg += '\n本批次已处理完成，CSV / 裁图 / 训练字典已实时同步';
        }
        const hasWarn = (data.warnings && data.warnings.length) || (payload.meta && payload.meta.warnings && payload.meta.warnings.length);
        showMessage(msg, hasWarn ? 'warn' : 'ok');
      }
    } catch (err) {
      showMessage('决策失败：' + formatApiError(err), 'error');
    } finally {
      setBusy(false);
      // 决策前 busy=true 使 renderCurrent 跳过聚焦；这里补回焦点到前进后的新行
      if (state.view === 'review' && state.current && state.currentInput) {
        state.currentInput.focus({ preventScroll: true });
        const len = state.currentInput.value.length;
        try { state.currentInput.setSelectionRange(len, len); } catch (_) { /* ignore */ }
      }
    }
  }

  // 从当前列表里移除一条（暂存/退回时用：它已经不属于当前视图）
  function removeItemFromList(recordId) {
    const idx = state.items.findIndex((it) => it.record_id === recordId);
    if (idx < 0) return false;
    state.items.splice(idx, 1);
    if (Array.isArray(state.allItems)) {
      const ai = state.allItems.findIndex((it) => it.record_id === recordId);
      if (ai >= 0) state.allItems.splice(ai, 1);
    }
    if (state.index > idx) state.index -= 1;
    else if (state.index === idx) state.index = Math.min(idx, Math.max(0, state.items.length - 1));
    return true;
  }

  async function undoLast() {
    if (state.busy) return;
    if (!state.lastDecision) {
      showMessage('没有可撤销的最近决策（仅记录本次页面会话内的最近一条）', 'warn');
      return;
    }
    const recordId = state.lastDecision;
    setBusy(true);
    showReviewError('');
    try {
      const payload = await api('/api/undo', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ record_id: recordId }),
      });
      const data = payload.data || {};
      if (!data.undone) {
        showMessage(data.message || 'store 不支持撤销该决策', 'warn');
      } else {
        state.lastDecision = null;
        if (data.summary) state.summary = data.summary;
        await refreshBatch({ resetIndex: false, focusRecordId: recordId });
        showMessage('已撤销最近一条决策（supersede 恢复上一版本）', 'ok');
      }
    } catch (err) {
      showMessage('撤销失败：' + formatApiError(err), 'error');
    } finally {
      setBusy(false);
      if (state.current && state.view === 'review' && state.currentInput) {
        state.currentInput.focus({ preventScroll: true });
      }
    }
  }

  // 统一确认：复核框值与当前 final_value 一致 → confirm；有改动 → submit（已决策记录自动 supersede 改判）
  // 约定：null（不区分大小写）自动转为 NA；NA 用来标记"原表此格为空"
  function decideCurrent() {
    if (state.busy) return;
    // 多选状态：确认键直接批量确认勾选行，不再需要单独的「批量确认」按钮
    if (state.selected.size) { batchDecide('confirm'); return; }
    const cur = state.current;
    if (!cur) return;
    let newVal = currentInputValue().trim();
    if (newVal.toLowerCase() === 'null') newVal = 'NA';
    const curVal = String(cur.final_value === undefined || cur.final_value === null ? '' : cur.final_value).trim();
    if (!newVal) {
      // 复核框留空 = 采用 OCR 默认值（占位提示里的那个值），Enter 直接确认
      const def = curVal || String(cur.raw_ocr === undefined || cur.raw_ocr === null ? '' : cur.raw_ocr).trim();
      if (!def) {
        showMessage('值不能为空；不确定点「暂存」，原表此格为空请输入 NA', 'warn');
        if (state.currentInput) state.currentInput.focus();
        return;
      }
      newVal = def;
    }
    if (newVal === curVal) {
      doDecide('confirm');
    } else {
      doDecide('submit');
    }
  }

  function toggleRowSelection(idx) {
    const it = state.items[idx];
    if (!it) return;
    if (state.selected.has(it.record_id)) state.selected.delete(it.record_id);
    else state.selected.add(it.record_id);
    const tr = els.listRows.children[idx];
    const cb = tr && tr.querySelector('.row-check');
    if (cb) cb.checked = state.selected.has(it.record_id);
    if (tr) tr.classList.toggle('checked', state.selected.has(it.record_id));
    syncSelectionUI();
  }

  // 多选统一批处理器：确认 / 舍弃 / 暂存 / 一键 NA 均作用于 state.selected
  async function batchDecide(kind) {
    if (state.busy) return;
    const ids = Array.from(state.selected);
    const LABELS = {
      confirm: '批量确认', reject: '批量舍弃', na: '批量标记 NA',
      skip: '批量暂存', release: '批量退回待核对',
    };
    const label = LABELS[kind] || '批量操作';
    if (!ids.length) { showMessage(`请先勾选要${label}的行`, 'warn'); return; }
    setBusy(true);
    const total = ids.length;
    let done = 0, ok = 0, failed = 0;
    const errs = [];
    setBatchProgress(0, total, `${label}中…`);
    try {
      for (const rid of ids) {
        done += 1;
        const idx = state.items.findIndex((x) => x.record_id === rid);
        if (idx < 0) continue;
        const it = state.items[idx];
        let body = null;
        if (kind === 'confirm') {
          const tr = els.listRows.children[idx];
          const inp = tr && tr.querySelector('input.row-input:not(.map-input)');
          // 复核框留空 = 采用 OCR 默认值（与占位提示一致）→ 直接确认识别结果；
          // 行可能被重渲染过，草稿里存着未提交的填写 → 兜底取回
          let val = inp ? String(inp.value).trim() : '';
          if (!val && state.pendingEdits.has(rid)) val = String(state.pendingEdits.get(rid) || '').trim();
          if (!val) {
            val = String(it.final_value === undefined || it.final_value === null ? (it.raw_ocr === undefined || it.raw_ocr === null ? '' : it.raw_ocr) : it.final_value).trim();
          }
          if (val.toLowerCase() === 'null') val = 'NA';
          const err = validateFieldInput(it, val);
          if (err) { failed += 1; errs.push(`${it.field_name}(${it.grid_row}): ${err}`); setBatchProgress(done, total, `${label}中…`); continue; }
          const curVal = String(it.final_value === undefined || it.final_value === null ? '' : it.final_value).trim();
          body = { record_id: rid, action: val === curVal ? 'confirm' : 'submit', strict_validation: true };
          if (val !== curVal) body.value = val;
        } else if (kind === 'reject' || kind === 'skip' || kind === 'release') {
          body = { record_id: rid, action: kind, strict_validation: true };
        } else if (kind === 'na') {
          // 勾选行一键 NA：直接标为 NA（NA 等价空值，不进训练；留审计可撤销）
          body = { record_id: rid, action: 'submit', value: 'NA',
                   reason: '一键 NA（勾选行）', strict_validation: true };
        }
        if (!body) continue;
        if (it.review_status && it.review_status !== 'pending') body.supersede = true;
        // 批量操作先跳过逐条交付同步（慢），全部完成后统一做一次重命名归档 + 训练字典同步
        body.defer_delivery = true;
        try {
          const payload = await api('/api/decide', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(body),
          });
          const dec = (payload.data && payload.data.decision) || {};
          it.review_status = dec.review_status || it.review_status;
          if (dec.final_value !== undefined) it.final_value = dec.final_value;
          if (dec.human_corrected_value !== undefined) it.human_corrected_value = dec.human_corrected_value;
          if (dec.decision_seq !== undefined) it.decision_seq = dec.decision_seq;
          if (dec.correction_type !== undefined) it.correction_type = dec.correction_type;
          if (dec.reviewer !== undefined) it.reviewer = dec.reviewer;
          it.deferred = dec.deferred !== undefined ? Boolean(dec.deferred) : false;
          updateListRow(idx);
          state.lastDecision = rid;
          state.pendingEdits.delete(rid); // 本格已落库，草稿清除
          ok += 1;
        } catch (e) {
          failed += 1;
          errs.push(`${it.field_name}(${it.grid_row}): ${formatApiError(e)}`);
        }
        setBatchProgress(done, total, `${label}中…`);
      }
      // 统一重命名归档：一次 sync_batch + sync_training（逐条做会慢很多）
      if (ok > 0) {
        setBatchProgress(total, total, '正在重命名归档…');
        try {
          const syncPayload = await api('/api/training/sync', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ batch_id: state.batchId }),
          });
          const sd = syncPayload.data || {};
          if (sd.batch) state.lastDelivery = sd.batch;
        } catch (_) { /* 统一交付失败不阻断：下次同步会补上 */ }
      }
      // 与服务器对齐：批量确认结束后重新取 summary 和已决策行，列表显示的就是库里落定的值
      try {
        const [sumPayload, recPayload] = await Promise.all([
          api(`/api/batch/${encodeURIComponent(state.batchId)}/summary`),
          api(`/api/batch/${encodeURIComponent(state.batchId)}/records?status=all&order=table&hide_stats=1`),
        ]);
        if (sumPayload.data) state.summary = sumPayload.data;
        const fresh = (recPayload.data && recPayload.data.items) || [];
        const byId = new Map(fresh.map((x) => [x.record_id, x]));
        state.items.forEach((it, i) => {
          const f = byId.get(it.record_id);
          if (!f || f.review_status === 'pending') return;
          it.review_status = f.review_status;
          it.final_value = f.final_value;
          it.human_corrected_value = f.human_corrected_value;
          it.decision_seq = f.decision_seq;
          it.correction_type = f.correction_type;
          it.reviewer = f.reviewer;
          it.column_rule_error = f.column_rule_error || null;
          it.deferred = Boolean(f.deferred);
          it.labeled = Boolean(f.labeled);
          it.labeled_path = f.labeled_path || '';
          updateListRow(i);
        });
      } catch (_) { /* 对齐失败不阻断 */ }
      // 待核对 / 暂存待定 视图是队列：已决策或已移出本视图的行，从列表移除（与单格操作一致）
      if (state.statusFilter === 'pending' || state.statusFilter === 'deferred') {
        const keep = state.items.filter((it) => state.statusFilter === 'pending'
          ? (it.review_status === 'pending' && !it.deferred)
          : (it.review_status === 'pending' && it.deferred));
        if (keep.length !== state.items.length) {
          state.items = keep;
          if (Array.isArray(state.allItems)) state.allItems = state.allItems.filter((it) => it.review_status === 'pending');
          state.index = Math.min(state.index, Math.max(0, state.items.length - 1));
          state.selected.clear();
          renderList();
          if (state.items.length) selectItem(state.index, { force: true });
          else renderCurrent();
        }
      }
      state.selected.clear();
      syncSelectionUI();
      renderSummary();
      if (state.current) renderCurrent({ skipFocus: true });
      showMessage(`${label}完成：成功 ${ok} 条${failed ? `，失败 ${failed} 条（${errs.slice(0, 3).join('；')}）` : ''}`, failed ? 'warn' : 'ok');
    } finally {
      setBatchProgress(null);
      setBusy(false);
      if (state.current && state.currentInput) state.currentInput.focus({ preventScroll: true });
    }
  }

  // 一键 NA：
  // - 有勾选 → batchDecide('na') 直接把勾选行标为 NA（空值不进训练，留审计可撤销）
  // - 无勾选 → 整批扫 OCR 与 VLM 均判空的格自动 tag NA
  if (els.oneClickNaBtn) els.oneClickNaBtn.addEventListener('click', async () => {
    if (state.busy || !state.batchId) return;
    if (state.selected.size) { batchDecide('na'); return; }
    setBusy(true);
    try {
      const payload = await api(`/api/batch/${encodeURIComponent(state.batchId)}/auto-na`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({}),
      });
      const d = payload.data || {};
      showMessage(`一键 NA：已标记 ${d.tagged || 0} 格为空值 NA（不进训练，可撤销）`, d.tagged ? 'ok' : 'info');
      await refreshBatch();
      await loadBatches();
    } catch (err) {
      showMessage('一键 NA 失败：' + formatApiError(err), 'warn');
    } finally {
      setBusy(false);
    }
  });
  if (els.batchClearSelBtn) els.batchClearSelBtn.addEventListener('click', () => {
    state.selected.clear();
    for (const tr of els.listRows.children) {
      const cb = tr.querySelector('.row-check');
      if (cb) cb.checked = false;
      tr.classList.remove('checked');
    }
    syncSelectionUI();
  });
  if (els.selectAllBox) els.selectAllBox.addEventListener('change', () => {
    const on = els.selectAllBox.checked;
    state.selected.clear();
    for (const tr of els.listRows.children) {
      const cb = tr.querySelector('.row-check');
      const idx = Number(tr.dataset.idx);
      const it = state.items[idx];
      if (on && it) state.selected.add(it.record_id);
      if (cb) cb.checked = on;
      tr.classList.toggle('checked', on);
    }
    syncSelectionUI();
  });

  els.confirmBtn.addEventListener('click', () => decideCurrent());
  if (els.discardBtn) els.discardBtn.addEventListener('click', () => {
    if (state.selected.size) batchDecide('reject');
    else doDecide('reject');
  });
  els.skipBtn.addEventListener('click', () => {
    const isDeferred = Boolean(state.current && state.current.deferred);
    const action = isDeferred ? 'release' : 'skip';
    if (state.selected.size) batchDecide(action);
    else doDecide(action);
  });
  async function rowOp(path, body, label, okText) {
    if (state.busy || !state.current) return;
    setBusy(true);
    try {
      const d = (await api(path, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ record_id: state.current.record_id, ...body }),
      })).data || {};
      showMessage(okText(d), 'ok');
      await refreshBatch({ resetIndex: true });
      await loadBatches();
    } catch (err) {
      showMessage(`${label}失败：${formatApiError(err)}`, 'warn');
    } finally {
      setBusy(false);
    }
  }
  const rejectRowBtn = document.getElementById('rejectRowBtn');
  if (rejectRowBtn) rejectRowBtn.addEventListener('click', () =>
    rowOp('/api/record/reject-row', { reason: '拆表废行，人工舍弃' }, '舍弃本行',
      (d) => `已舍弃本行 ${d.rejected || 0} 格（留审计，可撤销）`));
  const vlmOpinionBtn = document.getElementById('vlmOpinionBtn');
  if (vlmOpinionBtn) vlmOpinionBtn.addEventListener('click', async () => {
    if (state.busy || !state.current) return;
    setBusy(true);
    try {
      setWait('VLM 判读中…', null, true);
      const d = (await api('/api/record/vlm-opinion', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ record_id: state.current.record_id }),
      })).data || {};
      showMessage(`VLM 候选：${d.value === '' ? '（空）' : d.value}`, 'ok');
      await refreshBatch({ resetIndex: false });
    } catch (err) {
      showMessage('VLM 判读失败：' + formatApiError(err), 'warn');
    } finally {
      setWait('');
      setBusy(false);
    }
  });
  if (els.workflowHelpBtn && els.workflowHelp) {
    els.workflowHelpBtn.addEventListener('click', () => {
      const open = els.workflowHelp.classList.contains('hidden');
      showEl(els.workflowHelp, open);
      els.workflowHelpBtn.setAttribute('aria-expanded', String(open));
    });
  }
  els.prevBtn.addEventListener('click', () => { if (!state.busy) prevItem(); });
  els.nextBtn.addEventListener('click', () => { if (!state.busy) nextItem(); });

  const showOutsideToggle = document.getElementById('showOutsideToggle');
  if (showOutsideToggle) {
    showOutsideToggle.checked = !!state.showOutsideTable;
    showOutsideToggle.addEventListener('change', () => {
      state.showOutsideTable = !!showOutsideToggle.checked;
      const allItems = state.allItems || state.items || [];
      state.items = state.showOutsideTable ? allItems : allItems.filter(it => !(it.business_rule_flags||[]).some(f => f && f.code === 'OUTSIDE_TABLE'));
      state.index = 0;
      renderList();
      selectItem(state.items.length ? 0 : -1);
      if (!state.items.length) renderCurrent();
    });
  }
  if (els.showStatsToggle) {
    els.showStatsToggle.addEventListener('change', async () => {
      if (state.busy) return;
      state.showStats = !!els.showStatsToggle.checked;
      await refreshBatch({ resetIndex: true });
    });
  }
  if (els.flaggedToggle) {
    els.flaggedToggle.addEventListener('change', async () => {
      if (state.busy) return;
      state.flaggedFilter = !!els.flaggedToggle.checked;
      showMessage('');
      await refreshBatch({ resetIndex: true });
    });
  }
  els.orderSelect.addEventListener('change', async () => {
    if (state.busy) return;
    state.order = els.orderSelect.value;
    showMessage('');
    await refreshBatch({ resetIndex: true });
  });
  if (els.statusSelect) {
    els.statusSelect.addEventListener('change', async () => {
      if (state.busy) return;
      state.statusFilter = els.statusSelect.value;
      showMessage('');
      await refreshBatch({ resetIndex: true });
    });
  }

  els.backBtn.addEventListener('click', async () => {
    if (state.busy) return;
    state.view = 'batches';
    state.batchId = null;
    state.current = null;
    state.items = [];
    state.summary = null;
    els.reviewView.classList.add('hidden');
    els.batchesView.classList.remove('hidden');
    showEl(els.batchHeader, false);
    syncNav('batches');
    showReviewError('');
    showMessage('');
    await loadBatches();
  });

  // ------------------------------------------------------------------
  // keyboard shortcuts (global while in review view)
  // Enter=决策（复核框内由 row-input 自身处理；框外作用于当前选中格）
  // 全键盘：Enter 确认；↑↓ 在复核框内也能换格；Shift+↑↓ 边选边走；Ctrl+Enter 批量确认
  // ------------------------------------------------------------------
  function inEditable(e) {
    const t = e.target;
    if (!t) return false;
    const tag = (t.tagName || '').toLowerCase();
    return tag === 'input' || tag === 'textarea' || t.isContentEditable;
  }
  document.addEventListener('keydown', (e) => {
    if (state.view !== 'review') return;
    if (e.isComposing || e.keyCode === 229) return;
    if (e.altKey) return;

    const editable = inEditable(e);
    const key = e.key;
    if (key === 'Enter') {
      if ((e.ctrlKey || e.metaKey) && state.selected.size) {
        e.preventDefault();
        batchDecide('confirm');
        return;
      }
      if (editable) return; // 行内复核框自己处理 Enter
      e.preventDefault();
      decideCurrent();
      return;
    }
    // ↑↓ 在复核框内也用于换格；Shift+↑↓ 同时勾选当前行再移动
    if (key === 'ArrowDown' || key === 'ArrowUp') {
      const inRowInput = editable && e.target.classList && e.target.classList.contains('row-input');
      if (editable && !inRowInput) return; // 搜索框/下拉框等不劫持
      e.preventDefault();
      if (e.shiftKey) toggleRowSelection(state.index);
      if (key === 'ArrowDown') nextItem();
      else prevItem();
      return;
    }
    if (editable) return; // 其余快捷键仅在输入框外生效
    if (key === 'Tab' || key === 'ArrowRight') {
      e.preventDefault();
      nextItem();
      return;
    }
    if (key === 'ArrowLeft') {
      e.preventDefault();
      prevItem();
      return;
    }
    // S 暂存 / F 标记（与底部快捷键提示一致）
    if (key === 's' || key === 'S') {
      e.preventDefault();
      els.skipBtn.click();
      return;
    }
    if (key === 'f' || key === 'F') {
      e.preventDefault();
      const cur = state.current;
      const flagBtn = state.index >= 0 ? els.listRows.querySelector(`tr[data-idx="${state.index}"] .flag-btn`) : null;
      if (cur && flagBtn) toggleFlag(cur, flagBtn);
      return;
    }
    if (key === 'x' || key === 'X') {
      e.preventDefault();
      if (els.discardBtn) els.discardBtn.click();
    }
  });

  // Esc：关闭当前打开的浮层（候选弹层 / 快捷键说明 / 实时加字典 / 设置菜单 / 更多菜单）
  document.addEventListener('keydown', (e) => {
    if (e.key !== 'Escape') return;
    closeCandidatePopover();
    if (els.workflowHelp) showEl(els.workflowHelp, false);
    if (els.workflowHelpBtn) els.workflowHelpBtn.setAttribute('aria-expanded', 'false');
    if (els.quickDictPanel) showEl(els.quickDictPanel, false);
    if (window.__setSettingsMenuOpen) window.__setSettingsMenuOpen(false);
    document.querySelectorAll('details[open]').forEach((d) => {
      if (d.classList.contains('more-menu') || d.classList.contains('more-actions')) d.open = false;
    });
  });

  // ------------------------------------------------------------------
  // dict candidates (词典页)
  // ------------------------------------------------------------------
  const dictEls = {
    view: document.getElementById('dictView'),
    cards: document.getElementById('dictCards'),
    tabs: Array.from(document.querySelectorAll('.dict-tab')),
    countPending: document.getElementById('dictCountPending'),
    countReady: document.getElementById('dictCountReady'),
    countDeleted: document.getElementById('dictCountDeleted'),
    field: document.getElementById('dictFieldFilter'),
    search: document.getElementById('dictSearchInput'),
    refresh: document.getElementById('dictRefreshBtn'),
    counts: document.getElementById('dictCounts'),
    error: document.getElementById('dictError'),
    msg: document.getElementById('dictMessage'),
    navBatches: document.getElementById('navBatchesBtn'),
    navDict: document.getElementById('navDictBtn'),
    addToggle: document.getElementById('dictAddToggleBtn'),
    addForm: document.getElementById('dictAddForm'),
    addField: document.getElementById('dictAddField'),
    addRaw: document.getElementById('dictAddRaw'),
    addTruth: document.getElementById('dictAddTruth'),
    addNote: document.getElementById('dictAddNote'),
    addSubmit: document.getElementById('dictAddSubmitBtn'),
    addMsg: document.getElementById('dictAddMsg'),
    diameterWrap: document.getElementById('dictDiameterWrap'),
    diameterFlag: document.getElementById('dictDiameterFlag'),
  };

  function showDictError(text) {
    if (!text) { dictEls.error.classList.add('hidden'); dictEls.error.textContent=''; return; }
    dictEls.error.textContent = text; dictEls.error.classList.remove('hidden');
  }
  function showDictMsg(text, kind) {
    if (!text) { dictEls.msg.className='alert hidden'; dictEls.msg.textContent=''; return; }
    dictEls.msg.className = 'alert ' + (kind||'info'); dictEls.msg.textContent = text;
  }

  function switchView(name) {
    if (window.__setSettingsMenuOpen) window.__setSettingsMenuOpen(false);
    state.view = name;
    if (!waitManual) setWait('');   // 切页时清掉可能残留的自动等待条
    els.batchesView.classList.toggle('hidden', name !== 'batches');
    if (els.trainView) els.trainView.classList.toggle('hidden', name !== 'train');
    if (els.ocrView) els.ocrView.classList.toggle('hidden', name !== 'ocr');
    els.reviewView.classList.toggle('hidden', name !== 'review');
    dictEls.view.classList.toggle('hidden', name !== 'dict');
    els.ontologyView.classList.toggle('hidden', name !== 'ontology');
    els.settingsView.classList.toggle('hidden', name !== 'settings');
    els.deliveryView.classList.toggle('hidden', name !== 'delivery');
    showEl(els.batchHeader, name === 'review');
    syncNav(name);
    if (name === 'dict') loadDictCandidates();
    if (name === 'batches') loadBatches();
    if (name === 'ontology') loadOntology();
    if (name === 'settings') loadSettings();
    if (name === 'delivery') loadDelivery();
    if (name === 'train') loadTrainView();
    if (name === 'ocr') loadOcrView();
  }

  function dictFieldOf(name) {
    const aliases = { '镀片种类': '镜片种类', '品名': '镜片种类', '订单号': '订单编号',
      'uv': 'UV', 'uv相关': 'UV', 'uv截止': 'UV', 'uv截止波长': 'UV' };
    const key = String(name || '').trim().toLowerCase();
    if (aliases[key]) return aliases[key];
    if (['镜片种类', '加工要求', '订单编号', 'UV'].includes(name)) return name;
    if (String(name || '').includes('特殊') || String(name || '').includes('空值等价')) return '特殊';
    return '其他';
  }

  async function loadDictCandidates() {
    showDictError('');
    dictEls.cards.innerHTML = '<div class="muted" style="padding:12px">加载中…</div>';
    const qs = new URLSearchParams();
    qs.set('bucket', state.dictBucket);
    if (dictEls.field.value) qs.set('field', dictEls.field.value);
    if (dictEls.search.value.trim()) qs.set('q', dictEls.search.value.trim());
    try {
      const payload = await api('/api/dict/candidates?' + qs.toString());
      const data = payload.data || {};
      const bc = data.bucket_counts || {};
      dictEls.countPending.textContent = bc.pending || 0;
      dictEls.countReady.textContent = bc.ready || 0;
      dictEls.countDeleted.textContent = bc.deleted || 0;
      for (const t of dictEls.tabs) {
        const active = t.dataset.bucket === state.dictBucket;
        t.classList.toggle('active', active);
        t.setAttribute('aria-selected', String(active));
      }
      const fc = data.field_counts || {};
      dictEls.counts.textContent = Object.keys(fc).length
        ? '当前分组：' + Object.entries(fc).map(([k, v]) => `${k} ${v}`).join(' · ')
        : '当前分组无映射';
      renderDictRows(data.items || []);
    } catch (err) {
      showDictError('加载词典候选失败：' + formatApiError(err));
      dictEls.cards.innerHTML = '';
    }
  }

  function buildBasis(ev) {
    if (!ev) return '';
    const action = ev.decision_action === 'adopt_candidate' ? '采纳VLM候选' : (ev.decision_action === 'manual_input' ? '人工修正' : (ev.decision_action || '人工核对'));
    let basis = `${ev.image_path||''} 第${ev.grid_row}行 record_id=${ev.record_id||''}，人工核对 ${ev.raw_ocr||''}→${ev.truth||''}（${action}）`;
    if (ev.candidate_ref) basis += ` 候选来源=${ev.candidate_ref}`;
    return basis;
  }

  const dictCheckState = {};
  const DICT_FIELD_ORDER = ['镜片种类', '加工要求', '订单编号', 'UV', '特殊', '其他'];
  const DICT_FIELD_DESC = {
    '镜片种类': '屈光度 + 材质 + 球面/非 + UV，按要素匹配；球=球面基片、球模=球面模块；含直径可标注',
    '加工要求': '固定闭集，字典没有的可实时新增',
    '订单编号': '按原单照填缩写/全称，cf、kc 不做全称映射；支持 * 模式',
    'UV': 'UV 闭集字典',
    '特殊': '空 / - / 斜线 / null / NA 统一等价空值',
    '其他': '历史或其他字段映射',
  };
  function arrowEl() {
    const s = document.createElement('span');
    s.className = 'dict-arrow';
    s.textContent = '→';
    return s;
  }
  function renderDictRows(items) {
    dictEls.cards.innerHTML = '';
    if (!items.length) {
      dictEls.cards.innerHTML = '<div class="dict-empty">当前筛选下没有映射。可切换上方分组、清空搜索，或点「添加映射」。</div>';
      return;
    }
    const STATUS_TXT = { approved: '已入库', pending: '待确认', rejected: '已删除', ambiguous: '多值歧义' };
    const groups = new Map();
    for (const it of items) {
      const f = dictFieldOf(it.field_name);
      if (!groups.has(f)) groups.set(f, []);
      groups.get(f).push(it);
    }
    const ordered = DICT_FIELD_ORDER.filter((k) => groups.has(k)).concat(
      Array.from(groups.keys()).filter((k) => !DICT_FIELD_ORDER.includes(k))
    );
    for (const field of ordered) {
      const list = groups.get(field);
      const sec = document.createElement('div');
      sec.className = 'dict-group';
      const head = document.createElement('div');
      head.className = 'dict-group-head';
      const title = document.createElement('strong');
      title.textContent = field;
      const desc = document.createElement('span');
      desc.className = 'muted small-note';
      desc.textContent = DICT_FIELD_DESC[field] || '';
      const cnt = document.createElement('span');
      cnt.className = 'dict-group-count';
      cnt.textContent = list.length + ' 条';
      head.append(title, desc, cnt);
      sec.appendChild(head);

      const grid = document.createElement('div');
      grid.className = 'dict-grid';
      for (const it of list) {
        const ev = it.evidence || {};
        const card = document.createElement('div');
        card.className = 'dict-card dict-card-' + (it.status || 'pending');

        const top = document.createElement('div');
        top.className = 'dict-card-top';
        const stBadge = document.createElement('span');
        const stCls = { approved: 'confirmed', rejected: 'rejected', pending: 'pending', ambiguous: 'pending' }[it.status] || 'pending';
        stBadge.className = 'status-badge st-' + stCls;
        stBadge.textContent = STATUS_TXT[it.status] || it.status;
        top.appendChild(stBadge);
        if (it.suggested_category) {
          const cat = document.createElement('span');
          cat.className = 'dict-card-cat';
          cat.textContent = it.suggested_category;
          top.appendChild(cat);
        }
        if (ev.diameter_flag) {
          const dia = document.createElement('span');
          dia.className = 'dict-card-tag';
          dia.textContent = '◉ 含直径';
          top.appendChild(dia);
        }
        if ((it.ocr_raw || '').includes('*')) {
          const pat = document.createElement('span');
          pat.className = 'dict-card-tag';
          pat.textContent = '模式规则';
          top.appendChild(pat);
        }
        const spacer = document.createElement('span');
        spacer.className = 'toolbar-spacer';
        top.appendChild(spacer);
        const actions = document.createElement('div');
        actions.className = 'dict-card-actions';
        if (it.status === 'pending' || it.status === 'ambiguous') {
          const okBtn = document.createElement('button');
          okBtn.type = 'button';
          okBtn.className = 'btn small dict-confirm-btn';
          okBtn.innerHTML = icon('check') + '<span>确认入库</span>';
          okBtn.title = '核查结束：以当前「字典值」确认入库并移入「整理好」';
          okBtn.addEventListener('click', () => dictConfirm(it));
          actions.appendChild(okBtn);
        }
        const editBtn = document.createElement('button');
        editBtn.type = 'button';
        editBtn.className = 'btn small primary';
        editBtn.innerHTML = icon('edit') + '<span>改</span>';
        editBtn.title = '改成正确的映射，确认后直接入库（硬映射自动跑 selftest）';
        editBtn.addEventListener('click', () => dictEdit(it));
        actions.appendChild(editBtn);
        if (it.status !== 'rejected') {
          const del = document.createElement('button');
          del.type = 'button';
          del.className = 'btn small';
          del.innerHTML = icon('trash') + '<span>删除</span>';
          del.addEventListener('click', () => dictDelete(it.candidate_id));
          actions.appendChild(del);
        }
        top.appendChild(actions);
        card.appendChild(top);

        // 链路：OCR识别值 → 矫正值 → 字典值(truth)
        const flow = document.createElement('div');
        flow.className = 'dict-card-flow';
        const stage = (label, cls, value, title) => {
          const box = document.createElement('div');
          box.className = 'dict-stage';
          const cap = document.createElement('div');
          cap.className = 'dict-stage-label';
          cap.textContent = label;
          const val = document.createElement('span');
          val.className = cls;
          val.textContent = value || '—';
          if (title) val.title = title;
          box.append(cap, val);
          return box;
        };
        const fixVal = ev.truth || '';
        flow.append(
          stage('OCR识别值', 'dict-card-raw mono', it.ocr_raw || '', 'OCR 识别出的原始内容（工人简写）'),
          arrowEl(),
          stage('矫正值', fixVal ? 'dict-card-fix mono' : 'dict-card-fix mono dim', fixVal, fixVal ? '人工核对时矫正输入的值' : '历史记录未单独保存矫正值'),
          arrowEl(),
          stage('字典值', 'dict-card-truth mono', it.truth || '', '字典最终映射值（复核页映射建议用的就是它）'),
        );
        card.appendChild(flow);

        const footBits = [];
        if (it.status === 'ambiguous' || (it.suggested_category || '').includes('多值歧义')) footBits.push('同简写多个正确值，点「改」改成正确的');
        if (it.note) footBits.push(it.note);
        if (footBits.length) {
          const foot = document.createElement('div');
          foot.className = 'dict-card-foot muted small-note';
          foot.textContent = footBits.join(' · ');
          card.appendChild(foot);
        }
        grid.appendChild(card);
      }
      sec.appendChild(grid);
      dictEls.cards.appendChild(sec);
    }
  }

  // 核查结束：确认入库（闭集外的值按库内人工确认生效，不留在待处理）
  async function dictConfirm(it) {
    showDictMsg('确认入库中（硬映射会跑 selftest）…', 'info');
    showDictError('');
    try {
      const payload = await api('/api/dict/confirm', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ candidate_id: it.candidate_id }),
      });
      const d = payload.data || {};
      const truth = (d.candidate && d.candidate.truth) || it.truth || '';
      showDictMsg(`已确认入库：${it.ocr_raw || ''} → ${truth}（${d.category || ''}${d.non_hard ? '，库内生效' : '，已写生产 CSV'}）`, 'ok');
      await loadDictCandidates();
    } catch (err) {
      showDictError('确认入库失败：' + formatApiError(err));
      showDictMsg('', 'info');
      await loadDictCandidates();
    }
  }

  // 不对就改：改成正确映射 → 确认入库（歧义/selftest 失败留在待确认）
  async function dictEdit(it) {
    const newTruth = prompt(`字段【${it.field_name}】\nOCR识别值：${it.ocr_raw}\n改成正确的字典值（truth）：`, it.truth || '');
    if (newTruth === null) return;
    const newRaw = prompt('OCR识别值也要改吗？（不改正则留空/确定）', it.ocr_raw || '');
    if (newRaw === null) return;
    showDictMsg('入库中（硬映射会跑 selftest，几秒）…', 'info');
    showDictError('');
    try {
      const body = { candidate_id: it.candidate_id, truth: newTruth.trim() };
      if (newRaw.trim() && newRaw.trim() !== (it.ocr_raw || '')) body.ocr_raw = newRaw.trim();
      const payload = await api('/api/dict/edit', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify(body)});
      const d = payload.data || {};
      if (d.approved) {
        showDictMsg('已入库：复核页「映射值」会直接套用这条映射', 'ok');
      } else {
        showDictMsg(`留在待确认：${d.reason || '原因未说明'}`, 'warn');
      }
      await loadDictCandidates();
    } catch (err) {
      showDictError('修改失败：' + formatApiError(err));
      showDictMsg('', 'info');
      await loadDictCandidates();
    }
  }

  function renderCheckResult(box, r) {
    const cs = r.closed_set || {};
    const lines = [];
    lines.push(`闭集: ${cs.in_closed_set ? '✅命中边界词典' : '❌不在闭集'} | category=${cs.category||''} | truth=${cs.truth||''}`);
    lines.push(`命中记录: ${r.hit_count||0} 条`);
    const ba = (r.before_after||[]).slice(0,5).map(x => `${x.raw_ocr}: ${JSON.stringify(x.before?.value)} -> ${JSON.stringify(x.after?.value)}`).join(' ; ');
    if (ba) lines.push(`前后对比: ${ba}`);
    const st = r.selftest_sim || {};
    lines.push(`selftest模拟: ${st.ok ? '✅60/60' : (st.skipped ? '跳过' : '❌失败')} ${st.error||''}`);
    if (r.csv_mtime) lines.push(`csv_mtime=${r.csv_mtime}`);
    box.textContent = lines.join('\n');
    box.style.whiteSpace = 'pre-wrap';
    box.style.background = r.can_approve_hard ? '#f0fdf4' : '#fff7ed';
    box.style.padding = '6px';
  }

  async function dictCheck(candidateId, approveBtn, box) {
    showDictMsg('检查中（含 selftest 模拟，可能较慢）…', 'info'); showDictError('');
    try {
      const payload = await api('/api/dict/check', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({candidate_id: candidateId})});
      const r = payload.data || {};
      dictCheckState[candidateId] = r;
      renderCheckResult(box, r);
      approveBtn.disabled = !r.can_approve_hard;
      showDictMsg(r.can_approve_hard ? '检查通过：可批准' : '检查未通过：禁止批准（见详情）', r.can_approve_hard ? 'ok' : 'warn');
    } catch (err) {
      showDictError('检查失败：' + formatApiError(err));
      showDictMsg('', 'info');
    }
  }

  async function jumpToRecord(batchId, recordId) {
    try {
      await openBatch(batchId);
      // find record in current list; if not in pending list, show message
      const idx = state.items.findIndex(r => r.record_id === recordId);
      if (idx >= 0) { state.index = idx; renderCurrent(); }
      else { showMessage('该记录不在当前 pending 列表中（可能已决策）。batch 已打开。', 'warn'); }
    } catch (err) {
      showDictError('跳转失败：' + formatApiError(err));
    }
  }

  async function dictApprove(candidateId) {
    if (!confirm('确认批准？将追加到 production 领域映射表.csv，复制到 skill 副本，并运行 recognize.py --selftest（失败自动回滚）。')) return;
    showDictMsg('处理中（运行 selftest 中）…', 'loading'); showDictError('');
    try {
      const payload = await api('/api/dict/approve', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({candidate_id: candidateId})});
      showDictMsg('批准成功：' + (payload.data && payload.data.candidate ? payload.data.candidate.suggested_category : '' ) + '；selftest 通过，已同步 skill 副本。', 'ok');
      await loadDictCandidates();
    } catch (err) {
      showDictError('批准失败：' + formatApiError(err));
      showDictMsg('', 'info');
      await loadDictCandidates();
    }
  }

  async function dictReject(candidateId) {
    const reason = prompt('拒绝原因（可空）', '') || '';
    try {
      await api('/api/dict/reject', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({candidate_id: candidateId, reason})});
      showDictMsg('已拒绝', 'warn');
      await loadDictCandidates();
    } catch (err) {
      showDictError('拒绝失败：' + formatApiError(err));
    }
  }

  async function dictMarkAmbiguous(candidateId) {
    if (!confirm('确认登记到“待人工判断·多值歧义”？该类别代码不消费，不会硬映射。仍会跑 selftest 并同步 skill 副本。')) return;
    showDictMsg('处理中（运行 selftest 中）…', 'loading'); showDictError('');
    try {
      await api('/api/dict/mark-ambiguous', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({candidate_id: candidateId})});
      showDictMsg('已登记到待人工判断·多值歧义（不硬映射）。', 'ok');
      await loadDictCandidates();
    } catch (err) {
      showDictError('登记失败：' + formatApiError(err));
      showDictMsg('', 'info');
      await loadDictCandidates();
    }
  }

  dictEls.refresh.addEventListener('click', loadDictCandidates);
  dictEls.field.addEventListener('change', loadDictCandidates);
  let dictSearchTimer = null;
  dictEls.search.addEventListener('input', () => {
    clearTimeout(dictSearchTimer);
    dictSearchTimer = setTimeout(loadDictCandidates, 180);
  });
  for (const tab of dictEls.tabs) {
    tab.addEventListener('click', () => {
      state.dictBucket = tab.dataset.bucket || 'pending';
      loadDictCandidates();
    });
  }
  dictEls.navDict.addEventListener('click', () => switchView('dict'));
  dictEls.navBatches.addEventListener('click', () => switchView('batches'));
  document.getElementById('backBtn').addEventListener('click', async () => { switchView('batches'); }, {capture:false});

  // 手动添加映射（非歧义直接入库；歧义留 pending 待人工判断）
  function showDictAddMsg(text, kind) {
    if (!text) { dictEls.addMsg.className = 'alert hidden'; dictEls.addMsg.textContent = ''; return; }
    dictEls.addMsg.className = 'alert ' + (kind || 'info');
    dictEls.addMsg.textContent = text;
  }
  dictEls.addToggle.addEventListener('click', () => {
    const hidden = dictEls.addForm.classList.toggle('hidden');
    if (!hidden) showDictAddMsg('');
  });
  dictEls.addField.addEventListener('change', () => {
    showEl(dictEls.diameterWrap, dictEls.addField.value === '镜片种类');
  });
  dictEls.addSubmit.addEventListener('click', async () => {
    const raw = dictEls.addRaw.value.trim();
    const truth = dictEls.addTruth.value.trim();
    const field = dictEls.addField.value;
    const note = dictEls.addNote.value.trim();
    const diameterFlag = field === '镜片种类' && dictEls.diameterFlag.checked;
    if (!raw || !truth) { showDictAddMsg('工人简写 和 正确值 都必须填', 'error'); return; }
    dictEls.addSubmit.disabled = true;
    showDictAddMsg('提交中…', 'loading');
    try {
      const payload = await api('/api/dict/add', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({ocr_raw: raw, truth, field_name: field, note, diameter_flag: diameterFlag})});
      const d = payload.data || {};
      if (d.idempotent) {
        showDictAddMsg('相同映射已存在（candidate_id=' + (d.candidate && d.candidate.candidate_id) + '）', 'warn');
      } else if (d.approved === false) {
        showDictAddMsg(`留在待确认：${d.reason || 'truth 不在闭集 / 多值歧义'}——点列表里的「改」改成正确值再入库`, 'warn');
      } else {
        showDictAddMsg('已入库：复核页「映射值」会直接套用这条映射', 'ok');
      }
      dictEls.addRaw.value = '';
      dictEls.addTruth.value = '';
      dictEls.addNote.value = '';
      dictEls.diameterFlag.checked = false;
      await loadDictCandidates();
    } catch (err) {
      showDictAddMsg('添加失败：' + formatApiError(err), 'error');
    } finally {
      dictEls.addSubmit.disabled = false;
    }
  });

  async function dictDelete(candidateId) {
    if (!confirm('确认删除该已批准映射？会从生产 CSV 移除该行、同步 skill 副本并跑 selftest（失败自动回滚）。')) return;
    showDictMsg('删除中（运行 selftest）…', 'info');
    showDictError('');
    try {
      const payload = await api('/api/dict/delete', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({candidate_id: candidateId, reason: 'webui手动删除'})});
      const d = payload.data || {};
      showDictMsg(d.removed_from_csv ? '已从 CSV 删除映射并同步 skill 副本（selftest 通过）' : '候选已标记拒绝（软删除）', 'ok');
      await loadDictCandidates();
    } catch (err) {
      showDictError('删除失败：' + formatApiError(err));
      showDictMsg('', 'info');
      await loadDictCandidates();
    }
  }

  // ------------------------------------------------------------------
  // whole-table batch (整表批量)
  // ------------------------------------------------------------------
  const wt = {
    panel: document.getElementById('wholeTablePanel'),
    toggleBtn: document.getElementById('wtToggleBtn'),
    closeBtn: document.getElementById('wtCloseBtn'),
    xlsx: document.getElementById('wtXlsx'),
    sheet: document.getElementById('wtSheet'),
    group: document.getElementById('wtGroup'),
    onlyDiff: document.getElementById('wtOnlyDiff'),
    previewBtn: document.getElementById('wtPreviewBtn'),
    executeBtn: document.getElementById('wtExecuteBtn'),
    executeTruthBtn: document.getElementById('wtExecuteTruthBtn'),
    msg: document.getElementById('wtMsg'),
    stats: document.getElementById('wtStats'),
    rows: document.getElementById('wtRows'),
    plan: null,
  };
  function wtToggle(show) {
    if (!wt.panel) return;
    const open = show === undefined ? wt.panel.classList.contains('hidden') : show;
    showEl(wt.panel, open);
    if (open && !wt.plan) wtPreview();
  }
  function wtMsg(text, kind) {
    if (!text) { wt.msg.className='alert hidden'; wt.msg.textContent=''; return; }
    wt.msg.className='alert ' + (kind||'info'); wt.msg.textContent=text;
  }
  function wtBody() {
    return {batch_id: state.batchId, xlsx_path: wt.xlsx.value.trim(), sheet: wt.sheet.value.trim(),
            group: wt.group.value.trim(), only_diff: wt.onlyDiff.checked};
  }
  function renderWtPlan(plan) {
    wt.rows.innerHTML = '';
    const items = (plan.items || []).filter(it => it.action !== 'noop');
    for (const it of items) {
      const tr = document.createElement('tr');
      const align = it.applyable ? '签名一致' : (it.alignment === 'anchor' ? '锚点推定' : (it.alignment === 'conflict' ? '冲突阻断' : '未对齐'));
      const cells = [it.action, String(it.grid_row ?? ''), it.field_name||'', it.raw_ocr??'', it.current_value??'', it.golden_value??'', it.review_status??'', align];
      for (const v of cells) { const td=document.createElement('td'); td.textContent=String(v); tr.appendChild(td); }
      if (!it.applyable) tr.style.background = '#fff7ed';
      wt.rows.appendChild(tr);
    }
    if (!items.length) wt.rows.innerHTML = '<tr><td colspan="8" class="muted">无差异/无待执行动作</td></tr>';
    const s = plan.stats || {};
    const sample = (plan.sample || []).slice(0, 10).map(it => `R${it.grid_row}·${it.field_name}: ${it.golden_value}`).join('；');
    wt.stats.textContent = `签名对齐 ${plan.signature_rows||0} 行 · 锚点推定 ${plan.anchor_rows||0} 行 · 可执行 ${plan.ready_count||0} 项 · 阻断 ${plan.blocked_count||0} 项` + (sample ? ` | 抽样：${sample}` : '');
    const ready = (plan.ready_count || 0) > 0;
    wt.executeBtn.disabled = !ready || !plan.supported;
    wt.executeTruthBtn.disabled = !ready || !plan.supported;
    wt.plan = plan;
  }
  async function wtPreview() {
    if (!state.batchId) return;
    wtMsg('预览中…', 'loading'); wt.executeBtn.disabled = true; wt.executeTruthBtn.disabled = true; wt.plan = null;
    try {
      const payload = await api('/api/whole-table/preview', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify(wtBody())});
      const plan = payload.data;
      if (!plan.supported) {
        wtMsg(plan.reason || '该批次类型不支持整表对照', 'warn');
        wt.rows.innerHTML=''; wt.stats.textContent=''; return;
      }
      renderWtPlan(plan);
      wtMsg(`预览完成：签名对齐可直接标注 ${plan.ready_count||0} 项；未对齐/冲突 ${plan.blocked_count||0} 项已阻断。`, (plan.blocked_count ? 'warn' : 'ok'));
    } catch (err) {
      wtMsg('预览失败：' + formatApiError(err), 'error');
    }
  }
  function wtSelectedItems() {
    if (!wt.plan) return [];
    return (wt.plan.items||[]).filter(it => it.applyable && ['confirm','submit','supersede_submit'].includes(it.action)).map(it => ({
      record_id: it.record_id, action: it.action, value: it.golden_value, golden_value: it.golden_value,
      field_name: it.field_name, candidate_ref: it.candidate_ref, supersede: !!it.supersede,
      sig_match: true, alignment: it.alignment
    }));
  }
  async function wtExecute(applyMode) {
    if (!state.batchId || !wt.plan) return;
    const items = wtSelectedItems();
    if (!items.length) { wtMsg('没有可执行动作', 'warn'); return; }
    if (items.length > 200) { wtMsg('单次执行上限 200 条', 'warn'); return; }
    const isTruth = applyMode === 'truth';
    const sample = (wt.plan.sample || []).slice(0, 10).map(it => `R${it.grid_row}·${it.field_name}: ${it.golden_value}`).join('\n');
    const msg = isTruth
      ? `确认将 ${items.length} 条签名对齐的成品值写入真值？\n\n抽样预览：\n${sample}\n\n未对齐行已阻断，记录不进纠错记忆。`
      : `确认将 ${items.length} 条成品值写入候选？记录保持待核对。`;
    if (!confirm(msg)) return;
    wtMsg('执行中…', 'loading'); wt.executeBtn.disabled = true; wt.executeTruthBtn.disabled = true;
    try {
      const payload = await api('/api/whole-table/execute', {method:'POST', headers:{'Content-Type':'application/json'},
        body: JSON.stringify({...wtBody(), items, max_items: 200, apply_mode: applyMode, sample_confirmed: isTruth})});
      const d = payload.data || {};
      wtMsg(`${isTruth ? '已落真值' : '已写入候选'} ${d.ok||0} 条（失败 ${d.failed||0}，共 ${d.total||0}）`, (d.failed? 'warn':'ok'));
      await refreshBatch({resetIndex:false});
      await wtPreview();
    } catch (err) {
      wtMsg('执行失败：' + formatApiError(err), 'error');
      wt.executeBtn.disabled = false; wt.executeTruthBtn.disabled = false;
    }
  }
  if (wt.toggleBtn) wt.toggleBtn.addEventListener('click', () => wtToggle());
  if (wt.closeBtn) wt.closeBtn.addEventListener('click', () => wtToggle(false));
  if (wt.previewBtn) wt.previewBtn.addEventListener('click', wtPreview);
  if (wt.executeBtn) wt.executeBtn.addEventListener('click', () => wtExecute('candidate'));
  if (wt.executeTruthBtn) wt.executeTruthBtn.addEventListener('click', () => wtExecute('truth'));

  // ------------------------------------------------------------------
  // 字段约束实时校验 + 实时加字典
  // ------------------------------------------------------------------
  if (els.listRows) {
    els.listRows.addEventListener('input', (e) => {
      const t = e.target;
      if (!t || !t.classList.contains('row-input') || t.classList.contains('map-input')) return;
      const tr = t.closest('tr[data-idx]');
      if (!tr || Number(tr.dataset.idx) !== state.index) return;
      renderFieldError(state.current, t.value);
    });
  }
  function openQuickDict(targetIt, targetVal) {
    const cur = targetIt || state.current;
    if (!cur) return;
    state.quickDictTarget = cur;
    els.quickDictField.textContent = cur.field_name || '';
    els.quickDictRaw.value = String(cur.raw_ocr || '').trim();
    const val = targetVal !== undefined ? targetVal : (state.currentInput ? state.currentInput.value : '');
    els.quickDictTruth.value = String(val || '').trim();
    els.quickDictMsg.textContent = '';
    showEl(els.quickDictPanel, true);
    els.quickDictTruth.focus();
  }
  if (els.quickDictBtn) els.quickDictBtn.addEventListener('click', () => openQuickDict());
  if (els.quickDictCancel) els.quickDictCancel.addEventListener('click', () => showEl(els.quickDictPanel, false));
  const quickDictCloseBtn = document.getElementById('quickDictCloseIcon');
  if (quickDictCloseBtn) quickDictCloseBtn.addEventListener('click', () => {
    showEl(els.quickDictPanel, false);
    if (state.currentInput) state.currentInput.focus();
  });
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && els.quickDictPanel && !els.quickDictPanel.classList.contains('hidden')) {
      showEl(els.quickDictPanel, false);
      if (state.currentInput) state.currentInput.focus();
    }
  });
  if (els.quickDictSave) els.quickDictSave.addEventListener('click', async () => {
    const cur = state.quickDictTarget || state.current;
    if (!cur) return;
    const raw = els.quickDictRaw.value.trim();
    const truth = els.quickDictTruth.value.trim();
    if (!raw || !truth) { els.quickDictMsg.textContent = 'OCR 识别值和正确值都不能为空'; return; }
    els.quickDictSave.disabled = true;
    try {
      await api('/api/dict/add', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          ocr_raw: raw, truth, field_name: cur.field_name,
          note: '复核页实时加字典', allow_new_value: true,
        }),
      });
      state.dictValuesLoaded = false;
      await ensureDictValues();
      fillRowValue(cur.record_id, truth);
      renderFieldError(state.current && state.current.record_id === cur.record_id ? state.current : cur, truth);
      showEl(els.quickDictPanel, false);
      showMessage(`已实时加入字典：${raw} → ${truth}，按 Enter 确认本格`, 'ok');
    } catch (err) {
      els.quickDictMsg.textContent = formatApiError(err);
    } finally {
      els.quickDictSave.disabled = false;
    }
  });

  // ------------------------------------------------------------------
  // 暗色 / 浅色主题切换（localStorage 持久化，顶栏按钮即时生效）
  // ------------------------------------------------------------------
  const themeBtn = $('themeToggleBtn');
  const themeIconUse = $('themeIconUse');
  const themeLabel = $('themeToggleLabel');
  function applyTheme(theme, persist) {
    const dark = theme === 'dark';
    document.documentElement.setAttribute('data-theme', dark ? 'dark' : 'light');
    if (themeBtn) {
      themeBtn.setAttribute('aria-pressed', String(dark));
      themeBtn.setAttribute('aria-label', dark ? '切换浅色模式' : '切换暗色模式');
    }
    if (themeIconUse) themeIconUse.setAttribute('href', dark ? '#i-sun' : '#i-moon');
    if (themeLabel) themeLabel.textContent = dark ? '浅色' : '暗色';
    if (persist) {
      try { localStorage.setItem('ocrhc_theme', dark ? 'dark' : 'light'); } catch (_) { /* ignore */ }
    }
  }
  applyTheme(document.documentElement.getAttribute('data-theme') === 'dark' ? 'dark' : 'light', false);
  if (themeBtn) {
    themeBtn.addEventListener('click', () => {
      const next = document.documentElement.getAttribute('data-theme') === 'dark' ? 'light' : 'dark';
      applyTheme(next, true);
    });
  }

  // ------------------------------------------------------------------
  // 效果指标：记忆命中率 / 核对前预填准确率 / OCR 与 VLM 对比
  // ------------------------------------------------------------------
  function fmtPct(v) {
    return v === null || v === undefined ? '—' : Number(v).toFixed(2) + '%';
  }
  function escapeHtml(s) {
    return String(s ?? '').replace(/[&<>"']/g,
      (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  }
  function metricCard(label, value, sub, tone) {
    const div = document.createElement('div');
    div.className = 'metric-card';
    const l = document.createElement('div'); l.className = 'metric-label'; l.textContent = label;
    const v = document.createElement('div'); v.className = 'metric-value' + (tone ? ' ' + tone : ''); v.textContent = value;
    const s = document.createElement('div'); s.className = 'metric-sub'; s.textContent = sub || '';
    div.append(l, v, s);
    return div;
  }
  async function loadAccuracyMetrics() {
    if (!els.metricsCards) return;
    try {
      const data = await api('/api/metrics/accuracy');
      const o = data.overall || {}, m = data.memory || {}, v = data.vlm || {}, scope = data.scope || {};
      const gain = o.gain;
      const tone = gain === null || gain === undefined ? '' : (gain >= 0 ? 'good' : 'bad');
      const gainText = gain === null || gain === undefined ? '—' : (gain >= 0 ? '+' : '') + Number(gain).toFixed(2) + 'pp';
      els.metricsCards.textContent = '';
      els.metricsCards.append(
        metricCard('核对前预填准确率', fmtPct(o.prefill && o.prefill.accuracy),
          `${o.prefill ? o.prefill.hit : 0}/${o.prefill ? o.prefill.total : 0} 格 · 净增益 ${gainText}`, tone),
        metricCard('OCR 原始准确率（基线）', fmtPct(o.raw_ocr && o.raw_ocr.accuracy),
          `${o.raw_ocr ? o.raw_ocr.hit : 0}/${o.raw_ocr ? o.raw_ocr.total : 0} 格 · raw_ocr 与真值一致`),
        metricCard('记忆命中率', fmtPct(m.hit_rate),
          `${m.decided_memory_hit ?? 0}/${m.decided_with_memory ?? 0} 条带记忆候选已决策`),
        metricCard('记忆覆盖率（待核对）', fmtPct(m.coverage),
          `${m.pending_matched ?? 0}/${m.pending_total ?? 0} 格命中 ${m.entries ?? 0} 条纠错记忆`),
        metricCard('VLM 候选命中率', fmtPct(v.hit_rate),
          `${v.decided_vlm_hit ?? 0}/${v.decided_with_vlm ?? 0} 条带 VLM 候选已决策`),
        metricCard('人工矫正率', fmtPct(o.correction_rate),
          `${o.corrected ?? 0}/${scope.decided_records ?? 0} 格 · 已隔离 ${scope.blocked_records ?? 0} 条`),
      );
      const src = o.prefill_by_source || {};
      const rows = Object.entries(src).map(([name, s]) =>
        `<tr><td>${escapeHtml(name)}</td><td class="num">${s.hit}/${s.total}</td><td class="num">${fmtPct(s.accuracy)}</td></tr>`).join('');
      let advice = '';
      if (gain !== null && gain !== undefined && gain < 0 && src.vlm) {
        advice = `<p class="metric-warn">预填净增益为负：当前 VLM 候选自动预填准确率仅 ${fmtPct(src.vlm.accuracy)}（${src.vlm.hit}/${src.vlm.total}），拉低了整体预填。建议把 VLM 仅作参考 chip、不自动覆盖复核框。</p>`;
      }
      els.metricsDetail.innerHTML = `<div>${escapeHtml(data.note || '')}</div>` +
        `<table><thead><tr><th>预填来源</th><th class="num">命中/总数</th><th class="num">准确率</th></tr></thead><tbody>${rows}</tbody></table>` + advice;
    } catch (err) {
      els.metricsDetail.textContent = '无法加载效果指标：' + formatApiError(err);
    }
  }
  if (els.metricsRefreshBtn) els.metricsRefreshBtn.addEventListener('click', loadAccuracyMetrics);
  if (els.metricsRebuildBtn) els.metricsRebuildBtn.addEventListener('click', async () => {
    els.metricsRebuildBtn.disabled = true;
    try {
      const data = await api('/api/memory/rebuild', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({}),
      });
      const d = data.data || data;
      els.metricsDetail.insertAdjacentHTML('afterbegin',
        `<p>已重建记忆候选：清理过期候选 ${d.cleared_stale ?? 0} 条，重套 ${d.written ?? 0} 条（覆盖 ${d.batches ?? 0} 个批次）。</p>`);
      await loadAccuracyMetrics();
    } catch (err) {
      els.metricsDetail.insertAdjacentHTML('afterbegin',
        `<p class="metric-warn">重建失败：${escapeHtml(formatApiError(err))}</p>`);
    } finally {
      els.metricsRebuildBtn.disabled = false;
    }
  });
  if (els.metricsPanel) els.metricsPanel.addEventListener('toggle', () => {
    if (els.metricsPanel.open) loadAccuracyMetrics();
  });

  // ------------------------------------------------------------------
  // 本体归一 / 识别设置 / 自动交付
  // ------------------------------------------------------------------
  function showViewAlert(errEl, msgEl, text, kind = 'error') {
    if (text) {
      errEl.textContent = kind === 'error' ? text : '';
      errEl.classList.toggle('hidden', kind !== 'error');
      msgEl.textContent = kind === 'error' ? '' : text;
      msgEl.className = 'alert ' + (kind || 'info');
    } else {
      errEl.textContent = ''; errEl.classList.add('hidden');
      msgEl.textContent = ''; msgEl.className = 'alert hidden';
    }
  }

  async function loadOntology() {
    showViewAlert(els.ontoError, els.ontoMessage, '');
    try {
      const payload = await api('/api/ontology');
      const data = payload.data || {};
      const fields = data.fields || [];
      if (!state.ontoField || !fields.includes(state.ontoField)) state.ontoField = fields[0] || '';
      els.ontoFieldList.textContent = '';
      for (const f of fields) {
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'onto-field-btn' + (f === state.ontoField ? ' active' : '');
        btn.textContent = f;
        btn.addEventListener('click', () => {
          state.ontoField = f;
          state.ontoSelected.clear();
          loadOntology();
        });
        els.ontoFieldList.appendChild(btn);
      }
      els.ontoStandards.textContent = '';
      for (const s of (data.standards || [])) {
        const opt = document.createElement('option');
        opt.value = s;
        els.ontoStandards.appendChild(opt);
      }
      const groups = (state.ontoField && data.groups && data.groups[state.ontoField]) || [];
      els.ontoRows.textContent = '';
      for (const g of groups) {
        const tr = document.createElement('tr');
        const tdSel = document.createElement('td');
        const cb = document.createElement('input');
        cb.type = 'checkbox';
        cb.className = 'onto-check';
        cb.checked = state.ontoSelected.has(g.value);
        cb.addEventListener('change', () => {
          if (cb.checked) state.ontoSelected.add(g.value);
          else state.ontoSelected.delete(g.value);
          els.ontoSelCount.textContent = `已选 ${state.ontoSelected.size} 项`;
        });
        tdSel.appendChild(cb);
        tr.appendChild(tdSel);
        const tdVal = document.createElement('td');
        tdVal.className = 'mono';
        tdVal.textContent = g.value;
        tr.appendChild(tdVal);
        const tdN = document.createElement('td');
        tdN.className = 'num';
        tdN.textContent = String(g.count);
        tr.appendChild(tdN);
        const tdCanon = document.createElement('td');
        tdCanon.className = 'mono';
        tdCanon.textContent = g.mixed_canonical ? '（标准值冲突）' : (g.canonical || '未归一');
        tr.appendChild(tdCanon);
        els.ontoRows.appendChild(tr);
      }
      els.ontoSelCount.textContent = `已选 ${state.ontoSelected.size} 项`;
    } catch (err) {
      showViewAlert(els.ontoError, els.ontoMessage, '加载本体分组失败：' + formatApiError(err), 'error');
    }
  }
  els.ontoRefreshBtn.addEventListener('click', loadOntology);
  els.ontoInitBtn.addEventListener('click', async () => {
    showViewAlert(els.ontoError, els.ontoMessage, '');
    try {
      const p = await api('/api/ontology/init', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' });
      showViewAlert(els.ontoError, els.ontoMessage, `已按生产词典初始化 ${p.data.initialized} 条标准值`, 'ok');
      await loadOntology();
    } catch (err) {
      showViewAlert(els.ontoError, els.ontoMessage, '初始化失败：' + formatApiError(err), 'error');
    }
  });
  els.ontoMergeBtn.addEventListener('click', async () => {
    const canon = els.ontoCanonical.value.trim();
    const values = Array.from(state.ontoSelected);
    if (!canon || !values.length || !state.ontoField) {
      showViewAlert(els.ontoError, els.ontoMessage, '请先勾选字面值并填写标准值', 'warn');
      return;
    }
    try {
      const p = await api('/api/ontology/merge', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ field_name: state.ontoField, values, canonical_value: canon }),
      });
      state.ontoSelected.clear();
      showViewAlert(els.ontoError, els.ontoMessage, `已合并 ${p.data.affected_records} 条记录 → ${canon}（不改复核字面值）`, 'ok');
      await loadOntology();
    } catch (err) {
      showViewAlert(els.ontoError, els.ontoMessage, '合并失败：' + formatApiError(err), 'error');
    }
  });

  const splitList = (s) => String(s || '').split(/[,，]/).map(x => x.trim()).filter(Boolean);
  function fillSettings(rules) {
    els.ruleStopAnchor.checked = Boolean(rules.stop_on_empty_anchor);
    els.ruleStatsGuard.checked = Boolean(rules.large_statistics_guard);
    els.ruleAnchorFields.value = (rules.anchor_fields || []).join(', ');
    els.ruleEmptyTokens.value = (rules.anchor_empty_tokens || []).join(', ');
    els.ruleScope.value = rules.scope || 'row_and_below';
    const cg = rules.column_grammars || {};
    const req = cg['加工要求'] || {};
    const num = cg['number'] || {};
    els.ruleRequirementPattern.value = req.allowed_pattern || '^[A-Za-z—\\-]+$';
    els.ruleColorWords.value = (req.occasional_color_words || []).join(', ');
    els.ruleDigitPolicy.value = req.digit_policy || 'flag_for_review';
    els.ruleNumberPattern.value = num.allowed_pattern || '^(?:[0-9]+(?:\\.5)?|-)$';
  }
  function collectSettings() {
    return {
      stop_on_empty_anchor: els.ruleStopAnchor.checked,
      large_statistics_guard: els.ruleStatsGuard.checked,
      anchor_fields: splitList(els.ruleAnchorFields.value),
      anchor_empty_tokens: splitList(els.ruleEmptyTokens.value),
      scope: els.ruleScope.value,
      column_grammars: {
        '加工要求': {
          kind: 'letters_hyphen_optional_color',
          allowed_pattern: els.ruleRequirementPattern.value.trim(),
          occasional_color_words: splitList(els.ruleColorWords.value),
          digit_policy: els.ruleDigitPolicy.value,
        },
        number: {
          kind: 'integer_or_half',
          allowed_pattern: els.ruleNumberPattern.value.trim(),
          empty_token: '-',
        },
      },
    };
  }
  async function loadSettings() {
    showViewAlert(els.settingsError, els.settingsMessage, '');
    try {
      const p = await api('/api/settings/recognition');
      state.recognitionRules = p.data.rules || {};
      fillSettings(state.recognitionRules);
      const selected = els.settingsBatchSelect.value;
      els.settingsBatchSelect.textContent = '';
      const none = document.createElement('option');
      none.value = '';
      none.textContent = '（不应用）';
      els.settingsBatchSelect.appendChild(none);
      for (const b of state.batches) {
        const opt = document.createElement('option');
        opt.value = b.batch_id;
        opt.textContent = (b.source_table || b.batch_id) + ' · ' + b.batch_id;
        els.settingsBatchSelect.appendChild(opt);
      }
      if (selected) els.settingsBatchSelect.value = selected;
      else if (state.batchId) els.settingsBatchSelect.value = state.batchId;
    } catch (err) {
      showViewAlert(els.settingsError, els.settingsMessage, '加载识别设置失败：' + formatApiError(err), 'error');
    }
  }
  async function saveSettings(applyBatch) {
    showViewAlert(els.settingsError, els.settingsMessage, '');
    const body = { rules: collectSettings() };
    if (applyBatch && els.settingsBatchSelect.value) body.apply_batch_id = els.settingsBatchSelect.value;
    try {
      const p = await api('/api/settings/recognition', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      });
      state.recognitionRules = p.data.rules || state.recognitionRules;
      const applied = p.data.applied;
      let msg = '识别设置已保存';
      if (applied) msg += `，已应用到 ${applied.batch_id}：取消正文外 ${applied.cancelled_records} 条`;
      showViewAlert(els.settingsError, els.settingsMessage, msg, 'ok');
      if (applied && state.batchId === applied.batch_id) refreshBatch();
    } catch (err) {
      showViewAlert(els.settingsError, els.settingsMessage, '保存失败：' + formatApiError(err), 'error');
    }
  }
  els.settingsSaveBtn.addEventListener('click', () => saveSettings(false));
  els.settingsApplyBtn.addEventListener('click', () => saveSettings(true));

  async function loadDelivery() {
    showViewAlert(els.deliveryError, els.deliveryMessage, '');
    try {
      const p = await api('/api/training/summary');
      const d = p.data || {};
      els.dlvCsv.textContent = `${d.delivery_dir}/<批次>/最终核对表.csv`;
      els.dlvLabeled.textContent = `${d.labeled_dir}/<人工复核值>/<record_id>.jpg`;
      els.dlvTraining.textContent = `${d.training_dir}/<字段>/字形字典.csv`;
      els.dlvRecGt.textContent = `${d.rec_gt}（<裁图路径>\\t<人工复核字面值>）`;
      els.dlvLast.textContent = state.lastDelivery
        ? JSON.stringify({
            csv: state.lastDelivery.csv,
            labeled_crops: state.lastDelivery.labeled_crops,
            rec_gt: state.lastDelivery.training && state.lastDelivery.training.rec_gt,
          }, null, 0)
        : '本次会话尚无新决策';
      els.deliveryCards.textContent = '';
      els.deliveryCards.appendChild(metricCard('已确认记录', String(d.decided || 0), '实时写入 SQLite 并同步交付', 'good'));
      const last = state.lastDelivery;
      els.deliveryCards.appendChild(metricCard('按复核值归档裁图', last && last.labeled_crops !== undefined ? String(last.labeled_crops) : '实时', '源图不改名，裁图副本按复核值归档', ''));
      els.deliveryCards.appendChild(metricCard('训练样本', last && last.training ? String(last.training.samples || 0) : '实时', 'rec_gt.txt 使用人工字面值', ''));
    } catch (err) {
      showViewAlert(els.deliveryError, els.deliveryMessage, '加载交付状态失败：' + formatApiError(err), 'error');
    }
  }
  els.deliveryRefreshBtn.addEventListener('click', loadDelivery);
  els.deliverySyncBtn.addEventListener('click', async () => {
    showViewAlert(els.deliveryError, els.deliveryMessage, '');
    try {
      const p = await api('/api/training/sync', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(state.batchId ? { batch_id: state.batchId } : {}),
      });
      const d = p.data || {};
      state.lastDelivery = d.batch || state.lastDelivery;
      showViewAlert(els.deliveryError, els.deliveryMessage,
        `已同步：${(d.training && d.training.samples) || 0} 条 rec_gt.txt，${(d.training && d.training.fields || []).length} 个字段字形字典`, 'ok');
      await loadDelivery();
    } catch (err) {
      showViewAlert(els.deliveryError, els.deliveryMessage, '同步失败：' + formatApiError(err), 'error');
    }
  });

  document.getElementById('navOntologyBtn').addEventListener('click', () => switchView('ontology'));
  document.getElementById('navSettingsBtn').addEventListener('click', () => switchView('settings'));
  document.getElementById('navDeliveryBtn').addEventListener('click', () => switchView('delivery'));

  // 顶栏「设置」下拉：四个二级页面收在里面，主流程只留 批次 → 校对
  (function bindSettingsMenu() {
    const menuBtn = document.getElementById('settingsMenuBtn');
    const menu = document.getElementById('navMenu');
    if (!menuBtn || !menu) return;
    const setOpen = (open) => {
      menu.classList.toggle('hidden', !open);
      menuBtn.setAttribute('aria-expanded', String(open));
    };
    menuBtn.addEventListener('click', (e) => {
      e.stopPropagation();
      setOpen(menu.classList.contains('hidden'));
    });
    document.addEventListener('click', (e) => {
      if (!menu.classList.contains('hidden') && !menu.contains(e.target) && e.target !== menuBtn) setOpen(false);
    });
    document.addEventListener('keydown', (e) => { if (e.key === 'Escape') setOpen(false); });
    for (const item of menu.querySelectorAll('button')) item.addEventListener('click', () => setOpen(false));
    window.__setSettingsMenuOpen = setOpen;
  })();
  const brandHome = document.getElementById('brandHome');
  if (brandHome) brandHome.addEventListener('click', (e) => { e.preventDefault(); switchView('batches'); });

  // ------------------------------------------------------------------
  // 训练页：数据集概览 / 训练任务 / 模型版本
  // ------------------------------------------------------------------
  const trainState = { jobs: [], selected: '', timer: null };
  const TRAIN_STATUS_LABEL = { queued: '排队中', running: '训练中', done: '完成', error: '失败', stopped: '已停止' };
  function fmtTrainTime(s) {
    const m = String(s || '').match(/^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})/);
    return m ? `${m[3]}/${m[2]}/${m[1]} ${m[4]}:${m[5]}` : String(s || '').replace('T', ' ').slice(0, 16);
  }

  async function loadTrainView() {
    showViewAlert(els.trainError, els.trainMessage, '');
    await Promise.all([loadTrainOverview(), loadTrainRecommend(), loadTrainJobs(), loadTrainModels()]);
    scheduleTrainPoll();
  }
  async function loadTrainOverview() {
    try {
      const p = await api('/api/train/overview');
      const d = p.data || {};
      els.trainOverview.textContent = '';
      els.trainOverview.appendChild(metricCard('可用训练样本', String(d.samples || 0), 'runs/training/rec_gt.txt（已删除批次不计入）', 'good'));
      els.trainOverview.appendChild(metricCard('覆盖字段', String(d.fields || 0), '按字段生成字形字典', ''));
      els.trainOverview.appendChild(metricCard('已排除（已删除批次）', String(d.deleted_excluded || 0), '重复上传的旧批次不进训练', ''));
    } catch (err) {
      showViewAlert(els.trainError, els.trainMessage, '加载训练概览失败：' + formatApiError(err), 'error');
    }
  }
  async function loadTrainRecommend() {
    try {
      const p = await api('/api/train/recommend');
      const d = p.data || {};
      const dev = d.device || {};
      const pr = d.params || {};
      if (els.trainEpochs) els.trainEpochs.value = pr.epochs;
      if (els.trainBatchSize) els.trainBatchSize.value = pr.batch_size;
      if (els.trainLr) els.trainLr.value = pr.lr;
      if (els.trainValRatio) els.trainValRatio.value = pr.val_ratio;
      if (els.trainTestRatio) els.trainTestRatio.value = pr.test_ratio;
      if (els.trainPretrained) els.trainPretrained.value = d.pretrained || '';
      const box = els.trainRecommend;
      if (!box) return;
      box.textContent = '';
      const chip = (k, v, cls) => {
        const el = document.createElement('span');
        el.className = 'rec-chip' + (cls ? ' ' + cls : '');
        const kk = document.createElement('span'); kk.className = 'k'; kk.textContent = k;
        const vv = document.createElement('b'); vv.textContent = v;
        el.append(kk, vv);
        box.appendChild(el);
      };
      const devText = dev.paddle_cuda
        ? `${dev.name || 'NVIDIA'}${dev.vram_gb ? ' · ' + dev.vram_gb + ' GB 显存' : ''}（GPU）`
        : (dev.cuda ? `${dev.name || 'NVIDIA'}（硬件有卡，但当前 paddle 为 CPU 版 → 按 CPU 训练）`
          : '未检测到 NVIDIA 显卡（按 CPU 推荐）');
      chip('设备', devText, dev.paddle_cuda ? 'good' : 'warn');
      chip('数据', `${d.samples || 0} 样本 · ${d.batches || 0} 个批次`, '');
      chip('推荐参数', `${pr.epochs} epochs · batch ${pr.batch_size} · lr ${pr.lr} · 验证/测试 ${Math.round((pr.val_ratio || 0) * 100)}%`, '');
      if (d.pretrained) chip('预训练模型（自动读取）', d.pretrained, 'good');
      else chip('预训练模型', '未找到（将随机初始化，不建议）', 'warn');
      if (!d.pretrained) {
        showViewAlert(els.trainError, els.trainMessage,
          '未找到 rec 预训练权重：请把 PaddleOCR 的 PP-OCRv4 rec 预训练权重（best_accuracy.pdparams）放到 runs/pretrained/ 下，再点刷新。', 'warn');
      }
    } catch (_) { /* 推荐失败不挡训练 */ }
  }
  async function loadTrainJobs() {
    try {
      const p = await api('/api/train/jobs');
      trainState.jobs = (p.data && p.data.jobs) || [];
      renderTrainJobs();
      if (trainState.selected) await refreshTrainJobDetail();
    } catch (err) {
      showViewAlert(els.trainError, els.trainMessage, '加载训练任务失败：' + formatApiError(err), 'error');
    }
  }
  function renderTrainJobs() {
    els.trainJobs.textContent = '';
    if (!trainState.jobs.length) {
      const d = document.createElement('div');
      d.className = 'train-empty';
      d.textContent = '还没有训练任务。设置好参数后点「开始训练」。';
      els.trainJobs.appendChild(d);
      return;
    }
    for (const j of trainState.jobs) {
      const item = document.createElement('div');
      item.className = 'train-job-item' + (j.id === trainState.selected ? ' selected' : '');
      const main = document.createElement('button');
      main.type = 'button';
      main.className = 'job-main';
      const st = document.createElement('span');
      st.className = 'train-status ' + (j.status || '');
      st.textContent = TRAIN_STATUS_LABEL[j.status] || j.status || '';
      const nm = document.createElement('span');
      nm.className = 'job-name';
      nm.textContent = j.name || j.id;
      const sub = document.createElement('span');
      sub.className = 'job-sub';
      sub.textContent = '开始 ' + fmtTrainTime(j.started_at || j.created_at)
        + (j.params && j.params.epochs ? ` · ${j.params.epochs}ep` : '');
      main.append(st, nm, sub);
      main.addEventListener('click', () => { trainState.selected = j.id; renderTrainJobs(); refreshTrainJobDetail(); });
      item.appendChild(main);
      const ops = document.createElement('div');
      ops.className = 'job-ops';
      const active = j.status === 'queued' || j.status === 'running';
      const op = (text, title, fn) => {
        const b = document.createElement('button');
        b.type = 'button'; b.textContent = text; b.title = title;
        b.addEventListener('click', (e) => { e.stopPropagation(); fn(); });
        ops.appendChild(b);
      };
      op('改名', '重命名', () => renameTrainJob(j));
      if (!active) op('启动', '启动此任务', () => startExistingTrainJob(j));
      if (active) op('定时', '定时结束', () => scheduleTrainStop(j));
      if (j.scheduled_stop_at) op('取消定时', '取消定时结束', () => cancelTrainSchedule(j));
      op('删除', '删除任务', () => deleteTrainJob(j));
      item.appendChild(ops);
      els.trainJobs.appendChild(item);
    }
  }
  async function trainJobAction(j, action, body, okMsg) {
    try {
      const p = await api(`/api/train/jobs/${encodeURIComponent(j.id)}/${action}`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body || {}),
      });
      const d = p.data || {};
      showViewAlert(els.trainError, els.trainMessage, d.message && !d.ok ? d.message : okMsg, d.ok === false ? 'warn' : 'ok');
      await loadTrainJobs();
      if (trainState.selected === j.id) await refreshTrainJobDetail();
    } catch (err) {
      showViewAlert(els.trainError, els.trainMessage, `${okMsg}失败：${formatApiError(err)}`, 'error');
    }
  }
  function renameTrainJob(j) {
    const name = window.prompt('新的任务名称：', j.name || j.id);
    if (!name || !name.trim() || name.trim() === j.name) return;
    trainJobAction(j, 'rename', { name: name.trim() }, '已重命名');
  }
  function deleteTrainJob(j) {
    if (!window.confirm(`确认删除训练任务「${j.name || j.id}」？此操作不可撤销。`)) return;
    const delModel = window.confirm('是否同时删除该任务的模型产物目录？\n确定 = 同时删除，取消 = 仅删除任务记录');
    trainJobAction(j, 'delete', { delete_model: delModel }, '已删除任务');
  }
  function startExistingTrainJob(j) {
    trainJobAction(j, 'start', {}, '已重新启动任务');
  }
  function scheduleTrainStop(j) {
    const v = window.prompt('多少分钟后自动结束训练？', '20');
    if (!v) return;
    const mins = Number(v);
    if (!Number.isFinite(mins) || mins <= 0) { window.alert('请输入正数分钟'); return; }
    trainJobAction(j, 'schedule-stop', { after_minutes: mins }, `已设置 ${mins} 分钟后自动结束`);
  }
  function cancelTrainSchedule(j) {
    trainJobAction(j, 'cancel-schedule', {}, '已取消定时结束');
  }
  async function refreshTrainJobDetail() {
    if (!trainState.selected) { showEl(els.trainJobDetail, false); return; }
    try {
      const p = await api('/api/train/jobs/' + encodeURIComponent(trainState.selected));
      const j = p.data || {};
      showEl(els.trainJobDetail, true);
      els.trainJobTitle.textContent = (j.name || j.id) + ' ';
      const sched = j.scheduled_stop_at ? ` · 定时结束 ${fmtTrainTime(j.scheduled_stop_at)}` : '';
      els.trainJobMeta.textContent = `${TRAIN_STATUS_LABEL[j.status] || j.status || ''} · ${j.id} · ${j.message || ''}${sched}`;
      els.trainJobLog.textContent = j.log_tail || '(暂无日志)';
      els.trainJobLog.scrollTop = els.trainJobLog.scrollHeight;
      els.trainJobStopBtn.classList.toggle('hidden', !(j.status === 'queued' || j.status === 'running'));
      trainState.detailJob = j;
      if (els.trainAdvice) {
        const showAdv = Boolean(j.status === 'done' && j.advice && j.advice.text);
        showEl(els.trainAdvice, showAdv);
        if (showAdv) {
          els.trainAdviceText.textContent = j.advice.text;
          const hasNext = Boolean(j.advice.params && Object.keys(j.advice.params).length);
          showEl(els.trainAdviceBtn, hasNext);
        }
      }
      const idx = trainState.jobs.findIndex((x) => x.id === j.id);
      if (idx >= 0) trainState.jobs[idx].status = j.status;
    } catch (err) {
      showViewAlert(els.trainError, els.trainMessage, '读取任务失败：' + formatApiError(err), 'error');
    }
  }
  async function loadTrainModels() {
    try {
      const p = await api('/api/train/models');
      const ms = (p.data && p.data.models) || [];
      els.trainModels.textContent = '';
      if (!ms.length) {
        const d = document.createElement('div');
        d.className = 'train-empty';
        d.textContent = '还没有训练产物。';
        els.trainModels.appendChild(d);
        return;
      }
      for (const m of ms) {
        const row = document.createElement('div');
        row.className = 'train-model-row';
        const a = document.createElement('strong');
        a.textContent = (m.version ? m.version + ' · ' : '') + (m.name || m.id);
        const b = document.createElement('span');
        b.className = 'mono';
        b.textContent = m.inference_dir || '';
        const c = document.createElement('span');
        c.className = 'muted small-note';
        const acc = (typeof m.best_accuracy === 'number') ? m.best_accuracy : null;
        c.textContent = `${m.samples || 0} 样本 · best acc ${acc === null ? '?' : (acc * 100).toFixed(1) + '%'} · ${fmtTrainTime(m.created_at)}`;
        row.append(a, c, b);
        if (acc !== null && acc < 0.7) {
          const tag = document.createElement('span');
          tag.className = 'rec-tag bad';
          tag.textContent = '准确率偏低';
          row.append(tag);
        }
        if (m.ready === false) {
          const warn = document.createElement('span');
          warn.className = 'muted small-note';
          warn.style.color = 'var(--red)';
          warn.textContent = '权重缺失（仅记录）';
          row.append(warn);
        }
        els.trainModels.appendChild(row);
      }
    } catch (_) { /* ignore */ }
  }
  async function reexportModel(id, btn) {
    if (!id || (btn && btn.disabled)) return;
    if (btn) btn.disabled = true;
    setWait(`准备导出 ${id}…`, 0, true);
    showViewAlert(els.trainError, els.trainMessage, `正在重新导出 ${id} 的 inference 模型…`, 'info');
    try {
      const p = await api('/api/train/models/' + encodeURIComponent(id) + '/export-job', {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}',
      });
      const eid = p.data && p.data.job_id;
      let finished = null;
      for (let i = 0; i < 240; i++) {
        await new Promise((r) => setTimeout(r, 500));
        const q = (await api('/api/train/export-jobs/' + encodeURIComponent(eid))).data || {};
        const pct = Number(q.pct) || 0;
        setWait(`导出 ${id} · ${q.stage || '进行中'} ${pct}%`, pct, true);
        if (q.status === 'done') { finished = q; break; }
        if (q.status === 'error') throw new Error(q.message || '导出失败');
      }
      if (!finished) throw new Error('导出超时');
      showViewAlert(els.trainError, els.trainMessage, '已重新导出模型：' + id, 'ok');
      await loadTrainModels();
    } catch (err) {
      showViewAlert(els.trainError, els.trainMessage, '重新导出失败：' + formatApiError(err), 'error');
    } finally {
      setWait('');
      if (btn) btn.disabled = false;
    }
  }
  async function startTrainJob() {
    if (!els.trainStartBtn || els.trainStartBtn.disabled) return;
    const body = {
      name: (els.trainName.value || '').trim(),
      epochs: Number(els.trainEpochs.value || 30),
      val_ratio: Number(els.trainValRatio.value || 0.1),
      test_ratio: Number(els.trainTestRatio.value || 0.1),
      batch_size: Number(els.trainBatchSize.value || 32),
      lr: Number(els.trainLr.value || 0.0005),
      pretrained_model: (els.trainPretrained.value || '').trim(),
    };
    els.trainStartBtn.disabled = true;
    showViewAlert(els.trainError, els.trainMessage, '正在创建训练任务…', 'info');
    try {
      const p = await api('/api/train/jobs', {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
      });
      const j = p.data && p.data.job;
      showViewAlert(els.trainError, els.trainMessage, `已创建训练任务：${j && j.id}。训练在后台子进程里跑，可以关页面。`, 'ok');
      if (j) trainState.selected = j.id;
      await loadTrainJobs();
      await refreshTrainJobDetail();
      scheduleTrainPoll();
    } catch (err) {
      showViewAlert(els.trainError, els.trainMessage, '创建任务失败：' + formatApiError(err), 'error');
    } finally {
      els.trainStartBtn.disabled = false;
    }
  }
  function scheduleTrainPoll() {
    if (trainState.timer) clearInterval(trainState.timer);
    trainState.timer = setInterval(async () => {
      if (state.view !== 'train') return;
      const active = trainState.jobs.some((j) => j.status === 'queued' || j.status === 'running');
      if (!active) return;
      try {
        const p = await api('/api/train/jobs');
        trainState.jobs = (p.data && p.data.jobs) || [];
        renderTrainJobs();
        if (trainState.selected) await refreshTrainJobDetail();
        if (!trainState.jobs.some((j) => j.status === 'queued' || j.status === 'running')) {
          await loadTrainModels();
          await loadTrainOverview();
        }
      } catch (_) { /* ignore */ }
    }, 3000);
  }
  if (els.trainStartBtn) els.trainStartBtn.addEventListener('click', startTrainJob);
  if (els.trainRefreshBtn) els.trainRefreshBtn.addEventListener('click', loadTrainView);
  if (els.trainJobStopBtn) els.trainJobStopBtn.addEventListener('click', async () => {
    if (!trainState.selected) return;
    if (!window.confirm('停止当前训练任务？')) return;
    try {
      await api('/api/train/jobs/' + encodeURIComponent(trainState.selected) + '/stop', {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}',
      });
      await loadTrainJobs();
      await refreshTrainJobDetail();
    } catch (err) {
      showViewAlert(els.trainError, els.trainMessage, '停止失败：' + formatApiError(err), 'error');
    }
  });
  const navTrain = document.getElementById('navTrainBtn');
  if (navTrain) navTrain.addEventListener('click', () => switchView('train'));

  // ------------------------------------------------------------------
  // 识别页（试识别）：用指定模型跑一张表，逐行逐格看结果
  // ------------------------------------------------------------------
  async function loadOcrView() {
    showViewAlert(els.ocrError, els.ocrMessage, '');
    try {
      const p = await api('/api/ocr/models');
      const models = (p.data && p.data.models) || [];
      els.ocrModel.textContent = '';
      for (const m of models) {
        const opt = document.createElement('option');
        opt.value = m.id;
        opt.textContent = m.ready ? m.name : `${m.name}（${m.note || '不可用'}）`;
        if (!m.ready) opt.disabled = true;
        els.ocrModel.appendChild(opt);
      }
    } catch (err) {
      showViewAlert(els.ocrError, els.ocrMessage, '加载模型列表失败：' + formatApiError(err), 'error');
    }
  }
  async function runOcrTest() {
    const f = (els.ocrFile.files || [])[0];
    if (!f) { showViewAlert(els.ocrError, els.ocrMessage, '请先选择一张 .jpg 表照片', 'warn'); return; }
    if (!els.ocrStartBtn || els.ocrStartBtn.disabled) return;
    els.ocrStartBtn.disabled = true;
    els.ocrSummary.textContent = '';
    els.ocrTableWrap.textContent = '';
    showViewAlert(els.ocrError, els.ocrMessage, '');
    els.ocrStatus.textContent = '读取图片…';
    if (els.ocrProgress) showEl(els.ocrProgress, true);
    if (els.ocrProgressText) els.ocrProgressText.textContent = '读取图片…';
    if (els.ocrProgressPct) els.ocrProgressPct.textContent = '';
    try {
      const b64 = await fileToBase64(f);
      els.ocrStatus.textContent = '提交识别任务…';
      if (els.ocrProgressText) els.ocrProgressText.textContent = '提交识别任务…';
      const p = await api('/api/ocr/test', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ category: els.ocrCategory.value, name: f.name, data_b64: b64, model: els.ocrModel.value }),
      });
      const jobId = p.data && p.data.job && p.data.job.id;
      if (!jobId) throw new Error('服务端未返回 job id');
      await pollOcrTest(jobId);
    } catch (err) {
      showViewAlert(els.ocrError, els.ocrMessage, '识别失败：' + formatApiError(err), 'error');
      els.ocrStatus.textContent = '';
    } finally {
      if (els.ocrProgress) showEl(els.ocrProgress, false);
      els.ocrStartBtn.disabled = false;
    }
  }
  async function pollOcrTest(jobId) {
    const t0 = Date.now();
    for (;;) {
      let d;
      try {
        const p = await api('/api/ocr/test/' + encodeURIComponent(jobId));
        d = p.data || {};
      } catch (err) {
        els.ocrStatus.textContent = '查询任务失败：' + formatApiError(err);
        return;
      }
      const sec = Math.round((Date.now() - t0) / 1000);
      els.ocrStatus.textContent = `${d.message || '识别中…'} · 已用时 ${sec}s`;
      if (els.ocrProgressText) els.ocrProgressText.textContent = `${d.message || '识别中…'} · 已用时 ${sec}s`;
      if (d.status === 'done') {
        els.ocrStatus.textContent = '';
        if (els.ocrProgress) showEl(els.ocrProgress, false);
        renderOcrResult(d.result || {});
        return;
      }
      if (d.status === 'error') {
        showViewAlert(els.ocrError, els.ocrMessage, d.message || d.error || '识别失败', 'error');
        els.ocrStatus.textContent = '';
        if (els.ocrProgress) showEl(els.ocrProgress, false);
        return;
      }
      await new Promise((r) => setTimeout(r, 800));
    }
  }
  function renderOcrResult(res) {
    const cols = res.columns || [];
    const rows = res.rows || [];
    const sm = res.summary || {};
    els.ocrSummary.textContent = `模型 ${res.model || 'baseline'} · ${sm.records ?? 0} 格 / ${sm.rows ?? 0} 行 · 平均置信度 ${sm.avg_conf ?? '—'} · 用时 ${sm.elapsed ?? '—'}s`;
    const wrap = els.ocrTableWrap;
    wrap.textContent = '';
    const table = document.createElement('table');
    table.className = 'ocr-table';
    const thead = document.createElement('thead');
    const trh = document.createElement('tr');
    const th0 = document.createElement('th');
    th0.textContent = '行';
    trh.appendChild(th0);
    for (const c of cols) {
      const th = document.createElement('th');
      th.textContent = c;
      trh.appendChild(th);
    }
    thead.appendChild(trh);
    table.appendChild(thead);
    const tb = document.createElement('tbody');
    for (const row of rows) {
      const tr = document.createElement('tr');
      const rh = document.createElement('td');
      rh.className = 'rowhdr';
      rh.textContent = String(row.grid_row);
      tr.appendChild(rh);
      for (const c of cols) {
        const td = document.createElement('td');
        const cell = (row.cells || {})[c];
        if (!cell || !String(cell.text || '').trim()) {
          td.className = 'ocr-cell-empty';
          td.textContent = '—';
        } else {
          const conf = cell.confidence;
          if (typeof conf === 'number' && conf < 0.7) td.classList.add('ocr-cell-low');
          const st = document.createElement('span');
          st.className = 'ocr-cell-text';
          st.textContent = cell.text;
          td.appendChild(st);
          if (typeof conf === 'number') {
            const sc = document.createElement('span');
            sc.className = 'ocr-cell-conf';
            sc.textContent = conf.toFixed(2);
            td.appendChild(sc);
          }
        }
        tr.appendChild(td);
      }
      tb.appendChild(tr);
    }
    table.appendChild(tb);
    wrap.appendChild(table);
  }
  if (els.ocrStartBtn) els.ocrStartBtn.addEventListener('click', runOcrTest);
  if (els.ocrFile) els.ocrFile.addEventListener('change', () => {
    const f = (els.ocrFile.files || [])[0];
    if (!f) return;
    const g = guessCategoryByName(f.name);
    if (g && els.ocrCategory && els.ocrCategory.value !== g) els.ocrCategory.value = g;
  });
  if (els.trainAdviceBtn) els.trainAdviceBtn.addEventListener('click', () => {
    const j = trainState.detailJob;
    if (!j) return;
    const pr = j.params || {};
    const adv = (j.advice && j.advice.params) || {};
    if (els.trainEpochs && adv.epochs) els.trainEpochs.value = adv.epochs;
    if (els.trainLr && adv.lr) els.trainLr.value = adv.lr;
    if (els.trainBatchSize && pr.batch_size) els.trainBatchSize.value = pr.batch_size;
    if (els.trainValRatio && pr.val_ratio !== undefined) els.trainValRatio.value = pr.val_ratio;
    if (els.trainTestRatio && pr.test_ratio !== undefined) els.trainTestRatio.value = pr.test_ratio;
    if (els.trainPretrained) els.trainPretrained.value = pr.pretrained_model || '';
    if (els.trainName) els.trainName.value = (j.name || '') + ' · 下一轮';
    startTrainJob();
  });
  const navOcr = document.getElementById('navOcrBtn');
  if (navOcr) navOcr.addEventListener('click', () => switchView('ocr'));


  // ------------------------------------------------------------------
  // boot
  // ------------------------------------------------------------------
  // 深链：#batch=<batch_id>&record=<record_id> → 直接打开该批次并定位到该格
  // （审计清单「复核入口」列即用这个格式，便于逐格人工复核）
  async function applyDeepLink() {
    const raw = (location.hash || '').replace(/^#/, '');
    if (!raw) return;
    let params;
    try { params = new URLSearchParams(raw); } catch (_) { return; }
    const batchId = params.get('batch');
    const recordId = params.get('record');
    if (!batchId) return;
    await loadBatches();
    await openBatch(batchId, { status: 'all', focusRecordId: recordId });
  }
  applyDeepLink().catch(() => { /* 深链失败不阻塞主流程 */ });
  loadBatches();
})();
