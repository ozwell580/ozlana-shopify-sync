"""
카페24 최초 토큰 발급 (인증 코드 -> 토큰)
------------------------------------------------
인증 코드는 발급 후 1분만 유효하므로, 코드를 받자마자 cafe24_auth 워크플로를 실행해야 함.
성공하면 암호화된 cafe24_token.enc 를 만들고 워크플로가 커밋함. 토큰 값은 로그에 찍지 않음.

환경변수: CAFE24_CODE, CAFE24_REDIRECT_URI(기본 https://ozwell2026.cafe24.com/), + cafe24_token.py 의 시크릿
"""

import os
import sys

import cafe24_token as T

code = os.environ.get("CAFE24_CODE", "").strip()
redirect = (os.environ.get("CAFE24_REDIRECT_URI") or "https://ozwell2026.cafe24.com/").strip()
if not code:
    sys.exit("CAFE24_CODE 가 비어 있습니다.")
data = T.exchange_code(code, redirect)
print("토큰 발급 완료")
print("권한:", ", ".join(data.get("scopes") or []))
print("Refresh Token 만료:", data.get("refresh_token_expires_at"))
