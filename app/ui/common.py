"""Shared controls for the desktop application."""
from pathlib import Path
import json
import os
import traceback
import sys
from PySide6.QtCore import Qt,QSize,Signal,QObject,QRunnable,QThreadPool,QTimer,QEvent
from PySide6.QtWidgets import (QWidget,QLabel,QFrame,QPushButton,QComboBox,QDialog,
    QHBoxLayout,QVBoxLayout,QScrollArea,QSizePolicy,QMessageBox,QApplication,QSpinBox)
from PySide6.QtGui import QFont,QFontDatabase,QColor
from .art import icon
from engine import DATA,ROOT

from .theme import INK, MUTED, PRIMARY, BG, LINE, colors, tone, set_symbol, apply_theme
from product import PRODUCT,VERSION,APP_ID


def setup_app():
    app=QApplication.instance() or QApplication(sys.argv[:1])
    if app.platformName()=='offscreen':
        for name in ('msyh.ttc','msyhbd.ttc','segoeui.ttf','seguisym.ttf'):
            QFontDatabase.addApplicationFont(str(Path(os.environ.get('SystemRoot','C:/Windows'))/'Fonts'/name))
    app.setStyle('Fusion')
    app.setApplicationName(PRODUCT)
    app.setApplicationVersion(VERSION)
    app.setApplicationDisplayName(PRODUCT+' · 钢琴扒谱')
    app.setOrganizationName(APP_ID)
    app.setWindowIcon(icon('logo'))
    font=QFont('Microsoft YaHei UI')
    font.setFamilies(['Microsoft YaHei UI','Segoe UI Symbol'])
    font.setPixelSize(14)
    app.setFont(font)
    pref=load_json(DATA/'preferences/desktop.json',{})
    apply_theme('dark' if isinstance(pref,dict) and pref.get('theme')=='dark' else 'light')
    return app

class PositionSpin(QSpinBox):
    """Leave document shortcuts to the main window when entering a page or bar."""
    def sync_position(self,value):
        # A playback update can arrive between two digits of a page/bar number.
        if self.value()==value or (self.hasFocus() and self.lineEdit().isModified()):return
        previous=self.blockSignals(True)
        try:self.setValue(value)
        finally:self.blockSignals(previous)

    def event(self,event):
        if event.type()==QEvent.ShortcutOverride:
            if event.key() in (Qt.Key_Return,Qt.Key_Enter):
                # Commit this number without accepting a fingering suggestion.
                event.accept()
                return True
            if event.modifiers()==Qt.NoModifier and event.key() in (Qt.Key_P,Qt.Key_Space):
                event.ignore()
                return True
        return super().event(event)

def label(text='',size=14,color=INK,bold=False,wrap=False):
    w=QLabel(str(text))
    w.setTextFormat(Qt.PlainText)
    w.setProperty('tone',color)
    font=w.font()
    font.setPixelSize(size)
    font.setBold(bold)
    w.setFont(font)
    w.setWordWrap(wrap)
    if wrap:
        w.setMinimumWidth(10)
        w.setSizePolicy(QSizePolicy.Ignored,QSizePolicy.Preferred)
    return w

def textline(text,tip=''):
    from PySide6.QtWidgets import QLineEdit
    e=QLineEdit()
    e.setPlaceholderText(text)
    e.setClearButtonEnabled(True)
    if tip:e.setToolTip(tip)
    return e

def button(text,slot=None,kind='',symbol=None,tip=''):
    w=QPushButton(('  ' if symbol and text else '')+text)
    w.setObjectName(kind)
    w.setAutoDefault(False)
    w.setCursor(Qt.PointingHandCursor)
    if symbol:
        set_symbol(w, symbol)
        w.setIconSize(QSize(18,18))
    if slot:
        w.clicked.connect(lambda checked=False:slot())
    if tip:
        w.setToolTip(tip)
        w.setAccessibleName(tip)
    return w

def tool(symbol, tip, slot=None, *, check=False, text=''):
    w=button(text,slot,'tool',symbol,tip)
    w.setCheckable(check)
    w.setFixedHeight(32)
    if not text:w.setFixedWidth(34)
    return w

def vertical_rule(height=24):
    d=QFrame()
    d.setObjectName('divider')
    d.setFixedSize(1,height)
    return d

