# MQTT security project

A local MQTT security prototype with four simulated devices: temperature,
humidity, motion and a smart plug. Broker logs become five-second traffic
summaries for rule-based and model-based detection.

## Project members

- Claine Flevia Gunawan (12412462)
- Marvel Ang (12410132)
- Dhana Kresnawijaya (12312032)
- Vincent Ma (12310504)

## Setup

Install Mosquitto and Conda. Run these commands from the repository root:

```powershell
conda env create -f environment.yml
conda activate mqtt-security-project
python --version
```

The environment uses Python 3.12, Paho MQTT 2.1.0 and scikit-learn 1.7.2.
Activate it in every terminal used for Python commands.

Follow the [broker setup guide](docs/broker-setup.md) to create accounts and
check permissions. The broker listens on this computer at `127.0.0.1:1885`.

## Guides

- [Final project report (PDF)](docs/CS315-Final-Project-Report.pdf)
- [Set up the broker](docs/broker-setup.md)
- [Record a traffic scenario and build features](docs/local-traffic-handoff.md)
- [Collect normal traffic and prepare training data](docs/normal-collection.md)
- [Train device and broker detectors](docs/detector-prototype.md)
- [Compare detection results and false alarms](docs/detector-results.md)
- [Compare command-only restriction with account blocking](docs/capability-response.md)
- [260-trial capability-restriction experiments and observations](experiments/README.md)
- [Add alert explanations and automatic response](docs/feature-and-cause-plan.md)

Detection currently runs on saved CSVs. Live detection and automatic response
are not connected. Keep generated recordings, models and results in `.local/`,
which Git ignores. Keep account passwords local.

An explicit response experiment now compares blocking the controller account
with restricting only its plug commands while preserving status access after
reconnection. Run `python broker/scripts/compare_restrictions.py` for a separate
temporary-broker comparison. This does not invoke a detector or change the usual
broker's accounts.
