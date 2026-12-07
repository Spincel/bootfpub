"""Motor editorial: detección de enfoque, rediseño periodístico con voz propia, sello final y filtro."""

from __future__ import annotations

import hashlib
import logging
import re
from collections.abc import Iterable
from pathlib import Path
from typing import TYPE_CHECKING

import httpx

from bootfpub.media_watermark import stamp_watermark_paths
from bootfpub.models import CATEGORY_LABELS, ExtractedContent, PostCategory, WordFilterRule

if TYPE_CHECKING:
    from bootfpub.config import Settings
    from bootfpub.db import Database

logger = logging.getLogger(__name__)

DEFAULT_SLOGAN = "🦟 Zumbido Informativo — Zumbando la Noticia en Nayarit y México"

DEFAULT_WORD_FILTERS: list[tuple[str, str]] = [
    ("matar", "m4t4r"),
    ("mataron", "m4t4ron"),
    ("mató", "m4tó"),
    ("mata", "m4t4"),
    ("muere", "fallece"),
    ("mueren", "fallecen"),
    ("murió", "falleció"),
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
        "jornada deportiva",
        "jornada de liga",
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
        "m4t4",
        "agresión",
        "agresion",
        "golpes",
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
        "muere",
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
    PostCategory.COMUNIDAD: (
        "denuncia ciudadana",
        "reporte ciudadano",
        "buzón ciudadano",
        "vecinos",
        "colonia",
        "bache",
        "fuga de agua",
        "alumbrado",
        "audiencia zumba",
    ),
    PostCategory.CONSEJO: (
        "consejo",
        "consejos",
        "tip",
        "tips",
        "truco",
        "ahorra",
        "ahorrar",
        "hábito",
        "habito",
        "bienestar",
        "productividad",
        "recomendación",
        "recomendacion",
        "sabías que",
        "sabias que",
    ),
}

_NOISE_PATTERNS = (
    re.compile(r"(?im)^.*mostrarme tu apoyo al enviarme estrellas.*$"),
    re.compile(r"(?im)^.*las estrellas me ayudan a tener tu apoyo.*$"),
    re.compile(r"(?im)^\s*(?:dale like|síguenos|siguenos|comparte esta nota|suscríbete|suscribete|únete a nuestro).*$"),
    re.compile(r"(?im)\b(?:lee la nota completa aquí|más información en el link|mira el video completo)\s*:?\s*"),
    re.compile(r"(?im)^\s*(?:foto|crédito|imagen)\s*:\s*.*$"),
    re.compile(r"(?im)(?:…|\.\.\.)?\s*(?:ver más|see more)\s*$"),
    re.compile(r"(?im)^\s*(?:de\s+)?última\s+hora[!.:…\s]*$"),
    re.compile(r"(?im)^\s*(?:urgente|atención|aviso importante)[!.:…\s]*$"),
    re.compile(r"(?im)^\s*en\s+un\s+momento\s+más\s+información[!.:…\s]*$"),
    re.compile(r"(?im)^\s*que\s+en\s+paz\s+descanse[.\s🙏😔🕊️]*$"),
    re.compile(r"(?im)^\s*(?:#[0-9A-Za-zÁÉÍÓÚáéíóúÑñ_]+\s*)+$"),
)

_INSTITUTIONAL_KEYWORDS = (
    "ayuntamiento",
    "gobierno",
    "presidencia municipal",
    "fiscalía",
    "fiscalia",
    "protección civil",
    "proteccion civil",
    "secretaría",
    "secretaria",
    "congreso",
    "dif ",
    "dif municipal",
    "comisión",
    "comision",
    "municipio",
    "oromapas",
    "siapa",
    "imss",
    "issste",
    "policía",
    "policia",
    "guardia nacional",
    "cruz roja",
    "bomberos",
)

_INSTITUTIONAL_VOICE_REPLACEMENTS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?i)\bqueremos\s+que\s+nuestra\s+gente\s+y\s+quienes\s+nos\s+visitan\b"), "indicaron que buscan que la población y quienes visitan el municipio"),
    (re.compile(r"(?i)\bqueremos\s+que\b"), "señalaron que buscan que"),
    (re.compile(r"(?i)\bseguimos\s+trabajando\b"), "indicaron que continúan trabajando"),
    (re.compile(r"(?i)\b(?:les\s+)?informamos\s+que\b"), "dieron a conocer que"),
    (re.compile(r"(?i)\binvitamos\s+a\b"), "extendieron la invitación a"),
    (re.compile(r"(?i)\bponemos\s+a\s+disposición\b"), "pusieron a disposición"),
    (re.compile(r"(?i)\breiteramos\s+nuestro\s+compromiso\b"), "reiteraron su compromiso"),
)

