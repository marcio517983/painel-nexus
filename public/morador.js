function accessLabel(name){
 const clean=String(name||'').replace(/\s*[·:—-]?\s*GPIO\s*\d+\b/gi,'').trim();
 if(/^Portão 1$/i.test(clean))return 'Portão de veículos';
 if(/^Portão 2$/i.test(clean))return 'Portão de pedestres';
 return clean||'Portão';
}
function accessIcon(name){
 const key=name.normalize('NFD').replace(/[\u0300-\u036f]/g,'').toLowerCase();
 const paths=/hall|porta\b/.test(key)?'<path d="M6 21V3h12v18M3 21h18M14 12h.01"/>':/pedestre/.test(key)?'<circle cx="13" cy="4" r="2"/><path d="m7 21 3-7 3 3v4M10 14l2-7 3 4h4M7 11l3-3"/>':'<path d="m5 11 2-5h10l2 5M4 11h16v7H4zM7 18v3m10-3v3M7 14h.01M17 14h.01"/>';
 const icon=document.createElement('span');icon.className='access-icon';icon.setAttribute('aria-hidden','true');icon.innerHTML='<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">'+paths+'</svg>';return icon;
}
const $=s=>document.querySelector(s);let central=new URLSearchParams(location.search).get('central')||(()=>{try{return localStorage.getItem('nexus:lastCentral')||''}catch{return ''}})();let snapshot=null,busy=false,selected=null;
const position=s=>({0:'Fechado',1:'Aberto / não fechado',2:'Entre os fins de curso',3:'Falha: dois sensores ativos'})[s]||'Posição não monitorada';
function notice(s,error=false){$('#notice').textContent=s;$('#notice').className=error?'error':'';}
async function api(path,body){const r=await fetch('/api/resident/'+path+'?central='+encodeURIComponent(central),{method:body?'POST':'GET',credentials:'same-origin',cache:'no-store',headers:{'Content-Type':'application/json'},body:body?JSON.stringify(body):undefined});const d=await r.json();if(!r.ok){const e=Error(d.message||'Não foi possível consultar a central.');e.status=r.status;throw e}return d;}
function render(d){snapshot=d;renderExtras(d);if(d.role!=='sindico'){$('#history').hidden=true;$('#events').replaceChildren()}$('#hello').textContent='Olá, '+d.name+'.';$('#client').textContent=d.client.name+' · Acesso remoto';$('#connection').textContent=d.online?'Central online':'Central sem conexão';$('#connection').className='badge '+(d.online?'online':'offline');$('#access').hidden=false;$('#devices').replaceChildren();for(const n of d.devices){const card=document.createElement('article');card.className='device';const title=document.createElement('h3');const label=accessLabel(n.name);title.append(accessIcon(label),document.createTextNode(label));const state=document.createElement('p');state.className='resident-relay';state.textContent=n.enabled===false?'Acionamento desabilitado':n.online?'Relé disponível':'Relé sem comunicação';const known=d.online===true&&(n.state===0||n.state===1);const status=document.createElement('div');status.className='resident-position';status.dataset.state=known?(n.state===0?'closed':'open'):'unknown';card.dataset.position=status.dataset.state;const dot=document.createElement('span');dot.className='resident-led';dot.setAttribute('aria-hidden','true');const statusText=document.createElement('span');statusText.textContent=known?position(n.state):'Posição indisponível';status.append(dot,statusText);const b=document.createElement('button');b.className='primary';b.textContent='Acionar';b.disabled=n.enabled===false||!n.online||busy;b.onclick=()=>{selected=n;$('#confirm-name').textContent=label;$('#confirm-text').textContent='Enviar um pulso físico para este acesso? Confira se a passagem está livre.';$('#confirm').returnValue='cancel';$('#confirm').showModal()};card.append(title,status,state,b);$('#devices').append(card)}if(!d.devices.length)$('#devices').textContent='Nenhum portão liberado. Solicite autorização à administração.';}
async function refresh(){if(busy||$('#confirm').open)return;try{render(await api('dashboard'))}catch(e){snapshot=null;$('#access').hidden=true;$('#history').hidden=true;$('#water').hidden=true;$('#invites').hidden=true;$('#resident-invite-shortcut').hidden=true;$('#hello').textContent=e.status===403?'Acesso não autorizado':'Conexão indisponível';$('#client').textContent=e.status===403?'Confira seu cadastro com a administração.':'Não foi possível consultar o Master. Nenhum acionamento confirmado.';$('#connection').textContent='Sem autorização confirmada';$('#connection').className='badge offline';notice(e.message,true);if(e.status===401){const a=document.createElement('a');a.href='/?central='+encodeURIComponent(central);a.textContent='Entrar com minha conta';$('#notice').append(document.createElement('br'),a)}}}
async function logs(){if(snapshot?.role!=='sindico'){$('#history').hidden=true;$('#events').replaceChildren();return}try{const d=await api('logs');$('#history').hidden=false;$('#events').replaceChildren();for(const e of d.events){const row=document.createElement('div');row.className='event';const t=document.createElement('small');t.textContent=new Date(e.at*1000).toLocaleString('pt-BR',{timeZone:'America/Sao_Paulo'});const msg=document.createElement('span');msg.textContent=(e.actorName||'Pessoa não identificada')+' · '+(e.deviceName||'Acesso não identificado')+' · '+e.action+' · '+e.result;row.append(t,msg);$('#events').append(row)}if(!d.events.length)$('#events').textContent='Sem acionamentos online registrados.'}catch{}}
$('#confirm').addEventListener('close',async()=>{if($('#confirm').returnValue!=='send'||!selected||busy)return;const device=selected;busy=true;render(snapshot);let posted=false;try{const requestId=crypto.randomUUID();const result=await api('commands',{deviceId:device.id,requestId});posted=true;notice('Comando aceito. Aguardando confirmação do equipamento…');let finished=false;for(let i=0;i<12;i++){await new Promise(r=>setTimeout(r,1500));const r=await api('commands/'+result.commandId);if(['queued','sent'].includes(r.status))continue;finished=true;notice(r.status==='executed'?'Equipamento confirmou o pulso. Consulte a posição do portão.':r.result||'Sem confirmação de execução. Confira o estado antes de repetir.',r.status!=='executed');break}if(!finished)notice('Sem confirmação. Confira o estado antes de repetir.',true)}catch(e){notice((posted?'A confirmação não pôde ser consultada. Confira o portão. ':'' )+e.message,true)}finally{busy=false;await refresh();await logs()}});
$('#central-form').onsubmit=e=>{e.preventDefault();location.href='/?central='+encodeURIComponent($('#central').value.trim())};$('#refresh').onclick=logs;
async function initializeResidentPage(){
 try{
  // Never trust a stale query parameter or a different Preview's localStorage
  // to select the resident's tenant. Derive it from the authenticated session.
  const response=await fetch('/api/auth/me',{credentials:'same-origin',cache:'no-store'});
  if(!response.ok){
   $('#access').hidden=true;
   $('#hello').textContent=response.status===401?'Entre na sua conta NexusMaster':'Não foi possível verificar sua sessão';
   $('#client').textContent='Abra o login desta versão de testes e entre novamente.';
   const a=document.createElement('a');a.href='/';a.textContent='Entrar no NexusMaster';
   $('#notice').replaceChildren(a);
   return;
  }
  const {user}=await response.json();
  if(!user?.clientId||!['morador','sindico'].includes(user.role)){
   $('#access').hidden=true;
   $('#hello').textContent='Conta sem perfil de morador';
   $('#client').textContent='Entre com o usuário morador do condomínio de testes. A conta Master não possui acesso direto ao painel do morador.';
   const a=document.createElement('a');a.href='/';a.textContent='Trocar de conta';$('#notice').replaceChildren(a);
   return;
  }
  central=user.clientId;
  try{localStorage.setItem('nexus:lastCentral',central)}catch{}
  const url=new URL(location.href);
  if(url.searchParams.get('central')!==central){
   url.searchParams.set('central',central);
   history.replaceState(null,'',url.pathname+url.search);
  }
  await refresh();if(snapshot)await logs();
  setInterval(refresh,5000);
 }catch(e){
  $('#access').hidden=true;
  $('#hello').textContent='Falha ao verificar o acesso';
  notice('Não foi possível consultar a sessão. Abra a versão atualizada pelo mesmo navegador e tente novamente.',true);
 }
}
initializeResidentPage();

