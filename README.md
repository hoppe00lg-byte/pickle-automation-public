# pickle-automation-public

`pickle-automation`(비공개)의 예약 워크플로를 **공개 저장소에서 무료(0원)**로 돌리기 위한 공개 사본입니다.
비공개 저장소는 Actions 무료 2,000분/월을 다 써서 2026-12-15부터 실행이 멈췄고, 공개 저장소는
표준 러너 분(minutes)이 과금되지 않습니다. 이전 배경과 목록은 `docs/migration-to-public.md` 참고.

## 이 저장소의 규칙

- **인증 정보는 코드·커밋에 절대 넣지 않습니다.** 모든 키·토큰·OAuth 값은 **GitHub Actions Secrets**에만 둡니다
  (`GROQ_API_KEY`, `OPENROUTER_API_KEY`, `GEMINI_API_KEY`, `BLOGGER_CLIENT_ID`, `BLOGGER_CLIENT_SECRET`,
  `BLOGGER_REFRESH_TOKEN`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `TRAVELPAYOUTS_TOKEN`, `SITE_REPO_TOKEN`).
  모델명·블로그 ID 처럼 비밀이 아닌 값은 **Variables**(`GROQ_MODEL`, `GEMINI_MODEL`, `OPENROUTER_MODEL`, `BLOGGER_BLOG_IDS`)에 둡니다.
- **개인정보(실명·연락처·주소·회사명)는 코드에도 커밋 메시지에도 남기지 않습니다.** 생성 스크립트의 금지 문자열
  목록(`DENYLIST`)은 평문 대신 base64로 보관하고 실행할 때 디코드합니다.
- **데이터 정책**: 워크플로가 만든 결과는 이 저장소에 커밋되어 공개됩니다. 그래서 공개해도 되는 것만 둡니다
  (이미 공개된 블로그·웹진 글, 공개 시세 리포트, 공개 채널 알림 상태). 지난 리포트 전체 이력·초안 이미지·영상
  원본은 옮기지 않았고, 비공개 저장소에 그대로 남아 있습니다.

---

# pickle-automation (자동화 내용)

자동화가 하는 일 네 가지.

0. **리셀 마진 스캐너** (`scripts/resell_scanner.py`) — 매일 08:00 KST에 해외 판매가와 국내 시세를
   실제로 조회해 관부가세·국제배송·수수료를 뺀 순마진을 계산하고 `reports/resell-margin/`에 남긴다.
   등록·구매는 하지 않는다(사람이 고르는 리포트까지).
1. **트렌드 레이더** (`trend-radar/`) — 매일 06:40 KST에 구글 트렌드·구글 뉴스·네이버 자동완성을 모아
   `trend-radar/output/radar-blog.md`·`radar-blog.json`(그리고 유튜브 `radar-youtube.*`)으로 남긴다.
2. **일일 초안 생성** (`scripts/generate_daily_drafts.py`) — 매일 07:00 KST에 Gemini API로
   인사이트 브리프 기사 3편 + 구글 블로그 6곳 글 6편의 **초안**을 `drafts/{YYYY-MM-DD}/`에 만든다.
   발행은 하지 않는다.
3. **유튜브 초안 생성** (`scripts/generate_youtube_drafts.py` + `scripts/render_shorts.py`) —
   매일 07:15 KST에 레이더의 떡상 주제로 정보 채널 쇼츠 1편 + 딥히스토리 롱폼 1편의 **초안**을
   `youtube-drafts/{YYYY-MM-DD}/`에 만들고, 쇼츠는 ffmpeg로 초안 MP4까지 빌드한다. 업로드는 하지 않는다.

# 🆓 무료 AI 초안 (2026-11-30 추가) — 피클 토큰 절감

Gemini 선불 크레딧이 소진(HTTP 402)된 뒤로, 글쓰기를 **Groq 무료 플랜(0원)**으로 넘겼다.
무료 한도는 **모델별** 30 RPM · 1,000 RPD · **8,000 TPM** · **200,000 TPD** (조직 단위, 키를 늘려도 늘지 않음)
→ 용도별로 모델 바구니를 나눠 쓴다.

| 워크플로 | 시각 | 만드는 것 | 모델 |
|---|---|---|---|
| `webnovel-drafts.yml` | 매일 07:50 KST | 네이버 웹소설 5작품 다음 회차 **초안** (`webnovel/{novelId}/ep{NNN}.md`) | `gpt-oss-120b` → `qwen/qwen3.8-27b` |
| `blogger-drafts-groq.yml` | 매일 20:40 KST | 구글 블로그 6곳 초안 (`drafts/{날짜}/blogger/`) | `gpt-oss-20b` → `qwen` → `120b` |

