"""Console & PC sidebar listing systems, collapsible PC genre sublist, counters, and cache meter."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QBrush, QColor, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (
    QFrame,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QProgressBar,
    QVBoxLayout,
    QWidget,
)

from retrovault.data.models import SystemConfig, SystemCounts
from retrovault.data.source_manager import PC_GENRE_ORDER
from retrovault.ui.theme import format_bytes

_ROLE_SYSTEM_ID = int(Qt.ItemDataRole.UserRole)
_ROLE_GENRE = int(Qt.ItemDataRole.UserRole) + 1

_GENRE_ACCENT_COLORS: dict[str, str] = {
    "RPG": "#A855F7",
    "Aventura": "#10B981",
    "Disparos": "#EF4444",
    "Estrategia": "#F59E0B",
    "Acción": "#F97316",
    "Carreras": "#3B82F6",
    "Simulación": "#06B6D4",
    "Deportes": "#22C55E",
    "Puzzle y Otros": "#94A3B8",
}


def _make_color_dot_icon(hex_color: str, small: bool = False) -> QIcon:
    pix = QPixmap(14, 14)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(hex_color))
    if small:
        painter.drawRoundedRect(4, 4, 6, 6, 2, 2)
    else:
        painter.drawEllipse(2, 2, 10, 10)
    painter.end()
    return QIcon(pix)


_SIDEBAR_LABELS: dict[str, str] = {
    "nes": "NES",
    "snes": "Super Nintendo",
    "gb": "Game Boy",
    "gbc": "Game Boy Color",
    "gba": "Game Boy Advance",
    "n64": "Nintendo 64",
    "nds": "Nintendo DS",
    "gamecube": "GameCube",
    "wii": "Nintendo Wii",
    "ps1": "PlayStation",
    "ps2": "PlayStation 2",
    "xbox": "Xbox",
    "psp": "PSP",
    "sms": "Master System",
    "gg": "Game Gear",
    "genesis": "Mega Drive",
    "segacd": "Sega CD",
    "sega32x": "Sega 32X",
    "dreamcast": "Dreamcast",
    "arcade": "Arcade / Neo Geo",
    "ngp": "Neo Geo Pocket",
    "pce": "PC Engine",
    "atari2600": "Atari 2600",
    "atari7800": "Atari 7800",
    "pc_dos": "PC Clásico (DOS)",
}


class ConsoleSidebar(QFrame):
    """Left sidebar with system selection, collapsible PC genre sublist, counts, and SSD cache meter."""

    system_selected = Signal(str)  # emits system_id or "all"
    genre_selected = Signal(str, str)  # emits (system_id, genre) where genre=="" means all

    def __init__(self, systems: list[SystemConfig], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("SidebarFrame")
        self.setMinimumWidth(215)
        self.setMaximumWidth(255)
        self._systems = systems
        self._system_rows: dict[str, int] = {}
        self._genre_rows: dict[tuple[str, str], int] = {}
        self._last_counts: dict[str, SystemCounts] = {}
        self._genre_counts: dict[str, dict[str, int]] = {}
        self._pc_expanded = False
        self._suppress_signal = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 10, 8, 10)
        layout.setSpacing(6)

        header = QLabel("CONSOLAS Y PC")
        header.setObjectName("SidebarHeader")
        layout.addWidget(header)

        self.list_widget = QListWidget()
        self.list_widget.setObjectName("SystemList")
        self.list_widget.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list_widget.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
        self.list_widget.currentRowChanged.connect(self._on_row_changed)
        layout.addWidget(self.list_widget, 1)

        # SSD Cache Usage Card
        self.storage_card = QFrame()
        self.storage_card.setObjectName("StorageCard")
        s_layout = QVBoxLayout(self.storage_card)
        s_layout.setContentsMargins(10, 8, 10, 8)
        s_layout.setSpacing(4)

        self.storage_title = QLabel("Caché SSD local")
        self.storage_title.setStyleSheet("font-size: 11px; font-weight: 700; color: #94A3B8;")
        s_layout.addWidget(self.storage_title)

        self.storage_value = QLabel("0 B (0 juegos)")
        self.storage_value.setStyleSheet("font-size: 12px; font-weight: 700; color: #F8FAFC;")
        s_layout.addWidget(self.storage_value)

        self.storage_bar = QProgressBar()
        self.storage_bar.setRange(0, 100)
        self.storage_bar.setValue(0)
        self.storage_bar.setTextVisible(False)
        self.storage_bar.setFixedHeight(6)
        s_layout.addWidget(self.storage_bar)

        layout.addWidget(self.storage_card)
        self._populate_items()

    def _populate_items(self) -> None:
        self._suppress_signal = True
        self.list_widget.clear()
        self._system_rows.clear()
        self._genre_rows.clear()

        all_item = QListWidgetItem(_make_color_dot_icon("#38BDF8"), "Todas las consolas  (0/0)")
        all_item.setData(_ROLE_SYSTEM_ID, "all")
        all_item.setData(_ROLE_GENRE, "")
        self.list_widget.addItem(all_item)
        self._system_rows["all"] = 0

        for sys_cfg in self._systems:
            label = _SIDEBAR_LABELS.get(sys_cfg.id, sys_cfg.name)
            prefix = "▸ " if sys_cfg.id == "pc_dos" else ""
            item = QListWidgetItem(
                _make_color_dot_icon(sys_cfg.accent_color),
                f"{prefix}{label}  (0/0)",
            )
            item.setData(_ROLE_SYSTEM_ID, sys_cfg.id)
            item.setData(_ROLE_GENRE, "")
            item.setToolTip(f"{sys_cfg.name} ({sys_cfg.manufacturer}, {sys_cfg.year})")
            row_idx = self.list_widget.count()
            self.list_widget.addItem(item)
            self._system_rows[sys_cfg.id] = row_idx

            if sys_cfg.id == "pc_dos":
                for genre in PC_GENRE_ORDER:
                    g_color = _GENRE_ACCENT_COLORS.get(genre, "#38BDF8")
                    g_item = QListWidgetItem(
                        _make_color_dot_icon(g_color, small=True),
                        f"   ↳ {genre}  (0)",
                    )
                    g_item.setData(_ROLE_SYSTEM_ID, "pc_dos")
                    g_item.setData(_ROLE_GENRE, genre)
                    g_item.setForeground(QBrush(QColor("#CBD5E1")))
                    g_item.setToolTip(f"PC Clásico (MS-DOS) · Género: {genre}")
                    g_row = self.list_widget.count()
                    self.list_widget.addItem(g_item)
                    g_item.setHidden(True)
                    self._genre_rows[("pc_dos", genre)] = g_row

        self.list_widget.setCurrentRow(0)
        self._suppress_signal = False

    def _set_pc_genres_expanded(self, expanded: bool) -> None:
        self._pc_expanded = expanded
        g_counts = self._genre_counts.get("pc_dos", {})
        has_any_counts = any(v > 0 for v in g_counts.values())
        for (sys_id, genre), row_idx in self._genre_rows.items():
            if sys_id != "pc_dos":
                continue
            item = self.list_widget.item(row_idx)
            if item is None:
                continue
            cnt = g_counts.get(genre, 0)
            # When expanded, show every genre that has games (or all genres if catalog hasn't synced yet)
            should_show = expanded and (cnt > 0 or not has_any_counts)
            item.setHidden(not should_show)
        # Update chevron indicator on pc_dos row
        pc_row = self._system_rows.get("pc_dos")
        if pc_row is not None:
            pc_item = self.list_widget.item(pc_row)
            if pc_item is not None:
                sc = self._last_counts.get("pc_dos", SystemCounts(system_id="pc_dos"))
                label = _SIDEBAR_LABELS.get("pc_dos", "PC Clásico (DOS)")
                chevron = "▾ " if expanded else "▸ "
                pc_item.setText(f"{chevron}{label}  ({sc.downloaded}/{sc.total})")

    def update_counts(self, counts: dict[str, SystemCounts]) -> None:
        """Refresh per-system downloaded/total counters and overall SSD cache usage."""
        self._last_counts = dict(counts)
        total_all = sum(c.total for c in counts.values())
        dl_all = sum(c.downloaded for c in counts.values())
        bytes_all = sum(c.cache_bytes for c in counts.values())

        first = self.list_widget.item(self._system_rows.get("all", 0))
        if first is not None:
            first.setText(f"Todas las consolas  ({dl_all}/{total_all})")

        for sys_cfg in self._systems:
            row_idx = self._system_rows.get(sys_cfg.id)
            if row_idx is None:
                continue
            item = self.list_widget.item(row_idx)
            if item is None:
                continue
            sc = counts.get(sys_cfg.id, SystemCounts(system_id=sys_cfg.id))
            label = _SIDEBAR_LABELS.get(sys_cfg.id, sys_cfg.name)
            prefix = ("▾ " if self._pc_expanded else "▸ ") if sys_cfg.id == "pc_dos" else ""
            item.setText(f"{prefix}{label}  ({sc.downloaded}/{sc.total})")
            item.setToolTip(
                f"{sys_cfg.name}\nDescargados: {sc.downloaded} / {sc.total}\n"
                f"Caché local: {format_bytes(sc.cache_bytes)}"
            )

        self.storage_value.setText(f"{format_bytes(bytes_all)} ({dl_all} ROMs)")
        # Reference bar scale: 20 GB soft cap visual indicator
        pct = min(100, int((bytes_all / (20 * 1024**3)) * 100)) if bytes_all > 0 else 0
        self.storage_bar.setValue(max(2, pct) if bytes_all > 0 else 0)

    def update_genre_counts(self, system_id: str, genre_counts: dict[str, int]) -> None:
        """Refresh per-genre counters for the collapsible PC genre sublist."""
        self._genre_counts[system_id] = dict(genre_counts)
        for (sid, genre), row_idx in self._genre_rows.items():
            if sid != system_id:
                continue
            item = self.list_widget.item(row_idx)
            if item is None:
                continue
            cnt = int(genre_counts.get(genre, 0))
            item.setText(f"   ↳ {genre}  ({cnt})")
        if system_id == "pc_dos":
            self._set_pc_genres_expanded(self._pc_expanded)

    def current_system_id(self) -> str:
        item = self.list_widget.currentItem()
        if item is None:
            return "all"
        return str(item.data(_ROLE_SYSTEM_ID))

    def current_genre(self) -> str:
        item = self.list_widget.currentItem()
        if item is None:
            return ""
        return str(item.data(_ROLE_GENRE) or "")

    def select_system(self, system_id: str) -> None:
        row_idx = self._system_rows.get(system_id)
        if row_idx is not None:
            self.list_widget.setCurrentRow(row_idx)

    def select_genre(self, system_id: str, genre: str) -> None:
        if system_id == "pc_dos":
            self._set_pc_genres_expanded(True)
        row_idx = self._genre_rows.get((system_id, genre))
        if row_idx is not None:
            self.list_widget.setCurrentRow(row_idx)

    def step_system(self, delta: int) -> None:
        """Switch visible sidebar entry via DualSense L1 (-1) / R1 (+1) with wrap-around."""
        count = self.list_widget.count()
        if count == 0:
            return
        cur = self.list_widget.currentRow()
        for step in range(1, count + 1):
            candidate = (cur + delta * step) % count
            item = self.list_widget.item(candidate)
            if item is not None and not item.isHidden():
                self.list_widget.setCurrentRow(candidate)
                return

    def _on_row_changed(self, row: int) -> None:
        if self._suppress_signal or row < 0:
            return
        item = self.list_widget.item(row)
        if item is None:
            return
        sys_id = str(item.data(_ROLE_SYSTEM_ID))
        genre = str(item.data(_ROLE_GENRE) or "")
        self._set_pc_genres_expanded(sys_id == "pc_dos")
        if genre:
            self.genre_selected.emit(sys_id, genre)
        else:
            self.system_selected.emit(sys_id)
