# -*- coding: utf-8 -*-
"""最小 Chrome DevTools Protocol 客户端（只用标准库）。

盒子（``HSAng.exe``）内嵌 CEF。只要盒子带 ``--remote-debugging-port=9222``
启动，就能用 ``GET /json/list`` 列出页面，再对目标页开一条 WebSocket 发
``Runtime.evaluate``，直接读到覆盖层网页里的可见文字，从而跳过整屏 OCR。

这里只实现本项目需要的两条能力：
  * :func:`list_pages`：``GET /json/list``，只保留 ``type=page`` 且有
    ``webSocketDebuggerUrl`` 的项；
  * :class:`DevToolsSocket.evaluate`：发一条 ``Runtime.evaluate``，按 ``id``
    匹配响应并取字符串结果。

不新增任何第三方依赖（``urllib`` / ``socket`` / ``base64`` / ``hashlib`` /
``struct`` / ``os`` / ``time`` 即可），也不做会改变页面行为的注入——只读。
"""

from __future__ import annotations

import base64
import json
import os
import socket
import struct
import time
import urllib.request
from urllib.parse import urlsplit

DEFAULT_PORT = 9222

# 默认读取表达式：取 ``document.body.innerText``（只含“可见”文字，面板隐藏
# 时天然为空），再拼上同源 iframe 里能读到的文字；末尾按长度截断，避免异常
# 页面把巨量文本带回来。
DEFAULT_EXPRESSION = (
    "(function(){"
    "var out=document.body?document.body.innerText:'';"
    "var frames=document.querySelectorAll('iframe');"
    "for(var i=0;i<frames.length;i++){"
    "try{var doc=frames[i].contentDocument;"
    "if(doc&&doc.body){out+='\\n'+doc.body.innerText;}}catch(e){}"
    "}"
    "return out.slice(0,20000);"
    "})()"
)

# 记牌器（client-jipaiqi/ladder / ladder-opp）React Fiber 状态只读提取表达式：
# 不依赖混淆组件名，按卡牌数组字段特征识别 deck / hand / used(含qp弃牌标志) / deck_extra。
TRACKER_STATE_EXPRESSION = (
    "(function(){"
    "try{"
    "var root=document.querySelector('#root');"
    "if(!root)return '';"
    "var ks=Object.keys(root),ckey=null;"
    "for(var i=0;i<ks.length;i++){if(ks[i].indexOf('__reactContainer$')===0){ckey=ks[i];break;}}"
    "if(!ckey)return '';"
    "function mapCard(c,extra){"
    "var o={id:String(c.CardID||c.cardId||''),name:String(c.name_cn||''),ct:String(c.CardType||''),num:Number(c.num||1)};"
    "if(typeof c.ysk!=='undefined')o.ysk=Number(c.ysk||0);"
    "if(typeof c.qp!=='undefined')o.qp=Number(c.qp||0);"
    "if(typeof c.PositionText!=='undefined')o.pos=String(c.PositionText||'');"
    "if(c.OriginName)o.origin=String(c.OriginName);"
    "if(extra&&c.SpecialCardID)o.special_id=String(c.SpecialCardID);"
    "return o;"
    "}"
    "var seen=new Set(),q=[root[ckey]],steps=0,used=[],hand=[],deck=[],deck_extra=[];"
    "while(q.length&&steps<400){"
    "steps++;var f=q.shift();if(!f||seen.has(f))continue;seen.add(f);"
    "var ms=f.memoizedState,hidx=0,fArrs=[];"
    "while(ms&&hidx<30){"
    "hidx++;var v=ms.memoizedState;"
    "if(Array.isArray(v)&&v.length>0&&v[0]&&typeof v[0]==='object'&&(v[0].CardID||v[0].cardId)){"
    "fArrs.push({idx:hidx,arr:v});"
    "if(!used.length&&typeof v[0].qp!=='undefined'){used=v.map(function(c){return mapCard(c,false);});}"
    "}ms=ms.next;}"
    "var handPos=-1;"
    "for(var j=0;j<fArrs.length;j++){if(typeof fArrs[j].arr[0].PositionText!=='undefined'){handPos=j;break;}}"
    "if(handPos>=0&&!hand.length){"
    "hand=fArrs[handPos].arr.map(function(c){return mapCard(c,false);});"
    "if(handPos>0&&!deck.length&&typeof fArrs[handPos-1].arr[0].qp==='undefined'){"
    "deck=fArrs[handPos-1].arr.map(function(c){return mapCard(c,false);});"
    "}"
    "for(var k=handPos+1;k<fArrs.length;k++){"
    "if(typeof fArrs[k].arr[0].qp==='undefined'){"
    "for(var m=0;m<fArrs[k].arr.length;m++)deck_extra.push(mapCard(fArrs[k].arr[m],true));"
    "}}}"
    "if(f.child)q.push(f.child);if(f.sibling)q.push(f.sibling);"
    "}"
    "if(!deck.length&&!hand.length&&!used.length&&!deck_extra.length)return '';"
    "return JSON.stringify({deck:deck,hand:hand,used:used,deck_extra:deck_extra});"
    "}catch(e){return '';}"
    "})()"
)

