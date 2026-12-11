"""Container entry respects role, actual UID/GID and network ownership."""
import copy
import os
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from caged.host import claude, docker as engine, enter, shell
from caged.host.errors import CageError
from caged.host.paths import ROOT, LABEL


class ContainerEntry(unittest.TestCase):
    def setUp(self):
        self.gateway = {'Id': 'network-id', 'State': {'Running': True},
                        'Config': {'Labels': {LABEL: str(ROOT)}}}
        self.client = {'Id': 'client-id', 'State': {'Running': True},
                       'Config': {'Labels': {LABEL: str(ROOT)}, 'Env': ['PUID=2101', 'PGID=3101']},
                       'HostConfig': {'NetworkMode': 'container:network-id'}}
        self.resolver = patch.object(shell, 'resolve', return_value=SimpleNamespace(instance='fixture'))
        self.resolver.start()
        self.addCleanup(self.resolver.stop)

    def test_login_shell_uses_the_running_app_identity_and_allocates_a_terminal(self):
        with patch.object(engine, 'inspect', side_effect=[self.client, self.gateway]) as inspect, \
                patch.dict(os.environ, {}, clear=True):
            result = shell.command([], tty=True)
        self.assertEqual([call.args[0] for call in inspect.call_args_list], ['fixture-claude', 'fixture-network'])
        self.assertEqual(result, ['docker', 'exec', '-i', '-t', '--user', '2101:3101', 'client-id', *enter.login_shell()])

    def test_a_terminal_carries_the_host_terminal_description(self):
        host = {'TERM': 'xterm-256color', 'COLORTERM': 'truecolor', 'TERM_PROGRAM': 'iTerm.app',
                'TERM_PROGRAM_VERSION': '', 'LANG': 'C'}
        with patch.object(engine, 'inspect', side_effect=[self.client, self.gateway]), patch.dict(os.environ, host, clear=True):
            result = shell.command([], tty=True)
        self.assertEqual(result[:10], ['docker', 'exec', '-i', '-t', '-e', 'TERM=xterm-256color', '-e', 'COLORTERM=truecolor',
                                       '-e', 'TERM_PROGRAM=iTerm.app'])
        self.assertNotIn('TERM_PROGRAM_VERSION=', ' '.join(result))  # empty values are not forwarded
        self.assertNotIn('LANG=C', result)
        with patch.object(engine, 'inspect', side_effect=[self.client, self.gateway]), patch.dict(os.environ, host, clear=True):
            result = shell.command(['--', 'id'], tty=False)
        self.assertFalse(any(item.startswith('TERM') for item in result))  # no terminal, nothing to describe

    def test_claude_runs_directly_with_shell_set_to_the_login_shell(self):
        self.client['Mounts'] = [{'Type': 'bind', 'Source': '/work', 'Destination': '/work', 'RW': True}]
        with patch.object(engine, 'inspect', side_effect=[self.client, self.gateway]), \
                patch.object(claude, 'resolve', return_value=SimpleNamespace(instance='fixture')):
            result = claude.command(['-p', '$(touch /tmp/should-not-run)'], tty=True, environ={'PWD': '/work'})
        self.assertEqual(result[-3:], ['claude', '-p', '$(touch /tmp/should-not-run)'])
        at = result.index('client-id')
        self.assertEqual(result[at + 1:at + 3], ['sh', '-c'])
        self.assertEqual(result[at + 3], enter.FIND_LOGIN_SHELL + claude.RECORD_PID + 'exec "$@"')
        self.assertEqual(result[at + 4], 'sh')

    def test_browser_role_and_command_arguments_are_forwarded_without_shell_expansion(self):
        arguments = ['printf', '%s', '$(touch /tmp/should-not-run)', '--instance', 'literal-value']
        with patch.object(engine, 'inspect', side_effect=[self.client, self.gateway]) as inspect:
            result = shell.command(['browser', '--', *arguments], tty=False)
        self.assertEqual(inspect.call_args_list[0].args[0], 'fixture-browser')
        self.assertEqual(result[-len(arguments):], arguments)
        self.assertNotIn('-t', result)

    def test_root_entry_sets_the_root_home_only_for_this_exec(self):
        with patch.object(engine, 'inspect', side_effect=[self.client, self.gateway]):
            result = shell.command(['--root', '--', 'id', '-u'], tty=False)
        self.assertIn('0:0', result)
        self.assertIn('HOME=/root', result)
        self.assertIn('USER=root', result)
        self.assertEqual(result[-3:], ['client-id', 'id', '-u'])

    def test_network_uses_its_available_sh_and_does_not_need_app_identity(self):
        with patch.object(engine, 'inspect', return_value=self.gateway) as inspect:
            result = shell.command(['network'], tty=False)
        inspect.assert_called_once_with('fixture-network')
        self.assertIn('0:0', result)
        self.assertEqual(result[-2:], ['network-id', 'sh'])

    def test_an_unmanaged_container_cannot_be_entered(self):
        client = copy.deepcopy(self.client)
        client['Config']['Labels'][LABEL] = '/another-project'
        with patch.object(engine, 'inspect', return_value=client):
            with self.assertRaisesRegex(CageError, 'unmanaged'):
                shell.command([])

    def test_replaced_gateway_cannot_be_used(self):
        self.gateway['Id'] = 'replacement-id'
        with patch.object(engine, 'inspect', side_effect=[self.client, self.gateway]):
            with self.assertRaisesRegex(CageError, 'gateway is unavailable'):
                shell.command([])

    def test_stopped_container_does_not_get_started_as_a_side_effect(self):
        self.client['State']['Running'] = False
        with patch.object(engine, 'inspect', return_value=self.client):
            with self.assertRaisesRegex(CageError, 'not running'):
                shell.command([])


class LoginShell(unittest.TestCase):
    """The shell snippet itself, with getent faked on PATH."""

    def test_login_shell_and_shell_variable(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            (folder / 'getent').write_text(f'#!/bin/sh\necho "alice:x:2101:3101::/home/alice:{folder}/fishy"\n')
            (folder / 'fishy').write_text('#!/bin/sh\necho "fishy $*"\n')
            for name in ('getent', 'fishy'):
                (folder / name).chmod(0o755)
            env = {'PATH': f'{folder}:/usr/bin:/bin'}
            opened = subprocess.run(enter.login_shell(), capture_output=True, text=True, env=env, timeout=10)
            self.assertEqual(opened.stdout, 'fishy -l\n')
            direct = subprocess.run(enter.with_login_shell(['sh', '-c', 'printf "%s|%s" "$SHELL" "$1"', 'x', '$(id)']),
                                    capture_output=True, text=True, env=env, timeout=10)
            self.assertEqual(direct.stdout, f'{folder}/fishy|$(id)')

    def test_falls_back_to_bash_when_the_passwd_shell_is_missing(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            (folder / 'getent').write_text('#!/bin/sh\necho "alice:x:2101:3101::/home/alice:/no/such/zsh"\n')
            (folder / 'getent').chmod(0o755)
            env = {'PATH': f'{folder}:/usr/bin:/bin'}
            result = subprocess.run(enter.with_login_shell(['sh', '-c', 'printf %s "$SHELL"']),
                                    capture_output=True, text=True, env=env, timeout=10)
            self.assertIn(result.stdout, ('/usr/bin/bash', '/bin/bash', '/bin/sh'))


if __name__ == '__main__':
    unittest.main(verbosity=2)
