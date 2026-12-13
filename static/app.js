'use strict';

const $ = (selector, parent = document) => parent.querySelector(selector);
const $$ = (selector, parent = document) => Array.from(parent.querySelectorAll(selector));
const escapeHtml = value => String(value ?? '').replace(/[&<>"']/g, ch => ({
  '&': '&amp;',
  '<': '&lt;',
  '>': '&gt;',
  '"': '&quot;',
  "'": '&#39;',
}[ch]));

const state = {
  token: '',
  config: null,
  status: null,
  models: { items: [], categories: [] },
  nodes: [],
  diagnosis: null,
  page: 'home',
  connected: false,
  polling: false,
  bootstrapping: false,
  editorUrl: '',
  galleryUrl: 'http://127.0.0.1:8191',
  gpuIndex: 0,
  workspaceOpen: false,
  frameUrl: '',
  framePid: null,
  frameLoaded: false,
  frameTimedOut: false,
  frameTimer: null,
  returnFocus: null,
};

const categories = {
  diffusion_models: '扩散模型',
  unet: 'UNet / GGUF',
  checkpoints: 'Checkpoint',
  loras: 'LoRA',
  text_encoders: '文本编码器',
  clip: 'CLIP',
  vae: 'VAE',
  controlnet: 'ControlNet',
  upscale_models: '放大模型',
  embeddings: 'Embedding',
  clip_vision: '视觉编码器',
  audio_encoders: '音频编码器',
  model_patches: '模型补丁',
  insightface: 'InsightFace',
  facerestore_models: '人脸修复',
};

const pages = {
  home: ['COMMAND CENTER', '控制中心'],
  editor: ['CREATIVE WORKSPACE', '工作台'],
  terminal: ['LOCAL TERMINAL', '终端'],
  models: ['CONTROL CENTER / MODEL LIBRARY', '模型管理'],
  nodes: ['CONTROL CENTER / NODE MAINTENANCE', '节点更新'],
  gpu: ['CONTROL CENTER / GPU TELEMETRY', '显存监控'],
  environment: ['CONTROL CENTER / ENVIRONMENT CARE', '环境修复'],
  gallery: ['CONTROL CENTER / LOCAL FOLDER', '手机预览'],
};

const galleryView = { data: null, busy: false };
const exitView = { closing: false, closed: false };
const terminal = {
  tab: 'comfy',
  session: '',
  cursor: 0,
  running: false,
  busy: false,
  closing: false,
  cwd: '',
  polling: false,
  changing: false,
  revision: 0,
  comfyOffset: null,
  comfyText: '',
  shellText: '',
  history: [],
  historyIndex: 0,
  draft: '',
};

let modalCleanup = null;
let modelSearchTimer = null;

function icons(parent = document) {
  if (window.lucide) {
    window.lucide.createIcons({ root: parent, attrs: { 'stroke-width': 1.65 } });
  }
}

function text(selector, value) {
  const el = $(selector);
  if (el) el.textContent = value;
}

function size(bytes) {
  if (bytes == null) return '—';
  if (bytes >= 1024 ** 3) return (bytes / 1024 ** 3).toFixed(2) + ' GB';
  if (bytes >= 1024 ** 2) return (bytes / 1024 ** 2).toFixed(1) + ' MB';
  return (bytes / 1024).toFixed(0) + ' KB';
}

function gb(mb) {
  return mb == null ? '—' : (mb / 1024).toFixed(1);
}

function timeLabel(timestamp) {
  return timestamp ? new Date(timestamp * 1000).toLocaleString('zh-CN', { hour12: false }) : '—';
}

function toast(message, error = false) {
  const el = document.createElement('div');
  el.className = 'toast' + (error ? ' error' : '');
  const close = document.createElement('button');
  close.className = 'toast-close';
  close.setAttribute('aria-label', '关闭提示');
  close.textContent = '×';
  close.onclick = () => el.remove();
  el.append(close, document.createTextNode(message));
  $('#toast-region').append(el);
  setTimeout(() => el.remove(), error ? 12000 : 5000);
}

async function api(path, body, retried = false) {
  const options = { cache: 'no-store' };
  if (body !== undefined) {
    options.method = 'POST';
    options.headers = { 'Content-Type': 'application/json', 'X-Launcher-Token': state.token };
    options.body = JSON.stringify(body);
  }
  const response = await fetch(path, options);
  let data;
  try {
    data = await response.json();
  } catch {
    throw new Error('启动器响应异常，请刷新页面。');
  }
  if (response.status === 403 && body !== undefined && !retried && data.error === '请从启动器界面执行操作。') {
    const bootstrap = await api('/api/bootstrap');
    state.token = bootstrap.token;
    return api(path, body, true);
  }
  if (!response.ok) throw new Error(data.error || '操作失败');
  return data;
}

async function safely(fn) {
  try {
    return await fn();
  } catch (error) {
    toast(error.message, true);
  }
}

function modal(title, html, { eyebrow = 'COMFY / CONTROL', onClose = null } = {}) {
  closeModal();
  text('#modal-title', title);
  text('#modal-eyebrow', eyebrow);
  $('#modal-content').innerHTML = html;
  modalCleanup = onClose;
  icons($('#modal'));
  $('#modal').showModal();
}

function closeModal() {
  if (exitView.closing || exitView.closed) return;
  if (modalCleanup) {
    modalCleanup();
    modalCleanup = null;
  }
  $('#modal').close();
}

function requestLauncherClose() {
  if (exitView.closing || exitView.closed) return;
  modal(
    '关闭启动器？',
    `<div class="exit-warning">
      <i data-lucide="power"></i>
      <p>关闭后将停止 <strong>ComfyUI 工作台</strong>、<strong>PowerShell 终端</strong>和<strong>手机图片预览</strong>，并退出启动器。</p>
    </div>
    <p class="modal-message">正在生成的任务和执行中的命令会中断，请先保存工作流。</p>
    <p id="exit-error" class="gallery-error" role="alert" hidden></p>
    <div class="modal-actions">
      <button class="button" id="cancel-exit">取消，继续使用</button>
      <button class="button danger" id="confirm-exit">关闭并结束运行</button>
    </div>`,
    { eyebrow: 'COMFY / EXIT' },
  );
  $('#cancel-exit').onclick = closeModal;
  $('#confirm-exit').onclick = async () => {
    exitView.closing = true;
    $('#confirm-exit').disabled = true;
    $('#cancel-exit').disabled = true;
    $('#modal-close').disabled = true;
    text('#confirm-exit', '正在停止服务…');
    try {
      await api('/api/shutdown', { confirmed: true });
      exitView.closed = true;
      state.connected = false;
      $('#comfy-frame').removeAttribute?.('src');
      closeGalleryPreview();
      text('#modal-title', '启动器已关闭');
      $('#modal-content').innerHTML = '<p class="modal-message">工作台、终端及手机预览均已停止。需要再次使用时，请重新打开 ComfyUI 启动器。</p>';
      $('#connection').classList.add('offline');
      $('#connection').innerHTML = '<span></span>已关闭';
    } catch (error) {
      text('#exit-error', error.message);
      $('#exit-error').hidden = false;
      $('#confirm-exit').disabled = false;
      $('#cancel-exit').disabled = false;
      $('#modal-close').disabled = false;
      text('#confirm-exit', '关闭并结束运行');
    } finally {
      exitView.closing = false;
    }
  };
}

async function confirmAction(title, message, action, label = '确认执行', danger = false) {
  modal(
    title,
    `<p class="modal-message">${escapeHtml(message)}</p>
    <div class="modal-actions">
      <button class="button" id="cancel-action">取消</button>
      <button class="button ${danger ? 'danger' : 'primary'}" id="confirm-action">${escapeHtml(label)}</button>
    </div>`,
  );
  $('#cancel-action').onclick = closeModal;
  $('#confirm-action').onclick = () => {
    closeModal();
    safely(action);
  };
}

