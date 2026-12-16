STYLE = """
QMainWindow, QWidget#workspace { background: #ffffff; color: #17283e; }
QWidget#header { background: #ffffff; border-bottom: 1px solid #dfe7ef; }
QWidget#access { background: #f0f4f9; }
QFrame#accessCard { background: #ffffff; border: 1px solid #dfe7ef; border-radius: 12px; }
QLabel#accessMessage { color: #355476; }
QWidget#sidebar { background: #f0f4f9; border-right: 1px solid #dfe7ef; }
QWidget#listPanel { background: #f9fbfd; border-right: 1px solid #dfe7ef; }
QWidget#footer { background: #f9fbfd; border-top: 1px solid #dfe7ef; }
QLabel { color: #17283e; }
QLabel#brand { font-size: 24px; font-weight: 700; }
QLabel#panelTitle { font-size: 22px; font-weight: 700; }
QLabel#fieldLabel { font-weight: 600; }
QLabel#muted, QLabel#status { color: #485e75; }
QLabel#notice { color: #315b91; background: #edf4fe; border-radius: 6px; padding: 6px 10px; }
QLabel#emptyTitle { font-size: 22px; font-weight: 600; }

QLineEdit, QPlainTextEdit, QComboBox {
    background: white; color: #17283e;
    border: 1px solid #ccd8e5; border-radius: 7px; padding: 8px 10px;
    selection-background-color: #235fbd; selection-color: white;
}
QLineEdit:focus, QPlainTextEdit:focus, QComboBox:focus { border: 2px solid #2765c5; }
QLineEdit#noteTitle { font-size: 24px; font-weight: 650; }
QPlainTextEdit { padding: 12px; }
QComboBox QAbstractItemView { background: white; color: #17283e; selection-background-color: #215bb0; }

QListWidget {
    background: transparent; border: 1px solid transparent;
    outline: none; color: #273c56;
}
QListWidget:focus { border: 1px solid #2765c5; border-radius: 7px; }
QListWidget::item { border: 1px solid transparent; border-radius: 7px; padding: 7px 10px; }
QListWidget::item:hover { background: #edf3fa; }
QListWidget::item:selected {
    background: #e5effe; border-color: #c5dbfa; color: #153d72;
}
QListWidget#noteList::item { margin-bottom: 4px; background: #ffffff; border-color: #e1e9f2; }
QListWidget#noteList::item:hover { background: #f0f5fc; }
QListWidget#noteList::item:selected { background: #e5effe; border-color: #9dc0f5; color: #153d72; }
QScrollBar:vertical { width: 9px; background: #f0f4f9; border-radius: 4px; }
QScrollBar::handle:vertical { background: #a7bdd3; min-height: 26px; border-radius: 4px; }
QScrollBar::handle:vertical:hover { background: #739abc; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0px; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }

QPushButton {
    color: #244464; background: white; border: 1px solid #c8d6e5; border-radius: 7px;
    padding: 8px 14px; min-height: 20px; font-weight: 600;
}
QPushButton:hover { background: #edf4fd; }
QPushButton:focus { border: 2px solid #2765c5; }
QPushButton[primary="true"] { background: #215bb0; border-color: #215bb0; color: white; }
QPushButton[primary="true"]:hover { background: #194b99; }
QPushButton[primary="true"]:focus { border: 2px solid #83abeb; }
QPushButton:disabled, QPushButton[primary="true"]:disabled {
    background: #edf2f7; border-color: #dce5ef; color: #4f657c;
}
"""
