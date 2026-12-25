"""Human review of hand/finger labels and independent MIDI change requests."""
from pathlib import Path
import os
import queue
import threading
import tkinter as tk
from tkinter import ttk

from PIL import Image, ImageTk

from . import review
from .playback import Clips
from vision.video import FPS

BG='#f4f6f4'
INK='#182c2b'
TEAL='#126557'
FONT=('Microsoft YaHei UI',10)


def label(parent,text='',**kw):
    return tk.Label(parent,text=text,bg=BG,fg=kw.pop('fg',INK),font=kw.pop('font',FONT),**kw)


def button(parent,text,action):
    b=ttk.Button(parent,text=text,command=action)
    b.pack(side='left',padx=3)
    return b


def human(value):
    return ('左' if value[0]=='L' else '右')+value[1:] if value else '—'


class Review:
    def __init__(self,parent,folder,on_midi=None):
        self.folder=Path(folder)
        self.report,self.edits=review.load(self.folder)
        self.candidates=review.candidates(self.report)
        self.clips=Clips(self.report)
        self.on_midi=on_midi
        self.events=queue.Queue()
        self.waiting=None
        self.serial=0
        self.active=False
        self.exporting=False
        self.row=None
        self.current_t=0.
        self.pending=None
        self.win=w=tk.Toplevel(parent)
        w.title('逐音复核 · '+self.folder.parent.name)
        w.configure(bg=BG,padx=15,pady=12)
        w.protocol('WM_DELETE_WINDOW',self.close)
        w.transient(parent)
        w.grab_set()
        self.mode=tk.StringVar(value='指法')
        self.filter=tk.StringVar(value='全部')
        self.caption=tk.StringVar()
        self.notice=tk.StringVar()
        self.count=tk.StringVar()
        self.details=tk.StringVar()
        self.shot_time=tk.StringVar()
        self.left_width=min(375,max(268,w.winfo_screenwidth()//3))
        self.preview_width=min(800,w.winfo_screenwidth()-self.left_width-105,
                               max(450,int((w.winfo_screenheight()-385)*800/369)))
        top=tk.Frame(w,bg=BG)
        top.pack(fill='x',pady=(0,10))
        for m in ('指法','改音'):
            ttk.Radiobutton(top,text=m,variable=self.mode,value=m,command=self.fill).pack(side='left',padx=4)
        self.view=ttk.Combobox(top,textvariable=self.filter,values=['全部','待确认候选','未标指法','已确认'],
                               state='readonly',width=11)
        self.view.pack(side='left',padx=8)
        self.view.bind('<<ComboboxSelected>>',lambda e:self.fill())
        label(top,textvariable=self.count,fg=TEAL).pack(side='right',padx=4)
        main=tk.Frame(w,bg=BG)
        main.pack(fill='both',expand=True)
        nav=tk.Frame(main,bg=BG)
        nav.pack(side='left',fill='both')
        self.tree=tree=ttk.Treeview(nav,show='headings',columns=['sec','bar','pitch','ev','ok'],
                                   height=10,selectmode='browse')
        scroll=ttk.Scrollbar(nav,orient='vertical',command=tree.yview)
        scroll.pack(side='right',fill='y')
        tree.configure(yscrollcommand=scroll.set)
        for name,frac in zip(tree['columns'],[.21,.16,.15,.28,.20]):
            tree.column(name,width=int(self.left_width*frac),minwidth=35,anchor='center')
        tree.pack(fill='both',expand=True)
        tree.tag_configure('confirmed',foreground=TEAL)
        tree.bind('<<TreeviewSelect>>',self.select)
        right=tk.Frame(main,bg=BG)
        right.pack(side='left',fill='both',expand=True,padx=(13,0))
        label(right,textvariable=self.caption,anchor='w',font=(FONT[0],11,'bold')).pack(fill='x')
        label(right,textvariable=self.details,anchor='w',fg=TEAL).pack(fill='x',pady=(2,6))
        self.preview=tk.Label(right,bg='#172d2d',borderwidth=0)
        self.preview.pack()
        self.display(Image.new('RGB',(800,369),'#172d2d'))
        bar=tk.Frame(right,bg=BG)
        bar.pack(fill='x',pady=6)
        button(bar,'往前 40 ms',lambda:self.step(-1))
        button(bar,'回到击键',lambda:self.step(0))
        button(bar,'往后 40 ms',lambda:self.step(1))
        button(bar,'回听片段',self.listen)
        label(bar,textvariable=self.shot_time).pack(side='right')
        self.actions=tk.Frame(right,bg=BG)
        self.actions.pack(fill='x')
        self.fingers=tk.Frame(self.actions,bg=BG)
        for name,hand in (('左手','L'),('右手','R')):
            box=tk.Frame(self.fingers,bg=BG)
            box.pack(fill='x',pady=2)
            label(box,name).pack(side='left')
            for j in range(1,6):
                ttk.Button(box,text=str(j),width=5,command=lambda v=hand+str(j):self.confirm(v)).pack(side='left',padx=2)
            if hand=='L':
                button(box,'采纳候选',self.accept)
            else:
                button(box,'留空',lambda:self.confirm(''))
                button(box,'撤销本音',self.undo)
        self.changes=tk.Frame(self.actions,bg=BG)
        self.change=button(self.changes,'确认改音',self.toggle)
        button(self.changes,'下一处',self.next)
        label(right,textvariable=self.notice,anchor='w',wraplength=self.preview_width,fg=TEAL).pack(fill='x',pady=4)
        bottom=tk.Frame(w,bg=BG)
        bottom.pack(fill='x',pady=(9,0))
        if (self.folder/'fingering_draft.pdf').exists():
            button(bottom,'查看未校对稿',lambda:os.startfile(self.folder/'fingering_draft.pdf'))
        button(bottom,'导出已确认指法谱',self.export)
        button(bottom,'另存已确认改音的 MIDI',self.midi)
        latest=sorted((self.folder/'confirmed').glob('*/result.json'))
        self.opened=latest[-1].parent if latest else None
        self.open_button=button(bottom,'打开最新结果',self.open_latest)
        self.open_button['state']='normal' if self.opened else 'disabled'
        button(bottom,'保存并关闭',self.close)
        w.bind('<Return>',lambda e:self.accept() if not self.diff else None)
        w.bind('<Escape>',lambda e:self.close())
        self.fill()
        self.timer=w.after(80,self.poll)

    @property
    def diff(self):
        return self.mode.get()=='改音'

    def update_count(self):
        chosen=sum(bool(v) for v in self.edits['labels'].values())
        self.count.set(f"指法候选 {len(self.candidates)}  ·  已确认 {chosen}  ·  改音 {len(self.edits['changes'])} 处")

    def values(self,i):
        r=self.items[i]
        bar=(r['score'] or {}).get('bar','—')
        if self.diff:
            val={'early_release':'松键','audio_only':'多音？','visual_only':'漏音？'}[r['kind']]
            chosen='是' if i in self.edits['changes'] else '—'
        else:
            val=human(self.candidates.get(i,r['hand']))
            chosen=human(self.edits['labels'][i]) if i in self.edits['labels'] else '待定'
            if i in self.edits['labels'] and not self.edits['labels'][i]: chosen='空'
        return (f"{r['video_s']:.2f}",bar,review.pitch_name(r['midi']),val,chosen)

    def fill(self):
        self.tree.delete(*self.tree.get_children())
        self.items={}
        self.row=None
        self.serial+=1
        self.waiting=None
        self.view['state']='disabled' if self.diff else 'readonly'
        for name,text in zip(self.tree['columns'],['秒','节','音','疑点' if self.diff else '候选','改动' if self.diff else '确认']):
            self.tree.heading(name,text=text)
        self.fingers.pack_forget()
        self.changes.pack_forget()
        (self.changes if self.diff else self.fingers).pack(fill='x')
        self.notice.set('增删音和松键只影响单独导出的 MIDI。' if self.diff else '按回车采纳当前候选。确认谱只包括你确认的数字。')
        for r in self.report['differences' if self.diff else 'notes']:
            i=str(r['id' if self.diff else 'input_id'])
            if not self.diff and not {'全部':True,'待确认候选':i in self.candidates and i not in self.edits['labels'],
                                      '未标指法':i not in self.candidates and not self.edits['labels'].get(i),
                                      '已确认':bool(self.edits['labels'].get(i))}[self.filter.get()]:
                continue
            self.items[i]=r
            self.tree.insert('','end',iid=i,values=self.values(i))
        self.update_count()
        if self.items:
            self.goto(next(iter(self.items)))
        else:
            self.display(Image.new('RGB',(800,369),'#172d2d'))
            self.caption.set('当前筛选下没有项目')
            self.details.set('')
            self.shot_time.set('')

    def goto(self,i):
        self.tree.selection_set(i)
        self.tree.focus(i)
        self.tree.see(i)

    def next(self):
        if not self.row: return
        nxt=self.tree.next(self.key)
        if nxt: self.goto(nxt)

    def select(self,*_):
        if not self.tree.selection(): return
        self.key=self.tree.selection()[0]
        self.row=r=self.items[self.key]
        name=review.pitch_name(r['midi'])
        self.caption.set(f"{name}   ·   视频 {r['video_s']:.3f} 秒   ·   演奏 {r['onset_s']:.3f} 秒")
        if self.diff:
            text=review.KINDS[r['kind']]
            if r['kind']=='early_release':
                text+=f"   {r['offset_s']:.3f} → {r['proposed_end']:.3f} 秒"
            self.details.set(text)
            self.change['text']='撤销这处改音' if self.key in self.edits['changes'] else '确认'+review.OPERATIONS[r['kind']]
        else:
            evidence=r.get('evidence') or {}
            src={'none':'无独立证据','matched':'同音匹配','guided':'按时间查询'}[r['source']]
            detail=review.REASONS.get(r['reason'],'待复核')
            if r.get('cloud_visibility'):
                detail+=' · 画面辅助 '+review.VISIBILITY.get(r['cloud_visibility'],'不确定')
            if r['score']:
                detail+=f" · 第 {r['score']['bar']} 小节 / 谱表 {r['score']['staff']}"
            if r['hand']: detail+=f" · {human(r['hand'])}手"
            if r['finger']: detail+=f" {r['finger']} 指 · 分值 {evidence['finger_prob']:.2f}"
            self.details.set(src+' · '+detail)
        self.step(0)

    def display(self,image):
        w=self.preview_width
        self.photo=ImageTk.PhotoImage(image.resize((w,round(369*w/800)),Image.Resampling.LANCZOS),master=self.win)
        self.preview.configure(image=self.photo)

    def step(self,amount):
        if not self.row: return
        self.current_t=max(0,self.current_t+amount/FPS if amount else self.row['video_s'])
        self.shot_time.set(f'{self.current_t:.2f} s')
        self.serial+=1
        self.waiting=(self.serial,self.current_t,self.row['midi'])
        self.display(Image.new('RGB',(800,369),'#172d2d'))

    def accept(self):
        if not self.row or self.exporting: return
        if self.key in self.candidates:
            self.confirm(self.candidates[self.key])
        else:
            self.notice.set('此音没有可采纳的候选，手动点指法或留空。')

    def confirm(self,value):
        if not self.row or self.diff or self.exporting: return
        if value and not self.row['score']:
            self.notice.set('此音未唯一映射至谱面，请在 MuseScore 中手动核对。')
            return
        self.edits['labels'][self.key]=value
        self.save()
        self.next()

    def undo(self):
        if self.row and not self.exporting:
            self.edits['labels'].pop(self.key,None)
            self.save()

    def toggle(self):
        if not self.row or not self.diff or self.exporting: return
        changes=self.edits['changes']
        if self.key in changes:
            changes.remove(self.key)
        else:
            changes.append(self.key)
        self.save()
        self.select()

    def save(self):
        review.persist(self.folder,self.edits)
        self.tree.item(self.key,values=self.values(self.key),tags=('confirmed',))
        self.update_count()
        self.notice.set('已保存。指法谱与修订 MIDI 分别导出。')

    def background(self,kind,fn):
        def work():
            try:
                self.events.put((kind,fn(),None))
            except Exception as e:
                self.events.put((kind,None,str(e)))
        threading.Thread(target=work,daemon=True).start()

    def listen(self):
        if not self.row or self.pending: return
        self.pending=True
        t=self.current_t
        self.background('sound',lambda:self.clips.sound(t))

    def poll(self):
        while not self.events.empty():
            kind,result,error=self.events.get()
            if isinstance(kind,int):
                self.active=False
                if kind!=self.serial: continue
                if not error:
                    self.display(Image.fromarray(result))
            elif kind=='sound':
                self.pending=None
            elif kind in ('score','midi'):
                self.exporting=False
                if not error:
                    self.opened=result if kind=='score' else result.parent
                    self.open_button['state']='normal'
                    self.notice.set('已另存，可点击“打开最新结果”。')
                    if kind=='midi' and self.on_midi:
                        self.on_midi(result)
                        self.notice.set('已另存修订 MIDI 并加入主队列。关闭此窗口后点击“开始扒谱”。')
            if error: self.notice.set(error[:100])
        if self.waiting and not self.active:
            n,t,midi=self.waiting
            self.waiting=None
            self.active=True
            self.background(n,lambda:self.clips.strip(t,midi))
        self.timer=self.win.after(80,self.poll)

    def open_latest(self):
        if self.opened:
            os.startfile(self.opened)

    def export(self):
        if self.exporting: return
        if not any(self.edits['labels'].values()):
            self.notice.set('请先确认至少一处指法。')
            return
        self.exporting=True
        self.notice.set('正在另存已确认版本…')
        self.background('score',lambda:review.export_confirmed(self.folder,lambda s:None))

    def midi(self):
        if self.exporting: return
        if not self.edits['changes']:
            self.notice.set('请切换到“改音”并确认需要修改的位置。')
            return
        self.exporting=True
        self.background('midi',lambda:review.export_midi(self.folder))

    def close(self):
        if self.exporting:
            self.notice.set('正在写入新文件，请等待导出完成。')
            return
        self.win.after_cancel(self.timer)
        self.win.destroy()
