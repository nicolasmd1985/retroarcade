"""Top navigation bar with live FTS5 search, filter pills, DualSense battery badge, and settings."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QWidget,
)

from retrovault.data.models import FilterMode, GamepadState


class TopBar(QFrame):
    """Header bar providing live search, library filters, 1G1R toggle, catalog sync, DualSense status, and Settings."""

    search_changed = Signal(str)
    filter_changed = Signal(object)  # FilterMode
    toggle_1g1r_changed = Signal(bool)
    sync_catalog_requested = Signal()
    settings_requested = Signal()

    def __init__(self, only_1g1r: bool = True, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("TopBar")
        self.setFixedHeight(56)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 8, 12, 8)
        layout.setSpacing(8)

        # Brand identity
        brand_title = QLabel("RETROVAULT")
        brand_title.setObjectName("BrandTitle")
        layout.addWidget(brand_title)

        brand_tag = QLabel("OPENGL")
        brand_tag.setObjectName("BrandTag")
        brand_tag.setToolTip("Perfil Intel HD 4400: OpenGL forzado (glcore/OGL)")
        layout.addWidget(brand_tag)

        # Live FTS5 search box
        self.search_input = QLineEdit()
        self.search_input.setObjectName("SearchInput")
        self.search_input.setPlaceholderText("Buscar juego, consola o región...  [□ / Ctrl+F]")
        self.search_input.setClearButtonEnabled(True)
        self.search_input.setMinimumWidth(175)
        self.search_input.textChanged.connect(self.search_changed.emit)
        layout.addWidget(self.search_input, 1)

        # Filter pills: Todos / Descargados / Favoritos
        self._filter_group = QButtonGroup(self)
        self._filter_group.setExclusive(True)

        self.btn_all = self._make_filter_pill("Todos", FilterMode.ALL, checked=True)
        self.btn_downloaded = self._make_filter_pill("Descargados", FilterMode.DOWNLOADED)
        self.btn_favorites = self._make_filter_pill("Favoritos", FilterMode.FAVORITES)

        layout.addWidget(self.btn_all)
        layout.addWidget(self.btn_downloaded)
        layout.addWidget(self.btn_favorites)

        # Quick 1G1R toggle ("1G1R (Limpio)" / "Todas las regiones")
        self.btn_1g1r = QPushButton("1G1R (Limpio)" if only_1g1r else "Todas las regiones")
        self.btn_1g1r.setObjectName("Toggle1G1RButton")
        self.btn_1g1r.setProperty("class", "FilterPill")
        self.btn_1g1r.setCheckable(True)
        self.btn_1g1r.setChecked(only_1g1r)
        self.btn_1g1r.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_1g1r.setToolTip(
            "Activa 1G1R (One Game, One ROM: USA > World > Europe > Spain > Japan, sin Betas/Demos/BIOS) "
            "o muestra todas las regiones."
        )
        self.btn_1g1r.clicked.connect(self._on_1g1r_toggled)
        layout.addWidget(self.btn_1g1r)

        # Quick full official catalog sync button
        self.sync_button = QPushButton("⟳ Catálogo")
        self.sync_button.setObjectName("SettingsButton")
        self.sync_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.sync_button.setToolTip("Sincronizar catálogo histórico completo (22 consolas, libretro-database)")
        self.sync_button.clicked.connect(self.sync_catalog_requested.emit)
        layout.addWidget(self.sync_button)

        # DualSense connection & battery badge
        self.gamepad_badge = QLabel("⌨ Teclado")
        self.gamepad_badge.setObjectName("GamepadBadge")
        self.gamepad_badge.setProperty("connected", "false")
        self.gamepad_badge.setToolTip("Estado del mando PlayStation 5 DualSense (USB-C / Bluetooth)")
        layout.addWidget(self.gamepad_badge)

        # Settings / Health button
        self.settings_button = QPushButton("Ajustes")
        self.settings_button.setObjectName("SettingsButton")
        self.settings_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.settings_button.setToolTip("Ajustes, Fuentes, Internet Archive y Salud del Sistema")
        self.settings_button.clicked.connect(self.settings_requested.emit)
        layout.addWidget(self.settings_button)

    def _on_1g1r_toggled(self, checked: bool) -> None:
        self.btn_1g1r.setText("1G1R (Limpio)" if checked else "Todas las regiones")
        self.toggle_1g1r_changed.emit(checked)

    def is_1g1r_enabled(self) -> bool:
        return self.btn_1g1r.isChecked()

    def set_syncing(self, active: bool) -> None:
        self.sync_button.setEnabled(not active)
        self.sync_button.setText("⟳ Sincronizando" if active else "⟳ Catálogo")

    def _make_filter_pill(
        self, text: str, mode: FilterMode, checked: bool = False
    ) -> QPushButton:
        btn = QPushButton(text)
        btn.setProperty("class", "FilterPill")
        btn.setCheckable(True)
        btn.setChecked(checked)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.clicked.connect(lambda _checked, m=mode: self.filter_changed.emit(m))
        self._filter_group.addButton(btn)
        return btn

    def current_filter(self) -> FilterMode:
        if self.btn_downloaded.isChecked():
            return FilterMode.DOWNLOADED
        if self.btn_favorites.isChecked():
            return FilterMode.FAVORITES
        return FilterMode.ALL

    def cycle_filter(self) -> FilterMode:
        """Cycle Todos -> Descargados -> Favoritos -> Todos."""
        cur = self.current_filter()
        if cur == FilterMode.ALL:
            self.btn_downloaded.setChecked(True)
            nxt = FilterMode.DOWNLOADED
        elif cur == FilterMode.DOWNLOADED:
            self.btn_favorites.setChecked(True)
            nxt = FilterMode.FAVORITES
        else:
            self.btn_all.setChecked(True)
            nxt = FilterMode.ALL
        self.filter_changed.emit(nxt)
        return nxt

    def update_gamepad_state(self, state: GamepadState) -> None:
        if state.connected:
            label = "DualSense" if state.is_dualsense else (state.name[:16] or "Mando SDL2")
            bat = f" · {state.battery_percent}%" if state.battery_percent is not None else ""
            conn = f" ({state.connection_type})" if state.connection_type else ""
            if state.paused:
                self.gamepad_badge.setText(f"🎮 {label} · En juego")
            else:
                self.gamepad_badge.setText(f"🎮 {label}{bat}")
            self.gamepad_badge.setToolTip(f"{state.name}{conn}{bat}")
            self.gamepad_badge.setProperty("connected", "true")
        else:
            self.gamepad_badge.setText("⌨ Teclado / Ratón")
            self.gamepad_badge.setToolTip(
                "Conecta tu DualSense por USB-C o Bluetooth en cualquier momento (hot-plug)."
            )
            self.gamepad_badge.setProperty("connected", "false")

        self.gamepad_badge.style().unpolish(self.gamepad_badge)
        self.gamepad_badge.style().polish(self.gamepad_badge)
