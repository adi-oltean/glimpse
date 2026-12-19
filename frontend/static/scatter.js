/** Scatter plot: rendering, zoom, pan, selection, URL state. */

function _precomputeDensity() {
  if (!state.scatter) return;
  const candidates = state.scatter.candidates || [];
  const axes = state.scatter.axes || [];
  const n = candidates.length || 1;
  state.scatter._density = {};
  for (const a of axes) {
    const key = a.key;
    let nonZero = 0;
    for (const c of candidates) {
      const val = key.startsWith('scores.') ? (c.scores || {})[key.replace('scores.', '')] : c[key];
      if (val && val !== 0 && val !== 999) nonZero++;
    }
    state.scatter._density[key] = Math.round(nonZero / n * 100);
  }
}

function getScatterVal(c, axisKey) {
  if (axisKey.startsWith('scores.')) {
    const dim = axisKey.substring(7);
    return c.scores[dim] || 0;
  }
  if (axisKey === 'application_age') {
    return c.applied_at ? (Date.now() / 1000 - c.applied_at) / 86400 : 0;
  }
  // Plain names — crew context comes from the collection/cache, not field names
  return c[axisKey] || 0;
}

function cycleAxis(which, dir) {
  if (!state.scatter) return;
  const axes = state.scatter.axes;
  if (!axes || !axes.length) return;
  const currentIdx = which === 'x' ? state.scatterXIdx : state.scatterYIdx;

  // Find which group the current axis belongs to, cycle within it
  const currentKey = axes[currentIdx]?.key || '';
  const currentGroup = currentKey.startsWith('scores.') ? currentKey.split(':')[0] : '_rankings';

  // Collect indices in same group
  const groupIndices = [];
  for (let i = 0; i < axes.length; i++) {
    const key = axes[i].key;
    const group = key.startsWith('scores.') ? key.split(':')[0] : '_rankings';
    if (group === currentGroup) groupIndices.push(i);
  }

  // Find position within group and cycle
  const pos = groupIndices.indexOf(currentIdx);
  const newPos = (pos + dir + groupIndices.length) % groupIndices.length;
  const newIdx = groupIndices[newPos];

  if (which === 'x') state.scatterXIdx = newIdx;
  else state.scatterYIdx = newIdx;
  drawScatter();
  pushScatterState();
}

function filterPlotRows(candidates) {
  // Apply ALL filters from the candidate list (list and scatter must stay in sync)
  if (state.recentOnly) {
    const cutoff = Math.floor(Date.now() / 1000) - 90 * 86400;
    candidates = candidates.filter(c => c.applied_at && c.applied_at > cutoff);
  }
  if (!state.includeInterns) {
    candidates = candidates.filter(c => !(c.tags || []).includes('intern'));
  }
  if (state.skipRejected) {
    candidates = candidates.filter(c => !(c.app_statuses || []).includes('rejected'));
  }
  if (state.filters.job_category && state.filters.job_category.length) {
    candidates = candidates.filter(c => (c.job_categories || []).some(jc => state.filters.job_category.includes(jc)));
  }
  // Color category filter (client-side — combines pre-screen + screen stages)
  if (state.filters.color && state.filters.color.length) {
    const REJECT = ['below_average', 'flagged'];
    candidates = candidates.filter(c => {
      const ps = (c.prescreen_tier || '').toLowerCase();
      const sc = (c.screen_tier || '').toLowerCase();
      const evalTier = _crewTier(c).toLowerCase();
      let cat;
      if (REJECT.includes(ps) && !sc) cat = 'prescreened_out';
      else if (REJECT.includes(sc)) cat = 'screened_out';
      else if (evalTier === 'below_average' || evalTier === 'flagged') cat = 'below_average';
      else if (evalTier === 'average') cat = 'average';
      else if (evalTier === 'above_average') cat = 'above_average';
      else if (evalTier === 'top') cat = 'top';
      else cat = 'unscored';
      return state.filters.color.includes(cat);
    });
  }

  return candidates;
}

