const API_BASE = '/api';
const DEFAULT_PDF_BATCH_SIZE = 1;
const MAX_PDF_BATCH_SIZE = 400;
const UNLIMITED_OCR_MODEL_ID = 'unlimited-ocr';
const OVIS_OCR_MODEL_ID = 'ovisocr2';
const HPD_PARSING_MODEL_ID = 'hpd-parsing';
const UNLIMITED_OCR_RECOMMENDED_PDF_BATCH_SIZE = 5;
const UNLIMITED_OCR_MAX_PDF_BATCH_SIZE = 50;
// PaddleX serves one request at a time, so PaddleOCR-VL only keeps the GPU busy
// when several pages share a request (18 pages: ~33 s at 1/batch, ~5 s at 16+).
// Bigger requests also avoid an idle tail per batch: on an RTX 5070 Ti a 48-page
// scan takes 32.4 s at 16/batch, 28.6 s at 24 and 26.7 s at 48.
const PADDLEOCR_VL_RECOMMENDED_PDF_BATCH_SIZE = 48;
// Earlier automatic defaults still stored in browsers; they are not user choices.
const PADDLEOCR_VL_AUTOMATIC_PDF_BATCH_SIZES = new Set([16, PADDLEOCR_VL_RECOMMENDED_PDF_BATCH_SIZE]);
const UNLIMITED_OCR_BATCH_PROFILE_STORAGE_KEY = 'pandocr.unlimitedOcrContinuousBatches';
const UNLIMITED_OCR_COORDINATE_SIZE = 1000;
const HPD_PARSING_COORDINATE_SIZE = 1000;
const UNLIMITED_OCR_BACKENDS = ['transformers', 'sglang'];
const STREAM_RENDER_MIN_INTERVAL_MS = 140;
const STREAM_STATUS_MARKDOWN_RE = /^\s*\*\*Unlimited-OCR-2 status\*\*/i;
const PDF_BATCH_SIZE_STORAGE_KEY = 'pandocr.pdfBatchSize';
const PDF_BATCH_EXPLICIT_STORAGE_KEY = 'pandocr.pdfBatchSizeExplicit';
const MODEL_STORAGE_KEY = 'pandocr.selectedModelId';
const API_TOKEN_STORAGE_KEY = 'pandocr.apiToken';
const LANGUAGE_STORAGE_KEY = 'pandocr.language';
const DEFAULT_MODEL_ID = 'paddleocr-vl-1.8';
const DEFAULT_APP_VERSION = '0.2.0';
const DEFAULT_PDF_ZOOM = 1;
const PDF_DEFAULT_PAGE_WIDTH = 595;
const PDF_FIT_WIDTH_GUTTER = 12;
const MAX_DEFAULT_PDF_ZOOM = 1.3;
const DEFAULT_MAX_UPLOAD_BYTES = 512 * 1024 * 1024;
const I18N_CONFIG = window.PANDOCR_I18N || {
    defaultLanguage: 'zh-CN',
    supportedLanguages: ['zh-CN'],
    titles: {
        'zh-CN': 'PaddleOCR Local - 本地 OCR 解析工作台'
    },
    dictionaries: {}
};

let availableModels = [{
    id: DEFAULT_MODEL_ID,
    name: 'PaddleOCR-VL-1.8-0.9B',
    label: 'PaddleOCR-VL 1.8',
    endpoint: '/api/paddleocr-vl-1.8'
}];
let selectedModelId = localStorage.getItem(MODEL_STORAGE_KEY) || DEFAULT_MODEL_ID;
let tasks = [];
let activeTaskId = null;
let activeFilter = 'all';
let activeResultView = 'markdown';
let isProcessing = false;
let processingTaskId = null;
let processingDone = null;
let currentPdf = null;
const pdfSourceTextIndexes = new WeakMap();
let currentPage = 1;
let currentZoom = DEFAULT_PDF_ZOOM;
let pdfDefaultPageWidth = PDF_DEFAULT_PAGE_WIDTH;
let sourceRenderToken = 0;
let renderedResultTaskId = null;
let renderedMarkdownKey = '';
let renderedOfficialLayoutContext = '';
let renderedPPOCRVisualContext = '';
let renderedJsonKey = '';
let cachedJsonLines = [];
let cachedJsonMaxLineLength = 0;
let cachedMarkdownTableSource = null;
let cachedMarkdownTables = [];
let jsonRenderToken = 0;
let ppocrScrollSyncFrame = 0;
const ppocrSourceHotspots = new WeakMap();
let sourceScrollSyncFrame = 0;
let layoutResultScrollSyncFrame = 0;
let layoutSourceScrollSyncFrame = 0;
let splitScrollSyncLocked = false;
let modelRuntime = null;
let modelRuntimePollTimer = null;
let modelRuntimeLoadInFlight = false;
let modelSwitchInFlight = false;
let unlimitedOcrBackendSwitchInFlight = false;
let selectedUnlimitedOcrBackend = 'transformers';
let activeOcrAbortController = null;
let maxUploadBytes = DEFAULT_MAX_UPLOAD_BYTES;
let appMetadata = { version: DEFAULT_APP_VERSION, commit: '' };
let currentLanguage = normalizeLanguage(localStorage.getItem(LANGUAGE_STORAGE_KEY) || I18N_CONFIG.defaultLanguage);
const sourcePdfCache = new Map();
const sourceBytesCache = new Map();
const linkedLayoutBlockByElement = new WeakMap();
let linkedLayoutEntries = [];
const i18nTextSources = new WeakMap();
const i18nAttributeSources = new WeakMap();
const I18N_ATTRIBUTES = ['title', 'placeholder', 'aria-label'];
const JSON_LINE_HEIGHT = 21;
const JSON_PADDING_TOP = 34;
const JSON_PADDING_RIGHT = 40;
const JSON_PADDING_BOTTOM = 34;
const JSON_PADDING_LEFT = 40;
const JSON_OVERSCAN_LINES = 10;

const els = {
    sidebar: document.getElementById('sidebar'),
    sidebarToggle: document.getElementById('sidebar-toggle'),
    fileInput: document.getElementById('file-input'),
    browseBtn: document.getElementById('browse-btn'),
    newTaskBtn: document.getElementById('new-task-btn'),
    dropZone: document.getElementById('drop-zone'),
    taskList: document.getElementById('task-list'),
    taskSearch: document.getElementById('task-search'),
    clearHistoryBtn: document.getElementById('clear-history-btn'),
    languageToggle: document.getElementById('language-toggle'),
    statusDot: document.getElementById('model-status-dot'),
    statusText: document.getElementById('model-status-text'),
    gpuPreflightPanel: document.getElementById('gpu-preflight-panel'),
    modelSelect: document.getElementById('model-select'),
    unlimitedBackendWrap: document.getElementById('unlimited-backend-wrap'),
    unlimitedBackendSelect: document.getElementById('unlimited-backend-select'),
    activeModelName: document.getElementById('active-model-name'),
    resultPane: document.querySelector('.result-pane'),
    sourceTitle: document.getElementById('source-title'),
    sourceMeta: document.getElementById('source-meta'),
    sourceViewer: document.getElementById('source-viewer'),
    pdfControls: document.getElementById('pdf-controls'),
    pageIndicator: document.getElementById('page-indicator'),
    prevPageBtn: document.getElementById('prev-page-btn'),
    nextPageBtn: document.getElementById('next-page-btn'),
    zoomInBtn: document.getElementById('zoom-in-btn'),
    zoomOutBtn: document.getElementById('zoom-out-btn'),
    resetZoomBtn: document.getElementById('reset-zoom-btn'),
    resultTitle: document.getElementById('result-title'),
    startBtn: document.getElementById('start-btn'),
    retryBtn: document.getElementById('retry-btn'),
    editBtn: document.getElementById('edit-btn'),
    copyBtn: document.getElementById('copy-btn'),
    downloadBtn: document.getElementById('download-btn'),
    exportMenu: document.getElementById('export-menu'),
    docxExportBtn: document.getElementById('docx-export-btn'),
    xlsxExportBtn: document.getElementById('xlsx-export-btn'),
    searchPdfExportBtn: document.getElementById('search-pdf-export-btn'),
    htmlExportBtn: document.getElementById('html-export-btn'),
    csvExportBtn: document.getElementById('csv-export-btn'),
    markdownView: document.getElementById('markdown-view'),
    jsonView: document.getElementById('json-view'),
    chartRecognitionSwitch: document.getElementById('chart-recognition-switch'),
    docUnwarpingSwitch: document.getElementById('doc-unwarping-switch'),
    layoutDeformSwitch: document.getElementById('layout-deform-switch'),
    restructurePagesSwitch: document.getElementById('restructure-pages-switch'),
    docOrientationSwitch: document.getElementById('doc-orientation-switch'),
    sealRecognitionSwitch: document.getElementById('seal-recognition-switch'),
    formulaNumberSwitch: document.getElementById('formula-number-switch'),
    ignoreHeaderSwitch: document.getElementById('ignore-header-switch'),
    ignoreFooterSwitch: document.getElementById('ignore-footer-switch'),
    ignoreNumberSwitch: document.getElementById('ignore-number-switch'),
    ignoreFootnoteSwitch: document.getElementById('ignore-footnote-switch'),
    ignoreAsideSwitch: document.getElementById('ignore-aside-switch'),
    pdfBatchSizeInput: document.getElementById('pdf-batch-size-input'),
    taskTemplate: document.getElementById('task-item-template')
};

async function initializeApp() {
    pdfjsLib.GlobalWorkerOptions.workerSrc = '/static/vendor/pdfjs/pdf.worker.min.mjs';
    initLanguage();
    initPdfBatchSizeSetting();
    setupEventListeners();
    renderModelSelect();
    await checkBackendConnection();
    await loadTasks();
    renderTaskList();
    if (tasks.length > 0) {
        await selectTask(tasks[0].id);
    }
    applyLanguage(document.body);
}

if (globalThis.pdfjsLib) {
    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', initializeApp, { once: true });
    } else {
        initializeApp();
    }
}

function setupEventListeners() {
    [els.browseBtn, els.newTaskBtn].forEach((button) => {
        button?.addEventListener('click', () => els.fileInput.click());
    });

    els.fileInput.addEventListener('change', async (event) => {
        await handleFiles(event.target.files);
        els.fileInput.value = '';
    });

    ['dragenter', 'dragover'].forEach((name) => {
        document.addEventListener(name, (event) => {
            event.preventDefault();
            els.dropZone?.classList.add('drag-over');
        });
    });

    ['dragleave', 'drop'].forEach((name) => {
        document.addEventListener(name, (event) => {
            event.preventDefault();
            els.dropZone?.classList.remove('drag-over');
        });
    });

    document.addEventListener('drop', async (event) => {
        await handleFiles(event.dataTransfer.files);
    });

    els.sidebarToggle.addEventListener('click', () => {
        const collapsed = document.body.classList.toggle('sidebar-collapsed');
        els.sidebarToggle.setAttribute('aria-expanded', String(!collapsed));
    });

    els.taskSearch.addEventListener('input', renderTaskList);
    els.clearHistoryBtn.addEventListener('click', clearHistory);
    els.startBtn.addEventListener('click', () => {
        if (activeOcrAbortController) {
            activeOcrAbortController.abort();
            return;
        }
        processActiveTask();
    });
    els.retryBtn?.addEventListener('click', retryFailedBatches);
    els.editBtn?.addEventListener('click', startMarkdownEdit);
    els.copyBtn.addEventListener('click', copyActiveResult);
    els.downloadBtn.addEventListener('click', downloadActiveTask);
    els.docxExportBtn?.addEventListener('click', () => downloadTaskServerExport('docx', 'docx', els.docxExportBtn));
    els.xlsxExportBtn?.addEventListener('click', () => downloadTaskServerExport('xlsx', 'xlsx', els.xlsxExportBtn));
    els.searchPdfExportBtn?.addEventListener('click', () => downloadTaskServerExport('searchable-pdf', 'searchable.pdf', els.searchPdfExportBtn));
    els.htmlExportBtn?.addEventListener('click', downloadActiveTaskAsHtml);
    els.csvExportBtn?.addEventListener('click', downloadActiveTaskTablesAsCsv);
    els.prevPageBtn.addEventListener('click', () => changePdfPage(-1));
    els.nextPageBtn.addEventListener('click', () => changePdfPage(1));
    els.zoomInBtn.addEventListener('click', () => changeZoom(0.15));
    els.zoomOutBtn.addEventListener('click', () => changeZoom(-0.15));
    els.resetZoomBtn?.addEventListener('click', resetZoom);
    els.sourceViewer.addEventListener('scroll', handleSourceViewerScroll);
    els.markdownView.addEventListener('scroll', handlePPOCRMarkdownScroll);
    if (window.ResizeObserver) {
        new ResizeObserver(resizePPOCRImage).observe(els.sourceViewer);
    }
    els.jsonView.addEventListener('scroll', renderVisibleJsonLines);
    els.modelSelect?.addEventListener('change', handleModelSelectionChange);
    els.unlimitedBackendSelect?.addEventListener('change', handleUnlimitedOcrBackendChange);
    els.languageToggle?.addEventListener('click', toggleLanguage);
    [els.ignoreHeaderSwitch, els.ignoreFooterSwitch, els.ignoreNumberSwitch,
        els.ignoreFootnoteSwitch, els.ignoreAsideSwitch].forEach((control) => {
        control?.addEventListener('change', () => {
            const task = getActiveTask();
            if (!task) return;
            resetResultRenderCache(task.id);
            renderResultPane(task, { preserveScroll: true });
        });
    });
    els.pdfBatchSizeInput?.addEventListener('input', handlePdfBatchSizeInput);
    ['change', 'blur'].forEach((eventName) => {
        els.pdfBatchSizeInput?.addEventListener(eventName, syncPdfBatchSizeSetting);
    });

    document.querySelectorAll('.task-tab').forEach((button) => {
        button.addEventListener('click', () => {
            document.querySelectorAll('.task-tab').forEach(tab => {
                tab.classList.toggle('active', tab === button);
                tab.setAttribute('aria-pressed', String(tab === button));
            });
            activeFilter = button.dataset.filter;
            renderTaskList();
        });
    });

    document.querySelectorAll('.view-tab').forEach((button) => {
        button.addEventListener('click', () => {
            setActiveResultView(button.dataset.view);
        });
    });
}

function initLanguage() {
    currentLanguage = normalizeLanguage(currentLanguage);
    localStorage.setItem(LANGUAGE_STORAGE_KEY, currentLanguage);
    applyLanguage(document.body);
}

function normalizeLanguage(language) {
    const supported = Array.isArray(I18N_CONFIG.supportedLanguages)
        ? I18N_CONFIG.supportedLanguages
        : ['zh-CN'];
    if (supported.includes(language)) return language;
    return I18N_CONFIG.defaultLanguage || supported[0] || 'zh-CN';
}

function toggleLanguage() {
    setLanguage(currentLanguage === 'en' ? 'zh-CN' : 'en');
}

function setLanguage(language) {
    const nextLanguage = normalizeLanguage(language);
    if (nextLanguage === currentLanguage) {
        applyLanguage(document.body);
        return;
    }
    currentLanguage = nextLanguage;
    localStorage.setItem(LANGUAGE_STORAGE_KEY, currentLanguage);
    refreshLanguageSensitiveUi();
}

function refreshLanguageSensitiveUi() {
    const task = getActiveTask();
    renderTaskList();
    updateActiveModelDisplay(task);
    updateResultViewLabels(task);

    if (task) {
        els.sourceMeta.textContent = taskSourceMeta(task);
        els.resultTitle.textContent = resultPaneTitle(task);
        renderResultPane(task);
    } else if (!isProcessing) {
        els.sourceTitle.textContent = t('等待上传文件');
        els.sourceMeta.textContent = t('PDF、图片、Office 文档');
        if (els.sourceViewer.querySelector('#drop-zone')) {
            els.sourceViewer.innerHTML = emptyDropZoneHtml();
            els.dropZone = document.getElementById('drop-zone');
            els.browseBtn = document.getElementById('browse-btn');
            els.browseBtn?.addEventListener('click', () => els.fileInput.click());
        }
        renderResultPane(null);
    }

    updateActionState(task);
    applyLanguage(document.body);
}

function applyLanguage(root = document.body) {
    if (!root) return;
    document.documentElement.lang = currentLanguage;
    document.title = I18N_CONFIG.titles?.[currentLanguage] || I18N_CONFIG.titles?.[I18N_CONFIG.defaultLanguage] || document.title;
    updateLanguageToggle();
    translateElementTree(root);
}

function updateLanguageToggle() {
    if (!els.languageToggle) return;
    els.languageToggle.dataset.lang = currentLanguage === 'en' ? 'en' : 'zh-CN';
    const labelSource = currentLanguage === 'en' ? '切换到中文' : '切换到英文';
    const accessibleName = '中 EN · ' + labelSource;
    els.languageToggle.setAttribute('title', t(labelSource));
    els.languageToggle.setAttribute('aria-label', t(accessibleName));
    const sources = getI18nAttributeSources(els.languageToggle);
    sources.set('title', labelSource);
    sources.set('aria-label', accessibleName);
}

function translateElementTree(root) {
    const startingElement = root.nodeType === Node.ELEMENT_NODE ? root : root.parentElement;
    if (startingElement) translateElementAttributes(startingElement);

    const walker = document.createTreeWalker(
        root,
        NodeFilter.SHOW_ELEMENT | NodeFilter.SHOW_TEXT,
        {
            acceptNode(node) {
                if (node.nodeType === Node.ELEMENT_NODE) {
                    return shouldSkipI18nElement(node)
                        ? NodeFilter.FILTER_REJECT
                        : NodeFilter.FILTER_ACCEPT;
                }
                const parent = node.parentElement;
                if (!parent || shouldSkipI18nElement(parent)) return NodeFilter.FILTER_REJECT;
                return NodeFilter.FILTER_ACCEPT;
            }
        }
    );

    let node = walker.nextNode();
    while (node) {
        if (node.nodeType === Node.ELEMENT_NODE) {
            translateElementAttributes(node);
        } else {
            translateTextNode(node);
        }
        node = walker.nextNode();
    }
}

function shouldSkipI18nElement(element) {
    if (!element || element.closest('script, style, pre, code, #json-view')) return true;
    const markdownView = element.closest('#markdown-view');
    if (!markdownView) return false;
    if (element.id === 'markdown-view') return false;
    return Boolean(!element.closest('.empty-result') && !element.querySelector?.('.empty-result'));
}

function translateElementAttributes(element) {
    I18N_ATTRIBUTES.forEach((attribute) => {
        if (!element.hasAttribute(attribute)) return;
        const value = element.getAttribute(attribute);
        const sources = getI18nAttributeSources(element);
        if (!sources.has(attribute) && hasCjk(value)) {
            sources.set(attribute, value);
        }
        const source = sources.get(attribute);
        if (source) {
            element.setAttribute(attribute, t(source));
        }
    });
}

function getI18nAttributeSources(element) {
    let sources = i18nAttributeSources.get(element);
    if (!sources) {
        sources = new Map();
        i18nAttributeSources.set(element, sources);
    }
    return sources;
}

function translateTextNode(node) {
    const value = node.nodeValue || '';
    const trimmed = value.trim();
    if (!trimmed) return;
    if (!i18nTextSources.has(node) && hasCjk(trimmed)) {
        i18nTextSources.set(node, trimmed);
    }
    const source = i18nTextSources.get(node);
    if (!source) return;
    const leading = value.match(/^\s*/)?.[0] || '';
    const trailing = value.match(/\s*$/)?.[0] || '';
    node.nodeValue = `${leading}${t(source)}${trailing}`;
}

function hasCjk(value) {
    return /[\u3400-\u9fff]/.test(String(value || ''));
}

function languageLocale() {
    return currentLanguage === 'en' ? 'en-US' : 'zh-CN';
}

function t(source, params = {}) {
    const text = String(source ?? '');
    const translated = currentLanguage === normalizeLanguage(I18N_CONFIG.defaultLanguage)
        ? text
        : (I18N_CONFIG.dictionaries?.[currentLanguage]?.[text] || translateDynamicText(text) || text);
    return interpolateI18n(translated, params);
}

function interpolateI18n(text, params = {}) {
    return String(text).replace(/\{([a-zA-Z0-9_]+)\}/g, (match, key) => (
        Object.prototype.hasOwnProperty.call(params, key) ? String(params[key]) : match
    ));
}

function translateDynamicText(text) {
    if (currentLanguage === normalizeLanguage(I18N_CONFIG.defaultLanguage)) return text;
    const dynamicPatterns = [
        [/^(.+) 状态检查中$/, (name) => `${name} ${t('状态检查中')}`],
        [/^(.+) 就绪$/, (name) => `${name} ${t('就绪')}`],
        [/^(.+) 启动中$/, (name) => `${name} ${t('启动中')}`],
        [/^(.+) 启动失败$/, (name) => `${name} ${t('启动失败')}`],
        [/^(.+) 待启动$/, (name) => `${name} ${t('待启动')}`],
        [/^(.+) 未就绪$/, (name) => `${name} ${t('未就绪')}`],
        [/^(.+) 还没有就绪，请稍后再试。$/, (name) => t('{name} 还没有就绪，请稍后再试。', { name })],
        [/^正在读取 (\d+) 个文件\.\.\.$/, (count) => t('正在读取 {count} 个文件...', { count })],
        [/^(\d+)\/(\d+) 解析中$/, (done, total) => t('{done}/{total} 解析中', { done, total })],
        [/^(\d+)\/(\d+) 可继续$/, (done, total) => t('{done}/{total} 可继续', { done, total })],
        [/^解析失败：(.+)$/, (detail) => t('解析失败：{detail}', { detail })],
        [/^Office 已转 PDF · (.+)$/, (name) => t('Office 已转 PDF · {name}', { name })],
        [/^第 (\d+) 页$/, (start) => t('第 {start} 页', { start })],
        [/^第 (\d+)-(\d+) 页$/, (start, end) => t('第 {start}-{end} 页', { start, end })],
        [/^(.+) 超过上传上限 (.+)，请压缩或拆分后再试。$/, (name, limit) => t('{name} 超过上传上限 {limit}，请压缩或拆分后再试。', { name, limit })],
        [/^不支持的文件格式：(.+)$/, (name) => t('不支持的文件格式：{name}', { name })],
        [/^确定要删除“(.+)”吗？当前操作不可回撤。$/, (name) => t('确定要删除“{name}”吗？当前操作不可回撤。', { name })],
        [/^保存本地任务失败：(.+)$/, (detail) => t('保存本地任务失败：{detail}', { detail })],
        [/^读取本地任务失败：(.+)$/, (detail) => t('读取本地任务失败：{detail}', { detail })],
        [/^清空本地任务失败：(.+)$/, (detail) => t('清空本地任务失败：{detail}', { detail })],
        [/^删除本地任务失败：(.+)$/, (detail) => t('删除本地任务失败：{detail}', { detail })],
        [/^保存源文件失败：(.+)$/, (detail) => t('保存源文件失败：{detail}', { detail })],
        [/^Office 转 PDF 失败：(.+)$/, (detail) => t('Office 转 PDF 失败：{detail}', { detail })],
        [/^读取 PDF 分页失败：(.+)$/, (detail) => t('读取 PDF 分页失败：{detail}', { detail })],
        [/^读取源文件失败：(.+)$/, (detail) => t('读取源文件失败：{detail}', { detail })]
    ];

    for (const [pattern, translate] of dynamicPatterns) {
        const match = text.match(pattern);
        if (match) return translate(...match.slice(1));
    }
    return '';
}

function isLocalApiUrl(url) {
    const text = String(url || '');
    if (text.startsWith(API_BASE) || text.startsWith('/api/')) return true;
    try {
        const parsed = new URL(text, window.location.href);
        return parsed.origin === window.location.origin && parsed.pathname.startsWith('/api/');
    } catch (error) {
        return false;
    }
}

function authHeaders(headers = {}, url = '') {
    const merged = new Headers(headers);
    if (isLocalApiUrl(url)) {
        const token = window.sessionStorage?.getItem(API_TOKEN_STORAGE_KEY);
        if (token) merged.set('Authorization', `Bearer ${token}`);
    }
    return merged;
}

async function apiFetch(url, options = {}) {
    const requestOptions = {
        ...options,
        headers: authHeaders(options.headers, url)
    };
    let response = await fetch(url, requestOptions);
    if (response.status !== 401 || !isLocalApiUrl(url)) return response;
    let detail = '';
    try {
        detail = String((await response.clone().json())?.detail || '');
    } catch (error) {
        // Non-JSON 401 responses are handled by the normal error path.
    }
    if (detail && detail !== 'Missing or invalid API token') return response;

    const token = window.prompt(t('请输入 PaddleOCR Local API Token'));
    if (!token) return response;
    window.sessionStorage?.setItem(API_TOKEN_STORAGE_KEY, token.trim());
    response = await fetch(url, {
        ...options,
        headers: authHeaders(options.headers, url)
    });
    return response;
}

async function responseErrorText(response) {
    const text = await response.text();
    try {
        const data = JSON.parse(text);
        return data.detail || text;
    } catch (error) {
        return text;
    }
}

async function checkBackendConnection() {
    try {
        const response = await apiFetch(`${API_BASE}/models`);
        if (!response.ok) throw new Error('API Error');
        const data = await response.json();
        availableModels = normalizeModelList(data);
        appMetadata = {
            version: String(data.version || appMetadata.version || DEFAULT_APP_VERSION),
            commit: String(data.commit || '')
        };
        document.documentElement.dataset.version = appMetadata.version;
        if (appMetadata.commit) {
            document.documentElement.dataset.commit = appMetadata.commit;
        } else {
            delete document.documentElement.dataset.commit;
        }
        if (Number.isFinite(Number(data.maxUploadBytes)) && Number(data.maxUploadBytes) > 0) {
            maxUploadBytes = Number(data.maxUploadBytes);
        }
        if (!availableModels.some((model) => model.id === selectedModelId)) {
            selectedModelId = selectedModelId === 'paddleocr-vl-1.6' && availableModels.some(model => model.id === DEFAULT_MODEL_ID)
                ? DEFAULT_MODEL_ID : data.default || availableModels[0]?.id || DEFAULT_MODEL_ID;
        }
        localStorage.setItem(MODEL_STORAGE_KEY, selectedModelId);
        renderModelSelect();
        await loadModelRuntime({ silent: true });
        applyModelBatchSizeRecommendation();
        startModelRuntimePolling();
        updateActiveModelDisplay(getActiveTask());
    } catch (error) {
        els.statusDot.className = 'dot error';
        els.statusText.textContent = t('模型未连接');
        setTimeout(checkBackendConnection, 5000);
    }
}

function startModelRuntimePolling() {
    if (modelRuntimePollTimer) return;
    modelRuntimePollTimer = window.setInterval(() => {
        loadModelRuntime({ silent: true }).catch((error) => {
            console.warn('Model runtime polling failed', error);
        });
    }, 2500);
}

async function loadModelRuntime({ silent = false } = {}) {
    if (modelRuntimeLoadInFlight) return modelRuntime;
    modelRuntimeLoadInFlight = true;
    try {
        const response = await apiFetch(`${API_BASE}/model-runtime`, { cache: 'no-store' });
        if (!response.ok) throw new Error(await response.text());
        modelRuntime = await response.json();
        syncSelectedModelWithRuntime();
        syncUnlimitedOcrBackendWithRuntime();
        updateActiveModelDisplay(getActiveTask());
        updateActionState(getActiveTask());
        return modelRuntime;
    } catch (error) {
        if (!silent) console.warn('Model runtime status failed', error);
        updateActiveModelDisplay(getActiveTask());
        return modelRuntime;
    } finally {
        modelRuntimeLoadInFlight = false;
    }
}

function normalizeModelList(data) {
    const models = Array.isArray(data?.data) ? data.data : [];
    if (!models.length) return availableModels;

    return models.map((model) => {
        if (typeof model === 'string') {
            return {
                id: model,
                name: model,
                label: model,
                endpoint: '/api/paddleocr-vl-1.8'
            };
        }
        return {
            id: model.id || model.name || DEFAULT_MODEL_ID,
            name: model.name || model.id || DEFAULT_MODEL_ID,
            label: model.label || model.name || model.id || DEFAULT_MODEL_ID,
            endpoint: model.endpoint || '/api/paddleocr-vl-1.8',
            kind: model.kind || 'document_parsing',
            managed: model.managed !== false,
            capabilities: model.capabilities || null
        };
    });
}

function renderModelSelect() {
    if (!els.modelSelect) return;
    els.modelSelect.innerHTML = '';
    availableModels.forEach((model) => {
        const option = document.createElement('option');
        option.value = model.id;
        option.textContent = modelDisplayName(model);
        option.selected = model.id === selectedModelId;
        els.modelSelect.appendChild(option);
    });
    renderUnlimitedOcrBackendSelect();
}

function normalizeUnlimitedOcrBackend(value) {
    const backend = String(value || '').trim().toLowerCase();
    return UNLIMITED_OCR_BACKENDS.includes(backend) ? backend : 'transformers';
}

function unlimitedOcrBackendLabel(backend) {
    return normalizeUnlimitedOcrBackend(backend) === 'sglang' ? 'SGLang' : 'Transformers';
}

function getRuntimeUnlimitedOcrBackend() {
    const status = modelRuntime?.models?.[UNLIMITED_OCR_MODEL_ID];
    return normalizeUnlimitedOcrBackend(
        modelRuntime?.unlimitedOcrBackend
        || status?.unlimitedOcrBackend
        || selectedUnlimitedOcrBackend
    );
}

function syncUnlimitedOcrBackendWithRuntime() {
    const backend = getRuntimeUnlimitedOcrBackend();
    if (selectedUnlimitedOcrBackend !== backend) {
        selectedUnlimitedOcrBackend = backend;
    }
    renderUnlimitedOcrBackendSelect();
}

function renderUnlimitedOcrBackendSelect() {
    if (!els.unlimitedBackendWrap || !els.unlimitedBackendSelect) return;
    const hasUnlimited = availableModels.some((model) => model.id === UNLIMITED_OCR_MODEL_ID && model.managed !== false);
    const shouldShow = hasUnlimited && selectedModelId === UNLIMITED_OCR_MODEL_ID;
    els.unlimitedBackendWrap.classList.toggle('hidden', !shouldShow);

    const status = modelRuntime?.models?.[UNLIMITED_OCR_MODEL_ID];
    const supported = Array.isArray(status?.unlimitedOcrSupportedBackends)
        ? status.unlimitedOcrSupportedBackends
        : (Array.isArray(modelRuntime?.unlimitedOcrSupportedBackends) ? modelRuntime.unlimitedOcrSupportedBackends : UNLIMITED_OCR_BACKENDS);
    const backends = supported.map(normalizeUnlimitedOcrBackend).filter((backend, index, list) => list.indexOf(backend) === index);
    els.unlimitedBackendSelect.innerHTML = '';
    (backends.length ? backends : UNLIMITED_OCR_BACKENDS).forEach((backend) => {
        const option = document.createElement('option');
        option.value = backend;
        option.textContent = unlimitedOcrBackendLabel(backend);
        option.selected = backend === selectedUnlimitedOcrBackend;
        els.unlimitedBackendSelect.appendChild(option);
    });
    els.unlimitedBackendSelect.value = selectedUnlimitedOcrBackend;
}

