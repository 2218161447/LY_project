"use strict";

const state = {
  page: ["dashboard", "workspaces", "imports", "data", "reports", "designer", "dictionary"].includes(location.hash.slice(1)) ? location.hash.slice(1) : "dashboard",
  databases: [],
  tables: [],
  databaseName: localStorage.getItem("databaseName") || null,
  workspaceId: Number(localStorage.getItem("workspaceId")) || null,
  selectedTableName: null,
  selectedTableFields: [],
  dictionaryTypes: [],
  pendingDelete: null,
  batches: [],
  models: [],
  templates: [],
  inspectedBatch: null,
  importTargetTable: "",
  importUploadMode: "file",
  dictionary: {
    loaded: false,
    loading: false,
    summary: null,
    structures: [],
    types: [],
    mode: "structures",
    search: "",
    selectedStructure: null,
    structureDetail: null,
    selectedType: null,
    typeDetail: null,
  },
  browser: { batchId: null, batch: null, layerId: null, fields: [], selected: [], filters: [], page: 1, data: null },
  report: {
    templateId: null,
    templateVersionId: null,
    templateConfig: null,
    tableName: null,
    source: null,
    scopeMode: "table",
    batchIds: new Set(),
    preview: null,
    fields: [],
    filters: [],
    statisticUnit: "",
    binding: null,
    bindingId: null,
    bindingDraftName: "",
    bindings: [],
    browser: null,
  },
  designer: {
    templateId: null,
    baseVersionId: null,
    baseVersion: null,
    tableName: null,
    source: null,
    fields: [],
    code: "",
    name: "",
    title: "",
    rowField: "",
    rowFields: [],
    rowLabels: [],
    rowFilters: [],
    rowLabel: "分类",
    unitLabel: "",
    statisticUnitMode: "manual",
    statisticUnit: "",
    statisticUnitField: "",
    includeTotal: false,
    decimalPlaces: 2,
    filters: [],
    columns: [],
    excel: {},
    sheet: {
      rows: 10,
      columns: 12,
      cells: [],
      merges: [],
      repeat_row: null,
      repeat_end_row: null,
      template_file: null,
      sheet_name: "报表",
      row_heights: {},
      column_widths: {},
      orientation: "landscape",
      zoom: 1,
      selection: { startRow: 1, startColumn: 1, endRow: 1, endColumn: 1 },
    },
  },
  polling: false,
};

const MEASURE_UNITS = [
  { value: "custom", label: "其他/自定义单位", dimension: null, toBase: null, baseLabel: "自定义基础单位" },
  { value: "square_meter", label: "平方米（㎡）", dimension: "area", toBase: 1, baseLabel: "平方米" },
  { value: "hectare", label: "公顷", dimension: "area", toBase: 10000, baseLabel: "平方米" },
  { value: "mu", label: "亩", dimension: "area", toBase: 666.6666666666666, baseLabel: "平方米" },
  { value: "hundred_hectare", label: "百公顷", dimension: "area", toBase: 1000000, baseLabel: "平方米" },
  { value: "cubic_meter", label: "立方米（m³）", dimension: "volume", toBase: 1, baseLabel: "立方米" },
  { value: "hundred_cubic_meter", label: "百立方米", dimension: "volume", toBase: 100, baseLabel: "立方米" },
  { value: "stem", label: "株", dimension: "count", toBase: 1, baseLabel: "株" },
  { value: "ten_thousand_stem", label: "万株", dimension: "count", toBase: 10000, baseLabel: "株" },
  { value: "ratio", label: "比率（0～1）", dimension: "ratio", toBase: 1, baseLabel: "比率" },
  { value: "percent", label: "百分比（%）", dimension: "ratio", toBase: 0.01, baseLabel: "比率" },
];

const MEASURE_UNIT_MAP = new Map(MEASURE_UNITS.map((item) => [item.value, item]));

function measureUnitDefinition(value) {
  return MEASURE_UNIT_MAP.get(value || "custom") || MEASURE_UNIT_MAP.get("custom");
}

function measureUnitOptions(selected) {
  return MEASURE_UNITS.map((item) => `<option value="${item.value}" ${item.value === (selected || "custom") ? "selected" : ""}>${item.label}</option>`).join("");
}

function measureUnitDisplay(value, customLabel = "") {
  const definition = measureUnitDefinition(value);
  return definition.value === "custom" ? (customLabel || "自定义单位") : definition.label;
}

function ratioUnitOptions(selected) {
  return MEASURE_UNITS
    .filter((item) => ["custom", "ratio", "percent"].includes(item.value))
    .map((item) => `<option value="${item.value}" ${item.value === (selected || "custom") ? "selected" : ""}>${item.label}</option>`)
    .join("");
}

function measureSourceFactor(source) {
  const definition = measureUnitDefinition(source.unit);
  return definition.toBase ?? Number(source.factor ?? 1);
}

function measureOutputFactor(column) {
  const definition = measureUnitDefinition(column.output_unit);
  return definition.toBase ? 1 / definition.toBase : Number(column.factor ?? 1);
}

function measureUnitCompatibilityWarning(column) {
  if (!column || column.kind !== "measure" || column.aggregation === "count") return "";
  const sourceDimensions = new Set(
    effectiveMeasureSources(column)
      .map((source) => measureUnitDefinition(source.unit).dimension)
      .filter(Boolean),
  );
  if (sourceDimensions.size > 1) return "数值来源混用了面积、蓄积或株数单位，不能放在同一个结果格中。";
  const outputDimension = measureUnitDefinition(column.output_unit).dimension;
  if (sourceDimensions.size && outputDimension && !sourceDimensions.has(outputDimension)) {
    return "输出单位与数值来源不是同一类型，请重新选择。";
  }
  return "";
}

const pageContent = document.getElementById("pageContent");
const globalStatus = document.getElementById("globalStatus");
const serviceStatus = document.getElementById("serviceStatus");
const toastRegion = document.getElementById("toastRegion");

function escapeHtml(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#039;");
}

function formatDate(value) {
  if (!value) return "-";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? escapeHtml(value) : date.toLocaleString("zh-CN", { hour12: false });
}

function formatNumber(value) {
  return new Intl.NumberFormat("zh-CN").format(Number(value || 0));
}

function databaseRowCount(database) {
  return Number(database?.row_count ?? database?.approximate_rows ?? 0);
}

function tableRowCount(table) {
  return Number(table?.row_count ?? table?.approximate_rows ?? 0);
}

function formatBytes(value) {
  const bytes = Number(value || 0);
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 ** 2) return `${(bytes / 1024).toFixed(1)} KB`;
  if (bytes < 1024 ** 3) return `${(bytes / 1024 ** 2).toFixed(1)} MB`;
  return `${(bytes / 1024 ** 3).toFixed(2)} GB`;
}

function displayDictionaryValue(value, labels = {}) {
  const raw = String(value ?? "");
  const label = labels?.[raw];
  return label && label !== raw ? `${label}（${raw}）` : raw;
}

function toast(message, type = "success") {
  const item = document.createElement("div");
  item.className = `toast ${type}`;
  item.textContent = message;
  toastRegion.appendChild(item);
  window.setTimeout(() => item.remove(), 4200);
}

async function api(path, options = {}) {
  const config = { ...options, headers: { ...(options.headers || {}) } };
  if (config.body && !(config.body instanceof FormData) && typeof config.body !== "string") {
    config.headers["Content-Type"] = "application/json";
    config.body = JSON.stringify(config.body);
  }
  const response = await fetch(path, config);
  if (!response.ok) {
    let message = `请求失败 (${response.status})`;
    try {
      const data = await response.json();
      message = data.detail || message;
    } catch (_) {
      message = response.statusText || message;
    }
    throw new Error(message);
  }
  if (response.status === 204) return null;
  return response.json();
}

function currentDatabase() {
  return state.databases.find((item) => item.database_name === state.databaseName) || null;
}

function currentWorkspace() {
  const database = currentDatabase();
  if (!database?.workspace_id) return null;
  return {
    id: database.workspace_id,
    name: database.display_name || database.database_name,
    description: database.description,
    database_name: database.database_name,
    database_managed: database.database_managed,
  };
}

function statusBadge(status) {
  const labels = {
    uploaded: "已上传",
    inspected: "已检查",
    mapping_required: "待映射",
    ready: "待导入",
    queued: "排队中",
    importing: "导入中",
    completed: "已完成",
    completed_with_errors: "部分成功",
    failed: "失败",
    deleted: "已隐藏",
    purged: "已清除",
  };
  const tone = ["completed", "ready"].includes(status)
    ? "success"
    : ["failed", "deleted", "purged"].includes(status)
      ? "danger"
      : ["mapping_required", "completed_with_errors"].includes(status)
        ? "warning"
        : "info";
  return `<span class="badge ${tone}">${escapeHtml(labels[status] || status)}</span>`;
}

function requireWorkspace() {
  if (currentWorkspace()) return true;
  pageContent.innerHTML = `
    <div class="page-header"><div><h1>尚未选择数据库</h1><p>数据导入、浏览和报表都在当前数据库范围内运行。</p></div></div>
    <div class="empty-state"><div><strong>先建立或选择数据库</strong><button class="button primary" data-action="new-database">新建数据库</button></div></div>`;
  return false;
}

async function loadBaseData() {
  globalStatus.textContent = "正在同步";
  const [databases, models, templates] = await Promise.all([
    api("/api/databases"),
    api("/api/data-models"),
    api("/api/report-templates"),
  ]);
  state.databases = databases;
  state.models = models;
  state.templates = templates;
  if (!state.databases.some((item) => item.database_name === state.databaseName)) {
    const previous = state.databases.find((item) => Number(item.workspace_id) === state.workspaceId);
    state.databaseName = previous?.database_name || state.databases[0]?.database_name || null;
  }
  if (state.databaseName) {
    await activateDatabase(state.databaseName, false);
  } else {
    state.workspaceId = null;
    state.batches = [];
    state.tables = [];
  }
  renderDatabaseSelect();
  globalStatus.textContent = "已同步";
  serviceStatus.textContent = "运行中";
}

async function activateDatabase(databaseName, reset = true) {
  const database = state.databases.find((item) => item.database_name === databaseName);
  if (!database) throw new Error(`数据库不存在：${databaseName}`);
  if (!database.workspace_id) {
    const workspace = await api(`/api/databases/${encodeURIComponent(databaseName)}/register`, {
      method: "POST",
      body: {},
    });
    database.workspace_id = workspace.id;
    database.display_name = workspace.name || database.display_name;
    database.description = workspace.description;
    database.bound = true;
  }
  state.databaseName = databaseName;
  state.workspaceId = Number(database.workspace_id);
  localStorage.setItem("databaseName", databaseName);
  localStorage.setItem("workspaceId", String(state.workspaceId));
  await Promise.all([loadBatches(), loadTables()]);
  if (reset) resetScopedState();
}

async function loadBatches() {
  state.batches = state.workspaceId
    ? await api(`/api/workspaces/${state.workspaceId}/batches`)
    : [];
}

async function loadTables() {
  state.tables = state.databaseName
    ? await api(`/api/databases/${encodeURIComponent(state.databaseName)}/tables`)
    : [];
}

function renderDatabaseSelect() {
  // SQLite 单机版只有一个本地数据集，无需提供数据库切换界面。
}

function navigate(page) {
  state.page = page;
  if (location.hash !== `#${page}`) history.replaceState(null, "", `#${page}`);
  const navigationPage = page === "data" ? "workspaces" : page === "designer" ? "reports" : page;
  document.querySelectorAll(".nav-item").forEach((item) => item.classList.toggle("active", item.dataset.page === navigationPage));
  document.getElementById("sidebar").classList.remove("open");
  renderPage();
  pageContent.focus();
}

function renderPage() {
  document.body.dataset.page = state.page;
  const renderers = {
    dashboard: renderDashboard,
    workspaces: renderWorkspaces,
    imports: renderImports,
    data: renderData,
    reports: renderReports,
    designer: renderDesigner,
    dictionary: renderDictionary,
  };
  (renderers[state.page] || renderDashboard)();
}

function renderDashboard() {
  if (!requireWorkspace()) return;
  const workspace = currentWorkspace();
  const database = currentDatabase();
  const completed = state.batches.filter((item) => ["completed", "completed_with_errors"].includes(item.status));
  const importing = state.batches.filter((item) => ["queued", "importing"].includes(item.status));
  pageContent.innerHTML = `
    <div class="page-header">
      <div><h1>${escapeHtml(workspace.name)}</h1><p>SQLite 本地数据集：${escapeHtml(workspace.database_name)}${database.description ? ` · ${escapeHtml(database.description)}` : ""}</p></div>
      <div class="page-actions"><button class="button primary" data-page-link="imports">导入数据</button></div>
    </div>
    <div class="stats-grid compact-stats">
      <div class="stat-card"><span class="label">成功导入次数</span><strong>${completed.length}</strong><div class="note">${importing.length ? `${importing.length} 个正在处理` : "不包含失败任务"}</div></div>
      <div class="stat-card"><span class="label">数据库记录数</span><strong>${formatNumber(databaseRowCount(database))}</strong><div class="note">${database.row_count_exact ? "按业务表实时统计" : "本地数据统计"}</div></div>
      <div class="stat-card"><span class="label">数据表数量</span><strong>${formatNumber(database.table_count)}</strong><div class="note">当前数据库中的业务表</div></div>
    </div>
    <section class="section">
      <div class="section-header"><h2>最近导入</h2><button class="button secondary small" data-page-link="imports">查看全部</button></div>
      <div class="section-body">${renderBatchTable(state.batches.slice(0, 8), false)}</div>
    </section>`;
}

function renderBatchTable(batches, actions = true) {
  if (!batches.length) return '<div class="empty-state"><div><strong>还没有导入数据</strong>上传第一个空间数据或属性表后，批次会显示在这里。</div></div>';
  return `<div class="table-wrap"><table><thead><tr><th>导入记录</th><th>状态</th><th class="number">导入/总数</th><th>完成时间</th>${actions ? "<th>操作</th>" : ""}</tr></thead><tbody>
    ${batches.map((item) => {
      const percent = item.total_features ? Math.min(100, Math.round(Number(item.imported_features) / Number(item.total_features) * 100)) : 0;
      const busy = ["queued", "importing"].includes(item.status);
      const actionButtons = busy ? '<span class="field-help">正在处理</span>' : `<button class="button danger small" data-action="purge-batch" data-id="${item.id}" data-name="${escapeHtml(item.name)}">删除数据</button>`;
      return `<tr><td><strong>${escapeHtml(item.name)}</strong><br><span class="field-help">${escapeHtml(item.source_file_name)}</span></td><td>${statusBadge(item.status)}${busy ? `<div class="progress"><span style="width:${percent}%"></span></div>` : ""}</td><td class="number">${formatNumber(item.imported_features)} / ${formatNumber(item.total_features)}</td><td>${formatDate(item.completed_at)}</td>${actions ? `<td><div class="actions-cell">${actionButtons}</div></td>` : ""}</tr>`;
    }).join("")}</tbody></table></div>`;
}

async function loadDictionaryCatalog() {
  const workspace = state.dictionary;
  if (workspace.loading) return;
  workspace.loading = true;
  try {
    const [summary, structures, types] = await Promise.all([
      api("/api/dictionaries/summary"),
      api("/api/dictionaries/structures"),
      api("/api/dictionaries/types"),
    ]);
    workspace.summary = summary;
    workspace.structures = structures;
    workspace.types = types;
    workspace.loaded = true;
    if (!workspace.selectedStructure && structures.length) {
      workspace.selectedStructure = structures[0].table_name;
      workspace.structureDetail = await api(`/api/dictionaries/structures/${encodeURIComponent(workspace.selectedStructure)}/fields`);
    }
    if (!workspace.selectedType && types.length) {
      workspace.selectedType = types[0].dict_type;
      workspace.typeDetail = await api(`/api/dictionaries/types/${encodeURIComponent(workspace.selectedType)}`);
    }
  } catch (error) {
    workspace.summary = { available: false, detail: error.message };
    workspace.loaded = true;
    toast(error.message, "error");
  } finally {
    workspace.loading = false;
    if (state.page === "dictionary") renderDictionary();
  }
}

async function refreshDictionaryCatalog({ structureName, dictType } = {}) {
  const workspace = state.dictionary;
  const previousStructure = structureName === undefined ? workspace.selectedStructure : structureName;
  const previousType = dictType === undefined ? workspace.selectedType : dictType;
  const [summary, structures, types] = await Promise.all([
    api("/api/dictionaries/summary"),
    api("/api/dictionaries/structures"),
    api("/api/dictionaries/types"),
  ]);
  workspace.summary = summary;
  workspace.structures = structures;
  workspace.types = types;
  workspace.selectedStructure = structures.some((item) => item.table_name === previousStructure)
    ? previousStructure
    : structures[0]?.table_name || null;
  workspace.selectedType = types.some((item) => item.dict_type === previousType)
    ? previousType
    : types[0]?.dict_type || null;
  workspace.structureDetail = workspace.selectedStructure
    ? await api(`/api/dictionaries/structures/${encodeURIComponent(workspace.selectedStructure)}/fields`)
    : null;
  workspace.typeDetail = workspace.selectedType
    ? await api(`/api/dictionaries/types/${encodeURIComponent(workspace.selectedType)}`)
    : null;
  workspace.loaded = true;
  if (state.page === "dictionary") renderDictionary();
}

async function selectDictionaryStructure(tableName) {
  const workspace = state.dictionary;
  workspace.selectedStructure = tableName;
  workspace.structureDetail = null;
  updateDictionarySelection("select-dictionary-structure", tableName);
  renderDictionaryDetailOnly();
  workspace.structureDetail = await api(`/api/dictionaries/structures/${encodeURIComponent(tableName)}/fields`);
  if (state.page === "dictionary" && workspace.selectedStructure === tableName) {
    renderDictionaryDetailOnly();
  }
}

async function selectDictionaryType(dictType) {
  const workspace = state.dictionary;
  workspace.selectedType = dictType;
  workspace.typeDetail = null;
  updateDictionarySelection("select-dictionary-type", dictType);
  renderDictionaryDetailOnly();
  workspace.typeDetail = await api(`/api/dictionaries/types/${encodeURIComponent(dictType)}`);
  if (state.page === "dictionary" && workspace.selectedType === dictType) {
    renderDictionaryDetailOnly();
  }
}

function updateDictionarySelection(action, name) {
  document.querySelectorAll(`[data-action="${action}"]`).forEach((item) => {
    item.classList.toggle("active", item.dataset.name === name);
  });
}

function renderDictionaryDetailOnly() {
  const detail = document.querySelector(".dictionary-detail");
  if (!detail) return;
  detail.innerHTML = state.dictionary.mode === "structures"
    ? renderDictionaryStructureDetail()
    : renderDictionaryTypeDetail();
}

function renderDictionaryStructureDetail() {
  const workspace = state.dictionary;
  const detail = workspace.structureDetail;
  if (!workspace.selectedStructure) return '<div class="empty-state"><div><strong>还没有字段结构</strong>点击“新增字段结构”开始维护。</div></div>';
  if (!detail || detail.table_name !== workspace.selectedStructure) return '<div class="loading">正在读取字段结构</div>';
  const keyword = workspace.search.trim().toLocaleLowerCase("zh-CN");
  const fields = detail.fields.filter((field) => {
    const dictionaries = (field.dictionaries || []).map((item) => `${item.dict_name} ${item.dict_type}`).join(" ");
    return !keyword || `${field.label || ""} ${field.name || ""} ${field.description || ""} ${field.column_type || ""} ${dictionaries}`.toLocaleLowerCase("zh-CN").includes(keyword);
  });
  const rows = fields.map((field) => {
    const dictionaries = (field.dictionaries || []).map((item) => item.dict_name).join("、");
    return `<tr><td class="number">${field.ordinal}</td><td><strong>${escapeHtml(field.label || field.name)}</strong>${field.description ? `<br><span class="field-help">${escapeHtml(field.description)}</span>` : ""}</td><td><code>${escapeHtml(field.name)}</code></td><td>${escapeHtml(field.column_type)}</td><td>${dictionaries ? `<span class="badge success">${escapeHtml(dictionaries)}</span>` : '<span class="field-help">无代码映射</span>'}</td><td><div class="actions-cell"><button class="button secondary small" data-action="edit-dictionary-field" data-name="${escapeHtml(field.name)}">编辑</button><button class="button danger small" data-action="delete-dictionary-field" data-name="${escapeHtml(field.name)}" data-display-name="${escapeHtml(field.label || field.name)}">删除</button></div></td></tr>`;
  }).join("");
  const matchSummary = keyword ? ` · 匹配 ${fields.length} 个` : "";
  return `<div class="dictionary-detail-heading"><div><h2>${escapeHtml(detail.name)}</h2><p>${escapeHtml(detail.table_name)} · ${detail.field_count} 个字段${matchSummary}</p></div><div class="page-actions"><button class="button secondary small" data-action="new-dictionary-field">新增字段</button><button class="button secondary small" data-action="edit-dictionary-structure">编辑结构</button><button class="button danger small" data-action="delete-dictionary-structure">删除结构</button></div></div><div class="dictionary-maintenance-note">这里维护的是系统通用字段标准，不会直接修改已经导入的业务数据表。</div><div class="table-wrap dictionary-table"><table><thead><tr><th class="number">序号</th><th>中文名称与说明</th><th>数据库字段</th><th>数据类型</th><th>代码字典</th><th>操作</th></tr></thead><tbody>${rows || '<tr><td colspan="6">没有符合搜索条件的字段</td></tr>'}</tbody></table></div>`;
}

function renderDictionaryTypeDetail() {
  const workspace = state.dictionary;
  const detail = workspace.typeDetail;
  if (!workspace.selectedType) return '<div class="empty-state"><div><strong>请选择代码字典</strong>查看编号对应的中文含义。</div></div>';
  if (!detail || detail.dict_type !== workspace.selectedType) return '<div class="loading">正在读取代码项目</div>';
  const items = detail.items || [];
  if (detail.kind === "unit") {
    const unitColumns = {
      C2_MANAGE_UNIT: [
        ["source_no", "序号"], ["name", "管理单位名称"], ["admin_region", "所在行政区域"], ["code", "代码"],
      ],
      C3_STATE_FOREST_FARM: [
        ["source_no", "序号"], ["name", "国有林场名称"], ["admin_region", "所在行政区域"], ["unit_type", "单位类型"], ["code", "代码"],
      ],
      C4_NATURE_RESERVE: [
        ["source_no", "序号"], ["unit_type", "保护地类型"], ["name", "保护地名称"], ["admin_region", "所在行政区域"], ["protection_level", "保护区级别"], ["code", "代码"],
      ],
      C5_OTHER_STATE_UNIT: [
        ["source_no", "序号"], ["name", "单位名称"], ["admin_region", "所在行政区域"], ["competent_department", "主管部门"], ["code", "代码"],
      ],
    };
    const columns = unitColumns[detail.dict_type] || [
      ["source_no", "序号"], ["unit_type", "类型"], ["name", "名称"], ["admin_region", "所在行政区域"], ["protection_level", "级别"], ["competent_department", "主管部门"], ["code", "代码"],
    ];
    const headers = columns.map(([, label]) => `<th>${label}</th>`).join("");
    const rows = items.map((item, index) => `<tr>${columns.map(([key]) => {
      const value = key === "source_no" ? (item.source_no || item.sort_no || index + 1) : item[key];
      return `<td class="dictionary-unit-${key}">${key === "code" ? `<code>${escapeHtml(value || "-")}</code>` : escapeHtml(value || "-")}</td>`;
    }).join("")}<td><div class="actions-cell"><button class="button secondary small" data-action="edit-dictionary-item" data-code="${escapeHtml(item.code)}">编辑</button><button class="button danger small" data-action="delete-dictionary-item" data-code="${escapeHtml(item.code)}" data-display-name="${escapeHtml(item.name)}">删除</button></div></td></tr>`).join("");
    return `<div class="dictionary-detail-heading"><div><h2>${escapeHtml(detail.dict_name)}</h2><p>${escapeHtml(detail.dict_type)} · ${detail.item_count} 条完整记录</p></div><div class="page-actions"><button class="button secondary small" data-action="new-dictionary-item">新增记录</button><button class="button secondary small" data-action="edit-dictionary-type">编辑字典</button><button class="button danger small" data-action="delete-dictionary-type">删除字典</button></div></div><div class="dictionary-maintenance-note">单位类字典保留行政区域、类型、级别、主管部门和来源表等完整信息。</div><div class="table-wrap dictionary-table unit-dictionary-table"><table><thead><tr>${headers}<th>操作</th></tr></thead><tbody>${rows || `<tr><td colspan="${columns.length + 1}">没有符合搜索条件的记录</td></tr>`}</tbody></table></div>`;
  }
  const rows = items.map((item) => `<tr><td><code>${escapeHtml(item.code)}</code></td><td><span class="dictionary-level" style="--level:${Number(item.level || 0)}">${escapeHtml(item.name)}</span></td><td>${escapeHtml(item.parent_code || "-")}</td><td>${escapeHtml(item.note || "-")}</td><td><div class="actions-cell"><button class="button secondary small" data-action="edit-dictionary-item" data-code="${escapeHtml(item.code)}">编辑</button><button class="button danger small" data-action="delete-dictionary-item" data-code="${escapeHtml(item.code)}" data-display-name="${escapeHtml(item.name)}">删除</button></div></td></tr>`).join("");
  return `<div class="dictionary-detail-heading"><div><h2>${escapeHtml(detail.dict_name)}</h2><p>${escapeHtml(detail.dict_type)} · ${detail.item_count} 个代码${detail.hierarchical ? " · 包含上下级" : ""}</p></div><div class="page-actions"><button class="button secondary small" data-action="new-dictionary-item">新增代码</button><button class="button secondary small" data-action="edit-dictionary-type">编辑字典</button><button class="button danger small" data-action="delete-dictionary-type">删除字典</button></div></div><div class="dictionary-maintenance-note">代码可以设置上级，形成大类、小类和末级代码；有下级的代码需先调整下级后才能删除。</div><div class="table-wrap dictionary-table"><table><thead><tr><th>代码</th><th>中文含义</th><th>上级代码</th><th>备注</th><th>操作</th></tr></thead><tbody>${rows || '<tr><td colspan="5">没有符合搜索条件的代码</td></tr>'}</tbody></table></div>`;
}

function renderDictionary() {
  const workspace = state.dictionary;
  if (!workspace.loaded) {
    pageContent.innerHTML = '<div class="page-header"><div><h1>数据字典</h1><p>正在读取字段含义和代码编号。</p></div></div><div class="loading">加载字典数据库</div>';
    loadDictionaryCatalog();
    return;
  }
  const summary = workspace.summary || {};
  if (!summary.available) {
    pageContent.innerHTML = `<div class="page-header"><div><h1>数据字典</h1><p>字段与编号的中文解释。</p></div></div><div class="danger-message">无法读取字典数据库 ${escapeHtml(summary.database_name || "ly_db")}：${escapeHtml(summary.detail || "连接失败")}</div>`;
    return;
  }
  const keyword = workspace.search.trim().toLocaleLowerCase("zh-CN");
  const structures = workspace.structures.filter((item) => !keyword || `${item.name} ${item.table_name}`.toLocaleLowerCase("zh-CN").includes(keyword));
  const types = workspace.types.filter((item) => !keyword || `${item.dict_name} ${item.dict_type} ${item.note || ""}`.toLocaleLowerCase("zh-CN").includes(keyword));
  const list = workspace.mode === "structures"
    ? structures.map((item) => `<button class="dictionary-list-item ${item.table_name === workspace.selectedStructure ? "active" : ""}" data-action="select-dictionary-structure" data-name="${escapeHtml(item.table_name)}"><strong>${escapeHtml(item.name)}</strong><span>${escapeHtml(item.table_name)} · ${item.field_count} 字段</span></button>`).join("")
    : types.map((item) => `<button class="dictionary-list-item ${item.dict_type === workspace.selectedType ? "active" : ""}" data-action="select-dictionary-type" data-name="${escapeHtml(item.dict_type)}"><strong>${escapeHtml(item.dict_name)}</strong><span>${escapeHtml(item.dict_type)} · ${item.item_count} 项</span></button>`).join("");
  const sourceList = `<aside class="dictionary-source-list">${list || '<div class="empty-state"><div><strong>没有匹配项</strong>请更换搜索内容。</div></div>'}</aside>`;
  pageContent.innerHTML = `
    <div class="page-header"><div><h1>数据字典</h1><p>维护字段结构、中文含义和代码编号，适应数据标准的后续变化。</p></div><div class="page-actions"><button class="button primary" data-action="${workspace.mode === "structures" ? "new-dictionary-structure" : "new-dictionary-type"}">${workspace.mode === "structures" ? "新增字段结构" : "新增代码字典"}</button></div></div>
    <div class="stats-grid dictionary-stats">
      <div class="stat-card"><span class="label">数据结构</span><strong>${formatNumber(summary.structure_count)}</strong><div class="note">B.1 现状数据结构</div></div>
      <div class="stat-card"><span class="label">结构字段</span><strong>${formatNumber(summary.field_count)}</strong><div class="note">B.1 标准字段与扩展字段</div></div>
      <div class="stat-card"><span class="label">代码字典</span><strong>${formatNumber(summary.type_count)}</strong><div class="note">调查因子与单位类型</div></div>
      <div class="stat-card"><span class="label">代码项目</span><strong>${formatNumber(Number(summary.code_count) + Number(summary.unit_count))}</strong><div class="note">${formatNumber(summary.code_count)} 个因子代码，${formatNumber(summary.unit_count)} 个单位代码</div></div>
    </div>
    <div class="dictionary-toolbar"><div class="segmented-control dictionary-mode"><label><input type="radio" name="dictionaryMode" value="structures" ${workspace.mode === "structures" ? "checked" : ""}><span>字段结构</span></label><label><input type="radio" name="dictionaryMode" value="codes" ${workspace.mode === "codes" ? "checked" : ""}><span>代码编号</span></label></div><label class="dictionary-search">搜索<input id="dictionarySearch" value="${escapeHtml(workspace.search)}" placeholder="输入字段、代码或中文名称"></label></div>
    <div class="dictionary-layout">${sourceList}<section class="dictionary-detail">${workspace.mode === "structures" ? renderDictionaryStructureDetail() : renderDictionaryTypeDetail()}</section></div>`;
  document.querySelectorAll('input[name="dictionaryMode"]').forEach((input) => input.addEventListener("change", (event) => {
    workspace.mode = event.target.value;
    workspace.search = "";
    renderDictionary();
  }));
  const dictionarySearch = document.getElementById("dictionarySearch");
  let searchComposing = false;
  dictionarySearch?.addEventListener("compositionstart", () => {
    searchComposing = true;
  });
  dictionarySearch?.addEventListener("compositionend", (event) => {
    searchComposing = false;
    workspace.search = event.target.value;
    renderDictionary();
    const input = document.getElementById("dictionarySearch");
    input?.focus();
    input?.setSelectionRange(input.value.length, input.value.length);
  });
  dictionarySearch?.addEventListener("input", (event) => {
    if (searchComposing || event.isComposing) return;
    workspace.search = event.target.value;
    renderDictionary();
    const input = document.getElementById("dictionarySearch");
    input?.focus();
    input?.setSelectionRange(input.value.length, input.value.length);
  });
}

