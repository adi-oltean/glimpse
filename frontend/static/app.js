/** App init: keyboard shortcuts, URL routing, startup. */

// Radar tooltip on hover
document.addEventListener('mousemove', function(e) {
  const canvas = document.getElementById('radar-chart');
  if (!canvas || !canvas._radarDots) return;
  const rect = canvas.getBoundingClientRect();
  const mx = e.clientX - rect.left;
  const my = e.clientY - rect.top;
  // Check if near a dot
  for (const d of canvas._radarDots) {
    if (Math.sqrt((d.x - mx) ** 2 + (d.y - my) ** 2) < 10) {
      canvas.title = `${d.name}: ${d.score.toFixed(1)}`;
      canvas.style.cursor = 'pointer';
      return;
    }
  }
  canvas.title = '';
  canvas.style.cursor = 'default';
});

// Keyboard shortcuts for detail view
document.addEventListener('keydown', function(e) {
  if (state.view !== 'detail' || !state.selectedId) return;
  // Don't trigger when typing in inputs or when confirm/input dialog is active
  if (e.target.tagName === 'INPUT' || e.target.tagName === 'TEXTAREA') return;
  if (e.target.tagName === 'BUTTON' && e.target.id?.startsWith('_confirm')) return;
  if (document.getElementById('_confirm-yes') || document.getElementById('_inline-input')) return;

  if (e.key === 'ArrowLeft') { e.preventDefault(); navigateCandidate(-1); }
  else if (e.key === 'ArrowRight') { e.preventDefault(); navigateCandidate(1); }
  else if (document.body.dataset.demo) return;
  else if (e.key === 'r') { rejectCandidate(state.selectedId); }
  else if (e.key === 'u') { unrejectCandidate(state.selectedId); }
  else if (e.key === 'a') { advanceCandidate(state.selectedId); }
});

// Search history (localStorage)


// Dismiss autocomplete on click outside
document.addEventListener('click', function(e) {
  const ac = document.getElementById('search-autocomplete');
  if (!ac || ac.style.display === 'none') return;
  if (ac.contains(e.target)) return;
  const input = document.getElementById('search-input');
  if (input && input.contains(e.target)) return;
  ac.style.display = 'none';
});


// Hover: show name label near cursor on overlay canvas
document.addEventListener('mousemove', function(e) {
  const canvas = document.getElementById('scatter-canvas');
  if (!canvas || !canvas._dots) return;
  // Don't override selection tooltip
  if (state.scatterSelectedId) return;

  const rect = canvas.getBoundingClientRect();
  const mx = e.clientX - rect.left;
  const my = e.clientY - rect.top;

  let closest = null;
  let minDist = 15;
  for (const d of canvas._dots) {
    const dx = d.x - mx;
    const dy = d.y - my;
    const dist = Math.sqrt(dx*dx + dy*dy);
    if (dist < minDist) { minDist = dist; closest = d; }
  }

  // Draw hover label on overlay
  const dpr = window.devicePixelRatio || 1;
  let overlay = document.getElementById('scatter-overlay');
  if (!overlay) return;
  const ctx = overlay.getContext('2d');
  ctx.clearRect(0, 0, overlay.width, overlay.height);

  if (closest) {
    ctx.save();
    ctx.scale(dpr, dpr);
    const rawName = closest.c.name || '#' + closest.c.id;
    const label = (state.anonymize ? rawName.split(/\s+/).map(w => w[0] + '***').join(' ') : rawName).substring(0, 30);
    ctx.font = '11px -apple-system, sans-serif';
    const tw = ctx.measureText(label).width + 12;
    let lx = closest.x + 10;
    if (lx + tw > parseInt(canvas.style.width) - 4) lx = closest.x - tw - 10;
    const ly = closest.y - 12;
    ctx.fillStyle = 'rgba(22,27,34,0.9)';
    ctx.beginPath();
    ctx.roundRect(lx, ly - 10, tw, 16, 3);
    ctx.fill();
    ctx.fillStyle = '#c9d1d9';
    ctx.fillText(label, lx + 6, ly + 2);
    ctx.restore();
    canvas.style.cursor = 'pointer';
  } else {
    canvas.style.cursor = 'crosshair';
  }
});

