from base64 import b64encode
from unittest.mock import Mock

from django.test import SimpleTestCase

from core.asaas_sandbox_ingress import protect_sandbox


class SandboxIngressTests(SimpleTestCase):
    def setUp(self):
        self.backend = Mock(return_value=[b"forwarded"])
        self.password = "test-only-authentication-password"
        self.application = protect_sandbox(self.backend, self.password)
        self.authorization = "Basic " + b64encode(("homologacao:" + self.password).encode()).decode()

    def request(self, path, method, auth=None):
        env = {"PATH_INFO": path, "REQUEST_METHOD": method}
        if auth is not None:
            env["HTTP_AUTHORIZATION"] = auth
        start = Mock()
        body = self.application(env, start)
        return env, start, body

    def test_only_webhook_posts_and_health_are_public(self):
        self.request("/webhooks/asaas/", "POST")
        self.backend.assert_called_once()
        self.backend.reset_mock()
        for path, method in [
            ("/webhooks/asaas/", "GET"), ("/login/", "GET"),
            ("/courses/curso-sandbox-asaas/checkout/process/", "POST"),
        ]:
            with self.subTest(path=path, method=method):
                _, start, _ = self.request(path, method)
                self.assertEqual(start.call_args.args[0], "401 Unauthorized")
        self.backend.assert_not_called()
        _, start, _ = self.request("/healthz/", "GET")
        self.assertEqual(start.call_args.args[0], "200 OK")

    def test_authorized_checkout_reaches_django_without_basic_secret(self):
        env, _, body = self.request("/courses/curso-sandbox-asaas/checkout/", "GET", self.authorization)
        self.backend.assert_called_once()
        self.assertNotIn("HTTP_AUTHORIZATION", env)
        self.assertEqual(body, [b"forwarded"])
