import { useCallback, useMemo, useState } from "react";

import { useController } from "../bridge/useController";
import { COPY } from "../sidepanel/copy";
import { usePanelViewProps } from "../views/ConnectedPanel";
import { FloatingShell } from "./FloatingShell";
import type { OverlayHost } from "./host";
import type { ViewMemory } from "./memory";
import { useUnread } from "./unread";

/** Glue for the floating widget: engine replica, shell state, and the host box. */
export function OverlayApp({
  host,
  memory,
  onClose,
}: {
  host: OverlayHost;
  /** What the reader keeps across a hide: lane, size, scroll positions, seen cards. */
  memory: ViewMemory;
  onClose: () => void;
}) {
  const controller = useController();
  const [collapsed, setCollapsed] = useState(memory.collapsed);
  const view = usePanelViewProps(controller, {
    initialLane: memory.lane,
    onLaneChange: (lane) => {
      memory.lane = lane;
    },
  });
  const factIds = useMemo(
    () => view.panel.alerts.filter((alert) => alert.lane === "fact_check").map((alert) => alert.alert_id),
    [view.panel.alerts],
  );
  const { unread, markViewed } = useUnread(memory, factIds, controller.state !== null);

  const collapse = useCallback(
    (next: boolean) => {
      memory.collapsed = next;
      setCollapsed(next);
      host.setCollapsed(next);
    },
    [host, memory],
  );

  if (!controller.alive) {
    return (
      <section className="lfc-shell lfc-dead" data-collapsed="true" role="alert" lang="es-AR" dir="ltr">
        <p>{COPY.overlay.reload}</p>
      </section>
    );
  }

  return (
    <FloatingShell
      view={view}
      collapsed={collapsed}
      ready={controller.state !== null}
      unread={unread}
      laneViews={memory.views}
      onViewedTop={markViewed}
      onCollapse={() => collapse(true)}
      onExpand={() => collapse(false)}
      onClose={onClose}
      onDragStart={(event) => {
        void host.drag(event.nativeEvent, event.currentTarget);
      }}
      onNudge={(dx, dy) => host.nudge(dx, dy)}
    />
  );
}
