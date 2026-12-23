import { test, expect } from 'playwright/test'
import { createHash } from 'node:crypto'
import { attachmentResource, deliveryResource, resourceBlob, versionResource } from '../src/forchat/delivery/resource'

const body='第 3 轮交付\n'
const sha=createHash('sha256').update(body).digest('hex')
const run='project-maintenance-0f23a005ac5bc273'
const pid='project-4'
const prefix='/projects/'+pid+'/versions/'+run+'/artifacts/'

test('交付下载按原始路径逐段编码，保留摘要，执行附件走独立地址',()=>{
  const path='截图/标题 ?#%/预览.png'
  const encoded=path.split('/').map(encodeURIComponent).join('/')
  const fromRun=deliveryResource(run,'artifacts/'+path,sha.toUpperCase())
  expect(fromRun).toEqual({name:'预览.png',sha256:sha,path:'artifacts/'+path,
    url:'/runs/'+run+'/delivery-files/artifacts/'+encoded+'?sha256='+sha})
  const raw=attachmentResource(run,path,0)
  expect(raw).toEqual({name:'预览.png',path,size:0,url:'/runs/'+run+'/artifacts/'+encoded})
  expect(deliveryResource(run,'workspace/摘要 100%.md')?.url).toBe('/runs/'+run+'/delivery-files/workspace/'+encodeURIComponent('摘要 100%.md'))
  expect(deliveryResource(run,'report.md',sha)?.url).toBe('/runs/'+run+'/delivery-files/report.md?sha256='+sha)
  expect(deliveryResource(run,'report-'+sha+'.md')?.name).toBe('report-'+sha+'.md')
})

test('拒绝非法目录段、错误摘要与冒用其他项目或版本的归档地址',()=>{
  for(const path of ['','..','/x','x/./y','../a','a//b','a/../b','a/b/','x\\y','x:y','x\0y','x\ry','\ud800']){
    expect(attachmentResource(run,path)).toBeUndefined()
    expect(deliveryResource(run,'workspace/'+path)).toBeUndefined()
  }
  for(const id of ['', '..','x/abc','r?file','r#fragment','//foreign.invalid','a\\b']){
    expect(deliveryResource(id,'report.md')).toBeUndefined()
    expect(attachmentResource(id,'note.txt')).toBeUndefined()
  }
  expect(deliveryResource(run,'unknown/doc.md')).toBeUndefined()
  expect(deliveryResource(run,'report.md','123')).toBeUndefined()
  const artifact={name:'说明.md',path:'workspace/说明.md',url:prefix+'17',sha256:sha}
  expect(versionResource(pid,run,artifact)).toEqual(artifact)
  expect(versionResource('other',run,artifact)).toBeUndefined()
  expect(versionResource(pid,'different',artifact)).toBeUndefined()
  expect(versionResource(pid,run,{...artifact,sha256:'not-a-sha'})).toBeUndefined()
  for(const url of [prefix+'100',prefix+'-1',prefix+'8?preview=office',prefix+'0#foo',prefix+'%30',
    prefix+'../2','//foreign.invalid'+prefix+'0','https://foreign.invalid'+prefix+'1','javascript:void(0)']){
    expect(versionResource(pid,run,{...artifact,url})).toBeUndefined()
  }
})

test('同名文件内容变化即阻止保存，409 与摘要误差分别显示',async()=>{
  const item=deliveryResource(run,'workspace/test.html',sha)!
  const text=await resourceBlob(item,new Response(body,{headers:{'Content-Type':'text/html'}}))
  expect(await text.text()).toBe(body)
  await expect(resourceBlob(item,new Response('changed'))).rejects.toThrow('摘要与原版本不符')
  await expect(resourceBlob(item,new Response('',{status:409}))).rejects.toThrow('版本已变化')
  await expect(resourceBlob(item,new Response('',{status:404}))).rejects.toThrow('无法下载')
})
