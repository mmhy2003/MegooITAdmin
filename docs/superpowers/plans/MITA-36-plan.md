# MITA-36 plan: Sessions workspace with split view and log tabs

## Goal

On the Sessions page an admin keeps a terminal, a desktop and a log stream open at once and sees up to three of them side by side; log streams become workspace tabs, opened from one Connect menu on the server page, a + on the tab strip, and "Open in Sessions" on the Logs page and a server's Logs tab.

## Architecture

The workspace store (`lib/terminal/store.ts`) gains a layout (`shownIds`, `activeId` = focused pane, `sizes`) and a third tab kind, `LogTab` (`lib/logs/tab.ts`), which owns a `LogFeed` (`lib/logs/feed.ts`): the socket, store, container cache and container swap that `LogViewer` keeps in effects today, moved outside React so a log tab keeps following off-screen. The Sessions page draws the shown tabs through a small `SplitPanes` component with draggable dividers; `ConnectMenu` serves the server page's Connect ▾ and the strip's +. Frontend only: no backend, endpoint or message changes.

## Conventions (every step)

- Work in `frontend/`. Focused tests: `cd frontend && npx vitest run <paths>`; then `npx tsc --noEmit` and `npx eslint <changed files>`.
- Lines at most 120 columns; comments and docstrings follow the surrounding style (a short JSDoc per exported item). No Prettier.
- Tests first: write them, run them and see them fail, implement, run them again until green.
- Commits: conventional commits, a body that says why, ending with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. Never commit `.megoocolab/` or plan files. One step = one commit.
- Test helpers that exist: `@/__tests__/helpers/fake-websocket` (`installFakeWebSocket`, `FakeWebSocket.instances`, `.open()`, `.receive()`, `.sent`), `@/__tests__/helpers/stub-guacamole`, `@/lib/terminal/__tests__/stub-terminal`, `@/__tests__/helpers/element-size` (`mockElementSize(width, height)`), `@/__tests__/helpers/match-media` (`mockMatchMedia({ width })`), `server(...)` fixture in `@/components/dashboard/__tests__/fixtures`. Log tests stub `requestAnimationFrame` to call back at once and mock `@/lib/api` and `@/lib/auth/navigate` as `components/logs/__tests__/log-viewer.test.tsx` does.

## File map

| File | Change | Responsibility |
|---|---|---|
| `src/lib/logs/feed.ts` | new | `LogFeed`: `LogStore` + `LogSocket` + container-list cache + container swap + Reconnect, outside React |
| `src/lib/logs/__tests__/feed.test.ts` | new | Feed tests |
| `src/components/logs/log-viewer.tsx` | modify | Uses a `LogFeed`; optional `feed` prop; container-query grid |
| `src/components/logs/__tests__/log-viewer.test.tsx` | modify | Given-feed cases |
| `src/lib/logs/tab.ts` | new | `LogTab`, `LogTabSnapshot`, `LogTabStatus`, `statusOf`, `logTabTitle`, `LOG_TABS_FULL_TEXT` |
| `src/lib/logs/__tests__/tab.test.ts` | new | Tab tests |
| `src/lib/terminal/store.ts` | modify | Layout (`shownIds`, `sizes`, `toggleShown`, `focus`, `resize`, `beside`), log tabs (`openLogs`, `setLogView`, `logTab`, `active`, `MAX_LOG_TABS`) |
| `src/lib/terminal/__tests__/store.test.ts` | modify | Layout and log-tab cases |
| `src/components/sessions/log-tab-pane.tsx` | new | A log tab's pane: `LogViewer` with the tab's feed, "Open in Logs" |
| `src/components/sessions/split-panes.tsx` | new | Columns with `role="separator"` dividers, drag and arrow keys, 240 px minimum; `moveDivider` |
| `src/components/sessions/__tests__/split-panes.test.tsx`, `log-tab-pane.test.tsx`, `connect-menu.test.tsx` | new | Tests |
| `src/components/sessions/connect-menu.tsx` | new | Connect ▾ / + menu: Terminal, Desktop, Logs; opens the dialogs |
| `src/hooks/use-wide.ts`, `src/hooks/__tests__/use-wide.test.ts` | new | `useIsWide()`: window at least 1024 px |
| `src/components/terminal/terminal-pane.tsx`, `src/components/desktop/desktop-pane.tsx` (+ tests) | modify | `focused` prop: take the keyboard only when focused; terminal Disconnect via `store.terminal(id)` |
| `src/components/terminal/sessions-page.tsx` (+ test) | modify | Tab strip with ⧉ and +, split panes, log tabs, activity, narrow layout, empty state |
| `src/lib/servers.ts` (+ `src/lib/__tests__/servers.test.ts`) | modify | `connectOptions(server)` |
| `src/components/terminal/connect-dialog.tsx`, `src/components/desktop/desktop-connect-dialog.tsx` (+ tests) | modify | `beside?: boolean` passed to the store |
| `src/components/servers/server-page.tsx` (+ test) | modify | One Connect ▾ menu instead of two buttons |
| `src/components/logs/server-logs-tab.tsx`, `src/components/logs/logs-page.tsx` (+ tests) | modify | "Open in Sessions" |

