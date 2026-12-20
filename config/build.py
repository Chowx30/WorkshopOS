"""Offline asset collection with the same storage backend as the release."""
from .settings import *
from .deploy_static import STATIC_ROOT, STORAGES, WHITENOISE_KEEP_ONLY_HASHED_FILES

DEBUG = False
