/** Candidate detail page: resume, evaluations, judge. */

function renderDetail(c) {
  const _t = _crewTier(c);
  const tier = _t ? `<span class="tier tier-${_t}">${_t.replace('_', ' ')}</span>` : '';
  const ghUrl = c.greenhouse_url || `https://app8.greenhouse.io/people/${c.id}`;

  // Applications
  const apps = (c.applications || []).map(a => `
    <div class="app-row">
      <div>Job ${a.job_id} · ${a.stage_name || 'N/A'}</div>
      <div>
        <span class="status-badge status-${a.status}">${a.status}</span>
        ${a.created_at ? '<span style="color:var(--text2);margin-left:8px;font-size:12px">' + new Date(a.created_at).toLocaleDateString() + '</span>' : ''}
      </div>
    </div>
  `).join('');

  // Skills, schools, companies
  const skills = (c.skills || []).map(s => `<span class="tag tag-skill">${escHtml(s)}</span>`).join(' ');
  const schools = (c.schools || []).map(s => `<span class="tag tag-school" style="${_repStyle(s,'school')}">${escHtml(s)}</span>`).join(' ');
  const companies = (c.companies || []).map(s => `<span class="tag tag-company" style="${_repStyle(s,'company')}">${escHtml(s)}</span>`).join(' ');

  // Score (per-crew)
  const _detailScore = _crewScore(c);
  const scorePct = Math.min(_detailScore * 10, 100);

  // Evaluations
  const evalSection = renderEvaluations(c.id);

  const isRejected = (c.applications || []).some(a => a.status === 'rejected');

  return `
    <div id="detail-nav" style="position:sticky;top:0;z-index:50;background:var(--bg);padding:8px 0 4px 0;border-bottom:1px solid var(--border);margin-bottom:8px">
      <div style="display:flex;justify-content:space-between;align-items:center">
        <a class="back-btn" href="#" onclick="showList();return false" style="margin:0">← Back</a>
        <div style="display:flex;gap:6px;align-items:center">
          <button class="scatter-btn" onclick="navigateCandidate(-1)" title="Previous (←)">←</button>
          <button class="scatter-btn" onclick="navigateCandidate(1)" title="Next (→)">→</button>
          ${document.body.dataset.demo ? '<span class="tag">Synthetic demo</span>' : `
          <span style="color:var(--border)">|</span>
          ${isRejected
            ? `<button class="scatter-btn" onclick="unrejectCandidate(${c.id})" title="Unreject (u)" style="color:var(--green)">Unreject</button>`
            : `<button class="scatter-btn" onclick="rejectCandidate(${c.id})" title="Reject (r)" style="color:var(--red)">Reject</button>`
          }
          <button class="scatter-btn" onclick="advanceCandidate(${c.id})" title="Advance (a)" style="color:var(--accent)">Advance</button>
          <span style="color:var(--border)">|</span>
          <a class="scatter-btn" href="${ghUrl}" target="_blank" style="text-decoration:none;font-size:11px">Greenhouse →</a>
          `}
        </div>
        <span style="font-size:9px;color:var(--text2)">← →${document.body.dataset.demo ? '' : ' r u a'}</span>
      </div>
    </div>
    <div id="detail-content">
    <div class="detail-with-annotations">
    <div class="detail-panel">
      <div style="display:flex;align-items:flex-start;gap:16px;margin-bottom:8px">
        <div style="flex:1">
          <div style="display:flex;align-items:baseline;gap:8px;flex-wrap:wrap">
            <span class="detail-name" style="margin:0">${anonName(c.first_name + ' ' + c.last_name)}</span>
            ${tier}
            ${_detailScore > 0 ? `<span style="font-size:20px;font-weight:700;margin-left:8px">${_detailScore.toFixed(1)}</span><span style="font-size:12px;color:var(--text2)"> / 10</span>` : ''}
            <span style="font-size:11px;color:var(--text2)">#${c.id}</span>
          </div>
          <div style="font-size:12px;color:var(--text2);margin-top:2px">
            ${c.title ? escHtml(c.title) : ''}${c.company ? ' at ' + escHtml(c.company) : ''}
            ${c.email ? ' · ✉ ' + anonEmail(c.email) : ''}
          </div>
          <div id="radar-legend" style="font-size:10px;margin-top:4px;display:flex;flex-wrap:wrap;gap:4px 12px"></div>
          ${skills ? '<div style="margin-top:4px"><strong style="font-size:11px;color:var(--text2)">Skills:</strong> ' + skills + '</div>' : ''}
          ${schools ? '<div style="margin-top:3px"><strong style="font-size:11px;color:var(--text2)">Education:</strong> ' + schools + '</div>' : ''}
          ${companies ? '<div style="margin-top:3px"><strong style="font-size:11px;color:var(--text2)">Companies:</strong> ' + companies + '</div>' : ''}
        </div>
        <canvas id="radar-chart" width="120" height="120" style="flex-shrink:0;margin-top:-10px"></canvas>
      </div>

      ${apps ? `
      <div class="section">
        <h2>Applications</h2>
        ${apps}
      </div>
      ` : ''}

      <div class="section">
        <h2>Resume <span style="font-size:11px;font-weight:normal;color:var(--text2)">(select text to like/dislike)</span></h2>
        <div id="resume-container" class="loading">Loading resume...</div>
        <div id="pref-list" class="pref-list" style="display:none"></div>
      </div>

      ${evalSection}

      ${renderPipelineState()}
    </div>
    <div id="annotation-margin" class="annotation-margin"></div>
    </div>
    </div>
  `;
}

