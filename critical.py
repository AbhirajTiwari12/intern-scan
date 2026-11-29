"""Critical companies (Abhiraj's list, 2026-11-29). Shared by scan.py (keep every intern posting
there) and make_page.py (bold, top section).

Whole-name matching: a name must not touch another letter on either side, so "San Francisco"
never matches Cisco and "Applied Intuition" never matches Apple. Short names are case-sensitive.
"""
import re

CRITICAL = [
    "Microsoft", "Amazon", "AWS", "IBM", "Google", "Alphabet", "Apple", "Meta",
    "NVIDIA", "Intel", "AMD", "Advanced Micro Devices", "Qualcomm", "Texas Instruments", "Micron",
    "Analog Devices", "Marvell", "Broadcom", "Samsung", "Arm", "Synopsys", "Cadence",
    "Applied Materials", "KLA", "Lam Research",
    "Cisco", "Oracle", "Salesforce", "Adobe", "Dell", "HP", "HP Inc", "Hewlett-Packard", "HPE",
    "Hewlett Packard Enterprise",
    "Capital One", "JPMorgan", "JP Morgan", "J.P. Morgan", "JPMorgan Chase",
    "Lockheed Martin", "Lockheed", "RTX", "Raytheon", "Collins Aerospace", "Pratt & Whitney",
    "Northrop Grumman", "Boeing", "GE", "GE Aerospace", "GE Vernova", "GE HealthCare",
    "General Electric", "Honeywell", "SpaceX",
    "GM", "General Motors", "Ford", "Ford Motor", "Tesla", "Siemens", "Bosch", "Robert Bosch",
    "Etched", "Reliable Robotics", "d_model", "d-model", "Figma", "ASML",
]
_short = [n for n in CRITICAL if len(n) <= 4]
_long = [n for n in CRITICAL if len(n) > 4]
_SHORT_RE = re.compile(r"(?<![A-Za-z])(?:%s)(?![A-Za-z])" % "|".join(map(re.escape, _short)))
_LONG_RE = re.compile(r"(?<![A-Za-z])(?:%s)(?![A-Za-z])" % "|".join(map(re.escape, _long)), re.I)

def is_critical_name(name):
    name = name or ""
    return bool(_SHORT_RE.search(name) or _LONG_RE.search(name))
