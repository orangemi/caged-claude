"""Run Claude in an existing managed container as if it were the host's own `claude`.

A GUI client or script that spawns `claude` expects three things a plain
`docker exec` does not give: the command runs in the caller's directory, sees
the caller's Claude settings in the environment, and stops when the caller
signals it. A terminal says nothing about who the caller is (clients also run
claude in a pseudo-terminal), so these hold with or without one; the terminal
only decides whether docker exec allocates a TTY. Lifetime is left to
start/stop; this only enters the container.
"""
import os
import signal
import subprocess
import sys
import uuid
from types import SimpleNamespace
from . import docker as engine
from .config import resolve
from .enter import FIND_LOGIN_SHELL, exec_command, settings_flags, target
from .errors import CageError
from .paths import ROOT

# Options ./cage reads itself, only before Claude's own arguments.
CAGE_OPTIONS = ('--instance', '--app-settings')

# Claude Code reads these from whoever starts it. The ./cage script forwards
# the same prefixes into the launcher container; keep the two lists in step.
FORWARDED_PREFIXES = ('CLAUDE_', 'ANTHROPIC_', 'MCP_', 'OTEL_', 'DISABLE_')
# Never forwarded, even when listed in CAGED_PASS_ENV: CLAUDE_CONFIG_DIR is a host
# path (the cage keeps its configuration in /home/claude/.claude), and the rest
# describe the host or steer the launcher, and would break the container or it.
# The ./cage script skips the same names; keep the two lists in step.
NOT_FORWARDED = frozenset({'CLAUDE_CONFIG_DIR', 'HOME', 'PATH', 'USER', 'LOGNAME', 'SHELL', 'PWD', 'OLDPWD',
                           'HOSTNAME', 'TERM', 'TMPDIR'})
NOT_FORWARDED_PREFIXES = ('LD_', 'PYTHON', 'DOCKER_', 'CAGED_')
# Extra names to forward, separated by spaces or colons, for a client's own variables.
EXTRA_VARIABLE = 'CAGED_PASS_ENV'

# Where a supervised claude records its PID so a signal can reach it.
PID_DIRECTORY = '/tmp/caged-exec'
# Write the PID, then become claude: exec keeps the PID. Stale files from
# earlier runs are removed after a day.
RECORD_PID = (f'd={PID_DIRECTORY}; mkdir -p -m 700 "$d" && echo $$ > "$d/$1"; '
              'find "$d" -type f -mmin +1440 -delete 2>/dev/null; shift; ')
# Deliver signal $2 to the claude recorded under $1, waiting up to 10 seconds for a
# slow start: a signal that finds no PID is lost and leaves claude running.
SIGNAL_WAIT_TENTHS = 100
SIGNAL_RECORDED = (f'f={PID_DIRECTORY}/$1; i=0; '
                   f'while [ ! -s "$f" ] && [ $i -lt {SIGNAL_WAIT_TENTHS} ]; do sleep 0.1; i=$((i + 1)); done; '
                   '[ -s "$f" ] && kill -s "$2" "$(cat "$f")"')
FORWARDED_SIGNALS = (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)


def split_options(argv):
    """Leading ./cage options, then Claude's arguments untouched. A `--` right after
    ./cage options ends them; any other `--`, a leading one included, is Claude's."""
    values = {}
    index = 0
    while index < len(argv):
        item = argv[index]
        if item == '--' and values:
            index += 1
            break
        name, equals, value = item.partition('=')
        if name not in CAGE_OPTIONS:
            break
        if not equals:
            if index + 1 >= len(argv):
                raise CageError(f'{name} needs a value')
            index += 1
            value = argv[index]
        values[name] = value
        index += 1
    options = SimpleNamespace(instance=values.get('--instance'), app_settings=values.get('--app-settings'))
    return options, argv[index:]


def under(path, directory):
    return path == directory or path.startswith(directory.rstrip('/') + '/')


def workspaces(current):
    """Workspaces are bind mounts at the same path on the host and in the container."""
    return [mount['Destination'] for mount in current.get('Mounts', [])
            if mount.get('Type') == 'bind' and mount.get('RW') and mount.get('Source') == mount.get('Destination')]