function go(page) {
  if (!pages[page]) page = 'home';
  if (page !== 'editor' && document.fullscreenElement) {
    document.exitFullscreen().catch(() => {});
  }
  state.page = page;
  state.workspaceOpen = page === 'editor';
  $('.workspace').hidden = state.workspaceOpen;
  $('#editor-workspace').hidden = !state.workspaceOpen;
  $('.workspace').classList.toggle('terminal-active', page === 'terminal');
  $('.app-shell').classList.toggle('editor-active', state.workspaceOpen);
  document.body.classList.toggle('workspace-active', state.workspaceOpen);
  const control = !['editor', 'terminal'].includes(page);
  $('#control-navigation').hidden = !control;
  $('#settings-button').hidden = !control;
  $$('.page').forEach(el => {
    el.hidden = el.id !== 'page-' + page;
  });
  $$('[data-page]').forEach(el => {
    const active = el.dataset.page === page || (el.dataset.page === 'home' && control);
    el.classList.toggle('active', active);
    if (active) el.setAttribute('aria-current', 'page');
    else el.removeAttribute('aria-current');
  });
  text('#page-eyebrow', pages[page][0]);
  text('#page-title', pages[page][1]);
  if (location.hash !== '#' + page) {
    history.replaceState(null, '', '#' + page);
  }
  if (page === 'models') renderModels();
  if (page === 'nodes') safely(loadNodes);
  if (page === 'gpu') renderGpu();
  if (page === 'environment') renderDiagnosis();
  if (page === 'editor') syncWorkspace();
  if (page === 'terminal') {
    renderTerminal();
    refreshTerminal();
  }
  if (page === 'gallery') safely(loadGallerySettings);
  else closeGalleryPreview();
}

function closeGalleryPreview() {
  $('#gallery-inline-preview').hidden = true;
  $('#gallery-frame').removeAttribute?.('src');
  text('#gallery-preview-toggle span', '在启动器中预览');
}

function renderGallerySettings(data) {
  galleryView.data = data;
  text('#gallery-share-status', data.enabled ? '手机预览已开启' : '手机预览已关闭');
  $('#gallery-share-status').classList.toggle('live-chip', data.enabled);
  $('#gallery-network').innerHTML = data.networks
    .map(item => `<option value="${escapeHtml(item.address)}">${escapeHtml(item.name)} · ${escapeHtml(item.address)}</option>`)
    .join('');
  if (data.networks.some(item => item.address === data.host)) {
    $('#gallery-network').value = data.host;
  }
  $('#gallery-network').disabled = data.enabled || galleryView.busy;
  const refreshBtn = $('#gallery-refresh-networks');
  if (refreshBtn) refreshBtn.disabled = data.enabled || galleryView.busy;
  $('#gallery-toggle').disabled = galleryView.busy || (!data.enabled && !data.networks.length);
  $('#gallery-toggle').classList.toggle('danger', data.enabled);
  $('#gallery-toggle').classList.toggle('primary', !data.enabled);
  text('#gallery-toggle span', data.enabled ? '关闭手机预览' : '开启手机预览');
  $('#gallery-address').value = data.url || '开启预览后显示地址';
  $('#gallery-copy').disabled = !data.enabled;
  text('#gallery-root', data.root);
  text('#gallery-update-detail', data.watching ? '监听文件夹变化 · 约 3 秒更新' : '约每 3 秒扫描并检查新图片');
  $('#gallery-preview-toggle').disabled = false;
  const error = data.error || (!data.networks.length ? '未找到已连接的局域网，请先连接 Wi-Fi 或网线。' : '');
  text('#gallery-settings-error', error);
  $('#gallery-settings-error').hidden = !error;
}

async function loadGallerySettings() {
  try {
    renderGallerySettings(await api('/api/gallery'));
  } catch (error) {
    text('#gallery-settings-error', error.message);
    $('#gallery-settings-error').hidden = false;
  }
}

async function toggleGallery() {
  if (!galleryView.data || galleryView.busy) return;
  const host = $('#gallery-network').value;
  const enabled = !galleryView.data.enabled;
  galleryView.busy = true;
  renderGallerySettings(galleryView.data);
  try {
    galleryView.data = await api('/api/gallery/settings', { enabled, host });
    toast(enabled ? '手机预览已开启' : '手机预览已关闭');
  } catch (error) {
    await loadGallerySettings();
    if (galleryView.data) galleryView.data.error = error.message;
    throw error;
  } finally {
    galleryView.busy = false;
    if (galleryView.data) renderGallerySettings(galleryView.data);
  }
}

function enterWorkspace() {
  if (!state.workspaceOpen) state.returnFocus = document.activeElement;
  closeModal();
  go('editor');
  $('#editor-back').focus({ preventScroll: true });
}

function leaveWorkspace() {
  go('home');
  if (state.returnFocus?.isConnected) {
    state.returnFocus.focus({ preventScroll: true });
  }
}

function clearEditorFrame() {
  clearTimeout(state.frameTimer);
  state.frameTimer = null;
  state.frameUrl = '';
  state.framePid = null;
  state.frameLoaded = false;
  state.frameTimedOut = false;
  const frame = $('#comfy-frame');
  if (frame?.removeAttribute) frame.removeAttribute('src');
}

function loadEditorFrame(force = false) {
  if (!state.editorUrl || (!force && state.frameUrl === state.editorUrl)) return;
  clearTimeout(state.frameTimer);
  state.frameLoaded = false;
  state.frameTimedOut = false;
  state.frameUrl = state.editorUrl;
  $('#comfy-frame').src = state.editorUrl + '/';
  state.frameTimer = setTimeout(() => {
    state.frameTimedOut = true;
    syncWorkspace();
  }, 30000);
}

function setStatus(data) {
  const service = data.service;
  const previous = state.status?.service;
  const sameProcess = Boolean(service.pid && previous?.pid === service.pid);
  const startingJob = data.jobs.some(job => job.title === '启动 ComfyUI' && ['queued', 'running'].includes(job.status));
  service.ever_ready = Boolean(
    service.online
    || (sameProcess && (previous.ever_ready || previous.online))
    || (service.pid && data.jobs.some(job => job.title === '启动 ComfyUI' && job.status === 'success' && job.result?.pid === service.pid))
  );
  // A completed startup must not become "starting" again after a slow probe.
  if (!service.online && service.pid && (service.managed || service.stoppable) && (service.ever_ready || !startingJob)) {
    service.state = 'unresponsive';
  }
  state.status = data;
}

