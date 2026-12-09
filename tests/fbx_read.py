r"""Read an exported FBX with the FBX SDK Python module `fbx` (the reader lives in uebridge/fbxfile.py).

In-process (mobupy) or as a script with MotionBuilder's bundled interpreter (system Pythons cannot load `fbx`):
  "C:\Program Files\Autodesk\MotionBuilder 2025\bin\x64\python\python.exe" tests\fbx_read.py <file>
"""
import json
import os
import sys

_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO not in sys.path:
    sys.path.insert(0, _REPO)

from uebridge.fbxfile import read_fbx, summary  # noqa: E402,F401

if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("usage: fbx_read.py <file.fbx>")
        sys.exit(2)
    print(json.dumps(summary(read_fbx(sys.argv[1], matrices=False)), indent=1))
