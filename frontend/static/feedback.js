/** User feedback: annotations, preferences, reject/advance. */

async function rejectCandidate(candidateId) {
  if (!await _inlineConfirm('Reject in Greenhouse?')) return;
  try {
    const resp = await apiFetch(`${API}/candidates/${candidateId}/reject`, {method: 'POST'});
    if (resp.ok) {
      _inlineSuccess('Rejected in Greenhouse');
      // Update local state immediately (don't wait for GH sync)
      if (state.detail && state.detail.applications) {
        for (const a of state.detail.applications) {
          a.status = 'rejected';
        }
      }
      // Re-render nav bar (Reject → Unreject button)
      const navEl = document.getElementById('detail-nav');
      if (navEl && state.detail) {
        const html = renderDetail(state.detail);
        const temp = document.createElement('div');
        temp.innerHTML = html;
        const newNav = temp.querySelector('#detail-nav');
        if (newNav) navEl.innerHTML = newNav.innerHTML;
      }
    } else {
      const err = await resp.json();
      _inlineError('Reject failed: ' + (err.detail || resp.status));
    }
  } catch (e) {
    _inlineError('Reject failed: ' + e.message);
  }
}

async function unrejectCandidate(candidateId) {
  if (!await _inlineConfirm('Unreject in Greenhouse?')) return;
  try {
    const resp = await apiFetch(`${API}/candidates/${candidateId}/unreject`, {method: 'POST'});
    if (resp.ok) {
      _inlineSuccess('Unrejected in Greenhouse');
      if (state.detail && state.detail.applications) {
        for (const a of state.detail.applications) {
          a.status = 'in_process';
        }
      }
      const navEl = document.getElementById('detail-nav');
      if (navEl && state.detail) {
        const html = renderDetail(state.detail);
        const temp = document.createElement('div');
        temp.innerHTML = html;
        const newNav = temp.querySelector('#detail-nav');
        if (newNav) navEl.innerHTML = newNav.innerHTML;
      }
    } else {
      const err = await resp.json();
      _inlineError('Unreject failed: ' + (err.detail || resp.status));
    }
  } catch (e) {
    _inlineError('Unreject failed: ' + e.message);
  }
}

async function advanceCandidate(candidateId) {
  if (!await _inlineConfirm('Advance to next stage?')) return;
  try {
    const resp = await apiFetch(`${API}/candidates/${candidateId}/advance`, {method: 'POST'});
    if (resp.ok) {
      _inlineSuccess('Advanced in Greenhouse');
      await fetchCandidate(candidateId);
    } else {
      const err = await resp.json();
      _inlineError('Advance failed: ' + (err.detail || resp.status));
    }
  } catch (e) {
    _inlineError('Advance failed: ' + e.message);
  }
}

function renderAnnotations() {
  let margin = document.getElementById('annotation-margin');
  if (!margin) return;

  if (!state.annotations || !state.annotations.length) {
    margin.innerHTML = '<div style="font-size:11px;color:var(--text2);padding:8px">No annotations yet. Select resume text or adjust scores to add.</div>';
    return;
  }

  margin.innerHTML = state.annotations.map(a => `
    <div class="annotation-bubble">
      <div class="ann-header">
        <span class="ann-type ann-type-${a.type}">${a.type.replace('_', ' ')}</span>
        <button class="ann-delete" onclick="deleteAnnotation('${state.selectedId}','${a.id}')">&times;</button>
      </div>
      ${a.anchor_ref ? `<div class="ann-ref" title="${escHtml(a.anchor_ref)}">"${escHtml(a.anchor_ref.substring(0, 60))}${a.anchor_ref.length > 60 ? '...' : ''}"</div>` : ''}
      ${a.value ? `<div class="ann-value">${escHtml(a.value)}</div>` : ''}
      <div class="ann-meta">${a.author} · ${a.timestamp ? new Date(a.timestamp).toLocaleString() : ''}</div>
    </div>
  `).join('');
}

