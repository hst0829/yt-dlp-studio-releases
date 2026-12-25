import http from 'node:http';
import fs from 'node:fs';
import path from 'node:path';
import { spawn } from 'node:child_process';
import os from 'node:os';
import { fileURLToPath } from 'node:url';
import crypto from 'node:crypto';

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const PUBLIC_DIR = path.join(__dirname, 'public');
const CONFIG_PATH = path.join(__dirname, 'config.json');

const HOST = '127.0.0.1';
const PORT = Number(process.env.PORT || 8787);
const DEFAULT_OUTPUT_DIR = path.join(os.homedir(), 'Downloads');

// 优先使用工作区内的 yt-dlp.exe，其次回退到系统 PATH 中的 yt-dlp
const WORKSPACE_YTDLP = path.resolve(__dirname, '..', 'tools', 'yt-dlp', 'yt-dlp.exe');
const YTDLP_BIN = fs.existsSync(WORKSPACE_YTDLP) ? WORKSPACE_YTDLP : 'yt-dlp';

// 内存任务表与 SSE 客户端集合
const tasks = new Map();
const sseClients = new Set();
let ytDlpVersionCache = null;

const MIME_TYPES = {
  '.html': 'text/html; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.png': 'image/png',
  '.ico': 'image/x-icon',
};

function loadConfig() {
  try {
    if (fs.existsSync(CONFIG_PATH)) {
      const raw = JSON.parse(fs.readFileSync(CONFIG_PATH, 'utf8'));
      return {
        outputDir: typeof raw.outputDir === 'string' && raw.outputDir.trim()
          ? raw.outputDir.trim()
          : DEFAULT_OUTPUT_DIR,
        proxy: typeof raw.proxy === 'string' ? raw.proxy.trim() : '',
        cookieBrowser: typeof raw.cookieBrowser === 'string' ? raw.cookieBrowser : 'none',
      };
    }
  } catch {
    // 配置损坏时回退默认值
  }
  return {
    outputDir: DEFAULT_OUTPUT_DIR,
    proxy: '',
    cookieBrowser: 'none',
  };
}

function saveConfig(partial) {
  const next = { ...loadConfig(), ...partial };
  fs.writeFileSync(CONFIG_PATH, JSON.stringify(next, null, 2), 'utf8');
  return next;
}

function ensureDir(dirPath) {
  fs.mkdirSync(dirPath, { recursive: true });
}

function isValidHttpUrl(input) {
  try {
    const u = new URL(input);
    return u.protocol === 'http:' || u.protocol === 'https:';
  } catch {
    return false;
  }
}

function sendJson(res, status, data) {
  res.writeHead(status, {
    'Content-Type': 'application/json; charset=utf-8',
    'Cache-Control': 'no-store',
  });
  res.end(JSON.stringify(data));
}

function readJsonBody(req) {
  return new Promise((resolve, reject) => {
    let body = '';
    req.on('data', (chunk) => {
      body += chunk;
      if (body.length > 1024 * 1024) {
        req.destroy();
        reject(new Error('请求体过大'));
      }
    });
    req.on('end', () => {
      try {
        resolve(body ? JSON.parse(body) : {});
      } catch {
        reject(new Error('无效的 JSON 请求'));
      }
    });
    req.on('error', reject);
  });
}

function serializeTask(task) {
  return {
    id: task.id,
    url: task.url,
    title: task.title,
    thumbnail: task.thumbnail,
    mode: task.mode,
    outputDir: task.outputDir,
    status: task.status, // queued | downloading | merging | completed | error | cancelled
    progress: task.progress,
    speed: task.speed,
    eta: task.eta,
    totalSize: task.totalSize,
    filename: task.filename,
    error: task.error,
    logs: task.logs.slice(-40),
    createdAt: task.createdAt,
    updatedAt: task.updatedAt,
  };
}

function broadcast(event, payload) {
  const data = `event: ${event}\ndata: ${JSON.stringify(payload)}\n\n`;
  for (const res of sseClients) {
    try {
      res.write(data);
    } catch {
      sseClients.delete(res);
    }
  }
}

function pushTaskUpdate(task) {
  task.updatedAt = Date.now();
  broadcast('task', serializeTask(task));
}

function appendTaskLog(task, line) {
  const cleaned = line.trim();
  if (!cleaned) return;
  task.logs.push(cleaned);
  if (task.logs.length > 120) {
    task.logs.shift();
  }
}

