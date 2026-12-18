#!/usr/bin/env node
// Issue #179 Windows 验收驱动：经 Chromium 本机调试端口驱动隔离桌面
// 进程的应用内更新（生产 IPC 桥，无生产代码改动）。
//
// 用法：
//   node accept-desktop-update-driver.js --port 9222 --action install --timeout 120000
//     --action state    输出当前更新状态 JSON 后退出
//     --action check    触发 checkForUpdates 后输出状态
//     --action install  等待 update-downloaded 后触发 installDownloadedUpdate
// 依赖 ws（验收作业在驱动目录 npm install ws --no-save）。

const http = require('http');

function parseArgs(argv) {
  const args = { port: 9222, action: 'state', timeoutMs: 120000 };
  for (let i = 0; i < argv.length; i += 1) {
    if (argv[i] === '--port') {
      args.port = Number.parseInt(argv[i + 1], 10);
      i += 1;
    } else if (argv[i] === '--action') {
      args.action = argv[i + 1];
      i += 1;
    } else if (argv[i] === '--timeout') {
      args.timeoutMs = Number.parseInt(argv[i + 1], 10);
      i += 1;
    }
  }
  return args;
}

function fetchJson(url, timeoutMs = 5000) {
  return new Promise((resolve, reject) => {
    const request = http.get(url, (response) => {
      const chunks = [];
      response.on('data', (chunk) => chunks.push(chunk));
      response.on('end', () => {
        try {
          resolve(JSON.parse(Buffer.concat(chunks).toString('utf-8')));
        } catch (error) {
          reject(error);
        }
      });
      response.on('error', reject);
    });
    request.setTimeout(timeoutMs, () => {
      request.destroy(new Error(`request timeout: ${url}`));
    });
    request.on('error', reject);
  });
}

async function findPageTargetWsUrl(port) {
  const deadline = Date.now() + 60000;
  let lastError = null;
  while (Date.now() < deadline) {
    try {
      const targets = await fetchJson(`http://127.0.0.1:${port}/json/list`);
      const page = targets.find((target) => target.type === 'page' && target.webSocketDebuggerUrl);
      if (page) {
        return page.webSocketDebuggerUrl;
      }
      lastError = new Error('no page target');
    } catch (error) {
      lastError = error;
    }
    await new Promise((resolve) => setTimeout(resolve, 1000));
  }
  throw new Error(`debug page target not available: ${lastError}`);
}

function connectWebSocket(url) {
  // CDP 需要 WebSocket；优先复用验收作业安装/锁定的 ws，缺失时给出
  // 明确安装指引而不是静默失败。
  let WebSocket;
  try {
    // eslint-disable-next-line global-require, import/no-extraneous-dependencies
    WebSocket = require('ws');
  } catch (_error) {
    console.error(
      "ws module not found. Run `npm install ws --no-save` in the driver directory (scripts/) first."
    );
    process.exit(1);
  }
  return new WebSocket(url);
}

function evaluate({ socket, expression }) {
  return new Promise((resolve, reject) => {
    const id = Date.now() + Math.floor(Math.random() * 1000);
    const onMessage = (raw) => {
      const message = JSON.parse(raw.toString('utf-8'));
      if (message.id === id) {
        socket.removeListener('message', onMessage);
        if (message.error) {
          reject(new Error(message.error.message));
          return;
        }
        const response = message.result;
        if (response.exceptionDetails) {
          reject(new Error(response.exceptionDetails.exception?.description || 'evaluate exception'));
          return;
        }
        resolve(response.result && response.result.value);
      }
    };
    socket.on('message', onMessage);
    socket.send(
      JSON.stringify({
        id,
        method: 'Runtime.evaluate',
        params: { expression, returnByValue: true, awaitPromise: true },
      })
    );
  });
}

async function main() {
  const args = parseArgs(process.argv.slice(2));
  const wsUrl = await findPageTargetWsUrl(args.port);
  const socket = connectWebSocket(wsUrl);
  await new Promise((resolve, reject) => {
    socket.once('open', resolve);
    socket.once('error', reject);
  });

  const readState = () =>
    evaluate({ socket, expression: 'window.dsaDesktop.getUpdateState()' });

  if (args.action === 'state') {
    console.log(JSON.stringify(await readState()));
    socket.close();
    return;
  }

  if (args.action === 'check') {
    const state = await evaluate({
      socket,
      expression: 'window.dsaDesktop.checkForUpdates()',
    });
    console.log(JSON.stringify(state));
    socket.close();
    return;
  }

  if (args.action === 'install') {
    // 等待 update-downloaded（应用内更新已自动下载），然后驱动安装。
    const deadline = Date.now() + args.timeoutMs;
    let state = await readState();
    while (Date.now() < deadline && state.status !== 'update-downloaded') {
      await new Promise((resolve) => setTimeout(resolve, 2000));
      state = await readState();
    }
    if (state.status !== 'update-downloaded') {
      console.error(JSON.stringify({ error: 'update not downloaded in time', state }));
      socket.close();
      process.exit(1);
    }
    // 同步派发即确认：installDownloadedUpdate 会让旧 Electron 退出，
    // awaitPromise 会在回复前丢掉 websocket。安装是否真正完成由验收
    // 脚本断言（旧进程退出、新版本落地、数据库身份保留）。
    const dispatched = await evaluate({
      socket,
      expression:
        "(function () { window.dsaDesktop.installDownloadedUpdate(); return 'install-dispatched'; })()",
    });
    console.log(JSON.stringify({ dispatched }));
    socket.close();
    return;
  }

  console.error(`unknown action: ${args.action}`);
  socket.close();
  process.exit(1);
}

const overallTimer = setTimeout(() => {
  console.error('driver timed out');
  process.exit(1);
}, 10 * 60 * 1000);
main()
  .then(() => {
    clearTimeout(overallTimer);
  })
  .catch((error) => {
    clearTimeout(overallTimer);
    console.error(error.message || error);
    process.exit(1);
  });
