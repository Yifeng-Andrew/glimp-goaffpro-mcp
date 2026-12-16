"""Interactive credential setup; never print the API key."""
import getpass
from .secrets import SERVICE, ACCOUNT


def main():
    import keyring
    key = getpass.getpass('GoAffPro API key (hidden): ').strip()
    if not key:
        raise SystemExit('No key entered.')
    try:
        keyring.set_password(SERVICE, ACCOUNT, key)
        if keyring.get_password(SERVICE, ACCOUNT) != key:
            raise RuntimeError()
    except Exception:
        raise SystemExit('Credential store unavailable. Do not use a plaintext file; use a trusted environment secret instead.') from None
    print('Credential stored in the local OS credential store.')

if __name__ == '__main__':
    main()
