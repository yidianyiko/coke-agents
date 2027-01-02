"""Check project-owned Python paths and identifiers without importing application code."""

import re
import subprocess
import tokenize
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TEMPORARY = re.compile(
    r"(?:^|_)(?:(?:plan|option)_[a-z]|(?:slice|step|phase)_?\d+|"
    r"bugfix|quick_fix|final_version|new_service|old_handler|temp_handler|"
    r"common_utils|process_data|misc|stuff)(?:_|$)"
)
PATH_NAME = re.compile(r"[a-z_][a-z0-9_]*")


def temporary(name):
    words = re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", "_", name)
    return bool(TEMPORARY.search(words.lower()))


def violations(path):
    if not PATH_NAME.fullmatch(path.stem) or temporary(path.stem):
        yield f"{path}: use a descriptive snake_case module name"
    with path.open("rb") as source:
        for token in tokenize.tokenize(source.readline):
            if token.type == tokenize.NAME and temporary(token.string):
                yield f"{path}:{token.start[0]}: replace temporary name {token.string}"


def main():
    files = subprocess.check_output(
        [
            "git",
            "ls-files",
            "-co",
            "--exclude-standard",
            "-z",
            "--",
            "src",
            "tools",
            "evals",
            "tests",
        ],
        cwd=ROOT,
        text=True,
    )
    issues = set()
    count = 0
    for name in files.split("\0"):
        path = ROOT / name
        if path.suffix != ".py" or not path.is_file():
            continue
        count += 1
        for part in Path(name).parts[:-1]:
            if not PATH_NAME.fullmatch(part) or temporary(part):
                issues.add(f"{name}: rename directory {part}")
        issues.update(violations(path))
    for issue in sorted(issues):
        print(issue)
    print(f"Naming: {count} Python files, {len(issues)} violations")
    return int(bool(issues) or not count)


if __name__ == "__main__":
    raise SystemExit(main())
