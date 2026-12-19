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
}

SOURCE_PRIORITY_NOTE = (
    "Nota sobre las fuentes: FUENTE OFICIAL es un organismo del Estado argentino o una estadística oficial "
    "(INDEC, BCRA, Boletín Oficial, Congreso). Si las fuentes discrepan, prevalece la oficial sobre medios, "
    "blogs y verificadores, y después los organismos internacionales. Compará las fechas: un dato oficial "
    "más reciente le gana a uno viejo. Un medio que cita mal un dato oficial no lo desmiente."
)
