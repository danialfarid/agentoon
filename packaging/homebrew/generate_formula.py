"""Generate a macOS formula from tested release files and native pip resolution reports."""

import argparse
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from verify_release import NAME, VERSION, require, validate_python, validate_version  # noqa: E402

PYTHON = "3.13"
RELEASE_URL = f"https://github.com/danialfarid/agentoon/releases/download/v{VERSION}"


def resolve(wheel: Path, report: Path) -> None:
    require(sys.platform == "darwin" and sys.version_info[:2] == (3, 13),
            "Resolve on native macOS with CPython 3.13")
    subprocess.run([sys.executable, "-m", "pip", "--isolated", "--no-cache-dir", "install", "--dry-run", "--ignore-installed",
                    "--only-binary=:all:", "--index-url", "https://pypi.org/simple", "--report", str(report),
                    str(wheel.resolve())], check=True)


def sha256(path: Path) -> str:
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def read_resources(report: Path, arch: str, wheel_sha: str) -> dict[str, tuple[str, str]]:
    data = json.loads(report.read_text())
    environment = data["environment"]
    require(environment["sys_platform"] == "darwin" and environment["platform_machine"] == arch
            and environment["python_version"] == PYTHON, f"Wrong resolver environment: {report}")
    resources = {}
    project_found = False
    for item in data["install"]:
        name = re.sub(r"[-_.]+", "-", item["metadata"]["name"]).lower()
        download = item["download_info"]
        sha = download["archive_info"]["hashes"]["sha256"]
        if name == NAME:
            require(item["metadata"]["version"] == VERSION and item["is_direct"], "Wrong project wheel in report")
            require(sha == wheel_sha, "Resolver used a different Agentoon wheel")
            project_found = True
            continue
        url = download["url"]
        parsed = urlsplit(url)
        require(parsed.scheme == "https" and parsed.netloc == "files.pythonhosted.org"
                and parsed.path.endswith(".whl") and not parsed.query and not parsed.fragment,
                f"Expected a PyPI wheel for {name}: {url}")
        require(bool(re.fullmatch(r"[a-f0-9]{64}", sha)), f"Invalid SHA256 for {name}")
        require(name not in resources, f"Duplicate resource {name}")
        resources[name] = (url, sha)
    require(project_found and resources, f"Incomplete resolution report: {report}")
    return resources


def resource(name: str, url: str, sha: str, indent: str = "  ") -> str:
    return (f'{indent}resource "{name}" do\n{indent}  url "{url}"\n'
            f'{indent}  sha256 "{sha}"\n{indent}end\n')


def generate(dist: Path, arm_report: Path, intel_report: Path) -> str:
    validate_python(dist)
    sdist = dist / f"{NAME}-{VERSION}.tar.gz"
    wheel = dist / f"{NAME}-{VERSION}-py3-none-any.whl"
    wheel_sha = sha256(wheel)
    arm = read_resources(arm_report, "arm64", wheel_sha)
    intel = read_resources(intel_report, "x86_64", wheel_sha)
    common = {name: value for name, value in arm.items() if intel.get(name) == value}
    lines = [f'''class Agentoon < Formula
  desc "Run task trees with scoped package memory through Codex, Claude Code or TermDeck"
  homepage "https://github.com/danialfarid/agentoon"
  url "{RELEASE_URL}/{sdist.name}"
  sha256 "{sha256(sdist)}"
  license "Apache-2.0"

  depends_on :macos
  on_macos do
    depends_on macos: :sequoia
  end
  depends_on "dtach"
  depends_on "python@{PYTHON}"
  depends_on "ripgrep"

''']
    lines.append(resource(NAME, f"{RELEASE_URL}/{wheel.name}", wheel_sha))
    for name, (url, sha) in sorted(common.items()):
        lines.append(resource(name, url, sha))
    for arch, resources in (("arm", arm), ("intel", intel)):
        lines.append(f"\n  on_{arch} do\n")
        for name, (url, sha) in sorted(resources.items()):
            if name not in common:
                lines.append(resource(name, url, sha, "    "))
        lines.append("  end\n")
    lines.append(f'''
  def install
    system formula_opt_bin("python@{PYTHON}")/"python{PYTHON}", "-m", "venv", libexec
    python = libexec/"bin/python"
    wheelhouse = buildpath/"wheelhouse"
    wheelhouse.mkpath
    resources.each do |resource|
      filename = resource.cached_download.basename.to_s.sub(/\\A[0-9a-f]+--/, "")
      cp resource.cached_download, wheelhouse/filename
    end
    system python, "-m", "pip", "install", "--no-index", "--find-links", wheelhouse,
           wheelhouse/"{wheel.name}"
    system python, "-m", "pip", "check"
    bin.install_symlink libexec/"bin/agentoon"
  end

  test do
    assert_equal "agentoon #{{version}}", shell_output("#{{bin}}/agentoon --version").strip
    assert_match "usage: agentoon", shell_output("#{{bin}}/agentoon --help")
    assert_match "usage: agentoon desktop", shell_output("#{{bin}}/agentoon desktop --help")
  end
end
''')
    return "".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    resolver = commands.add_parser("resolve")
    resolver.add_argument("wheel", type=Path)
    resolver.add_argument("report", type=Path)
    generator = commands.add_parser("generate")
    generator.add_argument("--dist", type=Path, required=True)
    generator.add_argument("--arm", type=Path, required=True)
    generator.add_argument("--intel", type=Path, required=True)
    generator.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    validate_version(None)
    if args.command == "resolve":
        resolve(args.wheel, args.report)
    else:
        args.output.write_text(generate(args.dist, args.arm, args.intel))
        print(f"Wrote {args.output}")


if __name__ == "__main__":
    main()
