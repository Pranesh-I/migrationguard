#!/bin/sh
set -eu

state=/var/lib/postgresql/data
socket="$state/socket"
data="$state/cluster"

if [ "$#" -ne 1 ]; then
    echo "Expected one rehearsal guest command" >&2
    exit 64
fi

case "$1" in
    serve)
        if [ "$(stat -f -c %T "$state")" != tmpfs ] || [ -e "$data" ]; then
            echo "The rehearsal guest requires a fresh tmpfs" >&2
            exit 1
        fi
        umask 077
        mkdir "$socket"
        initdb --pgdata="$data" --username=postgres --encoding=UTF8 \
            --locale=C.UTF-8 --auth-local=peer --auth-host=reject --no-instructions
        cat > "$data/pg_hba.conf" <<'HBA'
local postgres postgres peer
local postgres rehearsal peer map=rehearsal
HBA
        printf '%s\n' 'rehearsal postgres rehearsal' > "$data/pg_ident.conf"
        exec postgres -D "$data" \
            -c listen_addresses= -c port=5432 \
            -c "unix_socket_directories=$socket" -c unix_socket_permissions=0700 \
            -c dynamic_shared_memory_type=mmap -c shared_buffers=32MB \
            -c max_connections=8 -c log_min_error_statement=panic
        ;;
    ready)
        exec pg_isready --host="$socket" --port=5432 --username=postgres \
            --dbname=postgres --timeout=1 --quiet
        ;;
    bootstrap|migrate)
        if [ "$1" = migrate ]; then
            role=rehearsal
            export LC_ALL=C
            export PGOPTIONS='-c search_path=pg_catalog -c statement_timeout=15000 -c lock_timeout=2000'
        else
            role=postgres
        fi
        exec psql --no-psqlrc --no-password --host="$socket" --port=5432 \
            --username="$role" --dbname=postgres --set=ON_ERROR_STOP=1 --set=VERBOSITY=sqlstate \
            --quiet --no-align --tuples-only --single-transaction --file=-
        ;;
    *)
        echo "Unknown rehearsal guest command" >&2
        exit 64
        ;;
esac
