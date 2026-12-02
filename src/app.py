"""SemiCon Campus Guide - RAG 챗봇 MVP (AWS Lambda + Function URL)

반도체 계열 학생을 위한 학사 정보·대외활동 안내 RAG 챗봇.
S3 지식 베이스(JSON)에서 질문과 관련된 문서를 검색(BM25)하고,
검색된 문서만 근거로 Amazon Bedrock 모델이 답변을 생성한다.

GET  /             챗봇 웹 화면(HTML) - 질문 입력, 답변, 출처 표시
POST /chat         {"question": "..."} → {"answer", "sources", "mode", ...}
GET  /chat?q=      브라우저·curl 확인용 동일 기능
GET  /health       상태 확인(JSON)
GET  /academics    학사 정보 목록
GET  /activities   대외활동·교육 목록
GET  /search?q=    검색 단계만 실행(점수 포함)
"""
import base64
import html
import json
import math
import os
import re
import time
from collections import Counter
from datetime import datetime, timedelta, timezone

import boto3

BUCKET = os.environ.get("DATA_BUCKET", "")
MODEL_ID = os.environ.get("MODEL_ID", "apac.amazon.nova-lite-v1:0")
TOP_K = int(os.environ.get("TOP_K", "3"))
MIN_SCORE = float(os.environ.get("MIN_SCORE", "4.0"))  # 이 점수 미만이면 관련 문서로 보지 않음
KST = timezone(timedelta(hours=9))
SETS = ("academics", "activities")

s3 = boto3.client("s3")
bedrock = boto3.client("bedrock-runtime")
_cache = {}


# ---------------------------------------------------------------- 지식 베이스
def load(name):
    if name not in _cache:
        obj = s3.get_object(Bucket=BUCKET, Key=f"data/{name}.json")
        _cache[name] = json.loads(obj["Body"].read())
    return _cache[name]


def doc_text(item):
    """검색·프롬프트에 쓰는 문서 본문. 일정·주최 같은 필드도 함께 넣는다."""
    parts = [item.get("title", ""), item.get("category", ""), item.get("type", ""),
             item.get("host", ""), item.get("period", ""), item.get("summary", ""),
             " ".join(item.get("tags", []))]
    return " ".join(p for p in parts if p)


# ---------------------------------------------------------------- 검색 (BM25)
_TOKEN = re.compile(r"[0-9a-z]+|[가-힣]+")
STOPWORDS = {"알려줘", "알려", "주세요", "있나요", "있어", "뭐야", "무엇", "어떻게", "어떤",
             "언제", "어디", "하나요", "되나요", "수", "있는", "학생", "학생이", "대해"}


def tokenize(text):
    """한국어 조사 처리를 위해 단어 + 글자 2-gram을 함께 토큰으로 쓴다.
    (예: '하이닉스에서' → '하이닉스에서', '하이', '이닉', '닉스', '스에', '에서')"""
    tokens = []
    for w in _TOKEN.findall(text.lower()):
        if w in STOPWORDS:
            continue
        tokens.append(w)
        if re.match(r"[가-힣]", w) and len(w) > 2:
            tokens.extend(w[i:i + 2] for i in range(len(w) - 1))
    return tokens


def build_index():
    if "index" not in _cache:
        docs = []
        for name in SETS:
            for item in load(name)["items"]:
                toks = tokenize(doc_text(item))
                docs.append({"set": name, "item": item, "tf": Counter(toks), "len": len(toks)})
        df = Counter()
        for d in docs:
            df.update(d["tf"].keys())
        avgdl = sum(d["len"] for d in docs) / max(len(docs), 1)
        _cache["index"] = (docs, df, avgdl)
    return _cache["index"]


