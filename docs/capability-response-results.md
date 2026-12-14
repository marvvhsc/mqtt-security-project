# Initial capability-response comparison

Run date: 14 December 2026. This is a small local functional comparison, not a
claim of detector effectiveness or general attack containment.

## Configuration

- Windows, Mosquitto 2.1.2, Python 3.12.14, Paho MQTT 2.1.0, MQTT v5 / QoS 1.
- Separate temporary broker, fresh random credentials, no usual database changes.
- Existing `devices/smart_plug.py` simulator, status heartbeat every 0.2 seconds.
- Three trials per response, alternating order, five fresh command attempts per
  trial, two-second status observation after applying the response/reconnecting.
- Controlled response request against `home_controller`; no ML/rule detector invoked.
- Target restricted capability: publish `OFF` to `home/livingroom/plug/set`.
- Preserved useful capability: receive `home/livingroom/plug/state`.
- Plug switched to ON before restriction; rejected OFF attempts must not reach
  command subscribers or change the observed state. Explicit recovery switches
  it OFF and verifies the controller receives that changed state.

Reproduce from a configured project environment:

```powershell
python .\broker\scripts\compare_restrictions.py --output .local/capability-study/response-comparison
```

Use a new `--output` directory if that directory already exists, or omit the
option for a unique generated directory. Timing and message counts can vary.

## Observed results

| Measure | Whole-account disable | Command-only restriction |
|---|---:|---:|
| Completed trials | 3 | 3 |
| Fresh command attempts rejected | 15 / 15 | 15 / 15 |
| Command deliveries observed while restricted | 0 | 0 |
| Target controller status messages in observation intervals | 0 | 27 |
| Independent observer status messages in those intervals | 30 | 27 |
| Other sensor publish-and-delivery checks passed | 9 / 9 | 9 / 9 |
| Explicit command/state recovery checks passed | 3 / 3 | 3 / 3 |
| Original controller connection disconnected | All trials | All trials |
| Controller could reconnect while restriction remained active | No | Yes |

Each selective trial also rejected a publish from an already-connected
post-restriction controller client. This extra check is excluded from the equal
15 fresh-attempt totals above. No sensor disconnections were observed during
the bounded checks, and the actual plug simulator remained running.

| Trial | Response | Rejected fresh attempts | Target status messages | Administration time (s) | First status after response/reconnect (s) |
|---|---|---:|---:|---:|---:|
| 1 | Whole account | 5 | 0 | 0.448247 | Unavailable while disabled |
| 1 | Command only | 5 | 9 | 1.114811 | 1.262819 |
| 2 | Command only | 5 | 9 | 0.782556 | 0.837521 |
| 2 | Whole account | 5 | 0 | 0.325973 | Unavailable while disabled |
| 3 | Whole account | 5 | 0 | 0.295319 | Unavailable while disabled |
| 3 | Command only | 5 | 9 | 0.925083 | 1.027168 |

Administration time includes subprocess startup and, for selective restriction,
policy inspection/verification. The first selective trial also creates the
deny role, so it has a different setup cost. These measurements do not establish
attack-to-containment latency or a statistically significant performance result.

## Interpretation

Both responses prevented the tested command capability. Selective restriction
allowed the affected account to reconnect and receive useful status reports,
while whole-account disabling denied all its access. However, Mosquitto role
changes also disconnected the controller, so the benefit was restored status
access after reconnecting, not interruption-free service. The selective command
also took longer to administer in these trials.

Leaving status access available leaves it available to an attacker with those
credentials too. This experiment therefore supports a narrow availability
benefit under an assumed command-abuse incident; it does not establish selective
restriction as universally safer. Account disabling remains necessary when all
access must be revoked.

There were no detector-generated alerts here. Detection quality, false-alarm
handling, automatic response selection, floods, retained messages, credential
repair and broader devices/attack classes were not evaluated. The response
mechanism uses existing Dynamic Security ACL features; this is an initial
comparison, not proof of global novelty.

## Verification and artifacts

All 25 repository tests passed, including both temporary-broker integration
tests (existing permissions/isolation test and the new capability comparison).
The original detector handoff and manual account enforcement tests still pass.

This run's full artifacts are in
`.local/capability-study/response-comparison/`: `results.json`, `results.csv`,
`summary.md`, `audit.jsonl`, `broker.log` and `plug.log`. `.local` is Git-ignored;
this results note preserves the measured summary for teammates, while they
can generate their own raw evidence with the command above.

See [the experiment guide](capability-response.md) for request/restore commands,
metric definitions, test instructions and the related-work references.
