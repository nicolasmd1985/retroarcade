"""Console-mode footer bar showing PlayStation DualSense button hints."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QWidget


class FooterBar(QFrame):
    """Persistent PlayStation DualSense visual control guide bar."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("FooterBar")
        self.setFixedHeight(38)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(16, 4, 16, 4)
        layout.setSpacing(14)

        hints = [
            ("✕", "Jugar / Descargar"),
            ("○", "Atrás"),
            ("L1/R1", "Consola"),
            ("△", "Favorito"),
            ("□", "Buscar / Filtrar"),
            ("OPTIONS", "Ajustes"),
        ]
        for key_txt, desc_txt in hints:
            key_lbl = QLabel(key_txt)
            key_lbl.setProperty("class", "HintKey")
            desc_lbl = QLabel(desc_txt)
            desc_lbl.setProperty("class", "HintLabel")
            layout.addWidget(key_lbl)
            layout.addWidget(desc_lbl)

        layout.addStretch(1)

        self.status_label = QLabel("Listo · OpenGL HD 4400")
        self.status_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.status_label.setStyleSheet("color: #64748B; font-size: 11px; font-weight: 600;")
        layout.addWidget(self.status_label)

    def set_status(self, message: str) -> None:
        self.status_label.setText(message)
