"""Entry point for Glimpse.exe (built with PyInstaller)."""
import sys

from photofinder.desktop import main

if __name__ == "__main__":
    sys.exit(main())
