#!/bin/sh
# Container entrypoint: run database migrations, then start the app.
# If migrations fail we exit immediately: serving requests against an
# outdated schema produces confusing 500s instead of a clear failure.
set -eu

if [ "${RUN_MIGRATIONS:-true}" = "true" ]; then
  echo "[entrypoint] alembic upgrade head"
  alembic upgrade head
fi

exec "$@"
