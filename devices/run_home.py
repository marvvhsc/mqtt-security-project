"""Master Smart-Home Orchestrator: Launches all 4 simulated devices concurrently."""

import argparse
from pathlib import Path
import subprocess
import sys
import time


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1", help="Broker host")
    parser.add_argument("--port", type=int, default=1885, help="Broker port")
    parser.add_argument("--password", required=True, help="Default password for the devices")
    parser.add_argument(
        "--temp-pass", help="Custom password for temp_sensor (defaults to --password)"
    )
    parser.add_argument(
        "--humidity-pass", help="Custom password for humidity_sensor (defaults to --password)"
    )
    parser.add_argument(
        "--motion-pass", help="Custom password for motion_sensor (defaults to --password)"
    )
    parser.add_argument(
        "--plug-pass", help="Custom password for smart_plug (defaults to --password)"
    )
    args = parser.parse_args()

    # Determine passwords (fallback to shared password if custom not provided)
    p_temp = args.temp_pass or args.password
    p_hum = args.humidity_pass or args.password
    p_mot = args.motion_pass or args.password
    p_plug = args.plug_pass or args.password

    devices_dir = Path(__file__).resolve().parent

    # Define the 4 smart-home devices to launch
    device_specs = [
        ("Temperature Sensor", [
            sys.executable, str(devices_dir / "temp_sensor.py"),
            "--host", args.host, "--port", str(args.port), "--password", p_temp
        ]),
        ("Humidity Sensor", [
            sys.executable, str(devices_dir / "humidity_sensor.py"),
            "--host", args.host, "--port", str(args.port), "--password", p_hum
        ]),
        ("Motion Sensor", [
            sys.executable, str(devices_dir / "motion_sensor.py"),
            "--host", args.host, "--port", str(args.port), "--password", p_mot
        ]),
        ("Smart Plug", [
            sys.executable, str(devices_dir / "smart_plug.py"),
            "--host", args.host, "--port", str(args.port), "--password", p_plug
        ]),
    ]

    print("\n=======================================================", flush=True)
    print(" [SMART HOME STARTUP] Launching Ecosystem", flush=True)
    print(f" Target Broker: {args.host}:{args.port}", flush=True)
    print(" Press Ctrl + C at any time to shut down the entire home", flush=True)
    print("=======================================================\n", flush=True)

    processes = []
    try:
        # Launch each device in parallel
        for name, cmd in device_specs:
            proc = subprocess.Popen(cmd)
            processes.append((name, proc))
            print(f"[LAUNCHED] {name} (PID: {proc.pid})", flush=True)
            time.sleep(0.5)  # Stagger slightly for clean connection logs

        print("\n[ACTIVE] All smart-home devices are now online and running!\n", flush=True)

        # Monitor loop: check if any device crashed or stopped
        while True:
            for name, proc in processes:
                exit_code = proc.poll()
                if exit_code is not None:
                    print(f"\n[ALERT] {name} exited unexpectedly with code {exit_code}!", flush=True)
            time.sleep(1.0)

    except KeyboardInterrupt:
        print("\n\n[SHUTDOWN] Received Ctrl + C! Stopping all smart-home devices...", flush=True)
    finally:
        # Gracefully terminate all running child devices
        for name, proc in processes:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    proc.kill()
                print(f"[STOPPED] {name} cleanly disconnected.", flush=True)

        print("\n[SMART HOME OFFLINE] All devices shut down successfully.\n", flush=True)


if __name__ == "__main__":
    main()