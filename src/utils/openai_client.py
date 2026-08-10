# src/utils/openai_client.py
# OpenAI 클라이언트 지연 초기화를 여러 모듈(gpt_utils.py, email_utils.py 등)이
# 공유해서 쓰기 위한 작은 헬퍼. 모듈 import 시점이 아니라 실제 호출 시점에
# 클라이언트를 만들어서, API 키가 없어도 import 자체는 실패하지 않게 한다.

import os
from openai import OpenAI

_client = None


def get_client() -> OpenAI:
    global _client
    if _client is None:
        _client = OpenAI(api_key=os.getenv("OPENAI_API_KEY"))
    return _client
