# Storage Collector Stable V1

## Status

Development baseline for Local AI Mission Control.
Read-only macOS telemetry.
No root privileges required.
No persistent service installed.

## Components

- Native Swift IOKit storage I/O reader V2
- Native Swift Darwin filesystem capacity reader V2
- APFS topology normalization
- SSD SMART and NVMe normalization
- Directory allocation accounting
- Unified concurrent collector
- Regression and native fault tests

## Polling intervals

- Disk I/O: 2 seconds
- Filesystem capacity: 30 seconds
- APFS topology: 60 seconds
- SMART: 60 seconds
- Directory allocation: 300 seconds
- Unified JSON output: 2 seconds

## Usage

Single collection:

    /usr/bin/python3 -B -u collect.py

Continuous collection:

    /usr/bin/python3 -B -u collect.py --stream

Limited collection:

    /usr/bin/python3 -B -u collect.py --stream --samples 10

Regression tests:

    /usr/bin/python3 -B -u test_collect.py

Integrity verification:

    /usr/bin/shasum -a 256 -c SHA256SUMS

## Validation history

1160 successful checks across development stages.
Repeated regression runs excluded from cumulative count.
Unified regression suite: 65/65, passed twice.
Final device and shutdown validation: 38/38.
Five collector sections successfully integrated.
Graceful SIGTERM shutdown observed in 21.717 ms.
Continuous regression runs approximately 71 seconds each.

## Performance baseline

Full collection: approximately 236 ms.
Disk I/O collection: approximately 20 ms.
Capacity collection: approximately 12 ms.
APFS topology collection: approximately 215 ms.
SMART collection: approximately 112 ms.
Directory accounting: approximately 29 ms.
Output delivery: approximately 2.03 seconds.
These are observed measurements, not guarantees.

## Data semantics

Physical disks, APFS containers and volumes are separate.
Shared APFS capacity must not be summed across mounts.
Directory allocation is not unique physical block usage.
Nested directories are excluded from aggregate accounting.
The first I/O sample has no calculated interval.
Empty SD readers report unavailable I/O with no_media.
Missing metrics must remain null, not zero.
Cached samples include age and stale status.
Collection is not an atomic filesystem snapshot.

## Backend integration

Consume JSON Lines from stdout.
Use section sample_sequence to avoid repeated cache writes.
Track collector process sessions when deduplicating samples.
Do not treat repeated cached sections as new observations.
Preserve integer precision for counters and timestamps.
Raw full-stream storage would approach 1 GiB per day.
Retention and downsampling belong in the backend.

## Known limitations

- External SSD hotplug has not been physically tested.
- External SMART support depends on the device and bridge.
- Apple SMART word order and unit mapping remain provisional.
- SMART interpretation is not yet protocol-specific.
- Automatic SMART threshold alerts are not enabled.
- Directory paths are currently predefined.
- Cross-root hardlinks and APFS clones are not deduplicated.
- Stable disk identification across reconnects is pending.
- Cross-section inventory reconciliation is pending.
- Some malformed topology records can invalidate a section.
- Partial results can replace previously complete cached data.
- Blocking stdout and prolonged worker shutdown remain untested.
- Multi-hour stability and sustained load tests remain pending.
- Regression cadence tests assume normal host load.
- Regression suite pins the current collector source hash.
- No launchd integration or production deployment yet.

## External storage

Physical inventory is rediscovered periodically.
I/O availability depends on native driver support.
New devices require a baseline before calculating rates.
External model paths will be configured after installation.

## Release and rollback

This directory is a versioned development snapshot.
The parent working directory remains unchanged.
Future releases should use a new version directory.
Verify SHA256SUMS before activating a release.
The manifest detects accidental changes, not authenticity.
