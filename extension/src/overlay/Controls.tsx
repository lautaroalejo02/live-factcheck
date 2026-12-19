import type { Ref } from "react";

import type { PanelViewProps } from "../sidepanel/PanelView";
import { COPY } from "../sidepanel/copy";
import { statusDetail, type MonitorStatus } from "./status";

export const SERVER_ID = "lfc-server";

/**
 * Everything between the header and the lanes: the server address, the connection or
 * capture alert, the idle hint, and the start actions (or the move-capture prompt).
 */
export function Controls({
  view,
  status,
  inputRef,
  onServerDone,
}: {
  view: PanelViewProps;
  status: MonitorStatus;
  inputRef: Ref<HTMLInputElement>;
  /** Enter on the address field: apply it and give focus back to the status button. */
  onServerDone: () => void;
}) {
  const { panel, connection } = view;
  const canStart = connection === "open";
  const detail = statusDetail(panel, connection);
  // The offline alert wins: it says what to fix. Otherwise show the capture or server error.
  const alert = connection === "offline" ? COPY.offline : panel.error;
  return (
    <>
      <label className="lfc-server" id={SERVER_ID} hidden={!view.serverOpen}>
        {COPY.backend}
        <input
          ref={inputRef}
          value={view.draft}
          spellCheck={false}
          autoComplete="off"
          onChange={(event) => view.onDraft(event.target.value)}
          onBlur={view.onApplyUrl}
          onKeyDown={(event) => {
            if (event.key === "Enter") {
              // Without this the Enter keypress lands on the status button that takes focus
              // next and activates it, which would open the field again.
              event.preventDefault();
              event.currentTarget.blur();
              onServerDone();
            }
          }}
        />
      </label>
      {alert ? (
        <p className="lfc-alert" role="alert">
          {alert}
        </p>
      ) : null}
      {detail ? <p className="lfc-hint">{detail}</p> : null}
      {status.active ? (
        view.captureElsewhere && view.onMoveCapture ? (
          <div className="lfc-actions lfc-elsewhere">
            <p className="lfc-hint">{COPY.captureElsewhere}</p>
            <button type="button" className="lfc-primary" onClick={view.onMoveCapture}>
              {COPY.moveCapture}
            </button>
          </div>
        ) : null
      ) : (
        <div className="lfc-actions">
          <button type="button" className="lfc-primary" onClick={view.onCapture} disabled={!canStart}>
            {COPY.capture}
          </button>
          <button type="button" onClick={view.onReplay} disabled={!canStart}>
            {COPY.replay}
          </button>
        </div>
      )}
    </>
  );
}