function drawRadarChart(candidateId) {
  const canvas = document.getElementById('radar-chart');
  if (!canvas) return;
  // Get scores from current crew's pipeline state agents (not scatter/v1 scores)
  let scores = {};
  if (state.pipelineState && state.pipelineState.stages) {
    // Use current crew's agent scores only, in priority order
    for (const stage of ['eval', 'screen', 'pre-screen']) {
      const s = state.pipelineState.stages[stage];
      if (s && s.agents) {
        for (const [agentName, a] of Object.entries(s.agents)) {
          if (a.scores) {
            for (const [dim, val] of Object.entries(a.scores)) {
              scores[dim] = val;  // agent-level dims (no prefix needed)
            }
          }
        }
      }
    }
  }
  const dims = Object.entries(scores).filter(([_, v]) => v > 0);
  if (dims.length < 3) return;

  const ctx = canvas.getContext('2d');
  const dpr = window.devicePixelRatio || 1;
  const size = 120;
  canvas.width = size * dpr;
  canvas.height = size * dpr;
  canvas.style.width = size + 'px';
  canvas.style.height = size + 'px';
  ctx.scale(dpr, dpr);

  const cx = size/2, cy = size/2, maxR = size/2 - 15;
  const n = dims.length;
  const angleStep = (Math.PI * 2) / n;

  // Draw grid circles
  for (let r = 2; r <= 10; r += 2) {
    ctx.beginPath();
    const gr = (r / 10) * maxR;
    ctx.arc(cx, cy, gr, 0, Math.PI * 2);
    ctx.strokeStyle = 'rgba(48,54,61,0.5)';
    ctx.lineWidth = 0.5;
    ctx.stroke();
  }

  // Draw axes + labels
  const legend = document.getElementById('radar-legend');
  let legendHtml = '';
  for (let i = 0; i < n; i++) {
    const angle = -Math.PI / 2 + i * angleStep;
    const ax = cx + Math.cos(angle) * maxR;
    const ay = cy + Math.sin(angle) * maxR;
    ctx.beginPath();
    ctx.moveTo(cx, cy);
    ctx.lineTo(ax, ay);
    ctx.strokeStyle = 'rgba(48,54,61,0.5)';
    ctx.lineWidth = 0.5;
    ctx.stroke();

    legendHtml += `<div><span style="color:var(--text2)">${escHtml(dims[i][0].split(':').pop().replace(/_/g, ' '))}:</span> <strong>${dims[i][1].toFixed(1)}</strong></div>`;
  }
  if (legend) legend.innerHTML = legendHtml;

  // Score → color: red(0) → yellow(5) → green(10)
  function scoreColor(v) {
    const t = Math.min(v / 10, 1);
    if (t < 0.5) {
      const s = t * 2;
      return `rgb(${Math.round(220*(1-s)+230*s)},${Math.round(60*(1-s)+200*s)},${Math.round(50*(1-s)+50*s)})`;
    }
    const s = (t - 0.5) * 2;
    return `rgb(${Math.round(230*(1-s)+63*s)},${Math.round(200*(1-s)+200*s)},${Math.round(50*(1-s)+80*s)})`;
  }

  // Draw filled polygon
  ctx.beginPath();
  for (let i = 0; i < n; i++) {
    const angle = -Math.PI / 2 + i * angleStep;
    const val = Math.min(dims[i][1] / 10, 1);
    const px = cx + Math.cos(angle) * maxR * val;
    const py = cy + Math.sin(angle) * maxR * val;
    if (i === 0) ctx.moveTo(px, py);
    else ctx.lineTo(px, py);
  }
  ctx.closePath();
  ctx.fillStyle = 'rgba(88,166,255,0.1)';
  ctx.fill();
  ctx.strokeStyle = 'rgba(88,166,255,0.5)';
  ctx.lineWidth = 1;
  ctx.stroke();

  // Draw dots colored by score + store positions for tooltip
  const radarDots = [];
  for (let i = 0; i < n; i++) {
    const angle = -Math.PI / 2 + i * angleStep;
    const val = Math.min(dims[i][1] / 10, 1);
    const px = cx + Math.cos(angle) * maxR * val;
    const py = cy + Math.sin(angle) * maxR * val;
    ctx.beginPath();
    ctx.arc(px, py, 4, 0, Math.PI * 2);
    ctx.fillStyle = scoreColor(dims[i][1]);
    ctx.fill();
    ctx.strokeStyle = '#fff';
    ctx.lineWidth = 0.5;
    ctx.stroke();
    radarDots.push({x: px, y: py, name: dims[i][0].split(':').pop().replace(/_/g, ' '), score: dims[i][1]});
  }
  canvas._radarDots = radarDots;
}

