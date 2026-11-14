"""Let a supervising collector request a clean MQTT disconnect by closing stdin."""

import sys
import threading


def shutdown_event(parser):
    parser.add_argument("--stop-on-stdin-close", action="store_true",
                        help="Exit cleanly when the supervising process closes stdin")
    args = parser.parse_args()
    stopping = threading.Event()
    if args.stop_on_stdin_close:
        def watch():
            sys.stdin.read()
            stopping.set()
        threading.Thread(target=watch, daemon=True).start()
    return args, stopping
