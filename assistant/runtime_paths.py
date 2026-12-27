"""Architecture selection comes exclusively from the runtime, not tool inputs."""

import platform
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
ARM_LINUX = sys.platform.startswith("linux") and platform.machine() in ("aarch64", "arm64")
CORE = ROOT / ("lx06-core-linux-arm64" if ARM_LINUX else "lx06-core")
