#!/usr/bin/env bash
# 端到端演示：
#   场景一（题面要求）：新增长词「长安」生效后，早先提交的短词「长」更正单
#                      确认时逐句变音对不上 -> 整单退回、报告差异、词表照旧；
#   场景二（并发正面）：互不冲突的「银行」更正单在别人先办之后仍可确认。
#
# 用法：
#   本地：BROADCAST_DB_PATH=/tmp/demo.db uvicorn app.main:app &
#         BASE=http://localhost:8000 ./scripts/demo.sh   （每次换新库即可重复）
#   容器：docker compose down -v && docker compose up --build -d 后运行本脚本
set -euo pipefail
BASE="${BASE:-http://localhost:8000}"
PP="python3 -m json.tool --no-ensure-ascii"

say() { printf '\n==================== %s ====================\n' "$*"; }

say "0. 健康检查与种子词表"
curl -s "$BASE/health"
echo
curl -s "$BASE/entries" | $PP

say "1. 先提交短词更正单 B：长 zhǎng -> cháng（拿到单号与 4 个变音句预览）"
B=$(curl -s -X POST "$BASE/tickets" -H 'Content-Type: application/json' \
  -d '{"note":"短词改音","changes":[{"op":"update","term":"长","new_reading":"cháng"}]}')
echo "$B" | $PP
B_NO=$(echo "$B" | python3 -c 'import sys,json;print(json.load(sys.stdin)["ticket_no"])')

say "2. 另一编辑提交长词更正单 A：新增「长安」-> Cháng'ān（3 个变音句）"
A=$(curl -s -X POST "$BASE/tickets" -H 'Content-Type: application/json' \
  -d '{"note":"新增长词","changes":[{"op":"add","term":"长安","new_reading":"Cháng'"'"'ān"}]}')
echo "$A" | $PP
A_NO=$(echo "$A" | python3 -c 'import sys,json;print(json.load(sys.stdin)["ticket_no"])')

say "3. 长词单 A 先确认生效（最长词条优先，播报端读法立刻变化）"
curl -s -X POST "$BASE/tickets/$A_NO/confirm" | $PP
curl -s "$BASE/broadcast/news/sentences/1" | $PP

say "4. 再确认短词单 B -> 预期 HTTP 409 退回，报告当前差异，词表照旧"
curl -s -o /tmp/b_reject.json -w 'HTTP_STATUS=%{http_code}\n' \
  -X POST "$BASE/tickets/$B_NO/confirm" || true
python3 -m json.tool --no-ensure-ascii /tmp/b_reject.json
echo "--- 退回后查询 B 单（status=rejected，diff 已落库可复查）---"
curl -s "$BASE/tickets/$B_NO" | $PP
echo "--- 当前生效词表：长 仍为 zhǎng，长安 已生效 ---"
curl -s "$BASE/entries" | $PP

say "5. 正面并发：互不冲突的「银行」更正单，别人先办过也能确认"
C=$(curl -s -X POST "$BASE/tickets" -H 'Content-Type: application/json' \
  -d '{"note":"银行读法调整","changes":[{"op":"update","term":"银行","new_reading":"yín háng（轻声）"}]}')
C_NO=$(echo "$C" | python3 -c 'import sys,json;print(json.load(sys.stdin)["ticket_no"])')
curl -s -X POST "$BASE/tickets/$C_NO/confirm" | $PP

say "6. 播报端始终按已生效词表取逐句读法"
curl -s "$BASE/broadcast/news" | $PP
echo
echo "演示完成。Swagger 文档：$BASE/docs"
