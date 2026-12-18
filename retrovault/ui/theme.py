"""Commercial-grade dark console-mode theme (Playnite / Steam Big Picture / Pegasus aesthetic)."""

from __future__ import annotations

PALETTE = {
    "bg_deep": "#0B0F19",
    "bg_surface": "#111827",
    "bg_elevated": "#182235",
    "bg_card": "#151E30",
    "bg_card_hover": "#1E2B44",
    "border_subtle": "#24324B",
    "border_focus": "#38BDF8",
    "accent_primary": "#38BDF8",
    "accent_secondary": "#6366F1",
    "accent_play": "#10B981",
    "accent_play_hover": "#34D399",
    "accent_download": "#2563EB",
    "accent_download_hover": "#3B82F6",
    "accent_warn": "#F59E0B",
    "accent_danger": "#EF4444",
    "text_primary": "#F8FAFC",
    "text_secondary": "#94A3B8",
    "text_muted": "#64748B",
}


def build_stylesheet() -> str:
    """Return full Qt6 QSS stylesheet with unmistakable DualSense/keyboard focus states."""
    return f"""
    QMainWindow, QDialog {{
        background-color: {PALETTE["bg_deep"]};
        color: {PALETTE["text_primary"]};
        font-family: "Inter", "Ubuntu", "Cantarell", "Noto Sans", sans-serif;
        font-size: 13px;
    }}

    QWidget {{
        color: {PALETTE["text_primary"]};
    }}

    /* Top bar */
    QFrame#TopBar {{
        background-color: {PALETTE["bg_surface"]};
        border-bottom: 1px solid {PALETTE["border_subtle"]};
    }}

    QLabel#BrandTitle {{
        font-size: 18px;
        font-weight: 800;
        letter-spacing: 0.8px;
        color: {PALETTE["text_primary"]};
    }}

    QLabel#BrandTag {{
        font-size: 10px;
        font-weight: 700;
        color: {PALETTE["accent_primary"]};
        background-color: rgba(56, 189, 248, 0.14);
        border: 1px solid rgba(56, 189, 248, 0.35);
        border-radius: 4px;
        padding: 2px 6px;
    }}

    QLineEdit#SearchInput {{
        background-color: {PALETTE["bg_deep"]};
        color: {PALETTE["text_primary"]};
        border: 2px solid {PALETTE["border_subtle"]};
        border-radius: 10px;
        padding: 7px 14px;
        font-size: 13px;
        selection-background-color: {PALETTE["accent_secondary"]};
    }}
    QLineEdit#SearchInput:focus {{
        border: 2px solid {PALETTE["border_focus"]};
        background-color: #0F172A;
    }}

    QPushButton[class="FilterPill"] {{
        background-color: {PALETTE["bg_elevated"]};
        color: {PALETTE["text_secondary"]};
        border: 2px solid transparent;
        border-radius: 9px;
        padding: 6px 13px;
        font-weight: 600;
        font-size: 12px;
    }}
    QPushButton[class="FilterPill"]:hover {{
        background-color: {PALETTE["bg_card_hover"]};
        color: {PALETTE["text_primary"]};
    }}
    QPushButton[class="FilterPill"]:checked {{
        background-color: rgba(56, 189, 248, 0.18);
        color: {PALETTE["accent_primary"]};
        border: 2px solid rgba(56, 189, 248, 0.55);
    }}
    QPushButton[class="FilterPill"]:focus {{
        border: 2px solid {PALETTE["border_focus"]};
    }}

    QPushButton#SettingsButton {{
        background-color: {PALETTE["bg_elevated"]};
        color: {PALETTE["text_primary"]};
        border: 2px solid {PALETTE["border_subtle"]};
        border-radius: 9px;
        padding: 6px 12px;
        font-weight: 600;
        font-size: 12px;
    }}
    QPushButton#SettingsButton:hover, QPushButton#SettingsButton:focus {{
        border: 2px solid {PALETTE["border_focus"]};
        background-color: {PALETTE["bg_card_hover"]};
    }}

    QLabel#GamepadBadge {{
        background-color: {PALETTE["bg_elevated"]};
        color: {PALETTE["text_secondary"]};
        border: 1px solid {PALETTE["border_subtle"]};
        border-radius: 9px;
        padding: 5px 11px;
        font-size: 12px;
        font-weight: 600;
    }}
    QLabel#GamepadBadge[connected="true"] {{
        background-color: rgba(16, 185, 129, 0.15);
        color: #6EE7B7;
        border: 1px solid rgba(16, 185, 129, 0.45);
    }}

    /* Sidebar */
    QFrame#SidebarFrame {{
        background-color: {PALETTE["bg_surface"]};
        border-right: 1px solid {PALETTE["border_subtle"]};
    }}

    QLabel#SidebarHeader {{
        font-size: 11px;
        font-weight: 700;
        letter-spacing: 1.1px;
        color: {PALETTE["text_muted"]};
        padding: 4px 8px;
    }}

    QListWidget#SystemList {{
        background-color: transparent;
        border: none;
        outline: none;
        padding: 4px 6px;
    }}
    QListWidget#SystemList::item {{
        border-radius: 9px;
        padding: 8px 10px;
        margin: 2px 0px;
        color: {PALETTE["text_secondary"]};
        border: 2px solid transparent;
    }}
    QListWidget#SystemList::item:hover {{
        background-color: {PALETTE["bg_elevated"]};
        color: {PALETTE["text_primary"]};
    }}
    QListWidget#SystemList::item:selected {{
        background-color: rgba(56, 189, 248, 0.18);
        color: {PALETTE["text_primary"]};
        border: 2px solid rgba(56, 189, 248, 0.75);
        font-weight: 700;
    }}
    QListWidget#SystemList::item:selected:!active {{
        background-color: rgba(56, 189, 248, 0.14);
        border: 2px solid rgba(56, 189, 248, 0.45);
    }}

    QFrame#StorageCard {{
        background-color: {PALETTE["bg_elevated"]};
        border: 1px solid {PALETTE["border_subtle"]};
        border-radius: 10px;
    }}

    /* Center Virtualized Game Grid */
    QListView#GameGrid {{
        background-color: {PALETTE["bg_deep"]};
        border: none;
        outline: none;
        padding: 10px;
    }}

    /* Right Detail Panel */
    QFrame#DetailFrame {{
        background-color: {PALETTE["bg_surface"]};
        border-left: 1px solid {PALETTE["border_subtle"]};
    }}

    QScrollArea#DetailScroll {{
        background-color: transparent;
        border: none;
    }}
    QScrollArea#DetailScroll > QWidget > QWidget {{
        background-color: transparent;
    }}

    QLabel#DetailTitle {{
        font-size: 18px;
        font-weight: 800;
        color: {PALETTE["text_primary"]};
    }}

    QLabel#DetailDescription {{
        color: {PALETTE["text_secondary"]};
        font-size: 12px;
        line-height: 1.45;
    }}

    QLabel[class="ChipBadge"] {{
        background-color: {PALETTE["bg_elevated"]};
        color: {PALETTE["text_secondary"]};
        border: 1px solid {PALETTE["border_subtle"]};
        border-radius: 6px;
        padding: 3px 8px;
        font-size: 11px;
        font-weight: 700;
    }}

    QLabel[class="StatusOk"] {{
        background-color: rgba(16, 185, 129, 0.15);
        color: #6EE7B7;
        border: 1px solid rgba(16, 185, 129, 0.4);
        border-radius: 7px;
        padding: 5px 9px;
        font-size: 11px;
        font-weight: 600;
    }}
    QLabel[class="StatusWarn"] {{
        background-color: rgba(245, 158, 11, 0.16);
        color: #FCD34D;
        border: 1px solid rgba(245, 158, 11, 0.45);
        border-radius: 7px;
        padding: 5px 9px;
        font-size: 11px;
        font-weight: 600;
    }}
    QLabel[class="StatusError"] {{
        background-color: rgba(239, 68, 68, 0.16);
        color: #FCA5A5;
        border: 1px solid rgba(239, 68, 68, 0.45);
        border-radius: 7px;
        padding: 5px 9px;
        font-size: 11px;
        font-weight: 600;
    }}

    QPushButton#PrimaryActionButton {{
        background-color: {PALETTE["accent_download"]};
        color: #FFFFFF;
        border: 2px solid transparent;
        border-radius: 11px;
        padding: 12px 16px;
        font-size: 14px;
        font-weight: 800;
        letter-spacing: 0.3px;
    }}
    QPushButton#PrimaryActionButton:hover {{
        background-color: {PALETTE["accent_download_hover"]};
    }}
    QPushButton#PrimaryActionButton[mode="play"] {{
        background-color: {PALETTE["accent_play"]};
        color: #041B11;
    }}
    QPushButton#PrimaryActionButton[mode="play"]:hover {{
        background-color: {PALETTE["accent_play_hover"]};
    }}
    QPushButton#PrimaryActionButton:focus {{
        border: 3px solid {PALETTE["border_focus"]};
    }}
    QPushButton#PrimaryActionButton:disabled {{
        background-color: {PALETTE["bg_elevated"]};
        color: {PALETTE["text_muted"]};
    }}

    QPushButton#SecondaryButton, QPushButton#FavoriteButton {{
        background-color: {PALETTE["bg_elevated"]};
        color: {PALETTE["text_primary"]};
        border: 2px solid {PALETTE["border_subtle"]};
        border-radius: 9px;
        padding: 8px 12px;
        font-weight: 600;
        font-size: 12px;
    }}
    QPushButton#SecondaryButton:hover, QPushButton#FavoriteButton:hover,
    QPushButton#SecondaryButton:focus, QPushButton#FavoriteButton:focus {{
        border: 2px solid {PALETTE["border_focus"]};
        background-color: {PALETTE["bg_card_hover"]};
    }}
    QPushButton#FavoriteButton[favorite="true"] {{
        background-color: rgba(245, 158, 11, 0.18);
        color: #FCD34D;
        border: 2px solid rgba(245, 158, 11, 0.55);
    }}

    QPushButton#DangerButton {{
        background-color: rgba(239, 68, 68, 0.12);
        color: #FCA5A5;
        border: 2px solid rgba(239, 68, 68, 0.38);
        border-radius: 9px;
        padding: 8px 12px;
        font-weight: 600;
        font-size: 12px;
    }}
    QPushButton#DangerButton:hover, QPushButton#DangerButton:focus {{
        background-color: rgba(239, 68, 68, 0.25);
        border: 2px solid {PALETTE["accent_danger"]};
        color: #FFFFFF;
    }}
    QPushButton#DangerButton:disabled {{
        opacity: 0.4;
        background-color: {PALETTE["bg_elevated"]};
        color: {PALETTE["text_muted"]};
        border: 1px solid {PALETTE["border_subtle"]};
    }}

    QProgressBar {{
        background-color: {PALETTE["bg_deep"]};
        border: 1px solid {PALETTE["border_subtle"]};
        border-radius: 6px;
        height: 12px;
        text-align: center;
        font-size: 10px;
        color: {PALETTE["text_primary"]};
    }}
    QProgressBar::chunk {{
        background-color: qlineargradient(
            x1:0, y1:0, x2:1, y2:0,
            stop:0 {PALETTE["accent_secondary"]},
            stop:1 {PALETTE["accent_primary"]}
        );
        border-radius: 5px;
    }}

    /* Footer PlayStation button legend */
    QFrame#FooterBar {{
        background-color: {PALETTE["bg_surface"]};
        border-top: 1px solid {PALETTE["border_subtle"]};
    }}

    QLabel[class="HintKey"] {{
        background-color: {PALETTE["bg_elevated"]};
        color: {PALETTE["accent_primary"]};
        border: 1px solid rgba(56, 189, 248, 0.4);
        border-radius: 10px;
        padding: 2px 8px;
        font-weight: 800;
        font-size: 11px;
    }}
    QLabel[class="HintLabel"] {{
        color: {PALETTE["text_secondary"]};
        font-size: 12px;
        font-weight: 600;
    }}

    /* Scrollbars */
    QScrollBar:vertical {{
        background: transparent;
        width: 8px;
        margin: 2px;
    }}
    QScrollBar::handle:vertical {{
        background: #2C3D5E;
        min-height: 28px;
        border-radius: 4px;
    }}
    QScrollBar::handle:vertical:hover {{
        background: #3E547F;
    }}
    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
        height: 0px;
    }}

    /* Tabs & TextEdit inside Settings Modal */
    QTabWidget::pane {{
        border: 1px solid {PALETTE["border_subtle"]};
        border-radius: 10px;
        background-color: {PALETTE["bg_surface"]};
        padding: 6px;
    }}
    QTabBar::tab {{
        background-color: {PALETTE["bg_elevated"]};
        color: {PALETTE["text_secondary"]};
        border: 2px solid transparent;
        border-top-left-radius: 8px;
        border-top-right-radius: 8px;
        padding: 8px 16px;
        margin-right: 4px;
        font-weight: 700;
    }}
    QTabBar::tab:selected {{
        background-color: {PALETTE["bg_surface"]};
        color: {PALETTE["accent_primary"]};
        border-bottom: 2px solid {PALETTE["accent_primary"]};
    }}
    QPlainTextEdit {{
        background-color: {PALETTE["bg_deep"]};
        color: #E2E8F0;
        border: 1px solid {PALETTE["border_subtle"]};
        border-radius: 8px;
        font-family: "JetBrains Mono", "Ubuntu Mono", monospace;
        font-size: 12px;
        padding: 8px;
    }}
    QPlainTextEdit:focus {{
        border: 2px solid {PALETTE["border_focus"]};
    }}
    QTableWidget {{
        background-color: {PALETTE["bg_deep"]};
        alternate-background-color: #0E1524;
        gridline-color: {PALETTE["border_subtle"]};
        border: 1px solid {PALETTE["border_subtle"]};
        border-radius: 8px;
    }}
    QHeaderView::section {{
        background-color: {PALETTE["bg_elevated"]};
        color: {PALETTE["text_secondary"]};
        padding: 6px 8px;
        border: none;
        font-weight: 700;
        font-size: 11px;
    }}
    """


def format_bytes(num_bytes: int) -> str:
    """Format byte counts into clean human-readable MB/GB strings."""
    if num_bytes <= 0:
        return "0 B"
    units = ("B", "KB", "MB", "GB", "TB")
    val = float(num_bytes)
    for unit in units:
        if val < 1024.0 or unit == units[-1]:
            if unit in ("B", "KB"):
                return f"{int(round(val))} {unit}"
            return f"{val:.1f} {unit}"
        val /= 1024.0
    return f"{num_bytes} B"
