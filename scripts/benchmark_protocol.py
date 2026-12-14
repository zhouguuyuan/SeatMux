"""Protocol microbenchmark: a synthetic executor with the same event/tool round trips; it contacts no vendor and does not measure model generation speed."""
from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import sys
import tempfile
import time
from pathlib import Path

from seatmux import messages, sdk
from seatmux.models import RunResult
from seatmux.store import Store


async def synthetic(store, initial, reader, emit, *, receive_command=None, **kwargs):
    emit({"type": "ready", "protocol_version": 1, "account": "synthetic"})
    for index in range(initial["rounds"]):
        emit({"type": "text", "text": "x" * initial["text_bytes"]})
        emit({"type": "tool", "id": str(index), "name": "echo", "input": {"value": index}})
        command = await receive_command() if receive_command else json.loads(await reader.readline())
        if command != {"type": "tool_result", "id": str(index), "content": "synthetic"}:
            raise ValueError("synthetic benchmark tool results do not match")
    return RunResult(agent="synthetic", account="synthetic", status="success", response="synthetic")


async def subprocess_trial(initial, home):
    began = time.perf_counter()
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-P", str(Path(__file__).resolve()), "--worker", "--home", str(home),
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    process.stdin.write(json.dumps(initial).encode() + b"\n")
    await process.stdin.drain()
    ready = None
    count = 0
    try:
        while line := await asyncio.wait_for(process.stdout.readline(), 15):
            event = json.loads(line)
            count += 1
            if event["type"] == "ready":
                ready = time.perf_counter() - began
            if event["type"] == "tool":
                result = {"type": "tool_result", "id": event["id"], "content": "synthetic"}
                process.stdin.write(json.dumps(result).encode() + b"\n")
                await process.stdin.drain()
            if event["type"] == "done":
                assert event["response"] == "synthetic"
                break
        process.stdin.close()
        code = await asyncio.wait_for(process.wait(), 5)
        if code or ready is None:
            raise RuntimeError((await process.stderr.read()).decode())
        return {"ready_seconds": ready, "total_seconds": time.perf_counter() - began,
                "events": count}
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()


async def plugin_trial(initial, home):
    began = time.perf_counter()
    ready = None
    count = 0
    async with sdk.ModelSession(home=home) as session:
        await session.send(initial)
        while event := await asyncio.wait_for(session.receive(), 15):
            count += 1
            if event["type"] == "ready":
                ready = time.perf_counter() - began
            if event["type"] == "tool":
                await session.send({"type": "tool_result", "id": event["id"], "content": "synthetic"})
            if event["type"] == "done":
                assert event["response"] == "synthetic"
        await session.wait()
        assert session.completion_success and ready is not None
    return {"ready_seconds": ready, "total_seconds": time.perf_counter() - began,
            "events": count}


async def benchmark(args):
    initial = {"type": "start", "protocol_version": 1, "model": "synthetic",
               "prompt": "synthetic", "rounds": args.rounds, "text_bytes": args.text_bytes}
    results = {"subprocess_ndjson": [], "inprocess_plugin": []}
    original = sdk.execute_model
    sdk.execute_model = synthetic
    try:
        with tempfile.TemporaryDirectory(prefix="seatmux-protocol-benchmark-") as root:
            for index in range(args.samples):
                for label, operation in (("subprocess_ndjson", subprocess_trial),
                                         ("inprocess_plugin", plugin_trial)):
                    results[label].append(await operation(initial, Path(root) / f"{label}-{index}"))
    finally:
        sdk.execute_model = original
    for values in results.values():
        assert all(sample["events"] == 2 * args.rounds + 2 for sample in values)
    medians = {label: {key: statistics.median(sample[key] for sample in values)
                       for key in ("ready_seconds", "total_seconds")}
               for label, values in results.items()}
    return {"scope": "synthetic protocol/SQLite/tool roundtrip only; not model generation",
            "samples": args.samples, "rounds": args.rounds, "text_bytes_per_round": args.text_bytes,
            "seatmux_wrapper_processes_per_session": {"subprocess_ndjson": 1, "inprocess_plugin": 0},
            "medians": medians, "raw": results}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--home", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--samples", type=int, default=7)
    parser.add_argument("--rounds", type=int, default=16)
    parser.add_argument("--text-bytes", type=int, default=4096)
    args = parser.parse_args()
    if args.worker:
        messages.execute_model = synthetic
        store = Store(args.home)
        try:
            return asyncio.run(messages.serve(store))
        finally:
            store.close()
    if not 1 <= args.samples <= 30 or not 1 <= args.rounds <= 100 or not 1 <= args.text_bytes <= 65536:
        parser.error("samples=1–30, rounds=1–100, text-bytes=1–65536")
    print(json.dumps(asyncio.run(benchmark(args)), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
