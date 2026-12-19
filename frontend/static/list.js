/** Candidate list rendering, sidebar, filtering, search. */

function buildFilterString() {
  const parts = [];
  if (state.filters.status) parts.push(`status:[${state.filters.status.join(',')}]`);
  if (state.filters.job_category) parts.push(`job_categories:[${state.filters.job_category.join(',')}]`);
  // Color filter → plain tier field names (per-crew collection handles crew context)
  if (state.filters.color && state.filters.color.length) {
    const tierParts = [];
    const eval_tiers = [];
    for (const c of state.filters.color) {
      if (c === 'prescreened_out') tierParts.push(`prescreen_tier:[below_average,flagged]`);
      else if (c === 'screened_out') tierParts.push(`screen_tier:[below_average,flagged]`);
      else if (c === 'below_average') eval_tiers.push('below_average', 'flagged');
      else if (c === 'average') eval_tiers.push('average');
      else if (c === 'above_average') eval_tiers.push('above_average');
      else if (c === 'top') eval_tiers.push('top');
    }
    if (eval_tiers.length) tierParts.push(`eval_tier:[${eval_tiers.join(',')}]`);
    if (tierParts.length) parts.push(tierParts.join(' || '));
  }
  if (!state.includeInterns) parts.push(`tags:!=intern`);
  if (state.skipRejected) parts.push(`application_statuses:!=rejected`);
  if (state.recentOnly) {
    const cutoff = Math.floor(Date.now() / 1000) - 90 * 86400;
    parts.push(`applied_at:>${cutoff}`);
  }
  return parts.join(' && ');
}

// --- Rendering ---

function render() {
  const main = document.getElementById('main');
  if (state.view === 'detail' && state.detail) {
    if (state.scatterPinned && state.showScatter && state.scatter) {
      main.innerHTML = renderScatterHtml() + renderDetail(state.detail);
      requestAnimationFrame(() => {
        // A scheduled render can run after Back. Painting must never push history.
        if (state.view !== 'detail') return;
        drawScatter();
        if (state.scatterSelectedId) drawSelection();
        drawRadarChart(state.selectedId);
      });
    } else {
      main.innerHTML = renderDetail(state.detail);
      requestAnimationFrame(() => drawRadarChart(state.selectedId));
    }
    renderAnnotations();
    // Re-load resume after render (render rebuilds DOM, destroying loaded content)
    if (state.selectedId) loadResume(state.selectedId);
  } else {
    main.innerHTML = renderList();
    if (state.showScatter && state.scatter) {
      requestAnimationFrame(() => {
        drawScatter();
        if (state.scatterSelectedId) drawSelection();
      });
    }
    const margin = document.getElementById('annotation-margin');
    if (margin) margin.innerHTML = '';
  }
}

