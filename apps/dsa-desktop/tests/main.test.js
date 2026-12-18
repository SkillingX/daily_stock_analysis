const assert = require('node:assert/strict');
const test = require('node:test');
const Module = require('node:module');
const { EventEmitter } = require('node:events');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

// 模块加载时捕获一次真实的 Module._load：堆叠 loadMainModule 的
// after 钩子必须恢复到这个真值（FIFO 的逐次恢复会把第一层 mock
// reinstated 回全局，污染后续真实子进程测试）。
const REAL_MODULE_LOAD = Module._load;
const REAL_PLATFORM_DESCRIPTOR = Object.getOwnPropertyDescriptor(process, 'platform');
const REAL_RESOURCES_PATH_DESCRIPTOR = Object.getOwnPropertyDescriptor(process, 'resourcesPath');
const REAL_ENV_DSA_PYTHON = process.env.DSA_PYTHON;
let currentLoadOptions = null;
let patchedLoadInstalled = false;
// IPC handler 注册表跨堆叠加载共享（单 patchedLoad 闭包引用它）。
const sharedIpcMainHandlers = new Map();
const sharedIpcMain = {
  handle: (channel, handler) => {
    sharedIpcMainHandlers.set(channel, handler);
  },
};

function loadMainModule(t, options = {}) {
  sharedIpcMainHandlers.clear();
  const fakeShell = {
    openExternal: async () => true,
  };
  function defaultBrowserWindow() {
    return {
      isDestroyed: () => false,
      getAllWindows: () => [],
      setBackgroundColor: () => undefined,
      once: () => undefined,
      webContents: {
        on: () => undefined,
        send: () => undefined,
        setWindowOpenHandler: () => undefined,
      },
      loadFile: async () => undefined,
      loadURL: async () => undefined,
    };
  }
  defaultBrowserWindow.getAllWindows = () => [];
  const fakeBrowserWindow = options.browserWindow || defaultBrowserWindow;
  const fakeNativeTheme = {
    shouldUseDarkColors: false,
    on: () => undefined,
    removeListener: () => undefined,
  };

  // 单一可变 options：同 t 内堆叠 loadMainModule 只更新替换内容，
  // Module._load 只安装/恢复一次（恢复到 REAL_MODULE_LOAD）。
  currentLoadOptions = options;
  if (!patchedLoadInstalled) {
    patchedLoadInstalled = true;
    Module._load = function patchedLoad(request, parent, isMain) {
      const active = currentLoadOptions || {};
      if (request === 'electron') {
        return {
          app: {
            isPackaged: false,
            getVersion: () => '3.12.0',
            getPath: () => '/tmp/dsa-user-data',
            whenReady: () => ({ then: () => undefined }),
            on: () => undefined,
            quit: () => undefined,
            ...(active.app || {}),
          },
          BrowserWindow: active.browserWindow || defaultBrowserWindow,
          dialog: {
            showMessageBox: async () => ({ response: 0 }),
            ...(active.dialog || {}),
          },
          ipcMain: sharedIpcMain,
          shell: active.shell ?? fakeShell,
          nativeTheme: active.nativeTheme ?? fakeNativeTheme,
        };
      }
      if (request === 'http' && active.http) {
        return active.http;
      }
      if (request === 'net' && active.net) {
        return active.net;
      }
      if (request === 'child_process' && active.childProcess) {
        return active.childProcess;
      }
      if (request === 'electron-updater' && active.electronUpdater) {
        return {
          autoUpdater: active.electronUpdater,
        };
      }
      return REAL_MODULE_LOAD.call(this, request, parent, isMain);
    };
    t.after(() => {
      Module._load = REAL_MODULE_LOAD;
      patchedLoadInstalled = false;
      currentLoadOptions = null;
      if (REAL_PLATFORM_DESCRIPTOR) {
        Object.defineProperty(process, 'platform', REAL_PLATFORM_DESCRIPTOR);
      }
      if (REAL_RESOURCES_PATH_DESCRIPTOR) {
        Object.defineProperty(process, 'resourcesPath', REAL_RESOURCES_PATH_DESCRIPTOR);
      } else {
        delete process.resourcesPath;
      }
      if (REAL_ENV_DSA_PYTHON === undefined) {
        delete process.env.DSA_PYTHON;
      } else {
        process.env.DSA_PYTHON = REAL_ENV_DSA_PYTHON;
      }
      delete require.cache[require.resolve('../main.js')];
    });
  } else {
    t.after(() => {
      currentLoadOptions = null;
    });
  }

  if (options.platform) {
    Object.defineProperty(process, 'platform', { ...REAL_PLATFORM_DESCRIPTOR, value: options.platform });
  }

  if (options.resourcesPath && !('resourcesPath' in process)) {
    Object.defineProperty(process, 'resourcesPath', {
      value: options.resourcesPath,
      configurable: true,
      writable: true,
    });
  }

  const mainPath = require.resolve('../main.js');
  delete require.cache[mainPath];

  const mainModule = require('../main.js');
  mainModule.__getIpcMainHandler = (channel) => sharedIpcMainHandlers.get(channel);
  return mainModule;
}

test('parseSemver accepts stable and prerelease tags', (t) => {
  const mainModule = loadMainModule(t);

  assert.deepEqual(mainModule.parseSemver('v3.13.0-beta.2'), {
    major: 3,
    minor: 13,
    patch: 0,
    prerelease: ['beta', '2'],
  });
  assert.equal(mainModule.parseSemver('nightly-20260425'), null);
});

test('compareVersions follows semantic version ordering', (t) => {
  const mainModule = loadMainModule(t);

  assert.equal(mainModule.compareVersions('3.12.0', '3.13.0'), -1);
  assert.equal(mainModule.compareVersions('v3.13.0', '3.13.0'), 0);
  assert.equal(mainModule.compareVersions('3.13.0', '3.13.0-beta.1'), 1);
  assert.equal(mainModule.compareVersions('3.13.0-beta.2', '3.13.0-beta.10'), -1);
});

test('buildMainPageUrl includes desktop version and cache buster', (t) => {
  const mainModule = loadMainModule(t, {
    app: {
      getVersion: () => ' 3.17.1 ',
    },
  });

  assert.equal(
    mainModule.buildMainPageUrl(8123, 1234567890),
    'http://127.0.0.1:8123/?desktop_version=3.17.1&cache_bust=1234567890'
  );
});

test('extractReleaseMetadata ignores releases without semver tags', (t) => {
  const mainModule = loadMainModule(t);

  assert.equal(
    mainModule.extractReleaseMetadata({
      tag_name: 'desktop-latest',
      html_url: 'https://github.com/ZhuLinsen/daily_stock_analysis/releases/tag/desktop-latest',
    }),
    null
  );
});

test('evaluateReleaseUpdate reports update-available when release is newer', (t) => {
  const mainModule = loadMainModule(t);
  const state = mainModule.evaluateReleaseUpdate({
    currentVersion: '3.12.0',
    release: {
      tag_name: 'v3.13.0',
      html_url: 'https://github.com/ZhuLinsen/daily_stock_analysis/releases/tag/v3.13.0',
      published_at: '2026-04-25T01:00:00Z',
      name: 'v3.13.0',
    },
    checkedAt: '2026-04-25T01:02:00Z',
  });

  assert.equal(state.status, mainModule.UPDATE_STATUS.UPDATE_AVAILABLE);
  assert.equal(state.currentVersion, '3.12.0');
  assert.equal(state.latestVersion, '3.13.0');
  assert.equal(state.releaseUrl, 'https://github.com/ZhuLinsen/daily_stock_analysis/releases/tag/v3.13.0');
  assert.equal(state.checkedAt, '2026-04-25T01:02:00Z');
  assert.equal(state.publishedAt, '2026-04-25T01:00:00Z');
  assert.match(state.message, /发现新版本 3\.13\.0/);
});

test('evaluateReleaseUpdate reports up-to-date when version is current', (t) => {
  const mainModule = loadMainModule(t);
  const state = mainModule.evaluateReleaseUpdate({
    currentVersion: '3.13.0',
    release: {
      tag_name: 'v3.13.0',
      html_url: 'https://github.com/ZhuLinsen/daily_stock_analysis/releases/tag/v3.13.0',
    },
    checkedAt: '2026-04-25T01:02:00Z',
  });

  assert.equal(state.status, mainModule.UPDATE_STATUS.UP_TO_DATE);
  assert.equal(state.latestVersion, '3.13.0');
  assert.equal(state.releaseUrl, 'https://github.com/ZhuLinsen/daily_stock_analysis/releases/tag/v3.13.0');
  assert.equal(state.checkedAt, '2026-04-25T01:02:00Z');
  assert.equal(state.publishedAt, '');
});

test('evaluateReleaseUpdate reports error when current version is invalid', (t) => {
  const mainModule = loadMainModule(t);
  const state = mainModule.evaluateReleaseUpdate({
    currentVersion: 'build-20260425',
    release: {
      tag_name: 'v3.13.0',
      html_url: 'https://github.com/ZhuLinsen/daily_stock_analysis/releases/tag/v3.13.0',
    },
    checkedAt: '2026-04-25T01:02:00Z',
  });

  assert.equal(state.status, mainModule.UPDATE_STATUS.ERROR);
  assert.match(state.message, /不是有效的语义化版本/);
});

test('checkForDesktopUpdates delegates to release fetcher', async (t) => {
  const mainModule = loadMainModule(t);
  const state = await mainModule.checkForDesktopUpdates({
    currentVersion: '3.12.0',
    fetchLatestRelease: async () => ({
      tag_name: 'v3.13.0',
      html_url: '',
    }),
  });

  assert.equal(state.status, mainModule.UPDATE_STATUS.UPDATE_AVAILABLE);
  assert.equal(state.releaseUrl, mainModule.RELEASES_PAGE_URL);
});

test('sanitizeReleaseUrl falls back for non-release links', (t) => {
  const mainModule = loadMainModule(t);

  assert.equal(
    mainModule.sanitizeReleaseUrl('https://example.com/not-allowed'),
    mainModule.RELEASES_PAGE_URL
  );
  assert.equal(
    mainModule.sanitizeReleaseUrl(
      `https://github.com/${mainModule.GITHUB_OWNER}/${mainModule.GITHUB_REPO}/releases/tag/v3.13.0`
    ),
    `https://github.com/${mainModule.GITHUB_OWNER}/${mainModule.GITHUB_REPO}/releases/tag/v3.13.0`
  );
});

test('fetchLatestReleaseJson rejects when response stream errors', async (t) => {
  const mainModule = loadMainModule(t);
  const response = new EventEmitter();
  response.statusCode = 200;
  response.complete = false;
  let destroyed = false;

  const request = () => {
    const req = new EventEmitter();
    req.destroyed = false;
    req.setTimeout = () => undefined;
    req.destroy = () => {
      destroyed = true;
      req.destroyed = true;
    };
    req.end = () => {
      process.nextTick(() => {
        request.onResponse(response);
        response.emit('error', new Error('stream failed'));
      });
    };
    return req;
  };
  request.onResponse = () => undefined;

  const pending = mainModule.fetchLatestReleaseJson({
    request: (_url, _options, onResponse) => {
      request.onResponse = onResponse;
      return request();
    },
  });

  await assert.rejects(pending, /stream failed/);
  assert.equal(destroyed, true);
});

test('auto download prompt falls back to error when install path fails', async (t) => {
  const updaterEvents = {};
  const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'dsa desktop updater '));
  const exeDir = path.join(tempRoot, 'app');
  const userDataDir = path.join(tempRoot, 'userData');
  const exePath = path.join(exeDir, 'Daily Stock Analysis.exe');
  const uninstallPath = path.join(exeDir, 'Uninstall Daily Stock Analysis.exe');
  const envFile = path.join(exeDir, '.env');
  const backupRoot = path.join(userDataDir, '.dsa-desktop-update-backup');
  const originalRemove = fs.rmSync;
  let quitAndInstallArgs = null;
  const fakeUpdater = {
    autoDownload: true,
    autoInstallOnAppQuit: false,
    on: (event, handler) => {
      updaterEvents[event] = handler;
    },
    checkForUpdates: async () => {
      if (typeof updaterEvents['update-downloaded'] === 'function') {
        await updaterEvents['update-downloaded']({
          version: 'v3.13.0',
          releaseDate: '2026-04-25T01:00:00Z',
          releaseName: 'v3.13.0',
        });
      }
    },
    quitAndInstall: (...args) => {
      quitAndInstallArgs = args;
      throw new Error('安装进程启动失败');
    },
  };

  const mainModule = loadMainModule(t, {
    dialog: {
      showMessageBox: async () => ({ response: 1 }),
    },
    electronUpdater: fakeUpdater,
    platform: 'win32',
    app: {
      isPackaged: true,
      getPath: (name) => {
        if (name === 'exe') {
          return exePath;
        }
        return userDataDir;
      },
    },
  });

  fs.mkdirSync(exeDir, { recursive: true });
  fs.mkdirSync(userDataDir, { recursive: true });
  fs.writeFileSync(envFile, 'RUN_MODE=desktop\n');
  fs.writeFileSync(uninstallPath, '');

  mainModule.__setMainWindowForTest({
    isDestroyed: () => false,
    webContents: {
      send: () => undefined,
    },
  });

  await mainModule.__getIpcMainHandler('desktop:check-for-updates')();
  let state = await mainModule.__getIpcMainHandler('desktop:get-update-state')();
  for (let idx = 0; idx < 12 && state.status !== mainModule.UPDATE_STATUS.ERROR; idx += 1) {
    await new Promise((resolve) => {
      setTimeout(resolve, 30);
    });
    state = await mainModule.__getIpcMainHandler('desktop:get-update-state')();
  }

  assert.equal(state.status, mainModule.UPDATE_STATUS.ERROR);
  assert.match(state.message, /更新安装失败/);
  assert.equal(state.updateMode, mainModule.UPDATE_MODE.AUTO);
  assert.deepEqual(quitAndInstallArgs, [true, true]);
  assert.equal(fakeUpdater.installDirectory, exeDir);
  // v3：安装失败保留既有 archive 与可选资产，不再清根；
  // 可选资产的清单留在 update root 供下次消费。
  // v3：备份发布在持久 archive 根（单源 manifest，含声明的 .env）。
  assert.equal(fs.existsSync(path.join(userDataDir, '.dsa-desktop-db-archive', 'in-app-update', 'runtime-state.json')), true);
  assert.equal(fs.existsSync(path.join(userDataDir, '.dsa-desktop-db-archive', 'in-app-update', '.env')), true);

  t.after(() => {
    originalRemove(tempRoot, { recursive: true, force: true });
  });
});

test('auto update backup copies AlphaSift hotspot detail directories recursively', async (t) => {
  const updaterEvents = {};
  const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'dsa desktop updater details '));
  const exeDir = path.join(tempRoot, 'app');
  const userDataDir = path.join(tempRoot, 'userData');
  const exePath = path.join(exeDir, 'Daily Stock Analysis.exe');
  const uninstallPath = path.join(exeDir, 'Uninstall Daily Stock Analysis.exe');
  const detailRelativePath = path.join('data', 'alphasift', 'hotspot_details');
  const detailFileRelativePath = path.join(detailRelativePath, 'ai-compute.json');
  const detailFile = path.join(exeDir, detailFileRelativePath);
  const backupRoot = path.join(userDataDir, '.dsa-desktop-update-backup');
  let quitAndInstallArgs = null;
  const fakeUpdater = {
    autoDownload: true,
    autoInstallOnAppQuit: false,
    on: (event, handler) => {
      updaterEvents[event] = handler;
    },
    checkForUpdates: async () => {
      if (typeof updaterEvents['update-downloaded'] === 'function') {
        updaterEvents['update-downloaded']({
          version: 'v3.13.0',
          releaseDate: '2026-04-25T01:00:00Z',
          releaseName: 'v3.13.0',
        });
      }
    },
    quitAndInstall: (...args) => {
      quitAndInstallArgs = args;
    },
  };

  const mainModule = loadMainModule(t, {
    dialog: {
      showMessageBox: async () => ({ response: 1 }),
    },
    electronUpdater: fakeUpdater,
    platform: 'win32',
    app: {
      isPackaged: true,
      getPath: (name) => {
        if (name === 'exe') {
          return exePath;
        }
        return userDataDir;
      },
    },
  });

  fs.mkdirSync(path.dirname(detailFile), { recursive: true });
  fs.mkdirSync(userDataDir, { recursive: true });
  fs.writeFileSync(uninstallPath, '');
  fs.writeFileSync(detailFile, '{"topic":"AI算力"}\n', 'utf-8');

  mainModule.__setMainWindowForTest({
    isDestroyed: () => false,
    webContents: {
      send: () => undefined,
    },
  });

  await mainModule.__getIpcMainHandler('desktop:check-for-updates')();
  for (let idx = 0; idx < 12 && !quitAndInstallArgs; idx += 1) {
    await new Promise((resolve) => {
      setTimeout(resolve, 30);
    });
  }

  assert.deepEqual(quitAndInstallArgs, [true, true]);
  const archivedDetail = path.join(userDataDir, '.dsa-desktop-db-archive', 'in-app-update', detailFileRelativePath);
  assert.equal(fs.readFileSync(archivedDetail, 'utf-8'), '{"topic":"AI算力"}\n');
  assert.ok(JSON.parse(fs.readFileSync(path.join(userDataDir, '.dsa-desktop-db-archive', 'in-app-update', 'runtime-state.json'), 'utf-8')).files.includes(detailRelativePath));

  t.after(() => {
    fs.rmSync(tempRoot, { recursive: true, force: true });
  });
});

test('desktop update backup list includes WAL and SHM artifacts', (t) => {
  const mainModule = loadMainModule(t);
  const files = mainModule.DESKTOP_UPDATE_RUNTIME_RELATIVE_FILES || [];
  assert.equal(Array.isArray(files), true);
  assert.ok(files.includes(path.join('data', 'stock_analysis.db')));
  assert.ok(files.includes(path.join('data', 'stock_analysis.db-wal')));
  assert.ok(files.includes(path.join('data', 'stock_analysis.db-shm')));
  assert.ok(files.includes(path.join('logs', 'desktop.log')));
});

test('desktop update backup list preserves AlphaSift caches', (t) => {
  const mainModule = loadMainModule(t);
  const files = mainModule.DESKTOP_UPDATE_RUNTIME_RELATIVE_FILES || [];
  assert.ok(files.includes(path.join('data', 'alphasift', 'hotspots.json')));
  assert.ok(files.includes(path.join('data', 'alphasift', 'hotspot.history.jsonl')));
  assert.ok(files.includes(path.join('data', 'alphasift', 'hotspot_details')));
  assert.ok(files.includes(path.join('data', 'alphasift', 'snapshot.last_good.json')));
});

