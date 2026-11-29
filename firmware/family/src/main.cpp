#include <Arduino.h>
#include "console.h"
#include <WiFi.h>
#include <WiFiClientSecure.h>
#include <HTTPClient.h>
#include <LittleFS.h>
#include <Preferences.h>
#include <ArduinoJson.h>
#include <esp_https_server.h>
#include <ESPmDNS.h>
#include <mbedtls/base64.h>
#include <mbedtls/pk.h>
#include <esp_idf_version.h>
#include <time.h>
#include <sys/time.h>
#include "protocol.h"
#include "trust_roots.h"
#include "assets.h"
#include "cloud_memory.h"
#include "cloud_response.h"
#include <freertos/timers.h>
constexpr const char* VERSION="1.1.5";
struct Peer {String id;uint8_t mac[6],key[16];uint32_t boot=0,seq=0,seen=0;int state=-1,level=-1,pump=-1;String pending,pendingActor;uint32_t pendingAt=0;};
struct Rx {uint8_t mac[6];NxPacket p;};
struct Session {String token,userId,csrf,credential;uint32_t until=0;};
Peer peers[6];int peerCount=0;Session sessions[2];QueueHandle_t radioQueue;SemaphoreHandle_t mu;Preferences prefs;
DynamicJsonDocument provision(8192),config(48000),results(4096),events(8192);uint32_t revision=0;bool ready=false;volatile bool dirty=false;String ca,serverCert,serverKey;httpd_handle_t server=nullptr;uint32_t failedLogins=0,loginWindow=0;bool localTimeTrusted=false;
struct Lock {Lock(){xSemaphoreTake(mu,portMAX_DELAY);}~Lock(){xSemaphoreGive(mu);}};
String readFile(const char*path){File f=LittleFS.open(path);return f?f.readString():String();}
void storeConfig(){String s;serializeJson(config,s);prefs.putString("config",s);prefs.putUInt("revision",revision);prefs.putBool("dirty",dirty);}
void localEvent(const String&a,const String&act,const String&dev,const String&res){auto es=events.as<JsonArray>();if(es.size()>=30)es.remove(0);JsonObject e=es.createNestedObject();e["actor"]=a;e["action"]=act;e["device"]=dev;e["result"]=res;e["at"]=time(nullptr);File f=LittleFS.open("/audit.ndjson","a");if(f){String line;serializeJson(e,line);f.println(line);if(f.size()>65536){f.close();LittleFS.remove("/audit-old.ndjson");LittleFS.rename("/audit.ndjson","/audit-old.ndjson");}}}
void receive(const uint8_t*mac,const uint8_t*raw,int len){if(len!=sizeof(NxPacket))return;Rx rx;memcpy(rx.mac,mac,6);memcpy(&rx.p,raw,len);if(rx.p.magic!=NX_MAGIC||rx.p.version!=1)return;for(int i=0;i<peerCount;i++)if(!memcmp(mac,peers[i].mac,6)&&nxVerify(rx.p,peers[i].key)){xQueueSend(radioQueue,&rx,0);break;}}
JsonObject findUser(const String&id){for(JsonObject u:config["users"].as<JsonArray>())if(u["id"].as<String>()==id)return u;return JsonObject();}
bool validUser(JsonObject u){if(u.isNull()||!u["active"].as<bool>())return false;if(u["role"]=="visitante"){if(!localTimeTrusted||time(nullptr)<1700000000)return false;return u["expires"].as<long>()>time(nullptr);}return true;}
bool allowed(JsonObject u,const String&node){if(!validUser(u))return false;bool gate=false;for(JsonObject n:config["nodes"].as<JsonArray>())if(n["id"].as<String>()==node&&n["type"]=="gate"&&n["enabled"]!=false)gate=true;if(!gate)return false;if(u["role"]=="sindico")return true;for(JsonVariant d:u["doors"].as<JsonArray>())if(d.as<String>()==node)return true;return false;}
#include "physical_io.h"
#include "hub_radio.h"
String relayCommand[CHANNELS],relayActor[CHANNELS],relayDevice[CHANNELS];
JsonObject findNode(const String&node){for(JsonObject n:config["nodes"].as<JsonArray>())if(n["id"].as<String>()==node)return n;return JsonObject();}
int localChannel(const String&node){auto n=findNode(node);if(n.isNull()||n["transport"]!="local"||n["type"]!="gate")return -1;int ch=n["channel"]|0;return ch>=1&&ch<=CHANNELS?ch-1:-1;}
bool pulse(const String&node,const String&cmd,const String&actor,uint32_t expires=0){auto n=findNode(node);if(!ready||n.isNull()||n["enabled"]==false)return false;if(n["transport"]!="local"){
#if NX_HUB
return hubPulse(n,cmd,actor,expires);
#else
return false;
#endif
}int ch=localChannel(node);if(ch<0||relayCommand[ch].length()||!startOutput(ch,cmd,n["pulseMs"]|1000))return false;relayCommand[ch]=cmd;relayActor[ch]=actor;relayDevice[ch]=node;localEvent(actor,"Comando",node,"Pulso local iniciado; aguardando fim");return true;}
String header(httpd_req_t*r,const char*k){size_t n=httpd_req_get_hdr_value_len(r,k);if(!n||n>512)return "";char b[514];if(httpd_req_get_hdr_value_str(r,k,b,sizeof(b))!=ESP_OK)return "";return String(b);}
esp_err_t reply(httpd_req_t*r,const String&body,int status=200){const char*s=status==200?"200 OK":status==202?"202 Accepted":status==401?"401 Unauthorized":status==403?"403 Forbidden":status==409?"409 Conflict":"400 Bad Request";httpd_resp_set_status(r,s);httpd_resp_set_type(r,"application/json");httpd_resp_set_hdr(r,"Cache-Control","no-store");httpd_resp_set_hdr(r,"X-Content-Type-Options","nosniff");return httpd_resp_send(r,body.c_str(),body.length());}
esp_err_t error(httpd_req_t*r,const String&s,int status=400){DynamicJsonDocument d(512);d["message"]=s;String out;serializeJson(d,out);return reply(r,out,status);}
Session* sessionFor(httpd_req_t*r){String cookie=header(r,"Cookie");for(auto&s:sessions)if(s.token.length()&&(int32_t)(millis()-s.until)<0&&cookie.indexOf("nexus="+s.token)>=0&&validUser(findUser(s.userId))&&s.credential==findUser(s.userId)["hash"].as<String>())return &s;return nullptr;}
bool originOK(httpd_req_t*r){String o=header(r,"Origin"),h=header(r,"Host");return o=="https://"+h;}
esp_err_t web(httpd_req_t*r){String path=r->uri;int qi=path.indexOf('?');if(qi>=0)path=path.substring(0,qi);
if(!path.startsWith("/api/")){String file=path=="/"?"/index.html":path;if(file.indexOf("..")>=0||!(file=="/index.html"||file=="/local.js"||file=="/style.css"))return httpd_resp_send_err(r,HTTPD_404_NOT_FOUND,"Not found");const char* asset=file=="/index.html"?LOCAL_HTML:file=="/local.js"?LOCAL_JS:LOCAL_CSS;httpd_resp_set_type(r,file.endsWith(".js")?"text/javascript":file.endsWith(".css")?"text/css":"text/html");return httpd_resp_send(r,asset,HTTPD_RESP_USE_STRLEN);}

if(r->method!=HTTP_GET&&!originOK(r))return error(r,"Origem inválida",403);DynamicJsonDocument b(8192);if(r->method!=HTTP_GET){if(r->content_len<=0||r->content_len>8000)return error(r,"Corpo inválido");String raw;raw.reserve(r->content_len);char buf[512];int left=r->content_len;while(left){int n=httpd_req_recv(r,buf,min(left,512));if(n<=0)return ESP_FAIL;raw.concat(buf,n);left-=n;}if(deserializeJson(b,raw))return error(r,"JSON inválido");}
Lock lock;
if(path=="/api/v1/auth/login"&&r->method==HTTP_POST){if(millis()-loginWindow>60000){loginWindow=millis();failedLogins=0;}if(failedLogins>=5)return error(r,"Muitas tentativas; aguarde um minuto",403);String email=b["email"]|"",password=b["password"]|"";if(password.length()>1024)return error(r,"Credenciais inválidas",401);JsonObject found;for(JsonObject u:config["users"].as<JsonArray>())if(u["email"].as<String>()==email)found=u;failedLogins++;if(!validUser(found)||!passwordCheck(password,found["salt"].as<String>(),found["hash"].as<String>()))return error(r,"Credenciais inválidas",401);Session* slot=nullptr;for(auto&s:sessions)if(!s.token.length()||(int32_t)(millis()-s.until)>=0){slot=&s;break;}if(!slot)return error(r,"Limite de sessões atingido",409);slot->token=randomToken();slot->csrf=randomToken();slot->userId=found["id"].as<String>();slot->credential=found["hash"].as<String>();slot->until=millis()+3600000;String cookie="nexus="+slot->token+"; HttpOnly; Secure; SameSite=Strict; Path=/; Max-Age=3600";httpd_resp_set_hdr(r,"Set-Cookie",cookie.c_str());localEvent(found["name"],"Login","Local","Sessão iniciada");return reply(r,"{\"ok\":true}");}
if(path=="/api/v1/invites"||path=="/api/v1/auth/activate"||path=="/api/v1/auth/device")return error(r,"Use o portal online para convites",403);
Session*s=sessionFor(r);if(!s)return error(r,"Sessão inválida",401);JsonObject user=findUser(s->userId);if(r->method!=HTTP_GET&&header(r,"X-CSRF-Token")!=s->csrf)return error(r,"CSRF inválido",403);
if(path=="/api/v1/auth/logout"){s->token="";httpd_resp_set_hdr(r,"Set-Cookie","nexus=; HttpOnly; Secure; SameSite=Strict; Path=/; Max-Age=0");return reply(r,"{\"ok\":true}");}
if(path=="/api/v1/auth/session"){DynamicJsonDocument d(1024);d["user"]["id"]=user["id"];d["user"]["name"]=user["name"];d["user"]["role"]=user["role"];d["csrfToken"]=s->csrf;String out;serializeJson(d,out);return reply(r,out);}
if(path=="/api/v1/me/dashboard"){DynamicJsonDocument d(16384);d["client"]["name"]=config["name"];d["revision"]=revision;d["syncPending"]=dirty;JsonArray ns=d.createNestedArray("devices");for(JsonObject n:config["nodes"].as<JsonArray>()){bool admin=user["role"]=="sindico";String id=n["id"].as<String>();if(!admin&&!allowed(user,id))continue;JsonObject o=ns.createNestedObject();o["id"]=id;o["name"]=n["name"];o["type"]=n["type"];o["state"]=-1;o["level"]=-1;o["pump"]=-1;bool enabled=n["enabled"]!=false;if(n["transport"]=="local"){int local=localChannel(id);o["online"]=enabled&&(n["type"]=="water"?pumpEnabled:(local>=0&&bool(enabledMask&(1<<local))));if(n["type"]=="water")writePump(o);else if(n["reed"].as<bool>())o["state"]=reedState(localChannel(id));}else{auto*peer=hubPeer(n);bool on=enabled&&peer&&peer->seen&&millis()-peer->seen<7000;o["online"]=on;if(on){int ch=(n["channel"]|1)-1;o["online"]=n["type"]=="water"?peer->state.pump>=0:(ch>=0&&ch<4&&bool(peer->state.outputs&(1<<ch)));if(n["type"]=="gate"&&n["reed"].as<bool>()&&ch>=0&&ch<4)o["state"]=peer->state.states[ch];if(n["type"]=="water"){o["pump"]=peer->state.pump;o["cycles"]=peer->state.cycles;o["runtimeSeconds"]=peer->state.runtimeSeconds;}}}}

if(user["role"]=="sindico"){JsonArray us=d.createNestedArray("users");for(JsonObject u:config["users"].as<JsonArray>()){JsonObject v=us.createNestedObject();v["id"]=u["id"];v["name"]=u["name"];v["role"]=u["role"];v["active"]=u["active"];}}
String out;serializeJson(d,out);return reply(r,out);}
if(path=="/api/v1/access/commands"&&r->method==HTTP_POST){String node=b["deviceId"]|"",cmd=b["commandId"]|"";if(cmd.length()!=36||!allowed(user,node))return error(r,"Acesso negado",403);if(!pulse(node,cmd,user["name"]))return error(r,"Nó indisponível ou ocupado",409);DynamicJsonDocument d(256);d["commandId"]=cmd;d["status"]="sent";String out;serializeJson(d,out);return reply(r,out,202);}
if(path=="/api/v1/me/logs"&&r->method==HTTP_GET){if(user["role"]!="sindico")return error(r,"Sem permissão",403);DynamicJsonDocument d(20000);JsonArray list=d.createNestedArray("events");for(const char* fn:{"/audit-old.ndjson","/audit.ndjson"}){File f=LittleFS.open(fn);while(f&&f.available()){String line=f.readStringUntil('\n');DynamicJsonDocument ev(768);if(deserializeJson(ev,line))continue;if(user["role"]!="sindico"&&ev["actor"].as<String>()!=user["name"].as<String>())continue;long at=ev["at"]|0;if(!localTimeTrusted||at<1700000000||at<time(nullptr)-(config["retention"]|30)*86400L)continue;if(list.size()>=80)list.remove(0);list.add(ev.as<JsonObject>());}}String out;serializeJson(d,out);return reply(r,out);}
if((path=="/api/v1/admin/users"||path=="/api/v1/invites")&&r->method==HTTP_POST){bool visitor=path.endsWith("invites"),admin=user["role"]=="sindico";if(!admin&&(!visitor||user["role"]!="morador"||!config["allowInvites"].as<bool>()))return error(r,"Sem permissão",403);if(!visitor&&b["role"]!="morador")return error(r,"Somente moradores podem ser cadastrados localmente",403);JsonArray us=config["users"].as<JsonArray>();if(us.size()>=32)return error(r,"Limite de 32 pessoas atingido");String name=b["name"]|"",email=b["email"]|"",profile=visitor?"visitante":b["role"].as<String>();if(!name.length()||name.length()>70||!email.length()||email.length()>120||(profile!="morador"&&profile!="sindico"&&profile!="visitante"))return error(r,"Dados inválidos");for(JsonObject u:us)if(u["email"].as<String>()==email)return error(r,"E-mail já cadastrado");if(!b["doors"].is<JsonArray>())return error(r,"Selecione portões");for(JsonVariant door:b["doors"].as<JsonArray>())if(!allowed(user,door.as<String>()))return error(r,"Permissão de portão inválida",403);long expires=visitor?b["expires"].as<long>():0;if(visitor&&(!localTimeTrusted||expires<=time(nullptr)||expires>time(nullptr)+7*86400L))return error(r,"Validade inválida ou relógio não sincronizado");String secret=visitor?randomToken():"",salt=visitor?randomToken().substring(0,32):b["salt"].as<String>(),phash=visitor?sha(randomToken()):b["hash"].as<String>();if(salt.length()!=32||phash.length()!=64)return error(r,"Credencial inválida");JsonObject n=us.createNestedObject();String userId=randomToken().substring(0,32);n["id"]=userId;n["name"]=name;n["email"]=email;n["role"]=profile;n["active"]=true;n["expires"]=expires;n["doors"]=b["doors"];n["salt"]=salt;n["hash"]=phash;if(visitor)n["inviteHash"]=sha(secret);dirty=true;storeConfig();localEvent(user["name"],visitor?"Convite":"Cadastro",name,"Aplicado localmente; sincronização pendente");DynamicJsonDocument d(512);d["ok"]=true;if(visitor){d["userId"]=userId;d["token"]=secret;}String out;serializeJson(d,out);return reply(r,out);}
if(path=="/api/v1/admin/revoke"&&r->method==HTTP_POST){if(user["role"]!="sindico")return error(r,"Sem permissão",403);JsonObject u=findUser(b["userId"].as<String>());if(u.isNull()||u["role"]!="morador"||u["id"]==user["id"])return error(r,"Usuário inválido");u["active"]=false;dirty=true;storeConfig();localEvent(user["name"],"Revogação",u["name"],"Aplicada localmente; sincronização pendente");return reply(r,"{\"ok\":true}");}
return error(r,"Rota indisponível nesta versão");}
void startWeb(){serverCert=prefs.getString("portalCert","");serverKey=prefs.getString("portalKey","");if(!serverCert.length()||!serverKey.length()){Serial.println("HTTPS local opcional: execute ativar-portal.py. Sem fallback HTTP.");return;}httpd_ssl_config_t s=HTTPD_SSL_CONFIG_DEFAULT();s.httpd.uri_match_fn=httpd_uri_match_wildcard;s.httpd.max_uri_handlers=6;s.httpd.stack_size=12288;s.httpd.max_open_sockets=2;
#if ESP_IDF_VERSION_MAJOR >= 5
s.servercert=(const uint8_t*)serverCert.c_str();s.servercert_len=serverCert.length()+1;
#else
s.cacert_pem=(const uint8_t*)serverCert.c_str();s.cacert_len=serverCert.length()+1;
#endif
s.prvtkey_pem=(const uint8_t*)serverKey.c_str();s.prvtkey_len=serverKey.length()+1;if(httpd_ssl_start(&server,&s)!=ESP_OK){Serial.println("HTTPS server failed");return;}httpd_uri_t get={};get.uri="/*";get.method=HTTP_GET;get.handler=web;httpd_register_uri_handler(server,&get);httpd_uri_t post=get;post.method=HTTP_POST;httpd_register_uri_handler(server,&post);}
void configureHTTP(HTTPClient&h,WiFiClientSecure&tls,const String&path){tls.setCACert(ca.c_str());h.begin(tls,provision["cloudUrl"].as<String>()+"/api/v1"+path);h.setConnectTimeout(5000);h.setTimeout(8000);h.setFollowRedirects(HTTPC_DISABLE_FOLLOW_REDIRECTS);h.addHeader("Authorization","Bearer "+provision["gatewayToken"].as<String>());h.addHeader("X-Gateway-Id",provision["gatewayId"].as<String>());String svc=provision["serviceToken"]|"";if(svc.length())h.addHeader("OAI-Sites-Authorization","Bearer "+svc);}
void cloudTask(void*){while(true){if(WiFi.status()!=WL_CONNECTED||!ca.length()||time(nullptr)<1700000000){vTaskDelay(pdMS_TO_TICKS(2000));continue;}DynamicJsonDocument payload(dirty?48000:24000);String sentConfig;int sentResults=0,sentEvents=0;{Lock lock;payload["applied"]=revision;payload["firmware"]=String(NX_PROFILE)+"@"+VERSION;payload["profile"]=NX_PROFILE;JsonArray ns=payload.createNestedArray("nodes");for(JsonObject device:config["nodes"].as<JsonArray>()){String id=device["id"].as<String>();JsonObject n=ns.createNestedObject();n["id"]=id;n["state"]=-1;n["level"]=-1;n["pump"]=-1;if(device["transport"]=="local"){int ch=localChannel(id);n["online"]=device["type"]=="water"?pumpEnabled:(ch>=0&&bool(enabledMask&(1<<ch)));if(device["type"]=="water")writePump(n);else if(device["reed"].as<bool>())n["state"]=reedState(ch);}else{auto*p=hubPeer(device);bool online=p&&p->seen&&millis()-p->seen<7000;n["online"]=online;if(online){int ch=(device["channel"]|1)-1;n["online"]=device["type"]=="water"?p->state.pump>=0:(ch>=0&&ch<4&&bool(p->state.outputs&(1<<ch)));if(device["type"]=="gate"&&device["reed"].as<bool>()&&ch>=0&&ch<4)n["state"]=p->state.states[ch];if(device["type"]=="water"){n["pump"]=p->state.pump;n["cycles"]=p->state.cycles;n["runtimeSeconds"]=p->state.runtimeSeconds;n["counterEpoch"]=p->state.counterEpoch;}}}}
payload["results"]=results.as<JsonArray>();payload["events"]=events.as<JsonArray>();sentResults=results.size();sentEvents=events.size();if(dirty){payload["localConfig"]=config.as<JsonObject>();payload["baseRevision"]=revision;serializeJson(config,sentConfig);}}
if(payload.overflowed()){Serial.println("MEMORIA: JSON de envio excedeu a capacidade; sem novo comando");vTaskDelay(pdMS_TO_TICKS(4000));continue;}
String raw;size_t rawSize=measureJson(payload);if(!raw.reserve(rawSize+1)||serializeJson(payload,raw)!=rawSize){Serial.println("MEMORIA: falha ao serializar envio");vTaskDelay(pdMS_TO_TICKS(4000));continue;}
// Release the outgoing JSON pool before TLS, keeping only the serialized bytes.
payload=DynamicJsonDocument(0);
if(!cloudMemoryReady(ESP.getFreeHeap(),ESP.getMaxAllocHeap())){Serial.printf("MEMORIA: TLS adiado | heap=%u | maxBlock=%u\n",ESP.getFreeHeap(),ESP.getMaxAllocHeap());vTaskDelay(pdMS_TO_TICKS(4000));continue;}
WiFiClientSecure tls;HTTPClient h;configureHTTP(h,tls,"/gateway/poll");h.addHeader("Content-Type","application/json");int code=h.POST(raw);raw=String();String response;
if(code==200){CloudResponse incoming;int expected=h.getSize();if(expected<=int(CloudResponse::LIMIT)&&(expected<=0||incoming.reserve(expected))){int received=h.writeToStream(&incoming);if(received>=0&&!incoming.failed&&(expected<0||received==expected))response=std::move(incoming.body);}}
// Close TLS before reserving the response JSON pool: their peaks must not overlap.
h.end();tls.stop();Serial.printf("HTTPS %d | heap=%u | minHeap=%u | maxBlock=%u\n",code,ESP.getFreeHeap(),ESP.getMinFreeHeap(),ESP.getMaxAllocHeap());
if(code==200){if(!response.length()){Serial.println("CLOUD_ERROR: resposta incompleta ou maior que 32 KB; comandos nao processados");vTaskDelay(pdMS_TO_TICKS(4000));continue;}uint32_t responseCapacity=cloudResponseCapacity(ESP.getMaxAllocHeap());if(!responseCapacity){Serial.println("MEMORIA: sem bloco para resposta; comandos nao processados");vTaskDelay(pdMS_TO_TICKS(4000));continue;}DynamicJsonDocument d(responseCapacity);
if(d.capacity()==0){
 Serial.printf("MEMORIA: alocacao do JSON recusada | planejada=%u | heap=%u | maxBlock=%u; sem comandos\\n",responseCapacity,ESP.getFreeHeap(),ESP.getMaxAllocHeap());
 vTaskDelay(pdMS_TO_TICKS(4000));continue;
}
auto parseError=deserializeJson(d,response);response=String();if(!parseError&&!d.overflowed()){long serverTime=d["serverTime"]|0;if(serverTime>1700000000){struct timeval tv={serverTime,0};settimeofday(&tv,nullptr);localTimeTrusted=true;}{Lock lock;for(int i=0;i<sentResults&&results.size();i++)results.as<JsonArray>().remove(0);for(int i=0;i<sentEvents&&events.size();i++)events.as<JsonArray>().remove(0);String current;if(dirty)serializeJson(config,current);bool newerLocal=dirty&&(!sentConfig.length()||current!=sentConfig);if(newerLocal){if(d["localApplied"].as<bool>())revision=d["revision"]|revision;storeConfig();}else if(d["configConflict"].as<bool>()){localEvent("Central","Sincronização","Configuração","Conflito: nuvem mudou; alteração local preservada");}else if(d["config"].is<JsonObject>()){if(measureJson(d["config"])>22000){Serial.println("CONFIG_ERROR: configuracao excede limite");continue;}config.set(d["config"]);if(config.overflowed()){ready=false;Serial.println("CONFIG_ERROR: memoria insuficiente; reinicie");}revision=d["revision"]|revision;dirty=false;storeConfig();}else if(d["localApplied"].as<bool>()){revision=d["revision"]|revision;dirty=false;storeConfig();}
Serial.printf("CLOUD_OK: resposta validada | revision=%u | jsonPool=%u\n",revision,responseCapacity);for(JsonObject cmd:d["commands"].as<JsonArray>()){String cid=cmd["id"]|"",node=cmd["deviceId"]|"";bool gate=false;for(JsonObject n:config["nodes"].as<JsonArray>())if(n["id"].as<String>()==node&&n["type"]=="gate"&&n["enabled"]!=false)gate=true;bool fresh=localTimeTrusted&&(cmd["revision"]|revision)==revision&&cmd["expires"].as<long>()>time(nullptr)&&cmd["expires"].as<long>()<=time(nullptr)+10;if(!gate||!fresh||!pulse(node,cid,cmd["actor"]|"Master",cmd["expires"].as<uint32_t>())){auto rr=results.as<JsonArray>().createNestedObject();rr["id"]=cid;rr["status"]="failed";rr["message"]="Central rejected: expired, offline or busy";}}}
// OTA disabled: USB packages are target-specific.
}else{Serial.printf("CLOUD_ERROR: JSON invalido ou sem memoria (%s) | jsonPool=%u | capacity=%u\n",parseError.c_str(),responseCapacity,unsigned(d.capacity()));}}vTaskDelay(pdMS_TO_TICKS(4000));}}

