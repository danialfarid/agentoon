# Releasing Agentoon

A release is a stable `vX.Y.Z` tag on `main` in `danialfarid/agentoon`. The Python distribution, npm package and Homebrew formula are all named `agentoon`. CI runs on merges and pull requests. Publication requires manually dispatching **Release** against a version tag with `publish` checked. Select `update_tap` as well when a tap token is configured. Otherwise publish the tested release asset `agentoon.rb` to `Formula/agentoon.rb` in the tap after both macOS checks pass.

## One-time setup

- Ensure `danialfarid/agentoon` is publicly accessible so Homebrew can fetch its release assets and npm can attest public provenance. Protect release tags from unauthorized creation, modification and deletion. Configure GitHub environments `release`, `pypi`, `npm` and `homebrew` to allow version tags only, with required reviewers where available.
- Configure PyPI's [trusted publisher](https://docs.pypi.org/trusted-publishers/) for project `agentoon`, GitHub owner `danialfarid`, repository `agentoon`, workflow `release.yml`, environment `pypi`. Use a pending publisher if the project is new.
- Own or reserve the public npm name `agentoon`. Configure its [trusted publisher](https://docs.npmjs.com/trusted-publishers/) with the same owner, repository and workflow, environment `npm`, and allow direct publishing. If npm requires the initial package creation first, a maintainer must bootstrap it with an interactive, 2FA-authenticated publish of the verified GitHub release tarball after PyPI has the matching version. Configure trusted publishing immediately after bootstrap and re-run the npm job. It verifies the existing tarball's integrity. Subsequent versions use OIDC.
- In the `homebrew` environment, set `HOMEBREW_TAP_TOKEN` to an expiring fine-grained PAT scoped to `danialfarid/homebrew-tap` with Contents read/write. The tap's default branch must permit the bot's update. The Homebrew formula targets macOS 15+ on Apple Silicon and Intel with Homebrew Python 3.13, dtach and ripgrep.

## Before publishing

1. Set the identical stable version in `pyproject.toml` and `npm/package.json`. Review the package changes and ensure CI is green on the exact commit.
2. Create and push the protected `vX.Y.Z` tag on that commit.
3. Dispatch `release.yml` against the tag with `publish` unchecked for a dry run. It builds the Python wheel and sdist, packs npm, smoke-tests the installed wheel, resolves native Homebrew wheels for both architectures and emits a formula with SHA256 hashes. Review the artifacts and results.
4. Dispatch against the same tag with `publish` checked and approve the protected environments. The release publishes the tested files to GitHub, then PyPI and npm in order. CI tests the full Homebrew installation on Apple Silicon and installs every hash-pinned Intel wheel on an Intel runner before updating `danialfarid/homebrew-tap`.
5. Verify all jobs succeeded. On a clean machine, test `pip install agentoon==X.Y.Z`, `npm install -g agentoon@X.Y.Z` (requires `uv`), and `brew install danialfarid/tap/agentoon`. Run `agentoon --version`, `agentoon --help` and `agentoon desktop --help` for each installation in its own environment. The provider CLIs and their credentials are user prerequisites.

GitHub release assets are never overwritten. If publication fails partway through, inspect the existing GitHub and registry artifacts, then re-run failed jobs from the same workflow run. If a version already exists, verify the stored artifact matches the intended release before proceeding. Never move a published tag or overwrite the release with a different build. A corrected build requires a new version.

## Formula corrections

If Homebrew rejects a formula for an already published version, fix the generator on a branch matching that version. Run **Rebuild Homebrew formula** there with the original release run ID. It regenerates from that run's Python artifacts and native dependency reports. After both macOS checks succeed, use the new formula artifact for the tap. Leave the published Python and npm files and tag unchanged.

## Local checks

Use a clean checkout and disposable Python 3.13 environment with Node 24, `build` and `twine` installed. No provider credentials or desktop service are needed.

```sh
python packaging/verify_release.py --tag v0.1.0 --npm
python -m build
python -m twine check --strict dist/*
python packaging/verify_release.py --dist dist
mkdir npm-dist
npm pack --ignore-scripts ./npm --pack-destination npm-dist
python packaging/verify_release.py --npm-tarball npm-dist/*.tgz
python -m pip install dist/*.whl
python -m pip check
agentoon --version
agentoon --help
agentoon desktop --help
```

Run `packaging/homebrew/generate_formula.py resolve` with CPython 3.13 on native macOS 15 runners using the same built wheel, once per architecture. Then combine the two JSON reports with `generate --dist dist --arm arm64.json --intel x86_64.json --output agentoon.rb` and check `ruby -c agentoon.rb`. The formula installs only the pinned prebuilt wheels from GitHub and PyPI, without accessing a package index during installation. No service is registered by the formula.

[Homebrew no longer provides new Intel macOS bottles](https://docs.brew.sh/Support-Tiers). Recommend uv for Intel users. The Intel job verifies the formula’s complete Python environment and CLI without compiling Homebrew’s Python and Rust dependencies from source.
