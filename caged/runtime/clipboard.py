"""xclip stand-in: paste images from the host's clipboard into Claude Code.

Claude Code on Linux reads a pasted image (Ctrl+V) with exactly two calls:

  xclip -selection clipboard -o -t TARGETS      which MIME types are there
  xclip -selection clipboard -o -t image/png    the bytes of one of them

The container has no display, so the entrypoint installs this as
/usr/local/bin/xclip while the host bridge is on, and both calls are
answered by the host over `ssh caged-host` (docs/host-bridge.md §4.2).
clipboard_host.sh is piped to the host's sh, so the host installs nothing.

Only reading the clipboard selection is served. Writing fails on purpose:
copying out of Claude Code goes through the terminal (OSC 52) instead.
"""
from pathlib import Path
import subprocess
import sys

HOST_SCRIPT = Path(__file__).with_name('clipboard_host.sh')
SSH = ['ssh', '-T', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=5', 'caged-host']


class Usage(Exception):
    pass


def parse(argv):
    """Return (selection, output, target) from xclip-style arguments."""
    selection, output, target = 'primary', False, None
    arguments = iter(argv)
    for argument in arguments:
        if argument in ('-o', '-out'):
            output = True
        elif argument in ('-i', '-in'):
            output = False
        elif argument in ('-selection', '-sel', '-t', '-target'):
            try:
                value = next(arguments)
            except StopIteration:
                raise Usage(f'{argument} needs a value') from None
            if argument.startswith('-s'):
                selection = value
            else:
                target = value
        else:
            raise Usage(f'unsupported argument {argument}')
    # xclip accepts any prefix of the selection name.
    selection = next((name for name in ('primary', 'secondary', 'clipboard') if name.startswith(selection)), selection)
    return selection, output, target


def host_command(target):
    if target == 'TARGETS':
        return ['targets']
    return ['read', target or 'text/plain']


def main(argv, stdout=None, run=subprocess.run):
    try:
        selection, output, target = parse(argv)
    except Usage as error:
        print(f'xclip (caged clipboard stand-in): {error}', file=sys.stderr)
        return 1
    if selection != 'clipboard' or not output:
        print('xclip (caged clipboard stand-in): only reading the clipboard selection (-selection clipboard -o) '
              'is supported; copying out goes through the terminal', file=sys.stderr)
        return 1
    stdout = stdout or sys.stdout.buffer
    try:
        result = run([*SSH, 'sh', '-s', '--', *host_command(target)],
                     input=HOST_SCRIPT.read_bytes(), stdout=subprocess.PIPE, timeout=25)
    except (OSError, subprocess.TimeoutExpired) as error:
        print(f'xclip (caged clipboard stand-in): cannot reach the host: {error}', file=sys.stderr)
        return 1
    if result.returncode == 0:
        stdout.write(result.stdout)
        stdout.flush()
    return 0 if result.returncode == 0 else 1


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
