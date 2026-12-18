const { app, BrowserWindow, dialog, ipcMain, shell, nativeTheme } = require('electron');
const path = require('path');
const fs = require('fs');
const { spawn } = require('child_process');
const net = require('net');
const http = require('http');
const https = require('https');
const { TextDecoder } = require('util');

let mainWindow = null;
let backendProcess = null;
let logFilePath = null;
let backendStartError = null;
let desktopUpdateState = null;
let lastNotifiedUpdateVersion = '';
let lastPromptedInstallVersion = '';
let electronAutoUpdater = undefined;
let electronAutoUpdaterConfigured = false;
let electronUpdateCheckInFlight = false;

function resolveWindowBackgroundColor() {
  return nativeTheme.shouldUseDarkColors ? '#08080c' : '#f4f7fb';
}

const isWindows = process.platform === 'win32';
const isMac = process.platform === 'darwin';
const appRootDev = path.resolve(__dirname, '..', '..');
const GITHUB_OWNER = 'ZhuLinsen';
const GITHUB_REPO = 'daily_stock_analysis';
const RELEASES_PAGE_URL = `https://github.com/${GITHUB_OWNER}/${GITHUB_REPO}/releases`;
const LATEST_RELEASE_API_URL = `https://api.github.com/repos/${GITHUB_OWNER}/${GITHUB_REPO}/releases/latest`;
const DEFAULT_REQUEST_TIMEOUT_MS = 5000;
const DESKTOP_UPDATE_BACKUP_DIR = '.dsa-desktop-update-backup';
const DESKTOP_UPDATE_BACKUP_MANIFEST_FILE = 'runtime-state.json';
const DESKTOP_UPDATE_RUNTIME_RELATIVE_FILES = Object.freeze([
  '.env',
  path.join('data', 'stock_analysis.db'),
  path.join('data', 'stock_analysis.db-wal'),
  path.join('data', 'stock_analysis.db-shm'),
  path.join('data', 'alphasift', 'hotspots.json'),
  path.join('data', 'alphasift', 'hotspot.history.jsonl'),
  path.join('data', 'alphasift', 'hotspot_details'),
  path.join('data', 'alphasift', 'snapshot.last_good.json'),
  path.join('logs', 'desktop.log'),
]);

const UPDATE_STATUS = Object.freeze({
  IDLE: 'idle',
  CHECKING: 'checking',
  UP_TO_DATE: 'up-to-date',
  UPDATE_AVAILABLE: 'update-available',
  DOWNLOADING: 'downloading',
  UPDATE_DOWNLOADED: 'update-downloaded',
  INSTALLING: 'installing',
  ERROR: 'error',
});

const UPDATE_MODE = Object.freeze({
  AUTO: 'auto',
  MANUAL: 'manual',
});

function normalizeVersionString(version) {
  return String(version || '')
    .trim()
    .replace(/^v/i, '')
    .replace(/\+.*$/, '');
}

