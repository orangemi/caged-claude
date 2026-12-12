"""`./cage claude` behaves like the host's own claude for clients that spawn it."""
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from caged.host import claude, docker as engine, enter
from caged.host.errors import CageError
from caged.host.paths import ROOT, LABEL


def mount(source, destination=None, rw=True, kind='bind'):
    return {'Type': kind, 'Source': source, 'Destination': destination or source, 'RW': rw}


class Build(unittest.TestCase):
    def setUp(self):
        self.gateway = {'Id': 'network-id', 'State': {'Running': True}, 'Config': {'Labels': {LABEL: str(ROOT)}}}
        self.client = {'Id': 'client-id', 'State': {'Running': True},
                       'Config': {'Labels': {LABEL: str(ROOT)}, 'Env': ['PUID=2101', 'PGID=3101']},
                       'HostConfig': {'NetworkMode': 'container:network-id'},
                       'Mounts': [mount('/work/projects'), mount('/state/claude', '/home/claude/.claude'),
                                  mount('/work/readonly', rw=False), mount('/vol', '/vol', kind='volume')]}
        resolver = patch.object(claude, 'resolve', return_value=SimpleNamespace(instance='fixture'))
        resolver.start()
        self.addCleanup(resolver.stop)

    def build(self, argv, tty=False, environ=None):
        environ = {'PWD': '/work/projects/app'} if environ is None else environ
        with patch.object(engine, 'inspect', side_effect=[self.client, self.gateway]):
            return claude.build(argv, tty=tty, environ=environ)

    def test_a_client_gets_its_directory_and_a_signalable_claude(self):
        arguments, supervision = self.build(['--print', '--input-format', 'stream-json'])
        self.assertEqual(arguments[:3], ['docker', 'exec', '-i'])
        self.assertNotIn('-t', arguments)
        self.assertEqual(arguments[arguments.index('-w') + 1], '/work/projects/app')
        self.assertLess(arguments.index('-w'), arguments.index('client-id'))
        self.assertEqual(supervision.container, 'client-id')
        at = arguments.index('client-id')
        self.assertEqual(arguments[at + 1:at + 3], ['sh', '-c'])
        self.assertIn(claude.RECORD_PID, arguments[at + 3])
        self.assertEqual(arguments[at + 4:], ['sh', supervision.token, 'claude', '--print', '--input-format', 'stream-json'])

    def test_a_terminal_session_is_supervised_too(self):
        # Clients also run claude in a pseudo-terminal; it only decides -t.
        arguments, supervision = self.build(['-c'], tty=True)
        self.assertIn('-t', arguments)
        self.assertEqual(supervision.container, 'client-id')
        at = arguments.index('client-id')
        self.assertEqual(arguments[at + 1:at + 3], ['sh', '-c'])
        self.assertTrue(arguments[at + 3].startswith(enter.FIND_LOGIN_SHELL + claude.RECORD_PID))
        self.assertEqual(arguments[at + 4:], ['sh', supervision.token, 'claude', '-c'])

    def test_only_leading_cage_options_are_taken(self):
        options, rest = claude.split_options(['--instance', 'a', '--app-settings=x.yaml', '-p', '--instance', 'b'])
        self.assertEqual((options.instance, options.app_settings), ('a', 'x.yaml'))
        self.assertEqual(rest, ['-p', '--instance', 'b'])
        options, rest = claude.split_options(['--instance', 'a', '--', '--instance', 'b'])
        self.assertEqual(options.instance, 'a')
        self.assertEqual(rest, ['--instance', 'b'])
        # A leading `--` is Claude's, as it would be for the host's claude.
        options, rest = claude.split_options(['--', '-prompt'])
        self.assertIsNone(options.instance)
        self.assertEqual(rest, ['--', '-prompt'])
        options, rest = claude.split_options(['--app', 'abbreviations-are-claude-arguments'])
        self.assertIsNone(options.app_settings)
        self.assertEqual(rest, ['--app', 'abbreviations-are-claude-arguments'])
        with self.assertRaisesRegex(CageError, 'needs a value'):
            claude.split_options(['--instance'])

    def test_a_directory_outside_the_workspaces_is_refused_with_or_without_a_terminal(self):
        for tty in (False, True):
            for pwd in ('/work/projects-other', '/home/claude/.claude', '/work/readonly/app', '/vol', '/'):
                with self.subTest(pwd=pwd, tty=tty), patch.object(claude.os, 'getcwd', return_value=pwd):
                    with self.assertRaisesRegex(CageError, 'not inside a workspace.*/work/projects') as raised:
                        self.build([], tty=tty, environ={'PWD': pwd})
                    # Never advise mounting this project (its config/ and state/) into the cage.
                    self.assertNotIn('add it', str(raised.exception))
                    self.assertIn(str(ROOT), str(raised.exception))

    def use_client_dir(self, folder):
        resolver = patch.object(claude, 'resolve', return_value=SimpleNamespace(instance='fixture', claude_client_dir=folder))
        resolver.start()
        self.addCleanup(resolver.stop)

    def test_a_directory_outside_the_workspaces_goes_to_the_client_dir_when_set(self):
        # A client's health check from the system temp directory, or a Windows folder via WSL.
        self.use_client_dir('/work/projects/clients')
        for pwd in ('/var/folders/xy/T', '/mnt/c/Users/me/AppData/Local/Temp'):
            with self.subTest(pwd=pwd), patch.object(claude.os, 'getcwd', return_value=pwd), \
                    patch('sys.stderr') as stderr:
                arguments, _ = self.build(['--print'], environ={'PWD': pwd})
            self.assertEqual(arguments[arguments.index('-w') + 1], '/work/projects/clients')
            stderr.write.assert_not_called()  # a client's stderr is not for chatter

    def test_the_client_dir_is_announced_in_a_terminal(self):
        self.use_client_dir('/work/projects/clients')
        with patch.object(claude.os, 'getcwd', return_value='/tmp'), patch('builtins.print') as printed:
            arguments, _ = self.build([], tty=True, environ={'PWD': '/tmp'})
        self.assertEqual(arguments[arguments.index('-w') + 1], '/work/projects/clients')
        self.assertIn('claude.client_dir', printed.call_args.args[0])

    def test_workspaces_and_this_project_still_win_over_the_client_dir(self):
        self.use_client_dir('/work/projects/clients')
        with patch.object(claude.os, 'getcwd', return_value='/work/projects/app'):
            arguments, _ = self.build([])
        self.assertEqual(arguments[arguments.index('-w') + 1], '/work/projects/app')
        with patch.object(claude.os, 'getcwd', return_value=str(ROOT)):
            arguments, _ = self.build([], environ={'PWD': str(ROOT)})
        self.assertNotIn('-w', arguments)

    def test_a_client_dir_the_running_cage_does_not_mount_is_refused(self):
        self.use_client_dir('/work/elsewhere')
        with patch.object(claude.os, 'getcwd', return_value='/tmp'), \
                self.assertRaisesRegex(CageError, 'client_dir /work/elsewhere is not inside.*/work/projects'):
            self.build([], environ={'PWD': '/tmp'})

    def test_this_project_starts_claude_in_the_default_directory_quietly(self):
        for tty in (False, True):
            for pwd in (str(ROOT), str(ROOT / 'docs')):
                with self.subTest(pwd=pwd, tty=tty), patch.object(claude.os, 'getcwd', return_value=pwd), \
                        patch('sys.stderr') as stderr:
                    arguments, _ = self.build([], tty=tty, environ={'PWD': pwd})
                self.assertNotIn('-w', arguments)
                stderr.write.assert_not_called()

    def test_a_workspace_reached_through_a_symlink_is_recognised(self):
        with tempfile.TemporaryDirectory() as temporary:
            real = Path(temporary).resolve() / 'real'
            (real / 'app').mkdir(parents=True)
            alias = Path(temporary) / 'alias'
            alias.symlink_to(real)
            self.client['Mounts'] = [mount(str(real))]
            # The launcher's own cwd is the unresolved alias, as with `-w "$PWD"`.
            with patch.object(claude.os, 'getcwd', return_value='/not/a/workspace'):
                arguments, _ = self.build([], environ={'PWD': str(alias / 'app')})
        self.assertEqual(arguments[arguments.index('-w') + 1], str(real / 'app'))

    def test_the_physical_directory_is_used_when_pwd_is_a_host_alias(self):
        with patch.object(claude.os, 'getcwd', return_value='/work/projects/app'):
            arguments, _ = self.build([], environ={'PWD': '/symlinked/app'})
        self.assertEqual(arguments[arguments.index('-w') + 1], '/work/projects/app')

    def test_claude_settings_in_the_environment_are_passed_by_name(self):
        environ = {'PWD': '/work/projects', 'CLAUDE_CODE_USE_BEDROCK': '1', 'ANTHROPIC_MODEL': 'opus',
                   'MCP_TIMEOUT': '9', 'DISABLE_TELEMETRY': '1', 'OTEL_METRICS_EXPORTER': 'none',
                   'CLAUDE_CONFIG_DIR': '/Users/me/.claude', 'HOME': '/Users/me', 'PATH': '/opt/bin',
                   'TMPDIR': '/var/folders/x', 'XOPC_SESSION': 's1', 'LD_PRELOAD': '/x.so', 'PYTHONPATH': '/x',
                   'DOCKER_HOST': 'tcp://x', 'CAGED_CLAUDE_NODE': 'x',
                   'CAGED_PASS_ENV': 'XOPC_SESSION:MISSING bad-name HOME PATH TMPDIR LD_PRELOAD PYTHONPATH '
                                     'DOCKER_HOST CAGED_CLAUDE_NODE CLAUDE_CONFIG_DIR'}
        arguments, _ = self.build([], environ=environ)
        passed = [arguments[i + 1] for i, item in enumerate(arguments) if item == '-e']
        self.assertEqual(passed, ['ANTHROPIC_MODEL', 'CLAUDE_CODE_USE_BEDROCK', 'DISABLE_TELEMETRY', 'MCP_TIMEOUT',
                                  'OTEL_METRICS_EXPORTER', 'XOPC_SESSION'])
        self.assertNotIn('opus', ' '.join(arguments))  # values stay out of the process list

    def test_the_script_forwards_the_same_prefixes_into_the_launcher(self):
        script = (ROOT / 'cage').read_text()
        prefixes = '|'.join(prefix.rstrip('_') for prefix in claude.FORWARDED_PREFIXES)
        self.assertIn(f'(({prefixes})_[A-Za-z0-9_]*)', script)
        self.assertIn('|'.join(sorted(claude.NOT_FORWARDED, key=Script.NAMES.index)) + ') continue', script)
        self.assertIn('|'.join(prefix + '*' for prefix in claude.NOT_FORWARDED_PREFIXES) + ') continue', script)


