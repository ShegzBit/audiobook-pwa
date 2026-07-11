"use strict";

if (typeof PAGE !== 'undefined' && PAGE === 'batch') {
  const urlInput        = document.getElementById('batch-url');
  const voiceSelect     = document.getElementById('batch-voice');
  const chaptersInput   = document.getElementById('batch-chapters');
  const rateRange       = document.getElementById('batch-rate');
  const rateLabel       = document.getElementById('batch-rate-label');
  const btnStart        = document.getElementById('btn-start-batch');
  const submitStatus    = document.getElementById('batch-submit-status');
  const submitLabel     = document.getElementById('batch-submit-label');
  const batchList       = document.getElementById('batch-list');

  const toggleAutoQueue    = document.getElementById('toggle-batch-auto-queue');
  const toggleAutoDownload = document.getElementById('toggle-batch-auto-download');
  const toggleAutoPlay     = document.getElementById('toggle-batch-auto-play');

  function initToggle(el, key, def) {
    const stored = localStorage.getItem(key);
    el.checked = stored !== null ? stored === 'true' : def;
    el.addEventListener('change', () => localStorage.setItem(key, el.checked));
  }
  initToggle(toggleAutoQueue,    'batch-auto-queue-enabled',    true);
  initToggle(toggleAutoDownload, 'batch-auto-download-enabled', true);
  initToggle(toggleAutoPlay,     'batch-auto-play-enabled',     true);

  rateRange.addEventListener('input', () => {
    const v = parseInt(rateRange.value);
    rateLabel.textContent = v >= 0 ? `+${v}%` : `${v}%`;
  });

  function rateValue() {
    const v = parseInt(rateRange.value);
    return v >= 0 ? `+${v}%` : `${v}%`;
  }

  function fmtDuration(sec) {
    if (sec == null) return '';
    const m = Math.floor(sec / 60), s = Math.floor(sec % 60);
    return m ? `${m}m ${s}s` : `${s}s`;
  }

  const downloadedItems = new Set();
  const playedItems     = new Set();

  const COLLAPSED_KEY = 'batch-collapsed';
  function loadCollapsed() {
    try {
      const stored = localStorage.getItem(COLLAPSED_KEY);
      return stored ? new Set(JSON.parse(stored)) : new Set();
    } catch { return new Set(); }
  }
  function saveCollapsed() {
    localStorage.setItem(COLLAPSED_KEY, JSON.stringify([...collapsedBatches]));
  }
  const collapsedBatches = loadCollapsed();

  btnStart.addEventListener('click', createBatch);
  urlInput.addEventListener('keydown', (e) => { if (e.key === 'Enter') createBatch(); });

  async function createBatch() {
    const url = urlInput.value.trim();
    if (!url) { urlInput.focus(); return; }
    const chapters = parseInt(chaptersInput.value) || 10;

    btnStart.disabled = true;
    submitStatus.style.display = 'block';
    submitLabel.textContent = 'Generating chapter URLs…';

    try {
      const resp = await fetch('/api/batches', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          source_url: url,
          total_chapters: Math.min(Math.max(chapters, 1), 50),
          voice: voiceSelect.value,
          rate: rateValue(),
        }),
      });

      if (!resp.ok) {
        const d = await resp.json();
        submitLabel.textContent = 'Error: ' + (d.detail || 'Unknown error');
        btnStart.disabled = false;
        return;
      }

      const { batch_id } = await resp.json();
      submitStatus.style.display = 'none';
      urlInput.value = '';
      btnStart.disabled = false;
      fetchBatchList();
    } catch (e) {
      submitLabel.textContent = 'Error: ' + e.message;
      btnStart.disabled = false;
    }
  }

  let listPollTimer = null;

  function fetchBatchList() {
    fetch('/api/batches?status=running')
      .then(r => r.ok ? r.json() : [])
      .then(batches => renderBatchList(batches))
      .catch(() => {});
  }

  function renderBatchList(batches) {
    if (!batches.length) {
      batchList.innerHTML = '<div class="empty-state"><p class="muted">No batches yet. Enter a URL above to get started.</p></div>';
      return;
    }

    batchList.innerHTML = batches.map(b => {
      const pct = b.total_chapters > 0 ? Math.round(b.completed_chapters / b.total_chapters * 100) : 0;
      const isRunning = b.status === 'running';
      const isCollapsed = collapsedBatches.has(b.batch_id);
      return `<div class="card batch-card${isCollapsed ? ' collapsed' : ''}" id="batch-card-${b.batch_id}">
        <div class="batch-header">
          <div class="batch-info">
            <span class="batch-title-row">
              <span class="batch-toggle" onclick="toggleCollapse('${b.batch_id}')">&#9660;</span>
              <span class="batch-title">${esc(b.title)}</span>
            </span>
            <span class="batch-meta">${b.completed_chapters} / ${b.total_chapters} chapters</span>
          </div>
          <span class="batch-status-tag status-${b.status}">${b.status}</span>
        </div>
        <div class="progress-bar-wrap">
          <div class="progress-track">
            <div class="progress-fill" style="width:${pct}%"></div>
            <span class="progress-pct">${pct}%</span>
          </div>
        </div>
        <div class="batch-items" id="batch-items-${b.batch_id}">
          <p class="muted">Loading…</p>
        </div>
        <div class="btn-row">
          ${isRunning ? `<button class="btn btn-sm btn-secondary" onclick="cancelBatch('${b.batch_id}')">Cancel</button>` : ''}
          <button class="btn btn-sm btn-danger" onclick="deleteBatch('${b.batch_id}')">Delete</button>
        </div>
      </div>`;
    }).join('');

    batches.forEach(b => {
      if (['running', 'done', 'error'].includes(b.status)) {
        fetchBatchDetail(b.batch_id);
      }
    });

    const hasRunning = batches.some(b => b.status === 'running');
    if (hasRunning) {
      if (!listPollTimer) {
        listPollTimer = setInterval(() => {
          batches.forEach(b => {
            if (b.status === 'running') fetchBatchDetail(b.batch_id);
          });
        }, 2000);
      }
    } else {
      if (listPollTimer) { clearInterval(listPollTimer); listPollTimer = null; }
    }

    const validIds = new Set(batches.map(b => b.batch_id));
    let changed = false;
    for (const id of collapsedBatches) {
      if (!validIds.has(id)) { collapsedBatches.delete(id); changed = true; }
    }
    if (changed) saveCollapsed();
  }

  async function fetchBatchDetail(batchId) {
    try {
      const resp = await fetch(`/api/batches/${batchId}`);
      if (!resp.ok) return;
      const data = await resp.json();
      renderBatchItems(batchId, data);
      updateBatchCardSummary(batchId, data);
    } catch (_) {}
  }

  function updateBatchCardSummary(batchId, data) {
    const card = document.getElementById(`batch-card-${batchId}`);
    if (!card) return;
    const pct = data.total_chapters > 0 ? Math.round(data.completed_chapters / data.total_chapters * 100) : 0;
    const meta = card.querySelector('.batch-meta');
    if (meta) meta.textContent = `${data.completed_chapters} / ${data.total_chapters} chapters`;
    const fill = card.querySelector('.progress-fill');
    if (fill) fill.style.width = pct + '%';
    const pctEl = card.querySelector('.progress-pct');
    if (pctEl) pctEl.textContent = pct + '%';
    const tag = card.querySelector('.batch-status-tag');
    if (tag) { tag.className = 'batch-status-tag status-' + data.status; tag.textContent = data.status; }
  }

  function renderBatchItems(batchId, data) {
    const container = document.getElementById(`batch-items-${batchId}`);
    if (!container) return;

    container.innerHTML = data.items.map(item => {
      const title = item.chapter ? esc(item.chapter.title)
        : item.status === 'pending' ? 'Waiting…'
        : item.url.split('/').pop() || '…';
      const syn = item.chapter?.synthesis_duration_seconds;
      const audio = item.chapter?.audio_duration_seconds;
      const timeParts = [];
      if (syn != null) timeParts.push(`synth ${fmtDuration(syn)}`);
      if (audio != null) timeParts.push(`audio ${fmtDuration(audio)}`);
      const timeStr = timeParts.length ? timeParts.join(' · ') : '';
      return `<div class="batch-item batch-item-${item.status}">
        <span class="item-num">#${item.chapter_number}</span>
        <span class="item-title">${title}</span>
        <span class="item-status-tag ${item.status}">${item.status}</span>
        ${timeStr ? `<span class="item-time tag">${esc(timeStr)}</span>` : ''}
        ${item.chapter ? `<button class="btn btn-sm btn-secondary item-play" data-audio="${esc(item.chapter.audio_url)}" data-title="${esc(item.chapter.title)}">Play</button>` : ''}
        ${item.chapter ? `<button class="btn btn-sm btn-secondary item-download" data-audio="${esc(item.chapter.audio_url)}" data-title="${esc(item.chapter.title)}">DL</button>` : ''}
        ${item.error_msg ? `<span class="item-error">${esc(item.error_msg)}</span>` : ''}
      </div>`;
    }).join('');

    container.querySelectorAll('.item-play').forEach(btn => {
      btn.addEventListener('click', () => {
        _player.loadEpisode({
          episodeId: null,
          audioUrl: btn.dataset.audio,
          startPos: 0,
          title: btn.dataset.title,
          wordCount: 0,
          novelId: null,
          autoPlay: true,
        });
      });
    });

    container.querySelectorAll('.item-download').forEach(btn => {
      btn.addEventListener('click', () => {
        const a = document.createElement('a');
        a.href = btn.dataset.audio;
        a.download = btn.dataset.title.replace(/[^a-z0-9 ]/gi, '_') + '.mp3';
        document.body.appendChild(a);
        a.click();
        a.remove();
      });
    });

    if (toggleAutoDownload.checked) {
      data.items.forEach(item => {
        if (item.status === 'done' && item.chapter && !downloadedItems.has(item.id)) {
          downloadedItems.add(item.id);
          const a = document.createElement('a');
          a.href = item.chapter.audio_url;
          a.download = item.chapter.title.replace(/[^a-z0-9 ]/gi, '_') + '.mp3';
          document.body.appendChild(a);
          a.click();
          a.remove();
        }
      });
    }

    if (toggleAutoPlay.checked) {
      data.items.forEach(item => {
        if (item.status === 'done' && item.chapter && !playedItems.has(item.id)) {
          playedItems.add(item.id);
          _player.loadEpisode({
            episodeId: null,
            audioUrl: item.chapter.audio_url,
            startPos: 0,
            title: item.chapter.title,
            wordCount: 0,
            novelId: null,
            autoPlay: true,
          });
        }
      });
    }
  }

  function esc(s) {
    if (!s) return '';
    const d = document.createElement('div');
    d.textContent = s;
    return d.innerHTML;
  }

  window.toggleCollapse = function(batchId) {
    const card = document.getElementById(`batch-card-${batchId}`);
    if (!card) return;
    if (collapsedBatches.has(batchId)) {
      collapsedBatches.delete(batchId);
      card.classList.remove('collapsed');
    } else {
      collapsedBatches.add(batchId);
      card.classList.add('collapsed');
    }
    saveCollapsed();
  };

  window.cancelBatch = async function(batchId) {
    try {
      const resp = await fetch(`/api/batches/${batchId}/cancel`, { method: 'POST' });
      if (!resp.ok) {
        const data = await resp.json().catch(() => ({}));
        alert(data.detail || 'Failed to cancel batch.');
        return;
      }
      fetchBatchList();
    } catch (e) {
      alert('Network error: ' + e.message);
    }
  };

  window.deleteBatch = async function(batchId) {
    if (!confirm('Delete this batch and all its items?')) return;
    try {
      const resp = await fetch(`/api/batches/${batchId}`, { method: 'DELETE' });
      if (!resp.ok) {
        const msg = resp.status === 404 ? 'Batch not found.' : 'Server error deleting batch.';
        alert(msg);
        return;
      }
      fetchBatchList();
    } catch (e) {
      alert('Network error: ' + e.message);
    }
  };

  fetchBatchList();
}