function renderWorkspaces() {
  const database = currentDatabase();
  if (!database) {
    pageContent.innerHTML = `<div class="page-header"><div><h1>本地数据</h1><p>管理 SQLite 本地数据表。</p></div></div><div class="empty-state"><div><strong>本地数据集尚未初始化</strong>请重新启动应用。</div></div>`;
    return;
  }
  const tableRows = state.tables.map((item) => `<tr class="${item.name === state.selectedTableName ? "selected-row" : ""}">
    <td><strong>${escapeHtml(item.display_name || item.name)}</strong><br><span class="field-help">${escapeHtml(item.name)}</span></td>
    <td>${item.managed && !item.schema_initialized ? '<span class="badge warning">空白待初始化</span>' : item.read_only ? '<span class="badge info">只读保护</span>' : '<span class="badge success">可导入</span>'}</td>
    <td class="number">${formatNumber(tableRowCount(item))}</td>
    <td>${formatBytes(item.size_bytes)}</td>
    <td>${escapeHtml(item.description || "-")}</td>
    <td><div class="actions-cell">
      <button class="button secondary small" data-action="show-table-fields" data-name="${escapeHtml(item.name)}">结构</button>
      ${item.managed ? `<button class="button secondary small" data-action="edit-table" data-name="${escapeHtml(item.name)}">编辑</button>` : ""}
      ${item.can_delete ? `<button class="button danger small" data-action="delete-table" data-name="${escapeHtml(item.name)}">删除</button>` : ""}
    </div></td>
  </tr>`).join("");
  pageContent.innerHTML = `
    <div class="page-header"><div><h1>数据管理</h1><p>管理本机业务表，查看字段结构和已导入数据。</p></div><div class="page-actions"><button class="button secondary" data-page-link="data">浏览已导入数据</button><button class="button primary" data-page-link="imports">导入数据</button></div></div>
    <div class="database-info-grid compact-data-summary">
      <div><span>业务表</span><strong>${formatNumber(database.table_count)}</strong></div>
      <div><span>记录数</span><strong>${formatNumber(databaseRowCount(database))}</strong></div>
      <div><span>本地文件</span><strong>${formatBytes(database.size_bytes)}</strong></div>
    </div>
    <section class="section"><div class="section-header"><h2>数据表</h2><button class="button primary small" data-action="new-table">新建数据表</button></div><div class="section-body">
      ${state.tables.length ? `<div class="table-wrap"><table><thead><tr><th>数据表</th><th>结构状态</th><th class="number">记录数</th><th>占用</th><th>备注</th><th>操作</th></tr></thead><tbody>${tableRows}</tbody></table></div>` : '<div class="empty-state"><div><strong>还没有业务表</strong>可以新建空白表，也可以前往数据导入。</div></div>'}
    </div></section>
    ${renderSelectedTableStructure()}`;
}

function renderSelectedTableStructure() {
  if (!state.selectedTableName) return "";
  const table = state.tables.find((item) => item.name === state.selectedTableName);
  if (!table) return "";
  const dictionaryOptions = state.dictionaryTypes.map((item) => `<option value="${escapeHtml(item.dict_type)}">${escapeHtml(item.dict_name)} (${escapeHtml(item.dict_type)})</option>`).join("");
  const rows = state.selectedTableFields.map((field) => {
    const dictionaries = field.dictionaries || [];
    const selectedType = dictionaries[0]?.dict_type || "";
    const status = field.dictionary_binding_status === "matched"
      ? `<span class="badge success">${field.dictionary_binding_persisted ? "已关联" : "可自动关联"}</span>`
      : field.dictionary_binding_status === "ambiguous"
        ? '<span class="badge warning">待确认</span>'
        : '<span class="field-help">未识别</span>';
    const names = dictionaries.length ? dictionaries.map((item) => item.dict_name).join("、") : "";
    const structureText = (field.dictionary_structure_tables || []).length
      ? `B1 字段结构 ${field.dictionary_structure_tables.length} 处`
      : "";
    const protectedField = field.primary_key || String(field.name).startsWith("_platform_") || field.category === "geometry";
    const editor = protectedField ? "-" : `<div class="dictionary-binding-editor"><select class="field-dictionary-select" aria-label="选择 ${escapeHtml(field.name)} 的代码字典"><option value="">不关联代码字典</option>${dictionaryOptions.replace(`value="${escapeHtml(selectedType)}"`, `value="${escapeHtml(selectedType)}" selected`)}</select><button class="button secondary small" data-action="save-field-dictionary" data-field="${escapeHtml(field.name)}">保存</button></div>`;
    return `<tr><td><strong>${escapeHtml(field.label || field.name)}</strong>${field.description ? `<br><span class="field-help">${escapeHtml(field.description)}</span>` : ""}</td><td><code>${escapeHtml(field.name)}</code>${field.source_field_name ? `<br><span class="field-help">来源：${escapeHtml(field.source_field_name)}</span>` : ""}</td><td>${escapeHtml(field.column_type)}</td><td>${field.nullable ? "是" : "否"}</td><td>${status}${structureText ? `<br><span class="field-help">${escapeHtml(structureText)}</span>` : ""}${names ? `<br><span class="field-help">代码值：${escapeHtml(names)}</span>` : ""}</td><td>${editor}</td></tr>`;
  }).join("");
  const matched = state.selectedTableFields.filter((field) => field.dictionary_binding_status === "matched").length;
  return `<section class="section"><div class="section-header"><div><h2>${escapeHtml(table.display_name || table.name)} · 字段结构</h2><span class="field-help">已识别 ${matched} / ${state.selectedTableFields.length} 个字段；没有代码含义的数值、文本字段显示未识别是正常的</span></div><div class="page-actions"><button class="button secondary small" data-action="auto-link-table-dictionary">重新自动关联</button><button class="button secondary small" data-action="close-table-fields">关闭</button></div></div><div class="section-body">${rows ? `<div class="table-wrap"><table><thead><tr><th>中文名称/说明</th><th>数据库字段</th><th>数据库类型</th><th>允许为空</th><th>关联状态</th><th>人工指定</th></tr></thead><tbody>${rows}</tbody></table></div>` : '<div class="loading">正在读取字段</div>'}</div></section>`;
}

function renderImports() {
  if (!requireWorkspace()) return;
  const workspace = currentWorkspace();
  const importableTables = state.tables.filter((item) => !item.read_only);
  if (!importableTables.some((item) => item.name === state.importTargetTable)) {
    state.importTargetTable = "";
  }
  const targetTableOptions = importableTables.map((item) => `<option value="${escapeHtml(item.name)}" ${item.name === state.importTargetTable ? "selected" : ""}>${escapeHtml(item.display_name || item.name)} (${escapeHtml(item.name)})${item.managed && !item.schema_initialized ? " · 空白表" : ""}</option>`).join("");
  const uploadDisabled = state.importTargetTable ? "" : "disabled";
  const uploadMode = state.importUploadMode === "folder" ? "folder" : "file";
  const uploadInput = uploadMode === "folder"
    ? `<label class="full">数据文件夹<input id="importFolderInput" type="file" multiple webkitdirectory directory><span class="field-help">直接选择 .gdb 文件夹，或选择包含 .shp/.dbf/.shx 的 Shapefile 文件夹；文件夹内仍然只能包含一个数据源</span></label>`
    : `<label class="full">数据文件<input id="importFileInput" type="file" accept=".zip,.gpkg,.geojson,.json,.csv,.xlsx,.xls"><span class="field-help">支持 GDB.zip、Shapefile.zip、GeoPackage、GeoJSON、CSV 和 Excel；压缩包内只放一个数据源</span></label>`;
  pageContent.innerHTML = `
    <div class="page-header"><div><h1>数据导入</h1><p>选择目标表和数据文件，系统会自动检查并匹配字段。</p></div></div>
    <section class="section"><div class="section-header"><h2>上传并检查数据</h2></div><div class="section-body">
      <form id="importForm" class="form-band">
        <div class="form-grid">
          <label class="wide">目标数据表<select id="importTargetTable" name="target_table" required ${importableTables.length ? "" : "disabled"}><option value="">${importableTables.length ? "请选择要写入的数据表" : "还没有可导入的数据表"}</option>${targetTableOptions}</select><span class="field-help">必须先选择一张表；上传后系统会按这张表检查字段结构，不匹配的数据不会写入</span></label>
          <label class="wide">导入批次名称<input name="name" required maxlength="200" placeholder="例如：2024 年度最终成果"></label>
          <input type="hidden" name="stage_code" value="current">
          <label>数据日期<input type="date" name="data_period"></label>
          <div class="full"><span class="control-label">导入方式</span><div class="segmented-control">
            <label><input type="radio" name="import_upload_mode" value="file" ${uploadMode === "file" ? "checked" : ""}><span>上传文件</span></label>
            <label><input type="radio" name="import_upload_mode" value="folder" ${uploadMode === "folder" ? "checked" : ""}><span>选择文件夹</span></label>
          </div></div>
          ${uploadInput}
        </div>
        <div class="form-actions"><button class="button primary" type="submit" ${uploadDisabled}>上传并检查</button></div>
      </form>
    </div></section>
    ${state.inspectedBatch ? renderInspection(state.inspectedBatch) : (!state.tables.some((item) => !item.read_only) ? '<div class="empty-state"><div><strong>还没有可导入的数据表</strong>请先在数据管理页面新建数据表。<br><button class="button primary" data-page-link="workspaces" style="margin-top:12px">前往数据管理</button></div></div>' : "")}
    <section class="section"><div class="section-header"><h2>导入批次</h2><button class="button secondary small" data-action="refresh">刷新</button></div><div class="section-body">${renderBatchTable(state.batches)}</div></section>`;
  document.getElementById("importForm")?.addEventListener("submit", submitImportInspection);
  document.querySelectorAll('input[name="import_upload_mode"]').forEach((input) => {
    input.addEventListener("change", (event) => {
      state.importUploadMode = event.target.value === "folder" ? "folder" : "file";
      renderImports();
    });
  });
  document.getElementById("importTargetTable")?.addEventListener("change", (event) => {
    state.importTargetTable = event.target.value;
    const submitButton = document.querySelector("#importForm button[type='submit']");
    if (submitButton) submitButton.disabled = !state.importTargetTable;
    if (state.inspectedBatch) {
      state.inspectedBatch = null;
      renderImports();
    }
  });
}

function renderInspection(batch) {
  const layersHtml = (batch.layers || []).map((layer, index) => {
    layer.target_table_mode = "existing";
    const tableOptions = state.tables.filter((item) => !item.read_only).map((item) => `<option value="${escapeHtml(item.name)}" ${item.name === layer.target_table ? "selected" : ""}>${escapeHtml(item.display_name || item.name)} (${escapeHtml(item.name)})${item.managed && !item.schema_initialized ? " · 空白表" : ""}</option>`).join("");
    return `<div class="layer-item" data-layer-index="${index}">
      <div class="layer-heading"><strong>${escapeHtml(layer.source_name)}</strong>${statusBadge(layer.status)}</div>
      <div class="layer-meta"><span>${escapeHtml(layer.inspection?.driver || "未知格式")}</span><span>${formatNumber(layer.feature_count)} 条记录</span><span>${escapeHtml(layer.geometry_type || "属性表（无几何）")}</span><span>${layer.source_srid ? `EPSG:${escapeHtml(layer.source_srid)}` : "无坐标系"}</span><span>${layer.inspection?.fields?.length || 0} 个字段</span></div>
      <div class="form-grid" style="margin-top:14px">
        <label class="full">目标数据表<select class="target-table-select" data-index="${index}"><option value="">请选择目标表</option>${tableOptions}</select><span class="field-help">结构一致的多个图层可以选择同一张表并合并导入；已有字段的表必须逐项匹配</span></label>
      </div>
      ${renderTargetMapping(layer, index)}
    </div>`;
  }).join("");
  return `<section class="section"><div class="section-header"><h2>结构检查结果</h2><button class="button secondary small" data-action="clear-inspection">关闭</button></div><div class="section-body"><div class="layer-list">
    ${layersHtml}
    </div><div class="form-actions"><button class="button primary" data-action="commit-import">确认目标并开始导入</button></div></div></section>`;
}

function dictionaryFieldHint(field) {
  const dictionaries = field?.dictionaries || [];
  if (dictionaries.length) {
    return `<span class="badge success">${escapeHtml(dictionaries.map((item) => item.dict_name).join("、"))}</span>`;
  }
  if (field?.dictionary_structure_status === "matched") return '<span class="badge info">字段含义已识别</span>';
  if (field?.dictionary_binding_status === "ambiguous") return '<span class="badge warning">待人工确认</span>';
  return '<span class="field-help">未识别代码字典</span>';
}

function renderNewTableFields(layer) {
  const fields = layer.inspection?.fields || [];
  return `<details style="margin-top:14px" open><summary>新表字段：${fields.length} 个属性字段${layer.geometry_type ? "，包含空间几何" : ""}</summary><div class="table-wrap" style="max-height:320px;margin-top:10px"><table><thead><tr><th>来源字段</th><th>新表字段</th><th>字段类型</th><th>字典识别</th></tr></thead><tbody>${fields.map((field) => `<tr><td>${escapeHtml(field.label || field.source_name)}<br><span class="field-help">${escapeHtml(field.source_name)}</span></td><td>${escapeHtml(field.target_name)}</td><td>${escapeHtml(field.data_type)}</td><td>${dictionaryFieldHint(field)}</td></tr>`).join("")}${layer.geometry_type ? `<tr><td>空间几何</td><td>_geometry</td><td>${escapeHtml(layer.geometry_type)}</td><td>-</td></tr>` : ""}</tbody></table></div></details>`;
}

function renderTargetMapping(layer, layerIndex) {
  const suggestion = layer.mappingSuggestion;
  if (!layer.target_table) return '<div class="field-help" style="margin-top:14px">选择目标表后，系统会读取表字段并显示逐项配对。</div>';
  if (!suggestion) return '<div class="loading" style="margin-top:14px">正在读取目标表字段</div>';
  if (suggestion.initializable) {
    const fieldLookup = new Map((layer.inspection?.fields || []).map((field) => [field.source_name, field]));
    return `<details style="margin-top:14px" open><summary><span class="mapping-status ok">空白表可导入</span> · 首次导入将自动建立 ${suggestion.rows.length} 个字段</summary><div class="table-wrap" style="max-height:320px;margin-top:10px"><table><thead><tr><th>来源字段</th><th>将建立的目标字段</th><th>字段类型</th><th>字典识别</th></tr></thead><tbody>${suggestion.rows.map((row) => `<tr><td>${escapeHtml(row.source_name === "__geometry__" ? "空间几何" : row.source_name)}</td><td>${escapeHtml(row.target_name)}</td><td>${escapeHtml(row.target_type)}</td><td>${row.source_name === "__geometry__" ? "-" : dictionaryFieldHint(fieldLookup.get(row.source_name))}</td></tr>`).join("")}</tbody></table></div></details>`;
  }
  const inspectionLookup = new Map((layer.inspection?.fields || []).map((field) => [field.source_name, field]));
  const sourceFields = suggestion.source_fields.map((field) => ({ ...field, ...(inspectionLookup.get(field.source_name) || {}) }));
  if (layer.geometry_type) sourceFields.push({ source_name: "__geometry__", label: "空间几何", data_type: layer.geometry_type });
  const rows = [...suggestion.rows].sort((left, right) => Number(Boolean(left.source_name)) - Number(Boolean(right.source_name)));
  const statusText = suggestion.compatible ? "结构检查通过" : `尚有 ${suggestion.required_missing} 个必填字段未配对，${suggestion.incompatible} 个类型不兼容`;
  return `<details style="margin-top:14px" open><summary>字段配对：已配对 ${suggestion.matched}，未配对 ${suggestion.missing}　<span class="mapping-status ${suggestion.compatible ? "ok" : "error"}">${statusText}</span></summary><div class="table-wrap" style="max-height:380px;margin-top:10px"><table><thead><tr><th>目标表字段</th><th>目标类型</th><th>来源字段</th><th>检查</th></tr></thead><tbody>${rows.map((row) => {
    const options = sourceFields.map((item) => `<option value="${escapeHtml(item.source_name)}" ${item.source_name === row.source_name ? "selected" : ""}>${escapeHtml(item.label)} (${escapeHtml(item.data_type)})${item.dictionary_name ? ` · ${escapeHtml(item.dictionary_name)}` : ""}</option>`).join("");
    const check = row.source_name ? (row.compatible === false ? '<span class="mapping-status error">类型不匹配</span>' : '<span class="mapping-status ok">可导入</span>') : (row.required ? '<span class="mapping-status error">必填</span>' : "可留空");
    return `<tr><td><strong>${escapeHtml(row.target_name)}</strong>${row.required ? ' <span class="badge warning">必填</span>' : ""}</td><td>${escapeHtml(row.target_type)}</td><td><select class="mapping-field" data-layer-index="${layerIndex}" data-target="${escapeHtml(row.target_name)}"><option value="">不导入</option>${options}</select></td><td>${check}</td></tr>`;
  }).join("")}</tbody></table></div></details>`;
}

function safeTableName(value, ordinal = 1) {
  const normalized = String(value || "").toLowerCase().replace(/[^a-z0-9_]+/g, "_").replace(/^_+|_+$/g, "");
  const base = normalized && !/^\d/.test(normalized) ? normalized : `data_table_${ordinal}`;
  return base.slice(0, 64);
}

async function submitImportInspection(event) {
  event.preventDefault();
  const button = event.submitter;
  try {
    const form = event.currentTarget;
    const formValues = new FormData(form);
    const body = new FormData();
    const targetTable = String(formValues.get("target_table") || "");
    if (!targetTable || !state.tables.some((item) => item.name === targetTable && !item.read_only)) {
      throw new Error("请先选择一张可导入的目标数据表");
    }
    const batchName = String(formValues.get("name") || "").trim();
    if (!batchName) throw new Error("请填写导入批次名称");
    const stageCode = String(formValues.get("stage_code") || "current").trim() || "current";
    const dataPeriod = String(formValues.get("data_period") || "");
    const uploadMode = state.importUploadMode === "folder" ? "folder" : "file";
    let endpoint = "/api/imports/inspect";
    body.set("workspace_id", String(state.workspaceId));
    body.set("target_table", targetTable);
    body.set("name", batchName);
    body.set("stage_code", stageCode);
    if (dataPeriod) body.set("data_period", dataPeriod);
    if (uploadMode === "folder") {
      endpoint = "/api/imports/inspect-folder";
      const files = Array.from(document.getElementById("importFolderInput")?.files || []);
      if (!files.length) throw new Error("请选择一个包含 .gdb 或 Shapefile 的文件夹");
      files.forEach((file) => {
        body.append("files", file, file.webkitRelativePath || file.name);
      });
    } else {
      const file = document.getElementById("importFileInput")?.files?.[0];
      if (!file) throw new Error("请选择要上传的数据文件");
      body.set("file", file);
    }
    button.disabled = true;
    button.textContent = "正在检查";
    const result = await api(endpoint, { method: "POST", body });
    const mappingResults = await Promise.allSettled((result.layers || []).map(async (layer) => {
      layer.target_table = layer.target_table || targetTable;
      layer.mappingSuggestion = await api(`/api/layers/${layer.id}/target-mapping?table=${encodeURIComponent(layer.target_table)}`);
    }));
    state.inspectedBatch = result;
    await loadBatches();
    const failedMappings = mappingResults.filter((item) => item.status === "rejected");
    if (failedMappings.length) {
      toast(`文件检查完成，但有 ${failedMappings.length} 个图层无法匹配目标表`, "error");
    } else {
      toast("结构检查完成，已自动匹配目标数据表");
    }
    renderImports();
  } catch (error) {
    toast(error.message, "error");
    if (button) {
      button.disabled = !state.importTargetTable;
      button.textContent = "上传并检查";
    }
  }
}

async function commitInspectedImport() {
  const batch = state.inspectedBatch;
  if (!batch) return;
  const plans = [];
  for (let index = 0; index < batch.layers.length; index += 1) {
    const layer = batch.layers[index];
    const plan = { layer_id: layer.id, target_table_mode: "existing", field_mapping: {} };
    plan.target_table = document.querySelector(`.target-table-select[data-index="${index}"]`).value;
    if (!plan.target_table) throw new Error(`图层 ${layer.source_name} 需要选择目标数据表`);
    if (!layer.mappingSuggestion) throw new Error(`图层 ${layer.source_name} 的结构检查尚未完成`);
    if (layer.mappingSuggestion.initializable) {
      layer.mappingSuggestion.rows.forEach((row) => {
        if (row.source_name) plan.field_mapping[row.target_name] = row.source_name;
      });
    } else {
      document.querySelectorAll(`.mapping-field[data-layer-index="${index}"]`).forEach((input) => {
        if (input.value) plan.field_mapping[input.dataset.target] = input.value;
      });
      if (!Object.keys(plan.field_mapping).length) throw new Error(`图层 ${layer.source_name} 至少需要配对一个字段`);
    }
    plans.push(plan);
  }
  await api(`/api/imports/${batch.id}/commit`, { method: "POST", body: { layers: plans } });
  state.inspectedBatch = null;
  await Promise.all([loadBatches(), loadTables(), refreshModels()]);
  toast("导入任务已提交");
  renderImports();
}

async function refreshModels() {
  state.models = await api("/api/data-models");
}

function renderData() {
  if (!requireWorkspace()) return;
  const completed = state.batches.filter((item) => ["completed", "completed_with_errors"].includes(item.status));
  const batchOptions = completed.map((item) => `<option value="${item.id}" ${item.id === state.browser.batchId ? "selected" : ""}>${escapeHtml(item.name)}</option>`).join("");
  const layers = state.browser.batch?.layers || [];
  const fieldOptions = state.browser.fields.map((item) => `<option value="${escapeHtml(item.target_name)}">${escapeHtml(item.label)} (${escapeHtml(item.target_name)})</option>`).join("");
  pageContent.innerHTML = `
    <div class="page-header"><div><h1>浏览已导入数据</h1><p>按导入批次查看、筛选和导出属性记录。</p></div><div class="page-actions"><button class="button secondary" data-page-link="workspaces">返回数据管理</button></div></div>
    <div class="toolbar"><label>导入批次<select id="browserBatch"><option value="">请选择</option>${batchOptions}</select></label><label>图层<select id="browserLayer"><option value="">请选择</option>${layers.map((item) => `<option value="${item.id}" ${item.id === state.browser.layerId ? "selected" : ""}>${escapeHtml(item.source_name)}</option>`).join("")}</select></label><button class="button primary" data-action="load-records" ${state.browser.layerId && state.browser.selected.length ? "" : "disabled"}>查询数据</button><button class="button secondary" data-action="export-detail" ${state.browser.layerId && state.browser.selected.length ? "" : "disabled"}>导出明细</button></div>
    ${state.browser.fields.length ? `<section class="section"><div class="section-header"><h2>显示字段</h2><span class="field-help" id="browserSelectedCount">已选 ${state.browser.selected.length} 项</span></div><div class="section-body"><div class="field-picker">${state.browser.fields.map((field) => `<label title="${escapeHtml(field.source_name)}"><input type="checkbox" class="browser-field" value="${escapeHtml(field.target_name)}" ${state.browser.selected.includes(field.target_name) ? "checked" : ""}><span>${escapeHtml(field.label)} (${escapeHtml(field.target_name)})</span></label>`).join("")}</div></div></section>` : ""}
    ${state.browser.fields.length ? `<section class="section"><div class="section-header"><h2>数据筛选</h2><button class="button secondary small" data-action="add-detail-filter">+ 添加条件</button></div><div class="section-body"><div class="filter-list">${state.browser.filters.map((rule, index) => renderFilterRow(rule, index, fieldOptions, "detail")).join("") || '<span class="field-help">未设置筛选，查询和导出当前图层全部记录。</span>'}</div></div></section>` : ""}
    <section class="section"><div class="section-header"><h2>属性记录</h2>${state.browser.data ? `<span class="field-help">共 ${formatNumber(state.browser.data.total)} 条</span>` : ""}</div><div class="section-body">${renderRecordTable()}</div></section>`;
  document.getElementById("browserBatch")?.addEventListener("change", (event) => loadBrowserBatch(Number(event.target.value) || null));
  document.getElementById("browserLayer")?.addEventListener("change", (event) => loadBrowserLayer(Number(event.target.value) || null));
  document.querySelectorAll(".browser-field").forEach((input) => input.addEventListener("change", updateBrowserFieldSelection));
  updateBrowserFieldSelection();
  bindFilterInputs("detail");
}

function updateBrowserFieldSelection(event) {
  let checked = [...document.querySelectorAll(".browser-field:checked")];
  if (checked.length > 20 && event?.currentTarget) {
    event.currentTarget.checked = false;
    checked = [...document.querySelectorAll(".browser-field:checked")];
    toast("最多选择 20 个显示字段", "error");
  }
  state.browser.selected = checked.map((item) => item.value);
  const count = document.getElementById("browserSelectedCount");
  if (count) count.textContent = `已选 ${state.browser.selected.length} 项`;
  const canUseFields = Boolean(state.browser.layerId && state.browser.selected.length);
  ["load-records", "export-detail"].forEach((action) => {
    const button = pageContent.querySelector(`[data-action="${action}"]`);
    if (button) button.disabled = !canUseFields;
  });
  const limitReached = state.browser.selected.length >= 20;
  document.querySelectorAll(".browser-field:not(:checked)").forEach((input) => {
    input.disabled = limitReached;
  });
}

function renderRecordTable() {
  const data = state.browser.data;
  if (!data) return '<div class="empty-state"><div><strong>请选择批次和图层</strong>选择显示字段后查询属性记录。</div></div>';
  if (!data.rows.length) return '<div class="empty-state"><div><strong>没有记录</strong>当前图层没有符合条件的数据。</div></div>';
  return `<div class="table-wrap"><table><thead><tr><th>ID</th><th>源 FID</th>${data.fields.map((field) => `<th>${escapeHtml(field.label)}</th>`).join("")}</tr></thead><tbody>${data.rows.map((row) => `<tr><td>${row.id}</td><td>${escapeHtml(row.source_fid)}</td>${data.fields.map((field) => `<td>${escapeHtml(displayDictionaryValue(row[field.name], data.value_labels?.[field.name]))}</td>`).join("")}</tr>`).join("")}</tbody></table></div><div class="pagination"><button class="button secondary small" data-action="page-prev" ${data.page <= 1 ? "disabled" : ""}>&lt;</button><span>第 ${data.page} / ${Math.max(1, Math.ceil(data.total / data.page_size))} 页</span><button class="button secondary small" data-action="page-next" ${data.page * data.page_size >= data.total ? "disabled" : ""}>&gt;</button></div>`;
}

async function loadBrowserBatch(batchId) {
  state.browser.batchId = batchId;
  state.browser.batch = batchId ? await api(`/api/imports/${batchId}`) : null;
  const firstLayer = state.browser.batch?.layers?.find((item) => ["completed", "completed_with_errors"].includes(item.status));
  state.browser.layerId = firstLayer?.id || null;
  state.browser.data = null;
  await loadBrowserFields();
  renderData();
}

async function loadBrowserLayer(layerId) {
  state.browser.layerId = layerId;
  state.browser.data = null;
  await loadBrowserFields();
  renderData();
}

async function loadBrowserFields() {
  state.browser.fields = state.browser.layerId ? await api(`/api/layers/${state.browser.layerId}/fields`) : [];
  state.browser.selected = state.browser.fields.slice(0, 8).map((item) => item.target_name);
  state.browser.filters = [];
  state.browser.page = 1;
}

async function loadRecords(page = 1) {
  if (!state.browser.layerId || !state.browser.selected.length) throw new Error("至少选择一个显示字段");
  state.browser.data = await api(`/api/layers/${state.browser.layerId}/records/preview`, { method: "POST", body: {
    fields: state.browser.selected,
    filters: state.browser.filters.filter((item) => item.field),
    page,
    page_size: 50,
  }});
  state.browser.page = page;
  renderData();
}

async function exportDetail() {
  if (!state.browser.layerId || !state.browser.selected.length) throw new Error("至少选择一个导出字段");
  const response = await fetch(`/api/layers/${state.browser.layerId}/detail-export`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      fields: state.browser.selected,
      filters: state.browser.filters.filter((item) => item.field),
      limit: 100000,
      include_source_fid: true,
    }),
  });
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    throw new Error(data.detail || "明细导出失败");
  }
  const blob = await response.blob();
  const disposition = response.headers.get("content-disposition") || "";
  const matched = disposition.match(/filename\*?=(?:UTF-8'')?([^;]+)/i);
  const filename = matched ? decodeURIComponent(matched[1].replaceAll('"', "")) : "detail.xlsx";
  const link = document.createElement("a");
  link.href = URL.createObjectURL(blob);
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(link.href);
  toast("明细 Excel 已生成");
}

function fieldName(field) {
  return field.target_name || field.name || "";
}

function fieldOptions(fields, selected = "", numericOnly = false) {
  return fields
    .filter((field) => !numericOnly || ["number", "integer"].includes(field.data_type || field.category))
    .map((field) => {
      const name = fieldName(field);
      return `<option value="${escapeHtml(name)}" ${name === selected ? "selected" : ""}>${escapeHtml(field.label || name)} (${escapeHtml(name)})</option>`;
    })
    .join("");
}