async function createAnnotation(type, anchorType, anchorRef, value, agentName, yOffset) {
  const candidateId = state.selectedId;
  if (!candidateId) return;

  // Capture Y position if not provided
  if (yOffset === undefined) {
    const sel = window.getSelection();
    if (sel && sel.rangeCount > 0) {
      const rect = sel.getRangeAt(0).getBoundingClientRect();
      const panel = document.querySelector('.detail-with-annotations');
      if (panel) {
        yOffset = rect.top + window.scrollY - panel.getBoundingClientRect().top - window.scrollY + panel.scrollTop;
      }
    }
  }

  await apiFetch(`${API}/candidates/${candidateId}/annotations`, {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({ type, anchor_type: anchorType, anchor_ref: anchorRef, value, agent_name: agentName || '' }),
  });

  // Store local y offset for positioning (not persisted — recalculated on load)
  const ann = state.annotations || [];
  if (yOffset !== undefined) {
    state._annotationOffsets = state._annotationOffsets || {};
    state._annotationOffsets[ann.length] = yOffset;
  }

  loadAnnotations(candidateId);
}

async function deleteAnnotation(candidateId, annotationId) {
  await apiFetch(`${API}/candidates/${candidateId}/annotations/${annotationId}`, { method: 'DELETE' });
  loadAnnotations(candidateId);
}

// --- Agent score feedback ---

async function submitDimFeedback(candidateId, agentName, dimension, agentScore, userScore) {
  await apiFetch(`${API}/candidates/${candidateId}/agent-feedback`, {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({ agent_name: agentName, dimension, agent_score: agentScore, user_score: userScore, comment: '' }),
  });
  if (Math.abs(agentScore - userScore) > 0.1) {
    createAnnotation('score_adjust', 'dimension', dimension, `${agentScore.toFixed(1)} → ${userScore.toFixed(1)}`, agentName);
  }
}

async function submitOverallFeedback(candidateId, agentName, agentScore, userScore) {
  await apiFetch(`${API}/candidates/${candidateId}/agent-feedback`, {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({ agent_name: agentName, agent_score: agentScore, user_score: userScore }),
  });
  if (Math.abs(agentScore - userScore) > 0.1) {
    createAnnotation('score_adjust', 'overall_score', agentName, `overall: ${agentScore.toFixed(1)} → ${userScore.toFixed(1)}`, agentName);
  }
}

async function promptOverallComment(candidateId, agentName, agentScore) {
  const slider = event.target.parentElement.querySelector('input[type=range]');
  const comment = await _inlineInput('Comment on this agent\'s evaluation (Ctrl+Enter to submit):');
  if (comment === null) return;
  const userScore = slider ? parseFloat(slider.value) : agentScore;
  await apiFetch(`${API}/candidates/${candidateId}/agent-feedback`, {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({ agent_name: agentName, agent_score: agentScore, user_score: userScore, comment }),
  });
  createAnnotation('comment', 'overall_score', agentName, comment, agentName);
  await loadAgentFeedback(candidateId);
  render();
}

async function promptDimComment(candidateId, agentName, dimension, agentScore) {
  const comment = await _inlineInput(`Feedback on "${dimension.replace(/_/g, ' ')}" (Ctrl+Enter to submit):`);
  if (comment === null) return;
  const slider = document.querySelector(`input[onchange*="${dimension}"][onchange*="${agentName}"]`);
  const userScore = slider ? parseFloat(slider.value) : agentScore;
  await apiFetch(`${API}/candidates/${candidateId}/agent-feedback`, {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({ agent_name: agentName, dimension, agent_score: agentScore, user_score: userScore, comment }),
  });
  createAnnotation('flag_note', 'dimension', `${agentName}/${dimension}`, comment, agentName);
  await loadAgentFeedback(candidateId);
  render();
}

async function promptFlagFeedback(candidateId, agentName, flagIndex) {
  const comment = await _inlineInput('Feedback on this red flag (Ctrl+Enter to submit):');
  if (comment === null) return;
  await apiFetch(`${API}/candidates/${candidateId}/agent-feedback`, {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({ agent_name: agentName, dimension: `red_flag_${flagIndex}`, agent_score: 0, user_score: 0, comment }),
  });
  createAnnotation('flag_note', 'red_flag', `${agentName}/flag_${flagIndex}`, comment, agentName);
  await loadAgentFeedback(candidateId);
  render();
}

async function resetDimFeedback(candidateId, agentName, dimension, agentScore) {
  await apiFetch(`${API}/candidates/${candidateId}/agent-feedback`, {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({ agent_name: agentName, dimension, agent_score: agentScore, user_score: agentScore, comment: '' }),
  });
  await loadAgentFeedback(candidateId);
  render();
}

