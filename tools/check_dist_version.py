# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Fail unless every built file in a folder carries the version that the release tag names.

Usage: python tools/check_dist_version.py DIST_DIR TAG

The tag must be ``v`` plus the version, for example ``v0.1.1``. The folder must hold exactly one wheel and
one source archive. Both are opened and the version is read from the metadata inside them, not from the
file name.
"""
import sys
import tarfile
import zipfile
from email.parser import Parser
from pathlib import Path


def metadata_version(text):
    return Parser().parsestr(text).get("Version")


def wheel_version(path):
    with zipfile.ZipFile(path) as z:
        names = [n for n in z.namelist() if n.endswith(".dist-info/METADATA")]
        if len(names) != 1:
            raise SystemExit(f"{path.name}: expected one METADATA file, found {len(names)}")
        return metadata_version(z.read(names[0]).decode("utf-8"))


def sdist_version(path):
    with tarfile.open(path, "r:gz") as t:
        names = [n for n in t.getnames() if n.count("/") == 1 and n.endswith("/PKG-INFO")]
        if len(names) != 1:
            raise SystemExit(f"{path.name}: expected one top-level PKG-INFO, found {len(names)}")
        return metadata_version(t.extractfile(names[0]).read().decode("utf-8"))


def main(argv):
    if len(argv) != 3:
        raise SystemExit(__doc__)
    dist, tag = Path(argv[1]), argv[2]
    if not tag.startswith("v") or len(tag) < 2:
        raise SystemExit(f"tag '{tag}' must be 'v' followed by the version, for example v0.1.1")
    want = tag[1:]
    wheels, sdists = sorted(dist.glob("*.whl")), sorted(dist.glob("*.tar.gz"))
    if len(wheels) != 1 or len(sdists) != 1 or len(list(dist.iterdir())) != 2:
        raise SystemExit(f"{dist} must hold exactly one wheel and one .tar.gz, found: {sorted(p.name for p in dist.iterdir())}")
    bad = False
    for path, got in ((wheels[0], wheel_version(wheels[0])), (sdists[0], sdist_version(sdists[0]))):
        ok = got == want
        bad = bad or not ok
        print(f"{'ok  ' if ok else 'FAIL'} {path.name}: metadata version {got!r}, tag wants {want!r}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
