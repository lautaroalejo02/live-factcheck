import { useState } from "react";

import { INITIAL_CONTROLLER, isActiveSession } from "../bridge/controllerState";
import { useController } from "../bridge/useController";
import { COPY } from "../sidepanel/copy";
import { ConnectedPanel } from "../views/ConnectedPanel";
import { FloatingShell } from "./FloatingShell";
import type { OverlayHost } from "./host";

/** Glue for the floating widget: engine replica, shell state, and the host box. */
export function OverlayApp({
  host,
  initialCollapsed,
  onClose,
}: {
  host: OverlayHost;
  initialCollapsed: boolean;
  onClose: () => void;
}) {
  const controller = useController();
  const [collapsed, setCollapsed] = useState(initialCollapsed);
  const state = controller.state ?? INITIAL_CONTROLLER;

  if (!controller.alive) {
    return (
      <div className="lfc-pill lfc-dead" role="alert">
        <span>{COPY.overlay.reload}</span>
      </div>
    );
  }

  function collapse(next: boolean) {
    setCollapsed(next);
    host.setCollapsed(next);
  }

  return (
    <FloatingShell
      collapsed={collapsed}
      sessionState={state.panel.sessionState}
      active={isActiveSession(state.panel.sessionState)}
      alertCount={state.panel.alerts.length}
      onCollapse={() => collapse(true)}
      onExpand={() => collapse(false)}
      onClose={onClose}
      onDragStart={(event) => host.drag(event.nativeEvent, event.currentTarget)}
    >
      <ConnectedPanel controller={controller} />
    </FloatingShell>
  );
}
