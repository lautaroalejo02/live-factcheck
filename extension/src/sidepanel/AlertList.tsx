import type { AlertCard, AlertLane } from "../protocol";
import { COPY, verdictLabel } from "./copy";
import { formatConfidence, formatLatency, formatTimestamp } from "./format";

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
  const hero = lane === "fact_check";
  return (
    <section className={hero ? "alerts hero-lane" : "alerts"}>
      <div className="tabs" role="tablist" aria-label="Carriles de alertas">
        {COPY.lanes.map((item) => {
          const count = alerts.filter((alert) => alert.lane === item.id).length;
          const selected = item.id === lane;
          const className = ["tab", item.id === "fact_check" ? "hero" : "secondary", selected ? "selected" : ""]
            .filter(Boolean)
            .join(" ");
          return (
            <button
              key={item.id}
              type="button"
              role="tab"
              aria-selected={selected}
              className={className}
              onClick={() => onLane(item.id)}
            >
              {item.title}
              <span>
                {item.hint} · {count}
              </span>
            </button>
          );
        })}
      </div>
      {hero ? (
        <header className="hero-copy">
          <h2>{COPY.heroTitle}</h2>
          <p>{COPY.heroHint}</p>
        </header>
      ) : null}
      {visible.length === 0 ? (
        <p className="empty">{COPY.empty[lane]}</p>
      ) : (
        <ul className="cards">
          {visible.map((alert) => (
            <li key={alert.alert_id} className={`card lane-${alert.lane}`}>
              <div className="badge-row">
                <strong className={`badge verdict verdict-${alert.verdict}`}>{verdictLabel(alert.verdict)}</strong>
                <span className="badge">{formatConfidence(alert.confidence)}</span>
                {alert.lane === "fact_check" && alert.latency_ms !== undefined ? (
                  <span className="badge latency">{formatLatency(alert.latency_ms)}</span>
                ) : null}
              </div>
              <p className="meta">
                {alert.speaker_label} · {formatTimestamp(alert.start_ms)}–{formatTimestamp(alert.end_ms)}
                {alert.escalated ? ` · ${COPY.reviewed}` : ""}
              </p>
              <blockquote>{alert.quote}</blockquote>
              {alert.related_quote ? (
                <blockquote className="related">
                  <span>
                    {COPY.earlier} · {formatTimestamp(alert.related_start_ms ?? 0)}–
                    {formatTimestamp(alert.related_end_ms ?? 0)}
                  </span>
                  {alert.related_quote}
                </blockquote>
              ) : null}
              {alert.standalone_claim ? (
                <p className="claim">
                  <span>{COPY.checkedClaim}</span>
                  {alert.standalone_claim}
                </p>
              ) : null}
              <p className="explanation">{alert.explanation}</p>
              {alert.sources && alert.sources.length > 0 ? (
                <>
                  <p className="sources-label">{COPY.sources}</p>
                  <ul className="sources">
                    {alert.sources.map((source) => (
                      <li key={source.url}>
                        <a href={source.url} target="_blank" rel="noreferrer">
                          {source.title}
                        </a>
                      </li>
                    ))}
                  </ul>
                </>
              ) : null}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
