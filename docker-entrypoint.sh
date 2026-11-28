#!/bin/sh
set -eu

if [ -z "${DJANGO_SECRET_KEY:-}" ]; then
    TROVE_SECRET_KEY_FILE="${TROVE_DATA_DIR:-/data}/.secret-key"
    export TROVE_SECRET_KEY_FILE
    DJANGO_SECRET_KEY="$(python -m trove.bootstrap.secret_key)"
    export DJANGO_SECRET_KEY
else
    unset TROVE_SECRET_KEY_FILE
fi

if [ "$#" -eq 0 ]; then
    python manage.py migrate --noinput
    python manage.py migrate --database=data --noinput
    exec python manage.py trove
fi

exec "$@"