class ElidedLabel(QLabel):
    """Single-line document names should never widen a window."""
    def __init__(self, size=15, bold=True):
        super().__init__()
        self.full=''
        self.setTextFormat(Qt.PlainText)
        self.setSizePolicy(QSizePolicy.Ignored,QSizePolicy.Preferred)
        font=self.font()
        font.setPixelSize(size)
        font.setBold(bold)
        self.setFont(font)
    def setText(self, text):
        self.full=str(text)
        self.setToolTip(self.full)
        self.elide()
    def elide(self):
        super().setText(self.fontMetrics().elidedText(self.full,Qt.ElideRight,max(1,self.width())))
    def resizeEvent(self,event):
        super().resizeEvent(event)
        self.elide()

def combo(items):
    cb=QComboBox()
    for text,data in items:
        cb.addItem(text,data)
    return cb

def box(layout,parent=None,pad=0,gap=10):
    lay=layout(parent) if parent else layout()
    lay.setContentsMargins(*((pad,)*4 if isinstance(pad,int) else pad))
    lay.setSpacing(gap)
    return lay

def row(*widgets,gap=10):
    lay=box(QHBoxLayout,gap=gap)
    for w in widgets:
        if w is None:
            lay.addStretch()
        elif isinstance(w,tuple):
            lay.addWidget(*w)
        elif isinstance(w,QWidget):
            lay.addWidget(w)
        else:
            lay.addLayout(w)
    return lay

def card(pad=20,gap=12,kind='card',horizontal=False):
    w=QFrame()
    w.setObjectName(kind)
    return w,box(QHBoxLayout if horizontal else QVBoxLayout,w,pad,gap)

def divider():
    d=QFrame()
    d.setObjectName('divider')
    d.setFixedHeight(1)
    return d

def scroll(widget):
    w=QScrollArea()
    w.setWidgetResizable(True)
    w.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    w.setWidget(widget)
    w.viewport().setAutoFillBackground(False)
    widget.setObjectName('surface')
    return w

def header(title,description,*actions):
    lay=box(QVBoxLayout,gap=5)
    lay.addLayout(row(label(title,25,INK,True),None,*actions))
    if description:
        lay.addWidget(label(description,13,MUTED,wrap=True))
    return lay

def clear_layout(lay):
    while lay.count():
        item=lay.takeAt(0)
        if item.widget():
            w=item.widget()
            w.hide()
            w.deleteLater()
        elif item.layout():
            clear_layout(item.layout())

def question(parent,title,details):
    dlg=QMessageBox(QMessageBox.Question,title,details,parent=parent)
    dlg.setTextFormat(Qt.PlainText)
    ok=dlg.addButton('确定',QMessageBox.AcceptRole)
    no=dlg.addButton('取消',QMessageBox.RejectRole)
    dlg.setDefaultButton(no)
    dlg.exec()
    return dlg.clickedButton()==ok

def warning(parent,message,title='请检查'):
    dlg=QMessageBox(QMessageBox.Warning,title,'',parent=parent)
    dlg.setTextFormat(Qt.PlainText)
    dlg.setText(str(message)[:1000])
    dlg.addButton('知道了',QMessageBox.AcceptRole)
    dlg.exec()

def load_json(path,default=None):
    try:
        return json.loads(Path(path).read_text(encoding='utf-8-sig'))
    except (OSError,ValueError,RecursionError):
        return default

def open_file(path,parent):
    try:
        os.startfile(str(path))
    except OSError as exc:
        warning(parent,str(exc))

class Result(QObject):
    ready=Signal(object,object)

class Background(QRunnable):
    def __init__(self,fn,slot):
        super().__init__()
        self.fn=fn
        self.signals=Result()
        self.signals.ready.connect(slot,Qt.QueuedConnection)
    def run(self):
        try:
            result=(self.fn(),None)
        except Exception as exc:
            result=(None,exc)
        # A final preview can finish after Qt has disposed the window during exit.
        try:
            self.signals.ready.emit(*result)
        except RuntimeError:
            from shiboken6 import isValid
            if isValid(self.signals):
                raise

def run_async(fn,slot):
    worker=Background(fn,slot)
    QThreadPool.globalInstance().start(worker)
    return worker
