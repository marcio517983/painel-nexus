// Supervision helpers: board health reported by the central on each poll and
// alerts derived from state the server already has. Alerts are panel-only;
// nothing here sends external notifications.
const int=(v,min,max)=>Number.isInteger(v)&&v>=min&&v<=max?v:null;

// Tolerates old firmware (no health object) and drops anything out of range
// instead of rejecting the whole poll: supervision must never block commands.
export function sanitizeHealth(h){
 if(!h||typeof h!=='object')return null;
 const health={
  rssi:int(h.rssi,-120,0),
  heapFree:int(h.heapFree,0,16000000),
  heapMin:int(h.heapMin,0,16000000),
  heapBlock:int(h.heapBlock,0,16000000),
  uptimeSec:int(h.uptimeSec,0,2147483647),
  resetReason:int(h.resetReason,0,32)
 };
 return Object.values(health).some(v=>v!==null)?health:null;
}

export const ONLINE_WINDOW_SEC=15;
export const RETURN_EVENT_AFTER_SEC=300;
export const EVENT_CLEANUP_INTERVAL_SEC=3600;

// Derived, current-state alerts for the Master panel. `unconfirmed` is the
// count of recent commands that ended without confirmation.
export function clientAlerts(c,now,unconfirmed=0){
 const alerts=[];
 if(c.demo===true)return alerts;
 if(!c.seen)alerts.push({kind:'never-seen',level:'warn',message:'Central ainda não fez o primeiro contato.'});
 else if(now-c.seen>=ONLINE_WINDOW_SEC)alerts.push({kind:'offline',level:'error',message:'Central offline; último contato há '+Math.max(1,Math.round((now-c.seen)/60))+' min.'});
 if(c.online){
  for(const n of c.nodes||[]){
   if(n.enabled===false)continue;
   const t=c.telemetry?.nodes?.find(x=>x.id===n.id);
   if(!t?.online)alerts.push({kind:'node-offline',level:'warn',deviceId:n.id,message:(n.transport==='radio'?'Escravo sem comunicação: ':'Acesso sem telemetria: ')+n.name+'.'});
   else if(n.type==='gate'&&t.state===1)alerts.push({kind:'gate-open',level:'warn',deviceId:n.id,message:'Aberto / não fechado agora: '+n.name+'.'});
  }
  const h=c.telemetry?.health;
  if(h?.rssi!==null&&h?.rssi!==undefined&&h.rssi<-80)alerts.push({kind:'weak-signal',level:'warn',message:'Sinal Wi-Fi fraco na central ('+h.rssi+' dBm).'});
  if(h?.heapBlock!==null&&h?.heapBlock!==undefined&&h.heapBlock<32768)alerts.push({kind:'low-heap',level:'warn',message:'Memória contígua baixa na central ('+Math.round(h.heapBlock/1024)+' KB).'});
 }
 if(unconfirmed>0)alerts.push({kind:'unconfirmed',level:'warn',message:unconfirmed+(unconfirmed===1?' comando recente sem confirmação.':' comandos recentes sem confirmação.')});
 return alerts;
}
