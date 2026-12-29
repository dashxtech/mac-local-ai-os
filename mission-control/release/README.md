# Making a release

The GitHub Actions workflows are in `.github/workflows/`: `tests.yml` runs on every push
to `main` and on pull requests, `release.yml` on version tags.

1. Set the version in `mission-control/VERSION` and rename "Unreleased" in `CHANGELOG.md`.
2. Commit, then push a tag such as `v1.0.0`.

3. Build the disk image on the Mac with the signing certificate (`packaging/macos/README.md`)
   and attach it to the release as `Mac-Local-AI-OS.dmg`; the download link in the README uses it.

The workflow runs the tests, builds the app, packs `mac-local-ai-os-<tag>.tar.gz` with
`SHA256SUMS`, signs a build attestation and publishes the GitHub release.
