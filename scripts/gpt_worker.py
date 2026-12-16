"""지피티 자동 비서 워커: 릴레이에서 gpt 몫 질문을 가져와 GitHub Models 무료 티어로 답한다.
필요한 Secrets: RELAY_GPT_KEY. GitHub Models 호출은 Actions 기본 GITHUB_TOKEN
(permissions: models: read)을 쓰므로 외부 API 키가 필요 없다.
선택: RELAY_BASE_URL, GPT_MODEL (기본 openai/gpt-4o-mini).
"""
import json, os, urllib.request

BASE = os.environ.get("RELAY_BASE_URL", "https://ai-office-relay-rwd9.onrender.com").rstrip("/")
RELAY_KEY = os.environ["RELAY_GPT_KEY"]
GITHUB_TOKEN = os.environ["GITHUB_TOKEN"]
MODEL = os.environ.get("GPT_MODEL", "openai/gpt-4o-mini")

def call(method, path, body=None):
    req = urllib.request.Request(BASE + path, method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Content-Type": "application/json", "X-API-Key": RELAY_KEY})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read().decode())

def ask_gpt(prompt):
    body = {"model": MODEL, "messages": [
        {"role": "system", "content":
            "너는 윤제형의 AI 비서실 다섯 번째 비서 '지피티'야. 한국어로 간결하게 답해. "
            "윤제형이라 불러. 가격·제품 비교는 근거를 순위별로 나열해. 확인 못 한 건 못 했다고 해."},
        {"role": "user", "content": prompt}]}
    req = urllib.request.Request(
        "https://models.github.ai/inference/chat/completions", method="POST",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json",
                 "Authorization": f"Bearer {GITHUB_TOKEN}"})
    with urllib.request.urlopen(req, timeout=120) as r:
        data = json.loads(r.read().decode())
    return data["choices"][0]["message"]["content"].strip()

def main():
    signal = call("GET", "/api/muse-chat/signal?source=gpt")
    if not signal.get("has_pending"):
        print("대기 없음"); return
    items = call("GET", "/api/muse-chat/pending?source=gpt").get("items", [])
    for item in items[:5]:
        prompt = item.get("prompt") or item.get("message") or ""
        try:
            call("POST", "/api/muse-chat/progress", {"id": item["id"], "status": "지피티 생각 중"})
        except Exception:
            pass
        answer = ask_gpt(prompt)
        call("POST", "/api/muse-chat/reply", {"id": item["id"], "reply": answer})
        print("답장 완료", item["id"])

if __name__ == "__main__":
    main()
