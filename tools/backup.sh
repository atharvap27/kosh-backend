#!/bin/sh
# Used by kosh.cmd.
#   save       writes a full copy of our tables
#   try        restores the copy that it gets into a throwaway database, and says what is in it
#   restore    restores the copy that it gets into an empty database
set -eu
address=${KOSH_MIGRATE_DATABASE_URL:-}

fail() { echo "$1" >&2; exit 1; }
needs_address() { [ -n "$address" ] || fail "KOSH_MIGRATE_DATABASE_URL is missing"; }

case "${1:-}" in
save)
  needs_address
  schemas=$(psql "$address" -XAtc "select '--schema=' || nspname from pg_namespace where nspowner = current_user::regrole")
  [ -n "$schemas" ] || fail "There is nothing to copy yet."
  # shellcheck disable=SC2086
  exec pg_dump "$address" --format=custom --no-owner $schemas
  ;;
try)
  exec su postgres -c '
    set -e
    cat > /tmp/copy.dump
    initdb --pgdata /tmp/try --auth trust >/dev/null
    pg_ctl --pgdata /tmp/try --options "-c listen_addresses= -k /tmp" --log /tmp/try.log --wait start >/dev/null
    export PGHOST=/tmp
    psql -Xqc "create role kosh_app" -c "create role kosh_migrate bypassrls" -c "create database kosh owner kosh_migrate"
    pg_restore --dbname kosh --role kosh_migrate --no-owner --exit-on-error --single-transaction /tmp/copy.dump
    psql -X --pset footer=off -d kosh <<SQL
select table_schema || chr(46) || table_name as "Table",
  (xpath(\$\$//rows/text()\$\$, query_to_xml(format(\$\$select count(*) as rows from %I.%I\$\$, table_schema, table_name), false, true, \$\$\$\$)))[1] as "Rows"
from information_schema.tables where table_type = \$\$BASE TABLE\$\$ and table_schema not in (\$\$pg_catalog\$\$, \$\$information_schema\$\$) order by 1;
select count(*) as "Tables with a wall between restaurants" from pg_class where relrowsecurity and relforcerowsecurity;
SQL
    echo "This copy can be restored."'
  ;;
restore)
  needs_address
  [ -z "$(psql "$address" -XAtc "select 1 from pg_namespace where nspname = 'core'" </dev/null)" ] ||
    fail "This database already has Kosh in it. A copy only goes into an empty one, so that nothing is lost."
  pg_restore --dbname "$address" --no-owner --exit-on-error --single-transaction
  echo "The copy is restored."
  ;;
*) fail "save, try or restore" ;;
esac
