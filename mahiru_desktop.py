"""Windows companion. All Tk operations are on the launcher thread."""
import ctypes
import logging
import math
import random
import sys
import textwrap
import time
import tkinter as tk
from tkinter import messagebox
from functools import lru_cache
from PIL import Image, ImageDraw, ImageTk, ImageFont
from companion_state import ASSETS, VOICE

log = logging.getLogger('companion')
INK, BLUE, BLUSH, SKY, CREAM = '#293853','#37638d','#ffdee8','#e3effb','#fffaf3'
PINK, MINT, ICE, GOLD = '#ffaaca','#88f2cd','#8edaff','#ffe4a6'


@lru_cache(None)
def picture(name):
    return Image.open(ASSETS / name).convert('RGBA')


@lru_cache(None)
def font(size):
    for name in ('segoeuib.ttf', 'arialbd.ttf', 'DejaVuSans-Bold.ttf'):
        try: return ImageFont.truetype(name,size)
        except OSError: pass
    return ImageFont.load_default()


def panel(mode, now, mail=False):
    hour=time.localtime().tm_hour
    phase='morning' if 6<=hour<16 else 'dusk' if 16<=hour<20 else 'night'
    im=picture('sky_'+phase+'.png').resize((276,146), Image.Resampling.NEAREST)
    d=ImageDraw.Draw(im)
    p=(now%2.4)/2.4; wave=math.sin(p*6.283)
    colors=[PINK,ICE,MINT,GOLD]
    def box(x,y,w,h,c,r=5): d.rounded_rectangle((x,y,x+w,y+h),radius=r,fill=c)
    def dot(x,y,r,c): d.ellipse((x-r,y-r,x+r,y+r),fill=c)
    def text(x,y,s,size,c='white'):
        d.text((x,y),s,fill=c,font=font(size),anchor='mm',stroke_width=1,stroke_fill='#314268')
    for i in range(8): dot((i*43+now*9)%276,9+i*13%48+5*math.sin(now+i),2+math.sin(now*2+i),'#fff5d9')
    if mode in ('idle','sleep'):
        if mode=='sleep': im.alpha_composite(Image.new('RGBA',im.size,(24,26,80,58)))
        text(138,58,time.strftime('%H:%M'),53)
        text(138,101,time.strftime('%a  •  %d %b').upper(),18)
        if mode=='sleep': text(239,36+wave*4,'zZ',21,ICE)
    elif mode in ('code','desktop','capture','files'):
        box(24,10,228,109,'#1b2342',10)
        for i in range(3): dot(39+i*13,24,4,colors[i])
        box(86,21,108,6,'#535c81');box(73,124,130,19,INK,9)
        for i in range(4):box(91+i*27,128,12,11,colors[i],2)
        if mode=='code':
            for i in range(5):
                x=41+16*(1<=i<=3);y=39+15*i;w=116*p if i==4 else 55+(i*37+int(now/2.4)*13)%65
                box(x,y,25,7,colors[i%4]);box(x+31,y,w,7,ICE)
                if i==4:box(x+35+w,y-3,4,13,'white')
        elif mode=='capture':
            box(92,53,92,52,ICE);box(114,42,48,18,ICE);dot(138,78,22,INK);dot(138,78,12+wave*3,'white');box(38,38+70*p,200,3,MINT)
        elif mode=='files':
            for x in (42,179):box(x,57,25,19,GOLD);box(x,64,54,37,GOLD)
            box(94+63*p,58-18*math.sin(p*math.pi),20,26,'white')
        else:
            for i in range(3):box(40+68*i,41,57,39,colors[i]);box(42+68*i,88,52,6,'white')
            x=133+63*wave;y=66+13*math.sin(12.57*p)
            d.polygon([(x+a,y+b) for a,b in [(0,0),(4,32),(11,24),(18,36),(25,32),(18,20),(30,19)]],fill='white',outline=INK,width=2)
    else:
        box(25,14,226,118,'#192141',18); y=54+wave*3
        if mode in ('Done','Read'):
            dot(138,y,28,MINT);d.line([(123,y),(134,y+11),(154,y-11)],INK,7)
            for i in range(14):dot(42+i*14,(p*80+i*23)%80+20,3,colors[i%4])
        elif mode in ('Paused','Stopped'):
            box(116,y-19,44 if mode=='Stopped' else 14,40,PINK);box(146,y-19,14,40,PINK)
        elif mode=='Low battery':
            box(96,34,80,42,'white');box(175,45,8,18,'white');box(101,39,70,32,INK);box(105,43,11+3*wave,24,PINK)
        elif mode in ('Working','Starting'):
            for i in range(3): dot(106+i*32,54+9*math.sin(p*6.28-i),10,colors[i])
        elif mode in ('Call','Call ended'):
            dot(138,y,26+wave*3,MINT);d.arc((122,y-17,156,y+14),70,183,fill=INK,width=7)
            for x,h in [(124,-9),(143,11)]: dot(x,y+h,6,INK)
        else: text(138,y,'!' if mode=='Error' else '♥',46,PINK)
        text(138,103,mode,29)
    if mail:
        y=10+int(2*wave);box(229,y,38,24,PINK);d.line([(230,y+2),(248,y+15),(266,y+2)],INK,3)
    return im


