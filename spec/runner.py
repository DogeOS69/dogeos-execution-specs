"""Check immutable execution fixtures or capture results for review."""

import argparse
from collections import defaultdict
import fnmatch
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile

from . import protocol as wire
from .protocol import SpecError


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SUITE = ROOT / "fixtures"
REFERENCE = ROOT / "target" / "debug" / "dogeos-reference"
CANDIDATES = ROOT / "candidates"
FORMAT = "dogeos-execution-fixtures"
NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
CASE_ID = re.compile(r"[a-z0-9]+(?:[-.][a-z0-9]+)+")
FILE = re.compile(r"cases/[a-z0-9]+(?:-[a-z0-9]+)*\.json")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def pattern(regex):
    def validate(value, at):
        if not isinstance(value, str) or not re.fullmatch(regex, value):
            raise SpecError(f"{at}: invalid value {value!r}")

    return validate


sha256 = pattern(r"[0-9a-f]{64}")


def baseline(value, at):
    wire.shape(value, {
        "repository": pattern(r"https://[A-Za-z0-9./_-]+"),
        "tag": pattern(r"[A-Za-z0-9./_-]+"),
        "commit": pattern(r"[0-9a-f]{40}"),
        "upstream_lock_sha256": sha256,
        "adapter_lock_sha256": sha256,
    }, at)


def manifest_file(value, at):
    wire.shape(value, {"path": pattern(FILE), "sha256": sha256, "cases": wire.u64}, at)


def load_suite(root):
    manifest_raw = (root / "manifest.json").read_bytes()
    manifest = wire.decode(manifest_raw, "manifest.json")
    wire.shape(manifest, {"format": wire.choice((FORMAT,)), "version": wire.version,
                          "baseline": baseline, "files": wire.items(manifest_file)}, "manifest")
    seen_files = set()
    cases = {}
    for entry in manifest["files"]:
        path = entry["path"]
        if path in seen_files:
            raise SpecError(f"duplicate manifest path {path}")
        seen_files.add(path)
        data = (root / path).read_bytes()
        if digest(data) != entry["sha256"]:
            raise SpecError(f"{path}: SHA-256 mismatch")
        group = wire.decode(data, path)
        wire.shape(group, {"version": wire.version, "cases": wire.array}, path)
        if not group["cases"] or len(group["cases"]) != entry["cases"]:
            raise SpecError(f"{path}: empty case group or manifest count mismatch")
        for index, case in enumerate(group["cases"]):
            at = f"{path}#{index}"
            wire.shape(case, {"id": pattern(CASE_ID), "request": wire.request,
                              "expected": lambda _, __: None}, at)
            case_id = case["id"]
            if case_id in cases:
                raise SpecError(f"duplicate case ID {case_id}")
            wire.result(case["expected"], case["request"], f"{case_id}.expected")
            cases[case_id] = (path, case)
    if not cases:
        raise SpecError("empty suite")
    existing_files = {
        path.relative_to(root).as_posix() for path in (root / "cases").rglob("*.json")
    }
    if existing_files != seen_files:
        raise SpecError(f"fixture files absent from manifest: {sorted(existing_files - seen_files)}")
    return manifest, digest(manifest_raw), cases


def select(cases, filter_pattern):
    filtered = [(path, case) for case_id, (path, case) in cases.items()
                if fnmatch.fnmatchcase(case_id, filter_pattern)]
    if not filtered:
        raise SpecError(f"no matching cases for filter {filter_pattern!r}")
    return filtered


def adapter_command(command):
    if command is None:
        command = [str(REFERENCE)]
    if not command:
        raise SpecError("--adapter requires a command")
    executable = shutil.which(command[0])
    if executable is None:
        raise SpecError(f"adapter executable missing or not executable: {command[0]}")
    return [str(Path(executable).resolve()), *command[1:]]


