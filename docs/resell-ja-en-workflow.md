# 일본판·영문판 리셀 스캔을 자동 갱신에 넣는 방법

2026-11-28 도입. 새 스크립트 3개가 만든 리포트를 웹진이 읽는다.

| 스크립트 | 만드는 리포트 | 쓰는 곳 |
|---|---|---|
| `scripts/ja_scanner.py` | `reports/resell-margin/ja-goods-latest.json` · `ja-lux-latest.json` · `ja-cards-latest.json` | `ja/data/{goods,lux,cards}-picks.json` |
| `scripts/us_cards_scanner.py` | `reports/resell-margin/us-cards-latest.json` | `en/data/cards-picks.json` |
| `tools/sync_resell_picks.py` (사이트 저장소) | — | 위 리포트를 자동으로 집어 넣는다(플래그 없이도 기본 경로) |

## 실행 커맨드 (2시간 주기 액션에 추가된 것)

```bash
cd work/pickle-automation-public && python3 scripts/ja_scanner.py          # 3~5분
cd work/pickle-automation-public && python3 scripts/us_cards_scanner.py    # 2~3분
cd work/webzine-site && python3 tools/sync_resell_picks.py          # 플래그 없이 ja/en 자동 반영
```

`--check`(사이트 동기화), `--dry-run`(스캐너)은 파일을 쓰지 않고 결과만 본다.
스캐너 옵션: `--only goods,lux,cards`, `--limit N`, `--cards sv2a-201,OP13-118-SEC`.

## GitHub Actions 에 넣을 때

`.github/workflows/resell-scanner.yml` 의 `Run margin scanner` 스텝 뒤에:

```yaml
      - name: Run Japan scanner (ja goods / lux / cards)
        continue-on-error: true
        run: python3 scripts/ja_scanner.py

      - name: Run US cards scanner (en cards)
        continue-on-error: true
        run: python3 scripts/us_cards_scanner.py
```

그리고 `timeout-minutes: 45` → `75`.

`.github/workflows/resell-sync.yml`(사이트 저장소)의 리포트 받기 단계에 네 줄을 더한다.

```yaml
          fetch ja-goods-latest.json "$RUNNER_TEMP/ja-goods-latest.json" || echo "일본판 상품 리포트 없음 — ja 사본은 한국 데이터 유지"
          fetch ja-lux-latest.json   "$RUNNER_TEMP/ja-lux-latest.json"   || echo "일본판 명품 리포트 없음 — ja 사본은 한국 데이터 유지"
          fetch ja-cards-latest.json "$RUNNER_TEMP/ja-cards-latest.json" || echo "일본판 카드 리포트 없음 — ja 사본은 한국 데이터 유지"
          fetch us-cards-latest.json "$RUNNER_TEMP/us-cards-latest.json" || echo "미국 카드 리포트 없음 — en 사본은 한국 데이터 유지"
```

동기화 단계에서는 `--ja-goods-report`·`--ja-lux-report`·`--ja-cards-report`·`--us-cards-report` 로 경로를 넘긴다.

> 2026-11-28 현재 GitHub App 토큰에 `workflows` 권한이 없어 이 워크플로 파일 수정은 푸시되지 않는다(403). 워크플로는 GitHub 웹 편집이나 권한이 있는 토큰으로 반영해야 하고, 그때까지는 2시간 주기 액션이 같은 커맨드로 갱신한다.
