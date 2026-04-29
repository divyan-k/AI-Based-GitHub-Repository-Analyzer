# GitHub Repository Analyzer — Cursor Build Plan

> AI-Powered Student Project Evaluation System | Production-Grade MVP

---

## 📋 Blueprint Summary

This system analyzes GitHub repositories for code quality, security, and generates viva questions for university evaluations. It uses a **6-service architecture**: Node.js API gateway, Python FastAPI analysis engine, Celery async workers, PostgreSQL, Redis, and RabbitMQ.

**Core flow:** GitHub URL → Ingest → Chunk → Static Analysis + LLM Analysis → Aggregate → Viva Questions + Report

---

## 🗂️ Project Structure to Generate in Cursor

Ask Cursor to scaffold this directory structure first:

```
github-analyzer/
├── api-gateway/                  # Node.js 20 + Express 5
│   ├── src/
│   │   ├── routes/
│   │   │   ├── analyze.js
│   │   │   ├── jobs.js
│   │   │   └── questions.js
│   │   ├── middleware/
│   │   │   ├── auth.js           # JWT verification
│   │   │   └── rateLimit.js      # Redis token bucket
│   │   ├── services/
│   │   │   ├── engineClient.js   # HTTP to analysis-engine
│   │   │   └── celeryDispatch.js # Job dispatch
│   │   ├── sse/
│   │   │   └── jobStream.js      # SSE /jobs/:id/stream
│   │   └── app.js
│   ├── prisma/
│   │   └── schema.prisma
│   ├── package.json
│   └── Dockerfile
│
├── analysis-engine/              # Python 3.12 + FastAPI
│   ├── app/
│   │   ├── modules/
│   │   │   ├── ingestion.py      # GitHub clone + tree API
│   │   │   ├── chunker.py        # tree-sitter AST chunking
│   │   │   ├── static_analyzer.py # pylint/bandit/eslint etc.
│   │   │   ├── security_scanner.py # detect-secrets + CVE scan
│   │   │   ├── llm_processor.py  # Claude API calls + caching
│   │   │   ├── aggregator.py     # Normalize + score + dedup
│   │   │   ├── viva_engine.py    # Question generation
│   │   │   └── report_generator.py
│   │   ├── schemas/
│   │   │   ├── finding.py        # Pydantic models
│   │   │   ├── chunk.py
│   │   │   └── report.py
│   │   ├── worker.py             # Celery app + task definitions
│   │   ├── db.py                 # SQLAlchemy async setup
│   │   ├── cache.py              # Redis client
│   │   └── main.py               # FastAPI app
│   ├── alembic/
│   │   └── versions/
│   ├── requirements.txt
│   └── Dockerfile
│
├── docker-compose.yml
├── .env.example
└── README.md
```

---

## 🚀 Phase-by-Phase Build Plan

---

### Phase 1 — Infrastructure Setup (Day 1)

**Goal:** All services running locally via Docker Compose with health checks passing.

**Cursor Prompts:**

```
1. Create docker-compose.yml with these services:
   - api-gateway (Node 20, port 3000)
   - analysis-engine (Python 3.12, port 8000)
   - celery-worker (same image as analysis-engine, command: celery -A app.worker worker, 3 replicas)
   - celery-beat (same image, command: celery -A app.worker beat)
   - flower (mher/flower, port 5555)
   - postgres:16 with volume pgdata
   - redis:7-alpine
   - rabbitmq:3.13-management (port 15672)
   Include health checks for postgres and rabbitmq.
   Add a shared "analyzer-net" network.
```

```
2. Create .env.example with all required variables:
   ANTHROPIC_API_KEY, GITHUB_TOKEN, DATABASE_URL, REDIS_URL,
   RABBITMQ_URL, JWT_SECRET, CELERY_BROKER_URL, CELERY_RESULT_BACKEND,
   ANALYSIS_ENGINE_URL, MAX_REPO_SIZE_MB=200, LLM_CONCURRENCY=5
```

