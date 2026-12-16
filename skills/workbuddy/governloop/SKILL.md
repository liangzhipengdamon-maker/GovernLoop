---
name: governloop
description: >-
  First-class GovernLoop command entrypoint. Run "/governloop" to auto-create a
  session for the current repository and task (session id <PROJECT>-<TASK>-<DATE>
  is generated automatically), bind a ChatGPT conversation URL once per session,
  and report review checkpoints (NEW_BLOCKER / UNEXPECTED_STATE /
  BEFORE_DESTRUCTIVE_ACTION / REVIEW_REQUIRED / FINAL_VERIFICATION) with evidence
  attachments to the bound conversation using the Codex in-app browser by default
  or the user's selected Chrome instance.
  Use when the user types /governloop (new|status|bind|end), says
  "Use GovernLoop for this task", or needs a GovernLoop review session /
  checkpoint reporting / session routing for the current repo.
agent_created: true
---

# GovernLoop session manager + checkpoint reporter

Normal user workflow (user types only two commands):

```text
cd <project>
/governloop          # creates/resumes the session, asks once for the conversation URL if missing
work normally        # (agent reports checkpoints automatically)
/governloop end      # optional FINAL_VERIFICATION + removes temp session state
```

For agents that expose GovernLoop as a native skill rather than a slash command,
the equivalent user request is simply: `Use GovernLoop for this task.`

## Codex browser attachment rule — follow every time

When a Codex-managed browser checkpoint includes files, a path in the message
does **not** attach the file. Open the attachment menu in the bound ChatGPT
conversation and choose file upload. In the macOS picker, click **Documents** in
the left sidebar and open nested folders one at a time until you can select the
file; then click **Open**. Wait until the filename/attachment chip is visible in
the message composer before sending. If the picker is awkward, open the folder
in Finder and drag the file into the composer, or copy it in Finder and paste
into the focused composer. In either case, verify the filename/chip appears
before sending. If it does not, stop: do not claim it was attached or send the
checkpoint as if it were.

After sending, confirm the user turn appeared, wait for the assistant to finish,
and read the complete reply from that same conversation before completing the
handoff. An open picker, typed path, or clicked Send button alone is not proof
of successful delivery.

## Commands

| Command | Behavior |
|---|---|
| `/governloop` | Create or resume a session for the current repo. Detects repo/task and creates `<PROJECT>-<TASK>-<YYYY-MM-DD>`. If the current Agent has the Codex Browser tool, list the in-app browser and Chrome instances, recommend in-app, and ask the user which browser and ChatGPT conversation to bind. Otherwise retain that Agent's existing browser flow (WorkBuddy uses Chrome CDP). |
| `/governloop status` | Show repo, task, session id, conversation bound (yes/no), browser provider, last checkpoint, pending handoff type/sequence/path, temp state path. |
| `/governloop bind <conversation-url> [--browser codex\|chrome\|chrome-cdp] [--browser-id ID]` | Store the ChatGPT URL and browser choice in temp session state only. Codex-capable agents can choose in-app or a selected Codex-managed Chrome; agents without that tool keep their native transport. `chrome-cdp` keeps the legacy 9233 relay. |
| `/governloop checkpoint <TYPE> [--message ...\|--message-file ...] [--attach PATH ...]` | Report a checkpoint using the browser provider stored in this session. Codex and Codex-managed Chrome sessions stage a handoff; `chrome-cdp` uses the Neutral Relay. |
| `/governloop complete <SESSION> <TYPE> <SEQUENCE> --response-file <PATH> --receipt-file <PATH>` | Finalize a Codex browser handoff only after validating the request ID, browser/session binding, send/readback attestations, response hash, and attachment hashes. |
| `/governloop resume [--session ID]` | Show the existing pending handoff or reconcile an interrupted commit. Never silently resend. |
| `/governloop abort <SESSION> <TYPE> <SEQUENCE> --confirmed-not-sent` | Clear a pending handoff using the agent's explicit not-sent attestation; GovernLoop cannot independently observe browser delivery. |
| `/governloop end [--final] [--attach ...]` | Send `FINAL_VERIFICATION` if `--final` and bound, then remove temp session state. For Codex browser, complete the staged final checkpoint first, then run `/governloop end` without `--final`. Never modifies the canonical config. |

