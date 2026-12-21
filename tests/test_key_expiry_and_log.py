import base64
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from stma.crypto import encrypt_message, generate_rsa_key_pair
from stma.main import create_app
from stma.models import PublicKey, RequestLog, User
from stma.security import hash_password


def message_payload(sealed, recipient_key_id, sender_key_id, signing_key_id):
    def b64(data):
        return base64.b64encode(data).decode("ascii")

    return {
        "ciphertext_b64": b64(sealed.ciphertext),
        "iv_b64": b64(sealed.iv),
        "wrapped_des_key_b64": b64(sealed.wrapped_key),
        "sender_wrapped_des_key_b64": b64(sealed.sender_wrapped_key),
        "recipient_key_id": recipient_key_id,
        "sender_key_id": sender_key_id,
        "signing_key_id": signing_key_id,
    }


@pytest.fixture(scope="module")
def pairs():
    names = ("s_sign", "s_enc", "t_sign", "t_enc", "s_sign2", "s_enc2", "t_enc2")
    return {name: generate_rsa_key_pair(2048) for name in names}


def make_app(tmp_path):
    app = create_app(
        database_url=f"sqlite:///{tmp_path / 'stma.db'}", storage_dir=tmp_path / "encrypted"
    )
    with app.state.session_factory.begin() as db:
        for username, role, first, last in (
            ("sysadmin", "sysadmin", None, None),
            ("22001234", "student", "Ayse", "Ornek"),
            ("EV1042", "evaluator", "Murat", "Deneme"),
        ):
            db.add(
                User(
                    username=username,
                    school_id=None if role == "sysadmin" else username,
                    first_name=first,
                    last_name=last,
                    password_hash=hash_password(f"{username} password long"),
                    role=role,
                )
            )
    return app


def sign_in(client, username):
    login = client.post(
        "/api/auth/login", json={"username": username, "password": f"{username} password long"}
    )
    assert login.status_code == 200
    return {"Authorization": f"Bearer {login.json()['access_token']}"}


def age_keys(app, username, days):
    """Moves the creation time of all keys of one user back, as if they were made earlier."""
    with app.state.session_factory.begin() as db:
        user_id = db.query(User.id).filter_by(username=username).scalar()
        for key in db.query(PublicKey).filter_by(user_id=user_id):
            key.created_at = datetime.now(UTC) - timedelta(days=days)