function renderScatterHtml() {
  const pinIcon = state.scatterPinned ? '&#10003;' : '+';
  const pinLabel = state.scatterPinned ? 'pinned' : 'pin';
  return `
    <div class="scatter-container" id="scatter-container">
      <div class="scatter-controls">
        <span style="font-size:11px;color:var(--text2)">X:</span>
        <button class="scatter-btn" onclick="cycleAxis('x',-1)">&larr;</button>
        <span class="scatter-label scatter-label-click" id="scatter-x-label" onclick="showAxisPicker('x')" style="display:inline-block;width:180px;text-align:center;overflow:hidden;text-overflow:ellipsis">X</span>
        <button class="scatter-btn" onclick="cycleAxis('x',1)">&rarr;</button>
        <span style="margin:0 8px;color:var(--border)">|</span>
        <span style="font-size:11px;color:var(--text2)">Y:</span>
        <button class="scatter-btn" onclick="cycleAxis('y',-1)">&larr;</button>
        <span class="scatter-label scatter-label-click" id="scatter-y-label" onclick="showAxisPicker('y')" style="display:inline-block;width:180px;text-align:center;overflow:hidden;text-overflow:ellipsis">Y</span>
        <button class="scatter-btn" onclick="cycleAxis('y',1)">&rarr;</button>
        <span style="margin:0 6px;color:var(--border)">|</span>
        <span style="font-size:11px;color:var(--text2)">Color:</span>
        <span class="scatter-label scatter-label-click" id="scatter-color-label" onclick="showAxisPicker('color')" style="display:inline-block;width:120px;text-align:center;overflow:hidden;text-overflow:ellipsis;font-size:11px">${state.scatterColorKey === 'tier' ? 'Screening Tier' : state.scatterColorKey.replace('scores.','')}</span>${state.scatterColorKey !== 'tier' ? `<button class="scatter-btn" onclick="state.scatterColorKey='tier';render();drawScatter()" title="Reset to tier" style="font-size:9px;padding:0 4px">✕</button>` : ''}
        <span style="margin:0 6px;color:var(--border)">|</span>
        <span style="font-size:11px;color:var(--text2)">Size:</span>
        <span class="scatter-label scatter-label-click" id="scatter-size-label" onclick="showAxisPicker('size')" style="display:inline-block;width:80px;text-align:center;overflow:hidden;text-overflow:ellipsis;font-size:11px">${state.scatterSizeKey ? state.scatterSizeKey.replace('judge_','') : 'default'}</span>${state.scatterSizeKey ? `<button class="scatter-btn" onclick="state.scatterSizeKey='';render();drawScatter()" title="Reset to default" style="font-size:9px;padding:0 4px">✕</button>` : ''}
        <span style="margin:0 6px;color:var(--border)">|</span>
        <button class="scatter-btn" onclick="resetScatter()" title="Zoom to fit (keeps current dimensions)">Reset zoom</button>
        <button class="scatter-btn" onclick="shareScatterURL()" title="Copy shareable URL with current view">Share</button>
        <div id="scatter-share-toast" style="display:none;position:absolute;right:12px;top:40px;background:var(--bg2);border:1px solid var(--accent);border-radius:6px;padding:10px 14px;z-index:100;font-size:12px;box-shadow:0 4px 12px rgba(0,0,0,0.3);max-width:400px">
          <div style="color:var(--green);margin-bottom:6px">URL copied to clipboard</div>
          <input id="scatter-share-url" type="text" readonly style="width:100%;background:var(--bg);border:1px solid var(--border);border-radius:4px;padding:4px 8px;color:var(--text);font-size:11px;font-family:monospace" onclick="this.select()">
        </div>
        <button class="scatter-btn${state.scatterPinned ? ' scatter-pin-active' : ''}" onclick="togglePin()" style="margin-left:8px" title="Keep graph visible on candidate detail">${pinIcon} ${pinLabel}</button>
        <span id="scatter-count" style="margin-left:auto;font-size:12px;color:var(--text2)"></span>
      </div>
      <div id="axis-picker" class="axis-picker" style="display:none"></div>
      <canvas id="scatter-canvas" width="800" height="500"></canvas>
      <div id="scatter-tooltip" class="scatter-tooltip"></div>
    </div>
  `;
}

function togglePin() {
  state.scatterPinned = !state.scatterPinned;
  render();
}

function renderList() {
  let displayCandidates = state.candidates;
  let filterInfo = '';
  if (state.scatterFilter && state.scatterFilter.size > 0) {
    displayCandidates = state.candidates.filter(c => state.scatterFilter.has('' + c.id));
    const showing = Math.min(state.scatterFilter.size, 100);
    const capNote = !demo && state.scatterFilter.size > 100 ? ` (showing ${showing})` : '';
    filterInfo = `<div class="stat"><span class="stat-value">${state.scatterFilter.size}</span> selected in graph${capNote} <button onclick="state.scatterFilter=null;fetchCandidates().then(()=>{render();drawScatter()})" style="background:none;border:1px solid var(--border);color:var(--text2);font-size:10px;padding:1px 6px;border-radius:3px;cursor:pointer;margin-left:4px">clear</button></div>`;
  }
  const cards = displayCandidates.map(c => renderCard(c)).join('');
  const totalPages = Math.ceil(state.total / state.perPage);

  const scatterHtml = state.showScatter ? renderScatterHtml() : '';

  return `
    ${scatterHtml}
    <div class="stats-bar">
      <div class="stat"><span class="stat-value">${state.total}</span> candidates</div>
      <div class="stat">Page <span class="stat-value">${state.page}</span> of <span class="stat-value">${totalPages || 1}</span></div>
      ${state.query ? `<div class="stat">Search: <span class="stat-value">"${escHtml(state.query)}"</span></div>` : ''}
      ${filterInfo}
    </div>
    <ul class="candidate-list">${cards}</ul>
    ${cards ? renderPagination(totalPages) : '<div class="loading">No candidates found</div>'}
  `;
}

