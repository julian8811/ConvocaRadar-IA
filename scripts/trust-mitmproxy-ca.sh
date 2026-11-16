#!/usr/bin/env bash
# Trust mitmproxy's CA so browsers/apps verify intercepted TLS normally,
# instead of running with --ignore-certificate-errors.
#
# Usage:
#   sudo scripts/trust-mitmproxy-ca.sh install     # system store + Chromium NSS
#   sudo scripts/trust-mitmproxy-ca.sh remove      # undo both
#   scripts/trust-mitmproxy-ca.sh status           # what is trusted right now
#
# The CA lives in mitmproxy's confdir (default ~/.mitmproxy) and is created the
# first time mitmdump/mitmweb runs. Under sudo, ~ is root's home, so this script
# resolves the invoking user's home via SUDO_USER. Override with:
#   MITM_CONFDIR=/path/to/confdir
#
# Security note: this adds a local MITM anchor to the machine's trust store.
# Anyone holding the matching private key can intercept TLS for every process
# that trusts this store. Keep the confdir private (mode 700) and remove the
# anchor when you are done.
set -euo pipefail

SYSTEM_ANCHOR="/usr/local/share/ca-certificates/mitmproxy.crt"
CMD="${1:-status}"

invoking_home() {
  if [ -n "${SUDO_USER:-}" ]; then
    getent passwd "$SUDO_USER" | cut -d: -f6
  else
    printf '%s' "$HOME"
  fi
}

confdir() {
  if [ -n "${MITM_CONFDIR:-}" ]; then printf '%s' "$MITM_CONFDIR"; return; fi
  printf '%s/.mitmproxy' "$(invoking_home)"
}

require_root() {
  if [ "$(id -u)" -ne 0 ]; then
    echo "This action needs root: run it with sudo." >&2
    exit 1
  fi
}

nss_status() {
  if ! command -v certutil >/dev/null 2>&1; then
    echo "certutil: MISSING (install libnss3-tools to trust the CA in Chromium)"
    return 0
  fi
  local db
  db="$(invoking_home)/.pki/nssdb"
  if [ ! -d "$db" ]; then
    echo "nss: no database at $db (Chromium creates it on first run)"
    return 0
  fi
  if certutil -d "sql:$db" -L 2>/dev/null | grep -q "mitmproxy"; then
    echo "nss: mitmproxy CA present in $db"
  else
    echo "nss: mitmproxy CA absent from $db"
  fi
}

case "$CMD" in
  status)
    echo "confdir: $(confdir)"
    if [ -f "$(confdir)/mitmproxy-ca-cert.pem" ]; then
      echo "ca: present"
    else
      echo "ca: absent (run mitmdump once to generate it)"
    fi
    if [ -f "$SYSTEM_ANCHOR" ]; then
      echo "system store: anchored at $SYSTEM_ANCHOR"
    else
      echo "system store: not anchored"
    fi
    nss_status
    ;;

  install)
    require_root
    CA="$(confdir)/mitmproxy-ca-cert.pem"
    if [ ! -f "$CA" ]; then
      echo "No CA at $CA. Run mitmdump once first, or set MITM_CONFDIR." >&2
      exit 1
    fi
    install -m 0644 "$CA" "$SYSTEM_ANCHOR"
    update-ca-certificates
    echo "system store: anchored at $SYSTEM_ANCHOR"

    if command -v certutil >/dev/null 2>&1; then
      DB="$(invoking_home)/.pki/nssdb"
      mkdir -p "$DB"
      certutil -d "sql:$DB" -A -t "C,," -n "mitmproxy" -i "$CA" 2>/dev/null \
        && echo "nss: CA added to $DB" \
        || echo "nss: could not add (entry may already exist)"
    else
      echo "nss: skipped — install libnss3-tools first:"
      echo "     sudo apt install libnss3-tools"
    fi
    ;;

  remove)
    require_root
    rm -f "$SYSTEM_ANCHOR"
    update-ca-certificates --fresh
    echo "system store: anchor removed"
    if command -v certutil >/dev/null 2>&1; then
      DB="$(invoking_home)/.pki/nssdb"
      if [ -d "$DB" ]; then
        certutil -d "sql:$DB" -D -n "mitmproxy" 2>/dev/null \
          && echo "nss: CA removed from $DB" \
          || echo "nss: nothing to remove"
      fi
    fi
    ;;

  *)
    echo "usage: $0 {install|remove|status}" >&2
    exit 2
    ;;
esac
