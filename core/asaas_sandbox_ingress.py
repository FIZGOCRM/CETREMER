"""Allow provider webhooks through the private sandbox browser gate."""

from base64 import b64encode
from secrets import compare_digest


def protect_sandbox(application, password):
    if len(password) < 32 or not password.isascii() or not password.isprintable():
        raise ValueError("Use a dedicated password with at least 32 printable ASCII characters.")
    expected = b"Basic " + b64encode(f"homologacao:{password}".encode("ascii"))

    def protected(environ, start_response):
        path = environ.get("PATH_INFO", "")
        method = environ.get("REQUEST_METHOD", "")
        supplied = environ.pop("HTTP_AUTHORIZATION", "").encode("utf-8")
        headers = [("Content-Type", "text/plain; charset=utf-8"), ("Cache-Control", "no-store")]
        if path == "/healthz/" and method in {"GET", "HEAD"}:
            start_response("200 OK", headers)
            return [b"ok"] if method == "GET" else []
        if path == "/webhooks/asaas/" and method == "POST":
            return application(environ, start_response)
        if compare_digest(supplied, expected):
            return application(environ, start_response)
        headers.append(("WWW-Authenticate", 'Basic realm="GoMut Asaas Sandbox"'))
        start_response("401 Unauthorized", headers)
        return [b"Acesso restrito ao sandbox."]

    return protected