## Shared contracts

```ts
// src/lib/logs/feed.ts
export type LogFeedOptions = {
  /** Told when sources were changed by a container swap, before they are subscribed to. */
  onSwapped?: (sources: LogSource[]) => void;
  frame?: (cb: () => void) => void; // passed to LogStore
  now?: () => number;               // passed to LogStore and LogSocket
};
export class LogFeed {
  readonly store: LogStore;
  constructor(options?: LogFeedOptions);
  connect(): void;           // opens a LogSocket (no-op when connected) and applies the remembered sources again
  disconnect(): void;        // closes the socket, store.setSources([]) (drops retry timers); remembers the sources
  dispose(): void;           // disconnect() + store.dispose(); final
  setSources(sources: LogSource[]): void; // no-op when the encoded keys equal the remembered ones
  sources(): LogSource[];
  reconnect(id: string): void; // the viewer's reconnect(): container sources re-read their list and may swap
  active(): void;            // socket?.active()
}

// src/lib/logs/tab.ts
export type LogTabStatus = "empty" | "connecting" | "live" | "paused" | "ended";
export type LogTabSnapshot = { kind: "logs"; id: string; view: ViewState; status: LogTabStatus };
export const LOG_TABS_FULL_TEXT = "Five log tabs are open already. Close one first.";
export function statusOf(snapshot: StoreSnapshot, sourceCount: number): LogTabStatus;
export function logTabTitle(view: ViewState, servers: Server[]): { server: string; source: string; serverId: string | null };
export class LogTab {
  readonly id: string;
  readonly feed: LogFeed;
  constructor(id: string, view: ViewState, options: { onChange: () => void; feed?: LogFeedOptions });
  snapshot(): LogTabSnapshot; // same object until view or status changes
  setView(view: ViewState): void;
  dispose(): void;
}

// src/lib/terminal/store.ts
export const MAX_TERMINALS = 10;
export const MAX_LOG_TABS = 5;
export type TabSession = TerminalSession | DesktopSession | LogTab;
export type TabSnapshot = SessionSnapshot | DesktopSnapshot | LogTabSnapshot;
export type TerminalStoreSnapshot = {
  version: number; sessions: TabSnapshot[]; activeId: string | null; shownIds: string[]; sizes: number[];
};
export type OpenOptions = { beside?: boolean };
open(info: TerminalInfo, options?: OpenOptions): Promise<OpenResult>;
openDesktop(info: DesktopInfo, size: DesktopSize, options?: OpenOptions): Promise<OpenResult>;
openLogs(view: ViewState, options?: OpenOptions): OpenResult; // detail "too_many_log_tabs"
select(id): void; toggleShown(id): boolean; focus(id): void; resize(sizes: number[]): void;
setLogView(id: string, view: ViewState): void; logTab(id): LogTab | undefined; active(): void;

// src/lib/servers.ts
export type DesktopOption = "ready" | "no_account" | "not_pinned";
export type ConnectOptions = { terminal: boolean; desktop: DesktopOption | null; logs: boolean };
export function connectOptions(server: Server): ConnectOptions;

// src/components/sessions/split-panes.tsx
export const MIN_PANE_PX = 240;
export const KEY_STEP = 0.05;
export function moveDivider(sizes: number[], index: number, delta: number, min: number): number[];
export function SplitPanes(props: {
  panes: { id: string; node: ReactNode }[]; sizes: number[]; onResize: (sizes: number[]) => void;
}): JSX.Element;

// src/components/sessions/connect-menu.tsx
export function ConnectMenu(props: {
  server: Server | null;    // null: only "Another server…" (plus variant)
  variant: "connect" | "plus";
  onOpenChange?: (open: boolean) => void; // the page re-reads /servers when + opens
  onDialogChange?: (open: boolean) => void; // the server page pauses its refresh while a dialog is open
}): JSX.Element | null;
```

