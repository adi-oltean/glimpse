/** Data adapter for the standalone demo. No HTTP, accounts or persistent feedback. */
const browserDemo = (() => {
  const profiles = new Map();
  const notes = new Map();
  let axes, crew, rows, nextNote = 1;

  async function init() {
    const source = document.getElementById('demo-data');
    const bytes = Uint8Array.from(atob(source.textContent), c => c.charCodeAt(0));
    source.remove();
    const stream = new Blob([bytes]).stream().pipeThrough(new DecompressionStream('gzip'));
    const data = await new Response(stream).json();
    axes = data.axes;
    crew = data.crew;
    // Keep the same relative ages even when this file is opened months later.
    const day = 86400000;
    const shift = Math.floor(Date.now() / day) * day - Date.parse(data.as_of);
    const move = iso => new Date(Date.parse(iso) + shift).toISOString();
    rows = data.records.map(record => {
      const { profile, fields, markdown, evaluations } = record;
      const app = profile.applications[0];
      for (const key of ['created_at', 'updated_at', 'rejected_at']) {
        if (app[key]) app[key] = move(app[key]);
      }
      profile.synced_at = move(profile.synced_at);
      const name = profile.first_name + ' ' + profile.last_name;
      const scores = {};
      for (const agent of evaluations) {
        agent.at = agent.evaluated_at = move(agent.at);
        for (const [dim, value] of Object.entries(agent.scores)) {
          scores[agent.agent_name + ':' + dim] = value;
        }
      }
      const row = { ...profile, ...fields, name, full_name: name, scores, status: 'active',
        applied_at: Date.parse(app.created_at) / 1000,
        rejected_at: app.rejected_at ? Date.parse(app.rejected_at) / 1000 : 0,
        application_statuses: [app.status], app_statuses: [app.status] };
      const text = [row.id, name, profile.email, profile.headline, markdown].join(' ').toLowerCase();
      profiles.set(String(row.id), { row, markdown, evaluations, text });
      return row;
    });
    const sidebar = document.querySelector('.sidebar');
    const toggle = document.createElement('button');
    toggle.className = 'scatter-btn toggle-filters';
    toggle.textContent = 'Show filters';
    toggle.setAttribute('aria-expanded', 'false');
    toggle.onclick = () => {
      const open = sidebar.classList.toggle('expanded');
      toggle.setAttribute('aria-expanded', String(open));
      toggle.textContent = open ? 'Hide filters' : 'Show filters';
    };
    sidebar.children[1].after(toggle);
  }

  function matches(query) {
    query = query.trim().toLowerCase();
    if (!query || query === '*') return rows;
    const terms = query.startsWith('"') && query.endsWith('"')
      ? [query.slice(1, -1)] : query.split(/\s+/);
    return rows.filter(row => {
      const { text } = profiles.get(String(row.id));
      return terms.every(term => text.includes(term));
    });
  }

  function facets(values) {
    const counts = new Map();
    for (const row of values) {
      const job = row.job_categories[0];
      counts.set(job, (counts.get(job) || 0) + 1);
    }
    return [...counts].map(([value, count]) => ({value, count}));
  }

  function list() {
    const query = state.exactMatch && state.query ? '"' + state.query + '"' : state.query;
    let result = filterPlotRows(matches(query));
    if (state.scatterFilter?.size) {
      result = result.filter(row => state.scatterFilter.has(String(row.id)));
    }
    const [key, direction] = state.sortBy.split(':');
    const sign = direction === 'asc' ? 1 : -1;
    result = result.slice().sort((a, b) => {
      const difference = key === 'full_name' ? a.full_name.localeCompare(b.full_name)
        : key === 'eval_score' ? a.eval_score - b.eval_score : a.applied_at - b.applied_at;
      return sign * difference || a.id - b.id;
    });
    state.browserMatches = new Set(result.map(row => String(row.id)));
    state.total = result.length;
    state.page = Math.max(1, Math.min(state.page, Math.ceil(state.total / state.perPage)));
    const start = (state.page - 1) * state.perPage;
    state.candidates = result.slice(start, start + state.perPage);
  }

  function processing({row, evaluations}) {
    const stages = {};
    for (const key of ['txt', 'md', 'enrich']) stages[key] = {status: 'ok', at: row.synced_at};
    for (const [key, field] of [['pre-screen', 'prescreen'], ['screen', 'screen'], ['eval', 'eval']]) {
      const selected = evaluations.filter(ev => key === 'eval' || ev.agent_name === 'screener-fit');
      stages[key] = {
        status: 'ok', crew, at: row.synced_at, score: row[field + '_score'], tier: row[field + '_tier'],
        agents_done: selected.length, agents: Object.fromEntries(selected.map(ev => [ev.agent_name, ev])),
      };
    }
    return {crew, stages};
  }

  function feedback(id, resource, key, options) {
    if (!notes.has(id)) notes.set(id, {annotations: [], signals: [], feedbacks: Object.create(null)});
    const item = notes.get(id);
    const body = options.body && JSON.parse(options.body);
    const timestamp = new Date().toISOString();
    const deleting = options.method === 'DELETE';
    if (resource === 'annotations') {
      if (deleting) item.annotations = item.annotations.filter(a => a.id !== Number(key));
      if (body) item.annotations.push({...body, id: nextNote++, author: 'You', timestamp});
    } else if (resource === 'preference') {
      if (deleting) item.signals.splice(Number(key), 1);
      if (body) item.signals.push({...body, timestamp});
    } else if (resource === 'agent-feedback') {
      if (deleting) delete item.feedbacks[key];
      if (body) {
        const agent = item.feedbacks[body.agent_name] ??= {feedbacks: []};
        if (body.dimension) {
          agent.feedbacks = agent.feedbacks.filter(f => f.dimension !== body.dimension);
          agent.feedbacks.push(body);
        } else {
          agent.overall_user_score = body.user_score;
          agent.overall_comment = body.comment || '';
        }
      }
    }
    return {candidate_id: Number(id), ...item};
  }

  // Mirror only the interface used by the shared candidate view. Never fall back
  // to the network, including for unknown endpoints or Greenhouse actions.
  async function request(path, options = {}) {
    const url = new URL(path, 'https://demo.invalid/');
    const [, , route, id, resource, key] = url.pathname.split('/');
    const params = url.searchParams;
    const ok = value => ({ok: true, status: 200, json: async () => value});
    if (route === 'agent-crews') return ok({sets: []});
    if (route === 'reputation') return ok({});
    if (route === 'scatter') return ok({axes, candidates: rows, total: rows.length});
    if (route === 'facets') return ok({facets: {job_categories: facets(rows)}});
    if (route === 'search') {
      const found = matches(params.get('q') || '');
      return ok({candidates: found.slice(0, Number(params.get('per_page'))),
        facets: [{field_name: 'job_categories', counts: facets(found)}]});
    }
    const record = profiles.get(id);
    if (route !== 'candidates' || !record) throw new Error('Unknown demo candidate');
    switch (resource) {
      case undefined: return ok(record.row);
      case 'evaluations': return ok({evaluations: record.evaluations});
      case 'pipeline-state': return ok(processing(record));
      case 'resume': return ok({markdown: record.markdown});
      case 'agent-feedback': case 'annotations': case 'preferences': case 'preference':
        return ok(feedback(id, resource, key, options));
      default: return {ok: false, status: 403, json: async () => ({detail: 'Demo only'})};
    }
  }

  return {init, request, list, has: id => profiles.has(String(id))};
})();