# 账号与盒子运行时元信息只读提取表达式（myBtag / 记牌器开关 / 页面文本）：
BOX_META_EXPRESSION = (
    "(function(){"
    "try{"
    "var text=(document.body&&document.body.innerText||'').slice(0,4000);"
    "var btag='',settings={};"
    "var root=document.querySelector('#root');"
    "var ks=root?Object.keys(root):[],ckey=null;"
    "for(var i=0;i<ks.length;i++){if(ks[i].indexOf('__reactContainer$')===0){ckey=ks[i];break;}}"
    "if(ckey){"
    "var seen=new Set(),q=[root[ckey]],steps=0;"
    "while(q.length&&steps<250){"
    "steps++;var f=q.shift();if(!f||seen.has(f))continue;seen.add(f);"
    "var ms=f.memoizedState,h=0;"
    "while(ms&&h<20){"
    "h++;var v=ms.memoizedState;"
    "if(v&&typeof v==='object'&&!Array.isArray(v)&&!v.$$typeof&&!v.nodeType){"
    "if(typeof v.myBtag==='string'&&v.myBtag)btag=v.myBtag;"
    "if(typeof v.isShowLadderCemetery!=='undefined')settings.isShowLadderCemetery=Boolean(v.isShowLadderCemetery);"
    "if(typeof v.isShowLadderRecommend!=='undefined')settings.isShowLadderRecommend=Boolean(v.isShowLadderRecommend);"
    "if(typeof v.checkOppEnable!=='undefined')settings.checkOppEnable=Boolean(v.checkOppEnable);"
    "if(typeof v.dataSource==='string'&&v.dataSource)settings.dataSource=v.dataSource;"
    "}ms=ms.next;}"
    "if(f.child)q.push(f.child);if(f.sibling)q.push(f.sibling);"
    "}}"
    "return JSON.stringify({btag:btag,settings:settings,text:text});"
    "}catch(e){return '';}"
    "})()"
)


class DevToolsError(RuntimeError):
    """CDP 读取失败（连接、握手、协议或超时）。"""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def is_box_page(page: dict, port: int) -> bool:
    try:
        url = urlsplit(page.get("url") or "")
        ws = urlsplit(page.get("webSocketDebuggerUrl") or "")
        domain = url.hostname or ""
        return (url.scheme == "https"
                and (domain == "lushi.163.com" or domain.endswith(".lushi.163.com"))
                and ws.scheme == "ws" and ws.hostname in ("127.0.0.1", "localhost")
                and ws.port == port and ws.path.startswith("/devtools/page/")
                and ws.username is None and ws.password is None)
    except (TypeError, ValueError):
        return False


