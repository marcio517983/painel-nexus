import {test} from 'node:test';import assert from 'node:assert/strict';import{DatabaseSync}from'node:sqlite';import{readFileSync}from'node:fs';
import{handle}from'../server/core.mjs';import{application}from'../server/application.mjs';import{passwordHash}from'../server/auth.mjs';import{DEMO_ID}from'../server/demo.mjs';
function env(){const sqlite=new DatabaseSync(':memory:');for(const n of ['001','002','003','004'])sqlite.exec(readFileSync(new URL('../migrations/'+n+'.sql',import.meta.url),'utf8').replaceAll('--> statement-breakpoint',''));return{sqlite,DB:{prepare(sql){return{bind(...args){return{async first(){return sqlite.prepare(sql).get(...args)||null;},async all(){return{results:sqlite.prepare(sql).all(...args)};},async run(){return sqlite.prepare(sql).run(...args);}};}};}},BUCKET:{async put(){},async get(){return null;}},SITE_SERVICE_TOKEN:'test-service-only',NEXUS_ORIGIN:'https://nexus.test',NEXUS_ADMIN_EMAIL:'admin@example.test',NEXUS_ADMIN_SALT:'a'.repeat(32)};}
async function call(e,path,method='GET',body,headers={}){const r=await handle(new Request('https://nexus.test/api/v1'+path,{method,headers:{Origin:'https://nexus.test','oai-authenticated-user-id':'owner','oai-authenticated-user-email':'admin@example.test','Content-Type':'application/json',...headers},body:body===undefined?undefined:JSON.stringify(body)}),e);return{status:r.status,data:await r.json()};}
async function app(e,path,method='GET',body,cookie=''){const r=await application(new Request('https://nexus.test'+path,{method,headers:{Origin:'https://nexus.test','Content-Type':'application/json',cookie},body:body===undefined?undefined:JSON.stringify(body)}),e);return{status:r.status,data:await r.json(),cookie:r.headers.get('set-cookie')?.split(';')[0]};}
async function seed(e){const r=await call(e,'/clients/demo','POST',{});assert.equal(r.status,201);return r.data;}
const now=()=>Math.floor(Date.now()/1000);

test('demonstração é criada uma vez, restaurada sob demanda e não vaza hashes',async()=>{
 const e=env(),first=await seed(e);
 assert.equal(first.client.id,DEMO_ID);assert.equal(first.client.demo,true);assert.equal(first.client.online,true);
 assert.equal(first.client.allowInvites,true);assert.equal(first.client.nodes.length,4);assert.equal(first.client.users.length,3);
 assert.equal(JSON.stringify(first).includes('"hash"'),false);assert.ok(first.demoPassword.length>=12);
 const again=await call(e,'/clients/demo','POST',{});
 assert.equal(again.status,200);assert.equal(again.data.created,false);assert.equal(again.data.demoPassword,undefined);
 assert.equal(e.sqlite.prepare('SELECT COUNT(*) AS n FROM clients').get().n,1);
 const gate=first.client.nodes[0];
 const cmd=await call(e,'/clients/'+DEMO_ID+'/commands','POST',{deviceId:gate.id});assert.equal(cmd.status,202);
 const restored=await call(e,'/clients/demo','POST',{restore:true});
 assert.equal(restored.status,200);assert.equal(restored.data.restored,true);assert.notEqual(restored.data.demoPassword,first.demoPassword);
 assert.equal(e.sqlite.prepare('SELECT COUNT(*) AS n FROM commands WHERE client_id=?').get(DEMO_ID).n,0);
 assert.equal(e.sqlite.prepare('SELECT COUNT(*) AS n FROM clients').get().n,1);
});

test('demonstração não aceita gateway, credenciais nem canais físicos; cliente real segue recusando simulação',async()=>{
 const e=env();await seed(e);
 for(const token of ['qualquer','a'.repeat(64)])
  assert.equal((await call(e,'/gateway/poll','POST',{nodes:[]},{'X-Gateway-Id':DEMO_ID,Authorization:'Bearer '+token})).status,409);
 assert.equal((await call(e,'/clients/'+DEMO_ID+'/credentials','POST',{confirm:true})).status,409);
 assert.equal((await call(e,'/clients/'+DEMO_ID+'/nodes','POST',{name:'X',type:'gate',transport:'local',channel:3})).status,409);
 assert.equal((await call(e,'/clients','POST',{name:'Fake',address:'X',demo:true})).status,409);
 assert.equal((await call(e,'/clients','POST',{name:'Sim',address:'X',simulation:true})).status,409);
 const real=(await call(e,'/clients','POST',{name:'Real',address:'Rua'})).data;
 const poll=await call(e,'/gateway/poll','POST',{applied:1,nodes:[],simulated:true},{'X-Gateway-Id':real.client.id,Authorization:'Bearer '+real.gatewayToken});
 assert.equal(poll.status,409);
 // Migração que arquiva simulações não arquiva a demonstração.
 e.sqlite.exec(readFileSync(new URL('../migrations/003.sql',import.meta.url),'utf8'));
 const clients=(await call(e,'/clients')).data.clients;
 assert.ok(clients.some(c=>c.id===DEMO_ID&&c.demo===true));
 assert.equal(e.sqlite.prepare('SELECT token_hash FROM clients WHERE id=?').get(DEMO_ID).token_hash,'demo-sem-gateway-fisico');
});

