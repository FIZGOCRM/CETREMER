"""Asaas client with fixed destinations and no automatic redirects/retries."""

import json
import re
from decimal import Decimal
from http.client import HTTPException
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from uuid import UUID

from django.views.decorators.debug import sensitive_variables

from .config import AsaasConfig
from .dto import AccountVerification, CheckoutSnapshot, InvoiceSnapshot, PaymentPage, PaymentSnapshot, resource_id
from .errors import AsaasError

MAX_RESPONSE_BYTES = 512 * 1024


CHECKOUT_HOSTS = {"sandbox": "sandbox.asaas.com", "production": "asaas.com"}
CHECKOUT_PATH = re.compile(r"/(?:[0-9]+/)?checkoutSession/show(?:/([a-zA-Z0-9-]+))?/?$")


def checkout_uuid(value):
    try:
        return str(UUID(str(value)))
    except (ValueError, TypeError, AttributeError):
        raise AsaasError("invalid_checkout_id") from None


def hosted_url(checkout_id, environment, link=None):
    checkout_id = checkout_uuid(checkout_id)
    host = CHECKOUT_HOSTS[environment]
    if link is None:
        return f"https://{host}/checkoutSession/show?{urlencode({'id': checkout_id})}"
    try:
        parsed = urlsplit(link)
        match = CHECKOUT_PATH.fullmatch(parsed.path)
        ident = match.group(1) if match else None
        if match and not ident:
            ident = (parse_qs(parsed.query).get("id") or [""])[0]
        if (
            len(link) <= 500 and parsed.scheme == "https"
            and parsed.netloc in {host, f"www.{host}"}
            and ident and checkout_uuid(ident) == checkout_id
        ):
            return link
    except (TypeError, ValueError, AttributeError):
        pass
    raise AsaasError("invalid_checkout_url")