async function loadReportSource(scope, tableName) {
  const target = scope === "designer" ? state.designer : state.report;
  target.tableName = tableName || null;
  target.source = null;
  target.fields = [];
  if (tableName) {
    target.source = await api(`/api/databases/${encodeURIComponent(state.databaseName)}/tables/${encodeURIComponent(tableName)}/report-fields`);
    target.fields = target.source.fields || [];
  }
}

function activeReportBindingPreset() {
  return state.report.bindings.find((item) => item.id === state.report.bindingId) || null;
}

function bindingPresetIsInvalid(preset) {
  return preset?.validation_status === "invalid";
}

function bindingValidationBadge(preset) {
  if (bindingPresetIsInvalid(preset)) return '<span class="badge danger">需修复</span>';
  if (preset?.validation_status === "valid") return '<span class="badge success">可直接使用</span>';
  return '<span class="badge info">未校验</span>';
}

function bindingValidationMessage(preset) {
  return preset?.validation_message || "系统会在预览和导出前再次校验字段、公式和筛选条件。";
}

function bindingOptionText(item) {
  const status = bindingPresetIsInvalid(item) ? " · 需修复" : "";
  return `${item.name} · ${item.database_name}.${item.table_name}${status}`;
}

function bindingCellDisplay(binding, runtimeBinding) {
  if (!binding || ["none", "title"].includes(binding.type)) return "";
  if (binding.type === "row_field") {
    const field = runtimeBinding?.row_fields?.[Number(binding.index || 0)] || "分类字段";
    return `分组：${field}`;
  }
  if (binding.type === "measure") {
    const column = runtimeBinding?.columns?.find((item) => item.key === binding.key);
    return `计算：${column?.label || binding.key || "统计值"}`;
  }
  return {
    statistic_unit: "统计单位",
    unit: "计量单位",
  }[binding.type] || "";
}

function renderReadonlySheetPreview(config, preset = null) {
  const sheet = config?.sheet;
  if (!sheet) return '<div class="empty-state"><div><strong>此版本没有可视化工作表</strong>该模板使用固定导出逻辑。</div></div>';
  const runtimeBinding = preset?.runtime_binding || null;
  const runtimeCells = new Map((runtimeBinding?.cells || []).map((item) => [`${item.row}:${item.column}`, item.binding]));
  const cells = new Map((sheet.cells || []).map((item) => [`${item.row}:${item.column}`, item]));
  const mergeStarts = new Map();
  const mergeCovered = new Set();
  (sheet.merges || []).forEach((merge) => {
    mergeStarts.set(`${merge.start_row}:${merge.start_column}`, merge);
    for (let row = merge.start_row; row <= merge.end_row; row += 1) {
      for (let column = merge.start_column; column <= merge.end_column; column += 1) {
        if (row !== merge.start_row || column !== merge.start_column) mergeCovered.add(`${row}:${column}`);
      }
    }
  });
  const columns = Math.min(Number(sheet.columns || 1), 100);
  const rowsCount = Math.min(Number(sheet.rows || 1), 200);
  const columnHeaders = Array.from({ length: columns }, (_, index) => `<th class="sheet-column-header">${sheetColumnName(index + 1)}</th>`).join("");
  const columnSizes = Array.from({ length: columns }, (_, index) => {
    const width = Math.max(60, Math.min(240, Number(sheet.column_widths?.[sheetColumnName(index + 1)] || 13) * 7));
    return `<col style="width:${width}px;min-width:${width}px;max-width:${width}px">`;
  }).join("");
  const rows = [];
  for (let row = 1; row <= rowsCount; row += 1) {
    const rowCells = [];
    for (let column = 1; column <= columns; column += 1) {
      const key = `${row}:${column}`;
      if (mergeCovered.has(key)) continue;
      const cell = cells.get(key) || {};
      const merge = mergeStarts.get(key);
      const binding = runtimeCells.get(key);
      const display = binding ? bindingCellDisplay(binding, runtimeBinding) : (cell.value ?? "");
      rowCells.push(`<td class="sheet-cell ${binding ? "bound" : ""}" ${merge ? `rowspan="${merge.end_row - merge.start_row + 1}" colspan="${merge.end_column - merge.start_column + 1}"` : ""} style="${sheetCellInlineStyle(cell.style || {})}" title="${escapeHtml(display)}">${escapeHtml(display)}</td>`);
    }
    rows.push(`<tr style="height:${Number(sheet.row_heights?.[String(row)] || 38)}px"><th class="sheet-row-header">${row}</th>${rowCells.join("")}</tr>`);
  }
  return `<div class="template-browser-scroll"><table class="sheet-canvas-table template-browser-sheet"><colgroup><col class="sheet-row-number-col">${columnSizes}</colgroup><thead><tr><th class="sheet-corner"></th>${columnHeaders}</tr></thead><tbody>${rows.join("")}</tbody></table></div>`;
}

function latestPublishedVersion(detail) {
  return [...(detail?.versions || [])]
    .filter((item) => item.status === "published")
    .sort((left, right) => Number(right.version) - Number(left.version))[0] || null;
}

function captureSheetScrollState() {
  const hasSheet = Boolean(document.querySelector(".sheet-design-section"));
  if (!hasSheet) return null;
  const scrollingElement = document.scrollingElement || document.documentElement;
  const elements = {};
  document.querySelectorAll("[data-preserve-scroll]").forEach((element) => {
    const key = element.dataset.preserveScroll;
    if (key) elements[key] = { left: element.scrollLeft, top: element.scrollTop };
  });
  return {
    pageLeft: scrollingElement.scrollLeft,
    pageTop: scrollingElement.scrollTop,
    elements,
  };
}

function restoreSheetScrollState(scrollState) {
  if (!scrollState) return;
  const restore = () => {
    Object.entries(scrollState.elements || {}).forEach(([key, position]) => {
      const element = [...document.querySelectorAll("[data-preserve-scroll]")]
        .find((item) => item.dataset.preserveScroll === key);
      if (!element) return;
      element.scrollLeft = position.left;
      element.scrollTop = position.top;
    });
    const scrollingElement = document.scrollingElement || document.documentElement;
    scrollingElement.scrollLeft = scrollState.pageLeft;
    scrollingElement.scrollTop = scrollState.pageTop;
  };
  restore();
  window.requestAnimationFrame(restore);
}

function renderTemplateBrowser() {
  const browser = state.report.browser;
  if (!browser) return "";
  const published = latestPublishedVersion(browser.detail);
  if (!published) return "";
  const preset = browser.bindings.find((item) => item.id === browser.bindingId) || null;
  const presetInvalid = bindingPresetIsInvalid(preset);
  const bindingOptions = browser.bindings.map((item) => `<option value="${item.id}" ${item.id === browser.bindingId ? "selected" : ""}>${escapeHtml(bindingOptionText(item))}</option>`).join("");
  const useBindingButton = preset ? `<button class="button primary" data-action="use-report-binding" data-template-id="${browser.detail.id}" data-binding-id="${preset.id}" ${presetInvalid ? "disabled" : ""}>使用此绑定配置</button>` : "";
  const bindingSummary = preset
    ? `<div class="template-binding-summary"><strong>${escapeHtml(preset.name)}</strong>${bindingValidationBadge(preset)}<span>${preset.runtime_binding.row_fields?.length ? `按 ${escapeHtml((preset.runtime_binding.row_labels || preset.runtime_binding.row_fields).join("、"))} 分组` : "整表汇总"}</span><span>${preset.runtime_binding.columns?.length || 0} 个计算结果</span><span>默认数据源：${escapeHtml(preset.database_name)}.${escapeHtml(preset.table_name)}</span></div>${presetInvalid ? `<div class="binding-warning"><strong>这个绑定配置需要修复：</strong>${escapeHtml(bindingValidationMessage(preset))}</div>` : ""}`
    : '<div class="template-binding-summary"><strong>纯版式预览</strong><span>只显示标题、表头、合并、字体、颜色和边框，不显示数据库规则。</span></div>';
  return `<section class="section template-browser" id="templateBrowser"><div class="section-header"><div><h2>报表浏览：${escapeHtml(browser.detail.name)}</h2><span class="field-help">${escapeHtml(browser.detail.code)} · 版本 ${published.version}</span></div><div class="page-actions"><button class="button secondary small" data-action="close-template-browser">关闭</button></div></div><div class="section-body"><div class="template-browser-toolbar"><label>查看内容<select id="templateBrowserBinding"><option value="">仅查看版式</option>${bindingOptions}</select></label><div class="page-actions"><button class="button secondary" data-action="edit-report-template" data-id="${browser.detail.id}">修改版式</button><button class="button secondary" data-action="use-report-template" data-template-id="${browser.detail.id}">使用此版式</button>${useBindingButton}</div></div>${bindingSummary}${renderReadonlySheetPreview(published.config, preset)}</div></section>`;
}

function renderReports() {
  if (!requireWorkspace()) return;
  const previousSheetScroll = captureSheetScrollState();
  const completed = state.batches.filter((item) => ["completed", "completed_with_errors"].includes(item.status));
  const reportFieldOptions = fieldOptions(state.report.fields);
  const tableOptions = state.tables.map((item) => `<option value="${escapeHtml(item.name)}" ${item.name === state.report.tableName ? "selected" : ""}>${escapeHtml(item.display_name || item.name)} (${escapeHtml(item.name)})</option>`).join("");
  const layoutOnly = Boolean(state.report.templateConfig?.layout_only);
  const binding = state.report.binding;
  const savedPreset = activeReportBindingPreset();
  const savedPresetInvalid = bindingPresetIsInvalid(savedPreset);
  const canRun = Boolean(state.report.templateId && state.report.tableName && (state.report.bindingId || binding?.columns.length) && !savedPresetInvalid);
  const batchScopeAvailable = Boolean(state.report.source?.batch_scoped);
  const templateOptions = state.templates.filter((item) => item.published_version_id).map((item) => `<option value="${item.id}" ${item.id === state.report.templateId ? "selected" : ""}>${escapeHtml(item.name)} (${escapeHtml(item.code)})</option>`).join("");
  const bindingSelector = layoutOnly ? `<label class="wide">数据绑定配置<select id="reportBindingPreset"><option value="">新建临时绑定</option>${state.report.bindings.map((item) => `<option value="${item.id}" ${item.id === state.report.bindingId ? "selected" : ""}>${escapeHtml(bindingOptionText(item))}</option>`).join("")}</select><span class="field-help">选择已保存配置可直接预览和导出；更换数据表时会重新校验字段结构</span></label>` : "";
  const scopeSection = state.report.tableName ? `<div class="report-run-options"><div><span class="control-label">数据范围</span><div class="segmented-control"><label><input type="radio" name="reportScope" value="table" ${state.report.scopeMode === "table" ? "checked" : ""}><span>整张数据表</span></label><label><input type="radio" name="reportScope" value="batches" ${state.report.scopeMode === "batches" ? "checked" : ""} ${batchScopeAvailable ? "" : "disabled"}><span>指定导入批次</span></label></div><span class="field-help">${batchScopeAvailable ? "可只统计选中的历史或阶段批次" : "此表没有批次标记，将统计整张表"}</span></div>${state.report.scopeMode === "batches" && batchScopeAvailable ? `<div><span class="control-label">选择批次</span><div class="field-picker">${completed.map((item) => `<label><input type="checkbox" class="report-batch" value="${item.id}" ${state.report.batchIds.has(item.id) ? "checked" : ""}><span>${escapeHtml(item.name)}${item.is_current ? "（当前）" : ""}</span></label>`).join("") || "暂无已完成批次"}</div></div>` : ""}<div><div class="section-header compact"><h3>整表筛选</h3><button class="button secondary small" type="button" data-action="add-report-filter" ${state.report.fields.length ? "" : "disabled"}>添加条件</button></div><div class="filter-list">${state.report.filters.map((rule, index) => renderFilterRow(rule, index, reportFieldOptions, "report")).join("") || '<span class="field-help">不添加时统计所选范围内的全部记录。</span>'}</div></div></div>` : "";
  const bindingMeta = layoutOnly && binding && !state.report.bindingId ? `<section class="section"><div class="section-header"><div><h2>2. 设置运行参数</h2><span class="field-help">绑定完成后可以保存，下次不需要重新设置</span></div></div><div class="section-body"><div class="form-grid runtime-report-meta"><label>统计单位<input id="reportStatisticUnit" value="${escapeHtml(state.report.statisticUnit || currentWorkspace().name)}" placeholder="例如 某县林业局"></label><label>计量单位<input id="designerUnit" value="${escapeHtml(binding.unitLabel || "")}" placeholder="例如 百公顷"></label><label>小数位数<input id="designerDecimals" type="number" min="0" max="8" value="${binding.decimalPlaces}"></label><label class="check-line"><input id="designerIncludeTotal" type="checkbox" ${binding.includeTotal ? "checked" : ""}>生成合计数据行</label></div>${scopeSection}</div></section>` : "";
  const savedBindingMeta = layoutOnly && savedPreset && binding ? `<section class="section"><div class="section-header"><div><h2>2. 已保存的绑定配置</h2><span class="field-help">字段与计算规则已经就绪，只需确认数据表</span></div><div class="page-actions"><button class="button secondary small" data-action="edit-saved-binding">编辑副本</button></div></div><div class="section-body">${savedPresetInvalid ? `<div class="binding-warning"><strong>这个绑定配置需要修复：</strong>${escapeHtml(bindingValidationMessage(savedPreset))}</div>` : ""}<div class="saved-binding-overview"><div><span>配置名称</span><strong>${escapeHtml(savedPreset.name)}</strong>${bindingValidationBadge(savedPreset)}</div><div><span>分组方式</span><strong>${binding.rowFields.length ? escapeHtml(binding.rowLabels.join("、")) : "整表汇总"}</strong></div><div><span>计算结果</span><strong>${binding.columns.length} 个</strong></div><div><span>计量单位</span><strong>${escapeHtml(binding.unitLabel || "未设置")}</strong></div></div><div class="form-grid saved-binding-runtime"><label class="wide">统计单位<input id="reportStatisticUnit" value="${escapeHtml(state.report.statisticUnit || currentWorkspace().name)}" placeholder="例如 某县林业局"></label></div>${scopeSection}</div></section>` : "";
  const bindingEditor = layoutOnly && binding && !state.report.bindingId
    ? `${renderSheetDesignerV2({ bindingMode: true })}<div class="report-export-bar"><div><strong>${binding.columns.length} 个结果格已绑定</strong><span>${binding.rowFields.length ? `按 ${binding.rowLabels.join("、")} 分组` : "生成一行汇总结果"}</span></div><div class="page-actions"><button class="button secondary" data-action="save-report-binding" ${canRun ? "" : "disabled"}>保存绑定配置</button><button class="button secondary" data-action="preview-report" ${canRun ? "" : "disabled"}>预览结果</button><button class="button primary" data-action="export-report" ${canRun ? "" : "disabled"}>导出 Excel</button></div></div>`
    : "";
  const savedBindingExport = layoutOnly && savedPreset && canRun ? `<div class="report-export-bar"><div><strong>绑定配置已准备</strong><span>目标表字段会在运行前再次校验</span></div><div class="page-actions"><button class="button secondary" data-action="preview-report">预览结果</button><button class="button primary" data-action="export-report">直接导出 Excel</button></div></div>` : "";
  pageContent.innerHTML = `
    <div class="page-header">
      <div><h1>报表</h1><p>在一个入口中设计版式、绑定数据、预览并导出 Excel。</p></div>
      <div class="page-actions"><button class="button primary" data-action="new-template">设计新报表</button></div>
    </div>
    <section class="section">
      <div class="section-header"><h2>1. 选择版式与数据</h2><span class="field-help">当前数据库：${escapeHtml(state.databaseName)}</span></div>
      <div class="section-body"><div class="form-band"><div class="form-grid">
        <label class="wide">报表版式<select id="reportTemplate"><option value="">请选择版式</option>${templateOptions}</select><span class="field-help">版式只决定 Excel 的标题、表头、合并和打印外观</span></label>
        ${bindingSelector}
        <label class="wide">数据表<select id="reportTable"><option value="">请选择数据表</option>${tableOptions}</select><span class="field-help">系统只读这张表，不会修改原始数据</span></label>
      </div></div></div>
    </section>
    ${state.report.templateId && !state.report.tableName ? `<div class="workflow-notice">${state.report.bindingId ? "绑定配置已经就绪，请选择要统计的数据表。" : "请选择要统计的数据表，然后开始绑定。"}</div>` : ""}
    ${bindingMeta}${savedBindingMeta}${bindingEditor}${savedBindingExport}
    ${state.report.preview ? renderReportPreview(state.report.preview) : ""}
    <section class="section"><div class="section-header"><div><h2>我的报表</h2><span class="field-help">保存后即可直接使用，不需要单独发布操作</span></div></div><div class="section-body">${state.templates.length ? `<div class="table-wrap"><table><thead><tr><th>代码</th><th>名称</th><th>版本</th><th>绑定配置</th><th>操作</th></tr></thead><tbody>${state.templates.map((item) => `<tr><td>${escapeHtml(item.code)}</td><td>${escapeHtml(item.name)}</td><td>${item.published_version || "草稿"}</td><td>${item.binding_count ? `<span class="badge success">已保存 ${item.binding_count} 个</span>` : '<span class="field-help">尚未保存</span>'}</td><td><div class="table-actions"><button class="button secondary small" type="button" data-action="view-report-template" data-id="${item.id}">查看</button><button class="button secondary small" type="button" data-action="edit-report-template" data-id="${item.id}">编辑</button><button class="button primary small" type="button" data-action="use-report-template" data-template-id="${item.id}">使用</button><button class="button danger small" type="button" data-action="delete-template" data-id="${item.id}" data-code="${escapeHtml(item.code)}" data-name="${escapeHtml(item.name)}">删除</button></div></td></tr>`).join("")}</tbody></table></div>` : '<div class="empty-state"><div><strong>还没有报表</strong>点击“设计新报表”开始制作。</div></div>'}</div></section>
    ${renderTemplateBrowser()}`;
  document.getElementById("reportTable")?.addEventListener("change", async (event) => {
    await loadReportSource("report", event.target.value);
    state.report.scopeMode = "table";
    state.report.batchIds = new Set();
    state.report.filters = [];
    state.report.preview = null;
    if (state.report.templateConfig?.layout_only) {
      initializeReportBinding(activeReportBindingPreset()?.runtime_binding || null);
      await loadRuntimeFilterOptions();
    }
    renderReports();
  });
  document.getElementById("reportTemplate")?.addEventListener("change", async (event) => loadReportTemplate(Number(event.target.value) || null));
  document.getElementById("reportBindingPreset")?.addEventListener("change", async (event) => loadReportBindingPreset(Number(event.target.value) || null));
  document.getElementById("templateBrowserBinding")?.addEventListener("change", (event) => {
    state.report.browser.bindingId = Number(event.target.value) || null;
    renderReports();
    document.getElementById("templateBrowser")?.scrollIntoView({ block: "start" });
  });
  document.getElementById("reportStatisticUnit")?.addEventListener("input", (event) => { state.report.statisticUnit = event.target.value; });
  document.querySelectorAll('input[name="reportScope"]').forEach((input) => input.addEventListener("change", (event) => {
    state.report.scopeMode = event.target.value;
    if (state.report.scopeMode === "table") state.report.batchIds = new Set();
    renderReports();
  }));
  document.querySelectorAll(".report-batch").forEach((input) => input.addEventListener("change", () => {
    state.report.batchIds = new Set([...document.querySelectorAll(".report-batch:checked")].map((item) => Number(item.value)));
  }));
  bindFilterInputs("report");
  if (binding && !state.report.bindingId) bindDesignerInputs();
  restoreSheetScrollState(previousSheetScroll);
}

function initializeReportBinding(runtimeBinding = null) {
  const config = state.report.templateConfig;
  if (!config?.layout_only) {
    state.report.binding = null;
    return;
  }
  const sheet = JSON.parse(JSON.stringify(config.sheet || createBlankSheet()));
  sheet.cells = (sheet.cells || []).map((cell) => ({ ...cell, binding: { type: "none", prefix: "" } }));
  sheet.repeat_row = null;
  sheet.repeat_end_row = null;
  sheet.zoom = 1;
  sheet.selection = { startRow: 1, startColumn: 1, endRow: 1, endColumn: 1 };
  state.report.binding = {
    fields: state.report.fields,
    rowField: "",
    rowFields: [],
    rowLabels: [],
    rowLabel: "分类",
    columns: [],
    includeTotal: false,
    decimalPlaces: 2,
    unitLabel: "",
    statisticUnitField: "",
    valueOptions: {},
    valueLabels: {},
    valueMetadata: {},
    sheet,
  };
  if (!runtimeBinding) return;
  const binding = state.report.binding;
  binding.rowFields = [...(runtimeBinding.row_fields || [])];
  binding.rowField = binding.rowFields[0] || "";
  binding.rowLabels = [...(runtimeBinding.row_labels || [])];
  binding.rowFilters = JSON.parse(JSON.stringify(runtimeBinding.row_filters || []));
  binding.rowLabel = binding.rowLabels[0] || "分类";
  binding.columns = JSON.parse(JSON.stringify(runtimeBinding.columns || []));
  binding.includeTotal = Boolean(runtimeBinding.include_total);
  binding.decimalPlaces = Number(runtimeBinding.decimal_places ?? 2);
  binding.unitLabel = runtimeBinding.unit_label || "";
  binding.statisticUnitField = runtimeBinding.statistic_unit_field || "";
  binding.sheet.repeat_row = runtimeBinding.repeat_row || null;
  binding.sheet.repeat_end_row = runtimeBinding.repeat_end_row || runtimeBinding.repeat_row || null;
  const cells = new Map(binding.sheet.cells.map((cell) => [`${cell.row}:${cell.column}`, cell]));
  (runtimeBinding.cells || []).forEach((item) => {
    if (item.binding?.type === "title") return;
    const key = `${item.row}:${item.column}`;
    let cell = cells.get(key);
    if (!cell) {
      cell = { row: item.row, column: item.column, value: "", style: {}, style_modified: false };
      binding.sheet.cells.push(cell);
      cells.set(key, cell);
    }
    cell.binding = JSON.parse(JSON.stringify(item.binding));
  });
}

async function loadReportTemplate(templateId) {
  state.report.templateId = templateId;
  state.report.templateVersionId = null;
  state.report.templateConfig = null;
  state.report.preview = null;
  state.report.filters = [];
  state.report.binding = null;
  state.report.bindingId = null;
  state.report.bindingDraftName = "";
  state.report.bindings = [];
  if (templateId) {
    const [detail, bindings] = await Promise.all([
      api(`/api/report-templates/${templateId}`),
      api(`/api/report-templates/${templateId}/bindings`),
    ]);
    const published = latestPublishedVersion(detail);
    const currentBindings = bindings.filter((item) => item.version_id === published?.id);
    state.report.templateVersionId = published?.id || null;
    state.report.templateConfig = published?.config || null;
    state.report.bindings = currentBindings;
    if (published?.config?.statistic_unit) state.report.statisticUnit = published.config.statistic_unit;
    const usableBindings = currentBindings.filter((item) => !bindingPresetIsInvalid(item));
    const bindingChoices = usableBindings.length ? usableBindings : currentBindings;
    const preferred = published?.config?.layout_only
      ? bindingChoices.find((item) => item.database_name === state.databaseName && item.table_name === state.report.tableName)
        || bindingChoices.find((item) => item.database_name === state.databaseName)
        || bindingChoices[0]
      : null;
    if (preferred) {
      state.report.bindingId = preferred.id;
      state.report.bindingDraftName = preferred.name;
    }
    const preferredTable = preferred?.database_name === state.databaseName ? preferred.table_name : null;
    const defaultTable = preferredTable || (published?.config?.database_name === state.databaseName ? published.config.table_name : null);
    if (!state.report.tableName && defaultTable && state.tables.some((item) => item.name === defaultTable)) {
      await loadReportSource("report", defaultTable);
    }
    if (published?.config?.layout_only) {
      initializeReportBinding(preferred?.runtime_binding || null);
      await loadRuntimeFilterOptions();
    }
  }
  renderReports();
}

async function loadReportBindingPreset(bindingId) {
  state.report.bindingId = bindingId;
  state.report.preview = null;
  const preset = activeReportBindingPreset();
  state.report.bindingDraftName = preset?.name || "";
  if (preset?.database_name === state.databaseName && state.tables.some((item) => item.name === preset.table_name)) {
    await loadReportSource("report", preset.table_name);
  }
  initializeReportBinding(preset?.runtime_binding || null);
  await loadRuntimeFilterOptions();
  renderReports();
}

async function viewReportTemplate(templateId) {
  const [detail, bindings] = await Promise.all([
    api(`/api/report-templates/${templateId}`),
    api(`/api/report-templates/${templateId}/bindings`),
  ]);
  const published = latestPublishedVersion(detail);
  state.report.browser = {
    detail,
    bindings: bindings.filter((item) => item.version_id === published?.id),
    bindingId: null,
  };
  renderReports();
  document.getElementById("templateBrowser")?.scrollIntoView({ block: "start" });
}

async function editReportTemplate(templateId) {
  const detail = await api(`/api/report-templates/${templateId}`);
  const published = latestPublishedVersion(detail);
  if (!published) throw new Error("该版式没有可修改的已发布版本");
  if (!published.config?.layout_only) throw new Error("该版式不是用户创建的 Excel 版式，不能在这里修改");
  const sheet = JSON.parse(JSON.stringify(published.config.sheet || createBlankSheet()));
  sheet.cells = (sheet.cells || []).map((cell) => ({
    ...cell,
    binding: { type: "none", prefix: "" },
  }));
  sheet.repeat_row = null;
  sheet.repeat_end_row = null;
  sheet.zoom = 1;
  sheet.selection = { startRow: 1, startColumn: 1, endRow: 1, endColumn: 1 };
  resetDesignerDraft();
  Object.assign(state.designer, {
    templateId: detail.id,
    baseVersionId: published.id,
    baseVersion: published.version,
    code: detail.code,
    name: detail.name,
    title: published.config.title || detail.name,
    sheet,
  });
  state.report.browser = null;
  navigate("designer");
}

function openReportBindingDialog() {
  if (!state.report.templateId || !state.report.templateVersionId) throw new Error("请先选择已发布版式");
  if (!state.report.tableName) throw new Error("请先选择数据表");
  runtimeBindingPayload();
  const template = state.templates.find((item) => item.id === state.report.templateId);
  const table = state.tables.find((item) => item.name === state.report.tableName);
  document.getElementById("reportBindingName").value = state.report.bindingDraftName || `${template?.name || "报表"}-${table?.display_name || table?.name || "数据"}`;
  document.getElementById("reportBindingSource").value = `${state.databaseName}.${state.report.tableName}`;
  document.getElementById("reportBindingDialog").showModal();
  document.getElementById("reportBindingName").focus();
}

async function saveReportBinding(event) {
  event.preventDefault();
  const name = document.getElementById("reportBindingName").value.trim();
  const preset = await api(`/api/report-templates/${state.report.templateId}/bindings`, {
    method: "POST",
    body: {
      name,
      version_id: state.report.templateVersionId,
      database_name: state.databaseName,
      table_name: state.report.tableName,
      runtime_binding: runtimeBindingPayload(),
    },
  });
  state.report.bindings = await api(`/api/report-templates/${state.report.templateId}/bindings`);
  state.report.bindingId = preset.id;
  state.report.bindingDraftName = preset.name;
  state.templates = await api("/api/report-templates");
  document.getElementById("reportBindingDialog").close();
  toast("绑定配置已保存，下次选择后可直接导出");
  renderReports();
}

function renderReportPreview(preview) {
  return `<section class="section"><div class="section-header"><h2>${escapeHtml(preview.name)}</h2><span class="field-help">${preview.rows.length} 行</span></div><div class="section-body"><div class="report-preview"><table><thead><tr>${preview.columns.map((column) => `<th>${escapeHtml(column.label)}</th>`).join("")}</tr></thead><tbody>${preview.rows.map((row) => `<tr>${preview.columns.map((column, index) => `<td class="${index ? "number" : ""}">${escapeHtml(row[column.key])}</td>`).join("")}</tr>`).join("")}</tbody></table></div></div></section>`;
}

function runtimeBindingPayload() {
  const binding = state.report.binding;
  if (!binding) return null;
  syncDesignerRowFieldsFromSheet();
  removeUnusedDesignerColumns();
  if (!binding.columns.length) throw new Error("请点击至少一个结果格，并选择“统计/公式结果”");
  if (binding.rowFields.some((field) => !field)) throw new Error("请为每个分组格选择数据库字段");
  binding.columns.forEach((column) => {
    if (!column.label) throw new Error("每个计算结果都需要名称");
    if (column.kind === "formula" && !column.formula?.refs?.length) throw new Error(`结果“${column.label}”尚未选择参与计算的格子`);
    const overlapWarning = formulaOverlapWarning(column);
    if (overlapWarning) throw new Error(`结果“${column.label}”：${overlapWarning}`);
    if (column.kind === "measure" && column.aggregation !== "count" && !column.measure_field && !column.measure_sources?.length) throw new Error(`结果“${column.label}”尚未选择数值字段`);
    const unitWarning = measureUnitCompatibilityWarning(column);
    if (unitWarning) throw new Error(`结果“${column.label}”：${unitWarning}`);
  });
  return {
    row_fields: binding.rowFields,
    row_labels: binding.rowLabels,
    row_filters: (binding.rowFilters || []).filter((rule) => binding.rowFields.includes(rule.field)),
    columns: binding.columns.map((column) => ({
      key: column.key,
      label: column.label,
      kind: column.kind,
      measure_field: column.kind === "measure" ? (column.measure_field || null) : null,
      measure_sources: column.kind === "measure" ? (column.measure_sources || []) : [],
      aggregation: column.aggregation || "sum",
      output_unit: column.output_unit || "custom",
      output_unit_label: column.output_unit_label || "",
      factor: Number(column.factor ?? 1),
      filters: column.kind === "measure" ? (column.filters || []).filter((rule) => rule.field) : [],
      formula: column.kind === "formula" ? column.formula : null,
    })),
    include_total: binding.includeTotal,
    decimal_places: binding.decimalPlaces,
    unit_label: binding.unitLabel || "",
    statistic_unit_field: binding.statisticUnitField || null,
    repeat_row: binding.sheet.repeat_row,
    repeat_end_row: binding.sheet.repeat_end_row,
    cells: binding.sheet.cells
      .filter((cell) => cell.binding?.type && !["none", "title"].includes(cell.binding.type))
      .map((cell) => ({ row: cell.row, column: cell.column, binding: cell.binding })),
  };
}

