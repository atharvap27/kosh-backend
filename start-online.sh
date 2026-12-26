#!/bin/sh
# Everything in one container, because Render has free web servers but no free workers.
set -e
export KOSH_LIVE_URL="${KOSH_LIVE_URL:-wss://$RENDER_EXTERNAL_HOSTNAME/api/live}"
demo=load-demo
[ "$KOSH_SAMPLE_DATA_ONLY" != false ] || demo=
# One program for all of it, because the free server needs seconds to start each one.
python -m kosh check-settings migrate $demo

# From here on nothing needs the role that owns the tables.
unset KOSH_MIGRATE_DATABASE_URL
(sleep 20 # Someone may be waiting for the first page, so the API starts alone.
while true; do
  celery -A kosh.worker worker -B -s /tmp/clock --pool threads --concurrency 2 -Q urgent,normal \
    --without-gossip --without-mingle --loglevel WARNING || true
  echo "The worker stopped. It starts again in 5 seconds."
  sleep 5
done) &
exec uvicorn kosh.main:app --host 0.0.0.0 --port "${PORT:-10000}" --no-access-log