def invoice_url(link, environment):
    if isinstance(link, str) and len(link) <= 500:
        try:
            parsed = urlsplit(link)
            host = CHECKOUT_HOSTS[environment]
            if (
                parsed.scheme == "https" and parsed.netloc in {host, f"www.{host}"}
                and re.fullmatch(r"/i/[a-zA-Z0-9_-]+/?", parsed.path)
                and not parsed.query and not parsed.fragment
            ):
                return link
        except ValueError:
            pass
    raise AsaasError("invalid_invoice_url")


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class AsaasClient:
    def __init__(self, config=None, *, transport=None):
        self.config = config or AsaasConfig.from_settings()
        self.transport = transport or build_opener(NoRedirect()).open

    def _get(self, path, params=None):
        return self._request(path, params=params)

    @sensitive_variables("data", "headers", "request", "body", "payload")
    def _request(self, path, *, params=None, data=None, method=None):
        self.config.validate_api()
        url = self.config.base_url + path
        if params:
            url += "?" + urlencode(params)
        headers = {
            "access_token": self.config.api_key,
            "User-Agent": "CETREMER/1.0",
            "Accept": "application/json",
        }
        body = None
        if method == "DELETE":
            headers["Content-Type"] = "application/json"
        if data is not None:
            headers["Content-Type"] = "application/json"
            body = json.dumps(data, allow_nan=False).encode()
        request = Request(url, data=body, method=method or ("POST" if body is not None else "GET"), headers=headers)
        try:
            with self.transport(
                request, timeout=float(self.config.timeout)
            ) as response:
                status = response.status
                body = response.read(MAX_RESPONSE_BYTES + 1)
                if not 200 <= status < 300:
                    raise self._http_error(status)
                if len(body) > MAX_RESPONSE_BYTES:
                    raise AsaasError("invalid_response")
                payload = json.loads(body, parse_float=Decimal)
        except HTTPError as exc:
            status = exc.code
            if status == 400 and path == "/payments" and data and "callback" in data:
                try:
                    rejection = json.loads(exc.read(MAX_RESPONSE_BYTES + 1))
                    errors = rejection.get("errors", []) if isinstance(rejection, dict) else []
                    if len(errors) == 1 and isinstance(errors[0], dict):
                        detail = str(errors[0].get("description", "")).casefold()
                        if errors[0].get("code") == "invalid_object" and (
                            "nenhum domínio configurado" in detail or
                            ("domínio" in detail and ("redirecionamento" in detail or "url" in detail))
                        ):
                            raise AsaasError("callback_domain_rejected", http_status=400) from None
                except (ValueError, OSError, UnicodeError):
                    pass
                finally:
                    exc.close()
            exc.close()
            raise self._http_error(status) from None
        except (URLError, OSError, TimeoutError, HTTPException):
            raise AsaasError("network_error") from None
        except (ValueError, UnicodeError, RecursionError):
            raise AsaasError("invalid_response") from None
        if not isinstance(payload, dict):
            raise AsaasError("invalid_response")
        return payload

    @staticmethod
    def _http_error(status):
        if status in (401, 403):
            code = "authentication_failed"
        elif status == 404:
            code = "not_found"
        elif status == 429:
            code = "rate_limited"
        elif 300 <= status < 400:
            code = "redirect_blocked"
        elif status >= 500:
            code = "provider_unavailable"
        else:
            code = "request_rejected"
        return AsaasError(code, http_status=status)

    @sensitive_variables("details", "records", "wallets")
    def get_account_verification(self) -> AccountVerification:
        wallets = self._get("/wallets/")
        records = wallets.get("data")
        if (
            not isinstance(records, list)
            or len(records) != 1
            or wallets.get("hasMore") is not False
            or not isinstance(records[0], dict)
        ):
            raise AsaasError("invalid_response")
        wallet_id = records[0].get("id")
        if not isinstance(wallet_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", wallet_id):
            raise AsaasError("invalid_response")
        approval_status = self._get("/myAccount/status/").get("general")
        if not isinstance(approval_status, str) or not re.fullmatch(r"[A-Z_]{1,60}", approval_status):
            raise AsaasError("invalid_response")
        details = self._get("/myAccount/commercialInfo/")
        names = (details.get("companyName"), details.get("name"))
        display_name = next(
            (name.strip()[:160] for name in names if isinstance(name, str) and name.strip()),
            f"Carteira final {wallet_id[-4:]}",
        )
        return AccountVerification(wallet_id, display_name, approval_status)

    def get_payment(self, payment_id):
        resource_id(payment_id, "pay_")
        snapshot = PaymentSnapshot.from_payload(self._get("/payments/" + payment_id))
        if snapshot.gateway_id != payment_id:
            raise AsaasError("payment_identity_mismatch")
        return snapshot

    def find_payments(self, external_reference, *, limit=2):
        if (
            not isinstance(external_reference, str)
            or not external_reference
            or len(external_reference) > 200
            or type(limit) is not int
            or not 1 <= limit <= 100
        ):
            raise AsaasError("invalid_request")
        payload = self._get(
            "/payments",
            {"externalReference": external_reference, "limit": limit, "offset": 0},
        )
        data, has_more = payload.get("data"), payload.get("hasMore")
        if (
            not isinstance(data, list)
            or len(data) > limit
            or not isinstance(has_more, bool)
        ):
            raise AsaasError("invalid_response")
        return PaymentPage(
            tuple(PaymentSnapshot.from_payload(item) for item in data), has_more
        )

    @sensitive_variables("body")
    def create_webhook(self, body):
        return checkout_uuid(self._request("/webhooks", data=body).get("id"))

    @sensitive_variables("payload", "records")
    def find_webhooks(self, *, name, url):
        payload = self._get("/webhooks", {"limit": 20, "offset": 0})
        records = payload.get("data")
        if not isinstance(records, list) or payload.get("hasMore") is not False:
            raise AsaasError("invalid_response")
        return [
            checkout_uuid(record.get("id"))
            for record in records
            if isinstance(record, dict) and (record.get("name"), record.get("url")) == (name, url)
        ]

    def create_checkout(self, reference, items, callback_url, *, billing_types):
        reference = checkout_uuid(reference)
        payload = self._request("/checkouts", data={
            "billingTypes": list(billing_types),
            "chargeTypes": ["DETACHED"],
            "minutesToExpire": 60,
            "externalReference": reference,
            "callback": {field: callback_url for field in ("successUrl", "cancelUrl", "expiredUrl")},
            "items": items,
        })
        identity = checkout_uuid(payload.get("id"))
        return CheckoutSnapshot(identity, hosted_url(identity, self.config.environment, payload.get("link")))

    def find_checkout_payments(self, checkout_id):
        payload = self._get("/payments", {"checkoutSession": checkout_uuid(checkout_id), "limit": 2, "offset": 0})
        data, has_more = payload.get("data"), payload.get("hasMore")
        if not isinstance(data, list) or len(data) > 2 or not isinstance(has_more, bool):
            raise AsaasError("invalid_response")
        return PaymentPage(tuple(PaymentSnapshot.from_payload(item) for item in data), has_more)

    @sensitive_variables("document", "email", "name", "result")
    def create_catalog_customer(self, reference, *, name, email, document):
        result = self._request("/customers", data={
            "name": name, "email": email, "cpfCnpj": document,
            "externalReference": checkout_uuid(reference), "notificationDisabled": True,
        })
        return resource_id(result.get("id"), "cus_")

    def create_catalog_payment(self, reference, *, customer, billing_type, count, amount, due_on, title, return_url=None):
        resource_id(customer, "cus_")
        if billing_type not in {"PIX", "BOLETO", "CREDIT_CARD"} or not 1 <= count <= 12:
            raise AsaasError("invalid_request")
        payload = {
            "customer": customer, "billingType": billing_type, "dueDate": due_on.isoformat(),
            "externalReference": checkout_uuid(reference), "description": title,
        }
        if return_url:
            payload["callback"] = {"successUrl": return_url, "autoRedirect": True}
        if count == 1:
            payload["value"] = float(amount)
        else:
            payload.update(installmentCount=count, totalValue=float(amount))
        try:
            result = self._request("/payments", data=payload)
        except AsaasError as error:
            if error.code != "callback_domain_rejected":
                raise
            # A definitive rejection created no invoice. Keep payment available until the merchant configures its domain.
            import logging
            logging.getLogger(__name__).warning("Asaas: domínio de retorno da mentoria recusado.")
            del payload["callback"]
            result = self._request("/payments", data=payload)
        payment = PaymentSnapshot.from_payload(result)
        if payment.external_reference != payload["externalReference"] or payment.customer_id != customer or payment.billing_type != billing_type:
            raise AsaasError("catalog_invoice_mismatch")
        if count == 1 and payment.amount != amount or bool(payment.installment_id) != (count > 1):
            raise AsaasError("catalog_invoice_mismatch")
        return InvoiceSnapshot(payment.gateway_id, payment.installment_id, invoice_url(result.get("invoiceUrl"), self.config.environment))

    def cancel_unpaid_invoice(self, payment_id, installment_id):
        resource_id(payment_id, "pay_")
        if installment_id:
            if not re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", installment_id):
                raise AsaasError("invalid_request")
            target = "/installments/" + installment_id
        else:
            target = "/payments/" + payment_id
        try:
            result = self._request(target, method="DELETE")
        except AsaasError as error:
            if not error.retryable:
                raise
            result = self._get(target)
        if result.get("id") != (installment_id or payment_id) or result.get("deleted") is not True:
            raise AsaasError("cancellation_not_confirmed")

    def get_catalog_invoice(self, payment_id):
        resource_id(payment_id, "pay_")
        data = self._get("/payments/" + payment_id)
        payment = PaymentSnapshot.from_payload(data)
        if payment.gateway_id != payment_id:
            raise AsaasError("payment_identity_mismatch")
        return InvoiceSnapshot(payment.gateway_id, payment.installment_id, invoice_url(data.get("invoiceUrl"), self.config.environment))

    def list_installment_payments(self, installment_id):
        if not isinstance(installment_id, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", installment_id):
            raise AsaasError("invalid_request")
        payload = self._get(f"/installments/{installment_id}/payments", {"limit": 20})
        rows = payload.get("data")
        if not isinstance(rows, list) or payload.get("hasMore") is not False:
            raise AsaasError("invalid_response")
        return tuple(PaymentSnapshot.from_payload(row) for row in rows)

    def create_payment(self, **kwargs):
        raise AsaasError("billing_not_enabled")

    def create_subscription(self, **kwargs):
        raise AsaasError("billing_not_enabled")