function drawScatter() {
  const canvas = document.getElementById('scatter-canvas');
  if (!canvas || !state.scatter) return;

  // Hard clamp zoom to data bounds before every draw
  _clampZoom();

  const ctx = canvas.getContext('2d');
  const dpr = window.devicePixelRatio || 1;
  const container = canvas.parentElement;
  const rect = container.getBoundingClientRect();
  const W = demo ? rect.width - (window.innerWidth <= 760 ? 14 : 26) : Math.min(rect.width - 24, window.innerWidth - 320);
  const H = demo && W < 550 ? 325 : 500;
  canvas.width = W * dpr;
  canvas.height = H * dpr;
  canvas.style.width = W + 'px';
  canvas.style.height = H + 'px';
  ctx.scale(dpr, dpr);

  const axes = state.scatter.axes || [];
  const xAxis = axes[state.scatterXIdx] || axes[0];
  const yAxis = axes[state.scatterYIdx] || axes[1] || axes[0];

  // Update labels
  const xl = document.getElementById('scatter-x-label');
  const yl = document.getElementById('scatter-y-label');
  if (xl) xl.textContent = xAxis.label;
  if (yl) yl.textContent = yAxis.label;
  const cl = document.getElementById('scatter-color-label');
  if (cl) cl.textContent = state.scatterColorKey === 'tier' ? 'Screening Tier' : state.scatterColorKey.replace('scores.', '');

  let candidates = state.scatter.candidates || [];

  candidates = filterPlotRows(candidates);
  if (demo && state.browserMatches) {
    candidates = candidates.filter(c => state.browserMatches.has(String(c.id)));
  }

  const countEl = document.getElementById('scatter-count');
  if (countEl) countEl.textContent = `${candidates.length} candidates`;

  // Compute values
  const xKey = xAxis.key;
  const yKey = yAxis.key;
  // Score/ranking keys where 0 means "unscored" (not a real value)
  const _isScoreKey = k => k.startsWith('scores.') || k.startsWith('judge_') || k === 'eval_score' || k === 'screen_score' || k === 'prescreen_score' || k === 'wa_score' || k === 'lx_survival' || k === 'pa_layer';
  const xIsScore = _isScoreKey(xKey);
  const yIsScore = _isScoreKey(yKey);
  const pts = candidates.map(c => ({
    x: getScatterVal(c, xKey),
    y: getScatterVal(c, yKey),
    c: c,
  })).filter(p => (!xIsScore || p.x !== 0) && (!yIsScore || p.y !== 0));

  // Axis bounds: use zoom if set, else fit to filtered data.
  // Score axes keep 0 as floor (0 is meaningful — minimum possible score).
  // Time/count axes use data min/max so filtering rescales the axis.
  let xMin, xMax, yMin, yMax;
  const xs = pts.map(p => p.x);
  const ys = pts.map(p => p.y);
  const xMaxV = Math.max(...xs, 0.1);
  const yMaxV = Math.max(...ys, 0.1);
  const xMinV = xIsScore ? 0 : (xs.length ? Math.min(...xs) : 0);
  const yMinV = yIsScore ? 0 : (ys.length ? Math.min(...ys) : 0);
  const xPad = (xMaxV - xMinV) * 0.05 || 0.1;
  const yPad = (yMaxV - yMinV) * 0.05 || 0.1;
  const origBounds = {
    xMin: xMinV - xPad, xMax: xMaxV + xPad,
    yMin: yMinV - yPad, yMax: yMaxV + yPad,
  };
  canvas._origBounds = origBounds;

  if (state.scatterZoom) {
    xMin = state.scatterZoom.xMin;
    xMax = state.scatterZoom.xMax;
    yMin = state.scatterZoom.yMin;
    yMax = state.scatterZoom.yMax;
  } else {
    xMin = origBounds.xMin; xMax = origBounds.xMax;
    yMin = origBounds.yMin; yMax = origBounds.yMax;
  }

  // Flip Y for pareto_layer (lower = better)
  const flipY = yKey === 'pa_layer';
  // Flip X for pareto_layer (lower = better) and application_age (older on left, today on right)
  const flipX = xKey === 'pa_layer' || xKey === 'application_age';

  // Plot area
  const margin = {top: 10, right: 20, bottom: 45, left: 120};
  const pw = W - margin.left - margin.right;
  const ph = H - margin.top - margin.bottom;

  function toX(v) {
    let norm = (v - xMin) / (xMax - xMin);
    if (flipX) norm = 1 - norm;
    return margin.left + norm * pw;
  }
  function toY(v) {
    let norm = (v - yMin) / (yMax - yMin);
    if (flipY) norm = 1 - norm;
    return margin.top + (1 - norm) * ph;
  }

  // Clear
  ctx.fillStyle = '#0d1117';
  ctx.fillRect(0, 0, W, H);

  // Adaptive grid: choose "nice" tick intervals that adapt to zoom level
  function niceStep(range) {
    const rough = range / 6; // aim for ~6 grid lines
    const mag = Math.pow(10, Math.floor(Math.log10(rough)));
    const norm = rough / mag;
    let step;
    if (norm < 1.5) step = mag;
    else if (norm < 3.5) step = 2 * mag;
    else if (norm < 7.5) step = 5 * mag;
    else step = 10 * mag;
    return step;
  }

  function smartFormat(step) {
    if (step < 0.001) return v => v.toFixed(4);
    if (step < 0.01) return v => v.toFixed(3);
    if (step < 0.1) return v => v.toFixed(2);
    if (step < 1) return v => v.toFixed(1);
    return v => v.toFixed(0);
  }

  // Multi-level adaptive grid: each line's opacity depends on its
  // granularity tier relative to the visible range. As you zoom in,
  // faint lines grow solid and an even finer tier fades in.
  function drawGridAxis(range0, range1, toPixel, isX) {
    const range = range1 - range0;
    if (range <= 0) return;

    // Build "nice" step tiers: e.g. 10, 5, 2, 1, 0.5, 0.2, 0.1, ...
    // Start from a step much larger than range, descend until step is too fine
    const logRange = Math.floor(Math.log10(range));
    const tiers = [];
    for (let exp = logRange + 2; exp >= logRange - 4; exp--) {
      const base = Math.pow(10, exp);
      for (const mult of [1, 0.5, 0.2]) {
        tiers.push(base * mult);
      }
    }

    // Grid lines — UNCHANGED from the original multi-tier rendering.
    // We record the first visible tier's step (_boldestStep) so the
    // label pass below can use the same positions.
    const drawn = new Set();
    let _boldestStep = 0;
    for (let ti = 0; ti < tiers.length; ti++) {
      const step = tiers[ti];
      const pxPerStep = Math.abs(toPixel(range0 + step) - toPixel(range0));
      if (pxPerStep < 8) break;
      const alpha = Math.min(0.7, Math.max(0, (pxPerStep - 15) / 120));
      if (alpha < 0.03) continue;

      // Record the finest tier that's visually bold (alpha >= 0.5)
      // AND produces at least 3 lines AND has enough pixel spacing
      // for readable labels (>= 45px apart). Every line in this
      // tier gets a label — if the line is bold enough to see,
      // it's bold enough to label.
      if (alpha >= 0.5 && (range / step) >= 3 && pxPerStep >= 45) _boldestStep = step;

      const first = Math.ceil(range0 / step) * step;
      for (let v = first; v <= range1 + step * 0.01; v += step) {
        const px = toPixel(v);
        const pxKey = Math.round(px * 2);
        if (drawn.has(pxKey)) continue;
        drawn.add(pxKey);
        if (isX && (px < margin.left || px > margin.left + pw)) continue;
        if (!isX && (px < margin.top || px > margin.top + ph)) continue;

        ctx.strokeStyle = `rgba(48,54,61,${alpha})`;
        ctx.lineWidth = alpha > 0.4 ? 0.7 : 0.4;
        ctx.beginPath();
        if (isX) { ctx.moveTo(px, margin.top); ctx.lineTo(px, margin.top + ph); }
        else     { ctx.moveTo(margin.left, px); ctx.lineTo(margin.left + pw, px); }
        ctx.stroke();
      }
    }

    // Axis value labels — on the BOLDEST grid lines only.
    // The boldest lines are drawn by the first tier in the loop
    // that has visible alpha AND produces at least 2 lines in
    // the range. We record that tier's step during the grid pass
    // above, then use it here for labels.
    // If no tier was recorded (shouldn't happen), fall back to
    // niceStep.
    const majorStep = _boldestStep || niceStep(range);
    const majorFmt = smartFormat(majorStep);
    const majorFirst = Math.ceil(range0 / majorStep) * majorStep;

    ctx.font = '11px -apple-system, sans-serif';
    ctx.fillStyle = 'rgba(200,210,220,0.9)';

    for (let v = majorFirst; v <= range1 + majorStep * 0.01; v += majorStep) {
      const px = toPixel(v);
      if (isX && (px < margin.left + 15 || px > margin.left + pw - 15)) continue;
      if (!isX && (px < margin.top + 10 || px > margin.top + ph - 10)) continue;

      if (isX) {
        ctx.textAlign = 'center';
        ctx.fillText(majorFmt(v), px, margin.top + ph + 16);
      } else {
        ctx.textAlign = 'right';
        ctx.fillText(majorFmt(v), margin.left - 6, px + 4);
      }
    }
  }

  drawGridAxis(xMin, xMax, toX, true);
  drawGridAxis(yMin, yMax, v => toY(v), false);

  // Axis titles
  ctx.fillStyle = '#58a6ff';
  ctx.font = '12px -apple-system, sans-serif';
  ctx.textAlign = 'center';
  ctx.fillText(xAxis.label, margin.left + pw / 2, H - 2);
  ctx.save();
  ctx.translate(14, margin.top + ph / 2);
  ctx.rotate(-Math.PI / 2);
  ctx.fillText(yAxis.label, 0, 0);
  ctx.restore();

  // Compute color range from the FULL dataset (not filtered subset)
  // so colors stay stable when filters change. Uses 2nd and 98th
  // percentile instead of raw min/max to avoid outliers (e.g., a
  // prescreen_score of 0.1 from a near-rejected candidate) anchoring
  // the entire color spectrum.
  let colorMin = 0, colorMax = 10;
  if (state.scatterColorKey !== 'tier') {
    const ck = state.scatterColorKey;
    const allCandidates = state.scatter.candidates || [];
    const vals = [];
    for (const c of allCandidates) {
      let v;
      if (ck.startsWith('scores.')) v = (c.scores || {})[ck.replace('scores.', '')] || 0;
      else v = c[ck] || 0;
      if (v !== 0) vals.push(v);
    }
    if (vals.length >= 5) {
      vals.sort((a, b) => a - b);
      const p2  = vals[Math.floor(vals.length * 0.02)];
      const p98 = vals[Math.floor(vals.length * 0.98)];
      colorMin = p2;
      colorMax = p98;
    } else if (vals.length > 0) {
      colorMin = Math.min(...vals);
      colorMax = Math.max(...vals);
    }
    // Guard against degenerate range
    if (colorMax - colorMin < 0.1) {
      colorMin = colorMin - 1;
      colorMax = colorMax + 1;
    }
  }

  // Legend (top-left, inside widened left margin)
  const lgX = 8, lgY = margin.top + 8;
  ctx.font = '10px -apple-system, sans-serif';
  ctx.textAlign = 'left';
  let legendItems;
  if (state.scatterColorKey === 'tier') {
    legendItems = [
      {color: 'rgba(180,130,255,0.9)', label: 'Exceptional'},
      {color: 'rgba(88,166,255,0.9)', label: 'Above avg'},
      {color: 'rgba(63,200,80,0.9)', label: 'Average'},
      {color: 'rgba(230,200,50,0.8)', label: 'Below avg'},
      {color: 'rgba(230,140,40,0.8)', label: 'Screened out'},
      {color: 'rgba(220,60,50,0.8)', label: 'Pre-screened out'},
      {color: 'rgba(100,100,100,0.5)', label: 'Unscored'},
    ];
  } else {
    // Non-tier legend: from colors.js, using actual data min/max
    const dimLabel = state.scatterColorKey.replace('scores.', '');
    legendItems = scoreColorLegend(dimLabel, colorMin, colorMax);
  }
  for (let i = 0; i < legendItems.length; i++) {
    const it = legendItems[i];
    const y = lgY + i * 14;
    if (it.isTitle) {
      ctx.fillStyle = it.color;
      ctx.font = 'bold 10px -apple-system, sans-serif';
      ctx.fillText(it.label, lgX, y + 4);
      ctx.font = '10px -apple-system, sans-serif';
    } else {
      ctx.fillStyle = it.color;
      ctx.beginPath(); ctx.arc(lgX + 4, y + 1, 4, 0, Math.PI * 2); ctx.fill();
      ctx.fillStyle = '#8b949e';
      ctx.fillText(it.label, lgX + 14, y + 4);
    }
  }
  // Shape legend
  let sy = lgY + legendItems.length * 14 + 6;
  ctx.fillStyle = '#8b949e';
  ctx.beginPath(); ctx.arc(lgX + 4, sy + 1, 4, 0, Math.PI * 2); ctx.fill();
  ctx.fillText('solid = active', lgX + 14, sy + 4);
  sy += 14;
  ctx.strokeStyle = '#8b949e'; ctx.lineWidth = 1.5;
  ctx.beginPath(); ctx.arc(lgX + 4, sy + 1, 4, 0, Math.PI * 2); ctx.stroke();
  ctx.fillStyle = '#8b949e';
  ctx.fillText('hollow = rejected', lgX + 14, sy + 4);
  sy += 14;
  ctx.fillStyle = '#484f58';
  ctx.fillText('larger = more recent', lgX, sy + 4);

  // Dot data
  const ids = pts.map(p => p.c.id);
  const idMin = Math.min(...ids);
  const idMax = Math.max(...ids);
  const idRange = idMax - idMin || 1;

  // Highlight: search results OR scatter filter selection
  let visibleIds = null;
  if (state.scatterFilter && state.scatterFilter.size > 0) {
    visibleIds = state.scatterFilter;
  } else if (!demo && state.query && state.query.length > 0 && state.candidates && state.candidates.length > 0) {
    const searchIds = new Set(state.candidates.map(c => '' + c.id));
    const scatterIds = candidates.map(c => '' + c.id);
    const overlap = scatterIds.filter(id => searchIds.has(id));
    if (overlap.length > 0) {
      visibleIds = searchIds;
    }
  }

  // Store dot positions for hover detection
  const dotPositions = [];

  // Precompute dot data (color, position, size, whiskers) in one fast pass
  const _crewSafe = state.crew.replace(/-/g, '_');
  const _isTierMode = state.scatterColorKey === 'tier';
  const _colorKey = state.scatterColorKey;
  const _isColorScore = !_isTierMode && _isScoreKey(_colorKey);
  const _rej = ['below_average', 'flagged'];
  const _now = Date.now() / 1000;
  const precomputed = [];

  // Size dimension: compute max for normalization
  let sizeMax = 0;
  if (state.scatterSizeKey) {
    for (const p of pts) {
      const v = p.c[state.scatterSizeKey] || 0;
      if (v > sizeMax) sizeMax = v;
    }
  }

  // Whisker config: which axes have confidence data?
  const _xConfKey = judgeConfKey(xKey);
  const _yConfKey = judgeConfKey(yKey);
  const _showWhiskers = state.scatterWhiskers && (_xConfKey || _yConfKey);

  for (const p of pts) {
    if (visibleIds && !visibleIds.has('' + p.c.id)) continue;
    const px = toX(p.x);
    const py = toY(p.y);
    const daysIn = p.c.applied_at ? Math.max(0, (_now - p.c.applied_at) / 86400) : 999;
    const ageFrac = Math.min(daysIn / 90, 1);

    // Dot size: dimension-based or recency-based
    let radius;
    if (state.scatterSizeKey && sizeMax > 0) {
      const sizeVal = p.c[state.scatterSizeKey] || 0;
      radius = 3 + (sizeVal / sizeMax) * 9;
    } else {
      radius = 4 + (1 - ageFrac) * 4;
    }
    const alpha = 0.5 + (1 - ageFrac) * 0.5;
    const isHollow = (p.c.app_statuses || []).includes('rejected');

    // Whisker half-lengths in PIXELS (converted from score units)
    let wxHalf = 0, wyHalf = 0;
    if (_showWhiskers) {
      if (_xConfKey) {
        const conf = p.c[_xConfKey] || 0;
        const halfScore = confidenceToWhiskerHalf(conf);
        wxHalf = Math.abs(toX(p.x + halfScore) - toX(p.x));
      }
      if (_yConfKey) {
        const conf = p.c[_yConfKey] || 0;
        const halfScore = confidenceToWhiskerHalf(conf);
        wyHalf = Math.abs(toY(p.y + halfScore) - toY(p.y));
      }
    }

    let r, g, b, dim = false;
    if (_isTierMode) {
      const tier = (_crewTier(p.c) || '').toLowerCase();
      const ps = (p.c.prescreen_tier || '').toLowerCase();
      const sc = (p.c.screen_tier || '').toLowerCase();
      let tc;
      if (_rej.includes(ps) && !sc) { tc = SCATTER_TIER_COLORS.prescreened_out; }
      else if (_rej.includes(sc)) { tc = SCATTER_TIER_COLORS.screened_out; }
      else { tc = tierColorRgb(tier); }
      r = tc.r; g = tc.g; b = tc.b;
      if (tc.dim) dim = true;
    } else {
      let val;
      if (_colorKey.startsWith('scores.')) val = (p.c.scores||{})[_colorKey.replace('scores.','')] || 0;
      else val = p.c[_colorKey] || 0;
      if (val === 0 && _isColorScore) continue;
      const rgb = scoreToRgb(val, colorMin, colorMax);
      if (!rgb) { r = 80; g = 80; b = 80; dim = true; }
      else { r = rgb.r; g = rgb.g; b = rgb.b; }
    }
    precomputed.push({px, py, radius, alpha, isHollow, r, g, b, dim, c: p.c, vx: p.x, vy: p.y, wxHalf, wyHalf});
  }

  // Draw whiskers (error bars).
  // By default: only on the selected candidate (click a dot first).
  // With "Show error bars" checked: on ALL candidates.
  const _anyWhiskers = (_xConfKey || _yConfKey);
  const _whiskerAll = state.scatterWhiskers && _anyWhiskers;
  const _whiskerSelected = !state.scatterWhiskers && _anyWhiskers && state.scatterSelectedId;
  if (_whiskerAll || _whiskerSelected) {
    ctx.strokeStyle = 'rgba(255,255,255,0.8)';
    ctx.lineWidth = 2;
    for (const d of precomputed) {
      if (d.wxHalf <= 0 && d.wyHalf <= 0) continue;
      // If not showing all, only draw for the selected candidate
      if (_whiskerSelected && ('' + d.c.id) !== state.scatterSelectedId) continue;
      ctx.beginPath();
      if (d.wxHalf > 0) {
        ctx.moveTo(d.px - d.wxHalf, d.py);
        ctx.lineTo(d.px + d.wxHalf, d.py);
        // End caps
        ctx.moveTo(d.px - d.wxHalf, d.py - 3);
        ctx.lineTo(d.px - d.wxHalf, d.py + 3);
        ctx.moveTo(d.px + d.wxHalf, d.py - 3);
        ctx.lineTo(d.px + d.wxHalf, d.py + 3);
      }
      if (d.wyHalf > 0) {
        ctx.moveTo(d.px, d.py - d.wyHalf);
        ctx.lineTo(d.px, d.py + d.wyHalf);
        // End caps
        ctx.moveTo(d.px - 3, d.py - d.wyHalf);
        ctx.lineTo(d.px + 3, d.py - d.wyHalf);
        ctx.moveTo(d.px - 3, d.py + d.wyHalf);
        ctx.lineTo(d.px + 3, d.py + d.wyHalf);
      }
      ctx.stroke();
    }
  }

  // Draw dots on top of whiskers
  canvas._dots = [];
  for (const d of precomputed) {
    ctx.beginPath();
    ctx.arc(d.px, d.py, d.radius, 0, Math.PI * 2);
    if (d.isHollow) {
      ctx.strokeStyle = `rgb(${d.r},${d.g},${d.b})`;
      ctx.lineWidth = Math.max(2.5, d.radius * 0.5);
      ctx.stroke();
    } else {
      const a = d.dim ? d.alpha * 0.6 : d.alpha;
      ctx.fillStyle = `rgba(${d.r},${d.g},${d.b},${a})`;
      ctx.fill();
    }
    canvas._dots.push({x: d.px, y: d.py, c: d.c, vx: d.vx, vy: d.vy});
  }
  canvas._xLabel = xAxis.label;
  canvas._yLabel = yAxis.label;
  // Store inverse mapping: pixel -> value (for zoom)
  canvas._fromPixel = function(px, py) {
    let nx = (px - margin.left) / pw;
    let ny = 1 - (py - margin.top) / ph;
    if (flipX) nx = 1 - nx;
    if (flipY) ny = 1 - ny;
    return {
      x: xMin + nx * (xMax - xMin),
      y: yMin + ny * (yMax - yMin),
    };
  };
}

