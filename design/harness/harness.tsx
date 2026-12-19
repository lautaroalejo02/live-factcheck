// Dev-only page: the real panel components with hand-built state. Not part of the extension build.
// Query: ?scenario=listening|replaying|idle|stopped|offline|connecting|error|long|empty
//        &lane=fact_check|rhetoric|contradiction
import { StrictMode, useState } from "react";
import { createRoot } from "react-dom/client";

import type { AlertCard, AlertLane } from "../../extension/src/protocol";
import type { ConnectionState } from "../../extension/src/session";
import { COPY } from "../../extension/src/sidepanel/copy";
import { PanelView } from "../../extension/src/sidepanel/PanelView";
import { INITIAL_PANEL, type PanelState, type TranscriptLine } from "../../extension/src/sidepanel/state";
import "../../extension/src/sidepanel/styles.css";

const ipc = { title: "INDEC · Índice de precios al consumidor", url: "https://www.indec.gob.ar/indec/web/Nivel4-Tema-3-5-31" };
const census = { title: "INDEC · Censo 2022", url: "https://www.indec.gob.ar/indec/web/Nivel4-Tema-2-41-165" };
const names = ["Julia Ríos", "Martín Paz"];
const base = { type: "alert.card" as const, session_id: "s1" };

function fact(n: number, over: Partial<AlertCard>): AlertCard {
  return {
    ...base,
    alert_id: `f${n}`,
    lane: "fact_check",
    kind: "fact_check",
    speaker_id: "spk-0",
    speaker_label: names[0] as string,
    utterance_id: `u${n}`,
    quote: "",
    start_ms: 0,
    end_ms: 0,
    label: "",
    verdict: "uncertain",
    confidence: 0.9,
    explanation: "",
    ...over,
  };
}

const facts: AlertCard[] = [
  fact(1, {
    verdict: "uncertain", confidence: 0.58, speaker_id: "spk-1", speaker_label: names[1] as string,
    start_ms: 10 * 60e3 + 52e3, end_ms: 10 * 60e3 + 59e3,
    quote: "En este barrio ya viven cincuenta mil personas.",
    standalone_claim: "El barrio tiene 50.000 habitantes en la actualidad.",
    explanation: "El dato publicado corresponde a todo el municipio. No permite confirmar la cifra del barrio.",
    sources: [census], escalated: true, latency_ms: 2630,
  }),
  fact(2, {
    verdict: "misleading", confidence: 0.89,
    start_ms: 11 * 60e3 + 20e3, end_ms: 11 * 60e3 + 27e3,
    quote: "En enero bajaron los precios porque bajó la inflación.",
    standalone_claim: "El nivel general de precios cayó en enero de 2024.",
    explanation: "La inflación mensual pasó del 25,5% al 20,6%. Los precios siguieron subiendo, a un ritmo menor.",
    sources: [ipc], escalated: false, latency_ms: 970,
  }),
  fact(3, {
    verdict: "supported", confidence: 0.98, speaker_id: "spk-1", speaker_label: names[1] as string,
    start_ms: 11 * 60e3 + 46e3, end_ms: 11 * 60e3 + 53e3,
    quote: "Ya somos más de 46 millones.",
    standalone_claim: "La Argentina superó los 46 millones de habitantes en el Censo 2022.",
    explanation: "El recuento definitivo registró 46.234.830 habitantes.",
    sources: [census, { title: "Ministerio del Interior · Proyecciones de población con un título bastante largo para forzar el corte de línea", url: "https://example.org/proyecciones" }],
    escalated: true, latency_ms: 2120,
  }),
  fact(4, {
    verdict: "refuted", confidence: 0.96,
    start_ms: 12 * 60e3 + 8e3, end_ms: 12 * 60e3 + 14e3,
    quote: "En diciembre la inflación fue del dos por ciento.",
    standalone_claim: "El IPC nacional subió un 2% en diciembre de 2023.",
    explanation: "El INDEC registró una suba mensual del 25,5% en diciembre de 2023.",
    sources: [ipc], escalated: true, latency_ms: 0,
  }),
];
const rhetoric: AlertCard[] = [
  fact(5, {
    alert_id: "r1", lane: "rhetoric", kind: "dodged_question", verdict: "non_reply", confidence: 0.92,
    start_ms: 9 * 60e3 + 39e3, end_ms: 9 * 60e3 + 45e3,
    quote: "Lo importante es que volvamos a crecer.",
    explanation: "Le preguntaron cuánto costaría la obra. Dio un objetivo general sin mencionar el costo.",
  }),
  fact(6, {
    alert_id: "r2", lane: "rhetoric", kind: "fallacy", verdict: "false_dilemma", confidence: 0.87,
    speaker_id: "spk-1", speaker_label: names[1] as string,
    start_ms: 8 * 60e3 + 10e3, end_ms: 8 * 60e3 + 16e3,
    quote: "O aprobamos este proyecto o cerramos todas las escuelas.",
    explanation: "Presenta dos opciones como las únicas posibles sin explicar por qué descarta otras medidas.",
  }),
];
const contradiction: AlertCard[] = [
  fact(7, {
    alert_id: "c1", lane: "contradiction", kind: "possible_contradiction", verdict: "possible_contradiction",
    confidence: 0.84, start_ms: 9 * 60e3 + 2e3, end_ms: 9 * 60e3 + 8e3,
    quote: "Este año no vamos a subir el boleto.",
    related_quote: "En marzo de este año vamos a subir el boleto.", related_start_ms: 195e3, related_end_ms: 201e3,
    explanation: "Las dos respuestas se refieren al mismo año y al mismo servicio.",
  }),
];

