import { useCallback, useEffect, useReducer, useRef } from "react";

import type { ViewMemory } from "./memory";

/**
 * Fact-check cards that arrived while the reader was not looking: hidden, minimized,
 * on another lane, or scrolled away from the top. Derived from a set of seen ids, so
 * cards that land while the widget is closed still count when it comes back.
 */
export function useUnread(memory: ViewMemory, factIds: string[], ready: boolean) {
  const [, rerender] = useReducer((count: number) => count + 1, 0);
  const latest = useRef(factIds);
  latest.current = factIds;

  // The first state is the baseline: opening the widget does not flag what is already there.
  if (ready && memory.seen === null) {
    memory.seen = new Set(factIds);
  }
  const seen = memory.seen;
  const unread = seen ? factIds.reduce((total, id) => total + (seen.has(id) ? 0 : 1), 0) : 0;

  // A new replay restarts the ids. Forget ids that left the list so they can be new again.
  // Not before the first state: a remounted view starts empty, and pruning against that
  // would make every card look new the moment the snapshot lands.
  const key = factIds.join("|");
  useEffect(() => {
    const known = memory.seen;
    if (!known || !ready) {
      return;
    }
    const present = new Set(latest.current);
    for (const id of known) {
      if (!present.has(id)) {
        known.delete(id);
      }
    }
  }, [key, memory, ready]);

  const markViewed = useCallback(() => {
    const known = memory.seen;
    if (!known) {
      return;
    }
    let changed = false;
    for (const id of latest.current) {
      if (!known.has(id)) {
        known.add(id);
        changed = true;
      }
    }
    if (changed) {
      rerender();
    }
  }, [memory]);

  return { unread, markViewed };
}
