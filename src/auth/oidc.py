import logging
from typing import Any, Dict, List

from config import Config

logger = logging.getLogger(__name__)

try:
    import jwt
    from jwt import PyJWKClient

    HAS_PYJWT = True
except ImportError:
    HAS_PYJWT = False
    jwt = None
    PyJWKClient = None

_jwks_client = None
_jwks_issuer = None


def get_jwks_client():
    global _jwks_client, _jwks_issuer
    if not HAS_PYJWT or not Config.OIDC_ISSUER_URL:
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


def verify_oidc_token(token: str) -> Dict[str, Any]:
    """
    Verifies an OIDC JWT against the configured Identity Provider JWKS endpoint.
    Fails closed (returns {}) on any missing config, JWKS failure, signature, issuer, or audience error.
    """
    if not token or not HAS_PYJWT or not Config.OIDC_ISSUER_URL:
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

        username = (
            payload.get("preferred_username")
            or payload.get("email")
            or sub
        )

        # Extract groups/roles from standard OIDC list claims only
        groups: List[str] = []
        for claim_key in ("groups", "roles"):
            claim_val = payload.get(claim_key)
            if isinstance(claim_val, list):
                groups.extend(str(g).strip() for g in claim_val if isinstance(g, str) and g.strip())

        realm_access = payload.get("realm_access")
        if isinstance(realm_access, dict):
            realm_roles = realm_access.get("roles", [])
            if isinstance(realm_roles, list):
                groups.extend(str(r).strip() for r in realm_roles if isinstance(r, str) and r.strip())

        if "Public" not in groups:
            groups.append("Public")

        return {
            "sub": username,
            "groups": sorted(set(groups)),
            "email": payload.get("email"),
            "auth_type": "oidc",
            "raw_payload": payload,
        }
    except Exception as e:
        logger.warning(f"OIDC token verification failed: {e}")
        return {}
