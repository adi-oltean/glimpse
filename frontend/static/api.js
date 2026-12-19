/** API fetch functions. All read/write global `state`. */

// --- API calls ---

async function fetchCandidates() {
  if (demo) {
    demo.list();
    if (!_skipRenderOnFetch) render();
    return;
  }
  const params = new URLSearchParams({
    page: state.page,
    per_page: state.perPage,
  });

  // If scatter selection is active, fetch by IDs directly
  if (state.scatterFilter && state.scatterFilter.size > 0) {
    const allIds = Array.from(state.scatterFilter);
    const fetchIds = allIds.slice(0, 100); // Cap to avoid URL length limit
    const filterBy = `id:[${fetchIds.join(',')}]`;
    const scatterParams = new URLSearchParams({
      q: '*',
      filter_by: filterBy,
      per_page: fetchIds.length,
      page: 1,
    });
    const resp = await apiFetch(`${API}/search?${scatterParams}`);
    const sdata = await resp.json();
    state.candidates = sdata.candidates || [];
    state.total = sdata.total || state.candidates.length;
    render();
    return;
  }

  let url, data;
  if (state.query) {
    const q = state.exactMatch ? `"${state.query}"` : state.query;
    params.set('q', q);
    params.set('vector_weight', state.exactMatch ? 0 : state.vectorWeight);
    const filterParts = buildFilterString();
    if (filterParts) params.set('filter_by', filterParts);
    const facetFields = 'job_categories,status,companies,schools';
    params.set('facet_by', facetFields);
    params.set('crew', state.crew);
    url = `${API}/search?${params}`;
  } else {
    if (state.filters.status) params.set('status', state.filters.status.join(','));
    if (state.filters.job_category) params.set('job_category', state.filters.job_category.join(','));
    // Color filter is client-side only (computed from pre-screen + screen tiers)
    const extraFilters = buildFilterString();
    if (extraFilters) params.set('filter_by', extraFilters);
    params.set('sort_by', state.sortBy);
    params.set('crew', state.crew);
    url = `${API}/candidates?${params}`;
  }

  const resp = await apiFetch(url);
  if (resp.status === 503) {
    const err = await resp.json();
    document.getElementById('main').innerHTML = `
      <div class="loading" style="text-align:center;padding:60px 20px">
        <div style="font-size:18px;margin-bottom:12px">Indexing in progress...</div>
        <div style="color:var(--text2)">${escHtml(err.detail || 'Search engine is building the index. Please refresh shortly.')}</div>
        <div id="status-info" style="margin-top:16px;color:var(--text2)"></div>
      </div>`;
    pollStatus();
    return;
  }
  data = await resp.json();
  state.candidates = data.candidates || [];
  state.total = data.total || 0;
  // Facets are fetched independently by fetchFacets() — not from search results
  if (!_skipRenderOnFetch) render();
}

async function fetchFacets() {
  // Fetch facets reflecting current search query but NOT category/tier filters.
  // Always returns all master categories — updates counts only.
  try {
    let facets;
    if (state.query) {
      // Search-filtered facets
      const params = new URLSearchParams({
        q: state.exactMatch ? `"${state.query}"` : state.query,
        facet_by: 'job_categories,status,companies,schools',
        per_page: 1,
        crew: state.crew,
      });
      const resp = await apiFetch(`${API}/search?${params}`);
      const data = await resp.json();
      // Convert search format [{field_name, counts}] to dict {field: [{value,count}]}
      facets = {};
      for (const f of (data.facets || [])) {
        facets[f.field_name] = f.counts || [];
      }
    } else {
      // Full unfiltered facets
      const resp = await apiFetch(`${API}/facets?crew=${state.crew}`);
      const data = await resp.json();
      facets = data.facets || {};
    }

    // Save master facets on first load (all categories, never shrink)
    if (!state._masterFacets) {
      state._masterFacets = JSON.parse(JSON.stringify(facets));
    }

    // Merge: keep all master categories, update counts from filtered facets
    if (state.query && state._masterFacets) {
      state.facets = {};
      for (const [field, masterCounts] of Object.entries(state._masterFacets)) {
        const filteredMap = {};
        for (const c of (facets[field] || [])) {
          filteredMap[c.value] = c.count;
        }
        state.facets[field] = masterCounts.map(c => ({
          value: c.value,
          count: filteredMap[c.value] !== undefined ? filteredMap[c.value] : 0,
        }));
      }
    } else {
      state.facets = facets;
    }
  } catch (e) {}
  renderSidebar();
}
let _skipRenderOnFetch = false;

