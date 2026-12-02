# 电台共用词表 · 改音确认 API

几档电台节目（新闻、路况、生活、音乐）共用一份播报词表。编辑对词条做增删改后
生成**更正单**，系统按句给出新旧读法预览；确认时重新校验**词条值**与**逐句变音
明细**，两项都与预览时一致才让更正生效；否则整单退回并报告当前差异，词表保持
不变。播报端在任何时刻都按同一份**已生效**词表取逐句读法。

## 1. 核心规则

### 逐句匹配（`app/matching.py`）

- 每句按原文**从左到右**扫描；
- 每个位置在所有能命中的词条里取**最长词条**（如词表同时有 `长`、`长安`、
  `长安街`，原文「长安街」整体命中 `长安街`，而不是 `长安`+`街`）；
- 未匹配的字（含标点）**原样保留**；
- 整句读法 = 各片段读法以空格连接，同时返回 `tokens` 明细（原文片段 → 读法）。

### 更正单的乐观并发确认（`app/service.py`）

提交更正单时落库两张快照：

1. `ticket_changes`：每个词条改动的操作类型、提交时的旧读法/版本、目标读法；
2. `ticket_sentence_previews`：所有变音句逐句的新旧读法与 token 明细。

确认时在一个事务内重新做两项校验：

| 校验 | 内容 | 不通过的差异类型 |
| --- | --- | --- |
| 词条值 | `add` 的词条仍不存在；`update/delete` 的当前生效读法仍等于预览时的旧读法 | `term_already_exists` / `term_missing` / `value_changed` |
| 逐句变音 | 快照中每句的 old/new 与当前重算结果逐句一致，且不存在快照外新冒出的变音句 | `old_changed` / `new_changed` / `newly_affected` / `missing` |

- 两项都通过 → 同事务内写回词表（update 版本号 +1），单据置 `confirmed`；
- 任意一项不通过 → 单据置 `rejected`，差异 JSON 落库 `reject_diff` 并随
  `HTTP 409` 返回，**词表一个字都不改**；
- 互不冲突的其他更正单先办：因为比对基于"当前生效值"而不是提交顺序，本单
  两项仍对得上时照样可以确认。

### 核算期间播报不受影响

- SQLite 开启 WAL，写事务不阻塞只读查询；
- 所有写操作由进程内锁串行化，播报端只读已提交（已生效）的数据；
- `previewed` 状态的更正单不会影响任何播报读法。

## 2. 目录结构

```
app/
  config.py     # 数据库路径（环境变量 BROADCAST_DB_PATH）
  db.py         # SQLite 连接与表结构
  matching.py   # 左到右最长匹配引擎
  schemas.py    # Pydantic 模型
  service.py    # 种子数据、更正单提交/确认、播报查询
  main.py       # FastAPI 路由
tests/          # pytest：匹配引擎 5 项 + API 端到端 12 项
scripts/demo.sh # 命令行端到端演示
Dockerfile
docker-compose.yml
```

## 3. 启动（Docker Compose）

```bash
docker compose up --build
# API:      http://localhost:8000
# Swagger:  http://localhost:8000/docs   （可直接在线试演）
# 健康检查:  http://localhost:8000/health
```

SQLite 数据文件存放在命名卷 `broadcast-data`（容器内 `/data/broadcast.db`），
首次启动幂等灌入种子数据：

- 节目：`news` 新闻早高峰、`traffic` 路况直播间、`life` 生活伴你行、`music` 音乐漫游
- 词表：`长 → zhǎng`、`银行 → yín háng`
- 固定稿件 6 句（按 `节目 + 句编号` 寻址）

停止并清空数据：`docker compose down -v`

## 4. 在 /docs 演示：新增长词后，短词更正被退回

种子词表只有短词 `长 → zhǎng`，因此新闻第 1 句「长安街…」当前读作
`zhǎng 安 街 …`。

1. **先提交短词更正单 B**：`POST /tickets`
   ```json
   {"note": "短词改音",
    "changes": [{"op": "update", "term": "长", "new_reading": "cháng"}]}
   ```
   响应拿到单号（如 `TCK-0001`）和 4 个变音句的新旧读法——先**不要确认**。

2. **另一编辑提交长词更正单 A**：`POST /tickets`
   ```json
   {"note": "新增长词",
    "changes": [{"op": "add", "term": "长安", "new_reading": "Cháng'ān"}]}
   ```
   预览含 3 个出现「长安」的变音句。

3. **长词单 A 先确认**：`POST /tickets/TCK-0002/confirm` → `confirmed`。
   此时 `GET /broadcast/news/sentences/1` 已变成 `Cháng'ān 街 …`（长词优先）。

4. **再确认短词单 B**：`POST /tickets/TCK-0001/confirm`
   → **HTTP 409**，单据置 `rejected`，响应逐句报告差异：
   - `entry_diffs` 为空（`长` 的生效值确实还是 `zhǎng`，没人改过这个词条）；
   - `sentence_diffs` 中含「长安」的三句为 `old_changed`（预览里的旧读法
     `zhǎng 安 …` 与当前生效读法 `Cháng'ān …` 对不上），其余含「长」的句子
     在候选词表下重算的新读法也与快照不同（`new_changed`）；
   - `GET /entries` 可见词表照旧：`长 → zhǎng` 未被改成 `cháng`，
     `长安 → Cháng'ān` 保留。

5. **正面并发对照**：再提交一单 `update 银行 → yín háng（轻声）` 并确认 →
   正常 `confirmed`（只影响 life 第 1 句）。说明被退回的只是真正对不上的单子，
   互不冲突的更正不受影响。

命令行一键复演：`./scripts/demo.sh`

## 5. API 一览

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/health` | 健康检查 |
| GET | `/entries` | 当前生效词表（长词条在前） |
| POST | `/tickets` | 提交词条增删改，返回单号 + 全部变音句新旧读法 |
| POST | `/tickets/{ticket_no}/confirm` | 确认；校验不过返回 409 + 当前差异 |
| GET | `/tickets/{ticket_no}` | 查询单据（含预览快照 / 退回差异） |
| GET | `/programs` | 节目列表 |
| GET | `/broadcast/{program_code}` | 某节目全部句子的逐句读法 |
| GET | `/broadcast/{program_code}/sentences/{sentence_no}` | 单句读法 |

改动操作类型：`add`（对照**已生效词表**词条须不存在，需带 `new_reading`）、
`update`（词条须存在，需带 `new_reading`）、`delete`（词条须存在）。同单内
词条不可重复。待确认（`previewed`）单据不锁定词条：两张针对同一词条的单据
可以先后提交，冲突在确认环节由两项校验拦截（`term_already_exists` 等），
这正是乐观并发控制的语义。

## 6. 本地开发与自测（无 Docker 时）

```bash
python3 -m venv --without-pip .venv && . .venv/bin/activate
# 若 venv 内没有 pip：python get-pip.py 引导
pip install -r requirements.txt
BROADCAST_DB_PATH=/tmp/dev.db uvicorn app.main:app --reload
pytest -q
```

## 7. 已知边界 / 未完成项

- 词条与稿件通过启动种子数据初始化，未提供稿件/节目的后台编辑接口（题面
  只要求词表增删改）；
- 单进程 uvicorn + 进程内写锁满足本题并发要求；若横向扩多副本，需要把
  写串行化下沉到数据库（如 SQLite BEGIN IMMEDIATE 或换 Postgres 行锁）；
- 读法为自由字符串，不做拼音规范校验。
