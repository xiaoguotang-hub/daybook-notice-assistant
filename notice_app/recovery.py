"""Local recovery page. Publish only a user-selected verified copy."""
import os
import secrets
import shutil
import sqlite3
from contextlib import closing
from http.server import BaseHTTPRequestHandler,HTTPServer
from urllib.parse import parse_qs
from uuid import uuid4
from .backup import backup_dir_for, BACKUP_NAME_RE, validate
from .store import Store


def restore_file(path,name):
    if not BACKUP_NAME_RE.fullmatch(name):
        raise ValueError("无效备份")
    source=backup_dir_for(path)/name
    if not source.is_file() or source.is_symlink():
        raise ValueError("备份不存在")
    archive=path.parent/("damaged-"+uuid4().hex)
    archive.mkdir()
    temp=archive/"checked.sqlite3"
    with closing(sqlite3.connect(source.as_uri()+"?mode=ro",uri=True)) as src, closing(sqlite3.connect(temp)) as dest:
        src.backup(dest)
        validate(dest)
        dest.execute("PRAGMA journal_mode=DELETE")
    with closing(Store(temp)) as trial:
        trial.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    for suffix in ("","-wal","-shm","-journal"):
        f=path.with_name(path.name+suffix)
        if f.exists():
            shutil.copy2(f,archive/f.name)
    moved=[]
    try:
        for suffix in ("-wal","-shm","-journal"):
            f=path.with_name(path.name+suffix)
            if f.exists():
                target=archive/("old"+suffix)
                os.replace(f,target)
                moved.append((target,f))
        os.replace(temp,path)
    except Exception:
        for saved,f in reversed(moved):
            os.replace(saved,f)
        raise
    return archive


def recovery_mode(path,port):
    lock=Store.__new__(Store)
    lock.path=path
    lock._acquire_instance_lock()
    token=secrets.token_urlsafe(30)
    try:
        class Recovery(BaseHTTPRequestHandler):
            def reply(self,body,status=200):
                self.send_response(status)
                self.send_header("Content-Type","text/html;charset=utf-8")
                self.send_header("Cache-Control","no-store")
                self.send_header("Content-Security-Policy","default-src 'none'; form-action 'self'; frame-ancestors 'none'")
                self.end_headers()
                self.wfile.write(("<meta charset=utf-8><title>通知助手恢复</title>"+body).encode())

            def local(self):
                host=self.headers.get("Host")
                return host in (f"127.0.0.1:{port}",f"localhost:{port}") and self.headers.get("Origin","http://"+host)=="http://"+host

            def do_GET(self):
                if not self.local():
                    return self.reply("仅限本机",403)
                options=[]
                for f in sorted(backup_dir_for(path).glob("*.sqlite3"),reverse=True):
                    if not BACKUP_NAME_RE.fullmatch(f.name):
                        continue
                    try:
                        with closing(sqlite3.connect(f.as_uri()+"?mode=ro",uri=True)) as db:
                            validate(db)
                    except Exception:
                        continue
                    options.append(f'<option>{f.name}</option>')
                if not options:
                    return self.reply("数据库无法打开，未找到可验证的备份。原库已保留，助手已暂停。")
                self.reply('<h2>通知助手恢复模式</h2>数据库无法正常打开。将保留损坏文件，恢复后请刷新网页。'
                           f'<form method=post><input type=hidden name=token value="{token}"><select name=name>'
                           +''.join(options)+'</select><button>确认恢复所选备份</button></form>')

            def do_POST(self):
                if not self.local() or self.headers.get("Sec-Fetch-Site")=="cross-site":
                    return self.reply("仅限本机",403)
                try:
                    size=int(self.headers.get("Content-Length","0"))
                    if not 0<size<1024:
                        raise ValueError()
                    body=parse_qs(self.rfile.read(size).decode())
                    if body.get("token")!=[token]:
                        return self.reply("请刷新后重试",403)
                    restore_file(path,body["name"][0])
                except Exception:
                    return self.reply("恢复失败，未启用所选备份，请检查空间或选择其他快照。",400)
                self.server.restored=True
                self.reply("恢复完成，请刷新页面。同步等待手动启动。")

        with HTTPServer(("127.0.0.1",port),Recovery) as server:
            server.restored=False
            while not server.restored:
                server.handle_request()
    finally:
        lock._release_instance_lock()
