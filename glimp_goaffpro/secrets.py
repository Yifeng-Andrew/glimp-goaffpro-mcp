"""Local-only credentials. No AWS SDK, remote secret access, or plaintext files."""
import os

SERVICE = 'Glimp.GoAffPro.MCP'
ACCOUNT = 'goaffpro-api-key'


def api_key():
    value = os.environ.get('GOAFFPRO_API_KEY', '').strip()
    if value:
        return value
    try:
        import keyring
        value = keyring.get_password(SERVICE, ACCOUNT)
    except Exception:
        raise RuntimeError('No usable OS credential store. Configure a local secret or GOAFFPRO_API_KEY securely.') from None
    if not value or not value.strip():
        raise RuntimeError('GoAffPro credential is not configured. Run python -m glimp_goaffpro.configure.')
    return value.strip()
