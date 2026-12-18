# UI & Data Requirements

## Status Page

### Navigation Bar (all pages)
All pages must have identical nav links:
```
Candidates | Pipeline Status | Performance Log | StateDB Monitor
```
Pages: `index.html`, `status.html`, `perf.html`, `statedb.html`, `stage-log.html`

### Last Updated
Every page shows `Last updated: <timestamp>` at the bottom, refreshed on each auto-reload cycle.

### Stage Detail Panel
When a stage is expanded, the recent activity table MUST show:
- **Time**: timestamp of the activity
- **Agent**: agent name (for evaluation sub-stages only)
- **Candidate**: candidate ID
- **Latency**: duration in ms — EVERY stage must track this
- **Cost**: USD cost — every LLM-calling stage must track this

### log_activity Requirements
Every `log_activity()` call MUST include:
- `duration_ms`: wall-clock time of the operation (even for non-LLM stages)
- `cost`: LLM cost if applicable (0 for non-LLM stages)

| Stage | Has duration_ms | Has cost | Fix needed |
|-------|----------------|----------|------------|
| sync | NO | N/A (no LLM) | Add duration_ms |
| text_extraction | YES | N/A | OK |
| md_conversion | YES | YES (LLM) | OK |
| enrichment | NO | NO | Add both |
| screening | NO | NO | Add both |
| evaluation (old) | NO | NO | Add both |
| eval-agent (new) | YES | YES | OK |
| eval-composite | NO | N/A | Add duration_ms |
| indexing | YES | N/A | OK |

### Cost Tracking
- Global cost displayed in status page header: `Cost: $X.XX (N calls)`
- Per-stage cost breakdown in StateDB Monitor
- Cost backfilled from sealed logs on StateDB startup
- Live cost accumulated via log_checkpoint protocol

### Scatter Plot
- Hollow circles = GH rejected, solid = active (same color for both)
- Size: larger = more recent (4-8px range)
- Colors by tier: red=top, yellow=above_avg, green=avg, gray=screened_out, blue=unscored
- Zoom: wheel on axis = single-axis zoom-in only (no zoom-out), inside = both axes
- Dimensions: include `days_since_oldest`, `screen_score`, all agent dimensions

### Sparklines
- Every stage has a sparkline on the status page
- Data flows via checkpoint protocol (live) + sealed log backfill (startup)
- Sparklines for eval sub-stages visible in StateDB monitor