- `scripts/llm_client.py`: Groq 우선 클라이언트. TPM 창 계산·429 `retry-after` 재시도·모델 폴백·JSON 강제 실패 시 해제.
  **Groq 사슬이 전부 실패하면(429 TPD 소진·5xx·키 없음) OpenRouter `meta/muse-ember-1.1:free`로 자동 폴백**한다(2026-12-09 추가).
  - 시크릿: `GROQ_API_KEY`(1순위), `OPENROUTER_API_KEY`(백업). 저장소 **Variables**에 `OPENROUTER_MODEL`을 두면 모델명을 바꿀 수 있다(기본 `meta/muse-ember-1.1:free`).
  - 둘 다 없으면 초안 생성이 실패하므로, 새 저장소를 만들 때 두 시크릿 중 하나는 꼭 넣는다.
  - 무료 OpenRouter 모델은 입력 100만 토큰 컨텍스트·단가 0이며, 하루 호출 한도가 있으므로 429는 Groq와 같이 처리한다.
- `scripts/generate_webnovel_drafts.py`: 상태 파일(`webnovel/*/state.json`)로 줄거리를 이어받아 설계 1 + 장면 3 + 요약 1회로 한 화를 만든다.
  긴 노트를 읽지 않으므로 피클이 회차마다 쓰던 토큰(20K 안팎)이 5~7K로 줄어든다.
- `scripts/generate_daily_drafts.py`: `DRAFTS_ENGINE=groq` 또는 Gemini 402 → Groq 자동 전환(`call_model`).
- 검사: 분량·금지어(실명/실제 회사/거주지)·상투적 표현·한자 섞임 → frontmatter `problems:`에 남긴다.
- 테스트: `python3 tests/test_webnovel_pipeline.py`, `python3 tests/test_engine_switch.py`

**품질 실측(2026-11-30)**: `gpt-oss-20b`는 한국어 장편 창작에 쓰지 말 것(설정 위반·문단 반복).
웹소설은 `qwen/qwen3.8-27b` 초안이 쓸 만하며, **장면 구성은 그대로 두고 문장·사실만 다듬어** 발행한다.

## 왜 초안만 만드나

피클(Pickle) 쪽 예약 작업이 본문을 쓰면 매번 비싼 모델 토큰을 쓴다. 그래서 값싼 Gemini로
**재료가 갖춰진 초안**(근거 출처·수치·검색 설명·라벨·이미지 프롬프트·사실 확인 메모)을 미리 만들어 두고,
피클은 그 초안을 검토·수정해 발행만 한다. 절약되는 것은 피클 토큰이고, 발행 판단과 문장 다듬기는
여전히 사람(피클)이 한다.

## 만드는 것

```
drafts/2026-11-26/
  index.md                 오늘 초안 목차 (제목·분량·모델·미달 표시)
  run-meta.json            생성 시각, 모델, 실패 내역
  webzine/
    economy.json  .html    경제·금융 1편
    ai.json       .html    AI·테크 1편
    trade.json    .html    무역·원자재 1편
  blogger/
    jjongfather.json .md           쫑이아빠 여행 (한글)
    jjongpapa.json .md             쫑이 아빠 가상자산 (한글)
    easycoinwalk.json .md          Easy Coin Walk (영문)
    vitalyears10.json .md          VITAL YEARS (한글)
    retirement-note.json .md       The Retirement Channel (한글)
    beatsandstreetskorea.json .md  Beats & Streets Korea (영문)
```

### 웹진 초안 JSON 주요 필드
`id · category(economy|ai|trade) · title · deck · summary[3] · body_markdown · tags · cover ·
readMinutes · sources[] · factCheck · i18n{en,ja,zh}` — `i18n`은 제목·부제·요약·태그·담당 표기만
4개국어로 담는다(본문 번역은 사이트 현지화 단계에서 한다). 필드 이름은
`webzine-site/data/articles*.json` 스키마에 맞췄다.

### 블로그 초안 JSON 주요 필드
`blog · domain · language · title · post_type(검색형|홈판형) · meta_description(검색 설명) ·
labels · body_markdown · body_html · footer_html(카톡·텔레그램 고정 링크) · stats ·
three_questions · image_prompts · internal_link_topic · fact_check · sources · meta`