function syncWorkspace() {
  const service = state.status?.service || {};
  const busy = state.status?.jobs.find(j => ['queued', 'running'].includes(j.status));
  const running = Boolean(service.online);
  const processAlive = Boolean(service.pid && (service.managed || service.stoppable));
  const starting = !service.ever_ready && (service.state === 'starting' || busy?.title === '启动 ComfyUI');

  // Recycle the hidden iframe once the ComfyUI process has truly stopped.
  if (!running && !processAlive && !starting && state.connected && (state.frameUrl || state.frameLoaded || state.framePid)) {
    clearEditorFrame();
  }
  if (!state.workspaceOpen) return;

  const sameFrameProcess = !state.framePid || !service.pid || state.framePid === service.pid;
  const recovering = !running && processAlive && (!starting || (state.frameLoaded && sameFrameProcess));
  if (running || (recovering && service.ever_ready)) {
    loadEditorFrame(Boolean(state.framePid && service.pid && state.framePid !== service.pid));
    if (service.pid) state.framePid = service.pid;
  }
  const keepFrame = state.frameLoaded && sameFrameProcess && (running || !state.connected || processAlive);
  text(
    '#editor-status-text',
    !state.connected
      ? '管理连接重连中'
      : running
        ? `${service.queue_running || 0} 个任务执行中 · ${service.queue_pending || 0} 个任务排队`
        : recovering
          ? '引擎响应较慢 · 正在确认连接'
          : starting
            ? '引擎启动中…'
            : '服务未启动',
  );
  $('#editor-status').classList.toggle('offline', !running);
  $('#editor-cover').hidden = keepFrame;
  $('#editor-start').hidden = running || processAlive || starting || !state.connected || Boolean(busy);
  $('#editor-retry').hidden = !(running || recovering) || !state.frameTimedOut;
  $('#editor-reload').disabled = !(running || recovering);

  if (!state.connected) {
    text('#editor-cover-title', '正在重新连接启动器');
    text('#editor-cover-detail', '连接恢复后，工作台会继续加载。');
  } else if (recovering) {
    text('#editor-cover-title', '正在等待引擎响应');
    text('#editor-cover-detail', 'ComfyUI 进程仍在运行，可能正在加载模型或生成。连接恢复后会继续显示工作台；若确认已卡死可返回控制中心强制停止。');
  } else if (starting && !running) {
    text('#editor-cover-title', '正在点燃创作引擎');
    text('#editor-cover-detail', busy?.log.at(-1) || 'ComfyUI 就绪后会自动显示节点界面，请稍候…');
  } else if (!running) {
    text('#editor-cover-title', '你的工作台，等待启动');
    text('#editor-cover-detail', '启动 ComfyUI 后，即可在这里编排工作流与生成。');
  } else if (state.frameTimedOut) {
    text('#editor-cover-title', '工作台加载较慢');
    text('#editor-cover-detail', '引擎仍在运行，可以重新加载节点界面。');
  } else {
    text('#editor-cover-title', '正在加载 ComfyUI 工作台');
    text('#editor-cover-detail', '正在连接完整节点界面，请稍候…');
  }
}

async function toggleEditorFullscreen() {
  try {
    if (document.fullscreenElement) await document.exitFullscreen();
    else await $('#editor-workspace').requestFullscreen();
  } catch {
    toast('当前窗口无法进入屏幕全屏，可使用 F11 或继续在窗口内操作。', true);
  }
}

async function bootstrapApp() {
  if (state.bootstrapping) return;
  state.bootstrapping = true;
  try {
    const bootstrap = await api('/api/bootstrap');
    state.token = bootstrap.token;
    state.config = bootstrap.config;
    if (bootstrap.gallery_url) state.galleryUrl = bootstrap.gallery_url;
    applyConfig();
    await Promise.all([loadModels(), loadNodes(), loadDiagnosis()]);
  } finally {
    state.bootstrapping = false;
  }
}

async function refreshStatus() {
  if (state.polling || exitView.closing || exitView.closed) return;
  state.polling = true;
  try {
    if (!state.config) {
      await bootstrapApp();
    }
    setStatus(await api('/api/status'));
    state.connected = true;
    $('#connection').classList.remove('offline');
    $('#connection').innerHTML = '<span></span>本地已连接';
    renderStatus();
  } catch {
    state.connected = false;
    $('#connection').classList.add('offline');
    $('#connection').innerHTML = '<span></span>连接已断开';
    $('#launch-button').disabled = true;
    $('#hero-status').innerHTML = '<span></span>启动器连接已断开，正在尝试重连…';
  } finally {
    state.polling = false;
    syncWorkspace();
    if (state.page === 'terminal') renderTerminal();
  }
}

async function job(route, body = {}, title = '操作') {
  const response = await api(route, body);
  if (!response.job_id) return response;
  const id = response.job_id;
  while (true) {
    const data = await api('/api/status');
    setStatus(data);
    renderStatus();
    const current = data.jobs.find(j => j.id === id);
    if (!current) throw new Error('操作记录已失效，请查看日志。');
    if (current.status === 'error') throw new Error(current.error || '执行失败');
    if (current.status === 'success') {
      toast(title + '完成');
      return current.result;
    }
    await new Promise(resolve => setTimeout(resolve, 1000));
  }
}

function activeServiceJob(jobs) {
  return (jobs || []).find(
    j => ['queued', 'running'].includes(j.status) && ['启动 ComfyUI', '停止 ComfyUI'].includes(j.title),
  );
}

function renderStatus() {
  const data = state.status;
  if (!data) return;
  const service = data.service;
  const busy = data.jobs.find(j => ['queued', 'running'].includes(j.status));
  const serviceBusy = activeServiceJob(data.jobs);

  text('#nav-model-count', data.model_count);
  text('#home-models', `${data.model_count} 个模型 · ${size(data.models.bytes)}`);

  const gpu = data.gpu.devices[state.gpuIndex] || data.gpu.devices[0];
  text('#home-gpu-used', gb(gpu?.used_mb));
  text('#home-gpu-total', gb(gpu?.total_mb));
  text('#home-gpu-temp', gpu?.temperature != null ? gpu.temperature + ' °C' : '— °C');
  text('#home-gpu-name', gpu?.name || 'NVIDIA 监控不可用');
  const percent = gpu && gpu.total_mb ? Math.round((gpu.used_mb / gpu.total_mb) * 100) : 0;
  $('#home-gpu-bar').style.width = percent + '%';
  text('#home-gpu-percent', gpu ? percent + '%' : '—');

  const running = Boolean(service.online);
  const starting = service.state === 'starting';
  const recovering = service.state === 'unresponsive';
  const canForceStop = recovering && Boolean(service.stoppable);
  const launch = $('#launch-button');
  launch.disabled = !state.connected
    || Boolean(serviceBusy)
    || starting
    || (recovering && !canForceStop)
    || (running && !service.stoppable);
  launch.title = running && !service.stoppable
    ? '当前 ComfyUI 进程无法与本地安装设置匹配，请核对路径、Python 和端口。'
    : canForceStop
      ? 'ComfyUI 长时间未响应，可点击强制停止该进程'
      : '';
  text(
    '#launch-button span',
    running ? '停止服务' : canForceStop ? '强制停止服务' : recovering ? '等待引擎响应…' : starting ? '正在启动…' : '一键启动',
  );
  launch.classList.toggle('danger', running || canForceStop);
  launch.classList.toggle('primary', !running && !canForceStop);

  const label = running
    ? (service.managed ? '服务运行中 · 本地引擎已就绪' : service.stoppable ? '服务运行中 · 已识别本地实例' : '已连接 ComfyUI · 未识别的外部服务')
    : recovering
      ? '引擎响应较慢 · 正在确认连接'
      : starting
        ? '正在启动引擎，请稍候…'
        : '环境已定位 · 尚未启动';
  $('#hero-status').innerHTML = '<span></span>' + escapeHtml(label);
  $('#hero-status').classList.toggle('running', running);
  $('#hero-status').classList.toggle('stopped', !running && !starting);
  $('#engine-dot').classList.toggle('stopped', !running);
  text(
    '#engine-detail',
    running
      ? `${service.queue_running} 个任务执行中 · ${service.queue_pending} 个任务排队${service.stoppable ? '' : ' · 请用原启动方式停止服务'}`
      : recovering
        ? 'ComfyUI 进程仍在运行，正在重试状态查询（若已卡死可强制停止）'
        : starting
          ? '启动日志持续更新中'
          : '等待服务启动 · 模型与节点仍可管理',
  );
  $$('[data-editor]').forEach(button => {
    button.title = running ? '进入内置 ComfyUI 工作台' : '进入工作台并启动 ComfyUI';
  });

  const env = data.environment;
  const healthy = env?.healthy;
  text('#env-badge', env ? (healthy ? '已通过' : '待处理') : '待检测');
  $('#env-badge').classList.toggle('warn', Boolean(env && !healthy));
  text('#env-title', env ? (healthy ? '一切准备就绪' : '发现需要关注的项目') : '检查一下，安心创作');
  text('#env-subtitle', env?.gpu?.torch ? `PyTorch ${env.gpu.torch} · CUDA ${env.gpu.cuda || '不可用'}` : 'Python / PyTorch / CUDA');
  text(
    '#profile-label',
    (state.config?.profile === 'h3' ? 'H3 CUDA 13.0' : '默认 Python 环境') + (state.config?.lowvram ? ' · 低显存模式' : ''),
  );

  $('#task-strip').hidden = !busy;
  $('#job-dot').hidden = !busy;
  if (busy) {
    text('#task-title', busy.title);
    text('#task-detail', busy.log.at(-1) || '正在执行…');
  }
  if (state.page === 'gpu') renderGpu();
  syncWorkspace();
}

