import {findPage, connect} from './cdp_common.mjs';

const port = Number(process.argv[2] || 9222);
const encoded = String(process.argv[3] || '');
const needle = String(process.argv[4] || 'blog.naver.com/PostWriteForm');
const links = JSON.parse(Buffer.from(encoded, 'base64url').toString('utf8'));
const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

async function evaluate(client, expression) {
  const response = await client.command('Runtime.evaluate', {expression, returnByValue: true});
  return response?.result?.value;
}

async function click(client, x, y) {
  await client.command('Input.dispatchMouseEvent', {type: 'mouseMoved', x, y, button: 'none'});
  await client.command('Input.dispatchMouseEvent', {type: 'mousePressed', x, y, button: 'left', clickCount: 1});
  await client.command('Input.dispatchMouseEvent', {type: 'mouseReleased', x, y, button: 'left', clickCount: 1});
}

async function drag(client, start, end) {
  await client.command('Input.dispatchMouseEvent', {type: 'mouseMoved', x: start.x, y: start.y, button: 'none'});
  await client.command('Input.dispatchMouseEvent', {type: 'mousePressed', x: start.x, y: start.y, button: 'left', clickCount: 1});
  for (let step = 1; step <= 12; step += 1) {
    const ratio = step / 12;
    await client.command('Input.dispatchMouseEvent', {
      type: 'mouseMoved',
      x: start.x + (end.x - start.x) * ratio,
      y: start.y + (end.y - start.y) * ratio,
      button: 'left',
      buttons: 1,
    });
  }
  await client.command('Input.dispatchMouseEvent', {type: 'mouseReleased', x: end.x, y: end.y, button: 'left', clickCount: 1});
}

const page = await findPage(port, needle);
const client = connect(page.webSocketDebuggerUrl);
let linked = 0;
const failures = [];

try {
  for (const item of links) {
    const title = String(item?.title || '').trim();
    const url = String(item?.url || '').trim();
    if (!title || !/^https?:\/\//i.test(url)) continue;
    const titleJson = JSON.stringify(title);
    const urlJson = JSON.stringify(url);
    const already = await evaluate(client, `(()=>[...document.querySelectorAll('.se-link[data-href]')].some(x=>(x.innerText||'').trim()===${titleJson}&&String(x.dataset.href||'').includes(${urlJson})))()`);
    if (already) { linked += 1; continue; }

    const found = await evaluate(client, `(()=>{const e=[...document.querySelectorAll('.se-text-paragraph')].filter(x=>x.offsetParent&&x.innerText.includes(${titleJson})).at(-1);if(!e)return false;e.scrollIntoView({block:'center',inline:'nearest'});return true})()`);
    if (!found) { failures.push({title, stage:'find'}); continue; }
    await wait(180);

    const position = await evaluate(client, `(()=>{const expected=${titleJson};const root=[...document.querySelectorAll('.se-text-paragraph')].filter(x=>x.offsetParent&&x.innerText.includes(expected)).at(-1);if(!root)return null;const w=document.createTreeWalker(root,NodeFilter.SHOW_TEXT);let n,m;while(n=w.nextNode()){const o=String(n.nodeValue||'').indexOf(expected);if(o>=0)m={n,o}}if(!m)return null;const a=document.createRange();a.setStart(m.n,m.o);a.setEnd(m.n,m.o+1);const b=document.createRange();b.setStart(m.n,m.o+expected.length-1);b.setEnd(m.n,m.o+expected.length);const x=a.getBoundingClientRect(),y=b.getBoundingClientRect();if(!x.width||!y.width)return null;return {start:{x:x.left+1,y:x.top+x.height/2},end:{x:y.right-1,y:y.top+y.height/2}}})()`);
    if (!position) { failures.push({title, stage:'locate'}); continue; }
    await drag(client, position.start, position.end);
    await wait(180);

    const toolbar = await evaluate(client, `(()=>{const x=document.querySelector('button[data-name="text-link"].se-link-toolbar-button')||document.querySelector('button[data-name="text-link"]');if(!x?.offsetParent)return null;const r=x.getBoundingClientRect();return {x:r.left+r.width/2,y:r.top+r.height/2}})()`);
    if (!toolbar) { failures.push({title, stage:'toolbar'}); continue; }
    await click(client, toolbar.x, toolbar.y);
    await wait(180);

    const layer = await evaluate(client, `(()=>{const a=document.querySelector('.se-custom-layer-link-input'),b=document.querySelector('.se-custom-layer-link-apply-button');if(!a?.offsetParent||!b?.offsetParent)return null;const x=a.getBoundingClientRect(),y=b.getBoundingClientRect();return {input:{x:x.left+x.width/2,y:x.top+x.height/2},submit:{x:y.left+y.width/2,y:y.top+y.height/2}}})()`);
    if (!layer) { failures.push({title, stage:'layer'}); continue; }
    await click(client, layer.input.x, layer.input.y);
    await client.command('Input.insertText', {text: url});
    await wait(120);
    await click(client, layer.submit.x, layer.submit.y);
    await wait(260);

    const verified = await evaluate(client, `(()=>[...document.querySelectorAll('.se-link[data-href]')].some(x=>(x.innerText||'').trim()===${titleJson}&&String(x.dataset.href||'').includes(${urlJson})))()`);
    if (verified) linked += 1;
    else failures.push({title, stage:'verify'});
  }
  console.log(JSON.stringify({linked, total: links.length, failures}));
  client.close();
  process.exit(0);
} catch (error) {
  console.log(JSON.stringify({linked, total: links.length, failures, error: String(error?.message || error)}));
  client.close();
  process.exit(1);
}
