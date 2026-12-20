import os
from pathlib import Path

from whitenoise.storage import CompressedManifestStaticFilesStorage


class ReleaseStaticStorage(CompressedManifestStaticFilesStorage):
    # Hash the dependency URLs in the Ask AI and discovery ES module imports.
    support_js_module_import_aggregation = True
    patterns = (
        *CompressedManifestStaticFilesStorage.patterns,
        ('*.mjs', CompressedManifestStaticFilesStorage._js_module_import_aggregation_patterns[1]),
    )


STORAGES = {
    'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
    'staticfiles': {'BACKEND': 'config.deploy_static.ReleaseStaticStorage'},
}
WHITENOISE_KEEP_ONLY_HASHED_FILES = True
STATIC_ROOT = Path(os.getenv('WORKSHOPOS_STATIC_ROOT', Path(__file__).resolve().parent.parent / 'staticfiles'))
