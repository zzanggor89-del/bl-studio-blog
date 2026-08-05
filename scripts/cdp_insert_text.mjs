import {findPage, connect} from './cdp_common.mjs';

const port = Number(process.argv[2] || 9222);
const value = String(process.argv[3] || '');
const needle = String(process.argv[4] || '');

try {
  const page = await findPage(port, needle);
  const client = connect(page.webSocketDebuggerUrl);
  await client.command('Input.insertText', {text: value});
  client.close();
  process.exit(0);
} catch (error) {
  console.error(String(error?.message || error));
  process.exit(1);
}
