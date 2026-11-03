from load import runner as r
import subprocess as sp,time,httpx,psutil
from pathlib import Path
r.out=r.out/'repeat';r.out.mkdir(exist_ok=True)
def idle():
 good=0;end=time.monotonic()+120
 while good<3 and time.monotonic()<end:
  x=psutil.cpu_percent(interval=1);good=good+1 if x<30 else 0
 if good<3:raise RuntimeError('machine busy')
if __name__=='__main__':
 r.ddl(f'CREATE DATABASE {r.key}')
 try:
  for mod,args in [('scripts.init_db',[]),('scripts.seed',['work'])]:sp.run([r.sys.executable,'-m',mod,*args],env=r.envdb(r.key),check=True)
  srv=sp.Popen([r.sys.executable,'-m','uvicorn','app.main:app','--port','8082'],env=r.envdb(r.key),stdout=sp.DEVNULL,stderr=sp.DEVNULL)
  try:
   for i in range(80):
    try:
     if httpx.get('http://127.0.0.1:8082/api/me').status_code==401:break
    except httpx.HTTPError:pass
    time.sleep(.3)
   with (r.out/'smoke.log').open('w') as f:sp.run([r.exe,'run','--quiet','load/smoke.js'],env=r.envdb(r.key),stdout=f,stderr=sp.STDOUT,check=True)
  finally:
   procs=r.tree(psutil.Process(srv.pid))
   for proc in reversed(procs):proc.kill()
   psutil.wait_procs(procs,timeout=8)
  if '--smoke-only' not in r.sys.argv:
   for rate in (1,2,8,16):idle();r.run('mixed',rate)
 finally:r.ddl(f'DROP DATABASE {r.key} WITH (FORCE)')

