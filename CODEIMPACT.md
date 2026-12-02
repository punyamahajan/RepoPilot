# CodeImpact AI

CodeImpact extends the existing RepoPilot project with repository change analysis. Everything — repository Q&A, change-impact analysis, model settings, and RepoPilot's Week 3–5 evaluation results — is on one page at **http://127.0.0.1:5050/**. (The earlier standalone FastAPI + React service in `codeimpact/api.py` and `codeimpact/frontend` still works for development, see below, but is no longer started by Docker Compose.)

## Start locally

Start Docker Desktop and Ollama, then run from PowerShell:

```powershell
cd C:\code\RepoPilot
ollama pull codellama
ollama pull nomic-embed-text
powershell -ExecutionPolicy Bypass -File codeimpact/start.ps1
```

The models only need downloading once. If Ollama is not running, use `ollama serve` in a separate terminal. Open **http://127.0.0.1:5050/**. Subsequent runs can use `codeimpact/start.ps1 -NoBuild` when source has not changed. The dashboard mounts the source folders, so after a code change `docker compose restart dashboard` is enough. Stop with `docker compose stop`. Reports, cloned repositories and the semantic index are kept in `.codeimpact/`; the unlock key for a remembered API key is in the `codeimpact-keys` volume, so do not use `down -v` if you want to keep it.

All published ports listen on 127.0.0.1 only. The ingestion (5001) and RepoPilot app (5000) ports exist only for local debugging; if another program already uses one of them, `start.ps1` publishes on a free port instead (or set `INGESTION_HOST_PORT` / `APP_HOST_PORT` yourself, e.g. `$env:INGESTION_HOST_PORT=5011; docker compose up -d`).

## Models, API keys and live repositories (unified dashboard on :5050)

- **Model settings** (top of the Live Workspace): pick Local Ollama, OpenAI, Anthropic Claude, Google Gemini, Groq, OpenRouter, or any OpenAI-compatible endpoint, paste an API key, press **List** to see the models that key can use (or type any model name), then **Save & Use**. Q&A and AI impact review both use this choice. The key is held in server memory for your browser session only and is never returned to the page, logged, or written to reports. Tick **Remember on this computer** to keep it encrypted in `.codeimpact/credentials.enc` (git-ignored). The encryption key is stored apart from the project: in the system credential store (Windows Credential Manager, macOS Keychain) when CodeImpact runs directly, or in the `codeimpact-keys` Docker volume, so a copied or committed project folder holds nothing usable. A plain-text `credentials.json` from an older version is encrypted and deleted on start. **Forget key** deletes both. The dashboard listens on 127.0.0.1 only, so other machines on your network cannot use a saved key. Keys can also come from `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `GEMINI_API_KEY`, `GROQ_API_KEY` or `OPENROUTER_API_KEY`.
- **Ask** answers with the selected model only. Tick **Compare benchmark models** to also run codellama, starcoder2 and qwen2.5-coder through Ollama side by side, as before.
- **Live repository URL**: paste `https://github.com/owner/repo` (optionally `/tree/<branch>`, or a branch name) and press **Clone & Analyze**. CodeImpact shallow-clones it into `.codeimpact/repos/` and makes it the active repository; pressing it again pulls the latest commit. Private repositories need an access token, which is used for that one Git command and not stored. A clone larger than 500 MB is removed again and at most 10 repositories are kept (`CODEIMPACT_MAX_CLONE_MB`, `CODEIMPACT_MAX_CLONES`); remove one with the × on its chip. In **Git changes** mode, set **Compare against** to `HEAD~1` to analyze the latest commit of a cloned repository.
- Absolute Python imports are resolved from every ancestor folder, so monorepos such as `backend/app/...` produce a full dependency graph.
- Semantic retrieval still uses Ollama embeddings (`nomic-embed-text`). Without Ollama, reports fall back to keyword evidence automatically.

## Use the application

1. Leave repository as `.` to analyze RepoPilot, or select a subdirectory such as `data/codeimpact_demo`. The overview shows source/test/documentation coverage.
2. Choose Describe (natural-language change or code snippet), Paste diff, Select file, or Git changes. Git changes compares staged, unstaged, and untracked supported files against HEAD.
3. Select semantic retrieval and AI reasoning as needed, then Analyze impact. First indexing embeds source chunks; subsequent jobs reuse unchanged Chroma vectors.
4. The report is one scrolling page (Impact map, Tests & fixes, AI reasoning, Source evidence) with jump links at the top. In the impact map, click a file to see a source-backed dependency path, API routes, risk reasons, and symbols in scope. When CodeImpact had to guess the changed files from a description, the first column is labelled **Best guess**; use Select file or Paste diff for an exact answer.
5. Review proposed fixes and recommended tests. AI findings point at real code (a quote or line range that is checked against the repository); findings that make a claim about the existing code are tagged **verify this claim**, and discarded findings can be expanded to see why they were dropped. Related semantic candidates are explicitly unconfirmed.
6. Export Markdown, or reopen any saved report from **Recent reports** in the report header. The header also shows the repository, time, Git range and AI model of the report. JSON is available at `/api/reports/{id}`.
7. Tick **Watch repository** (next to AI reasoning) for automatic analysis after edits settle. It observes future changes to the active repository, compares them with HEAD, uses graph/keyword (and semantic, if ticked) evidence without AI to avoid repeated model calls, and new reports appear on the page automatically. Run Analyze with AI reasoning when ready.

