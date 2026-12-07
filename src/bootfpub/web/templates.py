"""Plantilla HTML5 moderna y accesible para el panel local de control con tarjetas de vista previa."""

from __future__ import annotations

from html import escape
from pathlib import Path

from bootfpub.config import Settings
from bootfpub.content_scheduler import format_local_schedule
from bootfpub.models import (
    CATEGORY_LABELS,
    DailyRoutine,
    DraftPost,
    DraftStatus,
    LogoBankEntry,
    PostCategory,
    Source,
    SourceType,
    WordFilterRule,
    describe_source_age,
)

_VIDEO_EXTENSIONS = {".mp4", ".mov", ".avi", ".mkv", ".webm"}


def render_dashboard(
    *,
    settings: Settings,
    sources: list[Source],
    drafts: list[DraftPost],
    word_filters: list[WordFilterRule] = (),
    logo_bank: list[LogoBankEntry] = (),
    routines: list[DailyRoutine] = (),
    status_filter: str | None = None,
    flash_message: str | None = None,
    flash_kind: str = "info",
) -> str:
    """Renderiza el panel editorial completo en HTML5."""
    has_fb_session = settings.fb_session_path.exists()
    active_sources_count = sum(1 for s in sources if s.enabled)
    pending_count = sum(1 for d in drafts if d.status == DraftStatus.PENDING)
    published_count = sum(1 for d in drafts if d.status == DraftStatus.PUBLISHED)

    mode_badge = (
        '<span class="badge badge-warn">MODO PRUEBA (DRY_RUN)</span>'
        if settings.dry_run
        else '<span class="badge badge-ok">PUBLICACIÓN EN VIVO</span>'
    )
    session_badge = (
        '<span class="badge badge-ok">Sesión FB guardada</span>'
        if has_fb_session
        else '<span class="badge badge-warn">Sin sesión FB (ejecuta: uv run bootfpub login-fb)</span>'
    )

    flash_html = ""
    if flash_message:
        flash_class = "flash-error" if flash_kind == "error" else "flash-ok"
        flash_html = f'<div class="flash {flash_class}" role="status" aria-live="polite">{escape(flash_message)}</div>'

    sources_rows = "".join(_render_source_item(src) for src in sources)
    if not sources_rows:
        sources_rows = (
            '<p class="empty-state">Aún no hay páginas o feeds agregados. '
            "Pega solo el link arriba para añadir el primero.</p>"
        )

    filtered_drafts = drafts
    if status_filter in {s.value for s in DraftStatus}:
        filtered_drafts = [d for d in drafts if d.status.value == status_filter]

    drafts_html = "".join(_render_draft_card(d) for d in filtered_drafts)
    if not drafts_html:
        drafts_html = '<p class="empty-state">No hay publicaciones en esta vista.</p>'

    filters_html = "".join(_render_filter_chip(f) for f in word_filters)
    if not filters_html:
        filters_html = '<p class="empty-state">No hay palabras en el filtro.</p>'

    logos_html = "".join(_render_logo_bank_item(lg) for lg in logo_bank)
    if not logos_html:
        logos_html = '<p class="empty-state">Aún no se han guardado logos externos; se irán guardando automáticamente cuando Gemini Visión detecte marcas de otros medios.</p>'

    routines_html = "".join(_render_routine_item(r) for r in routines)
    if not routines_html:
        routines_html = '<p class="empty-state">Aún no hay rutinas diarias configuradas. Agrega una aquí o usa /consejo / /historia en Telegram.</p>'

    source_cat_options = _render_category_options(PostCategory.AUTO, include_auto=True)
    portal_url = escape((settings.web_site_domain or "https://zumbidoinformativo.online").rstrip("/"))

    return f"""<!DOCTYPE html>
<html lang="es" data-theme="light">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Zumbido Informativo · Centro Editorial bootfpub</title>
  <style>
    :root {{
      --bg: #f4efe4;
      --surface: #ffffff;
      --surface-soft: #faf7f0;
      --surface-muted: #ece5d6;
      --border: #ddd4c2;
      --text: #1c221d;
      --muted: #5a635b;
      --accent: #1f4f32;
      --accent-hover: #173c26;
      --gold: #8c621d;
      --warn-bg: #fff3cd;
      --warn-text: #744d00;
      --ok-bg: #e1f2e6;
      --ok-text: #165929;
      --err-bg: #fde8e8;
      --err-text: #9b1c1c;
      --shadow: 0 6px 20px rgba(24, 38, 28, 0.06);
      --radius: 14px;
    }}
    html[data-theme="dark"] {{
      --bg: #111612;
      --surface: #18201a;
      --surface-soft: #1e2821;
      --surface-muted: #263329;
      --border: #2f3f33;
      --text: #eef2ec;
      --muted: #a6b2a8;
      --accent: #429764;
      --accent-hover: #53b078;
      --gold: #dfa84d;
      --warn-bg: #3b2d10;
      --warn-text: #fbd38d;
      --ok-bg: #153621;
      --ok-text: #86efac;
      --err-bg: #3f1818;
      --err-text: #fca5a5;
      --shadow: 0 8px 24px rgba(0, 0, 0, 0.35);
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      font-family: system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
      background: var(--bg);
      color: var(--text);
      line-height: 1.5;
    }}
    .container {{
      max-width: 1320px;
      margin: 0 auto;
      padding: 1.25rem;
    }}
    header.topbar {{
      display: flex;
      flex-wrap: wrap;
      justify-content: space-between;
      align-items: center;
      gap: 1rem;
      padding: 1rem 1.25rem;
      margin-bottom: 1.1rem;
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: var(--radius);
      box-shadow: var(--shadow);
    }}
    .brand {{
      display: flex;
      align-items: center;
      gap: 0.9rem;
    }}
    .brand-logo {{
      width: 54px;
      height: 54px;
      border-radius: 50%;
      object-fit: cover;
      border: 2px solid var(--accent);
      flex-shrink: 0;
    }}
    h1 {{
      margin: 0;
      font-size: clamp(1.15rem, 2vw, 1.45rem);
      font-family: Georgia, "Times New Roman", serif;
    }}
    h2 {{ margin: 0 0 0.75rem 0; font-size: 1.12rem; }}
    .sub {{ color: var(--muted); font-size: 0.88rem; margin: 0.2rem 0 0 0; }}
    .top-actions {{
      display: flex;
      flex-wrap: wrap;
      gap: 0.5rem;
      align-items: center;
    }}
    .badges {{ display: flex; flex-wrap: wrap; gap: 0.45rem; align-items: center; }}
    .badge {{
      display: inline-flex;
      align-items: center;
      gap: 0.25rem;
      padding: 0.26rem 0.65rem;
      border-radius: 999px;
      font-size: 0.78rem;
      font-weight: 600;
    }}
    .badge-ok {{ background: var(--ok-bg); color: var(--ok-text); }}
    .badge-warn {{ background: var(--warn-bg); color: var(--warn-text); }}
    .badge-err {{ background: var(--err-bg); color: var(--err-text); }}
    .badge-neutral {{ background: var(--surface-muted); color: var(--text); }}
    .badge-gold {{ background: color-mix(in srgb, var(--gold) 18%, transparent); color: var(--gold); border: 1px solid color-mix(in srgb, var(--gold) 35%, transparent); }}

    .stats-grid {{
      display: grid;
      grid-template-columns: repeat(2, 1fr);
      gap: 0.7rem;
      margin-bottom: 1.1rem;
    }}
    @media (min-width: 720px) {{
      .stats-grid {{
        grid-template-columns: repeat(4, 1fr);
        gap: 0.85rem;
      }}
    }}
    .stat-card, .panel {{
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: var(--radius);
      padding: 1rem 1.15rem;
      box-shadow: var(--shadow);
    }}
    .panel {{ margin-bottom: 1.25rem; }}
    .stat-label {{ font-size: 0.8rem; color: var(--muted); font-weight: 600; text-transform: uppercase; letter-spacing: 0.04em; }}
    .stat-value {{ font-size: 1.65rem; font-weight: 700; margin-top: 0.15rem; color: var(--accent); }}

    .flash {{
      padding: 0.85rem 1rem;
      border-radius: var(--radius);
      margin-bottom: 1.1rem;
      font-weight: 600;
      border: 1px solid transparent;
    }}
    .flash-ok {{ background: var(--ok-bg); color: var(--ok-text); border-color: #9dd4ad; }}
    .flash-error {{ background: var(--err-bg); color: var(--err-text); border-color: #f5bcbc; }}

    /* Barra de pestañas con scroll horizontal seguro en móvil */
    .tabs-bar {{
      display: flex;
      justify-content: space-between;
      flex-wrap: wrap;
      align-items: center;
      gap: 0.75rem;
      margin-bottom: 1.1rem;
    }}
    .tablist {{
      display: flex;
      gap: 0.35rem;
      max-width: 100%;
      overflow-x: auto;
      scrollbar-width: none;
      padding: 0.25rem;
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 999px;
      box-shadow: var(--shadow);
    }}
    .tablist::-webkit-scrollbar {{ display: none; }}
    .tab-btn {{
      border: none;
      background: transparent;
      color: var(--muted);
      padding: 0.5rem 0.85rem;
      min-height: 40px;
      border-radius: 999px;
      font: inherit;
      font-size: 0.86rem;
      font-weight: 700;
      white-space: nowrap;
      cursor: pointer;
    }}
    .tab-btn[aria-selected="true"] {{
      background: var(--accent);
      color: #fff;
    }}
    .tab-panel[hidden] {{ display: none; }}

    .field {{
      display: flex;
      flex-direction: column;
      gap: 0.3rem;
      margin-bottom: 0.95rem;
    }}
    label {{ font-weight: 600; font-size: 0.9rem; }}
    .hint {{ color: var(--muted); font-size: 0.83rem; }}
    input[type="text"], input[type="url"], textarea, select {{
      width: 100%;
      font: inherit;
      font-size: max(0.95rem, 1em);
      padding: 0.6rem 0.75rem;
      min-height: 44px;
      border: 1px solid var(--border);
      border-radius: 10px;
      background: var(--surface-soft);
      color: var(--text);
    }}
    textarea {{ min-height: 120px; resize: vertical; line-height: 1.45; }}
    input:focus-visible, textarea:focus-visible, select:focus-visible, button:focus-visible, a:focus-visible {{
      outline: 3px solid #2563eb;
      outline-offset: 2px;
    }}
    input:user-invalid {{
      border-color: #c62828;
      background: var(--err-bg);
    }}
    fieldset {{
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 0.65rem 0.9rem;
      margin: 0 0 0.95rem 0;
    }}
    legend {{ font-weight: 600; font-size: 0.88rem; padding: 0 0.35rem; }}
    .radio-row {{
      display: flex;
      flex-wrap: wrap;
      gap: 1.15rem;
      margin-top: 0.25rem;
    }}
    .inline-check {{
      display: inline-flex;
      align-items: center;
      gap: 0.45rem;
      font-weight: 500;
      min-height: 40px;
      cursor: pointer;
    }}
    input[type="radio"], input[type="checkbox"] {{
      width: 1.15rem;
      height: 1.15rem;
      accent-color: var(--accent);
    }}

    .btn-row {{ display: flex; flex-wrap: wrap; gap: 0.45rem; align-items: center; }}
    button, .btn-link {{
      display: inline-flex;
      align-items: center;
      justify-content: center;
      gap: 0.35rem;
      min-height: 42px;
      padding: 0.45rem 0.9rem;
      border-radius: 10px;
      border: 1px solid var(--border);
      background: var(--surface-muted);
      color: var(--text);
      font: inherit;
      font-size: 0.88rem;
      font-weight: 600;
      cursor: pointer;
      text-decoration: none;
    }}
    button.sm {{
      min-height: 36px;
      padding: 0.35rem 0.7rem;
      font-size: 0.82rem;
    }}
    button.primary, .btn-link.primary {{
      background: var(--accent);
      border-color: var(--accent);
      color: #fff;
    }}
    button.primary:hover, .btn-link.primary:hover {{ background: var(--accent-hover); }}
    button.gold {{
      background: var(--gold);
      border-color: var(--gold);
      color: #fff;
    }}
    button.danger {{
      background: var(--err-bg);
      border-color: color-mix(in srgb, var(--err-text) 35%, transparent);
      color: var(--err-text);
    }}

    .section-head {{
      display: flex;
      flex-wrap: wrap;
      justify-content: space-between;
      align-items: center;
      gap: 0.75rem;
      margin-bottom: 1rem;
    }}
    .filter-pills {{ display: flex; flex-wrap: wrap; gap: 0.45rem; }}
    .filter-pills a.active {{
      background: var(--accent);
      border-color: var(--accent);
      color: #fff;
    }}

    /* Tarjetas de vista previa estilo Facebook / Zumbido */
    .cards-grid {{
      display: grid;
      grid-template-columns: repeat(auto-fill, minmax(min(100%, 380px), 1fr));
      gap: 1.15rem;
      align-items: start;
    }}
    .sources-grid {{
      display: grid;
      grid-template-columns: repeat(auto-fill, minmax(min(100%, 420px), 1fr));
      gap: 0.9rem;
    }}
    .post-preview-card {{
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: var(--radius);
      box-shadow: var(--shadow);
      overflow: hidden;
      display: flex;
      flex-direction: column;
    }}
    .fb-post-header {{
      display: flex;
      flex-direction: column;
      gap: 0.5rem;
      padding: 0.9rem 1rem 0.65rem 1rem;
    }}
    .badge {{
      white-space: nowrap;
    }}
    .fb-author {{
      display: flex;
      align-items: center;
      gap: 0.65rem;
      min-width: 0;
    }}
    .fb-avatar {{
      width: 42px;
      height: 42px;
      border-radius: 50%;
      object-fit: cover;
      border: 1.5px solid var(--accent);
      flex-shrink: 0;
    }}
    .fb-author-name {{
      font-weight: 700;
      font-size: 0.95rem;
      line-height: 1.25;
    }}
    .fb-meta-sub {{
      font-size: 0.78rem;
      color: var(--muted);
    }}
    .fb-preview-body {{
      padding: 0.15rem 1rem 0.85rem 1rem;
      font-size: 0.92rem;
      line-height: 1.5;
      white-space: pre-wrap;
      word-break: break-word;
    }}
    .fb-preview-headline {{
      font-weight: 700;
      font-size: 1rem;
      margin-bottom: 0.35rem;
      color: var(--text);
    }}
    .fb-media-wrap {{
      position: relative;
      background: var(--surface-soft);
      border-top: 1px solid var(--border);
      border-bottom: 1px solid var(--border);
    }}
    .fb-media-badge {{
      position: absolute;
      top: 0.55rem;
      right: 0.55rem;
      z-index: 2;
      background: rgba(15, 22, 18, 0.82);
      color: #fff;
      font-size: 0.76rem;
      font-weight: 700;
      padding: 0.25rem 0.6rem;
      border-radius: 999px;
    }}
    .fb-media-grid {{
      display: grid;
      gap: 2px;
      grid-template-columns: 1fr;
    }}
    .fb-media-grid.count-2 {{
      grid-template-columns: 1fr 1fr;
    }}
    .fb-media-grid.count-multi {{
      grid-template-columns: 1fr 1fr;
    }}
    .fb-media-item {{
      position: relative;
      background: #101411;
      overflow: hidden;
    }}
    .fb-media-item img, .fb-media-item video {{
      display: block;
      width: 100%;
      max-height: 300px;
      object-fit: cover;
    }}
    .fb-media-grid.count-2 .fb-media-item img,
    .fb-media-grid.count-multi .fb-media-item img {{
      aspect-ratio: 4 / 3;
      max-height: 200px;
    }}
    .fb-media-item.omitted img {{
      opacity: 0.35;
      filter: grayscale(70%);
    }}
    .omitted-tag {{
      position: absolute;
      inset: auto 0.4rem 0.4rem 0.4rem;
      background: rgba(0, 0, 0, 0.78);
      color: #fff;
      font-size: 0.72rem;
      text-align: center;
      padding: 0.2rem 0.35rem;
      border-radius: 6px;
    }}
    .fb-card-footer {{
      padding: 0.85rem 1rem 1rem 1rem;
      background: var(--surface-soft);
      display: flex;
      flex-direction: column;
      gap: 0.65rem;
      margin-top: auto;
    }}
    details.edit-box {{
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 0.45rem 0.7rem;
      background: var(--surface);
    }}
    details.edit-box summary {{
      cursor: pointer;
      font-weight: 600;
      font-size: 0.86rem;
      padding: 0.2rem 0;
    }}
    .source-card {{
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 0.9rem 1rem;
      background: var(--surface-soft);
    }}
    .source-top {{
      display: flex;
      flex-wrap: wrap;
      justify-content: space-between;
      align-items: flex-start;
      gap: 0.6rem;
      margin-bottom: 0.5rem;
    }}
    .inline-form {{
      display: flex;
      flex-wrap: wrap;
      gap: 0.45rem;
      align-items: center;
    }}
    .inline-form select {{
      width: auto;
      min-width: 170px;
      min-height: 38px;
      padding: 0.35rem 0.6rem;
      font-size: 0.86rem;
    }}
    .url-link {{
      color: var(--accent);
      word-break: break-all;
      font-size: 0.82rem;
      font-weight: 500;
    }}
    .meta {{ color: var(--muted); font-size: 0.8rem; }}
    .empty-state {{ color: var(--muted); font-style: italic; margin: 0.5rem 0; }}
    .word-grid {{
      display: flex;
      flex-wrap: wrap;
      gap: 0.5rem;
      margin-top: 0.75rem;
    }}
    .word-chip {{
      display: inline-flex;
      align-items: center;
      gap: 0.45rem;
      padding: 0.25rem 0.6rem;
      border-radius: 999px;
      border: 1px solid var(--border);
      background: var(--surface-soft);
      font-size: 0.85rem;
    }}
    .word-chip form {{ display: inline; margin: 0; }}
    .word-chip button {{
      min-height: 28px;
      padding: 0.1rem 0.45rem;
      font-size: 0.78rem;
    }}
    @media (min-width: 820px) {{
      .grid-2 {{
        display: grid;
        grid-template-columns: 1fr 1fr;
        gap: 1rem;
      }}
    }}
  </style>
</head>
<body>
  <div class="container">
    <header class="topbar">
      <div class="brand">
        <img class="brand-logo" src="/brand/logo.jpg" alt="Logo Zumbido Informativo">
        <div>
          <h1>Zumbido Informativo · Centro Editorial</h1>
          <p class="sub">Página FB destino: <strong>{escape(settings.fb_page_id or "Sin configurar")}</strong> · Revisión automática cada {settings.poll_interval_minutes} min</p>
        </div>
      </div>
      <div class="top-actions">
        <div class="badges">
          {mode_badge}
          {session_badge}
        </div>
        <button type="button" class="sm" id="theme-toggle" aria-pressed="false">🌙 Modo oscuro</button>
      </div>
    </header>

    {flash_html}

    <section class="stats-grid" aria-label="Resumen">
      <div class="stat-card">
        <div class="stat-label">Páginas activas</div>
        <div class="stat-value">{active_sources_count} / {len(sources)}</div>
      </div>
      <div class="stat-card">
        <div class="stat-label">Pendientes de aprobar</div>
        <div class="stat-value">{pending_count}</div>
      </div>
      <div class="stat-card">
        <div class="stat-label">Publicadas (últimas {len(drafts)})</div>
        <div class="stat-value">{published_count}</div>
      </div>
      <div class="stat-card">
        <div class="stat-label">Palabras protegidas</div>
        <div class="stat-value">{len(word_filters)}</div>
      </div>
    </section>

    <div class="tabs-bar">
      <div class="tablist" role="tablist" aria-label="Secciones del panel">
        <button type="button" class="tab-btn" role="tab" id="tab-drafts" aria-controls="panel-drafts" aria-selected="true">📰 Publicaciones ({len(filtered_drafts)})</button>
        <button type="button" class="tab-btn" role="tab" id="tab-sources" aria-controls="panel-sources" aria-selected="false">📡 Páginas ({len(sources)})</button>
        <button type="button" class="tab-btn" role="tab" id="tab-tools" aria-controls="panel-tools" aria-selected="false">📲 Respaldo, FB y Filtros</button>
      </div>
      <div class="btn-row">
        <button type="button" class="gold" id="quick-add-source">+ Agregar página</button>
        <form action="/sources/check" method="POST">
          <button type="submit" class="primary">🔍 Revisar páginas ahora</button>
        </form>
        <form action="/facebook/check" method="POST">
          <button type="submit">🔌 Verificar FB</button>
        </form>
        <form action="/portal/sync" method="POST">
          <button type="submit">🌐 Sincronizar portal</button>
        </form>
        <a class="btn-link" href="{portal_url}" target="_blank" rel="noopener noreferrer">↗ Portal web</a>
      </div>
    </div>

    <section id="panel-drafts" class="tab-panel" role="tabpanel" aria-labelledby="tab-drafts">
      <div class="panel">
        <div class="section-head" style="margin-bottom:0.25rem;">
          <div>
            <h2 style="margin-bottom:0.2rem;">Tarjetas de vista previa (cómo saldrán publicadas)</h2>
            <p class="sub">Revisa la portada, cuántas fotos lleva y el texto exacto antes de publicar en Facebook y el portal web.</p>
          </div>
          <nav class="filter-pills" aria-label="Filtrar publicaciones">
            {_filter_link("Todos", None, status_filter)}
            {_filter_link("Pendientes", DraftStatus.PENDING.value, status_filter)}
            {_filter_link("Programados", DraftStatus.SCHEDULED.value, status_filter)}
            {_filter_link("Publicados", DraftStatus.PUBLISHED.value, status_filter)}
            {_filter_link("Fallidos", DraftStatus.FAILED.value, status_filter)}
            {_filter_link("Descartados", DraftStatus.DISCARDED.value, status_filter)}
          </nav>
        </div>
      </div>
      <div class="cards-grid">
        {drafts_html}
      </div>
    </section>

    <section id="panel-sources" class="tab-panel" role="tabpanel" aria-labelledby="tab-sources" hidden>
      <div class="panel" aria-labelledby="add-source-heading">
        <h2 id="add-source-heading">Agregar página con un solo enlace</h2>
        <form action="/sources" method="POST" aria-labelledby="add-source-heading">
          <div class="field">
            <label for="source-url">Link de la página de Facebook, sitio web o RSS *</label>
            <span class="hint">Solo pega el enlace; el bot detecta automáticamente el nombre y el tipo.</span>
            <input type="url" id="source-url" name="url" required autocorrect="off" autocapitalize="none" spellcheck="false" placeholder="https://www.facebook.com/NayaritNoticias">
          </div>

          <div class="grid-2">
            <div class="field">
              <label for="source-name">Nombre personalizado (opcional)</label>
              <input type="text" id="source-name" name="name" maxlength="100" placeholder="Déjalo vacío para detectarlo automáticamente">
            </div>
            <div class="field">
              <label for="source-category">Enfoque / Categoría editorial</label>
              <select id="source-category" name="default_category">
                {source_cat_options}
              </select>
            </div>
          </div>

          <fieldset>
            <legend>Tipo de fuente</legend>
            <div class="radio-row">
              <label class="inline-check" for="type-auto">
                <input type="radio" id="type-auto" name="source_type" value="auto" checked>
                Detectar automáticamente
              </label>
              <label class="inline-check" for="type-fb">
                <input type="radio" id="type-fb" name="source_type" value="{SourceType.FACEBOOK.value}">
                Facebook
              </label>
              <label class="inline-check" for="type-rss">
                <input type="radio" id="type-rss" name="source_type" value="{SourceType.RSS.value}">
                Feed RSS
              </label>
            </div>
          </fieldset>

          <div class="field">
            <label class="inline-check" for="auto-publish">
              <input type="checkbox" id="auto-publish" name="auto_publish" value="true">
              Publicar automáticamente sin esperar aprobación en Telegram
            </label>
            <label class="inline-check" for="include-attribution">
              <input type="checkbox" id="include-attribution" name="include_attribution" value="true">
              Agregar referencia de la fuente (ℹ️ Vía: ...) al final de la nota
            </label>
          </div>

          <button type="submit" class="primary">Agregar página</button>
        </form>
      </div>

      <div class="panel" aria-labelledby="sources-heading">
        <div class="section-head">
          <div>
            <h2 id="sources-heading" style="margin-bottom:0.2rem;">Páginas y medios monitoreados</h2>
            <p class="sub">Comparación automática con IA: {"activa" if settings.trending_auto_publish_enabled else "pausada"} (auto-publica si una noticia coincide en <strong>{settings.trending_min_sources} o más</strong> medios distintos).</p>
          </div>
          <form action="/sources/check" method="POST">
            <button type="submit" class="primary">Revisar todas ahora</button>
          </form>
        </div>
        <div class="sources-grid">
          {sources_rows}
        </div>
      </div>
    </section>

    <section id="panel-tools" class="tab-panel" role="tabpanel" aria-labelledby="tab-tools" hidden>
      <div class="grid-2" style="margin-bottom:1.1rem;">
        <section class="panel" aria-labelledby="fb-connect-heading">
          <h2 id="fb-connect-heading">🔌 Conectar / Cambiar Página de Facebook</h2>
          <p class="sub" style="margin-bottom:0.75rem;">
            Página actual configurada: <strong>{escape(settings.fb_page_id or "Sin configurar")}</strong>.
            Si creaste una página nueva (ej. <em>Zumbido Noticias</em>) o Meta invalidó la sesión tras un cambio de contraseña:
          </p>
          <ol class="sub" style="margin:0 0 0.85rem 1.2rem;padding:0;line-height:1.45;">
            <li>En el menú superior de Meta Developers entra a <strong>Herramientas → Explorador de la API Graph</strong> (o usa el botón de abajo).</li>
            <li>A la derecha elige tu app <strong>ZancudoBot</strong>, agrega permisos <code>pages_show_list</code>, <code>pages_manage_posts</code> y <code>pages_read_engagement</code>, y pulsa el botón azul <strong>Generate Access Token / Generar token de acceso</strong>.</li>
            <li>En <em>Usuario o página</em> selecciona <strong>Zumbido Noticias</strong>, copia el token NUEVO (<code>EAA...</code>) y pégalo abajo.</li>
          </ol>
          <div class="btn-row" style="margin-bottom:0.85rem;">
            <a class="btn-link" href="https://developers.facebook.com/tools/explorer/" target="_blank" rel="noopener noreferrer">↗ Abrir Explorador de la API Graph</a>
          </div>
          <form action="/facebook/connect" method="POST" aria-labelledby="fb-connect-heading">
            <div class="field">
              <label for="fb-page-hint">Enlace, ID o nombre de la nueva página</label>
              <input type="text" id="fb-page-hint" name="page_hint" value="https://www.facebook.com/profile.php?id=61597309081423" placeholder="Ej. Zumbido Noticias o URL de la página">
            </div>
            <div class="field">
              <label for="fb-page-token">Token de Meta Graph API Explorer *</label>
              <input type="password" id="fb-page-token" name="page_token" required placeholder="EAA...">
            </div>
            <div class="btn-row">
              <button type="submit" class="primary">🔌 Conectar y guardar en .env</button>
            </div>
          </form>
        </section>

        <section class="panel" aria-labelledby="backup-heading">
          <h2 id="backup-heading">💾 Respaldo Histórico de Publicaciones</h2>
          <p class="sub" style="margin-bottom:0.85rem;">
            Aunque una página de Facebook se cierre o borre, tus notas e imágenes siguen seguras aquí (<strong>{published_count}</strong> en vista reciente + base SQLite completa y portal web).
            Descarga un ZIP portable con base de datos, JSON, Markdown y todas las fotos/videos publicados.
          </p>
          <div class="btn-row">
            <a class="btn-link primary" href="/backup/download">💾 Descargar respaldo completo (.ZIP)</a>
            <form action="/backup/create" method="POST">
              <button type="submit">📦 Guardar copia en servidor</button>
            </form>
          </div>
          <p class="hint" style="margin-top:0.7rem;">También puedes pedir el respaldo directo en tu Telegram con <strong>/respaldo</strong> (se genera respaldo automático diario en <code>data/backups/</code>).</p>
        </section>
      </div>

      <div class="grid-2">
        <section class="panel" aria-labelledby="qr-heading">
          <h2 id="qr-heading">Código QR · La Audiencia Zumba (Telegram)</h2>
          <p class="sub" style="margin-bottom:0.85rem;">Descarga este QR para publicarlo en tu Página de Facebook o imprimirlo. Quien lo escanee abrirá <strong>@{escape(settings.telegram_bot_username)}</strong> para enviarte notas, fotos o reportes ciudadanos.</p>
          <div class="btn-row">
            <img src="/qr.png" alt="QR Buzón Zumbido Informativo" style="width:170px;height:auto;border-radius:10px;border:1px solid var(--border);">
            <div class="field">
              <a class="btn-link primary" href="/qr.png" download="qr_buzon_zumbido.png">Descargar QR en PNG</a>
              <span class="hint">Enlace directo: https://t.me/{escape(settings.telegram_bot_username)}?start=reporte</span>
            </div>
          </div>
        </section>

        <section class="panel" aria-labelledby="filters-heading">
          <h2 id="filters-heading">Diccionario de palabras protegidas (anti-bloqueo FB)</h2>
          <p class="sub" style="margin-bottom:0.85rem;">Se reemplazan automáticamente en cada redacción para cuidar el alcance.</p>
          <form action="/filters" method="POST" aria-labelledby="filters-heading">
            <div class="grid-2">
              <div class="field">
                <label for="filter-word">Palabra a proteger *</label>
                <input type="text" id="filter-word" name="word" required placeholder="Ej. matar">
              </div>
              <div class="field">
                <label for="filter-repl">Reemplazo *</label>
                <input type="text" id="filter-repl" name="replacement" required placeholder="Ej. m4t4r">
              </div>
            </div>
            <button type="submit" class="primary">Agregar / Actualizar palabra</button>
          </form>
          <div class="word-grid">
            {filters_html}
          </div>
        </section>
      </div>

      <section class="panel" aria-labelledby="routines-heading" style="margin-bottom:1.1rem;">
        <h2 id="routines-heading">⏰ Rutinas Diarias y Espaciado Anti-Spam</h2>
        <p class="sub" style="margin-bottom:0.85rem;">
          Intervalo mínimo entre publicaciones consecutivas: <strong>{settings.min_publish_interval_minutes} min</strong>.
          Configura publicaciones automáticas diarias de <em>Consejos Virales</em> o <em>Historias</em> a una hora fija.
        </p>
        <form action="/routines" method="POST" class="inline-form" style="margin-bottom:0.9rem;">
          <select name="kind" aria-label="Tipo de rutina">
            <option value="consejo">💡 Consejo Viral</option>
            <option value="historia">🎬 Historia / Leyenda</option>
          </select>
          <input type="time" name="daily_time" value="09:00" required style="width:auto;min-height:38px;">
          <input type="text" name="topic" placeholder="Tema opcional (vacío = IA elige tema fresco)" style="min-width:240px;flex:1;min-height:38px;">
          <button type="submit" class="primary">➕ Agregar rutina diaria</button>
        </form>
        <div class="sources-grid">
          {routines_html}
        </div>
      </section>

      <section class="panel" aria-labelledby="logo-bank-heading">
        <h2 id="logo-bank-heading">🛡 Banco de Logos Detectados ({len(logo_bank)})</h2>
        <p class="sub" style="margin-bottom:0.85rem;">Logos externos detectados con Gemini Visión y guardados para compararlos localmente en futuras fotos (cubrir con el sello de Zumbido, recortar franja o difuminar).</p>
        <div class="sources-grid">
          {logos_html}
        </div>
      </section>
    </section>
  </div>

  <script>
    (() => {{
      const root = document.documentElement;
      const themeBtn = document.getElementById("theme-toggle");
      const savedTheme = localStorage.getItem("bootfpub_theme");
      if (savedTheme === "dark") {{
        root.setAttribute("data-theme", "dark");
        if (themeBtn) {{
          themeBtn.setAttribute("aria-pressed", "true");
          themeBtn.textContent = "☀️ Modo claro";
        }}
      }}
      if (themeBtn) {{
        themeBtn.addEventListener("click", () => {{
          const isDark = root.getAttribute("data-theme") === "dark";
          const next = isDark ? "light" : "dark";
          root.setAttribute("data-theme", next);
          localStorage.setItem("bootfpub_theme", next);
          themeBtn.setAttribute("aria-pressed", String(!isDark));
          themeBtn.textContent = next === "dark" ? "☀️ Modo claro" : "🌙 Modo oscuro";
        }});
      }}

      const tabs = Array.from(document.querySelectorAll('[role="tab"]'));
      const panels = Array.from(document.querySelectorAll('[role="tabpanel"]'));
      function activateTab(tabId) {{
        tabs.forEach((btn) => {{
          const active = btn.id === tabId;
          btn.setAttribute("aria-selected", String(active));
        }});
        panels.forEach((panel) => {{
          const targetId = panel.getAttribute("aria-labelledby");
          panel.hidden = targetId !== tabId;
        }});
        sessionStorage.setItem("bootfpub_active_tab", tabId);
      }}

      tabs.forEach((btn) => {{
        btn.addEventListener("click", () => activateTab(btn.id));
      }});

      const quickAdd = document.getElementById("quick-add-source");
      if (quickAdd) {{
        quickAdd.addEventListener("click", () => {{
          activateTab("tab-sources");
          const input = document.getElementById("source-url");
          if (input) input.focus();
        }});
      }}

      const urlParams = new URLSearchParams(window.location.search);
      const flashMsg = urlParams.get("msg") || "";
      if (flashMsg.includes("Fuente")) {{
        activateTab("tab-sources");
      }} else if (flashMsg.includes("Filtro") || flashMsg.includes("filtro") || flashMsg.includes("Logo") || flashMsg.includes("logo")) {{
        activateTab("tab-tools");
      }} else if (urlParams.has("status")) {{
        activateTab("tab-drafts");
      }} else {{
        const prevTab = sessionStorage.getItem("bootfpub_active_tab");
        if (prevTab && document.getElementById(prevTab)) {{
          activateTab(prevTab);
        }}
      }}

      // Vista previa en vivo mientras editas el texto en cada tarjeta
      document.querySelectorAll("textarea[data-preview-target]").forEach((ta) => {{
        const target = document.getElementById(ta.dataset.previewTarget);
        if (!target) return;
        ta.addEventListener("input", () => {{
          const raw = ta.value || "";
          const lines = raw.split("\\n");
          const first = lines.shift() || "";
          target.innerHTML = "";
          if (first.trim()) {{
            const head = document.createElement("div");
            head.className = "fb-preview-headline";
            head.textContent = first;
            target.appendChild(head);
          }}
          const rest = document.createElement("div");
          rest.textContent = lines.join("\\n").replace(/^\\n+/, "");
          target.appendChild(rest);
        }});
      }});
    }})();
  </script>
</body>
</html>
"""


