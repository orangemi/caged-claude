"""Validate a managed target and build exec arguments from its actual identity."""
import os
import sys
from . import docker as engine
from .errors import CageError
from .instance import Instance
from .paths import ROOT, LABEL


# docker exec -t sets TERM=xterm and passes nothing else from the caller's
# terminal, so programs inside fall back to basic colors (issue #25). These
# describe the host terminal; ./cage forwards them into the launcher.
TERMINAL_VARIABLES = ('TERM', 'COLORTERM', 'TERM_PROGRAM', 'TERM_PROGRAM_VERSION')

# The account's login shell from the container's own /etc/passwd, so `chsh`
# inside the cage takes effect; bash (or sh) when none is set or executable.
FIND_LOGIN_SHELL = ('shell=$(getent passwd "$(id -u)" 2>/dev/null | cut -d: -f7); '
                    '{ [ -n "$shell" ] && [ -x "$shell" ]; } || shell=$(command -v bash || echo /bin/sh); '
                    'export SHELL="$shell"; ')


def login_shell():
    """Arguments that open the login shell as a login shell."""
    return ['sh', '-c', FIND_LOGIN_SHELL + 'exec "$SHELL" -l', 'sh']


def with_login_shell(arguments):
    """Run arguments directly (no shell expansion), with SHELL set to the login shell."""
    return ['sh', '-c', FIND_LOGIN_SHELL + 'exec "$@"', 'sh', *arguments]


def settings_flags(options):
    """Translate --instance/--app-settings into launcher settings flags."""
    flags = []
    if options.instance is not None:
        flags += ['--instance', options.instance]
    if options.app_settings is not None:
        flags += ['--settings', options.app_settings]
    return flags


def target(instance, role):
    names = Instance(instance)
    name = {'claude': names.claude, 'browser': names.browser, 'network': names.network}[role]
    current = engine.inspect(name)
    if not current or not current['State']['Running']:
        raise CageError(role.capitalize() + ' container is not running. Run ./cage up first.')
    if current['Config'].get('Labels', {}).get(LABEL) != str(ROOT):
        raise CageError('Refusing to enter an unmanaged ' + role.capitalize() + ' container')
    if role != 'network':
        gateway = engine.inspect(names.network)
        if not gateway or not gateway['State']['Running'] or current['HostConfig']['NetworkMode'] != 'container:' + gateway['Id']:
            raise CageError('The gateway is unavailable or was replaced. Run ./cage status to inspect this instance.')
        if gateway['Config'].get('Labels', {}).get(LABEL) != str(ROOT):
            raise CageError('Gateway is not managed by this project')
    return current


def exec_command(current, arguments, *, root=False, tty=None, environ=None):
    env = dict(item.split('=', 1) for item in current['Config'].get('Env', []) if '=' in item)
    result = ['docker', 'exec', '-i']
    use_tty = sys.stdin.isatty() and sys.stdout.isatty() if tty is None else tty
    if use_tty:
        result.append('-t')
        environ = os.environ if environ is None else environ
        result += [item for name in TERMINAL_VARIABLES if environ.get(name)
                   for item in ('-e', f'{name}={environ[name]}')]
    if root:
        result += ['--user', '0:0', '-e', 'HOME=/root', '-e', 'USER=root', '-e', 'LOGNAME=root']
    else:
        if 'PUID' not in env or 'PGID' not in env:
            raise CageError('Application runtime UID/GID is missing')
        result += ['--user', env['PUID'] + ':' + env['PGID']]
    return [*result, current['Id'], *arguments]
