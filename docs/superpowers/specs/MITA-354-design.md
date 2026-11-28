# MITA-354 design: pick journal units and log files from a list

## Goal

In the log viewer's **Add source** dialog, the Unit field lists the server's systemd services and the Path field lists the files on the server that match the group's log file patterns. Both lists are searchable, so nobody has to know the names. Typing a name that is not listed still works, under the same rules as today.

Mockup **v1** is the picture of the dialog and its states.

## Decisions

| Decision | Chosen | Why, and what was rejected |
|---|---|---|
| Where the lists come from | **Live for both, by the logs worker** (your answer) | The API asks the worker over Valkey when the dialog needs a list, and the worker runs one short read-only listing on the server. One mechanism, always fresh, no migration, nothing stored. Rejected: units from the collector with files live (two mechanisms, a new table), and both from the collector (files minutes old, a listing on every server whether watched or not, the collector reading the allowlist). |
| How picking works | **One at a time, as in mockup v1** (your answer) | A click on a row fills the field, and Add adds that one source. Rejected: ticking several files, ticking several units and files. |
| Layout | **Mockup v1** (your answer) | The list sits under the field, as the container picker's list does in the same dialog. |

Decisions I made (say so if you want one changed):

1. **Services only.** The unit list is `systemctl list-units --type=service --all`, the command the collector's services check already runs. Timers, sockets and the other unit types are typed, as today. A list of every type holds hundreds of device and mount units.
2. **Units that are not found are left out.** A unit that others only refer to (`load` is `not-found`) is not offered.
3. **Only files the account can read are listed.** A file that matches a pattern but that `megoo` cannot read would end with `not_readable` when followed, so the list leaves it out. A file whose name starts with a dot is not listed (the shell's `*` skips it) but can be typed.
4. **Two reads, one per list.** Units load when Journal shows for a chosen server, files when File shows. A slow file listing never holds back the units.
5. **A listing needs View logs** in the server's group, the right that following needs. It records no audit event when it succeeds, like the other reads (containers, checks, patterns). A refusal records `access.denied`, as every guarded route does.
6. **A failed listing answers 200 with its reason.** The dialog then shows the reason in words and the person types. Only access answers with an error status.
7. **Caps**: 1,000 units and 500 files, by name. When a list is cut, the dialog says so and the person types the missing name.
8. **The worker keeps a good answer for 15 seconds** and shares one listing between people who ask at the same moment, so a reopened dialog does not sign in again each time.
9. **The chips of patterns without a wildcard** (offered while typing today) show only when the file list could not be read. When it was read, the list replaces them.

## Architecture

**The round trip**

1. The dialog calls `GET /api/servers/{id}/log-units` or `/log-files`.
2. The route checks View logs, subscribes to a channel of its own (`logs:listing:<request id>`), waits for Valkey's confirmation, and publishes a `list` request on `logs:requests`. No receiver: `worker_unavailable` at once.
3. The worker's hub reads the request and hands it to the new `Lister`, which works in a task of its own. Open requests are still handled one at a time and never wait for a listing.
4. The `Lister` reads the server again in the database, as the hub does for an open (anything on the core network can publish on Valkey). For files it reads the group's patterns there too: the request carries no pattern and no text of a person.
5. It runs the listing on the server's shared connection (`Links.use`): on the open one when someone follows that server, otherwise it signs in and closes afterwards.
6. It parses and bounds the output, and publishes `listed` or `list_failed` on the request's channel.
7. The route validates the answer again (each unit against `UNIT`, each path against `check_path` and the patterns the route read itself) and answers the browser.

**Backend files**

| File | Change |
|---|---|
| `app/ssh/client.py` | `run_command(conn, argv, *, timeout, max_output) -> ScriptResult`: a bounded sibling of `follow`. Every argument is `shlex.quote`'d and passes `follow`'s argument rule (printable, at most 4,096 characters), at most 64 arguments. Error output is discarded. Timeout and output cap as `run_script`. `client.py` stays the only module that imports asyncssh. |
| `app/logs/listing.py` (new, pure) | The two commands, the parsers and the caps. See below. |
| `app/logs/protocol.py` | `ListRequest`, `Listed`, `ListFailed`, `listing_channel(request_id)`, and the adapter of what arrives on `logs:requests` (open or list). |
| `app/logs/worker/lister.py` (new) | `Lister`: the database check, single flight per (server, what, patterns), the 15-second cache, at most 4 listings at once, the answer. |
| `app/logs/worker/hub.py` | `_listen` reads both request types and passes a `list` to the `Lister`. `stop` cancels its listings. |
| `app/logs/listing_router.py` (new) | The two routes and the round trip with the worker. `app/main.py` includes it. |
| `app/logs/schemas.py` | `UnitsOut`, `FilesOut`. |
| `docs/server-setup.md`, `README.md` | "What the logs worker runs" gets the two listings; the Live logs part says the dialog lists units and files. |

No migration, no new grant: `megooitadmin_logs` already reads servers and the allowlist.

**The commands** (`app/logs/listing.py`)

- Units: `timeout 10 systemctl list-units --type=service --all --plain --no-legend --no-pager`. It takes no argument from anyone.
- Files: `timeout 10 sh -c <FILES_SCRIPT> megoo-files <pattern>…`. The script sets `LC_ALL=C` and an empty `IFS`, expands each pattern with the shell's own globbing, and prints each match that is a regular file the account can read, one per line. `files_argv(patterns)` passes every pattern through `check_pattern` first and raises on one that fails. A pattern holds only `A-Za-z0-9._/@%+=:,-`, `*` and `?`, so it cannot hold a space, a quote, a bracket or a backslash, and the shell reads nothing in it but the two wildcards.
- `timeout` on the server bounds both, because closing a channel does not stop a command.

**The parsers**

- `parse_units(output)`: per line unit, load, active, sub, description. Kept: a name that ends with `.service` and passes `UNIT` of `sources.py`, whose load is not `not-found`. The description goes through the collector's `clean` (at most 255 characters, no control character; otherwise empty). `state` is `failed` when active is `failed`, `running` when sub is `running`, else the active word when it is one of `active`, `inactive`, `activating`, `deactivating`, `reloading`, else `unknown`. Sorted by name, the first 1,000, with `truncated`.
- `parse_files(output, patterns)`: kept: a line that passes `check_path` and `matches` one of the patterns. A file name with a space or a line break therefore never leaves the worker. Without duplicates, sorted, the first 500, with `truncated`. Output is read up to 256 kB; more sets `truncated`.

**Frontend files**

| File | Change |
|---|---|
| `lib/logs/listing.ts` (new) | The types, `readUnits(serverId)`, `readFiles(serverId)`, and `narrow(items, query)`: a search without regard to case, names that start with the query first, then by name. |
| `components/logs/pick-list.tsx` (new) | The list under a field, shared by both pickers: a `listbox` tied to the field as a `combobox` (`aria-controls`, `aria-activedescendant`), Up and Down move, Enter picks, the matched text is highlighted. It draws at most 200 rows and says when more match. |
| `components/logs/unit-picker.tsx` (new) | The Unit field with its list: name, description, state badge. |
| `components/logs/file-picker.tsx` (new) | `FilePicker` moves here from `source-dialog.tsx` and gets the list. The patterns and "Manage patterns" stay below it. |
| `components/logs/source-dialog.tsx` | Uses the two pickers. The form, the checks, the limits and the container picker do not change. |
| `lib/auth/messages.ts` | Words for the listing reasons that have none yet. |

**How the dialog behaves**

- The list loads when its kind shows for a chosen server, and again when the server changes. An answer for a server that is no longer chosen is dropped.
- While it loads: "Reading the units of web-01…". The field works meanwhile.
- Typing narrows the list. For a unit, the search also reads the description. A click or Enter on a row fills the field; the row that equals the field is marked.
- A file the view already holds shows "In the view" and cannot be picked. Units are never disabled: priority and "This boot only" make another source.
- Under the list: "5 of 142 services", or "…of the first 1,000. web-01 has more: type the name of one that is not listed."
- A listing that failed: the reason in words, then "You can still type a unit name." (or "a path.").
- After "Manage patterns" closes, the patterns and the files are read again.
- A group without patterns: "This group has no patterns yet.", as today, and no command runs on the server.
- Add keeps its rules: a typed unit must pass `checkUnit`, a typed path `checkPath` and the group's patterns, and the socket and the worker check both again at open.

## Data and interfaces

### Routes

Both: `require_grant(Permission.VIEW_LOGS, group=group_of_server)`. A server the person does not see: 404. No View logs: 403. A server that is not Linux: 409 `not_an_ssh_server`.

| Route | 200 body |
|---|---|
| `GET /api/servers/{server_id}/log-units` | `{"status", "units": [{"unit", "description", "state"}], "truncated"}` |
| `GET /api/servers/{server_id}/log-files` | `{"status", "files": ["/var/log/nginx/access.log", …], "truncated"}` |

`status` is `ok`, or why there is no list: `host_key_not_pinned`, `host_key_changed`, `unreachable`, `key_refused`, `ssh_error`, `timeout`, `not_available` (no `systemctl`, or no `timeout`), `failed` (the command ended with an error, or its output could not be read), `worker_unavailable`. Without `ok` the list is empty.

### Valkey messages

| Message | Channel | Fields |
|---|---|---|
| `ListRequest` | `logs:requests` | `type: "list"`, `request_id` (32 hex), `server_id`, `what`: `units` or `files` |
| `Listed` | `logs:listing:<request_id>` | `type: "listed"`, `request_id`, `what`, `units` or `files`, `truncated` |
| `ListFailed` | `logs:listing:<request_id>` | `type: "list_failed"`, `request_id`, `reason` |

The socket's messages do not change. A worker of the version before this one skips a `list` request as a bad request; the route then answers `worker_unavailable`.

### Times and limits

Module constants that tests patch: the command's `timeout 10` on the server; a whole listing, sign-in included, at most 20 s in the worker (`timeout`); the route waits 25 s for the answer (`worker_unavailable`); the cache 15 s; 4 listings at once; 1,000 units, 500 files, 256 kB of output.

## Error handling and edge cases

- **No worker, or Valkey down**: `worker_unavailable`. The dialog still adds typed names.
- **The server cannot be reached, refuses the key, or presents another host key**: the reason of the sign-in. A changed host key flags the server through `open_connection`, as it does for a stream.
- **A server without systemd**: `not_available` for units. Files still list.
- **A huge directory**: the output cap or the 10 seconds cut the listing: `truncated`, or `timeout`.
- **A hostile file name** (a space, a quote, a line break, `..`): dropped by `parse_files`. What the route passes on was checked twice against the path rule and the patterns.
- **A forged answer on Valkey**: the route keeps only units that pass `UNIT` and paths that match the group's patterns it read itself, so a forged answer cannot offer a path outside the allowlist. A path is checked again when it is opened.
- **A pattern added or removed while a listing is cached**: the cache key holds the patterns, so the next read lists again.
- **A file that appears or goes after the listing**: the list is at most 15 seconds old. Following a file that is gone ends with `not_readable`, as today.
- **Many people open the dialog at once**: one listing per server and list at a time, 4 at once in all, and the sign-in limit of `Links`.
- **A person leaves the dialog while it loads**: the route goes on to its answer or its timeout, and the answer is dropped in the browser.
- **The worker stops**: its listings are cancelled, and the routes waiting answer `worker_unavailable`.

## Testing

Tests first.

- **`listing.py`**: `parse_units` on the `systemctl_list-units` fixture; a not-found unit, a name that fails `UNIT`, a description with a control character, the states, the cap and `truncated`. `parse_files`: a path that fails `check_path`, one that matches no pattern, duplicates, order, the cap, cut output. `files_argv` refuses a pattern that fails `check_pattern`.
- **`client.run_command`** on the fake server: an argument with a space, a quote or a wildcard arrives as one word; the timeout; the output cap; an argv that breaks the rule raises.
- **The file script** on the fake server, with real files: it lists only readable regular files that match; a directory, an unreadable file and a name with a space; a pattern with no match prints nothing.
- **`Lister`** (`test_log_lister.py`): the answer arrives on the request's channel; an unknown server, a non-Linux one, an unpinned and a changed host key; files use the patterns of the database, and a group without patterns answers without a connection; two requests at once make one run; a second request within 15 seconds makes none, a changed pattern makes one; each SSH failure gives its reason; exit 127 gives `not_available`; an open request is answered while a listing runs; `stop` cancels.
- **Hub and protocol**: `_listen` takes both request types and skips a bad one; the new messages encode and validate.
- **Routes** (`test_log_listing_api.py`): 404, 403 with `access.denied`, 409; an `ok` answer passes through; an answer with a path outside the patterns or a bad unit name loses those entries; no receiver gives `worker_unavailable` at once; no answer gives it after the wait; the permission-coverage suite knows both routes with `view_logs`.
- **Frontend**: `narrow`; `PickList` (pointer, Up, Down, Enter, the highlight, the 200-row limit); the unit picker and the file picker in each state (reading, read, cut, each failure, no match); a click fills the field; a held file is disabled; the files are read again after "Manage patterns"; a late answer for another server is dropped; a typed name that is not listed is still added; the existing source dialog tests stay green.
- **Stack**: through Caddy, with the fake server, `/log-units` lists the fixture's services and `/log-files` a file that matches a pattern of the group.
- All gates: backend `pytest`, `-m docker`, `-m stack`, `make test-security`, frontend `tsc`, ESLint, `npm test`, the image test.

## Out of scope

- Ticking several units or files at once.
- Unit types other than services in the list.
- File sizes, dates or a preview in the list.
- A Refresh button: reopening the dialog reads again.
- Storing the lists, or listing from the collector.
- Any change to the container picker, the socket's messages, the allowlist rules or the checks of `sources.py`.
- Podman and the Windows Event Log.
