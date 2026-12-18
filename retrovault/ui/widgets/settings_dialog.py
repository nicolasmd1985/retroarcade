"""Settings, Sources (sources.json editor), System Health (Cores/BIOS/OpenGL), and SSD Cache modal."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Callable

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from retrovault.core.bencode import detect_aria2c
from retrovault.core.bios_manager import BiosManager
from retrovault.core.core_manager import CoreManager
from retrovault.core.launcher import HybridLauncher
from retrovault.core.resolver_manager import ResolverManager
from retrovault.data.catalog_manager import CatalogManager
from retrovault.data.database import Database
from retrovault.data.models import BackendType, BiosHealthState
from retrovault.data.source_manager import SourceManager
from retrovault.paths import AppPaths
from retrovault.ui.theme import format_bytes


def _dir_size_bytes(directory: Path) -> int:
    if not directory.is_dir():
        return 0
    total = 0
    for p in directory.rglob("*"):
        if p.is_file():
            try:
                total += p.stat().st_size
            except OSError:
                pass
    return total


class SettingsDialog(QDialog):
    """Modal for editing/reloading sources.json, Archive.org cookies, syncing catalogs, BIOS/Cores, and SSD."""

    sync_sources_requested = Signal()
    sync_official_catalog_requested = Signal()
    test_archive_session_requested = Signal()
    download_missing_assets_requested = Signal()
    cache_cleaned = Signal()
    gl_fallback_changed = Signal(bool)
    graphics_profile_changed = Signal(str)

    def __init__(
        self,
        paths: AppPaths,
        db: Database,
        source_manager: SourceManager,
        catalog_manager: CatalogManager,
        core_manager: CoreManager,
        bios_manager: BiosManager,
        launcher: HybridLauncher,
        resolver_manager: ResolverManager | None = None,
        use_gl_fallback: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("RetroVault — Ajustes, Fuentes y Salud del Sistema")
        self.setModal(True)
        self.resize(940, 640)

        self.paths = paths
        self.db = db
        self.source_manager = source_manager
        self.catalog_manager = catalog_manager
        self.core_manager = core_manager
        self.bios_manager = bios_manager
        self.launcher = launcher
        self.resolver_manager = resolver_manager or ResolverManager(paths, db, source_manager)
        self._use_gl_fallback = use_gl_fallback

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(12)

        header = QHBoxLayout()
        title = QLabel("Ajustes, Fuentes y Salud del Sistema")
        title.setStyleSheet("font-size: 18px; font-weight: 800;")
        header.addWidget(title)
        header.addStretch(1)

        hint = QLabel("[L1/R1] Pestaña · [○ / Esc] Cerrar")
        hint.setStyleSheet("color: #94A3B8; font-size: 12px; font-weight: 600;")
        header.addWidget(hint)
        layout.addLayout(header)

        self.tabs = QTabWidget(self)
        layout.addWidget(self.tabs, 1)

        self._build_sources_tab()
        self._build_archive_tab()
        self._build_health_tab()
        self._build_storage_tab()

        # Footer action bar
        foot = QHBoxLayout()
        self.status_banner = QLabel("Configuración cargada.")
        self.status_banner.setStyleSheet("color: #94A3B8; font-size: 12px;")
        foot.addWidget(self.status_banner, 1)

        self.close_button = QPushButton("Cerrar  [○]")
        self.close_button.setObjectName("SecondaryButton")
        self.close_button.clicked.connect(self.accept)
        foot.addWidget(self.close_button)
        layout.addLayout(foot)

        self.refresh_all()

    def _build_sources_tab(self) -> None:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(10)

        info = QLabel(
            f"Archivo activo: {self.source_manager.active_path()}\n"
            "Soporta: http_index (Apache/Nginx/Myrient), archive_org, dat_file (.dat), "
            "torrent_index (descarga selectiva 1 archivo vía aria2c) y direct_catalog."
        )
        info.setWordWrap(True)
        info.setStyleSheet("color: #94A3B8; font-size: 12px;")
        layout.addWidget(info)

        self.sources_editor = QPlainTextEdit()
        self.sources_editor.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        layout.addWidget(self.sources_editor, 1)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)

        self.btn_save_sources = QPushButton("Validar y Guardar")
        self.btn_save_sources.setObjectName("PrimaryActionButton")
        self.btn_save_sources.clicked.connect(self._on_save_sources)
        btn_row.addWidget(self.btn_save_sources)

        self.btn_sync_official = QPushButton("Sincronizar catálogo oficial (22 consolas)")
        self.btn_sync_official.setObjectName("SecondaryButton")
        self.btn_sync_official.clicked.connect(self.sync_official_catalog_requested.emit)
        btn_row.addWidget(self.btn_sync_official)

        self.btn_sync_now = QPushButton("Sincronizar sources.json")
        self.btn_sync_now.setObjectName("SecondaryButton")
        self.btn_sync_now.clicked.connect(self.sync_sources_requested.emit)
        btn_row.addWidget(self.btn_sync_now)

        self.btn_reload_sources = QPushButton("Recargar")
        self.btn_reload_sources.setObjectName("SecondaryButton")
        self.btn_reload_sources.clicked.connect(self._on_reload_sources)
        btn_row.addWidget(self.btn_reload_sources)

        self.btn_load_example = QPushButton("Plantilla ejemplo")
        self.btn_load_example.setObjectName("SecondaryButton")
        self.btn_load_example.clicked.connect(self._on_load_example_template)
        btn_row.addWidget(self.btn_load_example)

        layout.addLayout(btn_row)
        self.tabs.addTab(tab, "Fuentes (sources.json)")

    def _build_archive_tab(self) -> None:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(12)

        intro = QLabel(
            "<b>Sesión opcional de Internet Archive (archive.org)</b><br>"
            "Algunos archivos en Internet Archive requieren una cuenta gratuita (devuelven HTTP 401/403). "
            "Si introduces tus cookies <code>logged-in-user</code> y <code>logged-in-sig</code>, "
            "RetroVault las enviará <b>exclusivamente</b> hacia dominios <code>archive.org</code>."
        )
        intro.setWordWrap(True)
        intro.setStyleSheet("font-size: 12px; color: #CBD5E1; line-height: 1.45;")
        layout.addWidget(intro)

        form_card = QFrame()
        form_card.setObjectName("StorageCard")
        form = QFormLayout(form_card)
        form.setContentsMargins(14, 14, 14, 14)
        form.setSpacing(10)

        self.archive_user_input = QLineEdit()
        self.archive_user_input.setObjectName("SearchInput")
        self.archive_user_input.setPlaceholderText("Ej. tu_correo%40ejemplo.com (cookie logged-in-user)")
        form.addRow("logged-in-user:", self.archive_user_input)

        self.archive_sig_input = QLineEdit()
        self.archive_sig_input.setObjectName("SearchInput")
        self.archive_sig_input.setEchoMode(QLineEdit.EchoMode.Password)
        self.archive_sig_input.setPlaceholderText("Valor de la cookie logged-in-sig de archive.org")
        form.addRow("logged-in-sig:", self.archive_sig_input)

        layout.addWidget(form_card)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)

        self.btn_save_archive = QPushButton("Guardar credenciales Archive.org")
        self.btn_save_archive.setObjectName("PrimaryActionButton")
        self.btn_save_archive.clicked.connect(self._on_save_archive_auth)
        btn_row.addWidget(self.btn_save_archive)

        self.btn_test_archive = QPushButton("Probar sesión Archive.org")
        self.btn_test_archive.setObjectName("SecondaryButton")
        self.btn_test_archive.clicked.connect(self._on_test_archive_session)
        btn_row.addWidget(self.btn_test_archive)

        self.btn_clear_archive = QPushButton("Borrar cookies")
        self.btn_clear_archive.setObjectName("DangerButton")
        self.btn_clear_archive.clicked.connect(self._on_clear_archive_auth)
        btn_row.addWidget(self.btn_clear_archive)

        btn_row.addStretch(1)
        layout.addLayout(btn_row)

        self.archive_status_label = QLabel("")
        self.archive_status_label.setWordWrap(True)
        self.archive_status_label.setProperty("class", "StatusWarn")
        layout.addWidget(self.archive_status_label)

        layout.addStretch(1)
        self.tabs.addTab(tab, "Internet Archive")

    def _build_health_tab(self) -> None:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(10)

        # Hardware & Emulators summary card
        hw_card = QFrame()
        hw_card.setObjectName("StorageCard")
        hw_layout = QVBoxLayout(hw_card)
        hw_layout.setContentsMargins(12, 10, 12, 10)
        hw_layout.setSpacing(6)

        self.hw_summary_label = QLabel("")
        self.hw_summary_label.setWordWrap(True)
        self.hw_summary_label.setStyleSheet("font-size: 12px; color: #E2E8F0;")
        hw_layout.addWidget(self.hw_summary_label)

        profile_row = QHBoxLayout()
        profile_lbl = QLabel("<b>Perfil gráfico:</b>")
        profile_lbl.setStyleSheet("font-size: 12px; color: #CBD5E1;")
        profile_row.addWidget(profile_lbl)

        self.profile_combo = QComboBox()
        self.profile_combo.addItem("Automático (detectar PC)", "auto")
        self.profile_combo.addItem("Bajo (Seguro · OpenGL 1x)", "low")
        self.profile_combo.addItem("Medio (HD · Vulkan / Metal / D3D12 · 2x)", "medium")
        self.profile_combo.addItem("Alto (Ultra · Vulkan / Metal / D3D12 · 3x)", "high")
        cur_mode = self.launcher.profile_mode
        idx = self.profile_combo.findData(cur_mode)
        if idx >= 0:
            self.profile_combo.setCurrentIndex(idx)
        self.profile_combo.currentIndexChanged.connect(self._on_profile_changed)
        profile_row.addWidget(self.profile_combo, 1)

        self.btn_regen_configs = QPushButton("Regenerar perfiles")
        self.btn_regen_configs.setObjectName("SecondaryButton")
        self.btn_regen_configs.clicked.connect(self._on_regenerate_configs)
        profile_row.addWidget(self.btn_regen_configs)
        hw_layout.addLayout(profile_row)

        gl_row = QHBoxLayout()
        self.gl_fallback_checkbox = QCheckBox(
            "Forzar OpenGL clásico 'gl' en RetroArch (fallback si 'glcore' falla en GPUs antiguas)"
        )
        self.gl_fallback_checkbox.setChecked(self._use_gl_fallback)
        self.gl_fallback_checkbox.toggled.connect(self._on_gl_fallback_toggled)
        gl_row.addWidget(self.gl_fallback_checkbox, 1)
        hw_layout.addLayout(gl_row)
        layout.addWidget(hw_card)

        # Cores & BIOS table
        self.health_table = QTableWidget(0, 4)
        self.health_table.setHorizontalHeaderLabels(
            ["Consola", "Backend / Núcleo", "Estado Núcleo", "BIOS (MD5)"]
        )
        self.health_table.setAlternatingRowColors(True)
        self.health_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.health_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        hdr = self.health_table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.health_table, 1)

        btn_row = QHBoxLayout()
        self.btn_refresh_health = QPushButton("Reescanear núcleos y MD5")
        self.btn_refresh_health.setObjectName("SecondaryButton")
        self.btn_refresh_health.clicked.connect(self.refresh_health_table)
        btn_row.addWidget(self.btn_refresh_health)

        self.btn_download_missing = QPushButton("Descargar núcleos y BIOS faltantes")
        self.btn_download_missing.setObjectName("PrimaryActionButton")
        self.btn_download_missing.clicked.connect(self.download_missing_assets_requested.emit)
        btn_row.addWidget(self.btn_download_missing)
        btn_row.addStretch(1)
        layout.addLayout(btn_row)

        self.tabs.addTab(tab, "Salud del Sistema (Núcleos y BIOS)")

    def _build_storage_tab(self) -> None:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(12)

        self.storage_summary = QLabel("")
        self.storage_summary.setWordWrap(True)
        self.storage_summary.setStyleSheet("font-size: 13px; color: #E2E8F0; line-height: 1.5;")
        layout.addWidget(self.storage_summary)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)

        self.btn_clear_thumbs = QPushButton("Limpiar caché de carátulas")
        self.btn_clear_thumbs.setObjectName("SecondaryButton")
        self.btn_clear_thumbs.clicked.connect(self._on_clear_thumbnails)
        btn_row.addWidget(self.btn_clear_thumbs)

        self.btn_clear_roms = QPushButton("Eliminar todas las ROMs en caché")
        self.btn_clear_roms.setObjectName("DangerButton")
        self.btn_clear_roms.clicked.connect(self._on_clear_all_roms)
        btn_row.addWidget(self.btn_clear_roms)
        btn_row.addStretch(1)
        layout.addLayout(btn_row)
        layout.addStretch(1)

        self.tabs.addTab(tab, "Almacenamiento SSD")

    def refresh_all(self) -> None:
        self.sources_editor.setPlainText(self.source_manager.read_raw_json())
        self._refresh_archive_tab()
        self.refresh_health_table()
        self.refresh_storage_summary()

    def _refresh_archive_tab(self) -> None:
        auth = self.resolver_manager.settings.get_archive_auth()
        self.archive_user_input.setText(auth.logged_in_user)
        self.archive_sig_input.setText(auth.logged_in_sig)
        if auth.is_configured:
            self.set_archive_test_result(
                True,
                f"Cookies guardadas para «{auth.logged_in_user}». Pulsa 'Probar sesión Archive.org' para verificarlas.",
            )
        else:
            self.set_archive_test_result(
                False,
                "Sin sesión configurada (las colecciones públicas funcionan sin cuenta; las restringidas 401/403 requieren cookies).",
            )

    def set_archive_test_result(self, ok: bool, message: str) -> None:
        self.archive_status_label.setText(message)
        self.archive_status_label.setProperty("class", "StatusOk" if ok else "StatusWarn")
        self.archive_status_label.style().unpolish(self.archive_status_label)
        self.archive_status_label.style().polish(self.archive_status_label)

    def _on_save_archive_auth(self) -> None:
        self.resolver_manager.settings.set_archive_auth(
            self.archive_user_input.text(), self.archive_sig_input.text()
        )
        self._refresh_archive_tab()
        self.set_status_message("Credenciales de Internet Archive guardadas.")

    def _on_test_archive_session(self) -> None:
        # Persist current field values before testing
        self.resolver_manager.settings.set_archive_auth(
            self.archive_user_input.text(), self.archive_sig_input.text()
        )
        self.set_archive_test_result(False, "Probando sesión contra archive.org...")
        self.test_archive_session_requested.emit()

    def _on_clear_archive_auth(self) -> None:
        self.resolver_manager.settings.set_archive_auth("", "")
        self._refresh_archive_tab()
        self.set_status_message("Cookies de Internet Archive eliminadas.")

    def set_status_message(self, msg: str) -> None:
        self.status_banner.setText(msg)

    def refresh_health_table(self) -> None:
        ra = self.core_manager.detect_retroarch()
        dolphin = self.core_manager.detect_dolphin()
        pcsx2 = self.core_manager.detect_pcsx2()
        xemu = self.core_manager.detect_xemu()
        aria2 = detect_aria2c()
        aria2_lbl = f"✓ {aria2}" if aria2 else "○ Opcional (aria2c)"
        hw = self.launcher.hardware_info
        prof = self.launcher.active_profile(use_gl_fallback=self._use_gl_fallback)
        self.hw_summary_label.setText(
            f"<b>Hardware detectado:</b> {hw.short_summary}<br>"
            f"<b>Perfil activo:</b> {prof.label} (modo: <code>{prof.mode_requested}</code>)<br>"
            f"<b>RetroArch:</b> {'✓ ' if ra.available else '✕ '}{ra.display_label} &nbsp;|&nbsp; "
            f"<b>Dolphin:</b> {'✓ ' if dolphin.available else '✕ '}{dolphin.display_label}<br>"
            f"<b>PCSX2:</b> {'✓ ' if pcsx2.available else '⬇ '}{pcsx2.display_label} &nbsp;|&nbsp; "
            f"<b>xemu (Xbox):</b> {'✓ ' if xemu.available else '⬇ '}{xemu.display_label} &nbsp;|&nbsp; "
            f"<b>aria2c:</b> {aria2_lbl}"
        )

        systems = self.catalog_manager.systems_order
        self.health_table.setRowCount(len(systems))
        for row, sys_cfg in enumerate(systems):
            self.health_table.setItem(row, 0, QTableWidgetItem(f"{sys_cfg.short_name} · {sys_cfg.name}"))
            if sys_cfg.backend == BackendType.DOLPHIN:
                backend_desc = "Dolphin Standalone (OGL)"
            elif sys_cfg.backend == BackendType.PCSX2:
                backend_desc = "PCSX2 Standalone (OGL)"
            elif sys_cfg.backend == BackendType.XEMU:
                backend_desc = "xemu Standalone (OGL)"
            else:
                backend_desc = f"RetroArch · {sys_cfg.core}"
            self.health_table.setItem(row, 1, QTableWidgetItem(backend_desc))

            if sys_cfg.backend == BackendType.DOLPHIN:
                core_txt = "✓ Listo" if dolphin.available else "✕ Instalar Dolphin"
            elif sys_cfg.backend == BackendType.PCSX2:
                core_txt = "✓ Listo" if pcsx2.available else "⬇ Descarga automática"
            elif sys_cfg.backend == BackendType.XEMU:
                core_txt = "✓ Listo" if xemu.available else "⬇ Descarga automática"
            else:
                installed = self.core_manager.resolve_installed_core(sys_cfg)
                core_txt = f"✓ {installed.name}" if installed else "⬇ Falta descargar"
            self.health_table.setItem(row, 2, QTableWidgetItem(core_txt))

            bios_checks = self.bios_manager.check_system_bios(sys_cfg)
            if not bios_checks:
                bios_txt = "No requerida"
            else:
                parts: list[str] = []
                for bc in bios_checks:
                    if bc.state == BiosHealthState.OK:
                        parts.append(f"✓ {bc.spec.filename}")
                    elif bc.state == BiosHealthState.INVALID_MD5:
                        parts.append(f"✕ {bc.spec.filename} (MD5 inválido)")
                    elif bc.state == BiosHealthState.MISSING:
                        parts.append(f"⚠ {bc.spec.filename} (falta)")
                    else:
                        parts.append(f"○ {bc.spec.filename} (opcional)")
                bios_txt = " · ".join(parts)
            self.health_table.setItem(row, 3, QTableWidgetItem(bios_txt))

    def refresh_storage_summary(self) -> None:
        roms_bytes = _dir_size_bytes(self.paths.roms_dir)
        thumbs_bytes = _dir_size_bytes(self.paths.thumbnails_dir)
        cores_bytes = _dir_size_bytes(self.paths.cores_dir)
        bios_bytes = _dir_size_bytes(self.paths.system_dir)
        dats_bytes = _dir_size_bytes(self.paths.dats_dir)
        total = roms_bytes + thumbs_bytes + cores_bytes + bios_bytes + dats_bytes
        self.storage_summary.setText(
            f"<b>Ruta de datos:</b> <code>{self.paths.data_dir}</code><br><br>"
            f"• <b>ROMs en caché:</b> {format_bytes(roms_bytes)}<br>"
            f"• <b>Carátulas en caché:</b> {format_bytes(thumbs_bytes)}<br>"
            f"• <b>Catálogos .dat (libretro-database):</b> {format_bytes(dats_bytes)}<br>"
            f"• <b>Núcleos Libretro:</b> {format_bytes(cores_bytes)}<br>"
            f"• <b>Archivos BIOS:</b> {format_bytes(bios_bytes)}<br><br>"
            f"<b>Uso total en SSD:</b> {format_bytes(total)}"
        )

    def handle_gamepad_action(self, action: str) -> None:
        """Allow navigating Settings modal completely with DualSense."""
        if action == "back":
            self.accept()
        elif action == "next_system":
            self.tabs.setCurrentIndex((self.tabs.currentIndex() + 1) % self.tabs.count())
        elif action == "prev_system":
            self.tabs.setCurrentIndex((self.tabs.currentIndex() - 1) % self.tabs.count())
        elif action == "up" and self.tabs.currentIndex() == 2:
            row = max(0, self.health_table.currentRow() - 1)
            self.health_table.selectRow(row)
        elif action == "down" and self.tabs.currentIndex() == 2:
            row = min(self.health_table.rowCount() - 1, self.health_table.currentRow() + 1)
            self.health_table.selectRow(row)
        elif action == "confirm":
            idx = self.tabs.currentIndex()
            if idx == 0:
                self.btn_sync_official.click()
            elif idx == 1:
                self.btn_test_archive.click()
            elif idx == 2:
                self.btn_download_missing.click()
            else:
                self.accept()

    def _on_save_sources(self) -> None:
        raw = self.sources_editor.toPlainText()
        try:
            self.source_manager.save_raw_json(raw)
        except json.JSONDecodeError as exc:
            QMessageBox.warning(
                self,
                "JSON inválido",
                f"El archivo sources.json tiene un error de sintaxis en la línea {exc.lineno}: {exc.msg}",
            )
            return
        except ValueError as exc:
            QMessageBox.warning(self, "Configuración de fuentes inválida", str(exc))
            return

        self.set_status_message("sources.json guardado y validado correctamente.")
        QMessageBox.information(
            self,
            "Fuentes guardadas",
            "sources.json se guardó correctamente. Pulsa 'Sincronizar catálogos ahora' para indexar los cambios.",
        )

    def _on_reload_sources(self) -> None:
        try:
            self.source_manager.reload()
            self.sources_editor.setPlainText(self.source_manager.read_raw_json())
            self.set_status_message("sources.json recargado desde disco.")
        except Exception as exc:
            QMessageBox.warning(self, "Error recargando sources.json", str(exc))

    def _on_load_example_template(self) -> None:
        if not self.paths.sources_example_path.is_file():
            QMessageBox.information(self, "Plantilla", "No se encontró config/sources.example.json.")
            return
        reply = QMessageBox.question(
            self,
            "Cargar plantilla documentada",
            "¿Reemplazar el contenido del editor con config/sources.example.json? "
            "(No se guardará hasta que pulses 'Validar y Guardar'.)",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.Yes:
            self.sources_editor.setPlainText(
                self.paths.sources_example_path.read_text(encoding="utf-8")
            )
            self.set_status_message("Plantilla cargada en el editor (sin guardar todavía).")

    def _on_profile_changed(self, index: int) -> None:
        mode = str(self.profile_combo.itemData(index) or "auto")
        self.resolver_manager.settings.graphics_profile = mode
        prof = self.launcher.set_profile_mode(mode)
        self.graphics_profile_changed.emit(mode)
        self._on_regenerate_configs()
        self.refresh_health_table()
        self.set_status_message(f"Perfil gráfico actualizado a: {prof.label} (modo: {mode}).")

    def _on_gl_fallback_toggled(self, checked: bool) -> None:
        self._use_gl_fallback = checked
        self.gl_fallback_changed.emit(checked)
        self.launcher.ensure_retroarch_configs(use_gl_fallback=checked)
        self.refresh_health_table()
        prof = self.launcher.active_profile(use_gl_fallback=checked)
        self.set_status_message(f"RetroArch actualizado a video_driver = '{prof.retroarch_video_driver}'.")

    def _on_regenerate_configs(self) -> None:
        self.launcher.ensure_retroarch_configs(
            use_gl_fallback=self._use_gl_fallback, force_core_opts=True
        )
        self.launcher.ensure_dolphin_configs()
        self.launcher.ensure_pcsx2_configs()
        self.launcher.ensure_xemu_configs()
        prof = self.launcher.active_profile(use_gl_fallback=self._use_gl_fallback)
        self.set_status_message(
            f"Perfiles RetroArch, Dolphin, PCSX2 y xemu regenerados ({prof.label})."
        )

    def _on_clear_thumbnails(self) -> None:
        if self.paths.thumbnails_dir.is_dir():
            shutil.rmtree(self.paths.thumbnails_dir, ignore_errors=True)
            self.paths.thumbnails_dir.mkdir(parents=True, exist_ok=True)
        self.refresh_storage_summary()
        self.cache_cleaned.emit()
        self.set_status_message("Caché de carátulas vaciada.")

    def _on_clear_all_roms(self) -> None:
        reply = QMessageBox.question(
            self,
            "Confirmar limpieza de ROMs",
            "¿Eliminar todas las ROMs descargadas en caché local para liberar espacio en el SSD?\n"
            "Tus favoritos y partidas guardadas (saves/states) se mantendrán intactos.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        if self.paths.roms_dir.is_dir():
            shutil.rmtree(self.paths.roms_dir, ignore_errors=True)
            self.paths.roms_dir.mkdir(parents=True, exist_ok=True)
        self.db.verify_local_files()
        self.refresh_storage_summary()
        self.cache_cleaned.emit()
        self.set_status_message("Todas las ROMs en caché local fueron eliminadas.")
