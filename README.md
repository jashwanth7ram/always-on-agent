# Always-on personal assistant for Mac

The local console starts the event workers, recovery loop and delivery worker together. The default `CHAT_MODE=mock` runs the conversation graph with a local name-recall fixture and simulated costs. It makes no OpenAI requests.

**Development build.** The local demo runs in mock mode. Read [verification results](docs/RELEASE-VERIFICATION.md) before enabling external integrations.

## Install the Python package

Use Python 3.12 or later and Git. In a new working directory run

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install git+https://github.com/jashwanth7ram/always-on-agent.git
always-on-agent --help
```

For an existing checkout, use `python -m pip install .` instead. The package includes database migrations. Supply a running PostgreSQL database and set POSTGRES_HOST, POSTGRES_PORT, POSTGRES_USER, POSTGRES_DB and POSTGRES_PASSWORD in a private `.env` in your working directory. Keep using that directory for each command.

```sh
always-on-agent setup
always-on-agent migrate
always-on-agent --sites
```

Mock chat works without an API key. For paid chat enter your own OpenAI key during setup and select live mode, or set `OPENAI_API_KEY` and `CHAT_MODE=live` locally in `.env`. Never share a populated env file. For Docker, use the checkout instructions below.

## First run

Install uv and start Docker Desktop. On a new checkout only, copy `.env.example` to `.env` and set a unique `POSTGRES_PASSWORD`. Keep the same password for an existing database. From the project root run

```sh
bash scripts/assistant.sh setup
bash scripts/assistant.sh start --sites
```

Leave optional fields blank. Setup generates private site and recovery keys in `secrets/local.env`. Save the recovery key separately. Startup applies migrations, so take a backup before using existing data. For web setup, integrations or recovery see [operations](docs/OPERATIONS.md).

Try one line at a time and wait for each reply.

```text
/remember editor VSCode
/new
/recall editor
/remind 30s Take a break
/write note.txt first draft
/replace note.txt final draft
/pending
```

Review the proposed edit. Type `/approve` followed by the displayed ID within five minutes, or use `/deny` with that ID. Read the result with `/read note.txt`. Files live in a database workspace. Try `/job summary Apples cost 50 rupees`, then `/jobs`. Mock responses are fixtures. Use `/site expenses` and open [your local tracker](http://127.0.0.1:8000/sites/expenses) with the generated site key.

## How it fits together

```mermaid
flowchart TD
    A["Terminal or paired Telegram owner"] --> B["PostgreSQL event queue"]
    C["Timers and private tracker"] --> B
    B --> D["Worker"]
    D --> E["Owner commands and approval checks"]
    D --> F["LangGraph chat and budget checks"]
    E --> G["Workspace and background jobs"]
    F --> H["Saved replies"]
    G --> H
    H --> I["Outbox delivery"]
