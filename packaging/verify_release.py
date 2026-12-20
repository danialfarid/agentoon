"""Validate version agreement and the files distributed to package registries."""

import argparse
import configparser
import email
import json
import re
import tarfile
import tomllib
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PROJECT = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
VERSION = PROJECT["version"]
NAME = "agentoon"
REPOSITORY = "https://github.com/danialfarid/agentoon"


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def validate_version(tag: str | None) -> None:
    require(PROJECT["name"] == NAME, "Unexpected Python package name")
    require(bool(re.fullmatch(r"(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)", VERSION)),
            f"Expected a stable X.Y.Z version, got {VERSION}")
    if tag is not None:
        require(tag == f"v{VERSION}", f"Tag {tag} does not match Python version {VERSION}")


def validate_npm(manifest: dict) -> None:
    require(manifest.get("name") == NAME, "Unexpected npm package name")
    require(manifest.get("version") == VERSION, "npm and Python versions differ")
    require(not manifest.get("private", False), "The npm package must be public")
    repository = manifest.get("repository", {})
    url = repository.get("url", "") if isinstance(repository, dict) else repository
    require(url.removeprefix("git+").removesuffix(".git") == REPOSITORY,
            "npm repository URL must match danialfarid/agentoon")
    require(bool(manifest.get("bin")), "npm package must expose an executable")


def expected_package_files() -> set[str]:
    files = {"agentoon/defaults.toml", "termdeck/agent-api-instructions.md", "termdeck/llms.txt",
             "agentoon/planner/db/schema.sql"}
    for directory in ("agentoon/prompts", "agentoon/static", "agentoon/planner/static",
                      "termdeck/static", "filedeck/static", "filebrowser/static"):
        files.update(path.relative_to(ROOT).as_posix() for path in (ROOT / directory).rglob("*")
                     if path.is_file() and not any(part.startswith(".") for part in path.relative_to(ROOT).parts))
    for package in ("agentoon", "termdeck", "filedeck", "filebrowser"):
        for path in (ROOT / package).rglob("*.py"):
            relative = path.relative_to(ROOT)
            if all((ROOT.joinpath(*relative.parts[:depth]) / "__init__.py").is_file()
                   for depth in range(1, len(relative.parts))):
                files.add(relative.as_posix())
    return files


def validate_metadata(content: bytes) -> None:
    metadata = email.message_from_bytes(content)
    require(metadata["Name"] == NAME and metadata["Version"] == VERSION, "Incorrect distribution metadata")


def validate_python(dist: Path) -> None:
    prefix = f"{NAME}-{VERSION}"
    wheel = dist / f"{prefix}-py3-none-any.whl"
    sdist = dist / f"{prefix}.tar.gz"
    require({path.name for path in dist.iterdir()} == {wheel.name, sdist.name},
            "Expected exactly one pure Python wheel and one sdist for this version")
    expected = expected_package_files()
    with zipfile.ZipFile(wheel) as archive:
        names = set(archive.namelist())
        metadata = f"{prefix}.dist-info"
        validate_metadata(archive.read(f"{metadata}/METADATA"))
        entry_points = configparser.ConfigParser()
        entry_points.read_string(archive.read(f"{metadata}/entry_points.txt").decode())
        require(entry_points["console_scripts"][NAME] == "agentoon.cli:main", "Incorrect CLI entry point")
        expected_wheel = expected | {f"{metadata}/licenses/LICENSE", f"{metadata}/licenses/NOTICE"}
        require(expected_wheel <= names, f"Missing wheel files: {sorted(expected_wheel - names)}")
    with tarfile.open(sdist) as archive:
        names = set(archive.getnames())
        validate_metadata(archive.extractfile(f"{prefix}/PKG-INFO").read())
        expected_sdist = {f"{prefix}/{name}" for name in expected | {"LICENSE", "NOTICE", "pyproject.toml"}}
        require(expected_sdist <= names, f"Missing sdist files: {sorted(expected_sdist - names)}")
    print(f"Verified {wheel.name}, {sdist.name} and {len(expected)} packaged files")


def validate_npm_archive(path: Path) -> None:
    require(path.name == f"{NAME}-{VERSION}.tgz", "Unexpected npm tarball filename")
    with tarfile.open(path) as archive:
        manifest = json.load(archive.extractfile("package/package.json"))
        validate_npm(manifest)
        bins = manifest["bin"]
        entry = bins if isinstance(bins, str) else bins.get(NAME)
        require(isinstance(entry, str), "npm package must expose the agentoon executable")
        member = archive.getmember(f"package/{entry.removeprefix('./')}")
        require(member.isfile() and bool(member.mode & 0o111), "npm executable must be packaged and executable")
    print(f"Verified {path.name}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tag", help="Release tag, required to match the project version when supplied")
    parser.add_argument("--npm", action="store_true", help="Check npm/package.json")
    parser.add_argument("--dist", type=Path, help="Check built Python artifacts")
    parser.add_argument("--npm-tarball", type=Path, help="Check the packed npm artifact")
    args = parser.parse_args()
    validate_version(args.tag)
    if args.npm:
        validate_npm(json.loads((ROOT / "npm/package.json").read_text()))
    if args.dist:
        validate_python(args.dist)
    if args.npm_tarball:
        validate_npm_archive(args.npm_tarball)
    print(f"Verified {NAME} {VERSION}")


if __name__ == "__main__":
    main()
