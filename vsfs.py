"""Drive definition CLI. Does not mount or modify backing storage."""
import argparse
import json
import ntpath
import os
from pathlib import Path
import re
import shutil
import sys
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent
REGISTRY = ROOT / 'config' / 'drives'


def validate(drive, *, desktop=False):
    if not re.fullmatch(r'[a-z0-9][a-z0-9-]{0,63}', drive['id']):
        raise ValueError('ID must contain lowercase letters, digits or hyphens')
    paths = []
    for key in ('coldPath', 'hotPath', 'mountPath'):
        value = drive[key]
        if desktop and key == 'coldPath' and value.startswith('nfs://'):
            endpoint = urlsplit(value)
            if (not endpoint.hostname or endpoint.username is not None or
                    endpoint.port == 0 or any(c in value for c in '\\?#%') or
                    any(ord(c) < 32 for c in value) or
                    not endpoint.path.startswith('/') or
                    any(part in ('.', '..') for part in endpoint.path.split('/')) or
                    ' ' in endpoint.netloc):
                raise ValueError('Use nfs://host/export/path without credentials or traversal')
            continue
        disk, tail = ntpath.splitdrive(value)
        if not disk or not tail.startswith('\\') or '..' in value.replace('/', '\\').split('\\'):
            raise ValueError(f'{key} must be an absolute Windows path without traversal')
        paths.append(ntpath.normcase(ntpath.normpath(value)))
    if not desktop and not drive['coldPath'].startswith('\\\\'):
        raise ValueError('COLD must use a UNC path for service access')
    if drive['hotPath'].startswith('\\\\') or drive['mountPath'].startswith('\\\\'):
        raise ValueError('HOT and mount must be local paths')
    for i, left in enumerate(paths):
        for right in paths[i + 1:]:
            try:
                if ntpath.commonpath([left, right]) in (left, right):
                    raise ValueError('Backing and mount paths must not overlap')
            except ValueError as exc:
                if 'overlap' in str(exc):
                    raise
    allowed = ('read-only', 'local-staging') if desktop else ('read-only',)
    if drive['schemaVersion'] != 1 or drive['mode'] not in allowed:
        raise ValueError('Unsupported schema or drive mode')


def doctor(drive):
    validate(drive)
    checks = {}
    for key in ('coldPath', 'hotPath'):
        try:
            with os.scandir(drive[key]):
                pass
            checks[key] = 'directory accessible'
        except OSError as exc:
            checks[key] = str(exc)
    try:
        checks['hotFreeBytes'] = shutil.disk_usage(drive['hotPath']).free
    except OSError as exc:
        checks['hotFreeBytes'] = str(exc)
    mount = Path(drive['mountPath'])
    checks['mountPath'] = 'absent' if not mount.exists() else 'exists; identity and emptiness need verification'
    return {'drive': drive, 'ready': False, 'checks': checks,
            'blockers': ['vsFS cache filesystem adapter is not implemented',
                         'HOT write access and service identity must be verified before activation']}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    create = sub.add_parser('create', help='save a drive definition; does not mount')
    create.add_argument('id')
    create.add_argument('--storage', type=Path, default=ROOT / 'config/storage.local.json')
    create.add_argument('--mount', required=True)
    sub.add_parser('list')
    inspect = sub.add_parser('doctor')
    inspect.add_argument('id')
    args = parser.parse_args()
    if args.command == 'create':
        storage = json.loads(args.storage.read_text())
        drive = dict(schemaVersion=1, id=args.id, coldPath=storage['coldPath'],
                     hotPath=storage['hotPath'], mountPath=args.mount, mode='read-only')
        validate(drive)
        REGISTRY.mkdir(parents=True, exist_ok=True)
        with (REGISTRY / (args.id + '.json')).open('x') as stream:
            json.dump(drive, stream, indent=2)
            stream.write('\n')
        print(json.dumps({'status': 'defined', 'active': False, 'drive': drive}, indent=2))
    elif args.command == 'list':
        print(json.dumps([json.loads(p.read_text()) for p in sorted(REGISTRY.glob('*.json'))], indent=2))
    else:
        if not re.fullmatch(r'[a-z0-9][a-z0-9-]{0,63}', args.id):
            raise ValueError('Invalid drive ID')
        result = doctor(json.loads((REGISTRY / (args.id + '.json')).read_text()))
        print(json.dumps(result, indent=2))
        return 2 if not result['ready'] else 0
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (ValueError, OSError, KeyError) as error:
        print(f'vsfs: {error}', file=sys.stderr)
        sys.exit(1)
