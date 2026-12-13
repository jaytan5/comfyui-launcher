const assert = require('node:assert/strict');
const path = require('node:path');
const fs = require('node:fs');
const {chromium} = require('C:/Users/ASUS/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright');

const base = 'http://127.0.0.1:8190';
const out = path.resolve(__dirname, '../data/screenshots');

(async () => {
  fs.mkdirSync(out, {recursive:true});
  const browser = await chromium.launch({headless:true, executablePath:'C:/Program Files/Google/Chrome/Application/chrome.exe'});
  try {
    const context = await browser.newContext({viewport:{width:1440,height:810}});
    const snapshot = await (await context.request.get(base+'/api/status')).json();
    const bootstrap = await (await context.request.get(base+'/api/bootstrap')).json();
    const liveOnline = Boolean(snapshot.service.online);
    async function fixtureEditor(target) {
      await target.route(bootstrap.editor_url+'/', route => route.fulfill({contentType:'text/html',body:'<!doctype html><html><body style="margin:0;background:#171717;color:white"><canvas width="1440" height="754" aria-label="Isolated node canvas"></canvas></body></html>'}));
    }
    const page = await context.newPage();
    if(!liveOnline) {
      await fixtureEditor(page);
      const fixtureStatus=JSON.parse(JSON.stringify(snapshot));
      fixtureStatus.service={...snapshot.service,online:true,state:'running',queue_running:0,queue_pending:0};
      await page.route(base+'/api/status',route=>route.fulfill({json:fixtureStatus}));
    }
    const errors = [];
    page.on('pageerror', error => {if(error.stack?.includes(':8190/'))errors.push(error.message);});
    page.on('console', message => {if(message.type()==='error' && /Content Security Policy|Refused to frame/.test(message.text()))errors.push(message.text());});
    const response = await page.goto(base);
    await page.waitForFunction(() => document.querySelector('#connection').textContent.includes('本地已连接'));
    assert.equal(await page.locator('#comfy-frame').getAttribute('src'), null);
    assert(await page.evaluate(()=>document.documentElement.scrollHeight<=innerHeight),'The 16:9 desktop dashboard should fit the default viewport');
    await page.screenshot({path:path.join(out,'launcher-16-9.png'),fullPage:true});
    await page.locator('#page-home [data-editor]').click();
    await page.locator('#editor-workspace').waitFor({state:'visible'});
    assert(await page.locator('.app-shell').isHidden());
    const editorUrl = await page.locator('#comfy-frame').getAttribute('src');
    assert(response.headers()['content-security-policy'].includes(`frame-src ${new URL(editorUrl).origin}`));
    const frame = page.frameLocator('#comfy-frame');
    await frame.locator('canvas').first().waitFor({state:'visible',timeout:60000});
    if(liveOnline)await frame.locator('#splash-loader').waitFor({state:'hidden',timeout:60000});
    await page.locator('#editor-cover').waitFor({state:'hidden'});
    const editorFrame = await page.locator('#comfy-frame').contentFrame();
    await editorFrame.locator('body').evaluate(body => {body.dataset.launcherPersistence='kept';});
    await page.screenshot({path:path.join(out,liveOnline?'workspace-1440.png':'workspace-layout-1440.png')});

    await page.locator('#editor-back').click();
    assert(await page.locator('.app-shell').isVisible());
    await page.locator('.sidebar [data-editor]').click();
    assert.equal(await frame.locator('body').getAttribute('data-launcher-persistence'),'kept','Switching pages must keep the same iframe and node canvas');
    await page.locator('#editor-fullscreen').click();
    await page.waitForFunction(() => document.fullscreenElement?.id==='editor-workspace');
    await page.getByRole('button',{name:'退出全屏',exact:true}).click();
    await page.waitForFunction(() => !document.fullscreenElement);
    for(const width of [1440,768,390]) {
      await page.setViewportSize({width,height:810});
      const geometry = await page.evaluate(() => {
        const work=document.querySelector('#editor-workspace').getBoundingClientRect();
        const stage=document.querySelector('.editor-stage').getBoundingClientRect();
        return {overflow:document.documentElement.scrollWidth>innerWidth,width:work.width,height:work.height,expectedWidth:innerWidth,expectedHeight:innerHeight,stageBottom:stage.bottom};
      });
      assert(!geometry.overflow, `Workspace overflow at ${width}px`);
      assert.equal(geometry.width,geometry.expectedWidth);
      assert.equal(geometry.height,geometry.expectedHeight);
      assert.equal(geometry.stageBottom,geometry.expectedHeight);
    }

    async function simulatedStart(failure=false,insideWorkspace=false) {
      const simulated = await context.newPage();
      await fixtureEditor(simulated);
      let requested=false, polls=0;
      await simulated.route(base+'/api/start', async route => {
        assert.equal(route.request().method(),'POST');requested=true;
        await route.fulfill({json:{job_id:'workspace-start-check'}});
      });
      await simulated.route(base+'/api/status', async route => {
        const data=JSON.parse(JSON.stringify(snapshot));
        const completed=requested && ++polls>=2;
        data.service={online:completed&&!failure,managed:requested,stoppable:requested,state:completed&&!failure?'running':requested&&!completed?'starting':'offline',queue_running:0,queue_pending:0};
        data.jobs=requested?[{id:'workspace-start-check',title:'启动 ComfyUI',status:completed?(failure?'error':'success'):'running',log:['等待节点服务就绪'],result:{url:new URL(editorUrl).origin},error:failure?'启动检查模拟失败':undefined}]:[];
        await route.fulfill({json:data});
      });
      await simulated.goto(base);
      await simulated.getByRole('button',{name:'一键启动',exact:true}).waitFor();
      if(insideWorkspace){await simulated.locator('#page-home [data-editor]').click();await simulated.locator('#editor-start').click();}
      else await simulated.locator('#launch-button').click();
      if(failure){await simulated.locator('.toast.error').filter({hasText:'启动检查模拟失败'}).waitFor();assert(await simulated.locator('#editor-workspace').isHidden());}
      else{await simulated.locator('#editor-workspace').waitFor({state:'visible'});await simulated.waitForFunction(()=>document.querySelector('#comfy-frame').hasAttribute('src'));assert.equal(new URL(simulated.url()).hash,'#editor');}
      assert(requested,'Start action must be submitted');
      await simulated.close();
    }
    await simulatedStart();
    await simulatedStart(false,true);
    await simulatedStart(true);
    const after=await (await context.request.get(base+'/api/status')).json();
    assert.equal(after.service.online,snapshot.service.online);
    assert.equal(after.service.pid,snapshot.service.pid,'Read-only workspace checks must preserve the live ComfyUI process');
    assert.deepEqual(errors,[]);
    console.log(JSON.stringify({realEditorLoaded:liveOnline,isolatedFrameUsed:!liveOnline,preservedCanvas:true,fullscreenToggle:true,autoEnterAfterStartup:true,startFromWorkspace:true,startFailureStaysOnDashboard:true,responsiveWidths:[1440,768,390],serviceStatePreserved:true,comfyPid:after.service.pid,errors},null,2));
    await context.close();
  } finally {
    await browser.close();
  }
})().catch(error => {console.error(error);process.exitCode=1;});
