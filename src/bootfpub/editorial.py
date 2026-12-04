"""Motor editorial: detección de enfoque, rediseño con voz propia, sello final y filtro de palabras."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable

from bootfpub.models import PostCategory, WordFilterRule

DEFAULT_SLOGAN = "🐝 Zumbido Informativo — Zumbando la Noticia en Nayarit y México"

DEFAULT_WORD_FILTERS: list[tuple[str, str]] = [
    ("matar", "m4t4r"),
    ("mataron", "m4t4ron"),
    ("mató", "m4tó"),
    ("asesinato", "4s3s1n4t0"),
    ("asesinatos", "4s3s1n4t0s"),
    ("asesinar", "4s3s1n4r"),
    ("asesinaron", "4s3s1n4ron"),
    ("asesinó", "4s3s1nó"),
    ("homicidio", "h0m1c1d10"),
    ("homicidios", "h0m1c1d10s"),
    ("cadáver", "c4d4v3r"),
    ("cadaver", "c4d4v3r"),
    ("cadáveres", "c4d4v3r3s"),
    ("balacera", "b4l4c3r4"),
    ("balaceras", "b4l4c3r4s"),
    ("muerto", "mu3rt0"),
    ("muertos", "mu3rt0s"),
    ("muerta", "mu3rt4"),
    ("muerte", "mu3rt3"),
    ("sangre", "s4ngr3"),
    ("arma", "4rm4"),
    ("armas", "4rm4s"),
    ("disparo", "d1sp4r0"),
    ("disparos", "d1sp4r0s"),
    ("secuestro", "s3cu3str0"),
    ("violación", "v10l4c10n"),
    ("violencia", "v10l3nc14"),
    ("suicidio", "su1c1d10"),
    ("narco", "n4rc0"),
    ("droga", "dr0g4"),
    ("drogas", "dr0g4s"),
]

_CATEGORY_KEYWORDS: dict[PostCategory, tuple[str, ...]] = {
    PostCategory.LEYENDA: (
        "leyenda",
        "leyendas",
        "mito",
        "mitos",
        "fantasma",
        "fantasmas",
        "espanto",
        "aparición",
        "aparicion",
        "relato antiguo",
        "tradición oral",
        "tradicion oral",
        "bruja",
        "llorona",
        "misterio",
        "crónica histórica",
        "cronica historica",
        "historia antigua",
        "cuentan los abuelos",
    ),
    PostCategory.DEPORTES: (
        "gol",
        "goles",
        "partido",
        "marcador",
        "jornada",
        "liga mx",
        "fútbol",
        "futbol",
        "béisbol",
        "beisbol",
        "boxeo",
        "campeón",
        "campeon",
        "torneo",
        "estadio",
        "selección mexicana",
        "medalla",
        "atleta",
        "cancha",
        "deporte",
        "deportes",
        "clásico",
    ),
    PostCategory.SUCESO: (
        "accidente",
        "volcadura",
        "choque",
        "impacta",
        "fiscalía",
        "fiscalia",
        "detenido",
        "detenidos",
        "cateo",
        "balacera",
        "homicidio",
        "asesinato",
        "matar",
        "operativo",
        "bomberos",
        "protección civil",
        "desaparecido",
        "emergencia",
        "rescate",
        "incendio",
        "autopista",
        "policía",
        "policia",
        "tránsito",
        "arma",
        "muerto",
    ),
    PostCategory.CULTURA: (
        "festival",
        "feria",
        "concierto",
        "exposición",
        "exposicion",
        "danza",
        "artesanía",
        "artesania",
        "gastronomía",
        "gastronomia",
        "teatro",
        "música",
        "musica",
        "cultura",
        "tradición",
    ),
    PostCategory.NACIONAL: (
        "cdmx",
        "ciudad de méxico",
        "ciudad de mexico",
        "senado",
        "cámara de diputados",
        "suprema corte",
        "palacio nacional",
        "república mexicana",
        "todo el país",
        "nivel nacional",
        "gobierno federal",
        "secretaría de",
        "imss",
        "sep ",
    ),
    PostCategory.NOTICIA: (
        "noticia",
        "informó",
        "informo",
        "anunció",
        "anuncio",
        "comunicado",
        "ayuntamiento",
        "gobierno",
        "congreso",
        "gobernador",
        "alcalde",
        "presidenta",
        "presidente",
        "inauguró",
        "programa",
        "obra",
        "obras",
        "ciudadanía",
        "reportan",
    ),
}

_NOISE_PATTERNS = (
    re.compile(r"(?im)^.*mostrarme tu apoyo al enviarme estrellas.*$"),
    re.compile(r"(?im)^.*las estrellas me ayudan a tener tu apoyo.*$"),
    re.compile(r"(?im)^\s*(?:dale like|síguenos|siguenos|comparte esta nota|suscríbete|suscribete|únete a nuestro).*$"),
    re.compile(r"(?im)\b(?:lee la nota completa aquí|más información en el link|mira el video completo)\s*:?\s*"),
    re.compile(r"(?im)^\s*(?:foto|crédito|imagen)\s*:\s*.*$"),
    re.compile(r"(?im)(?:…|\.\.\.)?\s*(?:ver más|see more)\s*$"),
)

_LEAD_INS: dict[PostCategory, tuple[str, ...]] = {
    PostCategory.NOTICIA: (
        "Lo que debes saber sobre este hecho:",
        "Los puntos clave de la información:",
        "Así se desarrollan los hechos hasta el momento:",
    ),
    PostCategory.LEYENDA: (
        "Entre los relatos que han marcado la memoria colectiva:",
        "Un pasaje de nuestra historia que sigue vigente entre generaciones:",
        "Así se narra este episodio en la región:",
    ),
    PostCategory.DEPORTES: (
        "Lo más destacado de la jornada:",
        "Las claves que marcaron la competencia:",
        "Así quedó el panorama deportivo:",
    ),
    PostCategory.SUCESO: (
        "De acuerdo con los primeros reportes en el lugar:",
        "Autoridades y cuerpos de emergencia ya atienden la situación:",
        "Información preliminar sobre lo ocurrido:",
    ),
    PostCategory.NACIONAL: (
        "Claves de esta noticia de alcance nacional:",
        "Lo más relevante de este acontecimiento en el país:",
    ),
    PostCategory.CULTURA: (
        "Detalles de esta actividad cultural:",
        "Lo que debes conocer sobre esta iniciativa:",
    ),
}

_OPENERS: dict[PostCategory, tuple[str, ...]] = {
    PostCategory.NOTICIA: (
        "📰 AL MOMENTO |",
        "📡 INFORMACIÓN CLAVE |",
        "🗞️ REPORTE INFORMATIVO |",
    ),
    PostCategory.LEYENDA: (
        "📜 HISTORIA Y LEYENDA |",
        "🕯️ CRÓNICA DE NUESTRA TIERRA |",
        "📖 RELATO POPULAR |",
    ),
    PostCategory.DEPORTES: (
        "⚽ PANORAMA DEPORTIVO |",
        "🏆 RESULTADO Y ANÁLISIS |",
        "🏅 EN LA AGENDA DEPORTIVA |",
    ),
    PostCategory.SUCESO: (
        "🚨 REPORTE DE SEGURIDAD |",
        "⚠️ ÚLTIMA HORA |",
        "📢 HECHO EN DESARROLLO |",
    ),
    PostCategory.NACIONAL: (
        "🇲🇽 ACTUALIDAD NACIONAL |",
        "🗞️ EN EL PAÍS |",
        "📡 MÉXICO HOY |",
    ),
    PostCategory.CULTURA: (
        "🎭 CULTURA Y SOCIEDAD |",
        "🎨 AGENDA CULTURAL |",
    ),
}

_CLOSERS: dict[PostCategory, tuple[str, ...]] = {
    PostCategory.NOTICIA: (
        "Seguimos dando puntual seguimiento a esta información.",
        "Comparte esta nota para mantener informada a tu comunidad.",
    ),
    PostCategory.LEYENDA: (
        "¿Conocías esta historia o te contaron otra versión? Te leemos en los comentarios.",
        "Preservemos la memoria y las tradiciones de nuestra tierra.",
    ),
    PostCategory.DEPORTES: (
        "¿Cuál es tu análisis tras este resultado? Déjalo en los comentarios.",
        "Sigue toda la cobertura deportiva en nuestra página.",
    ),
    PostCategory.SUCESO: (
        "Toma precauciones si transitas por la zona y atiende indicaciones oficiales.",
        "Información en proceso; actualizaremos conforme existan datos oficiales.",
    ),
    PostCategory.NACIONAL: (
        "Un tema clave para el país. ¿Cuál es tu punto de vista?",
        "Más cobertura de México y Nayarit en nuestra página.",
    ),
    PostCategory.CULTURA: (
        "Impulsemos el talento, el arte y nuestras tradiciones.",
        "¿Piensas asistir? Comparte esta información.",
    ),
}


def detect_category_with_confidence(title: str | None, body: str) -> tuple[PostCategory, bool]:
    """Detecta la categoría más probable e indica si hubo coincidencia clara."""
    haystack = f"{title or ''} {body}".lower()
    scores: dict[PostCategory, int] = {}
    for category, keywords in _CATEGORY_KEYWORDS.items():
        score = sum(1 for kw in keywords if kw in haystack)
        if score > 0:
            scores[category] = score

    if not scores:
        return PostCategory.NOTICIA, False

    priority = [
        PostCategory.SUCESO,
        PostCategory.LEYENDA,
        PostCategory.DEPORTES,
        PostCategory.CULTURA,
        PostCategory.NACIONAL,
        PostCategory.NOTICIA,
    ]
    best_score = max(scores.values())
    for cat in priority:
        if scores.get(cat) == best_score:
            return cat, True
    return PostCategory.NOTICIA, False


def detect_category(title: str | None, body: str) -> PostCategory:
    """Detecta la categoría más probable a partir del título y cuerpo."""
    category, _ = detect_category_with_confidence(title, body)
    return category


def clean_source_noise(text: str) -> str:
    """Limpia muletillas promocionales, avisos de estrellas y 'Ver más' de Facebook."""
    cleaned = text.strip()
    for pattern in _NOISE_PATTERNS:
        cleaned = pattern.sub("", cleaned)

    lines = [line.strip() for line in cleaned.splitlines()]
    compact_lines: list[str] = []
    for line in lines:
        if line:
            compact_lines.append(line)
        elif compact_lines and compact_lines[-1] != "":
            compact_lines.append("")
    return "\n".join(compact_lines).strip()


def apply_word_filter(
    text: str,
    filters: Iterable[WordFilterRule | tuple[str, str]],
) -> str:
    """Reemplaza palabras sensibles preservando límites de palabra sin romper otras palabras."""
    result = text
    for item in filters:
        if isinstance(item, WordFilterRule):
            if not item.enabled:
                continue
            word = item.word.strip()
            replacement = item.replacement.strip()
        else:
            word = item[0].strip()
            replacement = item[1].strip()
        if not word or not replacement:
            continue
        pattern = re.compile(rf"(?i)(?<!\w){re.escape(word)}(?!\w)")
        result = pattern.sub(replacement, result)
    return result


def _pick_variant(options: tuple[str, ...], seed: str) -> str:
    digest = int(hashlib.sha256(seed.encode("utf-8")).hexdigest()[:8], 16)
    return options[digest % len(options)]


def _split_headline_and_body(title: str, body: str) -> tuple[str, str]:
    """Si no hay título explícito, extrae una entrada titular limpia de la primera frase."""
    if title:
        if body.lower().startswith(title.lower()):
            trimmed = body[len(title) :].lstrip(" .:-–—\n")
            return title, trimmed
        return title, body

    if not body:
        return "", ""

    # Separar por salto de línea o primer punto si el cuerpo tiene varias frases
    parts = [p.strip() for p in body.split("\n") if p.strip()]
    if len(parts) >= 2 and len(parts[0]) <= 140:
        return parts[0].rstrip(". "), "\n\n".join(parts[1:])

    sentence_match = re.match(r"^(.{25,130}?)[.!?](?:\s+(.+))?$", body, re.DOTALL)
    if sentence_match:
        headline = sentence_match.group(1).strip()
        rest = (sentence_match.group(2) or "").strip()
        return headline, rest

    if len(body) > 110:
        cut = body[:105].rsplit(" ", 1)[0].strip()
        return f"{cut}...", body

    return body, ""


def _restructure_paragraphs(body: str, lead_in: str) -> str:
    """Reorganiza el cuerpo en párrafos cortos con entrada editorial propia."""
    if not body:
        return ""
    raw_paras = [p.strip() for p in re.split(r"\n{2,}", body) if p.strip()]
    if len(raw_paras) == 1 and len(raw_paras[0]) > 220:
        # Dividir un bloque largo en dos párrafos para facilitar la lectura en móvil
        sentences = re.split(r"(?<=[.!?])\s+", raw_paras[0])
        if len(sentences) >= 3:
            mid = len(sentences) // 2
            raw_paras = [
                " ".join(sentences[:mid]).strip(),
                " ".join(sentences[mid:]).strip(),
            ]

    formatted = "\n\n".join(raw_paras)
    if len(formatted) > 1500:
        clipped = formatted[:1500]
        last_period = max(clipped.rfind(". "), clipped.rfind(".\n"), clipped.rfind("! "), clipped.rfind("? "))
        if last_period >= 400:
            formatted = clipped[: last_period + 1].strip()
        else:
            formatted = f"{clipped.rsplit(' ', 1)[0].rstrip()}..."
    return f"{lead_in}\n{formatted}".strip()


def format_editorial_post(
    *,
    title: str | None,
    body: str,
    category: PostCategory,
    source_name: str,
    source_url: str | None = None,
    link_url: str | None = None,
    filters: Iterable[WordFilterRule | tuple[str, str]] = (),
    include_attribution: bool = True,
    slogan: str = DEFAULT_SLOGAN,
    seed: str = "default",
) -> str:
    """Rediseña la publicación con voz propia según categoría, aplica filtro y agrega sello final."""
    effective_cat = category if category != PostCategory.AUTO else detect_category(title, body)
    clean_title = clean_source_noise(title or "")
    clean_body = clean_source_noise(body or "")

    headline, body_rest = _split_headline_and_body(clean_title, clean_body)
    opener = _pick_variant(_OPENERS.get(effective_cat, _OPENERS[PostCategory.NOTICIA]), f"op:{seed}")
    lead_in = _pick_variant(_LEAD_INS.get(effective_cat, _LEAD_INS[PostCategory.NOTICIA]), f"ld:{seed}")
    closer = _pick_variant(_CLOSERS.get(effective_cat, _CLOSERS[PostCategory.NOTICIA]), f"cl:{seed}")

    blocks: list[str] = []
    if headline:
        blocks.append(f"{opener} {headline}")
    else:
        blocks.append(opener.rstrip(" |"))

    if body_rest:
        blocks.append(_restructure_paragraphs(body_rest, lead_in))

    footer_lines: list[str] = [closer]
    if include_attribution and source_name and source_name.lower() != "telegram":
        footer_lines.append(f"ℹ️ Vía: {source_name}")
    if slogan.strip():
        footer_lines.append(slogan.strip())

    blocks.append("\n".join(footer_lines))
    draft_text = "\n\n".join(part for part in blocks if part.strip()).strip()
    return apply_word_filter(draft_text, filters)