// Axis picker dropdown
function showAxisPicker(which, refresh) {
  const picker = document.getElementById('axis-picker');
  if (!picker || !state.scatter) return;

  // Toggle: click same label again to close (but not on refresh)
  if (!refresh && picker.style.display === 'block' && picker._which === which) {
    picker.style.display = 'none';
    return;
  }

  const axes = state.scatter.axes || [];
  // For color/size picker, add special options at the start
  const isColor = which === 'color';
  const isSize = which === 'size';
  const currentIdx = (isColor || isSize) ? -1 : (which === 'x' ? state.scatterXIdx : state.scatterYIdx);

  // Group axes: ranking methods first, then by agent
  const groups = {};
  const ranking = [];
  for (let i = 0; i < axes.length; i++) {
    const a = axes[i];
    if (!a.key.startsWith('scores.')) {
      ranking.push({idx: i, label: a.label, active: i === currentIdx});
    } else {
      const parts = a.label.split(':');
      const group = parts[0] || 'other';
      if (!groups[group]) groups[group] = [];
      groups[group].push({idx: i, label: parts.slice(1).join(':') || a.label, active: i === currentIdx});
    }
  }

  // Use precomputed density (built when scatter data loads)
  const density = (state.scatter && state.scatter._density) || {};

  // localStorage persistence
  function getSavedCols() {
    try { return JSON.parse(localStorage.getItem('glimpse_pickerGroupCols') || '{}'); } catch { return {}; }
  }
  function getSavedOrder() {
    try { return JSON.parse(localStorage.getItem('glimpse_pickerGroupOrder') || '[]'); } catch { return []; }
  }
  function defaultCols(n) {
    if (n <= 8) return 1;
    if (n <= 20) return 2;
    return 3;
  }

  function renderItem(item, axisKey) {
    const d = density[axisKey] || 0;
    const opacity = d > 0 ? Math.max(0.4, d / 100) : 0.25;
    const bar = d > 0 ? `<span style="display:inline-block;width:${Math.max(2, d/4)}px;height:6px;background:var(--accent);opacity:0.5;border-radius:1px;margin-right:3px;vertical-align:middle"></span>` : '';
    const tip = `${item.label} — ${d}% of candidates have data`;
    return `<div class="axis-picker-item${item.active ? ' active' : ''}" style="opacity:${opacity}" title="${escHtml(tip)}" onclick="pickAxis('${which}',${item.idx})">${bar}${escHtml(item.label)}</div>`;
  }

  // Filter zero-data dimensions
  const showAll = state._showAllDims || false;
  function hasData(item) {
    return (density[axes[item.idx].key] || 0) > 0;
  }
  const filteredGroups = {};
  for (const [group, items] of Object.entries(groups)) {
    const withData = showAll ? items : items.filter(hasData);
    if (withData.length > 0) filteredGroups[group] = withData;
  }
  const filteredRanking = showAll ? ranking : ranking.filter(hasData);
  const totalHidden = Object.values(groups).reduce((s, items) => s + items.filter(i => !hasData(i)).length, 0);

  // Build ordered group list
  let allGroups = [];
  // Special options for color/size pickers
  if (isColor) {
    const tierActive = state.scatterColorKey === 'tier';
    allGroups.push(["Special", [{idx: -1, label: 'Screening Tier', active: tierActive, _key: 'tier'}]]);
  }
  if (isSize) {
    const defActive = !state.scatterSizeKey;
    allGroups.push(["Special", [{idx: -1, label: 'Default (recency)', active: defActive, _key: ''}]]);
  }
  if (filteredRanking.length > 0)
    allGroups.push(["Rankings", filteredRanking.map(r => ({...r, _key: axes[r.idx].key}))]);
  const sorted = Object.entries(filteredGroups).sort();
  const nonScr = sorted.filter(([g]) => !g.startsWith('scr'));
  const scr = sorted.filter(([g]) => g.startsWith('scr'));
  for (const [g, items] of [...nonScr, ...scr])
    allGroups.push([g, items.map(item => ({...item, _key: axes[item.idx].key}))]);

  // Apply saved order
  const savedOrder = getSavedOrder();
  if (savedOrder.length > 0) {
    const byName = Object.fromEntries(allGroups);
    const ordered = [];
    for (const name of savedOrder) {
      if (byName[name]) { ordered.push([name, byName[name]]); delete byName[name]; }
    }
    for (const [name, items] of allGroups) {
      if (byName[name]) ordered.push([name, items]);
    }
    allGroups = ordered;
  }

  const savedCols = getSavedCols();

  // Render
  let html = '<div class="axis-picker-header" style="display:flex;justify-content:space-between;align-items:center">';
  html += '<span>Select ' + which.toUpperCase() + ' axis</span>';
  html += '<button onclick="localStorage.removeItem(\'glimpse_pickerGroupCols\');localStorage.removeItem(\'glimpse_pickerGroupOrder\');showAxisPicker(\'' + which + '\',true)" style="background:none;border:1px solid var(--border);color:var(--text2);font-size:9px;padding:1px 6px;border-radius:3px;cursor:pointer">Reset layout</button>';
  html += '</div>';
  html += '<div style="display:flex;gap:8px;margin-bottom:8px;align-items:center">';
  html += '<input type="text" id="axis-search" placeholder="Filter dimensions..." style="flex:1;padding:4px 8px;background:var(--bg);border:1px solid var(--border);border-radius:4px;color:var(--text);font-size:12px;outline:none" oninput="filterAxisPicker(this.value)">';
  if (totalHidden > 0)
    html += `<label style="font-size:10px;color:var(--text2);white-space:nowrap;cursor:pointer"><input type="checkbox" ${showAll ? 'checked' : ''} onchange="state._showAllDims=this.checked;showAxisPicker('${which}',true)" style="vertical-align:middle"> +${totalHidden} empty</label>`;
  html += '</div>';
  html += '<div class="axis-picker-grid" id="axis-picker-grid">';

  for (const [group, items] of allGroups) {
    const cols = savedCols[group] || defaultCols(items.length);
    const count = items.length > 10 ? ` (${items.length})` : '';
    html += `<div class="axis-picker-group cols-${cols}" draggable="true" data-group="${escHtml(group)}" ondragstart="event.dataTransfer.setData('text/plain','${escHtml(group)}');this.classList.add('dragging')" ondragend="this.classList.remove('dragging')" ondragover="event.preventDefault();this.classList.add('drag-over')" ondragleave="this.classList.remove('drag-over')" ondrop="event.preventDefault();this.classList.remove('drag-over');_pickerDrop('${escHtml(group)}',event)">`;
    html += `<div class="axis-picker-group-title" style="display:flex;justify-content:space-between;align-items:center">`;
    html += `<span>${escHtml(group)}${count}</span>`;
    html += `<span style="display:flex;gap:2px"><button class="col-btn" onclick="event.stopPropagation();_pickerCols('${escHtml(group)}',-1)">−</button><button class="col-btn" onclick="event.stopPropagation();_pickerCols('${escHtml(group)}',1)">+</button></span>`;
    html += '</div>';
    for (const item of items) html += renderItem(item, item._key);
    html += '</div>';
  }
  html += '</div>';

  picker.innerHTML = html;
  picker.style.display = 'block';
  picker._which = which;
  const search = document.getElementById('axis-search');
  if (search) setTimeout(() => search.focus(), 50);
}

