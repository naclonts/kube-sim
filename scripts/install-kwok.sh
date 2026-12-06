#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BIN_DIR="${REPO_ROOT}/bin"
KWOK_VERSION="v0.8.0"
OS="linux"
ARCH="amd64"

mkdir -p "${BIN_DIR}"

install_binary() {
  local name="$1"
  local dest="${BIN_DIR}/${name}"
  local url="https://github.com/kubernetes-sigs/kwok/releases/download/${KWOK_VERSION}/${name}-${OS}-${ARCH}"

  if [[ -x "${dest}" ]]; then
    if "${dest}" --version 2>/dev/null | grep -q "${KWOK_VERSION}"; then
      echo "[install-kwok] ${name} ${KWOK_VERSION} already installed at ${dest}"
      return 0
    fi
  fi

  echo "[install-kwok] Downloading ${name} ${KWOK_VERSION} (${OS}/${ARCH})..."
  local tmp="${dest}.tmp.$$"
  curl -fsSL --retry 3 --retry-delay 2 -o "${tmp}" "${url}"
  chmod +x "${tmp}"
  mv "${tmp}" "${dest}"
  echo "[install-kwok] Installed ${dest}: $("${dest}" --version | head -n 1)"
}

install_binary "kwokctl"
install_binary "kwok"

echo "[install-kwok] KWOK binaries ready in ${BIN_DIR}"
