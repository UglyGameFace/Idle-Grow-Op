"""Quick-help discoverability: /season shipped with the seasonal rotation
(PR #85) but was missing from /qhelp, the surface new players actually
read. Pin it alongside the other progression commands."""
from pathlib import Path

QUICK = Path(__file__).resolve().parent.parent / "quick.py"


def test_qhelp_progression_field_lists_season():
    source = QUICK.read_text(encoding="utf-8")
    progression_lines = [
        line for line in source.splitlines()
        if 'name="Progression"' in line and "add_field" in line
    ]
    assert len(progression_lines) == 1
    assert "`/season`" in progression_lines[0]
    assert "`/prestige`" in progression_lines[0]