async function fetchCandidate(id) {
  const resp = await apiFetch(`${API}/candidates/${id}`);
  state.detail = await resp.json();
  // Fetch evaluations, feedback, and pipeline state in parallel
  try {
    const [evalResp, fbResp, psResp] = await Promise.all([
      apiFetch(`${API}/candidates/${id}/evaluations?crew=${state.crew}`),
      apiFetch(`${API}/candidates/${id}/agent-feedback`),
      apiFetch(`${API}/candidates/${id}/pipeline-state?crew=${state.crew}`),
    ]);
    if (evalResp.ok) state.evaluations = await evalResp.json();
    if (fbResp.ok) {
      const fbData = await fbResp.json();
      state.agentFeedback = fbData.feedbacks || {};
    }
    if (psResp.ok) state.pipelineState = await psResp.json();
  } catch (e) {}
  // Inject per-crew scores from pipeline state into detail object (for _crewScore/_crewTier)
  if (state.detail && state.pipelineState && state.pipelineState.stages) {
    const cs = state.crew.replace(/-/g, '_');
    const ps = state.pipelineState.stages;
    for (const [stage, stageKey] of [['pre-screen','pre_screen'],['screen','screen'],['eval','eval']]) {
      const s = ps[stage];
      if (s && s.score != null) state.detail[`score_${cs}_${stageKey}`] = s.score;
      if (s && s.tier) state.detail[`tier_${cs}_${stageKey}`] = s.tier;
    }
  }
  if (!_skipRenderOnFetch) render();
}

async function fetchAutocomplete(q) {
  const ac = document.getElementById('search-autocomplete');
  if (!ac) return;
  try {
    const resp = await apiFetch(`${API}/search?q=${encodeURIComponent(q)}&per_page=10&crew=${state.crew}`);
    const data = await resp.json();
    const hits = data.candidates || data.hits || [];
    if (!hits.length) { ac.style.display = 'none'; return; }

    // Extract unique companies, schools matching query
    const ql = q.toLowerCase();
    const companies = new Map();
    const schools = new Map();
    const seenIds = new Set();
    const uniqueHits = [];

    for (const c of hits) {
      // Deduplicate by candidate ID
      if (seenIds.has(c.id)) continue;
      seenIds.add(c.id);
      uniqueHits.push(c);
      // Collect matching companies
      if (c.company && c.company.toLowerCase().includes(ql)) {
        const key = c.company.toLowerCase();
        if (!companies.has(key)) companies.set(key, c.company);
      }
      for (const comp of (c.companies || [])) {
        if (comp.toLowerCase().includes(ql)) {
          const key = comp.toLowerCase();
          if (!companies.has(key)) companies.set(key, comp);
        }
      }
      // Collect matching schools
      for (const s of (c.schools || [])) {
        if (s.toLowerCase().includes(ql)) {
          const key = s.toLowerCase();
          if (!schools.has(key)) schools.set(key, s);
        }
      }
    }

    let html = '';

    // Company matches
    if (companies.size > 0) {
      html += `<div style="padding:2px 10px;font-size:9px;color:var(--text2);text-transform:uppercase;background:var(--bg)">Companies</div>`;
      for (const [, name] of [...companies.entries()].slice(0, 3)) {
        html += `<div class="ac-item" onmousedown="applySearchFilter('${escHtml(name)}')" style="padding:2px 10px;cursor:pointer;border-bottom:1px solid rgba(255,255,255,0.03)">
          <span style="font-size:11px;color:var(--green)">${escHtml(name)}</span>
        </div>`;
      }
    }

    // School matches
    if (schools.size > 0) {
      html += `<div style="padding:2px 10px;font-size:9px;color:var(--text2);text-transform:uppercase;background:var(--bg)">Schools</div>`;
      for (const [, name] of [...schools.entries()].slice(0, 3)) {
        html += `<div class="ac-item" onmousedown="applySearchFilter('${escHtml(name)}')" style="padding:2px 10px;cursor:pointer;border-bottom:1px solid rgba(255,255,255,0.03)">
          <span style="font-size:11px;color:var(--green)">${escHtml(name)}</span>
        </div>`;
      }
    }

    // Candidate matches
    const candidateSlice = uniqueHits.slice(0, 5);
    if (candidateSlice.length > 0) {
      html += `<div style="padding:2px 10px;font-size:9px;color:var(--text2);text-transform:uppercase;background:var(--bg)">Candidates</div>`;
      for (const c of candidateSlice) {
        const name = state.anonymize ? (c.full_name || '').split(/\s+/).map(w => w[0] + '***').join(' ') : escHtml(c.full_name || '');
        const company = c.company ? `<span style="color:var(--text2);margin-left:6px;font-size:10px">${escHtml(c.company)}</span>` : '';
        const dotColor = _tierColor(_crewTier(c));
        html += `<div class="ac-item" onmousedown="selectAutocomplete(${c.id})" style="padding:2px 10px;cursor:pointer;border-bottom:1px solid rgba(255,255,255,0.03)">
          <span style="font-size:11px"><span style="display:inline-block;width:6px;height:6px;border-radius:50%;background:${dotColor};margin-right:5px;vertical-align:middle"></span>${name}${company}</span>
        </div>`;
      }
    }

    if (!html) { ac.style.display = 'none'; return; }
    ac.style.display = 'block';
    ac.innerHTML = html;
  } catch (e) {
    ac.style.display = 'none';
  }
}