def _render_category_options(selected: PostCategory, include_auto: bool) -> str:
    options: list[str] = []
    for cat in PostCategory:
        if cat == PostCategory.AUTO and not include_auto:
            continue
        is_sel = " selected" if cat == selected else ""
        label = CATEGORY_LABELS.get(cat, cat.value)
        options.append(f'<option value="{cat.value}"{is_sel}>{escape(label)}</option>')
    return "".join(options)


def _filter_link(label: str, value: str | None, current: str | None) -> str:
    href = "/" if value is None else f"/?status={value}"
    active = "active" if value == current else ""
    return f'<a href="{href}" class="btn-link {active}">{escape(label)}</a>'


def _render_source_item(src: Source) -> str:
    type_label = "FACEBOOK" if src.source_type == SourceType.FACEBOOK else "RSS"
    state_badge = (
        '<span class="badge badge-ok">Activa</span>'
        if src.enabled
        else '<span class="badge badge-warn">Pausada</span>'
    )
    auto_badge = (
        '<span class="badge badge-neutral">Auto-publicar</span>'
        if src.auto_publish
        else '<span class="badge badge-neutral">Aprobar en Telegram</span>'
    )
    attr_badge = (
        '<span class="badge badge-neutral">Con origen</span>'
        if src.include_attribution
        else '<span class="badge badge-neutral">Sin origen</span>'
    )
    cat_label = CATEGORY_LABELS.get(src.default_category, src.default_category.value)
    toggle_label = "Pausar" if src.enabled else "Activar"
    auto_label = "Aprobación manual" if src.auto_publish else "Auto-publicar"
    attr_label = "Quitar origen" if src.include_attribution else "Incluir origen"
    last_checked = src.last_checked_at or "Nunca"
    cat_opts = _render_category_options(src.default_category, include_auto=True)

    return f"""
    <article class="source-card">
      <div class="source-top">
        <div>
          <strong>#{src.id} · {escape(src.name)}</strong>
          <div class="badges" style="margin-top:0.35rem;">
            <span class="badge badge-neutral">{type_label}</span>
            <span class="badge badge-neutral">{escape(cat_label)}</span>
            {state_badge}
            {auto_badge}
            {attr_badge}
          </div>
        </div>
        <div class="btn-row">
          <form action="/sources/{src.id}/toggle" method="POST">
            <button type="submit" class="sm">{toggle_label}</button>
          </form>
          <form action="/sources/{src.id}/auto" method="POST">
            <button type="submit" class="sm">{auto_label}</button>
          </form>
          <form action="/sources/{src.id}/attribution" method="POST">
            <button type="submit" class="sm">{attr_label}</button>
          </form>
          <form action="/sources/{src.id}/delete" method="POST">
            <button type="submit" class="sm danger">Eliminar</button>
          </form>
        </div>
      </div>
      <div><a class="url-link" href="{escape(src.url)}" target="_blank" rel="noopener noreferrer">{escape(src.url)}</a></div>
      <div class="meta" style="margin:0.3rem 0 0.5rem 0;">Última revisión: {escape(last_checked)}</div>
      <form action="/sources/{src.id}/category" method="POST" class="inline-form">
        <label for="src-cat-{src.id}">Enfoque:</label>
        <select id="src-cat-{src.id}" name="default_category">{cat_opts}</select>
        <button type="submit" class="sm">Guardar enfoque</button>
      </form>
    </article>
    """