function line(n: number, speaker: number, start: string, text: string, isFinal = true): TranscriptLine {
  const [m = 0, s = 0] = start.split(":").map(Number);
  return {
    utteranceId: isFinal ? `u${n}` : n === 0 ? "partial-current" : `partial-current-${n}`,
    speakerId: `spk-${speaker}`, speakerLabel: names[speaker] as string,
    startMs: (m * 60 + s) * 1000, endMs: (m * 60 + s + 4) * 1000, text, isFinal, revision: 1,
  };
}
const lines: TranscriptLine[] = [
  line(1, 0, "3:15", "En marzo de este año vamos a subir el boleto."),
  line(2, 1, "8:10", "O aprobamos este proyecto o cerramos todas las escuelas."),
  line(3, 0, "9:02", "Este año no vamos a subir el boleto."),
  line(4, 0, "9:39", "Lo importante es que volvamos a crecer."),
  line(5, 1, "10:52", "En este barrio ya viven cincuenta mil personas."),
  line(6, 0, "11:20", "En enero bajaron los precios porque bajó la inflación."),
  line(7, 1, "11:46", "Ya somos más de 46 millones."),
  line(8, 0, "12:08", "En diciembre la inflación fue del dos por ciento."),
  line(9, 1, "12:15", "¿Hablás de diciembre de 2023?"),
];
const partial = line(0, 0, "12:20", "Sí, de ese mes. Y si miramos el año", false);

const CAPTURE_ERROR = COPY.captureNotInvoked;

interface Scenario {
  connection: ConnectionState;
  panel: PanelState;
  serverOpen?: boolean;
}
function scenario(name: string): Scenario {
  const data = { alerts: [...facts, ...rhetoric, ...contradiction] };
  const populated = { ...data, lines };
  switch (name) {
    case "listening":
      return { connection: "open", panel: { ...INITIAL_PANEL, ...populated, lines: [...lines, partial], sessionState: "listening", detail: "Connected to Scribe. Expecting 16 kHz mono PCM." } };
    case "replaying":
      return { connection: "open", panel: { ...INITIAL_PANEL, ...populated, lines: [...lines, partial], sessionState: "replaying", detail: "Debate de ejemplo" } };
    case "stopped":
      return { connection: "open", panel: { ...INITIAL_PANEL, ...populated, sessionState: "stopped", detail: "replay complete" } };
    case "offline":
      return { connection: "offline", serverOpen: true, panel: INITIAL_PANEL };
    case "offline-results":
      return { connection: "offline", serverOpen: true, panel: { ...INITIAL_PANEL, ...populated, sessionState: "stopped", detail: "" } };
    case "connecting":
      return { connection: "connecting", panel: INITIAL_PANEL };
    case "error":
      return { connection: "open", panel: { ...INITIAL_PANEL, error: CAPTURE_ERROR } };
    case "empty":
      return { connection: "open", panel: INITIAL_PANEL };
    case "long": {
      const repeat = <T,>(items: T[], tag: (item: T, n: number) => T) => Array.from({ length: 12 }, (_, n) => items.map((item) => tag(item, n))).flat();
      return {
        connection: "open",
        panel: {
          ...INITIAL_PANEL,
          sessionState: "listening",
          detail: "Connected to Scribe. Expecting 16 kHz mono PCM.",
          alerts: repeat([...facts, ...rhetoric, ...contradiction], (a, n) => ({ ...a, alert_id: `${a.alert_id}-${n}` })),
          lines: [...repeat(lines, (l, n) => ({ ...l, utteranceId: `${l.utteranceId}-${n}` })), partial],
        },
      };
    }
    case "idle":
    default:
      return { connection: "open", panel: INITIAL_PANEL };
  }
}

function Harness() {
  const params = new URLSearchParams(location.search);
  const initial = scenario(params.get("scenario") ?? "idle");
  const [panel, setPanel] = useState(initial.panel);
  const [lane, setLane] = useState<AlertLane>((params.get("lane") as AlertLane | null) ?? "fact_check");
  const [serverOpen, setServerOpen] = useState(initial.serverOpen ?? false);
  const [draft, setDraft] = useState("ws://127.0.0.1:8787/ws/session");
  // Hooks for the scroll checks run from the screenshot script.
  Object.assign(window, {
    harness: {
      addAlert: (alert: AlertCard) => setPanel((p) => ({ ...p, alerts: [...p.alerts, alert] })),
      addLine: (l: TranscriptLine) => setPanel((p) => ({ ...p, lines: [...p.lines, l] })),
      reviseLast: (text: string) =>
        setPanel((p) => ({ ...p, lines: p.lines.map((l, i) => (i === p.lines.length - 1 ? { ...l, text, revision: l.revision + 1 } : l)) })),
      sample: { facts, rhetoric, contradiction, line, partial },
    },
  });
  return (
    <PanelView
      panel={panel}
      connection={initial.connection}
      lane={lane}
      onLane={setLane}
      serverOpen={serverOpen}
      onToggleServer={() => setServerOpen((o) => !o)}
      draft={draft}
      onDraft={setDraft}
      onApplyUrl={() => undefined}
      onCapture={() => undefined}
      onReplay={() => undefined}
      onStop={() => undefined}
    />
  );
}

createRoot(document.getElementById("root") as HTMLElement).render(
  <StrictMode>
    <Harness />
  </StrictMode>,
);
