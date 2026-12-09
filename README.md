# 胶片接缝数字化分流

雾桥电影资料馆扫描组的纯后端工作流。用接缝厚度偏差、翘曲与粘性判断微缩片需不需要走慢速修复通道。向扫描值班交接可读规则以及留出片段路由。

## 目录结构

```text
├── backend/                   构建 FastAPI 服务和后台计算进程
│   ├── migrations/            PostgreSQL 建表脚本，定义用户、数据集、计算任务和审核记录
│   ├── scripts/               装载演示账号和样本数据
│   │   └── seed_demo.py       创建演示用户并导入本项目的样本批次
│   ├── src/                   API 和后台任务共用的 Python 源码
│   │   ├── app.py             FastAPI 应用入口，挂载路由和中间件
│   │   ├── worker.py          后台进程入口，领取并执行队列中的计算任务
│   │   ├── domain/            胶片接缝数字化分流的输入约束、算法和样本生成逻辑
│   │   │   ├── contract.py    定义观测字段、取值范围和计算参数
│   │   │   ├── algorithm.py   实现剪枝分类树
│   │   │   └── fixture.py     生成演示用的合成观测数据
│   │   ├── models/            读写 PostgreSQL 中的用户、数据集、任务和审计记录
│   │   ├── routes/            提供登录、数据集导入、任务查询和结果审核接口
│   │   ├── schemas/           校验数据集和计算任务的请求字段
│   │   └── services/          处理数据导入、执行计算，并导出审核通过的结果
│   ├── Dockerfile             构建 API 和后台进程共用的镜像
│   └── requirements.txt       后端 Python 依赖
├── gateway/                   Nginx 入口配置，将 HTTP 请求转发至后端 API
└── docker-compose.yml         配置网关、API、后台进程、PostgreSQL 和 Redis
```

## 本机启动

```bash
cp .env.example .env
docker compose up -d --build --wait
curl --fail http://127.0.0.1:18239/healthz
curl --fail http://127.0.0.1:18239/api/workflow
```

直接访问 API 使用端口 19239，通过网关使用 18239，PostgreSQL 映射至 17739。所有对外端口绑定到回环地址。`/openapi.json` 提供请求与响应结构。Redis、PostgreSQL、API、后台作业和 Nginx 网关各自带健康检查。

首次启动会按 `SEED_DEMO=true` 准备 `reel-F38-splices.csv` 的合成观测及三种角色。可在容器里执行 `docker compose exec -T backend python -m scripts.seed_demo` 重跑装载。密码 `Local-film-2026!` 仅供本地演示。非演示部署应设置独立的 `JWT_SECRET` 和 `POSTGRES_PASSWORD`，禁用 `SEED_DEMO`，并按部署环境配置 TLS。手工清理使用 `docker compose down`。只有明确要清除本地数据时才加 `-v`。

| 用户 | 角色权限 |
|---|---|
| analyst | 导入观测、提交计算、浏览并下载已发布产物 |
| reviewer | 审核门槛、记录最终结论、读取审计、下载已发布产物 |
| reader | 查看观测、运行摘要和已发布产物 |

## 按班次交接

1. 分析员在 08:30 从 `POST /api/auth/login` 获得令牌。
2. 值班员通过 `GET /api/film-splices` 定位 `reel-F38-splices.csv`。自有批次通过 `POST /api/film-splices` 以名称和 JSON 行导入。CSV 文件通过 `POST /api/film-splices/csv?name=<文件名>` 上传，请求类型为 `text/csv`。
3. 通过 `POST /api/runs` 提交 `dataset_id` 及可选 `parameters`。重复请求复用 `Idempotency-Key`。
4. 运行从 `queued` 进入 `running`，最终保存 `succeeded` 或 `failed`。使用 `GET /api/runs/{id}` 获取结果。通过 `GET /api/runs/{id}/triage` 分页取得待复核项。
5. 审核员检查 剪枝分类树 指标 `holdout_recall`。门槛为 ≥ 0.68，低质量输出只能拒绝。
6. 审核员向 `PUT /api/runs/{id}/review` 写入 `approve` 或 `reject` 及说明。
7. 下游从 `GET /api/runs/{id}/release` 取带输入 SHA-256 的发布清单，并从同前缀的 `release.csv` 获取观测级或特征级交付。