function _pickerCols(groupName, delta) {
  try {
    const cols = JSON.parse(localStorage.getItem('glimpse_pickerGroupCols') || '{}');
    const cur = cols[groupName] || 1;
    cols[groupName] = Math.max(1, Math.min(6, cur + delta));
    localStorage.setItem('glimpse_pickerGroupCols', JSON.stringify(cols));
  } catch {}
  const picker = document.getElementById('axis-picker');
  if (picker) showAxisPicker(picker._which, true);
}

function _pickerDrop(targetGroup, event) {
  const srcGroup = event.dataTransfer.getData('text/plain');
  if (srcGroup === targetGroup) return;
  try {
    // Get current order from the DOM
    const groups = document.querySelectorAll('.axis-picker-group[data-group]');
    const order = Array.from(groups).map(g => g.dataset.group);
    const srcIdx = order.indexOf(srcGroup);
    const tgtIdx = order.indexOf(targetGroup);
    if (srcIdx >= 0 && tgtIdx >= 0) {
      order.splice(srcIdx, 1);
      order.splice(tgtIdx, 0, srcGroup);
      localStorage.setItem('glimpse_pickerGroupOrder', JSON.stringify(order));
    }
  } catch {}
  const picker = document.getElementById('axis-picker');
  if (picker) showAxisPicker(picker._which, true);
}

