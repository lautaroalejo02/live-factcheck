/** Wire types. Keep in lockstep with `backend/src/live_factcheck/protocol.py`. */

export interface SourceLink {
  title: string;
  url: string;
}

export interface TranscriptDelta {
  type: "transcript.delta";
  session_id: string;
  utterance_id: string;
  speaker_id: string;
  speaker_label: string;
  start_ms: number;
  end_ms: number;
  text: string;
  is_final: boolean;
  revision: number;
}

export interface SpeakerMergeEntry {
  from_speaker_id: string;
  to_speaker_id: string;
  to_speaker_label?: string;
}

export interface SpeakersMerged {
  type: "speakers.merged";
  session_id: string;
  merges: SpeakerMergeEntry[];
  affected_utterance_ids?: string[];
}

export interface SpeakersRenamed {
  type: "speakers.renamed";
  session_id: string;
  names: Record<string, string>;
}

export type AlertLane = "fact_check" | "rhetoric" | "contradiction";
export type AlertKind = "fact_check" | "fallacy" | "dodged_question" | "possible_contradiction";

export interface AlertCard {
  type: "alert.card";
  session_id: string;
  alert_id: string;
  lane: AlertLane;
  kind: AlertKind;
  speaker_id: string;
  speaker_label: string;
  utterance_id: string;
  quote: string;
  start_ms: number;
  end_ms: number;
  label: string;
  verdict: string;
  confidence: number;
  explanation: string;
  sources?: SourceLink[];
  escalated?: boolean;
  standalone_claim?: string;
  latency_ms?: number;
  related_quote?: string;
  related_start_ms?: number;
  related_end_ms?: number;
  related_speaker_id?: string;
  related_utterance_id?: string;
}

export interface SessionStatus {
  type: "session.status";
  session_id?: string;
  state: "idle" | "listening" | "replaying" | "stopped" | "error";
  detail?: string;
}

export interface ErrorMessage {
  type: "error";
  session_id?: string;
  code: string;
  message: string;
}

export interface AudioAck {
  type: "audio.ack";
  session_id: string;
  seq: number;
  accepted_bytes: number;
}

export type ServerEvent =
  | SessionStatus
  | ErrorMessage
  | TranscriptDelta
  | SpeakersMerged
  | SpeakersRenamed
  | AlertCard
  | AudioAck;

export interface ReplayStart {
  type: "replay.start";
  fixture?: string;
  pace?: "instant" | "realtime";
  session_id?: string | null;
}

export interface SessionStart {
  type: "session.start";
  mode: "live" | "replay";
  sample_rate_hz: 16000;
  channels: 1;
  encoding: "pcm_s16le";
  session_id?: string | null;
}

export interface AudioChunk {
  type: "audio.chunk";
  session_id?: string | null;
  seq: number;
  timestamp_ms: number;
  pcm_base64: string;
}

export interface SessionStop {
  type: "session.stop";
  session_id?: string | null;
}

export type ClientMessage = ReplayStart | SessionStart | AudioChunk | SessionStop;

export const DEFAULT_BACKEND_URL = "ws://127.0.0.1:8787/ws/session";
