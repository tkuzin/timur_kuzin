import http from 'k6/http';
import exec from 'k6/execution';
import {Trend,Rate,Counter} from 'k6/metrics';
const ms=new Trend('operation_ms',true), errors=new Rate('operation_errors'), done=new Counter('operations');
const mode=__ENV.MODE||'mixed', url=__ENV.URL||'http://127.0.0.1:8082';
const vus=Number(__ENV.VUS||(mode==='heavy'?4:32));
export const options={scenarios:{load:{executor:'constant-arrival-rate',rate:Number(__ENV.RATE||1),timeUnit:'1s',duration:__ENV.DURATION||'30s',preAllocatedVUs:vus,maxVUs:vus,gracefulStop:'45s'}},thresholds:{operation_ms:['p(95)<500'],operation_errors:['rate<0.01']},summaryTrendStats:['med','p(95)','max']};
export function setup(){
 const r=http.post(url+'/api/login',JSON.stringify({username:'operator',password:__ENV.DEMO_PASSWORD||'timur-demo-2026'}),{headers:{'Content-Type':'application/json'}});
 if(r.status!==200||!r.cookies.session)throw Error('login '+r.status);
 return r.cookies.session[0].value;
}
export default function(cookie){
 const i=exec.scenario.iterationInTest, slot=(i*37+7)%100, id=1+(i*71)%49998;
 let method='GET',path,body=null,name,ok=[200];
 if(mode==='heavy'||slot===99){name='summary';path='/summary';}
 else if(slot<26){name='list';path='/tickets?page=1&size=20';}
 else if(slot<40){name='filter';path='/tickets?status=new&category_id=1';}
 else if(slot<70){name='detail';path='/tickets/'+id;}
 else if(slot<75){name='me';path='/me';}
 else if(slot<80){name='categories';path='/categories';}
 else if(slot<85){name='create';path='/tickets';method='POST';body={title:'timur_kuzin load',body:'Контрольная заявка',category_id:1};ok=[201];}
 else if(slot<91){name='status';path='/tickets/'+(3*(1+i%16000))+'/status';method='PATCH';body={status:'in_progress'};ok=[200,409];}
 else{name='comment';path='/tickets/'+id+'/comments';method='POST';body={body:'Уточнение по обращению'};ok=[201,409];}
 const r=http.request(method,url+'/api'+path,body?JSON.stringify(body):null,{headers:{Cookie:'session='+cookie,'Content-Type':'application/json'},tags:{name:name},responseCallback:http.expectedStatuses(...ok)});
 const bad=!ok.includes(r.status);ms.add(r.timings.duration,{op:name});errors.add(bad,{op:name});done.add(1,{op:name,status:String(r.status)});
 if(bad)console.error(name+' '+r.status+' '+r.body.slice(0,180));
}
