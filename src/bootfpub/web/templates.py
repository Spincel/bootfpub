"""Plantilla HTML limpia y accesible para el panel local de control."""

from __future__ import annotations

from html import escape

from bootfpub.config import Settings
from bootfpub.models import (
    CATEGORY_LABELS,
    DraftPost,
    DraftStatus,
    PostCategory,
    Source,
    SourceType,
    WordFilterRule,
)


def render_dashboard(
    *,
    settings: Settings,
    sources: list[Source],
    drafts: list[DraftPost],
    word_filters: list[WordFilterRule] = (),
    status_filter: str | None = None,
    flash_message: str | None = None,
    flash_kind: str = "info",
) -> str:
    """Renderiza el panel completo en HTML5."""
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

    source_cat_options = _render_category_options(PostCategory.AUTO, include_auto=True)

    return f"""<!DOCTYPE html>
<html lang="es">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Zumbido Informativo · Panel bootfpub</title>
  <style>
    :root {{
      --bg: #f6f4ef;
      --surface: #ffffff;
      --surface-muted: #f0ece3;
      --border: #d8d0c1;
      --text: #1f241f;
      --muted: #5b635a;
      --accent: #2f5d3a;
      --accent-hover: #24482d;
      --warn-bg: #fff3cd;
      --warn-text: #7a5200;
      --ok-bg: #e2f3e7;
      --ok-text: #185c2b;
      --err-bg: #fde8e8;
      --err-text: #9b1c1c;
      --radius: 12px;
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
      max-width: 1080px;
      margin: 0 auto;
      padding: 1.25rem;
    }}
    header.topbar {{
      display: flex;
      flex-wrap: wrap;
      justify-content: space-between;
      align-items: center;
      gap: 1rem;
      margin-bottom: 1.25rem;
      padding-bottom: 1rem;
      border-bottom: 2px solid var(--border);
    }}
    h1 {{ margin: 0; font-size: 1.45rem; }}
    h2 {{ margin: 0 0 0.75rem 0; font-size: 1.15rem; }}
    .sub {{ color: var(--muted); font-size: 0.92rem; margin: 0.25rem 0 0 0; }}
    .badges {{ display: flex; flex-wrap: wrap; gap: 0.5rem; align-items: center; }}
    .badge {{
      display: inline-flex;
      align-items: center;
      padding: 0.3rem 0.65rem;
      border-radius: 999px;
      font-size: 0.8rem;
      font-weight: 600;
    }}
    .badge-ok {{ background: var(--ok-bg); color: var(--ok-text); }}
    .badge-warn {{ background: var(--warn-bg); color: var(--warn-text); }}
    .badge-err {{ background: var(--err-bg); color: var(--err-text); }}
    .badge-neutral {{ background: var(--surface-muted); color: var(--text); }}

    .stats-grid {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(170px, 1fr));
      gap: 0.85rem;
      margin-bottom: 1.25rem;
    }}
    .stat-card, .panel {{
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: var(--radius);
      padding: 1rem 1.15rem;
    }}
    .panel {{ margin-bottom: 1.25rem; }}
    .stat-label {{ font-size: 0.82rem; color: var(--muted); }}
    .stat-value {{ font-size: 1.55rem; font-weight: 700; margin-top: 0.2rem; }}

    .flash {{
      padding: 0.85rem 1rem;
      border-radius: var(--radius);
      margin-bottom: 1.1rem;
      font-weight: 500;
      border: 1px solid transparent;
    }}
    .flash-ok {{ background: var(--ok-bg); color: var(--ok-text); border-color: #b7dfc3; }}
    .flash-error {{ background: var(--err-bg); color: var(--err-text); border-color: #f5bcbc; }}

    .field {{
      display: flex;
      flex-direction: column;
      gap: 0.3rem;
      margin-bottom: 0.95rem;
    }}
    label {{ font-weight: 600; font-size: 0.92rem; }}
    .hint {{ color: var(--muted); font-size: 0.84rem; }}
    input[type="text"], input[type="url"], textarea, select {{
      width: 100%;
      font: inherit;
      font-size: max(1rem, 1em);
      padding: 0.6rem 0.75rem;
      min-height: 44px;
      border: 1px solid #8a8f88;
      border-radius: 8px;
      background: #fff;
      color: var(--text);
    }}
    textarea {{ min-height: 110px; resize: vertical; }}
    input:focus-visible, textarea:focus-visible, select:focus-visible, button:focus-visible, a:focus-visible {{
      outline: 3px solid #0b57d0;
      outline-offset: 2px;
    }}
    input:user-invalid {{
      border-color: #c62828;
      background: #fff5f5;
    }}
    fieldset {{
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 0.7rem 0.9rem;
      margin: 0 0 0.95rem 0;
    }}
    legend {{ font-weight: 600; font-size: 0.9rem; padding: 0 0.35rem; }}
    .radio-row {{
      display: flex;
      flex-wrap: wrap;
      gap: 1.25rem;
      margin-top: 0.25rem;
    }}
    .inline-check {{
      display: inline-flex;
      align-items: center;
      gap: 0.45rem;
      font-weight: 500;
      min-height: 44px;
      cursor: pointer;
    }}
    input[type="radio"], input[type="checkbox"] {{
      width: 1.15rem;
      height: 1.15rem;
      accent-color: var(--accent);
    }}

    .btn-row {{ display: flex; flex-wrap: wrap; gap: 0.5rem; align-items: center; }}
    button, .btn-link {{
      display: inline-flex;
      align-items: center;
      justify-content: center;
      gap: 0.35rem;
      min-height: 44px;
      padding: 0.5rem 0.95rem;
      border-radius: 8px;
      border: 1px solid var(--border);
      background: var(--surface-muted);
      color: var(--text);
      font: inherit;
      font-size: 0.92rem;
      font-weight: 600;
      cursor: pointer;
      text-decoration: none;
    }}
    button.primary {{
      background: var(--accent);
      border-color: var(--accent);
      color: #fff;
    }}
    button.primary:hover {{ background: var(--accent-hover); }}
    button.danger {{
      background: var(--err-bg);
      border-color: #f3c2c2;
      color: var(--err-text);
    }}
    .section-head {{
      display: flex;
      flex-wrap: wrap;
      justify-content: space-between;
      align-items: center;
      gap: 0.75rem;
      margin-bottom: 0.85rem;
    }}
    .source-card, .draft-card {{
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 0.85rem 1rem;
      margin-bottom: 0.75rem;
      background: #fcfbf9;
    }}
    .source-top, .draft-top {{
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
      gap: 0.5rem;
      align-items: center;
      margin-top: 0.5rem;
    }}
    .inline-form select {{
      width: auto;
      min-width: 190px;
    }}
    .url-link {{
      color: #0b57d0;
      word-break: break-all;
      font-size: 0.88rem;
    }}
    .meta {{ color: var(--muted); font-size: 0.84rem; }}
    .empty-state {{ color: var(--muted); font-style: italic; margin: 0.5rem 0; }}
    .filter-pills {{ display: flex; flex-wrap: wrap; gap: 0.45rem; }}
    .filter-pills a.active {{
      background: var(--accent);
      border-color: var(--accent);
      color: #fff;
    }}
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
      background: #fcfbf9;
      font-size: 0.88rem;
    }}
    .word-chip form {{ display: inline; margin: 0; }}
    .word-chip button {{
      min-height: 30px;
      padding: 0.15rem 0.5rem;
      font-size: 0.8rem;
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
      <div>
        <h1>Panel de Control · Zumbido Informativo</h1>
        <p class="sub">Página FB destino: <strong>{escape(settings.fb_page_id or "Sin configurar")}</strong> · Revisión automática cada {settings.poll_interval_minutes} min</p>
      </div>
      <div class="badges">
        {mode_badge}
        {session_badge}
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
    </section>

    <section class="panel" aria-labelledby="add-source-heading">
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
    </section>

    <section class="panel" aria-labelledby="sources-heading">
      <div class="section-head">
        <h2 id="sources-heading">Páginas y medios monitoreados</h2>
        <div class="btn-row">
          <form action="/sources/check" method="POST">
            <button type="submit" class="primary">Revisar todas ahora</button>
          </form>
          <form action="/portal/sync" method="POST">
            <button type="submit">Sincronizar portal web</button>
          </form>
        </div>
      </div>
      {sources_rows}
    </section>

    <section class="panel" aria-labelledby="drafts-heading">
      <div class="section-head">
        <h2 id="drafts-heading">Cola de borradores y publicaciones</h2>
        <nav class="filter-pills" aria-label="Filtrar publicaciones">
          {_filter_link("Todos", None, status_filter)}
          {_filter_link("Pendientes", DraftStatus.PENDING.value, status_filter)}
          {_filter_link("Publicados", DraftStatus.PUBLISHED.value, status_filter)}
          {_filter_link("Descartados", DraftStatus.DISCARDED.value, status_filter)}
        </nav>
      </div>
      {drafts_html}
    </section>

    <section class="panel" aria-labelledby="filters-heading">
      <h2 id="filters-heading">Diccionario de palabras protegidas (anti-bloqueo FB)</h2>
      <p class="sub" style="margin-bottom:0.85rem;">Estas palabras se reemplazan automáticamente en cada redacción para cuidar el alcance de tu página.</p>
      <form action="/filters" method="POST" class="grid-2" aria-labelledby="filters-heading">
        <div class="field">
          <label for="filter-word">Palabra a proteger *</label>
          <input type="text" id="filter-word" name="word" required placeholder="Ej. matar">
        </div>
        <div class="field">
          <label for="filter-repl">Reemplazo *</label>
          <input type="text" id="filter-repl" name="replacement" required placeholder="Ej. m4t4r">
        </div>
        <div>
          <button type="submit" class="primary">Agregar / Actualizar palabra</button>
        </div>
      </form>
      <div class="word-grid">
        {filters_html}
      </div>
    </section>

    <section class="panel" aria-labelledby="qr-heading">
      <h2 id="qr-heading">Código QR · Buzón Ciudadano en Telegram</h2>
      <p class="sub" style="margin-bottom:0.85rem;">Descarga este QR para publicarlo en tu Página de Facebook o imprimirlo. Quien lo escanee abrirá <strong>@{escape(settings.telegram_bot_username)}</strong> para enviarte notas, fotos o reportes que solo se publican cuando tú los apruebes.</p>
      <div class="btn-row">
        <img src="/qr.png" alt="QR Buzón Zumbido Informativo" style="width:170px;height:auto;border-radius:10px;border:1px solid var(--border);">
        <div class="field">
          <a class="btn-link primary" href="/qr.png" download="qr_buzon_zumbido.png" style="background:var(--accent);color:#fff;border-color:var(--accent);">Descargar QR en PNG</a>
          <span class="hint">Enlace directo: https://t.me/{escape(settings.telegram_bot_username)}?start=reporte</span>
        </div>
      </div>
    </section>
  </div>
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
        '<span class="badge badge-neutral">Con referencia</span>'
        if src.include_attribution
        else '<span class="badge badge-neutral">Sin referencia</span>'
    )
    cat_label = CATEGORY_LABELS.get(src.default_category, src.default_category.value)
    toggle_label = "Pausar" if src.enabled else "Activar"
    auto_label = "Cambiar a aprobación manual" if src.auto_publish else "Activar auto-publicar"
    attr_label = "Quitar referencia" if src.include_attribution else "Agregar referencia"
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
            <button type="submit">{toggle_label}</button>
          </form>
          <form action="/sources/{src.id}/auto" method="POST">
            <button type="submit">{auto_label}</button>
          </form>
          <form action="/sources/{src.id}/attribution" method="POST">
            <button type="submit">{attr_label}</button>
          </form>
          <form action="/sources/{src.id}/delete" method="POST">
            <button type="submit" class="danger">Eliminar</button>
          </form>
        </div>
      </div>
      <div><a class="url-link" href="{escape(src.url)}" target="_blank" rel="noopener noreferrer">{escape(src.url)}</a></div>
      <div class="meta">Última revisión: {escape(last_checked)}</div>
      <form action="/sources/{src.id}/category" method="POST" class="inline-form">
        <label for="src-cat-{src.id}">Enfoque:</label>
        <select id="src-cat-{src.id}" name="default_category">{cat_opts}</select>
        <button type="submit">Guardar enfoque</button>
      </form>
    </article>
    """