def working_directory(current, environ=None, client_dir=None, tty=False):
    """The caller's directory when the container has it; None (the container's default
    directory) when called from this project, where `./cage claude` is run by hand.

    Anywhere else goes to claude.client_dir when it is set: clients run their
    health checks from the system temp directory, and a client on Windows runs
    from Windows folders (through bin/claude.exe). Without it, it is refused,
    terminal or not: Claude would otherwise work on another project than the
    caller's. Workspace paths are stored resolved, so a caller's path through a
    symlink is also tried resolved."""
    environ = os.environ if environ is None else environ
    mounted = workspaces(current)
    candidates = []
    for path in (environ.get('PWD'), os.getcwd()):
        if path and os.path.isabs(path):
            candidates += [path, os.path.realpath(path)]
    for path in candidates:
        if any(under(path, workspace) for workspace in mounted):
            return path
    if any(under(path, str(ROOT)) for path in candidates):
        return None
    shown = candidates[0] if candidates else 'This directory'
    if client_dir:
        if not any(under(client_dir, workspace) for workspace in mounted):
            raise CageError(f'claude.client_dir {client_dir} is not inside a workspace mounted in the cage'
                            + (f' ({", ".join(mounted)})' if mounted else ' (none is configured)')
                            + '; run ./cage up again after changing workspace.')
        if tty:
            print(f'{shown} is not inside a workspace; starting in {client_dir} (claude.client_dir).', file=sys.stderr)
        return client_dir
    raise CageError(f'{shown} is not inside a workspace mounted in the cage'
                    + (f' ({", ".join(mounted)})' if mounted else ' (none is configured)')
                    + f'. Run claude from inside one, or from {ROOT} to start in its default directory'
                    + ', or set claude.client_dir for clients that start it elsewhere.')


def forwarded_variables(environ=None):
    environ = os.environ if environ is None else environ
    names = {name for name in environ if name.startswith(FORWARDED_PREFIXES)}
    names.update(name for name in environ.get(EXTRA_VARIABLE, '').replace(':', ' ').split()
                 if name.isidentifier() and name.isascii() and name in environ)
    return sorted(name for name in names
                  if name not in NOT_FORWARDED and not name.startswith(NOT_FORWARDED_PREFIXES))


def build(argv=None, tty=None, environ=None):
    """The docker exec arguments, plus what a signal needs to reach the claude they start."""
    options, arguments = split_options(sys.argv[1:] if argv is None else argv)
    args = resolve(['status', *settings_flags(options)])
    current = target(args.instance, 'claude')
    use_tty = sys.stdin.isatty() and sys.stdout.isatty() if tty is None else tty
    extra = []
    directory = working_directory(current, environ, getattr(args, 'claude_client_dir', None), use_tty)
    if directory:
        extra += ['-w', directory]
    for name in forwarded_variables(environ):
        extra += ['-e', name]  # the value comes from this process, not the command line
    # SHELL tells Claude Code which shell runs its commands; docker exec sets none.
    token = uuid.uuid4().hex
    command = ['sh', '-c', FIND_LOGIN_SHELL + RECORD_PID + 'exec "$@"', 'sh', token, 'claude', *arguments]
    supervision = SimpleNamespace(container=current['Id'], token=token)
    result = exec_command(current, command, tty=use_tty)
    at = result.index(current['Id'])
    return result[:at] + extra + result[at:], supervision


def command(argv=None, tty=None, environ=None):
    return build(argv, tty, environ)[0]


def deliver(arguments, supervision, signum):
    """Signal the claude inside the container: docker exec does not forward signals."""
    user = arguments[arguments.index('--user') + 1]
    name = signal.Signals(signum).name.removeprefix('SIG')
    engine.docker('exec', '--user', user, supervision.container, 'sh', '-c', SIGNAL_RECORDED,
                  'sh', supervision.token, name, check=False)


def supervise(arguments, supervision):
    """Run docker exec as a child and pass on the signals it would drop. Handlers come
    first, so an early signal waits for the PID file instead of killing this process.
    In a terminal, keys like Ctrl+C reach claude as input through docker exec's raw
    TTY, not as signals, so only signals sent to this process are forwarded."""
    for signum in FORWARDED_SIGNALS:
        signal.signal(signum, lambda signum, frame: deliver(arguments, supervision, signum))
    child = subprocess.Popen(arguments)
    status = child.wait()
    return 128 - status if status < 0 else status  # a killed docker exec reports like a shell would


def run(argv=None):
    return supervise(*build(argv))
