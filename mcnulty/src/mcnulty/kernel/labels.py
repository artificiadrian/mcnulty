"""Short text for replies: sizes, ages, values and lists of names."""

import reprlib

STATE_CHARACTERS = 600
"""For a list of names in a reply and for the jobs line. The oldest entries give way first."""
LABEL_CHARACTERS = 40
SHORT = reprlib.Repr(maxstring=LABEL_CHARACTERS, maxother=LABEL_CHARACTERS, maxlevel=2)


def size(count: int):
    if count < 1024:
        return f"{count} B"
    if count < 1024 * 1024:
        return f"{count / 1024:.0f} KB"
    return f"{count / 1024 / 1024:.0f} MB"


def age(seconds: float):
    if seconds < 120:
        return f"{seconds:.0f} s"
    return f"{seconds / 60:.0f} min"


def cut(text: str, characters: int = LABEL_CHARACTERS):
    return text if len(text) <= characters else text[: characters - 1] + "…"


def short(value: object):
    try:
        return cut(SHORT.repr(value))
    except Exception as error:  # Any repr may fail, and the summary must not.
        return f"<repr failed: {type(error).__name__}>"


def newest(names: list[str], characters: int = STATE_CHARACTERS):
    kept: list[str] = []
    length = 0
    for name in reversed(names):
        length += len(name) + 2
        if length > characters:
            break
        kept.append(name)
    hidden = len(names) - len(kept)
    return ([f"{hidden} earlier"] if hidden else []) + kept[::-1]
