# Portable vsFS links

A link names a saved volume and, optionally, an item beneath it. The same volume name must be configured on each device. A Mac might mount it at `~/Media`, while a Windows host might assign `V:\`. The link stays the same.

| Link | Target |
| --- | --- |
| `vsfs://Media/` | The drive root |
| `vsfs://Media/Projects/Clip.mov` | A selected file |
| `vsfs://Media%20Library/Clips/` | A folder |
| `vsfs://Caf%C3%A9%20Files%20%232/Notes%20%231.txt` | A name with non-ASCII characters, spaces and a literal number sign |

These are deep links. Use the mounted path for filesystem APIs. Treat the authority as a local label. Never send it to DNS, the NAS or the App Store. Links contain no account credentials, mount path, pairing details or HOT/COLD locations. They do reveal the volume and relative names, so share them accordingly.

## Mac

Use the link button beside the mounted path or **Edit → Copy vsFS Link** for a drive. **Edit → Copy Link to Item…** opens the item picker. Finder can also send selected files to **Services → Copy vsFS Link** when the service is enabled. Paste links as plain text. Opening a link to an ejected volume asks before mounting. A file or package is selected in Finder, never run. A folder opens in Finder.

```sh
macos/vsfs --volume "Media Library" link "Clips/Example.mov"
macos/vsfs resolve 'vsfs://Media%20Library/Clips/Example.mov'
open 'vsfs://Media%20Library/Clips/Example.mov'
```

## Windows

In the Windows client, **vsFS Links** accepts a link to reveal in Explorer. The drive controls also offer **Copy vsFS Link**, **Copy file link** and **Copy folder link**. **Register in Default apps…** offers the installed launcher to Windows. Choose vsFS for the `vsfs` protocol in Default apps if desired. Registration never overrides an existing user choice. Each machine needs the same saved label and its own working SMB access. The drive letters may differ.

For compatibility with both operating systems, use a volume name of at most 32 UTF-16 units. Use ordinary Windows-compatible filenames. Windows rejects reserved device names, trailing spaces and periods, and characters such as a question mark that may be valid in a Mac filename. See the [Windows codec](../vsfs_links.py) and [native Windows tests](../tests/windows_links.py).

The optional Mac interoperability test loads the Windows encoder and parser with the Win32 filesystem imports stubbed, then mounts a temporary local Mac drive. It verifies shared names in both directions and rejection of unsafe links. This check covers the URL format. Launching Explorer and registering a Windows handler are separate Windows checks.

```sh
python3 -B macos/Tests/links.py "$HOME/Applications/vsFS.app/Contents/MacOS/vsFS" --windows-codec
```

## Cross-platform rules

- Emit `vsfs://` followed by the volume name, then slash-separated path components. NFC-normalize and percent-encode each UTF-8 component independently. Leave only ASCII letters, digits, `-._~` unescaped. A root has a single trailing slash. Accept either case for the scheme and volume lookup.
- Parse the raw authority without DNS normalization, IDN conversion, shell expansion or filesystem path collapsing. Reject credentials, ports, query strings and fragments. Split before decoding. Decode exactly once. Preserve literal plus signs and percent sequences in names.
- Require exactly one saved volume and matching settings. Do not create profiles, connect arbitrary servers or trigger an administrator prompt directly from an incoming URL.
- Reject empty internal components, dot traversal, encoded slashes or backslashes, controls, NUL, colons and private metadata. Apply platform filename rules. Resolve only within the verified mounted volume. Refuse symlinks, reparse points, another filesystem or a leftover mount directory after eject.
- Reveal files in Finder or Explorer using a selection API. Never execute a file, shell string or secondary URL. Use OS registration for the installed app and preserve any existing handler selected by the user.
- Mac tests live in [links.py](../macos/Tests/links.py). The parser is [DriveLink.swift](../macos/App/DriveLink.swift).
