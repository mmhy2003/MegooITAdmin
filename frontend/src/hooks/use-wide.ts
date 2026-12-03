import * as React from "react"

const WIDE_BREAKPOINT = 1024
const QUERY = `(max-width: ${WIDE_BREAKPOINT - 1}px)`

function subscribe(onChange: () => void) {
  const mql = window.matchMedia(QUERY)
  mql.addEventListener("change", onChange)
  return () => mql.removeEventListener("change", onChange)
}

/** Whether the window is wide enough for panes side by side. The server renders a wide window. */
export function useIsWide() {
  return React.useSyncExternalStore(
    subscribe,
    () => window.innerWidth >= WIDE_BREAKPOINT,
    () => true
  )
}