def retrieve(query, k=TOP_K, k1=1.5, b=0.75):
    docs, df, avgdl = build_index()
    n = len(docs)
    q_toks = set(tokenize(query))
    scored = []
    for d in docs:
        s = 0.0
        for t in q_toks:
            f = d["tf"].get(t, 0)
            if not f:
                continue
            idf = math.log(1 + (n - df[t] + 0.5) / (df[t] + 0.5))
            s += idf * f * (k1 + 1) / (f + k1 * (1 - b + b * d["len"] / avgdl))
        if s > 0:
            scored.append((s, d))
    scored.sort(key=lambda x: x[0], reverse=True)
    if not scored:
        return []
    top = scored[0][0]
    # 절대 기준(MIN_SCORE) 미만이거나 1등 점수의 30% 미만인 문서는 관련성이 낮다고 보고 버린다.
    # (디버깅 #2: '일정' 같은 흔한 단어 하나만 겹친 문서가 근거로 붙던 문제)
    return [{"score": round(s, 3), "set": d["set"], **d["item"]}
            for s, d in scored[:k] if s >= max(MIN_SCORE, top * 0.3)]


# ---------------------------------------------------------------- 답변 생성
SYSTEM_PROMPT = (
    "너는 한양대 ERICA 반도체 계열 학생을 돕는 'SemiCon Campus Guide' 챗봇이다. "
    "반드시 아래 [참고 문서]에 있는 내용만 근거로 한국어로 답한다. "
    "문장 끝에 근거 문서 번호를 [1], [2]처럼 붙인다. "
    "문서에 없는 내용은 추측하지 말고 '제공된 자료에서는 확인할 수 없습니다'라고 말한 뒤 "
    "학교 포털이나 주최 측 공지를 확인하라고 안내한다. 답변은 3~6문장으로 간결하게 쓴다. "
    "문서에 구체적인 날짜(예: 2026.11.16~11.26)가 적혀 있을 때만 [오늘 날짜]와 비교해, 이미 끝났으면 "
    "'2026년 일정은 종료됨'이라고 밝히고 다음 기수는 공식 공지를 확인하라고 안내한다. "
    "날짜가 적혀 있지 않은 문서에 대해서는 기간이 끝났다거나 남았다고 판단하지 않는다. "
    "질문에 시기 조건(예: 겨울방학, 여름방학)이 있으면 문서의 실제 일정이 그 시기에 해당하는지 먼저 확인하고, "
    "해당하지 않으면 그렇다고 분명히 말한다. 겨울방학은 12월 말~2월, 여름방학은 6월 말~8월로 본다."
)


def build_prompt(question, docs):
    ctx = "\n".join(
        f"[{i}] {d['title']} — {doc_text(d)} (출처: {d.get('source', '')})"
        for i, d in enumerate(docs, 1)
    )
    today = datetime.now(KST).strftime("%Y-%m-%d")
    return f"[오늘 날짜] {today}\n\n[참고 문서]\n{ctx}\n\n[질문]\n{question}"


def generate(question, docs):
    r = bedrock.converse(
        modelId=MODEL_ID,
        system=[{"text": SYSTEM_PROMPT}],
        messages=[{"role": "user", "content": [{"text": build_prompt(question, docs)}]}],
        inferenceConfig={"maxTokens": 600, "temperature": 0.2},
    )
    text = "".join(c.get("text", "") for c in r["output"]["message"]["content"])
    return text.strip(), r.get("usage", {})


def fallback_answer(docs):
    lines = [f"[{i}] {d['title']}: {d['summary']}" for i, d in enumerate(docs, 1)]
    return "AI 답변 생성에 실패해 검색된 문서 요약을 대신 보여드립니다.\n" + "\n".join(lines)


