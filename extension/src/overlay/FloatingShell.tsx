import type { PointerEvent as ReactPointerEvent, ReactNode } from "react";

import { COPY, sessionLabel } from "../sidepanel/copy";
import { MarkIcon, WaveIcon } from "../sidepanel/icons";
import { CloseIcon, GripIcon, MinimizeIcon } from "./icons";

/**
 * Presentational frame of the floating widget: a draggable header with collapse and
 * close, or a compact pill when collapsed. The panel body comes in as `children`.
 * Positioning lives in `host.ts`; this only reports drags.
 */
export function FloatingShell({
  collapsed,
  sessionState,
  active,
  alertCount,
  onCollapse,
  onExpand,
  onClose,
  onDragStart,
  children,
}: {
  collapsed: boolean;
  sessionState: string;
  active: boolean;
  alertCount: number;
  onCollapse: () => void;
  onExpand: () => void;
  onClose: () => void;
  /** Resolves to true when the pointer moved, so the pill can ignore the trailing click. */
  onDragStart: (event: ReactPointerEvent<HTMLElement>) => Promise<boolean>;
  children: ReactNode;
}) {
  if (collapsed) {
    return (
      <div className="lfc-pill" data-active={active}>
        <button
          type="button"
          className="lfc-pill-main"
          aria-label={`${COPY.overlay.expand}: ${sessionLabel(sessionState)}`}
          onPointerDown={(event) => {
            const target = event.currentTarget;
            void onDragStart(event).then((moved) => {
              if (moved) {
                target.dataset["dragged"] = "true";
              }
            });
          }}
          onClick={(event) => {
            const target = event.currentTarget;
            if (target.dataset["dragged"]) {
              delete target.dataset["dragged"];
              return;
            }
            onExpand();
          }}
        >
          {active ? <WaveIcon /> : <MarkIcon />}
          <span>{sessionLabel(sessionState)}</span>
          {alertCount > 0 ? <span className="count">{alertCount}</span> : null}
        </button>
        <button type="button" className="lfc-icon" aria-label={COPY.overlay.close} onClick={onClose}>
          <CloseIcon />
        </button>
      </div>
    );
  }
  return (
    <section className="lfc-card" role="dialog" aria-label={COPY.overlay.region}>
      <div
        className="lfc-bar"
        onPointerDown={(event) => {
          if ((event.target as Element).closest("button")) {
            return;
          }
          void onDragStart(event);
        }}
      >
        <span className="lfc-grip" title={COPY.overlay.drag}>
          <GripIcon />
        </span>
        <button type="button" className="lfc-icon" aria-label={COPY.overlay.collapse} onClick={onCollapse}>
          <MinimizeIcon />
        </button>
        <button type="button" className="lfc-icon" aria-label={COPY.overlay.close} onClick={onClose}>
          <CloseIcon />
        </button>
      </div>
      <div className="lfc-body">{children}</div>
    </section>
  );
}