## Session rules (mandatory)

1. The conversation URL is **task/session-level state**. Ask the user **once per
   session**; reuse it for every checkpoint in the same session; never write it
   to `~/.governloop/relay/config.json`.
2. Reuse an existing session only when: same repo + same task/session + valid
   temp state exists. Never inherit a conversation URL across unrelated sessions
   or repos (new session starts unbounded).
3. Session state lives at `/tmp/governloop-session-<SESSION_ID>.json`
   (override with `GOVERLOOP_STATE_DIR`). Request/response/config temp files for
   checkpoints are also written there.
4. `status` exposes any pending handoff. One session may have only one pending
   handoff at a time. `end` refuses while one is pending. Use `resume` to
   continue it. `abort` records the agent's explicit attestation that the
   message was not sent; GovernLoop cannot independently observe browser delivery.
5. `/governloop end` removes the temp state; the canonical routing config is
   never touched.
6. Browser choice follows the current Agent's available native capabilities.
   For this Codex entrypoint, recommend the in-app browser by default and list
   available Chrome instances; when the user chooses Chrome, use only the exact
   Chrome instance and conversation they selected. Agents without the Codex
   Browser tool retain their existing transport.

## Conversation URL runtime truth

Do not pre-reject a user-provided ChatGPT conversation URL from remembered or
cached instructions. Pass the exact URL to the currently installed GovernLoop
CLI and treat that CLI result as runtime truth.

Current Core accepts both common conversation shapes:

```text
https://chatgpt.com/c/<conversation-id>
https://chatgpt.com/g/<project-or-gpt-id>/c/<conversation-id>
```

The second form is used by ChatGPT Project/custom-GPT conversation pages. Keep
the full URL intact; do not rewrite it to `/c/<id>` before binding. If the CLI
rejects a URL, surface its actual error instead of inventing an older workaround.

## Checkpoint response readback

Treat the `governloop checkpoint` command's stdout as the normal readback
boundary. On success it prints the complete assistant reply between
`RESPONSE_BEGIN` and `RESPONSE_END`. Consume that text directly. Do **not** open
`/tmp/governloop-response-*` or other GovernLoop temp files merely to obtain the
reply; those files are internal evidence/state and may cross the agent sandbox
boundary.

## Install / upgrade reload rule

If installation or upgrade output includes `AGENT_RELOAD_REQUIRED`, do not
continue GovernLoop setup in that same running agent session. Tell the user to
restart/reload the agent once, then continue from `Use GovernLoop for this task.`
The files may already be updated on disk while the current agent session still
has an older skill cached in memory.

## Checkpoint reporting

Automatically report (text + relevant evidence attachments to the bound
conversation) when any of these occur:

- `NEW_BLOCKER`
- `UNEXPECTED_STATE`
- `BEFORE_DESTRUCTIVE_ACTION`
- `REVIEW_REQUIRED`
- `FINAL_VERIFICATION`

Ordinary progress must NOT be sent to the conversation (avoid noise). Only the
five checkpoint types are sent.

Evidence attachment policy (see `references/policy.md` for the full contract):

- Before attaching: file exists → relevant → secret scan → record
  filename/size/sha256. The script refuses missing files and files containing
  secret patterns (PATs, `sk-`, `AKIA`, `Bearer`, ...) — for secret-bearing
  evidence, create a `.redacted` copy and attach only that.
- Never attach: `.env`, tokens, credential backups, browser profiles, caches,
  `node_modules`, secret configs, irrelevant raw logs.
- A local path written in the text does NOT count as attachment delivery.
- Success = `TEXT_RELAY: PASS` AND all required attachments delivered; any
  attachment failure → `CHECKPOINT_DELIVERY_INCOMPLETE` (never a false
  COMPLETE), and the relay is not invoked.

## Invocation

The agent runs the bundled script directly (do not make the user do this):

```bash
python3 <skill-dir>/scripts/governloop_session.py <subcommand> [args]
```

The installed stable CLI `~/.governloop/bin/governloop` is also valid and should
be preferred when the universal installed skill is being used by OpenCode,
Claude Code, Codex, or another agent integration.

Environment:

