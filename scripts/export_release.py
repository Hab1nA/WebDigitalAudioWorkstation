"""Export a clean copy of the program for other people: python-export/<date>/drumscribe (python-export/ is git-ignored).

    python scripts/export_release.py            # the last commit (uncommitted changes are not exported)

What goes in is a list (KEEP), not "everything but": the dev data set, experiments, notes to ourselves and the
experiment write-ups stay here, and so do the development tools (src/drumscribe/dev/: benchmark, evaluation; their
dependencies are the "dev" extra, uv sync --extra dev). Nothing outside dev/ imports it. The copy gets its own git repository with one commit. Documents written for the
people using the copy (its README …) live in docs/release/ here and go to the copy's top folder.
Each export is a new folder (a second one the same day: <date>-2), so older ones stay as they were.
"""

import datetime
import io
import subprocess
import sys
import tarfile
from pathlib import Path

CHECKOUT = Path(__file__).resolve().parents[1]
OUT = CHECKOUT / "python-export"

KEEP = [
    "src/", "tests/", "pyproject.toml", "uv.lock", ".python-version", ".gitignore",
    "data/cymbal_clf.joblib", "data/cymbal_crash_ride_clf.joblib",  # the fine step's models (2 KB); other data/ files are experiments
    "docs/viewer.md", "docs/processing.md", "docs/tempo-map.md", "docs/import-risks.md", "docs/install-linux.md",
    "docs/architecture.md",
]
SKIP = [
    "tests/test_joint.py",  # tests an experiment (experiments/oneshots/joint.py)
    "src/drumscribe/dev/",  # development tools, see the docstring
]
RELEASE_DOCS = "docs/release/"  # -> the copy's top folder: docs/release/README.md -> README.md


def git(*args: str, cwd: Path = CHECKOUT) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout


def listed(name: str, paths: list[str]) -> bool:
    return any(name == k or k.endswith("/") and name.startswith(k) for k in paths)


def kept(name: str) -> bool:
    return listed(name, KEEP) and not listed(name, SKIP)


def destination() -> Path:
    day = datetime.date.today().isoformat()
    n, d = 1, OUT / day
    while d.exists():
        n += 1
        d = OUT / f"{day}-{n}"
    return d / "drumscribe"


def main() -> None:
    commit = git("rev-parse", "--short", "HEAD").strip()
    if git("status", "--porcelain", "--untracked-files=no").strip():
        print("注意：有没提交的改动，导出的是最后一次提交", commit, file=sys.stderr)
    dest = destination()
    dest.mkdir(parents=True)
    archive = subprocess.run(["git", "archive", "HEAD"], cwd=CHECKOUT, check=True, capture_output=True).stdout
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        files = [m for m in tar.getmembers() if m.isfile()]
        members = [m for m in files if kept(m.name)]
        release = [m for m in files if m.name.startswith(RELEASE_DOCS)]
        missing = [k for k in KEEP if not any(kept(m.name) and m.name.startswith(k) for m in members)]
        if missing:
            sys.exit(f"这些文件不在最后一次提交里：{missing}")
        if not any(m.name == RELEASE_DOCS + "README.md" for m in release):
            sys.exit(f"{RELEASE_DOCS}README.md 不在最后一次提交里")
        tar.extractall(dest, members=members, filter="data")
        for m in release:
            m.name = m.name[len(RELEASE_DOCS):]
        tar.extractall(dest, members=release, filter="data")
    date = git("log", "-1", "--format=%cs").strip()
    with open(dest / "README.md", "a") as f:
        f.write(f"\n---\n导出自开发仓库的提交 `{commit}`（{date}）。\n")

    git("init", "-q", "-b", "main", cwd=dest)
    git("add", "-A", cwd=dest)
    git("add", "-f", "data/cymbal_clf.joblib", "data/cymbal_crash_ride_clf.joblib", cwd=dest)  # data/ is git-ignored (models downloaded by hand go there)
    git("commit", "-q", "-m", f"drumscribe（导出自 {commit}）", cwd=dest)
    n = len(git("ls-files", cwd=dest).splitlines())
    print(f"{dest}\n{n} 个文件，导出自 {commit}")


if __name__ == "__main__":
    main()
