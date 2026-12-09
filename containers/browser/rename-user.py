"""Adapt the upstream desktop's account and service references at image build."""
from pathlib import Path
import pwd
import re
import subprocess
from caged.shared.policy import APP_USER

old = pwd.getpwnam('abc')
subprocess.run(['usermod', '-l', APP_USER, '-c', APP_USER, old.pw_name], check=True)
subprocess.run(['groupmod', '-n', APP_USER, 'abc'], check=True)

# These are upstream-owned service scripts and desktop defaults, not arbitrary
# libraries: replacing Python's unrelated `abc` module would corrupt programs.
pattern = re.compile(r'(?<![\w-])abc(?![\w-])')
services = Path('/etc/s6-overlay/s6-rc.d')
roots = [services, Path('/defaults'), Path('/etc/sudoers.d')]
paths = [Path('/etc/sudoers')]
for root in roots:
    paths.extend(root.rglob('*'))
changed = 0
for path in paths:
    if path.is_symlink() or not path.is_file():
        continue
    try:
        original = path.read_text()
    except UnicodeError:
        continue
    updated = pattern.sub(APP_USER, original)
    if updated != original:
        path.write_text(updated)
        changed += 1
for directory in ('/etc/crontabs', '/var/spool/cron/crontabs'):
    old_path = Path(directory) / 'abc'
    if old_path.exists():
        old_path.rename(old_path.with_name(APP_USER))

# Selkies 2.3 starts the desktop from svc-selkies. Older images have a separate service.
required_services = ['init-adduser', 'svc-selkies']
if (services / 'svc-de').is_dir():
    required_services.append('svc-de')
for service in required_services:
    source = (services / service / 'run').read_text()
    assert APP_USER in source and not pattern.search(source), service
assert pwd.getpwnam(APP_USER).pw_dir == old.pw_dir
print(f'Adapted {changed} desktop files for {APP_USER}; runtime UID/GID remain configurable')
