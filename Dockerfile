# BraveRave для сервера (VPS). Запускается через deploy/docker-compose.yml, см. deploy/README.md.
# Ubuntu 24.04: на нём же собраны официальные образы Playwright, Chromium ставится со всеми библиотеками.
FROM ubuntu:24.04

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PATH=/opt/venv/bin:$PATH \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    SITE_CHECKER_CONFIG=/srv/braverave/config.yaml \
    SITE_CHECKER_DATA=/srv/braverave/data \
    TZ=UTC

# Python 3.12 + шрифты (хинди, тамильский и т. п., иначе на скриншотах квадратики).
# libatomic1 нужен самому установщику Playwright (его node), без него сборка падает.
RUN apt-get update \
 && apt-get install -y --no-install-recommends python3 python3-venv ca-certificates libatomic1 \
      fonts-noto-core tzdata curl \
 && python3 -m venv /opt/venv \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir . \
 && playwright install --with-deps chromium \
 && rm -rf /var/lib/apt/lists/* /root/.cache \
 && useradd --uid 10001 --create-home --shell /usr/sbin/nologin braverave \
 && mkdir -p /srv/braverave && chown braverave:braverave /srv/braverave

# Версия для страницы «Обновление» (коммит и дата, их передаёт deploy/lib.sh). В конце, чтобы не сбивать кэш сборки.
ARG BRAVERAVE_VERSION=dev
ENV BRAVERAVE_VERSION=${BRAVERAVE_VERSION}

# Не root: даже если в программе найдётся дыра, сервер целиком она не отдаст.
USER braverave
VOLUME ["/srv/braverave"]
EXPOSE 8000

HEALTHCHECK --interval=60s --timeout=10s --start-period=60s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=8).status == 200 else 1)"

# Только 127.0.0.1: снаружи программа доступна лишь через Caddy (https). Caddy и программа
# в одной сети хоста, поэтому заголовки X-Forwarded-* от Caddy программа считает своими.
CMD ["site-checker", "serve", "--host", "127.0.0.1", "--port", "8000"]