test('comando da demonstração conclui como simulado, gera histórico e mostra reed aberto',async()=>{
 const e=env(),demo=await seed(e),gate=demo.client.nodes[0];
 const cmd=await call(e,'/clients/'+DEMO_ID+'/commands','POST',{deviceId:gate.id});
 assert.equal(cmd.status,202);assert.equal(cmd.data.demo,true);
 assert.equal((await call(e,'/clients/'+DEMO_ID+'/commands/'+cmd.data.commandId)).data.status,'queued');
 e.sqlite.prepare('UPDATE commands SET created=? WHERE id=?').run(now()-3,cmd.data.commandId);
 const done=await call(e,'/clients/'+DEMO_ID+'/commands/'+cmd.data.commandId);
 assert.equal(done.data.status,'executed');assert.match(done.data.result,/nenhum equipamento real/);
 const clients=(await call(e,'/clients')).data.clients,shown=clients.find(c=>c.id===DEMO_ID);
 assert.equal(shown.telemetry.nodes.find(n=>n.id===gate.id).state,1);
 assert.equal(shown.alerts.length,0);
 const events=(await call(e,'/clients/'+DEMO_ID+'/events')).data.events;
 assert.ok(events.some(x=>x.action==='Acionamento (demonstração)'&&x.deviceName===gate.name));
 const pump=shown.telemetry.nodes.find(n=>n.cycles!==null);
 assert.ok(pump.cycles>=42&&pump.runtimeSeconds>0);
});

test('síndico da demonstração entra, convida visitante e visitante aciona só o fictício',async()=>{
 const e=env();e.NEXUS_ADMIN_HASH=await passwordHash('master-password-test',e.NEXUS_ADMIN_SALT);
 const owner=(await app(e,'/api/auth/login','POST',{email:'admin@example.test',password:'master-password-test'})).cookie;
 const demo=(await app(e,'/api/v1/clients/demo','POST',{},owner)).data;
 const login=await app(e,'/api/auth/login','POST',{email:'sindico@demo.invalid',password:demo.demoPassword,central:DEMO_ID});
 assert.equal(login.status,200);
 const dash=await app(e,'/api/resident/dashboard?central='+DEMO_ID,'GET',undefined,login.cookie);
 assert.equal(dash.data.demo,true);assert.equal(dash.data.physical,false);assert.equal(dash.data.devices.length,3);assert.equal(dash.data.water.length,1);
 const gate=dash.data.devices[0];
 const invite=await app(e,'/api/resident/invites?central='+DEMO_ID,'POST',{name:'Visitante Demo',cpf:'52998224725',expires:now()+3600,doors:[gate.id]},login.cookie);
 assert.equal(invite.status,201);
 const visitor=await app(e,'/api/auth/invite','POST',{token:invite.data.url.split('#')[1],central:DEMO_ID,cpf:'52998224725',vehicle:{model:'Fiat Argo',plate:'ABC1D23',color:'Prata'}});
 assert.equal(visitor.status,200);
 const requestId=crypto.randomUUID();
 const cmd=await app(e,'/api/resident/commands?central='+DEMO_ID,'POST',{deviceId:gate.id,requestId},visitor.cookie);
 assert.equal(cmd.status,202);assert.equal(cmd.data.demo,true);
 e.sqlite.prepare('UPDATE commands SET created=? WHERE id=?').run(now()-3,requestId);
 const done=await app(e,'/api/resident/commands/'+requestId+'?central='+DEMO_ID,'GET',undefined,visitor.cookie);
 assert.equal(done.data.status,'executed');
 // Síndico da demonstração não cria/restaura demonstração nem vê outros clientes.
 assert.equal((await app(e,'/api/v1/clients/demo','POST',{restore:true},login.cookie)).status,403);
 assert.deepEqual((await app(e,'/api/v1/clients','GET',undefined,login.cookie)).data.clients.map(c=>c.id),[DEMO_ID]);
});

