"""Motor editorial: detección de enfoque, reescritura con estilo propio y filtro de palabras."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable

from bootfpub.models import PostCategory, WordFilterRule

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
}

_NOISE_PATTERNS = (
    re.compile(r"(?im)^\s*(?:dale like|síguenos|siguenos|comparte esta nota|suscríbete|suscribete|únete a nuestro).*$"),
    re.compile(r"(?im)\b(?:lee la nota completa aquí|más información en el link|mira el video completo)\s*:?\s*"),
    re.compile(r"(?im)^\s*(?:foto|crédito|imagen)\s*:\s*.*$"),
)

_OPENERS: dict[PostCategory, tuple[str, ...]] = {
    PostCategory.NOTICIA: (
        "📰 Al momento |",
        "📡 Zumbido Informativo |",
        "🗞️ En la mira |",
        "📌 Lo más relevante |",
    ),
    PostCategory.LEYENDA: (
        "📜 Relatos y Leyendas |",
        "🕯️ Crónica Popular |",
        "✨ Memoria e Historia |",
    ),
    PostCategory.DEPORTES: (
        "⚽ Zona Deportiva |",
        "🏆 Marcador y Deporte |",
        "🔥 Pasión en la Cancha |",
    ),
    PostCategory.SUCESO: (
        "🚨 Reporte y Sucesos |",
        "⚠️ Atención Regional |",
        "📢 Último Reporte |",
    ),
    PostCategory.NACIONAL: (
        "🇲🇽 Panorama Nacional |",
        "🗞️ En todo México |",
        "📡 Actualidad del País |",
    ),
    PostCategory.CULTURA: (
        "🎭 Cultura y Tradición |",
        "🎨 Identidad y Arte |",
    ),
}

_CLOSERS: dict[PostCategory, tuple[str, ...]] = {
    PostCategory.NOTICIA: (
        "💬 ¿Qué opinas sobre esto? Te leemos en los comentarios.",
        "📲 Mantente al día con Zumbido Informativo.",
        "🔔 Sigue nuestra cobertura de Nayarit y México.",
    ),
    PostCategory.LEYENDA: (
        "💬 ¿Ya conocías esta historia? Cuéntanos qué te contaron tus abuelos.",
        "🕰️ Relatos que siguen zumbando de generación en generación.",
    ),
    PostCategory.DEPORTES: (
        "📣 ¿Cómo viste este resultado? Deja tu comentario.",
        "⚡ Toda la actividad deportiva aquí en Zumbido Informativo.",
    ),
    PostCategory.SUCESO: (
        "🛡️ Toma precauciones y mantente atento a los avisos oficiales.",
        "📍 Seguimos informando lo que ocurre en la región.",
    ),
    PostCategory.NACIONAL: (
        "💬 Comparte tu punto de vista sobre este tema nacional.",
        "📲 Más noticias de México y Nayarit en Zumbido Informativo.",
    ),
    PostCategory.CULTURA: (
        "✨ Difundamos nuestras tradiciones y talento local.",
        "💬 ¿Has asistido o te gustaría ir? Cuéntanos.",
    ),
}


def detect_category(title: str | None, body: str) -> PostCategory:
    """Detecta la categoría más probable a partir del título y cuerpo."""
    haystack = f"{title or ''} {body}".lower()
    scores: dict[PostCategory, int] = {}
    for category, keywords in _CATEGORY_KEYWORDS.items():
        score = sum(1 for kw in keywords if kw in haystack)
        if score > 0:
            scores[category] = score

    if not scores:
        return PostCategory.NOTICIA

    # Prioridad en empate: suceso > leyenda > deportes > cultura > nacional
    priority = [
        PostCategory.SUCESO,
        PostCategory.LEYENDA,
        PostCategory.DEPORTES,
        PostCategory.CULTURA,
        PostCategory.NACIONAL,
    ]
    best_score = max(scores.values())
    for cat in priority:
        if scores.get(cat) == best_score:
            return cat
    return PostCategory.NOTICIA


def clean_source_noise(text: str) -> str:
    """Limpia muletillas promocionales y espacios redundantes del texto original."""
    cleaned = text.strip()
    for pattern in _NOISE_PATTERNS:
        cleaned = pattern.sub("", cleaned)
    # Normalizar líneas vacías múltiples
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
    seed: str = "default",
) -> str:
    """Redacta la publicación con voz propia según categoría y aplica el filtro de palabras."""
    effective_cat = category if category != PostCategory.AUTO else detect_category(title, body)
    clean_title = clean_source_noise(title or "")
    clean_body = clean_source_noise(body or "")

    # Si el título se repite literalmente al inicio del cuerpo, evitar duplicarlo
    if clean_title and clean_body.lower().startswith(clean_title.lower()):
        clean_body = clean_body[len(clean_title) :].lstrip(" .:-–—\n")

    opener = _pick_variant(_OPENERS.get(effective_cat, _OPENERS[PostCategory.NOTICIA]), f"op:{seed}")
    closer = _pick_variant(_CLOSERS.get(effective_cat, _CLOSERS[PostCategory.NOTICIA]), f"cl:{seed}")

    blocks: list[str] = []
    if clean_title:
        blocks.append(f"{opener} {clean_title}")
    else:
        blocks.append(opener.rstrip(" |"))

    if clean_body:
        if len(clean_body) > 900:
            clean_body = f"{clean_body[:897].rstrip()}..."
        blocks.append(clean_body)

    footer_parts: list[str] = [closer]
    if include_attribution and source_name and source_name.lower() != "telegram":
        via = f"ℹ️ Vía: {source_name}"
        if source_url and source_url != link_url and "facebook.com" in source_url:
            via = f"{via}"
        footer_parts.append(via)

    blocks.append("\n".join(footer_parts))
    draft_text = "\n\n".join(part for part in blocks if part.strip()).strip()
    return apply_word_filter(draft_text, filters)
