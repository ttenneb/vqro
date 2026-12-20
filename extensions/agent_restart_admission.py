"""One bounded owned-send counter; leases convey no native effect or sender authority."""
import threading
import time
import uuid
from vqro_ext import VqroError


class AdmissionLeases:
    def __init__(self,parent):
        self.parent,self.ext=parent,parent.ext
        self.rows={}; self.monitor_started=False

    def enter(self,resource,holder,lease_ms=30000):
        if not isinstance(holder,str) or not holder or len(holder)>256:
            raise VqroError('Authenticated lease holder required.','forbidden')
        if type(lease_ms) is not int or not 1<=lease_ms<=30000:
            raise VqroError('Admission lease must be1..30000ms.','invalid')
        if resource not in self.ext.resources:
            raise VqroError('Owned-send target is not observable.','not_found',data={'outcome':'rejected','sent':False})
        deadline=self.ext.command_deadline(default_ms=30000) if hasattr(self.ext,'command_deadline') else None
        now=time.monotonic(); expires=min(now+lease_ms/1000,deadline) if deadline is not None else now+lease_ms/1000
        with self.parent.admissions:
            if resource in self.parent.blocked:
                raise VqroError('Agent is restarting; owned vqro sends are held.','busy',data={'outcome':'rejected','sent':False})
            if expires<=now:raise VqroError('Sender deadline expired before admission.','timeout',data={'outcome':'rejected','sent':False})
            if len(self.rows)>=256 or sum(row['holder']==holder for row in self.rows.values())>=32:
                raise VqroError('Owned-send admission capacity reached; nothing sent.','overloaded',data={'outcome':'rejected','sent':False})
            token=uuid.uuid4().hex
            row={'resource':resource,'holder':holder,'expires':expires,'timer':None}
            self.rows[token]=row
            self.parent.in_flight[resource]=self.parent.in_flight.get(resource,0)+1
            if self.parent.asynchronous:
                timer=threading.Timer(max(0,expires-now),lambda:self.reap())
                timer.daemon=True; row['timer']=timer; timer.start()
                if not self.monitor_started:
                    self.monitor_started=True
                    threading.Thread(target=self.monitor,daemon=True,name='restart-admission-leases').start()
            return {'lease':token,'resource':resource,'lease_ms':max(1,int((expires-now)*1000))}

    def _remove(self,token,uncertain=False,reason=None):
        row=self.rows.pop(token,None)
        if row is None:return False
        row['completion']='unreported' if uncertain else 'reported'
        if row['timer'] is not None:row['timer'].cancel()
        rid=row['resource']; count=self.parent.in_flight.get(rid,0)
        if count<=1:self.parent.in_flight.pop(rid,None)
        else:self.parent.in_flight[rid]=count-1
        if uncertain:
            watch=self.parent.legacy.rows.get(rid)
            if watch and watch['state'] not in ('stop_issued','disarmed','cancelled'):
                self.parent.legacy.disarm(watch,reason or 'Owned sender lifetime ended with unknown effect')
        if not self.parent.in_flight.get(rid):self.parent.legacy.drained(rid)
        self.parent.admissions.notify_all(); self.parent.wake.set()
        return True

    def leave(self,token,holder):
        with self.parent.admissions:
            row=self.rows.get(token)
            if row is None:return {'released':False}
            if row['holder']!=holder:raise VqroError('Admission lease belongs to another actual caller.','forbidden')
            expired=time.monotonic()>=row['expires']
            return {'released':self._remove(token,expired,
                'A send to this agent did not report back before its lease expired; restart disarmed.')}

    def reap(self,*,now=None,alive_authors=None):
        now=time.monotonic() if now is None else now
        with self.parent.admissions:
            for token,row in list(self.rows.items()):
                disconnected=(alive_authors is not None and row['holder'].startswith('client:') and row['holder'] not in alive_authors)
                if now>=row['expires'] or disconnected:
                    self._remove(token,True,'A send to this agent did not report back; restart disarmed. Sends are reopened, not proven drained.')

    def monitor(self):
        # Lifecycle bookkeeping only, never a quiet interval or restart evidence.
        while True:
            with self.parent.lock:
                if not self.rows:self.monitor_started=False; return
            try:
                clients=self.ext.vqro.call('client.list',{}).get('clients')
                if isinstance(clients,list):self.reap(alive_authors={row.get('author') for row in clients})
            except Exception:
                pass  # independent bounded deadline timers still release every holder
            time.sleep(1)
