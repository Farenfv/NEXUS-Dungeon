# SPDX-License-Identifier: MIT
"""Read selected NEXUS Dungeon data from a user-selected Windows loopback API."""
import argparse
from http.client import HTTPConnection, HTTPException
import json
import re
import sys

MAX_BYTES = 8 * 1024 * 1024


def loopback_port(origin: str) -> int:
    match = re.fullmatch(r"http://127\.0\.0\.1:([0-9]{1,5})/?", origin)
    if not match or not 1 <= (port := int(match[1])) <= 65535:
        raise argparse.ArgumentTypeError("use an explicit loopback origin: http://127.0.0.1:PORT")
    return port


def identifier(value: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", value):
        raise argparse.ArgumentTypeError("expected an identifier of 1 to 100 ASCII letters, digits, underscores or hyphens")
    return value


def get_json(port: int, path: str, shape: type) -> dict | list:
    connection = HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        connection.request("GET", path, headers={"Accept": "application/json"})
        with connection.getresponse() as response:
            if response.status != 200:
                raise ValueError(f"HTTP {response.status} from the local API")
            if response.length is not None and response.length > MAX_BYTES:
                raise ValueError("response exceeds 8 MiB")
            raw = response.read(MAX_BYTES + 1)
    except (OSError, HTTPException):
        raise ValueError("could not read the local API response; check the port and whether NEXUS is running") from None
    finally:
        connection.close()
    if len(raw) > MAX_BYTES:
        raise ValueError("response exceeds 8 MiB")
    try:
        data = json.loads(raw)
        json.dumps(data, allow_nan=False)  # Reject non-finite numbers, including exponent overflow.
    except (ValueError, RecursionError):
        raise ValueError("invalid JSON from the local API") from None
    if not isinstance(data, shape):
        raise ValueError("unexpected JSON shape from the local API")
    return data


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--origin", required=True, type=loopback_port, metavar="http://127.0.0.1:PORT")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("health", help="check service liveness")
    commands.add_parser("scenarios", help="list local scenarios")
    commands.add_parser("scenario", help="read one scenario").add_argument("scenario_id", type=identifier)
    status = commands.add_parser("status", help="read branch status")
    status.add_argument("adventure_id", type=identifier)
    status.add_argument("--message-id", type=identifier)
    args = parser.parse_args()
    if args.command == "health":
        path, shape = "/api/health", dict
    elif args.command == "scenarios":
        path, shape = "/api/scenarios", list
    elif args.command == "scenario":
        path, shape = f"/api/scenarios/{args.scenario_id}", dict
    else:
        path, shape = f"/api/adventures/{args.adventure_id}/status", dict
        if args.message_id is not None:
            path += f"?message_id={args.message_id}"
    try:
        print(json.dumps(get_json(args.origin, path, shape), indent=2))
    except ValueError as exc:
        print(f"nexus-local: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
