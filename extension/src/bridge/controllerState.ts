import { DEFAULT_BACKEND_URL } from "../protocol";
import { INITIAL_PANEL, applyEvent } from "../sidepanel/state";
import type { Action, ControllerState } from "./messages";

export const INITIAL_CONTROLLER: ControllerState = {
  panel: INITIAL_PANEL,
  // Never "offline" before the first attempt, so a view does not flash the failure alert.
  connection: "connecting",
  url: DEFAULT_BACKEND_URL,
  capture: null,
};

/** Pure. The engine and every view replica fold the same actions through this. */
export function applyAction(state: ControllerState, action: Action): ControllerState {
  switch (action.type) {
    case "event": {
      const panel = applyEvent(state.panel, action.event);
      return panel === state.panel ? state : { ...state, panel };
    }
    case "panel.reset":
      return { ...state, panel: INITIAL_PANEL };
    case "panel.error":
      return { ...state, panel: { ...state.panel, error: action.message } };
    case "connection":
      return { ...state, connection: action.state };
    case "url":
      return { ...state, url: action.url };
    case "capture":
      return { ...state, capture: action.capture };
    default:
      return state;
  }
}

function isPartialDelta(action: Action | undefined): action is Extract<Action, { type: "event" }> & {
  event: { type: "transcript.delta"; is_final: false };
} {
  return action?.type === "event" && action.event.type === "transcript.delta" && !action.event.is_final;
}

/**
 * Append `action` to a pending batch, dropping a partial transcript revision that the
 * new one replaces outright. Only adjacent revisions of the same utterance collapse:
 * the later one lands on the same line position and drops a superset of what the
 * earlier one dropped, so the folded state is identical.
 */
export function pushCoalesced(queue: Action[], action: Action): boolean {
  const last = queue[queue.length - 1];
  if (
    isPartialDelta(action) &&
    isPartialDelta(last) &&
    last.event.utterance_id === action.event.utterance_id &&
    action.event.revision >= last.event.revision
  ) {
    queue[queue.length - 1] = action;
    return true;
  }
  queue.push(action);
  return false;
}

/** The server status words that mean a session is running. */
export function isActiveSession(state: string): boolean {
  return state === "listening" || state === "replaying";
}