function syncSelectedModelWithRuntime() {
    if (!modelRuntime || !availableModels.length || modelSwitchInFlight) return false;
    if (modelRuntime.controlAvailable === false) return false;
    if (modelRuntime.exclusivityViolation) return false;
    const knownModelIds = new Set(availableModels.map((model) => model.id));
    const operation = modelRuntime.operation;
    let runtimeModelId = null;

    if (operation?.state === 'switching' && knownModelIds.has(operation.targetModelId)) {
        runtimeModelId = operation.targetModelId;
    } else if (knownModelIds.has(modelRuntime.activeModelId)) {
        const activeStatus = getModelRuntimeStatus(modelRuntime.activeModelId);
        if (activeStatus?.running || activeStatus?.ready) {
            runtimeModelId = modelRuntime.activeModelId;
        }
    }

    if (!runtimeModelId || runtimeModelId === selectedModelId) return false;
    selectedModelId = runtimeModelId;
    localStorage.setItem(MODEL_STORAGE_KEY, selectedModelId);
    renderModelSelect();
    applyModelBatchSizeRecommendation();
    return true;
}

async function handleUnlimitedOcrBackendChange() {
    if (!els.unlimitedBackendSelect) return;
    const nextBackend = normalizeUnlimitedOcrBackend(els.unlimitedBackendSelect.value);
    if (isProcessing || processingTaskId || modelSwitchInFlight || unlimitedOcrBackendSwitchInFlight || isModelRuntimeSwitching()) {
        els.unlimitedBackendSelect.value = selectedUnlimitedOcrBackend;
        alert(t('当前正在解析或切换模型，请完成后再切换。'));
        return;
    }

    const previousBackend = selectedUnlimitedOcrBackend;
    selectedUnlimitedOcrBackend = nextBackend;
    renderUnlimitedOcrBackendSelect();
    updateActiveModelDisplay(getActiveTask());
    updateActionState(getActiveTask());

    const switched = await switchUnlimitedOcrBackend(nextBackend);
    if (!switched) {
        selectedUnlimitedOcrBackend = previousBackend;
        renderUnlimitedOcrBackendSelect();
        updateActiveModelDisplay(getActiveTask());
        updateActionState(getActiveTask());
    }
}

async function handleModelSelectionChange() {
    const nextModelId = els.modelSelect.value || DEFAULT_MODEL_ID;
    if (isProcessing || processingTaskId || modelSwitchInFlight) {
        els.modelSelect.value = selectedModelId;
        alert(t('当前正在解析或切换模型，请完成后再切换。'));
        return;
    }
    const previousModelId = selectedModelId;
    selectedModelId = nextModelId;
    localStorage.setItem(MODEL_STORAGE_KEY, selectedModelId);
    renderModelSelect();
    updateActiveModelDisplay(getActiveTask());
    updateActionState(getActiveTask());

    if (getSelectedModel().managed === false) {
        applyModelBatchSizeRecommendation();
        return;
    }
    if (isModelRuntimeMissing(nextModelId)) {
        const missingModel = availableModels.find((model) => model.id === nextModelId) || getSelectedModel();
        const deployOptions = requestModelDeploymentOptions(missingModel);
        if (deployOptions) {
            const deployed = await deployModelRuntime(nextModelId, { wait: false, ...deployOptions });
            if (deployed) applyModelBatchSizeRecommendation();
        }
        return;
    }

    const switched = await switchModelRuntime(nextModelId, { wait: false });
    if (!switched) {
        selectedModelId = previousModelId;
        localStorage.setItem(MODEL_STORAGE_KEY, selectedModelId);
        renderModelSelect();
        updateActiveModelDisplay(getActiveTask());
        updateActionState(getActiveTask());
    } else {
        applyModelBatchSizeRecommendation();
    }
}

function getSelectedModel() {
    return availableModels.find((model) => model.id === selectedModelId)
        || availableModels[0]
        || {
            id: DEFAULT_MODEL_ID,
            name: 'PaddleOCR-VL-1.8-0.9B',
            label: 'PaddleOCR-VL 1.8',
            endpoint: '/api/paddleocr-vl-1.8'
        };
}

function getTaskModel(task) {
    if (task?.modelId) {
        const known = availableModels.find((model) => model.id === task.modelId);
        if (known) return known;
        return {
            id: task.modelId,
            name: task.modelName || task.modelId,
            label: task.modelName || task.modelId,
            endpoint: task.modelEndpoint || '/api/paddleocr-vl-1.8'
        };
    }
    return getSelectedModel();
}

function getTaskActionModel(task) {
    if (!task) return getSelectedModel();
    if (isTaskActivelyProcessing(task) || shouldResumeTask(task)) {
        return getTaskExecutionModel(task);
    }
    return getSelectedModel();
}

function getTaskExecutionModel(task) {
    const model = getTaskModel(task);
    if (model.id === 'paddleocr-vl-1.6' && !availableModels.some(entry => entry.id === model.id)) {
        return availableModels.find(entry => entry.id === DEFAULT_MODEL_ID && entry.managed !== false) || model;
    }
    return model;
}

function modelDisplayName(model) {
    return model?.label || model?.name || model?.id || DEFAULT_MODEL_ID;
}

function modelShortName(model) {
    return modelDisplayName(model).replace('PaddleOCR-', '').replace('PaddleOCR ', '');
}

function modelApiUrl(model) {
    const endpoint = model?.endpoint || '/api/paddleocr-vl-1.8';
    if (/^https?:\/\//i.test(endpoint)) return endpoint;
    if (endpoint.startsWith('/api/')) return endpoint;
    return `${API_BASE}${endpoint.startsWith('/') ? endpoint : `/${endpoint}`}`;
}

function getModelRuntimeStatus(modelId) {
    return modelRuntime?.models?.[modelId] || null;
}

function isModelRuntimeReady(modelId) {
    if (!modelRuntime) return true;
    if (getModelRuntimeStatus(modelId)?.managed === false) {
        return Boolean(getModelRuntimeStatus(modelId).ready);
    }
    if (!getModelRuntimeStatus(modelId)?.ready || modelRuntime.exclusivityViolation) return false;
    const activeModelId = modelRuntime.activeModelId;
    if (activeModelId && activeModelId !== modelId) return false;
    for (const key of ['runningModelIds', 'readyModelIds']) {
        const modelIds = modelRuntime[key];
        if (Array.isArray(modelIds) && (modelIds.length !== 1 || modelIds[0] !== modelId)) return false;
    }
    return true;
}

function isModelRuntimeMissing(modelId) {
    return getModelRuntimeStatus(modelId)?.state === 'missing';
}

function modelDeploymentHint(model) {
    return t('{name} 还没有部署。请重新运行一键部署脚本并选择这个模型，脚本会下载/构建所需镜像和容器。', {
        name: modelDisplayName(model)
    });
}

function parseUnlimitedOcrBackendInput(value) {
    const backend = String(value || '').trim().toLowerCase();
    if (backend === 'sglang') return 'sglang';
    if (['transformers', 'transformer', 'hf'].includes(backend)) return 'transformers';
    return null;
}

function requestModelDeploymentOptions(model) {
    const confirmed = window.confirm(`${modelDeploymentHint(model)}\n\n${t('现在下载并部署吗？')}`);
    if (!confirmed) return null;
    if (model?.id !== UNLIMITED_OCR_MODEL_ID) return {};

    const input = window.prompt(
        t('请输入 Unlimited-OCR-2 后端：transformers 或 sglang'),
        selectedUnlimitedOcrBackend
    );
    if (input === null) return null;
    const backend = parseUnlimitedOcrBackendInput(input);
    if (!backend) {
        alert(t('不支持的 Unlimited-OCR-2 后端，请输入 transformers 或 sglang。'));
        return null;
    }
    selectedUnlimitedOcrBackend = backend;
    renderUnlimitedOcrBackendSelect();
    updateActiveModelDisplay(getActiveTask());
    updateActionState(getActiveTask());
    return { backend };
}

function isModelRuntimeSwitching(modelId = null) {
    const operation = modelRuntime?.operation;
    if (modelSwitchInFlight) return !modelId || selectedModelId === modelId;
    return operation?.state === 'switching' && (!modelId || operation.targetModelId === modelId);
}

function canSwitchModelRuntime(modelId) {
    if (availableModels.find((model) => model.id === modelId)?.managed === false) return false;
    if (!modelRuntime) return true;
    const status = getModelRuntimeStatus(modelId);
    return Boolean(modelRuntime.controlAvailable && status?.state !== 'missing');
}

function modelRuntimeDotClass(modelId) {
    const status = getModelRuntimeStatus(modelId);
    const operation = modelRuntime?.operation;
    if (modelRuntime?.exclusivityViolation) return 'dot error';
    if (
        !modelRuntime
        || isModelRuntimeSwitching(modelId)
        || status?.state === 'starting'
        || status?.state === 'warming'
        || status?.state === 'partial'
    ) {
        return 'dot connecting';
    }
    if (status?.ready) return 'dot connected';
    if (operation?.state === 'error' && operation.targetModelId === modelId) return 'dot error';
    if (status?.state === 'missing') return 'dot error';
    return 'dot connecting';
}

function modelRuntimeStatusText(model) {
    const modelName = model?.id === UNLIMITED_OCR_MODEL_ID
        ? `${modelDisplayName(model)} ${unlimitedOcrBackendLabel(selectedUnlimitedOcrBackend)}`
        : modelDisplayName(model);
    const status = getModelRuntimeStatus(model.id);
    const operation = modelRuntime?.operation;
    if (!modelRuntime) return t('{modelName} 状态检查中', { modelName });
    if (status?.state === 'configured') return t('{modelName} API 已配置', { modelName });
    if (modelRuntime.exclusivityViolation) return t('模型互斥异常：检测到多个模型同时运行');
    if (isModelRuntimeReady(model.id)) return t('{modelName} 就绪', { modelName });
    if (
        isModelRuntimeSwitching(model.id)
        || status?.state === 'starting'
        || status?.state === 'warming'
        || status?.state === 'partial'
    ) {
        return t('{modelName} 启动中', { modelName });
    }
    if (operation?.state === 'error' && operation.targetModelId === model.id) {
        return t('{modelName} 启动失败', { modelName });
    }
    if (status?.state === 'missing') return t('{modelName} 未部署', { modelName });
    if (status?.state === 'stopped') return t('{modelName} 待启动', { modelName });
    if (model?.managed === false && status?.state === 'unavailable') {
        return t('{modelName} 暂时无法连接，请稍后重试', { modelName });
    }
    return t('{modelName} 未就绪', { modelName });
}

function modelRuntimeFailureDetail(modelId = selectedModelId) {
    if (modelRuntime?.exclusivityViolation) {
        const running = Array.isArray(modelRuntime.runningModelIds) ? modelRuntime.runningModelIds.join(', ') : '';
        const ready = Array.isArray(modelRuntime.readyModelIds) ? modelRuntime.readyModelIds.join(', ') : '';
        return t('模型互斥异常：同时运行 {running}；就绪 {ready}。请选择目标模型以执行安全清理。', {
            running: running || t('无'),
            ready: ready || t('无')
        });
    }
    const operation = modelRuntime?.operation;
    if (operation?.state !== 'error' || operation.targetModelId !== modelId) return '';
    const diagnostics = operation.diagnostics || {};
    const commands = Array.isArray(diagnostics.logCommands) ? diagnostics.logCommands : [];
    const logs = Array.isArray(diagnostics.logs) ? diagnostics.logs : [];
    const tail = logs.map((entry) => `${entry.container}:\n${entry.tail || ''}`).join('\n\n');
    return [operation.message, commands.length ? `${t('查看启动日志')}：${commands.join('；')}` : '', tail]
        .filter(Boolean)
        .join('\n')
        .slice(-5000);
}

function renderGpuPreflightPanel() {
    const panel = els.gpuPreflightPanel;
    if (!panel) return;
    panel.classList.remove('hidden', 'warning', 'error');

    const failure = modelRuntimeFailureDetail();
    if (failure) {
        panel.classList.add('error');
        panel.textContent = `${t('模型启动失败')}：${failure}`;
        return;
    }

    const preflight = modelRuntime?.gpuPreflight;
    if (!preflight) {
        panel.classList.add('hidden');
        panel.textContent = '';
        return;
    }
    if (preflight.status !== 'ready') {
        panel.classList.add('warning');
        panel.textContent = `${t('GPU 显存预检不可用')}：${preflight.reason || t('未检测到 NVIDIA GPU')}`;
        return;
    }

    const gpu = preflight.gpus?.[0] || {};
    const compatibility = preflight.models?.[selectedModelId] || {};
    const hardwareNames = (preflight.hardwareCompatibleModelIds || [])
        .map((id) => availableModels.find((model) => model.id === id))
        .filter(Boolean)
        .map(modelDisplayName);
    const runnableNames = (preflight.runnableModelIds || [])
        .map((id) => availableModels.find((model) => model.id === id))
        .filter(Boolean)
        .map(modelDisplayName);
    const memory = `${gpu.name || 'GPU'} · ${gpu.totalMiB || 0} MiB ${t('显存')} · ${gpu.freeMiB || 0} MiB ${t('当前空闲')}`;
    const hardware = `${t('硬件兼容模型')}：${hardwareNames.join('、') || t('无')}`;
    const runnable = `${t('可运行模型')}：${runnableNames.join('、') || t('无')}`;
    const recommendedModel = availableModels.find((model) => model.id === preflight.recommendedModelId);
    const recommendation = recommendedModel
        ? `${t('推荐模型')}：${modelDisplayName(recommendedModel)}`
        : '';
    const unsupported = compatibility.supported === false
        ? t('当前模型至少需要 {memory} MiB 显存，不能在此显卡启动', { memory: compatibility.minimumMiB || 0 })
        : '';
    const selectedModelReady = isModelRuntimeReady(selectedModelId);
    const insufficientFree = compatibility.supported !== false
        && compatibility.availableNow === false
        && !selectedModelReady
        ? t('当前空闲显存不足：启动此模型至少需要 {memory} MiB', { memory: compatibility.minimumFreeMiB || compatibility.minimumMiB || 0 })
        : '';
    const lowMemory = compatibility.supported !== false
        && (compatibility.availableNow !== false || selectedModelReady)
        && Array.isArray(compatibility.lowMemoryEnv)
        && compatibility.lowMemoryEnv.length
        ? `${t('低显存参数')}：${compatibility.lowMemoryEnv.join('；')}`
        : '';
    if (!compatibility.supported || insufficientFree || compatibility.level === 'low-memory') panel.classList.add('warning');
    panel.textContent = [memory, hardware, runnable, recommendation, unsupported, insufficientFree, lowMemory].filter(Boolean).join('  |  ');
    if (recommendedModel && recommendedModel.id !== selectedModelId) {
        const button = document.createElement('button');
        button.type = 'button';
        button.className = 'gpu-recommendation-button';
        button.textContent = t('使用推荐模型');
        button.addEventListener('click', async () => {
            if (!els.modelSelect) return;
            els.modelSelect.value = recommendedModel.id;
            await handleModelSelectionChange();
        });
        panel.appendChild(button);
    }
}

function sleep(ms) {
    return new Promise((resolve) => window.setTimeout(resolve, ms));
}

async function switchModelRuntime(modelId, { wait = false } = {}) {
    const model = availableModels.find((item) => item.id === modelId) || getSelectedModel();
    if (isModelRuntimeReady(modelId)) {
        updateActiveModelDisplay(getActiveTask());
        updateActionState(getActiveTask());
        return true;
    }
    if (!canSwitchModelRuntime(modelId)) {
        if (isModelRuntimeMissing(modelId)) {
            alert(modelDeploymentHint(model));
        }
        updateActiveModelDisplay(getActiveTask());
        updateActionState(getActiveTask());
        return false;
    }

    modelSwitchInFlight = true;
    updateActiveModelDisplay(getActiveTask());
    updateActionState(getActiveTask());
    try {
        const response = await apiFetch(`${API_BASE}/model-runtime/switch`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ modelId })
        });
        if (!response.ok) throw new Error(await responseErrorText(response));
        modelRuntime = await response.json();
        syncSelectedModelWithRuntime();
        updateActiveModelDisplay(getActiveTask());
        updateActionState(getActiveTask());
        if (wait) return await waitForModelRuntimeReady(modelId);
        return true;
    } catch (error) {
        console.error(error);
        els.statusDot.className = 'dot error';
        els.statusText.textContent = t('{modelName} 启动失败', { modelName: modelDisplayName(model) });
        const detail = modelRuntimeFailureDetail(modelId) || error.message || t('模型启动失败');
        els.statusText.title = detail;
        renderGpuPreflightPanel();
        alert(detail);
        return false;
    } finally {
        modelSwitchInFlight = false;
        updateActiveModelDisplay(getActiveTask());
        updateActionState(getActiveTask());
    }
}

async function deployModelRuntime(modelId, { wait = false, backend = null } = {}) {
    const model = availableModels.find((item) => item.id === modelId) || getSelectedModel();
    modelSwitchInFlight = true;
    updateActiveModelDisplay(getActiveTask());
    updateActionState(getActiveTask());
    try {
        const payload = { modelId };
        if (modelId === UNLIMITED_OCR_MODEL_ID) {
            payload.backend = normalizeUnlimitedOcrBackend(backend || selectedUnlimitedOcrBackend);
            selectedUnlimitedOcrBackend = payload.backend;
        }
        const response = await apiFetch(`${API_BASE}/model-runtime/deploy`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload)
        });
        if (!response.ok) throw new Error(await responseErrorText(response));
        modelRuntime = await response.json();
        syncSelectedModelWithRuntime();
        updateActiveModelDisplay(getActiveTask());
        updateActionState(getActiveTask());
        if (wait) return await waitForModelRuntimeReady(modelId, 60 * 60 * 1000);
        return true;
    } catch (error) {
        console.error(error);
        els.statusDot.className = 'dot error';
        els.statusText.textContent = t('{modelName} 下载/部署失败', { modelName: modelDisplayName(model) });
        const detail = modelRuntimeFailureDetail(modelId) || error.message || t('模型启动失败');
        els.statusText.title = detail;
        renderGpuPreflightPanel();
        alert(detail);
        return false;
    } finally {
        modelSwitchInFlight = false;
        updateActiveModelDisplay(getActiveTask());
        updateActionState(getActiveTask());
    }
}

async function switchUnlimitedOcrBackend(backend) {
    const resolvedBackend = normalizeUnlimitedOcrBackend(backend);
    unlimitedOcrBackendSwitchInFlight = true;
    updateActiveModelDisplay(getActiveTask());
    updateActionState(getActiveTask());
    try {
        const response = await apiFetch(`${API_BASE}/unlimited-ocr/backend`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ backend: resolvedBackend })
        });
        if (!response.ok) throw new Error(await responseErrorText(response));
        modelRuntime = await response.json();
        syncUnlimitedOcrBackendWithRuntime();
        updateActiveModelDisplay(getActiveTask());
        updateActionState(getActiveTask());
        return true;
    } catch (error) {
        console.error(error);
        els.statusDot.className = 'dot error';
        els.statusText.textContent = t('Unlimited-OCR-2 后端切换失败');
        return false;
    } finally {
        unlimitedOcrBackendSwitchInFlight = false;
        updateActiveModelDisplay(getActiveTask());
        updateActionState(getActiveTask());
    }
}

async function waitForModelRuntimeReady(modelId, timeoutMs = 20 * 60 * 1000) {
    const deadline = Date.now() + timeoutMs;
    while (Date.now() < deadline) {
        await loadModelRuntime({ silent: true });
        if (isModelRuntimeReady(modelId)) return true;
        const operation = modelRuntime?.operation;
        if (operation?.targetModelId === modelId && operation.state === 'error') {
            throw new Error(operation.message || t('模型启动失败'));
        }
        await sleep(2500);
    }
    throw new Error(t('模型启动超时'));
}

async function ensureModelRuntimeReadyForTask(task, model) {
    if (isModelRuntimeReady(model.id)) return true;
    if (isModelRuntimeMissing(model.id)) {
        const deployOptions = requestModelDeploymentOptions(model);
        if (deployOptions) {
            const deployed = await deployModelRuntime(model.id, { wait: true, ...deployOptions });
            if (deployed && isModelRuntimeReady(model.id)) return true;
        }
        updateActionState(task);
        return false;
    }
    const switched = await switchModelRuntime(model.id, { wait: true });
    if (switched && isModelRuntimeReady(model.id)) return true;
    if (!modelRuntimeFailureDetail(model.id)) {
        alert(t('{name} 还没有就绪，请稍后再试。', { name: modelDisplayName(model) }));
    }
    updateActionState(task);
    return false;
}

function updateActiveModelDisplay(task = null) {
    const selectedModel = getSelectedModel();
    const layoutOptions = selectedModel.capabilities?.layoutOptions !== false;
    const engineHint = document.getElementById('external-engine-hint');
    if (engineHint) {
        engineHint.hidden = selectedModel.managed !== false;
        engineHint.textContent = layoutOptions
            ? t('当前使用外部 OCR API，模型由服务提供方管理。')
            : t('当前使用外部 OCR API；版面解析选项由该服务决定。');
    }
    // The pane describes the result currently on screen, so keep its model
    // attribution tied to the task even when the runtime has since switched
    // to another model. Re-processing actions may still use the selected
    // runtime model through getTaskActionModel().
    const resultModel = task ? getTaskModel(task) : selectedModel;
    renderUnlimitedOcrBackendSelect();
    els.statusDot.className = modelRuntimeDotClass(selectedModel.id);
    els.statusText.textContent = modelRuntimeStatusText(selectedModel);
    els.statusText.title = modelRuntimeFailureDetail(selectedModel.id);
    els.activeModelName.textContent = modelShortName(resultModel);
    renderGpuPreflightPanel();
    const ovisPanel = document.getElementById('ovis-document-hint');
    if (ovisPanel) ovisPanel.hidden = selectedModel.id !== OVIS_OCR_MODEL_ID || selectedModel.managed === false;
    els.sidebar?.classList.toggle('ovis-document-mode', selectedModel.id === OVIS_OCR_MODEL_ID && selectedModel.managed !== false);
}

function applySelectedModelToTask(task, model = getSelectedModel()) {
    task.modelId = model.id;
    task.modelName = modelDisplayName(model);
    task.modelEndpoint = model.endpoint;
    return model;
}

async function saveTask(task, { includeResults = true } = {}) {
    syncTaskCompletedPages(task);
    await saveTaskToServer(task, { includeResults });
}

function completedPagesFromBatches(task) {
    if (!Array.isArray(task?.batches) || task.batches.length === 0) {
        return Number(task?.completedPages || 0);
    }
    return task.batches
        .filter((batch) => batch?.status === 'completed')
        .reduce((total, batch) => total + Math.max(0, Number(batch.pageCount || 0)), 0);
}

function syncTaskCompletedPages(task) {
    if (task && Array.isArray(task.batches) && task.batches.length > 0) {
        task.completedPages = completedPagesFromBatches(task);
    }
    return Number(task?.completedPages || 0);
}

async function saveTaskToServer(task, { includeResults = true } = {}) {
    const response = await apiFetch(`${API_BASE}/tasks/${encodeURIComponent(task.id)}`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(taskForPersistence(task, { includeResults }))
    });
    if (!response.ok) {
        throw new Error(t('保存本地任务失败：{detail}', { detail: await responseErrorText(response) }));
    }
}

async function loadTasks() {
    const localTasks = await loadServerTasks();
    tasks = dedupeTasks(localTasks.map(reconcileTaskStatus));
}

function reconcileTaskStatus(task) {
    if (task?.status !== 'processing') return task;
    const batches = Array.isArray(task.batches) ? task.batches : [];
    // Enhancement can still be pending after all page batches have finished.
    // Always reset interrupted batches before deciding where to resume.
    const pendingEnhancement = task.ovisOptions?.crossPageTables && task.ovisEnhancementStatus
        && task.ovisEnhancementStatus !== 'complete';
    const allBatchesCompleted = batches.length > 0 && batches.every(batch => batch.status === 'completed');
    const completeDetail = allBatchesCompleted && Array.isArray(task.ocrResults)
        && task.ocrResults.length >= batches.length;
    const completeSummary = !isTaskDetailLoaded(task)
        && Number(task.completedPages || 0) >= Number(task.pageCount || Infinity);
    if (!pendingEnhancement && (completeDetail || completeSummary)) {
        return { ...task, status: 'completed', updatedAt: task.updatedAt || Date.now() };
    }
    const reconciled = {
        ...task,
        status: 'pending',
        error: task.error || t('上次解析中断，可继续解析。'),
        updatedAt: task.updatedAt || Date.now()
    };
    if (isTaskDetailLoaded(task)) {
        reconciled.batches = batches.map((batch) => (
            batch.status === 'processing'
                ? { ...batch, status: 'pending' }
                : batch
        ));
    }
    return reconciled;
}

function dedupeTasks(taskItems) {
    const byId = new Map();
    taskItems.forEach((task) => {
        // Identically named files can have the same byte length and different contents.
        const key = task.id || task;
        const existing = byId.get(key);
        if (!existing || (task.updatedAt || 0) > (existing.updatedAt || 0)) {
            byId.set(key, task);
        }
    });
    return Array.from(byId.values()).sort((a, b) => (b.updatedAt || 0) - (a.updatedAt || 0));
}

async function loadServerTasks() {
    try {
        const response = await apiFetch(`${API_BASE}/tasks`);
        if (!response.ok) throw new Error(await response.text());
        const data = await response.json();
        return data.tasks || [];
    } catch (error) {
        console.warn('读取本地任务目录失败', error);
        return [];
    }
}

async function loadTaskFromServer(taskId) {
    const response = await apiFetch(`${API_BASE}/tasks/${encodeURIComponent(taskId)}`);
    if (!response.ok) {
        throw new Error(t('读取本地任务失败：{detail}', { detail: await responseErrorText(response) }));
    }
    return reconcileTaskStatus(await response.json());
}

function isTaskDetailLoaded(task) {
    return Boolean((task?.sourceDataUrl || task?.sourceUrl) && Array.isArray(task?.batches));
}

function replaceTask(task) {
    const index = tasks.findIndex((item) => item.id === task.id);
    if (index === -1) {
        tasks.unshift(task);
        return task;
    }
    tasks[index] = { ...tasks[index], ...task, detailLoaded: true };
    return tasks[index];
}

async function ensureTaskLoaded(taskId) {
    let task = tasks.find((item) => item.id === taskId);
    if (!task) return null;
    if (isTaskDetailLoaded(task)) return task;

    els.sourceTitle.textContent = task.name || t('正在加载任务');
    els.sourceMeta.textContent = t('正在加载本地任务详情...');
    els.resultTitle.textContent = t('正在加载');
    els.markdownView.innerHTML = `<div class="empty-result">${escapeHtml(t('正在加载任务详情...'))}</div>`;
    els.jsonView.textContent = '';
    updateActionState(null);

    task = await loadTaskFromServer(taskId);
    return replaceTask(task);
}

async function deleteAllTasks() {
    const response = await apiFetch(`${API_BASE}/tasks`, { method: 'DELETE' });
    if (!response.ok) {
        throw new Error(t('清空本地任务失败：{detail}', { detail: await responseErrorText(response) }));
    }
}

async function deleteTaskById(taskId) {
    const response = await apiFetch(`${API_BASE}/tasks/${encodeURIComponent(taskId)}`, { method: 'DELETE' });
    if (!response.ok) {
        throw new Error(t('删除本地任务失败：{detail}', { detail: await responseErrorText(response) }));
    }
}

async function handleFiles(files) {
    if (!files || files.length === 0) return [];

    const previousActiveTaskId = activeTaskId;
    const fileList = Array.from(files);
    showIncomingFileState(fileList);
    const results = await settleUploads(fileList, createTaskFromFile);
    const newTasks = results
        .filter((result) => result.status === 'fulfilled')
        .map((result) => result.value);
    const failed = results.filter((result) => result.status === 'rejected');

    if (failed.length > 0) {
        console.warn('Some files could not be added', failed.map((result) => result.reason));
        const message = failed
            .map((result) => result.reason?.message || String(result.reason || t('文件读取失败')))
            .join('\n');
        els.markdownView.innerHTML = `<div class="empty-result">${escapeHtml(message)}</div>`;
    }
    if (newTasks.length === 0) {
        if (previousActiveTaskId && tasks.some((task) => task.id === previousActiveTaskId)) {
            await selectTask(previousActiveTaskId);
        } else {
            resetWorkbench();
        }
        return;
    }

    tasks = [...newTasks, ...tasks];
    renderTaskList();
    await selectTask(newTasks[0].id);
    const saveResults = await settleUploads(newTasks, saveTask);
    const saveFailures = saveResults.filter((result) => result.status === 'rejected');
    if (saveFailures.length > 0) {
        console.warn('Some tasks could not be saved before processing', saveFailures.map((result) => result.reason));
    }

    for (const task of newTasks) {
        // Uploads remain enabled during OCR, including a manually started reparse.
        while (processingDone) await processingDone;
        if (!tasks.includes(task) || task.status !== 'pending') continue;
        await processTask(task, { confirmCompleted: false });
    }
}

async function settleUploads(items, operation) {
    // PDF decoding and Office conversion can each hold several full file copies.
    const results = [];
    for (let offset = 0; offset < items.length; offset += 2) {
        const group = items.slice(offset, offset + 2);
        results.push(...await Promise.allSettled(group.map(item => operation(item))));
    }
    return results;
}

function showIncomingFileState(fileList) {
    const filesToAdd = Array.from(fileList || []);
    const primaryFile = filesToAdd[0];
    const fileCount = filesToAdd.length;

    activeTaskId = null;
    sourceRenderToken += 1;
    currentPdf = null;
    currentPage = 1;
    renderTaskList();
    resetResultRenderCache();
    resetResultScrollPositions();
    activeResultView = 'markdown';
    showResultView('markdown');
    updateActionState(null);

    els.sourceTitle.textContent = primaryFile?.name || t('正在读取新文件');
    els.sourceMeta.textContent = fileCount > 1
        ? t('正在读取 {count} 个文件...', { count: fileCount })
        : t('正在读取文件...');
    els.pdfControls.classList.add('hidden');
    els.sourceViewer.innerHTML = `<div class="empty-result">${escapeHtml(t('正在读取文件，请稍候...'))}</div>`;
    els.sourceViewer.scrollTop = 0;
    els.resultTitle.textContent = t('准备解析');
    els.markdownView.innerHTML = `<div class="empty-result">${escapeHtml(t('正在读取新文件，解析结果会显示在这里。'))}</div>`;
    els.jsonView.textContent = '';
}

