#!/usr/bin/env bash
# Déploie sur Fly.io l'image publiée par le pipeline dans GHCR.
# 1. Vérifie que l'image a bien été signée par ce workflow (cosign, sans clé) :
#    une image non signée, ou signée ailleurs, n'est jamais déployée.
# 2. La copie dans le registre de l'application Fly.io (registry.fly.io), le
#    seul d'où Fly.io tire une image privée.
# 3. La déploie avec les réglages de CONFIG (fly.toml ou fly.staging.toml).
#
# Entrées : CONFIG, IMAGE (référence GHCR par empreinte), FLY_API_TOKEN,
#           GITHUB_SHA, GITHUB_SERVER_URL, GITHUB_WORKFLOW_REF
# Sortie  : url (GITHUB_OUTPUT)
set -euo pipefail
: "${CONFIG:?}" "${IMAGE:?}" "${FLY_API_TOKEN:?FLY_API_TOKEN absent de l environnement GitHub}"

app="$(sed -n 's/^app = "\(.*\)"$/\1/p' "$CONFIG")"
if [[ -z "$app" ]]; then
  echo "::error::Nom d'application introuvable dans ${CONFIG}"
  exit 1
fi

cosign verify "$IMAGE" \
  --certificate-identity "${GITHUB_SERVER_URL}/${GITHUB_WORKFLOW_REF}" \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com \
  > /dev/null

target="registry.fly.io/${app}:sha-${GITHUB_SHA::12}"
docker pull --quiet "$IMAGE"
docker tag "$IMAGE" "$target"
flyctl auth docker
docker push --quiet "$target"

# Une seule machine par application (--ha=false) : sans cela, le premier
# déploiement en crée deux, et le quota de départ de Fly.io (3 machines par
# organisation) serait dépassé, le bleu-vert doublant aussi les machines
flyctl deploy --config "$CONFIG" --image "$target" --ha=false --wait-timeout 5m

echo "url=https://${app}.fly.dev" >> "$GITHUB_OUTPUT"
echo "${app} : ${target} déployée (${IMAGE})" >> "$GITHUB_STEP_SUMMARY"