function reportPayload() {
  if (!state.report.tableName) throw new Error("请选择要统计的数据表");
  if (state.report.scopeMode === "batches" && !state.report.batchIds.size) throw new Error("请选择至少一个导入批次，或改为整张数据表");
  const payload = {
    workspace_id: state.workspaceId,
    database_name: state.databaseName,
    table_name: state.report.tableName,
    batch_ids: state.report.scopeMode === "batches" ? [...state.report.batchIds] : [],
    layer_ids: [],
    filters: state.report.filters.filter((item) => item.field),
    statistic_unit: state.report.statisticUnit || currentWorkspace().name,
    version_id: state.report.templateVersionId,
  };
  if (state.report.templateConfig?.layout_only) {
    if (state.report.bindingId) payload.binding_id = state.report.bindingId;
    else payload.runtime_binding = runtimeBindingPayload();
  }
  return payload;
}

function renderFilterRow(rule, index, fieldOptions, scope) {
  const selectedOptions = fieldOptions.replace(
    `value="${escapeHtml(rule.field)}"`,
    `value="${escapeHtml(rule.field)}" selected`,
  );
  return `<div class="filter-row" data-filter-scope="${scope}" data-filter-index="${index}"><label>字段<select data-filter-prop="field"><option value="">请选择</option>${selectedOptions}</select></label><label>条件<select data-filter-prop="op"><option value="eq" ${rule.op === "eq" ? "selected" : ""}>等于</option><option value="neq" ${rule.op === "neq" ? "selected" : ""}>不等于</option><option value="starts_with" ${rule.op === "starts_with" ? "selected" : ""}>开头是</option><option value="not_starts_with" ${rule.op === "not_starts_with" ? "selected" : ""}>开头不是</option><option value="contains" ${rule.op === "contains" ? "selected" : ""}>包含</option></select></label><label>值<input data-filter-prop="value" value="${escapeHtml(rule.value)}"></label><button class="icon-button" data-action="remove-${scope}-filter" data-index="${index}" title="删除条件" aria-label="删除条件">x</button></div>`;
}

function bindFilterInputs(scope) {
  document.querySelectorAll(`[data-filter-scope="${scope}"] [data-filter-prop]`).forEach((input) => {
    input.addEventListener("change", (event) => {
      const row = event.target.closest("[data-filter-index]");
      const target = scope === "report" ? state.report.filters : scope === "designer" ? state.designer.filters : state.browser.filters;
      target[Number(row.dataset.filterIndex)][event.target.dataset.filterProp] = event.target.value;
    });
  });
}

async function previewReport() {
  if (!state.report.templateId) throw new Error("请选择报表模板");
  state.report.preview = await api(`/api/report-templates/${state.report.templateId}/preview`, { method: "POST", body: reportPayload() });
  renderReports();
}

async function exportReport() {
  if (!state.report.templateId) throw new Error("请选择报表模板");
  const response = await fetch(`/api/report-templates/${state.report.templateId}/export`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(reportPayload()) });
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    throw new Error(data.detail || "报表导出失败");
  }
  const blob = await response.blob();
  const disposition = response.headers.get("content-disposition") || "";
  const matched = disposition.match(/filename\*?=(?:UTF-8'')?([^;]+)/i);
  const filename = matched ? decodeURIComponent(matched[1].replaceAll('"', "")) : "report.xlsx";
  const link = document.createElement("a");
  link.href = URL.createObjectURL(blob);
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(link.href);
  toast("Excel 已生成");
}

function renderDesigner() {
  const previousSheetScroll = captureSheetScrollState();
  const designer = state.designer;
  const editing = Boolean(designer.templateId);
  designer.sheet.repeat_row = null;
  designer.sheet.repeat_end_row = null;
  designer.sheet.cells.forEach((cell) => { cell.binding = { type: "none", prefix: "" }; });
  designer.rowField = "";
  designer.rowFields = [];
  designer.rowLabels = [];
  designer.columns = [];
  designer.filters = [];
  pageContent.innerHTML = `
    <div class="page-header"><div><h1>${editing ? "编辑报表" : "设计新报表"}</h1><p>${editing ? "修改版式后保存，系统会保存新版本，原有内容自动保留。" : "先制作 Excel 版式，保存后回到报表页绑定数据并导出。"}</p></div><div class="page-actions"><button class="button secondary" data-action="cancel-template-edit">返回报表</button><button class="button primary" data-action="save-template">保存报表</button></div></div>
    <section class="section designer-source-section"><div class="section-header"><div><h2>版式信息</h2><span class="field-help">${editing ? "版式代码保持不变，名称和 Excel 样式可以调整" : "保存后可在报表中心反复绑定不同数据表"}</span></div></div><div class="section-body"><div class="form-band"><div class="form-grid compact-designer-meta">
      <label>版式代码<input id="designerCode" value="${escapeHtml(designer.code)}" placeholder="例如 E4_LAYOUT" ${editing ? "readonly" : ""}></label>
      <label class="wide">版式名称<input id="designerName" value="${escapeHtml(designer.name)}" placeholder="例如 表 E.4 乔木林各龄组统计表"></label>
    </div></div></div></section>
    ${renderSheetDesignerV2({ bindingMode: false })}`;
  bindDesignerInputs();
  restoreSheetScrollState(previousSheetScroll);
}

function sheetColumnName(index) {
  let value = index;
  let name = "";
  while (value > 0) {
    value -= 1;
    name = String.fromCharCode(65 + (value % 26)) + name;
    value = Math.floor(value / 26);
  }
  return name;
}

function activeSheetWorkspace() {
  return state.page === "reports" && state.report.binding ? state.report.binding : state.designer;
}

function renderActiveSheetPage() {
  if (state.page === "reports") renderReports();
  else renderDesigner();
}

function normalizeSheetSelection() {
  const selection = activeSheetWorkspace().sheet.selection || { startRow: 1, startColumn: 1, endRow: 1, endColumn: 1 };
  return {
    startRow: Math.min(selection.startRow, selection.endRow),
    endRow: Math.max(selection.startRow, selection.endRow),
    startColumn: Math.min(selection.startColumn, selection.endColumn),
    endColumn: Math.max(selection.startColumn, selection.endColumn),
  };
}

function updateSheetSelectionPreview() {
  const selection = normalizeSheetSelection();
  document.querySelectorAll("[data-sheet-row][data-sheet-column]").forEach((cell) => {
    const row = Number(cell.dataset.sheetRow);
    const column = Number(cell.dataset.sheetColumn);
    cell.classList.toggle(
      "selected",
      row >= selection.startRow
        && row <= selection.endRow
        && column >= selection.startColumn
        && column <= selection.endColumn,
    );
  });
  const rangeLabel = selection.startRow === selection.endRow && selection.startColumn === selection.endColumn
    ? cellCoordinate(selection.startRow, selection.startColumn)
    : `${cellCoordinate(selection.startRow, selection.startColumn)}:${cellCoordinate(selection.endRow, selection.endColumn)}`;
  const address = document.querySelector(".sheet-address");
  if (address) address.textContent = rangeLabel;
  const panelTitle = document.querySelector(".cell-binding-panel h3");
  if (panelTitle) panelTitle.textContent = `所选单元格 ${rangeLabel}`;
}

function getSheetCell(row, column, create = false) {
  const workspace = activeSheetWorkspace();
  let cell = workspace.sheet.cells.find((item) => item.row === row && item.column === column);
  if (!cell && create) {
    cell = {
      row,
      column,
      value: "",
      binding: { type: "none", prefix: "" },
      style: {
        bold: false,
        font_size: null,
        horizontal: "center",
        vertical: "center",
        wrap_text: true,
        fill_color: null,
        border: false,
      },
      style_modified: false,
    };
    workspace.sheet.cells.push(cell);
  }
  return cell;
}

function sheetCellDisplay(cell) {
  if (!cell) return "";
  const binding = cell.binding || { type: "none" };
  if (binding.type === "title") return cell.value ?? "";
  if (binding.type === "statistic_unit") return `${binding.prefix || ""}{{统计单位}}`;
  if (binding.type === "unit") return `${binding.prefix || ""}{{计量单位}}`;
  if (binding.type === "row_field") {
    const field = binding.field || activeSheetWorkspace().rowFields[Number(binding.index || 0)] || "";
    return `{{${designerFieldLabel(field)}}}`;
  }
  if (binding.type === "measure") {
    const metric = activeSheetWorkspace().columns.find((column) => column.key === binding.key);
    return `{{${metric?.label || "统计/公式结果"}}}`;
  }
  return cell.value ?? "";
}

function sheetRepeatEnd(sheet) {
  return sheet.repeat_end_row || sheet.repeat_row;
}

function repeatRegionLabel(sheet) {
  if (!sheet.repeat_row) return "尚未设置重复数据区域";
  const end = sheetRepeatEnd(sheet);
  return end === sheet.repeat_row ? `第 ${sheet.repeat_row} 行` : `第 ${sheet.repeat_row} 至 ${end} 行`;
}

const SHEET_FILL_PALETTE = [
  { color: "FFFFFF", label: "白色" },
  { color: "F2F4F3", label: "浅灰" },
  { color: "DCEDE3", label: "浅绿" },
  { color: "A8CFB8", label: "柔绿" },
  { color: "5C9A7D", label: "森绿" },
  { color: "1F7A4D", label: "深绿" },
  { color: "DCEAF7", label: "浅蓝" },
  { color: "91B9DD", label: "柔蓝" },
  { color: "4A7FB0", label: "深蓝" },
  { color: "FFF4C2", label: "浅黄" },
  { color: "F5D76E", label: "明黄" },
  { color: "F7DDDB", label: "浅红" },
  { color: "D98983", label: "柔红" },
  { color: "E8E1F0", label: "浅紫" },
  { color: "8C75A6", label: "深紫" },
];

function normalizedSheetFillColor(value) {
  const color = String(value || "").replace(/[^0-9a-f]/gi, "").slice(-6).toUpperCase();
  return color.length === 6 ? color : "";
}

function renderSheetFillMenu(selectedCell) {
  const current = normalizedSheetFillColor(selectedCell.style?.fill_color);
  const options = SHEET_FILL_PALETTE.map(({ color, label }) => `
    <button class="sheet-fill-option ${current === color ? "selected" : ""}" type="button" data-action="sheet-fill-color" data-color="${color}" title="${label}" aria-label="${label}">
      <span class="sheet-fill-swatch" style="background-color:#${color}"></span>
    </button>`).join("");
  return `<details class="sheet-fill-menu">
    <summary class="sheet-fill-trigger" title="选择所选单元格的填充颜色">
      <span class="sheet-fill-swatch ${current ? "" : "empty"}" ${current ? `style="background-color:#${current}"` : ""}></span>
      <span>填充色</span>
    </summary>
    <div class="sheet-fill-popover">
      <div class="sheet-fill-heading"><strong>填充颜色</strong><span>应用到整个选区</span></div>
      <button class="sheet-fill-clear ${current ? "" : "selected"}" type="button" data-action="sheet-fill-clear">
        <span class="sheet-fill-swatch empty"></span><span>无填充</span>
      </button>
      <div class="sheet-fill-palette">${options}</div>
      <label class="sheet-custom-color"><span>自定义颜色</span><input id="sheetFillColor" class="sheet-color" type="color" value="#${current || "FFFFFF"}" aria-label="自定义填充颜色"></label>
    </div>
  </details>`;
}

