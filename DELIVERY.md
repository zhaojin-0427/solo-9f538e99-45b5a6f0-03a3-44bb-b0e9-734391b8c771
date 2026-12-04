# 交付报告：戏班审音 API（FastAPI + SQLite + Docker Compose）

交付日期：2026-12-04　工作目录：`/workspace`（git 分支 `main`，基线提交 `fdc4afc`）

> 本次迭代在既有审音/入账工作流之上新增**合排提词卡（按唱段换卡）**能力，
> 对应需求见下文第〇节；既有 20 个用例全部保持通过，新增 10 个提词卡用例，
> 并新增 27 项真实 HTTP 走查。原审音功能的实现说明保留在第一节起。

---

## 〇、本次需求：合排提词卡（按唱段换卡）

### 需求对照与实现

| 任务要求 | 实现位置 | 状态 |
|---|---|---|
| 提词员从 API 按唱段换卡，提交目标唱段和手里的当前卡号，该折还没有卡时可省略卡号 | `POST /api/cards/switch`（`schemas.CardSwitchIn`：`passage_code` 必填、`current_card_number` 可空）；折内无当前卡时省略卡号即可首发 | ✅ |
| 每折只用一张当前卡，卡上按句序列出换卡时的唱词和入账读法 | `PrompterCard`（`models.py`）：每折仅一条 `status='current'`，换卡成功旧卡转 `replaced`；`snapshot.lines` 按 `order_index` 存每句 `text` + 入账 `reading`（读法/韵部/平仄）+ `tone_matches` | ✅ |
| 目标段未入账 → 说明受阻原因，当前卡照用 | `409 passage_not_ledgered`，错误负载带 `current_card`，不写新卡 | ✅ |
| 入账已过期 → 受阻，当前卡照用 | `409 ledger_stale`（带过期版本号），不写新卡 | ✅ |
| 某句找不到合平仄的入账读法 → 受阻，当前卡照用 | 发卡前 `service._build_card_snapshot` 逐句核对，`409 no_tone_matching_reading`，`blocked_lines` 列出受阻句与 `no_decision/tone_mismatch` 原因 | ✅ |
| 手里的卡号已被换掉 → 拒绝切换 | `409 card_superseded`（回带旧卡状态与当前卡号）；卡号在本折不存在（含跨折卡号）→ `404 card_not_found`；有当前卡却不带卡号 → `409 current_card_required` | ✅ |
| 备卡时编校仍能更正定音并重新入账 | 既有 `decision` / `ledger` 端点不受影响：更正后旧入账自动标 `stale`，重新入账版本 +1（走查与用例实测） | ✅ |
| 换卡落库前目标段已有新版入账：可改发新版，也可保留当前卡请提词员重试 | `reissue_policy=new_version`（默认）→ 改发新版卡，响应 `reissued=true` 并带新旧版本；`keep_current` → `409 ledger_version_advanced`，不换卡、回带当前卡 | ✅ |
| 后来改词、重定音或重启服务，查询当前卡仍拿到换卡成功时的唱词和读法 | 卡内容写入 `prompter_cards.snapshot`（JSON 不可变快照），与档案/定音解耦；测试覆盖改词+重定音后旧卡快照不变，以及同库重建 app（模拟重启）后指纹一致 | ✅ |
| Docker Compose 挂载原 SQLite 卷启动，从 /docs 演示 | `docker-compose.yml` 维持 `./data:/app/data` 挂载与 `DATABASE_URL=sqlite:////app/data/shenyin.db`；新表由 `create_all` 自动建立；`/docs` 新增“合排提词卡”分组与 4 个接口 | ✅（沙箱无 Docker，做了静态核对 + 同路径 uvicorn 实测，见第三节） |
| 交付前核对改动，试一次备卡重新入账和重启后取卡，写明完成内容/实测/待补 | 本报告；pytest 30 全过、两个 HTTP 走查全过，含备卡重入账与重启取卡实测 | ✅ |

### 数据模型与接口摘要

- 新表 `prompter_cards`：`id / act_id / passage_id / card_seq / card_number /
  status / ledger_version / ledger_rhyme_group / snapshot(JSON) / created_at /
  replaced_at`；`(act_id, card_seq)`、`(act_id, card_number)` 两个唯一约束，
  卡号按折独立编号（`KA-0001` 起）。`acts` 表新增 `card_seq` 计数器。
