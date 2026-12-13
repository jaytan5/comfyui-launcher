'use strict';

const $ = selector => document.querySelector(selector);
const PAGE_SIZE = 24;
const state = {
  items: [],
  total: 0,
  loading: false,
  query: '',
  folder: '',
  index: 0,
  headSignature: '',
  folderSignature: '',
  pendingReset: false,
};

const escapeHtml = value => String(value ?? '').replace(/[&<>"']/g, ch => ({
  '&': '&amp;',
  '<': '&lt;',
  '>': '&gt;',
  '"': '&quot;',
  "'": '&#39;',
}[ch]));

const formatSize = bytes => (
  bytes >= 1024 ** 2
    ? (bytes / 1024 ** 2).toFixed(1) + ' MB'
    : (bytes / 1024).toFixed(0) + ' KB'
);

const formatTime = value => new Date(value * 1000).toLocaleString('zh-CN', {
  hour12: false,
  month: '2-digit',
  day: '2-digit',
  hour: '2-digit',
  minute: '2-digit',
});

const signature = data => data.items.map(item => item.id + ':' + item.version).join(',') + ':' + data.total;
const fileUrl = item => `/file/${item.id}?v=${encodeURIComponent(item.version)}`;

function renderCard(item, index) {
  return `
    <article class="image-card">
      <button class="image-button" data-image="${index}" aria-label="预览 ${escapeHtml(item.name)}">
        <img src="${fileUrl(item)}" alt="${escapeHtml(item.name)}" loading="lazy" decoding="async">
      </button>
      <div class="image-info">
        <strong title="${escapeHtml(item.name)}">${escapeHtml(item.name)}</strong>
        <div class="image-meta">
          <span>${escapeHtml(item.folder || formatTime(item.modified))}</span>
          <span>${formatSize(item.size)}</span>
        </div>
      </div>
    </article>
  `;
}

async function loadImages(reset = false, quiet = false) {
  if (state.loading) {
    if (reset && !quiet) state.pendingReset = true;
    return;
  }
  state.loading = true;
  $('#refresh').disabled = true;
  $('#load-more').disabled = true;
  const query = state.query;
  const folder = state.folder;
  const offset = reset ? 0 : state.items.length;
  try {
    const response = await fetch(
      `/api/images?limit=${PAGE_SIZE}&offset=${offset}&q=${encodeURIComponent(query)}&folder=${encodeURIComponent(folder)}`,
      { cache: 'no-store' },
    );
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || '暂时无法连接，请重试。');
    if (query !== state.query || folder !== state.folder) {
      state.pendingReset = true;
      return;
    }
    if (quiet) {
      if (signature(data) === state.headSignature) {
        $('#gallery-error').hidden = true;
        return;
      }
      // Keep a long/scrolled list in place while still checking for new files.
      if (state.items.length > PAGE_SIZE || window.scrollY > 200 || $('#viewer').open) {
        $('#new-images').hidden = false;
        return;
      }
    }
    let appended = [];
    let startIndex = 0;
    if (reset) {
      state.items = data.items;
      state.headSignature = signature(data);
      $('#new-images').hidden = true;
    } else {
      startIndex = state.items.length;
      appended = data.items;
      state.items.push(...data.items);
    }
    state.total = data.total;
    renderImages(data, reset, appended, startIndex);
    $('#gallery-error').hidden = true;
  } catch (error) {
    $('#gallery-error').textContent = error.message;
    $('#gallery-error').hidden = false;
  } finally {
    state.loading = false;
    $('#refresh').disabled = false;
    $('#load-more').disabled = false;
    if (state.pendingReset) {
      state.pendingReset = false;
      loadImages(true);
    }
  }
}

function renderImages(data, reset = true, appended = [], startIndex = 0) {
  $('#gallery-summary').textContent = `${data.total.toLocaleString()} 张图片 · 最新保存优先 · 直接读取原文件`;
  const grid = $('#image-grid');
  if (!reset && grid.insertAdjacentHTML) {
    if (appended.length) {
      grid.insertAdjacentHTML('beforeend', appended.map((item, idx) => renderCard(item, startIndex + idx)).join(''));
    }
  } else {
    grid.innerHTML = state.items.map((item, index) => renderCard(item, index)).join('');
  }
  const folderSig = (data.folders || []).join('\x00');
  if (folderSig !== state.folderSignature) {
    state.folderSignature = folderSig;
    $('#folder').innerHTML = '<option value="">全部文件夹</option>'
      + data.folders.map(folder => `<option value="${escapeHtml(folder)}">${escapeHtml(folder)}</option>`).join('');
    $('#folder').value = state.folder;
  }
  $('#no-images').hidden = state.items.length !== 0;
  $('#load-more').hidden = !data.has_more;
  $('#load-status').textContent = state.items.length
    ? `已显示 ${state.items.length} / ${data.total.toLocaleString()} 张`
    : '';
}

function openImage(index) {
  if (index < 0 || index >= state.items.length) return;
  state.index = index;
  const item = state.items[index];
  $('#viewer-image').src = fileUrl(item);
  $('#viewer-name').textContent = item.name;
  $('#viewer-detail').textContent = `${item.folder ? item.folder + ' · ' : ''}${formatTime(item.modified)} · ${formatSize(item.size)}`;
  const totalHint = state.total > state.items.length ? ` (共 ${state.total})` : '';
  $('#viewer-index').textContent = `${index + 1} / ${state.items.length}${totalHint}`;
  $('#download-original').href = '/download/' + item.id;
  $('#previous').disabled = index === 0;
  $('#next').disabled = index === state.items.length - 1;
  if (!$('#viewer').open) $('#viewer').showModal();
}

$('#refresh').onclick = () => loadImages(true);
$('#load-more').onclick = () => loadImages();
$('#new-images').onclick = () => {
  window.scrollTo({ top: 0, behavior: 'smooth' });
  loadImages(true);
};

let searchTimer;
$('#search').oninput = () => {
  clearTimeout(searchTimer);
  searchTimer = setTimeout(() => {
    state.query = $('#search').value.trim();
    loadImages(true);
  }, 300);
};
$('#folder').onchange = () => {
  state.folder = $('#folder').value;
  loadImages(true);
};

$('#image-grid').onclick = event => {
  const target = event.target.closest('[data-image]');
  if (target) openImage(Number(target.dataset.image));
};
$('#viewer-close').onclick = () => $('#viewer').close();
$('#previous').onclick = () => openImage(state.index - 1);
$('#next').onclick = () => openImage(state.index + 1);
$('#viewer').addEventListener('close', () => $('#viewer-image').removeAttribute('src'));

document.addEventListener('keydown', event => {
  if (!$('#viewer').open) return;
  if (event.key === 'ArrowLeft') openImage(state.index - 1);
  if (event.key === 'ArrowRight') openImage(state.index + 1);
});

let touchStart = null;
$('#viewer-stage').addEventListener('touchstart', event => {
  touchStart = event.changedTouches[0].clientX;
}, { passive: true });
$('#viewer-stage').addEventListener('touchend', event => {
  if (touchStart === null) return;
  const difference = event.changedTouches[0].clientX - touchStart;
  if (Math.abs(difference) > 70) openImage(state.index + (difference < 0 ? 1 : -1));
  touchStart = null;
}, { passive: true });

setInterval(() => {
  if (!document.hidden && !$('#viewer').open) loadImages(true, true);
}, 3000);
document.addEventListener('visibilitychange', () => {
  if (!document.hidden && !$('#viewer').open) loadImages(true, true);
});

loadImages(true);