function pickAxis(which, idx) {
  if (which === 'color') {
    if (idx === -1) {
      state.scatterColorKey = 'tier';
    } else {
      const axes = state.scatter ? state.scatter.axes || [] : [];
      state.scatterColorKey = axes[idx] ? axes[idx].key : 'tier';
    }
    const label = document.getElementById('scatter-color-label');
    if (label) label.textContent = state.scatterColorKey === 'tier' ? 'Screening Tier' : state.scatterColorKey.replace('scores.', '');
  } else if (which === 'size') {
    if (idx === -1) {
      state.scatterSizeKey = '';
    } else {
      const axes = state.scatter ? state.scatter.axes || [] : [];
      state.scatterSizeKey = axes[idx] ? axes[idx].key : '';
    }
    const label = document.getElementById('scatter-size-label');
    if (label) label.textContent = state.scatterSizeKey ? state.scatterSizeKey.replace('judge_', '') : 'default';
  } else if (which === 'x') {
    state.scatterXIdx = idx;
  } else {
    state.scatterYIdx = idx;
  }
  const picker = document.getElementById('axis-picker');
  if (picker) picker.style.display = 'none';
  drawScatter();
  pushScatterState();
}

function filterAxisPicker(query) {
  const q = query.toLowerCase();
  const items = document.querySelectorAll('.axis-picker-item');
  const groups = document.querySelectorAll('.axis-picker-group');
  for (const item of items) {
    item.style.display = item.textContent.toLowerCase().includes(q) ? '' : 'none';
  }
  // Hide groups with no visible items
  for (const group of groups) {
    const visible = group.querySelectorAll('.axis-picker-item:not([style*="display: none"])');
    group.style.display = visible.length > 0 ? '' : 'none';
  }
}

