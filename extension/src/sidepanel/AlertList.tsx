import { useLayoutEffect, useMemo, useRef, type KeyboardEvent } from "react";

import type { AlertCard, AlertLane } from "../protocol";
import { AlertCardView } from "./Cards";
import { COPY } from "./copy";
import { MarkIcon } from "./icons";

const PANEL_ID = "lane-panel";

/** Where a lane's reader was: pinned to the newest card, or on a card at an offset. */
export interface LaneView {
  atTop: boolean;
  anchorId: string | null;
  offset: number;
}

export const TOP: LaneView = { atTop: true, anchorId: null, offset: 0 };

export function measure(feed: HTMLElement): LaneView {
  if (feed.scrollTop <= 2) {
    return TOP;
  }
  const feedTop = feed.getBoundingClientRect().top;
  for (const card of feed.querySelectorAll<HTMLElement>("[data-alert-id]")) {
    const box = card.getBoundingClientRect();
    if (box.bottom > feedTop) {
      return { atTop: false, anchorId: card.dataset["alertId"] ?? null, offset: box.top - feedTop };
    }
  }
  return TOP;
}

/** Put the first visible card back where the reader saw it, found by id. */
export function restore(feed: HTMLElement, view: LaneView): LaneView {
  if (view.atTop || view.anchorId === null) {
    feed.scrollTop = 0;
    return TOP;
  }
  const card = Array.from(feed.querySelectorAll<HTMLElement>("[data-alert-id]")).find(
    (item) => item.dataset["alertId"] === view.anchorId,
  );
  if (!card) {
    feed.scrollTop = 0;
    return TOP;
  }
  feed.scrollTop += card.getBoundingClientRect().top - feed.getBoundingClientRect().top - view.offset;
  return view;
}

export function AlertList({
  alerts,
  lane,
  onLane,
  voices,
}: {
  alerts: AlertCard[];
  lane: AlertLane;
  onLane: (lane: AlertLane) => void;
  voices: Map<string, number>;
}) {
  const feedRef = useRef<HTMLElement>(null);
  const tabRefs = useRef<Array<HTMLButtonElement | null>>([]);
  const views = useRef<Record<AlertLane, LaneView>>({
    fact_check: TOP,
    rhetoric: TOP,
    contradiction: TOP,
  });
  const shown = useRef<{ lane: AlertLane; ids: Set<string> } | null>(null);

  const counts = useMemo(() => {
    const totals: Record<AlertLane, number> = { fact_check: 0, rhetoric: 0, contradiction: 0 };
    for (const alert of alerts) {
      totals[alert.lane] += 1;
    }
    return totals;
  }, [alerts]);

  // Newest first. The server sends them oldest first.
  const visible = useMemo(() => alerts.filter((alert) => alert.lane === lane).reverse(), [alerts, lane]);
  const idsKey = visible.map((alert) => alert.alert_id).join("|");

  // Only a check that shows up in the lane being read animates in. Switching lanes does not.
  const known = shown.current?.lane === lane ? shown.current.ids : null;
  const isArriving = (alert: AlertCard) => known !== null && !known.has(alert.alert_id);

  useLayoutEffect(() => {
    const feed = feedRef.current;
    if (!feed) {
      return;
    }
    // Arrivals only ever add cards above or in another lane, so the saved view still holds.
    views.current[lane] = restore(feed, views.current[lane]);
    shown.current = { lane, ids: new Set(idsKey ? idsKey.split("|") : []) };
  }, [lane, idsKey]);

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
      <div className="tabs" role="tablist" aria-label={COPY.lanesLabel}>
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
              id={`tab-${item.id}`}
              aria-selected={selected}
              aria-controls={PANEL_ID}
              tabIndex={selected ? 0 : -1}
              className={item.id === "fact_check" ? "tab hero" : "tab"}
              onClick={() => onLane(item.id)}
              onKeyDown={(event) => onKeyDown(event, index)}
            >
              {item.title}
              <span className="count">{counts[item.id]}</span>
            </button>
          );
        })}
      </div>
      <section
        ref={feedRef}
        className="feed"
        role="tabpanel"
        id={PANEL_ID}
        aria-labelledby={`tab-${lane}`}
        tabIndex={0}
        onScroll={(event) => {
          views.current[lane] = measure(event.currentTarget);
        }}
      >
        {visible.length === 0 ? (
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
            {visible.map((alert) => (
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
    </>
  );
}
