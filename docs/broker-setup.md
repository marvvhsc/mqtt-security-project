# Set up the local broker

Install Mosquitto and create the Conda environment using the
[README setup steps](../README.md#setup). Run commands from the repository root
with `mqtt-security-project` activated.

The default Mosquitto folder is `C:/Program Files/mosquitto`.
The default broker address is `127.0.0.1:1885`.

Use `broker/config/mosquitto-dynsec.conf`. Accounts, password hashes and role
permissions are stored in `dynamic-security.json` and managed through Dynamic
Security. The original port-1884 configuration and its separate `acl` and
`passwords` files have been removed; they remain available in Git history.

## 1. Prepare the files

Stop the broker before running:

```powershell
python broker/scripts/setup_broker.py prepare
```

This creates the broker configuration and, on first setup, asks for an admin
password. Existing accounts and passwords are kept. Conflicting settings stop
setup so they can be reviewed.

For another installation folder, add `--mosquitto-dir 'D:/path/to/mosquitto'`.
For another port, use the same `--port` with prepare, provision and permission checks.

## 2. Start the broker

In Terminal 1:

```powershell
& "C:/Program Files/mosquitto/mosquitto.exe" -c broker/config/mosquitto-dynsec.conf -v
```

Use the executable in your installation folder if it differs. Leave this terminal
running. This broker accepts local connections and uses unencrypted MQTT.

## 3. Create the device accounts

In Terminal 2:

```powershell
python broker/scripts/setup_broker.py provision
```

Enter the admin password. New accounts prompt for their passwords twice.
Existing passwords stay unchanged.

| Account | Can publish to | Can subscribe to and receive |
|---|---|---|
| `test_sensor` | `home/livingroom/temp` | None |
| `humidity_sensor` | `home/livingroom/humidity` | None |
| `motion_sensor` | `home/hallway/motion` | None |
| `smart_plug` | `home/livingroom/plug/state` | `home/livingroom/plug/set` |
| `home_controller` | `home/livingroom/plug/set` | `home/livingroom/plug/state` |

The controller is a separate account for sending plug commands and reading its
state. It is not started by `devices/run_home.py`.

Setup checks all five accounts before making changes. It creates missing roles
and accounts, but stops for conflicting permissions or disabled accounts.
If interrupted, rerun it to continue. Do not delete the account database.

## 4. Check permissions

Stop other experiments, keep the broker running, then run:

```powershell
python broker/scripts/verify_permissions.py
```

Enter all five account passwords. The check sends test messages and ON/OFF
commands. It verifies logins, allowed topics, rejected topics, and command/state
delivery using test clients. It does not disable accounts or run the simulators.

## Automated checks

Policy checks run without a broker:

```powershell
python -B -m unittest discover -s tests -v
```

To also test a temporary broker, the real plug simulator, account blocking and
recovery:

```powershell
$env:MQTT_RUN_INTEGRATION = '1'
python -B -m unittest discover -s tests -v
Remove-Item Env:MQTT_RUN_INTEGRATION
```

The live test creates temporary accounts on a separate local port. It leaves the
saved broker database alone. `MOSQUITTO_DIR` selects another installation folder,
but the account-blocking step currently still looks for `mosquitto_ctrl.exe`
under `C:/Program Files/mosquitto`.

To preview setup without creating files or changing accounts:

```powershell
python broker/scripts/setup_broker.py prepare --dry-run
python broker/scripts/setup_broker.py provision --dry-run
```
