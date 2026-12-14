#!/bin/bash
# 나의 스킬 차트 — 더블클릭하면 설치 도우미를 켜고 브라우저로 차트를 엽니다.
DIR="$HOME/Desktop/.skill-chart"
RAW="https://raw.githubusercontent.com/Cerulean-Lemon/skill-chart/main/launcher/skill_chart.py"
URL="https://cerulean-lemon.github.io/skill-chart/"
mkdir -p "$DIR"
# 도우미 최신본 받기 (실패하면 갖고 있던 것 사용)
curl -fsSL "$RAW" -o "$DIR/skill_chart.py.new" 2>/dev/null && python3 -m py_compile "$DIR/skill_chart.py.new" 2>/dev/null && mv "$DIR/skill_chart.py.new" "$DIR/skill_chart.py"
rm -f "$DIR/skill_chart.py.new"
if command -v python3 >/dev/null 2>&1 && [ -f "$DIR/skill_chart.py" ]; then
  nohup python3 "$DIR/skill_chart.py" >"$DIR/log.txt" 2>&1 &
  disown
else
  open "$URL"
fi
(sleep 1; osascript -e 'tell application "Terminal" to close (every window whose name contains "스킬 차트")' >/dev/null 2>&1) &
exit 0
