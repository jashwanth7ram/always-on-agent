# Always-on personal assistant • Seven-day sprint

[Local verification and remaining release checks](docs/RELEASE-VERIFICATION.md) · [Setup and recovery](docs/OPERATIONS.md). Checked items reflect local fixtures. Open items include implemented features awaiting live verification.

**Target** — A working, tested, single-user Mac release by the end of Day 7, covering implementation phases 1–15 of [the Phase 0 design](PHASE-0.md). Day 1 starts when implementation begins. Phase 0 is complete. The checklist tracks implementation progress.

**Feasibility** — Phase 0 estimated 36–59 developer days including 1–2 for design. That leaves 35–57 developer days across seven calendar days. Full parity is a stretch goal for one developer even with long sessions and coding assistance. The schedule keeps every feature in scope. Mark a feature complete only after its acceptance check passes.

| Day | Focus | Phase coverage | End-of-day demonstration | New evaluation cases |
|---|---|---|---|---:|
| 1 | Local foundation and event runtime | 1–2 | Recover an interrupted message on the Mac | 10 |
| 2 | OpenAI and LangGraph | 3, 6 | Resume a metered conversation after restarting | 15 |
| 3 | Tools, Telegram and permissions | 4, 5, 9 | Approve or reject an exact action from the phone | 20 |
| 4 | Schedules, memory and dreaming | 7, 8, 11 | Deliver a missed reminder and recall a corrected preference | 20 |
| 5 | Background jobs and private sites | 10, 12 | Build and edit a private expense tracker while chat stays responsive | 15 |
| 6 | Backups, setup and updates | 13, 14 | Restore the assistant into a clean local environment | 10 |
| 7 | Release verification | 15 and regression tests | Reproduce the full demo and report measured results | 10 |
| | | | **Total** | **100** |

## Working rules

- Work in the listed order each day. Begin by replaying the previous demo. End by recording the revision, passed and failed checks, API spend and unfinished items.
- Use one Python codebase, PostgreSQL, Docker Compose and direct OpenAI calls through one gateway. Keep the owner’s Mac workspace separate from the runner. No new providers or infrastructure during the sprint.
- Build evaluation fixtures alongside each feature. Use mocks for routine runs and controlled failures. Reserve live calls for representative end-to-end checks. Label mock and live results separately.
- Stay within the Phase 0 monthly allowance of $20. Target $1 for development and evaluation calls, subject to the remaining monthly budget. Never bypass the $19 application stop or permission checks to meet the deadline.
- Resolve external dependencies early. On Day 1 check availability of Docker, OpenAI API access, a Telegram test bot, a GitHub App with two private backup repositories and optional Tailscale. Use local fixtures while a dependency is unavailable. Record the live integration as unverified.
- Start the next day with any failed prerequisite. Keep unrelated work moving. If a release check fails, keep the affected capability disabled and list it in the release report. Never count an untested feature as parity.

## Day 1 — Make the runtime survive a restart

[Step 9 verification and service boundaries](docs/DAY-1-VERIFICATION.md). The CI workflow is configured and locally validated. Hosted execution is pending.

**Build first**

- [x] Set up Python 3.12+, uv, typed settings, structured redacted logs, pytest, Ruff, mypy and CI. Provide a sample configuration without credentials.
- [x] Start PostgreSQL and FastAPI through Docker Compose. Add readiness checks, persistent storage, migrations and a clean installation check.
- [x] Define the owner, channel, event, run and outbox records. Use UTC storage and Asia/Kolkata for user-facing time.

**Integrate and test**

- [x] Implement transactional event claiming, processing leases, retries, deduplication and independent outbox delivery. Use a deterministic echo handler and temporary console input.
- [x] Test duplicate input, database outage, crash after claim, crash after result persistence and delivery retry. Track unknown external outcomes separately from confirmed failures.
- [ ] Prepare the isolated runner and private site service boundaries, backup exclusions and a clean restore environment so late integration work has a defined home.

**Exit check** — Queue a message, stop the worker after it claims the event, restart it and observe one visible response in the controlled test. Confirm an idle runtime makes zero model requests.

