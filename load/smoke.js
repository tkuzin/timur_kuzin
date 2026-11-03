import http from 'k6/http';
import {check} from 'k6';
export const options={vus:1,iterations:1,thresholds:{checks:['rate==1']}};
export default function(){
 const url=__ENV.URL||'http://127.0.0.1:8082';
 const post=(p,b,status=200)=>http.post(url+p,JSON.stringify(b),{responseCallback:http.expectedStatuses(status),headers:{'Content-Type':'application/json'}});
 const login=post('/api/login',{username:'operator',password:__ENV.DEMO_PASSWORD||'timur-demo-2026'});
 check(login,{'operator signed in':r=>r.status===200&&r.json('username')==='operator'&&r.json('is_staff')===true});
 const card=http.get(url+'/api/tickets/2');
 check(card,{'ticket 2 is closed and has three comments':r=>r.status===200&&r.json('id')===2&&r.json('status')==='closed'&&r.json('comments').length===3});
 const summary=http.get(url+'/api/summary');
 check(summary,{'50000 tickets across ten categories':r=>r.status===200&&r.json('total')===50000&&r.json('categories').length===10&&r.json('categories').reduce((n,c)=>n+c.total,0)===50000});
 const reply=post('/api/tickets/2/comments',{body:'Smoke check'},409);
 check(reply,{'closed ticket rejects comment for the expected reason':r=>r.status===409&&r.json('detail')==='Переписка закрытой заявки завершена'});
}

