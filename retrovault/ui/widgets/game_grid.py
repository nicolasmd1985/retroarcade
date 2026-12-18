"""Virtualized 60 FPS game cover grid with async boxart loading and empty state handling."""

from __future__ import annotations

from collections import OrderedDict
from pathlib import Path
from typing import Callable

from PySide6.QtCore import (
    QAbstractListModel,
    QModelIndex,
    QPoint,
    QRect,
    QRectF,
    QSize,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QTextLayout,
)
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QListView,
    QPushButton,
    QStackedWidget,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QVBoxLayout,
    QWidget,
)

from retrovault.data.models import FilterMode, GameEntry, SystemConfig
from retrovault.ui.boxart_generator import generate_placeholder_boxart

ROLE_GAME = Qt.ItemDataRole.UserRole + 1


class GameListModel(QAbstractListModel):
    """Lightweight model backing thousands of GameEntry items without widget overhead."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._games: list[GameEntry] = []
        self._id_to_row: dict[int, int] = {}

    def set_games(self, games: list[GameEntry]) -> None:
        self.beginResetModel()
        self._games = list(games)
        self._id_to_row = {g.id: idx for idx, g in enumerate(self._games) if g.id is not None}
        self.endResetModel()

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        if parent.isValid():
            return 0
        return len(self._games)

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole) -> object:
        if not index.isValid() or not (0 <= index.row() < len(self._games)):
            return None
        game = self._games[index.row()]
        if role == Qt.ItemDataRole.DisplayRole:
            return game.title
        if role == ROLE_GAME:
            return game
        return None

    def game_at(self, row: int) -> GameEntry | None:
        if 0 <= row < len(self._games):
            return self._games[row]
        return None

    def update_game(self, updated: GameEntry) -> None:
        if updated.id is None or updated.id not in self._id_to_row:
            return
        row = self._id_to_row[updated.id]
        self._games[row] = updated
        idx = self.index(row, 0)
        self.dataChanged.emit(idx, idx)

    def row_for_game_id(self, game_id: int) -> int:
        return self._id_to_row.get(game_id, -1)


class GameCardDelegate(QStyledItemDelegate):
    """High-contrast console-mode cover card renderer with LRU pixmap cache."""

    def __init__(
        self,
        systems: dict[str, SystemConfig],
        request_boxart: Callable[[GameEntry], None],
        card_size: QSize = QSize(172, 238),
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._systems = systems
        self._request_boxart = request_boxart
        self._card_size = card_size
        self._pixmap_cache: OrderedDict[str, QPixmap] = OrderedDict()
        self._requested_ids: set[int] = set()
        self._max_cache = 240

    def set_card_size(self, size: QSize) -> None:
        if size != self._card_size:
            self._card_size = size
            self._pixmap_cache.clear()

    def reset_requested_boxart(self) -> None:
        """Clear in-flight boxart request tracking when switching consoles or filters."""
        self._requested_ids.clear()

    def mark_boxart_requested(self, game_id: int) -> bool:
        """Return True and mark game_id if it has not yet been requested in this view."""
        if game_id in self._requested_ids:
            return False
        self._requested_ids.add(game_id)
        return True

    def invalidate_game(self, game_id: int, boxart_path: str | None = None) -> None:
        self._requested_ids.discard(game_id)
        if boxart_path:
            self._pixmap_cache.pop(boxart_path, None)

    def sizeHint(self, option: QStyleOptionViewItem, index: QModelIndex) -> QSize:
        return self._card_size

    def _get_cover_pixmap(self, game: GameEntry, cover_w: int, cover_h: int) -> QPixmap:
        if game.boxart_path and Path(game.boxart_path).is_file():
            cache_key = f"{game.boxart_path}:{cover_w}x{cover_h}"
            cached = self._pixmap_cache.get(cache_key)
            if cached is not None:
                self._pixmap_cache.move_to_end(cache_key)
                return cached
            pix = QPixmap(game.boxart_path)
            if not pix.isNull():
                scaled = pix.scaled(
                    cover_w,
                    cover_h,
                    Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                    Qt.TransformationMode.SmoothTransformation,
                )
                # Center-crop to exact cover dimensions
                x_off = max(0, (scaled.width() - cover_w) // 2)
                y_off = max(0, (scaled.height() - cover_h) // 2)
                cropped = scaled.copy(x_off, y_off, cover_w, cover_h)
                self._pixmap_cache[cache_key] = cropped
                if len(self._pixmap_cache) > self._max_cache:
                    self._pixmap_cache.popitem(last=False)
                return cropped

        sys_cfg = self._systems.get(game.system_id)
        short = sys_cfg.short_name if sys_cfg else game.system_id.upper()
        accent = sys_cfg.accent_color if sys_cfg else "#38BDF8"
        return generate_placeholder_boxart(game.title, short, accent, cover_w, cover_h)

    def paint(
        self,
        painter: QPainter,
        option: QStyleOptionViewItem,
        index: QModelIndex,
    ) -> None:
        game = index.data(ROLE_GAME)
        if not isinstance(game, GameEntry):
            return

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        is_selected = bool(option.state & QStyle.StateFlag.State_Selected)
        is_hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)
        has_focus = bool(option.state & QStyle.StateFlag.State_HasFocus)

        card_rect = option.rect.adjusted(6, 6, -6, -6)
        radius = 12.0

        # Card surface
        bg_color = QColor("#1D2A42") if is_selected else (
            QColor("#1A2438") if is_hovered else QColor("#141C2E")
        )
        card_path = QPainterPath()
        card_path.addRoundedRect(QRectF(card_rect), radius, radius)
        painter.fillPath(card_path, bg_color)

        # Cover image area
        cover_margin = 7
        cover_w = card_rect.width() - cover_margin * 2
        cover_h = card_rect.height() - 52
        cover_rect = QRect(
            card_rect.left() + cover_margin,
            card_rect.top() + cover_margin,
            cover_w,
            cover_h,
        )
        cover_clip = QPainterPath()
        cover_clip.addRoundedRect(QRectF(cover_rect), 8.0, 8.0)
        painter.save()
        painter.setClipPath(cover_clip)
        cover_pix = self._get_cover_pixmap(game, cover_w, cover_h)
        painter.drawPixmap(cover_rect, cover_pix)
        painter.restore()

        # Status pills overlay on cover
        if game.is_downloaded:
            pill_rect = QRectF(cover_rect.right() - 56, cover_rect.top() + 7, 50, 19)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(16, 185, 129, 230))
            painter.drawRoundedRect(pill_rect, 6, 6)
            painter.setPen(QColor("#041B11"))
            painter.setFont(QFont("Inter", 7, QFont.Weight.ExtraBold))
            painter.drawText(pill_rect, Qt.AlignmentFlag.AlignCenter, "LOCAL")

        if game.is_favorite:
            star_rect = QRectF(cover_rect.left() + 6, cover_rect.bottom() - 25, 22, 20)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(15, 23, 42, 210))
            painter.drawRoundedRect(star_rect, 6, 6)
            painter.setPen(QColor("#FBBF24"))
            painter.setFont(QFont("Inter", 11, QFont.Weight.Bold))
            painter.drawText(star_rect, Qt.AlignmentFlag.AlignCenter, "★")

        # Title text below cover (crisp 2-line layout with exact second-line ellipsis)
        title_rect = QRect(
            card_rect.left() + 8,
            cover_rect.bottom() + 5,
            card_rect.width() - 16,
            36,
        )
        title_font = QFont("Inter", 9, QFont.Weight.Bold if is_selected else QFont.Weight.DemiBold)
        painter.setFont(title_font)
        painter.setPen(QColor("#F8FAFC") if is_selected else QColor("#E2E8F0"))
        self._draw_elided_two_lines(painter, title_rect, game.title, title_font)

        # Unmistakable high-contrast focus/selection border for couch/DualSense visibility
        if is_selected:
            pen_color = QColor("#38BDF8") if has_focus else QColor("#60A5FA")
            pen_width = 3.0 if has_focus else 2.2
            painter.setPen(QPen(pen_color, pen_width))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(QRectF(card_rect).adjusted(1, 1, -1, -1), radius, radius)
        elif is_hovered:
            painter.setPen(QPen(QColor("#334155"), 1.5))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(QRectF(card_rect).adjusted(1, 1, -1, -1), radius, radius)

        painter.restore()

    @staticmethod
    def _draw_elided_two_lines(
        painter: QPainter, rect: QRect, text: str, font: QFont
    ) -> None:
        """Render at most 2 clean wrapped lines, eliding overflow on line 2 with zero vertical clipping."""
        fm = QFontMetrics(font)
        line_h = fm.lineSpacing()
        layout = QTextLayout(text, font)
        layout.beginLayout()
        line1 = layout.createLine()
        if not line1.isValid():
            layout.endLayout()
            return
        line1.setLineWidth(rect.width())
        first_str = text[line1.textStart() : line1.textStart() + line1.textLength()].rstrip()
        rest_start = line1.textStart() + line1.textLength()
        rest_str = text[rest_start:].lstrip()
        layout.endLayout()

        if not rest_str:
            painter.drawText(
                rect, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, first_str
            )
            return

        second_elided = fm.elidedText(rest_str, Qt.TextElideMode.ElideRight, rect.width())
        top_y = rect.top() + max(0, (rect.height() - line_h * 2) // 2)
        painter.drawText(
            QRect(rect.left(), top_y, rect.width(), line_h),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            first_str,
        )
        painter.drawText(
            QRect(rect.left(), top_y + line_h, rect.width(), line_h),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            second_elided,
        )


class GameGridWidget(QWidget):
    """Container holding the virtualized QListView grid and a rich Empty State overlay."""

    game_selected = Signal(object)  # GameEntry | None
    game_activated = Signal(object)  # GameEntry (Enter / Double click / DualSense X)
    sync_requested = Signal()
    settings_requested = Signal()
    reset_filters_requested = Signal()

    def __init__(
        self,
        systems: dict[str, SystemConfig],
        request_boxart: Callable[[GameEntry], None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._systems = systems
        self._request_boxart = request_boxart
        self._model = GameListModel(self)
        self._delegate = GameCardDelegate(systems, request_boxart, parent=self)

        # Debounced viewport-only boxart queue timer (prevents flooding when scrolling 20,000+ games)
        self._viewport_timer = QTimer(self)
        self._viewport_timer.setSingleShot(True)
        self._viewport_timer.setInterval(75)
        self._viewport_timer.timeout.connect(self._enqueue_visible_boxart)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self._stack = QStackedWidget(self)
        layout.addWidget(self._stack)

        # Page 0: Virtualized QListView
        self.list_view = QListView()
        self.list_view.setObjectName("GameGrid")
        self.list_view.setModel(self._model)
        self.list_view.setItemDelegate(self._delegate)
        self.list_view.setViewMode(QListView.ViewMode.IconMode)
        self.list_view.setResizeMode(QListView.ResizeMode.Adjust)
        self.list_view.setMovement(QListView.Movement.Static)
        self.list_view.setUniformItemSizes(True)
        self.list_view.setLayoutMode(QListView.LayoutMode.Batched)
        self.list_view.setBatchSize(40)
        self.list_view.setSpacing(4)
        self.list_view.setMouseTracking(True)
        self.list_view.setVerticalScrollMode(QListView.ScrollMode.ScrollPerPixel)
        self.list_view.setSelectionMode(QListView.SelectionMode.SingleSelection)
        self.list_view.selectionModel().currentChanged.connect(self._on_current_changed)
        self.list_view.doubleClicked.connect(self._on_double_clicked)
        self.list_view.verticalScrollBar().valueChanged.connect(self._schedule_viewport_boxart)
        self._stack.addWidget(self.list_view)

        # Page 1: Empty state with actionable buttons
        self._empty_page = QWidget()
        e_layout = QVBoxLayout(self._empty_page)
        e_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        e_layout.setSpacing(12)

        self._empty_icon = QLabel("🎮")
        self._empty_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty_icon.setStyleSheet("font-size: 46px;")
        e_layout.addWidget(self._empty_icon)

        self._empty_title = QLabel("No se encontraron juegos")
        self._empty_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty_title.setStyleSheet("font-size: 20px; font-weight: 800; color: #F8FAFC;")
        e_layout.addWidget(self._empty_title)

        self._empty_subtitle = QLabel(
            "Sincroniza tus fuentes de catálogo o cambia los filtros activos."
        )
        self._empty_subtitle.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty_subtitle.setWordWrap(True)
        self._empty_subtitle.setMaximumWidth(460)
        self._empty_subtitle.setStyleSheet("font-size: 13px; color: #94A3B8;")
        e_layout.addWidget(self._empty_subtitle)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)
        btn_row.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.btn_empty_reset = QPushButton("Mostrar todos los juegos")
        self.btn_empty_reset.setObjectName("SecondaryButton")
        self.btn_empty_reset.clicked.connect(self.reset_filters_requested.emit)
        btn_row.addWidget(self.btn_empty_reset)

        self.btn_empty_sync = QPushButton("Sincronizar fuentes")
        self.btn_empty_sync.setObjectName("PrimaryActionButton")
        self.btn_empty_sync.clicked.connect(self.sync_requested.emit)
        btn_row.addWidget(self.btn_empty_sync)

        self.btn_empty_config = QPushButton("Configurar sources.json")
        self.btn_empty_config.setObjectName("SecondaryButton")
        self.btn_empty_config.clicked.connect(self.settings_requested.emit)
        btn_row.addWidget(self.btn_empty_config)

        e_layout.addLayout(btn_row)
        self._stack.addWidget(self._empty_page)

    @property
    def model(self) -> GameListModel:
        return self._model

    def set_games(
        self,
        games: list[GameEntry],
        filter_mode: FilterMode = FilterMode.ALL,
        search_query: str = "",
        system_name: str = "esta consola",
        preserve_game_id: int | None = None,
    ) -> None:
        self._viewport_timer.stop()
        self._delegate.reset_requested_boxart()
        self._model.set_games(games)
        if not games:
            self._update_empty_message(filter_mode, search_query, system_name)
            self._stack.setCurrentIndex(1)
            self.game_selected.emit(None)
            return

        self._stack.setCurrentIndex(0)
        target_row = 0
        if preserve_game_id is not None:
            found = self._model.row_for_game_id(preserve_game_id)
            if found >= 0:
                target_row = found

        idx = self._model.index(target_row, 0)
        self.list_view.setCurrentIndex(idx)
        self.game_selected.emit(self._model.game_at(target_row))
        self._schedule_viewport_boxart()

    def _schedule_viewport_boxart(self, *_args: object) -> None:
        if self._model.rowCount() > 0:
            self._viewport_timer.start()

    def visible_games(self) -> list[GameEntry]:
        """Return only the GameEntry items currently intersecting the QListView viewport."""
        total = self._model.rowCount()
        if total == 0:
            return []
        vp = self.list_view.viewport()
        vp_rect = vp.rect()
        if vp_rect.width() <= 0 or vp_rect.height() <= 0:
            return []

        cols = self.columns_per_row()
        card_h = max(1, self._delegate.sizeHint(QStyleOptionViewItem(), QModelIndex()).height() + 4)
        scroll_y = self.list_view.verticalScrollBar().value()
        first_row_line = max(0, scroll_y // card_h)
        visible_lines = (vp_rect.height() // card_h) + 2
        start_idx = min(total, first_row_line * cols)
        end_idx = min(total, (first_row_line + visible_lines) * cols)

        result: list[GameEntry] = []
        for row in range(start_idx, end_idx):
            game = self._model.game_at(row)
            if game is not None:
                result.append(game)
        return result

    def _enqueue_visible_boxart(self) -> None:
        """Queue async boxart fetches strictly for cards visible in the active viewport."""
        for game in self.visible_games():
            if game.id is None:
                continue
            if game.boxart_path and Path(game.boxart_path).is_file():
                continue
            if self._delegate.mark_boxart_requested(game.id):
                self._request_boxart(game)

    def _update_empty_message(
        self,
        filter_mode: FilterMode,
        search_query: str,
        system_name: str,
    ) -> None:
        if search_query.strip():
            self._empty_title.setText(f"Sin resultados para «{search_query.strip()}»")
            self._empty_subtitle.setText(
                "Prueba con otro término de búsqueda o cambia a 'Todas las consolas'."
            )
            self.btn_empty_reset.setVisible(True)
        elif filter_mode == FilterMode.DOWNLOADED:
            self._empty_title.setText(f"Aún no tienes juegos descargados en {system_name}")
            self._empty_subtitle.setText(
                "Cambia al filtro 'Todos', selecciona cualquier juego y pulsa 'Descargar y Jugar'."
            )
            self.btn_empty_reset.setVisible(True)
        elif filter_mode == FilterMode.FAVORITES:
            self._empty_title.setText("Todavía no tienes favoritos")
            self._empty_subtitle.setText(
                "Pulsa △ (Triángulo) o el botón Favorito en cualquier juego para fijarlo aquí."
            )
            self.btn_empty_reset.setVisible(True)
        else:
            self._empty_title.setText(f"No hay títulos catalogados para {system_name}")
            self._empty_subtitle.setText(
                "Añade una fuente HTTP (Myrient/Apache/Nginx), Archive.org o un archivo .dat "
                "en Ajustes > Fuentes y pulsa 'Sincronizar fuentes'."
            )
            self.btn_empty_reset.setVisible(False)

    def current_game(self) -> GameEntry | None:
        idx = self.list_view.currentIndex()
        if not idx.isValid():
            return None
        return self._model.game_at(idx.row())

    def update_game(self, game: GameEntry) -> None:
        if game.id is not None:
            self._delegate.invalidate_game(game.id, game.boxart_path)
        self._model.update_game(game)

    def columns_per_row(self) -> int:
        vp_w = max(1, self.list_view.viewport().width() - 20)
        card_w = self._delegate.sizeHint(QStyleOptionViewItem(), QModelIndex()).width() + 4
        return max(1, vp_w // max(1, card_w))

    def navigate_direction(self, direction: str) -> bool:
        """Move grid selection smoothly using DualSense D-Pad / Analog Stick.

        Returns False if moving left from column 0 so MainWindow can shift focus to Sidebar,
        or moving right from last column so MainWindow can shift focus to DetailPanel.
        """
        total = self._model.rowCount()
        if total == 0:
            return False

        cur_row = max(0, self.list_view.currentIndex().row())
        cols = self.columns_per_row()

        if direction == "left":
            if cur_row % cols == 0:
                return False
            new_row = cur_row - 1
        elif direction == "right":
            if cur_row % cols == cols - 1 or cur_row + 1 >= total:
                return False
            new_row = cur_row + 1
        elif direction == "up":
            new_row = max(0, cur_row - cols)
        elif direction == "down":
            new_row = min(total - 1, cur_row + cols)
        else:
            return False

        idx = self._model.index(new_row, 0)
        self.list_view.setCurrentIndex(idx)
        self.list_view.scrollTo(idx, QListView.ScrollHint.EnsureVisible)
        return True

    def adapt_for_width(self, window_width: int) -> None:
        """Adjust card proportions gracefully between 1366x768 and 1920x1080."""
        if window_width >= 1700:
            self._delegate.set_card_size(QSize(188, 256))
        else:
            self._delegate.set_card_size(QSize(168, 232))
        self.list_view.doItemsLayout()

    def _on_current_changed(self, current: QModelIndex, _previous: QModelIndex) -> None:
        game = self._model.game_at(current.row()) if current.isValid() else None
        self.game_selected.emit(game)

    def _on_double_clicked(self, index: QModelIndex) -> None:
        game = self._model.game_at(index.row())
        if game is not None:
            self.game_activated.emit(game)
