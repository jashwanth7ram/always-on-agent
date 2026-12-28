# Running and recovering the assistant

## Start locally

Follow the [first run](../README.md). For a browser form, use `bash scripts/assistant.sh setup --web` and open [local setup](http://127.0.0.1:8765). Stop the wizard after saving. Restart the assistant to reload settings. Blank fields preserve prior values. To disable a saved service remove its settings from both local env files while stopped. Exported environment variables take priority.

Use one worker group per database. The terminal with `--sites` runs a separate loopback site process. Alternatively, after starting PostgreSQL and migrating, use `bash scripts/assistant.sh serve` for the API with workers. Check [readiness](http://127.0.0.1:8000/ready). Only the API provides that readiness route.

For login startup after testing, run `uv run --locked python scripts/mac_service.py install`. Replace `install` with `status` to inspect or `stop` to unload and remove this launch agent. PostgreSQL and Docker need to be available independently. Check `logs/assistant.log` if it restarts. Nothing runs while the Mac sleeps.

## Commands to explore

| Try | What happens |
|---|---|
| `/correct editor Vim`, `/recall editor`, `/forget editor` | Change and remove an explicit preference. |
| `/dream` | Export notes and history locally. History and old backups can retain forgotten text. |
| `/cron 0 9 * * 1-5 Stand up` | Weekday reminder in the owner's timezone. Use numeric five-field cron. Missed repeats coalesce. |
| `/timers`, `/reschedule ID 2h`, `/cancel ID` | Inspect, move a one-time reminder or cancel an active task. Use cron syntax for recurring changes. |
| `/job research Python, PostgreSQL` | Look up public topics on Wikipedia. Never put secrets in search terms. |
| `/jobs`, `/artifact ID`, `/ask ID question` | Check progress, read output or ask a follow-up. Keep at least two workers for concurrent chat. |
| `/site expenses`, `/page notes hello`, `/sites` | Create a tracker or text page and list sites. Try asking for a donut chart inside the tracker. |
| `/simulate friend hello` | Exercise approval without sending a real message. |

## Optional connections

- Keep `CHAT_MODE=mock` for development. Live mode requires a dedicated OpenAI key and the configured priced model. Inspect `/usage`. The default monthly application stop is $19. Check provider spending separately, especially after restoring older data.
- Enter both the Telegram bot token and the owner's numeric private ID in setup. Only pair a bot you control. Test denial from a second account first. Photos and voice are attachments. For PDF extraction build `docker build -f Dockerfile.pdf -t assistant-pdf:local .` and enable the runner.
- For `/check file.py` enable `RUNNER_ENABLED=true` and make the python:3.12-slim Docker image available. This is a syntax check. For MCP configure a trusted loopback HTTP server and comma-separated `MCP_READ_TOOLS`. Verify each tool is read-only before allowing it.
- Sites share one owner key. Keep the service on loopback. No Tailscale access has been provisioned. Never expose the setup wizard or API publicly.

## Backup and restore

Keep `BACKUP_KEY` outside this machine in a password manager. Database contents, Markdown exports and chat output are private plaintext. Only encrypted snapshots belong in backup storage.

1. Run `/commit` and inspect the job result. Check `workspace/backups/workspace.enc` and `history.enc`. For optional remote copies configure a GitHub App restricted to two distinct private repositories with contents read/write, its installation ID, local private key path and both repository names. Set `BACKUP_ENABLED=true` only after checking access.
2. For a full local database snapshot run `bash scripts/assistant.sh setup --dump`. Keep a separate copy of `database.enc`. Install matching PostgreSQL client tools first. This file is separate from both GitHub backups.
3. Rehearse in a disposable environment with workers stopped, integrations off, the original key and copied encrypted files. Use one recovery method below. Never restore over the original database.

**Workspace recovery.** Migrate an empty database, run the console once with `/status`, then exit. Run `bash scripts/assistant.sh setup --restore workspace`. The assistant rebuilds notes and pauses recurring schedules. One-time timers and approvals are excluded. Independently use `bash scripts/assistant.sh setup --restore history` to export readable Markdown under `workspace/recovered-history`. Append `--github` to either command to fetch its remote copy.

**Database recovery.** Use `bash scripts/assistant.sh setup --restore-db restore_trial` with a role allowed to create a new database. Only switch the test configuration to that database after successful reconciliation. Pending effects are quarantined, running jobs cancelled and held costs marked uncertain. Review delivery records and provider billing before any retry. Inspect `/timers` and use `/resume ID` for wanted recurring schedules. Recreate one-time reminders manually after review.

## Updates and troubleshooting

For the optional Compose API with default image tags and port 8000, configure a trusted public `UPDATE_REPO`. Review the offered commit and release notes before using `/upgrade version` and approving it. Back up first. Stop any host workers. Run `PYTHONPATH=src uv run --locked python scripts/update.py` from the project root. This changes the API image only. It does not update the checkout or migrate schemas. For compatible schemas use `--rollback` to restore the previous image. Inspect `workspace/updates/result.txt` and readiness. This flow still needs a real Docker rehearsal.

- If PostgreSQL fails, check Docker Desktop, `docker compose ps`, the configured port and the original password. Changing a password in a file does not change an existing database role.
- If a reply disappears, check for another worker group and inspect the inbox before resending. UNKNOWN delivery may have succeeded.
- If the tracker rejects a save, reload the latest revision and reapply the edit. For a rejected login verify the site key and restart after changing it.