class Voice:
    def __init__(self):
        self.track=''; self.start=0; self.duration=0
    def mci(self, command):
        if sys.platform=='win32':
            return ctypes.windll.winmm.mciSendStringW(command,None,0,None)
    def stop(self):
        self.mci('close mahiru');self.track='';self.duration=0
    def play(self,n,options):
        self.stop()
        lang=options['language'];self.start=time.monotonic()
        if lang=='off' or not options['volume']:return
        keys=[k for k in VOICE['tracks'] if k.startswith(f'{lang}_{n:02}_')]
        extra={2:'wait_',5:'done_',6:'call'}.get(n)
        if extra:keys+=[k for k in VOICE['tracks'] if k.startswith(lang+'_'+extra)]
        key=random.choice(keys); self.track=VOICE['tracks'][key]; self.duration=len(self.track)*.02
        if self.mci(f'open "{ASSETS / (key+".mp3")}" type mpegvideo alias mahiru'):
            log.warning('Windows MP3 playback unavailable');return
        self.mci('setaudio mahiru volume to '+str(options['volume']*10));self.mci('play mahiru')
        self.start=time.monotonic()
    def mouth(self,now):
        pos=max(0,int((now-self.start)/.04))*2
        return int(self.track[pos:pos+2] or '0')


class Chat:
    def __init__(self, owner):
        self.owner=owner;self.c=owner.c;self.window=None;self.draft='';self.rev=-1
    def open(self):
        if self.window:
            self.window.deiconify();self.window.lift();self.input.focus_set();return
        w=self.window=tk.Toplevel(self.owner.root,bg=CREAM)
        w.title('Mahiru  ·  Live chat');w.attributes('-topmost',True)
        w.geometry(f'{self.owner.px(375)}x{self.owner.px(495)}');w.minsize(315,350)
        w.protocol('WM_DELETE_WINDOW',self.close);w.bind('<Escape>',lambda e:self.close())
        def row():
            f=tk.Frame(w,bg=CREAM);f.pack(fill='x',padx=12,pady=5);return f
        def btn(f,title,fn,bg=SKY,fg=INK):
            b=tk.Button(f,text=title,command=fn,bg=bg,fg=fg,font=('Segoe UI',10,'bold'),relief='flat',padx=5,pady=7,cursor='hand2')
            b.pack(side='left',expand=True,fill='x',padx=3);return b
        head=row();tk.Label(head,text='Live chat',font=('Georgia',17,'bold'),bg=CREAM,fg=INK).pack(side='left',padx=8)
        btn(head,'Clear',self.clear,CREAM,BLUE)
        self.status=tk.Label(w,bg=CREAM,fg=BLUE,font=('Segoe UI',10));self.status.pack(fill='x')
        self.log=tk.Text(w,bg='white',fg=INK,relief='flat',padx=13,pady=9,wrap='word',height=6,font=('Segoe UI',11))
        self.log.pack(fill='both',expand=True,padx=14,pady=6)
        for k,col,side in [('agent',SKY,'left'),('owner','#fae7ed','right'),('urgent',BLUSH,'right')]:
            self.log.tag_configure(k,background=col,justify=side,spacing1=6,spacing3=6)
        self.log.tag_configure('receipt',justify='right',foreground=BLUE,font=('Segoe UI',9))
        f=row();self.pause=btn(f,'Pause',self.toggle);btn(f,'Stop automation',self.owner.bridge.stop_automation,BLUSH,'#9a395a')
        self.input=tk.Text(w,height=2,bg='white',fg=INK,wrap='word',font=('Segoe UI',11),relief='flat',padx=9,pady=6)
        self.input.pack(fill='x',padx=14);self.input.insert('1.0',self.draft)
        f=row();btn(f,'Urgent + pause',lambda:self.send(True),BLUSH,'#963458');btn(f,'Send',self.send,BLUE,'white')
        self.input.bind('<Return>',lambda e:None if e.state&1 else self.send());self.input.focus_set()
        if sys.platform=='win32':
            w.update_idletasks()
            try:
                hwnd=ctypes.windll.user32.GetParent(w.winfo_id())
                ctypes.windll.user32.SetWindowDisplayAffinity(hwnd,0x11)
            except Exception:pass
        self.rev=-1; self.refresh()
    def close(self):
        if self.window:
            self.draft=self.input.get('1.0','end-1c');self.window.destroy();self.window=None
    def toggle(self):
        if not self.c.held:self.c.hold()
        elif not self.c.resume():messagebox.showinfo('Paused','Wait for the urgent message to be acknowledged or the call to end.',parent=self.window)
    def clear(self):
        if messagebox.askyesno('Delete history?','Erase all messages, including unread ones? Automation stays paused if held.',parent=self.window):self.c.clear()
    def send(self,urgent=False):
        try:self.c.add(self.input.get('1.0','end-1c'),urgent=urgent)
        except ValueError as e:messagebox.showinfo('Live chat',str(e),parent=self.window)
        else:self.input.delete('1.0','end');self.refresh()
        return 'break'
    def refresh(self):
        if not self.window or self.window.state()!='normal':return
        a=self.c.attention();self.pause.config(text='Resume' if self.c.held else 'Pause')
        self.status.config(text='Call paused' if self.c.call else f"{a['state'].title()}  ·  Agent {self.c.activity()['state']}  ·  {a['unread_count']} unread")
        if self.rev==self.c.revision:return
        self.rev=self.c.revision; rows=self.c.retrieve(history=True,local=True)
        self.log.config(state='normal');self.log.delete('1.0','end')
        if not rows:self.log.insert('end','Messages reach the agent on its next check. Urgent pauses desktop actions immediately.')
        for m in rows:
            other=m['from']=='agent';tag='agent' if other else 'urgent' if m['urgent'] else 'owner'
            self.log.insert('end',('Agent  ·  ' if other else 'Urgent  ·  ' if m['urgent'] else '')+m['text']+'\n',tag)
            if not other:self.log.insert('end',('Read' if m['read'] else 'Delivered' if m['delivered'] else 'Pending')+'\n','receipt')
        self.log.config(state='disabled');self.log.see('end')


