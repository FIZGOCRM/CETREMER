"""Explicit entry point for the HTTPS-protected Asaas sandbox."""

import os

from django.core.wsgi import get_wsgi_application

from .asaas_sandbox_ingress import protect_sandbox


if (
    os.environ.get("DJANGO_SETTINGS_MODULE") != "core.settings_asaas_sandbox"
    or os.environ.get("ASAAS_SANDBOX_PUBLIC") != "True"
):
    raise RuntimeError("The guarded entry point is available only to the Asaas Sandbox.")

application = protect_sandbox(get_wsgi_application(), os.environ.get("ASAAS_SANDBOX_HTTP_PASSWORD", ""))