```
3. Create analysis-engine/requirements.txt with:
   fastapi==0.115, uvicorn, sqlalchemy[asyncio], asyncpg, alembic,
   celery[rabbitmq]==5.4, redis, httpx==0.27, pygit2==1.14,
   pygments==2.18, tree-sitter==0.23, tree-sitter-python,
   tree-sitter-javascript, tree-sitter-java, tree-sitter-go,
   anthropic, bandit, pylint, radon, detect-secrets, pip-audit,
   semgrep, jinja2, pydantic==2.x
```

**Deliverable:** `docker compose up -d` starts all 8 containers successfully.

---

### Phase 2 — Database + Migrations (Day 1–2)

**Goal:** All 4 tables created in PostgreSQL via Alembic.

**Cursor Prompts:**

```
1. Create analysis-engine/app/db.py:
   - Async SQLAlchemy engine using DATABASE_URL env var
   - AsyncSession factory
   - Base declarative class
   - All 4 ORM models: Repository, AnalysisJob, Result, VivaQuestion
   Use the exact schema from this spec:
   [paste Section 6 table definitions from blueprint]
```

```
2. Set up Alembic in analysis-engine/:
   - alembic init alembic
   - Configure alembic.ini to use DATABASE_URL from env
   - Create initial migration for all 4 tables
   - Include UUID default, JSONB columns, indexes, and updated_at trigger
```

```
3. Create Prisma schema in api-gateway/prisma/schema.prisma
   mirroring the same 4 tables (read-only access pattern for gateway).
   Run: npx prisma generate
```

**Deliverable:** `alembic upgrade head` creates all tables with indexes.

---

### Phase 3 — GitHub Ingestion Module (Day 2–3)

**File:** `analysis-engine/app/modules/ingestion.py`

**Cursor Prompts:**

```
1. Create ingestion.py — RepoIngester class with method: async def ingest(url: str, job_id: str) -> RepoManifest

   Logic:
   - Validate URL with regex: github.com/{owner}/{repo}
   - Call GitHub API HEAD to confirm repo exists (use GITHUB_TOKEN)
   - GET /repos/{owner}/{repo} — check size_kb, file_count
   - If size_kb > 204800 or file_count > 10000: raise RepoTooLargeError
   - If file_count < 50: shallow clone via pygit2 to /tmp/{job_id}/
   - Else: use GitHub Trees API GET /repos/{owner}/{repo}/git/trees/HEAD?recursive=1
   - Walk file tree: skip node_modules, .git, vendor/, dist/
   - Detect language per file using pygments.lexers.guess_lexer_for_filename()
   - Parse dep_graph from requirements.txt / package.json / go.mod / pom.xml
   - Compute total_loc (line count per file)
   - Return RepoManifest Pydantic model

   Size thresholds:
   SMALL: < 50 files AND < 500 LOC → sync
   MEDIUM: 50–500 files → async single job
   LARGE: > 500 files → async chunked parallel
   REJECT: > 200MB or > 10,000 files → 422
```

```
2. Create analysis-engine/app/schemas/manifest.py with Pydantic models:
   - RepoManifest: { files[], languages{}, dep_graph, total_loc, size_bytes, size_class }
   - FileEntry: { path, language, loc, content? }
```

**Deliverable:** Unit test — ingest a small public GitHub repo and return valid RepoManifest.

---

### Phase 4 — File Classifier + Chunker (Day 3)

**File:** `analysis-engine/app/modules/chunker.py`

**Cursor Prompts:**

```
1. Create chunker.py — RepoChunker class with method: chunk(manifest: RepoManifest) -> ChunkManifest

   Logic:
   - ANALYZERS routing dict mapping language → list of tool names
   - Use tree-sitter to parse each file into function/class AST nodes
   - Each top-level function or class = one chunk
   - Fallback: if tree-sitter fails, use 80-line sliding window with 10-line overlap
   - Chunk size cap: if chunk > 200 lines, split at inner method level; hard-split at 200
   - Prepend 5-line header to each chunk: filename, language, class context, top 5 imports
   - Compute SHA-256 hash of raw chunk content (before header injection)
   - Skip docs files entirely; route config files to semgrep only

   Return ChunkManifest with list of Chunk objects:
   { id, file, lang, start_line, end_line, content, hash, type, analyzers[] }
```

