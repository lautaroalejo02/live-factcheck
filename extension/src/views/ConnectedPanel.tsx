import { useEffect, useState } from "react";

import { INITIAL_CONTROLLER, isActiveSession } from "../bridge/controllerState";
import type { Controller } from "../bridge/useController";
import { DEFAULT_BACKEND_URL, type AlertLane } from "../protocol";
import { PanelView } from "../sidepanel/PanelView";

/**
 * Glue between the engine replica and the presentational `PanelView`. Holds only
 * view-local state (selected lane, server field). Shared by the overlay and the side panel.
 */
export function ConnectedPanel({ controller }: { controller: Controller }) {
  const { state, tabId, send } = controller;
  const view = state ?? INITIAL_CONTROLLER;
  const [lane, setLane] = useState<AlertLane>("fact_check");
  const [serverOpen, setServerOpen] = useState(false);
  const [draft, setDraft] = useState(view.url);

  useEffect(() => {
    setDraft(view.url);
  }, [view.url]);

  // Offline opens the server field so the address is one click from fixed.
  useEffect(() => {
    if (view.connection === "offline") {
      setServerOpen(true);
    } else if (view.connection === "open") {
      setServerOpen(false);
    }
  }, [view.connection]);

  const captureElsewhere =
    typeof tabId === "number" &&
    view.capture !== null &&
    view.capture.tabId !== tabId &&
    isActiveSession(view.panel.sessionState);

  return (
    <PanelView
      panel={view.panel}
      connection={view.connection}
      lane={lane}
      onLane={setLane}
      serverOpen={serverOpen}
      onToggleServer={() => setServerOpen((open) => !open)}
      draft={draft}
      onDraft={setDraft}
      onApplyUrl={() => {
        setDraft(draft.trim() || DEFAULT_BACKEND_URL);
        // The engine treats an empty address as the default and retries the same one.
        send({ cmd: "url", url: draft });
      }}
      onCapture={() => send({ cmd: "capture" })}
      onReplay={() => send({ cmd: "replay" })}
      onStop={() => send({ cmd: "stop" })}
      captureElsewhere={captureElsewhere}
      onMoveCapture={() => send({ cmd: "capture" })}
    />
  );
}
