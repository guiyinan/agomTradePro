"""
WSGI config for AgomTradePro project.
"""

import os

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.core.wsgi import get_wsgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "core.settings.development")
if settings.SETTINGS_MODULE == "core.settings.calendar_capture":
    raise ImproperlyConfigured("Use the dedicated calendar capture application")

application = get_wsgi_application()
