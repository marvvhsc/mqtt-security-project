# Repeatable broker setup

Run from the repository root on Windows. Install Mosquitto and Python first.
Provisioning requires Paho 2.x:

```powershell
python -m pip install "paho-mqtt>=2,<3"
```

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

| Account | Role | Allowed publish |
|---|---|---|
| `test_sensor` | `temperature_publisher` | `home/livingroom/temp` |
| `humidity_sensor` | `humidity_publisher` | `home/livingroom/humidity` |

Setup inspects all targeted roles/accounts before making changes. It adds missing
roles, ACLs, accounts and assignments. A role with conflicting permissions, extra
client roles/groups, client-ID binding, disabled account, or permissive default
publish policy stops provisioning for manual review. It does not silently enable
accounts, reset passwords, remove roles or alter default policy. Unrelated accounts
are left alone. It checks the resulting objects after provisioning.

If interrupted or a command fails, setup can be partially complete. Rerun to inspect
and continue; do not delete the account database. Existing matching objects are
skipped. This uses the same Dynamic Security API as the administrative tool,
with structured JSON replies rather than parsing terminal wording.

## 4. Verify actual behavior

Stop other sensor/scenario experiments, keep the broker running and use:

```powershell
python .\broker\scripts\test_device_isolation.py
```

Setup verifies policy structure. The isolation test separately verifies broker
acceptance, disconnection, denied reconnect and recovery. Use known device
passwords; setup does not recover or reset existing ones.

## Preview only

```powershell
python .\broker\scripts\setup_broker.py prepare --dry-run
python .\broker\scripts\setup_broker.py provision --dry-run
```

Prepare preview checks local installation/configuration; provision preview prints
the plan without connecting. Neither preview creates files or changes accounts.
Do not commit generated credential state or embed passwords in source code.
