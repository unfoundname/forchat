import { StrictMode } from 'react'
import { flushSync } from 'react-dom'
import { createRoot } from 'react-dom/client'
import './style.css'
import { isForChat } from './forchat/mode'

const hosted=isForChat()
const root=createRoot(document.getElementById('root')!)
if(hosted&&window.top!==window)root.render(<p>请从桌面主窗口打开工作台。</p>)
else {
  // Resolve the one chosen entry before mounting any of its state. A failed
  // host chunk is never grounds for switching to a local demonstration.
  const entry=__FORCHAT_HOST__||hosted?import('./forchat/HostApp'):import('./App')
  void entry.then(({default:App})=>flushSync(()=>root.render(<StrictMode><App/></StrictMode>)))
    .catch(()=>root.render(<main role="alert">无法载入工作台资源，请检查前端安装。</main>))
}