登录请求样例

```bash
curl --fail http://127.0.0.1:18239/api/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"username":"analyst","password":"Local-film-2026!"}'
```

后续请求需提供 `Authorization: Bearer <access_token>`。读接口使用 `limit`、`offset` 分页。数据名称在同一工程内唯一，重复上传相同内容返回同一批次 ID。

## 外包开扫限制与趟次交接

外包台的读数和判路规则只保留两位小数，馆内全精度读数可能在阈值边界把 `slow` 判成 `standard`（例如 `seam_um=156.004` 馆内判慢，外包两位小数记为 `156.00` 后走快）。系统在现有审核流程上增加了两道约束：开扫前的**两边判路一致性闸门**，以及外包**交接单（趟次）**的范围与并发控制。

判路规则两边共用同一条：`seam_um > 156 OR (curl_mm > 7.9 AND adhesive_score > 41)`；馆内按全精度求值，外包侧把读数与阈值按四舍五入到两位小数后求值。每条留样都会出现在判定结果里：两边路线一致为 `match` 且 `scan_allowed=true`；路线分歧为 `mismatch`；外包未采到读数为 `missing`（`vendor_reading=null` 或 `collected=false`），后两者一律不准开扫。180 条留样的纯判定约 2 毫秒，HTTP 全链路（含校验与落库）远低于 **2 秒**预算，响应中的 `elapsed_ms`、`within_limit` 可核对。

| 接口 | 角色 | 说明 |
|---|---|---|
| `POST /api/outsourcing/audit` | 登录用户 | 对提交的留样做两边判路判定；请求体 `{"samples":[...]}`（也接受 `rows/observations` 别名），样本可带 `vendor_reading`，省略时按馆内读数两位小数派生外包视图，显式 `null` 表示没采过；`persist=true` 留存审核记录。别名 `/api/outsourcing/scan-gate`、`/api/scan-gate`、`/api/parity-audit` |
| `POST /api/runs/{run_id}/scan-gate` | reviewer | 在现有运行审核流程内，对该 run 数据集的全部留样执行同一判定并落 `scan_audits` |
| `POST /api/films` | analyst | 登记/刷新一卷的留样读数与判定快照；体支持 `reel_code`+`samples`，或 `dataset_id`（可配 `vendor_readings` 台账） |
| `POST /api/films/vendor-readings` | analyst | 补录外包两位小数回读读数并重算一致性 |
| `GET /api/films` | 登录用户 | 片库查询，可按 `reel_code`、`location`(`in_house/handed_out/returned`)、`parity`、`match/mismatch/missing`、`scan_allowed`、`urgent`、`q`(片号模糊) 过滤；**留馆片默认全部可查** |
| `GET /api/films/{film_code}` | 登录用户 | 单片详情（含两边路线、原因、位置） |
| `GET /api/reels`、`GET /api/reels/{reel_code}` | 登录用户 | 卷台账：片数、各位置计数、拆分状态与复装事件 |
| `POST /api/reels/{reel_code}/plan` | 登录用户 | 拆卷交付规划：默认只选闸门通过且在馆的片，返回 `selected`、`retained`（含原因/急件标记）、`split_reel`、`extra_reassembly` |
| `POST /api/outsourcing/handovers` | reviewer | **签发交接单（趟次）**。体为 `{"reel_code","film_codes"?,"note"?}`，`film_codes` 省略时自动放行全部获准开扫片；可带 `Idempotency-Key` 头或体 `idempotency_key`，重试返回同一单。别名 `/api/handovers`、`/api/outsourcing/handover` |
| `GET /api/outsourcing/handovers`、`GET /api/outsourcing/handovers/{id}` | 登录用户 | 交接单与本趟清单（`manifest_codes`、逐项放行状态） |
| `POST /api/outsourcing/handovers/{id}/readback` | reviewer | 外包回读放行；**只能放行本趟清单内的片**，夹带非本趟片返回 `409 film_not_on_handover` 且整次不放行；可按 `film_codes/film_ids` 部分放行，省略则放行全部未放行项。别名 `/release` |
| `GET /api/outsourcing/audits` | reviewer | 开扫判定历史 |

