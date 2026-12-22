"""Prompt text shared by triage, claim rewrite, and escalation.

The demo language is Spanish, Argentine Rioplatense by default. Verdict enums
stay English so the wire protocol does not change with the copy.
"""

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
