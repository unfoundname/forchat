import {useEffect,useRef,useState} from 'react'
import {errorText,get,post} from './api'
import type {HostWorkflow,Raw} from './types'
import {ModelSettings,modelChanges,parseProfiles,type Settings} from './ModelSettings'

type Fields={model:string;configured:boolean;profiles?:Settings}

function parse(data:Raw):Fields{
  if(typeof data.model!=='string'||typeof data.vision!=='boolean'||typeof data.has_api_key!=='boolean')
    throw Error('工作流模型配置不完整。')
  return {model:data.model,configured:data.has_api_key,profiles:parseProfiles(data)}
}

export function RuntimeSettings({workflows}:{workflows:HostWorkflow[]}){
  const [settings,set]=useState<Fields>()
  const [saving,busy]=useState(false)
  const [saved,confirm]=useState(false)
  const [failure,warn]=useState('')
  const [version,reload]=useState(0)
  const input=useRef<HTMLInputElement>(null)
  useEffect(()=>{
    const controller=new AbortController()
    void get('/settings',controller.signal).then(raw=>{set(parse(raw));warn('')})
      .catch(e=>{if(!controller.signal.aborted)warn(errorText(e))})
    return ()=>controller.abort()
  },[version])
  async function save(){
    if(!settings||saving||!settings.model.trim())return
    busy(true)
    warn('')
    confirm(false)
    try{
      const key=input.current?.value.trim()
      const raw=await post('/settings',settings.profiles?modelChanges(settings.profiles):{FORCHAT_MODEL:settings.model.trim(),vision:true,
        ...(key?{DEEPSEEK_API_KEY:key}:{})})
      set(parse(raw))
      confirm(true)
      if(input.current)input.current.value=''
    }catch(e){warn(errorText(e))}
    finally{busy(false)}
  }
  return <section className="fc-runtime-settings">
    {failure&&<p role="alert">{failure}
      {!settings&&<button className="mod-button" onClick={()=>reload(x=>x+1)}>重试读取</button>}</p>}
    {settings&&<>
      {settings.profiles?<fieldset disabled={saving}><ModelSettings value={settings.profiles} workflows={workflows}
        update={profiles=>{confirm(false);warn('');set({...settings,profiles})}}/></fieldset>:<>
      <label>工作流模型<input disabled={saving} value={settings.model} aria-label="工作流模型" autoComplete="off"
        onChange={e=>{confirm(false);set({...settings,model:e.target.value})}}/></label>
      <label>模型密钥<input disabled={saving} type="password" ref={input} aria-label="模型密钥" autoComplete="new-password"
        placeholder={settings.configured?'已配置，留空保留原密钥':'尚未配置'} onChange={()=>confirm(false)}/></label>
      </>}
      <footer>{saved?<small role="status">已保存，应用于新任务</small>:settings.profiles&&<small>应用于新任务</small>}
        <button className="mod-button fc-save-runtime" disabled={!settings.model.trim()||saving} onClick={()=>void save()}>
          {saving?'正在保存':'保存运行设置'}</button></footer>
    </>}
  </section>
}
