import struct

import pytest
from Crypto.Cipher import DES, PKCS1_OAEP
from Crypto.Hash import SHA1, SHA256
from Crypto.PublicKey import RSA
from Crypto.Signature import pss
from Crypto.Util.Padding import pad

from manual_decrypt import decode_file, main


def make_encrypted_file(document, oaep_hash=SHA256):
    signer = RSA.generate(2048)
    recipient = RSA.generate(2048)
    des_key = b"8bytekey"
    iv = b"8byte-IV"
    signature = pss.new(signer).sign(SHA256.new(document))
    payload = struct.pack(">I", len(signature)) + signature + document
    ciphertext = DES.new(des_key, DES.MODE_CBC, iv).encrypt(pad(payload, DES.block_size))
    wrapped_key = PKCS1_OAEP.new(recipient.public_key(), hashAlgo=oaep_hash).encrypt(des_key)
    return signer, recipient, iv, ciphertext, wrapped_key


def test_decode_file_verifies_signature():
    document = b"decoded document"
    signer, recipient, iv, ciphertext, wrapped_key = make_encrypted_file(document)

    result, verified = decode_file(
        ciphertext,
        recipient.export_key(),
        iv,
        wrapped_key,
        signer.public_key().export_key(),
    )

    assert result == document
    assert verified


def test_decode_file_reports_when_signature_is_not_checked():
    document = b"decoded document"
    _, recipient, iv, ciphertext, wrapped_key = make_encrypted_file(document)

    result, verified = decode_file(ciphertext, recipient.export_key(), iv, wrapped_key)

    assert result == document
    assert not verified


def test_decode_file_supports_oaep_sha1():
    document = b"decoded document"
    signer, recipient, iv, ciphertext, wrapped_key = make_encrypted_file(document, SHA1)

    result, verified = decode_file(
        ciphertext,
        recipient.export_key(),
        iv,
        wrapped_key,
        signer.public_key().export_key(),
        "SHA1",
    )

    assert result == document
    assert verified


def test_cli_refuses_to_overwrite_an_existing_file(tmp_path):
    document = b"decoded document"
    signer, recipient, iv, ciphertext, wrapped_key = make_encrypted_file(document)
    ciphertext_path = tmp_path / "ciphertext"
    ciphertext_path.write_bytes(ciphertext)
    private_key_path = tmp_path / "recipient.pem"
    private_key_path.write_bytes(recipient.export_key())
    signer_key_path = tmp_path / "signer.pem"
    signer_key_path.write_bytes(signer.public_key().export_key())
    output_path = tmp_path / "existing.bin"
    output_path.write_bytes(b"keep this")

    with pytest.raises(SystemExit) as exc:
        main(
            [
                str(ciphertext_path),
                str(output_path),
                "--private-key",
                str(private_key_path),
                "--signer-public-key",
                str(signer_key_path),
                "--iv-hex",
                "x" + iv.hex(),
                "--wrapped-key-hex",
                "0x" + wrapped_key.hex(),
            ]
        )

    assert exc.value.code == 1
    assert output_path.read_bytes() == b"keep this"
