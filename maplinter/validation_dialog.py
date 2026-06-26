import os
import subprocess
import sys
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, as_completed
from pathlib import Path

from PyQt6.QtCore import Qt, QThread, pyqtSignal
from PyQt6.QtGui import QBrush, QColor
from PyQt6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QProgressDialog,
    QPushButton,
    QRadioButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
)

from sagemap import Map, assets, context, write_map_to_path
from sagemap.linter import errors as sagemap_errors
from sagemap.linter import height_utils
from sagemap.linter.errors import LintError, MapParsingError, Severity
from sagemap.linter.linter import LintConfig
from sagemap.map import parse_map_from_path

MISSING_PLAYER_FACTION = {
    "SkirmishMen": "FactionMen",
    "SkirmishRohan": "FactionRohan",
    "SkirmishElves": "FactionElves",
    "SkirmishDwarves": "FactionDwarves",
    "SkirmishIsengard": "FactionIsengard",
    "SkirmishMordor": "FactionMordor",
    "SkirmishImladris": "FactionImladris",
    "SkirmishWild": "FactionWild",
    "SkirmishAngmar": "FactionAngmar",
    "SkirmishEvilmen": "FactionEvilmen",
}

_SEVERITY_COLOR = {
    Severity.ERROR: "#c0392b",
    Severity.WARNING: "#d97706",
    Severity.INFO: "#2980b9",
}

_SEVERITY_ORDER = {Severity.ERROR: 0, Severity.WARNING: 1, Severity.INFO: 2}
_ROLE_ERR_IDX = Qt.ItemDataRole.UserRole + 1  # int index on error leaves; None on map/code nodes


def _lint_one(path: str, config) -> tuple[str, list]:
    """Top-level worker for multiprocess linting — no Qt dependencies."""
    try:
        from sagemap.linter.linter import lint_map
        from sagemap.map import parse_map_from_path

        return path, lint_map(parse_map_from_path(path), config)
    except Exception as e:
        from sagemap.linter.errors import MapParsingError

        return path, [MapParsingError(e)]


class LintWorker(QThread):
    """Runs lint_map on a list of paths using a process pool."""

    progress = pyqtSignal(int, str)  # (current index, map filename)
    finished = pyqtSignal(dict)  # {path: list[LintError]}

    def __init__(self, map_paths: list[str], config: LintConfig | None = None):
        super().__init__()
        self._map_paths = map_paths
        self._config = config

    def run(self):
        results: dict[str, list[LintError]] = {}
        n = len(self._map_paths)
        executor = ProcessPoolExecutor(max_workers=min(os.cpu_count() or 1, n))
        futures = {executor.submit(_lint_one, path, self._config): path for path in self._map_paths}
        completed = 0
        try:
            for future in as_completed(futures):
                if self.isInterruptionRequested():
                    break
                path = futures[future]
                completed += 1
                try:
                    _, errors = future.result()
                except Exception as e:
                    errors = [MapParsingError(e)]
                results[path] = errors
                self.progress.emit(completed, Path(path).name)
        finally:
            executor.shutdown(wait=False, cancel_futures=True)
        self.finished.emit(results)


class FixWorker(QThread):
    """Applies fixes to a set of maps in parallel background threads."""

    progress = pyqtSignal(int, str)  # (completed_count, map_name)
    finished = pyqtSignal()

    def __init__(self, by_path: dict[str, list]):
        super().__init__()
        self._by_path = by_path

    def run(self):
        items = list(self._by_path.items())
        n = len(items)
        with ThreadPoolExecutor(max_workers=min(os.cpu_count() or 1, n)) as executor:
            futures = {executor.submit(fix_map, path, errors): path for path, errors in items}
            completed = 0
            for future in as_completed(futures):
                if self.isInterruptionRequested():
                    break
                completed += 1
                path = futures[future]
                try:
                    future.result()
                except Exception:
                    pass
                self.progress.emit(completed, Path(path).name)
        self.finished.emit()


