#!/usr/bin/env python3
"""나의 스킬 차트를 기본 브라우저로 엽니다. (바탕화면 바로가기용)"""
import os, subprocess, sys, webbrowser

URL = "https://cerulean-lemon.github.io/skill-chart/"

webbrowser.open(URL)

# macOS 터미널에서 .command 로 실행됐다면 창을 조용히 닫는다.
if sys.platform == "darwin" and os.environ.get("TERM_PROGRAM") == "Apple_Terminal":
    subprocess.Popen(["osascript", "-e",
                      'tell application "Terminal" to close (every window whose name contains "스킬 차트")'],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