`.md` 파일은 frontmatter + 본문 + **발행 전 점검**(검색 설명·라벨·이미지 프롬프트·내부 링크 후보·
사실 확인·출처)을 한 문서에 담아 그대로 검토할 수 있게 했다.

## 규칙 (프롬프트에 고정)

- **개인정보·실제 회사·거주지 비노출**: 실제 인물 이름, 회사명(수입사 포함), 동네·주소, 연락처,
  개인의 재무 상황은 쓰지 않는다. 필요하면 "○○상사", "한 중소 수입업체"처럼 일반화한다.
  스크립트가 결과물을 다시 검사해 금지 문자열이 남으면 재작성시킨다(`DENYLIST`).
- **사실 근거**: 제공된 근거 자료(레이더 헤드라인 + 구글 뉴스 RSS) 밖의 수치·인용을 만들지 않는다.
  확인되지 않은 부분은 "확인되지 않음"으로 남기고 `fact_check`에 적는다.
- **AI 티 제거**: 상투적 도입·마무리, 목록 나열, 근거 없는 전망, 반복 문장 금지. 모든 H2 절에
  구체 수치·날짜·기관을 최소 1개 넣는다.
- **분량**: 영문 1,400 words 이상 / 국문 공백 제외 2,400자 이상(어절 800~1,000). 미달이면 최대 3회
  재작성하고, 그래도 미달이면 초안은 남기되 `index.md`에 ⚠️로 표시한다.
- **중복 방지**: 직전 7일 초안 제목을 프롬프트에 넣어 같은 블로그에 같은 주제가 반복되지 않게 한다.
  `jjongpapa`(한글)와 `easycoinwalk`(영문)는 같은 날 각도를 분리한다.

## 실행

```bash
# 전체 (웹진 3 + 블로그 6)
GEMINI_API_KEY=... python3 scripts/generate_daily_drafts.py

# 일부만
GEMINI_API_KEY=... python3 scripts/generate_daily_drafts.py --only webzine --section ai
GEMINI_API_KEY=... python3 scripts/generate_daily_drafts.py --only blogger --blog jjongpapa
GEMINI_API_KEY=... python3 scripts/generate_daily_drafts.py --date 2026-11-27 --workers 3
```

- 표준 라이브러리만 쓴다(`urllib.request`로 Gemini REST 직접 호출). pip 설치 없음.
- 모델: `gemini-3.5-flash` → `gemini-flash-lite-latest` → `gemini-3.1-flash-lite` → `gemini-2.5-flash`
  순서로 폴백. 429/503은 지수 백오프로 재시도. `GEMINI_MODEL` 환경변수로 첫 모델을 바꿀 수 있다.
- 종료 코드: 하나라도 실패하면 1(워크플로우가 빨간불로 보이게), 전부 성공하면 0.

## GitHub Actions

`.github/workflows/daily-content-drafts.yml`

- 매일 07:00 KST(`0 22 * * *` UTC) + 수동 실행(`workflow_dispatch`, `date` 입력 선택).
- `GEMINI_API_KEY` 저장소 시크릿 사용.
- 초안을 커밋·푸시한다(`chore(drafts): ...`). 같은 날 다시 돌리면 그날 폴더를 덮어쓴다.

---

# 🎬 유튜브 초안 파이프라인

`.github/workflows/youtube-drafts.yml` — 매일 07:15 KST(`15 22 * * *` UTC) + 수동 실행.

```
youtube-drafts/2026-11-26/
  index.md                  오늘 초안 요약(제목·결론 카드·분량·경고)
  run-meta.json             모델·소요시간·중복으로 건너뛴 주제·오류
  shorts-info/              정보 채널 쇼츠 (생활정보·지원금 1순위)
    draft.json              결론 카드 + 장면 25개(내레이션·화면 문구·이미지 프롬프트)
    subtitles.ass           고대비 자막(흰 글자 + 검은 외곽선, 하단 300px)
    image-prompts.json      2초 컷별 이미지 프롬프트(9:16)
    script.md               사람이 읽는 대본·컷 표
    title-caption.txt       제목·설명란·해시태그 복붙용
    shorts.mp4              ffmpeg 초안 영상(결론 카드 1.5초 + 2초 컷, 자막·BGM·줌)
    render-meta.json        렌더 방식(edge-tts/2초 고정)·장면별 길이·용량
  longform-history/         딥히스토리 롱폼 (역사·미스터리 1순위)
    draft.json              제목·도입 훅·5챕터 나레이션·태그 5개·확인 필요 메모
    script.md               전체 대본(챕터별 예상 타임코드)
    description.md          설명란(목차 타임코드 포함)
    tags.txt / image-prompts.json
```

