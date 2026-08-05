import {findPage, connect} from './cdp_common.mjs';

const port = Number(process.argv[2] || 9222);
const x = Number(process.argv[3] || 0);
const y = Number(process.argv[4] || 0);
const needle = String(process.argv[5] || '');

try {
  const page = await findPage(port, needle);
  const client = connect(page.webSocketDebuggerUrl);
  await client.command('Input.dispatchMouseEvent', {type: 'mouseMoved', x, y, button: 'none'});
  await client.command('Input.dispatchMouseEvent', {type: 'mousePressed', x, y, button: 'left', clickCount: 1});
  await client.command('Input.dispatchMouseEvent', {type: 'mouseReleased', x, y, button: 'left', clickCount: 1});
  client.close();
  process.exit(0);
} catch (error) {
  console.error(String(error?.message || error));
  process.exit(1);
}
