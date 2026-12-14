# Restrict commands while preserving status access

This is the broker experiment for research option 2. It compares two explicit
responses to the **same assumed suspicious controller activity**:

| Response | Send ON/OFF commands | Connect and read plug status |
|---|---|---|
| Disable `home_controller` | Blocked | Blocked until enabled |
| Restrict `plug_commands` | Blocked | Allowed after reconnecting |

The question is: **For this command-abuse scenario, can a narrower restriction
prevent commands while preserving a useful function of the affected account?**
This studies a security/availability tradeoff. Fine-grained MQTT access control
already exists; this implementation alone does not establish a new method.

## 1. Run the comparison

Use the project Python environment with Paho MQTT 2.1.0 and install Mosquitto.
From the repository root, in **one terminal**:

```powershell
python .\broker\scripts\compare_restrictions.py
```

You do not need to start the usual broker or enter its passwords. The runner:

1. Starts a separate temporary broker on a free loopback port.
2. Creates fresh temporary accounts with random passwords.
3. Runs the existing `devices/smart_plug.py` simulator with frequent status reports.
4. Demonstrates that the controller can send a command and receive the resulting state.
5. Applies each response, then tries commands with fresh connections.
6. Checks that commands do not reach a broker subscriber and the plug remains ON.
7. Measures status delivery to the affected controller and an independent observer.
8. Checks temperature, humidity and motion messages using the same sensor connections.
9. Explicitly restores access and verifies command/state delivery again.
10. Stops the temporary broker and deletes its account database.

Defaults are three trials per response, five fresh command attempts per trial,
and a two-second status observation per trial. Order alternates between trials.
There is also one connected-client publish rejection check per selective trial;
the `blocked_attempts` metric counts only the equal fresh-connection attempts.
All commands in this experiment use QoS 1 and `retain=False`.

For a shorter check:

```powershell
python .\broker\scripts\compare_restrictions.py --repeats 1 --attempts 3 --observation-seconds 1
```

Use `--mosquitto-dir 'D:/path/to/mosquitto'` for another installation folder.
`--output .local/capability-study/my-check` chooses a **new** result directory;
existing directories are refused. The default creates a unique directory.

## 2. Read the results

The printed output identifies the new directory under `.local/capability-study/`.
Open its `summary.md` first.

The [initial recorded comparison](capability-response-results.md) preserves
the first three-trial results for teammates and presentation preparation.

| File | Purpose |
|---|---|
| `results.csv` | One row per response/trial; useful for a presentation table |
| `results.json` | Same measured results with experiment scope |
| `summary.md` | Aggregated table and interpretation limits |
| `audit.jsonl` | Requested responses, administrative outcomes and role verification |
| `broker.log` | Temporary broker's connections, publishes, denials and delivery records |
| `plug.log` | Existing simulator's command handling and state reports |
| `INCOMPLETE.txt` | Present if execution did not finish; do not treat partial results as a pass |

Important measurements:

- `blocked_attempts`: fresh command attempts with explicit CONNACK 135 (whole
  account) or PUBACK 135 (command-only) rejection. This is a functional check,
  not an attack-volume benchmark.
- `command_deliveries_while_restricted`: deliveries to an independent subscriber
  on the command topic during the tested interval; a successful run requires zero.
- `target_status_messages`: useful state reports received by the affected
  controller during an equal-length observation after the response/reconnect.
- `reference_status_messages`: state reports seen by a separate admin observer,
  to check the plug continued producing data even when the target could not read it.
- `innocent_sensor_deliveries`: one verified publish-and-delivery for each of
  the other three sensors per trial. This is a bounded continuity check.
- `administration_seconds`: time to complete the response CLI, including Python
  startup and policy checks. **Not** detection or attack-to-containment latency.
- `status_access_recovery_seconds`: response invocation to the first status after
  an explicit test-client reconnect. Empty for a disabled account.
- `recovery_verified`: the explicit restore/enable was followed by a command
  reaching the real plug simulator and the controller receiving its changed state.

Mosquitto 2.1.2 disconnects the target when adding or removing a role. Therefore,
**selective restriction still causes an interruption**. The benefit under study
is that the account stays enabled and can reconnect with status access. Clients
must reconnect and resubscribe; the test does this explicitly. Do not describe
it as uninterrupted communication or a production automatic reconnect service.

## 3. Apply a restriction to the usual local broker

