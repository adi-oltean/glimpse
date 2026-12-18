/** Utility functions: formatting, escaping, anonymization. */

// Reputation lookup (0=default, 1=notable, 2=strong, 3=elite)
function _repTier(name, type) {
  if (!state.reputation) return 0;
  const map = type === 'school' ? state.reputation.universities : state.reputation.companies;
  if (!map) return 0;
  // Exact match first
  if (map[name]) return map[name];
  // Word-boundary match: reputation key must appear as complete words in name
  const nl = name.toLowerCase();
  for (const [k, v] of Object.entries(map)) {
    const kl = k.toLowerCase();
    // Only match if key is 4+ chars (avoid "MIT" matching "Mittal")
    if (kl.length < 4) {
      // Short keys: exact match only (already checked above)
      continue;
    }
    if (nl.includes(kl)) return v;
  }
  return 0;
}

function _repStyle(name, type) {
  const tier = _repTier(name, type);
  // Green brightness: tier 0=dim, 1=medium, 2=bright, 3=vivid
  const colors = ['#1a3a25', '#1f4d2e', '#2a6b3a', '#35a04d'];
  const textColors = ['#4a8a5a', '#5cb86c', '#6dd67c', '#90ee90'];
  return `background:${colors[tier]};color:${textColors[tier]}`;
}

function _crewScore(c) {
  return c.eval_score || c.screen_score || c.prescreen_score || 0;
}
function _crewTier(c) {
  return c.eval_tier || c.screen_tier || c.prescreen_tier || '';
}

function _tierColor(tier) {
  return tierColorCss(tier);  // from colors.js
}

function fmtTime(iso) {
  if (!iso) return '';
  try {
    const d = new Date(iso);
    return d.toLocaleDateString() + ' ' + d.toLocaleTimeString([], {hour:'2-digit', minute:'2-digit'});
  } catch { return iso; }
}

function fmtModel(m) {
  if (!m) return '?';
  return m.replace('claude-', '').replace('-20250514', '').replace('-4-', '4-');
}

function _inlineInput(label) {
  return new Promise(resolve => {
    const nav = document.getElementById('detail-nav') || document.getElementById('main');
    if (!nav) { resolve(null); return; }
    const bar = document.createElement('div');
    bar.style.cssText = 'background:var(--bg2);border:1px solid var(--border);border-radius:6px;padding:8px 12px;margin-top:6px;font-size:12px';
    bar.innerHTML = `<div style="margin-bottom:4px;color:var(--text2)">${label}</div>
      <textarea id="_inline-input" style="width:100%;min-height:60px;background:var(--bg);color:var(--text);border:1px solid var(--border);border-radius:4px;padding:6px;font-size:12px;font-family:inherit;resize:vertical" autofocus></textarea>
      <div style="display:flex;gap:6px;margin-top:4px;justify-content:flex-end">
        <button id="_input-cancel" style="padding:3px 12px;background:var(--bg3);color:var(--text);border:1px solid var(--border);border-radius:4px;cursor:pointer;font-size:12px">Cancel</button>
        <button id="_input-ok" style="padding:3px 12px;background:var(--accent);color:#fff;border:none;border-radius:4px;cursor:pointer;font-size:12px">Submit</button>
      </div>`;
    nav.appendChild(bar);
    const ta = bar.querySelector('#_inline-input');
    ta.focus();
    const submit = () => { const val = ta.value.trim(); bar.remove(); resolve(val || null); };
    bar.querySelector('#_input-ok').onclick = submit;
    bar.querySelector('#_input-cancel').onclick = () => { bar.remove(); resolve(null); };
    ta.addEventListener('keydown', (e) => {
      if (e.key === 'Escape') { bar.remove(); resolve(null); }
      if (e.key === 'Enter' && e.ctrlKey) submit();
    });
  });
}

function _inlineSuccess(message) {
  // Use a fixed toast container that survives render()
  let container = document.getElementById('toast-container');
  if (!container) {
    container = document.createElement('div');
    container.id = 'toast-container';
    container.style.cssText = 'position:fixed;top:50px;right:20px;z-index:1000;display:flex;flex-direction:column;gap:4px';
    document.body.appendChild(container);
  }
  const bar = document.createElement('div');
  bar.style.cssText = 'background:rgba(13,17,23,0.95);border:1px solid var(--green);border-radius:6px;padding:6px 12px;font-size:11px;color:var(--green);box-shadow:0 4px 12px rgba(0,0,0,0.3)';
  bar.textContent = message;
  container.appendChild(bar);
  setTimeout(() => { if (bar.parentNode) bar.remove(); }, 3000);
}

function _inlineError(message) {
  let container = document.getElementById('toast-container');
  if (!container) {
    container = document.createElement('div');
    container.id = 'toast-container';
    container.style.cssText = 'position:fixed;top:50px;right:20px;z-index:1000;display:flex;flex-direction:column;gap:4px';
    document.body.appendChild(container);
  }
  const bar = document.createElement('div');
  bar.style.cssText = 'background:rgba(13,17,23,0.95);border:1px solid var(--red);border-radius:6px;padding:6px 12px;font-size:11px;color:var(--red);user-select:text;max-width:400px;box-shadow:0 4px 12px rgba(0,0,0,0.3)';
  bar.innerHTML = `<div style="display:flex;justify-content:space-between;align-items:center;gap:8px"><span style="flex:1;user-select:text;word-break:break-all">${message}</span><span onclick="this.parentElement.parentElement.remove()" style="color:var(--text2);font-size:14px;cursor:pointer;padding:0 4px;flex-shrink:0">✕</span></div>`;
  container.appendChild(bar);
}

function _inlineConfirm(message) {
  return new Promise(resolve => {
    const nav = document.getElementById('detail-nav');
    if (!nav) { resolve(false); return; }
    const bar = document.createElement('div');
    bar.style.cssText = 'background:var(--bg2);border:1px solid var(--border);border-radius:6px;padding:6px 12px;margin-top:6px;display:flex;align-items:center;justify-content:space-between;font-size:12px';
    bar.innerHTML = `<span>${message}</span><div style="display:flex;gap:6px"><button id="_confirm-yes" style="padding:3px 12px;background:var(--red);color:#fff;border:none;border-radius:4px;cursor:pointer;font-size:12px">Yes</button><button id="_confirm-no" style="padding:3px 12px;background:var(--bg3);color:var(--text);border:1px solid var(--border);border-radius:4px;cursor:pointer;font-size:12px">No</button></div>`;
    nav.appendChild(bar);
    const yesBtn = bar.querySelector('#_confirm-yes');
    yesBtn.onclick = () => { bar.remove(); resolve(true); };
    bar.querySelector('#_confirm-no').onclick = () => { bar.remove(); resolve(false); };
    yesBtn.focus();
    // Enter = yes, Escape = no
    const keyHandler = (e) => {
      if (e.key === 'Enter') { document.removeEventListener('keydown', keyHandler); bar.remove(); resolve(true); }
      if (e.key === 'Escape') { document.removeEventListener('keydown', keyHandler); bar.remove(); resolve(false); }
    };
    document.addEventListener('keydown', keyHandler);
  });
}

function anonName(name) {
  if (!state.anonymize || !name) return escHtml(name);
  return name.split(/\s+/).map(w => w[0] + '***').join(' ');
}

function anonEmail(email) {
  if (!state.anonymize || !email) return escHtml(email);
  const at = email.indexOf('@');
  if (at < 0) return '***';
  return email[0] + '***@***';
}

function escHtml(s) {
  if (!s) return '';
  return s.replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');
}