function parseSemver(version) {
  const normalized = normalizeVersionString(version);
  const match = normalized.match(/^(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?$/);
  if (!match) {
    return null;
  }

  return {
    major: Number.parseInt(match[1], 10),
    minor: Number.parseInt(match[2], 10),
    patch: Number.parseInt(match[3], 10),
    prerelease: match[4] ? match[4].split('.') : [],
  };
}

function comparePrereleaseIdentifiers(left, right) {
  const leftIsNumeric = /^\d+$/.test(left);
  const rightIsNumeric = /^\d+$/.test(right);

  if (leftIsNumeric && rightIsNumeric) {
    const leftNumber = Number.parseInt(left, 10);
    const rightNumber = Number.parseInt(right, 10);
    if (leftNumber === rightNumber) {
      return 0;
    }
    return leftNumber > rightNumber ? 1 : -1;
  }

  if (leftIsNumeric !== rightIsNumeric) {
    return leftIsNumeric ? -1 : 1;
  }

  if (left === right) {
    return 0;
  }
  return left > right ? 1 : -1;
}

function compareVersions(leftVersion, rightVersion) {
  const left = parseSemver(leftVersion);
  const right = parseSemver(rightVersion);
  if (!left || !right) {
    return null;
  }

  for (const key of ['major', 'minor', 'patch']) {
    if (left[key] !== right[key]) {
      return left[key] > right[key] ? 1 : -1;
    }
  }

  if (!left.prerelease.length && !right.prerelease.length) {
    return 0;
  }
  if (!left.prerelease.length) {
    return 1;
  }
  if (!right.prerelease.length) {
    return -1;
  }

  const length = Math.max(left.prerelease.length, right.prerelease.length);
  for (let index = 0; index < length; index += 1) {
    const leftPart = left.prerelease[index];
    const rightPart = right.prerelease[index];
    if (leftPart === undefined) {
      return -1;
    }
    if (rightPart === undefined) {
      return 1;
    }

    const compared = comparePrereleaseIdentifiers(leftPart, rightPart);
    if (compared !== 0) {
      return compared;
    }
  }

  return 0;
}

function normalizeFiniteNumber(value, fallback = null) {
  if (value === null || value === undefined || value === '') {
    return fallback;
  }
  const numberValue = typeof value === 'number' ? value : Number(value);
  return Number.isFinite(numberValue) ? numberValue : fallback;
}

function normalizeDownloadPercent(value) {
  const percent = normalizeFiniteNumber(value);
  if (percent === null) {
    return null;
  }
  return Math.min(100, Math.max(0, Math.round(percent * 10) / 10));
}

function buildUpdateState(state = {}) {
  return {
    status: state.status || UPDATE_STATUS.IDLE,
    updateMode: state.updateMode === UPDATE_MODE.AUTO ? UPDATE_MODE.AUTO : UPDATE_MODE.MANUAL,
    currentVersion: normalizeVersionString(state.currentVersion),
    latestVersion: normalizeVersionString(state.latestVersion),
    releaseUrl:
      typeof state.releaseUrl === 'string' && state.releaseUrl.trim()
        ? state.releaseUrl.trim()
        : RELEASES_PAGE_URL,
    checkedAt: typeof state.checkedAt === 'string' ? state.checkedAt : '',
    publishedAt: typeof state.publishedAt === 'string' ? state.publishedAt : '',
    message: typeof state.message === 'string' ? state.message : '',
    releaseName: typeof state.releaseName === 'string' ? state.releaseName : '',
    tagName: typeof state.tagName === 'string' ? state.tagName : '',
    downloadPercent: normalizeDownloadPercent(state.downloadPercent),
    downloadedBytes: normalizeFiniteNumber(state.downloadedBytes),
    totalBytes: normalizeFiniteNumber(state.totalBytes),
  };
}

function extractReleaseMetadata(release) {
  if (!release || typeof release !== 'object') {
    return null;
  }

  const tagName = typeof release.tag_name === 'string' ? release.tag_name.trim() : '';
  const version = normalizeVersionString(tagName);
  if (!parseSemver(version)) {
    return null;
  }

  return {
    tagName,
    version,
    releaseName: typeof release.name === 'string' ? release.name.trim() : '',
    releaseUrl:
      typeof release.html_url === 'string' && release.html_url.trim()
        ? release.html_url.trim()
        : RELEASES_PAGE_URL,
    publishedAt: typeof release.published_at === 'string' ? release.published_at : '',
  };
}

function evaluateReleaseUpdate({ currentVersion, release, checkedAt = new Date().toISOString() }) {
  const normalizedCurrentVersion = normalizeVersionString(currentVersion);
  if (!parseSemver(normalizedCurrentVersion)) {
    return buildUpdateState({
      status: UPDATE_STATUS.ERROR,
      currentVersion: normalizedCurrentVersion,
      checkedAt,
      message: '当前桌面端版本不是有效的语义化版本，无法检查更新。',
    });
  }

  const releaseMetadata = extractReleaseMetadata(release);
  if (!releaseMetadata) {
    return buildUpdateState({
      status: UPDATE_STATUS.ERROR,
      currentVersion: normalizedCurrentVersion,
      checkedAt,
      message: 'GitHub Release 未返回可识别的语义化版本标签。',
    });
  }

  const compared = compareVersions(normalizedCurrentVersion, releaseMetadata.version);
  if (compared === null) {
    return buildUpdateState({
      status: UPDATE_STATUS.ERROR,
      currentVersion: normalizedCurrentVersion,
      latestVersion: releaseMetadata.version,
      releaseUrl: releaseMetadata.releaseUrl,
      checkedAt,
      releaseName: releaseMetadata.releaseName,
      tagName: releaseMetadata.tagName,
      message: '版本比较失败，无法判断是否存在可用更新。',
    });
  }

  if (compared < 0) {
    return buildUpdateState({
      status: UPDATE_STATUS.UPDATE_AVAILABLE,
      currentVersion: normalizedCurrentVersion,
      latestVersion: releaseMetadata.version,
      releaseUrl: releaseMetadata.releaseUrl,
      checkedAt,
      publishedAt: releaseMetadata.publishedAt,
      releaseName: releaseMetadata.releaseName,
      tagName: releaseMetadata.tagName,
      message: `发现新版本 ${releaseMetadata.version}，可前往 GitHub Releases 下载更新。`,
    });
  }

  return buildUpdateState({
    status: UPDATE_STATUS.UP_TO_DATE,
    currentVersion: normalizedCurrentVersion,
    latestVersion: releaseMetadata.version,
    releaseUrl: releaseMetadata.releaseUrl,
    checkedAt,
    publishedAt: releaseMetadata.publishedAt,
    releaseName: releaseMetadata.releaseName,
    tagName: releaseMetadata.tagName,
    message: '当前桌面端已是最新版本。',
  });
}

function fetchLatestReleaseJson({
  requestUrl = LATEST_RELEASE_API_URL,
  timeoutMs = DEFAULT_REQUEST_TIMEOUT_MS,
  request = https.request,
} = {}) {
  return new Promise((resolve, reject) => {
    let settled = false;
    let response = null;

    const cleanupResponseListeners = () => {
      if (!response) {
        return;
      }
      response.removeAllListeners('data');
      response.removeAllListeners('end');
      response.removeAllListeners('error');
      response.removeAllListeners('aborted');
      response.removeAllListeners('close');
    };

    const finishWithError = (error) => {
      if (settled) {
        return;
      }
      settled = true;
      cleanupResponseListeners();
      if (!req.destroyed) {
        req.destroy();
      }
      reject(error instanceof Error ? error : new Error(String(error)));
    };

    const finishWithResult = (value) => {
      if (settled) {
        return;
      }
      settled = true;
      cleanupResponseListeners();
      resolve(value);
    };

    const req = request(
      requestUrl,
      {
        method: 'GET',
        headers: {
          Accept: 'application/vnd.github+json',
          'User-Agent': 'daily-stock-analysis-desktop',
        },
      },
      (incomingResponse) => {
        response = incomingResponse;
        const chunks = [];

        response.on('data', (chunk) => {
          chunks.push(Buffer.isBuffer(chunk) ? chunk : Buffer.from(String(chunk)));
        });

        response.on('end', () => {
          if (settled) {
            return;
          }
          const body = Buffer.concat(chunks).toString('utf-8');
          if (response.statusCode !== 200) {
            finishWithError(new Error(`GitHub API responded with status ${response.statusCode || 'unknown'}`));
            return;
          }

          try {
            finishWithResult(JSON.parse(body));
          } catch (_error) {
            finishWithError(new Error('Failed to parse GitHub release response.'));
          }
        });

        response.on('error', (error) => {
          finishWithError(error);
        });
        response.on('aborted', () => {
          finishWithError(new Error('GitHub API response was aborted.'));
        });
        response.on('close', () => {
          if (!response.complete) {
            finishWithError(new Error('GitHub API response closed before completion.'));
          }
        });
      }
    );

    req.setTimeout(timeoutMs, () => {
      req.destroy(new Error(`GitHub API timeout after ${timeoutMs}ms`));
    });
    req.on('error', finishWithError);
    req.end();
  });
}

async function checkForDesktopUpdates({
  currentVersion,
  timeoutMs = DEFAULT_REQUEST_TIMEOUT_MS,
  fetchLatestRelease = fetchLatestReleaseJson,
} = {}) {
  const release = await fetchLatestRelease({ timeoutMs });
  return evaluateReleaseUpdate({ currentVersion, release });
}

desktopUpdateState = buildUpdateState();

function resolveEnvExamplePath() {
  if (app.isPackaged) {
    return path.join(process.resourcesPath, '.env.example');
  }
  return path.join(appRootDev, '.env.example');
}

function resolvePackagedExeDir() {
  return path.dirname(app.getPath('exe'));
}

function resolveAppDir() {
  if (app.isPackaged && !isMac) {
    return resolvePackagedExeDir();
  }
  return app.getPath('userData');
}

function resolveUpdateBackupRoot() {
  return path.join(app.getPath('userData'), DESKTOP_UPDATE_BACKUP_DIR);
}

function resolveUpdateBackupManifestPath() {
  return path.join(resolveUpdateBackupRoot(), DESKTOP_UPDATE_BACKUP_MANIFEST_FILE);
}

function resolveRuntimeFileEntries(baseDir = resolveAppDir()) {
  return DESKTOP_UPDATE_RUNTIME_RELATIVE_FILES.map((relativePath) => ({
    relativePath,
    absolutePath: path.join(baseDir, relativePath),
    backupPath: path.join(resolveUpdateBackupRoot(), relativePath),
  }));
}

function readUpdateBackupManifest() {
  const manifestPath = resolveUpdateBackupManifestPath();
  if (!fs.existsSync(manifestPath)) {
    return null;
  }

  try {
    const manifestText = fs.readFileSync(manifestPath, 'utf-8');
    const manifest = JSON.parse(manifestText);
    if (!manifest || typeof manifest !== 'object') {
      return null;
    }
    return manifest;
  } catch (_error) {
    return null;
  }
}

function writeUpdateBackupManifest(manifest, directory = resolveUpdateBackupRoot()) {
  ensureDirectory(directory);
  fs.writeFileSync(path.join(directory, DESKTOP_UPDATE_BACKUP_MANIFEST_FILE), JSON.stringify(manifest, null, 2), 'utf-8');
}

const NSIS_PREINSTALL_BACKUP_DIR = 'nsis-preinstall';
const NSIS_PREINSTALL_BACKUP_SOURCE = 'nsis-preinstall';

// Issue #179：Windows 打包（NSIS 与便携）启动前的目标库校验：
// 目标存在时用与恢复流程相同的只读身份校验（header 检查会放过
// header-only 损坏库）；无主库的孤立 sidecar 同样阻断可写启动。
async function verifyTargetDatabaseBeforeStartup(appDir) {
  const result = { blocked: false, blockedReason: '' };
  const targetDatabasePath = path.join(appDir, DESKTOP_DATABASE_RELATIVE);
  const targetDatabaseExists = fs.existsSync(targetDatabasePath);
  if (targetDatabaseExists) {
    const check = await runBackendDbIdentityCheck(targetDatabasePath);
    if (!check.ok) {
      result.blocked = true;
      result.blockedReason = `existing target database failed identity check (${check.reason}); backend will not start on it`;
    }
    return result;
  }
  const orphanSidecar = DATABASE_GROUP_SUFFIXES.slice(1).some(
    (suffix) => fs.existsSync(`${targetDatabasePath}${suffix}`)
  );
  if (orphanSidecar) {
    result.blocked = true;
    result.blockedReason = `target data has orphan SQLite sidecar(s) without a main database; backend will not start on it`;
  }
  return result;
}

function resolveBackendPath() {
  if (process.env.DSA_BACKEND_PATH) {
    return process.env.DSA_BACKEND_PATH;
  }

  if (app.isPackaged) {
    const backendDir = path.join(process.resourcesPath, 'backend');
    const exeName = isWindows ? 'stock_analysis.exe' : 'stock_analysis';
    const oneDirPath = path.join(backendDir, 'stock_analysis', exeName);
    if (fs.existsSync(oneDirPath)) {
      return oneDirPath;
    }
    return path.join(backendDir, exeName);
  }

  return null;
}

function sleep(ms) {
  return new Promise((resolve) => {
    setTimeout(resolve, ms);
  });
}

function ensureDirectory(dirPath) {
  if (!fs.existsSync(dirPath)) {
    fs.mkdirSync(dirPath, { recursive: true });
  }
}

function initLogging() {
  const appDir = resolveAppDir();
  logFilePath = path.join(appDir, 'logs', 'desktop.log');
  
  // 确保日志目录存在
  const logDir = path.dirname(logFilePath);
  ensureDirectory(logDir);
  
  logLine('Desktop app starting');
}

function logLine(message) {
  const timestamp = new Date().toISOString();
  const line = `[${timestamp}] ${message}\n`;
  try {
    if (logFilePath) {
      fs.appendFileSync(logFilePath, line, 'utf-8');
    }
  } catch (error) {
    console.error(error);
  }
  console.log(line.trim());
}

function decodeBackendOutput(data, decoder) {
  if (typeof data === 'string') {
    return data.trim();
  }
  if (!Buffer.isBuffer(data)) {
    return String(data).trim();
  }

  let decoded = decoder.decode(data, { stream: true });

  // Windows 控制台 / 子进程有时仍会吐出本地代码页字节，优先在明显乱码时回退到 GBK。
  if (isWindows && decoded.includes('\uFFFD')) {
    try {
      decoded = new TextDecoder('gbk', { fatal: false }).decode(data, { stream: true });
    } catch (_error) {
    }
  }

  return decoded.trim();
}

function formatCommand(command, args = []) {
  return [command, ...args]
    .map((part) => {
      const value = String(part);
      return value.includes(' ') ? `"${value}"` : value;
    })
    .join(' ');
}

function resolvePythonPath() {
  return process.env.DSA_PYTHON || 'python';
}

function ensureEnvFile(envPath) {
  if (fs.existsSync(envPath)) {
    return;
  }

  const envExample = resolveEnvExamplePath();
  if (fs.existsSync(envExample)) {
    fs.copyFileSync(envExample, envPath);
    return;
  }

  fs.writeFileSync(envPath, '# Configure your API keys and stock list here.\n', 'utf-8');
}

function findAvailablePort(startPort = 8000, endPort = 8100) {
  return new Promise((resolve, reject) => {
    const tryPort = (port) => {
      if (port > endPort) {
        reject(new Error('No available port'));
        return;
      }

      const server = net.createServer();
      server.once('error', () => {
        tryPort(port + 1);
      });
      server.once('listening', () => {
        server.close(() => resolve(port));
      });
      server.listen(port, '127.0.0.1');
    };

    tryPort(startPort);
  });
}

function waitForHealth(
  url,
  timeoutMs = 60000,
  intervalMs = 250,
  requestTimeoutMs = 1500,
  shouldAbort = null,
  onProgress = null
) {
  const start = Date.now();
  let attempts = 0;

  return new Promise((resolve, reject) => {
    let settled = false;
    let retryTimer = null;
    let activeRequest = null;

    const emitProgress = (payload) => {
      if (typeof onProgress !== 'function') {
        return;
      }
      try {
        onProgress(payload);
      } catch (_error) {
      }
    };

    const finish = (error, result) => {
      if (settled) {
        return;
      }
      settled = true;

      if (retryTimer) {
        clearTimeout(retryTimer);
        retryTimer = null;
      }

      if (activeRequest && !activeRequest.destroyed) {
        activeRequest.destroy();
      }

      if (error) {
        emitProgress({
          type: 'final_error',
          elapsedMs: Date.now() - start,
          attempts,
          message: error.message,
        });
      }

      if (error) {
        reject(error);
      } else {
        resolve(result);
      }
    };

    const scheduleNext = () => {
      if (settled) {
        return;
      }
      retryTimer = setTimeout(attempt, intervalMs);
    };

    const attempt = () => {
      if (settled) {
        return;
      }

      if (typeof shouldAbort === 'function') {
        const abortReason = shouldAbort();
        if (abortReason) {
          emitProgress({
            type: 'aborted',
            elapsedMs: Date.now() - start,
            attempts,
            reason: abortReason,
          });
          finish(new Error(`Health check aborted: ${abortReason}`));
          return;
        }
      }

      const elapsedMs = Date.now() - start;
      if (elapsedMs > timeoutMs) {
        emitProgress({
          type: 'total_timeout',
          elapsedMs,
          attempts,
          timeoutMs,
        });
        finish(new Error(`Health check timeout after ${elapsedMs}ms`));
        return;
      }

      attempts += 1;
      emitProgress({
        type: 'probe_start',
        elapsedMs,
        attempts,
      });

      activeRequest = http.get(url, (res) => {
        if (settled) {
          return;
        }

        res.resume();
        if (res.statusCode === 200) {
          const readyElapsedMs = Date.now() - start;
          emitProgress({
            type: 'ready',
            elapsedMs: readyElapsedMs,
            attempts,
          });
          finish(null, { elapsedMs: readyElapsedMs, attempts });
          return;
        }

        emitProgress({
          type: 'probe_status',
          elapsedMs: Date.now() - start,
          attempts,
          statusCode: res.statusCode,
        });
        scheduleNext();
      });

      activeRequest.setTimeout(requestTimeoutMs, () => {
        emitProgress({
          type: 'probe_timeout',
          elapsedMs: Date.now() - start,
          attempts,
          requestTimeoutMs,
        });
        activeRequest.destroy(new Error(`Health probe request timeout after ${requestTimeoutMs}ms`));
      });

      activeRequest.on('error', (error) => {
        if (settled) {
          return;
        }

        emitProgress({
          type: 'probe_error',
          elapsedMs: Date.now() - start,
          attempts,
          errorCode: error.code || 'unknown',
          errorMessage: error.message,
        });
        scheduleNext();
      });
    };

    attempt();
  });
}

function startBackend({ port, envFile, dbPath, logDir }) {
  const backendPath = resolveBackendPath();
  backendStartError = null;
  const launchStartedAt = Date.now();

  const env = {
    ...process.env,
    DSA_DESKTOP_MODE: 'true',
    ENV_FILE: envFile,
    DATABASE_PATH: dbPath,
    LOG_DIR: logDir,
    PYTHONUTF8: '1',
    PYTHONIOENCODING: 'utf-8',
    SCHEDULE_ENABLED: 'false',
    WEBUI_ENABLED: 'false',
    BOT_ENABLED: 'false',
    DINGTALK_STREAM_ENABLED: 'false',
    FEISHU_STREAM_ENABLED: 'false',
  };

  const args = ['--serve-only', '--host', '127.0.0.1', '--port', String(port)];
  let launchMode = '';
  let launchCommand = '';
  let launchCwd = '';

  if (backendPath) {
    if (!fs.existsSync(backendPath)) {
      throw new Error(`Backend executable not found: ${backendPath}`);
    }
    launchMode = 'packaged';
    launchCommand = formatCommand(backendPath, args);
    launchCwd = path.dirname(backendPath);
    backendProcess = spawn(backendPath, args, {
      env,
      cwd: launchCwd,
      stdio: 'pipe',
      windowsHide: true,
    });
  } else {
    const pythonPath = resolvePythonPath();
    const scriptPath = path.join(appRootDev, 'main.py');
    const pythonArgs = ['-X', 'utf8', scriptPath, ...args];
    launchMode = 'development';
    launchCommand = formatCommand(pythonPath, pythonArgs);
    launchCwd = appRootDev;
    backendProcess = spawn(pythonPath, pythonArgs, {
      env,
      cwd: launchCwd,
      stdio: 'pipe',
      windowsHide: true,
    });
  }

  if (backendProcess) {
    let firstStdoutLogged = false;
    let firstStderrLogged = false;
    const stdoutDecoder = new TextDecoder('utf-8', { fatal: false });
    const stderrDecoder = new TextDecoder('utf-8', { fatal: false });

    backendProcess.once('spawn', () => {
      logLine(`[backend] spawned pid=${backendProcess.pid} in ${Date.now() - launchStartedAt}ms`);
    });
    backendProcess.on('error', (error) => {
      backendStartError = error;
      logLine(`[backend] failed to start: ${error.message}`);
    });
    backendProcess.stdout.on('data', (data) => {
      if (!firstStdoutLogged) {
        firstStdoutLogged = true;
        logLine(`[backend] first stdout after ${Date.now() - launchStartedAt}ms`);
      }
      logLine(`[backend] ${decodeBackendOutput(data, stdoutDecoder)}`);
    });
    backendProcess.stderr.on('data', (data) => {
      if (!firstStderrLogged) {
        firstStderrLogged = true;
        logLine(`[backend] first stderr after ${Date.now() - launchStartedAt}ms`);
      }
      logLine(`[backend] ${decodeBackendOutput(data, stderrDecoder)}`);
    });
    backendProcess.on('exit', (code, signal) => {
      logLine(`[backend] exited with code ${code}, signal ${signal || 'none'}`);
    });
  }

  return {
    mode: launchMode,
    command: launchCommand,
    cwd: launchCwd,
  };
}

function waitForBackendExit(processRef, timeoutMs = 5000) {
  if (!processRef || processRef.exitCode !== null || processRef.signalCode) {
    return Promise.resolve(true);
  }

  return new Promise((resolve) => {
    let settled = false;
    let timer = null;
    let onExit = null;

    const done = (exited) => {
      if (settled) {
        return;
      }
      settled = true;
      clearTimeout(timer);
      if (onExit) {
        processRef.removeListener('exit', onExit);
      }
      resolve(exited || processRef.exitCode !== null || Boolean(processRef.signalCode));
    };

    onExit = () => done(true);

    timer = setTimeout(() => {
      done(false);
    }, timeoutMs);

    processRef.once('exit', onExit);
  });
}

function __setBackendProcessForTest(processRef = null) {
  backendProcess = processRef;
}

function clearBackendProcessIfCurrent(processRef) {
  if (backendProcess === processRef) {
    backendProcess = null;
  }
}

function stopBackend() {
  if (!backendProcess) {
    return Promise.resolve();
  }
  const processToStop = backendProcess;
  if (processToStop.exitCode !== null || processToStop.signalCode) {
    clearBackendProcessIfCurrent(processToStop);
    return Promise.resolve();
  }

  const waitAndClear = () => waitForBackendExit(processToStop, 10000)
    .then((exited) => {
      if (!exited) {
        return;
      }
      clearBackendProcessIfCurrent(processToStop);
    });

  if (isWindows) {
    spawn('taskkill', ['/PID', String(processToStop.pid), '/T', '/F'], { windowsHide: true }).on('error', () => {
    });
    return waitAndClear();
  }

  if (!processToStop.killed) {
    processToStop.kill('SIGTERM');
  }
  setTimeout(() => {
    if (processToStop.killed || processToStop.exitCode !== null || processToStop.signalCode) {
      return;
    }
    try {
      processToStop.kill('SIGKILL');
    } catch (_error) {
    }
  }, 3000);

  return waitAndClear();
}

function resolveDesktopVersion() {
  return String(app.getVersion() || '').trim();
}

function buildMainPageUrl(port, timestamp = Date.now()) {
  const url = new URL(`http://127.0.0.1:${port}/`);
  url.searchParams.set('desktop_version', resolveDesktopVersion() || 'unknown');
  url.searchParams.set('cache_bust', String(timestamp));
  return url.toString();
}

const MAC_LEGACY_SNAPSHOT_ROOT_NAME = '.dsa-legacy-bundle-snapshots';
const DESKTOP_DATABASE_RELATIVE = path.join('data', 'stock_analysis.db');
const DATABASE_GROUP_SUFFIXES = Object.freeze(['', '-wal', '-shm']);
const MAC_LEGACY_DATA_DIR_RENAMED_PREFIX = 'data.pre-migration-';
const DESKTOP_DB_ARCHIVE_ROOT_NAME = '.dsa-desktop-db-archive';
const DESKTOP_DB_ARCHIVE_IN_APP_DIR = 'in-app-update';
const DESKTOP_DB_ARCHIVE_PREINSTALL_DIR = 'nsis-preinstall';
const DB_IDENTITY_REPORT_FILE = '.dsa-db-identity-report.json';
const DB_IDENTITY_CHECK_TIMEOUT_MS = 30000;

// NSIS manifest 以正斜杠声明路径，Windows 侧 path.join 产生反斜杠：
// 比较前统一规范化为正斜杠，避免声明绕过库组判定。
function isDatabaseGroupRelative(relativePath) {
  const normalized = String(relativePath).replace(/\\/g, '/');
  const databaseRelative = `${DESKTOP_DATABASE_RELATIVE.replace(/\\/g, '/')}`;
  return normalized === databaseRelative || normalized.startsWith(`${databaseRelative}-`);
}

// 桌面端启动可写后端前的 SQLite 守护命令 runner（Issue #179）。
// 通过 bundled backend 只读确认库中存在实际业务记录，或把源库
// 合并为单文件逻辑快照；不以文件完整性检查通过作为业务身份证据。
async function runBackendDbGuardCommand(guardArgs, { timeoutMs = DB_IDENTITY_CHECK_TIMEOUT_MS } = {}) {
  const reject = (reason) => ({ ok: false, reason });
  const reportPath = path.join(app.getPath('userData'), DB_IDENTITY_REPORT_FILE);
  try {
    fs.rmSync(reportPath, { force: true });
  } catch (_error) {
  }

  const backendPath = resolveBackendPath();
  let command;
  let args;
  if (backendPath === null) {
    // 开发模式：真实 python 守护 CLI。
    command = resolvePythonPath();
    args = ['-X', 'utf8', path.join(appRootDev, 'main.py'), ...guardArgs, '--desktop-db-identity-report', reportPath];
  } else if (fs.existsSync(backendPath)) {
    command = backendPath;
    args = [...guardArgs, '--desktop-db-identity-report', reportPath];
  } else {
    // 打包应用缺少 backend 可执行文件是安装损坏：保持 fail closed，
    // 不回落到开发模式 python（生产机器没有 python，静默回落会掩盖
    // 安装残缺）。
    return reject(`backend executable not found: ${backendPath}`);
  }

  return await new Promise((resolve) => {
    let settled = false;
    let timer = null;
    const finish = (result) => {
      if (settled) {
        return;
      }
      settled = true;
      if (timer) {
        clearTimeout(timer);
      }
      resolve(result);
    };

    let child;
    try {
      child = spawn(command, args, { stdio: 'ignore', windowsHide: true });
    } catch (error) {
      finish(reject(`database guard spawn failed (${command}): ${error.message}`));
      return;
    }

    timer = setTimeout(() => {
      try {
        child.kill();
      } catch (_error) {
      }
      finish(reject(`database guard command timed out after ${timeoutMs}ms`));
    }, timeoutMs);

    child.on('error', (error) => {
      finish(reject(`database guard spawn failed (${command}): ${error.message}`));
    });

    child.on('exit', (code) => {
      let payload = null;
      let reportReadError = null;
      try {
        payload = JSON.parse(fs.readFileSync(reportPath, 'utf-8'));
      } catch (error) {
        payload = null;
        reportReadError = error;
      }
      if (code !== 0) {
        finish(
          reject(
            `backend database guard exited with code ${code === null ? 'unknown' : code}${
              payload && typeof payload.reason === 'string' ? `: ${payload.reason}` : ''
            }`
          )
        );
        return;
      }
      if (!payload) {
        finish(
          reject(
            `failed to read identity report: ${
              reportReadError ? reportReadError.message : 'empty report'
            }`
          )
        );
        return;
      }
      if (payload.valid !== true) {
        const reason = typeof payload.reason === 'string' ? payload.reason : 'invalid report';
        finish(reject(`database identity invalid: ${reason}`));
        return;
      }
      finish({ ok: true, report: payload });
    });
  });
}

async function runBackendDbIdentityCheck(dbPath, options = {}) {
  return runBackendDbGuardCommand(['--desktop-db-identity-check', String(dbPath)], options);
}

// 逻辑快照：backend 把源库（含已提交 WAL）合并为单文件输出到
// outputDbPath；调用方确认输出文件确实存在后才算成功。
async function runBackendDbSnapshot(sourceDbPath, outputDbPath, options = {}) {
  const result = await runBackendDbGuardCommand(
    ['--desktop-db-snapshot', String(sourceDbPath), '--desktop-db-snapshot-output', String(outputDbPath)],
    options
  );
  if (result.ok && !fs.existsSync(outputDbPath)) {
    return { ok: false, reason: 'snapshot command succeeded but produced no snapshot file' };
  }
  return result;
}

function copyFileSyncSafe(source, target) {
  ensureDirectory(path.dirname(target));
  fs.copyFileSync(source, target);
}

// Issue #179：macOS 包内旧库迁移以「已验证的逻辑快照」为单位。
// 目标身份校验总是先行（与是否存在旧包文件无关）：已有且可读的
// 目标库优先保留；目标只有孤立 sidecar 且无可用源时阻断可写启动。
// 源库经 bundled backend 逻辑快照（Connection.backup 单文件产物，
// 只读不改源字节）落位目标；损坏旧源或缺失主库时阻断并保留证据。
async function migrateMacPackagedRuntimeState() {
  const result = {
    sourceDir: null,
    targetDir: null,
    migrated: [],
    skipped: [],
    failed: [],
    blocked: false,
    blockedReason: '',
    snapshotDir: null,
    isolatedSidecars: [],
    renamedSourcePath: null,
  };

  if (!app.isPackaged || !isMac) {
    return result;
  }

  const sourceDir = resolvePackagedExeDir();
  const targetDir = resolveAppDir();
  result.sourceDir = sourceDir;
  result.targetDir = targetDir;

  if (sourceDir === targetDir) {
    return result;
  }

  const targetDatabasePath = path.join(targetDir, DESKTOP_DATABASE_RELATIVE);
  const targetDatabaseExists = fs.existsSync(targetDatabasePath);
  const targetSidecars = DATABASE_GROUP_SUFFIXES.slice(1)
    .map((suffix) => `${targetDatabasePath}${suffix}`)
    .filter((sidecarPath) => fs.existsSync(sidecarPath));

  if (targetDatabaseExists) {
    // 目标身份校验总是先行：无论是否携带旧包文件。
    const targetCheck = await runBackendDbIdentityCheck(targetDatabasePath);
    if (!targetCheck.ok) {
      result.blocked = true;
      result.blockedReason = `existing target database failed identity check (${targetCheck.reason}); backend will not start on it`;
      return result;
    }
  }

  const sourceExists = fs.existsSync(sourceDir);
  const hasLegacyRuntimeFiles = sourceExists
    ? DESKTOP_UPDATE_RUNTIME_RELATIVE_FILES.some((relativePath) =>
        fs.existsSync(path.join(sourceDir, relativePath))
      )
    : false;
  const sourceDatabasePath = path.join(sourceDir, DESKTOP_DATABASE_RELATIVE);
  const sourceMainExists = sourceExists && fs.existsSync(sourceDatabasePath);
  const sourceGroupExists = sourceExists
    ? DATABASE_GROUP_SUFFIXES.some((suffix) => fs.existsSync(`${sourceDatabasePath}${suffix}`))
    : false;
  const sourceCanRestore = sourceMainExists;

  if (!targetDatabaseExists && targetSidecars.length && !sourceCanRestore) {
    // 无可用源时，目标孤立 WAL 无法恢复也不应被应用到新建空库。
    result.blocked = true;
    result.blockedReason = `target data has orphan SQLite sidecar(s) without a main database and no restorable legacy source; backend will not start on it`;
    return result;
  }

  if (
    !targetDatabaseExists &&
    sourceExists &&
    hasLegacyRuntimeFiles &&
    sourceGroupExists &&
    !sourceMainExists
  ) {
    // 包内只剩 WAL/SHM 残片且没有可用目标库：预期旧库但源主库缺失。
    // 目标库有效时优先保留目标，包内残片直接跳过，不影响启动。
    result.blocked = true;
    result.blockedReason = `legacy bundle data contains SQLite sidecars but no main database (${DESKTOP_DATABASE_RELATIVE}); backend will not start on an empty history`;
    return result;
  }

  if (!sourceExists || !hasLegacyRuntimeFiles) {
    return result;
  }

  if (targetDatabaseExists) {
    // 已有有效目标库优先保留：整组跳过源库，不触碰源字节。
    DATABASE_GROUP_SUFFIXES.forEach((suffix) => {
      const relativePath = `${DESKTOP_DATABASE_RELATIVE}${suffix}`;
      if (fs.existsSync(path.join(sourceDir, relativePath))) {
        result.skipped.push(relativePath);
      }
    });
  } else if (sourceCanRestore) {
    // 目标孤立 sidecar 先移入隔离目录，防止异源边车应用到新库。
    const isolatedSidecarDir = path.join(
      path.join(app.getPath('userData'), MAC_LEGACY_SNAPSHOT_ROOT_NAME),
      `isolated-${new Date().toISOString().replace(/[:.]/g, '-')}`
    );
    result.snapshotDir = isolatedSidecarDir;
    DATABASE_GROUP_SUFFIXES.slice(1).forEach((suffix) => {
      const sidecarPath = path.join(targetDir, `${DESKTOP_DATABASE_RELATIVE}${suffix}`);
      if (!fs.existsSync(sidecarPath)) {
        return;
      }
      try {
        ensureDirectory(isolatedSidecarDir);
        const quarantinedPath = path.join(
          isolatedSidecarDir,
          `${DESKTOP_DATABASE_RELATIVE}${suffix}`.replace(/[\\/]/g, '__')
        );
        fs.renameSync(sidecarPath, quarantinedPath);
        result.isolatedSidecars.push(quarantinedPath);
      } catch (error) {
        const message = error instanceof Error ? error.message : String(error);
        result.blocked = true;
        result.blockedReason = `failed to quarantine orphan sidecar ${path.basename(sidecarPath)}: ${message}`;
      }
    });
    if (result.blocked) {
      return result;
    }

    // 逻辑快照：backend 以只读方式从包内源库（含已提交 WAL）合并出
    // 单文件库，直接写目标目录旁临时名，成功后原子改名落位。
    const stagedTarget = `${targetDatabasePath}.restore-new`;
    try {
      fs.rmSync(stagedTarget, { force: true });
    } catch (_error) {
    }
    const snapshotCheck = await runBackendDbSnapshot(sourceDatabasePath, stagedTarget);
    if (!snapshotCheck.ok) {
      try {
        fs.rmSync(stagedTarget, { force: true });
      } catch (_error) {
      }
      result.blocked = true;
      result.blockedReason = `legacy bundle database could not be verified and snapshotted (${snapshotCheck.reason}); source left in place for retry`;
      return result;
    }
    try {
      fs.renameSync(stagedTarget, targetDatabasePath);
      result.migrated.push(DESKTOP_DATABASE_RELATIVE);
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error);
      try {
        fs.rmSync(stagedTarget, { force: true });
      } catch (_error) {
      }
      result.blocked = true;
      result.blockedReason = `failed to place restored logical snapshot at ${DESKTOP_DATABASE_RELATIVE}: ${message}`;
      return result;
    }
  }

  DESKTOP_UPDATE_RUNTIME_RELATIVE_FILES.forEach((relativePath) => {
    if (isDatabaseGroupRelative(relativePath) && relativePath !== DESKTOP_DATABASE_RELATIVE) {
      return;
    }
    if (relativePath === DESKTOP_DATABASE_RELATIVE && (targetDatabaseExists || sourceGroupExists)) {
      return;
    }
    const source = path.join(sourceDir, relativePath);
    const target = path.join(targetDir, relativePath);

    if (!fs.existsSync(source)) {
      return;
    }
    if (fs.existsSync(target)) {
      result.skipped.push(relativePath);
      return;
    }

    try {
      copyRuntimeStatePathSync(source, target);
      result.migrated.push(relativePath);
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error);
      result.failed.push(`${relativePath} (${message})`);
    }
  });

  // 迁移完成后把包内旧 data 目录改名归档，避免每次重启重复迁移；
  // 改名失败只记入 failed，下次启动会再次快照校验并重试。
  const sourceDataDir = path.join(sourceDir, 'data');
  if (fs.existsSync(sourceDataDir)) {
    try {
      const renamedPath = path.join(
        sourceDir,
        `${MAC_LEGACY_DATA_DIR_RENAMED_PREFIX}${new Date().toISOString().replace(/[:.]/g, '-')}`
      );
      fs.renameSync(sourceDataDir, renamedPath);
      result.renamedSourcePath = renamedPath;
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error);
      result.failed.push(`rename legacy bundle data dir (${message})`);
    }
  }

  return result;
}