function renderPipelineState() {
  const ps = state.pipelineState;
  if (!ps || !ps.stages) return '';

  const meta = ps.meta || {};
  const stages = ps.stages;
  const crewLabel = ps.crew ? ` <span style="color:var(--accent);font-size:10px">[${ps.crew}]</span>` : '';
  const stageNames = {txt: 'Text Extraction', md: 'Markdown Conversion', enrich: 'Enrichment', 'pre-screen': 'Pre-Screening' + crewLabel, screen: 'Screening' + crewLabel, eval: 'Evaluation' + crewLabel};

  // Meta rows: GH application, sync
  let metaRows = '';
  if (meta.applied_at) {
    metaRows += `<tr><td>Applied in Greenhouse</td><td></td><td style="color:var(--text2);font-size:12px">${fmtTime(meta.applied_at)}</td></tr>`;
  }
  if (meta.synced_at) {
    const syncLabel = meta.is_rejected_all ? '<span class="ps-skip">rejected</span>' :
                      meta.is_active === false ? '<span class="ps-skip">inactive</span>' :
                      '<span class="ps-ok">active</span>';
    metaRows += `<tr><td>Synced from Greenhouse</td><td>${syncLabel}</td><td style="color:var(--text2);font-size:12px">${fmtTime(meta.synced_at)}</td></tr>`;
  }

  const rows = Object.entries(stageNames).map(([key, label]) => {
    const s = stages[key];
    if (!s) return `<tr><td>${label}</td><td colspan="2"><span class="ps-pending">not started</span></td></tr>`;

    const status = s.status || 'pending';
    let badge, details = '';

    if (status === 'ok') {
      badge = '<span class="ps-ok">done</span>';
      const parts = [];
      if (s.at) parts.push(fmtTime(s.at));
      if ((key === 'screen' || key === 'pre-screen') && s.agents) {
        if (s.tier) parts.push(`tier: <strong>${s.tier}</strong>`);
        if (s.score != null) parts.push(`score: ${s.score}`);
        // Show agent details with scores + justifications
        const agentDetails = Object.entries(s.agents).map(([name, a]) => {
          let html = `<strong>${name}</strong> — ${a.overall_score || '?'} (${fmtModel(a.model)})`;
          if (a.brief) html += `<div style="color:var(--text);margin:2px 0">${escHtml(a.brief)}</div>`;
          if (a.scores && Object.keys(a.scores).length) {
            html += '<div style="margin:2px 0">' + Object.entries(a.scores).map(([dim, score]) => {
              const just = (a.justifications || {})[dim] || '';
              return `<span style="color:var(--text2)">${dim}:</span> <strong>${score}</strong>${just ? ' — ' + escHtml(just) : ''}`;
            }).join('<br>') + '</div>';
          }
          if (a.red_flags && a.red_flags.length) {
            html += `<div style="color:var(--red);margin:2px 0">${a.red_flags.map(f => escHtml(f)).join(', ')}</div>`;
          }
          if (a.key_strengths && a.key_strengths.length) {
            html += `<div style="color:var(--green);margin:2px 0">${a.key_strengths.map(f => escHtml(f)).join(', ')}</div>`;
          }
          return html;
        }).join('<hr style="border:none;border-top:1px solid var(--border);margin:4px 0">');
        details = `<tr class="ps-detail-row"><td></td><td colspan="2" style="padding:2px 0 8px 0;font-size:11px;line-height:1.6">${agentDetails}</td></tr>`;
      } else if (key === 'screen' || key === 'pre-screen') {
        if (s.tier) parts.push(`tier: <strong>${s.tier}</strong>`);
        if (s.score != null) parts.push(`score: ${s.score}`);
      }
      if (key === 'eval' && s.agents) {
        const agentList = Object.entries(s.agents).map(([name, a]) => {
          let html = `<strong>${name}</strong> — ${a.overall_score != null ? a.overall_score : '?'} (${fmtModel(a.model)})`;
          if (a.brief) html += `<div style="color:var(--text);margin:2px 0">${escHtml(a.brief)}</div>`;
          if (a.scores && Object.keys(a.scores).length) {
            html += '<div style="margin:2px 0">' + Object.entries(a.scores).map(([dim, score]) => {
              const just = (a.justifications || {})[dim] || '';
              return `<span style="color:var(--text2)">${dim}:</span> <strong>${score}</strong>${just ? ' — ' + escHtml(just) : ''}`;
            }).join('<br>') + '</div>';
          }
          if (a.red_flags && a.red_flags.length) {
            html += `<div style="color:var(--red);margin:2px 0">${a.red_flags.map(f => escHtml(f)).join(', ')}</div>`;
          }
          if (a.key_strengths && a.key_strengths.length) {
            html += `<div style="color:var(--green);margin:2px 0">${a.key_strengths.map(f => escHtml(f)).join(', ')}</div>`;
          }
          return html;
        }).join('<hr style="border:none;border-top:1px solid var(--border);margin:4px 0">');
        parts.push(`${s.agents_done} agents`);
        if (s.crew) parts.push(`crew: ${s.crew}`);
        details = `<tr class="ps-detail-row"><td></td><td colspan="2" style="padding:2px 0 8px 0;font-size:11px;line-height:1.6">${agentList}</td></tr>`;
      }
      return `<tr><td>${label}</td><td>${badge}</td><td style="color:var(--text2);font-size:12px">${parts.join(' · ')}</td></tr>${details}`;
    } else if (status === 'pending') {
      badge = '<span class="ps-pending">pending</span>';
    } else if (status === 'ineligible') {
      badge = '<span class="ps-skip">ineligible</span>';
      if (s.detail) badge += ` <span style="color:var(--text2);font-size:11px">(${escHtml(s.detail)})</span>`;
    } else if (status === 'blocked') {
      badge = '<span class="ps-skip">blocked</span>';
      if (s.detail) badge += ` <span style="color:var(--text2);font-size:11px">(${escHtml(s.detail)})</span>`;
    } else if (status === 'no_source') {
      badge = '<span class="ps-skip">no source</span>';
    } else {
      badge = `<span class="ps-fail">${escHtml(status)}</span>`;
      if (s.detail) badge += ` <span style="color:var(--text2);font-size:11px">(${escHtml(s.detail)})</span>`;
    }
    const at = s.at ? `<span style="color:var(--text2);font-size:12px">${fmtTime(s.at)}</span>` : '';
    return `<tr><td>${label}</td><td>${badge}</td><td>${at}</td></tr>`;
  }).join('');

  return `
    <div class="section" style="margin-top:24px">
      <h2>Processing State</h2>
      <table class="ps-table">
        <thead><tr><th>Stage</th><th>Status</th><th>Details</th></tr></thead>
        <tbody>${metaRows}${rows}</tbody>
      </table>
    </div>
  `;
}

