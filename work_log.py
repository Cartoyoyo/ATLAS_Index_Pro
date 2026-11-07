"""Journal de travail : liste chronométrée des opérations de génération.

Affiché sur la dernière page de l'assistant. Chaque étape du dialogue est
une ligne de premier niveau ; les messages de l'export PDF s'y rangent :
  « ▶ X… »  ouvre une opération chronométrée,
  « ✓ X : … » la clôt,
  « ┌─ X ── » … « └── » forme un groupe repliable (inventaire, paramètres),
  « ⚠ … » est un avertissement, le reste une ligne d'information.
Il sert aussi de log : « Copier » met tout le journal dans le presse-papiers.
"""
import re
import time

from qgis.PyQt.QtCore import Qt, QTimer
from qgis.PyQt.QtGui import QBrush, QColor, QFont
from qgis.PyQt.QtWidgets import (
    QApplication, QHBoxLayout, QHeaderView, QLabel, QPushButton,
    QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget
)

# Opération en 1re colonne : l'indentation de l'arbre ne décale qu'elle
COL_OP, COL_DUR, COL_TIME = 0, 1, 2

_RUNNING, _OK, _WARN, _ERR = '⏳', '✔', '⚠', '✘'
_C_RUNNING = QColor('#2980b9')
_C_OK = QColor('#1e8449')
_C_WARN = QColor('#d35400')
_C_ERR = QColor('#c0392b')
_C_INFO = QColor('#7f8c8d')

# « ↳ feuillets 1-4/30 [A1, …] : 1m 54s — réseau: 0 req »
_RE_LOT = re.compile(
    r'^↳\s*(.*?)\s*:\s*((?:\d+h\s*)?(?:\d+m\s*)?[\d.]+m?s)\s*(?:—\s*(.*))?$')


def fmt_dur(seconds):
    """'230ms', '4.2s', '1m 23s', '1h 02m'."""
    if seconds < 1:
        return f"{int(seconds * 1000)}ms"
    if seconds < 60:
        return f"{seconds:.1f}s"
    m, s = divmod(int(round(seconds)), 60)
    if m < 60:
        return f"{m}m {s:02d}s"
    h, m = divmod(m, 60)
    return f"{h}h {m:02d}m"


