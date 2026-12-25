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
const PDF_BATCH_RESTORED_STORAGE_KEY = 'pandocr.pdfBatchSizeRestored';
const MODEL_STORAGE_KEY = 'pandocr.selectedModelId';
const API_TOKEN_STORAGE_KEY = 'pandocr.apiToken';
const LANGUAGE_STORAGE_KEY = 'pandocr.language';
const DEFAULT_MODEL_ID = 'paddleocr-vl-1.8';
const DEFAULT_APP_VERSION = '0.2.0';
const DEFAULT_PDF_ZOOM = 1;
const PDF_DEFAULT_PAGE_WIDTH = 595;
const PDF_FIT_WIDTH_GUTTER = 12;
const MAX_DEFAULT_PDF_ZOOM = 1.3;
const SAVE_RETRY_DELAYS_MS = [500, 2000];
const MAX_SAVE_INTERVAL_MS = 60 * 1000;
const MAX_CANVAS_PIXELS = 16 * 1024 * 1024;
const LOW_CONFIDENCE = 0.8;
const MAX_CONSECUTIVE_FAILURES = 3;
// These answers concern the service or the account, not one page.
const SERVICE_ERROR_STATUSES = new Set([401, 403, 404, 409, 429, 503, 507]);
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
let sourcePdfLoadingTask = null;
const pdfSourceTextIndexes = new WeakMap();
const pdfSourceTextJobs = new WeakMap();
let pdfPageFlow = null;
let sourceLinkToken = 0;
let currentPage = 1;
let currentZoom = DEFAULT_PDF_ZOOM;
let pdfDefaultPageWidth = PDF_DEFAULT_PAGE_WIDTH;
let sourceRenderToken = 0;
let sourceObjectUrl = '';
// Task id -> { text, original } for every open or unsaved Markdown editor.
const markdownDrafts = new Map();
let renderedResultTaskId = null;
let renderedMarkdownKey = '';
let renderedOfficialLayoutContext = '';
let renderedPPOCRVisualContext = '';
let renderedJsonKey = '';
let cachedJsonLines = [];
let cachedJsonMaxLineLength = 0;
let cachedTableSource = null;
let cachedTableCount = 0;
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
let modelRuntimeFailures = 0;
let modelSwitchInFlight = false;
let unlimitedOcrBackendSwitchInFlight = false;
let selectedUnlimitedOcrBackend = 'transformers';
let activeOcrAbortController = null;
let tokenPromptDeclined = false;
let taskListState = 'loading';
// Tasks whose text contains what was searched for, with the place in the text.
let taskTextMatches = { keyword: '', excerpts: new Map() };
let taskSearchTimer = null;
let filesBeingRead = 0;
let queueInterrupted = false;
// Task id -> version last seen on the server, and saves that are still running.
const taskRevisions = new Map();
const taskSaves = new Map();
// Recognised documents that exist only in this window because saving failed.
const unsavedTasks = new Set();
let maxUploadBytes = DEFAULT_MAX_UPLOAD_BYTES;
let appMetadata = { version: DEFAULT_APP_VERSION, commit: '' };
let currentLanguage = normalizeLanguage(localStorage.getItem(LANGUAGE_STORAGE_KEY) || I18N_CONFIG.defaultLanguage);
const sourcePdfCache = new Map();
const sourceBytesCache = new Map();
// Where each document was left, on both sides.
const resultScrollByTask = new Map();
const sourcePageByTask = new Map();
const taskRows = new Map();
// The text of rendered blocks as recognized, before formulas are drawn.
const renderedBlockTexts = new WeakMap();
const boundLinkedElements = new WeakSet();
let resultImageRevision = 0;
let renderedLinkContext = '';
let renderedOfficialSourceContext = '';
let streamingTaskId = null;
let lastStreamPosition = null;
let followPaused = false;
let followedScrollTop = 0;
const ppocrLayoutQueue = [];
let ppocrLayoutTimer = null;
let ppocrCorrectionQueue = Promise.resolve();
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
    notice: document.getElementById('notice'),
    taskProblem: document.getElementById('task-problem'),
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
    followBtn: document.getElementById('follow-btn'),
    announcer: document.getElementById('announcer'),
    parsingOptionsHint: document.getElementById('parsing-options-hint'),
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
    // Checking a model that is not running takes seconds. The history does not need it.
    const connecting = checkBackendConnection();
    await loadTasks();
    if (!activeTaskId && !filesBeingRead && tasks.length > 0) {
        await selectTask(tasks[0].id);
    }
    await connecting;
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
        const files = Array.from(event.target.files);
        // Cleared first, so the same file can be chosen again while this one is parsed.
        els.fileInput.value = '';
        await handleFiles(files);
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

    document.addEventListener('paste', async (event) => {
        if (event.target.closest?.('input, textarea, [contenteditable="true"]')) return;
        const files = pastedFiles(event.clipboardData);
        if (files.length === 0) return;
        event.preventDefault();
        await handleFiles(files);
    });

    els.taskSearch.addEventListener('input', () => {
        renderTaskList();
        window.clearTimeout(taskSearchTimer);
        taskSearchTimer = window.setTimeout(searchTaskText, 300);
    });
    els.clearHistoryBtn.addEventListener('click', clearHistory);
    els.startBtn.addEventListener('click', () => {
        if (activeOcrAbortController) {
            activeOcrAbortController.abort();
            updateActionState(getActiveTask());
            return;
        }
        processActiveTask();
    });
    els.retryBtn?.addEventListener('click', retryFailedBatches);
    els.editBtn?.addEventListener('click', startMarkdownEdit);
    window.addEventListener('beforeunload', warnBeforeLeaving);
    els.copyBtn.addEventListener('click', copyActiveResult);
    els.downloadBtn.addEventListener('click', downloadActiveTask);
    els.docxExportBtn?.addEventListener('click', () => downloadTaskServerExport('docx', 'docx', els.docxExportBtn));
    els.xlsxExportBtn?.addEventListener('click', () => downloadTaskServerExport('xlsx', 'xlsx', els.xlsxExportBtn));
    document.addEventListener('keydown', (event) => {
        if (event.key !== 'Escape' || !els.exportMenu?.open) return;
        els.exportMenu.open = false;
        els.exportMenu.querySelector('summary').focus();
    });
    document.addEventListener('click', (event) => {
        if (!els.exportMenu?.open) return;
        const chosen = event.target.closest?.('.export-menu-popover button');
        if (chosen || !els.exportMenu.contains(event.target)) els.exportMenu.open = false;
    });
    els.searchPdfExportBtn?.addEventListener('click', () => downloadTaskServerExport('searchable-pdf', 'searchable.pdf', els.searchPdfExportBtn));
    els.htmlExportBtn?.addEventListener('click', downloadActiveTaskAsHtml);
    els.csvExportBtn?.addEventListener('click', () => downloadTaskServerExport('csv', 'csv', els.csvExportBtn));
    els.prevPageBtn.addEventListener('click', () => changePdfPage(-1));
    els.nextPageBtn.addEventListener('click', () => changePdfPage(1));
    els.zoomInBtn.addEventListener('click', () => changeZoom(0.15));
    els.zoomOutBtn.addEventListener('click', () => changeZoom(-0.15));
    els.resetZoomBtn?.addEventListener('click', resetZoom);
    els.sourceViewer.addEventListener('scroll', handleSourceViewerScroll);
    els.markdownView.addEventListener('scroll', handlePPOCRMarkdownScroll);
    for (const type of ['wheel', 'touchmove', 'pointerdown', 'keydown']) {
        els.sourceViewer.addEventListener(type, pauseFollowing, { passive: true });
    }
    els.followBtn.addEventListener('click', () => {
        setFollowing(true);
        followStreamingResult(lastStreamPosition);
    });
    if (window.ResizeObserver) {
        new ResizeObserver(() => {
            resizePPOCRImage();
            observePdfPages();
        }).observe(els.sourceViewer);
    }
    els.jsonView.addEventListener('scroll', renderVisibleJsonLines);
    els.modelSelect?.addEventListener('change', handleModelSelectionChange);
    els.unlimitedBackendSelect?.addEventListener('change', handleUnlimitedOcrBackendChange);
    els.languageToggle?.addEventListener('click', toggleLanguage);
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
    // Templates match their own pattern, which would look them up forever.
    if (/\{\w+\}/.test(text)) return '';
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
        [/^转换为 PDF 失败：(.+)$/, (detail) => t('转换为 PDF 失败：{detail}', { detail })],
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
        const token = storedApiToken();
        if (token) merged.set('Authorization', `Bearer ${token}`);
    }
    return merged;
}

async function apiFetch(url, options = {}) {
    const usedToken = storedApiToken();
    const send = () => fetch(url, { ...options, headers: authHeaders(options.headers, url) });
    const response = await send();
    if (response.status !== 401 || !isLocalApiUrl(url)) return response;
    let detail = '';
    try {
        detail = String((await response.clone().json())?.detail || '');
    } catch (error) {
        // Non-JSON 401 responses are handled by the normal error path.
    }
    if (detail && detail !== 'Missing or invalid API token') return response;

    // Another request may have asked for the token while this one was waiting.
    if (storedApiToken() !== usedToken) return send();
    if (tokenPromptDeclined) return response;
    // A copied token may carry invisible characters, which no header can hold.
    const token = (window.prompt(t('请输入 PaddleOCR Local API Token')) || '').replace(/[^\x21-\x7e]/g, '');
    if (!token) {
        tokenPromptDeclined = true;
        showNotice(t('需要 API Token 才能继续。'), {
            label: t('输入 Token'),
            run: () => {
                tokenPromptDeclined = false;
                checkBackendConnection();
            }
        });
        return response;
    }
    window.sessionStorage?.setItem(API_TOKEN_STORAGE_KEY, token);
    return send();
}

function storedApiToken() {
    return window.sessionStorage?.getItem(API_TOKEN_STORAGE_KEY) || '';
}

async function responseErrorText(response) {
    const text = await response.text();
    try {
        const { detail } = JSON.parse(text);
        // FastAPI reports invalid fields as a list.
        if (Array.isArray(detail)) return detail.map((item) => item?.msg || String(item)).join('; ');
        return detail || text;
    } catch (error) {
        return text || `HTTP ${response.status}`;
    }
}

async function requestError(response) {
    return Object.assign(new Error(await responseErrorText(response)), { status: response.status });
}

// Problems stay visible until they are closed, whatever else is redrawn.
function showNotice(message, action = null) {
    const text = document.createElement('span');
    text.textContent = message;
    const close = document.createElement('button');
    close.type = 'button';
    close.className = 'notice-close';
    close.setAttribute('aria-label', t('关闭'));
    close.textContent = '×';
    close.addEventListener('click', hideNotice);
    els.notice.replaceChildren(text);
    if (action) {
        const button = document.createElement('button');
        button.type = 'button';
        button.className = 'secondary-button';
        button.textContent = action.label;
        button.addEventListener('click', () => {
            hideNotice();
            action.run();
        });
        els.notice.append(button);
    }
    els.notice.append(close);
    els.notice.classList.remove('hidden');
}

// Tell people who use a screen reader what has changed elsewhere on the page.
function announce(message) {
    els.announcer.textContent = '';
    window.setTimeout(() => { els.announcer.textContent = message; }, 50);
}

function hideNotice() {
    els.notice.classList.add('hidden');
    els.notice.replaceChildren();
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
        if (taskListState === 'error') {
            await loadTasks();
            if (!activeTaskId && !filesBeingRead && tasks.length > 0) await selectTask(tasks[0].id);
        }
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
        modelRuntimeFailures = 0;
        syncSelectedModelWithRuntime();
        syncUnlimitedOcrBackendWithRuntime();
        updateActiveModelDisplay(getActiveTask());
        updateActionState(getActiveTask());
        return modelRuntime;
    } catch (error) {
        if (!silent) console.warn('Model runtime status failed', error);
        modelRuntimeFailures += 1;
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
            capabilities: model.capabilities || null,
            recommendedPdfBatchSize: Number(model.recommendedPdfBatchSize) || null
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
    if (['missing', 'error', 'unhealthy', 'generation-mismatch'].includes(status?.state)) return 'dot error';
    if (status?.state === 'stopped') return 'dot idle';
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
    if (status?.state === 'error' || status?.state === 'unhealthy') return t('{modelName} 运行异常', { modelName });
    if (status?.state === 'generation-mismatch') return t('{modelName} 需要重新部署', { modelName });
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
    // A model can consist of several containers, and any of them may be the one that failed.
    const tail = logs.map((entry) => `${entry.container}:\n${String(entry.tail || '').slice(-2000)}`).join('\n\n');
    return [operation.message, commands.length ? `${t('查看启动日志')}：${commands.join('；')}` : '', tail]
        .filter(Boolean)
        .join('\n');
}

// What the controller is doing, or could not do, for the selected model.
function modelRuntimeNotices() {
    const operation = modelRuntime?.operation;
    if (operation?.targetModelId !== selectedModelId) return [];
    const { action, detail } = operation.progress || {};
    const progress = detail
        ? `${action === 'pull' ? t('正在下载模型镜像') : t('正在构建模型镜像')}：${detail}`
        : '';
    return [progress, operation.warning || ''].filter(Boolean);
}

function renderGpuPreflightPanel() {
    const panel = els.gpuPreflightPanel;
    if (!panel) return;
    const key = JSON.stringify([currentLanguage, selectedModelId, modelRuntime?.operation, modelRuntime?.gpuPreflight,
        modelRuntime?.exclusivityViolation, isModelRuntimeReady(selectedModelId), availableModels.length]);
    // The status is polled. Unchanged text must stay selectable and is not announced again.
    if (panel.dataset.key === key) return;
    panel.dataset.key = key;
    panel.classList.remove('hidden', 'warning', 'error', 'problem');

    const failure = modelRuntimeFailureDetail();
    if (failure) {
        panel.classList.add('error');
        panel.textContent = `${t('模型启动失败')}：${failure}`;
        return;
    }

    const notices = modelRuntimeNotices();
    if (notices.length) panel.classList.add('problem');
    const preflight = modelRuntime?.gpuPreflight;
    if (!preflight) {
        panel.classList.toggle('hidden', !notices.length);
        panel.textContent = notices.join('  |  ');
        return;
    }
    if (preflight.status !== 'ready') {
        panel.classList.add('warning');
        panel.textContent = [...notices, `${t('GPU 显存预检不可用')}：${preflight.reason || t('未检测到 NVIDIA GPU')}`].join('  |  ');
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
    const tooSmall = !compatibility.reason || (gpu.totalMiB || 0) < (compatibility.minimumMiB || 0);
    const unsupported = compatibility.supported !== false ? '' : tooSmall
        ? t('当前模型至少需要 {memory} MiB 显存，不能在此显卡启动', { memory: compatibility.minimumMiB || 0 })
        : t('当前模型不能在此显卡启动：{reason}', { reason: compatibility.reason });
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
    panel.classList.toggle('problem', Boolean(notices.length || unsupported || insufficientFree));
    if (!compatibility.supported || insufficientFree || compatibility.level === 'low-memory') panel.classList.add('warning');
    panel.textContent = [...notices, memory, hardware, runnable, recommendation, unsupported, insufficientFree, lowMemory].filter(Boolean).join('  |  ');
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

function sleep(ms, signal = null) {
    return new Promise((resolve) => {
        const finish = () => {
            window.clearTimeout(timer);
            signal?.removeEventListener('abort', finish);
            resolve();
        };
        const timer = window.setTimeout(finish, ms);
        signal?.addEventListener('abort', finish);
    });
}

async function switchModelRuntime(modelId, { wait = false, signal = null } = {}) {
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
        if (wait) return await waitForModelRuntimeReady(modelId, { signal });
        return true;
    } catch (error) {
        console.error(error);
        els.statusDot.className = 'dot error';
        els.statusText.textContent = t('{modelName} 启动失败', { modelName: modelDisplayName(model) });
        els.statusText.title = modelRuntimeFailureDetail(modelId) || error.message;
        renderGpuPreflightPanel();
        // The panel above the workspace shows the logs of a model that did not start.
        showNotice(error.message || t('模型启动失败'));
        return false;
    } finally {
        modelSwitchInFlight = false;
        updateActiveModelDisplay(getActiveTask());
        updateActionState(getActiveTask());
    }
}

async function deployModelRuntime(modelId, { wait = false, backend = null, signal = null } = {}) {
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
        if (wait) return await waitForModelRuntimeReady(modelId, { timeoutMs: 60 * 60 * 1000, signal });
        return true;
    } catch (error) {
        console.error(error);
        els.statusDot.className = 'dot error';
        els.statusText.textContent = t('{modelName} 下载/部署失败', { modelName: modelDisplayName(model) });
        els.statusText.title = modelRuntimeFailureDetail(modelId) || error.message;
        renderGpuPreflightPanel();
        // The panel above the workspace shows the logs of a model that did not start.
        showNotice(error.message || t('模型启动失败'));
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
        showNotice(`${t('Unlimited-OCR-2 后端切换失败')}：${error.message}`);
        return false;
    } finally {
        unlimitedOcrBackendSwitchInFlight = false;
        updateActiveModelDisplay(getActiveTask());
        updateActionState(getActiveTask());
    }
}