- 接口（均在 `/docs` 的“合排提词卡”分组）：
  - `POST /api/cards/switch` 换卡；
  - `GET /api/acts/{act_code}/cards/current` 当前卡（无卡 404）；
  - `GET /api/acts/{act_code}/cards` 折内全部卡（含历史卡）；
  - `GET /api/cards/{card_number}` 按卡号查任意卡。
- 换卡是单请求事务：任何受阻都在写卡前抛错，请求会话回滚，绝不多发卡；
  快照在同一事务内落库，提交后不再被后续改词/重定音影响。

---

## 一、需求对照与已实现内容（原审音功能，继续有效）

| 任务要求 | 实现位置 | 状态 |
|---|---|---|
| 用 FastAPI 做审音 API，从 `/docs` 试用 | `app/main.py`（应用工厂 + 14 个路由），`GET /` 跳转 `/docs`，Swagger 中文说明 | ✅ |
| 录入每句的唱段、句末词词义编号、所需平仄 | `POST /api/acts`（`schemas.ActImport`：折→唱段 Passage→句 Line；`text` 唱词、`sense_code` 词义编号、`required_tone` 平仄）；按编号 upsert，带引用/重复/平仄校验（422） | ✅ |
| 给各词义填候选读法及各自韵部和平仄 | `models.WordSense/Reading`、`schemas.SenseIn/ReadingIn`；一个词义可挂多个候选读法（`reading`、`rhyme_group`、`tone`） | ✅ |
| 读法得合该句平仄 | `solver.tone_eligible_readings`：读法平仄须满足该词义出现的**每一句**；API 候选带 `tone_matches_line`、`tone_eligible` 标记 | ✅ |
| 每段句末须同韵 | 求解器对每个唱段做韵部等式约束；由“段内同韵 + 同词义跨段同读法”推出**连通分量内共用一个韵部**，以韵部集合交集求解 | ✅ |
| 同一词义跨段只用同一读法 | 词义是 CSP 唯一变量、`Decision` 对 `sense_id` 唯一；求解器每个词义只分配一个 reading；写入定音即全局锚点 | ✅ |
| 查唱段时列出各句仍能和全折搭配的读法 | `GET /api/acts/{code}/audit` 与 `GET /api/passages/{code}/audit`：每句列出全部候选，标注 `compatible_with_act`（以**其他词义已定音**为锚点、本词义可更正时仍存在全折解）、`is_current_decision`，并返回分量解与冲突 | ✅ |
| 编校确认或更正某词义读法，与入账时其他定音一并核对 | `POST /api/senses/{code}/decision` 与 `POST /api/reviews/{id}/resolve`：用“现有全部定音 + 本次拟议”求解牵连分量，通过才原子写入；支持 `reading_id`/`reading_code`/内联新读法三种指定方式与 `confirm/correct` 动作推断 | ✅ |
| 无解就列出这一处牵连的唱段，保留原定音 | 冲突返回 `409 no_solution`，负载含 `implicated_passages`（所在连通分量全部唱段，即直接/间接共用词义的牵连范围）、`conflicts`（结构化诊断）、`current_decision`、`proposed_reading`；判定在写入前，请求会话回滚，**原定音不动**（有专项测试验证内联新读法也随回滚消失） | ✅ |
| 一处在核对，无直接/间接共用词义的唱段仍可先确认入账 | `Review`（open/resolved/abandoned）+ `POST /api/senses/{code}/check`（带拟议读法与可行性预览）；`POST /api/passages/{code}/ledger` 只检查本唱段所在分量：分量内有 open 核对→`409 review_in_progress`，有未定音词义→`409 unset_senses`；其他分量正常入账。演示折 C2（CD-03 花/纱）在 C1 核对期间成功入账 | ✅ |
| 用 SQLite 存唱词和定音 | SQLAlchemy 2.0 + SQLite，8 张表：`acts / passages / lines / word_senses / readings / decisions / reviews / ledger_entries`；默认 `./data/shenyin.db`，`DATABASE_URL` 可覆盖；有跨进程重启持久化测试 | ✅ |
| Docker Compose 启动 | `Dockerfile`（python:3.12-slim）、`docker-compose.yml`（8000 端口、`./data` 挂载、健康检查）、`scripts/docker-entrypoint.sh`（启动前幂等 `python -m app.seed` 再启 uvicorn） | ✅ 文件齐备；⚠️ 本沙箱无 Docker 运行时，未实际构建（见第四节） |
| 交付前核对改动并自测关键功能，写明已实现/实测/待补 | 本报告；20 个 pytest 用例 + 24 项真实 HTTP 走查全部通过 | ✅ |

