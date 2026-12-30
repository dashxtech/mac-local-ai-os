# Making a release

The GitHub Actions workflows are in `.github/workflows/`:
- `tests.yml`: all tests on Linux, on every push to `main` or `ci/...` and on pull requests.
- `macos.yml`: the same tests on a Mac plus the launcher and scripts, on pull requests and by hand.
- `release.yml`: on version tags, or by hand for an existing tag.

1. Set the version in `mission-control/VERSION` and rename "Unreleased" in `CHANGELOG.md`.
2. Commit and push to `main`; wait for `tests.yml`, and run `macos.yml` by hand.
3. Build the disk image on the Mac with the signing certificate (`packaging/macos/README.md`).
4. Make a draft release with the new tag and attach the disk image as `Mac-Local-AI-OS.dmg`;
   the download link in the README uses it, so every release needs it. Then publish the draft.

The release workflow runs the tests, packs `mac-local-ai-os-<tag>.tar.gz` with `SHA256SUMS`,
signs a build attestation and adds the files to the release.
