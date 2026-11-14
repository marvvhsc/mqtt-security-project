# Repeatable broker setup

Run from the repository root on Windows. Install Mosquitto and Conda first.
Create the dedicated environment once, then activate it in each Python terminal:

```powershell
conda env create -f environment.yml
conda activate mqtt-security-project
python --version
```

The environment uses Python 3.12, Paho MQTT 2.1.0 and scikit-learn 1.7.2. Keep it activated for
the commands below; no separate virtual environment is needed.

## 1. Prepare files with the broker stopped

```powershell
python .\broker\scripts\setup_broker.py prepare
```

Creates the configuration with absolute paths derived from this checkout, creates
the log directory and uses `mosquitto_ctrl dynsec init` to prompt for a new admin
password only if the account database does not exist. Does not replace existing
configuration or credentials. An existing configuration with different effective
settings causes an error: inspect/update it manually rather than deleting it.

On another installation path, use `--mosquitto-dir 'D:/path/to/mosquitto'`.
The port defaults to 1885; supply `--port` to both setup stages if using another.
Do not prepare files while a broker is creating/modifying that same database.

## 2. Start the broker in Terminal 1

```powershell
& "C:\Program Files\mosquitto\mosquitto.exe" -c ".\broker\config\mosquitto-dynsec.conf" -v
```

Leave running. Listener is loopback only; this is a local unencrypted setup.

## 3. Provision accounts in Terminal 2

```powershell
python .\broker\scripts\setup_broker.py provision
```

Enter the existing admin password. New device accounts prompt for passwords
twice. Existing device passwords are preserved and are not checked by setup.

| Account | Role | Allowed publish | Allowed subscription and delivery |
|---|---|---|---|
| `test_sensor` | `temperature_publisher` | `home/livingroom/temp` | None |
| `humidity_sensor` | `humidity_publisher` | `home/livingroom/humidity` | None |
| `motion_sensor` | `motion_publisher` | `home/hallway/motion` | None |
| `smart_plug` | `smart_plug_actuator` | `home/livingroom/plug/state` | `home/livingroom/plug/set` |
| `home_controller` | `plug_controller` | `home/livingroom/plug/set` | `home/livingroom/plug/state` |

The controller is a separate non-admin account for plug commands and state updates.
It is not started by `devices/run_home.py`. Choose its password when first provisioned.
The device registry is descriptive; provisioning applies the broker permissions.

Setup inspects all targeted roles/accounts before making changes. It adds missing
roles, ACLs, accounts and assignments. A role with conflicting permissions, extra
client roles/groups, client-ID binding, disabled account, or permissive default
publish or subscribe policy stops provisioning for manual review. It does not silently enable
accounts, reset passwords, remove roles or alter default policy. Unrelated accounts
are left alone. It checks the resulting objects after provisioning.

If interrupted or a command fails, setup can be partially complete. Rerun to inspect
and continue; do not delete the account database. Existing matching objects are
skipped. This uses the same Dynamic Security API as the administrative tool,
with structured JSON replies rather than parsing terminal wording.

## 4. Verify actual behavior

Stop other sensor/scenario experiments, keep the broker running and use:

```powershell
python .\broker\scripts\verify_permissions.py
```

Enter the passwords for all four devices and `home_controller`. The check uses
unique client IDs and does not change accounts, roles or passwords. It publishes
test telemetry and ON/OFF commands, so run it separately from experiments.
It checks successful logins, allowed publishes, rejected sensor commands and
subscriptions, unrelated-topic rejection, command delivery to a plug test client,
and state delivery to the controller. It uses test clients, not the device simulators.
It does not test account disabling or recovery. The previously referenced
`test_device_isolation.py` is absent from this checkout.

To exercise the actual smart-plug simulator, start it in a separate terminal:

```powershell
python .\devices\smart_plug.py --password 'YOUR_PLUG_PASSWORD'
```

Publish commands as `home_controller` and observe the plug's `COMMAND RECEIVED`
and `RELAY SWITCHED` output. To check state delivery, subscribe as `home_controller`
to `home/livingroom/plug/state` before sending commands. Keep passwords local.
The automated integration test below also exercises actual simulator ON/OFF delivery.

## Automated regression checks

Policy and controller validation tests do not require a running broker:

```powershell
py -B -m unittest discover -s tests -v
```

Include a temporary broker with generated credentials to check fresh provisioning,
repeat provisioning/password preservation, all permission checks and actual
smart-plug ON/OFF responses:

```powershell
$env:MQTT_RUN_INTEGRATION = '1'
py -B -m unittest discover -s tests -v
Remove-Item Env:MQTT_RUN_INTEGRATION
```

This uses a temporary directory and an available loopback port. It does not use
or change the project's saved account database or its broker on 1885. Mosquitto
defaults to `C:/Program Files/mosquitto`; set `MOSQUITTO_DIR` for another location.

## Preview only

```powershell
python .\broker\scripts\setup_broker.py prepare --dry-run
python .\broker\scripts\setup_broker.py provision --dry-run
```

Prepare preview checks local installation/configuration; provision preview prints
the plan without connecting. Neither preview creates files or changes accounts.
Do not commit generated credential state or embed passwords in source code.
