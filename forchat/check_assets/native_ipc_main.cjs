// Host-owned broker. Candidate main code runs in a separate offline AppContainer.
// Only the compiled candidate preload is loaded, in a sandboxed hidden renderer.
const {app,BrowserWindow,ipcMain,dialog,session} = require("electron");
const fs = require("node:fs");
const path = require("node:path");
const assert = require("node:assert/strict");
const {pathToFileURL} = require("node:url");
const {randomUUID} = require("node:crypto");
const dir=__dirname;
const spec=JSON.parse(fs.readFileSync(path.join(dir,"contract.json"),"utf8"));
const rows=path.join(dir,"rows.jsonl"), phase=path.join(dir,"phases.jsonl");
const log=(file,data)=>fs.appendFileSync(file,JSON.stringify(data)+"\n");
const stage=(name,extra={})=>log(phase,{stage:name,at:Date.now(),...extra});
const mark=(name,actual)=>log(rows,{ipc_case:name,passed:true,actual});
dialog.showErrorBox=(title,message)=>stage("dialog-suppressed",{title,message});
app.disableHardwareAcceleration();
app.setPath("userData",path.join(dir,"profile"));
const timeout=setTimeout(()=>{stage("timeout");app.exit(2);},130000);
let sequence=0, offset=0, poll, win, visible=false, readyResolve, activeCase;
const pending=new Map(),ready=new Promise(resolve=>{readyResolve=resolve;});
function request(kind,fields={}){
  return new Promise((resolve,reject)=>{
    const id=++sequence;
    pending.set(id,{resolve,reject});
    log(path.join(dir,"requests.jsonl"),{id,kind,...fields});
  });
}
function receive(){
  const file=path.join(dir,"replies.jsonl");
  const data=fs.readFileSync(file);
  const end=data.lastIndexOf(10)+1;
  if(end<=offset)return;
  const lines=data.subarray(offset,end).toString("utf8").trimEnd().split("\n");
  offset=end;
  for(const line of lines){
    const msg=JSON.parse(line);
    if(msg.ready){readyResolve(msg.total);continue;}
    if(msg.event){
      if(msg.event!==spec.event_channel || !spec.topics.includes(msg.payload?.topic))
        throw Error("Unregistered event from backend");
      if(win && !win.isDestroyed())win.webContents.send(msg.event,msg.payload);
      continue;
    }
    const item=pending.get(msg.id);
    if(!item)throw Error("Unmatched backend response");
    pending.delete(msg.id);
    if(msg.error)item.reject(Error(String(msg.error)));else item.resolve(msg.data);
  }
}
function fail(e){
  if(activeCase)log(rows,{ipc_case:activeCase,passed:false,error:String(e.message||e)});
  stage("error",{error:String(e.stack||e)});clearInterval(poll);app.exit(1);
}
process.on("uncaughtException",fail);
stage("main",{electron:process.versions.electron,pid:process.pid});
app.whenReady().then(async()=>{
  stage("ready");
  if(spec.electron_version)assert.equal(process.versions.electron,spec.electron_version);
  poll=setInterval(receive,10);
  assert.equal(await ready,spec.calls.length);
  const url=pathToFileURL(path.join(dir,"index.html")).href;
  session.defaultSession.webRequest.onBeforeRequest((details,callback)=>callback({cancel:details.url!==url}));
  session.defaultSession.setPermissionRequestHandler((_wc,_perm,cb)=>cb(false));
  session.defaultSession.setPermissionCheckHandler(()=>false);
  const marker=randomUUID();
  for(const {channel} of spec.calls){
    ipcMain.handle(channel,async(event,payload)=>{
      if(!win || event.sender!==win.webContents || event.senderFrame!==win.webContents.mainFrame)throw Error("unexpected sender");
      if(payload?.__nativeRoute===marker)return request("route",{channel,payload});
      return request("invoke",{channel,payload});
    });
  }
  win=new BrowserWindow({show:false,webPreferences:{preload:path.join(dir,"preload.cjs"),
    sandbox:true,contextIsolation:true,nodeIntegration:false,devTools:false,disableDialogs:true}});
  win.on("show",()=>{visible=true;win.hide();fail(Error("unexpected visible window"));});
  win.webContents.setWindowOpenHandler(()=>({action:"deny"}));
  win.webContents.on("will-navigate",e=>e.preventDefault());
  win.webContents.on("render-process-gone",(_e,info)=>stage("renderer-gone",info));
  win.webContents.on("preload-error",(_e,_p,err)=>stage("preload-error",{error:String(err)}));
  await win.loadURL(url);
  const preferences=win.webContents.getLastWebPreferences();
  assert(preferences.sandbox && preferences.contextIsolation && !preferences.nodeIntegration);
  stage("renderer",{pid:win.webContents.getOSProcessId(),visible:win.isVisible(),sandbox:preferences.sandbox,
    contextIsolation:preferences.contextIsolation,nodeIntegration:preferences.nodeIntegration});
  const js=code=>win.webContents.executeJavaScript(code);
  const api="window["+JSON.stringify(spec.global)+"]";
  function method(name){return name.split(".").reduce((s,k)=>s+"["+JSON.stringify(k)+"]",api);}
  for(const {method:name,channel} of spec.calls){
    activeCase="route "+name;
    const sent={__nativeRoute:marker,method:name};
    const res=await js(method(name)+"("+JSON.stringify(sent)+")");
    assert.deepEqual(res,{registered:channel,payload:sent});mark("route "+name,{channel,roundTrip:true});
  }
  const saved=new Map();
  for(const c of spec.invocations){
    activeCase=c.name;
    const observations=[];
    for(const step of [c,...(c.confirm?[c.confirm]:[])]){
    const value=await js(method(step.method)+"("+ (step.args||[]).map(v=>JSON.stringify(v)).join(",")+")");
    for(const test of step.expect){
      const actual=test.path.split(".").reduce((v,k)=>v?.[k],value);
      assert.notEqual(actual,undefined,test.path);
      if("equals" in test)assert.deepEqual(actual,test.equals);
      if(test.sameAs){assert(saved.has(test.sameAs));assert.deepEqual(actual,saved.get(test.sameAs));}
      if(test.saveAs)saved.set(test.saveAs,actual);
      observations.push({method:step.method,path:test.path,...("equals" in test?{value:actual}:{matched:true})});
    }
    }
    mark(c.name,{method:c.method,observations});
  }
  const waitFor=(condition)=>js("new Promise((resolve,reject)=>{const until=Date.now()+4000;function test(){if("+condition+")resolve(true);else if(Date.now()>until)reject(Error('event deadline'));else setTimeout(test,10)}test()})");
  for(const topic of spec.topics){
    activeCase="event "+topic;
    const sub=method(spec.subscribe), key=JSON.stringify(topic);
    await js("window.__first=[];window.__second=[];window.__offA="+sub+"("+key+",v=>__first.push(v.id));window.__offB="+sub+"("+key+",v=>__second.push(v.id));true");
    await request("emit",{topic:spec.topics.find(t=>t!==topic),payload:{id:0}});
    await request("emit",{topic,payload:{id:1}});await waitFor("__second.length===1");
    await js("__offA();true");await request("emit",{topic,payload:{id:2}});await waitFor("__second.length===2");
    await js("__offB();true");await request("emit",{topic,payload:{id:3}});
    // Fence prior sends with a real renderer -> browser IPC round trip.
    await js(method(spec.fence)+"()");
    const observed=await js("({first:__first,second:__second})");
    assert.deepEqual(observed,{first:[1],second:[1,2]});mark("event "+topic,observed);
  }
  activeCase=null;
  assert.equal(win.isVisible(),false);assert.equal(visible,false);
  await request("close");stage("complete",{visible:false,showEvents:0});
  clearInterval(poll);clearTimeout(timeout);win.destroy();app.exit(0);
}).catch(fail);