async function loadModels() {
  state.models = await api('/api/models');
  const selected = $('#model-category').value;
  $('#model-category').innerHTML = '<option value="">所有分类</option>'
    + state.models.categories
      .map(c => `<option value="${escapeHtml(c)}">${escapeHtml(categories[c] || c)}</option>`)
      .join('');
  $('#model-category').value = selected;
  renderModels();
}

function renderModels() {
  const q = $('#model-search').value.trim().toLowerCase();
  const category = $('#model-category').value;
  const items = state.models.items.filter(model => (
    (!category || model.category === category)
    && (!q || `${model.name} ${model.category} ${model.format} ${categories[model.category] || ''}`.toLowerCase().includes(q))
  ));
  text('#model-summary', `${items.length} / ${state.models.items.length} 个模型 · ${size(items.reduce((sum, item) => sum + item.bytes, 0))}`);
  const tbody = $('#model-list');
  tbody.innerHTML = items.map(model => `
    <tr>
      <td>
        <div class="filename">
          <i data-lucide="file-box"></i>
          <div>
            ${escapeHtml(model.name)}
            <div class="file-meta">${escapeHtml(model.format)} · ${escapeHtml(model.category)}</div>
          </div>
        </div>
      </td>
      <td><span class="category-tag">${escapeHtml(categories[model.category] || model.category)}</span></td>
      <td>${size(model.bytes)}</td>
      <td>
        <div class="row">
          <button class="text-button" data-reveal-model="${escapeHtml(model.path)}">定位 <i data-lucide="folder-open"></i></button>
          <button class="text-button" data-rename-model="${escapeHtml(model.path)}">重命名</button>
        </div>
      </td>
    </tr>
  `).join('');
  $('#model-empty').hidden = items.length !== 0;
  icons(tbody);
}

function importDialog() {
  modal(
    '导入一个新模型',
    `<form id="import-form">
      <div class="form-field">
        <label for="import-source">模型文件路径</label>
        <div class="input-row">
          <input id="import-source" required placeholder="例如 F:\\Downloads\\model.safetensors">
          <button class="button" type="button" id="pick-file">选择文件</button>
        </div>
        <span class="field-hint">支持 SAFETENSORS、GGUF、CKPT、PT、PT2、PTH、BIN、ONNX、SFT、PKL。</span>
      </div>
      <div class="form-field">
        <label for="import-category">放入分类</label>
        <select id="import-category">
          ${state.models.categories.map(c => `<option value="${escapeHtml(c)}" ${c === 'diffusion_models' ? 'selected' : ''}>${escapeHtml(categories[c] || c)} / ${escapeHtml(c)}</option>`).join('')}
        </select>
      </div>
      <p class="modal-message">源文件会保留；同名模型不会被覆盖。大模型的复制可能需要几分钟。</p>
      <div class="modal-actions">
        <button type="button" class="button" id="cancel-import">取消</button>
        <button class="button primary" type="submit">导入模型</button>
      </div>
    </form>`,
  );
  $('#cancel-import').onclick = closeModal;
  $('#pick-file').onclick = () => safely(async () => {
    const button = $('#pick-file');
    button.disabled = true;
    try {
      const result = await api('/api/pick-model', {});
      if (result.path) $('#import-source').value = result.path;
    } finally {
      button.disabled = false;
    }
  });
  $('#import-form').onsubmit = event => {
    event.preventDefault();
    const body = { source: $('#import-source').value.trim(), category: $('#import-category').value };
    closeModal();
    safely(async () => {
      await job('/api/models/import', body, '模型导入');
      await loadModels();
    });
  };
}

function renameDialog(path) {
  const item = state.models.items.find(m => m.path === path);
  if (!item) return;
  modal(
    '重命名模型',
    `<form id="rename-form">
      <p class="modal-message">重命名需要停止 ComfyUI。已有工作流中的模型文件名也需要同步调整。</p>
      <div class="form-field">
        <label for="new-name">新文件名</label>
        <input id="new-name" value="${escapeHtml(item.name)}" required>
        <span class="field-hint">${escapeHtml(path)}</span>
      </div>
      <div class="modal-actions">
        <button type="button" class="button" id="cancel-rename">取消</button>
        <button class="button primary" type="submit">保存名称</button>
      </div>
    </form>`,
  );
  $('#cancel-rename').onclick = closeModal;
  $('#rename-form').onsubmit = event => {
    event.preventDefault();
    const name = $('#new-name').value;
    closeModal();
    safely(async () => {
      await api('/api/models/rename', { path, name });
      await loadModels();
      toast('模型已重命名');
    });
  };
}

async function loadNodes() {
  const data = await api('/api/nodes');
  state.nodes = data.items;
  text('#home-nodes', `${data.items.length} 个节点目录 · ${data.items.filter(n => n.git).length} 个 Git 仓库`);
  renderNodes();
}

function renderNodes() {
  $('#node-list').innerHTML = state.nodes.map(node => {
    let status = node.git
      ? (node.checked_at ? (node.behind ? `${node.behind} 个新提交` : '已是最新') : '尚未检查远程版本')
      : '本地安装 · 无 Git 版本信息';
    if (node.ahead) status += ` · 本地领先 ${node.ahead} 个提交`;
    return `
      <article class="panel node-card">
        <div class="node-heading">
          <div>
            <div class="row">
              <span class="tool-icon"><i data-lucide="${node.git ? 'git-branch' : 'puzzle'}"></i></span>
              <h3>${escapeHtml(node.name)}</h3>
            </div>
            <div class="node-meta">
              ${node.commit ? `<span>HEAD / ${escapeHtml(node.commit)}</span>` : ''}
              <span>${escapeHtml(status)}</span>
              ${node.dirty ? '<span class="dirty">存在本地修改</span>' : ''}
            </div>
          </div>
          <div class="node-actions">
            ${node.git ? `
              <button class="button small" data-node-check="${escapeHtml(node.name)}"><i data-lucide="refresh-cw"></i>检查更新</button>
              ${node.behind > 0 && !node.ahead && !node.dirty ? `<button class="button primary small" data-node-update="${escapeHtml(node.name)}">更新节点</button>` : ''}
              ${node.rollback ? `<button class="button small" data-node-rollback="${escapeHtml(node.name)}">回退版本</button>` : ''}
            ` : '<span class="chip">保留本地安装</span>'}
          </div>
        </div>
        ${node.changes ? `<pre class="node-changes">${escapeHtml(node.changes)}</pre>` : ''}
        ${!node.git ? '<p class="page-note">当前节点以本地目录安装，可打开节点目录检查来源和版本。</p>' : ''}
        ${node.error ? `<div class="notice">${escapeHtml(node.error)}</div>` : ''}
      </article>
    `;
  }).join('') || '<div class="empty panel"><h3>还没有自定义节点</h3><p>在 ComfyUI 的 custom_nodes 目录中安装节点后刷新。</p></div>';
  icons($('#node-list'));
}

