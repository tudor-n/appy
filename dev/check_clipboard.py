"""Put a line on the real clipboard through Klipper, as "copy that" does (tablet/clipboard.py).

    .venv/bin/python dev/check_clipboard.py ["some text"]

Then paste somewhere: it should be the text. Prints whether Klipper took it.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tablet.clipboard import Klipper  # noqa: E402

text = sys.argv[1] if len(sys.argv) > 1 else "copied by Appy's dev/check_clipboard.py"
print("PASS: on the clipboard" if Klipper().copy(text) else "FAIL: Klipper didn't take it")