class Script(unittest.TestCase):
    """./cage claude carries the client's environment into the launcher; other commands do not."""

    # The order the script lists the names it never forwards.
    NAMES = ['CLAUDE_CONFIG_DIR', 'HOME', 'PATH', 'USER', 'LOGNAME', 'SHELL', 'PWD', 'OLDPWD', 'HOSTNAME', 'TERM', 'TMPDIR']

    def run_cage(self, *argv, env=None):
        with tempfile.TemporaryDirectory(prefix='cg') as temporary:
            folder = Path(temporary)
            calls = folder / 'calls'
            (folder / 'docker').write_text(f'#!/bin/sh\ncase $1 in image|info|build) exit 0 ;; esac\n'
                                           f'echo "docker $*" >> {calls}\n')
            (folder / 'docker').chmod(0o755)
            sock = socket.socket(socket.AF_UNIX)
            sock.bind(str(folder / 'd.sock'))
            base = {'PATH': f'{folder}:/usr/bin:/bin', 'HOME': str(folder), 'CAGED_DOCKER_SOCK': str(folder / 'd.sock'),
                    'CAGED_DIALER': '0'}
            subprocess.run(['sh', str(ROOT / 'cage'), *argv], env={**base, **(env or {})}, cwd=folder,
                           capture_output=True, text=True, timeout=20, stdin=subprocess.DEVNULL, check=True)
            sock.close()
            return calls.read_text()

    def test_claude_settings_and_named_extras_reach_the_launcher(self):
        env = {'CLAUDE_CODE_ENTRYPOINT': 'x', 'ANTHROPIC_MODEL': 'opus', 'XOPC_SESSION': 's1', 'OTHER': 'no',
               'CAGED_PASS_ENV': 'XOPC_SESSION:$(touch /tmp/should-not-run)'}
        line = self.run_cage('claude', '-p', 'hi', env=env)
        for name in ('CLAUDE_CODE_ENTRYPOINT', 'ANTHROPIC_MODEL', 'XOPC_SESSION', 'CAGED_PASS_ENV'):
            self.assertIn(f'-e {name} ', line)
        self.assertNotIn('OTHER', line)
        self.assertNotIn('touch', line.split(' sh ')[0])
        self.assertTrue(line.rstrip().endswith('claude -p hi'))
        self.assertNotIn('ANTHROPIC_MODEL', self.run_cage('status', env=env))

    def test_names_that_would_steer_the_launcher_are_not_passed_even_when_listed(self):
        env = {'LD_PRELOAD': '/x.so', 'PYTHONPATH': '/x', 'DOCKER_HOST': 'tcp://x', 'CAGED_NATIVE': '0',
               'CLAUDE_CONFIG_DIR': '/x', 'XOPC_SESSION': 's1',
               'CAGED_PASS_ENV': 'LD_PRELOAD PYTHONPATH DOCKER_HOST CAGED_NATIVE PATH HOME TMPDIR XOPC_SESSION'}
        line = self.run_cage('claude', env=env)
        for name in ('LD_PRELOAD', 'PYTHONPATH', 'DOCKER_HOST', 'CAGED_NATIVE', 'CLAUDE_CONFIG_DIR', 'PATH', 'TMPDIR'):
            self.assertNotIn(f'-e {name} ', line)
        self.assertEqual(line.count('-e HOME '), 1)  # the launcher's own, not a second one
        self.assertIn('-e XOPC_SESSION ', line)



