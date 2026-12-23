import type { Definition, Workflow } from './types'
import { changeEdge, dropMember, inspectFlow, checkLimits } from './flowRules'

type Result = { reply:string; changed?:Workflow; select?:string; debug?:boolean }

// Match exact named mentions once, favoring the longest name at the same offset.
export function mentions(workers:Definition[],text:string) {
  const command=text.replace(/\s+/g,'')
  const candidates=workers.map(w=>({w,label:w.name.replace(/\s+/g,'')}))
    .filter(c=>c.label.length).sort((a,b)=>b.label.length-a.label.length)
  const result:Definition[]=[]
  for(let i=0;i<command.length;){
    const item=candidates.find(c=>command.startsWith(c.label,i))
    if (item) { result.push(item.w); i+=item.label.length }
    else i++
  }
  return result
}

export function assist(flow:Workflow,workers:Definition[],raw:string,selected?:string):Result {
  const prompt=raw.trim().replace(/\s/g,'')
  const matches=mentions(workers,prompt)
  const target=matches.at(-1)
  const source=matches.length>1 ? matches[0] : workers.find(w=>w.id===(selected??flow.root))
  const depth=prompt.match(/(?:最大)?深度(?:上限)?(?:设置为|改为|设为|为)?(\d+)/)
  const cap=prompt.match(/(?:实例上限|最多)(?:设置为|改为|设为|为)?(\d+)/)
  if (depth || cap || /自派发|派发给自己|递归派发/.test(prompt)) {
    const next={...flow}
    if(depth)next.maxDepth=Number(depth[1])
    if(cap)next.maxWorkers=Number(cap[1])
    if (/自派发|派发给自己|递归派发/.test(prompt)) {
      const actor=target??source
      if (!actor) return {reply:'请选择一个可派发的 Worker。'}
      const enabled=flow.edges.some(([a,b])=>a===actor.id && b===actor.id)
      const disable=/关闭|禁止|取消|断开|移除|删除/.test(prompt)
      if (enabled===disable) {
        const result=changeEdge(next,workers,actor.id,actor.id)
        if(result.error)return {reply:result.error,select:actor.id}
        next.edges=result.flow.edges
      }
      const error=checkLimits(next)
      if (error) return {reply:error,select:actor.id}
      return {reply:actor.name+(disable?'已关闭自派发。':'可自派发至深度 '+next.maxDepth+'。'),select:actor.id,changed:next}
    }
    const error=checkLimits(next)
    if (error) return {reply:error}
    return {reply:'已更新工作流派发上限。',changed:next}
  }
  if (/调试|检查|测试一下|校验/.test(prompt) && !target) return {reply:'已检查当前编排。',debug:true}
  if (!target) return {reply:'请带上 Worker 的完整名称，例如“让'+workers.find(w=>w.id===flow.root)?.name+'派发代码审查”。也可以输入“检查编排”。'}
  if (/移除|删除|去掉/.test(prompt) && matches.length===1) {
    if (flow.root===target.id) return {reply:'主控需要保留。可以在新建工作流时指定其他主控。'}
    if (!flow.members.includes(target.id)) return {reply:'当前工作流没有引用'+target.name+'。'}
    return {reply:'已移除对'+target.name+'的引用，库里的定义仍然保留。',changed:dropMember(flow,target.id)}
  }
  if (/取消|断开|派发|分发|添加|加入|增加|接入|连接/.test(prompt) && source) {
    const remove=/取消|断开|移除|删除/.test(prompt)
    const exists=flow.edges.some(([a,b])=>a===source.id && b===target.id)
    if (remove!==exists) return {reply:exists?'已存在这条派发关系。':'没有找到这条派发关系。'}
    const result=changeEdge(flow,workers,source.id,target.id)
    if (result.error) return {reply:result.error,select:source.id}
    return {changed:result.flow,reply:remove?'已取消这条派发关系。':'已允许'+source.name+'派发'+target.name+'。',select:source.id}
  }
  if (!inspectFlow(flow,workers).reachable.includes(target.id) && !flow.members.includes(target.id))
    return {reply:target.name+'尚未加入。说明由谁派发它即可。'}
  return {reply:target.description,select:target.id}
}

