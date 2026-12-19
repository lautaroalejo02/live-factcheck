import { useLayoutEffect, useMemo, useRef, type KeyboardEvent } from "react";

import type { AlertCard, AlertLane } from "../protocol";
import { measure, restore, type LaneView } from "../sidepanel/AlertList";
import { AlertCardView } from "../sidepanel/Cards";
import { COPY, jumpLabel } from "../sidepanel/copy";
import { MarkIcon } from "../sidepanel/icons";
import { ArrowUpIcon } from "./icons";

const PANEL_ID = "lfc-lane-panel";
/** Within this many pixels of the top counts as reading the newest card. */
const TOP_SLACK_PX = 4;

/**
 * The lane tabs and the feed under them. A lane's reader position is kept by card id and
 * offset, so cards arriving above never move what is on screen, in any lane.
 */
export function LaneFeed({
  alerts,
  lane,
  onLane,
  voices,
  visible,
  ready,
  unread,
  views,
  onViewedTop,
}: {
  alerts: AlertCard[];
  lane: AlertLane;
  onLane: (lane: AlertLane) => void;
  voices: Map<string, number>;
  /** False while the monitor is minimized: the feed has no box, so nothing can be measured. */
  visible: boolean;
  /** False until the engine's first state lands. What is already there is not an arrival. */
  ready: boolean;
  unread: number;
  /** Per-lane reader positions. Mutated in place; it outlives this component. */
  views: Record<AlertLane, LaneView>;
  /** The reader is looking at the top of the expanded fact-check feed. */
  onViewedTop: () => void;
}) {
  const feedRef = useRef<HTMLElement>(null);
  const tabRefs = useRef<Array<HTMLButtonElement | null>>([]);
  const shown = useRef<{ lane: AlertLane; ids: Set<string> } | null>(null);

  const counts = useMemo(() => {
    const totals: Record<AlertLane, number> = { fact_check: 0, rhetoric: 0, contradiction: 0 };
    for (const alert of alerts) {
      totals[alert.lane] += 1;
    }
    return totals;
  }, [alerts]);

  // Newest first. The server sends them oldest first.
  const cards = useMemo(() => alerts.filter((alert) => alert.lane === lane).reverse(), [alerts, lane]);
  const idsKey = cards.map((alert) => alert.alert_id).join("|");

  // Only a check that shows up in the lane being read animates in. Switching lanes does not,
  // and neither does the whole list when the first state lands in a view that just mounted.
  const known = shown.current?.lane === lane ? shown.current.ids : null;
  const isArriving = (alert: AlertCard) => visible && known !== null && !known.has(alert.alert_id);

  useLayoutEffect(() => {
    const feed = feedRef.current;
    shown.current = ready ? { lane, ids: new Set(idsKey ? idsKey.split("|") : []) } : null;
    // An empty feed is a state not loaded yet (the widget was just shown); keep the saved view.
    if (!feed || !visible || cards.length === 0) {
      return;
    }
    // Arrivals only add cards above or in another lane, so the saved view still holds.
    views[lane] = restore(feed, views[lane]);
    if (lane === "fact_check" && feed.scrollTop <= TOP_SLACK_PX) {
      onViewedTop();
    }
  }, [lane, idsKey, visible, ready, views, onViewedTop]);

  function onKeyDown(event: KeyboardEvent<HTMLButtonElement>, index: number) {
    const last = COPY.lanes.length - 1;
    const target = {
      ArrowLeft: index === 0 ? last : index - 1,
      ArrowRight: index === last ? 0 : index + 1,
      Home: 0,
      End: last,
    }[event.key];
    const next = target === undefined ? undefined : COPY.lanes[target];
    if (target === undefined || !next) {
      return;
    }
    event.preventDefault();
    onLane(next.id);
    tabRefs.current[target]?.focus();
  }

  return (
    <>
      <div className="lfc-tabs" role="tablist" aria-label={COPY.lanesLabel}>
        {COPY.lanes.map((item, index) => {
          const selected = item.id === lane;
          return (
            <button
              key={item.id}
              ref={(node) => {
                tabRefs.current[index] = node;
              }}
              type="button"
              role="tab"
              id={`lfc-tab-${item.id}`}
              aria-selected={selected}
              aria-controls={PANEL_ID}
              tabIndex={selected ? 0 : -1}
              data-primary={item.id === "fact_check" ? "" : undefined}
              onClick={() => onLane(item.id)}
              onKeyDown={(event) => onKeyDown(event, index)}
            >
              {item.title}
              <span className="count">{counts[item.id]}</span>
            </button>
          );
        })}
      </div>
      <div className="lfc-body">
        <section
          ref={feedRef}
          className="lfc-feed"
          role="tabpanel"
          id={PANEL_ID}
          aria-labelledby={`lfc-tab-${lane}`}
          tabIndex={0}
          onScroll={(event) => {
            if (!visible) {
              return;
            }
            const feed = event.currentTarget;
            views[lane] = measure(feed);
            if (lane === "fact_check" && feed.scrollTop <= TOP_SLACK_PX) {
              onViewedTop();
            }
          }}
        >
          {cards.length === 0 ? (
            <div className="empty">
              {lane === "fact_check" ? (
                <>
                  <MarkIcon />
                  <h2>{COPY.heroTitle}</h2>
                  <p>{COPY.heroHint}</p>
                </>
              ) : null}
              <p>{COPY.empty[lane]}</p>
            </div>
          ) : (
            <ol className="cards">
              {cards.map((alert) => (
                <AlertCardView
                  key={alert.alert_id}
                  alert={alert}
                  voice={voices.get(alert.speaker_id)}
                  arriving={isArriving(alert)}
                />
              ))}
            </ol>
          )}
        </section>
        {visible && lane === "fact_check" && unread > 0 ? (
          <button
            type="button"
            className="lfc-jump"
            onClick={() => {
              const feed = feedRef.current;
              if (feed) {
                feed.scrollTop = 0;
                feed.focus();
              }
              onViewedTop();
            }}
          >
            <ArrowUpIcon />
            {jumpLabel(unread)}
          </button>
        ) : null}
      </div>
    </>
  );
}
