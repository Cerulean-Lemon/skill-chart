# 나의 스킬 차트

GitHub에서 새로 뜨는 Claude 스킬을 음악 차트처럼 매일 모아 보여 주는 개인 아카이브입니다.

- 사이트: https://cerulean-lemon.github.io/skill-chart/
- 매일 06:17(KST) GitHub Actions가 `refresh.py`로 데이터를 모아 `data.json`을 갱신하고 GitHub Pages에 배포합니다.
- 새로 들어온 스킬의 한국어 한 줄 요약은 Claude 정기 작업이 `ko_cache.json`에 채워 넣습니다(`missing_ko.json` 참고).

## 파일
| 파일 | 역할 |
| --- | --- |
| `index.html` | 차트 페이지 (Pretendard, Lucide 아이콘, GSAP) |
| `data.json` | 페이지가 읽는 데이터 (자동 생성) |
| `owned.json` | 내 보유 스킬 목록, 설명, 카테고리 — 새 스킬을 설치하면 여기에 추가 |
| `ko_cache.json` | 저장소별 한국어 요약 |
| `refresh.py` | 데이터 수집 + 안전 검사(위험·검사 불가 저장소는 차트에서 제외) (`--offline`: 검색 없이 다시 반영) |
| `scan_cache.json` | 저장소별 안전 검사 결과 캐시 |
| `launcher/skill_chart.py` | 맥용 설치 도우미 (127.0.0.1:8787에서 차트를 띄우고 설치 버튼 처리) |
| `launcher/스킬 차트.command` | 바탕화면 바로가기 (도우미 자동 업데이트 후 실행) |