## 만드는 방식

- **주제**: `trend-radar/output/radar-youtube.json`의 분야별 떡상 1순위. 최근 14일 초안과
  제목 키워드가 자카드 0.5 이상 겹치면 다음 순위로 넘어간다(중복 주제 차단).
- **근거**: 레이더 항목 + 같은 분야 경쟁 영상 + 구글 뉴스 RSS(최근 14일). 프롬프트에 근거 밖
  수치·기한·기관명을 만들지 말라고 고정하고, 결과를 `fact_check`·`verify_notes`에 남긴다.
- **쇼츠 대본**: 결론 카드(0~1.5초) + 2초 컷 25개. 장면당 내레이션 10~16자, 합계 240~300자
  (45~55초 분량). 분량·장면 수·금지 문자열을 검사해 어긋나면 최대 3회 다시 쓴다.
- **롱폼**: 아웃라인 1회 + 챕터별 1회(5회) 호출로 잘림 없이 쓴다. 챕터당 900~1,200자, 총 4,000자 이상.
- **렌더**: 장면 문구를 1080×1920 스틸 카드로 그리고(색 팔레트 순환) zoompan 줌 → 클립 연결 →
  ASS 자막 번인 → 합성 BGM(저음 앰비언트, 플레이스홀더) 믹스. 음성은 무료 edge-tts로 장면별
  합성해 실제 음성 길이에 맞춰 컷 길이·자막 시각을 다시 계산한다. TTS가 실패하면 음성 없이
  2초 고정 컷으로 빌드하고 `render-meta.json`의 `timing_mode`에 남긴다.
- **금지**: 실명·실제 회사·거주지·연락처·개인 재무 정보(`scripts/yt_common.py` `DENYLIST`),
  근거 없는 수치, "여러분/지금부터/알아보겠습니다" 같은 상투적 도입.

## 실행

```bash
GEMINI_API_KEY=... python3 scripts/generate_youtube_drafts.py --date 2026-11-26
GEMINI_API_KEY=... python3 scripts/generate_youtube_drafts.py --only longform
python3 scripts/render_shorts.py --date 2026-11-26            # edge-tts 시도
python3 scripts/render_shorts.py --date 2026-11-26 --no-tts   # 음성 없이 2초 컷
python3 scripts/check_youtube_drafts.py --date 2026-11-26     # 최종 검사
```

- ffmpeg·Pillow·edge-tts가 필요하다(`assets/fonts/NotoSansKR-Medium.otf`는 저장소에 포함 — 공백 글리프가
  없는 폰트는 쓰지 않는다).
- 종료 코드: 생성이 하나라도 실패하면 1. 렌더는 TTS 실패를 삼키고, 영상 자체가 안 나오면 1.
- `shorts.mp4`는 14일 지난 것부터 작업 트리에서 지운다(git 이력에는 남는다).

## 다음 단계 (아직 안 함)

- 피클 예약 작업(`📝-구글-블로그-6개-애드센스-글-발행`, `💹/🤖/🚢-인사이트-브리프-*-발행`)이
  `drafts/{오늘}/`을 먼저 읽고 있으면 그 초안을 쓰고, 없으면 지금처럼 직접 쓰게 연결한다.
- 발행 후 `drafts/{날짜}/published.json`에 발행 URL·색인 요청·X 게시 여부를 기록하는 후처리.

# 🔍 리셀 마진 스캐너

`.github/workflows/resell-scanner.yml` — 매일 08:00 KST(`0 23 * * *` UTC) + 수동 실행.

```bash
python3 scripts/resell_scanner.py                       # 오늘 날짜로 스캔
python3 scripts/resell_scanner.py --top 15 --dry-run     # 파일 없이 콘솔만
python3 scripts/resell_scanner.py --terms "dunk low" --no-musinsa
python3 scripts/resell_scanner.py --no-global            # 해외직구 품목(전자기기·캠핑·생활·레고/피규어) 생략
python3 scripts/resell_scanner.py --no-cards             # 기념카드(TCG) 생략
python3 scripts/cards_scanner.py --game onepiece         # 카드만, 게임 지정
python3 scripts/probe_cards_sources.py --hosts           # 카드 소스 생존 점검
python3 scripts/global_scanner.py --top 15               # 해외직구 품목만 따로 스캔(54개 품목)
python3 scripts/global_scanner.py --only lego --dry-run  # 카테고리만 콘솔 확인
python3 scripts/probe_resell_sources.py                 # 소스 생존 점검(어디가 막히는지 확인)
python3 scripts/probe_global_sources.py                 # 직구 품목 소스 생존 점검
```

