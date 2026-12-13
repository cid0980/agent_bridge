"""Local-only owner actions, explicit agent receipts and a durable desktop inbox."""
import json
import os
import threading
import time
from pathlib import Path

ASSETS = Path(__file__).resolve().parent / 'mahiru'
VOICE = json.loads((ASSETS / 'voice.json').read_text(encoding='utf-8'))
PROTOCOL = ('Desktop: use X-Bridge-Token. POST /agent/status {"state":"working"} once and every 60s; '
            'report done only after success, idle on cancellation. Inspect attention and X-Chat-Unread / '
            'X-Automation-State. GET /chat/unread regularly and before consequential actions. '
            'After reading POST /chat/ack {"ids":[id]} and /chat/reply {"text":"..."}. '
            'If paused or stopped, halt until owner resumes locally. Never resume remotely.')


class Companion:
    def __init__(self, directory):
        self.lock = threading.RLock()
        self.file = Path(directory) / 'mahiru.json'
        self.messages, self.next_id = [], 1
        self.state, self.epoch, self.call = 'running', 0, False
        self.task, self.deadline, self.last_done = 'idle', 0, -100
        self.events = []
        self.preview = []
        self.preview_total = 0
        self.preview_index = 0
        self.revision = 0
        self.open_chat = False
        self.quit_requested = False
        self.ack_at = -100.0
        self.options = dict(language='en', volume=70, bubbles=True, enabled=list(range(1,14)),
                            size=340, x=None, y=None, battery=True, call_detection=True)
        if self.file.exists():
            try:
                data = json.loads(self.file.read_text(encoding='utf-8'))
                self.messages = data['messages']
                self.next_id = data['next']
                self.state = data['state']
                self.options.update(data['options'])
            except (ValueError, KeyError, OSError, TypeError):
                self.state = 'stopped'

    def save(self):
        with self.lock:
            self.file.parent.mkdir(exist_ok=True, parents=True)
            temp = self.file.with_suffix('.tmp')
            temp.write_text(json.dumps(dict(messages=self.messages,next=self.next_id,state=self.state,
                                           options=self.options),ensure_ascii=False), encoding='utf-8')
            os.replace(temp, self.file)
            self.revision += 1

    @property
    def held(self):
        return self.call or self.state != 'running'

    def attention(self):
        with self.lock:
            rows = [m for m in self.messages if m['from']=='user' and not m['read']]
            urgent = any(m['urgent'] for m in rows)
            return dict(required=self.held or bool(rows), unread_count=len(rows),
                        priority='urgent' if urgent else 'normal', latest_id=rows[-1]['id'] if rows else None,
                        state='paused' if self.call and self.state=='running' else self.state, call_paused=self.call)

    def hold(self, stop=False):
        with self.lock:
            if stop or self.state != 'stopped': self.state='stopped' if stop else 'paused'
            self.epoch+=1
            self.task='paused'
            self.events.clear()
            self.cancel_preview()
            self.save()

    def resume(self):
        with self.lock:
            if self.call or self.attention()['priority']=='urgent': return False
            self.state='running'; self.task='idle'; self.save()
            return True

    def call_changed(self, active):
        with self.lock:
            if active == self.call: return
            self.call=active; self.epoch+=1; self.cancel_preview()
            self.events.clear(); self.events.append(6 if active else 7)
            if active: self.task='paused'

    def add(self, text, agent=False, urgent=False):
        if not isinstance(text,str) or not 1<=len(text.strip())<=2000: raise ValueError('Enter 1–2000 characters')
        with self.lock:
            if len(self.messages)>=200:
                old=next((m for m in self.messages if m['read']), None)
                if not old: raise ValueError('Inbox full. Clear history on this PC.')
                self.messages.remove(old)
            i=self.next_id; self.next_id+=1
            self.messages.append({'id':i, 'from':'agent' if agent else 'user', 'time_ms':int(time.time()*1000),
                'text':text.strip(),'urgent':urgent,'delivered':False,'read':False})
            if urgent: self.hold()
            else: self.save()
            return i

    def retrieve(self, history=False, local=False):
        with self.lock:
            changed=False
            for m in self.messages:
                if m['from']==('agent' if local else 'user') and not m['delivered']:
                    m['delivered']=True; m['read']=local; changed=True
            if changed: self.save()
            return [m.copy() for m in self.messages if history or (m['from']=='user' and not m['read'])]

    def ack(self, ids):
        with self.lock:
            if not isinstance(ids,list) or not 0<len(ids)<=200 or any(type(i)!=int for i in ids):
                raise ValueError('Expected a list of message IDs')
            rows=[m for m in self.messages if m['id'] in ids and m['from']=='user' and m['delivered']]
            if len(rows)!=len(set(ids)): raise ValueError('Retrieve the messages before acknowledging them')
            for m in rows: m['read']=True
            self.ack_at=time.monotonic()
            self.save()

    def clear(self):
        with self.lock:
            self.messages.clear(); self.save()

    def activity(self, state=None, ttl=90):
        with self.lock:
            now=time.monotonic()
            if self.task=='working' and now>=self.deadline: self.task='idle'
            if state is not None:
                if state not in ('working','idle','paused','done'): raise ValueError('Invalid state')
                if self.held: raise ValueError('Automation held')
                if state=='working':
                    self.deadline=now+max(5,min(300,int(ttl)))
                    if self.task!='working': self.events.append(1)
                if state=='done' and (self.task=='working' or now-self.last_done>=30):
                    self.events.clear(); self.events.append(5); self.last_done=now
                self.events=self.events[-5:]; self.task=state
            return dict(state=self.task,expires_in_s=max(0,int(self.deadline-now)) if self.task=='working' else None)

    def cancel_preview(self):
        self.preview=[]; self.preview_index=self.preview_total=0

    def settings(self, body=None):
        with self.lock:
            if body is not None:
                new=dict(self.options)
                for k,v in body.items():
                    if k=='language' and v in ('en','ja','off'): new[k]=v
                    elif k in ('battery','bubbles','call_detection') and type(v)==bool: new[k]=v
                    elif k=='volume' and type(v)==int and 0<=v<=100: new[k]=v
                    elif k=='size' and type(v)==int and 220<=v<=640: new[k]=v
                    elif k=='enabled' and isinstance(v,list) and all(type(i)==int and 1<=i<=13 for i in v): new[k]=sorted(set(v))
                    else: raise ValueError('Invalid preference')
                self.options=new; self.save()
            return dict(options=self.options.copy(),reactions=[line[0] for line in VOICE['lines']],
                        preview=[self.preview_index,self.preview_total], activity=self.activity(),
                        calls_available=getattr(self,"calls_available",False), replies=sum(m['from']=='agent' and not m['read'] for m in self.messages))