function assertUploadWithinLimit(fileOrBlob, filename = '') {
    const size = Number(fileOrBlob?.size || 0);
    if (!maxUploadBytes || !size || size <= maxUploadBytes) return;
    const name = filename || fileOrBlob.name || t('文件');
    throw new Error(t('{name} 超过上传上限 {limit}，请压缩或拆分后再试。', {
        name,
        limit: formatSize(maxUploadBytes)
    }));
}

async function createTaskFromFile(file) {
    assertUploadWithinLimit(file);
    const ext = getExtension(file.name);
    const officeExts = ['ppt', 'pptx', 'doc', 'docx'];
    const imageExts = ['png', 'jpg', 'jpeg', 'bmp', 'webp', 'tiff', 'tif', 'gif'];

    if (officeExts.includes(ext)) {
        const converted = await convertOfficeToPdf(file);
        return createPdfTask(converted.blob, file.name.replace(/\.[^.]+$/, '.pdf'), {
            originalName: file.name,
            sourceKind: 'office'
        });
    }

    if (ext === 'pdf' || file.type === 'application/pdf') {
        return createPdfTask(file, file.name, { sourceKind: 'pdf' });
    }

    if (imageExts.includes(ext)) {
        return createImageTask(file);
    }

    alert(t('不支持的文件格式：{name}', { name: file.name }));
    throw new Error(`Unsupported file type: ${file.name}`);
}

async function createImageTask(file) {
    const id = createId();
    const dataUrl = await readAsDataUrl(file);
    const sourceUrl = await uploadTaskSource(id, file, file.name, file.type || 'application/octet-stream');
    const now = Date.now();
    const task = {
        id,
        name: file.name,
        sourceKind: 'image',
        mimeType: file.type || 'image/*',
        size: file.size,
        createdAt: now,
        updatedAt: now,
        status: 'pending',
        pageCount: 1,
        sourceUrl,
        sourceDataUrl: dataUrl,
        thumbnail: dataUrl,
        batches: [{
            id: createId(),
            label: formatPageLabel(1),
            fileType: 1,
            pageCount: 1,
            payloadDataUrl: dataUrl,
            status: 'pending'
        }],
        markdown: '',
        images: {},
        ocrResults: []
    };
    applySelectedModelToTask(task);
    return task;
}

async function createPdfTask(fileOrBlob, name, extra = {}) {
    const id = createId();
    const arrayBuffer = await fileOrBlob.arrayBuffer();
    const sourceUrl = await uploadTaskSource(id, fileOrBlob, name, 'application/pdf');
    const pdf = await pdfjsLib.getDocument({ data: arrayBuffer.slice(0), isEvalSupported: false }).promise;
    const pageCount = pdf.numPages;
    const thumbnail = await renderPDFPageDataUrl(pdf, 1, 0.35);
    const pdfBatchSize = getPdfBatchSizeForModel(selectedModelId);
    const batches = createPdfBatchDescriptors(pageCount, pdfBatchSize);

    const now = Date.now();
    const task = {
        id,
        name,
        sourceKind: extra.sourceKind || 'pdf',
        originalName: extra.originalName || name,
        mimeType: 'application/pdf',
        size: fileOrBlob.size || arrayBuffer.byteLength,
        createdAt: now,
        updatedAt: now,
        status: 'pending',
        pageCount,
        pdfBatchSize,
        sourceUrl,
        thumbnail,
        batches,
        markdown: '',
        images: {},
        ocrResults: []
    };
    applySelectedModelToTask(task);
    return task;
}

async function uploadTaskSource(taskId, fileOrBlob, filename, mimeType) {
    assertUploadWithinLimit(fileOrBlob, filename);
    const formData = new FormData();
    const source = fileOrBlob instanceof File
        ? fileOrBlob
        : new File([fileOrBlob], filename, { type: mimeType || fileOrBlob.type || 'application/octet-stream' });
    formData.append('file', source, filename);
    const response = await apiFetch(`${API_BASE}/tasks/${encodeURIComponent(taskId)}/source`, {
        method: 'POST',
        body: formData
    });
    if (!response.ok) {
        throw new Error(t('保存源文件失败：{detail}', { detail: await responseErrorText(response) }));
    }
    const data = await response.json();
    return data.url;
}

async function convertOfficeToPdf(file) {
    assertUploadWithinLimit(file);
    const formData = new FormData();
    formData.append('file', file);
    const response = await apiFetch(`${API_BASE}/convert/to-pdf`, {
        method: 'POST',
        body: formData
    });
    if (!response.ok) {
        const detail = await responseErrorText(response);
        throw new Error(t('Office 转 PDF 失败：{detail}', { detail }));
    }
    return { blob: await response.blob() };
}

function taskDisplayName(task) {
    return String(task.name || task.originalName || task.id || '');
}

function renderTaskList() {
    const keyword = els.taskSearch.value.trim().toLowerCase();
    const focused = document.activeElement;
    const priorRow = focused?.closest('.task-item');
    els.taskList.innerHTML = '';
    const visibleTasks = tasks.filter((task) => {
        if (activeFilter === 'done' && task.status !== 'completed') return false;
        return !keyword || taskDisplayName(task).toLowerCase().includes(keyword);
    });

    if (visibleTasks.length === 0) {
        els.taskList.innerHTML = `<div class="task-empty">${escapeHtml(t('暂无任务'))}</div>`;
        if (priorRow) els.taskSearch.focus();
        return;
    }

    let restoreFocus;
    for (const task of visibleTasks) {
        const clone = els.taskTemplate.content.cloneNode(true);
        const item = clone.querySelector('.task-item');
        item.dataset.taskId = task.id;
        item.classList.toggle('active', task.id === activeTaskId);
        item.classList.add(`status-${taskVisualStatus(task)}`);
        item.querySelector('.task-icon').innerHTML = taskIcon(task);
        item.querySelector('.task-name').textContent = taskDisplayName(task);
        item.querySelector('.task-meta').textContent = `${formatDate(task.updatedAt)} · ${formatPageCount(task.pageCount || 1)}`;
        item.querySelector('.task-state').textContent = statusText(task);
        const openButton = item.querySelector('.task-open');
        if (task.id === activeTaskId) openButton.setAttribute('aria-current', 'true');
        openButton.addEventListener('click', () => selectTask(task.id));
        const deleteButton = item.querySelector('.task-delete');
        deleteButton.setAttribute('title', t('删除任务'));
        deleteButton.setAttribute('aria-label', t('删除任务') + ' ' + taskDisplayName(task));
        deleteButton.disabled = historyMutationsLocked();
        deleteButton.addEventListener('click', () => deleteTask(task.id));
        if (priorRow?.dataset.taskId === task.id) {
            restoreFocus = focused.matches('.task-delete') && !deleteButton.disabled ? deleteButton : openButton;
        }
        els.taskList.appendChild(item);
    }
    if (priorRow) (restoreFocus || els.taskList.querySelector('.task-open')).focus();
}

async function deleteTask(taskId) {
    const task = tasks.find((item) => item.id === taskId);
    if (!task) return;
    if (historyMutationsLocked()) {
        alert(t('当前正在解析或切换模型，完成后再删除任务。'));
        return;
    }
    if (task.status === 'processing' && !shouldResumeTask(task)) {
        alert(t('当前文件正在解析中，完成后再删除。'));
        return;
    }
    if (!confirm(t('确定要删除“{name}”吗？当前操作不可回撤。', { name: taskDisplayName(task) }))) return;

    const wasActive = activeTaskId === taskId;
    try {
        await deleteTaskById(taskId);
    } catch (error) {
        console.error(error);
        alert(error.message || t('删除失败，请稍后重试。'));
        return;
    }
    tasks = tasks.filter((item) => item.id !== taskId);

    if (!wasActive) {
        renderTaskList();
        return;
    }

    activeTaskId = tasks[0]?.id || null;
    if (activeTaskId) {
        await selectTask(activeTaskId);
    } else {
        resetWorkbench();
    }
}

async function selectTask(taskId) {
    activeTaskId = taskId;
    renderTaskList();
    let task;
    try {
        task = await ensureTaskLoaded(taskId);
    } catch (error) {
        console.error(error);
        els.sourceTitle.textContent = t('任务加载失败');
        els.sourceMeta.textContent = '';
        els.resultTitle.textContent = t('加载失败');
        els.markdownView.textContent = error.message || t('任务详情加载失败');
        updateActionState(null);
        return;
    }
    if (activeTaskId !== taskId) return;
    if (!task) return;
    renderTaskList();
    updateActiveModelDisplay(task);
    els.sourceTitle.textContent = task.name;
    els.sourceMeta.textContent = taskSourceMeta(task);
    els.resultTitle.textContent = resultPaneTitle(task);
    const deferPPOCRVisualResult = isPPOCRVisualTask(task) && task.sourceKind !== 'image';
    if (!deferPPOCRVisualResult) {
        renderResultPane(task);
    } else {
        resetResultRenderCache(task.id);
        resetResultScrollPositions();
        updateResultViewLabels(task);
        syncResultMode(task);
        showResultView('markdown');
    }
    updateActionState(task);
    await renderSource(task);
    if (activeTaskId !== taskId) return;
    if (deferPPOCRVisualResult) {
        invalidatePPOCRVisualRender();
    }
    renderResultPane(task);
    updateActionState(task);
}

function getActiveTask() {
    return tasks.find((task) => task.id === activeTaskId);
}

async function renderSource(task) {
    const renderToken = ++sourceRenderToken;
    currentPdf = null;
    els.pdfControls.classList.add('hidden');
    els.sourceViewer.innerHTML = '';
    els.sourceViewer.scrollTop = 0;
    els.sourceViewer.scrollLeft = 0;
    els.markdownView.scrollLeft = 0;

    if (task.sourceKind === 'image') {
        const wrap = document.createElement('div');
        wrap.className = 'source-image-wrap';
        wrap.dataset.page = '1';
        const imageBox = document.createElement('div');
        imageBox.className = 'source-image-box';
        const img = document.createElement('img');
        img.className = 'source-image';
        img.alt = task.name || t('源文件');
        img.src = task.sourceDataUrl || task.sourceUrl;
        imageBox.appendChild(img);
        const highlightLayer = document.createElement('div');
        highlightLayer.className = 'pdf-highlight-layer';
        imageBox.appendChild(highlightLayer);
        wrap.appendChild(imageBox);
        els.sourceViewer.appendChild(wrap);
        await waitForImageReady(img);
        return;
    }

    currentPage = Math.min(Math.max(currentPage, 1), task.pageCount || 1);
    els.pdfControls.classList.remove('hidden');
    const pdf = task.sourceDataUrl
        ? await pdfjsLib.getDocument({ data: dataUrlToUint8Array(task.sourceDataUrl), isEvalSupported: false }).promise
        : await pdfjsLib.getDocument({ url: task.sourceUrl, isEvalSupported: false }).promise;
    if (renderToken !== sourceRenderToken) return;
    const firstPage = await pdf.getPage(1);
    if (renderToken !== sourceRenderToken) return;
    pdfDefaultPageWidth = firstPage.getViewport({ scale: 1 }).width || PDF_DEFAULT_PAGE_WIDTH;
    currentZoom = getDefaultPdfZoom();
    currentPdf = pdf;
    await renderPdfDocument(renderToken);
}

async function renderPdfDocument(renderToken = sourceRenderToken, scrollAnchor = null) {
    if (renderToken !== sourceRenderToken) return;
    if (!currentPdf) return;
    const pdf = currentPdf;
    currentPage = Math.min(Math.max(currentPage, 1), pdf.numPages);
    updatePdfControls();
    const flow = document.createElement('div');
    flow.className = 'pdf-document-flow';

    for (let pageNumber = 1; pageNumber <= pdf.numPages; pageNumber += 1) {
        if (renderToken !== sourceRenderToken) return;

        const page = await pdf.getPage(pageNumber);
        if (renderToken !== sourceRenderToken) return;
        const viewport = page.getViewport({ scale: currentZoom });
        if (typeof page.getTextContent === 'function') {
            let indexes = pdfSourceTextIndexes.get(pdf);
            if (!indexes) pdfSourceTextIndexes.set(pdf, indexes = new Map());
            if (!indexes.has(pageNumber)) {
                try {
                    const content = await page.getTextContent();
                    if (renderToken !== sourceRenderToken) return;
                    indexes.set(pageNumber, buildPdfTextIndex(content, page.getViewport({ scale: 1 })));
                } catch {
                    // Scanned or damaged text layers still use the parser's coordinates.
                    indexes.set(pageNumber, null);
                }
            }
            if (renderToken !== sourceRenderToken) return;
        }
        const canvas = document.createElement('canvas');
        const context = canvas.getContext('2d');
        canvas.width = viewport.width;
        canvas.height = viewport.height;

        const wrap = document.createElement('div');
        wrap.className = 'pdf-page-wrap';
        wrap.dataset.page = String(pageNumber);
        const canvasBox = document.createElement('div');
        canvasBox.className = 'pdf-canvas-box';
        canvasBox.appendChild(canvas);
        const highlightLayer = document.createElement('div');
        highlightLayer.className = 'pdf-highlight-layer';
        canvasBox.appendChild(highlightLayer);
        wrap.appendChild(canvasBox);
        flow.appendChild(wrap);

        await page.render({ canvasContext: context, viewport }).promise;
    }

    // Render off-screen first so zooming a later page never flashes the
    // live viewer back to page 1 while the replacement canvases are built.
    const previousFlow = els.sourceViewer.querySelector('.pdf-document-flow');
    if (previousFlow) {
        previousFlow.replaceWith(flow);
    } else {
        els.sourceViewer.appendChild(flow);
    }

    if (scrollAnchor) {
        restoreSourceScrollAnchor(scrollAnchor, 'auto');
    } else {
        scrollPdfPageIntoView(currentPage, 'auto');
        resetSplitHorizontalScroll();
    }
    updateCurrentPageFromScroll();
}

function setActiveResultView(view) {
    if (!view || view === activeResultView) return;
    activeResultView = view;
    renderResultPane(getActiveTask(), { deferJson: true });
    updateActionState(getActiveTask());
}

function resultDataKey(task) {
    if (!task) return '';
    const visibleMarkdown = visibleTaskMarkdown(task);
    return [
        task.id,
        task.status,
        task.updatedAt || 0,
        visibleMarkdown.length,
        task.ocrResults?.length || 0,
        taskProgressSeconds(task)
    ].join(':');
}

function markdownRenderKey(task) {
    return `${resultDataKey(task)}:${sourceRenderToken}:${currentZoom}:${currentLanguage}`;
}

function resetResultRenderCache(taskId = null) {
    renderedResultTaskId = taskId;
    renderedMarkdownKey = '';
    renderedOfficialLayoutContext = '';
    renderedPPOCRVisualContext = '';
    renderedJsonKey = '';
    linkedLayoutEntries = [];
    cachedJsonLines = [];
    cachedJsonMaxLineLength = 0;
    jsonRenderToken += 1;
}

function invalidatePPOCRVisualRender() {
    renderedMarkdownKey = '';
    renderedPPOCRVisualContext = '';
}

function resetResultScrollPositions() {
    els.markdownView.scrollTop = 0;
    els.markdownView.scrollLeft = 0;
    els.jsonView.scrollTop = 0;
    els.jsonView.scrollLeft = 0;
}

function captureResultScrollState() {
    const element = activeResultView === 'json' ? els.jsonView : els.markdownView;
    const maxScrollTop = Math.max(0, element.scrollHeight - element.clientHeight);
    const bottomOffset = maxScrollTop - element.scrollTop;
    return {
        element,
        scrollTop: element.scrollTop,
        scrollLeft: element.scrollLeft,
        stickToBottom: bottomOffset <= 32
    };
}

function restoreResultScrollState(state) {
    if (!state?.element) return;

    const restore = () => {
        const maxScrollTop = Math.max(0, state.element.scrollHeight - state.element.clientHeight);
        state.element.scrollTop = state.stickToBottom
            ? maxScrollTop
            : Math.min(state.scrollTop, maxScrollTop);
        const maxScrollLeft = Math.max(0, state.element.scrollWidth - state.element.clientWidth);
        state.element.scrollLeft = Math.min(state.scrollLeft || 0, maxScrollLeft);
    };

    restore();
    requestAnimationFrame(restore);
    setTimeout(restore, 80);
}

function showResultView(view) {
    const showJson = view === 'json';
    document.querySelectorAll('.view-tab').forEach(tab => {
        tab.classList.toggle('active', tab.dataset.view === view);
        tab.setAttribute('aria-pressed', String(tab.dataset.view === view));
    });
    els.markdownView.classList.toggle('hidden', showJson);
    els.jsonView.classList.toggle('hidden', !showJson);
}

function renderResultPane(task, { deferJson = false, preserveScroll = true } = {}) {
    if (!task) {
        resetResultRenderCache();
        resetResultScrollPositions();
        updateResultViewLabels(null);
        syncResultMode(null);
        activeResultView = 'markdown';
        showResultView('markdown');
        els.resultTitle.textContent = t('解析结果');
        els.markdownView.innerHTML = `<div class="empty-result">${escapeHtml(t('选择左侧任务，或上传一个新文件开始解析。'))}</div>`;
        els.jsonView.textContent = '';
        return;
    }

    const isSameRenderedTask = renderedResultTaskId === task.id;
    const scrollState = preserveScroll && isSameRenderedTask
        ? captureResultScrollState()
        : null;

    if (!isSameRenderedTask) {
        resetResultRenderCache(task.id);
        resetResultScrollPositions();
    }

    els.resultTitle.textContent = resultPaneTitle(task);
    updateResultViewLabels(task);
    syncResultMode(task);

    if (activeResultView === 'json') {
        showResultView('json');
        renderJsonResult(task, { defer: deferJson, scrollState });
        return;
    }

    showResultView('markdown');
    const markdownKey = markdownRenderKey(task);
    const manuallyEdited = Boolean(task.manualEditedAt);
    const ppocrVisualTask = !manuallyEdited && isPPOCRVisualTask(task);
    const ppocrContext = ppocrVisualTask ? ppocrVisualRenderContext(task) : '';
    if (renderedMarkdownKey === markdownKey && (!ppocrVisualTask || renderedPPOCRVisualContext === ppocrContext)) {
        warmJsonResultCache(task);
        restoreResultScrollState(scrollState);
        return;
    }

    if (ppocrVisualTask) {
        renderedOfficialLayoutContext = '';
        renderPPOCRVisualResult(task, markdownKey, scrollState);
        warmJsonResultCache(task);
        return;
    }

    const officialRender = !manuallyEdited && shouldRenderOfficialLayout(task)
        ? renderOfficialLayoutResult(task)
        : { rendered: false, changed: false, mathRoots: [] };
    if (officialRender.rendered) {
        renderedMarkdownKey = markdownKey;
        if (officialRender.changed) {
            officialRender.mathRoots.forEach((root) => renderMathWhenReady(root));
        }
        warmJsonResultCache(task);
        restoreResultScrollState(scrollState);
        return;
    }

    const markdown = prepareMarkdownForRender(visibleTaskMarkdown(task), task);
    if (!markdown) {
        renderedOfficialLayoutContext = '';
        clearSourceHighlight();
        clearSourceHotspots();
        els.markdownView.innerHTML = `<div class="empty-result">${escapeHtml(emptyResultText(task))}</div>`;
        renderedMarkdownKey = markdownKey;
        warmJsonResultCache(task);
        restoreResultScrollState(scrollState);
        return;
    }

    renderedOfficialLayoutContext = '';
    const renderMarkdown = embedTaskImagesInMarkdown(task, markdown);
    const html = renderMarkdownHtml(renderMarkdown);
    els.markdownView.innerHTML = html;
    linkMarkdownToSourceBlocks(task);
    renderedMarkdownKey = markdownKey;
    renderMathWhenReady(els.markdownView);
    warmJsonResultCache(task);
    restoreResultScrollState(scrollState);
}

function renderJsonResult(task, { defer = false, scrollState = null } = {}) {
    const key = resultDataKey(task);
    if (renderedJsonKey === key) {
        renderVisibleJsonLines();
        restoreResultScrollState(scrollState);
        return;
    }

    const render = () => {
        cacheJsonLines(JSON.stringify(toOfficialJson(task), null, 2));
        renderedJsonKey = key;
        if (!scrollState) {
            els.jsonView.scrollTop = 0;
        }
        renderVisibleJsonLines();
        restoreResultScrollState(scrollState);
    };

    if (!defer) {
        render();
        return;
    }

    const token = ++jsonRenderToken;
    renderVisibleJsonLines();
    requestAnimationFrame(() => {
        if (token !== jsonRenderToken || activeResultView !== 'json' || getActiveTask()?.id !== task.id) return;
        render();
    });
}

function warmJsonResultCache(task) {
    const key = resultDataKey(task);
    if (renderedJsonKey === key || !task?.ocrResults?.length) return;

    const warm = () => {
        if (renderedJsonKey === key || activeResultView === 'json' || getActiveTask()?.id !== task.id) return;
        cacheJsonLines(JSON.stringify(toOfficialJson(task), null, 2));
        renderedJsonKey = key;
    };

    if (window.requestIdleCallback) {
        requestIdleCallback(warm, { timeout: 1200 });
    } else {
        setTimeout(warm, 80);
    }
}

function cacheJsonLines(text) {
    cachedJsonLines = String(text || '').split('\n');
    cachedJsonMaxLineLength = cachedJsonLines.reduce((max, line) => Math.max(max, line.length), 0);
}

function updateResultViewLabels(task) {
    const markdownTab = document.querySelector('.view-tab[data-view="markdown"]');
    if (!markdownTab) return;
    markdownTab.textContent = isPPOCRVisualTask(task) ? t('文字识别') : t('文档解析');
}

function syncResultMode(task) {
    const visualMode = !task?.manualEditedAt && isPPOCRVisualTask(task) && activeResultView === 'markdown';
    els.resultPane?.classList.toggle('ppocr-result-mode', visualMode);
    els.markdownView.classList.toggle('ocr-visual-mode', visualMode);
}

function isPPOCRVisualTask(task) {
    return task?.modelId === 'pp-ocrv6'
        || Boolean(task?.ocrResults?.some((pageResult) => pageResult?.parser === 'pp-ocrv6'));
}

function isUnlimitedOCRTask(task) {
    return task?.modelId === UNLIMITED_OCR_MODEL_ID
        || Boolean(task?.ocrResults?.some((pageResult) => pageResult?.parser === 'unlimited-ocr'));
}

function isOvisOCR3Task(task) {
    return task?.modelId === OVIS_OCR_MODEL_ID
        || Boolean(task?.ocrResults?.some((pageResult) => pageResult?.parser === OVIS_OCR_MODEL_ID));
}

function isHPDParsingTask(task) {
    return task?.modelId === HPD_PARSING_MODEL_ID
        || Boolean(task?.ocrResults?.some((pageResult) => pageResult?.parser === HPD_PARSING_MODEL_ID));
}

function shouldRenderOfficialLayout(task) {
    // These models return complete document Markdown, while their layout blocks
    // are partial metadata and must not replace the full Markdown result.
    return !isUnlimitedOCRTask(task) && !isOvisOCR3Task(task) && !isHPDParsingTask(task);
}

function renderPPOCRVisualResult(task, markdownKey, scrollState = null) {
    const pages = collectPPOCRVisualPages(task);
    const context = ppocrVisualRenderContext(task);
    const visualScrollState = freezeVisualScrollState(scrollState);

    if (!pages.length) {
        const hasEmptyResult = els.markdownView.children.length === 1
            && els.markdownView.firstElementChild?.classList.contains('empty-result')
            && renderedPPOCRVisualContext === context;
        if (!hasEmptyResult) {
            clearSourceHighlight();
            clearSourceHotspots();
            els.markdownView.innerHTML = `<div class="empty-result">${escapeHtml(emptyResultText(task))}</div>`;
        }
        renderedPPOCRVisualContext = context;
        renderedMarkdownKey = markdownKey;
        restoreResultScrollState(visualScrollState);
        return;
    }

    const expectedKeys = pages.map(ppocrVisualPageKey);
    let flow = els.markdownView.querySelector(':scope > .ocr-visual-flow');
    const existingPages = flow
        ? Array.from(flow.children).filter((element) => element.classList.contains('ocr-visual-page'))
        : [];
    const existingKeys = existingPages.map((element) => element.dataset.pageKey || '');
    const canAppend = Boolean(flow)
        && els.markdownView.children.length === 1
        && renderedPPOCRVisualContext === context
        && existingKeys.length <= expectedKeys.length
        && existingKeys.every((key, index) => key === expectedKeys[index]);

    if (canAppend && existingKeys.length === expectedKeys.length) {
        renderedMarkdownKey = markdownKey;
        restoreResultScrollState(visualScrollState);
        return;
    }

    if (!canAppend) {
        clearSourceHighlight();
        clearSourceHotspots();
        flow = document.createElement('div');
        flow.className = 'ocr-visual-flow';
        els.markdownView.replaceChildren(flow);
        renderedPPOCRVisualContext = context;
    }

    const startIndex = canAppend ? existingKeys.length : 0;
    pages.slice(startIndex).forEach((page, offset) => {
        const pageIndex = startIndex + offset;
        flow.appendChild(createPPOCRVisualPage(page, pageIndex, expectedKeys[pageIndex]));
    });
    renderedMarkdownKey = markdownKey;
    restoreResultScrollState(visualScrollState);
}

function freezeVisualScrollState(scrollState) {
    if (!scrollState) return null;
    return {
        ...scrollState,
        stickToBottom: false
    };
}

function ppocrVisualRenderContext(task) {
    return [
        task?.id || '',
        sourceRenderToken,
        currentZoom,
        currentLanguage
    ].join(':');
}

function ppocrVisualPageKey(page) {
    const firstLine = page.lines[0] || {};
    const lastLine = page.lines[page.lines.length - 1] || {};
    const signature = [
        firstLine.text || '',
        Array.isArray(firstLine.box) ? firstLine.box.join(',') : '',
        lastLine.text || '',
        Array.isArray(lastLine.box) ? lastLine.box.join(',') : ''
    ].join('|');
    return [
        page.pageNumber || '',
        page.index,
        page.pageImage ? String(page.pageImage).length : 0,
        page.lines.length,
        hashString(signature)
    ].join(':');
}

function hashString(value) {
    let hash = 0;
    const text = String(value || '');
    for (let index = 0; index < text.length; index += 1) {
        hash = ((hash << 5) - hash + text.charCodeAt(index)) >>> 0;
    }
    return hash.toString(36);
}

function collectPPOCRVisualPages(task) {
    if (!Array.isArray(task?.ocrResults)) return [];
    return task.ocrResults
        .map((pageResult, index) => {
            const lines = collectPPOCRLines(pageResult);
            const pageImage = pageResult?.pageImage || pageResult?.inputImage || null;
            return {
                index,
                pageNumber: Number(pageResult?.sourcePage || pageResult?.page_index || index + 1),
                pageImage,
                lines
            };
        })
        .filter((page) => page.pageImage || page.lines.length > 0)
        .sort((a, b) => (a.pageNumber - b.pageNumber) || (a.index - b.index));
}

function collectPPOCRLines(pageResult) {
    if (Array.isArray(pageResult?.ocrLines)) {
        return pageResult.ocrLines
            .map((line, index) => normalizePPOCRLine(line, index))
            .filter(Boolean);
    }

    const pruned = pageResult?.prunedResult || pageResult || {};
    const texts = Array.isArray(pruned.rec_texts) ? pruned.rec_texts : [];
    const scores = Array.isArray(pruned.rec_scores) ? pruned.rec_scores : [];
    const boxes = Array.isArray(pruned.rec_boxes) ? pruned.rec_boxes : [];
    const polys = Array.isArray(pruned.rec_polys) ? pruned.rec_polys : [];
    return texts.map((text, index) => normalizePPOCRLine({
        text,
        score: scores[index],
        box: boxes[index],
        poly: polys[index]
    }, index)).filter(Boolean);
}

function normalizePPOCRLine(line, index) {
    const text = String(line?.text || '').trim();
    if (!text) return null;
    const box = normalizePPOCRBox(line.box || boxFromPoly(line.poly));
    if (!box) return null;
    return {
        index,
        text,
        score: line.score,
        box
    };
}

function boxFromPoly(poly) {
    if (!Array.isArray(poly) || poly.length === 0) return null;
    const xs = [];
    const ys = [];
    poly.forEach((point) => {
        if (!Array.isArray(point) || point.length < 2) return;
        xs.push(Number(point[0]));
        ys.push(Number(point[1]));
    });
    if (!xs.length || !ys.length) return null;
    return [Math.min(...xs), Math.min(...ys), Math.max(...xs), Math.max(...ys)];
}

function normalizePPOCRBox(box) {
    if (!Array.isArray(box) || box.length < 4) return null;
    const values = box.slice(0, 4).map(Number);
    if (values.some((value) => !Number.isFinite(value))) return null;
    const [x1, y1, x2, y2] = values;
    if (x2 <= x1 || y2 <= y1) return null;
    return values;
}

function createPPOCRVisualPage(page, pageIndex, pageKey = '') {
    const pageElement = document.createElement('section');
    pageElement.className = 'ocr-visual-page';
    pageElement.dataset.page = String(page.pageNumber || pageIndex + 1);
    if (pageKey) pageElement.dataset.pageKey = pageKey;

    const stage = document.createElement('div');
    stage.className = 'ocr-page-stage loading';
    const displaySize = getPPOCRPageDisplaySize(page);
    if (displaySize) {
        applyPPOCRStageDisplaySize(stage, displaySize.width, displaySize.height);
    }
    pageElement.appendChild(stage);

    const toolbar = createPPOCRFloatingToolbar();
    stage.appendChild(toolbar);

    if (page.pageImage) {
        const img = document.createElement('img');
        img.className = 'ocr-page-image';
        img.alt = `OCR page ${page.pageNumber || pageIndex + 1}`;
        img.addEventListener('load', () => {
            stage.classList.remove('loading');
            const coordinateWidth = img.naturalWidth || displaySize?.width || 1;
            const coordinateHeight = img.naturalHeight || displaySize?.height || 1;
            layoutPPOCRTextLayer(stage, page, coordinateWidth, coordinateHeight, toolbar, img);
            syncPPOCRVisualScrollFromSource();
        }, { once: true });
        img.addEventListener('error', () => {
            stage.classList.remove('loading');
            createPPOCRTextOnlyLayer(stage, page.lines, toolbar);
        }, { once: true });
        if (displaySize) {
            applyPPOCRStageDisplaySize(stage, displaySize.width, displaySize.height, img);
        }
        stage.appendChild(img);
        img.src = imageValueToSrc(page.pageImage);
    } else {
        stage.classList.remove('loading');
        createPPOCRTextOnlyLayer(stage, page.lines, toolbar);
    }

    return pageElement;
}

function getPPOCRPageDisplaySize(page) {
    const sourceSize = getSourcePageDisplaySize(page.pageNumber);
    if (sourceSize?.width && sourceSize?.height) return sourceSize;
    return null;
}