function renderCard(c) {
  const tierVal = _crewTier(c);
  const tier = tierVal ? `<span class="tier tier-${tierVal}">${tierVal.replace('_', ' ')}</span>` : '';
  const scoreVal = _crewScore(c);
  const score = scoreVal > 0 ? `<span class="score-value">${scoreVal.toFixed(1)}</span>` : '';

  // Show scatter X/Y values if scatter data is loaded
  let scatterInfo = '';
  if (state.scatter && state.scatter._byId) {
    const sc = state.scatter._byId['' + c.id];
    if (sc) {
      const axes = state.scatter.axes || [];
      const xAxis = axes[state.scatterXIdx] || {};
      const yAxis = axes[state.scatterYIdx] || {};
      const xKey = xAxis.key || '';
      const yKey = yAxis.key || '';
      const getVal = (obj, key) => key.startsWith('scores.') ? (obj.scores || {})[key.replace('scores.','')] : obj[key];
      const xVal = getVal(sc, xKey);
      const yVal = getVal(sc, yKey);
      const xStr = xVal != null && xVal !== 0 ? Number(xVal).toFixed(2) : null;
      const yStr = yVal != null && yVal !== 0 ? Number(yVal).toFixed(2) : null;
      const parts = [];
      if (xStr) parts.push(`${xAxis.label||'X'}: ${xStr}`);
      if (yStr) parts.push(`${yAxis.label||'Y'}: ${yStr}`);
      if (parts.length) scatterInfo = `<div style="font-size:10px;color:var(--text2);margin-top:2px">${parts.join(' · ')}</div>`;
    }
  }
  const skills = (c.skills || []).slice(0, 5).map(s => `<span class="tag tag-skill">${escHtml(s)}</span>`).join('');
  const schools = (c.schools || []).slice(0, 2).map(s => `<span class="tag tag-school" style="${_repStyle(s,'school')}">${escHtml(s)}</span>`).join('');
  const companies = (c.companies || []).slice(0, 2).map(s => `<span class="tag tag-company" style="${_repStyle(s,'company')}">${escHtml(s)}</span>`).join('');
  const categories = (c.job_categories || []).map(s => `<span class="tag tag-status">${escHtml(s)}</span>`).join('');
  const statuses = (c.application_statuses || []).map(s => `<span class="status-badge status-${s}">${s}</span>`).join(' ');

  // Date info — compute days_in_queue client-side from applied_at
  const appliedDate = c.applied_at ? new Date(c.applied_at * 1000).toLocaleDateString() : '';
  const rejectedDate = c.rejected_at ? new Date(c.rejected_at * 1000).toLocaleDateString() : '';
  const daysQ = c.applied_at ? Math.floor((Date.now() / 1000 - c.applied_at) / 86400) : 0;
  const dateInfo = [
    appliedDate ? `applied ${appliedDate}` : '',
    daysQ > 0 ? `${daysQ}d ago` : '',
    rejectedDate ? `rej ${rejectedDate}` : '',
  ].filter(Boolean).join(' · ');

  const _cs = _crewScore(c);
  const scorePct = Math.min(_cs * 10, 100);
  const scoreBar = _cs > 0 ? `
    <div class="score-bar">
      <div class="score-bar-track"><div class="score-bar-fill" style="width:${scorePct}%"></div></div>
      ${score}
    </div>
  ` : '';

  return `
    <li class="candidate-card" onclick="showDetail('${c.id}')">
      <div style="display:flex;justify-content:space-between;align-items:flex-start">
        <div>
          <div class="name">${anonName(c.full_name || c.first_name + ' ' + c.last_name)} <span style="font-size:11px;color:var(--text2);font-weight:normal">#${c.id}</span></div>
          <div class="meta">
            ${c.title ? escHtml(c.title) + ' · ' : ''}${c.company ? escHtml(c.company) + ' · ' : ''}${categories} ${statuses}
          </div>
          ${dateInfo ? `<div class="meta" style="font-size:11px;margin-top:2px">${dateInfo}</div>` : ''}
          ${scatterInfo}
        </div>
        <div style="text-align:right;display:flex;flex-direction:column;align-items:flex-end;gap:4px">
          ${tier}
          <button class="find-in-graph-btn" onclick="event.stopPropagation();findInGraph('${c.id}')">&#9678; find in graph</button>
        </div>
      </div>
      ${scoreBar}
      <div class="tags">${skills}${schools}${companies}</div>
    </li>
  `;
}

