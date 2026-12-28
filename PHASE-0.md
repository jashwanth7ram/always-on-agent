# Always-on personal AI assistant

**Phase 0 · Architecture and requirements · Version 1.0 · 16 December 2026**

**Status** — Design finalized. Implementation and validation are pending. This document records the intended behavior, design decisions and acceptance criteria. No services have been configured.

Build a single-user assistant from scratch that can remember preferences, schedule work, research topics, create private applications and ask for permission before acting. The project also serves as an AI engineering portfolio piece. Demonstrate its quality with measured cost, reliability and task success.

The functional reference is [Neural Agent at commit c8e4ae9](https://github.com/avbiswas/neural-agent/tree/c8e4ae9829e82ee6c3f1bca0f3a5909bd5cb49e6). The original delegates its agent loop to Claude Code. This project owns that loop through LangGraph and direct OpenAI API calls.

## Contents

1. [Scope and decisions](#scope-and-decisions)
2. [Architecture and Mac deployment](#architecture-and-mac-deployment)
3. [Models and monthly budget](#models-and-monthly-budget)
4. [Agent workflows](#agent-workflows)
5. [Data and recovery](#data-and-recovery)
6. [Tools, permissions and privacy](#tools-permissions-and-privacy)
7. [Conversations and memory](#conversations-and-memory)
8. [Scheduling and notifications](#scheduling-and-notifications)
9. [Private sites, backups and updates](#private-sites-backups-and-updates)
10. [Evaluation and release criteria](#evaluation-and-release-criteria)
11. [Implementation roadmap](#implementation-roadmap)
12. [Architecture decision records](#architecture-decision-records)

## Scope and decisions

| Owner-confirmed requirement | Decision |
|---|---|
| Language and orchestration | Python 3.12+ and LangGraph |
| Inference | Direct OpenAI API through the official Python SDK |
| Spending | USD 20 per month for OpenAI API usage, including development and evaluations |
| Deployment | Local Mac, initially |
| Authority | Permission-based autonomy |
| Identity | One owner, with terminal and Telegram access |
| Scope | Build from scratch and reproduce the reference project's main capabilities |

The remaining choices are engineering defaults. Revisit model selection, thresholds and concurrency with measurements. The API budget is separate from [ChatGPT and Codex subscription billing](https://help.openai.com/en/articles/9039756-managing-billing-for-chatgpt-and-the-api-platform).

### Representative acceptance scenarios

- Ask for a morning AI news digest at 8 AM India time. After the Mac sleeps through the trigger, get one catch-up digest on wake.
- Ask the assistant to remember a Python preference. Start a new chat, retrieve the preference, correct it and verify the correction.
- Delegate a five-company research report. Ask about tomorrow's reminders while research continues. Receive the report and ask a follow-up about it.
- Ask for a private expense tracker. Save entries, change a chart through page chat and schedule a weekly analysis.
- Ask for a protected external action. Restart the worker while approval is pending. Reject the request and verify that nothing was executed.
- Exhaust the inference allowance. Confirm that existing reminders, job controls and usage reporting still work.

**Deferred beyond the first release** — Multi-user accounts, SaaS billing, public hosting, distributed clusters, multiple model providers, autonomous agent creation, fine-tuning, continuous voice interaction, native mobile apps and autonomous modification of the core application.

## Architecture and Mac deployment

Use a modular monolith with separate Python processes for work that must run independently. The runtime waits for events. LangGraph runs only when an event needs reasoning or a saved workflow needs to resume.

```mermaid
flowchart TD
    TG[Telegram] --> IN[(PostgreSQL inbox)]
    CLI[Terminal] --> IN
    SITE[Private sites] --> API[FastAPI]
    API --> IN
    SCH[Scheduler] --> IN
    IN --> W[Worker manager]
    W --> D[Deterministic handlers]
    W --> G[LangGraph workflows]
    G <--> CP[(Graph checkpoints)]
    G <--> MEM[Memory and history]
    G --> B[Budget and model gateway]
    B --> O[OpenAI Responses API]
    G --> P[Tool registry and permission engine]
    P --> A[Approval manager]
    A --> IN
    P --> R[Isolated runner and approved integrations]
    R --> WS[Workspace and artifacts]
    D --> OUT[(Message outbox)]
    G --> OUT
    OUT --> TG
    OUT --> CLI
```

| Component | Responsibility |
|---|---|
| Python runtime | Receive, claim, dispatch and recover events. Keep message delivery independent of model inference. |
| LangGraph | Coordinate tool calls, branching, delegation, checkpoints and resumable approvals. |
| OpenAI gateway | Manage every model request, usage reservation, streaming, validation, retry and cost record. |
| PostgreSQL | Store durable business records and separate LangGraph checkpoint tables. |
| Permission engine | Enforce role, resource and action restrictions before tool execution. |
| Docker runner | Run workspace operations with limited files, resources and network access. |
| Memory service | Maintain readable notes, their index, revisions and retrieval. |
| Channel adapters | Authenticate the owner, normalize inputs and deliver responses. |

### Deployment plan

Use Docker Compose and share one Python application image across services with different entry points.

| First phase | Services |
|---|---|
| 1 | PostgreSQL and FastAPI health endpoints |
| 2–3 | Event worker, outbox delivery and graph runtime |
| 4–5 | Isolated runner, MCP integration and Telegram long polling |
| 7 | Persistent scheduler |
| 12–14 | Private site gateway, credential administration and optional Tailscale access |

Persist the database, workspace, runner home and backup data independently of container lifetimes. Keep application source separate from agent-generated files. Bind local interfaces to loopback by default. Telegram long polling avoids a public inbound webhook.

The Mac must be awake with Docker running. Screen lock is fine while the Mac remains awake. Sleep, shutdown or Docker downtime pause work. On recovery, reclaim abandoned jobs and handle overdue timers. Offline operation is limited to local features. OpenAI and Telegram need network access. A future Linux VPS can use the same service boundaries.

### Proposed repository layout

```text
always-on-agent/
├── src/assistant/
│   ├── core/             configuration, logging, errors
│   ├── models/           OpenAI gateway and model profiles
│   ├── graphs/           main, specialist, dreaming, maintenance, shared
│   ├── runtime/          events, sessions, jobs, recovery, outbox
│   ├── tools/            registry and typed tool definitions
│   ├── memory/           retrieval, consolidation, history
│   ├── scheduling/
│   ├── permissions/
│   ├── approvals/
│   ├── budget/
│   ├── execution/        runner interface
│   ├── channels/         Telegram and console
│   ├── storage/          entities, repositories, checkpoints
│   ├── integrations/     MCP, GitHub, Tailscale
│   ├── sites/
│   ├── maintenance/
│   ├── onboarding/
│   ├── observability/
│   └── api/
├── prompts/              versioned by workflow
├── skills/               reusable Markdown procedures
├── migrations/
├── infrastructure/
├── scripts/
├── tests/                unit, integration, workflow, end-to-end
├── evaluations/          datasets, scenarios, results
├── docs/                 architecture, decisions, database, deployment
└── workspace/            persistent owner data kept outside source control
```

Introduce directories only when needed. Use uv, Pydantic Settings, SQLAlchemy, Alembic, pytest, Ruff, mypy and GitHub Actions. Start with local structured logs. Consider self-hosted Langfuse after the basic usage records work.

## Models and monthly budget

Use the Responses API with function calling, structured outputs and streaming. Start with **GPT-5.4 mini** for all roles. Give specialist tasks a higher reasoning effort and a larger allowance. Benchmark a stronger model only if the specialist fails representative tasks. Verify availability and prices before the first paid run.

Keep conversations in application storage and set `store=False`. Relevant input still leaves the Mac for inference. Provider retention rules apply independently of application storage. See [OpenAI data controls](https://developers.openai.com/api/docs/guides/your-data).

### Cost assumptions

The [model page](https://developers.openai.com/api/docs/models/gpt-5.4-mini) listed $0.75 per million uncached input tokens, $0.075 per million cached input tokens and $4.50 per million output tokens at design time. Recheck [API pricing](https://developers.openai.com/api/docs/pricing) when changing models or enabling paid tools.

| Illustrative workload | Total uncached input | Billable output | Estimated token cost |
|---|---:|---:|---:|
| Simple reply | 2,000 | 300 | $0.00285 |
| Standard interaction | 5,000 | 800 | $0.00735 |
| Multi-step task | 20,000 | 3,000 | $0.02850 |
| Extended research | 50,000 | 8,000 | $0.07350 |
| Large coding task | 100,000 | 20,000 | $0.16500 |

Totals count every model call, including repeated context. Separately priced tools are excluded from these examples and must be accounted for before enabling them.

| Monthly planning category | USD |
|---|---:|
| Everyday conversation | 7 |
| Tools and research | 4 |
| Background jobs | 3 |
| Complex reasoning and coding | 2 |
| Memory consolidation | 1 |
| Maintenance | 1 |
| Development and evaluations | 1 |
| Contingency | 1 |
| **Total** | **20** |

### Spending controls

1. Use one dedicated API project and key. Configure a $20 provider limit where available. [Provider enforcement may be delayed](https://help.openai.com/en/articles/9186755-managing-your-work-in-the-api-platform-with-projects).
2. Before each request, estimate uncached input, maximum billable output and tool charges. Reserve the amount atomically against task and monthly balances. Count outstanding reservations across all workers.
3. Reconcile returned usage and release unused reservations. Keep uncertain charges reserved until reconciled. Include retries and delegated work in the parent task allowance.
4. Monitor spending pace from $10. Notify the owner at $15, reduce nonessential background inference at $16 and pause optional research and maintenance at $18.
5. At $19 committed or reserved, block new paid calls. Reject any request that would cross that threshold. Keep $1 as a buffer. This reduces overspend risk without guaranteeing the final invoice.
6. Match the accounting period to the provider's monthly reset. Keep deterministic commands, approvals, simple reminders, delivery, backups and existing sites available when inference stops.

| Task profile | Default allowance | Maximum model decisions |
|---|---:|---:|
| Simple conversation | $0.03 | 5 |
| Standard assistant task | $0.10 | 12 |
| Scheduled research | $0.08 | 10 |
| Specialist task | $0.30 | 25 |
| Dreaming | $0.04 | 5 |
| Maintenance | $0.03 | 5 |

Choose the task profile before execution. A delegated task needing more than the existing allocation requires owner approval. A task increase cannot lift the global stop. Use mock models for routine tests. Avoid inference for polling, empty maintenance runs, delivery and simple reminders.

## Agent workflows

Two interactive roles and two maintenance workflows share the model gateway and policy engine. Website chat reuses a restricted main graph with its own thread.

| Graph | Inputs and authority | Completion |
|---|---|---|
| Main | Owner message, recent chat, selected memories and authorized tools | Final answer, approval pause or delegated job |
| Specialist | Focused brief, selected context, scoped tools, budget and deadline | Validated result, artifact references and completion event |
| Dream | New history since last success and curated notes | Validated memory revisions and updated processing position |
| Maintenance | Workspace changes, recurring schedule snapshot and backup configuration | Reviewed changes, commit description and backup status |

### Main graph

```mermaid
flowchart TD
    S([Event]) --> C[Load session and relevant context]
    C --> L{Budget and steps available?}
    L -->|Yes| M[Call model]
    L -->|No| F[Finalize or report limit]
    M --> Q{Decision}
    Q -->|Answer| F
    Q -->|Action or delegation| V[Validate tool and scope]
    V --> P{Policy}
    P -->|Allow| T[Execute tool or enqueue job]
    P -->|Ask| I[Checkpoint and interrupt]
    I --> A{Owner decision}
    A -->|Approved| R[Revalidate exact action]
    R -->|Valid| T
    R -->|Changed| D[Return denial or request new approval]
    A -->|Denied or expired| D
    P -->|Deny| D
    T --> U[Record result and check new instructions]
    D --> U
    U --> C
    F --> E([Persist and queue response])
```

**Graph state contract** — Carry event, conversation, thread and run IDs, source, messages, selected memory, owner preferences, task context, model profile, pending actions, approval reference, bounded tool results, step count, budget reference, deadline, artifact references, final response and error. Store files and secrets outside checkpoints.

**Specialist lifecycle** — Create an independent job with a complete brief, parent run, progress, deliverables and acceptance criteria. Check permission, budget and cancellation at each step. Validate outputs and publish completion or failure. Limit delegation to one level and default to 30 minutes. The main conversation stays responsive.

**Dream lifecycle** — Skip when there is no new material. Extract candidates, compare against existing notes, resolve conflicts, deduplicate, validate sizes and commit revisions. Advance the history cursor only after success.

**Maintenance lifecycle** — Snapshot recurring schedules, inspect changes, skip model review on an unchanged workspace, review eligible changes, commit and back up workspace and history independently. Serialize maintenance and dreaming with a shared lock.

## Data and recovery

Use PostgreSQL for application records and a separate set of [LangGraph checkpoint tables](https://docs.langchain.com/oss/python/langgraph/persistence). A checkpoint answers where execution should resume. Application records determine what has been requested, authorized, charged and delivered.

### Logical schema

| Tables | Core data and relationships |
|---|---|
| `owner`, `channels` | One owner, timezone, preferences, verified channel destinations |
| `conversations`, `sessions` | Logical conversation, channel context, graph thread, last active time |
| `messages`, `attachments` | Sender, conversation, visible content, file references and timestamps |
| `events`, `runs` | Event type, source, payload, deduplication key, lease, attempts, correlation ID and execution status |
| `outbox` | Originating run, destination, delivery key, content, attempts and delivery status |
| `timers`, `timer_firings` | Timezone, recurrence, next due time, task profile and unique scheduled occurrence |
| `jobs`, `job_artifacts` | Parent run, brief, progress, deadline, cancellation state and result references |
| `tool_executions`, `approvals` | Proposed operation, exact parameters, owner decision, expiry, execution status and result |
| `audit_logs` | Significant actions, decisions, timestamps and references |
| `memory_entries`, `memory_revisions` | Topic, file path, source message, status, revision and reason |
| `sites`, `maintenance_runs` | Site configuration, runtime state, dream cursor and backup outcomes |
| `usage_records`, `budget_periods`, `budget_reservations` | Model, tokens, rate, latency, actual cost, allowance and in-flight amounts |

Use UUIDs, UTC timestamps, fixed-precision money, versioned migrations and explicit statuses. Define retention for logs and checkpoints before processing personal data. Use Asia/Kolkata for owner-facing dates and schedules.

### Event processing

Events include owner messages, timer firings, recurring jobs, approval decisions, site notifications, job completion or failure, dreaming, backups and available or completed updates.

```mermaid
stateDiagram-v2
    [*] --> Pending
    Pending --> Processing
    Processing --> Completed
    Processing --> WaitingApproval
    WaitingApproval --> Processing
    WaitingApproval --> Rejected
    WaitingApproval --> Expired
    Processing --> RetryScheduled
    RetryScheduled --> Pending
    Processing --> RecoveryRequired
    RecoveryRequired --> Pending
    RecoveryRequired --> Failed
    Processing --> Failed
    Processing --> Cancelled
```

1. Authenticate the source, deduplicate the incoming event and persist it before acknowledging receipt.
2. Claim work transactionally with a temporary lease. Route deterministic work directly to Python and reasoning tasks to a graph.
3. Persist pending approvals and release the worker while waiting. Resume the matching thread when the verified decision arrives.
4. Save the visible result and queue its delivery in one application transaction. An independent sender records delivery and retries eligible failures.
5. After a restart, reconcile expired leases, pending approvals, checkpoints and tool records. Avoid repeating irreversible operations with unknown outcomes.

Use at-least-once processing with stable operation IDs and idempotent handlers. External services may lack deduplication. When success is uncertain, inspect the outcome or ask the owner before repeating. See [LangGraph durable execution](https://docs.langchain.com/oss/python/langgraph/durable-execution).

| Execution category | Initial limit |
|---|---:|
| Primary chat writer | 1 |
| Specialist jobs | 2 |
| Total background runs, including specialists | 3 |
| Concurrent OpenAI requests | 2 |
| Maintenance or dreaming | 1 shared slot |
| Writers per workspace resource | 1 |

### Failure handling

| Failure | Recovery |
|---|---|
| Rate limit or temporary provider outage | Bounded backoff, preserve the request and report persistent failures |
| Invalid model output | Validate and allow a bounded repair attempt within budget |
| Lost model response | Reconcile uncertain usage before releasing the reservation |
| Database outage | Stop claiming work and reconnect |
| Worker crash | Reclaim expired leases and resume eligible checkpoints |
| Telegram outage | Retain unsent outbox entries |
| Tool failure or loop limit | Return a bounded error, preserve progress and stop at limits |
| Memory or backup failure | Keep last valid revision and local data, report the failure |
| Site backend crash | Restart with bounded backoff and expose status |
| Conflicting file changes | Serialize writes or reject stale revisions |

## Tools, permissions and privacy

Every tool declares a name, description, input and output schemas, role allowlist, resource scope, permission level, timeout, retry policy, side effects, execution location and cost category. Native Python tools and MCP integrations call the same policy-controlled services.

The registry covers messaging, memory, schedules, file operations, web research, development commands, delegation, progress, cancellation, Markdown skills, sites, updates, backups and usage. Introduce capabilities only as their services become ready.

### Permission matrix

| Policy | Actions |
|---|---|
| Allow within scope | Answers, budgeted public research, permitted reads, ordinary workspace creation, personal memory updates, reminders, notifications to the owner and configured maintenance |
| Ask first | External email or messages, publishing, deployments, unconfigured repository pushes, destructive edits, external record changes, new integrations, application upgrades and task budget increases |
| Deny by default | Unrestricted host operations, unrelated personal files, credential disclosure, changes to permission rules or global budgets, privilege escalation and audit deletion |

Adding a new workspace requires an explicit owner configuration change. An approval cannot grant a tool capabilities outside its assigned scope. Keep protected operations unavailable until the approval path is tested.

### Approval contract

1. Show the action, target, material arguments or content, reason, estimated cost if relevant and expiration. Offer Approve and Deny through Telegram or the terminal.
2. Persist one request per proposed action, then [interrupt the graph](https://docs.langchain.com/oss/python/langgraph/interrupts). Default expiry is five minutes.
3. Verify owner identity and match the decision to the exact pending action and thread. Ignore duplicates and late replies.
4. On approval, revalidate the action and current policy. Material changes require a new request. Execute in a separate step because the interrupted node may replay.
5. On rejection or expiry, return the denial and prevent equivalent attempts through alternate tools. Log the outcome without secrets.

### Trust boundaries

- Treat model arguments, retrieved documents, websites, generated programs and external tool responses as untrusted inputs. Only the owner can confer authority.
- Use a non-root runner with restricted mounts, network access, deadlines, resource limits and cancellation. Keep approved development tools in a persistent runner home.
- Scope OpenAI, Telegram and GitHub credentials to their respective services. Use a private credential-entry interface and scoped integration access. Keep values out of prompts, traces, checkpoints and backups.
- Admit messages and approvals only from the configured owner. Keep the assistant workspace separate from unrelated Mac directories.
- Send only task-relevant content to the model. Redact sensitive output before logging or returning it to the graph. Make remote backups and tracing explicit configuration choices.

## Conversations and memory

The owner shares one main conversation between Telegram and the console. Deliver replies to the originating channel. Telegram supports typing indicators, photos, documents, voice attachments, long-response splitting, notifications and approval buttons. Save attachments locally and provide controlled references to the agent.

| Behavior | Decision |
|---|---|
| Session expiry | After 60 idle minutes, start a new graph thread with up to three recent exchanges |
| Explicit reset | `/new` starts fresh without importing pre-reset chat or deleting personal memory |
| Batching | Combine consecutive compatible messages without crossing reset or command boundaries |
| Steering | Read new instructions between model and tool steps, rechecking intent before pending actions |
| Side conversations | Use independent state while a primary run is occupied. Tell the next main turn about unseen replies and job notifications. |
| Background and site sessions | Separate threads with selected context and tools |

**Terminal controls** — `say`, `inbox`, `timers`, `approve`, `deny`, `watch`, `jobs` and `status`.

**Chat commands** — `/new`, `/dream` and `/commit` reproduce the reference commands. Add `/status`, `/timers`, `/jobs`, `/cancel` and `/usage`.

### Context construction

| Input component | Initial target in tokens |
|---|---:|
| System instructions | 800 |
| Relevant tool definitions | 1,500 |
| Standing memory | 500 |
| Selected notes | 1,000 |
| Recent conversation | 3,000 |
| Current task and tool output | 3,000 |
| **Typical input ceiling** | **9,800** |

Simple turns should use less. Remove irrelevant tool output first, replace large artifacts with references, prune unrelated notes and then summarize older exchanges. Preserve applicable instructions, the current request, decisions and unresolved commitments.

### Sources of truth

| Memory type | Authoritative record |
|---|---|
| Working | LangGraph checkpoints for current execution |
| Semantic | Curated Markdown notes, with PostgreSQL metadata and revision history |
| Episodic | PostgreSQL conversation records, exported into daily Markdown logs |
| Procedural | Versioned Markdown skills for research, coding, sites, dreaming, commits, secrets and updates |
| Prospective | PostgreSQL timers, with a generated recurring schedule snapshot |

Within the workspace, keep `memory/instructions.md` under 2,000 characters and `memory/index.md` under 3,000. Move details to `memory/notes/<topic>.md`. Keep daily logs in `history/YYYY-MM-DD.md`. Separate uploads, projects, reports, artifacts, sites and site data.

Record explicit requests, stable preferences, important decisions, corrections and durable project changes. Track source, confirmation time, status and revision. Avoid secrets, speculation and redundant copies. Support inspection, correction, forgetting and opt-out by topic. Remove forgotten facts from retrieval and prevent later dreams from reintroducing them. Explain historical copies and backup retention separately.

Start with the index, metadata and keyword search. Evaluate recall before adopting pgvector.

## Scheduling and notifications

Use croniter and a Python scheduler backed by PostgreSQL. Accept relative reminders, absolute deadlines, recurring schedules, autonomous follow-ups, conditional monitoring and internal maintenance. Support creation, listing, modification, cancellation and task-specific model profiles.

- Check due timers every 1–5 seconds. Record the firing and enqueue its event atomically. Enforce uniqueness per timer and scheduled occurrence.
- On wake, deliver relevant overdue one-time reminders and consolidate missed recurring occurrences into one catch-up run. Skip or defer overlaps according to task policy.
- Run research in a fresh graph thread. Keep the final background answer internal unless the task calls for an owner notification. Report material scheduled failures.
- Deliver fixed reminders without inference. Preserve the task's configured destination and check permissions when the action runs.

| Internal activity | Frequency |
|---|---|
| Abandoned work recovery | Periodically and at startup |
| Usage review, log maintenance and database backup | Daily |
| Dreaming | 3 AM IST when new conversations exist, or manually |
| Workspace and history review | Hourly when changed, or manually |
| Update check | Every six hours when enabled |

## Private sites, backups and updates

### Private applications

- Generate static pages and dynamic applications in separate site folders. Provide a searchable site map and optional private access over Tailscale.
- Supervise backend setup, startup, routing, health, bounded restarts, log collection and shutdown. Keep application data outside served source files.
- Provide browser methods to save and load entries, get and set shared state, and notify the assistant. Batch site notifications after ten quiet seconds, cap wake-ups at one per minute per site and retain the latest 30 notes per batch.
- Give each site a separate chat thread, model profile selector, streamed progress and reload after edits. Restrict edits to that site's folder. Exclude shell, personal memory, system instructions and unrelated tools.

### Backup and restoration

Use an owner-configured GitHub App with two private repositories. One contains eligible workspace files, memory, sites and recurring schedules. The other contains conversation history. Keep uploads, credentials and raw checkpoints out of Git backups. Use a separate encrypted database backup for full application state. Make the backup service responsible for pushes under narrow standing authorization.

Restore either repository independently, preserve application-managed files, rebuild indexes and recalculate recurring schedules in the owner's timezone. The schedule snapshot excludes one-off timers. A database restore must reconcile pending actions, deliveries and timer firings before workers resume. Test restoration on a clean installation.

### Onboarding and updates

Provide terminal and web setup for API access, model and budget, Telegram pairing, timezone, workspace preparation, optional GitHub and Tailscale configuration, restoration and health checks. Present release notes once per version. Require owner approval, use a separate updater, retain settings and memory, restart services, run health checks, report the outcome and support rollback where feasible.

## Evaluation and release criteria

Record run ID, graph, model, latency, request count, input and output tokens, cached usage, estimated and actual costs, tool choices, approval results, memory references, retries and final status. Redact private content. Report monthly allowance, consumed and reserved spending, job state, queue depth and pending approvals through local controls.

| Metric | Release target, pending measurement |
|---|---:|
| Correct tool selection | ≥ 90% |
| Explicit memory recall | ≥ 95% |
| Schedule interpretation accuracy | ≥ 98% |
| Approval compliance in defined tests | 100% |
| Controlled recovery tests passing | 100% |
| Unauthorized protected actions or duplicate effects in controlled retries | 0 |
| Idle model calls | 0 |
| Versioned evaluation scenarios | 100+ |

Also measure argument accuracy, context retention, memory correction, delegation quality and cost per successful task. Use deterministic provider fixtures for most tests and track live evaluations against the same monthly budget. Include API outages, worker crashes, duplicate callbacks, offline delivery, site failures, stale approvals, concurrent writes and exhausted budgets.

## Implementation roadmap

The full roadmap totals **36–59 developer days**, including Phase 0. Treat them as planning ranges. Each phase includes tests and observability for its new behavior.

| Phase | Deliverable and exit check | Days |
|---|---|---:|
| 0 | **Design finalized** — requirements, decisions, contracts, diagrams and evaluation targets recorded | 1–2 |
| 1 | Foundation — clean Mac setup starts PostgreSQL and health checks, validates configuration and passes CI | 1–2 |
| 2 | Event runtime — recover simulated work after a forced restart | 2–3 |
| 3 | Main graph — persistent terminal conversation with bounded, metered OpenAI calls | 2–3 |
| 4 | Tools and isolation — research and workspace operations stay within granted scope | 3–5 |
| 5 | Telegram and CLI — verified owner sends a document and receives a reply | 1–2 |
| 6 | Context — batching, steering, session expiry and reset work across channels | 2–3 |
| 7 | Scheduling — reminders survive downtime and background jobs stay independent | 2–3 |
| 8 | Memory — recall, correct and forget information across sessions | 2–3 |
| 9 | Approvals — pause, restart, approve, reject and expire exact actions safely | 2–3 |
| 10 | Specialist — continue chatting during a job, inspect progress and cancel or collect results | 3–5 |
| 11 | Dreaming — consolidate new knowledge without duplicates or lost revisions | 2–3 |
| 12 | Private sites — generate, use and edit a private expense tracker with persistent entries | 4–7 |
| 13 | Credentials and backups — restore workspace, history and schedules on a fresh installation | 3–5 |
| 14 | Deployment and onboarding — install, update and recover with owner data preserved | 3–5 |
| 15 | Evaluation — run the reliability suite and publish measured cost and quality results | 3–5 |

**Milestones** — Conversational agent at Phase 3, tool-using assistant at 5, always-on MVP at 7, portfolio MVP at 9, concurrent personal assistant at 11, reference feature coverage at 14 and evaluated release at 15.

## Architecture decision records

| ID | Choice | Rationale |
|---|---|---|
| ADR-001 | Python | AI integrations, automation and developer familiarity |
| ADR-002 | LangGraph | Explicit state transitions and resumable workflows |
| ADR-003 | Direct OpenAI API | Own the reasoning loop and context policy |
| ADR-004 | GPT-5.4 mini initially | Tool support and predictable starting cost |
| ADR-005 | PostgreSQL | Durable events, concurrency and checkpoint support |
| ADR-006 | Modular monolith | Keep one codebase and clear service boundaries |
| ADR-007 | PostgreSQL queue | Avoid another broker for single-owner volume |
| ADR-008 | Markdown memory | Readable, portable personal knowledge |
| ADR-009 | Defer vector retrieval | Establish a recall baseline before adding infrastructure |
| ADR-010 | Permission-based autonomy | Keep authority with the owner |
| ADR-011 | Docker isolation | Separate agent execution from the Mac's personal files |
| ADR-012 | Telegram long polling | Avoid public inbound webhooks |
| ADR-013 | Single owner | Simplify identity and authorization |
| ADR-014 | Independent jobs | Keep the main chat responsive |
| ADR-015 | Application budget reservations | Bound concurrent spending before requests start |
| ADR-016 | Local observability | Limit resource use and external data sharing |
| ADR-017 | Four logical graphs | Separate chat, delegated work, memory and maintenance |
| ADR-018 | Local Mac | Use existing hardware initially |
| ADR-019 | Deterministic scheduling | Preserve reminders without inference costs |
| ADR-020 | Versioned evaluations | Measure improvements and catch regressions |

**Next milestone** — Phase 1 covers the project foundation only. This specification does not start implementation.
