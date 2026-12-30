"""Tiny verification script for the demo bug. Run: python verify.py"""
from utils import parse_duration

CASES = {"1h30m": 5400, "45s": 45, "2m": 120, "1h": 3600, "1m30s": 90}

failures = []
for text, expected in CASES.items():
    actual = parse_duration(text)
    status = "ok" if actual == expected else f"FAIL (expected {expected})"
    print(f"parse_duration({text!r}) = {actual}  {status}")
    if actual != expected:
        failures.append(text)

if failures:
    raise SystemExit(f"{len(failures)} duration check(s) failed")
print("all duration checks passed")
