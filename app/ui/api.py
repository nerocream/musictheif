"""User-selected OpenAI Responses endpoints. No credentials in logs, exports or argv."""
from urllib.parse import urlsplit
from PySide6.QtCore import Signal,Qt
from PySide6.QtWidgets import (QWidget,QCheckBox,QComboBox,QSpinBox,QLineEdit,QDialog,
    QVBoxLayout,QHBoxLayout,QFormLayout,QSizePolicy,QCompleter,QApplication)
from .common import (PRODUCT,box,label,button,combo,card,header,row,divider,textline,question,
                     scroll,warning,run_async,INK,MUTED,PRIMARY,tone)
from responses import Settings,read_settings,save_settings,Client,APIError
import credentials

OFFICIAL='https://api.openai.com/v1/responses'

def configuration():
    try:
        return read_settings()
    except APIError:
        return Settings(enabled=False)

def readiness():
    cfg=configuration()
    if not cfg.enabled:
        return '云端已关闭'
    if not cfg.endpoint:
        return '云端待配置'
    if cfg.auth!='none':
        try:
            if not credentials.has_key(cfg.endpoint):
                return '云端待配置'
        except OSError:
            return '凭据不可用'
    if not cfg.model and urlsplit(cfg.endpoint).hostname=='api.openai.com':
        return '请选择模型'
    return '云端按需调用' if cfg.frequency=='auto' else '已启用云端'

