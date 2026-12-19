import { useMemo } from "react";

import type { AlertLane } from "../protocol";
import type { ConnectionState } from "../session";
import { AlertList } from "./AlertList";
import { COPY } from "./copy";
import { LockIcon } from "./icons";
import { Masthead } from "./Masthead";
import { voiceIndexes } from "./speakers";
import type { PanelState } from "./state";
import { Transcript } from "./Transcript";

/** Everything the panel view needs. The floating overlay renders the same bag with its own view. */
export interface PanelViewProps {
  panel: PanelState;
  connection: ConnectionState;
  lane: AlertLane;
  onLane: (lane: AlertLane) => void;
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
}

/** The whole panel as a function of state. The offscreen engine owns the socket and the capture. */
export function PanelView({
  panel,
  connection,
  lane,
  onLane,
  serverOpen,
  onToggleServer,
  draft,
  onDraft,
  onApplyUrl,
  onCapture,
  onReplay,
  onStop,
  captureElsewhere,
  onMoveCapture,
}: PanelViewProps) {
  const voices = useMemo(() => voiceIndexes(panel.lines, panel.alerts), [panel.lines, panel.alerts]);
  // The server's status detail is English protocol text ("connected", "replay complete").
  // The translated status word already says it, so the detail is shown only for an
  // error, where it carries the reason. Idle says what to do instead.
  const detail =
    panel.sessionState === "idle"
      ? connection === "open"
        ? COPY.connectedDetail
        : ""
      : panel.sessionState === "error"
        ? panel.detail
        : "";
  // The offline alert wins: it says what to fix. Otherwise show the capture or server error.
  const alert = connection === "offline" ? COPY.offline : panel.error;
  return (
    <main className="panel" data-session={panel.sessionState} data-connection={connection}>
      <Masthead
        connection={connection}
        sessionState={panel.sessionState}
        detail={detail}
        alert={alert}
        serverOpen={serverOpen}
        onToggleServer={onToggleServer}
        draft={draft}
        onDraft={onDraft}
        onApplyUrl={onApplyUrl}
        onCapture={onCapture}
        onReplay={onReplay}
        onStop={onStop}
        captureElsewhere={captureElsewhere}
        onMoveCapture={onMoveCapture}
      />
      <AlertList alerts={panel.alerts} lane={lane} onLane={onLane} voices={voices} />
      <Transcript lines={panel.lines} voices={voices} />
      <footer>
        <LockIcon />
        {COPY.footer}
      </footer>
    </main>
  );
}
