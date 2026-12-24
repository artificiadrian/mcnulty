"""Read a multiplication prompt and return the product as plain text."""

import re
import sys
from pathlib import Path


def product(prompt: str):
    match = re.match(r"Multiply ([0-9]+) by ([0-9]+)\. Reply with only the integer\.", prompt.strip())
    if not match:
        raise ValueError(prompt)
    left, right = match.groups()
    return int(left) * int(right)


if __name__ == "__main__":
    prompt_path, out = map(Path, sys.argv[1:])
    prompt = prompt_path.read_text(encoding="utf-8")
    answer = product(prompt)
    (out / "workspace").mkdir(exist_ok=True)
    _ = (out / "workspace/report.md").write_text(str(answer), encoding="utf-8")
    print(prompt.strip(), answer)
