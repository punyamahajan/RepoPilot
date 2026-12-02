# How to Rebuild and Start RepoPilot

This guide uses **Windows PowerShell** and Docker Compose, which is the recommended way to run the complete project.

Run every command from the repository root:

```powershell
cd C:\code\RepoPilot   # or wherever you cloned the repository
```

## Quick start: dashboard and mobile command centre (Windows, no Docker)

This runs the main CodeImpact dashboard, including the mobile command centre, directly
with Python. Ollama is only needed for AI answers and the benchmark models (sections 2-3
below); everything else works without it. Python 3.10-3.12 is supported (3.13 is not,
because of the pinned `numpy`).

**A. On a computer that already has a RepoPilot clone**

```powershell
cd C:\path\to\RepoPilot
git status                      # commit or stash any local changes first
git fetch origin
git checkout feature/unified-mobile-integration
git pull --ff-only origin feature/unified-mobile-integration
```

**B. On a computer without a clone**

```powershell
git clone https://github.com/punyamahajan/RepoPilot.git C:\code\RepoPilot
cd C:\code\RepoPilot
git checkout feature/unified-mobile-integration
```

**Then, in both cases:**

1. Run **`setup.bat`** (double-click it, or `.\setup.bat`). It reuses a working `.venv` (or
   creates one), installs `requirements.txt` and `codeimpact\requirements.txt`, and - if this
   computer has no accounts yet - asks you to create the first administrator (password of
   12+ characters, hidden while typing). It never deletes anything; if it reports that
   `.venv` does not work on this computer, rename or delete that folder and run it again.
2. Run **`start.bat`**. It opens the Watchdog worker in its own window and starts the
   dashboard. Open http://127.0.0.1:5050/#commandCentre and sign in.
   The phone-optimised app is at http://127.0.0.1:5050/m (narrow screens are sent there
   automatically; use "Open the full website" to switch back).
3. Optional: `.venv\Scripts\python.exe -m pytest -q` - all tests should pass; the 12
   browser tests are skipped unless Playwright is installed
   (`powershell -ExecutionPolicy Bypass -File deploy\verify_browser.ps1` runs them).

Accounts, reports and backups live in `.codeimpact\` on each computer and are **not** in
Git, so every computer needs its own account. Manage accounts with
`.venv\Scripts\python.exe -m codeimpact.admin list-users | create-user <name> | set-password <name>`.

With Docker instead (`docker compose up -d --build`, sections below), the dashboard requires
a login even from the same computer; create the account with
`docker compose exec dashboard python -m codeimpact.admin create-user admin`.
Phone testing, remote access and production setup: see `DEPLOYMENT.md`.

The rest of this guide covers the full Docker stack (RAG services, evaluation, Ollama).

## 1. Prerequisites

Install and start:

- [Docker Desktop](https://www.docker.com/products/docker-desktop/) with Docker Compose
- [Ollama](https://ollama.com/)
- Python 3.10 or newer (needed for the model setup script and optional CLI)

Check that they are available:

```powershell
docker --version
docker compose version
ollama --version
python --version
```

## 2. Start Ollama

Ollama must run on the host because all RepoPilot containers connect to it.

If the Ollama desktop application is already running, first try:

```powershell
ollama list
```

If Ollama is not running, open a separate PowerShell window and run:

```powershell
$env:OLLAMA_HOST="0.0.0.0:11434"
ollama serve
```

Keep that window open. Setting `OLLAMA_HOST` allows the Docker containers to reach Ollama.

## 3. Download the required models

In another PowerShell window, from the repository root, run:

```powershell
ollama pull nomic-embed-text
python evaluation/setup_models.py
ollama list
```

The final list should include:

- `nomic-embed-text`
- `codellama`
- `starcoder2`
- `qwen2.5-coder`

Model downloads can be large and may take several minutes.

## 4. Rebuild and start everything

Stop old RepoPilot containers, rebuild every image, and start the three long-running services:

```powershell
docker compose down --remove-orphans
docker compose build --no-cache
docker compose up -d
```

For an ordinary rebuild after changing code, the shorter command is enough:

```powershell
docker compose up --build -d
```

The running services are:

| Service | Address | Purpose |
|---|---|---|
| Ingestion | http://localhost:5001 | Builds and searches the repository index |
| App | http://localhost:5000 | Sends grounded prompts to Ollama |
| Dashboard | http://localhost:5050 | Web interface and evaluation results |

The `evaluation` container is a one-off tool, so it is not left running.

## 5. Check that the services are ready

```powershell
docker compose ps
curl.exe http://localhost:5001/health
curl.exe http://localhost:5000/health
curl.exe http://localhost:5050/health
```

All three containers should become `healthy`. The app health response should show the installed Ollama models.

## 6. Build or refresh the repository index

The included `data/index.json` may load automatically. Check the ingestion health response from the previous step. If `index_ready` is `false`, or if files in `data/sample_repo` changed, rebuild it:

```powershell
curl.exe -X POST http://localhost:5001/build-index `
  -H "Content-Type: application/json" `
  -d '{"repo_path":"/repopilot/data/sample_repo"}'
```