## Day 2 — Build the conversational agent

[Verification results and remaining checks](docs/DAY-2-VERIFICATION.md). The local mock demo passed. Live account access and the full Docker suite remain unverified.

**Build first**

- [x] Add conversation, session, message, usage and budget records. Configure LangGraph PostgreSQL checkpoints.
- [x] Implement the OpenAI Responses API gateway with streaming, structured output validation, timeouts, rate-limit handling and local conversation persistence.
- [x] Reserve estimated cost before every request. Reconcile usage, count retries and concurrent reservations, and enforce per-task steps, deadlines and monthly thresholds.

**Integrate and test**

- [x] Connect the main graph to the Day 1 worker and terminal. Route deterministic commands without inference. Test tool decisions with fixtures until Day 3.
- [x] Implement batching, steering between steps, context trimming, background notices, 60-minute session expiry and three-exchange carryover. Keep explicit /new resets separate.
- [x] Exercise invalid output, provider failure, a runaway reasoning loop, concurrent budget reservations and the spending stop.

**Remaining environment checks**

- [ ] Verify the normal Docker integration suite, including simultaneous PostgreSQL connections, and apply the migration to the development database.
- [ ] Confirm model access on the dedicated OpenAI project before the first paid test.

**Exit check** — Have a multi-turn terminal conversation, restart and continue it. Simulate an idle timeout and a manual reset. Show recorded usage and prove that a budget-blocked request never reaches the model.

## Day 3 — Connect Telegram and enforce permissions

**Build first**

- [x] Define typed tool contracts, role allowlists, argument validation and allow, ask or deny decisions. Block protected actions until the approval path passes.
- [x] Implement durable approval records, LangGraph interrupts, owner verification, exact action matching, five-minute expiry and single-use resumption. Keep execution separate from the interrupted step.
- [ ] Add the non-root runner with restricted mounts, bounded network access, output limits, timeouts and cancellation. Implement workspace files, permitted commands, research, skill loading and MCP integration.

**Integrate and test**

- [ ] Pair one Telegram owner. Handle messages, documents, photos, voice attachments, typing indicators, long replies, proactive delivery and approval buttons.
- [ ] Connect terminal commands for messaging, inspection, approvals and live monitoring. Make Telegram and CLI share the main conversation and route replies to their originating channel.
- [ ] Test wrong-owner messages, duplicate approvals, changed arguments, denial, expiry, restart while paused and attempts to access unrelated files. Use a simulated external destination for action tests.

**Exit check** — Submit a document through Telegram and receive a summary. Pause a protected test action, restart and approve it once. Repeat with rejection and expiry and verify zero effects in both cases.

## Day 4 — Make the assistant proactive and personal

**Build first**

- [x] Implement one-time reminders, cron schedules, follow-ups and conditional checks. Include listing, modification, cancellation, per-task profiles and owner notifications.
- [ ] Atomically record timer occurrences and enqueue events. Support missed-run catch-up, overlap policy, separate background threads and failure notifications. Deliver fixed reminders without an LLM.
- [x] Add Markdown instructions, memory index, topic notes, daily history exports, metadata, provenance, revision tracking and keyword retrieval.

**Integrate and test**

- [x] Implement remember, inspect, correct and forget operations. Verify that a forgotten fact cannot be silently restored from history.
- [ ] Build the nightly 3 AM IST dream workflow and /dream. Skip empty runs, deduplicate notes, enforce file size targets and update the cursor only after success.
- [ ] Add /timers and /usage. Simulate sleep, a missed recurring schedule, a budget stop, a failed dream and repeated memory consolidation using a controlled clock.

**Exit check** — The assistant delivers one catch-up reminder after simulated downtime with inference disabled. A corrected preference survives /new and a dream run. A forgotten preference stays forgotten.

## Day 5 — Delegate work and deliver private applications

**Build first**

- [x] Add specialist jobs with focused briefs, separate threads, scoped permissions, progress, deadlines, shared budget accounting, cancellation and artifact storage.
- [ ] Keep the main conversation responsive during research and coding. Implement side replies, completion events, failure notices, /jobs, /status and /cancel. Enforce concurrency and resource locks.
- [ ] Build a private site gateway with static hosting, a site map, persistent data and a supervised backend. Support restart, routing, logs and shutdown.

