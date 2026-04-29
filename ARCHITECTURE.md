# GitHub Repository Analyzer — Architecture

> AI-Powered Student Project Evaluation System  
> Production-Grade MVP Blueprint

---

## Table of Contents

1. [System Architecture](#1-system-architecture)
2. [Module Breakdown](#2-module-breakdown)
3. [LLM Design](#3-llm-design-critical)
4. [Viva Question Engine](#4-viva-question-engine-detailed)
5. [Async System Design](#5-async-system-design)
6. [Database Design](#6-database-design)
7. [API Design](#7-api-design-nodejs-gateway-layer)
8. [Performance + Scaling](#8-performance--scaling-strategy)
9. [MVP vs Future Scope](#9-mvp-vs-future-scope)
10. [Environment Variables + Startup Checklist](#10-environment-variables--startup-checklist)

---

## 1. System Architecture

The system uses a four-service architecture: a Node.js API gateway, a Python analysis engine, Celery async workers, and a PostgreSQL + Redis data layer. Services communicate via REST for sync operations and AMQP/Redis for async job dispatch.

> **Tech upgrade note:** Celery broker upgraded from Redis pub/sub to **RabbitMQ (AMQP)** for durable message delivery and dead-letter queue support. Redis is retained as the Celery result backend and application cache only.

### 1.1 Service Map

| Service | Runtime | Responsibility |
|---|---|---|
| `api-gateway` | Node.js 20 + Express 5 | Auth, routing, job dispatch, SSE stream, rate limiting |
| `analysis-engine` | Python 3.12 + FastAPI | Sync analysis, orchestration, LLM calls, aggregation |
| `celery-worker` | Python 3.12 + Celery 5 | Async heavy analysis tasks, parallel chunk processing |
| `postgres` | PostgreSQL 16 | Persistent storage for repos, jobs, results, questions |
| `redis` | Redis 7 | Celery result backend, chunk cache, rate-limit counters |
| `rabbitmq` | RabbitMQ 3.13 | Celery task broker — durable queues + dead-letter exchange |

### 1.2 Communication Contracts

| From | To | Protocol / Detail |
|---|---|---|
| `api-gateway` | `analysis-engine` | HTTP POST `/analyze` — sync repos < 50 files |
| `api-gateway` | `rabbitmq` | Celery task dispatch — async repos >= 50 files |
| `celery-worker` | `analysis-engine` | Internal HTTP on Docker network — POST `/internal/chunk` |
| `celery-worker` | `postgres` | SQLAlchemy async — write results |
| `celery-worker` | `redis` | Cache chunk hash → findings, read/write |
| `api-gateway` | `postgres` | Prisma ORM — read job status, fetch results |
| `api-gateway` | client | SSE `/jobs/:id/stream` — progress events |

### 1.3 Deployment Topology (Docker Compose for MVP)

```yaml
services:
  api-gateway:      build: ./api-gateway      ports: ["3000:3000"]
  analysis-engine:  build: ./analysis-engine   ports: ["8000:8000"]
  celery-worker:    build: ./analysis-engine   command: celery -A app.worker worker
                    deploy: { replicas: 3 }
  celery-beat:      build: ./analysis-engine   command: celery -A app.worker beat
  flower:           image: mher/flower          ports: ["5555:5555"]  # monitoring
  postgres:         image: postgres:16          volumes: [pgdata:/var/lib/postgresql/data]
  redis:            image: redis:7-alpine
  rabbitmq:         image: rabbitmq:3.13-management  ports: ["15672:15672"]
```

---

## 2. Module Breakdown

### 2.1 GitHub Ingestion Module

| Field | Value |
|---|---|
| **Input** | GitHub URL string (e.g. `https://github.com/owner/repo`) |
| **Output** | `RepoManifest: { files[], languages{}, dep_graph, total_loc, size_bytes }` |
| **Location** | `analysis-engine / app/modules/ingestion.py` |

**Internal Logic:**

- Validate URL: regex match `github.com/{owner}/{repo}`, reject forks/non-existent via GitHub API HEAD check
- Auth: use `GITHUB_TOKEN` env var — unauthenticated API = 60 req/hr, token = 5,000 req/hr
- Size check: call `GET /repos/{owner}/{repo}` — if `size_kb > 50,000` flag as `LARGE_REPO`
- For **SMALL** repos (< 50 files): clone shallow via `pygit2` (libgit2 binding) to `/tmp/{job_id}/`
- For **LARGE** repos: use GitHub Trees API `GET /repos/{owner}/{repo}/git/trees/HEAD?recursive=1` — avoids full clone
- Walk file tree: filter by `SUPPORTED_EXTENSIONS` (see classifier), skip `node_modules`, `.git`, `vendor/`, `dist/`
- Language detection: use `pygments.lexers.guess_lexer_for_filename()` per file — faster than linguist
- Build `dep_graph`: parse `requirements.txt` / `package.json` / `go.mod` / `pom.xml` depending on detected langs
- Compute `total_loc`: `wc -l` equivalent per file, store in manifest

**External Dependencies:**

- `pygit2==1.14` — libgit2 bindings for shallow clone
- `httpx==0.27` — async GitHub API calls
- `pygments==2.18` — language detection
- GitHub REST API — repo metadata, tree listing

**Size Thresholds:**

| Condition | Threshold | Handling |
|---|---|---|
| `SMALL` | < 50 files OR < 500 LOC | Sync — inline in request |
| `MEDIUM` | 50–500 files | Async — single Celery job |
| `LARGE` | > 500 files | Async — chunked parallel Celery tasks |
| `REJECT` | > 200 MB or > 10,000 files | Return `422` immediately |

---

### 2.2 File Classifier + Chunker

| Field | Value |
|---|---|
| **Input** | `RepoManifest` from ingestion |
| **Output** | `ChunkManifest: { chunks[]: { id, file, lang, start_line, end_line, content, hash, type } }` |
| **Location** | `analysis-engine / app/modules/chunker.py` |

**Internal Logic:**

File routing — map language → analyzer set:

```python
ANALYZERS = {
    'python':     ['pylint', 'bandit', 'radon', 'llm'],
    'javascript': ['eslint', 'semgrep', 'llm'],
    'typescript': ['eslint', 'semgrep', 'llm'],
    'java':       ['pmd', 'semgrep', 'llm'],
    'go':         ['staticcheck', 'semgrep', 'llm'],
    'other':      ['semgrep', 'llm'],
    'config':     ['semgrep'],   # yaml/json — no LLM, no lint
    'docs':       [],            # skip analysis entirely
}
```

- **AST-based chunking:** use `tree-sitter` (Python binding) to parse each file into function/class nodes. Each top-level function or class becomes one chunk.
- **Fallback chunking:** if tree-sitter fails (syntax error), fall back to 80-line sliding window with 10-line overlap.
- **Chunk size cap:** if a single function/class exceeds 200 lines, split at inner method level. If still > 200 lines, hard-split at line 200.
- **Prepend context:** each chunk gets a 5-line header injected: filename, language, surrounding class name (if method), import summary (top 5 imports of the file).
- **Chunk hash:** SHA-256 of raw chunk content (before header injection). Used for cache dedup.
- Config/docs files: skip LLM, route only to semgrep for secrets scanning.

**External Dependencies:**

- `tree-sitter==0.23` — AST parsing
- `tree-sitter-python`, `tree-sitter-javascript`, `tree-sitter-java`, `tree-sitter-go` — language grammars

---

### 2.3 Static Analyzer

| Field | Value |
|---|---|
| **Input** | `ChunkManifest` + cloned repo path |
| **Output** | `List[RawFinding]: { tool, file, line, rule_id, message, severity }` |
| **Location** | `analysis-engine / app/modules/static_analyzer.py` |

**Tool Matrix:**

| Tool | Language | Detects | Run mode |
|---|---|---|---|
| Pylint 3.x | Python | Style, complexity, unused imports, type hints | subprocess per-repo |
| Radon 6.x | Python | Cyclomatic complexity (CC), maintainability index | subprocess per-repo |
| Bandit 1.8 | Python | Security: hardcoded secrets, SQL injection, subprocess | subprocess per-repo |
| ESLint 9.x | JS/TS | Style, unused vars, async pitfalls | subprocess per-repo |
| PMD 7.x | Java | Code smells, complexity, copy-paste detection | subprocess per-repo |
| staticcheck 2024.x | Go | Bugs, deprecated API, unused code | subprocess per-repo |
| Semgrep 1.x | All | OWASP Top 10 patterns — cross-language SAST | subprocess per-repo |

**Internal Logic:**

- Tools run in parallel via `asyncio.gather()` with a semaphore cap of 4 concurrent subprocesses.
- Each tool outputs JSON (`--format json` flag). Raw output is parsed and normalized to `RawFinding`.
- Timeout: 120 seconds per tool. If a tool times out, mark its findings as `PARTIAL` and continue.
- Radon CC threshold: functions with CC >= 10 flagged as `HIGH` complexity; CC >= 20 as `CRITICAL`.
- Pylint score (0–10) stored separately as `pylint_score` — contributes to composite quality score.

---

### 2.4 Security Scanner

| Field | Value |
|---|---|
| **Input** | Repo path + `dep_graph` from manifest |
| **Output** | `List[SecurityFinding]: { type, file, line, cve_id?, severity, description }` |
| **Location** | `analysis-engine / app/modules/security_scanner.py` |

**Layers:**

- **Layer 1 — Secret detection:** `detect-secrets 1.5 scan --all-files --json`. Catches API keys, tokens, passwords in any file.
- **Layer 2 — Dependency CVEs:** `pip-audit` (Python) and `npm-audit` (Node). For other langs, use OSV Scanner (Google). Output: list of CVEs with CVSS score.
- **Layer 3 — SAST patterns:** Semgrep with rulesets: `p/owasp-top-ten`, `p/xss`, `p/sql-injection`, `p/jwt`, `p/secrets`.
- **Layer 4 — LLM logic audit:** after static layers complete, pass file summaries to LLM: *"Identify logic-level vulnerabilities not catchable by static analysis — broken auth, insecure direct object reference, missing authorization checks."* Confidence tagged as `LLM_ONLY`.

**Severity Mapping:**

| CVSS Range | Internal Severity | Weight |
|---|---|---|
| 9.0–10.0 (Critical) | `CRITICAL` | 25 |
| 7.0–8.9 (High) | `HIGH` | 12 |
| 4.0–6.9 (Medium) | `MEDIUM` | 5 |
| 0.1–3.9 (Low) | `LOW` | 2 |
| Secrets detected | `CRITICAL` | 25 |

---

### 2.5 LLM Chunk Processor

| Field | Value |
|---|---|
| **Input** | Chunk (with injected header) + static findings for that chunk's lines |
| **Output** | `LLMChunkResult`: strict JSON (schema defined in Section 3) |
| **Location** | `analysis-engine / app/modules/llm_processor.py` |

**Internal Logic:**

- **Model:** `claude-3-5-haiku-20241022` for chunk analysis (fast, cheap). `claude-3-5-sonnet-20241022` for viva question generation only.
- **Batch strategy:** group files totalling < 3,000 tokens into a single API call. Never exceed 6,000 tokens per call (leaves room for system prompt + response).
- **Cache check:** before calling API, compute chunk hash → look up in Redis with key `llm:chunk:{hash}`. TTL: 7 days. Hit rate expected ~30% for class cohorts.
- **Parallel calls:** `asyncio.Semaphore(5)` — max 5 concurrent LLM API calls per job.
- **Structured output:** use Anthropic `tool_use` with strict JSON schema to guarantee parseable responses.
- **Static findings injection:** attach static tool findings for this chunk's line range to the prompt under `[STATIC_CONTEXT]`. Instructs LLM to corroborate or expand, not duplicate.
- **Retry:** on rate limit (429) → exponential backoff: 2s, 4s, 8s, max 3 retries. On error → mark chunk as `FAILED`, continue with others.

---

### 2.6 Result Aggregator

| Field | Value |
|---|---|
| **Input** | `List[RawFinding]` from static + `List[LLMChunkResult]` + `List[SecurityFinding]` |
| **Output** | `AggregatedResult: { findings[], file_scores{}, repo_score, summary }` |
| **Location** | `analysis-engine / app/modules/aggregator.py` |

**Internal Logic:**

- Normalize all sources to shared `Finding` schema (see Section 3).
- Dedup key: `(file, category, overlapping_line_range)`. Line ranges overlap if `max(start1, start2) <= min(end1, end2)`.
- Merge rule: on collision, keep highest severity, keep LLM message (richer prose), store all source tool names in `sources[]` list.
- Conflict rule: static tools are authoritative for severity floor. LLM may escalate severity but never reduce it.
- Trust levels: `STATIC_ONLY` = confidence 1.0. `LLM_CORROBORATED` (both sources) = confidence 0.95. `LLM_ONLY` = use model-returned confidence (typically 0.7–0.9).

**Scoring formula per file:**

```python
WEIGHTS = {CRITICAL: 25, HIGH: 12, MEDIUM: 5, LOW: 2, INFO: 0}

def score_file(findings, loc):
    raw = sum(WEIGHTS[f.severity] * f.confidence for f in findings)
    density = raw / max(loc / 100, 1)   # normalize per 100 LOC
    return round(max(0.0, 100.0 - density), 1)
```

- Repo score = weighted average of file scores, weight = `file LOC / total LOC`.
- Documentation score: count docstrings via AST, check README exists and has > 200 words, compute ratio `documented_functions / total_functions`. Score 0–100.

---

### 2.7 Viva Question Engine

Detailed specification in [Section 4](#4-viva-question-engine-detailed). Receives `AggregatedResult` + LLM seeds, classifies into 4 question types, builds per-student prompts, runs through `claude-3-5-sonnet`, validates output, stores to DB.

---

### 2.8 Report Generator

| Field | Value |
|---|---|
| **Input** | `AggregatedResult` + `List[VivaQuestion]` + `RepoManifest` |
| **Output** | `ReportPayload: { json_report, markdown_report, pdf_url? }` |
| **Location** | `analysis-engine / app/modules/report_generator.py` |

**Internal Logic:**

- **JSON report:** serialize `AggregatedResult` + questions to structured JSON (response body).
- **Markdown report:** Jinja2 template rendering — sections: Overview, Quality Score, Security Findings, Documentation Score, File-level Breakdown, Viva Questions.
- **PDF:** MVP — skip. Render markdown → HTML via `markdown-it`, optionally use `playwright` headless to print-to-PDF. Future scope.
- **LLM summary:** one additional `claude-3-5-haiku` call — *"Write a 3-paragraph executive summary of this student project for a teacher. Tone: neutral, factual. Cover: what the project does, code quality highlights, main concerns."* Input: top 10 findings + repo stats.

---

## 3. LLM Design (Critical)

### 3.1 Exact Input Format Per Chunk

Every LLM call is structured as a `messages` array with a fixed system prompt and a per-chunk user message.

**System Prompt (static, all chunk calls):**

```
You are a senior software engineer reviewing student code for a university course.
Analyze the provided code chunk and return ONLY valid JSON matching the schema.
Do not include markdown fences, preamble, or any text outside the JSON.
Be precise about line numbers. Use the line numbers in the [FILE HEADER].
Severity levels: CRITICAL | HIGH | MEDIUM | LOW | INFO
Confidence: float 0.0-1.0 — your certainty that the issue is real.
```

**User Message Template:**

```
[FILE HEADER]
File: {file_path}
Language: {language}
Class context: {class_name or 'module-level'}
Top imports: {top_5_imports}
Chunk lines: {start_line}–{end_line}

[STATIC CONTEXT — DO NOT DUPLICATE, only corroborate or expand]
{static_findings_json_for_this_chunk}

[CODE]
{chunk_content}

[TASK]
Return JSON with: issues found, a summary, documentation quality, and viva_seeds.
For each issue: do NOT repeat issues already in STATIC CONTEXT unless you have significant
additional context. Focus on logic-level, design, and semantic issues.
```

### 3.2 Output JSON Schema (Strict)

```json
{
  "issues": [
    {
      "line_start": 42,
      "line_end": 45,
      "category": "security",
      "severity": "HIGH",
      "message": "...",
      "confidence": 0.87,
      "corroborates_rule": null
    }
  ],
  "summary": "...",
  "doc_score": 65,
  "complexity_note": "...",
  "viva_seeds": [
    {
      "observation": "...",
      "target_lines": [42, 45],
      "question_type": "defensive"
    }
  ]
}
```

**Field constraints:**

| Field | Type | Constraint |
|---|---|---|
| `line_start` / `line_end` | int | Must be within chunk's line range |
| `category` | string enum | `security` \| `quality` \| `complexity` \| `documentation` \| `style` |
| `severity` | string enum | `CRITICAL` \| `HIGH` \| `MEDIUM` \| `LOW` \| `INFO` |
| `message` | string | Max 200 chars, sentence case |
| `confidence` | float | 0.0–1.0 |
| `corroborates_rule` | string\|null | Static `rule_id` this expands on, or null |
| `summary` | string | Max 500 chars, what this chunk does |
| `doc_score` | int | 0–100 — docstring quality for this chunk |
| `question_type` | string enum | `conceptual` \| `defensive` \| `comprehension` \| `improvement` |

### 3.3 Chunk Summary Merging

- After all chunks for a file complete, aggregate summaries: pass all chunk summaries (not full code) to a single summarization call: *"Given these function-level summaries, write a 2-sentence description of what this file does overall."*
- File summaries stored in `results.file_summaries` JSONB column.
- Repo-level summary: same pattern — pass all file summaries to a final call: *"Write a 3-paragraph teacher-facing summary of this student project."*
- **Cost estimate:** ~210 LLM calls for a 100-file repo (100 chunk + 100 file summary + 1 repo summary + 1 security logic + viva generation). At Haiku pricing (~$0.001/call) ≈ **$0.21 per repo**.

### 3.4 Viva Seed Generation

- Seeds are generated inline during chunk analysis (`viva_seeds` field in chunk output).
- Seeds are **observation facts, not questions yet** — transformed into questions by the Viva Engine (Section 4).
- Seeds are stored in `results.llm_findings` JSONB alongside issue findings.
- Minimum seeds: LLM is instructed to return at least 1 seed per chunk, max 3. Empty seed arrays are a validation failure → chunk re-queued for retry.

---

## 4. Viva Question Engine (Detailed)

### 4.1 Input Sources

| Source | Data Used |
|---|---|
| LLM `viva_seeds` | `observation`, `target_lines`, `question_type` — from chunk results |
| `AggregatedResult.findings` | Top 10 findings sorted by severity — seed defensive/improvement questions |
| `RepoManifest.languages` | Primary language — tailor question vocabulary |
| `RepoManifest.dep_graph` | Framework choices — seed conceptual questions (why Flask vs FastAPI?) |
| Static complexity findings | High-CC functions — seed comprehension questions |

### 4.2 Question Types

| Type | Trigger | Example stem |
|---|---|---|
| **Conceptual** | Design decision, unusual pattern, framework choice | *Why did you choose {X} over {Y} for {purpose}?* |
| **Defensive** | Security finding, error handling gap, missing validation | *How does your code on line {N} prevent {attack_type}?* |
| **Comprehension** | Complex function, high CC, non-obvious algorithm | *Walk me through what {function_name} on line {N} does step by step.* |
| **Improvement** | Code smell, god class, long method, duplication | *How would you refactor {function_name} to improve {quality_dimension}?* |

### 4.3 Prompt Template

**System Prompt:**

```
You are a university examiner creating viva questions for a programming course.
Generate exactly {count} viva questions based on the student's actual code.
Return ONLY valid JSON. No markdown fences. No preamble.
Rules:
- Questions must reference specific line numbers or function names from the code.
- Questions must be answerable (not trick questions).
- Difficulty 1=basic, 2=intermediate, 3=advanced.
- Each question must be unique — no duplicates in meaning.
- question_text must end with a question mark.
- minimum 15 words per question.
```

**User Message Template:**

```
[REPO METADATA]
Language: {primary_language}
Framework: {detected_framework or 'none detected'}
Repository: {github_url}

[FINDING — {severity} — {category}]
File: {file}, Lines: {line_start}–{line_end}
Issue: {finding_message}
Code:
{code_excerpt}  # 5 lines around the finding
Generate {n} {question_type} question(s) about this finding.

[VIVA SEED]
Observation: {seed_observation}
Lines: {target_lines}
Type: {question_type}
Generate 1 question from this seed.
```

### 4.4 Output Schema

```json
{
  "questions": [
    {
      "question_text": "...",
      "type": "defensive",
      "difficulty": 2,
      "target_file": "app/routes.py",
      "target_lines": [34, 41],
      "rationale": "...",
      "model_answer_hint": "..."
    }
  ]
}
```

### 4.5 Validation + Filter Logic

- Reject if `question_text.split().length < 15`
- Reject if `question_text` does not end with `?`
- Reject if `type` not in allowed enum
- Reject if `difficulty` not in `{1, 2, 3}`
- **Semantic dedup:** compute embeddings (`text-embedding-3-small`) for all generated questions. If `cosine_similarity(q1, q2) > 0.92`, discard the lower-difficulty one.
- **Balance check:** enforce minimum 1 question per type when >= 4 questions are generated.
- **Minimum total:** 5 questions per repo. If < 5, re-run with `temperature=0.9` and explicit instruction to generate more distinct questions.
- **Maximum total:** 20 questions per repo. Truncate by keeping highest difficulty per type.

---

## 5. Async System Design

### 5.1 When Async is Triggered

| Condition | Handling |
|---|---|
| `repo.file_count < 50 AND repo.loc < 500` | **Synchronous** — inline in HTTP request, 30s timeout |
| `repo.file_count >= 50 OR repo.loc >= 500` | **Async** — dispatch Celery job, return `job_id` immediately |
| Any repo with > 500 files | **Async** — parallel task fan-out per file batch |

### 5.2 Job Structure

```python
# Top-level job dispatched by api-gateway
analyze_repo.apply_async(
    args=[job_id, repo_url, manifest],
    queue='analysis',
    task_id=job_id,
    expires=3600,   # discard if not picked up in 1hr
)

# analyze_repo internally dispatches a chord:
chord(
    [process_chunk.s(job_id, chunk) for chunk in chunks],
    aggregate_results.s(job_id)         # callback after ALL chunks done
)(generate_report.si(job_id))           # chained after aggregation
```

### 5.3 Worker Responsibilities

| Task | Responsibility |
|---|---|
| `analyze_repo` | Orchestrator: run ingestion, static tools, security scanner, dispatch chunk chord |
| `process_chunk` | Single chunk: check cache, call LLM, write `LLMChunkResult` to Redis, return |
| `aggregate_results` | Chord callback: pull all chunk results, run aggregator, write to postgres |
| `generate_report` | Final step: run viva engine, compile report, update job status to `COMPLETE`, push SSE event |

### 5.4 Retry Strategy

| Failure Type | Retry | Dead-letter Behavior |
|---|---|---|
| LLM rate limit (429) | 3 retries, exp backoff 2/4/8s + jitter | After 3 failures: mark chunk `PARTIAL`, continue |
| LLM timeout (> 30s) | 2 retries, 5s delay | Mark chunk `FAILED`, use static-only for that chunk |
| GitHub API 403/429 | 3 retries, 60s delay | Fail job with `GITHUB_RATE_LIMITED` |
| Static tool timeout | 1 retry | Mark tool as `PARTIAL` for that file, continue |
| Worker crash (OOM) | `acks_late=True`: RabbitMQ requeues | After 3 requeues: DLX → `dlq.analysis` queue |
| DB write failure | 3 retries, 1s delay | Alert + fail job: `STORAGE_ERROR` |

### 5.5 Failure Handling

**Job status machine:**

```
PENDING → INGESTING → ANALYZING → AGGREGATING → REPORT_GENERATION → COMPLETE
                                                                    → FAILED
                                                                    → PARTIAL
                                                                    → STALE
```

- **`PARTIAL`:** job completes with subset of analysis. Report generated with available data. Missing modules flagged in report.
- **SSE events** push status transitions in real-time:
  ```json
  { "event": "status", "data": { "job_id": "...", "status": "ANALYZING", "progress_pct": 45, "eta_seconds": 38 } }
  ```
- Dead-letter queue (`dlq.analysis`) monitored by Celery Beat every 5 minutes — alerts sent to configured webhook.
- Job expiry: jobs older than 24 hours with status `PENDING` or `ANALYZING` are marked `STALE` by a Celery Beat cron task.

---

## 6. Database Design

All tables in PostgreSQL 16. JSONB for flexible nested data. UUIDs for all primary keys. `created_at` / `updated_at` on all tables via trigger.

### 6.1 `repositories`

```sql
CREATE TABLE repositories (
  id               UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  url              TEXT NOT NULL UNIQUE,
  owner            TEXT NOT NULL,
  repo_name        TEXT NOT NULL,
  default_branch   TEXT,
  size_kb          INTEGER,
  file_count       INTEGER,
  total_loc        INTEGER,
  languages        JSONB,           -- { "python": 1200, "js": 400 }
  dep_graph        JSONB,           -- parsed dependencies
  last_analyzed_at TIMESTAMPTZ,
  created_at       TIMESTAMPTZ DEFAULT now(),
  updated_at       TIMESTAMPTZ DEFAULT now()
);

CREATE INDEX ON repositories(owner, repo_name);
```

### 6.2 `analysis_jobs`

```sql
CREATE TABLE analysis_jobs (
  id             UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  repository_id  UUID REFERENCES repositories(id) ON DELETE CASCADE,
  status         TEXT NOT NULL DEFAULT 'PENDING',
                 -- PENDING|INGESTING|ANALYZING|AGGREGATING|REPORT_GENERATION
                 -- |COMPLETE|FAILED|PARTIAL|STALE
  is_async       BOOLEAN NOT NULL DEFAULT false,
  celery_task_id TEXT,
  progress_pct   SMALLINT DEFAULT 0,
  error_detail   TEXT,
  started_at     TIMESTAMPTZ,
  completed_at   TIMESTAMPTZ,
  created_at     TIMESTAMPTZ DEFAULT now(),
  updated_at     TIMESTAMPTZ DEFAULT now()
);

CREATE INDEX ON analysis_jobs(repository_id);
CREATE INDEX ON analysis_jobs(status);
```

### 6.3 `results`

```sql
CREATE TABLE results (
  id                UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  job_id            UUID REFERENCES analysis_jobs(id) ON DELETE CASCADE,
  repository_id     UUID REFERENCES repositories(id) ON DELETE CASCADE,
  repo_score        NUMERIC(5,2),    -- 0.00–100.00
  security_score    NUMERIC(5,2),
  doc_score         NUMERIC(5,2),
  complexity_score  NUMERIC(5,2),
  composite_score   NUMERIC(5,2),   -- weighted average of above
  file_scores       JSONB,          -- { "app/routes.py": 78.4, ... }
  findings          JSONB,          -- List[Finding] normalized schema
  static_findings   JSONB,          -- raw static tool output, preserved
  llm_findings      JSONB,          -- raw LLM chunk results
  security_findings JSONB,
  file_summaries    JSONB,          -- { "file_path": "summary text" }
  repo_summary      TEXT,
  exec_summary      TEXT,           -- LLM-generated teacher summary
  markdown_report   TEXT,
  created_at        TIMESTAMPTZ DEFAULT now()
);

CREATE INDEX ON results(job_id);
CREATE INDEX ON results(repository_id);
```

### 6.4 `viva_questions`

```sql
CREATE TABLE viva_questions (
  id                UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  job_id            UUID REFERENCES analysis_jobs(id) ON DELETE CASCADE,
  repository_id     UUID REFERENCES repositories(id) ON DELETE CASCADE,
  question_text     TEXT NOT NULL,
  type              TEXT NOT NULL,  -- conceptual|defensive|comprehension|improvement
  difficulty        SMALLINT NOT NULL CHECK (difficulty BETWEEN 1 AND 3),
  target_file       TEXT,
  target_lines      INTEGER[],
  rationale         TEXT,
  model_answer_hint TEXT,
  is_approved       BOOLEAN DEFAULT NULL,  -- null=pending, true=approved, false=rejected
  teacher_note      TEXT,
  created_at        TIMESTAMPTZ DEFAULT now()
);

CREATE INDEX ON viva_questions(job_id);
CREATE INDEX ON viva_questions(type);
```

### 6.5 Chunk Cache (Redis — not Postgres)

```
Key:   llm:chunk:{sha256_hash}
Value: JSON-serialized LLMChunkResult
TTL:   604800 seconds (7 days)
Set:   after successful LLM call, before returning
Get:   before LLM call — skip API call on hit
```

### 6.6 Entity Relationships

```
repositories
    └── analysis_jobs  (1:many)
            └── results       (1:1)
            └── viva_questions (1:many)
```

---

## 7. API Design (Node.js Gateway Layer)

All endpoints prefixed `/api/v1`. Auth via Bearer JWT. Rate limits enforced via Redis token bucket. The Node layer does **not** run analysis — it dispatches to the Python engine or Celery.

### 7.1 `POST /api/v1/repos/analyze`

**Request:**

```http
POST /api/v1/repos/analyze
Authorization: Bearer {jwt}
Content-Type: application/json

{
  "github_url": "https://github.com/owner/repo",
  "options": {
    "viva_count": 10,
    "skip_llm": false,
    "language_hint": null
  }
}
```

**Response — small repo (sync):**

```json
HTTP 200 OK
{
  "job_id": "uuid",
  "mode": "sync",
  "status": "COMPLETE",
  "result_url": "/api/v1/repos/{job_id}/results"
}
```

**Response — large repo (async):**

```json
HTTP 202 Accepted
{
  "job_id": "uuid",
  "mode": "async",
  "status": "PENDING",
  "stream_url": "/api/v1/jobs/{job_id}/stream",
  "result_url": "/api/v1/repos/{job_id}/results"
}
```

**Errors:**

| Code | Condition | Body |
|---|---|---|
| 400 | Invalid GitHub URL format | `{ "error": "INVALID_URL", "message": "..." }` |
| 404 | Repo not found / private | `{ "error": "REPO_NOT_FOUND" }` |
| 422 | Repo too large (> 200 MB) | `{ "error": "REPO_TOO_LARGE", "size_mb": N }` |
| 429 | Rate limit: 10 requests/min/user | `{ "error": "RATE_LIMITED", "retry_after": N }` |

---

### 7.2 `GET /api/v1/jobs/:id/status`

```json
HTTP 200 OK
{
  "job_id": "uuid",
  "status": "ANALYZING",
  "progress_pct": 45,
  "eta_seconds": 38,
  "started_at": "2024-01-15T10:23:00Z",
  "error_detail": null
}
```

---

### 7.3 `GET /api/v1/jobs/:id/stream` (SSE)

```
Content-Type: text/event-stream
Cache-Control: no-cache

event: status
data: {"status":"ANALYZING","progress_pct":30,"module":"static_analyzer"}

event: status
data: {"status":"AGGREGATING","progress_pct":75,"module":"aggregator"}

event: complete
data: {"status":"COMPLETE","result_url":"/api/v1/repos/{job_id}/results"}

event: error
data: {"status":"FAILED","error":"GITHUB_RATE_LIMITED"}
```

---

### 7.4 `GET /api/v1/repos/:job_id/results`

```json
HTTP 200 OK
{
  "job_id": "uuid",
  "repository": {
    "url": "...",
    "languages": { "python": 1200 },
    "total_loc": 1240
  },
  "scores": {
    "composite": 72.4,
    "quality": 68.1,
    "security": 81.0,
    "documentation": 55.3,
    "complexity": 74.2
  },
  "exec_summary": "...",
  "top_findings": [],
  "file_scores": { "app/routes.py": 61.2 },
  "viva_questions": [],
  "markdown_report_url": "/api/v1/repos/{job_id}/report.md"
}
```

---

### 7.5 `PATCH /api/v1/jobs/:job_id/questions/:q_id`

Teacher approval/annotation for a viva question.

```http
PATCH /api/v1/jobs/{job_id}/questions/{question_id}
{
  "is_approved": true,
  "teacher_note": "Good defensive question — ask this first"
}

→ HTTP 200 { "updated": true }
```

---

## 8. Performance + Scaling Strategy

### 8.1 LLM Call Optimization

| Strategy | Implementation Detail |
|---|---|
| Chunk cache | Redis `llm:chunk:{sha256}`, TTL=7 days. ~25–40% cache hit rate for class cohorts. |
| Batch small files | Group files < 800 tokens into single API call. Reduces call count ~40%. |
| Haiku for chunks | `claude-3-5-haiku` for analysis ($0.00025/1K input tokens). Sonnet for viva only. |
| Async concurrency cap | `asyncio.Semaphore(5)` per worker. 3 workers × 5 = 15 parallel LLM calls max. |
| Skip trivial chunks | Chunks with 0 static findings and LOC < 20 skip LLM (pure getters/setters). |
| Prompt caching | Anthropic prompt caching on system prompt. Saves ~30% on repeated system prompt tokens. |

### 8.2 Caching Strategy

| Cache Layer | Key Pattern | TTL |
|---|---|---|
| Chunk LLM results | `llm:chunk:{sha256}` | 7 days |
| GitHub repo metadata | `github:meta:{owner}/{repo}` | 1 hour |
| GitHub file tree | `github:tree:{owner}/{repo}:{sha}` | 24 hours |
| Rate limit counters | `ratelimit:{user_id}:{minute}` | 60 seconds |
| Job status | `job:status:{job_id}` | 5 minutes |

### 8.3 Chunk Deduplication

- **Cross-student dedup:** identical chunk SHA-256 hashes across students (plagiarism) serve cached analysis — no extra LLM cost. Flag identical chunks in report as `POTENTIAL_COPY`.
- **Within-repo dedup:** identical utility functions defined multiple times are analyzed once.

### 8.4 Concurrency Limits

| Resource | Limit + Reasoning |
|---|---|
| Celery workers | 3 replicas, 4 concurrency each = 12 parallel tasks |
| LLM calls per worker | `asyncio.Semaphore(5)` — 5 concurrent calls per worker, 15 total |
| GitHub API calls | `asyncio.Semaphore(3)` per job — GitHub secondary rate limits |
| Static tool subprocesses | `asyncio.Semaphore(4)` per worker — CPU-bound, limit to avoid overload |
| DB connection pool | `pool_size=10, max_overflow=5` per service instance |
| Max jobs per user | 5 concurrent active jobs via Redis counter |

### 8.5 Scaling Milestones

| Load | Bottleneck | Solution |
|---|---|---|
| < 10 repos/hour | None | MVP: 1 VM, Docker Compose |
| 10–100 repos/hour | LLM API rate limits | Increase Semaphore, upgrade Anthropic rate-limit tier |
| 100–500 repos/hour | Celery workers + DB write throughput | Horizontal scale workers, read replicas, PgBouncer |
| > 500 repos/hour | Full distributed system | K8s, per-language queues, S3 for reports, CDN |

---

## 9. MVP vs Future Scope

### 9.1 MVP — Required for Launch

| Feature | Specification |
|---|---|
| GitHub URL input + validation | Full. Reject invalid, private, too-large repos. |
| Sync analysis (< 50 files) | Full. Return results in single HTTP response. |
| Async analysis (>= 50 files) | Full. Celery + RabbitMQ. SSE progress stream. |
| Static analysis (Python + JS) | Pylint, Radon, ESLint, Bandit, Semgrep. Java/Go are future. |
| Security scanning | `detect-secrets` + `pip-audit`/`npm-audit` + Semgrep OWASP rules. |
| LLM chunk analysis | `claude-3-5-haiku`. Structured JSON output. Cache in Redis. |
| Result aggregation | Normalize + dedup + composite score. Full as specified. |
| Viva questions | 10 questions per repo, 4 types, validation, teacher approval API. |
| Report output | JSON + Markdown. No PDF in MVP. |
| API (Node.js) | 5 endpoints as specified. JWT auth. Rate limiting. |
| Database | All 4 tables as specified. |
| Docker Compose deployment | Single `docker-compose.yml` for all services. |

### 9.2 Future Scope — Post-MVP

| Feature | Notes |
|---|---|
| PDF report generation | `playwright` headless print-to-PDF. Adds ~500ms per report. |
| Java / Go static analysis | PMD, staticcheck. Module is ready — just add tools. |
| Plagiarism detection | Compare chunk hashes across jobs within a course. Jaccard similarity on AST node sequences. |
| LLM-based plagiarism | Embed all file summaries per course, cosine similarity clustering. |
| Course management | `courses` table, student submissions grouped by course, batch analysis. |
| Teacher dashboard UI | React SPA. Out of scope for backend MVP. |
| Commit history analysis | Full clone, blame analysis, contribution patterns. |
| Webhook notifications | POST to teacher's configured URL on completion. Simple Celery task addition. |
| Multi-LLM support | Abstract LLM client interface. Add OpenAI GPT-4o as fallback. |
| RBAC | Teacher vs admin roles. Currently all authenticated users are equal. |
| S3 report storage | Presigned URLs for reports. Required at scale. |
| Kubernetes deployment | Helm chart for production. Required for > 100 repos/hour. |

---

## 10. Environment Variables + Startup Checklist

### 10.1 Required Environment Variables

| Variable | Service | Value / Notes |
|---|---|---|
| `ANTHROPIC_API_KEY` | analysis-engine, celery-worker | Anthropic API key |
| `GITHUB_TOKEN` | analysis-engine, celery-worker | GitHub PAT with `repo:read` scope |
| `DATABASE_URL` | all Python services | `postgresql+asyncpg://user:pass@postgres:5432/analyzer` |
| `REDIS_URL` | all services | `redis://redis:6379/0` |
| `RABBITMQ_URL` | all Python services | `amqp://guest:guest@rabbitmq:5672//` |
| `JWT_SECRET` | api-gateway | Strong random string, min 32 chars |
| `CELERY_BROKER_URL` | celery-worker | Same as `RABBITMQ_URL` |
| `CELERY_RESULT_BACKEND` | celery-worker | `redis://redis:6379/1` |
| `ANALYSIS_ENGINE_URL` | api-gateway | `http://analysis-engine:8000` |
| `MAX_REPO_SIZE_MB` | analysis-engine | `200` (default) |
| `LLM_CONCURRENCY` | analysis-engine | `5` (default) |

### 10.2 Developer Startup Checklist

```bash
# 1. Clone and configure
git clone <repo>
cd <repo>
cp .env.example .env
# Fill in ANTHROPIC_API_KEY and GITHUB_TOKEN in .env

# 2. Start all services
docker compose up -d

# 3. Run DB migrations
docker compose exec analysis-engine alembic upgrade head

# 4. Smoke test (sync — small repo)
curl -X POST http://localhost:3000/api/v1/repos/analyze \
  -H "Authorization: Bearer {token}" \
  -H "Content-Type: application/json" \
  -d '{"github_url": "https://github.com/owner/small-repo"}'

# 5. Monitor
open http://localhost:15672   # RabbitMQ dashboard (guest/guest)
open http://localhost:5555    # Flower — Celery task monitor
```

---

> **This document is implementation-ready.** Each module has defined inputs, outputs, dependencies, and logic. Developers can begin coding any module independently using the contracts defined above.
