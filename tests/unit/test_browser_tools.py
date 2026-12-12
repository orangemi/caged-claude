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
        launcher = PLUGIN / 'bin' / 'browser-mcp'
        self.assertTrue(os.access(launcher, os.X_OK))

    def test_skill_name_matches_its_folder(self):
        for skill in (PLUGIN / 'skills').iterdir():
            text = (skill / 'SKILL.md').read_text()
            front = text.split('---')[1]
            self.assertIn(f'name: {skill.name}\n', front)
            self.assertIn('description: ', front)

    def test_skill_keeps_the_user_tabs_and_the_browser_settings(self):
        text = (PLUGIN / 'skills' / 'caged-browser' / 'SKILL.md').read_text()
        self.assertIn('Never call `browser_close`', text)
        self.assertIn('chrome://policy', text)
        self.assertIn('Never ask the user to tell you a password', text)


class Launcher(unittest.TestCase):
    """bin/browser-mcp attaches a pinned Playwright MCP to the cage browser, never launching its own."""

    def run_launcher(self, env):
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            (folder / 'npx').write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n')
            (folder / 'npx').chmod(0o755)
            result = subprocess.run([str(PLUGIN / 'bin' / 'browser-mcp'), '--extra'], capture_output=True, text=True,
                                    env={'PATH': f'{folder}:/usr/bin:/bin', 'TMPDIR': temporary, **env},
                                    timeout=10, check=True)
            self.assertEqual(oct((folder / 'caged-browser').stat().st_mode & 0o777), '0o700')
            return result.stdout.split('\n')[:-1], temporary

    def test_it_attaches_to_the_configured_debug_port(self):
        arguments, temporary = self.run_launcher({'CAGED_BROWSER_CDP': 'http://127.0.0.1:9333'})
        self.assertEqual(arguments[0], '--yes')
        self.assertRegex(arguments[1], r'^@playwright/mcp@\d+\.\d+\.\d+$')  # pinned, never @latest
        self.assertEqual(arguments[2:4], ['--cdp-endpoint', 'http://127.0.0.1:9333'])
        self.assertEqual(arguments[4:6], ['--output-dir', f'{temporary}/caged-browser'])
        self.assertEqual(arguments[6:], ['--extra'])

    def test_without_the_variable_it_uses_the_default_port(self):
        arguments, _ = self.run_launcher({})
        self.assertEqual(arguments[2:4], ['--cdp-endpoint', 'http://127.0.0.1:9222'])


if __name__ == '__main__':
    unittest.main(verbosity=2)
