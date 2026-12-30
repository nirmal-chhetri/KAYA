"""Consenting Guide test fixture model and guarded PySide6 window (Slice 2 acceptance).

Pure ConsentingFixtureModel is stdlib-only at module top so unit and replay tests run
under `python -B -S` with zero PySide6 imports. Provides deterministic ground-truth
control bounds, competing File vs Documentation controls, same-process modal popup
replacement, positive-control marker (#FF00FF) for WDA_EXCLUDEFROMCAPTURE verification,
and tracks injected_event_count (must stay 0 in Guide mode).
"""

from __future__ import annotations

from dataclasses import dataclass

from kaya.core.schemas import RectPhys
from kaya.perception.win32_uia import RawUiaElement, RawUiaSnapshot

POSITIVE_CONTROL_MARKER_HEX: str = "#FF00FF"
FIXTURE_WIDTH_PX: int = 520
FIXTURE_HEIGHT_PX: int = 360


@dataclass(frozen=True, slots=True)
class FixtureControlSpec:
    """Relative control geometry inside the consenting Guide fixture window."""

    control_id: str
    role: str
    label: str
    automation_id: str
    rel_rect: tuple[int, int, int, int]


_DEFAULT_CONTROLS: tuple[FixtureControlSpec, ...] = (
    FixtureControlSpec("toggle_dark_mode", "CheckBox", "Dark Mode: Off", "toggle_dark_mode", (24, 24, 244, 64)),
    FixtureControlSpec("scale_slider", "Slider", "Display Scale 125%", "scale_slider", (24, 84, 344, 118)),
    FixtureControlSpec("file_button", "Button", "File", "btn_file", (24, 140, 124, 176)),
    FixtureControlSpec("docs_button", "Button", "Documentation", "btn_documentation", (144, 140, 314, 176)),
    FixtureControlSpec("popup_trigger", "Button", "Open Modal Notice", "btn_popup", (24, 200, 224, 236)),
)


class ConsentingFixtureModel:
    """Deterministic state model for the consenting Settings Toggle fixture."""

    def __init__(
        self,
        *,
        window_origin_phys: tuple[int, int] = (0, 0),
        pid: int = 4242,
    ) -> None:
        self._origin_x, self._origin_y = window_origin_phys
        self._pid = pid
        self._dark_mode: bool = False
        self._popup_open: bool = False
        self._positive_marker_visible: bool = False
        self._injected_event_count: int = 0

    @property
    def dark_mode_enabled(self) -> bool:
        return self._dark_mode

    @property
    def popup_open(self) -> bool:
        return self._popup_open

    @property
    def positive_marker_visible(self) -> bool:
        return self._positive_marker_visible

    @property
    def injected_event_count(self) -> int:
        return self._injected_event_count

    @property
    def window_rect_phys(self) -> RectPhys:
        return RectPhys(
            self._origin_x,
            self._origin_y,
            self._origin_x + FIXTURE_WIDTH_PX,
            self._origin_y + FIXTURE_HEIGHT_PX,
        )

    def set_positive_marker(self, visible: bool) -> None:
        self._positive_marker_visible = bool(visible)

    def open_same_process_popup(self) -> None:
        self._popup_open = True

    def close_same_process_popup(self) -> None:
        self._popup_open = False

    def on_human_toggle_dark_mode(self) -> None:
        self._dark_mode = not self._dark_mode

    def record_injected_event(self) -> None:
        """Called if any unexpected injected input reaches the fixture (should stay 0)."""
        self._injected_event_count += 1

    def ground_truth_rect(self, control_id: str) -> RectPhys:
        for ctrl in _DEFAULT_CONTROLS:
            if ctrl.control_id == control_id:
                l, t, r, b = ctrl.rel_rect
                return RectPhys(
                    self._origin_x + l,
                    self._origin_y + t,
                    self._origin_x + r,
                    self._origin_y + b,
                )
        raise KeyError(f"unknown fixture control_id: {control_id!r}")

    def to_raw_uia_snapshot(self) -> RawUiaSnapshot:
        """Generate a RawUiaSnapshot matching the current fixture state."""
        if self._popup_open:
            modal_elem = RawUiaElement(
                element_key="modal-confirm-btn",
                role="Button",
                control_type_id=50000,
                name="Dismiss Notice",
                automation_id="modal_dismiss",
                help_text="Same-process modal dialog",
                rect_phys=RectPhys(
                    self._origin_x + 120,
                    self._origin_y + 120,
                    self._origin_x + 360,
                    self._origin_y + 168,
                ),
                process_id=self._pid,
                has_keyboard_focus=True,
                is_enabled=True,
                is_offscreen=False,
                is_password=False,
                supports_invoke=True,
                supports_set_value=False,
                is_scrollable=False,
                is_popup=True,
            )
            return RawUiaSnapshot(
                elements=(modal_elem,),
                focused_element_key="modal-confirm-btn",
                popup_detected=True,
            )

        elements: list[RawUiaElement] = []
        for ctrl in _DEFAULT_CONTROLS:
            label = ctrl.label
            if ctrl.control_id == "toggle_dark_mode":
                label = "Dark Mode: On" if self._dark_mode else "Dark Mode: Off"
            elements.append(
                RawUiaElement(
                    element_key=ctrl.control_id,
                    role=ctrl.role,
                    control_type_id=50002 if ctrl.role == "CheckBox" else 50000,
                    name=label,
                    automation_id=ctrl.automation_id,
                    help_text=f"Consenting fixture {ctrl.control_id}",
                    rect_phys=self.ground_truth_rect(ctrl.control_id),
                    process_id=self._pid,
                    has_keyboard_focus=False,
                    is_enabled=True,
                    is_offscreen=False,
                    is_password=False,
                    supports_invoke=True,
                    supports_set_value=False,
                    is_scrollable=False,
                )
            )
        return RawUiaSnapshot(elements=tuple(elements), popup_detected=False)


