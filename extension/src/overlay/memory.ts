import type { AlertLane } from "../protocol";
import { TOP, type LaneView } from "../sidepanel/AlertList";

/**
 * What the reader keeps while the widget is hidden. Closing unmounts the view, but the
 * content script and this object live as long as the page, so the next show picks up
 * where the reader left off.
 */
export interface ViewMemory {
  lane: AlertLane;
  collapsed: boolean;
  /** Where the reader was in each lane: the first visible card and its offset. */
  views: Record<AlertLane, LaneView>;
  /** Fact-check ids the reader has had in view. Null until the first state arrives. */
  seen: Set<string> | null;
}

export function createMemory(collapsed: boolean): ViewMemory {
  return {
    lane: "fact_check",
    collapsed,
    views: { fact_check: TOP, rhetoric: TOP, contradiction: TOP },
    seen: null,
  };
}