function renderExtras(d){
 $('#water').hidden=d.role!=='sindico';$('#water-devices').replaceChildren();for(const n of d.water||[]){const p=document.createElement('p');p.textContent=n.name+' · '+(!n.online?'Sem comunicação':`Nível: ${n.level>=0?n.level+'%':'não informado'} · Bomba: ${n.pump===1?'ligada':n.pump===0?'desligada':'não informado'} · Ciclos: ${Number.isFinite(n.cycles)?n.cycles:'não informado'} · Horas: ${Number.isFinite(n.runtimeSeconds)?(n.runtimeSeconds/3600).toFixed(1):'não informado'}`);$('#water-devices').append(p)}if(d.client?.id==='controws-demo-5casas'&&d.role==='sindico'){const p=document.createElement('p');p.textContent='Alarme de falha da bomba (GPIO35): aguardando integração ao firmware; não existe medição ativa.';$('#water-devices').append(p)}
 $('#invites').hidden=!d.allowInvites||!['morador','sindico'].includes(d.role);$('#resident-invite-shortcut').hidden=$('#invites').hidden;
 // Preserve a visitor form being filled during the five-second dashboard refresh.
 const fingerprint=JSON.stringify(d.devices.map(n=>[n.id,n.name]));if($('#invite-doors').dataset.fingerprint!==fingerprint){$('#invite-doors').replaceChildren();const legend=document.createElement('legend');legend.textContent='Acessos liberados';$('#invite-doors').append(legend);for(const n of d.devices){const l=document.createElement('label'),i=document.createElement('input');i.type='checkbox';i.name='doors';i.value=n.id;i.style.width='auto';l.append(i,document.createTextNode(' '+accessLabel(n.name)));$('#invite-doors').append(l)}$('#invite-doors').dataset.fingerprint=fingerprint;}
 if(!$('#invites').hidden&&!$('#invite-list').dataset.loaded){$('#invite-list').dataset.loaded='1';loadInvites()}
}
async function loadInvites(){try{const d=await api('invites');$('#invite-list').replaceChildren();for(const v of d.invites){const row=document.createElement('p'),b=document.createElement('button');row.textContent=v.name+' · '+new Date(v.expires*1000).toLocaleString('pt-BR')+' · '+(v.expires<=Date.now()/1000?'Expirado':!v.active?'Revogado':v.legacy?'Recrie este convite com CPF':v.verified?'Confirmado':'Aguardando confirmação do CPF')+(v.vehicle?' · '+v.vehicle.model+' · '+v.vehicle.plate+' · '+v.vehicle.color:'')+' ';if(v.active){b.textContent='Revogar';b.onclick=async()=>{try{const r=await fetch('/api/resident/invites/'+encodeURIComponent(v.id)+'?central='+encodeURIComponent(central),{method:'DELETE'});if(!r.ok)throw Error('Não foi possível revogar.');await loadInvites()}catch(e){notice(e.message,true)}};row.append(b)}$('#invite-list').append(row)}}catch(e){notice(e.message,true)}}
$('#invite-form').onsubmit=async e=>{e.preventDefault();const f=new FormData(e.target),b=e.target.querySelector('button');b.disabled=true;try{const d=await api('invites',{name:f.get('name'),cpf:f.get('cpf'),expires:Math.floor(new Date(f.get('expires')).getTime()/1000),doors:f.getAll('doors')});const a=document.createElement('a');a.href=d.url;a.textContent='Abrir convite';a.rel='noreferrer';const copy=document.createElement('button');copy.type='button';copy.textContent='Copiar link';copy.onclick=async()=>{try{await navigator.clipboard.writeText(d.url);copy.textContent='Link copiado'}catch{copy.textContent='Toque e segure no link para copiar'}};$('#invite-result').replaceChildren(document.createTextNode('Envie este convite ao visitante: '),a,document.createTextNode(' '),copy);e.target.reset();await loadInvites()}catch(e){$('#invite-result').textContent=e.message}finally{b.disabled=false}};
