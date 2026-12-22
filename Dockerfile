# --- Base image ---
FROM python:3.12-slim

# --- Env ---
ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

# --- Dépendances système ---
RUN apt-get update && apt-get install -y \
    gcc \
    libpq-dev \
    curl \
    && rm -rf /var/lib/apt/lists/*

# --- Working dir ---
WORKDIR /app

# --- Requirements ---
COPY requirements.txt .
RUN pip install --upgrade pip \
    && pip install -r requirements.txt

# --- Code ---
COPY . .

# Le dossier doit exister avant collectstatic.
RUN mkdir -p /app/staticfiles

# --- Port ---
EXPOSE 8000

# Les migrations sont appliquees au DEMARRAGE, pas au build : au moment du
# build, les variables DB_* ne sont pas disponibles et `migrate` s'executait
# donc sur une base SQLite jetable, sans jamais toucher PostgreSQL.
#
# Workers `gthread` : un envoi de livre lent (les operateurs televersent a
# ~150 Ko/s) occupe un thread, pas tout le worker. Avec les workers `sync`
# par defaut, le worker etait tue au bout de 30 s pendant la lecture du
# fichier : tout livre de plus de ~4 Mo echouait (WORKER TIMEOUT).
# `--timeout` ne borne plus que les workers figes, pas les requetes longues.
# --- Start command ---
CMD sh -c "python manage.py migrate --noinput && \
           python manage.py collectstatic --noinput && \
           gunicorn backend.wsgi:application \
           --bind 0.0.0.0:8000 \
           --workers 3 \
           --worker-class gthread \
           --threads 4 \
           --timeout 120"