### 关键设计：连通分量即“牵连单元”

把唱段与词义建成二分图（句是边）。段内句末同韵、共享词义只能有一个读法，
两条等式约束沿图传递，因此一个连通分量内所有唱段必须同韵。求解退化为：

```
分量可行韵部 = ∩ 每个词义“平仄合格候选读法”的韵部集合
             ∩ 各已定音读法钉住的韵部
```

交集非空即有解，并可逐读法判断它是否参与某个解；交集为空或平仄矛盾即无解，
诊断会给出“哪个唱段被哪个词义逼到哪个韵部”的链条（`rhyme_clash`）或
定音韵部冲突（`fixed_rhyme_clash`）、平仄冲突（`decision_tone_mismatch` /
`no_tone_eligible_reading`）。这与“直接或间接共用词义”的业务表述严格对应，
也天然支持按分量隔离入账。

---

## 二、已实现的 API（`/docs` 可见全部中文说明）

- 系统：`GET /`（→/docs）、`GET /health`、`GET /api`（目录）
- 录入/档案：`POST /api/acts`、`GET /api/acts`、`GET /api/acts/{act_code}`
- 审音查询：`GET /api/acts/{act_code}/audit`、`GET /api/passages/{passage_code}/audit`
- 核对/定音：`POST /api/senses/{sense_code}/check`、
  `POST /api/reviews/{review_id}/resolve`、`POST /api/reviews/{review_id}/abandon`、
  `POST /api/senses/{sense_code}/decision`、`GET /api/senses/{sense_code}`
- 入账：`POST /api/passages/{passage_code}/ledger`、`GET /api/acts/{act_code}/ledger`

错误约定：业务冲突 409（`no_solution / review_in_progress / unset_senses /
review_closed / code_conflict`），资源不存在 404，读法归属错误 404，
请求体校验 422。

随包演示数据（`app/demo_data.py`，原创拟古唱词）：

1. `zhe-chunyuan`《春院》：C1=`CD-01/CD-02` 共用 `YX-XING-01`（行：xíng 中东平 /
   háng 江阳平），被已种子定音的“风/青”（中东）约束；C2=`CD-03`（花/纱→发花）
   与 C1 无共用词义。种子预置风/青/花/纱 4 条定音，“行”留待编校操作。
2. `zhe-wujie`《错韵》：`CD-X1` 被“风”逼到中东、`CD-X2` 被“阳”逼到江阳，
   经共用“行”链合 → 全折无解，用于查看牵连唱段诊断。

---

## 三、实测记录（均在本交付环境真实执行）

环境：Debian 12 / Python 3.11.2（系统无 pip/venv，已用 get-pip.py 安装用户态
pip 并装依赖；最新 fastapi 0.165 与其 telemetry 依赖在本环境不兼容，回退到
fastapi 0.115.6 + starlette 0.41 + pydantic 2.11，均满足 requirements 版本区间）。

### 本次提词卡迭代实测

1. **自动化测试**：`python -m pytest -q` → **30 passed**（原 20 个用例全保持，
   新增 `tests/test_cards.py` 10 个）：
   - 无卡折省略卡号首换、卡面按句序带唱词与入账读法、查当前卡/按卡号查；
   - 换段换卡旧卡转 `replaced`、每折唯一当前卡、卡号折内独立编号；
   - 三类受阻：未入账 `passage_not_ledgered`、入账过期 `ledger_stale`（当前卡照用）、
     某句无合平仄入账读法 `no_tone_matching_reading`（受阻句明细）；
   - 卡号校验：已换掉 `card_superseded`、不存在/跨折 `card_not_found`、
     该带没带 `current_card_required`，被拒后不多发卡；
   - 备卡更正定音→重新入账 v2→换卡成功（卡面带新读法）；
   - 新版入账：默认改发新版（`reissued=true`）与 `keep_current` 保留当前卡
     `ledger_version_advanced` 后重试成功；
   - 改词+重定音后历史卡快照不变；同库重建 app（模拟重启）两张卡快照各自保持。
