"""UE Bridge window (PySide6). Shows `model.BridgeModel` and forwards edits to it; no decisions live here.

All MotionBuilder calls happen on the main thread: an export pumps QApplication.processEvents() from its progress callback.
"""
import os
import time
import weakref
from typing import Dict, List, Optional, Tuple

from PySide6 import QtCore, QtGui, QtWidgets

from uebridge.ui import model as m
from uebridge.ui import takeselect

Qt = QtCore.Qt
USER = Qt.ItemDataRole.UserRole
CHECKED, UNCHECKED = Qt.CheckState.Checked, Qt.CheckState.Unchecked
GREEN, RED, DIM, AMBER = "#6fcf6f", "#ff6b6b", "#9a9a9a", "#e0b050"
SAVE_DELAY_MS = 500
WATCH_MS = 1000
TAKE_HANDLER_POLL_MS = 1000  # only while the First person tab is shown: notices a Take Handler opened later
MIN_W, MIN_H = 220, 160
GEOMETRY_KEY = "window/geometry"
FOLLOW_TAKE_KEY = "view/follow_take"
HELP_1P = ("Key camera_CTRL. Look through Camera_1P. Takes named <name>_1P export their camera as curves; "
           "their 3P take must have the same range.")
VIEW_TIP = ("Hides the head and the face board (on) or shows them again (off); the viewer's camera stays. "
            "Preview only: nothing of this is exported.")
SEE_TIP = "Puts the first-person camera into the viewer's selected pane. The meshes stay as they are."
FOLLOW_TAKE_TIP = ("While the window is open: opening a take that ends in %s turns the 1P view mesh on, any other take "
                   "turns it off. A click on the mesh button stays until the next take change.")
LINK_POLL_MS = 500
LINK_TIMEOUT_S = 300.0      # s a background import may take before it is stopped
SEND_TIP = "After the export, the open Unreal editor of this project imports the clips. Nothing runs in Unreal at other times."
HEADLESS_TIP = ("Starts Unreal without a window for the import, about 10-20 seconds. Never while an editor is open.")
VERIFY_TIP = ("Compares every joint on every frame of the written file with the live scene.\n"
              "About doubles the export time. A file that differs is kept as <name>.fbx.rejected.")

STYLE = """
QWidget#groupHeader { background-color: #3a3a3a; border-radius: 3px; }
QLabel#groupTitle { font-weight: bold; }
QLabel#dim { color: %(dim)s; }
QLabel#message { color: %(red)s; font-size: 11pt; padding: 24px; }
QLineEdit[invalid="true"] { border: 1px solid %(red)s; }
QPushButton#primary { min-height: 30px; font-weight: bold; }
QTreeWidget::item { padding: 1px 0px; }
""" % {"dim": DIM, "red": RED}

_window = None
# Tests point this at a temporary ini file so they never touch the user's settings (tests/test_ui.py sets it on import).
SETTINGS_FILE: Optional[str] = None


def _settings() -> QtCore.QSettings:
    if SETTINGS_FILE:
        return QtCore.QSettings(SETTINGS_FILE, QtCore.QSettings.Format.IniFormat)
    return QtCore.QSettings("UEBridge", "UEBridge")


def _setting_bool(key: str, default: bool) -> bool:
    v = _settings().value(key, default)
    if isinstance(v, str):
        return v.strip().lower() in ("1", "true", "yes")
    return bool(v)


# MARK: Helpers

def get_motionbuilder_main_window():
    """MotionBuilder's main window (same search as the old exporter): title match first, then the largest top level."""
    tops = QtWidgets.QApplication.topLevelWidgets()
    for w in tops:
        if "MotionBuilder" in w.windowTitle() and w.parentWidget() is None:
            return w
    tops = [w for w in tops if not isinstance(w, BridgeWindow)]
    return max(tops, key=lambda w: w.width() * w.height()) if tops else None


def _set_invalid(widget: QtWidgets.QWidget, reason: Optional[str], tip: str = "") -> None:
    widget.setProperty("invalid", bool(reason))
    widget.setToolTip(reason or tip)
    widget.style().unpolish(widget)
    widget.style().polish(widget)


def _dim_placeholder(edit: QtWidgets.QLineEdit) -> None:
    # MotionBuilder's dark theme draws placeholder text nearly black on a dark field
    pal = edit.palette()
    pal.setColor(QtGui.QPalette.ColorRole.PlaceholderText, QtGui.QColor(DIM))
    edit.setPalette(pal)


def _scrolling(w: QtWidgets.QWidget) -> QtWidgets.QScrollArea:
    """w inside a frameless, resizable scroll area: a small window scrolls instead of clipping."""
    sa = QtWidgets.QScrollArea()
    sa.setWidget(w)
    sa.setWidgetResizable(True)
    sa.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
    return sa


def _shrinkable(label: QtWidgets.QLabel) -> QtWidgets.QLabel:
    """A one-line label (a path) that may be cut instead of forcing the window's width."""
    label.setSizePolicy(QtWidgets.QSizePolicy.Policy.Ignored, QtWidgets.QSizePolicy.Policy.Preferred)
    label.setMinimumWidth(1)
    return label


def _dim_label(text: str = "") -> QtWidgets.QLabel:
    lab = QtWidgets.QLabel(text)
    lab.setObjectName("dim")
    lab.setWordWrap(True)
    return lab


def _small_button(text: str, tip: str) -> QtWidgets.QToolButton:
    b = QtWidgets.QToolButton()
    b.setText(text)
    b.setToolTip(tip)
    b.setAutoRaise(True)
    return b


def open_folder(path: Optional[str]) -> bool:
    folder = path if path and os.path.isdir(path) else m.nearest_existing_folder(path)
    if not folder:
        return False
    os.startfile(folder)
    return True


# MARK: Folder picker

class FolderPicker(QtWidgets.QDialog):
    """Tree of the folders below Content; returns the picked folder as a /Game path."""

    def __init__(self, cfg: dict, current: str, parent=None):
        super().__init__(parent)
        self.cfg = cfg
        self.setWindowTitle("Pick a game folder")
        self.resize(420, 520)
        lay = QtWidgets.QVBoxLayout(self)
        self.fs = QtWidgets.QFileSystemModel(self)
        self.fs.setFilter(QtCore.QDir.Filter.Dirs | QtCore.QDir.Filter.NoDotAndDotDot)
        content = cfg["content_dir_abs"]
        self.fs.setRootPath(content)
        self.view = QtWidgets.QTreeView()
        self.view.setModel(self.fs)
        self.view.setRootIndex(self.fs.index(content))
        for c in range(1, self.fs.columnCount()):
            self.view.hideColumn(c)
        self.view.setHeaderHidden(True)
        self.view.doubleClicked.connect(lambda _i: self.accept())
        lay.addWidget(QtWidgets.QLabel("%s = %s" % (cfg["game_root"], m.pj.norm(content))))
        lay.addWidget(self.view, 1)
        self.path_label = QtWidgets.QLabel()
        self.path_label.setObjectName("dim")
        lay.addWidget(self.path_label)
        bb = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.StandardButton.Ok |
                                        QtWidgets.QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        self.view.selectionModel().currentChanged.connect(lambda *_: self.path_label.setText(self.game_path() or ""))
        if current:
            idx = self.fs.index(m.game_folder_to_dir(cfg, current))
            if idx.isValid():
                self.view.setCurrentIndex(idx)
                self.view.scrollTo(idx)

    def game_path(self) -> Optional[str]:
        idx = self.view.currentIndex()
        if not idx.isValid():
            return None
        return m.dir_to_game_folder(self.cfg, self.fs.filePath(idx))


# MARK: Group header

