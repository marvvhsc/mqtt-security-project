# mqtt-security-project

`NOTE: This README is still in the works and changes are to be made.`

**Current development uses Dynamic Security on port 1885.** The 1884 setup below is historical. See [the team plan](intial_team_plan.md) for main-broker setup and [the local traffic handoff](docs/local-traffic-handoff.md) for devices, scenarios and proposed ground-truth format.

Project Members:

1. Claine Flevia Gunawan (12412462)
2. Marvel Ang (12410132)
3. Dhana Kresnawijaya (TODO)
4. Vincent Ma (TODO)

Project and Environment Setup:

1. To set up this project correctly, download Mosquitto from the official page mosquitto.org/download and install it.
2. Create the project's Conda environment from the repository root with `conda env create -f environment.yml`, then run `conda activate mqtt-security-project` in each terminal used for Python scripts. This installs Python 3.12, Paho MQTT 2.1.0 and scikit-learn 1.7.2. Check the active interpreter with `python --version` and `python -c "import sys; print(sys.executable)"`. Python 3.12 accepts the timestamp precision used by the recording metadata.
3. Before getting started with the project, go to the folder `config` and configure `mosquitto.conf` to change the file paths according to the project's directory in your own computer. 
4. Because password files are encrypted and machine-specific, you should generate your local test passwords. In the project's terminal, run the following commands in order: `& "C:\Program Files\mosquitto\mosquitto_passwd.exe" -c ".\broker\config\passwords" temp_sensor`. Then, it will ask you to set a password for temp_sensor. `& "C:\Program Files\mosquitto\mosquitto_passwd.exe" ".\broker\config\passwords" home_controller`. Then, it will ask you to set a password for home_controller.
5. Come back to Powershell and run the following command under your project's directory to ensure the Mosquitto broker has been setup accordingly: `& "C:\Program Files\mosquitto\mosquitto.exe" -c ".\broker\config\mosquitto.conf" -v`. If the following outputs `Opening ipv4 listen socket on port 1884.` and `mosquitto version 2.1.2 running` are shown, the broker has been set up correctly.

## Repeatable broker setup

Use `broker/scripts/setup_broker.py` instead of manually recreating sensor accounts
and roles on each machine. See [setup instructions](docs/broker-setup.md).

1. With the broker stopped: `python .\broker\scripts\setup_broker.py prepare`
2. Start the Dynamic Security broker in another terminal.
3. Run `python .\broker\scripts\setup_broker.py provision` and enter local passwords.
4. Run the device-isolation test to check behavior.

Existing passwords are preserved. Conflicting settings stop setup for manual review.

## Offline detection and data collection

- [Train device and broker detectors](docs/detector-prototype.md) on the current prepared dataset.
- [Compare model inputs, alert cutoffs and results](docs/detector-results.md), including the Isolation Forest investigation.
- [Collect verified normal sessions](docs/normal-collection.md) and prepare new recording-safe splits.
- [Review the feature and cause-detection plan](docs/feature-and-cause-plan.md) for alert explanations and next steps.

Training and evaluation are offline prototypes. Cause attribution and automatic
detector-to-enforcement integration are not implemented. Generated models and
experiment outputs stay in the ignored `.local/` directory.