class ApiPage(QWidget):
    saved=Signal()
    def __init__(self):
        super().__init__()
        self.worker=None
        root=box(QVBoxLayout,self,(26,22,26,20),14)
        self.enabled=QCheckBox('启用云端辅助')
        root.addLayout(header('云端设置','OpenAI Responses 协议。关闭后仍可在本机扒谱。',self.enabled))
        panel,body=card(21,12)
        root.addWidget(panel)
        self.endpoint=textline('输入服务地址，或点右侧填写 OpenAI 官方地址')
        self.key=textline('输入 API 密钥，仅保存到 Windows 凭据管理器')
        self.key.setEchoMode(QLineEdit.Password)
        self.key.setClearButtonEnabled(False)
        self.key.setMaxLength(1280)
        self.auth=combo([('Bearer 密钥','bearer'),('api-key 请求头','api-key'),('无需密钥','none')])
        self.auth.setMinimumWidth(146)
        self.models=QComboBox()
        self.models.setEditable(True)
        self.models.setInsertPolicy(QComboBox.NoInsert)
        self.models.setSizePolicy(QSizePolicy.Ignored,QSizePolicy.Fixed)
        self.models.setMaxVisibleItems(10)
        self.models.lineEdit().setPlaceholderText('从列表选择可识图的模型，或输入模型标识')
        self.get_models=button('获取模型列表',self.fetch,'muted','refresh')
        self.freq=combo([('有疑点时自动调用','auto'),('每个机位都检查','scene')])
        self.limit=QSpinBox()
        self.limit.setRange(1,100)
        self.limit.setSuffix(' 次 / 任务')
        self.timeout=QSpinBox()
        self.timeout.setRange(3,180)
        self.timeout.setSuffix(' 秒')
        self.clear=button('删除已存密钥',self.remove_key,'plain')
        self.save=button('保存设置',self.commit,'primary','check')
        self.test=button('测试识图',self.check,'','piano')
        self.status=label('',13,PRIMARY,wrap=True)
        self.status.setMinimumHeight(38)
        self.status.setTextFormat(Qt.PlainText)
        self.status.setAccessibleName('连接状态')
        def field(name,layout):
            caption=label(name,14,INK,True)
            caption.setFixedWidth(79)
            body.addLayout(row(caption,layout))
        field('接口地址',row((self.endpoint,1),button('官方地址',lambda:self.endpoint.setText(OFFICIAL),'plain')))
        field('密钥',row((self.key,1),self.clear))
        field('模型',row((self.models,1),self.get_models))
        field('调用时机',row((self.freq,1)))
        self.advanced=QWidget()
        more=box(QVBoxLayout,self.advanced,gap=12)
        more.addLayout(row(label('鉴权方式',14,INK,True),self.auth,None,
                           label('请求上限',13,MUTED),self.limit,label('超时',13,MUTED),self.timeout))
        self.advanced.setVisible(False)
        self.expand=button('高级设置',self.toggle_options,'plain','down')
        body.addLayout(row(self.expand,None))
        body.addWidget(self.advanced)
        body.addWidget(divider())
        body.addLayout(row((self.status,1),self.test,self.save))
        root.addWidget(label('视频辅助发送局部灰度图，测试识图使用圆点图。乐谱片段须在导入选项单独开启。调用可能计费。',13,MUTED,wrap=True))
        root.addStretch()
        self.cfg=configuration()
        self.enabled.setChecked(self.cfg.enabled)
        self.endpoint.setText(self.cfg.endpoint)
        self.auth.setCurrentIndex(max(0,self.auth.findData(self.cfg.auth)))
        self.models.setEditText(self.cfg.model)
        self.freq.setCurrentIndex(max(0,self.freq.findData(self.cfg.frequency)))
        self.limit.setValue(self.cfg.request_limit)
        self.timeout.setValue(self.cfg.timeout)
        self.auth.currentIndexChanged.connect(self.changed_auth)
        self.endpoint.textChanged.connect(self.changed_endpoint)
        self.changed_auth()
        if self.cfg.auth!='bearer':self.toggle_options()
        self.explain()

    def toggle_options(self):
        opened=self.advanced.isHidden()
        self.advanced.setVisible(opened)
        self.expand.setText('  收起设置' if opened else '  高级设置')

    def explain(self):
        try:
            key=bool(self.cfg.endpoint and self.cfg.auth!='none' and credentials.has_key(self.cfg.endpoint))
        except OSError:
            key=False
        self.key.setPlaceholderText('已保存，留空继续使用' if key else '填入密钥，保存后由 Windows 保管')
        self.clear.setVisible(key)
        self.clear.setEnabled(key)
        self.notice('勾选「启用云端辅助」并保存后，新任务才会调用已配置的接口。'
                    if not self.cfg.enabled else readiness() if self.cfg.model
                    else '填入密钥后，点击「获取模型列表」。')

    def changed_endpoint(self):
        self.models.clear()
        self.models.setCurrentIndex(-1)
        self.models.setEditText('')
        self.key.clear()
        self.key.setPlaceholderText('切换地址后仅使用对应的密钥')
        self.clear.setVisible(False)
        self.clear.setEnabled(False)
        self.notice('接口地址已更改。请检查目标地址并重新选择模型。')

    def changed_auth(self):
        self.key.setEnabled(self.auth.currentData()!='none')
        if not self.key.isEnabled():
            self.key.clear()

    def notice(self,msg,error=False):
        tone(self.status,'danger' if error else PRIMARY)
        self.status.setText(msg)

    def read(self):
        item=Settings(endpoint=self.endpoint.text(),model=self.models.currentText(),enabled=self.enabled.isChecked(),
                      auth=self.auth.currentData(),frequency=self.freq.currentData(),
                      request_limit=self.limit.value(),timeout=self.timeout.value()).validate()
        return item,self.key.text().strip()

    def save_values(self):
        item,key=self.read()
        if item.enabled and not item.endpoint:
            raise APIError('请填写接口地址，或取消启用云端辅助。')
        self.cfg=save_settings(item,key)
        self.key.clear()
        self.explain()
        self.saved.emit()
        return self.cfg

    def commit(self):
        try:
            self.save_values()
            self.notice('已保存到本机。'+readiness()+'，下一次任务生效。')
        except (ValueError,OSError) as ex:
            self.notice(str(ex),True)

    def remove_key(self):
        if not self.cfg.endpoint or not question(self,'删除密钥','仅删除 Windows 中为此接口保存的密钥。不会影响乐谱和已完成的任务。'):
            return
        try:
            credentials.forget_key(self.cfg.endpoint)
            self.key.clear()
            self.explain()
            self.saved.emit()
        except OSError as ex:
            self.notice(str(ex),True)

    def busy(self,yes):
        for item in (self.endpoint,self.key,self.auth,self.get_models,self.models,self.test,self.save):
            item.setEnabled(not yes)
        if not yes:self.changed_auth()

    def begin(self,testing):
        if self.worker:return
        try:
            cfg,key=self.read()
            client=Client(cfg,key)
        except (ValueError,OSError) as ex:
            self.notice(str(ex),True)
            return
        self.busy(True)
        self.notice('正在请求接口，请稍候…')
        self.testing=testing
        self.worker=run_async(client.check if testing else client.models,self.done)

    def done(self,res,err):
        self.worker=None
        self.busy(False)
        if err:
            self.notice(str(err) if isinstance(err,APIError) else '连接失败，请检查接口及网络。',True)
        elif self.testing:
            usage=f" · {res['total_tokens']} tokens" if res.get('total_tokens') else ''
            self.notice('测试图识别正确'+usage+'。请保存设置以供新任务使用。')
        else:
            old=self.models.currentText()
            self.models.clear()
            self.models.addItems(res)
            self.models.setCurrentIndex(-1)
            self.models.setEditText(old)
            self.models.completer().setFilterMode(Qt.MatchContains)
            self.models.completer().setCompletionMode(QCompleter.PopupCompletion)
            self.notice(f'已从该接口读取 {len(res)} 个标识。点击下拉列表或输入关键词筛选。')
            self.models.setFocus()

    def fetch(self): self.begin(False)
    def check(self): self.begin(True)


class ApiWindow(QDialog):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(PRODUCT+'  ·  云端 API 设置')
        self.resize(830,min(680,QApplication.primaryScreen().availableGeometry().height()-65))
        self.page=ApiPage()
        self.page.saved.connect(self.on_saved)
        lay=box(QVBoxLayout,self,0,0)
        lay.addWidget(scroll(self.page))

    def on_saved(self):
        if readiness() in ('云端按需调用','已启用云端','云端已关闭'):
            self.accept()