def _render_preview_body_html(caption: str) -> str:
    text = caption.strip()
    if not text:
        return '<div class="meta">(Sin texto todavía. Abre "Editar texto" abajo para redactar uno.)</div>'
    lines = text.splitlines()
    headline = lines[0].strip()
    rest = "\n".join(lines[1:]).lstrip("\n")
    head_html = f'<div class="fb-preview-headline">{escape(headline)}</div>' if headline else ""
    rest_html = f"<div>{escape(rest)}</div>" if rest else ""
    return f"{head_html}{rest_html}"


def _render_draft_media_html(draft: DraftPost) -> tuple[str, int, int]:
    """Genera la vista previa visual de imágenes/videos del borrador."""
    local_items: list[tuple[int, str, bool]] = []
    img_count = 0
    vid_count = 0
    for idx, raw_path in enumerate(draft.local_media_paths):
        p = Path(raw_path)
        if not p.is_file():
            continue
        is_video = p.suffix.lower() in _VIDEO_EXTENSIONS
        if is_video:
            vid_count += 1
        else:
            img_count += 1
        local_items.append((idx, f"/media/{draft.id}/{idx}", is_video))

    if local_items:
        shown = local_items[:4]
        grid_cls = "fb-media-grid"
        if len(shown) == 2:
            grid_cls += " count-2"
        elif len(shown) >= 3:
            grid_cls += " count-multi"

        if vid_count > 0:
            badge_text = "🎬 Video listo para publicar"
        elif img_count > 1:
            pub_count = 1 if draft.single_photo_only else min(img_count, 10)
            badge_text = f"📸 Publicará {pub_count} de {img_count} fotos"
        else:
            badge_text = "🖼 1 foto lista"

        cells: list[str] = []
        img_seen = 0
        for idx, url, is_video in shown:
            if is_video:
                cells.append(f'<div class="fb-media-item"><video controls preload="metadata" src="{escape(url)}"></video></div>')
            else:
                img_seen += 1
                omitted = draft.single_photo_only and img_seen > 1
                cls = "fb-media-item omitted" if omitted else "fb-media-item"
                extra = '<div class="omitted-tag">Omitida (solo 1 foto)</div>' if omitted else ""
                cells.append(f'<div class="{cls}"><img src="{escape(url)}" alt="Vista previa {idx + 1}" loading="lazy">{extra}</div>')

        html = f"""
        <div class="fb-media-wrap">
          <span class="fb-media-badge">{escape(badge_text)}</span>
          <div class="{grid_cls}">{"".join(cells)}</div>
        </div>
        """
        return html, img_count, vid_count

    remote_imgs = [u for u in draft.image_urls[:2] if "fbcdn" not in u and "scontent" not in u]
    if remote_imgs:
        cells = [
            f'<div class="fb-media-item"><img src="{escape(u)}" alt="Imagen remota" loading="lazy"></div>'
            for u in remote_imgs
        ]
        grid_cls = "fb-media-grid count-2" if len(remote_imgs) == 2 else "fb-media-grid"
        html = f"""
        <div class="fb-media-wrap">
          <span class="fb-media-badge">🖼 Imagen detectada</span>
          <div class="{grid_cls}">{"".join(cells)}</div>
        </div>
        """
        return html, len(remote_imgs), 0

    return "", 0, 0