```

Start reading at `src/assistant/services/commands.py`. It matches explicit commands and a few common phrases. Follow a replacement into `policy.py`, a reminder into `timers.py`, or a delegated task into `jobs.py`. Model output has no authority to approve or run commands. Mock mode disables paid inference. Research, feeds and configured integrations can still use the network.

## Run the console without sites

From the project root, with Docker Desktop running and the existing PostgreSQL settings in .env, run

```sh
export UV_PROJECT_ENVIRONMENT="$HOME/venvs/always-on-agent"
docker compose up -d --wait postgres
uv run --locked alembic upgrade head
uv run --locked python -m assistant.cli
```

Use a single terminal for this console demo. Stop any separate FastAPI server or other console using the same database first. They run the same workers, so the reply could otherwise print in a different terminal. Starting the console also processes previously queued work.

```text
You: My name is Jashwanth
Assistant: Got it.
You: What is my name?
Assistant: Your name is Jashwanth.
You: /new
Assistant: Started a new session.
You: /exit
```

Blank lines are ignored. Use /exit, Ctrl+D or Ctrl+C to stop. The first message creates a local owner and console channel if needed. Text and replies are stored in PostgreSQL. Only use this test console with data you intend to store.

## Conversation modes

Use `/status` to check the mode and `/usage` to see the current UTC month's attempts, charges and reservations. `/new` starts a fresh thread without erasing the database. An automatic reset after 60 idle minutes includes up to three previous exchanges. The history limit is 3,000 UTF-8 bytes plus a separate 3,000-byte limit on the current prompt. Long history drops the oldest complete exchanges first.

- `mock` uses a local fixture. Try the conversation above across two terminal runs. Mock usage is kept separate from live usage.
- `echo` keeps the Day 1 console available.
- `live` sends current text and selected live history to OpenAI. It needs `OPENAI_API_KEY` in the local environment and `OPENAI_MODEL=gpt-5.4-mini`. Confirm access and pricing before enabling it. The optional Docker API service defaults to mock mode. The application stores messages and graph checkpoints locally in plaintext.

Use the CLI interactively to add a correction while a reply is pending. Compatible inputs may share a single answer. Wait for a reply between turns when testing recall. The gateway streams internally and the outbox delivers a complete reply.

## What happens to a message

- The terminal commits one event per submitted line. Connection retries reuse its identifier. Typing the same words twice creates two requests.
- A worker claims the event and records an attempt. LangGraph loads the local session and the budget ledger reserves a cost before each request. The worker saves its result and a queued reply together.
- The delivery worker prints the reply and records confirmation. The terminal tracks confirmation for up to 130 seconds. A timeout leaves the saved work available to the workers.
- On restart, an interrupted event becomes eligible for recovery after the lease expires. A saved reply can be delivered without running the handler again. When a print may have happened but confirmation is missing, the system marks delivery UNKNOWN for review. It cannot guarantee exactly-once terminal output across crashes.

## Lint and format

Run these checks from the project root using the same environment as above.

```sh
uv run --locked ruff check .
uv run --locked ruff format --check .
```

To apply safe lint fixes and format the project, run both commands below. Review any remaining diagnostics and rerun the checks.

```sh
uv run --locked ruff check --fix .
uv run --locked ruff format .
```

## Verify

```sh
uv run --locked pytest -q
```

The integration suite starts temporary PostgreSQL with Docker. The restart tests kill only their own child workers, then use the same temporary database to verify recovery. Production defaults are longer than the one-second leases used in these tests.

## Local and CI checks

For a new checkout, install uv and Docker, copy `.env.example` to `.env` once and set a unique local PostgreSQL password before starting the development database. The checks below use disposable databases and do not require an application password.

```sh
export UV_PROJECT_ENVIRONMENT="$HOME/venvs/always-on-agent"
bash scripts/check.sh
bash scripts/smoke-compose.sh
```

The first command after export syncs the locked development environment, checks Ruff lint and format, runs strict mypy on application code and migrations, and executes pytest. The second builds an isolated API and PostgreSQL stack, applies migrations, checks for schema drift, verifies both health endpoints, and removes only that temporary stack. The GitHub Actions workflow runs the same scripts on pushes and pull requests and supports manual runs.

### Logs and privacy

The CLI and API write application diagnostics as one JSON record per line to stderr. `LOG_LEVEL` controls verbosity. Set it to `WARNING` for a quieter terminal. Standard output carries user-facing replies. Submitted text, credentials, payloads and raw exception messages are excluded from the application formatter. Only recognized events and selected metadata such as UUIDs, attempt counts and exception classes are emitted. SQL statement echo is disabled. Keep stdout private as it contains replies. This policy does not redact database contents, third-party server logs or external collectors. The application does not create log files by default.

### Optional local FastAPI service

Stop the CLI before starting a separate worker group. For local development with an existing .env, use

```sh
docker compose -f compose.yaml -f compose.api.yaml build api
docker compose -f compose.yaml -f compose.api.yaml run --rm api alembic upgrade head
docker compose -f compose.yaml -f compose.api.yaml up -d --wait api
curl -fsS http://127.0.0.1:8000/ready
docker compose -f compose.yaml -f compose.api.yaml stop api
```

The default Compose file still starts only PostgreSQL. The optional API runs as an unprivileged user with a loopback-only host port. Its build context excludes personal files and credentials.
