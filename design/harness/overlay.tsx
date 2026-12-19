// Dev-only page: the real overlay bundle entry (host, view replica, shell) over a fake video
// page, with a fake `chrome` runtime. Not part of the extension build.
// Query: ?scenario=live|pill|idle|empty|replay|arrival|merge|stopped|offline|offline-results|
//        connecting|error|server-error|elsewhere|long   &lane=rhetoric|contradiction   &reset=1
import { dispatch, dropPorts, engineState, onCommand, setTabId, snapshot } from "./chrome-shim";
import { contradiction, facts, line, lines, names, partial, rhetoric } from "./sample";
import { INITIAL_CONTROLLER } from "../../extension/src/bridge/controllerState";
import type { ControllerState } from "../../extension/src/bridge/messages";
import type { AlertCard, ServerEvent, TranscriptDelta } from "../../extension/src/protocol";
import { COPY } from "../../extension/src/sidepanel/copy";
import { INITIAL_PANEL, type TranscriptLine } from "../../extension/src/sidepanel/state";
import "../../extension/src/overlay/main";

const SESSION = "s1";
const status = (state: "idle" | "listening" | "replaying" | "stopped" | "error", detail = ""): ServerEvent => ({
  type: "session.status",
  session_id: SESSION,
  state,
  detail,
});

function delta(l: TranscriptLine): TranscriptDelta {
  return {
    type: "transcript.delta",
    session_id: SESSION,
    utterance_id: l.utteranceId,
    speaker_id: l.speakerId,
    speaker_label: l.speakerLabel,
    start_ms: l.startMs,
    end_ms: l.endMs,
    text: l.text,
    is_final: l.isFinal,
    revision: l.revision,
  };
}

function base(over: Partial<ControllerState> = {}): ControllerState {
  return { ...INITIAL_CONTROLLER, connection: "open", ...over };
}

function populated(sessionState: string, extra: Partial<ControllerState["panel"]> = {}): ControllerState {
  return base({
    panel: {
      ...INITIAL_PANEL,
      sessionState,
      detail: "",
      alerts: [...facts, ...rhetoric, ...contradiction],
      lines,
      ...extra,
    },
  });
}

const timers: number[] = [];
function later(ms: number, fn: () => void): void {
  timers.push(window.setTimeout(fn, ms));
}

function apply(name: string): void {
  timers.splice(0).forEach(clearTimeout);
  setTabId(1);
  switch (name) {
    case "idle":
      snapshot(base());
      break;
    case "empty":
      snapshot(base({ panel: { ...INITIAL_PANEL, sessionState: "listening" } }));
      break;
    case "replay":
      snapshot(populated("replaying", { lines: [...lines, partial] }));
      break;
    case "stopped":
      snapshot(populated("stopped"));
      break;
    case "offline":
      snapshot(base({ connection: "offline" }));
      break;
    case "offline-results":
      snapshot({ ...populated("stopped"), connection: "offline" });
      break;
    case "connecting":
      snapshot(base({ connection: "connecting" }));
      break;
    case "error":
      snapshot(base({ panel: { ...INITIAL_PANEL, error: COPY.captureNotInvoked } }));
      break;
    case "server-error":
      snapshot(
        base({
          panel: { ...INITIAL_PANEL, sessionState: "error", detail: "ElevenLabs rejected the key (401).", error: "provider_error: unauthorized" },
        }),
      );
      break;
    case "elsewhere":
      snapshot({ ...populated("listening", { lines: [...lines, partial] }), capture: { tabId: 99, title: "Otra pestaña" } });
      break;
    case "arrival": {
      snapshot(populated("listening", { alerts: [...facts.slice(0, 3), ...rhetoric, ...contradiction], lines: [...lines, partial] }));
      // Like the mock: the reader starts one card down, so the new check arrives off screen.
      later(250, () => {
        const feed = document.querySelector("live-factcheck-overlay")?.shadowRoot?.querySelector<HTMLElement>(".lfc-feed");
        const second = feed?.querySelectorAll<HTMLElement>(".card")[1];
        if (feed && second) {
          feed.scrollTop = second.offsetTop - feed.querySelector<HTMLElement>(".card")!.offsetTop;
        }
      });
      later(1400, () => dispatch({ type: "event", event: facts[3] as AlertCard }));
      break;
    }
    case "merge": {
      // A third voice that is really Martín Paz, merged into him after 2.2 s.
      const third = (l: TranscriptLine): TranscriptLine => ({ ...l, speakerId: "spk-2", speakerLabel: "Voz 3" });
      const recent = lines.slice(-2).map(third);
      const alerts = [...facts, ...rhetoric, ...contradiction].map((a) =>
        a.alert_id === "f3" ? { ...a, speaker_id: "spk-2", speaker_label: "Voz 3" } : a,
      );
      snapshot(populated("listening", { alerts, lines: [...lines.slice(0, -2), ...recent, partial] }));
      later(2200, () =>
        dispatch({
          type: "event",
          event: {
            type: "speakers.merged",
            session_id: SESSION,
            merges: [{ from_speaker_id: "spk-2", to_speaker_id: "spk-1", to_speaker_label: names[1] as string }],
          },
        }),
      );
      break;
    }
    case "long": {
      const repeat = (items: AlertCard[]) =>
        Array.from({ length: 12 }, (_, n) => items.map((a) => ({ ...a, alert_id: `${a.alert_id}-${n}` }))).flat();
      snapshot(
        populated("listening", {
          alerts: repeat([...facts, ...rhetoric, ...contradiction]),
          lines: [
            ...Array.from({ length: 6 }, (_, n) => lines.map((l) => ({ ...l, utteranceId: `${l.utteranceId}-${n}` }))).flat(),
            partial,
          ],
        }),
      );
      break;
    }
    case "pill":
    case "live":
    default:
      snapshot(populated("listening", { lines: [...lines, partial] }));
  }
}

onCommand((command) => {
  switch (command.cmd) {
    case "capture":
      dispatch({ type: "capture", capture: { tabId: 1, title: "Debate" } });
      dispatch({ type: "event", event: status("listening") });
      break;
    case "replay":
      dispatch({ type: "event", event: status("replaying") });
      lines.slice(0, 5).forEach((l, n) => later(300 * (n + 1), () => dispatch({ type: "event", event: delta(l) })));
      [...facts, ...rhetoric, ...contradiction].forEach((a, n) => later(500 * (n + 1), () => dispatch({ type: "event", event: a })));
      later(4500, () => dispatch({ type: "event", event: status("stopped", "replay complete") }));
      break;
    case "stop":
      timers.splice(0).forEach(clearTimeout);
      dispatch({ type: "event", event: status("stopped") });
      break;
    case "url":
      dispatch({ type: "url", url: command.url.trim() || INITIAL_CONTROLLER.url });
      break;
    default:
  }
});

const scenario = new URLSearchParams(location.search).get("scenario") ?? "live";
// Applied before the overlay connects, like a real engine whose snapshot already holds the session:
// the first state is the unread baseline, so a later snapshot would count every card as new.
apply(scenario);

type OverlayHandle = { toggle: () => boolean };
Object.assign(window, {
  harness: {
    apply,
    dispatch,
    snapshot,
    state: () => engineState,
    toggle: () => (globalThis as unknown as { __liveFactcheckOverlay?: OverlayHandle }).__liveFactcheckOverlay?.toggle(),
    drop: dropPorts,
    sample: { facts, rhetoric, contradiction, lines, partial, line, names },
    delta,
  },
});
