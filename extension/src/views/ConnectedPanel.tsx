import { useEffect, useState } from "react";

import { INITIAL_CONTROLLER, isActiveSession } from "../bridge/controllerState";
import type { Controller } from "../bridge/useController";
import { DEFAULT_BACKEND_URL, type AlertLane } from "../protocol";
import { PanelView, type PanelViewProps } from "../sidepanel/PanelView";

interface PanelOptions {
  /** Lane to open on. The overlay passes the one the reader last had. */
  initialLane?: AlertLane;
  /** Called when the reader picks a lane, so a view that unmounts can remember it. */
  onLaneChange?: (lane: AlertLane) => void;
}

/**
 * Glue between the engine replica and a presentational view. Holds only view-local
 * state (selected lane, server field). Shared by the overlay and the side panel.
 */
export function usePanelViewProps(controller: Controller, options: PanelOptions = {}): PanelViewProps {
  const { state, tabId, send } = controller;
  const view = state ?? INITIAL_CONTROLLER;
  const [lane, setLane] = useState<AlertLane>(options.initialLane ?? "fact_check");
  const [serverOpen, setServerOpen] = useState(false);
  const [draft, setDraft] = useState(view.url);
  const { onLaneChange } = options;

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

  return {
    panel: view.panel,
    connection: view.connection,
    lane,
    onLane: (next) => {
      setLane(next);
      onLaneChange?.(next);
    },
    serverOpen,
    onToggleServer: () => setServerOpen((open) => !open),
    draft,
    onDraft: setDraft,
    onApplyUrl: () => {
      setDraft(draft.trim() || DEFAULT_BACKEND_URL);
      // The engine treats an empty address as the default and retries the same one.
      send({ cmd: "url", url: draft });
    },
    onCapture: () => send({ cmd: "capture" }),
    onReplay: () => send({ cmd: "replay" }),
    onStop: () => send({ cmd: "stop" }),
    captureElsewhere,
    onMoveCapture: () => send({ cmd: "capture" }),
  };
}

export function ConnectedPanel({ controller }: { controller: Controller }) {
  return <PanelView {...usePanelViewProps(controller)} />;
}