2. **真实 HTTP 端到端走查**：临时库 `sqlite:////tmp/e2e.db` 执行
   `python -m app.seed --reset` 后启动 uvicorn，运行
   `python3 -I scripts/card_walkthrough.py http://127.0.0.1:8124` →
   **27 项断言全部通过（27 通过，0 失败）**；原 `scripts/walkthrough.py`
   同机复跑 **24/24 通过**。
3. **备卡时重新入账实测（任务点名项）**：走查中对 `YX-HUA-01` 更正读法后
   `CD-03` 入账自动标 `stale`，换卡先被 `409 ledger_stale` 拒绝（回带当前卡
   KA-0002）；重新入账返回 `version=2, stale=false`，再换卡发出 KA-0003 且
   卡面读法为更正后的 `RD-HUA-ALT`。
4. **重启后取卡实测（任务点名项）**：走查落库 4 张卡后停止 uvicorn，用**同一个
   SQLite 文件**重启服务；`GET /api/acts/zhe-chunyuan/cards/current` 仍返回
   KA-0004，重启前后卡面 `lines` 的 SHA-256 指纹完全一致，历史卡 KA-0002 仍为
   `replaced` 且快照指纹一致；重启后用过时卡号 KA-0001 换卡仍被
   `409 card_superseded` 拒绝。
5. **默认数据路径复验（等价 Compose 挂载路径）**：删除临时产物后在默认
   `./data/shenyin.db` 上 `seed --reset` + uvicorn + 提词卡走查 → 27/27 通过；
   直查 SQLite 确认共 **9 张表**，`prompter_cards` 列齐全、4 行数据、
   当前卡 `KA-0004(ledger_version=3)`，`acts.card_seq` 已建。复验后已停止服务
   并删除运行态 db 与缓存，交付目录只留 `data/.gitkeep`。
6. **/docs 与 OpenAPI**：`GET /docs` → 200 text/html（含 swagger）；
   `openapi.json` 含“合排提词卡”标签与 4 个卡接口路径，`CardSwitchIn`
   含 `passage_code/current_card_number/reissue_policy/reviewer/note`。

### 原审音功能实测（基线，仍有效）

1. **静态检查**：`python -m compileall app scripts tests` → `COMPILE_OK`；
   `sh -n scripts/docker-entrypoint.sh` → 语法 OK；
   `docker-compose.yml` 经 PyYAML 解析，服务/端口/`DATABASE_URL=sqlite:////app/data/shenyin.db`/
   `./data:/app/data` 挂载/healthcheck 字段核对无误。
2. **自动化测试**：`python -m pytest -v` → **30 passed**（约 5s）。
   - `tests/test_solver.py`（8 个）：平仄别名归一、平仄过滤、同词义跨句平仄矛盾、
     二分图分量拆分、共享词义的跨段同韵链条冲突、韵部对齐有解、其他定音收窄候选、
     定音平仄不符。
   - `tests/test_api.py`（12 个）：health/docs/openapi、空列表、录入引用/平仄校验、
     决策三选一校验、审计候选兼容性、无解折牵连诊断、**完整工作流
     （核对预览冲突→无关唱段先入账→牵连唱段被阻→resolve 正解→三段入账→
     错误更正 409 且保留 xíng 原定音）**、未定音阻止入账、内联新读法可行与
     冲突回滚、放弃核对、跨 app 重启 SQLite 持久化。
   - `tests/test_cards.py`（10 个）：见上“本次提词卡迭代实测”。
3. **真实 HTTP 端到端走查**：用临时库执行 `python -m app.seed --reset` 后启动
   uvicorn，`python3 -I scripts/walkthrough.py` → **24 项断言全部 ✅**；
   `python3 -I scripts/card_walkthrough.py` → **27 项断言全部 ✅**。