async function nodeCheck(name) {
  await job('/api/nodes/check', { name }, '节点更新检查');
  await loadNodes();
}

function nodeUpdate(name) {
  const node = state.nodes.find(n => n.name === name);
  if (!node) return;
  confirmAction(
    '更新 ' + name,
    `将快进合并 ${node.behind} 个提交。请先停止 ComfyUI；此次更新只更新节点代码，依赖问题可在更新后重新检测。更新前提交会记录用于回退。`,
    async () => {
      await job('/api/nodes/update', { name }, '节点更新');
      await loadNodes();
    },
    '更新节点',
  );
}

function nodeRollback(name) {
  confirmAction(
    '回退 ' + name,
    '将仓库回到上次由此启动器更新前的提交。只有当前版本与更新记录一致且没有本地改动时才会执行。',
    async () => {
      await job('/api/nodes/rollback', { name }, '节点回退');
      await loadNodes();
    },
    '回退版本',
  );
}

function metric(label, value, unit, note) {
  return `
    <section class="panel gpu-stat">
      <span class="eyebrow">${label}</span>
      <div class="big-number">${value}<small>${unit}</small></div>
      <p>${escapeHtml(note)}</p>
    </section>
  `;
}

function renderGpu() {
  const gpu = state.status?.gpu;
  if (!gpu) return;
  const devices = gpu.devices || [];
  if (state.gpuIndex >= devices.length) state.gpuIndex = 0;

  const selector = $('#gpu-device-select');
  if (selector) {
    selector.hidden = devices.length <= 1;
    if (devices.length > 1) {
      const optionsHtml = devices.map((d, i) => `<option value="${i}">GPU ${escapeHtml(d.index)} · ${escapeHtml(d.name)}</option>`).join('');
      if (selector.dataset.rendered !== optionsHtml) {
        selector.innerHTML = optionsHtml;
        selector.dataset.rendered = optionsHtml;
      }
      selector.value = String(state.gpuIndex);
    }
  }

  const device = devices[state.gpuIndex];
  text('#gpu-page-name', device ? `${device.name} · 驱动 ${device.driver}` : gpu.error || '等待显卡信息');
  $('#gpu-metrics').innerHTML = metric('VRAM USED', gb(device?.used_mb), 'GB', device ? `总显存 ${gb(device.total_mb)} GB` : '显存占用')
    + metric('GPU LOAD', device?.utilization ?? '—', '%', 'GPU 使用率')
    + metric('TEMPERATURE', device?.temperature ?? '—', '°C', '当前核心温度')
    + metric('POWER DRAW', device?.power_w?.toFixed(0) ?? '—', 'W', '当前显卡功耗');
  text('#chart-current', gb(device?.used_mb) + ' GB');

  const history = gpu.history
    .map(h => ({
      time: h.time,
      used_mb: Array.isArray(h.per_device) && h.per_device[state.gpuIndex] != null ? h.per_device[state.gpuIndex] : (state.gpuIndex === 0 ? h.used_mb : null),
    }))
    .filter(h => h.used_mb != null);
  $('#gpu-chart-empty').hidden = history.length > 1;
  const maxSample = history.reduce((acc, item) => Math.max(acc, item.used_mb), 1024);
  drawChart(history, device?.total_mb || maxSample);
}

function drawChart(history, total) {
  const svg = $('#gpu-chart');
  const rect = svg.getBoundingClientRect();
  const width = Math.max(200, rect.width);
  const height = Math.max(150, rect.height);
  svg.setAttribute('viewBox', `0 0 ${width} ${height}`);
  const left = 40;
  const right = 10;
  const top = 16;
  const bottom = 15;
  const w = width - left - right;
  const h = height - top - bottom;
  let html = '';
  for (let i = 0; i <= 4; i++) {
    const y = top + (i * h) / 4;
    const label = ((total / 1024) * (1 - i / 4)).toFixed(0);
    html += `<line x1="${left}" y1="${y}" x2="${width - right}" y2="${y}" stroke="#26333c" stroke-dasharray="3 6"/>`;
    html += `<text x="${left - 10}" y="${y + 4}" text-anchor="end" fill="#647d8e" font-size="10" font-family="Consolas,monospace">${label}</text>`;
  }
  if (history.length > 1) {
    const points = history.map((item, index) => [
      left + (index * w) / (history.length - 1),
      top + h * (1 - Math.max(0, Math.min(1, item.used_mb / total))),
    ]);
    const path = points.map((p, i) => (i ? 'L' : 'M') + p.join(',')).join(' ');
    html += `
      <defs>
        <linearGradient id="gpu-fill" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stop-color="#bffd65" stop-opacity=".2"/>
          <stop offset="100%" stop-color="#bffd65" stop-opacity="0"/>
        </linearGradient>
      </defs>
      <path d="${path} L${points.at(-1)[0]},${top + h} L${left},${top + h}Z" fill="url(#gpu-fill)"/>
      <path d="${path}" fill="none" stroke="#bffd65" stroke-width="2" stroke-linejoin="round"/>
      <circle cx="${points.at(-1)[0]}" cy="${points.at(-1)[1]}" r="3.5" fill="#bffd65"/>
    `;
  }
  svg.innerHTML = html;
  svg.setAttribute('aria-label', `显存占用历史，共 ${history.length} 次采样，最新 ${history.length ? gb(history.at(-1).used_mb) : '未知'} GB`);
}

async function loadDiagnosis() {
  state.diagnosis = await api('/api/diagnosis');
  renderDiagnosis();
}

async function diagnose() {
  state.diagnosis = await job('/api/diagnose', {}, '环境检查');
  renderDiagnosis();
  await refreshStatus();
}

function renderDiagnosis() {
  const data = state.diagnosis;
  if (!data) return;
  const bad = data.checks.filter(c => !c.ok).length;
  const gpu = data.gpu;
  text('#diagnosis-title', data.healthy ? '环境检查通过' : '检测完成，有项目需要关注');
  text('#diagnosis-description', `检测于 ${timeLabel(data.checked_at)} · ${data.checks.length} 项核心依赖，${bad} 项需要关注`);
  const versions = `
    <div class="diagnosis-grid">
      <div class="panel diagnosis-stat">
        <span class="eyebrow">PYTHON</span>
        <strong>${escapeHtml(data.python)}</strong>
        <span class="small muted">当前配置的解释器</span>
      </div>
      <div class="panel diagnosis-stat">
        <span class="eyebrow">PYTORCH / CUDA</span>
        <strong>${escapeHtml(gpu.torch || '导入失败')}</strong>
        <span class="small muted">CUDA ${escapeHtml(gpu.cuda || '不可用')}</span>
      </div>
      <div class="panel diagnosis-stat">
        <span class="eyebrow">CUDA DEVICE</span>
        <strong>${gpu.available ? 'GPU 可用' : 'GPU 不可用'}</strong>
        <span class="small muted">${escapeHtml(gpu.device || gpu.error || '请检查驱动与环境')}</span>
      </div>
    </div>
  `;
  const checks = `
    <section class="panel">
      <div class="between checks-header">
        <h2>核心依赖检查</h2>
        <span class="small muted">${data.checks.filter(c => c.ok).length} / ${data.checks.length} 通过</span>
      </div>
      <div class="check-list">
        ${data.checks.map(c => `
          <div class="check-row">
            <span class="check-name ${c.ok ? '' : 'bad'}">
              <i data-lucide="${c.ok ? 'circle-check' : 'circle-alert'}"></i>${escapeHtml(c.name)}
            </span>
            <span>${escapeHtml(c.installed || '未安装')}${!c.ok ? ` / 需要 ${escapeHtml(c.required || '检查')}` : ''}</span>
          </div>
        `).join('')}
      </div>
    </section>
  `;
  $('#diagnosis-content').innerHTML = versions + checks + `
    <section class="panel diagnostic-log">
      <div class="between">
        <h3>完整依赖一致性检查</h3>
        <span class="chip">${data.pip_ok ? '通过' : '发现依赖冲突'}</span>
      </div>
      <pre class="log-pre">${escapeHtml(data.pip_output || '没有检测输出')}</pre>
    </section>
  `;
  icons($('#diagnosis-content'));
}