async function loadResume(candidateId) {
  // Retry briefly if container not in DOM yet (render may be async)
  let el = document.getElementById('resume-container');
  if (!el) {
    await new Promise(r => requestAnimationFrame(r));
    el = document.getElementById('resume-container');
  }
  if (!el) return;

  // Try MD version first
  try {
    const resp = await apiFetch(`${API}/candidates/${candidateId}/resume/md`);
    if (resp.ok) {
      const data = await resp.json();
      if (data.markdown) {
        let md = data.markdown;
        // Fix unicode bullets → markdown list items
        md = md.replace(/^[•◆◇▪▸►‣⦿]\s*/gm, '- ');
        md = md.replace(/^\s+[•◆◇▪▸►‣⦿]\s*/gm, '  - ');
        if (state.anonymize) {
          // Replace first heading (candidate name) regardless of spelling/case
          md = md.replace(/^(#{1,3}\s+).+$/m, '$1[Redacted]');
          // Redact contact info
          md = md.replace(/[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}/g, '***@***');
          md = md.replace(/(\+\d{1,3}[-.\s]?\(?\d{1,4}\)?[-.\s]?\d{2,4}[-.\s]?\d{2,4}(\s?x\d+)?)/g, '***');
          md = md.replace(/https?:\/\/(www\.)?(linkedin\.com|github\.com|gitlab\.com|twitter\.com|x\.com|facebook\.com|instagram\.com|medium\.com)[^\s)>\]"]*/gi, '***');
        }
        el.className = 'resume-md';
        if (typeof marked !== 'undefined' && marked.parse) {
          el.innerHTML = marked.parse(md);
        } else {
          el.className = 'resume-text';
          el.textContent = md;
        }
        return;
      }
    }
  } catch (e) {
    console.error('Failed to load MD resume:', e);
  }

  // Fallback to raw text
  try {
    const resp = await apiFetch(`${API}/candidates/${candidateId}/resume`);
    if (resp.ok) {
      const data = await resp.json();
      let txt = data.text || 'No resume text available';
      if (state.anonymize) {
        // Replace first line (candidate name)
        txt = txt.replace(/^.+$/m, '[Redacted]');
        txt = txt.replace(/[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}/g, '***@***');
        txt = txt.replace(/(\+\d{1,3}[-.\s]?\(?\d{1,4}\)?[-.\s]?\d{2,4}[-.\s]?\d{2,4}(\s?x\d+)?)/g, '***');
        txt = txt.replace(/https?:\/\/(www\.)?(linkedin\.com|github\.com|gitlab\.com|twitter\.com|x\.com|facebook\.com|instagram\.com|medium\.com)[^\s)>\]"]*/gi, '***');
      }
      el.className = 'resume-text';
      el.textContent = txt;
    } else {
      el.className = 'resume-text';
      el.textContent = 'Resume not available';
    }
  } catch (e) {
    console.error('Failed to load resume:', e);
    el.className = 'resume-text';
    el.textContent = 'Failed to load resume';
  }
}
let statusPollTimer;
function pollStatus() {
  clearInterval(statusPollTimer);
  statusPollTimer = setInterval(async () => {
    try {
      const resp = await apiFetch('/api/status');
      const data = await resp.json();
      const el = document.getElementById('status-info');
      if (el) {
        el.textContent = data.typesense_ready ? 'Ready! Reloading...' : 'Still indexing...';
      }
      if (data.typesense_ready) {
        clearInterval(statusPollTimer);
        fetchCandidates();
      }
    } catch (e) {}
  }, 5000);
}

// --- Annotations (right margin) ---

async function loadAnnotations(candidateId) {
  try {
    const resp = await apiFetch(`${API}/candidates/${candidateId}/annotations`);
    const data = await resp.json();
    state.annotations = data.annotations || [];
  } catch (e) {
    state.annotations = [];
  }
  renderAnnotations();
}

async function loadAgentFeedback(candidateId) {
  try {
    const resp = await apiFetch(`${API}/candidates/${candidateId}/agent-feedback`);
    const data = await resp.json();
    state.agentFeedback = data.feedbacks || {};
  } catch (e) {
    state.agentFeedback = {};
  }
}

async function loadPreferences(candidateId) {
  try {
    const resp = await apiFetch(`${API}/candidates/${candidateId}/preferences`);
    const data = await resp.json();
    const container = document.getElementById('pref-list');
    if (!container) return;

    const signals = data.signals || [];
    if (!signals.length) {
      container.innerHTML = '';
      return;
    }
    const cid = data.candidate_id;
    container.innerHTML = signals.map((s, idx) => {
      const sel = s.selection ? `"${escHtml(s.selection.substring(0, 100))}${s.selection.length > 100 ? '...' : ''}"` : '';
      const note = s.note ? `<div style="margin-top:3px;color:var(--text)">${escHtml(s.note)}</div>` : '';
      return `<div class="pref-item pref-item-${s.signal}">
        <div style="display:flex;justify-content:space-between;align-items:flex-start">
          <div><strong>${s.signal}</strong>: ${sel}</div>
          <button onclick="deletePreference(${cid},${idx})" style="background:none;border:none;color:var(--text2);cursor:pointer;font-size:14px;padding:0 4px" title="Delete">&times;</button>
        </div>
        <span style="color:var(--text2);font-size:11px">${s.timestamp ? new Date(s.timestamp).toLocaleString() : ''}</span>
        ${note}
      </div>`;
    }).join('');
  } catch (e) {}
}

// --- Scatter plot ---

async function fetchScatterData() {
  try {
    // Fast load: dots without scores (~500KB, instant render)
    const resp = await apiFetch(`${API}/scatter?mode=fast&crew=${state.crew}`);
    state.scatter = await resp.json();
    // Initialize empty scores for each candidate
    for (const c of (state.scatter.candidates || [])) {
      if (!c.scores) c.scores = {};
    }
    _precomputeDensity();
    state.scatter._byId = {};
    for (const c of (state.scatter.candidates || [])) {
      state.scatter._byId['' + c.id] = c;
    }
    // Always seed sensible defaults; applyPendingAxes overrides only when
    // URL params resolve to a known axis. Otherwise the user keeps the
    // default (not whatever scatterXIdx/Y were initially, which is 0/0).
    {
      const axes = state.scatter.axes || [];
      const xDefault = axes.findIndex(a => a.key === 'application_age');
      const yDefault = axes.findIndex(a => a.key === 'prescreen_score');
      if (xDefault >= 0) state.scatterXIdx = xDefault;
      if (yDefault >= 0) state.scatterYIdx = yDefault;
    }
    applyPendingAxes();
    if (state.view === 'list') render();

    if (demo) return; // The standalone file already includes all scores.
    // Background: load scores for dimension axes
    apiFetch(`${API}/scatter?mode=scores&crew=${state.crew}`).then(r => r.json()).then(scoresMap => {
      for (const c of (state.scatter.candidates || [])) {
        const s = scoresMap['' + c.id];
        if (s) c.scores = s;
      }
      _precomputeDensity();
    }).catch(() => {});
  } catch (e) {
    console.error('Failed to fetch scatter data:', e);
  }
}