4. **SQLite 落库直查**：9 张表齐全；原 8 表演示数据（acts=2、passages=5、
   lines=10、word_senses=8、readings=10 等）与新表 `prompter_cards` 共存，
   卡快照为完整 JSON。

复现命令：

```bash
pip install -r requirements-dev.txt
python -m pytest -q
python -m app.seed --reset
uvicorn app.main:app --host 0.0.0.0 --port 8000
python3 scripts/walkthrough.py http://127.0.0.1:8000
python3 scripts/card_walkthrough.py http://127.0.0.1:8000
# 或在有 Docker 的机器上：
docker compose up --build   # 然后打开 http://localhost:8000/docs
```

---

## 四、待补事项 / 已知限制

1. **Docker Compose 未在本沙箱实际启动**：该环境没有 `docker`/`podman`/容器
   socket（`docker: command not found`），故只做了 compose YAML 解析与
   Dockerfile/入口脚本的静态核对；已用与容器内完全相同的 uvicorn 命令、
   相同的 SQLite 文件路径模式（含默认 `./data/shenyin.db`）完成全流程实测，
   建表走 `Base.metadata.create_all`，老库重启会自动补建 `prompter_cards` 表与
   `acts.card_seq` 列（SQLite 支持 ADD COLUMN，无需手工迁移）。请在装有
   Docker Engine + Compose v2 的环境执行 `docker compose up --build` 做一次容器复验。
2. **无鉴权与多人并发控制**：`reviewer` 仅为记录字段，未做登录/权限；SQLite
   单文件 + 请求级会话，未加写锁/队列。换卡按请求事务串行，卡号与版本校验在
   写卡前完成，极端并发下后提交者会被 `card_superseded`/版本类错误拒绝，
   不会出现两张当前卡，但未做排队重试。
3. **Schema 演进**：建表用 `Base.metadata.create_all`，未引入 Alembic；本次新增
   一张表与一列可由 create_all 在老库上自动补齐，后续更复杂的变更需要补迁移脚本。
4. **音韵数据为录入驱动**：韵部按字符串精确同韵判定，平仄归一支持
   `平/仄/平声/仄声/ping/ze` 等别名，但未内置十三辙/中原音韵韵表、多音字
   自动注音或句内平仄谱；卡面逐句平仄核对依据句末 `required_tone` 与定音读法
   的 `tone` 字段。
5. **审计历史较轻**：定音只保留当前值与 `updated_at`；入账每唱段一条记录，
   含快照、`version` 与 `stale` 标记；提词卡保留全部历史卡及其不可变快照，
   但尚未做统一的逐次操作事件流。
6. **无独立前端**：试用界面即 FastAPI 自带 Swagger `/docs`（任务指定的试用方式）；
   未开发提词员/编校专用页面。
7. 演示唱词为说明规则用的原创拟古短句，不代表真实剧目校勘数据；接入真实戏档时
   用 `POST /api/acts` 批量导入即可，编号体系需在导入前统一。

## 五、交付文件清单

```
Dockerfile / docker-compose.yml / requirements.txt / requirements-dev.txt
README.md / DELIVERY.md / pytest.ini / .gitignore / .dockerignore
app/
  __init__.py  main.py  schemas.py  models.py  database.py
  solver.py    service.py  demo_data.py  seed.py
scripts/
  docker-entrypoint.sh  walkthrough.py  card_walkthrough.py
tests/
  conftest.py  test_solver.py  test_api.py  test_cards.py
data/.gitkeep
```

本次改动文件：`app/models.py`（新增 PrompterCard 表、Act.card_seq 与关联）、
`app/schemas.py`（CardSwitchIn）、`app/service.py`（换卡/查卡工作流与序列化）、
`app/main.py`（4 个卡接口与文档）、`README.md`、`DELIVERY.md`；
新增 `tests/test_cards.py`、`scripts/card_walkthrough.py`。

改动均在 `/workspace` 工作区（基线为 `main` 最新提交 `fdc4afc`，工作区文件
在平台归档时表现为删除+未跟踪的同路径重建）。按约定未自行创建 git 提交；
如需入库可再执行提交。
