"""Clipboard image paste: the container's xclip stand-in and the host-side script."""
import base64
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from types import SimpleNamespace

from caged.host import bridge
from caged.runtime import clipboard

PNG = b'\x89PNG\r\n\x1a\n' + bytes(range(256))  # binary, with CR/LF and NUL inside


class StandIn(unittest.TestCase):
    def test_parses_the_calls_claude_code_makes(self):
        self.assertEqual(clipboard.parse(['-selection', 'clipboard', '-o', '-t', 'TARGETS']),
                         ('clipboard', True, 'TARGETS'))
        self.assertEqual(clipboard.parse(['-sel', 'c', '-out', '-target', 'image/png']),
                         ('clipboard', True, 'image/png'))
        self.assertEqual(clipboard.parse(['-o']), ('primary', True, None))

    def test_unknown_arguments_are_refused(self):
        with self.assertRaises(clipboard.Usage):
            clipboard.parse(['-loops', '1'])
        with self.assertRaises(clipboard.Usage):
            clipboard.parse(['-t'])

    def run_main(self, argv, returncode=0, stdout=b''):
        calls = []

        def run(command, **options):
            calls.append((command, options))
            return SimpleNamespace(returncode=returncode, stdout=stdout)

        sink = SimpleNamespace(data=b'', write=None, flush=lambda: None)
        sink.write = lambda data: setattr(sink, 'data', sink.data + data)
        return clipboard.main(argv, stdout=sink, run=run), calls, sink.data

    def test_targets_and_read_are_answered_by_the_host_script(self):
        status, calls, output = self.run_main(['-selection', 'clipboard', '-o', '-t', 'TARGETS'], stdout=b'image/png\n')
        self.assertEqual(status, 0)
        self.assertEqual(output, b'image/png\n')
        command, options = calls[0]
        self.assertEqual(command[-5:], ['caged-host', 'sh', '-s', '--', 'targets'])
        self.assertIn('BatchMode=yes', command)
        self.assertEqual(options['input'], clipboard.HOST_SCRIPT.read_bytes())

        status, calls, output = self.run_main(['-selection', 'clipboard', '-o', '-t', 'image/png'], stdout=PNG)
        self.assertEqual((status, output), (0, PNG))
        self.assertEqual(calls[0][0][-2:], ['read', 'image/png'])

    def test_host_failure_writes_nothing(self):
        status, _, output = self.run_main(['-selection', 'clipboard', '-o', '-t', 'image/png'], returncode=1, stdout=b'x')
        self.assertEqual((status, output), (1, b''))

    def test_writing_or_other_selections_fail_without_reaching_the_host(self):
        for argv in (['-selection', 'clipboard'], ['-selection', 'clipboard', '-i'], ['-o'], ['-selection', 'primary', '-o']):
            status, calls, _ = self.run_main(argv)
            self.assertEqual((status, calls), (1, []), argv)


def fake(folder, name, body):
    path = folder / name
    path.write_text('#!/bin/sh\n' + body)
    path.chmod(0o755)