test('desktop update backup and restore preserve AlphaSift detail directories recursively', async (t) => {
  const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'dsa-desktop-dir-backup-'));
  const appDir = path.join(tempRoot, 'app');
  const userDataDir = path.join(tempRoot, 'userData');
  const backupRoot = path.join(userDataDir, '.dsa-desktop-update-backup');
  const detailRelativePath = path.join('data', 'alphasift', 'hotspot_details');
  const topicDetailPath = path.join(appDir, detailRelativePath, 'AI算力', 'detail.json');
  const nestedDetailPath = path.join(appDir, detailRelativePath, 'AI算力', 'events', 'latest.json');
  let currentVersion = '3.12.0';

  fs.mkdirSync(path.dirname(nestedDetailPath), { recursive: true });
  fs.mkdirSync(userDataDir, { recursive: true });
  fs.writeFileSync(path.join(appDir, 'Uninstall Daily Stock Analysis.exe'), '');
  fs.writeFileSync(topicDetailPath, '{"topic":"AI算力"}\n', 'utf-8');
  fs.writeFileSync(nestedDetailPath, '{"events":1}\n', 'utf-8');

  const mainModule = loadMainModule(t, {
    platform: 'win32',
    app: {
      isPackaged: true,
      getPath: (name) => {
        if (name === 'exe') {
          return path.join(appDir, 'Daily Stock Analysis.exe');
        }
        return userDataDir;
      },
      getVersion: () => currentVersion,
    },
  });

  t.after(() => {
    fs.rmSync(tempRoot, { recursive: true, force: true });
  });

  mainModule.backupPackagedRuntimeState();
  const archiveDetailPath = path.join(userDataDir, '.dsa-desktop-db-archive', 'in-app-update', detailRelativePath, 'AI算力', 'detail.json');
  assert.equal(fs.readFileSync(archiveDetailPath, 'utf-8'), '{"topic":"AI算力"}\n');
  assert.equal(fs.readFileSync(path.join(userDataDir, '.dsa-desktop-db-archive', 'in-app-update', detailRelativePath, 'AI算力', 'events', 'latest.json'), 'utf-8'), '{"events":1}\n');
  assert.ok(
    JSON.parse(fs.readFileSync(path.join(userDataDir, '.dsa-desktop-db-archive', 'in-app-update', 'runtime-state.json'), 'utf-8')).files.includes(detailRelativePath)
  );

  fs.rmSync(path.join(appDir, detailRelativePath), { recursive: true, force: true });
  currentVersion = '3.13.0';
  const restoreResult = await mainModule.restorePackagedRuntimeStateFromBackup();

  // archive-only 恢复（marker 丢失的 in-app-update 场景同路径）。
  assert.deepEqual(restoreResult.failed, []);
  assert.ok(restoreResult.restored.includes(detailRelativePath));
  assert.equal(fs.readFileSync(topicDetailPath, 'utf-8'), '{"topic":"AI算力"}\n');
  assert.equal(fs.readFileSync(nestedDetailPath, 'utf-8'), '{"events":1}\n');
  // 消费后 archive 本体保留（独立 consumed 标记解除活动意图）。
  assert.equal(fs.existsSync(path.join(userDataDir, '.dsa-desktop-db-archive', 'in-app-update', 'runtime-state.json.consumed')), true);
  assert.equal(
    fs.readFileSync(path.join(userDataDir, '.dsa-desktop-db-archive', 'in-app-update', 'runtime-state.json'), 'utf-8').includes(detailRelativePath),
    true
  );
});

function createFakeIdentityChild({ exitCode = 0, reportPayload = null, delayMs = 0, killProcess = false }) {
  const child = new EventEmitter();
  child.pid = 42424;
  child.exitCode = null;
  child.signalCode = null;
  child.stdout = new EventEmitter();
  child.stderr = new EventEmitter();
  child.killed = false;
  child.kill = () => {
    child.killed = true;
    return true;
  };
  const writeReport = (reportPath) => {
    if (typeof reportPath !== 'string' || !reportPath || reportPayload === null) {
      return;
    }
    const payload = typeof reportPayload === 'string' ? reportPayload : JSON.stringify(reportPayload);
    fs.mkdirSync(path.dirname(reportPath), { recursive: true });
    fs.writeFileSync(reportPath, payload, 'utf-8');
  };
  child.__complete = (spawnArgs) => {
    if (delayMs > 0) {
      setTimeout(() => {
        if (killProcess && !child.killed) {
          return;
        }
        writeReport(spawnArgs[spawnArgs.indexOf('--desktop-db-identity-report') + 1]);
        child.exitCode = exitCode;
        child.emit('exit', exitCode, null);
      }, delayMs);
      return;
    }
    writeReport(spawnArgs[spawnArgs.indexOf('--desktop-db-identity-report') + 1]);
    child.exitCode = exitCode;
    child.emit('exit', exitCode, null);
  };
  return child;
}

function createIdentityChildSpawner(child, calls) {
  return (command, args) => {
    calls.push({ command, args });
    const spawnArgs = Array.isArray(args) ? args : [];
    process.nextTick(() => child.__complete(spawnArgs));
    return child;
  };
}

// 按库路径返回身份结果的 mock backend spawner（模拟 bundled backend 行为）。
// pathResults: Map<dbPath, {ok: boolean, reason?: string, count?: number}>
function createIdentitySpawnerForPaths(pathResults) {
  const calls = [];
  const spawner = (command, args) => {
    const spawnArgs = Array.isArray(args) ? args : [];
    const dbPath = spawnArgs[spawnArgs.indexOf('--desktop-db-identity-check') + 1];
    const reportPath = spawnArgs[spawnArgs.indexOf('--desktop-db-identity-report') + 1];
    const configured = pathResults.get(dbPath) || { ok: true };
    calls.push({ command, args: spawnArgs });
    const child = new EventEmitter();
    child.pid = 11111;
    child.killed = false;
    child.kill = () => {
      child.killed = true;
      return true;
    };
    process.nextTick(() => {
      if (configured.ok) {
        fs.mkdirSync(path.dirname(reportPath), { recursive: true });
        fs.writeFileSync(
          reportPath,
          JSON.stringify({
            database_path: dbPath,
            valid: true,
            reason: 'ok',
            analysis_history_count: configured.count ?? 1,
            identity_digest: `digest-${dbPath}`,
          }),
          'utf-8'
        );
        child.exitCode = 0;
      } else {
        child.exitCode = 1;
      }
      child.emit('exit', child.exitCode, null);
    });
    return child;
  };
  spawner.__calls = calls;
  return spawner;
}

// 同时支持 identity 与 snapshot 请求的 mock backend：snapshot 成功时
// 在输出路径写出逻辑快照字节（模拟 backend 的 Connection.backup 产物）。
function createGuardSpawner({ identity = new Map(), snapshot = new Map(), snapshotFailAll = false } = {}) {
  const calls = [];
  const logicalSnapshotBytes = Buffer.concat([
    Buffer.from('SQLite format 3\0', 'latin1'),
    Buffer.from('logical-snapshot-bytes'),
  ]);
  const spawner = (command, args) => {
    const spawnArgs = Array.isArray(args) ? args : [];
    calls.push({ command, args: spawnArgs });
    const reportPath = spawnArgs[spawnArgs.indexOf('--desktop-db-identity-report') + 1];
    const isSnapshot = spawnArgs.includes('--desktop-db-snapshot');
    const requestPath = isSnapshot
      ? spawnArgs[spawnArgs.indexOf('--desktop-db-snapshot') + 1]
      : spawnArgs[spawnArgs.indexOf('--desktop-db-identity-check') + 1];
    const configured = isSnapshot ? snapshot.get(requestPath) : identity.get(requestPath);
    // legacy 恢复的 guard 读走一次性工作副本路径（原始目录不动），
    // snapshotFailAll 对全部 snapshot 请求失败以模拟快照侧故障。
    const ok =
      isSnapshot && snapshotFailAll
        ? false
        : configured === undefined
          ? true
          : configured.ok;
    const child = new EventEmitter();
    child.pid = 11111;
    child.killed = false;
    child.kill = () => {
      child.killed = true;
      return true;
    };
    process.nextTick(() => {
      if (ok) {
        fs.mkdirSync(path.dirname(reportPath), { recursive: true });
        if (isSnapshot) {
          const outputPath = spawnArgs[spawnArgs.indexOf('--desktop-db-snapshot-output') + 1];
          fs.mkdirSync(path.dirname(outputPath), { recursive: true });
          fs.writeFileSync(outputPath, logicalSnapshotBytes);
        }
        fs.writeFileSync(
          reportPath,
          JSON.stringify({
            database_path: isSnapshot ? spawnArgs[spawnArgs.indexOf('--desktop-db-snapshot-output') + 1] : requestPath,
            valid: true,
            reason: 'ok',
            analysis_history_count: (configured && configured.count) ?? 2,
            identity_digest: (configured && configured.digest) ?? `digest-${requestPath}`,
          }),
          'utf-8'
        );
        child.exitCode = 0;
      } else {
        child.exitCode = 1;
      }
      child.emit('exit', child.exitCode, null);
    });
    return child;
  };
  spawner.__calls = calls;
  spawner.__logicalSnapshotBytes = logicalSnapshotBytes;
  return spawner;
}

// 构造以 SQLite magic 开头的库占位文件（身份由 mock backend 决定，
// 本测试断言文件组的复制/跳过/隔离行为与 blocked 决策）。
function writeFakeSqliteDatabase(dir, marker) {
  fs.mkdirSync(dir, { recursive: true });
  const dbPath = path.join(dir, 'stock_analysis.db');
  fs.writeFileSync(
    dbPath,
    Buffer.concat([Buffer.from('SQLite format 3\0', 'latin1'), Buffer.from(marker, 'utf8')])
  );
  return dbPath;
}

function fileBytes(filePath) {
  return fs.readFileSync(filePath);
}

// 在测试临时目录构造假 packaged resources（含 bundled backend 入口），
// 供身份校验 runner 的 existsSync 检查通过（实际 spawn 走 mock）。
function createFakePackagedResources(tempRoot, { windows = false } = {}) {
  const resourcesPath = path.join(tempRoot, 'resources');
  const backendDir = path.join(resourcesPath, 'backend', 'stock_analysis');
  fs.mkdirSync(backendDir, { recursive: true });
  fs.writeFileSync(path.join(backendDir, windows ? 'stock_analysis.exe' : 'stock_analysis'), '');
  return resourcesPath;
}

test('runBackendDbSnapshot writes a validated logical snapshot to the output path', async (t) => {
  const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'dsa-snapshot-runner-'));
  const sourcePath = path.join(tempRoot, 'source.db');
  const outputPath = path.join(tempRoot, 'out', 'stock_analysis.db');
  const calls = [];
  const snapshotDbBytes = Buffer.concat([Buffer.from('SQLite format 3\0', 'latin1'), Buffer.from('logical-snapshot')]);
  const child = new EventEmitter();
  child.pid = 55555;
  child.killed = false;
  child.kill = () => true;
  const spawner = (command, args) => {
    const spawnArgs = Array.isArray(args) ? args : [];
    calls.push({ command, args: spawnArgs });
    process.nextTick(() => {
      const outputIndex = spawnArgs.indexOf('--desktop-db-snapshot-output');
      const outputPath = spawnArgs[outputIndex + 1];
      fs.mkdirSync(path.dirname(outputPath), { recursive: true });
      fs.writeFileSync(outputPath, snapshotDbBytes);
      const reportPath = spawnArgs[spawnArgs.indexOf('--desktop-db-identity-report') + 1];
      fs.mkdirSync(path.dirname(reportPath), { recursive: true });
      fs.writeFileSync(
        reportPath,
        JSON.stringify({
          database_path: outputPath,
          valid: true,
          reason: 'ok',
          analysis_history_count: 2,
          identity_digest: 'snapshot-digest',
        }),
        'utf-8'
      );
      child.exitCode = 0;
      child.emit('exit', 0, null);
    });
    return child;
  };
  const mainModule = loadMainModule(t, {
    platform: 'darwin',
    childProcess: { spawn: spawner },
    app: { isPackaged: false, getPath: () => '/tmp/dsa-user-data' },
  });

  const result = await mainModule.runBackendDbSnapshot(sourcePath, outputPath);
  assert.equal(result.ok, true);
  assert.ok(fileBytes(outputPath).equals(snapshotDbBytes));
  assert.ok(calls[0].args.includes('--desktop-db-snapshot'));
  assert.ok(calls[0].args.includes(sourcePath));
  assert.ok(calls[0].args.includes('--desktop-db-snapshot-output'));
  t.after(() => {
    fs.rmSync(tempRoot, { recursive: true, force: true });
  });
});

test('runBackendDbSnapshot rejects when the backend fails or produces no output', async (t) => {
  const failingChild = new EventEmitter();
  failingChild.pid = 66666;
  failingChild.killed = false;
  failingChild.kill = () => true;
  const failingSpawner = () => {
    process.nextTick(() => {
      failingChild.exitCode = 1;
      failingChild.emit('exit', 1, null);
    });
    return failingChild;
  };
  const mainModule = loadMainModule(t, {
    platform: 'darwin',
    childProcess: { spawn: failingSpawner },
    app: { isPackaged: false, getPath: () => '/tmp/dsa-user-data' },
  });
  const failed = await mainModule.runBackendDbSnapshot('/src/stock_analysis.db', path.join(os.tmpdir(), 'dsa-snapshot-fail-out.db'));
  assert.equal(failed.ok, false);

  const noOutputChild = new EventEmitter();
  noOutputChild.pid = 77777;
  noOutputChild.killed = false;
  noOutputChild.kill = () => true;
  const noOutputSpawner = (command, args) => {
    const spawnArgs = Array.isArray(args) ? args : [];
    process.nextTick(() => {
      const reportPath = spawnArgs[spawnArgs.indexOf('--desktop-db-identity-report') + 1];
      fs.mkdirSync(path.dirname(reportPath), { recursive: true });
      fs.writeFileSync(
        reportPath,
        JSON.stringify({ database_path: 'x', valid: true, reason: 'ok', analysis_history_count: 1, identity_digest: 'd' }),
        'utf-8'
      );
      noOutputChild.exitCode = 0;
      noOutputChild.emit('exit', 0, null);
    });
    return noOutputChild;
  };
  const noOutputModule = loadMainModule(t, {
    platform: 'darwin',
    childProcess: { spawn: noOutputSpawner },
    app: { isPackaged: false, getPath: () => '/tmp/dsa-user-data' },
  });
  const noOutput = await noOutputModule.runBackendDbSnapshot('/src/stock_analysis.db', path.join(os.tmpdir(), 'dsa-snapshot-noout-out.db'));
  assert.equal(noOutput.ok, false);
  assert.match(noOutput.reason, /snapshot/i);
});

test('runBackendDbIdentityCheck returns report for a valid database', async (t) => {
  const calls = [];
  const child = createFakeIdentityChild({
    exitCode: 0,
    reportPayload: { database_path: '/db/stock_analysis.db', valid: true, reason: 'ok', analysis_history_count: 2, query_ids: ['a', 'b'] },
  });
  const mainModule = loadMainModule(t, {
    platform: 'darwin',
    childProcess: { spawn: createIdentityChildSpawner(child, calls) },
  });

  const result = await mainModule.runBackendDbIdentityCheck('/db/stock_analysis.db');
  assert.equal(result.ok, true);
  assert.equal(result.report.analysis_history_count, 2);
  assert.equal(result.report.query_ids.length, 2);
  assert.equal(calls.length, 1);
  const spawnArgs = calls[0].args;
  assert.ok(spawnArgs.includes('--desktop-db-identity-check'));
  assert.ok(spawnArgs.includes('/db/stock_analysis.db'));
  assert.ok(spawnArgs.includes('--desktop-db-identity-report'));
});

test('runBackendDbIdentityCheck rejects when backend reports invalid database', async (t) => {
  const child = createFakeIdentityChild({
    exitCode: 1,
    reportPayload: { database_path: '/db/stock_analysis.db', valid: false, reason: 'not-sqlite', analysis_history_count: -1, query_ids: [] },
  });
  const mainModule = loadMainModule(t, {
    platform: 'darwin',
    childProcess: { spawn: createIdentityChildSpawner(child, []) },
  });

  const result = await mainModule.runBackendDbIdentityCheck('/db/stock_analysis.db');
  assert.equal(result.ok, false);
  assert.match(result.reason, /not-sqlite/);
});

test('runBackendDbIdentityCheck rejects on spawn failure or malformed report', async (t) => {
  const failingChild = new EventEmitter();
  failingChild.pid = 1;
  const spawnErrorSpawner = () => {
    process.nextTick(() => failingChild.emit('error', new Error('spawn ENOENT')));
    return failingChild;
  };
  const mainModule = loadMainModule(t, {
    platform: 'darwin',
    childProcess: { spawn: spawnErrorSpawner },
  });
  const spawnFailure = await mainModule.runBackendDbIdentityCheck('/db/stock_analysis.db');
  assert.equal(spawnFailure.ok, false);

  const malformedChild = createFakeIdentityChild({ exitCode: 0, reportPayload: 'not-json' });
  const malformedModule = loadMainModule(t, {
    platform: 'darwin',
    childProcess: { spawn: createIdentityChildSpawner(malformedChild, []) },
  });
  const malformedResult = await malformedModule.runBackendDbIdentityCheck('/db/stock_analysis.db');
  assert.equal(malformedResult.ok, false);
  assert.match(malformedResult.reason, /identity report/i);
});

test('runBackendDbIdentityCheck times out and rejects instead of waiting forever', async (t) => {
  const child = createFakeIdentityChild({ exitCode: 0, reportPayload: { valid: true }, delayMs: 500 });
  const calls = [];
  const mainModule = loadMainModule(t, {
    platform: 'darwin',
    childProcess: { spawn: createIdentityChildSpawner(child, calls) },
  });

  const result = await mainModule.runBackendDbIdentityCheck('/db/stock_analysis.db', { timeoutMs: 20 });
  assert.equal(result.ok, false);
  assert.match(result.reason, /timed out|timeout/i);
  assert.equal(child.killed, true);
});

