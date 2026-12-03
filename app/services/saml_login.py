"""Bind a SAML login to its initiating browser and consume it once."""

from datetime import timedelta, timezone

from onelogin.saml2.constants import OneLogin_Saml2_Constants
from onelogin.saml2.errors import OneLogin_Saml2_ValidationError
from onelogin.saml2.response import OneLogin_Saml2_Response

from app.modules.common import utc_now
from app.modules.db import sso_repo


LOGIN_TIMEOUT = 600
CLOCK_SKEW = 180


class RequestBoundSamlResponse(OneLogin_Saml2_Response):
    """Require the expected request ID to be covered by the IdP signature."""

    def is_valid(self, request_data, request_id=None, raise_exceptions=False):
        if not super().is_valid(request_data, request_id, raise_exceptions):
            return False
        if request_id and self.get_in_response_to() == request_id:
            # The toolkit verified every signature above. For an unsigned envelope,
            # use its signed-assertion selector, including on encrypted assertions.
            if self.document.find(f"{{{OneLogin_Saml2_Constants.NS_DS}}}Signature") is not None:
                return True
            confirmations = self._query_assertion(
                "/saml:Subject/saml:SubjectConfirmation[not(@Method) or "
                "@Method='urn:oasis:names:tc:SAML:2.0:cm:bearer']/saml:SubjectConfirmationData"
            )
            if confirmations and all(node.get("InResponseTo") == request_id for node in confirmations):
                return True
        self._error = "SAML response does not match the login request"
        if raise_exceptions:
            raise OneLogin_Saml2_ValidationError(self._error, OneLogin_Saml2_ValidationError.WRONG_INRESPONSETO)
        return False


def consume_saml_login(provider_id, request_id, auth):
    """Accept only a fresh verified assertion whose IDs have not been used."""
    now = utc_now()
    now_timestamp = now.replace(tzinfo=timezone.utc).timestamp()
    issued = auth.get_last_assertion_issue_instant()
    response_id = auth.get_last_message_id()
    assertion_id = auth.get_last_assertion_id()
    if not (request_id and response_id and assertion_id and issued):
        return False
    if not now_timestamp - LOGIN_TIMEOUT < issued <= now_timestamp + CLOCK_SKEW:
        return False
    # Covers the full local acceptance window even with issuer clock skew.
    expires_at = now + timedelta(seconds=LOGIN_TIMEOUT + CLOCK_SKEW + 1)
    return sso_repo.record_saml_login(provider_id, request_id, response_id, assertion_id, expires_at)
