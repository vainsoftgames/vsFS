# Mac updates through VainSoft App Store

Open **vsFS → Updates…** for the installed version, release notes, download size and update controls. The startup check defaults on. It makes one attempt per installed version per 24 hours when vsFS starts. Turn it off in Updates. A manual check is always available. Checking sends the public slug, platform, installed version and patch capability. The request contains no storage paths, file names, tokens or user credentials. An available release changes the sidebar Settings shortcut to **Update Available**.

## Feed and packages

The client follows the existing vsFluid and vsCode VainSoft App Store integrations. The [public update endpoint](https://vainsoft.io/apps/api/update.php?app=vsfs&target=mac-arm64&version=0.3.0&patch_algorithms=bsdiff) accepts `app=vsfs`, `target=mac-arm64`, the installed three-part version and `patch_algorithms=bsdiff`. The public feed returned HTTP 404 with no published release for the tested Mac target. The app displays this separately from an up-to-date installation or a network error. Run `macos/vsfs check-updates` to check from a terminal. See also [Windows updates](../docs/windows-updates.md).

- Serve a full `vsFS-<version>-mac-arm64.zip` up to 64 MiB. The signed, stapled `vsFS.app` is the only top-level item. The version in Info.plist matches the feed. Development profiles and test libraries do not belong in this ZIP.
- Use a strictly newer version. The client validates the slug, target, version, filename, byte count, SHA-256 and matching numeric download and checksum IDs. Only fixed endpoints under `https://vainsoft.io/apps/` are accepted. No redirects, cookies or stored credentials.
- A BSDIFF40 v1 patch requires the exact previous signed VSAS ZIP in Downloads. The source, patch and output hashes and lengths are checked. Patches are applied to an archive in a private temporary folder. A missing base or unsupported, damaged or unavailable patch falls back to the whole ZIP. **Full Download** skips the patch. A matching verified existing download is reused. An unrelated file with the same name is preserved.
- Every downloaded or reconstructed ZIP must match the fresh store digest and the app-specific Ed25519 publisher signature before it is saved. The ZIP comment contains `vsFS-v1:` followed by the Base64 signature over the ZIP with the comment length set to zero and the comment removed. The client marks downloaded archives with macOS quarantine and preserves it on extraction.
- **Install & Restart** requires user confirmation. The installer rechecks the download, application identifier, executable, version, Apple team, Developer ID signature and Gatekeeper approval. Clean drives served by the app eject normally before the update. Busy drives, unfinished writes, missing status, unindexed saves or a sync in progress block installation. An external process or privileged NFS drive needs a manual eject. A failed preparation reopens the ejected profiles.
- The old process must exit before its helper swaps the app with a verified sibling using an atomic exchange. If launch fails, the helper tries to swap back. If even that fails, the old bundle remains available in the staging directory. Successfully reopened instances restore previously active profiles by configuration fingerprint. HOT, COLD and profile files stay outside the app.

## Packaging

The publisher has a dedicated private key in `~/Library/Application Support/vsFS Release/update-signing.key` with mode 0600. Store a secure backup separately. Only its public key is in [ArchiveTrust.swift](App/ArchiveTrust.swift). Avoid replacing the key without a migration for installed clients. This key is independent of the VainSoft upload credential, the peer identities and Apple signing keys.

The Apple Development build in `macos/dist` is for provisioned Macs. It does not qualify for public updates. The following steps keep distribution, notarization and upload separate.

1. On Apple silicon with Xcode and Go 1.26 or later, prepare a **new local** directory name. From the project root, run the commands below. The check selects the team's valid Developer ID Application identity. The build signs the library before the app with hardened runtime and secure timestamps. It omits the development profile. It never submits the result for notarization or publication.

```sh
/bin/bash macos/Scripts/sign-distribution.sh --check
base="$(mktemp -d /private/tmp/vsfs-distribution-XXXXXXXX)"
VSFS_PEER=1 VSFS_SIGNING=developer-id /bin/bash macos/build.sh "$base/candidate"
```

2. Follow [Apple’s notarization instructions](https://developer.apple.com/documentation/security/notarizing-macos-software-before-distribution) with the ZIP in `$base/candidate`. After acceptance, [staple the ticket to the app](https://developer.apple.com/documentation/security/customizing-the-notarization-workflow) at `$base/candidate/vsFS.app`. Keep that exact bundle for the final archive.
3. Verify the stapled candidate, sign the store package and run the offline tests.

```sh
/bin/bash macos/Scripts/package-store.sh "$base/candidate/vsFS.app" "$base/store"
/bin/bash macos/Tests/updates.sh
```

The script verifies the bundle, signs the ZIP comment, reopens the produced archive, checks the extracted code and writes a SHA-256 sidecar. It has no publishing credentials or upload step. Use the signed output verbatim when preparing a store draft, including as the base or target of optional patches.

## Verification scope

The automated tests use ad hoc temporary applications, a process-only test signer, a real local BSDIFF40 reconstruction with the system patch tool, an isolated local drive and an isolated preference domain. They cover rejected metadata, damaged and misdirected downloads, preservation of other files, unsafe symlinks, the Developer ID gate, reversible bundle exchange, startup behavior and update refusal during an unsynced save. They do not authorize distribution, install a live release or modify Login Items. A full production restart still needs a published, signed and notarized release.
