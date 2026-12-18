"""Game detail panel with smart Play/Download CTA, cancellable progress, Core/BIOS status, and cache cleanup."""

from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from retrovault.data.models import (
    BackendType,
    BiosCheckResult,
    BiosHealthState,
    DownloadProgress,
    GameEntry,
    SystemConfig,
)
from retrovault.ui.boxart_generator import generate_placeholder_boxart
from retrovault.ui.theme import format_bytes


class DetailPanel(QFrame):
    """Right-hand panel displaying selected game metadata, smart launch/download button, and status."""

    play_or_download_requested = Signal(object)  # GameEntry
    cancel_download_requested = Signal()
    cancel_game_download_requested = Signal(object)  # int | None (game_id)
    stop_emulator_requested = Signal()
    favorite_toggled = Signal(object)  # GameEntry
    delete_cache_requested = Signal(object)  # GameEntry
    fix_bios_or_core_requested = Signal(object)  # SystemConfig

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("DetailFrame")
        self.setMinimumWidth(305)
        self.setMaximumWidth(370)

        self._game: GameEntry | None = None
        self._system: SystemConfig | None = None
        self._downloading_game_id: int | None = None
        self._cancel_target_game_id: int | None = None
        self._active_download_ids: set[int] = set()
        self._queued_download_ids: list[int] = []
        self._max_concurrent_downloads: int = 2
        self._launching_game_id: int | None = None
        self._emulator_running: bool = False
        self._asset_fix_active: bool = False
        self._partial_bytes: int = 0

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        scroll = QScrollArea(self)
        scroll.setObjectName("DetailScroll")
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        outer.addWidget(scroll)

        content = QWidget()
        self._layout = QVBoxLayout(content)
        self._layout.setContentsMargins(16, 14, 16, 16)
        self._layout.setSpacing(10)
        scroll.setWidget(content)

        # Cover preview
        self.cover_label = QLabel()
        self.cover_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.cover_label.setFixedHeight(214)
        self._layout.addWidget(self.cover_label)

        # Title
        self.title_label = QLabel("Selecciona un juego")
        self.title_label.setObjectName("DetailTitle")
        self.title_label.setWordWrap(True)
        self._layout.addWidget(self.title_label)

        # Metadata chips row
        chips_row = QHBoxLayout()
        chips_row.setSpacing(6)
        self.chip_system = QLabel("—")
        self.chip_system.setProperty("class", "ChipBadge")
        self.chip_format = QLabel("—")
        self.chip_format.setProperty("class", "ChipBadge")
        self.chip_size = QLabel("—")
        self.chip_size.setProperty("class", "ChipBadge")
        chips_row.addWidget(self.chip_system)
        chips_row.addWidget(self.chip_format)
        chips_row.addWidget(self.chip_size)
        chips_row.addStretch(1)
        self._layout.addLayout(chips_row)

        # Smart Primary Action Button ("Descargar y Jugar" / "Jugar")
        self.primary_button = QPushButton("Descargar y Jugar")
        self.primary_button.setObjectName("PrimaryActionButton")
        self.primary_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.primary_button.clicked.connect(self._on_primary_clicked)
        self._layout.addWidget(self.primary_button)

        # Emergency Stop Emulator button (visible while RetroArch / Dolphin is running)
        self.stop_emulator_button = QPushButton("■  Detener emulador en ejecución")
        self.stop_emulator_button.setObjectName("DangerButton")
        self.stop_emulator_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.stop_emulator_button.clicked.connect(self.stop_emulator_requested.emit)
        self.stop_emulator_button.setVisible(False)
        self._layout.addWidget(self.stop_emulator_button)

        # Cancellable Download Progress Container
        self.progress_container = QFrame()
        self.progress_container.setObjectName("StorageCard")
        p_layout = QVBoxLayout(self.progress_container)
        p_layout.setContentsMargins(10, 8, 10, 8)
        p_layout.setSpacing(6)

        self.progress_stage_label = QLabel("Descargando...")
        self.progress_stage_label.setStyleSheet("font-size: 12px; font-weight: 700; color: #E2E8F0;")
        self.progress_stage_label.setWordWrap(True)
        p_layout.addWidget(self.progress_stage_label)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        p_layout.addWidget(self.progress_bar)

        p_foot = QHBoxLayout()
        self.progress_stats_label = QLabel("0 MB · 0%")
        self.progress_stats_label.setStyleSheet("font-size: 11px; color: #94A3B8;")
        p_foot.addWidget(self.progress_stats_label, 1)

        self.cancel_button = QPushButton("Cancelar")
        self.cancel_button.setObjectName("DangerButton")
        self.cancel_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.cancel_button.clicked.connect(self._on_cancel_clicked)
        p_foot.addWidget(self.cancel_button)
        p_layout.addLayout(p_foot)

        self.progress_container.setVisible(False)
        self._layout.addWidget(self.progress_container)

        # Secondary actions row: Favorite + Delete Local Cache
        sec_row = QHBoxLayout()
        sec_row.setSpacing(8)

        self.favorite_button = QPushButton("☆ Favorito")
        self.favorite_button.setObjectName("FavoriteButton")
        self.favorite_button.setProperty("favorite", "false")
        self.favorite_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.favorite_button.clicked.connect(self._on_favorite_clicked)
        sec_row.addWidget(self.favorite_button)

        self.delete_cache_button = QPushButton("Eliminar caché local")
        self.delete_cache_button.setObjectName("DangerButton")
        self.delete_cache_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.delete_cache_button.clicked.connect(self._on_delete_cache_clicked)
        sec_row.addWidget(self.delete_cache_button)

        self._layout.addLayout(sec_row)

        # Core & BIOS health status section
        health_header = QLabel("ESTADO DE EMULACIÓN")
        health_header.setStyleSheet(
            "font-size: 10px; font-weight: 800; letter-spacing: 1px; color: #64748B; margin-top: 4px;"
        )
        self._layout.addWidget(health_header)

        self.core_status_label = QLabel("Núcleo: —")
        self.core_status_label.setWordWrap(True)
        self.core_status_label.setProperty("class", "StatusOk")
        self._layout.addWidget(self.core_status_label)

        self.bios_status_label = QLabel("BIOS: —")
        self.bios_status_label.setWordWrap(True)
        self.bios_status_label.setProperty("class", "StatusOk")
        self._layout.addWidget(self.bios_status_label)

        self.fix_button = QPushButton("Preparar BIOS / Núcleo automáticamente")
        self.fix_button.setObjectName("SecondaryButton")
        self.fix_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.fix_button.clicked.connect(self._on_fix_clicked)
        self.fix_button.setVisible(False)
        self._layout.addWidget(self.fix_button)

        # Description
        self.description_label = QLabel("")
        self.description_label.setObjectName("DetailDescription")
        self.description_label.setWordWrap(True)
        self._layout.addWidget(self.description_label)

        self._layout.addStretch(1)
        self.show_empty()

    def show_empty(self) -> None:
        self._game = None
        self._system = None
        self.cover_label.clear()
        self.title_label.setText("Sin juego seleccionado")
        self.chip_system.setText("—")
        self.chip_format.setText("—")
        self.chip_size.setText("—")
        self.description_label.setText(
            "Navega por la cuadrícula con tu mando DualSense o teclado y pulsa ✕ / Enter para jugar."
        )
        self.primary_button.setText("Selecciona un título")
        self.primary_button.setEnabled(False)
        self.favorite_button.setEnabled(False)
        self.delete_cache_button.setEnabled(False)
        self.fix_button.setVisible(False)
        self.core_status_label.setVisible(False)
        self.bios_status_label.setVisible(False)

    def show_game(
        self,
        game: GameEntry,
        system: SystemConfig,
        core_installed: bool,
        backend_available: bool,
        bios_results: list[BiosCheckResult],
        partial_bytes: int = 0,
    ) -> None:
        self._game = game
        self._system = system
        self._partial_bytes = max(0, partial_bytes)
        self.core_status_label.setVisible(True)
        self.bios_status_label.setVisible(True)

        # Cover pixmap
        if game.boxart_path and Path(game.boxart_path).is_file():
            pix = QPixmap(game.boxart_path)
            if not pix.isNull():
                self.cover_label.setPixmap(
                    pix.scaled(
                        175,
                        205,
                        Qt.AspectRatioMode.KeepAspectRatio,
                        Qt.TransformationMode.SmoothTransformation,
                    )
                )
            else:
                self._set_placeholder_cover(game, system)
        else:
            self._set_placeholder_cover(game, system)

        self.title_label.setText(game.title)
        self.chip_system.setText(system.short_name)
        ext_label = (game.extension or "ROM").lstrip(".").upper()
        self.chip_format.setText(f"{ext_label} · {game.genre}" if game.genre else ext_label)
        display_size = game.local_size_bytes if game.is_downloaded else game.size_bytes
        self.chip_size.setText(format_bytes(display_size) if display_size > 0 else "Bajo demanda")

        # Smart CTA button — supports playing downloaded games while others download/queue!
        self._refresh_primary_cta()

        # Favorite toggle
        self.favorite_button.setEnabled(True)
        self.favorite_button.setText("★ Favorito" if game.is_favorite else "☆ Favorito")
        self.favorite_button.setProperty("favorite", "true" if game.is_favorite else "false")
        self._repolish(self.favorite_button)

        # Core / Backend health badge
        needs_fix = False
        if system.backend == BackendType.DOLPHIN:
            if backend_available:
                self._set_status_label(
                    self.core_status_label,
                    "✓ Dolphin Standalone listo (GameCube / Wii)",
                    "StatusOk",
                )
            elif sys.platform.startswith(("win", "darwin")):
                needs_fix = True
                self._set_status_label(
                    self.core_status_label,
                    "⬇ Dolphin Standalone se descargará automáticamente",
                    "StatusWarn",
                )
            else:
                self._set_status_label(
                    self.core_status_label,
                    "✕ Falta Dolphin Standalone (ejecuta setup_ubuntu.sh)",
                    "StatusError",
                )
        elif system.backend == BackendType.PCSX2:
            if backend_available:
                self._set_status_label(
                    self.core_status_label,
                    "✓ PCSX2 Standalone (OpenGL · 1x nativo)",
                    "StatusOk",
                )
            else:
                needs_fix = True
                self._set_status_label(
                    self.core_status_label,
                    "⬇ PCSX2 Standalone (OpenGL) se descargará automáticamente",
                    "StatusWarn",
                )
        elif system.backend == BackendType.XEMU:
            if backend_available:
                self._set_status_label(
                    self.core_status_label,
                    "✓ xemu Standalone (OpenGL · 1x nativo)",
                    "StatusOk",
                )
            else:
                needs_fix = True
                self._set_status_label(
                    self.core_status_label,
                    "⬇ xemu Standalone (OpenGL) se descargará automáticamente",
                    "StatusWarn",
                )
        else:
            if not backend_available:
                self._set_status_label(
                    self.core_status_label,
                    f"✕ Falta RetroArch · Núcleo: {system.core}",
                    "StatusError",
                )
            elif core_installed:
                self._set_status_label(
                    self.core_status_label,
                    f"✓ Núcleo {system.core} listo (OpenGL glcore)",
                    "StatusOk",
                )
            else:
                needs_fix = True
                self._set_status_label(
                    self.core_status_label,
                    f"⬇ Núcleo {system.core} se descargará automáticamente",
                    "StatusWarn",
                )

        # BIOS MD5 health badge
        if not bios_results:
            self._set_status_label(
                self.bios_status_label,
                "✓ No requiere archivos BIOS externos",
                "StatusOk",
            )
        else:
            missing_req = [r for r in bios_results if r.spec.required and r.state == BiosHealthState.MISSING]
            invalid_md5 = [r for r in bios_results if r.state == BiosHealthState.INVALID_MD5]
            if invalid_md5:
                needs_fix = True
                names = ", ".join(r.spec.filename for r in invalid_md5)
                self._set_status_label(
                    self.bios_status_label,
                    f"✕ BIOS con MD5 inválido: {names}",
                    "StatusError",
                )
            elif missing_req:
                needs_fix = True
                names = ", ".join(r.spec.filename for r in missing_req)
                self._set_status_label(
                    self.bios_status_label,
                    f"⚠ Faltan BIOS obligatorias: {names}",
                    "StatusWarn",
                )
            else:
                ok_count = sum(1 for r in bios_results if r.state == BiosHealthState.OK)
                if ok_count == 0:
                    opt_names = ", ".join(r.spec.filename for r in bios_results)
                    needs_fix = True
                    self._set_status_label(
                        self.bios_status_label,
                        f"○ BIOS opcional pendiente ({opt_names})",
                        "StatusWarn",
                    )
                else:
                    self._set_status_label(
                        self.bios_status_label,
                        f"✓ BIOS verificadas por MD5 ({ok_count}/{len(bios_results)})",
                        "StatusOk",
                    )

        self.fix_button.setVisible(needs_fix and not self._asset_fix_active and not self._emulator_running)

        desc_parts: list[str] = []
        if game.description:
            desc_parts.append(game.description)
        else:
            desc_parts.append(
                f"Título para {system.name} ({system.manufacturer}). "
                f"Archivo: {game.filename}"
            )
        if game.region:
            desc_parts.append(f"Región: {game.region}")
        if game.play_count > 0:
            desc_parts.append(f"Partidas jugadas: {game.play_count}")
        self.description_label.setText("\n\n".join(desc_parts))

    def _refresh_primary_cta(self) -> None:
        """Update primary button & delete-cache enabled state for the currently selected game."""
        game = self._game
        if game is None:
            return
        game_id = game.id
        is_launching_any = self._launching_game_id is not None or self._emulator_running
        is_this_downloading = game_id is not None and game_id in self._active_download_ids
        is_this_queued = game_id is not None and game_id in self._queued_download_ids

        if game.is_downloaded:
            if self._launching_game_id == game_id:
                self.primary_button.setText("▶  Iniciando...")
                self.primary_button.setEnabled(False)
            else:
                self.primary_button.setText("▶  Jugar")
                self.primary_button.setEnabled(not is_launching_any)
            self.primary_button.setProperty("mode", "play")
            self.delete_cache_button.setEnabled(
                not (self._launching_game_id == game_id or self._emulator_running)
            )
        elif is_this_downloading:
            self.primary_button.setText("⬇  Descargando...")
            self.primary_button.setProperty("mode", "download")
            self.primary_button.setEnabled(False)
            self.delete_cache_button.setEnabled(False)
        elif is_this_queued and game_id is not None:
            pos = self._queued_download_ids.index(game_id) + 1
            self.primary_button.setText(f"⏳  En cola (#{pos})")
            self.primary_button.setProperty("mode", "download")
            self.primary_button.setEnabled(False)
            self.delete_cache_button.setEnabled(False)
        else:
            active_n = len(self._active_download_ids)
            if self._partial_bytes > 0:
                saved = format_bytes(self._partial_bytes)
                if active_n == 0:
                    self.primary_button.setText(f"⬇  Reanudar ({saved})")
                elif active_n < self._max_concurrent_downloads:
                    self.primary_button.setText(f"⬇  Reanudar en paralelo ({saved})")
                else:
                    self.primary_button.setText(f"➕  Reanudar en cola ({saved})")
            elif active_n == 0:
                self.primary_button.setText("⬇  Descargar y Jugar")
            elif active_n < self._max_concurrent_downloads:
                self.primary_button.setText("⬇  Descargar en paralelo")
            else:
                self.primary_button.setText("➕  Añadir a la cola")
            self.primary_button.setProperty("mode", "download")
            self.primary_button.setEnabled(not self._asset_fix_active)
            self.delete_cache_button.setEnabled(False)
        self._repolish(self.primary_button)

    def sync_download_state(
        self,
        *,
        active_ids: set[int],
        queued_ids: list[int],
        max_concurrent: int,
        launching_game_id: int | None,
        asset_fix_active: bool,
        display_target_id: int | None,
        stage_text: str,
        stats_text: str,
        percent: int,
        cancel_label: str = "Cancelar",
    ) -> None:
        """Synchronize button labels & progress card with the live background download queue."""
        self._active_download_ids = set(active_ids)
        self._queued_download_ids = list(queued_ids)
        self._max_concurrent_downloads = max(1, max_concurrent)
        self._launching_game_id = launching_game_id
        self._asset_fix_active = asset_fix_active
        self._cancel_target_game_id = display_target_id
        self._downloading_game_id = display_target_id

        show_card = display_target_id is not None
        self.progress_container.setVisible(show_card)
        if show_card:
            self.progress_stage_label.setText(stage_text or "Descargando...")
            self.progress_stats_label.setText(stats_text or "")
            self.cancel_button.setText(cancel_label)
            if percent < 0:
                self.progress_bar.setRange(0, 0)
            else:
                self.progress_bar.setRange(0, 100)
                self.progress_bar.setValue(max(0, min(100, percent)))
        self._refresh_primary_cta()

    def set_download_active(self, game_id: int | None, stage_text: str = "") -> None:
        self._downloading_game_id = game_id
        self._cancel_target_game_id = game_id
        self._asset_fix_active = game_id == -1
        active = game_id is not None
        self.progress_container.setVisible(active)
        if active:
            self.progress_stage_label.setText(stage_text or "Preparando descarga...")
            self.progress_bar.setRange(0, 100)
            self.progress_bar.setValue(0)
            self.progress_stats_label.setText("Conectando...")
            self.cancel_button.setText("Cancelar")
            if game_id == -1:
                self.fix_button.setVisible(False)
        self._refresh_primary_cta()

    def set_emulator_running(self, running: bool) -> None:
        """Show emergency Stop button while an emulator session is active."""
        self._emulator_running = running
        self.stop_emulator_button.setVisible(running)
        self._refresh_primary_cta()

    def set_stage_status(self, stage_text: str, detail_text: str = "") -> None:
        """Update live cascade stage feedback (e.g. 'Buscando fuente...' -> 'Verificando BIOS...')."""
        self.progress_stage_label.setText(stage_text)
        if detail_text:
            self.progress_stats_label.setText(detail_text)
        self.progress_bar.setRange(0, 0)

    def update_download_progress(self, progress: DownloadProgress) -> None:
        if progress.stage == "extracting":
            self.progress_stage_label.setText(f"Extrayendo {progress.label}...")
            self.progress_bar.setRange(0, 0)  # indeterminate busy indicator
            self.progress_stats_label.setText("Descomprimiendo archivo...")
            return
        if progress.stage == "verifying":
            self.progress_stage_label.setText(f"Verificando MD5 de {progress.label}...")
            self.progress_bar.setRange(0, 0)
            self.progress_stats_label.setText("Comprobando integridad...")
            return

        self.progress_stage_label.setText(f"Descargando {progress.label}...")
        speed_txt = f"{format_bytes(int(progress.speed_bps))}/s" if progress.speed_bps > 0 else "—"
        if progress.total_bytes > 0:
            self.progress_bar.setRange(0, 100)
            pct = int(round(progress.percent))
            self.progress_bar.setValue(pct)
            self.progress_stats_label.setText(
                f"{format_bytes(progress.downloaded_bytes)} / {format_bytes(progress.total_bytes)} "
                f"· {pct}% · {speed_txt}"
            )
        else:
            self.progress_bar.setRange(0, 0)
            self.progress_stats_label.setText(
                f"{format_bytes(progress.downloaded_bytes)} · {speed_txt}"
            )

    def _set_placeholder_cover(self, game: GameEntry, system: SystemConfig) -> None:
        pix = generate_placeholder_boxart(
            game.title, system.short_name, system.accent_color, 165, 205
        )
        self.cover_label.setPixmap(pix)

    def _set_status_label(self, label: QLabel, text: str, css_class: str) -> None:
        label.setText(text)
        label.setProperty("class", css_class)
        self._repolish(label)

    @staticmethod
    def _repolish(widget: QWidget) -> None:
        widget.style().unpolish(widget)
        widget.style().polish(widget)

    def focusable_buttons(self) -> list[QPushButton]:
        """Return currently visible and enabled action buttons in top-to-bottom order."""
        candidates = [
            self.primary_button,
            self.cancel_button,
            self.favorite_button,
            self.delete_cache_button,
            self.fix_button,
        ]
        return [b for b in candidates if b.isVisible() and b.isEnabled()]

    def focus_first_button(self) -> bool:
        buttons = self.focusable_buttons()
        if not buttons:
            return False
        buttons[0].setFocus()
        return True

    def step_button_focus(self, delta: int) -> bool:
        buttons = self.focusable_buttons()
        if not buttons:
            return False
        focused_idx = -1
        for i, btn in enumerate(buttons):
            if btn.hasFocus():
                focused_idx = i
                break
        next_idx = 0 if focused_idx < 0 else (focused_idx + delta) % len(buttons)
        buttons[next_idx].setFocus()
        return True

    def activate_focused_button(self) -> bool:
        for btn in self.focusable_buttons():
            if btn.hasFocus():
                btn.click()
                return True
        return False

    def _on_primary_clicked(self) -> None:
        if self._game is not None:
            self.play_or_download_requested.emit(self._game)

    def _on_cancel_clicked(self) -> None:
        self.cancel_download_requested.emit()
        self.cancel_game_download_requested.emit(self._cancel_target_game_id)

    def _on_favorite_clicked(self) -> None:
        if self._game is not None:
            self.favorite_toggled.emit(self._game)

    def _on_delete_cache_clicked(self) -> None:
        if self._game is not None:
            self.delete_cache_requested.emit(self._game)

    def _on_fix_clicked(self) -> None:
        if self._system is not None:
            self.fix_bios_or_core_requested.emit(self._system)
