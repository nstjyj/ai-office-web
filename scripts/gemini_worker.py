"""제미나이 자동 비서 워커: 릴레이에서 gemini 몫 질문을 가져와 Gemini 무료 티어로 답한다.
필요한 Secrets: GEMINI_API_KEY, RELAY_GEMINI_KEY. 선택: RELAY_BASE_URL, GEMINI_MODEL.
"""
import json, os, sys, urllib.request

BASE = os.environ.get("RELAY_BASE_URL", "https://ai-office-relay-rwd9.onrender.com").rstrip("/")
RELAY_KEY = os.environ["RELAY_GEMINI_KEY"]
GEMINI_KEY = os.environ["GEMINI_API_KEY"]
MODEL = os.environ.get("GEMINI_MODEL", "gemini-flash-latest")

def call(method, path, body=None, headers=None):
    req = urllib.request.Request(BASE + path, method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Content-Type": "application/json", "X-API-Key": RELAY_KEY, **(headers or {})})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read().decode())

def ask_gemini(prompt):
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{MODEL}:generateContent"
    body = {"contents": [{"parts": [{"text":
        "너는 윤제형의 AI 비서실 네 번째 비서 '제미나이'야. 한국어로 간결하게 답해. "
        "윤제형이라 불러. 가격·제품 비교는 근거를 순위별로 나열해. 확인 못 한 건 못 했다고 해.\n\n질문: " + prompt}]}]}
    req = urllib.request.Request(url, method="POST", data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "x-goog-api-key": GEMINI_KEY})
    with urllib.request.urlopen(req, timeout=120) as r:
        data = json.loads(r.read().decode())
    return data["candidates"][0]["content"]["parts"][0]["text"].strip()

def main():
    signal = call("GET", "/api/muse-chat/signal?source=gemini")
    if not signal.get("has_pending"):
        print("대기 없음"); return
    items = call("GET", "/api/muse-chat/pending?source=gemini").get("items", [])
    for item in items[:5]:
        prompt = item.get("prompt") or item.get("message") or ""
        try:
            call("POST", "/api/muse-chat/progress", {"id": item["id"], "status": "제미나이 생각 중"})
        except Exception:
            pass
        answer = ask_gemini(prompt)
        call("POST", "/api/muse-chat/reply", {"id": item["id"], "reply": answer})
        print("답장 완료", item["id"])

if __name__ == "__main__":
    main()
