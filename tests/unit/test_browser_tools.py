"""The cage's Claude Code plugin: the browser MCP and its skill (docs/browser-tools.md)."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from caged.host.paths import ROOT

PLUGIN = ROOT / 'claude-plugin'


class Plugin(unittest.TestCase):
    def test_manifest_names_the_plugin_users_turn_off(self):
        manifest = json.loads((PLUGIN / '.claude-plugin' / 'plugin.json').read_text())
        self.assertEqual(manifest['name'], 'caged-browser')
        docs = (ROOT / 'docs' / 'browser-tools.md').read_text()
        self.assertIn('"caged-browser@inline": false', docs)

    def test_the_mcp_server_is_the_bundled_launcher(self):
        servers = json.loads((PLUGIN / '.mcp.json').read_text())['mcpServers']
        self.assertEqual(list(servers), ['browser'])
        command = servers['browser']['command']
        self.assertEqual(command, '${CLAUDE_PLUGIN_ROOT}/bin/browser-mcp')
        for launcher in ('browser-mcp', 'mcp-allowlist', 'open-host-chrome'):
            self.assertTrue(os.access(PLUGIN / 'bin' / launcher, os.X_OK), launcher)

    def test_skill_name_matches_its_folder(self):
        for skill in (PLUGIN / 'skills').iterdir():
            text = (skill / 'SKILL.md').read_text()
            front = text.split('---')[1]
            self.assertIn(f'name: {skill.name}\n', front)
            self.assertIn('description: ', front)

    def test_skill_keeps_the_user_tabs_and_the_browser_settings(self):
        text = (PLUGIN / 'skills' / 'caged-browser' / 'SKILL.md').read_text()
        self.assertIn('there is no tool that closes the whole browser', text)
        self.assertIn('echo "$CAGED_BROWSER"', text)  # it finds out which browser first
        self.assertIn('**not** the node', text)  # and that host mode leaves the cage's network
        self.assertIn('chrome://policy', text)
        for blocked in ('browser_evaluate', 'browser_run_code_unsafe'):  # not offered, so not suggested
            self.assertNotIn(blocked, text)
        self.assertIn('Never ask the user to tell you a password', text)


# A stand-in MCP server: answers tools/list with every tool, echoes tools/call,
# and appends each request it receives to $CALLS.
FAKE_SERVER = r"""
import json, os, sys
tools = ['browser_navigate', 'browser_snapshot', 'browser_run_code_unsafe', 'browser_evaluate',
         'browser_file_upload', 'browser_drop', 'browser_tabs', 'browser_some_future_tool']
for line in sys.stdin:
    message = json.loads(line)
    with open(os.environ['CALLS'], 'a') as calls:
        calls.write(line)
    if 'id' not in message:
        continue
    if message['method'] == 'tools/list':
        result = {'tools': [{'name': name, 'inputSchema': {}} for name in tools]}
    else:
        result = {'content': [{'type': 'text', 'text': 'ran ' + message['params']['name']}]}
    print(json.dumps({'jsonrpc': '2.0', 'id': message['id'], 'result': result}), flush=True)
