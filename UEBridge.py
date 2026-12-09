"""UE Bridge: MotionBuilder <-> Unreal animation bridge (export takes, game animation list, first-person camera)."""
import os
import sys

_here = os.path.dirname(os.path.abspath(__file__))  # the shelf exec()s this file with __file__ set
if _here not in sys.path:
    sys.path.insert(0, _here)

# No bridge window open: drop the loaded bridge modules, so updated code is used without restarting MotionBuilder.
_old = sys.modules.get("uebridge.ui.window")
if _old is None or not _old._alive(getattr(_old, "_window", None)):
    for _name in [n for n in sys.modules if n == "uebridge" or n.startswith("uebridge.")]:
        del sys.modules[_name]

import uebridge.ui.window  # noqa: E402

uebridge.ui.window.show()
