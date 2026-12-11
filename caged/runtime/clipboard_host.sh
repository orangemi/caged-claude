# Host side of clipboard image paste (docs/host-bridge.md §4.2).
#
# The container's xclip stand-in (clipboard.py) pipes this script to
# `ssh caged-host sh -s -- ACTION`, so nothing is installed on the host:
#
#   targets      print the clipboard's MIME types, one per line
#   read TYPE    write the clipboard content of TYPE to stdout
#
# Exit status 1 means "no such content" (or no clipboard at all); the
# reason, if any, goes to stderr. The script itself arrives on stdin, so
# every command that might read stdin gets </dev/null.
set -u
action=${1:-}
type=${2:-}

fail() {
    [ -n "${1:-}" ] && printf 'caged clipboard: %s\n' "$1" >&2
    exit 1
}

platform() {
    if [ -n "${CAGED_CLIPBOARD_PLATFORM:-}" ]; then  # tests only
        printf '%s\n' "$CAGED_CLIPBOARD_PLATFORM"
    elif [ "$(uname -s)" = Darwin ]; then
        echo macos
    elif grep -qi microsoft /proc/sys/kernel/osrelease 2>/dev/null; then
        echo wsl
    else
        echo linux
    fi
}

# ---- macOS: the pasteboard via AppleScript ---------------------------------
macos_targets() {
    info=$(osascript -e 'clipboard info' </dev/null 2>/dev/null) || fail 'osascript cannot read the clipboard'
    case $info in *PNGf*|*TIFF*) echo image/png ;; esac
    case $info in *utf8*|*string*) echo text/plain ;; esac
    return 0
}

macos_read() {
    [ "$type" = image/png ] || fail "only image/png is offered on macOS, not $type"
    folder=$(mktemp -d) || fail 'mktemp failed'
    trap 'rm -rf "$folder"' EXIT
    osascript - "$folder/clip.png" >/dev/null 2>&1 <<'APPLESCRIPT' || fail 'no image on the clipboard'
on run argv
    set target to open for access (POSIX file (item 1 of argv)) with write permission
    try
        set eof target to 0
        write (the clipboard as «class PNGf») to target
        close access target
    on error message
        close access target
        error message
    end try
end run
APPLESCRIPT
    [ -s "$folder/clip.png" ] || fail 'no image on the clipboard'
    cat "$folder/clip.png"
}

# ---- WSL: the Windows clipboard via powershell.exe -------------------------
# The bridge's sshd starts sessions with its own PATH, which lacks the
# Windows directories WSL normally appends, so look in the usual places too.
powershell() {
    found=$(command -v powershell.exe 2>/dev/null)
    if [ -z "$found" ]; then
        for candidate in /mnt/*/Windows/System32/WindowsPowerShell/v1.0/powershell.exe; do
            [ -x "$candidate" ] && found=$candidate && break
        done
    fi
    [ -n "$found" ] || fail 'powershell.exe not found; is WSL interop enabled ([interop] in /etc/wsl.conf)?'
    "$found" -NoProfile -NonInteractive -Sta -Command \
        "Add-Type -AssemblyName System.Windows.Forms; $1" </dev/null 2>/dev/null | tr -d '\r'
}

wsl_targets() {
    powershell 'if ([System.Windows.Forms.Clipboard]::ContainsImage()) { "image/png" }; if ([System.Windows.Forms.Clipboard]::ContainsText()) { "text/plain" }'
}

wsl_read() {
    [ "$type" = image/png ] || fail "only image/png is offered on WSL, not $type"
    folder=$(mktemp -d) || fail 'mktemp failed'
    trap 'rm -rf "$folder"' EXIT
    powershell '$i = [System.Windows.Forms.Clipboard]::GetImage(); if ($null -eq $i) { exit 1 }; $s = New-Object System.IO.MemoryStream; $i.Save($s, [System.Drawing.Imaging.ImageFormat]::Png); [Convert]::ToBase64String($s.ToArray())' \
        > "$folder/clip.b64"
    [ -s "$folder/clip.b64" ] || fail 'no image on the clipboard'
    base64 -d < "$folder/clip.b64" > "$folder/clip.png" 2>/dev/null && [ -s "$folder/clip.png" ] \
        || fail 'the clipboard image could not be decoded'
    cat "$folder/clip.png"
}

# ---- Linux desktop: wl-paste or xclip in the user's graphical session ------
# sshd sessions carry no DISPLAY or WAYLAND_DISPLAY. The bridge records the
# values ./cage up saw (CAGED_DESKTOP_ENV, set by the bridge's sshd_config);
# without them, fall back to the usual locations of a logged-in session.
desktop() {
    if [ -n "${CAGED_DESKTOP_ENV:-}" ] && [ -r "$CAGED_DESKTOP_ENV" ]; then
        . "$CAGED_DESKTOP_ENV"
    fi
    : "${XDG_RUNTIME_DIR:=/run/user/$(id -u)}"
    export XDG_RUNTIME_DIR
    if [ -z "${WAYLAND_DISPLAY:-}" ]; then
        for socket in "$XDG_RUNTIME_DIR"/wayland-*; do
            case $socket in *.lock) continue ;; esac
            [ -S "$socket" ] && WAYLAND_DISPLAY=${socket##*/} && export WAYLAND_DISPLAY && break
        done
    fi
    if [ -z "${DISPLAY:-}" ] && [ -S /tmp/.X11-unix/X0 ]; then
        DISPLAY=:0
        export DISPLAY
    fi
}

linux_targets() {
    desktop
    if [ -n "${WAYLAND_DISPLAY:-}" ] && command -v wl-paste >/dev/null 2>&1 &&
        wl-paste --list-types </dev/null 2>/dev/null; then
        return 0
    fi
    if [ -n "${DISPLAY:-}" ] && command -v xclip >/dev/null 2>&1 &&
        xclip -selection clipboard -o -t TARGETS </dev/null 2>/dev/null; then
        return 0
    fi
    fail 'no graphical session clipboard: install wl-clipboard (Wayland) or xclip (X11) on the host'
}

linux_read() {
    desktop
    if [ -n "${WAYLAND_DISPLAY:-}" ] && command -v wl-paste >/dev/null 2>&1 &&
        wl-paste --type "$type" </dev/null 2>/dev/null; then
        return 0
    fi
    if [ -n "${DISPLAY:-}" ] && command -v xclip >/dev/null 2>&1 &&
        xclip -selection clipboard -o -t "$type" </dev/null 2>/dev/null; then
        return 0
    fi
    fail "no $type on the clipboard"
}

case $action in
    targets|read) ;;
    *) fail "unknown action '$action'; use targets or read TYPE" ;;
esac
[ "$action" = read ] && [ -z "$type" ] && fail 'read needs a MIME type'
system=$(platform)
case $system in
    macos|wsl|linux) "${system}_${action}" ;;
    *) fail "unknown platform '$system'" ;;
esac