async function waitForModelRuntimeReady(modelId, { timeoutMs = 20 * 60 * 1000, signal = null } = {}) {
    const deadline = Date.now() + timeoutMs;
    while (Date.now() < deadline) {
        await loadModelRuntime({ silent: true });
        if (signal?.aborted) return false;
        if (isModelRuntimeReady(modelId)) return true;
        const operation = modelRuntime?.operation;
        if (operation?.targetModelId === modelId && operation.state === 'error') {
            throw new Error(operation.message || t('模型启动失败'));
        }
        await sleep(2500, signal);
    }
    throw new Error(t('模型启动超时'));
}

async function ensureModelRuntimeReadyForTask(task, model, signal = null) {
    if (isModelRuntimeReady(model.id)) return true;
    if (isModelRuntimeMissing(model.id)) {
        const deployOptions = requestModelDeploymentOptions(model);
        if (deployOptions) {
            const deployed = await deployModelRuntime(model.id, { wait: true, signal, ...deployOptions });
            if (deployed && isModelRuntimeReady(model.id)) return true;
            if (signal?.aborted) showNotice(t('已停止解析。模型会继续在后台启动。'));
        }
        updateActionState(task);
        return false;
    }
    const switched = await switchModelRuntime(model.id, { wait: true, signal });
    if (switched && isModelRuntimeReady(model.id)) return true;
    if (signal?.aborted) {
        showNotice(t('已停止解析。模型会继续在后台启动。'));
    } else if (!modelRuntimeFailureDetail(model.id)) {
        alert(t('{name} 还没有就绪，请稍后再试。', { name: modelDisplayName(model) }));
    }
    updateActionState(task);
    return false;
}

// Show only the options that the selected model takes into account.
function updateParsingOptions(model) {
    const { parsingOptions, layoutOptions } = model.capabilities || {};
    let hiddenCount = 0;
    document.querySelectorAll('.settings-grid [data-option]').forEach((label) => {
        const supported = Array.isArray(parsingOptions)
            ? parsingOptions.includes(label.dataset.option)
            : layoutOptions !== false;
        label.hidden = !supported;
        if (!supported) hiddenCount += 1;
    });
    els.parsingOptionsHint.textContent = [
        hiddenCount ? t('这里只列出 {name} 会用到的选项。', { name: modelDisplayName(model) }) : '',
        t('修改后，下次解析时生效。')
    ].join('');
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
    // One failed poll can be a hiccup. After two, the last known state is stale.
    const disconnected = modelRuntimeFailures >= 2;
    els.statusDot.className = disconnected ? 'dot error' : modelRuntimeDotClass(selectedModel.id);
    els.statusText.textContent = disconnected ? t('与服务断开，正在重连') : modelRuntimeStatusText(selectedModel);
    els.statusText.title = modelRuntimeFailureDetail(selectedModel.id);
    els.activeModelName.textContent = modelShortName(resultModel);
    renderGpuPreflightPanel();
    const ovisPanel = document.getElementById('ovis-document-hint');
    if (ovisPanel) ovisPanel.hidden = selectedModel.id !== OVIS_OCR_MODEL_ID || selectedModel.managed === false;
    updateParsingOptions(selectedModel);
}

function applySelectedModelToTask(task, model = getSelectedModel()) {
    task.modelId = model.id;
    task.modelName = modelDisplayName(model);
    task.modelEndpoint = model.endpoint;
    return model;
}

function saveTask(task, { includeResults = true } = {}) {
    syncTaskCompletedPages(task);
    // One at a time: two saves of this window must not look like two windows.
    const saving = (taskSaves.get(task.id) || Promise.resolve())
        .then(() => saveTaskToServer(task, { includeResults }));
    const settled = saving.catch(() => {}).then(() => {
        if (taskSaves.get(task.id) === settled) taskSaves.delete(task.id);
    });
    taskSaves.set(task.id, settled);
    return saving;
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
    let overwrite = false;
    for (let attempt = 0; ; attempt += 1) {
        const payload = taskForPersistence(task, { includeResults });
        payload.revision = overwrite ? undefined : taskRevisions.get(task.id) || 0;
        let detail;
        let temporary = true;
        try {
            const response = await apiFetch(`${API_BASE}/tasks/${encodeURIComponent(task.id)}`, {
                method: 'PUT',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload)
            });
            if (response.ok) {
                const saved = await response.json?.().catch(() => null);
                taskRevisions.set(task.id, saved?.task?.revision || 0);
                if (includeResults) unsavedTasks.delete(task.id);
                return;
            }
            if (response.status === 409 && !overwrite) {
                if (confirm(t('“{name}”已在其他窗口修改。要用这个窗口的内容覆盖吗？取消会保留那边的内容。', {
                    name: taskDisplayName(task)
                }))) {
                    overwrite = true;
                    continue;
                }
                throw Object.assign(new Error(t('没有保存。请刷新页面，查看其他窗口的修改。')), { rejected: true });
            }
            if (response.status === 410) {
                throw Object.assign(new Error(t('这个任务已在其他窗口删除。')), { rejected: true });
            }
            detail = await responseErrorText(response);
            temporary = response.status >= 500 && response.status !== 507;
        } catch (error) {
            if (error.rejected) throw error;
            detail = error.message;
        }
        if (!temporary || attempt >= SAVE_RETRY_DELAYS_MS.length) {
            throw new Error(t('保存本地任务失败：{detail}', { detail }));
        }
        await sleep(SAVE_RETRY_DELAYS_MS[attempt]);
    }
}

function reportUnsavedTask(task, error) {
    unsavedTasks.add(task.id);
    showNotice(t('“{name}”的识别结果还没有保存，请不要关闭页面。{detail}', {
        name: taskDisplayName(task), detail: error.message
    }), {
        label: t('重新保存'),
        run: () => saveTask(task).catch((failure) => reportUnsavedTask(task, failure))
    });
}