class GroupHeader(QtWidgets.QWidget):
    """Row widget of a group item: title, checked/total, all/none, game folder, camera family."""

    def __init__(self, win: "BridgeWindow", key: str, label: str):
        super().__init__()
        self.win, self.key = win, key
        self.setObjectName("groupHeader")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        lay = QtWidgets.QHBoxLayout(self)
        lay.setContentsMargins(4, 2, 4, 2)
        lay.setSpacing(4)
        self.title = QtWidgets.QLabel(label)
        self.title.setObjectName("groupTitle")
        self.count = QtWidgets.QLabel("0/0")
        self.count.setObjectName("dim")
        self.count.setToolTip("checked / exportable takes")
        self.all_btn = _small_button("All", "Check every take of this group")
        self.none_btn = _small_button("None", "Uncheck every take of this group")
        self.all_btn.clicked.connect(lambda: win.check_group(key, True))
        self.none_btn.clicked.connect(lambda: win.check_group(key, False))
        self.folder = QtWidgets.QLineEdit()
        self.folder.setMinimumWidth(60)
        _dim_placeholder(self.folder)
        self.folder_tip = ("Game folder of this group (%s/...). Takes export to <folder>/<prefix><take>."
                           % (win.model.cfg or {}).get("game_root", "/Game"))
        if key == m.NO_GROUP:
            self.folder_tip = "The default game folder: used by takes before the first group and by groups without a folder."
        self.folder.setToolTip(self.folder_tip)
        self.folder.textEdited.connect(lambda t: win.set_group_folder(key, t, from_widget=True))
        self.pick = _small_button("...", "Pick a folder that exists below Content")
        self.pick.clicked.connect(lambda: win.pick_folder(key))
        self.family = QtWidgets.QComboBox()
        self.family.addItems(list(m.FAMILIES))
        self.family.setToolTip("Camera curve family of this first-person group: action -> act_*, bob -> bob_*")
        self.family.currentTextChanged.connect(lambda t: win.set_group_family(key, t))
        lay.addWidget(self.title)
        lay.addWidget(self.count)
        lay.addWidget(self.all_btn)
        lay.addWidget(self.none_btn)
        lay.addStretch(1)
        lay.addWidget(self.folder, 3)
        lay.addWidget(self.pick)
        lay.addWidget(self.family)

    def show_group(self, g: m.GroupView) -> None:
        c, n = g.counts()
        self.count.setText("%d/%d" % (c, n))
        if not self.folder.hasFocus() and self.folder.text() != g.game_path:
            self.folder.setText(g.game_path)
            _set_invalid(self.folder, None, self.folder_tip)
        self.folder.setPlaceholderText(g.placeholder)
        self.family.setVisible(g.is_1p)
        if self.family.currentText() != g.family:
            self.family.blockSignals(True)
            self.family.setCurrentText(g.family)
            self.family.blockSignals(False)


# MARK: Window