## Steps

### 1. LogFeed: the log viewer's socket and store outside React

**Files:** create `src/lib/logs/feed.ts`, `src/lib/logs/__tests__/feed.test.ts`.

Move (copy now; the viewer switches in step 2) the logic of `LogViewer`'s effects (`components/logs/log-viewer.tsx` lines 45–124 and `reconnect` at 181–200) into `LogFeed` (contract above).

- Fields: `store` (`new LogStore({ onWanted: (s) => this.#socket?.subscribe(s.map(wire)), frame, now })`), `#socket: LogSocket | null`, `#sources: LogSource[]`, `#key: string` (`sources.map(encodeSource).join(" ")`), `#generation: number`, `#listings: Map<string, Promise<Container[] | null>>`.
- `connect()`: when `#socket` is null, `new LogSocket({ onMessage: m => store.handle(m), onStatus: s => store.socketStatus(s), onOpen: () => store.socketOpened(), now })`, `socket.subscribe(store.wanted().map(wire))`, then `#apply(#sources)`.
- `disconnect()`: `#generation++`, close the socket, `#socket = null`, `store.setSources([])`.
- `setSources(sources)`: when `keyOf(sources) === #key` return; else `#sources = sources; #key = ...; if connected #apply(sources)`.
- `#apply(sources)`: `const gen = ++#generation`; no container sources → `store.setSources(sources)`; else read lists as the viewer's `containersOf` does (`apiFetch<Container[]>(`/servers/${id}/containers`).catch(() => null)`, cached unless an asked ID is missing), and when they arrive and `gen === #generation`: `swapContainers`; if changed, set `#sources`/`#key` to the swapped sources **first**, then `onSwapped?.(swapped.sources)`, then `store.setSources(swapped.sources)`.
- `reconnect(id)`: the viewer's `reconnect` with `#sources` as "now"; on a swap, replace that source in `#sources`, update `#key`, call `onSwapped` with the new list, then `store.setSources`.

**Tests first** (`feed.test.ts`, setup as `log-viewer.test.tsx`: fake timers, rAF stub, `installFakeWebSocket`, `vi.mock("@/lib/api")`, `vi.mock("@/lib/auth/navigate")`):
- `connects on connect() and subscribes to the journal sources` (one socket, a `subscribe` frame with `wire(JOURNAL)`).
- `opens no socket before connect()` and `setSources with the same sources sends nothing again`.
- `disconnect closes the socket; connect again opens a new one and subscribes to the same sources`.
- `swaps a recreated container found by its name, tells onSwapped before subscribing` (list lacks the ID, has the name with a new ID).
- `ignores a container list that arrives after disconnect`.
- `reconnect re-reads the list and swaps a gone container`; `reconnect of an ended journal reopens it` (`store.snapshot()` entry back to `opening`).
- `active() sends one active frame per minute while open`.

Run `npx vitest run src/lib/logs/__tests__/feed.test.ts` (fails: no module), implement, run again, plus `npx tsc --noEmit`, `npx eslint src/lib/logs/feed.ts src/lib/logs/__tests__/feed.test.ts`.

Commit: `feat(logs): a log feed that follows sources outside React`.

### 2. LogViewer draws a given feed, and its grid follows its container

**Files:** modify `src/components/logs/log-viewer.tsx`, `src/components/logs/__tests__/log-viewer.test.tsx`.