test('poll grava saúde sanitizada, tolera firmware antigo e deriva alertas',async()=>{
 const e=env(),real=(await call(e,'/clients','POST',{name:'Real',address:'Rua',profile:'devkit-hub'})).data,cid=real.client.id;
 await call(e,'/clients/'+cid+'/nodes','POST',{name:'Portão',type:'gate',transport:'local',channel:1,board:'esp32-devkit',reed:true});
 await call(e,'/clients/'+cid+'/nodes','POST',{name:'Hall',type:'gate',transport:'radio',board:'esp32-devkit',mac:'AA:BB:CC:DD:EE:01',channel:1});
 const nodes=(await call(e,'/clients')).data.clients[0].nodes;
 const poll=(body)=>call(e,'/gateway/poll','POST',{applied:1,profile:'devkit-hub',...body},{'X-Gateway-Id':cid,Authorization:'Bearer '+real.gatewayToken});
 assert.equal((await poll({nodes:[{id:nodes[0].id,online:true,state:1}],health:{rssi:-86,heapFree:90000,heapMin:50000,heapBlock:20000,uptimeSec:7200,resetReason:3,evil:'x'}})).status,200);
 let shown=(await call(e,'/clients')).data.clients[0];
 assert.deepEqual(shown.telemetry.health,{rssi:-86,heapFree:90000,heapMin:50000,heapBlock:20000,uptimeSec:7200,resetReason:3});
 const kinds=shown.alerts.map(a=>a.kind);
 for(const kind of ['node-offline','gate-open','weak-signal','low-heap'])assert.ok(kinds.includes(kind),kind);
 e.sqlite.prepare("INSERT INTO commands VALUES(?,?,?,?,?,?,?,?)").run(crypto.randomUUID(),cid,nodes[0].id,'Master',now(),now()+8,'unknown','');
 shown=(await call(e,'/clients')).data.clients[0];
 assert.ok(shown.alerts.some(a=>a.kind==='unconfirmed'));
 assert.equal((await poll({nodes:[]})).status,200); // firmware antigo, sem health
 shown=(await call(e,'/clients')).data.clients[0];
 assert.equal(shown.telemetry.health,null);
 e.sqlite.prepare('UPDATE clients SET seen=? WHERE id=?').run(now()-600,cid);
 shown=(await call(e,'/clients')).data.clients[0];
 assert.ok(shown.alerts.some(a=>a.kind==='offline'));
});

test('retorno da central gera um evento e limpeza de eventos respeita o intervalo',async()=>{
 const e=env(),real=(await call(e,'/clients','POST',{name:'Real',address:'Rua'})).data,cid=real.client.id;
 const poll=()=>call(e,'/gateway/poll','POST',{applied:1,nodes:[]},{'X-Gateway-Id':cid,Authorization:'Bearer '+real.gatewayToken});
 await poll();
 const oldEvent=crypto.randomUUID();
 e.sqlite.prepare('INSERT INTO events VALUES(?,?,?,?,?,?,?)').run(oldEvent,cid,now()-40*86400,'Central','Antigo','Central','expirado');
 // Limpeza recente registrada: poll não apaga de novo.
 const telemetry=JSON.parse(e.sqlite.prepare('SELECT telemetry FROM clients WHERE id=?').get(cid).telemetry);
 telemetry.cleanupAt=now();e.sqlite.prepare('UPDATE clients SET telemetry=? WHERE id=?').run(JSON.stringify(telemetry),cid);
 await poll();
 assert.ok(e.sqlite.prepare('SELECT id FROM events WHERE id=?').get(oldEvent));
 // Ausência relevante: um evento de retorno, sem spam no poll seguinte.
 e.sqlite.prepare('UPDATE clients SET seen=? WHERE id=?').run(now()-900,cid);
 await poll();await poll();
 const returns=e.sqlite.prepare("SELECT COUNT(*) AS n FROM events WHERE client_id=? AND action='Conexão'").get(cid).n;
 assert.equal(returns,1);
 // Intervalo vencido: limpeza volta a acontecer.
 const t2=JSON.parse(e.sqlite.prepare('SELECT telemetry FROM clients WHERE id=?').get(cid).telemetry);
 t2.cleanupAt=now()-7200;e.sqlite.prepare('UPDATE clients SET telemetry=? WHERE id=?').run(JSON.stringify(t2),cid);
 await poll();
 assert.equal(e.sqlite.prepare('SELECT id FROM events WHERE id=?').get(oldEvent),undefined);
});

test('/health reflete a versão do package.json',async()=>{
 const e=env(),pkg=JSON.parse(readFileSync(new URL('../package.json',import.meta.url),'utf8'));
 const r=await call(e,'/health');
 assert.equal(r.data.version,pkg.version);
});