async function loadTasks() {
    taskListState = 'loading';
    renderTaskList();
    try {
        const stored = await loadServerTasks();
        // Files added while the list was loading are already here and newer.
        const added = stored.filter((task) => !tasks.some((item) => item.id === task.id));
        added.forEach((task) => taskRevisions.set(task.id, task.revision || 0));
        tasks = dedupeTasks([...tasks, ...added.map(reconcileTaskStatus)]);
        taskListState = 'ready';
    } catch (error) {
        console.warn('读取本地任务目录失败', error);
        taskListState = 'error';
    }
    renderTaskList();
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

async function loadServerTasks(keyword = '') {
    const response = await apiFetch(`${API_BASE}/tasks${keyword ? `?q=${encodeURIComponent(keyword)}` : ''}`);
    if (!response.ok) throw await requestError(response);
    const data = await response.json();
    return data.tasks || [];
}

async function loadTaskFromServer(taskId) {
    const response = await apiFetch(`${API_BASE}/tasks/${encodeURIComponent(taskId)}`);
    if (!response.ok) {
        throw new Error(t('读取本地任务失败：{detail}', { detail: await responseErrorText(response) }));
    }
    const task = await response.json();
    taskRevisions.set(taskId, task.revision || 0);
    return reconcileTaskStatus(task);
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
    return (await response.json?.().catch(() => null))?.kept || [];
}

async function deleteTaskById(taskId) {
    const response = await apiFetch(`${API_BASE}/tasks/${encodeURIComponent(taskId)}`, { method: 'DELETE' });
    if (!response.ok) {
        throw new Error(t('删除本地任务失败：{detail}', { detail: await responseErrorText(response) }));
    }
}

// Every screenshot is called image.png. The time tells them apart in the history.
function pastedFiles(clipboard) {
    return Array.from(clipboard?.files || [], (file) => {
        if (!/^image\.\w+$/i.test(file.name)) return file;
        const time = new Date().toLocaleString(currentLanguage, { hour12: false }).replace(/[/:]/g, '-');
        return new File([file], `${t('粘贴的图片')} ${time}${file.name.slice(5)}`, { type: file.type });
    });
}

async function handleFiles(files) {
    if (!files || files.length === 0) return [];

    const previousActiveTaskId = activeTaskId;
    const fileList = Array.from(files);
    hideNotice();
    showIncomingFileState(fileList);
    filesBeingRead += 1;
    let results;
    try {
        results = await settleUploads(fileList, createTaskFromFile);
    } finally {
        filesBeingRead -= 1;
    }
    const newTasks = results
        .filter((result) => result.status === 'fulfilled')
        .map((result) => result.value);
    const problems = results.flatMap((result, index) => (
        result.status === 'rejected' ? [`${fileList[index].name}：${uploadErrorText(result.reason)}`] : []
    ));
    if (problems.length > 0) {
        console.warn('Some files could not be added', problems);
        showNotice(`${t('这些文件没有添加：')}\n${problems.join('\n')}`);
    }
    if (newTasks.length === 0) {
        if (activeTaskId) return;
        if (previousActiveTaskId && tasks.some((task) => task.id === previousActiveTaskId)) {
            await selectTask(previousActiveTaskId);
        } else {
            resetWorkbench();
        }
        return;
    }

    tasks = [...newTasks, ...tasks];
    // The preview may take a while, and stands still in a background tab.
    const preview = activeTaskId ? renderTaskList() : selectTask(newTasks[0].id);
    // A task that was deleted in the meantime must not be written again.
    const saveResults = await settleUploads(newTasks, (task) => tasks.includes(task) ? saveTask(task) : null);
    saveResults.forEach((result, index) => {
        if (result.status === 'rejected') reportUnsavedTask(newTasks[index], result.reason);
    });

    await processQueue(newTasks);
    await preview;
}

// Parse uploaded files one after another. Stopping one, or having no model to
// parse it with, holds back the rest instead of asking again for every file.
async function processQueue(queue) {
    const waiting = () => queue.filter((task) => tasks.includes(task) && task.status === 'pending');
    while (waiting().length > 0) {
        // Uploads remain enabled during OCR, including a manually started reparse.
        while (processingDone) await processingDone;
        const [task] = waiting();
        if (!task) return;
        queue = queue.filter((item) => item !== task);
        queueInterrupted = false;
        await processTask(task, { confirmCompleted: false });
        const count = waiting().length;
        if (queueInterrupted && count > 0) {
            showNotice(t('还有 {count} 个文件没有解析。', { count }), { label: t('继续解析'), run: () => processQueue(queue) });
            return;
        }
    }
}

function uploadErrorText(error) {
    if (error?.name === 'PasswordException') return t('文件需要打开密码，请先去除密码。');
    if (error?.name === 'InvalidPDFException') return t('PDF 文件已损坏。');
    return error?.message || String(error || t('文件读取失败'));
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
    releaseSourcePreview();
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
    // Browsers cannot show TIFF, and a scan often has several pages.
    const convertedExts = ['ppt', 'pptx', 'doc', 'docx', 'tif', 'tiff'];
    const imageExts = ['png', 'jpg', 'jpeg', 'bmp', 'webp', 'gif'];

    if (convertedExts.includes(ext)) {
        const converted = await convertToPdf(file);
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

    throw new Error(t('不支持的文件格式'));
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

// Without these files PDF.js leaves JPEG 2000, JBIG2 and fax scans, and text in
// fonts that are not embedded, blank and only logs a console warning.
function openPdfDocument(source) {
    const assets = '/static/vendor/pdfjs/';
    return pdfjsLib.getDocument({
        ...source,
        cMapUrl: `${assets}cmaps/`,
        cMapPacked: true,
        standardFontDataUrl: `${assets}standard_fonts/`,
        wasmUrl: `${assets}wasm/`,
        iccUrl: `${assets}iccs/`
    });
}

// Dropping the reference is not enough: PDF.js keeps a worker, the whole file
// and its decoded images for every document until its loading task is destroyed.
function closePdfDocument(loadingTask) {
    // Destroying a document that failed or is still loading can reject.
    Promise.resolve(loadingTask?.destroy?.()).catch(() => {});
}

async function createPdfTask(fileOrBlob, name, extra = {}) {
    const id = createId();
    const loadingTask = openPdfDocument({ data: await fileOrBlob.arrayBuffer() });
    let pageCount;
    try {
        pageCount = (await loadingTask.promise).numPages;
    } finally {
        closePdfDocument(loadingTask);
    }
    // Only documents that can be opened are stored.
    const sourceUrl = await uploadTaskSource(id, fileOrBlob, name, 'application/pdf');
    const pdfBatchSize = getPdfBatchSizeForModel(selectedModelId);
    const batches = createPdfBatchDescriptors(pageCount, pdfBatchSize);

    const now = Date.now();
    const task = {
        id,
        name,
        sourceKind: extra.sourceKind || 'pdf',
        originalName: extra.originalName || name,
        mimeType: 'application/pdf',
        size: fileOrBlob.size,
        createdAt: now,
        updatedAt: now,
        status: 'pending',
        pageCount,
        pdfBatchSize,
        sourceUrl,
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

async function convertToPdf(file) {
    assertUploadWithinLimit(file);
    const formData = new FormData();
    formData.append('file', file);
    const response = await apiFetch(`${API_BASE}/convert/to-pdf`, {
        method: 'POST',
        body: formData
    });
    if (!response.ok) {
        const detail = await responseErrorText(response);
        throw new Error(t('转换为 PDF 失败：{detail}', { detail }));
    }
    return { blob: await response.blob() };
}

function taskDisplayName(task) {
    return String(task.name || task.originalName || task.id || '');
}

async function searchTaskText() {
    const keyword = els.taskSearch.value.trim().toLowerCase();
    if (keyword === taskTextMatches.keyword) return;
    // One letter is found in nearly every document.
    const wanted = keyword.length > 1 || /[^\x00-\x7f]/.test(keyword);
    let found = [];
    try {
        if (wanted) found = (await loadServerTasks(keyword)).filter((task) => task.excerpt);
    } catch (error) {
        console.warn('The text of the tasks could not be searched', error);
        return;
    }
    // The answer to an earlier keyword may arrive late.
    if (keyword !== els.taskSearch.value.trim().toLowerCase()) return;
    taskTextMatches = { keyword, excerpts: new Map(found.map((task) => [task.id, task.excerpt])) };
    renderTaskList();
}

function renderTaskList() {
    const keyword = els.taskSearch.value.trim().toLowerCase();
    const excerpts = taskTextMatches.keyword === keyword ? taskTextMatches.excerpts : new Map();
    const focused = document.activeElement;
    const priorRow = focused?.closest('.task-item');
    const visibleTasks = tasks.filter((task) => {
        if (activeFilter === 'done' && task.status !== 'completed') return false;
        return !keyword || excerpts.has(task.id) || taskDisplayName(task).toLowerCase().includes(keyword);
    });

    if (visibleTasks.length === 0) {
        const empty = document.createElement('div');
        empty.className = 'task-empty';
        empty.textContent = taskListState === 'loading' ? t('正在加载历史任务...')
            : taskListState === 'error' ? t('历史任务加载失败') : t('暂无任务');
        if (taskListState === 'error') {
            const retry = document.createElement('button');
            retry.type = 'button';
            retry.className = 'secondary-button';
            retry.textContent = t('重试');
            retry.addEventListener('click', loadTasks);
            empty.append(retry);
        }
        els.taskList.replaceChildren(empty);
        if (priorRow) els.taskSearch.focus();
        return;
    }

    for (const id of taskRows.keys()) {
        if (!tasks.some((task) => task.id === id)) taskRows.delete(id);
    }
    const rows = visibleTasks.map((task) => {
        if (!taskRows.has(task.id)) taskRows.set(task.id, createTaskRow(task.id));
        return updateTaskRow(taskRows.get(task.id), task, excerpts.get(task.id));
    });
    // Rows that stay in place keep their focus and pointer state.
    rows.forEach((row, index) => {
        if (els.taskList.children[index] !== row) els.taskList.insertBefore(row, els.taskList.children[index] || null);
    });
    while (els.taskList.children.length > rows.length) els.taskList.lastElementChild.remove();
    if (priorRow && document.activeElement !== focused) {
        (focused.isConnected ? focused : els.taskList.querySelector('.task-open')).focus();
    }
}

function createTaskRow(taskId) {
    const row = els.taskTemplate.content.cloneNode(true).querySelector('.task-item');
    row.dataset.taskId = taskId;
    row.querySelector('.task-open').addEventListener('click', () => selectTask(taskId));
    row.querySelector('.task-delete').addEventListener('click', () => deleteTask(taskId));
    return row;
}

function updateTaskRow(row, task, excerpt = '') {
    const name = taskDisplayName(task);
    const state = {
        className: `task-item status-${taskVisualStatus(task)}${task.id === activeTaskId ? ' active' : ''}`,
        icon: task.sourceKind === 'image' ? 'image' : 'document',
        name,
        meta: excerpt || `${formatDate(task.updatedAt)} · ${formatPageCount(task.pageCount || 1)}`,
        state: statusText(task),
        deleteLabel: `${t('删除任务')} ${name}`,
        locked: task.id === processingTaskId
    };
    const signature = JSON.stringify(state);
    if (row.signature === signature) return row;
    row.signature = signature;
    row.className = state.className;
    row.querySelector('.task-icon').innerHTML = taskIcon(task);
    row.querySelector('.task-name').textContent = state.name;
    row.querySelector('.task-meta').textContent = state.meta;
    row.querySelector('.task-state').textContent = state.state;
    const openButton = row.querySelector('.task-open');
    if (task.id === activeTaskId) openButton.setAttribute('aria-current', 'true');
    else openButton.removeAttribute('aria-current');
    const deleteButton = row.querySelector('.task-delete');
    deleteButton.title = t('删除任务');
    deleteButton.setAttribute('aria-label', state.deleteLabel);
    deleteButton.disabled = state.locked;
    return row;
}

async function deleteTask(taskId) {
    const task = tasks.find((item) => item.id === taskId);
    if (!task) return;
    if (processingTaskId === taskId || (task.status === 'processing' && !shouldResumeTask(task))) {
        alert(t('当前文件正在解析中，完成后再删除。'));
        return;
    }
    if (!confirm(t('确定要删除“{name}”吗？当前操作不可回撤。', { name: taskDisplayName(task) }))) return;

    const wasActive = activeTaskId === taskId;
    try {
        // A save that is still running would otherwise write the task again.
        await taskSaves.get(taskId);
        await deleteTaskById(taskId);
    } catch (error) {
        console.error(error);
        alert(error.message || t('删除失败，请稍后重试。'));
        return;
    }
    tasks = tasks.filter((item) => item.id !== taskId);
    forgetTask(taskId);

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

function forgetTask(taskId) {
    markdownDrafts.delete(taskId);
    taskRevisions.delete(taskId);
    unsavedTasks.delete(taskId);
    sourcePageByTask.delete(taskId);
    resultScrollByTask.delete(taskId);
    releaseTaskSource(taskId);
}

function releaseTaskSource(taskId) {
    sourcePdfCache.delete(taskId);
    sourceBytesCache.delete(taskId);
}

async function selectTask(taskId) {
    activeTaskId = taskId;
    renderTaskList();
    let task;
    try {
        task = await ensureTaskLoaded(taskId);
    } catch (error) {
        console.error(error);
        if (activeTaskId !== taskId) return;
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
        els.markdownView.innerHTML = `<div class="empty-result">${escapeHtml(t('正在加载原文件...'))}</div>`;
    }
    updateActionState(task);
    try {
        await renderSource(task);
    } catch (error) {
        // A preview problem must not stop an upload from being saved and parsed.
        console.error(error);
        if (activeTaskId !== taskId) return;
        els.sourceViewer.innerHTML = `<div class="empty-result">${escapeHtml(t('源文件预览失败：{detail}', { detail: error?.message || String(error) }))}</div>`;
    }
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

function releaseSourcePreview() {
    if (sourceObjectUrl) URL.revokeObjectURL(sourceObjectUrl);
    sourceObjectUrl = '';
    stopPdfPageFlow();
    closePdfDocument(sourcePdfLoadingTask);
    sourcePdfLoadingTask = null;
    currentPdf = null;
}

// An <img> cannot send the API token, so protected images are fetched first.
async function sourceImageUrl(task) {
    if (task.sourceDataUrl) return task.sourceDataUrl;
    if (!authHeaders({}, task.sourceUrl).has('Authorization')) return task.sourceUrl;
    const response = await apiFetch(task.sourceUrl);
    if (!response.ok) throw new Error(await responseErrorText(response));
    return URL.createObjectURL(await response.blob());
}

async function renderSource(task) {
    const renderToken = ++sourceRenderToken;
    releaseSourcePreview();
    els.pdfControls.classList.add('hidden');
    els.sourceViewer.innerHTML = '';
    els.sourceViewer.scrollTop = 0;
    els.sourceViewer.scrollLeft = 0;
    els.markdownView.scrollLeft = 0;

    if (task.sourceKind === 'image') {
        const imageUrl = await sourceImageUrl(task);
        const isObjectUrl = imageUrl.startsWith('blob:');
        if (renderToken !== sourceRenderToken) {
            if (isObjectUrl) URL.revokeObjectURL(imageUrl);
            return;
        }
        if (isObjectUrl) sourceObjectUrl = imageUrl;
        const wrap = document.createElement('div');
        wrap.className = 'source-image-wrap';
        wrap.dataset.page = '1';
        const imageBox = document.createElement('div');
        imageBox.className = 'source-image-box';
        const img = document.createElement('img');
        img.className = 'source-image';
        img.alt = task.name || t('源文件');
        img.src = imageUrl;
        imageBox.appendChild(img);
        const highlightLayer = document.createElement('div');
        highlightLayer.className = 'pdf-highlight-layer';
        imageBox.appendChild(highlightLayer);
        wrap.appendChild(imageBox);
        els.sourceViewer.appendChild(wrap);
        await waitForImageReady(img);
        return;
    }

    // The page belongs to the document. Come back to where it was left.
    currentPage = Math.min(Math.max(sourcePageByTask.get(task.id) || 1, 1), task.pageCount || 1);
    els.pdfControls.classList.remove('hidden');
    const loadingTask = openPdfDocument(task.sourceDataUrl
        ? { data: dataUrlToUint8Array(task.sourceDataUrl) }
        : { url: task.sourceUrl, httpHeaders: Object.fromEntries(authHeaders({}, task.sourceUrl)) });
    sourcePdfLoadingTask = loadingTask;
    try {
        const pdf = await loadingTask.promise;
        if (renderToken !== sourceRenderToken) return;
        const firstPage = await pdf.getPage(1);
        if (renderToken !== sourceRenderToken) return;
        pdfDefaultPageWidth = firstPage.getViewport({ scale: 1 }).width || PDF_DEFAULT_PAGE_WIDTH;
        currentZoom = getDefaultPdfZoom();
        currentPdf = pdf;
    } catch (error) {
        // Switching tasks closes the document, which aborts a load in progress.
        if (renderToken !== sourceRenderToken) return;
        releaseSourcePreview();
        throw error;
    }
    await renderPdfDocument(renderToken);
}

async function renderPdfDocument(renderToken = sourceRenderToken, scrollAnchor = null) {
    if (renderToken !== sourceRenderToken) return;
    if (!currentPdf) return;
    try {
        await renderPdfPages(renderToken, scrollAnchor);
    } catch (error) {
        // The document may be closed, or the pages drawn again, during rendering.
        if (renderToken === sourceRenderToken) throw error;
    }
}

async function renderPdfPages(renderToken, scrollAnchor) {
    const pdf = currentPdf;
    currentPage = Math.min(Math.max(currentPage, 1), pdf.numPages);
    updatePdfControls();
    // Every page gets its real size before any is drawn, so scrolling, links and
    // highlights work for the whole document at once.
    const pages = await Promise.all(Array.from({ length: pdf.numPages }, (_, index) => pdf.getPage(index + 1)));
    if (renderToken !== sourceRenderToken) return;
    const previousPages = pdfPageFlow?.pdf === pdf ? pdfPageFlow.pages : [];
    stopPdfPageFlow();
    const flow = document.createElement('div');
    flow.className = 'pdf-document-flow';
    const pageFlow = { pdf, observer: null, drawing: null, pages: pages.map((page, index) => {
        const viewport = page.getViewport({ scale: currentZoom });
        // While zooming, the previous bitmap is stretched until the new one is ready.
        const canvas = previousPages[index]?.canvas || document.createElement('canvas');
        if (!previousPages[index]) canvas.width = canvas.height = 0;
        sizePdfCanvas(canvas, viewport);
        const wrap = document.createElement('div');
        wrap.className = 'pdf-page-wrap';
        wrap.dataset.page = String(index + 1);
        const canvasBox = document.createElement('div');
        canvasBox.className = 'pdf-canvas-box';
        canvasBox.appendChild(canvas);
        const highlightLayer = document.createElement('div');
        highlightLayer.className = 'pdf-highlight-layer';
        canvasBox.appendChild(highlightLayer);
        wrap.appendChild(canvasBox);
        flow.appendChild(wrap);
        return { page, viewport, canvas, wrap, number: index + 1, visible: false, drawn: false, renderTask: null };
    }) };
    pdfPageFlow = pageFlow;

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

    if (!window.IntersectionObserver) {
        pageFlow.pages.forEach((view) => { view.visible = true; });
        await drawVisiblePdfPages(pageFlow);
        return;
    }
    observePdfPages();
}

// Draw the pages on screen and one screen above and below, and free the rest.
function observePdfPages() {
    const pageFlow = pdfPageFlow;
    if (!pageFlow || !window.IntersectionObserver) return;
    // On narrow screens the viewer is as tall as the document and the window scrolls.
    const root = els.sourceViewer.clientHeight > window.innerHeight ? null : els.sourceViewer;
    if (pageFlow.observer && pageFlow.observedRoot === root) return;
    pageFlow.observer?.disconnect();
    pageFlow.observedRoot = root;
    pageFlow.observer = new IntersectionObserver((entries) => {
        entries.forEach((entry) => {
            const view = pageFlow.pages[Number(entry.target.dataset.page) - 1];
            view.visible = entry.isIntersecting;
            if (!view.visible) releasePdfPage(view);
        });
        drawVisiblePdfPages(pageFlow);
    }, { root, rootMargin: '100% 0px' });
    pageFlow.pages.forEach((view) => pageFlow.observer.observe(view.wrap));
}

function sizePdfCanvas(canvas, viewport) {
    canvas.style.width = `${Math.floor(viewport.width)}px`;
    canvas.style.height = `${Math.floor(viewport.height)}px`;
}

// Draw as many pixels as the screen shows, within the size browsers can hold.
function canvasPixelRatio({ width, height }) {
    return Math.min(window.devicePixelRatio || 1, Math.sqrt(MAX_CANVAS_PIXELS / Math.max(width * height, 1)));
}

function releasePdfPage(view) {
    view.renderTask?.cancel?.();
    view.drawn = false;
    view.canvas.width = view.canvas.height = 0;
}

function stopPdfPageFlow() {
    pdfPageFlow?.observer?.disconnect();
    pdfPageFlow?.pages.forEach((view) => view.renderTask?.cancel?.());
    pdfPageFlow = null;
}

// One page is drawn at a time, the one nearest to the current page first.
function drawVisiblePdfPages(pageFlow) {
    pageFlow.drawing ||= (async () => {
        while (pageFlow === pdfPageFlow) {
            const view = pageFlow.pages.filter((item) => item.visible && !item.drawn)
                .sort((a, b) => Math.abs(a.number - currentPage) - Math.abs(b.number - currentPage))[0];
            if (!view) break;
            await drawPdfPage(view, pageFlow);
        }
    })().finally(() => { pageFlow.drawing = null; });
    return pageFlow.drawing;
}

async function drawPdfPage(view, pageFlow) {
    const canvas = document.createElement('canvas');
    const { page, viewport } = view;
    const ratio = canvasPixelRatio(viewport);
    canvas.width = Math.floor(viewport.width * ratio);
    canvas.height = Math.floor(viewport.height * ratio);
    sizePdfCanvas(canvas, viewport);
    let failure = null;
    try {
        view.renderTask = page.render({
            canvasContext: canvas.getContext('2d'),
            viewport,
            transform: ratio === 1 ? null : [ratio, 0, 0, ratio, 0, 0]
        });
        await view.renderTask.promise;
    } catch (error) {
        failure = error;
    }
    view.renderTask = null;
    page.cleanup?.();
    // The page was scrolled away, or the document was closed or zoomed.
    if (pageFlow !== pdfPageFlow || !view.visible) return;
    view.wrap.querySelector('.pdf-page-error')?.remove();
    if (failure) {
        console.error(failure);
        const message = document.createElement('div');
        message.className = 'pdf-page-error';
        message.textContent = t('源文件预览失败：{detail}', { detail: failure.message || String(failure) });
        view.canvas.after(message);
    } else {
        view.canvas.replaceWith(canvas);
        view.canvas = canvas;
    }
    view.drawn = true;
}

// Text positions are only read for OvisOCR3 links, so they are collected on demand.
function indexPdfSourceText(pdf) {
    const pageCount = pdf.numPages;
    if (!pdfSourceTextJobs.has(pdf)) {
        pdfSourceTextJobs.set(pdf, (async () => {
            const indexes = new Map();
            for (let pageNumber = 1; pageNumber <= pageCount && pdf === currentPdf; pageNumber += 1) {
                try {
                    const page = await pdf.getPage(pageNumber);
                    indexes.set(pageNumber, buildPdfTextIndex(await page.getTextContent(), page.getViewport({ scale: 1 })));
                } catch {
                    // Scanned or damaged text layers still use the parser's coordinates.
                    indexes.set(pageNumber, null);
                }
            }
            if (pdf === currentPdf) pdfSourceTextIndexes.set(pdf, indexes);
        })());
    }
    return pdfSourceTextJobs.get(pdf);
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
        task.ocrResults?.length || 0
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
    renderedLinkContext = '';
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

    let restored = null;
    const restore = () => {
        // The user has scrolled since. Leave them where they went.
        if (restored !== null && Math.abs(state.element.scrollTop - restored) > 2) return;
        const maxScrollTop = Math.max(0, state.element.scrollHeight - state.element.clientHeight);
        state.element.scrollTop = state.stickToBottom
            ? maxScrollTop
            : Math.min(state.scrollTop, maxScrollTop);
        const maxScrollLeft = Math.max(0, state.element.scrollWidth - state.element.clientWidth);
        state.element.scrollLeft = Math.min(state.scrollLeft || 0, maxScrollLeft);
        restored = state.element.scrollTop;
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
    updateFollowButton();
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

    if (activeResultView === 'markdown' && keepMarkdownEditorOpen(task)) return;

    const isSameRenderedTask = renderedResultTaskId === task.id;
    let scrollState = preserveScroll && isSameRenderedTask
        ? captureResultScrollState()
        : null;

    if (!isSameRenderedTask) {
        resetResultRenderCache(task.id);
        resetResultScrollPositions();
        const scrollTop = resultScrollByTask.get(task.id);
        if (scrollTop && activeResultView === 'markdown') {
            scrollState = { element: els.markdownView, scrollTop, scrollLeft: 0, stickToBottom: false };
        }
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

    const parts = markdownParts(task);
    if (!parts.length) {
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
    const fresh = renderMarkdownParts(task, parts);
    // Text that is still arriving has no positions yet.
    const linkContext = [
        task.id, sourceRenderToken, currentZoom, currentLanguage, task.ocrResults?.length || 0,
        ...parts.filter((part) => !part.streaming).map((part) => part.key)
    ].join(':');
    if (renderedLinkContext !== linkContext) {
        linkMarkdownToSourceBlocks(task);
        renderedLinkContext = linkContext;
    }
    renderedMarkdownKey = markdownKey;
    if (!isPlainTextTask(task)) fresh.forEach((part) => renderMathWhenReady(part));
    warmJsonResultCache(task);
    restoreResultScrollState(scrollState);
}

// While a document is being parsed, every batch is a part of its own. Text that
// arrives for one batch then leaves the others as they are. The finished
// document is rendered as a whole, because a list may span two batches.
function markdownParts(task) {
    const whole = { markdown: visibleTaskMarkdown(task), streaming: streamingTaskId === task.id };
    let parts = [whole];
    if (task.status === 'processing' && !task.manualEditedAt) {
        const batches = (task.batches || []).filter((batch) => batch.markdown);
        const joined = joinTaskBatchMarkdown(task, batches.map((batch) => batch.markdown));
        if (joined.trim() === whole.markdown.trim()) {
            parts = batches.map((batch) => ({
                markdown: stripStreamStatusMarkdown(batch.markdown),
                streaming: batch.status === 'processing'
            }));
        }
    }
    return parts.filter((part) => normalizeOCRMarkdown(part.markdown, task).trim()).map((part) => ({
        ...part,
        key: [
            part.markdown.length, hashString(part.markdown), currentLanguage,
            part.streaming || parts.length === 1 ? resultImageRevision : ''
        ].join(':')
    }));
}

function renderMarkdownParts(task, parts) {
    let existing = Array.from(els.markdownView.children);
    if (!existing.every((element) => element.classList.contains('markdown-part'))) {
        clearSourceHighlight();
        clearSourceHotspots();
        els.markdownView.replaceChildren();
        renderedLinkContext = '';
        existing = [];
    }
    const fresh = [];
    parts.forEach(({ markdown, key }, index) => {
        if (existing[index]?.dataset.partKey === key) return;
        const element = document.createElement('div');
        element.className = 'markdown-part';
        element.dataset.partKey = key;
        element.innerHTML = renderTaskHtml(task, markdown);
        if (existing[index]) existing[index].replaceWith(element);
        else els.markdownView.append(element);
        for (const block of collectMarkdownBlockElements(element)) renderedBlockTexts.set(block, readBlockText(block));
        fresh.push(element);
    });
    existing.slice(parts.length).forEach((element) => element.remove());
    return fresh;
}

const TEXT_BREAKS = new Set(['BR', 'TD', 'TH', 'TR', 'LI', 'P', 'DIV', 'H1', 'H2', 'H3', 'H4', 'H5', 'H6']);

// Like innerText, without making the browser lay out the whole document.
function readBlockText(node) {
    let text = '';
    for (const child of node.childNodes) {
        if (child.nodeType === Node.TEXT_NODE) text += child.data;
        else if (child.nodeType === Node.ELEMENT_NODE) {
            text += readBlockText(child) + (TEXT_BREAKS.has(child.tagName) ? ' ' : '');
        }
    }
    return text;
}

function blockText(element) {
    return renderedBlockTexts.get(element) ?? readBlockText(element);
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

// The service calls itself "ovisocr3". The model id kept its earlier name.
function parserId(value) {
    const name = String(value || '').toLowerCase();
    return name === 'ovisocr3' ? OVIS_OCR_MODEL_ID : name;
}

function isOvisOCR3Task(task) {
    return parserId(task?.modelId) === OVIS_OCR_MODEL_ID
        || Boolean(task?.ocrResults?.some((pageResult) => parserId(pageResult?.parser) === OVIS_OCR_MODEL_ID));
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
    updatePPOCRNotes(flow, pages);
    pages.slice(startIndex).forEach((page, offset) => {
        const pageIndex = startIndex + offset;
        const element = createPPOCRVisualPage(page, pageIndex, expectedKeys[pageIndex]);
        flow.appendChild(element);
        if (element.pendingLayout) ppocrLayoutQueue.push(element);
    });
    layoutPendingPPOCRPages();
    renderedMarkdownKey = markdownKey;
    restoreResultScrollState(visualScrollState);
}

// Fitting thousands of lines takes seconds. Work in short turns, so that the
// first pages appear at once and the window keeps responding.
function layoutPendingPPOCRPages() {
    const deadline = performance.now() + 30;
    while (ppocrLayoutQueue.length > 0 && performance.now() < deadline) {
        const element = ppocrLayoutQueue.shift();
        if (element.isConnected) element.pendingLayout();
        element.pendingLayout = null;
    }
    if (ppocrLayoutQueue.length > 0) {
        window.clearTimeout(ppocrLayoutTimer);
        ppocrLayoutTimer = window.setTimeout(layoutPendingPPOCRPages, 0);
    }
}

function updatePPOCRNotes(flow, pages) {
    const notes = [];
    const uncertain = pages.reduce((count, page) => count + page.lines.filter(isLowConfidenceLine).length, 0);
    if (uncertain > 0) {
        notes.push(t('有 {count} 行文字的识别置信度低于 80%，已用黄色标出，请对照原件核对。', { count: uncertain }));
    }
    if (pages.some((page) => page.angle === null)) {
        notes.push(t('页面做过文档矫正，文字位置和原件不同，所以不在原件上标出对应位置。'));
    }
    flow.querySelectorAll(':scope > .ocr-visual-note').forEach((note) => note.remove());
    flow.prepend(...notes.map((text) => {
        const note = document.createElement('p');
        note.className = 'ocr-visual-note';
        note.textContent = text;
        return note;
    }));
}

function isLowConfidenceLine(line) {
    return !line.corrected && typeof line.score === 'number' && line.score < LOW_CONFIDENCE;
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
        page.width || '',
        String(page.angle),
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
                width: Number(pageResult?.width) || 0,
                height: Number(pageResult?.height) || 0,
                angle: ppocrPageAngle(pageResult),
                lines
            };
        })
        .filter((page) => page.pageImage || page.width || page.lines.length > 0)
        .sort((a, b) => (a.pageNumber - b.pageNumber) || (a.index - b.index));
}

// The counter-clockwise turn applied before reading, as in ocr_text_layer.py.
// null means the page was flattened, which has no inverse.
function ppocrPageAngle(pageResult) {
    const info = pageResult?.prunedResult?.doc_preprocessor_res || pageResult?.doc_preprocessor_res;
    if (info?.model_settings?.use_doc_unwarping) return null;
    return [90, 180, 270].includes(info?.angle) ? info.angle : 0;
}

function isSidewaysPage(page) {
    return page?.angle === 90 || page?.angle === 270;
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
        corrected: line.originalText !== undefined,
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

    // Pictures of older tasks show the page before it was turned.
    if (page.pageImage && !isSidewaysPage(page) && !page.width) {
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
            createPPOCRTextOnlyLayer(stage, page.lines, toolbar, page);
        }, { once: true });
        if (displaySize) {
            applyPPOCRStageDisplaySize(stage, displaySize.width, displaySize.height, img);
        }
        stage.appendChild(img);
        img.src = imageValueToSrc(page.pageImage);
    } else if (page.width && page.height) {
        // Lines can only be fitted once the page is part of the document.
        pageElement.pendingLayout = () => {
            stage.classList.remove('loading');
            layoutPPOCRTextLayer(stage, page, page.width, page.height, toolbar);
        };
    } else {
        stage.classList.remove('loading');
        createPPOCRTextOnlyLayer(stage, page.lines, toolbar, page);
    }

    return pageElement;
}

function getPPOCRPageDisplaySize(page) {
    const { width, height } = getSourcePageDisplaySize(page.pageNumber) || {};
    if (width && height) return isSidewaysPage(page) ? { width: height, height: width } : { width, height };
    if (!page.width || !page.height) return null;
    const scale = Math.min(1, (els.markdownView.clientWidth || page.width) / page.width);
    return { width: page.width * scale, height: page.height * scale };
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
        announce(t('已复制'));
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
        if (await applyPPOCRCorrection(active.element, active.line, nextText, toolbar)) {
            // Another line may have been opened while this one was being saved.
            if (popover.isConnected) close();
        } else {
            submit.disabled = false;
        }
    });
    const close = () => {
        popover.remove();
        active.element.focus({ preventScroll: true });
    };
    popover.querySelector('[data-action="cancel"]').addEventListener('click', close);
    popover.addEventListener('keydown', (event) => {
        if (event.key !== 'Escape') return;
        event.stopPropagation();
        close();
    });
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

function applyPPOCRCorrection(element, line, nextText, toolbar) {
    const task = getActiveTask();
    // Saving a long document takes seconds. Each correction has to start from
    // the result of the one before, or it would undo it.
    const correction = ppocrCorrectionQueue.then(() => storePPOCRCorrection(task, element, line, nextText, toolbar));
    ppocrCorrectionQueue = correction.catch(() => {});
    return correction;
}

async function storePPOCRCorrection(task, element, line, nextText, toolbar) {
    if (nextText === line.text) return true;
    const page = task?.ocrResults?.[line.pageResultIndex];
    if (!page) return false;
    if (task.manualEditedAt) {
        showNotice(t('这份文档已经整体编辑过，请在“编辑”里修改文字。'));
        return false;
    }
    if (isTaskActivelyProcessing(task)) {
        showNotice(t('解析完成后才能纠正文字。'));
        return false;
    }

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
    line.corrected = true;
    updatePPOCRLineElementText(element, nextText);
    element.classList.remove('low-confidence');
    element.removeAttribute('aria-describedby');
    element.querySelector('.visually-hidden')?.remove();
    element.classList.toggle('ocr-text-line-code', isPPOCRCodeToken(nextText));
    if (toolbar._activePPOCR?.element === element) toolbar.dataset.text = nextText;
    fitPPOCRLineElement(element, line);
    if (getActiveTask() === task) {
        const flow = element.closest('.ocr-visual-flow');
        if (flow) updatePPOCRNotes(flow, collectPPOCRVisualPages(task));
        renderedJsonKey = '';
        warmJsonResultCache(task);
    }
    return true;
}

function updatePPOCRLineElementText(element, text) {
    const label = element.querySelector('.ocr-text-line-label');
    (label || element).textContent = text;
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
        alert(error.message || t('保存纠正失败'));
        return false;
    }
}

function layoutPPOCRTextLayer(stage, page, width, height, toolbar, imageElement = null) {
    stage.append(toolbar);
    stage.querySelector('.ocr-text-layer')?.remove();
    const layer = document.createElement('div');
    layer.className = 'ocr-text-layer';
    stage.appendChild(layer);

    const lines = page.lines || [];
    let renderWidth = width || 1;
    let renderHeight = height || 1;
    const displaySize = getPPOCRPageDisplaySize(page);
    if (displaySize) {
        renderWidth = displaySize.width;
        renderHeight = displaySize.height;
    }
    if (isSidewaysPage(page)) stage.dataset.sideways = 'true';
    applyPPOCRStageDisplaySize(stage, renderWidth, renderHeight, imageElement);

    const bounds = page.width && page.height
        ? { width: page.width, height: page.height }
        : inferPPOCRCoordinateBounds(lines, width, height);
    lines.forEach((line) => {
        hydratePPOCRLineGeometry(line, page, bounds);
        const element = document.createElement('button');
        element.type = 'button';
        element.className = 'ocr-text-line';
        element.appendChild(createPPOCRLineLabel(line.text));
        element.title = line.text;
        markLowConfidence(element, line);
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

function markLowConfidence(element, line) {
    if (!isLowConfidenceLine(line)) return;
    element.classList.add('low-confidence');
    const hint = document.createElement('span');
    hint.className = 'visually-hidden';
    hint.textContent = t('置信度 {score}%', { score: Math.round(line.score * 100) });
    hint.id = `ocr-score-${line.pageResultIndex}-${line.index}`;
    element.append(hint);
    element.setAttribute('aria-describedby', hint.id);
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
    if (!stage) return;
    const [stageWidth, stageHeight] = stage.dataset.sideways
        ? [source.clientHeight, source.clientWidth]
        : [source.clientWidth, source.clientHeight];
    if (stage.style.width === `${stageWidth}px` && stage.style.height === `${stageHeight}px`) return;
    applyPPOCRStageDisplaySize(stage, stageWidth, stageHeight, stage.querySelector('.ocr-page-image'));
    // Preserve the focused line and any pending correction during a resize.
    stage.querySelectorAll('.ocr-text-line').forEach((element) => {
        const width = parseFloat(element.style.width) * stageWidth / 100;
        const height = parseFloat(element.style.height) * stageHeight / 100;
        element.style.fontSize = `${fittedPPOCRFontSize(element.title, width, height)}px`;
        fitPPOCRLineElement(element, { text: element.title });
    });
}

function hydratePPOCRLineGeometry(line, page, bounds) {
    line.sourcePage = Number(page.pageNumber || line.sourcePage || 1);
    line.pageResultIndex = page.index;
    line.pageWidth = bounds.width;
    line.pageHeight = bounds.height;
    line.angle = page.angle;
}

// Where a line is on the uploaded page, or null when that is not known.
function ppocrSourceBlock(line) {
    if (!line?.box || !line.pageWidth || !line.pageHeight || line.angle === null) return null;
    const { box: [x1, y1, x2, y2], pageWidth, pageHeight } = line;
    if (line.angle === 90) {
        return { bbox: [pageHeight - y2, x1, pageHeight - y1, x2], pageWidth: pageHeight, pageHeight: pageWidth };
    }
    if (line.angle === 180) {
        return { bbox: [pageWidth - x2, pageHeight - y2, pageWidth - x1, pageHeight - y1], pageWidth, pageHeight };
    }
    if (line.angle === 270) {
        return { bbox: [y1, pageWidth - x2, y2, pageWidth - x1], pageWidth: pageHeight, pageHeight: pageWidth };
    }
    return { bbox: line.box, pageWidth, pageHeight };
}

function createPPOCRLineLabel(text) {
    const label = document.createElement('span');
    label.className = 'ocr-text-line-label';
    label.textContent = text;
    return label;
}

function createPPOCRTextOnlyLayer(stage, lines, toolbar, page = {}) {
    const fallback = document.createElement('div');
    fallback.className = 'ocr-text-only';
    lines.forEach((line) => {
        const element = document.createElement('button');
        element.type = 'button';
        element.className = 'ocr-text-only-line';
        element.textContent = line.text;
        line.sourcePage = Number(page.pageNumber || line.sourcePage || 1);
        line.pageResultIndex = page.index ?? line.pageResultIndex;
        markLowConfidence(element, line);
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
    // Room for letters such as g and y, which reach below the line.
    const byHeight = availableHeight * 0.84;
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
    // Pointing at a line only shows where it is. The toolbar stays with the line
    // that was chosen, so that other lines can be crossed on the way to it.
    element.addEventListener('mouseenter', () => previewPPOCRLine(element, line));
    element.addEventListener('focus', () => activatePPOCRLine(element, toolbar, line));
    element.addEventListener('click', () => activatePPOCRLine(element, toolbar, line));
}

function previewPPOCRLine(element, line) {
    els.markdownView.querySelectorAll('.ocr-text-line.active, .ocr-text-only-line.active').forEach((item) => {
        item.classList.remove('active');
    });
    element.classList.add('active');
    showPPOCRSourceHighlight(line);
}

function activatePPOCRLine(element, toolbar, line, { scrollSource = false } = {}) {
    const stage = element.closest('.ocr-page-stage');
    if (!stage) return;
    previewPPOCRLine(element, line);
    els.markdownView.querySelectorAll('.ocr-floating-toolbar').forEach((item) => {
        if (item !== toolbar) item.classList.add('hidden');
    });
    els.markdownView.querySelectorAll('.selected').forEach((item) => item.classList.remove('selected'));
    element.classList.add('selected');
    // Tab leads from the line to its own toolbar.
    if (element.nextSibling !== toolbar) element.after(toolbar);
    toolbar.dataset.text = line.text;
    toolbar._activePPOCR = { element, line };
    toolbar.classList.remove('hidden');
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
    if (renderedResultTaskId) resultScrollByTask.set(renderedResultTaskId, els.markdownView.scrollTop);
    updateFollowingFromScroll();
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
        && task.ocrResults.every((page, index) => (page?.pageImage || page?.inputImage || Number(page?.width) > 0)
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
    if (!task || isProcessing || processingTaskId === task.id
        || !visibleTaskMarkdown(task) || activeResultView !== 'markdown') return;
    if (!markdownDrafts.has(task.id)) {
        const text = normalizeOCRMarkdown(visibleTaskMarkdown(task), task);
        markdownDrafts.set(task.id, { text, original: text });
    }
    if (!markdownEditorIsMounted(task)) mountMarkdownEditor(task);
    els.markdownView.querySelector('.markdown-editor').focus();
}

function hasUnsavedMarkdownEdit(taskId) {
    const draft = markdownDrafts.get(taskId);
    return Boolean(draft && draft.text !== draft.original);
}

function markdownEditorIsMounted(task) {
    return els.markdownView.querySelector('.markdown-editor-shell')?.dataset.taskId === String(task.id);
}

// Zooming, switching language or task, and changing display options all redraw
// the result pane. An open editor survives them; its text lives in the draft.
function keepMarkdownEditorOpen(task) {
    for (const id of [...markdownDrafts.keys()]) {
        if (id !== task.id && !hasUnsavedMarkdownEdit(id)) markdownDrafts.delete(id);
    }
    if (!markdownDrafts.has(task.id)) return false;
    els.resultTitle.textContent = resultPaneTitle(task);
    updateResultViewLabels(task);
    syncResultMode(task);
    showResultView('markdown');
    if (!markdownEditorIsMounted(task)) mountMarkdownEditor(task);
    const [cancel, save] = els.markdownView.querySelectorAll('.markdown-editor-actions button');
    cancel.textContent = t('取消');
    save.textContent = t('保存');
    return true;
}

function closeMarkdownEditor(task) {
    markdownDrafts.delete(task.id);
    if (!markdownEditorIsMounted(task)) return;
    resetResultRenderCache(task.id);
    renderResultPane(task, { preserveScroll: false });
}

function warnBeforeLeaving(event) {
    if (!isProcessing && unsavedTasks.size === 0
        && ![...markdownDrafts.keys()].some(hasUnsavedMarkdownEdit)) return;
    event.preventDefault();
    event.returnValue = '';
}

function mountMarkdownEditor(task) {
    const draft = markdownDrafts.get(task.id);
    const editor = document.createElement('textarea');
    editor.className = 'markdown-editor';
    editor.setAttribute('aria-label', t('编辑识别结果'));
    editor.value = draft.text;
    editor.addEventListener('input', () => { draft.text = editor.value; });
    const shell = document.createElement('div');
    shell.className = 'markdown-editor-shell';
    shell.dataset.taskId = task.id;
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
    cancel.addEventListener('click', () => closeMarkdownEditor(task));
    save.addEventListener('click', async () => {
        const now = Date.now();
        const savedText = draft.text = editor.value;
        const edited = {...task, markdown: savedText, manualEditedAt: now, updatedAt: now};
        save.disabled = cancel.disabled = editor.disabled = true;
        try {
            await saveTask(edited);
        } catch (error) {
            alert(error.message);
            save.disabled = cancel.disabled = editor.disabled = false;
            editor.focus();
            return;
        }
        Object.assign(task, edited);
        draft.original = savedText;
        // Leaving and returning during the save opens a second, editable copy.
        if (draft.text === savedText) markdownDrafts.delete(task.id);
        resetResultRenderCache(task.id);
        if (getActiveTask() !== task) return;
        renderResultPane(task, { preserveScroll: false });
        updateActionState(task);
    });
    actions.append(cancel, save);
    shell.append(editor, actions);
    resetResultRenderCache(task.id);
    els.markdownView.replaceChildren(shell);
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

function confirmManualEditLoss(task) {
    return (!task.manualEditedAt && !hasUnsavedMarkdownEdit(task.id))
        || confirm(t('这个任务有人工修改，解析后会被识别结果覆盖。要继续吗？'));
}

async function processTask(task, { confirmCompleted = true, keepOptions = false } = {}) {
    if (!task || isProcessing || processingTaskId) return false;
    const unsavedDraft = hasUnsavedMarkdownEdit(task.id) ? markdownDrafts.get(task.id) : null;
    if (task.manualEditedAt || unsavedDraft) {
        if (!confirmManualEditLoss(task)) return;
    } else if (confirmCompleted && task.status === 'completed' && !confirm(t('这个任务已经解析完成，要重新解析吗？'))) return;
    closeMarkdownEditor(task);

    const abortController = new AbortController();
    activeOcrAbortController = abortController;
    const hasPartialResult = shouldResumeTask(task);
    const targetModel = !hasPartialResult && (confirmCompleted || !task.modelId)
        ? getSelectedModel() : getTaskExecutionModel(task);
    const resumeExistingResults = hasPartialResult && targetModel.id === task.modelId;
    // Pages of one result belong together, and a retry repeats what was asked for.
    // Otherwise the options on screen apply.
    const keepAttemptOptions = resumeExistingResults || (keepOptions && targetModel.id === task.modelId);
    processingTaskId = task.id;
    followPaused = false;
    let started = false;
    let finishProcessing;
    processingDone = new Promise(resolve => { finishProcessing = resolve; });
    updateActionState(getActiveTask());
    try {
        const modelReady = await ensureModelRuntimeReadyForTask(task, targetModel, abortController.signal);
        if (!modelReady || abortController.signal.aborted) {
            queueInterrupted = true;
            return false;
        }

        isProcessing = true;
        started = true;
        // A reparse must leave the last completed document available until its
        // replacement is fully built and saved, including Ovis enhancement.
        const previous = task.status === 'completed' ? {...task} : null;
        if (previous) task.batches = task.batches.map(batch => ({...batch}));
        let checkpointSaved = false;
        let resultsSaved = false;
        let lastSaved = 0;
        let saveDuration = 0;
        const checkpoint = previous ? async () => {} : async () => {
            // Every save sends the whole document. Saving a long one after each
            // page would take longer than recognising it.
            resultsSaved = false;
            if (Date.now() - lastSaved < Math.min(MAX_SAVE_INTERVAL_MS, saveDuration * 10)) return;
            const startedAt = Date.now();
            await saveTask(task);
            resultsSaved = true;
            lastSaved = Date.now();
            saveDuration = lastSaved - startedAt;
        };
        const benchmarkStartedAt = Date.now();
        const frozenParsingSettings = keepAttemptOptions ? task.benchmark?.parsingSettings : null;
        task.benchmark = {
            ...(task.benchmark || {}),
            ...createBenchmarkSnapshot(task, targetModel, benchmarkStartedAt)
        };
        if (frozenParsingSettings) task.benchmark.parsingSettings = frozenParsingSettings;
        try {
            if (targetModel.id === OVIS_OCR_MODEL_ID && targetModel.managed !== false
                && (!keepAttemptOptions || !task.ovisOptions)) {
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
                    throw new Error(t('跨页表格重建最多支持 {count} 页。请拆分文档后解析。', { count: maxPages }));
                }
            }
            if (shouldRebuildPdfBatchPlan(task)) {
                rebuildPdfBatchPlan(task);
            }
            if (resumeExistingResults) {
                splitUnfinishedBatches(task);
                task.batches.forEach((batch) => {
                    if (batch.status === 'processing' || batch.status === 'error') batch.status = 'pending';
                });
                rebuildTaskResultFromCompletedBatches(task);
                if (task.manualEditedAt) {
                    // Confirmed above. Continue from the recognised text so the
                    // document is not labelled as a manual edit it no longer has.
                    delete task.manualEditedAt;
                    if (task.batches.some((batch) => batch.markdown)) rebuildTaskMarkdownFromBatches(task);
                }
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
            await checkpoint();
            checkpointSaved = true;
            refreshTaskUi(task);
            announce(t('开始解析 {name}', { name: taskDisplayName(task) }));

            await recognizeBatches(task, abortController.signal, checkpoint);
            if (needsOvisDocumentEnhancement(task)) {
                await enhanceOvisDocument(task, abortController.signal, checkpoint);
            }
            task.status = 'completed';
        } catch (error) {
            console.error(error);
            const stopped = abortController.signal.aborted || error?.name === 'AbortError';
            queueInterrupted = stopped;
            task.status = stopped ? 'pending' : 'error';
            task.error = stopped ? null : error.message;
            const interrupted = task.batches?.find((batch) => batch.status === 'processing');
            if (interrupted) interrupted.status = 'pending';
        }
        task.benchmark.completedAt = Date.now();
        task.benchmark.durationMs = task.benchmark.completedAt - benchmarkStartedAt;
        task.updatedAt = Date.now();
        const missingPages = task.batches
            .filter((batch) => batch.status !== 'completed')
            .reduce((total, batch) => total + Number(batch.pageCount || 1), 0);
        const keepNewResult = !previous || missingPages === 0 || (
            !abortController.signal.aborted
            && task.batches.some((batch) => batch.status === 'completed')
            && confirm(t('重新解析后有 {count} 页没有识别成功：{detail}\n\n保留新结果并稍后重试这些页吗？取消会恢复原来的结果。', {
                count: missingPages, detail: task.error
            }))
        );
        isProcessing = false;
        if (!keepNewResult) {
            const message = task.batches.some((batch) => batch.status === 'completed') ? '' : task.error;
            for (const key of Object.keys(task)) delete task[key];
            Object.assign(task, previous);
            refreshTaskUi(task);
            if (message) alert(message);
            return false;
        }
        if (previous || checkpointSaved) {
            try {
                await saveTask(task, { includeResults: !resultsSaved });
            } catch (error) {
                reportUnsavedTask(task, error);
            }
        }
        refreshTaskUi(task);
        announce(`${taskDisplayName(task)}：${task.status === 'error' ? emptyResultText(task) : statusText(task)}`);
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
        releaseTaskSource(task.id);
        finishProcessing();
        if (!started && unsavedDraft) {
            // Nothing was parsed, so the unsaved text is still wanted.
            markdownDrafts.set(task.id, unsavedDraft);
            if (activeTaskId === task.id) renderResultPane(task);
        }
        updateActionState(getActiveTask());
    }
}

async function recognizeBatches(task, signal, checkpoint) {
    let consecutiveFailures = 0;
    for (const batch of task.batches) {
        if (batch.status === 'completed') continue;
        batch.status = 'processing';
        batch.error = null;
        task.updatedAt = Date.now();
        refreshTaskUi(task);
        try {
            addBatchResult(task, batch, await recognizeBatch(task, batch, signal));
            consecutiveFailures = 0;
        } catch (error) {
            if (signal.aborted || error?.name === 'AbortError') throw error;
            console.error(error);
            batch.status = 'error';
            batch.error = error.message;
            consecutiveFailures += 1;
            // One unreadable page must not hold back the rest of the document.
            if (SERVICE_ERROR_STATUSES.has(error.status) || error instanceof TypeError
                || consecutiveFailures >= MAX_CONSECUTIVE_FAILURES) throw error;
        }
        try {
            await checkpoint();
        } catch (error) {
            if (error.rejected) throw error;
            // The result stays in this window and is saved again after the next batch.
            reportUnsavedTask(task, error);
        }
        refreshTaskUi(task);
    }
    const failed = task.batches.filter((batch) => batch.status === 'error');
    if (failed.length > 0) throw new Error(failed[0].error);
}

async function recognizeBatch(task, batch, signal) {
    const showProgress = isOvisOCR3Task(task);
    if (showProgress) batch._progressStartedAt = Date.now();
    const progressTimer = showProgress
        ? window.setInterval(() => updateElapsedTime(task), 1000)
        : null;
    let result;
    try {
        await ensureBatchPayload(task, batch);
        result = await callOCR(batch, task, signal);
    } finally {
        if (progressTimer) window.clearInterval(progressTimer);
        delete batch._progressStartedAt;
        releaseBatchPayload(batch);
    }
    const pages = normalizeOCRJsonResults(result);
    if (batch.fileType === 0 && Number(batch.pageCount) > 0 && pages.length !== Number(batch.pageCount)) {
        throw new Error(t('本批应有 {expected} 页，实际收到 {actual} 页。请重试或减小批次。', {
            expected: batch.pageCount, actual: pages.length
        }));
    }
    const prepared = prepareBatchResult(result, batch.id, {}, task);
    return {
        result,
        markdown: prepared.markdown,
        images: prepared.images,
        pages: pages.map((page, index) => compactOCRJsonResult(page, batch, index, prepared.imagePathMap))
    };
}

function addBatchResult(task, batch, { result, markdown, images, pages }) {
    batch.status = 'completed';
    batch.markdown = markdown;
    task.images = { ...task.images, ...images };
    task.ocrResults = [...task.ocrResults, ...pages];
    const order = new Map(task.batches.map((item, index) => [item.id, index]));
    // A page that is retried later still belongs between its neighbours.
    if (task.ocrResults.every((page) => order.has(page.batchId))) {
        task.ocrResults.sort((left, right) => order.get(left.batchId) - order.get(right.batchId));
    }
    task.updatedAt = Date.now();
    rebuildTaskMarkdownFromBatches(task);
    archiveOvisOriginalResult(task, result, batch.id);
}

// Follow a smaller 每批页数 for the pages that are left, and retry a failed
// batch in halves until only the page that causes the failure remains.
function splitUnfinishedBatches(task) {
    const limit = getPdfBatchSizeForModel(getTaskModel(task)?.id);
    task.batches = task.batches.flatMap((batch) => {
        const pages = Number(batch.pageCount || 1);
        const size = batch.status === 'error' ? Math.min(limit, Math.ceil(pages / 2)) : limit;
        if (batch.status === 'completed' || batch.fileType !== 0 || pages <= size) return [batch];
        return createPdfBatchDescriptors(pages, size, '', Number(batch.startPage || 1));
    });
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
        const shouldAutoFollow = autoFollow && isUnlimitedOCRTask(task) && !followPaused;
        updateActiveModelDisplay(task);
        renderResultPane(task, { preserveScroll: !shouldAutoFollow });
        if (shouldAutoFollow) followStreamingResult(streamPosition);
    }
    updateActionState(activeTask);
}

function followStreamingResult(streamPosition = null) {
    els.markdownView.scrollTop = Math.max(0, els.markdownView.scrollHeight - els.markdownView.clientHeight);
    followedScrollTop = els.markdownView.scrollTop;
    if (streamPosition) {
        showStreamingSourceHighlight(streamPosition);
        scrollSourceToStreamingPosition(streamPosition);
    }
}

// Follow new text until the user scrolls away from it, and again once they
// return to the end.
function setFollowing(following) {
    followPaused = !following;
    updateFollowButton();
}

function updateFollowButton() {
    els.followBtn.classList.toggle('hidden',
        !followPaused || !streamingTaskId || streamingTaskId !== activeTaskId || activeResultView !== 'markdown');
}

function updateFollowingFromScroll() {
    if (!streamingTaskId || streamingTaskId !== activeTaskId) return;
    const { scrollTop, scrollHeight, clientHeight } = els.markdownView;
    if (scrollHeight - clientHeight - scrollTop <= 32) setFollowing(true);
    else if (scrollTop < followedScrollTop - 4) setFollowing(false);
}

function pauseFollowing(event) {
    if (!streamingTaskId || streamingTaskId !== activeTaskId) return;
    if (event.type === 'keydown' && !['ArrowUp', 'ArrowDown', 'PageUp', 'PageDown', 'Home', 'End', ' '].includes(event.key)) return;
    // On the pane itself, the pointer is on the scroll bar.
    if (event.type === 'pointerdown' && event.target !== els.sourceViewer) return;
    setFollowing(false);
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
    if (!response.ok) throw await requestError(response);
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
    if (!response.ok) throw await requestError(response);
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
    let streamRenderInterval = STREAM_RENDER_MIN_INTERVAL_MS;
    streamingTaskId = task.id;

    const flushStreamRender = () => {
        if (streamRenderTimer) {
            window.clearTimeout(streamRenderTimer);
            streamRenderTimer = null;
        }
        if (!batch.markdown && !pendingStreamPosition) return;
        const startedAt = performance.now();
        rebuildTaskMarkdownFromBatches(task);
        task.updatedAt = Date.now();
        lastStreamPosition = pendingStreamPosition || lastStreamPosition;
        refreshTaskUi(task, {
            autoFollow: true,
            streamPosition: pendingStreamPosition
        });
        pendingStreamPosition = null;
        // Rendering takes at most a fifth of the time, however long the text is.
        const cost = performance.now() - startedAt;
        streamRenderInterval = Math.min(Math.max(STREAM_RENDER_MIN_INTERVAL_MS, cost * 5), 2000);
        lastStreamRenderAt = Date.now();
    };

    const scheduleStreamRender = (streamPosition) => {
        if (streamPosition) pendingStreamPosition = streamPosition;
        if (streamRenderTimer) return;
        const elapsed = Date.now() - lastStreamRenderAt;
        const delay = Math.max(0, streamRenderInterval - elapsed);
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
        if (hasNewImages) {
            task.images = {...task.images, ...prepared.images};
            resultImageRevision += 1;
        }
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
        streamingTaskId = lastStreamPosition = null;
        updateFollowButton();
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
    if (!response.ok) throw await requestError(response);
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

function createPdfBatchDescriptors(pageCount, pdfBatchSize, sourceDataUrl = '', firstPage = 1) {
    const batches = [];
    const lastPage = firstPage + pageCount - 1;
    for (let startPage = firstPage; startPage <= lastPage; startPage += pdfBatchSize) {
        const endPage = Math.min(startPage + pdfBatchSize - 1, lastPage);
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
            button.disabled = button.closest('.task-item').dataset.taskId === processingTaskId;
        });
    }
    renderTaskProblem(task, hasResult);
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
        const tableCount = cachedDocumentTableCount(task);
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
    const stopping = canCancel && activeOcrAbortController.signal.aborted;
    if (stopping) els.startBtn.disabled = true;
    const startButtonHtml = stopping
        ? `<span class="spinner"></span>${t('正在停止')}`
        : canCancel
        ? `<span class="stop-icon">■</span>${t('停止解析')}`
        : showProcessing
        ? `<span class="spinner"></span>${modelStarting ? t('模型启动中') : t('解析中')}`
        : `<svg viewBox="0 0 24 24"><path d="m8 5 11 7-11 7V5Z"/></svg>${startLabel}`;
    if (els.startBtn.dataset.renderedHtml !== startButtonHtml) {
        els.startBtn.innerHTML = startButtonHtml;
        els.startBtn.dataset.renderedHtml = startButtonHtml;
    }
}

function taskProblemText(task) {
    if (!task || isTaskActivelyProcessing(task) || !isTaskDetailLoaded(task)) return '';
    const failures = new Map();
    task.batches.filter((batch) => batch.status === 'error').forEach((batch) => {
        const pages = formatPageLabel(Number(batch.startPage || 1), Number(batch.endPage || batch.startPage || 1));
        failures.set(batch.error, [...(failures.get(batch.error) || []), pages]);
    });
    const lines = [...failures].map(([reason, pages]) => t('{pages}没有识别成功：{reason}', {
        pages: pages.join(currentLanguage === 'en' ? ', ' : '、'), reason: reason || t('未知原因')
    }));
    if (lines.length === 0 && task.status === 'error' && task.error) lines.push(task.error);
    if (lines.length === 0 && shouldResumeTask(task)) {
        lines.push(t('还有页面没有解析，结果不完整。已完成 {done}/{total} 页。', {
            done: completedPagesFromBatches(task), total: task.pageCount || 1
        }));
    }
    return lines.join('\n');
}

const OVIS_SUPPLEMENT_LABELS = {
    word_spotting: '图内文字', plain_ocr: '图内文字', chart_parsing: '图表数据', kie_open: '结构化字段', source_figures: '原图'
};

// What a finished result lacks. Parsing the same page again would not change it.
function taskNoticeText(task) {
    if (!task || isTaskActivelyProcessing(task) || !isTaskDetailLoaded(task)) return '';
    const lowResolution = new Set();
    const repeated = new Set();
    const supplements = new Map();
    const list = (value) => Array.isArray(value) ? value : [];
    list(task.ocrResults).forEach((page) => {
        const number = Number(page?.sourcePage || 1);
        list(page?.warnings).forEach((warning) => {
            if (warning?.code === 'reduced-resolution') lowResolution.add(number);
            if (warning?.code === 'repeated-output') repeated.add(number);
        });
        list(page?.documentExtras?.warnings).forEach((warning) => {
            const label = OVIS_SUPPLEMENT_LABELS[warning?.task];
            if (label) supplements.set(label, (supplements.get(label) || new Set()).add(number));
        });
    });
    const pages = (numbers) => [...numbers].sort((a, b) => a - b).map((number) => formatPageLabel(number))
        .join(currentLanguage === 'en' ? ', ' : '、');
    const lines = [];
    if (lowResolution.size) lines.push(t('显存不足，{pages}用较低分辨率识别，请核对。', { pages: pages(lowResolution) }));
    if (repeated.size) lines.push(t('模型在{pages}反复输出同一段内容，重复部分已去掉，请核对是否缺字。', { pages: pages(repeated) }));
    supplements.forEach((numbers, label) => lines.push(t('{pages}没有得到{label}，正文不受影响。', { pages: pages(numbers), label: t(label) })));
    list(task.ovisResult?.enhancement?.failedPairs).filter((pair) => list(pair).length === 2).forEach(([start, end]) => {
        lines.push(t('{pages}之间的表格没有合并，请核对。', { pages: formatPageLabel(Number(start), Number(end)) }));
    });
    return lines.join('\n');
}

function renderTaskProblem(task, hasResult) {
    // Without a result, the same reason fills the result pane.
    const problem = hasResult ? taskProblemText(task) : '';
    const message = hasResult ? [problem, taskNoticeText(task)].filter(Boolean).join('\n') : '';
    const key = message && `${task.id}:${currentLanguage}:${message}`;
    if ((els.taskProblem.dataset.key || '') !== key) {
        els.taskProblem.dataset.key = key;
        els.taskProblem.replaceChildren();
        els.taskProblem.classList.toggle('hidden', !message);
        if (message) {
            const text = document.createElement('span');
            text.textContent = message;
            els.taskProblem.append(text);
            if (problem) {
                const restart = document.createElement('button');
                restart.type = 'button';
                restart.className = 'secondary-button';
                restart.textContent = t('全部重新解析');
                restart.addEventListener('click', () => restartTask(getActiveTask()));
                els.taskProblem.append(restart);
            }
        }
    }
    const button = els.taskProblem.querySelector('button');
    if (button) button.disabled = historyMutationsLocked();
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
    splitUnfinishedBatches(task);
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
    if (task.ovisResult?.enhancement?.status === 'partial') return processTask(task, { confirmCompleted: false, keepOptions: true });
    if (!confirmManualEditLoss(task)) return false;
    const count = prepareFailedBatchesForRetry(task);
    if (count === 0) return false;
    markdownDrafts.delete(task.id);
    delete task.manualEditedAt;
    rebuildTaskMarkdownFromBatches(task);
    refreshTaskUi(task);
    return processTask(task, { confirmCompleted: false, keepOptions: true });
}

// Continuing keeps the model and options of the finished pages. This starts over.
async function restartTask(task) {
    if (historyMutationsLocked() || !confirm(t('所有页面都会用当前选择的模型和设置重新识别。要继续吗？'))) return false;
    task.batches.forEach((batch) => { batch.status = 'pending'; });
    return processTask(task, { confirmCompleted: true });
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
        els.copyBtn.title = t('已复制');
        announce(t('已复制'));
        setTimeout(() => {
            els.copyBtn.classList.remove('success');
            updateCopyButtonState(getActiveTask());
        }, 1500);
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
    // ocr_assets.py follows the same rules; both read the examples in
    // tests/fixtures/image_references.json.
    return markdown.replace(/(\[(?:[^\[\]\n]|\[[^\[\]\n]*\])*\]\(<?)((?:[^()<>\n]|\([^()\n]*\))+)(>?(?:\s+(?:"[^"\n]*"|'[^'\n]*'))?\))|(<img\b[^<>]*?\ssrc\s*=\s*)(?:(["'])([^<>]*?)\5|([^\s"'<>=`]+))/gi,
        (match, prefix, destination, suffix, tag, quote, src, bare) => {
            if (tag) {
                const source = bare ?? src;
                const mapped = paths.get(source) || paths.get(unescapeHtml(source));
                return mapped ? `${tag}${quote || '"'}${escapeHtml(mapped)}${quote || '"'}` : match;
            }
            const target = destination.trim();
            if (paths.get(target)) return prefix + paths.get(target) + suffix;
            const titled = target.match(/^(.*?)(\s+(?:"[^"]*"|'[^']*'))$/);
            const mapped = titled && paths.get(titled[1]);
            return mapped ? prefix + mapped + titled[2] + suffix : match;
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

// PP-OCRv6 returns lines of text, not Markdown. Exports treat it the same way.
function isPlainTextTask(task) {
    const pages = (task?.ocrResults || []).filter((page) => page && typeof page === 'object');
    return task?.modelId === 'pp-ocrv6' || (pages.length > 0 && pages.every((page) => page.parser === 'pp-ocrv6'));
}

function renderTaskHtml(task, markdown = visibleTaskMarkdown(task)) {
    if (!isPlainTextTask(task)) return renderMarkdownHtml(embedTaskImagesInMarkdown(task, markdown));
    return markdown.trim().split(/\n{2,}/)
        .map((paragraph) => `<p>${escapeHtml(paragraph).replaceAll('\n', '<br>')}</p>`).join('\n');
}

function standaloneHtmlForTask(task) {
    const title = escapeHtml(task?.name || 'PaddleOCR Local export');
    const model = escapeHtml(task?.modelName || task?.modelId || 'PaddleOCR Local');
    // Formulas become MathML, which browsers show without further files. The
    // content is prepared in a document of its own, where nothing is loaded.
    const content = document.implementation.createHTMLDocument('').createElement('div');
    content.innerHTML = renderTaskHtml(task);
    if (!isPlainTextTask(task) && window.renderMathInElement) renderMath(content, { output: 'mathml' });
    const body = content.innerHTML;
    return `<!doctype html>
<html lang="${currentLanguage === 'en' ? 'en' : 'zh-CN'}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src data:; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>${title}</title>
<style>
:root{color-scheme:light}*{box-sizing:border-box}body{max-width:980px;margin:0 auto;padding:40px 24px;color:#172033;background:#fff;font:16px/1.72 system-ui,-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif}header{padding-bottom:18px;margin-bottom:28px;border-bottom:1px solid #d9e1ee}header h1{margin:0 0 6px;font-size:24px}header p{margin:0;color:#667085;font-size:13px}img{max-width:100%;height:auto}table{display:block;max-width:100%;overflow-x:auto;border-collapse:collapse}th,td{padding:8px 10px;border:1px solid #cfd8e6;text-align:left}pre{overflow:auto;padding:14px;border-radius:8px;background:#f5f7fb}code{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace}blockquote{margin-left:0;padding-left:16px;border-left:4px solid #b8c7dd;color:#526076}a{color:#0b6ee8}hr{border:0;border-top:1px solid #d9e1ee}math[display=block]{display:block;max-width:100%;padding:6px 0;overflow-x:auto}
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
        // The server exports what it has stored.
        if (unsavedTasks.has(task.id)) await saveTask(task);
        const response = await apiFetch(`${API_BASE}/tasks/${encodeURIComponent(task.id)}/export/${format}`);
        if (!response.ok) {
            throw new Error(t('导出失败：{detail}', { detail: await responseErrorText(response) }));
        }
        const blob = await response.blob();
        // Several tables arrive as one archive of CSV files.
        downloadBlob(blob, safeDownloadName(task.name, blob.type === 'application/zip' ? `${extension}.zip` : extension));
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
    // A line of dashes alone separates pages, also below text with a "|" in it.
    if (!line.includes('|') || !line.includes('-')) return false;
    const cells = splitMarkdownTableRow(line);
    return cells.length > 0 && cells.every((cell) => /^:?-{3,}:?$/.test(cell.replace(/\s+/g, '')));
}

function fencedCodeRanges(text) {
    const ranges = [];
    let opened = null;
    for (const line of text.matchAll(/^ {0,3}(`{3,}(?!.*`)|~{3,})(.*)$/gm)) {
        const [whole, marks, tail] = line;
        if (!opened) {
            opened = { marks, start: line.index };
        } else if (marks[0] === opened.marks[0] && marks.length >= opened.marks.length && !tail.trim()) {
            ranges.push([opened.start, line.index + whole.length]);
            opened = null;
        }
    }
    if (opened) ranges.push([opened.start, text.length]);
    return ranges;
}

// The outermost HTML tables outside code. The last cells of a table that the
// model could not finish are kept, but not the pages after it.
function htmlTableRanges(text) {
    if (!/<table\b/i.test(text)) return [];
    const fences = fencedCodeRanges(text);
    const openTags = [];
    let ranges = [];
    let fence = 0;
    for (const tag of text.matchAll(/<(\/?)table\b[^<>]*>/gi)) {
        while (fences[fence]?.[1] <= tag.index) fence += 1;
        if (fences[fence]?.[0] <= tag.index) continue;
        if (!tag[1]) {
            openTags.push(tag.index);
        } else if (openTags.length) {
            const start = openTags.pop();
            while (ranges.length && ranges[ranges.length - 1][0] > start) ranges.pop();
            ranges.push([start, tag.index + tag[0].length]);
        }
    }
    let limit = text.length;
    let next = ranges.length;
    const unfinished = [];
    for (const start of openTags.reverse()) {
        while (next > 0 && ranges[next - 1][0] > start) next -= 1;
        if (next > 0 && start < ranges[next - 1][1]) continue;
        let stop = Math.min(limit, ranges[next]?.[0] ?? limit);
        const paragraph = text.slice(start, stop).indexOf('\n\n');
        if (paragraph >= 0) stop = start + paragraph;
        const cells = [...text.slice(start, stop).matchAll(/<\/t[dhr]\s*>/gi)];
        if (cells.length) {
            const last = cells[cells.length - 1];
            unfinished.push([start, start + last.index + last[0].length]);
        }
        limit = start;
    }
    return [...ranges, ...unfinished].sort((a, b) => a[0] - b[0]);
}

function countDocumentTables(markdown) {
    const ranges = htmlTableRanges(markdown);
    let count = ranges.filter(([start, end]) => /<t[dh]\b/i.test(markdown.slice(start, end))).length;
    let text = '';
    let copied = 0;
    for (const [start, end] of [...ranges, ...fencedCodeRanges(markdown)].sort((a, b) => a[0] - b[0])) {
        if (start < copied) continue;
        text += `${markdown.slice(copied, start)}\n`;
        copied = end;
    }
    const lines = (text + markdown.slice(copied)).split('\n');
    for (let index = 0; index < lines.length - 1; index += 1) {
        if (!lines[index].includes('|') || !isMarkdownTableSeparator(lines[index + 1])) continue;
        if (splitMarkdownTableRow(lines[index]).length < 2) continue;
        count += 1;
        index += 2;
        while (index < lines.length && lines[index].includes('|')) index += 1;
        index -= 1;
    }
    return count;
}

function cachedDocumentTableCount(task) {
    const source = normalizeOCRMarkdown(visibleTaskMarkdown(task), task);
    if (source !== cachedTableSource) {
        cachedTableSource = source;
        cachedTableCount = countDocumentTables(source);
    }
    return cachedTableCount;
}

async function clearHistory() {
    if (historyMutationsLocked()) {
        alert(t('当前正在解析或切换模型，完成后再清空历史。'));
        return;
    }
    if (!confirm(t('确认清空所有本地任务历史吗？'))) return;
    let kept;
    try {
        await Promise.all(taskSaves.values());
        kept = await deleteAllTasks();
    } catch (error) {
        console.error(error);
        alert(error.message || t('清空失败，请稍后重试。'));
        return;
    }
    tasks.filter((task) => !kept.includes(task.id)).forEach((task) => forgetTask(task.id));
    tasks = tasks.filter((task) => kept.includes(task.id));
    if (kept.length > 0) showNotice(t('{count} 个任务的文件正在使用，没有删除。请稍后再试。', { count: kept.length }));
    activeTaskId = null;
    resetWorkbench();
}

function resetWorkbench() {
    renderTaskList();
    sourceRenderToken += 1;
    releaseSourcePreview();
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
    const minimumZoom = Math.min(0.1, currentZoom, getDefaultPdfZoom());
    const zoom = Math.min(2.2, Math.max(minimumZoom, roundPdfZoom(currentZoom + delta)));
    await applyZoom(zoom, captureSourceScrollAnchor());
}

async function resetZoom() {
    if (!currentPdf) return;
    await applyZoom(getDefaultPdfZoom(), resetAnchorHorizontal(captureSourceScrollAnchor()));
}

async function applyZoom(zoom, scrollAnchor) {
    currentZoom = zoom;
    const renderToken = ++sourceRenderToken;
    await renderPdfDocument(renderToken, scrollAnchor);
    // A second click has replaced these pages, and links them itself.
    if (renderToken !== sourceRenderToken) return;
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
    els.sourceViewer.scrollTo({ top: Math.max(top, 0), behavior: scrollBehavior(behavior) });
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
    if (activeTaskId) sourcePageByTask.set(activeTaskId, currentPage);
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
    const response = await fetchTaskSource(task);
    const bytes = new Uint8Array(await response.arrayBuffer());
    sourceBytesCache.set(task.id, bytes);
    return bytes;
}

async function fetchTaskSource(task) {
    if (!task.sourceUrl) {
        throw new Error(t('缺少源文件，无法继续解析'));
    }
    const response = await apiFetch(task.sourceUrl);
    if (!response.ok) {
        throw new Error(t('读取源文件失败：{detail}', { detail: await responseErrorText(response) }));
    }
    return response;
}

async function getTaskSourceBlob(task, mimeType) {
    if (task.sourceDataUrl) {
        return dataUrlToBlob(task.sourceDataUrl);
    }
    const response = await fetchTaskSource(task);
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

function unescapeHtml(value) {
    return String(value).replace(/&(amp|lt|gt|quot|#39);/g, (_, name) => ({ amp: '&', lt: '<', gt: '>', quot: '"', '#39': "'" })[name]);
}

// The HTML a document may contain, as in HTML_TAG_RE of exporters.py. Any other
// angle bracket belongs to the recognized text: "<int>", "Map<K, V>", "a<b".
const HTML_TAG_SOURCE = '</?(?:a|abbr|address|article|aside|b|big|blockquote|br|caption|center|cite|code|col|colgroup|dd|del|details|'
    + 'dfn|div|dl|dt|em|figcaption|figure|font|footer|h[1-6]|header|hr|i|ins|kbd|label|li|main|mark|nav|nobr|ol|p|pre|'
    + 'q|s|samp|section|small|span|strike|strong|sub|summary|sup|table|tbody|td|tfoot|th|thead|tr|tt|u|ul|var|wbr)'
    + '(?:\\s+(?:[a-z_:][\\w:.-]*\\s*=\\s*(?:"[^"<>]*"|\'[^\'<>]*\'|[^\\s"\'=<>`]+)|open|nowrap|noshade|reversed|hidden|compact)(?=[\\s/>]))*'
    + '\\s*/?>|<img\\b[^<>]*>';
const HTML_TAG_AT_START = new RegExp(`^(?:${HTML_TAG_SOURCE})`, 'i');
const TEXT_STYLE_TAG = /^<(a|b|big|cite|code|del|em|font|i|ins|kbd|mark|nobr|s|samp|small|span|strike|strong|sub|sup|tt|u|var)\b/i;
const MARKDOWN_LINK_TARGET = /^(?:[a-z][a-z0-9+.-]*:\S+|[#/]\S*|\.{1,2}\/\S*|\S+\/\S*|(?:[\w-]+\.)+[a-z]{2,}(?:#\S*)?)$/i;
// Pattern, length of its marks, and the characters that may not stand before it.
// A mark only counts where it touches the text it encloses and no word outside:
// "10*20*30 mm" and "*p<0.05, **p<0.01" contain no emphasis.
const EMPHASIS_RULES = [
    [/^\*\*\*(?=[^\s*])([^*]+)\*\*\*(?!\*)/, 3, null],
    [/^\*\*(?=\S)((?:[^*]|\*(?!\*))+?)\*\*(?!\*)/, 2, null],
    [/^__(?=[^\s_])((?:[^_]|_(?!_))+?)__(?![\p{L}\p{N}_])/u, 2, /[\p{L}\p{N}_]/u],
    [/^\*(?=[^\s*])([^*]+)\*(?![\p{L}\p{N}_*])/u, 1, /[\p{L}\p{N}_*]/u],
    [/^_(?=[^\s_])([^_]+)_(?![\p{L}\p{N}_])/u, 1, /[\p{L}\p{N}_]/u]
];
const WIDE_CHARACTERS = '\u2e80-\ud7ff\uf900-\ufaff\ufe30-\ufe4f\uff00-\uffef';
const WIDE_LINE_BREAK = new RegExp(`([${WIDE_CHARACTERS}])[ \\t]*\\n[ \\t]*(?=[${WIDE_CHARACTERS}])`, 'g');
const URL_BEFORE_WIDE_TEXT = new RegExp(`^(?:https?://|ftp://|www\\.)[^\\s<${WIDE_CHARACTERS}]+(?=[${WIDE_CHARACTERS}])`, 'i');
// Noncharacters stand for a formula or a table while the Markdown is parsed.
const PLACEHOLDER_CHARACTERS = /[\ufdd0-\ufdd2]/g;
let markdownParser = null;

function htmlToken(lexer, raw, text = raw) {
    return { type: 'html', raw, text, block: false, inLink: lexer.state.inLink, inRawBlock: false };
}

// Read Markdown as exporters.py does, so that a document looks the same in the
// preview and in Word. tests/fixtures/inline_text.json checks both.
function createMarkdownParser() {
    const tokenizer = {
        // Indented text is a paragraph, a line of dashes separates pages, and
        // "[1]: https://..." is a reference to show.
        code: () => undefined,
        lheading: () => undefined,
        def: () => undefined,
        html(source) {
            const table = /^\ufdd1(\d+)\ufdd2\n*/.exec(source);
            if (table) return { ...htmlToken(this.lexer, table[0]), block: true };
            const start = /^ {0,3}(?=<)/.exec(source);
            if (!start) return undefined;
            const body = source.slice(start[0].length);
            if (body.startsWith('<!--')) return body.includes('-->') ? false : undefined;
            return HTML_TAG_AT_START.test(body) ? false : undefined;
        },
        tag(source) {
            if (source.startsWith('<!--')) {
                const end = source.indexOf('-->', 4);
                return end < 0 ? undefined : htmlToken(this.lexer, source.slice(0, end + 3), '');
            }
            const code = /^<code(?:\s[^<>]*)?>([^<\n]*)<\/code\s*>/i.exec(source);
            if (code) return htmlToken(this.lexer, code[0], `<code>${code[1]}</code>`);
            const raw = HTML_TAG_AT_START.exec(source)?.[0];
            if (!raw) return undefined;
            const name = TEXT_STYLE_TAG.exec(raw)?.[1].toLowerCase();
            if (name && !new RegExp(`</${name}\\s*>`, 'i').test(source)) {
                // "a<b>c" is a comparison. A longer name is a tag that was cut off.
                return name.length === 1 ? undefined : htmlToken(this.lexer, raw, '');
            }
            if (/^<\/?a\b/i.test(raw)) this.lexer.state.inLink = raw[1] !== '/';
            return htmlToken(this.lexer, raw);
        },
        link(source) {
            // "f[n](x)" and "[1](2)" are not links.
            const target = /^\[(?:[^\[\]\n]|\[[^\[\]\n]*\])*\]\(\s*<?([^\s()<>]*)/.exec(source);
            return target && !MARKDOWN_LINK_TARGET.test(target[1]) ? undefined : false;
        },
        url(source) {
            const address = URL_BEFORE_WIDE_TEXT.exec(source);
            return address ? marked.Tokenizer.prototype.url.call(this, address[0]) : false;
        },
        del(source) {
            const match = /^~~(?=\S)([^~]+)~~/.exec(source);
            if (!match || /\s$/.test(match[1])) return undefined;
            return { type: 'del', raw: match[0], text: match[1], tokens: this.lexer.inlineTokens(match[1]) };
        },
        emStrong(source, maskedSource) {
            // Links and code are masked, so a mark inside them does not count.
            const masked = maskedSource.slice(-source.length);
            const before = maskedSource.charAt(maskedSource.length - source.length - 1);
            for (const [pattern, marks, blocked] of EMPHASIS_RULES) {
                if (blocked?.test(before)) continue;
                const match = pattern.exec(masked);
                if (!match || /\s$/.test(match[1])) continue;
                const raw = source.slice(0, match[0].length);
                const text = raw.slice(marks, -marks);
                const tokens = this.lexer.inlineTokens(text);
                if (marks === 1) return { type: 'em', raw, text, tokens };
                const strong = { type: 'strong', raw, text, tokens };
                return marks === 2 ? strong : { type: 'em', raw, text, tokens: [strong] };
            }
            return undefined;
        }
    };
    const renderer = {
        html: token => token.block ? keepDocumentHtml(token.text) : token.text,
        checkbox: ({ checked }) => checked ? '\u2611 ' : '\u2610 '
    };
    return new marked.Marked({
        tokenizer,
        renderer,
        walkTokens(token) {
            // Chinese has no space where a line was broken.
            if (token.type === 'text' && !token.tokens) token.text = token.text.replace(WIDE_LINE_BREAK, '$1');
        }
    });
}

function keepDocumentHtml(source) {
    const scanner = new RegExp(`<!--|${HTML_TAG_SOURCE}|<`, 'gi');
    const closers = new Map();
    let output = '';
    let copied = 0;
    for (let match = scanner.exec(source); match; match = scanner.exec(source)) {
        let [kept] = match;
        const name = TEXT_STYLE_TAG.exec(kept)?.[1].toLowerCase();
        if (kept === '<!--') {
            const end = closers.get(kept) === -1 ? -1 : source.indexOf('-->', match.index + 4);
            closers.set(kept, end);
            if (end >= 0) scanner.lastIndex = end + 3;
            kept = end < 0 ? '&lt;!--' : '';
        } else if (kept === '<') {
            kept = '&lt;';
        } else if (name) {
            if ((closers.get(name) ?? 0) >= 0 && (closers.get(name) ?? 0) <= match.index) {
                const closer = new RegExp(`</${name}\\s*>`, 'gi');
                closer.lastIndex = scanner.lastIndex;
                closers.set(name, closer.exec(source)?.index ?? -1);
            }
            if (closers.get(name) === -1) kept = name.length === 1 ? `&lt;${kept.slice(1)}` : '';
        }
        output += source.slice(copied, match.index) + kept;
        copied = scanner.lastIndex;
    }
    output += source.slice(copied);
    // A table that was cut off must not swallow the rest of the document.
    const open = (output.match(/<table\b/gi)?.length || 0) - (output.match(/<\/table\s*>/gi)?.length || 0);
    return output + '</table>'.repeat(Math.max(0, open));
}

const ALLOWED_HTML = {
    ALLOWED_TAGS: ('a abbr address article aside b big blockquote br caption center cite code col colgroup dd del details dfn div dl dt '
        + 'em figcaption figure font footer h1 h2 h3 h4 h5 h6 header hr i img ins kbd label li main mark nav nobr ol p pre q s samp '
        + 'section small span strike strong sub summary sup table tbody td tfoot th thead tr tt u ul var wbr').split(' '),
    ALLOWED_ATTR: ('align alt border class colspan dir height href lang open rel reversed rowspan src start style target title type '
        + 'valign value width').split(' '),
    ALLOW_ARIA_ATTR: false,
    ALLOW_DATA_ATTR: false
};
const ALLOWED_STYLE = /^\s*(?:text-align|vertical-align|width|height|max-width)\s*:\s*[\w.%\s-]+$/i;
let configuredPurifier = null;

// Recognized text comes from a document that somebody else wrote. It may use
// tables and emphasis, but not cover the page, collect input, or leave the app.
function sanitizeDocumentHtml(html) {
    if (configuredPurifier !== DOMPurify) {
        configuredPurifier = DOMPurify;
        DOMPurify.addHook('uponSanitizeAttribute', (node, data) => {
            if (data.attrName === 'style') {
                data.attrValue = data.attrValue.split(';').filter(rule => ALLOWED_STYLE.test(rule)).join(';');
                data.keepAttr = Boolean(data.attrValue);
            } else if (data.attrName === 'class') {
                data.keepAttr = /^language-[\w+#.-]+$/.test(data.attrValue);
            }
        });
        DOMPurify.addHook('afterSanitizeAttributes', (node) => {
            if (node.nodeName !== 'A') return;
            node.removeAttribute('target');
            node.removeAttribute('rel');
            const address = node.getAttribute('href');
            if (/^(?:https?|ftp|mailto|tel):/i.test(address || '')) {
                node.setAttribute('target', '_blank');
                node.setAttribute('rel', 'noopener noreferrer');
            } else if (address !== null) {
                // An address inside the source document leads nowhere here.
                node.removeAttribute('href');
                node.setAttribute('title', address);
            }
        });
    }
    return DOMPurify.sanitize(html, ALLOWED_HTML);
}

function renderMarkdownHtml(markdown) {
    if (!window.DOMPurify || typeof window.DOMPurify.sanitize !== 'function') {
        return `<pre class="sanitizer-unavailable">${escapeHtml(markdown)}</pre>`;
    }
    const { text, math } = stashMathSegments(String(markdown || '').replace(PLACEHOLDER_CHARACTERS, ''));
    const tables = [];
    let source = '';
    let copied = 0;
    for (const [start, end] of htmlTableRanges(text)) {
        source += `${text.slice(copied, start)}\n\n\ufdd1${tables.length}\ufdd2\n\n`;
        tables.push(keepDocumentHtml(text.slice(start, end)));
        copied = end;
    }
    source += text.slice(copied);
    markdownParser ??= createMarkdownParser();
    let parsed;
    try {
        parsed = markdownParser.parse(source);
    } catch (error) {
        // A model that keeps repeating a mark can nest deeper than the parser goes.
        console.warn('Showing unparsed text', error);
        parsed = `<p>${escapeHtml(source).replaceAll('\n', '<br>')}</p>`;
    }
    const html = parsed
        .replace(/\ufdd1(\d+)\ufdd2/g, (token, index) => tables[index])
        .replace(/\ufdd0(\d+)\ufdd2/g, (token, index) => escapeHtml(math[index]));
    return sanitizeDocumentHtml(html);
}

function stashMathSegments(markdown) {
    const math = [];
    const store = (value) => {
        math.push(value);
        return `\ufdd0${math.length - 1}\ufdd2`;
    };
    return { text: replaceMathSegments(markdown, store), math };
}

const MATH_CLOSERS = { '$$': '$$', '\\[': '\\]', '\\(': '\\)' };

// Replace every formula, in one left-to-right pass so that formulas never nest
// and an unclosed delimiter costs no rescanning.
function replaceMathSegments(text, replace) {
    const scanner = /\\[^\n]|\$|\n/g;
    const unclosed = new Set();
    let output = '';
    let copied = 0;
    let opener = -1;
    const take = (start, end) => {
        output += text.slice(copied, start) + replace(text.slice(start, end));
        copied = end;
        scanner.lastIndex = end;
        opener = -1;
    };
    for (let match = scanner.exec(text); match; match = scanner.exec(text)) {
        const at = match.index;
        const closer = MATH_CLOSERS[text.slice(at, at + 2)];
        if (closer && !unclosed.has(closer)) {
            const end = text.indexOf(closer, at + 2);
            if (end >= 0) {
                take(at, end + 2);
                continue;
            }
            unclosed.add(closer);
        }
        if (match[0] === '\n') opener = -1;
        else if (match[0] === '$') {
            if (opener >= 0 && isInlineMath(text, opener, at)) take(opener, at + 1);
            else opener = at;
        }
    }
    return output + text.slice(copied);
}

const HTML_TAG_IN_MATH = /<\/[a-z][a-z0-9]*\s*>|<(?:t[dhr]|table|thead|tbody|tfoot|colgroup|col|caption|br|hr|p|div|span|img|a|ul|ol|li|h[1-6]|su[pb]|strong|em|code)\b[^<>]*>/i;
const PROSE_IN_MATH = /[\u3400-\u9fff]|(?:^|\s)(?!(?:sin|cos|tan|cot|sec|csc|log|exp|lim|max|min|sup|inf|det|mod|gcd|dim|arcsin|arccos|arctan)\b)[A-Za-z]{3,}/;

const MATH_OPERATOR = /[_^=+\-*/<>()[\]{}|≤≥≠≈×÷±∑∏∫√∈→←]/;

// Two dollar signs on a line are often two prices. Decide whether the text
// between the signs at start and end is a formula. Keep in step with
// _is_inline_math in exporters.py; tests/fixtures/inline_math.json checks both.
function isInlineMath(text, start, end) {
    const content = text.slice(start + 1, end);
    if (!content.trim() || HTML_TAG_IN_MATH.test(content)) return false;
    const before = text.slice(Math.max(0, start - 8), start);
    const amount = /^\s*[-+]?\.?\d/.test(content);
    // Signs in different cells of a Markdown table row.
    if (amount && /\s\|(?:\s|$)/.test(content)) return false;
    if (/\|\s*$/.test(before) && /^\s*\|\s|\s\|\s*$/.test(content)) return false;
    if (/\\[A-Za-z]/.test(content)) return true;
    // Inline code, a list of prices, "US$ ... HK$" and "5$ ...".
    if (/`|^\s*[,;:，。、；：)）]/.test(content)) return false;
    if (/(?:^|[^A-Za-z])(?:US|HK|NT|AU|CA|SG|NZ|MX)$/.test(before)) return false;
    if (/[A-Za-z0-9]$/.test(before) && /^\s/.test(content)) return false;
    const lopsided = /^\s/.test(content) !== /\s$/.test(content);
    const prose = PROSE_IN_MATH.test(content);
    if ((amount && (lopsided || prose)) || (lopsided && prose)) return false;
    if (prose && !MATH_OPERATOR.test(content) && /[\u3400-\u9fff]|\S\s+\S/.test(content)) return false;
    // "$5-$10": a digit after the second sign starts the next price.
    const after = text.slice(end + 1, end + 4);
    return /[\^_]/.test(content) || !(amount ? /^\s*\d/ : /^\d/).test(after);
}

const MATH_IGNORED_TAGS = ['script', 'noscript', 'style', 'textarea', 'pre', 'code', 'option'];

// KaTeX would pair up any two dollar signs, so give it only the confirmed ones.
function markInlineMath(container) {
    container.normalize();
    const walker = document.createTreeWalker(container, NodeFilter.SHOW_ELEMENT | NodeFilter.SHOW_TEXT, (node) => {
        if (node.nodeType === Node.TEXT_NODE) return NodeFilter.FILTER_ACCEPT;
        return node.matches(`${MATH_IGNORED_TAGS.join()},.katex`) ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_SKIP;
    });
    while (walker.nextNode()) {
        const node = walker.currentNode;
        if (!node.data.includes('$')) continue;
        node.data = replaceMathSegments(node.data, (value) =>
            MATH_CLOSERS[value.slice(0, 2)] ? value : `\\(${value.slice(1, -1)}\\)`);
    }
}

function renderMathWhenReady(container, retries = 20) {
    if (!window.renderMathInElement) {
        if (retries > 0) setTimeout(() => renderMathWhenReady(container, retries - 1), 150);
        return;
    }
    renderMath(container);
}

function renderMath(container, options = {}) {
    markInlineMath(container);
    renderMathInElement(container, {
        delimiters: [
            { left: '$$', right: '$$', display: true },
            { left: '\\[', right: '\\]', display: true },
            { left: '\\(', right: '\\)', display: false }
        ],
        ignoredTags: MATH_IGNORED_TAGS,
        throwOnError: false,
        strict: false,
        ...options
    });
}

function renderOfficialLayoutResult(task) {
    const blocks = collectOfficialRenderBlocks(task);
    if (!blocks.length) return { rendered: false, changed: false, mathRoots: [] };

    const context = officialLayoutRenderContext(task);
    const sourceContext = `${sourceRenderToken}:${currentZoom}`;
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
        renderedOfficialSourceContext = sourceContext;
    } else if (renderedOfficialSourceContext !== sourceContext) {
        clearSourceHighlight();
        clearSourceHotspots();
        existingBlocks.forEach((element, index) => addBlockHotspots(blocks[index], element));
        renderedOfficialSourceContext = sourceContext;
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

function addBlockHotspots(block, element) {
    addSourceHotspot(block, element);
    block.continuations?.forEach(part => addSourceHotspot(part, element));
}

function createOfficialLayoutBlockElement(block, blockKey, task) {
    const element = document.createElement('section');
    element.className = 'layout-linked-block official-layout-block';
    element.dataset.blockKey = blockKey;
    element.dataset.layoutLabel = layoutLabelText(block.label, block);
    element.dataset.page = String(block.page);
    element.dataset.blockIndex = String(block.blockIndex);

    element.innerHTML = block.content
        ? renderMarkdownHtml(rewriteBlockImageSources(block.content, block.pageResult, task))
        : fallbackBlockContent(block);

    addBlockHotspots(block, element);
    registerLinkedLayoutBlock(element, block);
    bindLinkedBlockEvents(element, block);
    return element;
}

function officialLayoutRenderContext(task) {
    return [
        task?.id || '',
        currentLanguage,
        ...ignoredLayoutLabels(task)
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
    const ignored = ignoredLayoutLabels(task);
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
            if (ignored.has(String(label).toLowerCase())) return;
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

// What the result was made with, so that it shows what copies and exports contain.
function ignoredLayoutLabels(task) {
    const { markdownIgnoreLabels } = task?.benchmark?.parsingSettings || currentParsingSettingsSnapshot();
    const names = { number: ['page_number', 'page_num'], footnote: ['page_footnote'] };
    return new Set((markdownIgnoreLabels || []).flatMap((label) => [label, ...(names[label] || [])]));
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
    linkedLayoutBlockByElement.set(element, block);
    // Zooming links the same elements to redrawn pages.
    if (boundLinkedElements.has(element)) return;
    boundLinkedElements.add(element);
    const linkedBlock = event => (!event.target?.closest || event.target.closest('.layout-linked-block') === element)
        && linkedLayoutBlockByElement.get(element);
    const preview = event => {
        const current = linkedBlock(event);
        if (current) activateLinkedBlock(element, current);
    };
    const locate = event => {
        const current = linkedBlock(event);
        if (current) activateLinkedBlock(element, current, { scrollSource: true });
    };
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
    els.markdownView.querySelectorAll('.layout-linked-block').forEach((element) => {
        element.classList.remove('layout-linked-block', 'active');
        linkedLayoutBlockByElement.delete(element);
    });
    linkedLayoutEntries = [];
    const linkToken = ++sourceLinkToken;
    if (!task?.ocrResults?.length) return;
    const pdf = currentPdf;
    if (pdf && isOvisOCR3Task(task) && !pdfSourceTextIndexes.has(pdf)) {
        indexPdfSourceText(pdf).then(() => {
            if (linkToken === sourceLinkToken && pdf === currentPdf && getActiveTask() === task) linkMarkdownToSourceBlocks(task);
        });
        return;
    }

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
        const text = normalizeMatchText(blockText(element));
        if (!isImageBlock && text.length < 2) return;

        let match = isImageBlock
            ? findVisualLayoutBlock(element, blocks, usedVisualBlocks)
            : findBestLayoutBlock(text, blocks, cursor) || findCaptionLayoutBlock(text, blocks, cursor);
        const hint = match?.block || blocks[cursor];
        const nativeIndex = nativeIndexes?.get(hint?.page || 1);
        const authoritativeText = nativeIndex?.text.length >= Math.min(200,(pageTextLengths.get(hint?.page||1)||0)*0.4);
        if (!isImageBlock && element.tagName !== 'TABLE' && nativeIndex?.text && authoritativeText && !match?.block.sourceOrderVerified) {
            const native = findPdfSourceTextBlock(blockText(element), hint, nativeCursors);
            // Never present a guessed model box as a verified source-text location.
            if (!native) return;
            match = {index:match?.index ?? cursor,block:{label:'text',...match?.block,...native}};
        }
        if (!match) return;
        if (isImageBlock) usedVisualBlocks.add(match.index);

        if (!match.guessed) cursor = Math.max(cursor, match.index);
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
            behavior: scrollBehavior(behavior)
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
        if (element.tagName === 'DIV' && !isMarkdownImageBlock(element) && !isFigureTitleText(blockText(element))) {
            return false;
        }

        const imageHost = element.tagName === 'IMG' ? element.closest('p,div') || element : element;
        const target = ['P', 'DIV'].includes(imageHost.tagName) && imageHost.querySelector('img') ? imageHost : element;
        if (seen.has(target)) return false;

        const hasText = Boolean(target.textContent.trim());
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

// A caption is often recognized a little differently in the layout. Its number
// tells it apart from a sentence such as "Figure 2 shows ...".
function findCaptionLayoutBlock(text, blocks, cursor) {
    const caption = /^(figure|fig|table|algorithm|图|表|算法)\s*(\d+(?:[-–]\d+)*)/.exec(text);
    if (!caption) return null;
    const numbered = new RegExp(`^${caption[1]}\\s*${caption[2]}(?![\\d–-])`);
    const end = Math.min(blocks.length, cursor + 18);
    for (let index = Math.max(0, cursor - 1); index < end; index += 1) {
        const label = String(blocks[index].label || '').toLowerCase();
        if (/title|caption|algorithm/.test(label) && numbered.test(blocks[index].text)) {
            return { index, block: blocks[index], score: 1, guessed: true };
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
    positionSourceOverlayBox(box, block);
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
    if (!surface?.element || !surface.layer || !Array.isArray(position?.bbox)) return;

    const box = document.createElement('div');
    box.className = 'source-highlight-box source-highlight-box-streaming';
    positionSourceOverlayBox(box, {
        bbox: position.bbox,
        pageWidth: Number(position.pageWidth || UNLIMITED_OCR_COORDINATE_SIZE),
        pageHeight: Number(position.pageHeight || UNLIMITED_OCR_COORDINATE_SIZE)
    });

    const label = document.createElement('span');
    label.className = 'source-highlight-label';
    label.textContent = position?.label ? layoutLabelText(position.label, position.parser || position.modelId ? position : getActiveTask()) : t('解析中');
    box.appendChild(label);
    surface.layer.appendChild(box);
}

function showPPOCRSourceHighlight(line) {
    clearSourceHighlight();
    const block = ppocrSourceBlock(line);
    const surface = block && sourcePageSurface(line.sourcePage);
    if (!surface) return;

    const box = document.createElement('div');
    box.className = 'source-highlight-box source-highlight-box-ocr';
    positionSourceOverlayBox(box, block);
    surface.layer.appendChild(box);
}

function clearSourceHighlight() {
    els.sourceViewer.querySelectorAll('.source-highlight-box').forEach((box) => box.remove());
}

function addPPOCRSourceHotspot(line, markdownElement, toolbar) {
    const block = ppocrSourceBlock(line);
    const surface = block && sourcePageSurface(line.sourcePage);
    if (!surface) return;

    const hotspot = document.createElement('button');
    hotspot.type = 'button';
    hotspot.className = 'source-link-hotspot source-ocr-hotspot';
    ppocrSourceHotspots.set(markdownElement, hotspot);
    hotspot.setAttribute('aria-label', line.text || 'OCR');
    hotspot.dataset.page = String(line.sourcePage || '');
    hotspot.dataset.pageResultIndex = String(line.pageResultIndex ?? '');
    hotspot.dataset.lineIndex = String(line.index ?? '');
    positionSourceOverlayBox(hotspot, block);

    const preview = () => previewPPOCRLine(markdownElement, line);
    const locate = () => {
        scrollElementIntoContainer(markdownElement, els.markdownView, 'smooth');
        // Moves on to the line, where the toolbar is one Tab away.
        markdownElement.focus({ preventScroll: true });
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
    positionSourceOverlayBox(hotspot, block);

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

function positionSourceOverlayBox(element, block) {
    const [x1, y1, x2, y2] = block.bbox.map(Number);
    // The layer covers the page, so percentages stay right when the page is resized.
    element.style.left = `${(x1 / block.pageWidth) * 100}%`;
    element.style.top = `${(y1 / block.pageHeight) * 100}%`;
    element.style.width = `${((x2 - x1) / block.pageWidth) * 100}%`;
    element.style.height = `${((y2 - y1) / block.pageHeight) * 100}%`;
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

function scrollBehavior(preferred) {
    return window.matchMedia?.('(prefers-reduced-motion: reduce)').matches ? 'auto' : preferred;
}

function scrollElementIntoContainer(element, container, behavior = 'smooth') {
    const elementRect = element.getBoundingClientRect();
    const containerRect = container.getBoundingClientRect();
    const offset = elementRect.top - containerRect.top;
    const centeredTop = container.scrollTop + offset - (container.clientHeight / 2) + (elementRect.height / 2);
    container.scrollTo({ top: Math.max(centeredTop, 0), behavior: scrollBehavior(behavior) });
}

function layoutLabelText(label, context = null) {
    const raw = String(label || '').trim();
    const parser = parserId(context?.parser || context?.modelId);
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
            <h3>${escapeHtml(t('拖拽或粘贴文件到这里'))}</h3>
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
    if (shouldResumeTask(task)) return task.status === 'error' ? t('部分页面解析失败') : t('解析中断');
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

// Only the text changes, so the pages that are finished stay untouched.
function updateElapsedTime(task) {
    const message = els.markdownView.querySelector(':scope > .empty-result');
    if (message && getActiveTask() === task && activeResultView === 'markdown') message.textContent = emptyResultText(task);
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
    const saved = localStorage.getItem(PDF_BATCH_SIZE_STORAGE_KEY);
    if (!localStorage.getItem(PDF_BATCH_RESTORED_STORAGE_KEY)) {
        // Earlier versions reset every choice to 1 on the next visit. Go back to
        // the recommended size once. A 1 chosen from now on is kept.
        localStorage.setItem(PDF_BATCH_RESTORED_STORAGE_KEY, '1');
        if (saved === '1') localStorage.removeItem(PDF_BATCH_EXPLICIT_STORAGE_KEY);
    }
    if (saved) els.pdfBatchSizeInput.value = String(clampPdfBatchSize(saved));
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
    const maxPages = Number(availableModels.find((item) => item.id === modelId)?.capabilities?.maxPages) || 0;
    if (maxPages > 0) return Math.min(maxPages, getConfiguredPdfBatchSize());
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

async function enhanceOvisDocument(task, signal, checkpoint = async () => {}) {
    const options = task.ovisOptions;
    const originalMarkdown = task.ovisResult?.originalMarkdown ?? task.markdown;
    task.ovisResult = {...(task.ovisResult || {}), originalMarkdown,
        enhancement: {status:'processing', warnings:[]}};
    task.ovisEnhancementStatus = 'processing';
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
        if (!result.enhancement || typeof result.markdown !== 'string') throw new Error(t('跨页重建服务未返回完整结果，请更新模型服务'));
        const prepared = prepareBatchResult(result,`${task.id}_enhanced`,{},task);
        task.markdown = prepared.markdown;
        Object.assign(task.images, prepared.images);
        archiveOvisOriginalResult(task, result, `${task.id}_enhanced`);
        task.ovisResult.enhancement = result.enhancement;
        task.ovisEnhancementStatus = result.enhancement.status;
        task.updatedAt = Date.now();
        await checkpoint();
        if (result.enhancement.status !== 'complete') throw new Error(t('跨页表格重建部分完成，原始逐页结果已保留，可单独重试增强阶段'));
    } catch (error) {
        task.ovisResult.enhancement = {...task.ovisResult.enhancement, status:'partial',
            warnings:[...(task.ovisResult.enhancement.warnings || []), {message:error.message}]};
        task.ovisEnhancementStatus = 'partial';
        await checkpoint();
        throw error;
    }
}

function createId() {
    return `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`;
}
