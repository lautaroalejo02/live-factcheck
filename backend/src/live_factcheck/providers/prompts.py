"""Prompt text shared by triage, claim rewrite, and escalation.

The demo language is Spanish, Argentine Rioplatense by default. Verdict enums
stay English so the wire protocol does not change with the copy.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from live_factcheck.statement_context import StatementContext

RIO_PLATENSE_NOTE = (
    "The speech is primarily Spanish, Argentine Rioplatense by default. "
    "Keep voseo (vos, tenés, sos, sabés, decís) when the speaker uses it. "
    "Do not rewrite voseo into tuteo or peninsular Spanish. "
    "Read local words as the speaker means them, including plata, guita, laburo, "
    "quilombo, emisión, cepo, and dólar. They are not jokes or quotations by themselves."
)

REWRITE_SYSTEM = (
    "Reescribí el turno actual como una sola afirmación factual autocontenida. "
    "Resolvé pronombres y elipsis con la ventana. "
    + RIO_PLATENSE_NOTE
    + " Devolvé solo la afirmación, en el mismo español del hablante, sin preámbulo. "
    "Si el turno no tiene una afirmación factual, devolvé una cadena vacía."
)

EXTRACT_SYSTEM = (
    "Separá el turno actual en afirmaciones factuales atómicas y chequeables, una por hecho. "
    "Ignorá opiniones, promesas, juicios de valor, preguntas, chistes, ironía, hipótesis y citas de terceros. "
    + RIO_PLATENSE_NOTE
    + " Respondé con un solo objeto JSON, sin markdown ni preámbulo: "
    '{"claims":[{"quote":"...","standalone_claim":"..."}]}. '
    "quote es un fragmento copiado letra por letra del turno actual, sin cambiar mayúsculas, palabras ni puntuación, "
    "de al menos doce caracteres. "
    "standalone_claim es esa afirmación reescrita como una oración autocontenida: resolvé pronombres y elipsis "
    "con la ventana y repetí el sujeto si el hablante lo omitió, en el mismo español del hablante. "
    "Enunciá el hecho directamente, sin anteponer \"el hablante afirma que\" ni atribuirlo a quien habla. "
    "Devolvé como máximo {max_claims} afirmaciones, las más importantes primero, sin repetir el mismo hecho. "
    'Si el turno no tiene una afirmación factual, devolvé {"claims":[]}.'
)


def extract_system(max_claims: int) -> str:
    # str.replace, not str.format: the prompt contains literal JSON braces.
    return EXTRACT_SYSTEM.replace("{max_claims}", str(max(1, max_claims)))


ESCALATION_SYSTEM = (
    "Estás revisando un chequeo rápido de una afirmación dicha en voz alta. "
    + RIO_PLATENSE_NOTE
    + " Respondé con un solo objeto JSON, sin markdown: "
    '{"verdict":"supported|refuted|uncertain|misleading","confidence":0.0,"explanation":"..."}. '
    "verdict queda en inglés. explanation va en el mismo español rioplatense que la cita, breve, y cita la fuente si alcanza."
)

TRIAGE_LANGUAGE_LINE = (
    "Language note: "
    + RIO_PLATENSE_NOTE
    + " Judge the turn in the language it was spoken. Do not treat voseo or an Argentine idiom as noise."
)

# Fact-check evidence. Search snippets from curated sources carry one of these
# tags in the evidence judge's input, and the note explains how to weigh them.
# Untagged snippets come from every other site.
SOURCE_TIER_TAGS = {
    "official": "FUENTE OFICIAL",
    "international": "ORGANISMO INTERNACIONAL",
    "fact_checker": "VERIFICADOR",
    "government_statement": "COMUNICACIÓN DEL GOBIERNO",
}

SOURCE_PRIORITY_NOTE = (
    "Nota sobre las fuentes: FUENTE OFICIAL es una estadística, un registro o una norma del Estado argentino "
    "(INDEC, BCRA, Boletín Oficial, Congreso). Si las fuentes discrepan, prevalece la oficial sobre medios, "
    "blogs y verificadores, y después los organismos internacionales. Compará las fechas: un dato oficial "
    "más reciente le gana a uno viejo. Un medio que cita mal un dato oficial no lo desmiente. "
    "COMUNICACIÓN DEL GOBIERNO es prensa, noticias o discursos del propio gobierno: muestra lo que el gobierno "
    "dice, no es evidencia independiente. Si la afirmación es del gobierno o de un funcionario sobre sus "
    "propios resultados, esa comunicación no alcanza para darla por cierta: buscá el dato en la estadística."
)


# ---- Statement context (optional) -----------------------------------------------------
# Used only when the operator gave who spoke and when (`StatementContext`). Without a
# context none of this text is sent, and every request body is what it was before.


def context_block(context: StatementContext) -> str:
    """The context as Spanish lines for a prompt. Every field the operator gave appears verbatim."""

    who = context.speaker
    if who and context.role:
        who = f"{who}, {context.role}"
    elif context.role:
        who = context.role
    rows = (
        ("Quién habla", who),
        ("Fecha de la declaración", context.date),
        ("Ocasión", context.event),
        ("País", context.country),
        ("Inicio del mandato o de la gestión", context.term_start),
        ("Nota de quien opera el chequeo", context.note),
    )
    lines = [f"- {label}: {value}" for label, value in rows if value]
    return "Contexto de la declaración (lo confirmó quien opera el chequeo):\n" + "\n".join(lines)


CONTEXT_CLAIM_NOTE = (
    " Hay un contexto de la declaración (quién habla, cuándo y dónde). Usalo para que cada afirmación se entienda "
    "sola, sin la ventana ni el video: reemplazá \"nuestra gestión\", \"esta gestión\", \"este gobierno\", "
    "\"mi gobierno\", \"el gobierno anterior\", \"hoy\", \"ahora\", \"actualmente\", \"este año\", \"el año pasado\" y "
    "las fechas relativas parecidas por el sujeto y la fecha explícitos, con el nombre y el cargo del contexto, por "
    "ejemplo \"Durante la presidencia de <nombre>, iniciada en <inicio del mandato>, ...\" (con \"gobernación\", "
    "\"jefatura\" o \"ministerio\" si el cargo es otro), pero solo con lo que el contexto respalda. Calculá las "
    "fechas relativas desde la fecha de la declaración (si es 2026-03-01, \"el año pasado\" es 2025). No inventes "
    "fechas de inicio, cargos, períodos ni nombres que el contexto no da: si no trae el inicio del mandato, "
    "nombrá a la persona y el cargo sin fecha de inicio. Si el contexto trae una nota, tomala tal cual. "
    "Nunca escribas \"el hablante\", \"la gestión del hablante\" ni \"esa gestión\": usá el nombre."
)
CONTEXT_QUOTE_NOTE = " La quote sigue siendo un fragmento textual del turno, sin esos agregados."

PERIOD_RULES = (
    "Reglas de período. La afirmación se dijo en la fecha de la declaración. Evidencia sobre otro período o sobre "
    "otro gobierno (otra presidencia u otro mandato) no respalda ni refuta la afirmación: no la uses para elegir "
    "supported ni refuted. Compará el período de cada fuente, por su fecha y por lo que dice, con el período y el "
    "gobierno que nombra la afirmación. Un dato publicado después de la fecha de la declaración solo puede citarse "
    "como contexto posterior, con su fecha a la vista, y nunca como lo que se sabía cuando se dijo; tampoco sirve "
    "para dar por falso lo que con los datos disponibles ese día era cierto. Si la única evidencia es de otro "
    "período o de otro gobierno, o no podés confirmar a qué período corresponde, el veredicto es uncertain y la "
    "explicación dice qué período cubre la evidencia. Fechá cada cifra que cites (mes y año, o trimestre)."
)

# Shorter wording of the same rules for the evidence judge's `verdict` question.
PERIOD_JUDGE_NOTE = (
    " La afirmación se dijo en la fecha de la declaración que figura en el estado. Evidencia sobre otro período o "
    "sobre otro gobierno no respalda ni refuta la afirmación; un dato posterior a esa fecha no cuenta como lo que "
    "se sabía cuando se dijo. Si los fragmentos solo cubren otro período u otro gobierno, o no se puede confirmar "
    "el período, la respuesta es uncertain."
)

PERIOD_NO_DATE_NOTE = (
    " El contexto no trae la fecha de la declaración: no supongas una. Si el período importa para el veredicto y "
    "no se puede confirmar, el veredicto es uncertain."
)


def period_rules(context: StatementContext) -> str:
    return PERIOD_RULES if context.date else PERIOD_RULES + PERIOD_NO_DATE_NOTE

# Primary-source identification (providers/primary_source.py). Runs after the verdict,
# on the slow path only. The reply is validated against the evidence text, so a value
# the model makes up is dropped, never shown.
PRIMARY_SOURCE_SYSTEM = (
    "Tenés un chequeo ya resuelto: la afirmación, la explicación del veredicto y los fragmentos de las fuentes "
    "que se usaron. Tu tarea es identificar quién PRODUJO el dato decisivo de la explicación: el organismo o la "
    "institución que midió, registró o publicó la cifra o el documento original (por ejemplo el INDEC con la "
    "Encuesta Permanente de Hogares, el BCRA, el Boletín Oficial, el Banco Mundial). Un verificador (Chequeado, "
    "AFP Factual), un medio o un blog que cita el dato NO es quien lo produjo: es un intermediario. La prensa, "
    "las noticias y los discursos del gobierno tampoco son la fuente primaria de un dato. "
    "Respondé con un solo objeto JSON, sin markdown ni preámbulo: "
    '{"institution":"...","document":"...","period":"...","figure":"..."}. '
    "institution: el nombre corto del productor tal como aparece en los fragmentos (\"INDEC\", \"BCRA\"); vacío si "
    "los fragmentos no dicen quién produjo el dato. document: el título del informe, encuesta o norma copiado tal "
    "cual de los fragmentos; vacío si no aparece escrito. period: el período del dato exactamente como lo dicen "
    "los fragmentos (\"tercer trimestre de 2025\", \"junio de 2026\"), sin achicarlo a un año si dicen un "
    "trimestre o un mes; vacío si no lo dicen. figure: la cifra decisiva tal como aparece en los fragmentos "
    "(\"6,6%\"); vacío si no hay. No inventes nada: cada valor tiene que estar escrito en los fragmentos. "
    "Nunca escribas una URL."
)
