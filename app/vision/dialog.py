"""Per-job camera setup. Raw coordinates are measured after display rotation."""
from pathlib import Path
import tkinter as tk
from tkinter import ttk,filedialog

import cv2
from PIL import Image,ImageTk

from .calibration import resolve,validate
from .keyboard import marked,geometry_fit
from .video import preview,Rectifier
from fingering.review import read_json,save_json
from pipeline import VIDEO

LABELS=['A0 后沿','C8 后沿','C8 前沿','A0 前沿']
BG='#f4f6f4'
FG='#182c2b'
TEAL='#126557'
FONT=('Microsoft YaHei UI',10)


class Setup:
    def __init__(self,root,job):
        w=self.win=tk.Toplevel(root)
        w.title('视频设置 · 88 键固定俯拍')
        w.configure(bg=BG,padx=14,pady=12)
        w.transient(root)
        self.result=None
        self.job=job
        self.paired=job['src'].suffix.lower() not in VIDEO
        self.path=job.get('video') if self.paired else job['src']
        self.frame=None
        self.points=[]
        self.cal=job.get('calibration')
        self.scale=1
        self.time=tk.StringVar(value='3')
        self.hint=tk.StringVar(value='' if job.get('offset') is None else str(job['offset']))
        self.status=tk.StringVar(value='选择同一次演奏的本地视频。')
        self.heading=tk.StringVar()
        bar=tk.Frame(w,bg=BG)
        bar.pack(fill='x')
        def button(root,name,fn):
            b=ttk.Button(root,text=name,command=fn)
            b.pack(side='left',padx=3)
            return b
        if self.paired:
            button(bar,'选择配对视频',self.choose)
        tk.Label(bar,textvariable=self.heading,bg=BG,fg=FG,font=FONT,anchor='w',
                 width=26).pack(side='left',padx=4)
        tk.Entry(bar,textvariable=self.time,width=6,font=FONT).pack(side='left')
        button(bar,'按秒取帧',self.load)
        button(bar,'自动找四角',self.auto)
        button(bar,'重新点选',self.reset)
        button(bar,'撤回一点',self.undo)
        tk.Label(w,text='沿白键外缘依次点选 A0 后沿 → C8 后沿 → C8 前沿 → A0 前沿。靠手腕的一侧是前沿。镜像时仍按音名点。',anchor='w',
                 bg=BG,fg=FG,font=('Microsoft YaHei UI',9)).pack(fill='x',pady=5)
        sw,sh=w.winfo_screenwidth(),w.winfo_screenheight()
        self.cw,self.ch=min(1030,sw-80),min(520,max(215,sh-410))
        self.canvas=tk.Canvas(w,width=self.cw,height=self.ch,bg='#101c20',highlightthickness=0)
        self.canvas.pack(fill='x')
        self.canvas.bind('<Button-1>',self.click)
        self.canvas.bind('<Button-3>',lambda e:self.undo())
        self.canvas.bind('<Motion>',self.zoom)
        self.canvas.bind('<Leave>',lambda e:self.canvas.delete('zoom'))
        self.info=tk.Label(w,textvariable=self.status,bg=BG,fg=TEAL,font=FONT,anchor='w')
        self.info.pack(fill='x',pady=4)
        self.strip=tk.Label(w,bg='#16282a',borderwidth=0)
        self.strip.pack(pady=(0,9))
        self.show_strip()
        foot=tk.Frame(w,bg=BG)
        foot.pack(fill='x')
        button(foot,'读取标定',self.import_cal)
        button(foot,'保存标定',self.save_cal)
        tk.Label(foot,text='画面偏移秒（可留空）',bg=BG,fg=FG,font=('Microsoft YaHei UI',9)).pack(side='left',padx=(10,0))
        tk.Entry(foot,textvariable=self.hint,width=6,font=FONT).pack(side='left')
        for name,value in [('使用四角','manual'),('自动识别','auto'),('不分析画面','off')]:
            ttk.Button(foot,text=name,command=lambda m=value:self.accept(m)).pack(side='right',padx=3)
        if self.path:
            self.load()
        w.bind('<Escape>',lambda e:w.destroy())
        w.grab_set()

    def choose(self):
        name=filedialog.askopenfilename(parent=self.win,title='配对同一次演奏的录像',
                                        filetypes=[('演奏视频',' '.join('*'+e for e in sorted(VIDEO)))])
        if name:
            self.path=Path(name)
            self.cal=None
            self.points=[]
            self.frame=None
            self.load()

    def load(self):
        if not self.path:
            return self.choose()
        try:
            try:
                pic=preview(self.path,float(self.time.get()))
            except ValueError:
                self.time.set('0')
                pic=preview(self.path)
            self.frame=pic
            self.header()
            if self.cal:
                self.points=list(validate(self.cal,pic.shape[1::-1])['corners'])
                self.cal=None
            self.redraw()
        except Exception as exc:
            self.status.set(str(exc)[:85])

    def header(self):
        self.heading.set(self.path.name[:25])
        h,w=self.frame.shape[:2]
        self.scale=min(self.cw/w,self.ch/h)
        wi,hi=round(w*self.scale),round(h*self.scale)
        self.ox=(self.cw-wi)//2
        self.oy=(self.ch-hi)//2
        self.photo=ImageTk.PhotoImage(Image.fromarray(cv2.cvtColor(self.frame,cv2.COLOR_BGR2RGB))
                                     .resize((wi,hi),Image.Resampling.LANCZOS),master=self.win)

    def show_strip(self,pic=None):
        img=Image.new('RGB',(800,144),'#16282a') if pic is None else Image.fromarray(marked(pic)[:,:,::-1])
        self.strip_img=ImageTk.PhotoImage(img,master=self.win)
        self.strip.configure(image=self.strip_img)

    def current(self):
        if self.frame is None or len(self.points)!=4:
            raise ValueError('请先选择视频并点选四角。')
        h,w=self.frame.shape[:2]
        return validate(dict(width=w,height=h,corners=self.points,method='manual',
                             preview_s=float(self.time.get())),(w,h))

    def redraw(self):
        c=self.canvas
        c.delete('all')
        self.show_strip()
        if self.frame is None:
            return
        c.create_image(self.ox,self.oy,image=self.photo,anchor='nw')
        points=[(self.ox+x*self.scale,self.oy+y*self.scale) for x,y in self.points]
        if len(points)>=2:
            c.create_line(points+([points[0]] if len(points)==4 else []),fill='#51edbd',width=2)
        for i,(x,y) in enumerate(points):
            c.create_oval(x-4,y-4,x+4,y+4,fill='#ffda66',outline='black')
            c.create_text(x,y+(-13 if i<2 else 13),text=str(i+1),fill='#ffda66',font=FONT)
        if len(points)<4:
            self.status.set(f'下一点 · {LABELS[len(points)]}   |   右键撤回。也可直接选择下方的“自动识别”。')
        else:
            try:
                rect=Rectifier(self.current())(self.frame)
                self.show_strip(rect)
                check=geometry_fit(rect)
                self.status.set(('键盘分组吻合。' if check['ok'] else '分组吻合度偏低，请检查四角。')+
                                '核对绿色音名和中间 C，确认低音在左，手腕在下。')
            except ValueError as e:
                self.status.set(str(e))

    def click(self,e):
        if self.frame is None or len(self.points)>=4:
            return
        x,y=(e.x-self.ox)/self.scale,(e.y-self.oy)/self.scale
        if 0<=x<self.frame.shape[1] and 0<=y<self.frame.shape[0]:
            self.points.append([x,y])
            self.redraw()

    def zoom(self,e):
        c=self.canvas
        c.delete('zoom')
        if self.frame is None or len(self.points)>=4:
            return
        x=round((e.x-self.ox)/self.scale)
        y=round((e.y-self.oy)/self.scale)
        if not (0<=x<self.frame.shape[1] and 0<=y<self.frame.shape[0]):
            return
        patch=cv2.getRectSubPix(self.frame,(61,61),(x,y))
        pic=cv2.resize(patch,(145,145))
        cv2.drawMarker(pic,(72,72),(10,255,170),cv2.MARKER_CROSS,17,1)
        self.magnified=ImageTk.PhotoImage(Image.fromarray(pic[:,:,::-1]),master=self.win)
        c.create_image(84 if e.x>self.cw/2 else self.cw-84,84,image=self.magnified,tags='zoom')

    def undo(self):
        if self.points: self.points.pop()
        self.redraw()

    def reset(self):
        self.cal=None
        self.points=[]
        self.redraw()

    def auto(self):
        if not self.path:
            return self.choose()
        self.status.set('正在自动定位键盘…')
        self.win.update_idletasks()
        try:
            cal,_=resolve(self.path)
            if cal.get('method')=='partial':
                self.reset()
                self.status.set(f"检测到约 {cal['white_count']} 个白键。请直接选「自动识别」，无需手动点选四角。")
                return
            self.time.set(str(cal.get('preview_s',0)))
            self.cal=cal
            self.load()
        except Exception as exc:
            self.status.set(str(exc)[:85])

    def import_cal(self):
        if self.frame is None:
            return self.choose()
        file=filedialog.askopenfilename(parent=self.win,filetypes=[('四角标定','*.json')])
        if file:
            try:
                self.points=list(validate(read_json(Path(file)),self.frame.shape[1::-1])['corners'])
                self.redraw()
            except Exception as e:
                self.status.set(str(e)[:80])

    def save_cal(self):
        try:
            val=self.current()
            name=filedialog.asksaveasfilename(parent=self.win,defaultextension='.json',
                                              initialfile='calibration.json',filetypes=[('四角标定','*.json')])
            if name: save_json(Path(name),val)
        except Exception as exc:
            self.status.set(str(exc)[:80])

    def accept(self,mode):
        try:
            if mode!='off' and not self.path:
                raise ValueError('请先选择配对视频。')
            offset=None if mode=='off' or not self.hint.get().strip() else float(self.hint.get())
            self.result=dict(vision=mode!='off',video=self.path if self.paired and mode!='off' else None,
                             calibration=self.current() if mode=='manual' else None,offset=offset)
            self.win.destroy()
        except Exception as exc:
            self.status.set(str(exc)[:80])
