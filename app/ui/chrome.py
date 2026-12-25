"""Native window menus and document tabs shared by the reader and review."""
from PySide6.QtGui import QActionGroup
from PySide6.QtWidgets import QMenuBar
from .common import (QFrame, QLabel, QHBoxLayout, Qt, QMessageBox, QApplication,
                     PRODUCT, VERSION, icon, box, button, tool, set_symbol, vertical_rule, ElidedLabel)


def privacy(parent):
    QMessageBox.information(parent,'数据与隐私',
        '本机处理\n本地文件默认在电脑上识别。乐谱、任务记录、原文件位置和设置保存在本机。'
        '导入视频链接会访问 B 站，制谱结束后清理临时下载。原始文件由你保管。\n\n'
        '云端辅助\n首次安装默认关闭。配置并启用后，可能向你选择的接口发送局部灰度图。'
        '乐谱片段需要单独开启。获取模型列表和测试识图会立即联网。'
        '密钥由 Windows 凭据管理器保存，可在云端设置中删除。\n\n'
        '分享乐谱\n建议只分享选定的导出文件。标题、署名和原谱内容可能包含个人信息，分享前请检查。')


def about(parent):
    QMessageBox.about(parent, '关于'+PRODUCT, PRODUCT+'  '+VERSION+'\n\n'
                      '从演奏生成钢琴谱，检查音符与指法。\n'
                      '自动生成的乐谱和指法候选需要人工复核。\n\n'
                      '用于个人非商业研究。\n\n'
                      'Uses homr (https://github.com/liebharc/homr), licensed under AGPL-3.0\n'
                      'homr model weights by the homr contributors, https://github.com/liebharc/homr, '
                      'licensed under CC BY-SA 4.0\n'
                      '源码与许可随应用保存在 models/Homr。')