// 解析活动恢复意图。逻辑快照 archive 与原始库组都存放在持久
// archive 根；本次安装的 NSIS 静默快照优先于先前/应用内快照（较新
// 证据不被旧 archive 遮蔽）；旧位置清单作为升级兼容路径殿后。
// manifest 丢失但主库在场（marker 半写）同样是恢复意图；只有孤立
// sidecar 不是可恢复意图，也绝不允许落到全新安装路径。独立
// consumed 标记解除活动意图，archive 本体与声明证据原样保留。
// 消费后的旧指针是否被更新的 pending in-app archive 取代：仅当
// in-app-update 固定槽位存在未消费 manifest、且其 backedAt 晚于旧
// 指针 archive 的消费时刻时才算「可证明更新」；任何一步无法证明
// （槽位缺失/畸形清单/时间不可比较）都不接管，绝不简单扫描任意
// 更旧 archive。
function resolveSupersedingInAppArchive(archiveRoot, consumedManifestDir, consumedMarkerPath) {
  const inAppDir = path.join(archiveRoot, DESKTOP_DB_ARCHIVE_IN_APP_DIR);
  if (path.resolve(inAppDir) === path.resolve(consumedManifestDir)) {
    return null;
  }
  const inAppManifestPath = path.join(inAppDir, DESKTOP_UPDATE_BACKUP_MANIFEST_FILE);
  if (!fs.existsSync(inAppManifestPath) || fs.existsSync(`${inAppManifestPath}.consumed`)) {
    return null;
  }
  let backedAt = '';
  try {
    const manifest = JSON.parse(fs.readFileSync(inAppManifestPath, 'utf-8'));
    backedAt = typeof manifest.backedAt === 'string' ? manifest.backedAt.trim() : '';
  } catch (_error) {
    return null;
  }
  let consumedAt = '';
  try {
    consumedAt = fs.readFileSync(consumedMarkerPath, 'utf-8').trim();
  } catch (_error) {
    return null;
  }
  if (
    !backedAt ||
    !consumedAt ||
    Number.isNaN(Date.parse(backedAt)) ||
    Number.isNaN(Date.parse(consumedAt))
  ) {
    return null;
  }
  return Date.parse(backedAt) > Date.parse(consumedAt) ? inAppDir : null;
}

