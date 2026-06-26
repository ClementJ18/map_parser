import os
import sys
from pathlib import Path

from PyQt6.QtCore import QSettings, Qt
from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QProgressDialog,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from sagemap.linter import LintConfig

from .validation_dialog import LintWorker, ValidationDialog, _open_folder


class LintOptionsDialog(QDialog):
    def __init__(self, config: LintConfig, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Lint settings")
        self.setMinimumWidth(400)
        layout = QVBoxLayout(self)

        passes_group = QGroupBox("Passes")
        passes_layout = QVBoxLayout(passes_group)
        self._cb_validation = QCheckBox("Validation")
        self._cb_validation.setChecked(config.run_validation)
        self._cb_flatness = QCheckBox("Flatness")
        self._cb_flatness.setChecked(config.run_flatness)
        self._cb_resources = QCheckBox("Resources")
        self._cb_resources.setChecked(config.run_resources)
        self._cb_performance = QCheckBox("Performance")
        self._cb_performance.setChecked(config.run_performance)
        for cb in (self._cb_validation, self._cb_flatness, self._cb_resources, self._cb_performance):
            passes_layout.addWidget(cb)
        layout.addWidget(passes_group)

        thresholds_group = QGroupBox("Thresholds")
        form = QFormLayout(thresholds_group)

        self._sp_camera_height = QSpinBox()
        self._sp_camera_height.setRange(0, 99999)
        self._sp_camera_height.setValue(config.min_camera_max_height)
        form.addRow("Min camera max height:", self._sp_camera_height)

        self._sp_border_dist = QSpinBox()
        self._sp_border_dist.setRange(0, 9999)
        self._sp_border_dist.setValue(config.min_border_distance)
        form.addRow("Min border distance:", self._sp_border_dist)

        self._sp_farm_radius = QSpinBox()
        self._sp_farm_radius.setRange(1, 9999)
        self._sp_farm_radius.setValue(config.farm_flatness_check_radius)
        form.addRow("Farm flatness check radius:", self._sp_farm_radius)

        self._sp_farm_threshold = QDoubleSpinBox()
        self._sp_farm_threshold.setRange(0.0, 1.0)
        self._sp_farm_threshold.setSingleStep(0.01)
        self._sp_farm_threshold.setDecimals(2)
        self._sp_farm_threshold.setValue(config.farm_flatness_threshold)
        form.addRow("Farm flatness threshold:", self._sp_farm_threshold)

        self._sp_trees = QSpinBox()
        self._sp_trees.setRange(0, 9999)
        self._sp_trees.setValue(config.required_trees_near_wirtschaft)
        form.addRow("Required trees near Wirtschaft:", self._sp_trees)

        self._sp_tree_radius = QSpinBox()
        self._sp_tree_radius.setRange(1, 9999)
        self._sp_tree_radius.setValue(config.wirtschaft_tree_search_radius)
        form.addRow("Wirtschaft tree search radius:", self._sp_tree_radius)

        self._sp_max_objects = QSpinBox()
        self._sp_max_objects.setRange(1, 999999)
        self._sp_max_objects.setValue(config.max_recommended_objects)
        form.addRow("Max recommended objects:", self._sp_max_objects)

        layout.addWidget(thresholds_group)

        excl_group = QGroupBox("Exclusions")
        excl_form = QFormLayout(excl_group)
        self._excl_edit = QLineEdit()
        self._excl_edit.setPlaceholderText("e.g. E001, W003")
        self._excl_edit.setText(", ".join(config.exclude_codes))
        excl_form.addRow("Exclude error codes:", self._excl_edit)
        layout.addWidget(excl_group)

        btns = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok
            | QDialogButtonBox.StandardButton.Cancel
            | QDialogButtonBox.StandardButton.RestoreDefaults
        )
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        btns.button(QDialogButtonBox.StandardButton.RestoreDefaults).clicked.connect(self._restore_defaults)
        layout.addWidget(btns)

    def _restore_defaults(self):
        d = LintConfig()
        self._cb_validation.setChecked(d.run_validation)
        self._cb_flatness.setChecked(d.run_flatness)
        self._cb_resources.setChecked(d.run_resources)
        self._cb_performance.setChecked(d.run_performance)
        self._sp_camera_height.setValue(d.min_camera_max_height)
        self._sp_border_dist.setValue(d.min_border_distance)
        self._sp_farm_radius.setValue(d.farm_flatness_check_radius)
        self._sp_farm_threshold.setValue(d.farm_flatness_threshold)
        self._sp_trees.setValue(d.required_trees_near_wirtschaft)
        self._sp_tree_radius.setValue(d.wirtschaft_tree_search_radius)
        self._sp_max_objects.setValue(d.max_recommended_objects)
        self._excl_edit.clear()

    def to_config(self) -> LintConfig:
        exclude_codes = [c.strip() for c in self._excl_edit.text().split(",") if c.strip()]
        return LintConfig(
            run_validation=self._cb_validation.isChecked(),
            run_flatness=self._cb_flatness.isChecked(),
            run_resources=self._cb_resources.isChecked(),
            run_performance=self._cb_performance.isChecked(),
            exclude_codes=exclude_codes,
            min_camera_max_height=self._sp_camera_height.value(),
            min_border_distance=self._sp_border_dist.value(),
            farm_flatness_check_radius=self._sp_farm_radius.value(),
            farm_flatness_threshold=self._sp_farm_threshold.value(),
            required_trees_near_wirtschaft=self._sp_trees.value(),
            wirtschaft_tree_search_radius=self._sp_tree_radius.value(),
            max_recommended_objects=self._sp_max_objects.value(),
        )


class MapLinterWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Map Linter")
        self.resize(800, 600)

        self._all_rows: list[tuple[str, str]] = []  # (map_name, folder_path)
        self._last_clicked_row: int | None = None
        self._checked_names: set[str] = set()
        self._settings = QSettings("Necro inc.", "MapLinter")
        self._lint_config = LintConfig()

        options_menu = self.menuBar().addMenu("Options")
        options_menu.addAction("Lint settings\u2026", self._show_options)
        help_menu = self.menuBar().addMenu("Help")
        help_menu.addAction("Selection help", self._show_selection_help)

        central = QWidget()
        self.setCentralWidget(central)
        root_layout = QVBoxLayout(central)
        root_layout.setContentsMargins(10, 10, 10, 10)
        root_layout.setSpacing(8)

        folder_row = QHBoxLayout()
        self._folder_edit = QLineEdit()
        self._folder_edit.setPlaceholderText("Select a folder containing .map files…")
        self._folder_edit.setReadOnly(True)
        browse_btn = QPushButton("Browse…")
        browse_btn.clicked.connect(self._browse_folder)
        folder_row.addWidget(QLabel("Folder:"))
        folder_row.addWidget(self._folder_edit, stretch=1)
        folder_row.addWidget(browse_btn)
        root_layout.addLayout(folder_row)

        search_row = QHBoxLayout()
        self._search_edit = QLineEdit()
        self._search_edit.setPlaceholderText("Search maps by name…")
        self._search_edit.setClearButtonEnabled(True)
        self._search_edit.textChanged.connect(self._apply_filter)
        search_row.addWidget(QLabel("Search:"))
        search_row.addWidget(self._search_edit, stretch=1)
        root_layout.addLayout(search_row)

        selection_row = QHBoxLayout()
        select_all_btn = QPushButton("Select all")
        select_all_btn.clicked.connect(self._select_all)
        select_none_btn = QPushButton("Select none")
        select_none_btn.clicked.connect(self._select_none)
        selection_row.addWidget(select_all_btn)
        selection_row.addWidget(select_none_btn)
        selection_row.addStretch()
        root_layout.addLayout(selection_row)

        self._table = QTableWidget(0, 2)
        self._table.setHorizontalHeaderLabels(["", "Map name"])
        self._table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self._table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self._table.verticalHeader().setVisible(False)
        self._table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        self._table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self._table.cellClicked.connect(self._on_cell_clicked)
        self._table.cellDoubleClicked.connect(self._on_double_click)
        self._table.itemChanged.connect(self._on_item_changed)
        root_layout.addWidget(self._table, stretch=1)

        bottom_row = QHBoxLayout()
        self._status_label = QLabel("No folder selected.")
        validate_btn = QPushButton("Validate maps")
        validate_btn.clicked.connect(self._validate_maps)
        bottom_row.addWidget(self._status_label, stretch=1)
        bottom_row.addWidget(validate_btn)
        root_layout.addLayout(bottom_row)

        self._restore_settings()

    def _show_options(self):
        dlg = LintOptionsDialog(self._lint_config, self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self._lint_config = dlg.to_config()
            self._save_settings()

    def _browse_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "Select folder", "")
        if folder:
            self._folder_edit.setText(folder)
            self._load_maps(folder)

    def _load_maps(self, folder: str):
        self._all_rows = []
        found_names: set[str] = set()
        for map_file in sorted(Path(folder).rglob("*.map"), key=lambda p: p.name.lower()):
            self._all_rows.append((map_file.name, str(map_file.parent)))
            found_names.add(map_file.name)

        # Drop checked entries for maps that no longer exist in this folder
        self._checked_names &= found_names

        self._last_clicked_row = None
        self._search_edit.clear()
        self._apply_filter("")
        self._save_settings()
        count = len(self._all_rows)
        self._status_label.setText(f"{count} map{'s' if count != 1 else ''} found.")

    def _apply_filter(self, text: str):
        query = text.strip().lower()
        filtered = [row for row in self._all_rows if query in row[0].lower()] if query else list(self._all_rows)

        self._table.blockSignals(True)
        self._table.setRowCount(0)
        for name, folder in filtered:
            row_idx = self._table.rowCount()
            self._table.insertRow(row_idx)

            cb_item = QTableWidgetItem()
            cb_item.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
            cb_item.setCheckState(Qt.CheckState.Checked if name in self._checked_names else Qt.CheckState.Unchecked)
            self._table.setItem(row_idx, 0, cb_item)

            name_item = QTableWidgetItem(name)
            name_item.setData(Qt.ItemDataRole.UserRole, folder)
            self._table.setItem(row_idx, 1, name_item)
        self._table.blockSignals(False)

    def _on_item_changed(self, item: QTableWidgetItem):
        if item.column() != 0:
            return
        name_item = self._table.item(item.row(), 1)
        if name_item is None:
            return
        name = name_item.text()
        if item.checkState() == Qt.CheckState.Checked:
            self._checked_names.add(name)
        else:
            self._checked_names.discard(name)
        self._save_settings()

    def _save_settings(self):
        self._settings.setValue("folder", self._folder_edit.text())
        self._settings.setValue("checked_maps", list(self._checked_names))
        cfg = self._lint_config
        self._settings.setValue("lint/run_validation", cfg.run_validation)
        self._settings.setValue("lint/run_flatness", cfg.run_flatness)
        self._settings.setValue("lint/run_resources", cfg.run_resources)
        self._settings.setValue("lint/run_performance", cfg.run_performance)
        self._settings.setValue("lint/exclude_codes", cfg.exclude_codes)
        self._settings.setValue("lint/min_camera_max_height", cfg.min_camera_max_height)
        self._settings.setValue("lint/min_border_distance", cfg.min_border_distance)
        self._settings.setValue("lint/farm_flatness_check_radius", cfg.farm_flatness_check_radius)
        self._settings.setValue("lint/farm_flatness_threshold", cfg.farm_flatness_threshold)
        self._settings.setValue("lint/required_trees_near_wirtschaft", cfg.required_trees_near_wirtschaft)
        self._settings.setValue("lint/wirtschaft_tree_search_radius", cfg.wirtschaft_tree_search_radius)
        self._settings.setValue("lint/max_recommended_objects", cfg.max_recommended_objects)

    def _restore_settings(self):
        folder = self._settings.value("folder", "")
        checked_raw = self._settings.value("checked_maps", [])
        if isinstance(checked_raw, str):
            checked_raw = [checked_raw] if checked_raw else []
        self._checked_names = set(checked_raw)

        d = LintConfig()

        def _bool(key, default):
            v = self._settings.value(key, default)
            return v if isinstance(v, bool) else str(v).lower() == "true"

        def _int(key, default):
            return int(self._settings.value(key, default))

        def _float(key, default):
            return float(self._settings.value(key, default))

        def _strlist(key, default):
            v = self._settings.value(key, default)
            if isinstance(v, str):
                return [v] if v else []
            return list(v) if v else []

        self._lint_config = LintConfig(
            run_validation=_bool("lint/run_validation", d.run_validation),
            run_flatness=_bool("lint/run_flatness", d.run_flatness),
            run_resources=_bool("lint/run_resources", d.run_resources),
            run_performance=_bool("lint/run_performance", d.run_performance),
            exclude_codes=_strlist("lint/exclude_codes", d.exclude_codes),
            min_camera_max_height=_int("lint/min_camera_max_height", d.min_camera_max_height),
            min_border_distance=_int("lint/min_border_distance", d.min_border_distance),
            farm_flatness_check_radius=_int("lint/farm_flatness_check_radius", d.farm_flatness_check_radius),
            farm_flatness_threshold=_float("lint/farm_flatness_threshold", d.farm_flatness_threshold),
            required_trees_near_wirtschaft=_int(
                "lint/required_trees_near_wirtschaft", d.required_trees_near_wirtschaft
            ),
            wirtschaft_tree_search_radius=_int("lint/wirtschaft_tree_search_radius", d.wirtschaft_tree_search_radius),
            max_recommended_objects=_int("lint/max_recommended_objects", d.max_recommended_objects),
        )

        if folder and os.path.isdir(folder):
            self._folder_edit.setText(folder)
            self._load_maps(folder)

    def _on_cell_clicked(self, row: int, col: int):
        if col != 0:
            return
        cb_item = self._table.item(row, 0)
        if cb_item is None:
            return
        # Qt already toggled the checkbox; read the new state to propagate.
        new_state = cb_item.checkState()
        if self._last_clicked_row is not None and QApplication.keyboardModifiers() & Qt.KeyboardModifier.ShiftModifier:
            lo = min(self._last_clicked_row, row)
            hi = max(self._last_clicked_row, row)
            for r in range(lo, hi + 1):
                item = self._table.item(r, 0)
                if item:
                    item.setCheckState(new_state)
        self._last_clicked_row = row

    def _show_selection_help(self):
        dlg = QDialog(self)
        dlg.setWindowTitle("Selection help")
        dlg.setMinimumWidth(420)
        layout = QVBoxLayout(dlg)

        text = QLabel(
            "<h3>Selecting maps</h3>"
            "<table cellspacing='6'>"
            "<tr><td><b>Click checkbox</b></td>"
            "<td>Toggle that map on&nbsp;/&nbsp;off.</td></tr>"
            "<tr><td><b>Shift&nbsp;+&nbsp;click&nbsp;checkbox</b></td>"
            "<td>Toggle all maps between the last clicked row "
            "and this one to the same state.</td></tr>"
            "<tr><td><b>Select&nbsp;all</b></td>"
            "<td>Check every map currently visible in the list.</td></tr>"
            "<tr><td><b>Select&nbsp;none</b></td>"
            "<td>Uncheck every map currently visible in the list.</td></tr>"
            "</table>"
            "<p style='color:grey;font-size:small;'>"
            "Only visible rows (matching the current search) are affected "
            "by Select all / Select none and Shift-click ranges.</p>"
        )
        text.setTextFormat(Qt.TextFormat.RichText)
        text.setWordWrap(True)
        layout.addWidget(text)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok)
        buttons.accepted.connect(dlg.accept)
        layout.addWidget(buttons)

        dlg.exec()

    def _select_all(self):
        for r in range(self._table.rowCount()):
            self._table.item(r, 0).setCheckState(Qt.CheckState.Checked)

    def _select_none(self):
        for r in range(self._table.rowCount()):
            self._table.item(r, 0).setCheckState(Qt.CheckState.Unchecked)

    def _on_double_click(self, row: int, col: int):
        if col != 1:
            return
        name_item = self._table.item(row, 1)
        if name_item:
            folder = name_item.data(Qt.ItemDataRole.UserRole)
            if folder and os.path.isdir(folder):
                _open_folder(folder)

    def _validate_maps(self):
        checked_maps = []
        for r in range(self._table.rowCount()):
            cb_item = self._table.item(r, 0)
            name_item = self._table.item(r, 1)
            if cb_item and name_item and cb_item.checkState() == Qt.CheckState.Checked:
                checked_maps.append(os.path.join(name_item.data(Qt.ItemDataRole.UserRole), name_item.text()))

        if not checked_maps:
            return

        progress = QProgressDialog("Preparing…", "Cancel", 0, len(checked_maps), self)
        progress.setWindowTitle("Validating maps")
        progress.setWindowModality(Qt.WindowModality.WindowModal)
        progress.setMinimumDuration(0)
        progress.setValue(0)

        canceled = False

        def on_cancel():
            nonlocal canceled
            canceled = True

        progress.canceled.connect(on_cancel)

        self._worker = LintWorker(checked_maps, self._lint_config)

        def on_progress(i: int, name: str):
            if canceled:
                self._worker.requestInterruption()
                return
            progress.setLabelText(f"Validating {name}…")
            progress.setValue(i)

        def on_finished(results: dict):
            was_canceled = canceled
            progress.close()
            if not was_canceled and results:
                dlg = ValidationDialog(results, self)
                dlg.exec()

        self._worker.progress.connect(on_progress)
        self._worker.finished.connect(on_finished)
        self._worker.start()


def main():
    app = QApplication(sys.argv)
    window = MapLinterWindow()
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
