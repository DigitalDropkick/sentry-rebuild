"""Offline verification and staging only. No service or network calls."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess

ROOT = Path(__file__).resolve().parent
MARK = re.compile(r'REBUILD_[A-Z0-9_]+?_END')


def check(path, text):
    if path.endswith('.py'):
        compile(text, path, 'exec')
    elif path.endswith('.sh'):
        subprocess.run(['/bin/bash', '--noprofile', '--norc', '-n'],
                       input=text, text=True, env={}, check=True)
    elif path.endswith(('.service', '.timer')):
        section = '[Timer]' if path.endswith('.timer') else '[Service]'
        if section not in text:
            raise ValueError(path)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--stage', type=Path, help='new directory outside checkout')
    args = cli.parse_args()
    manifest = json.loads((ROOT / 'manifest.json').read_text())
    params = json.loads((ROOT / 'settings.json').read_text())
    payload = ROOT / 'tree'
    actual = {str(p.relative_to(payload)) for p in payload.rglob('*') if p.is_file()}
    if actual != set(manifest):
        raise ValueError('File inventory mismatch')
    found = set()
    for path, spec in manifest.items():
        src = payload / path
        if src.is_symlink() or not src.resolve().is_relative_to(payload):
            raise ValueError(path)
        raw = src.read_bytes()
        if hashlib.sha256(raw).hexdigest() != spec['sha256']:
            raise ValueError(path)
        text = raw.decode()
        check(path, text)
        if path.endswith(('.service', '.desktop', '.crontab')):
            for name in re.findall(r'/home/[\w./-]+\.(?:sh|py)\b', text):
                if name[1:] not in manifest:
                    raise ValueError(f'{path} needs {name}')
        if path.endswith('.crontab') and re.search(r'(?<!\\)%', text):
            raise ValueError('Unescaped percent in crontab')
        found.update(MARK.findall(text))
    if found != set(params):
        raise ValueError('Setting inventory mismatch')
    print(f'Validated {len(actual)} files and {len(found)} setting references')
    if args.stage:
        dest = args.stage.resolve()
        if dest.is_relative_to(ROOT):
            cli.error('Choose a path outside the checkout')
        os.umask(0o077)
        dest.mkdir(mode=0o700)
        for path, spec in manifest.items():
            target = dest / path
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open('xb') as out:
                out.write((payload / path).read_bytes())
            target.chmod(0o700 if spec['executable'] else 0o600)
        print('Staged templates only. No settings installed or services started.')


if __name__ == '__main__':
    main()
