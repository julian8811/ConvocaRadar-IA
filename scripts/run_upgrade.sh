#!/usr/bin/env bash
set -euo pipefail
export PATH="/home/julian/.nvm/versions/node/v22.22.2/bin:$PATH"
cd /home/julian/proyectos/ConvocaRadar-IA/apps/web

echo "Node version: $(node -v)"
echo "NPM version: $(npm -v)"

npx @next/codemod@canary upgrade --agent=security