function renderEvaluations(candidateId) {
  const evals = state.evaluations;
  if (!evals || !evals.evaluations || evals.evaluations.length === 0) return '';

  // Get feedback data
  const feedbacks = state.agentFeedback || {};

  // Merge detector fields from pipeline-state into eval data
  // (detector reason/confidence are in provenance, not eval YAML)
  const psAgents = (state.pipelineState && state.pipelineState.stages && state.pipelineState.stages.eval)
    ? (state.pipelineState.stages.eval.agents || {}) : {};

  const cards = evals.evaluations.map(ev => {
    // Merge detector fields from pipeline-state provenance
    const prov = psAgents[ev.agent_name] || {};
    if (prov.detected !== undefined) {
      ev.detected = prov.detected;
      ev.detection_reason = prov.detection_reason || '';
      ev.detection_confidence = prov.detection_confidence || '';
    }
    // All evals are blind now — display them
    const isAdversarial = ev.agent_type === 'adversarial';
    const agentFb = feedbacks[ev.agent_name] || {};
    const dimFeedbacks = {};
    (agentFb.feedbacks || []).forEach(f => { dimFeedbacks[f.dimension] = f; });

    const dimRows = Object.entries(ev.scores || {}).map(([dim, score]) => {
      const justification = (ev.justifications || {})[dim] || '';
      const fb = dimFeedbacks[dim];
      const userScore = fb ? fb.user_score : score;
      const hasAdjustment = fb && Math.abs(fb.user_score - score) > 0.1;

      return `
        <div class="dimension-row" style="flex-direction:column;align-items:stretch;gap:4px;padding:4px 0">
          <div style="display:flex;justify-content:space-between;align-items:center">
            <span>${dim.replace(/_/g, ' ')}</span>
            <span class="dim-score">${score.toFixed(1)}${hasAdjustment ? ' → <span style="color:var(--green)">' + fb.user_score.toFixed(1) + '</span>' : ''}</span>
          </div>
          ${justification ? `<div style="font-size:11px;color:var(--text2);margin-top:2px;display:flex;gap:4px;align-items:flex-start">
            <span style="flex:1">${escHtml(justification)}</span>
            <button onclick="promptDimComment(${candidateId},'${ev.agent_name}','${dim}',${score})" style="background:var(--bg3);border:1px solid var(--border);border-radius:4px;color:var(--accent);cursor:pointer;font-size:12px;padding:3px 8px;white-space:nowrap" title="Add feedback on this note">feedback</button>
          </div>` : ''}
          <div style="display:flex;align-items:center;gap:6px">
            <input type="range" min="0" max="10" step="0.5" value="${userScore}"
              style="flex:1;height:4px;accent-color:var(--accent)"
              oninput="this.nextElementSibling.textContent=this.value"
              onchange="submitDimFeedback(${candidateId},'${ev.agent_name}','${dim}',${score},parseFloat(this.value))">
            <span style="font-size:11px;min-width:20px;color:var(--text2)">${userScore.toFixed ? userScore.toFixed(1) : userScore}</span>
            ${hasAdjustment ? `<button onclick="resetDimFeedback(${candidateId},'${ev.agent_name}','${dim}',${score})" style="background:none;border:1px solid var(--border);border-radius:4px;color:var(--text2);cursor:pointer;font-size:10px;padding:1px 4px" title="Reset">x</button>` : ''}
          </div>
          ${fb && fb.comment ? `<div style="font-size:11px;color:var(--accent);margin-top:2px;display:flex;justify-content:space-between;align-items:center">
            <span>${escHtml(fb.comment)}</span>
            <button onclick="clearDimComment(${candidateId},'${ev.agent_name}','${dim}',${score})" style="background:none;border:none;color:var(--text2);cursor:pointer;font-size:14px;padding:0 4px" title="Delete note">&times;</button>
          </div>` : ''}
        </div>
      `;
    }).join('');

    // Overall score with adjustment
    const overallFb = agentFb.overall_user_score != null;
    const overallUser = overallFb ? agentFb.overall_user_score : (ev.overall_score || 0);
    const overallHasAdj = overallFb && Math.abs(agentFb.overall_user_score - (ev.overall_score || 0)) > 0.1;

    const flags = (ev.red_flags || []).map((f, fi) => `<div class="red-flag" style="display:flex;gap:4px;align-items:flex-start">
      <span style="flex:1">${escHtml(f)}</span>
      <button onclick="promptFlagFeedback(${candidateId},'${ev.agent_name}',${fi})" style="background:var(--bg3);border:1px solid var(--border);border-radius:4px;color:var(--accent);cursor:pointer;font-size:12px;padding:3px 8px;white-space:nowrap">feedback</button>
    </div>`).join('');

    // Detector-specific display: show detected status + reason
    const isDetector = ev.detected !== undefined;
    const detectorBlock = isDetector ? `
      <div style="margin:8px 0;padding:8px 12px;border-radius:4px;font-size:12px;line-height:1.5;
        background:${ev.detected ? 'rgba(230,200,50,0.1)' : 'rgba(63,185,80,0.08)'};
        border-left:3px solid ${ev.detected ? 'var(--yellow)' : 'var(--green)'}">
        <div style="font-weight:600;margin-bottom:4px;color:${ev.detected ? 'var(--yellow)' : 'var(--green)'}">
          ${ev.detected ? 'Detected' : 'Not detected'}
          ${ev.detection_confidence ? `<span style="font-weight:normal;color:var(--text2);margin-left:8px">(confidence: ${escHtml(ev.detection_confidence)})</span>` : ''}
        </div>
        ${ev.detection_reason ? `<div style="color:var(--text)">${escHtml(ev.detection_reason)}</div>` : ''}
      </div>` : '';

    return `
      <div class="agent-card">
        <div style="display:flex;justify-content:space-between">
          <div class="agent-name">${escHtml(ev.agent_name)}</div>
          <div class="agent-type">${ev.agent_type || (isDetector ? 'detector' : '')}</div>
        </div>
        ${detectorBlock}
        ${!isDetector && ev.brief ? `<div style="margin:8px 0;padding:8px 12px;background:rgba(63,185,80,0.08);border-left:3px solid var(--green);border-radius:0 4px 4px 0;font-size:12px;color:var(--text);line-height:1.5">${escHtml(ev.brief)}</div>` : ''}
        <div style="display:flex;align-items:center;gap:8px;margin:8px 0">
          <div class="score-bar-track" style="flex:1"><div class="score-bar-fill" style="width:${(ev.overall_score||0)*10}%;background:${isAdversarial ? 'var(--yellow)' : 'var(--accent)'}"></div></div>
          <span class="score-value">${(ev.overall_score||0).toFixed(1)}${overallHasAdj ? ' → <span style="color:var(--green)">' + agentFb.overall_user_score.toFixed(1) + '</span>' : ''}</span>
        </div>
        <div style="display:flex;align-items:center;gap:6px;margin-bottom:8px">
          <span style="font-size:11px;color:var(--text2)">Your overall:</span>
          <input type="range" min="0" max="10" step="0.5" value="${overallUser}"
            style="flex:1;height:4px;accent-color:var(--green)"
            oninput="this.nextElementSibling.textContent=this.value"
            onchange="submitOverallFeedback(${candidateId},'${ev.agent_name}',${ev.overall_score||0},parseFloat(this.value))">
          <span style="font-size:11px;min-width:20px;color:var(--text2)">${overallUser.toFixed ? overallUser.toFixed(1) : overallUser}</span>
          <button onclick="promptOverallComment(${candidateId},'${ev.agent_name}',${ev.overall_score||0})" style="background:var(--bg3);border:1px solid var(--border);border-radius:4px;color:var(--accent);cursor:pointer;font-size:12px;padding:3px 8px">note</button>
          ${overallHasAdj ? `<button onclick="resetOverallFeedback(${candidateId},'${ev.agent_name}')" style="background:none;border:1px solid var(--border);border-radius:4px;color:var(--text2);cursor:pointer;font-size:10px;padding:2px 6px" title="Reset to agent score">reset</button>` : ''}
        </div>
        ${agentFb.overall_comment ? `<div style="font-size:11px;color:var(--accent);margin-bottom:8px;display:flex;justify-content:space-between;align-items:center">
          <span>${escHtml(agentFb.overall_comment)}</span>
          <button onclick="clearOverallComment(${candidateId},'${ev.agent_name}',${ev.overall_score||0})" style="background:none;border:none;color:var(--text2);cursor:pointer;font-size:14px;padding:0 4px" title="Delete note">&times;</button>
        </div>` : ''}
        ${dimRows}
        ${flags}
      </div>
    `;
  }).join('');

  // LLM Judge Assessment — rendered after the per-L1-agent cards
  const judgeCard = renderJudgeAssessment(candidateId);

  return `
    <div class="section">
      <h2>Agent Evaluations <span style="font-size:11px;font-weight:normal;color:var(--text2)">(drag sliders to adjust scores)</span></h2>
      <div class="agent-scores">${cards}</div>
    </div>
    ${judgeCard}
  `;
}