def chat(question):
    question = (question or "").strip()[:300]
    if not question:
        return {"error": "question이 비어 있습니다."}, 400
    t0 = time.time()
    docs = retrieve(question)
    sources = [{"no": i, "id": d["id"], "title": d["title"], "set": d["set"],
                "score": d["score"], "source": d.get("source", "")}
               for i, d in enumerate(docs, 1)]
    if not docs:
        return {"question": question, "mode": "no_match", "sources": [],
                "answer": "지식 베이스에서 관련 자료를 찾지 못했습니다. 질문을 바꾸거나 학교 포털 공지를 확인해 주세요.",
                "latency_ms": int((time.time() - t0) * 1000)}, 200
    try:
        answer, usage = generate(question, docs)
        mode = "rag"
    except Exception as e:  # Bedrock 권한·모델 접근 오류 시에도 화면이 멈추지 않도록
        print(json.dumps({"level": "ERROR", "where": "bedrock.converse", "model": MODEL_ID, "error": str(e)},
                         ensure_ascii=False))
        answer, usage, mode = fallback_answer(docs), {}, "fallback"
    out = {"question": question, "answer": answer, "sources": sources, "mode": mode,
           "model": MODEL_ID, "usage": usage, "latency_ms": int((time.time() - t0) * 1000)}
    print(json.dumps({"level": "INFO", "where": "chat", "question": question, "mode": mode,
                      "sources": [s["id"] for s in sources], "latency_ms": out["latency_ms"]},
                     ensure_ascii=False))
    return out, 200


# ---------------------------------------------------------------- HTTP
def resp(body, status=200, ctype="application/json; charset=utf-8"):
    if not isinstance(body, str):
        body = json.dumps(body, ensure_ascii=False, indent=2)
    return {"statusCode": status, "headers": {"Content-Type": ctype}, "body": body}


def read_body(event):
    body = event.get("body") or ""
    if event.get("isBase64Encoded"):
        body = base64.b64decode(body).decode("utf-8")
    try:
        return json.loads(body) if body else {}
    except json.JSONDecodeError:
        return {}


def home_page():
    acad, acts = load("academics"), load("activities")
    examples = ["반도체 다중전공은 어떻게 신청해?", "SK하이닉스 관련 대외활동 알려줘",
                "겨울방학에 들을 수 있는 반도체 실습교육은?", "설계 직무는 어떤 과목을 들어야 해?"]
    chips = "".join(f'<button class="chip" type="button">{html.escape(e)}</button>' for e in examples)
    return PAGE.replace("{{BUCKET}}", html.escape(BUCKET)).replace("{{MODEL}}", html.escape(MODEL_ID)) \
        .replace("{{N_ACAD}}", str(len(acad["items"]))).replace("{{N_ACT}}", str(len(acts["items"]))) \
        .replace("{{CHIPS}}", chips)


