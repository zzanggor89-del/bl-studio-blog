import {findPage, connect} from './cdp_common.mjs';

const port = Number(process.argv[2] || 9222);
const needle = String(process.argv[3] || '');
const selector = String(process.argv[4] || '');

try {
  const page = await findPage(port, needle);
  const client = connect(page.webSocketDebuggerUrl);
  const expression = `(() => {
    if (${JSON.stringify(selector)} === '#attach-image') {
      document.querySelector('#mceu_0-open')?.click();
    }
    const node = document.querySelector(${JSON.stringify(selector)});
    // TinyMCE removes the attachment popup from layout as soon as focus
    // changes, while keeping the command node and its upload handler alive.
    // Requiring a visible client rect therefore rejects the valid command.
    if (!node) return null;
    const box = node.getBoundingClientRect();
    const x = box.left + box.width / 2;
    const y = box.top + box.height / 2;
    return {x, y, visible: box.width > 0 && box.height > 0 && x >= 0 && y >= 0 && x <= innerWidth && y <= innerHeight};
  })()`;
  const result = await client.command('Runtime.evaluate', {
    expression,
    userGesture: true,
    returnByValue: true,
  });
  const target = result?.result?.value;
  if (!target) {
    client.close();
    process.exit(2);
  }
  if (target.visible) {
    await client.command('Input.dispatchMouseEvent', {type: 'mouseMoved', x: target.x, y: target.y, button: 'none'});
    await client.command('Input.dispatchMouseEvent', {type: 'mousePressed', x: target.x, y: target.y, button: 'left', clickCount: 1});
    await client.command('Input.dispatchMouseEvent', {type: 'mouseReleased', x: target.x, y: target.y, button: 'left', clickCount: 1});
  } else {
    await client.command('Runtime.evaluate', {
      expression: `document.querySelector(${JSON.stringify(selector)})?.click()`,
      userGesture: true,
    });
  }
  client.close();
  process.exit(0);
} catch (error) {
  console.error(String(error?.message || error));
  process.exit(1);
}
