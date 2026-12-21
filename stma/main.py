from __future__ import annotations

import base64
import binascii
import logging
import os
import re
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from Crypto.Cipher import DES
from Crypto.PublicKey import RSA
from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.staticfiles import StaticFiles
from sqlalchemy import delete, func, or_, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from stma.database import create_database, initialize_database
from stma.models import (
    ChatMessage,
    Document,
    LoginSession,
    PublicKey,
    Relationship,
    RequestLog,
    User,
)
from stma.schemas import (
    Credentials,
    DocumentUpload,
    DocumentView,
    MessageCreate,
    MessageView,
    PublicKeyCreate,
    PublicKeyView,
    Registration,
    RelationshipCreate,
    RelationshipView,
    RequestLogView,
    RoleAssignment,
    StudentSelection,
    TokenView,
    UserCreate,
    UserView,
)
from stma.security import (
    hash_password,
    issue_session_token,
    session_expiration,
    token_digest,
    verify_password,
)

logger = logging.getLogger(__name__)
bearer_scheme = HTTPBearer(auto_error=False)
SAFE_FILENAME = re.compile(r"^[^/\\\x00-\x1f\x7f]+$")
# A message is at most 4000 characters (16000 UTF-8 bytes) plus its signature and padding.
MAX_MESSAGE_CIPHERTEXT_BYTES = 20 * 1024
# The request log keeps this many of the newest entries.
REQUEST_LOG_LIMIT = 10_000


def _as_utc(moment: datetime) -> datetime:
    # SQLite returns times without a time zone; every stored time is UTC.
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def _person(user: User) -> str:
    return " ".join(filter(None, [user.first_name, user.last_name])) or user.username


def _decode_b64(value: str, field: str) -> bytes:
    try:
        return base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise HTTPException(status_code=422, detail=f"{field} must be valid base64.") from exc


def _encode_b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _check_des_ciphertext(ciphertext: bytes, iv: bytes, max_bytes: int, item: str) -> None:
    if not ciphertext or len(ciphertext) % DES.block_size:
        raise HTTPException(status_code=422, detail="Ciphertext must contain complete DES blocks.")
    if len(ciphertext) > max_bytes:
        raise HTTPException(status_code=413, detail=f"Encrypted {item} exceeds the size limit.")
    if len(iv) != DES.block_size:
        raise HTTPException(status_code=422, detail="DES-CBC IV must be 8 bytes.")


def _require_key(db: Session, key_id: str, owner_id: str, purpose: str, detail: str) -> PublicKey:
    key = db.get(PublicKey, key_id)
    if key is None or key.user_id != owner_id or key.purpose != purpose:
        raise HTTPException(status_code=422, detail=detail)
    return key


def _require_wrapped_key_size(wrapped_key: bytes, key: PublicKey, detail: str) -> None:
    # RSA-OAEP output is exactly as long as the RSA modulus of the key it was made with.
    try:
        modulus_bytes = RSA.import_key(key.public_key_pem).size_in_bytes()
    except (ValueError, TypeError, IndexError) as exc:
        raise HTTPException(status_code=422, detail=detail) from exc
    if len(wrapped_key) != modulus_bytes:
        raise HTTPException(status_code=422, detail=detail)


def _message_view(record: ChatMessage) -> MessageView:
    return MessageView(
        id=record.id,
        relationship_id=record.relationship_id,
        sender_id=record.sender_id,
        ciphertext_b64=_encode_b64(record.ciphertext),
        iv_b64=_encode_b64(record.iv),
        wrapped_des_key_b64=_encode_b64(record.wrapped_des_key),
        sender_wrapped_des_key_b64=_encode_b64(record.sender_wrapped_des_key),
        recipient_key_id=record.recipient_key_id,
        sender_key_id=record.sender_key_id,
        signing_key_id=record.signing_key_id,
        created_at=record.created_at,
    )


