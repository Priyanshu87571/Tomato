#!/bin/sh
set -eu
export EVAL_ENABLED=1 WEBHOOK_SECRET=whsec_aiopen_r2_test
export JWT_SECRET="${JWT_SECRET:-$(python -c 'import secrets;print(secrets.token_hex(32))')}"
exec python -m uvicorn api:app --host 0.0.0.0 --port "${PORT:-8000}"
