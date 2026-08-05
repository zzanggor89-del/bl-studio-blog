import {findPage, connect} from './cdp_common.mjs';

const port = Number(process.argv[2] || 9222);
const platform = String(process.argv[3] || 'naver');
const needle = platform === 'tistory' ? '/manage/newpost' : 'blog.naver.com/PostWriteForm';
const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

try {
  const page = await findPage(port, needle);
  const client = connect(page.webSocketDebuggerUrl);

  const click = async (selector, textPattern = '') => {
    const expression = `(() => {
      const visible = (node) => { const b=node?.getBoundingClientRect?.(); return Boolean(b && b.width>0 && b.height>0); };
      let node = document.querySelector(${JSON.stringify(selector)});
      if (!visible(node) && ${JSON.stringify(textPattern)}) {
        const rx = new RegExp(${JSON.stringify(textPattern)});
        node = [...document.querySelectorAll('button,[role="button"],label')]
          .find((item) => visible(item) && rx.test(String(item.innerText || item.textContent || '').replace(/\\s+/g,' ').trim()));
      }
      if (!visible(node)) return null;
      node.scrollIntoView?.({block:'center', inline:'center', behavior:'instant'});
      const b=node.getBoundingClientRect();
      return {x:b.left+b.width/2,y:b.top+b.height/2};
    })()`;
    const evaluated = await client.command('Runtime.evaluate', {expression, returnByValue: true});
    const point = evaluated?.result?.value;
    if (!point) return false;
    await client.command('Input.dispatchMouseEvent', {type:'mouseMoved',x:point.x,y:point.y,button:'none'});
    await client.command('Input.dispatchMouseEvent', {type:'mousePressed',x:point.x,y:point.y,button:'left',clickCount:1});
    await client.command('Input.dispatchMouseEvent', {type:'mouseReleased',x:point.x,y:point.y,button:'left',clickCount:1});
    return true;
  };
  const exists = async (selector) => {
    const checked = await client.command('Runtime.evaluate', {
      expression: `Boolean(document.querySelector(${JSON.stringify(selector)}))`,
      returnByValue: true,
    });
    return checked?.result?.value === true;
  };
  const domClick = async (selector) => {
    const clicked = await client.command('Runtime.evaluate', {
      expression: `(() => { const n=document.querySelector(${JSON.stringify(selector)}); if(!n)return false; n.click(); return true; })()`,
      userGesture: true,
      returnByValue: true,
    });
    return clicked?.result?.value === true;
  };

  if (platform === 'tistory') {
    // Tistory does not automatically make a clipboard-pasted body image the
    // representative image. Selecting an image exposes a separate overlay
    // (`.mce-represent-image-btn`) outside the normal image toolbar. Select
    // the first completed body image, press that overlay, and verify the
    // editor's own representative-image state before opening the publish
    // layer.
    let hasBodyImages = false;
    let representativeSelected = false;
    for (let attempt = 0; attempt < 20; attempt += 1) {
      const selected = await client.command('Runtime.evaluate', {
        expression: `(() => {
          const editor=window.tinymce?.get?.('editor-tistory');
          const image=editor?.getBody?.()?.querySelector('figure[data-ke-type="image"] img');
          if (!editor || !image) return {hasImage:false, uploaded:false, selected:false};
          const source=String(image.currentSrc || image.src || '');
          const uploaded=/^(?:https?:)?\\/\\//i.test(source) && !/^(?:blob|data):/i.test(source);
          if (!uploaded) return {hasImage:true, uploaded:false, selected:false};
          editor.selection.select(image);
          editor.nodeChanged({selectionChange:true});
          editor.focus();
          return {hasImage:true, uploaded:true, selected:true};
        })()`,
        returnByValue: true,
      });
      const state = selected?.result?.value || {};
      hasBodyImages = state.hasImage === true;
      if (!hasBodyImages) break;
      if (!state.uploaded) {
        await wait(500);
        continue;
      }
      await wait(250);
      const overlay = await client.command('Runtime.evaluate', {
        expression: `(() => {
          const button=document.querySelector('.mce-represent-image-btn');
          if (!button) return {found:false, active:false};
          if (!button.classList.contains('active')) button.click();
          return {found:true, active:button.classList.contains('active')};
        })()`,
        userGesture: true,
        returnByValue: true,
      });
      const overlayState = overlay?.result?.value || {};
      await wait(250);
      const verified = await client.command('Runtime.evaluate', {
        expression: `(() => {
          const editor=window.tinymce?.get?.('editor-tistory');
          const image=editor?.getBody?.()?.querySelector('figure[data-ke-type="image"] img');
          const representative=String(editor?._getkRepresentationImageUrl?.() || '');
          return Boolean(image && representative && representative === String(image.currentSrc || image.src || ''));
        })()`,
        returnByValue: true,
      });
      representativeSelected = overlayState.found === true && verified?.result?.value === true;
      if (representativeSelected) break;
      await wait(400);
    }
    if (hasBodyImages && !representativeSelected) {
      throw new Error('tistory representative image could not be selected');
    }

    const opened = await click('#publish-layer-btn', '^(?:완료|발행)$');
    if (!opened) throw new Error('publish layer button not found');
    await wait(900);
    if (!await exists('#publish-btn')) {
      await domClick('#publish-layer-btn');
      await wait(900);
    }
    // Tistory derives the representative thumbnail from the first completed
    // body image.  The publish layer can open before that thumbnail state is
    // committed, which publishes a post without an explicit cover in the
    // management screen. Wait for the real thumbnail and refresh the layer
    // once before allowing publication.
    let representativeReady = false;
    for (let attempt = 0; attempt < 20; attempt += 1) {
      const state = await client.command('Runtime.evaluate', {
        expression: `(() => {
          const frame=document.querySelector('#editor-tistory_ifr');
          const imageCount=frame?.contentDocument?.querySelectorAll('figure[data-ke-type="image"] img, img')?.length || 0;
          const thumb=document.querySelector('.box_thumb .thumb_g');
          const background=String(thumb?.style?.backgroundImage || getComputedStyle(thumb || document.body).backgroundImage || '');
          return {imageCount, representative:Boolean(thumb && /url\\(/i.test(background))};
        })()`,
        returnByValue: true,
      });
      const value = state?.result?.value || {};
      hasBodyImages = Number(value.imageCount || 0) > 0;
      representativeReady = value.representative === true;
      if (!hasBodyImages || representativeReady) break;
      if (attempt === 8) {
        await domClick('#unpublish-btn');
        await wait(500);
        await domClick('#publish-layer-btn');
        await wait(900);
      } else {
        await wait(500);
      }
    }
    if (hasBodyImages && !representativeReady) {
      throw new Error('tistory representative image was not ready');
    }
    // Tistory renders the label text with a zero-height box. Click the real
    // radio input instead and verify that React accepted the state change.
    if (!await click('#open20, #open_public')) {
      throw new Error('tistory public visibility control not found');
    }
    await wait(500);
    const isPublic = await client.command('Runtime.evaluate', {
      expression: `Boolean(document.querySelector('#open20, #open_public')?.checked)`,
      returnByValue: true,
    });
    if (isPublic?.result?.value !== true) throw new Error('tistory public visibility was not selected');
    // The final button can sit below the visible viewport inside Tistory's
    // fixed publish layer. A trusted DOM click is reliable there, while CDP
    // coordinate dispatch outside the viewport is silently ignored.
    if (!await domClick('#publish-btn')) throw new Error('tistory final publish button not found');
    // A click alone is not success. Tistory must leave the editor (or close it).
    let published = false;
    for (let attempt = 0; attempt < 20; attempt += 1) {
      await wait(500);
      try {
        const state = await client.command('Runtime.evaluate', {
          expression: `({url:location.href, editor:Boolean(document.querySelector('#publish-layer-btn'))})`,
          returnByValue: true,
        });
        const value = state?.result?.value || {};
        if (!String(value.url || '').includes('/manage/newpost') || !value.editor) {
          published = true;
          break;
        }
        if (attempt === 7 || attempt === 15) {
          await domClick('#publish-btn');
        }
      } catch {
        published = true;
        break;
      }
    }
    if (!published) throw new Error('tistory did not leave the editor after publish');
  } else {
    const opened = await click('.publish_btn__m9KHH', '^(?:완료|발행)$');
    if (!opened) throw new Error('publish layer button not found');
    await wait(1200);
    if (!await click('.confirm_btn__WEaBq', '^발행$')) throw new Error('naver final publish button not found');
    let published = false;
    for (let attempt = 0; attempt < 30; attempt += 1) {
      await wait(500);
      try {
        const state = await client.command('Runtime.evaluate', {
          expression: `({url:location.href, confirm:Boolean(document.querySelector('.confirm_btn__WEaBq'))})`,
          returnByValue: true,
        });
        const value = state?.result?.value || {};
        if (!/PostWriteForm|PostWrite/i.test(String(value.url || ''))) {
          published = true;
          break;
        }
        // Naver occasionally redraws the final layer while saving tags or
        // images. Resolve and retry the live confirmation button.
        if (attempt === 5 || attempt === 12) {
          await click('.confirm_btn__WEaBq', '^발행$');
        }
      } catch {
        published = true;
        break;
      }
    }
    if (!published) throw new Error('naver did not leave the editor after publish');
  }
  client.close();
  process.exit(0);
} catch (error) {
  console.error(String(error?.message || error));
  process.exit(1);
}