function applyPPOCRStageDisplaySize(stage, width, height, imageElement = null) {
    if (!stage || !width || !height) return;
    const roundedWidth = Math.round(width);
    const roundedHeight = Math.round(height);
    stage.classList.add('sized');
    stage.style.width = `${roundedWidth}px`;
    stage.style.height = `${roundedHeight}px`;
    if (imageElement) {
        imageElement.style.width = `${roundedWidth}px`;
        imageElement.style.height = `${roundedHeight}px`;
    }
}

function createPPOCRFloatingToolbar() {
    const toolbar = document.createElement('div');
    toolbar.className = 'ocr-floating-toolbar hidden';
    toolbar.innerHTML = `
        <button type="button" data-action="copy">
            <svg viewBox="0 0 24 24"><rect x="9" y="9" width="11" height="11" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>
            <span data-label>${escapeHtml(t('复制'))}</span>
        </button>
        <button type="button" data-action="correct">
            <svg viewBox="0 0 24 24"><path d="M12 20h9"/><path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4Z"/></svg>
            <span data-label>${escapeHtml(t('纠正'))}</span>
        </button>
    `;
    const handleToolbarAction = async (event) => {
        const button = event.target.closest('button');
        if (!button) return;
        event.stopPropagation();
        if (event.type === 'pointerdown') {
            event.preventDefault();
            toolbar._lastPointerAction = {
                action: button.dataset.action,
                time: Date.now()
            };
        } else if (
            toolbar._lastPointerAction?.action === button.dataset.action
            && Date.now() - toolbar._lastPointerAction.time < 500
        ) {
            return;
        }
        if (button.dataset.action === 'copy') {
            await copyPPOCRToolbarText(toolbar, button);
        }
        if (button.dataset.action === 'correct') {
            openPPOCRCorrectionEditor(toolbar);
        }
    };
    toolbar.querySelectorAll('button').forEach((button) => {
        button.addEventListener('pointerdown', handleToolbarAction);
        button.addEventListener('click', handleToolbarAction);
    });
    return toolbar;
}

async function copyPPOCRToolbarText(toolbar, button) {
    const text = toolbar.dataset.text || '';
    if (!text) return;
    try {
        await writeClipboardText(text);
        flashToolbarButtonLabel(button, t('已复制'), t('复制'));
    } catch (error) {
        console.error(error);
        flashToolbarButtonLabel(button, t('复制失败'), t('复制'));
    }
}

async function writeClipboardText(text) {
    if (navigator.clipboard?.writeText) {
        try {
            await navigator.clipboard.writeText(text);
            return;
        } catch (error) {
            console.warn('Clipboard API write failed, falling back to textarea copy.', error);
        }
    }
    const textarea = document.createElement('textarea');
    textarea.value = text;
    textarea.setAttribute('readonly', '');
    textarea.style.position = 'fixed';
    textarea.style.left = '-9999px';
    document.body.appendChild(textarea);
    textarea.select();
    const copied = document.execCommand('copy');
    textarea.remove();
    if (!copied) {
        throw new Error('copy command failed');
    }
}

function flashToolbarButtonLabel(button, text, restoreText) {
    const label = button.querySelector('[data-label]');
    if (!label) return;
    label.textContent = text;
    window.setTimeout(() => {
        label.textContent = restoreText;
    }, 900);
}

function openPPOCRCorrectionEditor(toolbar) {
    const stage = toolbar.closest('.ocr-page-stage');
    const active = toolbar._activePPOCR;
    if (!stage || !active?.element || !active?.line) return;
    stage.querySelector('.ocr-correction-popover')?.remove();

    const popover = document.createElement('form');
    popover.className = 'ocr-correction-popover';
    popover.innerHTML = `
        <input type="text" name="text" aria-label="${escapeHtml(t('纠正文字'))}">
        <button type="submit">${escapeHtml(t('保存'))}</button>
        <button type="button" data-action="cancel">${escapeHtml(t('取消'))}</button>
    `;
    const input = popover.querySelector('input');
    input.value = active.line.text || '';
    popover.addEventListener('submit', async (event) => {
        event.preventDefault();
        const nextText = input.value.trim();
        if (!nextText) return;
        const submit = popover.querySelector('[type="submit"]');
        if (submit.disabled) return;
        submit.disabled = true;
        if (await applyPPOCRCorrection(active.element, active.line, nextText, toolbar)) popover.remove();
        else submit.disabled = false;
    });
    popover.querySelector('[data-action="cancel"]').addEventListener('click', () => popover.remove());
    stage.appendChild(popover);

    const toolbarRect = toolbar.getBoundingClientRect();
    const stageRect = stage.getBoundingClientRect();
    const viewerRect = els.markdownView.getBoundingClientRect();
    const minLeft = viewerRect.left - stageRect.left + 8;
    const maxLeft = viewerRect.right - stageRect.left - 286;
    const minTop = viewerRect.top - stageRect.top + 8;
    const maxTop = viewerRect.bottom - stageRect.top - 48;
    const left = Math.min(
        Math.max(toolbarRect.left - stageRect.left, minLeft),
        Math.max(maxLeft, minLeft)
    );
    const top = Math.min(
        Math.max(toolbarRect.bottom - stageRect.top + 8, minTop),
        Math.max(maxTop, minTop)
    );
    popover.style.left = `${left}px`;
    popover.style.top = `${top}px`;
    input.focus();
    input.select();
}

async function applyPPOCRCorrection(element, line, nextText, toolbar) {
    if (nextText === line.text) return true;
    const task = getActiveTask();
    const page = task?.ocrResults?.[line.pageResultIndex];
    if (!page || task.manualEditedAt || isTaskActivelyProcessing(task)) return false;

    // Only publish the correction after persistence succeeds. Copy the edited
    // page and batch descriptors, never duplicate the document's image data.
    const draft = {...task, ocrResults: [...task.ocrResults], batches: (task.batches || []).map(b => ({...b}))};
    const edited = {...page};
    draft.ocrResults[line.pageResultIndex] = edited;
    if (page.ocrLines) edited.ocrLines = page.ocrLines.map(item => ({...item}));
    if (page.prunedResult) edited.prunedResult = {...page.prunedResult};
    const pruned = edited.prunedResult || edited;
    if (pruned.rec_texts) pruned.rec_texts = [...pruned.rec_texts];
    updateStoredPPOCRLineText(line, nextText, draft);
    if (!await saveCorrectedPPOCRTask(draft)) return false;
    Object.assign(task, draft);
    line.text = nextText;
    updatePPOCRLineElementText(element, nextText);
    element.classList.toggle('ocr-text-line-code', isPPOCRCodeToken(nextText));
    toolbar.dataset.text = nextText;
    fitPPOCRLineElement(element, line);
    if (getActiveTask() === task) {
        renderedJsonKey = '';
        warmJsonResultCache(task);
    }
    return true;
}

function updatePPOCRLineElementText(element, text) {
    const label = element.querySelector('.ocr-text-line-label');
    if (label) label.textContent = text;
    element.title = text;
    element.setAttribute('aria-label', text);
    ppocrSourceHotspots.get(element)?.setAttribute('aria-label', text);
}

function updateStoredPPOCRLineText(line, text, task = getActiveTask()) {
    const pageResult = task?.ocrResults?.[line.pageResultIndex];
    if (!pageResult) return;

    if (Array.isArray(pageResult.ocrLines) && pageResult.ocrLines[line.index]) {
        const storedLine = pageResult.ocrLines[line.index];
        storedLine.originalText ??= storedLine.text;
        storedLine.text = text;
    }
    const pruned = pageResult.prunedResult || pageResult;
    if (Array.isArray(pruned?.rec_texts) && pruned.rec_texts[line.index] !== undefined) {
        pruned.rec_texts[line.index] = text;
    }
    const lines = pageResult.ocrLines?.map(item => item.text) || pruned.rec_texts || [];
    pageResult.markdown = {...pageResult.markdown, text: lines.filter(Boolean).join('\n')};
    const pageNumber = Number(pageResult.sourcePage || line.pageResultIndex + 1);
    const batch = task.batches?.find(item => pageResult.batchId
        ? item.id === pageResult.batchId
        : pageNumber >= (item.startPage || 1) && pageNumber <= (item.endPage || 1));
    if (batch) {
        batch.markdown = task.ocrResults.filter((item, index) => {
            if (item.batchId) return item.batchId === batch.id;
            const number = Number(item.sourcePage || index + 1);
            return number >= (batch.startPage || 1) && number <= (batch.endPage || 1);
        }).map(item => item.markdown?.text).filter(Boolean).join('\n\n');
        rebuildTaskMarkdownFromBatches(task);
    } else {
        task.markdown = task.ocrResults.map(item => item.markdown?.text).filter(Boolean).join('\n\n');
    }
    task.lineCorrectedAt = task.updatedAt = Date.now();
}

async function saveCorrectedPPOCRTask(task = getActiveTask()) {
    if (!task) return false;
    try {
        await saveTask(task);
        return true;
    } catch (error) {
        console.error(error);
        alert(error.message || '\u4fdd\u5b58\u7ea0\u6b63\u5931\u8d25');
        return false;
    }
}

function layoutPPOCRTextLayer(stage, page, width, height, toolbar, imageElement = null) {
    stage.querySelector('.ocr-text-layer')?.remove();
    const layer = document.createElement('div');
    layer.className = 'ocr-text-layer';
    stage.appendChild(layer);

    const lines = page.lines || [];
    let renderWidth = width || 1;
    let renderHeight = height || 1;
    const sourceSize = getSourcePageDisplaySize(page.pageNumber);
    if (sourceSize) {
        renderWidth = sourceSize.width;
        renderHeight = sourceSize.height;
    }
    if (imageElement) {
        renderWidth = renderWidth || imageElement.clientWidth || imageElement.naturalWidth || width || 1;
        renderHeight = renderHeight || imageElement.clientHeight || imageElement.naturalHeight || height || 1;
        applyPPOCRStageDisplaySize(stage, renderWidth, renderHeight, imageElement);
    }

    const bounds = inferPPOCRCoordinateBounds(lines, width, height);
    lines.forEach((line) => {
        hydratePPOCRLineGeometry(line, page, bounds);
        const element = document.createElement('button');
        element.type = 'button';
        element.className = 'ocr-text-line';
        element.appendChild(createPPOCRLineLabel(line.text));
        element.title = line.text;
        element.setAttribute('aria-label', line.text);
        element.dataset.page = String(line.sourcePage || page.pageNumber || '');
        element.dataset.pageResultIndex = String(line.pageResultIndex ?? '');
        element.dataset.lineIndex = String(line.index ?? '');
        positionPPOCRLine(element, line, bounds, renderWidth, renderHeight);
        bindPPOCRLineEvents(element, toolbar, line);
        layer.appendChild(element);
        addPPOCRSourceHotspot(line, element, toolbar);
        fitPPOCRLineElement(element, line);
    });
}

function getSourcePageDisplaySize(pageNumber) {
    const surface = els.sourceViewer.querySelector(`.pdf-page-wrap[data-page="${pageNumber}"] canvas`)
        || els.sourceViewer.querySelector(`.source-image-wrap[data-page="${pageNumber}"] .source-image`);
    if (!surface) return null;
    return {
        width: surface.clientWidth || surface.width,
        height: surface.clientHeight || surface.height
    };
}

function resizePPOCRImage() {
    // Image previews fit their pane. PDF canvases have an explicit zoom.
    const source = els.sourceViewer.querySelector('.source-image');
    if (!source?.clientWidth || !source.clientHeight) return;
    const stage = els.markdownView.querySelector('.ocr-page-stage');
    const image = stage?.querySelector('.ocr-page-image');
    if (!image || (stage.style.width === `${source.clientWidth}px`
        && stage.style.height === `${source.clientHeight}px`)) return;
    applyPPOCRStageDisplaySize(stage, source.clientWidth, source.clientHeight, image);
    // Preserve the focused line and any pending correction during a resize.
    stage.querySelectorAll('.ocr-text-line').forEach((element) => {
        const width = parseFloat(element.style.width) * source.clientWidth / 100;
        const height = parseFloat(element.style.height) * source.clientHeight / 100;
        element.style.fontSize = `${fittedPPOCRFontSize(element.title, width, height)}px`;
        fitPPOCRLineElement(element, { text: element.title });
    });
}

function hydratePPOCRLineGeometry(line, page, bounds) {
    line.sourcePage = Number(page.pageNumber || line.sourcePage || 1);
    line.pageResultIndex = page.index;
    line.pageWidth = bounds.width;
    line.pageHeight = bounds.height;
}

function createPPOCRLineLabel(text) {
    const label = document.createElement('span');
    label.className = 'ocr-text-line-label';
    label.textContent = text;
    return label;
}

function createPPOCRTextOnlyLayer(stage, lines, toolbar) {
    const fallback = document.createElement('div');
    fallback.className = 'ocr-text-only';
    lines.forEach((line) => {
        const element = document.createElement('button');
        element.type = 'button';
        element.className = 'ocr-text-only-line';
        element.textContent = line.text;
        bindPPOCRLineEvents(element, toolbar, line);
        fallback.appendChild(element);
    });
    stage.appendChild(fallback);
}

function inferPPOCRCoordinateBounds(lines, width, height) {
    const maxX = Math.max(width, ...lines.map((line) => line.box[2]));
    const maxY = Math.max(height, ...lines.map((line) => line.box[3]));
    return {
        width: maxX || width || 1,
        height: maxY || height || 1
    };
}

function positionPPOCRLine(element, line, bounds, renderWidth, renderHeight) {
    const box = line.box;
    const [x1, y1, x2, y2] = box;
    const left = (x1 / bounds.width) * 100;
    const top = (y1 / bounds.height) * 100;
    const width = ((x2 - x1) / bounds.width) * 100;
    const height = ((y2 - y1) / bounds.height) * 100;
    const boxWidth = Math.max(1, (width / 100) * renderWidth);
    const boxHeight = Math.max(1, (height / 100) * renderHeight);
    const isCodeToken = isPPOCRCodeToken(line.text);
    const fontSize = fittedPPOCRFontSize(line.text, boxWidth, boxHeight);

    element.style.left = `${left}%`;
    element.style.top = `${top}%`;
    element.style.width = `${width}%`;
    element.style.height = `${height}%`;
    element.style.fontSize = `${fontSize}px`;
    if (isCodeToken) {
        element.classList.add('ocr-text-line-code');
    }
}

function fittedPPOCRFontSize(text, boxWidth, boxHeight) {
    const availableHeight = Math.max(1, boxHeight - 2);
    const byHeight = availableHeight * 0.92;
    if (isPPOCRCodeToken(text)) {
        return Math.round(Math.max(4.2, Math.min(12, byHeight)) * 10) / 10;
    }
    const minReadable = boxWidth >= 120 ? 9.4 : 6;
    const widthLimit = boxWidth < 18 ? Math.max(5, boxWidth * 0.72) : 64;
    return Math.round(Math.max(minReadable, Math.min(byHeight, widthLimit)) * 10) / 10;
}

function isPPOCRCodeToken(text) {
    const value = String(text || '').trim();
    return /^[A-Za-z]{2,8}\d{2,8}[A-Za-z0-9-]*$/.test(value);
}

function fitPPOCRLineElement(element, line) {
    const label = element.querySelector('.ocr-text-line-label');
    if (!label) return;

    label.style.transform = 'none';
    const isCodeToken = isPPOCRCodeToken(line?.text);
    const isWideTextLine = element.clientWidth >= 120;
    const minScale = isCodeToken || isWideTextLine ? 0.48 : 0.62;
    const minHeightScale = isWideTextLine && !isCodeToken ? 0.82 : 1;
    const minFontSize = isCodeToken ? 3.8 : 4.8;

    for (let attempt = 0; attempt < 4; attempt += 1) {
        const availableWidth = Math.max(1, element.clientWidth - 1);
        const availableHeight = Math.max(1, element.clientHeight - 1);
        const naturalWidth = Math.max(1, label.scrollWidth || label.getBoundingClientRect().width);
        const naturalHeight = Math.max(1, label.scrollHeight || label.getBoundingClientRect().height);
        const widthScale = Math.min(1, availableWidth / naturalWidth);
        const heightScale = Math.min(1, availableHeight / naturalHeight);

        if (widthScale >= minScale && heightScale >= minHeightScale) {
            label.style.transform = widthScale < 1 ? `scaleX(${roundPPOCRScale(widthScale)})` : 'none';
            return;
        }

        const currentSize = Number.parseFloat(element.style.fontSize || getComputedStyle(element).fontSize) || 6;
        const targetWidthRatio = widthScale < minScale ? widthScale / minScale : 1;
        const targetHeightRatio = heightScale < minHeightScale ? heightScale / minHeightScale : 1;
        const ratio = Math.min(targetHeightRatio, targetWidthRatio, 1);
        const nextSize = Math.round(Math.max(minFontSize, currentSize * ratio * 0.98) * 10) / 10;
        if (nextSize >= currentSize - 0.05) break;
        element.style.fontSize = `${nextSize}px`;
    }

    const finalAvailableWidth = Math.max(1, element.clientWidth - 1);
    const finalNaturalWidth = Math.max(1, label.scrollWidth || label.getBoundingClientRect().width);
    const finalScale = Math.min(1, finalAvailableWidth / finalNaturalWidth);
    label.style.transform = finalScale < 1 ? `scaleX(${roundPPOCRScale(finalScale)})` : 'none';
}

function roundPPOCRScale(value) {
    return Math.round(Math.max(0.35, Math.min(1, value)) * 1000) / 1000;
}

function bindPPOCRLineEvents(element, toolbar, line) {
    const activate = () => activatePPOCRLine(element, toolbar, line);
    element.addEventListener('mouseenter', activate);
    element.addEventListener('focus', activate);
    element.addEventListener('click', activate);
}

function activatePPOCRLine(element, toolbar, line, { scrollSource = false } = {}) {
    const stage = element.closest('.ocr-page-stage');
    if (!stage) return;
    stage.querySelectorAll('.ocr-text-line.active, .ocr-text-only-line.active').forEach((item) => {
        item.classList.remove('active');
    });
    element.classList.add('active');
    toolbar.dataset.text = line.text;
    toolbar._activePPOCR = { element, line };
    toolbar.classList.remove('hidden');
    showPPOCRSourceHighlight(line);
    if (scrollSource) {
        const page = els.sourceViewer.querySelector(`.pdf-page-wrap[data-page="${line.sourcePage}"]`);
        if (page && !isElementMostlyVisible(page, els.sourceViewer)) {
            scrollPdfPageIntoView(line.sourcePage, 'smooth');
        }
    }

    const stageRect = stage.getBoundingClientRect();
    const elementRect = element.getBoundingClientRect();
    const viewerRect = els.markdownView.getBoundingClientRect();
    const minLeft = viewerRect.left - stageRect.left + 8;
    const maxLeft = viewerRect.right - stageRect.left - 152;
    const minTop = viewerRect.top - stageRect.top + 8;
    const maxTop = viewerRect.bottom - stageRect.top - 44;
    const left = Math.min(
        Math.max(elementRect.left - stageRect.left + elementRect.width - 142, minLeft),
        Math.max(maxLeft, minLeft)
    );
    const top = Math.min(
        Math.max(elementRect.bottom - stageRect.top + 8, minTop),
        Math.max(maxTop, minTop)
    );
    toolbar.style.left = `${left}px`;
    toolbar.style.top = `${top}px`;
}

function schedulePPOCRSourceScrollSync() {
    if (splitScrollSyncLocked || ppocrScrollSyncFrame) return;
    ppocrScrollSyncFrame = requestAnimationFrame(() => {
        ppocrScrollSyncFrame = 0;
        syncSourceScrollFromPPOCRVisual();
    });
}

function handlePPOCRMarkdownScroll() {
    const task = getActiveTask();
    if (shouldSyncPPOCRVisualScroll(task)) {
        schedulePPOCRSourceScrollSync();
    } else if (isUnlimitedOCRTask(task)) {
        scheduleLayoutSourceScrollSync();
    }
}

function syncSourceScrollFromPPOCRVisual() {
    const task = getActiveTask();
    if (!shouldSyncPPOCRVisualScroll(task)) return;
    if (!currentPdf || !els.sourceViewer || !els.markdownView) return;
    syncPairedPPOCRScroll(els.markdownView, els.sourceViewer);
    updateCurrentPageFromScroll();
}

function syncPPOCRVisualScrollFromSource() {
    const task = getActiveTask();
    if (!shouldSyncPPOCRVisualScroll(task)) return;
    if (!currentPdf || !els.sourceViewer || !els.markdownView) return;
    syncPairedPPOCRScroll(els.sourceViewer, els.markdownView);
}

function shouldSyncPPOCRVisualScroll(task) {
    return Boolean(currentPdf && activeResultView === 'markdown' && isPPOCRVisualTask(task)
        && !task.manualEditedAt && Array.isArray(task.ocrResults) && task.ocrResults.length
        && task.ocrResults.length === currentPdf.numPages
        && task.ocrResults.every((page, index) => (page?.pageImage || page?.inputImage)
            && Number(page.sourcePage || page.page_index || index + 1) === index + 1));
}

function scheduleLayoutSourceScrollSync() {
    if (splitScrollSyncLocked || layoutResultScrollSyncFrame) return;
    layoutResultScrollSyncFrame = requestAnimationFrame(() => {
        layoutResultScrollSyncFrame = 0;
        syncSourceScrollFromLinkedLayout();
    });
}

function scheduleLayoutResultScrollSync() {
    if (splitScrollSyncLocked || layoutSourceScrollSyncFrame) return;
    layoutSourceScrollSyncFrame = requestAnimationFrame(() => {
        layoutSourceScrollSyncFrame = 0;
        syncLinkedLayoutScrollFromSource();
    });
}

function syncSourceScrollFromLinkedLayout() {
    const task = getActiveTask();
    if (!hasLinkedLayoutScrollSync(task)) return;
    const entry = findNearestLinkedEntryInResult();
    if (!entry) return;
    setActiveLinkedLayoutEntry(entry);
    showSourceHighlight(entry.block);
    scrollSourceToLayoutBlock(entry.block, 'auto');
}

function syncLinkedLayoutScrollFromSource() {
    const task = getActiveTask();
    if (!hasLinkedLayoutScrollSync(task)) return;
    const entry = findNearestLinkedEntryInSource();
    if (!entry) return;
    setActiveLinkedLayoutEntry(entry);
    showSourceHighlight(entry.block);
    scrollResultToLinkedEntry(entry, 'auto');
}

function syncPairedPPOCRScroll(fromContainer, toContainer) {
    if (splitScrollSyncLocked || !fromContainer || !toContainer) return;
    const targetTop = directScrollTarget(toContainer, fromContainer.scrollTop || 0, 'top');
    const targetLeft = directScrollTarget(toContainer, fromContainer.scrollLeft || 0, 'left');
    if (
        Math.abs((toContainer.scrollTop || 0) - targetTop) < 1
        && Math.abs((toContainer.scrollLeft || 0) - targetLeft) < 1
    ) {
        return;
    }
    withSplitScrollLock(() => {
        toContainer.scrollTo({
            top: targetTop,
            left: targetLeft,
            behavior: 'auto'
        });
    });
}

function directScrollTarget(container, value, axis) {
    const maxScroll = axis === 'left'
        ? Math.max(0, container.scrollWidth - container.clientWidth)
        : Math.max(0, container.scrollHeight - container.clientHeight);
    return Math.min(Math.max(value, 0), maxScroll);
}

function ensureJsonVirtualDom() {
    let spacer = els.jsonView.querySelector('.json-virtual-spacer');
    let lines = els.jsonView.querySelector('.json-virtual-lines');
    if (spacer && lines) return { spacer, lines };

    els.jsonView.textContent = '';
    spacer = document.createElement('div');
    spacer.className = 'json-virtual-spacer';
    lines = document.createElement('code');
    lines.className = 'json-virtual-lines';
    els.jsonView.append(spacer, lines);
    return { spacer, lines };
}

function renderVisibleJsonLines() {
    if (!cachedJsonLines.length) {
        els.jsonView.textContent = '';
        return;
    }

    const { spacer, lines } = ensureJsonVirtualDom();
    const totalHeight = cachedJsonLines.length * JSON_LINE_HEIGHT + JSON_PADDING_TOP + JSON_PADDING_BOTTOM;
    spacer.style.height = `${totalHeight}px`;
    spacer.style.width = `calc(${Math.max(cachedJsonMaxLineLength, 1)}ch + ${JSON_PADDING_LEFT + JSON_PADDING_RIGHT}px)`;

    const viewportHeight = els.jsonView.clientHeight || 1;
    const firstVisibleLine = Math.max(0, Math.floor((els.jsonView.scrollTop - JSON_PADDING_TOP) / JSON_LINE_HEIGHT));
    const visibleLineCount = Math.ceil(viewportHeight / JSON_LINE_HEIGHT) + JSON_OVERSCAN_LINES * 2;
    const start = Math.max(0, firstVisibleLine - JSON_OVERSCAN_LINES);
    const end = Math.min(cachedJsonLines.length, start + visibleLineCount);

    lines.style.transform = `translateY(${JSON_PADDING_TOP + start * JSON_LINE_HEIGHT}px)`;
    lines.textContent = cachedJsonLines.slice(start, end).join('\n');
}

async function processActiveTask() {
    const task = getActiveTask();
    await processTask(task, { confirmCompleted: true });
}

function startMarkdownEdit() {
    const task = getActiveTask();
    if (!task || isProcessing || !visibleTaskMarkdown(task) || activeResultView !== 'markdown') return;
    const editor = document.createElement('textarea');
    editor.className = 'markdown-editor';
    editor.value = normalizeOCRMarkdown(visibleTaskMarkdown(task), task);
    const shell = document.createElement('div');
    shell.className = 'markdown-editor-shell';
    const actions = document.createElement('div');
    actions.className = 'markdown-editor-actions';
    const cancel = document.createElement('button');
    cancel.type = 'button';
    cancel.className = 'secondary-button';
    cancel.textContent = t('取消');
    const save = document.createElement('button');
    save.type = 'button';
    save.className = 'primary-button';
    save.textContent = t('保存');
    cancel.addEventListener('click', () => {
        resetResultRenderCache(task.id);
        renderResultPane(task, { preserveScroll: false });
    });
    save.addEventListener('click', async () => {
        const now = Date.now();
        const draft = {...task, markdown: editor.value, manualEditedAt: now, updatedAt: now};
        save.disabled = cancel.disabled = editor.disabled = true;
        try {
            await saveTask(draft);
        } catch (error) {
            alert(error.message);
            save.disabled = cancel.disabled = editor.disabled = false;
            editor.focus();
            return;
        }
        Object.assign(task, draft);
        resetResultRenderCache(task.id);
        if (getActiveTask() !== task) return;
        renderResultPane(task, { preserveScroll: false });
        updateActionState(task);
    });
    actions.append(cancel, save);
    shell.append(editor, actions);
    els.markdownView.replaceChildren(shell);
    editor.focus();
}

function currentParsingSettingsSnapshot() {
    const markdownIgnoreLabels = [];
    if (els.ignoreNumberSwitch?.checked) markdownIgnoreLabels.push('number');
    if (els.ignoreFootnoteSwitch?.checked) markdownIgnoreLabels.push('footnote');
    if (els.ignoreHeaderSwitch?.checked) markdownIgnoreLabels.push('header', 'header_image');
    if (els.ignoreFooterSwitch?.checked) markdownIgnoreLabels.push('footer', 'footer_image');
    if (els.ignoreAsideSwitch?.checked) markdownIgnoreLabels.push('aside_text');
    return {
        useLayoutDetection: true,
        useChartRecognition: Boolean(els.chartRecognitionSwitch?.checked),
        useDocUnwarping: Boolean(els.docUnwarpingSwitch?.checked),
        useLayoutDeform: Boolean(els.layoutDeformSwitch?.checked),
        restructurePages: Boolean(els.restructurePagesSwitch?.checked),
        useDocOrientationClassify: Boolean(els.docOrientationSwitch?.checked),
        useSealRecognition: Boolean(els.sealRecognitionSwitch?.checked),
        formatBlockContent: true,
        showFormulaNumber: Boolean(els.formulaNumberSwitch?.checked),
        markdownIgnoreLabels
    };
}

function createBenchmarkSnapshot(task, model, startedAt = Date.now()) {
    const gpu = modelRuntime?.gpuPreflight?.gpus?.[0] || {};
    const runtime = modelRuntime?.models?.[model?.id] || {};
    return {
        startedAt,
        projectVersion: appMetadata.version || DEFAULT_APP_VERSION,
        projectCommit: appMetadata.commit || null,
        modelId: model?.id || task?.modelId || null,
        modelName: model?.name || model?.label || task?.modelName || null,
        modelEndpoint: model?.endpoint || task?.modelEndpoint || null,
        modelBackend: model?.id === UNLIMITED_OCR_MODEL_ID
            ? (runtime.backend || selectedUnlimitedOcrBackend)
            : (runtime.backend || null),
        runtimeStateBefore: runtime.state || null,
        pdfBatchSize: Number(task?.pdfBatchSize || getConfiguredPdfBatchSize()),
        parsingSettings: currentParsingSettingsSnapshot(),
        source: {
            name: task?.originalName || task?.name || null,
            kind: task?.sourceKind || null,
            mimeType: task?.mimeType || null,
            sizeBytes: Number(task?.size || 0) || null,
            pageCount: Number(task?.pageCount || 0) || null
        },
        gpuName: gpu.name || null,
        gpuTotalMiB: Number(gpu.totalMiB || 0) || null,
        gpuFreeMiBBefore: Number(gpu.freeMiB || 0) || null
    };
}