class ValidationDialog(QDialog):
    def __init__(self, results: dict[str, list[LintError]], parent=None):
        super().__init__(parent)
        self.setWindowTitle("Validation results")
        self.resize(920, 640)
        self._results = results
        self._checked_error_keys: set[tuple[str, int]] = set()  # (path, original_index)
        self._updating = False

        layout = QVBoxLayout(self)
        layout.setSpacing(8)

        self._summary = QLabel()
        layout.addWidget(self._summary)

        search_row = QHBoxLayout()
        self._search_edit = QLineEdit()
        self._search_edit.setPlaceholderText("Search errors…")
        self._search_edit.setClearButtonEnabled(True)
        self._search_edit.textChanged.connect(self._rebuild)
        search_row.addWidget(QLabel("Search:"))
        search_row.addWidget(self._search_edit, stretch=1)
        layout.addLayout(search_row)

        self._tree = QTreeWidget()
        self._tree.setColumnCount(2)
        self._tree.setHeaderLabels(["Name / Description", "Severity"])
        header = self._tree.header()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, header.ResizeMode.Stretch)
        header.setSectionResizeMode(1, header.ResizeMode.ResizeToContents)
        self._tree.itemDoubleClicked.connect(self._on_double_click)
        self._tree.itemChanged.connect(self._on_item_changed)
        layout.addWidget(self._tree, stretch=1)

        controls = QHBoxLayout()

        controls.addWidget(QLabel("Group by:"))
        self._rb_map = QRadioButton("Map")
        self._rb_error = QRadioButton("Error type")
        self._rb_map.setChecked(True)
        self._group_bg = QButtonGroup(self)
        self._group_bg.addButton(self._rb_map)
        self._group_bg.addButton(self._rb_error)
        self._rb_map.toggled.connect(self._rebuild)
        controls.addWidget(self._rb_map)
        controls.addWidget(self._rb_error)

        controls.addSpacing(24)
        controls.addWidget(QLabel("Show:"))

        self._cb_error = QCheckBox("ERROR")
        self._cb_warning = QCheckBox("WARNING")
        self._cb_info = QCheckBox("INFO")
        for cb in (self._cb_error, self._cb_warning, self._cb_info):
            cb.setChecked(True)
            cb.stateChanged.connect(self._rebuild)
        controls.addWidget(self._cb_error)
        controls.addWidget(self._cb_warning)
        controls.addWidget(self._cb_info)
        controls.addStretch()

        select_all_btn = QPushButton("Select all")
        select_all_btn.clicked.connect(self._select_all_maps)
        select_none_btn = QPushButton("Select none")
        select_none_btn.clicked.connect(self._select_none_maps)
        expand_btn = QPushButton("Expand all")
        expand_btn.clicked.connect(self._tree.expandAll)
        collapse_btn = QPushButton("Collapse all")
        collapse_btn.clicked.connect(self._tree.collapseAll)
        controls.addWidget(select_all_btn)
        controls.addWidget(select_none_btn)
        controls.addWidget(expand_btn)
        controls.addWidget(collapse_btn)
        layout.addLayout(controls)

        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        fix_btn = btns.addButton("Fix maps", QDialogButtonBox.ButtonRole.ActionRole)
        fix_btn.clicked.connect(self._fix_maps)
        btns.rejected.connect(self.reject)
        layout.addWidget(btns)

        self._rebuild()

    def _on_item_changed(self, item: QTreeWidgetItem):
        if self._updating:
            return
        self._updating = True
        try:
            path = item.data(0, Qt.ItemDataRole.UserRole)
            err_idx = item.data(0, _ROLE_ERR_IDX)
            state = item.checkState(0)
            checked = state == Qt.CheckState.Checked

            if err_idx is not None:
                key = (path, err_idx)
                if checked:
                    self._checked_error_keys.add(key)
                else:
                    self._checked_error_keys.discard(key)
                if item.parent():
                    self._sync_map_node(item.parent())

            elif path is not None:
                for i in range(item.childCount()):
                    child = item.child(i)
                    child_idx = child.data(0, _ROLE_ERR_IDX)
                    if child_idx is not None:
                        child.setCheckState(0, state)
                        key = (path, child_idx)
                        if checked:
                            self._checked_error_keys.add(key)
                        else:
                            self._checked_error_keys.discard(key)
                parent = item.parent()
                if parent and parent.data(0, Qt.ItemDataRole.UserRole) is None:
                    self._sync_code_node(parent)

            else:
                for i in range(item.childCount()):
                    map_item = item.child(i)
                    map_path = map_item.data(0, Qt.ItemDataRole.UserRole)
                    map_item.setCheckState(0, state)
                    for j in range(map_item.childCount()):
                        err_item = map_item.child(j)
                        child_idx = err_item.data(0, _ROLE_ERR_IDX)
                        if child_idx is not None:
                            err_item.setCheckState(0, state)
                            key = (map_path, child_idx)
                            if checked:
                                self._checked_error_keys.add(key)
                            else:
                                self._checked_error_keys.discard(key)
        finally:
            self._updating = False

    def _sync_map_node(self, map_item: QTreeWidgetItem):
        n = map_item.childCount()
        n_checked = sum(1 for i in range(n) if map_item.child(i).checkState(0) == Qt.CheckState.Checked)
        if n_checked == 0:
            state = Qt.CheckState.Unchecked
        elif n_checked == n:
            state = Qt.CheckState.Checked
        else:
            state = Qt.CheckState.PartiallyChecked
        map_item.setCheckState(0, state)
        parent = map_item.parent()
        if parent and parent.data(0, Qt.ItemDataRole.UserRole) is None:
            self._sync_code_node(parent)

    def _sync_code_node(self, code_item: QTreeWidgetItem):
        n = code_item.childCount()
        n_checked = sum(
            1
            for i in range(n)
            if code_item.child(i).checkState(0) in (Qt.CheckState.Checked, Qt.CheckState.PartiallyChecked)
        )
        n_fully_checked = sum(1 for i in range(n) if code_item.child(i).checkState(0) == Qt.CheckState.Checked)
        if n_checked == 0:
            state = Qt.CheckState.Unchecked
        elif n_fully_checked == n:
            state = Qt.CheckState.Checked
        else:
            state = Qt.CheckState.PartiallyChecked
        code_item.setCheckState(0, state)

    def _on_double_click(self, item: QTreeWidgetItem, _col: int):
        path = item.data(0, Qt.ItemDataRole.UserRole)
        if path:
            folder = str(Path(path).parent)
            if os.path.isdir(folder):
                _open_folder(folder)

    def _rebuild(self):
        query = self._search_edit.text().strip().lower()
        self._tree.blockSignals(True)
        self._tree.clear()
        visible = self._visible_severities()
        if self._rb_map.isChecked():
            self._build_by_map(visible, query)
        else:
            self._build_by_error(visible, query)
        self._tree.blockSignals(False)
        self._tree.expandAll()
        self._update_summary(visible)

    def _visible_severities(self) -> set[str]:
        visible = set()
        if self._cb_error.isChecked():
            visible.add(Severity.ERROR)
        if self._cb_warning.isChecked():
            visible.add(Severity.WARNING)
        if self._cb_info.isChecked():
            visible.add(Severity.INFO)
        return visible

    def _build_by_map(self, visible: set[str], query: str = ""):
        for path, errors in sorted(self._results.items(), key=lambda t: Path(t[0]).name.lower()):
            # Collect (original_index, error) pairs that pass filters
            filtered = [
                (i, e) for i, e in enumerate(errors) if e.severity in visible and (not query or query in str(e).lower())
            ]
            if not filtered:
                continue

            any_checked = any((path, i) in self._checked_error_keys for i, _ in filtered)
            map_name = Path(path).name
            top = QTreeWidgetItem([f"{map_name}  —  {_counts_str([e for _, e in filtered])}", ""])
            top.setFlags(top.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            top.setCheckState(0, Qt.CheckState.Checked if any_checked else Qt.CheckState.Unchecked)
            top.setData(0, Qt.ItemDataRole.UserRole, path)
            _color_by_worst(top, [e for _, e in filtered])
            self._tree.addTopLevelItem(top)

            for i, err in sorted(filtered, key=lambda t: _SEVERITY_ORDER.get(t[1].severity, 99)):
                leaf = _colored_item_checkable(str(err), err.severity)
                leaf.setData(0, Qt.ItemDataRole.UserRole, path)
                leaf.setData(0, _ROLE_ERR_IDX, i)
                leaf.setCheckState(
                    0, Qt.CheckState.Checked if (path, i) in self._checked_error_keys else Qt.CheckState.Unchecked
                )
                top.addChild(leaf)

    def _build_by_error(self, visible: set[str], query: str = ""):
        # code → path → [(original_index, error)]
        by_code: dict[str, dict[str, list[tuple[int, LintError]]]] = defaultdict(lambda: defaultdict(list))
        for path, errors in self._results.items():
            for i, err in enumerate(errors):
                if err.severity in visible:
                    if not query or query in str(err).lower():
                        by_code[err.code][path].append((i, err))

        def sort_key(code: str):
            sample = next(iter(by_code[code].values()))[0][1]
            return (_SEVERITY_ORDER.get(sample.severity, 99), code)

        for code in sorted(by_code, key=sort_key):
            maps = by_code[code]
            sample = next(iter(maps.values()))[0][1]
            severity = sample.severity
            n_total = sum(len(v) for v in maps.values())
            n_maps = len(maps)
            top_label = (
                f"{code}  —  {type(sample).__name__}"
                f"  ({n_total} instance{'s' if n_total != 1 else ''}"
                f" in {n_maps} map{'s' if n_maps != 1 else ''})"
            )
            any_code_checked = any(
                (path, i) in self._checked_error_keys for path, pairs in maps.items() for i, _ in pairs
            )
            top = _colored_item_checkable(top_label, severity)
            top.setCheckState(0, Qt.CheckState.Checked if any_code_checked else Qt.CheckState.Unchecked)
            self._tree.addTopLevelItem(top)

            for path, pairs in sorted(maps.items(), key=lambda t: Path(t[0]).name.lower()):
                n = len(pairs)
                any_map_checked = any((path, i) in self._checked_error_keys for i, _ in pairs)
                map_item = _colored_item_checkable(
                    f"{Path(path).name}  ({n} instance{'s' if n != 1 else ''})", severity
                )
                map_item.setCheckState(0, Qt.CheckState.Checked if any_map_checked else Qt.CheckState.Unchecked)
                map_item.setData(0, Qt.ItemDataRole.UserRole, path)
                top.addChild(map_item)
                for i, err in pairs:
                    leaf = _colored_item_checkable(str(err), err.severity)
                    leaf.setData(0, Qt.ItemDataRole.UserRole, path)
                    leaf.setData(0, _ROLE_ERR_IDX, i)
                    leaf.setCheckState(
                        0, Qt.CheckState.Checked if (path, i) in self._checked_error_keys else Qt.CheckState.Unchecked
                    )
                    map_item.addChild(leaf)

    def _select_all_maps(self):
        self._set_all_visible(Qt.CheckState.Checked)

    def _select_none_maps(self):
        self._set_all_visible(Qt.CheckState.Unchecked)

    def _set_all_visible(self, state: Qt.CheckState):
        """Check/uncheck every visible error leaf and sync parent nodes."""
        self._updating = True
        try:
            checked = state == Qt.CheckState.Checked
            root = self._tree.invisibleRootItem()
            stack: list[QTreeWidgetItem] = [root.child(i) for i in range(root.childCount())]
            while stack:
                item = stack.pop()
                err_idx = item.data(0, _ROLE_ERR_IDX)
                if err_idx is not None:
                    item.setCheckState(0, state)
                    key = (item.data(0, Qt.ItemDataRole.UserRole), err_idx)
                    if checked:
                        self._checked_error_keys.add(key)
                    else:
                        self._checked_error_keys.discard(key)
                else:
                    item.setCheckState(0, state)
                    stack.extend(item.child(j) for j in range(item.childCount()))
        finally:
            self._updating = False

    def _fix_maps(self):
        by_path: dict[str, list[LintError]] = defaultdict(list)
        for path, idx in self._checked_error_keys:
            if path in self._results and 0 <= idx < len(self._results[path]):
                by_path[path].append(self._results[path][idx])
        if not by_path:
            return

        n = len(by_path)
        progress = QProgressDialog("Fixing maps\u2026", "Cancel", 0, n, self)
        progress.setWindowTitle("Fixing maps")
        progress.setWindowModality(Qt.WindowModality.WindowModal)
        progress.setMinimumDuration(0)
        progress.setValue(0)

        canceled = False

        def on_cancel():
            nonlocal canceled
            canceled = True

        progress.canceled.connect(on_cancel)

        self._fix_worker = FixWorker(by_path)

        def on_fix_progress(count: int, name: str):
            if canceled:
                self._fix_worker.requestInterruption()
                return
            progress.setLabelText(f"Fixed {name}\u2026")
            progress.setValue(count)

        def on_fix_finished():
            progress.close()

        self._fix_worker.progress.connect(on_fix_progress)
        self._fix_worker.finished.connect(on_fix_finished)
        self._fix_worker.start()

    def _update_summary(self, visible: set[str]):
        n_maps = len(self._results)
        all_visible = [e for errs in self._results.values() for e in errs if e.severity in visible]
        n_affected = sum(1 for errs in self._results.values() if any(e.severity in visible for e in errs))
        self._summary.setText(
            f"<b>{n_maps}</b> map{'s' if n_maps != 1 else ''} validated — "
            f"<b>{n_affected}</b> with visible issues — "
            f"{_counts_str(all_visible)}"
        )


def _open_folder(path: str):
    if sys.platform == "win32":
        os.startfile(path)
    elif sys.platform == "darwin":
        subprocess.Popen(["open", path])
    else:
        subprocess.Popen(["xdg-open", path])


def fix_error(map_obj: Map, error: LintError) -> bool:
    """Apply a single fix to map_obj in-place. Returns True if the error was fixed."""
    fixed = False

    if isinstance(error, sagemap_errors.RotatedPlotFlagError):
        for obj in map_obj.objects_list.object_list:
            if obj.type_name.startswith("HalfCastle"):
                continue
            if obj.properties["uniqueID"]["value"] == error.extra["id"]:
                obj.angle = 0
        fixed = True
    elif isinstance(error, sagemap_errors.ContainsExpansionFlagError):
        for obj in map_obj.objects_list.object_list:
            if obj.properties["uniqueID"]["value"] == error.extra["id"]:
                obj.type_name = "ExpansionPlotFlag"
        fixed = True
    elif isinstance(error, sagemap_errors.StartWaypointForNonExistentPlayerError):
        pass
    elif isinstance(error, sagemap_errors.SpawnWaypointForNonExistentPlayerError):
        pass
    elif isinstance(error, sagemap_errors.MissingFarmTemplateError):
        pass
    elif isinstance(error, sagemap_errors.MissingPlayerTypesError):
        for missing_player in error.extra["missing_players"]:
            map_obj.sides_list.players.append(
                assets.sides_list.Player(
                    properties={
                        "playerName": {
                            "name": "playerName",
                            "type": context.AssetPropertyType.AsciiString,
                            "value": missing_player,
                        },
                        "playerIsHuman": {
                            "name": "playerIsHuman",
                            "type": context.AssetPropertyType.Boolean,
                            "value": False,
                        },
                        "playerDisplayName": {
                            "name": "playerDisplayName",
                            "type": context.AssetPropertyType.UnicodeString,
                            "value": missing_player,
                        },
                        "playerFaction": {
                            "name": "playerFaction",
                            "type": context.AssetPropertyType.AsciiString,
                            "value": MISSING_PLAYER_FACTION.get(missing_player, "FactionCivilian"),
                        },
                        "playerAllies": {
                            "name": "playerAllies",
                            "type": context.AssetPropertyType.AsciiString,
                            "value": "",
                        },
                        "playerEnemies": {
                            "name": "playerEnemies",
                            "type": context.AssetPropertyType.AsciiString,
                            "value": "",
                        },
                    },
                    build_list_items={},
                )
            )
        fixed = True
    elif isinstance(error, sagemap_errors.MissingGollumSpawnScriptError):
        template_map_obj = parse_map_from_path(
            "C:\\Users\\Clement\\Documents\\Edain\\Edain-Mod\\_mod\\maps\\Golf von Lune\\Golf von Lune.map"
        )
        gollum_scripts = template_map_obj.player_scripts_list.script_lists[2].items[0]
        map_obj.player_scripts_list.script_lists[2].items.append(gollum_scripts)
        fixed = True
    elif isinstance(error, sagemap_errors.MissingGollumSpawnPointError):
        pass
    elif isinstance(error, sagemap_errors.MissingSpawnWaypointError):
        pass
    elif isinstance(error, sagemap_errors.NonFlatPlotFlagError):
        height_utils.flatten_position_in_radius(
            map_obj,
            error.extra["position"][0] / 10.0,
            error.extra["position"][1] / 10.0,
            error.extra["radius"],
        )
        fixed = True
    elif isinstance(error, sagemap_errors.PlotFlagTooCloseToBorderError):
        pass
    elif isinstance(error, sagemap_errors.InsufficientTreesNearWirtschaftError):
        pass
    elif isinstance(error, sagemap_errors.UnevenFarmTemplateWarning):
        pass
    elif isinstance(error, sagemap_errors.ExcessiveObjectCountWarning):
        pass
    elif isinstance(error, sagemap_errors.LowExpansionPlotFlagCountInfo):
        pass
    elif isinstance(error, sagemap_errors.CameraMaxHeightTooLowError):
        map_obj.world_info.properties["cameraMaxHeight"]["value"] = 533
        fixed = True

    return fixed


def fix_map(path: str, errors: list[LintError]) -> list[tuple[LintError, bool]]:
    """Parse the map, apply fix_error for each selected error, then write it back."""
    map_obj = parse_map_from_path(path)
    error_status = [(err, fix_error(map_obj, err)) for err in errors]
    write_map_to_path(map_obj, path, compress=True)
    return error_status


def _colored_item_checkable(col0: str, severity: str | None) -> QTreeWidgetItem:
    item = _colored_item(col0, severity)
    item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
    return item


def _colored_item(col0: str, severity: str | None) -> QTreeWidgetItem:
    item = QTreeWidgetItem([col0, severity or ""])
    if severity in _SEVERITY_COLOR:
        brush = QBrush(QColor(_SEVERITY_COLOR[severity]))
        item.setForeground(0, brush)
        item.setForeground(1, brush)
    return item


def _color_by_worst(item: QTreeWidgetItem, errors: list[LintError]):
    """Color a top-level item by the worst severity present in its errors."""
    severities = {e.severity for e in errors}
    for sev in (Severity.ERROR, Severity.WARNING, Severity.INFO):
        if sev in severities:
            brush = QBrush(QColor(_SEVERITY_COLOR[sev]))
            item.setForeground(0, brush)
            return


def _counts_str(errors: list[LintError]) -> str:
    c: dict[str, int] = {Severity.ERROR: 0, Severity.WARNING: 0, Severity.INFO: 0}
    for e in errors:
        c[e.severity] = c.get(e.severity, 0) + 1
    parts = []
    if c[Severity.ERROR]:
        parts.append(f"{c[Severity.ERROR]} error{'s' if c[Severity.ERROR] != 1 else ''}")
    if c[Severity.WARNING]:
        parts.append(f"{c[Severity.WARNING]} warning{'s' if c[Severity.WARNING] != 1 else ''}")
    if c[Severity.INFO]:
        parts.append(f"{c[Severity.INFO]} info")
    return ", ".join(parts) if parts else "no issues"
