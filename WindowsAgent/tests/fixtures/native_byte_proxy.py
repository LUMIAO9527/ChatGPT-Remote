"""Synthetic raw stdio/TCP relay: mirrors the official proxy's byte contract."""
import argparse
import os
import socket
import sys
import threading
import time


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int)
    parser.add_argument("--stall", action="store_true")
    args = parser.parse_args()
    sys.stderr.write("synthetic-proxy-stderr-sentinel\n")
    sys.stderr.flush()
    if args.stall:
        time.sleep(60)
        return
    # Test fixtures contain no account or authentication material.
    with socket.create_connection(("127.0.0.1", args.port), timeout=5) as upstream:
        upstream.settimeout(None)

        def forward_input():
            try:
                while data := os.read(sys.stdin.fileno(), 65536):
                    upstream.sendall(data)
                upstream.shutdown(socket.SHUT_WR)
            except OSError:
                pass

        threading.Thread(target=forward_input, daemon=True).start()
        while data := upstream.recv(65536):
            view = memoryview(data)
            while view:
                view = view[os.write(sys.stdout.fileno(), view):]


if __name__ == "__main__":
    main()
