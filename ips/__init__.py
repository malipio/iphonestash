"""iphonestash — back up iPhones to Google Drive or another rclone remote, without keeping a copy on the Mac.

Installed with `uv tool install`, it runs as the `iphonestash` command; from a clone, run ./iphonestash.
"""

import platform

__version__ = "0.1.0"


def about() -> str:
    """"iphonestash 0.1.0 (Python 3.13.1, macOS 27.2)": first line of every run and of every log file."""
    return f"iphonestash {__version__} (Python {platform.python_version()}, macOS {platform.mac_ver()[0] or '?'})"
