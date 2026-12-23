import type { Raw } from './types'

export class ApiError extends Error {
  constructor(public status:number,message:string,public body?:unknown) {
    super(message)
    this.name='ApiError'
  }
}

export function segment(id:string) {
  if(!id||id==='.'||id==='..'||/[\\/\x00-\x1f]/.test(id))throw new ApiError(0,'资源标识无效')
  return encodeURIComponent(id)
}

export function servicePath(path:string) {
  if(!path.startsWith('/')||path.startsWith('//')||/[\\#\x00-\x1f]/.test(path))throw new ApiError(0,'服务路径无效')
  const url=new URL(path,location.origin)
  if(url.origin!==location.origin||url.pathname!==path.split('?')[0])throw new ApiError(0,'只能访问当前工作台的服务')
  return url.href
}

export async function request(path:string,init:RequestInit={}) {
  const target=servicePath(path)
  const timeout=AbortSignal.timeout(init.method&&init.method!=='GET'?180000:35000)
  let response:Response
  try {
    response=await fetch(target,{...init,cache:'no-store',mode:'same-origin',credentials:'same-origin',redirect:'error',
      signal:init.signal?AbortSignal.any([init.signal,timeout]):timeout})
  } catch(error) {
    if(init.signal?.aborted)throw error
    throw new ApiError(0,timeout.aborted?'服务响应超时，请核对操作结果。':'无法连接 ForChat 服务，请检查连接。')
  }
  if(!response.ok) {
    const body=await response.json().catch(()=>null)
    const message=body?.error??body?.message??body?.detail
    throw new ApiError(response.status,typeof message==='string'?message.slice(0,600):'请求失败（'+response.status+'）',body)
  }
  return response
}

async function json<T>(path:string,init:RequestInit):Promise<T> {
  const response=await request(path,init)
  if(response.status===204)return undefined as T
  try{return await response.json() as T}
  catch{throw new ApiError(response.status,'服务返回了无法识别的内容，请核对服务地址和接口版本。')}
}
export const get=<T=Raw>(path:string,signal?:AbortSignal)=>json<T>(path,{signal})
export const post=<T=Raw>(path:string,body:unknown,signal?:AbortSignal)=>json<T>(path,{
  method:'POST',body:JSON.stringify(body),headers:{'Content-Type':'application/json'},signal,
})
export const errorText=(error:unknown)=>error instanceof Error?error.message:'请求失败，请重试。'
