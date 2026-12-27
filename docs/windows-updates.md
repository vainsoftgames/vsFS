# Windows updates

The public [VSAS feed](https://vainsoft.io/apps/api/update.php?app=vsfs&target=windows-x64&version=0.1.0&patch_algorithms=bsdiff)
confirmed `windows-x64` in its allowed targets. The vsFS request returned HTTP
404 with “No published releases were found for this app and target.” The
sibling vsExplorer feed uses versioned Windows ZIPs. No published Windows
vsFS package was available to verify end to end.

The GUI reads the Windows launcher product version. Older development
launchers without resources use the package version in
`crates/vsfs-fixture/Cargo.toml`. Both reported 0.1.0 in this workspace.
The optional startup check is off by default. A transaction records an
attempt before the request so a failure or a simultaneous launch does not
cause repeated automatic checks within 24 hours. Manual checks remain
available. Preferences and downloads use `config/updates` beside the app.

## Windows package contract

- Use `vsFS-<version>-windows-x64.zip` with three decimal version components.
  The maximum ZIP and setup sizes are each 128 MiB. All requests use
  fixed HTTPS paths at vainsoft.io without redirects, cookies or credentials.
  The fresh checksum endpoint should return the lowercase digest and LF.
- Get update accepts a VSAS preferred bsdiff format 1 patch with matching
  versions and digests. Keep the exact previous release ZIP in the cache.
  The bundled BSDIFF40 reader bounds output and control records and uses
  Python's bz2 library. An absent or invalid base, unsupported patch, failed
  transfer or failed reconstruction falls back to a complete ZIP. A failed
  fresh checksum check stops the download. Full download skips patches.
- Run setup requires explicit consent and rechecks the saved bytes and
  store checksum. The proposed Windows launch format is one self-contained
  `vsFS-Setup.exe` at the ZIP root or inside the same-named version folder
  as the ZIP stem. Other archives are download-only. No paths or supporting
  binaries from the archive are installed. Windows Authenticode must accept
  both the installed launcher and setup with identical signer certificates.
  Setup must report product name vsFS, the exact new product version and
  original filename vsFS-Setup.exe. A certificate rotation requires a
  separately trusted distribution. Unsigned development builds cannot
  launch updates.
- Finish syncing and unmount every drive before launching setup. The GUI
  checks for edited profiles, background work, running backends and pending
  files in saved or used HOT roots known to this session. It locks existing
  staging bindings and verifies staged bytes against receipts. Unconfirmed
  files, including local-only NFS writes, block handoff. Empty staged folders
  have no receipts and conservatively block handoff too, even if they are
  empty mirror directories. It cannot inventory
  unknown HOT roots from removed profiles in previous sessions.
- The updater only starts interactive setup, with no arguments, from a new
  directory after verification. It leaves the original installation and
  cached archives intact. The released installer must independently recheck
  busy state at install time, preserve settings and provide rollback. Installer
  behavior after handoff has not been tested.

## Verification

Run `python tests/windows_updates.py` on Windows with Tk and Python 3.11+.
Twelve tests passed with disposable data, including the Tk dialog, daily
throttling, feed restrictions, patch reconstruction and fallback, corruption,
unsafe archives, slow transfer timeouts, staging locks, empty staged folders,
receipts and unsigned Authenticode rejection.
The positive handoff mocked publisher acceptance and process creation.
Fifteen existing validation and cache tests also passed. A separate offline
debug build of the launcher exposed the expected Windows version resource.
The live check covered only the public feed. Successful publisher validation,
real release downloads, setup and rollback remain unverified.
