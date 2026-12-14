# Aiofox in a container.
#
#   docker build -t aiofox .                     # the HTTP handlers, and Playwright with Chromium
#   docker build --target http -t aiofox:http .  # the HTTP handlers only: a much smaller image
#
# Run the spiders of a project on the host:
#   docker run --rm -v "$PWD:/project" -w /project aiofox crawl myspider

FROM python:3.12-slim AS http

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# Only what building the package needs: a change to the docs, the tests or the
# examples leaves these layers as they are.
COPY pyproject.toml MANIFEST.in setup.py README.md LICENSE ./
COPY aiofox ./aiofox
RUN pip install --no-cache-dir .

RUN useradd --create-home --uid 1000 aiofox && chown -R aiofox:aiofox /app
USER aiofox

ENTRYPOINT ["aiofox"]
CMD ["version"]


FROM http AS browser

# PLAYWRIGHT_VERSION pins the playwright package, for when its Chromium build is
# not on the download host yet. PLAYWRIGHT_DOWNLOAD_HOST points at a mirror of
# the browser downloads, for networks where the official CDN is slow.
ARG PLAYWRIGHT_VERSION=""
ARG PLAYWRIGHT_DOWNLOAD_HOST=""

USER root
# a system directory: the browsers must be reachable by the aiofox user
ENV PLAYWRIGHT_BROWSERS_PATH=/ms-playwright
RUN if [ -n "$PLAYWRIGHT_VERSION" ]; then \
        pip install --no-cache-dir ".[playwright]" "playwright==$PLAYWRIGHT_VERSION"; \
    else \
        pip install --no-cache-dir ".[playwright]"; \
    fi \
    && PLAYWRIGHT_DOWNLOAD_HOST="$PLAYWRIGHT_DOWNLOAD_HOST" python -m playwright install --with-deps chromium \
    && rm -rf /var/lib/apt/lists/* \
    && chown -R aiofox:aiofox /ms-playwright
USER aiofox
