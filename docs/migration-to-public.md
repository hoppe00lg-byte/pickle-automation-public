# 공개 저장소 이전 기록 (2026-12-15)

## 왜 옮겼나

- 비공개 저장소 `hoppe00lg-byte/pickle-automation`은 GitHub Actions 무료 한도 **2,000분/월**을 2026-12-15 12:26경 100% 소진했습니다(리셋 2027-01-01).
- 실측 사용량이 하루 약 108분(월 3,200분 추정)이라 한도를 넘습니다. 그 결과 13:23 `Margin Refresh (6h)`가 4초 만에 실패했고, 이후 예약 워크플로 12종이 사실상 멈췄습니다.
- **공개(public) 저장소는 표준 러너 분이 과금되지 않습니다.** 같은 워크플로를 이 저장소로 옮기면 0원으로 계속 돕니다.

## 옮긴 것 (워크플로 12종)

| 워크플로 | 파일 | 시각(KST) | 필요한 Secrets |
|---|---|---|---|
| Resell Margin Scanner | `resell-scanner.yml` | 08:00 | 없음 |
| Margin Refresh (6h) | `margin-refresh-6h.yml` | 00·06·12·18 | 없음 |
| Trend Radar Daily | `trend-radar.yml` | 06:40 | 없음 |
| YouTube Watch | `youtube-watch.yml` | 09:10 | (선택) TELEGRAM_* |
| Public Quiz Watch | `quiz-watch.yml` | 14:00 | (선택) TELEGRAM_* |
| Industry Daily 12 | `industry-daily-12.yml` | 09:10 | GROQ_API_KEY(없으면 요약 없이 제목만) |
| Qingdao Flight Watch | `flight-watch.yml` | 10:00 | TRAVELPAYOUTS_TOKEN |
| Auto publish Blogger | `auto-blogger-publish.yml` | 07:30·10:10·13:30·15:45·18:30·22:00 | GROQ_API_KEY, BLOGGER_CLIENT_ID/SECRET/REFRESH_TOKEN, (선택) SITE_REPO_TOKEN |
| Blogger drafts (Groq) | `blogger-drafts-groq.yml` | 20:40 — **비활성 유지** | GROQ_API_KEY |
| Webnovel drafts (Groq) | `webnovel-drafts.yml` | 07:50 — **비활성 유지** | GROQ_API_KEY |
| Daily Content Drafts | `daily-content-drafts.yml` | 크론 꺼짐(수동만) | GEMINI_API_KEY |
| YouTube Drafts | `youtube-drafts.yml` | 크론 꺼짐(수동만) | GEMINI_API_KEY |

`blogger-drafts-groq`·`webnovel-drafts`는 비공개 저장소에서 **수동 비활성** 상태였고(무료 토큰 한도로 매일 실패), 이 저장소에서도 같은 상태로 둡니다. 공개 저장소는 분이 무료라 다시 켜도 비용은 0원입니다 — 필요할 때 `gh workflow enable -R hoppe00lg-byte/pickle-automation-public "<이름>"`으로 켭니다.

## 데이터 정책 (공개 저장소에 맞춘 정제)

- **복사함**: `state/*.json`(중복 알림 방지 상태), `scripts/blogger_state.json`(발행 순서·최근 글), `reports/resell-margin/*-latest.json`+`cards-price-history.json`(스캐너 기준값·웹진 동기화용), `trend-radar/output/radar-*`+`legends.json`(레이더 입력), `webnovel/*/state.json`(줄거리 이어쓰기), 최근 7일 `drafts/blogger/*.json`(주제 중복 방지).
- **복사 안 함(비공개 저장소 보관)**: 지난 리포트 전체 이력(`2026-*/cards-*` 등), 웹소설 회차 원고(`webnovel/*/ep*.md`), 유튜브 초안 영상·이미지(`youtube-drafts/*`), 웹진 초안 HTML, 썸네일·렌더 산출물.
- **코드 정제**: 금지 문자열 목록(`DENYLIST` — 실명·연락처·회사명·거주지)을 평문에서 **base64**로 바꾸고 실행 시 디코드합니다. 테스트 코드의 예시 문장도 같은 방식으로 바꿨습니다.
- **인증 정보**: 저장소에 값이 하나도 없습니다. 전부 Actions Secrets/Variables로만 넣습니다(README 목록 참고).

## 함께 바꾼 소비자

- `hoppe00lg-byte/hoppe00lg-byte.github.io`의 `Resell Picks Sync`(`resell-sync.yml`)가 읽는 경로를 `pickle-automation` → `pickle-automation-public`으로 바꿨습니다. 공개 저장소라 `MARGIN_REPORT_TOKEN` 없이도 읽힙니다.
- 비공개 저장소 `pickle-automation`의 워크플로 12종은 모두 비활성화해 중복 실행을 막았습니다(파일·이력은 그대로 보관).

## 남은 일 (사용자 손이 필요한 것)

- 새 저장소 **Settings → Secrets and variables → Actions**에 위 표의 Secrets와 Variables(`GROQ_MODEL`, `GEMINI_MODEL`, `OPENROUTER_MODEL`, `BLOGGER_BLOG_IDS`)를 한 번 넣어야 키가 필요한 워크플로(구글 블로그 발행·초안, 산업 데일리 요약, 칭푸 항공권)가 돕니다. 값은 집 PC `C:\IB-Auto\.env`에 있는 것을 그대로 붙여 넣으면 됩니다.
