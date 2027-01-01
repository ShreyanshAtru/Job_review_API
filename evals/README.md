# Phase 0 Evaluation Harness (`evals/`)

Offline evaluation suite for the existing Resume RAG + JD Compare pipeline.
No production matching logic, chunking, prompts, or database schema is modified.

## Files

- `cases.yaml` — Schema + 12 TODO placeholder cases (`strong`, `partial`, `weak`).
- `check_profile.py` — Redacted inspection of `profile_json.skills` and chunk lengths (no contact info).
- `run_eval.py` — Runs match stages directly (no HTTP server, no Django), caches JD embeddings by SHA-256 hash, saves full JSON to `evals/results/<timestamp>.json`.
- `metrics.py` — Pure evaluation metrics (skill P/R/F1, Recall@3, Precision@3, MRR, calibration, stability, threshold gates).
- `judge.py` — LLM-as-judge (`temperature=0`, same Qwen model) checking one claim at a time from `ai_review`. Never alters deterministic scores.
- `report.py` — Console table + category summary + JSON persistence.
- `tracing.py` — Local JSON trace tree (`match -> embed_jd -> retrieve -> skill_diff -> qwen_review -> judge`) with optional Langfuse mirroring behind `LANGFUSE_ENABLED=false`.

## Exact Commands

1. Dry-run schema check (no DB, no Jina, no Qwen):
   ```bash
   venv/bin/python -m evals.run_eval --dry-run
   ```

2. Check extracted profile skills & chunk sizes (redacted, no contact info):
   ```bash
   venv/bin/python -m evals.check_profile --resume-id <RESUME_UUID> --user-id <USER_ID>
   ```

3. Run retrieval + skill diff eval with zero LLM quota (`--no-llm`):
   ```bash
   venv/bin/python -m evals.run_eval --resume-id <RESUME_UUID> --user-id <USER_ID> --no-llm
   ```

4. Full run including Qwen `ai_review` + LLM-as-judge + stability repeat:
   ```bash
   venv/bin/python -m evals.run_eval --resume-id <RESUME_UUID> --user-id <USER_ID> --repeat 3
   ```

## Why `run_eval.py` Calls Stage Helpers Directly

Instead of calling `ResumeRetrievalService.match()` as a single opaque method, `run_eval.py` calls the exact underlying service helpers (`JinaEmbeddingClient.embed_query`, the same SQLAlchemy pgvector cosine-distance query, `_known_skills`, `canonical_skill`, `shared.eval_metrics.evaluate_match`, and `ResumeCoachService.review`) because `match()`:
1. always calls Qwen when `resume_id` is set (no `skip_llm` toggle),
2. calls Jina directly with no embedding cache hook, and
3. does not return per-stage latency (`embed`, `retrieve`, `skill_diff`, `qwen`).

## Threshold Gates

| Metric | Threshold |
|---|---|
| `skill_precision` | `>= 0.85` |
| `skill_recall` | `>= 0.80` |
| `recall_at_3` | `>= 0.80` |
| `precision_at_3` | `>= 0.60` |
| `strong_weak_gap` | `>= 30.0` |
| `faithfulness` | `>= 0.90` |

## Quota & Privacy Notes

- **Free-tier friendly:** JD embeddings are cached under `evals/results/.embed_cache/` by SHA-256 of `(model, dimensions, jd_text)`. Use `--no-llm` first.
- **Gitignored:** `evals/results/` is ignored by `.gitignore`.
- **Langfuse:** Disabled by default (`LANGFUSE_ENABLED=false`). If enabled without `langfuse` installed, falls back cleanly to local JSON traces (no heavy dependency added to `requirements.txt`).
- **Environment:** Reads DB/Jina/LLM settings from existing `.env` via `talent_api.core.config.get_settings()`. Never hardcode IDs or secrets.

## Unit Tests

```bash
venv/bin/pytest tests/test_eval_metrics.py
```
