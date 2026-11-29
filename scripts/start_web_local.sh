#!/usr/bin/env bash
set -euo pipefail
DIR="/home/julian/proyectos/ConvocaRadar-IA"
export PATH="/home/julian/.nvm/versions/node/v22.22.2/bin:$PATH"
cd "$DIR/apps/web"

export PORT="3000"
export INTERNAL_API_URL="http://127.0.0.1:8000/api/v1"
export NEXT_PUBLIC_API_URL="/observatorio/api/v1"
export NEXT_PUBLIC_ENV="development"
export NEXT_PUBLIC_LOCAL_EMAIL="consultor.ceitto@colmayor.edu.co"
export NEXT_PUBLIC_LOCAL_PASSWORD="Colmayor2026*"

exec "$DIR/apps/web/node_modules/.bin/next" dev -p 3000 -H 0.0.0.0
