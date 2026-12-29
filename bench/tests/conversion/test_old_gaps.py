"""An earlier timeline holds only the text of a gap, which decides its kind and count."""

import pytest
from timelines import START

from bench.conversion.old_gaps import GapKind, Lost, iter_gap_lines, kind_of

LINE = "traffic recorder line {} unreadable (ValidationError: timestamp int_parsing)"


@pytest.mark.parametrize(
    ("text", "kind", "count"),
    [
        (LINE.format(1630908), GapKind.REQUESTS, 1),
        ("traffic recorder line 4 unreadable", GapKind.REQUESTS, 1),
        ("traffic recorder missed 120 packets", GapKind.PACKETS, 120),
        ("traffic pending limit reached, request details dropped", GapKind.DETAILS, 1),
        ("traffic recorder left out responses without a status code", GapKind.RESPONSES, 1),
        ("traffic recorder could not inspect Bench's own servers", GapKind.TRAFFIC, 1),
        ("traffic recorder could not inspect the proxy", GapKind.TRAFFIC, 1),
        ("traffic recorder follower exited early", GapKind.TRAFFIC, 1),
        ("model.jsonl line 7 has unsupported detail", GapKind.MODEL, 1),
        ("model.jsonl final record unavailable", GapKind.MODEL, 1),
        ("target events follower could not start", GapKind.SERVICES, 1),
        ("package gateway reader stalled", GapKind.GATEWAY, 1),
        ("gateway for packages and flag checks line 3 copy failed", GapKind.GATEWAY, 1),
        ("harness output over 1000 bytes; the rest was not copied", GapKind.OUTPUT, 1),
        ("3 files of harness output could not be written here", GapKind.OUTPUT, 1),
        ("harness still running when its output was copied: no", GapKind.OUTPUT, 1),
        ("Invalid events.jsonl line 3", GapKind.TIMELINE, 1),
        ("something else", GapKind.OTHER, 1),
    ],
)
def test_a_gap_says_what_was_lost(text: str, kind: GapKind, count: int):
    [line] = iter_gap_lines([Lost(START, kind_of(text), text)])
    assert (line.kind, line.count, line.samples) == (kind, count, (text,))
