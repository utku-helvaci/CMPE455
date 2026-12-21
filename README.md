# STMA

Summer Training Management Application: a Python API for student–evaluator chat and report exchange. Chat messages and reports are signed and DES-encrypted in the browser; the server stores only ciphertext, and clients keep their private RSA keys.

An animated walkthrough of the encryption, the Docker setup, the database tables and what each role may do is at <https://utku-helvaci.github.io/CMPE455/> ([Türkçe](https://utku-helvaci.github.io/CMPE455/#tr)). Its source is `docs/encryption-walkthrough.html`; every change to that file on `main` republishes the page, and nothing else from the repository is published.

## Current implementation

- A responsive sign-in page and role-aware workspace are served at `/`. Students and evaluators can use assigned conversations, exchange signed DES-encrypted chat messages, manage RSA public keys, and send/receive signed DES-encrypted reports. Sysadmins see operational health counts and the request log, never content.
- Students and teachers can register with their name, surname, school ID, and password. New accounts remain pending until a Sysadmin assigns the student or evaluator role from the admin workspace; pending users cannot sign in. Existing account roles are preserved. Student and evaluator school IDs are also their login names; Sysadmins can use a separate username.
- Teachers add students by entering the exact school ID, without browsing a directory. Teachers can end a relationship; this removes active access but retains the old messages and encrypted files. Re-adding the same student restores that relationship and its history.
- The conversation list refreshes every five seconds, so a relationship that a teacher adds or ends appears on the student's screen without signing in again.
- Sysadmins can permanently delete a student or evaluator account from the admin workspace. This also removes the account's relationships, messages, public keys, report records, and stored encrypted report files; the action cannot be undone. Sysadmin accounts are not exposed in the user list.
- Existing SQLite databases are updated at startup to add the new student profile columns; existing accounts remain in place.
- Upgrading a database from before chat was encrypted removes its old chat messages. They were stored as readable text and cannot be converted: signing a message needs the sender's private key, which the server never has. Accounts, relationships, keys and reports are kept.
- FastAPI and Uvicorn provide the HTTP API.
- PostgreSQL is the intended shared database. SQLite is the local-development default.
- SQLAlchemy manages database records.
- Argon2id hashes account passwords; login tokens are random, expire after 12 hours, and are stored only as SHA-256 digests.
- Client-side processing of reports and chat messages uses RSA-PSS/SHA-256 signatures, DES-CBC with PKCS#7 padding, and RSA-OAEP/SHA-256 to protect the DES key. There is no HMAC or second cipher.
- The recipient verifies the signature after decryption. A failed decryption or signature check is an error, not a successful receipt.
- Clients can generate 3072-bit RSA key pairs with `stma.crypto.generate_rsa_key_pair()`. Publish only the public key, keep private keys on the client computer, and restrict local access to their files.
- Chat messages use the same scheme as reports, so they are end-to-end encrypted: each message is signed and encrypted in the browser with a fresh DES key, and that key is wrapped with RSA twice, once for the recipient and once for the sender, so both can read the conversation later. The database stores only ciphertext. The workspace checks for new messages every three seconds; reading and sending them needs the private key files loaded in the **Security keys** tab, and decrypted text is kept only in that browser tab's memory until sign-out.
- The **Security keys** tab has one row per key version, newest first. Users load the newest version's files to send, and older versions' decryption files at the same time to read items that were encrypted for them. A file is accepted only in the row of the key it belongs to (the page compares the RSA modulus with the published public key).
- Keys are valid for 90 days (`STMA_KEY_MAX_AGE_DAYS`). The server stores a new message or report only if every key it names is its owner's newest version and has not expired; otherwise it answers 409. A user whose keys have expired gets a dialog that blocks the workspace until they generate new keys or sign out. Keys are always generated in the browser: a server that made them would see the private keys.
- Sysadmin health endpoints expose service counts, not chat or document contents. Database administrators can still access database records; restrict database credentials accordingly.
- Every API request that changes something or is refused is written to the `request_logs` table: time, client IP, account, method, path, status and duration. Successful reads are not logged, because clients repeat them every few seconds; message text, report contents, keys and passwords never are. The newest 10,000 entries are kept. Sysadmins read the log on their dashboard (**Server requests**) or with `GET /api/admin/logs`.

DES is used because the course assignment requires it. DES has a short effective key and is not appropriate for real sensitive documents.

## Local development

Use Python 3.12 or newer. Create a virtual environment and install dependencies:

```sh
python -m venv .venv
source .venv/bin/activate        # Windows PowerShell: .venv\Scripts\Activate.ps1
python -m pip install -r requirements-dev.txt
```

`requirements.txt` lists what the server needs to run; `requirements-dev.txt` adds the test tools on top of it.

| Package | Used for |
| --- | --- |
| `fastapi` | HTTP API and request validation (brings in Pydantic and Starlette) |
| `uvicorn` | ASGI server that runs the app |
| `sqlalchemy` | Database models and queries |
| `psycopg[binary]` | PostgreSQL driver; not used when running on SQLite |
| `pycryptodome` | RSA and DES for `stma.crypto` and server-side key and ciphertext validation |
| `argon2-cffi` | Argon2id password hashing |
| `pytest`, `httpx` (dev only) | Test suite and FastAPI's test client |