```
reports/resell-margin/
  2026-11-26.md      사람용 리포트(상위 마진 표 + 계산 근거 + 소스 상태)
  2026-11-26.json    그날 전체 결과
  latest.json        최신 결과(자동화 연동용)
  global-2026-11-26.md/json   해외직구 품목(전자기기·캠핑·생활용품·레고/피규어) 리포트
  global-latest.json          최신 직구 품목 결과(웹진 data/global-picks.json 원본)
  cards-*.md/json             기념카드(TCG: 포켓몬·원피스·유희왕) 국내외 시세·마진
  cards-latest.json           최신 카드 결과(웹진 data/cards-picks.json 원본)
  cards-price-history.json    카드별 국내가·순마진 관측 이력(이상치 필터 기준값)
```

## 계산

| 단계 | 내용 |
|---|---|
| 구매 원가 | 해외 판매가 × 환율(open.er-api.com → frankfurter 순, 실패 시 설정값) × (1 + 카드 1.5%) |
| 국제 배송 | 배대지 무게 구간 요율(미국 0.5kg 9,900원부터) + 취급 수수료 |
| 관부가세 | 물품가격이 **미국 $200 / 그 외 $150** 초과일 때만 관세(신발·의류 13%, 잡화 8%) + 부가세 10% + 통관 4,000원 |
| 국내 정산 | 판매가(국내 시세 − 리셀 할인 8%) − 플랫폼 수수료 5.8% − 국내 택배 3,000원 |
| 순마진 | 정산액 − (구매 원가 + 국제 배송 + 관부가세), 20,000원 이상은 리포트에서 🔴 표시 |

요율·한도·무게는 `scripts/resell_config.json` 한 곳에서 바꾼다.

## 해외직구 품목(전자기기·캠핑·생활용품·레고/피규어)

`scripts/global_config.json`의 **54개 품목**을 모델 코드로 매칭한다(레고 세트번호, SCS-020T·A1289 같은 제품 코드).

| 구분 | 소스 | 비고 |
|---|---|---|
| 해외(미국·일본) 구매가 | 브랜드 공식 스토어의 Shopify 공개 검색·상품 JSON — `snowpeak.com`·`nemoequipment.com`·`helinox.com`·`thermarest.com`·`seatosummit.com`·`keychron.com`·`us.anker.com`·`baseus.com`·`zojirushi.com`·`usagundamstore.com`·`gundamplanet.com`·`ankerjapan.com`·`kinto.co.jp` | 상품명 토큰이 모두 맞는 첫 상품, 통화는 `/cart.js` |
| 해외(레고) | `brickset.com` 세트 페이지의 공식 RRP(미국 소비자가) | 정가 기준. 국내 등록가가 정가의 2.2배를 넘는 단종·희소 세트는 순위 제외 |
| 국내 판매가 | `www.enuri.com` 가격비교 검색 | 모델명 일치 매물만 → 중앙값. 다나와·네이버·쿠팡·11번가·KREAM·아마존·라쿠텐은 해외 IP 차단 |

- 무게·관세율·면세 한도(미국 $200 / 일본 $150)는 `resell_config.json` 값을 그대로 쓴다.
- 같은 모델이 아니라고 보이는 매물(부품·사은품, 해외가 환산액의 35% 미만)은 '모델 불일치 의심'으로 계산에서 뺀다.
- 매칭되지 않은 품목은 리포트의 '이번에 매칭되지 않은 품목' 표에 이유와 함께 남는다.

## 기념카드(TCG: 포켓몬·원피스·유희왕)

`scripts/cards_config.json`의 **38종**(포켓몬 20 · 유희왕 12 · 원피스 6)을 **판본 코드**로 매칭한다.

| 구분 | 소스 | 비고 |
|---|---|---|
| 해외(일본) 구매가 | 카드러쉬 그룹 상품 목록 — `cardrush-pokemon.jp`(포켓몬) · `cardrush-op.jp`(원피스) · `cardrush.jp`(유희왕) | 상품명의 `{201/165}`·`{OP01-001}`·`{QCCP-JP001}` 코드로 특정. 재고 있고 상태 B·C가 아닌 기본 판본만 |
| 국내 판매가 | `tcgindex.org` (일어판) 판본 페이지 | 그 페이지에 적힌 KREAM 판매 등록가(최저) + 확인 날짜. 판본 코드가 정확히 같은 페이지만 |

