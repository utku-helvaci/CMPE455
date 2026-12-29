# STMA demo helpers for a server laptop with Windows: the counterpart of stma-demo.sh.
# Double-click stma-demo.bat to open a window with these commands.
#
#   live      connected clients, new keys, messages and reports, refreshed every 2 seconds
#   keys      every client's public keys: old and new, with the time each one was made
#   stored    the newest report as the server stores it
#   flip      change one bit of that stored report; run it again to repair it
#   agekeys   make a user's keys 91 days old, for example: agekeys EV1042
#   openall   open live, keys, stored and flip at once, each in its own window of the default terminal
#
# They only talk to the running containers. No project file is read or changed.
# To show what a command does, type for example: type function:stored
# If a window stands still after a click into it, press Esc: the click paused it.

param([string]$Window)

$StmaFile = $PSCommandPath
Set-Location -LiteralPath $PSScriptRoot
# Docker prints UTF-8. Windows PowerShell 5.1 would show Turkish letters wrongly without this.
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$StmaZone = "Asia/Famagusta"

function Invoke-Stma {
    docker compose --env-file .env.docker @args
}

# Windows PowerShell 5.1 loses double quotes and empty arguments on the way to docker,
# so the SQL and Python texts below use neither.
function Invoke-StmaSql {
    Invoke-Stma exec -T db psql -U stma -d stma -q -P footer=off @args
}

# How many digits fit beside $Other characters in a line of this window, but not more than $Most.
function Get-StmaFit([int]$Other, [int]$Most) {
    [Math]::Max(4, [Math]::Min($Most, [Console]::BufferWidth - 1 - $Other))
}

function Write-StmaLabel([string]$Text) {
    # "GTB Standard Time" is the Windows name for the time zone of Cyprus
    $time = [TimeZoneInfo]::ConvertTimeBySystemTimeZoneId([DateTime]::UtcNow, "GTB Standard Time").ToString("HH:mm:ss")
    Write-Host " SERVER " -ForegroundColor White -BackgroundColor DarkGreen -NoNewline
    Write-Host " $Text " -ForegroundColor Black -BackgroundColor Yellow -NoNewline
    Write-Host (" $time".PadRight([Math]::Max(9, [Console]::BufferWidth - $Text.Length - 11))) -ForegroundColor DarkGray
}

# Lines of the live view, cut at the edges of the window. Spaces fill each one up, so that
# nothing of the old picture stays behind it.
function Write-StmaLines([string[]]$Lines) {
    $width = [Console]::BufferWidth - 1
    foreach ($line in $Lines) {
        if ([Console]::CursorTop + 1 -ge [Console]::WindowHeight) { return }
        Write-Host ($line.PadRight($width).Substring(0, $width))
    }
}

function live {
    # Docker Desktop has a clock of its own, so "the last 12 seconds" is counted on that clock
    $serverTime = Invoke-StmaSql -At -c "SELECT extract(epoch FROM now())::bigint"
    if ($LASTEXITCODE -ne 0) { return }
    $watch = [System.Diagnostics.Stopwatch]::StartNew()
    Clear-Host
    while ($true) {
        # the pages ask for news every 3 to 5 seconds, so the app's own log shows who is connected
        $since = [long]$serverTime + [long]$watch.Elapsed.TotalSeconds - 12
        $addresses = foreach ($line in Invoke-Stma logs --since $since --no-log-prefix app) {
            if ($line -match '\s([0-9a-f.:]+):\d+ - "GET /api') { "'$($Matches[1])'" }
        }
        $clients = "nobody is signed in"
        if ($addresses) {
            # signing out deletes the session, and an open session ends 12 hours after its sign-in,
            # so the end of the session leads to the sign-in in the request log and to its address
            $found = Invoke-StmaSql -At -c @"
SELECT DISTINCT l.client_ip || '  ' || u.username || ' (' || u.role || ')'
FROM login_sessions s JOIN users u ON u.id = s.user_id JOIN request_logs l ON l.username = u.username
WHERE l.client_ip IN ($(($addresses | Sort-Object -Unique) -join ","))
  AND l.path = '/api/auth/login' AND l.status_code = 200 AND s.expires_at > now()
  AND l.created_at BETWEEN s.expires_at - interval '12 hours' AND s.expires_at - interval '12 hours' + interval '10 seconds'
ORDER BY 1
"@
            if ($found) { $clients = $found }
        }
        $events = Invoke-StmaSql -c "SET TIME ZONE '$StmaZone'" -c @"
SELECT to_char(e.at, 'DD Mon HH24:MI:SS') AS time, u.username AS client, e.what AS step, e.value
FROM (
  SELECT created_at AS at, user_id AS who, 'new ' || purpose || ' key v' || version AS what,
         'n = ' || substr(replace(public_key_pem, chr(10), ''), 71, $(Get-StmaFit 63 40)) || '...' AS value FROM public_keys
  UNION ALL
  SELECT created_at, sender_id, 'message stored',
         left(encode(ciphertext, 'hex'), $(Get-StmaFit 77 32)) || ' ... ' || right(encode(ciphertext, 'hex'), 16) FROM chat_messages
  UNION ALL
  SELECT created_at, sender_id, 'report stored', filename || ' (' || ciphertext_size || ' bytes)' FROM documents
) e JOIN users u ON u.id = e.who ORDER BY e.at DESC LIMIT 9
"@
        if ($LASTEXITCODE -ne 0) { return }

        # draw over the old picture instead of clearing it, so the view never blinks
        [Console]::SetCursorPosition(0, 0)
        Write-StmaLabel "CONNECTED CLIENTS"
        Write-StmaLines $clients
        Write-StmaLines ""
        Write-StmaLabel "LATEST KEYS, MESSAGES AND REPORTS"
        Write-StmaLines $events
        while ([Console]::CursorTop -lt [Console]::WindowHeight - 1) { Write-StmaLines "" }
        Start-Sleep -Seconds 2
    }
}

