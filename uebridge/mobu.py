"""pyfbsdk bootstrap. Call boot() once before `from pyfbsdk import *`."""
import os
import sys

_booted = False


def in_gui() -> bool:
    return 'motionbuilder' in os.path.basename(sys.executable).lower()


def boot() -> None:
    global _booted
    if _booted:
        return
    # CRITICAL: under mobupy.exe pyfbstandalone.initialize() must run before `from pyfbsdk import *`,
    # otherwise pyfbsdk exposes nothing. Inside the GUI app it must be skipped.
    if not in_gui():
        import pyfbstandalone
        pyfbstandalone.initialize()
    _booted = True
