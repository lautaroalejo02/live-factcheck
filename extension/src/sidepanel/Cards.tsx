import type { ReactNode } from "react";

import type { AlertCard } from "../protocol";
import { COPY, verdictLabel } from "./copy";
import { formatConfidence, formatLatency, formatRange } from "./format";
import { CheckIcon, CrossIcon, HalfIcon, OutIcon, QuestionIcon } from "./icons";
import { Voice } from "./Voice";

const VERDICT_SYMBOLS: Record<string, { tone: string; icon: ReactNode }> = {
  supported: { tone: "supported", icon: <CheckIcon /> },
  refuted: { tone: "refuted", icon: <CrossIcon /> },
  misleading: { tone: "misleading", icon: <HalfIcon /> },
  uncertain: { tone: "", icon: <QuestionIcon /> },
};

/** Provider URLs are untrusted: only plain web links become anchors. */
function safeHref(url: string): string | null {
  try {
    const parsed = new URL(url);
    return parsed.protocol === "https:" || parsed.protocol === "http:" ? parsed.href : null;
  } catch {
    return null;
  }
}

/** Symbol and tone for a fact-check verdict. Unknown verdicts read as uncertain. */
export function verdictSymbol(verdict: string): { tone: string; icon: ReactNode } {
  return VERDICT_SYMBOLS[verdict] ?? (VERDICT_SYMBOLS["uncertain"] as { tone: string; icon: ReactNode });
}

function Quote({ alert, voice }: { alert: AlertCard; voice: number | undefined }) {
  return (
    <div>
      <div className="row">
        <Voice label={alert.speaker_label} index={voice} />
        <span className="time">{formatRange(alert.start_ms, alert.end_ms)}</span>
      </div>
      <blockquote>“{alert.quote}”</blockquote>
    </div>
  );
}

function Badge({ alert }: { alert: AlertCard }) {
  // Only the fact-check lane has verdict symbols. Secondary labels stay neutral.
  const symbol = alert.lane === "fact_check" ? (VERDICT_SYMBOLS[alert.verdict] ?? VERDICT_SYMBOLS["uncertain"]) : undefined;
  return (
    <div className="row">
      <strong className={`verdict ${symbol?.tone ?? ""}`.trim()}>
        {symbol?.icon}
        {verdictLabel(alert.verdict)}
      </strong>
      <span className="confidence">
        {COPY.confidence} {formatConfidence(alert.confidence)}
      </span>
    </div>
  );
}

function Audit({ alert }: { alert: AlertCard }) {
  // `escalated` is the reasoning review. Say nothing when the backend did not report it.
  const review =
    alert.escalated === undefined ? null : <span>{alert.escalated ? COPY.reviewed : COPY.unreviewed}</span>;
  const latency =
    alert.latency_ms === undefined ? null : (
      <span className="latency">
        <span className="sr-only">{COPY.checkTime}: </span>
        {formatLatency(alert.latency_ms)}
      </span>
    );
  if (!review && !latency) {
    return null;
  }
  return (
    <div className="row audit">
      {review ?? <span />}
      {latency}
    </div>
  );
}

export function AlertCardView({
  alert,
  voice,
  arriving,
}: {
  alert: AlertCard;
  voice: number | undefined;
  arriving: boolean;
}) {
  const secondary = alert.lane !== "fact_check";
  const className = ["card", secondary ? "secondary" : "", arriving ? "arriving" : ""].filter(Boolean).join(" ");
  return (
    <li className={className} data-alert-id={alert.alert_id}>
      <Badge alert={alert} />
      <Quote alert={alert} voice={voice} />
      {alert.related_quote ? (
        <div className="previous">
          <div className="row">
            <strong>{COPY.earlier}</strong>
            <span className="time">{formatRange(alert.related_start_ms ?? 0, alert.related_end_ms ?? 0)}</span>
          </div>
          <blockquote>“{alert.related_quote}”</blockquote>
        </div>
      ) : null}
      {alert.standalone_claim ? (
        <p className="claim">
          <span className="caption">{COPY.checkedClaim}</span>
          {alert.standalone_claim}
        </p>
      ) : null}
      <p>{alert.explanation}</p>
      {alert.sources && alert.sources.length > 0 ? (
        <div className="sources">
          <span className="caption">{COPY.sources}</span>
          <ul>
            {alert.sources.map((source) => {
              const href = safeHref(source.url);
              return (
                <li key={source.url}>
                  {href ? (
                    <a href={href} target="_blank" rel="noreferrer">
                      {source.title}
                      <OutIcon />
                    </a>
                  ) : (
                    <span className="source-text">{source.title}</span>
                  )}
                </li>
              );
            })}
          </ul>
        </div>
      ) : null}
      <Audit alert={alert} />
    </li>
  );
}