def _render_routine_item(r: DailyRoutine) -> str:
    label = "💡 Consejo Viral" if r.kind == "consejo" else "🎬 Historia / Leyenda"
    badge = '<span class="badge badge-ok">Activa</span>' if r.enabled else '<span class="badge badge-neutral">Pausada</span>'
    toggle_lbl = "Pausar" if r.enabled else "Activar"
    topic_txt = escape(r.topic) if r.topic else "Tema automático con IA"
    last_txt = escape(r.last_run_date or "aún sin ejecutar")
    return f"""
    <article class="source-card">
      <div class="source-top">
        <div>
          <strong>#{r.id} · {label} · 🕒 {escape(r.daily_time)} diario</strong>
          <div class="meta">{topic_txt} · Última ejecución: {last_txt}</div>
        </div>
        {badge}
      </div>
      <div class="btn-row">
        <form action="/routines/{r.id}/toggle" method="POST"><button type="submit" class="sm">{toggle_lbl}</button></form>
        <form action="/routines/{r.id}/delete" method="POST"><button type="submit" class="sm danger">🗑 Eliminar</button></form>
      </div>
    </article>
    """


def _render_draft_card(draft: DraftPost) -> str:
    badge_map = {
        DraftStatus.PENDING: '<span class="badge badge-warn">Pendiente</span>',
        DraftStatus.SCHEDULED: f'<span class="badge badge-gold">⏰ Programado {escape(format_local_schedule(draft.scheduled_for))}</span>',
        DraftStatus.PUBLISHED: '<span class="badge badge-ok">Publicado</span>',
        DraftStatus.DISCARDED: '<span class="badge badge-neutral">Descartado</span>',
        DraftStatus.FAILED: '<span class="badge badge-err">Con error</span>',
    }
    status_badge = badge_map[draft.status]
    cat_badge = f'<span class="badge badge-gold">{escape(CATEGORY_LABELS.get(draft.category, draft.category.value))}</span>'
    uncertain_badge = (
        '<span class="badge badge-warn">❓ Sin confirmar categoría</span>'
        if draft.category_uncertain and draft.status in (DraftStatus.PENDING, DraftStatus.FAILED)
        else ""
    )

    media_html, img_count, _ = _render_draft_media_html(draft)
    preview_body = _render_preview_body_html(draft.caption)

    origin_note = ""
    clean_source = (draft.source_name or "").strip()
    if clean_source.lower() not in ("", "telegram", "facebook", "zumbido informativo"):
        origin_note = f" · Origen detectado: {clean_source}"

    age_label, is_old = describe_source_age(draft.source_published_at, draft.created_at)
    old_badge = '<span class="badge badge-warn">⏳ Publicación antigua</span>' if is_old else ""

    link_html = (
        f'<div><a class="url-link" href="{escape(draft.link_url)}" target="_blank" rel="noopener noreferrer">🔗 Nota original</a></div>'
        if draft.link_url
        else ""
    )
    err_html = (
        f'<div class="meta" style="color:var(--err-text);">Error: {escape(draft.error_message)}</div>'
        if draft.error_message
        else ""
    )
    fb_html = ""
    if draft.fb_post_id:
        if draft.fb_post_id.startswith("web_only_"):
            fb_label = f"🌐 Publicado solo en portal web ({escape(draft.published_at or '')})"
        else:
            fb_label = f"Post ID en Facebook: <strong>{escape(draft.fb_post_id)}</strong> · {escape(draft.published_at or '')}"
        fb_html = f'<div class="meta">{fb_label}</div>'

    footer_html = ""
    if draft.status in (DraftStatus.PENDING, DraftStatus.FAILED, DraftStatus.SCHEDULED):
        cat_opts = _render_category_options(draft.category, include_auto=False)
        attr_checked = " checked" if draft.include_attribution else ""
        photo_controls = ""
        if img_count >= 1:
            toggle_btn = (
                f'<form action="/drafts/{draft.id}/photos/toggle" method="POST"><button type="submit" class="sm">'
                + (f"📸 Publicar todas ({min(img_count, 10)})" if draft.single_photo_only else "🖼 Solo 1 foto")
                + "</button></form>"
                if img_count > 1
                else ""
            )
            photo_controls = f"""
            <div class="btn-row">
              {toggle_btn}
              <form action="/drafts/{draft.id}/photos/crop/bottom" method="POST"><button type="submit" class="sm">✂️ Recortar abajo</button></form>
              <form action="/drafts/{draft.id}/photos/crop/top" method="POST"><button type="submit" class="sm">🖼 Mitad superior</button></form>
              <form action="/drafts/{draft.id}/generate-image" method="POST"><button type="submit" class="sm">🎨 Crear imagen IA</button></form>
              <form action="/drafts/{draft.id}/photos/clear" method="POST"><button type="submit" class="sm danger">🗑 Quitar foto</button></form>
            </div>
            """
        else:
            photo_controls = f"""
            <div class="btn-row">
              <form action="/drafts/{draft.id}/generate-image" method="POST"><button type="submit" class="sm">🎨 Crear imagen IA</button></form>
            </div>
            """

        footer_html = f"""
        <div class="fb-card-footer">
          <form action="/drafts/{draft.id}/category" method="POST" class="inline-form">
            <select id="draft-cat-{draft.id}" name="category" aria-label="Enfoque">{cat_opts}</select>
            <label class="inline-check" for="draft-attr-{draft.id}" style="min-height:36px;font-size:0.82rem;">
              <input type="checkbox" id="draft-attr-{draft.id}" name="include_attribution" value="true"{attr_checked}>
              Agregar origen
            </label>
            <button type="submit" class="sm">Aplicar</button>
          </form>
          {photo_controls}
          <details class="edit-box">
            <summary>✏️ Editar texto manualmente</summary>
            <form action="/drafts/{draft.id}/caption" method="POST" style="margin-top:0.5rem;">
              <div class="field" style="margin-bottom:0.5rem;">
                <label for="caption-{draft.id}" style="font-size:0.82rem;">Texto de publicación (vista previa arriba en vivo)</label>
                <textarea id="caption-{draft.id}" name="caption" data-preview-target="preview-body-{draft.id}" required>{escape(draft.caption)}</textarea>
              </div>
              <button type="submit" class="sm">Guardar texto</button>
            </form>
          </details>
          <div class="btn-row">
            <form action="/drafts/{draft.id}/publish" method="POST">
              <button type="submit" class="primary">✅ Publicar en FB</button>
            </form>
            <form action="/drafts/{draft.id}/publish-web" method="POST">
              <button type="submit">🌐 Solo portal web</button>
            </form>
            <form action="/drafts/{draft.id}/schedule" method="POST" class="inline-form">
              <input type="time" name="publish_time" value="18:00" style="width:auto;min-height:36px;" aria-label="Hora programada">
              <button type="submit" name="mode" value="time" class="sm">⏰ Programar hora</button>
              <button type="submit" name="mode" value="auto" class="sm">⏳ Espaciar</button>
            </form>
            <form action="/drafts/{draft.id}/discard" method="POST">
              <button type="submit" class="danger">🗑 Descartar</button>
            </form>
            {link_html}
          </div>
          {err_html}
        </div>
        """
    else:
        unpub_label = (
            "🗑 Retirar del portal"
            if (draft.fb_post_id or "").startswith("web_only_")
            else "🗑 Eliminar de FB"
        )
        unpub_btn = (
            f'<form action="/drafts/{draft.id}/unpublish" method="POST"><button type="submit" class="sm danger">{unpub_label}</button></form>'
            if draft.status == DraftStatus.PUBLISHED and draft.fb_post_id
            else ""
        )
        repub_btn = (
            f'<form action="/drafts/{draft.id}/republish-fb" method="POST"><button type="submit" class="sm">♻️ Re-publicar en nueva FB</button></form>'
            if draft.status == DraftStatus.PUBLISHED
            else ""
        )
        footer_html = f"""
        <div class="fb-card-footer">
          {fb_html}
          <div class="btn-row">
            {repub_btn}
            {unpub_btn}
            {link_html}
          </div>
        </div>
        """

    return f"""
    <article class="post-preview-card">
      <header class="fb-post-header">
        <div class="fb-author">
          <img class="fb-avatar" src="/brand/logo.jpg" alt="Zumbido Informativo">
          <div>
            <div class="fb-author-name">Zumbido Informativo</div>
            <div class="fb-meta-sub">Borrador #{draft.id}{escape(origin_note)}</div>
            <div class="fb-meta-sub">🕒 {escape(age_label)}</div>
          </div>
        </div>
        <div class="badges">
          {cat_badge}
          {old_badge}
          {uncertain_badge}
          {status_badge}
        </div>
      </header>
      <div class="fb-preview-body" id="preview-body-{draft.id}">{preview_body}</div>
      {media_html}
      {footer_html}
    </article>
    """