For a quick single-computer run, leave `DATABASE_URL` unset to use a local SQLite database. To use PostgreSQL, create a database and role, then set the connection string (see `.env.example` for its format). `DATABASE_URL` and `STMA_STORAGE_DIR` are read from the process environment.

Create the initial Sysadmin account; the password is requested interactively and is not placed in shell history:

```sh
python -m stma.cli create-admin sysadmin
```

If a Sysadmin password is forgotten, reset it interactively without changing the account or its role. Existing sessions for that Sysadmin are revoked:

```sh
python -m stma.cli reset-admin-password sysadmin
```

Start the API:

```sh
uvicorn stma.main:app --host 0.0.0.0 --port 8000
```

Open `http://localhost:8000/` for the sign-in page and workspace, or `http://localhost:8000/docs` to explore the API. The page uses browser Web Crypto for 3072-bit RSA-PSS signatures and RSA-OAEP key wrapping, and a local JavaScript DES-CBC implementation for documents. RSA private keys are generated in the browser and downloaded only when the user clicks the provided download links. The browser keeps them in memory only for the current tab; the server receives only public keys. Downloaded private-key PEM files are not password-encrypted, so protect them with your device's access controls and keep secure backups. Verify the first client key out-of-band with its partner. Never use untrusted client devices for private keys.

For a two-computer demonstration, set the server host address reachable from the client computers and use a TLS reverse proxy such as Nginx. Do not expose the development server directly to an untrusted network.

## Headless Docker server on a LAN

The Docker Compose deployment runs the STMA app, PostgreSQL 16, and Nginx as separate containers. It persists the database and encrypted report storage in Docker volumes, publishes HTTPS on port 8000, and redirects HTTP on port 8001 to HTTPS. The app container installs only the packages in `requirements.txt`, and the Nginx container is a plain Nginx used as a TLS reverse proxy with no extra modules.

**Linux and macOS:** install Docker Engine or Docker Desktop with the Compose plugin, and OpenSSL. From the project root, run:

```sh
./deploy/start.sh
```

**Windows:** install Docker Desktop and start it. Nothing else is needed; the script runs OpenSSL inside a container. Double-click `deploy\start.bat`, or from the project root in PowerShell run:

```powershell
powershell -ExecutionPolicy Bypass -File deploy\start.ps1
```

The script generates a database password and a local certificate authority, then builds and starts the containers. To use a particular network address instead of automatic detection, set the server computer's LAN IP before the first run: `STMA_LAN_IP=192.168.1.20 ./deploy/start.sh`, or in PowerShell `$env:STMA_LAN_IP = "192.168.1.20"` followed by the command above. Create the first Sysadmin account in a terminal (the `docker compose` commands in this section are the same on every operating system):

```sh
docker compose --env-file .env.docker run --rm app python -m stma.cli create-admin sysadmin
```

To recover a forgotten Docker-deployment Sysadmin password, run:

```sh
docker compose --env-file .env.docker run --rm app python -m stma.cli reset-admin-password sysadmin
```

Open `https://<server-lan-ip>:8000/` from the server or another computer on the same trusted LAN. For browser Web Crypto to work, install `deploy/certs/ca.crt` as a trusted certificate authority on each client computer; the CA private key remains on the server and is not mounted into a container. The certificate is valid for the LAN IP chosen at setup. If that address changes, update `STMA_LAN_IP` in `.env.docker` and rerun the start script.

On Windows, `certutil -addstore -user Root deploy\certs\ca.crt` trusts the CA for Chrome and Edge. Firefox keeps its own certificate store: import `ca.crt` under Settings → Privacy & Security → Certificates → View Certificates → Authorities.

The deployment uses a Docker bridge network; PostgreSQL and the app port are not published to the host. Only Nginx is reachable externally. Allow inbound TCP ports 8000 (HTTPS) and, if desired, 8001 (HTTP redirect) in the server's firewall for the trusted LAN only. Do not forward these ports from a router to the public internet. Keep `.env.docker`, `deploy/certs/ca.key`, the database volume, and the encrypted-document volume backed up and restricted. `docker compose --env-file .env.docker down` stops the server without deleting its data; do not use `down -v` unless you intend to permanently remove the database and uploaded files.

### View the Docker database with HeidiSQL

The PostgreSQL port is intentionally not exposed on the LAN. To connect HeidiSQL on the Docker host, start a temporary relay and leave its window open: run `./deploy/expose.sh`, or on Windows double-click `deploy\expose.bat`.

The scripts run the following command, which you can also paste from the project directory:

```sh
docker run --rm --name stma-db-viewer \
  --network "$(docker inspect "$(docker compose --env-file .env.docker ps -q db)" \
    --format '{{range $name, $_ := .NetworkSettings.Networks}}{{$name}}{{end}}')" \
  -p 127.0.0.1:5433:5433 \
  alpine/socat TCP-LISTEN:5433,fork,reuseaddr TCP:db:5432
```

