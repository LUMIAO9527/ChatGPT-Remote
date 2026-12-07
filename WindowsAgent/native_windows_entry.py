"""Windows entry point for the browser bridge and desktop app-server adapter."""

import os

from native_desktop_host import HOST_CONFIG_ENV, main as desktop_main
from native_launcher import main as launcher_main


if __name__ == "__main__":
    raise SystemExit(desktop_main() if HOST_CONFIG_ENV in os.environ else launcher_main())