test('macOS packaged runtime state uses userData and migrates old app bundle files', async (t) => {
  const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'dsa-desktop-macos-migrate-'));
  const oldAppDir = path.join(tempRoot, 'Daily Stock Analysis.app', 'Contents', 'MacOS');
  const userDataDir = path.join(tempRoot, 'userData');
  const exePath = path.join(oldAppDir, 'Daily Stock Analysis');
  const oldDbPath = writeFakeSqliteDatabase(path.join(oldAppDir, 'data'), 'old-source');
  const oldWalPath = `${oldDbPath}-wal`;
  fs.writeFileSync(oldWalPath, 'old-wal-bytes');
  const oldDbBytes = fileBytes(oldDbPath);
  const oldWalBytes = fs.readFileSync(oldWalPath);
  const oldLogPath = path.join(oldAppDir, 'logs', 'desktop.log');
  const oldHotspotDetailPath = path.join(oldAppDir, 'data', 'alphasift', 'hotspot_details', 'AI算力', 'detail.json');

  fs.mkdirSync(path.dirname(oldLogPath), { recursive: true });
  fs.mkdirSync(path.dirname(oldHotspotDetailPath), { recursive: true });
  fs.mkdirSync(userDataDir, { recursive: true });
  fs.writeFileSync(exePath, '');
  fs.writeFileSync(path.join(oldAppDir, '.env'), 'OPENAI_API_KEY=old-key\n', 'utf-8');
  fs.writeFileSync(oldLogPath, 'old-log\n', 'utf-8');
  fs.writeFileSync(oldHotspotDetailPath, '{"topic":"AI算力"}\n', 'utf-8');

  const guardSpawner = createGuardSpawner();
  const resourcesPath = createFakePackagedResources(tempRoot);
  const mainModule = loadMainModule(t, {
    platform: 'darwin',
    childProcess: { spawn: guardSpawner },
    resourcesPath,
    app: {
      isPackaged: true,
      getPath: (name) => {
        if (name === 'exe') {
          return exePath;
        }
        return userDataDir;
      },
    },
  });

  t.after(() => {
    fs.rmSync(tempRoot, { recursive: true, force: true });
  });

  const migrationResult = await mainModule.migrateMacPackagedRuntimeState();
  assert.equal(mainModule.resolveAppDir(), userDataDir);
  assert.equal(migrationResult.blocked, false);
  assert.deepEqual(migrationResult.failed, []);
  // 库组以逻辑快照单文件落位，不再逐文件物理复制。
  assert.deepEqual(
    [...migrationResult.migrated].sort(),
    [
      '.env',
      path.join('data', 'stock_analysis.db'),
      path.join('data', 'alphasift', 'hotspot_details'),
      path.join('logs', 'desktop.log'),
    ].sort()
  );
  const targetDbPath = path.join(userDataDir, 'data', 'stock_analysis.db');
  assert.ok(fileBytes(targetDbPath).equals(guardSpawner.__logicalSnapshotBytes));
  assert.equal(fs.existsSync(`${targetDbPath}-wal`), false);
  assert.equal(
    fs.readFileSync(path.join(userDataDir, 'data', 'alphasift', 'hotspot_details', 'AI算力', 'detail.json'), 'utf-8'),
    '{"topic":"AI算力"}\n'
  );
  assert.equal(fs.readFileSync(path.join(userDataDir, 'logs', 'desktop.log'), 'utf-8'), 'old-log\n');
  // 源库目录改名归档，避免每次重启重复迁移。
  assert.equal(fs.existsSync(path.join(oldAppDir, 'data')), false);
  // 逻辑快照直接对包内源库（只读）产出；迁移前的源字节快照与
  // rename 归档目录中的原文件一致，源未被改动。
  const snapshotCall = guardSpawner.__calls.find(({ args }) => args.includes('--desktop-db-snapshot'));
  assert.ok(snapshotCall.args.includes('--desktop-db-snapshot-output'));
  assert.equal(snapshotCall.args[snapshotCall.args.indexOf('--desktop-db-snapshot') + 1], oldDbPath);
  const renamedDataDir = fs
    .readdirSync(oldAppDir)
    .filter((name) => name.startsWith('data.pre-migration-'))
    .map((name) => path.join(oldAppDir, name))[0];
  assert.ok(renamedDataDir);
  assert.ok(fileBytes(path.join(renamedDataDir, 'stock_analysis.db')).equals(oldDbBytes));
  assert.ok(fileBytes(path.join(renamedDataDir, 'stock_analysis.db-wal')).equals(oldWalBytes));
});

test('macOS runtime migration does not overwrite existing userData files', async (t) => {
  const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'dsa-desktop-macos-skip-'));
  const oldAppDir = path.join(tempRoot, 'Daily Stock Analysis.app', 'Contents', 'MacOS');
  const userDataDir = path.join(tempRoot, 'userData');
  const exePath = path.join(oldAppDir, 'Daily Stock Analysis');

  fs.mkdirSync(oldAppDir, { recursive: true });
  fs.mkdirSync(userDataDir, { recursive: true });
  fs.writeFileSync(exePath, '');
  fs.writeFileSync(path.join(oldAppDir, '.env'), 'OPENAI_API_KEY=old-key\n', 'utf-8');
  fs.writeFileSync(path.join(userDataDir, '.env'), 'OPENAI_API_KEY=new-key\n', 'utf-8');

  const identitySpawner = createGuardSpawner();
  const mainModule = loadMainModule(t, {
    platform: 'darwin',
    childProcess: { spawn: identitySpawner },
    app: {
      isPackaged: true,
      getPath: (name) => {
        if (name === 'exe') {
          return exePath;
        }
        return userDataDir;
      },
    },
  });

  t.after(() => {
    fs.rmSync(tempRoot, { recursive: true, force: true });
  });

  const migrationResult = await mainModule.migrateMacPackagedRuntimeState();
  assert.deepEqual(migrationResult.migrated, []);
  assert.deepEqual(migrationResult.failed, []);
  assert.deepEqual(migrationResult.skipped, ['.env']);
  assert.equal(fs.readFileSync(path.join(userDataDir, '.env'), 'utf-8'), 'OPENAI_API_KEY=new-key\n');
  assert.equal(identitySpawner.__calls.length, 0);
});

test('macOS migration keeps a valid destination database and skips the legacy group without touching it', async (t) => {
  const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'dsa-desktop-macos-dest-'));
  const oldAppDir = path.join(tempRoot, 'Daily Stock Analysis.app', 'Contents', 'MacOS');
  const userDataDir = path.join(tempRoot, 'userData');
  const exePath = path.join(oldAppDir, 'Daily Stock Analysis');
  writeFakeSqliteDatabase(path.join(oldAppDir, 'data'), 'old-source');
  fs.writeFileSync(path.join(oldAppDir, 'data', 'stock_analysis.db-wal'), 'old-source-wal-bytes');
  const targetDbPath = writeFakeSqliteDatabase(path.join(userDataDir, 'data'), 'already-installed');
  const targetDbBytes = fileBytes(targetDbPath);

  const guardSpawner = createGuardSpawner();
  const resourcesPath = createFakePackagedResources(tempRoot);
  const mainModule = loadMainModule(t, {
    platform: 'darwin',
    childProcess: { spawn: guardSpawner },
    resourcesPath,
    app: {
      isPackaged: true,
      getPath: (name) => {
        if (name === 'exe') {
          return exePath;
        }
        return userDataDir;
      },
    },
  });
  t.after(() => {
    fs.rmSync(tempRoot, { recursive: true, force: true });
  });

  const migrationResult = await mainModule.migrateMacPackagedRuntimeState();
  assert.equal(migrationResult.blocked, false);
  // 目标库优先：字节不变，源 WAL 不会出现在目标目录。
  assert.ok(fileBytes(targetDbPath).equals(targetDbBytes));
  assert.equal(fs.existsSync(`${targetDbPath}-wal`), false);
  assert.ok(migrationResult.skipped.includes(path.join('data', 'stock_analysis.db')));
  // 只对目标库做身份校验；源组不触发逻辑快照。
  assert.equal(guardSpawner.__calls.filter(({ args }) => args.includes('--desktop-db-identity-check')).length, 1);
  assert.equal(guardSpawner.__calls.some(({ args }) => args.includes('--desktop-db-snapshot')), false);
  // 源库目录改名归档，原数据仍完整保留。
  assert.equal(fs.existsSync(path.join(oldAppDir, 'data')), false);
  assert.ok(fs.readdirSync(oldAppDir).some((name) => name.startsWith('data.pre-migration-')));
});

test('macOS migration quarantines an orphan WAL and restores via logical snapshot', async (t) => {
  const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'dsa-desktop-macos-orphan-'));
  const oldAppDir = path.join(tempRoot, 'Daily Stock Analysis.app', 'Contents', 'MacOS');
  const userDataDir = path.join(tempRoot, 'userData');
  const exePath = path.join(oldAppDir, 'Daily Stock Analysis');
  const sourceDbPath = writeFakeSqliteDatabase(path.join(oldAppDir, 'data'), 'old-source');
  const sourceWalBytes = Buffer.from('old-source-wal-bytes', 'utf8');
  fs.writeFileSync(`${sourceDbPath}-wal`, sourceWalBytes);
  const targetDataDir = path.join(userDataDir, 'data');
  fs.mkdirSync(targetDataDir, { recursive: true });
  fs.writeFileSync(path.join(targetDataDir, 'stock_analysis.db-wal'), 'foreign-wal-bytes');

  const guardSpawner = createGuardSpawner();
  const resourcesPath = createFakePackagedResources(tempRoot);
  const mainModule = loadMainModule(t, {
    platform: 'darwin',
    childProcess: { spawn: guardSpawner },
    resourcesPath,
    app: {
      isPackaged: true,
      getPath: (name) => {
        if (name === 'exe') {
          return exePath;
        }
        return userDataDir;
      },
    },
  });
  t.after(() => {
    fs.rmSync(tempRoot, { recursive: true, force: true });
  });

  const migrationResult = await mainModule.migrateMacPackagedRuntimeState();
  assert.equal(migrationResult.blocked, false);
  const targetDbPath = path.join(targetDataDir, 'stock_analysis.db');
  // 目标是逻辑快照单文件；孤立 WAL 已移出目录且不被应用。
  assert.ok(fileBytes(targetDbPath).equals(guardSpawner.__logicalSnapshotBytes));
  assert.equal(fs.existsSync(`${targetDbPath}-wal`), false);
  assert.equal(migrationResult.isolatedSidecars.length, 1);
  assert.ok(migrationResult.isolatedSidecars[0].includes('stock_analysis.db-wal'));
});

test('macOS migration blocks startup on a corrupt legacy database and keeps evidence', async (t) => {
  const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'dsa-desktop-macos-corrupt-'));
  const oldAppDir = path.join(tempRoot, 'Daily Stock Analysis.app', 'Contents', 'MacOS');
  const userDataDir = path.join(tempRoot, 'userData');
  const exePath = path.join(oldAppDir, 'Daily Stock Analysis');
  const sourceDataDir = path.join(oldAppDir, 'data');
  const sourceDbPath = writeFakeSqliteDatabase(sourceDataDir, 'corrupt-legacy');
  const sourceDbBytes = fileBytes(sourceDbPath);

  // 逻辑快照入口对损坏源返回失败。
  const guardSpawner = createGuardSpawner({
    snapshot: new Map([[sourceDbPath, { ok: false }]]),
  });
  const resourcesPath = createFakePackagedResources(tempRoot);
  const mainModule = loadMainModule(t, {
    platform: 'darwin',
    childProcess: { spawn: guardSpawner },
    resourcesPath,
    app: {
      isPackaged: true,
      getPath: (name) => {
        if (name === 'exe') {
          return exePath;
        }
        return userDataDir;
      },
    },
  });
  t.after(() => {
    fs.rmSync(tempRoot, { recursive: true, force: true });
  });

  const migrationResult = await mainModule.migrateMacPackagedRuntimeState();
  assert.equal(migrationResult.blocked, true);
  assert.equal(fs.existsSync(path.join(userDataDir, 'data', 'stock_analysis.db')), false);
  // 源文件原样保留（不 rename、不迁移），等有效备份或修复后重试。
  assert.ok(fileBytes(sourceDbPath).equals(sourceDbBytes));
  assert.ok(fs.existsSync(sourceDataDir));
  assert.ok(guardSpawner.__calls.some(({ args }) => args.includes('--desktop-db-snapshot')));
});

test('macOS migration blocks on an invalid target database even without legacy bundle files', async (t) => {
  const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'dsa-desktop-macos-badtarget-'));
  const oldAppDir = path.join(tempRoot, 'Daily Stock Analysis.app', 'Contents', 'MacOS');
  const userDataDir = path.join(tempRoot, 'userData');
  const exePath = path.join(oldAppDir, 'Daily Stock Analysis');
  // 替换后的新 .app 不携带旧包文件；userData 只有一个无效主库。
  fs.mkdirSync(oldAppDir, { recursive: true });
  const targetDbPath = writeFakeSqliteDatabase(path.join(userDataDir, 'data'), 'corrupt-target');
  fs.writeFileSync(`${targetDbPath}-wal`, 'leftover-wal');

  const guardSpawner = createGuardSpawner({
    identity: new Map([[targetDbPath, { ok: false }]]),
  });
  const resourcesPath = createFakePackagedResources(tempRoot);
  const mainModule = loadMainModule(t, {
    platform: 'darwin',
    childProcess: { spawn: guardSpawner },
    resourcesPath,
    app: {
      isPackaged: true,
      getPath: (name) => {
        if (name === 'exe') {
          return exePath;
        }
        return userDataDir;
      },
    },
  });
  t.after(() => {
    fs.rmSync(tempRoot, { recursive: true, force: true });
  });

  const migrationResult = await mainModule.migrateMacPackagedRuntimeState();
  assert.equal(migrationResult.blocked, true);
  assert.match(migrationResult.blockedReason, /identity/i);
});

test('macOS migration blocks on a target orphan WAL without a main database even without legacy files', async (t) => {
  const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'dsa-desktop-macos-twalonly-'));
  const oldAppDir = path.join(tempRoot, 'Daily Stock Analysis.app', 'Contents', 'MacOS');
  const userDataDir = path.join(tempRoot, 'userData');
  const exePath = path.join(oldAppDir, 'Daily Stock Analysis');
  fs.mkdirSync(oldAppDir, { recursive: true });
  const targetDataDir = path.join(userDataDir, 'data');
  fs.mkdirSync(targetDataDir, { recursive: true });
  fs.writeFileSync(path.join(targetDataDir, 'stock_analysis.db-wal'), 'target-only-orphan-wal');

  const guardSpawner = createGuardSpawner();
  const resourcesPath = createFakePackagedResources(tempRoot);
  const mainModule = loadMainModule(t, {
    platform: 'darwin',
    childProcess: { spawn: guardSpawner },
    resourcesPath,
    app: {
      isPackaged: true,
      getPath: (name) => {
        if (name === 'exe') {
          return exePath;
        }
        return userDataDir;
      },
    },
  });
  t.after(() => {
    fs.rmSync(tempRoot, { recursive: true, force: true });
  });

  const migrationResult = await mainModule.migrateMacPackagedRuntimeState();
  assert.equal(migrationResult.blocked, true);
  assert.match(migrationResult.blockedReason, /orphan|sidecar/i);
  assert.equal(guardSpawner.__calls.length, 0);
});

test('macOS migration keeps booting on a valid destination even when the bundle has sidecars only', async (t) => {
  const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'dsa-desktop-macos-dest-walonly-'));
  const oldAppDir = path.join(tempRoot, 'Daily Stock Analysis.app', 'Contents', 'MacOS');
  const userDataDir = path.join(tempRoot, 'userData');
  const exePath = path.join(oldAppDir, 'Daily Stock Analysis');
  // 包内只剩 sidecar 残片；目标已有有效主库。
  fs.mkdirSync(path.join(oldAppDir, 'data'), { recursive: true });
  fs.writeFileSync(path.join(oldAppDir, 'data', 'stock_analysis.db-wal'), 'bundle-sidecar-only');
  const targetDbPath = writeFakeSqliteDatabase(path.join(userDataDir, 'data'), 'already-installed');
  const targetDbBytes = fileBytes(targetDbPath);

  const guardSpawner = createGuardSpawner();
  const resourcesPath = createFakePackagedResources(tempRoot);
  const mainModule = loadMainModule(t, {
    platform: 'darwin',
    childProcess: { spawn: guardSpawner },
    resourcesPath,
    app: {
      isPackaged: true,
      getPath: (name) => {
        if (name === 'exe') {
          return exePath;
        }
        return userDataDir;
      },
    },
  });
  t.after(() => {
    fs.rmSync(tempRoot, { recursive: true, force: true });
  });

  const migrationResult = await mainModule.migrateMacPackagedRuntimeState();
  assert.equal(migrationResult.blocked, false);
  assert.ok(fileBytes(targetDbPath).equals(targetDbBytes));
  assert.ok(migrationResult.skipped.includes(path.join('data', 'stock_analysis.db-wal')));
});

test('macOS migration blocks when the legacy bundle has sidecars but no main database', async (t) => {
  const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'dsa-desktop-macos-walonly-'));
  const oldAppDir = path.join(tempRoot, 'Daily Stock Analysis.app', 'Contents', 'MacOS');
  const userDataDir = path.join(tempRoot, 'userData');
  const exePath = path.join(oldAppDir, 'Daily Stock Analysis');
  fs.mkdirSync(path.join(oldAppDir, 'data'), { recursive: true });
  fs.writeFileSync(path.join(oldAppDir, 'data', 'stock_analysis.db-wal'), 'orphan-bundle-wal');

  const guardSpawner = createGuardSpawner();
  const resourcesPath = createFakePackagedResources(tempRoot);
  const mainModule = loadMainModule(t, {
    platform: 'darwin',
    childProcess: { spawn: guardSpawner },
    resourcesPath,
    app: {
      isPackaged: true,
      getPath: (name) => {
        if (name === 'exe') {
          return exePath;
        }
        return userDataDir;
      },
    },
  });
  t.after(() => {
    fs.rmSync(tempRoot, { recursive: true, force: true });
  });

  const migrationResult = await mainModule.migrateMacPackagedRuntimeState();
  // 预期旧库但源主库缺失：阻断启动而不是在空历史上跑后端。
  assert.equal(migrationResult.blocked, true);
  assert.match(migrationResult.blockedReason, /main database/i);
  assert.equal(guardSpawner.__calls.some(({ args }) => args.includes('--desktop-db-snapshot')), false);
  assert.equal(fs.existsSync(path.join(userDataDir, 'data', 'stock_analysis.db')), false);
});

test('macOS migration is a no-op for a fresh app bundle without legacy runtime files', async (t) => {
  const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'dsa-desktop-macos-fresh-'));
  const oldAppDir = path.join(tempRoot, 'Daily Stock Analysis.app', 'Contents', 'MacOS');
  const userDataDir = path.join(tempRoot, 'userData');
  const exePath = path.join(oldAppDir, 'Daily Stock Analysis');

  fs.mkdirSync(oldAppDir, { recursive: true });
  fs.mkdirSync(userDataDir, { recursive: true });
  fs.writeFileSync(exePath, '');

  const identitySpawner = createGuardSpawner();
  const mainModule = loadMainModule(t, {
    platform: 'darwin',
    childProcess: { spawn: identitySpawner },
    app: {
      isPackaged: true,
      getPath: (name) => {
        if (name === 'exe') {
          return exePath;
        }
        return userDataDir;
      },
    },
  });
  t.after(() => {
    fs.rmSync(tempRoot, { recursive: true, force: true });
  });

  const migrationResult = await mainModule.migrateMacPackagedRuntimeState();
  assert.equal(migrationResult.blocked, false);
  assert.deepEqual(migrationResult.migrated, []);
  assert.deepEqual(migrationResult.failed, []);
  assert.equal(identitySpawner.__calls.length, 0);
});

