// Dev-only page: the real panel components with hand-built state. Not part of the extension build.
// Query: ?scenario=listening|replaying|idle|stopped|offline|connecting|error|long|empty
//        &lane=fact_check|rhetoric|contradiction
import { StrictMode, useState } from "react";
import { createRoot } from "react-dom/client";

import type { AlertCard, AlertLane } from "../../extension/src/protocol";
import type { ConnectionState } from "../../extension/src/session";
import { COPY } from "../../extension/src/sidepanel/copy";
import { PanelView } from "../../extension/src/sidepanel/PanelView";
import { INITIAL_PANEL, type PanelState, type TranscriptLine } from "../../extension/src/sidepanel/state";
import "../../extension/src/sidepanel/styles.css";
import { contradiction, facts, line, lines, partial, rhetoric } from "./sample";

const CAPTURE_ERROR = COPY.captureNotInvoked;

interface Scenario {
  connection: ConnectionState;
  panel: PanelState;
  serverOpen?: boolean;
}
function scenario(name: string): Scenario {
  const data = { alerts: [...facts, ...rhetoric, ...contradiction] };
  const populated = { ...data, lines };
  switch (name) {
    case "listening":
      return { connection: "open", panel: { ...INITIAL_PANEL, ...populated, lines: [...lines, partial], sessionState: "listening", detail: "Connected to Scribe. Expecting 16 kHz mono PCM." } };
    case "replaying":
      return { connection: "open", panel: { ...INITIAL_PANEL, ...populated, lines: [...lines, partial], sessionState: "replaying", detail: "Debate de ejemplo" } };
    case "stopped":
      return { connection: "open", panel: { ...INITIAL_PANEL, ...populated, sessionState: "stopped", detail: "replay complete" } };
    case "offline":
      return { connection: "offline", serverOpen: true, panel: INITIAL_PANEL };
    case "offline-results":
      return { connection: "offline", serverOpen: true, panel: { ...INITIAL_PANEL, ...populated, sessionState: "stopped", detail: "" } };
    case "connecting":
      return { connection: "connecting", panel: INITIAL_PANEL };
    case "error":
      return { connection: "open", panel: { ...INITIAL_PANEL, error: CAPTURE_ERROR } };
    case "empty":
      return { connection: "open", panel: INITIAL_PANEL };
    case "long": {
      const repeat = <T,>(items: T[], tag: (item: T, n: number) => T) => Array.from({ length: 12 }, (_, n) => items.map((item) => tag(item, n))).flat();
      return {
        connection: "open",
        panel: {
          ...INITIAL_PANEL,
          sessionState: "listening",
          detail: "Connected to Scribe. Expecting 16 kHz mono PCM.",
          alerts: repeat([...facts, ...rhetoric, ...contradiction], (a, n) => ({ ...a, alert_id: `${a.alert_id}-${n}` })),
          lines: [...repeat(lines, (l, n) => ({ ...l, utteranceId: `${l.utteranceId}-${n}` })), partial],
        },
      };
    }
    case "idle":
    default:
      return { connection: "open", panel: INITIAL_PANEL };
  }
}

function Harness() {
  const params = new URLSearchParams(location.search);
  const initial = scenario(params.get("scenario") ?? "idle");
  const [panel, setPanel] = useState(initial.panel);
  const [lane, setLane] = useState<AlertLane>((params.get("lane") as AlertLane | null) ?? "fact_check");
  const [serverOpen, setServerOpen] = useState(initial.serverOpen ?? false);
  const [draft, setDraft] = useState("ws://127.0.0.1:8787/ws/session");
  // Hooks for the scroll checks run from the screenshot script.
  Object.assign(window, {
    harness: {
      addAlert: (alert: AlertCard) => setPanel((p) => ({ ...p, alerts: [...p.alerts, alert] })),
      addLine: (l: TranscriptLine) => setPanel((p) => ({ ...p, lines: [...p.lines, l] })),
      reviseLast: (text: string) =>
        setPanel((p) => ({ ...p, lines: p.lines.map((l, i) => (i === p.lines.length - 1 ? { ...l, text, revision: l.revision + 1 } : l)) })),
      sample: { facts, rhetoric, contradiction, line, partial },
    },
  });
  return (
    <PanelView
      panel={panel}
      connection={initial.connection}
      lane={lane}
      onLane={setLane}
      serverOpen={serverOpen}
      onToggleServer={() => setServerOpen((o) => !o)}
      draft={draft}
      onDraft={setDraft}
      onApplyUrl={() => undefined}
      onCapture={() => undefined}
      onReplay={() => undefined}
      onStop={() => undefined}
    />
  );
}

createRoot(document.getElementById("root") as HTMLElement).render(
  <StrictMode>
    <Harness />
  </StrictMode>,
);
