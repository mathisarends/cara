# Heartbeat

Cara periodically and silently checks what she promised to follow up on and
which of her automations went wrong. This note explains the design and how it
relates to OpenClaw.

## OpenClaw as reference

OpenClaw dropped its separate heartbeat subsystem in mid-2026. Its `doctor`
migrates `agents.defaults.heartbeat`, `HEARTBEAT.md` and the `HEARTBEAT_OK`
token into an ordinary automation job named *Proactive check*
(docs.openclaw.ai/gateway/heartbeat, /automation/cron-jobs/*). That job:

- **Schedule:** is disabled by default and, once enabled, runs every 30 minutes.
- **Context:** runs in the main conversation, with the job's private *scratch*
  checklist added. The operator and the agent both edit the scratch.
- **Skipping:** finishes without a model call when the checklist is explicitly
  empty (`skipIfScratchEmpty`).
- **Admission:** waits for the agent to be idle (`idleOnly`) and honours
  `activeHours`.
- **Silence:** stays quiet through `NO_REPLY`, or through `record_result` with
  `no_change`, `progress`, `done`, `blocked` or `needs_attention`. Quiet runs
  leave the transcript untouched.

The lesson is that a heartbeat is not a special mechanism. It is a periodic
job with three parts:

- a checklist as input,
- a cheap skip when the checklist is empty,
- a structured result that is silent by default.

## Cara's design

Cara is voice-first, so a delivered heartbeat result means unprompted speech in
a room. The heartbeat therefore **never speaks**.

| Aspect | Cara |
| --- | --- |
| Schedule | `automations.heartbeat_schedule`, a cron expression in the device time zone, by default `0 7-22 * * *` (hourly from 7:00 to 22:00). `null` disables it. |
| Catch-up | A check missed while Cara was not running is caught up once at startup. Later missed checks are not repeated. |
| Input | `HEARTBEAT.md` in the workspace, plus the automation runs that failed, were missed or were interrupted since the last check (the first check looks back one day). Cara adds checklist lines in conversation when she promises a follow-up, and removes them during a check once they are done or expired. |
| Skip | Headings, comments and empty bullets do not count as entries. Without entries and without unsuccessful runs, no model call is made. |
| Context | An isolated turn (`IsolatedTurns.answer`) with all of Cara's tools and memory files. Nothing is written into the spoken thread. |
| Result | A structured answer with an optional `notice`. A notice is stored in `automations.sqlite3` and shown to Cara once, as a `<heartbeat_notice>` observation at the next model step of a live conversation, never in an isolated turn. She mentions it after answering the user. Notices still waiting are listed in the next check prompt so they are not repeated. |
| Pause | `pause_heartbeat(for_minutes | until)`, `resume_heartbeat()` and `heartbeat_status()`. The pause and the last check time persist in `heartbeat.json`. Runs that failed during a pause are still reviewed afterwards. |

The heartbeat lives in the automations extension because it reads the run log
of `AutomationStore`, and extensions must not import each other.

## Not yet

- Waiting for idle: checks run alongside a live conversation, like routines do.
  This is harmless as long as checks never speak.
- Wake events, for example a situation change that triggers a check
  immediately.
- Several checklists or check jobs.