function renderPagination(totalPages) {
  if (totalPages <= 1) return '';
  let btns = '';
  btns += `<button class="page-btn" onclick="goPage(${state.page - 1})" ${state.page <= 1 ? 'disabled' : ''}>← Prev</button>`;
  const start = Math.max(1, state.page - 3);
  const end = Math.min(totalPages, state.page + 3);
  for (let i = start; i <= end; i++) {
    btns += `<button class="page-btn ${i === state.page ? 'active' : ''}" onclick="goPage(${i})">${i}</button>`;
  }
  btns += `<button class="page-btn" onclick="goPage(${state.page + 1})" ${state.page >= totalPages ? 'disabled' : ''}>Next →</button>`;
  return `<div class="pagination">${btns}</div>`;
}

function renderSidebar() {
  const sb = document.getElementById('sidebar-filters');
  if (!sb) return;

  let html = '';

  // Crew selector
  if (state.crews.length > 0) {
    html += '<div class="filter-section"><h3>Agent Crew</h3>';
    html += `<select style="width:100%;padding:4px 6px;background:var(--bg);color:var(--text);border:1px solid var(--border);border-radius:4px;font-size:12px" onchange="switchCrew(this.value)">`;
    html += state.crews.map(c =>
      `<option value="${c.name}" ${c.name === state.crew ? 'selected' : ''}>${c.name}${c.model ? ' (' + c.model.replace('claude-','').replace('-20250514','') + ')' : ''}</option>`
    ).join('');
    html += '</select></div>';
  }

  // Job categories
  const cats = state.facets.job_categories || [];
  if (cats.length) {
    html += '<div class="filter-section"><h3>Job Category</h3>';
    html += cats.map(f => {
      const active = (state.filters.job_category || []).includes(f.value) ? 'active' : '';
      return `<button class="filter-btn ${active}" onclick="toggleFilter('job_category','${f.value}')">${f.value}<span class="count">${f.count}</span></button>`;
    }).join('');
    html += '</div>';
  }

  // Color category filter (matches scatter legend)
  const colorCats = [
    {key: 'top', label: 'Exceptional', color: 'rgb(180,130,255)'},
    {key: 'above_average', label: 'Above avg', color: 'rgb(88,166,255)'},
    {key: 'average', label: 'Average', color: 'rgb(63,200,80)'},
    {key: 'below_average', label: 'Below avg', color: 'rgb(230,200,50)'},
    {key: 'screened_out', label: 'Screened out', color: 'rgb(230,140,40)'},
    {key: 'prescreened_out', label: 'Pre-screened', color: 'rgb(220,60,50)'},
    {key: 'unscored', label: 'Unscored', color: 'rgb(100,100,100)'},
  ];
  html += '<div class="filter-section"><h3>Color</h3>';
  html += colorCats.map(c => {
    const active = (state.filters.color || []).includes(c.key) ? 'active' : '';
    return `<button class="filter-btn ${active}" onclick="toggleFilter('color','${c.key}')" style="${active ? 'border-color:' + c.color : ''}"><span style="display:inline-block;width:8px;height:8px;border-radius:50%;background:${c.color};margin-right:4px;vertical-align:middle"></span>${c.label}</button>`;
  }).join('');
  html += '</div>';

  sb.innerHTML = html;
}

function showList() {
  state.view = 'list';
  state.detail = null;
  history.pushState(null, '', demo ? buildScatterURL(false) : '/');
  render();
}

function resetAll() {
  state.view = 'list';
  state.detail = null;
  state.query = '';
  state.exactMatch = false;
  state.includeInterns = false;
  state.skipRejected = true;
  state.sortBy = 'applied_at:desc';
  state.filters = {};
  state.page = 1;
  state.annotations = [];
  state.agentFeedback = {};
  // Reset UI controls
  const search = document.getElementById('search-input');
  if (search) search.value = '';
  const exact = document.getElementById('exact-search');
  if (exact) exact.checked = false;
  const interns = document.getElementById('include-interns');
  if (interns) interns.checked = false;
  const rejected = document.getElementById('skip-rejected');
  if (rejected) rejected.checked = true;
  const anon = document.getElementById('anonymize');
  if (anon) anon.checked = false;
  state.anonymize = false;
  document.querySelectorAll('[id^="sort-"]').forEach(b => b.classList.remove('active'));
  const scoreBtn = document.getElementById('sort-recent');
  if (scoreBtn) scoreBtn.classList.add('active');
  // Reset scatter state
  state.scatterZoom = null;
  state.scatterColorKey = 'tier';
  state.scatterFilter = null;
  state.scatterSelectedId = null;
  // Reset to default axes by key
  const _axes = state.scatter ? state.scatter.axes || [] : [];
  const _xd = _axes.findIndex(a => a.key === 'application_age');
  const _yd = _axes.findIndex(a => a.key === 'prescreen_score');
  state.scatterXIdx = _xd >= 0 ? _xd : 0;
  state.scatterYIdx = _yd >= 0 ? _yd : 1;
  state.recentOnly = !document.body.dataset.demo;
  const recent = document.getElementById('recent-only');
  if (recent) recent.checked = state.recentOnly;
  const overlay = document.getElementById('scatter-overlay');
  if (overlay) overlay.getContext('2d').clearRect(0, 0, overlay.width, overlay.height);
  const tooltip = document.getElementById('scatter-tooltip');
  if (tooltip) tooltip.style.display = 'none';
  history.pushState(null, '', viewURL('/'));
  fetchFacets();
  fetchCandidates().then(() => { render(); if (state.scatter) drawScatter(); });
}