function fileSha256(filePath) {
  return require('node:crypto').createHash('sha256').update(fs.readFileSync(filePath)).digest('hex');
}

function guardLogicalSnapshotBytes() {
  return Buffer.concat([
    Buffer.from('SQLite format 3\0', 'latin1'),
    Buffer.from('logical-snapshot-bytes'),
  ]);
}

function createWindowsRestoreFixture(tempRoot) {
  const appDir = path.join(tempRoot, 'app');
  const userDataDir = path.join(tempRoot, 'userData');
  const backupRoot = path.join(userDataDir, '.dsa-desktop-update-backup');
  const archiveRoot = path.join(userDataDir, '.dsa-desktop-db-archive');
  const resourcesPath = createFakePackagedResources(tempRoot, { windows: true });
  fs.mkdirSync(backupRoot, { recursive: true });
  fs.mkdirSync(appDir, { recursive: true });
  fs.writeFileSync(path.join(appDir, 'Uninstall Daily Stock Analysis.exe'), '');
  return { appDir, userDataDir, backupRoot, archiveRoot, resourcesPath };
}

function createWindowsRestoreModule(t, fixture, spawnOverride, { currentVersion = '3.21.0' } = {}) {
  const childProcess = spawnOverride ? { spawn: spawnOverride } : { spawn: createGuardSpawner() };
  return loadMainModule(t, {
    platform: 'win32',
    childProcess,
    resourcesPath: fixture.resourcesPath,
    app: {
      isPackaged: true,
      getVersion: () => currentVersion,
      getPath: (name) => {
        if (name === 'exe') {
          return path.join(fixture.appDir, 'Daily Stock Analysis.exe');
        }
        return fixture.userDataDir;
      },
    },
  });
}

test('restore applies nsis-preinstall backups even for same-version reinstalls', async (t) => {
  const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'dsa-desktop-restore-nsis-'));
  const fixture = createWindowsRestoreFixture(tempRoot);
  const manifestDir = path.join(fixture.backupRoot, 'nsis-preinstall');
  const backupDbPath = path.join(manifestDir, 'data', 'stock_analysis.db');
  fs.mkdirSync(path.dirname(backupDbPath), { recursive: true });
  fs.writeFileSync(backupDbPath, 'preinstall-db-bytes');
  fs.writeFileSync(path.join(manifestDir, '.env'), 'preinstall-env\n', 'utf-8');
  fs.writeFileSync(
    path.join(manifestDir, 'runtime-state.json'),
    JSON.stringify({
      appVersion: '3.21.0',
      source: 'nsis-preinstall',
      files: ['.env', path.join('data', 'stock_analysis.db')],
    }),
    'utf-8'
  );

  const mainModule = createWindowsRestoreModule(t, fixture, createGuardSpawner());
  t.after(() => {
    fs.rmSync(tempRoot, { recursive: true, force: true });
  });

  const restoreResult = await mainModule.restorePackagedRuntimeStateFromBackup();
  assert.equal(restoreResult.blocked, false);
  // 库先恢复（逻辑快照），可选运行时资产随后提交。
  assert.deepEqual([...restoreResult.restored].sort(), ['.env', path.join('data', 'stock_analysis.db')]);
  assert.equal(fs.readFileSync(path.join(fixture.appDir, '.env'), 'utf-8'), 'preinstall-env\n');
  // 目标库是逻辑快照单文件。
  const targetDbPath = path.join(fixture.appDir, 'data', 'stock_analysis.db');
  assert.ok(fs.existsSync(targetDbPath));
  assert.equal(fs.existsSync(`${targetDbPath}-wal`), false);
  // 兼容位置保留：嵌套 nsis-preinstall source 的原始字节原地可检索，
  // 活动意图由独立 consumed 标记解除（递归删除父目录会连带删除
  // 嵌套 source——R4 变体回放）。
  assert.equal(fs.readFileSync(backupDbPath, 'utf-8'), 'preinstall-db-bytes');
  assert.equal(
    fs.existsSync(path.join(manifestDir, 'runtime-state.json.consumed')),
    true
  );
});

test('restore recovers an in-app update backup with a verified logical snapshot', async (t) => {
  const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'dsa-desktop-restore-update-'));
  const fixture = createWindowsRestoreFixture(tempRoot);
  const backupDbPath = path.join(fixture.backupRoot, 'data', 'stock_analysis.db');
  fs.mkdirSync(path.dirname(backupDbPath), { recursive: true });
  fs.writeFileSync(backupDbPath, 'update-backup-db-bytes');
  fs.writeFileSync(path.join(fixture.backupRoot, '.env'), 'update-backup-env\n', 'utf-8');
  fs.writeFileSync(
    path.join(fixture.backupRoot, 'runtime-state.json'),
    JSON.stringify({
      appVersion: '3.20.0',
      files: ['.env', path.join('data', 'stock_analysis.db')],
    }),
    'utf-8'
  );

  const mainModule = createWindowsRestoreModule(t, fixture, createGuardSpawner());
  t.after(() => {
    fs.rmSync(tempRoot, { recursive: true, force: true });
  });

  const restoreResult = await mainModule.restorePackagedRuntimeStateFromBackup();
  assert.equal(restoreResult.blocked, false);
  assert.deepEqual([...restoreResult.restored].sort(), ['.env', path.join('data', 'stock_analysis.db')]);
  const targetDbPath = path.join(fixture.appDir, 'data', 'stock_analysis.db');
  assert.ok(fs.existsSync(targetDbPath));
  // legacy 兼容位置保留：原始组字节原地可检索，意图由 consumed 标记解除。
  assert.equal(fs.readFileSync(backupDbPath, 'utf-8'), 'update-backup-db-bytes');
  assert.equal(
    fs.existsSync(path.join(fixture.backupRoot, 'runtime-state.json.consumed')),
    true
  );
});

test('restore keeps an already readable target database and preserves the backup archive', async (t) => {
  const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'dsa-desktop-restore-targetfirst-'));
  const fixture = createWindowsRestoreFixture(tempRoot);
  const backupDbPath = path.join(fixture.backupRoot, 'data', 'stock_analysis.db');
  fs.mkdirSync(path.dirname(backupDbPath), { recursive: true });
  fs.writeFileSync(backupDbPath, 'backup-db-bytes');
  fs.writeFileSync(
    path.join(fixture.backupRoot, 'runtime-state.json'),
    JSON.stringify({ appVersion: '3.20.0', files: [path.join('data', 'stock_analysis.db')] }),
    'utf-8'
  );
  // 目标库已可读（用户在新版本中已产生历史）：规格 84 行要求优先保留。
  const targetDbPath = writeFakeSqliteDatabase(path.join(fixture.appDir, 'data'), 'existing-target');

  const guardSpawner = createGuardSpawner();
  const mainModule = createWindowsRestoreModule(t, fixture, guardSpawner);
  t.after(() => {
    fs.rmSync(tempRoot, { recursive: true, force: true });
  });

  const restoreResult = await mainModule.restorePackagedRuntimeStateFromBackup();
  assert.equal(restoreResult.blocked, false);
  // 目标原样保留，备份 archive 不消费、不清理。
  assert.equal(fs.readFileSync(targetDbPath).length > 0, true);
  assert.equal(fs.existsSync(fixture.backupRoot), true);
  assert.equal(fs.existsSync(backupDbPath), true);
  assert.ok(restoreResult.skipped.some((reason) => reason.includes('target database')));
  // 已写独立 consumed 标记（manifest 原样保留），下次启动不再重复
  // 恢复流程。
  assert.equal(
    fs.existsSync(path.join(fixture.backupRoot, 'runtime-state.json.consumed')),
    true
  );
  const manifest = JSON.parse(
    fs.readFileSync(path.join(fixture.backupRoot, 'runtime-state.json'), 'utf-8')
  );
  assert.equal(manifest.resolvedTargetFirst, undefined);
});

test('restore replaces an unreadable target via logical snapshot after quarantining it', async (t) => {
  const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'dsa-desktop-restore-quarantine-'));
  const fixture = createWindowsRestoreFixture(tempRoot);
  const backupDbPath = path.join(fixture.backupRoot, 'data', 'stock_analysis.db');
  fs.mkdirSync(path.dirname(backupDbPath), { recursive: true });
  fs.writeFileSync(backupDbPath, 'backup-db-bytes');
  fs.writeFileSync(
    path.join(fixture.backupRoot, 'runtime-state.json'),
    JSON.stringify({ appVersion: '3.20.0', files: [path.join('data', 'stock_analysis.db')] }),
    'utf-8'
  );
  // 目标库不可读（NSIS 覆盖残留）：备份有效时允许恢复，旧目标先隔离。
  const targetDbPath = writeFakeSqliteDatabase(path.join(fixture.appDir, 'data'), 'previous-target');

  const guardSpawner = createGuardSpawner({
    identity: new Map([[targetDbPath, { ok: false }]]),
  });
  const mainModule = createWindowsRestoreModule(t, fixture, guardSpawner);
  t.after(() => {
    fs.rmSync(tempRoot, { recursive: true, force: true });
  });

  const restoreResult = await mainModule.restorePackagedRuntimeStateFromBackup();
  assert.equal(restoreResult.blocked, false);
  assert.ok(fs.existsSync(targetDbPath));
  // 旧目标内容被移入隔离位置而不是删除。
  assert.equal(restoreResult.isolatedSidecars.length, 1);
  assert.ok(restoreResult.isolatedSidecars[0].endsWith('stock_analysis.db'));
  assert.ok(fileBytes(targetDbPath).equals(guardSpawner.__logicalSnapshotBytes));
});

test('restore blocks and keeps backup when backup database fails identity check', async (t) => {
  const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'dsa-desktop-restore-identity-'));
  const fixture = createWindowsRestoreFixture(tempRoot);
  const backupDbPath = path.join(fixture.backupRoot, 'data', 'stock_analysis.db');
  fs.mkdirSync(path.dirname(backupDbPath), { recursive: true });
  fs.writeFileSync(backupDbPath, Buffer.concat([Buffer.from('SQLite format 3\0', 'latin1'), Buffer.from('corrupt-backup')]));
  fs.writeFileSync(
    path.join(fixture.backupRoot, 'runtime-state.json'),
    JSON.stringify({ appVersion: '3.21.0', files: [path.join('data', 'stock_analysis.db')] }),
    'utf-8'
  );

  // 备份库被 backend 判为无效业务库。
  const failingSpawner = () => {
    const child = new EventEmitter();
    child.pid = 33333;
    child.killed = false;
    child.kill = () => true;
    process.nextTick(() => {
      child.exitCode = 1;
      child.emit('exit', 1, null);
    });
    return child;
  };
  const mainModule = createWindowsRestoreModule(t, fixture, failingSpawner);
  t.after(() => {
    fs.rmSync(tempRoot, { recursive: true, force: true });
  });

  const restoreResult = await mainModule.restorePackagedRuntimeStateFromBackup();
  assert.equal(restoreResult.blocked, true);
  assert.match(restoreResult.blockedReason, /identity/i);
  assert.equal(fs.existsSync(path.join(fixture.appDir, 'data', 'stock_analysis.db')), false);
  assert.equal(fs.existsSync(fixture.backupRoot), true);
  assert.equal(fs.existsSync(path.join(fixture.backupRoot, 'runtime-state.json')), true);
});

test('restore blocks on a corrupt manifest instead of taking the fresh path', async (t) => {
  const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'dsa-desktop-restore-badmanifest-'));
  const fixture = createWindowsRestoreFixture(tempRoot);
  fs.writeFileSync(path.join(fixture.backupRoot, 'runtime-state.json'), '{not-json', 'utf-8');

  const mainModule = createWindowsRestoreModule(t, fixture);
  t.after(() => {
    fs.rmSync(tempRoot, { recursive: true, force: true });
  });

  const restoreResult = await mainModule.restorePackagedRuntimeStateFromBackup();
  // 半写的恢复清单属于预期的恢复意图：解析失败必须阻断，不能当 fresh 启动。
  assert.equal(restoreResult.blocked, true);
  assert.match(restoreResult.blockedReason, /manifest/i);
  assert.equal(fs.existsSync(fixture.backupRoot), true);
});

// R7 回归：合法 JSON 但形状残缺的清单（字符串 files、数组内非字符串
// 成员、null/数组根）在读取边界与解析失败同路阻断，绝不在下游
// filter/some/path.join 崩溃，也不当 fresh 启动。
test('restore blocks on shape-invalid manifests instead of taking the fresh path', async (t) => {
  const invalidManifests = [
    ['string-files', { appVersion: '3.21.0', source: 'nsis-preinstall', files: 'data/stock_analysis.db' }],
    ['non-string-member', { appVersion: '3.21.0', source: 'nsis-preinstall', files: [false, 'data/stock_analysis.db'] }],
    ['null-root', null],
    ['array-root', []],
  ];
  for (const [label, manifest] of invalidManifests) {
    const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), `dsa-desktop-restore-shape-${label}-`));
    const fixture = createWindowsRestoreFixture(tempRoot);
    const backupDbPath = path.join(fixture.backupRoot, 'data', 'stock_analysis.db');
    fs.mkdirSync(path.dirname(backupDbPath), { recursive: true });
    fs.writeFileSync(backupDbPath, 'archived-db-bytes');
    const manifestText = JSON.stringify(manifest);
    fs.writeFileSync(path.join(fixture.backupRoot, 'runtime-state.json'), manifestText, 'utf-8');

    const mainModule = createWindowsRestoreModule(t, fixture);
    t.after(() => {
      fs.rmSync(tempRoot, { recursive: true, force: true });
    });

    const restoreResult = await mainModule.restorePackagedRuntimeStateFromBackup();
    assert.equal(restoreResult.blocked, true, `${label}: ${restoreResult.blockedReason}`);
    assert.match(restoreResult.blockedReason, /invalid shape/);
    // 原始清单与 archive 字节原样保留，无 consumed 标记，目标无库落位。
    assert.equal(fs.readFileSync(path.join(fixture.backupRoot, 'runtime-state.json'), 'utf-8'), manifestText);
    assert.equal(fs.readFileSync(backupDbPath, 'utf-8'), 'archived-db-bytes');
    assert.equal(fs.existsSync(path.join(fixture.backupRoot, 'runtime-state.json.consumed')), false);
    assert.equal(fs.existsSync(path.join(fixture.appDir, 'data', 'stock_analysis.db')), false);
  }
});

// R7 回归：形状残缺清单 + 已验证有效的目标库 → 目标保持权威
//（规格第 84 行），archive 原样保留并解除活动意图，绝不阻断。
test('valid target stays authoritative when the active manifest shape is invalid', async (t) => {
  const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'dsa-desktop-restore-shape-valid-target-'));
  const fixture = createWindowsRestoreFixture(tempRoot);
  const backupDbPath = path.join(fixture.backupRoot, 'data', 'stock_analysis.db');
  fs.mkdirSync(path.dirname(backupDbPath), { recursive: true });
  fs.writeFileSync(backupDbPath, 'archived-db-bytes');
  const manifestText = JSON.stringify({
    appVersion: '3.21.0',
    source: 'nsis-preinstall',
    files: 'data/stock_analysis.db',
  });
  const manifestPath = path.join(fixture.backupRoot, 'runtime-state.json');
  fs.writeFileSync(manifestPath, manifestText, 'utf-8');
  const targetDbPath = writeFakeSqliteDatabase(path.join(fixture.appDir, 'data'), 'verified-current');
  const targetDbSha = fileSha256(targetDbPath);

  const mainModule = createWindowsRestoreModule(t, fixture);
  t.after(() => {
    fs.rmSync(tempRoot, { recursive: true, force: true });
  });

  const restoreResult = await mainModule.restorePackagedRuntimeStateFromBackup();
  assert.equal(restoreResult.blocked, false, restoreResult.blockedReason);
  assert.ok(restoreResult.skipped.some((reason) => String(reason).includes('existing readable target database')));
  assert.equal(fileSha256(targetDbPath), targetDbSha);
  assert.equal(fs.readFileSync(manifestPath, 'utf-8'), manifestText);
  assert.equal(fs.readFileSync(backupDbPath, 'utf-8'), 'archived-db-bytes');
});

// R7 回归：consumed 指针的代际接管 origin 清单形状残缺时必须
// parseError 阻断，不得静默变成全新安装（first boot）。
test('shape-invalid superseding in-app manifest blocks instead of silently becoming first boot', async (t) => {
  const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'dsa-desktop-restore-shape-superseding-'));
  const fixture = createWindowsRestoreFixture(tempRoot);
  const consumedDir = path.join(fixture.archiveRoot, 'nsis-preinstall-13');
  const consumedDbPath = path.join(consumedDir, 'data', 'stock_analysis.db');
  fs.mkdirSync(path.dirname(consumedDbPath), { recursive: true });
  fs.writeFileSync(consumedDbPath, 'consumed-older-bytes');
  fs.writeFileSync(
    path.join(consumedDir, 'runtime-state.json'),
    JSON.stringify({ appVersion: '3.21.0', source: 'nsis-preinstall', files: [path.join('data', 'stock_analysis.db')] }),
    'utf-8'
  );
  fs.writeFileSync(path.join(consumedDir, 'runtime-state.json.consumed'), '2020-01-01T00:00:00.000Z');
  fs.writeFileSync(path.join(fixture.archiveRoot, 'active-intent.txt'), 'nsis-preinstall-13');
  const inAppDir = path.join(fixture.archiveRoot, 'in-app-update');
  const inAppDbPath = path.join(inAppDir, 'data', 'stock_analysis.db');
  fs.mkdirSync(path.dirname(inAppDbPath), { recursive: true });
  fs.writeFileSync(inAppDbPath, 'candidate-source-bytes');
  const inAppManifestText = JSON.stringify({
    appVersion: '3.20.0',
    source: 'in-app-update',
    backedAt: '2021-01-01T00:00:00.000Z',
    files: 'broken',
  });
  const inAppManifestPath = path.join(inAppDir, 'runtime-state.json');
  fs.writeFileSync(inAppManifestPath, inAppManifestText, 'utf-8');

  const mainModule = createWindowsRestoreModule(t, fixture);
  t.after(() => {
    fs.rmSync(tempRoot, { recursive: true, force: true });
  });

  const result = await mainModule.restorePackagedRuntimeStateFromBackup();
  assert.equal(result.blocked, true, result.blockedReason);
  assert.match(result.blockedReason, /invalid shape/);
  // 接管 origin 清单与候选库原样保留，未消费、未落位目标。
  assert.equal(fs.readFileSync(inAppManifestPath, 'utf-8'), inAppManifestText);
  assert.equal(fs.readFileSync(inAppDbPath, 'utf-8'), 'candidate-source-bytes');
  assert.equal(fs.existsSync(path.join(inAppDir, 'runtime-state.json.consumed')), false);
  assert.equal(fs.existsSync(path.join(fixture.appDir, 'data', 'stock_analysis.db')), false);
});

