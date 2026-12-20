#!/bin/sh
set -eu
export DJANGO_SETTINGS_MODULE=config.production
exec gunicorn --config python:config.gunicorn config.wsgi:application
