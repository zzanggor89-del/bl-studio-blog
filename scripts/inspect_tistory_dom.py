import json
import urllib.request

import websocket


pages = json.load(urllib.request.urlopen("http://127.0.0.1:9222/json"))
page = next(item for item in pages if "tistory.com/manage/newpost" in item["url"])
socket = websocket.create_connection(page["webSocketDebuggerUrl"], timeout=5, suppress_origin=True)
expression = r"""JSON.stringify({
  url: location.href,
  buttons: [...document.querySelectorAll('button,[role="button"],a')]
    .filter((item) => { const box=item.getBoundingClientRect(); const style=getComputedStyle(item); return box.width>0 && box.height>0 && style.display!=='none' && style.visibility!=='hidden'; })
    .map((item) => { const box=item.getBoundingClientRect(); return {text:(item.innerText||item.textContent||'').replace(/\s+/g,' ').trim(), id:item.id, cls:String(item.className), aria:item.getAttribute('aria-label'), x:box.left+box.width/2, y:box.top+box.height/2, w:box.width, h:box.height}; })
    .filter((item) => item.text || item.id || item.aria),
  dialogs: [...document.querySelectorAll('[role="dialog"],.layer,.modal,.dialog')]
    .filter((item) => item.getBoundingClientRect().width>0)
    .map((item) => ({cls:String(item.className), text:(item.innerText||'').replace(/\s+/g,' ').trim().slice(0,500)})),
  menuitems: [...document.querySelectorAll('[role="menuitem"], .mce-menu-item')]
    .map((item) => { const box=item.getBoundingClientRect(); return {text:(item.innerText||item.textContent||'').replace(/\s+/g,' ').trim(), id:item.id, cls:String(item.className), html:item.outerHTML.slice(0,500), x:box.left+box.width/2, y:box.top+box.height/2, w:box.width, h:box.height}; }),
  files: [...document.querySelectorAll('input[type="file"]')]
    .map((item) => ({id:item.id, cls:String(item.className), name:item.name, accept:item.accept, html:item.outerHTML.slice(0,500)})),
  visibility: [...document.querySelectorAll('input[type="radio"],label,[role="radio"]')]
    .map((item) => { const box=item.getBoundingClientRect(); return {tag:item.tagName, text:(item.innerText||item.textContent||'').replace(/\s+/g,' ').trim(), id:item.id, for:item.getAttribute('for'), value:item.value||item.getAttribute('value'), checked:item.checked, cls:String(item.className), x:box.left+box.width/2, y:box.top+box.height/2, w:box.width, h:box.height}; })
})"""
socket.send(json.dumps({"id": 1, "method": "Runtime.evaluate", "params": {"expression": expression, "returnByValue": True}}))
while True:
    response = json.loads(socket.recv())
    if response.get("id") == 1:
        print(response["result"]["result"].get("value", ""))
        break
socket.close()