async function processTask(task, { confirmCompleted = true } = {}) {
    if (!task || isProcessing || processingTaskId) return false;
    if (confirmCompleted && task.status === 'completed' && !confirm(t('这个任务已经解析完成，要重新解析吗？'))) return;

    const abortController = new AbortController();
    activeOcrAbortController = abortController;
    const hasPartialResult = shouldResumeTask(task);
    const targetModel = !hasPartialResult && (confirmCompleted || !task.modelId)
        ? getSelectedModel() : getTaskExecutionModel(task);
    const resumeExistingResults = hasPartialResult && targetModel.id === task.modelId;
    const preserveAttemptSnapshot = resumeExistingResults || Boolean(
        targetModel.id === task.modelId && (task.ovisOptions || task.benchmark)
        && ['pending', 'error'].includes(task.status)
    );
    processingTaskId = task.id;
    let finishProcessing;
    processingDone = new Promise(resolve => { finishProcessing = resolve; });
    updateActionState(getActiveTask());
    try {
        const modelReady = await ensureModelRuntimeReadyForTask(task, targetModel);
        if (!modelReady) return;
        if (abortController.signal.aborted) return false;

        isProcessing = true;
        // A reparse must leave the last completed document available until its
        // replacement is fully built and saved, including Ovis enhancement.
        const previous = task.status === 'completed' ? {...task} : null;
        if (previous) task.batches = task.batches.map(batch => ({...batch}));
        const checkpoint = previous ? async () => {} : saveTask;
        let checkpointSaved = false;
        const benchmarkStartedAt = Date.now();
        const frozenParsingSettings = preserveAttemptSnapshot ? task.benchmark?.parsingSettings : null;
        task.benchmark = {
            ...(task.benchmark || {}),
            ...createBenchmarkSnapshot(task, targetModel, benchmarkStartedAt)
        };
        if (frozenParsingSettings) task.benchmark.parsingSettings = frozenParsingSettings;
        try {
            if (targetModel.id === OVIS_OCR_MODEL_ID && targetModel.managed !== false
                && (!preserveAttemptSnapshot || !task.ovisOptions)) {
                // Old partial tasks lack raw outputs/source hashes for whole-document enhancement.
                // Resume their original page format; a full reparse adopts automatic parsing.
                const legacyPartial = resumeExistingResults && !task.ovisOptions;
                task.ovisOptions = legacyPartial ? {
                    task: (task.ocrResults || []).some(page => page.metadata?.outputFormat === 'markdown')
                        ? 'document_markdown' : 'document_structured',
                    taskOptions: {}, crossPageTables: false
                } : currentOvisTaskOptions();
                task.ovisEnhancementStatus = task.ovisOptions.crossPageTables && Number(task.pageCount || 1) > 1 ? 'pending' : 'complete';
                delete task.ovisResult;
            }
            if (targetModel.id !== OVIS_OCR_MODEL_ID || targetModel.managed === false) {
                delete task.ovisOptions;
                delete task.ovisEnhancementStatus;
                delete task.ovisResult;
            } else if (task.ovisOptions?.crossPageTables) {
                const maxPages = Number(targetModel.capabilities?.maxDocumentPages || 400);
                if (Number(task.pageCount || 1) > maxPages) {
                    throw new Error(`跨页表格重建最多支持 ${maxPages} 页。请拆分文档后解析。`);
                }
            }
            if (shouldRebuildPdfBatchPlan(task)) {
                rebuildPdfBatchPlan(task);
            }
            if (resumeExistingResults) {
                task.batches.forEach((batch) => {
                    if (batch.status === 'processing' || batch.status === 'error') batch.status = 'pending';
                });
                rebuildTaskResultFromCompletedBatches(task);
            } else {
                applySelectedModelToTask(task, targetModel);
                delete task.manualEditedAt;
                delete task.lineCorrectedAt;
                task.markdown = '';
                task.images = {};
                task.ocrResults = [];
                task.batches.forEach((batch) => {
                    batch.status = 'pending';
                    batch.markdown = '';
                });
                // A full reparse discards every batch, so it follows the current 每批页数.
                if (shouldRebuildPdfBatchPlan(task)) {
                    rebuildPdfBatchPlan(task);
                    task.benchmark.pdfBatchSize = task.pdfBatchSize;
                }
            }
            task.status = 'processing';
            task.error = null;
            task.updatedAt = Date.now();
            await checkpoint(task);
            checkpointSaved = true;
            refreshTaskUi(task);

            for (const batch of task.batches) {
                if (batch.status === 'completed') continue;
                batch.status = 'processing';
                task.updatedAt = Date.now();
                await checkpoint(task, { includeResults: false });
                refreshTaskUi(task);

                let result;
                const showOvisProgress = isOvisOCR3Task(task);
                if (showOvisProgress) batch._progressStartedAt = Date.now();
                const progressTimer = showOvisProgress
                    ? window.setInterval(() => {
                        if (batch.status === 'processing') refreshTaskUi(task);
                    }, 1000)
                    : null;
                try {
                    await ensureBatchPayload(task, batch);
                    result = await callOCR(batch, task, abortController.signal);
                } finally {
                    if (progressTimer) window.clearInterval(progressTimer);
                    delete batch._progressStartedAt;
                    releaseBatchPayload(batch);
                }
                const pageResults = normalizeOCRJsonResults(result);
                if (batch.fileType === 0 && Number(batch.pageCount) > 0 &&
                    pageResults.length !== Number(batch.pageCount)) {
                    throw new Error(t('本批应有 {expected} 页，实际收到 {actual} 页。请重试或减小批次。', {
                        expected: batch.pageCount, actual: pageResults.length
                    }));
                }
                const prepared = prepareBatchResult(result, batch.id, {}, task);
                const completed = {...batch, status:'completed', markdown:prepared.markdown};
                const pages = pageResults.map((pageResult, pageIndex) => (
                    compactOCRJsonResult(pageResult, batch, pageIndex, prepared.imagePathMap)
                ));
                const draft = {
                    ...task,
                    batches: task.batches.map(item => item === batch ? completed : item),
                    images: {...task.images, ...prepared.images},
                    ocrResults: [...task.ocrResults, ...pages],
                    updatedAt: Date.now()
                };
                rebuildTaskMarkdownFromBatches(draft);
                archiveOvisOriginalResult(draft, result, batch.id);
                await checkpoint(draft);
                Object.assign(batch, completed);
                Object.assign(task, draft, {batches:task.batches});
                refreshTaskUi(task);
            }
            if (needsOvisDocumentEnhancement(task)) {
                await enhanceOvisDocument(task, abortController.signal, checkpoint);
            }
            task.status = 'completed';
        } catch (error) {
            console.error(error);
            const failedBatch = task.batches?.find((batch) => batch.status === 'processing');
            if (abortController.signal.aborted || error?.name === 'AbortError') {
                task.status = 'pending';
                task.error = null;
                if (failedBatch) {
                    failedBatch.status = 'pending';
                    failedBatch.error = null;
                }
            } else {
                task.status = 'error';
                task.error = error.message;
                if (failedBatch) {
                    failedBatch.status = 'error';
                    failedBatch.error = error.message;
                }
            }
        }
        task.benchmark.completedAt = Date.now();
        task.benchmark.durationMs = task.benchmark.completedAt - benchmarkStartedAt;
        task.updatedAt = Date.now();
        try {
            if (previous) {
                if (task.status === 'completed') await saveTask(task);
            } else if (checkpointSaved) {
                await saveTask(task, { includeResults: false });
            }
        } catch (error) {
            task.status = 'error';
            task.error = error.message;
        }
        isProcessing = false;
        if (previous && task.status !== 'completed') {
            const message = task.error;
            for (const key of Object.keys(task)) delete task[key];
            Object.assign(task, previous);
            refreshTaskUi(task);
            if (message) alert(message);
            return false;
        }
        refreshTaskUi(task);
        return task.status === 'completed';
    } finally {
        if (activeOcrAbortController === abortController) {
            activeOcrAbortController = null;
        }
        if (processingTaskId === task.id) {
            isProcessing = false;
            processingTaskId = null;
        }
        processingDone = null;
        finishProcessing();
        updateActionState(getActiveTask());
    }
}

function shouldResumeTask(task) {
    if (isTaskActivelyProcessing(task)) return false;
    const canResumeStatus = task?.status === 'pending' || task?.status === 'error';
    if (!canResumeStatus) return false;

    if (Array.isArray(task?.batches)) {
        const completedBatchCount = task.batches.filter((batch) => batch.status === 'completed').length;
        const hasPendingBatch = task.batches.some((batch) => batch.status !== 'completed');
        return completedBatchCount > 0 && (hasPendingBatch || needsOvisDocumentEnhancement(task));
    }

    const completedPages = Number(task?.completedPages || 0);
    const pageCount = Number(task?.pageCount || 0);
    return completedPages > 0 && (!pageCount || completedPages < pageCount);
}

function isTaskActivelyProcessing(task) {
    return task?.status === 'processing'
        || Boolean(task?.batches?.some((batch) => batch.status === 'processing'))
        // Keep the task list in sync during the short window where the
        // in-memory task status has not yet been persisted/refreshed.
        || Boolean(task?.id && processingTaskId === task.id && isProcessing);
}

function historyMutationsLocked() {
    return isProcessing
        || Boolean(processingTaskId)
        || modelSwitchInFlight
        || unlimitedOcrBackendSwitchInFlight
        || Number(modelRuntime?.ocrActiveCount || 0) > 0
        || isModelRuntimeSwitching();
}

function shouldRebuildPdfBatchPlan(task) {
    if (!task || !(task.sourceDataUrl || task.sourceUrl) || !['pdf', 'office'].includes(task.sourceKind)) return false;
    const pageCount = Number(task.pageCount || 0);
    if (pageCount <= 0) return false;
    const batches = Array.isArray(task.batches) ? task.batches : [];
    const completedCount = batches.filter((batch) => batch.status === 'completed').length;
    if (completedCount > 0) return false;
    const configuredBatchSize = getPdfBatchSizeForModel(getTaskModel(task)?.id);
    if (batches.length === 0) return true;
    if (Number(task.pdfBatchSize || 0) !== configuredBatchSize) return true;
    return Number(task.pdfBatchSize || 0) > MAX_PDF_BATCH_SIZE
        || batches.some((batch) => Number(batch.pageCount || 0) > MAX_PDF_BATCH_SIZE);
}

function rebuildPdfBatchPlan(task) {
    const pageCount = Number(task.pageCount || 1);
    const batchSize = getPdfBatchSizeForModel(getTaskModel(task)?.id);
    task.pdfBatchSize = batchSize;
    task.batches = createPdfBatchDescriptors(pageCount, batchSize, task.sourceDataUrl);
    task.markdown = '';
    task.images = {};
    task.ocrResults = [];
}

function taskVisualStatus(task) {
    if (isTaskActivelyProcessing(task)) return 'processing';
    return shouldResumeTask(task) ? 'pending' : (task?.status || 'pending');
}

function rebuildTaskResultFromCompletedBatches(task) {
    const completedBatches = task.batches.filter((batch) => batch.status === 'completed');
    if (completedBatches.length === 0) return;

    const existingMarkdown = task.markdown || '';
    const hasBatchMarkdown = completedBatches.some((batch) => batch.markdown);
    if (!existingMarkdown && hasBatchMarkdown) {
        task.markdown = joinTaskBatchMarkdown(task, completedBatches.map((batch) => batch.markdown || ''));
    }

    if (!task.images || typeof task.images !== 'object') {
        task.images = {};
    }
    if (!Array.isArray(task.ocrResults)) {
        task.ocrResults = [];
    }
}

function appendTaskMarkdown(task, markdown) {
    const text = String(markdown || '');
    if (!text) return;
    if (task.markdown && !task.markdown.endsWith('\n\n')) {
        task.markdown += '\n\n';
    }
    task.markdown += `${text}\n\n`;
}

function isStreamStatusMarkdown(markdown) {
    return STREAM_STATUS_MARKDOWN_RE.test(String(markdown || ''));
}

function stripStreamStatusMarkdown(markdown) {
    return String(markdown || '')
        .replace(/(?:^|\n{2,})\s*\*\*Unlimited-OCR-2 status\*\*\s*\n+\s*[^\n]*(?=\n{2,}|$)/gi, '\n\n')
        .trim();
}

function visibleTaskMarkdown(task) {
    return stripStreamStatusMarkdown(task?.markdown || '');
}

function shouldJoinHPDPageContinuation(left, right) {
    const previous = String(left || '').trimEnd();
    const next = String(right || '').trimStart();
    if (!previous || !next || !/^[a-z]/.test(next)) return false;
    if (/[.!?;:]$/.test(previous)) return false;
    if (/(?:^|\n)!\[[^\]]*\]\([^)]+\)\s*$/.test(previous)) return false;
    return /[A-Za-z0-9,)\]%'”’]$/.test(previous);
}

function joinTaskBatchMarkdown(task, markdownParts) {
    const parts = markdownParts
        .map((markdown) => String(markdown || '').trim())
        .filter((markdown) => markdown && !isStreamStatusMarkdown(markdown));
    if (!isHPDParsingTask(task)) return parts.join('\n\n');
    return parts.reduce((combined, part) => {
        if (!combined) return part;
        return shouldJoinHPDPageContinuation(combined, part)
            ? `${combined} ${part}`
            : `${combined}\n\n${part}`;
    }, '');
}

function rebuildTaskMarkdownFromBatches(task) {
    task.markdown = joinTaskBatchMarkdown(task, (task.batches || []).map((batch) => batch.markdown || ''));
    if (task.markdown) task.markdown += '\n\n';
}

function refreshTaskUi(task, { autoFollow = false, streamPosition = null } = {}) {
    renderTaskList();
    const activeTask = getActiveTask();
    if (task?.id === activeTaskId) {
        const shouldAutoFollow = autoFollow && isUnlimitedOCRTask(task);
        updateActiveModelDisplay(task);
        renderResultPane(task, { preserveScroll: !shouldAutoFollow });
        if (shouldAutoFollow) followStreamingResult(streamPosition);
    }
    updateActionState(activeTask);
}

function followStreamingResult(streamPosition = null) {
    requestAnimationFrame(() => {
        const resultMax = Math.max(0, els.markdownView.scrollHeight - els.markdownView.clientHeight);
        els.markdownView.scrollTop = resultMax;
        if (streamPosition) {
            showStreamingSourceHighlight(streamPosition);
            scrollSourceToStreamingPosition(streamPosition);
        }
    });
}

function scrollSourceToStreamingPosition(position) {
    if (!position || !els.sourceViewer) return;
    const pageNumber = Math.max(1, Number(position.pageNumber || 1));
    const surface = sourcePageSurface(pageNumber);
    const page = surface?.container;
    if (!page || !surface?.element) return;

    const pageProgress = Math.min(Math.max(Number(position.pageProgress || 0), 0), 1);
    const sourceHeight = surface.element.clientHeight || surface.element.height || surface.element.naturalHeight || page.offsetHeight;
    const targetTop = sourcePageTop(page) + (pageProgress * sourceHeight) - (els.sourceViewer.clientHeight * 0.42);
    withSplitScrollLock(() => {
        els.sourceViewer.scrollTo({
            top: Math.max(targetTop, 0),
            behavior: 'auto'
        });
    });
    currentPage = pageNumber;
    updatePdfControls();
}

async function callOCR(batch, task, signal = activeOcrAbortController?.signal) {
    const model = getTaskExecutionModel(task);
    const parsingSettings = {
        ...currentParsingSettingsSnapshot(),
        ...(task?.benchmark?.parsingSettings || {})
    };
    const ignoreLabels = Array.isArray(parsingSettings.markdownIgnoreLabels)
        ? [...parsingSettings.markdownIgnoreLabels]
        : currentParsingSettingsSnapshot().markdownIgnoreLabels;

    const formData = new FormData();
    const filename = batch.fileType === 0 ? `${batch.id}.pdf` : `${batch.id}.image`;
    if (batch.payloadBlob) {
        formData.append('file', batch.payloadBlob, filename);
    } else if (batch.payloadDataUrl) {
        formData.append('file', dataUrlToBlob(batch.payloadDataUrl), filename);
    } else {
        throw new Error(t('无法重建当前批次的解析 payload'));
    }
    formData.append('fileType', String(batch.fileType));
    formData.append('useLayoutDetection', String(parsingSettings.useLayoutDetection !== false));
    if (model.id === DEFAULT_MODEL_ID && model.managed !== false) {
        formData.append('useLayoutDeform', String(Boolean(parsingSettings.useLayoutDeform)));
        // A saved task predating this option keeps its original per-page output.
        const restructure = task?.benchmark?.parsingSettings
            ? task.benchmark.parsingSettings.restructurePages
            : parsingSettings.restructurePages;
        if (restructure === true && batch.fileType === 0 && batch.pageCount > 1) {
            formData.append('restructurePages', 'true');
            formData.append('mergeTables', 'true');
            formData.append('relevelTitles', 'true');
        }
    }
    if (model.id === DEFAULT_MODEL_ID) {
        // The pipeline otherwise renders ~1.6 MB of layout/input images per page,
        // which stripLargeOCRFields() discards; skipping them saves GPU-side time.
        formData.append('visualize', 'false');
    }
    formData.append('useChartRecognition', String(Boolean(parsingSettings.useChartRecognition)));
    formData.append('useDocUnwarping', String(Boolean(parsingSettings.useDocUnwarping)));
    formData.append('useDocOrientationClassify', String(Boolean(parsingSettings.useDocOrientationClassify)));
    formData.append('useSealRecognition', String(Boolean(parsingSettings.useSealRecognition)));
    formData.append('formatBlockContent', String(parsingSettings.formatBlockContent !== false));
    formData.append('showFormulaNumber', String(Boolean(parsingSettings.showFormulaNumber)));
    formData.append('markdownIgnoreLabels', JSON.stringify(ignoreLabels));
    formData.append('modelId', model.id);
    if (model.id === OVIS_OCR_MODEL_ID && task.ovisOptions) {
        const ovis = task.ovisOptions;
        formData.append('task', ovis.task === 'crosspage_table' ? 'document_structured' : ovis.task);
        formData.append('taskOptions', JSON.stringify(ovis.taskOptions));
        // Stage two is document-wide; never reconstruct separately inside PDF batches.
        formData.append('crossPageTables', 'false');
    }

    if (model.id === 'unlimited-ocr' && model.managed !== false) {
        formData.append('backend', selectedUnlimitedOcrBackend);
        return callStreamingUnlimitedOCR(batch, task, formData, model, signal);
    }

    const response = await apiFetch(modelApiUrl(model), {
        method: 'POST',
        body: formData,
        signal
    });
    if (!response.ok) {
        throw new Error(await responseErrorText(response));
    }
    const text = await response.text();
    if (!text.trim()) {
        throw new Error(t('OCR 服务返回了空响应，请降低每批页数后重试：{label}', { label: batch.label || '' }));
    }
    try {
        return JSON.parse(text);
    } catch (error) {
        const preview = text.slice(0, 500);
        throw new Error(
            t('OCR 服务返回的 JSON 不完整或格式异常，请降低每批页数后重试：{label}。响应长度 {length} 字符，片段：{preview}', {
                label: batch.label || '',
                length: text.length,
                preview
            })
        );
    }
}

async function callStreamingUnlimitedOCR(batch, task, formData, model, signal = activeOcrAbortController?.signal) {
    const streamUrl = `${modelApiUrl(model).replace(/\/$/, '')}/stream`;
    const response = await apiFetch(streamUrl, {
        method: 'POST',
        body: formData,
        signal
    });
    if (!response.ok) {
        throw new Error(await responseErrorText(response));
    }
    if (!response.body) {
        return callOCRWithoutStreaming(formData, model, signal);
    }

    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = '';
    let finalResult = null;
    let lastMarkdown = '';
    let pendingStreamPosition = null;
    let streamRenderTimer = null;
    let lastStreamRenderAt = 0;

    const flushStreamRender = () => {
        if (streamRenderTimer) {
            window.clearTimeout(streamRenderTimer);
            streamRenderTimer = null;
        }
        if (!batch.markdown && !pendingStreamPosition) return;
        rebuildTaskMarkdownFromBatches(task);
        task.updatedAt = Date.now();
        refreshTaskUi(task, {
            autoFollow: true,
            streamPosition: pendingStreamPosition
        });
        pendingStreamPosition = null;
        lastStreamRenderAt = Date.now();
    };

    const scheduleStreamRender = (streamPosition) => {
        if (streamPosition) pendingStreamPosition = streamPosition;
        if (streamRenderTimer) return;
        const elapsed = Date.now() - lastStreamRenderAt;
        const delay = Math.max(0, STREAM_RENDER_MIN_INTERVAL_MS - elapsed);
        streamRenderTimer = window.setTimeout(flushStreamRender, delay);
    };

    const previous = {markdown: task.markdown, images: task.images, batchMarkdown: batch.markdown};
    let previewPaths = {};
    const handleEvent = line => {
        const event = parseStreamingOCREvent(line);
        if (!event) return;
        if (event.type === 'error') throw new Error(event.detail || 'Unlimited-OCR-2 stream failed');
        if (event.type === 'final' && event.result) finalResult = event.result;
        if (event.type === 'status') batch._streamStatus = event.message || '';
        if (event.type !== 'progress' || typeof event.markdown !== 'string') return;
        if (event.placeholder === true) {
            batch._streamStatus = event.markdown;
            return;
        }
        const prepared = prepareBatchResult(event, batch.id, previewPaths, task);
        previewPaths = prepared.imagePathMap;
        const hasNewImages = Object.entries(prepared.images).some(([path, data]) => task.images?.[path] !== data);
        if (hasNewImages) task.images = {...task.images, ...prepared.images};
        if (prepared.markdown && (prepared.markdown !== lastMarkdown || hasNewImages)) {
            lastMarkdown = batch.markdown = prepared.markdown;
            scheduleStreamRender(streamingSourcePosition(event, batch));
        }
    };

    try {
        while (true) {
            if (signal?.aborted) throw new DOMException('The OCR request was cancelled.', 'AbortError');
            const { value, done } = await reader.read();
            if (done) break;
            buffer += decoder.decode(value, { stream: true });
            const lines = buffer.split('\n');
            buffer = lines.pop() || '';
            lines.forEach(handleEvent);
        }
        handleEvent(buffer + decoder.decode());
        if (!finalResult) throw new Error(t('识别流缺少最终结果（final），请重试当前批次。'));
        flushStreamRender();
        return finalResult;
    } catch (error) {
        await reader.cancel().catch(() => {});
        throw error;
    } finally {
        if (streamRenderTimer) window.clearTimeout(streamRenderTimer);
        reader.releaseLock();
        delete batch._streamStatus;
        batch.markdown = previous.batchMarkdown;
        task.markdown = previous.markdown;
        task.images = previous.images;
    }
}

function streamingSourcePosition(event, batch) {
    const source = event?.source || {};
    const relativePageIndex = Number.isFinite(Number(source.pageIndex)) ? Number(source.pageIndex) : 0;
    const startPage = Math.max(1, Number(batch?.startPage || 1));
    const fallbackEndPage = startPage + Math.max(0, Number(batch?.pageCount || 1) - 1);
    const endPage = Math.max(startPage, Number(batch?.endPage || fallbackEndPage));
    const pageNumber = Math.min(endPage, Math.max(startPage, startPage + Math.max(0, relativePageIndex)));
    const bbox = Array.isArray(source.bbox) ? source.bbox.map(Number).slice(0, 4) : null;
    if (!bbox?.length || bbox.length < 4 || !bbox.every(Number.isFinite)) return null;

    const position = {
        pageNumber,
        pageProgress: Math.min(Math.max(Number(source.pageProgress || 0), 0), 1)
    };
    const bounds = unlimitedOCRSourceBoundsForBox(bbox, source.pageWidth, source.pageHeight);
    position.bbox = bbox;
    position.pageWidth = bounds.pageWidth;
    position.pageHeight = bounds.pageHeight;
    if (source.label) position.label = String(source.label);
    return position;
}

async function callOCRWithoutStreaming(formData, model, signal) {
    const response = await apiFetch(modelApiUrl(model), {
        method: 'POST',
        body: formData,
        signal
    });
    if (!response.ok) {
        throw new Error(await responseErrorText(response));
    }
    return response.json();
}

function parseStreamingOCREvent(line) {
    const text = String(line || '').trim();
    if (!text) return null;
    try {
        return JSON.parse(text);
    } catch (error) {
        console.warn('Ignoring malformed OCR stream event', text);
        return null;
    }
}

function createPdfBatchDescriptors(pageCount, pdfBatchSize, sourceDataUrl = '') {
    const batches = [];
    for (let startPage = 1; startPage <= pageCount; startPage += pdfBatchSize) {
        const endPage = Math.min(startPage + pdfBatchSize - 1, pageCount);
        const batch = {
            id: createId(),
            label: formatPageLabel(startPage, endPage),
            fileType: 0,
            startPage,
            endPage,
            pageCount: endPage - startPage + 1,
            status: 'pending'
        };
        if (pageCount === 1 && sourceDataUrl) {
            batch.payloadDataUrl = sourceDataUrl;
        }
        batches.push(batch);
    }
    return batches;
}

function taskForPersistence(task, { includeResults = true } = {}) {
    const persisted = { ...task };
    delete persisted.detailLoaded;
    delete persisted._storage;
    delete persisted._resultState;
    if (includeResults && persisted.markdown) {
        persisted.markdown = stripStreamStatusMarkdown(persisted.markdown);
    }
    if (persisted.sourceUrl) {
        delete persisted.sourceDataUrl;
    }
    if (!includeResults) {
        delete persisted.markdown;
        delete persisted.images;
        delete persisted.ocrResults;
        delete persisted.ovisResult;
        persisted._preserveResult = true;
    }
    persisted.batches = Array.isArray(task.batches)
        ? task.batches.map((batch) => {
            const copy = { ...batch };
            delete copy.payloadBlob;
            delete copy.payloadDataUrl;
            delete copy._streamStatus;
            delete copy._streamImagePathMap;
            if (!includeResults) delete copy.markdown;
            if (includeResults && isStreamStatusMarkdown(copy.markdown)) delete copy.markdown;
            return copy;
        })
        : [];
    return persisted;
}

function updateActionState(task) {
    const hasResult = Boolean(visibleTaskMarkdown(task)) || Boolean(task?.ocrResults?.length);
    const taskModel = task ? getTaskActionModel(task) : getSelectedModel();
    const modelReady = !task || isModelRuntimeReady(taskModel.id);
    const canStartAfterSwitch = task && !modelReady && canSwitchModelRuntime(taskModel.id);
    const canDeployMissingModel = task && !modelReady && isModelRuntimeMissing(taskModel.id);
    const modelStarting = task && !modelReady && isModelRuntimeSwitching(taskModel.id);
    const parsingSettingsLocked = isProcessing || Boolean(processingTaskId);
    const selected = getSelectedModel();
    const vlLocked = parsingSettingsLocked || selected.id !== DEFAULT_MODEL_ID || selected.managed === false;
    if (els.layoutDeformSwitch) els.layoutDeformSwitch.disabled = vlLocked;
    if (els.restructurePagesSwitch) els.restructurePagesSwitch.disabled = vlLocked;
    if (els.fileInput) els.fileInput.disabled = false;
    [els.browseBtn, els.newTaskBtn].forEach((button) => {
        if (button) button.disabled = false;
    });
    if (els.dropZone) {
        els.dropZone.classList.remove('input-locked');
        els.dropZone.setAttribute('aria-disabled', 'false');
    }
    [
        els.chartRecognitionSwitch,
        els.docUnwarpingSwitch,
        els.docOrientationSwitch,
        els.sealRecognitionSwitch,
        els.formulaNumberSwitch,
        els.ignoreHeaderSwitch,
        els.ignoreFooterSwitch,
        els.ignoreNumberSwitch,
        els.ignoreFootnoteSwitch,
        els.ignoreAsideSwitch,
        els.pdfBatchSizeInput
    ].forEach((control) => {
        if (control) control.disabled = parsingSettingsLocked
            || (control !== els.pdfBatchSizeInput && getSelectedModel().capabilities?.layoutOptions === false);
    });
    if (els.modelSelect) {
        els.modelSelect.disabled = isProcessing || Boolean(processingTaskId) || modelSwitchInFlight || isModelRuntimeSwitching();
    }
    if (els.unlimitedBackendSelect) {
        els.unlimitedBackendSelect.disabled = (
            selectedModelId !== UNLIMITED_OCR_MODEL_ID
            || isProcessing
            || Boolean(processingTaskId)
            || modelSwitchInFlight
            || unlimitedOcrBackendSwitchInFlight
            || isModelRuntimeSwitching()
        );
    }
    const canCancel = Boolean(activeOcrAbortController && processingTaskId === task?.id);
    els.startBtn.disabled = canCancel
        ? false
        : !task
            || !isTaskDetailLoaded(task)
            || isProcessing
            || Boolean(processingTaskId)
            || modelStarting
            || (!modelReady && !canStartAfterSwitch && !canDeployMissingModel);
    if (els.editBtn) {
        els.editBtn.disabled = !task
            || isProcessing
            || activeResultView !== 'markdown'
            || !Boolean(visibleTaskMarkdown(task));
    }
    if (els.clearHistoryBtn) {
        els.clearHistoryBtn.disabled = historyMutationsLocked();
    }
    if (els.taskList) {
        els.taskList.querySelectorAll('.task-delete').forEach((button) => {
            button.disabled = historyMutationsLocked();
        });
    }
    updateCopyButtonState(task);
    els.downloadBtn.disabled = !hasResult;
    const hasMarkdown = Boolean(visibleTaskMarkdown(task));
    if (els.docxExportBtn) els.docxExportBtn.disabled = !hasMarkdown;
    if (els.searchPdfExportBtn) {
        els.searchPdfExportBtn.disabled = !Boolean(hasMarkdown && (task?.sourceUrl || task?.sourceDataUrl))
            || Boolean(isOvisOCR3Task(task) && task?.ocrResults?.some((page) => page.searchableText === false));
    }
    if (els.htmlExportBtn) els.htmlExportBtn.disabled = !hasMarkdown;
    if (els.csvExportBtn) {
        const tableCount = cachedExtractMarkdownTables(visibleTaskMarkdown(task), task).length;
        els.csvExportBtn.classList.toggle('hidden', tableCount === 0);
        els.csvExportBtn.disabled = tableCount === 0;
        els.csvExportBtn.title = tableCount > 0
            ? t('导出 {count} 个表格为 CSV', { count: tableCount })
            : t('没有可导出的表格');
        if (els.xlsxExportBtn) {
            els.xlsxExportBtn.classList.toggle('hidden', tableCount === 0);
            els.xlsxExportBtn.disabled = tableCount === 0;
            els.xlsxExportBtn.title = tableCount > 0
                ? t('导出 {count} 个表格为 XLSX', { count: tableCount })
                : t('没有可导出的表格');
        }
    }
    if (els.retryBtn) {
        const failedCount = countFailedBatches(task);
        els.retryBtn.classList.toggle('hidden', failedCount === 0);
        els.retryBtn.disabled = historyMutationsLocked() || !modelReady || failedCount === 0;
        els.retryBtn.title = failedCount > 0
            ? t('{count} 个失败批次可单独重试', { count: failedCount })
            : '';
    }
    const startLabel = startButtonLabel(task);
    const showProcessing = (isProcessing && task?.status === 'processing') || modelStarting;
    const startButtonHtml = canCancel
        ? `<span class="stop-icon">■</span>${t('停止解析')}`
        : showProcessing
        ? `<span class="spinner"></span>${modelStarting ? t('模型启动中') : t('解析中')}`
        : `<svg viewBox="0 0 24 24"><path d="m8 5 11 7-11 7V5Z"/></svg>${startLabel}`;
    if (els.startBtn.dataset.renderedHtml !== startButtonHtml) {
        els.startBtn.innerHTML = startButtonHtml;
        els.startBtn.dataset.renderedHtml = startButtonHtml;
    }
}

function countFailedBatches(task) {
    const enhancementFailed = task?.ovisResult?.enhancement?.status === 'partial';
    return enhancementFailed ? 1 : Array.isArray(task?.batches)
        ? task.batches.filter((batch) => batch?.status === 'error').length
        : 0;
}

