FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    SORTIELOG_DB=/data/sortielog.db \
    SORTIELOG_UDP_PORT=5140

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
# Settings go below the install from here on: a change above it makes Docker download and
# install every package again on the Pi.

# A hard crash (segfault) prints every thread's Python traceback to the container log, so
# `docker compose logs` shows where it happened.
ENV PYTHONFAULTHANDLER=1
COPY sortielog ./sortielog

RUN useradd --system --uid 1000 sortielog && mkdir -p /data && chown sortielog /data
USER sortielog
VOLUME ["/data"]
EXPOSE 8080 5140/udp

# Monster families are looked up on BG-Wiki, once per monster. Set to 0 to keep the server offline.
ENV SORTIELOG_WIKI=1
# Accounts: sign in to see your own characters, runs shared by an unguessable link. Set
# SORTIELOG_SIGNUP=closed to stop new accounts, or SORTIELOG_INVITE=<code> to require a code.
ENV SORTIELOG_ACCOUNTS=1

# The web app. The engine runs from the same image with `python -m sortielog.engine` (see
# docker-compose.yml); without SORTIELOG_ENGINE=external the web app runs it on threads itself.
CMD ["uvicorn", "sortielog.app:app", "--host", "0.0.0.0", "--port", "8080"]
