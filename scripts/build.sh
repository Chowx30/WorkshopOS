#!/bin/sh
set -eu
python -m pip install --disable-pip-version-check -r requirements.txt
python -m pip check
DJANGO_SETTINGS_MODULE=config.build DATABASE_URL=sqlite:///:memory: SECRET_KEY=offline-static-collection \
    GEMINI_API_KEY='' GEMINI_ALLOWED_WORKSHOP_IDS='' python manage.py collectstatic --noinput