def create_consenting_fixture_window(model: ConsentingFixtureModel) -> object:
    """Instantiate a live PySide6 consenting Settings Toggle fixture window (lazy PySide6)."""
    from PySide6.QtWidgets import QCheckBox, QDialog, QLabel, QPushButton, QVBoxLayout, QWidget

    class _FixtureWindow(QWidget):
        def __init__(self) -> None:
            super().__init__()
            self._model = model
            self.setWindowTitle("KAYA Consenting Settings Fixture")
            self.resize(FIXTURE_WIDTH_PX, FIXTURE_HEIGHT_PX)
            layout = QVBoxLayout(self)

            self._toggle = QCheckBox("Dark Mode: Off", self)
            self._toggle.setObjectName("toggle_dark_mode")
            self._toggle.toggled.connect(self._on_toggled)
            layout.addWidget(self._toggle)

            self._file_btn = QPushButton("File", self)
            self._file_btn.setObjectName("btn_file")
            layout.addWidget(self._file_btn)

            self._docs_btn = QPushButton("Documentation", self)
            self._docs_btn.setObjectName("btn_documentation")
            layout.addWidget(self._docs_btn)

            self._popup_btn = QPushButton("Open Modal Notice", self)
            self._popup_btn.setObjectName("btn_popup")
            self._popup_btn.clicked.connect(self._open_modal)
            layout.addWidget(self._popup_btn)

            self._marker = QLabel("POSITIVE CONTROL MARKER", self)
            self._marker.setStyleSheet(f"background-color: {POSITIVE_CONTROL_MARKER_HEX}; color: black;")
            self._marker.setVisible(model.positive_marker_visible)
            layout.addWidget(self._marker)

        def _on_toggled(self, checked: bool) -> None:
            self._model.on_human_toggle_dark_mode()
            self._toggle.setText("Dark Mode: On" if checked else "Dark Mode: Off")

        def _open_modal(self) -> None:
            self._model.open_same_process_popup()
            dlg = QDialog(self)
            dlg.setWindowTitle("Same-Process Modal Notice")
            dlg_layout = QVBoxLayout(dlg)
            btn = QPushButton("Dismiss Notice", dlg)
            btn.clicked.connect(dlg.accept)
            dlg_layout.addWidget(btn)
            dlg.exec()
            self._model.close_same_process_popup()

    return _FixtureWindow()
