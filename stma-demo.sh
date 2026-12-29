# STMA demo helpers for the server laptop. Load them in a terminal, inside the project folder:
#
#     source stma-demo.sh
#
#   live      connected clients, new keys, messages and reports, refreshed every 2 seconds
#   keys      every client's public keys: old and new, with the time each one was made
#   stored    the newest report as the server stores it
#   flip      change one bit of that stored report; run it again to repair it
#   agekeys   make a user's keys 91 days old, for example: agekeys EV1042
#   openall   open live, keys, stored and flip at once, each in its own window of the default terminal
#
# They only talk to the running containers. No project file is read or changed.
# To show what a command does, type for example: type stored

STMA_ZONE='Asia/Famagusta'
STMA_FILE=$(realpath "${BASH_SOURCE[0]}")

_stma() {
  if [ ! -f .env.docker ]; then echo "Go to the STMA project folder first (the one with compose.yaml)." >&2; return 1; fi
  docker compose --env-file .env.docker "$@"
}
_sql() { _stma exec -T db psql -U stma -d stma -q -P footer=off "$@"; }
# how many digits fit beside $1 other characters in a line of this window, but not more than $2
_fit() { local n=$((${COLUMNS:-120} - 1 - $1)); echo $((n < 4 ? 4 : n > $2 ? $2 : n)); }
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
               'n = ' || substr(replace(public_key_pem, chr(10), ''), 71, $(_fit 61 40)) || '…' AS value FROM public_keys
        UNION ALL
        SELECT created_at, sender_id, 'message stored',
               left(encode(ciphertext, 'hex'), $(_fit 75 32)) || ' … ' || right(encode(ciphertext, 'hex'), 16) FROM chat_messages
        UNION ALL
        SELECT created_at, sender_id, 'report stored', filename || ' (' || ciphertext_size || ' bytes)' FROM documents
      ) e JOIN users u ON u.id = e.who ORDER BY e.at DESC LIMIT 9")
    frame=$(_label 'CONNECTED CLIENTS'; printf '%s\n\n' "${clients:-nobody is signed in}"
            _label 'LATEST KEYS, MESSAGES AND REPORTS'; printf '%s\n' "$events")
    # draw over the old picture instead of clearing it, so the view never blinks,
    # and cut what does not fit, so the top never scrolls out of a small window
    printf '\e[H\e[?7l%s\n\e[?7h\e[J' "$(printf '%s\n' "$frame" | head -n $((${LINES:-40} - 1)) | sed "s/\$/$(printf '\033')[K/")"
    sleep 2
  done
}

keys() {
  _label 'PUBLIC KEYS OF ALL CLIENTS'
  _sql -c "SET TIME ZONE '$STMA_ZONE'" -c "
    SELECT u.username AS client, k.purpose, 'v' || k.version AS version, to_char(k.created_at, 'DD Mon YYYY HH24:MI:SS') AS created,
           CASE WHEN k.version < max(k.version) OVER (PARTITION BY k.user_id, k.purpose) THEN 'old, replaced'
                WHEN k.created_at + interval '90 days' <= now() THEN 'expired' ELSE 'current' END AS status,
           'n = ' || substr(replace(k.public_key_pem, chr(10), ''), 71, $(_fit 81 32)) || '…' AS public_key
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
import glob, os, sys
files = glob.glob('/app/storage/*')
if not files: sys.exit('No report is stored yet.')
path = max(files, key=os.path.getmtime)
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
import glob, os, sys
files = glob.glob('/app/storage/*')
if not files: sys.exit('No report is stored yet.')
path = max(files, key=os.path.getmtime)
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

# The default terminal: $TERMINAL if it is set, then the desktop's own setting, then whatever is installed.
_terminal() {
  local chosen name
  case $XDG_CURRENT_DESKTOP in
    *KDE*) chosen=$(kreadconfig6 --file kdeglobals --group General --key TerminalApplication --default konsole) ;;
    *) chosen=$(gsettings get org.gnome.desktop.default-applications.terminal exec) ;;
  esac 2>/dev/null
  chosen=${chosen//\'/}
  for name in "${TERMINAL%% *}" "${chosen%% *}" xdg-terminal-exec x-terminal-emulator konsole gnome-terminal kgx ptyxis \
              xfce4-terminal mate-terminal kitty alacritty foot xterm; do
    if [ -n "$name" ] && command -v "$name" >/dev/null; then echo "$name"; return; fi
  done
  echo "No terminal program found. Name yours first, for example: TERMINAL=konsole" >&2; return 1
}

