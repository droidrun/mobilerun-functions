"""Hosted worker command line contract."""

import argparse
import asyncio
import contextlib
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any, cast

import mobilerun_core
from mobilerun_core.hitl import HitlDenied

from mobilerun_functions.cli.worker.parser import WorkerParser
from mobilerun_functions.errors import EntryError, InputError
from mobilerun_functions.function.entry import FunctionEntry
from mobilerun_functions.function.models.envelope import RunEnvelope
from mobilerun_functions.function.runner import FunctionRunner


def main(argv: list[str] | None = None) -> int:
    parser = WorkerParser(prog="mobilerun-functions")
    commands = parser.add_subparsers(dest="command", required=True, parser_class=WorkerParser)
    inspection = commands.add_parser("inspect")
    inspection.add_argument("path", type=Path)
    run = commands.add_parser("run")
    run.add_argument("path", type=Path)
    for flag in ("input-file", "result-file", "run-id", "state-file"):
        run.add_argument(f"--{flag}", required=True)
    run.add_argument("--attempt", required=True, type=_positive_int)
    run.add_argument("--mode", required=True, choices=("live", "dry_run", "verification"))
    run.add_argument("--device-id")
    run.add_argument("--dataset-file")
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return int(cast(str | int, exc.code))
    base_url = os.environ.get("MOBILERUN_BASE_URL")
    if base_url:
        os.environ["MOBILERUN_CLOUD_BASE_URL"] = base_url
    try:
        with contextlib.redirect_stdout(sys.stderr):
            entry = FunctionEntry.from_file(args.path)
            inspection_result = entry.inspect()
    except EntryError as exc:
        if args.command == "inspect":
            print(
                json.dumps(
                    {
                        "ok": False,
                        "error": {"code": "invalid_entry", "message": str(exc)},
                        "errors": [],
                        "warnings": [],
                    }
                )
            )
        else:
            print(str(exc), file=sys.stderr)
        return 3
    if args.command == "inspect":
        print(json.dumps(inspection_result, allow_nan=False))
        return 0
    try:
        raw = json.loads(Path(args.input_file).read_text())
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        print(f"invalid input file: {exc}", file=sys.stderr)
        return 64

    async def execute() -> RunEnvelope:
        runner = FunctionRunner(entry, run_id=args.run_id)
        async with contextlib.AsyncExitStack() as stack:

            async def connect() -> mobilerun_core.AsyncDevice:
                client = await stack.enter_async_context(
                    mobilerun_core.AsyncMobilerun(
                        bearer=os.environ.get("MOBILERUN_API_KEY"),
                        base_url=os.environ.get("MOBILERUN_BASE_URL"),
                        hitl_gate=_gate,
                    )
                )
                return await client.connect(args.device_id, backend="cloud", humanize=False)

            return await runner.run(raw, connect=connect if args.device_id else None)

    try:
        envelope = asyncio.run(execute())
        code = 0 if envelope.ok else 1
    except InputError as exc:
        envelope = RunEnvelope.failed("invalid_input", str(exc))
        code = 2
    except (Exception, SystemExit) as exc:
        envelope = RunEnvelope.failed("run_failed", f"run raised {type(exc).__name__}")
        code = 1
    result_path = Path(args.result_file)
    temp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=result_path.parent, delete=False
        ) as file:
            temp_path = file.name
            file.write(RunEnvelope.serialize(envelope.to_json()))
        os.replace(temp_path, result_path)
    except OSError:
        print("failed to write result file", file=sys.stderr)
        return 64
    finally:
        if temp_path and os.path.exists(temp_path):
            os.unlink(temp_path)
    return code


async def _gate(action: str, args: dict[str, Any]) -> None:
    if action == "device.tap_element":
        return
    if (
        action == "device.install_app"
        and isinstance(args.get("source"), mobilerun_core.AppIdentity)
        and args.get("reinstall") is False
    ):
        return
    raise HitlDenied(
        action,
        reason=(
            "not allowed in Functions runs; only tap_element and "
            "installs by app identifier (AppIdentity) without reinstall from the device owner's "
            "app library or the Mobilerun store are approved"
        ),
    )


def _positive_int(value: str) -> int:
    try:
        result = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be an integer >= 1") from exc
    if result < 1:
        raise argparse.ArgumentTypeError("must be an integer >= 1")
    return result
