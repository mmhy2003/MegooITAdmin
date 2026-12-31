# MITA-60 design: the agent's knowledge loop

This design goes with mockup **v1** ("Agent knowledge loop: chat, resolution, promotion, server profile, summary"), accepted as drawn. Its assumed parts count as decided.

## Goal

An agent starts a task with the server's profile and the closest earlier fixes. After a session that changed something, it writes down what fixed the problem, linked to the commands that really ran. The second time a fault comes back, it is solved in fewer steps.

Around that loop, every session leaves a summary, server profiles keep their facts fresh by themselves, and a fix that worked twice can become a runbook.

## Terms

| Term | Meaning | Words to avoid |
|---|---|---|
| **Resolution** | An entry that says what was wrong on a server, what fixed it and how that was checked. | fix note |
| **Server profile** | The one entry per server that says what the server is. | |
| **Facts** | The part of a server profile that the platform fills in and refreshes itself. | auto section |
| **Notes** | The rest of a server profile, written by people and agents: its body. | |
| **Facts out of date** | The facts are more than 3 days old. | stale (that stays "verified more than 180 days ago") |
| **Give** | The platform puts entries in front of the agent before it starts. | inject, preload |
| **Write-up** | The extra step in which the platform asks the agent for a resolution. | wrap-up |
| **Changed something** | At least one approved command or file write classed *change* or *destructive* ran in the session. | |
| **Worked** | A session followed a resolution, or wrote it, and the problem was gone afterwards. Recorded once per session. | success count |
| **Promote** | An Admin makes a runbook from a resolution that worked twice. | convert |
| **Interaction summary** | An entry, one per session: what was asked, what was done and how it ended. | report |

## Decisions

### Locked decisions

**1. A session's interaction summary is read by the same people as its chat:** the session's person, Owners and Auditors.

| Option | UX | Correctness | Risk | Cost |
|---|---|---|---|---|
| **The same people as the chat** | mixed | good | good | – |
| The people of the groups it touched | good | mixed | mixed | – |
| The chat's readers, plus Admins of the groups | good | good | mixed | – |

Weakest axis: UX. A group's Admin doesn't see what colleagues asked the agent, only the resolutions and the group's audit events.

Rejected: *the people of the groups* shows one team what was asked about another's servers, and has no answer for a session that touched no server. *Plus Admins* lets an Admin of one group read about the others.

**2. Facts live beside the notes, not in the entry's text.** A refresh adds no version and leaves the review state alone.

| Option | UX | Correctness | Risk | Cost |
|---|---|---|---|---|
| **Beside the notes, refreshed on a schedule** | mixed | good | good | – |
| In the entry's text, in a marked block | mixed | mixed | mixed | – |
| Not stored, read when opened | mixed | mixed | good | – |

Weakest axis: UX. History shows only changes to the notes, not how the server changed.

Rejected: *in the text* turns verified notes into part of an unreviewed version at each refresh. *Not stored* means search can't find a server by its facts.

**3. The agent says that a resolution worked, and the platform checks the claim.** It is refused unless the session received or wrote that resolution and a change succeeded.

| Option | UX | Correctness | Risk | Cost |
|---|---|---|---|---|
| **The agent says so, the platform checks** | good | mixed | good | good |
| A person confirms in the chat | mixed | good | good | good |
| The platform decides alone | good | poor | mixed | good |

Weakest axis: correctness. The agent can be wrong about a fault that comes back later. The Admin sees each session and its evidence before promoting.

Rejected: *a person confirms* leaves most resolutions uncounted, as few people answer. *The platform alone* has only exit statuses when no alert was involved.

### Routine choices

**Answered**
- All five pieces are in this task.
- The write-up starts after 10 quiet minutes, or when the session ends, whichever comes first. A later change in the same session updates the same resolution.
- The platform makes summaries from its records, without a model.
- Verified and unreviewed resolutions are both given, and unreviewed ones say that no person has checked them.
- At most 3 resolutions are given.
- The session that wrote a resolution counts as the first time it worked.
- Promoting opens the editor with a new runbook. The resolution stays, and the two link to each other.
- Facts are refreshed every 6 hours and flagged as out of date after 3 days.
- Every monitored server without a profile gets one by itself, with facts and empty notes.
- Agents can find interaction summaries with `kb_search`. This went against my recommendation, so their risk is listed below.