- New optional prop `feed?: LogFeed`. Without it: `const [own] = useState(() => new LogFeed({ onSwapped: (sources) => latest.current.onChange({ ...latest.current.state, sources }) }))`, and an effect `own.connect(); return () => own.disconnect();` (the store outlives React's strict-mode remount, as today). With it: no connect/disconnect, no onSwapped (the tab owns them).
- `const feed = props.feed ?? own`; read `feed.store` with `useSyncExternalStore`; one effect keyed on `sourcesKey`: `feed.setSources(latest.current.state.sources)`. `reconnect` → `feed.reconnect(id)`; activity handlers → `feed.active()`; Retry now / Resume → `feed.store`.
- Remove `SocketLink`, the `listings` state and the moved effects.
- Side-by-side grid: wrap in `<div className="@container">` and use `grid gap-4 @3xl:grid-cols-2 @7xl:grid-cols-3` (Tailwind v4 container queries; same breakpoints as `md`/`xl` today, measured on the container).

**Tests first:** add to `log-viewer.test.tsx`:
- `with a given feed, draws its lines and opens no socket of its own` (feed made and connected in the test; one socket only).
- `with a given feed, unmounting closes nothing` (socket still open, `feed.store` keeps its entries).
- `the side-by-side grid takes its columns from its container` (grid has `@3xl:grid-cols-2`, an ancestor has `@container`).

All existing cases must still pass unchanged. Run `npx vitest run src/components/logs/__tests__ src/lib/logs/__tests__/feed.test.ts`, `npx tsc --noEmit`, `npx eslint src/components/logs/log-viewer.tsx src/components/logs/__tests__/log-viewer.test.tsx`.

Commit: `refactor(logs): the viewer draws a log feed, its own or a given one`.

### 3. LogTab: a log stream as a workspace tab

**Files:** create `src/lib/logs/tab.ts`, `src/lib/logs/__tests__/tab.test.ts`.

- `statusOf(snapshot, sourceCount)`: `sourceCount === 0` → `empty`; `snapshot.idle` → `paused`; any entry `ended` or `denied` → `ended`; any entry `opening`/`retrying`, fewer entries than sources, or `snapshot.socket !== "live"` → `connecting`; else `live`.
- `LogTab(id, view, { onChange, feed })`: makes `new LogFeed({ ...feed, onSwapped: (sources) => { this.#view = { ...this.#view, sources }; this.#publish(); } })`, subscribes to `feed.store`, `connect()`s, `setSources(view.sources)`. The store listener recomputes `statusOf` and calls `onChange` **only when the status changed**. `setView(view)`: keep it, `feed.setSources(view.sources)`, recompute status, publish. `dispose()`: unsubscribe, `feed.dispose()`.
- `logTabTitle(view, servers)`: distinct `server_id`s in source order: none → `{ server: "", source: "No sources", serverId: null }`; one → its name (or `"Unknown server"`), else `"2 servers"`; source: one → `sourceLabel(s)`, else `"3 sources"`; `serverId` = first source's server.
- `LOG_TABS_FULL_TEXT` as in the contract.

**Tests first:** `statusOf` table (empty, connecting before backlog, live, paused when idle, ended on a denied source, connecting while the socket reconnects); `the tab connects at once and follows its sources`; `a hundred lines do not call onChange` (count stays after `receive` of lines); `onChange once when the status turns live`; `setView with new sources subscribes to them; a settings change keeps the socket`; `a container swap changes the tab's view and calls onChange`; `dispose closes the socket`; `logTabTitle` cases (one server one source, two servers, three sources, no sources, unknown server).

Run `npx vitest run src/lib/logs/__tests__/tab.test.ts src/lib/logs/__tests__/feed.test.ts`, tsc, eslint on the two files.

Commit: `feat(logs): a log tab with its feed, view and status`.

### 4. Workspace store: shown panes, focus and sizes

**Files:** modify `src/lib/terminal/store.ts`, `src/lib/terminal/__tests__/store.test.ts`.

Add `#shown: string[]`, `#sizes: number[]`; `activeId` becomes the focused pane (always one of the shown). Snapshot gains `shownIds` (in tab-strip order) and `sizes`. Rules:
- `select(id)`: shown `[id]`, focus `id`, sizes `[1]`.
- `toggleShown(id)` → boolean: shown and the only one → false; shown → remove; if it was focused, focus the nearest shown tab to its left in strip order, else the first shown. Not shown and 3 shown → false; else add and focus it. Sizes equal (`1/n`) whenever the set changes.
- `focus(id)`: only when shown. `resize(sizes)`: ignored unless the length equals the shown count and each is > 0; normalised to sum 1.
- `open`/`openDesktop(…, options?: { beside?: boolean })`: alone → shown `[new]`; `beside` with tabs shown → added (or replaces the focused pane when 3 are shown); focus the new. A refused or failed start restores the exact shown/focus/sizes it found (save a `Layout` before).
- `close(id)`: when shown, drop it; none left → the neighbour (`sessions[index] ?? sessions[index-1]`) shown alone; focus as in toggle. Hidden tab: layout unchanged. `reconnect`: replace the id in shown and focus.

**Tests first** (names): `opens alone: one shown, focused, full width`; `opens beside: two shown in strip order, equal sizes`; `beside with three shown replaces the focused pane`; `a refused start restores the layout`; `select shows one alone`; `toggleShown adds, focuses, and refuses a fourth`; `toggleShown takes out and focus moves to the left`; `toggleShown refuses the only shown`; `focus ignores a hidden tab`; `resize keeps sizes of the right length only`; `closing a shown pane gives its space to the others`; `closing the last shown shows the neighbour alone`; `closing a hidden tab keeps the layout`; `reconnect keeps the pane shown`.

Run `npx vitest run src/lib/terminal/__tests__/store.test.ts src/components/terminal/__tests__`, tsc, eslint on the two files.

Commit: `feat(sessions): the workspace store keeps shown panes, focus and sizes`.

### 5. Log tabs in the workspace store and on the Sessions page

**Files:** modify `src/lib/terminal/store.ts`, `store.test.ts`, `src/components/terminal/sessions-page.tsx`, `sessions-page.test.tsx`, `src/components/terminal/terminal-pane.tsx`; create `src/components/sessions/log-tab-pane.tsx`, `src/components/sessions/__tests__/log-tab-pane.test.tsx`.

- Store: types per contract. `openLogs(view, options)`: 5 log tabs open → `{ ok: false, detail: "too_many_log_tabs" }`; else `new LogTab(this.#newId(), view, { onChange: () => this.#changed() })`, placed as `open` places (step 4), `{ ok: true, id }`. `MAX_TERMINALS` counts only terminals and desktops. `setLogView`, `logTab(id)`, `active()` (calls `feed.active()` on every **shown** log tab). `reconnect` of a log tab → `{ ok: false, detail: "not_found" }`. `connectedCount` counts terminals and desktops only. `dispose`/`close` dispose log tabs.
- `terminal-pane.tsx`: Disconnect calls `store.terminal(id)?.disconnect()` (a log tab has none).
- `LogTabPane({ snapshot, servers })`: `LogViewer` with `state={snapshot.view}`, `onChange={(next) => store.setLogView(id, next)}`, `feed={store.logTab(id)!.feed}`, `extra` = "Open in Logs" link to `/logs?${queryOf(view)}` (as `ServerLogsTab`).
- Sessions page: reads `/servers` (`apiFetch<Server[]>`) once it has tabs (failure → `[]`); a log tab's strip button shows a status dot (`live` green, `connecting` amber, `ended` pink, `paused`/`empty` `bg-muted-foreground`), `logTabTitle` server and source, a `LOGS` badge; close label `Close logs of {server or source}`. The panel draws `LogTabPane` for a log tab. Empty state: "No terminals, desktops or log streams open. Open one from a server's page."

**Tests first:** store: `openLogs adds a shown log tab`, `a sixth log tab is refused`, `log tabs do not count towards ten sessions`, `connectedCount leaves log tabs out`, `active reaches shown log tabs only`, `closing a log tab closes its socket`. Page (mock `@/lib/api` returning the servers): `a log tab is titled with its server, source and LOGS`, `its pane follows its lines`, `the new empty-state text`. `log-tab-pane.test.tsx`: `edits go to the store`, `Open in Logs carries the view`.

Run `npx vitest run src/lib/terminal/__tests__/store.test.ts src/components/terminal/__tests__ src/components/sessions/__tests__`, tsc, eslint on changed files.

Commit: `feat(sessions): log streams as workspace tabs`.

### 6. SplitPanes: columns with draggable dividers

**Files:** create `src/components/sessions/split-panes.tsx`, `src/components/sessions/__tests__/split-panes.test.tsx`.

- `moveDivider(sizes, index, delta, min)`: moves `delta` (fraction) from pane `index+1` to pane `index` (negative the other way), clamped so neither falls below `min`; other panes untouched.
- `SplitPanes`: a `flex` row (`ref` on it); each pane a `div` with `style={{ flexGrow: size, flexBasis: 0, minWidth: MIN_PANE_PX }}` and `min-w-0 flex flex-col`, keyed by `pane.id`; between panes a `div role="separator" aria-orientation="vertical" tabIndex={0} aria-label="Resize panes" aria-valuenow={Math.round(share*100)} aria-valuemin={0} aria-valuemax={100}` keyed `sep-${id}`, a 6 px column with a 1 px line, `cursor-col-resize`. Drag: `onPointerDown` sets pointer capture and remembers x; `onPointerMove` → `onResize(moveDivider(sizes, i, dx / width, MIN_PANE_PX / width))` with `width = ref.current.getBoundingClientRect().width`. Keys: ArrowLeft/ArrowRight move `KEY_STEP`. One flat keyed array so adding or removing a neighbour does not remount a pane.

**Tests first:** `moveDivider` (moves, clamps at the minimum, leaves a third pane); render with `mockElementSize(800, 400)`: `three panes and two separators`, `dragging the first divider 80 px right grows the first pane by 0.1`, `stops at 240 px`, `ArrowRight on a focused separator grows the left pane by 0.05`, `adding a pane keeps the first pane's element` (same DOM node after rerender).

Run `npx vitest run src/components/sessions/__tests__/split-panes.test.tsx`, tsc, eslint on the two files.

Commit: `feat(sessions): split panes with draggable dividers`.

### 7. Wide-screen hook and keyboard only for the focused pane

**Files:** create `src/hooks/use-wide.ts`, `src/hooks/__tests__/use-wide.test.ts`; modify `terminal-pane.tsx`, `desktop-pane.tsx`, their tests, `sessions-page.tsx`.

- `useIsWide()` as `use-mobile.ts`: breakpoint 1024, query `(max-width: 1023px)`, snapshot `window.innerWidth >= 1024`, server snapshot `true`.
- `TerminalPane`/`DesktopPane` take `focused: boolean`. The attach effect no longer calls `session.focus()`; a later effect `if (focused) <session>.focus()` keyed on `[store, id, focused]`. The page passes `focused` for its one pane.

**Tests first:** `use-wide.test.ts` (true at 1280, false at 800 via `mockMatchMedia`); terminal-pane: `takes the keyboard when focused`, `does not take it when not focused`, `takes it when it becomes focused` (spy the stub terminal's `focus`); desktop-pane the same.

Run `npx vitest run src/hooks/__tests__/use-wide.test.ts src/components/terminal/__tests__ src/components/desktop/__tests__`, tsc, eslint.

Commit: `feat(sessions): a pane takes the keyboard only when focused`.

### 8. Sessions page: split view

**Files:** modify `sessions-page.tsx`, `sessions-page.test.tsx`.

Tabs: `role="tab"` id `session-tab-{id}`, `aria-selected` = shown, `aria-controls` `session-panel-{id}`; focused tab underlined in full (`border-primary`), other shown tabs `border-primary/40`. ⧉ (`Columns2`, `aria-pressed` = shown, label `Show {title} beside`; disabled with `title` "Three panes are shown already" or "The only pane shown"; hidden when narrow). Panels via `SplitPanes` (wide) or the focused pane alone (narrow): each `role="tabpanel"`, `aria-labelledby`, `border-ring` when focused; `onPointerDownCapture`/`onFocusCapture` → `store.focus(id)`. Wrapper `onPointerDownCapture`/`onKeyDownCapture`/`onWheelCapture` → `store.active()`.

Tests: see markdown step 8.

Commit: `feat(sessions): terminals, desktops and logs side by side`.

### 9. Connect menu on the server page

**Files:** see markdown step 9.

Commit: `feat(servers): one Connect menu for terminal, desktop and logs`.

### 10. + on the tab strip

Commit: `feat(sessions): + opens a terminal, desktop or log beside`.

### 11. Open in Sessions from the Logs page and a server's Logs tab

Commit: `feat(logs): open a log stream in Sessions`.

(Steps 8–11 are written out in full in the `steps` array details; the markdown repeats their essentials below.)

### Step 8 tests
`three panes side by side` (terminal, desktop, journal; three tabpanels); `⧉ adds beside and its pressed state`; `⧉ disabled when three are shown and on the only shown`; `a click on a tab shows it alone`; `pointer down in a pane focuses it` (cyan border moves; keyboard goes to it); `typing in the terminal sends active on a shown log tab, not on a hidden one` (inspect `sent` of each log socket); `dragging a divider resizes` (`store.snapshot().sizes`); `below 1024 px only the focused pane and no ⧉`; existing cases adapted to the new ids.

### Step 9 details
`connectOptions(server)`: `terminal = can_connect && host_key_state === "pinned" && terminal_accounts.length > 0`; `desktop = !can_connect_desktop ? null : desktop_account_count === 0 ? "no_account" : desktop_protocol === "rdp" && host_key_state !== "pinned" ? "not_pinned" : "ready"`; `logs = os === "linux" && can_view_logs`. `ConnectMenu` (variant `connect`): `DropdownMenu` with trigger Button "Connect" + `ChevronDown`; items Terminal (`SquareTerminal`), Desktop (`Monitor`, disabled with a muted line "Needs a desktop account" / "Needs a pinned certificate"), Logs (`ScrollText`); none → renders null. Terminal → `ConnectDialog`, Desktop → `DesktopConnectDialog`, Logs → `SourceDialog` (`servers=[server]`, `serverId`, `current=[]`) whose `onAdd` → `store.openLogs({ sources: added, settings: DEFAULT_SETTINGS }, { beside })`, then `router.push("/sessions")`; refused → `<p role="alert">` with `LOG_TABS_FULL_TEXT`. `beside = variant === "plus"`. `ConnectDialog` and `DesktopConnectDialog` gain `beside?: boolean` passed as `{ beside }`. Server page: replace the two buttons and two dialogs with `<ConnectMenu server={server} variant="connect" onDialogChange={setConnecting} />`; `useRefresh` pauses on `connecting`; drop `connectingDesktop`, `desktopReady`, `connectable`.

### Step 10 details
At the end of the strip: `<ConnectMenu variant="plus" server={focusedServer} onOpenChange={(open) => open && reread()} />`. Trigger: icon button `Plus`, `aria-label="Open beside"`. Menu label "On {server.name}"; items as step 9; last item "Another server…" (link to `/servers`). `focusedServer`: the focused pane's server id (terminal/desktop `info.serverId`, log tab `logTabTitle(...).serverId`) looked up in the page's `/servers` list; not found → only "Another server…".

### Step 11 details
`ServerLogsTab` and `LogsPage`: a Button "Open in Sessions" (`Columns2`) in `extra` beside "Open in Logs" / the Views menu; disabled while `state.sources.length === 0`; click → `store.openLogs(state)`; ok → `router.push("/sessions")`; refused → `Alert` with `LOG_TABS_FULL_TEXT`.

## Final verification

From `frontend/`:

- `npx tsc --noEmit`
- `npx eslint src`
- `npm test` (Vitest runs the files in parallel by default; ~1.4k tests)
- `npm run build`
- `megoocolab-runner services run web -- npm run test:image`

Backend suites are not touched. By hand (the task's "done when"): on a Linux server with a VNC account, open a terminal from Connect ▾, then a desktop and a journal log from + on the strip, and keep the three side by side; drag a divider; type in the terminal while the log keeps following.