// R7 回归：legacy 省略 files 的清单仍然被接受（同版本 nsis-preinstall
// 重装语义不变），缺目标时正常恢复库。
test('legacy manifest without files still restores for a same-version nsis reinstall', async (t) => {
  const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'dsa-desktop-restore-shape-omitted-'));
  const fixture = createWindowsRestoreFixture(tempRoot);
  const manifestDir = path.join(fixture.backupRoot, 'nsis-preinstall');
  const backupDbPath = path.join(manifestDir, 'data', 'stock_analysis.db');
  fs.mkdirSync(path.dirname(backupDbPath), { recursive: true });
  fs.writeFileSync(backupDbPath, 'preinstall-db-bytes');
  fs.writeFileSync(
    path.join(manifestDir, 'runtime-state.json'),
    JSON.stringify({ appVersion: '3.21.0', source: 'nsis-preinstall' }),
    'utf-8'
  );

  const mainModule = createWindowsRestoreModule(t, fixture, createGuardSpawner());
  t.after(() => {
    fs.rmSync(tempRoot, { recursive: true, force: true });
  });

  const restoreResult = await mainModule.restorePackagedRuntimeStateFromBackup();
  assert.equal(restoreResult.blocked, false, restoreResult.blockedReason);
  assert.deepEqual(restoreResult.restored, [path.join('data', 'stock_analysis.db')]);
  assert.ok(fs.existsSync(path.join(fixture.appDir, 'data', 'stock_analysis.db')));
});

test('restore treats a nsis-preinstall manifest as always expecting the database', async (t) => {
  const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'dsa-desktop-restore-preinstall-missing-'));
  const fixture = createWindowsRestoreFixture(tempRoot);
  const manifestDir = path.join(fixture.backupRoot, 'nsis-preinstall');
  fs.mkdirSync(manifestDir, { recursive: true });
  fs.writeFileSync(path.join(manifestDir, '.env'), 'env-only\n', 'utf-8');
  // NSIS manifest 用正斜杠声明路径；库文件缺失也必须按缺件阻断。
  fs.writeFileSync(
    path.join(manifestDir, 'runtime-state.json'),
    JSON.stringify({
      appVersion: '3.21.0',
      source: 'nsis-preinstall',
      files: ['.env', 'data/stock_analysis.db'],
    }),
    'utf-8'
  );

  const mainModule = createWindowsRestoreModule(t, fixture);
  t.after(() => {
    fs.rmSync(tempRoot, { recursive: true, force: true });
  });

  const restoreResult = await mainModule.restorePackagedRuntimeStateFromBackup();
  assert.equal(restoreResult.blocked, true);
  assert.match(restoreResult.blockedReason, /missing/i);
  assert.equal(fs.existsSync(path.join(fixture.appDir, 'data', 'stock_analysis.db')), false);
});

test('restore blocks when manifest declares a database that the backup is missing', async (t) => {
  const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'dsa-desktop-restore-missing-'));
  const fixture = createWindowsRestoreFixture(tempRoot);
  fs.writeFileSync(path.join(fixture.backupRoot, '.env'), 'env-only\n', 'utf-8');
  fs.writeFileSync(
    path.join(fixture.backupRoot, 'runtime-state.json'),
    JSON.stringify({ appVersion: '3.21.0', files: ['.env', path.join('data', 'stock_analysis.db')] }),
    'utf-8'
  );

  const mainModule = createWindowsRestoreModule(t, fixture);
  t.after(() => {
    fs.rmSync(tempRoot, { recursive: true, force: true });
  });

  const restoreResult = await mainModule.restorePackagedRuntimeStateFromBackup();
  assert.equal(restoreResult.blocked, true);
  assert.match(restoreResult.blockedReason, /missing/i);
  assert.equal(fs.existsSync(path.join(fixture.appDir, 'data', 'stock_analysis.db')), false);
  assert.equal(fs.existsSync(path.join(fixture.backupRoot, 'runtime-state.json')), true);
});

test('restore keeps the target untouched when the logical snapshot cannot be produced', async (t) => {
  const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'dsa-desktop-restore-snapshot-fail-'));
  const fixture = createWindowsRestoreFixture(tempRoot);
  const backupDbPath = path.join(fixture.backupRoot, 'data', 'stock_analysis.db');
  fs.mkdirSync(path.dirname(backupDbPath), { recursive: true });
  fs.writeFileSync(backupDbPath, 'valid-backup-db');
  fs.writeFileSync(path.join(fixture.backupRoot, '.env'), 'backup-env\n', 'utf-8');
  fs.writeFileSync(
    path.join(fixture.backupRoot, 'runtime-state.json'),
    JSON.stringify({
      appVersion: '3.20.0',
      files: ['.env', path.join('data', 'stock_analysis.db')],
    }),
    'utf-8'
  );
  fs.writeFileSync(path.join(fixture.appDir, '.env'), 'current-env\n', 'utf-8');

  // 身份校验通过，但逻辑快照失败（模拟 backend snapshot 失败；
  // legacy guard 读工作副本路径，注入按全部 snapshot 请求失败）。
  const guardSpawner = createGuardSpawner({ snapshotFailAll: true });
  const mainModule = createWindowsRestoreModule(t, fixture, guardSpawner);
  t.after(() => {
    fs.rmSync(tempRoot, { recursive: true, force: true });
  });

  const restoreResult = await mainModule.restorePackagedRuntimeStateFromBackup();
  assert.equal(restoreResult.blocked, true);
  assert.deepEqual(restoreResult.restored, []);
  // 目标保持原状：.env 未被提交，库未落位，无残留临时文件。
  assert.equal(fs.readFileSync(path.join(fixture.appDir, '.env'), 'utf-8'), 'current-env\n');
  assert.equal(fs.existsSync(path.join(fixture.appDir, 'data', 'stock_analysis.db')), false);
  assert.equal(
    fs.existsSync(path.join(fixture.appDir, 'data', 'stock_analysis.db.restore-new')),
    false
  );
  assert.equal(fs.existsSync(path.join(fixture.backupRoot, 'runtime-state.json')), true);
});

test('restore blocks when the required .env cannot be restored while keeping unrelated assets best-effort', async (t) => {
  const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'dsa-desktop-restore-'));
  const fixture = createWindowsRestoreFixture(tempRoot);
  const backupEnvPath = path.join(fixture.backupRoot, '.env');
  fs.writeFileSync(backupEnvPath, 'backup-env\n', 'utf-8');
  fs.writeFileSync(
    path.join(fixture.backupRoot, 'runtime-state.json'),
    JSON.stringify({ appVersion: '3.20.0', files: ['.env'] }),
    'utf-8'
  );

  const mainModule = createWindowsRestoreModule(t, fixture);
  const originalCopyFileSync = fs.copyFileSync;
  let failedCopyAttempted = false;
  fs.copyFileSync = (source, target) => {
    if (source === backupEnvPath) {
      failedCopyAttempted = true;
      throw new Error('env stage locked');
    }
    return originalCopyFileSync(source, target);
  };

  t.after(() => {
    fs.copyFileSync = originalCopyFileSync;
    fs.rmSync(tempRoot, { recursive: true, force: true });
  });

  const restoreResult = await mainModule.restorePackagedRuntimeStateFromBackup();
  // .env 是必需配置：失败阻断普通启动（示例 .env 不得在重试时错误
  // 胜出），archive 与活动意图原样保留。
  assert.equal(failedCopyAttempted, true);
  assert.equal(restoreResult.blocked, true);
  assert.match(restoreResult.blockedReason, /\.env/);
  assert.equal(fs.existsSync(path.join(fixture.appDir, '.env')), false);
});

test('restorePackagedRuntimeStateFromBackup skips backup when app version did not change', async (t) => {
  const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'dsa-desktop-same-version-restore-'));
  const appDir = path.join(tempRoot, 'app');
  const userDataDir = path.join(tempRoot, 'userData');
  const backupRoot = path.join(userDataDir, '.dsa-desktop-update-backup');
  const backupEnvPath = path.join(backupRoot, '.env');
  const targetEnvPath = path.join(appDir, '.env');
  const manifestPath = path.join(backupRoot, 'runtime-state.json');

  fs.mkdirSync(backupRoot, { recursive: true });
  fs.mkdirSync(appDir, { recursive: true });
  fs.writeFileSync(path.join(appDir, 'Uninstall Daily Stock Analysis.exe'), '');
  fs.writeFileSync(backupEnvPath, 'pre-update-env\n', 'utf-8');
  fs.writeFileSync(targetEnvPath, 'user-change-after-aborted-install\n', 'utf-8');
  fs.writeFileSync(
    manifestPath,
    JSON.stringify({ appVersion: 'v3.12.0', files: ['.env'] }),
    'utf-8'
  );

  const mainModule = loadMainModule(t, {
    platform: 'win32',
    app: {
      isPackaged: true,
      getPath: (name) => {
        if (name === 'exe') {
          return path.join(appDir, 'Daily Stock Analysis.exe');
        }
        return userDataDir;
      },
    },
  });

  t.after(() => {
    fs.rmSync(tempRoot, { recursive: true, force: true });
  });

  const restoreResult = await mainModule.restorePackagedRuntimeStateFromBackup();
  assert.deepEqual(restoreResult.restored, []);
  assert.deepEqual(restoreResult.failed, []);
  assert.equal(restoreResult.skipped.length, 1);
  assert.match(restoreResult.skipped[0], /stale backup target 3\.12\.0 was discarded/);
  assert.equal(fs.readFileSync(targetEnvPath, 'utf-8'), 'user-change-after-aborted-install\n');
  // v3：版本未变化的 archive 不再被删除，独立保留。
  assert.equal(fs.existsSync(backupRoot), true);
  assert.equal(fs.existsSync(manifestPath), true);
});

test('portable startup blocks a corrupt target database before launching the backend', async (t) => {
  const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'dsa-desktop-portable-guard-'));
  const appDir = path.join(tempRoot, 'app');
  const userDataDir = path.join(tempRoot, 'userData');
  const resourcesPath = createFakePackagedResources(tempRoot, { windows: true });
  fs.mkdirSync(appDir, { recursive: true });
  fs.mkdirSync(userDataDir, { recursive: true });
  // 便携目录：无卸载器（非 NSIS 安装版）；目标库是坏文件。
  writeFakeSqliteDatabase(path.join(appDir, 'data'), 'corrupt-portable-target');
  // 用坏字节覆盖（writeFakeSqliteDatabase 的产物有合法 magic，改为坏字节）。
  fs.writeFileSync(path.join(appDir, 'data', 'stock_analysis.db'), Buffer.from('half-restored garbage'));

  const loadedUrls = [];
  const spawnedCommands = [];
  let startupError;
  function fakeBrowserWindow() {
    return {
      isDestroyed: () => false,
      setBackgroundColor: () => undefined,
      once: () => undefined,
      webContents: {
        on: () => undefined,
        setWindowOpenHandler: () => undefined,
        send: () => undefined,
      },
      loadFile: async (file) => {
        loadedUrls.push(file);
      },
      loadURL: async (url) => {
        loadedUrls.push(url);
      },
    };
  }
  const fakeWhenReady = () => ({
    then: (handler) => {
      return Promise.resolve()
        .then(() => handler())
        .catch((error) => {
          startupError = error;
        });
    },
  });

  const mainModule = loadMainModule(t, {
    platform: 'win32',
    browserWindow: fakeBrowserWindow,
    childProcess: {
      spawn: (command, args) => {
        spawnedCommands.push({ command, args: Array.isArray(args) ? args : [] });
        const child = new EventEmitter();
        child.pid = 99;
        child.killed = false;
        child.kill = () => true;
        // 身份校验的 backend 子进程立即以非零退出（坏目标）。
        process.nextTick(() => {
          child.exitCode = 1;
          child.emit('exit', 1, null);
        });
        return child;
      },
    },
    resourcesPath,
    app: {
      isPackaged: true,
      getVersion: () => '3.21.0',
      getPath: (name) => {
        if (name === 'exe') {
          return path.join(appDir, 'Daily Stock Analysis.exe');
        }
        return userDataDir;
      },
      whenReady: fakeWhenReady,
      on: () => undefined,
      quit: () => undefined,
    },
  });

  await new Promise((resolve) => {
    setTimeout(resolve, 80);
  });

  assert.equal(startupError, undefined);
  assert.equal(
    spawnedCommands.some(({ args }) => args.includes('--serve-only')),
    false
  );
  assert.ok(loadedUrls.some((url) => url.startsWith('file://') && url.includes('error=')));

  t.after(() => {
    fs.rmSync(tempRoot, { recursive: true, force: true });
  });
});

test('createWindow blocks backend launch and shows a recovery error on blocked restore', async (t) => {
  const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'dsa-desktop-blocked-startup-'));
  const fixture = createWindowsRestoreFixture(tempRoot);
  const backupDbPath = path.join(fixture.backupRoot, 'data', 'stock_analysis.db');
  fs.mkdirSync(path.dirname(backupDbPath), { recursive: true });
  fs.writeFileSync(backupDbPath, Buffer.concat([Buffer.from('SQLite format 3\0', 'latin1'), Buffer.from('corrupt-backup')]));
  fs.writeFileSync(
    path.join(fixture.backupRoot, 'runtime-state.json'),
    JSON.stringify({ appVersion: '3.12.0', files: [path.join('data', 'stock_analysis.db')] }),
    'utf-8'
  );

  const loadedFiles = [];
  const loadedUrls = [];
  const spawnedCommands = [];
  let updateCheckRequested = false;
  let startupError;
  const identityChild = new EventEmitter();
  identityChild.pid = 44444;
  identityChild.killed = false;
  identityChild.kill = () => true;

  function fakeBrowserWindow() {
    return {
      isDestroyed: () => false,
      setBackgroundColor: () => undefined,
      once: () => undefined,
      webContents: {
        on: () => undefined,
        setWindowOpenHandler: () => undefined,
        send: () => undefined,
      },
      loadFile: async (file) => {
        loadedFiles.push(file);
      },
      loadURL: async (url) => {
        loadedUrls.push(url);
      },
    };
  }

  const fakeWhenReady = () => ({
    then: (handler) => {
      return Promise.resolve()
        .then(() => handler())
        .catch((error) => {
          startupError = error;
        });
    },
  });

  const mainModule = loadMainModule(t, {
    platform: 'win32',
    browserWindow: fakeBrowserWindow,
    childProcess: {
      spawn: (command, args) => {
        spawnedCommands.push({ command, args: Array.isArray(args) ? args : [] });
        process.nextTick(() => {
          identityChild.exitCode = 1;
          identityChild.emit('exit', 1, null);
        });
        return identityChild;
      },
    },
    resourcesPath: fixture.resourcesPath,
    app: {
      isPackaged: true,
      getVersion: () => '3.21.0',
      getPath: (name) => {
        if (name === 'exe') {
          return path.join(fixture.appDir, 'Daily Stock Analysis.exe');
        }
        return fixture.userDataDir;
      },
      whenReady: fakeWhenReady,
      on: () => undefined,
      quit: () => undefined,
    },
    electronUpdater: {
      on: () => undefined,
      checkForUpdates: async () => {
        updateCheckRequested = true;
        return undefined;
      },
    },
  });

  await new Promise((resolve) => {
    setTimeout(resolve, 120);
  });

  assert.equal(startupError, undefined);
  // 后端从未以 --serve-only 启动：坏备份不允许可写启动。
  assert.equal(
    spawnedCommands.some(({ args }) => args.includes('--serve-only')),
    false
  );
  assert.equal(loadedUrls.length >= 1, true);
  assert.ok(loadedUrls.some((url) => url.startsWith('file://') && url.includes('error=')));
  const updateState = await mainModule.__getIpcMainHandler('desktop:get-update-state')();
  assert.equal(updateState.status, mainModule.UPDATE_STATUS.ERROR);
  assert.equal(updateCheckRequested, false);

  t.after(() => {
    fs.rmSync(tempRoot, { recursive: true, force: true });
  });
});

test('createWindow startup path does not throw ReferenceError after restore result handling', async (t) => {
  const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'dsa-desktop-startup-'));
  const appDir = path.join(tempRoot, 'app');
  const userDataDir = path.join(tempRoot, 'userData');
  const exePath = path.join(appDir, 'Daily Stock Analysis.exe');
  const uninstallPath = path.join(appDir, 'Uninstall Daily Stock Analysis.exe');
  const loadedFiles = [];
  const loadedUrls = [];
  let startupError;
  let updateCheckRequested = false;
  const originalResourcesPathDescriptor = Object.getOwnPropertyDescriptor(process, 'resourcesPath');
  const resourcesPath = path.join(tempRoot, 'resources');
  const backupRoot = path.join(userDataDir, '.dsa-desktop-update-backup');
  const manifestPath = path.join(backupRoot, 'runtime-state.json');

  function fakeBrowserWindow() {
    return {
      isDestroyed: () => false,
      setBackgroundColor: () => undefined,
      once: () => undefined,
      webContents: {
        on: () => undefined,
        setWindowOpenHandler: () => undefined,
        send: () => undefined,
      },
      loadFile: async (file) => {
        loadedFiles.push(file);
        return undefined;
      },
      loadURL: async (url) => {
        loadedUrls.push(url);
        return undefined;
      },
    };
  }

  const fakeBackendProcess = new EventEmitter();
  fakeBackendProcess.pid = 12345;
  fakeBackendProcess.exitCode = null;
  fakeBackendProcess.signalCode = null;
  fakeBackendProcess.stdout = new EventEmitter();
  fakeBackendProcess.stderr = new EventEmitter();

  const fakeWhenReady = () => ({
    then: (handler) => {
      return Promise.resolve()
        .then(() => handler())
        .catch((error) => {
          startupError = error;
        });
    },
  });

  const fakeNet = {
    createServer: () => {
      const server = new EventEmitter();
      server.once = (event, handler) => {
        server.on(event, handler);
        return server;
      };
      server.listen = () => {
        process.nextTick(() => {
          server.emit('listening');
        });
        return server;
      };
      server.close = (callback) => {
        if (callback) {
          process.nextTick(callback);
        }
      };
      return server;
    },
  };

  const fakeHttp = {
    get: (_url, onResponse) => {
      const request = new EventEmitter();
      const response = new EventEmitter();
      request.setTimeout = () => undefined;
      request.destroy = () => undefined;
      response.statusCode = 200;
      response.resume = () => undefined;
      process.nextTick(() => {
        onResponse(response);
      });
      return request;
    },
  };

  if (originalResourcesPathDescriptor) {
    Object.defineProperty(process, 'resourcesPath', {
      ...originalResourcesPathDescriptor,
      value: resourcesPath,
    });
  } else {
    process.resourcesPath = resourcesPath;
  }

  fs.mkdirSync(appDir, { recursive: true });
  fs.mkdirSync(userDataDir, { recursive: true });
  fs.mkdirSync(backupRoot, { recursive: true });
  fs.mkdirSync(path.join(resourcesPath, 'backend', 'stock_analysis'), { recursive: true });
  fs.writeFileSync(exePath, '');
  fs.writeFileSync(uninstallPath, '');
  fs.writeFileSync(path.join(backupRoot, '.env'), 'stale-backup-env\n', 'utf-8');
  fs.writeFileSync(manifestPath, JSON.stringify({ appVersion: '3.12.0', files: ['.env'] }), 'utf-8');
  fs.writeFileSync(path.join(resourcesPath, 'backend', 'stock_analysis', 'stock_analysis.exe'), '');

  const mainModule = loadMainModule(t, {
    platform: 'win32',
    browserWindow: fakeBrowserWindow,
    http: fakeHttp,
    net: fakeNet,
    childProcess: {
      spawn: () => fakeBackendProcess,
    },
    app: {
      isPackaged: true,
      getVersion: () => '3.12.0',
      getPath: (name) => {
        if (name === 'exe') {
          return exePath;
        }
        return userDataDir;
      },
      whenReady: fakeWhenReady,
      on: () => undefined,
      quit: () => undefined,
    },
    electronUpdater: {
      autoDownload: true,
      autoInstallOnAppQuit: false,
      on: () => undefined,
      checkForUpdates: async () => {
        updateCheckRequested = true;
        return undefined;
      },
    },
  });

  await new Promise((resolve) => {
    setTimeout(resolve, 80);
  });

  assert.equal(loadedFiles.length >= 1, true);
  assert.equal(loadedUrls.length >= 1, true);
  assert.match(
    loadedUrls[0],
    /^http:\/\/127\.0\.0\.1:\d+\/\?desktop_version=3\.12\.0&cache_bust=\d+$/
  );
  assert.equal(updateCheckRequested, true);
  assert.equal(startupError, undefined);
  // v3：同版本（更新未发生）的 archive 不被删除，独立保留。
  assert.equal(fs.existsSync(backupRoot), true);
  const updateState = await mainModule.__getIpcMainHandler('desktop:get-update-state')();
  assert.notEqual(updateState.status, mainModule.UPDATE_STATUS.ERROR);
  assert.equal(updateState.updateMode, mainModule.UPDATE_MODE.AUTO);

  t.after(() => {
    if (originalResourcesPathDescriptor) {
      Object.defineProperty(process, 'resourcesPath', originalResourcesPathDescriptor);
    } else {
      delete process.resourcesPath;
    }
    fs.rmSync(tempRoot, { recursive: true, force: true });
  });
});