**Decided here, not asked**
- Entries are looked up for each message of a person, as a later one may name another server. An entry already given in the session is given again only when it has a new version.
- An agent finds only the summaries its person may read, and only when every group the session touched is open to the agent's profile. Summaries are found, never given.
- The write-up is kept in a table of its own, not in the transcript. The chat's rules for owed turns, idle time and later prompts stay as they are.
- During a write-up the gateway accepts only knowledge base tools, whatever the agent tries.
- Sessions that ended before the upgrade get no summary and no write-up.

## Verified facts

- **Sessions:** a session ends when its person ends it, after 24 idle hours, at its token budget, or when its profile is deleted or its person disabled. The gateway refuses an ended session (`agents/worker/tasks.py`, `agents/worker/runner.py`, `gateway/identity.py`).
- **Transcript:** `turn_state` counts any assistant or tool row after a person's message as a started turn. Write-up rows there would break an owed turn (`agents/transcript.py`).
- **Worker's role:** it can't read entries, approvals or executions, and holds no embedding key. The gateway has the search and the embedding model (`tests/security/test_db_privileges.py`, `gateway/tools/kb.py`).
- **Gateway's records:** `tool_calls` keeps the entry ID of each `kb_read` and `kb_write`. The gateway can't read a transcript's content.
- **Executions:** each has its tool call, server, exit status and times, and its audit events carry `execution_id` (`approvals/models.py`, `executor/audit.py`). The Audit page opens a chain with `?chain=<event>`.
- **Session token:** an ACP agent holds the same token the worker uses, so platform-only calls need a different one (`gateway/tokens.py`, `agents/acp_driver.py`).
- **Model relay:** it also refuses ended sessions, which matters for an ACP agent's write-up.
- **Entry rules:** an entry without a group is read by everyone signed in. A person can't create a summary (`kb/service.py`).
- **Redaction:** only the backend may ask for a redaction against the whole vault (`executor/openings.py`).
- **Collector:** it keeps containers, services, updates and certificates per server, but not the OS version, CPU count or listening ports (`collector/checks/`).
- **Empty bodies:** `passages.split` gives an empty body one empty passage, which the database refuses. The passage loop must skip empty notes.
- **Stale:** a verified entry is already flagged after 180 days (`kb/stale.py`).

Paths are under `backend/app/`, tests under `backend/`.

## Architecture

### 1. Before a task

1. The worker takes an owed turn. For a LiteLLM session it calls a new gateway tool, `recall`, with the message and the servers named in its evidence.
2. The gateway finds the servers: those from the evidence, plus names of visible servers that appear in the message, at most 5.
3. It answers their profiles (facts and notes) and at most 3 resolutions. The search covers the servers' groups and platform entries, so a fix from web-01 also helps web-02. A resolution linked to a named server goes above near equals. With no server named, it covers every open group.
4. A floor keeps weak matches out: a shared code term, two shared rare words, or a close enough meaning.
5. The worker stores the answer as a `knowledge_given` row after the person's message, so later turns see the same text.
6. `prompt.py` adds it to that message as a marked block of data. The rules tell the agent to use it as a hint, check it first, and still propose each command.

Each entry is cut at 4,000 characters and says how to read the rest. If `recall` fails or takes over 8 seconds, the turn goes on without it.

An **ACP agent** gets a new rule instead: call `kb_search` for the servers and the problem before proposing anything.

### 2. The write-up

A new worker loop, `agents/worker/write_ups.py`, looks each minute for sessions that changed something since their last write-up and are quiet or ended. At most 2 write-ups run at once, apart from the turns' own slots.

The write-up runs the profile's own driver on the transcript plus a request from the platform:
- Update the resolution you followed or wrote in this session. Otherwise search, then write a new one with the headings Symptom, Cause, Fix, and How it was checked.
- If the problem is gone and you checked it, call `resolution_worked` with one sentence of evidence.
- If there is nothing worth keeping, say so.

It has at most 8 model calls and 5 minutes. Its tokens count towards the session's total and budget. A new message from the person stops it at once, their turn runs, and the write-up comes again later.

**The gateway does the linking, not the agent.** When a resolution is written or reported as worked, the gateway links every command that ran in the session on servers of that resolution's group.