// Issue #179 R7：解析成功的恢复清单还必须形状合规。根必须是普通
// 对象（数组/null/标量一律无效）；files 允许省略（legacy 清单），
// 出现时必须是字符串数组（字符串 files、数组内非字符串成员都会
// 在下游 filter/some/path.join 崩溃）。形状无效与 JSON 解析失败
// 同路处理：目标库未验证有效前阻断启动并保留现场，绝不静默当
// noop/全新安装，也不回退到更旧 archive 代际。
function isWellFormedRestoreManifest(parsed) {
  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
    return false;
  }
  if (!('files' in parsed)) {
    return true;
  }
  return Array.isArray(parsed.files) && parsed.files.every((item) => typeof item === 'string');
}

function readRestoreManifest(manifestPath) {
  try {
    const manifest = JSON.parse(fs.readFileSync(manifestPath, 'utf-8'));
    if (!isWellFormedRestoreManifest(manifest)) {
      return {
        manifest: null,
        parseError:
          'restore manifest has an invalid shape (object root with an optional files list of strings is required)',
      };
    }
    return { manifest, parseError: '' };
  } catch (error) {
    return { manifest: null, parseError: error instanceof Error ? error.message : String(error) };
  }
}

function resolveActiveRestoreIntent() {
  const archiveRoot = path.join(app.getPath('userData'), DESKTOP_DB_ARCHIVE_ROOT_NAME);
  const backupRoot = resolveUpdateBackupRoot();
  const intentCandidates = [
    {
      manifestDir: path.join(archiveRoot, DESKTOP_DB_ARCHIVE_PREINSTALL_DIR),
      databaseDir: path.join(archiveRoot, DESKTOP_DB_ARCHIVE_PREINSTALL_DIR, 'data'),
    },
    {
      manifestDir: path.join(archiveRoot, DESKTOP_DB_ARCHIVE_IN_APP_DIR),
      databaseDir: path.join(archiveRoot, DESKTOP_DB_ARCHIVE_IN_APP_DIR, 'data'),
    },
    {
      manifestDir: backupRoot,
      databaseDir: path.join(backupRoot, 'data'),
    },
    {
      manifestDir: path.join(backupRoot, NSIS_PREINSTALL_BACKUP_DIR),
      databaseDir: path.join(backupRoot, NSIS_PREINSTALL_BACKUP_DIR, 'data'),
    },
  ];
  // active-intent.txt 指向本次安装发布的已验证 archive（验证+发布
  // 成功后才写入）；指针是显式权威：只要指针文件存在，无论内容处于
  // 何种状态都终止扫描并按其状态处理（可恢复→恢复；已消费→解除
  // 意图或由可证明更新的 in-app 代际接管；空/非法/指向缺失或孤立
  // →阻断），绝不静默回退到更旧的 archive 代际。指针与无指针扫描
  // 互斥：显式指针在场时唯一命名 archive 不得凌驾其上。
  const intentPath = path.join(archiveRoot, 'active-intent.txt');
  let explicitPointerSeen = false;
  try {
    explicitPointerSeen = fs.existsSync(intentPath);
  } catch (_error) {
  }
  if (explicitPointerSeen) {
    let archiveName = '';
    try {
      archiveName = fs.readFileSync(intentPath, 'utf-8').trim();
    } catch (error) {
      return {
        manifestDir: intentPath,
        manifest: null,
        parseError: `active intent pointer is unreadable (${error instanceof Error ? error.message : String(error)})`,
      };
    }
    if (!archiveName || archiveName.includes('..')) {
      // 内容为空（半写/被截断）或路径穿越：证据残缺也保持指针
      // 优先——显示可恢复错误，绝不静默落到旧代 archive 或全新
      // 安装。
      return {
        manifestDir: intentPath,
        manifest: null,
        parseError: `active intent pointer is empty or invalid (${archiveName ? 'path traversal' : 'missing archive name'})`,
      };
    }
    intentCandidates.unshift({
      manifestDir: path.join(archiveRoot, archiveName),
      databaseDir: path.join(archiveRoot, archiveName, 'data'),
      authoritative: true,
    });
  } else {
    // 无显式指针：当前安装流程每次安装只发布一个未消费的唯一命名
    // NSIS archive（nsis-preinstall-<tick>）并写指针；指针缺失（半
    // 删等）时若恰好存在一个未消费的唯一命名 archive，它就是可证明
    // 为当前的待恢复意图（authoritative：证据残缺同样阻断）。多个
    // 未消费属歧义 → fail closed；绝不越过它去恢复更旧的固定槽位
    // 或兼容位置 lane。零个时不影响应用内更新等无指针正常路径。
    try {
      const unconsumedUniqueNsis = fs
        .readdirSync(archiveRoot)
        .filter((entry) => entry.startsWith('nsis-preinstall-'))
        .map((entry) => path.join(archiveRoot, entry))
        .filter((dir) => {
          const manifestFile = path.join(dir, DESKTOP_UPDATE_BACKUP_MANIFEST_FILE);
          const databaseFile = path.join(dir, 'data', path.basename(DESKTOP_DATABASE_RELATIVE));
          if (fs.existsSync(`${manifestFile}.consumed`)) {
            return false;
          }
          return (
            fs.existsSync(manifestFile) ||
            fs.existsSync(databaseFile) ||
            DATABASE_GROUP_SUFFIXES.slice(1).some((suffix) =>
              fs.existsSync(`${databaseFile}${suffix}`)
            )
          );
        });
      if (unconsumedUniqueNsis.length > 1) {
        return {
          manifestDir: archiveRoot,
          manifest: null,
          parseError: `ambiguous restore intent: ${unconsumedUniqueNsis.length} unconsumed uniquely named NSIS archives (${unconsumedUniqueNsis
            .map((dir) => path.basename(dir))
            .sort()
            .join(', ')})`,
        };
      }
      if (unconsumedUniqueNsis.length === 1) {
        intentCandidates.unshift({
          manifestDir: unconsumedUniqueNsis[0],
          databaseDir: path.join(unconsumedUniqueNsis[0], 'data'),
          authoritative: true,
        });
      }
    } catch (_error) {
    }
  }
  for (const candidate of intentCandidates) {
    if (candidate.authoritative) {
      // 指针指向的 archive 已消费：活动意图已解除（优先于存在性
      // 检查），绝不回退到更旧的 archive 代际。唯一例外：消费之后
      // 发布的 pending in-app archive（backedAt 晚于消费时刻）是可
      // 证明更新的待处理意图，直接以该代际收尾（不得在迭代中的
      // 候选数组上再 unshift——否则迭代位置错乱造成死循环）。
      const intentConsumedMarker = `${path.join(
        candidate.manifestDir,
        DESKTOP_UPDATE_BACKUP_MANIFEST_FILE
      )}.consumed`;
      if (fs.existsSync(intentConsumedMarker)) {
        const supersedingInApp = resolveSupersedingInAppArchive(
          archiveRoot,
          candidate.manifestDir,
          intentConsumedMarker
        );
        if (!supersedingInApp) {
          return null;
        }
        const supersedingManifestPath = path.join(
          supersedingInApp,
          DESKTOP_UPDATE_BACKUP_MANIFEST_FILE
        );
        const supersedingDatabasePath = path.join(
          supersedingInApp,
          'data',
          path.basename(DESKTOP_DATABASE_RELATIVE)
        );
        if (fs.existsSync(supersedingManifestPath)) {
          // 代际接管的 origin 清单同样过读取边界：形状残缺不得作为
          // 有效活动清单返回（否则会在恢复流程下游崩溃或被静默吞掉）。
          const superseding = readRestoreManifest(supersedingManifestPath);
          return superseding.parseError
            ? { manifestDir: supersedingInApp, manifest: null, parseError: superseding.parseError }
            : { manifestDir: supersedingInApp, manifest: superseding.manifest };
        }
        if (fs.existsSync(supersedingDatabasePath)) {
          return { manifestDir: supersedingInApp, manifest: null, archiveOnly: true };
        }
        return {
          manifestDir: supersedingInApp,
          manifest: null,
          parseError: 'superseding in-app archive contains only orphan SQLite sidecars without a main database',
        };
      }
      // 指针候选不可恢复时阻断（保留现场），绝不 continue 到旧代。
      if (!fs.existsSync(candidate.manifestDir)) {
        return {
          manifestDir: candidate.manifestDir,
          manifest: null,
          parseError: `active intent points to a missing archive (${candidate.manifestDir})`,
        };
      }
      const pointedDatabase = path.join(
        candidate.databaseDir,
        path.basename(DESKTOP_DATABASE_RELATIVE)
      );
      if (!fs.existsSync(pointedDatabase)) {
        return {
          manifestDir: candidate.manifestDir,
          manifest: null,
          parseError: 'active intent archive contains only orphan SQLite sidecars without a main database',
        };
      }
    }
    const manifestPath = path.join(candidate.manifestDir, DESKTOP_UPDATE_BACKUP_MANIFEST_FILE);
    const archiveDatabasePath = path.join(candidate.databaseDir, path.basename(DESKTOP_DATABASE_RELATIVE));
    const hasManifest = fs.existsSync(manifestPath);
    const hasArchiveDatabase = fs.existsSync(archiveDatabasePath);
    if (!hasManifest && !hasArchiveDatabase) {
      // marker 与主库都缺失时，孤立的 SQLite sidecar（WAL/SHM）仍是
      // 恢复中间态证据：必须阻断，绝不当 noop 继续扫描（否则无
      // archive 可恢复时，目标缺失的安装会以可写后端启动到缺失的
      // 库上）。
      const orphanSidecar = DATABASE_GROUP_SUFFIXES.slice(1).some((suffix) =>
        fs.existsSync(`${archiveDatabasePath}${suffix}`)
      );
      if (orphanSidecar) {
        return {
          manifestDir: candidate.manifestDir,
          manifest: null,
          parseError: 'archive contains only orphan SQLite sidecars without a main database',
        };
      }
      continue;
    }
    if (hasManifest && fs.existsSync(`${manifestPath}.consumed`)) {
      // 已消费：archive 本体（逻辑快照/原始组/可选资产）独立保留，
      // 活动意图已解除（authoritative consumed 已在上方拦截）。
      continue;
    }
    if (hasManifest) {
      // 半写或形状残缺的恢复清单属于预期恢复意图：必须阻断启动。
      const picked = readRestoreManifest(manifestPath);
      return picked.parseError
        ? { manifestDir: candidate.manifestDir, manifest: null, parseError: picked.parseError }
        : { manifestDir: candidate.manifestDir, manifest: picked.manifest };
    }
    // marker 丢失但主库在场：可恢复的 archive-only 意图（孤立
    // sidecar 已在上面阻断）。
    return { manifestDir: candidate.manifestDir, manifest: null, archiveOnly: true };
  }
  return null;
}