function renderJudgeAssessment(candidateId) {
  // Read the composite-llm-judge provenance from pipeline state
  const ps = state.pipelineState;
  if (!ps || !ps.stages || !ps.stages.eval) return '';
  const evalAgents = (ps.stages.eval.agents || {});
  const judge = evalAgents['composite-llm-judge'];
  if (!judge || judge.overall_score == null) return '';

  const scores = judge.scores || {};
  const confs = judge.confidences || {};
  const defaultedConfs = new Set(judge.defaulted_confidences || []);
  const evidence = judge.evidence || [];
  const synthesis = judge.brief || '';
  const judgeVersion = judge.judge_version || '';
  const judgeModel = (judge.model || '').replace('claude-','').replace('-20250514','');
  const judgeAt = judge.at ? new Date(judge.at).toLocaleString() : '';

  // Axis bar rendering helper
  function axisBar(label, key, confKey) {
    const score = scores[key] != null ? scores[key] : 0;
    const conf = confs[confKey] != null ? confs[confKey] : 0;
    const isDefaulted = defaultedConfs.has(confKey + '_confidence');
    const pct = Math.min(score * 10, 100);
    // Color by confidence: green > 0.7, yellow 0.4-0.7, red < 0.4
    const confColor = conf >= 0.7 ? 'var(--green)' : conf >= 0.4 ? 'var(--yellow)' : 'var(--red)';
    const confText = conf.toFixed(2) + (isDefaulted ? '?' : '');
    return `
      <div style="display:flex;align-items:center;gap:8px;margin:4px 0">
        <span style="width:80px;font-size:12px;color:var(--text2);text-align:right">${label}</span>
        <div style="flex:1;height:12px;background:var(--bg3);border-radius:6px;overflow:hidden;position:relative">
          <div style="height:100%;width:${pct}%;background:var(--accent);border-radius:6px"></div>
        </div>
        <span style="min-width:30px;font-size:13px;font-weight:600;text-align:right">${score.toFixed(1)}</span>
        <span style="min-width:45px;font-size:11px;color:${confColor};text-align:right" title="Confidence: ${conf.toFixed(2)}${isDefaulted ? ' (defaulted — Sonnet omitted this field)' : ''}">
          ±${confText}
        </span>
      </div>
    `;
  }

  // Evidence rendering
  const evidenceRows = evidence.map(e => {
    const axisColor = {
      fit: 'var(--accent)', trust: 'var(--green)',
      hardworking: 'var(--purple)', smart: 'var(--yellow)'
    }[e.axis] || 'var(--text2)';
    return `
      <div style="display:flex;gap:8px;font-size:11px;margin:3px 0;align-items:flex-start">
        <span style="min-width:70px;color:${axisColor};font-weight:600">[${e.axis}]</span>
        <span style="color:var(--text2)">${escHtml(e.from)}:</span>
        <span style="color:var(--text);flex:1">"${escHtml(e.quote)}"</span>
      </div>
    `;
  }).join('');

  return `
    <div class="section" id="judge-assessment">
      <h2>LLM Judge Assessment</h2>
      <div style="background:rgba(88,166,255,0.05);border:1px solid var(--border);border-radius:8px;padding:16px">
        ${axisBar('Fit', 'fit', 'fit')}
        ${axisBar('Trust', 'trust', 'trust')}
        ${axisBar('Hardworking', 'hardworking', 'hardworking')}
        ${axisBar('Smart', 'smart', 'smart')}

        ${synthesis ? `
        <div style="margin-top:16px;padding-top:12px;border-top:1px solid var(--border)">
          <div style="font-size:11px;color:var(--text2);text-transform:uppercase;margin-bottom:6px">Synthesis</div>
          <div style="font-size:13px;color:var(--text);line-height:1.6">${escHtml(synthesis)}</div>
        </div>` : ''}

        ${evidenceRows ? `
        <div style="margin-top:12px;padding-top:12px;border-top:1px solid var(--border)">
          <div style="font-size:11px;color:var(--text2);text-transform:uppercase;margin-bottom:6px">Evidence</div>
          ${evidenceRows}
        </div>` : ''}

        <div style="margin-top:12px;font-size:10px;color:var(--text2);display:flex;gap:12px;justify-content:flex-end">
          ${judgeVersion ? `<span>v${judgeVersion}</span>` : ''}
          ${judgeModel ? `<span>${judgeModel}</span>` : ''}
          ${judgeAt ? `<span>${judgeAt}</span>` : ''}
        </div>
      </div>
    </div>
  `;
}

