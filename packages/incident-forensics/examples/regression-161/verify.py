# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Regenerate the issue #161 regression and test both pinned Pydantic AI revisions.

The two SDK builds are not stored in this repository. This script fetches each one
from the upstream GitHub repository by the commit id in upstream/pins.json, checks
that it really got that commit, installs it into a temporary environment, and runs
the generated test against it.

Exit codes:
  0  both observations matched
  2  the check ran and an observation did not match, or a checked file differs
  3  git or the network is unavailable, or a build could not be fetched or installed
"""

import argparse
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import venv
import xml.etree.ElementTree as ET
from pathlib import Path

CASE = Path(__file__).resolve().parent
PYTHON = sys.executable
PINS = CASE / "upstream" / "pins.json"
CLI_SRC = CASE.parents[1] / "src"  # the incident-forensics source folder in this repository
PACKAGE_SRC = CASE.parents[3] / "src"  # the agent_release_witness source folder, which incident_forensics imports
STAGES = ("before", "after")


class Unavailable(RuntimeError):
    """Git, the network or a build step is not available. Not a verification result."""


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_pins():
    pins = json.loads(PINS.read_text(encoding="utf-8"))
    for stage in STAGES:
        commit = pins[stage]["commit"]
        if len(commit) != 40 or any(c not in "0123456789abcdef" for c in commit):
            raise ValueError(f"upstream/pins.json: {stage} commit is not a full commit id")
    return pins


def tail(text, lines=15):
    return "\n".join(text.strip().splitlines()[-lines:])


def worker(target, mode, file, junit=None):
    """Each pytest run gets its own interpreter, source revision and import cache."""
    from ipaddress import ip_address
    import runpy
    import socket

    sys.path[:0] = [target, str(CASE)]
    sys.dont_write_bytecode = True
    os.environ["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"

    def deny_external_network(event, args):
        if event == "socket.getaddrinfo":
            host = args[0]
        elif event == "socket.connect" and args[0].family in (socket.AF_INET, socket.AF_INET6):
            host = args[1][0]
        else:
            return
        if isinstance(host, bytes):
            host = host.decode("ascii", errors="replace")
        if isinstance(host, str):
            if host.rstrip(".").lower() == "localhost":
                return
            try:
                if ip_address(host).is_loopback:
                    return
            except ValueError:
                pass
        raise RuntimeError(f"External networking attempted by the offline case: {event}")

    sys.addaudithook(deny_external_network)
    import pydantic_ai

    if not os.path.normcase(str(pydantic_ai.__file__)).startswith(os.path.normcase(target) + os.sep):
        raise RuntimeError("Historical SDK was not imported from its pinned build")
    if mode == "capture":
        sys.argv = ["capture_case.py", file]
        runpy.run_path(str(CASE / "capture_case.py"), run_name="__main__")
        return 0

    import pytest

    return pytest.main(["-q", "--tb=short", "-p", "no:cacheprovider",
                        f"--junitxml={junit}", "--rootdir", str(Path(file).parent), file])


def run_process(python, *args, cwd=None, timeout=None):
    return subprocess.run([str(python), "-I", *map(str, args)], cwd=cwd, timeout=timeout,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)


def run_git(*args, cwd=None, timeout=900):
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0")
    try:
        return subprocess.run(["git", "-c", "core.autocrlf=false", *args], cwd=cwd, env=env, timeout=timeout,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    except subprocess.TimeoutExpired as exc:
        raise Unavailable(f"git {args[0]} timed out after {timeout} seconds") from exc


def run_pip(python, *args, timeout=1800):
    env = dict(os.environ, PIP_DISABLE_PIP_VERSION_CHECK="1", PIP_NO_INPUT="1")
    try:
        return subprocess.run([str(python), "-m", "pip", *args], env=env, timeout=timeout,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    except subprocess.TimeoutExpired as exc:
        raise Unavailable(f"pip timed out after {timeout} seconds") from exc


def preflight(source):
    if shutil.which("git") is None:
        raise Unavailable("git was not found on PATH. This check downloads two Pydantic AI revisions "
                          "from GitHub by commit id and needs git and network access.")
    proc = run_git("ls-remote", "--exit-code", source["repository"], "HEAD", timeout=120)
    if proc.returncode:
        raise Unavailable(f"Cannot reach {source['repository']}. This check needs network access to GitHub.\n"
                          + tail(proc.stdout, 5))


def environment_python(base_python, tmp):
    """A fresh virtual environment with the pinned runtime and the pinned build tool."""
    env_dir = tmp / "env"
    probe = subprocess.run([str(base_python), "-c", "import sys; print(sys.version_info[:2] >= (3, 10))"],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if probe.returncode or probe.stdout.strip() != "True":
        raise Unavailable(f"Cannot use {base_python} to make the environment (Python 3.10 or newer is needed).")
    venv.EnvBuilder(with_pip=True, clear=True).create(env_dir)
    python = env_dir / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    for label, args in (("the pinned runtime from requirements.txt", ["-r", str(CASE / "requirements.txt")]),
                        ("the build tool hatchling 1.26.3", ["hatchling==1.26.3"])):
        proc = run_pip(python, "install", "--quiet", *args)
        if proc.returncode:
            raise Unavailable(f"Could not install {label} into the temporary environment. "
                              "Check network access, and use Python 3.12 or 3.13 (the pinned "
                              "dependencies have no build for newer versions).\n" + tail(proc.stdout))
    return python


def fetch_source(stage, pin, source, tmp):
    """Download exactly one commit and prove that the checkout is that commit."""
    repo = tmp / f"src-{stage}"
    repo.mkdir()
    steps = (["init", "-q"], ["remote", "add", "origin", source["repository"]],
             ["fetch", "-q", "--depth", "1", "origin", pin["commit"]],
             ["checkout", "-q", "--detach", "FETCH_HEAD"])
    for step in steps:
        proc = run_git(*step, cwd=repo)
        if proc.returncode:
            raise Unavailable(f"Could not download commit {pin['commit']} from {source['repository']}.\n"
                              + tail(proc.stdout, 8))
    head = run_git("rev-parse", "HEAD", cwd=repo).stdout.strip()
    if head != pin["commit"]:
        raise RuntimeError(f"Downloaded {head} but upstream/pins.json pins {pin['commit']} for the {stage} revision")
    return repo / source["subdirectory"], head


def install_build(python, stage, pin, source, tmp):
    package_dir, head = fetch_source(stage, pin, source, tmp)
    target = tmp / f"sdk-{stage}"
    proc = run_pip(python, "install", "--quiet", "--no-deps", "--no-build-isolation",
                   "--target", str(target), str(package_dir))
    if proc.returncode:
        raise Unavailable(f"Could not build the {stage} revision {head}.\n" + tail(proc.stdout))
    # The installed files must be the files in the pinned commit, byte for byte.
    installed = {p.relative_to(target / "pydantic_ai").as_posix(): p
                 for p in (target / "pydantic_ai").rglob("*") if p.is_file() and "__pycache__" not in p.parts}
    original = package_dir / "pydantic_ai"
    for name, path in installed.items():
        if not (original / name).is_file() or (original / name).read_bytes() != path.read_bytes():
            raise RuntimeError(f"Installed file pydantic_ai/{name} differs from commit {head}")
    expected = pin["verified_payload_files"]
    if len(installed) != expected:
        raise RuntimeError(f"The {stage} build has {len(installed)} package files; upstream/pins.json expects {expected}")
    print(f"{stage:6} {head}  downloaded from {source['repository']}, {len(installed)} files match the commit")
    return str(target)


def cli_command():
    """Run the incident-forensics command line from this repository, or from the installed package."""
    folders = [str(folder) for folder in (CLI_SRC, PACKAGE_SRC) if folder.is_dir()] + [str(CASE)]
    prefix = f"sys.path[:0] = {folders!r}; "
    return ["-c", "import sys; " + prefix + "from incident_forensics.cli import main; sys.exit(main(sys.argv[1:]))"]


def recapture(python, target, directory):
    raw = directory / "recaptured.json"
    proc = run_process(python, __file__, "--worker", target, "capture", raw)
    if proc.returncode:
        raise RuntimeError(proc.stdout)

    def without_clocks(path):
        messages = json.loads(path.read_text(encoding="utf-8"))
        return [{k: v for k, v in item.items() if k != "timestamp"} for item in messages]

    if without_clocks(raw) != without_clocks(CASE / "history.json"):
        raise RuntimeError("Capture changed beyond SDK-generated timestamps")


def generated_files(directory):
    return {p.relative_to(directory).as_posix(): sha256(p)
            for p in sorted(directory.rglob("*")) if p.is_file()
            and "__pycache__" not in p.parts}


def verify_revision(python, stage, pin, target, test, tmp):
    junit = tmp / f"{stage}.xml"
    proc = run_process(python, __file__, "--worker", target, "pytest", test, junit)
    if not junit.is_file():
        raise RuntimeError(proc.stdout)
    cases = ET.parse(junit).findall(".//testcase")
    if len(cases) != 1:
        raise RuntimeError("Expected exactly one generated test.\n" + proc.stdout)
    failure = cases[0].find("failure")
    diagnosis = "Missing tool replies: ['call_2']"
    if stage == "before":
        if proc.returncode != 1 or failure is None or diagnosis not in (failure.get("message") or ""):
            raise RuntimeError("The old revision did not fail on the expected assertion.\n" + proc.stdout)
    elif proc.returncode != 0 or len(cases[0]) != 0:
        raise RuntimeError("The fixed revision did not pass cleanly.\n" + proc.stdout)
    print(f"{stage:6} {pin['commit']}  pytest exit {proc.returncode}  "
          f"{diagnosis if stage == 'before' else 'passed'}")
    return {"commit": pin["commit"], "pytest_exit": proc.returncode, "tests": 1,
            "observed": diagnosis if stage == "before" else "passed"}


def verify(output, base_python):
    pins = load_pins()
    source = pins["source"]
    preflight(source)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as scratch:
        tmp = Path(scratch)
        python = environment_python(base_python, tmp)
        targets = {stage: install_build(python, stage, pins[stage], source, tmp) for stage in STAGES}
        recapture(python, targets["before"], tmp)
        gen = tmp / "generated"
        proc = run_process(PYTHON, *cli_command(), "export-test", CASE / "history.json", "--target",
                           "issue161_case:run_case", "--assertion", "issue161_case:assert_case",
                           "--allow-request-boundary", "--out", gen, cwd=tmp)
        if proc.returncode:
            raise RuntimeError(proc.stdout)
        digest = generated_files(gen)
        if digest != generated_files(CASE / "generated"):
            raise RuntimeError("Freshly generated files differ from the files in examples/regression-161/generated")
        test = gen / "test_regression.py"
        outcomes = {stage: verify_revision(python, stage, pins[stage], targets[stage], test, tmp)
                    for stage in STAGES}
        if generated_files(gen) != digest:
            raise RuntimeError("The test or fixture changed during verification")
        evidence = {
            "case": "pydantic/pydantic-ai#161", "fix": "pydantic/pydantic-ai#184",
            "python": platform.python_version(), "platform": platform.system(),
            "source": f"{source['repository']} at the two commit ids in upstream/pins.json, downloaded at run time",
            "capture": "Reconstructed model response from public reproducer; real pre-fix SDK retry messages",
            "history_sha256": sha256(CASE / "history.json"),
            "adapter_sha256": sha256(CASE / "issue161_case.py"),
            "requirements_sha256": sha256(CASE / "requirements.txt"),
            "regenerated_byte_identical": True, "generated_sha256": digest, "outcomes": outcomes,
        }
    if output:
        with Path(output).open("x", encoding="utf-8", newline="\n") as destination:
            destination.write(json.dumps(evidence, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    if sys.argv[1:2] == ["--worker"]:
        sys.exit(worker(*sys.argv[2:]))
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--evidence", help="Write independent verification results to this new JSON file.")
    parser.add_argument("--python", default=PYTHON,
                        help="Python used to make the temporary environment (default: the one running this script).")
    opts = parser.parse_args()
    try:
        sys.exit(verify(opts.evidence, opts.python))
    except Unavailable as exc:
        print(f"Cannot run the check: {exc}", file=sys.stderr)
        sys.exit(3)
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"Verification failed: {exc}", file=sys.stderr)
        sys.exit(2)