拆卷与复装：一卷中只要有片未通过闸门（分歧/未采/待复测），签发时默认只交获准片，急片不必陪整卷等复测；当本趟是该卷的真子集时交接单记 `split_reel=true`、`extra_reassembly=1`，卷状态置 `split` 并写 `split_incurred` 复装事件；剩余片后续趟次回读归馆、卷上无在外片时自动置 `reassembled` 并写 `reassembled` 事件。整卷一次交清则 `extra_reassembly=0`。

并发与重试不重复交片：签发事务内对卷行 `FOR UPDATE`、对所选片行 `FOR UPDATE`，并由 `handover_items(film_id) WHERE released_at IS NULL AND voided_at IS NULL` 部分唯一索引兜底——两班并发签发同一批片时只有一单成功，其余得到 `409 film_already_handed/no_deliverable_films`；同一 `Idempotency-Key` 的并发/重试返回同一张交接单。所有动作写 `audit_events`。

演示数据在首次启动（`SEED_DEMO=true`）时除三个账号与 `reel-F38-splices.csv`（180 条）外，还会建立卷 `reel-F38` 的片库台账：173 条两边一致获准、4 条两位小数边界分歧（`film-sp-003/044/090/161`）、3 条外包未采（`film-sp-017/088/143`），其中 `film-sp-001/002/005` 标记为急片。

## 观测与算法

每行均需提供批次内唯一的 `id`。范围、参数默认值和错误由 `/api/workflow` 与 API 共同约束。

| 字段 | 输入范围 |
|---|---|
| `seam_um` | 0–300 |
| `curl_mm` | 0–35 |
| `adhesive_score` | 0–100 |
| `slow_lane` | 0–1 |

调优字段为 `max_depth`。可查阅 `backend/src/domain/algorithm.py` 中的拟合、指标和导出字段。`fixture.py` 固定模拟数据随机种子，作业保存输入哈希及算法参数。演示数据用于验证代码和交接流程，门槛为该模拟团队的验收设置。

## 源码

- `backend/src/domain/` 定义观测、算法、复核门槛和样本；`outsourcing.py`（及别名 `scan_gate.py`）实现两位小数精度对齐、两边判路一致性闸门、拆卷规划与清单范围校验。
- `backend/src/routes/`、`schemas/`、`services/`、`models/` 分别处理 HTTP、数据结构、业务和查询；外包流程见 `routes/outsourcing.py`、`schemas/outsourcing.py`、`services/outsourcing.py`、`models/outsourcing.py`，run 级开扫判定挂在 `routes/reviews.py` 的 `/runs/{id}/scan-gate`。
- `backend/src/worker.py` 执行后台任务。PostgreSQL 保存队列和领取租约，Redis 加速唤醒并执行请求配额。
- `backend/migrations/` 保存数据库约束；`003_outsourcing.sql` 增加卷/片库、开扫审核记录、交接单与清单、复装事件及防重复交片的部分唯一索引。角色、作业状态及审核枚举同时见 `backend/src/enums.py`。

本地开发可在宿主机运行 Python 3.11。安装 `backend/requirements.txt` 并设置 `DATABASE_URL`、`REDIS_URL`、`JWT_SECRET` 后，在 `backend/` 执行 `uvicorn src.app:app` 及 `python -m src.worker`。也可以直接通过 Compose 验证完整工作流。

License: MIT
