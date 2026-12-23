import { expect, test,type Page } from 'playwright/test'
import {pathToFileURL} from 'node:url'
import {runs} from '../src/data/runs'

const base=process.env.WORKBENCH_TEST_URL||pathToFileURL('dist/workbench.html').href
const desk=(project='echo')=>base+'#project/'+project+'?section=desk'
const menu=(page:Page,name:string)=>page.getByRole('menuitem',{name,exact:true})

test('项目工作台需求保留多级归属，运行及异常只展示所属项目的实例',async({page})=>{
  await page.goto(desk())
  const needs=page.locator('.dp-needs')
  await needs.getByRole('button',{name:'收起所有需求',exact:true}).click()
  await expect(needs.locator('.need-row')).toHaveCount(runs.filter(r=>r.project==='回声通讯').length)
  await needs.getByRole('textbox',{name:'搜索需求'}).fill('验证重复提交')
  await expect(needs.locator('.need-scroll')).toContainText('群聊与成员管理')
  await expect(needs.locator('.need-scroll')).toContainText('组织建群流程')
  const work=page.locator('.dp-runs')
  await expect(work.locator('.dp-row')).toHaveCount(runs.filter(r=>r.project==='回声通讯').length)
  await expect(work).not.toContainText('作品集移动端适配')
  await work.getByRole('button',{name:/进行中/}).click()
  await expect(work.locator('.dp-row')).toHaveCount(runs.filter(r=>r.project==='回声通讯'&&r.status==='running').length)
  const issues=page.locator('.dp-incidents')
  await expect(issues).not.toContainText('恢复浏览位置')
  await issues.locator('.dp-row').filter({hasText:'合并重复申请'}).click({button:'right'})
  await menu(page,'定位异常实例').click()
  await expect(page.locator('.details h3')).toHaveText('合并重复申请')
  await expect(page).toHaveURL(/#dispatch\/issues\/room\/room-w22$/)
})

test('项目工作台按分支查看 Git 差异和提交，点击任务直达对应运行',async({page})=>{
  await page.goto(desk())
  const git=page.locator('.dp-git')
  await git.locator('.dp-row').filter({hasText:'CallBar.tsx'}).click()
  await expect(page.locator('.diff-head h2')).toHaveText('CallBar.tsx')
  await page.goto(desk())
  await git.getByRole('button',{name:/^提交/}).click()
  const commit=git.locator('.dp-row').first()
  const hash=await commit.locator('small').innerText()
  await commit.click({button:'right'})
  await menu(page,'查看提交文件').click()
  await expect(page.locator('.commit-row[aria-expanded=true]')).toContainText(hash)
  await page.goto(desk())
  await page.locator('.dp-runs .dp-row').filter({hasText:'群聊与成员管理'}).click()
  await expect(page.locator('.run-picker')).toContainText('群聊与成员管理')
})

test('研究工作台交付版本可直达并排验收，窄屏下各面板不横溢',async({page})=>{
  await page.goto(desk('notes'))
  const versions=page.locator('.dp-deliveries')
  await expect(versions.locator('.dp-row')).toHaveCount(2)
  await versions.getByRole('button',{name:'并排验收',exact:true}).click()
  await expect(page.locator('.dm-head')).toHaveCount(2)
  await page.goto(desk())
  for(const width of [320,390,850,1140,1440]) {
    await page.setViewportSize({width,height:780})
    for(const selector of ['.dp-needs','.dp-runs','.dp-incidents','.dp-git']) {
      await expect.poll(()=>page.locator(selector).evaluate(el=>el.scrollWidth-el.clientWidth)).toBeLessThanOrEqual(1)
    }
  }
})