This section changes the running broker's policy. Use it only for an intentional
demo; the comparison above needs no changes to that broker.

Keep the normal broker running in Terminal 1. In Terminal 2, preview the request:

```powershell
python .\broker\scripts\restrict_capability.py --action restrict --username home_controller --capability plug_commands --dry-run
```

The preview validates the request only. It does not connect, inspect permissions,
write an audit record, or prove the broker will accept the change.

To apply it, run without `--dry-run` and enter the admin password:

```powershell
python .\broker\scripts\restrict_capability.py --action restrict --username home_controller --capability plug_commands
```

To restore the command capability:

```powershell
python .\broker\scripts\restrict_capability.py --action restore --username home_controller --capability plug_commands
```

Restore only removes this tool's deny-role assignment. It does not enable a
disabled account, change passwords, or restore permissions removed by someone
else. Reconnect clients after either role change. Restore before running normal
provisioning/permission checks: those intentionally reject unexpected roles or
expect commands to be allowed.

`--port` selects a different local port. Default is 1885. Audit output defaults
to `.local/capability-response/audit.jsonl`; override it with `--audit`.

## 4. Request interface and enforcement behaviour

The separate `--alert` interface accepts this explicit request:

```json
{
  "action": "restrict",
  "username": "home_controller",
  "capability": "plug_commands",
  "reason": "Controlled command-abuse response experiment"
}
```

It refuses generic `disable` alerts, other accounts and arbitrary topics.
The current detector handoff monitors registered device accounts, not this
controller. **There is no automatic detector-to-capability mapping yet.**
An abnormal temperature score is not evidence to restrict the controller.
Detection selection remains separate from this response experiment.

The tool first checks deny defaults, the expected `plug_controller` base role,
and the absence of unexpected group/role grants. It adds a separate role named
`response_deny_plug_commands` at priority 100000. Its only ACL is:

```text
publishClientSend home/livingroom/plug/set deny
```

The higher-priority deny takes precedence over the base command allow, while
the original subscribe/receive grants for `home/livingroom/plug/state` remain.
The shared base role is never edited. Conflicting priorities or policies stop
the operation. Repeating an already-applied restriction/restore is a no-op.
Audit status `policy_verified` means the role configuration was checked, not
that actual traffic effects were measured. Use the comparison for that evidence.
An interrupted or timed-out operation may be partial; inspect the audit and
broker policy before retrying. Run one administrator experiment at a time.

## 5. What can be claimed at the presentation

After a completed run, use the actual counts from `summary.md` and explain:

> We compared whole-account disabling with a command-only restriction. Both
> prevented the tested controller commands. The narrower restriction allowed
> the same account to reconnect and continue receiving plug status. We also
> verified other sensor deliveries and explicit recovery.

Limitations to state:

- Response requests are deliberately injected; this does not evaluate detector
  accuracy, false alarms, automatic response selection or a continuous protection loop.
- An attacker holding the controller credentials can also retain status access.
  This preserves availability at the cost of leaving that access available.
- This contains the tested command capability, not every possible misuse of the
  account. Full disabling remains appropriate when all access must be revoked.
- Previously accepted commands are not rolled back. The test uses fresh,
  non-retained messages; queued/retained-command recovery is not evaluated.
- The simulator, loopback network and short repetitions limit generalization.
  A successful run does not prove protection against floods or stolen admin access.
- Explicit restore demonstrates permissions working again; it does not repair
  a compromised device or invalidate stolen credentials.

## Verification and references

Broker-free tests:

```powershell
python -B -m unittest discover -s tests -p test_capability_restriction.py -v
```

To include the isolated live comparison:

```powershell
$env:MQTT_RUN_INTEGRATION = '1'
python -B -m unittest discover -s tests -p test_capability_restriction.py -v
Remove-Item Env:MQTT_RUN_INTEGRATION
```

The [official Dynamic Security documentation](https://mosquitto.org/documentation/dynamic-security/)
describes ACL events and priority ordering. The
[Mosquitto 2.1.2 role-change implementation](https://github.com/eclipse-mosquitto/mosquitto/blob/v2.1.2/plugins/dynamic-security/clients.c)
queues target disconnections in both `addClientRole` and `removeClientRole`.
[RESFIT (2021)](https://www.mdpi.com/2079-9292/10/15/1840) is relevant prior work
on reputation/security monitoring, MQTT filtering and command authorization;
topic-level restriction itself should not be presented as globally novel.