The command above is for Linux, macOS, or Git Bash. In Windows PowerShell, run this instead:

```powershell
$db = docker compose --env-file .env.docker ps -q db
$network = docker inspect $db --format '{{range $name, $_ := .NetworkSettings.Networks}}{{$name}}{{end}}'
docker run --rm --name stma-db-viewer --network $network -p 127.0.0.1:5433:5433 alpine/socat TCP-LISTEN:5433,fork,reuseaddr TCP:db:5432
```

In HeidiSQL, create a **PostgreSQL** session with:

- **Hostname / IP:** `127.0.0.1`
- **Port:** `5433`
- **User:** `stma`
- **Database:** `stma`
- **Password:** the value of `STMA_POSTGRES_PASSWORD` in the local `.env.docker` file

The password is a local deployment secret. Do not paste it into chat, screenshots, or this README, and do not commit `.env.docker`. The relay binds only to localhost; it does not expose PostgreSQL to other computers. Stop it with **Ctrl+C** when finished. To connect from a different computer, use an SSH tunnel to the Docker host rather than publishing PostgreSQL to the LAN.

### Show the stored encrypted reports

Uploaded reports are kept in the `stma_documents` Docker volume, mounted at `/app/storage` in the app container. Each file is the DES ciphertext exactly as the browser uploaded it, named by the `storage_name` column of the `documents` table. To copy them out while STMA is running:

```sh
./deploy/export-documents.sh
```

On Windows, double-click `deploy\export-documents.bat`, or run `powershell -ExecutionPolicy Bypass -File deploy\export-documents.ps1`.

This creates `encrypted-export/<date_time>/` in the project folder with:

- `files/`: the stored files, byte for byte, under their stored names
- `index.csv`: one row per file with its original name, sender, recipient, encrypted size, the key versions used, the IV and the upload time

The script also prints the first 32 bytes of each file. Nothing is decrypted: opening an exported file in a text editor shows unreadable bytes, and only the recipient can read the report, through the app, with their private key. `encrypted-export/` is ignored by Git.

Chat messages are stored the same way, but inside the database: open the `chat_messages` table in HeidiSQL and the `ciphertext` column holds unreadable bytes.

To look inside the container directly instead, for example during a live demo:

```sh
docker compose --env-file .env.docker exec app ls -l /app/storage
docker compose --env-file .env.docker exec app od -c -N 64 /app/storage/<stored file name>
```

## Initial workflow

1. Students and teachers register at `/` with name, surname, school ID, and a password of at least 12 characters. No keys or key files are needed during registration.
2. A Sysadmin signs in, opens **Assign account roles**, and assigns or updates each account as a student or teacher/evaluator. Role changes are blocked while an account has an active student–teacher relationship.
3. Students and teachers log in at `/` with their school ID and password after role assignment. Sysadmins use their provisioned username.
4. Teachers enter a student's exact school ID in the workspace to add the relationship. Sysadmins can also create relationships using `POST /api/admin/relationships`.
5. Each participant generates separate signing and encryption RSA key pairs locally and publishes the public keys to `POST /api/relationships/{id}/keys`. Verify key fingerprints out of band before relying on them.
6. The sender signs and encrypts the report locally, wraps the DES key for the recipient, then sends the ciphertext and key references to `POST /api/relationships/{id}/documents`.
7. The recipient downloads the encrypted package from `GET /api/relationships/{id}/documents`, unwraps the DES key locally, decrypts the report, and verifies its signature with the sender's signing public key.
8. Participants exchange chat messages through the relationship's `/messages` endpoints. Like a report, each message is signed and encrypted in the sender's browser; its DES key is wrapped for the recipient and for the sender, and each participant decrypts it and verifies the signature with their own keys.
9. A Sysadmin checks `GET /api/admin/health` and the request log, `GET /api/admin/logs`.

The workspace provides SHA-256 public-key fingerprints for users to compare through a trusted channel. RSA keys must be rotated every 90 days: the server refuses expired keys and keys that a newer version has replaced, and the workspace asks for new keys when they expire. Users can also rotate earlier with **Generate keys**. Each newly published key gets a higher version, and older public-key versions remain available so archived exchanges can identify the corresponding recipient private key. The server does not revoke compromised keys. Key backup and compromise/revocation procedures remain manual.

## Report

`STMA_Report.docx` is the term project report. Its cover page uses the layout of the Lab 2 report, with the EMU logo. To change a name or a date on it, edit `docs/report/cover.json` and run:

```sh
python3 docs/report/apply_cover.py
```

The script replaces only the cover (everything before the **Outline** heading) and needs nothing beyond the Python standard library. Close the report in Word or LibreOffice first.

## Tests

Install `requirements-dev.txt` as described under Local development, then run:

```sh
pytest
```

`tests/test_browser_crypto.py` runs the browser's encryption code under Node.js to check that it and the Python reference in `stma/crypto.py` can open each other's messages and reports. It is skipped when Node.js is not installed.
