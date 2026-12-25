"""Two desktop palettes. Theme changes restyle existing widgets in place."""
from pathlib import Path

from PySide6.QtGui import QPalette, QColor
from PySide6.QtWidgets import QApplication, QPushButton
from PySide6.QtCore import Qt

# Names, not literal colors, travel with labels and table items.
INK, MUTED, PRIMARY, BG, LINE = "ink", "sub", "accent", "window", "line"
LIGHT = dict(
    window="#f0f2f5", titlebar="#f1f2f4", toolbar="#ffffff", tab="#e9f1fc",
    side="#f9fafc", section="#eaf0f6", strip="#f1f3f6", canvas="#cfd5dc",
    field="#ffffff", drop="#ffffff", dropRule="#9caec1", border="#c7cdd5",
    line="#d7dce3", outline="#8995a7", scroll="#9faab8", ink="#1c232e",
    sub="#475466", hint="#606e80", disabled="#788292", inactive="#e7ebf0",
    accent="#1462c6", pick="#dcecff", selected="#104e9c", primary="#1765cc",
    playback="#007458", playbackBg="#d5f4e8",
    notice="#874500", noticeBg="#fff5dd", noticeLine="#efd7a5",
    on="#ffffff", hover="#1155ae", secondary="#ffffff", danger="#af3530",
    key="#2471d4", keyFrame="#e4e8ed", keyLine="#737c89", keyInk="#475466",
    video="#222831", marker="#0757b8")
DARK = dict(
    window="#25262a", titlebar="#1d1e21", toolbar="#35363b", tab="#292a2e",
    side="#303136", section="#393b41", strip="#292a2e", canvas="#1d1e21",
    field="#202125", drop="#303136", dropRule="#707681", border="#18191c",
    line="#494b51", outline="#69717d", scroll="#666a73", ink="#f6f7fa",
    sub="#c0c3ca", hint="#a6a9b3", disabled="#9298a2", inactive="#3c3e45",
    accent="#81bcff", pick="#354e6c", selected="#a6d0ff", primary="#80baff",
    playback="#73ebc3", playbackBg="#12463d",
    notice="#ffd28b", noticeBg="#403526", noticeLine="#665335",
    on="#11273d", hover="#a2ceff", secondary="#414348", danger="#ff9c8e",
    key="#2373d9", keyFrame="#25262a", keyLine="#555961", keyInk="#475466",
    video="#17181c", marker="#0757b8")
THEMES = {"light": LIGHT, "dark": DARK}
colors = LIGHT.copy()


def tone(widget, name):
    widget.setProperty("tone", name)
    widget.style().unpolish(widget)
    widget.style().polish(widget)
    widget.update()


def set_symbol(button, name):
    from .art import icon
    button.setProperty("symbol", name)
    kind = button.objectName()
    normal = {"primary":"on","nav":"sub","follow":"playback"}.get(kind,"ink")
    button.setIcon(icon(name, colors[normal], checked=colors["accent"]))


def apply_theme(name):
    app = QApplication.instance()
    name = name if name in THEMES else "light"
    colors.update(THEMES[name])
    app.setProperty("shipuTheme", name)
    pal = QPalette()
    for role, token in {
            "Window":"window", "Base":"field", "AlternateBase":"side", "Button":"secondary",
            "Text":"ink", "WindowText":"ink", "ButtonText":"ink", "PlaceholderText":"hint",
            "Highlight":"pick", "HighlightedText":"selected", "Link":"accent",
            "Light":"line", "Mid":"outline", "Dark":"border",
            "ToolTipBase":"toolbar", "ToolTipText":"ink"}.items():
        pal.setColor(getattr(QPalette.ColorRole, role), QColor(colors[token]))
    for role in (QPalette.Text, QPalette.WindowText, QPalette.ButtonText):
        pal.setColor(QPalette.Disabled, role, QColor(colors["disabled"]))
    if app.platformName()=='windows' and hasattr(app.styleHints(),'setColorScheme'):
        app.styleHints().setColorScheme(Qt.ColorScheme.Dark if name=='dark' else Qt.ColorScheme.Light)
    app.setPalette(pal)
    arrow = Path(__file__).with_name("chevron-dark.svg" if name == "dark" else "chevron.svg")
    qss = STYLE.replace("@arrow", arrow.as_posix())
    qss = qss.replace("@up", arrow.with_name(arrow.name.replace('chevron','up')).as_posix())
    qss = qss.replace("@check", arrow.with_name(arrow.name.replace('chevron','check')).as_posix())
    for token, value in colors.items():
        qss = qss.replace("@" + token + ";", value + ";")
    app.setStyleSheet(qss)
    for w in app.allWidgets():
        if isinstance(w, QPushButton) and w.property("symbol"):
            set_symbol(w, w.property("symbol"))
        w.update()