### 3. Interaction summaries

A loop in the backend, `kb/summaries.py`, takes ended sessions without a summary. It waits up to 30 minutes for a write-up, so the summary can link its resolution. The layout is fixed: Asked, Done, Ended, Resolution, Used. The text is redacted against the whole vault, and secret-like text is masked.

### 4. Facts

- The collector gets one more read-only check, `system`, each hour: OS and version, kernel, CPU count, memory, disks and listening TCP ports. It needs no extra rights on the server.
- A loop in the backend, `kb/facts.py`, builds each server's facts from the collector's stored results when they are 6 hours old, and creates missing profiles.
- The facts' date is the last successful `system` check. An unreachable server therefore goes out of date by itself.
- Facts are redacted against the group's secrets, and only when their text changed.
- Keyword search covers the facts. Meaning search covers the notes only.

### 5. Promotion

"Promote to runbook" shows to people who manage the entry once it worked twice and has no runbook yet. It opens the existing editor, filled in. The runbook is saved as the Admin's own verified version.

### Frontend

- `components/assistant/`: the "Given before the start" line and the write-up block.
- `components/kb/`: the facts card, the commands table, "Worked N times", the promote button and links, the badges MADE BY THE PLATFORM, FACTS OUT OF DATE and WORKED N×, and the "Ready to promote" list.

## Data and interfaces

### Migration 0041

| Table | Change |
|---|---|
| `agent_write_ups` (new) | Session, state (`running`, `done`, `nothing_written`, `stopped`, `failed`, `skipped`), reason, attempt, times, entry and version, tokens and cost |
| `kb_entry_commands` (new) | Entry, execution, and the version it was linked at |
| `kb_worked` (new) | Entry and session (unique together), version, evidence (up to 500 characters, redacted), server and group, time |
| `kb_facts` (new) | Entry, server, facts as JSON and as text, their date, last refresh |
| `kb_entries` | `promoted_from_id` (unique). For summaries: `agent_session_id` (unique), `reader_user_id` and the touched groups. A new state `platform` for what no person or agent wrote |
| `kb_versions` | Author type `platform`; an empty body is allowed for it |
| `agent_sessions` | `summary_state`: `due`, `written` or `none`. Sessions already ended become `none` |
| `server_checks` | The kind `system` |

### Grants

| Role | New |
|---|---|
| Worker | `agent_write_ups` read and write; `tool_calls.risk_class` and `finished_at` |
| Gateway | `kb_entry_commands` and `kb_worked` SELECT, INSERT; `kb_facts` SELECT; of `executions`, only its IDs, server, exit status, error and times, never a command or output; the write-up's session and state |
| Relay | The write-up's session and state |
| Backend | `kb_facts` read and write; `agent_write_ups`, `kb_worked` and `kb_entry_commands` SELECT; `agent_sessions.summary_state` UPDATE |

### Gateway

- Session tokens get a **purpose**. An agent's token works as today. A *platform* token allows only `recall`. A *write-up* token allows only `kb_search`, `kb_read`, `kb_write` and `resolution_worked`, and works on an ended session only while its write-up runs.
- `resolution_worked(entry_id, evidence)` is refused with `not_received`, `no_successful_change` or `not_a_resolution`. For a resolution the session followed, the change must come after it was received.
- During a write-up, a second new resolution in the same group is refused with `resolution_exists` and the first one's ID.
- `kb_read` and `kb_search` answer a profile's facts with their date, and the author type.

### Routes

- `GET /api/kb/entries/{id}` adds `worked`, `commands`, `facts`, `promoted_from`, `promoted_to` and the session of a summary. A command has an audit link only for a reader who may see that event.
- `GET /api/kb/entries` adds `worked_count` and `facts_out_of_date`.
- `GET /api/kb/review` adds `ready_to_promote`.
- `POST /api/kb/entries` accepts `promoted_from`. Refusals: `not_ready_to_promote`, `already_promoted`, `not_a_resolution`.
- `GET /api/agent-sessions/{id}` and the session socket add `write_ups`. Given entries come without their text.

### Audit

New events: `agent_session.write_up_ended`, `kb_entry.worked` and `kb_entry.facts_changed`. Creating a profile or a summary is recorded as `kb_entry.created` by the platform. No event holds an entry's text or the evidence.