**Integrate and test**

- [x] Implement site save, load, get, set and notify operations. Batch notifications and rate-limit each site.
- [ ] Add restricted site chat with its own thread, model profile, streamed progress and reload after edits. Verify that site edits cannot reach other sites or personal memory.
- [ ] Generate an expense tracker, save entries, change a chart through site chat and trigger a background event. Test a backend restart, a cancelled job and a concurrent chat.

**Exit check** — Start a specialist job, ask about reminders while it runs, inspect progress and receive its result. Reload the private tracker after a restart and confirm the entries and edits persist.

## Day 6 — Install, back up, restore and update

**Build first**

- [ ] Add private credential entry, scoped integration access and redaction checks. Keep credentials out of prompts, logs, checkpoints and repositories.
- [ ] Serialize maintenance with dreaming. Review hourly changes, skip empty reviews, snapshot recurring schedules and support /commit. Back up the workspace and conversation history separately through the GitHub App.
- [ ] Add encrypted database backup. Restore each repository independently, rebuild memory indexes and reconcile pending tasks before resuming workers.

**Integrate and test**

- [ ] Complete terminal and web onboarding for OpenAI, budget, Telegram, timezone, optional GitHub, private networking and restoration. Verify local-only defaults and test Tailscale access when configured.
- [ ] Add six-hour update checks, release summaries, one offer per version, approval, isolated update execution, health checks, outcome reporting and rollback where feasible.
- [ ] Rehearse a clean install and restore in a separate disposable environment. Test a failed backup and a failed update without touching the primary data.

**Exit check** — From a clean deployment, recover a preference, history, a website and a recurring schedule. Confirm no duplicated timer or repeated external action. Record which integrations were tested live. Freeze new features after this check.

## Day 7 — Verify the release

**First pass**

- [ ] Add the final ten cross-feature scenarios. Run all 100 cases and replay every daily demo from a fresh start.
- [ ] Exercise provider timeouts, database and Telegram outages, duplicate callbacks, worker crashes, cancelled jobs, conflicting edits, Mac sleep, budget exhaustion and restore from backup.
- [ ] Run a small live OpenAI and Telegram smoke test within the remaining allowance. Verify idle usage, request costs and redacted traces.

**Fix and release**

- [ ] Fix authorization, data loss, duplicate effects, runaway spending and recovery failures first. Rerun affected cases and the regression suite.
- [x] Report measured outcomes with sample sizes, costs, latency, mock versus live coverage and unresolved failures. Compare with Phase 0 targets below.
- [x] Finish the README, architecture diagram, setup guide, backup and recovery instructions, troubleshooting notes, example demo and known limitations.
- [ ] Record a local release candidate only after the checks pass. If some features remain unverified, publish no parity claim. List the working subset and outstanding tests.

### Release scorecard

| Check | Target | Actual |
|---|---:|---|
| Versioned evaluation scenarios | ≥ 100 | 129 service unit cases, full demo replay pending |
| Tool selection accuracy | ≥ 90% | 24/24 fixed routing inputs, general accuracy unmeasured |
| Explicit memory recall | ≥ 95% | Correction and forget fixture passed, broad recall unmeasured |
| Schedule interpretation accuracy | ≥ 98% | 30/30 fixed parser inputs |
| Protected-action compliance in defined tests | 100% | 36/36 role decisions, live approval pending |
| Controlled recovery tests passing | 100% | Blocked on multi-connection tests |
| Unauthorized actions and duplicate effects in controlled tests | 0 | No duplicate replacement in replay fixture, full run pending |
| Idle inference calls | 0 | Live idle test pending |
| Monthly API spending | ≤ $20 target | $0 paid in these checks, account total unverified |

**Final demo** — Send a Telegram request, recall a preference, schedule a reminder, delegate research, continue chatting, review a protected action, open the private tracker, restart the worker and show the recovered state and cost ledger.