function ensureDotVisible(candidateId) {
  // If scatter has this dot, ensure it's within the visible zoom window
  const canvas = document.getElementById('scatter-canvas');
  if (!canvas || !canvas._dots) return;
  const dot = canvas._dots.find(d => '' + d.c.id === '' + candidateId);
  if (!dot) return;
  // Check if dot is within current zoom bounds
  if (state.scatterZoom) {
    const z = state.scatterZoom;
    const pad = (z.xMax - z.xMin) * 0.1;
    if (dot.vx < z.xMin || dot.vx > z.xMax || dot.vy < z.yMin || dot.vy > z.yMax) {
      // Pan to center on the dot
      const rangeX = z.xMax - z.xMin;
      const rangeY = z.yMax - z.yMin;
      state.scatterZoom = {
        xMin: dot.vx - rangeX / 2, xMax: dot.vx + rangeX / 2,
        yMin: dot.vy - rangeY / 2, yMax: dot.vy + rangeY / 2,
      };
      drawScatter();
    }
  }
}

function highlightDotForCandidate(candidateId) {
  // Highlight dot in scatter + ensure visible (used by detail view navigation)
  state.scatterSelectedId = '' + candidateId;
  ensureDotVisible(candidateId);
  drawSelection();
}

function selectDot(candidateId) {
  const hadDot = !!state.scatterSelectedId;
  state.scatterSelectedId = '' + candidateId;
  // Redraw scatter so whiskers update for the newly selected candidate
  drawScatter();
  drawSelection();
  // Don't change URL when in detail view or during popstate
  if (_isPopstate || state.view === 'detail') return;
  const url = buildScatterURL(false);
  if (hadDot) {
    history.replaceState({scatter: true}, '', url);
  } else {
    history.pushState({scatter: true}, '', url);
  }
}

function deselectDot() {
  state.scatterSelectedId = null;
  drawScatter(); // redraw to clear whiskers from previously selected dot
  const overlay = document.getElementById('scatter-overlay');
  if (overlay) overlay.getContext('2d').clearRect(0, 0, overlay.width, overlay.height);
  const tooltip = document.getElementById('scatter-tooltip');
  if (tooltip) tooltip.style.display = 'none';
  if (_isPopstate || state.view === 'detail') return;
  const url = buildScatterURL(false);
  history.pushState({scatter: true}, '', url);
}

function drawSelection() {
  const canvas = document.getElementById('scatter-canvas');
  if (!canvas || !canvas._dots || !state.scatterSelectedId) return;

  const dot = canvas._dots.find(d => '' + d.c.id === state.scatterSelectedId);
  if (!dot) return;

  const dpr = window.devicePixelRatio || 1;
  let overlay = document.getElementById('scatter-overlay');
  if (!overlay) {
    overlay = document.createElement('canvas');
    overlay.id = 'scatter-overlay';
    overlay.style.cssText = 'position:absolute;pointer-events:none;';
    canvas.style.position = 'relative';
    canvas.parentElement.style.position = 'relative';
    canvas.parentElement.appendChild(overlay);
  }
  // Match canvas position exactly
  overlay.width = canvas.width;
  overlay.height = canvas.height;
  overlay.style.width = canvas.style.width;
  overlay.style.height = canvas.style.height;
  overlay.style.top = canvas.offsetTop + 'px';
  overlay.style.left = canvas.offsetLeft + 'px';

  const ctx = overlay.getContext('2d');
  ctx.clearRect(0, 0, overlay.width, overlay.height);
  ctx.save();
  ctx.scale(dpr, dpr);

  // White ring
  ctx.beginPath();
  ctx.arc(dot.x, dot.y, 8, 0, Math.PI * 2);
  ctx.strokeStyle = '#fff';
  ctx.lineWidth = 2.5;
  ctx.stroke();
  // Blue outer ring
  ctx.beginPath();
  ctx.arc(dot.x, dot.y, 12, 0, Math.PI * 2);
  ctx.strokeStyle = '#58a6ff';
  ctx.lineWidth = 1.5;
  ctx.stroke();

  ctx.restore();

  // Draw tooltip on the overlay canvas (same coordinate system as dot)
  const c = dot.c;
  const name = state.anonymize ? (c.name || '').split(/\s+/).map(w => w[0] + '***').join(' ') : (c.name || '');
  const appliedStr = c.applied_at ? new Date(c.applied_at * 1000).toLocaleDateString() : '';
  const daysAgo = c.applied_at ? Math.floor((Date.now() / 1000 - c.applied_at) / 86400) : 0;
  const score = _crewScore(c).toFixed(1);
  const statusStr = (c.app_statuses || []).join(', ');

  // Get current axis values for this candidate
  const xAxisLabel = canvas._xLabel || 'X';
  const yAxisLabel = canvas._yLabel || 'Y';
  const xVal = dot.vx !== undefined ? dot.vx.toFixed(2) : '?';
  const yVal = dot.vy !== undefined ? dot.vy.toFixed(2) : '?';
  let colorVal = '';
  let colorLabel = '';
  if (state.scatterColorKey === 'tier') {
    colorLabel = 'Tier';
    colorVal = (_crewTier(c) || 'unscored').replace('_', ' ');
  } else {
    const ck = state.scatterColorKey;
    colorLabel = ck.replace('scores.', '');
    const cv = ck.startsWith('scores.') ? (c.scores || {})[ck.replace('scores.', '')] : c[ck];
    colorVal = (cv !== undefined && cv !== null) ? Number(cv).toFixed(2) : 'n/a';
  }

  const lines = [
    name + '  #' + c.id,
    (_crewTier(c) || '').replace('_', ' ') + (statusStr ? ' · ' + statusStr : ''),
    appliedStr ? appliedStr + ' (' + daysAgo + 'd ago)' : '',
    'X: ' + xVal + ' (' + xAxisLabel + ')',
    'Y: ' + yVal + ' (' + yAxisLabel + ')',
    colorLabel + ': ' + colorVal + (c.pa_front ? ' ★ front' : ''),
  ].filter(Boolean);

  const lineH = 16;
  const pad = 10;
  const tipW = 320;
  const tipH = lines.length * lineH + pad * 2 + 20; // +20 for "View details" link

  // Position toward center of canvas
  const cW = parseInt(canvas.style.width);
  const cH = parseInt(canvas.style.height);
  let tipX = dot.x + 20;
  let tipY = dot.y - tipH / 2;
  if (dot.x > cW / 2) tipX = dot.x - tipW - 20;
  if (tipY < 4) tipY = 4;
  if (tipY + tipH > cH - 4) tipY = cH - tipH - 4;

  const octx = overlay.getContext('2d');
  octx.save();
  octx.scale(dpr, dpr);

  // Connector line
  const lineToX = tipX + (dot.x > cW / 2 ? tipW : 0);
  const lineToY = Math.max(tipY, Math.min(tipY + tipH, dot.y));
  octx.beginPath();
  octx.moveTo(dot.x, dot.y);
  octx.lineTo(lineToX, lineToY);
  octx.strokeStyle = 'rgba(255,255,255,0.5)';
  octx.lineWidth = 1.5;
  octx.setLineDash([4, 3]);
  octx.stroke();
  octx.setLineDash([]);

  // Tooltip box
  octx.fillStyle = 'rgba(22, 27, 34, 0.95)';
  octx.strokeStyle = '#30363d';
  octx.lineWidth = 1;
  octx.beginPath();
  octx.roundRect(tipX, tipY, tipW, tipH, 6);
  octx.fill();
  octx.stroke();

  // Text
  octx.font = '12px -apple-system, sans-serif';
  octx.fillStyle = '#c9d1d9';
  let textY = tipY + pad + 12;
  // First line bold
  octx.font = 'bold 12px -apple-system, sans-serif';
  octx.fillText(lines[0], tipX + pad, textY);
  textY += lineH;
  octx.font = '11px -apple-system, sans-serif';
  for (let i = 1; i < lines.length; i++) {
    // Tier line in color
    if (lines[i].includes('average') || lines[i].includes('top') || lines[i].includes('flagged')) {
      octx.fillStyle = '#58a6ff';
    } else {
      octx.fillStyle = '#8b949e';
    }
    octx.fillText(lines[i].substring(0, 40), tipX + pad, textY);
    textY += lineH;
  }
  // "View details" link
  octx.fillStyle = '#58a6ff';
  octx.font = '11px -apple-system, sans-serif';
  octx.fillText('View details →', tipX + pad, textY);

  octx.restore();

  // Store full tooltip bounds for click detection (click anywhere on tooltip)
  canvas._tooltipLink = {
    x: tipX, y: tipY, w: tipW, h: tipH,
    candidateId: c.id,
  };

  // Hide DOM tooltip
  const domTooltip = document.getElementById('scatter-tooltip');
  if (domTooltip) domTooltip.style.display = 'none';
}

