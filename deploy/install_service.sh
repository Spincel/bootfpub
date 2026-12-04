#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
UNIT_DIR="${HOME}/.config/systemd/user"
UNIT_FILE="${UNIT_DIR}/bootfpub.service"

mkdir -p "${UNIT_DIR}"
sed "s|__WORKDIR__|${PROJECT_DIR}|g" "${PROJECT_DIR}/deploy/bootfpub.service" > "${UNIT_FILE}"

systemctl --user daemon-reload
systemctl --user enable --now bootfpub.service

echo "Servicio instalado y activo en: ${UNIT_FILE}"
systemctl --user status bootfpub.service --no-pager || true