function prepareFailedBatchesForRetry(task) {
    if (!task || !Array.isArray(task.batches)) return 0;
    const failed = task.batches.filter((batch) => batch?.status === 'error');
    failed.forEach((batch) => {
        batch.status = 'pending';
        batch.error = null;
        batch.markdown = '';
    });
    if (failed.length > 0) {
        task.status = 'pending';
        task.error = null;
        task.updatedAt = Date.now();
    }
    return failed.length;
}

async function retryFailedBatches() {
    const task = getActiveTask();
    if (!task || historyMutationsLocked()) return false;
    if (task.ovisResult?.enhancement?.status === 'partial') return processTask(task, { confirmCompleted: false });
    const count = prepareFailedBatchesForRetry(task);
    if (count === 0) return false;
    rebuildTaskMarkdownFromBatches(task);
    await saveTask(task);
    refreshTaskUi(task);
    return processTask(task, { confirmCompleted: false });
}


function startButtonLabel(task) {
    if (!task) return t('开始解析');
    const taskModel = getTaskActionModel(task);
    if (isModelRuntimeMissing(taskModel.id)) return t('下载并部署模型');
    if (!isModelRuntimeReady(taskModel.id)) return t('启动模型并解析');
    if (task.status === 'completed') return t('重新解析');
    if (task.status === 'error') return t('重试解析');
    if (shouldResumeTask(task)) return t('继续解析');
    return t('开始解析');
}

function hasJsonResult(task) {
    return Boolean(task?.ocrResults?.length);
}

function canCopyActiveResult(task) {
    if (activeResultView === 'json') return hasJsonResult(task);
    return Boolean(visibleTaskMarkdown(task));
}

function copyButtonLabel() {
    if (activeResultView === 'json') return t('复制 JSON');
    return t('复制 Markdown');
}

function updateCopyButtonState(task) {
    const label = copyButtonLabel();
    els.copyBtn.disabled = !canCopyActiveResult(task);
    els.copyBtn.setAttribute('title', label);
    els.copyBtn.setAttribute('aria-label', label);
}

function activeResultCopyText(task) {
    if (!task) return '';
    if (activeResultView === 'json') {
        if (!hasJsonResult(task)) return '';
        return JSON.stringify(toOfficialJson(task), null, 2);
    }
    const markdown = visibleTaskMarkdown(task);
    return markdown ? normalizeOCRMarkdown(markdown, task) : '';
}

async function copyActiveResult() {
    const task = getActiveTask();
    const text = activeResultCopyText(task);
    if (!text) return;
    try {
        await writeClipboardText(text);
        els.copyBtn.classList.add('success');
        setTimeout(() => els.copyBtn.classList.remove('success'), 900);
    } catch (error) {
        console.error(error);
        alert(error.message || t('复制失败'));
    }
}

async function downloadActiveTask() {
    const task = getActiveTask();
    if (!task) return;

    if (!task.markdown && !task.ocrResults?.length) return;

    if (activeResultView === 'json') {
        const json = JSON.stringify(toOfficialJson(task), null, 2);
        downloadBlob(new Blob([json], { type: 'application/json' }), safeDownloadName(task.name, 'json'));
        return;
    }

    const markdown = normalizeOCRMarkdown(visibleTaskMarkdown(task), task);
    const ovisMode = task.ovisOptions?.task;
    if (isOvisOCR3Task(task) && ['plain_ocr','region_ocr','text_translation','formula_recognition'].includes(ovisMode)) {
        downloadBlob(new Blob([markdown], { type:'text/plain;charset=utf-8' }), safeDownloadName(task.name, ovisMode === 'formula_recognition' ? 'tex' : 'txt'));
        return;
    }
    const imageEntries = Object.entries(task.images || {});
    if (imageEntries.length === 0) {
        downloadBlob(new Blob([markdown], { type: 'text/markdown' }), safeDownloadName(task.name, 'md'));
        return;
    }

    const zip = new JSZip();
    const paths = new Map();
    const folder = zip.folder('ocr_images');
    for (const [path, base64] of imageEntries) {
        const filename = path.split('/').pop();
        paths.set(path, `ocr_images/${filename}`);
        folder.file(filename, base64ToBytes(base64));
    }
    zip.file('README.md', rewriteImageReferences(markdown, paths));
    const blob = await zip.generateAsync({ type: 'blob', compression: 'DEFLATE', compressionOptions: { level: 6 } });
    downloadBlob(blob, safeDownloadName(task.name, 'zip'));
}

