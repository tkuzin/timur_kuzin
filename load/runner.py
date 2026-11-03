"""Run from repository root. Only databases created by this invocation are removed."""
import os,sys,time,json,subprocess as sp,shutil,statistics as st,math,uuid,csv
from pathlib import Path
from datetime import datetime
import psutil,httpx
from sqlalchemy import create_engine,text
from app.db import engine
root=Path.cwd(); out=root/'artifacts/stage2';out.mkdir(parents=True,exist_ok=True)
exe=os.getenv('K6') or shutil.which('k6') or str(next((root/'.local/tools').rglob('k6.exe')))
admin=create_engine(engine.url.set(database='postgres'),isolation_level='AUTOCOMMIT')
key='timur_kuzin_s2_'+uuid.uuid4().hex[:8]
def ddl(s):
 with admin.connect() as c:c.exec_driver_sql(s)
def envdb(name):return dict(os.environ,DATABASE_URL=engine.url.set(database=name).render_as_string(hide_password=False))
def stamp(s):return datetime.fromisoformat(s.replace('Z','+00:00')).timestamp()
def tree(p):return [p]+p.children(recursive=True)
def run(mode,rate,workers=1,profile=False):
 name=key+'_trial';tag=f'{mode}-{rate}-{workers}'+('-profile' if profile else '')
 ddl(f'CREATE DATABASE {name} TEMPLATE {key}')
 env=envdb(name); env.update(MODE=mode,RATE=str(rate),URL='http://127.0.0.1:8082',K6_NO_USAGE_REPORT='true')
 logs=(out/(tag+'-server.log')).open('w'); server=sp.Popen([sys.executable,'-m','uvicorn','app.main:app','--port','8082','--workers',str(workers)],env=env,stdout=logs,stderr=logs)
 try:
  for i in range(120):
   try:
    if httpx.get(env['URL']+'/api/me',timeout=1).status_code==401:break
   except httpx.HTTPError:pass
   time.sleep(.25)
  else:raise RuntimeError('startup')
  pg=psutil.Process(int((root/'.local/pgdata/postmaster.pid').read_text().splitlines()[0])); app=psutil.Process(server.pid)
  raw=root/'.local'/('k6-'+tag+'.json'); logfile=(out/(tag+'-k6.log')).open('w')
  counters={}; rows=[];spy=None
  def sample(t):
   row=[round(t,2)];now=time.monotonic()
   for pool in [tree(app),tree(pg)]:
    cpu=rss=0
    for proc in pool:
     try:
      times=proc.cpu_times();total=times.user+times.system;last=counters.get(proc.pid,(total,now));cpu+=(total-last[0])*100/max(.001,now-last[1]);counters[proc.pid]=(total,now);rss+=proc.memory_info().rss
     except psutil.Error:pass
    row.extend([round(cpu,1),round(rss/1048576,1)])
   with admin.connect() as c:n,a=c.execute(text("select count(*),count(*) filter(where state='active') from pg_stat_activity where datname=:db"),dict(db=name)).one()
   row.extend([n,a]);rows.append(row)
  sample(-1);time.sleep(1);sample(0)
  start=time.monotonic();k=sp.Popen([exe,'run','--quiet','--out','json='+str(raw),'load/test.js'],env=env,stdout=logfile,stderr=logfile)
  while k.poll() is None:
   t=time.monotonic()-start;sample(t)
   if profile and spy is None and t>=4:
    pid=tree(app)[-1].pid
    spy=sp.Popen([str(Path(sys.executable).parent/'py-spy.exe'),'record','--pid',str(pid),'--rate','50','--duration','18','--format','raw','--output',str(out/'profile.txt')],stdout=logfile,stderr=logfile)
   time.sleep(1)
  if spy is not None:spy.wait()
  logfile.close()
  with (out/(tag+'-resources.csv')).open('w',newline='') as f:
   w=csv.writer(f);w.writerow(['s','app_cpu','app_MiB','db_cpu','db_MiB','connections','active']);w.writerows(rows)
  vals=[];drops=err=0;codes={};events=[]
  for line in raw.open(encoding='utf8'):
   r=json.loads(line)
   if r['type']!='Point':continue
   m=r['metric'];x=r['data'];v=x['value']
   if m=='operation_ms':vals.append(v);events.append((stamp(x['time']),v,x['tags']['op']))
   if m=='dropped_iterations':drops+=v
   if m=='operation_errors':err+=v
   if m=='operations':sc=x['tags']['status'];codes[sc]=codes.get(sc,0)+1
  if not vals:raise RuntimeError(tag+' no results; see log')
  with (out/(tag+'-requests.csv')).open('w',newline='') as f:
   w=csv.writer(f);w.writerow(['epoch','ms','operation']);w.writerows(events)
  vals.sort();ix=.95*(len(vals)-1);p95=vals[int(ix)]+(ix-int(ix))*(vals[math.ceil(ix)]-vals[int(ix)])
  elapsed=max(30,max(t for t,v,o in events)-min(t-v/1000 for t,v,o in events))
  res=dict(tag=tag,rate=rate,n=len(vals),med=st.median(vals),p95=p95,max=max(vals),err=100*err/len(vals),drop=int(drops),actual=len(vals)/elapsed,codes=codes,passed=p95<500 and err/len(vals)<.01)
  (out/(tag+'.json')).write_text(json.dumps(res,indent=2));print(res,flush=True)
  return res
 finally:
  group=tree(psutil.Process(server.pid))
  for p in reversed(group):
   try:p.kill()
   except psutil.NoSuchProcess:pass
  psutil.wait_procs(group,timeout=8);logs.close()
  ddl(f'DROP DATABASE {name} WITH (FORCE)')
if __name__=='__main__':
 ddl(f'CREATE DATABASE {key}')
 try:
  for mod,args in [('scripts.init_db',[]),('scripts.seed',['work'])]:sp.run([sys.executable,'-m',mod,*args],env=envdb(key),check=True)
  e=create_engine(engine.url.set(database=key))
  with e.connect() as c:
   plans=[]
   for sql in ['SELECT count(*) FROM timur_kuzin.tickets WHERE status=\'new\' AND category_id=1','SELECT * FROM timur_kuzin.tickets ORDER BY created_at DESC,id DESC LIMIT 20','SELECT * FROM timur_kuzin.comments WHERE ticket_id=1']:
    plans.append(sql+'\n'+'\n'.join(c.exec_driver_sql('EXPLAIN (ANALYZE,BUFFERS) '+sql).scalars()))
   (out/'plans.txt').write_text('\n\n'.join(plans))
  e.dispose()
  for rate in [1,2,4,8,16,32,64,128]:
   mixed=run('mixed',rate)
   if not mixed['passed']:break
  knee=rate
  for rate in [1,2,4,8]:
   h=run('heavy',rate)
   if rate>=4 and h['drop']:break
  run('heavy',max(1,round(h['actual'])),profile=True)
  run('mixed',knee,workers=2)
 finally:ddl(f'DROP DATABASE {key} WITH (FORCE)')
