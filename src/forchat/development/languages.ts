import {StreamLanguage} from '@codemirror/language'
import type {Extension} from '@codemirror/state'

export async function languageFor(path:string):Promise<[string,Extension]>{
  const ext=path.toLowerCase().split('.').pop()
  switch(ext){
    case 'js':case 'mjs':case 'cjs':case 'jsx':case 'ts':case 'tsx':case 'mts':case 'cts':{
      const typescript=ext.includes('ts')
      return [typescript?'TypeScript':'JavaScript',(await import('@codemirror/lang-javascript')).javascript({typescript,jsx:ext.endsWith('x')})]
    }
    case 'html':case 'htm':return ['HTML',(await import('@codemirror/lang-html')).html()]
    case 'css':return ['CSS',(await import('@codemirror/lang-css')).css()]
    case 'json':return ['JSON',(await import('@codemirror/lang-json')).json()]
    case 'md':case 'markdown':return ['Markdown',(await import('@codemirror/lang-markdown')).markdown()]
    case 'py':case 'pyi':return ['Python',(await import('@codemirror/lang-python')).python()]
    case 'ps1':case 'psm1':return ['PowerShell',StreamLanguage.define((await import('@codemirror/legacy-modes/mode/powershell')).powerShell)]
    case 'sh':case 'bash':return ['Shell',StreamLanguage.define((await import('@codemirror/legacy-modes/mode/shell')).shell)]
    case 'yml':case 'yaml':return ['YAML',StreamLanguage.define((await import('@codemirror/legacy-modes/mode/yaml')).yaml)]
    case 'c':case 'cpp':case 'cc':case 'h':case 'hpp':case 'java':case 'cs':{
      const mode=await import('@codemirror/legacy-modes/mode/clike')
      return [ext==='cs'?'C#':ext==='java'?'Java':'C/C++',StreamLanguage.define(ext==='cs'?mode.csharp:ext==='java'?mode.java:mode.cpp)]
    }
    case 'go':return ['Go',StreamLanguage.define((await import('@codemirror/legacy-modes/mode/go')).go)]
    case 'rs':return ['Rust',StreamLanguage.define((await import('@codemirror/legacy-modes/mode/rust')).rust)]
    default:return ['纯文本',[]]
  }
}
