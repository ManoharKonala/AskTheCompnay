import logging
from typing import Any

import jwt
from jwt import PyJWKClient

from config import Config

logger = logging.getLogger(__name__)

_jwks_client = None
_jwks_issuer = None


def get_jwks_client():
    global _jwks_client, _jwks_issuer
    if not Config.OIDC_ISSUER_URL:
        return None
    issuer = Config.OIDC_ISSUER_URL.rstrip("/")
    if _jwks_client is None or _jwks_issuer != issuer:
        try:
            jwks_url = f"{issuer}/protocol/openid-connect/certs"
            _jwks_client = PyJWKClient(jwks_url, cache_jwk_set=True, lifespan=3600)
            _jwks_issuer = issuer
            logger.info(f"OIDC JWKS Client initialized for {jwks_url}")
        except Exception as e:
            logger.warning(f"Could not initialize OIDC JWKS Client: {e}")
            return None
    return _jwks_client


def _claim(payload: dict[str, Any], path: str) -> Any:
    """Value of a dotted claim path such as "realm_access.roles", or None."""
    value: Any = payload
    for part in path.split("."):
        if not isinstance(value, dict):
            return None
        value = value.get(part)
    return value


def map_groups(payload: dict[str, Any]) -> list[str]:
    """Groups from the configured claims only, limited to Config.OIDC_ALLOWED_GROUPS, plus Public."""
    allowed = set(Config.OIDC_ALLOWED_GROUPS)
    groups = {"Public"}
    dropped = set()
    for claim_path in Config.OIDC_GROUP_CLAIMS:
        values = _claim(payload, claim_path)
        if not isinstance(values, list):
            continue
        for value in values:
            if not isinstance(value, str) or not value.strip():
                continue
            name = value.strip()
            if name in allowed:
                groups.add(name)
            else:
                dropped.add(name)
    if dropped:
        logger.info(f"OIDC groups not in OIDC_ALLOWED_GROUPS were ignored: {sorted(dropped)}")
    return sorted(groups)


def email_domain_allowed(payload: dict[str, Any]) -> bool:
    """True when no domain allowlist is set, or the token has a verified email in an allowed domain."""
    if not Config.OIDC_ALLOWED_EMAIL_DOMAINS:
        return True
    email = payload.get("email")
    if payload.get("email_verified") is not True or not isinstance(email, str) or "@" not in email:
        return False
    return email.rsplit("@", 1)[1].lower() in Config.OIDC_ALLOWED_EMAIL_DOMAINS


def verify_oidc_token(token: str) -> dict[str, Any]:
    """
    Verifies an OIDC JWT against the configured Identity Provider JWKS endpoint.
    Fails closed (returns {}) on any missing config, JWKS failure, signature, issuer, or audience error.
    """
    if not token or not Config.OIDC_ISSUER_URL:
        return {}

    expected_audience = Config.OIDC_AUDIENCE or Config.OIDC_CLIENT_ID
    if not expected_audience:
        logger.warning("OIDC audience/client_id is not configured; failing closed.")
        return {}

    jwks_client = get_jwks_client()
    if not jwks_client:
        return {}

    try:
        signing_key = jwks_client.get_signing_key_from_jwt(token)
        payload = jwt.decode(
            token,
            signing_key.key,
            algorithms=["RS256", "RS384", "RS512"],
            audience=expected_audience,
            issuer=Config.OIDC_ISSUER_URL,
            options={
                "verify_signature": True,
                "verify_exp": True,
                "verify_iss": True,
                "verify_aud": True,
                "require": ["exp", "iss", "sub"],
            },
        )

        sub = payload.get("sub")
        if not isinstance(sub, str) or not sub.strip():
            return {}

        if not email_domain_allowed(payload):
            logger.warning("OIDC login rejected: email is unverified or outside OIDC_ALLOWED_EMAIL_DOMAINS")
            return {}

        username = (
            payload.get("preferred_username")
            or payload.get("email")
            or sub
        )

        return {
            "sub": username,
            "groups": map_groups(payload),
            "email": payload.get("email"),
            "auth_type": "oidc",
            "raw_payload": payload,
        }
    except Exception as e:
        logger.warning(f"OIDC token verification failed: {e}")
        return {}
