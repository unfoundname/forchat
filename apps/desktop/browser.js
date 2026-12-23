// One isolated, memory-only webContents per workbench browsing tab. The guest has
// no preload, no session with the desktop API, and cannot call a native command.
const {ipcMain,session,WebContentsView}=require("electron");
const {randomUUID}=require("node:crypto");

const WORLD=1407;
const cancelCode="globalThis.__forchatStopPick?.(); void 0";
const channel="forchat:browsing";
const tabs=new Map();
let probe;

function allowed(value, appPort) {
  try {
    const url=new URL(value);
    return (url.protocol==="http:"||url.protocol==="https:") &&
      !url.username&&!url.password&&url.port!==appPort;
  } catch { return false; }
}

function address(value, appPort) {
  if(typeof value!=="string"||value.length>8192||!allowed(value,appPort)) {
    throw new Error("请选择 HTTP 或 HTTPS 网页，不能打开工作台服务地址。");
  }
  return new URL(value).href;
}

function isolatedSession(appPort){
  const context=session.fromPartition("forchat-browser-"+randomUUID(),{cache:false});
  context.setPermissionRequestHandler((_contents,_permission,respond)=>respond(false));
  context.setPermissionCheckHandler(()=>false);
  context.on("will-download",event=>event.preventDefault());
  context.webRequest.onBeforeRequest((request,done)=>{
    const internal=/^(data:|blob:|about:blank)/i.test(request.url);
    const cancel=internal ? request.resourceType==="mainFrame" :
      !allowed(request.url.replace(/^ws(s?):/,"http$1:"),appPort);
    done({cancel});
  });
  return context;
}

