"""Encrypted storage for a remembered model API key.

The key is encrypted (Fernet: AES-128-CBC + HMAC-SHA256) and the ciphertext is
kept in the CodeImpact state folder. The encryption key is never stored next to
it: it lives in the operating system's credential store (Windows Credential
Manager, macOS Keychain, Linux Secret Service) when one is available, otherwise
in a separate owner-only file outside the project folder (in Docker, a named
volume). A copied, zipped or accidentally committed project folder therefore
contains nothing usable.
"""

import json
import os
from pathlib import Path
import subprocess
import sys

from cryptography.fernet import Fernet, InvalidToken


SERVICE = 'CodeImpact AI'
ACCOUNT = 'remembered-model-key'


def _keyring():
    """Return the keyring module if a real OS credential store is available."""
    try:
        import keyring
        from keyring.backends import fail, null
    except Exception:
        return None
    try:
        backend = keyring.get_keyring()
    except Exception:
        return None
    if isinstance(backend, (fail.Keyring, null.Keyring)) or getattr(backend, 'priority', 0) <= 0:
        return None
    return keyring


def restrict(path):
    """Make a file readable by its owner only (chmod on POSIX, an ACL on Windows)."""
    path = str(path)
    if sys.platform == 'win32':
        user = os.environ.get('USERNAME')
        if user:
            subprocess.run(['icacls', path, '/inheritance:r', '/grant:r', f'{user}:F'],
                           capture_output=True, check=False)
    else:
        os.chmod(path, 0o600)


def _write_private(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + '.tmp')
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'wb') as handle:
        handle.write(data)
    restrict(temporary)
    temporary.replace(path)


class Vault:
    def __init__(self, data_path, key_dir=None, use_keyring=True):
        self.data_path = Path(data_path)
        self.key_dir = Path(key_dir or os.getenv('CODEIMPACT_KEY_DIR') or Path.home() / '.codeimpact')
        self.keyring = _keyring() if use_keyring else None

    @property
    def location(self):
        return 'key in system credential store' if self.keyring else 'key in separate protected file'

    def _master(self, create):
        if self.keyring:
            value = self.keyring.get_password(SERVICE, ACCOUNT)
            if value or not create:
                return value.encode() if value else None
            value = Fernet.generate_key()
            self.keyring.set_password(SERVICE, ACCOUNT, value.decode())
            return value
        key_file = self.key_dir / 'master.key'
        if key_file.exists():
            return key_file.read_bytes().strip()
        if not create:
            return None
        value = Fernet.generate_key()
        _write_private(key_file, value)
        return value

    def load(self):
        """Return the stored settings dict, or None if absent or unreadable."""
        try:
            token = self.data_path.read_bytes()
        except FileNotFoundError:
            return None
        master = self._master(create=False)
        if not master:
            return None
        try:
            return json.loads(Fernet(master).decrypt(token))
        except (InvalidToken, ValueError):
            return None

    def save(self, settings):
        token = Fernet(self._master(create=True)).encrypt(json.dumps(settings).encode())
        _write_private(self.data_path, token)

    def clear(self):
        for path in (self.data_path, self.key_dir / 'master.key'):
            try:
                path.unlink()
            except FileNotFoundError:
                pass
        if self.keyring:
            try:
                self.keyring.delete_password(SERVICE, ACCOUNT)
            except Exception:
                pass
