"""SP-initiated login and durable one-time receipt regression tests."""

import base64
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Barrier
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit
from xml.etree import ElementTree

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from itsdangerous import TimestampSigner
from onelogin.saml2.response import OneLogin_Saml2_Response
from onelogin.saml2.utils import OneLogin_Saml2_Utils

from app.modules.common import utc_now
from app.modules.db import sso_repo
from app.modules.db.models import SamlLoginReceipt, SsoIdentity
from app.services.saml_login import CLOCK_SKEW, LOGIN_TIMEOUT, RequestBoundSamlResponse, consume_saml_login
from app.settings import Config
from tests.factories import create_user
from tests.test_sso import make_saml_provider


SITE = "https://ir.example.test"
IDP = "https://idp.example.test"


@pytest.fixture(scope="module")
def signing_keypair():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "Test IdP")])
    now = datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(days=1))
            .not_valid_after(now + timedelta(days=1)).sign(key, hashes.SHA256()))
    return (key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                              serialization.NoEncryption()), cert.public_bytes(serialization.Encoding.PEM))


def signed_login_response(request_id, acs, keypair, signed_element):
    """Issue a normal short-lived response for the test provider's login request."""
    now = datetime.now(timezone.utc)
    instant = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    expiry = (now + timedelta(minutes=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
    assertion = f'''<saml:Assertion xmlns:saml="urn:oasis:names:tc:SAML:2.0:assertion"
        Version="2.0" ID="_assertion" IssueInstant="{instant}">
      <saml:Issuer>{IDP}</saml:Issuer>
      <saml:Subject><saml:NameID>fixture-user</saml:NameID>
        <saml:SubjectConfirmation Method="urn:oasis:names:tc:SAML:2.0:cm:bearer">
          <saml:SubjectConfirmationData Recipient="{acs}" NotOnOrAfter="{expiry}" InResponseTo="{request_id}"/>
        </saml:SubjectConfirmation></saml:Subject>
      <saml:Conditions NotOnOrAfter="{expiry}"><saml:AudienceRestriction>
        <saml:Audience>{SITE}</saml:Audience></saml:AudienceRestriction></saml:Conditions>
      <saml:AuthnStatement AuthnInstant="{instant}"><saml:AuthnContext>
        <saml:AuthnContextClassRef>urn:oasis:names:tc:SAML:2.0:ac:classes:Password</saml:AuthnContextClassRef>
      </saml:AuthnContext></saml:AuthnStatement></saml:Assertion>'''
    if signed_element == "assertion":
        assertion = OneLogin_Saml2_Utils.add_sign(assertion, *keypair).decode()
    xml = f'''<samlp:Response xmlns:samlp="urn:oasis:names:tc:SAML:2.0:protocol"
        xmlns:saml="urn:oasis:names:tc:SAML:2.0:assertion" Version="2.0" ID="_response"
        IssueInstant="{instant}" Destination="{acs}" InResponseTo="{request_id}">
      <saml:Issuer>{IDP}</saml:Issuer><samlp:Status>
        <samlp:StatusCode Value="urn:oasis:names:tc:SAML:2.0:status:Success"/>
      </samlp:Status>{assertion}</samlp:Response>'''.encode()
    if signed_element == "response":
        xml = OneLogin_Saml2_Utils.add_sign(xml, *keypair)
    return base64.b64encode(xml).decode()


@pytest.mark.parametrize(("signed_element", "receipt_available"), [
    ("response", True), ("assertion", True), ("response", False),
])
def test_signed_browser_login(client, monkeypatch, signing_keypair, signed_element, receipt_available):
    monkeypatch.setattr(Config, "PUBLIC_BASE_URL", SITE)
    provider = make_saml_provider(saml_sp_entity_id=SITE, saml_idp_entity_id=IDP,
                                  saml_idp_x509_cert=signing_keypair[1].decode())
    SsoIdentity.create(user=create_user(), provider=provider, subject="fixture-user")
    base = f"/api/auth/sso/{provider.slug}"
    callback = base + "/callback"
    started = client.get(base + "/login?next=/alerts", base_url=SITE)
    assert started.status_code == 302
    cookie = started.headers["Set-Cookie"]
    assert "SameSite=None" in cookie and "Secure" in cookie and "HttpOnly" in cookie
    encoded = parse_qs(urlsplit(started.location).query)["SAMLRequest"][0]
    request_id = ElementTree.fromstring(OneLogin_Saml2_Utils.decode_base64_and_inflate(encoded)).attrib["ID"]
    form = {"SAMLResponse": signed_login_response(request_id, SITE + callback, signing_keypair, signed_element)}
    if not receipt_available:
        # Another worker has already consumed an ID after signature verification.
        monkeypatch.setattr(sso_repo, "record_saml_login", lambda *args: False)
    response = client.post(callback, base_url=SITE, data=form)
    if not receipt_available:
        assert response.status_code == 401
        assert not client.get_cookie(Config.JWT_COOKIE_NAME, domain="ir.example.test")
        return
    assert response.status_code == 302, response.json
    assert response.location == "/alerts"
    assert client.get_cookie(Config.JWT_COOKIE_NAME, domain="ir.example.test")
    assert SamlLoginReceipt.select().count() == 1
    assert client.get_cookie(f"__Host-ir_saml_login_{provider.id}", domain="ir.example.test") is None


def test_callback_requires_a_valid_browser_cookie(client):
    provider = make_saml_provider()
    callback = f"/api/auth/sso/{provider.slug}/callback"
    assert client.post(callback).status_code == 401
    client.set_cookie(f"ir_saml_login_{provider.id}", "invalid")
    assert client.post(callback).status_code == 401
    assert not SamlLoginReceipt.select().exists()


def test_started_login_expires_and_malformed_response_is_rejected(client, monkeypatch, signing_keypair):
    monkeypatch.setattr(Config, "PUBLIC_BASE_URL", SITE)
    provider = make_saml_provider(saml_idp_x509_cert=signing_keypair[1].decode())
    base = f"/api/auth/sso/{provider.slug}"
    assert client.get(base + "/login", base_url=SITE).status_code == 302
    callback = base + "/callback"
    assert client.post(callback, base_url=SITE, data={"SAMLResponse": "invalid"}).status_code == 400
    now = int(datetime.now(timezone.utc).timestamp())
    monkeypatch.setattr(TimestampSigner, "get_timestamp", lambda self: now + LOGIN_TIMEOUT + 2)
    assert client.post(callback, base_url=SITE).status_code == 401
    assert not SamlLoginReceipt.select().exists()


@pytest.mark.parametrize(("envelope_id", "confirmation_ids"), [
    (None, ["request"]), ("different", ["request"]), ("request", []), ("request", [None]),
    ("request", ["different"]), ("request", ["request", None]),
])
def test_request_binding_requires_a_signed_matching_id(monkeypatch, envelope_id, confirmation_ids):
    # Isolate the binding policy after the toolkit has validated an assertion signature.
    monkeypatch.setattr(OneLogin_Saml2_Response, "is_valid", lambda *args: True)
    response = object.__new__(RequestBoundSamlResponse)
    response.document = ElementTree.Element("Response")
    response.get_in_response_to = lambda: envelope_id
    response._query_assertion = lambda path: [{"InResponseTo": item} for item in confirmation_ids]
    assert not response.is_valid({}, "request")


@pytest.mark.parametrize("changed", ["request", "response", "assertion"])
def test_consumed_ids_are_unique_per_provider(db, changed):
    provider = make_saml_provider()
    expires = utc_now() + timedelta(minutes=10)
    assert sso_repo.record_saml_login(provider.id, "req", "res", "assert", expires)
    ids = {"request": "new-req", "response": "new-res", "assertion": "new-assert"}
    ids[changed] = {"request": "req", "response": "res", "assertion": "assert"}[changed]
    assert not sso_repo.record_saml_login(provider.id, *ids.values(), expires)
    assert SamlLoginReceipt.select().count() == 1


def test_concurrent_receipts_accept_once(db):
    provider_id = make_saml_provider().id
    barrier = Barrier(2)
    expires = utc_now() + timedelta(minutes=10)

    def claim():
        with db.connection_context():
            barrier.wait(timeout=10)
            return sso_repo.record_saml_login(provider_id, "request", "response", "assertion", expires)

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(claim) for _ in range(2)]
        assert sorted(f.result() for f in futures) == [False, True]


@pytest.mark.parametrize("age", [LOGIN_TIMEOUT + 1, -CLOCK_SKEW - 5])
def test_out_of_window_assertion_is_rejected(age):
    auth = Mock()
    auth.get_last_assertion_issue_instant.return_value = datetime.now(timezone.utc).timestamp() - age
    assert not consume_saml_login(make_saml_provider().id, "request", auth)
    assert not SamlLoginReceipt.select().exists()