// --- Actions ---

function detailURL(id) {
  const query = buildScatterURL(false).split('?')[1];
  return viewURL(`/candidate/${id}${query ? '?' + query : ''}`);
}

async function showDetail(id, push = true) {
  state.view = 'detail';
  state.selectedId = id;
  state.detail = null;
  state.evaluations = {};
  state.agentFeedback = {};
  state.annotations = [];
  // Preserve full context in detail URL (filters, sort, crew, scatter axes)
  if (push) history.pushState(null, '', detailURL(id));
  document.getElementById('main').innerHTML = '<div class="loading">Loading candidate...</div>';
  highlightDotForCandidate(id);
  await fetchCandidate(id);
  await loadResume(id);
  setupResumeSelection(id);
  loadPreferences(id);
  loadAnnotations(id);
  // Ensure candidate list + scatter loaded (for prev/next navigation)
  // Use _skipRenderOnFetch to prevent render() from destroying the detail page
  if (!state.candidates || state.candidates.length === 0) {
    _skipRenderOnFetch = true;
    fetchCandidates().finally(() => { _skipRenderOnFetch = false; });
  }
  if (!state.scatter) {
    fetchScatterData();
  }
}

async function navigateCandidate(direction) {
  // Lightweight prev/next — swap detail content without full page rebuild
  if (!state.candidates || state.candidates.length === 0) return;
  let idx = state.candidates.findIndex(c => '' + c.id === '' + state.selectedId);
  // If current candidate not in loaded list, start from beginning/end
  if (idx < 0) idx = direction > 0 ? -1 : state.candidates.length;

  const tierFilter = state.detailTierFilter || [];
  let i = idx + direction;
  while (i >= 0 && i < state.candidates.length) {
    const c = state.candidates[i];
    if (tierFilter.length === 0 || tierFilter.includes(_crewTier(c))) {
      // Lightweight swap: update state, re-render detail content only
      state.selectedId = c.id;
      state.detail = null;
      state.evaluations = {};
      state.pipelineState = null;
      history.replaceState(null, '', detailURL(c.id));

      // Highlight dot in scatter + ensure visible
      highlightDotForCandidate(c.id);

      // Swap detail content only — no full render, preserve scroll
      _skipRenderOnFetch = true;
      await fetchCandidate(c.id);
      _skipRenderOnFetch = false;

      if (state.detail) {
        const contentEl = document.getElementById('detail-content');
        const navEl = document.getElementById('detail-nav');
        const html = renderDetail(state.detail);
        const temp = document.createElement('div');
        temp.innerHTML = html;
        const newContent = temp.querySelector('#detail-content');
        const newNav = temp.querySelector('#detail-nav');
        if (newContent && contentEl) contentEl.innerHTML = newContent.innerHTML;
        if (newNav && navEl) navEl.innerHTML = newNav.innerHTML;
        requestAnimationFrame(() => drawRadarChart(c.id));
        await loadResume(c.id);
        setupResumeSelection(c.id);
        loadPreferences(c.id);
        loadAnnotations(c.id);
      }
      return;
    }
    i += direction;
  }
}

function toggleDetailTier(tier) {
  if (!state.detailTierFilter) state.detailTierFilter = [];
  const idx = state.detailTierFilter.indexOf(tier);
  if (idx >= 0) {
    state.detailTierFilter.splice(idx, 1);
  } else {
    state.detailTierFilter.push(tier);
  }
  // Re-render detail to update button highlights
  if (state.detail) render();
}
