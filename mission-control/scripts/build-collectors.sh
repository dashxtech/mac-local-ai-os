#!/bin/zsh
# Builds the small native sensor readers (Swift) for this Mac when the copies in
# the repository cannot run here (e.g. an Intel Mac, or a missing binary).
# Needs the Xcode Command Line Tools (xcode-select --install). Safe to run again.
set -euo pipefail
here="$(cd "$(dirname "$0")/.." && pwd)"          # mission-control/
c="$here/collectors"
arch="$(uname -m)"
ok() { print -P "%F{green}✓%f $1"; }
warn() { print -P "%F{yellow}!%f $1"; }

# binary : source, relative to collectors/
pairs=(
  "memory/stable-v1/memory-reader:memory/stable-v1/memory-reader.swift"
  "memory/stable-v1/process-memory-probe:memory/stable-v1/process-memory-probe.swift"
  "smc/stable-v2/smc-reader:smc/stable-v2/smc-reader.swift"
  "storage/stable-v1/storage-capacity-probe-v2:storage/stable-v1/storage-capacity-probe-v2.swift"
  "storage/stable-v1/storage-io-probe-v2:storage/stable-v1/storage-io-probe-v2.swift"
)

runs_here() {
  [[ -x "$1" ]] || return 1
  lipo -archs "$1" 2>/dev/null | tr ' ' '\n' | grep -qx "$arch"
}

built=0
for pair in "${pairs[@]}"; do
  bin="$c/${pair%%:*}"; src="$c/${pair##*:}"
  if runs_here "$bin"; then
    continue
  fi
  if ! command -v swiftc >/dev/null 2>&1; then
    warn "Sensor readers need building for $arch, but Swift is missing. Run: xcode-select --install"
    exit 0
  fi
  [[ -f "$src" ]] || { warn "Missing source $src"; continue; }
  swiftc -O -o "$bin.tmp" "$src" && mv "$bin.tmp" "$bin" && chmod +x "$bin"
  built=$((built + 1))
  ok "Built $(basename "$bin") for $arch"
done
(( built == 0 )) && ok "Sensor readers ready for $arch"
exit 0
