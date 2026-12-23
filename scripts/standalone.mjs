// The dev server and normal site load each work surface on demand. Produce a
// separate inline build so the portable copy needs neither HTTP nor a network.
import { writeFile } from 'node:fs/promises'
import { build } from 'vite'

const { output } = await build({
  logLevel: 'error',
  build: { write:false, rolldownOptions:{output:{codeSplitting:false}} },
})
const index = output.find(entry=>entry.fileName==='index.html')
const chunks = output.filter(entry=>entry.type==='chunk')
if (!index || chunks.length!==1) throw new Error('Expected a single-file JS bundle')
let html = String(index.source)
for (const [tag,path] of html.matchAll(/<(?:script[^>]*src|link[^>]*href)="\.\/(assets\/[^"]+)"[^>]*>(?:<\/script>)?/g)) {
  const entry = output.find(asset=>asset.fileName===path)
  if (!entry) throw new Error('Missing build asset '+path)
  html = html.replace(tag, () => entry.type==='asset'
    ? '<style>' + entry.source + '</style>'
    : '<script type="module">' + entry.code.replaceAll('</script', '<\\/script') + '</script>')
}
await writeFile('dist/workbench.html', html)


