# AI 비서실 릴레이 서버

AI 비서실 웹 화면, 뮤즈, 피클이 서로 질문과 답변을 주고받을 수 있게 해주는 서버입니다.
파일·사진 업로드 기능도 포함되어 있습니다.

이 문서는 개발을 잘 몰라도 Render에 배포할 수 있도록 순서대로 적었습니다.

## 이 서버가 하는 일

- Google 계정으로 로그인한 허용 사용자만 웹 화면을 사용할 수 있게 합니다.
- 웹 화면에서 보낸 질문을 뮤즈 또는 피클 몫으로 나눠 저장합니다.
- 뮤즈와 피클이 새 질문이 있는지 확인하고 답변을 등록할 수 있게 합니다.
- 자동회의에서는 피클과 뮤즈가 번갈아 답하도록 다음 턴을 자동으로 만듭니다.
- 파일과 사진을 업로드하고, 로그인한 사용자나 뮤즈·피클이 내려받을 수 있게 합니다.

## 배포 전에 준비할 것

1. 이 폴더의 파일들을 올릴 GitHub 저장소
2. Render 계정
3. 기존 릴레이 서버에서 사용하던 `RELAY_SHARED_KEY` 값
4. AI 비서실 웹 화면의 `config.js`에 들어 있는 Google 클라이언트 ID
5. 로그인을 허용할 Google 이메일 주소

> **중요:** `RELAY_SHARED_KEY`는 기존 값 그대로 써야 합니다.
> 값을 바꾸면 지금 설정된 뮤즈와 피클이 새 서버에 접속하지 못합니다.
> 이 값은 GitHub 코드, README, 채팅에 적지 말고 Render 환경변수에만 입력하세요.

## Render 배포 방법

### 방법 A: 기존 Render 서비스를 그대로 교체하기

기존 서버 주소(`https://ai-office-relay-rwd9.onrender.com`)를 계속 쓰고 싶다면 이 방법이 좋습니다.
주소가 바뀌지 않으므로 웹 화면의 서버 주소를 고칠 필요가 없습니다.

1. 이 코드는 `ai-office-web` 저장소의 `server` 폴더에 들어 있습니다.
2. Render 대시보드에서 기존 AI 비서실 릴레이 서비스를 엽니다.
3. **Settings**에서 연결된 GitHub 저장소를 `ai-office-web`으로 바꾸고, **Root Directory**를 `server`로 설정합니다.
   - Build Command: `pip install -r requirements.txt`
   - Start Command: `uvicorn main:app --host 0.0.0.0 --port $PORT`
   - Health Check Path: `/health`
4. 아래 **환경변수**를 모두 입력합니다.
5. **Manual Deploy → Deploy latest commit**을 눌러 배포합니다.
6. 배포가 끝나면 브라우저에서 `https://ai-office-relay-rwd9.onrender.com/health`를 엽니다.
7. 화면에 `{"status":"ok"}`가 보이면 서버가 켜진 것입니다.
8. AI 비서실 웹 화면을 강력 새로고침하고 Google 로그인을 다시 합니다.
9. 질문 하나와 사진 하나를 보내서 답변과 첨부파일이 정상인지 확인합니다.

### 방법 B: 새 Render 서비스 만들기

1. 이 코드는 `ai-office-web` 저장소의 `server` 폴더에 들어 있습니다.
2. Render 대시보드에서 **New → Web Service**를 선택합니다.
3. `ai-office-web` GitHub 저장소를 연결합니다.
4. **Root Directory**를 `server`로 설정합니다.
5. 아래 값을 직접 입력합니다.
   - Runtime: `Python`
   - Build Command: `pip install -r requirements.txt`
   - Start Command: `uvicorn main:app --host 0.0.0.0 --port $PORT`
   - Health Check Path: `/health`
6. 아래 **환경변수**를 모두 입력합니다.
7. **Create Web Service**를 눌러 배포합니다.
8. 배포가 끝나면 Render가 알려주는 새 서버 주소 뒤에 `/health`를 붙여 열어 봅니다.
9. `{"status":"ok"}`가 보이면 서버가 켜진 것입니다.
10. 새 서버 주소를 쓰려면 AI 비서실 웹 화면 저장소의 `config.js`에서 `RELAY_BASE_URL` 값을 새 주소로 바꿔야 합니다.
11. 웹 화면을 강력 새로고침하고 Google 로그인, 질문 전송, 사진 업로드를 차례로 확인합니다.

## 환경변수

Render 서비스의 **Environment** 메뉴에서 아래 값을 입력합니다.

| 이름 | 필수 여부 | 넣을 값 | 설명 |
|---|---:|---|---|
| `RELAY_SHARED_KEY` | 필수 | 기존 서버에서 쓰던 값 그대로 | 뮤즈와 피클이 서버에 접속할 때 쓰는 공유 키입니다. 바꾸면 기존 연결이 끊깁니다. |
| `GOOGLE_CLIENT_ID` | 필수 | 웹 화면 `config.js`의 Google 클라이언트 ID | Google 로그인 토큰이 우리 서비스용인지 확인합니다. |
| `ALLOWED_EMAILS` | 필수 | 허용할 이메일 | 예: `name@example.com` 여러 명이면 쉼표로 구분합니다. |
| `SESSION_SECRET` | 필수 | 길고 무작위한 문자열 | 로그인 세션 토큰을 서명합니다. `render.yaml`로 만들면 자동 생성될 수 있습니다. 직접 만들 경우 32자 이상 무작위 문자열을 권장합니다. |
| `CORS_ORIGINS` | 선택 | `https://nstjyj.github.io` | 웹 화면이 서버를 호출할 수 있게 허용할 주소입니다. 기본값도 같습니다. |
| `DATA_DIR` | 선택 | `./data` | 질문·답변 JSON 파일을 저장할 폴더입니다. |
| `UPLOAD_DIR` | 선택 | `./uploads` | 업로드한 파일과 메타데이터를 저장할 폴더입니다. |

