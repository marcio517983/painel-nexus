import {pbkdf2,randomBytes} from 'node:crypto';
import {promisify} from 'node:util';

// The demonstration condominium is a presentation fixture, not a simulator
// registration: it has a fixed identity, no usable gateway credential and its
// telemetry is generated here, on the server, only for this client. Physical
// clients keep rejecting simulated telemetry and simulation registrations keep
// being archived by the migrations.
export const DEMO_ID='00000000-0000-4000-8000-000000000001';
export const DEMO_TOKEN_HASH='demo-sem-gateway-fisico';
export const isDemo=c=>c?.demo===true;

const derive=promisify(pbkdf2);
const uuid=n=>'00000000-0000-4000-8000-'+String(n).padStart(12,'0');
export const DEMO_NODES={vehicles:uuid(11),pedestrians:uuid(12),hall:uuid(13),pump:uuid(14)};

async function demoUser(n,name,email,role,doors,password){
 const salt=randomBytes(16).toString('hex');
 const hash=(await derive(password,salt,100000,32,'sha256')).toString('hex');
 return{id:uuid(n),name,email,role,salt,hash,active:true,doors,expires:0};
}

// Returns the seed configuration plus the one-time presentation password. The
// password is only returned to the Master who creates/restores the demo; only
// its PBKDF2 hash is stored, like every other user.
export async function demoSeed(now){
 const password='Demo-'+randomBytes(6).toString('base64url')+'!7';
 const gates=[DEMO_NODES.vehicles,DEMO_NODES.pedestrians,DEMO_NODES.hall];
 const config={
  id:DEMO_ID,demo:true,demoStartedAt:now,
  name:'Residencial Demonstração',address:'Endereço fictício para apresentação',
  retention:30,allowInvites:true,
  hardware:{profile:'devkit-hub',board:'esp32-devkit'},
  nodes:[
   {id:DEMO_NODES.vehicles,name:'Portão de veículos',type:'gate',accessKind:'veiculos',transport:'local',board:'esp32-devkit',channel:1,enabled:true,pulseMs:1000,reed:true},
   {id:DEMO_NODES.pedestrians,name:'Portão de pedestres',type:'gate',accessKind:'pedestres',transport:'local',board:'esp32-devkit',channel:2,enabled:true,pulseMs:1000,reed:true},
   {id:DEMO_NODES.hall,name:'Porta do hall',type:'gate',accessKind:'hall',transport:'radio',board:'esp32-devkit',mac:'02:00:00:00:00:01',channel:1,enabled:true,pulseMs:1000,reed:true},
   {id:DEMO_NODES.pump,name:'Monitor da bomba',type:'water',accessKind:'agua',transport:'local',board:'esp32-devkit',channel:1,enabled:true,pulseMs:1000,reed:false}
  ],
  users:[
   await demoUser(21,'Síndica Demonstração','sindico@demo.invalid','sindico',gates,password),
   await demoUser(22,'Moradora Demonstração','moradora@demo.invalid','morador',gates,password),
   await demoUser(23,'Morador Demonstração','morador@demo.invalid','morador',[DEMO_NODES.pedestrians,DEMO_NODES.hall],password)
  ]
 };
 return{config,password};
}

// Deterministic-enough fictional telemetry: derived from the seed time so the
// pump counters only move forward and tests can pin the clock. A gate that was
// just actuated in the demo stays "not closed" for a few seconds, mirroring a
// real reed, through the override stored in the telemetry column.
export function demoTelemetry(config,now,stored={}){
 const elapsed=Math.max(0,now-(config.demoStartedAt||now));
 const cycle=600,phase=elapsed%cycle,running=phase<180;
 const cycles=42+Math.floor(elapsed/cycle)+(running?1:0);
 const runtimeSeconds=42*180+Math.floor(elapsed/cycle)*180+(running?phase:180);
 const openUntil=stored?.demoOpenUntil||{};
 const nodes=(config.nodes||[]).map(n=>{
  if(n.type==='water')return{id:n.id,online:true,state:-1,level:72,pump:running?1:0,boot:1,cycles,runtimeSeconds,counterEpoch:'de'.repeat(16)};
  const open=Number(openUntil[n.id])>now;
  return{id:n.id,online:n.enabled!==false,state:open?1:0,level:-1,pump:-1,boot:1,cycles:null,runtimeSeconds:null};
 });
 return{
  nodes,firmware:'devkit-hub@demo',
  health:{rssi:-54-(Math.floor(elapsed/60)%5),heapFree:118000,heapMin:94000,heapBlock:76000,uptimeSec:elapsed,resetReason:1,demo:true},
  demo:true
 };
}

// A demo command is never claimable by a gateway (the demo client refuses
// gateway authentication outright). It completes as a simulated execution a
// couple of seconds after creation so the queued -> executed flow, including
// the history event, can be presented exactly like a physical one.
export async function settleDemoCommands(db,clientId,now){
 const rows=(await db.prepare("SELECT * FROM commands WHERE client_id=? AND status='queued' AND created<=?").bind(clientId,now-2).all()).results;
 for(const cmd of rows){
  const changed=await db.prepare("UPDATE commands SET status='executed',result=? WHERE id=? AND status='queued' RETURNING id")
   .bind('Pulso simulado concluído; nenhum equipamento real foi acionado',cmd.id).first();
  if(!changed)continue;
  await db.prepare('INSERT INTO events VALUES(?,?,?,?,?,?,?)')
   .bind(crypto.randomUUID(),clientId,now,cmd.actor,'Acionamento (demonstração)',cmd.device_id,'Pulso simulado concluído; nenhum equipamento real foi acionado').run();
  const row=await db.prepare('SELECT telemetry FROM clients WHERE id=?').bind(clientId).first();
  let telemetry={};try{telemetry=JSON.parse(row?.telemetry||'{}');}catch{telemetry={};}
  telemetry.demoOpenUntil={...(telemetry.demoOpenUntil||{}),[cmd.device_id]:now+12};
  await db.prepare('UPDATE clients SET telemetry=? WHERE id=?').bind(JSON.stringify(telemetry),clientId).run();
 }
 return rows.length;
}