# KDE can open new windows exactly on top of each other, so this asks its window manager to put
# the four side by side: live and keys above, stored and flip below.
_side_by_side() {
  local script
  script=$(mktemp --suffix=.js) || return
  cat > "$script" <<'JS'
const corner = {live: [0, 0], keys: [1, 0], stored: [0, 1], flip: [1, 1]};
function place(w) {
  const name = (/^STMA (\w+)/.exec(w.caption) || [])[1];
  if (!corner[name]) return;
  const area = workspace.clientArea(KWin.PlacementArea, w), width = area.width / 2, height = area.height / 2;
  w.setMaximize(false, false);
  w.frameGeometry = {x: area.x + corner[name][0] * width, y: area.y + corner[name][1] * height, width: width, height: height};
  delete corner[name];
  if (!Object.keys(corner).length) callDBus("org.kde.KWin", "/Scripting", "org.kde.kwin.Scripting", "unloadScript", "stma-demo");
}
workspace.windowAdded.connect(w => { place(w); w.captionChanged.connect(() => place(w)); });
JS
  qdbus6 org.kde.KWin /Scripting unloadScript stma-demo
  qdbus6 org.kde.KWin "/Scripting/Script$(qdbus6 org.kde.KWin /Scripting loadScript "$script" stma-demo)" run
  rm -f "$script"
}

openall() {
  local terminal before name
  _stma ps -q >/dev/null || return
  terminal=$(_terminal) || return
  case $XDG_CURRENT_DESKTOP in *KDE*) _side_by_side >/dev/null 2>&1 ;; esac
  case ${terminal##*/} in  # what this terminal wants in front of a command
    gnome-terminal|kgx|ptyxis) before=-- ;;
    xfce4-terminal|mate-terminal|terminator) before=-x ;;
    xdg-terminal-exec) before= ;;
    *) before=-e ;;
  esac
  for name in live keys stored flip; do
    # each window starts a shell that loads this file and then runs its command
    setsid -f "$terminal" $before env -C "$PWD" STMA_WINDOW=$name bash --rcfile "$STMA_FILE" >/dev/null 2>&1
  done
  echo "live, keys, stored and flip are opening in $terminal. This window stays free for agekeys."
}

# One of the windows that openall opens. Ctrl+C ends its command and leaves a normal prompt.
_window() {
  unset STMA_WINDOW
  printf '\e]0;STMA %s\a\e]30;STMA %s\a' "$1" "$1"  # the window title; the second one is for Konsole
  sleep 1  # by then the window has its final size, and the tables use all of it
  # flip changes the report, so it never runs by itself
  if [ "$1" = flip ]; then read -rp 'Press Enter to run flip (it changes one bit of the newest report). ' || return; fi
  while :; do
    [ "$1" = flip ] || clear
    "$1"
    # a second Enter right after the first would undo the flip, so it is ignored for a moment
    if [ "$1" = flip ]; then while read -rt 1; do :; done; fi
    echo; read -rp "Press Enter to run $1 again. " || return
  done
}

if [ -n "$STMA_WINDOW" ]; then
  _window "$STMA_WINDOW"
else
  echo "STMA demo helpers loaded: live, keys, stored, flip, agekeys, openall"
fi
