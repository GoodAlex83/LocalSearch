"""Ed25519 manifest signing and verification for LocalSearch updates."""

from __future__ import annotations

import base64
import os
import sys
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
    PublicFormat,
    load_pem_private_key,
    load_pem_public_key,
)


class SignatureError(ValueError):
    """Manifest signature missing or invalid."""


# Last-resort embed so clients still verify if the .pem data file was omitted from the bundle.
_EMBEDDED_PUBLIC_KEY_PEM = b"""-----BEGIN PUBLIC KEY-----
MCowBQYDK2VwAyEAcVO4LwlBaWgOJh8MysIZaExG1VFvxaEaUE8UkcxPNFo=
-----END PUBLIC KEY-----
"""


def _public_key_candidates() -> list[Path]:
    """Resolve public_key.pem for source, onedir, and onefile layouts."""
    here = Path(__file__).resolve().parent
    out = [here / "public_key.pem"]
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        root = Path(meipass)
        out.append(root / "app" / "update" / "public_key.pem")
        out.append(root / "public_key.pem")
    # Frozen onedir: sibling of _internal
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        out.append(exe_dir / "_internal" / "app" / "update" / "public_key.pem")
        out.append(exe_dir / "app" / "update" / "public_key.pem")
    return out


def public_key_pem() -> bytes:
    """Load embedded public key in frozen builds, else disk / env / embedded."""
    if getattr(sys, "frozen", False):
        return _EMBEDDED_PUBLIC_KEY_PEM
    for packaged in _public_key_candidates():
        if packaged.is_file():
            return packaged.read_bytes()
    env = os.environ.get("LOCALSEARCH_UPDATE_PUBLIC_KEY_PEM", "").strip()
    if env:
        return env.encode("utf-8")
    return _EMBEDDED_PUBLIC_KEY_PEM


def load_public_key(pem: bytes | None = None) -> Ed25519PublicKey:
    raw = pem if pem is not None else public_key_pem()
    key = load_pem_public_key(raw)
    if not isinstance(key, Ed25519PublicKey):
        raise SignatureError("public key is not Ed25519")
    return key


def load_private_key_from_pem(pem: bytes, password: bytes | None = None) -> Ed25519PrivateKey:
    key = load_pem_private_key(pem, password=password)
    if not isinstance(key, Ed25519PrivateKey):
        raise SignatureError("private key is not Ed25519")
    return key


def load_private_key_from_env() -> Ed25519PrivateKey:
    """Private key from LOCALSEARCH_UPDATE_SIGNING_KEY (PEM) or keys/update_signing.pem."""
    pem_text = os.environ.get("LOCALSEARCH_UPDATE_SIGNING_KEY", "").strip()
    if pem_text:
        return load_private_key_from_pem(pem_text.encode("utf-8"))
    path = Path(os.environ.get("LOCALSEARCH_UPDATE_SIGNING_KEY_FILE", "")).expanduser()
    if not path.is_file():
        root = Path(__file__).resolve().parents[2]
        path = root / "keys" / "update_signing.pem"
    if not path.is_file():
        raise SignatureError(
            "Signing key not found. Set LOCALSEARCH_UPDATE_SIGNING_KEY or keys/update_signing.pem"
        )
    return load_private_key_from_pem(path.read_bytes())


def sign_bytes(data: bytes, private_key: Ed25519PrivateKey | None = None) -> str:
    key = private_key or load_private_key_from_env()
    sig = key.sign(data)
    return base64.b64encode(sig).decode("ascii")


def verify_bytes(data: bytes, signature_b64: str, public_key: Ed25519PublicKey | None = None) -> None:
    if not signature_b64 or not str(signature_b64).strip():
        raise SignatureError("missing signature")
    key = public_key or load_public_key()
    try:
        raw = base64.b64decode(str(signature_b64).strip(), validate=True)
    except Exception as exc:  # noqa: BLE001
        raise SignatureError("invalid signature encoding") from exc
    try:
        key.verify(raw, data)
    except InvalidSignature as exc:
        raise SignatureError("manifest signature mismatch") from exc


def generate_signing_keypair(
    out_dir: Path | str, *, sync_package_public_key: bool = False
) -> tuple[Path, Path]:
    """Generate PEM keypair under out_dir; returns (private_pem, public_pem)."""
    dest = Path(out_dir)
    dest.mkdir(parents=True, exist_ok=True)
    private = Ed25519PrivateKey.generate()
    public = private.public_key()
    priv_path = dest / "update_signing.pem"
    pub_path = dest / "update_signing.pub.pem"
    priv_path.write_bytes(
        private.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption())
    )
    pub_pem = public.public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo)
    pub_path.write_bytes(pub_pem)
    if sync_package_public_key:
        pkg = Path(__file__).resolve().parent / "public_key.pem"
        pkg.write_bytes(pub_pem)
    return priv_path, pub_path