class Desktop:
    def __init__(self, root, state, hide, dashboard, scale, key):
        import bridge_v3 as bridge
        self.bridge=bridge;self.c=bridge.COMPANION;self.root=root;self.state=state
        self.hide=hide;self.dashboard=dashboard;self.scale=scale;self.key=key
        self.chat=Chat(self); self.voice=Voice(); self.cv=tk.Canvas(root,bg=key,highlightthickness=0)
        self.cv.pack(fill='both',expand=True);self.mini=False;self.mini_at=0
        self.cv.bind('<ButtonPress-1>',self.press);self.cv.bind('<B1-Motion>',self.drag)
        self.cv.bind('<ButtonRelease-1>',self.release);self.cv.bind('<Button-3>',self.menu)
        self.cv.bind('<Double-Button-1>',lambda e:dashboard() if dashboard and e.y>self.px(80) else None)
        self.cv.bind('<MouseWheel>',self.wheel)
        self.n=0;self.before=None;self.changed=0;self.until=0;self.last_error=-1;self.last_touch=-100
        self.last_work=time.monotonic();self.sleep=False;self.working=False;self.last_input=0;self.check_power=0;self.warned=False
        self.check_call=0;self.preview=False;self.was_mini=False;self.jaw=0;self.page=None;self.prev_panel=None
        self.last_reply=0;self.banner='';self.banner_end=0;self.last_display=None;self.display_start=0
        self.layout(); root.bind('<Destroy>',lambda e:self.voice.stop() if e.widget is root else None)
        if sys.platform=='win32':root.iconbitmap(str(ASSETS/'mahiru.ico'))
    def px(self,n): return int(n*self.scale+.5)
    def layout(self):
        o=self.c.options; sw=self.root.winfo_screenwidth();sh=self.root.winfo_screenheight()
        self.width=min(self.px(62 if self.mini else o['size']),sw,int((sh-self.px(140))*1.48))
        self.height=self.width if self.mini else round(self.width*424/632)+self.px(96)
        x=o['x'] if o['x'] is not None else sw-self.width-24
        y=o['y'] if o['y'] is not None else sh-self.height-self.px(55)
        self.x=max(0,min(x,sw-self.width));self.y=max(0,min(y,sh-self.height))
        self.root.geometry(f'{self.width}x{self.height}+{self.x}+{self.y}');self.size=o['size']
    def wheel(self,e):
        if self.mini:return
        self.c.settings({'size':max(220,min(640,self.size+(20 if e.delta>0 else -20)))})
        self.layout()
    def press(self,e):
        self.press_at=(e.x_root,e.y_root,self.x,self.y,self.size);self.moved=False
        self.resize=not self.mini and e.y<self.px(40) and e.x<self.px(40)
    def drag(self,e):
        x,y,left,top,size=self.press_at;dx=e.x_root-x;dy=e.y_root-y
        if abs(dx)+abs(dy)<4 and not self.moved:return
        self.moved=True
        with self.c.lock:
            if self.resize:self.c.options['size']=max(220,min(640,size+round(dx/self.scale)))
            else:self.c.options.update(x=left+dx,y=top+dy)
        self.layout()
    def release(self,e):
        if self.moved:self.c.save();return
        if self.mini:self.mini=False;self.layout();self.say(13);return
        if e.y<self.px(40):
            if self.resize:
                self.c.settings({'size':340 if self.size<340 else 465 if self.size<465 else 245});self.layout()
            elif e.x>self.width-self.px(42):
                self.cancel();self.say(12);self.mini_at=time.monotonic()+1.3
            else:self.chat.open()
            return
        now=time.monotonic()
        if self.c.call or self.preview:return
        if self.working and now-self.last_touch>=4:
            self.say(3 if now-self.last_touch<30 else 2);self.last_touch=now
        elif not self.working:self.say(4)
    def confirm_quit(self):
        if not messagebox.askyesno('Stop all & quit?', 'Disconnect the tunnel, stop desktop jobs and close Mahiru and Live Chat?', parent=self.chat.window or self.root):return False
        self.voice.stop(); self.chat.close(); self.bridge.stop_automation(quitting=True)
        return True
    def menu(self,e):
        menu=tk.Menu(self.root,tearoff=False)
        for label,fn in [('Live chat',self.chat.open),('Pause automation',self.c.hold),('Stop automation',self.bridge.stop_automation),('Dashboard',self.dashboard),('Stop Mahiru',self.hide),('Stop all & quit',lambda:setattr(self.c,'quit_requested',True))]:
            if fn:menu.add_command(label=label,command=fn)
        menu.tk_popup(e.x_root,e.y_root)
    def say(self,n,preview=False):
        if not preview and n not in self.c.options['enabled']:return
        if self.c.call and n!=6:return
        self.mini_at=0;self.voice.play(n,self.c.options)
        self.until=time.monotonic()+max(2.9 if preview else 4.3,self.voice.duration+.35)
        self.pose(n)
    def pose(self,n):
        if n!=self.n:
            self.before=self.last_display;self.n=n;self.changed=time.monotonic()
    def cancel(self):
        with self.c.lock:self.c.cancel_preview()
        if self.preview:self.mini=self.was_mini;self.layout()
        self.preview=False;self.until=0;self.mini_at=0;self.voice.stop();self.pose(0)
    def system(self,now):
        if now>=self.check_call:
            self.check_call=now+.75
            if self.c.options['call_detection'] and sys.platform=='win32':
                try:
                    from winrt.windows.applicationmodel.calls import PhoneCallManager as calls
                    self.c.call_changed(bool(calls.is_call_incoming or calls.is_call_active))
                    self.c.calls_available=True
                except Exception:
                    self.c.calls_available=False;self.check_call=now+20
            elif self.c.call:self.c.call_changed(False)
        if sys.platform=='win32' and now>=self.last_input:
            self.last_input=now+3
            class Input(ctypes.Structure):
                _fields_=[('size',ctypes.c_uint32),('tick',ctypes.c_uint32)]
            data=Input(8,0)
            if ctypes.windll.user32.GetLastInputInfo(ctypes.byref(data)):
                idle=(ctypes.windll.kernel32.GetTickCount()-data.tick)&0xffffffff
                if getattr(self,'away',False) and idle<3000 and not self.c.held and not self.preview:
                    self.say(11);self.last_work=now
                self.away=idle>=900000
        if now>=self.check_power:
            self.check_power=now+60
            try:
                import psutil
                b=psutil.sensors_battery()
                if b and (b.percent>=20 or b.power_plugged):self.warned=False
                if b and not b.power_plugged and b.percent<=15 and not self.warned and self.c.options['battery']:
                    self.warned=True
                    with self.c.lock:self.c.events.append(9)
            except Exception:pass
    def advance(self,now):
        self.system(now)
        if self.size!=self.c.options['size']:self.layout()
        if self.c.open_chat:self.c.open_chat=False;self.chat.open()
        self.chat.refresh()
        if self.root.state()=="withdrawn":
            if self.preview or self.n:self.cancel()
            with self.c.lock:self.c.events.clear()
            return
        if self.mini_at and now>=self.mini_at:self.mini_at=0;self.mini=True;self.layout()
        st=self.state();ev=(st.get('events') or [{}])[-1];recent=time.time()-ev.get('ts',0)<6
        kind=ev.get('kind','other') if recent else 'idle'
        self.working=not self.c.held and (recent or st.get('busy') or self.c.activity()['state']=='working')
        if self.working:self.last_work=now;self.sleep=False
        with self.c.lock:
            if self.preview and not self.c.preview_total:self.cancel()
            if self.c.preview_total and (not self.preview or self.c.preview_index==0 or now>=self.until):
                if not self.preview:self.was_mini=self.mini;self.mini=False;self.layout()
                self.preview=True
                if self.c.preview:
                    self.c.preview_index+=1;self.say(self.c.preview.pop(0),True)
                else:self.cancel()
            if not self.preview:
                if self.c.events:self.say(self.c.events.pop(0))
                elif recent and ev.get('ok') is False and ev.get('id')!=self.last_error:
                    self.last_error=ev.get('id');self.say(8)
                elif now>=self.until:
                    if now-self.last_work>25 and not self.sleep and not self.c.held:
                        self.sleep=True;self.say(10)
                    elif self.n!=10 or not self.sleep:self.pose(0)
                if self.working and self.n==10:self.pose(0)
            replies=[m for m in self.c.messages if m['from']=='agent' and not m['read']]
            if replies and replies[-1]['id']>self.last_reply:
                self.last_reply=replies[-1]['id'];self.banner='New reply · Open live chat';self.banner_end=now+6
            pending=self.c.attention()['unread_count']
        if not self.preview and not self.c.call and self.c.held and self.n not in (4,12,13):
            if self.n:self.voice.stop();self.pose(0)
        self.render(now,kind,bool(replies),pending)
    def tick(self):
        try:self.advance(time.monotonic())
        except Exception:log.exception('Companion update failed')
        self.root.after(45 if (self.n and self.n!=10) or self.working else 120,self.tick)
    def scene(self,now,kind,mail):
        n=self.n;age=now-self.changed
        im=picture(f'cue_{n:02}.webp' if n else 'cue_rest.webp').copy()
        # A small local mesh deforms the face and fingers without moving the monitor.
        breath=math.sin(now*1.37)*1.8;blink=0 if n in (5,8,10,12,13) else max(0,1-abs(now%4.3-.12)/.105)
        typing=not n and kind in ('keys','command','type')
        def point(x,y):
            f=min(1,max(0,(x-320)/80))*min(1,y/55,max(0,(330-y)/95))
            z=y+breath*f
            for cx,cy in [(422,159),(487,142)]:
                if abs(x-cx)<30 and abs(y-cy)<29:z+=(y-cy)*.92*blink
            if typing and 345<x<454 and 349<y<400:z+=math.sin(now*17)*3*(1 if x<410 else -1)
            return x,z
        if blink or typing or abs(breath)>.1:
            grid=[]
            for x in range(0,632,32):
                for y in range(0,424,16):
                    r=min(x+32,632);b=min(y+16,424)
                    grid.append(((x,y,r,b),(*point(x,y),*point(x,b),*point(r,b),*point(r,y))))
            im=im.transform(im.size,Image.Transform.MESH,grid,Image.Resampling.BILINEAR)
        level=self.voice.mouth(now);self.jaw+=(level//10/9-self.jaw)*.64
        lip=Image.new('RGBA',(38,38));draw=ImageDraw.Draw(lip);h=self.jaw*8;w=8+(level%10-2)*.7 if level else 8
        if h>1.1:
            draw.ellipse((19-w,19-h*.5,19+w,19+h),'#883f46');draw.ellipse((19-w*.66,19,19+w*.66,19+h*.89),'#ef989d')
        else:draw.arc((11,16,27,22),180 if n in (2,3,8,9) else 0,360 if n in (2,3,8,9) else 180,fill='#8c4e49',width=2)
        im.alpha_composite(lip.rotate(12), (441,round(170+breath)))
        mode={1:'Starting',2:'Working',3:'Working',4:'Hi, Cid!',5:'Done',6:'Call',7:'Call ended',8:'Error',9:'Low battery',10:'sleep',11:'Welcome',12:'Bye, Cid!',13:'Welcome'}.get(n)
        if not mode:mode={'screenshot':'capture','files':'files','command':'code','keys':'code','type':'code','clipboard':'code'}.get(kind,'desktop' if self.working else 'idle')
        if now-self.c.ack_at<2.5:mode='Read'
        if self.c.held and not self.c.call:mode=self.c.state.title()
        screen=panel(mode,now,mail)
        if self.page!=mode:self.prev_panel=getattr(self,'last_panel',None);self.page=mode;self.display_start=now
        if self.prev_panel and now-self.display_start<.4:screen=Image.blend(self.prev_panel,screen,(now-self.display_start)/.4)
        self.last_panel=screen;im.alpha_composite(screen,(29,192))
        if n in (6,7):
            hand=picture(f'hand_{n:02}.webp');t=min(1,max(0,age/(1.55 if n==6 else 1.23)))
            im.alpha_composite(hand.rotate((46 if n==6 else -27)*(1-t)**2,Image.Resampling.BICUBIC,center=(367,302) if n==6 else (305,362)))
        if self.before and age<.68:
            t=max(0,age/.68);im=Image.blend(self.before,im,t*t*(3-2*t))
        self.last_display=im
        return im
    def render(self,now,kind,reply,pending):
        cv=self.cv;cv.delete('all');w=self.width;u=self.px
        def image(im,x,y,width):
            self.photo=ImageTk.PhotoImage(im.resize((width,round(im.height*width/im.width)),Image.Resampling.BILINEAR))
            cv.create_image(x,y,image=self.photo,anchor='nw')
        if self.mini:
            image(picture('portrait.webp'),0,0,w)
            if reply or pending:cv.create_oval(w-u(18),2,w-2,u(16),fill='#ec5079',outline='white')
            return
        image(self.scene(now,kind,reply or pending),0,u(96),w)
        def pill(x,y,r,b,color):
            radius=(b-y)/2;cv.create_line(x+radius,(y+b)/2,r-radius,(y+b)/2,width=b-y,fill=color,capstyle='round')
        pill(1,1,w-1,u(38),CREAM)
        for x,s in ((u(21),'↔'),(w-u(21),'−')):
            cv.create_oval(x-u(15),u(4),x+u(15),u(34),fill=SKY,outline='');cv.create_text(x,u(18),text=s,font=('Segoe UI',14,'bold'),fill=BLUE)
        label='New reply' if reply else self.c.state.title() if self.c.held and not self.c.call else f'{pending} pending' if pending else VOICE['lines'][self.n-1][0] if self.n else 'Working' if self.working else 'Live chat'
        cv.create_text(w/2,u(19),text='✉  '+label,font=('Segoe UI',10,'bold'),fill='#a43e63' if reply or self.c.held else BLUE)
        msg=self.banner if now<self.banner_end else VOICE['lines'][self.n-1][1] if self.n and now<self.until and self.c.options['bubbles'] else ''
        if msg:
            lines=textwrap.wrap(msg,max(24,int(w/self.scale/6.5)))
            pill(1,u(42),w-1,u(93),BLUSH if reply else CREAM)
            cv.create_text(w/2,u(67),text='\n'.join(lines[:3]),justify='center',font=('Segoe UI',9),fill=INK)
