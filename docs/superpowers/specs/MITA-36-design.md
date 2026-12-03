# MITA-36 design: Sessions workspace with split view and log tabs

## Goal

On the Sessions page an admin keeps a terminal, a desktop and a log stream open at the same time and sees up to three of them side by side. Log streams become tabs of the workspace, and one Connect menu on the server page (and a + on the tab strip) opens any of the three.

## What exists today

- The Sessions page (`components/terminal/sessions-page.tsx`) shows terminals and desktops as tabs of one store (`lib/terminal/store.ts`, held in `AppShell` by `TerminalProvider`), **one at a time**.
- Log streams exist only in `LogViewer` (Logs page and a server's Logs tab). The viewer owns its socket and store, and they close when it leaves the screen.
- The server page has two buttons: Connect (terminal) and Connect desktop.

The work is frontend only. The backend, its sockets, limits and audit events do not change.

## Decisions

| Decision | Chosen | Why, and what was rejected |
|---|---|---|
| Side by side | **Split view** (your choice A): one flat tab strip; a click on a tab shows it alone; the ⧉ button of a tab puts it beside the ones shown or takes it out; at most 3 panes, in tab-strip order, with draggable dividers | Rejected: one workspace per server (two servers can't be compared, many sessions get cramped) and a Tabs/Tiles switch (no control over what is shown) |
| Hidden log tab | **Keeps following** while the tab is open, also on another page, like a terminal (your answer). The backend's 30-minute idle rule still pauses it | Rejected: follow only while shown |
| Server page | **One Connect button with a menu**: Terminal, Desktop, Logs (your answer) | Rejected: a third button |
| Other entry points | **+ on the tab strip**, **Open in Sessions** on a server's Logs tab and on the Logs page (all three, your answer) | |
| New log tab from the menu | Starts with the **existing source picker** for that server (your answer) | Rejected: open the journal at once |
| Where a new tab appears | Opened from **+**: beside the shown ones (it takes the focused pane's place when three are shown). Opened anywhere else: shown alone, as today | "+" means "also, on this server"; a tab opened from another page should not quietly rearrange the split |
| Dividers | A small component of our own | Rejected: a new dependency (`react-resizable-panels`) for three columns |
| Narrow screens | Below 1024 px only the focused tab is shown and ⧉ is hidden | Columns of a third of a phone are useless |
| Limits | 10 terminals and desktops, as today (the backend's limit). Log tabs are counted apart: at most 5 | A log tab is not a remote session; each one holds one log socket of at most 16 sources |
| Names | `TerminalStore`, `TerminalProvider` and the place of `sessions-page.tsx` stay | A rename would touch dozens of files for no change in behaviour |

## Architecture

### Store: layout and a third kind of tab (`lib/terminal/store.ts`)

The store keeps, besides the tabs, which are shown and how wide:

- `shownIds`: the tabs shown, 1 to 3. Panes are drawn in tab-strip order.
- `activeId`: the focused pane (always one of `shownIds`). It is the tab the strip underlines in full, the pane with the cyan border, and the one whose terminal or desktop gets the keyboard.
- `sizes`: one fraction per shown pane; equal again whenever the set of shown tabs changes.

Operations: `select(id)` shows a tab alone; `toggleShown(id)` adds it beside (refused when three are shown) or takes it out (refused for the only one; focus moves to the first left); `focus(id)`; `resize(sizes)`; `open`, `openDesktop` and the new `openLogs` take `{ beside?: boolean }`. `close` and `reconnect` keep `shownIds` right (a closed pane's space goes to the others; when none is left, the neighbouring tab is shown alone, as today). A start that is refused restores the layout it found.

A log tab is a `LogTab` (`lib/logs/tab.ts`, new): its `ViewState` (sources and settings, the same object the Logs page keeps in its address), a `LogFeed`, and a small snapshot `{ kind: "logs", id, view, status }`. `status` (`empty`, `connecting`, `live`, `paused`, `ended`) is derived from the feed and drives the tab's dot. The tab tells the workspace store only when `view` or `status` changes, **never per line**, so a busy stream does not re-render the page.

`connectedCount()` (the sidebar badge and the "leave page?" question) keeps counting terminals and desktops only.

### Log feed: the viewer's socket and store, outside React (`lib/logs/feed.ts`, new)

`LogFeed` takes over what `LogViewer` does today in its effects: it owns the `LogStore` and the `LogSocket`, the cache of each server's container list, the swap of a recreated container found by its name, and Reconnect.

- `connect()` / `disconnect()`, `setSources(sources)`, `reconnect(id)`, `active()`, `store`, and an `onSwapped(sources)` callback.
- `LogViewer` gets an optional `feed` prop. **Without it** the viewer makes its own feed and connects and disconnects with its mount: the Logs page and the server's Logs tab behave exactly as today. **With it** (a log tab) the viewer only draws: the tab connected the feed when it was made and disconnects it when it is closed.
- The viewer's side-by-side grid follows the width of its container (container queries) instead of the window, so it stacks in a narrow pane.

### Sessions page (`components/terminal/sessions-page.tsx`)

- Tab strip: every tab has its name button (show alone), ⧉ (`aria-pressed`, disabled with a title when three are shown or when it is the only one shown) and ×. A log tab is titled with its server (or "2 servers"), its source (or "3 sources", "No sources") and a LOGS badge. The strip ends with **+**.
- Panes: `SplitPanes` (`components/sessions/split-panes.tsx`, new) lays the shown panes out as columns with a `role="separator"` between them: drag, or arrow keys while focused, minimum 240 px per pane. Each pane is a `tabpanel` labelled by its tab. A pointer press or focus inside a pane focuses it. Adding or removing a neighbour does not remount a pane.
- `TerminalPane` and `DesktopPane` are reused. One change: they take the keyboard only when their pane is the focused one (today they take it whenever they appear).
- `LogTabPane` (`components/sessions/log-tab-pane.tsx`, new) draws `LogViewer` with the tab's feed and view; changes go to `store.setLogView(id, next)`. Its extra button is "Open in Logs" (where views are saved).
- Activity: a pointer press, key or wheel anywhere in the panes counts as watching for every **shown** log tab (`feed.active()`, sent at most once a minute as today). So typing in the terminal beside a log pane keeps it live, and a hidden log tab pauses after 30 minutes and shows Resume.
- The page reads `/servers` once it has tabs: for the names of log tabs, the viewer's server list and the + menu.
- Below 1024 px (a media-query hook beside `use-mobile.ts`) only the focused pane is drawn.
- Empty state: "No terminals, desktops or log streams open. Open one from a server's page."

### Connect menu (`components/sessions/connect-menu.tsx`, new)

One component for the server page's **Connect ▾** and the strip's **+**. Given a `Server`, it lists what `connectOptions(server)` (new, in `lib/servers.ts`, holding the rules now written in `server-page.tsx`) allows:

- **Terminal**: Connect SSH, a pinned host key and a terminal account. Opens `ConnectDialog`.
- **Desktop**: listed with Connect desktop; disabled until there is an account and, for RDP, a pinned certificate. Opens `DesktopConnectDialog`.
- **Logs**: a Linux server with View logs. Opens `SourceDialog` for that server, then `store.openLogs`.

The server page drops its two buttons for it; with no entry there is no button. The + menu is titled "On web-01" for the focused pane's server (a log tab: the server of its first source), reads the servers afresh when it opens, passes `beside: true`, and ends with "Another server…" (to Servers). Both dialogs pass `beside` on to the store; they still go to `/sessions`.

### Open in Sessions

`ServerLogsTab` and `LogsPage` add an "Open in Sessions" button beside their existing extras: `store.openLogs(state)` with the sources and settings shown, then go to `/sessions`. Disabled while no source is followed.

## Data and interfaces

No endpoint, message, model or setting changes. In the frontend:

```ts
// lib/terminal/store.ts
type TabSnapshot = SessionSnapshot | DesktopSnapshot | LogTabSnapshot;
type TerminalStoreSnapshot = { version; sessions: TabSnapshot[]; activeId; shownIds: string[]; sizes: number[] };
const MAX_LOG_TABS = 5;
open(info, options?), openDesktop(info, size, options?), openLogs(view: ViewState, options?): OpenResult
toggleShown(id), focus(id), resize(sizes), setLogView(id, view), active()

// lib/logs/tab.ts
type LogTabSnapshot = { kind: "logs"; id: string; view: ViewState; status: "empty" | "connecting" | "live" | "paused" | "ended" };
```

A log tab's view lives in memory only, not in the address.

## Error handling and edge cases

- **Sixth log tab**: `openLogs` answers `too_many_log_tabs`; the place that asked shows "Five log tabs are open already. Close one first." An eleventh terminal or desktop is refused as today.
- **A log source refused, ended or retrying**: shown inside the pane by the viewer as today; the tab's dot turns pink (ended or refused), amber (connecting, retrying) or grey (paused, no sources).
- **Log socket lost**: the feed's socket reconnects by itself and subscribes again, as today.
- **Signed out**: the log socket's 4401 sends the browser to the login page, as today.
- **A server gone or hidden**: a log tab titles it "Unknown server"; the + menu then offers only "Another server…".
- **Terminal or desktop ends while shown in a split**: its own overlay (Reconnect, Close) inside its pane; the other panes are untouched.
- **Resizing**: the terminal refits and an RDP desktop takes the new size 250 ms after the divider rests (existing behaviour of both); a VNC screen is scaled.
- **Window made narrow and wide again**: the split is kept in the store and comes back.
- **Reload**: terminals and desktops end, as today (the browser asks first); log tabs are gone too and nothing is asked for them.

## Testing

Vitest, tests first, in the existing suites' style:

- `store.test.ts`: shown, focus and sizes through select, toggle, open (alone and beside, with three shown), close, reconnect and a refused start; the two limits; `connectedCount` without log tabs.
- `feed.test.ts`, `tab.test.ts` (new): connect, disconnect and connect again; sources and the container swap; status from the sources' states; lines do not notify the workspace store.
- `log-viewer.test.tsx`: unchanged cases still pass with its own feed; with a given feed, unmounting closes nothing.
- `split-panes.test.tsx` (new): drag, arrow keys, the 240 px minimum.
- `sessions-page.test.tsx`: three panes side by side, ⧉ and its disabled states, the log tab's title, the + menu, focus by click, activity reaching shown log tabs only, the narrow layout.
- `connect-menu.test.tsx` (new) and `server-page` tests: entries by grant, the disabled Desktop entry, each entry's dialog, no button without entries.
- `server-logs-tab.test.tsx`, `logs-page.test.tsx`: Open in Sessions.
- `terminal-pane` and `desktop-pane` tests: the keyboard only when focused.
- Then `npx tsc --noEmit`, eslint on the changed files, `npm test` and the build. Backend suites are not touched.
- By hand, the task's "done when": on a Linux server with a VNC account, open a terminal, a desktop and a log stream and keep the three side by side.

## Out of scope

- The AI chat in the workspace (Phase 4) and "Send to assistant".
- Keeping the workspace across a reload or between browser tabs.
- More than three panes, stacked (top and bottom) splits, dragging tabs to reorder or into a pane.
- Saved views inside a log tab (use Open in Logs).
- Renaming the terminal store, provider or folders.
- Any backend change.