**Deliverable:** Chunk a 200-line Python file; verify AST split produces correct chunks with headers.

---

### Phase 5 — Static Analyzer (Day 4)

**File:** `analysis-engine/app/modules/static_analyzer.py`

**Cursor Prompts:**

```
1. Create static_analyzer.py — StaticAnalyzer class with:
   async def analyze(manifest: RepoManifest, repo_path: str) -> List[RawFinding]

   - Run tools in parallel via asyncio.gather() with asyncio.Semaphore(4)
   - Each tool runs as subprocess with --format json flag
   - Tools: pylint, radon, bandit (Python); eslint (JS/TS); semgrep (all)
   - Timeout: 120s per tool; on timeout mark as PARTIAL
   - Normalize all outputs to RawFinding schema:
     { tool, file, line, rule_id, message, severity }
   - Radon: flag CC >= 10 as HIGH, CC >= 20 as CRITICAL
   - Store pylint_score (0-10) separately
```

```
2. Create analysis-engine/app/schemas/finding.py:
   - RawFinding Pydantic model
   - Finding (normalized): { id, file, line_start, line_end, category, severity,
     message, confidence, sources[], trust_level }
   - Severity enum: CRITICAL | HIGH | MEDIUM | LOW | INFO
   - Category enum: security | quality | complexity | documentation | style
```

**Deliverable:** Run static analysis on a sample Python file; get normalized RawFinding list.

---

### Phase 6 — Security Scanner (Day 4–5)

**File:** `analysis-engine/app/modules/security_scanner.py`

**Cursor Prompts:**

```
1. Create security_scanner.py — SecurityScanner class with:
   async def scan(repo_path: str, dep_graph: dict) -> List[SecurityFinding]

   4 layers:
   Layer 1: detect-secrets scan --all-files --json → catch API keys/tokens
   Layer 2: pip-audit (Python) or npm audit (Node) → CVE list with CVSS scores
   Layer 3: semgrep with rulesets p/owasp-top-ten, p/xss, p/sql-injection, p/jwt, p/secrets
   Layer 4: LLM logic audit (placeholder for Phase 8 — call with file summaries)

   Severity mapping:
   CVSS 9.0-10.0 → CRITICAL (weight 25)
   CVSS 7.0-8.9  → HIGH (weight 12)
   CVSS 4.0-6.9  → MEDIUM (weight 5)
   CVSS 0.1-3.9  → LOW (weight 2)
   Secrets found → CRITICAL (weight 25)
```

---

### Phase 7 — LLM Chunk Processor (Day 5–6)

**File:** `analysis-engine/app/modules/llm_processor.py`

**Cursor Prompts:**

```
1. Create llm_processor.py — LLMProcessor class with:
   async def process_chunk(chunk: Chunk, static_findings: List[RawFinding]) -> LLMChunkResult

   - Check Redis cache: key = llm:chunk:{chunk.hash}, TTL 7 days
   - If cache hit: return cached result immediately
   - Model: claude-3-5-haiku-20241022 for chunks
   - Use Anthropic tool_use for strict JSON schema output
   - System prompt: [exact text from Section 3.1 of blueprint]
   - User message template: [exact template from Section 3.1]
   - Inject static_findings for this chunk's line range as [STATIC CONTEXT]
   - asyncio.Semaphore(5) for concurrency
   - Retry on 429: exponential backoff 2s/4s/8s, max 3 retries
   - On timeout (>30s): 2 retries, then mark chunk FAILED
   - On success: store result in Redis before returning

   Output JSON schema (enforce via tool_use):
   { issues[], summary, doc_score, complexity_note, viva_seeds[] }
   [Full schema from Section 3.2 of blueprint]
```

