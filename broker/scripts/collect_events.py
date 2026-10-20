"""Convert Mosquitto text logs to CSV events using only Python's standard library.

Examples (run from your project root):
  python broker/scripts/collect_events.py --input broker/logs/direct-test.log --output broker/data/events.csv
  python broker/scripts/collect_events.py --input broker/logs/direct-test.log --output broker/data/live.csv --follow

Output is overwritten at startup. Follow mode reads existing entries first, then
waits for new complete lines. Restart the collector after log rotation/truncation.
Only supported events become rows; other log lines are intentionally ignored.
"""

import argparse
import csv
from datetime import datetime, timezone
from pathlib import Path
import re
import time


FIELDS = ["timestamp", "timestamp_utc", "event_type", "client_id", "username",
          "topic", "qos", "retain", "payload_size", "outcome", "reason",
          "source_line"]
PREFIX = re.compile(r"^(\d+(?:\.\d+)?):\s+(.*)$")
CONNECTED = re.compile(r"New client connected from .* as (\S+) \((.*)\)\.$")
PUBLISH = re.compile(
    r"Received PUBLISH from (\S+) \(d\d+, q(\d+), r(\d+), m\d+, "
    r"'(.*)',\s*\.\.\. \((\d+) bytes\)\)$")
DISCONNECTED = re.compile(r"Client (\S+)(?: \[[^\]]+\])? disconnected(?:: (.*))?\.$")


class Parser:
    def __init__(self):
        self.users = {}

    def parse(self, line, line_number):
        match = PREFIX.match(line.strip())
        if not match:
            return None
        timestamp, message = match.groups()
        row = dict.fromkeys(FIELDS, "")
        row.update(timestamp=timestamp,
                   timestamp_utc=datetime.fromtimestamp(float(timestamp), timezone.utc).isoformat(),
                   source_line=line_number)

        match = CONNECTED.fullmatch(message)
        if match:
            client, details = match.groups()
            user = re.search(r"(?:^|,\s*)u'(.*)'$", details)
            # Replace stale identity if the client ID is reused.
            self.users[client] = user.group(1) if user else ""
            row.update(event_type="connect", client_id=client,
                       username=self.users[client], outcome="connected")
            return row

        match = PUBLISH.fullmatch(message)
        if match:
            client, qos, retain, topic, size = match.groups()
            row.update(event_type="publish_received", client_id=client,
                       username=self.users.get(client, ""), topic=topic,
                       qos=qos, retain=retain, payload_size=size,
                       outcome="observed")
            # Receipt is not proof of authorization or subscriber delivery.
            return row

        match = DISCONNECTED.fullmatch(message)
        if match:
            client, reason = match.groups()
            reason = reason or ""
            rejected = "not authorised" in reason.lower() or "not authorized" in reason.lower()
            if client in {"<unknown>", "<unknown client>", "null"}:
                client = ""
            row.update(event_type="connection_rejected" if rejected else "disconnect",
                       client_id=client,
                       # A rejection must not inherit an earlier client's identity.
                       username="" if rejected else self.users.get(client, ""),
                       outcome="rejected" if rejected else "disconnected", reason=reason)
            self.users.pop(client, None)
            return row

        # A new broker process invalidates all previously remembered connections.
        if re.match(r"mosquitto version .* starting$", message):
            self.users.clear()
        return None


def collect(input_path, output_path, follow=False):
    if input_path.resolve() == output_path.resolve():
        raise ValueError("Input and output must be different files.")
    if not input_path.is_file():
        raise FileNotFoundError(f"Log file not found: {input_path}")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    parser = Parser()
    count = 0
    line_number = 0
    # Direct Mosquitto logs are expected to be UTF-8/ASCII, not UTF-16
    # PowerShell transcripts. utf-8-sig also accepts an optional UTF-8 BOM.
    with input_path.open("r", encoding="utf-8-sig") as source, \
            output_path.open("w", encoding="utf-8", newline="") as target:
        writer = csv.DictWriter(target, fieldnames=FIELDS)
        writer.writeheader()
        target.flush()
        print(f"Writing {output_path} (existing output replaced)", flush=True)
        try:
            while True:
                position = source.tell()
                line = source.readline()
                if not line or (follow and not line.endswith("\n")):
                    if not follow:
                        break
                    source.seek(position)
                    time.sleep(0.25)
                    continue
                line_number += 1
                row = parser.parse(line, line_number)
                if row:
                    writer.writerow(row)
                    target.flush()
                    count += 1
        except KeyboardInterrupt:
            print("\nCollector stopped.")
    print(f"Wrote {count} events from {line_number} log lines.")
    return count


def main():
    arguments = argparse.ArgumentParser(description=__doc__,
                                        formatter_class=argparse.RawDescriptionHelpFormatter)
    arguments.add_argument("--input", required=True, type=Path, help="Direct Mosquitto log")
    arguments.add_argument("--output", required=True, type=Path, help="CSV to create/overwrite")
    arguments.add_argument("--follow", action="store_true", help="Read existing log, then follow new lines")
    args = arguments.parse_args()
    try:
        collect(args.input, args.output, args.follow)
    except (OSError, ValueError, UnicodeError) as error:
        arguments.exit(1, f"Error: {error}\n")


if __name__ == "__main__":
    main()
