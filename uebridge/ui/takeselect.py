"""The takes selected in the Take Handler window (a separate shelf tool), read through Qt only: never imported.

Contract with Take Handler (read from its source): one visible QMainWindow subclass named TakeHandlerWindow with a
`take_list` QListWidget; each item has `.take_name` (the take's name without a "<digits> - " order prefix) and `.is_group`
(group header rows). Rows of a collapsed group are hidden.
"""
import re
from typing import List, Optional

from PySide6 import QtWidgets

WINDOW_CLASS = "TakeHandlerWindow"
_ORDER_PREFIX = re.compile(r"^\d+\s*-\s*")


def strip_order_prefix(name: str) -> str:
    """'03 - Attack' -> 'Attack' (Take Handler's display name of a take)."""
    return _ORDER_PREFIX.sub("", name)


def _is_take_handler(w) -> bool:
    try:
        return (type(w).__name__ == WINDOW_CLASS and w.isVisible()
                and isinstance(getattr(w, "take_list", None), QtWidgets.QListWidget))
    except RuntimeError:  # the C++ object is gone
        return False


def take_handler_window() -> Optional[QtWidgets.QWidget]:
    """The open Take Handler window, or None. Searches the top-level widgets, then the children of each of them (Take
    Handler is parented to MotionBuilder's main window)."""
    app = QtWidgets.QApplication.instance()
    if app is None:
        return None
    tops = list(app.topLevelWidgets())
    for w in tops:
        if _is_take_handler(w):
            return w
    for top in tops:
        try:
            kids = top.findChildren(QtWidgets.QMainWindow)
        except RuntimeError:
            continue
        for w in kids:
            if _is_take_handler(w):
                return w
    return None


def map_to_scene(row_names: List[str], scene_take_names: List[str]) -> List[str]:
    """Take Handler row names -> real scene take names, in row order: the take whose name equals the row, else the first
    whose name without its order prefix equals it. Rows that match no take are dropped; no name twice."""
    out: List[str] = []
    for row in row_names:
        hit = row if row in scene_take_names else next(
            (n for n in scene_take_names if strip_order_prefix(n) == row), None)
        if hit is not None and hit not in out:
            out.append(hit)
    return out


def selected_rows(window=None) -> List[str]:
    """`take_name` of the selected, visible, non-group rows of Take Handler's list, in list order."""
    w = window if window is not None else take_handler_window()
    if w is None:
        return []
    try:
        lst = w.take_list
        out = []
        for i in range(lst.count()):
            it = lst.item(i)
            if not it.isSelected() or it.isHidden() or getattr(it, "is_group", False):
                continue
            name = getattr(it, "take_name", None) or it.text()
            if name:
                out.append(name)
        return out
    except RuntimeError:
        return []


def selected_take_names(scene_take_names: List[str], window=None) -> List[str]:
    """The takes selected in Take Handler as scene take names (see map_to_scene); [] when it is not open."""
    return map_to_scene(selected_rows(window), scene_take_names)