## Error handling and edge cases

- **No model to ask** (budget used up, profile deleted, person disabled): the write-up is recorded as skipped with its reason. The summary is still made.
- **A failed write-up** is tried once more after 10 minutes, then stays failed. The chat shows it.
- **The person may not write in the group**, for example an Auditor: the write is refused as today, and nothing is stored.
- **A session that changed servers of two groups** gets one resolution per group, each linked to its own commands.
- **A resolution deleted by an Admin** takes its links and worked records with it. The audit log is untouched.
- **A deleted profile** comes back empty at the next refresh. **A server moved to another group** gets a new profile there, and the old notes stay in the old group.
- **A deleted summary** is not made again.
- **The vault door doesn't answer:** summaries and changed facts wait for the next pass, and nothing unredacted is stored.
- **Facts are server output.** They are drawn as plain text and given to agents as data.
- **Servers that aren't monitored**, Windows included, get no profile by themselves.
- **Several backend processes:** each loop takes a database lock, so one works at a time.

## Testing

Tests come first in each step.

- **Pure units:** server names in a message, the floor for weak matches, cutting, the summary's layout, building facts.
- **Recall:** the web-01 fix is given for web-02. Hidden and closed groups never appear. Nothing is given for "hello". An unreviewed entry is marked.
- **Write-up:** quiet, ended, stopped by a new message, retried, skipped, updated after a second change. Both drivers.
- **Links and worked:** commands come from the database only. Each refusal of `resolution_worked` is covered, and one session never counts twice.
- **Summaries:** every way a session can end. Each role as a reader in the list, the entry, its versions and `kb_search`.
- **Facts:** refresh, unchanged facts, out of date, empty notes in the passage loop, a moved server.
- **Promotion:** rights, refusals, two Admins at once.
- **Security suites:** grants, route and audit coverage, token purposes (no proposal with a write-up token, no `recall` with an agent's), and canaries in summaries, facts, evidence and given entries.
- **Migration** down and up. **Frontend** tests for each new part.
- **Done when, in the stack:** the staged disk fault runs twice against the model stub, with the first session ended in between. The stub takes the short way only when the first resolution is in its prompt. The second run must be solved with fewer proposals and fewer model calls, and the record shows both runs with their seconds. An ACP session is checked to call `kb_search` first and to write its resolution.

The tests switch the two backend loops off and call them directly, as with the existing sweepers. `AGENTS.md` and `README.md` are updated.

## Risks

| Risk | What would show it |
|---|---|
| The stub proves the path, not that a real model gets faster | Before release, run the staged fault twice by hand on the dev stack with a real model |
| A wrong or planted resolution is given to many sessions | Proposals rejected in sessions given the same entry; the review queue |
| The floor is too strict or too loose for some embedding models | Sessions given nothing although a resolution exists, or given unrelated ones |
| Summaries crowd out resolutions in `kb_search` | Agents opening many summaries. Agents can already filter by type |
| Summary text goes to the embedding model's provider, as other entries do | The API base on the Settings page names where it goes |
| Agents report "worked" too easily | Runbooks promoted from faults that keep coming back |
| ACP agents ignore the rule to search first | Their transcripts show no `kb_search` before the first proposal |
| Write-ups cost more than expected | Their tokens, shown per write-up and in the session's total |

## Deferred

| What | What would reopen it |
|---|---|
| Turning a runbook into a playbook | Phase 7 |
| Removing one wrong "worked" record | An Admin finds a wrong claim that blocks a decision |
| A history of a server's facts | Someone asks what ran on a server months ago |
| Settings for the 10 minutes, 3 resolutions, 6 hours and 3 days | A team for which a number is wrong |
| Meaning search over facts | Agents fail to find servers by what they run |
| Giving runbooks before a task | Promoted runbooks that agents don't find by themselves |
| Facts for Windows servers | Windows servers get monitored |

## Out of scope

- Playbooks, scheduled jobs and reports.
- Entries in the global search box (Meilisearch).
- Agents promoting, verifying or deleting entries, or writing platform entries.
- Any change to approvals: every server action still waits for a person, whatever a resolution says.
- Summaries or write-ups for sessions that ended before the upgrade.