def _render_draft_card(draft: DraftPost) -> str:
    badge_map = {
        DraftStatus.PENDING: ('<span class="badge badge-warn">Pendiente</span>'),
        DraftStatus.PUBLISHED: ('<span class="badge badge-ok">Publicado</span>'),
        DraftStatus.DISCARDED: ('<span class="badge badge-neutral">Descartado</span>'),
        DraftStatus.FAILED: ('<span class="badge badge-err">Con error</span>'),
    }
    status_badge = badge_map[draft.status]
    cat_badge = f'<span class="badge badge-neutral">{escape(CATEGORY_LABELS.get(draft.category, draft.category.value))}</span>'
    uncertain_badge = (
        '<span class="badge badge-warn">❓ Categoría sin confirmar (elige enfoque)</span>'
        if draft.category_uncertain and draft.status in (DraftStatus.PENDING, DraftStatus.FAILED)
        else ""
    )
    link_html = (
        f'<div><a class="url-link" href="{escape(draft.link_url)}" target="_blank" rel="noopener noreferrer">{escape(draft.link_url)}</a></div>'
        if draft.link_url
        else ""
    )
    err_html = (
        f'<p class="meta" style="color:#9b1c1c;">Error: {escape(draft.error_message)}</p>'
        if draft.error_message
        else ""
    )
    fb_html = (
        f'<p class="meta">Post ID en Facebook: <strong>{escape(draft.fb_post_id)}</strong> · {escape(draft.published_at or "")}</p>'
        if draft.fb_post_id
        else ""
    )

    actions_html = ""
    if draft.status in (DraftStatus.PENDING, DraftStatus.FAILED):
        cat_opts = _render_category_options(draft.category, include_auto=False)
        attr_checked = " checked" if draft.include_attribution else ""
        actions_html = f"""
        <form action="/drafts/{draft.id}/category" method="POST" class="inline-form">
          <label for="draft-cat-{draft.id}">Enfoque:</label>
          <select id="draft-cat-{draft.id}" name="category">{cat_opts}</select>
          <label class="inline-check" for="draft-attr-{draft.id}">
            <input type="checkbox" id="draft-attr-{draft.id}" name="include_attribution" value="true"{attr_checked}>
            Incluir referencia (Vía: {escape(draft.source_name)})
          </label>
          <button type="submit">Aplicar y redactar</button>
        </form>
        <form action="/drafts/{draft.id}/caption" method="POST" style="margin-top:0.65rem;">
          <div class="field">
            <label for="caption-{draft.id}">Texto de publicación</label>
            <textarea id="caption-{draft.id}" name="caption" required>{escape(draft.caption)}</textarea>
          </div>
          <div class="btn-row">
            <button type="submit">Guardar texto</button>
            <button type="submit" formaction="/drafts/{draft.id}/publish" class="primary">Publicar en FB</button>
            <button type="submit" formaction="/drafts/{draft.id}/discard" class="danger">Descartar</button>
          </div>
        </form>
        """
    else:
        actions_html = f'<p style="white-space:pre-wrap; margin:0.5rem 0 0 0;">{escape(draft.caption)}</p>'

    return f"""
    <article class="draft-card">
      <div class="draft-top">
        <div>
          <strong>Borrador #{draft.id} · {escape(draft.source_name)}</strong>
          <div class="meta">Creado: {escape(draft.created_at)}</div>
        </div>
        <div class="badges">
          {cat_badge}
          {uncertain_badge}
          {status_badge}
        </div>
      </div>
      {link_html}
      {err_html}
      {fb_html}
      {actions_html}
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
