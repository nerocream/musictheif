"""Small local Windows front end. Tk stays on the main thread; jobs run one at a time."""
import ctypes
import json
import os
from pathlib import Path
import queue
import sys
import threading
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
from tkinter import font as tkfont

if __name__=='__main__':
    sys.path.insert(0,str(Path(__file__).resolve().parent))

from editor_location import launch_editor
from pipeline import MEDIA, MIDI, VIDEO, XML, ROOT, process
from links import URL,parse
from engine import executable

INK = '#182c2b'
TEAL = '#126557'
PALE = '#e3f1eb'
SUBTLE = '#536866'
PAPER = '#f4f6f4'
LINE = '#dce4df'
FACE = 'Microsoft YaHei UI'
OUTPUT = ROOT/'output'
DEVICES = {'自动选择':'auto','显卡 CUDA':'cuda','处理器 CPU':'cpu'}

class Studio:
    def __init__(self, root, paths=(), output=OUTPUT):
        self.root = root
        self.output = output
        self.jobs = {}
        self.busy = False
        self.messages = queue.Queue()
        root.title('音乐小偷  ·  本地工作台')
        root.configure(bg=PAPER)
        root.protocol('WM_DELETE_WINDOW', self.close)
        self.status = tk.StringVar(value='添加文件，或粘贴 B 站视频链接。')
        self.address = tk.StringVar()
        self.edition=tk.StringVar(value='原稿')
        self.edition_job=None
        self.editions={}
        self.device = tk.StringVar(value='自动选择')
        self.counter = tk.StringVar()
        self.style = style = ttk.Style(root)
        style.theme_use('clam')
        lineheight = tkfont.Font(root=root,font=(FACE,10)).metrics('linespace')
        style.configure('Treeview',background='white',fieldbackground='white',font=(FACE,10),
                        rowheight=int(lineheight*1.95),borderwidth=0,foreground=INK)
        style.configure('Treeview.Heading',background='#ebf0ed',font=(FACE,9,'bold'),
                        padding=(9,8),foreground=SUBTLE,relief='flat',borderwidth=0)
        style.map('Treeview',background=[('selected',PALE)],foreground=[('selected',TEAL)])
        style.configure('TCombobox',font=(FACE,10),padding=(8,6),arrowsize=14)
        style.map('TCombobox',fieldbackground=[('readonly','white')])
        style.configure('Horizontal.TProgressbar',background=TEAL,troughcolor=LINE,
                        lightcolor=TEAL,darkcolor=TEAL,borderwidth=0)
        outer = tk.Frame(root,bg=PAPER,padx=26,pady=21)
        outer.pack(fill='both',expand=True)
        top=tk.Frame(outer,bg=PAPER)
        top.pack(fill='x')
        # The piano icon is drawn locally so the launcher needs no image assets.
        icon=tk.Canvas(top,width=47,height=35,bg=PAPER,highlightthickness=0)
        icon.pack(side='left',padx=(0,11))
        icon.create_rectangle(1,2,46,33,fill='white',outline=TEAL,width=2)
        for i in range(1,5):
            x=1+9*i
            icon.create_line(x,2,x,33,fill=TEAL,width=1)
            if i!=3: icon.create_rectangle(x-2,2,x+2,20,fill=TEAL,outline=TEAL)
        tk.Label(top,text='音乐小偷',bg=PAPER,font=(FACE,19,'bold'),fg=INK).pack(side='left')
        tk.Label(top,text='本机识别',fg=TEAL,bg=PALE,font=(FACE,9,'bold'),padx=13,pady=5).pack(side='right')
        tk.Label(outer,text='完整俯拍视频会自动分析指法。普通录音和 MIDI 也可以直接制谱。',bg=PAPER,
                 fg=SUBTLE,font=(FACE,10),anchor='w').pack(fill='x',pady=(7,12))
        links=tk.Frame(outer,bg=PAPER)
        links.pack(fill='x',pady=(0,11))
        tk.Label(links,text='B 站视频',bg=PAPER,fg=INK,font=(FACE,10)).pack(side='left')
        self.import_button=self.button(links,'导入并扒谱',self.import_now,primary=True)
        self.import_button.pack(side='right')
        self.entry=tk.Entry(links,textvariable=self.address,font=(FACE,10),fg=INK,relief='flat',
                            highlightthickness=1,highlightcolor=TEAL,highlightbackground=LINE)
        self.entry.pack(fill='x',expand=True,side='left',padx=10,ipady=6)
        self.entry.bind('<Return>',lambda e:self.import_now())
        self.entry.bind('<Button-3>',lambda e:self.entry.event_generate('<<Paste>>'))
        bar=tk.Frame(outer,bg=PAPER)
        bar.pack(fill='x')
        self.add_button=self.button(bar,'＋  添加文件',self.choose,primary=True)
        self.add_button.pack(side='left')
        self.remove=self.button(bar,'移出列表',self.drop)
        self.remove.pack(side='left',padx=(8,0))
        self.camera=self.button(bar,'视频设置',self.config_video)
        self.camera.pack(side='left',padx=8)
        self.selector=ttk.Combobox(bar,values=list(DEVICES),textvariable=self.device,
                                   width=12,state='readonly',font=(FACE,10))
        self.selector.pack(side='right')
        tk.Label(bar,text='计算设备',fg=SUBTLE,bg=PAPER,font=(FACE,9)).pack(side='right',padx=9)
        table=tk.Frame(outer,bg='white',highlightbackground=LINE,highlightthickness=1)
        table.pack(fill='both',expand=True,pady=(15,10))
        self.tree=ttk.Treeview(table,columns=('name','kind','state'),show='headings',
                              height=6,selectmode='extended')
        scrollbar=ttk.Scrollbar(table,orient='vertical',command=self.tree.yview)
        self.tree.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side='right',fill='y')
        self.tree.pack(side='left',fill='both',expand=True)
        for key,label,w in [('name','文件或视频',312),('kind','处理方式',164),('state','状态',245)]:
            self.tree.heading(key,text=label,anchor='w')
            self.tree.column(key,anchor='w',width=w,minwidth=114,stretch=(key=='name'))
        self.tree.tag_configure('done',foreground=TEAL)
        self.tree.tag_configure('failed',foreground='#9c3923')
        self.tree.bind('<<TreeviewSelect>>',self.refresh)
        self.tree.bind('<Double-1>',self.double_click)
        self.tree.bind('<Delete>',lambda e:self.drop())
        info=tk.Frame(outer,bg=PAPER)
        info.pack(fill='x')
        tk.Label(info,textvariable=self.counter,bg=PAPER,fg=TEAL,font=(FACE,9,'bold')).pack(side='right')
        self.detail=tk.Label(info,textvariable=self.status,anchor='w',width=1,bg=PAPER,fg=SUBTLE,font=(FACE,9))
        self.detail.pack(side='left',fill='x',expand=True)
        self.progress=ttk.Progressbar(outer,mode='indeterminate',length=300)
        self.progress.pack(fill='x',pady=(9,18))
        foot=tk.Frame(outer,bg=PAPER)
        foot.pack(fill='x')
        self.edition_menu=ttk.Combobox(foot,textvariable=self.edition,values=['原稿'],
                width=9,state='disabled',font=(FACE,9))
        self.edition_menu.pack(side='left',padx=(0,8))
        self.folder=self.button(foot,'结果目录',lambda:self.open('folder'))
        self.folder.pack(side='left')
        self.pdf=self.button(foot,'查看 PDF',lambda:self.open('pdf'))
        self.pdf.pack(side='left',padx=8)
        self.edit=self.button(foot,'MuseScore 编辑',lambda:self.open('project'))
        self.edit.pack(side='left')
        self.review_button=self.button(foot,'复核指法',self.review)
        self.review_button.pack(side='left',padx=8)
        self.previous=self.button(foot,'打开旧任务',self.resume)
        self.previous.pack(side='left')
        self.start=self.button(foot,'开始扒谱',self.begin,primary=True)
        self.start.pack(side='right')
        self.add(paths)
        root.update_idletasks()
        root.minsize(root.winfo_reqwidth(),root.winfo_reqheight())
        root.after(100,self.pump)

    def button(self,parent,text,cmd,primary=False):
        return tk.Button(parent,text=text,command=cmd,relief='flat',borderwidth=0,padx=14,pady=7,
                         bg=TEAL if primary else '#e6ece8',fg='white' if primary else INK,
                         activebackground='#0d5145' if primary else '#dbe5df',
                         activeforeground='white' if primary else INK,cursor='hand2',
                         disabledforeground='#97aaa3' if not primary else '#b8d6cd',
                         font=(FACE,10,'bold' if primary else 'normal'))

    def choose(self):
        alltypes=lambda items:' '.join('*'+s for s in sorted(items))
        self.add(filedialog.askopenfilenames(parent=self.root,title='选择钢琴录音、演奏视频或 MIDI',
            filetypes=[('支持的文件',alltypes(MEDIA|MIDI|XML)),('音频与视频',alltypes(MEDIA)),
                       ('演奏 MIDI',alltypes(MIDI)),('重新排版 MusicXML',alltypes(XML))]))

    def import_now(self):
        if self.busy: return
        try:
            link=parse(self.address.get())
        except ValueError as exc:
            self.status.set(str(exc))
            return
        self.add([link.url])
        self.address.set('')
        # Do not start unrelated pending or failed jobs when importing a URL.
        self.begin(only=self.tree.selection()[0])

    def config_video(self):
        job=self.selected()
        if not job or self.busy: return
        if job.get('link'):
            name=filedialog.askopenfilename(parent=self.root,title='关联此链接的本地视频副本，另存后自动扒谱',
                                            filetypes=[('视频',' '.join('*'+e for e in sorted(VIDEO)))])
            if name:
                job['local_copy']=Path(name)
                self.begin(only=self.tree.selection()[0])
            return
        from vision.dialog import Setup
        dialog=Setup(self.root,job)
        self.root.wait_window(dialog.win)
        if dialog.result is None: return
        key=self.tree.selection()[0]
        if job['state']=='done':
            self.add([job['src']])
            key=self.tree.selection()[0]
            job=self.jobs[key]
        job.update(dialog.result,state='pending',err=None)
        self.tree.set(key,'kind',self.kind(job))
        self.tree.set(key,'state','等待处理')
        self.tree.item(key,tags=())
        self.status.set('设置已应用到选中任务。点击“开始扒谱”将另存新结果。')
        self.refresh()

    @staticmethod
    def kind(job):
        src=job['src']
        if job.get('link'): return '链接 · 自动识别'
        if job.get('video'): return 'MIDI + 视频' if src.suffix.lower() in MIDI else '录音 + 视频'
        if src.suffix.lower() in VIDEO:
            if not job.get('vision',True): return '仅用音轨'
            return '视频 · 手动校准' if job.get('calibration') else '视频 · 自动识别'
        if src.suffix.lower() in MIDI: return 'MIDI 直入'
        return '仅排版' if src.suffix.lower() in XML else '音频转谱'

    def review(self,folder=None):
        try:
            from fingering.dialog import Review
            dialog=Review(self.root,folder or self.selected()['target'],lambda path:self.add([path]))
            self.root.wait_window(dialog.win)
            self.refresh()
        except Exception as e:
            messagebox.showerror('无法打开指法复核',str(e),parent=self.root)

    def resume(self):
        path=filedialog.askdirectory(parent=self.root,initialdir=self.output,title='选择包含 run.json 的任务目录')
        if not path: return
        folder=Path(path)
        if folder.name=='vision': folder=folder.parent
        if (folder/'vision/fingering.json').is_file():
            self.review(folder)
        else:
            self.status.set('未找到复核清单。请选择已完成视觉分析的任务目录。')

    def add(self,paths):
        for path in paths:
            try:
                link=parse(path) if URL.search(str(path)) else None
            except ValueError as e:
                self.status.set(str(e))
                continue
            src=link.url if link else Path(path).resolve()
            if not link and (not src.is_file() or src.suffix.lower() not in MEDIA|MIDI|XML):
                self.status.set('文件不存在或格式不支持 · '+src.name)
                continue
            previous=next((k for k,j in self.jobs.items() if j['src']==src and
                           (j['state']=='pending' or (link and j['state']=='failed'))),None)
            if previous:
                self.tree.selection_set(previous)
                continue
            item=dict(src=src,link=link,state='pending',target=None,err=None)
            key=self.tree.insert('',0,values=(link.name if link else src.name,self.kind(item),'等待处理'))
            self.jobs[key]=item
            self.tree.selection_set(key)
            self.tree.see(key)
            self.status.set('准备就绪。点击开始后将按顺序处理。')
        self.refresh()

    def drop(self):
        if self.busy: return
        for key in self.tree.selection():
            self.tree.delete(key)
            del self.jobs[key]
        self.status.set('移出列表不会删除文件。')
        self.refresh()

    def selected(self):
        sel=self.tree.selection()
        return self.jobs.get(sel[0]) if len(sel)==1 else None

    def refresh(self,*_):
        job=self.selected()
        complete=bool(job and job['state']=='done')
        editions={}
        if complete:
            dest=job['target']
            editions['原稿']=dest/'score'
            if job.get('draft'):
                editions['指法候选']=dest/'fingering_draft'
            if (dest/'confirmed').is_dir():
                exports=sorted((dest/'confirmed').glob('*/result.json'))
                if exports:
                    editions['确认版']=exports[-1].parent/'fingering'
        if self.edition_job is not job or editions!=self.editions:
            self.edition_job,self.editions=job,editions
            self.edition_menu['values']=list(editions) or ['原稿']
            self.edition.set(next(reversed(editions)) if editions else '原稿')
        self.edition_menu['state']='readonly' if len(editions)>1 else 'disabled'
        for widget in [self.pdf,self.edit]:
            widget['state']='normal' if complete else 'disabled'
        for widget in [self.add_button,self.remove,self.previous,self.entry,self.import_button]:
            widget['state']='disabled' if self.busy else 'normal'
        editable=job and (job.get('link') or job['src'].suffix.lower() not in XML)
        self.camera['text']='关联本地视频' if job and job.get('link') else '视频设置'
        self.camera['state']='normal' if editable and not self.busy else 'disabled'
        can_review=complete and (job['target']/'vision/fingering.json').is_file()
        self.review_button['state']='normal' if can_review and not self.busy else 'disabled'
        if complete and not self.busy:
            self.status.set('确认版已保存。可在下方切换原稿、候选或最新确认版。'
                            if '确认版' in editions else job.get('summary','处理完成。'))
        if job and job.get('err') and not self.busy:
            self.status.set(job['err'].splitlines()[0][:70])
        self.selector['state']='disabled' if self.busy else 'readonly'
        todo=any(x['state'] in ('pending','failed') for x in self.jobs.values())
        completed=sum(x['state']=='done' for x in self.jobs.values())
        self.start['state']='normal' if not self.busy and todo else 'disabled'
        self.start['text']='处理中…' if self.busy else ('重试失败项' if todo and not any(x['state']=='pending' for x in self.jobs.values()) else '开始扒谱')
        self.counter.set(f'{completed} / {len(self.jobs)} 完成')

    def open(self,kind):
        job=self.selected()
        folder=(job and job['target']) or self.output
        stem=self.editions.get(self.edition.get(),folder/'score')
        try:
            if kind=='folder':
                os.startfile(folder)
            elif kind=='project':
                from engrave import editor_environment
                launch_editor(executable('musescore'),stem.with_suffix('.mscz'),editor_environment())
            else:
                os.startfile(stem.with_suffix('.pdf'))
        except Exception as ex:
            messagebox.showerror('打开失败',str(ex),parent=self.root)

    def double_click(self,event):
        if not self.tree.identify_row(event.y): return
        job=self.selected()
        if job and job['err']:
            messagebox.showerror('处理详情',job['err'],parent=self.root)
        elif job and job['state']=='done':
            self.open('pdf')

    def begin(self,only=None):
        if self.busy: return
        work=[(key,j['src'],{k:j[k] for k in ('vision','video','calibration','offset','local_copy') if k in j})
              for key,j in self.jobs.items() if j['state'] in ('pending','failed') and (not only or only==key)]
        if not work: return
        self.busy=True
        self.refresh()
        self.progress.start(13)
        threading.Thread(target=self.worker,args=(work,DEVICES[self.device.get()]),daemon=True).start()

    def worker(self,work,device):
        for key,path,options in work:
            self.messages.put(('running',key,'处理中'))
            try:
                result=process(path,base=self.output,device=device,**options,
                               emit=lambda msg:self.messages.put(('msg',key,msg)))
                self.messages.put(('done',key,result))
            except Exception as ex:
                self.messages.put(('failed',key,str(ex)))
        self.messages.put(('finish',None,None))

    def pump(self):
        while not self.messages.empty():
            action,key,value=self.messages.get()
            if action=='finish':
                self.busy=False
                self.progress.stop()
                failed=sum(x['state']=='failed' for x in self.jobs.values())
                self.status.set(f'{failed} 项失败，双击失败行查看原因。' if failed
                                else '处理完成。选中一行即可查看 PDF 或编辑工程。')
                self.refresh()
                continue
            job=self.jobs[key]
            if action=='msg':
                if value.startswith('输出目录 '):
                    job['target']=Path(value[5:])
                else:
                    self.status.set(value)
                continue
            job['state']=action
            if action=='running':
                job.pop('local_copy',None)
                job.update(target=None,err=None)
                self.tree.selection_set(key)
                self.tree.see(key)
            elif action=='done':
                job['target']=value
                run=json.loads((value/'run.json').read_text(encoding='utf8'))
                if job.get('link'):
                    job.update(src=Path(run['source']),link=None)
                    self.tree.set(key,'name',run['title'])
                stat=run['score']
                vis=run.get('vision',{})
                value=f"完成 · {stat['bars']} 小节 / {stat['pdf_pages']} 页"
                job['summary']='可查看无指法原稿，或用 MuseScore 编辑。'
                if vis.get('status')=='fallback':
                    value+= ' · 仅原稿'
                    job['summary']='原稿已保存。'+vis['reason'].splitlines()[0][:60]
                elif vis:
                    job['draft']=bool(vis.get('draft'))
                    value=f"完成 · {stat['bars']} 小节 · {vis['candidates']} 处候选"
                    job['summary']='下方可切换指法候选和原稿。点“复核指法”逐音确认并另存。'
                    if vis.get('status')=='review_only':
                        job['summary']='候选稿导出失败，可打开复核清单。'+vis['reason'][:45]
                    elif not job['draft']:
                        job['summary']='没有足够可靠的指法候选。可点“复核指法”查看画面并手工标注。'
            elif action=='failed':
                job['err']=value
                value='失败 · 双击查看'
            self.tree.set(key,'state',value)
            self.tree.item(key,tags=(action,))
            self.refresh()
        self.root.after(100,self.pump)

    def close(self):
        if self.busy:
            messagebox.showinfo('仍在处理','请等待当前队列完成后再关闭窗口。',parent=self.root)
            return
        self.root.destroy()

def launch():
    if os.name=='nt':
        ctypes.windll.user32.SetProcessDPIAware()
    root=tk.Tk()
    ui=Studio(root,sys.argv[1:])
    if sys.argv[1:]: root.after(250,ui.begin)
    root.mainloop()

if __name__=='__main__':
    launch()
