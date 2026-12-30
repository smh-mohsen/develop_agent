import re


def parse_duration(s):
    total = 0
    for value, unit in re.findall(r"(\d+)([hms])", s):
        total += int(value)
    return total