test('stopBackend waits for backend process exit', async (t) => {
  const mainModule = loadMainModule(t, { platform: 'linux' });
  const killSignals = [];
  const fakeBackend = new EventEmitter();

  fakeBackend.pid = 4321;
  fakeBackend.killed = false;
  fakeBackend.exitCode = null;
  fakeBackend.signalCode = null;
  fakeBackend.kill = (signal) => {
    killSignals.push(signal);
    fakeBackend.killed = true;
    if (signal === 'SIGTERM' || signal === 'SIGKILL') {
      process.nextTick(() => {
        fakeBackend.exitCode = 0;
        fakeBackend.emit('exit', 0, null);
      });
    }
  };

  mainModule.__setBackendProcessForTest(fakeBackend);

  t.after(() => {
    mainModule.__setBackendProcessForTest(null);
  });

  await Promise.race([
    mainModule.stopBackend(),
    new Promise((_, reject) => setTimeout(() => reject(new Error('stopBackend did not resolve')), 200)),
  ]);

  assert.equal(killSignals.includes('SIGTERM'), true);
  assert.equal(mainModule.__getBackendProcessForTest(), null);
});

test('stopBackend keeps backend process reference when exit wait times out', async (t) => {
  const mainModule = loadMainModule(t, { platform: 'linux' });
  const originalSetTimeout = global.setTimeout;
  const killSignals = [];
  const fakeBackend = new EventEmitter();

  fakeBackend.pid = 4321;
  fakeBackend.killed = false;
  fakeBackend.exitCode = null;
  fakeBackend.signalCode = null;
  fakeBackend.kill = (signal) => {
    killSignals.push(signal);
    fakeBackend.killed = true;
  };

  global.setTimeout = (callback, delay, ...args) => (
    originalSetTimeout(callback, delay >= 3000 ? 0 : delay, ...args)
  );
  mainModule.__setBackendProcessForTest(fakeBackend);

  t.after(() => {
    global.setTimeout = originalSetTimeout;
    mainModule.__setBackendProcessForTest(null);
  });

  await Promise.race([
    mainModule.stopBackend(),
    new Promise((_, reject) => originalSetTimeout(() => reject(new Error('stopBackend did not resolve')), 200)),
  ]);

  assert.equal(killSignals.includes('SIGTERM'), true);
  assert.equal(mainModule.__getBackendProcessForTest(), fakeBackend);
});

test('stopBackend uses taskkill on Windows and clears after backend exit', async (t) => {
  const taskkillCalls = [];
  const fakeBackend = new EventEmitter();
  const fakeTaskkill = new EventEmitter();
  const mainModule = loadMainModule(t, {
    platform: 'win32',
    childProcess: {
      spawn: (command, args, options) => {
        taskkillCalls.push({ command, args, options });
        process.nextTick(() => {
          fakeBackend.exitCode = 0;
          fakeBackend.emit('exit', 0, null);
          fakeTaskkill.emit('exit', 0, null);
        });
        return fakeTaskkill;
      },
    },
  });

  fakeBackend.pid = 4321;
  fakeBackend.killed = false;
  fakeBackend.exitCode = null;
  fakeBackend.signalCode = null;
  fakeBackend.kill = () => {
    throw new Error('Windows stopBackend should use taskkill instead of process.kill');
  };

  mainModule.__setBackendProcessForTest(fakeBackend);

  t.after(() => {
    mainModule.__setBackendProcessForTest(null);
  });

  await Promise.race([
    mainModule.stopBackend(),
    new Promise((_, reject) => setTimeout(() => reject(new Error('stopBackend did not resolve')), 200)),
  ]);

  assert.deepEqual(taskkillCalls, [
    {
      command: 'taskkill',
      args: ['/PID', '4321', '/T', '/F'],
      options: { windowsHide: true },
    },
  ]);
  assert.equal(mainModule.__getBackendProcessForTest(), null);
});

// 真实 SQLite 端到端：spawn 生成器 + dev 模式 python 守护 CLI，
// 不 mock backend 子进程（协调器要求非 header-only 假行测试）。
function resolveTestPython() {
  return process.env.DSA_TEST_PYTHON || process.env.PYTHON_BIN || 'python3';
}

function buildRealSqliteFixture(tempRoot, stem) {
  const fixtureDir = path.join(tempRoot, `${stem}-fixture`);
  const repoRoot = path.join(__dirname, '..', '..', '..');
  const result = require('node:child_process').spawnSync(
    resolveTestPython(),
    [path.join(repoRoot, 'scripts', 'make-desktop-sqlite-fixture.py'), '--dir', fixtureDir, '--stem', stem],
    { encoding: 'utf-8', timeout: 60000 }
  );
  if (result.status !== 0) {
    throw new Error(`fixture generator failed: ${result.stderr || result.stdout}`);
  }
  return path.join(fixtureDir, 'frozen');
}

test('end-to-end real SQLite archive-only recovery with the dev python guard', async (t) => {
  // t.skip 不会中止用例体（Node 20）：平台检查必须最先执行并 return，
  // 避免 Windows 上先生成 fixture 再尝试执行 shell 文本 .exe。
  if (process.platform === 'win32') {
    return t.skip('shebang wrapper requires a POSIX executable-launch boundary');
  }
  const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'dsa-desktop-e2e-archive-'));
  const fixture = createWindowsRestoreFixture(tempRoot);
  // 真实旧库形态：主库 checkpoint 一条 + WAL 一条（生成器在连接
  // 打开时冻结到 frozen/ 子目录，关闭不丢 WAL），写入 archive。
  const archiveDataDir = path.join(fixture.archiveRoot, 'in-app-update', 'data');
  const frozenDir = buildRealSqliteFixture(archiveDataDir, 'e2e-archive');
  fs.copyFileSync(path.join(frozenDir, 'stock_analysis.db'), path.join(archiveDataDir, 'stock_analysis.db'));
  fs.copyFileSync(
    path.join(frozenDir, 'stock_analysis.db-wal'),
    path.join(archiveDataDir, 'stock_analysis.db-wal')
  );

  // 不 mock child_process：把打包 backend 位置替换为可执行 wrapper
  //（真实 python stdlib guard 子进程），spawn 边界保持 fail-closed 语义；
  // packaged 可执行文件本体由 Windows 验收作业单独覆盖。
  const resourcesPath = fixture.resourcesPath;
  const pythonPath = resolveTestPython();
  const repoRoot = path.join(__dirname, '..', '..', '..');
  const backendDir = path.join(resourcesPath, 'backend', 'stock_analysis');
  fs.mkdirSync(backendDir, { recursive: true });
  const wrapperPath = path.join(backendDir, 'stock_analysis.exe');
  // fixture 可能已创建同名占位（无执行位）：显式 chmod 覆盖。
  fs.writeFileSync(
    wrapperPath,
    `#!/bin/sh\nexec "${pythonPath}" "${path.join(repoRoot, 'scripts', 'desktop_db_guard_entry.py')}" "$@"\n`
  );
  fs.chmodSync(wrapperPath, 0o755);
  const mainModule = loadMainModule(t, {
    platform: 'win32',
    resourcesPath,
    app: {
      isPackaged: true,
      getVersion: () => '3.21.0',
      getPath: (name) => {
        if (name === 'exe') {
          return path.join(fixture.appDir, 'Daily Stock Analysis.exe');
        }
        return fixture.userDataDir;
      },
    },
  });
  t.after(() => {
    fs.rmSync(tempRoot, { recursive: true, force: true });
  });

  // 预热 + 直接断言真实 guard CLI 行为（同步执行规避首次创建可执行
  // 文件的 launch 时序抖动；身份断言走完整 python stdlib 链路）。
  const probe = require('node:child_process').spawnSync(wrapperPath, [
    '--desktop-db-identity-check',
    path.join(fixture.archiveRoot, 'in-app-update', 'data', 'stock_analysis.db'),
    '--desktop-db-identity-report',
    path.join(fixture.userDataDir, 'probe-report.json'),
  ], { encoding: 'utf-8', timeout: 60000 });
  assert.equal(probe.error, undefined, `guard probe failed: ${probe.error && probe.error.code}`);
  assert.equal(probe.status, 0, `guard probe exit ${probe.status}: ${(probe.stderr || '').slice(0, 200)}`);
  const probeReport = JSON.parse(fs.readFileSync(path.join(fixture.userDataDir, 'probe-report.json'), 'utf-8'));
  assert.equal(probeReport.valid, true);
  assert.equal(probeReport.analysis_history_count, 2);
  const restoreResult = await mainModule.restorePackagedRuntimeStateFromBackup();
  assert.equal(restoreResult.blocked, false, restoreResult.blockedReason);
  const targetDbPath = path.join(fixture.appDir, 'data', 'stock_analysis.db');
  assert.ok(fs.existsSync(targetDbPath));
  // 逻辑快照单文件落位：目标无 sidecar。
  assert.equal(fs.existsSync(`${targetDbPath}-wal`), false);
  // 规格第 84 行：已验证的 archive 快照独立保留；archive-only 场景
  // 以独立 consumed 标记解除活动意图（manifest 本就缺失，不补写）。
  assert.equal(
    fs.existsSync(path.join(fixture.archiveRoot, 'in-app-update', 'runtime-state.json.consumed')),
    true
  );
  assert.equal(fs.existsSync(path.join(fixture.archiveRoot, 'in-app-update', 'data', 'stock_analysis.db')), true);
});

// R3 回归：raw 原始组保留、legacy 清单重试、连续同 profile 更新。
test('consume retains the raw archive group and only writes the marker', async (t) => {
  const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'dsa-restore-raw-retain-'));
  const fixture = createWindowsRestoreFixture(tempRoot);
  const archiveDataDir = path.join(fixture.archiveRoot, 'in-app-update', 'data');
  fs.mkdirSync(archiveDataDir, { recursive: true });
  // 真实旧库形态（主库+WAL 原始组）写入 archive。
  const frozenDir = buildRealSqliteFixture(archiveDataDir, 'rawkeep');
  fs.copyFileSync(path.join(frozenDir, 'stock_analysis.db'), path.join(archiveDataDir, 'stock_analysis.db'));
  fs.copyFileSync(path.join(frozenDir, 'stock_analysis.db-wal'), path.join(archiveDataDir, 'stock_analysis.db-wal'));
  const rawDbSha = fileSha256(path.join(archiveDataDir, 'stock_analysis.db'));
  const rawWalSha = fileSha256(path.join(archiveDataDir, 'stock_analysis.db-wal'));

  const mainModule = createWindowsRestoreModule(t, fixture, createGuardSpawner());
  t.after(() => {
    fs.rmSync(tempRoot, { recursive: true, force: true });
  });

  const restoreResult = await mainModule.restorePackagedRuntimeStateFromBackup();
  assert.equal(restoreResult.blocked, false, restoreResult.blockedReason);
  // 原始组字节保持不变（独立保留），只写独立 consumed 标记。
  assert.equal(fileSha256(path.join(archiveDataDir, 'stock_analysis.db')), rawDbSha);
  assert.equal(fileSha256(path.join(archiveDataDir, 'stock_analysis.db-wal')), rawWalSha);
  assert.equal(fs.existsSync(path.join(fixture.archiveRoot, 'in-app-update', 'runtime-state.json.consumed')), true);
});

test('legacy update-root manifest retries after a failed attempt and still restores', async (t) => {
  const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'dsa-restore-legacy-retry-'));
  const fixture = createWindowsRestoreFixture(tempRoot);
  const backupDbPath = path.join(fixture.backupRoot, 'data', 'stock_analysis.db');
  fs.mkdirSync(path.dirname(backupDbPath), { recursive: true });
  fs.writeFileSync(backupDbPath, 'legacy-db-bytes');
  fs.writeFileSync(
    path.join(fixture.backupRoot, 'runtime-state.json'),
    JSON.stringify({ appVersion: '3.20.0', files: [path.join('data', 'stock_analysis.db')] }),
    'utf-8'
  );

  // 第一次：身份校验通过但逻辑快照失败（例如目标卷暂时只读）；
  // legacy guard 读工作副本路径，注入按全部 snapshot 请求失败。
  const failFirst = createGuardSpawner({ snapshotFailAll: true });
  const firstModule = createWindowsRestoreModule(t, fixture, failFirst);
  const firstResult = await firstModule.restorePackagedRuntimeStateFromBackup();
  assert.equal(firstResult.blocked, true);
  assert.equal(fs.existsSync(backupDbPath), true);

  // 第二次（同 profile 重试）：快照成功，legacy 位置恢复照常完成。
  const retryModule = createWindowsRestoreModule(t, fixture, createGuardSpawner());
  const retryResult = await retryModule.restorePackagedRuntimeStateFromBackup();
  assert.equal(retryResult.blocked, false, retryResult.blockedReason);
  assert.ok(fs.existsSync(path.join(fixture.appDir, 'data', 'stock_analysis.db')));
  // 兼容位置整体保留：原始组字节原地可检索（嵌套 nsis-preinstall
  // source 同样不得被递归父目录删除波及），活动意图由独立 consumed
  // 标记解除，不会重复恢复。
  assert.equal(fs.existsSync(fixture.backupRoot), true);
  assert.equal(
    fs.existsSync(path.join(fixture.backupRoot, 'runtime-state.json.consumed')),
    true
  );
  assert.equal(fs.readFileSync(backupDbPath, 'utf-8'), 'legacy-db-bytes');
});

test('consecutive same-profile updates keep applying the newest archive without deleting retained ones', async (t) => {
  const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'dsa-restore-second-update-'));
  const fixture = createWindowsRestoreFixture(tempRoot);
  // 第一轮：发布 v1 archive（in-app-update）。
  const v1Db = path.join(fixture.archiveRoot, 'in-app-update', 'data', 'stock_analysis.db');
  fs.mkdirSync(path.dirname(v1Db), { recursive: true });
  fs.writeFileSync(v1Db, 'archive-v1-bytes');
  fs.writeFileSync(
    path.join(fixture.archiveRoot, 'in-app-update', 'runtime-state.json'),
    JSON.stringify({ appVersion: '3.20.0', source: 'in-app-update', files: [path.join('data', 'stock_analysis.db')] }),
    'utf-8'
  );

  const mainModule = createWindowsRestoreModule(t, fixture, createGuardSpawner());
  t.after(() => {
    fs.rmSync(tempRoot, { recursive: true, force: true });
  });
  const first = await mainModule.restorePackagedRuntimeStateFromBackup();
  assert.equal(first.blocked, false);
  assert.ok(fileBytes(path.join(fixture.appDir, 'data', 'stock_analysis.db')).equals(guardLogicalSnapshotBytes()));

  // 第二轮：发布 v2 archive（NSIS preinstall，较新证据优先）并再次恢复。
  const v2Db = path.join(fixture.archiveRoot, 'nsis-preinstall', 'data', 'stock_analysis.db');
  fs.mkdirSync(path.dirname(v2Db), { recursive: true });
  fs.writeFileSync(v2Db, 'archive-v2-bytes');
  fs.writeFileSync(
    path.join(fixture.archiveRoot, 'nsis-preinstall', 'runtime-state.json'),
    JSON.stringify({ appVersion: '3.21.0', source: 'nsis-preinstall', files: [path.join('data', 'stock_analysis.db')] }),
    'utf-8'
  );
  const second = await mainModule.restorePackagedRuntimeStateFromBackup();
  assert.equal(second.blocked, false, second.blockedReason);
  // 有效目标优先：v2 archive 保留，不改写已恢复的目标库。
  const targetDbPath = path.join(fixture.appDir, 'data', 'stock_analysis.db');
  assert.ok(fs.existsSync(targetDbPath), 'target database survived the second pass');
  assert.ok(fileBytes(targetDbPath).equals(guardLogicalSnapshotBytes()), 'target keeps first-pass logical bytes');
  // v1 archive 的库快照与原始字节保留（消费标记各归各）。
  assert.equal(fs.readFileSync(v1Db, 'utf-8'), 'archive-v1-bytes');
  assert.equal(fs.existsSync(path.join(fixture.archiveRoot, 'in-app-update', 'runtime-state.json.consumed')), true);
  assert.equal(fs.existsSync(path.join(fixture.archiveRoot, 'nsis-preinstall', 'runtime-state.json.consumed')), true);
});