function cleanupUpdateBackupRoot() {
  try {
    fs.rmSync(resolveUpdateBackupRoot(), { recursive: true, force: true });
  } catch (_error) {
  }
}

function normalizeBackupFileList(manifest) {
  if (manifest && Array.isArray(manifest.files) && manifest.files.length) {
    return manifest.files.filter((item) => typeof item === 'string' && item.trim()).map((item) => item.trim());
  }
  return DESKTOP_UPDATE_RUNTIME_RELATIVE_FILES.slice();
}

function copyRuntimeStatePathSync(source, target) {
  const stats = fs.statSync(source);
  if (stats.isDirectory()) {
    fs.rmSync(target, { recursive: true, force: true });
    fs.mkdirSync(target, { recursive: true });
    fs.readdirSync(source, { withFileTypes: true }).forEach((entry) => {
      copyRuntimeStatePathSync(path.join(source, entry.name), path.join(target, entry.name));
    });
    return;
  }

  if (!stats.isFile()) {
    throw new Error(`unsupported runtime state path type: ${source}`);
  }

  ensureDirectory(path.dirname(target));
  fs.rmSync(target, { recursive: true, force: true });
  fs.copyFileSync(source, target);
}

async function backupPackagedRuntimeState() {
  if (!isWindowsNsisInstalledApp()) {
    return;
  }

  const userDataDir = app.getPath('userData');
  const archiveRoot = path.join(userDataDir, DESKTOP_DB_ARCHIVE_ROOT_NAME);
  const publishDir = path.join(archiveRoot, DESKTOP_DB_ARCHIVE_IN_APP_DIR);
  const stagingDir = path.join(archiveRoot, `${DESKTOP_DB_ARCHIVE_IN_APP_DIR}-staging`);
  const liveDatabasePath = path.join(resolveAppDir(), DESKTOP_DATABASE_RELATIVE);
  const liveDatabaseExists = fs.existsSync(liveDatabasePath);
  const liveSidecarExists = DATABASE_GROUP_SUFFIXES.slice(1).some(
    (suffix) => fs.existsSync(`${liveDatabasePath}${suffix}`)
  );

  // 库是强制资产：主库缺失而只有孤立 sidecar 时不得发布（会以
  // 「manifest 声明的组不完整」遮蔽任何既有 archive）；主库在场时
  // 必须以已验证逻辑快照发布，任何失败都保留既有 archive 并抛出，
  // 绝不因为更新命令失败而清掉独立备份。
  if (liveDatabaseExists) {
    try {
      fs.rmSync(stagingDir, { recursive: true, force: true });
    } catch (_error) {
    }
    ensureDirectory(path.join(stagingDir, 'data'));

    // 原始物理组（main/WAL/SHM）先于任何 guard 打开做字节级归档：
    // guard 以只读 URI 打开源库（main/WAL 不变），但只读打开也会
    // 重建 SHM，后复制会拿到重写后的 SHM 字节。源已停写（quitAndInstall
    // 前已确认 backend 退出），此刻文件级复制即完整原始证据；任何
    // 存在的组文件复制失败都向上抛出，绝不带残缺 raw 组发布。
    const rawDir = path.join(stagingDir, 'raw');
    ensureDirectory(rawDir);
    for (const suffix of DATABASE_GROUP_SUFFIXES) {
      const sourcePath = `${liveDatabasePath}${suffix}`;
      if (fs.existsSync(sourcePath)) {
        copyFileSyncSafe(sourcePath, path.join(rawDir, path.basename(sourcePath)));
      }
    }

    const snapshotCheck = await runBackendDbSnapshot(
      liveDatabasePath,
      path.join(stagingDir, 'data', path.basename(DESKTOP_DATABASE_RELATIVE))
    );
    if (!snapshotCheck.ok) {
      try {
        fs.rmSync(stagingDir, { recursive: true, force: true });
      } catch (_error) {
      }
      throw new Error(`desktop database backup snapshot failed: ${snapshotCheck.reason}`);
    }

    // 可选运行时资产与库使用同一个 staging 源和同一份 manifest，
    // 恢复端从单一 source 目录取回全部声明文件（R2 回放：拆成
    // legacy root 会让声明的 .env 找不到然后被清理）。
    const assetEntries = resolveRuntimeFileEntries().filter(
      ({ relativePath }) => !isDatabaseGroupRelative(relativePath)
    );
    for (const { relativePath, absolutePath } of assetEntries) {
      if (!fs.existsSync(absolutePath)) {
        continue;
      }
      try {
        copyRuntimeStatePathSync(absolutePath, path.join(stagingDir, relativePath));
      } catch (error) {
        // 可选资产复制失败只记录：manifest 只声明实际入档的文件。
        logLine(`[update] optional runtime asset not archived (${relativePath}): ${error instanceof Error ? error.message : String(error)}`);
      }
    }
    const archivedAssets = assetEntries
      .filter(({ relativePath }) => fs.existsSync(path.join(stagingDir, relativePath)))
      .map(({ relativePath }) => relativePath);
    try {
      writeUpdateBackupManifest(
        {
          backedAt: new Date().toISOString(),
          appVersion: resolveDesktopVersion(),
          source: 'in-app-update',
          files: [DESKTOP_DATABASE_RELATIVE, ...archivedAssets],
        },
        stagingDir
      );
    } catch (error) {
      try {
        fs.rmSync(stagingDir, { recursive: true, force: true });
      } catch (_error) {
      }
      throw new Error(`desktop database backup manifest failed: ${error instanceof Error ? error.message : String(error)}`);
    }
    // 发布：manifest 已写入（提交标记），此时才替换既有 archive。
    try {
      fs.rmSync(publishDir, { recursive: true, force: true });
    } catch (_error) {
    }
    fs.renameSync(stagingDir, publishDir);
    // 发布成功后写 authoritative intent：本验证过的 generation 接管
    // 活动意图（此后消费解除、下一次发布覆盖指针内容）。没有这一
    // 步，已消费的旧 NSIS 指针会遮蔽更新的真实 in-app 快照——live
    // 库再次缺失时会以可写后端启动到缺失的库上。写失败不回滚发布
    // （无指针扫描仍能选中唯一待恢复证据）。
    try {
      ensureDirectory(archiveRoot);
      fs.writeFileSync(
        path.join(archiveRoot, 'active-intent.txt'),
        `${DESKTOP_DB_ARCHIVE_IN_APP_DIR}\n`,
        'utf-8'
      );
    } catch (error) {
      logLine(
        `[update] failed to write active intent for in-app archive: ${error instanceof Error ? error.message : String(error)}`
      );
    }
    return;
  }

  if (liveSidecarExists) {
    // 只有孤立 sidecar（无主库）：无法产生可恢复快照，发布一个
    // 只声明 sidecar 的 manifest 会遮蔽既有 archive——保持失败。
    throw new Error(
      'live data contains only orphan SQLite sidecars without a main database; refusing to publish a partial backup'
    );
  }

  // 全新安装（无库）：只归档可选运行时资产。
  const assetEntries = resolveRuntimeFileEntries().filter(
    ({ relativePath }) => !isDatabaseGroupRelative(relativePath)
  );
  const backedUpFiles = [];
  try {
    fs.rmSync(stagingDir, { recursive: true, force: true });
  } catch (_error) {
  }
  for (const { relativePath, absolutePath } of assetEntries) {
    if (!fs.existsSync(absolutePath)) {
      continue;
    }
    try {
      copyRuntimeStatePathSync(absolutePath, path.join(stagingDir, relativePath));
      backedUpFiles.push(relativePath);
    } catch (_error) {
    }
  }
  if (!backedUpFiles.length) {
    try {
      fs.rmSync(stagingDir, { recursive: true, force: true });
    } catch (_error) {
    }
    return;
  }
  try {
    writeUpdateBackupManifest(
      {
        backedAt: new Date().toISOString(),
        appVersion: resolveDesktopVersion(),
        source: 'in-app-update',
        files: backedUpFiles,
      },
      stagingDir
    );
  } catch (error) {
    try {
      fs.rmSync(stagingDir, { recursive: true, force: true });
    } catch (_error) {
    }
    throw new Error(`desktop database backup manifest failed: ${error instanceof Error ? error.message : String(error)}`);
  }
  try {
    fs.rmSync(publishDir, { recursive: true, force: true });
  } catch (_error) {
  }
  fs.renameSync(stagingDir, publishDir);
}

