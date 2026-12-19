import type { ConnectionState } from "../session";
import { isActiveSession } from "../bridge/controllerState";
import { COPY, sessionLabel } from "./copy";
import { ChevronIcon, MarkIcon, StopIcon, WaveIcon } from "./icons";

export { isActiveSession } from "../bridge/controllerState";

export function Masthead({
  connection,
  sessionState,
  detail,
  alert,
  serverOpen,
  onToggleServer,
  draft,
  onDraft,
  onApplyUrl,
  onCapture,
  onReplay,
  onStop,
  captureElsewhere = false,
  onMoveCapture,
}: {
  connection: ConnectionState;
  sessionState: string;
  detail: string;
  alert: string | null;
  serverOpen: boolean;
  onToggleServer: () => void;
  draft: string;
  onDraft: (value: string) => void;
  onApplyUrl: () => void;
  onCapture: () => void;
  onReplay: () => void;
  onStop: () => void;
  /** A live session captures another tab than the one this view sits on. */
  captureElsewhere?: boolean;
  onMoveCapture?: () => void;
}) {
  const active = isActiveSession(sessionState);
  const canStart = connection === "open";
  const connectionLabel = COPY.connection[connection];
  return (
    <header className="mast">
      <div className="row">
        <div className="brand">
          <MarkIcon />
          <div>
            <p className="kicker">{COPY.kicker}</p>
            <h1>{COPY.title}</h1>
          </div>
        </div>
        <button
          type="button"
          className="conn"
          aria-expanded={serverOpen}
          aria-controls="server"
          aria-label={`${COPY.backend}: ${connectionLabel}`}
          onClick={onToggleServer}
        >
          <span>{connectionLabel}</span>
          <ChevronIcon />
        </button>
      </div>
      <label className="server" id="server" hidden={!serverOpen}>
        {COPY.backend}
        <input
          value={draft}
          spellCheck={false}
          onChange={(event) => onDraft(event.target.value)}
          onBlur={onApplyUrl}
          onKeyDown={(event) => {
            if (event.key === "Enter") {
              event.currentTarget.blur();
            }
          }}
        />
      </label>
      <div className="row transport">
        <p className="status" role="status">
          {active ? <WaveIcon /> : null}
          {sessionLabel(sessionState)}
        </p>
        {active ? (
          <button type="button" className="stop" onClick={onStop}>
            <StopIcon />
            {COPY.stop}
          </button>
        ) : null}
      </div>
      {detail ? <p className="detail">{detail}</p> : null}
      {alert ? (
        <p className="banner" role="alert">
          {alert}
        </p>
      ) : null}
      {active && captureElsewhere && onMoveCapture ? (
        <div className="actions elsewhere">
          <p className="detail">{COPY.captureElsewhere}</p>
          <button type="button" className="primary" onClick={onMoveCapture}>
            {COPY.moveCapture}
          </button>
        </div>
      ) : null}
      {active ? null : (
        <div className="actions">
          <button type="button" className="primary" onClick={onCapture} disabled={!canStart}>
            {COPY.capture}
          </button>
          <button type="button" onClick={onReplay} disabled={!canStart}>
            {COPY.replay}
          </button>
        </div>
      )}
    </header>
  );
}