_ABBREV_BOUNDARY = (
    r"(?<!\bLic)(?<!\bIng)(?<!\bDr)(?<!\bDra)(?<!\bSr)(?<!\bSra)"
    r"(?<!\bGral)(?<!\bMtro)(?<!\bMtra)(?<!\bProf)(?<!\bProfr)"
    r"(?<!\bC)(?<!\bH)(?<!\bNo)(?<!\bNúm)(?<!\bArt)(?<!\bAv)"
)

_PARAPHRASE_REPLACEMENTS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?i)\besto\s+en\b"), "en la localidad de"),
    (re.compile(r"(?i)\bpresuntamente\s+andaba\s+bajo\s+los\s+(?:flujos|influjos)\s+de\s+sustancias\b"), "quien presuntamente se encontraba bajo los efectos de sustancias nocivas,"),
    (re.compile(r"(?i)\ble\s+dio\s+golpes\s+hasta\s+cansarse\b"), "le propinó múltiples golpes de gravedad"),
    (re.compile(r"(?i)\b(?:y\s+)?mandándola\s+a\s+urgencias\b"), "por lo que fue trasladada de emergencia a atención médica"),
    (re.compile(r"(?i)\bdonde\s+comentan\s+no\s+soportó\s+y\s+muere\b"), "donde lamentablemente perdió la vida"),
    (re.compile(r"(?i)\bdonde\s+lamentablemente\s+no\s+soportó\b"), "donde lamentablemente no logró sobrevivir"),
    (re.compile(r"(?i)\bcomentan\s+que\b"), "según versiones preliminares,"),
    (re.compile(r"(?i)\bse\s+sabe\s+que\b"), "trascendió que"),
    (re.compile(r"(?i)\ben\s+estos\s+momentos\b"), "hasta el momento"),
    (re.compile(r"(?i)\bpor\s+lo\s+que\s+se\s+pide\b"), "ante ello, se exhorta a"),
    (re.compile(r"(?i)\besto\s+tras\b"), "luego de"),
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
        "De acuerdo con los primeros reportes en la zona:",
        "Autoridades y cuerpos de emergencia atienden la situación:",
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
    PostCategory.COMUNIDAD: (
        "Reporte enviado por la ciudadanía a nuestro buzón:",
        "La voz de nuestra comunidad se hace presente:",
        "Ciudadanos nos comparten esta situación:",
    ),
    PostCategory.CONSEJO: (
        "Un hábito práctico que marca diferencia en tu día:",
        "Toma nota de esta recomendación útil para la vida diaria:",
        "Dato práctico que vale la pena aplicar y compartir:",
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
    PostCategory.COMUNIDAD: (
        "📣 LA AUDIENCIA ZUMBA |",
        "🗣️ REPORTE CIUDADANO |",
        "🦟 ZUMBANDO LA COMUNIDAD |",
    ),
    PostCategory.CONSEJO: (
        "💡 CONSEJO DEL DÍA |",
        "✨ DATO ÚTIL PARA TU DÍA |",
        "🔥 CONSEJO VIRAL |",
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
    PostCategory.COMUNIDAD: (
        "¿Pasa algo similar en tu colonia? Escríbenos a nuestro buzón ciudadano.",
        "La Audiencia Zumba: tu reporte también es noticia.",
    ),
    PostCategory.CONSEJO: (
        "Guarda este consejo y compártelo con alguien a quien le pueda servir hoy.",
        "¿Ya aplicabas este tip o conoces otro mejor? Cuéntanos en los comentarios.",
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
        PostCategory.COMUNIDAD,
        PostCategory.CONSEJO,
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
    """Limpia muletillas promocionales, 'DE ÚLTIMA HORA' redundantes y basura de Facebook."""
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


def paraphrase_spanish_news(text: str) -> str:
    """Reescribe giros coloquiales en español periodístico formal sin alterar hechos."""
    result = text
    for pattern, replacement in _PARAPHRASE_REPLACEMENTS:
        result = pattern.sub(replacement, result)
    # Limpiar espacios horizontales dobles sin colapsar saltos de párrafo
    result = re.sub(r"[^\S\n]{2,}", " ", result)
    result = re.sub(r",\s*,", ",", result)
    return result.strip()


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


def is_institutional_source(source_name: str | None) -> bool:
    """Detecta si el origen es un ayuntamiento, dependencia u organismo público."""
    lower = f" {(source_name or '').strip().lower()} "
    if not lower.strip():
        return False
    return any(kw in lower for kw in _INSTITUTIONAL_KEYWORDS)


def _convert_institutional_voice(text: str) -> str:
    """Convierte comunicados oficiales en primera persona plural a tercera persona periodística."""
    result = text
    for pattern, replacement in _INSTITUTIONAL_VOICE_REPLACEMENTS:
        def _replace_with_case(match: re.Match[str], rep: str = replacement) -> str:
            start = match.start()
            at_sentence_start = start == 0 or bool(re.search(r"[.!?\n]\s*$", result[:start]))
            return rep[:1].upper() + rep[1:] if at_sentence_start else rep

        result = pattern.sub(_replace_with_case, result)
    return result


def _with_spanish_article(entity_name: str) -> str:
    lower = entity_name.lower()
    if lower.startswith(("el ", "la ", "los ", "las ")):
        return entity_name
    feminine_prefixes = ("presidencia", "fiscalía", "fiscalia", "secretaría", "secretaria", "comisión", "comision", "policía", "policia", "guardia", "cruz roja", "dirección", "direccion")
    if lower.startswith(feminine_prefixes):
        return f"la {entity_name}"
    return f"el {entity_name}"


_CATEGORY_TAGS: dict[PostCategory, str] = {
    PostCategory.NOTICIA: "📰 #Noticias",
    PostCategory.LEYENDA: "📜 #LeyendasEHistorias",
    PostCategory.DEPORTES: "⚽ #Deportes",
    PostCategory.SUCESO: "🚨 #Sucesos",
    PostCategory.NACIONAL: "🇲🇽 #Nacional",
    PostCategory.CULTURA: "🎭 #Cultura",
    PostCategory.COMUNIDAD: "📣 #LaAudienciaZumba",
    PostCategory.CONSEJO: "💡 #ConsejosVirales",
}

_STANDALONE_PREFIX_LABELS = {
    "oficial",
    "aviso",
    "importante",
    "comunicado",
    "nota",
    "urgente",
    "atención",
    "atencion",
    "última hora",
    "ultima hora",
    "de última hora",
    "de ultima hora",
    "boletín",
    "boletin",
    "envivo",
    "en vivo",
}


def _is_standalone_label_line(line: str) -> bool:
    cleaned = re.sub(r"[^\wÁÉÍÓÚáéíóúÑñ\s]", "", line).strip().lower()
    if not cleaned:
        return True
    return cleaned in _STANDALONE_PREFIX_LABELS


def _split_headline_and_body(title: str, body: str) -> tuple[str, str]:
    """Extrae un titular conciso y el cuerpo restante para redacción propia."""
    if title:
        clean_t = title.strip()
        if not _is_standalone_label_line(clean_t):
            if body.lower().startswith(clean_t.lower()):
                trimmed = body[len(clean_t) :].lstrip(" .:-–—\n")
                return clean_t, trimmed
            return clean_t, body

    if not body:
        return "", ""

    parts = [p.strip() for p in body.split("\n") if p.strip()]
    while len(parts) >= 2 and _is_standalone_label_line(parts[0]):
        parts = parts[1:]

    normalized_body = "\n".join(parts)
    if len(parts) >= 2 and len(parts[0]) <= 125:
        return parts[0].rstrip(". "), "\n\n".join(parts[1:])

    sentence_match = re.match(
        rf"^(.{{25,120}}?{_ABBREV_BOUNDARY})[.!?](?:\s+(.+))?$",
        normalized_body,
        re.DOTALL,
    )
    if sentence_match:
        headline = sentence_match.group(1).strip()
        rest = (sentence_match.group(2) or "").strip()
        return headline, rest

    if len(normalized_body) > 100:
        cut = normalized_body[:95].rsplit(" ", 1)[0].rstrip(" ,;:-")
        return f"{cut}...", normalized_body

    return normalized_body, ""


def _restructure_paragraphs(body: str, lead_in: str = "") -> str:
    """Reorganiza el cuerpo en párrafos claros sin cortar abreviaturas ni palabras a la mitad."""
    if not body:
        return ""
    raw_paras = [p.strip() for p in re.split(r"\n{2,}", body) if p.strip()]
    if len(raw_paras) == 1 and len(raw_paras[0]) > 220:
        sentences = re.split(rf"(?<={_ABBREV_BOUNDARY}[.!?])\s+", raw_paras[0])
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
    if lead_in.strip():
        return f"{lead_in.strip()}\n{formatted}".strip()
    return formatted.strip()


async def rewrite_with_gemini(
    *,
    api_key: str,
    model: str,
    title: str | None,
    body: str,
    category: PostCategory,
) -> tuple[str, str] | None:
    """Opcional: reescribe titular y cuerpo desde cero con Gemini manteniendo hechos reales."""
    if not api_key.strip():
        return None
    cat_name = CATEGORY_LABELS.get(category, "Noticia")
    source_text = f"Título: {title or '(sin título)'}\n\nTexto:\n{body}".strip()
    prompt = (
        "Eres editor en jefe del medio digital 'Zumbido Informativo' (cobertura Nayarit y México).\n"
        f"Reescribe completamente esta nota con enfoque '{cat_name}' en español periodístico serio, claro y atractivo.\n"
        "Reglas estrictas:\n"
        "1. NO copies frases textuales de la fuente original; redacta con estructura y palabras propias.\n"
        "2. Conserva 100% fieles los nombres propios, lugares, cifras y hechos sin inventar nada ni agregar suposiciones (como 'autoridades investigan' si no viene en el texto).\n"
        "3. NO menciones páginas ni reporteros de origen.\n"
        "4. Responde únicamente con JSON válido: {\"title\": \"Titular breve de impacto\", \"body\": \"2 a 3 párrafos claros separados por \\n\\n\"}.\n\n"
        f"{source_text}"
    )
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            resp = await client.post(
                url,
                headers={"x-goog-api-key": api_key.strip()},
                json={
                    "contents": [{"parts": [{"text": prompt}]}],
                    "generationConfig": {"responseMimeType": "application/json", "temperature": 0.5},
                },
            )
            resp.raise_for_status()
            data = resp.json()
            raw_json = data["candidates"][0]["content"]["parts"][0]["text"]
            import json

            parsed = json.loads(raw_json)
            new_title = str(parsed.get("title") or "").strip()
            new_body = str(parsed.get("body") or "").strip()
            if new_title and new_body:
                return new_title, new_body
    except Exception as exc:
        logger.warning("No se pudo reescribir con Gemini (usando motor local): %s", exc)
    return None


def format_editorial_post(
    *,
    title: str | None,
    body: str,
    category: PostCategory,
    source_name: str,
    source_url: str | None = None,
    link_url: str | None = None,
    filters: Iterable[WordFilterRule | tuple[str, str]] = (),
    include_attribution: bool = False,
    slogan: str = DEFAULT_SLOGAN,
    seed: str = "default",
) -> str:
    """Rediseña la publicación con voz propia según categoría, aplica filtro y agrega sello final."""
    effective_cat = category if category != PostCategory.AUTO else detect_category(title, body)
    institutional = is_institutional_source(source_name)
    clean_title = paraphrase_spanish_news(clean_source_noise(title or ""))
    clean_body = paraphrase_spanish_news(clean_source_noise(body or ""))
    if institutional:
        clean_title = _convert_institutional_voice(clean_title)
        clean_body = _convert_institutional_voice(clean_body)

    headline, body_rest = _split_headline_and_body(clean_title, clean_body)
    lead_in = ""
    if include_attribution and institutional:
        clean_source = source_name.strip()
        if clean_source.lower() not in f"{headline} {body_rest[:160]}".lower():
            entity_ref = _with_spanish_article(clean_source)
            lead_in = _pick_variant(
                (
                    f"A través de sus canales oficiales, {entity_ref} informó:",
                    f"De acuerdo con información difundida por {entity_ref}:",
                ),
                f"inst:{seed}",
            )
    closer = _pick_variant(_CLOSERS.get(effective_cat, _CLOSERS[PostCategory.NOTICIA]), f"cl:{seed}")
    category_tag = _CATEGORY_TAGS.get(effective_cat, "📰 #Noticias")

    blocks: list[str] = []
    if headline:
        blocks.append(headline)

    if body_rest:
        blocks.append(_restructure_paragraphs(body_rest, lead_in))

    footer_lines: list[str] = [closer, category_tag]
    if include_attribution and source_name and source_name.lower() not in ("telegram", "facebook", "zumbido informativo"):
        footer_lines.append(f"ℹ️ Vía: {source_name}")
    if slogan.strip():
        footer_lines.append(slogan.strip())

    blocks.append("\n".join(footer_lines))
    draft_text = "\n\n".join(part for part in blocks if part.strip()).strip()
    return apply_word_filter(draft_text, filters)


async def prepare_content_for_draft(
    content: ExtractedContent,
    settings: Settings,
    category_hint: PostCategory | None = None,
    db: Database | None = None,
) -> ExtractedContent:
    """Analiza videos/en vivos, descarga/limpia imágenes y reescribe nota con IA."""
    target_cat = (
        category_hint
        if category_hint and category_hint != PostCategory.AUTO
        else detect_category(content.title, content.body)
    )

    if settings.video_ai_to_note_image and content.external_id.startswith("fb:") and content.local_media_paths:
        from bootfpub.video_analyzer import inspect_video_for_note, is_video_file

        video_candidate = next(
            (Path(p) for p in content.local_media_paths if is_video_file(p) and Path(p).is_file()),
            None,
        )
        if video_candidate is not None:
            short_hash = hashlib.sha256(content.external_id.encode("utf-8")).hexdigest()[:10]
            analysis = await inspect_video_for_note(
                video_path=video_candidate,
                source_name=content.source_name,
                existing_caption=content.body,
                settings=settings,
                downloads_dir=settings.downloads_path,
                prefix=f"fbv_{short_hash}",
            )
            if analysis:
                if analysis.headline_hint and not content.title:
                    content.title = analysis.headline_hint
                if analysis.facts_summary:
                    base_body = content.body.strip()
                    if not base_body:
                        content.body = analysis.facts_summary
                    elif analysis.facts_summary.lower()[:40] not in base_body.lower():
                        content.body = f"{base_body}\n\n{analysis.facts_summary}"

                if analysis.frame_is_usable and analysis.frame_path and analysis.frame_path.is_file():
                    content.local_media_paths = [str(analysis.frame_path)]
                else:
                    from bootfpub.image_creator import create_editorial_image

                    ai_img = settings.downloads_path / f"fbv_ai_{short_hash}.jpg"
                    await create_editorial_image(
                        headline=content.title or content.body[:90] or content.source_name,
                        summary=content.body,
                        category=target_cat,
                        output_path=ai_img,
                        settings=settings,
                    )
                    content.local_media_paths = [str(ai_img)]
                # Retirar copia cruda de video ajeno tras generar nota e imagen limpia
                if video_candidate.parent == settings.downloads_path:
                    video_candidate.unlink(missing_ok=True)
            target_cat = (
                category_hint
                if category_hint and category_hint != PostCategory.AUTO
                else detect_category(content.title, content.body)
            )

    if not content.local_media_paths and content.image_urls:
        img_url = content.image_urls[0]
        if "fbcdn" not in img_url and "scontent" not in img_url:
            try:
                settings.downloads_path.mkdir(parents=True, exist_ok=True)
                async with httpx.AsyncClient(follow_redirects=True, timeout=15.0) as client:
                    resp = await client.get(img_url)
                    resp.raise_for_status()
                    ctype = resp.headers.get("content-type", "")
                    if "image" in ctype or not ctype:
                        ext = ".png" if "png" in ctype else ".jpg"
                        digest = hashlib.sha256(img_url.encode("utf-8")).hexdigest()[:12]
                        out_path = Path(settings.downloads_path) / f"web_{digest}{ext}"
                        out_path.write_bytes(resp.content)
                        content.local_media_paths = [str(out_path)]
            except Exception as exc:
                logger.warning("No se pudo descargar imagen remota %s: %s", img_url, exc)

    if content.local_media_paths:
        from bootfpub.logo_guard import process_images_with_logo_guard

        content.local_media_paths, _ = await process_images_with_logo_guard(
            content.local_media_paths,
            db=db,
            downloads_dir=settings.downloads_path,
            source_name=content.source_name,
            api_key=settings.gemini_api_key,
            model=settings.gemini_model,
            watermark_enabled=settings.watermark_enabled,
        )

    if settings.gemini_api_key.strip() and (content.title or content.body.strip()):
        target_cat = category_hint if category_hint and category_hint != PostCategory.AUTO else detect_category(content.title, content.body)
        rewritten = await rewrite_with_gemini(
            api_key=settings.gemini_api_key,
            model=settings.gemini_model,
            title=content.title,
            body=content.body,
            category=target_cat,
        )
        if rewritten:
            content.title, content.body = rewritten

    return content
