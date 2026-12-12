# Runs on the host, read from stdin by `ssh host sh -s -- URL [FLAGS...]`
# (bin/open-host-chrome): open the Playwright extension's connect page in the
# user's own Chrome. Nothing is installed on the host for this.
set -eu
url=$1
shift
if [ "$(uname -s)" = Darwin ]; then
    # -n starts Chrome again even when it runs: the new process hands its
    # arguments, the profile included, to the running one. Without -n, --args
    # is dropped when Chrome is already open and the page lands in whichever
    # profile was used last.
    open -na "Google Chrome" --args "$@" "$url"
elif grep -qi microsoft /proc/version 2>/dev/null; then
    # WSL: the user's Chrome is the Windows one. Start it from its own drive,
    # or Windows programs complain about the WSL directory as a UNC path.
    for chrome in "/mnt/c/Program Files/Google/Chrome/Application/chrome.exe" \
                  "/mnt/c/Program Files (x86)/Google/Chrome/Application/chrome.exe"; do
        [ -f "$chrome" ] && break
    done
    [ -f "$chrome" ] || { echo "Chrome not found under C:\\Program Files" >&2; exit 1; }
    cd /mnt/c
    "$chrome" "$@" "$url" >/dev/null 2>&1 &
else
    # Linux desktop: an sshd session has no DISPLAY; the host bridge records the
    # desktop session ./cage up ran in (CAGED_DESKTOP_ENV, docs/host-bridge.md).
    if [ -n "${CAGED_DESKTOP_ENV:-}" ] && [ -r "$CAGED_DESKTOP_ENV" ]; then
        . "$CAGED_DESKTOP_ENV"
    fi
    for chrome in google-chrome google-chrome-stable chromium chromium-browser; do
        command -v "$chrome" >/dev/null 2>&1 && break
    done
    command -v "$chrome" >/dev/null 2>&1 || { echo "Chrome not found on the host" >&2; exit 1; }
    nohup "$chrome" "$@" "$url" >/dev/null 2>&1 &
fi
