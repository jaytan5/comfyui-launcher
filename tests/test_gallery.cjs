const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');
const source = fs.readFileSync(path.join(__dirname, '../static/gallery/gallery.js'), 'utf8');
const functions = source.slice(0, source.indexOf("$('#refresh').onclick"));
const item = (id, version='1') => ({id,version,name:id+'.png',size:1024,modified:100,folder:''});
const page = (items,total=items.length) => ({items,total,folders:[],has_more:total>items.length});
function setup() {
  const elements = new Map();
  const element = selector => {
    if (!elements.has(selector)) {
      const el = { hidden: true, disabled: false, open: false, value: '', textContent: '', innerHTML: '', appendCalls: 0 };
      if (selector === '#image-grid') {
        el.insertAdjacentHTML = (_pos, html) => {
          el.appendCalls++;
          el.innerHTML += html;
        };
      }
      elements.set(selector, el);
    }
    return elements.get(selector);
  };
  const context = vm.createContext({ document: { querySelector: element }, window: { scrollY: 0 }, fetch: null });
  vm.runInContext(functions + ';globalThis.view={state,loadImages};', context);
  return { context, element, ...context.view };
}

test('visible first page updates and reuses original versioned URLs',async()=>{
  const v=setup();
  v.context.fetch=async()=>({ok:true,json:async()=>page([item('first')])});
  await v.loadImages(true);
  assert.match(v.element('#image-grid').innerHTML,/\/file\/first\?v=1/);
  v.context.fetch=async()=>({ok:true,json:async()=>page([item('new'),item('first')])});
  await v.loadImages(true,true);
  assert.equal(v.state.items[0].id,'new');
  assert.equal(v.element('#new-images').hidden,true);
});

test('unchanged polling does not rebuild the image list',async()=>{
  const v=setup();
  v.context.fetch=async()=>({ok:true,json:async()=>page([item('first')])});
  await v.loadImages(true);
  v.element('#image-grid').innerHTML='same DOM';
  await v.loadImages(true,true);
  assert.equal(v.element('#image-grid').innerHTML,'same DOM');
});

test('new files notify without moving a scrolled list or an open image',async()=>{
  for(const viewing of ['scrolled','dialog']){
    const v=setup();
    v.context.fetch=async()=>({ok:true,json:async()=>page([item('first')])});
    await v.loadImages(true);
    if(viewing==='scrolled')v.context.window.scrollY=600;else v.element('#viewer').open=true;
    v.context.fetch=async()=>({ok:true,json:async()=>page([item('new'),item('first')])});
    await v.loadImages(true,true);
    assert.equal(v.state.items[0].id,'first');
    assert.equal(v.element('#new-images').hidden,false);
  }
});

test('a search change during an in-flight request discards the stale result',async()=>{
  const v=setup();let finish;let calls=0;
  v.context.fetch=async()=>{
    if(++calls===1)await new Promise(resolve=>finish=resolve);
    return {ok:true,json:async()=>page([item(calls===1?'stale':'match')])};
  };
  const pending=v.loadImages(true);
  v.state.query='match';await v.loadImages(true);finish();await pending;
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(v.state.items[0].id,'match');
  assert.equal(calls,2);
});

test('loading more appends cards incrementally without rebuilding existing grid or unchanged folders', async () => {
  const v = setup();
  const firstPage = { items: [item('first')], total: 2, folders: ['portraits'], has_more: true };
  const secondPage = { items: [item('second')], total: 2, folders: ['portraits'], has_more: false };
  v.context.fetch = async () => ({ ok: true, json: async () => firstPage });
  await v.loadImages(true);
  v.element('#folder').innerHTML = 'SENTINEL_OPTIONS';
  v.context.fetch = async () => ({ ok: true, json: async () => secondPage });
  await v.loadImages(false);
  assert.equal(v.element('#image-grid').appendCalls, 1);
  assert.match(v.element('#image-grid').innerHTML, /\/file\/first\?v=1/);
  assert.match(v.element('#image-grid').innerHTML, /\/file\/second\?v=1/);
  assert.equal(v.element('#folder').innerHTML, 'SENTINEL_OPTIONS');
});
