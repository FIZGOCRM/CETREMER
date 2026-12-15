"""Private Asaas Sandbox behind the authenticated homologation proxy."""

import re
from urllib.parse import urlsplit

from . import settings as base
from .settings_deploy import *  # noqa: F403

if os.environ.get("GOMUT_ENVIRONMENT") != "homolog" or base.ASAAS_ENVIRONMENT != "sandbox":
    raise ImproperlyConfigured("This configuration only supports private Asaas Sandbox homologation.")

ASAAS_ENVIRONMENT = "sandbox"
ASAAS_API_ENABLED = base.ASAAS_API_ENABLED
ASAAS_WEBHOOK_ENABLED = base.ASAAS_WEBHOOK_ENABLED
ASAAS_CHECKOUT_MODE = base.ASAAS_CHECKOUT_MODE
ASAAS_IN_PERSON_CHECKOUT_ENABLED = base.ASAAS_IN_PERSON_CHECKOUT_ENABLED
ASAAS_IN_PERSON_PILOT_EMAIL = base.ASAAS_IN_PERSON_PILOT_EMAIL
# The dedicated Sandbox key is installed through the producer panel.
ASAAS_API_KEY = ""
ASAAS_WEBHOOK_TOKEN = ""

origin = urlsplit(ASAAS_CHECKOUT_ORIGIN)
if (
    origin.scheme != "https" or not origin.hostname or origin.netloc != origin.hostname
    or origin.path not in ("", "/") or origin.query or origin.fragment
):
    raise ImproperlyConfigured("Set one HTTPS hostname for the protected Sandbox.")
prefix = os.environ.get("ASAAS_SANDBOX_PATH_PREFIX", "")
if prefix and not re.fullmatch(r"/[a-z0-9]+(?:-[a-z0-9]+)*", prefix):
    raise ImproperlyConfigured("Use a single path segment for the protected Sandbox prefix.")

FORCE_SCRIPT_NAME = prefix or None
STATIC_URL = "static/"
MEDIA_URL = "media/"
ALLOWED_HOSTS = [*ALLOWED_HOSTS, origin.hostname]
CSRF_TRUSTED_ORIGINS = [ASAAS_CHECKOUT_ORIGIN.rstrip("/")]
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SECURE_SSL_REDIRECT = True
SESSION_COOKIE_SECURE = True
SESSION_COOKIE_NAME = "gomut_asaas_connected_sandbox_session"
SESSION_COOKIE_PATH = prefix + "/"
CSRF_COOKIE_SECURE = True
CSRF_COOKIE_NAME = "gomut_asaas_connected_sandbox_csrf"
CSRF_COOKIE_PATH = prefix + "/"