class HostScript(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.folder = Path(self.temporary.name)
        self.bin = self.folder / 'bin'
        self.bin.mkdir()

    def host(self, platform, *arguments, env=None):
        environ = {'PATH': f'{self.bin}:/usr/bin:/bin', 'HOME': str(self.folder),
                   'XDG_RUNTIME_DIR': str(self.folder), 'CAGED_CLIPBOARD_PLATFORM': platform, **(env or {})}
        # Piped on stdin exactly as the stand-in sends it.
        return subprocess.run(['sh', '-s', '--', *arguments], input=clipboard.HOST_SCRIPT.read_bytes(),
                              capture_output=True, env=environ, timeout=20)

    def test_macos_offers_png_for_a_screenshot_and_reads_it(self):
        image = self.folder / 'image.png'
        image.write_bytes(PNG)
        fake(self.bin, 'osascript', f'''
case "$1" in
  -e) echo '«class PNGf», 110240, TIFF picture, 1717118' ;;
  -) cat >/dev/null; cp '{image}' "$2" ;;
esac
''')
        self.assertEqual(self.host('macos', 'targets').stdout, b'image/png\n')
        result = self.host('macos', 'read', 'image/png')
        self.assertEqual((result.returncode, result.stdout), (0, PNG))

    def test_macos_text_only_offers_no_image_and_read_fails(self):
        fake(self.bin, 'osascript', '''
case "$1" in
  -e) echo '«class utf8», 29, string, 29' ;;
  -) cat >/dev/null; exit 1 ;;
esac
''')
        self.assertEqual(self.host('macos', 'targets').stdout, b'text/plain\n')
        result = self.host('macos', 'read', 'image/png')
        self.assertEqual((result.returncode, result.stdout), (1, b''))

    def test_wsl_uses_powershell_and_strips_crlf(self):
        encoded = base64.b64encode(PNG).decode()
        fake(self.bin, 'powershell.exe', f'''
case "$*" in
  *ContainsImage*) printf 'image/png\\r\\ntext/plain\\r\\n' ;;
  *GetImage*) printf '%s\\r\\n' '{encoded}' ;;
esac
''')
        self.assertEqual(self.host('wsl', 'targets').stdout, b'image/png\ntext/plain\n')
        result = self.host('wsl', 'read', 'image/png')
        self.assertEqual((result.returncode, result.stdout), (0, PNG))

    def test_wsl_without_powershell_explains_interop(self):
        result = self.host('wsl', 'targets')
        self.assertEqual(result.returncode, 1)
        # The sandbox may have real Windows drives mounted; only check when none is found.
        if b'not found' in result.stderr:
            self.assertIn(b'interop', result.stderr)

    def test_linux_reads_the_recorded_wayland_session(self):
        desktop = self.folder / 'desktop.env'
        desktop.write_text(bridge.desktop_env({'WAYLAND_DISPLAY': 'wayland-9'}))
        fake(self.bin, 'wl-paste', f'''
[ "$WAYLAND_DISPLAY" = wayland-9 ] || exit 1
case "$1" in
  --list-types) printf 'image/png\\ntext/plain\\n' ;;
  --type) [ "$2" = image/png ] && cat '{self.folder / "image.png"}' ;;
esac
''')
        (self.folder / 'image.png').write_bytes(PNG)
        fake(self.bin, 'xclip', 'exit 1\n')
        env = {'CAGED_DESKTOP_ENV': str(desktop)}
        self.assertEqual(self.host('linux', 'targets', env=env).stdout, b'image/png\ntext/plain\n')
        result = self.host('linux', 'read', 'image/png', env=env)
        self.assertEqual((result.returncode, result.stdout), (0, PNG))

    def test_linux_falls_back_to_xclip_on_x11(self):
        fake(self.bin, 'wl-paste', 'exit 1\n')
        fake(self.bin, 'xclip', '''
[ "$DISPLAY" = :7 ] || exit 1
case "$*" in
  *TARGETS*) printf 'TARGETS\\nimage/jpeg\\n' ;;
  *image/jpeg*) printf 'JPEG' ;;
  *) exit 1 ;;
esac
''')
        env = {'DISPLAY': ':7'}
        self.assertEqual(self.host('linux', 'targets', env=env).stdout, b'TARGETS\nimage/jpeg\n')
        self.assertEqual(self.host('linux', 'read', 'image/jpeg', env=env).stdout, b'JPEG')

    def test_linux_without_a_session_fails_with_a_hint(self):
        fake(self.bin, 'wl-paste', 'exit 1\n')
        fake(self.bin, 'xclip', 'exit 1\n')
        result = self.host('linux', 'targets')
        self.assertEqual(result.returncode, 1)
        self.assertIn(b'wl-clipboard', result.stderr)

    def test_bad_actions_fail(self):
        self.assertEqual(self.host('macos', 'paste').returncode, 1)
        self.assertEqual(self.host('macos', 'read').returncode, 1)


class DesktopEnvironment(unittest.TestCase):
    def test_only_set_variables_are_recorded_and_quoted(self):
        text = bridge.desktop_env({'DISPLAY': ':0', 'XAUTHORITY': "/home/a b/it's", 'WAYLAND_DISPLAY': '', 'PATH': '/x'})
        self.assertIn("DISPLAY=:0\nexport DISPLAY\n", text)
        self.assertIn('export XAUTHORITY\n', text)
        self.assertNotIn('WAYLAND_DISPLAY', text)
        self.assertNotIn('PATH', text)
        result = subprocess.run(['sh', '-c', '. "$1"; printf %s "$XAUTHORITY"', 'sh', '/dev/stdin'],
                                input=text.encode(), capture_output=True)
        self.assertEqual(result.stdout, b"/home/a b/it's")

    def test_sshd_points_sessions_at_the_recorded_desktop(self):
        with tempfile.TemporaryDirectory() as temporary:
            plan = bridge.Plan({'instance': 'fixture', 'user': 'alice', 'bridge': f'{temporary}/bridge',
                                'config': f'{temporary}/bridge host'})
            self.assertIn(f'SetEnv "CAGED_DESKTOP_ENV={temporary}/bridge host/desktop.env"\n', bridge.sshd_config(plan))


@unittest.skipUnless(shutil.which('bash'), 'the entrypoint is a bash script')
class Entrypoint(unittest.TestCase):
    """The entrypoint's stand-in block, run against a temporary /usr/local/bin."""
    ENTRYPOINT = Path(__file__).resolve().parents[2] / 'containers' / 'claude' / 'entrypoint.sh'

    def block(self):
        text = self.ENTRYPOINT.read_text()
        start = text.index('# Clipboard image paste')
        return text[start:text.index("printf 'ready", start)]

    def run_block(self, folder, bridge_on):
        client = folder / 'caged-host.conf'
        if bridge_on:
            client.write_text('Host host\n')
        script = f'client={client}\n' + self.block().replace('/usr/local/bin/xclip', str(folder / 'bin' / 'xclip'))
        subprocess.run(['bash', '-euo', 'pipefail', '-c', script], check=True)
        return folder / 'bin' / 'xclip'

    def test_installs_with_the_bridge_and_removes_without_it(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            shim = self.run_block(folder, True)
            self.assertIn('/caged-runtime/caged/runtime/clipboard.py', shim.read_text())
            self.assertTrue(os.access(shim, os.X_OK))
            self.run_block(folder, True)  # idempotent
            os.unlink(folder / 'caged-host.conf')
            self.run_block(folder, False)
            self.assertFalse(shim.exists())

    def test_never_replaces_or_removes_a_real_xclip(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            (folder / 'bin').mkdir()
            (folder / 'bin' / 'xclip').write_text('real')
            for bridge_on in (True, False):
                (folder / 'caged-host.conf').unlink(missing_ok=True)
                self.assertEqual(self.run_block(folder, bridge_on).read_text(), 'real')


if __name__ == '__main__':
    unittest.main()