def execute(command, request, timeout, workdir):
    payload = json.dumps(request, separators=(",", ":")).encode("utf-8")
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, cwd=workdir, start_new_session=True) as child:
        try:
            stdout, stderr = child.communicate(payload, timeout=timeout)
        except subprocess.TimeoutExpired as error:
            # Wrappers can leave children holding stdout/stderr after the wrapper exits.
            # Terminate the entire process group before reaping the direct child.
            try:
                os.killpg(child.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            child.wait()
            raise SpecError(f"adapter timed out after {timeout:g}s") from error
        if child.returncode != 0:
            diagnostic = stderr.decode("utf-8", "replace").strip()[-2000:]
            raise SpecError(f"adapter exited {child.returncode}: {diagnostic}")
    response = wire.decode(stdout, "adapter stdout")
    wire.response(response, request, "adapter response")
    return response["result"]


def mismatch(expected, actual, path="$"):
    """Locate the first difference without comparing a projection of the result."""
    if isinstance(expected, dict) and isinstance(actual, dict):
        for key in sorted(expected.keys() | actual.keys()):
            at = f"{path}.{key}"
            if key not in expected or key not in actual:
                return f"{at}: missing from {'expected' if key not in expected else 'actual'}"
            diff = mismatch(expected[key], actual[key], at)
            if diff is not None:
                return diff
    elif isinstance(expected, list) and isinstance(actual, list):
        if len(expected) != len(actual):
            return f"{path}: expected {len(expected)} entries, got {len(actual)}"
        for index, (left, right) in enumerate(zip(expected, actual)):
            diff = mismatch(left, right, f"{path}[{index}]")
            if diff is not None:
                return diff
    elif expected != actual or type(expected) is not type(actual):
        return f"{path}: expected {repr(expected)[:180]}, got {repr(actual)[:180]}"
    return None


def write_json(path, obj):
    raw = (json.dumps(obj, indent=2, ensure_ascii=True) + "\n").encode("utf-8")
    with path.open("xb") as stream:
        stream.write(raw)
    return digest(raw)


def canonical_result(value):
    if isinstance(value, dict):
        return {key: canonical_result(value[key]) for key in sorted(value)}
    if isinstance(value, list):
        return [canonical_result(item) for item in value]
    return value


def write_suite(destination, provenance, groups):
    """Write a suite into an already reserved, empty directory."""
    (destination / "cases").mkdir()
    files = []
    for path, cases in sorted(groups.items()):
        sha = write_json(destination / path, {"version": wire.VERSION, "cases": cases})
        files.append({"path": path, "sha256": sha, "cases": len(cases)})
    write_json(destination / "manifest.json",
               {"format": FORMAT, "version": wire.VERSION, "baseline": provenance, "files": files})


def reserve_candidate(name):
    if len(name) > 64 or not NAME.fullmatch(name):
        raise SpecError("candidate name must contain lowercase ASCII words separated by hyphens")
    if CANDIDATES.is_symlink():
        raise SpecError("candidates directory must be a real directory")
    CANDIDATES.mkdir(exist_ok=True)
    destination = CANDIDATES / name
    destination.mkdir()  # Exclusive even if the destination is an empty directory.
    return destination


def run(args):
    if os.name != "posix":
        raise SpecError("the fixture runner requires a POSIX system")
    manifest, source_hash, suite = load_suite(args.suite)
    cases = select(suite, args.filter)
    command = adapter_command(args.adapter)
    groups = defaultdict(list)
    failures = 0
    for path, case in cases:
        case_id = case["id"]
        try:
            # One clean directory and process per request. Only the request goes on stdin.
            with tempfile.TemporaryDirectory(prefix="dogeos-adapter-") as workdir:
                actual = execute(command, case["request"], args.timeout, workdir)
            if args.mode == "check":
                diff = mismatch(case["expected"], actual)
                if diff is not None:
                    raise SpecError(diff)
            else:
                groups[path].append({**case, "expected": canonical_result(actual)})
        except (SpecError, OSError) as error:
            print(f"FAIL {case_id}: {error}", file=sys.stderr)
            failures += 1
    if failures:
        print(f"{failures}/{len(cases)} cases failed", file=sys.stderr)
        return 1
    if args.mode == "record":
        destination = reserve_candidate(args.name)
        write_suite(destination, manifest["baseline"], groups)
        write_json(destination / "capture.json", {
            "source_manifest_sha256": source_hash,
            "adapter": "built-in reference" if args.adapter is None else "external command",
            "local_adapter_lock_sha256": (
                digest((ROOT / "Cargo.lock").read_bytes()) if args.adapter is None else None
            ),
            "filter": args.filter,
        })
        print(f"Recorded {len(cases)} candidate cases in {destination}")
    else:
        print(f"Checked {len(cases)} cases")
    return 0


def positive_timeout(value):
    number = float(value)
    if not 0 < number < float("inf"):
        raise argparse.ArgumentTypeError("timeout must be finite and positive")
    return number


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="mode", required=True)
    for mode in ("check", "record"):
        options = sub.add_parser(mode)
        if mode == "record":
            options.add_argument("name", help="new directory name under candidates/")
        options.add_argument("--suite", default=DEFAULT_SUITE, type=Path)
        options.add_argument("--filter", default="*", help="glob matched against stable case IDs")
        options.add_argument("--timeout", default=5.0, type=positive_timeout, help="seconds per case")
        options.add_argument("--adapter", nargs=argparse.REMAINDER,
                             help="command and arguments; pass as the final option")
    args = parser.parse_args(argv)
    try:
        return run(args)
    except (SpecError, OSError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
