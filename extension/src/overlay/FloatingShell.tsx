import { useEffect, useMemo, useRef, type KeyboardEvent, type PointerEvent as ReactPointerEvent } from "react";

import type { AlertLane } from "../protocol";
import type { LaneView } from "../sidepanel/AlertList";
import { verdictSymbol } from "../sidepanel/Cards";
import { COPY, verdictLabel } from "../sidepanel/copy";
import { ChevronIcon, MarkIcon, OutIcon, StopIcon } from "../sidepanel/icons";
import type { PanelViewProps } from "../sidepanel/PanelView";
import { voiceIndexes } from "../sidepanel/speakers";
import { Controls, SERVER_ID } from "./Controls";
import { CloseIcon, MinimizeIcon } from "./icons";
import { LaneFeed } from "./LaneFeed";
import { latestFact, monitorStatus } from "./status";
import { TranscriptDock } from "./TranscriptDock";

const NUDGE_PX = 10;
const NUDGE_SHIFT_PX = 40;

export interface FloatingShellProps {
  view: PanelViewProps;
  collapsed: boolean;
  /** The engine's first state has arrived; before that the lists are empty placeholders. */
  ready: boolean;
  /** Fact-check cards the reader has not had in view. */
  unread: number;
  /** Per-lane reader positions; owned by the caller so they outlive a hide. */
  laneViews: Record<AlertLane, LaneView>;
  onViewedTop: () => void;
  onCollapse: () => void;
  onExpand: () => void;
  onClose: () => void;
  /** A primary pointer went down on the header: start moving the box. */
  onDragStart: (event: ReactPointerEvent<HTMLElement>) => void;
  onNudge: (dx: number, dy: number) => void;
}

/**
 * The floating monitor as a function of state: a 44 px status pill when minimized, a
 * card with header, controls, lanes and a transcript strip when expanded. Both sizes
 * share one header and one DOM, so the feed keeps its state while minimized. Placement
 * lives in `host.ts`; this component only reports drags and nudges.
 */
export function FloatingShell({
  view,
  collapsed,
  ready,
  unread,
  laneViews,
  onViewedTop,
  onCollapse,
  onExpand,
  onClose,
  onDragStart,
  onNudge,
}: FloatingShellProps) {
  const { panel, connection } = view;
  const status = monitorStatus(panel, connection);
  const voices = useMemo(() => voiceIndexes(panel.lines, panel.alerts), [panel.lines, panel.alerts]);
  const latest = latestFact(panel.alerts);
  const statusRef = useRef<HTMLButtonElement>(null);
  const expandRef = useRef<HTMLButtonElement>(null);
  const collapseRef = useRef<HTMLButtonElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const focusServer = useRef(false);
  const firstRender = useRef(true);

  // After a size change the button that was clicked is gone; its counterpart takes focus.
  useEffect(() => {
    if (firstRender.current) {
      firstRender.current = false;
      return;
    }
    (collapsed ? expandRef : collapseRef).current?.focus();
  }, [collapsed]);

  // The field takes focus only when the reader opened it, not when offline opens it.
  useEffect(() => {
    if (view.serverOpen && !collapsed && focusServer.current) {
      inputRef.current?.focus();
    }
    focusServer.current = false;
  }, [view.serverOpen, collapsed]);

  function onStatus() {
    focusServer.current = !view.serverOpen || collapsed;
    if (collapsed) {
      onExpand();
      if (!view.serverOpen) {
        view.onToggleServer();
      }
      return;
    }
    view.onToggleServer();
  }

  function onHandleKey(event: KeyboardEvent<HTMLButtonElement>) {
    const step = event.shiftKey ? NUDGE_SHIFT_PX : NUDGE_PX;
    const delta = {
      ArrowUp: [0, -step],
      ArrowDown: [0, step],
      ArrowLeft: [-step, 0],
      ArrowRight: [step, 0],
    }[event.key];
    if (delta) {
      event.preventDefault();
      onNudge(delta[0] ?? 0, delta[1] ?? 0);
    }
  }

  const lastLabel = latest ? `${COPY.overlay.lastVerdict}: ${verdictLabel(latest.verdict)}` : COPY.overlay.noVerdict;
  const expandLabel = `${COPY.overlay.expand} · ${COPY.overlay.newChecks}: ${unread} · ${lastLabel}`;
  const symbol = latest ? verdictSymbol(latest.verdict) : null;
  const serverTitle = `${COPY.backend} · ${status.connectionLabel}`;

  return (
    <section
      className="lfc-shell"
      aria-label={COPY.overlay.region}
      lang="es-AR"
      dir="ltr"
      data-collapsed={collapsed}
      data-tone={status.tone}
      data-warning={status.warning}
    >
      <header
        className="lfc-header"
        onPointerDown={(event) => {
          if (event.button !== 0 || !event.isPrimary) {
            return;
          }
          // Only the mark and the free space move the box; every other control is a plain button.
          if ((event.target as Element).closest("button:not(.lfc-handle)")) {
            return;
          }
          onDragStart(event);
        }}
      >
        <button
          type="button"
          className="lfc-handle"
          aria-label={COPY.overlay.handle}
          title={COPY.overlay.drag}
          onKeyDown={onHandleKey}
        >
          <MarkIcon />
        </button>
        <button
          ref={statusRef}
          type="button"
          className="lfc-status"
          aria-expanded={!collapsed && view.serverOpen}
          aria-controls={SERVER_ID}
          aria-label={`${status.label} · ${serverTitle}`}
          title={serverTitle}
          onClick={onStatus}
        >
          <span className="lfc-dot" aria-hidden="true" />
          <span className="lfc-status-text">{status.label}</span>
          <ChevronIcon />
        </button>
        {/* Polite announcement of session changes; the status button itself is not a live region. */}
        <span className="sr-only" role="status">
          {status.label}
        </span>
        {collapsed ? (
          <button
            ref={expandRef}
            type="button"
            className="lfc-expand"
            aria-label={expandLabel}
            title={expandLabel}
            onClick={onExpand}
          >
            <span className="lfc-unread" data-zero={unread === 0}>
              {unread}
            </span>
            {symbol ? <span className={`verdict lfc-glyph ${symbol.tone}`.trim()}>{symbol.icon}</span> : null}
            <OutIcon />
          </button>
        ) : (
          <>
            {status.active ? (
              <button type="button" className="lfc-stop" onClick={view.onStop}>
                <StopIcon />
                {COPY.stop}
              </button>
            ) : null}
            <button
              ref={collapseRef}
              type="button"
              className="lfc-icon"
              aria-label={COPY.overlay.collapse}
              title={COPY.overlay.collapse}
              onClick={onCollapse}
            >
              <MinimizeIcon />
            </button>
            <button
              type="button"
              className="lfc-icon"
              aria-label={COPY.overlay.close}
              title={COPY.overlay.close}
              onClick={onClose}
            >
              <CloseIcon />
            </button>
          </>
        )}
      </header>
      <Controls
        view={view}
        status={status}
        inputRef={inputRef}
        onServerDone={() => {
          if (view.serverOpen) {
            view.onToggleServer();
          }
          statusRef.current?.focus();
        }}
      />
      <LaneFeed
        alerts={panel.alerts}
        lane={view.lane}
        onLane={view.onLane}
        voices={voices}
        visible={!collapsed}
        ready={ready}
        unread={unread}
        views={laneViews}
        onViewedTop={onViewedTop}
      />
      <TranscriptDock lines={panel.lines} voices={voices} />
    </section>
  );
}