"""


class Allowlist(unittest.TestCase):
    """bin/mcp-allowlist shows and passes on only the browsing tools."""

    def exchange(self, requests, workspaces=''):
        with tempfile.TemporaryDirectory() as temporary:
            calls = Path(temporary) / 'calls'
            calls.touch()
            server = Path(temporary) / 'server.py'
            server.write_text(FAKE_SERVER)
            lines = ''.join(json.dumps({'jsonrpc': '2.0', **request}) + '\n' for request in requests)
            result = subprocess.run([str(PLUGIN / 'bin' / 'mcp-allowlist'), '--', 'python3', '-I', str(server)],
                                    input=lines, capture_output=True, text=True, timeout=20,
                                    env={'PATH': '/usr/bin:/bin', 'CALLS': str(calls), 'TMPDIR': temporary,
                                         'CAGED_WORKSPACES': workspaces})
            self.assertEqual(result.returncode, 0, result.stderr)
            answers = {answer['id']: answer for answer in map(json.loads, result.stdout.splitlines())}
            received = [json.loads(line) for line in calls.read_text().splitlines()]
            return answers, received

    def call(self, number, name, **arguments):
        return {'id': number, 'method': 'tools/call', 'params': {'name': name, 'arguments': arguments}}

    def test_the_tool_list_keeps_only_browsing_tools_and_new_tools_stay_out(self):
        answers, _ = self.exchange([{'id': 1, 'method': 'tools/list'}])
        names = [tool['name'] for tool in answers[1]['result']['tools']]
        self.assertEqual(names, ['browser_navigate', 'browser_snapshot', 'browser_file_upload', 'browser_drop',
                                 'browser_tabs'])

    def test_other_tools_are_refused_here_and_never_reach_the_server(self):
        answers, received = self.exchange([self.call(1, 'browser_run_code_unsafe', code='x'),
                                           self.call(2, 'browser_evaluate', function='x'),
                                           self.call(3, 'browser_some_future_tool'),
                                           self.call(4, 'browser_navigate', url='https://example.com')])
        for number in (1, 2, 3):
            self.assertTrue(answers[number]['result']['isError'])
            self.assertIn('not available here', answers[number]['result']['content'][0]['text'])
        self.assertEqual(answers[4]['result']['content'][0]['text'], 'ran browser_navigate')
        self.assertEqual([message['params']['name'] for message in received], ['browser_navigate'])

    def test_uploads_come_only_from_a_workspace_even_through_a_symlink(self):
        with tempfile.TemporaryDirectory() as temporary:
            workspace = Path(temporary).resolve() / 'work'
            workspace.mkdir()
            (workspace / 'report.pdf').write_text('x')
            (workspace / 'escape').symlink_to('/etc/passwd')
            answers, received = self.exchange([
                self.call(1, 'browser_file_upload', paths=[str(workspace / 'report.pdf')]),
                self.call(2, 'browser_file_upload', paths=[str(workspace / 'escape')]),
                self.call(3, 'browser_file_upload', paths=['/home/claude/.ssh/id_ed25519']),
                self.call(4, 'browser_file_upload', paths=[str(workspace / 'report.pdf')]),
                self.call(5, 'browser_file_upload')], workspaces=str(workspace))
            _, without = self.exchange([self.call(1, 'browser_file_upload', paths=[str(workspace / 'report.pdf')])])
        self.assertNotIn('isError', answers[1]['result'])
        for number in (2, 3):
            self.assertIn('only files inside a workspace', answers[number]['result']['content'][0]['text'])
        self.assertNotIn('isError', answers[5]['result'])  # no paths cancels the file chooser
        self.assertEqual([message['id'] for message in received], [1, 4, 5])
        self.assertEqual(without, [])  # no workspace configured: nothing can be uploaded

    def test_a_drop_hands_over_only_workspace_files_but_any_data(self):
        with tempfile.TemporaryDirectory() as temporary:
            workspace = Path(temporary).resolve() / 'work'
            workspace.mkdir()
            (workspace / 'image.png').write_text('x')
            answers, received = self.exchange([
                self.call(1, 'browser_drop', ref='e1', paths=['/home/claude/.ssh/id_ed25519']),
                self.call(2, 'browser_drop', ref='e1', paths=[str(workspace / 'image.png')]),
                self.call(3, 'browser_drop', ref='e1', data={'text/plain': 'hello'})], workspaces=str(workspace))
        self.assertIn('only files inside a workspace', answers[1]['result']['content'][0]['text'])
        self.assertEqual([message['id'] for message in received], [2, 3])

    def test_pages_open_only_over_http_https_or_blank(self):
        refused = ['file:///etc/passwd', 'FILE:///C:/Users/me/.ssh/id_rsa', 'javascript:alert(1)',
                   'chrome://settings', 'chrome-extension://abc/page.html', 'view-source:https://x.example',
                   'data:text/html,<script>1</script>', 'example.com']
        allowed = ['https://example.com', 'http://127.0.0.1:3000/app', 'about:blank']
        requests = [self.call(number, 'browser_navigate', url=url) for number, url in enumerate(refused + allowed, 1)]
        requests.append(self.call(100, 'browser_tabs', action='new', url='file:///etc/passwd'))
        requests.append(self.call(101, 'browser_tabs', action='list'))
        answers, received = self.exchange(requests)
        for number, url in enumerate(refused, 1):
            with self.subTest(url=url):
                self.assertIn('only http and https pages', answers[number]['result']['content'][0]['text'])
        self.assertTrue(answers[100]['result']['isError'])
        self.assertEqual([message['params']['arguments'].get('url') for message in received],
                         allowed + [None])

    def test_the_tunnels_of_a_session_stop_with_the_server(self):
        with tempfile.TemporaryDirectory() as temporary:
            tunnel = subprocess.Popen(['setsid', 'sleep', '30'])
            try:
                server = Path(temporary) / 'server.sh'  # records a tunnel the way open-host-chrome does
                server.write_text(f'echo {tunnel.pid} > "$CAGED_BROWSER_SESSION/tunnel-1.pid"\n')
                subprocess.run([str(PLUGIN / 'bin' / 'mcp-allowlist'), '--', 'sh', str(server)], input='',
                               capture_output=True, text=True, timeout=20, check=True,
                               env={'PATH': '/usr/bin:/bin', 'TMPDIR': temporary})
                self.assertIsNotNone(tunnel.wait(timeout=5))
                self.assertEqual(list(Path(temporary).glob('caged-browser-session-*')), [])
            finally:
                tunnel.kill()


class Launcher(unittest.TestCase):
    """bin/browser-mcp runs a pinned Playwright MCP in the cage, behind the allowlist."""

    def launch(self, env):
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            (folder / 'npx').write_text('#!/bin/sh\n{ printf "%s\\n" "$@"; echo "token=${PLAYWRIGHT_MCP_EXTENSION_TOKEN-unset}"; } > "$ARGS"\n')
            (folder / 'npx').chmod(0o755)
            result = subprocess.run([str(PLUGIN / 'bin' / 'browser-mcp')], input='', capture_output=True, text=True,
                                    timeout=20, env={'PATH': f'{folder}:/usr/bin:/bin', 'TMPDIR': temporary,
                                                     'ARGS': str(folder / 'args'), **env})
            arguments = (folder / 'args').read_text().splitlines() if (folder / 'args').exists() else []
            return result, arguments, temporary

    def test_cage_attaches_to_the_configured_debug_port(self):
        result, arguments, temporary = self.launch({'CAGED_BROWSER': 'cage',
                                                    'CAGED_BROWSER_CDP': 'http://127.0.0.1:9333'})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(arguments[0], '--yes')
        self.assertRegex(arguments[1], r'^@playwright/mcp@\d+\.\d+\.\d+$')  # pinned, never @latest
        self.assertEqual(arguments[2:4], ['--output-dir', f'{temporary}/caged-browser'])
        self.assertEqual(arguments[4:6], ['--cdp-endpoint', 'http://127.0.0.1:9333'])

    def test_cage_is_the_default_with_the_default_port(self):
        _, arguments, _ = self.launch({})
        self.assertEqual(arguments[4:6], ['--cdp-endpoint', 'http://127.0.0.1:9222'])

    def test_host_runs_playwright_here_and_opens_chrome_through_the_opener(self):
        result, arguments, _ = self.launch({'CAGED_BROWSER': 'host', 'PLAYWRIGHT_MCP_EXTENSION_TOKEN': 'stored'})
        self.assertEqual(result.returncode, 0, result.stderr)
        options = arguments[4:]
        self.assertIn('--extension', options)
        self.assertEqual(options[options.index('--executable-path') + 1], str(PLUGIN / 'bin' / 'open-host-chrome'))
        self.assertEqual(options[options.index('--cdp-timeout') + 1], '120000')  # time to click Allow
        self.assertEqual(options[options.index('--session-name') + 1], 'Claude')
        self.assertNotIn('--cdp-endpoint', options)
        self.assertEqual(arguments[-1], 'token=unset')  # a stored token would skip the user's approval

    def test_unknown_browsers_are_refused(self):
        result, arguments, _ = self.launch({'CAGED_BROWSER': 'firefox'})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('unknown CAGED_BROWSER', result.stderr)
        self.assertEqual(arguments, [])


class Opener(unittest.TestCase):
    """bin/open-host-chrome forwards the relay port and opens the connect page on the host."""

    URL = ('chrome-extension://mmlmfjhmonkocbjadbfplnigmagldckm/connect.html?mcpRelayUrl='
           'ws%3A%2F%2F%5B%3A%3A1%5D%3A40141%2Fextension%2Fabc&client=%7B%22name%22%3A%22c%22%7D&tabGroupTitle=Claude')

    def open(self, *arguments):
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            session = folder / 'session'
            session.mkdir()
            # ssh -N stays up like a tunnel; any other ssh records its arguments and stdin.
            (folder / 'ssh').write_text('#!/bin/sh\ncase " $* " in *" -N "*) exec sleep 5 ;; esac\n'
                                        'printf "%s\\n" "$@" > "$SSH_ARGS"; cat > "$SSH_STDIN"\n')
            (folder / 'ssh').chmod(0o755)
            env = {'PATH': f'{folder}:/usr/bin:/bin', 'CAGED_BROWSER_SESSION': str(session),
                   'SSH_ARGS': str(folder / 'args'), 'SSH_STDIN': str(folder / 'stdin')}
            result = subprocess.run([str(PLUGIN / 'bin' / 'open-host-chrome'), *arguments], capture_output=True,
                                    text=True, timeout=20, env=env)
            ssh = (folder / 'args').read_text().splitlines() if (folder / 'args').exists() else []
            stdin = (folder / 'stdin').read_text() if (folder / 'stdin').exists() else ''
            pids = sorted(entry.name for entry in session.iterdir())
            for entry in session.iterdir():
                subprocess.run(['kill', '--', '-' + entry.read_text().strip()], capture_output=True)
            return result, ssh, stdin, pids

    def test_it_points_chrome_at_ipv4_records_the_tunnel_and_sends_the_host_script(self):
        result, ssh, stdin, pids = self.open('--profile-directory=Profile 1', self.URL)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(ssh[:3], ['-o', 'BatchMode=yes', 'host'])
        command = ssh[3]
        self.assertTrue(command.startswith("sh -s -- 'chrome-extension://mmlmfjhmonkocbjadbfplnigmagldckm/connect.html?"))
        self.assertIn('mcpRelayUrl=ws%3A%2F%2F127.0.0.1%3A40141%2Fextension%2Fabc', command)  # not [::1]
        self.assertTrue(command.endswith(" '--profile-directory=Profile 1'"))
        self.assertEqual(stdin, (PLUGIN / 'bin' / 'host-open-chrome.sh').read_text())
        self.assertEqual(pids, ['tunnel-40141.pid'])

    def test_only_a_local_relay_on_an_extension_page_is_opened(self):
        for url in ('https://example.com/connect.html?mcpRelayUrl=ws%3A%2F%2F127.0.0.1%3A1%2Fx',
                    'chrome-extension://x/connect.html?mcpRelayUrl=ws%3A%2F%2Fevil.example%3A1%2Fx'):
            with self.subTest(url=url):
                result, ssh, _, pids = self.open(url)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual((ssh, pids), ([], []))


class MacHost(unittest.TestCase):
    def test_macos_opens_the_page_in_the_profile_even_when_chrome_runs(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            (folder / 'uname').write_text('#!/bin/sh\necho Darwin\n')
            (folder / 'open').write_text('#!/bin/sh\nprintf "%s\\n" "$@" > "$OUT"\n')
            for name in ('uname', 'open'):
                (folder / name).chmod(0o755)
            subprocess.run(['sh', '-s', '--', 'chrome-extension://x/connect.html', '--profile-directory=Profile 1'],
                           input=(PLUGIN / 'bin' / 'host-open-chrome.sh').read_text(), text=True, timeout=10,
                           check=True, env={'PATH': f'{folder}:/usr/bin:/bin', 'OUT': str(folder / 'out')})
            self.assertEqual((folder / 'out').read_text().splitlines(),
                             ['-na', 'Google Chrome', '--args', '--profile-directory=Profile 1',
                              'chrome-extension://x/connect.html'])


@unittest.skipIf('microsoft' in Path('/proc/version').read_text().lower(), 'takes the WSL branch on a WSL kernel')
class HostScript(unittest.TestCase):
    def test_a_linux_desktop_reads_the_session_the_bridge_recorded(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            (folder / 'desktop.env').write_text('DISPLAY=:7\nexport DISPLAY\n')
            (folder / 'google-chrome').write_text('#!/bin/sh\necho "$DISPLAY $*" > "$OUT"\n')
            (folder / 'google-chrome').chmod(0o755)
            subprocess.run(['sh', '-s', '--', 'chrome-extension://x/connect.html', '--profile-directory=Default'],
                           input=(PLUGIN / 'bin' / 'host-open-chrome.sh').read_text(), text=True, timeout=10,
                           check=True, env={'PATH': f'{folder}:/usr/bin:/bin', 'OUT': str(folder / 'out'),
                                            'CAGED_DESKTOP_ENV': str(folder / 'desktop.env')})
            for _ in range(50):
                if (folder / 'out').exists():
                    break
                __import__('time').sleep(0.1)
            self.assertEqual((folder / 'out').read_text().strip(),
                             ':7 --profile-directory=Default chrome-extension://x/connect.html')


if __name__ == '__main__':
    unittest.main(verbosity=2)