def _http_json(host: str, port: int, path: str, timeout: float):
    """读一个本机 CDP HTTP 接口并解析 JSON。

    显式用空的 ``ProxyHandler``：公司/盒子常配系统代理，代理会把
    ``127.0.0.1`` 也转发出去，导致“端口明明开着却连不上”。
    """
    if host != "127.0.0.1":
        raise DevToolsError("box_requires_loopback")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
    url = "http://{}:{}{}".format(host, port, path)
    with opener.open(url, timeout=timeout) as response:
        return json.loads(response.read(1024 * 1024).decode("utf-8", "replace"))


def list_pages(host: str = "127.0.0.1", port: int = DEFAULT_PORT,
               timeout: float = 1.5) -> list[dict]:
    """返回 CEF 页面列表（只保留 ``type=page`` 且有 ws 地址的项）。"""
    data = _http_json(host, port, "/json/list", timeout)
    if not isinstance(data, list):
        raise DevToolsError("invalid_page_list")
    pages = []
    for item in data:
        if not isinstance(item, dict):
            continue
        if item.get("type") != "page":
            continue
        if is_box_page(item, port):
            pages.append(item)
    return pages


class DevToolsSocket:
    """一条到指定页面 target 的 WebSocket 连接。

    单线程使用（连接与读取都在调用方持有锁的情况下进行）；``connect`` 懒执行，
    ``close`` 幂等。
    """

    def __init__(self, ws_url: str, timeout: float = 1.5):
        self.ws_url = ws_url
        self.timeout = float(timeout or 1.5)
        self._sock: socket.socket | None = None
        self._buffer = b""
        self._message_id = 0

    # ---------------------------------------------------------------- 连接
    def connect(self):
        """完成 WebSocket Upgrade 握手（已连接时直接返回）。"""
        if self._sock is not None:
            return
        scheme, _, rest = self.ws_url.partition("://")
        authority, _, path = rest.partition("/")
        host, _, port_text = authority.partition(":")
        default_port = 443 if scheme == "wss" else 80
        port = int(port_text or default_port)
        path = "/" + path

        sock = socket.create_connection((host, port), timeout=self.timeout)
        sock.settimeout(self.timeout)
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        request = (
            "GET {} HTTP/1.1\r\n"
            "Host: {}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            "Sec-WebSocket-Key: {}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        ).format(path, authority, key)
        try:
            sock.sendall(request.encode("ascii"))
            header = b""
            while b"\r\n\r\n" not in header:
                chunk = sock.recv(4096)
                if not chunk:
                    raise DevToolsError("handshake_closed")
                header += chunk
                if len(header) > 65536:
                    raise DevToolsError("handshake_too_large")
        except Exception:
            try:
                sock.close()
            except OSError:
                pass
            raise
        status_line = header.split(b"\r\n", 1)[0].decode("latin-1", "replace")
        if " 101" not in status_line:
            try:
                sock.close()
            except OSError:
                pass
            raise DevToolsError("handshake_failed: " + status_line)
        self._sock = sock
        self._buffer = b""

    def close(self):
        """关闭连接（幂等，不抛异常）。"""
        sock, self._sock = self._sock, None
        self._buffer = b""
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass

    # ---------------------------------------------------------------- 收发
    def _read_exact(self, size: int) -> bytes:
        if self._sock is None:
            raise DevToolsError("socket_closed")
        while len(self._buffer) < size:
            chunk = self._sock.recv(65536)
            if not chunk:
                raise DevToolsError("socket_closed")
            self._buffer += chunk
        data, self._buffer = self._buffer[:size], self._buffer[size:]
        return data

    def _send_frame(self, opcode: int, payload: bytes):
        """发一个客户端帧；客户端 → 服务端必须掩码（RFC 6455）。"""
        if self._sock is None:
            raise DevToolsError("socket_closed")
        header = bytearray()
        header.append(0x80 | opcode)          # FIN=1
        length = len(payload)
        if length < 126:
            header.append(0x80 | length)      # MASK=1
        elif length < 65536:
            header.append(0x80 | 126)
            header += struct.pack("!H", length)
        else:
            header.append(0x80 | 127)
            header += struct.pack("!Q", length)
        mask = os.urandom(4)
        header += mask
        masked = bytes(byte ^ mask[index % 4]
                       for index, byte in enumerate(payload))
        self._sock.sendall(bytes(header) + masked)

    def _read_frame(self):
        """读一个物理帧，返回 ``(fin, opcode, payload)``。"""
        first, second = self._read_exact(2)
        fin = bool(first & 0x80)
        opcode = first & 0x0F
        masked = bool(second & 0x80)
        length = second & 0x7F
        if length == 126:
            length = struct.unpack("!H", self._read_exact(2))[0]
        elif length == 127:
            length = struct.unpack("!Q", self._read_exact(8))[0]
        mask = self._read_exact(4) if masked else b""
        payload = self._read_exact(length)
        if masked:
            payload = bytes(byte ^ mask[index % 4]
                            for index, byte in enumerate(payload))
        return fin, opcode, payload

    def _recv_frame(self):
        """读一条**完整消息**：处理分片、服务端 ping（回 pong）与 close。"""
        chunks: list[bytes] = []
        message_opcode = None
        while True:
            fin, opcode, payload = self._read_frame()
            if opcode == 0x9:                 # ping → pong
                self._send_frame(0xA, payload)
                continue
            if opcode == 0x8:                 # close
                self.close()
                raise DevToolsError("closed_by_peer")
            if opcode == 0xA:                 # pong：忽略
                continue
            if opcode in (0x1, 0x2):          # 文本/二进制：新消息开始
                message_opcode = opcode
                chunks = [payload]
            elif opcode == 0x0:               # continuation
                if message_opcode is None:
                    continue
                chunks.append(payload)
            else:
                continue
            if fin:
                return message_opcode, b"".join(chunks)

    # ---------------------------------------------------------------- 调用
    def evaluate(self, expression: str = DEFAULT_EXPRESSION,
                 timeout: float | None = None) -> str:
        """执行一条 ``Runtime.evaluate``，返回字符串结果（非字符串返回空串）。

        超时抛 ``DevToolsError("evaluate_timeout")``；协议错误抛
        ``DevToolsError("devtools_error: ...")``。
        """
        self.connect()
        self._message_id += 1
        message_id = self._message_id
        payload = {
            "id": message_id,
            "method": "Runtime.evaluate",
            "params": {
                "expression": expression,
                "returnByValue": True,
                "awaitPromise": True,
            },
        }
        self._send_frame(
            0x1, json.dumps(payload, ensure_ascii=False).encode("utf-8"))
        deadline = time.monotonic() + float(timeout or self.timeout)
        while time.monotonic() < deadline:
            try:
                _opcode, data = self._recv_frame()
            except TimeoutError:
                raise DevToolsError("evaluate_timeout")
            except OSError as exc:
                self.close()
                raise DevToolsError("socket_error: {}".format(exc))
            text = data.decode("utf-8", "replace")
            try:
                message = json.loads(text)
            except ValueError:
                continue
            if not isinstance(message, dict):
                continue
            if message.get("id") != message_id:
                continue
            if "error" in message:
                raise DevToolsError(
                    "devtools_error: {}".format(message["error"]))
            value = (message.get("result") or {}).get("result") or {}
            value = value.get("value")
            return value if isinstance(value, str) else ""
        raise DevToolsError("evaluate_timeout")


__all__ = [
    "DEFAULT_PORT",
    "DEFAULT_EXPRESSION",
    "DevToolsError",
    "DevToolsSocket",
    "list_pages",
]
