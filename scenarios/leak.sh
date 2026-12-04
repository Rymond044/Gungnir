#!/bin/bash
# Read-only plan by default. A future --run needs separate launch authorization.
# --pilot --run is a distinct short memory-contention check, not full С-1.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
exec python3 "$here/leak_isolated.py" "$@"