function imageMimeTypeForPath(path) {
    const extension = String(path || '').split(/[?#]/, 1)[0].split('.').pop()?.toLowerCase();
    return ({
        avif: 'image/avif',
        gif: 'image/gif',
        jpeg: 'image/jpeg',
        jpg: 'image/jpeg',
        png: 'image/png',
        webp: 'image/webp'
    })[extension] || 'application/octet-stream';
}

function rewriteImageReferences(markdown, paths) {
    if (!paths.size) return markdown;
    // Replace a complete destination in one pass. An image path is not a
    // global text substitution, and may be a suffix of another image name.
    return markdown.replace(/(\[[^\[\]\n]*\]\(<?)((?:[^()<>\n]|\([^()\n]*\))+)(>?\))|(<img\b[^<>]*?\ssrc\s*=\s*)(["'])([^<>]*?)\5/gi,
        (match, prefix, destination, suffix, tag, quote, src) => {
            const mapped = paths.get(destination?.trim() ?? src);
            if (!mapped) return match;
            return tag ? tag + quote + mapped + quote : prefix + mapped + suffix;
        });
}

function embedTaskImagesInMarkdown(task, markdown = visibleTaskMarkdown(task)) {
    const paths = new Map();
    Object.entries(task?.images || {}).forEach(([path, payload]) => {
        const value = String(payload || '');
        const dataUri = value.startsWith('data:')
            ? value
            : `data:${imageMimeTypeForPath(path)};base64,${value}`;
        paths.set(path, dataUri);
    });
    return rewriteImageReferences(normalizeOCRMarkdown(markdown || '', task), paths);
}

function standaloneHtmlForTask(task) {
    const title = escapeHtml(task?.name || 'PaddleOCR Local export');
    const model = escapeHtml(task?.modelName || task?.modelId || 'PaddleOCR Local');
    const body = renderMarkdownHtml(embedTaskImagesInMarkdown(task));
    return `<!doctype html>
<html lang="${currentLanguage === 'en' ? 'en' : 'zh-CN'}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>${title}</title>
<style>
:root{color-scheme:light}*{box-sizing:border-box}body{max-width:980px;margin:0 auto;padding:40px 24px;color:#172033;background:#fff;font:16px/1.72 system-ui,-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif}header{padding-bottom:18px;margin-bottom:28px;border-bottom:1px solid #d9e1ee}header h1{margin:0 0 6px;font-size:24px}header p{margin:0;color:#667085;font-size:13px}img{max-width:100%;height:auto}table{display:block;max-width:100%;overflow-x:auto;border-collapse:collapse}th,td{padding:8px 10px;border:1px solid #cfd8e6;text-align:left}pre{overflow:auto;padding:14px;border-radius:8px;background:#f5f7fb}code{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace}blockquote{margin-left:0;padding-left:16px;border-left:4px solid #b8c7dd;color:#526076}a{color:#0b6ee8}hr{border:0;border-top:1px solid #d9e1ee}
</style>
</head>
<body>
<header><h1>${title}</h1><p>${model} · PaddleOCR Local</p></header>
<main>${body}</main>
</body>
</html>`;
}

function downloadActiveTaskAsHtml() {
    const task = getActiveTask();
    if (!task || !visibleTaskMarkdown(task)) return;
    const html = standaloneHtmlForTask(task);
    downloadBlob(new Blob([html], { type: 'text/html;charset=utf-8' }), safeDownloadName(task.name, 'html'));
}

async function downloadTaskServerExport(format, extension, button = null) {
    const task = getActiveTask();
    if (!task?.id) return;
    const previousDisabled = Boolean(button?.disabled);
    if (button) button.disabled = true;
    try {
        const response = await apiFetch(`${API_BASE}/tasks/${encodeURIComponent(task.id)}/export/${format}`);
        if (!response.ok) {
            throw new Error(t('导出失败：{detail}', { detail: await responseErrorText(response) }));
        }
        downloadBlob(await response.blob(), safeDownloadName(task.name, extension));
        if (els.exportMenu) els.exportMenu.open = false;
    } catch (error) {
        console.error(error);
        alert(error.message || t('导出失败，请稍后重试。'));
    } finally {
        if (button) button.disabled = previousDisabled;
        updateActionState(getActiveTask());
    }
}

function splitMarkdownTableRow(line) {
    let text = String(line || '').trim();
    if (text.startsWith('|')) text = text.slice(1);
    if (text.endsWith('|') && !pipeIsEscaped(text, text.length - 1)) text = text.slice(0, -1);
    const cells = [];
    let cell = '';
    for (const character of text) {
        if (character === '|') {
            let trailingBackslashes = 0;
            for (let index = cell.length - 1; index >= 0 && cell[index] === '\\'; index -= 1) {
                trailingBackslashes += 1;
            }
            if (trailingBackslashes % 2 === 1) {
                cell = `${cell.slice(0, -1)}|`;
            } else {
                cells.push(cell.trim());
                cell = '';
            }
        } else {
            cell += character;
        }
    }
    cells.push(cell.trim());
    return cells;
}

function pipeIsEscaped(text, index) {
    let backslashes = 0;
    for (let cursor = index - 1; cursor >= 0 && text[cursor] === '\\'; cursor -= 1) {
        backslashes += 1;
    }
    return backslashes % 2 === 1;
}

function isMarkdownTableSeparator(line) {
    const cells = splitMarkdownTableRow(line);
    return cells.length > 0 && cells.every((cell) => /^:?-{3,}:?$/.test(cell.replace(/\s+/g, '')));
}

function extractMarkdownTables(markdown, context = null) {
    const lines = normalizeOCRMarkdown(markdown || '', context).split('\n');
    const tables = [];
    let inFence = false;
    for (let index = 0; index < lines.length - 1; index += 1) {
        if (/^\s*(```|~~~)/.test(lines[index])) {
            inFence = !inFence;
            continue;
        }
        if (inFence || !lines[index].includes('|') || !isMarkdownTableSeparator(lines[index + 1])) continue;
        const header = splitMarkdownTableRow(lines[index]);
        if (header.length < 2) continue;
        const rows = [header];
        index += 2;
        while (index < lines.length && lines[index].includes('|') && !/^\s*(```|~~~)/.test(lines[index])) {
            const row = splitMarkdownTableRow(lines[index]);
            if (row.length < 2) break;
            while (row.length < header.length) row.push('');
            rows.push(row.slice(0, header.length));
            index += 1;
        }
        index -= 1;
        tables.push(rows);
    }
    return tables;
}

function cachedExtractMarkdownTables(markdown, context = null) {
    const source = normalizeOCRMarkdown(markdown || '', context);
    if (source === cachedMarkdownTableSource) return cachedMarkdownTables;
    cachedMarkdownTableSource = source;
    cachedMarkdownTables = extractMarkdownTables(source, context);
    return cachedMarkdownTables;
}

function markdownTableToCsv(rows) {
    return rows.map((row) => row.map((cell) => {
        let value = String(cell ?? '').replace(/<br\s*\/?>/gi, '\n');
        if (/^[=+\-@]/.test(value)) value = `'${value}`;
        return `"${value.replace(/"/g, '""')}"`;
    }).join(',')).join('\r\n');
}

async function downloadActiveTaskTablesAsCsv() {
    const task = getActiveTask();
    if (!task) return;
    const tables = cachedExtractMarkdownTables(visibleTaskMarkdown(task), task);
    if (tables.length === 0) return;
    if (tables.length === 1) {
        const csv = `\ufeff${markdownTableToCsv(tables[0])}`;
        downloadBlob(new Blob([csv], { type: 'text/csv;charset=utf-8' }), safeDownloadName(task.name, 'csv'));
        return;
    }
    const zip = new JSZip();
    tables.forEach((table, index) => {
        zip.file(`table-${index + 1}.csv`, `\ufeff${markdownTableToCsv(table)}`);
    });
    const blob = await zip.generateAsync({ type: 'blob', compression: 'DEFLATE', compressionOptions: { level: 6 } });
    downloadBlob(blob, safeDownloadName(task.name, 'tables.zip'));
}

async function clearHistory() {
    if (historyMutationsLocked()) {
        alert(t('当前正在解析或切换模型，完成后再清空历史。'));
        return;
    }
    if (!confirm(t('确认清空所有本地任务历史吗？'))) return;
    try {
        await deleteAllTasks();
    } catch (error) {
        console.error(error);
        alert(error.message || t('清空失败，请稍后重试。'));
        return;
    }
    tasks = [];
    activeTaskId = null;
    resetWorkbench();
}

function resetWorkbench() {
    renderTaskList();
    sourceRenderToken += 1;
    currentPdf = null;
    els.sourceTitle.textContent = t('等待上传文件');
    els.sourceMeta.textContent = t('PDF、图片、Office 文档');
    els.pdfControls.classList.add('hidden');
    els.sourceViewer.innerHTML = emptyDropZoneHtml();
    els.dropZone = document.getElementById('drop-zone');
    els.browseBtn = document.getElementById('browse-btn');
    els.browseBtn.addEventListener('click', () => els.fileInput.click());
    renderResultPane(null);
    updateActiveModelDisplay(null);
    updateActionState(null);
}

function changePdfPage(delta) {
    if (!currentPdf) return;
    currentPage = Math.min(Math.max(currentPage + delta, 1), currentPdf.numPages);
    resetSplitHorizontalScroll();
    scrollPdfPageIntoView(currentPage, 'smooth');
    syncPPOCRVisualScrollFromSource();
    updatePdfControls();
}

async function changeZoom(delta) {
    if (!currentPdf) return;
    const scrollAnchor = captureSourceScrollAnchor();
    const minimumZoom = Math.min(0.1, currentZoom, getDefaultPdfZoom());
    currentZoom = Math.min(2.2, Math.max(minimumZoom, roundPdfZoom(currentZoom + delta)));
    await renderPdfDocument(++sourceRenderToken, scrollAnchor);
    const task = getActiveTask();
    if (task && activeResultView === 'markdown') {
        if (isPPOCRVisualTask(task)) {
            invalidatePPOCRVisualRender();
        }
        renderResultPane(task);
        queueSyncedScrollRestore(scrollAnchor);
    }
}

async function resetZoom() {
    if (!currentPdf) return;
    const scrollAnchor = resetAnchorHorizontal(captureSourceScrollAnchor());
    currentZoom = getDefaultPdfZoom();
    await renderPdfDocument(++sourceRenderToken, scrollAnchor);
    const task = getActiveTask();
    if (task && activeResultView === 'markdown') {
        if (isPPOCRVisualTask(task)) {
            invalidatePPOCRVisualRender();
        }
        renderResultPane(task);
        queueSyncedScrollRestore(scrollAnchor);
    }
}

function scrollPdfPageIntoView(pageNumber, behavior = 'smooth') {
    const page = sourcePageSurface(pageNumber)?.container;
    if (!page) return;
    const top = Number(pageNumber) <= 1 ? 0 : page.offsetTop - els.sourceViewer.offsetTop - 12;
    els.sourceViewer.scrollTo({ top: Math.max(top, 0), behavior });
}

function handleSourceViewerScroll() {
    updateCurrentPageFromScroll();
    const task = getActiveTask();
    if (shouldSyncPPOCRVisualScroll(task)) {
        scheduleSourceToPPOCRScrollSync();
    } else if (isUnlimitedOCRTask(task)) {
        scheduleLayoutResultScrollSync();
    }
}

function updateCurrentPageFromScroll() {
    if (!currentPdf) return;
    const pages = Array.from(els.sourceViewer.querySelectorAll('.pdf-page-wrap'));
    if (!pages.length) return;

    const viewerTop = els.sourceViewer.getBoundingClientRect().top;
    let nearestPage = currentPage;
    let nearestDistance = Infinity;

    pages.forEach((page) => {
        const distance = Math.abs(page.getBoundingClientRect().top - viewerTop - 16);
        if (distance < nearestDistance) {
            nearestDistance = distance;
            nearestPage = Number(page.dataset.page);
        }
    });

    if (nearestPage !== currentPage) {
        currentPage = nearestPage;
        updatePdfControls();
    }
}

function updatePdfControls() {
    if (!currentPdf) return;
    els.pageIndicator.textContent = `${currentPage} / ${currentPdf.numPages}`;
    els.prevPageBtn.disabled = currentPage <= 1;
    els.nextPageBtn.disabled = currentPage >= currentPdf.numPages;
    if (els.resetZoomBtn) {
        els.resetZoomBtn.disabled = Math.abs(currentZoom - getDefaultPdfZoom()) < 0.01;
    }
}

function getDefaultPdfZoom() {
    const viewer = els.sourceViewer;
    if (!viewer) return DEFAULT_PDF_ZOOM;
    const styles = getComputedStyle(viewer);
    const horizontalPadding = (Number.parseFloat(styles.paddingLeft) || 0)
        + (Number.parseFloat(styles.paddingRight) || 0);
    const availableWidth = Math.max(0, viewer.clientWidth - horizontalPadding - PDF_FIT_WIDTH_GUTTER);
    if (!availableWidth || !pdfDefaultPageWidth) return DEFAULT_PDF_ZOOM;
    const fitZoom = availableWidth / pdfDefaultPageWidth;
    return Math.min(MAX_DEFAULT_PDF_ZOOM, fitZoom);
}

function roundPdfZoom(value) {
    return Math.round(value * 100) / 100;
}

function captureSourceScrollAnchor() {
    const page = getActiveSourcePage();
    if (!page) {
        return {
            pageNumber: currentPage,
            progress: 0,
            xRatio: horizontalScrollRatio(els.sourceViewer)
        };
    }

    const pageNumber = Number(page.dataset.page || currentPage);
    const pageTop = sourcePageTop(page);
    const scrollable = Math.max(1, page.offsetHeight - els.sourceViewer.clientHeight);
    return {
        pageNumber,
        progress: Math.min(Math.max((els.sourceViewer.scrollTop - pageTop) / scrollable, 0), 1),
        xRatio: horizontalScrollRatio(els.sourceViewer)
    };
}

function restoreSourceScrollAnchor(anchor, behavior = 'auto') {
    if (!anchor) return;
    const page = els.sourceViewer.querySelector(`.pdf-page-wrap[data-page="${anchor.pageNumber}"]`);
    if (!page) return;
    const scrollable = Math.max(0, page.offsetHeight - els.sourceViewer.clientHeight);
    const targetTop = sourcePageTop(page) + (anchor.progress || 0) * scrollable;
    els.sourceViewer.scrollTo({
        top: Math.max(targetTop, 0),
        left: horizontalScrollTarget(els.sourceViewer, anchor.xRatio || 0),
        behavior
    });
    currentPage = Number(anchor.pageNumber || currentPage);
    updatePdfControls();
}

function queueSyncedScrollRestore(anchor) {
    window.setTimeout(() => {
        restoreSourceScrollAnchor(anchor, 'auto');
        syncPPOCRVisualScrollFromSource();
        syncLinkedLayoutScrollFromSource();
    }, 120);
    window.setTimeout(() => {
        restoreSourceScrollAnchor(anchor, 'auto');
        syncPPOCRVisualScrollFromSource();
        syncLinkedLayoutScrollFromSource();
    }, 360);
}

function getActiveSourcePage() {
    const pages = Array.from(els.sourceViewer.querySelectorAll('.pdf-page-wrap'));
    if (!pages.length) return null;

    const viewerTop = els.sourceViewer.getBoundingClientRect().top;
    let nearestPage = pages[0];
    let nearestDistance = Infinity;
    pages.forEach((page) => {
        const distance = Math.abs(page.getBoundingClientRect().top - viewerTop - 16);
        if (distance < nearestDistance) {
            nearestDistance = distance;
            nearestPage = page;
        }
    });
    return nearestPage;
}

function sourcePageTop(page) {
    if (!page) return 0;
    const pageNumber = Number(page.dataset.page || 1);
    return pageNumber <= 1 ? 0 : page.offsetTop - els.sourceViewer.offsetTop - 12;
}

function horizontalScrollRatio(container) {
    const maxScroll = Math.max(0, container.scrollWidth - container.clientWidth);
    return maxScroll ? Math.min(Math.max(container.scrollLeft / maxScroll, 0), 1) : 0;
}

function horizontalScrollTarget(container, ratio) {
    const maxScroll = Math.max(0, container.scrollWidth - container.clientWidth);
    return maxScroll * Math.min(Math.max(ratio, 0), 1);
}

function resetAnchorHorizontal(anchor) {
    if (!anchor) return anchor;
    return {
        ...anchor,
        xRatio: 0
    };
}

function resetSplitHorizontalScroll() {
    if (!els.sourceViewer || !els.markdownView) return;
    withSplitScrollLock(() => {
        els.sourceViewer.scrollLeft = 0;
        els.markdownView.scrollLeft = 0;
    });
}

function withSplitScrollLock(callback) {
    splitScrollSyncLocked = true;
    try {
        callback();
    } finally {
        requestAnimationFrame(() => {
            splitScrollSyncLocked = false;
        });
    }
}

function scheduleSourceToPPOCRScrollSync() {
    if (splitScrollSyncLocked || sourceScrollSyncFrame) return;
    sourceScrollSyncFrame = requestAnimationFrame(() => {
        sourceScrollSyncFrame = 0;
        syncPPOCRVisualScrollFromSource();
    });
}

async function renderPDFPageDataUrl(pdf, pageNumber, scale) {
    const page = await pdf.getPage(pageNumber);
    const viewport = page.getViewport({ scale });
    const canvas = document.createElement('canvas');
    const context = canvas.getContext('2d');
    canvas.width = viewport.width;
    canvas.height = viewport.height;
    await page.render({ canvasContext: context, viewport }).promise;
    return canvas.toDataURL('image/jpeg', 0.78);
}

async function createPDFBatchBlob(sourcePdf, startPage, endPage) {
    return new Blob([await createPDFBatchBytes(sourcePdf, startPage, endPage)], { type: 'application/pdf' });
}

async function createPDFBatchBytes(sourcePdf, startPage, endPage) {
    const batchPdf = await PDFLib.PDFDocument.create();
    const pageIndices = [];
    for (let i = startPage - 1; i <= endPage - 1; i++) {
        pageIndices.push(i);
    }
    const copiedPages = await batchPdf.copyPages(sourcePdf, pageIndices);
    copiedPages.forEach((page) => batchPdf.addPage(page));
    return batchPdf.save();
}

async function ensureBatchPayload(task, batch) {
    if (batch.payloadBlob || batch.payloadDataUrl) return;
    if (batch.fileType === 1) {
        batch.payloadBlob = await getTaskSourceBlob(task, task.mimeType || 'image/jpeg');
        return;
    }

    if (batch.fileType !== 0) {
        throw new Error(t('无法重建当前批次的解析 payload'));
    }
    if (!(task.sourceDataUrl || task.sourceUrl)) {
        throw new Error(t('缺少源 PDF，无法继续解析'));
    }
    if ((task.pageCount || 1) === 1) {
        batch.payloadBlob = await getTaskSourceBlob(task, 'application/pdf');
        return;
    }

    if (task.sourceUrl && !task.sourceDataUrl) {
        batch.payloadBlob = await fetchPdfBatchBlob(task, batch.startPage, batch.endPage);
        return;
    }

    let sourcePdf = sourcePdfCache.get(task.id);
    if (!sourcePdf) {
        sourcePdf = await PDFLib.PDFDocument.load(await getTaskSourceBytes(task));
        sourcePdfCache.set(task.id, sourcePdf);
    }
    batch.payloadBlob = await createPDFBatchBlob(sourcePdf, batch.startPage, batch.endPage);
}

function releaseBatchPayload(batch) {
    delete batch.payloadBlob;
    delete batch.payloadDataUrl;
}

async function fetchPdfBatchBlob(task, startPage, endPage) {
    const url = `${API_BASE}/tasks/${encodeURIComponent(task.id)}/source/pages?start_page=${startPage}&end_page=${endPage}`;
    const response = await apiFetch(url);
    if (!response.ok) {
        throw new Error(t('读取 PDF 分页失败：{detail}', { detail: await responseErrorText(response) }));
    }
    return response.blob();
}

async function getTaskSourceBytes(task) {
    if (sourceBytesCache.has(task.id)) {
        return sourceBytesCache.get(task.id);
    }
    if (task.sourceDataUrl) {
        const bytes = dataUrlToUint8Array(task.sourceDataUrl);
        sourceBytesCache.set(task.id, bytes);
        return bytes;
    }
    if (!task.sourceUrl) {
        throw new Error(t('缺少源文件，无法继续解析'));
    }
    const response = await apiFetch(task.sourceUrl);
    if (!response.ok) {
        throw new Error(t('读取源文件失败：{detail}', { detail: await responseErrorText(response) }));
    }
    const bytes = new Uint8Array(await response.arrayBuffer());
    sourceBytesCache.set(task.id, bytes);
    return bytes;
}

async function getTaskSourceBlob(task, mimeType) {
    if (task.sourceDataUrl) {
        return dataUrlToBlob(task.sourceDataUrl);
    }
    if (!task.sourceUrl) {
        throw new Error(t('缺少源文件，无法继续解析'));
    }
    const response = await apiFetch(task.sourceUrl);
    if (!response.ok) {
        throw new Error(t('读取源文件失败：{detail}', { detail: await responseErrorText(response) }));
    }
    const blob = await response.blob();
    if (mimeType && blob.type !== mimeType) {
        return new Blob([blob], { type: mimeType });
    }
    return blob;
}

const unlimitedOCRDetPattern = /<\|det\|>\s*([A-Za-z_][\w-]*)\s*(\[[^\]]*\])?\s*<\|\/det\|>(?:\s*<LEVEL(\d+)>)?/g;
const unlimitedOCRCaptionLabels = new Set(['image_caption', 'figure_caption', 'table_caption']);
const unlimitedOCRTitleLabels = new Set(['title', 'section_title']);

function normalizeMarkdownNewlines(markdown) {
    return String(markdown)
        .replace(/\r\n/g, '\n')
        .replace(/\r/g, '\n');
}

function compactMarkdownBlock(text) {
    return normalizeMarkdownNewlines(text)
        .replace(/^\n+|\n+$/g, '');
}

function formatUnlimitedOCRBlock(label, content, seenTitle, headingLevel = null) {
    const normalizedLabel = String(label || '').toLowerCase().trim().replace(/^(?:cross_|append_)+/, '');
    const text = compactMarkdownBlock(content);
    if (!text.trim()) {
        return { block: '', seenTitle };
    }
    if (unlimitedOCRTitleLabels.has(normalizedLabel)) {
        if (text.trimStart().startsWith('#')) return { block: text, seenTitle: true };
        const depth = headingLevel ? Math.min(6, Math.max(1, Number(headingLevel))) : (seenTitle ? 2 : 1);
        return { block: `${'#'.repeat(depth)} ${text.trim()}`, seenTitle: true };
    }
    if (unlimitedOCRCaptionLabels.has(normalizedLabel)) {
        return { block: text, seenTitle };
    }
    if (['formula', 'display_formula', 'equation', 'equation_block'].includes(normalizedLabel)) {
        if (/^(?:\$|\\\(|\\\[)/.test(text.trimStart())) return { block: text, seenTitle };
        return { block: `$$\n${text}\n$$`, seenTitle };
    }
    return { block: text, seenTitle };
}

function cleanUnlimitedOCRMarkdown(markdown) {
    const text = normalizeMarkdownNewlines(markdown);
    if (!text.includes('<|det|>')) return compactMarkdownBlock(text);

    const matches = Array.from(text.matchAll(unlimitedOCRDetPattern));
    unlimitedOCRDetPattern.lastIndex = 0;
    if (!matches.length) {
        return compactMarkdownBlock(text.replace(/<\|\/?det\|>/g, ''));
    }

    const blocks = [];
    const prefix = compactMarkdownBlock(text.slice(0, matches[0].index));
    if (prefix) blocks.push(prefix);

    let seenTitle = false;
    matches.forEach((match, index) => {
        const nextStart = matches[index + 1]?.index ?? text.length;
        const formatted = formatUnlimitedOCRBlock(match[1], text.slice(match.index + match[0].length, nextStart), seenTitle, match[3]);
        seenTitle = formatted.seenTitle;
        if (formatted.block) blocks.push(formatted.block);
    });

    return compactMarkdownBlock(blocks.join('\n\n'));
}

function normalizeOCRMarkdown(markdown, context = null) {
    const normalized = normalizeMarkdownNewlines(markdown);
    const parser = context?.parser || context?.modelId || context?.ocrResults?.find(page => page?.parser)?.parser;
    const unlimited = context == null || parser === UNLIMITED_OCR_MODEL_ID;
    return unlimited && normalized.includes('<|det|>') ? cleanUnlimitedOCRMarkdown(normalized) : normalized;
}

function escapeHtml(value) {
    return String(value)
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&#39;');
}

function renderMarkdownHtml(markdown) {
    if (!window.DOMPurify || typeof window.DOMPurify.sanitize !== 'function') {
        return `<pre class="sanitizer-unavailable">${escapeHtml(markdown)}</pre>`;
    }
    const { text, math } = stashMathSegments(markdown);
    let html = marked.parse(text);
    math.forEach((value, index) => {
        html = html.split(mathToken(index)).join(escapeHtml(value));
    });
    return DOMPurify.sanitize(html);
}

function stashMathSegments(markdown) {
    const math = [];
    const store = (value) => {
        const token = mathToken(math.length);
        math.push(value);
        return token;
    };
    let text = markdown.replace(/\$\$[\s\S]*?\$\$/g, store);
    text = text.replace(/\\\[[\s\S]*?\\\]/g, store);
    text = text.replace(/\\\([\s\S]*?\\\)/g, store);
    text = text.replace(/\$([^$\n]|\\.)+?\$/g, store);
    return { text, math };
}

function mathToken(index) {
    return `PANDOCRMATHTOKEN${index}X`;
}

function prepareMarkdownForRender(markdown, context = null) {
    return normalizeOCRMarkdown(markdown, context);
}

function renderMathWhenReady(container, retries = 20) {
    if (!window.renderMathInElement) {
        if (retries > 0) setTimeout(() => renderMathWhenReady(container, retries - 1), 150);
        return;
    }
    renderMathInElement(container, {
        delimiters: [
            { left: '$$', right: '$$', display: true },
            { left: '\\[', right: '\\]', display: true },
            { left: '\\(', right: '\\)', display: false },
            { left: '$', right: '$', display: false }
        ],
        ignoredTags: ['script', 'noscript', 'style', 'textarea', 'pre', 'code', 'option'],
        throwOnError: false,
        strict: false
    });
}

function renderOfficialLayoutResult(task) {
    const blocks = collectOfficialRenderBlocks(task);
    if (!blocks.length) return { rendered: false, changed: false, mathRoots: [] };

    const context = officialLayoutRenderContext(task);
    const expectedKeys = blocks.map(officialLayoutBlockKey);
    const children = Array.from(els.markdownView.children);
    const existingBlocks = children.filter((element) => element.classList.contains('official-layout-block'));
    const hasOnlyOfficialBlocks = children.length === existingBlocks.length;
    const existingKeys = existingBlocks.map((element) => element.dataset.blockKey || '');
    const canAppend = hasOnlyOfficialBlocks
        && renderedOfficialLayoutContext === context
        && existingKeys.length <= expectedKeys.length
        && existingKeys.every((key, index) => key === expectedKeys[index]);

    const appendedElements = [];
    const fullRebuild = !canAppend;
    if (fullRebuild) {
        clearSourceHighlight();
        clearSourceHotspots();
        linkedLayoutEntries = [];
        els.markdownView.replaceChildren();
        renderedOfficialLayoutContext = context;
    }

    const startIndex = canAppend ? existingKeys.length : 0;
    if (startIndex === expectedKeys.length) {
        return { rendered: true, changed: false, mathRoots: [] };
    }

    const fragment = document.createDocumentFragment();
    blocks.slice(startIndex).forEach((block, offset) => {
        const blockIndex = startIndex + offset;
        const element = createOfficialLayoutBlockElement(block, expectedKeys[blockIndex], task);
        appendedElements.push(element);
        fragment.appendChild(element);
    });
    els.markdownView.appendChild(fragment);
    renderedOfficialLayoutContext = context;

    return {
        rendered: true,
        changed: true,
        mathRoots: fullRebuild ? [els.markdownView] : appendedElements
    };
}

function createOfficialLayoutBlockElement(block, blockKey, task) {
    const element = document.createElement('section');
    element.className = 'layout-linked-block official-layout-block';
    element.dataset.blockKey = blockKey;
    element.dataset.layoutLabel = layoutLabelText(block.label, block);
    element.dataset.page = String(block.page);
    element.dataset.blockIndex = String(block.blockIndex);

    const content = rewriteBlockImageSources(block.content || fallbackBlockContent(block), block.pageResult, task);
    element.innerHTML = renderMarkdownHtml(content);

    addSourceHotspot(block, element);
    block.continuations?.forEach(part => addSourceHotspot(part, element));
    registerLinkedLayoutBlock(element, block);
    bindLinkedBlockEvents(element, block);
    return element;
}

function officialLayoutRenderContext(task) {
    return [
        task?.id || '',
        sourceRenderToken,
        currentZoom,
        currentLanguage,
        els.ignoreNumberSwitch.checked,
        els.ignoreHeaderSwitch.checked,
        els.ignoreFooterSwitch.checked,
        Boolean(els.ignoreFootnoteSwitch?.checked),
        Boolean(els.ignoreAsideSwitch?.checked)
    ].join(':');
}

function officialLayoutBlockKey(block) {
    return [
        block.page,
        block.blockIndex,
        String(block.label || '').toLowerCase(),
        Array.isArray(block.bbox) ? block.bbox.join(',') : '',
        shortHash(block.content || fallbackBlockContent(block)),
        block.continuations?.map(part => officialLayoutBlockKey(part)).join(';')
    ].join(':');
}

function shortHash(value) {
    const text = String(value || '');
    let hash = 5381;
    for (let index = 0; index < text.length; index += 1) {
        hash = ((hash << 5) + hash) ^ text.charCodeAt(index);
    }
    return (hash >>> 0).toString(36);
}

function isUnlimitedOCRResult(pageResult, pruned = null) {
    return String(pageResult?.parser || pruned?.parser || '').toLowerCase() === UNLIMITED_OCR_MODEL_ID;
}

function isHPDParsingResult(pageResult, pruned = null) {
    return String(pageResult?.parser || pruned?.parser || '').toLowerCase() === HPD_PARSING_MODEL_ID;
}

function looksLikeUnlimitedOCRNormalizedBox(bbox, pageWidth, pageHeight) {
    if (!Array.isArray(bbox) || bbox.length < 4) return false;
    if (Math.round(Number(pageWidth)) !== 1024 || Math.round(Number(pageHeight)) !== 1024) return false;
    const coords = bbox.map(Number).slice(0, 4);
    if (!coords.every(Number.isFinite)) return false;
    return Math.max(...coords.map(Math.abs)) <= UNLIMITED_OCR_COORDINATE_SIZE + 0.5;
}

function looksLikeHPDParsingNormalizedBox(bbox) {
    if (!Array.isArray(bbox) || bbox.length < 4) return false;
    const coords = bbox.map(Number).slice(0, 4);
    if (!coords.every(Number.isFinite)) return false;
    return Math.max(...coords.map(Math.abs)) <= HPD_PARSING_COORDINATE_SIZE + 0.5;
}

function layoutCoordinateBoundsForBlock(pageResult, pruned, bbox) {
    const rawPageWidth = Number(pruned?.width);
    const rawPageHeight = Number(pruned?.height);
    if (!rawPageWidth || !rawPageHeight) return null;

    // HPD-Parsing reports boxes in a fixed 0-1000 space, independently of
    // the page raster dimensions used for inference.
    if (isHPDParsingResult(pageResult, pruned)
        && looksLikeHPDParsingNormalizedBox(bbox)) {
        return {
            pageWidth: HPD_PARSING_COORDINATE_SIZE,
            pageHeight: HPD_PARSING_COORDINATE_SIZE
        };
    }

    if (isUnlimitedOCRResult(pageResult, pruned)
        && looksLikeUnlimitedOCRNormalizedBox(bbox, rawPageWidth, rawPageHeight)) {
        return {
            pageWidth: UNLIMITED_OCR_COORDINATE_SIZE,
            pageHeight: UNLIMITED_OCR_COORDINATE_SIZE
        };
    }

    return { pageWidth: rawPageWidth, pageHeight: rawPageHeight };
}

function unlimitedOCRSourceBoundsForBox(bbox, pageWidth, pageHeight) {
    const rawPageWidth = Number(pageWidth || UNLIMITED_OCR_COORDINATE_SIZE);
    const rawPageHeight = Number(pageHeight || UNLIMITED_OCR_COORDINATE_SIZE);
    if (looksLikeUnlimitedOCRNormalizedBox(bbox, rawPageWidth, rawPageHeight)) {
        return {
            pageWidth: UNLIMITED_OCR_COORDINATE_SIZE,
            pageHeight: UNLIMITED_OCR_COORDINATE_SIZE
        };
    }
    return { pageWidth: rawPageWidth, pageHeight: rawPageHeight };
}

function collectOfficialRenderBlocks(task) {
    const blocks = [];
    const mergedTables = new Map();
    if (!Array.isArray(task?.ocrResults)) return blocks;

    task.ocrResults.forEach((pageResult, pageIndex) => {
        const pruned = pageResult?.prunedResult || pageResult;
        const sourceOrdered = pageResult?.sourceOrder?.method === 'pdf-native' && Array.isArray(pageResult.sourceOrderBlocks);
        const parsingBlocks = sourceOrdered ? pageResult.sourceOrderBlocks
            : Array.isArray(pageResult?.sourceFigureBlocks) ? pageResult.sourceFigureBlocks
            : (Array.isArray(pruned?.parsing_res_list) ? pruned.parsing_res_list : []);

        parsingBlocks.forEach((sourceBlock, blockIndex) => {
            const bbox = sourceBlock.block_bbox || sourceBlock.coordinate || sourceBlock.bbox || boxFromPoly(sourceBlock.block_quad);
            const label = sourceBlock.block_label || sourceBlock.label || sourceBlock.category || '';
            const content = sourceBlock.block_content ?? sourceBlock.text ?? sourceBlock.content ?? '';
            if (!Array.isArray(bbox) || bbox.length < 4) return;
            const bounds = layoutCoordinateBoundsForBlock(pageResult, pruned, bbox);
            if (!bounds) return;
            if (isIgnoredLayoutLabel(label)) return;
            if (!String(content || '').trim() && !isVisualLayoutLabel(label)) return;

            const block = {
                page: Number(pageResult?.sourcePage || pageResult?.page_index || pageIndex + 1),
                blockIndex,
                label,
                parser: pageResult?.parser || pruned?.parser || task?.modelId || '',
                bbox,
                quad: sourceBlock.block_quad,
                pageWidth: bounds.pageWidth,
                pageHeight: bounds.pageHeight,
                content: String(content || ''),
                pageResult,
                sourceBlock
            };
            // PaddleX retains empty continuation boxes after a table merge. Group IDs
            // restart at zero in each request, so only link to a confirmed batch owner.
            const group = sourceBlock.global_group_id;
            if (label === 'table' && Array.isArray(pageResult.sourceTextBlocks)
                    && pageResult.batchId && Number.isInteger(group) && group >= 0) {
                const key = JSON.stringify([pageResult.batchId, group]);
                const owner = mergedTables.get(key);
                if (sourceBlock.global_block_id === group && block.content.trim()) {
                    mergedTables.set(key, block);
                } else if (owner && owner.page < block.page && sourceBlock.global_block_id > group && !block.content.trim()) {
                    (owner.continuations ??= []).push(block);
                    return;
                }
            }
            blocks.push(block);
        });
    });

    return blocks;
}

function isIgnoredLayoutLabel(label) {
    const normalized = String(label || '').toLowerCase();
    const ignored = new Set();
    if (els.ignoreFootnoteSwitch?.checked) ignored.add('footnote');
    if (els.ignoreAsideSwitch?.checked) ignored.add('aside_text');
    if (els.ignoreNumberSwitch.checked) {
        ignored.add('number');
        ignored.add('page_number');
        ignored.add('page_num');
    }
    if (els.ignoreHeaderSwitch.checked) {
        ignored.add('header');
        ignored.add('header_image');
    }
    if (els.ignoreFooterSwitch.checked) {
        ignored.add('footer');
        ignored.add('footer_image');
    }
    return ignored.has(normalized);
}

function isVisualLayoutLabel(label) {
    return ['image', 'chart', 'table', 'algorithm', 'header_image', 'footer_image', 'seal', 'char', 'figure', 'picture', 'img'].includes(String(label || '').toLowerCase());
}

function fallbackBlockContent(block) {
    const label = layoutLabelText(block.label, block);
    return label ? `<div class="layout-block-placeholder">${escapeHtml(label)}</div>` : '';
}

function rewriteBlockImageSources(content, pageResult, task) {
    let output = normalizeOCRMarkdown(String(content || ''), pageResult?.parser ? pageResult : task);
    const imageMaps = [
        pageResult?.markdown?.images,
        pageResult?.prunedResult?.markdown?.images,
        task?.images
    ];

    imageMaps.forEach((images) => {
        if (!images || typeof images !== 'object') return;
        const paths = new Map();
        Object.entries(images).forEach(([path, value]) => {
            if (!path || value == null) return;
            paths.set(path, imageValueToSrc(value));
        });
        output = rewriteImageReferences(output, paths);
    });

    return output;
}

function imageValueToSrc(value) {
    const text = String(value || '');
    if (/^(https?:|data:|blob:)/i.test(text)) return text;
    if (/^ocr_images\//i.test(text)) return text;
    return `data:image/jpeg;base64,${text}`;
}

function bindLinkedBlockEvents(element, block) {
    const isOwnEvent = event => !event.target?.closest || event.target.closest('.layout-linked-block') === element;
    const preview = event => { if (isOwnEvent(event)) activateLinkedBlock(element, block); };
    const locate = event => { if (isOwnEvent(event)) activateLinkedBlock(element, block, { scrollSource: true }); };
    const deactivate = () => deactivateLinkedBlocks();
    element.addEventListener('mouseenter', preview);
    element.addEventListener('mouseover', preview);
    element.addEventListener('pointerenter', preview);
    element.addEventListener('focusin', preview);
    element.addEventListener('click', locate);
    element.addEventListener('mouseleave', deactivate);
    element.addEventListener('pointerleave', deactivate);
    element.addEventListener('focusout', deactivate);
}

function compactPdfMatchText(value) {
    return String(value || '').normalize('NFKC').toLowerCase().replace(/[^\p{L}\p{N}]/gu, '');
}

function buildPdfTextIndex(content, viewport) {
    const entries = [];
    let text = '';
    for (const item of content?.items || []) {
        const normalized = compactPdfMatchText(item.str);
        if (!normalized || !Array.isArray(item.transform) || !viewport?.width || !viewport.height) continue;
        const [a,b,c,d,e,f] = viewport.transform;
        const [m,n,p,q,x,y] = item.transform;
        const tx = [a*m+c*n, b*m+d*n, a*p+c*q, b*p+d*q, a*x+c*y+e, b*x+d*y+f];
        const height = Math.hypot(tx[2], tx[3]);
        const style = content.styles?.[item.fontName] || {};
        const angle = Math.atan2(tx[1], tx[0]) + (style.vertical ? Math.PI/2 : 0);
        const ascent = height * (style.ascent ?? (style.descent != null ? 1+style.descent : 0.8));
        const width = Number(item.width || 0) * Number(viewport.scale || 1);
        const left = tx[4] + Math.sin(angle)*ascent;
        const top = tx[5] - Math.cos(angle)*ascent;
        const points = [[left,top], [left+Math.cos(angle)*width,top+Math.sin(angle)*width],
            [left-Math.sin(angle)*height,top+Math.cos(angle)*height],
            [left+Math.cos(angle)*width-Math.sin(angle)*height,top+Math.sin(angle)*width+Math.cos(angle)*height]];
        const bbox = [Math.min(...points.map(point=>point[0]))/viewport.width*1000,
            Math.min(...points.map(point=>point[1]))/viewport.height*1000,
            Math.max(...points.map(point=>point[0]))/viewport.width*1000,
            Math.max(...points.map(point=>point[1]))/viewport.height*1000];
        if (!bbox.every(Number.isFinite) || bbox[0]>=bbox[2] || bbox[1]>=bbox[3]) continue;
        entries.push({start:text.length,end:text.length+normalized.length,bbox});
        text += normalized;
    }
    return {text, entries};
}

function findPdfSourceTextBlock(text, hint, cursors) {
    const indexes = currentPdf && pdfSourceTextIndexes.get(currentPdf);
    const query = compactPdfMatchText(text);
    if (!indexes || query.length < 4) return null;
    const pages = hint?.page ? [hint.page] : [...indexes.keys()];
    const fragments = String(text || '').split(/\$[^$]*\$|\\\([\s\S]*?\\\)/g)
        .map(compactPdfMatchText).filter(fragment=>fragment.length>=16 && fragment!==query);
    for (const page of pages) {
        const index = indexes.get(page);
        const matched = [query,...fragments].map(candidate=>({candidate,start:index?.text.indexOf(candidate,cursors.get(page)||0)??-1}))
            .find(match=>match.start>=0);
        if (!matched) continue;
        const {start,candidate} = matched;
        const end = start+candidate.length;
        const hits = index.entries.filter(entry=>entry.end>start && entry.start<end);
        if (!hits.length) continue;
        cursors.set(page,end);
        return {page,pageWidth:1000,pageHeight:1000,
            bbox:[Math.min(...hits.map(hit=>hit.bbox[0])),Math.min(...hits.map(hit=>hit.bbox[1])),
                Math.max(...hits.map(hit=>hit.bbox[2])),Math.max(...hits.map(hit=>hit.bbox[3]))]};
    }
    return null;
}

function linkMarkdownToSourceBlocks(task) {
    clearSourceHighlight();
    clearSourceHotspots();
    linkedLayoutEntries = [];
    if (!task?.ocrResults?.length) return;

    const blocks = collectLayoutBlocks(task);
    if (!blocks.length) return;

    const elements = collectMarkdownBlockElements(els.markdownView);
    const nativeCursors = new Map();
    const nativeIndexes = isOvisOCR3Task(task) && currentPdf ? pdfSourceTextIndexes.get(currentPdf) : null;
    const pageTextLengths = new Map();
    for (const block of blocks) {
        if (!['image','chart','table'].includes(block.label)) {
            pageTextLengths.set(block.page,(pageTextLengths.get(block.page)||0)+compactPdfMatchText(block.text).length);
        }
    }
    let cursor = 0;
    const usedVisualBlocks = new Set();

    elements.forEach((element) => {
        const isImageBlock = isMarkdownImageBlock(element);
        const text = normalizeMatchText(element.innerText || element.textContent || '');
        if (!isImageBlock && text.length < 2) return;

        let match = isImageBlock
            ? findVisualLayoutBlock(element, blocks, usedVisualBlocks)
            : isAlgorithmText(element.innerText || element.textContent || '')
                ? findNextLayoutBlockByLabel(blocks, cursor, ['algorithm'])
            : isFigureTitleText(element.innerText || element.textContent || '')
                ? findNextLayoutBlockByLabel(blocks, cursor, ['figure_title'])
            : findBestLayoutBlock(text, blocks, cursor);
        const hint = match?.block || blocks[cursor];
        const nativeIndex = nativeIndexes?.get(hint?.page || 1);
        const authoritativeText = nativeIndex?.text.length >= Math.min(200,(pageTextLengths.get(hint?.page||1)||0)*0.4);
        if (!isImageBlock && element.tagName !== 'TABLE' && nativeIndex?.text && authoritativeText && !match?.block.sourceOrderVerified) {
            const native = findPdfSourceTextBlock(element.innerText || element.textContent, hint, nativeCursors);
            // Never present a guessed model box as a verified source-text location.
            if (!native) return;
            match = {index:match?.index ?? cursor,block:{label:'text',...match?.block,...native}};
        }
        if (!match) return;
        if (isImageBlock) usedVisualBlocks.add(match.index);

        cursor = Math.max(cursor, match.index);
        element.classList.add('layout-linked-block');
        element.dataset.layoutLabel = layoutLabelText(match.block.label, match.block);
        registerLinkedLayoutBlock(element, match.block);
        addSourceHotspot(match.block, element);
        bindLinkedBlockEvents(element, match.block);
    });
}

function collectLayoutBlocks(task) {
    const blocks = [];
    task.ocrResults.forEach((pageResult, pageIndex) => {
        const pruned = pageResult?.prunedResult || pageResult;
        const sourceOrdered = pageResult?.sourceOrder?.method === 'pdf-native' && Array.isArray(pageResult.sourceOrderBlocks);
        const parsingBlocks = sourceOrdered ? pageResult.sourceOrderBlocks
            : Array.isArray(pageResult?.sourceFigureBlocks) ? pageResult.sourceFigureBlocks
            : (Array.isArray(pruned?.parsing_res_list) ? pruned.parsing_res_list : []);
        const pageNumber = Number(pageResult?.sourcePage || pruned?.sourcePage || pageResult?.page_index || pageIndex + 1);

        parsingBlocks.forEach((block, blockIndex) => {
            const bbox = block.block_bbox || block.coordinate || block.bbox || boxFromPoly(block.block_quad);
            const content = block.block_content ?? block.text ?? block.content ?? '';
            const label = block.block_label || block.label || block.category || '';
            if (!Array.isArray(bbox) || bbox.length < 4) return;
            const bounds = layoutCoordinateBoundsForBlock(pageResult, pruned, bbox);
            if (!bounds) return;
            // Layout-only results have valid regions without recognized text.
            // Keep their original category available for source linking.
            blocks.push({
                page: pageNumber,
                order: Number(block.block_order ?? blockIndex),
                label,
                parser: pageResult?.parser || pruned?.parser || task?.modelId || '',
                content: String(content),
                imageRefs: layoutImageReferences(content, pageResult, task),
                sourceOrderVerified: Boolean(sourceOrdered),
                bbox,
                quad: block.block_quad,
                pageWidth: bounds.pageWidth,
                pageHeight: bounds.pageHeight,
                text: normalizeMatchText(content || label)
            });
        });
    });
    return blocks.sort((a, b) => (a.page - b.page) || (a.order - b.order));
}

function layoutImageReferences(content, pageResult, task) {
    const refs = Array.from(String(content || '').matchAll(/!\[([^\]]*)\]\(\s*<?([^\s)>]+)>?(?:\s+[^)]*)?\)/g),
        match => ({ alt: match[1], src: match[2] }));
    for (const match of String(content || '').matchAll(/<img\b[^>]*>/gi)) {
        const src = /\bsrc\s*=\s*(["'])(.*?)\1/i.exec(match[0]);
        const alt = /\balt\s*=\s*(["'])(.*?)\1/i.exec(match[0]);
        if (src) refs.push({ alt: alt?.[2] || '', src: src[2] });
    }
    return refs.map(ref => {
        const value = pageResult?.markdown?.images?.[ref.src]
            ?? pageResult?.prunedResult?.markdown?.images?.[ref.src] ?? task?.images?.[ref.src];
        return { ...ref, resolvedSrc: value == null ? ref.src : imageValueToSrc(value) };
    });
}

function findVisualLayoutBlock(element, blocks, used) {
    const image = element.matches('img') ? element : element.querySelector('img');
    const src = image?.getAttribute('src') || '';
    const alt = String(image?.alt || '').trim();
    const candidates = blocks.map((block, index) => ({ block, index })).filter(({ block }) =>
        ['image', 'chart', 'header_image', 'footer_image', 'seal', 'char', 'figure', 'picture', 'img'].includes(String(block.label).toLowerCase())
        || block.imageRefs?.length);
    const bySource = src ? candidates.filter(({ block }) => block.imageRefs.some(ref => ref.src === src || ref.resolvedSrc === src)) : [];
    const byAlt = alt ? candidates.filter(({ block }) => block.imageRefs.some(ref => ref.alt.trim() === alt)) : [];
    // A unique image identity can be repeated or appear after later body text.
    // Ambiguous/generic images consume regions once in document order.
    if (bySource.length === 1) return bySource[0];
    if (byAlt.length === 1) return byAlt[0];
    return (bySource.length ? bySource : byAlt.length ? byAlt : candidates).find(({ index }) => !used.has(index)) || null;
}

function registerLinkedLayoutBlock(element, block) {
    if (!element || !block) return;
    element.dataset.sourcePage = String(block.page);
    element.dataset.sourceBbox = JSON.stringify(block.bbox);
    linkedLayoutBlockByElement.set(element, block);
    linkedLayoutEntries.push({ element, block });
}

function hasLinkedLayoutScrollSync(task) {
    return activeResultView === 'markdown'
        && isUnlimitedOCRTask(task)
        && !isPPOCRVisualTask(task)
        && currentPdf
        && linkedLayoutEntries.length > 0
        && Boolean(task?.ocrResults?.length);
}

function visibleLinkedLayoutEntries() {
    return linkedLayoutEntries.filter(({ element }) => element?.isConnected);
}

function findNearestLinkedEntryInResult() {
    const entries = visibleLinkedLayoutEntries();
    if (!entries.length) return null;
    const containerRect = els.markdownView.getBoundingClientRect();
    const targetY = containerRect.top + (containerRect.height * 0.36);
    let best = null;
    let bestDistance = Infinity;

    entries.forEach((entry) => {
        const rect = entry.element.getBoundingClientRect();
        if (!rect.width && !rect.height) return;
        const distance = Math.abs(rect.top - targetY);
        const visiblePenalty = rect.bottom < containerRect.top || rect.top > containerRect.bottom ? containerRect.height : 0;
        const score = distance + visiblePenalty;
        if (score < bestDistance) {
            bestDistance = score;
            best = entry;
        }
    });

    return best;
}

function findNearestLinkedEntryInSource() {
    const entries = visibleLinkedLayoutEntries();
    if (!entries.length) return null;
    const page = getActiveSourcePage();
    if (!page) return null;
    const pageNumber = Number(page.dataset.page || currentPage || 1);
    const surface = sourcePageSurface(pageNumber);
    if (!surface?.element) return null;

    const sourceHeight = surface.element.clientHeight || surface.element.height || surface.element.naturalHeight || page.offsetHeight;
    const anchorY = (els.sourceViewer.scrollTop - sourcePageTop(page)) + (els.sourceViewer.clientHeight * 0.42);
    const sourceProgress = Math.min(Math.max(anchorY / Math.max(sourceHeight, 1), 0), 1);
    let best = null;
    let bestDistance = Infinity;

    entries.forEach((entry) => {
        const block = entry.block;
        if (Number(block.page || 1) !== pageNumber || !Array.isArray(block.bbox)) return;
        const blockProgress = layoutBlockCenterProgress(block);
        const distance = Math.abs(blockProgress - sourceProgress);
        if (distance < bestDistance) {
            bestDistance = distance;
            best = entry;
        }
    });

    return best;
}

function layoutBlockCenterProgress(block) {
    if (!Array.isArray(block?.bbox) || !block.pageHeight) return 0;
    const y1 = Number(block.bbox[1]);
    const y2 = Number(block.bbox[3]);
    if (!Number.isFinite(y1) || !Number.isFinite(y2)) return 0;
    return Math.min(Math.max(((y1 + y2) / 2) / Math.max(Number(block.pageHeight), 1), 0), 1);
}

function setActiveLinkedLayoutEntry(entry) {
    els.markdownView.querySelectorAll('.layout-linked-block-active').forEach((element) => {
        if (element !== entry?.element) element.classList.remove('layout-linked-block-active');
    });
    if (entry?.element?.isConnected) {
        entry.element.classList.add('layout-linked-block-active');
    }
}

function scrollSourceToLayoutBlock(block, behavior = 'auto') {
    const surface = sourcePageSurface(block?.page);
    if (!surface?.container || !surface.element) return;
    const [x1, y1, x2, y2] = block.bbox.map(Number);
    const sourceWidth = surface.element.clientWidth || surface.element.width || surface.element.naturalWidth || surface.container.offsetWidth;
    const sourceHeight = surface.element.clientHeight || surface.element.height || surface.element.naturalHeight || surface.container.offsetHeight;
    const centerY = ((y1 + y2) / 2 / Math.max(Number(block.pageHeight), 1)) * sourceHeight;
    const centerX = ((x1 + x2) / 2 / Math.max(Number(block.pageWidth), 1)) * sourceWidth;
    const targetTop = sourcePageTop(surface.container) + centerY - (els.sourceViewer.clientHeight * 0.42);
    const targetLeft = centerX - (els.sourceViewer.clientWidth * 0.5);
    withSplitScrollLock(() => {
        els.sourceViewer.scrollTo({
            top: Math.max(targetTop, 0),
            left: Math.max(targetLeft, 0),
            behavior
        });
    });
    currentPage = Number(block.page || currentPage);
    updatePdfControls();
}

function scrollResultToLinkedEntry(entry, behavior = 'auto') {
    if (!entry?.element?.isConnected) return;
    const elementRect = entry.element.getBoundingClientRect();
    const containerRect = els.markdownView.getBoundingClientRect();
    const targetTop = els.markdownView.scrollTop + elementRect.top - containerRect.top - (els.markdownView.clientHeight * 0.28);
    withSplitScrollLock(() => {
        els.markdownView.scrollTo({
            top: Math.max(targetTop, 0),
            left: 0,
            behavior
        });
    });
}

function collectMarkdownBlockElements(container) {
    const selector = 'h1,h2,h3,h4,h5,h6,p,li,table,pre,blockquote,div,img';
    const seen = new Set();
    const elements = [];

    Array.from(container.querySelectorAll(selector)).forEach((element) => {
        if (element.closest('.empty-result')) return false;
        if (element.parentElement?.closest('li,table,pre,blockquote')) return false;
        if (element.tagName === 'DIV' && element.querySelector('h1,h2,h3,h4,h5,h6,p,li,table,pre,blockquote,div,section')) return false;
        if (element.tagName === 'DIV' && !isMarkdownImageBlock(element) && !isFigureTitleText(element.innerText || element.textContent || '')) {
            return false;
        }

        const imageHost = element.tagName === 'IMG' ? element.closest('p,div') || element : element;
        const target = ['P', 'DIV'].includes(imageHost.tagName) && imageHost.querySelector('img') ? imageHost : element;
        if (seen.has(target)) return false;

        const hasText = Boolean((target.innerText || target.textContent || '').trim());
        const hasImage = isMarkdownImageBlock(target);
        if (!hasText && !hasImage) return false;

        seen.add(target);
        elements.push(target);
        return true;
    });

    return elements;
}

function isMarkdownImageBlock(element) {
    return element?.tagName === 'IMG' || Boolean(element?.querySelector?.('img'));
}

function isFigureTitleText(value) {
    return /^Figure\s+\d+(?=\s|$|[:：])/i.test(String(value || '').trim());
}

function isAlgorithmText(value) {
    return /^Algorithm\s+\d+(?=\s|$|[:：])/i.test(String(value || '').trim());
}

function findBestLayoutBlock(text, blocks, cursor) {
    let best = null;
    const start = Math.max(0, cursor - 1);
    const end = Math.min(blocks.length, cursor + 18);

    for (let index = start; index < end; index += 1) {
        const score = matchScore(text, blocks[index].text);
        if (score < 0.55) continue;
        if (!best || score > best.score) best = { index, block: blocks[index], score };
        if (score >= 0.92) break;
    }

    return best;
}

function findNextLayoutBlockByLabel(blocks, cursor, labels) {
    const wanted = new Set(labels);
    const start = Math.max(0, cursor - 1);
    for (let index = start; index < blocks.length; index += 1) {
        if (wanted.has(String(blocks[index].label || '').toLowerCase())) {
            return { index, block: blocks[index], score: 1 };
        }
    }
    return null;
}

function matchScore(elementText, blockText) {
    if (!elementText || !blockText) return 0;
    if (elementText === blockText) return 1;
    if (blockText.includes(elementText)) return Math.min(0.98, elementText.length / Math.max(blockText.length, 1) + 0.62);
    if (elementText.includes(blockText)) return Math.min(0.96, blockText.length / Math.max(elementText.length, 1) + 0.55);

    const words = elementText.split(' ').filter((word) => word.length > 2);
    if (!words.length) return 0;
    const hitCount = words.filter((word) => blockText.includes(word)).length;
    return hitCount / words.length;
}

function normalizeMatchText(value) {
    return String(value)
        .replace(/\$+/g, ' ')
        .replace(/\\[a-zA-Z]+/g, ' ')
        .replace(/[{}^_`~|()[\]<>#*_.,:;'"!?，。；：！？、]/g, ' ')
        .replace(/\s+/g, ' ')
        .trim()
        .toLowerCase();
}

function showSourceHighlight(block) {
    clearSourceHighlight();
    const surface = sourcePageSurface(block.page);
    if (!surface) return;

    const box = document.createElement('div');
    box.className = 'source-highlight-box';
    positionSourceOverlayBox(box, block, surface.element);
    const label = document.createElement('span');
    label.className = 'source-highlight-label';
    label.textContent = layoutLabelText(block.label, block);
    box.appendChild(label);
    surface.layer.appendChild(box);

}

function showStreamingSourceHighlight(position) {
    clearSourceHighlight();
    const pageNumber = Math.max(1, Number(position?.pageNumber || 1));
    const surface = sourcePageSurface(pageNumber);
    if (!surface?.element || !surface.layer) return;

    const box = document.createElement('div');
    box.className = 'source-highlight-box source-highlight-box-streaming';
    if (Array.isArray(position.bbox) && position.bbox.length >= 4) {
        positionSourceOverlayBox(box, {
            bbox: position.bbox,
            pageWidth: Number(position.pageWidth || UNLIMITED_OCR_COORDINATE_SIZE),
            pageHeight: Number(position.pageHeight || UNLIMITED_OCR_COORDINATE_SIZE)
        }, surface.element);
    } else {
        const sourceWidth = surface.element.clientWidth || surface.element.width || surface.element.naturalWidth || surface.container.offsetWidth;
        const sourceHeight = surface.element.clientHeight || surface.element.height || surface.element.naturalHeight || surface.container.offsetHeight;
        const pageProgress = Math.min(Math.max(Number(position?.pageProgress || 0), 0), 1);
        const bandHeight = Math.min(Math.max(sourceHeight * 0.08, 42), 86);
        const top = Math.min(Math.max((pageProgress * sourceHeight) - (bandHeight / 2), 0), Math.max(sourceHeight - bandHeight, 0));
        box.style.left = '0px';
        box.style.top = `${top}px`;
        box.style.width = `${sourceWidth}px`;
        box.style.height = `${bandHeight}px`;
    }

    const label = document.createElement('span');
    label.className = 'source-highlight-label';
    label.textContent = position?.label ? layoutLabelText(position.label, position.parser || position.modelId ? position : getActiveTask()) : t('解析中');
    box.appendChild(label);
    surface.layer.appendChild(box);
}

function showPPOCRSourceHighlight(line) {
    if (!line?.box || !line.pageWidth || !line.pageHeight) return;
    clearSourceHighlight();
    const surface = sourcePageSurface(line.sourcePage);
    if (!surface) return;

    const box = document.createElement('div');
    box.className = 'source-highlight-box source-highlight-box-ocr';
    positionSourceOverlayBox(box, {
        bbox: line.box,
        pageWidth: line.pageWidth,
        pageHeight: line.pageHeight
    }, surface.element);
    surface.layer.appendChild(box);
}

function clearSourceHighlight() {
    els.sourceViewer.querySelectorAll('.source-highlight-box').forEach((box) => box.remove());
}

function addPPOCRSourceHotspot(line, markdownElement, toolbar) {
    if (!line?.box || !line.pageWidth || !line.pageHeight) return;
    const surface = sourcePageSurface(line.sourcePage);
    if (!surface) return;

    const hotspot = document.createElement('button');
    hotspot.type = 'button';
    hotspot.className = 'source-link-hotspot source-ocr-hotspot';
    ppocrSourceHotspots.set(markdownElement, hotspot);
    hotspot.setAttribute('aria-label', line.text || 'OCR');
    hotspot.dataset.page = String(line.sourcePage || '');
    hotspot.dataset.pageResultIndex = String(line.pageResultIndex ?? '');
    hotspot.dataset.lineIndex = String(line.index ?? '');
    // Both layers cover the entire page. Reuse normalized coordinates so a
    // responsive source image never leaves stale, pixel-sized click targets.
    for (const key of ['left', 'top', 'width', 'height']) {
        hotspot.style[key] = markdownElement.style[key];
    }

    const preview = () => {
        activatePPOCRLine(markdownElement, toolbar, line, { scrollSource: false });
    };
    const locate = () => {
        scrollElementIntoContainer(markdownElement, els.markdownView, 'smooth');
        activatePPOCRLine(markdownElement, toolbar, line, { scrollSource: false });
    };
    hotspot.addEventListener('mouseenter', preview);
    hotspot.addEventListener('mouseover', preview);
    hotspot.addEventListener('pointerenter', preview);
    hotspot.addEventListener('focusin', preview);
    hotspot.addEventListener('click', locate);
    surface.layer.appendChild(hotspot);
}

function addSourceHotspot(block, markdownElement) {
    const surface = sourcePageSurface(block.page);
    if (!surface) return;

    const hotspot = document.createElement('button');
    hotspot.type = 'button';
    hotspot.className = 'source-link-hotspot';
    hotspot.setAttribute('aria-label', layoutLabelText(block.label, block));
    positionSourceOverlayBox(hotspot, block, surface.element);

    const preview = () => activateLinkedBlock(markdownElement, block);
    const locate = () => activateLinkedBlock(markdownElement, block, { scrollMarkdown: true });
    const deactivate = () => deactivateLinkedBlocks();
    hotspot.addEventListener('mouseenter', preview);
    hotspot.addEventListener('mouseover', preview);
    hotspot.addEventListener('pointerenter', preview);
    hotspot.addEventListener('focusin', preview);
    hotspot.addEventListener('click', locate);
    hotspot.addEventListener('mouseleave', deactivate);
    hotspot.addEventListener('pointerleave', deactivate);
    hotspot.addEventListener('focusout', deactivate);

    surface.layer.appendChild(hotspot);
}

function sourcePageSurface(pageNumber = 1) {
    const page = String(pageNumber || 1);
    const pdfPage = els.sourceViewer.querySelector(`.pdf-page-wrap[data-page="${page}"]`);
    if (pdfPage) {
        const element = pdfPage.querySelector('canvas');
        const layer = pdfPage.querySelector('.pdf-highlight-layer');
        if (element && layer) return { container: pdfPage, element, layer };
    }

    const imagePage = els.sourceViewer.querySelector(`.source-image-wrap[data-page="${page}"]`);
    if (imagePage) {
        const element = imagePage.querySelector('.source-image');
        const layer = imagePage.querySelector('.pdf-highlight-layer');
        if (element && layer) return { container: imagePage, element, layer };
    }

    return null;
}

function positionSourceOverlayBox(element, block, sourceElement) {
    const [x1, y1, x2, y2] = block.bbox.map(Number);
    const sourceWidth = sourceElement.clientWidth || sourceElement.width || sourceElement.naturalWidth;
    const sourceHeight = sourceElement.clientHeight || sourceElement.height || sourceElement.naturalHeight;
    element.style.left = `${(x1 / block.pageWidth) * sourceWidth}px`;
    element.style.top = `${(y1 / block.pageHeight) * sourceHeight}px`;
    element.style.width = `${((x2 - x1) / block.pageWidth) * sourceWidth}px`;
    element.style.height = `${((y2 - y1) / block.pageHeight) * sourceHeight}px`;
    const quad = block.quad;
    if (x2 > x1 && y2 > y1 && Array.isArray(quad) && quad.length === 4
        && quad.every(point => Array.isArray(point) && point.length === 2 && point.every(Number.isFinite))) {
        const points = quad.map(([x, y]) => `${100 * (x - x1) / (x2 - x1)}% ${100 * (y - y1) / (y2 - y1)}%`);
        const polygon = `polygon(${points.join(', ')})`;
        if (element.classList.contains('source-highlight-box')) {
            element.classList.add('source-highlight-quad');
            element.style.setProperty('--source-quad', polygon);
        } else {
            element.style.clipPath = polygon;
        }
    }
}

function activateLinkedBlock(markdownElement, block, { scrollMarkdown = false, scrollSource = false } = {}) {
    deactivateLinkedBlocks();
    markdownElement.classList.add('layout-linked-block-active');
    showSourceHighlight(block);
    if (scrollMarkdown && !isElementMostlyVisible(markdownElement, els.markdownView)) {
        scrollElementIntoContainer(markdownElement, els.markdownView, 'smooth');
    }
    if (scrollSource) {
        const sourceSurface = sourcePageSurface(block.page);
        if (sourceSurface?.container && sourceSurface.element) {
            // Scrolling the page into view is not enough: a page can already
            // be visible while the clicked block is below the viewport. Use
            // the block's bbox to place its center in the source viewport.
            scrollSourceToLayoutBlock(block, 'smooth');
        } else {
            // Some PDF pages are rendered lazily. Bring the page in first,
            // then retry after the browser has laid out its canvas.
            scrollPdfPageIntoView(block.page, 'smooth');
            requestAnimationFrame(() => scrollSourceToLayoutBlock(block, 'smooth'));
        }
    }
}

function deactivateLinkedBlocks() {
    els.markdownView.querySelectorAll('.layout-linked-block-active').forEach((element) => {
        element.classList.remove('layout-linked-block-active');
    });
    clearSourceHighlight();
}

function clearSourceHotspots() {
    els.sourceViewer.querySelectorAll('.source-link-hotspot').forEach((hotspot) => hotspot.remove());
}

function isElementMostlyVisible(element, container) {
    const elementRect = element.getBoundingClientRect();
    const containerRect = container.getBoundingClientRect();
    return elementRect.top >= containerRect.top - 20 && elementRect.top <= containerRect.bottom - 80;
}

function scrollElementIntoContainer(element, container, behavior = 'smooth') {
    const elementRect = element.getBoundingClientRect();
    const containerRect = container.getBoundingClientRect();
    const offset = elementRect.top - containerRect.top;
    const centeredTop = container.scrollTop + offset - (container.clientHeight / 2) + (elementRect.height / 2);
    container.scrollTo({ top: Math.max(centeredTop, 0), behavior });
}

function layoutLabelText(label, context = null) {
    const raw = String(label || '').trim();
    const nativeParser = String(context?.parser || context?.modelId || '').toLowerCase();
    const parser = nativeParser === 'ovisocr3' ? OVIS_OCR_MODEL_ID : nativeParser;
    const normalized = parser === UNLIMITED_OCR_MODEL_ID ? raw.toLowerCase().replace(/^(?:cross_|append_)+/, '') : raw.toLowerCase();
    const labels = {
        abstract: '摘要',
        content: '目录',
        doc_title: '标题',
        title: '标题',
        paragraph_title: '段落标题',
        text: '文本',
        image: '图片',
        figure_title: '图表标题',
        table: '表格',
        formula: '公式',
        display_formula: '行间公式',
        inline_formula: '行内公式',
        formula_number: '公式编号',
        equation: '公式',
        equation_block: '公式块',
        code: '代码',
        code_caption: '代码标题',
        table_caption: '表格标题',
        image_caption: '图片标题',
        table_footnote: '表格脚注',
        image_footnote: '图片脚注',
        page_footnote: '页脚注',
        vision_footnote: '图表脚注',
        vertical_text: '竖排文本',
        list: '列表',
        aside_text: '侧栏文本',
        footer: '页脚',
        header: '页眉',
        number: '页码',
        page_number: '页码',
        page_num: '页码',
        reference: '参考文献',
        reference_content: '参考文献',
        reference_text: '参考文献',
        reference_title: '参考文献标题',
        ref_text: '参考文献',
        ref_title: '参考文献标题',
        footnote: '脚注',
        algorithm: '算法',
        chart: '图表'
    };
    const unlimitedLabels = {
        image_caption: '图片说明',
        figure_caption: '图注',
        table_caption: '表格说明',
        equation: '公式',
        page_number: '页码',
        page_num: '页码',
        header_image: '页眉图片',
        footer_image: '页脚图片',
        section_title: '章节标题',
        subtitle: '副标题',
        seal: '印章'
    };
    const nativeKeys = {
        'ovisocr2': 'abstract algorithm aside_text chart content display_formula doc_title figure_title footer footer_image footnote formula_number header header_image image inline_formula number paragraph_title reference_content seal table text vertical_text vision_footnote',
        'unlimited-ocr': 'title section_title text image figure picture img chart table algorithm image_caption figure_caption table_caption image_footnote page_footnote ref_text aside_text header footer number page_number page_num equation formula display_formula footnote list code subtitle header_image footer_image seal',
        'hpd-parsing': 'abstract algorithm aside_text chart doc_title title section_title paragraph_title subtitle reference_title ref_title image figure image_caption figure_caption figure_title table table_caption formula display_formula equation reference reference_content reference_text ref_text header footer header_image footer_image page_number page_num number seal text footnote code list',
        'navidc-ocr': 'text title table image code algorithm header footer page_number page_footnote aside_text equation equation_block ref_text list phonetic table_caption image_caption code_caption table_footnote image_footnote unknown seal char'
    };
    const common = { ...unlimitedLabels, ...labels };
    let display;
    if (!parser || parser === DEFAULT_MODEL_ID || parser === 'paddleocr-vl-1.6') {
        display = common[normalized];
    } else if (nativeKeys[parser]?.split(' ').includes(normalized)) {
        const overrides = parser === UNLIMITED_OCR_MODEL_ID ? unlimitedLabels
            : parser === HPD_PARSING_MODEL_ID ? { image_caption: '图片说明', table_caption: '表格说明', figure_title: '图注', figure: '图片' }
            : parser === 'navidc-ocr' ? { char: '科学图示', phonetic: '注音/拼音', unknown: '未分类' } : {};
        display = overrides[normalized] || common[normalized];
        if (parser === UNLIMITED_OCR_MODEL_ID && ['figure', 'picture', 'img'].includes(normalized)) display = '图片';
    }
    return display ? t(display) : (raw || t('版面块'));
}

function prepareBatchResult(result, batchId, existingImagePathMap = {}, context = null) {
    const imagePathMap = batchImagePaths(result.images, batchId, existingImagePathMap);
    const markdown = rewriteImageReferences(normalizeOCRMarkdown(result.markdown || '', context),
        new Map(Object.entries(imagePathMap)));
    const images = {};
    Object.entries(result.images || {}).forEach(([path, base64]) => {
        images[imagePathMap[path]] = base64;
    });
    return { markdown, images, imagePathMap };
}

function batchImagePaths(images, batchId, existing) {
    const paths = new Map(Object.entries(existing || {}));
    const used = new Set(Array.from(paths.values(), path => path.toLowerCase()));
    for (const path of Object.keys(images || {})) {
        if (paths.has(path)) continue;
        let target = safeImagePath(batchId, path);
        let index = 1;
        while (used.has(target.toLowerCase())) {
            target = safeImagePath(`${batchId}_${++index}`, path);
        }
        paths.set(path, target);
        used.add(target.toLowerCase());
    }
    return Object.fromEntries(paths);
}

function safeImagePath(batchId, path) {
    const pageCrop = /^page_(\d+)\/images\/(bbox_\d+_\d+_\d+_\d+\.jpg)$/.exec(String(path || ''));
    if (pageCrop) return `ocr_images/${batchId}_page_${pageCrop[1]}_${pageCrop[2]}`;
    const filename = String(path || '').split('/').pop() || 'image';
    return `ocr_images/${batchId}_${filename}`;
}

function compactOCRJsonResult(pageResult, batchOrId, pageIndex = 0, paths = null) {
    const batch = typeof batchOrId === 'object' ? batchOrId : null;
    const batchId = batch?.id || batchOrId;
    const compact = stripLargeOCRFields(pageResult);
    if (batch) {
        compact.sourcePage = Number(batch.startPage || 1) + pageIndex;
        compact.batchId = batch.id;
    }
    rewriteMarkdownImageMaps(compact, batchId, paths);
    return compact;
}

function stripLargeOCRFields(value) {
    if (Array.isArray(value)) {
        return value.map(stripLargeOCRFields);
    }
    if (!value || typeof value !== 'object') {
        return value;
    }

    const output = {};
    Object.entries(value).forEach(([key, nestedValue]) => {
        if (key === 'inputImage' || key === 'outputImages') return;
        output[key] = stripLargeOCRFields(nestedValue);
    });
    return output;
}

function rewriteMarkdownImageMaps(value, batchId, paths) {
    if (!value || typeof value !== 'object') return;
    if (value.images && typeof value.images === 'object' && typeof value.text === 'string') {
        const mapped = paths || batchImagePaths(value.images, batchId);
        value.images = Object.fromEntries(Object.keys(value.images).map(path =>
            [path, Object.hasOwn(mapped, path) ? mapped[path] : safeImagePath(batchId, path)]));
    }
    Object.values(value).forEach((nestedValue) => rewriteMarkdownImageMaps(nestedValue, batchId, paths));
}

function normalizeOCRJsonResults(result) {
    if (Array.isArray(result.layoutParsingResults)) {
        return result.layoutParsingResults;
    }
    if (Array.isArray(result.pages)) {
        return result.pages;
    }
    if (Array.isArray(result.results)) {
        return result.results;
    }
    return [{
        markdown: {
            text: result.markdown || '',
            images: result.images || {}
        }
    }];
}

function toOfficialJson(task) {
    if (task.ovisResult) return { pages: task.ocrResults || [], ...task.ovisResult };
    if (Array.isArray(task.ocrResults) && task.ocrResults.length > 0) {
        return task.ocrResults;
    }

    return [];
}

function readAsDataUrl(file) {
    return new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(reader.result);
        reader.onerror = () => reject(reader.error);
        reader.readAsDataURL(file);
    });
}

async function waitForImageReady(img) {
    if (!img || (img.complete && img.naturalWidth > 0)) return;
    if (typeof img.decode === 'function') {
        try {
            await img.decode();
            return;
        } catch (error) {
            if (img.complete) return;
        }
    }
    await new Promise((resolve) => {
        img.addEventListener('load', resolve, { once: true });
        img.addEventListener('error', resolve, { once: true });
    });
}

function dataUrlToUint8Array(dataUrl) {
    const base64 = dataUrl.split('base64,')[1];
    const binary = atob(base64);
    const bytes = new Uint8Array(binary.length);
    for (let i = 0; i < binary.length; i++) {
        bytes[i] = binary.charCodeAt(i);
    }
    return bytes;
}

function dataUrlToBlob(dataUrl) {
    const mimeMatch = String(dataUrl).match(/^data:([^;,]+)[;,]/i);
    return new Blob([dataUrlToUint8Array(dataUrl)], {
        type: mimeMatch?.[1] || 'application/octet-stream'
    });
}

function base64ToBytes(base64) {
    const binary = atob(base64);
    const bytes = new Uint8Array(binary.length);
    for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
    return bytes;
}

function downloadBlob(blob, filename) {
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = filename;
    a.click();
    URL.revokeObjectURL(url);
}

function emptyDropZoneHtml() {
    return `
        <div class="drop-zone" id="drop-zone">
            <svg viewBox="0 0 24 24"><path d="M12 3v12M7 8l5-5 5 5M4 15v4a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-4"/></svg>
            <h3>${escapeHtml(t('拖拽文件到这里'))}</h3>
            <p>${escapeHtml(t('支持 PDF、图片、PPT/PPTX、DOC/DOCX；PDF 会逐页解析。'))}</p>
            <button class="primary-button" id="browse-btn">${escapeHtml(t('选择文件'))}</button>
        </div>
    `;
}

function taskIcon(task) {
    if (task.sourceKind === 'image') {
        return '<svg viewBox="0 0 24 24"><path d="M4 5h16v14H4z"/><path d="m4 16 5-5 4 4 2-2 5 5"/><circle cx="16" cy="9" r="1.5"/></svg>';
    }
    return '<svg viewBox="0 0 24 24"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><path d="M14 2v6h6"/><path d="M8 13h8M8 17h6"/></svg>';
}

function statusText(task) {
    const donePages = completedPagesFromBatches(task);
    if (task.status === 'completed') return t('完成');
    if (isTaskActivelyProcessing(task)) return t('{done}/{total} 解析中', { done: donePages, total: task.pageCount || 1 });
    if (shouldResumeTask(task)) return t('{done}/{total} 可继续', { done: donePages, total: task.pageCount || 1 });
    if (task.status === 'error') return t('失败');
    return t('待解析');
}

function resultPaneTitle(task) {
    if (task.status === 'completed') return t('解析结果');
    if (task.status === 'processing') return t('解析中');
    if (shouldResumeTask(task)) return t('解析中断');
    if (task.status === 'error') return t('解析失败');
    return t('待解析');
}

function emptyResultText(task) {
    if (task.status === 'processing') {
        const batch = task.batches?.find((item) => item.status === 'processing');
        if (batch?._progressStartedAt && isOvisOCR3Task(task)) {
            return t(
                'OvisOCR3 正在解析{label}，已用时 {seconds} 秒。首次推理可能需要编译，完成后会自动显示结果。',
                {
                    label: batch.label || '',
                    seconds: taskProgressSeconds(task)
                }
            );
        }
        return t('正在解析，结果会实时追加到这里。');
    }
    if (shouldResumeTask(task)) return t('上次解析中断，点击“继续解析”从未完成页面恢复。');
    if (task.status === 'error') return t('解析失败：{detail}', { detail: task.error || t('未知错误') });
    return t('点击“开始解析”生成 Markdown 或 JSON 结果。');
}

function taskProgressSeconds(task) {
    const batch = task?.batches?.find((item) => item.status === 'processing');
    if (!batch?._progressStartedAt) return 0;
    return Math.max(0, Math.floor((Date.now() - Number(batch._progressStartedAt)) / 1000));
}

function sourceLabel(task) {
    if (task.sourceKind === 'office') return t('Office 已转 PDF · {name}', { name: task.originalName });
    if (task.sourceKind === 'image') return t('图片');
    return 'PDF';
}

function taskSourceMeta(task) {
    return `${sourceLabel(task)} · ${formatSize(task.size)} · ${formatPageCount(task.pageCount || 1)}`;
}

function formatPageCount(count) {
    if (currentLanguage === 'en') {
        return `${count} ${Number(count) === 1 ? 'page' : 'pages'}`;
    }
    return t('{count} 页', { count });
}

function getExtension(filename) {
    return filename.split('.').pop().toLowerCase();
}

function initPdfBatchSizeSetting() {
    if (!els.pdfBatchSizeInput) return;
    syncPdfBatchSizeSetting();
}

function applyModelBatchSizeRecommendation() {
    if (!els.pdfBatchSizeInput) return;
    els.pdfBatchSizeInput.max = String(selectedModelId === UNLIMITED_OCR_MODEL_ID
        ? UNLIMITED_OCR_MAX_PDF_BATCH_SIZE : MAX_PDF_BATCH_SIZE);
    if (selectedModelId !== UNLIMITED_OCR_MODEL_ID) {
        applyAutomaticPdfBatchSize();
        return;
    }
    const currentBatchSize = clampPdfBatchSize(els.pdfBatchSizeInput.value || localStorage.getItem(PDF_BATCH_SIZE_STORAGE_KEY));
    // Upgrade the old forced single-page profile once. Subsequent explicit
    // single-page choices remain valid, including after a backend switch.
    const recommendation = Math.min(UNLIMITED_OCR_MAX_PDF_BATCH_SIZE, Math.max(1,
        Number(availableModels.find((model) => model.id === UNLIMITED_OCR_MODEL_ID)?.recommendedPdfBatchSize)
            || UNLIMITED_OCR_RECOMMENDED_PDF_BATCH_SIZE));
    const previousProfile = localStorage.getItem(UNLIMITED_OCR_BATCH_PROFILE_STORAGE_KEY);
    const explicitChoice = Boolean(localStorage.getItem(PDF_BATCH_EXPLICIT_STORAGE_KEY));
    const updateDefault = !explicitChoice && ((!previousProfile && currentBatchSize === 1)
        || (previousProfile && previousProfile !== String(recommendation))
        || PADDLEOCR_VL_AUTOMATIC_PDF_BATCH_SIZES.has(currentBatchSize));
    const batchSize = updateDefault
        ? recommendation
        : Math.min(UNLIMITED_OCR_MAX_PDF_BATCH_SIZE, currentBatchSize);
    els.pdfBatchSizeInput.value = String(batchSize);
    localStorage.setItem(PDF_BATCH_SIZE_STORAGE_KEY, String(batchSize));
    localStorage.setItem(UNLIMITED_OCR_BATCH_PROFILE_STORAGE_KEY, String(recommendation));
}

function applyAutomaticPdfBatchSize() {
    if (localStorage.getItem(PDF_BATCH_EXPLICIT_STORAGE_KEY)) return;
    // Without an explicit choice, PaddleOCR-VL gets its multi-page default, and
    // that default never leaks into models that still expect one page per batch.
    let batchSize = null;
    if (selectedModelId === DEFAULT_MODEL_ID) {
        batchSize = PADDLEOCR_VL_RECOMMENDED_PDF_BATCH_SIZE;
    } else if (PADDLEOCR_VL_AUTOMATIC_PDF_BATCH_SIZES.has(getConfiguredPdfBatchSize())) {
        batchSize = DEFAULT_PDF_BATCH_SIZE;
    }
    if (batchSize === null) return;
    els.pdfBatchSizeInput.value = String(batchSize);
    localStorage.setItem(PDF_BATCH_SIZE_STORAGE_KEY, String(batchSize));
}

function syncPdfBatchSizeSetting() {
    if (!els.pdfBatchSizeInput) return DEFAULT_PDF_BATCH_SIZE;
    const batchSize = getConfiguredPdfBatchSize();
    els.pdfBatchSizeInput.value = String(batchSize);
    localStorage.setItem(PDF_BATCH_SIZE_STORAGE_KEY, String(batchSize));
    return batchSize;
}

function handlePdfBatchSizeInput() {
    if (!els.pdfBatchSizeInput) return;
    const rawValue = els.pdfBatchSizeInput.value;
    if (rawValue === '') return;
    const parsed = Number.parseInt(rawValue, 10);
    if (!Number.isFinite(parsed)) return;
    const batchSize = selectedModelId === UNLIMITED_OCR_MODEL_ID
        ? Math.min(UNLIMITED_OCR_MAX_PDF_BATCH_SIZE, clampPdfBatchSize(parsed))
        : clampPdfBatchSize(parsed);
    localStorage.setItem(PDF_BATCH_EXPLICIT_STORAGE_KEY, '1');
    if (String(parsed) !== String(batchSize)) {
        els.pdfBatchSizeInput.value = String(batchSize);
    }
    localStorage.setItem(PDF_BATCH_SIZE_STORAGE_KEY, String(batchSize));
}

function getConfiguredPdfBatchSize() {
    const rawValue = els.pdfBatchSizeInput?.value || localStorage.getItem(PDF_BATCH_SIZE_STORAGE_KEY);
    return clampPdfBatchSize(rawValue);
}

function getPdfBatchSizeForModel(modelId = selectedModelId) {
    const model = availableModels.find((item) => item.id === modelId);
    if (modelId === OVIS_OCR_MODEL_ID && model?.managed !== false) {
        return Math.min(Number(model?.capabilities?.maxPages || 50), getConfiguredPdfBatchSize());
    }
    if (modelId === UNLIMITED_OCR_MODEL_ID) {
        return Math.min(UNLIMITED_OCR_MAX_PDF_BATCH_SIZE, getConfiguredPdfBatchSize());
    }
    return getConfiguredPdfBatchSize();
}

function clampPdfBatchSize(value) {
    const parsed = Number.parseInt(value, 10);
    if (!Number.isFinite(parsed)) return DEFAULT_PDF_BATCH_SIZE;
    return Math.min(MAX_PDF_BATCH_SIZE, Math.max(1, parsed));
}

function formatDate(timestamp) {
    const date = new Date(timestamp);
    const now = new Date();
    const sameYear = date.getFullYear() === now.getFullYear();
    return date.toLocaleString(languageLocale(), {
        month: '2-digit',
        day: '2-digit',
        hour: '2-digit',
        minute: '2-digit',
        ...(sameYear ? {} : { year: 'numeric' })
    });
}

function formatSize(bytes = 0) {
    if (!bytes) return t('未知大小');
    if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)}KB`;
    return `${(bytes / 1024 / 1024).toFixed(2)}MB`;
}

function formatPageLabel(startPage, endPage = startPage) {
    return startPage === endPage
        ? t('第 {start} 页', { start: startPage })
        : t('第 {start}-{end} 页', { start: startPage, end: endPage });
}

function safeDownloadName(name, ext) {
    return `${name.replace(/\.[^.]+$/, '').replace(/[\\/:*?"<>|]/g, '_')}.${ext}`;
}

function currentOvisTaskOptions() {
    return {task: 'document_auto', taskOptions: {}, crossPageTables: true};
}

function needsOvisDocumentEnhancement(task) {
    return isOvisOCR3Task(task) && task?.ovisOptions?.crossPageTables
        && Number(task.pageCount || 1) > 1 && task.ovisResult?.enhancement?.status !== 'complete';
}

function archiveOvisOriginalResult(task, result, batchId) {
    if (!isOvisOCR3Task(task) || (!result.originalImages && result.originalMarkdown == null)) return;
    task.ovisResult = {...task.ovisResult};
    if (result.originalImages) {
        task.ovisResult.originalImages = {...task.ovisResult.originalImages};
        for (const [path, payload] of Object.entries(result.originalImages)) {
            task.ovisResult.originalImages[`${batchId}/${path}`] = payload;
        }
    }
    if (result.originalMarkdown != null) {
        task.ovisResult.originalBatchMarkdown = {...task.ovisResult.originalBatchMarkdown};
        task.ovisResult.originalBatchMarkdown[batchId] = result.originalMarkdown;
    }
}

async function enhanceOvisDocument(task, signal = activeOcrAbortController?.signal, checkpoint = saveTask) {
    const options = task.ovisOptions;
    const originalMarkdown = task.ovisResult?.originalMarkdown ?? task.markdown;
    task.ovisResult = {...(task.ovisResult || {}), originalMarkdown,
        enhancement: {status:'processing', warnings:[]}};
    task.ovisEnhancementStatus = 'processing';
    await checkpoint(task);
    refreshTaskUi(task);
    try {
        const pageResults = [...task.ocrResults].sort((a,b) => a.sourcePage-b.sourcePage).map((page) => ({
            pageIndex: Number(page.sourcePage)-1, task: page.task, sourceHash: page.sourceHash, rawOutput: page.rawOutput,
            documentExtras: page.documentExtras
        }));
        const form = new FormData();
        const bytes = await getTaskSourceBytes(task);
        form.append('file', new Blob([bytes], {type:'application/pdf'}), task.name || 'document.pdf');
        form.append('fileType','0');
        form.append('task',options.task === 'crosspage_table' ? 'document_structured' : options.task);
        form.append('taskOptions',JSON.stringify(options.taskOptions));
        form.append('enhanceOnly','true');
        form.append('pageResults',JSON.stringify(pageResults));
        const response = await apiFetch(modelApiUrl(getTaskModel(task)),{method:'POST',body:form,signal});
        if (!response.ok) throw new Error(await responseErrorText(response));
        const result = await response.json();
        if (!result.enhancement || typeof result.markdown !== 'string') throw new Error('跨页重建服务未返回完整结果，请更新模型服务');
        const prepared = prepareBatchResult(result,`${task.id}_enhanced`,{},task);
        task.markdown = prepared.markdown;
        Object.assign(task.images, prepared.images);
        archiveOvisOriginalResult(task, result, `${task.id}_enhanced`);
        task.ovisResult.enhancement = result.enhancement;
        task.ovisEnhancementStatus = result.enhancement.status;
        task.updatedAt = Date.now();
        await checkpoint(task);
        if (result.enhancement.status !== 'complete') throw new Error('跨页表格重建部分完成，原始逐页结果已保留，可单独重试增强阶段');
    } catch (error) {
        task.ovisResult.enhancement = {...task.ovisResult.enhancement, status:'partial',
            warnings:[...(task.ovisResult.enhancement.warnings || []), {message:error.message}]};
        task.ovisEnhancementStatus = 'partial';
        await checkpoint(task);
        throw error;
    }
}

function createId() {
    return `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`;
}