```
2. Create analysis-engine/app/cache.py:
   - Redis async client using REDIS_URL
   - Helper: async get_chunk_cache(hash) -> LLMChunkResult | None
   - Helper: async set_chunk_cache(hash, result) with 7-day TTL
   - Helper: async get_job_status(job_id) -> dict | None
```

**Deliverable:** Process one code chunk through Claude API; verify structured JSON response and Redis caching.

---

### Phase 8 — Result Aggregator (Day 6)

**File:** `analysis-engine/app/modules/aggregator.py`

**Cursor Prompts:**

```
1. Create aggregator.py — ResultAggregator class with:
   aggregate(raw_findings, llm_results, security_findings, manifest) -> AggregatedResult

   - Normalize all sources to shared Finding schema
   - Dedup key: (file, category, overlapping_line_range)
     Overlap check: max(start1,start2) <= min(end1,end2)
   - Merge rule: keep highest severity; keep LLM message (richer); collect all source tools
   - Conflict rule: static tools are severity floor; LLM may escalate, never reduce
   - Trust levels:
     STATIC_ONLY → confidence 1.0
     LLM_CORROBORATED → confidence 0.95
     LLM_ONLY → use model-returned confidence

   Scoring:
   WEIGHTS = {CRITICAL:25, HIGH:12, MEDIUM:5, LOW:2, INFO:0}
   file_score = max(0, 100 - sum(WEIGHTS[f.severity] * f.confidence for f in findings) / max(loc/100, 1))
   repo_score = weighted avg of file scores (weight = file_loc / total_loc)
   doc_score = (documented_functions / total_functions) * 100, check README > 200 words
```

---

### Phase 9 — Viva Question Engine (Day 7)

**File:** `analysis-engine/app/modules/viva_engine.py`

**Cursor Prompts:**

```
1. Create viva_engine.py — VivaEngine class with:
   async def generate(aggregated_result, manifest, viva_count=10) -> List[VivaQuestion]

   Input sources:
   - viva_seeds from LLM chunk results
   - Top 10 findings sorted by severity
   - manifest.languages for vocabulary tailoring
   - manifest.dep_graph for framework questions

   4 question types: conceptual | defensive | comprehension | improvement
   Model: claude-3-5-sonnet-20241022

   System prompt + user message template: [exact from Section 4.3]

   Validation filters:
   - Reject if < 15 words
   - Reject if doesn't end with '?'
   - Reject if invalid type or difficulty
   - Semantic dedup: embed with text-embedding-3-small, cosine_similarity > 0.92 → discard lower difficulty
   - Balance: min 1 question per type when >= 4 total
   - Min 5 questions total; if < 5, retry with temperature=0.9
   - Max 20 questions; truncate keeping highest difficulty per type
```

---

### Phase 10 — Celery Workers + Async Job System (Day 7–8)

**File:** `analysis-engine/app/worker.py`

**Cursor Prompts:**

```
1. Create worker.py — Celery app with 4 tasks:

   @app.task(bind=True, acks_late=True, max_retries=3)
   def analyze_repo(self, job_id, repo_url, options):
       # Orchestrator: run ingestion → static → security → dispatch chord

   @app.task(bind=True, acks_late=True, max_retries=3)
   def process_chunk(self, job_id, chunk_dict):
       # Check Redis cache → call LLM → write result → return

   @app.task
   def aggregate_results(results, job_id):
       # Chord callback: pull all chunk results → run aggregator → write to postgres

   @app.task
   def generate_report(job_id):
       # Run viva engine → compile report → update job status → emit SSE

   Celery config:
   - broker: RABBITMQ_URL
   - result_backend: REDIS_URL (db=1)
   - task_serializer: json
   - acks_late: True (for crash recovery)
   - dead letter: route failed tasks to dlq.analysis after 3 requeues

   Retry strategy per failure type (from Section 5.4 of blueprint):
   - LLM 429: 3 retries, exp backoff 2/4/8s + jitter
   - LLM timeout: 2 retries, 5s delay → mark chunk FAILED
   - GitHub 403/429: 3 retries, 60s delay
   - DB write fail: 3 retries, 1s delay
```

