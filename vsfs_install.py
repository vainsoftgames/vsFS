"""Interactive, fail-closed Windows setup handoff. No in-place file replacement."""
from contextlib import ExitStack, contextmanager
import ctypes
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import zipfile

from vsfs_sync import checked, create, guarded, kernel, signature, walk, w
from vsfs_updates import ROOT, LIMIT, UpdateError, digest, fresh, installed, require, verify, version


def idle(app):
    require(not app.closing and not app.profile_error, 'Resolve drive profile errors before updating.')
    for drive in app.drives:
        require(not (drive.process or drive.publisher or drive.ready or drive.stopping
                     or drive.search.instate(['disabled']) or drive.id_button.instate(['disabled'])),
                'Finish background work and unmount all drives first.')
        require(drive.editor() == drive.saved_editor, 'Save or discard drive changes first.')


def check_pending(hot, stack):
    """Retain a non-sharing source.txt handle through launch to exclude Stage::start."""
    hot = Path(hot)
    stack.enter_context(guarded(hot, directory=True))
    stage = hot / '.vsfs-pending'
    try:
        checked(stage, directory=True)
    except FileNotFoundError:
        return
    stack.enter_context(guarded(stage, directory=True))
    source = stage / 'source.txt'
    checked(source)
    handle = create(str(source), 0x80000000, 0, None, 3, 0x00200000, None)
    require(handle != w.HANDLE(-1).value, f'{hot} is busy or unavailable.')
    stack.callback(kernel.CloseHandle, w.HANDLE(handle))
    tree = stage / 'files'
    for rel, expected in walk(tree, include_empty=True):
        require(expected is not None, f'Unconfirmed empty staged folder in {hot}: {rel}')
        try:
            with guarded(stage / 'receipts', directory=True):
                with guarded(stage / 'receipts' / digest(str(rel).encode())) as stream:
                    receipt = json.loads(stream.read(4096))
            with guarded(tree / rel) as stream:
                import hashlib
                require(receipt['version'] == expected == signature(os.fstat(stream.fileno()))
                        and receipt['digest'] == hashlib.file_digest(stream, 'sha256').hexdigest(),
                        f'Pending local saves in {hot}. Finish syncing first.')
        except (FileNotFoundError, ValueError, TypeError, KeyError) as exc:
            raise UpdateError(f'Unconfirmed local saves in {hot}. Finish syncing first.') from exc


# Windows Authenticode policy plus an exact match to the installed signer's
# certificate. No publisher name, URL or key from the feed is a trust anchor.
TRUST = r"""
$ErrorActionPreference = 'Stop'
$old = Get-AuthenticodeSignature -LiteralPath $env:VSFS_CURRENT
if ($old.Status -ne 'Valid' -or !$old.SignerCertificate) { exit 11 }
$new = Get-AuthenticodeSignature -LiteralPath $env:VSFS_SETUP
if ($new.Status -ne 'Valid' -or !$new.SignerCertificate) { exit 12 }
if ([Convert]::ToBase64String($new.SignerCertificate.RawData) -cne
    [Convert]::ToBase64String($old.SignerCertificate.RawData)) { exit 13 }
$info = [Diagnostics.FileVersionInfo]::GetVersionInfo($env:VSFS_SETUP)
if ($info.ProductName -cne 'vsFS' -or $info.ProductVersion -cne $env:VSFS_RELEASE -or
    $info.OriginalFilename -ine 'vsFS-Setup.exe') { exit 14 }
if (Get-Process | Where-Object { $_.ProcessName -in @('vsfs-library','vsfs-drive') }) { exit 15 }
exit 0
"""


def trust(current, setup, release):
    system = ctypes.create_unicode_buffer(32768)
    require(0 < kernel.GetSystemDirectoryW(system, len(system)) < len(system))
    shell = Path(system.value) / 'WindowsPowerShell/v1.0/powershell.exe'
    result = subprocess.run([str(shell), '-NoLogo', '-NoProfile', '-NonInteractive', '-Command', TRUST],
                            env=dict(os.environ, VSFS_CURRENT=str(current), VSFS_SETUP=str(setup),
                                     VSFS_RELEASE=release, PSModulePath=str(shell.parent / 'Modules')),
                            cwd=system.value, capture_output=True, timeout=45,
                            creationflags=subprocess.CREATE_NO_WINDOW)
    require(result.returncode != 15, 'Close all running vsFS drive processes first.')
    require(result.returncode == 0, 'Windows could not verify the installed publisher and signed vsFS setup. Launch blocked.')


def extract(data, item):
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        entries = [entry for entry in archive.infolist() if not entry.is_dir()]
        require(len(entries) == 1 and entries[0].filename in
                ('vsFS-Setup.exe', item['filename'][:-4] + '/vsFS-Setup.exe'),
                'Download saved. Automatic launch requires a standalone vsFS-Setup.exe ZIP.')
        entry = entries[0]
        require(0 < entry.file_size <= LIMIT and entry.compress_type in (0, 8))
        payload = archive.read(entry)
        require(len(payload) == entry.file_size and payload.startswith(b'MZ'))
        return payload


@contextmanager
def prepared(item, path, roots):
    # Keep immutable handles through CreateProcess. Never run code from the ZIP
    # directory or load its auxiliary files. The old app and ZIP stay intact.
    with ExitStack() as stack:
        stream = stack.enter_context(guarded(path))
        data = stream.read(LIMIT+1)
        verify(data, item)
        fresh(item)
        payload = extract(data, item)
        current = ROOT / 'vsFS.exe'
        stack.enter_context(guarded(current))
        require(version(installed()) < version(item['version']), 'Check the installed version again.')
        folder = Path(tempfile.mkdtemp(prefix='setup-', dir=path.parent))
        setup = folder / 'vsFS-Setup.exe'
        launched = False
        try:
            with setup.open('xb') as f:
                f.write(payload)
            stack.enter_context(guarded(folder, directory=True))
            locked = stack.enter_context(guarded(setup))
            require(locked.read(LIMIT+1) == payload)
            for hot in roots:
                check_pending(hot, stack)
            trust(current, setup, item['version'])
            yield setup
            launched = True
        finally:
            stack.close()
            if not launched:
                setup.unlink(missing_ok=True)
                folder.rmdir()


def launch(item, path, roots):
    with prepared(item, path, roots) as setup:
        subprocess.Popen([str(setup)], cwd=setup.parent, close_fds=True)
