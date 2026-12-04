from urllib.parse import urlencode

from fastapi.responses import RedirectResponse

from server.exceptions import AuthenticationError, DomainRule, OAuthError

# The page of the frontend that tells why an SSO login failed
_LOGIN_ERROR_PAGE = "/login/error"


def _error_code(error: Exception) -> DomainRule | None:
    """
    The code of a failed SSO login
    """
    if isinstance(error, AuthenticationError):
        return error.rule
    if isinstance(error, OAuthError):
        return DomainRule.INVALID_PROVIDER_CONFIGURATION
    return None


class SSOErrorRedirectResponse(RedirectResponse):
    def __init__(self, error: Exception) -> None:
        code = _error_code(error)
        super().__init__(f"{_LOGIN_ERROR_PAGE}?{urlencode({'code': code})}" if code else _LOGIN_ERROR_PAGE)