class BridgeWindow(QtWidgets.QMainWindow):
    TAKE_COLS = ["Take", "Kind", "Range", "Unreal asset", "Last export"]
    GAME_COLS = ["Name", "FBX on disk", "Take"]

    def __init__(self, parent=None, model: Optional[m.BridgeModel] = None):
        super().__init__(parent)
        self.setWindowFlags(Qt.WindowType.Window)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self.setWindowTitle("UE Bridge")
        self.setMinimumSize(MIN_W, MIN_H)
        self.resize(960, 760)
        geo = _settings().value(GEOMETRY_KEY)
        if isinstance(geo, (QtCore.QByteArray, bytes)) and len(geo):
            self.restoreGeometry(QtCore.QByteArray(geo))
        self.setStyleSheet(STYLE)
        self.model = model or m.BridgeModel()
        self.group_items: Dict[str, QtWidgets.QTreeWidgetItem] = {}
        self.headers: Dict[str, GroupHeader] = {}
        self.take_items: Dict[str, QtWidgets.QTreeWidgetItem] = {}
        self._structure = None
        self._sig = None
        self._busy = False
        self._updating = False
        self._replan = False
        self._game_stale = True
        self.game_entries: List[dict] = []
        self.confirm = self._confirm_dialog  # tests replace it
        self._th_list = None            # Take Handler's take_list we listen to (re-found when gone or replaced)
        self._last_take = m.current_take_name()
        self.cam_dry_seconds = 0.0      # how long the last camera dry run took (tests report it)
        self._build_ui()
        self._save_timer = QtCore.QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(SAVE_DELAY_MS)
        self._save_timer.timeout.connect(self.flush)
        self._watch = QtCore.QTimer(self)
        self._watch.setInterval(WATCH_MS)
        self._watch.timeout.connect(self.check_scene)
        self._watch.start()
        self._link_timer = QtCore.QTimer(self)
        self._link_timer.setInterval(LINK_POLL_MS)
        self._link_timer.timeout.connect(self.poll_unreal)
        self._link_started = 0.0
        self._th_timer = QtCore.QTimer(self)
        self._th_timer.setInterval(TAKE_HANDLER_POLL_MS)
        self._th_timer.timeout.connect(self._poll_take_handler)
        # The take-change callback only starts this; the work runs after MotionBuilder's take switch has finished.
        self._take_timer = QtCore.QTimer(self)
        self._take_timer.setSingleShot(True)
        self._take_timer.setInterval(0)
        self._take_timer.timeout.connect(self.take_changed)
        self._take_cb = _take_change_callback(self)
        m.take_change_callbacks(True, self._take_cb)
        cb = self._take_cb
        self.destroyed.connect(lambda *_: m.take_change_callbacks(False, cb))
        self.refresh()

    # MARK: Build

    def _build_ui(self) -> None:
        central = QtWidgets.QWidget()
        self.setCentralWidget(central)
        root = QtWidgets.QVBoxLayout(central)
        root.setContentsMargins(10, 10, 10, 6)
        root.setSpacing(8)

        top = QtWidgets.QGridLayout()
        top.setHorizontalSpacing(8)
        self.project_label = QtWidgets.QLabel()
        self.scene_label = QtWidgets.QLabel()
        self.fps_label = QtWidgets.QLabel()
        for lab in (self.project_label, self.scene_label, self.fps_label):
            lab.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            _shrinkable(lab)
        top.addWidget(QtWidgets.QLabel("Project:"), 0, 0)
        top.addWidget(self.project_label, 0, 1)
        top.addWidget(QtWidgets.QLabel("Scene:"), 1, 0)
        top.addWidget(self.scene_label, 1, 1)
        top.addWidget(QtWidgets.QLabel("Frame rate:"), 2, 0)
        top.addWidget(self.fps_label, 2, 1)
        top.setColumnStretch(1, 1)
        self.refresh_btn = QtWidgets.QPushButton("Refresh")
        self.refresh_btn.setToolTip("Re-read the scene's takes and its bridge data")
        self.refresh_btn.clicked.connect(self.refresh)
        top.addWidget(self.refresh_btn, 0, 2, 2, 1, Qt.AlignmentFlag.AlignTop)
        root.addLayout(top)

        self.stack = QtWidgets.QStackedWidget()
        self.tabs = QtWidgets.QTabWidget()
        self.tabs.addTab(_scrolling(self._build_export_tab()), "Export")
        self.tabs.addTab(_scrolling(self._build_game_tab()), "Game")
        self.tabs.addTab(_scrolling(self._build_1p_tab()), "First person")
        self.tabs.addTab(_scrolling(self._build_face_tab()), "Face")
        self.tabs.setUsesScrollButtons(True)
        self.tabs.currentChanged.connect(self._tab_changed)
        self.message = QtWidgets.QLabel()
        self.message.setObjectName("message")
        self.message.setWordWrap(True)
        self.message.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.message.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.stack.addWidget(self.tabs)
        self.stack.addWidget(self.message)
        root.addWidget(self.stack, 1)

        self.status_label = QtWidgets.QLabel()
        self.status_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        _shrinkable(self.status_label)
        self.statusBar().addWidget(self.status_label, 1)

    def _build_export_tab(self) -> QtWidgets.QWidget:
        w = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(w)
        lay.setContentsMargins(6, 6, 6, 6)
        self.tree = QtWidgets.QTreeWidget()
        self.tree.setColumnCount(len(self.TAKE_COLS))
        self.tree.setHeaderLabels(self.TAKE_COLS)
        self.tree.setSelectionMode(QtWidgets.QAbstractItemView.SelectionMode.ExtendedSelection)
        self.tree.setUniformRowHeights(False)
        self.tree.setRootIsDecorated(True)
        hdr = self.tree.header()
        hdr.setStretchLastSection(False)
        for c, mode in enumerate([QtWidgets.QHeaderView.ResizeMode.Interactive,
                                  QtWidgets.QHeaderView.ResizeMode.ResizeToContents,
                                  QtWidgets.QHeaderView.ResizeMode.ResizeToContents,
                                  QtWidgets.QHeaderView.ResizeMode.Stretch,
                                  QtWidgets.QHeaderView.ResizeMode.ResizeToContents]):
            hdr.setSectionResizeMode(c, mode)
        self.tree.setColumnWidth(0, 200)
        self.tree.itemChanged.connect(self._item_changed)
        self.tree.itemExpanded.connect(lambda it: self._expanded(it, True))
        self.tree.itemCollapsed.connect(lambda it: self._expanded(it, False))
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._take_menu)
        lay.addWidget(self.tree, 3)

        opts = QtWidgets.QGridLayout()
        opts.addWidget(QtWidgets.QLabel("Default folder:"), 0, 0)
        self.default_edit = QtWidgets.QLineEdit()
        self.default_edit.setMinimumWidth(40)
        self.default_tip = "Used by takes before the first group and by groups without a folder of their own"
        self.default_edit.setToolTip(self.default_tip)
        self.default_edit.textEdited.connect(lambda t: self.set_group_folder(m.NO_GROUP, t, from_widget=True))
        opts.addWidget(self.default_edit, 0, 1)
        self.default_pick = _small_button("...", "Pick a folder that exists below Content")
        self.default_pick.clicked.connect(lambda: self.pick_folder(m.NO_GROUP))
        opts.addWidget(self.default_pick, 0, 2)
        opts.addWidget(QtWidgets.QLabel("Prefix:"), 0, 3)
        self.prefix_edit = QtWidgets.QLineEdit()
        self.prefix_edit.setToolTip("Put in front of every take name to make the asset name (e.g. A_)")
        self.prefix_edit.setMaximumWidth(140)
        self.prefix_edit.setMinimumWidth(30)
        self.prefix_edit.textEdited.connect(self.set_prefix)
        opts.addWidget(self.prefix_edit, 0, 4)
        opts.setColumnStretch(1, 1)
        lay.addLayout(opts)

        run = QtWidgets.QHBoxLayout()
        self.verify_cb = QtWidgets.QCheckBox("Verify against the scene")
        self.verify_cb.setToolTip(VERIFY_TIP)
        self.queue_cb = QtWidgets.QCheckBox("Queue for Unreal")
        self.queue_cb.setChecked(True)
        self.queue_cb.setToolTip("Add every exported take to Unreal's import queue")
        # Per-user options in QSettings; `clicked` (user only) writes them, so code and tests calling setChecked never do.
        self.send_cb = QtWidgets.QCheckBox("Send to Unreal")
        self.send_cb.setToolTip(SEND_TIP)
        self.send_cb.setChecked(_setting_bool("export/send_to_unreal", True))
        self.send_cb.clicked.connect(lambda v: _settings().setValue("export/send_to_unreal", bool(v)))
        self.headless_cb = QtWidgets.QCheckBox("Import in the background")
        self.headless_cb.setToolTip("When Unreal is closed. " + HEADLESS_TIP)
        self.headless_cb.setChecked(_setting_bool("export/headless_import", True))
        self.headless_cb.clicked.connect(lambda v: _settings().setValue("export/headless_import", bool(v)))
        self.send_cb.toggled.connect(self.headless_cb.setEnabled)
        self.headless_cb.setEnabled(self.send_cb.isChecked())
        self.export_btn = QtWidgets.QPushButton("Export checked")
        self.export_btn.setObjectName("primary")
        self.export_btn.setToolTip("Export every checked take (right-click a take to export only that one)")
        self.export_btn.clicked.connect(lambda: self.export_takes(None))
        checks = QtWidgets.QGridLayout()
        checks.setContentsMargins(0, 0, 0, 0)
        for i, cb in enumerate((self.verify_cb, self.queue_cb, self.send_cb, self.headless_cb)):
            checks.addWidget(cb, i // 2, i % 2)
        run.addLayout(checks)
        run.addStretch(1)
        run.addWidget(self.export_btn, 0, Qt.AlignmentFlag.AlignBottom)
        lay.addLayout(run)

        self.progress = QtWidgets.QProgressBar()
        self.progress.setRange(0, 1)
        self.progress.setValue(0)
        lay.addWidget(self.progress)

        res_row = QtWidgets.QHBoxLayout()
        self.results = QtWidgets.QListWidget()
        self.results.setToolTip("Result of the last export; select a line and press Open folder")
        self.results.setMinimumHeight(90)
        self.results.itemSelectionChanged.connect(self._result_selected)
        self.results.itemDoubleClicked.connect(lambda _i: self.open_result_folder())
        res_row.addWidget(self.results, 1)
        self.open_btn = QtWidgets.QPushButton("Open folder")
        self.open_btn.setToolTip("Open the folder of the selected result's FBX")
        self.open_btn.setEnabled(False)
        self.open_btn.clicked.connect(self.open_result_folder)
        res_row.addWidget(self.open_btn, 0, Qt.AlignmentFlag.AlignTop)
        lay.addLayout(res_row, 1)
        return w

    def _build_game_tab(self) -> QtWidgets.QWidget:
        w = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(w)
        lay.setContentsMargins(6, 6, 6, 6)
        self.game_source = _dim_label()
        lay.addWidget(self.game_source)
        self.game_filter = QtWidgets.QLineEdit()
        self.game_filter.setPlaceholderText("Filter (part of the path)")
        _dim_placeholder(self.game_filter)
        self.game_filter.setClearButtonEnabled(True)
        self.game_filter.textChanged.connect(lambda _t: self._fill_game_tree())
        lay.addWidget(self.game_filter)
        self.game_tree = QtWidgets.QTreeWidget()
        self.game_tree.setHeaderLabels(self.GAME_COLS)
        self.game_tree.setSelectionMode(QtWidgets.QAbstractItemView.SelectionMode.ExtendedSelection)
        gh = self.game_tree.header()
        gh.setStretchLastSection(False)
        gh.setSectionResizeMode(0, QtWidgets.QHeaderView.ResizeMode.Stretch)
        gh.setSectionResizeMode(1, QtWidgets.QHeaderView.ResizeMode.ResizeToContents)
        gh.setSectionResizeMode(2, QtWidgets.QHeaderView.ResizeMode.ResizeToContents)
        self.game_tree.itemSelectionChanged.connect(self._game_selection_changed)
        self.game_tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.game_tree.customContextMenuRequested.connect(self._game_menu)
        lay.addWidget(self.game_tree, 1)
        row = QtWidgets.QHBoxLayout()
        self.import_btn = QtWidgets.QPushButton("Import as take")
        self.import_btn.clicked.connect(self.import_selected)
        self.link_btn = QtWidgets.QPushButton("Link to take...")
        self.link_btn.setToolTip("Make a scene take export to the selected asset")
        self.link_btn.clicked.connect(lambda: self._link_menu().exec(QtGui.QCursor.pos()))
        row.addWidget(self.import_btn)
        row.addWidget(self.link_btn)
        row.addStretch(1)
        lay.addLayout(row)
        self.game_result = QtWidgets.QLabel()
        self.game_result.setWordWrap(True)
        self.game_result.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        lay.addWidget(self.game_result)
        return w

    def _build_1p_tab(self) -> QtWidgets.QWidget:
        w = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(w)
        lay.setContentsMargins(12, 12, 12, 12)
        lay.setSpacing(10)
        self.cam_status = QtWidgets.QLabel()
        self.cam_status.setWordWrap(True)
        lay.addWidget(self.cam_status)
        self.cam_btn = QtWidgets.QPushButton("Add camera control")
        self.cam_btn.clicked.connect(self.ensure_camera)
        self.cam_btn.setMinimumHeight(28)
        lay.addWidget(self.cam_btn, 0, Qt.AlignmentFlag.AlignLeft)

        def with_note(button: QtWidgets.QPushButton) -> Tuple[QtWidgets.QWidget, QtWidgets.QLabel]:
            row = QtWidgets.QWidget()
            h = QtWidgets.QHBoxLayout(row)
            h.setContentsMargins(0, 0, 0, 0)
            h.setSpacing(8)
            button.setMinimumHeight(28)
            note = _dim_label()
            h.addWidget(button, 0, Qt.AlignmentFlag.AlignTop)
            h.addWidget(note, 1)
            return row, note

        self.twin_btn = QtWidgets.QPushButton("Make 1P twin")
        self.twin_btn.clicked.connect(self.make_twins)
        row, self.twin_targets = with_note(self.twin_btn)
        lay.addWidget(row)

        view = QtWidgets.QGridLayout()
        view.setContentsMargins(0, 0, 0, 0)
        view.setHorizontalSpacing(8)
        self.see_btn = QtWidgets.QPushButton("See 1P view")
        self.see_btn.clicked.connect(self.look_through_camera)
        self.mesh_btn = QtWidgets.QPushButton("1P view mesh")
        self.mesh_btn.setCheckable(True)
        self.mesh_btn.clicked.connect(self.set_first_person_view)
        self.follow_take_cb = QtWidgets.QCheckBox("Follow the take")
        self.follow_take_cb.setChecked(_setting_bool(FOLLOW_TAKE_KEY, True))
        self.follow_take_cb.clicked.connect(lambda v: _settings().setValue(FOLLOW_TAKE_KEY, bool(v)))  # user clicks only
        for b in (self.see_btn, self.mesh_btn):
            b.setMinimumHeight(28)
        view.addWidget(self.see_btn, 0, 0)
        view.addWidget(self.mesh_btn, 0, 1)
        view.addWidget(self.follow_take_cb, 0, 2)
        view.setColumnStretch(3, 1)
        lay.addLayout(view)
        self.fpv_status = QtWidgets.QLabel()
        self.fpv_status.setWordWrap(True)
        lay.addWidget(self.fpv_status)

        self.follow_row = QtWidgets.QWidget()
        fl = QtWidgets.QVBoxLayout(self.follow_row)
        fl.setContentsMargins(0, 0, 0, 0)
        fl.setSpacing(6)
        fl.addWidget(QtWidgets.QLabel("Camera from head motion:"))
        grid = QtWidgets.QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        self.follow_pos = QtWidgets.QSpinBox()
        self.follow_rot = QtWidgets.QSpinBox()
        self.follow_smooth = QtWidgets.QSpinBox()
        for i, (label, spin, hi, tip) in enumerate((
                ("position %", self.follow_pos, 200, "How much of the eyes' movement the camera gets"),
                ("rotation %", self.follow_rot, 200, "How much of the head's turn the camera gets"),
                ("smooth (frames)", self.follow_smooth, 31, "Centred average over this many frames"))):
            spin.setRange(0, hi)
            spin.setToolTip(tip)
            grid.addWidget(QtWidgets.QLabel(label), i, 0)
            grid.addWidget(spin, i, 1)
        self.follow_blend = QtWidgets.QDoubleSpinBox()
        self.follow_blend.setRange(0.0, 5.0)
        self.follow_blend.setSingleStep(0.05)
        self.follow_blend.setDecimals(2)
        self.follow_blend.setToolTip("Re-based twin: seconds over which the camera's travel eases back to its zero pose "
                                     "at the end of the take (0 = no blend back)")
        grid.addWidget(QtWidgets.QLabel("Blend back (s)"), 3, 0)
        grid.addWidget(self.follow_blend, 3, 1)
        grid.setColumnStretch(2, 1)
        fl.addLayout(grid)
        self.follow_btn = QtWidgets.QPushButton("Bake onto 1P takes")
        self.follow_btn.clicked.connect(self.bake_head_follow)
        row, self.bake_targets = with_note(self.follow_btn)
        fl.addWidget(row)
        self._follow_defaults = None
        lay.addWidget(self.follow_row)
        self.fp_result = QtWidgets.QLabel()
        self.fp_result.setWordWrap(True)
        self.fp_result.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        lay.addWidget(self.fp_result)
        lay.addWidget(_dim_label(HELP_1P))
        lay.addStretch(1)
        return w

    def _build_face_tab(self) -> QtWidgets.QWidget:
        w = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(w)
        lay.setContentsMargins(12, 12, 12, 12)
        lay.setSpacing(10)
        self.face_status = QtWidgets.QLabel()
        self.face_status.setWordWrap(True)
        self.face_status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        lay.addWidget(self.face_status)
        self.face_btn = QtWidgets.QPushButton("Add / update face")
        self.face_btn.clicked.connect(self.ensure_face)
        self.face_reset_btn = QtWidgets.QPushButton("Reset controls on this frame")
        self.face_reset_btn.clicked.connect(self.reset_face_controls)
        self.face_select_btn = QtWidgets.QPushButton("Select all face controls")
        self.face_select_btn.clicked.connect(self.select_face_controls)
        self.face_remove_btn = QtWidgets.QPushButton("Remove face board")
        self.face_remove_btn.clicked.connect(self.remove_face)
        for b in (self.face_btn, self.face_reset_btn, self.face_select_btn, self.face_remove_btn):
            b.setMinimumHeight(28)
            lay.addWidget(b, 0, Qt.AlignmentFlag.AlignLeft)
        self.face_result = QtWidgets.QLabel()
        self.face_result.setWordWrap(True)
        self.face_result.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        lay.addWidget(self.face_result)
        self.face_help = QtWidgets.QLabel()
        self.face_help.setObjectName("dim")
        self.face_help.setWordWrap(True)
        lay.addWidget(self.face_help)
        lay.addStretch(1)
        return w

    # MARK: Refresh

    def refresh(self) -> None:
        if self._busy:
            return
        self._save_timer.stop()
        self.model.reload()
        self._replan = False
        try:
            self._sig = m.scene_signature()
        except Exception:
            self._sig = None
        self._show_top()
        if self.model.error:
            self.message.setText(self.model.error)
            self.stack.setCurrentWidget(self.message)
            self._clear_tree()
        else:
            self.stack.setCurrentWidget(self.tabs)
            self._show_takes()
        self._game_stale = True
        if self.tabs.currentIndex() == 1:
            self.refresh_game()
        self._update_modules()
        self.take_changed()

    def check_scene(self) -> None:
        """Watch timer: reload when the scene's file name or takes changed. Only while visible and idle."""
        if self._busy or not self.isVisible():
            return
        try:
            sig = m.scene_signature()
        except Exception:
            return
        if sig != self._sig:
            self.refresh()

    def _show_top(self) -> None:
        cfg = self.model.cfg
        if cfg:
            self.project_label.setText("%s   <span style='color:%s'>%s</span>" % (cfg.get("name", "?"), DIM, cfg["root"]))
        else:
            self.project_label.setText("<span style='color:%s'>(none)</span>" % DIM)
        self.scene_label.setText(m.pj.norm(self.model.scene_path) if self.model.scene_path else "(never saved)")
        fps = self.model.fps
        if cfg:
            want = float(cfg.get("fps", 30))
            ok = abs(fps - want) <= 1e-3
            self.fps_label.setText("<span style='color:%s'>%g fps</span>  (project %g fps)" % (GREEN if ok else RED, fps, want))
        else:
            self.fps_label.setText("%g fps" % fps)

    def _clear_tree(self) -> None:
        self._updating = True
        self.tree.clear()
        self._updating = False
        self.group_items, self.headers, self.take_items = {}, {}, {}
        self._structure = None

    def _show_takes(self) -> None:
        mod = self.model
        structure = tuple((g.key, g.label, tuple(r.name for r in g.rows)) for g in mod.groups)
        self._updating = True
        try:
            if structure != self._structure:
                self._rebuild_tree()
                self._structure = structure
            for g in mod.groups:
                self.headers[g.key].show_group(g)
                gi = self.group_items[g.key]
                if gi.isExpanded() == g.collapsed:
                    gi.setExpanded(not g.collapsed)
                for r in g.rows:
                    self._fill_row(self.take_items[r.name], r)
            data = mod.data or {}
            if not self.default_edit.hasFocus():
                self.default_edit.setText(data.get("default_game_path") or "")
                _set_invalid(self.default_edit, None, self.default_tip)
            if not self.prefix_edit.hasFocus():
                self.prefix_edit.setText(data.get("prefix") or "")
        finally:
            self._updating = False

    def _rebuild_tree(self) -> None:
        self.tree.clear()
        self.group_items, self.headers, self.take_items = {}, {}, {}
        for g in self.model.groups:
            gi = QtWidgets.QTreeWidgetItem(self.tree)
            gi.setData(0, USER, ("group", g.key))
            gi.setFlags(Qt.ItemFlag.ItemIsEnabled)
            gi.setFirstColumnSpanned(True)
            header = GroupHeader(self, g.key, g.label)
            self.tree.setItemWidget(gi, 0, header)
            gi.setSizeHint(0, header.sizeHint())
            self.group_items[g.key] = gi
            self.headers[g.key] = header
            for r in g.rows:
                it = QtWidgets.QTreeWidgetItem(gi)
                it.setData(0, USER, ("take", r.name))
                self.take_items[r.name] = it
            gi.setExpanded(not g.collapsed)

    def _fill_row(self, it: QtWidgets.QTreeWidgetItem, r: m.TakeRow) -> None:
        if r.skip:
            it.setFlags(Qt.ItemFlag.NoItemFlags)
            it.setToolTip(0, "Takes ending in [X] are unfinished and never export")
        else:
            it.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsUserCheckable)
            it.setToolTip(0, r.name)
        it.setText(0, r.name)
        it.setCheckState(0, CHECKED if r.checked else UNCHECKED)
        it.setText(1, r.tag_text)
        it.setForeground(1, QtGui.QBrush(QtGui.QColor(DIM)))
        it.setToolTip(1, r.pair_note or ("first-person take of %r" % r.pair_name if r.kind == "1P" else "third-person take"))
        it.setText(2, r.range_text)
        if r.skip:
            it.setText(3, "skipped")
            it.setToolTip(3, "")
            it.setForeground(3, QtGui.QBrush(QtGui.QColor(DIM)))
        elif r.problem:
            it.setText(3, r.problem)
            it.setToolTip(3, r.problem)
            it.setForeground(3, QtGui.QBrush(QtGui.QColor(RED)))
        else:
            it.setText(3, (r.asset or "") + ("   (linked)" if r.linked else ""))
            it.setToolTip(3, (r.asset or "") + ("\nset by a link from the Game tab" if r.linked else ""))
            it.setForeground(3, QtGui.QBrush(QtGui.QColor(DIM)))
        if r.last_ok is None:
            it.setText(4, "")
            it.setToolTip(4, "never exported")
        elif r.last_ok:
            it.setText(4, "✔ " + m.local_time(r.last_utc))
            it.setForeground(4, QtGui.QBrush(QtGui.QColor(GREEN)))
            it.setToolTip(4, "last export ok")
        else:
            it.setText(4, "✖ " + m.local_time(r.last_utc))
            it.setForeground(4, QtGui.QBrush(QtGui.QColor(RED)))
            it.setToolTip(4, r.last_error or "failed")

    def _update_modules(self) -> None:
        cam, cam_why = m.optional_module("camera", m.CAMERA_ATTRS)
        imp, imp_why = m.optional_module("importer", m.IMPORTER_ATTRS)
        ok = not self.model.error
        self._update_camera(cam, cam_why)
        self.importer_why = imp_why
        fol = self.model.follow_config()
        cam_follow = bool(cam) and callable(getattr(cam, "bake_head_follow", None))
        self._follow_why = ("The project config has no camera.follow block" if not fol else
                            "" if cam_follow else "Camera control " + (cam_why or "has no bake_head_follow"))
        self.follow_row.setEnabled(bool(fol) and cam_follow and ok)
        self.follow_row.setToolTip(self._follow_why)
        if fol:
            # Defaults from the config only when they change, so a refresh keeps the user's numbers.
            key = (fol.get("amount", 1.0), fol.get("rotation_amount", 1.0), fol.get("smooth_frames", 0),
                   fol.get("blend_back_s", 0.25))
            if key != self._follow_defaults:
                self._follow_defaults = key
                self.follow_pos.setValue(int(round(float(key[0]) * 100)))
                self.follow_rot.setValue(int(round(float(key[1]) * 100)))
                self.follow_smooth.setValue(int(key[2]))
                self.follow_blend.setValue(float(key[3]))
        self.update_targets()
        self._update_view()
        self._update_face()
        self._game_selection_changed()

    def _update_camera(self, cam=None, cam_why: str = "") -> None:
        """The camera button only when it has something to do: no rig = Add, an outdated rig (dry run) = Update."""
        if cam is None and not cam_why:
            cam, cam_why = m.optional_module("camera", m.CAMERA_ATTRS)
        t0 = time.perf_counter()
        state, changes = self.model.camera_needs()
        self.cam_dry_seconds = time.perf_counter() - t0
        status = self.model.camera_status()
        if state == "missing":
            self.cam_btn.setText("Add camera control")
            tip = "Create camera_CTRL and Camera_1P from the project's camera numbers"
        elif state == "outdated":
            self.cam_btn.setText("Update camera control (%d changes)" % len(changes))
            tip = "The rig is older than the project config or this tool. This would:\n" + "\n".join(changes)
            status += " (out of date: %d changes)" % len(changes)
        else:
            self.cam_btn.setText("Add / update camera control")
            tip = "Create or update camera_CTRL and Camera_1P" + ("\n(could not check: %s)" % changes[0] if changes else "")
        self.cam_btn.setVisible(state != "current")
        self.cam_btn.setEnabled(bool(cam) and not self.model.error)
        self.cam_btn.setToolTip(cam_why or tip)
        self.cam_status.setText(status)

    def _update_view(self) -> None:
        why = self.model.view_unavailable() if not self.model.error else self.model.error
        self.mesh_btn.setEnabled(not why)
        self.mesh_btn.setToolTip(why or VIEW_TIP)
        self.follow_take_cb.setEnabled(not why)
        suffix = (self.model.cfg or {}).get("pair_suffix", "_1P")
        self.follow_take_cb.setToolTip(why or FOLLOW_TAKE_TIP % suffix)
        see_why = self.model.look_through_unavailable()
        self.see_btn.setEnabled(not see_why)
        self.see_btn.setToolTip(see_why or SEE_TIP)
        state = self.model.first_person_view_state()
        self.fpv_status.setText(state)
        blocked = self.mesh_btn.blockSignals(True)
        self.mesh_btn.setChecked(not why and state.startswith("First-person view: on"))
        self.mesh_btn.blockSignals(blocked)

    def _update_face(self) -> None:
        face, face_why = m.optional_module("face", m.FACE_ATTRS)
        has = self.model.has_face_block() and not self.model.error
        why = (m.NO_FACE_BLOCK if not self.model.has_face_block() else
               self.model.error or ("Face " + face_why if face is None else ""))
        tips = ((self.face_btn, "Write the game's face shapes onto the meshes and build or update the control board. "
                                "Existing controls, their keys and values are kept."),
                (self.face_reset_btn, "Set every board control's translation and every fine-detail property to 0 on the "
                                      "current frame. Only those that already have keys in this take get a key; "
                                      "nothing else is keyed."),
                (self.face_select_btn, "Select every board control and the fine-detail control (nothing else), ready to key them all"),
                (self.face_remove_btn, "Delete the board, its picture and preview wiring. The shapes on the meshes stay; "
                                       "the controls' keys are deleted with the board."))
        for b, tip in tips:
            b.setEnabled(bool(face) and has)
            b.setToolTip(why or tip)
        self.face_status.setText(self.model.face_status())
        self.face_help.setText(self.model.face_help() if self.model.has_face_block() else "")

    # MARK: Edits (forwarded to the model)

    def _schedule_save(self, replan: bool = False) -> None:
        self._replan = self._replan or replan
        self._save_timer.start()

    def flush(self) -> None:
        """Write pending edits now (the debounce timer calls this); re-plan when an edit changes asset paths."""
        self._save_timer.stop()
        if self._busy:
            return
        if self._replan:
            self.refresh()
            return
        err = self.model.flush()
        if err:
            self.set_status("Could not save: %s" % err, error=True)

    def set_group_folder(self, key: str, text: str, from_widget: bool = False) -> Optional[str]:
        err = self.model.set_group_folder(key, text)
        widget = self.default_edit if key == m.NO_GROUP else (self.headers[key].folder if key in self.headers else None)
        if widget is not None:
            if not from_widget:
                widget.setText(text)
            tip = self.default_tip if key == m.NO_GROUP else self.headers[key].folder_tip
            _set_invalid(widget, err, tip)
        if err:
            self.set_status("Game folder not saved: %s" % err, error=True)
        else:
            self._schedule_save(replan=True)
        return err

    def set_group_family(self, key: str, family: str) -> None:
        if self._updating:
            return
        self.model.set_group_family(key, family)
        self._schedule_save(replan=True)

    def set_prefix(self, text: str) -> None:
        if self.prefix_edit.text() != text:
            self.prefix_edit.setText(text)
        self.model.set_prefix(text)
        self._schedule_save(replan=True)

    def check_group(self, key: str, checked: bool) -> None:
        g = self.model.group(key)
        if g:
            self.set_checked([r.name for r in g.rows], checked)

    def set_checked(self, names, checked: bool) -> None:
        changed = self.model.set_checked(names, checked)
        if changed:
            self._show_takes()
            self._schedule_save()

    def set_collapsed(self, key: str, collapsed: bool) -> None:
        gi = self.group_items.get(key)
        if gi is not None and gi.isExpanded() == collapsed:
            gi.setExpanded(not collapsed)  # the signal stores it
        else:
            self.model.set_collapsed(key, collapsed)
            self._schedule_save()

    def _item_changed(self, it: QtWidgets.QTreeWidgetItem, col: int) -> None:
        if self._updating or col != 0:
            return
        kind = it.data(0, USER)
        if not kind or kind[0] != "take":
            return
        row = self.model.rows.get(kind[1])
        want = it.checkState(0) == CHECKED
        if row is not None and row.checked != want:
            # checking one of several selected rows checks all of them
            names = [kind[1]]
            if it.isSelected():
                names += [n for n in self.selected_takes() if n != kind[1]]
            self.set_checked(names, want)

    def _expanded(self, it: QtWidgets.QTreeWidgetItem, expanded: bool) -> None:
        if self._updating:
            return
        kind = it.data(0, USER)
        if kind and kind[0] == "group":
            self.model.set_collapsed(kind[1], not expanded)
            self._schedule_save()

    def pick_folder(self, key: str) -> None:
        cfg = self.model.cfg
        if not cfg:
            return
        if not os.path.isdir(cfg["content_dir_abs"]):
            self.set_status("No Content folder at %s" % cfg["content_dir_abs"], error=True)
            return
        g = self.model.group(key)
        current = (self.model.data or {}).get("default_game_path") if key == m.NO_GROUP else (g.game_path if g else "")
        dlg = FolderPicker(cfg, current or "", self)
        if dlg.exec() == QtWidgets.QDialog.DialogCode.Accepted and dlg.game_path():
            self.set_group_folder(key, dlg.game_path())

    # MARK: Export

    def selected_takes(self) -> List[str]:
        out = []
        for it in self.tree.selectedItems():
            kind = it.data(0, USER)
            if kind and kind[0] == "take":
                out.append(kind[1])
        return out

    def export_takes(self, names: Optional[List[str]] = None) -> List[m.ResultLine]:
        """names None = the checked takes. Results go to the result list; nothing raises."""
        if self._busy or self.model.pending_link is not None:
            return []
        self._save_timer.stop()
        self._busy = True
        self.export_btn.setEnabled(False)
        self.tree.setEnabled(False)
        self.results.clear()
        self.progress.setRange(0, 1)
        self.progress.setValue(0)

        def progress(i, n, job, res):
            self.progress.setMaximum(max(n, 1))
            self.progress.setValue(i + (0 if res is None else 1))
            if res is None:
                self.set_status("Exporting %s (%d of %d)" % (job.take.name, i + 1, n))
            QtWidgets.QApplication.processEvents()

        try:
            if self._replan:
                self.model.reload()
                self._replan = False
            send = self.send_cb.isChecked() and self.queue_cb.isChecked()
            if send:
                self.set_status("Sending to Unreal...")
                QtWidgets.QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
            try:
                lines = self.model.export(names, verify=self.verify_cb.isChecked(), queue=self.queue_cb.isChecked(),
                                          progress=progress, send=send, allow_headless=self.headless_cb.isChecked(),
                                          wait=False)
            finally:
                if send:
                    QtWidgets.QApplication.restoreOverrideCursor()
        finally:
            self._busy = False
            self.export_btn.setEnabled(self.model.pending_link is None)
            self.tree.setEnabled(True)
        self._show_results(lines)
        ok = sum(1 for l in lines if l.ok)
        self.set_status("Export: %d ok, %d failed" % (ok, len(lines) - ok), error=ok < len(lines))
        if self.model.pending_link is not None:
            self.set_status("Importing in the background...")
            self._link_started = time.time()
            self._link_timer.start()
        self.refresh()
        return lines

    def poll_unreal(self) -> Optional[List[m.ResultLine]]:
        """QTimer slot while a background import runs: shows its outcome when the process has ended."""
        timeout = time.time() - self._link_started > LINK_TIMEOUT_S
        lines = self.model.finish_unreal(timeout=timeout)
        if lines is None:
            return None
        self._link_timer.stop()
        self.export_btn.setEnabled(True)
        self._show_results(lines)
        ok = lines[-1].ok if lines else False
        self.set_status(lines[-1].text if lines else "", error=not ok)
        return lines

    def _show_results(self, lines: List[m.ResultLine]) -> None:
        self.results.clear()
        for line in lines:
            item = QtWidgets.QListWidgetItem(("✔ " if line.ok else "✖ ") + line.text)
            item.setForeground(QtGui.QBrush(QtGui.QColor(GREEN if line.ok else RED)))
            item.setToolTip(line.text if not line.fbx else "%s\n%s" % (line.text, line.fbx))
            item.setData(USER, line.fbx)
            self.results.addItem(item)

    def _result_selected(self) -> None:
        it = self.results.currentItem()
        self.open_btn.setEnabled(bool(it and it.data(USER)))

    def result_folder(self) -> Optional[str]:
        it = self.results.currentItem()
        fbx = it.data(USER) if it else None
        if not fbx:
            return None
        return os.path.dirname(fbx) if os.path.isdir(os.path.dirname(fbx)) else m.nearest_existing_folder(fbx)

    def open_result_folder(self) -> None:
        folder = self.result_folder()
        if folder:
            os.startfile(folder)

    def _take_menu(self, pos) -> None:
        it = self.tree.itemAt(pos)
        kind = it.data(0, USER) if it else None
        if not kind or kind[0] != "take":
            return
        row = self.model.rows.get(kind[1])
        if row is None or row.skip:
            return
        menu = QtWidgets.QMenu(self)
        menu.addAction("Export this take", lambda: self.export_takes([row.name]))
        if row.linked:
            menu.addAction("Remove the asset link", lambda: self.link_take(row.name, None))
        menu.exec(self.tree.viewport().mapToGlobal(pos))

    # MARK: Game tab

    def _tab_changed(self, index: int) -> None:
        if index == 1 and self._game_stale:
            self.refresh_game()
        if index == 2:
            self._sync_take_handler()
            self.update_targets()
            if self.isVisible():
                self._th_timer.start()
        else:
            self._th_timer.stop()

    def refresh_game(self) -> None:
        entries, source, err = self.model.game_animations()
        self.game_entries = entries
        self.game_source.setText(err if err else source)
        self._game_stale = False
        self._fill_game_tree()

    def _fill_game_tree(self) -> None:
        flt = self.game_filter.text().strip().lower()
        self.game_tree.clear()
        folders: Dict[str, QtWidgets.QTreeWidgetItem] = {}
        shown = [e for e in self.game_entries if not flt or flt in e["asset"].lower()]
        for e in shown:
            parts = e["asset"].strip("/").split("/")
            parent = None
            path = ""
            for p in parts[:-1]:
                path += "/" + p
                if path not in folders:
                    fi = QtWidgets.QTreeWidgetItem(parent or self.game_tree)
                    fi.setText(0, p)
                    fi.setFlags(Qt.ItemFlag.ItemIsEnabled)
                    folders[path] = fi
                parent = folders[path]
            leaf = QtWidgets.QTreeWidgetItem(parent or self.game_tree)
            leaf.setText(0, parts[-1])
            leaf.setToolTip(0, e["asset"] + ("\n%s frames" % e["frames"] if e.get("frames") else ""))
            leaf.setText(1, ("yes  " + e.get("fbx_time", "")) if e.get("fbx_exists") else "no")
            leaf.setToolTip(1, e.get("fbx") or "")
            leaf.setForeground(1, QtGui.QBrush(QtGui.QColor(GREEN if e.get("fbx_exists") else DIM)))
            leaf.setText(2, e.get("take") or "")
            leaf.setData(0, USER, e)
        if flt or len(shown) < 200:
            self.game_tree.expandAll()
        else:
            self.game_tree.expandToDepth(1)
        self._game_selection_changed()

    def selected_game_entries(self) -> List[dict]:
        return [it.data(0, USER) for it in self.game_tree.selectedItems() if isinstance(it.data(0, USER), dict)]

    def _game_selection_changed(self) -> None:
        sel = self.selected_game_entries()
        why = getattr(self, "importer_why", "")
        can = bool(not why and any(e.get("fbx_exists") for e in sel))
        self.import_btn.setEnabled(can)
        self.import_btn.setToolTip(why or ("Import the selected FBX files as new takes" if can else
                                           "Select animations that have an FBX on disk"))
        self.link_btn.setEnabled(len(sel) == 1 and bool(self.model.rows))

    def import_selected(self) -> List[str]:
        sel = self.selected_game_entries()
        if not sel:
            return []
        self._busy = True
        try:
            lines = self.model.import_entries(sel)
        finally:
            self._busy = False
        self.game_result.setText("\n".join(lines))
        self.refresh()
        return lines

    def _link_menu(self, entry: Optional[dict] = None) -> QtWidgets.QMenu:
        menu = QtWidgets.QMenu("Link to take", self)
        sel = [entry] if entry else self.selected_game_entries()
        if len(sel) != 1:
            menu.addAction("Select one animation first").setEnabled(False)
            return menu
        asset = sel[0]["asset"]
        for g in self.model.groups:
            names = [r.name for r in g.rows if not r.skip]
            if not names:
                continue
            sub = menu.addMenu(g.label)
            for n in names:
                sub.addAction(n, lambda n=n: self.link_take(n, asset))
        return menu

    def _game_menu(self, pos) -> None:
        it = self.game_tree.itemAt(pos)
        e = it.data(0, USER) if it else None
        if not isinstance(e, dict):
            return
        menu = QtWidgets.QMenu(self)
        a = menu.addAction("Import as take", self.import_selected)
        a.setEnabled(self.import_btn.isEnabled())
        menu.addMenu(self._link_menu(e))
        menu.exec(self.game_tree.viewport().mapToGlobal(pos))

    def link_take(self, take: str, asset: Optional[str]) -> Optional[str]:
        err = self.model.link_asset(take, asset)
        if err:
            self.set_status("Link refused: %s" % err, error=True)
            return err
        self.set_status("%s now exports to %s" % (take, asset) if asset else "%s: asset link removed" % take)
        self._replan = True
        self.flush()
        return None

    # MARK: First person

    def _confirm_dialog(self, text: str) -> bool:
        r = QtWidgets.QMessageBox.question(self, "UE Bridge", text)
        return r == QtWidgets.QMessageBox.StandardButton.Yes

    def ensure_camera(self) -> str:
        if not self.cam_btn.isEnabled():
            return ""
        if not self.confirm("This adds or updates camera_CTRL and Camera_1P in the scene's rig.\nContinue?"):
            return ""
        text = self.model.ensure_camera()
        self.fp_result.setText(text)
        self._update_camera()
        self._update_view()
        return text

    def make_twins(self) -> List[str]:
        if not self.twin_btn.isEnabled():
            return []
        nums = ((self.follow_pos.value() / 100.0, self.follow_rot.value() / 100.0, self.follow_smooth.value(),
                 self.follow_blend.value()) if self.follow_row.isEnabled() else ())
        lines = self.model.make_twins(self.targets("twin")[1], *nums)
        self.fp_result.setText("\n".join(lines))
        self.refresh()
        return lines

    def bake_head_follow(self) -> List[str]:
        if not self.follow_btn.isEnabled() or not self.follow_row.isEnabled():
            return []
        lines = self.model.bake_head_follow(self.targets("bake")[1], self.follow_pos.value() / 100.0,
                                            self.follow_rot.value() / 100.0, self.follow_smooth.value())
        self.fp_result.setText("\n".join(lines))
        self.refresh()
        return lines

    def _show_fp(self, lines) -> None:
        self.fp_result.setText("\n".join(l.text for l in lines))
        self.fp_result.setStyleSheet("" if all(l.ok for l in lines) else "color: %s;" % AMBER)

    def set_first_person_view(self, on: bool) -> List:
        """"1P view mesh": hides / shows the head; the viewer's camera stays."""
        if not self.mesh_btn.isEnabled():
            return []
        lines = self.model.set_first_person_view(on)
        self._show_fp(lines)
        self._update_view()
        return lines

    def look_through_camera(self) -> List:
        """"See 1P view": the rig's camera into the viewer; the meshes stay."""
        if not self.see_btn.isEnabled():
            return []
        lines = [self.model.look_through_camera()]
        self._show_fp(lines)
        return lines

    # MARK: Take selection (Take Handler)

    def _sync_take_handler(self) -> None:
        """Listen to the open Take Handler's list; re-found when it was closed or opened again."""
        th = takeselect.take_handler_window()
        lst = th.take_list if th is not None else None
        if lst is self._th_list:
            return
        old, self._th_list = self._th_list, lst
        if old is not None:
            try:
                old.itemSelectionChanged.disconnect(self.update_targets)
            except (RuntimeError, TypeError):
                pass  # already deleted or never connected
        if lst is not None:
            lst.itemSelectionChanged.connect(self.update_targets)

    def targets(self, kind: str) -> Tuple[str, List[str]]:
        """(source, take names) the twin ("twin") or bake ("bake") button works on (model.targets_for)."""
        try:
            selected = takeselect.selected_take_names(m.scene_take_names())
        except Exception:
            selected = []
        return self.model.targets_for(kind, selected)

    def update_targets(self) -> None:
        """The notes next to the twin and bake buttons, and whether those can run."""
        imp, imp_why = m.optional_module("importer", m.IMPORTER_ATTRS)
        ok = not self.model.error
        suffix = (self.model.cfg or {}).get("pair_suffix", "_1P")
        follow_why = getattr(self, "_follow_why", "")
        for kind, btn, note in (("twin", self.twin_btn, self.twin_targets), ("bake", self.follow_btn, self.bake_targets)):
            source, names = self.targets(kind) if ok else ("", [])
            text = m.face_names_text(names, 6)
            note.setText("Selected takes: " + text if source == "selected" else
                         "Current take: " + text if source == "current" else m.NO_TARGET)
            note.setToolTip(", ".join(names))
            if kind == "twin":
                btn.setEnabled(ok and bool(imp) and bool(names))
                btn.setToolTip(imp_why or "Make <take>%s for each listed take" % suffix)
            else:
                btn.setEnabled(ok and not follow_why and bool(names))
                btn.setToolTip(follow_why or "Bake the camera from the head motion onto each listed first-person take")

    def _poll_take_handler(self) -> None:
        if not self.isVisible() or self.tabs.currentIndex() != 2:
            self._th_timer.stop()
            return
        self._sync_take_handler()
        self.update_targets()

    # MARK: Follow the take

    def on_take_event(self, event) -> None:
        """Scene.OnTakeChange: runs inside MotionBuilder's take switch, so it only schedules take_changed."""
        if m.is_take_opened(event):
            self._take_timer.start()

    def take_changed(self) -> None:
        """A new current take: refresh the target notes; with "Follow the take", match the 1P view mesh to the take."""
        try:
            name = m.current_take_name()
            if name == self._last_take or self._busy:
                return  # while busy (an export switches takes) the check runs again from refresh()
            self._last_take = name
            self.update_targets()
            self._update_view()
            if not self.follow_take_cb.isChecked() or not self.mesh_btn.isEnabled() or not self.model.has_view_block():
                return
            want = name.endswith((self.model.cfg or {}).get("pair_suffix", "_1P"))
            state = self.fpv_status.text()
            if want and state.startswith("First-person view: off"):
                self.set_first_person_view(True)
                self.set_status("Follow the take: 1P view mesh on for %s" % name)
            elif not want and state.startswith("First-person view: on"):
                self.set_first_person_view(False)
                self.set_status("Follow the take: 1P view mesh off for %s" % name)
        except Exception as e:  # never into MotionBuilder
            self.set_status("Follow the take failed: %s" % e, error=True)

    # MARK: Face

    def _show_face(self, lines) -> List:
        self.face_result.setText("\n".join(l.text for l in lines))
        ok = all(l.ok for l in lines)
        self.face_result.setStyleSheet("" if ok else "color: %s;" % AMBER)
        self.face_status.setText(self.model.face_status())
        return lines

    def ensure_face(self) -> List:
        if not self.face_btn.isEnabled():
            return []
        return self._show_face(self.model.ensure_face())

    def reset_face_controls(self) -> List:
        if not self.face_reset_btn.isEnabled():
            return []
        return self._show_face(self.model.reset_face_controls())

    def select_face_controls(self) -> List:
        if not self.face_select_btn.isEnabled():
            return []
        return self._show_face(self.model.select_face_controls())

    def remove_face(self) -> List:
        if not self.face_remove_btn.isEnabled():
            return []
        if not self.confirm("This deletes the face board and every key on its controls.\n"
                            "The shapes on the meshes stay. Continue?"):
            return []
        return self._show_face(self.model.remove_face())

    # MARK: Misc

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if (event.type() == QtCore.QEvent.Type.ActivationChange and self.isActiveWindow()
                and not getattr(self, "_busy", True) and hasattr(self, "_th_timer")):
            self._sync_take_handler()
            self.update_targets()
            self.take_changed()
            if self.tabs.currentIndex() == 2:
                self._th_timer.start()

    def set_status(self, text: str, error: bool = False) -> None:
        self.status_label.setText(text)
        self.status_label.setStyleSheet("color: %s;" % RED if error else "")

    def closeEvent(self, event) -> None:
        if self._busy:
            event.ignore()
            return
        self._watch.stop()
        self._link_timer.stop()  # a background import keeps running; its outcome is in Unreal's import_log.json
        self._save_timer.stop()
        self._th_timer.stop()
        self._take_timer.stop()
        m.take_change_callbacks(False, self._take_cb)
        if self._th_list is not None:
            try:
                self._th_list.itemSelectionChanged.disconnect(self.update_targets)
            except (RuntimeError, TypeError):
                pass
            self._th_list = None
        _settings().setValue(GEOMETRY_KEY, self.saveGeometry())
        err = self.model.flush()
        if err:
            self.set_status("Could not save: %s" % err, error=True)
        super().closeEvent(event)


# MARK: Entry

def _take_change_callback(win: "BridgeWindow"):
    """Scene.OnTakeChange callback holding the window weakly; does nothing once the window is gone (closeEvent and the
    window's destroyed signal remove it). Never raises into MotionBuilder."""
    ref = weakref.ref(win)

    def cb(_control, event):
        try:
            w = ref()
            if w is not None and _alive(w):
                w.on_take_event(event)
        except Exception:
            pass
    return cb


def _alive(w) -> bool:
    try:
        import shiboken6
        return shiboken6.isValid(w)
    except Exception:
        return False


def show() -> BridgeWindow:
    """Open the window, or raise and refresh the one that is already open."""
    global _window
    if _window is not None and _alive(_window):
        _window.refresh()
        _window.showNormal()
        _window.raise_()
        _window.activateWindow()
        return _window
    _window = BridgeWindow(get_motionbuilder_main_window())
    _window.show()
    return _window