function sheetCellInlineStyle(style = {}) {
  const fontName = String(style.font_name || "").replace(/["';]/g, "");
  const hasSides = [style.border_left, style.border_right, style.border_top, style.border_bottom].some((value) => value !== null && value !== undefined);
  const side = (name) => {
    const enabled = hasSides ? style[`border_${name}`] : style.border;
    return enabled ? "1px solid #303833" : "1px solid #cbd2ce";
  };
  return [
    `font-family:${fontName ? `'${fontName}', sans-serif` : "inherit"}`,
    `font-weight:${style.bold ? 700 : 400}`,
    `font-style:${style.italic ? "italic" : "normal"}`,
    `font-size:${style.font_size || 12}px`,
    `color:${style.font_color ? `#${style.font_color}` : "inherit"}`,
    `text-align:${style.horizontal || "center"}`,
    `background:${style.fill_color ? `#${style.fill_color}` : "#fff"}`,
    `border-left:${side("left")}`,
    `border-right:${side("right")}`,
    `border-top:${side("top")}`,
    `border-bottom:${side("bottom")}`,
  ].join(";");
}

function renderSheetDesigner() {
  const sheet = state.designer.sheet;
  const selection = normalizeSheetSelection();
  const selectedCell = getSheetCell(selection.startRow, selection.startColumn, false) || { value: "", binding: { type: "none", prefix: "" }, style: {} };
  const mergeStarts = new Map();
  const mergeCovered = new Set();
  sheet.merges.forEach((merge) => {
    mergeStarts.set(`${merge.start_row}:${merge.start_column}`, merge);
    for (let row = merge.start_row; row <= merge.end_row; row += 1) {
      for (let column = merge.start_column; column <= merge.end_column; column += 1) {
        if (row !== merge.start_row || column !== merge.start_column) mergeCovered.add(`${row}:${column}`);
      }
    }
  });
  const columnHeaders = Array.from({ length: sheet.columns }, (_, index) => `<th class="sheet-column-header">${sheetColumnName(index + 1)}</th>`).join("");
  const columnSizes = Array.from({ length: sheet.columns }, (_, index) => {
    const width = Math.max(60, Math.min(240, Number(sheet.column_widths?.[sheetColumnName(index + 1)] || 13) * 7));
    return `<col style="width:${width}px;min-width:${width}px;max-width:${width}px">`;
  }).join("");
  const rows = [];
  for (let row = 1; row <= sheet.rows; row += 1) {
    const cells = [];
    for (let column = 1; column <= sheet.columns; column += 1) {
      const coordinate = `${row}:${column}`;
      if (mergeCovered.has(coordinate)) continue;
      const merge = mergeStarts.get(coordinate);
      const cell = getSheetCell(row, column, false);
      const style = cell?.style || {};
      const selected = row >= selection.startRow && row <= selection.endRow && column >= selection.startColumn && column <= selection.endColumn;
      const bound = cell?.binding?.type && cell.binding.type !== "none";
      const repeated = sheet.repeat_row && row >= sheet.repeat_row && row <= sheetRepeatEnd(sheet);
      cells.push(`<td class="sheet-cell ${selected ? "selected" : ""} ${bound ? "bound" : ""} ${repeated ? "repeat-row" : ""}" data-sheet-row="${row}" data-sheet-column="${column}" ${merge ? `rowspan="${merge.end_row - merge.start_row + 1}" colspan="${merge.end_column - merge.start_column + 1}"` : ""} style="${sheetCellInlineStyle(style)}">${escapeHtml(sheetCellDisplay(cell))}</td>`);
    }
    rows.push(`<tr style="height:${Number(sheet.row_heights?.[String(row)] || 38)}px"><th class="sheet-row-header">${row}</th>${cells.join("")}</tr>`);
  }
  const binding = selectedCell.binding || { type: "none", prefix: "" };
  const bindingHelp = {
    none: "这里填写固定表头、说明文字或留空，导出多少次都不会变化。",
    statistic_unit: "导出时自动使用上方设置或数据库字段取得的统计单位。",
    unit: "导出时自动使用上方“计量单位”的内容，例如百公顷、立方米。",
    row_field: "用于权属、林种等分组名称。请把它放在重复数据行中，每组数据会自动替换。",
    measure: "用于面积、蓄积、合计、覆盖率等输出结果。它可以直接汇总数据库字段，也可以引用表内其它结果格做加减乘除。",
  }[binding.type] || "选择这个单元格在导出时应当显示的数据。";
  const rangeLabel = selection.startRow === selection.endRow && selection.startColumn === selection.endColumn ? `${sheetColumnName(selection.startColumn)}${selection.startRow}` : `${sheetColumnName(selection.startColumn)}${selection.startRow}:${sheetColumnName(selection.endColumn)}${selection.endRow}`;
  return `<section class="section"><div class="section-header"><h2>Excel 式版面设计</h2><div class="page-actions"><input id="layoutFile" type="file" accept=".xls,.xlsx" hidden><button class="button secondary small" data-action="choose-layout-file" title="支持旧版 .xls 和新版 .xlsx">导入 Excel（XLS/XLSX）</button><button class="button secondary small" data-action="reset-sheet">新建空白表</button></div></div><div class="section-body"><div class="sheet-toolbar"><span class="sheet-address">${rangeLabel}</span><button class="button secondary small" data-action="sheet-add-row">增加行</button><button class="button secondary small" data-action="sheet-delete-row">删除行</button><button class="button secondary small" data-action="sheet-add-column">增加列</button><button class="button secondary small" data-action="sheet-delete-column">删除列</button><button class="button secondary small" data-action="sheet-merge" title="可继续向外选择，已有合并区域会自动扩大">合并</button><button class="button secondary small" data-action="sheet-unmerge">取消合并</button><button class="icon-button ${selectedCell.style?.bold ? "active" : ""}" data-action="sheet-bold" title="粗体" aria-label="粗体"><strong>B</strong></button><select id="sheetFontSize" class="sheet-font-size" title="字号" aria-label="字号"><option value="">字号</option>${[9, 10, 11, 12, 14, 16, 18, 20].map((size) => `<option value="${size}" ${Number(selectedCell.style?.font_size) === size ? "selected" : ""}>${size}</option>`).join("")}</select><input id="sheetFillColor" class="sheet-color" type="color" value="#${selectedCell.style?.fill_color || "ffffff"}" title="填充颜色" aria-label="填充颜色"><button class="icon-button ${selectedCell.style?.border === false ? "" : "active"}" data-action="sheet-border" title="边框" aria-label="边框">□</button><button class="icon-button" data-action="sheet-align-left" title="左对齐" aria-label="左对齐">≡</button><button class="icon-button" data-action="sheet-align-center" title="居中" aria-label="居中">≣</button><button class="icon-button" data-action="sheet-align-right" title="右对齐" aria-label="右对齐">≡</button><button class="button secondary small ${sheet.repeat_row === selection.startRow ? "active" : ""}" data-action="sheet-repeat-row" title="导出时按每组统计结果复制这一行">设为重复数据行</button></div><div class="sheet-designer-layout"><div class="sheet-scroll"><table class="sheet-canvas-table"><colgroup><col class="sheet-row-number-col">${columnSizes}</colgroup><thead><tr><th class="sheet-corner"></th>${columnHeaders}</tr></thead><tbody>${rows.join("")}</tbody></table></div><aside class="cell-binding-panel"><h3>所选单元格 ${rangeLabel}</h3>${binding.type === "none" ? `<label>固定文字<input id="sheetCellValue" value="${escapeHtml(selectedCell.value ?? "")}" placeholder="例如 合计、面积、蓄积"></label>` : `<div class="binding-preview"><span>单元格预览</span><strong>${escapeHtml(sheetCellDisplay(selectedCell))}</strong></div>`}<label>导出时填入什么<select id="sheetBindingType"><option value="none" ${binding.type === "none" ? "selected" : ""}>手动文字或留空（不会变化）</option><option value="statistic_unit" ${binding.type === "statistic_unit" ? "selected" : ""}>基本信息：统计单位</option><option value="unit" ${binding.type === "unit" ? "selected" : ""}>基本信息：计量单位</option><option value="row_field" ${binding.type === "row_field" ? "selected" : ""}>数据行：分类值（权属、林种等）</option><option value="measure" ${binding.type === "measure" ? "selected" : ""}>数据行：汇总结果（面积、蓄积等）</option></select></label><p class="binding-help">${escapeHtml(bindingHelp)}</p>${binding.type === "row_field" ? `<label>选择哪个分类值<select id="sheetBindingIndex">${state.designer.rowFields.map((field, index) => `<option value="${index}" ${Number(binding.index || 0) === index ? "selected" : ""}>${escapeHtml(state.designer.rowLabels[index] || field)}</option>`).join("") || '<option value="">请先添加分类字段</option>'}</select></label>` : ""}${binding.type === "measure" ? `<label>选择哪个汇总结果<select id="sheetBindingKey"><option value="">请选择</option>${state.designer.columns.map((column) => `<option value="${escapeHtml(column.key)}" ${binding.key === column.key ? "selected" : ""}>${escapeHtml(column.label)} (${escapeHtml(column.key)})</option>`).join("")}</select></label>` : ""}${["statistic_unit", "unit"].includes(binding.type) ? `<label>固定前缀文字<input id="sheetBindingPrefix" value="${escapeHtml(binding.prefix || "")}" placeholder="例如 统计单位："></label>` : ""}<div class="cell-size-grid"><label>当前行高<input id="sheetRowHeight" type="number" min="10" max="200" value="${Number(sheet.row_heights?.[String(selection.startRow)] || 38)}"></label><label>当前列宽<input id="sheetColumnWidth" type="number" min="4" max="50" value="${Number(sheet.column_widths?.[sheetColumnName(selection.startColumn)] || 13)}"></label></div><div class="binding-note"><strong>${sheet.repeat_row ? `第 ${sheet.repeat_row} 行是重复数据行` : "尚未设置重复数据行"}</strong><span>只有会随分组变化的“分类值”和“汇总结果”需要放在重复数据行。版式名称会由系统自动放在表格上方，单位和固定表头不需要放在重复区域。</span></div></aside></div></div></section>`;
}

function sheetBindingFieldName(binding) {
  if (!binding || binding.type !== "row_field") return "";
  return binding.field || activeSheetWorkspace().rowFields[Number(binding.index || 0)] || "";
}

function designerFieldLabel(name) {
  const field = activeSheetWorkspace().fields.find((item) => fieldName(item) === name);
  return field?.label || name || "分类";
}

function dictionaryDescendantValues(field, value) {
  const workspace = activeSheetWorkspace();
  const metadata = workspace.valueMetadata?.[field] || {};
  const descendants = [];
  const pending = [String(value)];
  const seen = new Set(pending);
  while (pending.length) {
    const parent = pending.shift();
    Object.entries(metadata).forEach(([candidate, item]) => {
      if (String(item.parent_code || "") !== parent || seen.has(candidate)) return;
      seen.add(candidate);
      descendants.push(candidate);
      pending.push(candidate);
    });
  }
  (workspace.valueOptions?.[field] || []).forEach((candidate) => {
    if (candidate !== String(value) && candidate.startsWith(String(value)) && !seen.has(candidate)) {
      seen.add(candidate);
      descendants.push(candidate);
    }
  });
  return descendants;
}

function syncDictionaryBranchCheckboxes(container, field) {
  const metadata = activeSheetWorkspace().valueMetadata?.[field] || {};
  const boxes = new Map(
    [...container.querySelectorAll("[data-column-filter-choice]")].map((item) => [item.value, item]),
  );
  [...boxes.entries()]
    .sort((first, second) => Number(metadata[second[0]]?.level || 0) - Number(metadata[first[0]]?.level || 0))
    .forEach(([value, box]) => {
      const children = [...boxes.entries()]
        .filter(([candidate]) => String(metadata[candidate]?.parent_code || "") === value)
        .map(([, child]) => child);
      if (!children.length) return;
      const allChecked = children.every((child) => child.checked && !child.indeterminate);
      const someChecked = children.some((child) => child.checked || child.indeterminate);
      box.checked = allChecked;
      box.indeterminate = !allChecked && someChecked;
    });
}

function rowGroupFilter(field) {
  return (activeSheetWorkspace().rowFilters || []).find((rule) => rule.field === field && rule.op === "in") || null;
}

function currentGroupValues(field) {
  const workspace = activeSheetWorkspace();
  const metadata = workspace.valueMetadata?.[field] || {};
  return (workspace.valueOptions?.[field] || []).filter((value) => metadata[value]?.present !== false);
}

function renderRowGroupValuePicker(field) {
  if (!field) return "";
  const workspace = activeSheetWorkspace();
  const values = currentGroupValues(field);
  const labels = workspace.valueLabels?.[field] || {};
  if (!Object.hasOwn(workspace.valueOptions || {}, field)) {
    return '<div class="group-value-picker"><span class="field-help">正在读取该字段的现有分类……</span></div>';
  }
  if (!values.length) {
    return '<div class="group-value-picker"><span class="field-help">当前数据表中没有可用于分组的非空值。</span></div>';
  }
  const filter = rowGroupFilter(field);
  const selected = new Set(filter ? normalizeFilterValues(filter.value) : values);
  return `<div class="group-value-picker"><div class="condition-picker-head"><div><strong>输出哪些${escapeHtml(designerFieldLabel(field))}类别</strong><span>不筛选时默认输出全部现有类别</span></div><span>${filter ? `已选 ${selected.size}/${values.length}` : `全部 ${values.length} 类`}</span></div><div class="group-value-grid">${values.map((value) => `<label title="${escapeHtml(displayDictionaryValue(value, labels))}"><input type="checkbox" data-row-group-choice data-group-field="${escapeHtml(field)}" value="${escapeHtml(value)}" ${selected.has(value) ? "checked" : ""}><span>${escapeHtml(displayDictionaryValue(value, labels))}</span></label>`).join("")}</div></div>`;
}

function syncDesignerRowFieldsFromSheet() {
  const workspace = activeSheetWorkspace();
  const previousFields = [...workspace.rowFields];
  const bindings = workspace.sheet.cells
    .filter((cell) => cell.binding?.type === "row_field")
    .sort((first, second) => first.column - second.column || first.row - second.row);
  const fields = [];
  bindings.forEach((cell) => {
    const field = cell.binding.field || previousFields[Number(cell.binding.index || 0)] || "";
    if (field && !fields.includes(field)) fields.push(field);
    cell.binding.field = field;
  });
  bindings.forEach((cell) => {
    cell.binding.index = Math.max(0, fields.indexOf(cell.binding.field));
  });
  workspace.rowFields = fields;
  workspace.rowLabels = fields.map(designerFieldLabel);
  workspace.rowFilters = (workspace.rowFilters || []).filter((rule) => fields.includes(rule.field));
  workspace.rowField = fields[0] || "";
  workspace.rowLabel = workspace.rowLabels[0] || "分类";
}

function removeUnusedDesignerColumns() {
  const workspace = activeSheetWorkspace();
  const needed = new Set(
    workspace.sheet.cells
      .filter((cell) => cell.binding?.type === "measure" && cell.binding.key)
      .map((cell) => cell.binding.key),
  );
  let changed = true;
  while (changed) {
    changed = false;
    workspace.columns.forEach((column) => {
      if (!needed.has(column.key) || column.kind !== "formula") return;
      (column.formula?.refs || []).forEach((key) => {
        if (!needed.has(key)) {
          needed.add(key);
          changed = true;
        }
      });
    });
  }
  workspace.columns = workspace.columns.filter((column) => needed.has(column.key));
}

function cellCoordinate(row, column) {
  return `${sheetColumnName(column)}${row}`;
}

function inferMetricLabel(row, column) {
  const workspace = activeSheetWorkspace();
  for (let candidateRow = row - 1; candidateRow >= 1; candidateRow -= 1) {
    const merge = workspace.sheet.merges.find(
      (item) => item.start_row <= candidateRow && item.end_row >= candidateRow && item.start_column <= column && item.end_column >= column,
    );
    const cell = merge
      ? getSheetCell(merge.start_row, merge.start_column, false)
      : getSheetCell(candidateRow, column, false);
    if (cell?.value !== null && cell?.value !== undefined && String(cell.value).trim()) {
      return String(cell.value).trim().slice(0, 180);
    }
  }
  return `${cellCoordinate(row, column)} 统计值`;
}

function inferredFormulaDefaults(label) {
  const text = String(label || "").trim();
  if (/(覆盖率|比率|占比|比例|率|%)$/.test(text)) return { isFormula: true, op: "divide", output_unit: "percent" };
  if (/(总计|合计|小计|总数)$/.test(text)) return { isFormula: true, op: "sum", output_unit: "custom" };
  return { isFormula: false, op: "sum", output_unit: "custom" };
}

function setRepeatRegion(startRow, endRow = startRow) {
  const sheet = activeSheetWorkspace().sheet;
  let start = Math.min(startRow, endRow);
  let end = Math.max(startRow, endRow);
  let changed = true;
  while (changed) {
    changed = false;
    sheet.merges.forEach((merge) => {
      if (merge.end_row < start || merge.start_row > end) return;
      const nextStart = Math.min(start, merge.start_row);
      const nextEnd = Math.max(end, merge.end_row);
      if (nextStart !== start || nextEnd !== end) {
        start = nextStart;
        end = nextEnd;
        changed = true;
      }
    });
  }
  sheet.repeat_row = start;
  sheet.repeat_end_row = end;
}

function canBindDynamicCell(row, column) {
  const sheet = activeSheetWorkspace().sheet;
  const start = sheet.repeat_row ? Math.min(sheet.repeat_row, row) : row;
  const end = sheet.repeat_row ? Math.max(sheetRepeatEnd(sheet), row) : row;
  setRepeatRegion(start, end);
  sheet.selection = { startRow: row, startColumn: column, endRow: row, endColumn: column };
  return true;
}

function ensureMetricForCell(cell, row, column) {
  const workspace = activeSheetWorkspace();
  if (cell.binding?.key) {
    const existingIndex = workspace.columns.findIndex((item) => item.key === cell.binding.key);
    if (existingIndex >= 0) return existingIndex;
  }
  const baseKey = `cell_${sheetColumnName(column).toLowerCase()}${row}`;
  let key = baseKey;
  let suffix = 2;
  while (workspace.columns.some((item) => item.key === key)) {
    key = `${baseKey}_${suffix}`;
    suffix += 1;
  }
  const label = inferMetricLabel(row, column);
  const formulaDefaults = inferredFormulaDefaults(label);
  workspace.columns.push({
    key,
    label,
    kind: formulaDefaults.isFormula ? "formula" : "measure",
    measure_field: "",
    measure_sources: [],
    aggregation: "sum",
    output_unit: formulaDefaults.output_unit,
    factor: 1,
    filters: [],
    formula: formulaDefaults.isFormula ? { op: formulaDefaults.op, refs: [] } : null,
  });
  cell.binding = { type: "measure", key, prefix: "" };
  return workspace.columns.length - 1;
}

function metricCellCoordinate(key) {
  const cell = activeSheetWorkspace().sheet.cells.find((item) => item.binding?.type === "measure" && item.binding.key === key);
  return cell ? cellCoordinate(cell.row, cell.column) : "";
}

function formulaDependsOn(startKey, targetKey, visited = new Set()) {
  if (startKey === targetKey) return true;
  if (visited.has(startKey)) return false;
  visited.add(startKey);
  const column = activeSheetWorkspace().columns.find((item) => item.key === startKey);
  if (column?.kind !== "formula") return false;
  return (column.formula?.refs || []).some((key) => formulaDependsOn(key, targetKey, new Set(visited)));
}

function formulaLeafKeys(key, visited = new Set()) {
  if (visited.has(key)) return new Set();
  visited.add(key);
  const column = activeSheetWorkspace().columns.find((item) => item.key === key);
  if (!column || column.kind !== "formula" || !(column.formula?.refs || []).length) return new Set([key]);
  const leaves = new Set();
  column.formula.refs.forEach((reference) => formulaLeafKeys(reference, new Set(visited)).forEach((leaf) => leaves.add(leaf)));
  return leaves;
}

function formulaOverlapWarning(column) {
  if (column?.kind !== "formula" || !["sum", "add"].includes(column.formula?.op)) return "";
  const workspace = activeSheetWorkspace();
  const label = (key) => workspace.columns.find((item) => item.key === key)?.label || key;
  const owners = new Map();
  const overlaps = [];
  const leafColumns = [];
  (column.formula?.refs || []).forEach((reference) => {
    formulaLeafKeys(reference).forEach((leaf) => {
      if (owners.has(leaf)) overlaps.push({ leaf, first: owners.get(leaf), second: reference });
      else owners.set(leaf, reference);
      const leafColumn = workspace.columns.find((item) => item.key === leaf);
      if (leafColumn?.kind === "measure") leafColumns.push({ key: leaf, column: leafColumn });
    });
  });
  if (overlaps.length) {
    const item = overlaps[0];
    return `“${label(item.first)}”和“${label(item.second)}”都已包含“${label(item.leaf)}”，相加会重复统计。请保留小计或它内部的明细之一。`;
  }
  const measureSignature = (item) => JSON.stringify({
    aggregation: item.aggregation || "sum",
    measure_field: item.measure_field || "",
    sources: (item.measure_sources || []).map((source) => ({
      field: source.field || "",
      unit: source.unit || "custom",
      factor: Number(source.factor ?? 1),
      zero_is_null: source.zero_is_null !== false,
    })),
  });
  for (let index = 0; index < leafColumns.length; index += 1) {
    for (let otherIndex = index + 1; otherIndex < leafColumns.length; otherIndex += 1) {
      const first = leafColumns[index];
      const second = leafColumns[otherIndex];
      if (measureSignature(first.column) !== measureSignature(second.column)) continue;
      const firstFilters = first.column.filters || [];
      const secondFilters = second.column.filters || [];
      const firstBroad = firstFilters.length === 0 && secondFilters.length > 0;
      const secondBroad = secondFilters.length === 0 && firstFilters.length > 0;
      if (!firstBroad && !secondBroad) continue;
      const broad = firstBroad ? first : second;
      const child = firstBroad ? second : first;
      return `“${label(broad.key)}”没有分类筛选，通常已经包含“${label(child.key)}”；两者相加可能重复统计。总计建议只选明细项，或只选已汇总的小计。`;
    }
  }
  return "";
}

function formulaRatioWarning(column) {
  if (column?.kind !== "formula" || column.formula?.op !== "divide") return "";
  const refs = column.formula?.refs || [];
  if (refs.length !== 2) return "";
  const workspace = activeSheetWorkspace();
  const label = (key) => String(workspace.columns.find((item) => item.key === key)?.label || key);
  const resultLabel = String(column.label || "");
  if (!/(覆盖率|比率|占比|比例|率|%)/.test(resultLabel)) return "";
  const numeratorLabel = label(refs[0]);
  const denominatorLabel = label(refs[1]);
  const numeratorLooksTotal = /(土地总面积|总面积|全部|总计|合计)/.test(numeratorLabel);
  const denominatorLooksCovered = /(森林|林地|覆盖|乔木|竹林|灌木)/.test(denominatorLabel);
  if (numeratorLooksTotal && denominatorLooksCovered) {
    return `“${numeratorLabel} ÷ ${denominatorLabel}”看起来像分子分母选反了。覆盖率通常应先选森林面积或覆盖面积，再选土地总面积。`;
  }
  return "";
}

function renderFormulaRefOrderControls(column, columnIndex) {
  const refs = column.formula?.refs || [];
  if (!refs.length) return "";
  const workspace = activeSheetWorkspace();
  const items = refs.map((key, index) => {
    const reference = workspace.columns.find((item) => item.key === key);
    const coordinate = metricCellCoordinate(key) || "?格";
    const role = column.formula?.op === "divide"
      ? (index === 0 ? "分子" : index === 1 ? "分母" : `第 ${index + 1} 项`)
      : `第 ${index + 1} 项`;
    return `<div class="formula-order-item">
      <div><strong>${escapeHtml(role)}</strong><span>${escapeHtml(coordinate)} · ${escapeHtml(reference?.label || key)}</span></div>
      <div class="formula-order-actions">
        <button type="button" class="icon-button" data-action="move-formula-ref-up" data-column-index="${columnIndex}" data-ref-index="${index}" title="向前移动" aria-label="向前移动" ${index ? "" : "disabled"}>↑</button>
        <button type="button" class="icon-button" data-action="move-formula-ref-down" data-column-index="${columnIndex}" data-ref-index="${index}" title="向后移动" aria-label="向后移动" ${index < refs.length - 1 ? "" : "disabled"}>↓</button>
        <button type="button" class="icon-button" data-action="remove-formula-ref" data-column-index="${columnIndex}" data-ref-index="${index}" title="移除引用" aria-label="移除引用">x</button>
      </div>
    </div>`;
  }).join("");
  const swap = column.formula?.op === "divide" && refs.length === 2
    ? '<button type="button" class="button secondary small" data-action="swap-formula-division" data-column-index="' + columnIndex + '">交换分子分母</button>'
    : "";
  return `<div class="formula-order-card">
    <div class="formula-order-head"><div><strong>已选计算顺序</strong><span>${column.formula?.op === "divide" ? "覆盖率通常是：森林面积作为分子，土地总面积作为分母。" : "可用上移、下移调整加减乘除的计算顺序。"}</span></div>${swap}</div>
    <div class="formula-order-list">${items}</div>
  </div>`;
}

function filterOperatorLabel(op) {
  return { eq: "=", neq: "≠", in: "属于", contains: "包含", starts_with: "编码开头是", not_starts_with: "编码开头不是" }[op] || op;
}

function filterRuleSummary(rule, index) {
  const rawValue = Array.isArray(rule.value) ? rule.value.join("、") : rule.value;
  const scopeLabel = rule.scope === "pre" ? "先限定" : "再汇总";
  return `${scopeLabel} ${designerFieldLabel(rule.field)} ${filterOperatorLabel(rule.op)} ${rawValue || "未选择"}`;
}

function previousMeasureRule(columnIndex) {
  const workspace = activeSheetWorkspace();
  const current = workspace.columns[columnIndex];
  const currentCell = workspace.sheet.cells.find((cell) => cell.binding?.type === "measure" && cell.binding.key === current?.key);
  if (!currentCell) return null;
  const candidate = workspace.sheet.cells
    .filter((cell) => cell.row === currentCell.row && cell.column < currentCell.column && cell.binding?.type === "measure")
    .sort((first, second) => second.column - first.column)
    .map((cell) => ({ cell, index: workspace.columns.findIndex((item) => item.key === cell.binding.key) }))
    .find((item) => item.index >= 0 && workspace.columns[item.index].kind === "measure");
  return candidate ? { index: candidate.index, column: workspace.columns[candidate.index] } : null;
}

function metricCalculationSummary(column) {
  const workspace = activeSheetWorkspace();
  const grouping = workspace.rowFields.length
    ? `按 ${workspace.rowLabels.join(" + ")} 分组`
    : "整表不分组";
  if (column.kind === "formula") {
    const refs = (column.formula?.refs || []).map((key) => {
      const label = workspace.columns.find((item) => item.key === key)?.label || key;
      return `${metricCellCoordinate(key) || "?格"} ${label}`;
    });
    const operation = { sum: "相加", add: "相加", subtract: "相减", multiply: "相乘", divide: "相除" }[column.formula?.op] || "计算";
    return `${grouping}；${refs.length ? refs.join(` ${operation} `) : "尚未选择参与计算的结果格"}`;
  }
  const sources = effectiveMeasureSources(column);
  const field = column.aggregation === "count"
    ? "记录"
    : sources.length
      ? sources.map((source) => `${designerFieldLabel(source.field)}（${measureUnitDisplay(source.unit, source.unit_label)}）`).join(" → ")
      : "未选择面积/数值字段";
  const conditions = (column.filters || [])
    .filter((rule) => rule.field)
    .map(filterRuleSummary);
  const outputUnit = measureUnitDefinition(column.output_unit);
  const knownSourceUnit = sources.map((source) => measureUnitDefinition(source.unit)).find((unit) => unit.dimension);
  const normalization = knownSourceUnit
    ? `各来源先换算为${knownSourceUnit.baseLabel}，汇总后输出为${outputUnit.dimension ? outputUnit.label : `${measureUnitDisplay(column.output_unit, column.output_unit_label)} × ${measureOutputFactor(column)}`}`
    : `按各来源系数换算，汇总后 × ${measureOutputFactor(column)}`;
  const aggregationLabel = column.aggregation === "average" ? "求平均值" : "求和";
  const calculation = column.aggregation === "count"
    ? "统计记录数"
    : sources.length > 1
      ? `每条记录按优先级从 ${field} 取第一个有效值，再${aggregationLabel}；${normalization}`
      : `对 ${field} ${aggregationLabel}；${normalization}`;
  return `${grouping}；${conditions.length ? `${conditions.join(" → ")}；` : ""}${calculation}`;
}

function effectiveMeasureSources(column) {
  if (column.measure_sources?.length) {
    return column.measure_sources.map((source) => ({
      field: source.field,
      unit: source.unit || "custom",
      unit_label: source.unit_label || "",
      factor: measureSourceFactor(source),
      zero_is_null: source.zero_is_null !== false,
    }));
  }
  return column.measure_field
    ? [{ field: column.measure_field, unit: "custom", unit_label: "", factor: 1, zero_is_null: true }]
    : [];
}

function makeMeasureSourcesEditable(column) {
  column.measure_sources = effectiveMeasureSources(column);
  column.measure_field = column.measure_sources[0]?.field || "";
  return column.measure_sources;
}

function renderMeasureSourceEditor(column, columnIndex) {
  const workspace = activeSheetWorkspace();
  const sources = effectiveMeasureSources(column);
  const selected = new Set(sources.map((source) => source.field));
  const availableOptions = workspace.fields
    .filter((field) => ["number", "integer"].includes(field.data_type || field.category))
    .filter((field) => !selected.has(fieldName(field)))
    .map((field) => `<option value="${escapeHtml(fieldName(field))}">${escapeHtml(field.label || fieldName(field))} (${escapeHtml(fieldName(field))})</option>`)
    .join("");
  const rows = sources.map((source, sourceIndex) => `<div class="measure-source-row" data-column-index="${columnIndex}" data-measure-source-index="${sourceIndex}">
      <span class="measure-source-order">${sourceIndex + 1}</span>
      <div class="measure-source-name"><strong>${escapeHtml(designerFieldLabel(source.field))}</strong><span>${escapeHtml(source.field)}</span></div>
      <label class="measure-source-unit">原始单位<select data-measure-source-prop="unit">${measureUnitOptions(source.unit)}</select></label>
      ${source.unit === "custom" ? `<label class="measure-source-custom-unit">单位名称<input data-measure-source-prop="unit_label" value="${escapeHtml(source.unit_label || "")}" placeholder="例如 指数、元/亩"></label>` : ""}
      <label class="measure-source-factor">换到基础单位 ×<input type="number" step="any" data-measure-source-prop="factor" value="${measureSourceFactor(source)}" ${source.unit && source.unit !== "custom" ? "readonly" : ""}></label>
      <label class="measure-source-zero"><input type="checkbox" data-measure-source-prop="zero_is_null" ${source.zero_is_null !== false ? "checked" : ""}><span>零值跳过</span></label>
      <div class="measure-source-actions"><button type="button" class="icon-button" data-action="move-metric-source-up" data-column-index="${columnIndex}" data-source-index="${sourceIndex}" title="提高优先级" aria-label="提高优先级" ${sourceIndex ? "" : "disabled"}>↑</button><button type="button" class="icon-button" data-action="move-metric-source-down" data-column-index="${columnIndex}" data-source-index="${sourceIndex}" title="降低优先级" aria-label="降低优先级" ${sourceIndex < sources.length - 1 ? "" : "disabled"}>↓</button><button type="button" class="icon-button" data-action="remove-metric-source" data-column-index="${columnIndex}" data-source-index="${sourceIndex}" title="移除数值来源" aria-label="移除数值来源">x</button></div>
    </div>`).join("");
  return `<div class="measure-source-editor"><div class="measure-source-heading"><div><span class="control-label">要汇总的数值（面积、蓄积、株数等）</span><span class="field-help">“林地、草地、国有”等属于下方分类条件，不会出现在这里。多个数值来源按顺序取每条记录的第一个有效值。</span></div></div><div class="measure-source-list">${rows || '<div class="measure-source-empty">尚未选择面积、蓄积或株数来源字段</div>'}</div><div class="measure-source-add"><select id="metricSourceField-${columnIndex}"><option value="">选择面积或其他数值字段</option>${availableOptions}</select><button type="button" class="button secondary small" data-action="add-metric-source" data-column-index="${columnIndex}" ${availableOptions ? "" : "disabled"}>添加来源</button></div></div>`;
}

function renderCellMetricEditor(column, columnIndex) {
  if (!column || columnIndex < 0) return '<div class="binding-warning">这个统计规则不存在，请重新选择“统计/公式结果”。</div>';
  const isFormula = column.kind === "formula";
  const workspace = activeSheetWorkspace();
  const refs = workspace.columns
    .filter((item, index) => index !== columnIndex)
    .map((item) => {
      const createsCycle = formulaDependsOn(item.key, column.key);
      const coordinate = metricCellCoordinate(item.key) || "?格";
      const detail = item.kind === "formula" ? `小计/公式：${(item.formula?.refs || []).map((key) => workspace.columns.find((entry) => entry.key === key)?.label || key).join(" + ") || "未设置"}` : `数据库筛选汇总，${(item.filters || []).length} 层条件`;
      return `<label class="formula-ref-option ${createsCycle ? "disabled" : ""}" title="${createsCycle ? "选择该格会形成循环引用" : ""}"><input type="checkbox" class="formula-ref" data-column-index="${columnIndex}" value="${escapeHtml(item.key)}" ${(column.formula?.refs || []).includes(item.key) ? "checked" : ""} ${createsCycle ? "disabled" : ""}><span><strong>${escapeHtml(coordinate)} · ${escapeHtml(item.label || item.key)}</strong><small>${escapeHtml(detail)}</small></span></label>`;
    })
    .join("");
  const groupingText = workspace.rowFields.length
    ? `按 ${workspace.rowLabels.join(" + ")} 的每种组合生成一行`
    : "不分组，只生成一行总数";
  const overlapWarning = formulaOverlapWarning(column);
  const ratioWarning = formulaRatioWarning(column);
  const unitWarning = measureUnitCompatibilityWarning(column);
  const previous = !isFormula ? previousMeasureRule(columnIndex) : null;
  const sourceEditor = column.aggregation === "count" ? '<div class="binding-note"><strong>当前按记录计数</strong><span>计数不需要选择面积、蓄积或株数来源字段。</span></div>' : renderMeasureSourceEditor(column, columnIndex);
  const outputUnit = column.output_unit || "custom";
  const outputDefinition = measureUnitDefinition(outputUnit);
  const outputConversionControl = outputUnit === "custom"
    ? `<div class="custom-output-unit"><label>输出单位名称<input data-column-prop="output_unit_label" value="${escapeHtml(column.output_unit_label || "")}" placeholder="例如 指数、元/亩、无单位"></label><label>汇总结果乘数<input type="number" step="any" data-column-prop="factor" value="${column.factor ?? 1}"></label><span>最终结果 = 汇总值 × 这个乘数；不需要换算时填写 1。</span></div>`
    : `<div class="unit-conversion-note"><strong>汇总后自动换算为${outputDefinition.label}</strong><span>统一基础值 × ${measureOutputFactor(column)}</span></div>`;
  const formulaOpSymbol = { sum: " + ", add: " + ", subtract: " - ", multiply: " × ", divide: " ÷ " }[column.formula?.op] || " ? ";
  const formulaOrder = (column.formula?.refs || []).map((key, index) => {
    const reference = workspace.columns.find((item) => item.key === key);
    const coordinate = metricCellCoordinate(key) || "?格";
    const role = column.formula?.op === "divide" ? (index === 0 ? "分子" : index === 1 ? "分母" : `第 ${index + 1} 项`) : `第 ${index + 1} 项`;
    return `${role}：${coordinate} ${reference?.label || key}`;
  });
  const formulaOrderSummary = formulaOrder.length
    ? `<div class="binding-note"><strong>当前计算顺序</strong><span>${escapeHtml(formulaOrder.join(formulaOpSymbol))}</span></div>`
    : "";
  const formulaOrderControls = renderFormulaRefOrderControls(column, columnIndex);
  const formulaControls = `<div class="metric-mode-note"><div><strong>当前格按表内结果公式计算</strong><span>它不直接读取数据库字段，而是引用已经绑定好的结果格。森林覆盖率通常是“森林面积 ÷ 土地总面积”，输出单位选择百分比。</span></div></div><label>运算方式<select data-column-prop="formula_op"><option value="sum" ${column.formula?.op === "sum" ? "selected" : ""}>相加</option><option value="subtract" ${column.formula?.op === "subtract" ? "selected" : ""}>依次相减</option><option value="multiply" ${column.formula?.op === "multiply" ? "selected" : ""}>相乘</option><option value="divide" ${column.formula?.op === "divide" ? "selected" : ""}>相除/计算比率</option></select></label><div><span class="control-label">选择参与计算的结果格</span><span class="field-help">${column.formula?.op === "divide" ? "除法只能选择两个结果格：先选分子，再选分母。例如先选森林面积，再选土地总面积。" : "可多选林地、草地、湿地、其他土地等结果；每个土地权属分组都会分别计算。"}</span><div class="formula-ref-picker compact" data-preserve-scroll="formula-refs-${columnIndex}">${refs || '<span class="field-help">请先绑定其他数据库汇总结果，例如土地总面积、森林面积。</span>'}</div></div>${formulaOrderSummary}${formulaOrderControls}${column.formula?.op === "divide" ? `<label>除法结果显示为<select data-column-prop="output_unit">${ratioUnitOptions(outputUnit)}</select></label>${outputConversionControl}<div class="binding-note"><strong>森林覆盖率这样绑定</strong><span>结果来源选“由表内结果公式计算”，运算方式选“相除/计算比率”，参与计算选择：森林面积 ÷ 土地总面积；输出选择“百分比（%）”。</span></div>` : ""}${ratioWarning ? `<div class="binding-warning">${escapeHtml(ratioWarning)}</div>` : ""}${overlapWarning ? `<div class="binding-warning">${escapeHtml(overlapWarning)}</div>` : ""}`;
  const measureControls = `<div class="binding-step-note"><strong>1. 这个结果格要输出什么数字</strong><span>例如“乔木林面积”应选择小班面积、图斑面积等数值字段；DLMC、DLBM 这类分类字段放在后面的筛选里使用。</span></div><div class="metric-grid"><label>数字怎么汇总<select data-column-prop="aggregation"><option value="sum" ${column.aggregation === "sum" ? "selected" : ""}>数值求和</option><option value="average" ${column.aggregation === "average" ? "selected" : ""}>求平均值</option><option value="count" ${column.aggregation === "count" ? "selected" : ""}>只统计记录数</option></select></label>${column.aggregation === "count" ? "" : `<label>输出单位<select data-column-prop="output_unit">${measureUnitOptions(outputUnit)}</select></label>`}</div>${column.aggregation === "average" ? '<div class="binding-note"><strong>平均值适合已有比率字段</strong><span>总体覆盖率等指标通常应使用“分子汇总 ÷ 分母汇总”，不要简单平均各条记录。</span></div>' : ""}${sourceEditor}${column.aggregation === "count" ? "" : outputConversionControl}${unitWarning ? `<div class="binding-warning">${escapeHtml(unitWarning)}</div>` : ""}${previous ? `<button type="button" class="button secondary small copy-rule-button" data-action="copy-previous-metric-rule" data-column-index="${columnIndex}" data-source-index="${previous.index}">沿用左侧“${escapeHtml(previous.column.label)}”的字段、换算和筛选层级</button>` : ""}<div><div class="column-filter-title"><div><span class="control-label">2. 先限定上级范围，3. 再选择最终汇总分类</span><span class="field-help">例如先限定“森林”或“林地内的森林”，再汇总“乔木林/乔木林地”；所有条件会同时满足后再汇总。</span></div><div class="page-actions"><button class="button secondary small" data-action="add-column-prefilter" data-column-index="${columnIndex}">添加前置筛选</button><button class="button secondary small" data-action="add-column-filter" data-column-index="${columnIndex}">添加汇总分类</button></div></div><div class="column-filter-list">${(column.filters || []).map((rule, filterIndex) => renderColumnFilter(rule, columnIndex, filterIndex)).join("") || '<span class="field-help">没有分类条件时，对数据范围内所有记录汇总。需要“森林 → 乔木林”时，先添加前置筛选，再添加汇总分类。</span>'}</div></div>`;
  return `<div class="cell-metric-editor" data-column-index="${columnIndex}">
    <label>结果名称<input data-column-prop="label" value="${escapeHtml(column.label)}" placeholder="例如 乔木林面积"></label>
    <label class="metric-source-mode">结果来源<select data-column-prop="kind"><option value="measure" ${!isFormula ? "selected" : ""}>从数据库字段汇总</option><option value="formula" ${isFormula ? "selected" : ""}>由表内结果公式计算（覆盖率/合计/小计）</option></select></label>
    <div class="metric-grouping-card"><div><span>整张报表的分组方式</span><strong>${escapeHtml(groupingText)}</strong><small>分组只决定结果分成哪些行，不会改变可选的面积、蓄积等数值字段。</small></div>${workspace.rowFields.length ? '<button type="button" class="button secondary small" data-action="clear-runtime-grouping">改为不分组</button>' : '<span class="field-help">需要分组时，先点击表格中的“土地权属、林木权属”等结果格并绑定分组字段。</span>'}</div>
    ${isFormula ? formulaControls : measureControls}
    <div class="calculation-summary"><span>当前提取规则</span><strong>${escapeHtml(metricCalculationSummary(column))}</strong></div>
  </div>`;
}

function renderSheetDesignerV2({ bindingMode = false } = {}) {
  const workspace = activeSheetWorkspace();
  const sheet = workspace.sheet;
  const selection = normalizeSheetSelection();
  const selectedCell = getSheetCell(selection.startRow, selection.startColumn, false) || { value: "", binding: { type: "none", prefix: "" }, style: {} };
  const binding = selectedCell.binding || { type: "none", prefix: "" };
  const zoom = Math.max(0.5, Math.min(1.8, Number(sheet.zoom || 1)));
  const mergeStarts = new Map();
  const mergeCovered = new Set();
  sheet.merges.forEach((merge) => {
    mergeStarts.set(`${merge.start_row}:${merge.start_column}`, merge);
    for (let row = merge.start_row; row <= merge.end_row; row += 1) {
      for (let column = merge.start_column; column <= merge.end_column; column += 1) {
        if (row !== merge.start_row || column !== merge.start_column) mergeCovered.add(`${row}:${column}`);
      }
    }
  });
  const columnHeaders = Array.from({ length: sheet.columns }, (_, index) => `<th class="sheet-column-header">${sheetColumnName(index + 1)}</th>`).join("");
  const columnSizes = Array.from({ length: sheet.columns }, (_, index) => {
    const width = Math.max(60, Math.min(240, Number(sheet.column_widths?.[sheetColumnName(index + 1)] || 13) * 7));
    return `<col style="width:${width}px;min-width:${width}px;max-width:${width}px">`;
  }).join("");
  const rows = [];
  for (let row = 1; row <= sheet.rows; row += 1) {
    const cells = [];
    for (let column = 1; column <= sheet.columns; column += 1) {
      const coordinate = `${row}:${column}`;
      if (mergeCovered.has(coordinate)) continue;
      const merge = mergeStarts.get(coordinate);
      const cell = getSheetCell(row, column, false);
      const style = cell?.style || {};
      const selected = row >= selection.startRow && row <= selection.endRow && column >= selection.startColumn && column <= selection.endColumn;
      const bound = cell?.binding?.type && cell.binding.type !== "none";
      const repeated = sheet.repeat_row && row >= sheet.repeat_row && row <= sheetRepeatEnd(sheet);
      cells.push(`<td class="sheet-cell ${selected ? "selected" : ""} ${bound ? "bound" : ""} ${repeated ? "repeat-row" : ""}" data-sheet-row="${row}" data-sheet-column="${column}" ${merge ? `rowspan="${merge.end_row - merge.start_row + 1}" colspan="${merge.end_column - merge.start_column + 1}"` : ""} style="${sheetCellInlineStyle(style)}">${escapeHtml(sheetCellDisplay(cell))}</td>`);
    }
    rows.push(`<tr style="height:${Number(sheet.row_heights?.[String(row)] || 38)}px"><th class="sheet-row-header">${row}</th>${cells.join("")}</tr>`);
  }
  const rangeLabel = selection.startRow === selection.endRow && selection.startColumn === selection.endColumn
    ? cellCoordinate(selection.startRow, selection.startColumn)
    : `${cellCoordinate(selection.startRow, selection.startColumn)}:${cellCoordinate(selection.endRow, selection.endColumn)}`;
  const rowField = sheetBindingFieldName(binding);
  const metricIndex = binding.type === "measure" ? workspace.columns.findIndex((item) => item.key === binding.key) : -1;
  const metric = metricIndex >= 0 ? workspace.columns[metricIndex] : null;
  const bindingHelp = {
    none: "保留 Excel 模板中的原文字或空白，不从数据库填写。",
    row_field: "选择权属、林种等字段后，系统会按该字段分组，并在重复数据区域中填入对应名称。",
    measure: "选择数据库字段、汇总方式、换算系数和类别条件。统计格可以放在重复数据区域的任意一行。",
    statistic_unit: "导出时填写运行报表时提供的统计单位。模板已有固定文字时通常不需要选择。",
    unit: "导出时填写配置中的计量单位。模板已有固定文字时通常不需要选择。",
  }[binding.type] || "选择这个格子的数据来源。";
  const dynamicDisabled = workspace.fields.length ? "" : "disabled";
  const headerActions = bindingMode
    ? '<span class="badge info">运行时绑定，不会修改原模板</span>'
    : '<input id="layoutFile" type="file" accept=".xls,.xlsx" hidden><button class="button secondary small" data-action="choose-layout-file" title="支持旧版 .xls 和新版 .xlsx">导入 Excel（XLS/XLSX）</button><button class="button secondary small" data-action="reset-sheet">新建空白表</button>';
  const repeatButton = bindingMode
    ? `<button class="button secondary small" data-action="sheet-repeat-row" title="导出时按每组统计结果复制所选的整段行">${sheet.repeat_row ? "调整数据区域" : "设置数据区域"}</button>`
    : "";
  const layoutTools = [
    '<button class="button secondary small" data-action="sheet-add-row">增加行</button>',
    '<button class="button secondary small" data-action="sheet-delete-row">删除行</button>',
    '<button class="button secondary small" data-action="sheet-add-column">增加列</button>',
    '<button class="button secondary small" data-action="sheet-delete-column">删除列</button>',
    '<button class="button secondary small" data-action="sheet-merge">合并</button>',
    '<button class="button secondary small" data-action="sheet-unmerge">取消合并</button>',
    `<button class="icon-button ${selectedCell.style?.bold ? "active" : ""}" data-action="sheet-bold" title="粗体" aria-label="粗体"><strong>B</strong></button>`,
    `<select id="sheetFontSize" class="sheet-font-size" title="字号"><option value="">字号</option>${[9, 10, 11, 12, 14, 16, 18, 20].map((size) => `<option value="${size}" ${Number(selectedCell.style?.font_size) === size ? "selected" : ""}>${size}</option>`).join("")}</select>`,
    renderSheetFillMenu(selectedCell),
    '<button class="button secondary small" data-action="sheet-border-all" title="为所选单元格设置上下左右全部边框">所选边框</button>',
    '<button class="button secondary small" data-action="sheet-border-table" title="为导入或已编辑的有效区域统一设置边框">整表边框</button>',
    '<button class="button secondary small" data-action="sheet-border-none" title="只清除当前选区的上下左右边框">清除所选边框</button>',
    '<button class="icon-button" data-action="sheet-align-left" title="左对齐">≡</button>',
    '<button class="icon-button" data-action="sheet-align-center" title="居中">≣</button>',
    '<button class="icon-button" data-action="sheet-align-right" title="右对齐">≡</button>',
  ].join("");
  const toolbarTools = bindingMode ? repeatButton : layoutTools;
  const sizeEditor = `<div class="cell-size-grid"><label>当前行高<input id="sheetRowHeight" type="number" min="10" max="200" value="${Number(sheet.row_heights?.[String(selection.startRow)] || 38)}"></label><label>当前列宽<input id="sheetColumnWidth" type="number" min="4" max="50" value="${Number(sheet.column_widths?.[sheetColumnName(selection.startColumn)] || 13)}"></label></div>`;
  const bindingPanel = bindingMode
    ? `<aside class="cell-binding-panel"><h3>所选单元格 ${rangeLabel}</h3>${binding.type === "none" ? `<div class="binding-preview"><span>模板原内容</span><strong>${escapeHtml(selectedCell.value ?? "空白格")}</strong></div>` : `<div class="binding-preview"><span>导出时显示</span><strong>${escapeHtml(sheetCellDisplay(selectedCell))}</strong></div>`}<label>这个格子填入什么<select id="sheetBindingType"><option value="none" ${binding.type === "none" ? "selected" : ""}>保留模板内容</option><option value="row_field" ${binding.type === "row_field" ? "selected" : ""} ${dynamicDisabled}>数据库分组字段值</option><option value="measure" ${binding.type === "measure" ? "selected" : ""} ${dynamicDisabled}>统计/公式结果（字段汇总或表内计算）</option><optgroup label="运行信息"><option value="statistic_unit" ${binding.type === "statistic_unit" ? "selected" : ""}>统计单位</option><option value="unit" ${binding.type === "unit" ? "selected" : ""}>计量单位</option></optgroup></select></label><p class="binding-help">${escapeHtml(bindingHelp)}</p>${binding.type === "row_field" ? `<label>按哪个字段分组<select id="sheetBindingField"><option value="">请选择字段</option>${fieldOptions(workspace.fields, rowField)}</select></label>${renderRowGroupValuePicker(rowField)}` : ""}${binding.type === "measure" ? renderCellMetricEditor(metric, metricIndex) : ""}${["statistic_unit", "unit"].includes(binding.type) ? `<label>固定前缀<input id="sheetBindingPrefix" value="${escapeHtml(binding.prefix || "")}" placeholder="例如 单位："></label>` : ""}<div class="binding-note"><strong>${sheet.repeat_row ? `${repeatRegionLabel(sheet)}是重复数据区域` : "绑定第一个动态格后自动建立数据区域"}</strong><span>继续绑定上一行或下一行时，区域会自动扩展；导出时每个分组都会复制整个区域。版式名称会自动居中添加到表格上方。</span></div></aside>`
    : `<aside class="cell-binding-panel"><h3>所选单元格 ${rangeLabel}</h3><label>固定文字<input id="sheetCellValue" value="${escapeHtml(selectedCell.value ?? "")}" placeholder="可输入表头、标题或说明"></label>${sizeEditor}<div class="binding-note"><strong>这里仅编辑版式</strong><span>数据库字段和计算方式会在“报表中心”导出时设置。</span></div></aside>`;
  return `<section class="section sheet-design-section"><div class="section-header"><div><h2>${bindingMode ? "3. 绑定输出数据" : "Excel 版式"}</h2><span class="field-help">${bindingMode ? "点击要填数据的单元格，选择分组字段或计算规则" : "导入已有表格或直接调整文字、合并、行高、列宽和打印样式"}</span></div><div class="page-actions">${headerActions}</div></div><div class="section-body"><div class="sheet-toolbar"><span class="sheet-address">${rangeLabel}</span><div class="sheet-zoom-controls"><button class="icon-button" data-action="sheet-zoom-out" title="缩小表格" aria-label="缩小表格" ${zoom <= 0.5 ? "disabled" : ""}>−</button><button class="sheet-zoom-value" data-action="sheet-zoom-reset" title="恢复 100%">${Math.round(zoom * 100)}%</button><button class="icon-button" data-action="sheet-zoom-in" title="放大表格" aria-label="放大表格" ${zoom >= 1.8 ? "disabled" : ""}>+</button></div><span class="sheet-toolbar-separator"></span>${toolbarTools}</div><div class="sheet-designer-layout"><div class="sheet-scroll" data-preserve-scroll="sheet-grid"><div class="sheet-zoom-surface" style="zoom:${zoom}"><table class="sheet-canvas-table"><colgroup><col class="sheet-row-number-col">${columnSizes}</colgroup><thead><tr><th class="sheet-corner"></th>${columnHeaders}</tr></thead><tbody>${rows.join("")}</tbody></table></div></div>${bindingPanel}</div></div></section>`;
}

function categoryPrefixGroups(values) {
  const groups = new Map();
  values
    .map(String)
    .filter((value) => /^[A-Za-z0-9]+$/.test(value) && value.length >= 2)
    .forEach((value) => {
      const prefix = value.slice(0, 2);
      groups.set(prefix, (groups.get(prefix) || 0) + 1);
    });
  return [...groups.entries()]
    .filter(([, count]) => count > 1)
    .map(([prefix, count]) => ({ prefix, count }))
    .sort((first, second) => first.prefix.localeCompare(second.prefix));
}

function renderColumnFilter(rule, columnIndex, filterIndex) {
  const workspace = activeSheetWorkspace();
  const values = workspace.valueOptions?.[rule.field] || [];
  const valueLabels = workspace.valueLabels?.[rule.field] || {};
  const metadata = workspace.valueMetadata?.[rule.field] || {};
  const listId = `condition-values-${columnIndex}-${filterIndex}`;
  const suggestions = values.length ? `<datalist id="${listId}">${values.map((value) => `<option value="${escapeHtml(value)}" label="${escapeHtml(valueLabels[value] || "")}"></option>`).join("")}</datalist>` : "";
  const selectedValues = normalizeFilterValues(rule.value);
  const knownValues = new Set(values);
  const customValues = selectedValues.filter((value) => !knownValues.has(value));
  const displayValue = Array.isArray(rule.value) ? rule.value.join("，") : (rule.value ?? "");
  const prefixGroups = categoryPrefixGroups(values);
  const filterScope = rule.scope === "pre" ? "pre" : "target";
  const levelTitle = filterScope === "pre" ? `前置筛选 ${filterIndex + 1}` : `汇总分类 ${filterIndex + 1}`;
  const levelDescription = filterScope === "pre" ? "先限定上级范围" : (filterIndex ? "并且再限定最终类别" : "确定最终要汇总的大类或小类");
  const multiValueControl = values.length
    ? `<div class="condition-multi-picker">
        <div class="condition-picker-head"><strong data-filter-selection-count>已选 ${selectedValues.length} 项</strong><div><button type="button" data-action="select-all-column-filter-values">全选</button><button type="button" data-action="clear-column-filter-values">清空</button></div></div>
        <div class="condition-choice-grid dictionary-choice-grid" data-preserve-scroll="condition-${columnIndex}-${filterIndex}">${values.map((value) => {
          const item = metadata[value] || {};
          const hasChildren = values.some((candidate) => String(metadata[candidate]?.parent_code || "") === value);
          const hasPresentDescendant = dictionaryDescendantValues(rule.field, value).some((candidate) => metadata[candidate]?.present);
          return `<label class="${hasChildren ? "dictionary-parent" : ""} ${item.present || hasPresentDescendant ? "present" : "dictionary-only"}" style="--dictionary-depth:${Number(item.level || 0)}" title="${escapeHtml(displayDictionaryValue(value, valueLabels))}${item.present ? "；当前数据表中存在" : hasPresentDescendant ? "；当前数据表中存在下级类别" : "；来自字典，当前数据表中暂无记录"}"><input type="checkbox" data-column-filter-choice ${hasChildren ? 'data-dictionary-branch="true"' : ""} value="${escapeHtml(value)}" ${selectedValues.includes(value) ? "checked" : ""}><span>${escapeHtml(displayDictionaryValue(value, valueLabels))}</span>${item.present ? '<small>有数据</small>' : hasPresentDescendant ? '<small>含下级</small>' : '<small>字典</small>'}</label>`;
        }).join("")}</div>
        <label class="condition-custom-values"><span>其他值（可选，逗号分隔）</span><input data-column-filter-custom-value value="${escapeHtml(customValues.join("，"))}" placeholder="填写数据库列表中没有的类别"></label>
      </div>`
    : `<input data-column-filter-prop="value" value="${escapeHtml(displayValue)}" placeholder="多个值用逗号分隔">`;
  const prefixValueControl = `<div class="condition-prefix-picker">${prefixGroups.length ? `<div class="condition-picker-head"><strong>选择大类编码</strong><span>自动包含全部下级</span></div><div class="condition-prefix-grid">${prefixGroups.map((group) => `<button type="button" class="${String(rule.value) === group.prefix ? "active" : ""}" data-action="select-column-filter-prefix" data-prefix="${escapeHtml(group.prefix)}"><strong>${escapeHtml(group.prefix)}</strong><span>${group.count} 个下级值</span></button>`).join("")}</div>` : ""}<label class="condition-prefix-input"><span>大类编码前缀</span><input data-column-filter-prop="value" value="${escapeHtml(displayValue)}" placeholder="例如 03"></label></div><span>${rule.field ? `只需填写大类编码；例如 03 会自动汇总所有以 03 开头的子类${values.length ? `（当前字段共 ${values.length} 个值）` : ""}` : "先选择编码类字段"}</span>`;
  const valueControl = rule.op === "in"
    ? `${multiValueControl}<span>${rule.field ? "勾选的类别按“任一满足”共同汇总，可把多个小类归并为一个结果" : "先选择类别字段"}</span>`
    : rule.op === "starts_with"
      ? prefixValueControl
      : `<input data-column-filter-prop="value" value="${escapeHtml(displayValue)}" ${values.length ? `list="${listId}"` : ""} placeholder="选择或填写类别"><span>${rule.field ? (values.length ? `${values.length} 个数据库现有值` : "可直接填写类别值") : "先选择类别字段"}</span>${suggestions}`;
  return `<div class="column-filter-row nested-filter-row ${filterScope === "pre" ? "prefilter-row" : "target-filter-row"}" data-column-index="${columnIndex}" data-column-filter-index="${filterIndex}"><div class="filter-level"><span>${escapeHtml(levelTitle)}</span><strong>${escapeHtml(levelDescription)}</strong></div><select class="column-filter-field" data-column-filter-prop="field"><option value="">选择类别或编码字段</option>${fieldOptions(workspace.fields, rule.field)}</select><select class="column-filter-op" data-column-filter-prop="op"><option value="in" ${rule.op === "in" ? "selected" : ""}>合并多个小类（可多选）</option><option value="starts_with" ${rule.op === "starts_with" ? "selected" : ""}>按编码前缀汇总大类</option><option value="eq" ${rule.op === "eq" ? "selected" : ""}>只取一个类别</option><option value="neq" ${rule.op === "neq" ? "selected" : ""}>排除一个类别</option><option value="not_starts_with" ${rule.op === "not_starts_with" ? "selected" : ""}>排除编码大类</option><option value="contains" ${rule.op === "contains" ? "selected" : ""}>文字包含</option></select><div class="condition-value-control">${valueControl}</div><button class="icon-button column-filter-remove" data-action="remove-column-filter" data-column-index="${columnIndex}" data-filter-index="${filterIndex}" title="删除这一层" aria-label="删除这一层">x</button></div>`;
}

function renderDesignerRow(column, index) {
  const isFormula = column.kind === "formula";
  const referenceOptions = state.designer.columns.filter((item, itemIndex) => itemIndex !== index).map((item) => `<label><input type="checkbox" class="formula-ref" data-column-index="${index}" value="${escapeHtml(item.key)}" ${column.formula?.refs?.includes(item.key) ? "checked" : ""}><span>${escapeHtml(item.label || item.key)}</span></label>`).join("");
  return `<div class="report-column-editor" data-column-index="${index}"><div class="column-editor-head"><strong>第 ${index + 1} 列</strong><span>${isFormula ? "由其他输出列计算" : "从数据库字段统计"}</span><button class="icon-button" data-action="remove-designer-column" data-index="${index}" title="删除列" aria-label="删除列">x</button></div><div class="column-editor-grid">
    <label>列代码<input data-column-prop="key" value="${escapeHtml(column.key)}" placeholder="例如 forest"></label>
    <label>显示名称<input data-column-prop="label" value="${escapeHtml(column.label)}" placeholder="例如 林地"></label>
    <label>列类型<select data-column-prop="kind"><option value="measure" ${!isFormula ? "selected" : ""}>字段统计</option><option value="formula" ${isFormula ? "selected" : ""}>列公式</option></select></label>
    ${isFormula ? `<label>运算方式<select data-column-prop="formula_op"><option value="sum" ${column.formula?.op === "sum" ? "selected" : ""}>相加</option><option value="subtract" ${column.formula?.op === "subtract" ? "selected" : ""}>相减</option><option value="multiply" ${column.formula?.op === "multiply" ? "selected" : ""}>相乘</option><option value="divide" ${column.formula?.op === "divide" ? "selected" : ""}>相除</option></select></label><div class="full"><span class="control-label">引用哪些输出列</span><div class="formula-ref-picker">${referenceOptions || '<span class="field-help">请先建立其他统计列</span>'}</div></div>` : `<label>汇总方式<select data-column-prop="aggregation"><option value="sum" ${column.aggregation !== "count" ? "selected" : ""}>求和</option><option value="count" ${column.aggregation === "count" ? "selected" : ""}>计数</option></select></label><label class="wide">统计字段<select data-column-prop="measure_field" ${column.aggregation === "count" ? "disabled" : ""}><option value="">请选择数值字段</option>${fieldOptions(state.designer.fields, column.measure_field, true)}</select></label><label>换算系数<input type="number" step="any" data-column-prop="factor" value="${column.factor ?? 1}"><span class="field-help">原值乘以该系数</span></label><div class="full"><div class="column-filter-title"><span class="control-label">本列统计条件</span><button class="button secondary small" data-action="add-column-filter" data-column-index="${index}">添加条件</button></div><div class="column-filter-list">${(column.filters || []).map((rule, filterIndex) => renderColumnFilter(rule, index, filterIndex)).join("") || '<span class="field-help">无条件时，本列统计所有记录。</span>'}</div></div>`}
  </div></div>`;
}

function renderDesignerPreview() {
  const designer = state.designer;
  const headers = [designer.rowLabel || "分类", ...designer.columns.map((column) => column.label || column.key || "未命名列")];
  const hints = [designer.rowField ? `按 ${designer.rowField} 分组` : "全部数据", ...designer.columns.map((column) => column.kind === "formula" ? `${column.formula?.op === "sum" ? "相加" : "公式"}：${column.formula?.refs?.join(" + ") || "未选择列"}` : `${column.aggregation === "count" ? "记录计数" : `求和 ${column.measure_field || "未选择字段"}`} × ${column.factor ?? 1}`)];
  return `<section class="section"><div class="section-header"><h2>表格结构预览</h2><span class="field-help">显示最终列顺序和绑定关系</span></div><div class="section-body"><div class="template-sheet"><div class="template-sheet-title">${escapeHtml(designer.title || "未填写表标题")}</div><div class="template-sheet-meta"><span>统计单位：${escapeHtml(designer.statisticUnitMode === "field" ? (designer.statisticUnitField || "未绑定") : (designer.statisticUnit || "未填写"))}</span><span>单位：${escapeHtml(designer.unitLabel || "未填写")}</span></div><div class="report-preview"><table><thead><tr>${headers.map((header) => `<th>${escapeHtml(header)}</th>`).join("")}</tr></thead><tbody><tr>${hints.map((hint) => `<td>${escapeHtml(hint)}</td>`).join("")}</tr></tbody></table></div></div></div></section>`;
}

async function loadRuntimeConditionValues(field) {
  const workspace = activeSheetWorkspace();
  if (state.page !== "reports" || !field || !state.report.tableName) return;
  workspace.valueOptions ||= {};
  if (Object.hasOwn(workspace.valueOptions, field)) return;
  try {
    const result = await api(`/api/databases/${encodeURIComponent(state.databaseName)}/tables/${encodeURIComponent(state.report.tableName)}/report-values?field=${encodeURIComponent(field)}&limit=200`);
    const options = result.options || [];
    workspace.valueOptions[field] = options.length
      ? options.map((item) => String(item.value))
      : (result.values || []).filter((value) => value !== null && value !== "").map(String);
    workspace.valueLabels ||= {};
    workspace.valueLabels[field] = Object.fromEntries(options.map((item) => [String(item.value), String(item.label || item.value)]));
    workspace.valueMetadata ||= {};
    workspace.valueMetadata[field] = Object.fromEntries(options.map((item) => [String(item.value), {
      parent_code: item.parent_code == null ? "" : String(item.parent_code),
      level: Number(item.level || 0),
      present: Boolean(item.present),
      dict_type: item.dict_type || null,
    }]));
  } catch (error) {
    workspace.valueOptions[field] = [];
    toast(`未能读取类别值：${error.message}，仍可手动填写`, "error");
  }
}

function normalizeFilterValues(value) {
  const items = Array.isArray(value) ? value : String(value ?? "").split(/[,，;；\n]/);
  return [...new Set(items.map((item) => String(item).trim()).filter(Boolean))];
}

function columnFilterRuleFromElement(element) {
  const row = element.closest("[data-column-filter-index]");
  if (!row) return { row: null, rule: null };
  const workspace = activeSheetWorkspace();
  const rule = workspace.columns[Number(row.dataset.columnIndex)]?.filters?.[Number(row.dataset.columnFilterIndex)];
  return { row, rule };
}

function updateColumnFilterMultiValue(row, rule) {
  const checked = [...row.querySelectorAll("[data-column-filter-choice]:checked")].map((input) => input.value);
  const custom = normalizeFilterValues(row.querySelector("[data-column-filter-custom-value]")?.value || "");
  rule.value = [...new Set([...checked, ...custom])];
  const count = row.querySelector("[data-filter-selection-count]");
  if (count) count.textContent = `已选 ${rule.value.length} 项`;
  const columnIndex = Number(row.dataset.columnIndex);
  const summary = document.querySelector(".calculation-summary strong");
  if (summary && activeSheetWorkspace().columns[columnIndex]) {
    summary.textContent = metricCalculationSummary(activeSheetWorkspace().columns[columnIndex]);
  }
}

async function loadRuntimeFilterOptions() {
  const workspace = activeSheetWorkspace();
  const fields = [...new Set([
    ...(workspace.rowFields || []),
    ...(workspace.columns || []).flatMap((column) => (column.filters || []).map((rule) => rule.field)),
  ].filter(Boolean))];
  await Promise.all(fields.map((field) => loadRuntimeConditionValues(field)));
}

function bindDesignerInputs() {
  const workspace = activeSheetWorkspace();
  const meta = {
    designerCode: "code",
    designerName: "name",
    designerTitle: "title",
    designerUnit: "unitLabel",
    designerStatisticUnit: "statisticUnit",
  };
  for (const [id, key] of Object.entries(meta)) {
    document.getElementById(id)?.addEventListener("input", (event) => { workspace[key] = event.target.value; });
  }
  document.getElementById("designerDecimals")?.addEventListener("change", (event) => { workspace.decimalPlaces = Number(event.target.value || 2); });
  document.getElementById("designerIncludeTotal")?.addEventListener("change", (event) => { workspace.includeTotal = event.target.checked; });
  document.getElementById("designerStatisticUnitField")?.addEventListener("change", (event) => { state.designer.statisticUnitField = event.target.value; renderDesigner(); });
  document.querySelectorAll('input[name="statisticUnitMode"]').forEach((input) => input.addEventListener("change", (event) => { state.designer.statisticUnitMode = event.target.value; renderDesigner(); }));
  document.getElementById("designerTable")?.addEventListener("change", async (event) => {
    await loadReportSource("designer", event.target.value);
    state.designer.rowField = "";
    state.designer.rowFields = [];
    state.designer.rowLabels = [];
    state.designer.statisticUnitField = "";
    state.designer.filters = [];
    state.designer.columns = [];
    state.designer.sheet.cells.forEach((cell) => {
      if (["row_field", "measure"].includes(cell.binding?.type)) cell.binding = { type: "none", prefix: "" };
    });
    state.designer.sheet.repeat_row = null;
    renderDesigner();
  });
  document.querySelectorAll("[data-column-prop]").forEach((input) => input.addEventListener("change", updateDesignerColumn));
  document.querySelectorAll("[data-measure-source-prop]").forEach((input) => input.addEventListener("change", (event) => {
    const row = event.target.closest("[data-measure-source-index]");
    const column = workspace.columns[Number(row.dataset.columnIndex)];
    const sources = makeMeasureSourcesEditable(column);
    const source = sources[Number(row.dataset.measureSourceIndex)];
    const property = event.target.dataset.measureSourceProp;
    if (property === "unit") {
      source.unit = event.target.value;
      source.factor = source.unit === "custom" ? 1 : measureSourceFactor(source);
    } else if (property === "unit_label") source.unit_label = event.target.value;
    else if (property === "factor") source.factor = Number(event.target.value || 1);
    else source.zero_is_null = event.target.checked;
    column.measure_field = sources[0]?.field || "";
    renderActiveSheetPage();
  }));
  document.querySelectorAll("[data-row-dimension-prop]").forEach((input) => input.addEventListener("change", (event) => {
    const row = event.target.closest("[data-row-dimension-index]");
    const index = Number(row.dataset.rowDimensionIndex);
    if (event.target.dataset.rowDimensionProp === "field") workspace.rowFields[index] = event.target.value;
    else workspace.rowLabels[index] = event.target.value;
    renderActiveSheetPage();
  }));
  document.querySelectorAll("[data-column-filter-prop]").forEach((input) => input.addEventListener("change", async (event) => {
    const { rule } = columnFilterRuleFromElement(event.target);
    const property = event.target.dataset.columnFilterProp;
    if (property === "value" && rule.op === "in") {
      rule.value = normalizeFilterValues(event.target.value);
    } else {
      rule[property] = event.target.value;
      if (property === "op" && rule.op === "in" && !Array.isArray(rule.value)) {
        rule.value = normalizeFilterValues(rule.value);
      }
      if (property === "op" && rule.op !== "in" && Array.isArray(rule.value)) rule.value = rule.value.join("");
    }
    if (property === "field") {
      rule.value = rule.op === "in" ? [] : "";
      await loadRuntimeConditionValues(rule.field);
    }
    renderActiveSheetPage();
  }));
  document.querySelectorAll("[data-column-filter-choice]").forEach((input) => input.addEventListener("change", (event) => {
    const { row, rule } = columnFilterRuleFromElement(event.target);
    if (!row || !rule) return;
    if (event.target.dataset.dictionaryBranch === "true") {
      const descendants = new Set(dictionaryDescendantValues(rule.field, event.target.value));
      row.querySelectorAll("[data-column-filter-choice]").forEach((box) => {
        if (descendants.has(box.value)) {
          box.checked = event.target.checked;
          box.indeterminate = false;
        }
      });
    }
    syncDictionaryBranchCheckboxes(row, rule.field);
    updateColumnFilterMultiValue(row, rule);
  }));
  document.querySelectorAll(".dictionary-choice-grid").forEach((grid) => {
    const row = grid.closest("[data-column-filter-index]");
    const { rule } = columnFilterRuleFromElement(grid);
    if (row && rule) syncDictionaryBranchCheckboxes(row, rule.field);
  });
  document.querySelectorAll("[data-row-group-choice]").forEach((input) => input.addEventListener("change", (event) => {
    const field = event.target.dataset.groupField;
    const values = currentGroupValues(field);
    const checked = [...document.querySelectorAll("[data-row-group-choice]:checked")]
      .filter((item) => item.dataset.groupField === field)
      .map((item) => item.value);
    if (!checked.length) {
      event.target.checked = true;
      toast("分组至少保留一个类别；不需要分组时可点击“改为不分组”", "error");
      return;
    }
    workspace.rowFilters = (workspace.rowFilters || []).filter((rule) => rule.field !== field);
    if (checked.length < values.length) workspace.rowFilters.push({ field, op: "in", value: checked });
    renderActiveSheetPage();
  }));
  document.querySelectorAll("[data-column-filter-custom-value]").forEach((input) => input.addEventListener("change", (event) => {
    const { row, rule } = columnFilterRuleFromElement(event.target);
    if (row && rule) updateColumnFilterMultiValue(row, rule);
  }));
  document.querySelectorAll(".formula-ref").forEach((input) => input.addEventListener("change", (event) => {
    const column = workspace.columns[Number(event.target.dataset.columnIndex)];
    const formula = column.formula || { op: "sum", refs: [] };
    const currentRefs = Array.isArray(formula.refs) ? formula.refs : [];
    const value = event.target.value;
    const nextRefs = event.target.checked
      ? [...currentRefs.filter((item) => item !== value), value]
      : currentRefs.filter((item) => item !== value);
    if (["subtract", "divide"].includes(formula.op) && nextRefs.length > 2) {
      event.target.checked = false;
      toast("相减或相除只能选择两个结果格；先选分子/被减数，再选分母/减数", "error");
      return;
    }
    formula.refs = nextRefs;
    column.formula = formula;
    renderActiveSheetPage();
  }));
  document.querySelectorAll("[data-sheet-row][data-sheet-column]").forEach((cell) => cell.addEventListener("pointerdown", (event) => {
    if (event.button !== 0) return;
    event.preventDefault();
    const row = Number(event.currentTarget.dataset.sheetRow);
    const column = Number(event.currentTarget.dataset.sheetColumn);
    const current = workspace.sheet.selection || { startRow: row, startColumn: column };
    const anchorRow = event.shiftKey ? current.startRow : row;
    const anchorColumn = event.shiftKey ? current.startColumn : column;
    workspace.sheet.selection = { startRow: anchorRow, startColumn: anchorColumn, endRow: row, endColumn: column };
    updateSheetSelectionPreview();

    const move = (moveEvent) => {
      if (moveEvent.pointerType === "mouse" && !(moveEvent.buttons & 1)) return;
      const target = document.elementFromPoint(moveEvent.clientX, moveEvent.clientY)?.closest("[data-sheet-row][data-sheet-column]");
      if (!target) return;
      const endRow = Number(target.dataset.sheetRow);
      const endColumn = Number(target.dataset.sheetColumn);
      if (workspace.sheet.selection.endRow === endRow && workspace.sheet.selection.endColumn === endColumn) return;
      workspace.sheet.selection = { startRow: anchorRow, startColumn: anchorColumn, endRow, endColumn };
      updateSheetSelectionPreview();
    };
    const finish = () => {
      document.removeEventListener("pointermove", move);
      document.removeEventListener("pointerup", finish);
      document.removeEventListener("pointercancel", finish);
      renderActiveSheetPage();
    };
    document.addEventListener("pointermove", move);
    document.addEventListener("pointerup", finish);
    document.addEventListener("pointercancel", finish);
  }));
  document.getElementById("layoutFile")?.addEventListener("change", importLayoutFile);
  document.getElementById("sheetCellValue")?.addEventListener("input", (event) => {
    const selection = normalizeSheetSelection();
    getSheetCell(selection.startRow, selection.startColumn, true).value = event.target.value;
  });
  document.getElementById("sheetCellValue")?.addEventListener("change", renderActiveSheetPage);
  document.getElementById("sheetBindingType")?.addEventListener("change", (event) => {
    const selection = normalizeSheetSelection();
    const cell = getSheetCell(selection.startRow, selection.startColumn, true);
    const previousType = cell.binding?.type;
    const previousKey = cell.binding?.key;
    if (["row_field", "measure"].includes(event.target.value) && !canBindDynamicCell(selection.startRow, selection.startColumn)) {
      renderActiveSheetPage();
      return;
    }
    if (event.target.value === "row_field") {
      cell.binding = { type: "row_field", field: "", index: 0, prefix: "" };
      syncDesignerRowFieldsFromSheet();
    } else if (event.target.value === "measure") {
      cell.binding = { type: "measure", key: null, prefix: "" };
      ensureMetricForCell(cell, selection.startRow, selection.startColumn);
    } else {
      cell.binding = { type: event.target.value, prefix: "" };
    }
    if (["row_field", "measure"].includes(previousType) && previousType !== event.target.value) {
      if (previousType === "measure" && previousKey) {
        workspace.columns.forEach((column) => {
          if (column.formula?.refs) column.formula.refs = column.formula.refs.filter((key) => key !== previousKey);
        });
      }
      syncDesignerRowFieldsFromSheet();
      removeUnusedDesignerColumns();
    }
    renderActiveSheetPage();
  });
  document.getElementById("sheetBindingField")?.addEventListener("change", async (event) => {
    const selection = normalizeSheetSelection();
    const cell = getSheetCell(selection.startRow, selection.startColumn, true);
    cell.binding.field = event.target.value;
    syncDesignerRowFieldsFromSheet();
    if (cell.binding.field) await loadRuntimeConditionValues(cell.binding.field);
    renderActiveSheetPage();
  });
  document.getElementById("sheetBindingIndex")?.addEventListener("change", (event) => {
    const selection = normalizeSheetSelection();
    getSheetCell(selection.startRow, selection.startColumn, true).binding.index = Number(event.target.value || 0);
    renderActiveSheetPage();
  });
  document.getElementById("sheetBindingKey")?.addEventListener("change", (event) => {
    const selection = normalizeSheetSelection();
    getSheetCell(selection.startRow, selection.startColumn, true).binding.key = event.target.value;
    renderActiveSheetPage();
  });
  document.getElementById("sheetBindingPrefix")?.addEventListener("change", (event) => {
    const selection = normalizeSheetSelection();
    getSheetCell(selection.startRow, selection.startColumn, true).binding.prefix = event.target.value;
    renderActiveSheetPage();
  });
  document.getElementById("sheetFontSize")?.addEventListener("change", (event) => {
    forEachSelectedSheetCell((cell) => { cell.style.font_size = Number(event.target.value) || null; cell.style_modified = true; });
    renderActiveSheetPage();
  });
  document.getElementById("sheetFillColor")?.addEventListener("change", (event) => {
    applySheetFill(event.target.value);
    renderActiveSheetPage();
    toast("已应用自定义填充颜色");
  });
  document.getElementById("sheetRowHeight")?.addEventListener("change", (event) => {
    const selection = normalizeSheetSelection();
    workspace.sheet.row_heights[String(selection.startRow)] = Number(event.target.value || 38);
    renderActiveSheetPage();
  });
  document.getElementById("sheetColumnWidth")?.addEventListener("change", (event) => {
    const selection = normalizeSheetSelection();
    workspace.sheet.column_widths[sheetColumnName(selection.startColumn)] = Number(event.target.value || 13);
    renderActiveSheetPage();
  });
}

async function importLayoutFile(event) {
  try {
    const file = event.target.files?.[0];
    if (!file) return;
    const form = new FormData();
    form.append("file", file);
    const response = await fetch("/api/report-layouts/import", { method: "POST", body: form });
    if (!response.ok) {
      const data = await response.json().catch(() => ({}));
      throw new Error(data.detail || "Excel 模板导入失败");
    }
    state.designer.sheet = { ...(await response.json()), zoom: 1, selection: { startRow: 1, startColumn: 1, endRow: 1, endColumn: 1 } };
    state.designer.includeTotal = false;
    toast("Excel 版式已导入，可继续调整样式后保存");
    renderDesigner();
  } catch (error) {
    toast(error.message, "error");
  }
}

function createBlankSheet(rows = 10, columns = 12) {
  return {
    rows,
    columns,
    cells: [],
    merges: [],
    repeat_row: null,
    repeat_end_row: null,
    template_file: null,
    sheet_name: "报表",
    row_heights: {},
    column_widths: {},
    orientation: "landscape",
    zoom: 1,
    selection: { startRow: 1, startColumn: 1, endRow: 1, endColumn: 1 },
  };
}

function resetDesignerDraft() {
  Object.assign(state.designer, {
    templateId: null,
    baseVersionId: null,
    baseVersion: null,
    tableName: null,
    source: null,
    fields: [],
    code: "",
    name: "",
    title: "",
    rowField: "",
    rowFields: [],
    rowLabels: [],
    rowLabel: "分类",
    unitLabel: "",
    statisticUnitMode: "manual",
    statisticUnit: "",
    statisticUnitField: "",
    includeTotal: false,
    decimalPlaces: 2,
    filters: [],
    columns: [],
    excel: {},
    sheet: createBlankSheet(),
  });
}

function forEachSelectedSheetCell(callback) {
  const selection = normalizeSheetSelection();
  for (let row = selection.startRow; row <= selection.endRow; row += 1) {
    for (let column = selection.startColumn; column <= selection.endColumn; column += 1) callback(getSheetCell(row, column, true));
  }
}

function applySheetFill(color) {
  const fillColor = normalizedSheetFillColor(color) || null;
  forEachSelectedSheetCell((cell) => {
    cell.style ||= {};
    cell.style.fill_color = fillColor;
    cell.style_modified = true;
  });
}

function setSheetCellBorders(cell, enabled) {
  cell.style ||= {};
  cell.style.border = enabled;
  cell.style.border_left = enabled;
  cell.style.border_right = enabled;
  cell.style.border_top = enabled;
  cell.style.border_bottom = enabled;
  cell.style_modified = true;
}

function applySheetBorders(range, enabled) {
  const area = (range.endRow - range.startRow + 1) * (range.endColumn - range.startColumn + 1);
  if (area > 20000) throw new Error("边框区域超过 20000 个单元格，请缩小选择范围");
  const sheet = activeSheetWorkspace().sheet;
  const cells = new Map(sheet.cells.map((cell) => [`${cell.row}:${cell.column}`, cell]));
  for (let row = range.startRow; row <= range.endRow; row += 1) {
    for (let column = range.startColumn; column <= range.endColumn; column += 1) {
      const key = `${row}:${column}`;
      let cell = cells.get(key);
      if (!cell) {
        cell = { row, column, value: "", binding: { type: "none", prefix: "" }, style: {}, style_modified: true };
        sheet.cells.push(cell);
        cells.set(key, cell);
      }
      setSheetCellBorders(cell, enabled);
    }
  }
}

function sheetFullRange() {
  const sheet = activeSheetWorkspace().sheet;
  return {
    startRow: 1,
    startColumn: 1,
    endRow: sheet.rows,
    endColumn: sheet.columns,
  };
}

function sheetRangesOverlap(first, second) {
  return !(
    first.endRow < second.start_row
    || first.startRow > second.end_row
    || first.endColumn < second.start_column
    || first.startColumn > second.end_column
  );
}

function sheetCellHasContent(cell) {
  return Boolean(cell && ((cell.value ?? "") !== "" || (cell.binding?.type && cell.binding.type !== "none")));
}

function mergeSheetSelection() {
  const sheet = activeSheetWorkspace().sheet;
  const selection = normalizeSheetSelection();
  if (selection.startRow === selection.endRow && selection.startColumn === selection.endColumn) throw new Error("请按住 Shift 再点击另一个单元格，选择要合并的区域");

  // Expanding a selection across an existing merge should behave like Excel:
  // absorb every intersecting merge and create one complete rectangular range.
  const expanded = { ...selection };
  const absorbed = new Set();
  let changed = true;
  while (changed) {
    changed = false;
    sheet.merges.forEach((merge, index) => {
      if (absorbed.has(index) || !sheetRangesOverlap(expanded, merge)) return;
      absorbed.add(index);
      expanded.startRow = Math.min(expanded.startRow, merge.start_row);
      expanded.endRow = Math.max(expanded.endRow, merge.end_row);
      expanded.startColumn = Math.min(expanded.startColumn, merge.start_column);
      expanded.endColumn = Math.max(expanded.endColumn, merge.end_column);
      changed = true;
    });
  }

  const cellsInRange = sheet.cells
    .filter((cell) => cell.row >= expanded.startRow && cell.row <= expanded.endRow && cell.column >= expanded.startColumn && cell.column <= expanded.endColumn)
    .sort((first, second) => first.row - second.row || first.column - second.column);
  const targetCell = cellsInRange.find((cell) => cell.row === expanded.startRow && cell.column === expanded.startColumn);
  const sourceCell = sheetCellHasContent(targetCell) ? targetCell : cellsInRange.find(sheetCellHasContent) || targetCell;
  const mergedCell = sourceCell ? { ...sourceCell, row: expanded.startRow, column: expanded.startColumn } : null;

  sheet.merges = sheet.merges.filter((_, index) => !absorbed.has(index));
  sheet.merges.push({ start_row: expanded.startRow, start_column: expanded.startColumn, end_row: expanded.endRow, end_column: expanded.endColumn });
  sheet.cells = sheet.cells.filter((cell) => cell.row < expanded.startRow || cell.row > expanded.endRow || cell.column < expanded.startColumn || cell.column > expanded.endColumn);
  if (mergedCell) sheet.cells.push(mergedCell);
  sheet.selection = expanded;
  renderActiveSheetPage();
}

function unmergeSheetSelection() {
  const selection = normalizeSheetSelection();
  const sheet = activeSheetWorkspace().sheet;
  const previous = sheet.merges.length;
  sheet.merges = sheet.merges.filter((merge) => !sheetRangesOverlap(selection, merge));
  if (sheet.merges.length === previous) throw new Error("所选区域中没有合并单元格");
  renderActiveSheetPage();
}

function deleteSheetRow(row) {
  const workspace = activeSheetWorkspace();
  const sheet = workspace.sheet;
  if (sheet.rows <= 1) throw new Error("工作表至少保留一行");
  const removedKeys = new Set(sheet.cells.filter((cell) => cell.row === row && cell.binding?.type === "measure").map((cell) => cell.binding.key));
  sheet.cells = sheet.cells.filter((cell) => cell.row !== row).map((cell) => ({ ...cell, row: cell.row > row ? cell.row - 1 : cell.row }));
  sheet.merges = sheet.merges.flatMap((merge) => {
    if (row < merge.start_row) return [{ ...merge, start_row: merge.start_row - 1, end_row: merge.end_row - 1 }];
    if (row > merge.end_row) return [merge];
    if (merge.start_row === merge.end_row) return [];
    return [{ ...merge, end_row: merge.end_row - 1 }];
  });
  const heights = {};
  Object.entries(sheet.row_heights || {}).forEach(([key, value]) => {
    const index = Number(key);
    if (index !== row) heights[String(index > row ? index - 1 : index)] = value;
  });
  sheet.row_heights = heights;
  if (sheet.repeat_row) {
    const repeatEnd = sheetRepeatEnd(sheet);
    if (row < sheet.repeat_row) {
      sheet.repeat_row -= 1;
      sheet.repeat_end_row = repeatEnd - 1;
    } else if (row <= repeatEnd) {
      if (sheet.repeat_row === repeatEnd) {
        sheet.repeat_row = null;
        sheet.repeat_end_row = null;
      } else {
        sheet.repeat_end_row = repeatEnd - 1;
      }
    }
  }
  sheet.rows -= 1;
  sheet.selection = { startRow: Math.min(row, sheet.rows), startColumn: 1, endRow: Math.min(row, sheet.rows), endColumn: 1 };
  workspace.columns.forEach((item) => {
    if (item.formula?.refs) item.formula.refs = item.formula.refs.filter((key) => !removedKeys.has(key));
  });
  syncDesignerRowFieldsFromSheet();
  removeUnusedDesignerColumns();
  renderActiveSheetPage();
}

function deleteSheetColumn(column) {
  const workspace = activeSheetWorkspace();
  const sheet = workspace.sheet;
  if (sheet.columns <= 1) throw new Error("工作表至少保留一列");
  const removedKeys = new Set(sheet.cells.filter((cell) => cell.column === column && cell.binding?.type === "measure").map((cell) => cell.binding.key));
  sheet.cells = sheet.cells.filter((cell) => cell.column !== column).map((cell) => ({ ...cell, column: cell.column > column ? cell.column - 1 : cell.column }));
  sheet.merges = sheet.merges.flatMap((merge) => {
    if (column < merge.start_column) return [{ ...merge, start_column: merge.start_column - 1, end_column: merge.end_column - 1 }];
    if (column > merge.end_column) return [merge];
    if (merge.start_column === merge.end_column) return [];
    return [{ ...merge, end_column: merge.end_column - 1 }];
  });
  const widths = {};
  Object.entries(sheet.column_widths || {}).forEach(([key, value]) => {
    let index = 0;
    for (const character of key) index = index * 26 + character.charCodeAt(0) - 64;
    if (index !== column) widths[sheetColumnName(index > column ? index - 1 : index)] = value;
  });
  sheet.column_widths = widths;
  sheet.columns -= 1;
  sheet.selection = { startRow: 1, startColumn: Math.min(column, sheet.columns), endRow: 1, endColumn: Math.min(column, sheet.columns) };
  workspace.columns.forEach((item) => {
    if (item.formula?.refs) item.formula.refs = item.formula.refs.filter((key) => !removedKeys.has(key));
  });
  syncDesignerRowFieldsFromSheet();
  removeUnusedDesignerColumns();
  renderActiveSheetPage();
}

function setDesignerColumnKind(column, value) {
  column.kind = value;
  if (value === "formula") {
    const defaults = inferredFormulaDefaults(column.label);
    column.formula = { op: defaults.op, refs: [] };
    column.output_unit = defaults.output_unit;
    column.output_unit_label = "";
    column.factor = measureOutputFactor(column);
  } else {
    column.formula = null;
    column.aggregation = "sum";
    column.filters = [];
  }
}

function updateDesignerColumn(event) {
  const workspace = activeSheetWorkspace();
  const row = event.target.closest("[data-column-index]");
  const column = workspace.columns[Number(row.dataset.columnIndex)];
  const prop = event.target.dataset.columnProp;
  const value = event.target.value;
  if (prop === "kind") {
    setDesignerColumnKind(column, value);
    renderActiveSheetPage();
    return;
  }
  if (prop === "formula_op") {
    column.formula = { ...(column.formula || { refs: [] }), op: value };
    if (value === "divide") {
      column.formula.refs = (column.formula.refs || []).slice(0, 2);
      if (column.output_unit === "custom" && !column.output_unit_label) {
        const defaults = inferredFormulaDefaults(column.label);
        column.output_unit = defaults.output_unit === "percent" ? "percent" : "ratio";
        column.factor = measureOutputFactor(column);
      }
    } else {
      column.output_unit = "custom";
      column.output_unit_label = "";
      column.factor = 1;
    }
  }
  else if (prop === "factor") column.factor = Number(value || 1);
  else if (prop === "output_unit") {
    column.output_unit = value;
    column.factor = value === "custom" ? 1 : measureOutputFactor(column);
  }
  else if (prop === "key") {
    const previous = column.key;
    column.key = value;
    workspace.columns.forEach((item) => {
      if (item.formula?.refs) item.formula.refs = item.formula.refs.map((ref) => ref === previous ? value : ref);
    });
  } else column[prop] = value;
  renderActiveSheetPage();
}

function addDesignerColumn() {
  const workspace = activeSheetWorkspace();
  const numeric = workspace.fields.find((field) => ["number", "integer"].includes(field.data_type));
  workspace.columns.push({ key: `value_${workspace.columns.length + 1}`, label: "统计值", kind: "measure", measure_field: numeric ? fieldName(numeric) : "", measure_sources: [], aggregation: "sum", output_unit: "custom", factor: 1, filters: [] });
  renderActiveSheetPage();
}

function addDesignerColumnFilter(columnIndex, scope = "target") {
  const column = activeSheetWorkspace().columns[columnIndex];
  if (!column) return;
  column.filters ||= [];
  const rule = { field: "", scope, op: "in", value: [] };
  if (scope === "pre") {
    const firstTargetIndex = column.filters.findIndex((item) => (item.scope || "target") !== "pre");
    column.filters.splice(firstTargetIndex >= 0 ? firstTargetIndex : column.filters.length, 0, rule);
  } else {
    column.filters.push(rule);
  }
  renderActiveSheetPage();
}

async function saveDesignerTemplate() {
  const designer = state.designer;
  if (!designer.code.trim() || !designer.name.trim()) throw new Error("请填写版式代码和版式名称");
  const layoutCells = designer.sheet.cells.map((cell) => ({
    ...cell,
    binding: { type: "none", prefix: "" },
  }));
  const { selection: _selection, zoom: _zoom, ...sheetConfig } = designer.sheet;
  sheetConfig.cells = layoutCells;
  sheetConfig.repeat_row = null;
  sheetConfig.repeat_end_row = null;
  const config = {
    layout_only: true,
    title: designer.name.trim(),
    row_fields: [],
    row_labels: [],
    row_value_labels: {},
    filters: [],
    columns: [],
    include_total: false,
    decimal_places: 2,
    unit_label: "",
    statistic_unit: "",
    excel: {},
    sheet: sheetConfig,
  };
  const editingTemplateId = designer.templateId;
  const saved = editingTemplateId
    ? await api(`/api/report-templates/${editingTemplateId}/versions`, {
      method: "POST",
      body: {
        name: designer.name.trim(),
        publish: true,
        preserve_bindings: true,
        config,
      },
    })
    : await api("/api/report-templates", {
      method: "POST",
      body: {
        code: designer.code.trim(),
        name: designer.name.trim(),
        category: "custom",
        publish: true,
        config,
      },
    });
  state.templates = await api("/api/report-templates");
  resetDesignerDraft();
  navigate("reports");
  await loadReportTemplate(saved.id);
  toast(editingTemplateId ? "报表修改已保存" : "报表已保存，可以继续绑定数据");
}

function openDatabaseDialog(database = null) {
  const canRename = !database || Number(database.table_count || 0) === 0;
  document.getElementById("databaseDialogTitle").textContent = database ? "编辑数据库信息" : "新建数据库";
  document.getElementById("databaseOriginalName").value = database?.database_name || "";
  document.getElementById("databaseName").value = database?.database_name || "";
  document.getElementById("databaseName").readOnly = Boolean(database) && !canRename;
  document.getElementById("databaseNameHelp").textContent = !database
    ? "只允许英文字母、数字和下划线，不能以数字开头"
    : canRename
      ? "当前数据库没有数据表，可以修改物理名称；保存时会要求再次确认"
      : "数据库中已有数据表，物理名称已锁定；仍可修改下方显示名称和备注";
  document.getElementById("databaseDisplayName").value = database?.display_name || "";
  document.getElementById("databaseDescription").value = database?.description || "";
  document.getElementById("databaseDialog").showModal();
  document.getElementById(database && !canRename ? "databaseDisplayName" : "databaseName").focus();
}

async function saveDatabase(event) {
  event.preventDefault();
  const originalName = document.getElementById("databaseOriginalName").value;
  const databaseName = document.getElementById("databaseName").value.trim();
  const payload = {
    display_name: document.getElementById("databaseDisplayName").value.trim(),
    description: document.getElementById("databaseDescription").value.trim() || null,
  };
  const renaming = Boolean(originalName) && databaseName !== originalName;
  if (renaming && !window.confirm(`确认将空数据库 ${originalName} 重命名为 ${databaseName}？`)) return;
  try {
    if (!originalName || renaming) payload.database_name = databaseName;
    if (renaming) payload.confirmation = originalName;
    const result = await api(originalName ? `/api/databases/${encodeURIComponent(originalName)}` : "/api/databases", {
      method: originalName ? "PATCH" : "POST",
      body: payload,
    });
    state.databaseName = result.database_name || originalName || databaseName;
    await loadBaseData();
    document.getElementById("databaseDialog").close();
    toast(renaming ? "数据库名称及内部引用已更新" : originalName ? "数据库信息已更新" : "数据库已创建");
    renderPage();
  } catch (error) {
    toast(`操作失败：${error.message}`, "error");
    document.getElementById("databaseName").focus();
    document.getElementById("databaseName").select();
  }
}

function openTableDialog(table = null) {
  if (!state.databaseName) throw new Error("请先选择数据库");
  document.getElementById("tableDialogTitle").textContent = table ? "编辑数据表信息" : "新建数据表";
  document.getElementById("tableOriginalName").value = table?.name || "";
  document.getElementById("tableDatabaseName").value = state.databaseName;
  document.getElementById("tableName").value = table?.name || "";
  document.getElementById("tableName").readOnly = false;
  document.getElementById("tableNameHelp").textContent = table
    ? "可以修改物理表名称；系统会同步导入、字典和报表绑定，软件外部的 SQL 引用需自行修改"
    : "新表先创建为空白表，首次导入时按来源数据建立字段结构";
  document.getElementById("tableDisplayName").value = table?.display_name || "";
  document.getElementById("tableDescription").value = table?.description || "";
  document.getElementById("tableDialog").showModal();
  document.getElementById("tableName").focus();
}

async function saveManagedTable(event) {
  event.preventDefault();
  const originalName = document.getElementById("tableOriginalName").value;
  const tableName = document.getElementById("tableName").value.trim();
  const payload = {
    display_name: document.getElementById("tableDisplayName").value.trim(),
    description: document.getElementById("tableDescription").value.trim() || null,
  };
  const renaming = Boolean(originalName) && tableName !== originalName;
  if (renaming && !window.confirm(`确认将数据表 ${originalName} 重命名为 ${tableName}？系统外部的 SQL、视图或程序引用不会自动修改。`)) return;
  if (!originalName || renaming) payload.table_name = tableName;
  if (renaming) payload.confirmation = originalName;
  try {
    const result = await api(`/api/databases/${encodeURIComponent(state.databaseName)}/tables${originalName ? `/${encodeURIComponent(originalName)}` : ""}`, {
      method: originalName ? "PATCH" : "POST",
      body: payload,
    });
    state.selectedTableName = result.table_name || tableName;
    await loadBaseData();
    document.getElementById("tableDialog").close();
    toast(renaming ? "数据表名称及内部引用已更新" : originalName ? "数据表信息已更新" : "空白数据表已创建");
    renderWorkspaces();
  } catch (error) {
    toast(`操作失败：${error.message}`, "error");
    document.getElementById("tableName").focus();
    document.getElementById("tableName").select();
  }
}

function dictionaryFieldTypeParts(field = {}) {
  field = field || {};
  const rawType = String(field.data_type || "varchar").toLowerCase();
  const columnType = String(field.column_type || "");
  const numberParts = columnType.match(/\((\d+)(?:,(\d+))?\)/);
  const dataType = rawType === "int" || rawType === "mediumint" || rawType === "smallint"
    ? "integer"
    : rawType === "tinyint"
      ? "boolean"
      : rawType;
  return {
    dataType,
    length: ["varchar", "char"].includes(dataType) ? Number(numberParts?.[1] || (dataType === "char" ? 1 : 255)) : 255,
    precision: dataType === "decimal" ? Number(numberParts?.[1] || 18) : 18,
    scale: dataType === "decimal" ? Number(numberParts?.[2] || 2) : 2,
  };
}

function syncDictionaryFieldTypeControls() {
  const dataType = document.getElementById("dictionaryFieldDataType").value;
  document.getElementById("dictionaryFieldLengthWrap").hidden = !["varchar", "char"].includes(dataType);
  document.getElementById("dictionaryFieldPrecisionWrap").hidden = dataType !== "decimal";
  document.getElementById("dictionaryFieldScaleWrap").hidden = dataType !== "decimal";
  document.getElementById("dictionaryFieldLength").max = dataType === "char" ? "255" : "10000";
}

function openDictionaryStructureDialog(detail = null) {
  document.getElementById("dictionaryStructureDialogTitle").textContent = detail ? "编辑字段结构" : "新增字段结构";
  document.getElementById("dictionaryStructureOriginalName").value = detail?.table_name || "";
  document.getElementById("dictionaryStructureTableName").value = detail?.table_name || "";
  document.getElementById("dictionaryStructureName").value = detail?.name || "";
  document.getElementById("dictionaryStructureDialog").showModal();
  document.getElementById("dictionaryStructureTableName").focus();
}

async function saveDictionaryStructure(event) {
  event.preventDefault();
  const original = document.getElementById("dictionaryStructureOriginalName").value;
  const tableName = document.getElementById("dictionaryStructureTableName").value.trim();
  const name = document.getElementById("dictionaryStructureName").value.trim();
  const renaming = Boolean(original) && original !== tableName;
  if (renaming && !window.confirm(`确认将字段结构 ${original} 重命名为 ${tableName}？系统会同步内部字典关联。`)) return;
  const result = await api(`/api/dictionaries/structures${original ? `/${encodeURIComponent(original)}` : ""}`, {
    method: original ? "PATCH" : "POST",
    body: original
      ? { table_name: tableName, name, confirmation: renaming ? original : null }
      : { table_name: tableName, name },
  });
  document.getElementById("dictionaryStructureDialog").close();
  await refreshDictionaryCatalog({ structureName: result.table_name });
  toast(original ? "字段结构已更新" : "字段结构已创建");
}

function openDictionaryFieldDialog(field = null) {
  const detail = state.dictionary.structureDetail;
  if (!detail) return;
  const parts = dictionaryFieldTypeParts(field);
  document.getElementById("dictionaryFieldDialogTitle").textContent = field ? "编辑结构字段" : "新增结构字段";
  document.getElementById("dictionaryFieldOriginalName").value = field?.name || "";
  document.getElementById("dictionaryFieldStructure").value = `${detail.name} (${detail.table_name})`;
  document.getElementById("dictionaryFieldName").value = field?.name || "";
  document.getElementById("dictionaryFieldLabel").value = field?.label || "";
  document.getElementById("dictionaryFieldDataType").value = parts.dataType;
  document.getElementById("dictionaryFieldLength").value = parts.length;
  document.getElementById("dictionaryFieldPrecision").value = parts.precision;
  document.getElementById("dictionaryFieldScale").value = parts.scale;
  document.getElementById("dictionaryFieldNullable").checked = field?.nullable !== false;
  const selected = new Set((field?.dictionaries || []).map((item) => item.dict_type));
  document.getElementById("dictionaryFieldTypeChoices").innerHTML = state.dictionary.types.map((item) => `
    <label><input type="checkbox" value="${escapeHtml(item.dict_type)}" ${selected.has(item.dict_type) ? "checked" : ""}>
      <span><strong>${escapeHtml(item.dict_name)}</strong><small>${escapeHtml(item.dict_type)}</small></span>
    </label>`).join("") || '<span class="field-help">当前没有代码字典，可先在“代码编号”页创建。</span>';
  syncDictionaryFieldTypeControls();
  document.getElementById("dictionaryFieldDialog").showModal();
  document.getElementById("dictionaryFieldName").focus();
}

async function saveDictionaryField(event) {
  event.preventDefault();
  const tableName = state.dictionary.selectedStructure;
  const original = document.getElementById("dictionaryFieldOriginalName").value;
  const fieldName = document.getElementById("dictionaryFieldName").value.trim();
  const dataType = document.getElementById("dictionaryFieldDataType").value;
  const renaming = Boolean(original) && original !== fieldName;
  if (renaming && !window.confirm(`确认将字段 ${original} 重命名为 ${fieldName}？已导入业务表中的同名字段不会被修改。`)) return;
  const payload = {
    field_name: fieldName,
    label: document.getElementById("dictionaryFieldLabel").value.trim(),
    data_type: dataType,
    length: ["varchar", "char"].includes(dataType) ? Number(document.getElementById("dictionaryFieldLength").value) : null,
    precision: dataType === "decimal" ? Number(document.getElementById("dictionaryFieldPrecision").value) : null,
    scale: dataType === "decimal" ? Number(document.getElementById("dictionaryFieldScale").value) : null,
    nullable: document.getElementById("dictionaryFieldNullable").checked,
    dictionary_types: [...document.querySelectorAll('#dictionaryFieldTypeChoices input[type="checkbox"]:checked')].map((item) => item.value),
    confirmation: renaming ? original : null,
  };
  await api(`/api/dictionaries/structures/${encodeURIComponent(tableName)}/fields${original ? `/${encodeURIComponent(original)}` : ""}`, {
    method: original ? "PATCH" : "POST",
    body: payload,
  });
  document.getElementById("dictionaryFieldDialog").close();
  await refreshDictionaryCatalog({ structureName: tableName });
  toast(original ? "结构字段已更新" : "结构字段已新增");
}

function openDictionaryTypeDialog(detail = null) {
  document.getElementById("dictionaryTypeDialogTitle").textContent = detail ? "编辑代码字典" : "新增代码字典";
  document.getElementById("dictionaryTypeOriginalCode").value = detail?.dict_type || "";
  document.getElementById("dictionaryTypeCode").value = detail?.dict_type || "";
  document.getElementById("dictionaryTypeName").value = detail?.dict_name || "";
  document.getElementById("dictionaryTypeNote").value = detail?.note || "";
  document.getElementById("dictionaryTypeDialog").showModal();
  document.getElementById("dictionaryTypeCode").focus();
}

async function saveDictionaryType(event) {
  event.preventDefault();
  const original = document.getElementById("dictionaryTypeOriginalCode").value;
  const dictType = document.getElementById("dictionaryTypeCode").value.trim();
  const dictName = document.getElementById("dictionaryTypeName").value.trim();
  const note = document.getElementById("dictionaryTypeNote").value.trim() || null;
  const renaming = Boolean(original) && original !== dictType;
  if (renaming && !window.confirm(`确认将字典编码 ${original} 重命名为 ${dictType}？字段映射和业务表关联会同步更新。`)) return;
  const result = await api(`/api/dictionaries/types${original ? `/${encodeURIComponent(original)}` : ""}`, {
    method: original ? "PATCH" : "POST",
    body: original
      ? { dict_type: dictType, dict_name: dictName, note, confirmation: renaming ? original : null }
      : { dict_type: dictType, dict_name: dictName, note },
  });
  document.getElementById("dictionaryTypeDialog").close();
  await refreshDictionaryCatalog({ dictType: result.dict_type });
  toast(original ? "代码字典已更新" : "代码字典已创建");
}

function openDictionaryItemDialog(item = null) {
  const detail = state.dictionary.typeDetail;
  if (!detail) return;
  const isUnit = detail.kind === "unit";
  document.getElementById("dictionaryItemDialogTitle").textContent = item ? (isUnit ? "编辑单位记录" : "编辑代码项") : (isUnit ? "新增单位记录" : "新增代码项");
  document.getElementById("dictionaryItemOriginalCode").value = item?.code || "";
  document.getElementById("dictionaryItemKind").value = detail.kind;
  document.getElementById("dictionaryItemType").value = `${detail.dict_name} (${detail.dict_type})`;
  document.getElementById("dictionaryItemCode").value = item?.code || "";
  document.getElementById("dictionaryItemName").value = item?.name || "";
  document.getElementById("dictionaryItemSort").value = item?.sort_no || "";
  document.getElementById("dictionaryItemNote").value = item?.note || "";
  document.getElementById("dictionaryItemParentWrap").hidden = isUnit;
  document.getElementById("dictionaryUnitFields").hidden = !isUnit;
  document.getElementById("dictionaryItemParent").innerHTML = `<option value="">无上级代码</option>${(detail.items || [])
    .filter((candidate) => candidate.code !== item?.code)
    .map((candidate) => `<option value="${escapeHtml(candidate.code)}" ${candidate.code === item?.parent_code ? "selected" : ""}>${"　".repeat(Math.min(4, Number(candidate.level || 0)))}${escapeHtml(candidate.code)} · ${escapeHtml(candidate.name)}</option>`)
    .join("")}`;
  document.getElementById("dictionaryItemSourceNo").value = item?.source_no || "";
  document.getElementById("dictionaryItemSourceTable").value = item?.source_table || detail.dict_type.split("_", 1)[0];
  document.getElementById("dictionaryItemAdminRegion").value = item?.admin_region || "";
  document.getElementById("dictionaryItemUnitType").value = item?.unit_type || "";
  document.getElementById("dictionaryItemProtectionLevel").value = item?.protection_level || "";
  document.getElementById("dictionaryItemDepartment").value = item?.competent_department || "";
  document.getElementById("dictionaryItemDialog").showModal();
  document.getElementById("dictionaryItemCode").focus();
}

async function saveDictionaryItem(event) {
  event.preventDefault();
  const dictType = state.dictionary.selectedType;
  const original = document.getElementById("dictionaryItemOriginalCode").value;
  const code = document.getElementById("dictionaryItemCode").value.trim();
  const isUnit = document.getElementById("dictionaryItemKind").value === "unit";
  const renaming = Boolean(original) && original !== code;
  if (renaming && !window.confirm(`确认将代码 ${original} 修改为 ${code}？其直接下级会同步改用新上级代码。`)) return;
  const payload = {
    code,
    name: document.getElementById("dictionaryItemName").value.trim(),
    parent_code: isUnit ? null : document.getElementById("dictionaryItemParent").value || null,
    sort_no: Number(document.getElementById("dictionaryItemSort").value) || null,
    note: document.getElementById("dictionaryItemNote").value.trim() || null,
    source_no: isUnit ? Number(document.getElementById("dictionaryItemSourceNo").value) || null : null,
    source_table: isUnit ? document.getElementById("dictionaryItemSourceTable").value.trim() || null : null,
    admin_region: isUnit ? document.getElementById("dictionaryItemAdminRegion").value.trim() || null : null,
    unit_type: isUnit ? document.getElementById("dictionaryItemUnitType").value.trim() || null : null,
    protection_level: isUnit ? document.getElementById("dictionaryItemProtectionLevel").value.trim() || null : null,
    competent_department: isUnit ? document.getElementById("dictionaryItemDepartment").value.trim() || null : null,
    confirmation: renaming ? original : null,
  };
  await api(`/api/dictionaries/types/${encodeURIComponent(dictType)}/items${original ? `/${encodeURIComponent(original)}` : ""}`, {
    method: original ? "PATCH" : "POST",
    body: payload,
  });
  document.getElementById("dictionaryItemDialog").close();
  await refreshDictionaryCatalog({ dictType });
  toast(original ? "字典项目已更新" : "字典项目已新增");
}

function openDeleteDialog(kind, name, options = {}) {
  const isDatabase = kind === "database";
  const isTemplate = kind === "template";
  const isBatch = kind === "batch";
  const dictionaryTitles = {
    "dictionary-structure": "删除字段结构",
    "dictionary-field": "删除结构字段",
    "dictionary-type": "删除代码字典",
    "dictionary-item": "删除代码项目",
  };
  const dictionaryMessages = {
    "dictionary-structure": `将永久删除字段结构“${options.displayName || name}”及其中的全部标准字段，不会删除业务数据库中的数据表。`,
    "dictionary-field": `将从标准结构中永久删除字段“${options.displayName || name}”，不会删除已经导入的业务字段。`,
    "dictionary-type": `将永久删除代码字典“${options.displayName || name}”、全部代码项及字段关联。`,
    "dictionary-item": `将永久删除代码项目“${options.displayName || name}”。存在下级代码时系统会拒绝删除。`,
  };
  state.pendingDelete = { kind, name, ...options };
  document.getElementById("deleteDialogTitle").textContent = dictionaryTitles[kind] || (isDatabase ? "删除数据库" : isTemplate ? "删除报表版式" : isBatch ? "彻底清除批次数据" : "删除数据表");
  document.getElementById("deleteDialogMessage").textContent = dictionaryMessages[kind] || (isDatabase
    ? `将永久删除数据库 ${name} 及其中全部数据。`
    : isTemplate
      ? `将删除自定义版式“${options.displayName || name}”及其已发布版本。数据库中的业务数据不会受影响。`
      : isBatch
        ? `将永久删除批次“${name}”写入数据表的全部记录。数据库和数据表结构会保留，此操作不可撤销。`
        : `将永久删除数据表 ${name} 及其中全部数据。`);
  document.getElementById("deleteExpectedName").textContent = name;
  document.getElementById("deleteConfirmation").value = "";
  const confirmButton = document.getElementById("deleteConfirmButton");
  confirmButton.textContent = kind.startsWith("dictionary-") ? "确认删除" : isTemplate ? "删除版式" : isBatch ? "彻底清除" : "永久删除";
  confirmButton.disabled = true;
  document.getElementById("deleteDialog").showModal();
  document.getElementById("deleteConfirmation").focus();
}

async function confirmDelete(event) {
  event.preventDefault();
  const pending = state.pendingDelete;
  if (!pending) return;
  const confirmation = document.getElementById("deleteConfirmation").value;
  if (confirmation !== pending.name) {
    toast("输入的名称不一致，未执行删除", "error");
    return;
  }
  const button = document.getElementById("deleteConfirmButton");
  button.disabled = true;
  button.textContent = "正在删除";
  let dictionaryChanged = false;
  try {
    if (pending.kind === "database") {
      await api(`/api/databases/${encodeURIComponent(pending.name)}/drop`, {
        method: "POST",
        body: { confirmation },
      });
      state.databaseName = null;
      state.workspaceId = null;
      localStorage.removeItem("databaseName");
      localStorage.removeItem("workspaceId");
      toast("数据库已永久删除", "warning");
    } else if (pending.kind === "batch") {
      const result = await api(`/api/imports/${pending.id}/purge`, {
        method: "POST",
        body: { confirmation },
      });
      toast(`已彻底清除 ${formatNumber(result.deleted_rows)} 条批次数据`, "warning");
    } else if (pending.kind === "template") {
      await api(`/api/report-templates/${pending.id}`, { method: "DELETE" });
      if (state.report.templateId === pending.id) {
        state.report.templateId = null;
        state.report.templateConfig = null;
        state.report.binding = null;
        state.report.preview = null;
      }
      if (state.designer.code.trim() === pending.name) resetDesignerDraft();
      toast("自定义版式已删除", "warning");
    } else if (pending.kind === "dictionary-structure") {
      await api(`/api/dictionaries/structures/${encodeURIComponent(pending.name)}`, {
        method: "DELETE",
        body: { confirmation },
      });
      state.dictionary.selectedStructure = null;
      state.dictionary.structureDetail = null;
      dictionaryChanged = true;
      toast("字段结构已删除", "warning");
    } else if (pending.kind === "dictionary-field") {
      await api(`/api/dictionaries/structures/${encodeURIComponent(pending.tableName)}/fields/${encodeURIComponent(pending.name)}`, {
        method: "DELETE",
        body: { confirmation },
      });
      dictionaryChanged = true;
      toast("结构字段已删除", "warning");
    } else if (pending.kind === "dictionary-type") {
      await api(`/api/dictionaries/types/${encodeURIComponent(pending.name)}`, {
        method: "DELETE",
        body: { confirmation },
      });
      state.dictionary.selectedType = null;
      state.dictionary.typeDetail = null;
      dictionaryChanged = true;
      toast("代码字典已删除", "warning");
    } else if (pending.kind === "dictionary-item") {
      await api(`/api/dictionaries/types/${encodeURIComponent(pending.dictType)}/items/${encodeURIComponent(pending.name)}`, {
        method: "DELETE",
        body: { confirmation },
      });
      dictionaryChanged = true;
      toast("代码项目已删除", "warning");
    } else {
      await api(`/api/databases/${encodeURIComponent(state.databaseName)}/tables/${encodeURIComponent(pending.name)}/drop`, {
        method: "POST",
        body: { confirmation },
      });
      state.selectedTableName = null;
      state.selectedTableFields = [];
      toast("数据表已永久删除", "warning");
    }
    state.pendingDelete = null;
    document.getElementById("deleteDialog").close();
    if (dictionaryChanged) {
      await refreshDictionaryCatalog({
        structureName: pending.kind === "dictionary-field" ? pending.tableName : undefined,
        dictType: pending.kind === "dictionary-item" ? pending.dictType : undefined,
      });
    } else {
      await loadBaseData();
      renderPage();
    }
  } catch (error) {
    toast(error.message, "error");
  } finally {
    button.textContent = pending.kind.startsWith("dictionary-") ? "确认删除" : pending.kind === "template" ? "删除版式" : pending.kind === "batch" ? "彻底清除" : "永久删除";
    button.disabled = document.getElementById("deleteConfirmation").value !== (state.pendingDelete?.name || pending.name);
  }
}

async function handleAction(action, element) {
  const sheetWorkspace = activeSheetWorkspace();
  if (action === "select-dictionary-structure") return selectDictionaryStructure(element.dataset.name);
  if (action === "select-dictionary-type") return selectDictionaryType(element.dataset.name);
  if (action === "new-dictionary-structure") return openDictionaryStructureDialog();
  if (action === "edit-dictionary-structure") return openDictionaryStructureDialog(state.dictionary.structureDetail);
  if (action === "delete-dictionary-structure") {
    const detail = state.dictionary.structureDetail;
    return openDeleteDialog("dictionary-structure", detail.table_name, { displayName: detail.name });
  }
  if (action === "new-dictionary-field") return openDictionaryFieldDialog();
  if (action === "edit-dictionary-field") {
    const requestedName = String(element.dataset.name || "").trim().toLocaleLowerCase("zh-CN");
    const field = state.dictionary.structureDetail?.fields?.find(
      (item) => String(item.name || item.field_name || "").trim().toLocaleLowerCase("zh-CN") === requestedName,
    );
    if (!field) throw new Error(`没有找到字段：${element.dataset.name || "未知字段"}，请刷新页面后重试`);
    return openDictionaryFieldDialog(field);
  }
  if (action === "delete-dictionary-field") {
    return openDeleteDialog("dictionary-field", element.dataset.name, {
      tableName: state.dictionary.selectedStructure,
      displayName: element.dataset.displayName,
    });
  }
  if (action === "new-dictionary-type") return openDictionaryTypeDialog();
  if (action === "edit-dictionary-type") return openDictionaryTypeDialog(state.dictionary.typeDetail);
  if (action === "delete-dictionary-type") {
    const detail = state.dictionary.typeDetail;
    return openDeleteDialog("dictionary-type", detail.dict_type, { displayName: detail.dict_name });
  }
  if (action === "new-dictionary-item") return openDictionaryItemDialog();
  if (action === "edit-dictionary-item") {
    const item = state.dictionary.typeDetail?.items?.find((candidate) => candidate.code === element.dataset.code);
    return openDictionaryItemDialog(item);
  }
  if (action === "delete-dictionary-item") {
    return openDeleteDialog("dictionary-item", element.dataset.code, {
      dictType: state.dictionary.selectedType,
      displayName: element.dataset.displayName,
    });
  }
  if (action === "new-template") { resetDesignerDraft(); navigate("designer"); return; }
  if (action === "cancel-template-edit") { resetDesignerDraft(); navigate("reports"); return; }
  if (action === "new-database") return openDatabaseDialog();
  if (action === "edit-database") return openDatabaseDialog(currentDatabase());
  if (action === "select-database") {
    state.selectedTableName = null;
    state.selectedTableFields = [];
    await activateDatabase(element.dataset.name);
    renderDatabaseSelect();
    renderPage();
    return;
  }
  if (action === "delete-database") {
    return openDeleteDialog("database", state.databaseName);
  }
  if (action === "new-table") return openTableDialog();
  if (action === "edit-table") return openTableDialog(state.tables.find((item) => item.name === element.dataset.name));
  if (action === "delete-table") {
    return openDeleteDialog("table", element.dataset.name);
  }
  if (action === "delete-template") {
    return openDeleteDialog("template", element.dataset.code, {
      id: Number(element.dataset.id),
      displayName: element.dataset.name,
    });
  }
  if (action === "show-table-fields") {
    state.selectedTableName = element.dataset.name;
    state.selectedTableFields = [];
    renderWorkspaces();
    const [fields, dictionaryTypes] = await Promise.all([
      api(`/api/databases/${encodeURIComponent(state.databaseName)}/tables/${encodeURIComponent(element.dataset.name)}/fields`),
      state.dictionaryTypes.length ? Promise.resolve(state.dictionaryTypes) : api("/api/dictionaries/types"),
    ]);
    state.selectedTableFields = fields;
    state.dictionaryTypes = dictionaryTypes;
    renderWorkspaces();
    return;
  }
  if (action === "auto-link-table-dictionary") {
    const result = await api(`/api/databases/${encodeURIComponent(state.databaseName)}/tables/${encodeURIComponent(state.selectedTableName)}/dictionary-bindings/auto`, { method: "POST" });
    state.selectedTableFields = await api(`/api/databases/${encodeURIComponent(state.databaseName)}/tables/${encodeURIComponent(state.selectedTableName)}/fields`);
    renderWorkspaces();
    toast(`字典关联完成：精确关联 ${result.matched}，待确认 ${result.ambiguous}，无代码字典 ${result.unmatched}`);
    return;
  }
  if (action === "save-field-dictionary") {
    const fieldName = element.dataset.field;
    const selected = element.closest("tr")?.querySelector(".field-dictionary-select")?.value || "";
    await api(`/api/databases/${encodeURIComponent(state.databaseName)}/tables/${encodeURIComponent(state.selectedTableName)}/fields/${encodeURIComponent(fieldName)}/dictionary-binding`, {
      method: "PATCH",
      body: { dictionary_types: selected ? [selected] : [] },
    });
    state.selectedTableFields = await api(`/api/databases/${encodeURIComponent(state.databaseName)}/tables/${encodeURIComponent(state.selectedTableName)}/fields`);
    renderWorkspaces();
    toast(selected ? "字段字典关联已保存" : "字段已设为不关联代码字典");
    return;
  }
  if (action === "close-table-fields") { state.selectedTableName = null; state.selectedTableFields = []; renderWorkspaces(); return; }
  if (action === "refresh") {
    await loadBaseData();
    navigate(state.page);
    return;
  }
  if (action === "clear-inspection") { state.inspectedBatch = null; renderImports(); return; }
  if (action === "commit-import") return commitInspectedImport();
  if (action === "set-current") { await api(`/api/imports/${element.dataset.id}/set-current`, { method: "POST" }); await loadBatches(); toast("当前批次已更新"); renderPage(); return; }
  if (action === "delete-batch") { if (!window.confirm("确认隐藏该导入批次？数据库中的记录不会删除。")) return; await api(`/api/imports/${element.dataset.id}`, { method: "DELETE" }); await loadBatches(); toast("批次已隐藏", "warning"); renderPage(); return; }
  if (action === "purge-batch") return openDeleteDialog("batch", element.dataset.name, { id: Number(element.dataset.id) });
  if (action === "load-records") return loadRecords(1);
  if (action === "export-detail") return exportDetail();
  if (action === "page-prev") return loadRecords(Math.max(1, state.browser.page - 1));
  if (action === "page-next") return loadRecords(state.browser.page + 1);
  if (action === "preview-report") return previewReport();
  if (action === "export-report") return exportReport();
  if (action === "view-report-template") return viewReportTemplate(Number(element.dataset.id));
  if (action === "edit-report-template") return editReportTemplate(Number(element.dataset.id));
  if (action === "close-template-browser") { state.report.browser = null; renderReports(); return; }
  if (action === "use-report-template") {
    state.report.browser = null;
    await loadReportTemplate(Number(element.dataset.templateId));
    pageContent.scrollIntoView({ block: "start" });
    return;
  }
  if (action === "use-report-binding") {
    const templateId = Number(element.dataset.templateId);
    const bindingId = Number(element.dataset.bindingId);
    const browserPreset = state.report.browser?.bindings?.find((item) => item.id === bindingId);
    if (bindingPresetIsInvalid(browserPreset)) {
      toast(bindingValidationMessage(browserPreset), "error");
      return;
    }
    state.report.browser = null;
    await loadReportTemplate(templateId);
    await loadReportBindingPreset(bindingId);
    pageContent.scrollIntoView({ block: "start" });
    return;
  }
  if (action === "edit-saved-binding") {
    const preset = activeReportBindingPreset();
    state.report.bindingDraftName = preset?.name || "";
    state.report.bindingId = null;
    renderReports();
    toast("已打开配置副本，修改后可用原名称覆盖保存或另存新名称");
    return;
  }
  if (action === "save-report-binding") return openReportBindingDialog();
  if (action === "add-report-filter") { state.report.filters.push({ field: "", op: "eq", value: "" }); renderReports(); return; }
  if (action === "remove-report-filter") { state.report.filters.splice(Number(element.dataset.index), 1); renderReports(); return; }
  if (action === "add-detail-filter") { state.browser.filters.push({ field: "", op: "eq", value: "" }); renderData(); return; }
  if (action === "remove-detail-filter") { state.browser.filters.splice(Number(element.dataset.index), 1); renderData(); return; }
  if (action === "add-designer-filter") { state.designer.filters.push({ field: "", op: "eq", value: "" }); renderDesigner(); return; }
  if (action === "remove-designer-filter") { state.designer.filters.splice(Number(element.dataset.index), 1); renderDesigner(); return; }
  if (action === "add-row-dimension") {
    const unused = state.designer.fields.find((field) => !state.designer.rowFields.includes(fieldName(field)));
    state.designer.rowFields.push(unused ? fieldName(unused) : "");
    state.designer.rowLabels.push(unused?.label || `分类${state.designer.rowFields.length}`);
    renderDesigner();
    return;
  }
  if (action === "remove-row-dimension") {
    state.designer.rowFields.splice(Number(element.dataset.index), 1);
    state.designer.rowLabels.splice(Number(element.dataset.index), 1);
    renderDesigner();
    return;
  }
  if (action === "choose-layout-file") { document.getElementById("layoutFile")?.click(); return; }
  if (action === "reset-sheet") { sheetWorkspace.sheet = createBlankSheet(); renderActiveSheetPage(); return; }
  if (action === "sheet-add-row") { sheetWorkspace.sheet.rows = Math.min(200, sheetWorkspace.sheet.rows + 1); renderActiveSheetPage(); return; }
  if (action === "sheet-delete-row") return deleteSheetRow(normalizeSheetSelection().startRow);
  if (action === "sheet-add-column") { sheetWorkspace.sheet.columns = Math.min(100, sheetWorkspace.sheet.columns + 1); renderActiveSheetPage(); return; }
  if (action === "sheet-delete-column") return deleteSheetColumn(normalizeSheetSelection().startColumn);
  if (action === "sheet-merge") return mergeSheetSelection();
  if (action === "sheet-unmerge") return unmergeSheetSelection();
  if (action === "sheet-zoom-out") { sheetWorkspace.sheet.zoom = Math.max(0.5, Number(sheetWorkspace.sheet.zoom || 1) - 0.1); renderActiveSheetPage(); return; }
  if (action === "sheet-zoom-reset") { sheetWorkspace.sheet.zoom = 1; renderActiveSheetPage(); return; }
  if (action === "sheet-zoom-in") { sheetWorkspace.sheet.zoom = Math.min(1.8, Number(sheetWorkspace.sheet.zoom || 1) + 0.1); renderActiveSheetPage(); return; }
  if (action === "sheet-bold") { forEachSelectedSheetCell((cell) => { cell.style.bold = !cell.style.bold; cell.style_modified = true; }); renderActiveSheetPage(); return; }
  if (action === "sheet-fill-color") {
    applySheetFill(element.dataset.color);
    renderActiveSheetPage();
    toast("已为所选区域设置填充色");
    return;
  }
  if (action === "sheet-fill-clear") {
    applySheetFill(null);
    renderActiveSheetPage();
    toast("已清除所选区域填充色");
    return;
  }
  if (["sheet-border", "sheet-border-all"].includes(action)) {
    const selection = normalizeSheetSelection();
    applySheetBorders(selection, true);
    renderActiveSheetPage();
    toast(`已为 ${cellCoordinate(selection.startRow, selection.startColumn)}:${cellCoordinate(selection.endRow, selection.endColumn)} 设置全部边框`);
    return;
  }
  if (action === "sheet-border-none") {
    applySheetBorders(normalizeSheetSelection(), false);
    renderActiveSheetPage();
    toast("已清除所选区域边框");
    return;
  }
  if (action === "sheet-border-table") {
    const range = sheetFullRange();
    applySheetBorders(range, true);
    sheetWorkspace.sheet.selection = range;
    renderActiveSheetPage();
    toast(`已为整个版式 ${cellCoordinate(range.startRow, range.startColumn)}:${cellCoordinate(range.endRow, range.endColumn)} 设置边框`);
    return;
  }
  if (action === "sheet-align-left") { forEachSelectedSheetCell((cell) => { cell.style.horizontal = "left"; cell.style_modified = true; }); renderActiveSheetPage(); return; }
  if (action === "sheet-align-center") { forEachSelectedSheetCell((cell) => { cell.style.horizontal = "center"; cell.style_modified = true; }); renderActiveSheetPage(); return; }
  if (action === "sheet-align-right") { forEachSelectedSheetCell((cell) => { cell.style.horizontal = "right"; cell.style_modified = true; }); renderActiveSheetPage(); return; }
  if (action === "sheet-repeat-row") {
    const selection = normalizeSheetSelection();
    const dynamicRows = sheetWorkspace.sheet.cells
      .filter((cell) => ["row_field", "measure"].includes(cell.binding?.type))
      .map((cell) => cell.row);
    const start = Math.min(selection.startRow, ...(dynamicRows.length ? dynamicRows : [selection.startRow]));
    const end = Math.max(selection.endRow, ...(dynamicRows.length ? dynamicRows : [selection.endRow]));
    setRepeatRegion(start, end);
    renderActiveSheetPage();
    toast(`${repeatRegionLabel(sheetWorkspace.sheet)}已设为重复数据区域`);
    return;
  }
  if (action === "set-metric-factor") {
    const column = sheetWorkspace.columns[Number(element.dataset.columnIndex)];
    if (column) {
      column.output_unit = "custom";
      column.factor = Number(element.dataset.factor);
    }
    renderActiveSheetPage();
    return;
  }
  if (action === "add-metric-source") {
    const columnIndex = Number(element.dataset.columnIndex);
    const column = sheetWorkspace.columns[columnIndex];
    const field = document.getElementById(`metricSourceField-${columnIndex}`)?.value;
    if (!column || !field) throw new Error("请先选择要添加的数值字段");
    const sources = makeMeasureSourcesEditable(column);
    if (!sources.some((source) => source.field === field)) {
      sources.push({ field, unit: "custom", unit_label: "", factor: 1, zero_is_null: true });
    }
    column.measure_field = sources[0]?.field || "";
    renderActiveSheetPage();
    return;
  }
  if (["move-metric-source-up", "move-metric-source-down", "remove-metric-source"].includes(action)) {
    const column = sheetWorkspace.columns[Number(element.dataset.columnIndex)];
    if (!column) return;
    const sources = makeMeasureSourcesEditable(column);
    const sourceIndex = Number(element.dataset.sourceIndex);
    if (action === "remove-metric-source") {
      sources.splice(sourceIndex, 1);
    } else {
      const nextIndex = action === "move-metric-source-up" ? sourceIndex - 1 : sourceIndex + 1;
      if (nextIndex >= 0 && nextIndex < sources.length) {
        [sources[sourceIndex], sources[nextIndex]] = [sources[nextIndex], sources[sourceIndex]];
      }
    }
    column.measure_field = sources[0]?.field || "";
    renderActiveSheetPage();
    return;
  }
  if (action === "copy-previous-metric-rule") {
    const target = sheetWorkspace.columns[Number(element.dataset.columnIndex)];
    const source = sheetWorkspace.columns[Number(element.dataset.sourceIndex)];
    if (!target || !source || source.kind !== "measure") throw new Error("左侧没有可沿用的数据库统计规则");
    target.measure_field = source.measure_field;
    target.measure_sources = JSON.parse(JSON.stringify(source.measure_sources || []));
    target.aggregation = source.aggregation;
    target.factor = source.factor;
    target.filters = JSON.parse(JSON.stringify(source.filters || []));
    renderActiveSheetPage();
    toast(`已沿用“${source.label}”的规则，可直接修改最后一层类别`);
    return;
  }
  if (action === "change-metric-kind") {
    const column = sheetWorkspace.columns[Number(element.dataset.columnIndex)];
    if (!column) return;
    setDesignerColumnKind(column, element.dataset.kind || "measure");
    renderActiveSheetPage();
    return;
  }
  if (["move-formula-ref-up", "move-formula-ref-down", "remove-formula-ref", "swap-formula-division"].includes(action)) {
    const column = sheetWorkspace.columns[Number(element.dataset.columnIndex)];
    const refs = column?.formula?.refs;
    if (!column || !Array.isArray(refs)) return;
    if (action === "swap-formula-division") {
      if (refs.length !== 2) throw new Error("相除公式需要先选择两个结果格");
      [refs[0], refs[1]] = [refs[1], refs[0]];
      toast("已交换分子和分母");
    } else {
      const refIndex = Number(element.dataset.refIndex);
      if (action === "remove-formula-ref") {
        refs.splice(refIndex, 1);
      } else {
        const nextIndex = action === "move-formula-ref-up" ? refIndex - 1 : refIndex + 1;
        if (nextIndex >= 0 && nextIndex < refs.length) {
          [refs[refIndex], refs[nextIndex]] = [refs[nextIndex], refs[refIndex]];
        }
      }
    }
    renderActiveSheetPage();
    return;
  }
  if (action === "clear-runtime-grouping") {
    sheetWorkspace.sheet.cells.forEach((cell) => {
      if (cell.binding?.type === "row_field") cell.binding = { type: "none", prefix: "" };
    });
    syncDesignerRowFieldsFromSheet();
    sheetWorkspace.rowFilters = [];
    renderActiveSheetPage();
    toast("已改为整表不分组，只生成一行汇总结果");
    return;
  }
  if (action === "add-designer-column") return addDesignerColumn();
  if (action === "remove-designer-column") { sheetWorkspace.columns.splice(Number(element.dataset.index), 1); renderActiveSheetPage(); return; }
  if (action === "add-column-prefilter") return addDesignerColumnFilter(Number(element.dataset.columnIndex), "pre");
  if (action === "add-column-filter") return addDesignerColumnFilter(Number(element.dataset.columnIndex), "target");
  if (action === "select-all-column-filter-values" || action === "clear-column-filter-values") {
    const { rule } = columnFilterRuleFromElement(element);
    if (!rule) return;
    rule.value = action === "select-all-column-filter-values"
      ? [...(sheetWorkspace.valueOptions?.[rule.field] || [])]
      : [];
    renderActiveSheetPage();
    return;
  }
  if (action === "select-column-filter-prefix") {
    const { rule } = columnFilterRuleFromElement(element);
    if (!rule) return;
    rule.value = element.dataset.prefix || "";
    renderActiveSheetPage();
    return;
  }
  if (action === "remove-column-filter") {
    sheetWorkspace.columns[Number(element.dataset.columnIndex)].filters.splice(Number(element.dataset.filterIndex), 1);
    renderActiveSheetPage();
    return;
  }
  if (action === "save-template") return saveDesignerTemplate();
}

document.querySelectorAll(".nav-item").forEach((item) => item.addEventListener("click", () => navigate(item.dataset.page)));
document.querySelectorAll("[data-close-dialog]").forEach((button) => button.addEventListener("click", () => {
  document.getElementById(button.dataset.closeDialog)?.close();
}));
document.getElementById("menuButton").addEventListener("click", () => document.getElementById("sidebar").classList.toggle("open"));
document.getElementById("refreshButton").addEventListener("click", async () => { try { await loadBaseData(); renderPage(); toast("数据已刷新"); } catch (error) { toast(error.message, "error"); } });
document.getElementById("databaseForm").addEventListener("submit", saveDatabase);
document.getElementById("tableForm").addEventListener("submit", saveManagedTable);
document.getElementById("dictionaryStructureForm").addEventListener("submit", async (event) => {
  try { await saveDictionaryStructure(event); } catch (error) { toast(error.message, "error"); }
});
document.getElementById("dictionaryFieldForm").addEventListener("submit", async (event) => {
  try { await saveDictionaryField(event); } catch (error) { toast(error.message, "error"); }
});
document.getElementById("dictionaryTypeForm").addEventListener("submit", async (event) => {
  try { await saveDictionaryType(event); } catch (error) { toast(error.message, "error"); }
});
document.getElementById("dictionaryItemForm").addEventListener("submit", async (event) => {
  try { await saveDictionaryItem(event); } catch (error) { toast(error.message, "error"); }
});
document.getElementById("dictionaryFieldDataType").addEventListener("change", syncDictionaryFieldTypeControls);
document.getElementById("reportBindingForm").addEventListener("submit", async (event) => {
  try { await saveReportBinding(event); } catch (error) { toast(error.message, "error"); }
});
document.getElementById("deleteForm").addEventListener("submit", confirmDelete);
document.getElementById("deleteConfirmation").addEventListener("input", (event) => {
  document.getElementById("deleteConfirmButton").disabled = event.target.value !== state.pendingDelete?.name;
});
document.querySelectorAll("dialog").forEach((dialog) => dialog.addEventListener("click", (event) => {
  if (event.target === dialog) dialog.close();
}));
pageContent.addEventListener("click", async (event) => {
  const pageLink = event.target.closest("[data-page-link]");
  if (pageLink) { navigate(pageLink.dataset.pageLink); return; }
  const action = event.target.closest("[data-action]");
  if (!action) return;
  try { await handleAction(action.dataset.action, action); } catch (error) { toast(error.message, "error"); }
});
pageContent.addEventListener("change", async (event) => {
  if (event.target.matches(".target-table-select")) {
    const index = Number(event.target.dataset.index);
    const layer = state.inspectedBatch?.layers?.[index];
    if (!layer) return;
    layer.target_table = event.target.value || null;
    layer.mappingSuggestion = null;
    renderImports();
    if (!layer.target_table) return;
    try {
      layer.mappingSuggestion = await api(`/api/layers/${layer.id}/target-mapping?table=${encodeURIComponent(layer.target_table)}`);
    } catch (error) {
      toast(error.message, "error");
    }
    renderImports();
  }
  if (event.target.matches(".target-table-name")) {
    const layer = state.inspectedBatch?.layers?.[Number(event.target.dataset.index)];
    if (layer) layer.target_table = event.target.value.trim();
  }
  if (event.target.matches(".mapping-field")) {
    const layer = state.inspectedBatch?.layers?.[Number(event.target.dataset.layerIndex)];
    const row = layer?.mappingSuggestion?.rows?.find((item) => item.target_name === event.target.dataset.target);
    if (row) {
      row.source_name = event.target.value || null;
      row.compatible = null;
      const suggestion = layer.mappingSuggestion;
      suggestion.matched = suggestion.rows.filter((item) => item.source_name).length;
      suggestion.missing = suggestion.rows.length - suggestion.matched;
      suggestion.required_missing = suggestion.rows.filter((item) => item.required && !item.source_name).length;
      suggestion.incompatible = suggestion.rows.filter((item) => item.compatible === false).length;
      suggestion.compatible = suggestion.required_missing === 0 && suggestion.incompatible === 0;
      renderImports();
    }
  }
});

function resetScopedState() {
  state.inspectedBatch = null;
  state.importTargetTable = "";
  state.browser = { batchId: null, batch: null, layerId: null, fields: [], selected: [], filters: [], page: 1, data: null };
  state.report.batchIds = new Set();
  state.report.tableName = null;
  state.report.source = null;
  state.report.scopeMode = "table";
  state.report.preview = null;
  state.report.fields = [];
  state.report.filters = [];
  state.report.statisticUnit = "";
  state.report.binding = null;
  state.report.bindingId = null;
  state.report.bindingDraftName = "";
  state.report.browser = null;
}

window.setInterval(async () => {
  if (state.polling || !state.workspaceId || !state.batches.some((item) => ["queued", "importing"].includes(item.status))) return;
  state.polling = true;
  try {
    await Promise.all([loadBatches(), loadTables()]);
    if (["dashboard", "imports"].includes(state.page)) renderPage();
  } catch (_) {
    serviceStatus.textContent = "连接异常";
  } finally {
    state.polling = false;
  }
}, 3000);

(async function init() {
  try {
    await loadBaseData();
    navigate(state.page);
  } catch (error) {
    serviceStatus.textContent = "连接失败";
    globalStatus.textContent = "加载失败";
    toast(error.message, "error");
    pageContent.innerHTML = `<div class="empty-state"><div><strong>服务连接失败</strong>${escapeHtml(error.message)}</div></div>`;
  }
})();
