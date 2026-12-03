#!/usr/bin/env bash
#
# Pack this repository's packages and build Docs' images from them.
#
# Packs the frontend into dist/ with npm, builds the backend sdist in the
# Docs app-dev container, serves dist/ over HTTP for the duration of the
# build (the package build args are HTTP URLs), then builds Docs' frontend
# and backend images with --network host so their build containers reach the
# server on the host's localhost. The server is stopped when the builds end.
#
# The environment comes from the Makefile docs-images target.

set -euo pipefail

DOCS_DIR="${DOCS_DIR:?DOCS_DIR must be set to a Docs checkout}"
COMPOSE="${COMPOSE:?COMPOSE must be set to the docker compose command of the Docs checkout}"
BACKEND_DIR="${BACKEND_DIR:?}"
MOUNT_TARGET="${MOUNT_TARGET:?MOUNT_TARGET must be set to the container path of backend/}"
DIST_DIR="${DIST_DIR:?DIST_DIR must be set to the repo dist folder}"
PORT="${DOCS_DIST_PORT:-}"

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

if [[ ! -f "${DOCS_DIR}/src/frontend/Dockerfile" ]]; then
  echo "error: DOCS_DIR does not point at a Docs checkout." >&2
  echo "  DOCS_DIR=${DOCS_DIR}" >&2
  exit 1
fi

server_pid=""
cleanup() {
  if [[ -n "${server_pid}" ]]; then
    kill "${server_pid}" 2>/dev/null || true
  fi
}
trap cleanup EXIT INT TERM

mkdir -p "${DIST_DIR}"
# dist/ is dedicated to this target; drop stale tarballs before packing.
rm -f "${DIST_DIR}"/*.tgz "${DIST_DIR}"/*.tar.gz

# The sources are consumed twice: packed here as plain files, then as URLs by
# the image builds through the HTTP server started below.
(cd "${REPO_DIR}/frontend" && npm pack --pack-destination "${DIST_DIR}")

# The backend sdist is built on the host with uv, from a throwaway copy that
# keeps setuptools' egg-info writes out of the working tree.
backend_copy="$(mktemp -d)"
trap 'rm -rf "${backend_copy}"; cleanup' EXIT
cp -r "${BACKEND_DIR}/." "${backend_copy}"
(cd "${backend_copy}" && uv build --sdist --out-dir "${DIST_DIR}")

# A free port unless one is forced with DOCS_DIST_PORT.
if [[ -z "${PORT}" ]]; then
  PORT="$(python3 -c 'import socket
s = socket.socket()
s.bind(("127.0.0.1", 0))
print(s.getsockname()[1])
s.close()')"
fi

python3 -m http.server "${PORT}" --bind 127.0.0.1 --directory "${DIST_DIR}" &
server_pid=$!

frontend_tgz="$(find "${DIST_DIR}" -maxdepth 1 -name '*.tgz' -print -quit)"
backend_sdist="$(find "${DIST_DIR}" -maxdepth 1 -name '*.tar.gz' -print -quit)"

frontend_url="http://localhost:${PORT}/$(basename "${frontend_tgz}")"
backend_url="http://localhost:${PORT}/$(basename "${backend_sdist}")"

# Docs' image builds run with --network host so localhost:<port> with the
# URLs resolves to the host's HTTP server, and the packages are baked in
# (frontend inlined by the yarn build, backend pip-installed from the sdist).
docker build --network host \
  -f "${DOCS_DIR}/src/frontend/Dockerfile" \
  --target frontend-production \
  -t impress:frontend-lti \
  --build-arg API_ORIGIN=http://localhost:8085 \
  --build-arg PUBLISH_AS_MIT=false \
  --build-arg SW_DEACTIVATED=true \
  --build-arg "DOCS_FRONTEND_PLUGINS=@workspacecommons/docs-plugin-lti@${frontend_url}" \
  "${DOCS_DIR}"

docker build --network host \
  -f "${DOCS_DIR}/Dockerfile" \
  --target backend-development \
  -t impress:backend-lti \
  --build-arg "DOCS_BACKEND_PLUGINS=${backend_url}" \
  "${DOCS_DIR}"
