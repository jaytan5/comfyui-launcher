const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '../static/app.js'), 'utf8');
// Run the actual view functions without starting the browser's event bindings.
const viewSource = source.slice(0, source.indexOf("document.addEventListener('click'"));

function setup() {
  const elements = new Map();
  let frameLoads = 0;
  let frameCleared = 0;
  function element(selector) {
    if (!elements.has(selector)) {
      const el = { hidden: false, disabled: false, textContent: '', innerHTML: '', title: '', style: {}, classList: { toggle() {} } };
      if (selector === '#comfy-frame') {
        Object.defineProperty(el, 'src', { set() { frameLoads++; } });
        el.removeAttribute = attr => { if (attr === 'src') frameCleared++; };
      }
      elements.set(selector, el);
    }
    return elements.get(selector);
  }
  const context = vm.createContext({
    document: { querySelector: element, querySelectorAll: () => [] },
    window: {}, setTimeout: () => 1, clearTimeout() {},
  });
  vm.runInContext(viewSource + ';globalThis.view = {state, setStatus, syncWorkspace, renderStatus};', context);
  const view = context.view;
  Object.assign(view.state, { workspaceOpen: true, connected: true, editorUrl: 'http://127.0.0.1:8189' });
  return { ...view, element, frameLoads: () => frameLoads, frameCleared: () => frameCleared };
}

function status(online, pid = 42, jobs = []) {
  return {service: {online, pid, managed: Boolean(pid), stoppable: Boolean(pid),
    state: online ? 'running' : pid ? 'starting' : 'offline', queue_running: online ? 1 : 0, queue_pending: 0}, jobs};
}

function loaded(view) {
  view.setStatus(status(true));
  Object.assign(view.state, {frameLoaded: true, framePid: 42, frameUrl: view.state.editorUrl});
}

test('a slow status probe keeps a loaded canvas visible without reloading', () => {
  const view = setup();
  loaded(view);
  view.setStatus(status(false));
  view.syncWorkspace();
  assert.equal(view.state.status.service.state, 'unresponsive');
  assert.equal(view.element('#editor-cover').hidden, true);
  assert.equal(view.element('#editor-start').hidden, true);
  assert.match(view.element('#editor-status-text').textContent, /确认连接/);
  assert.equal(view.frameLoads(), 0);
});

test('opening during a slow probe uses the completed startup record', () => {
  const view = setup();
  view.setStatus(status(false, 42, [{title: '启动 ComfyUI', status: 'success', result: {pid: 42}}]));
  view.syncWorkspace();
  assert.equal(view.element('#editor-cover-title').textContent, '正在等待引擎响应');
  assert.equal(view.element('#editor-start').hidden, true);
  assert.equal(view.frameLoads(), 1);
});

test('an actual first startup still shows startup progress', () => {
  const view = setup();
  view.setStatus(status(false, 42, [{title: '启动 ComfyUI', status: 'running', log: ['正在加载节点']} ]));
  view.syncWorkspace();
  assert.equal(view.element('#editor-cover').hidden, false);
  assert.equal(view.element('#editor-cover-title').textContent, '正在点燃创作引擎');
  assert.equal(view.element('#editor-start').hidden, true);
  assert.equal(view.frameLoads(), 0);
});

test('a different process must not inherit the old process readiness', () => {
  const view = setup();
  loaded(view);
  view.setStatus(status(false, 43, [{title: '启动 ComfyUI', status: 'success', result: {pid: 42}}, {title: '启动 ComfyUI', status: 'running', log: []}]));
  view.syncWorkspace();
  assert.equal(view.state.status.service.ever_ready, false);
  assert.equal(view.element('#editor-cover').hidden, false);
  assert.equal(view.element('#editor-cover-title').textContent, '正在点燃创作引擎');
});

test('a stopped process shows the start action instead of keeping a stale canvas', () => {
  const view = setup();
  loaded(view);
  view.setStatus(status(false, null));
  view.syncWorkspace();
  assert.equal(view.element('#editor-cover').hidden, false);
  assert.equal(view.element('#editor-start').hidden, false);
  assert.equal(view.element('#editor-cover-title').textContent, '你的工作台，等待启动');
});

test('a slow existing process with no active startup task is not labelled as starting', () => {
  const view = setup();
  view.setStatus(status(false));
  view.syncWorkspace();
  assert.equal(view.state.status.service.state, 'unresponsive');
  assert.equal(view.element('#editor-cover-title').textContent, '正在等待引擎响应');
  assert.equal(view.element('#editor-start').hidden, true);
});

test('recovery of the same process preserves the existing iframe', () => {
  const view = setup();
  loaded(view);
  view.setStatus(status(false));
  view.syncWorkspace();
  view.setStatus(status(true));
  view.syncWorkspace();
  assert.equal(view.element('#editor-cover').hidden, true);
  assert.equal(view.frameLoads(), 0);
  assert.match(view.element('#editor-status-text').textContent, /1 个任务执行中/);
});

test('a launcher connection loss does not cover the loaded ComfyUI canvas', () => {
  const view = setup();
  loaded(view);
  view.state.connected = false;
  view.syncWorkspace();
  assert.equal(view.element('#editor-cover').hidden, true);
  assert.equal(view.element('#editor-status-text').textContent, '管理连接重连中');
});

test('a new ready process reloads the iframe even when the URL stays the same', () => {
  const view = setup();
  loaded(view);
  view.setStatus(status(true, 43));
  view.syncWorkspace();
  assert.equal(view.frameLoads(), 1);
  assert.equal(view.state.frameLoaded, false);
  assert.equal(view.state.framePid, 43);
  assert.equal(view.element('#editor-cover').hidden, false);
});

test('stopped process recycles hidden iframe src and state', () => {
  const view = setup();
  loaded(view);
  view.setStatus(status(false, null));
  view.syncWorkspace();
  assert.equal(view.frameCleared(), 1);
  assert.equal(view.state.frameUrl, '');
  assert.equal(view.state.frameLoaded, false);
  assert.equal(view.state.framePid, null);
});

test('unresponsive stoppable service keeps force-stop button enabled', () => {
  const view = setup();
  const payload = {
    ...status(false, 42),
    gpu: { devices: [] },
    models: { bytes: 0 },
    model_count: 0,
    environment: null,
  };
  view.setStatus(payload);
  view.renderStatus();
  assert.equal(view.state.status.service.state, 'unresponsive');
  assert.equal(view.element('#launch-button').disabled, false);
  assert.equal(view.element('#launch-button span').textContent, '强制停止服务');
});