String serialBuffer;
bool validCloudTarget(const String& url){
 if(url=="https://painel-nexus-nexus-iot.vercel.app")return true;
 const String prefix="https://painel-nexus-nexus-";
 const String suffix="-controws-iot.vercel.app";
 if(url.length()>160||!url.startsWith(prefix)||!url.endsWith(suffix))return false;
 String middle=url.substring(prefix.length(),url.length()-suffix.length());
 if(!middle.length()||middle.length()>80)return false;
 for(size_t i=0;i<middle.length();i++){char ch=middle[i];if(!((ch>='a'&&ch<='z')||(ch>='0'&&ch<='9')||ch=='-'))return false;}
 return true;
}
bool validGatewayId(const String& id){
 if(!id.length()||id.length()>64)return false;
 for(size_t i=0;i<id.length();i++){char ch=id[i];if(!((ch>='a'&&ch<='z')||(ch>='A'&&ch<='Z')||(ch>='0'&&ch<='9')||ch=='-'||ch=='_'))return false;}
 return true;
}
bool validGatewayToken(const String& token){
 if(token.length()!=64)return false;
 for(size_t i=0;i<token.length();i++){char ch=token[i];if(!((ch>='a'&&ch<='f')||(ch>='A'&&ch<='F')||(ch>='0'&&ch<='9')))return false;}
 return true;
}
bool validProvision(JsonVariant d){
 return validCloudTarget(d["cloudUrl"].as<String>())&&validGatewayId(d["gatewayId"].as<String>())
  &&validGatewayToken(d["gatewayToken"].as<String>())&&d["profile"]==NX_PROFILE
  &&d["wifiSsid"].as<String>().length()>0&&d["wifiPassword"].is<String>();
}
void readSerial(){while(Serial.available()){char c=Serial.read();if(c=='\r')continue;if(c!='\n'){if(serialBuffer.length()<8192)serialBuffer+=c;else serialBuffer="";continue;}
 if(serialBuffer=="INFO"){DynamicJsonDocument d(512);d["profile"]=NX_PROFILE;d["mac"]=WiFi.macAddress();d["channel"]=WiFi.status()==WL_CONNECTED?WiFi.channel():0;String out;serializeJson(d,out);Serial.println("INFO "+out);}
 else if(serialBuffer.startsWith("PAIR_CENTRAL ")){
#if NX_HUB
 DynamicJsonDocument input(512),radio(4096);uint8_t m[6],k[16];if(deserializeJson(input,serialBuffer.substring(13))||!parseMac(input["mac"].as<String>(),m)||!unhex(input["lmk"].as<String>(),k,16)||WiFi.status()!=WL_CONNECTED)Serial.println("PAIR_ERROR");else{deserializeJson(radio,prefs.getString("radio","{}"));if(!radio["pmk"].is<String>())radio["pmk"]=randomToken().substring(0,32);JsonArray peers=radio["peers"].is<JsonArray>()?radio["peers"].as<JsonArray>():radio.createNestedArray("peers");JsonObject peer;for(JsonObject x:peers)if(x["mac"]==input["mac"])peer=x;if(peer.isNull()&&peers.size()<6)peer=peers.createNestedObject();if(peer.isNull())Serial.println("PAIR_ERROR: limite de escravos");else{peer["mac"]=input["mac"];peer["lmk"]=input["lmk"];String saved;serializeJson(radio,saved);prefs.putString("radio",saved);DynamicJsonDocument out(512);out["pmk"]=radio["pmk"];out["centralMac"]=WiFi.macAddress();out["channel"]=WiFi.channel();String raw;serializeJson(out,raw);Serial.println("PAIR_READY "+raw);Serial.flush();delay(200);ESP.restart();}}
#else
 Serial.println("PAIR_ERROR: firmware sem suporte a escravos");
#endif
 }
 else if(serialBuffer.startsWith("CONFIG ")){
  DynamicJsonDocument d(4096);
  DeserializationError parseErr=deserializeJson(d,serialBuffer.substring(7));
  if(parseErr)Serial.println("CONFIG_ERROR: JSON de configuracao invalido");
  else if(!validCloudTarget(d["cloudUrl"].as<String>()))Serial.println("CONFIG_ERROR: dominio HTTPS nao autorizado");
  else if(!validGatewayId(d["gatewayId"].as<String>()))Serial.println("CONFIG_ERROR: identificador da central invalido");
  else if(!validGatewayToken(d["gatewayToken"].as<String>()))Serial.println("CONFIG_ERROR: formato do token invalido");
  else if(d["profile"]!=NX_PROFILE)Serial.println("CONFIG_ERROR: perfil do firmware diferente");
  else if(!d["wifiSsid"].is<String>()||!d["wifiSsid"].as<String>().length()||!d["wifiPassword"].is<String>())Serial.println("CONFIG_ERROR: Wi-Fi ausente");
  else if(!physicalConfigValid(d.as<JsonVariant>()))Serial.println("CONFIG_ERROR: mascaras dos canais invalidas");
  else if(!physicalConfig(d.as<JsonVariant>()))Serial.println("CONFIG_ERROR: nao foi possivel salvar mascaras fisicas");
  else{String stored;serializeJson(d,stored);prefs.putString("provision",stored);prefs.remove("config");prefs.remove("revision");prefs.remove("dirty");Serial.println("CONFIG_OK");Serial.flush();delay(200);ESP.restart();}
 }
 else if(serialBuffer.startsWith("PORTAL ")){DynamicJsonDocument d(8192);if(!deserializeJson(d,serialBuffer.substring(7))&&d["cert"].as<String>().startsWith("-----BEGIN CERTIFICATE-----")&&d["key"].as<String>().startsWith("-----BEGIN PRIVATE KEY-----")){prefs.putString("portalCert",d["cert"].as<String>());prefs.putString("portalKey",d["key"].as<String>());Serial.println("PORTAL_SAVED");Serial.flush();delay(200);ESP.restart();}else Serial.println("PORTAL_ERROR");}
 else if(serialBuffer=="STATUS")Serial.printf("DEVKIT CENTRAL | IP=%s | heap=%u | minHeap=%u | maxBlock=%u\n",WiFi.localIP().toString().c_str(),ESP.getFreeHeap(),ESP.getMinFreeHeap(),ESP.getMaxAllocHeap());serialBuffer="";}}
