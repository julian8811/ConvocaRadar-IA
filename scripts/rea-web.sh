#!/usr/bin/env bash
# REA web-analysis toolkit: a Chrome-family browser reachable over loopback CDP.
#
# REA does not launch a browser. Web commands (list-browser-targets,
# analyze-web-bundle, capture-web-screenshot, capture-browser-scenario) connect
# to a CDP endpoint on localhost, so one has to be running first.
#
# Usage:
#   scripts/rea-web.sh start     # launch headless Chromium with CDP on :9222
#   scripts/rea-web.sh status    # is the endpoint answering?
#   scripts/rea-web.sh stop      # stop the browser launched by this script
#
# Env overrides:
#   REA_CDP_PORT         (default 9222)
#   REA_CHROME           (default: newest Playwright Chromium in ~/.cache/ms-playwright)
#   REA_HEADFUL=1        (default: headless)
#   REA_PROXY            e.g. http://127.0.0.1:8080 — send traffic through mitmproxy
#                        so the HAR records a real browser session, not a bare fetch
#   REA_INSECURE_CERTS=1 accept mitmproxy's CA without trusting it system-wide
#                        (only for public pages under analysis)
set -euo pipefail

PORT="${REA_CDP_PORT:-9222}"
PROFILE="${TMPDIR:-/tmp}/rea-web-profile"
PIDFILE="${TMPDIR:-/tmp}/rea-web-chrome.pid"

find_chrome() {
  if [ -n "${REA_CHROME:-}" ]; then echo "$REA_CHROME"; return; fi
  # Newest Playwright build first, then a system Chrome-family binary.
  local newest
  newest=$(ls -1d "$HOME"/.cache/ms-playwright/chromium-*/chrome-linux64/chrome 2>/dev/null | sort -V | tail -1 || true)
  if [ -n "$newest" ]; then echo "$newest"; return; fi
  for candidate in google-chrome google-chrome-stable chromium chromium-browser microsoft-edge; do
    if command -v "$candidate" >/dev/null 2>&1; then command -v "$candidate"; return; fi
  done
  echo ""; return
}

cmd_start() {
  local chrome
  chrome=$(find_chrome)
  if [ -z "$chrome" ]; then
    echo "No Chrome-family browser found. Set REA_CHROME=/path/to/chrome." >&2
    exit 1
  fi
  if curl -sf "http://127.0.0.1:${PORT}/json/version" >/dev/null 2>&1; then
    echo "CDP already answering on http://127.0.0.1:${PORT}"
    return 0
  fi
  local mode="--headless=new"
  [ "${REA_HEADFUL:-0}" = "1" ] && mode=""
  local extra=()
  if [ -n "${REA_PROXY:-}" ]; then
    extra+=("--proxy-server=${REA_PROXY}")
  fi
  if [ "${REA_INSECURE_CERTS:-0}" = "1" ]; then
    extra+=("--ignore-certificate-errors")
  fi
  # shellcheck disable=SC2086
  nohup "$chrome" $mode \
    --remote-debugging-port="$PORT" \
    --user-data-dir="$PROFILE" \
    --no-first-run --no-default-browser-check --disable-gpu \
    ${extra[@]+"${extra[@]}"} \
    about:blank >"${TMPDIR:-/tmp}/rea-web-chrome.log" 2>&1 &
  echo $! >"$PIDFILE"
  for _ in $(seq 1 40); do
    if curl -sf "http://127.0.0.1:${PORT}/json/version" >/dev/null 2>&1; then
      echo "CDP ready on http://127.0.0.1:${PORT}  (browser: $("$chrome" --version 2>/dev/null || echo unknown))"
      [ -n "${REA_PROXY:-}" ] && echo "traffic -> ${REA_PROXY}"
      echo "rea list-browser-targets http://127.0.0.1:${PORT}"
      return 0
    fi
    sleep 0.25
  done
  echo "Browser did not expose CDP on :${PORT}; see ${TMPDIR:-/tmp}/rea-web-chrome.log" >&2
  exit 1
}

cmd_status() {
  if curl -sf "http://127.0.0.1:${PORT}/json/version" >/dev/null 2>&1; then
    echo "up: http://127.0.0.1:${PORT}"
    curl -s "http://127.0.0.1:${PORT}/json/version" | head -4
  else
    echo "down: http://127.0.0.1:${PORT}"
    exit 1
  fi
}

cmd_stop() {
  if [ -f "$PIDFILE" ]; then
    kill "$(cat "$PIDFILE")" 2>/dev/null || true
    rm -f "$PIDFILE"
    echo "stopped"
  else
    echo "no pidfile at $PIDFILE (nothing started by this script)"
  fi
}

case "${1:-start}" in
  start) cmd_start ;;
  status) cmd_status ;;
  stop) cmd_stop ;;
  *) echo "usage: $0 {start|status|stop}" >&2; exit 2 ;;
esac
