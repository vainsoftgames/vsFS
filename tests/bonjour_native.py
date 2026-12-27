"""Isolated Rust adapter test. The in-memory DLL requires explicit opt-in."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

root=Path(__file__).resolve().parents[1]
parser=argparse.ArgumentParser(allow_abbrev=False)
parser.add_argument('--memory-fixture',action='store_true',
                    help='Use test-only process keys and in-process discovery on localhost')
fixture=parser.parse_args().memory_fixture
dist=root/'peer/dist'/('test-windows-amd64' if fixture else 'windows-amd64')
dll=dist/'vsfs-peer.dll'
manifest=(dist/'SHA256SUMS').read_text().splitlines()
digest=hashlib.sha256(dll.read_bytes()).hexdigest()
test_hash='7cbe893bd0490df7dd4a824fc062f9f80b0f9f526febd329da833026d89ba3d4'
if (digest==test_hash)!=fixture or digest+'  '+dll.name not in manifest:
    raise RuntimeError('Incorrect DLL or checksum for selected test mode')
print(dist.name,digest,flush=True)
output=subprocess.check_output(['cargo','test','--offline','--locked','--target-dir','target/bonjour',
    '--release','--bin','vsfs-library','--no-run','--message-format=json'],cwd=root)
exe=next(Path(obj['executable']) for obj in map(json.loads,output.splitlines()) if obj.get('executable'))
with tempfile.TemporaryDirectory(dir=root/'.tools') as tmp:
    folder=Path(tmp)
    shutil.copy2(exe,folder)
    shutil.copy2(dll,folder)
    if hashlib.sha256((folder/dll.name).read_bytes()).hexdigest()!=digest:
        raise RuntimeError('Temporary DLL changed')
    env=dict(os.environ,LOCALAPPDATA=str(folder/'identity'),VSFS_TEST_DIR=str(folder))
    env.pop('VSFS_TEST_MDNS',None)
    result=subprocess.run([folder/exe.name,'--ignored','--exact','peer::tests::loopback','--nocapture'],
                          env=env,cwd=folder,timeout=65,stdout=subprocess.PIPE,stderr=subprocess.STDOUT)
    print(result.stdout.decode(errors='replace'))
    result.check_returncode()
    if b'test result: ok. 1 passed;' not in result.stdout:
        raise RuntimeError('Expected exactly one Rust loopback test')
