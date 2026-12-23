import type {TestMediaState} from './TestMedia'
export type Costs=Record<string,number>
export type Charge={
  requests:number;hit:number;miss:number;unknown:number;output:number;input:number;tokens:number
  costs:Costs;unpriced:number;missing:number;complete:boolean;hitRate:number|null
}
type Phase=Charge&{name:string}
type ToolStats={execution:Record<string,number>;actions:Record<string,number>;seconds:number;paired:number;successRate:number|null}
export type Operations=ToolStats&{unpaired:number;byTool:(ToolStats&{name:string})[]}
type Trace={at:number;delivery:number;tool:string;outcome:string;action:string}
export type Assignment={
  id:string;template:string;parent?:string;delivery:number;phase:string;running:boolean;verdicts:Record<string,string>
  review?:{worker:string;verdict?:string};started:number|null;ended:number|null;result?:string;category:string
  currentTool?:string;currentTarget?:string;phaseSeconds:number|null;singleSeconds:number|null;sinceEvent:number|null
  peakChildren:number;follows:number;repairs:number;repairSources:Record<string,string>;compactions:number;usage:Charge;tools:Operations;issues:Trace[]
  accounted:number;times:Record<string,number>;models:(Charge&{model:string})[]
  deliveries:{number:number;usage:Charge;phases:Phase[]}[]
  waits:{target:string;calls:number;seconds:number;longest:number;liveSeconds?:number}[]
  mergeChecks?:{at:number;delivery:number;name:string;commit:string;status:string}[]
  packages:{at:number;seconds:number;commit?:string;action:string;changed?:number;delta?:string;delivery:number}[]
}
export type Finding={worker:string;kind:string;priority:number;count:number;available?:number;target?:string;tool?:string;seconds?:number}
export type Diagnostics={
  budget?:{unavailable:true}|{limit:number;exposure:number;remaining:number;inFlight:number;unconfirmed:number;peak:number}
  testMedia?:Record<string,TestMediaState>
  id:string;active:boolean;elapsed:number|null;started:number;status:string;observedAt:number
  firstDispatch:number|null;capacity?:{available:number;running:number;pending:number;peak_running:number};running:number;peak:number;limit?:number;queued:number;workers:Assignment[]
  completed:number;firstPass:number;finalPass:number;usage:Charge;tools:Operations;findings:Finding[]
  packageCount:number;packageSeconds:number
}
export type Ledger={project:string|null;period:string;indexing:boolean;errors:number;usage:Charge
  projects:{id:string|null;name:string|null;usage:Charge}[];models:{name:string;usage:Charge}[];days:{date:string;usage:Charge}[];hours?:{hour:string;usage:Charge}[]
  runs:{id:string;project:string|null;name:string;status:string;started_at:number;usage:Charge}[]}
export type Fraction={total:number;passed:number;rate:number|null}
export type Summary={
  samples:number;runs:number;firstReview:Fraction;firstPass:Fraction;finalPass:Fraction;reviewsGiven:number;reviewsReported:number
  avgElapsed:number|null;avgActive:number|null;avgRepairs:number|null;avgFollowups:number|null
  avgCosts:{currency:string;amount:number;samples:number}[]
  lead:{samples:number;avgChildren:number;avgPeak:number;avgWait:number;childPass:Fraction}
}
export type Profile=Summary&{groups:(Summary&{key:string})[];models:(Summary&{key:string})[]
  recent:{run:string;worker:string;template:string;ended:number;final?:string;first?:string;model:string;repairs:number
    elapsed:number;firstReview?:string;usage:Charge;revisions:number;reviewer:boolean}[]}
export type Performance={templates:Record<string,Profile>;id:string;version:string|number;indexing:boolean;errors:number}

export function count(n:number){return n.toLocaleString('zh-CN')}
export function ratio(value:number|null){return value==null?'—':(value*100).toLocaleString('zh-CN',{maximumFractionDigits:2})+'%'}
export function price(currency:string,amount:number,precise=false){
  const prefix=currency==='CNY'?'¥':currency==='USD'?'US$':currency+' '
  const digits=precise||amount>0&&amount<1?4:2
  if(amount>0&&amount<0.0001)return '< '+prefix+'0.0001'
  return prefix+amount.toLocaleString('zh-CN',{minimumFractionDigits:2,maximumFractionDigits:digits})
}
export function money(data:Charge,precise=false){
  const known=Object.entries(data.costs).map(([unit,n])=>price(unit,n,precise))
  return known.length?(data.complete?'':'已知 ')+known.join(' + '):'费用未知'
}
export function duration(s?:number|null){
  if(s==null)return '—'
  if(s>0&&s<1)return '< 1 秒'
  const n=Math.round(s)
  if(n<60)return n+' 秒'
  const hour=Math.floor(n/3600),minute=Math.floor(n/60)%60,sec=n%60
  return (hour?hour+' 时 ':'')+(minute||hour?minute+' 分':'')+(sec?' '+sec+' 秒':'')
}
export const category:Record<string,string>={
  single:'单项验收',multiple:'多项验收',visual:'含图像要求',review:'独立复核',unspecified:'未划分验收项',
}
export const phases:Record<string,string>={
  model:'模型',tools:'其他工具',packaging:'打包',waiting:'等待',queued:'排队',operator:'人工接管',paused:'暂停',other:'其他',
}
export const verdict=(v?:string)=>v==='PASS'?'通过':v==='FAIL'?'未通过':v==='PARTIAL'?'部分通过':'未记录'
export const short=(id:string)=>id.match(/^n\d+(?=-)/)?.[0]??id
export function stamp(ts:number){
  return ts?new Date(ts*1000).toLocaleString('zh-CN',{year:'numeric',month:'numeric',day:'numeric',hour:'2-digit',minute:'2-digit'}):'未记录'
}
