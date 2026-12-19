import { useEffect, useLayoutEffect, useRef } from "react";

import { COPY } from "./copy";
import { formatRange } from "./format";
import { LinesIcon } from "./icons";
import type { TranscriptLine } from "./state";
import { Voice } from "./Voice";

const BOTTOM_SLACK_PX = 8;

/**
 * Size the turn list so its top edge starts on a whole turn. `floor` is the height
 * to keep or beat, so a turn that grows while it is spoken never shrinks the dock.
 */
function fitDock(list: HTMLElement, floor: number): void {
  list.style.height = "";
  const turns = Array.from(list.querySelectorAll<HTMLElement>("[data-turn]"));
  const last = turns[turns.length - 1];
  if (!last) {
    return;
  }
  const limit = list.clientHeight;
  const bottom = last.getBoundingClientRect().bottom;
  let first: HTMLElement | undefined;
  for (let index = turns.length - 1; index >= 0; index -= 1) {
    const turn = turns[index];
    if (!turn || bottom - turn.getBoundingClientRect().top > limit + 0.5) {
      break;
    }
    first = turn;
  }
  if (first) {
    const span = Math.ceil(bottom - first.getBoundingClientRect().top);
    list.style.height = `${Math.min(limit, Math.max(floor, span))}px`;
  }
}

export function Transcript({ lines, voices }: { lines: TranscriptLine[]; voices: Map<string, number> }) {
  const listRef = useRef<HTMLOListElement>(null);
  const following = useRef(true);
  const turnIds = useRef("");
  const idsKey = lines.map((line) => line.utteranceId).join("|");

  useLayoutEffect(() => {
    const list = listRef.current;
    if (!list) {
      return;
    }
    if (lines.length === 0) {
      following.current = true;
    }
    // A new or removed turn snaps the dock again. A revision of the same turns only grows it.
    const sameTurns = turnIds.current === idsKey;
    turnIds.current = idsKey;
    fitDock(list, sameTurns ? list.offsetHeight : 0);
    if (following.current) {
      list.scrollTop = list.scrollHeight;
    }
  }, [lines, idsKey]);

  useEffect(() => {
    const list = listRef.current;
    if (!list) {
      return;
    }
    let width = list.clientWidth;
    const refit = () => {
      width = list.clientWidth;
      fitDock(list, 0);
      if (following.current) {
        list.scrollTop = list.scrollHeight;
      }
    };
    const observer = new ResizeObserver(() => {
      if (list.clientWidth !== width) {
        refit();
      }
    });
    observer.observe(list);
    window.addEventListener("resize", refit);
    return () => {
      observer.disconnect();
      window.removeEventListener("resize", refit);
    };
  }, []);

  return (
    <section className="dock" aria-labelledby="dock-title">
      <h2 id="dock-title">
        <LinesIcon />
        {COPY.transcript}
      </h2>
      <ol
        ref={listRef}
        className="turns"
        tabIndex={0}
        aria-label={COPY.transcript}
        onScroll={(event) => {
          const list = event.currentTarget;
          following.current = list.scrollHeight - list.scrollTop - list.clientHeight <= BOTTOM_SLACK_PX;
        }}
      >
        {lines.length === 0 ? (
          <li className="detail">{COPY.transcriptEmpty}</li>
        ) : (
          lines.map((line) => (
            <li key={line.utteranceId} data-turn="">
              <div className="row">
                <Voice label={line.speakerLabel} index={voices.get(line.speakerId)} />
                <span className="time">{formatRange(line.startMs, line.endMs)}</span>
              </div>
              <p className={line.isFinal ? undefined : "partial"}>{line.text}</p>
            </li>
          ))
        )}
      </ol>
    </section>
  );
}