async function restorePackagedRuntimeStateFromBackup() {
  const result = {
    backupRoot: null,
    restored: [],
    failed: [],
    skipped: [],
    blocked: false,
    blockedReason: '',
    isolatedSidecars: [],
  };

  if (!isWindowsNsisInstalledApp()) {
    return result;
  }

  const active = resolveActiveRestoreIntent();
  if (!active) {
    return result;
  }
  const sourceDir = active.manifestDir;
  result.backupRoot = sourceDir;
  const archiveRoot = path.join(app.getPath('userData'), DESKTOP_DB_ARCHIVE_ROOT_NAME);
  const currentAppVersion = normalizeVersionString(resolveDesktopVersion());

  const appDir = resolveAppDir();
  const runtimeEntries = resolveRuntimeFileEntries(appDir);
  const targetDatabasePath = path.join(appDir, DESKTOP_DATABASE_RELATIVE);
  const targetDatabaseExists = fs.existsSync(targetDatabasePath);

  let manifest = null;
  let manifestSource = '';
  if (active.manifest) {
    manifest = active.manifest;
    manifestSource = typeof manifest.source === 'string' ? manifest.source.trim() : '';
  }

  // 版本相同的清单意味着应用内更新没有真正发生。此时目标缺失是
  // 异常状态（半更新），必须阻断并保留 archive；目标在场则一切
  // 以目标为准，archive 独立保留、绝不删除。
  if (manifest && !active.archiveOnly) {
    const backupAppVersion = normalizeVersionString(manifest.appVersion);
    const versionComparison =
      backupAppVersion && currentAppVersion
        ? compareVersions(backupAppVersion, currentAppVersion)
        : null;
    const isSameAppVersion = Boolean(
      backupAppVersion &&
        currentAppVersion &&
        (versionComparison === 0 || (versionComparison === null && backupAppVersion === currentAppVersion))
    );
    const isPreinstallBackup = manifestSource === NSIS_PREINSTALL_BACKUP_SOURCE;
    if (isSameAppVersion && !isPreinstallBackup) {
      const declaredDatabase = manifest.files
        ? manifest.files.some((relativePath) => isDatabaseGroupRelative(relativePath))
        : true;
      if (declaredDatabase && !targetDatabaseExists) {
        result.blocked = true;
        result.blockedReason = `same-version update intent (${backupAppVersion}) with a missing target database is an interrupted update; kept archive at ${sourceDir}`;
        logLine(`[update] ${result.blockedReason}`);
        return result;
      }
      const reason = `stale backup target ${backupAppVersion} was discarded because current version did not change`;
      result.skipped.push(reason);
      logLine(`[update] skipped runtime restore: ${reason} (archive kept at ${sourceDir})`);
      return result;
    }
  }

  // 规格第 84 行（先于任何 archive 证据异常判定）：已有且可读的
  // 目标库验证并保持权威——无关的旧指针、残缺证据不得在目标身份
  // 得到验证之前阻断启动。目标有效时保留库；若活动 archive 声明了
  // 必需 .env 且目标缺失，仍从同一 source 补齐（首次恢复临时失败的
  // retry 路径），全部成功才解除活动意图；.env 补齐失败则阻断并
  // 保留 archive，绝不生成示例 .env。
  if (targetDatabaseExists) {
    const targetFirstCheck = await runBackendDbIdentityCheck(targetDatabasePath);
    if (targetFirstCheck.ok) {
      const declaredOptionalFiles = manifest
        ? (manifest.files || []).filter((relativePath) => !isDatabaseGroupRelative(relativePath))
        : [];
      if (declaredOptionalFiles.includes('.env') && !fs.existsSync(path.join(appDir, '.env'))) {
        const envSourcePath = path.join(sourceDir, '.env');
        if (!fs.existsSync(envSourcePath)) {
          // 声明了 .env 但 archive 未入档（NSIS 对未配置的旧安装只
          // 声明不复制）：与可选资产循环同语义，跳过不阻断。
          logLine('[update] declared .env absent from the archive; nothing to restore');
        } else {
          const envTargetPath = path.join(appDir, '.env');
          try {
            copyRuntimeStatePathSync(envSourcePath, envTargetPath);
            result.restored.push('.env');
            logLine('[update] required .env restored from the active archive during target-valid retry');
          } catch (error) {
            const message = error instanceof Error ? error.message : String(error);
            result.failed.push(`.env (${message})`);
            result.blocked = true;
            result.blockedReason = `required runtime configuration (.env) could not be restored (${message}); kept archive at ${sourceDir} for retry`;
            logLine(`[update] ${result.blockedReason}`);
            return result;
          }
        }
      }
      try {
        fs.writeFileSync(
          `${path.join(sourceDir, DESKTOP_UPDATE_BACKUP_MANIFEST_FILE)}.consumed`,
          new Date().toISOString() + '\n',
          'utf-8'
        );
      } catch (error) {
        logLine(`[update] failed to mark archive consumed: ${error instanceof Error ? error.message : String(error)}`);
      }
      result.skipped.push('existing readable target database kept as-is; archive preserved');
      logLine('[update] existing readable target database kept; archive preserved');
      return result;
    }
  }

  if (!active.manifest && active.parseError) {
    // 半写的恢复清单或孤立的 archive 边车属于预期恢复意图：必须
    // 阻断启动并保留现场，绝不当全新安装启动。
    result.blocked = true;
    result.blockedReason = `restore intent at ${sourceDir} is not recoverable (${active.parseError}); kept archive for retry`;
    logLine(`[update] ${result.blockedReason}`);
    return result;
  }

  // 数据库是强制资产：archive-only（marker 丢失）、manifest 声明库组
  // 或备份中存在库时，缺件与无效业务库都阻断启动，保留 archive。
  const backupDatabasePath = path.join(sourceDir, 'data', path.basename(DESKTOP_DATABASE_RELATIVE));
  const declaredDatabaseFiles = manifest
    ? (manifest.files || []).filter((relativePath) => isDatabaseGroupRelative(relativePath))
    : [];
  const manifestDeclaresDatabase =
    active.archiveOnly ||
    (manifest && manifestSource === NSIS_PREINSTALL_BACKUP_SOURCE) ||
    declaredDatabaseFiles.length > 0 ||
    fs.existsSync(backupDatabasePath);
  if (manifestDeclaresDatabase) {
    // 声明的每个库组成员都必须在场：缺声明的 WAL 意味着可能丢
    // 未 checkpoint 的已提交记录，不得静默部署残缺组。声明验证
    // 先行（任何保留/工作副本动作都不在验证之前发生，避免残缺
    // 组被部分保留后绕过后续修复）。
    for (const declaredRelative of declaredDatabaseFiles) {
      const declaredPath = path.join(sourceDir, declaredRelative);
      if (!fs.existsSync(declaredPath)) {
        result.blocked = true;
        result.blockedReason = `restore archive is missing the declared database file (${declaredRelative}); kept archive at ${sourceDir}`;
        logLine(`[update] ${result.blockedReason}`);
        return result;
      }
    }
    if (!fs.existsSync(backupDatabasePath)) {
      result.blocked = true;
      result.blockedReason = `restore archive is missing the declared database (${DESKTOP_DATABASE_RELATIVE}); kept archive at ${sourceDir}`;
      logLine(`[update] ${result.blockedReason}`);
      return result;
    }

    // legacy 兼容位置（无 raw/ 证据）保持原始目录完全不动：guard
    // 的全部读（身份校验与快照源）走一次性临时工作副本。这样原始
    // 三件字节零改动（连只读打开会重建的 SHM 也保持原样），且每次
    // 重试都从原始字节重建工作副本——之前「先保留后校验 + 目录
    // 存在即跳过」会发布残缺的 main-only 保留组并让修复后的完整
    // 组永远进不了证据。工作副本任何复制失败 → fail closed 阻断
    // 重试，绝不带残缺副本恢复。
    let guardSourcePath = backupDatabasePath;
    let legacyGuardWorkDir = null;
    if (!fs.existsSync(path.join(sourceDir, 'raw'))) {
      ensureDirectory(archiveRoot);
      legacyGuardWorkDir = fs.mkdtempSync(path.join(archiveRoot, 'legacy-guard-work-'));
      try {
        DATABASE_GROUP_SUFFIXES.forEach((suffix) => {
          const sourcePath = `${backupDatabasePath}${suffix}`;
          if (fs.existsSync(sourcePath)) {
            copyFileSyncSafe(
              sourcePath,
              path.join(legacyGuardWorkDir, `${path.basename(DESKTOP_DATABASE_RELATIVE)}${suffix}`)
            );
          }
        });
        guardSourcePath = path.join(
          legacyGuardWorkDir,
          path.basename(DESKTOP_DATABASE_RELATIVE)
        );
      } catch (error) {
        const message = error instanceof Error ? error.message : String(error);
        try {
          fs.rmSync(legacyGuardWorkDir, { recursive: true, force: true });
        } catch (_error) {
        }
        result.blocked = true;
        result.blockedReason = `failed to stage a working copy of the legacy database group (${message}); kept archive at ${sourceDir} for retry`;
        logLine(`[update] ${result.blockedReason}`);
        return result;
      }
    }
    try {
      const backupCheck = await runBackendDbIdentityCheck(guardSourcePath);
      if (!backupCheck.ok) {
        result.blocked = true;
        result.blockedReason = `restore archive database failed identity check (${backupCheck.reason}); kept archive at ${sourceDir}`;
        logLine(`[update] ${result.blockedReason}`);
        return result;
      }

      // 唯一一次数据库状态转换：逻辑快照 → 目标旁临时名 → 原子落位。
      const stagedTarget = `${targetDatabasePath}.restore-new`;
      try {
        fs.rmSync(stagedTarget, { force: true });
      } catch (_error) {
      }
      const snapshotCheck = await runBackendDbSnapshot(guardSourcePath, stagedTarget);
      if (!snapshotCheck.ok) {
        try {
          fs.rmSync(stagedTarget, { force: true });
        } catch (_error) {
        }
        result.blocked = true;
        result.blockedReason = `restore archive database could not be verified and snapshotted (${snapshotCheck.reason}); kept archive at ${sourceDir}`;
        logLine(`[update] ${result.blockedReason}`);
        return result;
      }
      // 既有目标库组移入目标同卷的隔离目录（跨卷 rename 会 EXDEV），
      // 保留字节不删除；恢复成功且消费完成后随清理移除。
      const quarantineDir = path.join(
        path.dirname(targetDatabasePath),
        `quarantine-${new Date().toISOString().replace(/[:.]/g, '-')}`
      );
      try {
        DATABASE_GROUP_SUFFIXES.forEach((suffix) => {
          const existingPath = `${targetDatabasePath}${suffix}`;
          if (!fs.existsSync(existingPath)) {
            return;
          }
          ensureDirectory(quarantineDir);
          const quarantinedPath = path.join(quarantineDir, path.basename(existingPath));
          fs.renameSync(existingPath, quarantinedPath);
          result.isolatedSidecars.push(quarantinedPath);
        });
      } catch (error) {
        const message = error instanceof Error ? error.message : String(error);
        try {
          fs.rmSync(stagedTarget, { force: true });
        } catch (_error) {
        }
        result.blocked = true;
        result.blockedReason = `failed to quarantine existing target database (${message}); kept archive at ${sourceDir}`;
        logLine(`[update] ${result.blockedReason}`);
        return result;
      }
      try {
        ensureDirectory(path.dirname(targetDatabasePath));
        fs.renameSync(stagedTarget, targetDatabasePath);
        result.restored.push(DESKTOP_DATABASE_RELATIVE);
      } catch (error) {
        const message = error instanceof Error ? error.message : String(error);
        try {
          fs.rmSync(stagedTarget, { force: true });
        } catch (_error) {
        }
        result.blocked = true;
        result.blockedReason = `failed to place restored database (${message}); previous target files kept at ${quarantineDir}`;
        result.failed.push(`${DESKTOP_DATABASE_RELATIVE} (${message})`);
        logLine(`[update] ${result.blockedReason}`);
        return result;
      }
    } finally {
      // 工作副本是一次性证据（部署走逻辑快照产物）：成功与阻断路径
      // 都在这里清理，原始 legacy 目录自始至终未被触碰。
      if (legacyGuardWorkDir) {
        try {
          fs.rmSync(legacyGuardWorkDir, { recursive: true, force: true });
        } catch (_error) {
        }
      }
    }
  }

  // 可选运行时资产：best-effort 复制（目标已有文件保持不动）。
  const declaredOptionalFiles = manifest
    ? (manifest.files || []).filter((relativePath) => !isDatabaseGroupRelative(relativePath))
    : [];
  const optionalFiles = declaredOptionalFiles.filter(
    (relativePath) =>
      !path.isAbsolute(relativePath) && !relativePath.split(/[\\/]/).includes('..')
  );
  for (const relativePath of optionalFiles) {
    const entry = runtimeEntries.find((candidate) => candidate.relativePath === relativePath);
    const source = path.join(sourceDir, relativePath);
    const target = entry ? entry.absolutePath : path.join(appDir, relativePath);
    if (!fs.existsSync(source) || fs.existsSync(target)) {
      result.skipped.push(relativePath);
      continue;
    }
    try {
      ensureDirectory(path.dirname(target));
      copyRuntimeStatePathSync(source, target);
      result.restored.push(relativePath);
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error);
      result.failed.push(`${relativePath} (${message})`);
      if (relativePath === '.env') {
        // .env 恢复失败必须阻断普通启动：先启动会让 ensureEnvFile 生成
        // 示例 .env，下次重试时它会错误地「胜出」而让真实配置永远
        // 恢复不回来。archive 与活动意图原样保留以供重试。
        result.blocked = true;
        result.blockedReason = `required runtime configuration (.env) could not be restored (${message}); kept archive at ${sourceDir} for retry`;
        logLine(`[update] ${result.blockedReason}`);
        return result;
      }
      logLine(`[update] optional runtime file restore failed (kept going): ${relativePath} (${message})`);
    }
  }

  // 消费完成：解除活动意图标记（独立 consumed 标记，manifest 与
  // archive 原样保留）。任何 blocked 路径在上面提前返回，不会走到
  // 这里。兼容位置（update backup root）整体保留、不做递归删除：
  // 递归删除父目录会连同嵌套的 nsis-preinstall 兼容 source 一起
  // 移除真实原始库组（R4 变体回放），而 legacy 位置的原始字节是
  // 永久可检索的证据；活动意图已由 per-manifest consumed 标记解除
  // （markerless 兼容组在目标有效时同样不再构成活动意图），不会
  // 重复恢复。
  try {
    fs.writeFileSync(
      `${path.join(sourceDir, DESKTOP_UPDATE_BACKUP_MANIFEST_FILE)}.consumed`,
      new Date().toISOString() + '\n',
      'utf-8'
    );
  } catch (error) {
    logLine(`[update] failed to mark archive consumed: ${error instanceof Error ? error.message : String(error)}`);
  }

  if (result.restored.length) {
    console.log(`[update] restored runtime files from backup: ${result.restored.join(', ')}`);
  }
  if (result.skipped.length) {
    logLine(`[update] skipped runtime restore: ${result.skipped.join(', ')}`);
  }

  return result;
}


