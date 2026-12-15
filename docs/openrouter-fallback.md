# OpenRouter 무료 백업 연결 — 남은 1단계 (워크플로 파일)

2026-12-09 작업. 코드(`scripts/`)는 main 에 들어갔지만, **워크플로 5개 파일은 Pickle GitHub App 권한에
`workflows` 쓰기 권한이 없어 푸시가 거부**되었습니다. 아래 둘 중 하나로 마무리합니다.

- 반영할 변경: `docs/openrouter-fallback-workflows.patch` (아래 diff 와 같은 내용)
- 대상: `.github/workflows/`
  - `industry-daily-12.yml`
  - `blogger-drafts-groq.yml`
  - `webnovel-drafts.yml`
  - `auto-blogger-publish.yml`
  - `daily-content-drafts.yml`

## 1) 저장소에 시크릿 추가 (필수)

GitHub → `hoppe00lg-byte/pickle-automation-public` → Settings → Secrets and variables → Actions
→ **New repository secret**

| 이름 | 값 |
|---|---|
| `OPENROUTER_API_KEY` | OpenRouter → Keys 에서 만든 `sk-or-v1-...` |

선택: Variables 탭에 `OPENROUTER_MODEL` 을 만들면 모델을 바꿀 수 있습니다(비우면 `meta/muse-ember-1.1:free`).

## 2) 워크플로에 시크릿 전달 3줄 추가

각 워크플로의 `jobs.<job>.env:` 블록에서 `GROQ_MODEL: ${{ vars.GROQ_MODEL }}` 바로 아래에 넣습니다.

```yaml
      # Groq 무료 한도(TPD) 소진 시 자동 폴백 — 0원 무료 모델
      OPENROUTER_API_KEY: ${{ secrets.OPENROUTER_API_KEY }}
      OPENROUTER_MODEL: ${{ vars.OPENROUTER_MODEL || 'meta/muse-ember-1.1:free' }}
```

`daily-content-drafts.yml` 은 `GEMINI_MODEL` 아래에 넣습니다(같은 3줄 + `GROQ_API_KEY` 도 함께).

## 3) 키 검사 조건 완화 (Groq 키가 없어도 OpenRouter 만으로 돌게)

- `blogger-drafts-groq.yml`, `webnovel-drafts.yml`, `auto-blogger-publish.yml`
  ```bash
  if [ -z "${GROQ_API_KEY}" ] && [ -z "${OPENROUTER_API_KEY}" ]; then
    echo "::error::GROQ_API_KEY·OPENROUTER_API_KEY 시크릿이 모두 없습니다."; exit 1
  fi
  ```
- `industry-daily-12.yml`
  ```bash
  if [ -z "${GROQ_API_KEY}" ] && [ -z "${OPENROUTER_API_KEY}" ]; then
    echo "::warning::두 키가 모두 없어 요약 없이 제목만 모읍니다."; ARGS="$ARGS --no-llm"
  fi
  ```
- `daily-content-drafts.yml`: `GEMINI_API_KEY`·`GROQ_API_KEY`·`OPENROUTER_API_KEY` 셋 다 없을 때만 실패.

## 4) 워크플로 권한을 열어 두면 다음부터는 자동

GitHub → Settings → Applications → Pickle(또는 `github.com/apps/pickle`) → Configure
→ Repository permissions 에서 **Workflows: Read and write** 를 켜면, 다음부터는 이 패치를 그대로 푸시할 수 있습니다.

## 적용 확인

```bash
# Actions 탭에서 수동 1회 실행
gh workflow run industry-daily-12.yml -R hoppe00lg-byte/pickle-automation-public
gh run list --workflow industry-daily-12.yml -R hoppe00lg-byte/pickle-automation-public --limit 3
```

로그에 `openrouter:meta/muse-ember-1.1:free OK` 가 찍히면 폴백이 실제로 동작한 것입니다.
(Groq 가 정상이면 그 모델이 먼저 성공하고, Groq 가 429 면 OpenRouter 로 넘어갑니다.)

## 5) 사이트 저장소(인사이트 브리프) — 웹진 발행

`hoppe00lg-byte/hoppe00lg-byte.github.io` 의 `tools/auto_publish_webzine.py` 는 이미
Gemini → Groq → **OpenRouter** 3단 폴백으로 반영·푸시됨(커밋 `2140183`).
워크플로 `.github/workflows/auto-webzine-publish.yml` 만 같은 이유로 못 올렸으니, 아래 3줄을 넣습니다.

```yaml
      # Groq 하루 한도(TPD) 소진 시 0원 폴백 — 3순위 엔진(2026-12-09)
      OPENROUTER_API_KEY: ${{ secrets.OPENROUTER_API_KEY }}
      OPENROUTER_MODEL: ${{ vars.OPENROUTER_MODEL || 'meta/muse-ember-1.1:free' }}
```

같은 시크릿(`OPENROUTER_API_KEY`)을 사이트 저장소에도 등록해야 합니다
(Settings → Secrets and variables → Actions). 패치 파일: `docs/site-auto-webzine-workflow.patch`
