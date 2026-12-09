# syntax=docker/dockerfile:1.7
# ==============================================================================
# Image de l'API FastAPI Lafiya (processus web, app.main:app)
# - Base python:3.13-slim (Debian), épinglée par empreinte (mise à jour par
#   Dependabot). Alpine a été écartée le 2026-12-09 : pymongo n'y existe pas
#   en paquet précompilé et devait être compilé depuis ses sources (ADR-028)
# - Dépendances installées par uv depuis uv.lock (--frozen), paquets
#   précompilés uniquement (--no-build : aucun script d'installation exécuté),
#   avec un cache BuildKit : une modification du code ne réinstalle rien
# - Exécution par l'utilisateur non root fastapiuser (UID 10001), code en
#   lecture seule (propriété de root)
# Déployée sur Fly.io (port 8000, fly.toml). La même image lance le worker ou
# l'application de validation en changeant la commande (voir README).
# ==============================================================================

ARG PYTHON_IMAGE=python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7
ARG UV_IMAGE=ghcr.io/astral-sh/uv:0.13.13@sha256:b22461f453ec935bce4a4c3f81f6a0b108868936a28d19ba268187a561bb27af

FROM ${UV_IMAGE} AS uv

# ---- Étape 1 : environnement virtuel ------------------------------------------
FROM ${PYTHON_IMAGE} AS builder

COPY --from=uv /uv /bin/uv

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/opt/venv

WORKDIR /build

# Seuls pyproject.toml et uv.lock comptent pour cette couche ; le cache uv
# reste sur la machine de build et n'entre pas dans l'image
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    uv sync --frozen --no-dev --no-install-project --no-editable --no-build

# ---- Étape 2 : image d'exécution ----------------------------------------------
FROM ${PYTHON_IMAGE} AS runtime

LABEL org.opencontainers.image.title="lafiya-api" \
      org.opencontainers.image.description="API FastAPI de l'assistant WhatsApp Lafiya"

# Correctifs de sécurité de Debian, pip inutile à l'exécution, utilisateur
# système sans shell ni répertoire personnel
RUN apt-get update \
 && apt-get upgrade --yes --no-install-recommends \
 && rm -rf /var/lib/apt/lists/* \
 && python -m pip uninstall --yes --quiet pip \
 && groupadd --system --gid 10001 fastapiuser \
 && useradd --system --uid 10001 --gid fastapiuser --no-create-home \
      --shell /usr/sbin/nologin fastapiuser

ENV PATH="/opt/venv/bin:${PATH}" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY --from=builder /opt/venv /opt/venv
COPY app ./app

# UID numérique : vérifiable par Kubernetes (runAsNonRoot) sans lire /etc/passwd
USER 10001:10001

EXPOSE 8000

# L'image slim n'a ni curl ni wget : contrôle par Python, déjà présent
HEALTHCHECK --interval=15s --timeout=3s --start-period=30s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=2)"]

# Un processus par conteneur (on multiplie les conteneurs, pas les workers) ;
# sans en-tête Server ; arrêt propre en 8 s pour vider le buffer de logs
# MongoDB, avant l'arrêt forcé par Fly.io (kill_timeout de 10 s)
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-server-header", "--timeout-graceful-shutdown", "8"]
