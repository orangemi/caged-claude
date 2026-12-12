"""The cage's Claude Code plugin: the browser MCP and its skill (docs/browser-tools.md)."""
import json
import os
import re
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
        for launcher in ('browser-mcp', 'host-browser-mcp'):
            self.assertTrue(os.access(PLUGIN / 'bin' / launcher, os.X_OK), launcher)

    def test_skill_name_matches_its_folder(self):
        for skill in (PLUGIN / 'skills').iterdir():
            text = (skill / 'SKILL.md').read_text()
            front = text.split('---')[1]
            self.assertIn(f'name: {skill.name}\n', front)
            self.assertIn('description: ', front)

    def test_skill_keeps_the_user_tabs_and_the_browser_settings(self):
        text = (PLUGIN / 'skills' / 'caged-browser' / 'SKILL.md').read_text()
        self.assertIn('Never call `browser_close`', text)
        self.assertIn('echo "$CAGED_BROWSER"', text)  # it finds out which browser first
        self.assertIn('**not** the node', text)  # and that host mode leaves the cage's network
        self.assertIn('chrome://policy', text)
        self.assertIn('Never ask the user to tell you a password', text)


class Launcher(unittest.TestCase):
    """bin/browser-mcp starts a pinned Playwright MCP for the browser claude.browser chose."""

    def run_script(self, script, env, fakes=('npx', 'ssh'), check=True):
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            for name in fakes:  # each fake prints its name, the directory it ran in and its arguments
                (folder / name).write_text(f'#!/bin/sh\nprintf "%s\\n" {name} "$(pwd)" "$@"\n')
                (folder / name).chmod(0o755)
            result = subprocess.run([str(PLUGIN / 'bin' / script), *(['--extra'] if script == 'browser-mcp' else [])],
                                    capture_output=True, text=True, timeout=10, cwd=temporary,
                                    env={'PATH': f'{folder}:/usr/bin:/bin', 'TMPDIR': temporary, **env})
            if check:
                self.assertEqual(result.returncode, 0, result.stderr)
            return result.stdout.split('\n')[:-1], temporary, result

    def test_cage_attaches_to_the_configured_debug_port(self):
        (program, _, *arguments), temporary, _ = self.run_script(
            'browser-mcp', {'CAGED_BROWSER': 'cage', 'CAGED_BROWSER_CDP': 'http://127.0.0.1:9333'})
        self.assertEqual(program, 'npx')
        self.assertEqual(arguments[0], '--yes')
        self.assertRegex(arguments[1], r'^@playwright/mcp@\d+\.\d+\.\d+$')  # pinned, never @latest
        self.assertEqual(arguments[2:4], ['--cdp-endpoint', 'http://127.0.0.1:9333'])
        self.assertEqual(arguments[4:6], ['--output-dir', f'{temporary}/caged-browser'])
        self.assertEqual(arguments[6:], ['--extra'])

    def test_cage_is_the_default_with_the_default_port(self):
        (program, _, *arguments), _, _ = self.run_script('browser-mcp', {})
        self.assertEqual(program, 'npx')
        self.assertEqual(arguments[2:4], ['--cdp-endpoint', 'http://127.0.0.1:9222'])

    def test_host_runs_the_project_launcher_on_the_host_with_the_same_version(self):
        (program, _, *arguments), _, _ = self.run_script(
            'browser-mcp', {'CAGED_BROWSER': 'host', 'CAGED_HOST_ROOT': '/home/me/caged claude'})
        self.assertEqual(program, 'ssh')
        self.assertEqual(arguments[:3], ['-o', 'BatchMode=yes', 'host'])
        version = re.search(r'PLAYWRIGHT_MCP_VERSION=(\S+)', (PLUGIN / 'bin' / 'browser-mcp').read_text()).group(1)
        self.assertEqual(arguments[3], f"PLAYWRIGHT_MCP_VERSION={version} exec sh "
                                       f"'/home/me/caged claude/claude-plugin/bin/host-browser-mcp'")

    def test_host_refuses_what_it_cannot_quote_and_unknown_browsers(self):
        for env, message in (({'CAGED_BROWSER': 'host', 'CAGED_HOST_ROOT': "/it's"}, 'unsupported project path'),
                             ({'CAGED_BROWSER': 'host'}, 'CAGED_HOST_ROOT'),
                             ({'CAGED_BROWSER': 'firefox'}, 'unknown CAGED_BROWSER')):
            with self.subTest(env=env):
                output, _, result = self.run_script('browser-mcp', env, check=False)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(message, result.stderr)
                self.assertEqual(output, [])  # nothing was started

    def test_the_host_side_drives_chrome_through_the_extension(self):
        (program, directory, *arguments), temporary, _ = self.run_script(
            'host-browser-mcp', {'PLAYWRIGHT_MCP_VERSION': '0.0.1', 'CAGED_HOST_CHROME': '/opt/chrome/chrome'},
            fakes=('npx',))
        self.assertEqual(program, 'npx')
        self.assertEqual(arguments[:2], ['--yes', '@playwright/mcp@0.0.1'])
        options = arguments[2:]
        self.assertIn('--extension', options)
        self.assertEqual(options[options.index('--session-name') + 1], 'Claude')
        self.assertEqual(options[options.index('--cdp-timeout') + 1], '120000')  # time to click Allow
        self.assertEqual(options[options.index('--executable-path') + 1], '/opt/chrome/chrome')
        self.assertNotIn('--cdp-endpoint', options)
        self.assertEqual(directory, str(Path(temporary).resolve()))  # only a Windows Chrome moves to its drive

    def test_the_host_side_needs_a_version_from_the_cage_side(self):
        _, _, result = self.run_script('host-browser-mcp', {}, fakes=('npx',), check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('run through bin/browser-mcp', result.stderr)


if __name__ == '__main__':
    unittest.main(verbosity=2)