class InstallWindowsShim(unittest.TestCase):
    """./cage install-windows-shim builds claude.exe and points claude.json at bin/claude in WSL."""

    def run_cage(self, *argv, env=None):
        temporary = tempfile.TemporaryDirectory(prefix='cg')
        self.addCleanup(temporary.cleanup)
        folder = Path(temporary.name)
        drive = folder / 'c'
        (drive / 'Users' / 'me').mkdir(parents=True)
        stubs = {
            # Write the "binary" into the /out mount, as go build would.
            'docker': r'''#!/bin/sh
for a; do case $a in *dst=/out) out=${a#*src=}; out=${out%%,dst=/out} ;; esac; done
echo exe > "$out/claude.exe"
''',
            # C:\x is DRIVE/x; Windows names / after the distribution.
            'wslpath': r'''#!/bin/sh
case $1 in
    -u) printf '%s\n' "$2" | sed 's#^C:#DRIVE#; s#\\#/#g' ;;
    -w) if [ "$2" = / ]; then printf '%s\n' '\\wsl.localhost\Debian\'; else printf 'W:%s\n' "$2"; fi ;;
esac
'''.replace('DRIVE', str(drive)),
            'cmd.exe': r'''#!/bin/sh
printf 'C:\\Users\\me\r\n'
''',
        }
        for name, text in stubs.items():
            (folder / name).write_text(text)
            (folder / name).chmod(0o755)
        base = {'PATH': f'{folder}:/usr/bin:/bin', 'HOME': str(folder), 'CAGED_HOST_WSL': '1'}
        result = subprocess.run(['sh', str(ROOT / 'cage'), 'install-windows-shim', *argv], env={**base, **(env or {})},
                                cwd=folder, capture_output=True, text=True, timeout=20, stdin=subprocess.DEVNULL)
        self.addCleanup(lambda: (ROOT / 'state' / '.windows' / 'claude.exe').unlink(missing_ok=True))
        return result, drive

    def test_the_default_folder_gets_the_exe_and_a_config_for_bin_claude(self):
        result, drive = self.run_cage(env={'WSL_DISTRO_NAME': 'Ubuntu "24"'})
        self.assertEqual(result.returncode, 0, result.stderr)
        target = drive / 'Users' / 'me' / '.caged-claude' / 'bin'
        self.assertEqual((target / 'claude.exe').read_text(), 'exe\n')
        config = json.loads((target / 'claude.json').read_text())
        self.assertEqual(config['command'], ['wsl.exe', '-d', 'Ubuntu "24"', '--cd', '{wslcwd}', '-e',
                                             str(ROOT / 'bin' / 'claude')])
        self.assertIn('claude.client_dir', result.stdout)

    def test_without_wsl_distro_name_the_distribution_comes_from_wslpath(self):
        # ssh sessions into WSL do not set WSL_DISTRO_NAME.
        result, drive = self.run_cage('--dir', 'C:\\tools')
        self.assertEqual(result.returncode, 0, result.stderr)
        config = json.loads((drive / 'tools' / 'claude.json').read_text())
        self.assertEqual(config['command'][:3], ['wsl.exe', '-d', 'Debian'])

    def test_folder_instance_and_distribution_can_be_chosen(self):
        result, drive = self.run_cage('--dir', 'C:\\tools', '--instance', 'work', '--distro', 'Debian')
        self.assertEqual(result.returncode, 0, result.stderr)
        config = json.loads((drive / 'tools' / 'claude.json').read_text())
        self.assertEqual(config['command'][1:3], ['-d', 'Debian'])
        self.assertEqual(config['command'][-2:], ['--instance', 'work'])

    def test_it_refuses_outside_wsl_and_unknown_options(self):
        result, _ = self.run_cage('--bogus')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('unknown install-windows-shim option', result.stderr)