function isWindowsNsisInstalledApp() {
  if (!isWindows || !app.isPackaged) {
    return false;
  }

  const appDir = path.dirname(app.getPath('exe'));
  return fs.existsSync(path.join(appDir, 'Uninstall Daily Stock Analysis.exe'));
}

function getElectronAutoUpdater() {
  if (electronAutoUpdater !== undefined) {
    return electronAutoUpdater;
  }

  if (!isWindowsNsisInstalledApp()) {
    electronAutoUpdater = null;
    return electronAutoUpdater;
  }

  try {
    electronAutoUpdater = require('electron-updater').autoUpdater;
  } catch (error) {
    electronAutoUpdater = null;
    logLine(`[update] electron-updater unavailable: ${error instanceof Error ? error.message : String(error)}`);
  }

  return electronAutoUpdater;
}

function canUseElectronAutoUpdater() {
  return Boolean(getElectronAutoUpdater());
}

function resolveReleasePageUrlForVersion(version) {
  const normalizedVersion = normalizeVersionString(version);
  if (!normalizedVersion) {
    return RELEASES_PAGE_URL;
  }
  return `${RELEASES_PAGE_URL}/tag/v${normalizedVersion}`;
}

function resolveUpdaterLatestVersion(updateInfo = {}) {
  return normalizeVersionString(updateInfo.version || updateInfo.tag || updateInfo.releaseName);
}

function buildElectronUpdaterState(status, updateInfo = {}, extraState = {}) {
  const latestVersion = normalizeVersionString(extraState.latestVersion || resolveUpdaterLatestVersion(updateInfo));
  return buildUpdateState({
    status,
    updateMode: UPDATE_MODE.AUTO,
    currentVersion: resolveDesktopVersion(),
    latestVersion,
    releaseUrl: resolveReleasePageUrlForVersion(latestVersion),
    publishedAt: typeof updateInfo.releaseDate === 'string' ? updateInfo.releaseDate : '',
    releaseName: typeof updateInfo.releaseName === 'string' ? updateInfo.releaseName : '',
    tagName: latestVersion ? `v${latestVersion}` : '',
    ...extraState,
  });
}

function sanitizeReleaseUrl(candidateUrl) {
  if (typeof candidateUrl !== 'string' || !candidateUrl.trim()) {
    return RELEASES_PAGE_URL;
  }

  try {
    const parsed = new URL(candidateUrl.trim());
    const allowedReleasePathPrefix = `/${GITHUB_OWNER}/${GITHUB_REPO}/releases`;
    const isGithubHost = parsed.origin === 'https://github.com';
    const isRepositoryReleasePath =
      parsed.pathname === allowedReleasePathPrefix ||
      parsed.pathname.startsWith(`${allowedReleasePathPrefix}/`);
    return isGithubHost && isRepositoryReleasePath ? parsed.toString() : RELEASES_PAGE_URL;
  } catch (_error) {
    return RELEASES_PAGE_URL;
  }
}

function broadcastDesktopUpdateState() {
  if (!mainWindow || mainWindow.isDestroyed()) {
    return;
  }
  mainWindow.webContents.send('desktop:update-state', desktopUpdateState);
}

function setDesktopUpdateState(nextState) {
  desktopUpdateState = buildUpdateState({
    currentVersion: resolveDesktopVersion(),
    ...nextState,
  });
  broadcastDesktopUpdateState();
  return desktopUpdateState;
}

async function maybePromptDesktopUpdate(state) {
  if (!state || state.status !== UPDATE_STATUS.UPDATE_AVAILABLE) {
    return;
  }
  if (state.updateMode === UPDATE_MODE.AUTO) {
    return;
  }
  if (!state.latestVersion || state.latestVersion === lastNotifiedUpdateVersion) {
    return;
  }
  if (!mainWindow || mainWindow.isDestroyed()) {
    return;
  }

  lastNotifiedUpdateVersion = state.latestVersion;
  const currentVersion = state.currentVersion || resolveDesktopVersion() || '当前版本';
  const result = await dialog.showMessageBox(mainWindow, {
    type: 'info',
    buttons: ['稍后', '前往下载'],
    defaultId: 1,
    cancelId: 0,
    title: '发现新版本',
    message: `检测到桌面端新版本 ${state.latestVersion}`,
    detail: `当前版本 ${currentVersion}。新版本将跳转到 GitHub Releases 下载页，不会静默下载或自动安装。`,
    noLink: true,
  });

  if (result.response === 1) {
    await shell.openExternal(sanitizeReleaseUrl(state.releaseUrl));
  }
}

async function installDownloadedUpdate() {
  const updater = getElectronAutoUpdater();
  if (!updater) {
    throw new Error('当前运行模式不支持自动安装更新。');
  }
  if (desktopUpdateState?.status !== UPDATE_STATUS.UPDATE_DOWNLOADED) {
    throw new Error('更新尚未下载完成，无法自动安装。');
  }

  setDesktopUpdateState({
    status: UPDATE_STATUS.INSTALLING,
    updateMode: UPDATE_MODE.AUTO,
    latestVersion: desktopUpdateState?.latestVersion || '',
    releaseUrl: desktopUpdateState?.releaseUrl || RELEASES_PAGE_URL,
    message: '正在重启并安装更新...',
  });
  let backupRoot = null;
  try {
    logLine('[update] stop backend and backup runtime data before install');
    await stopBackend();
    // stopBackend 在等待超时也会 resolve：这里必须确认进程真的退出，
    // 否则带活跃库进入安装会破坏备份一致性（fail bounded）。
    const backendRef = backendProcess;
    const backendExited = await waitForBackendExit(backendRef, 10000);
    if (!backendExited) {
      throw new Error('backend did not exit before update install; update aborted to protect the database');
    }
    backupRoot = resolveUpdateBackupRoot();

    for (let attempt = 1; attempt <= 3; attempt += 1) {
      try {
        await backupPackagedRuntimeState();
        break;
      } catch (error) {
        if (attempt === 3) {
          setDesktopUpdateState({
            status: UPDATE_STATUS.ERROR,
            updateMode: UPDATE_MODE.AUTO,
            currentVersion: resolveDesktopVersion(),
            latestVersion: desktopUpdateState?.latestVersion || '',
            releaseUrl: desktopUpdateState?.releaseUrl || RELEASES_PAGE_URL,
            checkedAt: new Date().toISOString(),
            message: `更新安装准备失败：${error instanceof Error ? error.message : String(error)}`,
          });
          throw error;
        }

        await sleep(300 * attempt);
      }
    }

    logLine('[update] silent quit and install requested');
    updater.quitAndInstall(true, true);
    return true;
  } catch (error) {
    // 失败时保留既有 archive（它独立于本次安装尝试），不清理。
    logLine(`[update] install downloaded update failed: ${error instanceof Error ? error.message : String(error)}`);
    throw error;
  }
}

async function maybePromptInstallDownloadedUpdate(state) {
  if (!state || state.status !== UPDATE_STATUS.UPDATE_DOWNLOADED || state.updateMode !== UPDATE_MODE.AUTO) {
    return;
  }
  if (!state.latestVersion || state.latestVersion === lastPromptedInstallVersion) {
    return;
  }
  if (!mainWindow || mainWindow.isDestroyed()) {
    return;
  }

  lastPromptedInstallVersion = state.latestVersion;
  const result = await dialog.showMessageBox(mainWindow, {
    type: 'info',
    buttons: ['稍后', '立即重启安装'],
    defaultId: 1,
    cancelId: 0,
    title: '更新已下载',
    message: `桌面端新版本 ${state.latestVersion} 已下载`,
    detail: '重启应用后会自动完成安装。未保存的设置草稿请先保存。',
    noLink: true,
  });

  if (result.response === 1) {
    try {
      await installDownloadedUpdate();
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error);
      logLine(`[update] auto install prompt failed: ${message}`);
      setDesktopUpdateState({
        status: UPDATE_STATUS.ERROR,
        updateMode: UPDATE_MODE.AUTO,
        currentVersion: resolveDesktopVersion(),
        latestVersion: state.latestVersion || desktopUpdateState?.latestVersion || '',
        releaseUrl: state.releaseUrl || desktopUpdateState?.releaseUrl || RELEASES_PAGE_URL,
        checkedAt: new Date().toISOString(),
        message: `更新安装失败：${message}。可先保存草稿并前往下载页，或稍后重试。`,
      });
    }
  }
}

function configureElectronAutoUpdater() {
  const updater = getElectronAutoUpdater();
  if (!updater || electronAutoUpdaterConfigured) {
    return updater;
  }

  updater.autoDownload = true;
  updater.autoInstallOnAppQuit = false;
  if (isWindows && app.isPackaged) {
    const installDirectory = path.dirname(app.getPath('exe'));
    if (installDirectory) {
      updater.installDirectory = installDirectory;
      logLine(`[update] auto updater install directory set to ${updater.installDirectory}`);
    }
  }

  updater.on('checking-for-update', () => {
    setDesktopUpdateState({
      status: UPDATE_STATUS.CHECKING,
      updateMode: UPDATE_MODE.AUTO,
      currentVersion: resolveDesktopVersion(),
      message: '正在检查桌面端更新...',
    });
  });

  updater.on('update-available', (info = {}) => {
    const latestVersion = resolveUpdaterLatestVersion(info) || '最新版本';
    const nextState = buildElectronUpdaterState(UPDATE_STATUS.UPDATE_AVAILABLE, info, {
      message: `发现新版本 ${latestVersion}，正在后台下载更新...`,
    });
    setDesktopUpdateState(nextState);
    logLine(`[update] auto update available latest=${nextState.latestVersion || 'unknown'}`);
  });

  updater.on('update-not-available', (info = {}) => {
    const nextState = buildElectronUpdaterState(UPDATE_STATUS.UP_TO_DATE, info, {
      message: '当前桌面端已是最新版本。',
    });
    setDesktopUpdateState(nextState);
    logLine(`[update] auto update not available current=${nextState.currentVersion || 'unknown'}`);
  });

  updater.on('download-progress', (progress = {}) => {
    const percent = normalizeDownloadPercent(progress.percent);
    const nextState = setDesktopUpdateState({
      status: UPDATE_STATUS.DOWNLOADING,
      updateMode: UPDATE_MODE.AUTO,
      latestVersion: desktopUpdateState?.latestVersion || '',
      releaseUrl: desktopUpdateState?.releaseUrl || RELEASES_PAGE_URL,
      downloadPercent: percent,
      downloadedBytes: progress.transferred,
      totalBytes: progress.total,
      message:
        percent === null
          ? '正在下载桌面端更新...'
          : `正在下载桌面端更新（${percent.toFixed(percent % 1 === 0 ? 0 : 1)}%）...`,
    });
    logLine(`[update] download progress percent=${nextState.downloadPercent ?? 'unknown'}`);
  });

  updater.on('update-downloaded', (info = {}) => {
    const latestVersion = resolveUpdaterLatestVersion(info) || desktopUpdateState?.latestVersion || '';
    const nextState = buildElectronUpdaterState(UPDATE_STATUS.UPDATE_DOWNLOADED, info, {
      latestVersion,
      downloadPercent: 100,
      message: latestVersion
        ? `新版本 ${latestVersion} 已下载，可重启应用完成安装。`
        : '新版本已下载，可重启应用完成安装。',
    });
    setDesktopUpdateState(nextState);
    logLine(`[update] downloaded latest=${nextState.latestVersion || 'unknown'}`);
    void maybePromptInstallDownloadedUpdate(nextState);
  });

  updater.on('error', (error) => {
    const message = error instanceof Error ? error.message : String(error);
    logLine(`[update] auto updater failed: ${message}`);
    setDesktopUpdateState({
      status: UPDATE_STATUS.ERROR,
      updateMode: UPDATE_MODE.AUTO,
      currentVersion: resolveDesktopVersion(),
      latestVersion: desktopUpdateState?.latestVersion || '',
      releaseUrl: desktopUpdateState?.releaseUrl || RELEASES_PAGE_URL,
      checkedAt: new Date().toISOString(),
      message: `自动更新失败：${message}`,
    });
  });

  electronAutoUpdaterConfigured = true;
  return updater;
}

async function performElectronUpdaterCheck({ manual = false } = {}) {
  const updater = configureElectronAutoUpdater();
  if (!updater) {
    throw new Error('当前平台不支持自动安装更新。');
  }
  if (electronUpdateCheckInFlight) {
    return desktopUpdateState;
  }

  electronUpdateCheckInFlight = true;
  setDesktopUpdateState({
    status: UPDATE_STATUS.CHECKING,
    updateMode: UPDATE_MODE.AUTO,
    currentVersion: resolveDesktopVersion(),
    message: manual ? '正在检查桌面端更新...' : '正在后台检查桌面端更新...',
  });

  try {
    await updater.checkForUpdates();
    return desktopUpdateState;
  } catch (error) {
    const message = error instanceof Error ? error.message : String(error);
    logLine(`[update] auto updater check failed: ${message}`);
    const nextState = setDesktopUpdateState({
      status: manual ? UPDATE_STATUS.ERROR : UPDATE_STATUS.IDLE,
      updateMode: UPDATE_MODE.AUTO,
      currentVersion: resolveDesktopVersion(),
      checkedAt: new Date().toISOString(),
      message: manual ? `检查更新失败：${message}` : '',
    });
    return nextState;
  } finally {
    electronUpdateCheckInFlight = false;
  }
}