def _render_filter_chip(rule: WordFilterRule) -> str:
    return f"""
    <div class="word-chip">
      <span><strong>{escape(rule.word)}</strong> → {escape(rule.replacement)}</span>
      <form action="/filters/{rule.id}/delete" method="POST">
        <button type="submit" class="danger" aria-label="Eliminar {escape(rule.word)}">✕</button>
      </form>
    </div>
    """


def _render_logo_bank_item(entry: LogoBankEntry) -> str:
    action_labels = {
        "cover": "Cubrir con sello Zumbido",
        "crop_bottom": "Recortar franja inferior",
        "blur": "Difuminar esquina",
    }
    act_text = action_labels.get(entry.action, entry.action)
    return f"""
    <article class="source-card">
      <div class="btn-row" style="justify-content:space-between;align-items:flex-start;">
        <div class="btn-row">
          <img src="/logos/{entry.id}/image" alt="Logo detectado #{entry.id}" style="width:68px;height:68px;object-fit:contain;border-radius:8px;border:1px solid var(--border);background:#fff;">
          <div>
            <strong>#{entry.id} · {escape(entry.source_name or "Origen externo")}</strong>
            <div class="badges" style="margin-top:0.25rem;">
              <span class="badge badge-neutral">{escape(entry.location)}</span>
              <span class="badge badge-gold">{escape(act_text)}</span>
              <span class="badge badge-ok">{entry.hits} coincidencia(s)</span>
            </div>
            <div class="meta" style="margin-top:0.25rem;">{escape(entry.description or "Sin descripción")}</div>
          </div>
        </div>
        <form action="/logos/{entry.id}/delete" method="POST">
          <button type="submit" class="sm danger">Eliminar</button>
        </form>
      </div>
    </article>
    """
