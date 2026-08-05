import json
import urllib.request

import websocket


pages = json.load(urllib.request.urlopen("http://127.0.0.1:9222/json"))
page = next(item for item in pages if "blog.naver.com/PostWriteForm" in item["url"])
socket = websocket.create_connection(page["webSocketDebuggerUrl"], timeout=5, suppress_origin=True)
expression = r"""JSON.stringify({
  url: location.href,
  buttons: [...document.querySelectorAll('button,[role="button"],a')]
    .filter((item) => { const box=item.getBoundingClientRect(); const style=getComputedStyle(item); return box.width>0 && box.height>0 && style.display!=='none' && style.visibility!=='hidden'; })
    .map((item) => { const box=item.getBoundingClientRect(); return {text:(item.innerText||item.textContent||'').replace(/\s+/g,' ').trim(), id:item.id, cls:String(item.className), aria:item.getAttribute('aria-label'), x:box.left+box.width/2, y:box.top+box.height/2}; })
    .filter((item) => item.text || item.id || item.aria),
  notices: [...document.querySelectorAll('[role="alert"],[role="dialog"],.se-popup,.layer,.modal,[class*="alert" i],[class*="toast" i]')]
    .filter((item) => item.getBoundingClientRect().width>0)
    .map((item) => ({cls:String(item.className), text:(item.innerText||item.textContent||'').replace(/\s+/g,' ').trim().slice(0,800)})),
  tags: [...document.querySelectorAll('input,textarea,[class*="tag" i]')]
    .filter((item) => { const box=item.getBoundingClientRect(); return box.width>0 && box.height>0; })
    .map((item) => ({tag:item.tagName,id:item.id,cls:String(item.className),value:item.value||'',text:(item.innerText||item.textContent||'').replace(/\s+/g,' ').trim().slice(0,300),placeholder:item.getAttribute('placeholder')}))
})"""
socket.send(json.dumps({"id": 1, "method": "Runtime.evaluate", "params": {"expression": expression, "returnByValue": True}}))
while True:
    response = json.loads(socket.recv())
    if response.get("id") == 1:
        print(response["result"]["result"].get("value", ""))
        break
socket.close()