// R3 精确回放对应断言：active intent 的权威性与 .env 失败阻断。
test('active pointer to a missing archive blocks instead of falling back to an older generation', async (t) => {
  const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'dsa-restore-pointer-missing-'));
  const fixture = createWindowsRestoreFixture(tempRoot);
  // 旧代 archive（不得被静默选中）。
  const olderDb = path.join(fixture.archiveRoot, 'in-app-update', 'data', 'stock_analysis.db');
  fs.mkdirSync(path.dirname(olderDb), { recursive: true });
  fs.writeFileSync(olderDb, 'older-generation-bytes');
  fs.writeFileSync(
    path.join(fixture.archiveRoot, 'in-app-update', 'runtime-state.json'),
    JSON.stringify({ appVersion: '3.19.0', source: 'in-app-update', files: [path.join('data', 'stock_analysis.db')] }),
    'utf-8'
  );
  // 指针指向缺失的 nsis-preinstall。
  fs.writeFileSync(path.join(fixture.archiveRoot, 'active-intent.txt'), 'nsis-preinstall-missing');

  const mainModule = createWindowsRestoreModule(t, fixture);
  t.after(() => {
    fs.rmSync(tempRoot, { recursive: true, force: true });
  });

  const result = await mainModule.restorePackagedRuntimeStateFromBackup();
  assert.equal(result.blocked, true, result.blockedReason);
  assert.match(result.blockedReason, /active intent/i);
  // 旧代 archive 原样保留，目标无库落位。
  assert.equal(fs.existsSync(olderDb), true);
  assert.equal(fs.existsSync(path.join(fixture.appDir, 'data', 'stock_analysis.db')), false);
});

test('active pointer to a valid archive without manifest restores the newest generation', async (t) => {
  const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'dsa-restore-pointer-valid-'));
  const fixture = createWindowsRestoreFixture(tempRoot);
  // 旧代在场，指针指向最新（marker 丢失但主库完整）。
  const olderDb = path.join(fixture.archiveRoot, 'in-app-update', 'data', 'stock_analysis.db');
  fs.mkdirSync(path.dirname(olderDb), { recursive: true });
  fs.writeFileSync(olderDb, 'older-generation-bytes');
  fs.writeFileSync(
    path.join(fixture.archiveRoot, 'in-app-update', 'runtime-state.json'),
    JSON.stringify({ appVersion: '3.19.0', source: 'in-app-update', files: [path.join('data', 'stock_analysis.db')] }),
    'utf-8'
  );
  const newestDb = path.join(fixture.archiveRoot, 'nsis-preinstall', 'data', 'stock_analysis.db');
  fs.mkdirSync(path.dirname(newestDb), { recursive: true });
  fs.writeFileSync(newestDb, 'newest-generation-bytes');
  fs.writeFileSync(path.join(fixture.archiveRoot, 'active-intent.txt'), 'nsis-preinstall');

  const mainModule = createWindowsRestoreModule(t, fixture, createGuardSpawner());
  t.after(() => {
    fs.rmSync(tempRoot, { recursive: true, force: true });
  });

  const result = await mainModule.restorePackagedRuntimeStateFromBackup();
  assert.equal(result.blocked, false, result.blockedReason);
  const targetDbPath = path.join(fixture.appDir, 'data', 'stock_analysis.db');
  assert.ok(fileBytes(targetDbPath).equals(guardLogicalSnapshotBytes()));
  assert.equal(fs.existsSync(olderDb), true);
});

test('required .env restore failure blocks startup and keeps the archive for retry', async (t) => {
  const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'dsa-restore-envfail-'));
  const fixture = createWindowsRestoreFixture(tempRoot);
  const backupDbPath = path.join(fixture.backupRoot, 'data', 'stock_analysis.db');
  fs.mkdirSync(path.dirname(backupDbPath), { recursive: true });
  fs.writeFileSync(backupDbPath, 'legacy-db-bytes');
  const backupEnvPath = path.join(fixture.backupRoot, '.env');
  fs.writeFileSync(backupEnvPath, 'real-config\n', 'utf-8');
  fs.writeFileSync(
    path.join(fixture.backupRoot, 'runtime-state.json'),
    JSON.stringify({ appVersion: '3.20.0', files: ['.env', path.join('data', 'stock_analysis.db')] }),
    'utf-8'
  );

  const mainModule = createWindowsRestoreModule(t, fixture);
  const originalCopyFileSync = fs.copyFileSync;
  fs.copyFileSync = (source, target) => {
    if (String(source).endsWith('.env')) {
      throw new Error('env transient failure');
    }
    return originalCopyFileSync(source, target);
  };
  t.after(() => {
    fs.copyFileSync = originalCopyFileSync;
    fs.rmSync(tempRoot, { recursive: true, force: true });
  });

  const restoreResult = await mainModule.restorePackagedRuntimeStateFromBackup();
  // .env 失败阻断普通启动（示例 .env 不得在重试时错误胜出）。
  assert.equal(restoreResult.blocked, true);
  assert.match(restoreResult.blockedReason, /\.env/);
  // archive 与原 .env 原样保留供重试。
  assert.equal(fs.readFileSync(backupEnvPath, 'utf-8'), 'real-config\n');
  assert.equal(fs.existsSync(path.join(fixture.appDir, '.env')), false);
  assert.equal(fs.existsSync(backupDbPath), true);
});

// R5 回归（blocker 1）：markerless archive 只剩孤立 sidecar 时必须在
// 扫描期阻断——目标缺失的安装不得以可写后端启动到缺失的库上。
test('markerless archive with only orphan sidecars blocks instead of a silent noop', async (t) => {
  const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'dsa-restore-orphan-sidecar-'));
  const fixture = createWindowsRestoreFixture(tempRoot);
  const archiveDataDir = path.join(fixture.archiveRoot, 'in-app-update', 'data');
  fs.mkdirSync(archiveDataDir, { recursive: true });
  fs.writeFileSync(path.join(archiveDataDir, 'stock_analysis.db-wal'), 'orphan-wal-bytes');
  fs.writeFileSync(path.join(archiveDataDir, 'stock_analysis.db-shm'), 'orphan-shm-bytes');

  const mainModule = createWindowsRestoreModule(t, fixture);
  t.after(() => {
    fs.rmSync(tempRoot, { recursive: true, force: true });
  });

  const result = await mainModule.restorePackagedRuntimeStateFromBackup();
  assert.equal(result.blocked, true, result.blockedReason);
  assert.match(result.blockedReason, /orphan SQLite sidecars/i);
  // 孤立证据原样保留，目标无库落位。
  assert.equal(fs.existsSync(path.join(archiveDataDir, 'stock_analysis.db-wal')), true);
  assert.equal(fs.existsSync(path.join(fixture.appDir, 'data', 'stock_analysis.db')), false);
});

// R5 回归：指针指向的 archive 已消费 → 活动意图解除，扫描到此终止，
// 绝不回退到更旧代 archive。
test('consumed authoritative pointer ends selection without falling back to older archives', async (t) => {
  const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'dsa-restore-pointer-consumed-'));
  const fixture = createWindowsRestoreFixture(tempRoot);
  // 旧代在场（不得被静默选中）。
  const olderDb = path.join(fixture.archiveRoot, 'in-app-update', 'data', 'stock_analysis.db');
  fs.mkdirSync(path.dirname(olderDb), { recursive: true });
  fs.writeFileSync(olderDb, 'older-generation-bytes');
  fs.writeFileSync(
    path.join(fixture.archiveRoot, 'in-app-update', 'runtime-state.json'),
    JSON.stringify({ appVersion: '3.19.0', source: 'in-app-update', files: [path.join('data', 'stock_analysis.db')] }),
    'utf-8'
  );
  // 指针指向已消费的 nsis-preinstall。
  const consumedDir = path.join(fixture.archiveRoot, 'nsis-preinstall');
  fs.mkdirSync(consumedDir, { recursive: true });
  fs.writeFileSync(
    path.join(consumedDir, 'runtime-state.json'),
    JSON.stringify({ appVersion: '3.21.0', source: 'nsis-preinstall', files: [path.join('data', 'stock_analysis.db')] }),
    'utf-8'
  );
  fs.writeFileSync(path.join(consumedDir, 'runtime-state.json.consumed'), 'consumed');
  fs.writeFileSync(path.join(fixture.archiveRoot, 'active-intent.txt'), 'nsis-preinstall');

  const mainModule = createWindowsRestoreModule(t, fixture);
  t.after(() => {
    fs.rmSync(tempRoot, { recursive: true, force: true });
  });

  const result = await mainModule.restorePackagedRuntimeStateFromBackup();
  assert.equal(result.blocked, false, result.blockedReason);
  // 无恢复发生：旧代未应用，目标无库落位，旧代原样保留。
  assert.equal(result.backupRoot, null);
  assert.equal(fs.readFileSync(olderDb, 'utf-8'), 'older-generation-bytes');
  assert.equal(fs.existsSync(path.join(fixture.appDir, 'data', 'stock_analysis.db')), false);
});

// R5 回归：空/非法指针是显式残缺证据 → 阻断，绝不落到旧代。
test('empty active-intent pointer blocks instead of falling through to older archives', async (t) => {
  const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'dsa-restore-pointer-empty-'));
  const fixture = createWindowsRestoreFixture(tempRoot);
  const olderDb = path.join(fixture.archiveRoot, 'in-app-update', 'data', 'stock_analysis.db');
  fs.mkdirSync(path.dirname(olderDb), { recursive: true });
  fs.writeFileSync(olderDb, 'older-generation-bytes');
  fs.writeFileSync(
    path.join(fixture.archiveRoot, 'in-app-update', 'runtime-state.json'),
    JSON.stringify({ appVersion: '3.19.0', source: 'in-app-update', files: [path.join('data', 'stock_analysis.db')] }),
    'utf-8'
  );
  fs.writeFileSync(path.join(fixture.archiveRoot, 'active-intent.txt'), '');

  const mainModule = createWindowsRestoreModule(t, fixture);
  t.after(() => {
    fs.rmSync(tempRoot, { recursive: true, force: true });
  });

  const result = await mainModule.restorePackagedRuntimeStateFromBackup();
  assert.equal(result.blocked, true, result.blockedReason);
  assert.match(result.blockedReason, /active intent/i);
  assert.equal(fs.readFileSync(olderDb, 'utf-8'), 'older-generation-bytes');
  assert.equal(fs.existsSync(path.join(fixture.appDir, 'data', 'stock_analysis.db')), false);
});

// R5 回归（消息 e166）：指针指向缺失 archive 时，独立有效的目标库
// 必须先验证并保持权威——不得在目标身份得到验证之前被阻断。
test('valid target stays authoritative when the pointed archive is missing', async (t) => {
  const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'dsa-restore-pointer-valid-target-'));
  const fixture = createWindowsRestoreFixture(tempRoot);
  fs.mkdirSync(fixture.archiveRoot, { recursive: true });
  fs.writeFileSync(path.join(fixture.archiveRoot, 'active-intent.txt'), 'nsis-preinstall-missing');
  // 目标库独立有效（假 SQLite magic + mock guard 通过）。
  const targetDbPath = writeFakeSqliteDatabase(path.join(fixture.appDir, 'data'), 'valid-target');
  const targetDbSha = fileSha256(targetDbPath);

  const mainModule = createWindowsRestoreModule(t, fixture);
  t.after(() => {
    fs.rmSync(tempRoot, { recursive: true, force: true });
  });

  const result = await mainModule.restorePackagedRuntimeStateFromBackup();
  assert.equal(result.blocked, false, result.blockedReason);
  assert.ok(result.skipped.some((reason) => String(reason).includes('existing readable target database')));
  // 目标字节保持权威；缺失的 pointed archive 不构成回退理由。
  assert.equal(fileSha256(targetDbPath), targetDbSha);
});

// R5 回归（blocker 2）：目标有效但必需 .env 缺失（首次恢复临时失败
// 的现场）时，retry 必须从同一 archive 补齐 .env 后才解除活动意图。
test('target-valid retry restores the declared .env from the same archive before consuming', async (t) => {
  const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'dsa-restore-env-retry-archive-'));
  const fixture = createWindowsRestoreFixture(tempRoot);
  const archiveDir = path.join(fixture.archiveRoot, 'in-app-update');
  const archiveDataDir = path.join(archiveDir, 'data');
  fs.mkdirSync(archiveDataDir, { recursive: true });
  fs.writeFileSync(path.join(archiveDataDir, 'stock_analysis.db'), 'archived-db-bytes');
  fs.writeFileSync(path.join(archiveDir, '.env'), 'REAL_FIXTURE_CONFIG=restored\n', 'utf-8');
  fs.writeFileSync(
    path.join(archiveDir, 'runtime-state.json'),
    JSON.stringify({ appVersion: '3.20.0', source: 'in-app-update', files: ['.env', path.join('data', 'stock_analysis.db')] }),
    'utf-8'
  );
  // 目标库独立有效；.env 缺失（首次失败后未生成示例）。
  const targetDbPath = writeFakeSqliteDatabase(path.join(fixture.appDir, 'data'), 'valid-target');
  const targetDbSha = fileSha256(targetDbPath);

  const mainModule = createWindowsRestoreModule(t, fixture);
  t.after(() => {
    fs.rmSync(tempRoot, { recursive: true, force: true });
  });

  const result = await mainModule.restorePackagedRuntimeStateFromBackup();
  assert.equal(result.blocked, false, result.blockedReason);
  assert.ok(result.restored.includes('.env'), `expected .env in restored: ${result.restored.join(', ')}`);
  assert.equal(fs.readFileSync(path.join(fixture.appDir, '.env'), 'utf-8'), 'REAL_FIXTURE_CONFIG=restored\n');
  // 目标库保持权威（未被 archive 覆写），全部成功后才解除意图。
  assert.equal(fileSha256(targetDbPath), targetDbSha);
  assert.equal(fs.existsSync(path.join(archiveDir, 'runtime-state.json.consumed')), true);
});

// legacy 兼容位置与持久 archive 的 retry 走同一路径行为（任务要求的
// retry-time exact assertion）。
test('target-valid retry restores the declared .env from the legacy root the same way', async (t) => {
  const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'dsa-restore-env-retry-legacy-'));
  const fixture = createWindowsRestoreFixture(tempRoot);
  fs.mkdirSync(path.join(fixture.backupRoot, 'data'), { recursive: true });
  fs.writeFileSync(path.join(fixture.backupRoot, 'data', 'stock_analysis.db'), 'legacy-db-bytes');
  fs.writeFileSync(path.join(fixture.backupRoot, '.env'), 'REAL_FIXTURE_CONFIG=legacy\n', 'utf-8');
  fs.writeFileSync(
    path.join(fixture.backupRoot, 'runtime-state.json'),
    JSON.stringify({ appVersion: '3.20.0', files: ['.env', path.join('data', 'stock_analysis.db')] }),
    'utf-8'
  );
  const targetDbPath = writeFakeSqliteDatabase(path.join(fixture.appDir, 'data'), 'valid-target');
  const targetDbSha = fileSha256(targetDbPath);

  const mainModule = createWindowsRestoreModule(t, fixture);
  t.after(() => {
    fs.rmSync(tempRoot, { recursive: true, force: true });
  });

  const result = await mainModule.restorePackagedRuntimeStateFromBackup();
  assert.equal(result.blocked, false, result.blockedReason);
  assert.ok(result.restored.includes('.env'));
  assert.equal(fs.readFileSync(path.join(fixture.appDir, '.env'), 'utf-8'), 'REAL_FIXTURE_CONFIG=legacy\n');
  assert.equal(fileSha256(targetDbPath), targetDbSha);
  assert.equal(fs.existsSync(path.join(fixture.backupRoot, 'runtime-state.json.consumed')), true);
});

// R5 回归（消息 e166）：目标有效 + .env 复制失败 → 阻断、不消费、
// 不生成示例 .env，archive 的 .env 原样保留供下次重试。
test('target-valid retry blocks on .env copy failure without consuming', async (t) => {
  const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'dsa-restore-env-retry-fail-'));
  const fixture = createWindowsRestoreFixture(tempRoot);
  const archiveDir = path.join(fixture.archiveRoot, 'in-app-update');
  fs.mkdirSync(path.join(archiveDir, 'data'), { recursive: true });
  fs.writeFileSync(path.join(archiveDir, 'data', 'stock_analysis.db'), 'archived-db-bytes');
  fs.writeFileSync(path.join(archiveDir, '.env'), 'REAL_FIXTURE_CONFIG=kept\n', 'utf-8');
  fs.writeFileSync(
    path.join(archiveDir, 'runtime-state.json'),
    JSON.stringify({ appVersion: '3.20.0', source: 'in-app-update', files: ['.env', path.join('data', 'stock_analysis.db')] }),
    'utf-8'
  );
  writeFakeSqliteDatabase(path.join(fixture.appDir, 'data'), 'valid-target');

  const mainModule = createWindowsRestoreModule(t, fixture);
  const originalCopyFileSync = fs.copyFileSync;
  fs.copyFileSync = (source, target, ...args) => {
    if (String(target).endsWith('.env')) {
      throw new Error('synthetic temporary copy failure');
    }
    return originalCopyFileSync(source, target, ...args);
  };
  t.after(() => {
    fs.copyFileSync = originalCopyFileSync;
    fs.rmSync(tempRoot, { recursive: true, force: true });
  });

  const result = await mainModule.restorePackagedRuntimeStateFromBackup();
  assert.equal(result.blocked, true, result.blockedReason);
  assert.match(result.blockedReason, /\.env/);
  // 不消费、不生成示例 .env、archive 配置原样保留。
  assert.equal(fs.existsSync(path.join(archiveDir, 'runtime-state.json.consumed')), false);
  assert.equal(fs.existsSync(path.join(fixture.appDir, '.env')), false);
  assert.equal(fs.readFileSync(path.join(archiveDir, '.env'), 'utf-8'), 'REAL_FIXTURE_CONFIG=kept\n');
});

