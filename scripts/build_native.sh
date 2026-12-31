#!/usr/bin/env bash
# Build native kproc shared libraries from pure KiranaLang source (`src/kproc.krn`).
# KiranaLang's `build --shared` compiles with `-OReleaseFast -mcpu=baseline`
# and exports `kirana_free_str` and `kirana_proc_last_status`.
set -euo pipefail

KIRANA_EXE="${KIRANA_EXE:-kirana}"
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SRC="${ROOT_DIR}/src/kproc.krn"
OUT_DIR="${ROOT_DIR}/python/src/kproc/bin"
mkdir -p "${OUT_DIR}"

UNAME_S="$(uname -s)"
UNAME_M="$(uname -m)"

case "${UNAME_M}" in
  x86_64|amd64) ARCH="x86_64" ;;
  aarch64|arm64) ARCH="aarch64" ;;
  *) ARCH="${UNAME_M}" ;;
esac

if [[ "${1:-}" == "--all-targets" ]]; then
  echo "Building Linux x86_64 libkproc-linux-x86_64.so..."
  "${KIRANA_EXE}" build --shared "${SRC}" --target x86_64-linux-gnu -o "${OUT_DIR}/libkproc-linux-x86_64.so"

  echo "Building Linux ARM64 libkproc-linux-aarch64.so..."
  "${KIRANA_EXE}" build --shared "${SRC}" --target aarch64-linux-gnu -o "${OUT_DIR}/libkproc-linux-aarch64.so"

  echo "Building Windows x86_64 kproc.dll..."
  "${KIRANA_EXE}" build --shared "${SRC}" --target x86_64-windows-gnu -o "${OUT_DIR}/kproc.dll"
  rm -f "${OUT_DIR}/kproc.lib" "${OUT_DIR}/kproc.aot.lib" "${OUT_DIR}/kproc.pdb" "${OUT_DIR}/kproc.exp"
else
  case "${UNAME_S}" in
    Linux)
      TARGET="${ARCH}-linux-gnu"
      OUT_FILE="${OUT_DIR}/libkproc-linux-${ARCH}.so"
      echo "Building Linux ${ARCH} (${TARGET}) -> ${OUT_FILE}..."
      "${KIRANA_EXE}" build --shared "${SRC}" --target "${TARGET}" -o "${OUT_FILE}"
      ;;
    Darwin)
      TARGET="${ARCH}-macos"
      OUT_FILE="${OUT_DIR}/libkproc-macos-${ARCH}.dylib"
      echo "Building macOS ${ARCH} (${TARGET}) -> ${OUT_FILE}..."
      "${KIRANA_EXE}" build --shared "${SRC}" --target "${TARGET}" -o "${OUT_FILE}"
      ;;
    MINGW*|MSYS*|CYGWIN*)
      TARGET="${ARCH}-windows-gnu"
      OUT_FILE="${OUT_DIR}/kproc.dll"
      echo "Building Windows ${ARCH} (${TARGET}) -> ${OUT_FILE}..."
      "${KIRANA_EXE}" build --shared "${SRC}" --target "${TARGET}" -o "${OUT_FILE}"
      rm -f "${OUT_DIR}/kproc.lib" "${OUT_DIR}/kproc.aot.lib" "${OUT_DIR}/kproc.pdb" "${OUT_DIR}/kproc.exp"
      ;;
    *)
      echo "Unsupported OS: ${UNAME_S}" >&2
      exit 1
      ;;
  esac
fi

echo "Native kproc libraries built in ${OUT_DIR}:"
ls -la "${OUT_DIR}"
