set -eu

python /app/deploy/prestart.py
exec "$@"
