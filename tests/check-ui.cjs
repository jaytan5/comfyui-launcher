const {chromium}=require('C:/Users/ASUS/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright');
const path=require('path');
const fs=require('fs');
(async()=>{
  const out=path.resolve(__dirname,'../data/screenshots');fs.mkdirSync(out,{recursive:true});
  const browser=await chromium.launch({headless:true,executablePath:'C:/Program Files/Google/Chrome/Application/chrome.exe'});
  const page=await browser.newPage({viewport:{width:1360,height:1000}});
  const errors=[];page.on('pageerror',e=>errors.push(e.message));
  page.on('console',m=>{if(m.type()==='error')errors.push(m.text());});
  await page.goto('http://127.0.0.1:8190');
  await page.waitForFunction(()=>document.querySelector('#home-models').textContent.includes('48 个'));
  if(await page.locator('svg.lucide').count()<20)throw new Error('Icons missing');
  const reports=[];
  for(const width of [1360,768,390]){
    await page.setViewportSize({width,height:1100});
    for(const name of ['home','models','nodes','gpu','environment']){
      await page.locator(`[data-page="${name}"]`).click();
      await page.waitForTimeout(200);
      reports.push(await page.evaluate(name=>({page:name,width:innerWidth,overflow:document.documentElement.scrollWidth>innerWidth}),name));
      await page.screenshot({path:path.join(out,`${name}-${width}.png`),fullPage:true});
    }
  }
  await page.setViewportSize({width:1360,height:1000});
  await page.locator('[data-page="models"]').click();
  await page.locator('#model-search').fill('qwen');
  const found=await page.locator('#model-list tr').count();if(!found||found>=48)throw new Error('Search did not filter');
  await page.locator('#model-search').fill('definitely-no-model-123');
  if(!await page.locator('#model-empty').isVisible())throw new Error('Empty state failed');
  await page.locator('#model-search').fill('');
  await page.locator('#import-model').click();await page.getByRole('dialog').waitFor();await page.locator('#cancel-import').click();
  await page.locator('#settings-button').click();await page.getByRole('dialog').waitFor();await page.locator('#cancel-settings').click();
  await page.locator('#logs-button').click();await page.getByRole('dialog').waitFor();await page.locator('#modal-close').click();
  const runtimeErrors=[...errors];
  const http=await page.evaluate(async()=>{
    const boot=await (await fetch('/api/bootstrap')).json();
    const denied=await fetch('/api/config',{method:'POST',headers:{'Content-Type':'application/json'},body:'{}'});
    const traversal=await fetch('/api/reveal',{method:'POST',headers:{'Content-Type':'application/json','X-Launcher-Token':boot.token},body:JSON.stringify({kind:'model',path:'../../main.py'})});
    return {withoutToken:denied.status,traversal:traversal.status};
  });
  console.log(JSON.stringify({reports,errors:runtimeErrors,filteredModels:found,http},null,2));
  if(runtimeErrors.length||reports.some(r=>r.overflow)||http.withoutToken!==403||http.traversal!==400)process.exitCode=1;
  await browser.close();
})().catch(e=>{console.error(e);process.exit(1);});
