# Building the Mac disk image

`build-dmg.sh` makes `dist/Mac-Local-AI-OS-<version>.dmg`: the **Mac Local AI OS** app
next to an **Applications** shortcut (drag to install), signed with a Developer ID
Application certificate, notarized by Apple and stapled, so it opens without warnings.

```zsh
./packaging/macos/build-dmg.sh --unsigned    # test build, no certificate needed
./packaging/macos/build-dmg.sh               # release build
```

## What is inside

- `launcher/main.swift`: the app. On the first launch it runs the bundled `install.sh`
  (copied from the repo root at build time, the same file as the one-liner) as the user,
  installs the source that is packed into the app (`source.bundle`, the commit it was built from;
  later updates come from GitHub), shows progress and the full log (`~/Library/Logs/Mac Local AI OS/install.log`), and opens
  the setup wizard at http://127.0.0.1:8090 when the panel answers. When the background
  service (LaunchAgent `com.dashx.mac-local-ai-os`) already exists, it starts it if needed and
  opens the panel. Started straight from the disk image, it asks to drag it to Applications first.
- `launcher/Info.plist`: bundle id `com.dashxtech.mac-local-ai-os.app`, macOS 14+, Apple silicon.
- The icon is made from `mission-control/frontend/public/dashx-logo.svg` (or `ICON_PNG=...`).

## Settings (environment variables, never committed)

| Variable | Default |
|---|---|
| `DEVELOPER_ID_APP` | the only "Developer ID Application" identity in the keychain |
| `NOTARY_PROFILE` | `laios-notary` (from `xcrun notarytool store-credentials`) |
| `LAIOS_VERSION` | `mission-control/VERSION`, else `git describe` |
| `ICON_PNG` | rendered from the DashX logo |

## Releasing

1. Bump `mission-control/VERSION`, commit, tag `vX.Y.Z`, push.
2. `./packaging/macos/build-dmg.sh`
3. Create a GitHub release for the tag, attach both `.dmg` files (the versioned one and `Mac-Local-AI-OS.dmg`, which the one-click download link uses), paste the SHA-256 the script prints.

The source goes in with its git history, so build from a clone of the public repository.
The disk image never contains AI models: each user picks an engine and a model in the setup window.