class WorkLogPanel(QWidget):
    """Arbre Heure | Opération | Durée, mis à jour en direct."""

    def __init__(self, tr, parent=None):
        super().__init__(parent)
        self._tr = tr
        self._running = []      # [(item, t0)] chronos en cours
        self._step = None       # (item, t0) étape du dialogue en cours
        self._op = None         # (item, t0) opération « ▶ » en cours
        self._group = None      # groupe « ┌─ » ouvert
        self._t_start = None
        self._t_end = None
        self._final = False
        self._warnings = 0

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)

        self.tree = QTreeWidget()
        self.tree.setColumnCount(3)
        self.tree.setUniformRowHeights(True)
        self.tree.setAlternatingRowColors(True)
        self.tree.setMinimumHeight(150)
        self.tree.setStyleSheet(
            "QTreeWidget{border:1px solid #dde1e7;border-radius:6px;font-size:9pt}"
        )
        hdr = self.tree.header()
        hdr.setStretchLastSection(False)
        hdr.setSectionResizeMode(COL_OP, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(COL_DUR, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(COL_TIME, QHeaderView.ResizeMode.ResizeToContents)
        lay.addWidget(self.tree, 1)

        row = QHBoxLayout()
        self.lbl_total = QLabel()
        self.lbl_total.setStyleSheet("font-size:9pt;font-weight:bold;color:#2c3e50")
        row.addWidget(self.lbl_total)
        row.addStretch()
        self.btn_copy = QPushButton()
        self.btn_copy.setFixedHeight(24)
        self.btn_copy.clicked.connect(self.copy_to_clipboard)
        row.addWidget(self.btn_copy)
        lay.addLayout(row)

        self._timer = QTimer(self)
        self._timer.setInterval(250)
        self._timer.timeout.connect(self._tick)

        self.reset()
        self.retranslate()

    # ------------------------------------------------------------ API
    def retranslate(self):
        labels = {COL_OP: 'wl_col_op', COL_DUR: 'wl_col_dur', COL_TIME: 'wl_col_time'}
        self.tree.setHeaderLabels([self._tr(labels[c]) for c in sorted(labels)])
        self.btn_copy.setText(self._tr('wl_copy'))
        self._tick()

    def reset(self):
        """Vide le journal."""
        self._timer.stop()
        self.tree.clear()
        self._running = []
        self._step = self._op = self._group = None
        self._t_start = None
        self._t_end = None
        self._final = False
        self._warnings = 0
        self.btn_copy.setEnabled(False)
        self.lbl_total.setText(self._tr('wl_empty'))

    def start(self):
        """Début d'une génération : journal vidé, chrono global lancé."""
        self.reset()
        self._t_start = time.perf_counter()
        self.btn_copy.setEnabled(True)
        self._timer.start()
        self._tick()

    def is_running(self):
        """True tant qu'une génération est en cours (chrono actif)."""
        return self._timer.isActive()

    def start_step(self, label, detail=None):
        """Nouvelle étape du dialogue : clôt la précédente."""
        self._close_op()
        self._close_step()
        self._group = None
        item = self._new_item(None, self._clean(label), status=_RUNNING, bold=True)
        if detail:
            self._new_item(item, f"📄 {detail}", color=_C_INFO)
        self.tree.collapseAll()
        item.setExpanded(True)
        self._step = (item, time.perf_counter())
        self._running.append(self._step)
        self._scroll(item)

    def log(self, msg):
        """Range un message de log dans l'étape / l'opération en cours."""
        text = (msg or '').strip()
        if not text or set(text) <= set('═─ '):
            return
        if text.startswith('┌'):
            self._group = self._new_item(self._parent(), self._clean(text.strip('┌─ ')),
                                         color=_C_INFO)
            return
        if text.startswith('└'):
            self._group = None
            return
        if text.startswith('│'):
            self._new_item(self._group or self._parent(), text.lstrip('│ '), color=_C_INFO)
            return
        self._group = None
        if text.startswith('▶'):
            self._close_op()
            parent = self._step[0] if self._step else None
            item = self._new_item(parent, self._clean(text[1:]), status=_RUNNING)
            self._op = (item, time.perf_counter())
            self._running.append(self._op)
            self._scroll(item)
        elif text.startswith('✓'):
            body = text[1:].strip()
            extra = body.split(' — ', 1)[1] if ' — ' in body else ''
            if self._op:
                item = self._op[0]
                if extra:
                    base = item.data(COL_OP, Qt.ItemDataRole.UserRole) or ''
                    item.setData(COL_OP, Qt.ItemDataRole.UserRole, f"{base}  ·  {extra}")
                self._close_op()
            else:
                self._new_item(self._parent(), body, status=_OK, color=_C_OK)
        elif text.startswith('⚠'):
            self._warnings += 1
            item = self._new_item(self._parent(), text.lstrip('⚠ '), status=_WARN,
                                  color=_C_WARN)
            self._mark_warn(item.parent())
            self._scroll(item)
        else:
            m = _RE_LOT.match(text)
            if m:
                label = m.group(1) + (f"  ·  {m.group(3)}" if m.group(3) else '')
                item = self._new_item(self._parent(), label, color=_C_INFO)
                item.setText(COL_DUR, m.group(2))
            else:
                item = self._new_item(self._parent(), text.lstrip('↳ '), color=_C_INFO)
            self._scroll(item)

    def finish(self, status='ok', message=None):
        """Fin de génération : status 'ok', 'cancelled' ou 'error'."""
        if status == 'ok':
            sym, col = _OK, _C_OK
        else:
            sym, col = _ERR, (_C_WARN if status == 'cancelled' else _C_ERR)
        for item, _t0 in list(self._running):
            self._stop(item, sym, col)
        self._running = []
        self._step = self._op = self._group = None
        if message:
            message = message.strip().rstrip('✔✘✓✗').strip()   # « Terminé ✔ » → pas de double symbole
            self._scroll(self._new_item(None, message, status=sym, color=col, bold=True))
        self._timer.stop()
        self._final = True
        self._tick()

    def as_text(self):
        """Journal complet en texte indenté (pour le presse-papiers)."""
        lines = []

        def walk(item, depth):
            dur = item.text(COL_DUR)
            lines.append(f"{item.text(COL_TIME):8}  {'  ' * depth}{item.text(COL_OP)}"
                         + (f"  [{dur}]" if dur else ''))   # format log : heure en tête
            for i in range(item.childCount()):
                walk(item.child(i), depth + 1)

        for i in range(self.tree.topLevelItemCount()):
            walk(self.tree.topLevelItem(i), 0)
        lines.append(self.lbl_total.text())
        return '\n'.join(lines)

    def copy_to_clipboard(self):
        QApplication.clipboard().setText(self.as_text())

    # ------------------------------------------------------------ interne
    @staticmethod
    def _clean(label):
        return label.strip().rstrip('…').strip()

    def _parent(self):
        if self._op:
            return self._op[0]
        return self._step[0] if self._step else None

    def _new_item(self, parent, text, status=None, color=None, bold=False):
        item = QTreeWidgetItem()
        item.setText(COL_TIME, time.strftime('%H:%M:%S'))
        item.setText(COL_OP, f"{status}  {text}" if status else text)
        item.setData(COL_OP, Qt.ItemDataRole.UserRole, text)
        item.setForeground(COL_TIME, QBrush(_C_INFO))
        if color is not None:
            item.setForeground(COL_OP, QBrush(color))
        elif status == _RUNNING:
            item.setForeground(COL_OP, QBrush(_C_RUNNING))
        if bold:
            f = QFont(item.font(COL_OP))
            f.setBold(True)
            item.setFont(COL_OP, f)
            item.setFont(COL_DUR, f)
        item.setTextAlignment(COL_DUR, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        if parent is None:
            self.tree.addTopLevelItem(item)
        else:
            parent.addChild(item)
        return item

    def _stop(self, item, sym, color):
        """Fige le chrono d'une ligne et pose son symbole final."""
        if sym == _OK and item.data(COL_DUR, Qt.ItemDataRole.UserRole) == 'warn':
            sym, color = _WARN, _C_WARN
        base = item.data(COL_OP, Qt.ItemDataRole.UserRole) or ''
        item.setText(COL_OP, f"{sym}  {base}")
        item.setForeground(COL_OP, QBrush(color))
        for it, t0 in self._running:
            if it is item:
                item.setText(COL_DUR, fmt_dur(time.perf_counter() - t0))
        self._running = [r for r in self._running if r[0] is not item]

    @staticmethod
    def _mark_warn(item):
        """Propage l'avertissement aux lignes parentes (symbole ⚠ à la clôture)."""
        while item is not None:
            item.setData(COL_DUR, Qt.ItemDataRole.UserRole, 'warn')
            item = item.parent()

    def _close_op(self):
        if self._op:
            self._stop(self._op[0], _OK, _C_OK)
            self._op = None

    def _close_step(self):
        if self._step:
            self._stop(self._step[0], _OK, _C_OK)
            self._step = None

    def _scroll(self, item):
        self.tree.scrollToItem(item)

    def _tick(self):
        now = time.perf_counter()
        for item, t0 in self._running:
            item.setText(COL_DUR, fmt_dur(now - t0))
        if self._t_start is None:
            self.lbl_total.setText(self._tr('wl_empty'))
            return
        key = 'wl_total_done' if self._final else 'wl_total'
        txt = self._tr(key).format(t=fmt_dur(now - self._t_start) if not self._final
                                   else self._total_final())
        if self._warnings:
            txt += "  ·  " + self._tr('wl_warnings').format(n=self._warnings)
        self.lbl_total.setText(txt)

    def _total_final(self):
        if self._t_end is None:
            self._t_end = time.perf_counter()
        return fmt_dur(self._t_end - self._t_start)
