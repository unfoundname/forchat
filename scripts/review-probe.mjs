// node scripts/review-probe.mjs [http://127.0.0.1:5173/]
// Synthetic inputs through synchronous layout, excluding the browser's paint.
import {chromium} from 'playwright'
const base=process.argv[2]||new URL('../dist/workbench.html',import.meta.url).href
const b=await chromium.launch()
try {
  const p=await b.newPage({viewport:{width:1440,height:900}})
  const go=async hash=>{await p.goto(base+hash);await p.waitForTimeout(190)}
  await p.addInitScript(()=>{
   const sources=Array.from({length:3},(_,n)=>{
      const id="test-"+n
      const paragraphs=Array.from({length:180},(_,i)=>({title:'任务 '+i,text:'用户提及的' + (n?'优先级':'重要性')+'与记录的执行顺序应保持一致。'.repeat(3)+'归档期限'+(n?'三十':'十')+'天。'}))
      const run={id,project:'研究笔记',projectId:'notes',sessionId:'sources',requestId:id,title:'报告 '+id,workflowId:'literature',workflow:'文献整理',elapsed:0,status:'running',submittedAt:Date.now()-360000+n*66000,sample:{request:'核对原文',reply:'已交付',artifactTitle:'稿件 '+id,paragraphs},workers:[{id:id+'-root',task:'检查',name:'主控',instruction:'核对',state:'running',action:'检查',glyph:'control'}]}
      return {id,runId:id,body:'核对原文',execution:run}
    })
    localStorage.setItem('workbench.v1.feedback',JSON.stringify({sources}))
  })
  await go('#project/notes?section=artifacts&compare=test-0,test-1,test-2')
  await p.locator('.dr-send textarea').waitFor()
  const measurement=await p.evaluate(async()=>{
   const box=document.querySelector('.dr-send textarea')
   const setter=Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype,'value').set
   const samples=[]
   for(let i=0;i<5;i++) {
    await new Promise(res=>requestAnimationFrame(res))
    const start=performance.now()
    setter.call(box,'批注对齐'.repeat(i+1))
    box.dispatchEvent(new InputEvent('input',{bubbles:true}))
    await Promise.resolve()
    void box.offsetHeight
    samples.push(Math.round(performance.now()-start))
   }
   return {cells:document.querySelectorAll('.dm-cell').length,marks:document.querySelectorAll('.dm-edit').length,samples,medianMs:[...samples].sort((a,b)=>a-b)[2]}
  })
  console.log(JSON.stringify({base,...measurement}))
} finally {await b.close()}
