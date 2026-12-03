import gzip
import json

import httpx

from keystone_agent.llm.gateway import OpenAICompatProvider


def test_gzip_encoded_bodies_decode_once_for_200_and_429():
    def gz(obj):
        return gzip.compress(json.dumps(obj).encode())

    ok = {"choices": [{"message": {"content": "hi"}}], "usage": {"prompt_tokens": 1, "completion_tokens": 2}}
    st = {"n": 0, "limited": False}

    def handler(req):
        if st["limited"] and st["n"] == 0:
            st["n"] += 1
            return httpx.Response(
                429, headers={"content-encoding": "gzip", "retry-after": "1"},
                content=gz({"error": {"message": "tokens per minute (TPM) limit"}}),
            )
        return httpx.Response(200, headers={"content-encoding": "gzip"}, content=gz(ok))

    for limited in (False, True):
        st.update(n=0, limited=limited)
        p = OpenAICompatProvider("http://x/v1", "m", "k", transport=httpx.MockTransport(handler), sleep=lambda s: None)
        assert p.complete([{"role": "user", "content": "q"}], {}, 0.0).text == "hi"
