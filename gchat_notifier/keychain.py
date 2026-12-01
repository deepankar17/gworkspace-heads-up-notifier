"""Keep the OAuth token in the macOS login Keychain: the counterpart of dpapi.py.

protect() stores the token in the Keychain and returns a small marker that auth.py writes to
token.bin. That file then only says "signed in" and changes on every sign-in, which is how
the tray app notices a sign-in finished in the Settings window (it watches the file).

The token goes through /usr/bin/security, macOS's own Keychain tool, compressed and base64
encoded on its standard input: never in its arguments, which other programs could read. The
Keychain item trusts that tool, so an app update (with a new signature) never asks for Keychain
access again. As with DPAPI on Windows, programs running as you can read it; other users cannot.
"""

from __future__ import annotations

import base64
import secrets
import subprocess
import zlib

WHERE = "The token stays on this Mac, in your login Keychain."  # shown in Settings
SECURITY = "/usr/bin/security"
SERVICE = "gchat-notifier"  # the item's name in Keychain Access
ACCOUNT = "oauth-token"
MARKER = b"keychain:v1:"
_NOT_FOUND = 44  # security's exit status for "The specified item could not be found"


def _run(args: list[str], stdin: str = "") -> subprocess.CompletedProcess:
    try:
        return subprocess.run([SECURITY, *args], input=stdin, capture_output=True, text=True, timeout=30)
    except subprocess.TimeoutExpired as exc:  # e.g. a Keychain dialog left unanswered
        raise OSError("the Keychain did not answer") from exc


def _read() -> bytes:
    result = _run(["find-generic-password", "-a", ACCOUNT, "-s", SERVICE, "-w"])
    if result.returncode:
        raise OSError(f"no token in the Keychain (security exit {result.returncode})")
    return zlib.decompress(base64.b64decode(result.stdout.strip(), validate=True))


def protect(data: bytes) -> bytes:
    """Store data in the Keychain (replacing what was there); returns the marker for token.bin."""
    encoded = base64.b64encode(zlib.compress(data, 9)).decode("ascii")  # one word: no quoting needed
    _run(["-i"], f"add-generic-password -U -a {ACCOUNT} -s {SERVICE} -w {encoded}\n")
    try:
        kept = _read()
    except (OSError, ValueError, zlib.error) as exc:
        raise OSError(f"the Keychain did not keep the token: {exc}") from exc
    if kept != data:
        raise OSError("the Keychain did not keep the token")
    return MARKER + secrets.token_hex(8).encode("ascii")  # new each time: token.bin always changes


def unprotect(marker: bytes) -> bytes:
    """The token, for a token.bin written by protect()."""
    if not marker.startswith(MARKER):
        raise ValueError("token.bin is not a Keychain marker")
    return _read()


def forget() -> None:
    """Remove the token from the Keychain (fine if it is not there)."""
    result = _run(["delete-generic-password", "-a", ACCOUNT, "-s", SERVICE])
    if result.returncode not in (0, _NOT_FOUND):
        raise OSError(f"could not remove the token from the Keychain (security exit {result.returncode})")
