"""Configuración centralizada cargada desde variables de entorno y archivo .env."""

from pathlib import Path
from typing import Annotated

from pydantic import field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class Settings(BaseSettings):
    """Configuración principal de bootfpub."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    telegram_bot_token: str = ""
    telegram_bot_username: str = "autofpost_bot"
    telegram_allowed_user_ids: Annotated[list[int], NoDecode] = []
    telegram_admin_chat_id: int | None = None
    public_submissions_enabled: bool = True
    public_submissions_hourly_limit: int = 5
    trending_auto_publish_enabled: bool = True
    trending_min_sources: int = 3

    fb_page_id: str = ""
    fb_page_access_token: str = ""
    fb_app_id: str = ""
    fb_app_secret: str = ""
    fb_graph_api_version: str = "v22.0"

    dry_run: bool = True
    poll_interval_minutes: int = 15
    min_publish_interval_minutes: int = 20
    max_items_per_source: int = 5

    db_path: str = "data/bootfpub.db"
    downloads_dir: str = "data/downloads"
    fb_storage_state_path: str = "data/fb_session.json"
    fb_headless: bool = True

    web_enabled: bool = True
    web_host: str = "127.0.0.1"
    web_port: int = 8765

    include_source_attribution: bool = False
    page_slogan: str = "🦟 Zumbido Informativo — Zumbando la Noticia en Nayarit y México"
    watermark_enabled: bool = True

    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.5-flash-lite"
    gemini_image_model: str = "gemini-2.5-flash-image"
    hf_api_token: str = ""
    video_ai_to_note_image: bool = True

    web_repo_path: str = "../zumbidoinformativo-web"
    web_site_domain: str = "https://zumbidoinformativo.online"
    web_auto_push: bool = True
    web_sync_interval_minutes: int = 30

    @field_validator("telegram_allowed_user_ids", mode="before")
    @classmethod
    def parse_allowed_user_ids(cls, value: object) -> list[int]:
        """Acepta lista, entero único o cadena separada por comas."""
        if value is None or value == "":
            return []
        if isinstance(value, int):
            return [value]
        if isinstance(value, str):
            cleaned = value.strip().strip("[]")
            if not cleaned:
                return []
            return [int(item.strip()) for item in cleaned.split(",") if item.strip()]
        if isinstance(value, (list, tuple, set)):
            return [int(item) for item in value]
        raise ValueError("TELEGRAM_ALLOWED_USER_IDS debe ser una lista o enteros separados por coma")

    @property
    def db_file(self) -> Path:
        return Path(self.db_path)

    @property
    def downloads_path(self) -> Path:
        return Path(self.downloads_dir)

    @property
    def fb_session_path(self) -> Path:
        return Path(self.fb_storage_state_path)

    def ensure_directories(self) -> None:
        """Crea directorios locales necesarios para SQLite, descargas y sesión."""
        self.db_file.parent.mkdir(parents=True, exist_ok=True)
        self.downloads_path.mkdir(parents=True, exist_ok=True)
        self.fb_session_path.parent.mkdir(parents=True, exist_ok=True)


def update_env_values(updates: dict[str, str], env_path: Path = Path(".env")) -> None:
    """Actualiza o agrega variables clave=valor en .env preservando comentarios."""
    clean_updates = {k.strip(): str(v).replace("\n", "").strip() for k, v in updates.items() if k.strip()}
    if not clean_updates:
        return

    lines = env_path.read_text(encoding="utf-8").splitlines() if env_path.is_file() else []
    seen: set[str] = set()
    new_lines: list[str] = []

    for line in lines:
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            key = stripped.split("=", 1)[0].strip()
            if key in clean_updates:
                new_lines.append(f"{key}={clean_updates[key]}")
                seen.add(key)
                continue
        new_lines.append(line)

    for key, value in clean_updates.items():
        if key not in seen:
            new_lines.append(f"{key}={value}")

    env_path.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
