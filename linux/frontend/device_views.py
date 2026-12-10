# SPDX-License-Identifier: GPL-2.0-only
"""Scrollable, selectable radar using the same peer model as the device list."""
import math
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPalette, QPen
from PySide6.QtWidgets import QGraphicsObject, QGraphicsScene, QGraphicsView


class DeviceNode(QGraphicsObject):
    def __init__(self, radar, key, name, protocol, icon):
        super().__init__()
        self.radar, self.key = radar, key
        self.name, self.protocol, self.icon = name, protocol, icon
        self.setFlags(QGraphicsObject.ItemIsSelectable | QGraphicsObject.ItemIsFocusable)
        self.setAcceptDrops(True)
        self.setToolTip(name + '\n' + protocol)
        self.setCursor(Qt.PointingHandCursor)

    def boundingRect(self):
        return QRectF(-77, -56, 154, 114)

    def paint(self, painter, *_):
        palette = self.radar.palette()
        painter.setRenderHint(QPainter.Antialiasing)
        accent = palette.color(QPalette.Highlight)
        background = palette.color(QPalette.Base)
        if self.isSelected():
            background = accent.lighter(175) if background.lightness() > 128 else accent.darker(180)
        painter.setBrush(background)
        painter.setPen(QPen(accent if self.isSelected() else palette.color(QPalette.Mid), 2 if self.isSelected() else 1))
        painter.drawEllipse(QRectF(-30, -51, 60, 60))
        if not self.icon.isNull():
            self.icon.paint(painter, -19, -40, 38, 38)
        painter.setPen(palette.color(QPalette.Text))
        font = painter.font()
        font.setBold(self.isSelected()); painter.setFont(font)
        metrics = painter.fontMetrics()
        painter.drawText(QRectF(-74, 15, 148, 20), Qt.AlignCenter, metrics.elidedText(self.name, Qt.ElideRight, 144))
        font.setBold(False); font.setPointSizeF(max(8, font.pointSizeF() - 1)); painter.setFont(font)
        painter.setPen(palette.color(QPalette.PlaceholderText))
        painter.drawText(QRectF(-74, 36, 148, 18), Qt.AlignCenter, painter.fontMetrics().elidedText(self.protocol, Qt.ElideRight, 144))

    def mouseDoubleClickEvent(self, event):
        self.setSelected(True)
        self.radar.activated.emit(self.key)
        event.accept()

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Return, Qt.Key_Enter):
            self.radar.activated.emit(self.key)
            event.accept()
        else:
            super().keyPressEvent(event)

    def contextMenuEvent(self, event):
        self.radar.context_requested.emit(self.key, event.screenPos())
        event.accept()

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls(): event.acceptProposedAction()

    def dropEvent(self, event):
        if event.mimeData().hasUrls():
            self.radar.dropped.emit(self.key, [url.toString() for url in event.mimeData().urls()])
            event.acceptProposedAction()


class Radar(QGraphicsView):
    selected = Signal(list)
    activated = Signal(str)
    context_requested = Signal(str, object)
    dropped = Signal(str, list)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.scene = QGraphicsScene(self)
        self.setScene(self.scene)
        self.setRenderHint(QPainter.Antialiasing)
        self.setDragMode(QGraphicsView.RubberBandDrag)
        self.setAlignment(Qt.AlignCenter)
        self.setMinimumSize(300, 280)
        self.nodes, self.syncing = {}, False
        self.hub = None
        self.scene.selectionChanged.connect(self.selection_changed)

    def selection_changed(self):
        if not self.syncing:
            self.selected.emit([item.key for item in self.scene.selectedItems() if isinstance(item, DeviceNode)])

    def sync(self, peers, selected, hub_icon, hub_name):
        self.syncing = True
        self.scene.clear(); self.nodes.clear()
        accent = self.palette().color(QPalette.Highlight)
        faint = QColor(accent); faint.setAlpha(40)
        count = len(peers)
        # Each ring has at least 155px of arc per device; every peer remains
        # reachable by scene scrolling instead of silently truncating the list.
        rings, remaining, radius = [], count, 150
        while remaining > 0:
            capacity = max(5, int(2 * math.pi * radius / 170))
            take = min(capacity, remaining)
            rings.append((radius, take)); remaining -= take; radius += 140
        for r in [item[0] for item in rings] or [150]:
            wave = self.scene.addEllipse(-r, -r, r * 2, r * 2, QPen(faint, 1))
            wave.setZValue(-1)
        self.hub = DeviceNode(self, '', hub_name, 'nekodrop', hub_icon)
        self.hub.setFlags(QGraphicsObject.GraphicsItemFlag(0))
        self.hub.setAcceptDrops(False); self.hub.setCursor(Qt.ArrowCursor)
        self.scene.addItem(self.hub)
        index = 0
        for radius, take in rings:
            for position in range(take):
                key, name, protocol, icon = peers[index]; index += 1
                angle = -math.pi / 2 + position * 2 * math.pi / take
                node = DeviceNode(self, key, name, protocol, icon)
                node.setPos(math.cos(angle) * radius, math.sin(angle) * radius)
                self.scene.addItem(node)
                node.setSelected(key in selected)
                self.nodes[key] = node
        self.scene.setSceneRect(self.scene.itemsBoundingRect().adjusted(-25, -25, 25, 25))
        self.syncing = False

    def select(self, keys):
        self.syncing = True
        for key, item in self.nodes.items(): item.setSelected(key in keys)
        self.syncing = False


class Grid(Radar):
    """Responsive icon grid sharing radar's selection and file drop behavior."""
    def sync(self, peers, selected, hub_icon=None, hub_name=None):
        self.syncing = True
        self.scene.clear(); self.nodes.clear()
        for key, name, protocol, icon in peers:
            node = DeviceNode(self, key, name, protocol, icon)
            self.scene.addItem(node)
            node.setSelected(key in selected)
            self.nodes[key] = node
        self.reflow()
        self.syncing = False

    def reflow(self):
        columns = max(1, (self.viewport().width() - 16) // 166)
        for index, node in enumerate(self.nodes.values()):
            node.setPos(88 + index % columns * 166, 65 + index // columns * 128)
        self.scene.setSceneRect(self.scene.itemsBoundingRect().adjusted(-8, -8, 8, 8))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, 'nodes'): self.reflow()


def hub_kind(choice):
    if choice in ('desktop', 'laptop'): return choice
    root = Path('/sys/class/power_supply')
    try:
        return 'laptop' if any((item / 'type').read_text().strip() == 'Battery' for item in root.iterdir() if (item / 'type').is_file()) else 'desktop'
    except OSError:
        return 'desktop'