def create_app(
    database_url: str | None = None,
    storage_dir: str | Path | None = None,
    max_document_bytes: int | None = None,
    session_hours: int | None = None,
    initialize_schema: bool = True,
    key_max_age_days: int | None = None,
) -> FastAPI:
    database_url = database_url or os.getenv("DATABASE_URL", "sqlite:///./stma.db")
    storage_dir = Path(storage_dir or os.getenv("STMA_STORAGE_DIR", "./storage")).resolve()
    max_document_bytes = max_document_bytes or int(os.getenv("STMA_MAX_DOCUMENT_BYTES", "15728640"))
    session_hours = session_hours or int(os.getenv("STMA_SESSION_HOURS", "12"))
    # Keys older than this may not be used for new messages and reports (Section 6.5.4).
    key_max_age_days = key_max_age_days or int(os.getenv("STMA_KEY_MAX_AGE_DAYS", "90"))
    key_lifetime = timedelta(days=key_max_age_days)

    engine, session_factory = create_database(database_url)
    if initialize_schema:
        initialize_database(engine)
    storage_dir.mkdir(parents=True, exist_ok=True)

    app = FastAPI(title="STMA", version="0.1.0")
    app.state.engine = engine
    app.state.session_factory = session_factory
    app.state.storage_dir = storage_dir
    app.state.max_document_bytes = max_document_bytes
    app.state.session_hours = session_hours
    app.state.key_lifetime = key_lifetime
    app.mount("/static", StaticFiles(directory=Path(__file__).parent / "static"), name="static")

    @app.middleware("http")
    async def revalidate_frontend(request: Request, call_next):
        # Without this, browsers heuristically cache the page scripts and keep
        # running a stale build against newer HTML after a redeploy.
        response = await call_next(request)
        if request.url.path == "/" or request.url.path.startswith("/static/"):
            response.headers["Cache-Control"] = "no-cache"
        return response

    def store_request_log(entry: RequestLog) -> None:
        try:
            with session_factory.begin() as db:
                db.add(entry)
                db.flush()
                # Now and then drop the oldest entries, so the log cannot grow without limit.
                if entry.id % 100 == 0:
                    db.execute(
                        delete(RequestLog).where(RequestLog.id <= entry.id - REQUEST_LOG_LIMIT)
                    )
        except Exception:  # a failed log entry must never fail the request itself
            logger.exception("Could not store a request log entry.")

    @app.middleware("http")
    async def record_request(request: Request, call_next):
        # Writes the request log that the Sysadmin reads on the dashboard (GET /api/admin/logs).
        started = time.perf_counter()
        status_code = 500
        try:
            response = await call_next(request)
            status_code = response.status_code
            return response
        finally:
            # Successful reads are left out: the clients repeat them every 3 to 5 seconds, and
            # they change nothing. Every change and every refused request is stored.
            if request.url.path.startswith("/api/") and (
                request.method != "GET" or status_code >= 400
            ):
                username, role = getattr(request.state, "log_user", (None, None))
                entry = RequestLog(
                    client_ip=request.client.host if request.client else None,
                    username=username,
                    role=role,
                    method=request.method,
                    path=request.url.path[:255],
                    status_code=status_code,
                    duration_ms=round((time.perf_counter() - started) * 1000),
                )
                await run_in_threadpool(store_request_log, entry)

    @app.get("/", include_in_schema=False)
    def login_page() -> FileResponse:
        return FileResponse(Path(__file__).parent / "static" / "login.html")

    def get_db(request: Request):
        with request.app.state.session_factory() as db:
            yield db

    def current_user(
        request: Request,
        credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
        db: Session = Depends(get_db),
    ) -> User:
        if credentials is None:
            raise HTTPException(status_code=401, detail="Authentication required.")
        token_hash = token_digest(credentials.credentials)
        login = db.scalar(
            select(LoginSession).where(
                LoginSession.token_hash == token_hash,
                LoginSession.expires_at > datetime.now(UTC),
            )
        )
        if login is None:
            raise HTTPException(status_code=401, detail="Session is invalid or expired.")
        user = db.get(User, login.user_id)
        if user is None:
            raise HTTPException(status_code=401, detail="Session user no longer exists.")
        request.state.login_session = login
        request.state.log_user = (user.username, user.role)
        return user

    def require_role(user: User, role: str) -> None:
        if user.role != role:
            raise HTTPException(status_code=403, detail="This operation is not permitted.")

    def get_relationship(db: Session, relationship_id: str) -> Relationship:
        relationship = db.get(Relationship, relationship_id)
        if relationship is None or not relationship.active:
            raise HTTPException(status_code=404, detail="Relationship not found.")
        return relationship

    def require_participant(relationship: Relationship, user: User) -> None:
        if user.id not in {relationship.student_id, relationship.evaluator_id}:
            raise HTTPException(status_code=404, detail="Relationship not found.")

    def counterpart_id(relationship: Relationship, user: User) -> str:
        require_participant(relationship, user)
        return (
            relationship.evaluator_id
            if user.id == relationship.student_id
            else relationship.student_id
        )

    def key_view(key: PublicKey) -> PublicKeyView:
        created_at = _as_utc(key.created_at)
        expires_at = created_at + key_lifetime
        return PublicKeyView(
            id=key.id,
            user_id=key.user_id,
            purpose=key.purpose,
            version=key.version,
            public_key_pem=key.public_key_pem,
            created_at=created_at,
            expires_at=expires_at,
            expired=expires_at <= datetime.now(UTC),
        )

    def require_current_key(db: Session, key: PublicKey, owner: User, user: User) -> None:
        """A new message or report may only use the newest key version of each user, and only
        while that key is younger than the key lifetime: this makes the rotation compulsory.
        Older keys stay in the database, so older items can still be opened."""
        newest = db.scalar(
            select(func.max(PublicKey.version)).where(
                PublicKey.user_id == key.user_id, PublicKey.purpose == key.purpose
            )
        )
        expired = _as_utc(key.created_at) + key_lifetime <= datetime.now(UTC)
        days = key_lifetime.days
        if owner.id == user.id:
            if key.version != newest:
                detail = "Your keys were replaced by newer ones. Load the private key files of your newest keys in the Security keys tab."
            elif expired:
                detail = f"Your keys are more than {days} days old. Generate new keys in the Security keys tab to continue."
            else:
                return
        elif key.version != newest:
            detail = f"{_person(owner)} has generated new keys. Send again to use them."
        elif expired:
            detail = f"{_person(owner)}\u2019s keys are more than {days} days old. You can send again after they generate new keys."
        else:
            return
        raise HTTPException(status_code=409, detail=detail)

    @app.post("/api/auth/register", response_model=UserView, status_code=201)
    def register(payload: Registration, request: Request, db: Session = Depends(get_db)) -> User:
        request.state.log_user = (payload.school_id.strip(), "pending")
        user = User(
            username=payload.school_id.strip(),
            password_hash=hash_password(payload.password),
            role="pending",
            first_name=payload.first_name.strip(),
            last_name=payload.last_name.strip(),
            school_id=payload.school_id.strip(),
        )
        db.add(user)
        try:
            db.commit()
        except IntegrityError as exc:
            db.rollback()
            raise HTTPException(status_code=409, detail="School ID is already registered.") from exc
        db.refresh(user)
        return user

    @app.post("/api/auth/login", response_model=TokenView)
    def login(payload: Credentials, request: Request, db: Session = Depends(get_db)) -> TokenView:
        user = db.scalar(select(User).where(User.username == payload.username))
        # The log names the account that was tried, also when the attempt fails.
        request.state.log_user = (payload.username, user.role if user else None)
        if user is None or not verify_password(user.password_hash, payload.password):
            raise HTTPException(status_code=401, detail="Invalid username or password.")
        if user.role == "pending":
            raise HTTPException(
                status_code=403,
                detail="Your account is awaiting role assignment by a Sysadmin.",
            )
        token, digest = issue_session_token()
        db.add(
            LoginSession(
                user_id=user.id,
                token_hash=digest,
                expires_at=session_expiration(session_hours),
            )
        )
        db.commit()
        return TokenView(access_token=token)

    @app.post("/api/auth/logout", status_code=204)
    def logout(
        request: Request,
        user: User = Depends(current_user),
        db: Session = Depends(get_db),
    ) -> None:
        del user
        login_session = request.state.login_session
        db.delete(login_session)
        db.commit()

    @app.get("/api/me", response_model=UserView)
    def me(user: User = Depends(current_user)) -> User:
        return user

    @app.post("/api/admin/users", response_model=UserView, status_code=201)
    def create_user(
        payload: UserCreate,
        user: User = Depends(current_user),
        db: Session = Depends(get_db),
    ) -> User:
        require_role(user, "sysadmin")
        new_user = User(
            username=payload.school_id.strip(),
            password_hash=hash_password(payload.password),
            role=payload.role,
            first_name=payload.first_name.strip(),
            last_name=payload.last_name.strip(),
            school_id=payload.school_id.strip(),
        )
        db.add(new_user)
        try:
            db.commit()
        except IntegrityError as exc:
            db.rollback()
            raise HTTPException(status_code=409, detail="School ID is already registered.") from exc
        db.refresh(new_user)
        return new_user

    @app.get("/api/admin/users", response_model=list[UserView])
    def list_admin_users(
        user: User = Depends(current_user),
        db: Session = Depends(get_db),
    ) -> list[User]:
        require_role(user, "sysadmin")
        return list(
            db.scalars(
                select(User)
                .where(User.role != "sysadmin")
                .order_by(User.role != "pending", User.created_at.desc())
            )
        )

    @app.patch("/api/admin/users/{user_id}/role", response_model=UserView)
    def assign_user_role(
        user_id: str,
        payload: RoleAssignment,
        user: User = Depends(current_user),
        db: Session = Depends(get_db),
    ) -> User:
        require_role(user, "sysadmin")
        target = db.get(User, user_id)
        if target is None or target.role == "sysadmin":
            raise HTTPException(status_code=404, detail="Account not found.")
        if target.role != payload.role and target.role != "pending":
            active_relationship = db.scalar(
                select(Relationship.id)
                .where(
                    Relationship.active.is_(True),
                    (Relationship.student_id == target.id)
                    | (Relationship.evaluator_id == target.id),
                )
                .limit(1)
            )
            if active_relationship is not None:
                raise HTTPException(
                    status_code=409,
                    detail="This account is in an active relationship. End the relationship before changing its role.",
                )
        if target.role == payload.role:
            raise HTTPException(
                status_code=409,
                detail="This account already has the selected role.",
            )
        target.role = payload.role
        db.commit()
        db.refresh(target)
        return target

    @app.delete("/api/admin/users/{user_id}", status_code=204)
    def delete_user(
        user_id: str,
        request: Request,
        user: User = Depends(current_user),
        db: Session = Depends(get_db),
    ) -> None:
        require_role(user, "sysadmin")
        target = db.get(User, user_id)
        if target is None or target.role == "sysadmin":
            raise HTTPException(status_code=404, detail="Account not found.")

        relationship_ids = list(
            db.scalars(
                select(Relationship.id).where(
                    or_(
                        Relationship.student_id == target.id,
                        Relationship.evaluator_id == target.id,
                    )
                )
            )
        )
        public_keys = list(db.scalars(select(PublicKey).where(PublicKey.user_id == target.id)))
        public_key_ids = [key.id for key in public_keys]
        document_filters = [Document.sender_id == target.id]
        if relationship_ids:
            document_filters.append(Document.relationship_id.in_(relationship_ids))
        if public_key_ids:
            document_filters.extend(
                [
                    Document.recipient_key_id.in_(public_key_ids),
                    Document.signing_key_id.in_(public_key_ids),
                ]
            )
        documents = list(db.scalars(select(Document).where(or_(*document_filters))))
        storage_paths = [
            request.app.state.storage_dir / record.storage_name for record in documents
        ]

        message_filters = [ChatMessage.sender_id == target.id]
        if relationship_ids:
            message_filters.append(ChatMessage.relationship_id.in_(relationship_ids))
        if public_key_ids:
            message_filters.extend(
                [
                    ChatMessage.recipient_key_id.in_(public_key_ids),
                    ChatMessage.sender_key_id.in_(public_key_ids),
                    ChatMessage.signing_key_id.in_(public_key_ids),
                ]
            )
        for record in documents:
            db.delete(record)
        for message in db.scalars(select(ChatMessage).where(or_(*message_filters))):
            db.delete(message)
        for key in public_keys:
            db.delete(key)
        for relationship in db.scalars(
            select(Relationship).where(
                or_(
                    Relationship.student_id == target.id,
                    Relationship.evaluator_id == target.id,
                )
            )
        ):
            db.delete(relationship)
        for login in db.scalars(select(LoginSession).where(LoginSession.user_id == target.id)):
            db.delete(login)
        db.delete(target)
        db.commit()

        failed_cleanup = []
        for storage_path in storage_paths:
            try:
                storage_path.unlink(missing_ok=True)
            except OSError:
                failed_cleanup.append(storage_path.name)
        if failed_cleanup:
            raise HTTPException(
                status_code=500,
                detail=(
                    "The account and database records were deleted, but some encrypted files "
                    f"could not be removed: {', '.join(failed_cleanup)}."
                ),
            )

    @app.post(
        "/api/admin/relationships",
        response_model=RelationshipView,
        status_code=201,
    )
    def create_relationship(
        payload: RelationshipCreate,
        user: User = Depends(current_user),
        db: Session = Depends(get_db),
    ) -> RelationshipView:
        require_role(user, "sysadmin")
        student = db.get(User, payload.student_id)
        evaluator = db.get(User, payload.evaluator_id)
        if student is None or student.role != "student":
            raise HTTPException(status_code=422, detail="student_id must identify a student.")
        if evaluator is None or evaluator.role != "evaluator":
            raise HTTPException(status_code=422, detail="evaluator_id must identify an evaluator.")
        relationship = db.scalar(
            select(Relationship).where(
                Relationship.student_id == student.id,
                Relationship.evaluator_id == evaluator.id,
            )
        )
        if relationship is not None:
            if relationship.active:
                raise HTTPException(status_code=409, detail="This relationship already exists.")
            relationship.active = True
        else:
            relationship = Relationship(student_id=student.id, evaluator_id=evaluator.id)
            db.add(relationship)
        try:
            db.commit()
        except IntegrityError as exc:
            db.rollback()
            raise HTTPException(
                status_code=409, detail="This relationship already exists."
            ) from exc
        return RelationshipView(
            id=relationship.id,
            student_id=student.id,
            evaluator_id=evaluator.id,
            student_username=student.username,
            evaluator_username=evaluator.username,
            student_name=" ".join(filter(None, [student.first_name, student.last_name]))
            or student.username,
            evaluator_name=" ".join(filter(None, [evaluator.first_name, evaluator.last_name]))
            or evaluator.username,
        )

    @app.get("/api/relationships", response_model=list[RelationshipView])
    def list_relationships(
        user: User = Depends(current_user),
        db: Session = Depends(get_db),
    ) -> list[RelationshipView]:
        if user.role == "sysadmin":
            raise HTTPException(
                status_code=403, detail="Sysadmins do not access client workspaces."
            )
        relationships = list(
            db.scalars(
                select(Relationship).where(
                    Relationship.active.is_(True),
                    (Relationship.student_id == user.id) | (Relationship.evaluator_id == user.id),
                )
            )
        )
        return [
            RelationshipView(
                id=relationship.id,
                student_id=relationship.student_id,
                evaluator_id=relationship.evaluator_id,
                student_username=relationship.student.username,
                evaluator_username=relationship.evaluator.username,
                student_name=" ".join(
                    filter(None, [relationship.student.first_name, relationship.student.last_name])
                )
                or relationship.student.username,
                evaluator_name=" ".join(
                    filter(
                        None,
                        [relationship.evaluator.first_name, relationship.evaluator.last_name],
                    )
                )
                or relationship.evaluator.username,
            )
            for relationship in relationships
        ]

    @app.post("/api/relationships", response_model=RelationshipView, status_code=201)
    def select_student(
        payload: StudentSelection,
        response: Response,
        user: User = Depends(current_user),
        db: Session = Depends(get_db),
    ) -> RelationshipView:
        require_role(user, "evaluator")
        student = db.scalar(
            select(User).where(
                User.school_id == payload.school_id.strip(),
                User.role == "student",
            )
        )
        if student is None:
            raise HTTPException(status_code=404, detail="No student found with that School ID.")

        relationship = db.scalar(
            select(Relationship).where(
                Relationship.student_id == student.id,
                Relationship.evaluator_id == user.id,
            )
        )
        if relationship is not None:
            if relationship.active:
                raise HTTPException(
                    status_code=409, detail="This student is already in your relationships."
                )
            relationship.active = True
            response.status_code = 200
        else:
            relationship = Relationship(student_id=student.id, evaluator_id=user.id)
            db.add(relationship)

        try:
            db.commit()
        except IntegrityError as exc:
            db.rollback()
            raise HTTPException(
                status_code=409, detail="This student is already in your relationships."
            ) from exc

        return RelationshipView(
            id=relationship.id,
            student_id=student.id,
            evaluator_id=user.id,
            student_username=student.username,
            evaluator_username=user.username,
            student_name=" ".join(filter(None, [student.first_name, student.last_name]))
            or student.username,
            evaluator_name=" ".join(filter(None, [user.first_name, user.last_name]))
            or user.username,
        )

    @app.delete("/api/relationships/{relationship_id}", status_code=204)
    def disown_student(
        relationship_id: str,
        user: User = Depends(current_user),
        db: Session = Depends(get_db),
    ) -> None:
        require_role(user, "evaluator")
        relationship = get_relationship(db, relationship_id)
        if relationship.evaluator_id != user.id:
            raise HTTPException(status_code=404, detail="Relationship not found.")
        relationship.active = False
        db.commit()

    @app.post(
        "/api/relationships/{relationship_id}/keys", response_model=PublicKeyView, status_code=201
    )
    def publish_key(
        relationship_id: str,
        payload: PublicKeyCreate,
        user: User = Depends(current_user),
        db: Session = Depends(get_db),
    ) -> PublicKeyView:
        relationship = get_relationship(db, relationship_id)
        require_participant(relationship, user)
        try:
            key = RSA.import_key(payload.public_key_pem)
        except (ValueError, IndexError, TypeError) as exc:
            raise HTTPException(status_code=422, detail="Invalid RSA public key.") from exc
        if key.has_private() or key.size_in_bits() < 2048:
            raise HTTPException(
                status_code=422,
                detail="Provide an RSA public key of at least 2048 bits; private keys must remain local.",
            )
        latest_version = db.scalar(
            select(func.max(PublicKey.version)).where(
                PublicKey.user_id == user.id,
                PublicKey.purpose == payload.purpose,
            )
        )
        record = PublicKey(
            user_id=user.id,
            purpose=payload.purpose,
            version=(latest_version or 0) + 1,
            public_key_pem=key.export_key(format="PEM").decode("ascii"),
        )
        db.add(record)
        db.commit()
        db.refresh(record)
        return key_view(record)

    @app.get(
        "/api/relationships/{relationship_id}/keys",
        response_model=list[PublicKeyView],
    )
    def list_public_keys(
        relationship_id: str,
        user: User = Depends(current_user),
        db: Session = Depends(get_db),
    ) -> list[PublicKeyView]:
        relationship = get_relationship(db, relationship_id)
        require_participant(relationship, user)
        return [
            key_view(key)
            for key in db.scalars(
                select(PublicKey)
                .where(PublicKey.user_id.in_([relationship.student_id, relationship.evaluator_id]))
                .order_by(PublicKey.created_at, PublicKey.version)
            )
        ]

    @app.post(
        "/api/relationships/{relationship_id}/messages",
        response_model=MessageView,
        status_code=201,
    )
    def send_message(
        relationship_id: str,
        payload: MessageCreate,
        user: User = Depends(current_user),
        db: Session = Depends(get_db),
    ) -> MessageView:
        relationship = get_relationship(db, relationship_id)
        recipient_id = counterpart_id(relationship, user)
        ciphertext = _decode_b64(payload.ciphertext_b64, "ciphertext")
        iv = _decode_b64(payload.iv_b64, "iv")
        wrapped_key = _decode_b64(payload.wrapped_des_key_b64, "wrapped_des_key")
        sender_wrapped_key = _decode_b64(
            payload.sender_wrapped_des_key_b64, "sender_wrapped_des_key"
        )
        _check_des_ciphertext(ciphertext, iv, MAX_MESSAGE_CIPHERTEXT_BYTES, "message")

        recipient_key = _require_key(
            db,
            payload.recipient_key_id,
            recipient_id,
            "encryption",
            "Recipient encryption key is invalid.",
        )
        sender_key = _require_key(
            db, payload.sender_key_id, user.id, "encryption", "Sender encryption key is invalid."
        )
        signing_key = _require_key(
            db, payload.signing_key_id, user.id, "signing", "Sender signing key is invalid."
        )
        _require_wrapped_key_size(
            wrapped_key, recipient_key, "Wrapped key is not valid for the selected recipient key."
        )
        _require_wrapped_key_size(
            sender_wrapped_key,
            sender_key,
            "Sender's wrapped key is not valid for the selected sender key.",
        )
        recipient = db.get(User, recipient_id)
        require_current_key(db, recipient_key, recipient, user)
        require_current_key(db, sender_key, user, user)
        require_current_key(db, signing_key, user, user)

        message = ChatMessage(
            relationship_id=relationship.id,
            sender_id=user.id,
            ciphertext=ciphertext,
            iv=iv,
            wrapped_des_key=wrapped_key,
            sender_wrapped_des_key=sender_wrapped_key,
            recipient_key_id=recipient_key.id,
            sender_key_id=sender_key.id,
            signing_key_id=signing_key.id,
        )
        db.add(message)
        db.commit()
        db.refresh(message)
        return _message_view(message)

    @app.get(
        "/api/relationships/{relationship_id}/messages",
        response_model=list[MessageView],
    )
    def list_messages(
        relationship_id: str,
        user: User = Depends(current_user),
        db: Session = Depends(get_db),
    ) -> list[MessageView]:
        relationship = get_relationship(db, relationship_id)
        require_participant(relationship, user)
        return [
            _message_view(message)
            for message in db.scalars(
                select(ChatMessage)
                .where(ChatMessage.relationship_id == relationship_id)
                .order_by(ChatMessage.created_at, ChatMessage.id)
            )
        ]

    @app.post(
        "/api/relationships/{relationship_id}/documents",
        response_model=DocumentView,
        status_code=201,
    )
    def upload_document(
        relationship_id: str,
        payload: DocumentUpload,
        request: Request,
        user: User = Depends(current_user),
        db: Session = Depends(get_db),
    ) -> DocumentView:
        relationship = get_relationship(db, relationship_id)
        recipient_id = counterpart_id(relationship, user)
        if not SAFE_FILENAME.fullmatch(payload.filename) or payload.filename in {".", ".."}:
            raise HTTPException(status_code=422, detail="Filename must not contain a path.")
        ciphertext = _decode_b64(payload.ciphertext_b64, "ciphertext")
        iv = _decode_b64(payload.iv_b64, "iv")
        wrapped_key = _decode_b64(payload.wrapped_des_key_b64, "wrapped_des_key")
        _check_des_ciphertext(ciphertext, iv, request.app.state.max_document_bytes, "document")

        recipient_key = _require_key(
            db,
            payload.recipient_key_id,
            recipient_id,
            "encryption",
            "Recipient encryption key is invalid.",
        )
        signing_key = _require_key(
            db, payload.signing_key_id, user.id, "signing", "Sender signing key is invalid."
        )
        _require_wrapped_key_size(
            wrapped_key, recipient_key, "Wrapped key is not valid for the selected recipient key."
        )
        require_current_key(db, recipient_key, db.get(User, recipient_id), user)
        require_current_key(db, signing_key, user, user)

        storage_name = str(uuid4())
        storage_path = request.app.state.storage_dir / storage_name
        try:
            with storage_path.open("xb") as encrypted_file:
                encrypted_file.write(ciphertext)
            record = Document(
                relationship_id=relationship.id,
                sender_id=user.id,
                filename=payload.filename,
                storage_name=storage_name,
                ciphertext_size=len(ciphertext),
                iv=iv,
                wrapped_des_key=wrapped_key,
                recipient_key_id=recipient_key.id,
                signing_key_id=signing_key.id,
            )
            db.add(record)
            db.commit()
            db.refresh(record)
        except Exception:
            db.rollback()
            storage_path.unlink(missing_ok=True)
            raise

        return DocumentView(
            id=record.id,
            relationship_id=record.relationship_id,
            sender_id=record.sender_id,
            filename=record.filename,
            ciphertext_size=record.ciphertext_size,
            iv_b64=base64.b64encode(record.iv).decode("ascii"),
            wrapped_des_key_b64=base64.b64encode(record.wrapped_des_key).decode("ascii"),
            recipient_key_id=record.recipient_key_id,
            signing_key_id=record.signing_key_id,
            ciphertext_b64=base64.b64encode(ciphertext).decode("ascii"),
            created_at=record.created_at,
        )

    @app.get(
        "/api/relationships/{relationship_id}/documents/ids",
        response_model=list[str],
    )
    def list_document_ids(
        relationship_id: str,
        user: User = Depends(current_user),
        db: Session = Depends(get_db),
    ) -> list[str]:
        # Cheap change check for polling clients; the full listing carries ciphertext.
        relationship = get_relationship(db, relationship_id)
        require_participant(relationship, user)
        return list(
            db.scalars(
                select(Document.id)
                .where(Document.relationship_id == relationship_id)
                .order_by(Document.created_at, Document.id)
            )
        )

    @app.get(
        "/api/relationships/{relationship_id}/documents",
        response_model=list[DocumentView],
    )
    def list_documents(
        relationship_id: str,
        request: Request,
        user: User = Depends(current_user),
        db: Session = Depends(get_db),
    ) -> list[DocumentView]:
        relationship = get_relationship(db, relationship_id)
        require_participant(relationship, user)
        documents = db.scalars(
            select(Document)
            .where(Document.relationship_id == relationship_id)
            .order_by(Document.created_at, Document.id)
        )
        results: list[DocumentView] = []
        for record in documents:
            try:
                ciphertext = (request.app.state.storage_dir / record.storage_name).read_bytes()
            except OSError as exc:
                raise HTTPException(
                    status_code=500, detail="Encrypted document is unavailable."
                ) from exc
            results.append(
                DocumentView(
                    id=record.id,
                    relationship_id=record.relationship_id,
                    sender_id=record.sender_id,
                    filename=record.filename,
                    ciphertext_size=record.ciphertext_size,
                    iv_b64=base64.b64encode(record.iv).decode("ascii"),
                    wrapped_des_key_b64=base64.b64encode(record.wrapped_des_key).decode("ascii"),
                    recipient_key_id=record.recipient_key_id,
                    signing_key_id=record.signing_key_id,
                    ciphertext_b64=base64.b64encode(ciphertext).decode("ascii"),
                    created_at=record.created_at,
                )
            )
        return results

    @app.get("/api/admin/health")
    def admin_health(
        user: User = Depends(current_user),
        db: Session = Depends(get_db),
    ) -> dict[str, int | str]:
        require_role(user, "sysadmin")
        db.execute(text("SELECT 1"))
        return {
            "status": "ok",
            "users": db.scalar(select(func.count()).select_from(User)) or 0,
            "relationships": db.scalar(
                select(func.count()).select_from(Relationship).where(Relationship.active.is_(True))
            )
            or 0,
            "documents": db.scalar(select(func.count()).select_from(Document)) or 0,
        }

    @app.get("/api/admin/logs", response_model=list[RequestLogView])
    def admin_logs(
        failures_only: bool = False,
        limit: int = Query(default=200, ge=1, le=500),
        user: User = Depends(current_user),
        db: Session = Depends(get_db),
    ) -> list[RequestLogView]:
        require_role(user, "sysadmin")
        query = select(RequestLog).order_by(RequestLog.id.desc()).limit(limit)
        if failures_only:
            query = query.where(RequestLog.status_code >= 400)
        views = []
        for entry in db.scalars(query):
            view = RequestLogView.model_validate(entry)
            view.created_at = _as_utc(entry.created_at)
            views.append(view)
        return views

    return app


app = create_app()
