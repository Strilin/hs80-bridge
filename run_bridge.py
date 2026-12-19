"""Start HS80 Bridge. Entry point for PyInstaller."""

import sys

from hs80bridge.gui import main

if __name__ == "__main__":
    sys.exit(main())