function keys {
    Write-StmaLabel "PUBLIC KEYS OF ALL CLIENTS"
    Invoke-StmaSql -c "SET TIME ZONE '$StmaZone'" -c @"
SELECT u.username AS client, k.purpose, 'v' || k.version AS version, to_char(k.created_at, 'DD Mon YYYY HH24:MI:SS') AS created,
       CASE WHEN k.version < max(k.version) OVER (PARTITION BY k.user_id, k.purpose) THEN 'old, replaced'
            WHEN k.created_at + interval '90 days' <= now() THEN 'expired' ELSE 'current' END AS status,
       'n = ' || substr(replace(k.public_key_pem, chr(10), ''), 71, $(Get-StmaFit 83 32)) || '...' AS public_key
FROM public_keys k JOIN users u ON u.id = k.user_id ORDER BY u.username, k.purpose DESC, k.version
"@
}

function stored {
    Write-StmaLabel "STORED REPORT"
    Invoke-StmaSql -At -c "SET TIME ZONE '$StmaZone'" -c @"
SELECT 'name        ' || d.filename || ', sent by ' || u.username || ' at ' || to_char(d.created_at, 'HH24:MI:SS')
    || chr(10) || 'saved as    /app/storage/' || d.storage_name
    || chr(10) || 'IV          ' || encode(d.iv, 'hex')
    || chr(10) || 'locked key  ' || left(encode(d.wrapped_des_key, 'hex'), 32) || ' ... ' || right(encode(d.wrapped_des_key, 'hex'), 16)
FROM documents d JOIN users u ON u.id = d.sender_id ORDER BY d.created_at DESC LIMIT 1
"@
    Invoke-Stma exec -T app python -c @'
import glob, os, sys
files = glob.glob('/app/storage/*')
if not files:
    sys.exit('No report is stored yet.')
path = max(files, key=os.path.getmtime)
data = open(path, 'rb').read()
print('encrypted   ' + data.hex()[:32], '...', data.hex()[-16:], '(%d bytes)' % len(data))
print('readable    ' + ('yes' if b'TRAINING' in data.upper() else 'no: the title of the report is not in the file'))
print()
for i in range(0, 80, 16):
    row = data[i:i + 16]
    print('%04d  %s  %s' % (i, row.hex(' '), ''.join(chr(b) if 32 <= b < 127 else '.' for b in row)))
'@
}

function flip {
    Write-StmaLabel "ONE BIT OF THE STORED REPORT IS FLIPPED"
    Invoke-Stma exec -T app python -c @'
import glob, os, sys
files = glob.glob('/app/storage/*')
if not files:
    sys.exit('No report is stored yet.')
path = max(files, key=os.path.getmtime)
data = bytearray(open(path, 'rb').read())
before = data[400]; data[400] ^= 1
open(path, 'wb').write(data)
print('%s: byte 400 was %02x, is now %02x' % (os.path.basename(path), before, data[400]))
print('Run flip again to turn it back.')
'@
}

function agekeys([string]$SchoolId) {
    # the same characters that STMA allows in a School ID
    if ($SchoolId -notmatch '^[A-Za-z0-9_.-]+$') {
        Write-Host "Whose keys? For example: agekeys EV1042"
        return
    }
    Write-StmaLabel "KEYS OF $SchoolId ARE MADE 91 DAYS OLD"
    Invoke-StmaSql -c "UPDATE public_keys SET created_at = created_at - interval '91 days' WHERE user_id = (SELECT id FROM users WHERE username = '$SchoolId')"
    # show the table head and this user only; 6> hides the label that keys prints itself
    $shown = "^ +(client|$([regex]::Escape($SchoolId))) |^-"
    keys 6>$null | Where-Object { $_ -cmatch $shown }
}

# Windows opens every new console window in the default terminal that is chosen in its settings:
# Windows Terminal or the older console window. Each window loads this file and runs its command.
function openall {
    Invoke-Stma ps -q | Out-Null
    if ($LASTEXITCODE -ne 0) { return }
    foreach ($name in "live", "keys", "stored", "flip") {
        Start-Process powershell.exe -ArgumentList "-NoLogo -NoProfile -NoExit -ExecutionPolicy Bypass -File `"$StmaFile`" $name"
    }
    Write-Host "live, keys, stored and flip are opening. This window stays free for agekeys."
}

# One of the windows that openall opens. Ctrl+C ends its command and leaves a normal prompt.
function Show-StmaWindow([string]$Name) {
    $Host.UI.RawUI.WindowTitle = "STMA $Name"
    # flip changes the report, so it never runs by itself
    if ($Name -eq "flip") { $null = Read-Host "Press Enter to run flip (it changes one bit of the newest report)" }
    while ($true) {
        if ($Name -ne "flip") { Clear-Host }
        & $Name | Out-Host
        # a second Enter right after the first would undo the flip, so it is ignored for a moment
        if ($Name -eq "flip") {
            Start-Sleep -Seconds 1
            while ([Console]::KeyAvailable) { $null = [Console]::ReadKey($true) }
        }
        Write-Host ""
        $null = Read-Host "Press Enter to run $Name again"
    }
}

if (-not (Test-Path .env.docker)) {
    Write-Host "There is no .env.docker here. Keep this file in the STMA project folder, and start the"
    Write-Host "server once with deploy\start.bat. Then open this window again."
} elseif ($Window) {
    Show-StmaWindow $Window
} else {
    Write-Host "STMA demo helpers loaded: live, keys, stored, flip, agekeys, openall"
}