// Dismiss picker on click outside
document.addEventListener('click', function(e) {
  const picker = document.getElementById('axis-picker');
  if (!picker || picker.style.display === 'none') return;
  if (picker.contains(e.target)) return;
  if (e.target.classList.contains('scatter-label-click')) return;
  picker.style.display = 'none';
});

// Click on scatter: select dot (persistent highlight + tooltip)
document.addEventListener('click', function(e) {
  const canvas = document.getElementById('scatter-canvas');
  const overlay = document.getElementById('scatter-overlay');
  if (!canvas || (e.target !== canvas && e.target !== overlay) || !canvas._dots) return;

  const rect = canvas.getBoundingClientRect();
  const mx = e.clientX - rect.left;
  const my = e.clientY - rect.top;

  // Check if clicked on "View details" link in canvas tooltip
  if (canvas._tooltipLink) {
    const t = canvas._tooltipLink;
    if (mx >= t.x && mx <= t.x + t.w && my >= t.y && my <= t.y + t.h) {
      showDetail(t.candidateId);
      return;
    }
  }

  for (const d of canvas._dots) {
    const dx = d.x - mx;
    const dy = d.y - my;
    if (Math.sqrt(dx*dx + dy*dy) < 12) {
      selectDot(d.c.id);
      return;
    }
  }
  // Click on empty area: deselect
  deselectDot();
});

// Drag: normal=pan, shift=rectangle zoom
let _drag = null;

document.addEventListener('mousedown', function(e) {
  const canvas = document.getElementById('scatter-canvas');
  if (!canvas || e.target !== canvas) return;
  const rect = canvas.getBoundingClientRect();
  const mx = e.clientX - rect.left;
  const my = e.clientY - rect.top;

  // Don't start drag if clicking a dot
  for (const d of (canvas._dots || [])) {
    if (Math.sqrt((d.x - mx) ** 2 + (d.y - my) ** 2) < 12) return;
  }

  _drag = {startX: mx, startY: my, shift: e.shiftKey, lastX: mx, lastY: my};
  e.preventDefault();
});

document.addEventListener('mousemove', function(e) {
  if (!_drag) return;
  const canvas = document.getElementById('scatter-canvas');
  if (!canvas) return;
  const rect = canvas.getBoundingClientRect();
  const mx = e.clientX - rect.left;
  const my = e.clientY - rect.top;

  if (_drag.shift) {
    // Shift+drag: draw selection rectangle
    const dpr = window.devicePixelRatio || 1;
    let overlay = document.getElementById('scatter-overlay');
    if (!overlay) {
      overlay = document.createElement('canvas');
      overlay.id = 'scatter-overlay';
      overlay.style.cssText = 'position:absolute;pointer-events:none;';
      canvas.parentElement.style.position = 'relative';
      canvas.parentElement.appendChild(overlay);
      overlay.width = canvas.width;
      overlay.height = canvas.height;
      overlay.style.width = canvas.style.width;
      overlay.style.height = canvas.style.height;
      overlay.style.top = canvas.offsetTop + 'px';
      overlay.style.left = canvas.offsetLeft + 'px';
    }
    const ctx = overlay.getContext('2d');
    ctx.clearRect(0, 0, overlay.width, overlay.height);
    ctx.save(); ctx.scale(dpr, dpr);
    const x = Math.min(_drag.startX, mx);
    const y = Math.min(_drag.startY, my);
    const w = Math.abs(mx - _drag.startX);
    const h = Math.abs(my - _drag.startY);
    ctx.fillStyle = 'rgba(88, 166, 255, 0.15)';
    ctx.strokeStyle = 'rgba(88, 166, 255, 0.6)';
    ctx.lineWidth = 1;
    ctx.fillRect(x, y, w, h);
    ctx.strokeRect(x, y, w, h);
    ctx.restore();
  } else {
    // Normal drag: pan
    _ensureZoom();
    if (!state.scatterZoom || !canvas._fromPixel) return;
    const dx = mx - _drag.lastX;
    const dy = my - _drag.lastY;
    const z = state.scatterZoom;
    const ob = canvas._origBounds;
    const xRange = z.xMax - z.xMin;
    const yRange = z.yMax - z.yMin;
    const cw = parseInt(canvas.style.width);
    const ch = parseInt(canvas.style.height);
    let panX = dx / cw * xRange;
    let panY = dy / ch * yRange;
    // Clamp pan to original bounds
    if (ob) {
      // Block pan if fully zoomed out (no room to move)
      const xZoomed = (z.xMax - z.xMin) < (ob.xMax - ob.xMin) * 0.99;
      const yZoomed = (z.yMax - z.yMin) < (ob.yMax - ob.yMin) * 0.99;
      if (!xZoomed) panX = 0;
      if (!yZoomed) panY = 0;
      // Clamp pan to stay within original bounds
      if (z.xMin - panX < ob.xMin) panX = z.xMin - ob.xMin;
      if (z.xMax - panX > ob.xMax) panX = z.xMax - ob.xMax;
      if (z.yMin + panY < ob.yMin) panY = -(ob.yMin - z.yMin);
      if (z.yMax + panY > ob.yMax) panY = -(z.yMax - ob.yMax);
    }
    z.xMin -= panX;
    z.xMax -= panX;
    z.yMin += panY;
    z.yMax += panY;
    _drag.lastX = mx;
    _drag.lastY = my;
    drawScatter();
    if (state.scatterSelectedId) drawSelection();
  }
});

