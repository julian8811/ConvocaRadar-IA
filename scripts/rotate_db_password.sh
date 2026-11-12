#!/bin/sh
# Rotación de POSTGRES_PASSWORD (y de la contraseña embebida en DATABASE_URL).
# No imprime secretos: sólo confirma cada paso.
set -eu

cd /srv/apps/convocaradar
STAMP=$(date -u +%Y%m%dT%H%M%SZ)
NEW=$(openssl rand -hex 16)
[ ${#NEW} -eq 32 ] || { echo "FAIL: password generation"; exit 1; }

cp -p .env ".env.bak-rotation-$STAMP"
echo "1 backup .env.bak-rotation-$STAMP"

# Cambiar la contraseña en Postgres
docker exec -i convocaradar-postgres-1 \
  psql -U convocaradar -d convocaradar -c "ALTER USER convocaradar WITH PASSWORD '$NEW';" >/dev/null
echo "2 ALTER USER ok"

# Verificar que la nueva contraseña funciona antes de tocar el .env
if ! docker exec -i -e PGPASSWORD="$NEW" convocaradar-postgres-1 \
      psql -h 127.0.0.1 -U convocaradar -d convocaradar -tAc "select 1" | grep -q 1; then
  echo "FAIL: la nueva contraseña no autentica; .env intacto"
  exit 1
fi
echo "3 nueva contraseña verificada"

# Reescribir .env: POSTGRES_PASSWORD y el password dentro de DATABASE_URL
NEW="$NEW" python3 - <<'PY'
import os
import re

new = os.environ["NEW"]
path = "/srv/apps/convocaradar/.env"
text = open(path, encoding="utf-8").read()

text, n_pw = re.subn(r"^POSTGRES_PASSWORD=.*$", f"POSTGRES_PASSWORD={new}", text, flags=re.M)
text, n_url = re.subn(
    r"^(DATABASE_URL=\w+://[^:]+:)[^@]*(@.*)$", rf"\g<1>{new}\g<2>", text, flags=re.M
)
open(path, "w", encoding="utf-8").write(text)
print(f"4 .env actualizado (POSTGRES_PASSWORD={n_pw}, DATABASE_URL={n_url})")
PY

chmod 600 .env
echo "5 permisos 600"
