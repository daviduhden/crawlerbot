# Runtime image for bot.py (scraper and frontend roles). Contains only the
# Python runtime dependencies and application files; no SimpleX CLI binaries,
# credentials or databases are baked in. Compose mounts secrets and state
# read-only/read-write as needed and runs with a read-only root filesystem.
FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

# Disable bytecode writes (read-only rootfs friendly) and force unbuffered logs.
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

# Install pinned dependencies before copying source to keep this layer cached.
COPY requirements.txt .
RUN pip install --no-cache-dir --disable-pip-version-check -r requirements.txt

# Non-root UID/GID 1000 matches the rootless userns keep-id mapping and bind-
# mounted data/log ownership; no login shell is needed at runtime.
RUN groupadd -g 1000 crawlerbot \
    && useradd -u 1000 -g 1000 -M -s /usr/sbin/nologin crawlerbot \
    && mkdir -p /app/data /app/logs \
    && chown -R 1000:1000 /app

# Application code, migrations, localization catalogs and the default profile
# image are owned by UID 1000 for non-root reads; compose bind-mounts code
# read-only at runtime and keeps bot-data overridable on the host.
COPY --chown=1000:1000 bot.py community_search.py simplex_link_parser.py link_utils.py security_utils.py net_utils.py config.py db.py i18n.py community_model.py managed_links.py schema_contract.py ./
COPY --chown=1000:1000 migrations ./migrations
COPY --chown=1000:1000 locales ./locales
COPY --chown=1000:1000 bot-data/bot_small.jpg ./bot_small.jpg

# Defaults for standalone use; compose overrides network/DB backend settings.
# BOT_DB_PATH is the default SQLite store (Python sqlite3; not application-
# level SQLCipher-encrypted); optional PostgreSQL is enabled with
# CRAWLER_DB_BACKEND=postgres plus a DSN. Logs go to the mounted /app/logs.
ENV SIMPLEX_WS_URL=ws://127.0.0.1:5225
ENV BOT_DB_PATH=/app/data/crawler.db
ENV BOT_LOG_DIR=/app/logs
ENV BOT_LOG_TO_FILE=1

USER 1000:1000

# bot.py handles SIGTERM/SIGINT for graceful shutdown as container PID 1.
CMD ["python3", "-u", "bot.py"]
