"""Fixture for pre-native mail. Only tests may construct legacy letters."""
import time
from org_policy import _id, _proof, _public, _require, _valid


def send(state, actor, to, body, reply=None, request=None):
    """Send ordinary mail only. Replies and retries re-check the original participants."""
    _require(isinstance(body, str) and body.strip() and len(body.encode("utf-8")) <= 4096,
             "信件正文须为 1 至 4096 字节")
    _require(request is None or (isinstance(request, str) and 0 < len(request) <= 128),
             "消息请求号无效")
    proof = _proof(state, actor, to, reply is not None)
    letters = [m for m in state.get("mail", []) if m["kind"] == "message"]
    if reply is not None:
        original = next((m for m in letters if m["id"] == reply), None)
        _require(original and (original["sender"], original["to"]) == (to, actor)
                 and _valid(state, original) and original["proof"] == proof, "原信件不属于当前授权")
    if request is not None:
        for prior in letters:
            if prior["sender"] == actor and prior.get("request") == request:
                _require(_valid(state, prior) and prior["to"] == to and prior["body"] == body
                         and prior["reply"] == reply, "消息请求号已失效或正文不一致")
                return _public(prior)
    # Preserve request tombstones rather than silently replaying a forgotten id.
    _require(len(letters) < 2048, "信件记录已满，请由宿主归档")
    _require(sum(m["sender"] == actor and m["status"] == "queued" and _valid(state, m)
                 for m in letters) < 64, "待收取信件过多")
    message = dict(id=_id(), at=time.time(), kind="message", sender=actor, to=to, body=body,
                   reply=reply, status="queued", request=request, proof=proof)
    state.setdefault("mail", []).append(message)
    return _public(message)