```
2. Implement Celery chord pattern for large repos:
   chord(
     [process_chunk.s(job_id, chunk) for chunk in chunks],
     aggregate_results.s(job_id)
   )(generate_report.si(job_id))
```

**Deliverable:** Submit a medium repo job; verify SSE progress events flow through.

---

### Phase 11 — FastAPI Analysis Engine Routes (Day 8)

**File:** `analysis-engine/app/main.py`

**Cursor Prompts:**

```
1. Create FastAPI app with these endpoints:

   POST /analyze
   - Accept: { github_url, options }
   - Run sync analysis for SMALL repos (<50 files, <500 LOC)
   - For larger repos: dispatch Celery analyze_repo task, return job_id
   - Return AnalyzeResponse with job_id, mode (sync|async), status

   POST /internal/chunk
   - Internal-only endpoint (Docker network, no auth)
   - Process a single chunk: called by celery-worker
   - Return LLMChunkResult

   GET /internal/job/{job_id}/progress
   - Return job progress for SSE emission

   Add middleware:
   - CORS for api-gateway only
   - Request logging with job_id
   - Error handler returning structured JSON
```

---

### Phase 12 — Node.js API Gateway (Day 9)

**Cursor Prompts:**

```
1. Create api-gateway/src/app.js with Express 5:
   - Mount all routers
   - JWT auth middleware (verify Bearer token on all /api/v1 routes)
   - Redis rate limiting: 10 requests/min/user (token bucket)
   - Error handling middleware
   - Graceful shutdown handler
```

```
2. Create api-gateway/src/routes/analyze.js:

   POST /api/v1/repos/analyze
   - Validate request body (github_url required, options optional)
   - Forward to analysis-engine POST /analyze
   - Small repo (sync): HTTP 200 with result_url
   - Large repo (async): HTTP 202 with stream_url + result_url
   - Error codes: 400 INVALID_URL, 404 REPO_NOT_FOUND, 422 REPO_TOO_LARGE, 429 RATE_LIMITED
```

```
3. Create api-gateway/src/routes/jobs.js:

   GET /api/v1/jobs/:id/status → query postgres via Prisma
   GET /api/v1/jobs/:id/stream → SSE endpoint
     - Connect to Redis pub/sub channel job:{id}:events
     - Forward events as SSE: status, complete, error event types
     - Send heartbeat every 15s to keep connection alive
     - Close on complete/error event
```

```
4. Create api-gateway/src/routes/questions.js:

   GET /api/v1/repos/:job_id/results → query postgres, return full result payload
   PATCH /api/v1/jobs/:job_id/questions/:q_id → update is_approved + teacher_note
```

**Deliverable:** Full API smoke test — POST analyze URL, poll SSE, GET results.

---

### Phase 13 — Report Generator (Day 9–10)

**File:** `analysis-engine/app/modules/report_generator.py`

**Cursor Prompts:**

```
1. Create report_generator.py — ReportGenerator class:

   async def generate(aggregated_result, viva_questions, manifest) -> ReportPayload

   - JSON report: serialize AggregatedResult + questions
   - Markdown report: Jinja2 template with sections:
     Overview | Quality Score | Security Findings | Documentation Score |
     File-level Breakdown | Viva Questions
   - LLM executive summary: one claude-3-5-haiku call
     Prompt: "Write a 3-paragraph executive summary for a teacher.
     Cover: what the project does, code quality highlights, main concerns."
     Input: top 10 findings + repo stats

   Skip PDF generation (future scope).
```

---

### Phase 14 — Integration Testing + E2E (Day 10)

**Cursor Prompts:**

