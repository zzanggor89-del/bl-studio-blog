import {findPage, connect} from './cdp_common.mjs';

const port = Number(process.argv[2] || 9222);
const sx = Number(process.argv[3] || 0);
const sy = Number(process.argv[4] || 0);
const ex = Number(process.argv[5] || 0);
const ey = Number(process.argv[6] || 0);
const needle = String(process.argv[7] || '');

try {
  const page = await findPage(port, needle);
  const client = connect(page.webSocketDebuggerUrl);
  await client.command('Input.dispatchMouseEvent', {type: 'mouseMoved', x: sx, y: sy, button: 'none'});
  await client.command('Input.dispatchMouseEvent', {type: 'mousePressed', x: sx, y: sy, button: 'left', clickCount: 1});
  for (let step = 1; step <= 10; step += 1) {
    const ratio = step / 10;
    await client.command('Input.dispatchMouseEvent', {
      type: 'mouseMoved',
      x: sx + (ex - sx) * ratio,
      y: sy + (ey - sy) * ratio,
      button: 'left',
      buttons: 1,
    });
  }
  await client.command('Input.dispatchMouseEvent', {type: 'mouseReleased', x: ex, y: ey, button: 'left', clickCount: 1});
  client.close();
  process.exit(0);
} catch (error) {
  console.error(String(error?.message || error));
  process.exit(1);
}
