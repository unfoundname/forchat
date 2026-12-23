import { expect, type Page } from 'playwright/test'
import { pathToFileURL } from 'node:url'

type Upload = { name:string; text:string; id?:string; missing?:boolean; mime?:string }

/** Seed one version chain in the test's isolated browser. Wait for IndexedDB
 * to commit before opening the review, so missing files are intentional. */
export async function openEvidence(page:Page, sets:Upload[][]) {
  if (sets.length<2 || sets.length>4) throw new Error('交付对照需要 2 至 4 列')
  const base=process.env.WORKBENCH_TEST_URL || pathToFileURL('dist/workbench.html').href
  await page.goto(base)
  const ids=await page.evaluate(async columns=>{
    const db=await new Promise<IDBDatabase>((resolve,reject)=>{
      const request=indexedDB.open('workbench.attachments',1)
      request.onupgradeneeded=()=>request.result.createObjectStore('content')
      request.onsuccess=()=>resolve(request.result)
      request.onerror=()=>reject(request.error)
    })
    const tx=db.transaction('content','readwrite')
    const stored=tx.objectStore('content')
    const start=Date.now()-columns.length*60_000
    const turns=columns.map((files,i)=>{
      const column=i+1
      const runId='evidence-'+column
      const messageId='msg-'+column
      const attachments=files.map((file,index)=>{
        const id=file.id??'a-test-'+column+'-'+index
        const mime=file.mime??'text/plain'
        const blob=new Blob([file.text],{type:mime})
        if(file.missing)stored.delete(id)
        else stored.put(blob,id)
        return {id,name:file.name,mime,size:blob.size,origin:'user',resource:'message',runId,messageId}
      })
      const attachmentIds=attachments.map(f=>f.id)
      const body='检查第 '+column+' 版资料'
      const submittedAt=start+i*60_000
      const execution={
        id:runId,sessionId:'sources',project:'研究笔记',projectId:'notes',requestId:'request-'+messageId,
        title:body,workflowId:'literature',workflow:'文献整理',submittedAt,elapsed:0,status:'running',
        revisionOf:i?'evidence-'+i:undefined,source:{sessionId:'sources',messageId,attachmentIds},
        workers:[{id:runId+'-root',inputIds:attachmentIds,task:body,name:'研究主控',instruction:body,
          state:'running',action:'检查来源',glyph:'control'}],
        sample:{request:body,reply:'已交付',artifactTitle:'第 '+column+' 版资料',paragraphs:[{title:'核对范围',text:body}]},
      }
      return {id:messageId,runId,created:submittedAt,body,attachments,execution}
    })
    await new Promise<void>((resolve,reject)=>{
      tx.oncomplete=()=>resolve()
      tx.onabort=()=>reject(tx.error)
    })
    db.close()
    localStorage.setItem('workbench.v1.feedback',JSON.stringify({sources:turns}))
    return turns.map(t=>t.runId)
  },sets)
  await page.reload()
  await page.goto(base+'#project/notes?section=artifacts&compare='+encodeURIComponent(ids.join(',')))
  await expect(page.locator('.dm-head')).toHaveCount(ids.length)
  await page.getByRole('button',{name:'验收证据',exact:true}).click()
  await expect(page.locator('.dm-cell[data-field="验收状态"]')).toHaveCount(ids.length)
}
