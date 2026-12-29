# Sensor collectors

Small helper programs that read this Mac's sensors. The backend starts them
(`backend/app/services/native.py`), reads their JSON output and restarts them when
they stop. Everything is read-only and nothing leaves the Mac.

| Folder | What it reads | Needs |
|---|---|---|
| `memory/stable-v1` | unified memory, compression, swap, memory of the AI programs | nothing |
| `smc/stable-v2` | temperatures and fans (AppleSMC) | nothing |
| `storage/stable-v1` | disk activity, free space, APFS volumes, SSD health (SMART) | nothing |
| `powermetrics/stable-v2` | CPU, GPU and Neural Engine power, core activity | one-time setup, see below |

The Swift readers are included as ready programs for Apple silicon, next to their
source. `scripts/build-collectors.sh` builds them on this Mac when the included ones
cannot run. To build them all yourself, delete the programs (the files without an
extension) and run the script again.

## Power readings

macOS gives power readings only to an administrator. This one-time setup lets your user
run one read-only `powermetrics` command, with fixed options, without a password:

```sh
sudo mission-control/scripts/install-power-readings.sh
```

Without it everything else works; only the power and electricity numbers stay empty.
Remove it with `sudo rm /etc/sudoers.d/mission-control-powermetrics`.

## Notes

* Apple does not document the SMC sensor names. On a new Mac model the app detects the
  sensors itself, so labels are a best guess.
* Combined chip power is not the power drawn from the wall; the app adds a fixed estimate
  for the rest of the Mac.
* `SHA256SUMS` in each folder detects accidental changes: `shasum -a 256 -c SHA256SUMS`.