document.addEventListener('mouseup', function(e) {
  if (!_drag) return;
  const canvas = document.getElementById('scatter-canvas');

  if (_drag.shift && canvas && canvas._dots) {
    // Shift+drag: select candidates inside rectangle → filter list
    const rect = canvas.getBoundingClientRect();
    const mx = e.clientX - rect.left;
    const my = e.clientY - rect.top;
    const w = Math.abs(mx - _drag.startX);
    const h = Math.abs(my - _drag.startY);
    if (w > 10 && h > 10) {
      const x1 = Math.min(_drag.startX, mx), y1 = Math.min(_drag.startY, my);
      const x2 = Math.max(_drag.startX, mx), y2 = Math.max(_drag.startY, my);
      // Find dots inside the rectangle
      const selectedIds = [];
      for (const d of canvas._dots) {
        if (d.x >= x1 && d.x <= x2 && d.y >= y1 && d.y <= y2) {
          selectedIds.push('' + d.c.id);
        }
      }
      if (selectedIds.length > 0) {
        state.scatterFilter = new Set(selectedIds);
        state.page = 1;
        zoomToFit();
        fetchCandidates().then(() => { render(); drawScatter(); });
        pushScatterState();
      }
    } else {
      // Small drag or click: clear filter
      if (state.scatterFilter) {
        state.scatterFilter = null;
        zoomToFit();
        fetchCandidates().then(() => { render(); drawScatter(); });
        pushScatterState();
      }
    }
  }

  // Clear overlay
  const overlay = document.getElementById('scatter-overlay');
  if (overlay) overlay.getContext('2d').clearRect(0, 0, overlay.width, overlay.height);
  _drag = null;
});

