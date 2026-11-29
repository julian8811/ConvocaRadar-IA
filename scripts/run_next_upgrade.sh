#!/usr/bin/env bash
set -euo pipefail
export PATH="/home/julian/.nvm/versions/node/v22.22.2/bin:$PATH"
cd /home/julian/proyectos/ConvocaRadar-IA/apps/web

./node_modules/.bin/next upgrade --agent=security
