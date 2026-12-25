const state = {
  mode: 'best',
  inspected: null,
  tasks: [],
  openLogIds: new Set(),
};

const els = {
  versionPill: document.getElementById('versionPill'),
  updateBtn: document.getElementById('updateBtn'),
  openDirTopBtn: document.getElementById('openDirTopBtn'),
  openDirBtn: document.getElementById('openDirBtn'),
  themeBtn: document.getElementById('themeBtn'),
  themeIconMoon: document.getElementById('themeIconMoon'),
  themeIconSun: document.getElementById('themeIconSun'),
  urlInput: document.getElementById('urlInput'),
  clearUrlBtn: document.getElementById('clearUrlBtn'),
  inspectBtn: document.getElementById('inspectBtn'),
  downloadBtn: document.getElementById('downloadBtn'),
  modeSegmented: document.getElementById('modeSegmented'),
  customFormatRow: document.getElementById('customFormatRow'),
  formatIdInput: document.getElementById('formatIdInput'),
  outputDirInput: document.getElementById('outputDirInput'),
  subtitlesToggle: document.getElementById('subtitlesToggle'),
  playlistToggle: document.getElementById('playlistToggle'),
  cookieSelect: document.getElementById('cookieSelect'),
  cookiesFileInput: document.getElementById('cookiesFileInput'),
  pickCookiesBtn: document.getElementById('pickCookiesBtn'),
  clearCookiesBtn: document.getElementById('clearCookiesBtn'),
  proxyInput: document.getElementById('proxyInput'),
  statusBanner: document.getElementById('statusBanner'),
  previewCard: document.getElementById('previewCard'),
  previewThumb: document.getElementById('previewThumb'),
  previewExtractor: document.getElementById('previewExtractor'),
  previewDuration: document.getElementById('previewDuration'),
  previewTitle: document.getElementById('previewTitle'),
  previewUploader: document.getElementById('previewUploader'),
  formatsSection: document.getElementById('formatsSection'),
  formatsList: document.getElementById('formatsList'),
  tasksList: document.getElementById('tasksList'),
  clearTasksBtn: document.getElementById('clearTasksBtn'),
  filesList: document.getElementById('filesList'),
  refreshFilesBtn: document.getElementById('refreshFilesBtn'),
};

function applyTheme(theme) {
  document.documentElement.setAttribute('data-theme', theme);
  localStorage.setItem('ytdlp_theme', theme);
  const isDark = theme === 'dark';
  els.themeIconMoon.classList.toggle('hidden', isDark);
  els.themeIconSun.classList.toggle('hidden', !isDark);
}

function initTheme() {
  const saved = localStorage.getItem('ytdlp_theme');
  if (saved === 'dark' || saved === 'light') {
    applyTheme(saved);
  } else {
    const prefersDark = window.matchMedia('(prefers-color-scheme: dark)').matches;
    applyTheme(prefersDark ? 'dark' : 'light');
  }
}

let bannerTimer = null;
function showBanner(msg, type = 'info') {
  els.statusBanner.textContent = msg;
  els.statusBanner.className = `banner ${type}`;
  clearTimeout(bannerTimer);
  if (type !== 'error') {
    bannerTimer = setTimeout(() => {
      els.statusBanner.classList.add('hidden');
    }, 4500);
  }
}

function escapeHtml(str) {
  return String(str ?? '')
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;')
    .replaceAll("'", '&#39;');
}

function statusLabel(status) {
  switch (status) {
    case 'queued': return '排队中';
    case 'downloading': return '下载中';
    case 'merging': return '合并中';
    case 'paused': return '已暂停';
    case 'completed': return '已完成';
    case 'error': return '失败';
    case 'cancelled': return '已取消';
    default: return status;
  }
}