- `GOVERLOOP_STATE_DIR` — session state dir (default `/tmp`)
- `GOVERLOOP_CDP_PORT` — CDP port (default `9233`, falls back to the canonical
  config's `runtime.cdp_port`, then 9233)
- `GOVERLOOP_RELAY_PATH` — path to `neutral_relay.py` (default
  `~/Documents/02_other_projects/GovernLoop-workspace/repos/GovernLoop/tools/neutral-relay/neutral_relay.py`)
- `LINEAR_ISSUE_ID` / `GITHUB_ISSUE_ID` / `ISSUE_ID` / `TASK_ID` — task identity
  from the current task context (highest priority)

Exit codes: `0` success, `1` error (incl. `CHECKPOINT_DELIVERY_INCOMPLETE`),
`3` `USER_CONVERSATION_SELECTION_REQUIRED`, `4` `CODEX_BROWSER_HANDOFF_REQUIRED`
(the agent must deliver/read back and call `complete`).

## Workflow for the agent

1. On `/governloop`: run `new`, then choose a transport supported by the
   current agent. If the Codex Browser tool is available, inspect its inventory,
   list the in-app browser and current Chrome instances, recommend the in-app
   browser, and ask which browser to use. Bind the chosen Codex-managed browser
   with `bind <url> --browser codex|chrome --browser-id <selected-id>`. If the
   current agent does not have the Codex Browser tool, retain its existing
   native workflow; for WorkBuddy this means the legacy CDP relay, bound with
   `--browser chrome-cdp`. Ask for the exact ChatGPT conversation URL once.
   Do not infer a Chrome instance from an unstable shell command or select one
   silently.
2. During work, for Codex-managed browser sessions:
   - Run the normal `checkpoint <TYPE> --message ... --attach ...` command.
     A `CODEX_BROWSER_HANDOFF_REQUIRED` result is expected and includes exact
     request, response, and handoff file paths.
   - Read the handoff manifest for the saved browser id and attachment paths.
     Read the staged request and use the documented Codex Browser API to select
     that browser id and the already-open tab whose URL exactly matches the
     bound conversation.
     If the exact tab is missing or ambiguous, stop and report incomplete.
   - Before upload, recompute each staged attachment's size and SHA-256 and
     require an exact match with the manifest. Upload using a documented browser
     API; verify each filename is visible in the composer before sending. If
     upload is not supported or a digest differs, do not send the checkpoint.
   - Send the request once. Verify it appears as a user turn, wait until the
     assistant turn is complete, and read the complete response from that same
     conversation. Do not report success based on a diagnostic snapshot alone.
   - Write the complete response to the exact `RESPONSE_FILE` path. Create a
     receipt JSON containing the exact `request_id`, `session_id`, `sequence`,
     `browser_id`, and `conversation_url` from the manifest; set
     `send_confirmed`, `assistant_complete`, and `response_complete` to `true`;
     include `transport`, `request_sha256`, and `response_sha256` (SHA-256 of
     the exact response file bytes), plus one attachment record per file with
     its `name`, `size`, `sha256`, and `upload_confirmed: true`. Then run
     `complete <SESSION> <TYPE> <SEQUENCE> --response-file <PATH> --receipt-file <PATH>`.
     Consume only the resulting `RESPONSE_BEGIN` / `RESPONSE_END` reply.
   - On restart or tool interruption, run `resume`; inspect the same conversation
     before deciding whether to continue sending or read back. Never resend if
     delivery may have happened. Abort only with the agent's explicit
     not-sent attestation; the session manager cannot independently verify it.
3. For `chrome-cdp` sessions, preserve the existing CDP Neutral Relay path. Confirm
   the exact conversation tab is open before the first checkpoint.
4. When a checkpoint type occurs, attach only relevant, secret-safe evidence
   (max a few files).
5. On `/governloop end`, distinguish the configured provider. For `chrome-cdp`,
   run `end --final --attach <final-report> <manifest>` if a final report is
   appropriate. For `chrome` (Codex-managed) and `codex`, send and complete
   `checkpoint FINAL_VERIFICATION` first, then run `/governloop end`. Verify the
   temp state file is gone and the canonical config was untouched.

See `QUICK_START.md` for the user-facing guide and `references/policy.md` for
the full session-routing / checkpoint / attachment-delivery contract.
