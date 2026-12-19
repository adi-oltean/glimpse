# Data Layout Specification

## Per-Candidate Directory

```
glimpse-data/candidates/{id}/
  profile.yaml                    # Candidate metadata (from GH sync, read-only)
  state.yaml                      # Pipeline state + provenance (StateDB writes only)
  cv.pdf                          # Original resume (from GH attachments)
  resume.txt                      # Extracted plain text (text_extract stage)
  resume.md                       # Markdown formatted (md_conversion stage)
  screening.yaml                  # Screening result (legacy, kept for compat)
  evaluations/
    v1-default/                   # Old crew evaluations (preserved)
      advocate-education_a41b9374.yaml
      ...
    v2-default/                   # Current crew evaluations
      advocate-education_8c02724a.yaml
      advocate-projects_44799f77.yaml
      ...
```

## state.yaml Schema

All scores and results are **per-crew**. No global scores.

```yaml
# Text extraction
txt:
  ok: true
  hash: "02eda016"               # MD5 of extracted text

# Markdown conversion
md:
  ok: true
  hash: "2a702f5a"               # MD5 of markdown

# Enrichment
enrich:
  ok: true
  at: ISO8601

# Pre-screening (per-crew)
pre-screen:
  ok: true                        # global ok (stage completed)
  v2-default:                     # crew-specific results
    ok: true
    crew_hash: "4e446027"
    tier: above_average
    score: 7.4
    phase: pre-screen
    at: ISO8601
    agents:
      screener-fit:
        overall_score: 7.4
        scores:
          skills_match: 7.5
          experience_level: 6.5
          domain_relevance: 8.0
          growth_trajectory: 7.5
        model: claude-sonnet-4-20250514
        phase: pre-screen
        config_hash: "073b3a1a"
        job: software-engineer
        job_config_path: glimpse-config/jobs/software-engineer.yaml
        jd_hash: "37527284"
        job_yaml_hash: "6242e985"
        at: ISO8601

# Full screening (same structure as pre-screen)
screen:
  ok: true
  v2-default:
    ok: true
    tier: average
    score: 5.75
    phase: screen
    agents:
      screener-fit:
        model: claude-opus-4-20250514
        phase: screen
        ...

# Evaluation (per-crew)
eval:
  v2-default:
    ok: true
    score: 6.2
    tier: above_average
    crew_hash: "4e446027"
    agents:
      advocate-education:
        config_hash: "8c02724a"
        output_path: evaluations/v2-default/advocate-education_8c02724a.yaml
        model: claude-sonnet-4-20250514
        overall_score: 6.8
        scores: {institution_quality: 7.5, ...}
        job: software-engineer
        job_config_path: glimpse-config/jobs/software-engineer.yaml
        jd_hash: "37527284"
        job_yaml_hash: "6242e985"
        blind: true
        at: ISO8601
      screener-fit:               # copied from screening by eval-composite
        source: screen
        overall_score: 5.75
        scores: {...}

# Greenhouse data
gh:
  applications:
    - job_id: 101
      status: rejected
      stage: Application Review
      applied_at: ISO8601
      rejected_at: ISO8601
  is_active: false
  is_rejected_all: true

# Computed
index_hash: "08ca149cb419"        # hash of full state for cache validation
```

## profile.yaml Schema

```yaml
id: 1002
first_name: ...
last_name: ...
email: ...
phone: ...
company: ...
title: ...
headline: ...                     # one-line summary (from enrichment)
schools: [...]                    # from enrichment
companies: [...]                  # from enrichment
skills: [...]                     # from enrichment
tags: [intern, ...]
applications: [...]               # from GH sync
attachments: [...]                # CV file references
status: active
synced_at: ISO8601
composite_score: 6.2              # from eval-composite
tier: above_average               # from eval-composite
```

## Provenance Rules

- Every score has a provenance trail: config_hash, model, job, jd_hash, timestamp
- Old crew results stay on disk forever (never delete)
- Config hash includes prompt content — prompt changes trigger re-eval
- Crew hash captures full crew identity — any change = new version
- `source: screen` marks scores copied from screening (not re-run in eval)

## Key Files

- `src/candidate_paths.py` — path helpers (profile_path, state_path, cv_path, etc.)
- `src/models/candidate.py` — Candidate pydantic model
- `src/eval_reader.py` — centralized score/eval loading from provenance
