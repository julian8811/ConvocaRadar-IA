# Runbook — pack de ingeniería inversa (mitmproxy + REA)

Para plataformas cuyo listado no es HTML servido: SPA, JSON detrás de sesión, o anti-bot. El objetivo no es "scrapear con navegador", es **descubrir el contrato del endpoint** y recién después escribir el conector.

## Prerrequisitos ya instalados

| Pieza | Ruta | Nota |
|---|---|---|
| `mitmproxy 12.3.1` | `~/.local/bin/{mitmdump,mitmproxy,mitmweb}` | instalado con `pipx`, aislado |
| `rea 6.7.0` | `~/.local/rea-cli/bin/rea` | requiere Node ≥ 24.22.1, provisto por `~/.local/rea-node` |
| Chromium para captura | `~/.cache/ms-playwright/chromium-1248/chrome-linux64/chrome` | Chrome for Testing 156 |

Wrapper de REA, para no exportar el Node 24 al PATH global:

```bash
rea() { PATH="$HOME/.local/rea-node/bin:$PATH" "$HOME/.local/rea-cli/bin/rea" "$@"; }
```

`rea doctor` en modo `audit-wide` sale `healthy: false` porque audita también motores de binarios nativos (Hopper, Ghidra, IDA, JADX, Kuna). El veredicto que importa:

```bash
rea doctor --client pi --skill    # healthy: true
```

## Elegir el carril (no adivinar: medir)

```bash
curl -s -o /dev/null -w "%{http_code}\n" --max-time 20 https://plataforma/ejemplo
```

- **2xx y el HTML trae los enlaces** → carril A (fetch directo, conector HTML normal). El pack no hace falta.
- **401/403/405/429/502, o HTML sin enlaces** → carril B. Medido: `f6s.com/programs` devuelve **405** y `caf.com/convocatorias` **502** a un fetch pelado, mientras `example.com` por el mismo proxy devuelve **200**. Ese contraste es la señal de que el sitio exige navegador real, no que el proxy esté roto.

## Carril A — captura mínima con proxy

Sirve para APIs o páginas que aceptan fetch directo y querés ver el JSON real.

```bash
mitmdump -p 8090 --set confdir=/tmp/mitmconf --set hardump=/tmp/captura.har
# en otra terminal:
curl -x http://127.0.0.1:8090 https://api.ejemplo.org/v1/calls -o /dev/null
# Ctrl-C en mitmdump para que vuelque el HAR
rea inspect-web-network-capture /tmp/captura.har har
```

Para HTTPS el cliente debe confiar en la CA que mitmproxy genera en `confdir` (por defecto `~/.mitmproxy/`). Con `curl`: `--cacert <confdir>/mitmproxy-ca-cert.pem`. Verificado end-to-end con `http://example.com` (200) y con `https://example.com` (200) usando confianza explícita.

## Carril B — navegador real detrás del proxy (el que importa)

```bash
# 1) captura
mitmdump -p 8093 --set confdir=/tmp/mitmconf --set hardump=/tmp/f6s.har

# 2) navegador por el proxy, con CDP para REA
REA_CDP_PORT=9222 REA_PROXY=http://127.0.0.1:8093 REA_INSECURE_CERTS=1 \
  scripts/rea-web.sh start

# 3) navegar: por CDP con REA, o abriendo la URL con REA_HEADFUL=1 y a mano
rea list-browser-targets http://127.0.0.1:9222
rea analyze-web-bundle http://127.0.0.1:9222 <targetId>

# 4) cerrar y volcar
scripts/rea-web.sh stop
# Ctrl-C en mitmdump

# 5) analizar la captura
rea inspect-web-network-capture /tmp/f6s.har har
```

`REA_INSECURE_CERTS=1` evita tener que confiar la CA de mitmproxy en el sistema. Es aceptable **solo** para páginas públicas bajo análisis; si vas a capturar algo con credenciales, confiá la CA correctamente en su lugar.

**Si el sitio tiene la cadena TLS rota** (sirve solo el certificado hoja, sin intermedio), mitmproxy falla en el tramo proxy→upstream y el HAR queda con `status: 0` o `502`, aunque el navegador sí llegue. Medido en `www.caf.com`: `openssl s_client` devuelve `Verify return code: 21 (unable to verify the first certificate)` y `curl` termina con exit 60. En ese caso agregá `--set ssl_insecure=true` al `mitmdump` de captura; es el equivalente del `-k` de curl para el tramo del proxy, no del navegador.

Verificado end-to-end: navegador real por proxy contra `https://www.f6s.com/programs` → HAR de **5,1 MB con 21 registros** → `rea inspect-web-network-capture` los parsea y devuelve un bundle con `record_ordinals 0..20`.

## Confiar la CA una vez (paso con privilegios)

Necesario para capturar sesiones autenticadas con verificación TLS normal, en lugar de `REA_INSECURE_CERTS=1`. **Requiere root**; el agente no puede ejecutarlo.

```bash
# 1) generar la CA en la ubicación persistente (no en /tmp: se borra al reiniciar)
mitmdump -p 8090        # Ctrl-C a los pocos segundos

# 2) opcional, para que Chromium la use desde su base NSS del usuario
sudo apt install libnss3-tools

# 3) anclar en el store del sistema y en NSS
sudo scripts/trust-mitmproxy-ca.sh install

# 4) verificar y, ya con confianza real, dejar de usar certs inseguros
scripts/trust-mitmproxy-ca.sh status
```

Para deshacerlo: `sudo scripts/trust-mitmproxy-ca.sh remove`.

Si la CA está en un `confdir` no estándar: `sudo -E MITM_CONFDIR=/ruta scripts/trust-mitmproxy-ca.sh install`. Ojo: apuntar a `/tmp` deja el ancla en un directorio efímero y la confianza se rompe en el próximo arranque.

**Por qué importa**: el ancla es local a esta máquina, pero quien tenga la clave privada de esa CA puede interceptar TLS de todo proceso que confíe en ese store. Mantené el `confdir` en modo 700 y quitá el ancla cuando termines.

## Qué devuelve REA
Cada comando emite un *Evidence bundle* YAML con `evidence_id`, `provider` (por ejemplo `har-schema/lossless-json` o `rea-cdp-browser`), `operation`, `parameters` y `normalized_result`. De ahí salen el endpoint, el método, los parámetros y los payloads que usa la plataforma: eso es el contrato que después consume el conector.

## Reglas de la casa

- Antes de capturar, mirar `robots.txt` y términos del sitio.
- Las capturas son evidencia: guardarlas bajo `reports/` (patrón ya ignorado por git para corridas locales), nunca en `odd/tasks/`.
- Una plataforma con licencia institucional o login (Pivot-RP, GrantForward, Devex) **no** se captura: no hay autorización de acceso.
- El conector que salga del análisis va por el patrón del repo: `@register`, `allowed_domains` exactos, fixture + test, cuarentena visible.

## Estado de verificación

| Paso | Estado |
|---|---|
| `mitmproxy` captura HTTP y HTTPS con confianza explícita | probado |
| HAR → `rea inspect-web-network-capture` | probado |
| Navegador real por proxy → HAR de 21 registros | probado |
| CDP + `rea list-browser-targets` / `analyze-web-bundle` | probado |
| `scripts/trust-mitmproxy-ca.sh` sintaxis y `status` | probado |
| `scripts/trust-mitmproxy-ca.sh install` (ancla en el store del sistema) | **no ejecutado**: requiere root |
