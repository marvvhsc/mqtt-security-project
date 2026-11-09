"""Request Mosquitto Dynamic Security account changes; no external Python packages.

Run from project root. Defaults target the isolated test broker on port 1885.
An accepted administration command is NOT proof of traffic being stopped.
Verify effects with a separate MQTT client, as in the manual tests.
"""

import argparse
from datetime import datetime, timezone
import getpass
import json
import os
from pathlib import Path
import subprocess
import sys


def load_request(args):
    if args.alert:
        if args.action or args.username:
            raise ValueError("Use either --alert or --action/--username, not both.")
        request = json.loads(args.alert.read_text(encoding="utf-8-sig"))
        if not isinstance(request, dict):
            raise ValueError("Alert must be a JSON object.")
        action, username = request.get("action"), request.get("username")
        reason = request.get("reason", "test alert")
    else:
        action, username, reason = args.action, args.username, args.reason
    if not isinstance(action, str) or action not in {"disable", "enable"}:
        raise ValueError("Action must be disable or enable.")
    if not isinstance(username, str) or not username.strip() or username.startswith("-"):
        raise ValueError("Supply a non-empty username that does not start with '-'.")
    if username not in args.allow_user:
        raise ValueError(f"Account {username!r} is not in --allow-user (default: test_sensor).")
    if username == args.admin_user:
        raise ValueError("Refusing to modify the administrator account.")
    if not isinstance(reason, str):
        raise ValueError("Reason must be text.")
    return action, username, reason


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--action", choices=["disable", "enable"])
    parser.add_argument("--username")
    parser.add_argument("--reason", default="manual controller test")
    parser.add_argument("--alert", type=Path, help="Local JSON request file")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=1885)
    parser.add_argument("--admin-user", default="admin")
    parser.add_argument("--allow-user", action="append", default=None,
                        help="Account controller may modify; repeat for multiple accounts")
    parser.add_argument("--ctrl", default=r"C:\Program Files\mosquitto\mosquitto_ctrl.exe")
    parser.add_argument("--audit", type=Path, default=Path("broker/data/enforcement.jsonl"))
    parser.add_argument("--timeout", type=float, default=15)
    parser.add_argument("--dry-run", action="store_true", help="Validate request without connecting")
    args = parser.parse_args()
    args.allow_user = args.allow_user or ["test_sensor"]
    try:
        action, username, reason = load_request(args)
        if not 1 <= args.port <= 65535 or args.timeout <= 0:
            raise ValueError("Port and timeout must be positive and valid.")
        if args.dry_run:
            print(f"DRY RUN: {action} account {username!r} on {args.host}:{args.port}; no change made.")
            return 0
        if not Path(args.ctrl).is_file():
            raise ValueError(f"Control tool not found: {args.ctrl}")
        # Open audit output before attempting a broker mutation.
        args.audit.parent.mkdir(parents=True, exist_ok=True)
        with args.audit.open("a", encoding="utf-8") as audit:
            password = os.environ.get("MOSQUITTO_ADMIN_PASSWORD")
            if not password:
                password = getpass.getpass("Dynamic Security admin password: ")
            if not password:
                raise ValueError("Admin password cannot be empty.")
            command = [args.ctrl, "-h", args.host, "-p", str(args.port),
                       "-u", args.admin_user, "-P", password,
                       "dynsec", "disableClient" if action == "disable" else "enableClient", username]
            record = dict(timestamp_utc=datetime.now(timezone.utc).isoformat(),
                          host=args.host, port=args.port, action=action,
                          username=username, reason=reason, status="requested")
            audit.write(json.dumps(record) + "\n")
            audit.flush()
            try:
                result = subprocess.run(command, capture_output=True, text=True,
                                        timeout=args.timeout, shell=False)
                output = (result.stdout + "\n" + result.stderr).replace(password, "[REDACTED]").strip()
                # Some control-tool responses may describe errors in text.
                error = result.returncode != 0 or any(
                    word in output.lower() for word in ["error", "not found", "not authorized", "not authorised"])
                record.update(status="command_failed" if error else "command_completed",
                              returncode=result.returncode, output=output)
            except subprocess.TimeoutExpired:
                # Broker may have applied the change before the response timed out.
                record.update(status="unknown", output="Timed out; check account state manually before retrying.")
            except OSError as exc:
                record.update(status="command_failed", output=str(exc).replace(password, "[REDACTED]"))
            record["completed_at_utc"] = datetime.now(timezone.utc).isoformat()
            audit.write(json.dumps(record) + "\n")
            audit.flush()
        print(f"{record['status']}: {action} {username}")
        if record.get("output"):
            print(record["output"])
        print(f"Audit: {args.audit}")
        if record["status"] == "command_completed":
            print("Verify the effect with a separate MQTT client; this records command completion only.")
            return 0
        return 1
    except (ValueError, OSError, EOFError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
