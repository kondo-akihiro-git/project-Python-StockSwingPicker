#!/bin/sh
# 調査アプリを起動する(http://127.0.0.1:8765)
cd "$(dirname "$0")/.." && exec python3 src/app.py