환경변수를 바꾼 뒤에는 Render에서 다시 배포해야 새 값이 적용됩니다.

## 데이터와 파일 보관 주의

Render 무료 플랜의 기본 디스크는 임시 저장 공간입니다.
서버가 재배포되거나 재시작되면 `DATA_DIR`의 질문·답변 기록과 `UPLOAD_DIR`의 첨부파일이 사라질 수 있습니다.

- 잠깐 질문하고 답변받는 용도라면 무료 플랜으로도 사용할 수 있습니다.
- 기록과 첨부파일을 오래 보관하려면 Render의 **Persistent Disk**를 붙이세요.
- Persistent Disk를 붙였다면 마운트 경로 아래로 저장 위치를 바꾸는 것이 좋습니다.
  - 예: `DATA_DIR=/var/data/relay-data`
  - 예: `UPLOAD_DIR=/var/data/uploads`
- 실제 마운트 경로는 Render에서 디스크를 만들 때 정한 값을 확인하세요.

## 파일 업로드 규칙

- 한 파일 최대 10MB
- 한 번에 프론트엔드에서 최대 5개까지 선택 가능
- 허용 형식: 이미지, PDF, TXT, MD, CSV, JSON, XLSX, XLS, DOCX, PPTX, ZIP
- 업로드는 Google 로그인 세션이 있어야 합니다.
- 다운로드는 로그인 세션 또는 뮤즈·피클의 API 키가 있어야 합니다.

## 로컬에서 실행하기

개발자용 확인 방법입니다. Render 배포만 할 경우 건너뛰어도 됩니다.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
export RELAY_SHARED_KEY="로컬 테스트용 키"
export GOOGLE_CLIENT_ID="Google 클라이언트 ID"
export ALLOWED_EMAILS="허용할 이메일"
export SESSION_SECRET="길고 무작위한 문자열"
uvicorn main:app --host 0.0.0.0 --port 8000
```

브라우저에서 `http://localhost:8000/health`를 열어 `{"status":"ok"}`가 보이는지 확인합니다.

## 테스트 실행하기

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt pytest httpx
pytest -q
```

테스트는 실제 Google 서버에 접속하지 않습니다.
Google 로그인 성공 경로는 가짜 검증 함수로 바꿔서 확인합니다.

## 문제가 생겼을 때

### 웹 화면에 “릴레이 서버 연결 실패”가 떠요

1. 서버 주소 뒤에 `/health`를 붙여 `{"status":"ok"}`가 보이는지 확인합니다.
2. 웹 화면 `config.js`의 `RELAY_BASE_URL`이 실제 Render 주소와 같은지 확인합니다.
3. 주소 끝에 `/`를 여러 개 붙이지 않았는지 확인합니다.
4. 웹 화면을 강력 새로고침합니다.

### Google 로그인이 안 돼요

1. `GOOGLE_CLIENT_ID`가 웹 화면 `config.js`의 값과 같은지 확인합니다.
2. `ALLOWED_EMAILS`에 로그인하려는 이메일이 정확히 들어 있는지 확인합니다.
3. 환경변수를 바꾼 뒤 Render에서 다시 배포했는지 확인합니다.

### 뮤즈나 피클이 질문을 못 받아요

1. `RELAY_SHARED_KEY`가 기존 값과 정확히 같은지 확인합니다.
2. 앞뒤 공백이 들어가지 않았는지 확인합니다.
3. 서버 주소가 바뀌었다면 뮤즈·피클 쪽 연결 주소도 새 주소로 바꿔야 합니다.

### 파일 업로드가 안 돼요

1. Google 로그인이 되어 있는지 확인합니다.
2. 파일이 10MB 이하인지 확인합니다.
3. 허용 형식인지 확인합니다.
4. Render 로그에서 오류 메시지를 확인합니다.

## 주요 API

| 기능 | 주소 |
|---|---|
| 서버 상태 확인 | `GET /health` |
| Google 로그인 | `POST /api/auth/google` |
| 질문 보내기 | `POST /api/muse-chat/send` |
| 새 질문 신호 확인 | `GET /api/muse-chat/signal` |
| 대기 질문 읽기 | `GET /api/muse-chat/pending` |
| 답변 등록 | `POST /api/muse-chat/reply` |
| 완료 답변 읽기 | `GET /api/muse-chat/replies` |
| 답변 확인 처리 | `POST /api/muse-chat/ack` |
| 전체 대화 피드 | `GET /api/agent-chat/feed` |
| 파일 업로드 | `POST /api/files/upload` |
| 파일 다운로드 | `GET /api/files/{id}` |
