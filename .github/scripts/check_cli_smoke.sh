#!/usr/bin/env bash
# Fast end-to-end CLI smoke check in an isolated temporary work root.
set -euo pipefail

repo_root=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
cd "$repo_root"

tmp_dir=$(mktemp -d "${TMPDIR:-/tmp}/raser-cli-smoke.XXXXXX")
trap 'rm -rf "$tmp_dir"' EXIT

# Conda activation scripts (including Geant4 dataset hooks) read unset variables.
set +u
source env/setup_cvmfs.sh conda
set -u
export RASER_WORK_PATH="$tmp_dir/work"

raser --version
raser --help >/dev/null

project="$RASER_WORK_PATH/HPK-Si-PiN"
raser new --from HPK-Si-PiN "$project"
test -f "$project/field/config.json"
test -f "$project/signal/config.json"
test -f "$project/timeres/config.json"

raser status "$project/signal"
raser signal HPK-Si-PiN -s 1 --seed 1 --dry-run

# Solve the 1D HPK-Si-PiN electric and weighting fields via the public CLI.
raser field HPK-Si-PiN -iv -wf
test -f "$project/field/points.json"
python - "$project/field/points.json" "$project/field/nodes" <<'PY'
import json
import sys
from pathlib import Path

points = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
assert points, "field/points.json is empty"
nodes_dir = Path(sys.argv[2])
for name, row in points.items():
    node_json = nodes_dir / row["node"] / "node.json"
    assert node_json.is_file(), f"missing {node_json} for point {name}"
    record = json.loads(node_json.read_text(encoding="utf-8"))
    assert record.get("state") == "done", f"point {name} state={record.get('state')!r}"
PY

# Run a 1-event toy-MIP signal chain on the solved field to verify full stage wiring.
python - "$project/signal/config.json" <<'PY'
import json
import sys
from pathlib import Path

path = Path(sys.argv[1])
cfg = json.loads(path.read_text(encoding="utf-8"))
cfg["deposit"]["g4setup"] = {"name": "device_alone", "source": "toy/MIP"}
cfg["deposit"]["events_per_job"] = 1
cfg["deposit"]["plots"] = 0
cfg["current"]["plots"] = 0
cfg["digitizer"]["plots"] = 0
path.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
PY

raser signal HPK-Si-PiN -s 1 --seed 1
raser status "$project/signal"
python - "$project/signal/nodes/analysis" <<'PY'
import json
import sys
from pathlib import Path

results = sorted(Path(sys.argv[1]).glob("*/result.json"))
assert results, f"no analysis result.json under {sys.argv[1]}"
data = json.loads(results[0].read_text(encoding="utf-8"))
assert data, f"empty {results[0]}"
PY

echo "CLI smoke check passed."
