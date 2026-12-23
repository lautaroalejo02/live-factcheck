import type { AlertCard, ServerEvent, SpeakerMergeEntry, TranscriptDelta } from "../protocol";
import { COPY } from "./copy";

export interface TranscriptLine {
  utteranceId: string;
  speakerId: string;
  speakerLabel: string;
  startMs: number;
  endMs: number;
  text: string;
  isFinal: boolean;
  revision: number;
}

export interface PanelState {
  sessionState: string;
  detail: string;
  error: string | null;
  lines: TranscriptLine[];
  alerts: AlertCard[];
}

export const INITIAL_PANEL: PanelState = {
  sessionState: "idle",
  detail: COPY.idleDetail,
  error: null,
  lines: [],
  alerts: [],
};

export function applyEvent(state: PanelState, event: ServerEvent): PanelState {
  switch (event.type) {
    case "session.status":
      if (event.state === "replaying") {
        return {
          ...state,
          sessionState: event.state,
          detail: event.detail ?? "",
          error: null,
          lines: [],
          alerts: [],
        };
      }
      return { ...state, sessionState: event.state, detail: event.detail ?? "", error: event.state === "error" ? state.error : null };
    case "error":
      return { ...state, error: `${event.code}: ${event.message}` };
    case "transcript.delta":
      return { ...state, lines: upsertLine(dropFinishedPartial(state.lines, event), event) };
    case "speakers.merged":
      return {
        ...state,
        lines: applyMergesToLines(state.lines, event.merges),
        alerts: applyMergesToAlerts(state.alerts, event.merges),
      };
    case "speakers.renamed":
      return {
        ...state,
        lines: state.lines.map((line) => {
          const name = event.names[line.speakerId];
          return name ? { ...line, speakerLabel: name } : line;
        }),
        alerts: state.alerts.map((alert) => {
          const name = event.names[alert.speaker_id];
          return name ? { ...alert, speaker_label: name } : alert;
        }),
      };
    case "alert.card":
      if (state.alerts.some((alert) => alert.alert_id === event.alert_id)) {
        return state;
      }
      return { ...state, alerts: [...state.alerts, event] };
    case "audio.ack":
      return state;
    default:
      return state;
  }
}

// Scribe partials use stable ids: `partial-current` for the first speaker in the
// open segment and `partial-current-N` for each later speaker. Final turns arrive
// under their own segment ids. So a final delta ends every partial line, and a new
// first partial ends the later partial lines of the snapshot before it.
const PARTIAL_ID = "partial-current";

function isPartialLine(line: TranscriptLine): boolean {
  return line.utteranceId === PARTIAL_ID || line.utteranceId.startsWith(`${PARTIAL_ID}-`);
}

function dropFinishedPartial(lines: TranscriptLine[], event: TranscriptDelta): TranscriptLine[] {
  if (event.is_final) {
    return lines.some(isPartialLine) ? lines.filter((line) => !isPartialLine(line)) : lines;
  }
  if (event.utterance_id === PARTIAL_ID) {
    const stale = (line: TranscriptLine) => isPartialLine(line) && line.utteranceId !== PARTIAL_ID;
    return lines.some(stale) ? lines.filter((line) => !stale(line)) : lines;
  }
  return lines;
}

function upsertLine(lines: TranscriptLine[], event: TranscriptDelta): TranscriptLine[] {
  const next: TranscriptLine = {
    utteranceId: event.utterance_id,
    speakerId: event.speaker_id,
    speakerLabel: event.speaker_label,
    startMs: event.start_ms,
    endMs: event.end_ms,
    text: event.text,
    isFinal: event.is_final,
    revision: event.revision,
  };
  const index = lines.findIndex((line) => line.utteranceId === next.utteranceId);
  if (index < 0) {
    return [...lines, next];
  }
  const current = lines[index];
  if (!current || event.revision < current.revision) {
    return lines;
  }
  const copy = lines.slice();
  copy[index] = next;
  return copy;
}

function applyMergesToLines(lines: TranscriptLine[], merges: SpeakerMergeEntry[]): TranscriptLine[] {
  return merges.reduce((current, merge) => {
    return current.map((line) => {
      if (line.speakerId !== merge.from_speaker_id && line.speakerId !== merge.to_speaker_id) {
        return line;
      }
      const speakerId = line.speakerId === merge.from_speaker_id ? merge.to_speaker_id : line.speakerId;
      const speakerLabel =
        merge.to_speaker_label && speakerId === merge.to_speaker_id ? merge.to_speaker_label : line.speakerLabel;
      return { ...line, speakerId, speakerLabel };
    });
  }, lines);
}

function applyMergesToAlerts(alerts: AlertCard[], merges: SpeakerMergeEntry[]): AlertCard[] {
  return merges.reduce((current, merge) => {
    return current.map((alert) => {
      const speakerId = alert.speaker_id === merge.from_speaker_id ? merge.to_speaker_id : alert.speaker_id;
      const related =
        alert.related_speaker_id === merge.from_speaker_id ? merge.to_speaker_id : alert.related_speaker_id;
      const speakerLabel =
        merge.to_speaker_label && speakerId === merge.to_speaker_id ? merge.to_speaker_label : alert.speaker_label;
      return { ...alert, speaker_id: speakerId, speaker_label: speakerLabel, related_speaker_id: related };
    });
  }, alerts);
}
