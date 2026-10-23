# Package one experiment without changing P2's code

This helper only reads existing scenario outputs. It does not start/stop devices,
run attacks, modify broker settings, change P2's scripts, or clear logs.

## After a scenario finishes

1. Stop the scenario, sensors, collector and broker so source files are stable.
2. Export the broker log with the existing collector to a fresh CSV filename.
3. Preview the package. From the project root, for the previously completed run:

```powershell
python .\broker\scripts\package_experiment.py --ground-truth .\broker\data\scenarios\20261023T133214Z-1e540b17.jsonl --events .\broker\data\scenario-1e540b17.csv --dry-run
```

4. If the selected files/run are correct, repeat without `--dry-run`:

```powershell
python .\broker\scripts\package_experiment.py --ground-truth .\broker\data\scenarios\20261023T133214Z-1e540b17.jsonl --events .\broker\data\scenario-1e540b17.csv
```

Use actual filenames for new runs. Add `--enforcement .\broker\data\enforcement.jsonl`
only when that audit is relevant. It is copied as full context, not labeled as
actions belonging exclusively to this scenario.

## Output

```text
runs/<run_id>/
  broker.log                  # FULL source log, may contain older runs
  events-context.csv          # FULL source CSV
  events.csv                  # approximate run time slice, all clients
  ground-truth.jsonl          # original scenario records
  enforcement-context.jsonl   # optional FULL audit
  settings.json               # settings, hashes, summary and limits
  README.txt
```

The helper refuses to overwrite a package, checks one completed run ID, hashes
source files to detect changes during packaging, and copies rather than moves
inputs. A failed write leaves `INCOMPLETE.txt`; do not treat that folder as a
complete package. Use a different `--output-root` for a new attempt.

Broker timestamps currently have whole-second precision. The event time slice
includes the start and end seconds conservatively, so boundary events can belong
to adjacent activity. It is not an exact per-phase labeling pipeline, and it
does not change Member 3/4 responsibilities. Raw context supports later review.

Keep packages locally or share reviewed evidence separately; do not accidentally
include generated `runs/` artifacts in a code-only commit. No shared `.gitignore`
or README changes are made by this feature. This addition uses separate filenames
to avoid overlapping edits with the P2 files currently committed; future branches
could still introduce their own conflicts.