// --- Find in graph ---

function findInGraph(candidateId) {
  const container = document.getElementById('scatter-container');
  if (container) container.scrollIntoView({behavior: 'smooth', block: 'start'});
  selectDot(candidateId);
}

// --- Zoom & Pan ---

function _ensureZoom() {
  if (!state.scatterZoom) {
    const canvas = document.getElementById('scatter-canvas');
    if (canvas && canvas._origBounds) {
      const ob = canvas._origBounds;
      state.scatterZoom = {
        xMin: ob.xMin, xMax: ob.xMax,
        yMin: ob.yMin, yMax: ob.yMax,
      };
    }
  }
}

function _clampZoom() {
  // Hard clamp: zoom window never exceeds original data bounds
  const canvas = document.getElementById('scatter-canvas');
  if (!state.scatterZoom || !canvas || !canvas._origBounds) return;
  const z = state.scatterZoom;
  const ob = canvas._origBounds;
  // Don't allow zooming out past original range
  if (z.xMax - z.xMin > ob.xMax - ob.xMin) { z.xMin = ob.xMin; z.xMax = ob.xMax; }
  if (z.yMax - z.yMin > ob.yMax - ob.yMin) { z.yMin = ob.yMin; z.yMax = ob.yMax; }
  // Don't allow panning past edges
  if (z.xMin < ob.xMin) { z.xMax += ob.xMin - z.xMin; z.xMin = ob.xMin; }
  if (z.xMax > ob.xMax) { z.xMin -= z.xMax - ob.xMax; z.xMax = ob.xMax; }
  if (z.yMin < ob.yMin) { z.yMax += ob.yMin - z.yMin; z.yMin = ob.yMin; }
  if (z.yMax > ob.yMax) { z.yMin -= z.yMax - ob.yMax; z.yMax = ob.yMax; }
  // Final safety: clamp to absolute bounds
  z.xMin = Math.max(z.xMin, ob.xMin);
  z.xMax = Math.min(z.xMax, ob.xMax);
  z.yMin = Math.max(z.yMin, ob.yMin);
  z.yMax = Math.min(z.yMax, ob.yMax);
}

function zoomAxis(axis, direction) {
  _ensureZoom();
  if (!state.scatterZoom) return;
  const z = state.scatterZoom;
  const factor = direction > 0 ? 0.3 : -0.2; // zoom in shrinks range, zoom out expands
  if (axis === 'x') {
    const range = z.xMax - z.xMin;
    const mid = (z.xMin + z.xMax) / 2;
    z.xMin = mid - range * (0.5 - factor / 2);
    z.xMax = mid + range * (0.5 - factor / 2);
  } else {
    const range = z.yMax - z.yMin;
    const mid = (z.yMin + z.yMax) / 2;
    z.yMin = mid - range * (0.5 - factor / 2);
    z.yMax = mid + range * (0.5 - factor / 2);
  }
  drawScatter();
  if (state.scatterSelectedId) drawSelection();
}

function resetZoom() {
  state.scatterZoom = null;
  drawScatter();
  if (state.scatterSelectedId) drawSelection();
}

function zoomToFit() {
  // Auto-zoom to fit currently visible dots
  if (!state.scatter) { state.scatterZoom = null; return; }
  const axes = state.scatter.axes || [];
  const xAxis = axes[state.scatterXIdx] || axes[0];
  const yAxis = axes[state.scatterYIdx] || axes[1] || axes[0];
  let candidates = state.scatter.candidates || [];
  if (state.recentOnly) {
    const cutoff = Math.floor(Date.now() / 1000) - 90 * 86400;
    candidates = candidates.filter(c => c.applied_at && c.applied_at > cutoff);
  }
  if (!state.includeInterns) candidates = candidates.filter(c => !(c.tags || []).includes('intern'));
  if (state.skipRejected) candidates = candidates.filter(c => !(c.app_statuses || []).includes('rejected'));
  if (state.scatterFilter) candidates = candidates.filter(c => state.scatterFilter.has('' + c.id));
  if (state.filters.job_category && state.filters.job_category.length) {
    candidates = candidates.filter(c => (c.job_categories || []).some(jc => state.filters.job_category.includes(jc)));
  }

  if (candidates.length > 0) {
    const xs = candidates.map(c => getScatterVal(c, xAxis.key));
    const ys = candidates.map(c => getScatterVal(c, yAxis.key));
    const xMinV = Math.min(...xs), xMaxV = Math.max(...xs);
    const yMinV = Math.min(...ys), yMaxV = Math.max(...ys);
    const xPad = (xMaxV - xMinV) * 0.08 || 0.5;
    const yPad = (yMaxV - yMinV) * 0.08 || 0.5;
    state.scatterZoom = {
      xMin: xMinV - xPad, xMax: xMaxV + xPad,
      yMin: yMinV - yPad, yMax: yMaxV + yPad,
    };
  } else {
    state.scatterZoom = null;
  }
}

function resetScatter() {
  state.scatterSelectedId = null;
  const overlay = document.getElementById('scatter-overlay');
  if (overlay) overlay.getContext('2d').clearRect(0, 0, overlay.width, overlay.height);
  const tooltip = document.getElementById('scatter-tooltip');
  if (tooltip) tooltip.style.display = 'none';
  zoomToFit();
  fetchCandidates().then(() => { render(); drawScatter(); });
  pushScatterState();
}

// --- URL State ---

function _axisKeyByIdx(idx) {
  if (!state.scatter || !state.scatter.axes) return '';
  return state.scatter.axes[idx] ? state.scatter.axes[idx].key : '';
}

function _axisIdxByKey(key) {
  if (!state.scatter || !state.scatter.axes) return -1;
  return state.scatter.axes.findIndex(a => a.key === key);
}

