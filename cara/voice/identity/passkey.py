import asyncio
import secrets
import sys
import threading
from pathlib import Path

from fido2.client import ClientError, DefaultClientDataCollector
from fido2.server import Fido2Server
from fido2.webauthn import (
    AttestedCredentialData,
    PublicKeyCredentialRpEntity,
    PublicKeyCredentialUserEntity,
    ResidentKeyRequirement,
    UserVerificationRequirement,
)

if sys.platform == "win32":
    from fido2.client.windows import WindowsClient

_RP_ID = "cara.localhost"
_ORIGIN = f"https://{_RP_ID}"
_VERIFICATION_SECONDS = 30
_FILENAME = "passkey.bin"


class OwnerPasskey:
    def __init__(self, directory: Path) -> None:
        _require_windows()
        path = directory / _FILENAME
        if not path.is_file():
            raise ValueError("Pair first with python -m cara.voice.identity pair")
        self._credential = AttestedCredentialData(path.read_bytes())

    @staticmethod
    def pair(directory: Path) -> None:
        _require_windows()
        path = directory / _FILENAME
        if path.exists():
            raise ValueError("A passkey is already paired")
        server = _server()
        user = PublicKeyCredentialUserEntity(
            id=secrets.token_bytes(32), name="owner", display_name="Cara owner"
        )
        options, state = server.register_begin(
            user,
            resident_key_requirement=ResidentKeyRequirement.REQUIRED,
            user_verification=UserVerificationRequirement.REQUIRED,
        )
        collector = DefaultClientDataCollector(_ORIGIN)
        windows_client = WindowsClient(collector)
        response = windows_client.make_credential(options.public_key)
        registration = server.register_complete(state, response)
        if registration.credential_data is None:
            raise ValueError("Passkey registration did not return a credential")
        with path.open("xb") as target:
            target.write(registration.credential_data)

    @staticmethod
    def forget(directory: Path) -> None:
        (directory / _FILENAME).unlink(missing_ok=True)

    async def verify(self) -> bool:
        cancel = threading.Event()
        try:
            async with asyncio.timeout(_VERIFICATION_SECONDS):
                await asyncio.to_thread(self._verify, cancel)
        except (ClientError, OSError, TimeoutError, ValueError):
            return False
        finally:
            cancel.set()
        return True

    def _verify(self, cancel: threading.Event) -> None:
        server = _server()
        credentials = [self._credential]
        options, state = server.authenticate_begin(
            credentials, user_verification=UserVerificationRequirement.REQUIRED
        )
        collector = DefaultClientDataCollector(_ORIGIN)
        windows_client = WindowsClient(collector)
        assertion = windows_client.get_assertion(options.public_key, event=cancel)
        response = assertion.get_response(0)
        server.authenticate_complete(state, credentials, response)


def _require_windows() -> None:
    if sys.platform != "win32":
        raise RuntimeError("Passkey verification requires a Windows host")


def _server() -> Fido2Server:
    rp = PublicKeyCredentialRpEntity(id=_RP_ID, name="Cara voice verification")
    return Fido2Server(
        rp,
        verify_origin=lambda origin: origin == _ORIGIN,
        timeout=_VERIFICATION_SECONDS * 1000,
    )
