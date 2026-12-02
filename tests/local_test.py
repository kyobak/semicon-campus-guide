"""로컬 확인: boto3를 가짜 S3·Bedrock으로 바꿔 src/app.handler를 호출한다.
실행: python3 tests/local_test.py ["질문"]
"""
import io
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
os.environ.setdefault("AWS_DEFAULT_REGION", "ap-northeast-2")
os.environ.setdefault("DATA_BUCKET", "local-bucket")

import app  # noqa: E402


class FakeS3:
    def get_object(self, Bucket, Key):
        return {"Body": io.BytesIO((ROOT / Key).read_bytes())}


class FakeBedrock:
    """프롬프트를 받아 첫 문서를 근거로 한 줄 답을 돌려준다(모델 호출 흉내)."""
    fail = False

    def converse(self, **kw):
        if self.fail:
            raise RuntimeError("AccessDeniedException (fake)")
        prompt = kw["messages"][0]["content"][0]["text"]
        first = prompt.split("\n")[1]
        return {"output": {"message": {"content": [{"text": f"(로컬 가짜 모델) {first[:80]} [1]"}]}},
                "usage": {"inputTokens": len(prompt), "outputTokens": 20}}


app.s3, app.bedrock = FakeS3(), FakeBedrock()


def call(path, method="GET", body=None, qs=None):
    ev = {"rawPath": path, "requestContext": {"http": {"method": method}},
          "queryStringParameters": qs, "body": json.dumps(body, ensure_ascii=False) if body else None}
    r = app.handler(ev, None)
    return r["statusCode"], r["body"]


if __name__ == "__main__":
    questions = sys.argv[1:] or ["반도체 다중전공은 어떻게 신청해?", "SK하이닉스 관련 대외활동 알려줘",
                                 "겨울방학에 들을 수 있는 반도체 실습교육은?", "설계 직무는 어떤 과목을 들어야 해?",
                                 "기숙사 식당 메뉴 알려줘"]
    print(call("/health")[0], "/health")
    print(call("/")[0], "/ (HTML)")
    for q in questions:
        st, b = call("/chat", "POST", {"question": q})
        d = json.loads(b)
        print(f"\n{st} Q: {q}\n   mode={d.get('mode')} sources={[(s['id'], s['score']) for s in d.get('sources', [])]}")
    app.bedrock.fail = True
    st, b = call("/chat", qs={"q": "SEMI 멘토링"})
    print("\n[Bedrock 실패 시]", st, json.loads(b)["mode"])
    print("[빈 질문]", call("/chat", "POST", {"question": ""})[0])
