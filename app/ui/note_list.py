"""Virtualized list. Rebuilding the score must not create 15,000 Qt items."""
from PySide6.QtCore import QAbstractTableModel, Qt, QModelIndex, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QTableView, QHeaderView, QAbstractItemView

from .coverage import stamp
from .theme import colors
from fingering import review


def name(midi):
    return '休' if midi is None else review.pitch_name(midi)


def suggestion(row):
    if row.get('kind') in review.KINDS:
        return {'audio_only':'删音？','visual_only':'补音？','early_release':'缩短？'}[row['kind']]
    return row['hand']+str(row['finger']) if row.get('finger') else row.get('hand') or '—'


def display(value):
    return value.replace('R','右 ').replace('L','左 ')


def row_of(doc, n):
    spot = dict(xml_index=n.uid,bar=doc.contexts[n.bar].number,staff=n.staff,voice=n.voice)
    match = doc.rows_by_id.get(n.uid)
    if match:
        return dict(match,score=spot,midi=n.midi,written=n.name,original_midi=match['midi'])
    row=dict(input_id=None,midi=n.midi,written=n.name,score=spot,hand=None,finger=None,reason='',
             onset_s=doc.seconds(n),video_s=None)
    if n.uid in doc.bar_rows:
        row.update(doc.bar_rows[n.uid],original_midi=n.midi)
    return row


class Rows(QAbstractTableModel):
    def __init__(self, owner):
        super().__init__(owner)
        self.owner=owner
        self.items=[]
        self.headers=[]

    def display_rows(self, rows):
        self.beginResetModel()
        self.items=rows
        page=self.owner
        first='演奏时间' if page.model.has_video or page.model.recorded else '谱面时间'
        self.headers=[first,'小节','音名','差异' if page.diff else
                      '时值' if page.editing else '候选','指法' if page.editing else '已选']
        self.endResetModel()

    def rowCount(self,parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.items)

    def columnCount(self,parent=QModelIndex()):
        return 5

    def headerData(self,section,orientation,role=Qt.DisplayRole):
        if role==Qt.DisplayRole and orientation==Qt.Horizontal and section<len(self.headers):
            return self.headers[section]

    def data(self,index,role=Qt.DisplayRole):
        if not index.isValid() or index.row()>=len(self.items):return
        c=index.column()
        if role==Qt.TextAlignmentRole:return Qt.AlignCenter
        if role==Qt.ForegroundRole and c==4:return QColor(colors['accent'])
        if role not in (Qt.DisplayRole,Qt.ToolTipRole):return
        r=self.items[index.row()]
        if c==0:
            doc=self.owner.model
            recorded=(r.get('score') or {}).get('xml_index') in doc.recorded
            if (doc.has_video or doc.recorded) and r.get('video_s') is None and not recorded:
                return '这处没有演奏定位' if role==Qt.ToolTipRole else '—'
            if role==Qt.ToolTipRole:
                return '演奏时间' if r.get('video_s') is not None or recorded else '按乐谱速度估算'
            return stamp(r['onset_s'])
        spot=r.get('score') or {}
        if c==1:return str(spot.get('bar','—'))
        if c==2:return r.get('written') or name(r['midi'])
        doc=self.owner.model
        uid=spot.get('xml_index')
        if c==3:
            if self.owner.editing and uid in doc.notes:
                e=doc.notes[uid].elem
                val={'whole':'1','half':'1/2','quarter':'1/4','eighth':'1/8',
                     '16th':'1/16','32nd':'1/32','64th':'1/64','128th':'1/128'}.get(e.findtext('type'),'—')
                return val+'·'*len(e.findall('dot'))
            return display(suggestion(r))
        if self.owner.diff:
            return '已选' if r['id'] in doc.state['changes'] else '—'
        choice=doc.choice(uid)
        return display((doc.label(uid) or '—') if choice is None else choice or '空')


class NoteList(QTableView):
    picked=Signal(int)

    def __init__(self,owner):
        super().__init__()
        self.setObjectName('notes')
        self.setAccessibleName('音符与休止符')
        self.data_rows=Rows(owner)
        self.setModel(self.data_rows)
        self.setShowGrid(False)
        self.setWordWrap(False)
        self.verticalHeader().hide()
        self.verticalHeader().setDefaultSectionSize(38)
        self.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.setSelectionMode(QAbstractItemView.SingleSelection)
        self.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.setFocusPolicy(Qt.StrongFocus)
        h=self.horizontalHeader()
        h.setMinimumSectionSize(30)
        h.setDefaultAlignment(Qt.AlignCenter)
        h.setSectionResizeMode(QHeaderView.Fixed)
        h.setSectionResizeMode(3,QHeaderView.Stretch)
        h.setHighlightSections(False)
        self.setColumnHidden(4,True)
        self.selectionModel().currentRowChanged.connect(lambda idx,old:self.picked.emit(idx.row()))

    def currentRow(self):
        return self.currentIndex().row()

    def refresh(self,rows,index):
        bar=self.verticalScrollBar()
        pos=bar.value()
        self.blockSignals(True)
        self.data_rows.display_rows(rows)
        if 0<=index<len(rows):
            self.setCurrentIndex(self.data_rows.index(index,0))
            bar.setValue(pos)
            rect=self.visualRect(self.currentIndex())
            if not self.viewport().rect().contains(rect):
                self.scrollTo(self.currentIndex(),QAbstractItemView.PositionAtCenter)
        self.blockSignals(False)