PAGE = """<!doctype html><html lang="ko"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>SemiCon Campus Guide</title>
<style>
body{font-family:-apple-system,'Apple SD Gothic Neo','Malgun Gothic','Noto Sans KR',sans-serif;margin:0;background:#f5f7fa;color:#1d2433}
header{background:#14213d;color:#fff;padding:24px 36px}h1{margin:0 0 6px;font-size:26px}
header div{opacity:.85;font-size:14px}main{padding:20px 36px;max-width:900px}
.card{background:#fff;border-radius:10px;padding:16px 20px;margin-bottom:14px;box-shadow:0 1px 3px #0001}
.meta{font-size:13px;color:#5b6475}code{background:#eef1f6;padding:1px 6px;border-radius:4px}
form{display:flex;gap:8px}input{flex:1;padding:12px 14px;font-size:15px;border:1px solid #cfd6e2;border-radius:8px}
button.send{background:#fca311;border:0;color:#14213d;font-weight:700;padding:0 20px;border-radius:8px;font-size:15px;cursor:pointer}
.chip{background:#eef1f6;border:0;border-radius:16px;padding:6px 12px;margin:8px 6px 0 0;font-size:13px;cursor:pointer}
.q{font-weight:700;margin-bottom:8px}.a{white-space:pre-wrap;line-height:1.65}
.src{margin-top:12px;border-top:1px solid #e6e9ef;padding-top:10px;font-size:13px}
.src li{margin:4px 0}.src a{color:#2563eb;word-break:break-all}.badge{font-size:11px;padding:2px 7px;border-radius:10px;background:#e0e7ff;color:#3730a3;margin-left:6px}
.badge.fallback{background:#fee2e2;color:#991b1b}
</style></head><body>
<header><h1>SemiCon Campus Guide</h1>
<div>반도체 계열 학생을 위한 학사 정보 · 대외활동 안내 RAG 챗봇 — 3주차 MVP</div></header>
<main>
<div class="card meta">AWS Lambda · ap-northeast-2 &nbsp;|&nbsp; 지식 베이스: S3 <code>{{BUCKET}}</code> (학사 정보 {{N_ACAD}}건 · 대외활동 {{N_ACT}}건)
&nbsp;|&nbsp; 검색: BM25 &nbsp;|&nbsp; 생성: Amazon Bedrock <code>{{MODEL}}</code></div>
<div class="card"><form id="f"><input id="q" placeholder="질문을 입력하세요 (예: 반도체 다중전공 신청 방법)" autocomplete="off">
<button class="send">질문</button></form><div>{{CHIPS}}</div></div>
<div id="log"></div>
</main>
<script>
const f=document.getElementById('f'),q=document.getElementById('q'),log=document.getElementById('log');
document.querySelectorAll('.chip').forEach(c=>c.onclick=()=>{q.value=c.textContent;ask();});
f.onsubmit=e=>{e.preventDefault();ask();};
function esc(s){return String(s).replace(/[&<>"]/g,m=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[m]));}
async function ask(){
  const question=q.value.trim(); if(!question) return;
  const card=document.createElement('div'); card.className='card';
  card.innerHTML='<div class="q">Q. '+esc(question)+'</div><div class="a">답변을 생성하는 중...</div>';
  log.prepend(card); q.value='';
  try{
    const r=await fetch('/chat',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({question})});
    const d=await r.json(); if(!r.ok) throw new Error(d.error||r.status);
    const src=(d.sources||[]).map(s=>'<li>['+s.no+'] <b>'+esc(s.title)+'</b> <span class="meta">('+s.set+', score '+s.score+')</span><br>'+
      (s.source.startsWith('http')?'<a href="'+esc(s.source)+'" target="_blank">'+esc(s.source)+'</a>':esc(s.source))+'</li>').join('');
    card.innerHTML='<div class="q">Q. '+esc(question)+'<span class="badge '+d.mode+'">'+d.mode+'</span></div><div class="a">'+esc(d.answer)+'</div>'+
      (src?'<div class="src"><b>출처</b><ul>'+src+'</ul><span class="meta">응답 '+d.latency_ms+'ms</span></div>':'');
  }catch(err){card.querySelector('.a').textContent='오류: '+err.message;}
}
</script></body></html>"""


def handler(event, context):
    path = event.get("rawPath", "/")
    method = event.get("requestContext", {}).get("http", {}).get("method", "GET")
    params = event.get("queryStringParameters") or {}
    try:
        if path == "/":
            return resp(home_page(), ctype="text/html; charset=utf-8")
        if path == "/chat":
            q = read_body(event).get("question", "") if method == "POST" else params.get("q", "")
            body, status = chat(q)
            return resp(body, status)
        if path == "/health":
            return resp({"status": "ok", "service": "semicon-campus-guide", "bucket": BUCKET,
                         "model": MODEL_ID, "region": os.environ.get("AWS_REGION")})
        if path == "/academics":
            return resp(load("academics"))
        if path == "/activities":
            return resp(load("activities"))
        if path == "/search":
            q = params.get("q", "")
            hits = retrieve(q, k=5)
            return resp({"query": q, "count": len(hits), "results": hits})
        return resp({"error": "not found", "path": path}, 404)
    except Exception as e:
        print(json.dumps({"level": "ERROR", "path": path, "error": repr(e)}, ensure_ascii=False))
        return resp({"error": str(e)}, 500)
