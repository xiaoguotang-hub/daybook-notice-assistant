"""The HTTP loop supervises exited threads. Never duplicate live workers."""
import logging
import time
from .maintenance import Maintenance
from .reminders import ReminderWorker
from .worker import SyncWorker


class Supervisor:
    def __init__(self,ctx,service,reminders,maintenance):
        self.ctx,self.service=ctx,service
        self.reminders,self.maintenance=reminders,maintenance
        self.restarts={}
        self.next_check=0

    def check(self):
        now=time.monotonic()
        if now<self.next_check:
            return
        self.next_check=now+15
        ctx=self.ctx
        for kind,worker in (("同步",ctx.worker),("提醒",self.reminders),("自检",self.maintenance)):
            if worker is None or worker.is_alive():
                continue
            attempts=[t for t in self.restarts.get(kind,[]) if now-t<3600]
            if len(attempts)>=3:
                ctx.runtime.update(last_error=kind+"线程反复退出，已暂停恢复，请检查日志")
                continue
            self.restarts[kind]=attempts+[now]
            logging.warning("worker_restart type=%s attempt=%d",kind,len(attempts)+1)
            try:
                if kind=="同步":
                    new=SyncWorker(ctx.store,self.service,ctx.runtime)
                    new.manual_only=True
                    ctx.worker=self.maintenance.worker=new
                elif kind=="提醒":
                    new=ReminderWorker(ctx.store)
                    self.reminders=self.maintenance.reminders=new
                else:
                    new=Maintenance(ctx.store,ctx.runtime,ctx.worker,self.reminders,ctx.settings)
                    self.maintenance=new
                new.start()
            except Exception as exc:
                logging.error("worker_restart_failed type=%s",type(exc).__name__)