The path above is intentionally the path **inside the ingestion container**. A successful response reports `"status":"built"` and the number of indexed chunks.

## 7. Open and test RepoPilot

Open the dashboard:

```text
http://localhost:5050
```

Ask a question in the web interface under the evaluation charts, such as:

```text
How is the payment fee calculated?
```

Click **Compare All Models**. The dashboard queries all three models (`codellama`, `starcoder2`, and `qwen2.5-coder`) simultaneously and displays their answers and latencies side-by-side in the comparison table.

You can also test the API directly:

```powershell
curl.exe -X POST http://localhost:5000/ask `
  -H "Content-Type: application/json" `
  -d '{"prompt":"How is the payment fee calculated?","model":"codellama","use_retrieval":true}'
```

Or use the Python CLI while the containers are running:

```powershell
python orchestrator.py "Which function verifies a password?" --model codellama
```

## 8. Run the evaluation suite (optional)

First run one question with one model as a smoke test:

```powershell
docker compose --profile tools run --rm evaluation `
  python evaluation/run_evaluation.py --limit 1 --models codellama
```

Then run the complete evaluation:

```powershell
docker compose --profile tools run --rm evaluation
```

The full run evaluates 24 questions with three models (72 model calls), so it can take a long time. It writes `evaluation/results.json`.

Generate all reports after the full run:

```powershell
docker compose --profile tools run --rm evaluation python evaluation/analyze_results.py
docker compose --profile tools run --rm evaluation python evaluation/rag_pipeline_analysis.py
docker compose --profile tools run --rm evaluation python evaluation/multi_file_questions.py
```

Refresh http://localhost:5050 afterward. The generated results and reports are bind-mounted, so the dashboard does not need another rebuild.

## 9. Logs, restart, and shutdown

Follow logs from all long-running services:

```powershell
docker compose logs -f ingestion app dashboard
```

Press `Ctrl+C` to stop following logs; the containers continue running.

Restart all services:

```powershell
docker compose restart
```

Stop and remove the RepoPilot containers and network:

```powershell
docker compose down
```

This does not delete the host files under `data`, `evaluation`, or `reports`.

## Quick start for later use

After the first successful setup, the usual startup is only:

```powershell
cd C:\code\RepoPilot   # or wherever you cloned the repository
ollama list
docker compose up -d
docker compose ps
```

Then open http://localhost:5050.

## Troubleshooting

### App is unhealthy or Ollama is unreachable

Confirm that Ollama is running and listening for container connections:

```powershell
curl.exe http://localhost:11434/api/tags
```

If necessary, stop Ollama and restart it in a PowerShell window with:

```powershell
$env:OLLAMA_HOST="0.0.0.0:11434"
ollama serve
```

Then restart the containers:

```powershell
docker compose restart
```

### A required model is missing

```powershell
ollama pull nomic-embed-text
python evaluation/setup_models.py
ollama list
```

### Index is not ready

Run the build-index command in step 6, then check:

```powershell
curl.exe http://localhost:5001/health
```

### A port is already in use

RepoPilot requires ports `5000`, `5001`, and `5050`. Stop the program using the conflicting port, or change the host-side port in `docker-compose.yml` and rebuild.

### Sign-in says "Invalid username or password" for an account you just created

An older dashboard process is probably still answering on port 5050 (Windows allows two
servers on one port). The current dashboard refuses to start in that case, but a server
started before this check existed will not. Stop every process on the port, then run
`start.bat` again:

```powershell
netstat -ano | findstr :5050
taskkill /PID <number in the last column> /F
```

If it still fails, reset the password on this computer:
`.venv\Scripts\python.exe -m codeimpact.admin set-password admin`.
After 5 failed attempts in a minute, sign-in is paused for a minute.

### A container exits or never becomes healthy

```powershell
docker compose ps -a
docker compose logs --tail 200 ingestion app dashboard
```

Fix the reported error and rebuild:

```powershell
docker compose up --build -d
```

### Completely recreate only the Docker stack

This recreates images and containers but preserves repository files and the downloaded Ollama models:

```powershell
docker compose down --remove-orphans
docker compose build --no-cache
docker compose up -d --force-recreate
```