// R5 回归：真实 SQLite markerless 孤立 WAL（dev python guard 端到端）。
test('end-to-end real SQLite markerless orphan WAL blocks with the dev python guard', async (t) => {
  // t.skip 不会中止用例体（Node 20）：必须 return 才能在 Windows 跳过。
  if (process.platform === 'win32') {
    return t.skip('shebang wrapper requires a POSIX executable-launch boundary');
  }
  const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'dsa-desktop-e2e-orphan-wal-'));
  const fixture = createWindowsRestoreFixture(tempRoot);
  const archiveDataDir = path.join(fixture.archiveRoot, 'in-app-update', 'data');
  const frozenDir = buildRealSqliteFixture(archiveDataDir, 'e2e-orphan');
  fs.copyFileSync(path.join(frozenDir, 'stock_analysis.db'), path.join(archiveDataDir, 'stock_analysis.db'));
  fs.copyFileSync(
    path.join(frozenDir, 'stock_analysis.db-wal'),
    path.join(archiveDataDir, 'stock_analysis.db-wal')
  );
  const orphanWalSha = fileSha256(path.join(archiveDataDir, 'stock_analysis.db-wal'));
  // markerless 孤立现场：主库缺失，只剩真实 WAL。
  fs.unlinkSync(path.join(archiveDataDir, 'stock_analysis.db'));

  const resourcesPath = fixture.resourcesPath;
  const pythonPath = resolveTestPython();
  const repoRoot = path.join(__dirname, '..', '..', '..');
  const backendDir = path.join(resourcesPath, 'backend', 'stock_analysis');
  fs.mkdirSync(backendDir, { recursive: true });
  const wrapperPath = path.join(backendDir, 'stock_analysis.exe');
  fs.writeFileSync(
    wrapperPath,
    `#!/bin/sh\nexec "${pythonPath}" "${path.join(repoRoot, 'scripts', 'desktop_db_guard_entry.py')}" "$@"\n`
  );
  fs.chmodSync(wrapperPath, 0o755);
  const mainModule = loadMainModule(t, {
    platform: 'win32',
    resourcesPath,
    app: {
      isPackaged: true,
      getVersion: () => '3.21.0',
      getPath: (name) => {
        if (name === 'exe') {
          return path.join(fixture.appDir, 'Daily Stock Analysis.exe');
        }
        return fixture.userDataDir;
      },
    },
  });
  t.after(() => {
    fs.rmSync(tempRoot, { recursive: true, force: true });
  });

  const result = await mainModule.restorePackagedRuntimeStateFromBackup();
  // 真实孤立 WAL 在扫描期阻断，绝不启动到缺失库上。
  assert.equal(result.blocked, true, result.blockedReason);
  assert.match(result.blockedReason, /orphan SQLite sidecars/i);
  assert.equal(fs.existsSync(path.join(archiveDataDir, 'stock_analysis.db-wal')), true);
  assert.equal(fileSha256(path.join(archiveDataDir, 'stock_analysis.db-wal')), orphanWalSha);
  assert.equal(fs.existsSync(path.join(fixture.appDir, 'data', 'stock_analysis.db')), false);
});

// R6 回归（反例 1）：声明验证先于任何保留/工作副本动作；legacy 原始
// 目录零改动（guard 读一次性工作副本），修复后重试从原始字节恢复。
test('legacy declared-missing first blocks without residue then repair restores from untouched bytes', async (t) => {
  const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'dsa-restore-legacy-declared-'));
  const fixture = createWindowsRestoreFixture(tempRoot);
  const backupDbPath = path.join(fixture.backupRoot, 'data', 'stock_analysis.db');
  fs.mkdirSync(path.dirname(backupDbPath), { recursive: true });
  fs.writeFileSync(backupDbPath, 'legacy-main-bytes');
  const backupWalPath = `${backupDbPath}-wal`;
  const backupShmPath = `${backupDbPath}-shm`;
  fs.writeFileSync(backupWalPath, 'legacy-wal-bytes');
  fs.writeFileSync(backupShmPath, 'legacy-shm-bytes');
  fs.writeFileSync(
    path.join(fixture.backupRoot, 'runtime-state.json'),
    JSON.stringify({
      appVersion: '3.20.0',
      files: [path.join('data', 'stock_analysis.db'), path.join('data', 'stock_analysis.db-wal'), path.join('data', 'stock_analysis.db-shm')],
    }),
    'utf-8'
  );
  const originalHashes = [backupDbPath, backupWalPath, backupShmPath].map(fileSha256);

  // 第一次：声明的 WAL/SHM 缺失（挪出模拟损坏）→ 阻断且不产生任何
  // 保留物（无 raw-retained、无工作副本残留）。
  fs.renameSync(backupWalPath, `${tempRoot}-recovered-wal`);
  fs.renameSync(backupShmPath, `${tempRoot}-recovered-shm`);
  const firstModule = createWindowsRestoreModule(t, fixture);
  const firstResult = await firstModule.restorePackagedRuntimeStateFromBackup();
  assert.equal(firstResult.blocked, true, firstResult.blockedReason);
  assert.match(firstResult.blockedReason, /missing the declared database file/);
  assert.equal(fs.existsSync(path.join(fixture.archiveRoot, 'raw-retained-.dsa-desktop-update-backup')), false);
  const archiveEntriesAfterBlock = fs.existsSync(fixture.archiveRoot)
    ? fs.readdirSync(fixture.archiveRoot)
    : [];
  assert.equal(
    archiveEntriesAfterBlock.filter((entry) => entry.startsWith('legacy-guard-work-')).length,
    0
  );

  // 第二次：修复提供确切 WAL/SHM → 从未动过的原始字节恢复
  //（身份校验与源组保全下沉到 Python 快照入口）。
  fs.renameSync(`${tempRoot}-recovered-wal`, backupWalPath);
  fs.renameSync(`${tempRoot}-recovered-shm`, backupShmPath);
  const retryModule = createWindowsRestoreModule(t, fixture, createGuardSpawner());
  const retryResult = await retryModule.restorePackagedRuntimeStateFromBackup();
  assert.equal(retryResult.blocked, false, retryResult.blockedReason);
  const targetDbPath = path.join(fixture.appDir, 'data', 'stock_analysis.db');
  assert.ok(fs.existsSync(targetDbPath));
  // 原始三件字节零改动（main/WAL 本就不变，私有工作副本方案连 SHM 都不改写）。
  assert.deepEqual([backupDbPath, backupWalPath, backupShmPath].map(fileSha256), originalHashes);
  assert.equal(
    fs.existsSync(fixture.archiveRoot)
      ? fs.readdirSync(fixture.archiveRoot).filter((entry) => entry.startsWith('legacy-guard-work-')).length
      : 0,
    0
  );
  t.after(() => {
    fs.rmSync(tempRoot, { recursive: true, force: true });
  });
});

// R6 回归（反例 1）：恢复快照失败 fail closed——阻断、原地三件
// 字节不变、无库落位、无工作副本残留。复制故障断言已下沉到 Python
// （tests/test_desktop_db_guard.py 的 source-copy-failed 回归），此处
// 守住 JS 侧对快照失败的阻断语义（snapshotFailAll 模拟快照侧故障）。
test('restore snapshot failure blocks and leaves the original group untouched', async (t) => {
  const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'dsa-restore-legacy-workfail-'));
  const fixture = createWindowsRestoreFixture(tempRoot);
  const backupDbPath = path.join(fixture.backupRoot, 'data', 'stock_analysis.db');
  fs.mkdirSync(path.dirname(backupDbPath), { recursive: true });
  fs.writeFileSync(backupDbPath, 'legacy-main-bytes');
  fs.writeFileSync(`${backupDbPath}-wal`, 'legacy-wal-bytes');
  fs.writeFileSync(`${backupDbPath}-shm`, 'legacy-shm-bytes');
  fs.writeFileSync(
    path.join(fixture.backupRoot, 'runtime-state.json'),
    JSON.stringify({ appVersion: '3.20.0', files: [path.join('data', 'stock_analysis.db')] }),
    'utf-8'
  );
  const originalHashes = [backupDbPath, `${backupDbPath}-wal`, `${backupDbPath}-shm`].map(fileSha256);

  const mainModule = createWindowsRestoreModule(t, fixture, createGuardSpawner({ snapshotFailAll: true }));
  t.after(() => {
    fs.rmSync(tempRoot, { recursive: true, force: true });
  });

  const result = await mainModule.restorePackagedRuntimeStateFromBackup();
  assert.equal(result.blocked, true, result.blockedReason);
  assert.match(result.blockedReason, /could not be verified and snapshotted/);
  // 原地三件字节保持原样（包括 SHM），无库落位，无工作副本残留。
  assert.deepEqual([backupDbPath, `${backupDbPath}-wal`, `${backupDbPath}-shm`].map(fileSha256), originalHashes);
  assert.equal(fs.existsSync(path.join(fixture.appDir, 'data', 'stock_analysis.db')), false);
  assert.equal(
    fs.existsSync(fixture.archiveRoot)
      ? fs.readdirSync(fixture.archiveRoot).filter((entry) => entry.startsWith('legacy-guard-work-')).length
      : 0,
    0
  );
});

// R6 回归（反例 2）：consumed 旧指针之后发布的 pending in-app archive
// （backedAt 晚于消费时刻）接管权威——live 库缺失时恢复新快照，
// 绝不出现无库可写启动遮蔽真实 B。
test('consumed pointer is superseded by a newer pending in-app archive', async (t) => {
  const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'dsa-restore-pointer-supersede-'));
  const fixture = createWindowsRestoreFixture(tempRoot);
  // 旧指针指向的 NSIS archive（已消费）。
  const oldArchive = path.join(fixture.archiveRoot, 'nsis-preinstall-1');
  fs.mkdirSync(path.join(oldArchive, 'data'), { recursive: true });
  fs.writeFileSync(path.join(oldArchive, 'data', 'stock_analysis.db'), 'old-generation-bytes');
  fs.writeFileSync(
    path.join(oldArchive, 'runtime-state.json'),
    JSON.stringify({ appVersion: '3.20.0', source: 'nsis-preinstall', files: [path.join('data', 'stock_analysis.db')] }),
    'utf-8'
  );
  fs.writeFileSync(path.join(oldArchive, 'runtime-state.json.consumed'), '2026-12-18T00:00:00.000Z\n');
  fs.writeFileSync(path.join(fixture.archiveRoot, 'active-intent.txt'), 'nsis-preinstall-1');
  // 消费之后发布的新 in-app 快照（真实 B 的快照）。
  const inAppDir = path.join(fixture.archiveRoot, 'in-app-update');
  fs.mkdirSync(path.join(inAppDir, 'data'), { recursive: true });
  fs.writeFileSync(path.join(inAppDir, 'data', 'stock_analysis.db'), 'newer-in-app-bytes');
  fs.writeFileSync(
    path.join(inAppDir, 'runtime-state.json'),
    JSON.stringify({
      appVersion: '3.21.0',
      source: 'in-app-update',
      backedAt: '2026-12-18T01:00:00.000Z',
      files: [path.join('data', 'stock_analysis.db')],
    }),
    'utf-8'
  );

  // 发布后应用已更新到 3.22.0（真实时序：消费旧指针 → in-app 备份
  // → 更新安装 → 新版本首启时 live 库缺失）。
  const mainModule = createWindowsRestoreModule(t, fixture, createGuardSpawner(), {
    currentVersion: '3.22.0',
  });
  t.after(() => {
    fs.rmSync(tempRoot, { recursive: true, force: true });
  });

  const result = await mainModule.restorePackagedRuntimeStateFromBackup();
  assert.equal(result.blocked, false, result.blockedReason);
  const targetDbPath = path.join(fixture.appDir, 'data', 'stock_analysis.db');
  assert.ok(fileBytes(targetDbPath).equals(guardLogicalSnapshotBytes()), 'superseding archive restored');
  assert.equal(
    fs.existsSync(path.join(inAppDir, 'runtime-state.json.consumed')),
    true,
    'superseding archive consumed after restore'
  );
});

// R6 回归（反例 2）：consumed 指针 + 无更晚意图（in-app backedAt 更早
// 或已消费）→ 无待恢复，不回退旧代。
test('consumed pointer without a later in-app intent yields no pending restore', async (t) => {
  const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'dsa-restore-pointer-nolater-'));
  const fixture = createWindowsRestoreFixture(tempRoot);
  const oldArchive = path.join(fixture.archiveRoot, 'nsis-preinstall-1');
  fs.mkdirSync(path.join(oldArchive, 'data'), { recursive: true });
  fs.writeFileSync(path.join(oldArchive, 'data', 'stock_analysis.db'), 'old-generation-bytes');
  fs.writeFileSync(
    path.join(oldArchive, 'runtime-state.json'),
    JSON.stringify({ appVersion: '3.20.0', source: 'nsis-preinstall', files: [path.join('data', 'stock_analysis.db')] }),
    'utf-8'
  );
  fs.writeFileSync(path.join(oldArchive, 'runtime-state.json.consumed'), '2026-12-18T02:00:00.000Z\n');
  fs.writeFileSync(path.join(fixture.archiveRoot, 'active-intent.txt'), 'nsis-preinstall-1');
  // 同时代更早的 in-app（backedAt 早于消费时刻）——不接管。
  const inAppDir = path.join(fixture.archiveRoot, 'in-app-update');
  fs.mkdirSync(path.join(inAppDir, 'data'), { recursive: true });
  fs.writeFileSync(path.join(inAppDir, 'data', 'stock_analysis.db'), 'older-in-app-bytes');
  fs.writeFileSync(
    path.join(inAppDir, 'runtime-state.json'),
    JSON.stringify({
      appVersion: '3.19.0',
      source: 'in-app-update',
      backedAt: '2026-12-18T00:30:00.000Z',
      files: [path.join('data', 'stock_analysis.db')],
    }),
    'utf-8'
  );

  const mainModule = createWindowsRestoreModule(t, fixture);
  t.after(() => {
    fs.rmSync(tempRoot, { recursive: true, force: true });
  });

  const result = await mainModule.restorePackagedRuntimeStateFromBackup();
  assert.equal(result.blocked, false, result.blockedReason);
  assert.equal(result.backupRoot, null, 'no restore without a later intent');
  assert.equal(fs.readFileSync(path.join(inAppDir, 'data', 'stock_analysis.db'), 'utf-8'), 'older-in-app-bytes');
  assert.equal(fs.existsSync(path.join(fixture.appDir, 'data', 'stock_analysis.db')), false);
});

// R6 回归：应用内备份发布成功后写 authoritative 指针接管活动意图。
test('in-app backup publish writes the authoritative active intent', async (t) => {
  const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'dsa-backup-publish-intent-'));
  const fixture = createWindowsRestoreFixture(tempRoot);
  const mainModule = createWindowsRestoreModule(t, fixture, createGuardSpawner());
  writeFakeSqliteDatabase(path.join(fixture.appDir, 'data'), 'publish-intent-target');
  fs.writeFileSync(path.join(fixture.appDir, '.env'), 'publish-env\n', 'utf-8');
  t.after(() => {
    fs.rmSync(tempRoot, { recursive: true, force: true });
  });

  await mainModule.backupPackagedRuntimeState();
  const intentPath = path.join(fixture.archiveRoot, 'active-intent.txt');
  assert.equal(fs.existsSync(intentPath), true, 'publish must set the authoritative intent');
  assert.equal(fs.readFileSync(intentPath, 'utf-8').trim(), 'in-app-update');
});

// R6 回归（反例 3）：无指针 + 恰好一个未消费唯一命名 NSIS archive →
// 它是可证明当前的意图，绝不回退到更旧的固定 in-app 槽位。
test('uniquely named unconsumed NSIS archive wins over the older in-app slot without a pointer', async (t) => {
  const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'dsa-restore-unique-nsis-'));
  const fixture = createWindowsRestoreFixture(tempRoot);
  // 更旧的固定 in-app 槽位（unconsumed，不得被选中）。
  const inAppDir = path.join(fixture.archiveRoot, 'in-app-update');
  fs.mkdirSync(path.join(inAppDir, 'data'), { recursive: true });
  fs.writeFileSync(path.join(inAppDir, 'data', 'stock_analysis.db'), 'older-in-app-bytes');
  fs.writeFileSync(
    path.join(inAppDir, 'runtime-state.json'),
    JSON.stringify({ appVersion: '3.19.0', source: 'in-app-update', files: [path.join('data', 'stock_analysis.db')] }),
    'utf-8'
  );
  // 唯一命名 NSIS archive（最新，指针被删）。
  const uniqueDir = path.join(fixture.archiveRoot, 'nsis-preinstall-424242');
  fs.mkdirSync(path.join(uniqueDir, 'data'), { recursive: true });
  fs.writeFileSync(path.join(uniqueDir, 'data', 'stock_analysis.db'), 'latest-unique-bytes');
  fs.writeFileSync(
    path.join(uniqueDir, 'runtime-state.json'),
    JSON.stringify({ appVersion: '3.21.0', source: 'nsis-preinstall', files: [path.join('data', 'stock_analysis.db')] }),
    'utf-8'
  );

  const mainModule = createWindowsRestoreModule(t, fixture, createGuardSpawner());
  t.after(() => {
    fs.rmSync(tempRoot, { recursive: true, force: true });
  });

  const result = await mainModule.restorePackagedRuntimeStateFromBackup();
  assert.equal(result.blocked, false, result.blockedReason);
  assert.equal(path.basename(result.backupRoot || ''), 'nsis-preinstall-424242');
  const targetDbPath = path.join(fixture.appDir, 'data', 'stock_analysis.db');
  assert.ok(fileBytes(targetDbPath).equals(guardLogicalSnapshotBytes()));
  // 更旧 in-app 槽位原样保留、未被消费。
  assert.equal(fs.readFileSync(path.join(inAppDir, 'data', 'stock_analysis.db'), 'utf-8'), 'older-in-app-bytes');
  assert.equal(fs.existsSync(path.join(inAppDir, 'runtime-state.json.consumed')), false);
});

// R6 回归（反例 3）：两个未消费唯一命名 NSIS archive 属歧义 → fail
// closed 阻断，绝不任选其一或落到旧 lane。
test('two unconsumed uniquely named NSIS archives block as ambiguous', async (t) => {
  const tempRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'dsa-restore-unique-ambiguous-'));
  const fixture = createWindowsRestoreFixture(tempRoot);
  const inAppDir = path.join(fixture.archiveRoot, 'in-app-update');
  fs.mkdirSync(path.join(inAppDir, 'data'), { recursive: true });
  fs.writeFileSync(path.join(inAppDir, 'data', 'stock_analysis.db'), 'older-in-app-bytes');
  fs.writeFileSync(
    path.join(inAppDir, 'runtime-state.json'),
    JSON.stringify({ appVersion: '3.19.0', source: 'in-app-update', files: [path.join('data', 'stock_analysis.db')] }),
    'utf-8'
  );
  for (const name of ['nsis-preinstall-111', 'nsis-preinstall-222']) {
    const dir = path.join(fixture.archiveRoot, name);
    fs.mkdirSync(path.join(dir, 'data'), { recursive: true });
    fs.writeFileSync(path.join(dir, 'data', 'stock_analysis.db'), `${name}-bytes`);
    fs.writeFileSync(
      path.join(dir, 'runtime-state.json'),
      JSON.stringify({ appVersion: '3.21.0', source: 'nsis-preinstall', files: [path.join('data', 'stock_analysis.db')] }),
      'utf-8'
    );
  }

  const mainModule = createWindowsRestoreModule(t, fixture);
  t.after(() => {
    fs.rmSync(tempRoot, { recursive: true, force: true });
  });

  const result = await mainModule.restorePackagedRuntimeStateFromBackup();
  assert.equal(result.blocked, true, result.blockedReason);
  assert.match(result.blockedReason, /ambiguous restore intent/);
  // 无任一 archive 被消费，目标无库落位。
  assert.equal(fs.existsSync(path.join(fixture.archiveRoot, 'nsis-preinstall-111', 'runtime-state.json.consumed')), false);
  assert.equal(fs.existsSync(path.join(fixture.archiveRoot, 'nsis-preinstall-222', 'runtime-state.json.consumed')), false);
  assert.equal(fs.existsSync(path.join(fixture.appDir, 'data', 'stock_analysis.db')), false);
});