function createTab(window,id,appPort,origin) {
  const context=isolatedSession(appPort);
  const view=new WebContentsView({webPreferences:{
    session:context,sandbox:true,contextIsolation:true,nodeIntegration:false,
    nodeIntegrationInSubFrames:false,webSecurity:true,webviewTag:false,
    allowRunningInsecureContent:false,plugins:false,disableDialogs:true,
  }});
  const page=view.webContents;
  view.setVisible(false);
  window.contentView.addChildView(view);
  let visible=false,closed=false,problem="",selecting=false,revision=0;
  let placement=0,covered=false;
  const history=page.navigationHistory;
  const navigable=url=>allowed(url,appPort)&&(!origin||new URL(url).origin===origin);
  function send(payload) {
    if(!closed&&!window.isDestroyed()&&!window.webContents.isDestroyed()){
      window.webContents.send(channel,{id,...payload});
    }
  }
  function update(){
    if(closed||page.isDestroyed())return;
    const url=page.getURL();
    send({type:"state",url:navigable(url)?url:"",title:page.getTitle().slice(0,160),
      loading:page.isLoadingMainFrame(),canBack:history.canGoBack(),canForward:history.canGoForward(),
      picking:selecting,error:problem});
  }
  function execute(code) {
    return page.executeJavaScriptInIsolatedWorld(WORLD,[{code}]);
  }
  function cancel(){
    revision++;
    if(!selecting)return;
    selecting=false;
    if(!page.isDestroyed())void execute(cancelCode).catch(()=>{});
    update();
  }
  function bounds(rect,cover=false){
    if(cover&&rect&&covered)return;
    const current=++placement;
    if(covered){
      covered=false;
      send({type:"cover",image:null});
    }
    if(!rect){
      cancel();
      visible=false;
      view.setVisible(false);
      return;
    }
    if(![rect.x,rect.y,rect.width,rect.height].every(Number.isFinite))return;
    const zoom=window.webContents.getZoomFactor();
    const [width,height]=window.getContentSize();
    const x=Math.max(0,Math.round(rect.x*zoom));
    const y=Math.max(0,Math.round(rect.y*zoom));
    const w=Math.min(width-x,Math.round(rect.width*zoom));
    const h=Math.min(height-y,Math.round(rect.height*zoom));
    if(w<10||h<10)return bounds(null);
    view.setBounds({x,y,width:w,height:h});
    if(cover){
      cancel();
      covered=true;
      // A DOM dialog cannot sit above a native view. Keep its last visible frame
      // in the same tab's renderer only, until the view is revealed again.
      if(visible)void page.capturePage().then(image=>{
        if(!closed&&covered&&placement===current&&!image.isEmpty()){
          send({type:"cover",image:"data:image/jpeg;base64,"+image.toJPEG(92).toString("base64")});
        }
      }).catch(()=>{});
      visible=false;
      view.setVisible(false);
      return;
    }
    visible=true;
    view.setVisible(true);
  }
  async function inspect(loadProbe) {
    if(!visible||!navigable(page.getURL())||page.isLoadingMainFrame()||selecting){update();return;}
    const before=page.getURL(),turn=++revision;
    problem="";
    selecting=true;
    update();
    try{
      if(!probe)probe=await loadProbe();
      if(!selecting||turn!==revision||closed)return;
      page.focus();
      // The only code crossing into the guest is the fixed, packaged DOM inspector.
      // Neither the address bar nor the inspected document supplies JavaScript.
      const result=await execute('new Promise(done=>{globalThis.__forchatStopPick=('+probe+').inspectDocument(document,value=>{delete globalThis.__forchatStopPick;done(JSON.stringify(value))})})');
      if(closed||turn!==revision||!visible||before!==page.getURL())return;
      if(typeof result==="string"&&result.length<6000&&result!=="null"){
        window.webContents.focus();
        send({type:"element",url:before,element:JSON.parse(result)});
      }
    }catch{
      if(!closed&&turn===revision)problem="这个页面暂时无法选取元素。";
    }finally{
      if(turn===revision){selecting=false;update();}
    }
  }
  function open(url){
    const destination=address(url,appPort);
    if(!navigable(destination))throw new Error("此预览只能在项目内浏览。");
    cancel();
    problem="";
    void page.loadURL(destination).catch(err=>{
      if(!closed&&err.code!=="ERR_ABORTED"&&!page.isLoadingMainFrame()){
        problem="网页未能打开，请检查地址和网络。";
        update();
      }
    });
  }
  function dispose(){
    if(closed)return;
    closed=true;
    revision++;
    tabs.delete(id);
    if(!window.isDestroyed())window.contentView.removeChildView(view);
    if(!page.isDestroyed())page.close({waitForBeforeUnload:false});
    void context.clearStorageData().catch(()=>{});
    void context.closeAllConnections().catch(()=>{});
  }
  page.setWindowOpenHandler(({url})=>{
    if(visible&&navigable(url))setImmediate(()=>{if(!closed&&visible)open(url);});
    return {action:"deny"};
  });
  for(const event of ["will-frame-navigate","will-redirect"]){
    page.on(event,details=>{
      if(details.isMainFrame&&!navigable(details.url))details.preventDefault();
    });
  }
  page.on("did-start-navigation",details=>{
    if(details.isMainFrame){cancel();problem="";update();}
  });
  page.on("did-fail-load",(_event,code,_message,_url,main)=>{
    if(main&&code!==-3){problem="网页未能打开，请检查地址和网络。";update();}
  });
  for(const name of ["did-stop-loading","did-navigate","did-navigate-in-page","page-title-updated","dom-ready"]){
    page.on(name,update);
  }
  page.on("before-input-event",(event,input)=>{
    if(selecting&&input.type==="keyDown"&&input.key==="Escape"){event.preventDefault();cancel();window.webContents.focus();}
  });
  page.on("render-process-gone",()=>{problem="网页进程已退出，请重新输入地址。";cancel();update();});
  return {window,close:dispose,handle(command,loadProbe){
    switch(command.action){
      case "bounds":bounds(command.rect,command.cover===true);break;
      case "open":open(command.url);break;
      case "back":if(history.canGoBack())history.goBack();break;
      case "forward":if(history.canGoForward())history.goForward();break;
      case "stop":page.stop();break;
      case "pick":void inspect(loadProbe);break;
      case "cancel":cancel();break;
      case "close":dispose();break;
      default:throw new Error("未知的浏览器操作。");
    }
  }};
}

function registerBrowser(requireWindow,serviceRequest){
  const loadProbe=async()=>{
    const response=await serviceRequest("/ui/assets/element-probe.js");
    if(!response.ok)throw new Error("元素工具不可用。");
    return response.text();
  };
  ipcMain.handle(channel,(event,id,command)=>{
    const win=requireWindow(event);
    if(typeof id!=="string"||!/^[a-f0-9-]{36}$/.test(id)||!command||typeof command!=="object")throw new Error("浏览标签无效。");
    let tab=tabs.get(id);
    if(!tab&&command.action==="open"){
      const port=new URL(win.webContents.getURL()).port;
      const destination=address(command.url,port);
      tab=createTab(win,id,port,command.preview===true?new URL(destination).origin:null);
      tabs.set(id,tab);
    }
    if(tab&&tab.window===win)tab.handle(command,loadProbe);
  });
}

function disposeBrowsers(win){
  for(const tab of tabs.values())if(tab.window===win)tab.close();
}

module.exports={registerBrowser,disposeBrowsers};
