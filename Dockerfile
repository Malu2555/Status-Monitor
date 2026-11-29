# Production image: gunicorn serving Django + the in-container scheduler.
# The free Render tier has no cron add-on, so the minute loop lives here.
FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY backend/requirements.txt backend/constraints.txt /app/
RUN pip install --no-cache-dir -r /app/requirements.txt -c /app/constraints.txt

COPY backend /app/backend
WORKDIR /app/backend

# Render (and most PaaS) provide PORT; local docker defaults to 8000.
ENV PORT=8000
EXPOSE 8000

# One-off commands (docker compose run --rm web ...):
#   python manage.py migrate && python manage.py createcachetable
# The start command applies migrations + the cache table (idempotent), starts
# the scheduler under a watchdog, then execs gunicorn (PID 1). The watchdog is
# deliberate: on the free plan this container is the only thing running the
# scheduler, so a crashed loop must never silently stop all checks — it is
# restarted a few seconds later. `/api/health` reports the loop's last pass.
CMD ["sh", "-c", "python manage.py migrate --noinput && python manage.py createcachetable && (sh -c 'while true; do python manage.py run_scheduler; echo \"[scheduler] exited, restarting in 5s\" >&2; sleep 5; done' &) && exec gunicorn config.wsgi:application --bind 0.0.0.0:${PORT:-8000} --workers 2 --threads 4 --timeout 90 --graceful-timeout 30"]
