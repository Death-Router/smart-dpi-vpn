# Базовый образ закреплён по digest: сборка воспроизводима.
# Обновление: docker pull python:3.12-slim && подставить новый digest.
FROM python:3.12-slim@sha256:5e2bdb1b0d542d5039cffb8181c65930093949194a65c365dfb1b0fe13a4fa5b

ARG APP_VERSION=dev
LABEL org.opencontainers.image.title="zapret2-web" \
      org.opencontainers.image.description="Web UI for zapret2" \
      org.opencontainers.image.version=$APP_VERSION

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    HOME=/tmp \
    PANEL_UID=10001 \
    PANEL_GID=10001

# Зеркала для сборки в сетях с фильтрацией (пусто — штатные источники).
ARG APT_MIRROR=
ARG PIP_INDEX_URL=
ARG PIP_EXTRA_INDEX_URL=
ARG PIP_TRUSTED_HOST=

# util-linux даёт nsenter — через него управляем systemd хоста.
# bash/mawk нужны конвертеру виндовых пресетов.
RUN set -eu; \
    if [ -n "$APT_MIRROR" ]; then \
        for f in /etc/apt/sources.list /etc/apt/sources.list.d/debian.sources; do \
            [ -f "$f" ] && sed -i "s|https\?://deb\.debian\.org|$APT_MIRROR|g" "$f"; \
        done; \
    fi; \
    apt-get update \
 && apt-get install -y --no-install-recommends util-linux bash mawk \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt ./
RUN set -eu; \
    if [ -n "$PIP_INDEX_URL" ]; then export PIP_INDEX_URL; fi; \
    if [ -n "$PIP_EXTRA_INDEX_URL" ]; then export PIP_EXTRA_INDEX_URL; fi; \
    if [ -n "$PIP_TRUSTED_HOST" ]; then export PIP_TRUSTED_HOST; fi; \
    pip install -r requirements.txt

# Короткий git-хэш, передаётся при сборке (см. install-panel.sh/compose).
# Объявлен ПОСЛЕ pip install, чтобы смена ревизии не сбрасывала кэш apt/pip.
ARG APP_REVISION=unknown
ENV APP_REVISION=${APP_REVISION}

# Непривилегированный пользователь панели: числовой UID/GID 10001 должен
# совпадать с правами, которые выдаёт packaging/scripts/panel-permissions.sh.
RUN groupadd --gid 10001 panel \
 && useradd --uid 10001 --gid 10001 --no-create-home --home-dir /tmp \
      --shell /usr/sbin/nologin panel

COPY app ./app
COPY tools ./tools

# Конвертер пресетов обращается к /share/zapret/... как на хосте.
RUN ln -sfn /host/share /share

USER 10001:10001

EXPOSE 8080

# Поддерживает опциональный TLS: WEB_TLS_CERT + WEB_TLS_KEY (см. app/serve.py).
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD ["python", "-m", "app.healthcheck"]

CMD ["python", "-m", "app.serve"]
