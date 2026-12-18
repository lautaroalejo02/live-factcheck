import { formatTimestamp } from "./format";
import type { TranscriptLine } from "./state";

export function Transcript({ lines }: { lines: TranscriptLine[] }) {
  if (lines.length === 0) {
    return <p className="empty">Transcript lines show up here, including speaker merges applied after the fact.</p>;
  }
  return (
    <ol className="transcript">
      {lines.map((line) => (
        <li key={line.utteranceId} className={line.isFinal ? "final" : "partial"}>
          <header>
            <span className="speaker">{line.speakerLabel}</span>
            <time dateTime={`PT${Math.max(0, line.startMs)}MS`}>
              {formatTimestamp(line.startMs)}–{formatTimestamp(line.endMs)}
            </time>
          </header>
          <p>{line.text}</p>
        </li>
      ))}
    </ol>
  );
}
