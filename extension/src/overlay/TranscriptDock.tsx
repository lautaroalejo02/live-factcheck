import { useLayoutEffect, useRef, useState } from "react";

import { COPY } from "../sidepanel/copy";
import { formatRange } from "../sidepanel/format";
import { WaveIcon } from "../sidepanel/icons";
import type { TranscriptLine } from "../sidepanel/state";
import { Voice } from "../sidepanel/Voice";
import { ChevronUpIcon } from "./icons";

const BOTTOM_SLACK_PX = 8;
const TURNS_ID = "lfc-turns";

/**
 * The captions strip: the newest turn on one line, and a drawer with the whole
 * transcript. The drawer follows new speech only while the reader sits at its bottom.
 */
export function TranscriptDock({ lines, voices }: { lines: TranscriptLine[]; voices: Map<string, number> }) {
  const [open, setOpen] = useState(false);
  const listRef = useRef<HTMLOListElement>(null);
  const following = useRef(true);
  const last = lines[lines.length - 1];

  useLayoutEffect(() => {
    const list = listRef.current;
    if (list && following.current) {
      list.scrollTop = list.scrollHeight;
    }
  }, [lines, open]);

  return (
    <footer className="lfc-dock">
      <button
        type="button"
        className="lfc-drawer"
        aria-expanded={open}
        aria-controls={TURNS_ID}
        onClick={() => {
          following.current = true;
          setOpen((value) => !value);
        }}
      >
        <WaveIcon />
        {COPY.transcript}
        <ChevronUpIcon />
      </button>
      {open ? (
        <ol
          ref={listRef}
          id={TURNS_ID}
          className="lfc-turns"
          tabIndex={0}
          aria-label={COPY.transcript}
          onScroll={(event) => {
            const list = event.currentTarget;
            following.current = list.scrollHeight - list.scrollTop - list.clientHeight <= BOTTOM_SLACK_PX;
          }}
        >
          {lines.length === 0 ? (
            <li className="lfc-quiet">{COPY.transcriptEmpty}</li>
          ) : (
            lines.map((line) => (
              <li key={line.utteranceId}>
                <div className="row">
                  <Voice label={line.speakerLabel} index={voices.get(line.speakerId)} />
                  <span className="time">{formatRange(line.startMs, line.endMs)}</span>
                </div>
                <p className={line.isFinal ? undefined : "partial"}>{line.text}</p>
              </li>
            ))
          )}
        </ol>
      ) : (
        <p id={TURNS_ID} className="lfc-ticker">
          {last ? (
            <>
              <Voice label={last.speakerLabel} index={voices.get(last.speakerId)} />
              <span className={last.isFinal ? "lfc-ticker-text" : "lfc-ticker-text partial"}>{last.text}</span>
            </>
          ) : (
            <span className="lfc-ticker-text lfc-quiet">{COPY.transcriptEmpty}</span>
          )}
        </p>
      )}
    </footer>
  );
}