async function performDesktopUpdateCheck({ manual = false, notify = false } = {}) {
  if (canUseElectronAutoUpdater()) {
    return performElectronUpdaterCheck({ manual, notify });
  }

  const currentVersion = resolveDesktopVersion();
  setDesktopUpdateState({
    status: UPDATE_STATUS.CHECKING,
    currentVersion,
    message: manual ? '正在检查桌面端更新...' : '正在后台检查桌面端更新...',
  });

  try {
    const nextState = await checkForDesktopUpdates({ currentVersion });
    const resolvedState = setDesktopUpdateState(nextState);
    logLine(
      `[update] status=${resolvedState.status} current=${resolvedState.currentVersion || 'unknown'} latest=${resolvedState.latestVersion || 'unknown'}`
    );
    if (notify) {
      await maybePromptDesktopUpdate(resolvedState);
    }
    return resolvedState;
  } catch (error) {
    const message = error instanceof Error ? error.message : String(error);
    logLine(`[update] check failed: ${message}`);

    if (manual) {
      return setDesktopUpdateState({
        status: UPDATE_STATUS.ERROR,
        currentVersion,
        checkedAt: new Date().toISOString(),
        message: `检查更新失败：${message}`,
      });
    }

    return setDesktopUpdateState({
      status: UPDATE_STATUS.IDLE,
      currentVersion,
      checkedAt: new Date().toISOString(),
      message: '',
    });
  }
}

ipcMain.handle('desktop:get-update-state', () => desktopUpdateState);
ipcMain.handle('desktop:check-for-updates', () => performDesktopUpdateCheck({ manual: true }));
ipcMain.handle('desktop:install-downloaded-update', () => installDownloadedUpdate());
ipcMain.handle('desktop:open-release-page', async (_event, releaseUrl) => {
  await shell.openExternal(sanitizeReleaseUrl(releaseUrl));
  return true;
});

async function createWindow() {
  const restoreResult = isWindowsNsisInstalledApp() ? await restorePackagedRuntimeStateFromBackup() : null;
  const macMigrationResult = await migrateMacPackagedRuntimeState();
  const windowsTargetGuard =
    !isMac && app.isPackaged ? await verifyTargetDatabaseBeforeStartup(resolveAppDir()) : null;
  initLogging();
  if (macMigrationResult.migrated.length) {
    logLine(`[migration] migrated macOS runtime files from ${macMigrationResult.sourceDir} to ${macMigrationResult.targetDir}: ${macMigrationResult.migrated.join(', ')}`);
  }
  if (macMigrationResult.skipped.length) {
    logLine(`[migration] skipped existing macOS runtime files: ${macMigrationResult.skipped.join(', ')}`);
  }
  if (macMigrationResult.failed.length) {
    logLine(`[migration] failed to migrate macOS runtime files: ${macMigrationResult.failed.join(', ')}`);
  }
  const restoreFailed = Boolean(restoreResult && (restoreResult.blocked || restoreResult.failed.length));
  // Issue #179：恢复/迁移被阻断（备份缺件、库身份校验失败、复制中断、
  // 旧源损坏）时不启动可写后端，保留证据并给出恢复提示。
  const startupBlockedReasons = [
    restoreResult && restoreResult.blocked ? restoreResult.blockedReason : '',
    macMigrationResult.blocked ? macMigrationResult.blockedReason : '',
    windowsTargetGuard && windowsTargetGuard.blocked ? windowsTargetGuard.blockedReason : '',
  ].filter(Boolean);
  const startupBlockedMessage = startupBlockedReasons.join('；');
  const restoreIssueDetails = restoreResult
    ? restoreResult.failed.join('；')
    : '';
  const restoreErrorMessage = restoreFailed
    ? `上次更新安装未完成或恢复运行时文件失败，已保留备份目录 ${restoreResult.backupRoot}，请确认后手动恢复并重启应用。明细：${restoreIssueDetails}`
    : '';
  const startupRecoveryMessage = startupBlockedMessage
    ? `为保护历史数据，本次未启动应用后端：${startupBlockedMessage} 处理后重新启动应用即可重试。`
    : restoreErrorMessage;
  setDesktopUpdateState({
    status: restoreFailed ? UPDATE_STATUS.ERROR : UPDATE_STATUS.IDLE,
    currentVersion: resolveDesktopVersion(),
    updateMode: restoreFailed ? UPDATE_MODE.MANUAL : UPDATE_MODE.AUTO,
    message: startupRecoveryMessage,
  });
  const startupStartedAt = Date.now();
  const logStartup = (message) => {
    logLine(`[startup +${Date.now() - startupStartedAt}ms] ${message}`);
  };

  logStartup('createWindow started');

  mainWindow = new BrowserWindow({
    width: 1200,
    height: 800,
    minWidth: 960,
    minHeight: 640,
    backgroundColor: resolveWindowBackgroundColor(),
    webPreferences: {
      preload: path.join(__dirname, 'preload.js'),
      nodeIntegration: false,
      contextIsolation: true,
      additionalArguments: [`--dsa-desktop-version=${app.getVersion()}`],
    },
  });
  logStartup('BrowserWindow created');

  const loadingPath = path.join(__dirname, 'renderer', 'loading.html');
  const loadingPageStartedAt = Date.now();
  await mainWindow.loadFile(loadingPath);
  logStartup(`Loading page rendered in ${Date.now() - loadingPageStartedAt}ms`);

  const applyThemeBackground = () => {
    if (!mainWindow || mainWindow.isDestroyed()) {
      return;
    }
    mainWindow.setBackgroundColor(resolveWindowBackgroundColor());
  };
  nativeTheme.on('updated', applyThemeBackground);
  mainWindow.once('closed', () => {
    nativeTheme.removeListener('updated', applyThemeBackground);
  });

  const webViewStartedAt = Date.now();
  if (startupBlockedMessage) {
    logStartup(`Startup blocked before backend launch: ${startupBlockedMessage}`);
    const errorUrl = `file://${loadingPath}?error=${encodeURIComponent(startupRecoveryMessage)}`;
    await mainWindow.loadURL(errorUrl);
    return;
  }
  mainWindow.webContents.on('did-start-loading', () => {
    logStartup('WebContents did-start-loading');
  });
  mainWindow.webContents.on('dom-ready', () => {
    logStartup(`WebContents dom-ready (+${Date.now() - webViewStartedAt}ms after events attached)`);
  });
  mainWindow.webContents.on('did-finish-load', () => {
    logStartup(`WebContents did-finish-load (+${Date.now() - webViewStartedAt}ms after events attached)`);
  });
  mainWindow.webContents.on(
    'did-fail-load',
    (_event, errorCode, errorDescription, validatedURL, isMainFrame) => {
      logStartup(
        `WebContents did-fail-load code=${errorCode} mainFrame=${isMainFrame} url=${validatedURL} reason=${errorDescription}`
      );
    }
  );

  mainWindow.webContents.setWindowOpenHandler(({ url }) => {
    shell.openExternal(url);
    return { action: 'deny' };
  });

  const appDir = resolveAppDir();
  const envPath = path.join(appDir, '.env');
  ensureEnvFile(envPath);
  logStartup(`Env file ready: ${envPath}`);

  const portFindStartedAt = Date.now();
  const port = await findAvailablePort(8000, 8100);
  logStartup(`Using port ${port} (selected in ${Date.now() - portFindStartedAt}ms)`);
  logStartup(`App directory=${appDir}`);

  const dbPath = path.join(appDir, 'data', 'stock_analysis.db');
  const logDir = path.join(appDir, 'logs');

  try {
    const launchInfo = startBackend({ port, envFile: envPath, dbPath, logDir });
    logStartup(`Backend launch mode=${launchInfo.mode}`);
    logStartup(`Backend launch command=${launchInfo.command}`);
    logStartup(`Backend launch cwd=${launchInfo.cwd}`);
    logStartup('Waiting for backend health check');
  } catch (error) {
    logStartup(`Backend launch failed: ${String(error)}`);
    const errorUrl = `file://${loadingPath}?error=${encodeURIComponent(String(error))}`;
    await mainWindow.loadURL(errorUrl);
    return;
  }

  const healthUrl = `http://127.0.0.1:${port}/api/health`;
  let lastHealthProgressLogAt = 0;
  const healthProgressLogIntervalMs = 2000;

  const onHealthProgress = (event) => {
    if (!event || event.type === 'probe_start') {
      return;
    }

    if (event.type === 'ready') {
      logStartup(`Health ready in ${event.elapsedMs}ms (attempts=${event.attempts})`);
      return;
    }

    if (event.type === 'aborted' || event.type === 'total_timeout' || event.type === 'final_error') {
      const details = event.reason || event.message || '';
      logStartup(`Health ${event.type} after ${event.elapsedMs}ms (attempts=${event.attempts}) ${details}`.trim());
      return;
    }

    const now = Date.now();
    if (now - lastHealthProgressLogAt < healthProgressLogIntervalMs) {
      return;
    }

    lastHealthProgressLogAt = now;
    let detail = '';
    if (event.type === 'probe_status') {
      detail = `status=${event.statusCode}`;
    } else if (event.type === 'probe_timeout') {
      detail = `probeTimeout=${event.requestTimeoutMs}ms`;
    } else if (event.type === 'probe_error') {
      detail = `error=${event.errorCode}:${event.errorMessage}`;
    }

    logStartup(
      `Waiting for backend health... elapsed=${event.elapsedMs}ms attempts=${event.attempts}${detail ? ` ${detail}` : ''}`
    );
  };

  try {
    const healthInfo = await waitForHealth(
      healthUrl,
      60000,
      250,
      1500,
      () => {
        if (backendStartError) {
          return `backend start error: ${backendStartError.message}`;
        }
        if (!backendProcess) {
          return 'backend process is unavailable';
        }
        if (backendProcess.exitCode !== null) {
          return `backend exited with code ${backendProcess.exitCode}`;
        }
        if (backendProcess.signalCode) {
          return `backend exited by signal ${backendProcess.signalCode}`;
        }
        return null;
      },
      onHealthProgress
    );
    logStartup(`Backend ready in ${healthInfo.elapsedMs}ms (${healthInfo.attempts} probes)`);
    const mainPageStartedAt = Date.now();
    const mainPageUrl = buildMainPageUrl(port);
    await mainWindow.loadURL(mainPageUrl);
    logStartup(`Main page loadURL resolved in ${Date.now() - mainPageStartedAt}ms url=${mainPageUrl}`);
    logStartup(`Main UI loaded in ${Date.now() - startupStartedAt}ms`);
    if (!restoreFailed) {
      void performDesktopUpdateCheck({ notify: true });
    }
  } catch (error) {
    logStartup(`Startup failed while waiting for health: ${String(error)}`);
    const errorUrl = `file://${loadingPath}?error=${encodeURIComponent(String(error))}`;
    await mainWindow.loadURL(errorUrl);
  }
}

app.whenReady().then(createWindow);

app.on('activate', () => {
  if (BrowserWindow.getAllWindows().length === 0) {
    createWindow();
  }
});

app.on('window-all-closed', () => {
  void stopBackend();
  if (process.platform !== 'darwin') {
    app.quit();
  }
});

app.on('before-quit', () => {
  void stopBackend();
});

module.exports = {
  DEFAULT_REQUEST_TIMEOUT_MS,
  GITHUB_OWNER,
  GITHUB_REPO,
  LATEST_RELEASE_API_URL,
  RELEASES_PAGE_URL,
  DESKTOP_UPDATE_RUNTIME_RELATIVE_FILES,
  UPDATE_MODE,
  UPDATE_STATUS,
  buildUpdateState,
  backupPackagedRuntimeState,
  checkForDesktopUpdates,
  compareVersions,
  evaluateReleaseUpdate,
  extractReleaseMetadata,
  fetchLatestReleaseJson,
  buildMainPageUrl,
  migrateMacPackagedRuntimeState,
  runBackendDbIdentityCheck,
  runBackendDbSnapshot,
  normalizeVersionString,
  parseSemver,
  resolveAppDir,
  restorePackagedRuntimeStateFromBackup,
  sanitizeReleaseUrl,
  stopBackend,
  __getBackendProcessForTest() {
    return backendProcess;
  },
  __setBackendProcessForTest,
  __setMainWindowForTest(mainWindowRef = null) {
    mainWindow = mainWindowRef;
  },
  waitForBackendExit,
};