function buildScatterURL(includeZoom) {
  const params = new URLSearchParams();
  const xKey = _axisKeyByIdx(state.scatterXIdx);
  const yKey = _axisKeyByIdx(state.scatterYIdx);
  if (xKey) params.set('x', xKey);
  if (yKey) params.set('y', yKey);
  if (state.scatterColorKey && state.scatterColorKey !== 'tier') {
    params.set('color', state.scatterColorKey);
  }
  if (state.crew) params.set('crew', state.crew);
  if (state.filters.job_category && state.filters.job_category.length) params.set('cat', state.filters.job_category.join(','));
  if (state.filters.color && state.filters.color.length) params.set('cfilter', state.filters.color.join(','));
  if (state.filters.status && state.filters.status.length) params.set('status', state.filters.status.join(','));
  if (state.scatterFilter && state.scatterFilter.size > 0 && state.scatterFilter.size <= 50) {
    params.set('sel', [...state.scatterFilter].join(','));
  }
  if (state.scatterSelectedId) params.set('dot', state.scatterSelectedId);
  if (demo) {
    params.set('interns', state.includeInterns ? '1' : '0');
    params.set('skiprej', state.skipRejected ? '1' : '0');
    params.set('recent', state.recentOnly ? '1' : '0');
    params.set('anon', state.anonymize ? '1' : '0');
  } else if (!state.includeInterns) params.set('interns', '0');
  if (state.skipRejected) params.set('skiprej', '1');
  if (state.recentOnly) params.set('recent', '1');
  if (state.sortBy && state.sortBy !== 'applied_at:desc') params.set('sort', state.sortBy);
  if (state.anonymize) params.set('anon', '1');

  if (includeZoom && state.scatterZoom) {
    const z = state.scatterZoom;
    params.set('zx', `${z.xMin.toFixed(3)},${z.xMax.toFixed(3)}`);
    params.set('zy', `${z.yMin.toFixed(3)},${z.yMax.toFixed(3)}`);
  }

  const qs = params.toString();
  return viewURL(qs ? `/?${qs}` : '/');
}
let _isPopstate = false;
function pushScatterState() {
  if (_isPopstate) return;
  const url = buildScatterURL(false);
  if (url !== viewURL(currentView())) {
    history.pushState({scatter: true}, '', url);
  }
}

function restoreFromURL() {
  const params = new URLSearchParams(currentView().split('?')[1] || '');
  let changed = false;
  if (demo) {
    state.includeInterns = false;
    state.skipRejected = true;
    state.recentOnly = state.anonymize = false;
    state.sortBy = 'applied_at:desc';
    params.delete('crew');
    if (!/^(eval_score|full_name|applied_at):(asc|desc)$/.test(params.get('sort'))) params.delete('sort');
    if (!/^[a-zA-Z0-9:._-]+$/.test(params.get('color'))) params.delete('color');
    if (!/^\d+$/.test(params.get('dot'))) params.delete('dot');
  }

  if (params.has('crew')) { state.crew = params.get('crew'); changed = true; }
  if (params.has('cat')) { state.filters.job_category = params.get('cat').split(',').filter(Boolean); changed = true; }
  else { delete state.filters.job_category; }
  if (params.has('cfilter')) { state.filters.color = params.get('cfilter').split(',').filter(Boolean); changed = true; }
  else { delete state.filters.color; }
  if (params.has('status')) { state.filters.status = params.get('status').split(',').filter(Boolean); changed = true; }
  else { delete state.filters.status; }
  if (params.has('interns')) { state.includeInterns = params.get('interns') !== '0'; changed = true; }
  if (params.has('skiprej')) { state.skipRejected = params.get('skiprej') === '1'; changed = true; }
  if (params.has('recent')) { state.recentOnly = params.get('recent') === '1'; changed = true; }
  if (params.has('anon')) { state.anonymize = params.get('anon') === '1'; changed = true; }
  if (params.has('sort')) { state.sortBy = params.get('sort'); changed = true; }
  if (demo) {
    document.getElementById('recent-only').checked = state.recentOnly;
    document.getElementById('skip-rejected').checked = state.skipRejected;
    document.getElementById('include-interns').checked = state.includeInterns;
    document.getElementById('anonymize').checked = state.anonymize;
  }
  if (params.has('color')) { state.scatterColorKey = params.get('color'); changed = true; }
  else { state.scatterColorKey = 'tier'; }
  if (params.has('dot')) { state.scatterSelectedId = params.get('dot'); changed = true; }
  else { state.scatterSelectedId = null; }
  if (params.has('sel')) {
    state.scatterFilter = new Set(params.get('sel').split(',').filter(Boolean));
    changed = true;
  } else { state.scatterFilter = null; }

  // Axis and zoom restoration deferred until scatter data loads.
  // Only overwrite the defaults from state.js if URL params exist.
  if (params.has('x')) state._pendingAxisX = params.get('x');
  if (params.has('y')) state._pendingAxisY = params.get('y');
  if (params.has('zx')) state._pendingZoomX = params.get('zx');
  if (params.has('zy')) state._pendingZoomY = params.get('zy');

  return changed;
}

function applyPendingAxes() {
  if (state._pendingAxisX) {
    const idx = _axisIdxByKey(state._pendingAxisX);
    if (idx >= 0) state.scatterXIdx = idx;
    state._pendingAxisX = null;
  }
  if (state._pendingAxisY) {
    const idx = _axisIdxByKey(state._pendingAxisY);
    if (idx >= 0) state.scatterYIdx = idx;
    state._pendingAxisY = null;
  }
  // Heal degenerate state: x == y is meaningless. Reset both to defaults.
  if (state.scatterXIdx === state.scatterYIdx && state.scatter?.axes?.length > 1) {
    const ax = state.scatter.axes;
    const xd = ax.findIndex(a => a.key === 'application_age');
    const yd = ax.findIndex(a => a.key === 'prescreen_score');
    if (xd >= 0) state.scatterXIdx = xd;
    if (yd >= 0 && yd !== state.scatterXIdx) state.scatterYIdx = yd;
    else state.scatterYIdx = (state.scatterXIdx + 1) % ax.length;
  }
  if (state._pendingZoomX && state._pendingZoomY) {
    const xp = state._pendingZoomX.split(',').map(Number);
    const yp = state._pendingZoomY.split(',').map(Number);
    if (xp.length === 2 && yp.length === 2 && [...xp, ...yp].every(Number.isFinite) && xp[0] < xp[1] && yp[0] < yp[1]) {
      state.scatterZoom = {xMin: xp[0], xMax: xp[1], yMin: yp[0], yMax: yp[1]};
    }
    state._pendingZoomX = null;
    state._pendingZoomY = null;
  }
}

function shareScatterURL() {
  const url = new URL(buildScatterURL(true), window.location.href).href;
  navigator.clipboard?.writeText(url).catch(() => {});
  const toast = document.getElementById('scatter-share-toast');
  const urlInput = document.getElementById('scatter-share-url');
  if (toast && urlInput) {
    urlInput.value = url;
    toast.style.display = 'block';
    urlInput.select();
    setTimeout(() => { toast.style.display = 'none'; }, 5000);
  }
}