async function apiJson(url, options = {}) {
  const res = await fetch(url, {
    headers: { 'Content-Type': 'application/json' },
    ...options,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new Error(data.error || `请求失败 (${res.status})`);
  }
  return data;
}

function setMode(mode) {
  state.mode = mode;
  for (const btn of els.modeSegmented.querySelectorAll('.seg-item')) {
    btn.classList.toggle('active', btn.dataset.mode === mode);
  }
  els.customFormatRow.classList.toggle('hidden', mode !== 'custom');
}

function renderPreview(info) {
  state.inspected = info;
  els.previewCard.classList.remove('hidden');
  els.previewTitle.textContent = info.title || '未命名视频';
  els.previewUploader.textContent = info.uploader ? `UP主 / 频道：${info.uploader}` : '';
  els.previewExtractor.textContent = info.extractor || '视频';
  els.previewDuration.textContent = info.duration || '';
  els.previewDuration.classList.toggle('hidden', !info.duration);

  if (info.thumbnail) {
    els.previewThumb.src = info.thumbnail;
    els.previewThumb.classList.remove('hidden');
  } else {
    els.previewThumb.classList.add('hidden');
  }

  const formats = Array.isArray(info.formats) ? info.formats : [];
  if (formats.length === 0) {
    els.formatsSection.classList.add('hidden');
    return;
  }
  els.formatsSection.classList.remove('hidden');
  els.formatsList.innerHTML = formats
    .map((f) => {
      const codec = [f.vcodec, f.acodec].filter(Boolean).join(' + ');
      const fps = f.fps ? ` · ${f.fps}fps` : '';
      const size = f.sizeText ? ` · ${f.sizeText}` : '';
      return `
        <button class="format-chip" type="button" data-format-id="${escapeHtml(f.id)}">
          <div class="format-chip-top">
            <span>${escapeHtml(f.resolution)}${escapeHtml(fps)}</span>
            <span class="format-chip-id">#${escapeHtml(f.id)}</span>
          </div>
          <div class="format-chip-meta">${escapeHtml(f.ext)}${codec ? ` · ${escapeHtml(codec)}` : ''}${escapeHtml(size)}</div>
        </button>
      `;
    })
    .join('');

  for (const chip of els.formatsList.querySelectorAll('.format-chip')) {
    chip.addEventListener('click', () => {
      setMode('custom');
      els.formatIdInput.value = chip.dataset.formatId;
      showBanner(`已选择格式编号 #${chip.dataset.formatId}，点击「下载」即可开始`, 'success');
    });
  }
}

function renderTasks() {
  if (state.tasks.length === 0) {
    els.tasksList.innerHTML = '<div class="empty-state">暂无下载任务，粘贴链接即可开始。</div>';
    return;
  }

  // 保存已展开日志框的滚动位置，避免进度刷新时抖动或自动收起
  const scrollMap = new Map();
  for (const d of els.tasksList.querySelectorAll('.task-log-details[data-log-id]')) {
    const id = d.dataset.logId;
    if (d.open) state.openLogIds.add(id);
    else state.openLogIds.delete(id);
    const box = d.querySelector('.task-log-box');
    if (box) scrollMap.set(id, box.scrollTop);
  }

  els.tasksList.innerHTML = state.tasks
    .map((t) => {
      const pct = Number.isFinite(t.progress) ? t.progress : 0;
      const active = t.status === 'downloading' || t.status === 'merging';
      const stats = [
        `${pct.toFixed(1)}%`,
        t.totalSize ? t.totalSize : '',
        t.speed ? t.speed : '',
        t.eta ? `剩余 ${t.eta}` : '',
      ].filter(Boolean);

      const logsText = Array.isArray(t.logs) ? t.logs.join('\n') : '';
      const isOpen = state.openLogIds.has(t.id) ? ' open' : '';
      return `
        <div class="task-item" data-task-id="${escapeHtml(t.id)}">
          <div class="task-top">
            <div class="task-title">${escapeHtml(t.title || t.url)}</div>
            <span class="task-status ${escapeHtml(t.status)}">${escapeHtml(statusLabel(t.status))}</span>
          </div>
          <div class="progress-track">
            <div class="progress-fill ${escapeHtml(t.status)}" style="width: ${Math.max(0, Math.min(100, pct))}%"></div>
          </div>
          <div class="task-bottom">
            <div class="task-stats">${stats.map((s) => `<span>${escapeHtml(s)}</span>`).join('')}</div>
            <div class="task-actions">
              ${t.status === 'downloading' ? `<button class="text-btn" type="button" data-pause-id="${escapeHtml(t.id)}">暂停</button>` : ''}
              ${(t.status === 'paused' || t.status === 'cancelled' || t.status === 'error') ? `<button class="text-btn" type="button" data-retry-id="${escapeHtml(t.id)}">继续下载</button>` : ''}
              ${(active || t.status === 'paused') ? `<button class="text-btn danger" type="button" data-cancel-id="${escapeHtml(t.id)}">取消</button>` : ''}
            </div>
          </div>
          ${t.filename ? `<div class="task-stats"><span>文件：${escapeHtml(t.filename)}</span></div>` : ''}
          ${t.error ? `<div class="task-error">${escapeHtml(t.error)}</div>` : ''}
          ${logsText ? `
            <details class="task-log-details" data-log-id="${escapeHtml(t.id)}"${isOpen}>
              <summary>查看日志</summary>
              <div class="task-log-box">${escapeHtml(logsText)}</div>
            </details>
          ` : ''}
        </div>
      `;
    })
    .join('');

  for (const d of els.tasksList.querySelectorAll('.task-log-details[data-log-id]')) {
    const id = d.dataset.logId;
    d.addEventListener('toggle', () => {
      if (d.open) state.openLogIds.add(id);
      else state.openLogIds.delete(id);
    });
    const box = d.querySelector('.task-log-box');
    if (box && scrollMap.has(id)) {
      box.scrollTop = scrollMap.get(id);
    }
  }

  // 取消/继续按钮改用 tasksList 事件委托，避免进度刷新重绘时点击失效
}

function upsertTask(task) {
  const idx = state.tasks.findIndex((t) => t.id === task.id);
  const prevStatus = idx >= 0 ? state.tasks[idx].status : null;
  if (idx >= 0) state.tasks[idx] = task;
  else state.tasks.unshift(task);
  renderTasks();
  if (task.status === 'completed' && prevStatus !== 'completed') {
    loadFiles();
  }
}

function getDesktopApi() {
  return window.pywebview && window.pywebview.api ? window.pywebview.api : null;
}

function unwrapDesktopError(err) {
  if (!err) return '操作失败';
  const msg = typeof err === 'string' ? err : (err.message || String(err));
  return msg.replace(/^Error:\s*/i, '');
}

async function apiHealth() {
  const py = getDesktopApi();
  if (py) return py.health();
  return apiJson('/api/health');
}

async function apiFiles() {
  const py = getDesktopApi();
  if (py) return py.list_files();
  return apiJson('/api/files');
}

async function apiInspect(payload) {
  const py = getDesktopApi();
  if (py) return py.inspect_url(payload);
  return apiJson('/api/inspect', { method: 'POST', body: JSON.stringify(payload) });
}

async function apiDownload(payload) {
  const py = getDesktopApi();
  if (py) return py.start_download(payload);
  return apiJson('/api/download', { method: 'POST', body: JSON.stringify(payload) });
}

async function apiPause(id) {
  const py = getDesktopApi();
  if (py) return py.pause_task(id);
  throw new Error('当前模式暂不支持暂停');
}

async function apiCancel(id) {
  const py = getDesktopApi();
  if (py) return py.cancel_task(id);
  return apiJson(`/api/tasks/${id}/cancel`, { method: 'POST' });
}

async function apiRetry(id) {
  const py = getDesktopApi();
  if (py) return py.retry_task(id);
  throw new Error('当前模式暂不支持一键续传，请重新点击下载');
}

async function apiClearTasks() {
  const py = getDesktopApi();
  if (py) return py.clear_tasks();
  return apiJson('/api/tasks/clear', { method: 'POST' });
}

async function apiOpenDir(payload) {
  const py = getDesktopApi();
  if (py) return py.open_dir(payload);
  return apiJson('/api/open-dir', { method: 'POST', body: JSON.stringify(payload) });
}

async function apiUpdate() {
  const py = getDesktopApi();
  if (py) return py.update_ytdlp();
  return apiJson('/api/update', { method: 'POST' });
}

window.__onDesktopTask = (task) => upsertTask(task);
window.__onDesktopSnapshot = (items) => {
  state.tasks = Array.isArray(items) ? items : [];
  renderTasks();
};

async function loadHealth() {
  try {
    const info = await apiHealth();
    els.versionPill.textContent = info.ytDlpVersion || '未知';
    if (info.outputDir) els.outputDirInput.value = info.outputDir;
    if (info.proxy) els.proxyInput.value = info.proxy;
    if (info.cookieBrowser) els.cookieSelect.value = info.cookieBrowser;
    if (info.cookiesFile) els.cookiesFileInput.value = info.cookiesFile;
  } catch (err) {
    els.versionPill.textContent = '离线';
    showBanner(`无法连接本地服务：${unwrapDesktopError(err)}`, 'error');
  }
}

async function loadFiles() {
  try {
    const data = await apiFiles();
    const files = Array.isArray(data.files) ? data.files : [];
    if (files.length === 0) {
      els.filesList.innerHTML = '<div class="empty-state">目录中暂无文件。</div>';
      return;
    }
    els.filesList.innerHTML = files
      .map(
        (f) => `
        <div class="file-row">
          <span class="file-name" title="${escapeHtml(f.name)}">${escapeHtml(f.name)}</span>
          <span class="file-size">${escapeHtml(f.size)}</span>
        </div>
      `
      )
      .join('');
  } catch {
    els.filesList.innerHTML = '<div class="empty-state">读取文件列表失败。</div>';
  }
}

function connectEvents() {
  if (getDesktopApi()) {
    getDesktopApi().get_tasks().then((items) => {
      state.tasks = Array.isArray(items) ? items : [];
      renderTasks();
    }).catch(() => {});
    return;
  }
  const es = new EventSource('/api/events');
  es.addEventListener('snapshot', (e) => {
    try {
      state.tasks = JSON.parse(e.data);
      renderTasks();
    } catch {
      // ignore
    }
  });
  es.addEventListener('task', (e) => {
    try {
      upsertTask(JSON.parse(e.data));
    } catch {
      // ignore
    }
  });
}

function extractUrl(text) {
  const raw = String(text || '').trim();
  if (!raw) return '';
  const m = raw.match(/https?:\/\/[^\s"'<>，。；、！\]）】]+/i);
  if (!m) return raw;
  return m[0].replace(/[.,;:!?)\]】]+$/, '');
}

function resetCustomFormatIfChanged(newUrl) {
  const prevUrl = state.inspected?.webpageUrl || '';
  if (state.mode === 'custom' && newUrl && newUrl !== prevUrl) {
    setMode('best');
    els.formatIdInput.value = '';
  }
}

async function handleInspect() {
  const raw = els.urlInput.value.trim();
  const url = extractUrl(raw);
  if (url && url !== raw) {
    els.urlInput.value = url;
    els.clearUrlBtn.classList.remove('hidden');
  }
  resetCustomFormatIfChanged(url);
  if (!url) {
    showBanner('请先粘贴视频链接', 'error');
    els.urlInput.focus();
    return;
  }
  els.inspectBtn.disabled = true;
  els.inspectBtn.textContent = '解析中…';
  try {
    const info = await apiInspect({
      url,
      cookieBrowser: els.cookieSelect.value,
      cookiesFile: els.cookiesFileInput.value.trim(),
      proxy: els.proxyInput.value.trim(),
    });
    renderPreview(info);
    showBanner(`解析成功：${info.title}`, 'success');
  } catch (err) {
    showBanner(unwrapDesktopError(err), 'error');
  } finally {
    els.inspectBtn.disabled = false;
    els.inspectBtn.textContent = '解析';
  }
}

async function handleDownload() {
  const raw = els.urlInput.value.trim();
  const url = extractUrl(raw);
  if (url && url !== raw) {
    els.urlInput.value = url;
    els.clearUrlBtn.classList.remove('hidden');
  }
  if (!url) {
    showBanner('请先粘贴视频链接', 'error');
    els.urlInput.focus();
    return;
  }
  if (state.mode === 'custom' && !els.formatIdInput.value.trim()) {
    showBanner('请输入自定义格式编号，或先解析后点击选择', 'error');
    els.formatIdInput.focus();
    return;
  }
  els.downloadBtn.disabled = true;
  try {
    const title = state.inspected && state.inspected.webpageUrl === url
      ? state.inspected.title
      : (state.inspected?.title || url);
    const task = await apiDownload({
      url,
      title,
      thumbnail: state.inspected?.thumbnail || '',
      mode: state.mode,
      formatId: els.formatIdInput.value.trim(),
      outputDir: els.outputDirInput.value.trim(),
      subtitles: els.subtitlesToggle.checked,
      playlist: els.playlistToggle.checked,
      cookieBrowser: els.cookieSelect.value,
      cookiesFile: els.cookiesFileInput.value.trim(),
      proxy: els.proxyInput.value.trim(),
    });
    upsertTask(task);
    showBanner('已加入下载队列', 'success');
  } catch (err) {
    showBanner(unwrapDesktopError(err), 'error');
  } finally {
    els.downloadBtn.disabled = false;
  }
}

async function handleOpenDir() {
  try {
    await apiOpenDir({ outputDir: els.outputDirInput.value.trim() });
  } catch (err) {
    showBanner(unwrapDesktopError(err), 'error');
  }
}

async function handleUpdate() {
  els.updateBtn.disabled = true;
  const orig = els.updateBtn.innerHTML;
  els.updateBtn.textContent = '更新中…';
  try {
    const res = await apiUpdate();
    if (res.version) els.versionPill.textContent = res.version;
    showBanner(res.message || '已完成更新检查', res.ok ? 'success' : 'error');
  } catch (err) {
    showBanner(unwrapDesktopError(err), 'error');
  } finally {
    els.updateBtn.disabled = false;
    els.updateBtn.innerHTML = orig;
  }
}

// 绑定事件
els.themeBtn.addEventListener('click', () => {
  const current = document.documentElement.getAttribute('data-theme');
  applyTheme(current === 'dark' ? 'light' : 'dark');
});

els.urlInput.addEventListener('input', () => {
  els.clearUrlBtn.classList.toggle('hidden', !els.urlInput.value);
});

els.urlInput.addEventListener('paste', (e) => {
  const pasted = (e.clipboardData || window.clipboardData)?.getData('text') || '';
  const extracted = extractUrl(pasted);
  if (extracted && /^https?:\/\//i.test(extracted) && extracted !== pasted.trim()) {
    e.preventDefault();
    els.urlInput.value = extracted;
    els.clearUrlBtn.classList.remove('hidden');
    showBanner('已从分享口令中自动提取视频链接', 'success');
  }
  resetCustomFormatIfChanged(extracted || pasted.trim());
});

els.urlInput.addEventListener('keydown', (e) => {
  if (e.key === 'Enter') handleInspect();
});

els.clearUrlBtn.addEventListener('click', () => {
  els.urlInput.value = '';
  els.clearUrlBtn.classList.add('hidden');
  els.previewCard.classList.add('hidden');
  state.inspected = null;
  els.urlInput.focus();
});

for (const btn of els.modeSegmented.querySelectorAll('.seg-item')) {
  btn.addEventListener('click', () => setMode(btn.dataset.mode));
}

els.inspectBtn.addEventListener('click', handleInspect);
els.downloadBtn.addEventListener('click', handleDownload);
els.openDirBtn.addEventListener('click', handleOpenDir);
els.openDirTopBtn.addEventListener('click', handleOpenDir);
els.updateBtn.addEventListener('click', handleUpdate);
els.refreshFilesBtn.addEventListener('click', loadFiles);

els.tasksList.addEventListener('click', async (e) => {
  const pauseBtn = e.target.closest('[data-pause-id]');
  if (pauseBtn) {
    pauseBtn.disabled = true;
    pauseBtn.textContent = '暂停中…';
    try {
      await apiPause(pauseBtn.dataset.pauseId);
    } catch (err) {
      pauseBtn.disabled = false;
      pauseBtn.textContent = '暂停';
      showBanner(unwrapDesktopError(err), 'error');
    }
    return;
  }

  const cancelBtn = e.target.closest('[data-cancel-id]');
  if (cancelBtn) {
    cancelBtn.disabled = true;
    cancelBtn.textContent = '取消中…';
    try {
      await apiCancel(cancelBtn.dataset.cancelId);
    } catch (err) {
      cancelBtn.disabled = false;
      cancelBtn.textContent = '取消';
      showBanner(unwrapDesktopError(err), 'error');
    }
    return;
  }

  const retryBtn = e.target.closest('[data-retry-id]');
  if (retryBtn) {
    retryBtn.disabled = true;
    retryBtn.textContent = '续传中…';
    try {
      await apiRetry(retryBtn.dataset.retryId);
    } catch (err) {
      retryBtn.disabled = false;
      retryBtn.textContent = '继续下载';
      showBanner(unwrapDesktopError(err), 'error');
    }
  }
});

els.pickCookiesBtn.addEventListener('click', async () => {
  const py = getDesktopApi();
  if (!py) {
    showBanner('请直接在输入框中填写 cookies.txt 的完整路径', 'info');
    return;
  }
  try {
    const res = await py.pick_cookies_file();
    if (res && res.cookiesFile) {
      els.cookiesFileInput.value = res.cookiesFile;
      showBanner('已选中 cookies.txt，可直接解析或下载', 'success');
    }
  } catch (err) {
    showBanner(unwrapDesktopError(err), 'error');
  }
});

els.clearCookiesBtn.addEventListener('click', () => {
  els.cookiesFileInput.value = '';
  showBanner('已清空 cookies.txt', 'info');
});

els.clearTasksBtn.addEventListener('click', async () => {
  try {
    await apiClearTasks();
  } catch (err) {
    showBanner(unwrapDesktopError(err), 'error');
  }
});

// 初始化（桌面端等待 pywebviewready 后再调用桥接 API）
let initialized = false;
function bootstrap() {
  if (initialized) return;
  initialized = true;
  initTheme();
  loadHealth();
  loadFiles();
  connectEvents();
}

if (window.location.protocol === 'file:') {
  initTheme();
  window.addEventListener('pywebviewready', bootstrap);
  setTimeout(bootstrap, 1200);
} else {
  bootstrap();
}