async function repairPlan() {
  await confirmAction(
    '生成环境修复方案',
    '将重新检测核心依赖，并从当前 Python 包索引解析缺失或不匹配的依赖。此步骤仅生成方案；请先停止 ComfyUI。',
    async () => {
      const plan = await job('/api/repair/plan', {}, '修复方案生成');
      await loadDiagnosis();
      if (!plan.changes.length) {
        toast(plan.message || '没有需要自动修复的依赖');
        return;
      }
      modal(
        '确认环境修复方案',
        `<p class="modal-message">以下 ${plan.changes.length} 个依赖将安装或调整到指定版本。执行前保存当前依赖清单，GPU 与二进制基础组件保持锁定。</p>
        <div class="repair-list">
          ${plan.changes.map(change => `<div class="repair-row"><span>${escapeHtml(change.name)}</span><span>${escapeHtml(change.previous || '未安装')} → ${escapeHtml(change.version)}</span></div>`).join('')}
        </div>
        <p class="field-hint">安装可能访问当前包索引。依赖清单保存在 launcher/data/repair-plans，不提供环境整体自动回滚。</p>
        <div class="modal-actions">
          <button class="button" id="cancel-repair">取消</button>
          <button class="button primary" id="apply-repair">执行修复</button>
        </div>`,
      );
      $('#cancel-repair').onclick = closeModal;
      $('#apply-repair').onclick = () => {
        closeModal();
        safely(async () => {
          state.diagnosis = await job('/api/repair/apply', { id: plan.id }, '环境修复');
          renderDiagnosis();
        });
      };
    },
    '生成方案',
  );
}

function settings() {
  const c = state.config;
  modal(
    '启动器设置',
    `<form id="settings-form">
      <div class="form-field">
        <label for="cfg-root">ComfyUI 程序目录</label>
        <input id="cfg-root" value="${escapeHtml(c.comfy_root)}" required>
      </div>
      <div class="form-field">
        <label for="cfg-python">Python 可执行文件</label>
        <input id="cfg-python" value="${escapeHtml(c.python)}" required>
      </div>
      <div class="form-row">
        <div class="form-field">
          <label for="cfg-port">ComfyUI 端口</label>
          <input type="number" min="1024" max="65535" id="cfg-port" value="${c.comfy_port}" required>
        </div>
        <div class="form-field">
          <label for="cfg-profile">启动模式</label>
          <select id="cfg-profile">
            <option value="standard" ${c.profile === 'standard' ? 'selected' : ''}>默认 Python 环境</option>
            <option value="h3" ${c.profile === 'h3' ? 'selected' : ''}>H3 · 独立 CUDA 13.0</option>
          </select>
        </div>
      </div>
      <label class="check-field"><input id="cfg-lowvram" type="checkbox" ${c.lowvram ? 'checked' : ''}>启用低显存模式（--lowvram）</label>
      <label class="check-field"><input id="cfg-open" type="checkbox" ${c.open_editor ? 'checked' : ''}>启动就绪后自动进入内置 ComfyUI 工作台</label>
      <div class="cache-row">
        <div>
          <div class="field-label">桌面窗口浏览器缓存（WebView2）</div>
          <span class="field-hint" id="cache-stats">正在统计占用…</span>
        </div>
        <button type="button" class="button small" id="clear-cache">清理缓存</button>
      </div>
      <p class="field-hint">保存设置需要先停止服务。H3 模式使用你现有的独立运行环境。</p>
      <div class="modal-actions">
        <button type="button" class="button" id="cancel-settings">取消</button>
        <button class="button primary" type="submit">保存设置</button>
      </div>
    </form>`,
  );
  $('#cancel-settings').onclick = closeModal;
  api('/api/cache')
    .then(info => text('#cache-stats', `当前约 ${size(info.bytes)} · ${info.files} 个文件`))
    .catch(() => text('#cache-stats', '暂无法读取缓存大小'));
  $('#clear-cache').onclick = () => safely(async () => {
    const btn = $('#clear-cache');
    btn.disabled = true;
    try {
      const result = await api('/api/cache/clear', {});
      text('#cache-stats', `已释放 ${size(result.freed_bytes)}，当前剩余 ${size(result.remaining_bytes)}`);
      toast(`已清理浏览器缓存 ${size(result.freed_bytes)}${result.skipped_files ? '（部分占用中文件将在重启窗口后释放）' : ''}`);
    } finally {
      btn.disabled = false;
    }
  });
  $('#settings-form').onsubmit = event => {
    event.preventDefault();
    const body = {
      comfy_root: $('#cfg-root').value.trim(),
      python: $('#cfg-python').value.trim(),
      comfy_port: Number($('#cfg-port').value),
      profile: $('#cfg-profile').value,
      lowvram: $('#cfg-lowvram').checked,
      open_editor: $('#cfg-open').checked,
    };
    safely(async () => {
      const previousPort = state.config.comfy_port;
      state.config = await api('/api/config', body);
      state.diagnosis = null;
      applyConfig();
      closeModal();
      if (previousPort !== state.config.comfy_port) {
        location.reload();
        return;
      }
      await Promise.all([loadModels(), loadNodes(), refreshStatus(), loadGallerySettings()]);
      toast('设置已保存');
    });
  };
}

function applyConfig() {
  state.editorUrl = `http://127.0.0.1:${state.config.comfy_port}`;
  text('#footer-address', `LOCAL / 127.0.0.1:${state.config.comfy_port}`);
}

function logs() {
  go('terminal');
  selectTerminal('comfy');
}

function jobDetails() {
  const jobs = [...(state.status?.jobs || [])].reverse();
  const statusLabels = { queued: '等待中', running: '执行中', success: '已完成', error: '失败' };
  modal(
    '操作记录',
    jobs.length
      ? jobs.map(j => `
        <article class="job-item">
          <div class="between">
            <h3>${escapeHtml(j.title)}</h3>
            <span class="status-text ${j.status === 'error' ? 'error' : ''}">${statusLabels[j.status]}</span>
          </div>
          <p>${timeLabel(j.created)}</p>
          ${j.error ? `<pre class="log-pre">${escapeHtml(j.error)}</pre>` : ''}
          <details ${j.status === 'running' ? 'open' : ''}>
            <summary>操作详情</summary>
            <pre class="log-pre">${escapeHtml(j.log.join('\n') || '等待执行…')}</pre>
          </details>
        </article>
      `).join('')
      : '<div class="empty"><h3>还没有操作记录</h3><p>启动、更新和环境检测等记录会显示在这里。</p></div>',
  );
}

