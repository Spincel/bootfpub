"""Punto de entrada CLI para ejecutar el bot, el panel web, iniciar sesión en Facebook o revisar fuentes."""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys

import uvicorn

from bootfpub.bot.telegram_bot import build_application, register_bot_commands
from bootfpub.config import Settings
from bootfpub.db import Database
from bootfpub.extractors.fb_scraper import interactive_facebook_login
from bootfpub.models import SourceType
from bootfpub.publishers.facebook_graph import FacebookPagePublisher
from bootfpub.publishers.web_exporter import WebPortalExporter
from bootfpub.scheduler import SourceMonitorService
from bootfpub.web.app import create_web_app


def _configure_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    )


def _build_services(
    settings: Settings,
) -> tuple[Database, FacebookPagePublisher, WebPortalExporter, SourceMonitorService]:
    settings.ensure_directories()
    db = Database(settings.db_file)
    publisher = FacebookPagePublisher(
        page_id=settings.fb_page_id,
        access_token=settings.fb_page_access_token,
        api_version=settings.fb_graph_api_version,
        dry_run=settings.dry_run,
    )
    web_exporter = WebPortalExporter(settings=settings, db=db)
    monitor = SourceMonitorService(
        settings=settings,
        db=db,
        publisher=publisher,
        web_exporter=web_exporter,
    )
    return db, publisher, web_exporter, monitor


async def _run_bot_and_web(
    settings: Settings,
    db: Database,
    publisher: FacebookPagePublisher,
    web_exporter: WebPortalExporter,
    monitor: SourceMonitorService,
) -> None:
    """Ejecuta el bot de Telegram (polling + scheduler) junto con el panel web local."""
    app = build_application(settings, db, publisher, monitor, web_exporter=web_exporter)
    controller = app.bot_data.get("controller")

    if not settings.web_enabled:
        async with app:
            await app.start()
            await register_bot_commands(app)
            assert app.updater is not None
            await app.updater.start_polling()
            try:
                await asyncio.Event().wait()
            finally:
                await app.updater.stop()
                await app.stop()
        return

    web_app = create_web_app(
        settings=settings,
        db=db,
        publisher=publisher,
        monitor=monitor,
        telegram_controller=controller,
        telegram_bot=app.bot,
        web_exporter=web_exporter,
    )
    uvi_config = uvicorn.Config(
        web_app,
        host=settings.web_host,
        port=settings.web_port,
        log_level="warning",
    )
    server = uvicorn.Server(uvi_config)

    async with app:
        await app.start()
        await register_bot_commands(app)
        assert app.updater is not None
        await app.updater.start_polling()
        print(f"[bootfpub] Panel web disponible en http://{settings.web_host}:{settings.web_port}")
        try:
            await server.serve()
        finally:
            await app.updater.stop()
            await app.stop()


def main(argv: list[str] | None = None) -> int:
    """CLI principal de bootfpub."""
    _configure_logging()
    parser = argparse.ArgumentParser(
        prog="bootfpub",
        description="Bot de monitoreo de notas (Facebook/RSS/Links) con aprobación en Telegram y panel web.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("run-bot", help="Inicia el bot de Telegram, el monitoreo periódico y el panel web.")
    sub.add_parser("run-web", help="Inicia únicamente el panel web local.")
    sub.add_parser("login-fb", help="Abre Chromium para iniciar sesión manualmente en Facebook.")
    sub.add_parser("check-once", help="Revisa todas las fuentes activas una sola vez y guarda borradores.")
    sub.add_parser("sync-web", help="Exporta notas publicadas al repositorio web y hace git push.")

    add_src = sub.add_parser("add-source", help="Agrega una fuente RSS o de Facebook desde CLI.")
    add_src.add_argument("type", choices=["facebook", "rss"], help="Tipo de fuente")
    add_src.add_argument("name", help="Nombre visible del medio o perfil")
    add_src.add_argument("url", help="URL de la página de Facebook o del feed RSS")

    sub.add_parser("list-sources", help="Lista las fuentes configuradas en SQLite.")

    args = parser.parse_args(argv)
    settings = Settings()

    if args.command == "login-fb":
        asyncio.run(interactive_facebook_login(settings.fb_session_path))
        return 0

    db, publisher, web_exporter, monitor = _build_services(settings)
    try:
        if args.command == "add-source":
            src = db.add_source(
                name=args.name,
                source_type=SourceType(args.type),
                url=args.url,
            )
            print(f"Fuente agregada #{src.id} [{src.source_type.value}] {src.name} -> {src.url}")
            return 0

        if args.command == "list-sources":
            sources = db.list_sources()
            if not sources:
                print("No hay fuentes registradas.")
                return 0
            for src in sources:
                status = "ACTIVA" if src.enabled else "PAUSADA"
                print(f"#{src.id} [{src.source_type.value}] {src.name} ({status}) - {src.url}")
            return 0

        if args.command == "check-once":
            summary = asyncio.run(monitor.poll_all_sources())
            print(
                f"Fuentes revisadas: {summary.checked_sources} | "
                f"Nuevos borradores: {len(summary.new_drafts)} | "
                f"Publicados auto: {len(summary.auto_published)} | "
                f"Errores: {len(summary.errors)}"
            )
            for err in summary.errors:
                print(f"ERROR: {err}", file=sys.stderr)
            return 0

        if args.command == "sync-web":
            res = asyncio.run(web_exporter.sync_and_push("chore: sincronización manual desde CLI"))
            print(res.message)
            return 0

        if args.command == "run-web":
            web_app = create_web_app(
                settings=settings,
                db=db,
                publisher=publisher,
                monitor=monitor,
                web_exporter=web_exporter,
            )
            print(f"[bootfpub] Panel web iniciado en http://{settings.web_host}:{settings.web_port}")
            uvicorn.run(web_app, host=settings.web_host, port=settings.web_port, log_level="warning")
            return 0

        if args.command == "run-bot":
            print(f"[bootfpub] Bot iniciado (DRY_RUN={settings.dry_run}). Presiona Ctrl+C para detener.")
            asyncio.run(_run_bot_and_web(settings, db, publisher, web_exporter, monitor))
            return 0
    finally:
        db.close()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