async function resetOverallFeedback(candidateId, agentName) {
  // Delete the whole feedback file for this agent
  await apiFetch(`${API}/candidates/${candidateId}/agent-feedback/${agentName}`, {
    method: 'DELETE',
  });
  await loadAgentFeedback(candidateId);
  render();
}

async function clearOverallComment(candidateId, agentName, agentScore) {
  const slider = document.querySelector(`[onchange*="${agentName}"][onchange*="submitOverallFeedback"]`);
  const userScore = slider ? parseFloat(slider.value) : agentScore;
  await apiFetch(`${API}/candidates/${candidateId}/agent-feedback`, {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({ agent_name: agentName, agent_score: agentScore, user_score: userScore, comment: '' }),
  });
  await loadAgentFeedback(candidateId);
  render();
}

async function clearDimComment(candidateId, agentName, dimension, agentScore) {
  await apiFetch(`${API}/candidates/${candidateId}/agent-feedback`, {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({ agent_name: agentName, dimension, agent_score: agentScore, user_score: agentScore, comment: '' }),
  });
  await loadAgentFeedback(candidateId);
  render();
}

// --- Preferences (like/dislike) ---

function setupResumeSelection(candidateId) {
  const container = document.getElementById('resume-container');
  if (!container) return;

  // Remove old toolbar if any
  const old = document.getElementById('pref-toolbar');
  if (old) old.remove();

  // Create floating toolbar
  const toolbar = document.createElement('div');
  toolbar.id = 'pref-toolbar';
  toolbar.className = 'pref-toolbar';
  toolbar.innerHTML = `
    <button class="pref-btn pref-btn-like" onmousedown="event.preventDefault();sendPreference('like')">+ Like</button>
    <button class="pref-btn pref-btn-dislike" onmousedown="event.preventDefault();sendPreference('dislike')">- Dislike</button>
    <button class="pref-btn" onmousedown="event.preventDefault();sendPreferenceWithComment()">Comment</button>
  `;
  document.body.appendChild(toolbar);

  // Listen on the whole document for selections within the resume
  document.addEventListener('mouseup', function resumeSelHandler(e) {
    // Only act on selections within the resume container
    if (!container.contains(e.target) && !toolbar.contains(e.target)) {
      toolbar.classList.remove('visible');
      return;
    }
    if (toolbar.contains(e.target)) return; // clicking toolbar buttons

    const sel = window.getSelection();
    const text = sel.toString().trim();
    if (text.length < 5) {
      toolbar.classList.remove('visible');
      return;
    }

    // Position toolbar above selection
    const range = sel.getRangeAt(0);
    const rect = range.getBoundingClientRect();
    toolbar.style.position = 'absolute';
    toolbar.style.left = (rect.left + window.scrollX) + 'px';
    toolbar.style.top = (rect.top + window.scrollY - 44) + 'px';
    toolbar.classList.add('visible');
    toolbar.dataset.candidateId = candidateId;
    toolbar.dataset.selection = text;
  });
}

async function sendPreference(signal) {
  const toolbar = document.getElementById('pref-toolbar');
  if (!toolbar) return;

  const candidateId = toolbar.dataset.candidateId;
  const selection = toolbar.dataset.selection;
  toolbar.classList.remove('visible');

  await apiFetch(`${API}/candidates/${candidateId}/preference`, {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({ selection, signal, section: '' }),
  });

  // Create annotation bubble
  createAnnotation(signal, 'resume_text', selection, '', '');
  loadPreferences(candidateId);
}

async function sendPreferenceWithComment() {
  const toolbar = document.getElementById('pref-toolbar');
  if (!toolbar) return;

  const candidateId = toolbar.dataset.candidateId;
  const selection = toolbar.dataset.selection;
  toolbar.classList.remove('visible');

  const note = await _inlineInput('Comment on this section (Ctrl+Enter to submit):');
  if (note === null) return; // cancelled

  await apiFetch(`${API}/candidates/${candidateId}/preference`, {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({ selection, signal: 'comment', note, section: '' }),
  });

  createAnnotation('comment', 'resume_text', selection, note, '');
  loadPreferences(candidateId);
}

async function deletePreference(candidateId, index) {
  await apiFetch(`${API}/candidates/${candidateId}/preference/${index}`, {
    method: 'DELETE',
  });
  loadPreferences(candidateId);
}
