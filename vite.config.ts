import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import {readFileSync} from 'node:fs'
import ts from 'typescript'

export default defineConfig(({mode})=>({
  base: './',
  plugins: [react(),mode==='forchat'&&{
    name:'forchat-storage-boundary',
    generateBundle(_,bundle){
      // One implementation for inert documents, loopback previews and the desktop browser.
      // The two isolated renderers load this asset without the workbench or any app API.
      const source=readFileSync(new URL('./src/files/elementProbe.ts',import.meta.url),'utf8')
      const {outputText}=ts.transpileModule(source,{compilerOptions:{
        target:ts.ScriptTarget.ES2022,module:ts.ModuleKind.CommonJS,removeComments:true,
      }})
      this.emitFile({type:'asset',fileName:'assets/element-probe.js',
        source:'(()=>{const exports={};\n'+outputText+'\nreturn exports})()'})
      for(const file of Object.values(bundle)) {
        if(file.type!=='chunk')continue
        if(/workbench\.v1\.|workbench\.attachments|\b(?:indexedDB|sessionStorage)\b/.test(file.code))
          this.error('正式工作台含有离线演示或本地业务存储代码，检查 '+file.fileName)
      }
    },
  }],
  define: { __FORCHAT_HOST__: JSON.stringify(mode==='forchat') },
  build: { outDir: mode==='forchat'?'dist-forchat':'dist', modulePreload: false, cssCodeSplit: false },
}))