STYLE = """
QWidget {color:@ink;}
QMainWindow,QDialog,QWidget#surface,QStatusBar {background:@window;}
QToolTip {color:@ink;background:@toolbar;padding:5px 8px;border:1px solid @outline;}
QLabel,QCheckBox {background:transparent;}
QLabel[tone="sub"] {color:@sub;}
QLabel[tone="accent"] {color:@accent;}
QLabel[tone="danger"] {color:@danger;}
QLabel[tone="notice"] {color:@notice;}
QFrame#completion {background:@noticeBg;border:0;border-bottom:1px solid @noticeLine;}
QLabel[tone="hint"] {color:@hint;}
QLabel#video {background:@video;color:#f6f7fa;}
QLabel#paper {background:white;}
QFrame#top {background:@toolbar;border:0;border-bottom:1px solid @border;}
QFrame#title {background:@titlebar;border:0;border-bottom:1px solid @border;}
QFrame#rail {background:@side;border:0;border-right:1px solid @border;}
QFrame#side,QWidget#side {background:@side;border:0;}
QFrame#tools {background:@side;border:0;border-bottom:1px solid @border;}
QFrame#section {background:@section;border:0;border-top:1px solid @border;}
QFrame#strip {background:@strip;border:0;border-top:1px solid @border;}
QFrame#keyFrame {background:@keyFrame;border:0;}
QFrame#card {background:@drop;border:1px solid @border;border-radius:5px;}
QFrame#soft {background:@section;border:0;border-radius:4px;}
QFrame#divider {background:@line;border:0;}
QFrame#drop {background:@drop;border:1px dashed @dropRule;border-radius:6px;}
QFrame#drop[drag="true"] {background:@pick;border:2px dashed @accent;}
QFrame#bar {background:@toolbar;border:0;border-radius:4px;}
QMenuBar {background:transparent;padding:0;}
QMenuBar::item {background:transparent;padding:5px 13px;}
QMenuBar::item:selected,QMenuBar::item:pressed {background:@pick;color:@selected;}
QMenu {background:@toolbar;border:1px solid @border;padding:4px;}
QMenu::item {padding:7px 24px 7px 25px;}
QMenu::item:selected {background:@pick;color:@selected;}
QMenu::item:disabled {color:@disabled;}
QMenu::separator {height:1px;background:@line;margin:3px 6px;}
QPushButton {background:@secondary;color:@ink;border:1px solid @outline;border-radius:4px;
 padding:6px 12px;font-weight:500;}
QPushButton:hover {background:@section;border-color:@accent;}
QPushButton:pressed,QPushButton:checked {background:@pick;color:@selected;border-color:@accent;}
QPushButton:focus,QComboBox:focus,QLineEdit:focus,QSpinBox:focus {border-color:@accent;}
QPushButton#primary {background:@primary;color:@on;border-color:@primary;font-weight:bold;}
QPushButton#primary:hover,QPushButton#primary:pressed {background:@hover;border-color:@hover;}
QPushButton#primary:focus {border-color:@ink;}
QPushButton#plain,QPushButton#tool {background:transparent;border:1px solid transparent;padding:5px 7px;}
QPushButton#tool {padding:4px 6px;}
QPushButton#plain:hover,QPushButton#tool:hover {background:@section;}
QPushButton#plain:checked,QPushButton#tool:checked {color:@accent;background:@pick;}
QPushButton#muted {background:@pick;color:@selected;border-color:transparent;}
QPushButton#muted:hover {border-color:@accent;}
QPushButton#follow {
 background:@playbackBg;color:@playback;border-color:transparent;padding:2px 10px;font-weight:bold;}
QPushButton#follow:hover,QPushButton#follow:focus {border-color:@playback;}
QPushButton#danger {color:@danger;}
QPushButton#danger:hover {border-color:@danger;}
QPushButton#nav {background:transparent;text-align:left;padding:8px 13px;color:@sub;border:0;
 border-left:3px solid transparent;border-radius:4px;font-size:15px;}
QPushButton#nav:hover {background:@section;}
QPushButton#nav:checked {background:@pick;color:@selected;border-left-color:@accent;font-weight:bold;}
QPushButton#tab,QPushButton#paneTab {background:transparent;border:none;border-radius:0;
 padding:3px 12px 0 12px;border-bottom:3px solid transparent;font-size:16px;font-weight:500;}
QPushButton#paneTab {font-size:14px;padding:3px 7px 0 7px;color:@sub;}
QPushButton#tab:checked {background:@tab;color:@selected;font-weight:bold;border-bottom-color:@accent;}
QPushButton#paneTab:checked {color:@selected;font-weight:bold;border-bottom-color:@accent;}
QPushButton#tab:hover,QPushButton#paneTab:hover {background:@section;}
QPushButton#finger {padding:5px 1px;font-size:16px;}
QPushButton#pitch {padding:5px 1px;font-size:13px;}
QPushButton#editAction {padding:6px 7px;font-size:13px;}
QPushButton#finger:checked {background:@pick;color:@selected;border:2px solid @accent;font-weight:bold;}
QPushButton#nav:focus,QPushButton#plain:focus,QPushButton#tool:focus,
QPushButton#tab:focus,QPushButton#paneTab:focus {color:@accent;}
QPushButton:disabled,QPushButton#primary:disabled,QPushButton#muted:disabled {
 color:@disabled;background:@inactive;border-color:transparent;}
QPushButton#plain:disabled,QPushButton#tool:disabled,QPushButton#tab:disabled {
 color:@disabled;background:transparent;border-color:transparent;}
QLineEdit,QComboBox,QSpinBox,QDoubleSpinBox {background:@field;color:@ink;
 border:1px solid @outline;border-radius:4px;padding:6px 9px;
 selection-background-color:@primary;selection-color:@on;}
QLineEdit:disabled,QComboBox:disabled,QSpinBox:disabled {color:@disabled;background:@inactive;}
QLineEdit#link {font-size:14px;padding:6px 10px;}
QFrame#drop QPushButton {font-size:15px;}
QFrame#drop QPushButton#primary {font-size:16px;}
QComboBox {padding:5px 8px;}
QComboBox::drop-down {width:24px;border:none;background:transparent;}
QComboBox::down-arrow {image:url("@arrow");width:14px;height:14px;}
QComboBox QAbstractItemView {border:1px solid @outline;background:@toolbar;outline:none;
 selection-background-color:@pick;selection-color:@selected;padding:4px;}
QComboBox QAbstractItemView::item {padding:5px;min-height:21px;}
QCheckBox {spacing:8px;}
QTableWidget::indicator,QCheckBox::indicator {width:16px;height:16px;border:1px solid @outline;background:@field;border-radius:3px;}
QTableWidget::indicator:checked,QCheckBox::indicator:checked {background:@primary;image:url("@check");border-color:@primary;}
QTableWidget::indicator:hover,QCheckBox::indicator:hover {border-color:@accent;}
QCheckBox::indicator:disabled {background:@inactive;border-color:@line;}
QSpinBox::up-button,QSpinBox::down-button,QDoubleSpinBox::up-button,QDoubleSpinBox::down-button {
 width:20px;border:0;background:transparent;}
QSpinBox::up-arrow,QDoubleSpinBox::up-arrow {image:url("@up");height:14px;width:14px;}
QSpinBox::down-arrow,QDoubleSpinBox::down-arrow {image:url("@arrow");height:14px;width:14px;}
QProgressBar {background:@section;border-radius:3px;border:none;max-height:7px;}
QProgressBar::chunk {background:@primary;border-radius:3px;}
QTextEdit,QPlainTextEdit {background:@field;border:1px solid @line;border-radius:4px;padding:8px;font-size:13px;}
QScrollArea {background:transparent;border:none;}
QScrollArea#viewer,QWidget#canvas {background:@canvas;border:0;}
QScrollBar:vertical {background:transparent;width:9px;margin:2px;}
QScrollBar::handle:vertical {background:@scroll;min-height:32px;border-radius:2px;}
QScrollBar::handle:vertical:hover,QScrollBar::handle:horizontal:hover {background:@outline;}
QScrollBar::add-line:vertical,QScrollBar::sub-line:vertical {height:0;}
QScrollBar:horizontal {background:transparent;height:9px;margin:2px;}
QScrollBar::handle:horizontal {background:@scroll;min-width:32px;border-radius:2px;}
QScrollBar::add-line:horizontal,QScrollBar::sub-line:horizontal {width:0;}
QTableView,QListWidget {background:@drop;border:0;outline:none;
 alternate-background-color:@side;selection-color:@selected;selection-background-color:@pick;}
QTableView#notes,QListWidget#thumbs {background:@side;}
QTableView::item {border:none;border-bottom:1px solid @line;padding:0 5px;}
QTableView::item:hover {background:@section;}
QTableView::item:selected {background:@pick;color:@selected;}
QTableView#notes::item:selected {font-weight:bold;}
QTableCornerButton::section,QHeaderView::section {background:@side;border:none;border-bottom:1px solid @line;
 padding:8px 5px;color:@sub;font-size:13px;font-weight:500;}
QSplitter::handle {background:@border;}
QSplitter::handle:hover {background:@accent;}
QGroupBox {border:1px solid @line;border-radius:4px;margin-top:11px;padding-top:11px;}
QGroupBox::title {subcontrol-origin:margin;left:12px;}
"""
