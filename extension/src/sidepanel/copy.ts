import type { AlertLane } from "../protocol";
import type { ConnectionState } from "../session";

export const COPY = {
  kicker: "Monitor local",
  title: "Fact-check en vivo",
  backend: "Servidor",
  replay: "Reproducir ejemplo",
  capture: "Capturar pestaña",
  stop: "Detener",
  footer: "El audio y las claves quedan en esta máquina. El ejemplo no gasta créditos.",
  transcript: "Transcripción",
  transcriptEmpty: "La transcripción aparece acá. Si dos voces son la misma persona, las etiquetas se corrigen después.",
  heroTitle: "Fact-checking en vivo con fuentes",
  heroHint: "Cita textual, afirmación reescrita, veredicto y fuentes.",
  checkedClaim: "Afirmación chequeada",
  sources: "Fuentes",
  earlier: "Antes",
  reviewed: "revisado",
  unreviewed: "sin revisión",
  confidence: "Confianza",
  checkTime: "Tiempo de chequeo",
  lanesLabel: "Carriles de alertas",
  offline: "No se pudo conectar al servidor local. Revisá la dirección del servidor.",
  captureFailed: "No se pudo capturar la pestaña.",
  captureNotInvoked:
    "Chrome necesita que actives la extensión en la pestaña del video. Con el video en pantalla, hacé clic en el ícono de la extensión y después tocá Capturar pestaña. Las páginas chrome:// no se pueden capturar.",
  idleDetail: "Conectá el backend local y reproducí el ejemplo, o capturá la pestaña.",
  connectedDetail: "Reproducí el ejemplo o capturá la pestaña del video.",
  captureElsewhere: "Se está capturando otra pestaña.",
  moveCapture: "Capturar esta pestaña",
  overlay: {
    region: "Fact-check en vivo",
    handle: "Mover con las flechas",
    drag: "Arrastrá o usá las flechas",
    collapse: "Minimizar",
    expand: "Ampliar",
    close: "Cerrar",
    reload: "La extensión se actualizó. Volvé a hacer clic en el ícono.",
    newChecks: "Chequeos nuevos",
    lastVerdict: "Último veredicto",
    noVerdict: "Sin veredictos",
    jumpOne: "chequeo nuevo",
    jumpMany: "chequeos nuevos",
  },
  lanes: [
    { id: "fact_check" as const, title: "Fact-check" },
    { id: "rhetoric" as const, title: "Retórica" },
    { id: "contradiction" as const, title: "Contradicciones" },
  ],
  empty: {
    fact_check: "Todavía no hay chequeos con fuentes.",
    rhetoric: "Todavía no hay evasiones ni falacias.",
    contradiction: "Todavía no hay posibles contradicciones.",
  } satisfies Record<AlertLane, string>,
  connection: {
    offline: "sin conexión",
    connecting: "conectando",
    open: "en línea",
  } satisfies Record<ConnectionState, string>,
  session: {
    idle: "en espera",
    listening: "escuchando",
    replaying: "reproduciendo",
    stopped: "detenido",
    error: "error",
  } as Record<string, string>,
};

const VERDICTS: Record<string, string> = {
  supported: "Respaldado",
  refuted: "Refutado",
  uncertain: "Incierto",
  misleading: "Engañoso",
  non_reply: "No responde",
  ambiguous: "Ambiguo",
  clear: "Claro",
  strawman: "Hombre de paja",
  ad_hominem: "Ad hominem",
  false_dilemma: "Falso dilema",
  whataboutism: "Whataboutismo",
  goalpost_moving: "Mover el arco",
  cherry_picking: "Selección sesgada",
  appeal_to_authority: "Apelación a la autoridad",
  appeal_to_popularity: "Apelación a la popularidad",
  slippery_slope: "Pendiente resbaladiza",
  hasty_generalization: "Generalización apresurada",
  equivocation: "Equívoco",
  possible_contradiction: "Posible contradicción",
};

export function verdictLabel(label: string): string {
  return VERDICTS[label] ?? label.replaceAll("_", " ");
}

/** "↑ 2 chequeos nuevos", without the arrow. */
export function jumpLabel(count: number): string {
  return `${count} ${count === 1 ? COPY.overlay.jumpOne : COPY.overlay.jumpMany}`;
}

export function sessionLabel(state: string): string {
  return COPY.session[state] ?? state;
}