// Wheel: zoom in/out centered on cursor
document.addEventListener('wheel', function(e) {
  const canvas = document.getElementById('scatter-canvas');
  if (!canvas || !canvas.contains(e.target)) return;
  if (!canvas._fromPixel) return;
  e.preventDefault();

  _ensureZoom();
  if (!state.scatterZoom) return;

  const rect = canvas.getBoundingClientRect();
  const mx = e.clientX - rect.left;
  const my = e.clientY - rect.top;

  // If a dot is selected, zoom centered on it instead of cursor
  let cursor;
  if (state.scatterSelectedId && canvas._dots) {
    const dot = canvas._dots.find(d => '' + d.c.id === state.scatterSelectedId);
    if (dot) {
      cursor = {x: dot.vx, y: dot.vy};
    }
  }
  if (!cursor) cursor = canvas._fromPixel(mx, my);

  const zoomingOut = e.deltaY > 0;
  // Zoom speed scales with scroll intensity (gentle by default, accelerates with fast scrolling)
  const intensity = Math.min(Math.abs(e.deltaY) / 100, 5); // 1 = normal, up to 5x
  const baseZoom = 0.02 * intensity;
  const factor = zoomingOut ? 1 + baseZoom : 1 - baseZoom;
  const z = state.scatterZoom;
  const ob = canvas._origBounds;

  // Detect if cursor is on an axis (margin area)
  const cw = parseInt(canvas.style.width);
  const ch = parseInt(canvas.style.height);
  const onYAxis = mx < 60;           // left margin
  const onXAxis = my > ch - 45;      // bottom margin
  const onAxis = onYAxis || onXAxis;

  // Compute proposed zoom — only zoom the axis the cursor is on
  let nxMin = z.xMin, nxMax = z.xMax, nyMin = z.yMin, nyMax = z.yMax;
  if (!onYAxis) {  // zoom X unless cursor is on Y axis
    nxMin = cursor.x - (cursor.x - z.xMin) * factor;
    nxMax = cursor.x + (z.xMax - cursor.x) * factor;
  }
  if (!onXAxis) {  // zoom Y unless cursor is on X axis
    nyMin = cursor.y - (cursor.y - z.yMin) * factor;
    nyMax = cursor.y + (z.yMax - cursor.y) * factor;
  }

  // Clamp: don't zoom out beyond original bounds
  if (ob) {
    if (nxMin < ob.xMin && nxMax > ob.xMax) { nxMin = ob.xMin; nxMax = ob.xMax; }
    if (nyMin < ob.yMin && nyMax > ob.yMax) { nyMin = ob.yMin; nyMax = ob.yMax; }
  }
  z.xMin = nxMin; z.xMax = nxMax;
  z.yMin = nyMin; z.yMax = nyMax;

  drawScatter();
  if (state.scatterSelectedId) drawSelection();
}, {passive: false});


// Dismiss share toast on click outside
document.addEventListener('click', function(e) {
  const toast = document.getElementById('scatter-share-toast');
  if (!toast || toast.style.display === 'none') return;
  if (toast.contains(e.target)) return;
  if (e.target.textContent === 'Share') return;
  toast.style.display = 'none';
});

// --- Init ---
document.addEventListener('DOMContentLoaded', async () => {
  if (demo) {
    try {
      await demo.init();
    } catch (error) {
      console.error(error);
      document.getElementById('main').textContent =
        'Cannot open the embedded demo. Try a current browser with gzip decompression support.';
      return;
    }
  }
  // Load available crews
  apiFetch(`${API}/agent-crews`).then(r => r.json()).then(data => {
    state.crews = (data.sets || []).filter(s => !s.archived);
    if (state.crews.length && !state.crews.find(c => c.name === state.crew)) {
      state.crew = state.crews[0].name;
    }
    render();
  }).catch(() => {});

  fetchFacets();

  // Load reputation data for tag shading
  apiFetch(`${API}/reputation`).then(r => r.json()).then(data => {
    state.reputation = data;
  }).catch(() => {});

  // Restore state from URL params (before routing)
  restoreFromURL();
  document.getElementById('recent-only').checked = state.recentOnly;


  // Route based on URL
  const match = candidateRoute();
  if (match) {
    showDetail(match[1], false);
  } else {
    fetchCandidates();
    if (state.showScatter) fetchScatterData();
  }
});

window.addEventListener('popstate', () => {
  _isPopstate = true;
  try {
    const match = candidateRoute();
    if (match) {
      showDetail(match[1], false).finally(() => { _isPopstate = false; });
    } else {
      state.view = 'list';
      state.detail = null;
      restoreFromURL();
      if (demo) fetchFacets();
      // Clear tooltip/overlay when going back to no-dot state
      if (!state.scatterSelectedId) {
        const overlay = document.getElementById('scatter-overlay');
        if (overlay) overlay.getContext('2d').clearRect(0, 0, overlay.width, overlay.height);
        const tooltip = document.getElementById('scatter-tooltip');
        if (tooltip) tooltip.style.display = 'none';
      }
      fetchCandidates().then(() => {
        render();
        if (state.scatter) {
          applyPendingAxes();
          drawScatter();
          if (state.scatterSelectedId) drawSelection();
        }
      }).finally(() => { _isPopstate = false; });
    }
  } catch (e) {
    _isPopstate = false;
  }
});
