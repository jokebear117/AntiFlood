"""Verify the files in the frozen SFINCS submission without modifying them."""
import argparse
from hashlib import file_digest, sha256
import json

from antiflood.data import dataset_dir
from antiflood.experiment_windows import load_config


def digest(path):
    with path.open("rb") as source:
        return file_digest(source, "sha256").hexdigest()


def model_digest(directory):
    # Hash relative names and content in a platform-independent order.
    checksum = sha256()
    for path in sorted(directory.rglob("*"), key=lambda p: p.as_posix()):
        if path.is_file():
            checksum.update(path.relative_to(directory).as_posix().encode() + b"\0")
            checksum.update(bytes.fromhex(digest(path)))
    return checksum.hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--include-source", action="store_true", help="require the original rainfall source files too")
    args = parser.parse_args()
    root = dataset_dir()
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    rain = manifest["rainfall"]
    checks = {
        **manifest["inputs_sha256"],
        **{name: expected for name, expected in manifest.get("rainfall_source_only_sha256", {}).items()
           if args.include_source or (root / name).is_file()},
    }
    if not load_config()["rainfall_sha256"] == rain["sha256"] == checks[rain["path"]]:
        raise SystemExit("Rainfall identity mismatch")
    failed = []
    for name, expected in {**checks, **manifest["model_sha256"]}.items():
        path = root / name
        if name in manifest["model_sha256"]:
            actual = model_digest(path)
        else:
            actual = digest(path) if path.is_file() else None
        if actual != expected:
            failed.append(name)
    if failed:
        raise SystemExit("Missing or changed inputs: " + ", ".join(failed))
    print("Frozen inputs OK")


if __name__ == "__main__":
    main()
