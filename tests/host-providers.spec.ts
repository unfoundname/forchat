import {expect,test,type Page} from 'playwright/test'
import {hostFixture} from './helpers/hostFixture'

async function configured(page:Page,terminal='powershell'){
  const writes:any[]=[]
  const settings:any={model:'core',has_api_key:false,vision:true,model_revision:'v1',worker_models_configured:false,
    chat_providers:[
      {id:'deepseek',name:'DeepSeek',models:['core'],base_url:'https://example.test',has_api_key:false},
      {id:'example',name:'本地模型',models:['tiny','code'],managed:true,version:'2.1',has_api_key:false}],
    worker_models:{default:'deepseek:core',allowed:['deepseek:core'],templates:{}},
    worker_services:{default:{agent_loop:'react'},templates:{}},
    service_providers:{terminal,compression:'standard'},service_options:{
      agent_loop:[{id:'react',label:'标准 Agent'},{id:'review',label:'独立循环'}],
      tool_pipeline:[{id:'meter',label:'记录结果'},{id:'review',label:'过滤输出'}],
      terminal:[{id:'powershell',label:'本机'},{id:'example',label:'样例终端'}],
      compression:[{id:'standard',label:'默认'},{id:'example',label:'自定义摘要'}]}}
  const h=await hostFixture(page,{api:r=>{
    if(r.path==='/workspace')return {json:{...h.workspace(),capabilities:{settings:true}}}
    if(r.path==='/settings'){
      if(r.method==='POST'){
        writes.push(r.body)
        if(r.body.worker_services)settings.worker_services=r.body.worker_services
        Object.assign(settings.service_providers,r.body.service_providers)
        if(r.body.worker_models)Object.assign(settings,{worker_models:r.body.worker_models,worker_models_configured:true})
        settings.model_revision='v'+(writes.length+1)
      }
      return {json:settings}
    }
  }})
  await h.goto()
  const click=(name:string)=>page.getByRole('button',{name,exact:true}).click()
  const field=(name:string)=>page.getByRole('combobox',{name,exact:true})
  await click('设置')
  return {h,writes,click,field}
}

test('更换终端和压缩不写入模型密钥，重开从服务端恢复',async({page})=>{
  const {h,writes,click,field}=await configured(page,'uninstalled')
  await expect(field('终端提供方')).toHaveValue('uninstalled')
  await expect(field('终端提供方').locator('option:checked')).toHaveText(/不可用/)
  await field('终端提供方').selectOption('example')
  await field('上下文压缩提供方').selectOption('example')
  await click('保存运行设置')
  await expect(page.getByText('已保存，应用于新任务')).toBeVisible()
  expect(writes).toEqual([{model_revision:'v1',service_providers:{terminal:'example',compression:'example'}}])
  await click('关闭对话框')
  await click('设置')
  await expect(field('终端提供方')).toHaveValue('example')
  await expect(field('上下文压缩提供方')).toHaveValue('example')
  expect(await page.evaluate(()=>JSON.stringify([localStorage,sessionStorage]))).not.toContain('service_providers')
  expect(h.unexpected).toEqual([])
})
test('插件详情读取已有状态与依赖，重启和停止后只认服务端状态',async({page})=>{
  const plugin={id:'sample',manifest:{id:'sample',name:'连接器',version:'2.0',capabilities:['provider'],
    permissions:['process'],provides:['model','terminal'],requires:{summary:'compression'}},
    lifecycle:{status:'running',granted:['process'],dependencies:{summary:'standard'},dependents:['child']}}
  const operations:string[]=[]
  const h=await hostFixture(page,{api:({path,method})=>{
    if(path==='/workspace')return {json:{...h.workspace(),capabilities:{pluginCatalog:true}}}
    if(path==='/plugins/catalog/manifests')return {json:{plugins:[plugin]}}
    if(path.startsWith('/plugins/sample/')&&method==='POST'){
      const action=path.split('/').pop()!
      operations.push(action)
      plugin.lifecycle.status=action==='stop'?'stopped':'running'
      return {json:{id:'sample',[action]:true,status:plugin.lifecycle.status}}
    }
  }})
  await h.goto('?page=plugins')
  const click=(name:string|RegExp)=>page.getByRole('button',{name,exact:true}).click()
  await click(/连接器/)
  await expect(page.getByText('summary → compression · standard')).toBeVisible()
  await expect(page.getByText('模型、终端',{exact:true})).toBeVisible()
  await expect(page.getByText('child',{exact:true})).toBeVisible()
  await click('停止插件')
  await click('取消')
  expect(operations).toEqual([])
  await click('重启插件')
  await click('确认重启')
  await click('停止插件')
  await click('确认停止')
  await expect(page.locator('.host-plugin dd').filter({hasText:'已停止'})).toBeVisible()
  await click('启动插件')
  await expect(page.getByRole('button',{name:'重启插件'})).toBeVisible()
  expect(operations).toEqual(['restart','stop','start'])
  expect(h.unexpected).toEqual([])
})

test('选择插件模型不显示宿主凭据，未启用的默认占位模型不会拦住首次分配',async({page})=>{
  const {h,writes,click,field}=await configured(page)
  await field('供应商').selectOption('example')
  await expect(page.getByText(/由插件 example 2.1 提供/)).toBeVisible()
  await expect(page.getByLabel('模型密钥')).toHaveCount(0)
  await expect(page.getByLabel('API 地址')).toHaveCount(0)
  await click('启用 tiny')
  await field('默认模型').selectOption('example:tiny')
  await click('启用 code')
  await page.getByText('按 Worker 模板分配').click()
  await field('developer 的默认模型').selectOption('example:code')
  await click('保存运行设置')
  await expect(page.getByText('已保存，应用于新任务')).toBeVisible()
  expect(writes[0]).toEqual({model_revision:'v1',worker_models:{default:'example:tiny',allowed:['example:tiny','example:code'],
    templates:{'requirement-driven':{developer:'example:code'}}},provider_updates:[]})
  expect(h.unexpected).toEqual([])
})

test('按模板单独选择循环和有序管线，其他模板与全局配置保持原样',async({page})=>{
  const {h,writes,click,field}=await configured(page)
  await expect(field('默认执行循环')).toHaveValue('react')
  await page.getByText('Worker 执行范围',{exact:true}).click()
  await field('执行范围模板').selectOption('developer')
  await field('模板执行循环').selectOption('review')
  await field('模板终端').selectOption('example')
  await click('自定义工具管线')
  await click('模板使用 过滤输出')
  await click('模板使用 记录结果')
  await field('执行范围模板').selectOption('root')
  await expect(field('模板执行循环')).toHaveValue('')
  await click('保存运行设置')
  await expect(page.getByText('已保存，应用于新任务')).toBeVisible()
  expect(writes).toEqual([{model_revision:'v1',worker_services:{
    default:{agent_loop:'react'},templates:{'requirement-driven':{
      developer:{agent_loop:'review',terminal:'example',tool_pipeline:['review','meter']}}}}}])
  await click('关闭对话框')
  await click('设置')
  await page.getByText('Worker 执行范围',{exact:true}).click()
  await field('执行范围模板').selectOption('developer')
  await expect(field('模板执行循环')).toHaveValue('review')
  await expect(field('模板终端')).toHaveValue('example')
  await expect(page.getByRole('button',{name:'模板使用 过滤输出'})).toHaveAttribute('aria-pressed','true')
  expect(await page.evaluate(()=>JSON.stringify([localStorage,sessionStorage]))).not.toContain('worker_services')
  expect(h.unexpected).toEqual([])
})
