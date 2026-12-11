"""Run Claude in an existing managed container as if it were the host's own `claude`.

A GUI client or script that spawns `claude` expects three things a plain
`docker exec` does not give: the command runs in the caller's directory, sees
the caller's Claude settings in the environment, and stops when the caller
signals it. Lifetime is left to start/stop; this only enters the container.
"""
import os
import signal
import subprocess
import sys
import uuid
from types import SimpleNamespace
from . import docker as engine
from .config import resolve
from .enter import FIND_LOGIN_SHELL, exec_command, settings_flags, target, with_login_shell
from .errors import CageError

# Options ./cage reads itself, only before Claude's own arguments.
CAGE_OPTIONS = ('--instance', '--app-settings')

# Claude Code reads these from whoever starts it. The ./cage script forwards
# the same prefixes into the launcher container; keep the two lists in step.
FORWARDED_PREFIXES = ('CLAUDE_', 'ANTHROPIC_', 'MCP_', 'OTEL_', 'DISABLE_')
# A host path: the cage keeps its own configuration in /home/claude/.claude.
NOT_FORWARDED = frozenset({'CLAUDE_CONFIG_DIR'})
# Extra names to forward, separated by spaces or colons, for a client's own variables.
EXTRA_VARIABLE = 'CAGED_PASS_ENV'

# Where a supervised claude records its PID so a signal can reach it.
PID_DIRECTORY = '/tmp/caged-exec'
# Write the PID, then become claude: exec keeps the PID. Stale files from
# earlier runs are removed after a day.
RECORD_PID = (f'd={PID_DIRECTORY}; mkdir -p -m 700 "$d" && echo $$ > "$d/$1"; '
              'find "$d" -type f -mmin +1440 -delete 2>/dev/null; shift; ')
# Deliver signal $2 to the claude recorded under $1, waiting briefly if it has not started yet.
SIGNAL_RECORDED = (f'f={PID_DIRECTORY}/$1; i=0; '
                   'while [ ! -s "$f" ] && [ $i -lt 20 ]; do sleep 0.1; i=$((i + 1)); done; '
                   'kill -s "$2" "$(cat "$f")"')
FORWARDED_SIGNALS = (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)


def split_options(argv):
    """Leading ./cage options, then Claude's arguments untouched (`--` ends the options)."""
    values = {}
    index = 0
    while index < len(argv):
        item = argv[index]
        if item == '--':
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


def working_directory(current, interactive, environ=None):
    """The caller's directory when the container has it, else None with a warning or an error.

    Running somewhere else would point Claude at another project, so only an
    interactive session falls back to the container's default directory."""
    environ = os.environ if environ is None else environ
    mounted = workspaces(current)
    candidates = [path for path in (environ.get('PWD'), os.getcwd()) if path and os.path.isabs(path)]
    for path in candidates:
        if any(under(path, workspace) for workspace in mounted):
            return path
    message = (f'{candidates[0] if candidates else "This directory"} is not inside a workspace mounted in the cage'
               + (f' ({", ".join(mounted)})' if mounted else ' (none is configured)')
               + '; add it to `workspace` in config/app.yaml')
    if not interactive:
        raise CageError(message + '.')
    print(f'caged: {message}. Claude starts in its default directory.', file=sys.stderr, flush=True)
    return None


def forwarded_variables(environ=None):
    environ = os.environ if environ is None else environ
    names = {name for name in environ if name.startswith(FORWARDED_PREFIXES)} - NOT_FORWARDED
    for name in environ.get(EXTRA_VARIABLE, '').replace(':', ' ').split():
        if name.isidentifier() and name.isascii() and name in environ and name not in NOT_FORWARDED:
            names.add(name)
    return sorted(names)


def build(argv=None, tty=None, environ=None):
    """The docker exec arguments, plus what a signal needs to reach the claude they start
    (None for a terminal, where signals already arrive through the terminal)."""
    options, arguments = split_options(sys.argv[1:] if argv is None else argv)
    args = resolve(['status', *settings_flags(options)])
    current = target(args.instance, 'claude')
    interactive = sys.stdin.isatty() and sys.stdout.isatty() if tty is None else tty
    extra = []
    directory = working_directory(current, interactive, environ)
    if directory:
        extra += ['-w', directory]
    for name in forwarded_variables(environ):
        extra += ['-e', name]  # the value comes from this process, not the command line
    if interactive:
        # SHELL tells Claude Code which shell runs its commands; docker exec sets none.
        command = with_login_shell(['claude', *arguments])
        supervision = None
    else:
        token = uuid.uuid4().hex
        command = ['sh', '-c', FIND_LOGIN_SHELL + RECORD_PID + 'exec "$@"', 'sh', token, 'claude', *arguments]
        supervision = SimpleNamespace(container=current['Id'], token=token)
    result = exec_command(current, command, tty=interactive)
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
    first, so an early signal waits for the PID file instead of killing this process."""
    for signum in FORWARDED_SIGNALS:
        signal.signal(signum, lambda signum, frame: deliver(arguments, supervision, signum))
    child = subprocess.Popen(arguments)
    status = child.wait()
    return 128 - status if status < 0 else status  # a killed docker exec reports like a shell would


def run(argv=None):
    arguments, supervision = build(argv)
    if supervision is None:
        os.execvp(arguments[0], arguments)
    return supervise(arguments, supervision)