The repository is mounted read-only. The analyzer never edits it and the web API never executes tests or model-generated commands. The CLI has an explicit `--run-tests` option for a trusted repository.

## Architecture and implementation

```text
React dashboard / CLI / PR workflow
                  |
             FastAPI job queue
                  |
  Git diff + source/test/doc snapshot
                  |
       AST + module dependency graph
                  |                 
  Function/line chunks -> Ollama embeddings -> persistent Chroma
                  |                            |
       reverse dependency traversal + semantic retrieval
                  |
          LangChain prompt -> Code Llama via Ollama
                  |
    citation validation + conservative risk rules
                  |
       impact map + tests + Markdown / JSON report
```

`codeimpact/repository.py` handles bounded reads, .gitignore, symlink exclusion, Git comparisons, and chunks with line references. `graph.py` resolves Python imports and imported calls, JavaScript/TypeScript relative imports, literal file references, and Python API routes. `retrieval.py` keeps persistent Chroma vectors; it uses Ollama's `/api/embed` and an explicit keyword baseline. `engine.py` merges dependency paths, retrieval evidence, risk signals, and validated AI suggestions. `api.py` provides a serialized background job queue, persistent reports, and a debounced watcher. The UI uses React with locally built Vite assets.

Risk is deliberately transparent: security/payment/migration names, API handlers, and broad downstream reach elevate a component to High; other executable code is Medium; tests/docs are Low. These are review-priority heuristics, not proof of a defect. AI risks are shown separately from the deterministic report risk.

### Coverage boundaries

- Supported source, documentation, and configuration extensions are listed in `repository.py`. Dependency parsing is strongest for Python; JS/TS imports are pattern-based. Other languages are searchable but do not have full compiler dependency resolution.
- Default limits: 2,500 files and 250 KB per file, with excluded/skipped files reported. Generated directories, binaries, `.env` files, keys, the existing vector index, and lock files are excluded. Long/minified source lines are shortened for embedding context; AST parsing uses original text.
- Paths in a pasted diff are resolved against the chosen repository; the diff is analyzed as a proposal and is never applied. Use Git changes for deleted files to retain base-revision dependency edges.
- API routes and symbols are candidates within impacted files. File dependencies do not prove that every symbol changes.
- No static graph or RAG pipeline can guarantee all possible runtime effects. Dynamic loading, reflection, event buses, external APIs, and implicit service contracts can be missed.
- AI findings must reference existing evidence IDs and point at real code in the cited file: a quote that matches the source (allowing re-indentation and small copy errors) or a line range inside the evidence. The report always shows the real source lines. For better results with small local models, the AI review runs one short prompt per most-affected consumer file (up to three) containing the changed lines and that file's usage, and merges repeated points. This validates citation integrity, not the factual correctness of every sentence: a model can cite the right code and still reason wrongly. Human review is required.
- Ask answers from up to six retrieved code excerpts: semantic matches from the index an earlier analysis built (only chunks whose code is unchanged) plus keyword matches, and shows them as `file:line` sources. For any repository other than RepoPilot itself, Ask never falls back to the RepoPilot index.
- Failed embeddings or generation are surfaced in the report. Graph/keyword results remain available and are never represented as successful AI analysis.
- Reports are tied to a content fingerprint; reopening a report shows its historical snapshot, not a newly analyzed repository state. Jobs are in memory and reset on restart; completed reports persist.
- The local service has no multi-user authentication. It binds to localhost in Compose. Do not expose it publicly without authentication and an explicit repository access policy.

## CLI and reproducibility

Use a separate Python environment to preserve existing dependencies:

```powershell
python -m venv .codeimpact/venv
.codeimpact/venv/Scripts/python -m pip install -r codeimpact/requirements.txt
.codeimpact/venv/Scripts/python -m codeimpact.cli --repo . --file app/ollama_client.py --description "Change response metadata"
.codeimpact/venv/Scripts/python -m codeimpact.cli --repo . --git --no-semantic --no-llm
.codeimpact/venv/Scripts/python -m codeimpact.cli --repo . --git --base main --head HEAD --run-tests
.codeimpact/venv/Scripts/python -m codeimpact.evaluate --semantic
```

