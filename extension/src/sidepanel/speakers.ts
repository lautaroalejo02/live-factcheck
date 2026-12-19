import type { AlertCard } from "../protocol";
import type { TranscriptLine } from "./state";

/** Square, circle, triangle, diamond. Each voice gets one by canonical speaker id. */
export const VOICE_SYMBOLS = 4;

/**
 * Index of each canonical speaker id, in order of first appearance: transcript
 * lines first, then any speaker only the cards know. Lines and cards carry ids
 * that `applyEvent` already rewrote after a merge, so a merged voice keeps one symbol.
 */
export function voiceIndexes(lines: TranscriptLine[], alerts: AlertCard[]): Map<string, number> {
  const indexes = new Map<string, number>();
  const add = (id: string | undefined) => {
    if (id && !indexes.has(id)) {
      indexes.set(id, indexes.size % VOICE_SYMBOLS);
    }
  };
  for (const line of lines) {
    add(line.speakerId);
  }
  for (const alert of alerts) {
    add(alert.speaker_id);
  }
  return indexes;
}
