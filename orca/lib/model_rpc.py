"""A narrow, dev-only app-server client. No stdin, keystrokes, prompts, config writes or caller endpoints."""
from session_probe import EVIDENCE

# The caller supplies a policy decision, never Python code, an endpoint, or a method.
# Reuse the read-only probe in the same process, right up to the write barrier.
CONTROL = r"""
import time, socket, struct, base64, sys, json
sys.argv, instruction = sys.argv[:-1], json.loads(sys.argv[-1])
""" + EVIDENCE + r"""

def guard():
    left = expires - time.time()
    check(0 < left <= 6)
    sock.settimeout(min(1.5, left))

def send(payload, kind=1):
    guard()
    mask = os.urandom(4)
    size = len(payload)
    check(size <= 4096)
    header = bytes([128 | kind]) + (bytes([128 | size]) if size < 126 else b"\xfe" + struct.pack("!H", size))
    sock.sendall(header + mask + bytes(c ^ mask[i % 4] for i, c in enumerate(payload)))

def handshake():
    key = base64.b64encode(os.urandom(16))
    guard()
    sock.sendall(b"GET / HTTP/1.1\r\nHost: localhost\r\nConnection: Upgrade\r\nUpgrade: websocket\r\n"
                 b"Sec-WebSocket-Key: " + key + b"\r\nSec-WebSocket-Version: 13\r\n\r\n")
    check(io.readline(256).startswith(b"HTTP/1.1 101 "))
    headers = {}
    for _ in range(32):
        guard()
        line = io.readline(1024)
        if line == b"\r\n":
            break
        check(line.endswith(b"\r\n") and b":" in line)
        name, value = line.split(b":", 1)
        headers[name.lower()] = value.strip()
    else:
        raise ValueError()
    challenge = hashlib.sha1(key + b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11").digest()
    check(headers[b"sec-websocket-accept"] == base64.b64encode(challenge))

def rpc(number, method, params=None):
    request = dict(method=method)
    if params is not None:
        request["params"] = params
    if number:
        request["id"] = number
    send(json.dumps(request).encode())
    if not number:
        return
    for _ in range(32):
        guard()
        op, size = io.read(2)
        check(op in (129,137) and size < 128)
        if size == 126:
            size = struct.unpack("!H", io.read(2))[0]
        elif size == 127:
            size = struct.unpack("!Q", io.read(8))[0]
        check(size <= MAX_LINE)
        raw = io.read(size)
        if op == 137:
            check(size <= 125)
            send(raw, 10)
            continue
        reply = json.loads(raw, object_pairs_hook=unique)
        if "method" in reply:
            check("id" not in reply)
            continue
        check(reply["id"] == number and "error" not in reply)
        return reply["result"]
    raise ValueError()

def inspect(number):
    queue = rpc(number, "thread/queue/list", dict(threadId=sid))
    th = rpc(number+1,"thread/read",dict(threadId=sid,includeTurns=False))["thread"]
    check(th["id"] == sid and th["cwd"] == project and th["originator"] == "codex-tui"
          and th["cliVersion"] == ver and th["threadSource"] == "user"
          and th["path"] == str(original[1]) and th["ephemeral"] is False
          and th["modelProvider"] and th["status"]["type"] in ("idle", "active")
          and re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.:/@+\[\]-]{0,119}", th["model"])
          and re.fullmatch("[a-z]{1,16}", th["reasoningEffort"]))
    idle = (th["status"] == {"type":"idle"} and th["canAcceptDirectInput"] is True
            and queue["data"] == [] and queue.get("nextCursor") is None)
    working = (th["status"].get("type") == "active" and th["status"].get("activeFlags") == []
               and queue["data"] == [] and queue.get("nextCursor") is None)
    return dict(model=th["model"], effort=th["reasoningEffort"], idle=idle, working=working,
                provider=hashlib.sha256(th["modelProvider"].encode()).hexdigest())

def revalidate():
    guard()
    check(processes() == (pid, before) and owned_server(pid) == server
          and writer(peer) == original and writer(pid, allow_absent=True) is None
          and hashlib.sha256((pid / "cmdline").read_bytes()).hexdigest() == result["process"]["digest"])
    check(struct.unpack("3i",sock.getsockopt(socket.SOL_SOCKET,socket.SO_PEERCRED,12))
          == (int(peer.name), DEV, DEV))

def transact():
    global sock, io, original, peer, server, expires
    check(expected and extended and result["verified"] and result.get("channel")
          and result["sessionId"] == expected and ver)
    expires = instruction["expires"]
    server = owned_server(pid)
    peer, fields, path, channel = server
    check(channel == result["channel"] and [int(peer.name),fields[-1]] == result["writer"])
    original = writer(peer)
    check(original[0] == sid)
    with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as sock:
        guard()
        sock.connect(str(path))
        revalidate()
        with sock.makefile("rb") as io:
            handshake()
            ready = rpc(1,"initialize",dict(clientInfo=dict(name="ccbox",version="1"),
                                           capabilities=dict(experimentalApi=True)))
            check(ready["codexHome"] == str(root))
            rpc(None,"initialized")
            current = inspect(2)
            revalidate()
            result["settings"] = current
            if "interrupt" in instruction:
                # No terminal input. Only the bound active turn can be interrupted.
                check(set(instruction)=={"interrupt","expected","expires"} and raw_turn and current["working"])
                seen = result["observed"]
                check(not seen["answered"] and not seen.get("aborted")
                      and instruction["interrupt"] == seen["id"] and result == instruction["expected"])
                with regular(original[1],link=original[3]) as stream:
                    scan_turn(stream)
                    check(raw_turn and result == instruction["expected"] and current == inspect(4))
                revalidate()
                result["outcome"] = "unknown"
                check(rpc(6,"turn/interrupt",dict(threadId=sid,turnId=raw_turn)) == {})
                result.update(ack=True,outcome="requested")
                revalidate()
                return
            if "change" not in instruction:
                return
            desired = instruction["change"]
            check(set(desired) == {"model","effort"} and
                  re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.:/@+\[\]-]{0,119}", desired["model"])
                  and desired["effort"] in ("minimal","low","medium","high","xhigh","max","ultra","persistent"))
            if not current["idle"]:
                result["outcome"] = "busy"
                return
            # The consent, process, endpoint, thread, turn, policy, provider,
            # queue and settings are all compared again before the only write.
            check(result == instruction["expected"] and current == inspect(4))
            with regular(original[1], link=original[3]) as stream:
                scan_turn(stream)
                check(result == instruction["expected"] and result["observed"]["answered"] is True)
            revalidate()
            result["outcome"] = "unknown"
            reply = rpc(6,"thread/settings/update",dict(threadId=sid, **desired))
            check(reply == {})
            result["ack"] = True
            result["settings"] = inspect(7)
            revalidate()
            check(result["settings"]["provider"] == current["provider"]
                  and all(result["settings"][k] == v for k,v in desired.items()))
            result["outcome"] = "accepted"

try:
    transact()
except Exception:
    result = dict(failure=True, ack=result.get("ack") is True,
                  outcome=result.get("outcome","refused"))
print(json.dumps(result))
"""