class Signals(unittest.TestCase):
    """The recorded PID is what a forwarded signal reaches, as a real shell runs it."""

    def snippet(self, text, folder):
        return text.replace(claude.PID_DIRECTORY, str(folder))

    def test_a_signal_reaches_the_command_that_recorded_its_pid(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary) / 'pids'
            started = subprocess.Popen(['sh', '-c', self.snippet(claude.RECORD_PID, folder) + 'exec "$@"',
                                        'sh', 'token1', 'sleep', '30'])
            try:
                delivered = subprocess.run(['sh', '-c', self.snippet(claude.SIGNAL_RECORDED, folder), 'sh', 'token1', 'TERM'],
                                           timeout=10)
                self.assertEqual(delivered.returncode, 0)
                self.assertEqual(started.wait(timeout=5), -signal.SIGTERM)
                self.assertEqual((folder / 'token1').read_text().strip(), str(started.pid))  # exec kept the PID
                self.assertEqual(oct(folder.stat().st_mode & 0o777), '0o700')
            finally:
                started.kill()

    def test_a_signal_without_a_recorded_pid_gives_up_quietly(self):
        with tempfile.TemporaryDirectory() as temporary:
            script = self.snippet(claude.SIGNAL_RECORDED, Path(temporary)).replace(
                f'-lt {claude.SIGNAL_WAIT_TENTHS} ]', '-lt 2 ]')
            delivered = subprocess.run(['sh', '-c', script, 'sh', 'missing', 'TERM'],
                                       capture_output=True, text=True, timeout=10)
        self.assertNotEqual(delivered.returncode, 0)
        self.assertEqual(delivered.stderr, '')

    def test_run_always_supervises(self):
        with patch.object(claude, 'build', return_value=(['docker'], 'supervision')), \
                patch.object(claude, 'supervise', return_value=5) as supervise:
            self.assertEqual(claude.run(['-p']), 5)
        supervise.assert_called_once_with(['docker'], 'supervision')

    def test_supervision_forwards_signals_and_returns_the_child_status(self):
        saved = {signum: signal.getsignal(signum) for signum in claude.FORWARDED_SIGNALS}
        self.addCleanup(lambda: [signal.signal(signum, handler) for signum, handler in saved.items()])
        arguments = ['sh', '-c', 'sleep 0.5; kill -TERM $PPID; sleep 0.5; exit 143', '--user', '2101:3101']
        supervision = SimpleNamespace(container='client-id', token='token1')
        with patch.object(engine, 'docker') as docker:
            status = claude.supervise(arguments, supervision)
        self.assertEqual(status, 143)
        docker.assert_called_once_with('exec', '--user', '2101:3101', 'client-id', 'sh', '-c', claude.SIGNAL_RECORDED,
                                       'sh', 'token1', 'TERM', check=False)

    def test_a_killed_docker_exec_reports_like_a_shell(self):
        with patch.object(claude.subprocess, 'Popen') as popen, patch.object(claude.signal, 'signal'):
            popen.return_value.wait.return_value = -signal.SIGKILL
            self.assertEqual(claude.supervise(['docker'], SimpleNamespace()), 137)


class Shim(unittest.TestCase):
    def test_bin_claude_runs_cage_claude_through_a_link(self):
        with tempfile.TemporaryDirectory() as temporary:
            link = Path(temporary) / 'claude'
            link.symlink_to(ROOT / 'bin' / 'claude')
            stub = Path(temporary) / 'root'
            # Run a copy of the shim beside a fake cage to see what it executes.
            (stub / 'bin').mkdir(parents=True)
            (stub / 'bin' / 'claude').write_text((ROOT / 'bin' / 'claude').read_text())
            (stub / 'bin' / 'claude').chmod(0o755)
            (stub / 'cage').write_text('#!/bin/sh\nprintf "%s|" "$0" "$@"\n')
            (stub / 'cage').chmod(0o755)
            linked = Path(temporary) / 'linked-claude'
            linked.symlink_to(stub / 'bin' / 'claude')
            result = subprocess.run([str(linked), '-p', 'a b'], capture_output=True, text=True, timeout=10,
                                    cwd=temporary)
            self.assertEqual(result.stdout, f'{stub.resolve()}/cage|claude|-p|a b|')
            self.assertTrue(os.access(ROOT / 'bin' / 'claude', os.X_OK))


if __name__ == '__main__':
    unittest.main(verbosity=2)