- 같은 코드라도 페러럴·프로모·재판이면 값이 몇 배 갈리므로 **판본 코드 완전 일치**만 채택한다.
  (예: `SV2A201-165`, `OP01-001-L-P`, `TRC1-JP000`)
- 국내 등록가가 일본 소매가의 **12배를 넘거나 1/10에 못 미치면** 같은 판본이 아닌 것으로 보고 뺀다(원피스에서 실제로 발생).
- **이상치(허수 매물) 필터**: KREAM 최저 등록가는 매물 한 건이 비정상 호가로 올라오면 시세가 통째로 튄 것처럼 보인다.
  그래서 `reports/resell-margin/cards-price-history.json`에 카드별 국내가·순마진 이력을 쌓고, 직전 정상 관측(최근 28일) 대비
  **국내가 +100% 이상** 또는 **일본 구매가는 그대로인데 순마진이 총원가의 절반 이상 늘어난** 항목은 순위에서 빼고
  리포트의 '이상치로 제외한 카드'와 JSON `spikes`에 근거(직전 값·상승률)를 남긴다. 이상치로 제한 관측은 기준값으로 쓰지 않는다.
  기준은 `cards_config.json`의 `kr_spike_pct`·`spike_lookback_days`·`margin_spike_frac`·`jp_stable_pct`.
- 웹진 동기화(`webzine-site/tools/sync_resell_picks.py`)도 `spike`·`spikes` 항목을 한 번 더 걸러 화면에 올리지 않는다.
- 감정품(PSA·BGS)·상태 B·C(찍힘) 매물·다른 언어판(英語/アジア)은 계산에서 뺀다.
- 국내 기준가가 30일 넘게 갱신되지 않은 카드, 재고가 없는 카드는 '제외'로 남긴다.
- 매직 더 개더링·스포츠 카드는 **국내 기준가를 주는 소스가 없어**(TCGIndex에 MTG·스포츠 시장 없음) 넣지 않았다.

## 실제 조회 소스(2026-11-26 GitHub Actions 실측)

| 구분 | 소스 | 결과 |
|---|---|---|
| 구매 | `api.nike.com` 미국 상품 피드(검색어 지원) | ✅ 사용 |
| 판매 | `api.nike.com` 한국 상품 피드(같은 상품코드로 대조) | ✅ 사용 |
| 판매 | `www.musinsa.com` 검색(상품명에 브랜드 상품코드 포함) | ✅ 사용(연속 요청에 민감 → 4초 간격, 6건만) |
| 환율 | open.er-api.com · api.frankfurter.app | ✅ 사용 |

차단이 확인되어 **쓰지 않는** 소스: KREAM(500), 네이버 쇼핑(418/JS 렌더링), 다나와(리다이렉트),
11번가(520), G마켓·쿠팡·SSG·올리브영(403), 아마존 US(503)·JP(로봇 페이지), 이베이(403),
라쿠텐(차단), 야후쇼핑JP(500), 유니클로 US/JP(Akamai 404), ASOS·아디다스(403).
→ 그래서 국내 시세는 나이키 공식가 + 무신사 실판매가로 잡는다. KREAM 리셀가가 필요하면
   별도 접근(로그인 세션·프록시)이 필요하다.

## 매칭 규칙

- **동일코드**: 미국·한국에 같은 상품코드(styleColor, 예 `HQ1625-301`)가 있으면 그 가격을 그대로 비교한다.
- **동일모델**: 한국에 같은 색상이 없으면 코드 앞자리가 같은(같은 모델) 색상들의 **중앙값**을 국내 시세로 쓴다. 리포트 `일치` 열에 표시된다.
- 상품코드가 겹치지 않는 상품은 리포트에 넣지 않는다.

## 주의

- 사업용(판매 목적) 수입은 원칙적으로 목록통관(자가사용) 대상이 아니다. 이 리포트는 목록통관 면세 한도를
  가정한 **추정치**이며, 실제 통관·세액은 세관 판정에 따른다.
- 표시된 국내 시세는 '지금 팔면 받는 값'이 아니라 '그 가격대에 거래되는 값'이다. 재고·할인은 수시로 바뀐다.
- 개인정보·API 키를 쓰지 않는다. 모든 요청은 공개 페이지만 읽는다.