class Menus(QFrame):
    def __init__(self, win):
        super().__init__()
        self.setObjectName('title')
        self.setFixedHeight(36)
        self.win = win
        line = box(QHBoxLayout,self,(12,0,10,1),8)
        logo = QLabel()
        logo.setAccessibleName(PRODUCT)
        logo.setToolTip(PRODUCT+'  '+VERSION)
        logo.setPixmap(icon('logo').pixmap(24,24))
        line.addWidget(logo)
        self.menu = QMenuBar()
        self.menu.setNativeMenuBar(False)
        line.addWidget(self.menu)
        file = self.menu.addMenu('文件')
        file.addAction('选择文件\tCtrl+O',win.browse)
        file.addAction('导入 B 站链接\tCtrl+L',win.focus_link)
        file.addAction('配对录像',win.homepage.pair)
        file.addAction('打开旧任务',win.open_task)
        file.addSeparator()
        file.addAction('打开保存目录',win.collection.folder)
        self.remove=file.addAction('删除当前乐谱',lambda:win.remove_score(win.detail.folder))
        self.remove.setVisible(False)
        file.aboutToShow.connect(self.removal_action)
        file.addAction('退出',win.close)
        self.edit=self.menu.addMenu('编辑')
        self.edit.menuAction().setVisible(False)
        self.edit.aboutToShow.connect(self.edit_options)
        view = self.menu.addMenu('视图')
        self.choices = {}
        self.themes = QActionGroup(self)
        self.themes.setExclusive(True)
        for name,caption in [('light','浅色模式'),('dark','深色模式')]:
            action = view.addAction(caption)
            action.setCheckable(True)
            self.themes.addAction(action)
            self.choices[name] = action
            action.triggered.connect(lambda checked=False,k=name:win.set_theme(k))
        view.addSeparator()
        self.keys=view.addAction('钢琴键盘\tP',win.transport.keyboard_toggle.click)
        self.keys.setCheckable(True)
        self.piano_settings=view.addMenu('钢琴键盘与试听设置')
        self.piano_settings.aboutToShow.connect(self.fill_piano)
        self.piano_settings=self.piano_settings.menuAction()
        self.piano_separator=view.addSeparator()
        view.addAction('我的乐谱',win.home)
        view.addAction('任务队列',lambda:win.show_page(1))
        view.addAction('全部乐谱',win.library)
        view.addAction('刷新\tCtrl+R',win.reload)
        tools = self.menu.addMenu('工具')
        tools.addAction('导入选项',win.homepage.options)
        self.sounds=tools.addAction('钢琴音源…',lambda:win.transport.open_sounds())
        tools.addAction('云端设置',win.api)
        help_menu = self.menu.addMenu('帮助')
        help_menu.addAction('数据与隐私',lambda:privacy(self.window()))
        help_menu.addAction('关于'+PRODUCT,lambda:about(self.window()))
        from PySide6.QtWidgets import QSizePolicy
        self.menu.setSizePolicy(QSizePolicy.Maximum,QSizePolicy.Preferred)
        line.addStretch(1)
        line.addWidget(win.transport,8)
        line.addStretch(1)
        self.switch = tool('moon','切换主题',self.toggle,text='深色模式')
        line.addWidget(self.switch)
        self.sync(win.theme)

    def removal_action(self):
        folder=self.win.detail.folder
        self.remove.setVisible(bool(folder and self.win.stack.currentIndex() in (4,5)))
        if folder:
            self.remove.setText('删除当前乐谱' if folder.parent.parent==self.win.jobs.output else '移出当前乐谱')

    def fill_piano(self):
        menu=self.piano_settings.menu()
        menu.clear()
        page=self.win.transport.page
        if page:page.piano.populate(menu)

    def edit_options(self):
        page=self.win.review_page
        self.edit.clear()
        if not page:return
        for text,btn in [('撤销\tCtrl+Z',page.revert_btn),('重做\tCtrl+Y',page.redo_btn),
                         ('删除音符\tDel',page.delete_btn),
                         ('播放或暂停\tSpace',self.win.transport.play),
                         ('生成修订版\tCtrl+Shift+S',page.confirm)]:
            self.edit.addAction(text,btn.click).setEnabled(btn.isEnabled())

    def toggle(self):
        self.win.set_theme('dark' if self.win.theme=='light' else 'light')

    def sync(self,name):
        self.choices[name].setChecked(True)
        light = name=='light'
        caption = '深色模式' if light else '浅色模式'
        self.switch.setText('  '+caption)
        self.switch.setAccessibleName('切换至'+caption)
        self.switch.setToolTip('切换至'+caption)
        set_symbol(self.switch,'moon' if light else 'sun')


class DocumentBar(QFrame):
    def __init__(self, win):
        super().__init__()
        self.setObjectName('top')
        self.setFixedHeight(52)
        self.line = box(QHBoxLayout,self,(12,0,18,1),0)
        self.tabs = []
        callbacks = (win.home,win.show_score,win.detail.open_review)
        for text,slot in zip(('主页','乐谱','编辑与复核'),callbacks):
            b = button(text,slot,'tab')
            b.setFixedSize(114 if text=='编辑与复核' else 92,51)
            b.setCheckable(True)
            b.setAutoExclusive(True)
            self.line.addWidget(b)
            self.tabs.append(b)
        self.sep = vertical_rule(28)
        self.line.addWidget(self.sep)
        self.line.addSpacing(20)
        self.name = ElidedLabel()
        self.line.addWidget(self.name,1)
        self.line.addSpacing(10)

    def add(self,*actions):
        for widget in actions:
            self.line.addSpacing(12)
            self.line.addWidget(widget)

    def activate(self,index,title='',*,score=True,review=True):
        self.tabs[1].setEnabled(score)
        self.tabs[2].setEnabled(review)
        self.tabs[1].setToolTip('返回当前乐谱' if score else '先从我的乐谱中打开一首曲目')
        self.tabs[2].setToolTip('编辑工作稿，核对指法与音符' if review else '先打开可编辑的钢琴谱')
        self.tabs[index].setChecked(True)
        self.name.setText(title)
        self.sep.setVisible(bool(title))
