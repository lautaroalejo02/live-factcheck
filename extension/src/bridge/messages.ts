/**
 * Messages between extension contexts. The wire protocol to the backend lives in
 * `protocol.ts`; this module is only the in-browser plumbing.
 *
 *   overlay / side panel  --port "lfc-ui"-->      service worker  --port "lfc-engine"-->  offscreen engine
 *   overlay / side panel  <--snapshot, actions--  service worker  <--snapshot, actions--  offscreen engine
 *
 * The offscreen engine owns the backend socket, the tab capture, and the state.
 * Views hold a replica: a snapshot on attach, then the same actions the engine applied.
 */
import type { ServerEvent } from "../protocol";
import type { ConnectionState } from "../session";
import type { PanelState } from "../sidepanel/state";

export const UI_PORT = "lfc-ui";
export const ENGINE_PORT = "lfc-engine";
export const OFFSCREEN_PATH = "offscreen.html";

/** The tab whose audio is being captured. */
export interface CaptureInfo {
  tabId: number;
  title: string;
}

/** Everything a view needs to render. Owned by the offscreen engine. */
export interface ControllerState {
  panel: PanelState;
  connection: ConnectionState;
  url: string;
  capture: CaptureInfo | null;
}

/** One state transition. The engine and every view run it through `applyAction`. */
export type Action =
  | { type: "event"; event: ServerEvent }
  | { type: "panel.reset" }
  | { type: "panel.error"; message: string | null }
  | { type: "connection"; state: ConnectionState }
  | { type: "url"; url: string }
  | { type: "capture"; capture: CaptureInfo | null };

/** A full replica. `seq` is the number of the last action already folded in. */
export interface Snapshot {
  kind: "snapshot";
  seq: number;
  state: ControllerState;
  /** Port id of the one view that asked. Absent means every view. */
  to?: string;
}

/** Consecutive actions; `first` is the seq of `actions[0]`. */
export interface ActionBatch {
  kind: "actions";
  first: number;
  actions: Action[];
}

/** Service worker to a view, right after it connects. `tabId` is null in the side panel. */
export interface Hello {
  kind: "hello";
  tabId: number | null;
}

export type EngineMessage = Snapshot | ActionBatch;
export type ViewMessage = Hello | Snapshot | ActionBatch;

/** View to service worker. */
export type ViewCommand =
  | { cmd: "snapshot" }
  /** Capture the view's own tab (the overlay's tab, or the active tab for the side panel). */
  | { cmd: "capture" }
  | { cmd: "stop" }
  | { cmd: "replay" }
  | { cmd: "url"; url: string }
  | { cmd: "retry" };

/** Service worker to the offscreen engine. */
export type EngineCommand =
  | { cmd: "attach"; to: string }
  | { cmd: "snapshot"; to: string }
  | { cmd: "capture.start"; tabId: number; title: string; streamId: string }
  | { cmd: "capture.fail"; error: string }
  | { cmd: "stop" }
  | { cmd: "replay" }
  | { cmd: "url"; url: string }
  | { cmd: "retry" }
  | { cmd: "tab.gone"; tabId: number };
