"""Offline decoder for the documented DES-CBC encrypted-file format."""

from __future__ import annotations

import argparse
import os
import struct
from collections.abc import Sequence
from pathlib import Path

from Crypto.Cipher import DES, PKCS1_OAEP
from Crypto.Hash import SHA1, SHA256
from Crypto.PublicKey import RSA
from Crypto.Signature import pss
from Crypto.Util.Padding import unpad


def _hex_bytes(value: str) -> bytes:
    if value.startswith("\\x"):
        value = value[2:]
    elif value.startswith(("0x", "0X", "x", "X")):
        value = value[1:] if value[:1].lower() == "x" else value[2:]
    try:
        return bytes.fromhex(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be an even-length hexadecimal value") from exc


def decode_file(
    ciphertext: bytes,
    private_key_pem: bytes,
    iv: bytes,
    wrapped_key: bytes,
    signer_public_key_pem: bytes | None = None,
    oaep_hash: str = "SHA256",
) -> tuple[bytes, bool]:
    if len(iv) != DES.block_size:
        raise ValueError("The DES-CBC IV must be exactly 8 bytes.")
    if not ciphertext or len(ciphertext) % DES.block_size:
        raise ValueError("Ciphertext must contain complete 8-byte DES blocks.")

    recipient_key = RSA.import_key(private_key_pem)
    if not recipient_key.has_private():
        raise ValueError("The RSA decryption key must be a private key.")

    if oaep_hash == "SHA1":
        hash_algorithm = SHA1
    elif oaep_hash == "SHA256":
        hash_algorithm = SHA256
    else:
        raise ValueError("OAEP hash must be SHA1 or SHA256.")
    try:
        des_key = PKCS1_OAEP.new(recipient_key, hashAlgo=hash_algorithm).decrypt(wrapped_key)
    except ValueError as exc:
        raise ValueError(f"Could not unwrap the DES key with RSA-OAEP/{oaep_hash}.") from exc
    if len(des_key) != DES.block_size:
        raise ValueError("The unwrapped DES key must be exactly 8 bytes.")

    try:
        payload = unpad(
            DES.new(des_key, DES.MODE_CBC, iv).decrypt(ciphertext),
            DES.block_size,
        )
    except ValueError as exc:
        raise ValueError("DES-CBC decryption or PKCS#7 padding check failed.") from exc

    if len(payload) < 4:
        raise ValueError("Decrypted payload is too short to contain a signature length.")
    signature_size = struct.unpack(">I", payload[:4])[0]
    signature_end = 4 + signature_size
    if signature_size == 0 or signature_end > len(payload):
        raise ValueError("Decrypted payload contains an invalid signature length.")

    signature = payload[4:signature_end]
    document = payload[signature_end:]
    if signer_public_key_pem is None:
        return document, False

    signer_key = RSA.import_key(signer_public_key_pem)
    if signer_key.has_private():
        raise ValueError("The signature-verification key must be public.")
    try:
        pss.new(signer_key).verify(SHA256.new(document), signature)
    except (ValueError, TypeError) as exc:
        raise ValueError("Signature verification failed.") from exc
    return document, True


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Offline RSA-OAEP and DES-CBC decoder for an encrypted file."
    )
    parser.add_argument("ciphertext", type=Path)
    parser.add_argument("output", type=Path, help="output path must not already exist")
    parser.add_argument("--private-key", required=True, type=Path, help="RSA private-key PEM")
    parser.add_argument(
        "--oaep-hash",
        choices=("SHA1", "SHA256"),
        default="SHA256",
        help="hash used for RSA-OAEP (default: SHA256)",
    )
    parser.add_argument("--iv-hex", required=True, type=_hex_bytes, help="8-byte IV in hex")
    parser.add_argument(
        "--wrapped-key-hex",
        required=True,
        type=_hex_bytes,
        help="RSA-OAEP/SHA-256 wrapped DES key in hex",
    )
    parser.add_argument(
        "--signer-public-key",
        type=Path,
        help="optional sender signing public-key PEM for signature verification",
    )
    args = parser.parse_args(argv)

    try:
        plaintext, verified = decode_file(
            args.ciphertext.read_bytes(),
            args.private_key.read_bytes(),
            args.iv_hex,
            args.wrapped_key_hex,
            args.signer_public_key.read_bytes() if args.signer_public_key else None,
            args.oaep_hash,
        )
        file_descriptor = os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(file_descriptor, "wb") as output_file:
            output_file.write(plaintext)
    except (OSError, TypeError, ValueError) as exc:
        parser.exit(1, f"{parser.prog}: error: {exc}\n")

    if verified:
        print(f"Decrypted and signature-verified file written to {args.output}")
    else:
        print(
            f"Decrypted file written to {args.output}; signature NOT verified "
            "(provide --signer-public-key to verify it)."
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