function formatDuration(seconds) {
  if (!Number.isFinite(seconds) || seconds < 0) return '';
  const total = Math.floor(seconds);
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  if (h > 0) return `${h}:${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
  return `${m}:${String(s).padStart(2, '0')}`;
}

function formatBytes(bytes) {
  if (!Number.isFinite(bytes) || bytes <= 0) return '';
  const units = ['B', 'KB', 'MB', 'GB', 'TB'];
  let val = bytes;
  let idx = 0;
  while (val >= 1024 && idx < units.length - 1) {
    val /= 1024;
    idx += 1;
  }
  return `${val.toFixed(val >= 100 ? 0 : 1)} ${units[idx]}`;
}

function getYtDlpVersion(force = false) {
  if (!force && ytDlpVersionCache) return Promise.resolve(ytDlpVersionCache);
  return new Promise((resolve) => {
    const child = spawn(YTDLP_BIN, ['--version'], { windowsHide: true });
    let out = '';
    child.stdout.on('data', (d) => { out += d.toString('utf8'); });
    child.on('error', () => resolve('未找到'));
    child.on('close', () => {
      const ver = out.trim() || '未知';
      ytDlpVersionCache = ver;
      resolve(ver);
    });
  });
}

function buildCommonArgs({ cookieBrowser, proxy }) {
  const args = ['--encoding', 'utf-8'];
  if (cookieBrowser && ['chrome', 'edge', 'firefox', 'brave'].includes(cookieBrowser)) {
    args.push('--cookies-from-browser', cookieBrowser);
  }
  if (proxy && isValidHttpUrl(proxy)) {
    args.push('--proxy', proxy);
  }
  return args;
}

function parseProgressLine(task, line) {
  // 自定义进度模板: PROGRESS|45.2%|12.34MiB/s|00:15|1.20GiB
  if (line.startsWith('PROGRESS|')) {
    const parts = line.split('|');
    const pctStr = (parts[1] || '').replace('%', '').trim();
    const pct = Number.parseFloat(pctStr);
    if (Number.isFinite(pct)) {
      task.progress = Math.max(0, Math.min(100, pct));
    }
    const speed = (parts[2] || '').trim();
    const eta = (parts[3] || '').trim();
    const total = (parts[4] || '').trim();
    task.speed = speed && speed !== 'NA' ? speed : '';
    task.eta = eta && eta !== 'NA' ? eta : '';
    task.totalSize = total && total !== 'NA' ? total : task.totalSize;
    task.status = 'downloading';
    return true;
  }

  // 兜底匹配标准进度行
  const m = line.match(/\[download\]\s+([\d.]+)%(?:\s+of\s+~?([\d.]+\s*\w+))?(?:\s+at\s+([^\s]+))?(?:\s+ETA\s+([^\s]+))?/);
  if (m) {
    task.progress = Math.max(0, Math.min(100, Number.parseFloat(m[1])));
    if (m[2]) task.totalSize = m[2];
    if (m[3]) task.speed = m[3];
    if (m[4]) task.eta = m[4];
    task.status = 'downloading';
    return true;
  }

  if (line.includes('[Merger]') || line.includes('[ExtractAudio]') || line.includes('Merging formats into')) {
    task.status = 'merging';
    task.speed = '';
    task.eta = '';
    const fileMatch = line.match(/Merging formats into "(.+)"/);
    if (fileMatch) task.filename = path.basename(fileMatch[1]);
    return true;
  }

  const destMatch = line.match(/\[download\] Destination:\s+(.+)/);
  if (destMatch) {
    task.filename = path.basename(destMatch[1]);
    return true;
  }

  const alreadyMatch = line.match(/\[download\]\s+(.+)\s+has already been downloaded/);
  if (alreadyMatch) {
    task.filename = path.basename(alreadyMatch[1]);
    task.progress = 100;
    return true;
  }

  if (line.startsWith('[download] 100%')) {
    task.progress = 100;
    return true;
  }

  return false;
}

function runInspect(url, options) {
  return new Promise((resolve, reject) => {
    const args = [
      '--dump-single-json',
      '--no-warnings',
      '--no-playlist',
      ...buildCommonArgs(options),
      url,
    ];
    const child = spawn(YTDLP_BIN, args, { windowsHide: true });
    let stdout = '';
    let stderr = '';
    const timer = setTimeout(() => {
      child.kill();
      reject(new Error('解析超时，请检查网络或代理设置'));
    }, 45000);

    child.stdout.on('data', (d) => { stdout += d.toString('utf8'); });
    child.stderr.on('data', (d) => { stderr += d.toString('utf8'); });
    child.on('error', (err) => {
      clearTimeout(timer);
      reject(new Error(`无法启动 yt-dlp：${err.message}`));
    });
    child.on('close', (code) => {
      clearTimeout(timer);
      if (code !== 0) {
        const msg = stderr.trim().split('\n').slice(-2).join(' ') || '解析失败';
        reject(new Error(msg));
        return;
      }
      try {
        const info = JSON.parse(stdout);
        const rawFormats = Array.isArray(info.formats) ? info.formats : [];
        const formats = rawFormats
          .filter((f) => f && f.format_id && (f.vcodec !== 'none' || f.acodec !== 'none'))
          .map((f) => {
            const hasVideo = f.vcodec && f.vcodec !== 'none';
            const hasAudio = f.acodec && f.acodec !== 'none';
            const size = f.filesize || f.filesize_approx || 0;
            return {
              id: f.format_id,
              ext: f.ext || '',
              resolution: hasVideo
                ? (f.height ? `${f.height}p` : (f.resolution || '视频'))
                : '仅音频',
              height: f.height || 0,
              fps: f.fps || 0,
              vcodec: hasVideo ? String(f.vcodec).split('.')[0] : '',
              acodec: hasAudio ? String(f.acodec).split('.')[0] : '',
              hasVideo,
              hasAudio,
              sizeText: formatBytes(size),
              note: f.format_note || '',
              tbr: f.tbr || 0,
            };
          })
          .sort((a, b) => {
            if (a.hasVideo !== b.hasVideo) return a.hasVideo ? -1 : 1;
            if (b.height !== a.height) return b.height - a.height;
            return (b.tbr || 0) - (a.tbr || 0);
          })
          .slice(0, 40);

        resolve({
          id: info.id || '',
          title: info.title || '未命名视频',
          uploader: info.uploader || info.channel || '',
          duration: formatDuration(info.duration),
          thumbnail: info.thumbnail || '',
          webpageUrl: info.webpage_url || url,
          extractor: info.extractor_key || info.extractor || '',
          isPlaylist: info._type === 'playlist',
          formats,
        });
      } catch {
        reject(new Error('解析返回数据格式异常'));
      }
    });
  });
}

function startDownloadTask(payload) {
  const {
    url,
    title,
    thumbnail,
    mode = 'best',
    formatId = '',
    outputDir,
    subtitles = false,
    playlist = false,
    cookieBrowser = 'none',
    proxy = '',
  } = payload;

  const targetDir = path.resolve(outputDir || loadConfig().outputDir || DEFAULT_OUTPUT_DIR);
  ensureDir(targetDir);
  saveConfig({ outputDir: targetDir, proxy: proxy || '', cookieBrowser: cookieBrowser || 'none' });

  const id = crypto.randomUUID().slice(0, 8);
  const task = {
    id,
    url,
    title: title || url,
    thumbnail: thumbnail || '',
    mode,
    outputDir: targetDir,
    status: 'downloading',
    progress: 0,
    speed: '',
    eta: '',
    totalSize: '',
    filename: '',
    error: '',
    logs: [],
    createdAt: Date.now(),
    updatedAt: Date.now(),
    child: null,
  };

  const args = [
    '--newline',
    '--progress-template',
    'download:PROGRESS|%(progress._percent_str)s|%(progress._speed_str)s|%(progress._eta_str)s|%(progress._total_bytes_str)s',
    '--no-color',
    '-P',
    targetDir,
    '-o',
    '%(title)s [%(id)s].%(ext)s',
    ...buildCommonArgs({ cookieBrowser, proxy }),
  ];

  if (!playlist) args.push('--no-playlist');

  if (mode === 'audio') {
    args.push('-x', '--audio-format', 'mp3', '--audio-quality', '0');
  } else if (mode === '1080p') {
    args.push('-f', 'bv*[height<=1080][ext=mp4]+ba[ext=m4a]/bv*[height<=1080]+ba/b[height<=1080]/b', '--merge-output-format', 'mp4');
  } else if (mode === '720p') {
    args.push('-f', 'bv*[height<=720][ext=mp4]+ba[ext=m4a]/bv*[height<=720]+ba/b[height<=720]/b', '--merge-output-format', 'mp4');
  } else if (mode === 'custom' && formatId) {
    args.push('-f', String(formatId).trim(), '--merge-output-format', 'mp4');
  } else {
    args.push('--merge-output-format', 'mp4');
  }

  if (subtitles) {
    args.push('--write-subs', '--write-auto-subs', '--sub-langs', 'zh.*,ai-zh.*,en.*,ai-en.*', '--convert-subs', 'srt');
  }

  args.push(url);

  tasks.set(id, task);
  appendTaskLog(task, `开始下载 → ${targetDir}`);
  pushTaskUpdate(task);

  const child = spawn(YTDLP_BIN, args, { windowsHide: true });
  task.child = child;

  let stdoutBuf = '';
  let stderrBuf = '';
  let lastEmit = 0;

  const handleLines = (chunk, isErr = false) => {
    const text = chunk.toString('utf8');
    if (isErr) stderrBuf += text;
    else stdoutBuf += text;

    const current = isErr ? stderrBuf : stdoutBuf;
    const parts = current.split(/\r?\n|\r/);
    const rest = parts.pop() || '';
    if (isErr) stderrBuf = rest;
    else stdoutBuf = rest;

    let changed = false;
    for (const line of parts) {
      const trimmed = line.trim();
      if (!trimmed) continue;
      if (parseProgressLine(task, trimmed)) {
        changed = true;
      } else {
        appendTaskLog(task, trimmed);
        changed = true;
      }
    }

    const now = Date.now();
    if (changed && now - lastEmit > 120) {
      lastEmit = now;
      pushTaskUpdate(task);
    }
  };

  child.stdout.on('data', (d) => handleLines(d, false));
  child.stderr.on('data', (d) => handleLines(d, true));

  child.on('error', (err) => {
    task.status = 'error';
    task.error = `启动下载失败：${err.message}`;
    appendTaskLog(task, task.error);
    task.child = null;
    pushTaskUpdate(task);
  });

  child.on('close', (code) => {
    task.child = null;
    if (task.status === 'cancelled') {
      pushTaskUpdate(task);
      return;
    }
    if (code === 0) {
      task.status = 'completed';
      task.progress = 100;
      task.speed = '';
      task.eta = '';
      appendTaskLog(task, '下载并处理完成');
    } else {
      task.status = 'error';
      task.error = task.logs.slice(-2).join(' ') || `进程退出码 ${code}`;
      appendTaskLog(task, `任务失败（退出码 ${code}）`);
    }
    pushTaskUpdate(task);
  });

  return task;
}

function listRecentFiles(dirPath) {
  try {
    if (!fs.existsSync(dirPath)) return [];
    const entries = fs.readdirSync(dirPath, { withFileTypes: true });
    return entries
      .filter((e) => e.isFile() && !e.name.endsWith('.part') && !e.name.endsWith('.ytdl'))
      .map((e) => {
        const full = path.join(dirPath, e.name);
        const stat = fs.statSync(full);
        return {
          name: e.name,
          size: formatBytes(stat.size),
          mtime: stat.mtimeMs,
        };
      })
      .sort((a, b) => b.mtime - a.mtime)
      .slice(0, 20);
  } catch {
    return [];
  }
}

function openFolder(dirPath) {
  ensureDir(dirPath);
  if (process.platform === 'win32') {
    spawn('explorer.exe', [dirPath], { detached: true, stdio: 'ignore' }).unref();
  } else if (process.platform === 'darwin') {
    spawn('open', [dirPath], { detached: true, stdio: 'ignore' }).unref();
  } else {
    spawn('xdg-open', [dirPath], { detached: true, stdio: 'ignore' }).unref();
  }
}

function serveStatic(reqPath, res) {
  const rel = reqPath === '/' ? 'index.html' : reqPath.replace(/^\/+/, '');
  const fullPath = path.resolve(PUBLIC_DIR, rel);
  if (!fullPath.startsWith(PUBLIC_DIR)) {
    sendJson(res, 403, { error: 'Forbidden' });
    return;
  }
  if (!fs.existsSync(fullPath) || fs.statSync(fullPath).isDirectory()) {
    sendJson(res, 404, { error: 'Not Found' });
    return;
  }
  const ext = path.extname(fullPath).toLowerCase();
  res.writeHead(200, {
    'Content-Type': MIME_TYPES[ext] || 'application/octet-stream',
    'Cache-Control': 'no-cache',
  });
  fs.createReadStream(fullPath).pipe(res);
}

const server = http.createServer(async (req, res) => {
  const urlObj = new URL(req.url || '/', `http://${HOST}:${PORT}`);
  const pathname = urlObj.pathname;

  try {
    if (req.method === 'GET' && pathname === '/api/health') {
      const cfg = loadConfig();
      const version = await getYtDlpVersion();
      sendJson(res, 200, {
        ok: true,
        ytDlpBin: YTDLP_BIN,
        ytDlpVersion: version,
        outputDir: cfg.outputDir,
        proxy: cfg.proxy,
        cookieBrowser: cfg.cookieBrowser,
      });
      return;
    }

    if (req.method === 'GET' && pathname === '/api/events') {
      res.writeHead(200, {
        'Content-Type': 'text/event-stream; charset=utf-8',
        'Cache-Control': 'no-cache',
        Connection: 'keep-alive',
      });
      res.write(': connected\n\n');
      sseClients.add(res);
      const snapshot = Array.from(tasks.values())
        .sort((a, b) => b.createdAt - a.createdAt)
        .map(serializeTask);
      res.write(`event: snapshot\ndata: ${JSON.stringify(snapshot)}\n\n`);
      req.on('close', () => sseClients.delete(res));
      return;
    }

    if (req.method === 'GET' && pathname === '/api/files') {
      const cfg = loadConfig();
      sendJson(res, 200, { outputDir: cfg.outputDir, files: listRecentFiles(cfg.outputDir) });
      return;
    }

    if (req.method === 'POST' && pathname === '/api/inspect') {
      const body = await readJsonBody(req);
      const videoUrl = String(body.url || '').trim();
      if (!isValidHttpUrl(videoUrl)) {
        sendJson(res, 400, { error: '请输入有效的 http/https 视频链接' });
        return;
      }
      const info = await runInspect(videoUrl, {
        cookieBrowser: body.cookieBrowser || 'none',
        proxy: body.proxy || '',
      });
      sendJson(res, 200, info);
      return;
    }

    if (req.method === 'POST' && pathname === '/api/download') {
      const body = await readJsonBody(req);
      const videoUrl = String(body.url || '').trim();
      if (!isValidHttpUrl(videoUrl)) {
        sendJson(res, 400, { error: '请输入有效的 http/https 视频链接' });
        return;
      }
      const task = startDownloadTask({ ...body, url: videoUrl });
      sendJson(res, 200, serializeTask(task));
      return;
    }

    if (req.method === 'POST' && pathname.startsWith('/api/tasks/') && pathname.endsWith('/cancel')) {
      const id = pathname.split('/')[3];
      const task = tasks.get(id);
      if (!task) {
        sendJson(res, 404, { error: '任务不存在' });
        return;
      }
      if (task.child) {
        task.status = 'cancelled';
        task.speed = '';
        task.eta = '';
        appendTaskLog(task, '已手动取消任务');
        task.child.kill();
        pushTaskUpdate(task);
      }
      sendJson(res, 200, { ok: true });
      return;
    }

    if (req.method === 'POST' && pathname === '/api/tasks/clear') {
      for (const [id, task] of tasks.entries()) {
        if (task.status !== 'downloading' && task.status !== 'merging') {
          tasks.delete(id);
        }
      }
      broadcast('snapshot', Array.from(tasks.values()).sort((a, b) => b.createdAt - a.createdAt).map(serializeTask));
      sendJson(res, 200, { ok: true });
      return;
    }

    if (req.method === 'POST' && pathname === '/api/open-dir') {
      const body = await readJsonBody(req);
      const dir = path.resolve(String(body.outputDir || loadConfig().outputDir || DEFAULT_OUTPUT_DIR));
      openFolder(dir);
      sendJson(res, 200, { ok: true, outputDir: dir });
      return;
    }

    if (req.method === 'POST' && pathname === '/api/update') {
      const result = await new Promise((resolve) => {
        const child = spawn(YTDLP_BIN, ['-U'], { windowsHide: true });
        let output = '';
        child.stdout.on('data', (d) => { output += d.toString('utf8'); });
        child.stderr.on('data', (d) => { output += d.toString('utf8'); });
        child.on('error', (err) => resolve({ ok: false, message: err.message }));
        child.on('close', async (code) => {
          const ver = await getYtDlpVersion(true);
          resolve({ ok: code === 0, version: ver, message: output.trim() });
        });
      });
      sendJson(res, 200, result);
      return;
    }

    if (req.method === 'GET') {
      serveStatic(pathname, res);
      return;
    }

    sendJson(res, 404, { error: 'Not Found' });
  } catch (err) {
    sendJson(res, 500, { error: err instanceof Error ? err.message : '服务内部错误' });
  }
});

server.listen(PORT, HOST, () => {
  console.log(`yt-dlp Studio 已启动：http://${HOST}:${PORT}`);
  console.log(`使用内核：${YTDLP_BIN}`);
});