```
1. Create tests/test_integration.py:

   Test 1 — Small repo sync:
   POST /api/v1/repos/analyze with a known small public GitHub repo
   Assert: HTTP 200, status=COMPLETE, result_url present
   GET result_url → assert scores present, viva_questions >= 5

   Test 2 — Invalid URL:
   POST with "https://github.com/notarealuser999/notarepo999"
   Assert: HTTP 404 REPO_NOT_FOUND

   Test 3 — Rate limit:
   POST 11 requests in 60 seconds with same JWT
   Assert: 11th request returns HTTP 429

   Test 4 — SSE stream:
   POST a medium repo → get job_id
   Connect SSE stream → collect events
   Assert: receives status events and final complete event

   Test 5 — Cache hit:
   Analyze same repo twice
   Assert: second call faster (Redis cache hit logged)
```

```
2. Create tests/test_units.py:
   - test_chunker: verify AST chunking of sample Python file
   - test_aggregator: verify dedup of overlapping findings
   - test_scoring: verify score formula with known inputs
   - test_viva_validation: verify question filters (word count, question mark, type)
```

---

## ⚠️ Key Implementation Notes for Cursor

### Critical Constraints
- **Never exceed 6,000 tokens per LLM API call** (leaves room for system prompt + response)
- **asyncio.Semaphore(5)** — max concurrent LLM calls per worker
- **acks_late=True** on all Celery tasks — enables crash recovery via RabbitMQ requeue
- **SHA-256 chunk hash** must be computed on raw content BEFORE header injection
- **Static tools are severity floor** — LLM can escalate but never reduce severity
- **LLM_ONLY findings** use model-returned confidence; don't override to 1.0

### LLM Model Selection
| Use Case | Model |
|---|---|
| Chunk analysis | `claude-3-5-haiku-20241022` |
| Viva question generation | `claude-3-5-sonnet-20241022` |
| File/repo summaries | `claude-3-5-haiku-20241022` |
| Security logic audit | `claude-3-5-haiku-20241022` |

### Redis Key Patterns
```
llm:chunk:{sha256}          TTL: 7 days
github:meta:{owner}/{repo}  TTL: 1 hour
github:tree:{owner}/{repo}:{sha}  TTL: 24 hours
ratelimit:{user_id}:{minute}  TTL: 60 seconds
job:status:{job_id}         TTL: 5 minutes
```

### Job Status Machine
```
PENDING → INGESTING → ANALYZING → AGGREGATING → REPORT_GENERATION → COMPLETE
                                                                    → FAILED
                                                                    → PARTIAL
```

---

## 📅 Recommended Cursor Session Order

| Day | Sessions | Deliverable |
|---|---|---|
| 1 | Phases 1–2 | Docker stack + DB migrations running |
| 2–3 | Phases 3–4 | Ingestion + chunking pipeline |
| 4–5 | Phases 5–6 | Static + security analysis |
| 5–6 | Phase 7 | LLM processor with Redis cache |
| 6 | Phase 8 | Aggregator + scoring formula |
| 7 | Phase 9 | Viva question engine |
| 7–8 | Phase 10 | Celery workers + chord pattern |
| 8–9 | Phases 11–12 | FastAPI + Node.js gateway |
| 9–10 | Phases 13–14 | Report generator + integration tests |

---

## 🔧 Cursor-Specific Tips

1. **Open the blueprint doc** alongside each phase — Cursor works best when you paste the exact section specs directly into the prompt.
2. **Use `@codebase`** after Phase 3 onwards — Cursor can see the schemas/models you've built and auto-import them.
3. **Generate schemas first** (Phase 2) before any module — every module imports from `app/schemas/`.
4. **Test each phase independently** before moving to the next — the pipeline is strictly sequential.
5. For the **Celery chord** in Phase 10, paste the exact chord syntax from Section 5.2 of the blueprint — Cursor handles Celery patterns well with concrete examples.

---

*Blueprint source: `github_analyzer_blueprint.docx` | Build plan generated for Cursor IDE*
