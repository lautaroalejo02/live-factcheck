import type { AlertCard, AlertLane } from "../protocol";
import { formatConfidence, formatLabel, formatTimestamp } from "./format";

const LANES: { id: AlertLane; title: string }[] = [
  { id: "fact_check", title: "Fact-check" },
  { id: "rhetoric", title: "Rhetoric" },
  { id: "contradiction", title: "Contradictions" },
];

export function AlertList({
  alerts,
  lane,
  onLane,
}: {
  alerts: AlertCard[];
  lane: AlertLane;
  onLane: (lane: AlertLane) => void;
}) {
  const visible = alerts.filter((alert) => alert.lane === lane);
  return (
    <section className="alerts">
      <div className="tabs" role="tablist" aria-label="Alert lanes">
        {LANES.map((item) => {
          const count = alerts.filter((alert) => alert.lane === item.id).length;
          const selected = item.id === lane;
          return (
            <button
              key={item.id}
              type="button"
              role="tab"
              aria-selected={selected}
              className={selected ? "tab selected" : "tab"}
              onClick={() => onLane(item.id)}
            >
              {item.title}
              <span>{count}</span>
            </button>
          );
        })}
      </div>
      {visible.length === 0 ? (
        <p className="empty">No {LANES.find((item) => item.id === lane)?.title.toLowerCase()} alerts yet.</p>
      ) : (
        <ul className="cards">
          {visible.map((alert) => (
            <li key={alert.alert_id} className={`card lane-${alert.lane}`}>
              <header>
                <strong>{formatLabel(alert.label)}</strong>
                <span>{formatConfidence(alert.confidence)}</span>
              </header>
              <p className="meta">
                {alert.speaker_label} · {formatTimestamp(alert.start_ms)}–{formatTimestamp(alert.end_ms)}
                {alert.escalated ? " · escalated" : ""}
              </p>
              <blockquote>{alert.quote}</blockquote>
              {alert.related_quote ? (
                <blockquote className="related">
                  <span>
                    Earlier · {formatTimestamp(alert.related_start_ms ?? 0)}–{formatTimestamp(alert.related_end_ms ?? 0)}
                  </span>
                  {alert.related_quote}
                </blockquote>
              ) : null}
              {alert.standalone_claim ? <p className="claim">Checked claim: {alert.standalone_claim}</p> : null}
              <p className="explanation">{alert.explanation}</p>
              {alert.sources && alert.sources.length > 0 ? (
                <ul className="sources">
                  {alert.sources.map((source) => (
                    <li key={source.url}>
                      <a href={source.url} target="_blank" rel="noreferrer">
                        {source.title}
                      </a>
                    </li>
                  ))}
                </ul>
              ) : null}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
