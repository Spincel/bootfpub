# bootfpub

Bot en Python para **monitorear notas periodísticas** (desde feeds RSS de medios y páginas/perfiles públicos de Facebook) y **compartir enlaces, fotos o textos directamente desde Telegram**, pasando por una **cola de aprobación con vista previa** antes de publicar en tu Página de Facebook mediante la **Meta Graph API** oficial.

---

## Características principales

1. **Compartir al instante por Telegram**:
   - Envía un enlace de cualquier portal de noticias: extrae automáticamente título, resumen, imagen (`og:image` / JSON-LD) y medio.
   - Envía un enlace de una publicación de Facebook: extrae el texto, imágenes y enlace externo (usando tu sesión autorizada si es necesario).
   - Envía o reenvía una foto o texto plano desde Telegram para crear una publicación en tu página.
2. **Monitoreo periódico automático (RSS + Facebook)**:
   - Revisa cada `POLL_INTERVAL_MINUTES` tus fuentes registradas sin duplicar notas ya vistas (SQLite).
   - Envía cada nueva nota a tu chat de Telegram con botones inline: **✅ Publicar en FB**, **✏️ Editar texto**, **🗑 Descartar** y **🔗 Ver nota original**.
3. **Publicación oficial en tu Página de Facebook**:
   - Usa Meta Graph API (`/{page-id}/feed` y `/{page-id}/photos`).
   - Incluye modo **`DRY_RUN=true`** por defecto para probar todo el flujo en Telegram sin publicar todavía en tu página real.

---

## 1. Instalación

Requisitos previos: `uv` (ya instalado) y conexión a internet.

```bash
# 1. Instalar dependencias del proyecto
uv sync

# 2. Instalar el navegador Chromium para Playwright (necesario si monitoreas perfiles/páginas de Facebook)
uv run playwright install chromium

# 3. Copiar la configuración de ejemplo
cp .env.example .env
```

---

## 2. Cómo obtener los tokens paso a paso

### A) Telegram Bot Token y tu User ID

1. Abre Telegram y busca a **[@BotFather](https://t.me/BotFather)**.
2. Envía `/newbot`, ponle nombre y un `@username` terminado en `bot`.
3. Copia el token que te entrega y pégalo en `TELEGRAM_BOT_TOKEN` dentro de `.env`.
4. Para saber tu ID numérico de usuario, escribe a **[@userinfobot](https://t.me/userinfobot)** (o envíale `/start` a tu propio bot con una lista vacía y el bot te responderá con tu ID).
5. Coloca ese número en `TELEGRAM_ALLOWED_USER_IDS` y `TELEGRAM_ADMIN_CHAT_ID`.

### B) Meta / Facebook Page Access Token (para publicar en TU Página)

> Necesitas tener rol de Administrador / Control total en la Página de Facebook donde vas a publicar.

1. Entra a [Meta for Developers](https://developers.facebook.com/) y crea una App nueva (tipo **Business / Negocios** o "Otro" → Empresa).
2. En el panel izquierdo agrega o verifica acceso a la **API Graph** y en **Herramientas → Explorador de la API Graph** (`Graph API Explorer`):
   - Selecciona tu App.
   - En **Usuario o página**, elige **Obtener token de acceso de la página** (*Get Page Access Token*).
   - Marca los permisos:
     - `pages_show_list`
     - `pages_read_engagement`
     - `pages_manage_posts`
   - Autoriza con tu cuenta y selecciona **tu Página de Facebook**.
3. Para que el token no expire en 1 hora, conviértelo a **Token de larga duración** (o Page Token permanente):
   - En el Explorador de la API Graph haz clic en el ícono de información (`i`) junto al token → **Abrir en Depurador de tokens de acceso** → **Ampliar token de acceso**.
   - Si intercambias un *User Long-Lived Token* y consultas `GET /me/accounts?access_token=USER_LONG_LIVED_TOKEN`, el `access_token` de tu página que regresa **no caduca** mientras mantengas los permisos activos.
4. Copia el **ID de tu Página** en `FB_PAGE_ID` y el **Page Access Token** en `FB_PAGE_ACCESS_TOKEN` dentro de `.env`.

> **Nota sobre App en modo Desarrollo vs Live**: mientras tu app en Meta esté en modo Desarrollo, puedes publicar en tu propia página usando tu cuenta administradora sin necesidad de App Review.

---

## 3. Sesión de Facebook para leer perfiles/páginas (opcional pero recomendado)

Facebook suele exigir sesión iniciada para mostrar el feed de muchas páginas o perfiles. Para guardar tu sesión de forma segura y local:

```bash
uv run bootfpub login-fb
```

Se abrirá una ventana de Chromium en `facebook.com`. Inicia sesión manualmente (y resuelve cualquier verificación que Meta te pida). Cuando veas tu inicio normal, presiona `ENTER` en la terminal para guardar la sesión en `data/fb_session.json`.

> Si en algún momento Facebook pide re-autenticación o checkpoint durante el monitoreo automático, el bot se detendrá de forma segura y te avisará por Telegram para que vuelvas a correr `uv run bootfpub login-fb`.

---

## 4. Uso diario

### Iniciar el bot y el panel web

```bash
uv run bootfpub run-bot
```

Al iniciar, además del bot en Telegram, se levanta el **panel web local** en `http://127.0.0.1:8765` para agregar/pausar páginas de Facebook y feeds RSS, revisar fuentes bajo demanda y editar o aprobar borradores desde el navegador.

Con `DRY_RUN=true` en `.env`, podrás probar enviando links, editando textos y presionando **Publicar en FB** (simulará la publicación sin tocar tu página real). Cuando estés listo para publicar de verdad, cambia `DRY_RUN=false` en `.env` y reinicia el bot.

### Comandos disponibles en Telegram

- `/start` — Ayuda y estado actual (`DRY_RUN` o `PRODUCCIÓN`).
- `/agregar_rss Nombre | https://medio.com/rss.xml` — Agrega un feed RSS periodístico.
- `/agregar_fb Nombre | https://www.facebook.com/pagina` — Agrega una página/perfil de Facebook.
- `/fuentes` — Lista todas las fuentes configuradas.
- `/pausar <id>` / `/activar <id>` / `/eliminar <id>` — Administra fuentes.
- `/revisar` — Fuerza una revisión inmediata de todas las fuentes activas.
- `/pendientes` — Reenvía los borradores pendientes de aprobación.
- `/cancelar` — Cancela la edición de texto actual.

### Comandos útiles en CLI

```bash
# Agregar una fuente desde terminal
uv run bootfpub add-source rss "El Universal" "https://www.eluniversal.com.mx/rss.xml"
uv run bootfpub add-source facebook "Medio Local" "https://www.facebook.com/MedioLocal"

# Listar fuentes
uv run bootfpub list-sources

# Hacer una revisión única sin levantar el bot de Telegram
uv run bootfpub check-once
```

---

## 5. Mantener el bot siempre encendido (servicio systemd)

Para que el bot arranque automáticamente cada vez que enciendas la computadora y se reinicie si se cae la red:

```bash
bash deploy/install_service.sh
```

Comandos útiles para administrarlo:

```bash
# Ver estado actual
systemctl --user status bootfpub.service

# Ver logs en tiempo real
journalctl --user -u bootfpub.service -f

# Reiniciar después de editar .env
systemctl --user restart bootfpub.service

# Detener o deshabilitar arranque automático
systemctl --user stop bootfpub.service
systemctl --user disable bootfpub.service
```

---

## 6. Ejecutar pruebas

```bash
uv run pytest
```
