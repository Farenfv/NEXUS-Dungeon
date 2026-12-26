import { spawn } from 'node:child_process'
import { mkdtempSync, writeFileSync } from 'node:fs'
import { join, resolve } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'
import assert from 'node:assert/strict'

const here = fileURLToPath(new URL('.', import.meta.url))
const backend = resolve(here, '../..')
const frontend = resolve(backend, '../frontend')
const { chromium, expect } = await import(pathToFileURL(join(frontend, 'node_modules/@playwright/test/index.mjs')))
const data = mkdtempSync(join(process.env.TMPDIR, 'nexus-mechanics-ui-'))
const env = { ...process.env, NEXUS_DB_PATH:join(data,'test.db'), NEXUS_FAKE_MODEL:'1',
  NEXUS_FAKE_DISCOVER:'1',NEXUS_NO_AUTO_BACKUP:'1',NEXUS_API_PORT:'8441',NEXUS_UI_PORT:'5191',NEXUS_UI_HOST:'127.0.0.1' }
delete env.PYTHONPATH
delete env.PYTHONHOME
const children = [], logs=[]
let browser
async function ready(url) {
  for(let i=0;i<100;i++) {
    try { if((await fetch(url)).ok) return } catch {}
    await new Promise(r=>setTimeout(r,100))
  }
  throw new Error('Test server not ready: '+url+'\n'+logs.join(''))
}
try {
  for (const [command,args,cwd] of [
    [join(backend,'venv/Scripts/python.exe'),['-E',join(here,'serve_test.py')],backend],
    [process.execPath,[join(frontend,'node_modules/vite/bin/vite.js'),'--port','5191'],frontend],
  ]) {
    const child=spawn(command,args,{cwd,env,stdio:['ignore','pipe','pipe']})
    children.push(child)
    child.stdout.on('data',data=>logs.push(String(data)))
    child.stderr.on('data',data=>logs.push(String(data)))
  }
  await Promise.all([ready('http://127.0.0.1:8441/api/health'),ready('http://127.0.0.1:5191')])
  browser=await chromium.launch({channel:'chrome',headless:true})
  const page=await browser.newPage({viewport:{width:390,height:844},isMobile:true,hasTouch:true})
  await page.goto('http://127.0.0.1:5191')
  const response=await page.request.post('http://127.0.0.1:5191/api/adventures',{data:{title:'Mechanics UI fixture',opening:'Start.'}})
  const aid=(await response.json()).id
  assert.ok(aid)
  await page.request.patch(`http://127.0.0.1:5191/api/adventures/${aid}`,{data:{track_state:false,auto_summarize:false}})
  await page.evaluate(async aid=>{
    const React=(await import('/node_modules/.vite/deps/react.js')).default
    const ReactDOM=(await import('/node_modules/.vite/deps/react-dom_client.js')).default
    const MechanicsTab=(await import('/src/components/MechanicsTab.tsx')).default
    const container=document.createElement('main')
    container.style.padding='12px'
    document.body.replaceChildren(container)
    ReactDOM.createRoot(container).render(React.createElement(MechanicsTab,{adventureId:aid,version:0}))
  },aid)
  await page.getByRole('button',{name:'Add script',exact:true}).click()
  await page.getByLabel('Script name', {exact:true}).fill('Actual dice')
  await page.getByLabel('Hook phase', {exact:true}).selectOption('output')
  await page.getByLabel('JavaScript source',{exact:true}).fill("state.n=(state.n||0)+1; const total=dice('1d6'); notify('Actual roll '+total); text += ' #'+state.n;")
  await page.getByRole('button',{name:'Save script',exact:true}).click()
  await expect(page.getByRole('button',{name:'Edit Actual dice'})).toBeVisible()
  await page.getByRole('button',{name:'Edit Actual dice'}).click()
  await page.getByLabel('Test text',{exact:true}).fill('Test prose')
  await page.getByRole('button',{name:'Run test (no save)',exact:true}).click()
  await expect(page.getByTestId('mechanics-test-result')).toContainText('Test prose #1')
  assert.equal((await (await page.request.get(`http://127.0.0.1:5191/api/adventures/${aid}/mechanics`)).json()).snapshot_message_id,null)
  await page.getByLabel('I trust this script and allow it to modify this adventure').check()
  await page.getByRole('button',{name:'Enable Actual dice',exact:true}).click()
  const turn=await page.request.post(`http://127.0.0.1:5191/api/adventures/${aid}/actions`,{data:{request_id:'ui-once'}})
  assert.equal(turn.status(),200)
  assert.match(await turn.text(),/#1/)
  await page.getByRole('button',{name:'Refresh mechanics',exact:true}).click()
  await expect(page.getByTestId('mechanics-state')).toContainText('"n": 1')
  await expect(page.getByTestId('mechanics-roll-log')).toContainText('1d6')
  await expect(page.getByTestId('mechanics-notifications')).toContainText('Actual roll')
  assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),'Phone horizontal overflow')
  await page.screenshot({path:join(data,'mechanics-phone.png'),fullPage:true})
  await page.getByRole('button',{name:'Disable Actual dice',exact:true}).click()
  await page.getByRole('button',{name:'Edit Actual dice'}).click()
  await page.getByLabel('JavaScript source',{exact:true}).fill('const modifier = ( =>')
  await page.getByRole('button',{name:'Save script',exact:true}).click()
  await page.getByRole('button',{name:'Edit Actual dice'}).click()
  await page.getByRole('button',{name:'Run test (no save)',exact:true}).click()
  await expect(page.getByRole('alert')).toContainText('SyntaxError')
  console.log(JSON.stringify({status:'passed',artifact:join(data,'mechanics-phone.png'),tested:['list','add','edit','explicit enable','sandbox test without state commit','real turn state','roll log','notifications','disable','syntax error','390x844 touch layout']}))
} catch(error) {
  writeFileSync(join(data,'server.log'),logs.join(''))
  console.error('Test artifacts: '+data)
  throw error
} finally {
  await browser?.close()
  await Promise.all(children.map(child=>new Promise(resolve=>{
    if(child.exitCode!==null) return resolve()
    child.once('exit',resolve)
    child.kill()
  })))
}