function goPage(p) {
  if (p < 1) return;
  state.page = p;
  fetchCandidates();
}

function toggleFilter(key, value) {
  // Multi-select: state.filters[key] is an array
  if (!state.filters[key]) state.filters[key] = [];
  const idx = state.filters[key].indexOf(value);
  if (idx >= 0) {
    state.filters[key].splice(idx, 1);
    if (state.filters[key].length === 0) delete state.filters[key];
  } else {
    state.filters[key].push(value);
  }
  state.page = 1;
  renderSidebar();
  zoomToFit();
  fetchCandidates().then(() => { render(); if (state.scatter) drawScatter(); });
  pushScatterState();
}
const SEARCH_HISTORY_KEY = 'glimpse_search_history';
let demoHistory = [];

function putHistory(items) {
  if (demo) demoHistory = items;
  else localStorage.setItem(SEARCH_HISTORY_KEY, JSON.stringify(items));
}
const SEARCH_HISTORY_MAX = 15;

function getSearchHistory() {
  if (demo) return demoHistory;
  try {
    const raw = JSON.parse(localStorage.getItem(SEARCH_HISTORY_KEY) || '[]');
    // Dedup (case-insensitive, keep first occurrence)
    const seen = new Set();
    return raw.filter(h => {
      const key = h.toLowerCase();
      if (seen.has(key)) return false;
      seen.add(key);
      return true;
    });
  }
  catch { return []; }
}

function saveSearchTerm(q) {
  if (!q || q.length < 2) return;
  let history = getSearchHistory();
  history = history.filter(h => h.toLowerCase() !== q.toLowerCase());
  history.unshift(q);
  if (history.length > SEARCH_HISTORY_MAX) history = history.slice(0, SEARCH_HISTORY_MAX);
  putHistory(history);
}

function showSearchHistory() {
  const ac = document.getElementById('search-autocomplete');
  const input = document.getElementById('search-input');
  if (!ac || !input) return;
  if (input.value.length > 0) return; // don't show history if already typing

  const history = getSearchHistory();
  if (!history.length) { ac.style.display = 'none'; return; }

  let html = `<div style="padding:2px 10px;font-size:9px;color:var(--text2);text-transform:uppercase;background:var(--bg);display:flex;justify-content:space-between">
    <span>Recent</span>
    <span style="cursor:pointer" onclick="clearSearchHistory(event)">clear</span>
  </div>`;
  for (const term of history) {
    const safe = escHtml(JSON.stringify(term));
    html += `<div class="ac-item" style="padding:2px 10px;cursor:pointer;border-bottom:1px solid rgba(255,255,255,0.03);display:flex;justify-content:space-between;align-items:center">
      <span onmousedown="applySearchFilter(${safe})" style="font-size:12px;color:var(--text);flex:1">${escHtml(term)}</span>
      <span onmousedown="removeSearchHistoryItem(event,${safe})" style="font-size:10px;color:var(--text2);padding:2px 4px;cursor:pointer">&#x2715;</span>
    </div>`;
  }
  ac.style.display = 'block';
  ac.innerHTML = html;
}

function clearSearchHistory(e) {
  if (e) { e.stopPropagation(); e.preventDefault(); }
  putHistory([]);
  const ac = document.getElementById('search-autocomplete');
  if (ac) ac.style.display = 'none';
}