An existing project environment works too: replace `.codeimpact/venv/Scripts/python` with `.venv/Scripts/python`. Tests: `python -m unittest discover -s tests` and `python -m pytest codeimpact/tests data/codeimpact_demo/tests -q` (CI runs these; `python -m pytest tests` works as well).

The standalone React UI (optional, not started by Compose): `cd codeimpact/frontend`, `npm ci`, `npm run build`; then run `.codeimpact/venv/Scripts/python -m uvicorn codeimpact.api:app --host 127.0.0.1 --port 5070` from the root. `npm run dev` proxies API calls to port 5070. Like the dashboard, it only answers to `localhost`/`127.0.0.1` (add others with `CODEIMPACT_ALLOWED_HOSTS`).

For a container CLI using the checked-out project:

```powershell
docker compose exec -w /workspace codeimpact python -m codeimpact.cli --repo . --file app/ollama_client.py --no-semantic --no-llm --output /state/cli-report
docker compose exec -w /workspace codeimpact python -m pytest -p no:cacheprovider codeimpact/tests data/codeimpact_demo/tests -q
```

The CLI runs only traced Python test files using `python -m pytest -- <paths>` with no shell. JavaScript and other test frameworks are recommended for manual execution. Do not run repository tests unless you trust the repository, since tests are executable code.

## Evaluation

`codeimpact/evaluation/cases.json` contains ten hand-labelled changes covering authentication policy, registration, password reset, fees, checkout, and reporting. The executable fixture is `data/codeimpact_demo`. The same cases are used for keyword top-5 retrieval, reverse dependency analysis, and optionally graph-plus-semantic candidates.

Precision = TP / predicted affected files. Recall = TP / expected affected files. F1 = 2PR / (P+R). Results are macro-averaged, with per-case false positives/negatives and latency in JSON. A graph-perfect score on this small fixture is a regression check; it is not evidence of general production accuracy or of LLM superiority. AI quality needs a separately reviewed, larger benchmark.

## Pull requests

`.github/workflows/codeimpact.yml` runs application/analyzer tests, analyzes PR changes, runs traced Python tests, and uploads Markdown/JSON artifacts. On same-repository PRs a separate restricted reporting job posts or updates one report comment. Fork PRs receive artifacts without a write-token comment job. GitHub-hosted CI explicitly uses graph and keyword analysis because no local Ollama service is present; local runs provide the full semantic/LLM path.

The workflow is implemented in the repository; it only executes once these changes are pushed and a PR or manual workflow run triggers it. No PR or remote workflow was created as part of local implementation.

## Configuration

| Variable | Default | Purpose |
|---|---|---|
| `CODEIMPACT_REPO_ROOT` | project root; `/workspace` in Docker | Boundary for browsable repositories |
| `CODEIMPACT_STATE_DIR` | `.codeimpact`; `/state` in Docker | Reports and Chroma storage |
| `OLLAMA_BASE_URL` | `http://127.0.0.1:11434` | Local model service |
| `CODEIMPACT_EMBED_MODEL` | `nomic-embed-text` | Embedding model; separate collection per model |
| `CODEIMPACT_MODELS` | `codellama,starcoder2,qwen2.5-coder` | Allowed review models |
| `CODEIMPACT_LLM_TIMEOUT` | 240 | Generation timeout in seconds |
| `CODEIMPACT_MAX_CLONE_MB` / `CODEIMPACT_MAX_CLONES` | 500 / 10 | Size limit per cloned repository and number kept |
| `CODEIMPACT_ASK_SEMANTIC` | 1 | Set to 0 to make Ask use keyword retrieval only |
| `CODEIMPACT_ALLOWED_HOSTS` | (none) | Extra host names the dashboard answers to (default: localhost, 127.0.0.1) |
| `BIND_HOST` | 127.0.0.1 | Listen address when a service is started directly with `python` (Docker uses gunicorn) |
| `INGESTION_HOST_PORT` / `APP_HOST_PORT` | 5001 / 5000 | Host ports for the internal services (localhost only) |
| Custom/Ollama base URL | | `http://` is accepted only for this computer, Docker service names and private networks; anything else must use `https://` so keys and code are encrypted in transit |

To analyze a different host directory in Docker, change only the CodeImpact source volume `.:/workspace:ro` to the desired directory; keep `/workspace` as the container repository root.

Implementation API references: [Chroma supplied embeddings](https://docs.trychroma.com/docs/collections/add-data), [Ollama embedding endpoint](https://docs.ollama.com/api/embed), [FastAPI background work](https://fastapi.tiangolo.com/tutorial/background-tasks/).
