import type { AlertCard } from "../protocol";
import type { ConnectionState } from "../session";
import { isActiveSession } from "../bridge/controllerState";
import { COPY, sessionLabel } from "../sidepanel/copy";
import type { PanelState } from "../sidepanel/state";

export type Tone = "idle" | "active" | "connecting" | "warning";

export interface MonitorStatus {
  /** The word next to the dot. Connection trouble wins over the session state. */
  label: string;
  tone: Tone;
  active: boolean;
  /** Offline or failed. The shell stays fully opaque so the problem is not missed. */
  warning: boolean;
  connectionLabel: string;
}

export function monitorStatus(panel: PanelState, connection: ConnectionState): MonitorStatus {
  const active = isActiveSession(panel.sessionState);
  const failed = panel.sessionState === "error" || (!active && panel.error !== null);
  const warning = connection === "offline" || failed || panel.error !== null;
  const connectionLabel = COPY.connection[connection];
  const label =
    connection !== "open" ? connectionLabel : failed ? COPY.session["error"] ?? "error" : sessionLabel(panel.sessionState);
  const tone: Tone = warning ? "warning" : connection === "connecting" ? "connecting" : active ? "active" : "idle";
  return { label, tone, active, warning, connectionLabel };
}

/**
 * The line under the controls. The server's detail text is English protocol output, so
 * it only shows for an error, where it carries the reason. Idle says what to do.
 */
export function statusDetail(panel: PanelState, connection: ConnectionState): string {
  if (panel.sessionState === "idle") {
    return connection === "open" && panel.error === null ? COPY.connectedDetail : "";
  }
  return panel.sessionState === "error" ? panel.detail : "";
}

/** The newest fact-check card, which the pill summarises as a glyph. */
export function latestFact(alerts: AlertCard[]): AlertCard | undefined {
  for (let index = alerts.length - 1; index >= 0; index -= 1) {
    const alert = alerts[index];
    if (alert?.lane === "fact_check") {
      return alert;
    }
  }
  return undefined;
}