void setup(){Serial.begin(115200);
 ioBegin();WiFi.mode(WIFI_STA);
 mu=xSemaphoreCreateMutex();results.to<JsonArray>();events.to<JsonArray>();prefs.begin("nx-central-v3",false);
 LittleFS.begin(true); // Dedicated standalone filesystem, only local audit records.
 if(deserializeJson(provision,prefs.getString("provision",""))||!validProvision(provision.as<JsonVariant>())){Serial.println("Aguardando configurar.py por USB. Rele desligado.");return;}
 deserializeJson(config,prefs.getString("config","{}"));revision=prefs.getUInt("revision",0);dirty=prefs.getBool("dirty",false);ca=String(NEXUS_ROOTS);
 WiFi.mode(WIFI_STA);WiFi.setAutoReconnect(true);WiFi.begin(provision["wifiSsid"]|"",provision["wifiPassword"]|"");configTime(0,0,"pool.ntp.org","time.cloudflare.com");MDNS.begin("nexus-local");hubBegin();startWeb();if(xTaskCreatePinnedToCore(cloudTask,"cloud",18000,nullptr,1,nullptr,0)!=pdPASS){Serial.println("MEMORIA: nao foi possivel iniciar a conexao; saidas desligadas");return;}ready=true;
 Serial.println("NEXUS CENTRAL 1.1.5 | quatro acionadores, quatro reeds, monitor de bomba");}
void loop(){static String lastIp;readSerial();ioTick();if(WiFi.status()==WL_CONNECTED&&lastIp!=WiFi.localIP().toString()){lastIp=WiFi.localIP().toString();Serial.println("WIFI_OK: "+lastIp);if(server)Serial.println("PORTAL_OK: https://"+lastIp);}if(!ready){delay(5);return;}{Lock lock;hubTick();for(int ch=0;ch<CHANNELS;ch++)if(outputDone[ch]){outputDone[ch]=false;outputBusy[ch]=false;if(results.size()<10){JsonObject r=results.as<JsonArray>().createNestedObject();r["id"]=relayCommand[ch];r["status"]="executed";r["message"]="Pulso local concluido; consulte o reed";}localEvent(relayActor[ch],"Execucao",relayDevice[ch],"Pulso concluido; posicao informada separadamente");relayCommand[ch]="";}}delay(5);}