function removeSearchHistoryItem(e, term) {
  e.stopPropagation(); e.preventDefault();
  let history = getSearchHistory();
  history = history.filter(h => h !== term);
  putHistory(history);
  showSearchHistory(); // re-render
}
let searchTimeout;
let acTimeout;
function onSearch(q) {
  // Show/hide clear button
  const clearBtn = document.getElementById('search-clear');
  if (clearBtn) clearBtn.style.display = q ? 'block' : 'none';

  // Autocomplete
  clearTimeout(acTimeout);
  if (q.length >= 2) {
    acTimeout = setTimeout(() => fetchAutocomplete(q), 150);
  } else {
    const ac = document.getElementById('search-autocomplete');
    if (ac) ac.style.display = 'none';
  }

  // Debounced search (don't save to history — only save on explicit actions)
  clearTimeout(searchTimeout);
  searchTimeout = setTimeout(async () => {
    state.query = q;
    state.page = 1;
    await fetchFacets(); // update category counts BEFORE candidate list renders
    fetchCandidates();
  }, 300);
}

function clearSearch() {
  const input = document.getElementById('search-input');
  if (input) input.value = '';
  const clearBtn = document.getElementById('search-clear');
  if (clearBtn) clearBtn.style.display = 'none';
  const ac = document.getElementById('search-autocomplete');
  if (ac) ac.style.display = 'none';
  state.query = '';
  state.page = 1;
  // Restore full facet counts (no search query = master facets)
  if (state._masterFacets) {
    state.facets = JSON.parse(JSON.stringify(state._masterFacets));
    renderSidebar();
  }
  fetchCandidates();
}

function selectAutocomplete(id) {
  const ac = document.getElementById('search-autocomplete');
  if (ac) ac.style.display = 'none';
  showDetail(id);
}

async function applySearchFilter(text) {
  const input = document.getElementById('search-input');
  if (input) input.value = text;
  const ac = document.getElementById('search-autocomplete');
  if (ac) ac.style.display = 'none';
  const clearBtn = document.getElementById('search-clear');
  if (clearBtn) clearBtn.style.display = 'block';
  state.query = text;
  state.page = 1;
  await fetchFacets();
  fetchCandidates();
  saveSearchTerm(text);
}

function onExactToggle(checked) {
  state.exactMatch = checked;
  if (state.query) {
    state.page = 1;
    fetchCandidates();
  }
}

function onInternToggle(checked) {
  state.includeInterns = checked;
  state.page = 1;
  zoomToFit();
  fetchCandidates();
  pushScatterState();
}

function onSkipRejectedToggle(checked) {
  state.skipRejected = checked;
  state.page = 1;
  zoomToFit();
  fetchCandidates();
  pushScatterState();
}

function onRecentToggle(checked) {
  state.recentOnly = checked;
  state.page = 1;
  zoomToFit();
  fetchCandidates();
  pushScatterState();
}

function onAnonymizeToggle(checked) {
  state.anonymize = checked;
  render();
  pushScatterState();
}

function onScatterToggle(checked) {
  state.showScatter = checked;
  render();
  if (checked && !state.scatter) fetchScatterData();
  else if (checked && state.scatter) drawScatter();
}

function switchCrew(crewName) {
  state.crew = crewName;
  // Sort field uses plain name — crew context comes from collection
  if (state.sortBy.includes('score')) {
    state.sortBy = 'eval_score:desc';
  }
  state.page = 1;
  // Re-fetch everything (different crew = different Typesense collection)
  fetchCandidates();
  fetchScatterData();
  render();
  pushScatterState();
}

function sortByCrewScore(dir = 'desc') {
  setSort(`eval_score:${dir}`);
}

function setSort(sortBy) {
  state.sortBy = sortBy;
  state.page = 1;
  // Update button states
  document.querySelectorAll('[id^="sort-"]').forEach(btn => btn.classList.remove('active'));
  if (sortBy.includes('score:') && sortBy.includes(':desc')) document.getElementById('sort-score-desc')?.classList.add('active');
  else if (sortBy.includes('score:') && sortBy.includes(':asc')) document.getElementById('sort-score-asc')?.classList.add('active');
  else if (sortBy.includes('applied_at:desc')) document.getElementById('sort-recent')?.classList.add('active');
  else if (sortBy.includes('applied_at:asc')) document.getElementById('sort-oldest')?.classList.add('active');
  else if (sortBy.includes('full_name')) document.getElementById('sort-name')?.classList.add('active');
  fetchCandidates();
  pushScatterState();
}