function terminalText(selector, value) {
  const el = $(selector);
  value = value.replace(/\x1b\[[0-?]*[ -/]*[@-~]/g, '').replace(/\r\n?/g, '\n');
  const changed = el.textContent !== value;
  if (changed) el.textContent = value;
  if (changed && $('#terminal-follow').checked) {
    el.scrollTop = el.scrollHeight;
  }
}

function renderTerminal() {
  const shell = terminal.tab === 'shell';
  const service = state.status?.service || {};
  const jobs = state.status?.jobs || [];
  const recovering = service.state === 'unresponsive';
  const canForceStop = recovering && Boolean(service.stoppable);
  const serviceBusy = Boolean(activeServiceJob(jobs));

  $$('[data-terminal-tab]').forEach(button => {
    const active = button.dataset.terminalTab === terminal.tab;
    button.classList.toggle('active', active);
    button.setAttribute('aria-selected', String(active));
    button.tabIndex = active ? 0 : -1;
  });
  $('#terminal-panel-comfy').hidden = shell;
  $('#terminal-panel-shell').hidden = !shell;
  $('#terminal-command-form').hidden = !shell || !terminal.running;
  $('#terminal-comfy-empty').hidden = Boolean($('#terminal-comfy-output').textContent);
  $('#terminal-shell-empty').hidden = terminal.running || Boolean(terminal.shellText);
  $('#terminal-command').disabled = !terminal.running || terminal.changing || !state.connected;
  $('#terminal-send').disabled = $('#terminal-command').disabled || terminal.busy;
  $('#terminal-open').disabled = terminal.changing || !state.connected;

  const interruptBtn = $('#terminal-interrupt');
  if (interruptBtn) {
    interruptBtn.hidden = !shell || !terminal.running || !terminal.busy;
    interruptBtn.disabled = terminal.changing || terminal.closing || !state.connected;
  }

  const button = $('#terminal-toggle');
  const running = shell ? terminal.running : service.online;
  const status = shell
    ? (terminal.closing ? '正在关闭终端' : terminal.running ? (terminal.busy ? '命令执行中' : 'PowerShell 会话已开启') : '终端已关闭')
    : (service.online ? `ComfyUI 运行中 · PID ${service.pid || '—'}` : recovering ? 'ComfyUI 响应较慢 · 正在确认连接' : service.state === 'starting' ? 'ComfyUI 正在启动' : 'ComfyUI 未启动');
  $('#terminal-session-status').innerHTML = `<span class="pulse-dot ${running ? '' : 'stopped'}"></span><span>${escapeHtml(status)}</span>`;
  text('#terminal-location', shell ? terminal.cwd : (state.editorUrl || ''));
  text(
    '#terminal-toggle span',
    shell
      ? (running ? '关闭终端' : '开启终端')
      : (service.online ? '停止 ComfyUI' : canForceStop ? '强制停止 ComfyUI' : recovering ? '等待引擎响应…' : service.state === 'starting' ? '正在启动…' : '启动 ComfyUI'),
  );
  button.classList.toggle('danger', Boolean(running || (!shell && canForceStop)));
  button.classList.toggle('primary', !running && (shell || !canForceStop));
  button.disabled = !state.connected
    || terminal.changing
    || (shell
      ? terminal.closing
      : serviceBusy || (recovering && !canForceStop) || service.state === 'starting' || Boolean(service.online && !service.stoppable));
  text(
    '#terminal-footnote',
    shell
      ? (terminal.busy ? '命令执行中 · 可点击中断命令停止子进程，或关闭终端结束整个会话' : 'Enter 执行 · Shift+Enter 换行 · ↑↓ 历史命令')
      : '实时日志 · 每秒增量刷新 · 清空显示保留日志文件',
  );
}

function consumeTerminal(data) {
  if (data.reset || data.session !== terminal.session) terminal.shellText = '';
  Object.assign(terminal, {
    session: data.session,
    cursor: data.cursor,
    running: data.running,
    busy: data.busy,
    closing: data.closing,
    cwd: data.cwd,
  });
  terminal.shellText = (terminal.shellText + data.text).slice(-200000);
  terminalText('#terminal-shell-output', terminal.shellText);
  renderTerminal();
}

async function refreshTerminal() {
  if (state.page !== 'terminal' || terminal.polling || terminal.changing || !state.connected || exitView.closing || exitView.closed) {
    return;
  }
  terminal.polling = true;
  const revision = terminal.revision;
  try {
    if (terminal.tab === 'comfy') {
      const query = terminal.comfyOffset != null ? `?since=${terminal.comfyOffset}` : '';
      const data = await api('/api/logs' + query);
      if (revision !== terminal.revision) return;
      if (data.reset || terminal.comfyOffset == null) {
        terminal.comfyText = data.text;
      } else if (data.text) {
        terminal.comfyText = (terminal.comfyText + data.text).slice(-200000);
      }
      terminal.comfyOffset = data.size;
      terminalText('#terminal-comfy-output', terminal.comfyText);
      renderTerminal();
    } else {
      const data = await api('/api/terminal/read', { session: terminal.session, cursor: terminal.cursor });
      if (revision !== terminal.revision) return;
      consumeTerminal(data);
    }
    $('#terminal-card-error')?.remove();
  } catch (error) {
    if (!$('#terminal-card-error')) {
      const el = document.createElement('div');
      el.id = 'terminal-card-error';
      el.className = 'terminal-error';
      $('.terminal-card').append(el);
    }
    text('#terminal-card-error', '终端连接暂时不可用：' + error.message);
  } finally {
    terminal.polling = false;
  }
}

function selectTerminal(tab) {
  terminal.tab = tab;
  terminal.revision++;
  renderTerminal();
  refreshTerminal();
}

async function interruptTerminal() {
  if (!terminal.running || !terminal.busy) return;
  await api('/api/terminal/interrupt', { session: terminal.session });
  toast('已尝试中断正在运行的外部命令');
  refreshTerminal();
}

async function toggleTerminal() {
  terminal.revision++;
  if (terminal.tab === 'comfy') {
    const service = state.status?.service;
    if (service?.online || (service?.state === 'unresponsive' && service?.stoppable)) {
      await launch();
      return;
    }
    terminal.changing = true;
    renderTerminal();
    try {
      await job('/api/start', {}, '启动 ComfyUI');
      await refreshStatus();
    } finally {
      terminal.changing = false;
      renderTerminal();
      refreshTerminal();
    }
    return;
  }
  terminal.changing = true;
  renderTerminal();
  try {
    const data = await api(
      terminal.running ? '/api/terminal/stop' : '/api/terminal/start',
      terminal.running ? { session: terminal.session } : {},
    );
    consumeTerminal(data);
  } finally {
    terminal.changing = false;
    renderTerminal();
    refreshTerminal();
    if (terminal.tab === 'shell' && terminal.running) {
      $('#terminal-command').focus({ preventScroll: true });
    }
  }
}

async function sendTerminalCommand() {
  const input = $('#terminal-command');
  const command = input.value;
  if (!command.trim() || terminal.busy || terminal.changing) return;
  terminal.revision++;
  terminal.busy = true;
  renderTerminal();
  try {
    await api('/api/terminal/input', { session: terminal.session, command });
  } catch (error) {
    terminal.busy = false;
    renderTerminal();
    throw error;
  }
  terminal.history.push(command);
  terminal.history = terminal.history.slice(-100);
  terminal.historyIndex = terminal.history.length;
  terminal.draft = '';
  input.value = '';
  terminal.busy = true;
  renderTerminal();
  refreshTerminal();
}

async function startComfy() {
  $('#editor-start').disabled = true;
  try {
    await job('/api/start', {}, '启动 ComfyUI');
    await refreshStatus();
    if (state.config?.open_editor !== false || state.workspaceOpen) {
      enterWorkspace();
    }
  } finally {
    $('#editor-start').disabled = false;
  }
}

async function launch() {
  const service = state.status?.service;
  if (service?.online) {
    await confirmAction(
      '停止 ComfyUI',
      '将停止已确认属于当前 ComfyUI 安装的本地服务。正在执行或排队的生成任务需要先在节点界面完成或取消。',
      async () => {
        await job('/api/stop', {}, '停止服务');
        await refreshStatus();
      },
      '停止服务',
      true,
    );
  } else if (service?.state === 'unresponsive' && service?.stoppable) {
    await confirmAction(
      '强制停止无响应的 ComfyUI',
      '当前 ComfyUI 进程未响应状态查询，可能正在加载大模型或已经卡死。确认立即终止该进程吗？',
      async () => {
        await job('/api/stop', {}, '强制停止服务');
        await refreshStatus();
      },
      '强制停止',
      true,
    );
  } else {
    await startComfy();
  }
}

document.addEventListener('click', event => {
  const goButton = event.target.closest('[data-page],[data-go]');
  if (goButton) go(goButton.dataset.page || goButton.dataset.go);
  const folder = event.target.closest('[data-folder]');
  if (folder) safely(() => api('/api/reveal', { kind: folder.dataset.folder }));
  const editor = event.target.closest('[data-editor]');
  if (editor) enterWorkspace();
  const reveal = event.target.closest('[data-reveal-model]');
  if (reveal) safely(() => api('/api/reveal', { kind: 'model', path: reveal.dataset.revealModel }));
  const rename = event.target.closest('[data-rename-model]');
  if (rename) renameDialog(rename.dataset.renameModel);
  const check = event.target.closest('[data-node-check]');
  if (check) safely(() => nodeCheck(check.dataset.nodeCheck));
  const update = event.target.closest('[data-node-update]');
  if (update) nodeUpdate(update.dataset.nodeUpdate);
  const rollback = event.target.closest('[data-node-rollback]');
  if (rollback) nodeRollback(rollback.dataset.nodeRollback);
});

$('#modal-close').onclick = closeModal;
$('#modal').addEventListener('click', event => {
  if (event.target === $('#modal')) {
    const rect = $('#modal').getBoundingClientRect();
    if (event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom) {
      closeModal();
    }
  }
});
$('#modal').addEventListener('cancel', event => {
  if (exitView.closing || exitView.closed) {
    event.preventDefault();
    return;
  }
  if (modalCleanup) {
    modalCleanup();
    modalCleanup = null;
  }
});

$('#launch-button').onclick = () => safely(launch);
$('#settings-button').onclick = () => { if (state.config) settings(); };
$('#logs-button').onclick = () => safely(logs);
$('#job-button').onclick = jobDetails;
$('#task-details').onclick = jobDetails;
$('#model-search').addEventListener('input', () => {
  clearTimeout(modelSearchTimer);
  modelSearchTimer = setTimeout(renderModels, 150);
});
$('#model-category').addEventListener('change', renderModels);
$('#import-model').onclick = importDialog;
$('#scan-models').onclick = () => safely(async () => {
  await job('/api/models/scan', {}, '模型扫描');
  await loadModels();
});
$('#diagnose-button').onclick = () => safely(diagnose);
$('#repair-plan-button').onclick = () => safely(repairPlan);
$('#gpu-device-select').addEventListener('change', event => {
  state.gpuIndex = Number(event.target.value) || 0;
  renderGpu();
});
window.addEventListener('hashchange', () => go(location.hash.slice(1)));
new ResizeObserver(() => {
  if (state.page === 'gpu') renderGpu();
}).observe($('#gpu-chart'));

$$('[data-terminal-tab]').forEach(button => {
  button.onclick = () => selectTerminal(button.dataset.terminalTab);
  button.onkeydown = event => {
    if (['ArrowLeft', 'ArrowRight'].includes(event.key)) {
      event.preventDefault();
      const next = terminal.tab === 'comfy' ? 'shell' : 'comfy';
      selectTerminal(next);
      $(`[data-terminal-tab="${next}"]`).focus();
    }
  };
});

$('#terminal-toggle').onclick = () => safely(toggleTerminal);
$('#terminal-open').onclick = () => safely(toggleTerminal);
$('#terminal-interrupt').onclick = () => safely(interruptTerminal);
$('#terminal-command-form').onsubmit = event => {
  event.preventDefault();
  safely(sendTerminalCommand);
};
$('#terminal-command').onkeydown = event => {
  const input = event.currentTarget;
  if (event.isComposing) return;
  if (event.key === 'Enter' && !event.shiftKey) {
    event.preventDefault();
    safely(sendTerminalCommand);
  }
  if (['ArrowUp', 'ArrowDown'].includes(event.key) && !input.value.includes('\n') && terminal.history.length) {
    event.preventDefault();
    if (terminal.historyIndex === terminal.history.length) terminal.draft = input.value;
    terminal.historyIndex = Math.max(0, Math.min(terminal.history.length, terminal.historyIndex + (event.key === 'ArrowUp' ? -1 : 1)));
    input.value = terminal.historyIndex === terminal.history.length ? terminal.draft : terminal.history[terminal.historyIndex];
  }
};
$('#terminal-clear').onclick = () => {
  if (terminal.tab === 'shell') {
    terminal.shellText = '';
    terminalText('#terminal-shell-output', '');
  } else {
    terminal.comfyText = '';
    terminalText('#terminal-comfy-output', '');
  }
  renderTerminal();
};
$('#terminal-copy').onclick = () => safely(async () => {
  const value = $(terminal.tab === 'shell' ? '#terminal-shell-output' : '#terminal-comfy-output').textContent;
  if (value) {
    await navigator.clipboard.writeText(value);
    toast('终端输出已复制');
  }
});
setInterval(refreshTerminal, 1000);

$('#exit-button').onclick = requestLauncherClose;
$('#gallery-toggle').onclick = () => safely(toggleGallery);
$('#gallery-refresh-networks').onclick = () => safely(async () => {
  await loadGallerySettings();
  toast('局域网地址已刷新');
});
$('#gallery-copy').onclick = () => safely(async () => {
  if (galleryView.data?.url) {
    await navigator.clipboard.writeText(galleryView.data.url);
    toast('手机访问地址已复制');
  }
});
$('#gallery-preview-toggle').onclick = () => {
  if (!$('#gallery-inline-preview').hidden) {
    closeGalleryPreview();
    return;
  }
  $('#gallery-frame').src = state.galleryUrl.replace(/\/$/, '') + '/';
  $('#gallery-inline-preview').hidden = false;
  text('#gallery-preview-toggle span', '收起预览');
};

$('#editor-back').onclick = () => leaveWorkspace();
$('#editor-start').onclick = () => safely(startComfy);
$('#editor-fullscreen').onclick = toggleEditorFullscreen;
const reloadWorkspace = () => {
  const service = state.status?.service;
  if (service?.online || service?.state === 'unresponsive') {
    loadEditorFrame(true);
    syncWorkspace();
  }
};
$('#editor-reload').onclick = reloadWorkspace;
$('#editor-retry').onclick = reloadWorkspace;
$('#comfy-frame').addEventListener('load', () => {
  if (!$('#comfy-frame').hasAttribute('src')) return;
  clearTimeout(state.frameTimer);
  state.frameLoaded = true;
  state.frameTimedOut = false;
  syncWorkspace();
});
$('#comfy-frame').addEventListener('error', () => {
  clearTimeout(state.frameTimer);
  state.frameTimedOut = true;
  syncWorkspace();
});
document.addEventListener('fullscreenchange', () => {
  const active = Boolean(document.fullscreenElement);
  const button = $('#editor-fullscreen');
  button.innerHTML = `<i data-lucide="${active ? 'minimize' : 'maximize'}"></i><span>${active ? '退出全屏' : '全屏显示'}</span>`;
  button.setAttribute('aria-label', active ? '退出全屏' : '全屏显示');
  button.setAttribute('aria-pressed', String(active));
  icons(button);
});

async function init() {
  icons();
  try {
    await bootstrapApp();
    await refreshStatus();
    go(location.hash.slice(1) || 'home');
  } catch (error) {
    toast('启动器初始化失败：' + error.message, true);
  }
  setInterval(refreshStatus, 2500);
}

init();
