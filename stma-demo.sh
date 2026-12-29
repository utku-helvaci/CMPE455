# STMA demo helpers for the server laptop. Load them in a terminal, inside the project folder:
#
#     source ~/Downloads/stma-demo.sh
#
#   live      connected clients, new keys, messages and reports, refreshed every 2 seconds
#   keys      every client's public keys: old and new, with the time each one was made
#   stored    the newest report as the server stores it
#   flip      change one bit of that stored report; run it again to repair it
#   agekeys   make a user's keys 91 days old, for example: agekeys EV1042
#
# They only talk to the running containers. No project file is read or changed.
# To show what a command does, type for example: type stored

STMA_ZONE='Asia/Famagusta'

_stma() {
  if [ ! -f .env.docker ]; then echo "Go to the STMA project folder first (the one with compose.yaml)." >&2; return 1; fi
  docker compose --env-file .env.docker "$@"
}
_sql() { _stma exec -T db psql -U stma -d stma -q -P footer=off "$@"; }
_label() { printf '\e[1;38;5;231;48;5;28m SERVER \e[0;38;5;16;48;5;221m %s \e[0m \e[90m%s\e[0m\n' "$1" "$(TZ=$STMA_ZONE date +%T)"; }

live() {
  local clients events frame
  printf '\e[2J'
  while :; do
    # the pages ask for news every 3 to 5 seconds, so the app's own log shows who is connected
    clients=$(_stma logs --since 12s --no-log-prefix app 2>/dev/null | grep -oE '[0-9]+(\.[0-9]+){3}:[0-9]+ - "GET /api' | cut -d: -f1 | sort -u | sed "s/.*/'&'/" | paste -sd, -)
    # signing out deletes the session, and an open session ends 12 hours after its sign-in,
    # so the end of the session leads to the sign-in in the request log and to its address
    clients=$(_sql -At -F '  ' -c "SELECT DISTINCT l.client_ip, u.username || ' (' || u.role || ')'
      FROM login_sessions s JOIN users u ON u.id = s.user_id JOIN request_logs l ON l.username = u.username
      WHERE l.client_ip IN (${clients:-NULL}) AND l.path = '/api/auth/login' AND l.status_code = 200 AND s.expires_at > now()
        AND l.created_at BETWEEN s.expires_at - interval '12 hours' AND s.expires_at - interval '12 hours' + interval '10 seconds'
      ORDER BY 1, 2")
    events=$(_sql -c "SET TIME ZONE '$STMA_ZONE'" -c "
      SELECT to_char(e.at, 'DD Mon HH24:MI:SS') AS time, u.username AS client, e.what AS step, e.value
      FROM (
        SELECT created_at AS at, user_id AS who, 'new ' || purpose || ' key v' || version AS what,
               'n = ' || substr(replace(public_key_pem, chr(10), ''), 71, 40) || '…' AS value FROM public_keys
        UNION ALL
        SELECT created_at, sender_id, 'message stored',
               left(encode(ciphertext, 'hex'), 32) || ' … ' || right(encode(ciphertext, 'hex'), 16) FROM chat_messages
        UNION ALL
        SELECT created_at, sender_id, 'report stored', filename || ' (' || ciphertext_size || ' bytes)' FROM documents
      ) e JOIN users u ON u.id = e.who ORDER BY e.at DESC LIMIT 9")
    frame=$(_label 'CONNECTED CLIENTS'; printf '%s\n\n' "${clients:-nobody is signed in}"
            _label 'LATEST KEYS, MESSAGES AND REPORTS'; printf '%s\n' "$events")
    # draw over the old picture instead of clearing it, so the view never blinks
    printf '\e[H%s\n\e[J' "$(printf '%s\n' "$frame" | sed "s/\$/$(printf '\033')[K/")"
    sleep 2
  done
}

keys() {
  _label 'PUBLIC KEYS OF ALL CLIENTS'
  _sql -c "SET TIME ZONE '$STMA_ZONE'" -c "
    SELECT u.username AS client, k.purpose, 'v' || k.version AS version, to_char(k.created_at, 'DD Mon YYYY HH24:MI:SS') AS created,
           CASE WHEN k.version < max(k.version) OVER (PARTITION BY k.user_id, k.purpose) THEN 'old, replaced'
                WHEN k.created_at + interval '90 days' <= now() THEN 'expired' ELSE 'current' END AS status,
           'n = ' || substr(replace(k.public_key_pem, chr(10), ''), 71, 32) || '…' AS public_key
    FROM public_keys k JOIN users u ON u.id = k.user_id ORDER BY u.username, k.purpose DESC, k.version"
}

stored() {
  _label 'STORED REPORT'
  _sql -At -F '' -c "SET TIME ZONE '$STMA_ZONE'" -c "
    SELECT 'name        ', d.filename || ', sent by ' || u.username || ' at ' || to_char(d.created_at, 'HH24:MI:SS'),
           E'\nsaved as    /app/storage/', d.storage_name,
           E'\nIV          ', encode(d.iv, 'hex'),
           E'\nlocked key  ', left(encode(d.wrapped_des_key, 'hex'), 32) || ' … ' || right(encode(d.wrapped_des_key, 'hex'), 16)
    FROM documents d JOIN users u ON u.id = d.sender_id ORDER BY d.created_at DESC LIMIT 1"
  _stma exec -T app python -c "
import glob, os
path = max(glob.glob('/app/storage/*'), key=os.path.getmtime)
data = open(path, 'rb').read()
print('encrypted   ' + data.hex()[:32], '…', data.hex()[-16:], '(%d bytes)' % len(data))
print('readable    ' + ('yes' if b'TRAINING' in data.upper() else 'no: the title of the report is not in the file'))
print()
for i in range(0, 80, 16):
    row = data[i:i + 16]
    print('%04d  %s  %s' % (i, row.hex(' '), ''.join(chr(b) if 32 <= b < 127 else '.' for b in row)))"
}

flip() {
  _label 'ONE BIT OF THE STORED REPORT IS FLIPPED'
  _stma exec -T app python -c "
import glob, os
path = max(glob.glob('/app/storage/*'), key=os.path.getmtime)
data = bytearray(open(path, 'rb').read())
before = data[400]; data[400] ^= 1
open(path, 'wb').write(data)
print('%s: byte 400 was %02x, is now %02x' % (os.path.basename(path), before, data[400]))
print('Run flip again to turn it back.')"
}

agekeys() {
  if [ -z "$1" ]; then echo "Whose keys? For example: agekeys EV1042" >&2; return 1; fi
  _label "KEYS OF $1 ARE MADE 91 DAYS OLD"
  _sql -v name="$1" <<'SQL'
UPDATE public_keys SET created_at = created_at - interval '91 days'
WHERE user_id = (SELECT id FROM users WHERE username = :'name');
SQL
  keys | grep -E "client|---|$1"
}
echo "STMA demo helpers loaded: live, keys, stored, flip, agekeys"