def test_keys_expire_after_90_days_and_only_the_newest_key_is_accepted(tmp_path, pairs):
    app = make_app(tmp_path)
    with TestClient(app) as client:
        student, teacher = sign_in(client, "22001234"), sign_in(client, "EV1042")
        relationship = client.post(
            "/api/relationships", headers=teacher, json={"school_id": "22001234"}
        ).json()
        base = f"/api/relationships/{relationship['id']}"

        def publish(headers, purpose, name):
            response = client.post(
                f"{base}/keys",
                headers=headers,
                json={"purpose": purpose, "public_key_pem": pairs[name][1].decode("ascii")},
            )
            assert response.status_code == 201
            return response.json()

        s_sign, s_enc = (
            publish(student, "signing", "s_sign"),
            publish(student, "encryption", "s_enc"),
        )
        t_enc = publish(teacher, "encryption", "t_enc")
        publish(teacher, "signing", "t_sign")

        # A new key is valid for 90 days, and the server says so in every key listing.
        created = datetime.fromisoformat(s_sign["created_at"])
        assert datetime.fromisoformat(s_sign["expires_at"]) - created == timedelta(days=90)
        assert s_sign["expired"] is False

        def send(signing, sender_key, recipient_key, sign_with="s_sign", recipient="t_enc"):
            sealed = encrypt_message(
                "Hello", pairs[sign_with][0], pairs[recipient][1], pairs["s_enc"][1]
            )
            return client.post(
                f"{base}/messages",
                headers=student,
                json=message_payload(sealed, recipient_key["id"], sender_key["id"], signing["id"]),
            )

        assert send(s_sign, s_enc, t_enc).status_code == 201

        # 91 days later the evaluator's keys have expired: nothing new may be encrypted for them.
        age_keys(app, "EV1042", 91)
        listed = {key["id"]: key for key in client.get(f"{base}/keys", headers=student).json()}
        assert listed[t_enc["id"]]["expired"] is True
        assert listed[s_sign["id"]]["expired"] is False
        refused = send(s_sign, s_enc, t_enc)
        assert refused.status_code == 409
        assert refused.json()["detail"] == (
            "Murat Deneme\u2019s keys are more than 90 days old. "
            "You can send again after they generate new keys."
        )

        # The evaluator generates new keys; now the replaced key is refused, the new one works.
        t_enc2 = publish(teacher, "encryption", "t_enc2")
        assert t_enc2["version"] == 2 and t_enc2["expired"] is False
        assert "has generated new keys" in send(s_sign, s_enc, t_enc).json()["detail"]
        assert send(s_sign, s_enc, t_enc2, recipient="t_enc2").status_code == 201

        # The student's own keys expire too, and then the student must make new ones.
        age_keys(app, "22001234", 91)
        own = send(s_sign, s_enc, t_enc2, recipient="t_enc2")
        assert own.status_code == 409
        assert own.json()["detail"].startswith("Your keys are more than 90 days old.")
        s_sign2 = publish(student, "signing", "s_sign2")
        s_enc_new = publish(student, "encryption", "s_enc2")
        # A signature made with the replaced signing key is refused even with a valid sender key.
        assert send(s_sign, s_enc_new, t_enc2, recipient="t_enc2").status_code == 409
        assert (
            send(s_sign2, s_enc_new, t_enc2, sign_with="s_sign2", recipient="t_enc2").status_code
            == 201
        )

        # Old keys stay in the database, so the old messages can still be opened.
        assert len(client.get(f"{base}/messages", headers=teacher).json()) == 3
        assert len(client.get(f"{base}/keys", headers=teacher).json()) == 7


def test_the_sysadmin_reads_the_request_log(tmp_path):
    app = make_app(tmp_path)
    with TestClient(app) as client:
        assert (
            client.post(
                "/api/auth/login", json={"username": "EV1042", "password": "wrong password!!"}
            ).status_code
            == 401
        )
        teacher = sign_in(client, "EV1042")
        assert client.get("/api/relationships", headers=teacher).status_code == 200
        assert (
            client.post(
                "/api/relationships", headers=teacher, json={"school_id": "nobody"}
            ).status_code
            == 404
        )
        assert client.get("/api/admin/logs", headers=teacher).status_code == 403
        admin = sign_in(client, "sysadmin")

        log = client.get("/api/admin/logs", headers=admin)
        assert log.status_code == 200
        rows = [(e["method"], e["path"], e["status_code"], e["username"]) for e in log.json()]
        # Newest first. Successful reads, such as the conversation list, are not stored.
        assert rows == [
            ("POST", "/api/auth/login", 200, "sysadmin"),
            ("GET", "/api/admin/logs", 403, "EV1042"),
            ("POST", "/api/relationships", 404, "EV1042"),
            ("POST", "/api/auth/login", 200, "EV1042"),
            ("POST", "/api/auth/login", 401, "EV1042"),
        ]
        entry = log.json()[0]
        assert entry["role"] == "sysadmin" and entry["client_ip"] == "testclient"
        assert entry["duration_ms"] >= 0 and entry["created_at"].endswith("Z")

        failures = client.get("/api/admin/logs?failures_only=true", headers=admin).json()
        assert [e["status_code"] for e in failures] == [403, 404, 401]
        assert len(client.get("/api/admin/logs?limit=2", headers=admin).json()) == 2
        assert client.get("/api/admin/logs?limit=501", headers=admin).status_code == 422

    # Passwords and tokens are never written to the log.
    with app.state.session_factory() as db:
        stored = " ".join(
            f"{e.username} {e.path} {e.client_ip}" for e in db.query(RequestLog).all()
        )
    assert "password" not in stored and "Bearer" not in stored
